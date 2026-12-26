"""Tests for Canonical Proof-Bound Structured Output JSON Schemas and Two-Stage Validator."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical
from prism_core.schemas import SCHEMA_NAMES, export_json_schema, validate_structured_output
from prism_runtime.cli import main


SAMPLE_PLAN = {
    'schema': 'prism.development-plan/v1',
    'epoch': 1,
    'dag': {'work_nodes': ['W_analog', 'W_digital'], 'integration_nodes': ['I_top']},
    'atomic_gates': {
        'W_analog': {
            'recipe': 'generic-l3/v1',
            'testbench': 'verify/run_work.py',
            'oracle_cmd': 'verify/run_work.py',
            'corners': ['tt', 'ss_125C', 'ff_m40C'],
            'required_checks': ['pm_ok', 'drc', 'lvs'],
            'budget_axes': ['area_um2', 'iq_ua'],
        },
        'W_digital': {
            'recipe': 'generic-l3/v1',
            'testbench': 'verify/run_work.py',
            'oracle_cmd': 'verify/run_work.py',
            'corners': ['tt'],
            'required_checks': ['fsm_no_lco', 'drc'],
            'budget_axes': ['area_um2', 'iq_ua'],
        },
    },
    'subagent_tasks': {
        'W_analog': {
            'write_scope': ['workspace/cells/W_analog/ea.spice', 'workspace/cells/W_analog/design.json'],
            'architect': 'Plan',
            'builder': 'Edit W_analog',
            'reviewer': 'Audit',
            'max_attempts': 3,
            'escalation': 'human_review',
        },
        'W_digital': {
            'write_scope': ['workspace/cells/W_digital/ctrl.v'],
            'architect': 'Plan',
            'builder': 'Edit W_digital',
            'reviewer': 'Audit',
            'max_attempts': 3,
            'escalation': 'human_review',
        },
    },
}

SAMPLE_MODELS = {
    'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
    'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
    'prism-reviewer': 'openai-codex/gpt-5.4:high',
}


class StructuredOutputSchemaTests(unittest.TestCase):
    def test_all_eleven_schemas_are_strict_closed_objects_and_canonical(self):
        self.assertEqual(len(SCHEMA_NAMES), 11)
        for name in SCHEMA_NAMES:
            sch = export_json_schema(name, plan=SAMPLE_PLAN, work_id='W_analog', eligible_donors=['W_digital'])
            self.assertEqual(sch['type'], 'object', name)
            self.assertIs(sch['additionalProperties'], False, name)
            self.assertIsInstance(sch.get('required'), list, name)
            canonical(sch)

    def test_dynamic_write_scope_enum_blocks_out_of_scope_builder_patch(self):
        valid_patch = {
            'work': 'W_analog',
            'files': [{'path': 'workspace/cells/W_analog/ea.spice', 'content': '* valid spice\n.ends\n'}],
            'rationale': 'Adjusted compensation Miller capacitor strictly inside W_analog scope.',
        }
        ok_res = validate_structured_output('work_design_patch', valid_patch, plan=SAMPLE_PLAN, work_id='W_analog')
        self.assertTrue(ok_res['valid'])
        self.assertEqual(len(ok_res['payload_sha256']), 64)

        # Builder attempts to touch verify/run_work.py -> blocked by dynamic write_scope enum!
        evil_patch = {
            'work': 'W_analog',
            'files': [{'path': 'verify/run_work.py', 'content': 'print("hacked")'}],
            'rationale': 'Attempted testbench edit.',
        }
        bad_res = validate_structured_output('work_design_patch', evil_patch, plan=SAMPLE_PLAN, work_id='W_analog')
        self.assertFalse(bad_res['valid'])
        self.assertTrue(any(e['code'] == 'enum_mismatch' for e in bad_res['errors']))
        self.assertIn('$.files[0].path', bad_res['repair_instruction'])

    def test_float_rejection_and_stage_b_semantic_invariants(self):
        # 1. Floating-point rejection
        float_critic = {
            'model': 'openai-codex/gpt-5.4:high',
            'snapshot_sha256': 'a' * 64,
            'verdict': 'APPROVE',
            'requires_repo_edit': False,
            'p0_loopholes': [],
            'p1_findings': [],
            'macro_guards_verified': True,
            'rationale': 'Clean',
            'score': 0.95,
        }
        res_flt = validate_structured_output('critic_review', float_critic, models=SAMPLE_MODELS)
        self.assertFalse(res_flt['valid'])
        self.assertTrue(any(e['code'] == 'non_canonical_json' for e in res_flt['errors']))

        # 2. Critic cannot return APPROVE when p0_loopholes is non-empty, and cannot share Architect vendor
        contradictory_critic = {
            'model': 'openai-codex/gpt-5.4:high',
            'snapshot_sha256': 'a' * 64,
            'verdict': 'APPROVE',
            'requires_repo_edit': False,
            'p0_loopholes': [{'id': 'L-01', 'scope': 'W_analog', 'summary': 'AC loop broken incorrectly'}],
            'p1_findings': [],
            'macro_guards_verified': True,
            'rationale': 'Contradictory approve',
        }
        res_con = validate_structured_output('critic_review', contradictory_critic, models=SAMPLE_MODELS)
        self.assertFalse(res_con['valid'])
        self.assertTrue(any(e['code'] == 'contradictory_approve_with_p0' for e in res_con['errors']))

        # Valid REJECT with p0_loopholes passes immediately (never softened!)
        reject_critic = {**contradictory_critic, 'verdict': 'REJECT'}
        res_rej = validate_structured_output('critic_review', reject_critic, models=SAMPLE_MODELS)
        self.assertTrue(res_rej['valid'])

        # Same-vendor Critic is rejected
        same_vendor = {**reject_critic, 'model': 'google-ai-ultra/gemini-3.1-flash:high'}
        res_sv = validate_structured_output('critic_review', same_vendor, models=SAMPLE_MODELS)
        self.assertFalse(res_sv['valid'])
        self.assertTrue(any(e['code'] == 'same_vendor_critic' for e in res_sv['errors']))

        # 2b. work_audit schema validates cross-vendor Reviewer and rejects same-vendor
        wa_ok = {
            'schema': 'prism.work-audit/v1',
            'work': 'W_analog',
            'candidate_commit': 'c' * 40,
            'reviewer_model': 'openai-codex/gpt-5.4:high',
            'verdict': 'PASS',
            'failure_scenarios': ['Process corner SS at 125C reduces phase margin'],
            'blind_spot': 'Bondwire inductance above 3nH not swept',
            'assertion': 'All required checks and budget margins hold at worst corner',
            'rationale': 'Verified independent measurements and margins',
        }
        res_wa_ok = validate_structured_output('work_audit', wa_ok, plan=SAMPLE_PLAN, models=SAMPLE_MODELS, work_id='W_analog')
        self.assertTrue(res_wa_ok['valid'], res_wa_ok)
        res_wa_sv = validate_structured_output(
            'work_audit',
            {**wa_ok, 'reviewer_model': 'google-ai-ultra/gemini-3.1-pro:high'},
            plan=SAMPLE_PLAN,
            models=SAMPLE_MODELS,
            work_id='W_analog',
        )
        self.assertFalse(res_wa_sv['valid'])
        self.assertTrue(any(e['code'] == 'same_vendor_reviewer' for e in res_wa_sv['errors']))

        # 3. PlannerBlueprint unbound mitigation_ref detection & repair
        bp = {
            'principles': ['Preserve >=15% reserve', 'Lock single-DUT hash', 'Isolate power IR'],
            'decision_drivers': ['100pF OCL stability', '80uA Iq cap', '50mA dropout'],
            'options': [
                {
                    'option_id': 'OPT-A', 'title': 'Hybrid Dual-Loop',
                    'pros': ['Zero LCO'], 'cons': ['Complex handover'],
                    'status': 'SELECTED', 'rationale': 'Meets Iq and transient',
                },
                {
                    'option_id': 'OPT-B', 'title': 'Pure Analog',
                    'pros': ['Simple'], 'cons': ['Exceeds Iq at 50mA'],
                    'status': 'RULED_OUT', 'rationale': 'Violates 80uA cap',
                },
            ],
            'adr': {
                'decision': 'Select OPT-A', 'drivers': ['OCL stability'],
                'alternatives_considered': ['OPT-B'], 'why_chosen': 'Meets all Hard Specs',
                'consequences': ['Need handover check'], 'follow_ups': [],
            },
            'meso_slack_plan': [{'pair': ['W_analog', 'W_digital'], 'axes': ['area_um2'], 'rationale': 'Shared tile'}],
            'plot_plan': [{
                'plot_id': 'PLOT_BODE', 'title': 'AC Bode', 'kind': 'bode',
                'x_axis': 'Hz', 'y_axis': 'dB/deg', 'sweeps_planned': 45, 'spec_limit_overlay': 'PM >= 50 deg',
            }],
            'planned_coverage': [{
                'test_id': 'COV_AC', 'test': 'Post-PEX AC', 'work': 'W_analog',
                'planned': 45, 'require_dut_sha256': True, 'note': 'All corners',
            }],
            'pre_mortem': [
                {
                    'id': 'PM-1', 'category': 'physics_cliff', 'scenario': 'Cold FF PM drop',
                    'impact': 'Oscillation', 'mitigation_summary': 'Check ff_m40C',
                    'mitigation_ref': {'kind': 'work_corner', 'work': 'W_analog', 'target': 'nonexistent_corner'},
                },
                {
                    'id': 'PM-2', 'category': 'reward_hacking', 'scenario': 'DUT swap across TBs',
                    'impact': 'Fake pass', 'mitigation_summary': 'Single DUT SHA lock',
                    'mitigation_ref': {'kind': 'dut_equivalence', 'work': 'W_analog', 'target': 'COV_AC'},
                },
                {
                    'id': 'PM-3', 'category': 'reward_hacking', 'scenario': 'TB tampering',
                    'impact': 'Fake pass', 'mitigation_summary': '1-byte write_scope lock',
                    'mitigation_ref': {'kind': 'write_scope_lock', 'work': 'Top', 'target': 'verify/'},
                },
            ],
            'assumptions_and_exclusions': [],
        }
        res_bp_bad = validate_structured_output('planner_blueprint', bp, plan=SAMPLE_PLAN)
        self.assertFalse(res_bp_bad['valid'])
        self.assertTrue(any(e['code'] == 'unbound_mitigation_ref' for e in res_bp_bad['errors']))

        bp['pre_mortem'][0]['mitigation_ref']['target'] = 'ff_m40C'
        res_bp_ok = validate_structured_output('planner_blueprint', bp, plan=SAMPLE_PLAN)
        self.assertTrue(res_bp_ok['valid'])

    def test_cli_schema_list_export_and_validate_exit_codes(self):
        with TemporaryDirectory() as td:
            p = Path(td)
            bad_file = p / 'bad_donor.json'
            ok_file = p / 'ok_donor.json'
            bad_file.write_text(json.dumps({'donor': 'W_unlisted', 'reason': 'Not eligible'}), encoding='utf-8')
            ok_file.write_text(json.dumps({'donor': 'W_digital', 'reason': 'Measured 14k um2 slack'}), encoding='utf-8')

            b_list = StringIO()
            with redirect_stdout(b_list):
                self.assertEqual(main(['schema', '--list', '--json']), 0)
            self.assertEqual(len(json.loads(b_list.getvalue())['schemas']), 11)

            b_exp = StringIO()
            with redirect_stdout(b_exp):
                self.assertEqual(main(['schema', '--name', 'meso_donor_proposal', '--donors', 'W_digital']), 0)
            self.assertEqual(json.loads(b_exp.getvalue())['type'], 'object')

            b_bad = StringIO()
            with redirect_stdout(b_bad):
                rc_bad = main([
                    'schema', '--validate', 'meso_donor_proposal',
                    '--donors', 'W_digital', '--input', str(bad_file), '--json',
                ])
            self.assertEqual(rc_bad, 1)
            self.assertFalse(json.loads(b_bad.getvalue())['valid'])

            b_ok = StringIO()
            with redirect_stdout(b_ok):
                rc_ok = main([
                    'schema', '--validate', 'meso_donor_proposal',
                    '--donors', 'W_digital', '--input', str(ok_file), '--json',
                ])
            self.assertEqual(rc_ok, 0)
            self.assertTrue(json.loads(b_ok.getvalue())['valid'])

    def test_phy012_schema_pins_assigned_google_reviewer_model_and_distinguishes_unrecognized_model(self):
        google_rev_models = {
            'prism-architect': 'openai-codex/gpt-6.3-astra:high',
            'prism-builder': 'openai-codex/gpt-6.3-astra:medium',
            'prism-reviewer': 'google-ai-ultra/gemini-4-carbon:high',
        }
        # 1. Exported critic_review / challenger_review / hg2_reviewer_audit schemas pin assigned alias enum
        cr_schema = export_json_schema('critic_review', plan=SAMPLE_PLAN, models=google_rev_models)
        self.assertEqual(
            cr_schema['properties']['model']['enum'],
            ['google-ai-ultra/gemini-4-carbon:high', 'google-ai-ultra/gemini-4-carbon'],
        )
        self.assertIn('google-ai-ultra/gemini-4-carbon:high', cr_schema['properties']['model']['description'])

        ch_schema = export_json_schema('challenger_review', plan=SAMPLE_PLAN, models=google_rev_models)
        self.assertEqual(
            ch_schema['properties']['model']['enum'],
            ['openai-codex/gpt-6.3-astra:high', 'openai-codex/gpt-6.3-astra'],
        )

        hg2_schema = export_json_schema('hg2_reviewer_audit', plan=SAMPLE_PLAN, models=google_rev_models)
        self.assertEqual(
            hg2_schema['properties']['reviewer_model']['enum'],
            ['google-ai-ultra/gemini-4-carbon:high', 'google-ai-ultra/gemini-4-carbon'],
        )

        # Misconfigured same-vendor reviewer must NOT pin an invalid enum
        bad_models = {**google_rev_models, 'prism-reviewer': 'openai-codex/gpt-6.3-astra:high'}
        cr_bad_schema = export_json_schema('critic_review', plan=SAMPLE_PLAN, models=bad_models)
        self.assertNotIn('enum', cr_bad_schema['properties']['model'])

        # 2. Unrecognized short model string ('gemini-4-carbon') reports unrecognized_critic_model with assigned hint,
        #    distinct from genuine same_vendor_critic!
        base_critic = {
            'model': 'gemini-4-carbon',
            'snapshot_sha256': 'a' * 64,
            'verdict': 'APPROVE',
            'requires_repo_edit': False,
            'p0_loopholes': [],
            'p1_findings': [],
            'macro_guards_verified': True,
            'rationale': 'All checks verified.',
        }
        res_unrec = validate_structured_output('critic_review', base_critic, models=google_rev_models)
        self.assertFalse(res_unrec['valid'])
        self.assertTrue(any(e['code'] == 'unrecognized_critic_model' for e in res_unrec['errors']))
        self.assertIn('google-ai-ultra/gemini-4-carbon:high', res_unrec['repair_instruction'])

        # 3. Assigned Google alias passes immediately on attempt 1
        res_ok = validate_structured_output(
            'critic_review',
            {**base_critic, 'model': 'google-ai-ultra/gemini-4-carbon:high'},
            models=google_rev_models,
        )
        self.assertTrue(res_ok['valid'])

        # 4. V-17 pre_hg1_repo_patch restricts paths strictly to governance/ or verify/
        bad_patch = {
            'finding_id': 'I2-01',
            'files': [{'path': 'workspace/cells/W_analog/design.json', 'content': '{}'}],
            'commit_message': 'bad scope',
            'handoff': {'done': [], 'remaining': ['fix'], 'next': 'fix', 'completed': False},
            'rationale': 'Out of scope test',
        }
        res_bp = validate_structured_output('pre_hg1_repo_patch', bad_patch)
        self.assertFalse(res_bp['valid'])

        ok_patch = {
            'finding_id': 'I2-01',
            'files': [{'path': 'verify/run_work.py', 'content': '# clean\n'}],
            'commit_message': 'fix(pre-hg1): restore res_bcs corner',
            'handoff': {'done': ['restored res_bcs'], 'remaining': [], 'next': 'verify', 'completed': True},
            'rationale': 'Restored worst-case resistor corner',
        }
        res_okp = validate_structured_output('pre_hg1_repo_patch', ok_patch)
        self.assertTrue(res_okp['valid'], res_okp)


if __name__ == '__main__':
    unittest.main()
