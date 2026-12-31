"""Isolated chip-agnostic Oracle executor bound strictly to HG1-frozen verify/ trees."""
from __future__ import annotations

from .oracle_scheduling import _run_frontier_scheduler, _run_wave_scheduler
import os
from pathlib import Path
import time
from typing import Any

from prism_core.assurance import independent_reviewer
from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from prism_core.chip_dag import evaluate_chip_dag
from prism_core.dag import Node, compile_dag
from prism_core.graph_compiler import (
    compile_execution_graph,
)
from prism_core.plan import PLAN_PATH, require_chip_release_epoch, validate_plan
from prism_core.work_contract import evaluate_work_gate, validate_oracle_path
from . import approval
from .documents import file_hashes, parse_dag, parse_json, parse_quantities
from .git_snapshot import Revision, commit_parents
from . import epoch_usage
from .verification_release import GenerationChanged, check_current, resolve as current_release
from .oracle_cpu import final_meter, monitored_charge, Samples, charging, observe
from .oracle_artifacts import (
    ARTIFACT_MANIFEST_SCHEMA as ARTIFACT_MANIFEST_SCHEMA,
    _collect_and_archive_artifacts as _collect_and_archive_artifacts,
    init_progress_emitter, validate_artifacts_out_dir, write_artifact_manifest,
)
from .oracle_receipts import (
    DagRunState, _contract_and_design_digests as _contract_and_design_digests,
    evaluate_pr_ci_work_verdict, execute_timed_dag_integration, execute_timed_dag_work,
    load_evi_priorities, load_receipt_bundle, propose_meso_transfers_for_failures,
    record_work_trial_and_regret,
    resolve_integration_gate, restore_reused_works, write_receipt_bundle,
)
from .oracle_sandbox import (
    FIXTURES_PREFIX as FIXTURES_PREFIX, GOVERNANCE_PREFIX as GOVERNANCE_PREFIX, BudgetAccountant,
    _exec_oracle as _exec_oracle, _execute_integration_in_isolated_scratch as _execute_integration_in_isolated_scratch,
    _execute_work_in_isolated_scratch as _execute_work_in_isolated_scratch,
    _load_budget_accounting as _load_budget_accounting, _merge_budget_statuses as _merge_budget_statuses,
    _oracle_runtime_files as _oracle_runtime_files, _resolve_budget_paths as _resolve_budget_paths,
    _write_budget_accounting as _write_budget_accounting, _write_tree as _write_tree,
    materialize_optional_patch, run_l1_oracle as run_l1_oracle, run_work_sandbox_once, verify_write_scope as verify_write_scope)
