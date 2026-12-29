"""Rev.5.2 regression cases, using disposable inputs only."""
import unittest
from copy import deepcopy

from prism_core import design_contract as dc
from prism_core.canonical import digest
from tests.test_rev51_contract import make_plan


class ContinuityTests(unittest.TestCase):
    def test_missing_corner_and_multiple_checks(self):
        p = make_plan()
        rules = p['design_contract']['requirements']
        rule = rules['R1']
        rule['domain']['corner'] = ['TT']
        for row in rule['conditions'].values():
            row['corner'] = 'TT'
        spec = dict(rule, id='R1', tier='hard', verification_bindings=[dict(work='W_osc', check='step', corner='FS')])
        intent = dict(specifications=[spec])
        with self.assertRaises(ValueError):
            dc.validate_contract(p, intent)
        spec['verification_bindings'][0]['corner'] = 'TT'
        dc.validate_contract(p, intent)
        spec['verification_bindings'].append(dict(work='W_osc', check='swing'))
        with self.assertRaises(ValueError):
            dc.validate_contract(p, intent)
        p['atomic_gates']['W_osc']['required_checks'].append('swing')
        rules['R1b'] = dict(rule, check='swing', requirement_id='R1')
        dc.validate_contract(p, intent)

    def test_unknown_and_missing_statistic(self):
        for update in (dict(monte_carlo={}), dict(mode='mc'), dict(mode='quantile'), dict(mc=None)):
            p = make_plan()
            p['design_contract']['requirements']['R1'].update(update)
            with self.assertRaises(ValueError):
                dc.validate_contract(p)

    def test_mismatched_aggregate(self):
        r = make_plan()['design_contract']['requirements']['R1']
        rows = {c: dict(point=x, contract_sha256=digest(r), value=59000, valid=True, file='trace',
                        sha256='f'*64, idealizations=[]) for c, x in r['conditions'].items()}
        m = dict(metrics={'step': 62700}, artifacts={'trace': 'f'*64})
        a = dict(nodes={'W_osc': dict(files={'trace': dict(sha256='f'*64, bytes=3, relpath='W_osc/trace')})})
        with self.assertRaises(ValueError):
            dc.verify_results(r, rows, 'W_osc', m, a, {})
        m['metrics']['step'] = 59000
        dc.verify_results(r, deepcopy(rows), 'W_osc', m, a, {})


class AccountingTests(unittest.TestCase):
    def test_detached_child_and_timeout(self):
        import subprocess
        import sys
        from prism_runtime.oracle_cpu import Charge, charging, run_oracle_process
        child = 'import time; t=time.process_time() + .15\nwhile time.process_time()<t: pass'
        launch = ('import subprocess,sys; subprocess.Popen([sys.executable,"-c",'+repr(child)+'],'
                  'start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)')
        with charging(Charge()) as total:
            run_oracle_process([sys.executable, '-c', launch], timeout=4)
            first = total.measured()
            self.assertGreaterEqual(first, 150)
            with self.assertRaises(subprocess.TimeoutExpired):
                run_oracle_process([sys.executable, '-c', 'while True: pass'], timeout=.25)
            self.assertGreater(total.measured(), first)

    def test_final_budget_uses_reserve_not_search_threshold(self):
        from prism_core.compute_budget import evaluate_compute_budget, extract_plan_budget_policy
        p = make_plan()
        p['compute_budget']['hg2_cpu_minutes'] = 90
        policy = extract_plan_budget_policy(p, max_attempts=5)
        def stopped(ms, final):
            return evaluate_compute_budget(policy, spent_cpu_ms=ms*60000, attempts_used=1,
                                           final_verification=final)['hard_stop']
        self.assertTrue(stopped(10, False))
        self.assertFalse(stopped(96, True))
        self.assertTrue(stopped(101, True))


