"""Regression and acceptance tests for BLE Field Proposal Phase 7 (F-1 plan_lint, C-4 fixture dedup, D-4 interview protection)."""
from __future__ import annotations

import json
import unittest

from prism_core.plan_lint import (
    interpolate_budget_refs,
    interpolate_governance_tree,
    lint_unreferenced_numeric_prose,
)
from prism_runtime.interview_session import build_starter_intent_spec, export_clean_intent
from prism_runtime.pre_hg1_controls import probe_work_oracle_controls


class Phase7F1PlanLintTests(unittest.TestCase):
    def test_f1_budget_interpolation_and_unreferenced_numeric_prose_lint(self) -> None:
        budget = {
            'total': {'area_um2': 131620, 'iq_ua': 500},
            'allocations': {'W_rf': {'area_um2': 32000}},
        }
        self.assertEqual(
            interpolate_budget_refs('Total cap is {budget:total.area_um2} um2 (RF={budget:allocations.W_rf.area_um2})', budget),
            'Total cap is 131620 um2 (RF=32000)',
        )
        tree = interpolate_governance_tree({'note': 'RF budget {budget:allocations.W_rf.area_um2}'}, budget)
        self.assertEqual(tree['note'], 'RF budget 32000')

        with self.assertRaisesRegex(ValueError, 'unknown'):
            interpolate_budget_refs('Bad {budget:total.nonexistent}', budget)

        lint = lint_unreferenced_numeric_prose(
            plan={'atomic_gates': {'W_rf': {'note': 'Decoupling cap 20 pF and wire 82 fF (total {budget:total.area_um2})'}}},
            budget_text='# Legacy estimate: 150 uA at 1.8 V\ntotal:\n  area_um2: 131620\n',
        )
        self.assertFalse(lint['blocking'])
        literals = [item['literal'] for item in lint['needs_review']]
        self.assertIn('20 pF', literals)
        self.assertIn('82 fF', literals)
        self.assertIn('150 uA', literals)
        self.assertIn('1.8 V', literals)


class Phase7C4FixtureDedupTests(unittest.TestCase):
    def test_c4_identical_per_check_good_fixtures_run_once_and_report_stats(self) -> None:
        oracle_code = (
            b'import json\n'
            b'from pathlib import Path\n'
            b'd = json.loads(Path("workspace/cells/W_a/design.json").read_text())\n'
            b'print(json.dumps({\n'
            b'  "schema": "prism.work-measurement/v1",\n'
            b'  "work": "W_a", "recipe": "r/v1", "corners": ["tt"],\n'
            b'  "checks": {"c1": "Pass" if d.get("c1") else "Fail", "c2": "Pass" if d.get("c2") else "Fail"},\n'
            b'  "budget_usage": {"area_um2": 100}, "metrics": {}, "artifacts": {}\n'
            b'}))\n'
        )
        good_bytes = json.dumps({'c1': True, 'c2': True}).encode()
        files = {
            'governance/plan.json': b'{}',
            'verify/run_work.py': oracle_code,
            'workspace/cells/W_a/design.json': json.dumps({'c1': False, 'c2': False}).encode(),
            'verify/fixtures/W_a/checks/c1/good/design.json': good_bytes,
            'verify/fixtures/W_a/checks/c1/bad/design.json': json.dumps({'c1': False, 'c2': True}).encode(),
            'verify/fixtures/W_a/checks/c2/good/design.json': good_bytes,
            'verify/fixtures/W_a/checks/c2/bad/design.json': json.dumps({'c1': True, 'c2': False}).encode(),
        }
        plan = {
            'atomic_gates': {
                'W_a': {
                    'oracle_cmd': 'verify/run_work.py',
                    'recipe': 'r/v1',
                    'corners': ['tt'],
                    'required_checks': ['c1', 'c2'],
                    'budget_axes': ['area_um2'],
                },
            },
            'subagent_tasks': {'W_a': {'write_scope': ['workspace/cells/W_a/design.json']}},
        }
        budget = {'allocations': {'W_a': {'area_um2': 500}}}
        compiled = {'works': {'W_a': {'bind_upstream_works': []}}}
        res = probe_work_oracle_controls(files, plan, budget, compiled, 'a' * 40, ['W_a'])
        self.assertTrue(res['passed'], res)
        stats = res['execution_stats']
        # 4 total jobs (2 good + 2 bad), but the 2 identical good fixtures deduplicated into 1 run -> 3 unique runs!
        self.assertEqual(stats['total_jobs'], 4)
        self.assertEqual(stats['unique_oracle_runs'], 3)
        self.assertEqual(stats['deduplicated_runs'], 1)


class Phase7D4InterviewProtectionTests(unittest.TestCase):
    def test_d4_export_preserves_prior_non_superseded_provenance(self) -> None:
        intent = build_starter_intent_spec(project='ble-d4', process_pdk='generic-pdk')
        intent['decision_provenance'] = [
            {'id': 'DEC-PRIOR', 'dimension': 'general', 'source': 'human', 'answer': 'Keep 2.4 GHz BLE beacon target'},
        ]
        entries = [
            {'decision_id': 'DEC-NEW', 'dimension': 'constraints', 'decision_source': 'human', 'decision': 'Area <= 131620 um2'},
        ]
        exported = export_clean_intent(intent, entries)
        ids = {row['id'] for row in exported['decision_provenance']}
        self.assertIn('DEC-PRIOR', ids)
        self.assertIn('DEC-NEW', ids)


if __name__ == '__main__':
    unittest.main()
