"""Regression and adversarial tests for BLE Field Proposal Phase 3 (A-1: integration_gate controls, connectivity.yaml, I_top.* coverage)."""
from __future__ import annotations

import unittest

from prism_core.connectivity import CONNECTIVITY_SCHEMA, validate_connectivity
from prism_core.pre_hg1_coverage import (
    SPEC_TRACEABILITY_SCHEMA,
    evaluate_spec_coverage,
    evaluate_spec_traceability,
)
from prism_core.pre_hg1_ralplan import verify_pre_mortem_binding
from prism_runtime.pre_hg1_controls import probe_integration_oracle_controls


class Phase3ConnectivityTests(unittest.TestCase):
    def test_valid_connectivity_passes(self) -> None:
        doc = {
            'schema': CONNECTIVITY_SCHEMA,
            'epoch': 1,
            'nets': [
                {
                    'name': 'clk_sys',
                    'width': 1,
                    'driver': {'node': 'W_clk', 'pin': 'clk_out'},
                    'receivers': [{'node': 'W_dig', 'pin': 'clk_in', 'width': 1}],
                },
                {
                    'name': 'i2c_sda',
                    'width': 1,
                    'driver_kind': 'open_drain',
                    'drivers': [
                        {'node': 'W_dig', 'pin': 'sda_io'},
                        {'node': 'Top', 'pin': 'pad_sda'},
                    ],
                    'receivers': [{'node': 'W_dig', 'pin': 'sda_in'}],
                },
            ],
        }
        rep = validate_connectivity(doc, valid_nodes={'W_clk', 'W_dig', 'I_top'}, epoch=1)
        self.assertTrue(rep['ok'], rep['blockers'])
        self.assertEqual(rep['net_count'], 2)

    def test_undriven_multi_driver_width_mismatch_and_unknown_node_block(self) -> None:
        doc = {
            'schema': CONNECTIVITY_SCHEMA,
            'epoch': 1,
            'nets': [
                {
                    'name': 'undriven_sig',
                    'width': 1,
                    'receivers': [{'node': 'W_dig', 'pin': 'en'}],
                },
                {
                    'name': 'conflict_bus',
                    'width': 8,
                    'drivers': [
                        {'node': 'W_a', 'pin': 'out', 'width': 8},
                        {'node': 'W_b', 'pin': 'out', 'width': 4},
                    ],
                    'receivers': [{'node': 'W_ghost', 'pin': 'in', 'width': 8}],
                },
            ],
        }
        rep = validate_connectivity(doc, valid_nodes={'W_a', 'W_b', 'W_dig'}, epoch=1)
        self.assertFalse(rep['ok'])
        codes = {b['code'] for b in rep['blockers']}
        self.assertIn('UNDRIVEN_NET', codes)
        self.assertIn('MULTI_DRIVER_NET', codes)
        self.assertIn('BUS_WIDTH_MISMATCH', codes)
        self.assertIn('UNKNOWN_NODE', codes)


class Phase3IntegrationCoverageTests(unittest.TestCase):
    def _sample_plan(self) -> dict[str, object]:
        return {
            'dag': {'work_nodes': ['W_rf'], 'integration_nodes': ['I_top']},
            'atomic_gates': {
                'W_rf': {'corners': ['tt', 'ss'], 'required_checks': ['gain']},
            },
            'integration_gate': {
                'node': 'I_top',
                'oracle_cmd': 'verify/run_top.py',
                'recipe': 'top/v1',
                'corners': ['tt', 'ss'],
                'required_checks': ['top_drc', 'top_lvs', 'top_pex'],
            },
        }

    def test_intent_spec_and_traceability_and_premortem_accept_integration_checks(self) -> None:
        plan = self._sample_plan()
        intent = {
            'schema': 'prism.intent-spec/v1',
            'project': 'ble-a1',
            'process_pdk': 'generic-pdk',
            'specifications': [
                {
                    'id': 'SPEC_LVS',
                    'block': 'top',
                    'parameter': 'lvs_clean',
                    'tier': 'hard',
                    'direction': 'eq',
                    'limit_scaled': 1,
                    'scale': 1,
                    'limit_text': 'clean',
                    'unit': 'bool',
                    'verification_bindings': [{'integration': 'I_top', 'check': 'top_lvs', 'corner': 'tt'}],
                },
            ],
        }
        cov = evaluate_spec_coverage(intent, plan=plan)
        self.assertTrue(cov['all_hard_bound'], cov['pending_checks'])
        self.assertEqual(cov['coverage_entries'][0]['bindings'], ['plan:I_top.top_lvs@tt'])

        tr = {
            'schema': SPEC_TRACEABILITY_SCHEMA,
            'items': [
                {'id': 'REQ_1', 'source_ref': 'S1', 'parameter': 'top_lvs', 'bound_check': 'I_top.top_lvs'},
                {'id': 'REQ_2', 'source_ref': 'S2', 'parameter': 'top_drc', 'bound_check': 'I_top.top_drc'},
            ],
        }
        tr_rep = evaluate_spec_traceability(tr, plan=plan)
        self.assertTrue(tr_rep['all_accounted_for'], tr_rep['pending_checks'])
        self.assertEqual(tr_rep['bound_items'], 2)

        ok, detail = verify_pre_mortem_binding(
            {'mitigation_ref': {'kind': 'work_check', 'work': 'I_top', 'target': 'top_lvs'}},
            plan=plan,
            plot_plan=[],
            planned_coverage=[],
            skeleton_evidence={},
        )
        self.assertTrue(ok, detail)


