"""Feasibility and mechanical evidence rules of the Pre-HG1 Ralplan.

Resolves the physical reserve policy, validates the feasibility study and the walking-skeleton evidence of one
Ralplan iteration, and classifies the risks that follow from them. Pure: no I/O, no floats, chip/PDK-agnostic.
"""
from typing import Any

from .canonical import canonical, digest, fields, hex_digest
from .pre_hg1_interview import _clean_line, _fmt_permille_pct, _opt_line, _safe_int, _string_list

FEASIBILITY_SCHEMA = 'prism.feasibility-study/v1'
FEASIBILITY_VERDICTS = ('FEASIBLE', 'FEASIBLE_WITH_CONSTRAINTS', 'INFEASIBLE')
DEFAULT_MIN_RESERVE_PERMILLE = 150

# Findings by tier: hard_blockers, pending_checks, waivable_risks, advisories.
RiskTiers = dict[str, list[dict[str, str]]]


def resolve_reserve_policy(
    budget: dict[str, Any] | None = None,
    cli_min_reserve_permille: int | None = None,
) -> dict[str, Any]:
    """Resolve effective physical reserve thresholds.

    Invocation arguments (`cli_min_reserve_permille`) may only tighten (>= 150 permille);
    any relaxation below 15% or fixed-tile committed-area accounting MUST be declared and
    frozen inside `governance/budget.yaml` (`reserve_policy`) with a human-reviewable rationale.
    """
    if cli_min_reserve_permille is not None:
        if type(cli_min_reserve_permille) is not int or not (0 <= cli_min_reserve_permille <= 500):
            raise ValueError('min_reserve_permille must be an integer in [150, 500]')
        if cli_min_reserve_permille < DEFAULT_MIN_RESERVE_PERMILLE:
            raise ValueError(
                'min_reserve_permille cannot be lowered below 150 via CLI/workflow arguments; '
                'declare a frozen reserve_policy with rationale in governance/budget.yaml'
            )

    base_min = DEFAULT_MIN_RESERVE_PERMILLE
    per_axis: dict[str, int] = {}
    fixed_committed: dict[str, dict[str, Any]] = {}
    rationale = ''

    raw_rp = budget.get('reserve_policy') if isinstance(budget, dict) else None
    if raw_rp is not None:
        if not isinstance(raw_rp, dict):
            raise ValueError('budget.reserve_policy must be a mapping')
        allowed_rp = {'min_reserve_permille', 'per_axis_min_reserve_permille', 'fixed_committed', 'rationale'}
        unknown_rp = sorted(set(raw_rp) - allowed_rp)
        if unknown_rp:
            raise ValueError('unexpected keys in budget.reserve_policy: ' + ', '.join(unknown_rp))
        if 'min_reserve_permille' in raw_rp:
            base_min = _safe_int(
                raw_rp['min_reserve_permille'],
                'budget.reserve_policy.min_reserve_permille',
                0,
                500,
            )
        if 'per_axis_min_reserve_permille' in raw_rp:
            raw_pa = raw_rp['per_axis_min_reserve_permille']
            if not isinstance(raw_pa, dict):
                raise ValueError('budget.reserve_policy.per_axis_min_reserve_permille must be a mapping')
            for ax, val in sorted(raw_pa.items()):
                ax_key = _clean_line(ax, 'budget.reserve_policy.per_axis_min_reserve_permille.axis', 64)
                per_axis[ax_key] = _safe_int(
                    val,
                    f'budget.reserve_policy.per_axis_min_reserve_permille.{ax_key}',
                    0,
                    500,
                )
        if 'fixed_committed' in raw_rp:
            raw_fc = raw_rp['fixed_committed']
            if not isinstance(raw_fc, dict):
                raise ValueError('budget.reserve_policy.fixed_committed must be a mapping')
            for ax, entry in sorted(raw_fc.items()):
                ax_key = _clean_line(ax, 'budget.reserve_policy.fixed_committed.axis', 64)
                if not isinstance(entry, dict):
                    raise ValueError(
                        f'budget.reserve_policy.fixed_committed.{ax_key} must be a mapping '
                        'with {amount, target} naming the fixed Work or physical structure'
                    )
                fields(entry, {'amount', 'target'}, f'budget.reserve_policy.fixed_committed.{ax_key}')
                amt = _safe_int(
                    entry['amount'],
                    f'budget.reserve_policy.fixed_committed.{ax_key}.amount',
                    1,
                    2**52,
                )
                tgt = _clean_line(
                    entry['target'],
                    f'budget.reserve_policy.fixed_committed.{ax_key}.target',
                    120,
                )
                fixed_committed[ax_key] = {'amount': amt, 'target': tgt}
        if 'rationale' in raw_rp and raw_rp['rationale'] is not None:
            rationale = _clean_line(raw_rp['rationale'], 'budget.reserve_policy.rationale', 300)

    customized = (
        base_min < DEFAULT_MIN_RESERVE_PERMILLE
        or any(v < DEFAULT_MIN_RESERVE_PERMILLE for v in per_axis.values())
        or bool(fixed_committed)
    )
    if customized and not rationale:
        raise ValueError(
            'budget.reserve_policy requires a non-empty rationale whenever lowering reserve below 150 '
            'or declaring fixed_committed capacity'
        )

    eff_global = max(base_min, cli_min_reserve_permille) if cli_min_reserve_permille is not None else base_min
    eff_per_axis = {
        ax: (max(v, cli_min_reserve_permille) if cli_min_reserve_permille is not None else v)
        for ax, v in per_axis.items()
    }
    policy = {
        'min_reserve_permille': eff_global,
        'per_axis_min_reserve_permille': eff_per_axis,
        'fixed_committed': fixed_committed,
        'customized': customized,
        'rationale': rationale,
    }
    canonical(policy)
    return policy


