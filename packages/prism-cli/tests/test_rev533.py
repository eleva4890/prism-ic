"""Rev.5.3.3 regressions. The fixtures here are synthetic, not signoff records."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from prism_core import design_contract as dc
from prism_core.canonical import digest
from prism_core.hg2_dossier import build_manifest
from prism_runtime.i18n import display_language
from prism_runtime.progress import emit_hg2_dossier_progress
from prism_runtime.review_html import compile_review_html
from prism_runtime.review_layout import _coverage, compose, preparation_view
from prism_runtime.review_measurements import contract_results, coverage_counts, display_scorecard
from prism_runtime.review_sheet import evaluate_signoff_ssot, render_margin_heatmap_svg
from test_hg2_dossier import MODELS, _audit
from test_rev51_contract import make_plan
from test_rev532_measurements import sample


def blockers(plan, records):
    keys = dict(frozen_commit='a'*40, candidate_commit='b'*40, plan_sha256=digest(plan), oracle_tree_sha256='d'*64)
    node = next(iter(plan['atomic_gates']))
    files = {k: dict(sha256='d'*64, bytes=3, relpath=node+'/'+k) for k in ('a.sch', 'top.gds', 'trace', 'sweep.csv')}
    archive = dict(keys, nodes={node: dict(files=files)})
    meas = dict(checks={'inl': 'Pass', 'step': 'Pass'}, artifacts={k: v['sha256'] for k, v in files.items()})
    report = dict(keys, work_results={node: dict(measurement=meas)}, artifact_manifest_sha256=digest(archive))
    docs = {node: dict(keys, node=node, schema='prism.review-measurements/v1', requirements=records)}
    return dc.signoff_blockers(plan, report, docs, archive, digest(archive), 'd'*64)


class ScaleTests(TestCase):
    def test_qualification_and_signoff_agree(self):
        for scale, v, w, window, reject in [
            (1, 30000, 67000, 'steady', True), (10, 30000, 67000, 'steady', True),
            (10, 59000, 59000, 'steady', False), (10, 30000, 67000, 'startup', False),
        ]:
            with self.subTest(scale=scale, values=(v, w), window=window):
                plan = make_plan()
                rules = plan['design_contract']['requirements']
                rules['R2'] = dict(rules['R1'], direction='min', limit_scaled=40000*scale, scale=scale,
                                   window=window, qualification_id='R1')
                dc.validate_contract(plan)
                records = {rid: {cid: dict(point=p, contract_sha256=digest(r), value=x, valid=True,
                                           file='trace', sha256='d'*64, idealizations=[])
                                 for cid, p in r['conditions'].items()}
                           for (rid, r), x in zip(rules.items(), (v, w*scale))}
                if reject:
                    with self.assertRaisesRegex(ValueError, 'contradictory readings'):
                        dc.check_aggregates(rules, records, {})
                    self.assertIn('contradictory readings', str(blockers(plan, records)))
                else:
                    dc.check_aggregates(rules, records, {})
                    self.assertEqual(blockers(plan, records), [])

    def test_same_fixed_cohort_compares_by_seed_not_sample_order(self):
        a = make_plan()['design_contract']['requirements']['R1']
        mc = dict(model='mismatch', variation='local', samples=2, first_seed=1, max_violations=0,
                  outliers='retain', statistic='violations', invalid='reject')
        upper = dict(a, mode='mc', mc=mc, scale=1, direction='max', limit_scaled=10)
        lower = dict(upper, scale=10, direction='min', limit_scaled=10)
        rules = {'upper': upper, 'lower': lower}
        def batch(pairs):
            return {'t': dict(point={'corner': 'tt'}, samples=[
                dict(seed=seed, valid=True, value=value) for seed, value in pairs])}
        records = dict(upper=batch([(1, 3), (2, 4)]), lower=batch([(2, 40), (1, 30)]))
        dc.check_aggregates(rules, records, {})
        records['lower']['t']['samples'][1]['value'] = 70
        with self.assertRaisesRegex(ValueError, 'contradictory readings'):
            dc.check_aggregates(rules, records, {})
        lower['mc'] = dict(mc, model='another')
        dc.check_aggregates(rules, records, {})

    def test_exact_signed_arithmetic(self):
        a = make_plan()['design_contract']['requirements']['R1']
        rules = {'a': dict(a, scale=3), 'b': dict(a, scale=21)}
        for value in (-1, 10**45 + 1):
            records = {k: {'x': dict(value=x, point={})} for k, x in [('a', value), ('b', value*7)]}
            dc.check_aggregates(rules, records, {})
            records['b']['x']['value'] += 1
            with self.assertRaisesRegex(ValueError, 'contradictory readings'):
                dc.check_aggregates(rules, records, {})


def rendered(layer):
    audit = _audit() if layer['all_can_tapeout'] else _audit(verdict='BLOCK', findings=[], waivers=[])
    manifest = build_manifest(layer, audit, MODELS)
    before = digest(manifest)
    s = evaluate_signoff_ssot(manifest, audit)
    svg = render_margin_heatmap_svg(s['derived_scorecard'])
    images = {'hg2_margin_dashboard.svg': svg}
    md = compose(s, manifest, '', images, audit=audit)
    html = compile_review_html('Review', md, images, manifest, ssot=s)
    with TemporaryDirectory() as tmp:
        progress = emit_hg2_dossier_progress(Path(tmp)/'progress.json', manifest=manifest, ssot=s,
                                             review_md=md, audit_md='')
    if digest(manifest) != before:
        raise AssertionError('display changed the manifest')
    return md, html, svg, progress


def partial(missing=False, invalid=False, violation=False):
    layer, rows = sample()
    ev = layer['review_evidence']
    r = ev['design_contract']['requirements']['INL_MAX']
    r['conditions'] = {c: {'corner': c} for c in ('TT', 'SS', 'FF', 'FS')}
    r['domain'] = {'corner': list(r['conditions'])}
    del ev['design_contract']['requirements']['INL_MIN'], rows['INL_MIN']
    ev['design_contract_sha256'] = digest(ev['design_contract'])
    rows['INL_MAX'] = {c: dict(point=p, value=30 if violation and c == 'FF' else 10, valid=not (invalid and c == 'SS'),
                               contract_sha256=digest(r), file='sweep.csv', sha256='d'*64, idealizations=[])
                       for c, p in r['conditions'].items() if not (missing and c == 'FS')}
    plan = dict(atomic_gates={'W_analog': {}}, design_contract=dict(ev['design_contract'],
                inspection=dict(node='W_analog', schematic='a.sch', gds='top.gds')))
    layer['hard_blockers'] = blockers(plan, rows)
    layer['all_can_tapeout'] = not layer['hard_blockers']
    return layer


class ProjectionTests(TestCase):
    def test_eligibility_is_scoped(self):
        for reason in ('stale', 'freeze', 'qualification', 'other'):
            layer, _ = sample()
            layer['all_can_tapeout'] = False
            if reason == 'stale':
                layer['nodes'][0].update(pre_sim='STALE (assumption C violated)', can_tapeout=False)
                layer['hard_blockers'] = ['assumption_violated_stale_work:W_analog:C']
            elif reason == 'freeze':
                layer['hg1_freeze_intact'] = False
            elif reason == 'qualification':
                layer['hard_blockers'] = ['unverified oracle qualification: calibration']
            else:
                layer['hard_blockers'] = ['W_digital:failed']
            with self.subTest(reason=reason):
                results = contract_results(layer)
                self.assertEqual(results['INL_MAX']['passed'], reason == 'other')
                if reason == 'stale':
                    self.assertEqual(coverage_counts(results), [(2, 2), (0, 2), (0, 2)])
                if reason != 'other':
                    self.assertNotIn('2 / 2（100.0%） | 2 / 2（100.0%） | 2 / 2（100.0%）', rendered(layer)[0])

    def test_real_blocker_reasons_do_not_erase_known_denominators(self):
        for layer, counts in [(partial(violation=True), [(4, 4), (4, 4), (0, 1)]),
                              (partial(True, True), [(3, 4), (2, 4), (0, 1)])]:
            self.assertEqual(len(layer['hard_blockers']), 1)
            results = contract_results(layer)
            self.assertEqual(coverage_counts(results), counts)
            table = _coverage({}, dict(trace=[], measurements=results))[2]
            for n, d in counts:
                self.assertIn(f'{n} / {d}', table)

    def test_incomplete_violation_survives(self):
        layer = partial(True, True, True)
        md, html, svg, progress = rendered(layer)
        for result in (md.split('## 1.')[0], html, svg):
            self.assertIn('INL_MAX', result)
            self.assertIn('-1 LSB', result)
        self.assertTrue(any('INL_MAX' in r['name'] and r['status'] == 'FAIL' for r in progress['spec_margins']))

    def test_decision_and_near_cliffs(self):
        for lang, label in [('ja', '余裕なし'), ('en', 'No margin')]:
            with display_language(lang):
                md, html, _, progress = rendered(sample()[0])
                self.assertIn(label, md.split('## 1.')[0])
                self.assertIn('INL_MAX', html.split('id="sec-contract"')[0])
                self.assertIn('INL_MAX', progress['evidence_summary']['near_cliffs'][0]['name'])
                self.assertIn('W-01', md.split('## 1.')[0])
                self.assertIn('F-01', md.split('## 1.')[0])

    def test_distribution_is_an_action_prerequisite(self):
        s = dict(freeze_allowed=True, allowed_actions={'APPROVE_SPEC_FREEZE': {'available': True}})
        draft = preparation_view(s, dict(commit_sha='a'*40, design_contract={}))
        self.assertFalse(draft['allowed_actions']['APPROVE_SPEC_FREEZE']['available'])
        self.assertTrue(s['freeze_allowed'])

    def test_corner_aliases_and_distinct_sweeps(self):
        layer, _ = sample()
        spec = dict(node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
                    direction='max', conditions=['tt', 'ss'])
        plot = dict(spec=spec, condition='ss', worst='2', status='pass')
        layer['review_evidence']['plots'] = [plot]
        self.assertEqual(len(display_scorecard(layer, [{}])), 2)
        spec['conditions'] = ['ss']
        self.assertEqual(len(display_scorecard(layer, [{}])), 3)

    def test_unavailable_inspection_is_not_an_invitation_to_open(self):
        from prism_runtime.review_layout import _contract_tables
        from prism_runtime.i18n import tr
        for lang in ('ja', 'en'):
            with display_language(lang):
                for problem, key in [('missing_required_artifact:final_gds', 'missing'),
                                     ('inspection: wrong tapeout GDS', 'mismatch'),
                                     ('unverified_inspection: bad format', 'invalid')]:
                    layer, _ = sample()
                    ev = layer['review_evidence']
                    ev['design_contract']['inspection'] = dict(node='W_analog', schematic='dut.sch', gds='dut.gds')
                    layer['hard_blockers'] = [problem]
                    output = ' '.join(_contract_tables(ev, False, layer, {}))
                    self.assertIn(tr('measure.inspection_' + key), output)
                    self.assertNotIn(tr('measure.view_only'), output)

    def test_rounding_never_changes_exact_margin(self):
        from prism_runtime.review_measurements import _amount
        self.assertEqual(_amount(dict(scale=3, unit='V'), 1), '≈0.333333 V')
        self.assertEqual(_amount(dict(scale=3, unit='V'), 0), '0 V')
        layer, rows = sample()
        rule = layer['review_evidence']['design_contract']['requirements']['INL_MAX']
        rule.update(scale=10000000, limit_scaled=20000000)
        layer['review_evidence']['design_contract_sha256'] = digest(layer['review_evidence']['design_contract'])
        for record in rows['INL_MAX'].values():
            record.update(contract_sha256=digest(rule), value=20000001)
        point = contract_results(layer)['INL_MAX']['worst']
        self.assertEqual(point['delta'], -1)
        self.assertTrue(point['value'].startswith('≈'))

    def test_contract_counts_and_diagnostic_scope(self):
        from prism_runtime.dashboard_progress import _evidence_summary
        layer = partial(missing=True, violation=True)
        evidence = _evidence_summary(rendered(layer)[3]['evidence_summary'])
        self.assertEqual((evidence['requirements_passed'], evidence['requirements_total']), (0, 1))
        self.assertGreater(evidence['claims_total'], 1)
        self.assertEqual(evidence['near_cliffs'][0]['tone'], 'fail')
        layer = sample()[0]
        layer['hard_blockers'] = ['unverified oracle qualification: incomplete']
        layer['all_can_tapeout'] = False
        md, _, _, progress = rendered(layer)
        self.assertNotIn('INL_MAX', str(progress['spec_margins']))
        self.assertEqual(progress['evidence_summary']['requirements_passed'], 0)
        self.assertIn('INL_MAX', md)

    def test_dashboard_and_report_share_inconsistent_binding_status(self):
        from prism_runtime.dashboard_progress import _evidence_summary
        from prism_runtime.i18n import tr
        for change in ('archive', 'partial', 'dut'):
            layer, _ = sample()
            if change == 'archive':
                layer['artifact_manifest_sha256'] = '3'*64
            elif change == 'partial':
                layer['nodes'][0]['check_bindings'] = [dict(check='inl', dut_sha256='a'*64, executed=1, planned=2, failed=0)]
                layer['all_can_tapeout'] = False
                layer['nodes'][0]['can_tapeout'] = False
                layer['hard_blockers'] = ['W_analog:binding_incomplete:inl']
            else:
                layer['hard_blockers'] = ['W_analog:dut_mismatch']
                layer['all_can_tapeout'] = False
            with self.subTest(change=change):
                rows = contract_results(layer)
                self.assertFalse(rows['INL_MAX']['passed'])
                self.assertIn(tr('review.not_computable'), _coverage({}, dict(trace=[], measurements=rows))[2])
                ev = _evidence_summary(rendered(layer)[3]['evidence_summary'])
                self.assertTrue(ev['requirements_unverified'])
                self.assertNotIn('requirements_passed', ev)

    def test_dashboard_signing_uses_preparation_view(self):
        import json
        from prism_runtime.progress import emit_hg1_dossier_progress
        from prism_runtime.dashboard_documents import _file
        from test_rev53 import sample as hg1
        from tests.test_pre_hg1 import _init_chip_repo
        with TemporaryDirectory() as tmp:
            root = Path(tmp)/'chip'
            _init_chip_repo(root)
            bundle = hg1(root)
            m = dict(bundle['manifest'], design_contract=dict(requirements={}, obligations=[]))
            before = digest(m)
            s = bundle['ssot']
            self.assertTrue(s['freeze_allowed'])
            md = compose(s, m, '', {})
            target = Path(tmp)/'progress.json'
            doc = emit_hg1_dossier_progress(target, chip_root=root, manifest=m, ssot=s, review_md=md,
                                            work_nodes=['W_core'], work_waves=[['W_core']])
            key = doc['dossier_index']['hg1']['digest']
            review = json.loads(_file(target, 'hg1', key).read_bytes())['review']
            self.assertFalse(review['allowed'])
            self.assertTrue(review['reason'])
            self.assertFalse(doc['pre_hg1_summary']['freeze_allowed'])
            self.assertTrue(s['freeze_allowed'])
            self.assertEqual(digest(m), before)
