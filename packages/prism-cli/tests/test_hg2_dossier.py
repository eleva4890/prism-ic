"""Tests for the general-purpose 3-layer HG2 kernel, manifest, Reviewer Audit, and Dossier."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical
from prism_core.hg2_dossier import (
    APPROVAL_AUTHORITY,
    AUDIT_SCHEMA,
    MANIFEST_SCHEMA,
    build_manifest,
    evaluate_human_decision,
)
from prism_runtime.brief import hg2_dossier, hg2_reviewer_audit
from prism_runtime.cli import main

MODELS = {
    'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
    'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
    'prism-reviewer': 'anthropic/claude-opus-4-6:high',
}


def _layer0(*, all_ok=True, hard_blockers=(), freeze_intact=True):
    return {
        'project': 'stage1-temperature-sensor-1x2',
        'parent_hg1': {'epoch': 1, 'manifest_sha256': '1' * 64, 'plan_sha256': '2' * 64},
        'candidate_id': 'cand_003',
        'worktree_ref': 'wt_sensor_v3@' + 'a' * 40,
        'fallback_archive_refs': ['gates/hg2/epoch_001/cand_001/hg2_manifest.json'],
        'tapeout_artifacts': {
            'final_gds_sha256': '3' * 64,
            'extracted_netlist_sha256': '4' * 64,
            'ci_signoff_sha256': '5' * 64,
        },
        'all_can_tapeout': all_ok,
        'hg1_freeze_intact': freeze_intact,
        'official_ci_run_id': 'gh-run-987654321',
        'nodes': [
            {'id': 'W_analog', 'node_type': 'AnalogLayout', 'formal': 'N/A', 'pre_sim': 'PASS',
             'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': all_ok},
            {'id': 'W_digital', 'node_type': 'DigitalRTL', 'formal': 'PASS', 'pre_sim': 'PASS',
             'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
            {'id': 'I_sensor', 'node_type': 'Integration', 'formal': 'PASS', 'pre_sim': 'PASS',
             'drc': 'PASS (0 err / 1 warn)', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': all_ok,
             'covered_works': ['W_analog', 'W_digital']},
        ],
        'must_checks': [
            {'contract_id': 'C-01', 'metric': '1pt Error (3sigma)', 'must_limit': '<= 1.0 C',
             'worst_measured': '0.38 C', 'worst_corner': 'ss / -40C / 1.08V', 'margin': '-0.62 C',
             'passed': all_ok, 'ci_ref': 'ci_signoff.json#C-01'},
            {'contract_id': 'C-02', 'metric': 'Average IDD', 'must_limit': '<= 100 uA',
             'worst_measured': '38 uA', 'worst_corner': 'ff / 125C / 1.32V', 'margin': '-62 uA',
             'passed': True, 'ci_ref': 'ci_signoff.json#C-02'},
        ],
        'budget_accounting': {
            'hard_cap_usd_cents': 2500, 'spent_usd_cents': 1620,
            'max_cpu_minutes': 240, 'spent_cpu_minutes': 155,
            'attempts_used': 3, 'max_attempts': 5,
            'usage_verified': True,
        },
        'visuals': ['evidence/visuals/layout_top.png', 'evidence/visuals/key_waveforms.png'],
        'hard_blockers': list(hard_blockers),
    }


def _audit(*, verdict='ESCALATE_WITH_WAIVERS', findings=None, waivers=None):
    return {
        'schema': AUDIT_SCHEMA,
        'candidate_id': 'cand_003',
        'reviewer_model': MODELS['prism-reviewer'],
        'verdict': verdict,
        'integrity_checks': {
            'hg1_oracle_intact': True,
            'test_conditions_valid': True,
            'physical_sanity_ok': True,
            'no_margin_cliff': verdict == 'PASS_TO_HUMAN',
        },
        **({'integrity_finding_ids': {'no_margin_cliff': [(findings or [{'id': 'F-01'}])[0]['id']]}}
           if verdict != 'PASS_TO_HUMAN' and findings != [] else {}),
        'findings': findings if findings is not None else [
            {'id': 'F-01', 'severity': 'P1', 'node': 'W_analog', 'category': 'Margin / PVT',
             'evidence_ref': 'ci_signoff.json#C-01',
             'summary': 'Cold corner headroom margin is thin at 1.08V <script>alert(1)</script>',
             'waiver_id': 'W-01'},
        ],
        'waivers': waivers if waivers is not None else [
            {'id': 'W-01', 'source': 'F-01', 'rule': 'Cold headroom margin near lower bound',
             'impact': 'Slight gain compression below 1.05V, still meets Must at 1.08V',
             'reviewer_assessment': 'ACCEPTABLE_WITH_CAUTION'},
        ],
        'recommendation': 'APPROVE_WITH_WAIVER' if verdict == 'ESCALATE_WITH_WAIVERS' else 'ITERATE',
        'rationale': 'All Must checks pass; accept W-01 for schedule or iterate with remaining 35% budget.',
    }


class HG2DossierTests(unittest.TestCase):
    def test_signoff_pending_precedes_waiver_and_reviewer_override(self):
        from prism_core.hg2_dossier import bind_signoff_state
        from prism_runtime.review_sheet import evaluate_signoff_ssot
        from prism_runtime.hg2_chip import _decision_matrix
        for verdict in ('PASS_TO_HUMAN', 'ESCALATE_WITH_WAIVERS', 'BLOCK'):
            audit = _audit() if verdict == 'ESCALATE_WITH_WAIVERS' else _audit(verdict=verdict, findings=[], waivers=[])
            if verdict == 'BLOCK':
                audit['findings'] = [dict(_audit()['findings'][0], severity='P0', waiver_id=None)]
                audit['integrity_checks']['no_margin_cliff'] = True
            for complete in (True, False):
                layer = _layer0()
                if not complete:
                    layer['nodes'][-1]['covered_works'] = ['W_digital']
                original = build_manifest(layer, audit, MODELS)
                view = evaluate_signoff_ssot(original, audit)
                manifest = bind_signoff_state(original, view)
                decision = evaluate_human_decision(
                    manifest, 'APPROVE_TAPEOUT', verified_hardware_signature=True, override_reviewer_block=True,
                    override_reason='synthetic adjudication', accepted_waiver_ids=(
                        manifest['required_waiver_ids'] + manifest['layer1_reviewer']['p0_ids']))
                self.assertEqual(decision['allowed'], complete)
                if not complete:
                    self.assertEqual(manifest['escalation_state'], 'BLOCKED_PENDING_CHECKS')
                    self.assertIsNone(_decision_matrix(manifest)['APPROVE_TAPEOUT']['effect_if_signed'])
                for state in ('BLOCKED_LAYER0', 'BLOCKED_PENDING_CHECKS', 'unexpected'):
                    self.assertFalse(evaluate_human_decision(
                        dict(original, escalation_state=state), 'APPROVE_TAPEOUT', verified_hardware_signature=True,
                        accepted_waiver_ids=original['required_waiver_ids'])['allowed'])

    def test_stage_waiver_visible_and_requires_acceptance(self):
        from prism_runtime.review_sheet import evaluate_signoff_ssot, hg2_review_md
        layer = _layer0()
        layer['nodes'][-1]['drc'] = 'WAIVED (missing layer, owner decision)'
        wid = 'WAIVER-STAGE-I_sensor-drc'
        layer['stage_waiver_ids'] = [wid]
        audit = _audit(verdict='PASS_TO_HUMAN', findings=[], waivers=[])
        manifest = build_manifest(layer, audit, MODELS)
        view = evaluate_signoff_ssot(manifest, audit)
        self.assertEqual(view['overall_status'], 'READY_WITH_WAIVERS')
        self.assertIn(wid, hg2_review_md(manifest, audit))
        self.assertFalse(evaluate_human_decision(manifest, 'APPROVE_TAPEOUT', verified_hardware_signature=True)['allowed'])
        self.assertTrue(evaluate_human_decision(manifest, 'APPROVE_TAPEOUT', verified_hardware_signature=True,
                                                accepted_waiver_ids=[wid])['allowed'])
        layer.pop('stage_waiver_ids')
        with self.assertRaises(ValueError):
            build_manifest(layer, audit, MODELS)

    def test_cpu_remaining_is_independent_of_unmeasured_charges(self):
        from prism_runtime.review_sheet import evaluate_signoff_ssot, hg2_review_md
        layer0 = _layer0(all_ok=False)
        ledger = layer0['budget_accounting']
        ledger.update(max_cpu_minutes=10, spent_cpu_minutes=9, usage_verified=False, spent_usd_cents=0)
        audit = _audit(verdict='BLOCK', findings=[], waivers=[])
        manifest = build_manifest(layer0, audit, MODELS)
        budget = evaluate_signoff_ssot(manifest, audit)['budget']
        self.assertIn('利用額未確認', hg2_review_md(manifest, audit))
        self.assertEqual(budget['remaining_pct'], 10)
        self.assertIsNone(budget['remaining_usd_cents'])
        ledger['usage_verified'] = True
        measured = evaluate_signoff_ssot(build_manifest(layer0, audit, MODELS), audit)['budget']
        self.assertEqual(measured['remaining_usd_cents'], ledger['hard_cap_usd_cents'])

    def test_integrity_warning_visible_even_with_malformed_links_at_layer0_stop(self):
        from prism_runtime.review_sheet import hg2_review_md
        for links in (7, {'no_margin_cliff': 7}, {'no_margin_cliff': [None]}):
            audit = _audit(verdict='BLOCK', findings=[], waivers=[])
            audit['integrity_finding_ids'] = links
            manifest = build_manifest(_layer0(all_ok=False, hard_blockers=['must_C01_failed']), audit, MODELS)
            self.assertEqual(manifest['escalation_state'], 'BLOCKED_LAYER0')
            header = hg2_review_md(manifest, audit).split('## 0.')[0]
            self.assertIn('TAPEOUT BLOCKED', header)
            self.assertIn('no_margin_cliff', header)
            self.assertIn('integrity_finding_ids', header)

        audit = _audit(verdict='PASS_TO_HUMAN', waivers=[])
        audit['findings'][0].update(severity='P2', waiver_id=None)
        audit['integrity_checks']['hg1_oracle_intact'] = False
        audit['integrity_finding_ids'] = {'hg1_oracle_intact': ['F-01']}
        manifest = build_manifest(_layer0(), audit, MODELS)
        header = hg2_review_md(manifest, audit).split('## 0.')[0]
        for token in ('hg1_oracle_intact', 'F-01', 'ci_signoff.json#C-01', 'hg1_freeze_intact'):
            self.assertIn(token, header)

    def test_negative_integrity_needs_evidence_for_each_flag(self):
        for key in _audit()['integrity_checks']:
            clean = _audit(verdict='PASS_TO_HUMAN', findings=[], waivers=[])
            clean['integrity_checks'][key] = False
            with self.assertRaisesRegex(ValueError, 'negative integrity'):
                build_manifest(_layer0(all_ok=True), clean, MODELS)
            supported = _audit()
            supported['integrity_checks'][key] = False
            supported['integrity_finding_ids'] = {key: ['not-present']}
            with self.assertRaisesRegex(ValueError, 'negative integrity'):
                build_manifest(_layer0(all_ok=True), supported, MODELS)
            supported['integrity_finding_ids'] = {k: ['F-01'] for k, value in supported['integrity_checks'].items() if not value}
            self.assertEqual(build_manifest(_layer0(all_ok=True), supported, MODELS)['escalation_state'], 'READY_WITH_WAIVERS')

    def test_schema_and_dossier_keep_layer0_stop(self):
        from prism_core.schemas import validate_structured_output
        audit = _audit(verdict='BLOCK', findings=[], waivers=[])
        layer0 = _layer0(all_ok=False, hard_blockers=['must_C01_failed'])
        self.assertFalse(validate_structured_output('hg2_reviewer_audit', audit)['valid'])
        self.assertTrue(validate_structured_output('hg2_reviewer_audit', audit, layer0=layer0)['valid'])
        self.assertEqual(build_manifest(layer0, audit, MODELS)['escalation_state'], 'BLOCKED_LAYER0')
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            src, l0 = Path(directory) / 'audit.json', Path(directory) / 'layer0.json'
            src.write_bytes(canonical(audit))
            l0.write_bytes(canonical(layer0))
            cmd = ['schema', '--validate', 'hg2_reviewer_audit', '--input', str(src), '--json']
            self.assertEqual(main(cmd), 1)
            self.assertEqual(main([*cmd, '--layer0', str(l0)]), 0)
            self.assertFalse(validate_structured_output('hg2_reviewer_audit', {**audit, 'candidate_id': 'other'}, layer0=layer0)['valid'])
        supported = _audit()
        supported['integrity_checks']['physical_sanity_ok'] = False
        self.assertFalse(validate_structured_output('hg2_reviewer_audit', supported)['valid'])
        supported['integrity_finding_ids']['physical_sanity_ok'] = ['F-01']
        self.assertTrue(validate_structured_output('hg2_reviewer_audit', supported)['valid'])

    def test_waiver_escalation_requires_full_acceptance_and_hardware_signature(self):
        manifest = build_manifest(_layer0(), _audit(), MODELS)
        self.assertEqual(manifest['schema'], MANIFEST_SCHEMA)
        self.assertEqual(manifest['approval_authority'], APPROVAL_AUTHORITY)
        self.assertIs(manifest['can_approve_from_file'], False)
        self.assertNotIn('layer2_human', manifest)
        self.assertEqual(manifest['escalation_state'], 'READY_WITH_WAIVERS')
        self.assertEqual(manifest['required_waiver_ids'], ['W-01'])
        self.assertTrue(canonical(manifest))

        # Unsigned hardware approval is always denied (HG2.lean `no_unsigned`).
        unsigned = evaluate_human_decision(manifest, 'APPROVE_TAPEOUT', accepted_waiver_ids=['W-01'],
                                           verified_hardware_signature=False)
        self.assertFalse(unsigned['allowed'])
        self.assertIsNone(unsigned['effect'])

        # Missing required waiver blocks APPROVE_TAPEOUT even with hardware signature.
        missing = evaluate_human_decision(manifest, 'APPROVE_TAPEOUT', accepted_waiver_ids=[],
                                          verified_hardware_signature=True)
        self.assertFalse(missing['allowed'])

        # Explicit full waiver acceptance + hardware signature yields Lean `Ship`.
        ship = evaluate_human_decision(manifest, 'APPROVE_TAPEOUT', accepted_waiver_ids=['W-01'],
                                       verified_hardware_signature=True)
        self.assertTrue(ship['allowed'])
        self.assertEqual(ship['lean_choice'], 'Ship')
        self.assertEqual(ship['effect'], 'Ship')
        self.assertFalse(ship['override_recorded'])

    def test_layer0_hard_fail_can_never_be_waived_or_overridden(self):
        l0 = _layer0(all_ok=False, hard_blockers=['must_C01_failed'])
        audit = _audit(verdict='BLOCK', findings=[
            {'id': 'F-00', 'severity': 'P0', 'node': 'W_analog', 'category': 'Must Fail',
             'evidence_ref': 'ci_signoff.json#C-01', 'summary': 'C-01 failed', 'waiver_id': None},
        ], waivers=[])
        manifest = build_manifest(l0, audit, MODELS)
        self.assertEqual(manifest['escalation_state'], 'BLOCKED_LAYER0')

        denied = evaluate_human_decision(
            manifest, 'APPROVE_TAPEOUT', accepted_waiver_ids=['F-00'],
            override_reviewer_block=True, override_reason='trying to bypass layer0',
            verified_hardware_signature=True,
        )
        self.assertFalse(denied['allowed'])
        self.assertIsNone(denied['effect'])

        # ECO_ROLLBACK_TO_HG1 maps to Lean `EarlyPivot` -> `NextEpoch` when !ready && pivot_counterexample.
        eco = evaluate_human_decision(manifest, 'ECO_ROLLBACK_TO_HG1', pivot_counterexample=True,
                                      verified_hardware_signature=True)
        self.assertTrue(eco['allowed'])
        self.assertEqual(eco['lean_choice'], 'EarlyPivot')
        self.assertEqual(eco['effect'], 'NextEpoch')

        # Forged all_can_tapeout=True with failing node is rejected fail-closed.
        forged = deepcopy(l0)
        forged['all_can_tapeout'] = True
        with self.assertRaisesRegex(ValueError, 'all_can_tapeout'):
            build_manifest(forged, audit, MODELS)

    def test_reviewer_block_override_allowed_only_when_layer0_passes(self):
        audit = _audit(verdict='BLOCK', findings=[
            {'id': 'F-P0', 'severity': 'P0', 'node': 'W_analog', 'category': 'Sanity',
             'evidence_ref': 'visuals/layout_top.png', 'summary': 'Suspected false positive', 'waiver_id': None},
        ], waivers=[])
        manifest = build_manifest(_layer0(all_ok=True), audit, MODELS)
        self.assertEqual(manifest['escalation_state'], 'BLOCKED_REVIEWER')

        # Without explicit override + reason + covering F-P0, Ship is denied.
        blocked = evaluate_human_decision(manifest, 'APPROVE_TAPEOUT', verified_hardware_signature=True)
        self.assertFalse(blocked['allowed'])

        # With Layer-0 PASS + explicit override + reason + F-P0 accepted, Ship is recorded with override_sha256.
        overridden = evaluate_human_decision(
            manifest, 'APPROVE_TAPEOUT', accepted_waiver_ids=['F-P0'],
            override_reviewer_block=True, override_reason='Verified manually in KLayout; dummy fill region only',
            verified_hardware_signature=True,
        )
        self.assertTrue(overridden['allowed'])
        self.assertEqual(overridden['effect'], 'Ship')
        self.assertTrue(overridden['override_recorded'])
        self.assertEqual(len(overridden['override_sha256']), 64)

    def test_scrap_and_rebuild_and_cross_vendor_and_verdict_rules(self):
        clean_audit = _audit(verdict='PASS_TO_HUMAN', findings=[], waivers=[])
        manifest = build_manifest(_layer0(), clean_audit, MODELS)
        self.assertEqual(manifest['escalation_state'], 'READY_FOR_HUMAN')

        scrap = evaluate_human_decision(manifest, 'SCRAP_AND_REBUILD', verified_hardware_signature=True)
        self.assertTrue(scrap['allowed'])
        self.assertEqual(scrap['lean_choice'], 'NextEpoch')
        self.assertEqual(scrap['effect'], 'NextEpoch')
        self.assertTrue(scrap['fallback_archived'])

        same_vendor = {**MODELS, 'prism-reviewer': 'google-ai-ultra/gemini-3.1-pro:high'}
        with self.assertRaisesRegex(ValueError, 'independent reviewer'):
            build_manifest(_layer0(), {**clean_audit, 'reviewer_model': same_vendor['prism-reviewer']}, same_vendor)

        with self.assertRaisesRegex(ValueError, 'PASS_TO_HUMAN'):
            build_manifest(_layer0(), _audit(verdict='PASS_TO_HUMAN'), MODELS)

    def test_deterministic_reviewer_audit_and_hg2_dossier_rendering(self):
        audit = _audit()
        manifest = build_manifest(_layer0(), audit, MODELS)
        review_md = hg2_reviewer_audit(manifest, audit)
        dossier_md = hg2_dossier(manifest, audit, fallback_comparison='Power -18% vs cand_001',
                                 rationale='Selected inverter OTA for 1.08V headroom <script>bad</script>')

        for sec in ('## 0.', '## 1.', '## 2.', '## 3.'):
            self.assertIn(sec, review_md)
        for sec in ('## 0.', '## 1.', '## 2.', '## 3.', '## 4.', '## 5.', '## 6.'):
            self.assertIn(sec, dossier_md)
        self.assertNotIn('<script>', review_md)
        self.assertNotIn('<script>', dossier_md)
        self.assertIn('W_analog', dossier_md)
        self.assertIn('W_digital', dossier_md)
        self.assertIn('25.00 units', dossier_md)
        self.assertIn('16.20 units', dossier_md)
        self.assertIn('8.80 units', dossier_md)
        self.assertNotIn('$', dossier_md)
        self.assertIn('条件付き承認は禁止', dossier_md)
        self.assertIn('SCRAP_AND_REBUILD', dossier_md)

    def test_cli_hg2_dossier_writes_manifest_audit_and_dossier(self):
        with TemporaryDirectory(prefix='prism-hg2-cli-') as td:
            base = Path(td)
            (base / 'l0.json').write_bytes(canonical(_layer0()))
            (base / 'audit.json').write_bytes(canonical(_audit()))
            (base / 'prism.json').write_bytes(canonical({'models': MODELS}))
            out_dir = base / 'out'
            buf = StringIO()
            with redirect_stdout(buf):
                rc = main(['hg2-dossier', '--layer0', str(base / 'l0.json'),
                           '--audit', str(base / 'audit.json'), '--models', str(base / 'prism.json'),
                           '--output', str(out_dir), '--json'])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload['escalation_state'], 'READY_WITH_WAIVERS')
            self.assertIs(payload['can_approve_from_file'], False)
            self.assertTrue((out_dir / 'hg2_manifest.json').is_file())
            self.assertTrue((out_dir / 'REVIEWER_AUDIT.md').is_file())
            self.assertTrue((out_dir / 'HG2_DOSSIER.md').is_file())
            self.assertTrue((out_dir / 'HG2_REVIEW.md').is_file())
            self.assertTrue((out_dir / 'hg2_review.html').is_file())

    def test_human_first_review_sheets_exclude_hashes_and_compile_html_with_svgs(self):
        import re
        from prism_runtime.review_sheet import (
            compile_review_html,
            hg1_review_md,
            hg2_review_md,
            render_budget_breakdown_svg,
            render_dag_topology_svg,
            render_margin_heatmap_svg,
            render_schematic_svg,
            render_waveform_svg,
        )
        manifest = build_manifest(_layer0(), _audit(), MODELS)
        hg1_md = hg1_review_md(
            project='GF180MCU Hybrid LDO',
            target_pdk='wafer.space Run 3 / gf180mcuD',
            goal='1.2V OCL 並列ハイブリッド LDO',
            prioritize='過渡応答・PSRR・LCO ゼロ',
            accept_tradeoff='デジタル面積は 55,000 um2 まで許容',
            delegate_scope='回路トポロジ選定・サイジング',
            locked_scope='外部パッド・契約 Must・総予算',
            feasibility_summary='9-PVT 最悪コーナーで 14 mA 供給を確認済み',
            contracts=[{'target': 'W_analog', 'must': 'PM >= 50 deg', 'objective': 'PSRR 最小化', 'test_method': 'ngspice AC'}],
            limitations=['ボンドワイヤ 2 nH は Gate-3 PEX で検証'],
            compute_budget={'hard_cap_usd_cents': 5000, 'max_cpu_minutes': 360, 'reserve_pct': 15, 'warn_pct': 80, 'stop_pct': 100},
            abort_policy={'stagnation_limit': 3, 'physical_impossibility_pct': 30},
        )
        hg2_md = hg2_review_md(manifest, _audit())
        for doc in (hg1_md, hg2_md):
            self.assertIsNone(re.search(r'[0-9a-f]{64}', doc), 'Human review sheet must not expose raw SHA-256 hex')
        visuals = {
            'hg1_block_diagram.svg': render_schematic_svg({'title': 'Top', 'blocks': [{'id': 'a', 'label': 'A', 'x': 10, 'y': 10, 'w': 80, 'h': 40}], 'wires': []}),
            'hg1_budget_breakdown.svg': render_budget_breakdown_svg([{'label': 'Area', 'value': 269620, 'limit': 640000, 'unit': 'um2'}]),
            'hg1_dag_topology.svg': render_dag_topology_svg(['W_analog', 'W_digital'], 'I_top'),
            'hg2_margin_dashboard.svg': render_margin_heatmap_svg([{'name': 'PM', 'measured': 100, 'limit': 50, 'direction': 'min', 'unit': 'deg', 'status': 'PASS'}]),
            'hg2_worst_waveforms.svg': render_waveform_svg({'title': 'Step', 'points': [[0, 1200], [100, 1135], [500, 1200]], 'nominal': 1200, 'limit_low': 1080, 'limit_high': 1320}),
        }
        for svg in visuals.values():
            self.assertTrue(svg.startswith('<svg '))
            self.assertTrue(svg.endswith('</svg>'))
        html_doc = compile_review_html('【HG2】<script>alert(1)</script>', hg2_md, visuals, manifest)
        self.assertNotIn('<script>alert(1)</script>', html_doc)
        self.assertIn('<figure class="visual"><svg ', html_doc)
        self.assertIn('class="manifest-drawer"', html_doc)

    def test_xschem_svg_renderer_escapes_xml_and_draws_junctions(self):
        from prism_runtime.xschem_svg import normalize_xschem_render, render_xschem_svg

        raw = {
            'bbox': [-40.0, -40.0, 120.0, 80.0],
            'lines': [[4, -20.0, 0.0, 20.0, 0.0]],
            'boxes': [[5, -2.0, -2.0, 2.0, 2.0, 1]],
            'polys': [[4, 1, [0.0, 0.0, 10.0, 5.0, 0.0, 10.0]]],
            'arcs': [[4, 10.0, 10.0, 12.0, 0.0, 90.0, 0], [4, 30.0, 10.0, 6.0, 0.0, 360.0, 1]],
            'wires': [[0.0, 0.0, 100.0, 0.0, False, 'VOUT<1>', 'w0'], [50.0, 0.0, 50.0, 50.0, False, '', 'w1']],
            'texts': [{'s': '<script>bad</script>', 'x': 10.0, 'y': 20.0, 'rot': 0, 'flip': 0, 'size': 10.0,
                       'layer': 3, 'hc': False, 'vc': False, 'bold': False, 'italic': False}],
            'insts': [{'id': 'X1'}],
            'missing': [],
        }
        norm = normalize_xschem_render(raw, title='Top <sch>')
        svg = render_xschem_svg(norm)
        from prism_runtime.review_figures import safe_svg
        self.assertIn('<pattern ', safe_svg(svg))
        self.assertTrue(svg.startswith('<svg '))
        self.assertTrue(svg.endswith('</svg>'))
        self.assertNotIn('<script>bad</script>', svg)
        self.assertIn('&lt;script&gt;bad&lt;/script&gt;', svg)
        self.assertIn('<polygon ', svg)
        self.assertIn('A 12.0 12.0 0 0 0', svg)
        # T-junction at (50.0, 0.0) should produce a junction dot.
        self.assertIn('cx="50.0" cy="0.0"', svg)

    def test_pdr_trr_plot_plan_and_signature_plots_enforce_anti_hacking_invariants(self):
        from prism_runtime.review_sheet import (
            PLOT_CATALOG,
            PLOT_PLAN_SCHEMA,
            hg1_review_md,
            hg2_review_md,
            render_signature_plot_svg,
            validate_plot_plan,
            verify_plot_bundle,
        )

        self.assertIn('capless_ldo', PLOT_CATALOG)
        self.assertIn('bgr', PLOT_CATALOG)
        self.assertIn('dsm_adc', PLOT_CATALOG)

        plan = validate_plot_plan({
            'schema': PLOT_PLAN_SCHEMA,
            'plots': [
                {
                    'id': 'ldo_bode',
                    'block': 'Capless LDO',
                    'title': 'Open-Loop Bode Plot',
                    'plot_type': 'open_loop_bode',
                    'x_axis': 'Freq (Hz, log)',
                    'y_axis': 'Gain (dB), Phase (deg)',
                    'sweep_conditions': 'I_load=0.1..50mA x C_L=0..100pF, all PVT',
                    'spec_overlay': 'PM >= 50 deg forbidden zone',
                    'x_range': [10.0, 1e8],
                    'y_range': [-40.0, 100.0],
                    'y2_range': [0.0, 180.0],
                },
                {
                    'id': 'mc_hist',
                    'block': 'BGR',
                    'title': 'Vref MC Histogram',
                    'plot_type': 'mc_histogram',
                    'x_axis': 'Vref (mV)',
                    'y_axis': 'Count',
                    'sweep_conditions': 'MC N=200',
                    'spec_overlay': '+-1.5% limits',
                },
            ],
        })

        # Missing required plots or missing worst-case trace fails closed.
        missing_issues = verify_plot_bundle(plan, {})
        self.assertEqual(len(missing_issues), 2)
        no_worst = verify_plot_bundle(plan, {
            'ldo_bode': {'kind': 'bode', 'traces': [{'points': [[10, 60, 90], [1e6, 0, 62]], 'typ': True}]},
            'mc_hist': {'kind': 'histogram', 'bins': [[1195, 5], [1200, 40], [1205, 6]]},
        })
        self.assertEqual(len(no_worst), 1)
        self.assertIn('worst-case', no_worst[0])

        bode_data = {
            'kind': 'bode',
            'title': 'Capless LDO Bode <test>',
            'x_range': [10.0, 1e8],
            'y_range': [-40.0, 100.0],
            'y2_range': [0.0, 180.0],
            'pm_limit_deg': 50.0,
            'traces': [
                {'label': 'tt/27C', 'typ': True, 'points': [[10, 75, 175], [1e6, 0, 98], [1e8, -30, 45]]},
                {'label': 'ss/125C 0.1mA 100pF', 'worst': True, 'points': [[10, 82, 170], [8e5, 0, 38.5], [1e8, -35, 12]]},
            ],
            'annotations': ['WORST PM = 38.5 deg', 'Corner: ss/125C 0.1mA 100pF'],
        }
        hist_data = {
            'kind': 'histogram',
            'title': 'BGR Vref MC N=200',
            'x_label': 'Vref (mV)',
            'bins': [[1190, 4], [1200, 50], [1210, 5]],
            'spec_x_lines': [{'x': 1185, 'label': '-1.5%'}, {'x': 1215, 'label': '+1.5%'}],
            'annotations': ['3sigma = +-1.1%'],
        }
        xy_data = {
            'kind': 'xy',
            'log_x': True,
            'title': 'DSM FFT Spectrum',
            'x_range': [100.0, 1e6],
            'y_range': [-140.0, 0.0],
            'shaded_x_band': [100.0, 20000.0],
            'spec_lines': [{'y': -80.0, 'forbid': 'above', 'label': 'Noise Floor'}],
            'traces': [
                {'label': 'ss/125C', 'worst': True, 'points': [[100, -110], [1000, -1], [20000, -105], [1e6, -45]]},
                {'label': 'cand_001', 'archive': True, 'points': [[100, -102], [1000, -1], [20000, -98], [1e6, -40]]},
            ],
            'annotations': ['SNDR = 78.4 dB'],
        }
        self.assertEqual(verify_plot_bundle(plan, {'ldo_bode': bode_data, 'mc_hist': hist_data}), [])
        for data in (bode_data, hist_data, xy_data):
            svg = render_signature_plot_svg(data)
            self.assertTrue(svg.startswith('<svg '))
            self.assertTrue(svg.endswith('</svg>'))
            self.assertNotIn('<test>', svg)

        # PDR (HG1) & TRR (HG2) use industry terminology with Typ vs Worst-Case and Plot Plan.
        pdr = hg1_review_md(
            project='GF180 LDO', target_pdk='gf180mcuD', goal='Capless LDO',
            prioritize='Stability', accept_tradeoff='Area', delegate_scope='Sizing', locked_scope='Spec',
            feasibility_summary='Verified',
            contracts=[{'block': 'LDO', 'parameter': 'PM', 'hard_spec': '>= 50 deg', 'opt_target': '>= 60 deg', 'verification_conditions': 'All PVT'}],
            limitations=[],
            compute_budget={'hard_cap_usd_cents': 5000, 'max_cpu_minutes': 360, 'reserve_pct': 15, 'warn_pct': 80, 'stop_pct': 100},
            abort_policy={'stagnation_limit': 3, 'physical_impossibility_pct': 30},
            plot_plan=plan,
        )
        self.assertIn('[HG1] Architecture & Spec Freeze Review', pdr)
        self.assertIn('3.2 Required Signoff Plots Freeze', pdr)
        self.assertIn('Open-Loop Bode Plot', pdr)

        manifest = build_manifest(_layer0(), _audit(), MODELS)
        trr = hg2_review_md(
            manifest, _audit(),
            scorecard=[{'block': 'LDO', 'name': 'PM', 'unit': 'deg', 'direction': 'min', 'limit': 50, 'typ': 99.6, 'measured': 38.5, 'corner': 'ss/125C', 'status': 'FAIL'}],
            signature_plots=[{'block': 'LDO', 'title': 'Bode', 'filename': 'ldo_bode.svg', 'sweep': 'All PVT', 'worst_summary': '38.5 deg', 'checkpoint': 'Check RHPZ'}],
            soa_summary='All FETs in saturation',
        )
        self.assertIn('[HG2] Pre-Tapeout Signoff Review', trr)
        self.assertIn('Typ（記録時のみ）', trr)
        self.assertNotIn('Typ (`tt/27°C`)', trr)
        self.assertIn('Operating Point & SOA Check', trr)
        self.assertIn('🔴 FAIL', trr)

    def test_ssot_evaluator_blocks_tapeout_on_hard_blocker_or_pending_coverage_and_fixes_html_bugs(self):
        from prism_runtime.review_sheet import (
            compile_review_html,
            evaluate_signoff_ssot,
            format_physical_margin,
            hg2_review_md,
            render_signature_plot_svg,
        )

        # Physical unit margin formatting (no meaningless % on deg, dB, or DRC violations)
        self.assertEqual(format_physical_margin({'measured': 38.5, 'limit': 50.0, 'direction': 'min', 'unit': 'deg'}), ('-11.5°', 'fail'))
        self.assertEqual(format_physical_margin({'measured': 84.0, 'limit': 45.0, 'direction': 'min', 'unit': 'dB'}), ('+39.0 dB', 'pass'))
        self.assertEqual(format_physical_margin({'measured': 0, 'limit': 0, 'direction': 'max', 'unit': 'err'}), ('0 violations', 'pass'))
        self.assertEqual(format_physical_margin({'measured': 13.73, 'limit': 10.0, 'direction': 'min', 'unit': 'mA'})[0], '+3.73 mA (+37.3%)')

        manifest = build_manifest(_layer0(), _audit(), MODELS)
        scorecard = [
            {'block': 'LDO', 'name': 'Phase Margin', 'unit': 'deg', 'direction': 'min', 'limit': 50.0,
             'typ': 99.6, 'measured': 38.5, 'corner': 'ss/125C 0.1mA 100pF', 'spec_tier': 'hard'},
            {'block': 'LDO', 'name': 'PSRR @ 1MHz |dB|', 'unit': 'dB', 'direction': 'min', 'limit': 35.0,
             'typ': 45.1, 'measured': 33.0, 'corner': 'ss/125C', 'spec_tier': 'target'},
        ]
        coverage = [
            {'test': 'AC Stability', 'planned': 45, 'executed': 9, 'failed': 1, 'required': True},
            {'test': 'Monte Carlo', 'planned': 200, 'executed': 0, 'failed': 0, 'required': True},
        ]
        pending = [{'id': 'PND-TOP', 'category': 'Full-Chip Integration', 'summary': 'Top DRC/LVS/EM/IR pending'}]
        ssot = evaluate_signoff_ssot(
            manifest, _audit(),
            scorecard=scorecard, coverage=coverage, pending_checks=pending,
            waivable_risks=[], attempt_budget={'used': 3, 'max': 3},
        )
        # Hard Blocker + Pending Check MUST force TAPEOUT_BLOCKED & disable APPROVE_TAPEOUT!
        self.assertEqual(ssot['overall_status'], 'TAPEOUT_BLOCKED')
        self.assertFalse(ssot['tapeout_allowed'])
        self.assertFalse(ssot['allowed_actions']['APPROVE_TAPEOUT']['available'])
        self.assertTrue(ssot['allowed_actions']['REJECT_TO_ITERATE']['recommended'])
        self.assertTrue(ssot['budget']['attempts_exhausted'])
        self.assertGreaterEqual(len(ssot['hard_blockers']), 1)
        self.assertGreaterEqual(len(ssot['pending_checks']), 2)
        # Target miss must NOT create a Hard Blocker!
        self.assertFalse(any('PSRR' in b['summary'] for b in ssot['hard_blockers']))

        md = hg2_review_md(manifest, _audit(), scorecard=scorecard, coverage=coverage,
                           pending_checks=pending, waivable_risks=[], attempt_budget={'used': 3, 'max': 3}, ssot=ssot)
        self.assertIn('TAPEOUT BLOCKED', md)
        self.assertIn('APPROVE TAPEOUT（UNAVAILABLE）', md)
        self.assertNotIn('確実に出荷可能', md)

        # Left-aligned annotation box must stay clamped inside the 720px SVG viewport!
        psrr_svg = render_signature_plot_svg({
            'kind': 'xy', 'log_x': True, 'title': 'PSRR', 'x_range': [100.0, 1e8], 'y_range': [-110.0, 0.0],
            'stamp_align': 'left',
            'traces': [{'worst': True, 'points': [[100.0, -90.0], [1e6, -45.0], [1e8, -20.0]]}],
            'annotations': ['WORST @1MHz = -44.8 dB (ss/125C 25mA 100pF)'],
        })
        import re
        rect_m = re.search(r'<rect x="([0-9.]+)" y="[0-9.]+" width="([0-9.]+)" height="[0-9.]+" rx="6"', psrr_svg)
        self.assertIsNotNone(rect_m)
        bx, bw = float(rect_m.group(1)), float(rect_m.group(2))
        self.assertGreaterEqual(bx, 58.0)
        self.assertLessEqual(bx + bw, 700.0)

        # HTML table with escaped pipe in parameter name must preserve exact 9 columns (never split into 11)!
        html = compile_review_html('[HG2] Test', md, {}, manifest, ssot=ssot)
        self.assertIn('decision-hero blocked', html)
        self.assertIn('<nav class="toc"', html)
        self.assertIn('&quot;tapeout_allowed&quot;: false', html)
        psrr_row = [r for r in re.findall(r'<tr>.*?</tr>', html) if 'PSRR @ 1MHz' in r]
        self.assertEqual(len(psrr_row), 1)
        self.assertEqual(psrr_row[0].count('<td>'), 9)

    def test_pending_node_stages_block_manifest_and_cli_auto_renders_svgs_and_macro_artifacts(self):
        from prism_runtime.review_sheet import evaluate_signoff_ssot, render_dag_topology_svg

        # BUG-01a: Claiming can_tapeout=True while DRC/LVS/PEX is PENDING_G3 must fail closed!
        forged_pnd = deepcopy(_layer0())
        forged_pnd['nodes'][0]['drc'] = 'PENDING_G3'
        with self.assertRaisesRegex(ValueError, 'incomplete/failed stages'):
            build_manifest(forged_pnd, _audit(), MODELS)

        # BUG-01b: Honest can_tapeout=False with PENDING_G3 (0 hard fails) -> BLOCKED_PENDING_CHECKS
        honest_pnd = deepcopy(_layer0(all_ok=False))
        honest_pnd['must_checks'][0]['passed'] = True
        honest_pnd['nodes'][0]['drc'] = 'PENDING_G3'
        honest_pnd['nodes'][2]['pex_post_sim'] = 'PENDING_G3'
        blk_audit = _audit(verdict='BLOCK', findings=[], waivers=[])
        m_pnd = build_manifest(honest_pnd, blk_audit, MODELS)
        self.assertEqual(m_pnd['escalation_state'], 'BLOCKED_PENDING_CHECKS')
        denied = evaluate_human_decision(m_pnd, 'APPROVE_TAPEOUT', verified_hardware_signature=True)
        self.assertFalse(denied['allowed'])
        ssot_pnd = evaluate_signoff_ssot(m_pnd, blk_audit)
        self.assertEqual(ssot_pnd['overall_status'], 'TAPEOUT_BLOCKED')
        self.assertTrue(any(p['id'].startswith('PND-NODE-') for p in ssot_pnd['pending_checks']))

        # BUG-04, BUG-05, BUG-07: CLI auto-derives scorecard/Near-Cliff, embeds SVGs, and writes Macro priors
        wave_svg = render_dag_topology_svg(
            ['W_analog', 'W_digital', 'W_power', 'W_top'],
            work_waves=[['W_analog', 'W_digital', 'W_power'], ['W_top']],
        )
        self.assertIn('WAVE 1', wave_svg)
        self.assertIn('WAVE 2', wave_svg)

        with TemporaryDirectory(prefix='prism-hg2-macro-') as td:
            base = Path(td)
            (base / 'l0.json').write_bytes(canonical(_layer0()))
            (base / 'audit.json').write_bytes(canonical(_audit()))
            (base / 'prism.json').write_bytes(canonical({'models': MODELS}))
            out1 = base / 'ep1'
            buf1 = StringIO()
            with redirect_stdout(buf1):
                rc1 = main([
                    'hg2-dossier', '--layer0', str(base / 'l0.json'),
                    '--audit', str(base / 'audit.json'), '--models', str(base / 'prism.json'),
                    '--output', str(out1), '--json',
                ])
            self.assertEqual(rc1, 0)
            self.assertTrue((out1 / 'macro_compiled_guards.json').is_file())
            self.assertTrue((out1 / 'bayesian_priors.json').is_file())
            self.assertTrue((out1 / 'visuals/hg2_margin_dashboard.svg').is_file())
            html1 = (out1 / 'hg2_review.html').read_text(encoding='utf-8')
            self.assertIn('<svg', html1)
            self.assertIn('Near-Cliff Top 3', (out1 / 'HG2_REVIEW.md').read_text(encoding='utf-8'))

            # Feed Epoch 1 bayesian_priors.json directly into Epoch 2 hg2-dossier!
            out2 = base / 'ep2'
            buf2 = StringIO()
            with redirect_stdout(buf2):
                rc2 = main([
                    'hg2-dossier', '--layer0', str(base / 'l0.json'),
                    '--audit', str(base / 'audit.json'), '--models', str(base / 'prism.json'),
                    '--bayesian-priors', str(out1 / 'bayesian_priors.json'),
                    '--output', str(out2), '--json',
                ])
            self.assertEqual(rc2, 0)
