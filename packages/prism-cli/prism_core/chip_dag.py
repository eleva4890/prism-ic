"""Chip-agnostic Merkle DAG evaluation, parallel wave scheduling, and Meso Level-1 slack transfer.

Generalizes PRISM's formally proven DAG (G1 Frozen dominance, unlock vs bind separation,
Merkle port early-cutoff & selective Stale propagation) and Budget (exact integer Sum/RSS
conservation, protected reserve, bounded Level-1 pair transfers) to arbitrary chip repositories
derived from `prism-chip-template` without Mock-specific axis or node restrictions.
"""
from typing import Any

from .bayesian_loop import evaluate_loop_regret
from .budget import CHECK, PAIR_LIMIT, combine, donor_caps
from .canonical import canonical, digest, fields, hex_digest, port_digest
from .dag import G1, Node
from .plan import validate_plan
from .work_contract import evaluate_integration_gate, evaluate_work_gate, resolve_top_integration_node

DAG_STATUS_SCHEMA = 'prism.chip-dag-status/v1'
RECEIPT_BUNDLE_SCHEMA = 'prism.chip-work-receipts/v1'
MESO_TRANSFER_SCHEMA = 'prism.chip-meso-transfer/v1'
WORK_RECEIPT_SCHEMA = 'prism.chip-work-pass/v1'
INTEGRATION_RECEIPT_SCHEMA = 'prism.chip-integration-pass/v1'
RECEIPT_RULE_EPOCH = 'prism-dag-rules/v2'
RECEIPT_RULE_DIGEST = digest({'schema': RECEIPT_RULE_EPOCH})


def _budget_rules(budget_doc: dict[str, Any]) -> dict[str, str]:
    total = budget_doc.get('total')
    if not isinstance(total, dict) or not total:
        raise ValueError('budget.total must be a non-empty int map')
    raw_rules = budget_doc.get('rules') or {}
    if not isinstance(raw_rules, dict):
        raise ValueError('budget.rules must be a mapping')
    rules: dict[str, str] = {}
    for axis, cap in total.items():
        if type(cap) is not int or not 1 <= cap < 2**53:
            raise ValueError(f'invalid budget.total.{axis}')
        rule = str(raw_rules.get(axis, 'Sum'))
        if rule not in ('Sum', 'RSS'):
            raise ValueError(f'unsupported aggregation rule for {axis}: {rule}')
        rules[axis] = rule
    return rules


def _compute_ancestors(nodes: tuple[Node, ...]) -> dict[str, set[str]]:
    """Compute transitive ancestor node IDs across both bind and unlock edges."""
    ancestors: dict[str, set[str]] = {}
    for node in nodes:
        parents = {src for src, _ in (*node.binds, *node.unlocks)}
        trans = set(parents)
        for p in parents:
            trans |= ancestors.get(p, set())
        ancestors[node.id] = trans
    return ancestors


def _compute_bind_ancestors(nodes: tuple[Node, ...]) -> dict[str, set[str]]:
    """Compute transitive ancestor node IDs across bind edges (matching overlay_write_scope)."""
    bind_anc: dict[str, set[str]] = {}
    for node in nodes:
        parents = {src for src, _ in node.binds}
        trans = set(parents)
        for p in parents:
            trans |= bind_anc.get(p, set())
        bind_anc[node.id] = trans
    return bind_anc


def _locked_by(node: Node, results: dict[str, dict[str, Any]]) -> list[str]:
    """Return unlock predecessors currently blocking a node."""
    return [
        src for src, req in node.unlocks
        if not results[src]['unlocked']
        or results[src]['status'] != 'Valid'
        or (req == 'Frozen' and not results[src]['frozen'])
    ]


def parallel_work_waves(nodes: tuple[Node, ...]) -> list[list[str]]:
    """Partition DAG Work nodes into deterministic parallel execution waves."""
    work_ids = {n.id for n in nodes if n.kind == 'Work'}
    by_id = {n.id: n for n in nodes}
    ancestors = _compute_ancestors(nodes)

    remaining = set(work_ids)
    completed: set[str] = set()
    waves: list[list[str]] = []
    while remaining:
        ready = sorted(
            w for w in remaining
            if (ancestors[w] & work_ids) <= completed and w in by_id
        )
        if not ready:
            raise ValueError('unable to schedule Work wave (unexpected cycle)')
        waves.append(ready)
        completed.update(ready)
        remaining -= set(ready)
    return waves


