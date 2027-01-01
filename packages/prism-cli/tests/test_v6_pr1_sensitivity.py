"""Regression tests for PRISM v6.0 PR 1:
- prism.design-contract/v2 structured exclusion proof checks (covered_by / monotonicity / analytic_bound)
- Causal stimulus-to-failure verification and hash-bound control_sensitivity_summary in pre_hg1_controls.py
- Priority-ranked audit source packing and same-hash chunked retrieval in chip_audit.py
"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical, digest
from prism_core.design_contract import validate_domain
from prism_runtime import chip_audit
from prism_runtime.control_sensitivity import fixture_stimulus_diff
from prism_runtime.pre_hg1_controls import (
    _compute_cache_hmac,
    _write_work_cache,
    probe_integration_oracle_controls,
    probe_work_oracle_controls,
)


MODELS = {
    'prism-architect': 'openai-codex/gpt-6.2-sol:medium',
    'prism-builder': 'openai-codex/gpt-6.2-sol:medium',
    'prism-reviewer': 'anthropic/claude-opus-4-7:high',
}


def _base_requirement(**overrides):
    req = {
        'direction': 'min',
        'limit_scaled': 114,
        'scale': 100,
        'unit': 'V',
        'domain': {
            'temp': {'min': -40, 'max': 85, 'unit': 'C'},
            'corner': ['tt', 'ss', 'ff'],
        },
        'conditions': {
            'c_cold_ss': {'temp': -40, 'corner': 'ss'},
            'c_cold_tt': {'temp': -40, 'corner': 'tt'},
            'c_cold_ff': {'temp': -40, 'corner': 'ff'},
            'c_hot_ss': {'temp': 85, 'corner': 'ss'},
            'c_hot_tt': {'temp': 85, 'corner': 'tt'},
            'c_hot_ff': {'temp': 85, 'corner': 'ff'},
        },
        'exclusions': [],
    }
    req.update(overrides)
    return req


def _make_whole_work_fixture(*, schema='prism.design-contract/v2', bad_payload=None, good_payload=None, expected_fail_doc=None):
    good = {'gain': 10, 'bias': 5} if good_payload is None else good_payload
    bad = {'gain': 1, 'bias': 5} if bad_payload is None else bad_payload
    oracle_src = (
        'import json, pathlib\n'
        'd = json.loads(pathlib.Path("workspace/cells/W_one/design.json").read_text())\n'
        'gain_ok = d.get("gain", 0) >= 5\n'
        'bias_ok = d.get("bias", 0) >= 3\n'
        'checks = {"gain": "Pass" if gain_ok else "Fail", "bias": "Pass" if bias_ok else "Fail"}\n'
        'print(json.dumps({\n'
        '  "schema": "prism.work-measurement/v1",\n'
        '  "work": "W_one",\n'
        '  "recipe": "r1",\n'
        '  "corners": ["tt"],\n'
        '  "checks": checks,\n'
        '  "budget_usage": {"area": 10},\n'
        '  "metrics": {"gain": d.get("gain", 0)},\n'
        '  "artifacts": {"design": "2" * 64},\n'
        '}))\n'
    )
    plan = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'design_contract': {'schema': schema},
        'atomic_gates': {
            'W_one': {
                'recipe': 'r1',
                'oracle_cmd': 'verify/run_work.py',
                'testbench': 'verify/run_work.py',
                'corners': ['tt'],
                'required_checks': ['gain', 'bias'],
                'budget_axes': ['area'],
            },
        },
        'subagent_tasks': {
            'W_one': {'write_scope': ['workspace/cells/W_one/design.json']},
        },
    }
    budget = {'allocations': {'W_one': {'area': 100}}}
    compiled = {'works': {'W_one': {'bind_upstream_works': []}}}
    files = {
        'governance/plan.json': canonical(plan),
        'verify/run_work.py': oracle_src.encode('utf-8'),
        'workspace/cells/W_one/design.json': canonical(good),
        'verify/fixtures/W_one/good/design.json': canonical(good),
        'verify/fixtures/W_one/bad/design.json': canonical(bad),
    }
    if expected_fail_doc is not None:
        files['verify/fixtures/W_one/expected-fail.json'] = canonical(expected_fail_doc)
    return files, plan, budget, compiled


class V6Pr1ExclusionValidationTests(unittest.TestCase):
    def test_v1_backward_compat_still_accepts_legacy_exclusions(self):
        req = _base_requirement(
            conditions={k: v for k, v in _base_requirement()['conditions'].items() if k != 'c_hot_ff'},
            exclusions=[{'point': {'temp': 85, 'corner': 'ff'}, 'justification': 'covered_by', 'by': 'c_cold_ss', 'reason': 'legacy'}],
        )
        validate_domain(req, strict_v2=False)

    def test_v2_rejects_opposite_corner_and_unproved_axis_jump_and_bare_monotonicity(self):
        base_conds = {k: v for k, v in _base_requirement()['conditions'].items() if k != 'c_hot_ss'}
        scope_all = {'temp': {'min': -40, 'max': 85}, 'corner': ['tt', 'ss', 'ff']}

        # 1. Opposite/easier corner: direction=min, monotonic_direction=decreasing (higher temp is worse),
        #    so covering temp=-40 cannot cover excluded temp=85!
        req_opp = _base_requirement(
            conditions=base_conds,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'covered_by',
                'by': 'c_cold_ss',
                'monotonic_axis': 'temp',
                'monotonic_direction': 'decreasing',
                'scope': scope_all,
                'backing_evidence': 'eq:headroom_temp',
                'reason': 'hot worst',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'easier than excluded corner'):
            validate_domain(req_opp, strict_v2=True)

        # 2. Valid same-direction corner: lower temp (-40) is worse (direction=min, increasing).
        req_ok = _base_requirement(
            conditions=base_conds,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'covered_by',
                'by': 'c_cold_ss',
                'monotonic_axis': 'temp',
                'monotonic_direction': 'increasing',
                'scope': scope_all,
                'backing_evidence': 'meas:sweep_cold_worst',
                'reason': 'cold worst',
            }],
        )
        validate_domain(req_ok, strict_v2=True)

        # 3. Jumping across unproved axis `corner` (c_cold_tt -> temp=85, corner=ss).
        req_jump = _base_requirement(
            conditions=base_conds,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'covered_by',
                'by': 'c_cold_tt',
                'monotonic_axis': 'temp',
                'monotonic_direction': 'increasing',
                'scope': scope_all,
                'backing_evidence': 'meas:sweep_cold_worst',
                'reason': 'cross axis',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'unproved axis corner'):
            validate_domain(req_jump, strict_v2=True)

        # 4. Bare monotonic_axis without direction / scope / backing_evidence rejected.
        req_bare = _base_requirement(
            conditions=base_conds,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'monotonicity',
                'monotonic_axis': 'temp',
                'reason': 'bare',
            }],
        )
        with self.assertRaises(ValueError):
            validate_domain(req_bare, strict_v2=True)

    def test_v2_analytic_bound_exact_integer_cross_multiplication_and_discrete_order(self):
        base_conds = {k: v for k, v in _base_requirement()['conditions'].items() if k != 'c_hot_ss'}
        scope_all = {'temp': {'min': -40, 'max': 85}, 'corner': ['tt', 'ss', 'ff']}

        # Missing analytic_bound_scaled rejected.
        req_no_bound = _base_requirement(
            conditions=base_conds,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'analytic_bound',
                'reason': 'no bound',
                'scope': scope_all,
            }],
        )
        with self.assertRaisesRegex(ValueError, 'positive integer scale'):
            validate_domain(req_no_bound, strict_v2=True)

        # Looser bound (1139 / 1000 < 114 / 100 for direction=min) rejected.
        req_loose = _base_requirement(
            conditions=base_conds,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'analytic_bound',
                'analytic_bound_scaled': 1139,
                'scale': 1000,
                'unit': 'V',
                'formula_ref': 'doc:drop_bound#eq2',
                'scope': scope_all,
                'reason': 'slightly below limit',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'falls below min'):
            validate_domain(req_loose, strict_v2=True)

        # Tighter bound (1140 / 1000 == 114 / 100) accepted.
        req_tight = _base_requirement(
            conditions=base_conds,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'analytic_bound',
                'analytic_bound_scaled': 1140,
                'scale': 1000,
                'unit': 'V',
                'formula_ref': 'doc:drop_bound#eq2',
                'scope': scope_all,
                'reason': 'exact bound',
            }],
        )
        validate_domain(req_tight, strict_v2=True)

        # Discrete worst_order: ff (0) -> tt (1) -> ss (2); covering ss covers ff at same temp.
        conds_no_ff = {k: v for k, v in _base_requirement()['conditions'].items() if k != 'c_cold_ff'}
        req_disc = _base_requirement(
            conditions=conds_no_ff,
            exclusions=[{
                'point': {'temp': -40, 'corner': 'ff'},
                'justification': 'covered_by',
                'by': 'c_cold_ss',
                'monotonic_axis': 'corner',
                'monotonic_direction': 'increasing',
                'worst_order': ['ff', 'tt', 'ss'],
                'scope': scope_all,
                'backing_evidence': 'meas:ss_worst_corner',
                'reason': 'ss strictly worse than ff',
            }],
        )
        validate_domain(req_disc, strict_v2=True)

    def test_v2_closes_monotonicity_contradiction_range_and_unhashable_bypasses(self):
        scope_all = {'temp': {'min': -40, 'max': 85}, 'corner': ['tt', 'ss', 'ff']}
        # PR1-P1-01: Interior point alone with justification=monotonicity cannot exclude boundary corners.
        req_mono_bypass = _base_requirement(
            conditions={'c_mid': {'temp': 25, 'corner': 'tt'}},
            exclusions=[
                {
                    'point': {'temp': t, 'corner': c},
                    'justification': 'monotonicity',
                    'monotonic_axis': 'temp',
                    'monotonic_direction': 'increasing',
                    'scope': scope_all,
                    'backing_evidence': 'meas:sweep',
                    'reason': 'unbacked mono',
                }
                for t in (-40, 85) for c in ('tt', 'ss', 'ff')
            ],
        )
        with self.assertRaisesRegex(ValueError, 'measured covering condition'):
            validate_domain(req_mono_bypass, strict_v2=True)

        # PR1-P1-01: Valid monotonicity with worse-side measured point in scope passes.
        conds_no_hot_ss = {k: v for k, v in _base_requirement()['conditions'].items() if k != 'c_hot_ss'}
        req_mono_ok = _base_requirement(
            conditions=conds_no_hot_ss,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'monotonicity',
                'monotonic_axis': 'temp',
                'monotonic_direction': 'increasing',
                'scope': scope_all,
                'backing_evidence': 'meas:cold_worst',
                'reason': 'cold worst',
            }],
        )
        validate_domain(req_mono_ok, strict_v2=True)

        # PR1-P1-01: direction=enum rejects monotonicity.
        req_enum_mono = _base_requirement(
            direction='enum',
            allowed_values=['OK', 'WARN'],
            conditions=conds_no_hot_ss,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'monotonicity',
                'monotonic_axis': 'temp',
                'monotonic_direction': 'increasing',
                'scope': scope_all,
                'backing_evidence': 'meas:enum',
                'reason': 'enum mono',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'unsupported for direction=enum'):
            validate_domain(req_enum_mono, strict_v2=True)

        # PR1-P1-02: Contradictory monotonic_direction on same axis rejected.
        req_contra = _base_requirement(
            domain={'temp': {'min': -40, 'max': 85, 'unit': 'C'}},
            conditions={'c_mid': {'temp': 25}},
            exclusions=[
                {
                    'point': {'temp': -40}, 'justification': 'covered_by', 'by': 'c_mid',
                    'monotonic_axis': 'temp', 'monotonic_direction': 'decreasing',
                    'scope': {'temp': {'min': -40, 'max': 85}},
                    'backing_evidence': 'meas:a', 'reason': 'low',
                },
                {
                    'point': {'temp': 85}, 'justification': 'covered_by', 'by': 'c_mid',
                    'monotonic_axis': 'temp', 'monotonic_direction': 'increasing',
                    'scope': {'temp': {'min': -40, 'max': 85}},
                    'backing_evidence': 'meas:b', 'reason': 'high',
                },
            ],
        )
        with self.assertRaisesRegex(ValueError, 'contradictory monotonic_direction'):
            validate_domain(req_contra, strict_v2=True)

        # PR1-P1-02: Covering point outside exclusion scope rejected.
        req_out_scope = _base_requirement(
            domain={'temp': {'min': -40, 'max': 85, 'unit': 'C'}},
            conditions={'c_cold': {'temp': -40}},
            exclusions=[{
                'point': {'temp': 85}, 'justification': 'covered_by', 'by': 'c_cold',
                'monotonic_axis': 'temp', 'monotonic_direction': 'increasing',
                'scope': {'temp': {'min': 0, 'max': 85}},
                'backing_evidence': 'meas:a', 'reason': 'scope excludes by_point',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'out of range'):
            validate_domain(req_out_scope, strict_v2=True)

        # PR1-P1-03: range rejects single-sided covered_by and single-scalar analytic_bound.
        req_range_cov = _base_requirement(
            direction='range', limit_scaled=100, min_scaled=100, max_scaled=120,
            conditions=conds_no_hot_ss,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'covered_by', 'by': 'c_cold_ss',
                'monotonic_axis': 'temp', 'monotonic_direction': 'increasing',
                'monotonic_bound_side': 'min',
                'scope': scope_all, 'backing_evidence': 'meas:a', 'reason': 'one-sided',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'two-sided proof'):
            validate_domain(req_range_cov, strict_v2=True)

        req_range_scalar = _base_requirement(
            direction='range', limit_scaled=100, min_scaled=100, max_scaled=120,
            conditions=conds_no_hot_ss,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'analytic_bound',
                'analytic_bound_scaled': 110, 'scale': 100, 'unit': 'V',
                'formula_ref': 'doc:eq1', 'scope': scope_all, 'reason': 'single scalar',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'analytic_min_scaled'):
            validate_domain(req_range_scalar, strict_v2=True)

        req_range_ok = _base_requirement(
            direction='range', limit_scaled=100, min_scaled=100, max_scaled=120,
            conditions=conds_no_hot_ss,
            exclusions=[{
                'point': {'temp': 85, 'corner': 'ss'},
                'justification': 'analytic_bound',
                'analytic_min_scaled': 102, 'analytic_max_scaled': 118, 'scale': 100, 'unit': 'V',
                'formula_ref': 'doc:eq1', 'scope': scope_all, 'reason': 'two-sided bound',
            }],
        )
        validate_domain(req_range_ok, strict_v2=True)

        # PR1-P3-01: unhashable element and bool in worst_order raise ValueError (never TypeError).
        conds_no_ff = {k: v for k, v in _base_requirement()['conditions'].items() if k != 'c_cold_ff'}
        req_unhash = _base_requirement(
            conditions=conds_no_ff,
            exclusions=[{
                'point': {'temp': -40, 'corner': 'ff'},
                'justification': 'covered_by', 'by': 'c_cold_ss',
                'monotonic_axis': 'corner', 'monotonic_direction': 'increasing',
                'worst_order': ['ff', 'tt', []],
                'scope': scope_all, 'backing_evidence': 'meas:a', 'reason': 'unhashable',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'int or str'):
            validate_domain(req_unhash, strict_v2=True)

        req_bool = _base_requirement(
            domain={'mode': [0, 1]},
            conditions={'m1': {'mode': 1}},
            exclusions=[{
                'point': {'mode': 0},
                'justification': 'covered_by', 'by': 'm1',
                'monotonic_axis': 'mode', 'monotonic_direction': 'increasing',
                'worst_order': [False, True],
                'scope': {'mode': [0, 1]}, 'backing_evidence': 'meas:a', 'reason': 'bool',
            }],
        )
        with self.assertRaisesRegex(ValueError, 'int or str'):
            validate_domain(req_bool, strict_v2=True)


class V6Pr1CausalControlsTests(unittest.TestCase):
    def test_v2_whole_work_requires_expected_fail_checks_and_causal_diff(self):
        # 1. Missing expected_fail_checks rejected in v2.
        files, plan, budget, compiled = _make_whole_work_fixture(schema='prism.design-contract/v2', expected_fail_doc=None)
        res = probe_work_oracle_controls(files, plan, budget, compiled, 'a' * 40, ['W_one'], max_workers=1, timeout=15, include_sensitivity=True)
        self.assertFalse(res['passed'])
        self.assertIn('expected_fail_checks', res['results']['W_one']['detail'])

        # 2. Declared fault_keys mismatch (bias changed when only gain declared) rejected.
        files2, plan2, budget2, compiled2 = _make_whole_work_fixture(
            schema='prism.design-contract/v2',
            bad_payload={'gain': 1, 'bias': 99},
            expected_fail_doc={
                'expected_fail_checks': ['gain'],
                'fault_files': ['workspace/cells/W_one/design.json'],
                'fault_keys': {'workspace/cells/W_one/design.json': ['gain']},
            },
        )
        res2 = probe_work_oracle_controls(files2, plan2, budget2, compiled2, 'a' * 40, ['W_one'], max_workers=1, timeout=15, include_sensitivity=True)
        self.assertFalse(res2['passed'])
        self.assertIn('undeclared JSON key', res2['results']['W_one']['detail'])

        # 3. Valid single-fault control passes, emits hash-bound sensitivity_summary, and survives cache hit.
        files3, plan3, budget3, compiled3 = _make_whole_work_fixture(
            schema='prism.design-contract/v2',
            bad_payload={'gain': 1, 'bias': 5},
            expected_fail_doc={
                'expected_fail_checks': ['gain'],
                'fault_files': ['workspace/cells/W_one/design.json'],
                'fault_keys': {'workspace/cells/W_one/design.json': ['gain']},
            },
        )
        with TemporaryDirectory() as td:
            cdir = Path(td)
            res3 = probe_work_oracle_controls(
                files3, plan3, budget3, compiled3, 'a' * 40, ['W_one'],
                max_workers=1, timeout=15, cache_dir=cdir, use_cache=True, include_sensitivity=True,
            )
            self.assertTrue(res3['passed'], res3)
            self.assertEqual(len(res3['sensitivity_summary']), 1)
            row = res3['sensitivity_summary'][0]
            self.assertEqual(row['changed_files'], ['workspace/cells/W_one/design.json'])
            self.assertEqual(row['changed_json_keys'], {'workspace/cells/W_one/design.json': ['gain']})
            self.assertEqual(row['observed_failed_checks'], ['gain'])
            self.assertEqual(res3['sensitivity_sha256'], digest(res3['sensitivity_summary']))

            # Second run hits cache and still exposes sensitivity_summary!
            res3_cached = probe_work_oracle_controls(
                files3, plan3, budget3, compiled3, 'a' * 40, ['W_one'],
                max_workers=1, timeout=15, cache_dir=cdir, use_cache=True, include_sensitivity=True,
            )
            self.assertTrue(res3_cached['passed'])
            self.assertEqual(res3_cached['cache_hits'], ['W_one'])
            self.assertEqual(res3_cached['sensitivity_summary'], res3['sensitivity_summary'])

        # 4. Identical good == bad fixture rejected (even if bad somehow fails).
        files4, plan4, budget4, compiled4 = _make_whole_work_fixture(
            schema='prism.design-contract/v1',
            good_payload={'gain': 1, 'bias': 5},
            bad_payload={'gain': 1, 'bias': 5},
        )
        res4 = probe_work_oracle_controls(files4, plan4, budget4, compiled4, 'a' * 40, ['W_one'], max_workers=1, timeout=15, include_sensitivity=True)
        self.assertFalse(res4['passed'])

        # 5. PR1-P1-04: JSON whitespace/formatting-only diff is treated as NO fault stimulus.
        ws_diff = fixture_stimulus_diff(
            {'design.json': b'{"gain":10,"bias":5}'},
            {'design.json': b'{\n  "bias": 5,\n  "gain": 10\n}\n'},
        )
        self.assertEqual(ws_diff['changed_files'], [])
        self.assertEqual(ws_diff['changed_json_keys'], {})

        # 6. PR1-P2-01: Cache written with include_sensitivity=False STILL satisfies include_sensitivity=True,
        #    and stale v2-HMAC cache is rejected (domain bumped to v3).
        with TemporaryDirectory() as td:
            cdir = Path(td)
            res_cold = probe_work_oracle_controls(
                files3, plan3, budget3, compiled3, 'a' * 40, ['W_one'],
                max_workers=1, timeout=15, cache_dir=cdir, use_cache=True, include_sensitivity=False,
            )
            self.assertTrue(res_cold['passed'])
            self.assertNotIn('sensitivity_summary', res_cold)
            res_warm = probe_work_oracle_controls(
                files3, plan3, budget3, compiled3, 'a' * 40, ['W_one'],
                max_workers=1, timeout=15, cache_dir=cdir, use_cache=True, include_sensitivity=True,
            )
            self.assertTrue(res_warm['passed'])
            self.assertEqual(res_warm['cache_hits'], ['W_one'])
            self.assertEqual(len(res_warm['sensitivity_summary']), 1)

            # Corrupt an entry to have no sensitivity_summary but valid v3 HMAC -> must miss cache.
            ck = res_cold['cache_keys']['W_one']
            _write_work_cache(cdir, 'W_one', ck, {
                'epoch': 1, 'input_digest': 'x', 'control_passed': True, 'control_result': {'mode': 'whole_work'},
            })
            self.assertIsNotNone(_compute_cache_hmac({'k': 1}))
            res_remiss = probe_work_oracle_controls(
                files3, plan3, budget3, compiled3, 'a' * 40, ['W_one'],
                max_workers=1, timeout=15, cache_dir=cdir, use_cache=True, include_sensitivity=True,
            )
            self.assertTrue(res_remiss['passed'])
            self.assertEqual(res_remiss['cache_hits'], [])

    def test_negative_only_fault_keys_and_integration_controls_scoping(self):
        # PR1-P2-04: negative_only compares bad fixture against committed workspace baseline.
        files, plan, budget, compiled = _make_whole_work_fixture(
            schema='prism.design-contract/v2',
            good_payload={'gain': 10, 'bias': 5},
            bad_payload={'gain': 1, 'bias': 5},
            expected_fail_doc={
                'expected_fail_checks': ['gain'],
                'fault_files': ['workspace/cells/W_one/design.json'],
                'fault_keys': {'workspace/cells/W_one/design.json': ['gain']},
            },
        )
        plan['atomic_gates']['W_one'].update(
            pre_hg1_control_mode='negative_only',
            pre_hg1_negative_only_reason='positive deferred',
        )
        files = {k: v for k, v in files.items() if '/good/' not in k}
        files['governance/plan.json'] = canonical(plan)
        res_neg = probe_work_oracle_controls(files, plan, budget, compiled, 'a' * 40, ['W_one'], max_workers=1, timeout=15, include_sensitivity=True)
        self.assertTrue(res_neg['passed'], res_neg)

        # PR1-P2-05: Integration controls reject whitespace-only JSON diff / good == bad.
        integ_oracle = (
            'import json, pathlib\n'
            'd = json.loads(pathlib.Path("top.json").read_text())\n'
            'ok = d.get("v", 0) >= 5\n'
            'print(json.dumps({"schema": "prism.integration-measurement/v1", "node": "I_top", '
            '"recipe": "ri", "corners": ["tt"], "checks": {"top_ok": "Pass" if ok else "Fail"}, '
            '"metrics": {}, "artifacts": {"top": "3" * 64}}))\n'
        )
        integ_plan = {
            'schema': 'prism.development-plan/v1', 'epoch': 1,
            'design_contract': {'schema': 'prism.design-contract/v2'},
            'dag': {'integration_nodes': ['I_top']},
            'atomic_gates': {},
            'integration_gate': {
                'node': 'I_top', 'recipe': 'ri', 'oracle_cmd': 'verify/run_integ.py',
                'corners': ['tt'], 'required_checks': ['top_ok'], 'budget_axes': [],
            },
            'subagent_tasks': {},
        }
        integ_files = {
            'governance/plan.json': canonical(integ_plan),
            'verify/run_integ.py': integ_oracle.encode('utf-8'),
            'verify/fixtures/I_top/good/top.json': canonical({'v': 10}),
            'verify/fixtures/I_top/bad/top.json': canonical({'v': 1}),
            'verify/fixtures/I_top/expected-fail.json': canonical({
                'expected_fail_checks': ['top_ok'],
                'fault_files': ['top.json'],
                'fault_keys': {'top.json': ['v']},
            }),
        }
        res_integ_ok = probe_integration_oracle_controls(integ_files, integ_plan, 'a' * 40, timeout=15)
        self.assertTrue(res_integ_ok['passed'], res_integ_ok)

        integ_files_bad = {
            **integ_files,
            'verify/fixtures/I_top/expected-fail.json': canonical({
                'expected_fail_checks': ['top_ok'],
                'fault_keys': {'top.json': ['other_key']},
            }),
        }
        res_integ_bad = probe_integration_oracle_controls(integ_files_bad, integ_plan, 'a' * 40, timeout=15)
        self.assertFalse(res_integ_bad['passed'])
        self.assertIn('undeclared JSON key', res_integ_bad['detail'])

    def test_chip_audit_facts_surfaces_control_sensitivity_summary(self):
        plan = {'schema': 'prism.development-plan/v1', 'epoch': 1, 'atomic_gates': {}, 'subagent_tasks': {}}
        contract = {'schema': 'prism.design-contract/v2'}
        manifest = {'hg2_closure_items': []}
        sens = [{'work': 'W1', 'changed_files': ['design.json'], 'observed_failed_checks': ['gain']}]
        layer = {
            'candidate_id': 'c1',
            'parent_hg1': {'manifest_sha256': digest(manifest), 'plan_sha256': digest(plan)},
            'review_evidence': {'control_sensitivity_summary': sens, 'control_sensitivity_sha256': digest(sens)},
        }
        files = {
            'governance/plan.json': canonical(plan),
            'governance/contract.json': canonical(contract),
            'verify/run_work.py': b'print("{}")\n',
        }
        # PR1-P2-05: No duplicate top-level copy when already inside review_evidence.
        facts = chip_audit._facts(layer, files, files, manifest)
        self.assertEqual(facts['layer0']['review_evidence']['control_sensitivity_summary'], sens)
        self.assertNotIn('control_sensitivity_summary', facts)

        # Tampered control_sensitivity_sha256 fails closed.
        layer_bad = {
            **layer,
            'review_evidence': {'control_sensitivity_summary': sens, 'control_sensitivity_sha256': '1' * 64},
        }
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            chip_audit._facts(layer_bad, files, files, manifest)

        # Top-level summary without review_evidence copy is surfaced cleanly.
        layer_top = {
            'candidate_id': 'c1',
            'parent_hg1': {'manifest_sha256': digest(manifest), 'plan_sha256': digest(plan)},
            'control_sensitivity_summary': sens,
            'control_sensitivity_sha256': digest(sens),
        }
        facts_top = chip_audit._facts(layer_top, files, files, manifest)
        self.assertEqual(facts_top['control_sensitivity_summary'], sens)


class V6Pr1PriorityPackingTests(unittest.TestCase):
    def test_priority_ordering_and_same_hash_chunked_retrieval(self):
        plan = {
            'schema': 'prism.development-plan/v1',
            'epoch': 1,
            'atomic_gates': {'W_ext': {'oracle_cmd': 'verify/extraction.py'}},
            'subagent_tasks': {},
            'design_contract': {'qualification_cmd': 'verify/run_l1.py', 'requirements': {}},
        }
        layer = {
            'candidate_id': 'c1',
            'oracle_amendments': [{'changed_paths': ['verify/amended.py']}],
            'review_evidence': {},
        }
        facts = {
            'layer0': layer,
            'layer0_sha256': digest(layer),
            'frozen_plan': plan,
            'obligations': [{'id': 'O1', 'node': 'W_ext', 'check': 'pex'}],
        }
        files = {
            'verify/aaa_pad.py': b'#' + (b'p' * 140000),
            'verify/amended.py': b'def check_amended(): return 1\n',
            'verify/extraction.py': b'def extract(): return 2\n' + b'#' + (b'e' * 40000),
            'governance/plan.json': canonical(plan),
        }
        ranked = chip_audit.prioritize_audit_sources(
            facts, files, explicit_sources=['verify/aaa_pad.py', 'verify/amended.py', 'verify/extraction.py'],
        )
        self.assertEqual([r['selector'] for r in ranked], ['verify/extraction.py', 'verify/amended.py', 'verify/aaa_pad.py'])
        self.assertEqual([r['tier'] for r in ranked], [1, 2, 4])

        # Split into 2 chunks <= 170 KiB bound to identical original_layer0_sha256 & bundle_sha256.
        chunks = chip_audit.audit_request_chunks(
            facts, files,
            ['verify/aaa_pad.py', 'verify/amended.py', 'verify/extraction.py'],
            MODELS, 'b' * 40, 'c' * 40,
            max_bytes=170000,
        )
        self.assertEqual(len(chunks), 2)
        for idx, ch in enumerate(chunks, 1):
            self.assertLessEqual(len(canonical(ch)), 170000)
            cm = ch['facts']['chunk_manifest']
            self.assertEqual(cm['chunk_index'], idx)
            self.assertEqual(cm['chunk_total'], 2)
            self.assertEqual(cm['original_layer0_sha256'], facts['layer0_sha256'])
        self.assertEqual(
            chunks[0]['facts']['chunk_manifest']['bundle_sha256'],
            chunks[1]['facts']['chunk_manifest']['bundle_sha256'],
        )
        self.assertIn('verify/extraction.py', chunks[0]['facts']['sources'])
        self.assertIn('verify/amended.py', chunks[0]['facts']['sources'])
        self.assertIn('verify/aaa_pad.py', chunks[1]['facts']['sources'])

        # PR1-P1-05: verify_audit_chunk_bundle validates completeness and rejects missing/tampered chunks.
        verified = chip_audit.verify_audit_chunk_bundle(chunks, expected_layer0_sha256=facts['layer0_sha256'])
        self.assertEqual(verified['chunk_total'], 2)
        self.assertEqual(set(verified['sources']), {'verify/extraction.py', 'verify/amended.py', 'verify/aaa_pad.py'})
        with self.assertRaisesRegex(ValueError, 'at least 2'):
            chip_audit.verify_audit_chunk_bundle(chunks[:1], expected_layer0_sha256=facts['layer0_sha256'])
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            chip_audit.verify_audit_chunk_bundle(chunks, expected_layer0_sha256='f' * 64)

        # Single oversized source fails closed even in chunked mode.
        huge_files = {**files, 'verify/huge.py': b'#' + (b'x' * 270000)}
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            chip_audit.audit_request_chunks(facts, huge_files, ['verify/huge.py'], MODELS, 'b' * 40, 'c' * 40)

    def test_prioritize_design_contract_obligations_tier3_and_many_source_chunking(self):
        # PR1-P2-03: design_contract.obligations -> Tier 1; raw negative margin -> Tier 3.
        plan = {
            'schema': 'prism.development-plan/v1', 'epoch': 1,
            'atomic_gates': {
                'W_obl': {'oracle_cmd': 'verify/obl.py'},
                'W_tight': {'oracle_cmd': 'verify/tight.py'},
                'W_aux': {'oracle_cmd': 'verify/aux.py'},
            },
            'subagent_tasks': {},
            'design_contract': {
                'qualification_cmd': 'verify/run_l1.py',
                'obligations': [{'id': 'O_dc', 'node': 'W_obl', 'check': 'c1'}],
                'requirements': {
                    'R_tight': {
                        'node': 'W_tight', 'direction': 'min', 'limit_scaled': 100,
                        'conditions': {'0': {'temp': 25}},
                    },
                },
            },
        }
        layer = {
            'candidate_id': 'c1',
            'review_evidence': {
                'documents': {
                    'W_tight': {'requirements': {'R_tight': {'0': {'valid': True, 'value': 90}}}},
                },
            },
        }
        facts = {
            'layer0': layer,
            'layer0_sha256': digest(layer),
            'frozen_plan': plan,
            'obligations': [{'id': 'O_hg1', 'node': 'W_other', 'check': 'c0'}],
        }
        files = {
            'verify/obl.py': b'def o(): return 1\n',
            'verify/tight.py': b'def t(): return 2\n',
            'verify/aux.py': b'def a(): return 3\n',
        }
        ranked = chip_audit.prioritize_audit_sources(
            facts, files, explicit_sources=['verify/aux.py', 'verify/tight.py', 'verify/obl.py'],
        )
        self.assertEqual([r['selector'] for r in ranked], ['verify/obl.py', 'verify/tight.py', 'verify/aux.py'])
        self.assertEqual([r['tier'] for r in ranked], [1, 3, 4])

        # PR1-P2-02: Packing 15+ sources measures actual chunk_manifest size (no +512 overflow).
        many_files = {f'verify/src_{i:02d}_long_name.py': (f'# {i}\n' + ('x' * 5000)).encode() for i in range(16)}
        many_sources = sorted(many_files)
        many_chunks = chip_audit.audit_request_chunks(
            {'layer0': {'candidate_id': 'c1'}, 'layer0_sha256': digest({'candidate_id': 'c1'}), 'frozen_plan': plan},
            many_files, many_sources, MODELS, 'b' * 40, 'c' * 40,
            max_bytes=55000,
        )
        self.assertGreaterEqual(len(many_chunks), 2)
        for ch in many_chunks:
            self.assertLessEqual(len(canonical(ch)), 55000)
        bundle = chip_audit.verify_audit_chunk_bundle(many_chunks, expected_layer0_sha256=digest({'candidate_id': 'c1'}))
        self.assertEqual(set(bundle['sources']), set(many_sources))


if __name__ == '__main__':
    unittest.main()
