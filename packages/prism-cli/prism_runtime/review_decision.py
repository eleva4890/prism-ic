"""Presentation of existing gate results. No action or requirement is inferred from notes."""

from .i18n import tr
from .review_prose import table, text


def preparation_view(s, m):
    """Show pre-freeze choices without editing the SSOT or historical ballots."""
    if 'freeze_allowed' not in s or not m.get('commit_sha'):
        return s
    reason = tr('contract.prepare')
    if 'design_contract' in m:
        from prism_core.design_contract import distribution_anchor
        try:
            distribution_anchor({'design_contract': m['design_contract']})
        except (ValueError, TypeError, AttributeError, KeyError):
            reason = tr('review.distribution_missing')
        else:
            return s
    choices = dict(s['allowed_actions'])
    if 'APPROVE_SPEC_FREEZE' in choices:
        choices['APPROVE_SPEC_FREEZE'] = dict(choices['APPROVE_SPEC_FREEZE'], available=False,
                                              reason=reason)
    return dict(s, freeze_allowed=False, allowed_actions=choices, preparation_only=True,
                headline_reason=reason.replace('**', '') if s['freeze_allowed'] else s.get('headline_reason') or reason)


def action_labels():
    return {
        'APPROVE_SPEC_FREEZE': (
            tr('gate.freeze.approve'),
            tr('gate.freeze_the_specifications_verification_plan_and'),
        ),
        'REJECT_TO_RALPLAN': (
            tr('gate.return_the_plan_for_revision'),
            tr('gate.revisit_the_architecture_verification_methods_and'),
        ),
        'REOPEN_INTERVIEW': (
            tr('gate.reopen_the_interview'),
            tr('gate.reconsider_the_design_goals_and_priorities'),
        ),
        'ABORT_PROJECT': (tr('gate.abort_the_project'), tr('gate.end_this_project')),
        'APPROVE_TAPEOUT': (tr('gate.tapeout.approve'), tr('gate.the_approver_checks_the_candidate_against')),
        'REJECT_TO_ITERATE': (tr('gate.make_a_local_fix_and_re'), tr('gate.verify_the_fix_and_all_affected')),
        'SCRAP_AND_REBUILD': (
            tr('gate.archive_the_candidate_and_start_a'),
            tr('gate.the_archived_candidate_cannot_go_directly'),
        ),
        'ECO_ROLLBACK_TO_HG1': (tr('gate.return_to_hg'), tr('gate.show_why_the_current_specification_cannot')),
    }


def actions(s, m, *, brief=False):
    rows = []
    for key, action in s['allowed_actions'].items():
        label, effect = action_labels().get(key, (action['label'], action.get('reason')))
        if key == 'ABORT_PROJECT' and 'layer0_ci' in m:
            label, effect = (
                tr('gate.hold'),
                tr('gate.this_corresponds_to_abort_in_the'),
            )
        if not action.get('available'):
            state = tr('gate.unavailable')
            effect = (
                action['reason'] if key == 'APPROVE_SPEC_FREEZE' and s.get('preparation_only')
                else tr('gate.all_mandatory_conditions_must_be_met')
                if key == 'APPROVE_SPEC_FREEZE'
                or (key == 'APPROVE_TAPEOUT' and (s.get('mechanical_blocker_count') or s['pending_checks']))
                else tr('review.unwaived_p1') + text(', '.join(m['layer1_reviewer']['unwaived_p1_ids']))
                if key == 'APPROVE_TAPEOUT' and m.get('layer1_reviewer', {}).get('unwaived_p1_ids')
                else tr('gate.overriding_the_independent_review_requires_a')
                if key == 'APPROVE_TAPEOUT' and m.get('escalation_state') == 'BLOCKED_REVIEWER'
                else tr('gate.the_conditions_for_reopening_the_specification')
                if key == 'ECO_ROLLBACK_TO_HG1'
                else action.get('reason') or tr('gate.unavailable_under_the_current_conditions')
            )
        elif action.get('requires_attempt_override'):
            state = tr('gate.additional_attempts_require_approval')
        elif key == 'APPROVE_SPEC_FREEZE' and s.get('waivable_risks'):
            state = tr('gate.confirm_the_scope_and_assumptions_explicitly')
        elif key == 'APPROVE_TAPEOUT' and m.get('required_waiver_ids'):
            state = tr('gate.individual_waivers_and_a_signature_are')
        elif key == 'ECO_ROLLBACK_TO_HG1':
            state = tr('gate.provide_a_counterexample_and_return_to')
        elif key in ('APPROVE_TAPEOUT', 'APPROVE_SPEC_FREEZE') and not (
            m.get('review_dissent_count') or m.get('owner_assumption_count')
        ):
            state = tr('gate.approver_signature_required')
        elif key == 'APPROVE_SPEC_FREEZE' and (m.get('review_dissent_count') or m.get('owner_assumption_count')):
            state = tr('gate.explicit_acceptance_of_objections_and_assumptions')
        else:
            state = tr('gate.available')
        if brief and key == 'ABORT_PROJECT' and 'layer0_ci' in m:
            label += tr('gate.recorded_as_abort')
            if action.get('available'):
                state += tr('gate.restart_eligibility_remains_open')
        rows.append((label, state, effect))
    if brief:
        return table(
            [tr('gate.options'), tr('gate.availability_and_approval_requirements')], [r[:2] for r in rows]
        )
    return table([tr('gate.options'), tr('gate.current_conditions'), tr('gate.effect_and_limitations')], rows)


