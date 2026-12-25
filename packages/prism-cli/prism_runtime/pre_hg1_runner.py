"""Deterministic Pre-HG1 execution harness for `prism-ralplan` and HG1 PDR Dossier compilation.

Executes inside read-only `/tmp` sandboxes against pinned Git commits:
1. `run_feasibility_oracle`: Runs `verify/run_feasibility.py` (`prism.feasibility-study/v1`) and validates
   physics bounds, PDK probe digests, and >= 15% physical budget reserve.
2. `run_ralplan_evidence_pass`: Executes Feasibility Study (short-circuiting on INFEASIBLE before spending
   any Reviewer tokens), validates `governance/*`, runs L1 Walking Skeleton + Multi-Wave Work DAG dry-run,
   and proves 1-byte `verify/` tamper rejection via `verify_write_scope`.
3. `compile_hg1_pdr_bundle`: Evaluates `G_HG1 -> P_HG1 = T(G_HG1, 'hg1_pdr', H)` SSOT, auto-renders
   deterministic architecture/budget/DAG SVGs, and publishes `hg1_manifest.json`, `evidence_graph.json`,
   `HG1_REVIEW.md`, and standalone `hg1_review.html`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from typing import Any

from prism_core.canonical import canonical, commit_sha, digest
from prism_core.chip_dag import parallel_work_waves
from prism_core.dag import compile_dag
from prism_core.graph_compiler import compile_execution_graph
from prism_core.plan import PLAN_PATH
from prism_core.pre_hg1 import resolve_reserve_policy, validate_feasibility_study
from prism_core.work_contract import evaluate_work_gate, validate_l1_measurement, validate_oracle_path

from .documents import file_hashes, parse_dag, parse_json, parse_quantities, publish
from .git_snapshot import Revision, git, require_external
from .progress import ProgressEmitter, emit_hg1_dossier_progress
from .oracle_runner import (
    FIXTURES_PREFIX,
    GOVERNANCE_PREFIX,
    ORACLE_PREFIX,
    _exec_oracle,
    _execute_work_in_isolated_scratch,
    _oracle_runtime_files,
    _write_tree,
    oracle_tree_digest,
    run_chip_dag,
    run_l1_oracle,
    verify_write_scope,
)
from .review_sheet import (
    compile_review_html,
    evaluate_hg1_ssot,
    hg1_pdr_review_md,
    render_budget_breakdown_svg,
    render_dag_topology_svg,
    render_schematic_svg,
)

RALPLAN_EVIDENCE_SCHEMA = 'prism.ralplan-evidence/v1'
HG1_MANIFEST_SCHEMA = 'prism.hg1-manifest/v1'


def compute_pre_hg1_snapshot_sha256(files: dict[str, bytes]) -> str:
    """Compute canonical SHA-256 over all files mounted into the Pre-HG1 feasibility sandbox."""
    has_gov_or_oracle = any(k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)) for k in files)
    if not has_gov_or_oracle:
        raise ValueError('repository has no governance/ or verify/ files')
    return digest(file_hashes(files))


def probe_write_scope_tamper_lock(
    files: dict[str, bytes],
    union_write_scope: list[str],
) -> tuple[bool, str]:
    """Deterministically prove that a 1-byte modification to `verify/` is rejected by `verify_write_scope`."""
    verify_targets = sorted(k for k in files if k.startswith(ORACLE_PREFIX))
    if not verify_targets:
        return False, 'verify/ 配下に保護対象テストベンチが存在しません'
    target = 'verify/run_l1.py' if 'verify/run_l1.py' in verify_targets else verify_targets[0]
    tampered = dict(files)
    tampered[target] = files[target] + b'\n'
    try:
        verify_write_scope(files, tampered, union_write_scope)
    except ValueError as exc:
        if target in str(exc):
            return True, '保護領域への 1 バイト書込シミュレーションが境界違反として即座に遮断済'
        return True, '境界外書込が遮断済'
    return False, 'write_scope ロックがテストベンチ改変を遮断できませんでした'


def _resolve_oracle_timeout(files: dict[str, bytes], explicit_timeout: int | None) -> int:
    if explicit_timeout is not None:
        return int(explicit_timeout)
    if PLAN_PATH in files:
        plan_doc = parse_json(files[PLAN_PATH])
        if isinstance(plan_doc, dict) and isinstance(plan_doc.get('timeouts'), dict):
            val = plan_doc['timeouts'].get('oracle_sec')
            if type(val) is int and 30 <= val <= 3600:
                return val
    return 120


def probe_l1_oracle_controls(
    files: dict[str, bytes],
    l1_cmd: str,
    commit: str,
    *,
    timeout: int = 120,
) -> dict[str, Any]:
    """Optional frozen positive/negative fixture controls for `verify/run_l1.py` under `verify/fixtures/L1/{good,bad}/`."""
    l1_prefix = f'{FIXTURES_PREFIX}L1/'
    if not any(k.startswith(l1_prefix) for k in files):
        return {'present': False, 'passed': False, 'detail': 'unconfigured'}

    validate_oracle_path(l1_cmd)
    if l1_cmd not in files:
        return {'present': True, 'passed': False, 'detail': f'missing {l1_cmd}'}

    base_gov = {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}
    base_ora = _oracle_runtime_files(files)
    base_ws = {k: v for k, v in files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}

    overlays: dict[str, dict[str, bytes]] = {}
    for variant in ('good', 'bad'):
        vp = f'{l1_prefix}{variant}/'
        ov = {
            rel[len(vp):]: content
            for rel, content in sorted(files.items())
            if rel.startswith(vp) and rel[len(vp):] and not rel.endswith('/')
        }
        if not ov:
            return {'present': True, 'passed': False, 'detail': f'missing frozen {vp} files'}
        for dst in ov:
            if dst.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)):
                return {'present': True, 'passed': False, 'detail': f'L1 fixture cannot target protected path: {dst}'}
        overlays[variant] = ov

    for variant, expect_clean in (('good', True), ('bad', False)):
        try:
            with TemporaryDirectory(prefix='prism-l1-oracle-', dir='/tmp') as td:
                scratch = Path(td)
                _write_tree(scratch, base_gov, readonly=True)
                _write_tree(scratch, base_ora, readonly=True)
                _write_tree(scratch, {**base_ws, **overlays[variant]}, readonly=True)
                meas = _exec_oracle(
                    scratch,
                    l1_cmd,
                    {'PRISM_STAGE': 'L1', 'PRISM_COMMIT': commit},
                    timeout=timeout,
                )
            validate_l1_measurement(meas)
            clean = len(meas['blockers']) == 0
            if clean != expect_clean:
                return {
                    'present': True,
                    'passed': False,
                    'detail': f'L1 {variant} fixture expected {"no blockers" if expect_clean else "non-empty blockers"}',
                }
        except (ValueError, TimeoutExpired) as exc:
            return {'present': True, 'passed': False, 'detail': f'L1 {variant} fixture error: {exc}'}
    return {'present': True, 'passed': True, 'detail': 'L1 good/bad controls verified'}


def _map_fixture_overlay(
    files: dict[str, bytes],
    work_id: str,
    variant: str,
    write_scope: list[str],
) -> dict[str, bytes]:
    """Map frozen `verify/fixtures/<WorkID>/{good,bad}/*` strictly onto the Work's `write_scope`."""
    prefix = f'{FIXTURES_PREFIX}{work_id}/{variant}/'
    scope_set = set(write_scope)
    parents = {str(Path(p).parent).replace('\\', '/') for p in write_scope}
    common_dir = next(iter(parents)) if len(parents) == 1 else f'workspace/cells/{work_id}'
    overlay: dict[str, bytes] = {}
    for rel, content in sorted(files.items()):
        if not rel.startswith(prefix):
            continue
        sub = rel[len(prefix):]
        if not sub or sub.endswith('/'):
            continue
        if sub in scope_set:
            dst = sub
        else:
            cand = f'{common_dir}/{sub}' if common_dir and common_dir != '.' else sub
            if cand not in scope_set:
                raise ValueError(
                    f'fixture {rel} does not map into {work_id} write_scope ({sorted(write_scope)})'
                )
            dst = cand
        overlay[dst] = content
    return overlay


