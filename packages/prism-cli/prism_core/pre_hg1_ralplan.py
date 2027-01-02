"""Ralplan consensus record (`prism.ralplan/v2`): structure, reviewer independence and risk classification.

Pure: no I/O, no floats, chip/PDK-agnostic. Mechanical evidence rules live in `pre_hg1_feasibility.py`.
"""
from typing import Any

from .assurance import independent_reviewer
from .canonical import canonical, commit_sha, digest, fields, hex_digest
from .design_contract import unlinked_obligation_warnings
from .plan import chip_epoch_hold
from .review_facts import closure_items, gates, negative_coverage, owner_assumptions, resolve_reference, review_dissent
from .pre_hg1_feasibility import (
    RiskTiers,
    classify_mechanical_risks,
    resolve_reserve_policy,
    validate_iteration_evidence,
)
from .review_facts import CRITIC_TEXT_LIMIT, review_line, review_strings
from .pre_hg1_interview import _clean_line, _opt_line, _resolve_vendor, _safe_int, _string_list

RALPLAN_SCHEMA = 'prism.ralplan/v2'
RALPLAN_STATUSES = ('REVIEW_COMPLETE', 'ITERATING', 'ESCALATED_INFEASIBLE', 'BLOCKED')
PRE_MORTEM_CATEGORIES = ('physics_cliff', 'reward_hacking', 'integration_drift')
MITIGATION_REF_KINDS = ('work_check', 'work_corner', 'plot_plan', 'dut_equivalence', 'write_scope_lock')


def verify_pre_mortem_binding(
    pm_item: dict[str, Any],
    *,
    plan: dict[str, Any] | None,
    plot_plan: list[dict[str, Any]],
    planned_coverage: list[dict[str, Any]],
    skeleton_evidence: dict[str, Any],
) -> tuple[bool, str]:
    """Check that a Pre-Mortem mitigation_ref resolves to a real executable check in frozen governance."""
    ref = pm_item.get('mitigation_ref')
    if not isinstance(ref, dict):
        return False, 'missing mitigation_ref'
    kind = str(ref.get('kind') or '')
    work = _opt_line(ref.get('work') or 'Top', 64)
    target = _opt_line(ref.get('target'), 96)
    if kind not in MITIGATION_REF_KINDS or not target:
        return False, f'invalid mitigation_ref ({kind}:{target})'

    def _resolve_gate(node_id: str) -> dict[str, Any] | None:
        return gates(plan).get(node_id)

    if kind == 'work_check':
        gate = _resolve_gate(work)
        if gate is None:
            return False, f'node {work} not found in plan.atomic_gates or integration_gate'
        req_checks = set(gate.get('required_checks') or [])
        if target not in req_checks:
            return False, f'check {target!r} missing from plan.{work}.required_checks'
        return True, f'{work}.required_checks[{target}]'

    if kind == 'work_corner':
        gate = _resolve_gate(work)
        if gate is None:
            return False, f'node {work} not found in plan.atomic_gates or integration_gate'
        corners = set(gate.get('corners') or [])
        if target not in corners:
            return False, f'corner {target!r} missing from plan.{work}.corners'
        return True, f'{work}.corners[{target}]'

    if kind == 'plot_plan':
        plot_ids = {str(p.get('plot_id') or '') for p in plot_plan}
        if target not in plot_ids:
            return False, f'plot_id {target!r} missing from frozen plot_plan'
        return True, f'plot_plan[{target}]'

    if kind == 'dut_equivalence':
        matched = [
            c for c in planned_coverage
            if bool(c.get('require_dut_sha256'))
            and (target in ('require_dut_sha256', str(c.get('test_id') or '')))
            and (work in ('Top', str(c.get('work') or 'Top')))
        ]
        if not matched:
            return False, f'no planned_coverage entry enforces require_dut_sha256 for {work}/{target}'
        return True, f'dut_equivalence[{work}:{target}]'

    if kind == 'write_scope_lock':
        if not bool(skeleton_evidence.get('write_scope_tamper_rejected')):
            return False, 'walking skeleton write_scope_tamper_rejected is not True'
        return True, 'verify_write_scope[1-byte tamper rejected]'

    return False, f'unhandled mitigation_ref kind: {kind}'