def metric(name):
    return {
        'phase margin': tr('gate.phase_margin'),
        'maximum load': tr('gate.maximum_load'),
        'average idd': tr('gate.average_supply_current'),
        'average current': tr('gate.average_current'),
        '1pt error (3sigma)': tr('gate.single_point_error'),
    }.get(str(name).lower(), name)


def amount(value, unit):
    if value is None:
        return tr('gate.unconfirmed')
    if unit in ('deg', '°'):
        return f'{value}°'
    return f'{value} {unit or ""}'.strip()


def threshold(spec):
    return amount(spec['limit'], spec['unit']) + {
        'min': tr('gate.minimum_suffix'),
        'max': tr('gate.maximum_suffix'),
        'eq': tr('gate.exact_suffix'),
    }.get(spec['direction'], '')


def observed(p):
    spec = p['spec']
    corner = p['condition']
    if str(corner).lower() in ('ss', 'tt', 'ff', 'fs', 'sf'):
        corner = str(corner).upper()
    axis = {'Load (mA)': tr('gate.load_current')}.get(spec['x_axis'], spec['x_axis'])
    x = str(p['x']) + (' mA' if spec['x_axis'] == 'Load (mA)' else '')
    value = amount(p['worst'], spec['unit'])
    return tr('gate.observation', value=value, corner=corner, axis=axis, point=x)


def trial_budget(s):
    b = s['budget']
    used, cap = b.get('attempts_used'), b.get('attempts_max')
    parts = []
    if type(used) is int and type(cap) is int and cap > 0:
        parts.append(tr('gate.attempts_used', total=cap, used=used))
    if b.get('attempts_exhausted'):
        parts.append(tr('gate.additional_attempts_require_approval_label'))
    return ''.join(parts)


def _equal_number(a, b):
    from decimal import Decimal, InvalidOperation
    try:
        return Decimal(str(a)).is_finite() and Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return False


