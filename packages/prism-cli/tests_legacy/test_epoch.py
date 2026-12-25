"""Reference data and explicit test ballots. No inference, external CI or production approval."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core import analysis, buffer_bank as bank, epoch, knowledge
from prism_core.canonical import canonical, digest
from prism_runtime import epoch as lab
from prism_runtime.documents import load_json
from test_bank import ENV, sample


def add_round(history, changes):
    rows = history['rounds']
    key = epoch.scope(history['environment'], history['budget'])
    receipt = digest(history['observations'][2]['original'])
    deltas = [dict(id=i, op=op, target=target, ttl_epochs=1, scope=epoch.WORK, action=action,
                   valid_while=key, evidence_refs=[receipt]) for i, op, target, action in changes]
    votes = [dict(id=d['id'], reason='Confined to the measured clock buffer and load',
                  **dict.fromkeys(analysis.VETO_TESTS, False)) for d in deltas]
    rows.append(dict(sequence=len(rows)+1, previous=digest(rows[-1]) if rows else key,
                     architect='openai-codex/gpt-6.3-astra:high', reviewer='anthropic/claude-sonnet-4:high',
                     edv={'proposal': {'deltas': deltas}, 'review': {'votes': votes}}))


def fixture(folder=None, *, allocation=None):
    if folder is None:
        pairs = [(sample(source), sample(source)) for source in epoch.designs()]
        budget = dict.fromkeys(bank.METRICS, 200000000) if allocation is None else allocation
        env = pairs[0][0]['environment']
    else:
        original = folder/'host-measurements.json'
        if sha256(original.read_bytes()).hexdigest() != 'b35be6439fcd857638876c8f804dfb1dc51602dcdf8efcff878737f9e53276d1':
            raise ValueError('different M5 archive')
        base = load_json(original)
        budget = base['request']['plan']['allocations'][epoch.WORK]
        env = base['request']['environment']
        pairs = [(base['measurements'][epoch.WORK] if (w, n) == (4, 2) else load_json(folder/f'{w}-{n}-1.json'),
                  load_json(folder/f'{w}-{n}-2.json')) for w, n in epoch.GRID]
    history = {'schema': 'prism.bank-history/v1', 'epoch': 1, 'profile_sha256': digest(bank.PROFILE),
               'environment': env, 'budget': budget, 'observations': [
                   {'original': a, 'repeat': b, 'verdict': 'ALLOW'} for a, b in pairs], 'rounds': []}
    add_round(history, [('D1', 'ADD', None, 'Check nominal edge delay first')])
    add_round(history, [('D2', 'SUPERSEDE', 'D1', 'Inspect the slow corner before nominal')])
    add_round(history, [('D3', 'EXPIRE', 'D2', 'Retire the prior ordering'),
                        ('D4', 'ADD', None, 'Remeasure both edges at 80 fF before reusing the candidate')])
    return history


class EpochTests(unittest.TestCase):
    def setUp(self):
        self.history = fixture()
        self.pin = digest(self.history)
        self.decision = digest('test decision')

    def build(self):
        return epoch.rebuild(self.history, ENV, digest(self.history))

    def test_four_reproducible_layers_and_scope(self):
        packet = self.build()
        self.assertEqual(canonical(packet), canonical(epoch.rebuild(deepcopy(self.history), ENV, self.pin)))
        refs = {digest(p['original']) for p in self.history['observations']}
        self.assertEqual(len(packet['calibration']), 2)
        self.assertEqual(len(packet['compiled_guards']), 1)
        self.assertTrue(packet['archive']['stepping_stones'])
        for row in [*packet['calibration'], *packet['compiled_guards'], packet['archive']['champion']]:
            self.assertIn(row['receipt_sha256'], refs)
        for record, reviewed in zip(self.history['rounds'], packet['edv']['rounds'], strict=True):
            self.assertEqual(reviewed['round_sha256'], digest(record))
            self.assertTrue(reviewed['accepted'])
            self.assertIn(reviewed['accepted'][0]['evidence_refs'][0], refs)
        self.assertEqual(packet['edv']['expired'], ['D1', 'D2', 'D3'])
        plan = epoch.draft(self.history, ENV, self.pin, self.decision)
        self.assertEqual([d['id'] for d in plan['guidance']], ['D4'])
        self.assertEqual(plan['exclude'], epoch.designs()[:1])
        self.assertEqual(plan['candidates'], epoch.designs()[:0:-1])
        self.assertEqual(plan['estimates'][1]['worst_ps'], 240)
        self.assertFalse(packet['can_promote'])

    def test_no_imputation_or_rounding_down(self):
        for bad in (0, -1, True, None, 'unknown', 2**53):
            with self.assertRaises(ValueError):
                knowledge.ratio_of(bad, 1)
            with self.assertRaises(ValueError):
                knowledge.calibrate(1, {'numerator': 1, 'denominator': bad})
            if type(bad) is not int or bad != 0:
                with self.assertRaises(ValueError):
                    knowledge.ratio_of(1, bad)
        self.assertEqual(knowledge.calibrate(5, knowledge.ratio_of(3, 4)), 7)
        for value in (0, None):
            for name in ('original', 'repeat'):
                row = self.history['observations'][2][name]
                epoch.nominal(row)['rise_ps'] = value
            with self.assertRaises(ValueError):
                self.build()

    def test_environment_inventory_and_repeats(self):
        with self.assertRaisesRegex(ValueError, 'environment'):
            epoch.rebuild(self.history, digest('other tools'), self.pin)
        self.history['observations'][0]['repeat']['samples']['extracted'][0]['values']['rise_ps'] -= 1
        with self.assertRaisesRegex(ValueError, 'repeat'):
            self.build()
        self.history['observations'].pop()
        with self.assertRaisesRegex(ValueError, 'inventory'):
            self.build()

    def test_interior_gap_and_truncated_tail(self):
        self.history['rounds'].pop()
        with self.assertRaisesRegex(ValueError, 'history'):
            epoch.rebuild(self.history, ENV, self.pin)
        self.history['rounds'].pop(0)
        with self.assertRaisesRegex(ValueError, 'reordered'):
            self.build()

    def test_duplicate_or_dependent_ballot_and_veto(self):
        last = self.history['rounds'][-1]
        last['reviewer'] = last['architect']
        with self.assertRaisesRegex(ValueError, 'independent'):
            self.build()
        last['reviewer'] = 'google/gemini-4:high'
        votes = last['edv']['review']['votes']
        votes[1]['id'] = votes[0]['id']
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.build()
        votes[1].update(id='D4', overgeneralization=True)
        self.assertFalse(self.build()['edv']['active'])

    def test_duplicate_added_before_retirement_cannot_outlive_the_original(self):
        for separate in (False, True):
            with self.subTest(separate_round=separate):
                self.history['rounds'].clear()
                original = ('D1', 'ADD', None, 'Check nominal edge delay first')
                duplicate = ('D5', 'ADD', None, '  CHECK   nominal edge delay first  ')
                if separate:
                    add_round(self.history, [original])
                    add_round(self.history, [duplicate])
                else:
                    add_round(self.history, [original, duplicate])
                add_round(self.history, [('D2', 'SUPERSEDE', 'D1', 'Inspect slow corner first')])
                add_round(self.history, [('D3', 'EXPIRE', 'D2', 'Withdraw prior guidance')])
                edv = self.build()['edv']
                rejected = [item for row in edv['rounds'] for item in row['rejected']]
                self.assertEqual(rejected, [{'id': 'D5', 'veto': ['duplicate_or_conflict']}])
                self.assertEqual(edv['expired'], ['D1', 'D2', 'D3'])
                plan = epoch.draft(self.history, ENV, digest(self.history), self.decision)
                self.assertEqual(plan['guidance'], [])

    def test_retired_lesson_cannot_be_relabelled(self):
        for key, action in [('D1', 'New text'), ('D5', ' check  nominal EDGE delay first '),
                            ('D6', 'Inspect the slow corner before nominal')]:
            add_round(self.history, [(key, 'ADD', None, action)])
            with self.assertRaisesRegex(ValueError, 'reused|retired'):
                self.build()
            self.history['rounds'].pop()

    def test_vetoed_stepping_stone_cannot_reenter_through_the_grid(self):
        self.history['observations'][1]['verdict'] = 'VETO'
        plan = epoch.draft(self.history, ENV, digest(self.history), self.decision)
        self.assertEqual(plan['candidates'], [epoch.designs()[2]])
        self.assertIn(epoch.designs()[1], plan['exclude'])
        self.assertEqual(len(plan['estimates']), 1)

    def test_no_carry_over_or_modified_draft(self):
        plan = epoch.draft(self.history, ENV, self.pin, self.decision)
        points = [epoch.nominal(self.history['observations'][2]['original'])]*2

        def run(p, samples=points):
            return epoch.skeleton(p, self.history, ENV, self.pin, self.decision, samples)

        receipt = run(plan)
        with self.assertRaises(ValueError):
            run(plan, points[:1])
        with self.assertRaises(ValueError):
            epoch.review_subject(plan, dict(receipt, epoch=1))
        for key, value in [('freeze', self.pin), ('approval', self.decision), ('receipts', [receipt]),
                           ('guidance', self.build()['edv']['rounds'][0]['accepted']), ('exclude', [])]:
            with self.subTest(field=key), self.assertRaises(ValueError):
                run(dict(plan, **{key: value}))

    def test_protocol_and_fail_closed_comparison(self):
        spec = Path(__file__).resolve().parents[3]/'docs/epoch-protocol.json'
        self.assertEqual(sha256(spec.read_bytes()).hexdigest(), lab.PROTOCOL)
        self.assertEqual(load_json(spec)['pairs'], 1)
        sources = epoch.designs()[:2]
        records = [sample(s) for s in sources]
        result = epoch.summarize(records, sources, ENV)
        self.assertEqual(result['pass_rate'], knowledge.ratio_of(2, 1))
        self.assertEqual(result['points'], 108)
        for rows in (records[::-1], records[:1], records*2):
            with self.assertRaises(ValueError):
                epoch.summarize(rows, sources, ENV)
        with TemporaryDirectory() as folder, patch.object(lab.buffer_bank, 'measure') as measure:
            path = Path(folder)/'protocol.json'
            path.write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError, 'predeclared'):
                lab.compare(self.history, self.pin, {}, self.decision, path, Path(folder)/'pair', None)
            measure.assert_not_called()