class Phase3IntegrationControlsTests(unittest.TestCase):
    def _top_oracle(self) -> bytes:
        return (
            b'import json, os, sys\n'
            b'from pathlib import Path\n'
            b'd = json.loads(Path("workspace/top/top.json").read_text())\n'
            b'ok = bool(d.get("clean"))\n'
            b'print(json.dumps({\n'
            b'  "schema": "prism.integration-measurement/v1",\n'
            b'  "node": "I_top",\n'
            b'  "recipe": "top/v1",\n'
            b'  "corners": ["tt"],\n'
            b'  "checks": {"top_drc": "Pass" if ok else "Fail", "top_lvs": "Pass" if ok else "Fail", "top_pex": "Pass" if ok else "Fail"},\n'
            b'  "metrics": {"drc_errors": 0 if ok else 3},\n'
            b'  "artifacts": {"final_gds": "1"*64, "extracted_netlist": "2"*64}\n'
            b'}))\n'
        )

    def _plan(self, *, neg_only: bool = False) -> dict[str, object]:
        ig: dict[str, object] = {
            'node': 'I_top',
            'oracle_cmd': 'verify/run_top.py',
            'recipe': 'top/v1',
            'corners': ['tt'],
            'required_checks': ['top_drc', 'top_lvs', 'top_pex'],
        }
        if neg_only:
            ig['pre_hg1_control_mode'] = 'negative_only'
            ig['pre_hg1_negative_only_reason'] = 'layout not yet drawn before HG1'
        return {
            'dag': {'work_nodes': ['W_a'], 'integration_nodes': ['I_top']},
            'integration_gate': ig,
        }

    def test_integration_good_and_bad_fixtures_pass_and_detect_broken_oracle(self) -> None:
        files = {
            'governance/plan.json': b'{}',
            'verify/run_top.py': self._top_oracle(),
            'workspace/top/top.json': b'{"clean": false}\n',
            'verify/fixtures/I_top/good/workspace/top/top.json': b'{"clean": true}\n',
            'verify/fixtures/I_top/bad/workspace/top/top.json': b'{"clean": false}\n',
        }
        res = probe_integration_oracle_controls(files, self._plan(), 'a' * 40)
        self.assertTrue(res['present'])
        self.assertTrue(res['passed'], res)
        self.assertEqual(res['good'], 'Pass')
        self.assertEqual(res['bad'], 'Fail')

        # If bad fixture passes (oracle fails to catch fault), control MUST fail!
        broken_files = dict(files)
        broken_files['verify/fixtures/I_top/bad/workspace/top/top.json'] = b'{"clean": true}\n'
        res_bad = probe_integration_oracle_controls(broken_files, self._plan(), 'a' * 40)
        self.assertTrue(res_bad['present'])
        self.assertFalse(res_bad['passed'])
        self.assertIn('expected Fail', res_bad['detail'])

    def test_integration_negative_only_emits_explicit_unverified_notice(self) -> None:
        files = {
            'governance/plan.json': b'{}',
            'verify/run_top.py': self._top_oracle(),
            'workspace/top/top.json': b'{"clean": false}\n',
            'verify/fixtures/I_top/bad/workspace/top/top.json': b'{"clean": false}\n',
        }
        res = probe_integration_oracle_controls(files, self._plan(neg_only=True), 'a' * 40)
        self.assertTrue(res['present'])
        self.assertTrue(res['passed'], res)
        self.assertTrue(res['negative_only'])
        self.assertIn('未実施', res['positive_unverified_notice'])


if __name__ == '__main__':
    unittest.main()
