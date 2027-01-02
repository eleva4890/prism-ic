"""Single human-readable projection. Inputs here cannot modify either formal gate."""

from __future__ import annotations

from .i18n import tr, language
import json

from prism_core.canonical import digest
from prism_core.design_contract import summarize_verification_boundary

from .review_editorial import categories, diagram, limits, mapped, table, tasks, text
from .review_decision import (
    preparation_view,
    actions,
    amount,
    editorial_fields,
    kickoff_status,
    kickoff_scope,
    metric,
    observed,
    results,
    threshold,
    trial_budget,
)
from .review_links import context, execution_status, execution_label, difference_label
from .review_prose import review_with_appendix, condition_summary
from .review_measurements import contract_results, coverage_availability, coverage_counts, margin_label, manifest_layer, requirement_outcomes


def _joined(title, parts):
    return '\n\n'.join(x for x in [title, *parts] if x)


def _list(values):
    return tr('gate.separator').join(text(r) for r in values) if isinstance(values, list) else text(values)


def _figures(images, names):
    return '\n\n'.join(f'![{text(t)}](./visuals/{fn})' for fn, t in names if fn in images)


def _ratio(n, total):
    if type(n) is not int or type(total) is not int or total <= 0 or not 0 <= n <= total:
        return tr('review.not_computable')
    return f'{n:,} / {total:,}（{100 * n / total:.1f}%）'


def _trace_rows(view):
    hg1 = view['gate'] == 'HG1'
    yield tr('review.requirement_to_check_mapping') if hg1 else tr('review.from_frozen_requirements_to_results')
    if not view['trace']:
        yield tr('review.the_frozen_requirements_could_not_be')
        return
    rows = []
    for r in view['trace']:
        q = r['spec']
        results = []
        for res in r['results']:
            info = [res['key'], execution_label(res['status'])]
            if 'value' in res:
                info.extend(
                    [
                        res['value'],
                        res['condition'],
                        tr('review.limit') + text(res['limit']),
                        tr('review.margin_label') + text(res['margin']),
                        res['ci'] or tr('review.no_execution_reference'),
                    ]
                )
            for p in res.get('plots', []):
                info.append(tr('review.figure', index=p['index'], plot=p['id'], metric=p['metric'], status=p['status']))
                if p['worst'] is not None:
                    info.append(
                        tr('review.plot_worst_case_margin', worst=p['worst'], unit=p['unit'], condition=p['condition'], margin=p['margin'])
                    )
            results.append(' · '.join(map(str, info)))
        rule = {'max': '≤', 'min': '≥', 'eq': '='}.get(q['direction'], q['direction'])
        label = (tr('review.required') if q['tier'] == 'hard' else tr('review.target')) + '　' + q['id']
        missing = (
            (tr('review.mapped_implementation_results_unconfirmed') if r['registered'] else tr('review.check_mapping_unconfirmed')) if hg1 else tr('review.execution_link_unconfirmed')
        )
        rows.append(
            (
                label,
                q['parameter'] + ' ' + rule + ' ' + q['limit_text'] + ' ' + q['unit'],
                q.get('conditions'),
                ' ／ '.join(r['bindings']) or tr('review.unmapped'),
                ' ／ '.join(results) or missing,
            )
        )
    yield table([tr('review.tier_and_requirement_id'), tr('cli.conditions'), tr('review.scope_of_evaluation'), tr('review.contract_and_checks'), tr('review.records_and_open_questions')], rows)
    yield (
        tr('review.mapping_a_check_does_not_establish')
        if hg1
        else tr('review.these_results_cover_only_the_conditions')
    )


def _differences(view):
    lines = []
    changes = view['changes']
    if changes is None:
        lines.append(tr('review.no_previous_dossier_was_supplied_for'))
    elif not changes:
        lines.append(tr('review.no_change_in_comparable_records_missing'))
    else:
        lines.append(tr('review.changes_in_comparable_records_recheck_affected', count=len(changes)))
        if view['gate'] == 'HG2':
            lines.append(tr('review.differences_in_the_frozen_baseline_test'))
        lines.append(
            table(
                [tr('review.category'), tr('gate.scope'), tr('review.status'), tr('review.previous'), tr('review.current')],
                [(difference_label(c['group']), c['name'], difference_label(c['status']), c['before'], c['after']) for c in changes],
            )
        )
    lines.append(tr('review.only_recorded_pdk_model_simulator_and'))
    return lines


def _diff_table(view):
    d = view['diff']
    rows = d['rows'] if d else []
    comments = mapped(view, 'conditions', [r['id'] for r in rows])
    view['condition_notes'] = comments
    if not d:
        return ''
    items = []
    for r in rows:
        n = comments.get(r['id'], {})
        items.append(
            (
                r['id'],
                r['file'] + ' / ' + r['target'],
                r['kind'],
                r['before'],
                r['after'],
                n.get('reason'),
                n.get('impact'),
                n.get('permission'),
            )
        )
    return _joined(
        tr('review.conditions_relaxed_since_the_baseline'),
        [
            tr('review.baseline_candidate_changes_permission_notes_come', base=d['base'], head=d['head'], count=len(items)),
            table(['ID', tr('gate.scope'), tr('review.type'), tr('review.before'), tr('review.after'), tr('review.reason'), tr('review.impact'), tr('review.permission_scope_note')], items),
        ],
    )