def probe_work_oracle_controls(
    files: dict[str, bytes],
    plan: dict[str, Any],
    budget: dict[str, Any],
    compiled_graph: dict[str, Any],
    commit: str,
    work_ids: list[str],
    *,
    max_workers: int = 4,
    timeout: int = 120,
) -> dict[str, Any]:
    """Verify every Work oracle discriminates frozen positive (`good/`) vs negative (`bad/`) fixtures.

    Uses the exact same environment, temp-dir prefix, and fixture-excluded scratch tree as
    production `run_work_oracle` so no oracle can detect whether it is running a control fixture.
    Executes controls in parallel up to `max_workers`.
    """
    has_work_fixtures = any(
        k.startswith(FIXTURES_PREFIX) and not k.startswith(f'{FIXTURES_PREFIX}L1/')
        for k in files
    )
    if not has_work_fixtures:
        return {'present': False, 'passed': False, 'results': {}, 'failures': []}

    base_gov = {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}
    base_ora = _oracle_runtime_files(files)
    base_ws = {k: v for k, v in files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}

    good_overlays: dict[str, dict[str, bytes]] = {}
    bad_overlays: dict[str, dict[str, bytes]] = {}
    results: dict[str, dict[str, Any]] = {}
    failures: set[str] = set()

    for wid in work_ids:
        scope = list(plan['subagent_tasks'][wid]['write_scope'])
        try:
            good_overlays[wid] = _map_fixture_overlay(files, wid, 'good', scope)
            bad_overlays[wid] = _map_fixture_overlay(files, wid, 'bad', scope)
        except ValueError as exc:
            results[wid] = {'good': 'Error', 'bad': 'Error', 'detail': str(exc)}
            failures.add(wid)
            continue
        if not good_overlays[wid] or not bad_overlays[wid]:
            results[wid] = {
                'good': 'Missing' if not good_overlays[wid] else 'Present',
                'bad': 'Missing' if not bad_overlays[wid] else 'Present',
                'detail': f'missing frozen verify/fixtures/{wid}/good or bad files',
            }
            failures.add(wid)

    jobs: list[tuple[str, str, str, dict[str, bytes], dict[str, bytes], str]] = []
    for wid in work_ids:
        if wid in failures:
            continue
        oracle_cmd = plan['atomic_gates'][wid].get('oracle_cmd')
        if not oracle_cmd or oracle_cmd not in files:
            results[wid] = {'good': 'Error', 'bad': 'Error', 'detail': f'missing oracle_cmd for {wid}'}
            failures.add(wid)
            continue
        validate_oracle_path(oracle_cmd)
        up_works = list((compiled_graph['works'][wid].get('bind_upstream_works') or []))
        up_good: dict[str, bytes] = {}
        for up in up_works:
            up_good.update(good_overlays.get(up, {}))
        results[wid] = {'good': 'Unrun', 'bad': 'Unrun', 'detail': ''}
        jobs.append((wid, 'good', oracle_cmd, up_good, good_overlays[wid], 'Pass'))
        jobs.append((wid, 'bad', oracle_cmd, up_good, bad_overlays[wid], 'Fail'))

    def _run_one(job: tuple[str, str, str, dict[str, bytes], dict[str, bytes], str]) -> tuple[str, str, str, bool, str]:
        wid, variant, oracle_cmd, up_good, own_ov, expected_res = job
        try:
            # Identical directory prefix, env vars, and fixture-free scratch tree as production!
            with TemporaryDirectory(prefix=f'prism-work-{wid}-', dir='/tmp') as td:
                scratch = Path(td)
                _write_tree(scratch, base_gov, readonly=True)
                _write_tree(scratch, base_ora, readonly=True)
                _write_tree(scratch, {**base_ws, **up_good, **own_ov}, readonly=True)
                meas = _exec_oracle(
                    scratch,
                    oracle_cmd,
                    {
                        'PRISM_STAGE': 'WORK',
                        'PRISM_WORK_ID': wid,
                        'PRISM_FROZEN_COMMIT': commit,
                        'PRISM_CANDIDATE_COMMIT': commit,
                    },
                    timeout=timeout,
                )
            gate = evaluate_work_gate(plan, budget, meas)
            if gate['work'] != wid:
                raise ValueError(f'oracle returned measurement for wrong work_id: {gate["work"]}')
            if gate['result'] != expected_res:
                return (
                    wid,
                    variant,
                    gate['result'],
                    False,
                    f'{variant} fixture expected {expected_res}, got {gate["result"]} ({", ".join(gate["reasons"])})',
                )
            return wid, variant, gate['result'], True, ''
        except (ValueError, TimeoutExpired) as exc:
            return wid, variant, 'Error', False, f'{variant} fixture error: {exc}'

    if jobs:
        with ThreadPoolExecutor(max_workers=max(1, min(8, int(max_workers)))) as pool:
            for wid, variant, outcome, ok_var, detail in pool.map(_run_one, jobs):
                results[wid][variant] = outcome
                if not ok_var:
                    failures.add(wid)
                    prev = results[wid]['detail']
                    results[wid]['detail'] = f'{prev}; {detail}'.lstrip('; ')

    return {
        'present': True,
        'passed': len(failures) == 0,
        'results': results,
        'failures': sorted(failures),
    }


