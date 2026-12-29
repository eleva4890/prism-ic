"""Unit tests for the HG1 DevelopmentPlan validator (prism.development-plan/v1)."""
from copy import deepcopy
from pathlib import Path
import unittest

from prism_core.canonical import canonical
from prism_core.dag import compile_dag
from prism_core.plan import validate_plan
from prism_runtime.brief import MANIFEST_SCHEMA, hg1_dossier, hg1_manifest
from prism_runtime.documents import parse_dag, parse_json, parse_quantities

TEMPLATES = Path(__file__).resolve().parents[1] / 'prism_runtime/templates'


class DevelopmentPlanTests(unittest.TestCase):
    def _load(self, subdir=''):
        base = TEMPLATES / subdir if subdir else TEMPLATES
        nodes = compile_dag(parse_dag((base / 'dag.yaml').read_bytes()))
        budget = parse_quantities((base / 'budget.yaml').read_bytes())
        plan = parse_json((base / 'plan.json').read_bytes())
        return plan, nodes, budget

    def test_all_packaged_templates_validate(self):
        for subdir in ('', 'dac', 'sensor'):
            with self.subTest(profile=subdir or 'mock'):
                plan, nodes, budget = self._load(subdir)
                digest = validate_plan(plan, nodes, budget, epoch=1)
                self.assertEqual(len(digest), 64)

    def test_rejects_mismatched_works_write_scope_axes_and_attempts(self):
        plan, nodes, budget = self._load('sensor')

        missing_work = deepcopy(plan)
        missing_work['dag']['work_nodes'] = ['W_analog']
        with self.assertRaisesRegex(ValueError, 'work_nodes'):
            validate_plan(missing_work, nodes, budget)

        bad_scope = deepcopy(plan)
        bad_scope['subagent_tasks']['W_analog']['write_scope'] = ['governance/contract.json']
        with self.assertRaisesRegex(ValueError, 'write_scope'):
            validate_plan(bad_scope, nodes, budget)

        bad_axis = deepcopy(plan)
        bad_axis['atomic_gates']['W_analog']['budget_axes'] = ['nonexistent_axis']
        with self.assertRaisesRegex(ValueError, 'budget axes'):
            validate_plan(bad_axis, nodes, budget)

        bad_attempts = deepcopy(plan)
        bad_attempts['subagent_tasks']['W_digital']['max_attempts'] = 0
        with self.assertRaisesRegex(ValueError, 'max_attempts'):
            validate_plan(bad_attempts, nodes, budget)

        empty_checks = deepcopy(plan)
        empty_checks['atomic_gates']['W_digital']['required_checks'] = []
        with self.assertRaisesRegex(ValueError, 'non-empty'):
            validate_plan(empty_checks, nodes, budget)

        bad_warn = deepcopy(plan)
        bad_warn['compute_budget']['warn_pct'] = 100
        with self.assertRaisesRegex(ValueError, 'warn_pct'):
            validate_plan(bad_warn, nodes, budget)

        # PHY-011: stop_pct < 100 (e.g. 85% to protect 15% reserve) MUST be accepted when warn_pct < stop_pct.
        protected_stop = deepcopy(plan)
        protected_stop['compute_budget']['reserve_pct'] = 15
        protected_stop['compute_budget']['warn_pct'] = 70
        protected_stop['compute_budget']['stop_pct'] = 85
        self.assertEqual(len(validate_plan(protected_stop, nodes, budget)), 64)

        protected_stop_80 = deepcopy(protected_stop)
        protected_stop_80['compute_budget']['warn_pct'] = 80
        self.assertEqual(len(validate_plan(protected_stop_80, nodes, budget)), 64)

        warn_eq_stop = deepcopy(protected_stop)
        warn_eq_stop['compute_budget']['warn_pct'] = 85
        with self.assertRaisesRegex(ValueError, 'warn_pct must be less than stop_pct'):
            validate_plan(warn_eq_stop, nodes, budget)

        bad_stop_high = deepcopy(plan)
        bad_stop_high['compute_budget']['stop_pct'] = 101
        with self.assertRaisesRegex(ValueError, 'stop_pct'):
            validate_plan(bad_stop_high, nodes, budget)

        bad_stop_low = deepcopy(plan)
        bad_stop_low['compute_budget']['stop_pct'] = 49
        with self.assertRaisesRegex(ValueError, 'stop_pct'):
            validate_plan(bad_stop_low, nodes, budget)

        bad_stagnation = deepcopy(plan)
        bad_stagnation['abort_policy']['stagnation_limit'] = 0
        with self.assertRaisesRegex(ValueError, 'stagnation_limit'):
            validate_plan(bad_stagnation, nodes, budget)

    def test_hg1_dossier_and_manifest_render_all_sections_without_in_repo_approval(self):
        plan, _, budget = self._load('sensor')
        facts = {
            'domain': 'undine', 'gate_type': 'hg1_walking_skeleton', 'recipe': 'sensor-dc/v1',
            'epoch': 1, 'commit_sha': 'a' * 40, 'plan_sha256': 'b' * 64, 'raw_sha256': 'c' * 64,
            'blockers': [], 'budget': budget, 'floorplan': {'tile_um': [202, 310]},
            'cold_margin_uv': 120000, 'gate1_area_margin_estimate_um2': 11668,
            'rtl': {'read_q16': [1000, 2000, 3000]}, 'watchlist': [{'id': 'WL-1', 'status': 'open'}],
        }
        report = {
            'status': 'ready_for_review', 'facts': facts, 'facts_sha256': 'd' * 64,
            'narrative': {'decision': '<script>x</script>', 'rejected_alternative': '1x1 tile',
                          'handoff_risk': 'cold corner'},
            'audit': {'verdict': 'pass_with_caveats', 'axes': {}, 'falsification_scenarios': ['f1'],
                      'unverified_blind_spots': ['b1'], 'assertion_candidate': 'a1'},
        }
        models = {'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
                  'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
                  'prism-reviewer': 'anthropic/claude-opus-4-6:high'}
        manifest = hg1_manifest(report, plan=plan, models=models)
        self.assertEqual(manifest['schema'], MANIFEST_SCHEMA)
        self.assertEqual(manifest['approval_authority'], 'external_personal_ledger')
        self.assertNotIn('approval', manifest)
        self.assertTrue(all(manifest['required_prechecks'].values()))
        self.assertTrue(canonical(manifest))

        dossier = hg1_dossier(report, plan=plan, models=models, manifest=manifest)
        for sec in ('## 0.', '## 1.', '## 2.', '## 3.', '## 4.', '## 5.', '## 6.', '## 7.', '## 8.'):
            self.assertIn(sec, dossier)
        self.assertNotIn('<script>', dossier)
        self.assertNotIn('25.00 units', dossier)
        self.assertNotIn('$', dossier)
        self.assertIn('W_analog', dossier)
        self.assertIn('W_digital', dossier)
        self.assertIn('条件付き承認は禁止', dossier)

        eco_facts = {**facts, 'epoch': 2, 'environment': {'active_deltas': [{'id': 'D1'}],
                                                           'carry_over_candidates': ['W_digital'],
                                                           'applied_calibration': {}}}
        eco_dossier = hg1_dossier({**report, 'facts': eco_facts}, plan=plan, models=models)
        self.assertIn('ECO_REAPPROVAL', eco_dossier)
        self.assertIn('[ECO Re-Approval Diff Only]', eco_dossier)