def _issues(items, *, show_waiver: bool = False):
    groups: dict = {}
    for i in items:
        n = i['note']
        groups.setdefault(text(n.get('topic') or i['ref']), []).append(i)
    for title, entries in groups.items():
        yield '### ' + title
        rows: list[tuple] = []
        for i in entries:
            n, r = i['note'], i['record']
            answer = r.get('planner_response') or {}
            source = (tr('ui.assumptions') if i['role'] == '前提' else i['role']) + ' · ' + i['ref']
            if show_waiver:
                raw_wid = i['waiver_id'] if 'waiver_id' in i else (r.get('waiver_id') if isinstance(r, dict) else None)
                wid = raw_wid.strip() if isinstance(raw_wid, str) and raw_wid.strip() else None
                rows.append(
                    (
                        source,
                        text(wid) if wid else '—',
                        categories()[i['kind']] if i['active'] else tr('review.resolved'),
                        r.get('summary') or r.get('description'),
                        answer.get('explanation'),
                        r.get('evidence_ref'),
                        r.get('state') or r.get('severity') or r.get('selected_state'),
                    )
                )
            else:
                rows.append(
                    (
                        source + (' · ' + text(r['waiver_id']) if r.get('waiver_id') else ''),
                        categories()[i['kind']] if i['active'] else tr('review.resolved'),
                        r.get('summary') or r.get('description'),
                        answer.get('explanation'),
                        r.get('evidence_ref'),
                        r.get('state') or r.get('severity') or r.get('selected_state'),
                    )
                )
        reassessments = [(i['ref'], q.get('disposition'), q.get('reason'), q.get('evidence_ref'))
                         for i in entries if (q := i['record'].get('review_reply'))]
        if reassessments:
            yield table(['ID', tr('contract.state'), tr('review.reassessment'), tr('review.source_record')], reassessments)
        if comments_present := all(i['note'].get('concern') for i in entries):
            yield '<!-- ORIGINAL_ROWS_START -->'
        headers = (
            [tr('review.source_record'), 'Waiver', tr('review.suggested_assignment'), tr('review.original_objection_or_assumption'), tr('review.design_response'), tr('review.evidence_reference'), tr('review.recorded_status')]
            if show_waiver
            else [tr('review.source_record'), tr('review.suggested_assignment'), tr('review.original_objection_or_assumption'), tr('review.design_response'), tr('review.evidence_reference'), tr('review.recorded_status')]
        )
        yield table(headers, rows)
        if comments_present:
            yield '<!-- ORIGINAL_ROWS_END -->'
        comments = [
            (
                i['ref'],
                i['note'].get('concern'),
                i['note'].get('response'),
                i['note'].get('evidence'),
                i['note'].get('resolve'),
                i['note'].get('question'),
            )
            for i in entries
            if i['note']
        ]
        for entry in entries:
            yield editorial_fields(entry['note'], entry['ref'])
        if comments:
            yield tr('review.editorial_notes_unverified')
            yield table([tr('gate.scope'), tr('review.issue'), tr('review.response_details'), tr('review.evidence_and_next_steps'), tr('review.resolution_criteria'), tr('review.question_for_the_design_authority')], comments)


def _architecture(view, s, images):
    concept = diagram(view, images)
    lines = [
        concept,
        _figures(
            images,
            [
                ('hg1_block_diagram.svg', tr('review.design_team_diagram')),
                ('hg1_power.svg', tr('review.power_and_safety_boundaries')),
                ('hg1_floorplan.svg', tr('review.proposed_floorplan')),
            ],
        ),
    ]
    if not any(lines):
        lines.append(tr('review.no_circuit_diagram_supplied_task_dependencies'))
    lines.append(tr('review.the_diagram_illustrates_connectivity_see_the'))
    options = s.get('alternatives', [])
    notes = mapped(view, 'alternatives', [a['option_id'] for a in options])
    rows = []
    for a in options:
        n = notes.get(a['option_id'], {})
        rows.append(
            (
                a['option_id'],
                n.get('title') or a.get('title'),
                {'RULED_OUT': tr('review.rejected'), 'SELECTED': tr('review.selected'), 'CHOSEN': tr('review.selected'), 'PROPOSED': tr('review.proposed')}.get(
                    a.get('status'), a.get('status')
                ),
                n.get('performance') or a.get('key_metrics'),
                n.get('current'),
                n.get('area'),
                n.get('expansion'),
                n.get('cost'),
                n.get('reason') or _list(a.get('cons')),
                n.get('revisit'),
            )
        )
    lines += [
        tr('review.design_alternatives_design_team_assessment'),
        table(
            [tr('review.option'), tr('review.approach'), tr('review.selection'), tr('review.performance'), tr('review.current_draw'), tr('review.area'), tr('review.extensibility'), tr('review.verification_cost'), tr('review.rationale_and_constraints'), tr('review.when_to_revisit_the_choice')], rows
        ),
        tr('review.design_rationale_design_team')
        + text(view['notes'].get('rationale') or s.get('adr', {}).get('why_chosen') or tr('review.not_supplied')),
    ]
    return lines


def _plots(view, m, images):
    plots = m['layer0_ci'].get('review_evidence', {}).get('plots', [])
    notes = mapped(view, 'plots', [p['spec']['id'] for p in plots])
    lines = []
    for i, p in enumerate(plots, 1):
        spec = p['spec']
        n = notes.get(spec['id'], {})
        label = tr('review.required') if spec['required'] else tr('review.reference')
        lines.append(tr('review.plot_heading', index=i, tier=label, plot=text(spec['id']), title=text(metric(spec['title']))))
        if p['status'] == 'missing':
            lines.append(tr('review.required_plot_missing') if spec['required'] else tr('review.reference_plot_not_supplied'))
            continue
        lines.append(editorial_fields(n))
        fixed = f'hg2_plot_{i:03}.svg'
        lines += [
            tr('review.some_points_lie_outside_the_frozen') if p['outside'] else '',
            tr('review.measurement_records_both_plots_show_the')
            if fixed[:-4] + '_expanded.svg' in images
            else tr('review.measurement_records'),
            _figures(images, [(fixed[:-4] + '_expanded.svg', tr('review.expanded_axes_showing_all_measurements')), (fixed, tr('review.frozen_axes'))]),
            tr('review.off_scale_values_count_toward_the'),
            table(
                [tr('review.worst_point_observed'), tr('gate.requirement'), tr('review.margin'), tr('cli.conditions'), tr('review.off_scale'), tr('review.check')],
                [
                    (
                        amount(p['worst'], spec['unit']),
                        threshold(spec),
                        amount(p['margin'], spec['unit']),
                        f'{p["condition"]} / {spec["x_axis"]} = {p["x"]}',
                        tr('review.yes') if p['outside'] else tr('review.no'),
                        spec['node'] + '.' + spec['check'],
                    )
                ],
            ),
            table(
                [tr('review.observation'), tr('review.interpretation_note'), tr('review.hypothesis_unverified'), tr('review.proposed_next_experiment')],
                [
                    (
                        observed(p),
                        n.get('interpretation'),
                        n.get('hypothesis'),
                        n.get('experiment'),
                    )
                ],
            ),
        ]
    return lines or [tr('review.no_plots_could_be_matched_to')]