def validate_feasibility_study(
    report: dict[str, Any],
    *,
    min_reserve_permille: int = DEFAULT_MIN_RESERVE_PERMILLE,
    reserve_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate deterministic Feasibility Study output (`prism.feasibility-study/v1`)."""
    if not isinstance(report, dict) or report.get('schema') != FEASIBILITY_SCHEMA:
        raise ValueError('unsupported feasibility study schema')
    allowed = {
        'schema',
        'recipe',
        'verdict',
        'selected_option_id',
        'options_evaluated',
        'analytical_bounds',
        'pdk_probes',
        'budget_envelope',
        'bottlenecks',
        'raw_sha256',
    }
    for opt in ('counterexample', 'single_option_justification'):
        if opt in report:
            allowed.add(opt)
    fields(report, allowed, 'feasibility_study')
    canonical(report)

    eff_global = (
        _safe_int(reserve_policy['min_reserve_permille'], 'reserve_policy.min_reserve_permille', 0, 500)
        if isinstance(reserve_policy, dict)
        else _safe_int(min_reserve_permille, 'min_reserve_permille', 0, 900)
    )
    per_axis_req = (
        dict(reserve_policy.get('per_axis_min_reserve_permille') or {})
        if isinstance(reserve_policy, dict)
        else {}
    )
    fixed_map = (
        dict(reserve_policy.get('fixed_committed') or {})
        if isinstance(reserve_policy, dict)
        else {}
    )
    _clean_line(report['recipe'], 'feasibility.recipe', 120)
    verdict = report['verdict']
    if verdict not in FEASIBILITY_VERDICTS:
        raise ValueError(f'invalid feasibility verdict: {verdict!r}')
    hex_digest(report['raw_sha256'], 'feasibility.raw_sha256')
    _string_list(report['bottlenecks'], 'feasibility.bottlenecks', allow_empty=False, max_items=24)

    opts = report['options_evaluated']
    if not isinstance(opts, list) or not opts:
        raise ValueError('feasibility.options_evaluated must be a non-empty list')
    single_just = _opt_line(report.get('single_option_justification'), 240)
    if verdict != 'INFEASIBLE' and len(opts) < 2 and not single_just:
        raise ValueError('feasibility study requires >= 2 options_evaluated (or single_option_justification)')

    opt_ids: set[str] = set()
    selected_count = 0
    for idx, op in enumerate(opts, 1):
        fields(
            op,
            {'option_id', 'title', 'status', 'dag_wave_summary', 'key_metrics', 'verdict_reason'},
            f'options_evaluated[{idx}]',
        )
        oid = _clean_line(op['option_id'], f'options_evaluated[{idx}].option_id', 64)
        if oid in opt_ids:
            raise ValueError(f'duplicate option_id in feasibility study: {oid}')
        opt_ids.add(oid)
        _clean_line(op['title'], f'options_evaluated[{idx}].title', 140)
        if op['status'] not in ('SELECTED', 'RULED_OUT'):
            raise ValueError(f'invalid option status for {oid}: {op["status"]!r}')
        if op['status'] == 'SELECTED':
            selected_count += 1
        _clean_line(op['dag_wave_summary'], f'options_evaluated[{idx}].dag_wave_summary', 160)
        _clean_line(op['key_metrics'], f'options_evaluated[{idx}].key_metrics', 200)
        _clean_line(op['verdict_reason'], f'options_evaluated[{idx}].verdict_reason', 240)

    sel_id = _opt_line(report['selected_option_id'], 64)
    if verdict == 'INFEASIBLE':
        if 'counterexample' not in report or not isinstance(report['counterexample'], dict):
            raise ValueError('INFEASIBLE feasibility verdict requires a counterexample dict')
        cx = report['counterexample']
        fields(
            cx,
            {'violated_spec_id', 'summary', 'measured_vs_limit', 'recommended_relaxations'},
            'feasibility.counterexample',
        )
        _clean_line(cx['violated_spec_id'], 'counterexample.violated_spec_id', 64)
        _clean_line(cx['summary'], 'counterexample.summary', 240)
        _clean_line(cx['measured_vs_limit'], 'counterexample.measured_vs_limit', 180)
        _string_list(cx['recommended_relaxations'], 'counterexample.recommended_relaxations', max_items=12)
    else:
        if selected_count != 1 or sel_id not in opt_ids:
            raise ValueError('feasible study must select exactly one evaluated option_id')

    bounds = report['analytical_bounds']
    if not isinstance(bounds, list) or not bounds:
        raise ValueError('feasibility.analytical_bounds must be a non-empty list')
    failed_bounds: list[str] = []
    for idx, b in enumerate(bounds, 1):
        fields(
            b,
            {
                'id',
                'block',
                'parameter',
                'direction',
                'hard_limit_scaled',
                'predicted_worst_scaled',
                'scale',
                'hard_limit_text',
                'predicted_worst_text',
                'unit',
                'worst_condition',
                'margin_ppm',
                'margin_text',
                'passed',
            },
            f'analytical_bounds[{idx}]',
        )
        bid = _clean_line(b['id'], f'analytical_bounds[{idx}].id', 48)
        _clean_line(b['block'], f'analytical_bounds[{idx}].block', 64)
        _clean_line(b['parameter'], f'analytical_bounds[{idx}].parameter', 96)
        if b['direction'] not in ('min', 'max'):
            raise ValueError(f'invalid direction in analytical_bounds[{bid}]')
        lim_s = _safe_int(b['hard_limit_scaled'], f'analytical_bounds[{bid}].hard_limit_scaled')
        pred_s = _safe_int(b['predicted_worst_scaled'], f'analytical_bounds[{bid}].predicted_worst_scaled')
        _safe_int(b['scale'], f'analytical_bounds[{bid}].scale', 1, 10**12)
        _clean_line(b['hard_limit_text'], f'analytical_bounds[{bid}].hard_limit_text', 48)
        _clean_line(b['predicted_worst_text'], f'analytical_bounds[{bid}].predicted_worst_text', 48)
        if not isinstance(b['unit'], str):
            raise ValueError(f'analytical_bounds[{bid}].unit must be str')
        _clean_line(b['worst_condition'], f'analytical_bounds[{bid}].worst_condition', 120)
        _safe_int(b['margin_ppm'], f'analytical_bounds[{bid}].margin_ppm')
        _clean_line(b['margin_text'], f'analytical_bounds[{bid}].margin_text', 64)
        if type(b['passed']) is not bool:
            raise ValueError(f'analytical_bounds[{bid}].passed must be bool')
        expected_pass = (pred_s >= lim_s) if b['direction'] == 'min' else (pred_s <= lim_s)
        if b['passed'] != expected_pass:
            raise ValueError(f'analytical_bounds[{bid}].passed contradicts scaled limit comparison')
        if not expected_pass:
            failed_bounds.append(bid)

    probes = report['pdk_probes']
    if not isinstance(probes, list) or not probes:
        raise ValueError('feasibility.pdk_probes must be a non-empty list')
    failed_probes: list[str] = []
    for idx, pr in enumerate(probes, 1):
        fields(pr, {'probe_id', 'tool', 'corners', 'passed', 'summary', 'raw_sha256'}, f'pdk_probes[{idx}]')
        pid = _clean_line(pr['probe_id'], f'pdk_probes[{idx}].probe_id', 64)
        _clean_line(pr['tool'], f'pdk_probes[{idx}].tool', 96)
        _string_list(pr['corners'], f'pdk_probes[{idx}].corners', max_items=64)
        if type(pr['passed']) is not bool:
            raise ValueError(f'pdk_probes[{pid}].passed must be bool')
        _clean_line(pr['summary'], f'pdk_probes[{idx}].summary', 240)
        hex_digest(pr['raw_sha256'], f'pdk_probes[{pid}].raw_sha256')
        if not pr['passed']:
            failed_probes.append(pid)

    env = report['budget_envelope']
    if not isinstance(env, dict) or not env:
        raise ValueError('feasibility.budget_envelope must be a non-empty map')
    reserve_violations: list[dict[str, Any]] = []
    axis_reserves: list[dict[str, Any]] = []
    min_axis_permille = 1000
    min_raw_permille = 1000
    over_cap = False
    for axis, ax_row in sorted(env.items()):
        _clean_line(axis, 'budget_envelope.axis', 64)
        fields(
            ax_row,
            {'total_cap', 'estimated_used', 'reserve_amount', 'reserve_permille', 'unit'},
            f'budget_envelope.{axis}',
        )
        cap = _safe_int(ax_row['total_cap'], f'budget_envelope.{axis}.total_cap', 1, 2**52)
        used = _safe_int(ax_row['estimated_used'], f'budget_envelope.{axis}.estimated_used', 0, 2**52)
        res_amt = _safe_int(ax_row['reserve_amount'], f'budget_envelope.{axis}.reserve_amount', -(2**52), 2**52)
        _safe_int(ax_row['reserve_permille'], f'budget_envelope.{axis}.reserve_permille', -10_000, 1000)
        if not isinstance(ax_row['unit'], str):
            raise ValueError(f'budget_envelope.{axis}.unit must be str')
        if used > cap:
            over_cap = True
        actual_rem = cap - used
        if res_amt > actual_rem:
            raise ValueError(f'budget_envelope.{axis}.reserve_amount exceeds unallocated headroom')
        raw_permille = (actual_rem * 1000) // cap
        fc_entry = fixed_map.get(axis)
        fixed_amt = int(fc_entry['amount']) if isinstance(fc_entry, dict) else 0
        fixed_target = str(fc_entry['target']) if isinstance(fc_entry, dict) else ''
        if fixed_amt > 0:
            if fixed_amt >= cap:
                raise ValueError(f'budget.reserve_policy.fixed_committed.{axis} must be less than total_cap')
            if used < fixed_amt:
                raise ValueError(f'budget_envelope.{axis}.estimated_used cannot be less than fixed_committed')
            eff_permille = (actual_rem * 1000) // (cap - fixed_amt)
        else:
            eff_permille = raw_permille
        axis_req = int(per_axis_req.get(axis, eff_global))
        min_raw_permille = min(min_raw_permille, raw_permille)
        min_axis_permille = min(min_axis_permille, eff_permille)
        axis_ok = (eff_permille >= axis_req) and (used <= cap)
        axis_reserves.append({
            'axis': axis,
            'unit': ax_row['unit'],
            'total_cap': cap,
            'estimated_used': used,
            'reserve_amount': actual_rem,
            'raw_reserve_permille': raw_permille,
            'fixed_committed_amount': fixed_amt,
            'fixed_committed_target': fixed_target,
            'effective_reserve_permille': eff_permille,
            'required_permille': axis_req,
            'passed': axis_ok,
        })
        if eff_permille < axis_req:
            reserve_violations.append({
                'axis': axis,
                'total_cap': cap,
                'estimated_used': used,
                'raw_reserve_permille': raw_permille,
                'reserve_permille': eff_permille,
                'required_permille': axis_req,
            })

    if verdict != 'INFEASIBLE' and (failed_bounds or failed_probes or over_cap):
        raise ValueError(
            'feasibility verdict cannot claim FEASIBLE when analytical bounds, PDK probes, or budget caps fail'
        )

    out = {
        'report_sha256': digest(report),
        'verdict': verdict,
        'feasible': verdict != 'INFEASIBLE',
        'reserve_ok': len(reserve_violations) == 0,
        'min_raw_reserve_permille': min_raw_permille,
        'min_axis_reserve_permille': min_axis_permille,
        'required_min_reserve_permille': eff_global,
        'axis_reserves': axis_reserves,
        'reserve_violations': reserve_violations,
        'failed_bounds': failed_bounds,
        'failed_probes': failed_probes,
    }
    canonical(out)
    return out


def validate_iteration_evidence(it: dict[str, Any], idx: int, snap: str, policy: dict[str, Any]) -> dict[str, Any]:
    """Validate the feasibility and walking-skeleton evidence of one iteration; return the feasibility evaluation."""
    fe = it['feasibility_evidence']
    fields(fe, {'snapshot_sha256', 'report_sha256', 'report'}, f'iterations[{idx}].feasibility_evidence')
    if hex_digest(fe['snapshot_sha256'], 'feasibility.snapshot_sha256') != snap:
        raise ValueError(f'iterations[{idx}].feasibility_evidence snapshot_sha256 mismatch')
    fe_eval = validate_feasibility_study(
        fe['report'],
        min_reserve_permille=policy['min_reserve_permille'],
        reserve_policy=policy,
    )
    if hex_digest(fe['report_sha256'], 'feasibility.report_sha256') != fe_eval['report_sha256']:
        raise ValueError(f'iterations[{idx}].feasibility_evidence report_sha256 mismatch')

    ws = it['walking_skeleton_evidence']
    ws_allowed = {
        'snapshot_sha256',
        'l1_passed',
        'l1_measurement_sha256',
        'l1_blockers',
        'dag_dry_run_passed',
        'executed_works',
        'failed_works',
        'write_scope_tamper_rejected',
        'tamper_probe_detail',
        'oracle_tree_sha256',
        'plan_sha256',
    }
    for opt_ws in (
        'g1_measurement',
        'oracle_controls_passed',
        'l1_controls_passed',
        'unimplemented_works',
        'unimplemented_work_details',
        'negative_only_works',
        'budget_check_verdict',
        'budget_check_reasons',
        'check_mode',
        'consensus_eligible',
        'cache_hits',
        'layout_unverified_notices',
        'integration_controls_present',
        'integration_controls_passed',
        'integration_controls_notice',
    ):
        if isinstance(ws, dict) and opt_ws in ws:
            ws_allowed.add(opt_ws)
    fields(ws, ws_allowed, f'iterations[{idx}].walking_skeleton_evidence')
    if hex_digest(ws['snapshot_sha256'], 'skeleton.snapshot_sha256') != snap:
        raise ValueError(f'iterations[{idx}].walking_skeleton_evidence snapshot_sha256 mismatch')
    for bkey in ('l1_passed', 'dag_dry_run_passed', 'write_scope_tamper_rejected'):
        if type(ws[bkey]) is not bool:
            raise ValueError(f'walking_skeleton_evidence.{bkey} must be bool')
    for opt_bkey in ('oracle_controls_passed', 'l1_controls_passed', 'integration_controls_present', 'integration_controls_passed'):
        if opt_bkey in ws and type(ws[opt_bkey]) is not bool:
            raise ValueError(f'walking_skeleton_evidence.{opt_bkey} must be bool')
    if 'unimplemented_works' in ws:
        _string_list(ws['unimplemented_works'], 'skeleton.unimplemented_works', allow_empty=True)
    if 'unimplemented_work_details' in ws:
        uwd = ws['unimplemented_work_details']
        if not isinstance(uwd, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in uwd.items()):
            raise ValueError('walking_skeleton_evidence.unimplemented_work_details must be a str->str map')
    if 'negative_only_works' in ws:
        now = ws['negative_only_works']
        if not isinstance(now, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in now.items()
        ):
            raise ValueError('walking_skeleton_evidence.negative_only_works must be a non-empty str->str map')
    if 'check_mode' in ws and ws['check_mode'] not in ('full', 'fast'):
        raise ValueError('walking_skeleton_evidence.check_mode must be full or fast')
    if 'consensus_eligible' in ws and type(ws['consensus_eligible']) is not bool:
        raise ValueError('walking_skeleton_evidence.consensus_eligible must be bool')
    if 'cache_hits' in ws:
        _string_list(ws['cache_hits'], 'skeleton.cache_hits', allow_empty=True)
    if 'budget_check_verdict' in ws:
        _clean_line(ws['budget_check_verdict'], 'skeleton.budget_check_verdict', 32)
    if 'budget_check_reasons' in ws:
        _string_list(ws['budget_check_reasons'], 'skeleton.budget_check_reasons', allow_empty=True)
    for hkey in ('l1_measurement_sha256', 'oracle_tree_sha256', 'plan_sha256'):
        if ws[hkey]:
            hex_digest(ws[hkey], f'walking_skeleton_evidence.{hkey}')
    _string_list(ws['l1_blockers'], 'skeleton.l1_blockers', allow_empty=True)
    _string_list(ws['executed_works'], 'skeleton.executed_works', allow_empty=True)
    _string_list(ws['failed_works'], 'skeleton.failed_works', allow_empty=True)
    _clean_line(ws['tamper_probe_detail'], 'skeleton.tamper_probe_detail', 240)
    return fe_eval


def classify_mechanical_risks(
    risks: RiskTiers,
    *,
    fe_report: dict[str, Any],
    fe_eval: dict[str, Any],
    ws: dict[str, Any],
    policy: dict[str, Any],
    budget: dict[str, Any] | None,
) -> None:
    """Add the findings of the feasibility study, budget allocations and walking skeleton."""
    hard_blockers, pending_checks, waivable_risks = (
        risks['hard_blockers'], risks['pending_checks'], risks['waivable_risks'],
    )
    # 1. Feasibility checks
    if not fe_eval['feasible']:
        cx = fe_report.get('counterexample') or {}
        hard_blockers.append({
            'code': 'BLK-FEAS-INFEASIBLE',
            'scope': 'Feasibility',
            'category': 'Physical Infeasibility',
            'summary': f'物理成立性検証で不成立と判定: {_opt_line(cx.get("summary") or "Must 制約同時成立不可", 180)}',
            'resolution': f'要求仕様・面積枠・電力枠を再交渉してください（{_opt_line(cx.get("measured_vs_limit"), 120)}）。',
        })
    for rv in fe_eval['reserve_violations']:
        pct_actual = _fmt_permille_pct(rv['reserve_permille'])
        pct_req = _fmt_permille_pct(rv['required_permille'])
        hard_blockers.append({
            'code': f'BLK-RES-{rv["axis"][:16].upper()}',
            'scope': 'Budget',
            'category': 'Insufficient Budget Reserve',
            'summary': f'物理バジェット軸 {rv["axis"]} の予備余白が {pct_actual}（基準 {pct_req} 未満）です。',
            'resolution': f'ブロック配分の見直しまたは上位面積・電力上限の緩和により {pct_req} 以上の余白を確保してください。',
        })
    if policy['customized']:
        waivable_risks.append({
            'code': 'RSV-POLICY-CUSTOM',
            'scope': 'Budget',
            'category': 'Frozen Custom Reserve Policy',
            'summary': (
                f'governance/budget.yaml の凍結 reserve_policy を適用'
                f'（基準 {_fmt_permille_pct(policy["min_reserve_permille"])}）: {policy["rationale"]}'
            ),
            'impact': '標準 15% 基準からの差分（固定シャトル枠・固定構造物等）を HG1 承認者が明示確認・受容する必要があります。',
        })

    if isinstance(budget, dict) and isinstance(budget.get('total'), dict) and isinstance(budget.get('allocations'), dict):
        rules = budget.get('rules') or {}
        for axis, total_cap in sorted(budget['total'].items()):
            if str(rules.get(axis, 'Sum')) == 'Sum' and type(total_cap) is int and total_cap > 0:
                alloc_sum = sum(int(v.get(axis, 0)) for v in budget['allocations'].values() if isinstance(v, dict))
                if alloc_sum > total_cap:
                    hard_blockers.append({
                        'code': f'BLK-BUD-OVER-{axis[:12].upper()}',
                        'scope': 'Budget',
                        'category': 'Budget Allocation Overflow',
                        'summary': f'governance/budget.yaml の {axis} ブロック割当合計 ({alloc_sum}) が上限 ({total_cap}) を超過しています。',
                        'resolution': '割当合計が上限以下かつ予備余白を残すよう budget.yaml を修正してください。',
                    })

    # 2. Walking Skeleton & Write-Scope Tamper Lock checks
    if fe_eval['feasible']:
        if (ws.get('integration_controls_present') and ws.get('integration_controls_passed') is not True
                or ws.get('oracle_controls_passed') is False or ws.get('l1_controls_passed') is False):
            hard_blockers.append(dict(code='BLK-SKEL-CONTROLS', scope='EDA Flow', category='Control failure',
                                      summary='実施対象の必須対照検査が未合格です。',
                                      resolution='対照試験の結果を確認して再測定してください。'))
        if not ws['l1_passed'] or ws['l1_blockers']:
            blk_txt = ', '.join(ws['l1_blockers']) or 'l1_passed=false'
            hard_blockers.append({
                'code': 'BLK-SKEL-L1',
                'scope': 'EDA Flow',
                'category': 'EDA Flow Readiness Failure',
                'summary': f'最小リファレンスセルによる EDA フロー貫通確認が失敗しました ({blk_txt})。',
                'resolution': 'verify/run_l1.py のブロッカーを解消し全ツールチェーン貫通を確認してください（免除不可）。',
            })
        if not ws['dag_dry_run_passed'] or ws['failed_works']:
            b_reasons = list(ws.get('budget_check_reasons') or [])
            parts = list(ws['failed_works']) + [f'A_budget_check:{r}' for r in b_reasons]
            fw_txt = ', '.join(parts) or 'dag_dry_run_passed=false'
            hard_blockers.append({
                'code': 'BLK-SKEL-DAG',
                'scope': 'Design Flow',
                'category': 'Work Gate Plumbing Failure',
                'summary': f'ブロック別検証スクリプトの疎通確認（Dry-Run）で失敗が発生しました ({fw_txt})。',
                'resolution': '全 Work ノードの採点スクリプトおよび governance/plan.json・governance/budget.yaml の整合を修正してください。',
            })
        if not ws['executed_works']:
            pending_checks.append({
                'code': 'PND-SKEL-UNRUN',
                'scope': 'Design Flow',
                'category': 'Unrun Walking Skeleton',
                'summary': 'Walking Skeleton の Work DAG 疎通確認が未実行です。',
                'resolution': '着工承認前に全 Work ノードの疎通確認を完走させてください（免除不可）。',
            })
        if not ws['write_scope_tamper_rejected']:
            hard_blockers.append({
                'code': 'BLK-SKEL-TAMPER',
                'scope': 'Integrity Lock',
                'category': 'Write-Scope Protection Failure',
                'summary': 'テストベンチ保護領域（verify/）への 1 バイト改ざん拒否テストが通過していません。',
                'resolution': 'write_scope 境界保護が Fail-Closed で機能することを確認してください（免除不可）。',
            })
        if ws.get('check_mode') == 'fast' or ws.get('consensus_eligible') is False:
            pending_checks.append({
                'code': 'PND-FULL-CHECK-REQUIRED',
                'scope': 'WalkingSkeleton',
                'category': 'Fast Check Only (Full Re-Run Required)',
                'summary': '直近の機械検査は短縮検査（fast mode）のため、HG1 合意・凍結には全検査（full mode）の再実行が必須です。',
                'resolution': '合意直前に全 Work をキャッシュ無しの full mode で再実行してください。',
            })
        for neg_wid, neg_reason in sorted((ws.get('negative_only_works') or {}).items()):
            waivable_risks.append({
                'code': f'RISK-NEG-ONLY-{neg_wid[:24]}',
                'scope': neg_wid,
                'category': 'Positive Fixture Unverified Before HG1',
                'summary': f'{neg_wid}: 良品は未確認（HG1 後に初回良品で検証必須） — 理由: {_opt_line(neg_reason, 180)}',
                'impact': 'HG1 時点では不良品の不合格（bad=Fail）のみ実証済み。最初の良品が全検査に合格するまでこの部品は合格扱いになりません。',
            })
