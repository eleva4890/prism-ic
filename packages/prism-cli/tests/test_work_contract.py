"""Unit tests for chip-agnostic Oracle measurement contracts and generic Atomic Gate evaluation."""
from copy import deepcopy
import unittest

from prism_core.work_contract import (
    L1_SCHEMA,
    WORK_SCHEMA,
    evaluate_work_gate,
    validate_l1_measurement,
    validate_oracle_path,
    validate_work_measurement,
)


def _plan_and_budget():
    plan = {
        'atomic_gates': {
            'W_analog': {
                'recipe': 'generic-l3/v1',
                'testbench': 'verify/tb_analog.sch',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss', 'ff'],
                'required_checks': ['headroom', 'drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            },
        },
    }
    budget = {'allocations': {'W_analog': {'area_um2': 20000, 'idd_ua': 30}}}
    return plan, budget


def _measurement():
    return {
        'schema': WORK_SCHEMA,
        'work': 'W_analog',
        'recipe': 'generic-l3/v1',
        'corners': ['tt', 'ss', 'ff'],
        'checks': {'headroom': 'Pass', 'drc': 'Pass', 'lvs': 'Pass'},
        'metrics': {'headroom_uv': 12500},
        'budget_usage': {'area_um2': 18500, 'idd_ua': 24},
        'artifacts': {'raw_sha256': 'a' * 64},
    }


class WorkContractTests(unittest.TestCase):
    def test_oracle_path_validation_blocks_traversal_and_non_verify_paths(self):
        self.assertEqual(validate_oracle_path('verify/run_work.py'), 'verify/run_work.py')
        self.assertEqual(validate_oracle_path('verify/sub/check.sh'), 'verify/sub/check.sh')
        for bad in ('../verify/run.py', 'verify/../escape.py', '/verify/run.py',
                    'workspace/run.py', 'verify/run.py;rm -rf /', 'verify/run.txt'):
            with self.assertRaisesRegex(ValueError, 'invalid oracle path'):
                validate_oracle_path(bad)

    def test_l1_measurement_validation(self):
        l1 = {
            'schema': L1_SCHEMA,
            'recipe': 'generic-l1/v1',
            'corners': ['tt'],
            'metrics': {'margin_uv': 6900},
            'blockers': [],
            'raw_sha256': 'b' * 64,
            'visuals': ['WalkingSkeleton.html'],
        }
        self.assertEqual(len(validate_l1_measurement(l1)), 64)
        bad_float = deepcopy(l1)
        bad_float['metrics']['margin_uv'] = 6900.5
        with self.assertRaisesRegex(ValueError, 'integer'):
            validate_l1_measurement(bad_float)

    def test_generic_work_gate_pass_and_fail_conditions(self):
        plan, budget = _plan_and_budget()
        meas = _measurement()
        res = evaluate_work_gate(plan, budget, meas)
        self.assertEqual(res['result'], 'Pass')
        self.assertEqual(res['reasons'], [])
        self.assertEqual(res['margins'], {'area_um2': 1500, 'idd_ua': 6})

        missing_corner = deepcopy(meas)
        missing_corner['corners'] = ['tt', 'ss']
        res_mc = evaluate_work_gate(plan, budget, missing_corner)
        self.assertEqual(res_mc['result'], 'Fail')
        self.assertIn('missing_corner:ff', res_mc['reasons'])

        failed_check = deepcopy(meas)
        failed_check['checks']['lvs'] = 'Fail'
        res_fc = evaluate_work_gate(plan, budget, failed_check)
        self.assertEqual(res_fc['result'], 'Fail')
        self.assertIn('check_failed:lvs', res_fc['reasons'])

        over_budget = deepcopy(meas)
        over_budget['budget_usage']['area_um2'] = 20001
        res_ob = evaluate_work_gate(plan, budget, over_budget)
        self.assertEqual(res_ob['result'], 'Fail')
        self.assertIn('budget_exceeded:area_um2', res_ob['reasons'])
        self.assertEqual(res_ob['margins']['area_um2'], -1)

        bad_meas = deepcopy(meas)
        bad_meas['budget_usage']['area_um2'] = -5
        with self.assertRaisesRegex(ValueError, 'nonnegative'):
            validate_work_measurement(bad_meas)

    def test_l1_and_work_measurements_accept_valid_toolchain_provenance(self):
        prov = {
            'declaration_sha256': 'c' * 64,
            'pdk_id': 'gf180mcuD',
            'pdk_recipe': 'gf180mcu',
            'pdk_revision': '1689ac3f2dc763876eaf967227c7dfe831b031ae',
            'pdk_root': '/opt/prism-pdk/gf180mcuD/1689ac3f2dc763876eaf967227c7dfe831b031ae',
            'tools': {'ngspice': {'version': '42'}, 'netgen': '1.5.337'},
        }
        l1 = {
            'schema': L1_SCHEMA,
            'recipe': 'generic-l1/v1',
            'corners': ['typical'],
            'metrics': {'margin_uv': 6900},
            'blockers': [],
            'raw_sha256': 'b' * 64,
            'visuals': [],
            'toolchain_provenance': prov,
        }
        self.assertEqual(len(validate_l1_measurement(l1)), 64)

        work_meas = {**_measurement(), 'toolchain_provenance': prov}
        self.assertEqual(len(validate_work_measurement(work_meas)), 64)

        bad_prov = {**work_meas, 'toolchain_provenance': {'unexpected_key': 'x'}}
        with self.assertRaisesRegex(ValueError, 'unsupported keys'):
            validate_work_measurement(bad_prov)