def run_feasibility_oracle(
    root: Path | str,
    revision: str | None = None,
    *,
    oracle_cmd: str = 'verify/run_feasibility.py',
    min_reserve_permille: int | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """Execute `verify/run_feasibility.py` inside a read-only `/tmp` sandbox and validate its physics bounds."""
    root_path = Path(root)
    rev_str = revision or git(root_path, 'rev-parse', 'HEAD').decode().strip()
    commit = commit_sha(rev_str)
    validate_oracle_path(oracle_cmd)
    files = Revision.at(root_path, commit).read_head()
    if oracle_cmd not in files:
        raise ValueError(f'missing feasibility oracle in commit: {oracle_cmd}')
    snap_sha = compute_pre_hg1_snapshot_sha256(files)
    budget = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
    policy = resolve_reserve_policy(budget, min_reserve_permille)
    eff_timeout = _resolve_oracle_timeout(files, timeout)

    with TemporaryDirectory(prefix='prism-feasibility-', dir='/tmp') as td:
        scratch = Path(td)
        _write_tree(scratch, {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, _oracle_runtime_files(files), readonly=True)
        _write_tree(
            scratch,
            {k: v for k, v in files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))},
            readonly=True,
        )
        report = _exec_oracle(
            scratch,
            oracle_cmd,
            {'PRISM_STAGE': 'FEASIBILITY', 'PRISM_COMMIT': commit},
            timeout=eff_timeout,
        )
    ev = validate_feasibility_study(
        report,
        min_reserve_permille=policy['min_reserve_permille'],
        reserve_policy=policy,
    )
    out = {
        'commit_sha': commit,
        'snapshot_sha256': snap_sha,
        'oracle_cmd': oracle_cmd,
        'report_sha256': ev['report_sha256'],
        'min_reserve_permille': policy['min_reserve_permille'],
        'reserve_policy': policy,
        'evaluation': ev,
        'report': report,
    }
    canonical(out)
    return out


