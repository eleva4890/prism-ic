"""Physical-Merkle Execution Graph Compiler and Pure Dependency-Frontier Scheduler.

Localizes and fuses Oh-My-OpenCode's Graph Compiler & Dependency-Frontier Scheduling
with PRISM's Mixed-Signal IC invariants (zero I/O, zero floats, 100% chip/PDK-agnostic):
1. Static Graph Compilation (`compile_execution_graph` / `prism.compiled-graph/v1`):
   - Proves pairwise `write_scope` disjointness across all Work nodes.
   - Computes two-layer transitive closures separating `unlock` (authority) from `bind`
     (port data validity), generating exact multi-hop `overlay_write_scope` sets for
     isolated `/tmp` sandboxes and exact downstream `Stale` blast-radius sets.
   - Audits Merkle Early-Cutoff interface port contracts (`published_interface_ports`).
   - Computes bottom-level critical-path weights (`bottom_level_ms`) and the critical-path
     Work chain (`critical_path_works`).
2. Dynamic Dependency-Frontier State Machine (`init_frontier_state`, `admit_frontier_ready`,
   `complete_frontier_work`):
   - Eliminates synchronous global Wave barriers: admits a Work node as soon as its own
     upstream Work dependencies resolve.
   - Cascades `0ms` Merkle Early-Cutoff (`next == 'keep'`) nodes without consuming worker
     slots, immediately unlocking grandchildren in the same tick.
   - Orders contended frontier candidates deterministically by
     `(-bottom_level_ms, -blast_radius, -bayesian_evi_cents, work_id)`.
   - Quarantines only transitive downstream dependents on a Work failure so independent
     sibling branches complete and report measured donor slack for Meso Level-1 transfers.
"""
from typing import Any

from .canonical import canonical, digest
from .chip_dag import parallel_work_waves
from .dag import G1, Node
from .plan import validate_plan

COMPILED_GRAPH_SCHEMA = 'prism.compiled-graph/v1'


def _estimate_work_cost_ms(gate: dict[str, Any], hint_ms: int | None) -> int:
    if hint_ms is not None:
        if type(hint_ms) is not int or not (1 <= hint_ms <= 86_400_000):
            raise ValueError('duration_hints_ms values must be integers in [1, 86400000]')
        return hint_ms
    corners = len(gate.get('corners') or [])
    checks = len(gate.get('required_checks') or [])
    return max(100, 1000 * max(1, corners) * max(1, checks))