from .oracle_tree import ORACLE_PREFIX as ORACLE_PREFIX, oracle_tree_digest as oracle_tree_digest
from .progress import ProgressEmitter
from .work_ledger import exclusive_work_ledgers
from .toolchain_runner import compile_snapshot_toolchain_lock, resolve_oracle_toolchain_env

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
        frozen_plan = parse_json(frozen_files[PLAN_PATH])
        active_epoch = int(frozen_plan['epoch'])
        require_chip_release_epoch(active_epoch, frozen_plan)
        from prism_core.chip_epoch import chip_epoch_work_admissible
        if not chip_epoch_work_admissible(
            active_epoch=active_epoch,
            receipt_epoch=active_epoch,
            verifier_epoch=active_epoch,
            prior_retired=(active_epoch == 1 or 'epoch_lineage' in frozen_plan),
            new_hg1_approved=True,
            new_freeze_active=True,
            verifier_synced=True,
        ):
            raise ValueError('PND-MACRO-EPOCH: Work denied by formal Epoch work-admissibility kernel')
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
    budget_ledger: Path | str | None = None,
    usage_verified: bool = True, artifacts_out: Path | str | None = None, timeout: int | None = None,
    patch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute HG1-frozen verify/ oracle against a write_scope-checked Work candidate."""
    frozen_commit, parent_commit = commit_sha(frozen_revision), commit_sha(candidate_revision)
    frozen_files = Revision.at(root, frozen_commit).read_head()
    freeze_verified = _verify_hg1_freeze(
        root, repo_id=repo_id, freeze_attestation=freeze_attestation, allow_unfrozen_dry_run=allow_unfrozen_dry_run,
        frozen_commit=frozen_commit, work_ids=[work_id], frozen_files=frozen_files, context_label='Work',
    )

    _nodes, budget, plan, eff_timeout, compiled_graph = _load_frozen_governance(frozen_files, timeout=timeout)
    plan_sha = compiled_graph['plan_sha256']

    original_files = frozen_files
    release = None
    if freeze_verified and 'design_contract' in plan:
        budget_ledger = epoch_usage.ledger(root, budget_ledger, plan)
        release = current_release(root, frozen_files, frozen_commit, repo_id)
        frozen_files = release['files']
        _, budget, plan, eff_timeout, compiled_graph = _load_frozen_governance(frozen_files, timeout=timeout)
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
            usage_verified=usage_verified,
        )
        if release:
            epoch_usage.bind(accountant, budget_ledger, frozen_commit, repo_id, plan)
        accountant.require_single_work_admissible(work_id)

        candidate_commit, patch_sha = materialize_optional_patch(root, parent_commit, patch, plan=plan, work_id=work_id)
        candidate_files = Revision.at(root, candidate_commit).read_head()
        scope = plan['subagent_tasks'][work_id]['write_scope']
        changed = verify_write_scope(original_files, candidate_files, scope)
        tc_env = resolve_oracle_toolchain_env(frozen_files)
        if release:
            from .verification_release import check_toolchain
            check_toolchain(release['record'], frozen_files, tc_env)
        art_out_path = validate_artifacts_out_dir(root_path, artifacts_out)
        launched_t0: list[int] = []
        charge, exec_cpu_ms = monitored_charge(accountant, standalone=True), None
        session.begin(accountant)
        if release and release['record']['generation']:
            from .oracle_amendment_runner import requalify
            cert = requalify(plan, frozen_files, frozen_commit, accountant, tc_env, eff_timeout, budget, compiled_graph)
            if digest(cert) != release['record']['qualification_sha256']:
                raise GenerationChanged('verification qualification differs from approved release')
            try:
                accountant.require_single_work_admissible(work_id)
            except ValueError as exc:
                accountant.failed_oracles.append(exc)
                raise
        failed = True
        compute_budget_status: dict[str, Any] = {}
        try:
            with charging(charge):
                measurement, exec_cpu_ms, archived_info = run_work_sandbox_once(
                    work_id=work_id, oracle_cmd=oracle_cmd, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
                    frozen_files=frozen_files, candidate_files=candidate_files, scope=scope,
                    timeout=eff_timeout, toolchain_env=tc_env, art_out_path=art_out_path,
                    exec_fn=_exec_oracle, launched_t0=launched_t0, formal=freeze_verified,
                )
            gate = evaluate_work_gate(plan, budget, measurement)
            if gate['work'] != work_id:
                raise ValueError('oracle returned measurement for a different work_id')
            failed = False
        finally:
            if launched_t0 and (charge.attempted or charge.launch_failed):
                rec_ms = charge.completed()
                if exec_cpu_ms is not None:
                    rec_ms = exec_cpu_ms
                compute_budget_status = accountant.record_single_work_completion(
                    work_id, rec_ms, attempted=charge.attempted)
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
            'cpu_observations': accountant.telemetry.summary(),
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
            gate=gate, measurement=measurement,
            ))
        if release:
            check_current(release)
            out.update(verification_release=release['head'], effective_plan_sha256=digest(plan))
        return out


def _dag_verification(
        root_path, frozen_files, frozen_commit, plan, repo_id, ci_verification, amendments_folder,
        expected_signer_fingerprint, amended_oracle_revision, active_receipts, active_integration_receipts,
        oracle_sha, design_digests, timeout, duration_hints_ms, freeze_verified, nodes, budget, eff_timeout, compiled_graph):
    applied_amendments: list[dict[str, Any]] = []
    amended_stale_nodes: list[str] = []
    acceptable_prior_oracles: set[str] = set()
    release = None
    if (freeze_verified or ci_verification) and 'design_contract' in plan:
        from .oracle_amendment_runner import bind_amended_designs
        release = current_release(root_path, frozen_files, frozen_commit, repo_id, ci=ci_verification,
                                  folder=amendments_folder, fingerprint=expected_signer_fingerprint,
                                  revision=amended_oracle_revision)
        frozen_files = release['files']
        oracle_sha = release['record']['oracle_tree_sha256']
        applied_amendments = release['record']['amendments']
        amended_stale_nodes = sorted({n for a in applied_amendments for n in a['stale_nodes']})
        acceptable_prior_oracles = {a['base_oracle_tree_sha256'] for a in applied_amendments}
        nodes, budget, plan, eff_timeout, compiled_graph = _load_frozen_governance(
            frozen_files, timeout=timeout, include_models=True, duration_hints_ms=duration_hints_ms)
        bind_amended_designs(design_digests, applied_amendments)
    if not release and amendments_folder is None and (expected_signer_fingerprint is not None or amended_oracle_revision is not None):
        raise ValueError('--expected-signer-fingerprint and --amended-oracle-revision require --amendments-folder')
    if not release and amendments_folder is not None:
        from .oracle_amendment_runner import apply_oracle_amendments_for_dag, bind_amended_designs
        applied_amendments, amended_stale_nodes, acceptable_prior_oracles, frozen_files, oracle_sha = apply_oracle_amendments_for_dag(
            root_path, amendments_folder=Path(amendments_folder), expected_signer_fingerprint=expected_signer_fingerprint,
            amended_oracle_revision=amended_oracle_revision, frozen_commit=frozen_commit, epoch=int(plan['epoch']),
            frozen_files=frozen_files, oracle_sha=oracle_sha,
            active_receipts=active_receipts, active_integration_receipts=active_integration_receipts,
        )
        if applied_amendments:
            nodes, budget, plan, eff_timeout, compiled_graph = _load_frozen_governance(
                frozen_files, timeout=timeout, include_models=True, duration_hints_ms=duration_hints_ms)
            bind_amended_designs(design_digests, applied_amendments)
    return (applied_amendments, amended_stale_nodes, acceptable_prior_oracles, release, frozen_files,
            oracle_sha, nodes, budget, plan, eff_timeout, compiled_graph)

def run_chip_dag(
    root: Path | str, frozen_revision: str, candidate_revision: str | None = None, *,
    ci_verification: bool = False, cpu_samples: Samples | None = None,
    repo_id: int | None = None, allow_unfrozen_dry_run: bool = False, status_only: bool = False,
    receipts_in: Path | str | None = None, receipts_out: Path | str | None = None,
    trial_ledger: Path | str | None = None, budget_ledger: Path | str | None = None,
    usage_verified: bool = True,
    artifacts_out: Path | str | None = None, meso_propose: bool = True, max_workers: int = 4,
    timeout: int | None = None, scheduler: str = 'frontier', duration_hints_ms: dict[str, int] | None = None,
    progress_out: Path | str | None = None, progress_emitter: ProgressEmitter | None = None,
    freeze_attestation: Path | str | None = None, amendments_folder: Path | str | None = None,
    expected_signer_fingerprint: str | None = None, amended_oracle_revision: str | None = None,
) -> dict[str, Any]:
    root_path = Path(root)
    frozen_commit, candidate_commit = commit_sha(frozen_revision), commit_sha(candidate_revision or frozen_revision)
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
    if freeze_verified and 'design_contract' in plan:
        budget_ledger = epoch_usage.ledger(root_path, budget_ledger, plan)
    active_epoch = int(plan['epoch'])
    contract_sha_bound = digest(parse_json(frozen_files['governance/contract.json'])) if 'governance/contract.json' in frozen_files else ''
    reuse_bound = (
        (frozen_commit, int(repo_id or 0), active_epoch, contract_sha_bound, plan_sha)
        if freeze_verified and 'design_contract' in plan else None
    )
    with exclusive_work_ledgers(root_path, budget_ledger, trial_ledger, receipts_in, receipts_out, read_only=status_only or final_meter.get() is not None) as session:
        active_receipts, active_integration_receipts, receipt_archived_artifacts = load_receipt_bundle(
            root_path, receipts_in, bound=reuse_bound, expected_epoch=active_epoch)
        (applied_amendments, amended_stale_nodes, acceptable_prior_oracles, release, frozen_files,
            oracle_sha, nodes, budget, plan, eff_timeout, compiled_graph) = _dag_verification(
            root_path, frozen_files, frozen_commit, plan, repo_id, ci_verification, amendments_folder,
            expected_signer_fingerprint, amended_oracle_revision, active_receipts, active_integration_receipts,
            oracle_sha, design_digests, timeout, duration_hints_ms, freeze_verified, nodes, budget, eff_timeout, compiled_graph)
        if release:
            from .verification_release import check_toolchain
            check_toolchain(release['record'], frozen_files, tc_env)
        if release and ci_verification:
            frozen_commit = release["record"]["frozen_commit"]
        g1_effective = freeze_verified or allow_unfrozen_dry_run

        def _eval_dag(*, include_integration: bool = False, integration_failures: dict[str, list[str]] | None = None) -> dict[str, Any]:
            extra: dict[str, Any] = {'integration_receipts': active_integration_receipts} if include_integration else {}
            if integration_failures is not None:
                extra['integration_failures'] = integration_failures
            if acceptable_prior_oracles:
                extra['acceptable_prior_oracle_shas'] = acceptable_prior_oracles
            if amended_stale_nodes:
                extra['amended_stale_nodes'] = set(applied_amendments[-1]['stale_nodes'])
            return evaluate_chip_dag(
                nodes=nodes, plan=plan, budget_doc=budget, contract_digests=contract_digests, design_digests=design_digests,
                oracle_tree_sha256=oracle_sha, skeleton_frozen=g1_effective, l1_passed=g1_effective, work_receipts=active_receipts, **extra,
            )

        initial_dag = _eval_dag(include_integration=True)
        accountant = BudgetAccountant(
            root_path=root_path, plan=plan, work_ids=work_ids, budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            receipts_in=receipts_in, receipts_out=receipts_out,
            usage_verified=usage_verified, status_only=status_only,
        )
        if release and not ci_verification:
            epoch_usage.bind(accountant, budget_ledger, frozen_commit, repo_id, plan)
        emitter = init_progress_emitter(
            progress_emitter=progress_emitter, progress_out=progress_out, root_path=root_path, frozen_files=frozen_files,
            nodes=nodes, work_ids=work_ids, compiled_graph=compiled_graph, plan=plan, budget=budget,
            candidate_commit=candidate_commit, freeze_verified=freeze_verified, initial_dag=initial_dag,
        )

        from functools import partial
        formal = freeze_verified or ci_verification

        def _worker(wid: str) -> dict[str, Any]:
            with observe(cpu_samples, 'dag_work:' + wid), charging(accountant.charges[wid]):
                return execute_timed_dag_work(
                    root_path=root_path, work_id=wid, plan=plan, budget=budget, compiled_graph=compiled_graph,
                    frozen_commit=frozen_commit, candidate_commit=candidate_commit, frozen_files=frozen_files,
                    candidate_files=candidate_files, changed_files=changed_files, oracle_sha=oracle_sha,
                    timeout=eff_timeout, art_out_path=art_out_path, accountant=accountant, trial_ledger=trial_ledger,
                    exec_work_fn=partial(_execute_work_in_isolated_scratch, formal=formal),
                )

        def _execute_integration(ig_node: str) -> dict[str, Any]:
            with observe(cpu_samples, 'dag_integration:' + ig_node), charging(accountant.charges[ig_node]):
                return execute_timed_dag_integration(
                    node_id=ig_node, plan=plan, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
                    frozen_files=frozen_files, candidate_files=candidate_files, union_scope=union_scope,
                    timeout=eff_timeout, art_out_path=art_out_path, accountant=accountant,
                    exec_integ_fn=partial(_execute_integration_in_isolated_scratch, formal=formal),
                )

        ctx = DagRunState(
            nodes=nodes, plan=plan, budget=budget, compiled_graph=compiled_graph, work_ids=work_ids,
            oracle_sha=oracle_sha, design_digests=design_digests, active_receipts=active_receipts,
            accountant=accountant, emitter=emitter, eval_dag=_eval_dag, worker=_worker, t0_ns=time.monotonic_ns(),
            reused_set={w for w in work_ids if initial_dag['nodes'][w]['status'] == 'Valid'} if status_only else set(),
        )

        calibration = None
        if not status_only:
            if not accountant.final_meter:
                session.begin(accountant)
            if applied_amendments and 'design_contract' in plan:
                from .oracle_amendment_runner import requalify
                calibration = requalify(plan, frozen_files, frozen_commit, accountant, tc_env, eff_timeout, budget, compiled_graph)
                if release and digest(calibration) != release['record']['qualification_sha256']:
                    raise GenerationChanged('qualification differs from published verifier')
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
        check_current(release)
        write_receipt_bundle(
            bound=reuse_bound if release and freeze_verified else None,
            root_path=root_path, receipts_out=receipts_out, epoch=plan['epoch'], oracle_tree_sha256=oracle_sha,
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
            'cpu_observations': accountant.telemetry.summary(),
            'frontier_trace': ctx.frontier_trace, 'dag_status': final_dag, 'compute_budget_status': final_budget_status,
        }
        if calibration is not None:
            out_report['requalification'] = calibration
        if ctx.budget_stopped_works:
            out_report['budget_stopped_works'] = list(ctx.budget_stopped_works)
        if artifact_manifest_path is not None:
            out_report.update(artifact_manifest_path=artifact_manifest_path, artifact_manifest_sha256=artifact_manifest_sha256)
        if applied_amendments:
            out_report.update(applied_amendments=applied_amendments, amended_stale_nodes=amended_stale_nodes,
                              effective_plan_sha256=digest(plan))
        if tc_env is not None:
            out_report['toolchain_sha256'] = digest(tc_env['provenance'])
            out_report['toolchain_lock_sha256'] = compile_snapshot_toolchain_lock(None, files=frozen_files)['lock_sha256']
        if release:
            check_current(release)
            out_report.update(verification_release=release['head'], repository_id=release['record']['repository_id'])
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

    is_amd_sync, dag_target = False, merge_sha
    if os.environ.get('PRISM_VERIFICATION_HEAD') and (touches_protected or
            'design_contract' not in parse_json(base_files[PLAN_PATH])):
        if touches_protected and not touches_workspace and 'design_contract' in parse_json(base_files[PLAN_PATH]):
            rel_check = current_release(root_path, base_files, base_sha, None, ci=True)
            latest_amd = rel_check['record']['amendments'][-1] if rel_check['record']['generation'] >= 1 else None
            if (latest_amd is not None and set(changed) == set(latest_amd.get('changed_files') or [])
                    and all(merge_files.get(k) == rel_check['files'].get(k) for k in changed)):
                is_amd_sync, dag_target = True, base_sha
        if not is_amd_sync:
            raise ValueError('frozen chip PR requires Work-only changes and the protected verification release')
    if touches_protected and not is_amd_sync:
        nodes, budget, plan = compile_dag(parse_dag(merge_files['governance/dag.yaml'])), parse_quantities(merge_files['governance/budget.yaml']), parse_json(merge_files[PLAN_PATH])
        plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
        cmd = plan.get('design_contract', {}).get('qualification_cmd', 'verify/run_l1.py')
        l1 = run_l1_oracle(root_path, merge_sha, oracle_cmd=cmd, timeout=timeout)
        out: dict[str, Any] = {
            'schema': 'prism.chip-ci/v1', 'phase': 'pre_hg1_l1', 'base_sha': base_sha, 'head_sha': head_sha,
            'merge_sha': merge_sha, 'changed_files': changed, 'plan_sha256': plan_sha, 'oracle_tree_sha256': l1['oracle_tree_sha256'],
            'result': 'Pass' if len(l1['measurement']['blockers']) == 0 else 'Fail', 'l1': l1, 'can_promote': False, 'can_tapeout': False,
        }
        if 'governance/toolchain.json' in merge_files:
            out['toolchain_lock_sha256'] = compile_snapshot_toolchain_lock(None, files=merge_files)['lock_sha256']
            if 'toolchain_provenance' in l1:
                out['toolchain_sha256'] = digest(l1['toolchain_provenance'])
    else:
        pr_nodes = compile_dag(parse_dag(base_files['governance/dag.yaml']))
        dag_run = run_chip_dag(root_path, base_sha, dag_target, allow_unfrozen_dry_run=True, ci_verification=True, max_workers=max_workers, timeout=timeout, scheduler=scheduler)
        passed, ci_extra = evaluate_pr_ci_work_verdict(dag_run, dag_nodes_def=pr_nodes)
        out = {
            'schema': 'prism.chip-ci/v1', 'phase': 'post_hg1_work_dag', 'base_sha': base_sha, 'head_sha': head_sha,
            'merge_sha': merge_sha, 'changed_files': changed, 'plan_sha256': dag_run['plan_sha256'], 'oracle_tree_sha256': dag_run['oracle_tree_sha256'],
            'executed_works': dag_run['executed_works'], 'failed_works': dag_run['failed_works'], 'meso_proposals': dag_run['meso_proposals'],
            'verification_release': dag_run.get('verification_release'),
            'ci_compute_usage': dag_run.get('compute_budget_status', {}).get('usage'),
            **({'oracle_amendment_sync': True} if is_amd_sync else {}),
            **ci_extra, 'result': 'Pass' if passed else 'Fail', 'can_promote': False, 'can_tapeout': False,
        }
        for key in ('toolchain_lock_sha256', 'toolchain_sha256'):
            if dag_run.get(key):
                out[key] = dag_run[key]
    exp_tc_sha = os.environ.get('PRISM_EXPECTED_TOOLCHAIN_SHA256', '').strip()
    if exp_tc_sha and out.get('toolchain_sha256') != hex_digest(exp_tc_sha, 'PRISM_EXPECTED_TOOLCHAIN_SHA256'):
        raise ValueError(f"CI toolchain_sha256 drift between preflight and {out['phase']}: {out.get('toolchain_sha256')} != {exp_tc_sha}")
    canonical(out)
    return out
