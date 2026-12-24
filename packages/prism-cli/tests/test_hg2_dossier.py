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
             'drc': 'PASS (0 err / 1 warn)', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': all_ok},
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
        self.assertIn('$25.00', dossier_md)
        self.assertIn('$16.20', dossier_md)
        self.assertIn('$8.80', dossier_md)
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
