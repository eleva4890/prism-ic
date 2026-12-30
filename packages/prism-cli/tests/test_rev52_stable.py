"""Release regressions from the independent review. Disposable data only."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical, digest
from prism_core.design_contract import check_aggregates
from tests.test_rev51_contract import rule


class StableContract(unittest.TestCase):
    def test_signed_cancellation_is_history_and_does_not_reset_cap(self):
        from prism_runtime.oracle_amendment_runner import (
            approve_oracle_amendment, load_verified_amendments, _append_signed, CANCEL_SCHEMA,
        )
        from prism_core.oracle_amendment import AMENDMENT_SCHEMA
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            proposal = dict(schema=AMENDMENT_SCHEMA, amendment_id='AMD-1', epoch=1, frozen_commit='a'*40,
                            base_oracle_tree_sha256='1'*64, new_oracle_tree_sha256='2'*64,
                            changed_files=['verify/run_osc.py'], affected_works=['W_osc'],
                            estimated_reverify_cpu_minutes=15, direction='bugfix', reason='Fix scaling of the current.')
            first = approve_oracle_amendment(folder, proposal, max_amendments=1)
            cancel = dict(schema=CANCEL_SCHEMA, frozen_commit='a'*40, epoch=1,
                          cancelled_sha256=digest(first), reason='insufficient CPU for calibration',
                          prev_entry_sha256=digest(first), ledger_seq=2)
            _append_signed(folder, cancel, None)
            self.assertEqual(load_verified_amendments(folder), [])
            self.assertEqual(load_verified_amendments(folder, history=True), [first, cancel])
            with self.assertRaises(ValueError):
                approve_oracle_amendment(folder, dict(proposal, amendment_id='AMD-2'), max_amendments=1)

    def test_supervisor_reports_spawn_failure_without_losing_cpu(self):
        from prism_runtime.oracle_cpu import Charge, charging, run_oracle_process
        with charging(Charge()) as charge:
            with self.assertRaisesRegex(ValueError, 'did not start'):
                run_oracle_process(['/nonexistent-prism-test-executable'], timeout=5)
            self.assertTrue(charge.launch_failed)
            self.assertFalse(charge.unknown)
            self.assertGreaterEqual(charge.completed(), 0)

    def test_independent_input_cannot_be_renamed_aggregate(self):
        from prism_core.design_contract import condition_values, verify_results
        r = dict(rule(), independent_input='raw', independent_method='counter',
                 independent_cmd='verify/count.py', evidence_format='condition-values/v1')
        rows = {c: dict(point=p, contract_sha256=digest(r), value=59000, valid=True, file='trace',
                        idealizations=[]) for c, p in r['conditions'].items()}
        sha = digest(condition_values(r, rows))
        for row in rows.values():
            row['sha256'] = sha
        files = {k: dict(sha256=sha, bytes=100, relpath='W_osc/'+k) for k in ['trace', 'raw']}
        archive = dict(nodes={'W_osc': dict(files=files)})
        with self.assertRaisesRegex(ValueError, 'copy of the computed result'):
            verify_results(r, rows, 'W_osc', dict(artifacts=dict(trace=sha, raw=sha)), archive, {})

    def test_missing_input_rejection_is_expected(self):
        from tests.test_rev51_contract import make_plan
        from prism_runtime.qualification import qualify
        from prism_runtime.oracle_sandbox import _run_sandbox_exec
        import shutil
        if not shutil.which('bwrap'):
            self.skipTest('requires bwrap')
        plan = make_plan()
        plan['design_contract']['qualification']['R1']['cases']['missing']['expected_valid'] = False
        verifier = (b'import json,os\nn=int(open(os.environ["PRISM_CONTROL_INPUT"]).read())\n'
                    b'print(json.dumps(dict(valid=n!=8,observations=dict(value=n*2))))\n')
        files = {f'verify/fixtures/g1/{n}': str(n).encode() for n in range(1, 9)}
        files.update({'verify/run_l1.py': verifier, 'verify/run_work.py': verifier})
        obs = dict(metrics=dict(functional=1, environment=1, feasibility=1))
        qualify(plan, files, obs, None, 10, _run_sandbox_exec)
        missing = next(r for r in obs['observed_controls'] if r['case'] == 'R1:missing')
        self.assertFalse(missing['valid'])

    def test_interview_links_all_checks_without_claiming_measurements(self):
        from prism_runtime.pre_hg1_runner import _preparation
        intent = {'specifications': [dict(id='TX', tier='hard'), dict(id='PLL', tier='target')]}
        self.assertEqual(_preparation({}, intent)['missing_required_ids'], ['TX'])
        rules = {'lo': dict(requirement_id='TX'), 'hi': dict(requirement_id='TX')}
        preview = _preparation({'design_contract': {'requirements': rules}}, intent)
        self.assertEqual(preview['requirements'][0]['verification_targets'], ['hi', 'lo'])
        self.assertEqual(preview['missing_required_ids'], [])
        self.assertNotIn('pass', preview['requirements'][0])

    def test_physical_worst_is_not_the_range_margin(self):
        from prism_core.assumptions import evaluate_assumptions_against_measurements as evaluate
        item = dict(id='supply', work='W_load', parameter='drain', unit='uA', assumed_value=80, bound='max',
                    rationale='current envelope', verified_by_node='W_osc', verified_metric='bias')
        policy = dict(schema='prism.assumptions/v1', epoch=1, assumptions=[item])
        requirement = dict(rule(), metric='bias', unit='uA', direction='range', limit_scaled=10, max_scaled=100,
                           conditions={'cold': {'temp': -40}, 'hot': {'temp': 85}})
        def result(values):
            rows = {c: dict(valid=True, value=v, point=requirement['conditions'][c], contract_sha256=digest(requirement))
                    for c, v in zip(requirement['conditions'], values)}
            return evaluate(policy, work_results={'W_osc': dict(measurement=dict(metrics=dict(bias=12)))},
                            integration_results={}, requirements={'bias': requirement},
                            review_documents=dict(W_osc=dict(requirements=dict(bias=rows))))
        self.assertEqual(result([12, 95])['stale_works'], ['W_load'])
        self.assertTrue(result([12, 80])['ok'])
        self.assertFalse(result([12])['ok'])
        item.update(assumed_value=1, bound='min', unit='V')
        requirement.update(scale=1000, unit='V')
        self.assertFalse(result([950, 1100])['ok'])
        self.assertTrue(result([1000, 1100])['ok'])

    def test_shared_metric_directions_and_distinct_aggregate(self):
        lo = dict(rule(), direction='min', limit_scaled=10)
        hi = dict(rule(), direction='max', limit_scaled=100)
        rows = {'a': dict(point={'temp': 1}, value=12), 'b': dict(point={'temp': 2}, value=95)}
        evidence = {'min': rows, 'max': deepcopy(rows)}
        rules = {'min': lo, 'max': hi}
        check_aggregates(rules, evidence, {'min:step': 12, 'max:step': 95, 'step': 12})
        with self.assertRaisesRegex(ValueError, 'aggregate'):
            check_aggregates(rules, evidence, {'max:step': 12})
        evidence['max']['a']['value'] = 14
        with self.assertRaisesRegex(ValueError, 'contradictory'):
            check_aggregates(rules, evidence, {})

    def test_structural_relaxations(self):
        from prism_core.contract_changes import classify
        r = rule()
        for change in [dict(mode='deterministic'), dict(exclusions=[dict(point={'temp':85})]),
                       dict(domain=dict(temp=dict(min=-40, max=84, unit='C'), mv=[1080]))]:
            before = dict(r, mode='mc') if 'mode' in change else r
            self.assertIn('relaxed', [k for _, k, *_ in classify(dict(requirements={'R': before}),
                                                                dict(requirements={'R': dict(before, **change)}))])

    def test_observation_status_is_separate_from_admission(self):
        from prism_runtime.oracle_cpu import Observations
        timing = Observations()
        timing.add('A', None)
        self.assertEqual(timing.summary()['status'], 'unknown')
        timing.add('B', 9000000)
        self.assertEqual(timing.summary()['status'], 'partial')
        self.assertEqual(timing.summary()['cpu_ms'], 9000000)
        self.assertEqual(timing.summary()['by_node']['B']['status'], 'complete')

    def test_bulk_review_preserves_failures_and_omissions(self):
        from prism_runtime.chip_audit import compact_facts
        r = dict(rule(), conditions={str(i): {'index': i} for i in range(840)})
        rows = {k: dict(point=v, valid=True, value=59000, sha256='f'*64, contract_sha256=digest(r),
                        file='trace') for k,v in r['conditions'].items()}
        rows['607']['value'] = 62700
        rows['2']['valid'] = False
        del rows['7']
        doc = dict(requirements={'R': rows}, plots={'P': dict(traces={'tt': [[x,x] for x in range(12000)]})})
        layer = dict(review_evidence=dict(design_contract=dict(requirements={'R': r}), documents=dict(W_osc=doc)))
        raw = dict(layer0=layer, layer0_sha256=digest(layer))
        self.assertGreater(len(canonical(raw)), 262144)
        out = compact_facts(raw)
        self.assertLess(len(canonical(out)), 262144)
        view = out['layer0']['review_evidence']
        info = view['coverage']['R']
        self.assertEqual((info['worst'], info['condition'], info['missing'], info['valid']), (62700, '607', ['7'], 838))
        self.assertEqual(set(view['documents']['W_osc']['requirements']['R']), {'607','2'})
        self.assertEqual(digest(layer), raw['layer0_sha256'])

    def test_temporary_pi_home(self):
        from unittest.mock import patch
        from prism_runtime.pre_hg1_ledger import accounting_home
        with patch.dict('os.environ', HOME='/var/tmp/prism-pi.example'):
            self.assertNotEqual(accounting_home(), Path.home())

    def test_version_prefix_is_read_only(self):
        import subprocess
        import shutil
        from prism_runtime.oracle_isolation import isolate
        if not shutil.which('bwrap'):
            self.skipTest('requires bubblewrap')
        with TemporaryDirectory() as td:
            scratch = Path(td)/'scratch'
            scratch.mkdir()
            root = Path(td)/'tools'/'example'/'1'
            (root/'share').mkdir(parents=True)
            (root/'bin').mkdir()
            data = root/'share'/'version'
            data.write_text('release')
            command = ['/bin/sh', '-c', 'cat "$1" && ! test -w "$1"', 'verify', str(data)]
            args = isolate(command, scratch, dict(path=str(root/'bin'), readonly_prefixes=[str(root)]))
            self.assertEqual(subprocess.check_output(args), b'release')
