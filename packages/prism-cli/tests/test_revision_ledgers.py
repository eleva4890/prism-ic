"""Work budgets are durable and serialized across independent callers."""
from contextlib import chdir
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_adversarial_p0_budget import _make_chip_repo

from prism_runtime import oracle_runner


def _work(repo, head, ledger):
    return oracle_runner.run_work_oracle(repo, head, head, 'W_digital', allow_unfrozen_dry_run=True, trial_ledger=ledger)


def _contender(repo, head, ledger, ready, finish):
    run = oracle_runner.run_work_sandbox_once

    def pause(**kwargs):
        ready.set()
        if not finish.wait(20):
            raise TimeoutError('locked worker timeout')
        return run(**kwargs)

    with patch.object(oracle_runner, 'run_work_sandbox_once', pause):
        _work(repo, head, ledger)


class WorkLedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / 'chip'
        self.repo.mkdir()
        self.head = _make_chip_repo(self.repo, emit_artifacts=False)['head']
        self.ledger = self.repo.parent / 'trials.jsonl'
        self.budget = self.ledger.with_suffix('.jsonl.budget.json')

    def work(self):
        return _work(self.repo, self.head, self.ledger)

    def test_lost_usage_and_missing_history(self):
        self.work()
        original = self.budget.read_bytes()
        self.budget.unlink()
        with self.assertRaisesRegex(ValueError, 'unverified'):
            self.work()
        self.budget.write_text('{')
        with self.assertRaises(ValueError):
            self.work()
        self.budget.write_bytes(original)
        self.ledger.unlink()
        with self.assertRaisesRegex(ValueError, 'unverified'):
            self.work()

    def test_corrupt_unmarked_budget_reports_unknown_usage(self):
        self.work()
        self.budget.with_name(self.budget.name + '.lock').unlink()
        self.budget.write_text('{')
        with self.assertRaisesRegex(ValueError, 'compute_budget_unverified'):
            self.work()

    def test_cpu_stop_survives_loss_or_corruption(self):
        run = oracle_runner.run_work_sandbox_once

        def over(**kwargs):
            measurement, _, archived = run(**kwargs)
            return measurement, 86400000, archived

        with patch.object(oracle_runner, 'run_work_sandbox_once', over):
            result = self.work()
        self.assertTrue(result['compute_budget_status']['hard_stop'])
        with self.assertRaisesRegex(ValueError, 'compute_budget_exceeded:cpu'):
            self.work()
        self.budget.unlink()
        with patch.object(oracle_runner, 'run_work_sandbox_once') as blocked:
            with self.assertRaisesRegex(ValueError, 'unverified'):
                self.work()
            self.budget.write_text('{')
            with self.assertRaisesRegex(ValueError, 'unverified'):
                self.work()
            blocked.assert_not_called()

    def test_final_slot_exclusive_with_real_processes(self):
        for _ in range(3):
            self.work()
        ctx = get_context('spawn')
        ready, finish = ctx.Event(), ctx.Event()
        p = ctx.Process(target=_contender, args=(self.repo, self.head, self.ledger, ready, finish))
        p.start()
        try:
            self.assertTrue(ready.wait(20))
            with self.assertRaisesRegex(ValueError, 'already in use'):
                self.work()
            with self.assertRaisesRegex(ValueError, 'already in use'):
                oracle_runner.run_chip_dag(self.repo, self.head, allow_unfrozen_dry_run=True, trial_ledger=self.ledger)
            _work(self.repo, self.head, self.ledger.with_name('other.jsonl'))
        finally:
            finish.set()
            p.join(30)
        self.assertEqual(p.exitcode, 0)
        with self.assertRaisesRegex(ValueError, 'attempts'):
            self.work()
        self.assertEqual(len(self.ledger.read_text().splitlines()), 4)

    def test_interrupted_oracle_never_restarts_as_new(self):
        ctx = get_context('spawn')
        ready, finish = ctx.Event(), ctx.Event()
        p = ctx.Process(target=_contender, args=(self.repo, self.head, self.ledger, ready, finish))
        p.start()
        try:
            self.assertTrue(ready.wait(20))
        finally:
            p.terminate()
            p.join(10)
        with self.assertRaisesRegex(ValueError, 'unverified'):
            self.work()

    def test_alias_of_trial_sidecar_is_the_same_accounting_source(self):
        self.work()
        with chdir(self.ledger.parent):
            oracle_runner.run_chip_dag(self.repo, self.head, self.head, allow_unfrozen_dry_run=True,
                                        status_only=True, trial_ledger=self.ledger, budget_ledger=self.budget.name)
            with self.assertRaisesRegex(ValueError, 'expected external artifact'):
                oracle_runner.run_chip_dag(self.repo, self.head, self.head, allow_unfrozen_dry_run=True,
                                            trial_ledger=self.ledger, budget_ledger=Path('bad') / '..' / self.budget.name)

    def test_dag_oracle_failure_can_resume_after_durable_accounting(self):
        def run(**opts):
            return oracle_runner.run_chip_dag(self.repo, self.head, self.head, allow_unfrozen_dry_run=True,
                                              trial_ledger=self.ledger, max_workers=1, **opts)
        for scheduler in ('frontier', 'wave'):
            with patch.object(oracle_runner, '_execute_work_in_isolated_scratch', side_effect=ValueError('exit 7')):
                with self.assertRaisesRegex(ValueError, 'exit 7'):
                    run(scheduler=scheduler)
            self.assertTrue(self.budget.is_file())
            run(status_only=True)

    def test_dag_incomplete_persistence_stays_blocked(self):
        def run():
            return oracle_runner.run_chip_dag(self.repo, self.head, self.head, allow_unfrozen_dry_run=True,
                                              trial_ledger=self.ledger, max_workers=1)
        with patch('prism_runtime.oracle_sandbox._persist_budget_accounting', side_effect=OSError('full')):
            with self.assertRaisesRegex(OSError, 'full'):
                run()
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            run()

    def test_explicit_budget_rollback_and_unknown_cost(self):
        path = self.repo.parent / 'explicit.json'
        def run(**kw):
            return oracle_runner.run_work_oracle(self.repo, self.head, self.head, 'W_digital',
                allow_unfrozen_dry_run=True, budget_ledger=path, **kw)['compute_budget_status']
        first = run()
        if first['billing_mode'] == 'metered':
            self.assertNotIn('spent_usd_cents', first['usage'])
            self.assertIn('spent_usd_cents', first['unmeasured'])
        previous = path.read_bytes()
        second = run(spent_usd_cents=0)
        self.assertEqual(second['usage']['spent_usd_cents'], 0)
        path.write_bytes(previous)
        with self.assertRaisesRegex(ValueError, 'unverified'):
            run()