def build_work_receipt(
    *,
    epoch: int,
    work_id: str,
    oracle_tree_sha256: str,
    design_sha256: str,
    recorded_inputs: dict[str, str],
    measurement: dict[str, Any],
    plan: dict[str, Any],
    budget_doc: dict[str, Any],
) -> dict[str, Any]:
    """Create a cryptographically bound Work receipt strictly from a passing full evaluation."""
    gate = evaluate_work_gate(plan, budget_doc, measurement)
    if gate['work'] != work_id or gate['result'] != 'Pass':
        raise ValueError(f'cannot issue Work receipt for non-passing work: {work_id}')
    body = {
        'schema': 'prism.chip-work-pass/v1',
        'epoch': int(epoch),
        'work': work_id,
        'oracle_tree_sha256': hex_digest(oracle_tree_sha256, 'oracle_tree_sha256'),
        'design_sha256': hex_digest(design_sha256, 'design_sha256'),
        'recorded_inputs': {str(k): hex_digest(v, f'input.{k}') for k, v in sorted(recorded_inputs.items())},
        'measurement': measurement,
        'budget_usage': dict(measurement['budget_usage']),
    }
    return {'receipt': body, 'receipt_sha256': digest(body)}


def build_integration_receipt(
    *,
    epoch: int,
    node_id: str,
    oracle_tree_sha256: str,
    recorded_inputs: dict[str, str],
    measurement: dict[str, Any],
    plan: dict[str, Any],
) -> dict[str, Any]:
    """Create a cryptographically bound Top Integration receipt strictly from a passing evaluation (F-21)."""
    gate = evaluate_integration_gate(plan, measurement)
    if gate['node'] != node_id or gate['result'] != 'Pass':
        raise ValueError(f'cannot issue Integration receipt for non-passing node: {node_id}')
    body = {
        'schema': 'prism.chip-integration-pass/v1',
        'epoch': int(epoch),
        'node': node_id,
        'oracle_tree_sha256': hex_digest(oracle_tree_sha256, 'oracle_tree_sha256'),
        'recorded_inputs': {str(k): hex_digest(v, f'input.{k}') for k, v in sorted(recorded_inputs.items())},
        'measurement': measurement,
    }
    return {'receipt': body, 'receipt_sha256': digest(body)}