def _validate_planner_blueprint(bp: dict[str, Any], iter_idx: int) -> None:
    allowed = {
        'principles', 'decision_drivers', 'options', 'adr', 'meso_slack_plan', 'plot_plan', 'planned_coverage',
        'pre_mortem', 'assumptions_and_exclusions',
    }
    if 'single_option_physical_rationale' in bp:
        allowed.add('single_option_physical_rationale')
    fields(bp, allowed, f'iterations[{iter_idx}].planner_blueprint')

    principles = _string_list(bp['principles'], f'iterations[{iter_idx}].principles', max_items=5)
    if not (3 <= len(principles) <= 5):
        raise ValueError(f'iterations[{iter_idx}].principles must contain 3..5 items')
    drivers = _string_list(bp['decision_drivers'], f'iterations[{iter_idx}].decision_drivers', max_items=3)
    if len(drivers) != 3:
        raise ValueError(f'iterations[{iter_idx}].decision_drivers must contain exactly 3 top drivers')

    opts = bp['options']
    if not isinstance(opts, list) or not opts:
        raise ValueError(f'iterations[{iter_idx}].options must be non-empty')
    single_rat = _opt_line(bp.get('single_option_physical_rationale'), 240)
    if len(opts) < 2 and not single_rat:
        raise ValueError(f'iterations[{iter_idx}].options must compare >= 2 options (or give physical rationale)')
    for o_idx, opt in enumerate(opts, 1):
        fields(
            opt,
            {'option_id', 'title', 'pros', 'cons', 'status', 'rationale'},
            f'iterations[{iter_idx}].options[{o_idx}]',
        )
        _clean_line(opt['option_id'], 'option.option_id', 64)
        _clean_line(opt['title'], 'option.title', 140)
        _string_list(opt['pros'], 'option.pros', max_items=12)
        _string_list(opt['cons'], 'option.cons', max_items=12)
        if opt['status'] not in ('SELECTED', 'RULED_OUT'):
            raise ValueError(f'invalid option status in iteration {iter_idx}')
        _clean_line(opt['rationale'], 'option.rationale', 240)

    adr = bp['adr']
    fields(
        adr,
        {'decision', 'drivers', 'alternatives_considered', 'why_chosen', 'consequences', 'follow_ups'},
        f'iterations[{iter_idx}].adr',
    )
    _clean_line(adr['decision'], 'adr.decision', 240)
    _string_list(adr['drivers'], 'adr.drivers', max_items=8)
    _string_list(adr['alternatives_considered'], 'adr.alternatives_considered', max_items=12)
    _clean_line(adr['why_chosen'], 'adr.why_chosen', 300)
    _string_list(adr['consequences'], 'adr.consequences', max_items=12)
    _string_list(adr['follow_ups'], 'adr.follow_ups', allow_empty=True, max_items=12)

    if not isinstance(bp['meso_slack_plan'], list):
        raise ValueError('planner_blueprint.meso_slack_plan must be a list')
    for m_idx, mp in enumerate(bp['meso_slack_plan'], 1):
        fields(mp, {'pair', 'axes', 'rationale'}, f'meso_slack_plan[{m_idx}]')
        pair = _string_list(mp['pair'], 'meso_slack_plan.pair', max_items=2)
        if len(pair) != 2 or pair[0] == pair[1]:
            raise ValueError('meso_slack_plan.pair must list 2 distinct Work IDs')
        _string_list(mp['axes'], 'meso_slack_plan.axes', max_items=8)
        _clean_line(mp['rationale'], 'meso_slack_plan.rationale', 240)

    if not isinstance(bp['plot_plan'], list):
        raise ValueError('planner_blueprint.plot_plan must be a list')
    seen_plots: set[str] = set()
    for p_idx, pl in enumerate(bp['plot_plan'], 1):
        fields(
            pl,
            {'plot_id', 'title', 'kind', 'x_axis', 'y_axis', 'sweeps_planned', 'spec_limit_overlay'},
            f'plot_plan[{p_idx}]',
        )
        pid = _clean_line(pl['plot_id'], 'plot_plan.plot_id', 64)
        if pid in seen_plots:
            raise ValueError(f'duplicate plot_id in plot_plan: {pid}')
        seen_plots.add(pid)
        _clean_line(pl['title'], 'plot_plan.title', 140)
        _clean_line(pl['kind'], 'plot_plan.kind', 48)
        _clean_line(pl['x_axis'], 'plot_plan.x_axis', 80)
        _clean_line(pl['y_axis'], 'plot_plan.y_axis', 80)
        _safe_int(pl['sweeps_planned'], 'plot_plan.sweeps_planned', 1, 1_000_000)
        _clean_line(pl['spec_limit_overlay'], 'plot_plan.spec_limit_overlay', 160)

    if not isinstance(bp['planned_coverage'], list) or not bp['planned_coverage']:
        raise ValueError('planner_blueprint.planned_coverage must be a non-empty list')
    for c_idx, cv in enumerate(bp['planned_coverage'], 1):
        fields(
            cv,
            {'test_id', 'test', 'work', 'planned', 'require_dut_sha256', 'note'},
            f'planned_coverage[{c_idx}]',
        )
        _clean_line(cv['test_id'], 'planned_coverage.test_id', 64)
        _clean_line(cv['test'], 'planned_coverage.test', 120)
        _clean_line(cv['work'], 'planned_coverage.work', 64)
        _safe_int(cv['planned'], 'planned_coverage.planned', 1, 10_000_000)
        if type(cv['require_dut_sha256']) is not bool:
            raise ValueError('planned_coverage.require_dut_sha256 must be bool')
        if not isinstance(cv['note'], str):
            raise ValueError('planned_coverage.note must be str')

    if not isinstance(bp['pre_mortem'], list):
        raise ValueError('planner_blueprint.pre_mortem must be a list')
    for pm_idx, pm in enumerate(bp['pre_mortem'], 1):
        pm_allowed = {'id', 'category', 'scenario', 'impact', 'mitigation_summary', 'mitigation_ref'}
        if isinstance(pm, dict) and 'promoted_from_guard_id' in pm:
            pm_allowed.add('promoted_from_guard_id')
        fields(pm, pm_allowed, f'pre_mortem[{pm_idx}]')
        _clean_line(pm['id'], 'pre_mortem.id', 48)
        if pm['category'] not in PRE_MORTEM_CATEGORIES:
            raise ValueError(f'invalid pre_mortem category: {pm["category"]!r}')
        _clean_line(pm['scenario'], 'pre_mortem.scenario', 240)
        _clean_line(pm['impact'], 'pre_mortem.impact', 200)
        _clean_line(pm['mitigation_summary'], 'pre_mortem.mitigation_summary', 240)
        if not isinstance(pm['mitigation_ref'], dict):
            raise ValueError('pre_mortem.mitigation_ref must be a dict')

    if not isinstance(bp['assumptions_and_exclusions'], list):
        raise ValueError('planner_blueprint.assumptions_and_exclusions must be a list')
    for a_idx, asm in enumerate(bp['assumptions_and_exclusions'], 1):
        fields(
            asm,
            {'id', 'scope', 'summary', 'accepted_at_hg1', 'must_verify_in_work'},
            f'assumptions_and_exclusions[{a_idx}]',
        )
        if not all(isinstance(asm[key], str) for key in ('id', 'scope', 'summary')):
            raise ValueError('assumption id, scope and summary must be strings')
        _clean_line(asm['id'], 'assumption.id', 48)
        _clean_line(asm['scope'], 'assumption.scope', 64)
        _clean_line(asm['summary'], 'assumption.summary', 240)
        if type(asm['accepted_at_hg1']) is not bool or type(asm['must_verify_in_work']) is not bool:
            raise ValueError('assumption flags must be bool')


def _validate_header(ralplan: dict[str, Any]) -> None:
    if not isinstance(ralplan, dict) or ralplan.get('schema') != RALPLAN_SCHEMA:
        raise ValueError('unsupported ralplan schema')
    allowed_rp_keys = {'commit_sha', 'schema', 'project', 'epoch', 'intent_sha256', 'max_iterations', 'status', 'iterations',
                       'selected_iteration', 'reconsideration', 'oracle_audit_requested'}
    for opt_rp in (
        'min_reserve_permille',
        'reserve_policy',
        'interview_skipped',
        'interview_scored_by',
        'interview_policy_sha256',
        'prior_issue_ids', 'prior_issues', 'interruption', 'planner_responses',
    ):
        if opt_rp in ralplan:
            allowed_rp_keys.add(opt_rp)
    fields(ralplan, allowed_rp_keys, 'ralplan')
    canonical(ralplan)
    if 'interview_skipped' in ralplan and type(ralplan['interview_skipped']) is not bool:
        raise ValueError('ralplan.interview_skipped must be bool')
    if 'interview_policy_sha256' in ralplan:
        hex_digest(ralplan['interview_policy_sha256'], 'ralplan.interview_policy_sha256')
    if 'interview_scored_by' in ralplan:
        sb = ralplan['interview_scored_by']
        fields(sb, {'role', 'agent', 'independent'}, 'ralplan.interview_scored_by')
        _clean_line(sb['role'], 'ralplan.interview_scored_by.role', 48)
        _clean_line(sb['agent'], 'ralplan.interview_scored_by.agent', 120)
        if type(sb['independent']) is not bool:
            raise ValueError('ralplan.interview_scored_by.independent must be bool')


