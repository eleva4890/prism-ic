"""Rev.5.3.2 presentation uses bound measurements without rewriting decision evidence."""
from unittest import TestCase, mock
from prism_core.canonical import digest
from prism_core.hg2_dossier import build_manifest, bind_signoff_state
from prism_runtime.i18n import display_language
from prism_runtime.review_measurements import contract_results, coverage_counts, display_scorecard
from prism_runtime.review_links import trace
from prism_runtime.review_sheet import evaluate_signoff_ssot, render_margin_heatmap_svg
from prism_runtime.review_layout import _coverage, compose
from prism_runtime.review_html import compile_review_html
from test_hg2_dossier import _layer0, MODELS, _audit


def sample():
    layer = _layer0()
    checks = dict(contract_id='W_analog', metric='inl', must_limit='Pass', worst_measured='Pass',
                  worst_corner='TT SS', margin='PASS', passed=True, ci_ref='ci#inl')
    layer['must_checks'].append(checks)
    axes = {'t': {'corner': 'TT'}, 's': {'corner': 'SS'}}
    upper = dict(node='W_analog', check='inl', metric='INL', direction='max', limit_scaled=20, scale=10,
                 unit='LSB', idealizations=[], calculation='endpoint', mode='deterministic',
                 conditions=axes, domain={'corner': ['TT', 'SS']}, evidence='sweep.csv')
    rules = {'INL_MAX': upper, 'INL_MIN': dict(upper, direction='min', limit_scaled=0)}
    contract = dict(requirements=rules, obligations=[])
    keys = dict(candidate_commit=layer['worktree_ref'], plan_sha256=layer['parent_hg1']['plan_sha256'],
                frozen_commit='b'*40, oracle_tree_sha256='c'*64)
    files = {name: dict(relpath='W_analog/'+name, bytes=100, sha256='d'*64)
             for name in ['prism_review.json', 'sweep.csv']}
    archive = dict(keys, nodes={'W_analog': dict(files=files)})
    data = {rid: {c: dict(valid=True, point=pt, file='sweep.csv', value=13 if c == 't' else 20,
                          contract_sha256=digest(rule), idealizations=[], sha256='d'*64)
                  for c, pt in axes.items()} for rid, rule in rules.items()}
    doc = dict(keys, node='W_analog', schema='prism.review-measurements/v1', requirements=data)
    layer.update(artifact_manifest_sha256=digest(archive),
                 review_evidence=dict(documents={'W_analog': doc}, frozen_commit=keys['frozen_commit'],
                                      archive=archive, design_contract=contract,
                                      design_contract_sha256=digest(contract), plots=[]))
    return layer, data


class ReviewMeasurements(TestCase):
    def test_unsigned_projection_and_media(self):
        layer, _ = sample()
        audit = _audit()
        manifest = build_manifest(layer, audit, MODELS)
        initial = digest(manifest)
        with mock.patch('prism_runtime.review_measurements.display_scorecard', side_effect=lambda _, s, *a: s):
            before = evaluate_signoff_ssot(manifest, audit)
        for lang, label in [('ja', '余裕なし'), ('en', 'No margin')]:
            with display_language(lang):
                ssot = evaluate_signoff_ssot(manifest, audit)
                for key in ('evidence_graph', 'tapeout_allowed', 'allowed_actions', 'hard_blockers'):
                    self.assertEqual(ssot[key], before[key])
                self.assertEqual(bind_signoff_state(manifest, ssot), bind_signoff_state(manifest, before))
                svg = render_margin_heatmap_svg(ssot['derived_scorecard'])
                images = {'hg2_margin_dashboard.svg': svg}
                md = compose(ssot, manifest, '', images, audit=audit)
                html = compile_review_html('Review', md, images, manifest, ssot=ssot)
                for medium in (svg, md, html):
                    self.assertIn('INL_MAX', medium)
                    self.assertIn('1.3 LSB', medium)
                    self.assertIn('0 LSB', medium)
                    self.assertIn(label, medium)
                self.assertEqual(digest(manifest), initial)

    def test_coverage_and_tracking(self):
        layer, data = sample()
        results = contract_results(layer)
        self.assertEqual(coverage_counts(results), [(2, 2), (2, 2), (2, 2)])
        self.assertEqual(results['INL_MIN']['worst']['id'], 't')
        self.assertEqual(results['INL_MAX']['worst']['id'], 's')
        view = dict(trace=[], measurements=results)
        self.assertIn('2 / 2', ''.join(_coverage({}, view)))
        spec = dict(id='INL_MAX', parameter='INL', tier='hard', limit_text='2', direction='max', unit='LSB')
        cov = dict(spec_id='INL_MAX', bindings=['plan:W_analog.inl@SS'], binding_mode='explicit', bound=True)
        graph = dict(tables=dict(target_specs=[spec], spec_coverage=[cov]))
        ref = trace(graph, layer)[0]['results'][0]
        self.assertEqual((ref['status'], ref['value']), ('検査合格', '2 LSB'))
        del data['INL_MAX']['s']
        self.assertNotEqual(trace(graph, layer)[0]['results'][0]['status'], '検査合格')
        self.assertFalse(contract_results(layer)['INL_MAX']['passed'])
        self.assertEqual(coverage_counts(contract_results(layer))[-1], (1, 2))

    def test_missing_unbound_invalid_or_blocked(self):
        for key in ('sha256', 'contract_sha256', 'point', 'valid'):
            layer, data = sample()
            data['INL_MAX']['s'][key] = None
            self.assertFalse(contract_results(layer)['INL_MAX']['passed'])
        layer, data = sample()
        layer['hard_blockers'].append('INL_MAX: missing independent verification')
        self.assertFalse(contract_results(layer)['INL_MAX']['passed'])
        layer['hard_blockers'] = ['INL_MIN: INL: aggregate mismatch']
        self.assertFalse(contract_results(layer)['INL_MAX']['passed'])
        layer['hard_blockers'] = []
        layer['nodes'][0]['check_bindings'] = [dict(check='inl', executed=1, planned=2, failed=0)]
        self.assertFalse(contract_results(layer)['INL_MIN']['passed'])
        layer['review_evidence']['documents']['W_analog']['requirements'] = None
        self.assertFalse(contract_results(layer)['INL_MIN']['passed'])
        layer, data = sample()
        layer['review_evidence']['archive']['plan_sha256'] = '1'*64
        self.assertEqual(contract_results(layer)['INL_MAX']['valid'], 0)

    def test_plot_deduplication_requires_same_conditions(self):
        layer, _ = sample()
        spec = dict(node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
                    direction='max', conditions=['TT', 'SS'])
        layer['review_evidence']['plots'] = [dict(spec=spec, condition='SS', worst='2', status='pass')]
        self.assertEqual(len(display_scorecard(layer, [{}])), 2)
        spec['conditions'] = ['SS']
        self.assertEqual(len(display_scorecard(layer, [{}])), 3)