def _electrical(view):
    rows = []
    for rid, row in view.get('measurements', {}).items():
        p = row['worst']
        status = tr('review.passed') if row['passed'] else tr('review.pending')
        if not row['usable']:
            status = execution_label(row['status'])
        elif p and p['delta'] < 0:
            status = tr('gate.failed')
        if not row['complete'] and p:
            status += ' · ' + tr('measure.partial')
        condition = p['id'] + ' · ' + text(p['point']) if p else '—'
        rows.append((rid, row['limit'], p['value'] if p else '—', condition,
                     margin_label(row, p) if p else '—', _ratio(row['valid'], len(row['points'])), status))
    if rows:
        yield table([tr('contract.spec'), tr('gate.requirement'), tr('measure.observed'), tr('cli.conditions'),
                     tr('contract.margin'), tr('measure.valid'), tr('review.state')], rows)


def _coverage(s, view):
    rows = []
    for c in s.get('coverage', []):
        rows.append(
            (
                c.get('test'),
                _ratio(c.get('executed'), c.get('planned')),
                _ratio(c.get('valid'), c.get('planned')),
                _ratio(c.get('passed'), c.get('valid')),
                c.get('failed'),
                c.get('invalid'),
                {'PENDING': tr('review.pending'), 'PASS': tr('review.passed'), 'FAIL': tr('gate.failed')}.get(c.get('status'), c.get('status')),
                c.get('note') or '—',
            )
        )
    required = [r for r in view['trace'] if r['spec']['tier'] == 'hard']

    def linked(row):
        return bool(row['results']) and all(x.get('ci') for x in row['results'])

    matched = sum(linked(r) for r in required)
    passed = sum(linked(r) and all(x['status'] == '検査合格' for x in r['results']) for r in required)
    results = view.get('measurements')
    if results:
        counts = coverage_counts(results)
        rates = [_ratio(n, d) if available else tr('review.not_computable')
                 for (n, d), available in zip(counts, coverage_availability(results))]
        outcomes = list(requirement_outcomes(results))
        rates.append(_ratio(matched, len(required)) if required and any(linked(r) for r in required)
                     else tr('review.not_computable'))
        return [
            tr('review.verification_coverage'),
            table([tr('review.test'), tr('review.run_planned'), tr('review.valid_planned'), tr('review.passed_valid'), tr('gate.failed'), tr('gate.invalid'), tr('review.result'), tr('review.evidence_check')], rows),
            table([tr('measure.' + k) for k in ('run', 'valid', 'pass', 'trace')], [rates]),
            tr('measure.counts', **{k: outcomes.count(k) for k in ('ok', 'fail', 'pending', 'stale')})
            if rates[2] != tr('review.not_computable') else '',
            tr('review.before_reusing_results_check_the_test'),
        ]
    return [
        tr('review.verification_coverage'),
        table([tr('review.test'), tr('review.run_planned'), tr('review.valid_planned'), tr('review.passed_valid'), tr('gate.failed'), tr('gate.invalid'), tr('review.result'), tr('review.evidence_check')], rows),
        tr('review.records_by_mandatory_requirement'),
        table(
            [tr('review.all_checks_passed_mandatory_requirements'), tr('review.all_checks_documented_mandatory_requirements')],
            [
                (
                    _ratio(passed, len(required)) if matched == len(required) else tr('review.not_computable'),
                    _ratio(matched, len(required)) if required and any(r['results'] for r in required) else tr('review.not_computable'),
                )
            ],
        ),
        tr('review.pass_and_evidence_coverage_rates_cannot'),
        tr('review.before_reusing_results_check_the_test'),
    ]


