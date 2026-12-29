"""Reader inputs must not change an authorization or invent a cross-gate identity."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import digest
from prism_core.hg2_dossier import build_manifest
from prism_runtime.pre_hg1_bundle import compile_hg1_pdr_bundle
from prism_runtime.review_editorial import diagram, tasks
from prism_runtime.review_figures import figures, safe_svg
from prism_runtime.review_html import compile_review_html
from prism_runtime.review_layout import compose, _ratio
from prism_runtime.review_links import changes, context, execution_status, trace
from prism_runtime.review_sheet import evaluate_signoff_ssot, render_schematic_svg
from test_hg2_dossier import MODELS, _audit
from test_human_review import review_layer
import test_review_v2 as fixtures


class ReaderTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)

    def write(self, name, doc):
        path = self.base / name
        path.write_text(json.dumps(doc), encoding='utf-8')
        return path

    def test_projection_keeps_acceptance_and_freeze(self):
        f = fixtures.ReviewTests()
        f.setUpClass()
        self.addCleanup(f.doClassCleanups)
        f.setUp()
        f.ch.update(verdict='REVISE', kickoff_blockers=['concern'])
        f.rp['reconsideration'] = 'not_run'
        f.first['planner_blueprint']['assumptions_and_exclusions'] = [f.assumption()]
        params = dict(root=f.chip, intent_spec=f.intent, ralplan=f.rp)
        before = compile_hg1_pdr_bundle(**params)
        m, s = before['manifest'], before['ssot']
        items = [
            dict(
                id=s['review_dissent'][0]['issue_id'],
                category='decide',
                concern='## Appendix. Evidence Manifest',
                response='comment',
                question='</script>![x](file:///etc/passwd)',
                timing='later',
            )
        ]
        meta = dict(gate='HG1', project=m['project'], epoch=m['epoch'], commit_sha=m['commit_sha'])
        after = compile_hg1_pdr_bundle(
            **params,
            review_notes=self.write('notes', dict(meta, items=items)),
            previous_dossier=self.base,
            condition_diff=self.base / 'absent',
        )
        self.assertEqual(after['manifest'], m)
        for key in ('allowed_actions', 'evidence_graph', 'freeze_allowed', 'review_dissent', 'owner_assumptions'):
            self.assertEqual(s[key], after['ssot'][key])
        self.assertEqual(after['ssot']['reader']['counts'], dict(research=0, verify=0, decide=1, unknown=1))
        self.assertEqual(len(after['ssot']['reader']['warnings']), 2)
        self.assertIn('<h2 id="sec-7">', after['review_html'])
        self.assertIn('concern', after['review_md'].split('## 7.')[0])
        self.assertNotIn('</script>![x]', after['review_html'])
        self.assertNotIn('![x](file:', after['review_md'])
        self.assertIn("script-src 'sha256-", after['review_html'])
        self.assertIn('正式な一括受容対象　2件', after['review_md'])
        self.assertIn('反対意見あり', after['review_md'])

    def test_assignments_are_not_acceptance(self):
        s = dict(
            review_dissent=[dict(issue_id=str(i), state='unresolved', role='critic') for i in range(15)],
            owner_assumptions=[dict(id=str(i)) for i in range(15, 23)],
        )
        items = [
            dict(id=str(i), category=cat) for i, cat in enumerate(['research'] * 13 + ['verify'] * 8 + ['decide'] * 2)
        ]
        for data, expected in [
            (items, [13, 8, 2, 0]),
            ([], [0, 0, 0, 23]),
            (items + [dict(id='1', category='verify')], [12, 8, 2, 1]),
            ([dict(id='1', category='decide', record_sha256='b' * 64)], [0, 0, 0, 23]),
        ]:
            v = dict(notes=dict(items=data), warnings=[])
            actual, counts = tasks(v, s, {}, None)
            self.assertEqual(len(actual), 23)
            self.assertEqual(list(counts.values()), expected)

    def test_hostile_diagram_and_missing_edges(self):
        view = dict(notes={}, warnings=[])
        images = {}
        self.assertEqual(diagram(view, images), '')
        block = dict(id='A', label='<script>bad()</script>', x=10, y=10, w=110, h=60)
        view['notes']['architecture'] = dict(blocks=[block], wires=[{'from': 'A', 'to': 'other'}])
        self.assertEqual(diagram(view, images), '')
        self.assertFalse(images)
        view['notes']['architecture']['wires'] = []
        self.assertIn('構想図', diagram(view, images))
        self.assertNotIn('<script>', images['hg1_concept.svg'])

    def test_parent_binding_and_qualified_metrics(self):
        layer = review_layer(worst='38.5')
        parent = dict(project=layer['project'], epoch=layer['parent_hg1']['epoch'])
        specs = [
            dict(id=i, parameter='PM', direction='min', limit_text='50', tier='hard', unit='deg')
            for i in ['PM-A', 'PM-B']
        ]
        graph = dict(
            **parent,
            meta=dict(gate_stage='HG1', review={}),
            tables=dict(
                target_specs=specs,
                spec_coverage=[
                    dict(spec_id='PM-B', bound=True, binding_mode='explicit', bindings=['plan:W_other.pm']),
                    dict(
                        spec_id='PM-A',
                        bound=True,
                        binding_mode='explicit',
                        bindings=['plan:W_analog.pm', 'plan:W_analog.ac'],
                    ),
                ],
            ),
        )
        m = dict(
            **parent,
            signoff_plot_plan_sha256=layer['review_evidence']['signoff_plot_plan_sha256'],
            plan_sha256='2' * 64,
            evidence_graph_sha256=digest(graph),
            commit_sha='b' * 40,
        )
        frozen = dict(manifest_sha256=digest(m), plan_sha256=m['plan_sha256'], epoch=m['epoch'])
        layer['parent_hg1'] = frozen
        checks = [
            dict(
                contract_id=w,
                metric=name,
                passed=ok,
                must_limit='Pass',
                worst_measured='Pass' if ok else 'Fail',
                margin='PASS' if ok else 'FAIL',
                worst_corner='ss',
                ci_ref='ci#' + w + '.' + name,
            )
            for w, name, ok in [('W_other', 'pm', True), ('W_analog', 'pm', False), ('W_analog', 'ac', True)]
        ]
        layer['must_checks'] = checks
        layer['all_can_tapeout'] = False
        current = build_manifest(layer, _audit(verdict='BLOCK'), MODELS)
        self.write('hg1_manifest.json', m)
        self.write('evidence_graph.json', graph)
        rows = context(current, {}, hg1_dossier=self.base)['trace']
        self.assertEqual(len(rows[0]['results']), 2)
        self.assertEqual(rows[0]['results'][0]['plots'][0]['margin'], '-11.5')
        self.assertEqual(rows[1]['results'][0]['plots'], [])
        self.assertEqual(trace(graph, dict(layer, must_checks=checks[::-1])), rows)
        scoped = deepcopy(graph)
        scoped['tables']['spec_coverage'][1]['bindings'] = ['plan:W_analog.pm@ss', 'plan:W_analog.pm@ff']
        series = trace(scoped, layer)[0]['results']
        self.assertTrue(series[0]['plots'])
        self.assertFalse(series[1]['plots'])
        self.assertNotIn('value', series[0])
        other = dict(current, worktree_ref='another')
        self.assertFalse(context(other, {}, hg1_dossier=self.base)['trace'])
        self.assertNotIn('value', trace(graph, dict(layer, must_checks=checks + checks))[0]['results'][0])
        for bad in (
            dict(current, project='unrelated'),
            dict(current, parent_hg1=dict(frozen, epoch=3)),
            dict(current, parent_hg1=dict(frozen, plan_sha256='8' * 64)),
        ):
            self.assertFalse(context(bad, {}, hg1_dossier=self.base)['trace'])
        self.write('evidence_graph.json', dict(graph, project='unrelated'))
        self.assertFalse(context(current, {}, hg1_dossier=self.base)['trace'])

    def test_previous_missing_finding_is_not_resolved(self):
        g = dict(
            project='ex',
            epoch=1,
            meta=dict(gate_stage='HG1', review={}),
            tables=dict(target_specs=[], spec_coverage=[]),
        )
        m = dict(project='ex', epoch=1, commit_sha='b' * 40)
        prior = deepcopy(g)
        prior['meta']['review']['review_dissent'] = [dict(issue_id='C7', state='unresolved', summary='risk')]
        self.write('hg1_manifest.json', dict(m, evidence_graph_sha256=digest(prior)))
        self.write('evidence_graph.json', prior)
        diff = dict(
            base_revision='a' * 40,
            head_revision=m['commit_sha'],
            relaxation_count=42,
            relaxations=[
                dict(id=str(i), file='plan', target='area', before=i, after=i + 1, kind='cap') for i in range(42)
            ],
        )
        v = context(m, g, previous_dossier=self.base, condition_diff=self.write('diff', diff))
        self.assertEqual(v['changes'][0]['status'], '今回記録なし')
        self.assertEqual(len(v['diff']['rows']), 42)
        diff['relaxations'].pop()
        self.assertIsNone(context(m, g, condition_diff=self.write('diff', diff))['diff'])

    def test_fixed_and_expanded_axis_and_coverage(self):
        audit = _audit()
        m = build_manifest(review_layer(worst='38.5'), audit, MODELS)
        s = evaluate_signoff_ssot(
            m,
            audit,
            coverage=[
                dict(test='PVT', planned=45, executed=9, failed=0),
                dict(test='MC', planned=1000, executed=0, failed=0),
            ],
        )
        original = deepcopy((m, s['allowed_actions'], s['evidence_graph']))
        images = {}
        figures(m, s, images, render_schematic_svg)
        self.assertIn('aria-label="軸外"', safe_svg(images['hg2_plot_001.svg']))
        self.assertNotIn('aria-label="軸外"', images['hg2_plot_001_expanded.svg'])
        md = compose(s, m, 'end of source', images, audit=audit)
        html = compile_review_html('test', md, images, m, ssot=s)
        for doc in (md, html):
            for value in ('38.5', '-11.5', '製造提出不可', '9 / 45', '0 / 1,000', 'end of source'):
                self.assertIn(value, doc)
        self.assertEqual(original, (m, s['allowed_actions'], s['evidence_graph']))
        self.assertEqual(_ratio(None, 100), '算出不能')
        self.assertEqual(_ratio(0, 0), '算出不能')

    def test_ci_links_without_measurement_and_testbench_changes(self):
        check = dict(contract_id='W', metric='ac', passed=True, ci_ref='official#W.ac', worst_measured='Pass')
        binding = dict(check='ac', planned=1, executed=0, failed=0, tb_sha256='b' * 64)
        l0 = dict(nodes=[dict(id='W', check_bindings=[binding])])
        self.assertEqual(execution_status(l0, check), '未実行')
        binding['executed'] = 1
        self.assertEqual(execution_status(l0, dict(check, worst_measured='Missing')), '測定記録なし')
        self.assertEqual(_ratio(2, 1), '算出不能')
        m = build_manifest(review_layer(), _audit(), MODELS)
        m['layer0_ci']['nodes'] = l0['nodes']
        previous = deepcopy(m)
        previous['layer0_ci']['nodes'][0]['check_bindings'][0]['tb_sha256'] = 'c' * 64
        self.assertIn('対象・テストベンチ', [x['group'] for x in changes((previous, {}), (m, {}))])
        m1 = dict(commit_sha='b' * 40)
        g1 = dict(meta=dict(review={}), tables=dict(target_specs=[], spec_coverage=[]))
        g2 = deepcopy(g1)
        g2['meta']['review']['owner_assumptions'] = [dict(id='A', summary='risk')]
        self.assertEqual(changes((m1, g1), (m1, g2))[0]['group'], '未確定前提')

    def test_nonconvergent_series_uses_the_existing_coverage_verdict(self):
        m = build_manifest(review_layer(), _audit(), MODELS)
        s = evaluate_signoff_ssot(m, _audit(), coverage=[
            dict(test='W_analog.ac', planned=1, executed=1, failed=0, cases=[dict(id='ss', status='nonconvergent')])
        ])
        coverage = s['evidence_graph']['tables']['coverage']
        self.assertEqual((coverage[0]['status'], coverage[0]['valid']), ('PENDING', 0))
        chk = dict(contract_id='W_analog', metric='ac', passed=True, ci_ref='ci#ac', worst_measured='Pass')
        self.assertIn('未完了', execution_status(m['layer0_ci'], chk, coverage))
        graph = dict(tables=dict(
            target_specs=[dict(id='M', parameter='gain', direction='min', limit_text='5', tier='hard', unit='dB')],
            spec_coverage=[dict(spec_id='M', bound=True, binding_mode='explicit', bindings=['plan:W_analog.ac'])]
        ))
        result = trace(graph, dict(must_checks=[chk]), coverage)[0]['results'][0]
        self.assertNotIn('ci', result)
        self.assertIn('未完了', result['status'])

    def test_horizontal_overflow_and_advisory(self):
        from prism_core.review_plots import assess_plots

        layer = review_layer(required=False, worst='38.5')
        ev = layer['review_evidence']
        spec = ev['signoff_plot_plan']['plots'][0]
        spec.pop('x_points')
        data = ev['documents']['W_analog']['plots']['PM']
        data['spec_sha256'] = digest(spec)
        data['traces']['ss'][-1][0] = 5
        ev['signoff_plot_plan_sha256'] = digest(ev['signoff_plot_plan'])
        ev['plots'] = assess_plots(ev['signoff_plot_plan'], ev['documents'])
        m = build_manifest(layer, _audit(), MODELS)
        s = evaluate_signoff_ssot(m, _audit())
        images = {}
        figures(m, s, images, render_schematic_svg)
        self.assertIn('軸外', images['hg2_plot_001.svg'])
        self.assertIn('cx="700.0"', images['hg2_plot_001_expanded.svg'])
        self.assertNotIn('3268.0', images['hg2_plot_001_expanded.svg'])
        self.assertIn('参考図・目標', compose(s, m, 'example', images, audit=_audit()))

    def test_full_dashboard_document_above_progress_limit(self):
        from prism_runtime.dashboard_documents import publish_documents, document, project_index

        report = self.base / 'report.json'
        data = dict(project='reader', epoch=1, commit_sha='b' * 40)
        body = '長文資料' * 360000 + 'LAST'
        publish_documents(report, data, {'hg2': body}, {}, {}, lambda p, d: self.write(p.name, d))
        result = document(report, dict(dossier_index=project_index(data)), 'hg2')
        self.assertEqual(result['markdown'], body)