def _validate_hg2_closure_items(items: Any, label: str, *, plan: dict[str, Any] | None = None) -> None:
    """RB1-02 / RB2-03 / H-4 / K-59: Validate structured HG2 closure items matching schemas.py."""
    if not isinstance(items, list) or len(items) > 32:
        raise ValueError(f'{label}.hg2_closure_items must be a list')
    dc = plan.get('design_contract') if isinstance(plan, dict) else None
    reqs = dc.get('requirements') if isinstance(dc, dict) and isinstance(dc.get('requirements'), dict) else None
    for c_item in items:
        c_allowed = {'id', 'node', 'check', 'summary', 'rationale'}
        if isinstance(c_item, dict) and 'rationale' in c_item:
            c_allowed.add('rationale')
        if isinstance(c_item, dict) and 'requirement_id' in c_item:
            c_allowed.add('requirement_id')
        fields(c_item, c_allowed, 'hg2_closure_item')
        _clean_line(c_item['id'], 'hg2_closure_item.id', 48)
        _clean_line(c_item['node'], 'hg2_closure_item.node', 64)
        _clean_line(c_item['check'], 'hg2_closure_item.check', 80)
        _clean_line(c_item['summary'], 'hg2_closure_item.summary', 240)
        if 'rationale' in c_item:
            _clean_line(c_item['rationale'], 'hg2_closure_item.rationale', 240)
        if 'requirement_id' in c_item:
            rid = _clean_line(c_item['requirement_id'], 'hg2_closure_item.requirement_id', 48)
            if plan is not None:
                if not isinstance(dc, dict):
                    raise ValueError('hg2_closure_item.requirement_id requires plan.design_contract')
                rule = reqs.get(rid) if isinstance(reqs, dict) else None
                if (
                    not isinstance(rule, dict)
                    or rule.get('node') != c_item['node']
                    or rule.get('check') != c_item['check']
                ):
                    raise ValueError(
                        f"hg2_closure_item.requirement_id {rid!r} does not match a requirement "
                        f"for ({c_item['node']}, {c_item['check']})"
                    )


def _validate_reviews(it: dict[str, Any], idx: int, snap: str, *, plan: dict[str, Any] | None = None) -> None:
    """Both reviews must bind to the iteration snapshot, and an approval cannot carry a P0 loophole."""
    ch = it['challenger_review']
    ch_allowed = {'requires_repo_edit', 'model', 'snapshot_sha256', 'verdict', 'steelman_summary', 'work_convergence_ok', 'concerns'}
    if isinstance(ch, dict):
        for opt_k in ('requires_repo_edit', 'kickoff_blockers', 'blueprint_revisions', 'hg2_closure_items', 'prior_issue_reviews', 'unconfirmed_items'):
            if opt_k in ch:
                ch_allowed.add(opt_k)
    fields(ch, ch_allowed, f'iterations[{idx}].challenger_review')
    if 'requires_repo_edit' in ch and type(ch['requires_repo_edit']) is not bool:
        raise ValueError('challenger.requires_repo_edit must be bool')
    review_line(ch['model'], 'challenger.model', 120)
    if hex_digest(ch['snapshot_sha256'], 'challenger.snapshot_sha256') != snap:
        raise ValueError(f'iterations[{idx}].challenger_review snapshot_sha256 mismatch')
    if ch['verdict'] not in ('PASS', 'REVISE'):
        raise ValueError(f'invalid challenger verdict: {ch["verdict"]!r}')
    review_line(ch['steelman_summary'], 'challenger.steelman_summary', 600)
    if type(ch['work_convergence_ok']) is not bool:
        raise ValueError('challenger.work_convergence_ok must be bool')
    review_strings(ch['concerns'], 'challenger.concerns', max_items=16)
    if 'kickoff_blockers' in ch:
        review_strings(ch['kickoff_blockers'], 'challenger.kickoff_blockers', max_items=16)
        if ch['verdict'] == 'PASS' and ch['kickoff_blockers']:
            raise ValueError('challenger verdict PASS cannot carry non-empty kickoff_blockers')
        if ch['verdict'] == 'REVISE' and not ch['kickoff_blockers']:
            raise ValueError('challenger verdict REVISE cannot carry empty kickoff_blockers')
    if 'blueprint_revisions' in ch:
        review_strings(ch['blueprint_revisions'], 'challenger.blueprint_revisions', max_items=16)
    if 'hg2_closure_items' in ch:
        _validate_hg2_closure_items(ch['hg2_closure_items'], 'challenger', plan=plan)

    cr = it['critic_review']
    cr_allowed = {
        'requires_repo_edit', 'model', 'snapshot_sha256', 'verdict', 'p0_loopholes', 'p1_findings', 'macro_guards_verified',
        'rationale',
    }
    if isinstance(cr, dict) and 'prior_issue_reviews' in cr:
        cr_allowed.add('prior_issue_reviews')
    if isinstance(cr, dict) and 'requires_repo_edit' in cr:
        cr_allowed.add('requires_repo_edit')
    if isinstance(cr, dict) and 'hg2_closure_items' in cr:
        cr_allowed.add('hg2_closure_items')
    if isinstance(cr, dict) and 'unconfirmed_items' in cr:
        cr_allowed.add('unconfirmed_items')
    fields(cr, cr_allowed, f'iterations[{idx}].critic_review')
    if 'requires_repo_edit' in cr and type(cr['requires_repo_edit']) is not bool:
        raise ValueError('critic.requires_repo_edit must be bool')
    if 'hg2_closure_items' in cr:
        _validate_hg2_closure_items(cr['hg2_closure_items'], 'critic', plan=plan)
    review_line(cr['model'], 'critic.model', 120)
    if hex_digest(cr['snapshot_sha256'], 'critic.snapshot_sha256') != snap:
        raise ValueError(f'iterations[{idx}].critic_review snapshot_sha256 mismatch')
    if cr['verdict'] not in ('APPROVE', 'REJECT'):
        raise ValueError(f'invalid critic verdict: {cr["verdict"]!r}')
    if not isinstance(cr['p0_loopholes'], list) or not isinstance(cr['p1_findings'], list):
        raise ValueError('critic p0_loopholes and p1_findings must be lists')
    for f_list, f_lbl in ((cr['p0_loopholes'], 'p0_loophole'), (cr['p1_findings'], 'p1_finding')):
        if len(f_list) > 24:
            raise ValueError('too many findings')
        for f_item in f_list:
            allowed = {'id', 'scope', 'summary'}
            if f_lbl == 'p0_loophole' and isinstance(f_item, dict) and 'evidence_ref' in f_item:
                allowed.add('evidence_ref')
                review_line(f_item['evidence_ref'], 'evidence_ref', 256)
            fields(f_item, allowed, f_lbl)
            review_token(f_item['id'])
            review_line(f_item['scope'], f'{f_lbl}.scope', 64)
            review_line(f_item['summary'], f'{f_lbl}.summary', CRITIC_TEXT_LIMIT if f_lbl == 'p0_loophole' else 480)
    if cr['verdict'] == 'APPROVE' and cr['p0_loopholes']:
        raise ValueError('critic_review cannot APPROVE while p0_loopholes is non-empty')
    if type(cr['macro_guards_verified']) is not bool:
        raise ValueError('critic.macro_guards_verified must be bool')
    review_line(cr['rationale'], 'critic.rationale', CRITIC_TEXT_LIMIT)
    for review in (ch, cr):
        review_strings(review.get('unconfirmed_items', []), 'unconfirmed_items', max_items=32)


