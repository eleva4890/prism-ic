"""Isolated chip-agnostic Oracle executor bound strictly to HG1-frozen verify/ trees."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import os
from pathlib import Path
import time
from typing import Any, Callable

from prism_core.assurance import independent_reviewer
from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from prism_core.chip_dag import evaluate_chip_dag, parallel_work_waves
from prism_core.dag import Node, compile_dag
from prism_core.graph_compiler import (
    admit_frontier_ready, compile_execution_graph, complete_frontier_work, frontier_is_settled, init_frontier_state,
)
from prism_core.plan import PLAN_PATH, require_chip_release_epoch, validate_plan
from prism_core.work_contract import evaluate_work_gate, validate_oracle_path
from . import approval
from .documents import file_hashes, parse_dag, parse_json, parse_quantities
from .git_snapshot import Revision, commit_parents
from .oracle_cpu import Samples, observe
from .oracle_artifacts import (
    ARTIFACT_MANIFEST_SCHEMA as ARTIFACT_MANIFEST_SCHEMA,
    _collect_and_archive_artifacts as _collect_and_archive_artifacts,
    init_progress_emitter, validate_artifacts_out_dir, write_artifact_manifest,
)
from .oracle_receipts import (
    DagRunState,
    _contract_and_design_digests as _contract_and_design_digests,
    evaluate_pr_ci_work_verdict, execute_timed_dag_integration, execute_timed_dag_work,
    load_evi_priorities, load_receipt_bundle, propose_meso_transfers_for_failures,
    record_work_receipt_or_failure, record_work_trial_and_regret,
    resolve_integration_gate, restore_reused_works, write_receipt_bundle,
)
from .oracle_sandbox import (
    FIXTURES_PREFIX as FIXTURES_PREFIX, GOVERNANCE_PREFIX as GOVERNANCE_PREFIX, BudgetAccountant,
    _exec_oracle as _exec_oracle, _execute_integration_in_isolated_scratch as _execute_integration_in_isolated_scratch,
    _execute_work_in_isolated_scratch as _execute_work_in_isolated_scratch,
    _load_budget_accounting as _load_budget_accounting, _merge_budget_statuses as _merge_budget_statuses,
    _oracle_runtime_files as _oracle_runtime_files, _resolve_budget_paths as _resolve_budget_paths,
    _write_budget_accounting as _write_budget_accounting, _write_tree as _write_tree,
    materialize_optional_patch, run_l1_oracle as run_l1_oracle, run_work_sandbox_once, verify_write_scope as verify_write_scope,
)
from .oracle_tree import ORACLE_PREFIX as ORACLE_PREFIX, oracle_tree_digest as oracle_tree_digest
from .progress import ProgressEmitter
from .work_ledger import exclusive_work_ledgers
from .toolchain_runner import resolve_oracle_toolchain_env

def _verify_hg1_freeze(
    root_path: Path | str, *, repo_id: int | None, freeze_attestation: Path | str | None, allow_unfrozen_dry_run: bool,
    frozen_commit: str, work_ids: list[str], frozen_files: dict[str, bytes],
    status_only: bool = False, context_label: str = 'Work',
) -> bool:
    """Enforce HG1 freeze attestation or oracle freeze verification unless dry-run / status-only."""
    eff_attestation: Path | str | None = freeze_attestation or (
        os.environ.get('PRISM_FREEZE_ATTESTATION', '').strip() or None if repo_id is not None else None
    )
    if repo_id is not None:
        if allow_unfrozen_dry_run:
            raise ValueError('cannot combine --repo-id with --dry-run-unfrozen')
        require_chip_release_epoch(parse_json(frozen_files[PLAN_PATH])['epoch'])
        root_dir = Path(root_path)
        for wid in work_ids:
            if eff_attestation is not None:
                approval.verify_freeze_attestation(
                    root_dir, eff_attestation, repo_id=repo_id, merged=frozen_commit, work_id=wid, frozen_files=frozen_files,
                )
            else:
                approval.verify_oracle_freeze(root_dir, repo_id, frozen_commit, wid)
        return True
    if not allow_unfrozen_dry_run and not status_only:
        raise ValueError(
            f'HG1 Freeze required before {context_label} execution: pass --repo-id '
            '(and --freeze-attestation when running as prism-worker) or --dry-run-unfrozen for non-authoritative local diagnostics'
        )
    return False

def _load_frozen_governance(
    frozen_files: dict[str, bytes], *, timeout: int | None, include_models: bool = False,
    duration_hints_ms: dict[str, int] | None = None,
) -> tuple[tuple[Node, ...], dict[str, Any], dict[str, Any], int, dict[str, Any]]:
    """Parse frozen DAG/budget/plan governance docs and compile the execution graph."""
    nodes = compile_dag(parse_dag(frozen_files['governance/dag.yaml']))
    budget = parse_quantities(frozen_files['governance/budget.yaml'])
    plan = parse_json(frozen_files[PLAN_PATH])
    eff_timeout = int((plan.get('timeouts') or {}).get('oracle_sec', 120)) if timeout is None else int(timeout)
    models_cfg = None
    if include_models and 'prism.json' in frozen_files:
        p_doc = parse_json(frozen_files['prism.json'])
        if isinstance(p_doc, dict) and isinstance(p_doc.get('models'), dict):
            models_cfg = p_doc['models']
    compiled = compile_execution_graph(nodes, plan, budget, models=models_cfg, duration_hints_ms=duration_hints_ms)
    return nodes, budget, plan, eff_timeout, compiled

def run_work_oracle(
    root: Path | str, frozen_revision: str, candidate_revision: str, work_id: str, *,
    repo_id: int | None = None, freeze_attestation: Path | str | None = None, allow_unfrozen_dry_run: bool = False,
    expected_oracle_sha256: str | None = None, trial_ledger: Path | str | None = None,
    budget_ledger: Path | str | None = None, spent_usd_cents: int | None = None, spent_tokens: int | None = None,
    usage_verified: bool = True, artifacts_out: Path | str | None = None, timeout: int | None = None,
    patch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute HG1-frozen verify/ oracle against a write_scope-checked Work candidate."""
    frozen_commit = commit_sha(frozen_revision)
    parent_commit = commit_sha(candidate_revision)
    frozen_files = Revision.at(root, frozen_commit).read_head()
    freeze_verified = _verify_hg1_freeze(
        root, repo_id=repo_id, freeze_attestation=freeze_attestation, allow_unfrozen_dry_run=allow_unfrozen_dry_run,
        frozen_commit=frozen_commit, work_ids=[work_id], frozen_files=frozen_files, context_label='Work',
    )

    _nodes, budget, plan, eff_timeout, compiled_graph = _load_frozen_governance(frozen_files, timeout=timeout)
    plan_sha = compiled_graph['plan_sha256']

    if work_id not in plan['atomic_gates']:
        raise ValueError(f'unknown work_id in frozen plan: {work_id}')
    oracle_cmd = plan['atomic_gates'][work_id].get('oracle_cmd')
    if not oracle_cmd:
        raise ValueError(f'frozen plan missing atomic_gates.{work_id}.oracle_cmd')
    validate_oracle_path(oracle_cmd)
    if oracle_cmd not in frozen_files:
        raise ValueError(f'frozen commit missing oracle: {oracle_cmd}')

    oracle_sha = oracle_tree_digest(frozen_files)
    if expected_oracle_sha256 is not None and hex_digest(expected_oracle_sha256, 'expected_oracle_sha256') != oracle_sha:
        raise ValueError('oracle tree hash mismatch against HG1 freeze')

    root_path = Path(root)
    with exclusive_work_ledgers(root_path, budget_ledger, trial_ledger) as session:
        accountant = BudgetAccountant(
            root_path=root_path, plan=plan, work_ids=[work_id], budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            spent_usd_cents=spent_usd_cents, spent_tokens=spent_tokens, usage_verified=usage_verified,
        )
        accountant.require_single_work_admissible(work_id)

        candidate_commit, patch_sha = materialize_optional_patch(root, parent_commit, patch, plan=plan, work_id=work_id)
        candidate_files = Revision.at(root, candidate_commit).read_head()
        scope = plan['subagent_tasks'][work_id]['write_scope']
        changed = verify_write_scope(frozen_files, candidate_files, scope)
        tc_env = resolve_oracle_toolchain_env(frozen_files)
        art_out_path = validate_artifacts_out_dir(root_path, artifacts_out)
        launched_t0: list[int] = []
        exec_cpu_ms: int | None = None
        session.begin()
        failed = True
        compute_budget_status: dict[str, Any] = {}
        try:
            measurement, exec_cpu_ms, archived_info = run_work_sandbox_once(
                work_id=work_id, oracle_cmd=oracle_cmd, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
                frozen_files=frozen_files, candidate_files=candidate_files, scope=scope,
                timeout=eff_timeout, toolchain_env=tc_env, art_out_path=art_out_path,
                exec_fn=_exec_oracle, launched_t0=launched_t0,
            )
            gate = evaluate_work_gate(plan, budget, measurement)
            if gate['work'] != work_id:
                raise ValueError('oracle returned measurement for a different work_id')
            failed = False
        finally:
            if launched_t0:
                rec_ms = exec_cpu_ms if exec_cpu_ms is not None else max(0, (time.monotonic_ns() - launched_t0[0]) // 1_000_000)
                compute_budget_status = accountant.record_single_work_completion(work_id, rec_ms)
            if failed:
                session.finish()  # accounted exception before any trial was produced

        scope_blobs = {k: candidate_files[k] for k in scope if k in candidate_files}
        dut_sha = measurement['artifacts'].get('dut_netlist') or measurement['artifacts'].get('dut') or digest(file_hashes(scope_blobs))
        out: dict[str, Any] = {
            'work': work_id, 'frozen_commit': frozen_commit, 'candidate_commit': candidate_commit,
            **({'parent_commit': parent_commit, 'patch_sha256': patch_sha} if patch_sha is not None else {}),
            'freeze_verified': freeze_verified, 'work_released': freeze_verified,
            'plan_sha256': plan_sha, 'oracle_cmd': oracle_cmd, 'oracle_tree_sha256': oracle_sha,
            'dut_sha256': dut_sha, 'changed_files': changed, 'gate': gate,
            'measurement': measurement, 'compute_budget_status': compute_budget_status,
        }
        if tc_env is not None:
            out['toolchain_provenance'] = tc_env['provenance']
        if archived_info is not None:
            out['archived_artifacts'] = archived_info
        if trial_ledger is not None:
            out.update(record_work_trial_and_regret(
                trial_ledger=trial_ledger, root_path=root_path, plan=plan, budget=budget, compiled_graph=compiled_graph,
                work_id=work_id, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
                dut_sha256=dut_sha, oracle_tree_sha256=oracle_sha, changed_files=changed,
                gate=gate, measurement=measurement, eff_usd=accountant.eff_usd,
            ))
        return out

def _run_frontier_scheduler(ctx: DagRunState, *, max_workers: int, evi_by_work: dict[str, int]) -> None:
    """Execute ready Works asynchronously via the Dependency-Frontier scheduler."""
    f_state = init_frontier_state(ctx.compiled_graph)
    admitted_at: dict[str, int] = {}
    recorded_inputs: dict[str, dict[str, Any]] = {}
    in_flight: dict[Future[dict[str, Any]], str] = {}

    with ThreadPoolExecutor(max_workers=int(max_workers)) as pool:
        while not frontier_is_settled(f_state):
            cur_dag = ctx.eval_dag()
            step = admit_frontier_ready(ctx.compiled_graph, f_state, cur_dag, max_workers=int(max_workers), evi_by_work=evi_by_work)
            now_ms = ctx.elapsed_ms()
            for ec_wid in step['early_cutoff']:
                ctx.reused_set.add(ec_wid)
                ctx.trace(ec_wid, 'early_cutoff', now_ms, now_ms, emitter=ctx.emitter)
            for q_wid in step['quarantined']:
                q_roots = list(f_state['quarantined'].get(q_wid, []))
                ctx.quarantined_works[q_wid] = q_roots
                ctx.trace(q_wid, 'quarantined', now_ms, now_ms, quarantined_by=q_roots, emitter=ctx.emitter)
            for disp_wid in step['dispatch']:
                if not ctx.accountant.try_admit(disp_wid, is_work=True):
                    f_state['running'].discard(disp_wid)
                    ctx.mark_budget_stopped(disp_wid)
                    continue
                disp_ms = ctx.elapsed_ms()
                admitted_at[disp_wid] = disp_ms
                recorded_inputs[disp_wid] = dict(cur_dag['nodes'][disp_wid]['inputs'])
                if ctx.emitter is not None:
                    ctx.emitter.mark_work_running(disp_wid, elapsed_ms=disp_ms)
                in_flight[pool.submit(ctx.worker, disp_wid)] = disp_wid

            if ctx.accountant.budget_stopped:
                for rem_wid in sorted(list(f_state['pending']), key=ctx.work_ids.index):
                    f_state['pending'].remove(rem_wid)
                    ctx.mark_budget_stopped(rem_wid)
            if not in_flight:
                for rem_wid in list(f_state['pending']):
                    f_state['pending'].remove(rem_wid)
                break

            done_futs, _ = wait(set(in_flight.keys()), return_when=FIRST_COMPLETED)
            done_pairs = sorted(((in_flight.pop(f), f) for f in done_futs), key=lambda pair: ctx.work_ids.index(pair[0]))
            for done_wid, fut in done_pairs:
                res = fut.result()
                if res.get('__budget_stopped__'):
                    f_state['running'].discard(done_wid)
                    ctx.mark_budget_stopped(done_wid)
                    continue
                done_ms = ctx.elapsed_ms()
                start_ms = admitted_at.get(done_wid, done_ms)
                ctx.work_results[done_wid] = res
                passed = record_work_receipt_or_failure(
                    work_id=done_wid, res=res, plan=ctx.plan, budget=ctx.budget, oracle_sha=ctx.oracle_sha,
                    design_sha=ctx.design_digests[done_wid], recorded_inputs=recorded_inputs[done_wid],
                    active_receipts=ctx.active_receipts, failed_works=ctx.failed_works,
                )
                q_now = complete_frontier_work(ctx.compiled_graph, f_state, done_wid, passed=passed)
                ctx.trace(
                    done_wid, 'executed_pass' if passed else 'executed_fail', start_ms, done_ms,
                    emitter=ctx.emitter, reasons=None if passed else list(res['gate']['reasons']),
                )
                for q_wid in q_now:
                    q_roots = list(f_state['quarantined'].get(q_wid, [done_wid]))
                    ctx.quarantined_works[q_wid] = q_roots
                    ctx.trace(q_wid, 'quarantined', done_ms, done_ms, quarantined_by=q_roots, emitter=ctx.emitter)

def _run_wave_scheduler(ctx: DagRunState, *, max_workers: int) -> None:
    """Execute ready Works wave-by-wave via the static Wave scheduler with bounded concurrency."""
    for wave in parallel_work_waves(ctx.nodes):
        cur_dag = ctx.eval_dag()
        to_run: list[str] = []
        now_ms = ctx.elapsed_ms()
        for wid in wave:
            nxt = cur_dag['nodes'][wid]['next']
            if nxt == 'keep':
                ctx.reused_set.add(wid)
                ctx.trace(wid, 'early_cutoff', now_ms, now_ms, emitter=ctx.emitter)
            elif nxt in ('verify', 'reverify'):
                to_run.append(wid)
        if not to_run:
            continue

        wave_start_ms = ctx.elapsed_ms()
        wave_out_by_wid: dict[str, tuple[dict[str, Any], int]] = {}
        pending_wave = list(to_run)
        in_flight_wave: dict[Future[dict[str, Any]], str] = {}
        eff_max_w = min(int(max_workers), len(to_run))
        with ThreadPoolExecutor(max_workers=eff_max_w) as pool:
            while pending_wave or in_flight_wave:
                while pending_wave and len(in_flight_wave) < eff_max_w:
                    wid = pending_wave.pop(0)
                    if not ctx.accountant.try_admit(wid, is_work=True):
                        ctx.mark_budget_stopped(wid)
                        for rem_wid in pending_wave:
                            ctx.mark_budget_stopped(rem_wid)
                        pending_wave.clear()
                        break
                    if ctx.emitter is not None:
                        ctx.emitter.mark_work_running(wid, elapsed_ms=wave_start_ms)
                    in_flight_wave[pool.submit(ctx.worker, wid)] = wid
                if not in_flight_wave:
                    break
                done_futs, _ = wait(set(in_flight_wave.keys()), return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    done_wid = in_flight_wave.pop(fut)
                    res = fut.result()
                    if res.get('__budget_stopped__'):
                        ctx.mark_budget_stopped(done_wid)
                        continue
                    wave_out_by_wid[done_wid] = (res, ctx.elapsed_ms())

        for wid in to_run:
            if wid not in wave_out_by_wid:
                continue
            res, done_ms = wave_out_by_wid[wid]
            ctx.work_results[wid] = res
            passed = record_work_receipt_or_failure(
                work_id=wid, res=res, plan=ctx.plan, budget=ctx.budget, oracle_sha=ctx.oracle_sha,
                design_sha=ctx.design_digests[wid], recorded_inputs=cur_dag['nodes'][wid]['inputs'],
                active_receipts=ctx.active_receipts, failed_works=ctx.failed_works,
            )
            ctx.trace(
                wid, 'executed_pass' if passed else 'executed_fail', wave_start_ms, done_ms,
                emitter=ctx.emitter, reasons=None if passed else list(res['gate']['reasons']),
            )

def run_chip_dag(
    root: Path | str, frozen_revision: str, candidate_revision: str | None = None, *,
    pre_hg1_cpu_ms: Callable[[], int] | None = None, cpu_samples: Samples | None = None,
    repo_id: int | None = None, allow_unfrozen_dry_run: bool = False, status_only: bool = False,
    receipts_in: Path | str | None = None, receipts_out: Path | str | None = None,
    trial_ledger: Path | str | None = None, budget_ledger: Path | str | None = None,
    spent_usd_cents: int | None = None, spent_tokens: int | None = None, usage_verified: bool = True,
    artifacts_out: Path | str | None = None, meso_propose: bool = True, max_workers: int = 4,
    timeout: int | None = None, scheduler: str = 'frontier', duration_hints_ms: dict[str, int] | None = None,
    progress_out: Path | str | None = None, progress_emitter: ProgressEmitter | None = None,
    freeze_attestation: Path | str | None = None, amendments_folder: Path | str | None = None,
    expected_signer_fingerprint: str | None = None, amended_oracle_revision: str | None = None,
) -> dict[str, Any]:
    """Evaluate generic chip Merkle DAG, dispatch Works via Dependency-Frontier or Wave scheduler, and propose Meso Level-1 transfers."""
    root_path = Path(root)
    frozen_commit = commit_sha(frozen_revision)
    candidate_commit = commit_sha(candidate_revision or frozen_revision)
    if pre_hg1_cpu_ms is not None and (not allow_unfrozen_dry_run or candidate_commit != frozen_commit or repo_id is not None
        or any(p is not None for p in (trial_ledger, budget_ledger, receipts_in, receipts_out))):
        raise ValueError('Pre-HG1 CPU accounting requires a standalone unfrozen evidence pass')
    if not 1 <= int(max_workers) <= 8:
        raise ValueError('max_workers must be in [1, 8]')
    if scheduler not in ('frontier', 'wave'):
        raise ValueError("scheduler must be 'frontier' or 'wave'")

    frozen_files = Revision.at(root_path, frozen_commit).read_head()
    candidate_files = Revision.at(root_path, candidate_commit).read_head()
    nodes, budget, plan, eff_timeout, compiled_graph = _load_frozen_governance(
        frozen_files, timeout=timeout, include_models=True, duration_hints_ms=duration_hints_ms,
    )
    plan_sha = compiled_graph['plan_sha256']
    oracle_sha = oracle_tree_digest(frozen_files)
    work_ids = [n.id for n in nodes if n.kind == 'Work']

    freeze_verified = _verify_hg1_freeze(
        root_path, repo_id=repo_id, freeze_attestation=freeze_attestation, allow_unfrozen_dry_run=allow_unfrozen_dry_run,
        frozen_commit=frozen_commit, work_ids=work_ids, frozen_files=frozen_files,
        status_only=status_only, context_label='DAG Work',
    )
    union_scope = sorted({p for wid in work_ids for p in plan['subagent_tasks'][wid]['write_scope']})
    changed_files = verify_write_scope(frozen_files, candidate_files, union_scope)
    contract_digests, design_digests = _contract_and_design_digests(nodes, frozen_files, candidate_files, plan)
    art_out_path = validate_artifacts_out_dir(root_path, artifacts_out)
    tc_env = resolve_oracle_toolchain_env(frozen_files)
    with exclusive_work_ledgers(root_path, budget_ledger, trial_ledger, receipts_in, receipts_out, read_only=status_only) as session:
        active_receipts, active_integration_receipts, receipt_archived_artifacts = load_receipt_bundle(root_path, receipts_in)
        # Restrict remeasurement to stale nodes of verified Oracle Amendments.
        applied_amendments: list[dict[str, Any]] = []
        amended_stale_nodes: list[str] = []
        acceptable_prior_oracles: set[str] = set()
        if amendments_folder is None and (expected_signer_fingerprint is not None or amended_oracle_revision is not None):
            raise ValueError('--expected-signer-fingerprint and --amended-oracle-revision require --amendments-folder')
        if amendments_folder is not None:
            from .oracle_amendment_runner import apply_oracle_amendments_for_dag
            applied_amendments, amended_stale_nodes, acceptable_prior_oracles, frozen_files, oracle_sha = apply_oracle_amendments_for_dag(
                root_path, amendments_folder=Path(amendments_folder), expected_signer_fingerprint=expected_signer_fingerprint,
                amended_oracle_revision=amended_oracle_revision, frozen_commit=frozen_commit, epoch=int(plan['epoch']),
                frozen_files=frozen_files, oracle_sha=oracle_sha,
                active_receipts=active_receipts, active_integration_receipts=active_integration_receipts,
            )
        g1_effective = freeze_verified or allow_unfrozen_dry_run

        def _eval_dag(*, include_integration: bool = False, integration_failures: dict[str, list[str]] | None = None) -> dict[str, Any]:
            extra: dict[str, Any] = {'integration_receipts': active_integration_receipts} if include_integration else {}
            if integration_failures is not None:
                extra['integration_failures'] = integration_failures
            if acceptable_prior_oracles:
                extra['acceptable_prior_oracle_shas'] = acceptable_prior_oracles
            if amended_stale_nodes:
                extra['amended_stale_nodes'] = set(amended_stale_nodes)
            return evaluate_chip_dag(
                nodes=nodes, plan=plan, budget_doc=budget, contract_digests=contract_digests, design_digests=design_digests,
                oracle_tree_sha256=oracle_sha, skeleton_frozen=g1_effective, l1_passed=g1_effective, work_receipts=active_receipts, **extra,
            )

        initial_dag = _eval_dag(include_integration=True)
        accountant = BudgetAccountant(
            root_path=root_path, plan=plan, work_ids=work_ids, budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            receipts_in=receipts_in, receipts_out=receipts_out, spent_usd_cents=spent_usd_cents,
            spent_tokens=spent_tokens, usage_verified=usage_verified, status_only=status_only, pre_hg1_cpu_ms=pre_hg1_cpu_ms,
        )
        emitter = init_progress_emitter(
            progress_emitter=progress_emitter, progress_out=progress_out, root_path=root_path, frozen_files=frozen_files,
            nodes=nodes, work_ids=work_ids, compiled_graph=compiled_graph, plan=plan, budget=budget,
            candidate_commit=candidate_commit, freeze_verified=freeze_verified, initial_dag=initial_dag,
        )

        def _worker(wid: str) -> dict[str, Any]:
            with observe(cpu_samples, 'dag_work:' + wid):
                return execute_timed_dag_work(
                    root_path=root_path, work_id=wid, plan=plan, budget=budget, compiled_graph=compiled_graph,
                    frozen_commit=frozen_commit, candidate_commit=candidate_commit, frozen_files=frozen_files,
                    candidate_files=candidate_files, changed_files=changed_files, oracle_sha=oracle_sha,
                    timeout=eff_timeout, art_out_path=art_out_path, accountant=accountant, trial_ledger=trial_ledger,
                    exec_work_fn=_execute_work_in_isolated_scratch,
                )

        def _execute_integration(ig_node: str) -> dict[str, Any]:
            with observe(cpu_samples, 'dag_integration:' + ig_node):
                return execute_timed_dag_integration(
                    node_id=ig_node, plan=plan, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
                    frozen_files=frozen_files, candidate_files=candidate_files, union_scope=union_scope,
                    timeout=eff_timeout, art_out_path=art_out_path, accountant=accountant,
                    exec_integ_fn=_execute_integration_in_isolated_scratch,
                )

        ctx = DagRunState(
            nodes=nodes, plan=plan, budget=budget, compiled_graph=compiled_graph, work_ids=work_ids,
            oracle_sha=oracle_sha, design_digests=design_digests, active_receipts=active_receipts,
            accountant=accountant, emitter=emitter, eval_dag=_eval_dag, worker=_worker, t0_ns=time.monotonic_ns(),
            reused_set={w for w in work_ids if initial_dag['nodes'][w]['status'] == 'Valid'} if status_only else set(),
        )

        if not status_only:
            session.begin(accountant)
            if scheduler == 'frontier':
                evi = load_evi_priorities(trial_ledger, root_path, epoch=plan['epoch'], work_ids=work_ids)
                _run_frontier_scheduler(ctx, max_workers=max_workers, evi_by_work=evi)
            else:
                _run_wave_scheduler(ctx, max_workers=max_workers)
            executed_works, reused_works = restore_reused_works(
                work_ids=work_ids, reused_set=ctx.reused_set, work_results=ctx.work_results,
                active_receipts=active_receipts, failed_works=ctx.failed_works,
                receipt_archived_artifacts=receipt_archived_artifacts, initial_dag=initial_dag,
                plan=plan, budget=budget, oracle_sha=oracle_sha, design_digests=design_digests,
                admit_work=lambda w: accountant.try_admit(w, is_work=True),
                execute_work=_worker, mark_budget_stopped=ctx.mark_budget_stopped, toolchain_env=tc_env,
            )
            final_dag = _eval_dag(include_integration=True)
            integration_results, final_dag = resolve_integration_gate(
                plan=plan, final_dag=final_dag, oracle_sha=oracle_sha,
                active_integration_receipts=active_integration_receipts,
                receipt_archived_artifacts=receipt_archived_artifacts,
                admit_integration=lambda n: accountant.try_admit(n, is_work=False),
                execute_integration=_execute_integration, mark_budget_stopped=ctx.mark_budget_stopped,
                reevaluate_dag=lambda failures: _eval_dag(include_integration=True, integration_failures=failures),
                toolchain_env=tc_env,
            )
        else:
            executed_works, reused_works = [], [w for w in work_ids if w in ctx.reused_set]
            final_dag, integration_results = initial_dag, {}

        artifact_manifest_path, artifact_manifest_sha256 = (
            write_artifact_manifest(
                art_out_path=art_out_path, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
                oracle_tree_sha256=oracle_sha, plan_sha256=plan_sha,
                work_results=ctx.work_results, integration_results=integration_results,
            )
            if art_out_path is not None and not status_only else (None, None)
        )
        meso_proposals = propose_meso_transfers_for_failures(
            nodes=nodes, plan=plan, budget=budget, final_dag=final_dag,
            work_ids=work_ids, failed_works=ctx.failed_works, active_receipts=active_receipts,
        ) if meso_propose and ctx.failed_works else []
        write_receipt_bundle(
            root_path, receipts_out, epoch=plan['epoch'], oracle_tree_sha256=oracle_sha,
            active_receipts=active_receipts, active_integration_receipts=active_integration_receipts,
            work_results=ctx.work_results, integration_results=integration_results, final_dag=final_dag,
            receipt_archived_artifacts=receipt_archived_artifacts,
        )
        final_budget_status = accountant.finalize_dag(has_stopped_works=bool(ctx.budget_stopped_works))
        if emitter is not None:
            emitter.finish_dag(final_dag=final_dag, meso_count=len(meso_proposals),
                               compute_status=final_budget_status, stopped_works=ctx.budget_stopped_works)

        out_report: dict[str, Any] = {
            'frozen_commit': frozen_commit, 'candidate_commit': candidate_commit,
            'freeze_verified': freeze_verified, 'work_released': freeze_verified,
            'scheduler': scheduler, 'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
            'changed_files': changed_files, 'executed_works': executed_works, 'reused_works': reused_works,
            'quarantined_works': ctx.quarantined_works, 'work_results': ctx.work_results,
            'failed_works': {k: v['gate'] for k, v in ctx.failed_works.items()},
            'integration_results': integration_results, 'meso_proposals': meso_proposals,
            'compiled_graph': {k: compiled_graph[k] for k in ('compiled_graph_sha256', 'critical_path_works', 'critical_path_ms', 'max_parallelism')},
            'frontier_trace': ctx.frontier_trace, 'dag_status': final_dag, 'compute_budget_status': final_budget_status,
        }
        if ctx.budget_stopped_works:
            out_report['budget_stopped_works'] = list(ctx.budget_stopped_works)
        if artifact_manifest_path is not None:
            out_report.update(artifact_manifest_path=artifact_manifest_path, artifact_manifest_sha256=artifact_manifest_sha256)
        if applied_amendments:
            out_report.update(applied_amendments=applied_amendments, amended_stale_nodes=amended_stale_nodes)
        return out_report

def run_chip_pr_ci(
    root: Path | str, base_revision: str, head_revision: str, merge_revision: str, *,
    max_workers: int = 4, timeout: int = 120, scheduler: str = 'frontier',
) -> dict[str, Any]:
    """Chip-agnostic PR test-merge verifier for Reusable GitHub Actions CI (`prism-chip-gate.yml`)."""
    root_path = Path(root)
    base_sha, head_sha, merge_sha = commit_sha(base_revision), commit_sha(head_revision), commit_sha(merge_revision)
    if len({base_sha, head_sha, merge_sha}) != 3:
        raise ValueError('expected distinct base, head, and merge commit SHAs')
    if commit_parents(root_path, merge_sha) != [base_sha, head_sha]:
        raise ValueError('merge commit parents do not match [base, head]')

    base_files = Revision.at(root_path, base_sha).read_head()
    merge_files = Revision.at(root_path, merge_sha).read_head()
    if 'prism.json' in merge_files:
        prism_cfg = parse_json(merge_files['prism.json'])
        if isinstance(prism_cfg, dict) and isinstance(prism_cfg.get('models'), dict):
            independent_reviewer(prism_cfg['models'])

    changed = sorted(k for k in (set(base_files) | set(merge_files)) if base_files.get(k) != merge_files.get(k))
    if not changed:
        raise ValueError('empty PR diff')
    touches_workspace = any(p.startswith('workspace/cells/') for p in changed)
    touches_protected = any(not p.startswith('workspace/cells/') for p in changed)
    if touches_protected and touches_workspace:
        raise ValueError('PR cannot mix governance/verify edits with post-HG1 workspace/cells edits')

    if touches_protected:
        nodes, budget, plan = compile_dag(parse_dag(merge_files['governance/dag.yaml'])), parse_quantities(merge_files['governance/budget.yaml']), parse_json(merge_files[PLAN_PATH])
        plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
        l1 = run_l1_oracle(root_path, merge_sha, timeout=timeout)
        out_l1: dict[str, Any] = {
            'schema': 'prism.chip-ci/v1', 'phase': 'pre_hg1_l1', 'base_sha': base_sha, 'head_sha': head_sha,
            'merge_sha': merge_sha, 'changed_files': changed, 'plan_sha256': plan_sha, 'oracle_tree_sha256': l1['oracle_tree_sha256'],
            'result': 'Pass' if len(l1['measurement']['blockers']) == 0 else 'Fail', 'l1': l1, 'can_promote': False, 'can_tapeout': False,
        }
        canonical(out_l1)
        return out_l1

    pr_nodes = compile_dag(parse_dag(base_files['governance/dag.yaml']))
    dag_run = run_chip_dag(root_path, base_sha, merge_sha, allow_unfrozen_dry_run=True, max_workers=max_workers, timeout=timeout, scheduler=scheduler)
    passed, ci_extra = evaluate_pr_ci_work_verdict(dag_run, dag_nodes_def=pr_nodes)
    out_work: dict[str, Any] = {
        'schema': 'prism.chip-ci/v1', 'phase': 'post_hg1_work_dag', 'base_sha': base_sha, 'head_sha': head_sha,
        'merge_sha': merge_sha, 'changed_files': changed, 'plan_sha256': dag_run['plan_sha256'], 'oracle_tree_sha256': dag_run['oracle_tree_sha256'],
        'executed_works': dag_run['executed_works'], 'failed_works': dag_run['failed_works'], 'meso_proposals': dag_run['meso_proposals'],
        **ci_extra, 'result': 'Pass' if passed else 'Fail', 'can_promote': False, 'can_tapeout': False,
    }
    canonical(out_work)
    return out_work
