"""Deterministic Pre-HG1 evidence pass for `prism-ralplan`.

Executes inside read-only `/tmp` sandboxes against pinned Git commits:
1. `run_feasibility_oracle`: Runs `verify/run_feasibility.py` (`prism.feasibility-study/v1`) and validates
   physics bounds, PDK probe digests, and >= 15% physical budget reserve.
2. `run_ralplan_evidence_pass`: Executes Feasibility Study (short-circuiting on INFEASIBLE before spending
   any Reviewer tokens), validates `governance/*`, runs L1 Walking Skeleton + Multi-Wave Work DAG dry-run,
   and proves 1-byte `verify/` tamper rejection via `verify_write_scope`.

Oracle controls live in `pre_hg1_controls.py`, blocked reasons and the HG1 dossier in `pre_hg1_bundle.py`. This module
re-exports their public API.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any
import yaml

from prism_core.analysis import model_alias
from prism_core.assurance import OPTIONAL_MODEL_ROLES, REQUIRED_MODEL_ROLES
from prism_core.assumptions import ASSUMPTIONS_PATH, validate_assumptions
from prism_core.canonical import canonical, commit_sha
from prism_core.chip_dag import evaluate_pre_hg1_dag
from prism_core.compute_budget import evaluate_pre_hg1_budget
from prism_core.connectivity import CONNECTIVITY_PATH, validate_connectivity
from prism_core.dag import compile_dag
from prism_core.graph_compiler import compile_execution_graph
from prism_core.plan import PLAN_PATH
from prism_core.plan_lint import lint_unreferenced_numeric_prose
from prism_core.review_facts import kickoff_comparison, negative_coverage
from prism_core.pre_hg1 import evaluate_spec_coverage, resolve_reserve_policy, validate_feasibility_study, validate_intent_spec
from prism_core.work_contract import resolve_top_integration_node, validate_oracle_path
from .oracle_cpu import observe

from .documents import parse_dag, parse_json, parse_quantities
from .git_snapshot import Revision, check_snapshot_capacity, git, require_external
from .interview_session import (
    build_starter_intent_spec,
    format_interview_report_text,
    resolve_default_interview_log_path,
    run_interview_turn,
)
from .oracle_runner import _execute_work_in_isolated_scratch, oracle_tree_digest, run_chip_dag, run_l1_oracle
from .pre_hg1_bundle import (
    _toolchain_reasons, _preparation,
    HG1_MANIFEST_SCHEMA,
    build_pre_hg1_blocked_reasons,
    compile_hg1_pdr_bundle,
    compute_pre_hg1_snapshot_sha256,
)
from .pre_hg1_controls import (
    _cached_control, _input_digest, scheduled_costs,
    _write_work_cache,
    exec_in_sandbox,
    probe_integration_oracle_controls,
    probe_l1_oracle_controls,
    probe_work_oracle_controls,
    probe_write_scope_tamper_lock,
)
from .pre_hg1_cpu import _CapReached, _PassMeter, _forecast
from .pre_hg1_ledger import exclusive_cpu_ledger, read_cpu_state
from .progress import ProgressEmitter, resolve_default_progress_path
from .scaffold import check_model_policy
from .toolchain_runner import check_toolchain, has_toolchain_declaration, resolve_oracle_toolchain_env

RALPLAN_EVIDENCE_SCHEMA = 'prism.ralplan-evidence/v1'
CONTRACT_PATH = 'governance/contract.json'
BUDGET_PATH = 'governance/budget.yaml'

Files = dict[str, bytes]
Reasons = list[dict[str, str]]


def _resolve_oracle_timeout(files: Files, explicit_timeout: int | None) -> int:
    if explicit_timeout is not None:
        return int(explicit_timeout)
    if PLAN_PATH in files:
        plan_doc = parse_json(files[PLAN_PATH])
        if isinstance(plan_doc, dict) and isinstance(plan_doc.get('timeouts'), dict):
            val = plan_doc['timeouts'].get('oracle_sec')
            if type(val) is int and 30 <= val <= 3600:
                return val
    return 120


def _resolve_commit(root: Path, revision: str | None) -> str:
    return commit_sha(revision or git(root, 'rev-parse', 'HEAD').decode().strip())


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
    commit = _resolve_commit(root_path, revision)
    validate_oracle_path(oracle_cmd)
    files = Revision.at(root_path, commit).read_head()
    if oracle_cmd not in files:
        raise ValueError(f'missing feasibility oracle in commit: {oracle_cmd}')
    snap_sha = compute_pre_hg1_snapshot_sha256(files)
    budget = parse_quantities(files[BUDGET_PATH]) if BUDGET_PATH in files else None
    policy = resolve_reserve_policy(budget, min_reserve_permille)
    report = exec_in_sandbox(
        files, {}, oracle_cmd, {'PRISM_STAGE': 'FEASIBILITY', 'PRISM_COMMIT': commit},
        prefix='prism-feasibility-',
        timeout=_resolve_oracle_timeout(files, timeout),
        toolchain_env=resolve_oracle_toolchain_env(files),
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


def _parse_optional(files: Files, path: str, parse: Any) -> Any:
    """Parse a committed document for display only; the gates report a malformed one."""
    try:
        return parse(files[path]) if path in files else None
    except ValueError:
        return None


def _start_progress(root: Path, commit: str, files: Files, progress_out: Path | None, feasibility_cmd: str) -> ProgressEmitter | None:
    target = progress_out if progress_out is not None else resolve_default_progress_path(root)
    if target is None:
        return None
    contract = _parse_optional(files, CONTRACT_PATH, parse_json)
    named = str(contract.get('chip_name') or contract.get('project') or '')[:120] if isinstance(contract, dict) else ''
    parsed_plan = _parse_optional(files, PLAN_PATH, parse_json)
    plan: dict[str, Any] = parsed_plan if isinstance(parsed_plan, dict) else {}
    emitter = ProgressEmitter(
        target,
        chip_root=root,
        project_name=named or root.name or 'prism-chip',
        profile='prism.chip-dag-status/v1',
        commit_sha=commit,
        work_nodes=list(((plan.get('dag') or {}).get('work_nodes') or ['W_core'])),
        epoch=plan.get('epoch') if isinstance(plan.get('epoch'), int) else None,
        freeze_verified=False,
        budget_doc=_parse_optional(files, BUDGET_PATH, parse_quantities),
    )
    emitter.update_pre_hg1_stage(
        stage_action='Feasibility Study',
        outcome='RUNNING',
        summary=f'Running {feasibility_cmd} in read-only /tmp sandbox',
        skeleton_status='Pending',
        hg1_state='pre_hg1',
    )
    return emitter


@dataclass
class _EvidencePass:
    """Pinned inputs, progress channel and output file of one evidence pass."""

    root: Path
    commit: str
    files: Files
    snapshot_sha: str
    oracle_sha: str
    emitter: ProgressEmitter | None
    output_path: Path | None
    min_reserve_permille: int | None
    interview: dict[str, Any] = field(default_factory=dict)
    meter: _PassMeter | None = None

    def emit(self, **stage: Any) -> None:
        if self.emitter is not None:
            self.emitter.update_pre_hg1_stage(**stage)

    def publish(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.meter is not None and self.meter.active:
            spent = self.meter.charge()
            policy = parse_json(self.files[PLAN_PATH]).get('compute_budget') if PLAN_PATH in self.files else None
            if policy:
                usage = evaluate_pre_hg1_budget(policy, spent_pre_hg1_cpu_ms=spent)
                payload['pre_hg1_budget'] = usage
                if usage['budget_reached']:
                    payload.setdefault('blocked_reasons', []).append(_cap_reason(usage))
        if self.meter and self.meter.estimate is not None:
            payload['pre_hg1_estimate'] = self.meter.estimate
        canonical(payload)
        if self.output_path is not None:
            require_external(self.root, self.output_path)
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            self.output_path.write_bytes(canonical(payload) + b'\n')
        return payload

    def header(self) -> dict[str, Any]:
        return {'schema': RALPLAN_EVIDENCE_SCHEMA, 'commit_sha': self.commit, 'snapshot_sha256': self.snapshot_sha}

    def unrun_skeleton(self, blocker: str, detail: str) -> dict[str, Any]:
        """Walking-skeleton evidence of a pass that stopped before running it."""
        return {
            'snapshot_sha256': self.snapshot_sha,
            'l1_passed': False,
            'l1_measurement_sha256': '',
            'l1_blockers': [blocker],
            'dag_dry_run_passed': False,
            'executed_works': [],
            'failed_works': [],
            'write_scope_tamper_rejected': False,
            'tamper_probe_detail': detail,
            'oracle_tree_sha256': self.oracle_sha,
            'plan_sha256': '',
        }

    def halt(self, action: str, summary: str, reasons: Reasons, blocker: str, detail: str, **extra: Any) -> dict[str, Any]:
        """Stop before the Feasibility Study with zero inference spent."""
        self.emit(
            stage_action=action, outcome='BLOCKED', summary=summary, skeleton_status='Fail', hg1_state='pre_hg1',
            blocked_reasons=reasons, work_states={w: 'Unverified' for w in extra.get('unverified_works', [])},
        )
        return self.publish({
            **self.header(),
            'min_reserve_permille': self.min_reserve_permille or 150,
            'axis_reserves': [],
            'status': 'MECHANICAL_BLOCKED',
            'blocked_reasons': reasons,
            **extra,
            'feasibility_evidence': {},
            'walking_skeleton_evidence': self.unrun_skeleton(blocker, detail),
            'waves': [],
        })

    def summary(self, feas: dict[str, Any], verdict: str, ralplan_status: str, skeleton_status: str) -> dict[str, Any]:
        """Dashboard summary: interview context of the running dossier plus the measured reserve."""
        interview = self.interview
        clarity = interview.get('clarity_permille') if isinstance(interview.get('clarity_permille'), int) else None
        evaluation = feas['evaluation']
        reserve = evaluation.get('min_raw_reserve_permille', evaluation.get('min_axis_reserve_permille'))
        return {
            'interview_clarity_pct': (clarity // 10) if clarity is not None else None,
            'interview_clarity_permille': clarity,
            'interview_skipped': bool(interview.get('interview_skipped')),
            'interview_scored_by': str(interview.get('scored_by') or ''),
            'feasibility_verdict': verdict,
            'ralplan_status': ralplan_status,
            'ralplan_iteration': 0,
            'ralplan_max_iterations': 5,
            'skeleton_status': skeleton_status,
            'options_compared': len(feas['report'].get('options_evaluated') or []),
            'pre_mortem_bound': 0,
            'pre_mortem_total': 0,
            'min_reserve_pct': (int(reserve) // 10) if type(reserve) is int else None,
            'min_reserve_permille': int(reserve) if type(reserve) is int else None,
            'required_reserve_permille': int(feas.get('min_reserve_permille', 150)),
            'freeze_allowed': False,
        }


def _check_contract(ctx: _EvidencePass) -> dict[str, Any] | None:
    """Validate governance/contract.json canonical JSON (exact integers, no floats) BEFORE toolchain checks
    so contract formatting errors are never misclassified as PDK/EDA toolchain anomalies.
    """
    if CONTRACT_PATH not in ctx.files:
        return None
    try:
        parse_json(ctx.files[CONTRACT_PATH])
        return None
    except ValueError as exc:
        err_msg = str(exc)
    is_float = 'float' in err_msg.lower()
    return ctx.halt(
        'Contract Validation',
        f'governance/contract.json validation failed: {err_msg[:120]}',
        [{
            'code': 'CONTRACT_JSON_INVALID',
            'target': CONTRACT_PATH,
            'node': 'skeleton',
            'actual': err_msg[:120],
            'threshold': '正規 JSON（浮動小数不可・整数単位）' if is_float else '正規 JSON オブジェクト',
            'next_action': (
                'governance/contract.json の小数値を整数単位（ms/us/ns/uV/uA 等）へ換算してコミットしてください'
                if is_float
                else 'governance/contract.json の JSON 構文とキー制約を修正してコミットしてください'
            ),
            'owner': 'human',
        }],
        'contract_json_invalid',
        'governance/contract.json の構文または整数規約エラーのため停止',
    )


def _check_toolchain(ctx: _EvidencePass) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """G-07 / H-09: verify the declared PDK & EDA toolchain BEFORE the Feasibility Study or any LLM tokens.

    Returns (provenance, halted payload).
    """
    files = ctx.files
    prism_cfg = parse_json(files['prism.json']) if 'prism.json' in files else None
    if not has_toolchain_declaration(files=files):
        if not (isinstance(prism_cfg, dict) and prism_cfg.get('mode') == 'chip'):
            return None, None
        return None, ctx.halt(
            'Toolchain Pre-Check',
            'governance/toolchain.json is required in chip mode before Feasibility Study',
            [{
                'code': 'TOOLCHAIN_DECLARATION_MISSING',
                'target': 'governance/toolchain.json',
                'node': 'skeleton',
                'actual': '未作成',
                'threshold': 'chip モード必須の PDK・EDA ツール宣言',
                'next_action': 'governance/toolchain.json を作成してコミットし、prism toolchain check --root . を通してください',
                'owner': 'human',
            }],
            'toolchain_declaration_missing',
            'governance/toolchain.json が未作成のため停止',
            toolchain_check={'error': 'missing governance/toolchain.json in chip mode'},
        )
    result: dict[str, Any] | None = None
    error = ''
    try:
        result = check_toolchain(ctx.root, files=files, run_smoke=True)
        if result['ok']:
            runtime = resolve_oracle_toolchain_env(files)
            if runtime is None:
                raise ValueError('missing oracle environment after smoke test')
            actual = dict(runtime['provenance'])
            actual.pop('runtime_files_sha256', None)
            if actual != result['provenance']:
                raise ValueError('EDA/PDK selected for execution differs from the smoke-tested tools')
            return runtime['provenance'], None
        error = result['formatted_text']
    except ValueError as exc:
        error = str(exc)
    return None, ctx.halt(
        'Toolchain Pre-Check',
        'Declared PDK/EDA toolchain check failed before Feasibility Study',
        _toolchain_reasons(ctx.root, result, error),
        'toolchain_check_failed',
        'PDK/EDA ツール未導入または版不一致のため停止',
        toolchain_check={k: v for k, v in result.items() if k != 'pdk_recipe'} if result else {'error': error},
    )


def _run_feasibility(ctx: _EvidencePass, oracle_cmd: str, timeout: int | None) -> dict[str, Any]:
    try:
        return run_feasibility_oracle(
            ctx.root, ctx.commit, oracle_cmd=oracle_cmd, min_reserve_permille=ctx.min_reserve_permille, timeout=timeout,
        )
    except Exception as exc:
        ctx.emit(
            stage_action='Feasibility Study',
            outcome='ERROR',
            summary=f'Feasibility Study error: {exc}',
            skeleton_status='Fail',
            hg1_state='pre_hg1',
            blocked_reasons=[{
                'code': 'FEASIBILITY_ERROR',
                'target': oracle_cmd,
                'node': 'skeleton',
                'actual': str(exc)[:120],
                'threshold': '正常終了',
                'next_action': 'verify/run_feasibility.py とツール環境を確認してください',
                'owner': 'ai',
            }],
        )
        raise


def _escalate_infeasible(ctx: _EvidencePass, feas: dict[str, Any], feas_ev: dict[str, Any]) -> dict[str, Any]:
    reasons = build_pre_hg1_blocked_reasons(feas_eval=feas['evaluation'], feas_report=feas['report'])
    ctx.emit(
        stage_action='Feasibility Study',
        outcome='INFEASIBLE',
        summary='Physical feasibility failed; halted before Walking Skeleton',
        skeleton_status='Fail',
        hg1_state='EXPLORATION_BLOCKED',
        blocked_reasons=reasons,
        pre_hg1_summary=ctx.summary(feas, 'INFEASIBLE', 'ESCALATED_INFEASIBLE', 'SKIPPED'),
    )
    return ctx.publish({
        **ctx.header(),
        'min_reserve_permille': feas['min_reserve_permille'],
        'reserve_policy': feas['reserve_policy'],
        'axis_reserves': feas['evaluation']['axis_reserves'],
        'status': 'ESCALATED_INFEASIBLE',
        'blocked_reasons': reasons,
        'feasibility_evidence': feas_ev,
        'walking_skeleton_evidence': ctx.unrun_skeleton(
            'skipped_due_to_physical_infeasibility',
            '物理成立性未達のため Walking Skeleton 実行前にエスカレーション停止',
        ),
        'waves': [],
        'counterexample': feas['report'].get('counterexample'),
    })


def _probe_real_works(
    ctx: _EvidencePass,
    plan: dict[str, Any],
    budget: dict[str, Any],
    compiled_graph: dict[str, Any],
    work_ids: list[str],
    controls: dict[str, Any],
    *,
    max_workers: int,
    timeout: int,
    cache_dir: Path | None,
    use_cache: bool,
) -> dict[str, str]:
    """Run every real Work whose controls pass. A failure means "not implemented yet", not a broken oracle."""
    inputs = _input_digest(ctx.files, timeout, ctx.commit)

    def probe(wid: str) -> tuple[bool, str]:
        with observe(ctx.meter.samples if ctx.meter else None, 'probes:' + wid):
            return run_probe(wid)

    def run_probe(wid: str) -> tuple[bool, str]:
        ck = (controls.get('cache_keys') or {}).get(wid)
        if use_cache and cache_dir is not None and ck and wid in controls['cache_hits']:
            cached = _cached_control(cache_dir, wid, ck, inputs)
            if cached and 'real_probe_passed' in cached and isinstance(cached.get('real_probe_detail'), str):
                return bool(cached['real_probe_passed']), str(cached['real_probe_detail'])
        if ctx.meter:
            ctx.meter.check_cpu()
        try:
            gate = _execute_work_in_isolated_scratch(
                work_id=wid,
                plan=plan,
                budget=budget,
                frozen_commit=ctx.commit,
                candidate_commit=ctx.commit,
                frozen_files=ctx.files,
                candidate_files=ctx.files,
                overlay_scopes=list(compiled_graph['works'][wid]['overlay_write_scope']),
                timeout=timeout,
            )['gate']
            passed = gate['result'] == 'Pass'
            detail = 'Pass' if passed else 'gate_fail: ' + ', '.join(gate['reasons'])
        except TimeoutExpired:
            if ctx.meter:
                ctx.meter.samples.pop('probes:' + wid, None)
            return False, f'oracle_timeout ({timeout}s)'
        except ValueError as exc:
            if ctx.meter:
                ctx.meter.samples.pop('probes:' + wid, None)
            return False, f'oracle_error: {" ".join(str(exc).split())[:512]}'
        if cache_dir is not None and ck and wid in (controls.get('results') or {}):
            _write_work_cache(cache_dir, wid, ck, {
                'input_digest': inputs, 'control_passed': wid not in (controls.get('failures') or []),
                'control_result': controls['results'][wid],
                'real_probe_passed': passed,
                'real_probe_detail': detail,
            })
        return passed, detail

    with ThreadPoolExecutor(max_workers=max(1, min(8, int(max_workers)))) as pool:
        return {wid: detail for wid, (passed, detail) in zip(work_ids, pool.map(probe, work_ids)) if not passed}


def _work_state(wid: str, controls: dict[str, Any], failed: list[str], executed: list[str], unimplemented: dict[str, str]) -> str:
    if wid in failed:
        return 'ControlsFail' if controls['present'] else 'Fail'
    if controls['present'] and controls['passed']:
        return 'Unimplemented' if wid in unimplemented else 'ControlsPass'
    return 'DryRunPass' if wid in executed else 'Unverified'


def _check_model_policy(ctx: _EvidencePass) -> dict[str, Any] | None:
    """K-58: Validate prism.json model assignments & cross-vendor independence BEFORE heavy oracles."""
    if 'prism.json' not in ctx.files:
        return None
    try:
        cfg = parse_json(ctx.files['prism.json'])
        if not isinstance(cfg, dict):
            raise ValueError('prism.json must be a JSON object')
        models = cfg.get('models')
        if not isinstance(models, dict):
            raise ValueError('prism.json models must be a JSON object')
        allowed = set(REQUIRED_MODEL_ROLES) | set(OPTIONAL_MODEL_ROLES)
        missing = sorted(set(REQUIRED_MODEL_ROLES) - set(models))
        extra = sorted(set(models) - allowed)
        if missing or extra:
            raise ValueError(f'model aliases mismatch: missing={missing}, extra={extra}')
        for role, alias in models.items():
            if not model_alias(alias):
                raise ValueError(f'invalid model alias for {role}: expected provider/model:thinking')
        check_model_policy({'mode': cfg.get('mode', 'chip'), 'models': models})
    except ValueError as exc:
        return ctx.halt(
            'Model Policy Pre-Check',
            f'Invalid model assignment in prism.json: {str(exc)[:140]}',
            [{
                'code': 'MODEL_POLICY_INVALID',
                'target': 'prism.json#models',
                'node': 'models',
                'actual': str(exc)[:180],
                'threshold': 'known pinned vendors with independent prism-reviewer',
                'next_action': 'prism.json の models（登録済みベンダー・固定モデル名・独立した prism-reviewer）を修正してコミットしてください',
                'owner': 'human',
            }],
            'model_policy_invalid',
            str(exc)[:180],
        )
    return None


def _cap_reason(usage: dict[str, Any]) -> dict[str, str]:
    return {
        'code': 'PRE_HG1_BUDGET_REACHED', 'target': 'compute_budget.pre_hg1_max_cpu_minutes',
        'node': 'budget', 'actual': f'{usage["spent_cpu_minutes"]} min',
        'threshold': f'< {usage["pre_hg1_max_cpu_minutes"]} min',
        'next_action': 'Pre-HG1 CPU 予算上限に到達しました。人間が計画と上限を確認してください', 'owner': 'human',
    }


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
    check_mode: str = 'full',
    intent_spec: dict[str, Any] | None = None,
    cache_dir: Path | None = None,
    use_cache: bool = False,
    pre_hg1_budget_ledger: Path | None = None,
) -> dict[str, Any]:
    """Count unsuccessful probes as well as successful evidence passes."""
    if intent_spec is not None:
        validate_intent_spec(intent_spec)
    if cache_dir is not None:
        require_external(Path(root), cache_dir)
    if pre_hg1_budget_ledger is not None:
        require_external(Path(root), pre_hg1_budget_ledger)
    with exclusive_cpu_ledger(pre_hg1_budget_ledger):
        meter = _PassMeter(pre_hg1_budget_ledger)
        try:
            with observe(meter.samples, None):
                return _run_evidence(
                    root, revision, feasibility_cmd=feasibility_cmd, l1_cmd=l1_cmd, min_reserve_permille=min_reserve_permille,
                    max_workers=max_workers, timeout=timeout, output_path=output_path, progress_out=progress_out,
                    intent_spec=intent_spec,
                    check_mode=check_mode, cache_dir=cache_dir, use_cache=use_cache, meter=meter,
                )
        finally:
            meter.charge()


def _halt_at_cap(ctx: _EvidencePass, meter: _PassMeter, work_ids: list[str]) -> dict[str, Any]:
    usage = evaluate_pre_hg1_budget(meter.policy, spent_pre_hg1_cpu_ms=meter.charge() if meter.active else meter.spent_ms())
    return ctx.halt(
        'Pre-HG1 CPU Budget Check', 'Pre-HG1 CPU cap reached during checks', [_cap_reason(usage)],
        'pre_hg1_budget_reached', 'Checks incomplete', pre_hg1_budget=usage, unverified_works=work_ids,
    )


def _start_meter(ctx: _EvidencePass, meter: _PassMeter, plan: dict[str, Any]) -> dict[str, Any] | None:
    meter.policy = plan.get('compute_budget') or {}
    if meter.ledger is not None:
        state = read_cpu_state(meter.ledger)
        meter.prior = state['spent_cpu_ms']
        meter.history = state.get('timings', {})
        if meter.policy:
            usage = evaluate_pre_hg1_budget(meter.policy, spent_pre_hg1_cpu_ms=meter.prior)
            if usage['budget_reached']:
                planned = (plan.get('dag') or {}).get('work_nodes', [])
                detail = f'Pre-HG1 CPU cap already reached; unverified works: {planned}'
                reason = _cap_reason(usage)
                reason['actual'] += f' (unverified: {", ".join(planned)})'[:150]
                return ctx.halt('Pre-HG1 CPU Budget Check', detail, [reason], 'pre_hg1_budget_reached',
                                detail, pre_hg1_budget=usage, unverified_works=planned)
        meter.active = True
    ctx.meter = meter
    return None


def _preflight(ctx: _EvidencePass, meter: _PassMeter, plan: dict[str, Any], check_mode: str,
               cache_dir: Path | None, use_cache: bool, timeout: int):
    if not meter.active or not meter.policy or not {BUDGET_PATH, 'governance/dag.yaml'} <= ctx.files.keys():
        return None, None
    schedule = _compile_schedule(ctx.files, plan)
    _, _, compiled_graph, work_ids = schedule
    usage = evaluate_pre_hg1_budget(meter.policy, spent_pre_hg1_cpu_ms=meter.prior)
    meter.mode, spot, costs = scheduled_costs(
        ctx.files, plan, compiled_graph, work_ids, check_mode=check_mode, cache_dir=cache_dir,
        use_cache=use_cache, timeout=timeout, commit=ctx.commit, history=meter.history,
    )
    return schedule, _forecast(ctx, meter, usage, work_ids, spot, costs)


def _compile_schedule(files: Files, plan: dict[str, Any]):
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files[BUDGET_PATH])
    prism_cfg = parse_json(files['prism.json']) if 'prism.json' in files else None
    models = prism_cfg.get('models') if isinstance(prism_cfg, dict) else None
    compiled_graph = compile_execution_graph(nodes, plan, budget, models=models if isinstance(models, dict) else None)
    work_ids = [n.id for n in nodes if n.kind == 'Work']
    return nodes, budget, compiled_graph, work_ids


def _run_evidence(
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
    check_mode: str = 'full',
    intent_spec: dict[str, Any] | None = None,
    cache_dir: Path | None = None,
    use_cache: bool = False,
    meter: _PassMeter,
) -> dict[str, Any]:
    """Run deterministic Feasibility Study + Walking Skeleton + Write-Scope Tamper Probe for one ralplan iteration."""
    if check_mode not in ('full', 'fast'):
        raise ValueError('check_mode must be full or fast')
    root_path = Path(root)
    commit = _resolve_commit(root_path, revision)
    files = Revision.at(root_path, commit).read_head()
    snap_sha, oracle_sha = compute_pre_hg1_snapshot_sha256(files), oracle_tree_digest(files)
    emitter = _start_progress(root_path, commit, files, progress_out, feasibility_cmd)
    ctx = _EvidencePass(root_path, commit, files, snap_sha, oracle_sha, emitter, output_path, min_reserve_permille)

    plan_for_cap = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else {}
    halted = _start_meter(ctx, meter, plan_for_cap)
    if halted is not None:
        return halted

    halted = _check_contract(ctx)
    if halted is not None:
        return halted
    halted = _check_model_policy(ctx)
    if halted is not None:
        return halted
    ws_count = sum(
        len(t.get('write_scope') or [])
        for t in (plan_for_cap.get('subagent_tasks') or {}).values()
        if isinstance(t, dict)
    )
    cap = check_snapshot_capacity(root_path, commit, planned_write_scope_count=ws_count)
    if not cap['ok']:
        return ctx.halt(
            'Snapshot Capacity Pre-Check',
            f'Repository snapshot capacity exceeded: {"; ".join(cap["blockers"])}',
            [{
                'code': 'SNAPSHOT_CAPACITY_EXCEEDED',
                'target': 'repository',
                'node': 'skeleton',
                'actual': f'{cap["projected_files"]} files / {cap["total_bytes"]} bytes',
                'threshold': 'snapshot limits',
                'next_action': '不要な大容量ファイルを .gitignore または外部成果物ディレクトリへ移し、コミット後に再実行してください',
                'owner': 'human',
            }],
            'snapshot_capacity_exceeded',
            '; '.join(cap['blockers']),
            snapshot_capacity=cap,
        )
    plan = plan_for_cap
    eff_timeout = _resolve_oracle_timeout(files, timeout)
    schedule, halted = _preflight(ctx, meter, plan, check_mode, cache_dir, use_cache, eff_timeout)
    if halted is not None:
        return halted
    samples = meter.samples
    try:
        meter.check_cpu()
        toolchain_provenance, halted = _check_toolchain(ctx)
        if halted is not None:
            return halted
        meter.check_cpu()
        feas = _run_feasibility(ctx, feasibility_cmd, timeout)
        if feas['report']['recipe'] == 'chip-template-feasibility/v1':
            return ctx.halt('Feasibility Study', 'Template only. No circuit measurement.',
                            [dict(code='FEASIBILITY_TEMPLATE', node='feasibility', target=feasibility_cmd,
                                  actual='未測定 / unmeasured', threshold='chip-specific evidence',
                                  owner='ai', next_action='Replace the scaffold with the chip feasibility study.')],
                            'feasibility_template', 'No measured feasibility evidence',
                            contract_preparation=_preparation(plan, intent_spec))
    except _CapReached:
        return _halt_at_cap(ctx, meter, (plan_for_cap.get('dag') or {}).get('work_nodes', []))
    ctx.interview = emitter.interview_context() if emitter is not None else {}
    feas_ev = {'snapshot_sha256': snap_sha, 'report_sha256': feas['report_sha256'], 'report': feas['report']}
    if not feas['evaluation']['feasible']:
        return _escalate_infeasible(ctx, feas, feas_ev)

    nodes, budget, compiled_graph, work_ids = schedule or _compile_schedule(files, plan)
    assumptions_summary: dict[str, Any] | None = None
    if ASSUMPTIONS_PATH in files:
        try:
            raw_assump = yaml.safe_load(files[ASSUMPTIONS_PATH].decode('utf-8'))
            assumptions_summary = validate_assumptions(
                raw_assump,
                valid_works={n.id for n in nodes if n.kind == 'Work'},
                valid_nodes={n.id for n in nodes},
                epoch=plan.get('epoch'),
            )
        except (ValueError, UnicodeDecodeError, yaml.YAMLError) as exc:
            return ctx.halt(
                'Assumptions Validation',
                f'{ASSUMPTIONS_PATH} validation failed: {str(exc)[:120]}',
                [{
                    'code': 'ASSUMPTIONS_INVALID',
                    'target': ASSUMPTIONS_PATH,
                    'node': 'skeleton',
                    'actual': str(exc)[:160],
                    'threshold': '正規 prism.assumptions/v1 仮置き台帳',
                    'next_action': f'{ASSUMPTIONS_PATH} の構文・整数値・参照ノードを修正してください',
                    'owner': 'human',
                }],
                'assumptions_invalid',
                str(exc)[:180],
            )
    from prism_core.design_contract import confirm_assumptions, control_run_gap, validate_contract
    validate_contract(plan, intent_spec)
    confirm_assumptions(plan, raw_assump if ASSUMPTIONS_PATH in files else None)
    connectivity_report: dict[str, Any] | None = None
    if CONNECTIVITY_PATH in files:
        try:
            raw_conn = yaml.safe_load(files[CONNECTIVITY_PATH].decode('utf-8'))
            valid_nodes = {n.id for n in nodes}
            connectivity_report = validate_connectivity(raw_conn, valid_nodes=valid_nodes, epoch=plan.get('epoch'))
        except (ValueError, UnicodeDecodeError, yaml.YAMLError) as exc:
            return ctx.halt(
                'Connectivity Validation',
                f'{CONNECTIVITY_PATH} validation failed: {str(exc)[:120]}',
                [{
                    'code': 'CONNECTIVITY_INVALID',
                    'target': CONNECTIVITY_PATH,
                    'node': 'skeleton',
                    'actual': str(exc)[:160],
                    'threshold': '正規 prism.connectivity/v1 結線表',
                    'next_action': f'{CONNECTIVITY_PATH} の構文とネット定義を修正してコミットしてください',
                    'owner': 'human',
                }],
                'connectivity_invalid',
                str(exc)[:180],
            )
        if not connectivity_report['ok']:
            first_blk = connectivity_report['blockers'][0]
            return ctx.halt(
                'Connectivity Validation',
                f'Connectivity check failed ({connectivity_report["blocker_count"]} blocker(s)): {first_blk["code"]} on {first_blk["net"]}',
                [{
                    'code': f'CONNECTIVITY_{blk["code"]}',
                    'target': blk['net'][:64],
                    'node': 'skeleton',
                    'actual': blk['detail'][:160],
                    'threshold': '全ネットの駆動元・受信先・バス幅整合',
                    'next_action': f'{CONNECTIVITY_PATH} と各ブロックのインターフェース結線を修正してください',
                    'owner': 'ai',
                } for blk in connectivity_report['blockers'][:8]],
                'connectivity_mismatch',
                first_blk['detail'][:180],
                connectivity_report=connectivity_report,
            )
    ctx.emit(
        stage_action='L1 Walking Skeleton',
        outcome='RUNNING',
        summary=f'Feasibility PASS; running {l1_cmd}',
        skeleton_status='Running',
    )

    try:
        meter.check_cpu()
        l1_res = run_l1_oracle(root_path, commit, oracle_cmd=l1_cmd, timeout=eff_timeout)
        l1_blockers = list(l1_res['measurement']['blockers'])
        l1_ctrl = probe_l1_oracle_controls(files, l1_cmd, commit, timeout=eff_timeout, check_cpu=meter.check_cpu)
        if l1_ctrl['present'] and not l1_ctrl['passed']:
            l1_blockers.append(f'l1_controls_failed:{l1_ctrl["detail"]}')
        l1_ok = len(l1_blockers) == 0

        if l1_ok:
            samples['other'] = [meter.elapsed_ms()]
        controls = probe_work_oracle_controls(
            files, plan, budget, compiled_graph, commit, work_ids,
            max_workers=max_workers, timeout=eff_timeout, check_mode=check_mode, cache_dir=cache_dir, use_cache=use_cache,
            progress_emitter=emitter, check_cpu=meter.check_cpu, cpu_samples=samples,
        )
        iid = resolve_top_integration_node(plan, require_unambiguous=True) if plan.get('integration_gate') else None
        with observe(samples if iid else None, 'integration:' + (iid or '')):
            integ_ctrl = probe_integration_oracle_controls(
                files, plan, commit, timeout=eff_timeout, check_mode=check_mode, check_cpu=meter.check_cpu,
            )
        ig_ok = (not integ_ctrl['present']) or bool(integ_ctrl['passed'])
        if not ig_ok:
            samples.pop('integration:' + (iid or ''), None)
        # With controls, only the A_budget_check conservation is evaluated: unimplemented real Works must not crash the pass.
        dag_options: dict[str, Any] = (
            {'status_only': True} if controls['present'] else {'max_workers': max_workers, 'progress_emitter': emitter}
        )
        dag_res = run_chip_dag(root_path, commit, commit, allow_unfrozen_dry_run=True, timeout=eff_timeout, pre_hg1_cpu_ms=meter.spent_ms, cpu_samples=samples, **dag_options)
        b_node = dag_res['dag_status']['nodes'].get('A_budget_check') or {}
        b_verdict = str(b_node.get('verdict') or 'Unverified')
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]
        unimplemented: dict[str, str] = {}
        if controls['present']:
            executed, failed = list(work_ids), list(controls['failures'])
            dag_ok = bool(controls['passed']) and b_verdict != 'Fail'
            if controls['passed']:
                unimplemented = _probe_real_works(
                    ctx, plan, budget, compiled_graph, work_ids, controls,
                    max_workers=max_workers, timeout=eff_timeout, cache_dir=cache_dir, use_cache=use_cache,
                )
        else:
            executed, failed = list(dag_res['executed_works']), sorted(dag_res['failed_works'].keys())
            # Only configured integration oracles produce a receipt; structural joins have none.
            completion = evaluate_pre_hg1_dag(dag_res, nodes, integration_id=iid)
            compute = completion['compute_budget_status']
            stopped = completion['compute_budget_stopped']
            dag_ok = completion['passed']
            if completion['budget_ok'] and not b_node:
                b_verdict = 'Pass'
    except _CapReached:
        return _halt_at_cap(ctx, meter, work_ids)

    union_scope = sorted({p for wid in work_ids for p in plan['subagent_tasks'][wid]['write_scope']})
    tamper_ok, tamper_detail = probe_write_scope_tamper_lock(files, union_scope)
    skel_ev: dict[str, Any] = {
        'snapshot_sha256': snap_sha,
        'l1_passed': l1_ok,
        # Explicit False means a failed control and is always a hard blocker.
        # An absent optional fixture has no measurement to report.
        **({'l1_controls_passed': bool(l1_ctrl['passed'])} if l1_ctrl['present'] else {}),
        'l1_measurement_sha256': l1_res['measurement_sha256'],
        **({'g1_measurement': l1_res['measurement']} if 'design_contract' in plan else {}),
        'l1_blockers': l1_blockers,
        'dag_dry_run_passed': dag_ok,
        'executed_works': executed,
        'failed_works': failed,
        'budget_check_verdict': b_verdict,
        'budget_check_reasons': b_reasons,
        'write_scope_tamper_rejected': tamper_ok,
        'tamper_probe_detail': tamper_detail,
        'oracle_tree_sha256': oracle_sha,
        'plan_sha256': compiled_graph['plan_sha256'],
    }
    if controls['present']:
        skel_ev['oracle_controls_passed'] = bool(controls['passed'])
        skel_ev['unimplemented_works'] = sorted(unimplemented)
        if unimplemented:
            skel_ev['unimplemented_work_details'] = unimplemented
        if controls.get('negative_only_works'):
            skel_ev['negative_only_works'] = dict(controls['negative_only_works'])
            skel_ev['layout_unverified_notices'] = {
                wid: '実レイアウトでこのチェックを通した実績はまだありません（negative_only）'
                for wid in sorted(controls['negative_only_works'])
            }
    if check_mode != 'full':
        skel_ev['check_mode'] = check_mode
        skel_ev['consensus_eligible'] = False
    if controls.get('cache_hits'):
        skel_ev['cache_hits'] = list(controls['cache_hits'])
    if integ_ctrl['configured']:
        skel_ev['integration_controls_present'] = bool(integ_ctrl['present'])
        skel_ev['integration_controls_passed'] = bool(integ_ctrl['passed'])
        if not integ_ctrl['present']:
            skel_ev['integration_controls_notice'] = 'トップ統合の対照試験は未実施（verify/fixtures/<TopIntegrationID>/{good,bad} 未配置）'
        elif integ_ctrl.get('negative_only'):
            skel_ev['integration_controls_notice'] = str(integ_ctrl.get('positive_unverified_notice') or '')

    gap = control_run_gap(plan, skel_ev)
    skeleton_ok = l1_ok and dag_ok and tamper_ok and ig_ok and gap is None
    # RC1-04 (F-1): Non-blocking numeric prose lint for governance/plan.json, contract.json, budget.yaml
    contract_doc = parse_json(files[CONTRACT_PATH]) if CONTRACT_PATH in files else None
    budget_text = files[BUDGET_PATH].decode('utf-8', errors='replace') if BUDGET_PATH in files else ''
    plan_lint = lint_unreferenced_numeric_prose(plan=plan, budget_text=budget_text, contract=contract_doc)
    pre_hg1_budget = meter.finish_usage()
    budget_ok = not bool(pre_hg1_budget and pre_hg1_budget.get('budget_reached'))

    status = 'EVIDENCE_READY' if feas['evaluation']['reserve_ok'] and skeleton_ok and budget_ok else 'MECHANICAL_BLOCKED'
    blocked_reasons = build_pre_hg1_blocked_reasons(
        feas_eval=feas['evaluation'],
        feas_report=feas['report'],
        l1_blockers=l1_blockers,
        controls=controls,
        integration_controls=integ_ctrl, control_gap=gap,
        failed_works=failed,
        budget_verdict=b_verdict, budget_reasons=b_reasons,
        budget_node=b_node, budget_doc=budget,
        tamper_ok=tamper_ok,
    )
    if not budget_ok and pre_hg1_budget is not None:
        blocked_reasons.append(_cap_reason(pre_hg1_budget))
        skeleton_ok = skel_ev['dag_dry_run_passed'] = False
    missing = sorted(set(work_ids) - set(executed))
    if not controls['present']:
        missing = sorted(set(missing).union(completion['unverified_works']))
    if not controls['present'] and not dag_ok and budget_ok and (stopped or not failed):
        blocked_reasons.append({
            'code': 'BLK-SKEL-DAG', 'node': 'skeleton', 'target': 'work_nodes',
            'actual': str(compute.get('violations') or missing or completion['unverified_integrations'] or b_verdict)[:180],
            'threshold': 'all required Works and budget checks passed',
            'next_action': 'Check DAG dependencies, usage and budget limits.', 'owner': 'human',
        })
    payload = {
        **ctx.header(),
        **({'unverified_works': missing} if missing else {}),
        'min_reserve_permille': feas['min_reserve_permille'],
        'reserve_policy': feas['reserve_policy'],
        'axis_reserves': feas['evaluation']['axis_reserves'],
        'budget_check_verdict': b_verdict,
        'budget_check_reasons': b_reasons,
        'status': status,
        'blocked_reasons': blocked_reasons,
        'feasibility_evidence': feas_ev,
        'walking_skeleton_evidence': skel_ev,
        'waves': compiled_graph['parallel_waves'],
        'compiled_graph_sha256': compiled_graph['compiled_graph_sha256'],
        'critical_path_works': compiled_graph['critical_path_works'],
        'max_parallelism': compiled_graph['max_parallelism'],
        'snapshot_capacity': cap,
        'plan_lint': plan_lint,
        **({'pre_hg1_budget': pre_hg1_budget} if pre_hg1_budget is not None else {}),
        'kickoff_comparison': kickoff_comparison(plan, compiled_graph, contract_doc, intent_spec),
        'negative_coverage': negative_coverage(plan, controls),
        **({'oracle_controls': controls} if controls['present'] else {}),
        **({'integration_controls': integ_ctrl} if integ_ctrl['configured'] else {}),
        **({'connectivity_report': connectivity_report} if connectivity_report is not None else {}),
        **({'assumptions_summary': assumptions_summary} if assumptions_summary is not None else {}),
        **({'l1_controls': l1_ctrl} if l1_ctrl['present'] else {}),
        **({'toolchain_provenance': toolchain_provenance} if toolchain_provenance is not None else {}),
    }
    if intent_spec is not None:
        # Preview only. Formal HG1 still evaluates coverage against the final iteration.
        coverage = evaluate_spec_coverage(
            intent_spec, contract=contract_doc, plan=plan, feasibility_report=feas['report'],
        )
        payload['contract_preparation'] = _preparation(plan, intent_spec)
        payload['spec_coverage'] = {key: coverage[key] for key in (
            'intent_sha256', 'hard_specs', 'bound_hard_specs', 'unbound_hard_spec_ids', 'target_specs', 'bound_target_specs',
        )}
    canonical(payload)
    ctx.emit(
        stage_action='Ralplan Evidence Complete',
        outcome='PASS' if status == 'EVIDENCE_READY' else 'BLOCKED',
        summary=f'status={status}, l1_ok={l1_ok}, dag_ok={dag_ok}, budget={b_verdict}, tamper_rejected={tamper_ok}',
        skeleton_status='DryRunPass' if skeleton_ok else 'Fail',
        hg1_state='pre_hg1',
        budget_status=b_verdict,
        budget_node=b_node,
        work_states={wid: _work_state(wid, controls, failed, executed, unimplemented) for wid in work_ids},
        blocked_reasons=blocked_reasons,
        pre_hg1_summary=ctx.summary(
            feas, str(feas['report'].get('verdict') or 'FEASIBLE'), status, 'PASS' if skeleton_ok else 'FAIL',
        ),
    )
    return ctx.publish(payload)


__all__ = [
    'HG1_MANIFEST_SCHEMA',
    'RALPLAN_EVIDENCE_SCHEMA',
    'build_pre_hg1_blocked_reasons',
    'build_starter_intent_spec',
    'compile_hg1_pdr_bundle',
    'compute_pre_hg1_snapshot_sha256',
    'format_interview_report_text',
    'probe_integration_oracle_controls',
    'probe_l1_oracle_controls',
    'probe_work_oracle_controls',
    'probe_write_scope_tamper_lock',
    'resolve_default_interview_log_path',
    'run_feasibility_oracle',
    'run_interview_turn',
    'run_ralplan_evidence_pass',
]