def review_token(value: Any, limit: int = 48) -> str:
    """IDs and paths are exact references, never display strings."""
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > limit:
        raise ValueError('invalid review ID or evidence reference')
    return value


def validate_prior_issue_reviews(critic: dict[str, Any], prior_ids: list[str], current: dict[str, Any]) -> None:
    """Check identity and current references. The reviewer adjudicates what the evidence means."""
    replies = critic.get('prior_issue_reviews', [])
    if not isinstance(replies, list) or len(replies) != len(prior_ids):
        raise ValueError('prior_issue_reviews must answer every prior P0 once')
    remaining = {review_token(i) for i in prior_ids}
    now = {review_token(issue['id']) for issue in critic['p0_loopholes']}
    if len(now) != len(critic['p0_loopholes']):
        raise ValueError('duplicate critic P0 ID')
    for row in replies:
        fields(row, {'issue_id', 'disposition', 'reason', 'evidence_ref'}, 'prior_issue_reviews')
        issue = review_token(row['issue_id'])
        if issue not in remaining:
            raise ValueError('duplicate or unknown prior P0 ID')
        remaining.remove(issue)
        review_line(row['reason'], 'prior P0 reason', 600)
        disposition = row['disposition']
        if disposition not in ('resolved', 'unresolved', 'needs_human'):
            raise ValueError('invalid prior P0 disposition')
        if (disposition == 'resolved' and issue in now) or (disposition != 'resolved' and critic['verdict'] == 'APPROVE'):
            raise ValueError('contradictory prior P0 disposition')
        ref = review_token(row['evidence_ref'], 256)
        if disposition == 'resolved' and not resolve_reference(current, ref):
            raise ValueError('missing current evidence for prior P0')


