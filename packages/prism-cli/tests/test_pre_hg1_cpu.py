"""Pre-HG1 CPU accounting, preflight and DAG completion on disposable projects."""
import json
import os
import subprocess
from prism_runtime.oracle_sandbox import BudgetAccountant
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core.compute_budget import evaluate_compute_budget, extract_plan_budget_policy
from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
from prism_runtime.pre_hg1_ledger import read_pre_hg1_cpu_ledger, write_pre_hg1_cpu_ledger
from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
from tests.test_pre_hg1 import _build_ralplan_from_evidence, _git, _init_chip_repo, _install_control_oracle, _sample_intent


class PreHg1CpuTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'chip'
        _init_chip_repo(self.root)
        self.path = self.root / 'governance/plan.json'
        self.ledger = Path(tmp.name) / 'cpu.json'
        self.cache = Path(tmp.name) / 'cache'

    def plan(self, cap, epoch=720):
        plan = json.loads(self.path.read_bytes())
        plan['compute_budget'].update(max_cpu_minutes=epoch, pre_hg1_max_cpu_minutes=cap)
        self.path.write_text(json.dumps(plan))
        _git(self.root, 'add', '--all')
        _git(self.root, 'commit', '-qm', 'set test CPU limits')
        return plan

    def measure(self, **kwargs):
        return run_ralplan_evidence_pass(self.root, pre_hg1_budget_ledger=self.ledger,
                                         cache_dir=self.cache, use_cache=True, **kwargs)

    def test_separate_limits_and_owner_relaxation(self):
        self.plan(720)
        old = self.path.read_bytes()
        plan = self.plan(1260)
        self.assertEqual(self.measure()['status'], 'EVIDENCE_READY')
        policy = extract_plan_budget_policy(plan)
        self.assertEqual(policy['pre_hg1_max_cpu_minutes'], 1260)
        self.assertFalse(evaluate_compute_budget(policy, spent_cpu_minutes=720)['hard_stop'])
        self.assertTrue(evaluate_compute_budget(policy, spent_cpu_minutes=721)['hard_stop'])
        key = 'governance/plan.json'
        diff = compute_pre_hg1_condition_diff({key: old}, {key: self.path.read_bytes()})
        self.assertIn('compute_budget.pre_hg1_max_cpu_minutes', [r['target'] for r in diff['relaxations']])
        for cap in (0, -1, True, 1_000_001):
            self.plan(cap)
            with self.assertRaisesRegex(ValueError, 'pre_hg1_max_cpu_minutes'):
                self.measure()

    def controls(self):
        _install_control_oracle(self.root)
        for wid in ('W_analog', 'W_digital'):
            for kind in ('good', 'bad'):
                folder = self.root / 'verify' / 'fixtures' / wid / kind
                folder.mkdir(parents=True)
                (folder / 'design.json').write_text(json.dumps({
                    'implemented': True, 'area_um2': 10000, 'idd_ua': 10,
                    'drc_clean': True, 'functional_pass': kind == 'good',
                }))

    def test_epoch_and_pre_hg1_execution_are_independent(self):
        self.plan(1260)
        write_pre_hg1_cpu_ledger(self.ledger, 876 * 60000)
        real = BudgetAccountant.record_completion_locked

        def slow(accountant, label, elapsed, *, is_work):
            return real(accountant, label, 721 * 60000, is_work=is_work)

        with patch.object(BudgetAccountant, 'record_completion_locked', slow):
            result = self.measure(max_workers=1)
        self.assertEqual(result['status'], 'EVIDENCE_READY')
        self.assertEqual(len(result['walking_skeleton_evidence']['executed_works']), 2)
        self.assertLess(read_pre_hg1_cpu_ledger(self.ledger), 877 * 60000)
        write_pre_hg1_cpu_ledger(self.ledger, 1260 * 60000)
        self.assertEqual(self.measure()['blocked_reasons'][0]['code'], 'PRE_HG1_BUDGET_REACHED')

    def test_exact_cap_between_works(self):
        self.plan(600)
        real = BudgetAccountant.record_completion_locked
        elapsed = [0]

        def reached(accountant, *args, **kwargs):
            elapsed[0] = 600 * 60000
            return real(accountant, *args, **kwargs)

        with patch.object(BudgetAccountant, 'record_completion_locked', reached), patch(
            'prism_runtime.pre_hg1_runner._PassMeter.elapsed_ms', side_effect=lambda: elapsed[0],
        ):
            result = self.measure(max_workers=1, intent_spec=_sample_intent())
        self.assertEqual(result['status'], 'MECHANICAL_BLOCKED')
        skeleton = result['walking_skeleton_evidence']
        self.assertFalse(skeleton['dag_dry_run_passed'])
        self.assertEqual(len(skeleton['executed_works']), 1)
        self.assertEqual(len(result['unverified_works']), 1)
        self.assertIn('PRE_HG1_BUDGET_REACHED', [r['code'] for r in result['blocked_reasons']])

    def test_gate_rejects_partial_dag_despite_pass_flag(self):
        self.plan(600)
        intent = _sample_intent()
        ev = self.measure(intent_spec=intent)
        self.assertEqual(ev['status'], 'EVIDENCE_READY')
        ip = self.root.parent / 'intent.json'
        ip.write_text(json.dumps(intent))
        for partial in (0, 1, 2):
            if partial == 2:
                ev['walking_skeleton_evidence']['oracle_controls_passed'] = True
            elif partial:
                ev['walking_skeleton_evidence']['executed_works'].pop()
            rp = _build_ralplan_from_evidence(intent, ev)
            proc = subprocess.run([os.environ['PRISM_CLI'], 'ralplan-check', '--root', str(self.root),
                '--intent', str(ip), '--ralplan', '-', '--json'], input=json.dumps(rp), text=True, capture_output=True)
            self.assertTrue(proc.stdout, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)['freeze_allowed'], not partial)

    def test_no_work_after_cap_with_or_without_ledger(self):
        self.plan(600)
        with patch('prism_runtime.pre_hg1_runner._PassMeter.elapsed_ms', return_value=600 * 60000), patch(
            'prism_runtime.pre_hg1_runner._check_toolchain',
        ) as smoke:
            for result in (self.measure(), run_ralplan_evidence_pass(self.root)):
                self.assertEqual(result['status'], 'MECHANICAL_BLOCKED')
                self.assertTrue(result['pre_hg1_budget']['budget_reached'])
            smoke.assert_not_called()

    def test_budget_check_cannot_disappear_from_ralplan(self):
        self.plan(600)
        intent = _sample_intent()
        ev = self.measure(intent_spec=intent)
        ip = self.root.parent / 'intent.json'
        ip.write_text(json.dumps(intent))
        ws = ev['walking_skeleton_evidence']
        for verdict in (None, 'Fail'):
            if verdict:
                ws.update(budget_check_verdict=verdict, oracle_controls_passed=True)
            else:
                del ws['budget_check_verdict']
            rp = _build_ralplan_from_evidence(intent, ev)
            proc = subprocess.run([os.environ['PRISM_CLI'], 'ralplan-check', '--root', str(self.root),
                '--intent', str(ip), '--ralplan', '-', '--json'], input=json.dumps(rp), text=True, capture_output=True)
            self.assertFalse(json.loads(proc.stdout)['freeze_allowed'])