def compile_execution_graph(
    nodes: tuple[Node, ...],
    plan: dict[str, Any],
    budget_doc: dict[str, Any] | None = None,
    *,
    models: dict[str, str] | None = None,
    duration_hints_ms: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Statically compile a chip DAG + DevelopmentPlan into an immutable execution & scheduling plan."""
    epoch = int(plan['epoch'])
    plan_sha = validate_plan(plan, nodes, budget_doc, epoch=epoch)

    by_id: dict[str, Node] = {n.id: n for n in nodes}
    work_order: list[str] = [n.id for n in nodes if n.kind == 'Work']
    work_set: set[str] = set(work_order)
    integration_ids: list[str] = [n.id for n in nodes if n.kind == 'Integration' and n.id != G1]

    # 1. Pairwise write_scope disjointness proof
    owner_by_path: dict[str, str] = {}
    own_scopes: dict[str, list[str]] = {}
    for wid in work_order:
        scope = list(plan['subagent_tasks'][wid]['write_scope'])
        for rel_path in scope:
            prev_owner = owner_by_path.get(rel_path)
            if prev_owner is not None and prev_owner != wid:
                raise ValueError(f'overlapping write_scope on {rel_path}: {prev_owner} vs {wid}')
            owner_by_path[rel_path] = wid
        own_scopes[wid] = scope

    # 2. Separate transitive closures for `bind` (data overlay), `unlock` (authority), and combined DAG
    trans_bind: dict[str, set[str]] = {}
    trans_unlock: dict[str, set[str]] = {}
    trans_all: dict[str, set[str]] = {}
    for node in nodes:
        b_parents = {src for src, _ in node.binds}
        u_parents = {src for src, _ in node.unlocks}
        b_set = set(b_parents)
        for p in b_parents:
            b_set |= trans_bind.get(p, set())
        u_set = set(u_parents)
        for p in u_parents:
            u_set |= trans_unlock.get(p, set())
        a_set = set(b_parents) | set(u_parents)
        for p in list(a_set):
            a_set |= trans_all.get(p, set())
        trans_bind[node.id] = b_set
        trans_unlock[node.id] = u_set
        trans_all[node.id] = a_set

    upstream_works: dict[str, list[str]] = {}
    bind_upstream_works: dict[str, list[str]] = {}
    direct_work_deps: dict[str, list[str]] = {}
    direct_work_children: dict[str, list[str]] = {w: [] for w in work_order}
    trans_work_dependents: dict[str, set[str]] = {w: set() for w in work_order}
    integ_dependents: dict[str, list[str]] = {w: [] for w in work_order}

    for wid in work_order:
        up_all = sorted((trans_all[wid] & work_set) - {wid}, key=work_order.index)
        up_bind = sorted((trans_bind[wid] & work_set) - {wid}, key=work_order.index)
        upstream_works[wid] = up_all
        bind_upstream_works[wid] = up_bind
        # Transitive reduction over Work vertices yields exact immediate frontier edges
        direct = [
            u for u in up_all
            if not any(u in upstream_works[mid] for mid in up_all if mid != u)
        ]
        direct_work_deps[wid] = direct
        for u in direct:
            direct_work_children[u].append(wid)
        for u in up_all:
            trans_work_dependents[u].add(wid)

    for iid in integration_ids:
        for u in sorted(trans_all[iid] & work_set, key=work_order.index):
            integ_dependents[u].append(iid)

    # 3. Merkle Early-Cutoff interface port coverage analysis
    bound_ports_by_work: dict[str, set[str]] = {w: set() for w in work_order}
    cutoff_warnings: list[str] = []
    for node in nodes:
        if node.kind in ('Work', 'Integration') and node.id != G1:
            for src, port in node.binds:
                if src in work_set:
                    if port == 'budget' and node.kind == 'Work':
                        cutoff_warnings.append(f'{src}.budget->{node.id}:direct_budget_bind_couples_sizing')
                    elif port != 'budget':
                        bound_ports_by_work[src].add(port)

    # 4. Critical-path bottom-level DP & wave indexing
    waves = parallel_work_waves(nodes)
    wave_index_map: dict[str, int] = {}
    for w_idx, wv in enumerate(waves):
        for wid in wv:
            wave_index_map[wid] = w_idx

    hints = duration_hints_ms or {}
    own_cost_ms: dict[str, int] = {
        wid: _estimate_work_cost_ms(plan['atomic_gates'][wid], hints.get(wid))
        for wid in work_order
    }
    bottom_level_ms: dict[str, int] = {}
    crit_child: dict[str, str | None] = {}
    for wid in reversed(work_order):
        children = direct_work_children[wid]
        if not children:
            bottom_level_ms[wid] = own_cost_ms[wid]
            crit_child[wid] = None
        else:
            best_c = min(
                children,
                key=lambda c: (-bottom_level_ms[c], -len(trans_work_dependents[c]), c),
            )
            bottom_level_ms[wid] = own_cost_ms[wid] + bottom_level_ms[best_c]
            crit_child[wid] = best_c

    root_works = [w for w in work_order if not direct_work_deps[w]]
    critical_path_works: list[str] = []
    if root_works:
        cur: str | None = min(
            root_works,
            key=lambda w: (-bottom_level_ms[w], -len(trans_work_dependents[w]), w),
        )
        while cur is not None:
            critical_path_works.append(cur)
            cur = crit_child[cur]
    critical_set = set(critical_path_works)
    critical_path_ms = max((bottom_level_ms[w] for w in work_order), default=0)
    total_serial_ms = sum(own_cost_ms.values())

    unit_stale_cents = int(((plan.get('regret_policy') or {}).get('stale_reverify_cost_usd_cents', 150)))
    role_models = {str(k): str(v) for k, v in sorted((models or {}).items())}

    # V-31: Track explicit cross-Work allocation dependencies (`reads_allocations_of`)
    reads_alloc_by_work: dict[str, list[str]] = {}
    alloc_readers_by_work: dict[str, set[str]] = {w: set() for w in work_order}
    for wid in work_order:
        raw_rao = plan['atomic_gates'][wid].get('reads_allocations_of') or []
        rao_sorted = sorted(str(x) for x in raw_rao if str(x) in work_set)
        reads_alloc_by_work[wid] = rao_sorted
        for target_w in rao_sorted:
            alloc_readers_by_work[target_w].add(wid)

    works_compiled: dict[str, dict[str, Any]] = {}
    for topo_idx, wid in enumerate(work_order):
        overlay_set = set(own_scopes[wid])
        for up_b in bind_upstream_works[wid]:
            overlay_set.update(own_scopes[up_b])
        dependents_sorted = sorted(trans_work_dependents[wid], key=work_order.index)
        alloc_readers_sorted = sorted(alloc_readers_by_work[wid], key=work_order.index)
        blast_radius = len(set(dependents_sorted) | set(alloc_readers_sorted))
        works_compiled[wid] = {
            'work': wid,
            'topological_index': topo_idx,
            'wave_index': wave_index_map[wid],
            'level': by_id[wid].level or 'L3',
            'own_write_scope': own_scopes[wid],
            'overlay_write_scope': sorted(overlay_set),
            'direct_work_deps': direct_work_deps[wid],
            'upstream_works': upstream_works[wid],
            'bind_upstream_works': bind_upstream_works[wid],
            'reads_allocations_of': reads_alloc_by_work[wid],
            'allocation_readers': alloc_readers_sorted,
            'direct_work_children': sorted(direct_work_children[wid], key=work_order.index),
            'transitive_dependents': dependents_sorted,
            'integration_dependents': sorted(integ_dependents[wid]),
            'blast_radius': blast_radius,
            'stale_nodes_for_meso': max(1, blast_radius),
            'stale_reverify_cost_cents': max(1, blast_radius) * unit_stale_cents,
            'declared_ports': list(by_id[wid].ports),
            'published_interface_ports': sorted(bound_ports_by_work[wid]),
            'own_cost_ms': own_cost_ms[wid],
            'bottom_level_ms': bottom_level_ms[wid],
            'on_critical_path': wid in critical_set,
        }

    # 5. Optional early budget-overcommit warnings (non-blocking at compile time; ralplan-evidence still enforces)
    budget_warnings: list[str] = []
    if isinstance(budget_doc, dict) and isinstance(budget_doc.get('total'), dict) and isinstance(budget_doc.get('allocations'), dict):
        totals = budget_doc['total']
        raw_reserve = budget_doc.get('reserve')
        reserves: dict[str, Any] = raw_reserve if isinstance(raw_reserve, dict) else {}
        allocs = budget_doc['allocations']
        for ax in sorted(totals):
            cap = totals[ax]
            if isinstance(cap, bool) or not isinstance(cap, int):
                continue
            used = sum(
                int(allocs[w][ax])
                for w in work_order
                if isinstance(allocs.get(w), dict) and isinstance(allocs[w].get(ax), int) and not isinstance(allocs[w].get(ax), bool)
            )
            res = reserves.get(ax, 0)
            res_int = res if (isinstance(res, int) and not isinstance(res, bool)) else 0
            if used > cap:
                budget_warnings.append(f'{ax}:allocations_exceed_total:{used}>{cap}')
            elif used + res_int > cap:
                budget_warnings.append(f'{ax}:allocations_plus_reserve_exceed_total:{used}+{res_int}>{cap}')

    # Precompute deterministic static priority rank over all Works
    priority_order = sorted(
        work_order,
        key=lambda w: (-bottom_level_ms[w], -works_compiled[w]['blast_radius'], w),
    )

    body = {
        'schema': COMPILED_GRAPH_SCHEMA,
        'epoch': epoch,
        'plan_sha256': plan_sha,
        'work_order': work_order,
        'priority_order': priority_order,
        'parallel_waves': waves,
        'max_parallelism': max((len(wv) for wv in waves), default=1),
        'critical_path_works': critical_path_works,
        'critical_path_ms': critical_path_ms,
        'total_serial_ms': total_serial_ms,
        'write_scope_disjoint': True,
        'total_protected_scope_files': len(owner_by_path),
        'early_cutoff_warnings': sorted(cutoff_warnings),
        'budget_warnings': budget_warnings,
        'role_models': role_models,
        'works': works_compiled,
    }
    canonical(body)
    return {**body, 'compiled_graph_sha256': digest(body)}


def init_frontier_state(compiled_graph: dict[str, Any]) -> dict[str, Any]:
    """Initialize mutable Dependency-Frontier execution state for a single DAG run."""
    if not isinstance(compiled_graph, dict) or compiled_graph.get('schema') != COMPILED_GRAPH_SCHEMA:
        raise ValueError('expected compiled execution graph (prism.compiled-graph/v1)')
    order = list(compiled_graph['work_order'])
    return {
        'work_order': order,
        'pending': set(order),
        'running': set(),
        'completed': set(),
        'reused': set(),
        'failed': set(),
        'quarantined': {},
    }


def admit_frontier_ready(
    compiled_graph: dict[str, Any],
    state: dict[str, Any],
    dag_status: dict[str, Any],
    *,
    max_workers: int,
    evi_by_work: dict[str, int] | None = None,
) -> dict[str, list[str]]:
    """Cascade 0ms Merkle Early-Cutoff nodes and pop ready frontier Works in Critical-Path/EVI order."""
    if type(max_workers) is not int or not (1 <= max_workers <= 8):
        raise ValueError('max_workers must be an integer in [1, 8]')
    works_meta = compiled_graph['works']
    dag_nodes = dag_status['nodes']
    evi_map = evi_by_work or {}

    newly_reused: list[str] = []
    newly_quarantined: list[str] = []

    # Fixed-point cascade for 0ms Early-Cutoff (`keep`) and upstream failure quarantine
    progressed = True
    while progressed:
        progressed = False
        resolved_pass = state['completed'] | state['reused']
        blocked_set = state['failed'] | set(state['quarantined'].keys())

        for wid in list(compiled_graph['work_order']):
            if wid not in state['pending']:
                continue
            ups = works_meta[wid]['upstream_works']
            failed_ups = [u for u in ups if u in blocked_set]
            if failed_ups:
                state['pending'].remove(wid)
                roots: set[str] = set()
                for u in failed_ups:
                    if u in state['failed']:
                        roots.add(u)
                    else:
                        roots.update(state['quarantined'].get(u, [u]))
                state['quarantined'][wid] = sorted(roots)
                newly_quarantined.append(wid)
                progressed = True
                continue

            if set(ups) <= resolved_pass:
                node_eval = dag_nodes.get(wid) or {}
                if node_eval.get('next') == 'keep' and node_eval.get('status') == 'Valid':
                    state['pending'].remove(wid)
                    state['reused'].add(wid)
                    newly_reused.append(wid)
                    progressed = True

    resolved_pass = state['completed'] | state['reused']
    ready_candidates: list[str] = []
    for wid in compiled_graph['work_order']:
        if wid not in state['pending']:
            continue
        if set(works_meta[wid]['upstream_works']) <= resolved_pass:
            nxt = (dag_nodes.get(wid) or {}).get('next')
            if nxt in ('verify', 'reverify'):
                ready_candidates.append(wid)

    ready_candidates.sort(
        key=lambda w: (
            -int(works_meta[w]['bottom_level_ms']),
            -int(works_meta[w]['blast_radius']),
            -int(evi_map.get(w, 0)),
            w,
        )
    )

    avail_slots = max(0, max_workers - len(state['running']))
    to_dispatch = ready_candidates[:avail_slots]
    for wid in to_dispatch:
        state['pending'].remove(wid)
        state['running'].add(wid)

    return {
        'dispatch': to_dispatch,
        'early_cutoff': newly_reused,
        'quarantined': newly_quarantined,
    }


def complete_frontier_work(
    compiled_graph: dict[str, Any],
    state: dict[str, Any],
    work_id: str,
    *,
    passed: bool,
) -> list[str]:
    """Record completion of one running Work and selectively quarantine only its transitive dependents on Fail."""
    if work_id not in state['running']:
        raise ValueError(f'Work {work_id} is not currently running in frontier state')
    state['running'].remove(work_id)
    if passed:
        state['completed'].add(work_id)
        return []

    state['failed'].add(work_id)
    quarantined_now: list[str] = []
    for dep in compiled_graph['works'][work_id]['transitive_dependents']:
        if dep in state['pending']:
            state['pending'].remove(dep)
            prev = set(state['quarantined'].get(dep, []))
            prev.add(work_id)
            state['quarantined'][dep] = sorted(prev)
            quarantined_now.append(dep)
    return quarantined_now


def frontier_is_settled(state: dict[str, Any]) -> bool:
    """Return True when no running Works remain and no remaining pending Work can ever become runnable."""
    return len(state['running']) == 0 and len(state['pending']) == 0