def results(s, m, measurements=None):
    from .review_links import execution_label
    from .review_measurements import margin_label
    rows = []
    for rid, row in (measurements or {}).items():
        p = row['worst']
        if not row['usable'] or not p:
            rows.append((rid, row['limit'], tr('gate.unconfirmed'), execution_label(row['status'])))
        elif not row['passed'] or (p['delta'] == 0 and row['rule']['direction'] in ('min', 'max', 'range')
                                  and 'mc' not in row['rule']):
            note = margin_label(row, p)
            if not row['complete']:
                note += ' · ' + tr('measure.partial')
            if p['delta'] < 0:
                note = tr('gate.failed') + ' · ' + note
            elif not row['passed']:
                note += ' · ' + tr('review.pending')
            rows.append((rid, row['limit'], tr('gate.at_corner', value=p['value'], corner=text(p['id'])), note))
    for p in m['layer0_ci'].get('review_evidence', {}).get('plots', []):
        spec = p['spec']
        if p['status'] != 'fail':
            continue
        margin = str(p['margin'])
        delta = amount(margin.removeprefix('-'), spec['unit'])
        gap = {'max': tr('gate.over_the_limit'), 'min': tr('gate.shortfall')}.get(
            spec['direction'], tr('gate.difference')
        )
        rows.append(
            (
                (tr('gate.required') if spec['required'] else tr('gate.reference_target'))
                + '　'
                + str(metric(spec['metric'])),
                threshold(spec),
                observed(p),
                delta + gap if margin.startswith('-') else tr('gate.outside_the_limit'),
            )
        )
    for r in s['evidence_graph']['tables']['specs']:
        if (
            r.get('claim_status') == 'Verified'
            and r.get('tier') == 'hard'
            and r.get('measured_str') is not None
            and _equal_number(r['measured_str'], r.get('limit_str'))
        ):
            rows.append(
                (
                    metric(r['name']),
                    amount(r['limit_str'], r['unit'])
                    + {'max': tr('gate.maximum_suffix'), 'min': tr('gate.minimum_suffix')}.get(
                        r.get('direction'), ''
                    ),
                    tr('gate.at_corner', value=amount(r['measured_str'], r['unit']), corner=text(r.get('corner'))),
                    tr('gate.at_the_limit'),
                )
            )
    for c in s.get('coverage', []):
        n, r = c.get('planned'), c.get('executed')
        is_mc = c.get('test') in ('Monte Carlo', 'MC')

        def unit_for(count):
            if is_mc:
                return tr('gate.run') if count == 1 else tr('gate.runs')
            return tr('gate.condition') if count == 1 else tr('gate.conditions')

        known = type(n) is int and type(r) is int and n > 0 and 0 <= r <= n
        ran = tr('gate.ran', count=r, unit=unit_for(r)) if type(r) is int else tr('gate.run_count_unknown')
        missing = (
            tr('gate.missing', count=n - r, unit=unit_for(n - r)) if known else tr('gate.untested_count_unknown')
        )
        valid, ok = c.get('valid'), c.get('passed')
        if known and r == 0:
            ran, missing = '0' + unit_for(0), tr('gate.none_run', count=n, unit=unit_for(n))
        if type(valid) is int and type(ok) is int and r:
            ran += tr('gate.valid_passed', valid=valid, passed=ok)
        for key, name in [('failed', tr('gate.failed')), ('invalid', tr('gate.invalid'))]:
            if c.get(key):
                missing += tr('gate.separator') + f'{name} {c[key]}'
        rows.append(
            (c['test'], f'{n:,}{unit_for(n)}' if type(n) is int else tr('gate.plan_size_unknown'), ran, missing)
        )
    if rows:
        yield table(
            [
                tr('gate.item'),
                tr('gate.requirement_or_plan'),
                tr('gate.observed_value_or_progress'),
                tr('gate.margin_or_untested_scope'),
            ],
            rows,
        )
        if s.get('coverage') and m['layer0_ci'].get('review_evidence', {}).get('plots'):
            yield tr('gate.test_counts_and_plotted_measurements_are')
        yield tr('gate.plots_and_test_results_measurement_records')
    if not rows and s['tapeout_allowed'] and m['layer0_ci'].get('must_checks'):
        yield table(
            [
                tr('gate.scope'),
                tr('gate.mandatory_check'),
                tr('gate.requirement'),
                tr('gate.worst_value_on_record'),
                tr('gate.recorded_conditions'),
            ],
            [
                (
                    c['contract_id'],
                    metric(c['metric']),
                    c['must_limit'],
                    c['worst_measured'],
                    c.get('worst_corner'),
                )
                for c in m['layer0_ci']['must_checks']
            ],
        )
        yield tr('gate.conditions_may_include_planned_or_default')
        yield tr('gate.check_results_measurement_records')
    for r in m['layer0_ci'].get('must_checks', []):
        if not r.get('passed'):
            yield (
                '* '
                + text(r.get('metric'))
                + tr('gate.limit')
                + text(r.get('must_limit'))
                + tr('gate.recorded')
                + text(r.get('worst_measured'))
                + tr('gate.period')
                + text(r.get('worst_corner'))
            )
    if s.get('dut_equivalence_ok') is not True:
        yield (
            tr('gate.the_circuits_do_not_match_across')
            if s.get('dut_equivalence_ok') is False
            else tr('gate.the_records_do_not_establish_whether')
        )


