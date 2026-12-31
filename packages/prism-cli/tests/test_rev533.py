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


class Rev6Bf4Tests(TestCase):
    def _multi_axis_layer(self, conditions, values, *, domain=None):
        layer, _ = sample()
        ev = layer['review_evidence']
        rule = ev['design_contract']['requirements']['INL_MAX']
        del ev['design_contract']['requirements']['INL_MIN']
        if domain is None:
            domain = {}
            for pt in conditions.values():
                for k, v in pt.items():
                    vals = domain.setdefault(k, [])
                    if v not in vals:
                        vals.append(v)
        rule['conditions'] = conditions
        rule['domain'] = domain
        ev['design_contract_sha256'] = digest(ev['design_contract'])
        ev['documents']['W_analog']['requirements'] = {
            'INL_MAX': {
                cid: dict(
                    valid=True,
                    point=pt,
                    file='sweep.csv',
                    value=values[cid],
                    contract_sha256=digest(rule),
                    idealizations=[],
                    sha256='d' * 64,
                )
                for cid, pt in conditions.items()
            }
        }
        return layer

    def test_multiaxis_case_normalization_and_grid_deduplication(self):
        # Case 1: Multi-axis PVT condition IDs differing only in case.
        conds = {
            'tt_27_1v8': {'corner': 'TT', 'temp_c': 27, 'vdd_mv': 1800},
            'ss_m40_1v62': {'corner': 'SS', 'temp_c': -40, 'vdd_mv': 1620},
        }
        layer = self._multi_axis_layer(conds, {'tt_27_1v8': 13, 'ss_m40_1v62': 20})
        spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['TT_27_1V8', 'SS_M40_1V62'],
        )
        layer['review_evidence']['plots'] = [dict(spec=spec, condition='SS_M40_1V62', worst='2', status='pass')]
        self.assertEqual(len(display_scorecard(layer, [{}])), 1)

        # Case 2: Multi-axis PVT 1-to-1 corner alias differing in case.
        spec['conditions'] = ['tt', 'ss']
        layer['review_evidence']['plots'] = [dict(spec=spec, condition='ss', worst='2', status='pass')]
        self.assertEqual(len(display_scorecard(layer, [{}])), 1)

        # Case 3: Multi-axis 2D grid (corner x x_axis) product sweep with fixed vdd_mv.
        grid_conds = {
            'tt_cold': {'corner': 'TT', 'temp_c': -40, 'vdd_mv': 1800},
            'tt_hot': {'corner': 'TT', 'temp_c': 125, 'vdd_mv': 1800},
            'ss_cold': {'corner': 'SS', 'temp_c': -40, 'vdd_mv': 1800},
            'ss_hot': {'corner': 'SS', 'temp_c': 125, 'vdd_mv': 1800},
        }
        grid_vals = {'tt_cold': 10, 'tt_hot': 12, 'ss_cold': 15, 'ss_hot': 20}
        layer_grid = self._multi_axis_layer(grid_conds, grid_vals)
        grid_spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['tt', 'ss'], x_axis='temp_c', x_points=['-40', '125'],
        )
        layer_grid['review_evidence']['plots'] = [
            dict(spec=grid_spec, condition='ss', x='125', worst='2', status='pass'),
        ]
        self.assertEqual(len(display_scorecard(layer_grid, [{}])), 1)

    def test_deduplication_negative_controls(self):
        # Negative 1: Distinct case-colliding IDs must never collapse.
        colliding = {
            'tt': {'corner': 'TT', 'temp_c': 27},
            'TT': {'corner': 'TT', 'temp_c': 85},
        }
        layer = self._multi_axis_layer(colliding, {'tt': 13, 'TT': 20})
        spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['tt', 'tt_other'],
        )
        layer['review_evidence']['plots'] = [dict(spec=spec, condition='tt', worst='2', status='pass')]
        self.assertEqual(len(display_scorecard(layer, [{}])), 2)

        # Negative 2: Repeated corner across temperatures against a non-temperature x_axis.
        repeated = {
            'tt_cold': {'corner': 'TT', 'temp_c': -40},
            'tt_hot': {'corner': 'TT', 'temp_c': 125},
        }
        layer_rep = self._multi_axis_layer(repeated, {'tt_cold': 13, 'tt_hot': 20})
        rep_spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['tt'], x_axis='code', x_points=['0', '255'],
        )
        layer_rep['review_evidence']['plots'] = [
            dict(spec=rep_spec, condition='tt', x='255', worst='2', status='pass'),
        ]
        self.assertEqual(len(display_scorecard(layer_rep, [{}])), 2)

        # Negative 3: Subset sweep must not deduplicate.
        conds = {
            'tt_27': {'corner': 'TT', 'temp_c': 27},
            'ss_85': {'corner': 'SS', 'temp_c': 85},
        }
        layer_sub = self._multi_axis_layer(conds, {'tt_27': 13, 'ss_85': 20})
        sub_spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['ss'],
        )
        layer_sub['review_evidence']['plots'] = [dict(spec=sub_spec, condition='ss', worst='2', status='pass')]
        self.assertEqual(len(display_scorecard(layer_sub, [{}])), 2)

        # Negative 4: Bogus worst condition attribution (plot claims 'tt' which was 13, worst 'ss' was 20).
        bad_spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['tt', 'ss'],
        )
        layer_sub['review_evidence']['plots'] = [dict(spec=bad_spec, condition='tt', worst='2', status='pass')]
        self.assertEqual(len(display_scorecard(layer_sub, [{}])), 2)

        # Negative 5 (BF4-01): Multi-axis contract with temp_c must not collapse via 1D alias_axis against incompatible x_points.
        mismatch_2d_spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['tt', 'ss'], x_axis='temp_c', x_points=['-40', '125'],
        )
        layer_sub['review_evidence']['plots'] = [
            dict(spec=mismatch_2d_spec, condition='ss', x='125', worst='2', status='pass'),
        ]
        self.assertEqual(len(display_scorecard(layer_sub, [{}])), 2)

        # Negative 6 (BF4-03): Python bool False vs int 0 must not be treated as equal fixed axis values on a 2D grid.
        bool_int_conds = {
            'tt_cold': {'corner': 'TT', 'temp_c': -40, 'flag': False},
            'tt_hot': {'corner': 'TT', 'temp_c': 125, 'flag': False},
            'ss_cold': {'corner': 'SS', 'temp_c': -40, 'flag': 0},
            'ss_hot': {'corner': 'SS', 'temp_c': 125, 'flag': 0},
        }
        layer_bi = self._multi_axis_layer(
            bool_int_conds, {'tt_cold': 10, 'tt_hot': 12, 'ss_cold': 15, 'ss_hot': 20},
        )
        bi_spec = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['tt', 'ss'], x_axis='temp_c', x_points=['-40', '125'],
        )
        layer_bi['review_evidence']['plots'] = [
            dict(spec=bi_spec, condition='ss', x='125', worst='2', status='pass'),
        ]
        self.assertEqual(len(display_scorecard(layer_bi, [{}])), 2)

    def test_bf4_02_whitespace_waiver_renders_dash(self):
        layer, _ = sample()
        findings = [
            {'id': 'F-01', 'severity': 'P1', 'basis': 'counterexample', 'node': 'W_analog', 'category': 'Margin / PVT',
             'evidence_ref': 'ci_signoff.json#C-01', 'summary': 'Thin margin', 'waiver_id': 'W-01'},
        ]
        waivers = [
            {'id': 'W-01', 'source': 'F-01', 'rule': 'Blank id',
             'impact': 'No functional impact observed', 'reviewer_assessment': 'ACCEPTABLE_WITH_CAUTION'},
        ]
        audit = _audit(verdict='ESCALATE_WITH_WAIVERS', findings=findings, waivers=waivers)
        manifest = build_manifest(layer, audit, MODELS)
        ssot = evaluate_signoff_ssot(manifest, audit)
        raw_audit = {
            **audit,
            'findings': [{**findings[0], 'waiver_id': '   '}],
            'waivers': [{**waivers[0], 'id': '   ', 'source': '   '}],
        }
        with display_language('en'):
            md = compose(ssot, manifest, '', {}, audit=raw_audit)
        self.assertIn('| Reviewer · F-01 | — |', md)
        self.assertNotIn('| Reviewer · F-01 | W-01 |', md)

    def test_hg2_chapter7_waiver_column_and_manifest_immutability(self):
        layer, _ = sample()
        findings = [
            {'id': 'F-01', 'severity': 'P1', 'basis': 'counterexample', 'node': 'W_analog', 'category': 'Margin / PVT',
             'evidence_ref': 'ci_signoff.json#C-01', 'summary': 'Thin headroom margin', 'waiver_id': 'W-01'},
            {'id': 'F-02', 'severity': 'P2', 'basis': 'insufficient_evidence', 'node': 'W_analog', 'category': 'Docs',
             'evidence_ref': 'ci_signoff.json#C-02', 'summary': 'Advisory note', 'waiver_id': None},
        ]
        waivers = [
            {'id': 'W-01', 'source': 'F-01', 'rule': 'Headroom near bound',
             'impact': 'Slight compression', 'reviewer_assessment': 'ACCEPTABLE_WITH_CAUTION'},
        ]
        audit = _audit(verdict='ESCALATE_WITH_WAIVERS', findings=findings, waivers=waivers)
        manifest = build_manifest(layer, audit, MODELS)
        before_manifest = digest(manifest)
        before_audit = digest(audit)

        for lang, src_header in [('ja', '原記録'), ('en', 'Source record')]:
            with self.subTest(lang=lang), display_language(lang):
                ssot = evaluate_signoff_ssot(manifest, audit)
                md = compose(ssot, manifest, '', {}, audit=audit)
                html = compile_review_html('Review', md, {}, manifest, ssot=ssot)
                dissent_md = md.split('<a id="sec-dissent"></a>')[1].split('<a id="sec-decision"></a>')[0]
                self.assertIn(f'| {src_header} | Waiver |', dissent_md)
                self.assertIn('| Reviewer · F-01 | W-01 |', dissent_md)
                self.assertIn('| Reviewer · F-02 | — |', dissent_md)
                self.assertIn('<th>Waiver</th>', html)
                self.assertIn('<td>W-01</td>', html)

        self.assertEqual(digest(manifest), before_manifest)
        self.assertEqual(digest(audit), before_audit)

    def test_hg1_dissent_table_omits_waiver_column(self):
        from test_rev53 import sample as hg1_sample
        from tests.test_pre_hg1 import _init_chip_repo
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / 'chip'
            _init_chip_repo(root)
            bundle = hg1_sample(root)
            ssot = dict(bundle['ssot'], review_dissent=[
                dict(issue_id='D-01', role='critic', state='unresolved', summary='Open objection'),
            ])
            md = compose(ssot, bundle['manifest'], '', {})
            dissent_md = md.split('<a id="sec-dissent"></a>')[1].split('<a id="sec-decision"></a>')[0]
            self.assertNotIn('| Waiver |', dissent_md)

    def test_p2_01_exact_id_still_verifies_contract_2d_sweep_grid(self):
        # RR-23: In _multi_axis_layer (scale=10), raw value 20 equals scaled worst='2', so pre-fix 1D shortcut
        # WOULD falsely collapse mismatched x='99' into 1 row!
        conds = {
            'NOM_25C': {'corner': 'TT', 'temp_c': 25},
            'SS_HOT': {'corner': 'SS', 'temp_c': 125},
        }
        base_layer = self._multi_axis_layer(conds, {'NOM_25C': 10, 'SS_HOT': 20})
        spec_2d = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['NOM_25C', 'SS_HOT'], x_axis='temp_c', x_points=['-40', '25', '125'],
        )
        # Exact same condition ID (`SS_HOT`) & matching scaled worst (`2`) with mismatched x-axis value (`99`)
        # MUST NOT collapse into the contract row!
        layer_mismatch = {**base_layer, 'review_evidence': {**base_layer['review_evidence'], 'plots': [
            dict(spec=spec_2d, condition='SS_HOT', x='99', worst='2', status='pass'),
        ]}}
        self.assertEqual(len(display_scorecard(layer_mismatch, [{}])), 2)

        # Case-folded exact ID with mismatched 2D x-axis value also stays 2 rows.
        layer_cf_mismatch = {**base_layer, 'review_evidence': {**base_layer['review_evidence'], 'plots': [
            dict(spec=spec_2d, condition='ss_hot', x='99', worst='2', status='pass'),
        ]}}
        self.assertEqual(len(display_scorecard(layer_cf_mismatch, [{}])), 2)

        # Positive control: complete 2x3 2D product grid matching spec['conditions'] x spec['x_points']
        # genuinely collapses to 1 row!
        conds_2d = {
            f'{c}_{t}': {'corner': c, 'temp_c': int(t)}
            for c in ('TT', 'SS')
            for t in ('-40', '25', '125')
        }
        vals_2d = {k: (20 if k == 'SS_125' else 10) for k in conds_2d}
        full_2d_base = self._multi_axis_layer(conds_2d, vals_2d)
        spec_2d_full = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['TT', 'SS'], x_axis='temp_c', x_points=['-40', '25', '125'],
        )
        full_2d_match = {**full_2d_base, 'review_evidence': {**full_2d_base['review_evidence'], 'plots': [
            dict(spec=spec_2d_full, condition='SS', x='125', worst='2', status='pass'),
        ]}}
        self.assertEqual(len(display_scorecard(full_2d_match, [{}])), 1)

        # 1D PVT spec with matching condition ID collapses cleanly to 1 row.
        conds_1d = {'tt': {'corner': 'TT'}, 'ss': {'corner': 'SS'}}
        layer_1d_base = self._multi_axis_layer(conds_1d, {'tt': 10, 'ss': 20})
        spec_1d = dict(
            node='W_analog', check='inl', metric='INL', unit='LSB', limit='2', required=True,
            direction='max', conditions=['tt', 'ss'],
        )
        layer_1d = {**layer_1d_base, 'review_evidence': {**layer_1d_base['review_evidence'], 'plots': [
            dict(spec=spec_1d, condition='ss', worst='2', status='pass'),
        ]}}
        self.assertEqual(len(display_scorecard(layer_1d, [{}])), 1)

    def test_p2_02_unassigned_waiver_id_never_backfilled_from_candidates(self):
        layer, _ = sample()
        findings = [
            {'id': 'F-01', 'severity': 'P2', 'basis': 'counterexample', 'node': 'W_analog', 'category': 'Margin / PVT',
             'evidence_ref': 'ci_signoff.json#C-01', 'summary': 'Unassigned waiver finding', 'waiver_id': None},
        ]
        waivers = [
            {'id': 'W-01', 'source': 'F-01', 'rule': 'Candidate waiver citing F-01',
             'impact': 'No functional impact observed', 'reviewer_assessment': 'ACCEPTABLE_WITH_CAUTION'},
        ]
        audit = _audit(verdict='ESCALATE_WITH_WAIVERS', findings=findings, waivers=waivers)
        manifest = build_manifest(layer, audit, MODELS)
        before_manifest = digest(manifest)
        before_audit = digest(audit)

        for lang, src_header in [('ja', '原記録'), ('en', 'Source record')]:
            with self.subTest(lang=lang), display_language(lang):
                ssot = evaluate_signoff_ssot(manifest, audit)
                md = compose(ssot, manifest, '', {}, audit=audit)
                html = compile_review_html('Review', md, {}, manifest, ssot=ssot)
                dissent_md = md.split('<a id="sec-dissent"></a>')[1].split('<a id="sec-decision"></a>')[0]
                self.assertIn(f'| {src_header} | Waiver |', dissent_md)
                self.assertIn('| Reviewer · F-01 | — |', dissent_md)
                self.assertNotIn('| Reviewer · F-01 | W-01 |', dissent_md)
                self.assertIn('<td>—</td>', html)

        self.assertEqual(digest(manifest), before_manifest)
        self.assertEqual(digest(audit), before_audit)
