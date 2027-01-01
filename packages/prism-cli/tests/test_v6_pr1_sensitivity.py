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
from prism_runtime.pre_hg1_controls import probe_work_oracle_controls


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
        with self.assertRaisesRegex(ValueError, 'easier corner'):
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
        with self.assertRaisesRegex(ValueError, 'analytic_bound_scaled'):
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

    def test_chip_audit_facts_surfaces_control_sensitivity_summary(self):
        plan = {'schema': 'prism.development-plan/v1', 'epoch': 1, 'atomic_gates': {}, 'subagent_tasks': {}}
        contract = {'schema': 'prism.design-contract/v2'}
        manifest = {'hg2_closure_items': []}
        sens = [{'work': 'W1', 'changed_files': ['design.json'], 'observed_failed_checks': ['gain']}]
        layer = {
            'candidate_id': 'c1',
            'parent_hg1': {'manifest_sha256': digest(manifest), 'plan_sha256': digest(plan)},
            'review_evidence': {'control_sensitivity_summary': sens},
        }
        files = {
            'governance/plan.json': canonical(plan),
            'governance/contract.json': canonical(contract),
            'verify/run_work.py': b'print("{}")\n',
        }
        facts = chip_audit._facts(layer, files, files, manifest)
        self.assertEqual(facts['control_sensitivity_summary'], sens)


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

        # Single oversized source fails closed even in chunked mode.
        huge_files = {**files, 'verify/huge.py': b'#' + (b'x' * 270000)}
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            chip_audit.audit_request_chunks(facts, huge_files, ['verify/huge.py'], MODELS, 'b' * 40, 'c' * 40)


if __name__ == '__main__':
    unittest.main()
