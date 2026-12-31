"""Receipt restoration, bundle I/O, trial-ledger regret integration, and Meso transfer proposals."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any, Callable

from prism_core.bayesian_loop import evaluate_loop_regret
from prism_core.canonical import canonical, digest
from prism_core.chip_dag import (
    RECEIPT_BUNDLE_SCHEMA,
    build_integration_receipt,
    build_work_receipt,
    evaluate_dag_completion,
    propose_chip_meso_transfer,
)
from prism_core.dag import Node
from prism_core.work_contract import evaluate_integration_gate, evaluate_work_gate, resolve_top_integration_node
from .documents import file_hashes, load_json
from .git_snapshot import require_external
from .oracle_artifacts import collect_archived_artifacts_by_node, record_frontier_trace_event
from .toolchain_runner import verify_measurement_toolchain_provenance
from .trial_ledger import append_trial_record, load_trial_ledger


def _contract_and_design_digests(
    nodes: tuple[Node, ...], frozen_files: dict[str, bytes], candidate_files: dict[str, bytes], plan: dict[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    """Compute canonical digests for frozen governance contracts and candidate Work write scopes."""
    contract_digests: dict[str, str] = {}
    if 'governance/contract.json' in frozen_files:
        contract_digests['C_if'] = digest(file_hashes({'governance/contract.json': frozen_files['governance/contract.json']}))
    if 'governance/floorplan.yaml' in frozen_files:
        contract_digests['C_floorplan'] = digest(file_hashes({'governance/floorplan.yaml': frozen_files['governance/floorplan.yaml']}))
    design_digests: dict[str, str] = {}
    for node in nodes:
        if node.kind == 'Work':
            scope = plan['subagent_tasks'][node.id]['write_scope']
            blobs = {k: candidate_files[k] for k in scope if k in candidate_files}
            design_digests[node.id] = digest(file_hashes(blobs))
    return contract_digests, design_digests


def load_receipt_bundle(
    root_path: Path,
    receipts_in: Path | str | None,
    *,
    bound: tuple[Any, ...] | None = None,
    expected_epoch: int | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Load an external Work/Integration receipt bundle if present and validate its schema and Epoch."""
    active_receipts: dict[str, dict[str, Any]] = {}
    active_integration_receipts: dict[str, dict[str, Any]] = {}
    receipt_archived_artifacts: dict[str, dict[str, Any]] = {}
    if receipts_in is None:
        return active_receipts, active_integration_receipts, receipt_archived_artifacts
    in_path = Path(receipts_in)
    require_external(root_path, in_path)
    if in_path.exists():
        bundle = load_json(in_path)
        if not isinstance(bundle, dict) or bundle.get('schema') != RECEIPT_BUNDLE_SCHEMA:
            raise ValueError('unsupported Work receipts bundle schema')
        if expected_epoch is not None and bundle.get('epoch') != int(expected_epoch):
            return {}, {}, {}
        if bound:
            from .pre_hg1_ledger import compute_runtime_hmac
            auth = bundle.pop('verified_distribution', None)
            if auth != compute_runtime_hmac(b'prism-work-reuse-v1:', dict(subject=list(bound), bundle=bundle)):
                return {}, {}, {}
        active_receipts = dict(bundle.get('receipts') or {})
        active_integration_receipts = dict(bundle.get('integration_receipts') or {})
        if isinstance(bundle.get('archived_artifacts'), dict):
            receipt_archived_artifacts = dict(bundle['archived_artifacts'])
    return active_receipts, active_integration_receipts, receipt_archived_artifacts


