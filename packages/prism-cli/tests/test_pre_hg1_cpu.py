"""Pre-HG1 reference timing, controls, cache and completion on disposable projects."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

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

    def plan(self, revision):
        # Vary an actual verifier input, without resurrecting a CPU policy.
        (self.root / 'verify/control_revision').write_text(str(revision))
        _git(self.root, 'add', '--all')
        _git(self.root, 'commit', '-qm', 'update isolated control fixture')

    def measure(self, **kwargs):
        return run_ralplan_evidence_pass(self.root, cache_dir=self.cache, use_cache=True, **kwargs)

    def test_unknown_cpu_preserves_valid_evidence_and_is_not_zero(self):
        with patch('prism_runtime.pre_hg1_cpu._process_cpu_ms', return_value=None):
            ev = self.measure()
        self.assertEqual(ev['status'], 'EVIDENCE_READY')
        self.assertIsNone(ev['cpu_observations']['cpu_ms'])
        self.assertIn(ev['cpu_observations']['status'], ('unknown', 'partial'))
        self.assertNotIn('pre_hg1_budget', ev)
        self.assertFalse(self.ledger.exists())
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

    def test_no_cpu_admission_or_completion_ceiling(self):
        with patch('prism_runtime.pre_hg1_cpu._PassMeter.elapsed_ms', return_value=10**10):
            result = self.measure()
        self.assertEqual(result['status'], 'EVIDENCE_READY')
        self.assertEqual(result['cpu_observations']['cpu_ms'], 10**10)
        self.assertGreaterEqual(result['cpu_observations']['wall_ms'], 0)

    def test_observations_and_cleanup_failures_are_distinct(self):
        from prism_runtime.oracle_cpu import Charge
        missing = Charge(started=True, timing_missing=True)
        self.assertTrue(missing.attempted)
        self.assertIsNone(missing.completed())
        self.assertFalse(Charge(started=True, launch_failed=True).attempted)
        for charge in (Charge(unknown=True), Charge(pid=999)):
            with self.assertRaisesRegex(ValueError, 'cleanup'):
                charge.completed()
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

    def test_warm_controls_still_execute_the_spot_check(self):
        self.controls()
        self.plan(780)
        cold = self.measure()
        warm = self.measure()
        self.assertEqual(cold['status'], 'EVIDENCE_READY')
        self.assertEqual(cold['status'], warm['status'])
        self.assertEqual(len(warm['oracle_controls']['cache_hits']), 1)
        self.assertIn('by_node', warm['cpu_observations'])
    def test_changed_oracle_input_cannot_reuse_a_passing_work(self):
        from hashlib import sha256
        from prism_core.canonical import digest
        from prism_runtime.pre_hg1_controls import select_spot_check_work
        self.controls()
        oracle = self.root / 'verify/run_work.py'
        oracle.write_text(oracle.read_text().replace('st = "Pass" if ok',
            'if wid == "W_analog" and Path("verify/control_revision").read_text() != "780": ok = True\nst = "Pass" if ok'))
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

    def test_no_approval_from_a_stale_timing_record(self):
        self.ledger.write_bytes(b'{"spent_cpu_ms":999999999}')
        old = self.ledger.read_bytes()
        ev = self.measure()
        self.assertEqual(ev['status'], 'EVIDENCE_READY')
        self.assertEqual(self.ledger.read_bytes(), old)
        self.assertNotIn('pre_hg1_estimate', ev)
    def test_concurrent_children_and_timeout_preserve_only_complete_samples(self):
        from concurrent.futures import ThreadPoolExecutor
        from sys import executable
        from prism_runtime.oracle_cpu import observe, run_oracle_process
        from prism_runtime.pre_hg1_cpu import _PassMeter

        meter = _PassMeter()
        def run(key):
            with observe(meter.samples, key):
                return run_oracle_process([executable, '-c', 'sum(range(100000))'], timeout=5)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for child in pool.map(run, ['controls:A', 'controls:B']):
                self.assertEqual(child.returncode, 0)
        with self.assertRaises(subprocess.TimeoutExpired), observe(meter.samples, 'controls:unfinished'):
            run_oracle_process([executable, '-c', 'import time; time.sleep(3)'], timeout=0.08)
        samples = meter.summary()['by_node']
        self.assertEqual(samples['controls:unfinished']['status'], 'unknown')
        self.assertTrue(all(samples['controls:'+w]['cpu_ms'] > 0 for w in 'AB'))
        self.assertFalse(self.ledger.exists())

    def test_incomplete_probe_is_not_cached_and_real_gate_failure_is_retained(self):
        self.controls()
        self.plan(780)
        with patch('prism_runtime.pre_hg1_runner._execute_work_in_isolated_scratch',
                   side_effect=subprocess.TimeoutExpired('synthetic', 1)):
            self.measure()
        retry = self.measure()
        self.assertEqual(set(k for k in retry['cpu_observations']['by_node'] if k.startswith('probes:')),
                         {'probes:W_analog', 'probes:W_digital'})
        warm = self.measure()
        self.assertEqual(len([k for k in warm['cpu_observations']['by_node'] if k.startswith('probes:')]), 1)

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

    def test_cli_discloses_observation_without_a_budget(self):
        proc = subprocess.run([sys.executable, '-m', 'prism_runtime', 'ralplan-evidence', '--root', str(self.root),
                               '--json'], text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertIn('wall_ms', report['cpu_observations'])
        self.assertFalse(report['can_promote'])
