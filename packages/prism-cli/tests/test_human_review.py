"""Integration contracts for the human review surfaces."""
from copy import deepcopy
import unittest

from prism_core.canonical import digest
from prism_core.hg2_dossier import bind_signoff_state, evaluate_human_decision
from prism_core.review_plots import assess_plots, plot_fields, verify_freeze
from prism_runtime.review_figures import plot_svg, safe_svg
from prism_runtime.review_html import compile_review_html

from prism_core.hg2_dossier import build_manifest
from prism_runtime.review_sheet import evaluate_signoff_ssot, hg2_review_md
from test_hg2_dossier import MODELS, _audit, _layer0


class HumanReviewTests(unittest.TestCase):
    def test_design_notes_preserve_source_items_and_separate_their_timing(self):
        from prism_runtime.hg1_review_sheet import _design_notes
        adr = {'follow_ups': ['完了報告', '凍結前に仕様を照合', '承認後にジッタを測定'],
               'consequences': ['端子は固定', '配置を再検討']}
        before = deepcopy(adr)
        note = _design_notes({'non_negotiable': ['安全', '消費電流']}, adr)
        for item in [*adr['follow_ups'], *adr['consequences'], '安全', '消費電流']:
            self.assertIn('* ' + item, note)
        self.assertIn('計画作成時', '\n'.join(note))
        self.assertEqual(adr, before)

    def test_hash_locations_do_not_hide_evidence_or_measurements(self):
        from prism_runtime.review_prose import review_with_appendix
        first, second = 'a' * 64, 'B' * 64
        paper = review_with_appendix(f'PLL 500 MHz {first} {second} {first}', '## Appendix. Evidence Manifest\n原文')
        body, appendix = paper.split('## Appendix.')
        self.assertIn('PLL 500 MHz', body)
        self.assertEqual(body.count('〔照合値1〕'), 2)
        self.assertEqual(body.count('〔照合値2〕'), 1)
        for sha in (first, second):
            self.assertNotIn(sha, body)
            self.assertEqual(appendix.count(sha), 1)
        self.assertIn('原文', appendix)

    def test_hg2_embedded_digest_only_in_evidence(self):
        audit = _audit(verdict='BLOCK')
        sha = 'ab' * 32
        audit['rationale'] = '発振の再現条件を確認 ' + sha
        paper = hg2_review_md(build_manifest(_layer0(all_ok=False, hard_blockers=['failed']), audit, MODELS), audit)
        body, appendix = paper.split('## Appendix.')
        self.assertNotIn(sha, body)
        self.assertIn('発振の再現条件を確認', body)
        self.assertIn(sha, appendix)

    def test_absence_is_not_measurement(self):
        audit = _audit(verdict='BLOCK')
        manifest = build_manifest(_layer0(all_ok=False, hard_blockers=['failed']), audit, MODELS)
        paper = hg2_review_md(manifest, audit)
        self.assertNotIn('Vds - Vdsat >= 50 mV', paper)
        self.assertNotIn('安定性・電力トレードオフを満たす構成を採用', paper)
        self.assertIn('SOA', paper)
        self.assertIn('未提出', paper)

    def test_no_approval_recommendation(self):
        from prism_core.evidence_projection import _hg1_decision
        decision = _hg1_decision({'pre_hg1_clear': True}, [], [], [])
        self.assertTrue(decision['freeze_allowed'])
        self.assertFalse(decision['allowed_actions']['APPROVE_SPEC_FREEZE'].get('recommended'))
        self.assertNotIn('全物理成立性', decision['headline_reason'])


    def test_frozen_figure_only(self):
        for required in (True, False):
            layer = review_layer(required=required, with_data=False)
            manifest = build_manifest(layer, _audit(), MODELS)
            ssot = evaluate_signoff_ssot(manifest, _audit())
            bound = bind_signoff_state(manifest, ssot)
            self.assertEqual(bool(ssot['pending_checks']), required)
            self.assertEqual(ssot['tapeout_allowed'], not required)
            self.assertEqual(bound['escalation_state'] == 'BLOCKED_PENDING_CHECKS', required)
            self.assertEqual(evaluate_human_decision(bound, 'APPROVE_TAPEOUT', accepted_waiver_ids=['W-01'],
                                                     verified_hardware_signature=True)['allowed'], not required)

    def test_plan_and_binding_cannot_drift(self):
        spec = sample_spec()
        plan = {'atomic_gates': {'W_analog': {'required_checks': ['pm']}},
                'signoff_plot_plan': {'schema': 'prism.plot-plan/v1', 'plots': [spec]}}
        manifest = plot_fields(plan)
        verify_freeze(plan, manifest)
        self.assertEqual(verify_freeze({}, {}), {})
        for modified in ({}, dict(manifest, signoff_plot_plan_sha256='a' * 64)):
            with self.assertRaises(ValueError):
                verify_freeze(plan, modified)
        for change in ({'check': 'invented'}, {'required': 'true'}, {'plot_type': 'fft'},
                       {'conditions': ['ss', 'ss']}, {'direction': 'nominal'}, {'x_points': []}, {'x_points': [1, 1]}):
            plan['signoff_plot_plan']['plots'] = [dict(spec, **change)]
            with self.assertRaises(ValueError):
                plot_fields(plan)

    def test_measurements_must_match_derived_rows_and_candidate(self):
        from prism_runtime.hg2_chip import _assert_fresh_layer0_matches
        layer = review_layer()
        manifest = build_manifest(layer, _audit(), MODELS)
        self.assertTrue(evaluate_signoff_ssot(manifest, _audit())['tapeout_allowed'])
        for key in ('candidate_commit', 'frozen_commit', 'node'):
            forged = deepcopy(layer)
            forged['review_evidence']['documents']['W_analog'][key] = 'wrong'
            with self.assertRaises(ValueError):
                build_manifest(forged, _audit(), MODELS)
        for key in ('worst', 'status', 'condition'):
            forged = deepcopy(layer)
            forged['review_evidence']['plots'][0][key] = 'wrong'
            with self.assertRaises(ValueError):
                build_manifest(forged, _audit(), MODELS)
        stripped = deepcopy(layer)
        stripped.pop('review_evidence')
        with self.assertRaisesRegex(ValueError, 'review_evidence'):
            _assert_fresh_layer0_matches(stripped, layer)

    def test_coverage_details_cannot_overrule_measurements(self):
        audit = _audit()
        manifest = build_manifest(_layer0(), audit, MODELS)
        for ids in (('a', 'a', 'fail', 'pass'), ('a', 'a', 'pass', 'fail'), ('a', 'b', 'pass', 'pass')):
            cases = [dict(id=ids[i], status=ids[i+2]) for i in range(2)]
            row = dict(test='PVT', planned=1, executed=1, failed=0, cases=cases)
            view = evaluate_signoff_ssot(manifest, audit, coverage=[row])
            self.assertEqual(view['coverage'][0]['status'], 'PENDING')
            self.assertEqual(view['coverage'][0]['executed'], 1)
            self.assertFalse(view['tapeout_allowed'])

    def test_reviewer_objection_is_separate_from_machine_constraints(self):
        from prism_runtime.brief import hg2_dossier, hg2_reviewer_audit
        audit = _audit(verdict='BLOCK', findings=[
            dict(id='F-P0', severity='P0', basis='counterexample', node='W_analog', category='Sanity', evidence_ref='layout',
                 summary='Check clearance', waiver_id=None)], waivers=[])
        manifest = build_manifest(_layer0(), audit, MODELS)
        view = evaluate_signoff_ssot(manifest, audit)
        self.assertIn('Automated Signoff**: 🟢 **PASS**', hg2_review_md(manifest, audit, ssot=view))
        self.assertIn('APPROVE_TAPEOUT**　選択不可', hg2_dossier(manifest, audit, ssot=view))
        self.assertNotIn('ALL_PASS', hg2_reviewer_audit(manifest, audit, ssot=view))

    def test_short_axis_and_decimal_grid(self):
        from prism_runtime.signoff_plots import _fmt_eng
        self.assertNotEqual(_fmt_eng(1e-10, False), _fmt_eng(0, False))
        layer = review_layer()
        ev = layer['review_evidence']
        ev['documents']['W_analog']['plots']['PM']['traces']['ss'][0][0] = '0.0'
        self.assertEqual(assess_plots(ev['signoff_plot_plan'], ev['documents'])[0]['status'], 'pass')

    def test_verified_archive_binds_plot_file_to_measured_node(self):
        from hashlib import sha256
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from prism_core.canonical import canonical
        from prism_runtime.hg2_chip import verify_archived_artifacts, ARTIFACT_MANIFEST_SCHEMA
        doc = review_layer()['review_evidence']['documents']['W_analog']
        doc['candidate_commit'] = 'a' * 40
        raw = canonical(doc)
        fingerprint = sha256(raw).hexdigest()
        archive = dict(schema=ARTIFACT_MANIFEST_SCHEMA, frozen_commit=doc['frozen_commit'],
                       candidate_commit=doc['candidate_commit'], oracle_tree_sha256='3'*64, plan_sha256='4'*64,
                       nodes={'W_analog': {'files': {'prism_review.json': {'sha256': fingerprint}}}})
        with TemporaryDirectory() as td:
            folder = Path(td)
            (folder/'artifact_manifest.json').write_bytes(canonical(archive))
            file = folder/'W_analog'/'prism_review.json'
            file.parent.mkdir()
            file.write_bytes(raw)
            def read(identifier):
                return verify_archived_artifacts(
                    folder, expected_candidate_commit='a'*40, expected_frozen_commit='b'*40,
                    expected_manifest_sha256=digest(archive),
                    expected_node_artifacts={'W_analog':{'prism_review': identifier}})['review_documents']
            self.assertEqual(read(fingerprint), {'W_analog': doc})
            with self.assertRaisesRegex(ValueError, 'disagrees with oracle'):
                read('e'*64)
            file.write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError, 'tampered'):
                read(fingerprint)

    def test_decimal_progress_can_be_read_back(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from prism_runtime.dashboard_documents import document
        from prism_runtime.dashboard_view import snapshot
        from prism_runtime.progress import emit_hg2_dossier_progress
        from prism_runtime.review_figures import plot_svg
        manifest = build_manifest(review_layer(worst='38.5'), _audit(), MODELS)
        view = evaluate_signoff_ssot(manifest, _audit())
        view['visuals'] = {'plot.svg': plot_svg(manifest['layer0_ci']['review_evidence']['plots'][0])}
        view['dossier_detail'] = 'Full dossier'
        with TemporaryDirectory() as td:
            target = Path(td) / 'progress.json'
            emit_hg2_dossier_progress(target, manifest=manifest, ssot=view, review_md='TRR', audit_md='Independent review')
            state = snapshot('chip', target)
            self.assertEqual(state['spec_margins'][-1]['measured'], 38.5)
            self.assertEqual(state['evidence_summary']['near_cliffs'][0]['tone'], 'fail')
            self.assertIsNone(state['evidence_summary']['dut_equivalence_ok'])
            self.assertIn('plot.svg', document(target, state, 'hg2')['visuals'])
            self.assertEqual(document(target, state, 'hg2_detail')['markdown'], 'Full dossier')
            self.assertFalse(document(target, state, 'hg2')['review']['allowed'])

    def test_sweep_and_figures(self):
        layer = review_layer(worst='38.5')
        evidence = layer['review_evidence']
        row = evidence['plots'][0]
        self.assertEqual((row['worst'], row['margin'], row['condition'], row['outside']), ('38.5', '-11.5', 'ss', 1))
        image = safe_svg(plot_svg(row))
        self.assertIn('OUTSIDE AXES: 1', image)
        self.assertIn('WORST 38.5', image)
        manifest = build_manifest(layer, _audit(), MODELS)
        ssot = evaluate_signoff_ssot(manifest, _audit())
        self.assertFalse(ssot['tapeout_allowed'])
        self.assertTrue(ssot['hard_blockers'])
        paper = hg2_review_md(manifest, _audit(), ssot=ssot)
        for text in (paper, compile_review_html('Review', paper, {}, manifest, ssot=ssot)):
            self.assertIn('-11.5°', text)
            self.assertIn('TAPEOUT BLOCKED', text)
        doc = evidence['documents']['W_analog']['plots']['PM']
        for change in ({'spec_sha256': 'f'*64}, {'traces': {'ss': [[0, 51]]}}, {'traces': {'ss': [], 'tt': [[1, 20]]}}):
            rows = assess_plots(evidence['signoff_plot_plan'], {'W_analog': {'plots': {'PM': dict(doc, **change)}}})
            self.assertEqual(rows[0]['status'], 'missing')

    def test_coverage_and_untrusted_content(self):
        audit = _audit()
        manifest = build_manifest(_layer0(), audit, MODELS)
        cases = [{'id': str(i), 'status': 'pass'} for i in range(9)]
        cov = [{'test': 'PVT', 'planned': 45, 'cases': cases + cases},
               {'test': 'MC', 'planned': 1000, 'executed': 0}]
        view = evaluate_signoff_ssot(manifest, audit, coverage=cov)
        self.assertEqual(view['coverage'][0]['executed'], 9)
        self.assertEqual(view['coverage'][1]['valid'], 0)
        self.assertEqual(len(view['pending_checks']), 2)
        self.assertFalse(view['tapeout_allowed'])
        for unsafe in ('<script/>', '<image href="https://invalid"/>', '<text onclick="x()">x</text>'):
            self.assertFalse(safe_svg('<svg xmlns="http://www.w3.org/2000/svg">' + unsafe + '</svg>'))
        self.assertNotIn('href="javascript:', compile_review_html('Review', '[x](javascript:bad)', {}))


def sample_spec():
    return dict(id='PM', title='Phase margin', block='LDO', plot_type='xy', node='W_analog',
                check='pm', metric='Phase Margin', unit='deg', required=True, conditions=['ss', 'tt'],
                x_axis='Load (mA)', y_axis='Phase (deg)', x_scale='linear', y_scale='linear',
                x_range=[0, 1], x_points=[0, 1], y_range=[40, 110], sweep_conditions='SS and TT', direction='min',
                spec_overlay='PM minimum', limit=50)


def review_layer(required=True, with_data=True, worst='58.5'):
    layer = _layer0()
    layer['artifact_manifest_sha256'] = '9' * 64
    spec = dict(sample_spec(), required=required)
    plan = {'schema': 'prism.plot-plan/v1', 'plots': [spec]}
    trace = {'spec_sha256': digest(spec), 'traces': {'ss': [[0, 60], [1, worst]], 'tt': [[0, 98], [1, '99.6']]}}
    docs = {'W_analog': {'schema': 'prism.review-measurements/v1', 'node': 'W_analog',
                          'candidate_commit': layer['worktree_ref'], 'frozen_commit': 'b' * 40,
                          'plots': {'PM': trace}}} if with_data else {}
    layer['review_evidence'] = {'documents': docs, 'frozen_commit': 'b' * 40,
                                'signoff_plot_plan_sha256': digest(plan), 'signoff_plot_plan': plan,
                                'plots': assess_plots(plan, docs)}
    return layer
