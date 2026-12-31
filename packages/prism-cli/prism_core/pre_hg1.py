"""Pre-HG1 specification disambiguation (prism-interview) and adversarial consensus (prism-ralplan).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic).
Implements the authoritative Pre-HG1 readiness gate (`evaluate_pre_hg1_gate`) and re-exports the public API of
Stage-1 Interview (`pre_hg1_interview.py`), Hard-Spec coverage (`pre_hg1_coverage.py`), the feasibility study and
mechanical evidence (`pre_hg1_feasibility.py`) and Stage-2 Ralplan validation (`pre_hg1_ralplan.py`).
"""
from typing import Any

from .canonical import canonical
from .pre_hg1_coverage import (
    SPEC_COVERAGE_SCHEMA,
    evaluate_spec_coverage,
    evaluate_spec_traceability,
)
from .pre_hg1_feasibility import (
    DEFAULT_MIN_RESERVE_PERMILLE,
    FEASIBILITY_SCHEMA,
    FEASIBILITY_VERDICTS,
    resolve_reserve_policy,
    validate_feasibility_study,
)
from .pre_hg1_interview import (
    DEFAULT_MAX_AMBIGUITY_PERMILLE,
    DEFAULT_MIN_DIMENSION_CLARITY_PERMILLE,
    DIMENSION_DEPENDENCY_TIER,
    DIMENSION_DEPENDS_ON,
    DIMENSION_DOWNSTREAM,
    DIMENSION_LABELS,
    DIMENSION_WEIGHTS,
    INTENT_SCHEMA,
    INTERVIEW_GATE_SCHEMA,
    QUESTION_KINDS,
    SPEC_COMPARATORS,
    _clean_line,
    _fmt_permille_pct,
    _is_placeholder_text,
    _normalize_open_question,
    _opt_line,
    _resolve_vendor,
    _safe_int,
    _string_list,
    build_spec_entry,
    check_planning_essentials,
    check_spec_measurement_completeness,
    detect_intent_contradictions,
    evaluate_interview_ambiguity,
    format_scaled_decimal,
    parse_decimal_to_scaled,
    resolve_interview_policy,
    scaled_margin_ppm,
    synthesize_skipped_intent,
    validate_intent_spec,
)
from .pre_hg1_ralplan import (
    MITIGATION_REF_KINDS,
    PRE_MORTEM_CATEGORIES,
    RALPLAN_SCHEMA,
    RALPLAN_STATUSES,
    _validate_planner_blueprint as _validate_planner_blueprint,
    validate_ralplan_record,
    verify_pre_mortem_binding,
)

__all__ = [
    'DEFAULT_MAX_AMBIGUITY_PERMILLE',
    'DEFAULT_MIN_DIMENSION_CLARITY_PERMILLE',
    'DEFAULT_MIN_RESERVE_PERMILLE',
    'DIMENSION_DEPENDENCY_TIER',
    'DIMENSION_DEPENDS_ON',
    'DIMENSION_DOWNSTREAM',
    'DIMENSION_LABELS',
    'DIMENSION_WEIGHTS',
    'FEASIBILITY_SCHEMA',
    'FEASIBILITY_VERDICTS',
    'INTENT_SCHEMA',
    'INTERVIEW_GATE_SCHEMA',
    'MITIGATION_REF_KINDS',
    'PRE_HG1_GATE_SCHEMA',
    'PRE_MORTEM_CATEGORIES',
    'QUESTION_KINDS',
    'RALPLAN_SCHEMA',
    'RALPLAN_STATUSES',
    'SPEC_COMPARATORS',
    'SPEC_COVERAGE_SCHEMA',
    '_clean_line',
    '_fmt_permille_pct',
    '_is_placeholder_text',
    '_normalize_open_question',
    '_opt_line',
    '_resolve_vendor',
    '_safe_int',
    '_string_list',
    'build_spec_entry',
    'check_planning_essentials',
    'check_spec_measurement_completeness',
    'detect_intent_contradictions',
    'evaluate_interview_ambiguity',
    'evaluate_pre_hg1_gate',
    'evaluate_spec_coverage',
    'format_scaled_decimal',
    'parse_decimal_to_scaled',
    'resolve_interview_policy',
    'resolve_reserve_policy',
    'scaled_margin_ppm',
    'synthesize_skipped_intent',
    'validate_feasibility_study',
    'validate_intent_spec',
    'validate_ralplan_record',
    'verify_pre_mortem_binding',
]