def evaluate_chip_dag(
    *,
    nodes: tuple[Node, ...],
    plan: dict[str, Any],
    budget_doc: dict[str, Any],
    contract_digests: dict[str, str],
    design_digests: dict[str, str],
    oracle_tree_sha256: str,
    skeleton_frozen: bool,
    l1_passed: bool,
    work_receipts: dict[str, dict[str, Any]] | None = None,
    integration_receipts: dict[str, dict[str, Any]] | None = None,
    integration_failures: dict[str, list[str]] | None = None,
    acceptable_prior_oracle_shas: set[str] | None = None,
    amended_stale_nodes: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate generic chip Merkle DAG validity, selective Stale invalidation, and budget conservation."""
    epoch = int(plan['epoch'])
    validate_plan(plan, nodes, budget_doc, epoch=epoch)
    rules = _budget_rules(budget_doc)
    oracle_sha = hex_digest(oracle_tree_sha256, 'oracle_tree_sha256')
    prior_oracles = {
        hex_digest(s, 'acceptable_prior_oracle_sha') for s in (acceptable_prior_oracle_shas or set()) if s
    }
    stale_amended = set(amended_stale_nodes or set())
    receipts_in = work_receipts or {}
    integ_receipts_in = integration_receipts or {}
    integ_failures_in = integration_failures or {}

    total_caps = budget_doc['total']
    allocations = budget_doc['allocations']
    estimates = budget_doc.get('estimates') or {}
    reserve = budget_doc.get('reserve') or {ax: 0 for ax in rules}
    for ax in rules:
        if type(reserve.get(ax, 0)) is not int or reserve.get(ax, 0) < 0:
            raise ValueError(f'invalid budget.reserve.{ax}')

    by_id = {n.id: n for n in nodes}
    work_ids = [n.id for n in nodes if n.kind == 'Work']
    design_sha_map = {w: hex_digest(design_digests[w], f'{w}.design_sha256') for w in work_ids}
    ancestors = _compute_ancestors(nodes)
    bind_ancestors = _compute_bind_ancestors(nodes)
    ig_cfg = plan.get('integration_gate') if isinstance(plan.get('integration_gate'), dict) else None
    top_ig_node = resolve_top_integration_node(plan, require_unambiguous=True) if ig_cfg is not None else None

    results: dict[str, dict[str, Any]] = {}
    work_measured: dict[str, dict[str, int] | None] = {}

    # Pre-evaluate Work receipts & compute budget conservation before visiting A_budget_check / Integration
    for node in nodes:
        nid = node.id
        if node.kind == 'Contract':
            if nid == 'C_budget':
                port_vals: dict[str, Any] = {w: allocations[w] for w in node.ports if w != 'total' and w in allocations}
                if 'total' in node.ports:
                    port_vals['total'] = total_caps
                ports = {p: port_digest(nid, p, port_vals[p]) for p in node.ports}
                c_sha = digest(port_vals)
            else:
                c_sha = hex_digest(contract_digests.get(nid, digest({'contract': nid})), f'{nid}.sha256')
                ports = {p: port_digest(nid, p, c_sha) for p in node.ports}
            results[nid] = {
                'kind': 'Contract',
                'status': 'Valid',
                'reasons': [],
                'unlocked': True,
                'locked_by': [],
                'waiting_on': [],
                'next': 'keep',
                'frozen': bool(skeleton_frozen),
                'ports': ports,
                'inputs': {},
            }
        elif nid == G1:
            inputs = {f'{src}.{port}': results[src]['ports'][port] for src, port in node.binds}
            waiting = sorted({src for src, _ in node.binds if results[src]['status'] != 'Valid'})
            st = 'Valid' if (l1_passed and not waiting) else 'Unverified'
            frz = bool(st == 'Valid' and skeleton_frozen)
            ports = {p: port_digest(nid, p, {'status': st, 'frozen': frz, 'oracle': oracle_sha}) for p in node.ports}
            results[nid] = {
                'kind': node.kind,
                'status': st,
                'reasons': [] if st == 'Valid' else (['upstream_invalid'] if waiting else ['l1_unverified']),
                'unlocked': not waiting,
                'locked_by': [],
                'waiting_on': waiting,
                'next': 'keep' if st == 'Valid' else 'verify',
                'frozen': frz,
                'ports': ports,
                'inputs': inputs,
            }
        elif node.kind == 'Work':
            d_sha = design_sha_map[nid]
            inputs = {f'{src}.{port}': results[src]['ports'][port] for src, port in node.binds}
            # Bind engine rule generation + physical design_sha256 of every bind-upstream Work whose
            # files are mounted into this Work's sandbox via overlay_write_scope (D2/CLUE-03).
            inputs['@rules'] = RECEIPT_RULE_DIGEST
            for up_w in sorted(w for w in bind_ancestors[nid] if by_id[w].kind == 'Work'):
                inputs[f'{up_w}.@design'] = design_sha_map[up_w]
            waiting = sorted({src for src, _ in node.binds if results[src]['status'] != 'Valid'})
            locked = _locked_by(node, results)
            rec_env = receipts_in.get(nid)
            reasons: list[str] = []
            meas_usage: dict[str, int] | None = None
            pub_ports: dict[str, Any] = {}

            if rec_env is None:
                st = 'Unverified'
                reasons.append('no_pass')
            else:
                fields(rec_env, {'receipt', 'receipt_sha256'}, f'receipt.{nid}')
                rec = rec_env['receipt']
                if digest(rec) != rec_env['receipt_sha256']:
                    raise ValueError(f'tampered Work receipt digest for {nid}')
                if rec.get('schema') != WORK_RECEIPT_SCHEMA:
                    reasons.append('schema_mismatch')
                if rec.get('epoch') != epoch or rec.get('work') != nid:
                    reasons.append('epoch_or_work_mismatch')
                rec_oracle = rec.get('oracle_tree_sha256')
                oracle_ok = rec_oracle == oracle_sha or (
                    nid not in stale_amended and isinstance(rec_oracle, str) and rec_oracle in prior_oracles
                )
                if not oracle_ok:
                    reasons.append('oracle_changed')
                if rec.get('design_sha256') != d_sha:
                    reasons.append('node_changed')
                old_in = rec.get('recorded_inputs') or {}
                for ref in sorted(set(old_in.keys()) | set(inputs.keys())):
                    if old_in.get(ref) != inputs.get(ref):
                        reasons.append(f'bind_changed:{ref}')
                reasons.extend(f'upstream_invalid:{src}' for src in waiting)
                gate = evaluate_work_gate(plan, budget_doc, rec['measurement'])
                if gate['result'] != 'Pass':
                    reasons.append('gate_failed:' + ','.join(gate['reasons']))
                if reasons:
                    st = 'Stale'
                else:
                    st = 'Valid'
                    meas_usage = dict(rec['measurement']['budget_usage'])
                    pub_ports = dict(rec['measurement'].get('published_ports') or {})

            work_measured[nid] = meas_usage
            ports = {}
            for p in node.ports:
                if p == 'budget':
                    b_val = meas_usage if meas_usage is not None else allocations[nid]
                    ports[p] = port_digest(nid, p, {'valid': st == 'Valid', 'usage': b_val})
                elif p in pub_ports:
                    # Early cutoff: downstream binds only see the published interface port value!
                    ports[p] = port_digest(nid, p, pub_ports[p])
                else:
                    ports[p] = port_digest(nid, p, {'design_sha256': d_sha, 'valid': st == 'Valid'})

            action = {'Valid': 'keep', 'Stale': 'reverify', 'Unverified': 'verify'}[st]
            if locked or waiting:
                action = 'wait'
            results[nid] = {
                'kind': 'Work',
                'status': st,
                'reasons': reasons,
                'unlocked': not locked,
                'locked_by': locked,
                'waiting_on': waiting,
                'next': action,
                'frozen': False,
                'design_sha256': d_sha,
                'ports': ports,
                'inputs': inputs,
            }
        elif nid == CHECK or node.kind == 'Check':
            inputs = {f'{src}.{port}': results[src]['ports'][port] for src, port in node.binds}
            waiting = sorted({src for src, _ in node.binds if results[src]['status'] != 'Valid'})
            locked = _locked_by(node, results)
            # Compute chip-wide integer conservation over allocations and effective usage
            alloc_totals = {}
            eff_totals = {}
            flags: list[str] = []
            for ax, rule in rules.items():
                r_val = int(reserve.get(ax, 0))
                alloc_vals = [r_val, *(int(allocations[w][ax]) for w in sorted(allocations) if ax in allocations[w])]
                eff_vals = [r_val]
                for w in sorted(allocations):
                    if ax not in allocations[w]:
                        continue
                    m_w = work_measured.get(w)
                    if m_w is not None and ax in m_w:
                        u_val = int(m_w[ax])
                    else:
                        u_val = int((estimates.get(w) or {}).get(ax, allocations[w][ax]))
                    eff_vals.append(u_val)
                    if u_val > int(allocations[w][ax]):
                        flags.append(f'block_over:{w}:{ax}')
                alloc_row = combine(rule, alloc_vals, int(total_caps[ax]))
                eff_row = combine(rule, eff_vals, int(total_caps[ax]))
                if alloc_row['over']:
                    flags.append(f'allocation_over:{ax}')
                if eff_row['over']:
                    flags.append(f'forecast_over:{ax}')
                alloc_totals[ax] = alloc_row
                eff_totals[ax] = eff_row

            all_works_valid = all(
                results[w]['status'] == 'Valid' for w in allocations if w in results
            ) and not waiting
            if flags:
                st = 'Unverified'
                b_verdict = 'Fail'
            elif all_works_valid:
                st = 'Valid'
                b_verdict = 'Pass'
            else:
                st = 'Unverified'
                b_verdict = 'Pending'
            results[nid] = {
                'kind': 'Check',
                'status': st,
                'verdict': b_verdict,
                'reasons': (
                    flags
                    if flags
                    else ([] if st == 'Valid' else ([f'locked:{u}' for u in locked] + [f'waiting:{w}' for w in waiting]))
                ),
                'unlocked': not locked,
                'locked_by': locked,
                'waiting_on': waiting,
                'next': 'keep' if st == 'Valid' else ('wait' if (locked or (waiting and not flags)) else 'verify'),
                'frozen': False,
                'ports': {p: port_digest(nid, p, b_verdict) for p in node.ports},
                'inputs': inputs,
                'allocated': alloc_totals,
                'forecast': eff_totals,
            }
        else:
            # Integration nodes (e.g. I_top): physical signoff depends on upstream Work designs,
            # never early-cutoff published_ports alone. Bind physical design_sha256 into recorded_inputs
            # under reserved `<work>.@design` keys (`@` is forbidden in DAG port identifiers).
            inputs = {f'{src}.{port}': results[src]['ports'][port] for src, port in node.binds}
            inputs['@rules'] = RECEIPT_RULE_DIGEST
            bound_works = {w for w in ancestors[nid] if by_id[w].kind == 'Work'}
            if nid == top_ig_node:
                bound_works |= set(work_ids)
            for wid in sorted(bound_works):
                inputs[f'{wid}.@design'] = design_sha_map[wid]
            waiting = sorted({src for src, _ in node.binds if results[src]['status'] != 'Valid'})
            locked = _locked_by(node, results)
            # An Integration node unlocked by A_budget_check requires A_budget_check == Valid (Pass)
            unlocked_now = not locked and not waiting
            st = 'Unverified'
            i_verdict = 'Pending'
            reasons_i = [f'locked:{u}' for u in locked] + [f'waiting:{w}' for w in waiting]
            i_rec_env = integ_receipts_in.get(nid)
            if unlocked_now and nid in integ_failures_in:
                st = 'Fail'
                i_verdict = 'Fail'
                reasons_i = list(integ_failures_in[nid]) or ['integration_gate_failed']
            elif i_rec_env is not None and isinstance(plan.get('integration_gate'), dict):
                fields(i_rec_env, {'receipt', 'receipt_sha256'}, f'integration_receipt.{nid}')
                i_rec = i_rec_env['receipt']
                if digest(i_rec) != i_rec_env['receipt_sha256']:
                    raise ValueError(f'tampered Integration receipt digest for {nid}')
                stale_reasons: list[str] = []
                if i_rec.get('schema') != INTEGRATION_RECEIPT_SCHEMA:
                    stale_reasons.append('schema_mismatch')
                if i_rec.get('epoch') != epoch or i_rec.get('node') != nid:
                    stale_reasons.append('epoch_or_node_mismatch')
                if i_rec.get('oracle_tree_sha256') != oracle_sha:
                    stale_reasons.append('oracle_changed')
                old_in = i_rec.get('recorded_inputs') or {}
                for ref in sorted(set(old_in.keys()) | set(inputs.keys())):
                    if old_in.get(ref) != inputs.get(ref):
                        stale_reasons.append(f'bind_changed:{ref}')
                stale_reasons.extend(reasons_i)
                i_gate = evaluate_integration_gate(plan, i_rec['measurement'])
                if i_gate['result'] != 'Pass':
                    stale_reasons.append('gate_failed:' + ','.join(i_gate['reasons']))
                if stale_reasons:
                    st = 'Stale'
                    i_verdict = 'Pending'
                    reasons_i = stale_reasons
                else:
                    st = 'Valid'
                    i_verdict = 'Pass'
                    reasons_i = []
            elif not reasons_i:
                reasons_i = ['integration_gate_unverified'] if ig_cfg is not None else ['ready_for_top_signoff']
            results[nid] = {
                'kind': node.kind,
                'status': st,
                'verdict': i_verdict,
                'reasons': reasons_i,
                'unlocked': unlocked_now,
                'locked_by': locked,
                'waiting_on': waiting,
                'next': 'keep' if st == 'Valid' else ('verify' if unlocked_now else 'wait'),
                'frozen': False,
                'ports': {p: port_digest(nid, p, st) for p in node.ports},
                'inputs': inputs,
            }

    waves = parallel_work_waves(nodes)
    report = {
        'schema': DAG_STATUS_SCHEMA,
        'epoch': epoch,
        'oracle_tree_sha256': oracle_sha,
        'skeleton_frozen': bool(skeleton_frozen and l1_passed),
        'parallel_waves': waves,
        'nodes': results,
        'can_promote': False,
        'can_tapeout': False,
    }
    canonical(report)
    return report


def propose_chip_meso_transfer(
    *,
    nodes: tuple[Node, ...],
    plan: dict[str, Any],
    budget_doc: dict[str, Any],
    dag_status: dict[str, Any],
    receiver: str,
    donor: str,
    demand_usage: dict[str, int],
) -> dict[str, Any]:
    """Propose a conservation-verified generic Meso Level-1 slack transfer across chip Works."""
    rules = _budget_rules(budget_doc)
    total_caps = budget_doc['total']
    allocations = budget_doc['allocations']
    if receiver not in allocations or donor not in allocations or receiver == donor:
        raise ValueError('expected distinct known receiver and donor Work IDs')

    deficits = {
        ax: int(demand_usage[ax]) - int(allocations[receiver][ax])
        for ax in rules
        if ax in demand_usage and int(demand_usage[ax]) > int(allocations[receiver][ax])
    }
    if not deficits:
        raise ValueError(f'receiver {receiver} has no budget deficit to transfer')

    eco_cfg = budget_doc.get('eco') or {}
    raw_pairs = (
        eco_cfg.get('allowed_pairs') if isinstance(eco_cfg, dict) and 'allowed_pairs' in eco_cfg else budget_doc.get('pairs')
    ) or []
    allowed_pair_sets = [set(p) for p in raw_pairs if isinstance(p, list) and len(p) == 2]
    max_per_pair = min(
        PAIR_LIMIT,
        int(
            (eco_cfg.get('max_transfers_per_pair') if isinstance(eco_cfg, dict) else None)
            or budget_doc.get('max_eco_per_pair')
            or PAIR_LIMIT
        ),
    )
    history = list(budget_doc.get('eco_history') or budget_doc.get('history') or [])
    pair_uses = sum(1 for h in history if isinstance(h, list) and set(h) == {donor, receiver})

    reserve = {ax: int((budget_doc.get('reserve') or {}).get(ax, 0)) for ax in rules}
    requested = {
        ax: max(int(allocations[receiver][ax]), int(demand_usage.get(ax, allocations[receiver][ax])))
        for ax in rules
    }

    # Check Level 3: would receiver demand + reserve alone exceed chip total?
    for ax, rule in rules.items():
        if combine(rule, [reserve[ax], requested[ax]], int(total_caps[ax]))['over']:
            out_l3 = {
                'schema': MESO_TRANSFER_SCHEMA,
                'level': 3,
                'route': 'system_review',
                'requires_hg1': True,
                'pair': [donor, receiver],
                'deficits': deficits,
                'reason': f'demand on {ax} exceeds total chip cap after reserve',
                'candidate_budget': None,
                'invalidated_works': [],
            }
            canonical(out_l3)
            return out_l3

    # Check Level 2: unauthorized pair, pair transfer limit reached, or donor lacks Valid measured receipt
    donor_state = (dag_status.get('nodes') or {}).get(donor) or {}
    if {donor, receiver} not in allowed_pair_sets:
        reason_l2 = 'unauthorized_pair'
    elif pair_uses >= max_per_pair:
        reason_l2 = 'pair_limit_reached'
    elif donor_state.get('status') != 'Valid':
        reason_l2 = 'donor_unmeasured_or_stale'
    else:
        reason_l2 = ''

    if reason_l2:
        out_l2 = {
            'schema': MESO_TRANSFER_SCHEMA,
            'level': 2,
            'route': 'pair_limit_review' if reason_l2 == 'pair_limit_reached' else 'rebudget_review',
            'requires_hg1': True,
            'pair': [donor, receiver],
            'deficits': deficits,
            'reason': reason_l2,
            'candidate_budget': None,
            'invalidated_works': [],
        }
        canonical(out_l2)
        return out_l2

    # Extract donor's verified measured usage from current allocations - slack or receipt
    proposed_allocs = {
        w: {ax: int(allocations[w][ax]) for ax in rules}
        for w in allocations
    }
    proposed_allocs[receiver] = requested

    # Donor measured quantities must come from verified donor consumption; infer conservative cap check.
    # Lock BOTH `@reserve` AND `@unallocated` system/padring/top headroom so Meso Level-1 never cannibalizes
    # unallocated die margin or approves a transfer when donor slack alone cannot cover receiver's deficit!
    donor_measured = {
        ax: int(demand_usage.get(f'__donor_measured_{ax}__', proposed_allocs[donor][ax]))
        for ax in rules
    }
    unallocated_sys = {
        ax: (
            max(0, int(total_caps[ax]) - (reserve[ax] + sum(int(allocations[w][ax]) for w in allocations)))
            if rules[ax] == 'Sum'
            else 0
        )
        for ax in rules
    }
    inv_with_reserve = {**proposed_allocs, '@reserve': reserve, '@unallocated': unallocated_sys}
    rem_donor = donor_caps(inv_with_reserve, {ax: int(total_caps[ax]) for ax in rules}, donor, donor_measured, rules)
    pair_conserved = rem_donor is not None and all(
        not combine(
            rules[ax],
            [rem_donor[ax], requested[ax]],
            combine(rules[ax], [int(allocations[donor][ax]), int(allocations[receiver][ax])], int(total_caps[ax]))['used_ceil'],
        )['over']
        for ax in rules
    )
    if rem_donor is None or not pair_conserved:
        out_insuf = {
            'schema': MESO_TRANSFER_SCHEMA,
            'level': 2,
            'route': 'insufficient_slack',
            'requires_hg1': True,
            'pair': [donor, receiver],
            'deficits': deficits,
            'reason': 'donor measured slack cannot cover receiver deficit under chip caps',
            'candidate_budget': None,
            'invalidated_works': [],
        }
        canonical(out_insuf)
        return out_insuf

    updated_allocs = {**proposed_allocs, donor: rem_donor}
    # Final conservation check across all Works + reserve
    for ax, rule in rules.items():
        vals = [reserve[ax], *(updated_allocs[w][ax] for w in sorted(updated_allocs))]
        if combine(rule, vals, int(total_caps[ax]))['over']:
            raise ValueError(f'conservation check failed on {ax}')

    updated_budget = {
        **budget_doc,
        'allocations': updated_allocs,
        'eco_history': [*history, [donor, receiver]],
    }
    invalidated = sorted(w for w in allocations if updated_allocs[w] != allocations[w])

    # Compute Bayesian Regret net value accounting for Merkle Stale re-verification of invalidated Works!
    worst_ax = max(deficits, key=lambda k: deficits[k])
    def_ppm = -int(round((deficits[worst_ax] * 1_000_000) / max(1, int(allocations[receiver][worst_ax]))))
    regret_eval = evaluate_loop_regret(
        specs=[{'id': worst_ax, 'name': f'{receiver}.{worst_ax}', 'block': receiver,
                'tier': 'hard', 'margin_ppm': def_ppm}],
        trials=[
            {'trial_id': 't_prev', 'result': 'Fail', 'worst_margin_ppm': def_ppm},
            {'trial_id': 't_cur', 'result': 'Fail', 'worst_margin_ppm': def_ppm, 'is_current': True},
        ],
        hard_blocker_count=1,
        meso_siblings=[{
            'work': donor,
            'allocation': int(allocations[donor][worst_ax]),
            'measured': donor_measured[worst_ax],
            'measured_complete': True,
            'pair_allowed': True,
            'stale_nodes': len(invalidated),
        }],
        deficit_amount=deficits[worst_ax],
        fidelity_override='full_pex',
        regret_policy=plan.get('regret_policy'),
    )
    meso_act = regret_eval['regret']['actions']['meso_transfer']

    out_l1 = {
        'schema': MESO_TRANSFER_SCHEMA,
        'level': 1,
        'route': 'within_frozen_limits',
        'requires_hg1': False,
        'pair': [donor, receiver],
        'deficits': deficits,
        'donor_new_allocation': rem_donor,
        'receiver_new_allocation': requested,
        'invalidated_works': invalidated,
        'preserved_valid_works': sorted(
            w for w in allocations
            if w not in invalidated and ((dag_status.get('nodes') or {}).get(w) or {}).get('status') == 'Valid'
        ),
        'net_regret_reduction_points': meso_act['net_regret_reduction_points'],
        'stale_rework_cost_points': meso_act['cost_points'],
        'candidate_budget': updated_budget,
    }
    canonical(out_l1)
    return out_l1


def evaluate_dag_check_nodes(
    dag_nodes: dict[str, Any],
    *,
    dag_nodes_def: tuple[Node, ...] | None = None,
) -> dict[str, Any]:
    """Single source of truth for chip Check/budget-conservation nodes across DAG completion and HG2 Layer 0 (RA-06/RB2-07)."""
    check_nodes = [
        (nid, info) for nid, info in sorted(dag_nodes.items())
        if isinstance(info, dict) and (nid == CHECK or info.get('kind') == 'Check')
    ]
    present_ids = {nid for nid, _ in check_nodes}
    declared_ids = (
        {dn.id for dn in dag_nodes_def if dn.kind == 'Check' or dn.id == CHECK}
        if dag_nodes_def is not None else present_ids
    )
    missing_checks = sorted(declared_ids - present_ids)
    malformed_check = dag_nodes.get(CHECK) is not None and not isinstance(dag_nodes.get(CHECK), dict)
    rows: list[dict[str, Any]] = []
    for cid, info in check_nodes:
        reasons = [str(r) for r in (info.get('reasons') or [])]
        has_over = any(r.endswith('_over') or '_over:' in r for r in reasons)
        ok = info.get('verdict') == 'Pass' and info.get('status') == 'Valid' and not has_over
        rows.append({
            'id': cid,
            'ok': ok,
            'verdict': str(info.get('verdict') or info.get('status') or 'Pending'),
            'reasons': reasons,
            'has_over': has_over,
        })
    budget_ok = (not missing_checks) and (not malformed_check) and all(r['ok'] for r in rows)
    return {'budget_ok': budget_ok, 'missing_checks': missing_checks, 'checks': rows}


def _valid_integration_result(res: Any) -> bool:
    """Validate an Integration execution/restoration result entry without risking AttributeError on malformed types (F3-03)."""
    if not isinstance(res, dict):
        return False
    gate = res.get('gate')
    if not isinstance(gate, dict) or gate.get('result') != 'Pass':
        return False
    meas = res.get('measurement')
    if not isinstance(meas, dict):
        return False
    checks = meas.get('checks')
    if not isinstance(checks, dict) or not checks:
        return False
    return all(v == 'Pass' for v in checks.values())


def evaluate_dag_completion(
    dag_run: dict[str, Any],
    *,
    dag_nodes_def: tuple[Node, ...] | None = None,
    status_only: bool = False,
) -> dict[str, Any]:
    """Single source of truth for pass/fail/budget-stop completion across oracle-dag CLI and PR CI (RA-04/RB-03/RA2-01/RB2-07/F3-03)."""
    if type(status_only) is not bool:
        raise ValueError('status_only must be a strict boolean')
    if not isinstance(dag_run, dict):
        return {
            'passed': False, 'budget_ok': False, 'compute_budget_stopped': False,
            'budget_stopped_works': [], 'unverified_works': [], 'unverified_integrations': [],
            'compute_budget_status': {},
        }
    dag_status = dag_run.get('dag_status')
    raw_nodes = dag_status.get('nodes') if isinstance(dag_status, dict) else None
    nodes = raw_nodes if isinstance(raw_nodes, dict) else {}
    chk_eval = evaluate_dag_check_nodes(nodes, dag_nodes_def=dag_nodes_def)
    budget_ok = bool(nodes) and chk_eval['budget_ok']
    raw_cbs = dag_run.get('compute_budget_status')
    cbs = raw_cbs if isinstance(raw_cbs, dict) else {}
    cbs_malformed = raw_cbs is not None and not isinstance(raw_cbs, dict)
    raw_bsw = dag_run.get('budget_stopped_works')
    budget_stopped_works = list(raw_bsw) if isinstance(raw_bsw, list) else []
    compute_budget_stopped = (
        cbs_malformed
        or bool(budget_stopped_works)
        or bool(cbs.get('hard_stop'))
        or cbs.get('status') in ('STOP', 'UNVERIFIED')
    )
    malformed_nodes = [nid for nid, info in sorted(nodes.items()) if not isinstance(info, dict)]
    declared_works = {dn.id for dn in dag_nodes_def if dn.kind == 'Work'} if dag_nodes_def is not None else set()
    present_works = {nid for nid, info in nodes.items() if isinstance(info, dict) and info.get('kind') == 'Work'}
    unverified_works = [
        wid for wid in sorted(declared_works | present_works)
        if not isinstance(nodes.get(wid), dict) or nodes[wid].get('status') != 'Valid'
    ]
    raw_failed = dag_run.get('failed_works')
    failed_works_ok = (raw_failed is None) or (isinstance(raw_failed, dict) and len(raw_failed) == 0)
    raw_ir = dag_run.get('integration_results')
    integ_results = raw_ir if isinstance(raw_ir, dict) else None
    integ_failed = (raw_ir is not None and integ_results is None) or (
        integ_results is not None and any(not _valid_integration_result(res) for res in integ_results.values())
    )
    # RA2-01 / RB2-02 / F3-03: Every declared or present non-G1 Integration must exist as Valid AND
    # (unless caller explicitly passes strict status_only=True) carry a valid passing integration_results entry;
    # NEVER trust a self-reported dag_run['status_only'] field to relax completion!
    declared_integs = (
        {dn.id for dn in dag_nodes_def if dn.kind == 'Integration' and dn.id != G1}
        if dag_nodes_def is not None else set()
    )
    present_integs = {
        nid for nid, info in nodes.items()
        if isinstance(info, dict) and info.get('kind') == 'Integration' and nid != G1
    }
    unverified_integrations: list[str] = []
    for iid in sorted(declared_integs | present_integs):
        info = nodes.get(iid)
        if not isinstance(info, dict) or info.get('kind') != 'Integration' or info.get('status') != 'Valid':
            unverified_integrations.append(iid)
            continue
        if not status_only:
            ires = integ_results.get(iid) if integ_results is not None else None
            if not _valid_integration_result(ires):
                unverified_integrations.append(iid)
    passed = (
        bool(nodes)
        and not malformed_nodes
        and failed_works_ok
        and budget_ok
        and not compute_budget_stopped
        and not unverified_works
        and not integ_failed
        and not unverified_integrations
    )
    return {
        'passed': passed,
        'budget_ok': budget_ok,
        'compute_budget_stopped': compute_budget_stopped,
        'budget_stopped_works': budget_stopped_works,
        'unverified_works': unverified_works,
        'unverified_integrations': unverified_integrations,
        'compute_budget_status': cbs,
    }


def evaluate_pre_hg1_dag(dag_run: dict[str, Any], nodes: tuple[Node, ...], *, integration_id: str | None) -> dict[str, Any]:
    """Use the real Work and physical checks. G1 is the L1 sentinel, not a budget verdict."""
    declared = tuple(n for n in nodes if n.id != G1)
    status = dag_run['dag_status']
    actual = {k: v for k, v in status['nodes'].items() if k != G1}
    result = evaluate_dag_completion(
        {**dag_run, 'dag_status': {**status, 'nodes': actual}}, dag_nodes_def=declared,
    )
    result['budget_ok'] &= any(n.kind == 'Check' or n.id == CHECK for n in declared)
    required = sorted(n.id for n in declared if n.kind == 'Work')
    # Structural joins are pending until implementation. Configured integration gates require a real result.
    result['passed'] = bool(
        not result['compute_budget_stopped'] and result['budget_ok'] and not result['unverified_works']
        and not dag_run['failed_works'] and sorted(dag_run['executed_works']) == required
        and (integration_id is None or (
            integration_id not in result['unverified_integrations']
            and _valid_integration_result(dag_run['integration_results'].get(integration_id))
        ))
    )
    return result