def _chapters(view, s, m, items, images):
    graph = s['evidence_graph']
    hg1 = view['gate'] == 'HG1'
    if hg1:
        yield tr('review.architecture_and_rationale'), [*_architecture(view, s, images), *_differences(view)]
        yield (
            tr('review.feasibility_and_design_limits'),
            [tr('review.estimates_and_ideal_calculations_do_not'), limits(view, graph, images)],
        )
        yield (
            tr('review.specifications_and_verification'),
            [
                _figures(images, [('hg1_coverage.svg', tr('review.this_table_shows_check_assignments_circuit'))]),
                *_trace_rows(view),
                *(['### ' + tr('cli.summary'), table([tr('cli.parameter'),tr('gate.requirement'), tr('cli.conditions')], s['interview_confirmation'])] if s.get('interview_confirmation') else []),
                tr('review.signoff_plot_plan'),
                table(
                    [tr('review.plot'), tr('gate.scope'), tr('cli.conditions'), tr('review.tier')],
                    [
                        (
                            p['id'],
                            p['node'] + '.' + p['check'],
                            p['sweep_conditions'],
                            tr('review.required') if p['required'] else tr('review.reference'),
                        )
                        for p in (s.get('signoff_plot_plan') or {}).get('plots', [])
                    ],
                ),
                tr('review.design_team_suggestion') + _list([x.get('plot_id') for x in s.get('plot_plan', [])]),
                tr('review.agreed_exclusions') + _list(s.get('owner_exclusions', [])),
            ],
        )
        yield (
            tr('review.area_current_and_compute_budgets'),
            [
                _figures(images, [('hg1_budget_breakdown.svg', tr('review.area_and_current_allocation'))]),
                table(
                    [tr('gate.item'), tr('review.total_budget'), tr('review.estimate'), tr('review.margin'), tr('review.unit')],
                    [
                        (
                            a['axis'],
                            a.get('total_cap'),
                            a.get('estimated_used'),
                            a.get('reserve_amount'),
                            a.get('unit'),
                        )
                        for a in s.get('axis_reserves', [])
                    ],
                ),
            ],
        )
        yield (
            tr('review.search_plan_and_exit_criteria'),
            [
                _figures(images, [('hg1_dag_topology.svg', tr('review.work_sequence_only_arrows_do_not'))]),
                tr('review.workflow_and_decision_criteria_design_team'),
                table(
                    [tr('review.design_team'), tr('review.independent_review'), tr('review.stagnation_limit'), tr('review.post_pex_deviation_guidance')],
                    [
                        (
                            tr('review.architect_and_builder'),
                            s.get('reviewer_model'),
                            graph['meta']['budget'].get('stagnation_limit'),
                            graph['meta']['budget'].get('physical_impossibility_pct'),
                        )
                    ],
                ),
                tr('review.post_pex_deviation_and_consecutive_verifier'),
                tr('review.negative_control_coverage'),
                table(
                    [tr('gate.scope'), tr('review.defect_detected'), tr('review.detection_unconfirmed'), tr('review.insufficient_records')],
                    [
                        (r['work'], _list(r['failed']), _list(r['not_observed']), _list(r['unknown']))
                        for r in s.get('negative_coverage', [])
                    ],
                ),
            ],
        )
    else:
        yield (
            tr('review.schematic_layout_and_design_changes'),
            [
                _figures(images, [(name, title) for title, name in s.get('inspection_figures', [])])
                or tr('review.no_matched_design_drawings_were_supplied'),
                _list(s.get('inspection_notes', [])),
            ],
        )
        yield (
            tr('review.specifications_and_margins'),
            [
                table(
                    [tr('gate.scope'), tr('gate.item'), tr('review.requirements_and_targets'), tr('gate.requirement'), tr('review.worst_value'), tr('cli.conditions'), tr('review.margin'), tr('review.state')],
                    [
                        (
                            r.get('block'),
                            metric(r.get('name')),
                            {'hard': tr('review.required'), 'target': tr('review.target')}.get(r.get('tier'), r.get('tier')),
                            {'min': '≥', 'max': '≤', 'eq': '='}.get(r.get('direction'), str(r.get('direction')))
                            + ' '
                            + amount(r.get('limit_str'), r.get('unit')),
                            amount(r.get('measured_str'), r.get('unit')),
                            r.get('corner'),
                            r.get('margin_text'),
                            {
                                'Verified': tr('review.verified'),
                                'Falsified': tr('gate.failed'),
                                'Stale': tr('review.invalidated'),
                                'Unverified': tr('gate.unconfirmed'),
                            }.get(r.get('claim_status'), r.get('claim_status')),
                        )
                        for r in graph['tables']['specs']
                    ],
                ),
                tr('measure.plot_scope') if view.get('measurements') and
                m['layer0_ci'].get('review_evidence', {}).get('plots') else '',
                *_electrical(view),
                _figures(
                    images, [('hg2_margin_dashboard.svg', tr('review.limits_and_worst_values_margins_use'))]
                ),
                tr('review.mandatory_check_records'),
                table(
                    [tr('gate.scope'), tr('review.check'), tr('review.specification'), tr('review.recorded_value'), tr('review.result_and_scope'), tr('review.ci_reference')],
                    [
                        (
                            r['contract_id'],
                            metric(r['metric']),
                            r['must_limit'],
                            r['worst_measured'],
                            execution_label(execution_status(m['layer0_ci'], r, graph['tables']['coverage'])),
                            r.get('ci_ref'),
                        )
                        for r in m['layer0_ci']['must_checks']
                    ],
                ),
                *_trace_rows(view),
            ],
        )
        yield tr('review.plots_and_verification_coverage'), [*_plots(view, m, images), *_coverage(s, view)]
        yield (
            tr('review.candidates_and_trade_offs'),
            [
                *_differences(view),
                table(
                    [tr('review.attempt'), tr('gate.scope'), tr('review.outcome'), tr('review.changes_and_reasons_for_rejection')],
                    [
                        (
                            r.get('trial_id'),
                            r.get('work'),
                            r.get('result'),
                            r.get('summary') or _list(r.get('reasons')),
                        )
                        for r in s.get('trials', [])
                    ],
                ),
                tr('review.a_change_in_extraction_stage_or'),
            ],
        )
        yield (
            tr('review.residual_risks_and_budget'),
            [
                trial_budget(s),
                _figures(images, [('hg2_uncertainty_regret.svg', tr('measure.exploration'))])
                if len((s.get('loop_posterior') or {}).get('uncertainty_trajectory') or []) >= 2 else '',
                tr('review.use_measured_runtimes_to_check_whether'),
                tr('review.individual_waivers_required') + (_list(m.get('required_waiver_ids')) or tr('review.no')),
            ],
        )
    yield (
        tr('review.independent_review_label'),
        [
            tr('review.multiple_references_to_one_measurement_still'),
            *(list(_issues(items, show_waiver=not hg1)) or [tr('review.no_individual_findings_recorded')]),
            '<!-- AI_COMMENTARY_START:COLLAPSED -->',
            *[
                '* ' + text(a['role']) + '　' + text(a['summary'])
                for a in (s.get('ai_commentary') or {}).get('items', [])
            ],
            tr('review.editor_s_suggestion') + text(view['notes'].get('recommendation') or tr('review.not_supplied')),
            '<!-- AI_COMMENTARY_END -->',
        ],
    )
    yield (
        tr('review.approval_and_next_steps'),
        [
            actions(s, m),
            (
                tr('review.to_approve_development_explicitly_accept_the')
                + str(m['review_dissent_count'])
                + tr('review.open_assumptions')
                + str(m.get('owner_assumption_count', 0))
                + tr('review.sentence_end')
                if hg1 and (m['review_dissent_count'] or m.get('owner_assumption_count'))
                else ''
            ),
            (tr('review.unwaived_p1') + _list(m['layer1_reviewer']['unwaived_p1_ids']))
            if m.get('layer1_reviewer', {}).get('unwaived_p1_ids') else '',
            tr('review.waivers_required_for') + _list(m['required_waiver_ids']) + tr('review.waiver_end')
            if m.get('required_waiver_ids')
            else '',
            tr('review.confirm_exclusions_and_assumptions_explicitly') if hg1 and s.get('waivable_risks') else '',
            tr('review.approval_and_signing_take_place_outside'),
        ],
    )