def write_receipt_bundle(
    root_path: Path, receipts_out: Path | str | None, *, epoch: int, oracle_tree_sha256: str,
    active_receipts: dict[str, dict[str, Any]], active_integration_receipts: dict[str, dict[str, Any]],
    work_results: dict[str, dict[str, Any]], integration_results: dict[str, dict[str, Any]],
    bound: tuple[Any, ...] | None = None,
    final_dag: dict[str, Any] | None = None,
    receipt_archived_artifacts: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Persist canonical Work/Integration receipts and archived artifact metadata outside the chip repo."""
    if receipts_out is None:
        return
    out_path = Path(receipts_out)
    require_external(root_path, out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    dag_nodes = (final_dag.get('nodes') or {}) if isinstance(final_dag, dict) else None
    valid_work_receipts = (
        {wid: rec for wid, rec in active_receipts.items() if (dag_nodes.get(wid) or {}).get('status') == 'Valid'}
        if dag_nodes is not None else dict(active_receipts)
    )
    valid_integration_receipts = (
        {nid: rec for nid, rec in active_integration_receipts.items() if (dag_nodes.get(nid) or {}).get('status') == 'Valid'}
        if dag_nodes is not None else dict(active_integration_receipts)
    )
    archived_by_node = collect_archived_artifacts_by_node(work_results, integration_results, require_dict=True)
    # RB-06: Preserve archived_artifacts metadata for Valid nodes on --status-only / resumed writes.
    for nid, meta in (receipt_archived_artifacts or {}).items():
        if nid not in archived_by_node and isinstance(meta, dict):
            if dag_nodes is None or (dag_nodes.get(nid) or {}).get('status') == 'Valid':
                archived_by_node[nid] = meta
    if dag_nodes is not None:
        archived_by_node = {k: v for k, v in archived_by_node.items() if (dag_nodes.get(k) or {}).get('status') == 'Valid'}
    bundle_out = {
        'schema': RECEIPT_BUNDLE_SCHEMA,
        'epoch': int(epoch),
        'oracle_tree_sha256': oracle_tree_sha256,
        'receipts': valid_work_receipts,
        **({'integration_receipts': valid_integration_receipts} if valid_integration_receipts else {}),
        **({'archived_artifacts': archived_by_node} if archived_by_node else {}),
    }
    if bound is not None:
        from .pre_hg1_ledger import compute_runtime_hmac
        bundle_out['verified_distribution'] = compute_runtime_hmac(b'prism-work-reuse-v1:', dict(subject=list(bound), bundle=bundle_out))
    out_path.write_bytes(canonical(bundle_out) + b'\n')


def load_evi_priorities(
    trial_ledger: Path | str | None, root_path: Path, *, epoch: int, work_ids: list[str],
) -> dict[str, int]:
    """Assign higher frontier scheduling priority to Works whose most recent epoch trial failed."""
    evi_by_work: dict[str, int] = {}
    if trial_ledger is None or not Path(trial_ledger).exists():
        return evi_by_work
    prior_trials = [r for r in load_trial_ledger(Path(trial_ledger), chip_root=root_path) if r['epoch'] == epoch]
    for wid in work_ids:
        w_hist = [r for r in prior_trials if r['work'] == wid]
        if w_hist and w_hist[-1]['result'] == 'Fail':
            evi_by_work[wid] = 1000
    return evi_by_work


def record_work_receipt_or_failure(
    *, work_id: str, res: dict[str, Any], plan: dict[str, Any], budget: dict[str, Any],
    oracle_sha: str, design_sha: str, recorded_inputs: dict[str, Any],
    active_receipts: dict[str, dict[str, Any]], failed_works: dict[str, dict[str, Any]],
) -> bool:
    """Store a verified Work receipt on Pass or evict stale receipts and register failure on Fail."""
    passed = bool(res['gate']['result'] == 'Pass')
    if passed:
        active_receipts[work_id] = build_work_receipt(
            epoch=plan['epoch'], work_id=work_id, oracle_tree_sha256=oracle_sha, design_sha256=design_sha,
            recorded_inputs=recorded_inputs, measurement=res['measurement'], plan=plan, budget_doc=budget,
        )
    else:
        active_receipts.pop(work_id, None)
        failed_works[work_id] = res
    return passed


def _try_restore_single_work(
    *, work_id: str, active_receipts: dict[str, dict[str, Any]], receipt_archived_artifacts: dict[str, dict[str, Any]],
    plan: dict[str, Any], budget: dict[str, Any], design_digests: dict[str, str],
    toolchain_env: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    rec_env = active_receipts.get(work_id)
    if not (isinstance(rec_env, dict) and isinstance(rec_env.get('receipt'), dict)):
        return None
    rec_body = rec_env['receipt']
    if rec_body.get('epoch') != int(plan['epoch']):
        return None
    meas = rec_body.get('measurement')
    if not isinstance(meas, dict):
        return None
    try:
        gate_eval = evaluate_work_gate(plan, budget, meas)
        if toolchain_env is not None:
            expected_prov = toolchain_env.get('provenance') if 'provenance' in toolchain_env else toolchain_env
            verify_measurement_toolchain_provenance(meas, expected_prov, require_provenance=True)
    except ValueError:
        return None
    if gate_eval['result'] != 'Pass':
        return None
    w_entry: dict[str, Any] = {
        'work': work_id, 'measurement': meas, 'measurement_sha256': gate_eval['measurement_sha256'],
        'gate': gate_eval, 'dut_sha256': str(rec_body.get('design_sha256') or design_digests[work_id]),
        'reused': True, 'receipt_sha256': str(rec_env.get('receipt_sha256') or ''),
    }
    if work_id in receipt_archived_artifacts:
        w_entry['archived_artifacts'] = receipt_archived_artifacts[work_id]
    return w_entry


def restore_reused_works(
    *, work_ids: list[str], reused_set: set[str], work_results: dict[str, dict[str, Any]],
    active_receipts: dict[str, dict[str, Any]], failed_works: dict[str, dict[str, Any]],
    receipt_archived_artifacts: dict[str, dict[str, Any]], initial_dag: dict[str, Any],
    plan: dict[str, Any], budget: dict[str, Any], oracle_sha: str, design_digests: dict[str, str],
    admit_work: Callable[[str], bool], execute_work: Callable[[str], dict[str, Any]],
    mark_budget_stopped: Callable[[str], None], toolchain_env: dict[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    """P1-03 / RC-05: Reconstruct validated ``work_results`` from reused receipts or fall back to re-execution."""
    for wid in [w for w in work_ids if w in reused_set]:
        if wid in work_results:
            continue
        restored = _try_restore_single_work(
            work_id=wid, active_receipts=active_receipts, receipt_archived_artifacts=receipt_archived_artifacts,
            plan=plan, budget=budget, design_digests=design_digests, toolchain_env=toolchain_env,
        )
        if restored is not None:
            work_results[wid] = restored
            continue
        active_receipts.pop(wid, None)
        reused_set.discard(wid)
        if not admit_work(wid):
            mark_budget_stopped(wid)
            continue
        res = execute_work(wid)
        if res.get('__budget_stopped__'):
            mark_budget_stopped(wid)
            continue
        work_results[wid] = res
        record_work_receipt_or_failure(
            work_id=wid, res=res, plan=plan, budget=budget, oracle_sha=oracle_sha,
            design_sha=design_digests[wid], recorded_inputs=initial_dag['nodes'][wid]['inputs'],
            active_receipts=active_receipts, failed_works=failed_works,
        )
    executed_works = [w for w in work_ids if w in work_results and w not in reused_set]
    reused_works = [w for w in work_ids if w in reused_set]
    return executed_works, reused_works


def _try_restore_integration(
    *, ig_node: str, ig_state: dict[str, Any], active_integration_receipts: dict[str, dict[str, Any]],
    receipt_archived_artifacts: dict[str, dict[str, Any]], plan: dict[str, Any],
    toolchain_env: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not (ig_state.get('status') == 'Valid' and ig_node in active_integration_receipts):
        return None
    ig_env = active_integration_receipts.get(ig_node)
    if isinstance(ig_env, dict) and isinstance(ig_env.get('receipt'), dict):
        if ig_env['receipt'].get('epoch') != int(plan['epoch']):
            active_integration_receipts.pop(ig_node, None)
            return None
        ig_meas = ig_env['receipt'].get('measurement')
        if isinstance(ig_meas, dict):
            try:
                ig_gate = evaluate_integration_gate(plan, ig_meas)
                if toolchain_env is not None:
                    expected_prov = toolchain_env.get('provenance') if 'provenance' in toolchain_env else toolchain_env
                    verify_measurement_toolchain_provenance(ig_meas, expected_prov, require_provenance=True)
            except ValueError:
                ig_gate = None
            if ig_gate is not None and ig_gate['result'] == 'Pass':
                ig_entry: dict[str, Any] = {
                    'node': ig_node, 'measurement': ig_meas, 'measurement_sha256': ig_gate['measurement_sha256'],
                    'gate': ig_gate, 'reused': True, 'receipt_sha256': str(ig_env.get('receipt_sha256') or ''),
                }
                if ig_node in receipt_archived_artifacts:
                    ig_entry['archived_artifacts'] = receipt_archived_artifacts[ig_node]
                return ig_entry
    active_integration_receipts.pop(ig_node, None)
    return None


def resolve_integration_gate(
    *, plan: dict[str, Any], final_dag: dict[str, Any], oracle_sha: str,
    active_integration_receipts: dict[str, dict[str, Any]], receipt_archived_artifacts: dict[str, dict[str, Any]],
    admit_integration: Callable[[str], bool], execute_integration: Callable[[str], dict[str, Any]],
    mark_budget_stopped: Callable[[str], None], reevaluate_dag: Callable[[dict[str, list[str]]], dict[str, Any]],
    toolchain_env: dict[str, Any] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """F-21 / P1-03 / RB-02 / RC-05: Restore a valid Integration receipt or execute the top Integration Gate."""
    integration_results: dict[str, dict[str, Any]] = {}
    integration_failures: dict[str, list[str]] = {}
    if not isinstance(plan.get('integration_gate'), dict):
        return integration_results, final_dag
    ig_node = str(resolve_top_integration_node(plan, require_unambiguous=True))
    ig_state = (final_dag.get('nodes') or {}).get(ig_node)
    if not (isinstance(ig_state, dict) and ig_state.get('unlocked')):
        if isinstance(ig_state, dict) and ig_state.get('status') == 'Stale':
            active_integration_receipts.pop(ig_node, None)
        return integration_results, final_dag

    restored = _try_restore_integration(
        ig_node=ig_node, ig_state=ig_state, active_integration_receipts=active_integration_receipts,
        receipt_archived_artifacts=receipt_archived_artifacts, plan=plan, toolchain_env=toolchain_env,
    )
    if restored is not None:
        integration_results[ig_node] = restored
        return integration_results, final_dag
    active_integration_receipts.pop(ig_node, None)
    if not admit_integration(ig_node):
        mark_budget_stopped(ig_node)
        return integration_results, final_dag

    ig_res = execute_integration(ig_node)
    integration_results[ig_node] = ig_res
    if ig_res['gate']['result'] == 'Pass':
        active_integration_receipts[ig_node] = build_integration_receipt(
            epoch=plan['epoch'], node_id=ig_node, oracle_tree_sha256=oracle_sha,
            recorded_inputs=dict(ig_state['inputs']), measurement=ig_res['measurement'], plan=plan,
        )
    else:
        active_integration_receipts.pop(ig_node, None)
        integration_failures[ig_node] = list(ig_res['gate']['reasons'])
    return integration_results, reevaluate_dag(integration_failures)


def _build_meso_siblings(
    *, work_id: str, gate: dict[str, Any], budget: dict[str, Any],
    compiled_graph: dict[str, Any], all_epoch_trials: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build candidate Meso donor sibling descriptors for loop regret evaluation."""
    worst_ax = min(gate['margins'], key=lambda k: gate['margins'][k])
    est_map = budget.get('estimates') or {}
    eco_cfg = budget.get('eco') or {}
    raw_pairs = (eco_cfg.get('allowed_pairs') if isinstance(eco_cfg, dict) and 'allowed_pairs' in eco_cfg else budget.get('pairs')) or []
    allowed_sets = [set(p) for p in raw_pairs if isinstance(p, list) and len(p) == 2]
    max_per_pair = min(2, int((eco_cfg.get('max_transfers_per_pair') if isinstance(eco_cfg, dict) else None) or budget.get('max_eco_per_pair') or 2))
    eco_hist = list(budget.get('eco_history') or budget.get('history') or [])
    siblings: list[dict[str, Any]] = []
    for sib_id, sib_alloc in sorted(budget['allocations'].items()):
        if sib_id == work_id or worst_ax not in sib_alloc:
            continue
        pair_uses = sum(1 for h in eco_hist if isinstance(h, list) and set(h) == {sib_id, work_id})
        pair_ok = ({sib_id, work_id} in allowed_sets) and (pair_uses < max_per_pair)
        sib_passes = [r for r in all_epoch_trials if r['work'] == sib_id and r['result'] == 'Pass']
        if sib_passes and worst_ax in sib_passes[-1]['margins']:
            sib_est = int(sib_alloc[worst_ax]) - int(sib_passes[-1]['margins'][worst_ax])
            meas_done = True
        elif isinstance(est_map.get(sib_id), dict) and worst_ax in est_map[sib_id]:
            sib_est = int(est_map[sib_id][worst_ax])
            meas_done = False
        else:
            sib_est = int(sib_alloc[worst_ax])
            meas_done = False
        stale_union = set(compiled_graph['works'][work_id]['transitive_dependents']) | set(compiled_graph['works'][sib_id]['transitive_dependents'])
        siblings.append({
            'work': sib_id, 'allocation': int(sib_alloc[worst_ax]), 'estimate': sib_est,
            'measured_complete': meas_done, 'pair_allowed': pair_ok, 'stale_nodes': max(1, len(stale_union)),
        })
    return siblings


def record_work_trial_and_regret(
    *, trial_ledger: Path | str, root_path: Path, plan: dict[str, Any], budget: dict[str, Any],
    compiled_graph: dict[str, Any], work_id: str, frozen_commit: str, candidate_commit: str,
    dut_sha256: str, oracle_tree_sha256: str, changed_files: list[str],
    gate: dict[str, Any], measurement: dict[str, Any],
) -> dict[str, Any]:
    """Append a Work trial record to the external hash-chained ledger and compute Bayesian loop regret."""
    tl_path = Path(trial_ledger)
    rec = append_trial_record(
        tl_path, epoch=plan['epoch'], work=work_id, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
        dut_sha256=dut_sha256, oracle_tree_sha256=oracle_tree_sha256, changed_files=changed_files,
        result=gate['result'], reasons=gate['reasons'], margins=gate['margins'],
        metrics=measurement['metrics'], chip_root=root_path,
    )
    all_epoch_trials = [r for r in load_trial_ledger(tl_path, chip_root=root_path) if r['epoch'] == plan['epoch']]
    history = [r for r in all_epoch_trials if r['work'] == work_id]
    alloc = budget['allocations'][work_id]
    trial_series = []
    for idx_h, h_rec in enumerate(history):
        non_budget_fail = any(not r.startswith('budget_exceeded:') for r in h_rec['reasons'])
        ppms = [int(round((int(rem) * 1_000_000) / max(1, int(alloc.get(ax, 1))))) for ax, rem in h_rec['margins'].items()]
        w_ppm = -200_000 if non_budget_fail else (min(ppms) if ppms else (150_000 if h_rec['result'] == 'Pass' else -150_000))
        trial_series.append({
            'trial_id': h_rec['trial_id'], 'result': h_rec['result'],
            'worst_margin_ppm': w_ppm, 'is_current': idx_h == len(history) - 1,
        })
    cur_w_ppm = trial_series[-1]['worst_margin_ppm']
    deficit_amt = max(0, max((-int(v) for v in gate['margins'].values()), default=0))
    siblings = (
        _build_meso_siblings(work_id=work_id, gate=gate, budget=budget, compiled_graph=compiled_graph, all_epoch_trials=all_epoch_trials)
        if deficit_amt > 0 else []
    )
    loop_advice = evaluate_loop_regret(
        specs=[{'id': work_id, 'name': f'{work_id} worst constraint', 'block': work_id, 'tier': 'hard', 'margin_ppm': cur_w_ppm}],
        trials=trial_series,
        hard_blocker_count=0 if gate['result'] == 'Pass' else 1,
        pending_check_count=0,
        budget_state={
            'attempts_used': len(history),
            'attempts_max': int(plan['subagent_tasks'][work_id]['max_attempts']),
        },
        meso_siblings=siblings, deficit_amount=deficit_amt, fidelity_override='full_pex',
        regret_policy=plan.get('regret_policy'),
    )
    return {'trial_record_sha256': rec['record_sha256'], 'trial_index': rec['trial_index'], 'loop_advice': loop_advice}


def propose_meso_transfers_for_failures(
    *, nodes: tuple[Node, ...], plan: dict[str, Any], budget: dict[str, Any], final_dag: dict[str, Any],
    work_ids: list[str], failed_works: dict[str, dict[str, Any]], active_receipts: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Propose deterministic Meso Level-1 budget transfers for budget-only Work failures."""
    meso_proposals: list[dict[str, Any]] = []
    for wid, f_res in sorted(failed_works.items()):
        f_reasons = f_res['gate']['reasons']
        if not f_reasons or not all(r.startswith('budget_exceeded:') for r in f_reasons):
            continue
        usage = dict(f_res['measurement']['budget_usage'])
        candidates_for_w: list[dict[str, Any]] = []
        for donor_id in work_ids:
            if donor_id == wid or donor_id not in active_receipts:
                continue
            donor_usage = active_receipts[donor_id]['receipt']['budget_usage']
            demand_payload = {**usage, **{f'__donor_measured_{ax}__': int(val) for ax, val in donor_usage.items()}}
            candidates_for_w.append(propose_chip_meso_transfer(
                nodes=nodes, plan=plan, budget_doc=budget, dag_status=final_dag,
                receiver=wid, donor=donor_id, demand_usage=demand_payload,
            ))
        if candidates_for_w:
            candidates_for_w.sort(key=lambda p: (0 if p['level'] == 1 else p['level'], -int(p.get('net_regret_reduction_points', -10**9)), p['pair'][0]))
            meso_proposals.append(candidates_for_w[0])
    return meso_proposals


@dataclass
class DagRunState:
    """Shared state container passed across DAG scheduler loops."""

    nodes: tuple[Node, ...]
    plan: dict[str, Any]
    budget: dict[str, Any]
    compiled_graph: dict[str, Any]
    work_ids: list[str]
    oracle_sha: str
    design_digests: dict[str, str]
    active_receipts: dict[str, dict[str, Any]]
    accountant: Any
    emitter: Any
    eval_dag: Callable[[], dict[str, Any]]
    worker: Callable[[str], dict[str, Any]]
    t0_ns: int
    reused_set: set[str] = field(default_factory=set)
    work_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    failed_works: dict[str, dict[str, Any]] = field(default_factory=dict)
    quarantined_works: dict[str, list[str]] = field(default_factory=dict)
    budget_stopped_works: list[str] = field(default_factory=list)
    frontier_trace: list[dict[str, Any]] = field(default_factory=list)

    def elapsed_ms(self) -> int:
        return max(0, (time.monotonic_ns() - self.t0_ns) // 1_000_000)

    def trace(self, wid: str, resolution: str, admitted_ms: int, completed_ms: int, **kwargs: Any) -> None:
        record_frontier_trace_event(
            self.frontier_trace, compiled_graph=self.compiled_graph, work_id=wid,
            resolution=resolution, admitted_ms=admitted_ms, completed_ms=completed_ms, **kwargs,
        )

    def mark_budget_stopped(self, wid: str) -> None:
        if wid not in self.budget_stopped_works:
            self.budget_stopped_works.append(wid)
            now = self.elapsed_ms()
            self.trace(wid, 'budget_stopped', now, now, emitter=None)


def evaluate_pr_ci_work_verdict(
    dag_run: dict[str, Any], *, dag_nodes_def: tuple[Any, ...] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Fail-closed PR CI verdict delegated to Core `evaluate_dag_completion` (RA-04/RB-03/F3-03)."""
    comp = evaluate_dag_completion(dag_run, dag_nodes_def=dag_nodes_def, status_only=False)
    cbs = comp['compute_budget_status']
    extra: dict[str, Any] = {'compute_budget_status': cbs}
    if comp['budget_stopped_works']:
        extra['budget_stopped_works'] = comp['budget_stopped_works']
    if comp['unverified_works']:
        extra['unverified_works'] = comp['unverified_works']
    if comp['unverified_integrations']:
        extra['unverified_integrations'] = comp['unverified_integrations']
    if comp['compute_budget_stopped']:
        extra['stop_reasons'] = list(dict.fromkeys(['budget_stopped', *(cbs.get('violations') or [])]))
    return comp['passed'], extra


def execute_timed_dag_work(
    *, root_path: Path, work_id: str, plan: dict[str, Any], budget: dict[str, Any], compiled_graph: dict[str, Any],
    frozen_commit: str, candidate_commit: str, frozen_files: dict[str, bytes], candidate_files: dict[str, bytes],
    changed_files: list[str], oracle_sha: str, timeout: int, art_out_path: Path | None,
    accountant: Any, trial_ledger: Path | str | None, exec_work_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Execute one DAG Work attempt, re-checking budget before launch and recording monotonic usage."""
    if not accountant.recheck_before_exec(work_id):
        return {'__budget_stopped__': True}
    overlay = list(compiled_graph['works'][work_id]['overlay_write_scope'])
    try:
        res = exec_work_fn(
            work_id=work_id, plan=plan, budget=budget, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
            frozen_files=frozen_files, candidate_files=candidate_files, overlay_scopes=overlay,
            timeout=timeout, artifacts_out=art_out_path,
        )
        if trial_ledger is not None:
            with accountant.lock:
                accountant.pending_trials.add(work_id)
    except Exception as exc:
        with accountant.lock:
            accountant.failed_oracles.append(exc)
        raise
    finally:
        w_cpu_ms = accountant.charges[work_id].completed()
        with accountant.lock:
            charge = accountant.charges[work_id]
            accountant.record_completion_locked(work_id, w_cpu_ms, is_work=charge.attempted)
    if trial_ledger is not None:
        own_changed = [f for f in changed_files if f in set(plan['subagent_tasks'][work_id]['write_scope'])]
        with accountant.lock:
            append_trial_record(
                Path(trial_ledger), epoch=plan['epoch'], work=work_id, frozen_commit=frozen_commit,
                candidate_commit=candidate_commit, dut_sha256=res['dut_sha256'], oracle_tree_sha256=oracle_sha,
                changed_files=own_changed, result=res['gate']['result'], reasons=res['gate']['reasons'],
                margins=res['gate']['margins'], metrics=res['measurement']['metrics'], chip_root=root_path,
            )
            accountant.pending_trials.remove(work_id)
    return res


def execute_timed_dag_integration(
    *, node_id: str, plan: dict[str, Any], frozen_commit: str, candidate_commit: str,
    frozen_files: dict[str, bytes], candidate_files: dict[str, bytes], union_scope: list[str],
    timeout: int, art_out_path: Path | None, accountant: Any, exec_integ_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Execute one DAG Integration Gate attempt and record monotonic CPU usage."""
    try:
        return exec_integ_fn(
            node_id=node_id, plan=plan, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
            frozen_files=frozen_files, candidate_files=candidate_files, union_scope=union_scope,
            timeout=timeout, artifacts_out=art_out_path,
        )
    except Exception as exc:
        with accountant.lock:
            accountant.failed_oracles.append(exc)
        raise
    finally:
        ig_cpu_ms = accountant.charges[node_id].completed()
        with accountant.lock:
            accountant.record_completion_locked(node_id, ig_cpu_ms, is_work=False)
