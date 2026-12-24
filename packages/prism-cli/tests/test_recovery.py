"""Untrusted declarations, independent Stage 1 recovery and advisory trials in disposable Git."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.mock import design
from prism_core.canonical import canonical, digest
from prism_core.dag import G1, compile_dag
from prism_fixtures import (DONOR, FRONT, OTHER, PIN, RECEIVER, bind_fixture, commit, create_chip,
                            exhaust, git, request_for, simulate_pass)
from prism_runtime.audit import audit_project
from prism_runtime.ci import gate_ci
from prism_runtime.documents import load_dag, load_json, parse_quantities
from prism_runtime.eco import eco
from prism_runtime.gate import DAG, HISTORY, PLAN, gate_check, project
from prism_runtime.git_snapshot import Source, require_external
from prism_runtime.receipts import work_receipt
from prism_runtime.search import replay_exhaustion, search


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'
        self.base = create_chip(self.root)
        git(self.root, 'config', 'user.name', 'Local fixture')
        git(self.root, 'config', 'user.email', 'fixture@example.invalid')

    def merge(self, base, head):
        git(self.root, 'switch', '--detach', '-q', base)
        git(self.root, 'merge', '--no-ff', '--no-edit', '-q', head)
        return gate_ci(self.root, base, head, git(self.root, 'rev-parse', 'HEAD'), mode='mock')

    def change(self, base, path, design):
        (self.root / path).write_bytes(canonical(design))
        return self.merge(base, commit(self.root, 'Work only'))

    def renew(self, base, key, check):
        result = work_receipt(self.root, base, key, PIN, branch=True)
        self.assertFalse(result['can_checkpoint'] or result['can_promote'] or result['can_merge'])
        head = result['head_sha']
        self.assertEqual(git(self.root, 'diff', '--name-only', base, head), HISTORY)
        report = self.merge(base, head)
        self.assertEqual(report['schema'], 'prism.mock-receipt-ci/v1')
        self.assertEqual(report['result'], 'Pass')
        self.assertEqual(report['merge_check']['corners'], ['tt', 'ss', 'ff'])
        self.assertEqual(report['budget_audit']['check'], check)
        self.assertEqual(audit_project(self.root)['check'], check)
        self.assertEqual(load_json(self.root / HISTORY)['records'][key]['evidence']['build']['commit_sha'], base)
        return report['merge_sha']

    def test_initial_receipt_independent_pr_chain_and_final_closure(self):
        first = self.renew(self.base, DONOR, 'Pending')
        with self.assertRaisesRegex(ValueError, 'unchanged'):
            work_receipt(self.root, first, DONOR, PIN)
        a = self.change(first, OTHER, design(17, 30))
        self.assertEqual(a['result'], 'Pass')
        b = self.change(a['merge_sha'], FRONT, design(20))
        self.assertEqual(b['result'], 'Pass')
        self.assertEqual(b['budget_audit']['flags'], ['stale:'+DONOR])
        self.assertEqual(b['budget_audit']['check'], 'Pending')
        self.assertIsNone(audit_project(self.root)['blocks'][DONOR]['measured'])
        current = self.renew(b['merge_sha'], RECEIVER, 'Pending')
        self.renew(current, DONOR, 'Pass')

    def test_eco_then_independent_pr_chain_and_ledger_rollback(self):
        first = self.renew(self.base, DONOR, 'Pending')
        (self.root / FRONT).write_bytes(canonical(design(25)))
        launch = commit(self.root, 'over budget')
        with self.assertRaisesRegex(ValueError, 'full Work pass'):
            work_receipt(self.root, launch, RECEIVER, PIN)
        request = request_for(exhaust(self.root, first)['eco_event'])
        transaction = eco(self.root, launch, PIN, request, branch=True, sha256_pin=digest(request))
        start = self.merge(launch, transaction['head_sha'])
        a = self.change(start['merge_sha'], FRONT, design(24))
        self.assertEqual(a['result'], 'Pass')
        b = self.change(a['merge_sha'], OTHER, design(16, 29))
        self.assertEqual(b['result'], 'Pass')
        self.assertEqual(b['budget_audit']['flags'], ['stale:'+RECEIVER])
        self.assertFalse(b['can_checkpoint'] or b['can_promote'])
        git(self.root, 'restore', '--source', first, '--', PLAN, HISTORY)
        rollback = commit(self.root, 'resurrect older allocations')
        with self.assertRaises(ValueError):
            gate_check(self.root, rollback, RECEIVER)

    def test_dependent_stale_blocks_local_gate(self):
        with (self.root / DAG).open('a') as stream:
            stream.write('  - {kind: bind, from: W_frontend, port: budget, to: W_qualifier}\n')
        start = bind_fixture(self.root, commit(self.root, 'explicit dependency'))
        base = self.renew(start, RECEIVER, 'Pending')
        base = self.renew(base, DONOR, 'Pass')
        result = self.change(base, FRONT, design(20))
        self.assertEqual(result['result'], 'Fail')
        self.assertIn('stale:'+DONOR, result['failures'])
        with self.assertRaisesRegex(ValueError, 'blocked'):
            gate_check(self.root, result['merge_sha'], DONOR)

    def test_untrusted_relaxation_refrozen_using_self_consistent_hashes(self):
        root = self.root
        plan = parse_quantities((root / PLAN).read_bytes())
        for axis in ('i_tx_ua', 'power_uw'):
            plan['allocations'][RECEIVER][axis] += 15
            plan['total'][axis] += 15
        (root / PLAN).write_bytes(canonical(plan))
        forged = commit(root, 'unapproved relaxation')
        dag = load_dag(root / DAG)
        current, _, _ = project(compile_dag(dag), Source.open(root, forged).read_head(), forged)
        history = load_json(root / HISTORY)
        for key in ('C_budget', G1):
            simulate_pass(dag, current, history, key, frozen=key == G1)
        (root / HISTORY).write_bytes(canonical(history))
        base = commit(root, 'self-issued declarations')
        with patch('adapters.mock.run') as run:
            for check in (lambda: audit_project(root), lambda: work_receipt(root, base, RECEIVER, PIN),
                          lambda: search(root, RECEIVER, base, PIN, 'prepare'),
                          lambda: self.change(base, FRONT, design(25))):
                with self.assertRaisesRegex(ValueError, 'changed HG1'):
                    check()
            run.assert_not_called()

    def test_fake_review_or_changed_interface_and_unbound_copy_fail_closed(self):
        for key in ('C_if', G1):
            git(self.root, 'switch', '--detach', '-q', self.base)
            history = load_json(self.root / HISTORY)
            entry = history['records'][key]
            entry['evidence']['commit_sha'] = 'c'*40
            entry['evidence_sha256'] = digest(entry['evidence'])
            (self.root / HISTORY).write_bytes(canonical(history))
            forged = commit(self.root, 'rehashed declaration')
            with self.assertRaisesRegex(ValueError, 'changed HG1'):
                gate_check(self.root, forged, RECEIVER)
        git(self.root, 'switch', '--detach', '-q', self.base)
        with patch('prism_runtime.authority._MOCK_BINDINGS', {}), self.assertRaisesRegex(ValueError, 'external HG1'):
            gate_check(self.root, self.base, RECEIVER)

    def test_receipt_pr_cannot_alter_a_sibling_or_carry_a_dut(self):
        base = self.renew(self.base, DONOR, 'Pending')
        head = work_receipt(self.root, base, RECEIVER, PIN, branch=True)['head_sha']
        git(self.root, 'restore', '--source', head, '--', HISTORY)
        history = load_json(self.root / HISTORY)
        del history['records'][DONOR]
        (self.root / HISTORY).write_bytes(canonical(history))
        with self.assertRaisesRegex(ValueError, 'independent full'):
            self.merge(base, commit(self.root, 'erase a sibling'))
        git(self.root, 'switch', '--detach', '-q', base)
        git(self.root, 'restore', '--source', head, '--', HISTORY)
        with self.assertRaisesRegex(ValueError, 'write_scope'):
            self.change(base, FRONT, design(20))

    def test_electrical_head_trial_budget_advice_is_bound_and_cannot_apply(self):
        (self.root / FRONT).write_bytes(canonical(design(10)))
        launch = commit(self.root, 'electrical failure')
        event = exhaust(self.root, self.base, sizes=(25, 25, 15))['eco_event']
        self.assertEqual(event['route'], 'trial_advice')
        self.assertFalse(event['can_apply_eco'] or event['can_checkpoint'])
        self.assertIsNone(event['level'])
        direct = event['budget_candidates']['direct']
        self.assertEqual(direct['signal']['deficit']['i_tx_ua'], 5)
        self.assertEqual(direct['commit_sha'], event['proof']['turns']['direct'][-1]['commit_sha'])
        self.assertNotEqual(direct['commit_sha'], launch)
        self.assertEqual(replay_exhaustion(self.root, launch, PIN, event['proof']), event)
        with self.assertRaisesRegex(ValueError, 'non-Level 1'):
            eco(self.root, launch, PIN, request_for(event))
        event['proof']['turns']['direct'][0]['proposal']['fingers'] -= 1
        with self.assertRaises(ValueError):
            replay_exhaustion(self.root, launch, PIN, event['proof'])

    def test_external_common_dir_and_ambiguous_main_are_not_destinations(self):
        main, shared, linked = (self.folder / name for name in ('primary', 'admin', 'linked'))
        git(self.folder, 'clone', '--quiet', '--separate-git-dir', str(shared), str(self.root), str(main))
        git(main, 'worktree', 'add', '-q', '--detach', str(linked), self.base)
        for root in (main, linked):
            for path in (main, shared, linked):
                with self.assertRaises(ValueError):
                    require_external(root, path / 'artifact')
        require_external(main, self.folder / 'legitimate')

    def test_linked_artifact_boundaries_include_siblings_and_shared_git(self):
        work, sibling = self.folder / 'linked', self.folder / 'other'
        for path in (work, sibling):
            git(self.root, 'worktree', 'add', '-q', '--detach', str(path), self.base)
        alias = self.folder / 'alias'
        alias.symlink_to(sibling)
        for folder in (work, self.root, self.root/'.git', sibling, alias, Path('/'+str(sibling))):
            with self.assertRaisesRegex(ValueError, 'external'):
                gate_check(work, self.base, DONOR, output=folder/'output')
            with self.assertRaisesRegex(ValueError, 'external'):
                require_external(work, folder / 'input')
            self.assertFalse((folder/'output').exists())
        gate_check(work, self.base, DONOR, output=self.folder/'safe')
        path = self.folder/'safe'/'passes.json'
        require_external(work, path)
        (self.folder/'link').hardlink_to(path)
        with self.assertRaisesRegex(ValueError, 'external'):
            require_external(work, path)