def _contract_tables(summary, hg1, layer=None, measurements=None):
    contract = summary['design_contract']
    rows = []
    for rid, rule in contract['requirements'].items():
        exclusions = [text(x['point']) + ' — ' + text(x['reason']) + ' · ' + text(x.get('justification', ''))
                      for x in rule.get('exclusions', [])]
        rows.append([text(rid) + ' · ' + text(rule['node']) + '/' + text(rule['check']),
                     text(rule['domain']), condition_summary(rule['conditions']),
                     ' / '.join(exclusions) or '—', text(rule.get('independent_method') or '—')])
    parts = [tr('contract.g1') if hg1 else tr('contract.g2'),
             table([tr('contract.spec'), tr('contract.domain'), tr('contract.cases'), tr('contract.omit'), tr('contract.method')], rows)]
    for name in ('g1_measurement', 'requalification'):
        records = (summary.get(name) or {}).get('observed_controls', [])
        if records:
            parts.append(tr('measure.control'))
            parts.append(table([tr('contract.' + name), tr('contract.input'), tr('contract.value')],
                               [[text(r['node']) + ' · ' + text(r['case']), text(r['input']), text(r['result'])]
                                for r in records]))
    if layer:
        changes = layer.get('oracle_amendments', [])
        if changes:
            parts.append(table([tr('contract.repair'), tr('contract.why'), tr('contract.repeat')],
                               [[text(a['amendment_id']), text(a['reason']), text(a['stale_nodes'])] for a in changes]))
    tasks = []
    states = {'closed': tr('contract.closed'), 'failed': tr('contract.failed'), 'stale': tr('contract.stale')}
    if hg1:
        parts.append(tr('contract.epoch'))
    else:
        measured = []
        for rid, row in (measurements if measurements is not None else contract_results(layer)).items():
            for point in row['points']:
                case = text(point['id']) + ' · ' + text(point['point'])
                if point is row['worst']:
                    case += ' · ' + (tr('contract.worst') if row['complete'] else tr('measure.observed'))
                value = {'unmatched': tr('measure.unmatched'), 'missing': tr('contract.absent'),
                         'invalid': tr('contract.invalid')}.get(point['state'], point['value'])
                if not row['usable']:
                    case += ' · ' + execution_label(row['status']) + ' · ' + tr('measure.obsolete')
                measured.append([text(rid), case, text(row['limit']), text(value), text(margin_label(row, point)),
                                 text(point['source'])])
        parts.append(table([tr('contract.spec'), tr('contract.cases'), tr('gate.requirement'), tr('contract.value'),
                            tr('contract.margin'), tr('contract.raw')], measured))
        inspection = contract.get('inspection', {})
        if inspection:
            reasons = (layer or {}).get('hard_blockers', [])
            if ((layer or {}).get('tapeout_artifacts', {}).get('final_gds_sha256') == 'MISSING'
                    or any(r.startswith('missing_required_artifact:final_gds') for r in reasons)):
                parts.append(tr('measure.inspection_missing'))
            elif any('wrong tapeout GDS' in r or r.startswith('artifact_hash_mismatch:final_gds') for r in reasons):
                parts.append(tr('measure.inspection_mismatch'))
            elif any(r.startswith(('unverified_inspection', 'inspection:')) for r in reasons):
                parts.append(tr('measure.inspection_invalid'))
            else:
                parts.append(tr('contract.view', files=' · '.join(text(inspection[k]) for k in ('schematic', 'gds'))))
                parts.append(tr('measure.view_only'))
    for item in contract.get('obligations', []):
        status = summary.get('obligation_results', {}).get('contract:' + item['id'])
        tasks.append([text(item['id']) + ' · ' + text(item['summary']), text(item['owner']),
                      ' / '.join(text(item[k]) for k in ('scope', 'evidence', 'criterion')),
                      tr('contract.deferred') if hg1 else states.get(status, tr('contract.unverified'))])
    if tasks:
        parts.append(table([tr('contract.item'), tr('contract.owner'), tr('contract.basis'), tr('contract.state')], tasks))
    for entry in contract.get('model_interpretations', []):
        parts.append(tr('contract.model') + ' · ' + ' / '.join(
            text(entry[k]) for k in ('model', 'interpretation', 'scope', 'comparison', 'obligation_id')))
    vb = summarize_verification_boundary(
        {'design_contract': contract},
        layer0=layer if isinstance(layer, dict) else {'review_evidence': summary},
        obligation_results=summary.get('obligation_results') if isinstance(summary.get('obligation_results'), dict) else None,
    )
    if vb:
        counts = vb['counts']
        unassessed = vb['unassessed_or_excluded']
        mech_items = vb['mechanically_verified_obligations']
        pending_items = unassessed.get('pending_or_unverified_numeric_obligations', [])
        all_bound = [*mech_items, *pending_items]
        mech_label = (
            tr('contract.boundary_mech_hg1')
            if hg1
            else tr(
                'contract.boundary_mech_hg2',
                closed=counts['mechanically_closed'],
                failed=counts['mechanically_failed'],
                open=counts['mechanically_open_or_pending'],
            )
        )
        mech_targets = ', '.join(
            (
                f"{text(r['id'])} -> {text(r['requirement_id'])} ({text(r['node'])}.{text(r['check'])})"
                if hg1
                else f"{text(r['id'])} ({text(str(r.get('status', 'pending')).upper())}) -> "
                     f"{text(r['requirement_id'])} ({text(r['node'])}.{text(r['check'])})"
            )
            for r in all_bound
        ) or '—'
        gap_targets = ', '.join(
            (
                f"{text(g.get('requirement_id'))}: {text(g.get('axis'))}"
                + (f" [{text(g['slice'])}]" if g.get('slice') else '')
            )
            for g in unassessed['per_corner_interior_gaps']
        ) or '—'
        excl_targets = ', '.join(
            f"{text(x.get('requirement_id'))}: {text(x.get('point'))} ({text(x.get('justification'))})"
            for x in unassessed['excluded_boundaries']
        ) or '—'
        ax_targets = ', '.join(
            f"{text(a.get('requirement_id'))}: {text(a.get('axis'))} ({text(a.get('justification'))})"
            for a in unassessed['endpoint_only_justified_axes']
        ) or '—'
        ideal_targets = ', '.join(
            f"{text(i.get('requirement_id'))}: {text(i.get('idealization'))}"
            for i in unassessed['active_idealizations']
        ) or '—'
        boundary_rows = [
            [mech_label, str(counts.get('contract_bound_numeric_total', counts['mechanically_verified_total'])), mech_targets],
            [tr('contract.boundary_interior_gaps'), str(counts['per_corner_interior_gaps']), gap_targets],
            [tr('contract.boundary_excluded'), str(counts['excluded_boundaries']), excl_targets],
            [tr('contract.boundary_axis_just'), str(counts['endpoint_only_justified_axes']), ax_targets],
            [tr('contract.boundary_idealizations'), str(counts['active_idealizations']), ideal_targets],
        ]
        if counts['structural_only_obligations']:
            struct_targets = ', '.join(
                f"{text(s.get('id'))} ({text(s.get('non_numeric_kind'))})"
                for s in unassessed['structural_only_obligations']
            )
            boundary_rows.append([
                tr('contract.boundary_structural'),
                str(counts['structural_only_obligations']),
                struct_targets,
            ])
        if counts['unlinked_obligations']:
            unlinked_targets = ', '.join(
                f"{text(u.get('obligation_id'))} ({text(u.get('code'))})"
                for u in unassessed['unlinked_obligations']
            )
            boundary_rows.append([
                tr('contract.boundary_unlinked'),
                str(counts['unlinked_obligations']),
                unlinked_targets,
            ])
        parts.append(tr('contract.boundary_heading'))
        parts.append(tr('contract.boundary_note'))
        parts.append(table(
            [tr('contract.boundary_category'), tr('contract.boundary_count'), tr('contract.boundary_targets')],
            boundary_rows,
        ))
    return parts


