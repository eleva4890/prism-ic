"""Regression and adversarial tests for BLE Field Proposal Phase 4 (A-2 Oracle Auditor & A-3 Assumptions Auto-Stale)."""
from __future__ import annotations

import unittest

from prism_core.assumptions import (
    ASSUMPTIONS_SCHEMA,
    evaluate_assumptions_against_measurements,
    validate_assumptions,
)
from prism_core.canonical import digest
from prism_core.hg2_dossier import build_chip_layer0_signoff
from prism_core.schemas import export_json_schema, validate_structured_output


class Phase4AssumptionsAutoStaleTests(unittest.TestCase):
    def _doc(self) -> dict[str, object]:
        return {
            'schema': ASSUMPTIONS_SCHEMA,
            'epoch': 1,
            'assumptions': [
                {
                    'id': 'ASSUMP_C_PAR_ANT',
                    'work': 'W_rf_pa',
                    'parameter': 'load_cap_ff',
                    'assumed_value': 74,
                    'bound': 'max',
                    'unit': 'fF',
                    'rationale': 'Initial pre-layout pad parasitic estimate',
                    'verified_by_node': 'I_top',
                    'verified_metric': 'ant_load_cap_ff',
                },
            ],
        }

    def test_validate_and_pass_when_measured_within_assumption(self) -> None:
        rep = validate_assumptions(self._doc(), valid_works={'W_rf_pa'}, valid_nodes={'W_rf_pa', 'I_top'}, epoch=1)
        self.assertEqual(rep['count'], 1)
        self.assertEqual(rep['unverified_count'], 1)

        ev = evaluate_assumptions_against_measurements(
            self._doc(),
            work_results={},
            integration_results={'I_top': {'measurement': {'metrics': {'ant_load_cap_ff': 70}}}},
        )
        self.assertTrue(ev['ok'])
        self.assertEqual(ev['stale_works'], [])
        self.assertEqual(ev['verified_count'], 1)

    def test_k14_measured_exceeding_assumption_marks_upstream_work_stale_and_blocks_hg2(self) -> None:
        frozen = 'a' * 40
        plan = {
            'epoch': 1,
            'dag': {'work_nodes': ['W_rf_pa'], 'integration_nodes': ['I_top']},
            'atomic_gates': {'W_rf_pa': {'required_checks': ['drc_clean'], 'budget_axes': ['area_um2']}},
            'subagent_tasks': {'W_rf_pa': {'max_attempts': 4}},
            'integration_gate': {'node': 'I_top', 'required_checks': ['top_drc', 'top_lvs', 'top_pex'], 'corners': ['tt']},
            'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 120},
        }
        dag_report = {
            'frozen_commit': frozen,
            'candidate_commit': frozen,
            'plan_sha256': digest(plan),
            'freeze_verified': True,
            'dag_status': {'nodes': {'W_rf_pa': {'status': 'Valid'}, 'I_top': {'status': 'Valid'}}},
            'executed_works': ['W_rf_pa'],
            'work_results': {
                'W_rf_pa': {'measurement': {'checks': {'drc_clean': 'Pass'}, 'budget_usage': {'area_um2': 100}}},
            },
            'integration_results': {
                'I_top': {
                    'gate': {'result': 'Pass'},
                    'measurement': {
                        'checks': {'top_drc': 'Pass', 'top_lvs': 'Pass', 'top_pex': 'Pass'},
                        'metrics': {'ant_load_cap_ff': 210},
                        'artifacts': {'final_gds': '1' * 64, 'extracted_netlist': '2' * 64},
                    },
                },
            },
        }
        layer0 = build_chip_layer0_signoff(
            dag_report=dag_report,
            hg1_manifest={'schema': 'prism.hg1-manifest/v1', 'project': 'ble-a3', 'epoch': 1, 'commit_sha': frozen},
            plan=plan,
            budget={'allocations': {'W_rf_pa': {'area_um2': 500}}},
            candidate_id='cand_1',
            official_ci_run_id='ci-a3',
            assumptions=self._doc(),
            spent_usd_cents=0,
            spent_cpu_minutes=0,
        )
        self.assertFalse(layer0['all_can_tapeout'])
        w_row = [n for n in layer0['nodes'] if n['id'] == 'W_rf_pa'][0]
        self.assertFalse(w_row['can_tapeout'])
        self.assertTrue(w_row['pre_sim'].startswith('STALE'))
        self.assertTrue(any('assumption_violated_stale_work:W_rf_pa:ASSUMP_C_PAR_ANT' in b for b in layer0['hard_blockers']))


class Phase4OracleAuditSchemaTests(unittest.TestCase):
    def test_a2_oracle_audit_schema_enforces_cross_vendor_and_no_pass_with_p0(self) -> None:
        models = {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
            'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
        }
        schema = export_json_schema('oracle_audit_review', models=models)
        self.assertEqual(schema['type'], 'object')
        self.assertFalse(schema['additionalProperties'])

        good = {
            'model': 'openai-codex/gpt-6.3-astra:high',
            'snapshot_sha256': 'a' * 64,
            'verify_tree_sha256': 'b' * 64,
            'verdict': 'PASS',
            'findings': [],
            'adversarial_checks_summary': 'Perturbed netlist failed LVS and PEX',
            'rationale': 'All oracles discriminate bad fixtures cleanly.',
        }
        res_ok = validate_structured_output('oracle_audit_review', good, models=models)
        self.assertTrue(res_ok['valid'], res_ok['errors'])

        bad_pass = {
            **good,
            'findings': [{
                'id': 'OA-1',
                'severity': 'P0',
                'target_file': 'verify/run_work.py',
                'loophole': 'Missing assertion on startup current',
                'required_bad_fixture': 'verify/fixtures/W_a/bad/high_iq.json',
            }],
        }
        res_bad = validate_structured_output('oracle_audit_review', bad_pass, models=models)
        self.assertFalse(res_bad['valid'])
        self.assertTrue(any(e['code'] == 'contradictory_pass_with_findings' for e in res_bad['errors']))

        same_vendor = {**good, 'model': 'google-ai-ultra/gemini-4-carbon:high'}
        res_sv = validate_structured_output('oracle_audit_review', same_vendor, models=models)
        self.assertFalse(res_sv['valid'])


if __name__ == '__main__':
    unittest.main()
