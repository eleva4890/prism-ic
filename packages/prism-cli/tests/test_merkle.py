"""Exercise Merkle validity against actual full gate receipts, including budget replay."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_fixtures import FRONT, commit, create_chip, simulate_pass
from prism_core.canonical import digest, port_digest
from prism_core.dag import G1, compile_dag
from prism_core.merkle import budget_after_gate, evaluate
from prism_runtime.documents import load_dag, load_json
from prism_runtime.gate import DAG, HISTORY, gate_check


class MerkleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(prefix='prism-merkle-')
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'chip'
        base = create_chip(root)
        for work in ('W_qualifier', 'W_frontend'):
            run = Path(tmp.name) / work
            gate_check(root, base, work, output=run)
            (root / HISTORY).write_bytes((run / 'passes.json').read_bytes())
            base = commit(root, 'record measured mock Work')
        cls.fixture = load_dag(root / DAG), load_json(run / 'snapshot.json'), load_json(run / 'passes.json')
        # A new design hash but identical electrical behavior and published budget.
        with (root / FRONT).open('ab') as f:
            f.write(b'\n')
        commit(root, 'new design bytes, same projection')
        again = Path(tmp.name) / 'again'
        gate_check(root, base, 'W_frontend', output=again)
        cls.reverified = load_json(again / 'snapshot.json'), load_json(again / 'passes.json')

    def setUp(self):
        self.dag, self.current, self.history = deepcopy(self.fixture)
        self.before = self.states()

    def states(self):
        return evaluate(self.dag, self.current, self.history)['nodes']

    def passed(self, key, *, frozen=False):
        simulate_pass(self.dag, self.current, self.history, key, frozen=frozen)

    def test_local_port_identity(self):
        expected = '9b88865324ef409ddeabf569f6e8170bee05bf2c237c048bc33eae46913ac684'
        self.assertEqual(port_digest('C_budget', 'frontend', {'power_uw': 115}), expected)
        self.assertNotEqual(port_digest('C_budget', 'qualifier', {'power_uw': 115}), expected)

    def test_no_pass_is_not_stale_and_no_implicit_freeze(self):
        self.history['records'].clear()
        self.assertTrue(all(s['status'] == 'Unverified' for s in self.states().values()))
        self.assertEqual(self.states()['W_qualifier']['next'], 'wait')
        self.passed('C_budget')
        self.passed('C_if')
        self.passed(G1)
        self.assertEqual(self.states()['W_frontend']['locked_by'], [G1])
        self.passed(G1, frozen=True)
        self.assertEqual(self.states()['W_frontend']['next'], 'verify')
        with self.assertRaises(ValueError):
            self.passed('W_frontend')

    def test_unlock_only_affects_scheduling_not_validity_or_hashes(self):
        self.passed(G1, frozen=False)
        state = self.states()['W_frontend']
        self.assertEqual(state['status'], 'Valid')
        self.assertFalse(state['unlocked'])
        self.assertEqual(state['next'], 'wait')
        self.assertEqual(state['verification_key'], self.before['W_frontend']['verification_key'])
        self.passed(G1, frozen=True)
        self.assertEqual(self.states(), self.before)

    def test_changed_budget_only_invalidates_bound_work(self):
        self.current['nodes']['C_budget']['ports']['W_frontend']['power_uw'] -= 5
        self.assertEqual(self.states()['W_qualifier']['waiting_on'], ['C_budget'])
        self.passed('C_budget')
        eco = self.states()
        self.assertEqual(eco['W_frontend']['reasons'], ['bind_changed:C_budget.W_frontend'])
        self.assertEqual(eco['W_frontend']['next'], 'reverify')
        self.assertEqual(eco['W_qualifier'], self.before['W_qualifier'])
        self.assertEqual(eco[G1], self.before[G1])
        self.assertEqual(eco['A_budget_check']['next'], 'wait')

    def test_early_cutoff_reuses_original_check_without_another_receipt(self):
        self.current, reverified = deepcopy(self.reverified)
        self.assertEqual(self.states()['W_frontend']['reasons'], ['node_changed'])
        self.assertEqual(self.states()['A_budget_check']['next'], 'wait')
        old = self.history['records']['A_budget_check']
        self.history['records']['W_frontend'] = reverified['records']['W_frontend']
        self.assertEqual(self.states()['A_budget_check'], self.before['A_budget_check'])
        self.assertNotEqual(self.current['commit_sha'], old['evidence']['commit_sha'])
        audit, history = budget_after_gate(self.dag, self.current, self.history, old['evidence']['plan'])
        self.assertEqual(audit['check'], 'Pass')
        self.assertIs(history['records']['A_budget_check'], old)

    def test_design_recipe_and_environment_have_distinct_provenance(self):
        self.current['commit_sha'] = 'b' * 40
        self.assertEqual(self.states(), self.before)
        self.current['recipe_sha256'] = digest('new recipe')
        self.assertTrue(all(s['status'] == 'Stale' for s in self.states().values()))
        self.current['undine_lock_hash'] = digest('new lock')
        self.assertTrue(all('environment_changed' in s['reasons'] for s in self.states().values()))
        self.assertFalse(self.states()[G1]['frozen'])

    def test_bind_addition_or_removal_invalidates_exact_key_set(self):
        self.dag['edges'].remove(next(e for e in self.dag['edges'] if e.get('port') == 'W_frontend'))
        self.assertEqual(self.states()['W_frontend']['reasons'], ['bind_changed:C_budget.W_frontend'])
        self.dag['edges'].append({'kind': 'bind', 'from': G1, 'port': 'status', 'to': 'W_frontend'})
        self.assertIn(f'bind_changed:{G1}.status', self.states()['W_frontend']['reasons'])

    def test_canonical_evaluation_is_pure_and_order_independent(self):
        inputs = self.dag, self.current, self.history
        saved = deepcopy(inputs)
        self.assertEqual(self.states(), self.before)
        self.assertEqual(inputs, saved)
        self.dag['nodes'].reverse()
        self.dag['edges'].reverse()
        self.current['nodes'] = dict(reversed(self.current['nodes'].items()))
        self.assertEqual(self.states(), self.before)

    def test_missing_upstream_pass_does_not_become_valid_by_digest_alone(self):
        del self.history['records']['W_frontend']
        states = self.states()
        self.assertEqual(states['W_frontend']['status'], 'Unverified')
        self.assertEqual(states['A_budget_check']['reasons'], ['upstream_invalid:W_frontend'])
        self.assertEqual(states['W_qualifier']['status'], 'Valid')

    def test_evidence_tamper_and_wrong_receipt_domains_are_rejected(self):
        self.history['records'][G1]['evidence']['frozen'] = False
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            self.states()
        for patch in [{'epoch': 2}, {'epoch': True}, {'node': 'W_qualifier'}, {'result': 'Fail'},
                      {'domain': 'fast'}, {'domain': 'official'}, {'schema': 'prism.mock-pass/v1'},
                      {'commit_sha': '0' * 40}, {'frozen': 'yes'}, {'recorded_inputs': {'broken': 'a' * 64}}]:
            with self.subTest(patch=patch):
                bundle = deepcopy(self.history)
                entry = bundle['records'][G1]
                entry['evidence'].update(patch)
                entry['evidence_sha256'] = digest(entry['evidence'])
                with self.assertRaises(ValueError):
                    evaluate(self.dag, self.current, bundle)

    def test_work_cannot_drop_scope_or_change_views_to_bypass_evidence(self):
        work = next(n for n in self.dag['nodes'] if n['id'] == 'W_frontend')
        work['write_scope'] = ['workspace/cells/W_frontend/other.json']
        with self.assertRaisesRegex(ValueError, 'atomic evidence'):
            self.states()
        del work['write_scope']
        with self.assertRaisesRegex(ValueError, 'write_scope'):
            compile_dag(self.dag)

    def test_snapshot_must_be_complete_and_mock_only(self):
        for change in [lambda s: s.update(domain='official'), lambda s: s.update(epoch=0),
                       lambda s: s['nodes'].pop('C_budget'), lambda s: s['nodes'][G1]['ports'].clear(),
                       lambda s: s.update(commit_sha='main'), lambda s: s.update(undine_lock_hash=None),
                       lambda s: s['nodes'][G1].update(validity='Valid')]:
            bad = deepcopy(self.current)
            change(bad)
            with self.assertRaises(ValueError):
                evaluate(self.dag, bad, self.history)