def kickoff(view, s, m):
    yield from kickoff_status(s)
    yield from kickoff_scope(view, s, m)


def kickoff_status(s):
    review = s.get('review_status', {})
    if review.get('mechanical') == 'passed':
        yield tr('gate.pre_design_checks_passed_circuit_performance')
    elif review.get('mechanical') == 'failed':
        yield tr('gate.mandatory_pre_design_checks_failed')
    else:
        yield tr('gate.completion_of_the_pre_design_checks')
    independent = (
        tr('gate.independent_review_completed')
        if review.get('independent') == 'complete'
        else tr('gate.completion_of_the_independent_review_is')
    )
    if review.get('recommendation') == 'dissent':
        independent += tr('gate.reviewers_object_to_starting_development_objections')
    yield independent


def kickoff_scope(view, s, m):
    review = s.get('review_status', {})
    oracle = {'not_requested': tr('gate.not_requested'), 'performed': tr('gate.completed')}.get(
        review.get('oracle'), tr('gate.completion_unconfirmed')
    )
    yield tr('gate.independent_verifier_audit') + oracle
    counts = []
    for tier, name in [('hard', tr('gate.mandatory_requirements')), ('target', tr('gate.design_targets'))]:
        specs = [r for r in view['trace'] if r['spec']['tier'] == tier]
        if specs:
            counts.append(
                tr(
                    'gate.mapping_count',
                    name=name,
                    total=len(specs),
                    mapped=sum((bool(r['registered']) for r in specs)),
                )
            )
    if counts:
        yield tr('gate.requirements_mapped_to_checks') + tr('gate.separator').join(counts) + tr('gate.period')
    a, b = m['review_dissent_count'], m.get('owner_assumption_count', 0)
    if a + b:
        yield tr('gate.acceptance_scope', objections=a, assumptions=b, total=a + b)
    unresolved = [r for r in s.get('review_dissent', []) if r.get('state') != 'resolved']
    if unresolved and all((r.get('planner_response') or {}).get('response') == 'unresolved' for r in unresolved):
        yield tr('gate.the_design_team_reports_all_open', count=len(unresolved))
    if s.get('waivable_risks'):
        yield tr('gate.additional_assumptions_and_exclusions_to_confirm')
        yield tr('gate.these_items_are_outside_the_combined')
        yield table(
            [tr('gate.item'), tr('gate.what_to_confirm'), tr('gate.at_approval')],
            [(r.get('code') or r.get('id'), r.get('summary'), r.get('impact')) for r in s['waivable_risks']],
        )
    if view['diff'] and view['diff']['rows']:
        rows = view['diff']['rows']
        scope = tr('gate.relaxed_conditions_have_separate_permissions_these', count=len(rows))
        notes = view.get('condition_notes', {})
        perms = {text(notes.get(r['id'], {}).get('permission')) for r in rows}
        if len(perms) == 1 and all(notes.get(r['id'], {}).get('permission') for r in rows):
            yield scope + tr('gate.permission_to_review_changes_does_not') + tr('gate.permission_scope_editor_s_note') + perms.pop()
        else:
            yield scope + tr('gate.permission_to_review_changes_does_not')


def editorial_fields(note, ref=''):
    labels = {
        'decision_context': tr('gate.who_decides_what'),
        'applicability': tr('gate.scope_of_applicability'),
        'counterevidence': tr('gate.counterevidence_and_open_questions'),
        'reconsider_if': tr('gate.when_to_reconsider'),
    }
    entries = [(v, note[k]) for k, v in labels.items() if isinstance(note.get(k), str) and note[k].strip()]
    return table([tr('gate.editor_s_note') + ref, tr('gate.details')], entries) if entries else ''
