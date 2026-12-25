"""M9 orchestration tests run without the optional authenticator SDK."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import SkipTest, TestCase
from unittest.mock import call, patch

import yaml

import e2e_measured as measured
from e2e_record import Run, STAGES
from prism_core.canonical import canonical, digest
from prism_runtime.documents import load_json

ROOT = Path(__file__).resolve().parents[3]


class JournalTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.matrix = {name: [name+'-check'] for name in STAGES}
        self.run_a = Run(self.root/'run', {'engine_sha': 'a'*40}, self.matrix)
        self.scenario = SimpleNamespace(**{key: lambda prior: {'number': len(prior)+1} for key in STAGES})

    def test_complete_journal_binds_revision_order_and_handoffs(self):
        checked: list[str] = []
        record = self.run_a.execute(self.scenario, checked.append)
        self.assertEqual(checked, [name+'-check' for name in STAGES])
        self.assertEqual(record['status'], 'pass')
        self.assertFalse(record['authority'])
        self.assertEqual(len(record['stages']), 12)
        prior: dict[str, dict] = {}
        for i, row in enumerate(record['stages'], 1):
            self.assertEqual(row['id'], f'M9-{i:02}')
            self.assertEqual(row['name'], STAGES[i-1])
            self.assertEqual(row['input_sha256'], digest([record['revision'], prior]))
            self.assertEqual(row['output_sha256'], digest({'number': i}))
            self.assertEqual(set(row['checks'].values()), {'pass'})
            prior[row['name']] = row['output']
        self.assertEqual(load_json(self.run_a.path), record)

    def test_fail_skip_and_interruption_stop_before_next_stage(self):
        for exc in (RuntimeError, SkipTest, KeyboardInterrupt):
            run = Run(self.root/exc.__name__, {}, self.matrix)

            def check(name):
                if name == 'work-check':
                    raise exc

            with self.assertRaises(exc):
                run.execute(self.scenario, check)
            saved = run.read()
            self.assertEqual(saved['status'], 'fail')
            rows = saved['stages']
            self.assertEqual(rows[0]['status'], 'pass')
            self.assertEqual(rows[1]['checks']['work-check'], 'skipped' if exc is SkipTest else 'fail')
            self.assertTrue(all(row['status'] == 'not_run' for row in rows[2:]))
            self.assertNotIn('output', rows[1])

    def test_missing_reordered_and_rehashed_records_stop(self):
        for fault in ('drop', 'reorder', 'replace'):
            run = Run(self.root/fault, {}, self.matrix)

            def alter(prior):
                saved = run.read()
                rows = saved['stages']
                if fault == 'drop':
                    rows.pop(0)
                elif fault == 'reorder':
                    rows.reverse()
                else:
                    rows[0].update(output={'fake': True}, output_sha256=digest({'fake': True}))
                run.path.write_bytes(canonical(saved))
                return {'number': 2}

            self.scenario.work = alter
            with self.assertRaisesRegex(ValueError, 'changed M9'):
                run.execute(self.scenario, lambda _: None)
            self.assertEqual(run.read()['status'], 'fail')
            self.assertEqual(run.read()['stages'][2]['status'], 'not_run')

    def test_missing_output_check_and_existing_or_git_destination(self):
        self.scenario.hg1 = lambda prior: {}
        with self.assertRaisesRegex(ValueError, 'missing stage'):
            self.run_a.execute(self.scenario, lambda _: None)
        with self.assertRaises(FileExistsError):
            Run(self.root/'run', {}, self.matrix)
        (self.root/'.git').mkdir()
        with self.assertRaisesRegex(ValueError, 'outside a Git'):
            Run(self.root/'inside', {}, self.matrix)
        for checks in ({}, dict(self.matrix, hg1=[]), dict(self.matrix, hg1=['a', 'a'])):
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                Run(self.root/'bad', {}, checks)

    def test_required_proof_and_only_journal_publication(self):
        job = yaml.safe_load((ROOT/'.github/workflows/regression.yml').read_text())['jobs']['e2e-a']
        self.assertEqual(job['needs'], 'hg1-proof')
        self.assertLessEqual(job['timeout-minutes'], 10)
        self.assertNotIn('continue-on-error', job)
        self.assertFalse(any(step.get('continue-on-error') for step in job['steps']))
        run, publish = job['steps'][-2:]
        self.assertIn('tools/yubikey/e2e.py "$RUNNER_TEMP/m9"', run['run'])
        self.assertEqual(publish['with']['path'], '${{ runner.temp }}/m9/run.json')
        self.assertEqual(publish['with']['if-no-files-found'], 'error')


class MeasurementTests(TestCase):
    def test_serial_parallel_consistency_and_scope(self):
        meta = measured.dac_pvt.plan(4)[2]
        report = dict(meta, cases=list(range(27)), comparison_sha256='b'*64, worst={}, failed_cases=[],
                      nominal=['tt', 1800, 27], electrical_screen='Pass', device_stress='Unverified',
                      work_released=False, can_tapeout=False, can_promote=False)
        with patch.object(measured.dac_pvt, 'characterize', return_value=report) as run:
            self.assertEqual(measured.compare(4)['conditions'], 27)
            self.assertEqual(run.call_args_list, [call(1, width=4), call(4, width=4)])
        for edit in ({'cases': report['cases'][:-1]}, {'comparison_sha256': 'c'*64}, {'worst': {'changed': 1}},
                     {'design': measured.dac_pvt.plan(2)[2]['design']}, {'electrical_screen': 'Fail'},
                     {'work_released': True}, {'can_tapeout': True}, {'can_promote': True}):
            with self.subTest(edit=edit), patch.object(measured.dac_pvt, 'characterize',
                                                       side_effect=[report, {**report, **edit}]):
                with self.assertRaisesRegex(ValueError, 'measurements disagree'):
                    measured.compare(4)

    def test_nominal_and_first_distinct_worst_case_only(self):
        nominal = ['tt', 1800, 27]
        stress = ['ff', 1890, 70]
        tied = [nominal, stress, ['ss', 1890, 70]]
        report = {'nominal': nominal, 'worst': {'max_static_na': {'cases': tied}}}
        self.assertEqual(measured.pair(report), [nominal, stress])
        del tied[1:]
        with self.assertRaisesRegex(ValueError, 'distinct worst'):
            measured.pair(report)

    def test_physical_controls_required_even_when_unittest_reports_success(self):
        path = Path(__file__).resolve()
        with patch.dict(os.environ, {'PRISM_TEST_DAC': '0', 'PRISM_TEST_DEF': str(path)}):
            with self.assertRaisesRegex(ValueError, 'enable DAC'):
                measured.negative_controls(path)
        with patch.dict(os.environ, {'PRISM_TEST_DAC': '1', 'PRISM_TEST_DEF': str(path)}), \
                patch('unittest.TextTestRunner') as runner:
            result = runner.return_value.run.return_value
            result.wasSuccessful.return_value = True
            result.testsRun = len(measured.CONTROLS)
            result.skipped = [('required', 'missing dependency')]
            result.expectedFailures = []
            with self.assertRaisesRegex(ValueError, 'incomplete physical'):
                measured.negative_controls(path)
            result.skipped = []
            result.testsRun -= 1
            with self.assertRaisesRegex(ValueError, 'incomplete physical'):
                measured.negative_controls(path)

    def test_refuse_existing_output_before_touching_eda(self):
        with TemporaryDirectory() as tmp, patch.object(measured, 'negative_controls') as controls:
            with self.assertRaises(FileExistsError):
                measured.run(Path(tmp)/'missing.def', Path(tmp))
            controls.assert_not_called()

    def test_timeout_preserves_only_completed_results_and_never_publishes_success(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root/'template.def'
            template.write_bytes(b'fixture')
            report = {'contract_sha256': '1'*64, 'undine_lock_hash': '2'*64}

            def timeout(_template, _report, tile):
                tile['pending_case'] = ['tt', 1800, 27]
                raise measured.TimeoutExpired(['ngspice', 'private-file'], 180, output=b'unpublished')

            with (patch.object(measured, 'tile_inputs'), patch.object(measured, 'negative_controls', return_value={}),
                  patch.object(measured, 'compare', return_value=report),
                  patch.object(measured, 'sample_tile', side_effect=timeout)):
                with self.assertRaises(measured.TimeoutExpired):
                    measured.run(template, root/'stopped')
            path = root/'stopped/incomplete.json'
            self.assertEqual(list(path.parent.iterdir()), [path])
            saved = load_json(path)
            self.assertEqual((saved['status'], saved['timeout_s']), ('timeout', 180))
            self.assertEqual(saved['stages']['M9-03']['4'], report)
            self.assertEqual(saved['stages']['M9-05'],
                             {'work': 'Unverified', 'points': [], 'pending_case': ['tt', 1800, 27]})
            self.assertNotIn(b'private-file', path.read_bytes())
            self.assertNotIn(b'unpublished', path.read_bytes())
            self.assertEqual(saved['independent_ci'], 'Unverified')
            self.assertFalse(saved['can_promote'] or saved['can_tapeout'] or saved['authority'])
