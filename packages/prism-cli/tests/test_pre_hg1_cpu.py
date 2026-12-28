"""Pre-HG1 CPU accounting, preflight and DAG completion on disposable projects."""
import json
import os
import subprocess
import sys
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
            proc = subprocess.run([sys.executable, '-m', 'prism_runtime', 'ralplan-check', '--root', str(self.root),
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
            proc = subprocess.run([sys.executable, '-m', 'prism_runtime', 'ralplan-check', '--root', str(self.root),
                '--intent', str(ip), '--ralplan', '-', '--json'], input=json.dumps(rp), text=True, capture_output=True)
            self.assertFalse(json.loads(proc.stdout)['freeze_allowed'])

    def test_changed_oracle_input_cannot_reuse_a_passing_work(self):
        from hashlib import sha256
        from prism_core.canonical import digest
        from prism_runtime.pre_hg1_controls import select_spot_check_work
        self.controls()
        oracle = self.root / 'verify/run_work.py'
        oracle.write_text(oracle.read_text().replace('st = "Pass" if ok',
            'if wid == "W_analog" and json.loads(Path("governance/plan.json").read_bytes())["compute_budget"]["pre_hg1_max_cpu_minutes"] != 780: ok = True\nst = "Pass" if ok'))
        self.plan(780)
        self.assertEqual(self.measure()['status'], 'EVIDENCE_READY')
        for cap in range(781, 820):
            self.plan(cap)
            seed = digest({p.relative_to(self.root).as_posix(): sha256(p.read_bytes()).hexdigest()
                           for p in self.root.rglob('*') if p.is_file() and '.git' not in p.parts})
            if select_spot_check_work(['W_analog', 'W_digital'], seed=seed) == 'W_digital':
                break
        warm = self.measure()
        fresh = run_ralplan_evidence_pass(self.root)
        self.assertEqual(warm['oracle_controls']['spot_checked_work'], 'W_digital')
        self.assertEqual(fresh['status'], 'MECHANICAL_BLOCKED')
        self.assertEqual(warm['status'], fresh['status'])
        self.assertNotIn('W_analog', warm['oracle_controls']['cache_hits'])

    def test_stop_before_any_measurement_with_correct_spot(self):
        self.controls()
        self.plan(780)
        cold = self.measure()
        self.assertEqual(cold['status'], 'EVIDENCE_READY')
        spot = cold['oracle_controls']['spot_checked_work']
        history = json.loads(self.ledger.read_bytes())['timings']
        self.assertEqual({k.split(':')[1] for k in history['full/controls'] if k.startswith('controls:')}, {'W_analog', 'W_digital'})
        history['full/controls'] = {'other': 47 * 60_000, 'controls:' + spot: 140 * 60_000, 'probes:' + spot: 0}
        write_pre_hg1_cpu_ledger(self.ledger, 689 * 60_000, timings=history)
        before = self.ledger.read_bytes()
        with patch('prism_runtime.pre_hg1_runner._run_feasibility', side_effect=AssertionError('started EDA')):
            result = self.measure()
        self.assertEqual(result['status'], 'MECHANICAL_BLOCKED')
        self.assertEqual(result['pre_hg1_estimate']['spot_checked_work'], spot)
        self.assertEqual(result['pre_hg1_estimate']['estimated_cpu_minutes'], 187)
        self.assertEqual(result['pre_hg1_budget']['remaining_cpu_minutes'], 91)
        self.assertIn(spot, result['blocked_reasons'][0]['actual'])
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(result['walking_skeleton_evidence']['executed_works'], [])

    def test_estimate_stops_at_exact_limit_even_with_unknown_work(self):
        from prism_core.compute_budget import estimate_pre_hg1_budget, evaluate_pre_hg1_budget

        usage = evaluate_pre_hg1_budget({'max_cpu_minutes': 720, 'pre_hg1_max_cpu_minutes': 780},
                                        spent_pre_hg1_cpu_ms=689 * 60_000)
        costs = {'other': None, 'controls:W_rf_sch': 91 * 60_000}
        forecast = estimate_pre_hg1_budget(usage, costs, 'W_rf_sch')
        self.assertTrue(forecast['insufficient'])
        self.assertIsNone(forecast['estimated_cpu_minutes'])
        self.assertEqual(forecast['unknown'], ['other'])
        costs['controls:W_rf_sch'] -= 1
        self.assertFalse(estimate_pre_hg1_budget(usage, costs, 'W_rf_sch')['insufficient'])

    def test_integrated_timing_and_warm_schedule(self):
        from tests.test_ble_phase3_a1 import Phase3IntegrationControlsTests

        self.controls()
        fixture = Phase3IntegrationControlsTests()
        plan = json.loads(self.path.read_bytes())
        plan['integration_gate'] = fixture._plan()['integration_gate']
        self.path.write_text(json.dumps(plan))
        (self.root / 'verify/run_top.py').write_bytes(fixture._top_oracle())
        for kind in ('good', 'bad'):
            folder = self.root / 'verify/fixtures/I_top' / kind / 'workspace/top'
            folder.mkdir(parents=True)
            (folder / 'top.json').write_text(json.dumps({'clean': kind == 'good'}))
        self.plan(780)
        cold = self.measure()
        self.assertEqual(cold['status'], 'EVIDENCE_READY')
        self.assertIn('integration:I_top', cold['pre_hg1_estimate']['unknown'])
        timing = json.loads(self.ledger.read_bytes())['timings']['full/controls']
        self.assertGreater(timing['integration:I_top'], 0)
        self.assertTrue(all(timing['probes:' + w] > 0 for w in ('W_analog', 'W_digital')))
        warm = self.measure()
        spot = warm['oracle_controls']['spot_checked_work']
        self.assertEqual(set(warm['pre_hg1_estimate']['costs_ms']), {
            'other', 'controls:' + spot, 'probes:' + spot, 'integration:I_top',
        })
        self.assertFalse(warm['pre_hg1_estimate']['unknown'])
        self.assertNotIn('cache_hit', warm['integration_controls'])
        self.assertNotIn('completed', json.loads(self.ledger.read_bytes()))
        (folder / 'top.json').write_text(json.dumps({'clean': True}))
        self.plan(900)
        self.assertEqual(self.measure()['status'], 'MECHANICAL_BLOCKED')
        self.assertEqual(self.measure()['status'], 'MECHANICAL_BLOCKED')

    def test_dag_costs_separated_from_controls_fast_and_incomplete_passes(self):
        self.plan(780)
        measured = self.measure()
        self.assertEqual(measured['status'], 'EVIDENCE_READY')
        self.assertIn('dag_work:W_analog', measured['pre_hg1_estimate']['unknown'])
        hist = json.loads(self.ledger.read_bytes())['timings']
        self.assertTrue(hist['full/dag']['dag_work:W_analog'] > 0)
        self.assertNotIn('dag_integration:I_top', hist['full/dag'])
        self.assertIn('other', self.measure(check_mode='fast')['pre_hg1_estimate']['unknown'])
        self.controls()
        self.plan(781)
        self.assertIn('other', self.measure()['pre_hg1_estimate']['unknown'])
        before = read_pre_hg1_cpu_ledger(self.ledger)
        with patch('prism_runtime.pre_hg1_runner._probe_real_works', side_effect=RuntimeError('interruption')):
            with self.assertRaisesRegex(RuntimeError, 'interruption'):
                self.measure()
        self.assertGreater(read_pre_hg1_cpu_ledger(self.ledger), before)
        self.assertIn('controls:W_analog', json.loads(self.ledger.read_bytes())['timings']['full/controls'])

    def test_cap_raise_after_success_still_measures_and_checks_tools(self):
        from prism_runtime import pre_hg1_runner as runner
        self.plan(600)
        self.assertEqual(self.measure()['status'], 'EVIDENCE_READY')
        write_pre_hg1_cpu_ledger(self.ledger, 600 * 60000)
        self.assertEqual(self.measure()['status'], 'MECHANICAL_BLOCKED')
        self.plan(780)
        with patch.object(runner, '_run_feasibility', wraps=runner._run_feasibility) as feas, patch.object(
            runner, '_check_toolchain', wraps=runner._check_toolchain,
        ) as tools:
            result = self.measure()
            self.assertEqual(result['status'], 'EVIDENCE_READY')
            self.assertNotIn('resumed_from', result)
            feas.assert_called_once()
            tools.assert_called_once()

    @unittest.skipUnless(hasattr(os, 'wait4'), 'POSIX per-child accounting')
    def test_concurrent_children_and_timeout_preserve_only_complete_samples(self):
        from concurrent.futures import ThreadPoolExecutor
        from sys import executable
        from prism_runtime.oracle_cpu import observe, run_oracle_process
        from prism_runtime.pre_hg1_cpu import _PassMeter

        meter = _PassMeter(self.ledger, active=True, mode='full/controls')
        meter.history = {meter.mode: {'controls:unfinished': 123}}
        def run(key):
            with observe(meter.samples, key):
                return run_oracle_process([executable, '-c', 'sum(range(100000))'], timeout=5)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for child in pool.map(run, ['controls:A', 'controls:B']):
                self.assertEqual(child.returncode, 0)
        with self.assertRaises(subprocess.TimeoutExpired), observe(meter.samples, 'controls:unfinished'):
            run_oracle_process([executable, '-c', 'import time; time.sleep(3)'], timeout=0.08)
        first = meter.charge()
        self.assertEqual(first, meter.charge())
        doc = json.loads(self.ledger.read_bytes())
        self.assertEqual(doc['spent_cpu_ms'], first)
        saved = doc['timings'][meter.mode]
        self.assertEqual(saved['controls:unfinished'], 123)
        self.assertTrue(all(saved['controls:' + w] > 0 for w in 'AB'))

    def test_observed_usage_does_not_decrease_after_a_killed_wrapper(self):
        from prism_runtime.pre_hg1_cpu import _PassMeter
        meter = _PassMeter(None)
        with patch('prism_runtime.pre_hg1_cpu._running_children_ms', side_effect=[700, 0]):
            peak = meter.elapsed_ms()
            self.assertGreaterEqual(meter.elapsed_ms(), peak)

    def test_incomplete_probe_is_not_cached_and_real_gate_failure_is_retained(self):
        self.controls()
        self.plan(780)
        with patch('prism_runtime.pre_hg1_runner._execute_work_in_isolated_scratch',
                   side_effect=subprocess.TimeoutExpired('synthetic', 1)):
            self.measure()
        retry = self.measure()
        self.assertEqual(set(k for k in retry['pre_hg1_estimate']['costs_ms'] if k.startswith('probes:')),
                         {'probes:W_analog', 'probes:W_digital'})
        warm = self.measure()
        self.assertEqual(len([k for k in warm['pre_hg1_estimate']['costs_ms'] if k.startswith('probes:')]), 1)

    def test_real_dag_separates_skeleton_and_selected_gate_from_budget_checks(self):
        from types import SimpleNamespace
        from prism_core.chip_dag import evaluate_pre_hg1_dag

        nodes = {name: {'kind': kind, 'status': 'Valid'} for name, kind in (
            ('G1_walking_skeleton', 'Check'), ('W_a', 'Work'), ('A_budget_check', 'Check'),
            ('I_top', 'Integration'), ('I_sub', 'Integration'))}
        nodes['A_budget_check']['verdict'] = 'Pass'
        nodes['I_sub']['status'] = 'Unverified'
        run = {'dag_status': {'nodes': nodes}, 'executed_works': ['W_a'], 'failed_works': {},
               'compute_budget_status': {'status': 'OK'}, 'integration_results': {
                   'I_top': {'gate': {'result': 'Pass'}, 'measurement': {'checks': {'drc': 'Pass'}}}}}
        def completed():
            defs = tuple(SimpleNamespace(id=k, kind=v['kind']) for k, v in nodes.items())
            return evaluate_pre_hg1_dag(run, defs, integration_id='I_top')['passed']
        self.assertTrue(completed())
        run['compute_budget_status']['status'] = 'UNVERIFIED'
        self.assertFalse(completed())
        run['compute_budget_status']['status'] = 'OK'
        nodes['I_top']['status'] = 'Unverified'
        self.assertFalse(completed())
        nodes['I_top']['status'] = 'Valid'
        del nodes['A_budget_check']
        self.assertFalse(completed())

    def test_known_cost_stop_is_reported_by_cli_before_measurement(self):
        self.plan(780)
        data = {'full/dag': {'dag_work:W_digital': 187 * 60000, 'other': 0}}
        write_pre_hg1_cpu_ledger(self.ledger, 689 * 60000, timings=data)
        output = self.ledger.parent / 'result.json'
        proc = subprocess.run([sys.executable, '-m', 'prism_runtime', 'ralplan-evidence', '--root', str(self.root),
            '--pre-hg1-budget-ledger', str(self.ledger), '--output', str(output), '--json'], text=True, capture_output=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report, {**json.loads(output.read_bytes()), 'can_promote': False, 'can_approve_from_file': False})
        self.assertEqual(report['blocked_reasons'][0]['code'], 'PRE_HG1_BUDGET_INSUFFICIENT')
        self.assertEqual(report['pre_hg1_estimate']['unknown'], ['dag_work:W_analog'])
        self.assertEqual(report['pre_hg1_estimate']['known_cpu_ms'], 187 * 60000)
        self.assertEqual(report['walking_skeleton_evidence']['executed_works'], [])