def _validate_iteration(
    it: dict[str, Any],
    idx: int,
    policy: dict[str, Any],
    *,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    allowed_it = {
        'iteration', 'snapshot_sha256', 'planner_blueprint', 'feasibility_evidence',
        'walking_skeleton_evidence', 'challenger_review', 'critic_review',
    }
    if isinstance(it, dict) and 'oracle_audit_review' in it:
        allowed_it.add('oracle_audit_review')
    if isinstance(it, dict) and 'review_material' in it:
        allowed_it.add('review_material')
        saved = it['review_material']
        if not isinstance(saved, dict) or not isinstance(saved.get('measured', {}), dict):
            raise ValueError('invalid review display material')
    if isinstance(it, dict) and 'measured' in it:
        allowed_it.add('measured')
        fields(it['measured'], {'oracle_controls'}, 'measured')
        if not isinstance(it['measured']['oracle_controls'], dict):
            raise ValueError('invalid current Oracle controls')
    fields(it, allowed_it, f'iterations[{idx}]')
    if it['iteration'] != idx:
        raise ValueError(f'iterations[{idx}].iteration must equal {idx}')
    snap = hex_digest(it['snapshot_sha256'], f'iterations[{idx}].snapshot_sha256')
    _validate_planner_blueprint(it['planner_blueprint'], idx)
    fe_eval = validate_iteration_evidence(it, idx, snap, policy)
    _validate_reviews(it, idx, snap, plan=plan)
    if 'oracle_audit_review' in it:
        oa = it['oracle_audit_review']
        if not isinstance(oa, dict):
            raise ValueError(f'iterations[{idx}].oracle_audit_review must be an object')
        # RB1-08 / RB2-02 / RC2-02: Validate full oracle_audit_review matching schemas.py (PASS | FINDINGS)
        oa_allowed = {'adversarial_checks_summary', 'snapshot_sha256', 'model', 'verify_tree_sha256', 'verdict', 'findings', 'rationale'}
        for opt_oa in ('snapshot_sha256', 'adversarial_checks_summary'):
            if opt_oa in oa:
                oa_allowed.add(opt_oa)
        fields(oa, oa_allowed, f'iterations[{idx}].oracle_audit_review')
        review_line(oa['model'], f'iterations[{idx}].oracle_audit_review.model', 120)
        hex_digest(oa['verify_tree_sha256'], f'iterations[{idx}].oracle_audit_review.verify_tree_sha256')
        if 'snapshot_sha256' in oa:
            if hex_digest(oa['snapshot_sha256'], f'iterations[{idx}].oracle_audit_review.snapshot_sha256') != snap:
                raise ValueError(f'iterations[{idx}].oracle_audit_review snapshot_sha256 mismatch')
        if oa['verdict'] not in ('PASS', 'FINDINGS'):
            raise ValueError(f'iterations[{idx}].oracle_audit_review.verdict must be PASS or FINDINGS')
        if not isinstance(oa['findings'], list) or len(oa['findings']) > 24:
            raise ValueError(f'iterations[{idx}].oracle_audit_review.findings must be a list')
        if 'adversarial_checks_summary' in oa:
            raw_acs = oa['adversarial_checks_summary']
            if not isinstance(raw_acs, str) or not (1 <= len(raw_acs.strip()) <= 600):
                raise ValueError(
                    f'iterations[{idx}].oracle_audit_review.adversarial_checks_summary must be 1..600 chars'
                )
            review_line(raw_acs, f'iterations[{idx}].oracle_audit_review.adversarial_checks_summary', 600)
        review_line(oa['rationale'], f'iterations[{idx}].oracle_audit_review.rationale', 600)
        for finding in oa['findings']:
            fields(finding, {'id', 'severity', 'target_file', 'loophole', 'required_bad_fixture'}, 'oracle finding')
            review_token(finding['id'])
            if finding['severity'] not in ('P0', 'P1', 'P2'):
                raise ValueError('invalid Oracle severity')
            review_line(finding['target_file'], 'target', 220)
            review_line(finding['loophole'], 'loophole', 480)
            review_line(finding['required_bad_fixture'], 'fixture', 480)
        if oa['verdict'] == 'PASS' and any(
            isinstance(f, dict) and f.get('severity') in ('P0', 'P1') for f in oa['findings']
        ):
            raise ValueError(f'iterations[{idx}].oracle_audit_review cannot PASS with P0/P1 findings')
    return fe_eval


def _classify_drift(
    risks: RiskTiers,
    ralplan: dict[str, Any],
    expected_intent_sha256: str | None,
    expected_interview_policy_sha256: str | None,
    expected_snapshot_sha256: str | None,
) -> None:
    """The record must describe the current intent, interview policy and committed governance/verify files."""
    hard_blockers = risks['hard_blockers']
    intent_sha, last_snap = ralplan['intent_sha256'], ralplan['iterations'][-1]['snapshot_sha256']
    if expected_intent_sha256 is not None:
        if hex_digest(expected_intent_sha256, 'expected_intent_sha256') != intent_sha:
            hard_blockers.append({
                'code': 'BLK-INTENT-DRIFT',
                'scope': 'Top',
                'category': 'Intent Spec Drift',
                'summary': 'Ralplan が参照する IntentSpec ハッシュと現在の要求仕様書が不一致です。',
                'resolution': '最新の要求仕様書に対して Ralplan 合意・検証を再実行してください（免除不可）。',
            })

    if expected_interview_policy_sha256 is not None and 'interview_policy_sha256' in ralplan:
        if ralplan['interview_policy_sha256'] != expected_interview_policy_sha256:
            hard_blockers.append({
                'code': 'BLK-INTERVIEW-POLICY-DRIFT',
                'scope': 'Top',
                'category': 'Interview Policy Drift',
                'summary': 'Ralplan の interview_policy_sha256 と現在の IntentSpec インタビュー閾値ポリシーが不一致です。',
                'resolution': '同一の interview_policy のもとで Ralplan を再検証してください（免除不可）。',
            })

    if expected_snapshot_sha256 is not None:
        if hex_digest(expected_snapshot_sha256, 'expected_snapshot_sha256') != last_snap:
            hard_blockers.append({
                'code': 'BLK-SNAP-DRIFT',
                'scope': 'Top',
                'category': 'Governance / Testbench Drift',
                'summary': 'Ralplan 完了後に governance/* または verify/* が変更されており証跡と一致しません。',
                'resolution': '現在のコミットスナップショットに対して Feasibility・Walking Skeleton・独立監査を再実行してください。',
            })

    # A-2 (K-23) + RB1-08: Bind oracle_audit_review.verify_tree_sha256 fail-closed to walking_skeleton_evidence.oracle_tree_sha256.
    last_it = ralplan['iterations'][-1]
    oa = last_it.get('oracle_audit_review')
    if isinstance(oa, dict):
        ws_oracle_sha = str((last_it.get('walking_skeleton_evidence') or {}).get('oracle_tree_sha256') or '')
        oa_sha = str(oa.get('verify_tree_sha256') or '')
        if not ws_oracle_sha or oa_sha != ws_oracle_sha:
            hard_blockers.append({
                'code': 'BLK-ORACLE-AUDIT-DRIFT',
                'scope': 'verify/',
                'category': 'Stale Oracle Audit (A-2)',
                'summary': 'Oracle 監査後の verify/ ツリー変更または oracle_tree_sha256 欠落を検出しました。',
                'resolution': '変更後の verify/ に対して Oracle 監査を再実行してください（免除不可）。',
            })


def _classify_pre_mortem(
    risks: RiskTiers,
    bp: dict[str, Any],
    ws: dict[str, Any],
    plan: dict[str, Any] | None,
    prior_guards: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Plots, pre-mortem mitigations and prior-epoch guards must resolve to executable checks."""
    hard_blockers, pending_checks = risks['hard_blockers'], risks['pending_checks']
    if not bp['plot_plan']:
        pending_checks.append({
            'code': 'PND-PLOT-PLAN',
            'scope': 'Verification',
            'category': 'Missing Signoff Plot Plan',
            'summary': 'HG2 で提出を義務付ける決定論的グラフ定義（Signoff Plot Plan）が空です。',
            'resolution': '主要特性（周波数応答・過渡応答・ばらつき等）のプロット定義を凍結計画に含めてください。',
        })

    pms = bp['pre_mortem']
    pre_mortem_bindings: list[dict[str, Any]] = []
    for pm in pms:
        ok, detail = verify_pre_mortem_binding(
            pm,
            plan=plan,
            plot_plan=bp['plot_plan'],
            planned_coverage=bp['planned_coverage'],
            skeleton_evidence=ws,
        )
        pre_mortem_bindings.append({
            'id': pm['id'],
            'category': pm['category'],
            'scenario': pm['scenario'],
            'impact': pm['impact'],
            'mitigation_summary': pm['mitigation_summary'],
            'bound': ok,
            'binding_target': detail,
            'promoted_from_guard_id': _opt_line(pm.get('promoted_from_guard_id'), 64),
        })
        if not ok:
            pending_checks.append({
                'code': f'PND-PM-{pm["id"]}',
                'scope': 'Verification',
                'category': 'Unbound Pre-Mortem Mitigation',
                'summary': f'Pre-Mortem {pm["id"]} ({pm["scenario"][:80]}) の対策が凍結テストベンチへ機械束縛されていません ({detail})。',
                'resolution': '作文のみの対策を禁止します。plan.json の required_checks / corners / plot_plan / dut_equivalence へ紐付けてください。',
            })

    # 4. Macro Loop Prior Guards Continuity (Epoch N -> Epoch N+1)
    if isinstance(prior_guards, dict):
        promoted = prior_guards.get('promoted_assertions') or []
        bound_guard_ids = {
            row['promoted_from_guard_id']
            for row in pre_mortem_bindings
            if row['bound'] and row['promoted_from_guard_id']
        }
        for idx_g, pa in enumerate(promoted, 1):
            gid = _opt_line(pa.get('id') or f'GUARD-{idx_g}', 64)
            if gid and gid not in bound_guard_ids:
                hard_blockers.append({
                    'code': f'BLK-MACRO-{gid[:16]}',
                    'scope': _opt_line(pa.get('scope') or 'Top', 48),
                    'category': 'Dropped Prior-Epoch Guard',
                    'summary': f'前 Epoch で抽出された失敗防止ガード ({gid}: {_opt_line(pa.get("assertion"), 100)}) が新テスト計画に束縛されていません。',
                    'resolution': '前 Epoch の失敗条件を新テストベンチに組み込み pre_mortem.promoted_from_guard_id で束縛してください。',
                })
    return pre_mortem_bindings


def _classify_reviews(
    risks: RiskTiers,
    last: dict[str, Any],
    ep: int,
    models: dict[str, str] | None,
    prior_guards: dict[str, Any] | None,
) -> None:
    """Role independence remains mandatory for every completed ballot."""
    hard_blockers, advisories = risks['hard_blockers'], risks['advisories']
    cr = last['critic_review']
    critic_vendor = _resolve_vendor(cr['model'])
    if models is not None:
        if isinstance(models, dict):
            expected = models.get('prism-challenger') or models.get('prism-architect')
            def same(actual, assigned):
                return actual == assigned or (':' not in str(assigned) and actual == f'{assigned}:high')
            if (not same(last['challenger_review']['model'], expected)
                    or not same(cr['model'], models.get('prism-reviewer'))
                    or ('oracle_audit_review' in last and not same(last['oracle_audit_review']['model'], models.get('prism-reviewer')))):
                hard_blockers.append(dict(code='BLK-MODEL-ROLES', scope='PeerReview', category='Role binding',
                                          summary='監査票のモデルが設定と異なります。', resolution='設定済みの役割で再審議してください。'))
        # RA-03: Never skip independent_reviewer() when a role omits `:thinking`; validate all roles unconditionally.
        norm_models = {
            k: (str(v) if ':' in str(v) else f'{v}:high')
            for k, v in models.items()
        } if isinstance(models, dict) else {}
        try:
            independent_reviewer(norm_models)
        except ValueError as exc:
            hard_blockers.append({
                'code': 'BLK-MODEL-ROLES',
                'scope': 'Governance',
                'category': 'Cross-Vendor Role Violation',
                'summary': f'ロール別モデル設定が異種ベンダー独立監査規約を満たしていません ({exc})。',
                'resolution': 'Architect / Builder とは異なるモデルベンダーを Reviewer / Critic に割り当ててください。',
            })
        arch_v = _resolve_vendor(str(models.get('prism-architect') or '')) if isinstance(models, dict) else None
        bld_v = _resolve_vendor(str(models.get('prism-builder') or '')) if isinstance(models, dict) else None
        if not critic_vendor or critic_vendor in (arch_v, bld_v):
            hard_blockers.append({
                'code': 'BLK-CRITIC-VENDOR',
                'scope': 'PeerReview',
                'category': 'Same-Vendor Critic Blocked',
                'summary': f'独立監査（Critic: {cr["model"]}）が設計担当と同一または不明ベンダーです。',
                'resolution': 'Architect / Builder と異なるベンダーのモデルで敵対的仕様・テスト監査を実行してください（免除不可）。',
            })
    elif critic_vendor is None:
        hard_blockers.append({
            'code': 'BLK-CRITIC-VENDOR',
            'scope': 'PeerReview',
            'category': 'Unrecognized Critic Vendor',
            'summary': f'独立監査モデル ({cr["model"]}) のベンダーを特定できません。',
            'resolution': '検証可能な既知プロバイダ／モデルファミリを指定してください。',
        })

    for p1 in cr['p1_findings']:
        advisories.append({
            'code': p1['id'],
            'scope': p1['scope'],
            'category': 'Peer Review Advisory',
            'summary': p1['summary'],
        })
    # RB1-08: When oracle_audit_review is present, enforce cross-vendor model independence too.
    oa = last.get('oracle_audit_review')
    if isinstance(oa, dict):
        oa_vendor = _resolve_vendor(str(oa.get('model') or ''))
        if models is not None:
            arch_v = _resolve_vendor(str(models.get('prism-architect') or ''))
            bld_v = _resolve_vendor(str(models.get('prism-builder') or ''))
            if not oa_vendor or oa_vendor in (arch_v, bld_v):
                hard_blockers.append({
                    'code': 'BLK-ORACLE-AUDIT-VENDOR',
                    'scope': 'verify/',
                    'category': 'Same-Vendor Oracle Audit Blocked',
                    'summary': f'Oracle 監査 ({oa.get("model")}) が設計担当と同一または不明ベンダーです。',
                    'resolution': 'Architect / Builder と異なるベンダーのモデルで Oracle 監査を実行してください。',
                })
        elif oa_vendor is None:
            hard_blockers.append({
                'code': 'BLK-ORACLE-AUDIT-VENDOR',
                'scope': 'verify/',
                'category': 'Unrecognized Oracle Audit Vendor',
                'summary': f'Oracle 監査モデル ({oa.get("model")}) のベンダーを特定できません。',
                'resolution': '検証可能な既知プロバイダ／モデルファミリを指定してください。',
            })


def _classify_assumptions(risks: RiskTiers, bp: dict[str, Any]) -> None:
    waivable_risks = risks['waivable_risks']
    for asm in bp['assumptions_and_exclusions']:
        if asm['accepted_at_hg1']:
            waivable_risks.append({
                'code': asm['id'],
                'scope': asm['scope'],
                'category': 'Accepted Boundary / Exclusion',
                'summary': asm['summary'],
                'impact': (
                    '個別ブロック検証で再確認予定'
                    if asm['must_verify_in_work']
                    else '本テープアウトのモデル化対象外（人間が境界前提として受容）'
                ),
            })


def validate_ralplan_record(
    ralplan: dict[str, Any],
    *,
    plan: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    expected_intent_sha256: str | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict[str, Any] | None = None,
    epoch_handoff: dict[str, Any] | None = None,
    prior_files: dict[str, bytes] | None = None,
    current_files: dict[str, bytes] | None = None,
    prior_dag_nodes: tuple[Any, ...] | None = None,
    current_dag_nodes: tuple[Any, ...] | None = None,
    min_reserve_permille: int | None = None,
    expected_interview_policy_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate Stage-2 Ralplan consensus record (`prism.ralplan/v2`) and classify 4-tier risks."""
    _validate_header(ralplan)
    policy = resolve_reserve_policy(budget, min_reserve_permille)
    if 'min_reserve_permille' in ralplan:
        rec_res = _safe_int(ralplan['min_reserve_permille'], 'ralplan.min_reserve_permille', 0, 500)
        if rec_res < policy['min_reserve_permille']:
            raise ValueError(
                f'ralplan.min_reserve_permille ({rec_res}) is lower than enforced reserve policy '
                f'({policy["min_reserve_permille"]})'
            )
    if 'reserve_policy' in ralplan:
        if ralplan['reserve_policy'] != policy:
            raise ValueError('ralplan.reserve_policy does not match enforced frozen governance/budget.yaml policy')

    commit_sha(ralplan['commit_sha'])
    _clean_line(ralplan['project'], 'ralplan.project', 120)
    ep = _safe_int(ralplan['epoch'], 'ralplan.epoch', 1, 10_000)
    hex_digest(ralplan['intent_sha256'], 'ralplan.intent_sha256')
    max_iters = _safe_int(ralplan['max_iterations'], 'ralplan.max_iterations', 1, 50)
    status = ralplan['status']
    if status not in RALPLAN_STATUSES:
        raise ValueError(f'invalid ralplan.status: {status!r}')

    iters = ralplan['iterations']
    if not isinstance(iters, list) or not (1 <= len(iters) <= max_iters):
        raise ValueError(f'ralplan.iterations must have 1..{max_iters} entries')

    fe_eval: dict[str, Any] = {}
    pending = ralplan.get('prior_issue_ids', [])
    if not isinstance(pending, list) or len(pending) > 24:
        raise ValueError('invalid handoff P0 IDs')
    pending = [review_token(x) for x in pending]
    if len(set(pending)) != len(pending):
        raise ValueError('duplicate handoff P0 ID')
    mode = ralplan['reconsideration']
    oracle = ralplan['oracle_audit_requested']
    if type(oracle) is not bool or _safe_int(ralplan['selected_iteration'], 'selected_iteration', 1, 2) != len(iters):
        raise ValueError('invalid selected iteration or Oracle audit requirement')
    if mode not in ('not_needed', 'not_run', 'response_only', 'completed', 'interrupted') or (
        (mode == 'completed') != (len(iters) == 2) or (mode == 'interrupted') != ('interruption' in ralplan)
    ):
        raise ValueError('inconsistent reconsideration')
    if mode == 'interrupted':
        part = ralplan['interruption']
        keys = {'reason', 'iteration', 'snapshot_sha256'}
        if isinstance(part, dict) and 'challenger_review' in part:
            keys.add('challenger_review')
        if isinstance(part, dict) and 'planner_blueprint' in part:
            keys.add('planner_blueprint')
            _validate_planner_blueprint(part['planner_blueprint'], 2)
        fields(part, keys, 'interruption')
        if (part['reason'] not in ('model_timeout', 'model_quota', 'model_transport')
                or part['iteration'] != 2 or part['snapshot_sha256'] != iters[0]['snapshot_sha256']):
            raise ValueError('unbound or unsafe interrupted review')
        if 'challenger_review' in part:
            if part['challenger_review'].get('model') != iters[0]['challenger_review'].get('model'):
                raise ValueError('interrupted Challenger model changed')
            _validate_reviews(
                {**iters[0], 'challenger_review': part['challenger_review']},
                2,
                part['snapshot_sha256'],
                plan=plan,
            )
    held = False
    for idx, it in enumerate(iters, 1):
        fe_eval = _validate_iteration(it, idx, policy, plan=plan)
        critic = it['critic_review']
        if ('oracle_audit_review' in it) != oracle:
            raise ValueError('Oracle audit request and completed ballots differ')
        if idx > 1 and any(it.get(k) != iters[0].get(k) for k in (
                'snapshot_sha256', 'walking_skeleton_evidence', 'feasibility_evidence', 'measured')):
            raise ValueError('measurements changed during reconsideration')
        if idx > 1 and it.get('oracle_audit_review') != iters[0].get('oracle_audit_review'):
            raise ValueError('unchanged Oracle inputs require the original audit')
        if held:
            raise ValueError('prior P0 requires human review after one reconsideration')
        validate_prior_issue_reviews(critic, pending, it)
        held = any(row['disposition'] != 'resolved' for row in critic.get('prior_issue_reviews', []))
        pending = [issue['id'] for issue in critic['p0_loopholes']]

    last = iters[-1]
    bp, ws = last['planner_blueprint'], last['walking_skeleton_evidence']
    if plan and 'design_contract' in plan:
        from .design_contract import require_control_runs, verify_g1
        from .work_contract import validate_l1_measurement
        measured = ws.get('g1_measurement')
        if (not isinstance(measured, dict) or validate_l1_measurement(measured) != ws['l1_measurement_sha256']
                or measured['blockers'] or ws['plan_sha256'] != digest(plan)):
            raise ValueError('unbound G1 functional/environment measurements')
        verify_g1(plan, measured)
        require_control_runs(plan, ws)
    risks: RiskTiers = {'hard_blockers': [], 'pending_checks': [], 'waivable_risks': [], 'advisories': []}
    _classify_drift(
        risks, ralplan, expected_intent_sha256, expected_interview_policy_sha256, expected_snapshot_sha256,
    )
    dag = (plan or {}).get('dag') or {}
    required = dag.get('work_nodes')
    if required:
        executed = ws['executed_works']
        allowed = ('Pass', 'Pending') if ws.get('oracle_controls_passed') is True else ('Pass',)
        if sorted(executed) != sorted(required) or ws.get('budget_check_verdict') not in allowed:
            ws = {**ws, 'dag_dry_run_passed': False}
    classify_mechanical_risks(
        risks, fe_report=last['feasibility_evidence']['report'], fe_eval=fe_eval, ws=ws, policy=policy, budget=budget,
    )
    if isinstance(plan, dict) and 'epoch' in plan and plan['epoch'] != ep:
        raise ValueError('ralplan.epoch must match the committed plan epoch')
    if ep > 1:
        promoted = prior_guards.get('promoted_assertions') if isinstance(prior_guards, dict) else None
        # Only an explicitly supplied complete compiled set may stand for an empty set.
        valid = (isinstance(prior_guards, dict) and isinstance(promoted, list)
                 and isinstance(prior_guards.get('proven_infeasibilities'), list)
                 and all(isinstance(row, dict) and isinstance(row.get('id'), str)
                         and 0 < len(row['id']) <= 64 and row['id'].strip() == row['id']
                         and isinstance(row.get('assertion'), str) and row['assertion'].strip() for row in promoted)
                 and len({row['id'] for row in promoted}) == len(promoted))
        if not valid and epoch_handoff is None:
            prior_guards = None
            risks['pending_checks'].append({
                'code': 'PND-MACRO-SOURCE', 'scope': 'PeerReview', 'category': 'Prior-Epoch Guard Set Unknown',
                'summary': '前 Epoch の引継ぎ対象が未確認です。空集合とは判定できません。',
                'resolution': '前 Epoch から取得した完全な macro_compiled_guards.json を --prior-guards に指定するか、prism epoch-transition の --epoch-handoff を指定してください。',
            })
    epoch_lineage_result = None
    epoch_comparison = None
    if hold := chip_epoch_hold(ep, plan):
        risks['pending_checks'].append(hold)
    elif ep == 2:
        from .chip_epoch import summarize_cross_epoch_contract_diff, validate_epoch_lineage
        epoch_lineage_result = validate_epoch_lineage(
            plan,
            handoff=epoch_handoff,
            current_files=current_files,
            prior_files=prior_files,
            prior_dag_nodes=prior_dag_nodes,
            current_dag_nodes=current_dag_nodes,
        )
        risks['pending_checks'].extend(epoch_lineage_result['pending_checks'])
        risks['advisories'].extend(epoch_lineage_result['advisories'])
        if prior_files is not None and current_files is not None:
            epoch_comparison = summarize_cross_epoch_contract_diff(prior_files, current_files)
            if epoch_comparison['pdk_changed']:
                risks['advisories'].append({
                    'code': 'ADV-EPOCH-PDK-CHANGED',
                    'scope': 'Verification',
                    'category': 'PDK Changed Across Epochs (E2-16)',
                    'summary': '前世代から PDK が変更されています。旧測定結果は参考情報のみとし、単純な改善比較はできません。',
                })
            elif epoch_comparison['has_relaxations']:
                risks['advisories'].append({
                    'code': 'ADV-EPOCH-CONTRACT-RELAXED',
                    'scope': 'Verification',
                    'category': 'Contract Relaxations Across Epochs (E2-08)',
                    'summary': f'前世代から仕様緩和または要確認変更が {len(epoch_comparison["relaxations"])} 件検出されました。HG1 審査書で必ず確認してください。',
                })
    pre_mortem_bindings = _classify_pre_mortem(risks, bp, ws, plan, prior_guards)
    if fe_eval['feasible']:
        for reviewed in iters:
            _classify_reviews(risks, reviewed, ep, models, prior_guards)
    macro = bool(ep > 1 and prior_guards and prior_guards.get('promoted_assertions'))
    closures, notes = closure_items(iters, plan, ralplan.get('interruption', {}))
    if plan and 'design_contract' in plan:
        # Reviewer proposals remain visible. Only explicit frozen obligations are binding.
        notes.extend(closures)
        from .obligations import contract_items
        closures = contract_items(plan['design_contract'])
        all_obl_warns = unlinked_obligation_warnings(plan)
        obl_warns = [w for w in all_obl_warns if w['code'] in ('obligation_missing_requirement_id', 'obligation_conflicting_linkage')]
        if obl_warns:
            sample = ', '.join(w['obligation_id'] for w in obl_warns[:5])
            risks['advisories'].append({
                'code': 'ADV-UNLINKED-OBLIGATION',
                'scope': 'Verification',
                'category': 'Unlinked Numeric Obligation (P0-1)',
                'summary': (
                    f'requirement_id または非数値根拠が未設定・競合している義務が {len(obl_warns)} 件あります ({sample})。'
                    'v2 契約では必須です。'
                ),
            })
        nn_on_num = [w for w in all_obl_warns if w['code'] == 'obligation_non_numeric_on_numeric_check']
        if nn_on_num:
            sample_nn = ', '.join(w['obligation_id'] for w in nn_on_num[:5])
            risks['advisories'].append({
                'code': 'ADV-NON-NUMERIC-ON-NUMERIC-CHECK',
                'scope': 'Verification',
                'category': 'Non-Numeric Obligation Sharing Numeric Check (P0-1)',
                'summary': (
                    f'数値要求と同じ check に非数値義務が {len(nn_on_num)} 件宣言されています ({sample_nn})。'
                    '数値検査の迂回がないか確認してください。'
                ),
            })
    controls = last.get('measured', {}).get('oracle_controls', {})
    negative_rows = negative_coverage(plan, controls)
    dissent = review_dissent(ralplan, macro, negative_rows if plan and 'measured' in last else None)
    if plan:
        available = gates(plan)
        for coverage in bp['planned_coverage']:
            if coverage['work'] != 'Top' and coverage['work'] not in available:
                raise ValueError('unknown planned coverage node')
    _classify_assumptions(risks, bp)
    owners = owner_assumptions(ralplan)

    hard_blockers, pending_checks = risks['hard_blockers'], risks['pending_checks']
    if status != 'REVIEW_COMPLETE' and not hard_blockers and not pending_checks:
        pending_checks.append({
            'code': 'PND-RALPLAN-STATUS',
            'scope': 'Governance',
            'category': 'Consensus Incomplete',
            'summary': f'Ralplan ステータスが REVIEW_COMPLETE に到達していません ({status})。',
            'resolution': '独立監査を完了させステータスを REVIEW_COMPLETE に確定してください。',
        })

    out = {
        'ralplan_sha256': digest(ralplan),
        'epoch': ep,
        'status': status,
        'iterations_run': len(iters),
        'review_dissent': dissent,
        **({'owner_assumptions': owners} if owners else {}),
        'selected_iteration': len(iters),
        'reconsideration': mode,
        'oracle_audit_requested': oracle,
        'hg2_closure_items': closures,
        'unconfirmed_items': notes,
        'negative_coverage': negative_rows,
        'max_iterations': max_iters,
        'snapshot_sha256': last['snapshot_sha256'],
        'min_reserve_permille': policy['min_reserve_permille'],
        'reserve_policy': policy,
        'interview_skipped': bool(ralplan.get('interview_skipped')),
        'feasibility': fe_eval,
        'pre_mortem_bindings': pre_mortem_bindings,
        **({'epoch_lineage_result': epoch_lineage_result} if epoch_lineage_result is not None else {}),
        **({'epoch_comparison': epoch_comparison} if epoch_comparison is not None else {}),
        **risks,
        'consensus_ready': not hard_blockers and not pending_checks,
    }
    canonical(out)
    return out