PRE_HG1_GATE_SCHEMA = 'prism.pre-hg1-gate/v1'


def evaluate_pre_hg1_gate(
    *,
    intent_spec: dict[str, Any],
    ralplan: dict[str, Any],
    plan: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict[str, Any] | None = None,
    epoch_handoff: dict[str, Any] | None = None,
    prior_files: dict[str, bytes] | None = None,
    current_files: dict[str, bytes] | None = None,
    prior_dag_nodes: tuple[Any, ...] | None = None,
    current_dag_nodes: tuple[Any, ...] | None = None,
    spec_traceability: dict[str, Any] | None = None,
    max_ambiguity_permille: int | None = None,
    min_dimension_clarity_permille: int | None = None,
    min_reserve_permille: int | None = None,
    interview_skipped: bool = False,
) -> dict[str, Any]:
    """Authoritative Pre-HG1 readiness gate combining Stage-1 Interview, Hard-Spec coverage, and Stage-2 Ralplan."""
    from .design_contract import validate_contract
    validate_contract(plan or {}, intent_spec)
    skipped = bool(interview_skipped)
    iv = evaluate_interview_ambiguity(
        intent_spec,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        allow_skipped=skipped,
    )
    rp = validate_ralplan_record(
        ralplan,
        plan=plan,
        budget=budget,
        models=models,
        expected_intent_sha256=iv['intent_sha256'],
        expected_snapshot_sha256=expected_snapshot_sha256,
        prior_guards=prior_guards,
        epoch_handoff=epoch_handoff,
        prior_files=prior_files,
        current_files=current_files,
        prior_dag_nodes=prior_dag_nodes,
        current_dag_nodes=current_dag_nodes,
        min_reserve_permille=min_reserve_permille,
        expected_interview_policy_sha256=iv['interview_policy_sha256'],
    )

    if intent_spec['epoch'] != rp['epoch']:
        raise ValueError('intent and ralplan epochs differ')
    last_iter = ralplan['iterations'][-1]
    fe_report = last_iter['feasibility_evidence']['report']
    spec_cov = evaluate_spec_coverage(
        intent_spec,
        contract=contract,
        feasibility_report=fe_report,
        plan=plan,
    )

    hard_blockers = list(rp['hard_blockers'])
    pending_checks = list(rp['pending_checks'])
    waivable_risks = list(rp['waivable_risks'])
    advisories = list(rp['advisories'])

    # Round 2 P0 #1: unbound Hard Specs fail closed with PND-SPEC-COVERAGE.
    pending_checks.extend(spec_cov['pending_checks'])
    advisories.extend(spec_cov['advisories'])

    # V-30: Optional source-spec / P0-item traceability manifest (governance/spec_traceability.json).
    spec_trace = None
    if spec_traceability is not None:
        spec_trace = evaluate_spec_traceability(
            spec_traceability,
            contract=contract,
            feasibility_report=fe_report,
            plan=plan,
        )
        pending_checks.extend(spec_trace['pending_checks'])
        advisories.extend(spec_trace['advisories'])

    if skipped:
        waivable_risks.append({
            'code': 'INT-SKIPPED',
            'scope': 'Specification',
            'category': 'Explicit Human Acknowledgment Required: Interview Skipped',
            'summary': 'Pre-HG1 インタビュー（prism-interview）を明示省略し、governance/ の必須計画項目のみで着工計画を策定しました。',
            'impact': 'HG1 承認署名（subject）に interview 省略が記録されます。人間承認者が仕様の抜け漏れが無いことを明示確認してください。',
        })
    elif ralplan.get('interview_skipped') is True:
        pending_checks.insert(
            0,
            {
                'code': 'PND-INTERVIEW-SKIP-ACK',
                'scope': 'Specification',
                'category': 'Unacknowledged Interview Skip',
                'summary': 'Ralplan は prism-interview 省略で作成されていますが、明示的な --skip-interview 確認が渡されていません。',
                'resolution': 'prism-interview を実施して intent_spec.json を用意するか、仕様に曖昧さが無いことを人間が確認した上で --skip-interview を明示指定して承認してください。',
            },
        )
    else:
        if not iv['ready_for_ralplan']:
            nq = iv['next_question']['question'] if iv['next_question'] else '曖昧度閾値超過'
            pending_checks.insert(
                0,
                {
                    'code': 'PND-INTERVIEW',
                    'scope': 'Specification',
                    'category': 'Specification Ambiguity',
                    'summary': (
                        f'要求仕様の曖昧度が {iv["ambiguity_permille"] // 10}% '
                        f'（許容上限 {iv["max_ambiguity_permille"] // 10}%）または必須項目未確定です。'
                    ),
                    'resolution': f'着工前に未確定仕様を明確化してください: {nq}',
                },
            )
        if iv.get('self_scored_warning'):
            sb = iv.get('scored_by') or {}
            advisories.append({
                'code': 'ADV-INTERVIEW-SCORER',
                'scope': 'Specification',
                'category': 'Interview Clarity Scorer Provenance',
                'summary': (
                    f'仕様明確度の採点者が独立確認済みではありません '
                    f'(role={sb.get("role", "unspecified")}, agent={sb.get("agent", "unspecified")})。'
                ),
            })

    freeze_allowed = (len(hard_blockers) == 0) and (len(pending_checks) == 0)
    if not freeze_allowed:
        overall_status = 'EXPLORATION_BLOCKED'
    elif waivable_risks or rp.get('owner_assumptions'):
        overall_status = 'READY_WITH_ASSUMPTIONS'
    else:
        overall_status = 'READY_TO_FREEZE'

    out = {
        'schema': PRE_HG1_GATE_SCHEMA,
        'project': intent_spec['project'],
        'epoch': intent_spec['epoch'],
        'overall_status': overall_status,
        'freeze_allowed': freeze_allowed,
        'interview_skipped': skipped,
        'interview_scored_by': iv['scored_by'],
        'interview_policy': iv['interview_policy'],
        'interview_policy_sha256': iv['interview_policy_sha256'],
        'spec_coverage': spec_cov,
        **({'spec_traceability': spec_trace} if spec_trace is not None else {}),
        'interview': iv,
        'ralplan': rp,
        **({'owner_assumptions': rp['owner_assumptions']} if rp.get('owner_assumptions') else {}),
        **({'epoch_lineage_result': rp['epoch_lineage_result']} if rp.get('epoch_lineage_result') is not None else {}),
        **({'epoch_comparison': rp['epoch_comparison']} if rp.get('epoch_comparison') is not None else {}),
        'review_status': {
            'mechanical': 'failed' if hard_blockers else ('pending' if pending_checks else 'passed'),
            'independent': 'complete' if rp['status'] == 'REVIEW_COMPLETE' and not any(
                b['code'] in ('BLK-MODEL-ROLES', 'BLK-CRITIC-VENDOR', 'BLK-ORACLE-AUDIT-VENDOR')
                for b in hard_blockers) else 'incomplete',
            'oracle': 'performed' if rp['oracle_audit_requested'] else 'not_requested',
            'recommendation': 'dissent' if any(x['state'] != 'resolved' for x in rp['review_dissent']) else 'support',
            'reconsideration': rp['reconsideration'],
            'hg1': 'ready' if freeze_allowed else 'held',
            **{state: sum(x['state'] == state for x in rp['review_dissent'])
               for state in ('resolved', 'unresolved', 'disappeared', 'interrupted')},
        },
        **{k: rp[k] for k in ('review_dissent', 'selected_iteration', 'reconsideration', 'oracle_audit_requested',
                               'hg2_closure_items', 'unconfirmed_items', 'negative_coverage')},
        'hard_blockers': hard_blockers,
        'pending_checks': pending_checks,
        'waivable_risks': waivable_risks,
        'advisories': advisories,
    }
    canonical(out)
    return out