class EvidenceTests(unittest.TestCase):
    @staticmethod
    def layer(value):
        from prism_core.canonical import canonical
        rule = make_plan()['design_contract']['requirements']['R1']
        rule.update(evidence_format='condition-values/v1', evidence='step.values.json')
        rows = {k: dict(value=value, point=v, file=rule['evidence']) for k, v in rule['conditions'].items()}
        vec = dc.condition_values(rule, rows)
        for row in rows.values():
            row['sha256'] = digest(vec)
        doc = dict(requirements={'R1': rows})
        files = {name: dict(relpath='W_osc/'+name, sha256=digest(obj), bytes=len(canonical(obj)))
                 for name, obj in ((rule['evidence'], vec), ('prism_review.json', doc), ('other', {}))}
        archive = dict(nodes=dict(W_osc=dict(files=files, total_bytes=sum(m['bytes'] for m in files.values()))))
        review = dict(design_contract=dict(requirements=dict(R1=rule)), archive=archive, documents=dict(W_osc=doc))
        return dict(review_evidence=review, artifact_manifest_sha256=digest(archive))

    def test_per_run_integrity_and_tolerance(self):
        from prism_core.review_comparison import compare_review
        tol = {'W_osc.step': 5}
        a, b = self.layer(59000), self.layer(59001)
        compare_review(a, b, tol)
        for x, y, t in [(a, b, {}), (self.layer(59999), self.layer(60001), tol), (a, self.layer(59006), tol)]:
            with self.assertRaises(ValueError):
                compare_review(x, y, t)
        for key in ('other', 'step.values.json'):
            altered = deepcopy(b)
            archive = altered['review_evidence']['archive']
            archive['nodes']['W_osc']['files'][key]['sha256'] = '0'*64
            altered['artifact_manifest_sha256'] = digest(archive)
            with self.assertRaises(ValueError):
                compare_review(a, altered, tol)

    def test_eight_mc_cohorts_reach_reviewer_without_sample_dump(self):
        from prism_core.canonical import canonical
        from prism_runtime.chip_audit import audit_request
        from prism_runtime.undine_phase0 import MODELS
        layer = self.layer(59000)
        review = layer['review_evidence']
        rule = review['design_contract']['requirements']['R1']
        rule.pop('evidence_format')
        samples = [dict(seed=i, valid=True, value=59000+i*2) for i in range(1000)]
        rows = {str(i): dict(valid=True, samples=samples) for i in range(8)}
        review['documents']['W_osc']['requirements']['R1'] = rows
        rule.update(conditions={k: dict(index=int(k)) for k in rows}, mode='mc', mc=dict(samples=1000, max_violations=0))
        facts = dict(layer0=layer, layer0_sha256=digest(layer))
        self.assertGreater(len(canonical(facts)), 262144)
        request = audit_request(facts, {}, [], MODELS, 'a'*40, 'b'*40)
        self.assertLessEqual(len(canonical(request)), 262144)
        packet = request['facts']
        self.assertEqual(packet['original_layer0_sha256'], digest(layer))
        self.assertEqual(len(packet['omitted_samples']), 8)
        result = packet['layer0']['review_evidence']['documents']['W_osc']['requirements']['R1']
        self.assertEqual(set(result), set(rows))
        for row in result.values():
            self.assertNotIn('samples', row)
            info = row['sample_summary']
            self.assertEqual((info['valid'], info['violations'], info['minimum_margin']), (1000, 499, -998))
        self.assertEqual(len(rows['0']['samples']), 1000)

    def test_classification(self):
        from prism_core.contract_changes import classify
        a = make_plan()['design_contract']
        for limit, expected in ((59900, 'tightened'), (60100, 'relaxed')):
            b = deepcopy(a)
            b['requirements']['R1']['limit_scaled'] = limit
            self.assertEqual([k for _, k, *_ in classify(a, b)], [expected])
        b['requirements']['R1']['unit'] = 'kHz'
        self.assertIn('review', {k for _, k, *_ in classify(a, b)})