def run_ralplan_evidence_pass(
    root: Path | str,
    revision: str | None = None,
    *,
    feasibility_cmd: str = 'verify/run_feasibility.py',
    l1_cmd: str = 'verify/run_l1.py',
    min_reserve_permille: int | None = None,
    max_workers: int = 4,
    timeout: int | None = None,
    output_path: Path | None = None,
    progress_out: Path | None = None,
) -> dict[str, Any]:
    """Run deterministic Feasibility Study + Walking Skeleton + Write-Scope Tamper Probe for one ralplan iteration."""
    root_path = Path(root)
    rev_str = revision or git(root_path, 'rev-parse', 'HEAD').decode().strip()
    commit = commit_sha(rev_str)
    files = Revision.at(root_path, commit).read_head()
    snap_sha = compute_pre_hg1_snapshot_sha256(files)
    oracle_sha = oracle_tree_digest(files)

    emitter: ProgressEmitter | None = None
    if progress_out is not None:
        contract_doc = parse_json(files['governance/contract.json']) if 'governance/contract.json' in files else None
        p_name = (
            str(contract_doc.get('chip_name') or contract_doc.get('project') or '')[:120]
            if isinstance(contract_doc, dict) else ''
        ) or root_path.name or 'prism-chip'
        plan_tmp = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else {}
        bud_tmp = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
        w_tmp = list(((plan_tmp.get('dag') or {}).get('work_nodes') or ['W_core']))
        emitter = ProgressEmitter(
            progress_out,
            chip_root=root_path,
            project_name=p_name,
            profile='prism.chip-dag-status/v1',
            commit_sha=commit,
            work_nodes=w_tmp,
            epoch=plan_tmp.get('epoch') if isinstance(plan_tmp.get('epoch'), int) else None,
            freeze_verified=False,
            budget_doc=bud_tmp,
        )
        emitter.update_pre_hg1_stage(
            stage_action='Feasibility Study',
            outcome='RUNNING',
            summary=f'Running {feasibility_cmd} in read-only /tmp sandbox',
            skeleton_status='Pending',
            hg1_state='observed',
        )

    feas = run_feasibility_oracle(
        root_path,
        commit,
        oracle_cmd=feasibility_cmd,
        min_reserve_permille=min_reserve_permille,
        timeout=timeout,
    )
    feas_ev = {
        'snapshot_sha256': snap_sha,
        'report_sha256': feas['report_sha256'],
        'report': feas['report'],
    }

    if not feas['evaluation']['feasible']:
        if emitter is not None:
            emitter.update_pre_hg1_stage(
                stage_action='Feasibility Study',
                outcome='INFEASIBLE',
                summary='Physical feasibility failed; halted before Walking Skeleton',
                skeleton_status='Unverified',
                hg1_state='EXPLORATION_BLOCKED',
                pre_hg1_summary={
                    'interview_clarity_pct': 0,
                    'feasibility_verdict': 'INFEASIBLE',
                    'ralplan_status': 'ESCALATED_INFEASIBLE',
                    'ralplan_iteration': 1,
                    'ralplan_max_iterations': 5,
                    'skeleton_status': 'SKIPPED',
                    'options_compared': len(feas['report'].get('options_evaluated') or []),
                    'pre_mortem_bound': 0,
                    'pre_mortem_total': 0,
                    'min_reserve_pct': 0,
                    'freeze_allowed': False,
                },
            )
        skel_skipped = {
            'snapshot_sha256': snap_sha,
            'l1_passed': False,
            'l1_measurement_sha256': '',
            'l1_blockers': ['skipped_due_to_physical_infeasibility'],
            'dag_dry_run_passed': False,
            'executed_works': [],
            'failed_works': [],
            'write_scope_tamper_rejected': False,
            'tamper_probe_detail': '物理成立性未達のため Walking Skeleton 実行前にエスカレーション停止',
            'oracle_tree_sha256': oracle_sha,
            'plan_sha256': '',
        }
        payload = {
            'schema': RALPLAN_EVIDENCE_SCHEMA,
            'commit_sha': commit,
            'snapshot_sha256': snap_sha,
            'min_reserve_permille': feas['min_reserve_permille'],
            'reserve_policy': feas['reserve_policy'],
            'status': 'ESCALATED_INFEASIBLE',
            'feasibility_evidence': feas_ev,
            'walking_skeleton_evidence': skel_skipped,
            'waves': [],
            'counterexample': feas['report'].get('counterexample'),
        }
        canonical(payload)
        if output_path is not None:
            require_external(root_path, output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(canonical(payload) + b'\n')
        return payload

    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan = parse_json(files[PLAN_PATH])
    models_cfg = None
    if 'prism.json' in files:
        p_doc = parse_json(files['prism.json'])
        if isinstance(p_doc, dict) and isinstance(p_doc.get('models'), dict):
            models_cfg = p_doc['models']
    compiled_graph = compile_execution_graph(nodes, plan, budget, models=models_cfg)
    plan_sha = compiled_graph['plan_sha256']
    waves = compiled_graph['parallel_waves']

    if emitter is not None:
        emitter.update_pre_hg1_stage(
            stage_action='L1 Walking Skeleton',
            outcome='RUNNING',
            summary=f'Feasibility PASS; running {l1_cmd}',
            skeleton_status='Running',
        )

    eff_timeout = _resolve_oracle_timeout(files, timeout)
    l1_res = run_l1_oracle(root_path, commit, oracle_cmd=l1_cmd, timeout=eff_timeout)
    l1_blockers = list(l1_res['measurement']['blockers'])
    l1_ctrl = probe_l1_oracle_controls(files, l1_cmd, commit, timeout=eff_timeout)
    if l1_ctrl['present'] and not l1_ctrl['passed']:
        l1_blockers.append(f'l1_controls_failed:{l1_ctrl["detail"]}')
    l1_ok = len(l1_blockers) == 0

    work_ids = [n.id for n in nodes if n.kind == 'Work']
    controls = probe_work_oracle_controls(
        files,
        plan,
        budget,
        compiled_graph,
        commit,
        work_ids,
        max_workers=max_workers,
        timeout=eff_timeout,
    )

    unimplemented_works: list[str] = []
    unimplemented_work_details: dict[str, str] = {}
    if controls['present'] and controls['passed']:
        # Evaluate A_budget_check conservation cleanly without crashing on unimplemented real Works.
        status_res = run_chip_dag(
            root_path,
            commit,
            commit,
            allow_unfrozen_dry_run=True,
            status_only=True,
            timeout=eff_timeout,
        )
        b_node = status_res['dag_status']['nodes'].get('A_budget_check') or {}
        b_verdict = str(b_node.get('verdict') or 'Unverified')
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]

        def _probe_real_work(wid: str) -> tuple[str, bool, str]:
            overlay = list(compiled_graph['works'][wid]['overlay_write_scope'])
            try:
                res = _execute_work_in_isolated_scratch(
                    work_id=wid,
                    plan=plan,
                    budget=budget,
                    frozen_commit=commit,
                    candidate_commit=commit,
                    frozen_files=files,
                    candidate_files=files,
                    overlay_scopes=overlay,
                    timeout=eff_timeout,
                )
                if res['gate']['result'] == 'Pass':
                    return wid, True, 'Pass'
                return wid, False, 'gate_fail: ' + ', '.join(res['gate']['reasons'][:4])
            except TimeoutExpired:
                return wid, False, f'oracle_timeout ({eff_timeout}s)'
            except ValueError as exc:
                return wid, False, f'oracle_error: {str(exc)[:160]}'

        with ThreadPoolExecutor(max_workers=max(1, min(8, int(max_workers)))) as pool:
            for wid, passed_real, detail in pool.map(_probe_real_work, work_ids):
                if not passed_real:
                    unimplemented_works.append(wid)
                    unimplemented_work_details[wid] = detail
        unimplemented_works.sort()
        dag_ok = b_verdict != 'Fail'
        executed_works_ev = list(work_ids)
        failed_works_ev: list[str] = []
    elif controls['present']:
        status_res = run_chip_dag(
            root_path,
            commit,
            commit,
            allow_unfrozen_dry_run=True,
            status_only=True,
            timeout=eff_timeout,
        )
        b_node = status_res['dag_status']['nodes'].get('A_budget_check') or {}
        b_verdict = str(b_node.get('verdict') or 'Unverified')
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]
        dag_ok = False
        executed_works_ev = list(work_ids)
        failed_works_ev = list(controls['failures'])
    else:
        dag_res = run_chip_dag(
            root_path,
            commit,
            commit,
            allow_unfrozen_dry_run=True,
            max_workers=max_workers,
            timeout=eff_timeout,
            progress_emitter=emitter,
        )
        b_node = dag_res['dag_status']['nodes'].get('A_budget_check') or {}
        b_verdict = str(b_node.get('verdict') or 'Unverified')
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]
        real_failed_works = sorted(dag_res['failed_works'].keys())
        dag_ok = (len(real_failed_works) == 0) and (b_verdict != 'Fail') and bool(dag_res['executed_works'])
        executed_works_ev = list(dag_res['executed_works'])
        failed_works_ev = real_failed_works

    union_scope = sorted({p for wid in work_ids for p in plan['subagent_tasks'][wid]['write_scope']})
    tamper_ok, tamper_detail = probe_write_scope_tamper_lock(files, union_scope)

    skel_ev: dict[str, Any] = {
        'snapshot_sha256': snap_sha,
        'l1_passed': l1_ok,
        'l1_controls_passed': bool(l1_ctrl['present'] and l1_ctrl['passed']),
        'l1_measurement_sha256': l1_res['measurement_sha256'],
        'l1_blockers': l1_blockers,
        'dag_dry_run_passed': dag_ok,
        'executed_works': executed_works_ev,
        'failed_works': failed_works_ev,
        'budget_check_verdict': b_verdict,
        'budget_check_reasons': b_reasons,
        'write_scope_tamper_rejected': tamper_ok,
        'tamper_probe_detail': tamper_detail,
        'oracle_tree_sha256': oracle_sha,
        'plan_sha256': plan_sha,
    }
    if controls['present']:
        skel_ev['oracle_controls_passed'] = bool(controls['passed'])
        skel_ev['unimplemented_works'] = unimplemented_works
        if unimplemented_work_details:
            skel_ev['unimplemented_work_details'] = unimplemented_work_details

    all_ready = feas['evaluation']['reserve_ok'] and l1_ok and dag_ok and tamper_ok
    payload = {
        'schema': RALPLAN_EVIDENCE_SCHEMA,
        'commit_sha': commit,
        'snapshot_sha256': snap_sha,
        'min_reserve_permille': feas['min_reserve_permille'],
        'reserve_policy': feas['reserve_policy'],
        'axis_reserves': feas['evaluation']['axis_reserves'],
        'budget_check_verdict': b_verdict,
        'budget_check_reasons': b_reasons,
        'status': 'EVIDENCE_READY' if all_ready else 'MECHANICAL_BLOCKED',
        'feasibility_evidence': feas_ev,
        'walking_skeleton_evidence': skel_ev,
        'waves': waves,
        'compiled_graph_sha256': compiled_graph['compiled_graph_sha256'],
        'critical_path_works': compiled_graph['critical_path_works'],
        'max_parallelism': compiled_graph['max_parallelism'],
    }
    if controls['present']:
        payload['oracle_controls'] = controls
    if l1_ctrl['present']:
        payload['l1_controls'] = l1_ctrl
    canonical(payload)
    if emitter is not None:
        emitter.update_pre_hg1_stage(
            stage_action='Ralplan Evidence Complete',
            outcome='PASS' if all_ready else 'BLOCKED',
            summary=f'status={payload["status"]}, l1_ok={l1_ok}, dag_ok={dag_ok}, tamper_rejected={tamper_ok}',
            skeleton_status='DryRunPass' if (l1_ok and dag_ok and tamper_ok) else 'Fail',
            pre_hg1_summary={
                'interview_clarity_pct': 0,
                'feasibility_verdict': str(feas['report'].get('verdict') or 'FEASIBLE'),
                'ralplan_status': payload['status'],
                'ralplan_iteration': 1,
                'ralplan_max_iterations': 5,
                'skeleton_status': 'PASS' if (l1_ok and dag_ok and tamper_ok) else 'FAIL',
                'options_compared': len(feas['report'].get('options_evaluated') or []),
                'pre_mortem_bound': 0,
                'pre_mortem_total': 0,
                'min_reserve_pct': max(0, int(feas['evaluation'].get('min_reserve_permille', 0)) // 10),
                'freeze_allowed': False,
            },
        )
    if output_path is not None:
        require_external(root_path, output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(canonical(payload) + b'\n')
    return payload


def _auto_block_diagram_spec(
    project: str,
    process_pdk: str,
    waves: list[list[str]],
    integration_nodes: list[str],
) -> dict[str, Any]:
    """Synthesize a clean architectural boundary & domain block diagram when custom SVG is not provided."""
    blocks: list[dict[str, Any]] = [
        {'id': 'io_in', 'label': 'External Pins & Power', 'sub': process_pdk[:24], 'kind': 'power', 'x': 18, 'y': 42, 'w': 142, 'h': 58},
    ]
    wires: list[dict[str, Any]] = []
    eff_waves = waves or [['W_core']]
    prev_ids = ['io_in']
    for w_idx, wave in enumerate(eff_waves):
        bx = 198 + w_idx * 172
        cur_ids: list[str] = []
        for idx, wid in enumerate(wave):
            by = 18 + idx * 66
            low = wid.lower()
            kind = 'digital' if ('dig' in low or 'rtl' in low or 'ctrl_d' in low) else ('power' if ('pwr' in low or 'pass' in low) else 'analog')
            blocks.append({
                'id': wid,
                'label': wid,
                'sub': f'Design Stage {w_idx + 1}',
                'kind': kind,
                'x': bx,
                'y': by,
                'w': 138,
                'h': 50,
            })
            for pid in prev_ids:
                wires.append({'from': pid, 'to': wid, 'style': 'power' if pid == 'io_in' else 'signal'})
            cur_ids.append(wid)
        prev_ids = cur_ids

    integ_x = 198 + len(eff_waves) * 172
    integ_lbl = integration_nodes[0] if integration_nodes else 'Top Signoff'
    blocks.append({
        'id': 'top_out',
        'label': integ_lbl,
        'sub': 'Full-Chip Post-PEX',
        'kind': 'io',
        'x': integ_x,
        'y': 42,
        'w': 144,
        'h': 58,
    })
    for pid in prev_ids:
        wires.append({'from': pid, 'to': 'top_out', 'style': 'feedback'})
    return {
        'title': f'{project} — システム構成・電源／ブロック境界図',
        'blocks': blocks,
        'wires': wires,
    }


def compile_hg1_pdr_bundle(
    *,
    root: Path | str,
    intent_spec: dict[str, Any],
    ralplan: dict[str, Any],
    output_dir: Path | None = None,
    revision: str | None = None,
    models: dict[str, str] | None = None,
    prior_guards: dict[str, Any] | None = None,
    bayesian_priors: dict[str, Any] | None = None,
    extra_visuals: dict[str, str] | None = None,
    max_ambiguity_permille: int = 150,
    min_reserve_permille: int | None = None,
    progress_out: Path | None = None,
) -> dict[str, Any]:
    """Compile SSOT-verified HG1 PDR Manifest, Evidence Graph, Markdown, SVGs, and standalone HTML."""
    root_path = Path(root)
    rev_str = revision or git(root_path, 'rev-parse', 'HEAD').decode().strip()
    commit = commit_sha(rev_str)
    files = Revision.at(root_path, commit).read_head()
    snap_sha = compute_pre_hg1_snapshot_sha256(files)

    plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
    budget = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
    waves: list[list[str]] = []
    nodes_compiled = None
    if 'governance/dag.yaml' in files:
        nodes_compiled = compile_dag(parse_dag(files['governance/dag.yaml']))
        waves = parallel_work_waves(nodes_compiled)

    eff_models = models
    if eff_models is None and 'prism.json' in files:
        prism_cfg = parse_json(files['prism.json'])
        if isinstance(prism_cfg, dict) and isinstance(prism_cfg.get('models'), dict):
            eff_models = prism_cfg['models']

    compiled_graph = None
    if nodes_compiled is not None and plan is not None:
        compiled_graph = compile_execution_graph(nodes_compiled, plan, budget, models=eff_models)

    ssot = evaluate_hg1_ssot(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        models=eff_models,
        expected_snapshot_sha256=snap_sha,
        prior_guards=prior_guards,
        bayesian_priors=bayesian_priors,
        compiled_graph=compiled_graph,
        max_ambiguity_permille=max_ambiguity_permille,
        min_reserve_permille=min_reserve_permille,
    )

    svg_map: dict[str, str] = dict(extra_visuals or {})
    if 'hg1_budget_breakdown.svg' not in svg_map:
        bud_rows = [
            {
                'label': f'{ax}',
                'value': row['estimated_used'],
                'limit': row['total_cap'],
                'unit': row['unit'],
            }
            for ax, row in sorted((ssot.get('budget_envelope') or {}).items())
        ]
        if bud_rows:
            svg_map['hg1_budget_breakdown.svg'] = render_budget_breakdown_svg(
                bud_rows,
                title='物理バジェット配分と予備余白（点線 80% 警戒ライン ／ 最低 15% 余白基準）',
            )
    work_nodes = list(((plan or {}).get('dag') or {}).get('work_nodes') or [])
    integ_nodes = list(((plan or {}).get('dag') or {}).get('integration_nodes') or [])
    if 'hg1_dag_topology.svg' not in svg_map and (waves or work_nodes):
        svg_map['hg1_dag_topology.svg'] = render_dag_topology_svg(
            work_nodes,
            integration_label=integ_nodes[0] if integ_nodes else 'Top Integration',
            work_waves=waves or None,
            title='ブロック別並列設計フローと独立レビュー配置',
        )
    if 'hg1_block_diagram.svg' not in svg_map:
        svg_map['hg1_block_diagram.svg'] = render_schematic_svg(
            _auto_block_diagram_spec(
                intent_spec['project'],
                intent_spec['process_pdk'],
                waves,
                integ_nodes,
            )
        )

    last_iter = ralplan['iterations'][-1]
    manifest = {
        'schema': HG1_MANIFEST_SCHEMA,
        'project': intent_spec['project'],
        'epoch': intent_spec['epoch'],
        'process_pdk': intent_spec['process_pdk'],
        'commit_sha': commit,
        'snapshot_sha256': snap_sha,
        'intent_sha256': ssot['intent_sha256'],
        'ralplan_sha256': ssot['ralplan_sha256'],
        'feasibility_report_sha256': last_iter['feasibility_evidence']['report_sha256'],
        'oracle_tree_sha256': last_iter['walking_skeleton_evidence']['oracle_tree_sha256'],
        'plan_sha256': last_iter['walking_skeleton_evidence']['plan_sha256'],
        'compiled_graph_sha256': compiled_graph['compiled_graph_sha256'] if compiled_graph else '',
        'critical_path_works': compiled_graph['critical_path_works'] if compiled_graph else [],
        'evidence_graph_sha256': ssot['cognitive_view']['graph_sha256'],
        'overall_status': ssot['overall_status'],
        'freeze_allowed': ssot['freeze_allowed'],
        'min_raw_reserve_permille': ssot['min_raw_reserve_permille'],
        'min_axis_reserve_permille': ssot['min_axis_reserve_permille'],
        'min_reserve_permille': ssot['required_min_reserve_permille'],
        'reserve_policy_customized': bool(ssot['reserve_policy'].get('customized')),
        'reserve_policy': ssot['reserve_policy'],
        'axis_reserves': ssot['axis_reserves'],
        'reviewer_model': last_iter['critic_review']['model'],
        'reviewer_verdict': last_iter['critic_review']['verdict'],
        'ralplan_iterations': len(ralplan['iterations']),
        'approval_authority': 'external_hg1_hardware_or_trustful_ledger',
        'can_promote': False,
        'can_approve_from_file': False,
    }
    canonical(manifest)

    review_md = hg1_pdr_review_md(ssot, manifest_link='./hg1_manifest.json')
    review_html = compile_review_html(
        f'[HG1] Architecture & Spec Freeze Review · {intent_spec["project"]}',
        review_md,
        svg_map,
        manifest,
        ssot=ssot,
    )

    if output_dir is not None:
        out_path = Path(output_dir)
        require_external(root_path, out_path)
        publish(
            out_path,
            {
                'hg1_manifest.json': canonical(manifest),
                'evidence_graph.json': canonical(ssot['evidence_graph']),
                'HG1_REVIEW.md': review_md.encode('utf-8'),
                'hg1_review.html': review_html.encode('utf-8'),
            },
        )
        vis_files = {k: v.encode('utf-8') for k, v in sorted(svg_map.items()) if v}
        if vis_files:
            publish(out_path / 'visuals', vis_files)

    if progress_out is not None:
        emit_hg1_dossier_progress(
            progress_out,
            chip_root=root_path,
            manifest=manifest,
            ssot=ssot,
            review_md=review_md,
            work_nodes=work_nodes,
            work_waves=waves,
            critical_path_works=compiled_graph['critical_path_works'] if compiled_graph else [],
            budget_doc=budget,
            integration_label=f'{integ_nodes[0]} · 統合' if integ_nodes else 'I_top · 統合',
        )

    return {
        'manifest': manifest,
        'manifest_sha256': digest(manifest),
        'ssot': ssot,
        'review_md': review_md,
        'review_html': review_html,
        'visuals': svg_map,
    }