def compose(s, m, original, images, *, audit=None, **inputs):
    """Produce prose once for all readers, after the official manifest has been constructed."""
    source = s
    s = preparation_view(s, m)
    view = context(m, s['evidence_graph'], **inputs)
    items, counts = tasks(view, s, m, audit)
    chapters = list(_chapters(view, s, m, items, images))
    changes = _differences(view)
    diff = _diff_table(view)
    notes = view['notes']
    gate = view['gate']
    hg1 = gate == 'HG1'
    allowed = s['freeze_allowed'] if hg1 else s['tapeout_allowed']
    status = (
        (tr('review.freeze.waiting') if allowed else tr('review.freeze.blocked'))
        if hg1
        else (tr('review.tapeout.waiting') if allowed else tr('review.tapeout.blocked'))
    )
    blockers = s['hard_blockers'] + s['pending_checks']
    attention = [r.get('summary') or r.get('reason') or r.get('id') for r in blockers]
    concerns = list(
        dict.fromkeys(
            text(i['note'].get('topic') or i['record'].get('summary') or i['record'].get('description') or i['ref'])
            for i in items
            if i['active']
        )
    )
    head = [f'**{status}**', tr('review.synthetic_example_these_are_not_measurements') if notes.get('synthetic') is True else '']
    if language() == 'en':
        head.append(tr('review.original_language'))
    target = str(m.get('commit_sha', ''))[:10] if hg1 else m.get('candidate_id')
    epoch = m.get('epoch') if hg1 else (m.get('parent_hg1') or {}).get('epoch')
    head.append(
        '　'.join(
            part
            for part in [
                f'Epoch {epoch}' if type(epoch) is int else '',
                (tr('review.target_label') if hg1 else tr('review.candidate')) + text(target) if target else '',
            ]
            if part
        )
    )
    if hg1 and 'design_contract' not in m and m.get('commit_sha'):
        head.append(tr('contract.prepare'))
    proposal_rows = []
    if hg1 and 'design_contract' in m:
        from prism_core.design_contract import distribution_anchor
        try:
            distribution_anchor({'design_contract': m['design_contract']})
        except (ValueError, TypeError, AttributeError, KeyError):
            head.append(tr('review.distribution_missing'))
        else:
            head.append(tr('review.distribution_check'))
        obligations = m['design_contract'].get('obligations', [])
        adopted = {o['source'] for o in obligations}
        for item in s.get('unconfirmed_items', []):
            ref = item.get('obligation_id')
            if ref:
                state = 'adopted' if ref in adopted else 'proposed'
            elif item.get('iteration') == (s.get('interruption') or {}).get('iteration', -1):
                state = 'interrupted'
            else:
                state = 'unmapped'
            proposal_rows.append([text(ref or item.get('id') or item.get('role')) + ' · ' + text(item.get('summary')), state])
    if hg1:
        head += [
            tr('review.should_development_proceed_with_these_specifications') if allowed else tr('review.check_the_following_before_starting_development'),
            *('* ' + text(reason) for reason in attention),
            *kickoff_status(s),
        ]
    else:
        more = any(a.get('available') and a.get('requires_attempt_override') for a in s['allowed_actions'].values())
        if allowed:
            head += [tr('review.approve_this_candidate_for_tapeout')]
        elif more:
            head += [
                tr('review.authorize_additional_attempts')
                + (
                    tr('review.or_put_development_on_hold')
                    if s['allowed_actions'].get('ABORT_PROJECT', {}).get('available')
                    else ''
                ),
                trial_budget(s),
            ]
        head += [
            tr('review.why_tapeout_is_blocked') if not allowed else tr('review.verification_results'),
            tr('review.mandatory_violations_pending_mandatory_checks', failed=s['mechanical_blocker_count'], pending=len(s['pending_checks'])),
        ]
        checks = s['evidence_graph']['tables']['specs']
        for r, reason in zip(blockers, attention):
            code = str(r.get('id', ''))
            if code.startswith(('BLK-SPEC-', 'PND-COV-', 'BLK-COV-')):
                # Core emits these local IDs with the corresponding rows of this same graph.
                key = code.rsplit('-', 1)[-1]
                if code.startswith('BLK-SPEC-'):
                    row = next((v for v in checks if v['id'] == 'REQ:' + key), None)
                    if row and row['tier'] == 'hard' and row['claim_status'] == 'Falsified':
                        head.append(
                            '* '
                            + text(row['block'])
                            + tr('review.of')
                            + text(metric(row['name']))
                            + tr('review.does_not_meet_its_requirement')
                            + tr('review.specifications_and_margins_label')
                        )
                        continue
                else:
                    cov = next((v for i, v in enumerate(s.get('coverage', []), 1) if f'{i:02d}' == key), None)
                    if (
                        cov
                        and cov.get('status') in ('FAIL', 'PENDING')
                        and not cov.get('note')
                        and type(cov.get('executed')) is int
                        and type(cov.get('planned')) is int
                        and cov['executed'] < cov['planned']
                        and code.startswith('PND-COV-')
                    ):
                        head.append(
                            '* '
                            + text(cov['test'])
                            + (tr('review.has_untested_conditions') if cov['executed'] else tr('review.has_not_been_run'))
                        )
                        continue

            if r.get('id') == 'PND-TOP-MIXED-SIGNAL':
                head.append(tr('review.full_chip_integration_verification_is_incomplete'))
            elif str(r.get('id', '')).startswith('PND-NODE-'):
                node = r['id'][9:]
                stages: dict = next((v for v in m['layer0_ci'].get('nodes', []) if v.get('id') == node), {})
                if str(stages.get('pre_sim', '')).startswith('STALE'):
                    head.append(
                        '* '
                        + text(node)
                        + tr('review.pre_verification_results_were_invalidated_circuit')
                    )
                    head.append(tr('review.stage_records') + text(reason))
                    head.append(tr('review.invalidated_tests_and_incomplete_stages'))
                else:
                    head.append('* ' + text(reason))
            else:
                head.append('* ' + text(reason))
        if m.get('layer1_reviewer', {}).get('verdict') == 'BLOCK':
            head.append(tr('review.independent_reviewers_also_object_to_tapeout'))
        if m.get('layer1_reviewer', {}).get('unwaived_p1_ids'):
            head.append(tr('review.unwaived_p1') + _list(m['layer1_reviewer']['unwaived_p1_ids']))
        elif (
            m.get('escalation_state') == 'BLOCKED_REVIEWER'
            and m['layer0_ci'].get('all_can_tapeout')
            and not s['mechanical_blocker_count']
            and not s['pending_checks']
        ):
            head.append(
                tr('review.standard_approval_is_unavailable_to_override')
            )
        if not allowed and not blockers:
            head.append(text(s['headline_reason']))
        measured = list(results(s, m, view.get('measurements')))
        if measured and not allowed:
            head.append(tr('review.measurements_and_coverage'))
        head.extend(measured)
        if m.get('required_waiver_ids'):
            head.append(
                tr('review.waivers_requiring_individual_acceptance')
                + _list(m['required_waiver_ids'])
                + tr('review.mandatory_violations_and_incomplete_tests_cannot')
            )
            accepted = [(text(w['id']), text(w['source']), text(w['impact'])) for w in (audit or {}).get('waivers', [])
                        if w['id'] in m['required_waiver_ids']]
            if accepted:
                head.append(table(['Waiver', tr('measure.finding'), tr('measure.impact')], accepted))
        head.append(editorial_fields(notes))
        head += [tr('review.options_label'), actions(s, m, brief=True), tr('review.the_approver_confirms_the_chosen_action')]
    if hg1:
        head.append(editorial_fields(notes))
    head += ['* ' + text(w) for w in view['warnings']]
    if concerns:
        head += [tr('review.what_could_change_the_decision')]
        by_topic: dict[tuple[str, str, str], None] = {}
        source_rows = []
        for i in items:
            if not i['active']:
                continue
            n, r = i['note'], i['record']
            topic = text(n.get('topic') or r.get('scope') or i['ref'])
            original_issue = text(r.get('summary') or r.get('description') or i['ref'])
            if n.get('concern'):
                source_rows.append([i['ref'], tr('ui.assumptions') if i['role'] == '前提' else i['role'], original_issue])
            concern = text(n.get('concern') or original_issue)
            follow = text(n.get('counterevidence') or n.get('reconsider_if') or n.get('resolve') or n.get('evidence'))
            by_topic[topic, concern, follow] = None
        head.append(tr('review.editorial_summary_proposed_checks_are_not') if any(i['note'] for i in items) else '')
        head.append(
            table(
                [tr('review.issue'), tr('review.concern_and_scope'), tr('review.counterevidence_and_next_check')],
                list(by_topic),
            )
        )
        if source_rows:
            head.extend(
                [
                    '<!-- ORIGINAL_ROWS_START -->',
                    table(['ID', tr('review.role'), tr('review.original_finding')], source_rows),
                    '<!-- ORIGINAL_ROWS_END -->',
                ]
            )
    if hg1:
        head.extend([actions(s, m), tr('review.approval_and_signing_conditions')])
        head.extend(kickoff_scope(view, s, m))
        if 'design_contract' in m:
            head.append(tr('contract.summary_link', count=len(obligations),
                           proposals=sum(state == 'proposed' for _, state in proposal_rows),
                           other=sum(state in ('unmapped', 'interrupted') for _, state in proposal_rows)))
    questions = []
    for item in items:
        note = item['note']
        if item['active'] and item['kind'] == 'decide':
            timing = {'now': tr('review.current'), 'later': tr('review.after_further_checks')}.get(str(note.get('timing')), tr('review.timing_unconfirmed'))
            questions.append(
                '* '
                + timing
                + tr('review.suggested_decision')
                + text(note.get('question') or item['record'].get('summary') or item['ref'])
            )
    if items:
        questions += [
            tr('review.next_steps_and_suggested_assignments'),
            table(list(categories().values()), [[str(v) + tr('review.count_suffix') for v in counts.values()]]),
            tr('review.delegating_research_or_testing_does_not'),
        ]
    head.extend(questions)
    head.append(tr('review.decision_conditions_technical_review_independent_review'))
    head += [tr('review.changes_since_the_last_review'), changes[0]]
    if view['changes']:
        head.append(table([tr('review.changed_item'), tr('review.main_change')], [(c['name'], difference_label(c['status'])) for c in view['changes'][:5]]))
        if len(view['changes']) > 5:
            head.append(tr('review.additional_changes') + str(len(view['changes']) - 5) + tr('review.see_the_audit_appendix'))
        head.append(tr('review.recheck') + tr('gate.separator').join(dict.fromkeys(difference_label(c['group']) for c in view['changes'])))
    summary = m if hg1 else m['layer0_ci'].get('review_evidence', {})
    label = gate
    anchors = (['architecture', 'feasibility', 'requirements', 'budgets', 'search'] if hg1
               else ['architecture', 'requirements', 'plots', 'candidates', 'risks'])
    anchors += ['dissent', 'decision']
    if 'design_contract' in summary:
        label += ' · ' + (tr('contract.hg1') if hg1 else tr('contract.hg2'))
        parts = _contract_tables(summary, hg1, None if hg1 else manifest_layer(m), view.get('measurements'))
        if proposal_rows:
            parts.append(table([tr('contract.proposal'), tr('contract.state')],
                               [[value, tr('contract.' + state)] for value, state in proposal_rows]))
        chapters.insert(0, (tr('contract.hg1') if hg1 else tr('contract.hg2'), parts))
        anchors.insert(0, 'contract')
    body = [_joined(tr('review.heading', gate=label, project=text(m['project'])) + '\n<a id="sec-summary"></a>', head)]
    for i, (anchor, (label, lines)) in enumerate(zip(anchors, chapters, strict=True), 1):
        body.append(_joined(f'## {i}. {label}\n<a id="sec-{anchor}"></a>', lines))
    location = 'hg1_manifest.json' if hg1 else 'hg2_manifest.json'
    # Retain the source document in the appendix without nesting a second review boundary.
    original = original.replace('<!-- review:appendix -->\n', '', 1).replace('\n## Appendix. Evidence Manifest\n', '\n' + tr('review.source_records') + '\n', 1)
    extra = _joined(
        tr('review.appendix_evidence_manifest_sources_and_verification'),
        [
            tr('review.evidence_graph_review_manifest') + location + ')',
            tr('review.review_manifest_digest') + digest(m),
            tr('review.comparison_with_the_previous_review'),
            *changes,
            tr('review.previous_digest') + text(view.get('previous')) if view.get('previous') else '',
            '<!-- review:conditions -->' if diff else '',
            diff,
            '<!-- review:measurements -->' if not hg1 else '',
            tr('review.measurement_records_label') if not hg1 else '',
            *(
                [
                    '    '
                    + json.dumps(
                        {
                            'pending_checks': s['pending_checks'],
                            'nodes': m['layer0_ci'].get('nodes', []),
                            'assumptions': s['assumptions'],
                            'hard_blockers': m['layer0_ci'].get('hard_blockers', []),
                            'plots': m['layer0_ci'].get('review_evidence', {}).get('plots', []),
                            'must_checks': m['layer0_ci'].get('must_checks', []),
                            'coverage': s.get('coverage', []),
                        },
                        ensure_ascii=False,
                    )
                ]
                if not hg1
                else []
            ),
            '<!-- review:records -->',
            tr('review.items_requiring_explicit_acceptance') + str(m['review_dissent_count'] + m.get('owner_assumption_count', 0)) + tr('review.count_suffix')
            if hg1
            else (tr('review.blocked_record') if not allowed else tr('review.eligible_for_tapeout_review')),
            tr('review.reviewers_raised_objections') if hg1 and s.get('review_status', {}).get('recommendation') == 'dissent' else '',
            '    '
            + json.dumps(
                {
                    'blockers': blockers,
                    'waivable_risks': s.get('waivable_risks', []),
                    'actions': s['allowed_actions'],
                    'headline': s['headline_reason'],
                },
                ensure_ascii=False,
            ),
            tr('review.the_abort_record_puts_development_on')
            if not hg1 and 'ABORT_PROJECT' in s['allowed_actions']
            else '',
            tr('review.starting_development_requires_explicit_acceptance_and')
            if hg1 and (m['review_dissent_count'] or m.get('owner_assumption_count'))
            else '',
            tr('review.original_objections_assumptions_and_audit'),
            tr('review.a_valid_reference_alone_does_not'),
            '    ' + json.dumps([i['record'] for i in items], ensure_ascii=False),
            tr('review.evidence_graph_decision_basis_and_checks'),
            '    ' + json.dumps(s['evidence_graph'], ensure_ascii=False),
            original,
        ],
    )
    source['reader'] = dict(
        language=language(),
        counts=counts,
        status=status,
        alerts=[text(v) for v in attention] + concerns,
        assignments=[{k: r[k] for k in ('ref', 'role', 'active', 'kind')} for r in items],
        warnings=view['warnings'],
    )
    return review_with_appendix('\n\n'.join(body), extra)