class SharedLedgerTests(unittest.TestCase):
    def test_two_distinct_writer_keys_readback_and_tamper(self):
        from tempfile import TemporaryDirectory
        import os
        from pathlib import Path
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import patch
        from hashlib import sha256
        from prism_runtime import epoch_usage
        from prism_core.canonical import canonical
        from prism_core.compute_budget import build_accounting_document
        with TemporaryDirectory() as td:
            base = Path(td)
            path = base/'shared'/'usage.json'
            path.parent.mkdir()
            path.parent.chmod(0o2770)
            writers = [base/name for name in ('operator', 'search')]
            keys = []
            for home in writers:
                key = home/'.prism'/'epoch-accounting'
                key.parent.mkdir(parents=True)
                subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key)], check=True)
                pub = ' '.join(key.with_suffix('.pub').read_text().split()[:2])
                keys.append(sha256(pub.encode()).hexdigest())
            plan = make_plan()
            dist = dict(accounting_signers=keys, signer_sha256='a'*64)
            plan['design_contract']['distribution'] = dist
            acc = SimpleNamespace(status_only=False, final_meter=None, state=dict(spent_cpu_ms=0))
            snapshots = []
            for i, home in enumerate(writers):
                with patch.dict(os.environ, HOME=str(home)):
                    epoch_usage.bind(acc, path, 'c'*40, 73, plan, initial=i == 0)
                    acc.state['spent_cpu_ms'] += 19
                    path.write_bytes(canonical(build_accounting_document(
                        epoch=1, spent_cpu_ms=acc.state['spent_cpu_ms'], attempts_used=0, attempts_by_work={})))
                    epoch_usage.seal(acc)
                    snapshots.append((path.read_bytes(), epoch_usage._auth(path).read_bytes()))
                with patch.dict(os.environ, HOME=str(base/'without-keys')):
                    self.assertEqual(epoch_usage.inspect(path, 'c'*40, 73, plan)['spent_cpu_ms'], (i+1)*19)
            with patch.dict(os.environ, HOME=str(base/'without-keys')):
                path.write_bytes(snapshots[0][0])
                epoch_usage._auth(path).write_bytes(snapshots[0][1])
                with self.assertRaisesRegex(ValueError, 'rolled back'):
                    epoch_usage.inspect(path, 'c'*40, 73, plan)
                # The Gate has seen only generation one. Restore both signed
                # files to that generation before it ever observes the second.
                with patch.dict(os.environ, HOME=str(writers[0])):
                    with self.assertRaisesRegex(ValueError, 'rolled back'):
                        epoch_usage.inspect(path, 'c'*40, 73, plan)
                path.unlink()
                epoch_usage._auth(path).unlink()
                with self.assertRaisesRegex(ValueError, 'missing search'):
                    epoch_usage.bind(acc, path, 'c'*40, 73, plan)
                path.write_bytes(snapshots[1][0])
                epoch_usage._auth(path).write_bytes(snapshots[1][1])
            dist['accounting_signers'] = keys[:1]
            with self.assertRaises(ValueError):
                epoch_usage.inspect(path, 'c'*40, 73, plan)
            dist['accounting_signers'] = keys
            path.write_bytes(path.read_bytes()+b' ')
            with self.assertRaises(ValueError):
                epoch_usage.inspect(path, 'c'*40, 73, plan)


    def test_second_process_stops_before_launch_after_previous_charge(self):
        import sys
        from types import SimpleNamespace
        from threading import Lock
        from prism_runtime.oracle_cpu import charging, monitored_charge, run_oracle_process
        acc = SimpleNamespace(lock=Lock(), charges={}, stop_statuses=[], budget_stopped=False)
        acc.evaluate_locked = lambda **kwargs: dict(hard_stop=acc.charges['G1'].current() >= 1)
        charge = acc.charges['G1'] = monitored_charge(acc)
        with charging(charge):
            run_oracle_process([sys.executable, '-c', 'sum(range(200000))'], timeout=5)
            before = charge.measured()
            with self.assertRaisesRegex(ValueError, 'before next'):
                run_oracle_process([sys.executable, '-c', 'raise SystemExit(2)'], timeout=5)
            self.assertEqual(before, charge.completed())
            self.assertTrue(acc.budget_stopped)

    def test_key_owner_home_unavailable_to_oracle(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from prism_runtime.oracle_isolation import isolate
        import subprocess
        import sys
        with TemporaryDirectory() as other, TemporaryDirectory() as scratch:
            protected = Path(other)/'private-marker'
            protected.write_text('dummy')
            cmd = [sys.executable, '-c', 'import os,sys;sys.exit(int(os.path.exists(sys.argv[1])))', str(protected)]
            subprocess.run(isolate(cmd, Path(scratch), None), check=True, cwd=scratch)


class QualificationAndSyncTests(unittest.TestCase):
    def test_reference_waveform_bias_and_digital_scope(self):
        from prism_runtime.qualification import qualify
        from prism_runtime.oracle_sandbox import _run_sandbox_exec
        from tests.test_rev51_contract import _case, CONTROL, measured_g1
        plan = make_plan()
        group = plan['design_contract']['qualification']['R1']
        group['cases']['reference'] = _case(500)
        files = {c['input']: c['input'].split('/')[-1].encode() for *_, c in dc.qualification_jobs(plan)}
        files['verify/run_l1.py'] = CONTROL.encode()
        files['verify/run_work.py'] = CONTROL.replace('value=x*2', 'value=x*2+(8 if x==500 else 0)').encode()
        with self.assertRaisesRegex(ValueError, 'reference mismatch'):
            qualify(plan, files, measured_g1(), None, 10, _run_sandbox_exec)
        files['verify/run_work.py'] = CONTROL.encode()
        qualify(plan, files, measured_g1(), None, 10, _run_sandbox_exec)
        group.update(kind='digital', cases={k: group['cases'][k] for k in ('good', 'bad')})
        dc.validate_contract(plan)
        qualify(plan, files, measured_g1(), None, 10, _run_sandbox_exec)

    def test_operator_rescans_open_pr_against_protected_tip(self):
        import importlib.util
        from pathlib import Path
        script = Path(__file__).resolve().parents[3] / 'tools/recheck_work_prs.py'
        spec = importlib.util.spec_from_file_location('recheck', script)
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        tip, sha = 'a'*40, 'b'*40
        pr = dict(number=7, head=dict(sha=sha, repo=dict(id=9)), base=dict(sha='c'*40))
        posts = []
        step = dict(name='Verify generation '+('d'*40), conclusion='success')

        def api(route, *, post=False):
            if post:
                posts.append(route)
            elif '/branches/' in route:
                return dict(protected=True, commit=dict(sha=tip))
            elif '/variables/' in route:
                return {'value': sha}
            elif route.endswith('/runs/4'):
                return dict(head_sha=sha, run_attempt=2, referenced_workflows=[dict(
                    path='eleva4890/prism-ic/.github/workflows/prism-chip-gate.yml@'+sha, sha=sha)])
            elif '/files?' in route:
                return [dict(filename='workspace/cells/W1/input.sv')]
            elif '/pulls?' in route:
                return [pr]
            elif '/jobs?' in route:
                return dict(jobs=[dict(steps=[step], head_sha=sha, run_id=4, run_attempt=2,
                                       name='prism-chip-gate / chip-gate', conclusion='success')])
            else:
                return dict(workflow_runs=[dict(head_sha=sha, pull_requests=[pr], id=4,
                                                status='completed', conclusion='success')])

        tool.api = api
        self.assertEqual(tool.scan(9, tip), {7: 'not verified'})
        self.assertEqual(posts, [])
        self.assertEqual(tool.scan(9, tip, True), {7: 'rerun requested'})
        self.assertEqual(posts, ['repositories/9/actions/runs/4/rerun'])
        step['name'] = 'Verify generation '+tip
        self.assertEqual(tool.scan(9, tip, True), {7: 'current'})
        self.assertEqual(len(posts), 1)
        with self.assertRaisesRegex(ValueError, 'branch changed'):
            tool.scan(9, 'f'*40, True)


    def test_invalid_qualification_responses_are_data_failures(self):
        from prism_runtime.qualification import qualify
        from tests.test_rev51_contract import measured_g1
        p = make_plan()
        files = {case['input']: case['input'].split('/')[-1].encode() for *_, case in dc.qualification_jobs(p)}
        files['verify/run_l1.py'] = b'valid input'
        for measurement in ([], None, {'metrics': None}, measured_g1()):
            with self.assertRaises(ValueError):
                qualify(p, files, measurement, None, 5, lambda **kw: (
                    {'valid': True, 'checks': None, 'observations': {'value': 2}}, None, None))

    def test_final_budget_rejects_restore_of_prior_ledger(self):
        from prism_runtime.oracle_cpu import FinalMeter, final_usage
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        with TemporaryDirectory() as folder, patch.dict('os.environ', HOME=folder, PRISM_CACHE_HMAC_KEY='test-only' * 5):
            path = Path(folder)/'usage.json'
            meter = FinalMeter(10, 0, {'phase': 'hg2'}, path)
            meter.begin()
            meter.end(101)
            backup = path.read_bytes()
            meter.begin()
            meter.end(2)
            self.assertEqual(final_usage(path)['spent_cpu_ms'], 103)
            path.write_bytes(backup)
            with self.assertRaisesRegex(ValueError, 'rolled back'):
                final_usage(path)
            path.unlink()
            with self.assertRaisesRegex(ValueError, 'rolled back'):
                final_usage(path)
