"""Closed fixtures only. No production receipt or chip checkout."""
from copy import deepcopy
from itertools import product
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.undine import buffer
from prism_core import bank_ci as policy, bank_gates as gate, budget, buffer_bank as bank, meso
from prism_core.canonical import canonical, digest
from prism_runtime import bank_acceptance as lab, bank_ci, bank_trial, buffer_bank as runtime

HEAD = 'c'*40
ENV = 'a'*64
CLOCK = 'W_clock'


def sample(src):
    stages = src['stages']
    width = src['width_um']
    mask = {'area_nm2': (60 if width == 1 else 98 if width == 2 else 152)*1000000,
            'cap_zf': 20, 'li_nm2': 18000000, 'coupling_zf': 1, 'devices': stages*2,
            'nets': 3+stages, 'pins': ['A', 'Y', 'VDD', 'VSS'], 'capacitors': 5,
            **{k: digest([src, k]) for k in bank.PINS}}
    record = {'mask': mask, 'source': src, 'environment': ENV, 'samples': {}}
    key = bank.batch_key(src, ENV, mask)
    for step in bank.STAGES:
        delay = (360 if width == 1 and src['work'] == CLOCK else
                 310 if stages == 4 and step == 'extracted' else 280 - width*10)
        record['samples'][step] = [
            {'binding': digest([key, step, case]), 'values': dict(rise_ps=delay, fall_ps=200,
             high_uv=case[1]*1000, low_uv=0, peak_na=width*200000, static_na=1000, span_uv=2100000,
             noise_nv=10000, conductance_defaults=4*stages)} for case in bank.CASES]
    return record


def trial(width, stages=2):
    return sample(bank.design(CLOCK, width, stages))


def collection():
    return {CLOCK: trial(4), 'W_reset': sample(bank.design('W_reset', 2, 2)),
            'W_enable': sample(bank.design('W_enable', 1, 2))}


class WorkTests(unittest.TestCase):
    def test_precheck_and_bounded_feedback(self):
        baseline, slow, good = trial(1), trial(2, 4), trial(2)
        for history, left, veto, route in [
                ([baseline], 2, False, 'redesign'), ([slow], 1, False, 'micro_loop'),
                ([slow, good], 0, False, 'remeasured_pass'), ([slow, slow], 1, False, 'repeated'),
                ([slow, baseline], 1, False, 'stalled'), ([slow], 0, False, 'exhausted'),
                ([good], 1, True, 'veto')]:
            result = bank.search(history, remaining=left, veto=veto)
            self.assertEqual(result['route'], route)
            self.assertEqual(result['infer'], route in ('redesign', 'micro_loop'))
            self.assertFalse(result['can_promote'])

    def test_boundaries_and_missing_duplicate_mixed(self):
        r = trial(2)
        r['samples']['extracted'][0]['values']['rise_ps'] = 300
        self.assertEqual(bank.evaluate(r)['extracted']['margin_ps'], 0)
        r['samples']['extracted'][0]['values']['rise_ps'] += 1
        self.assertEqual(bank.evaluate(r)['extracted']['failures'], ['delay'])
        for change in (lambda p: p.pop(), lambda p: p.append(p[0]), lambda p: p.__setitem__(0, p[1]),
                       lambda p: p.__setitem__(0, trial(4)['samples']['extracted'][0]),
                       lambda p: p[0]['values'].update(peak_na=True), lambda p: p[0]['values'].pop('noise_nv')):
            broken = deepcopy(r)
            change(broken['samples']['extracted'])
            with self.assertRaises(ValueError):
                bank.search([broken], remaining=1, veto=False)
        for change in ({'pins': ['Y', 'A', 'VDD', 'VSS']}, {'nets': 10}, {'devices': 3},
                       {'gds_sha256': '4'*64}, {'pex_sha256': '5'*64}):
            with self.assertRaises(ValueError):
                bank.evaluate({**r, 'mask': {**r['mask'], **change}})

    def test_exact_flat_deck_and_injection_rejection(self):
        a = '.subckt top A Y\nX0 D A 0 0 n\nC0 A Y 3f\nC1 A Y 3f\n.ends\n'
        b = '.subckt top A Y\nC4 Y A 3f\nC2 A Y 3f\nX3 D A 0 0 n\n.ends\n'
        self.assertEqual(buffer.ordered_deck(a), buffer.ordered_deck(b))
        for altered in [b.replace('3f', '3.01f'), b.replace('Y A', 'Y B'), b.replace('D A', 'A D'),
                        b.replace('C4 Y A 3f\n', '')]:
            self.assertNotEqual(buffer.ordered_deck(a), buffer.ordered_deck(altered))
        for bad in [b.replace('C4', 'C2'), b+'.control\n', b.replace('C2', 'R2')]:
            with self.assertRaises(ValueError):
                buffer.ordered_deck(bad)

    def test_order_pareto_and_reviewer(self):
        a, b = trial(2), trial(4)
        def select(rows, count=2, verdict='ALLOW'):
            return bank.select(rows, planned=[a['source'], b['source']], remaining=count,
                               verdicts={digest(r): verdict for r in (a, b)})
        self.assertEqual(select([a, b]), select([b, a]))
        self.assertEqual(select([a, b])['pareto'], [digest(b), digest(a)])
        self.assertEqual(select([a, b])['topologies'], 1)
        self.assertIsNone(select([a, b], 1)['selected'])
        self.assertIsNone(select([a, b], verdict='VETO')['selected'])
        for rows in ([a], [b, b], [a, trial(2, 4)]):
            with self.assertRaises(ValueError):
                select(rows)

    def test_role_scope(self):
        p = dict(topology_class='redundant', stages=4, width_um=2, risk='timing')
        self.assertEqual(bank_trial.candidates('redundant', [p, dict(p, stages=2, width_um=4)])[-1],
                         bank.design(CLOCK, 4, 2))
        for bad in [dict(p, tb='x'), dict(p, stages=2), dict(p, width_um=1), dict(p, risk=' ')]:
            with self.assertRaises(ValueError):
                bank_trial.candidates('redundant', [bad])

    @unittest.skipUnless(os.environ.get('PRISM_TEST_BANK') == '1', 'requires fixed SKY130A')
    def test_physical_mutations(self):
        normal = bank.geometry(bank.design(CLOCK, 2, 2))
        cases = ((normal.replace('select top cell', 'box 2000 2000 2001 2001\npaint li\nselect top cell'), 'DRC'),
                 (bank.geometry(bank.design(CLOCK, 4, 2)).replace('driver_4', 'driver_2'), 'Netgen'),
                 (normal.replace('label A ', 'label TMP ').replace('label Y ', 'label A ')
                  .replace('label TMP ', 'label Y '), 'Netgen'))
        for deck, check in cases:
            self.assertNotEqual(deck, normal)
            with TemporaryDirectory() as work, self.assertRaisesRegex(ValueError, check):
                buffer.masks(Path(work), 2, 2, deck)

    def test_dispatch_fails_closed(self):
        with patch('prism_runtime.buffer_bank.subprocess.run') as process:
            for data in (b'', b'{"index":1,"item":{}}\n'*2, b'{"index":-1,"item":{}}\n'):
                process.return_value.stdout = data
                with self.assertRaises(ValueError):
                    runtime.dispatch([1, 2], 2, Path(__file__))


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.rows = gate.initial(), collection()
        self.pool = [trial(w) for w in (1, 2, 4)]
        self.event = lab.stage(self.plan, self.rows)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        lab.prepare(self.db, self.plan, self.rows)

    def state(self):
        return self.db.execute('SELECT state FROM snapshot').fetchone()[0]

    def apply(self, measure=sample, veto=False, proposal=None):
        return lab.apply(self.db, self.plan, self.rows, self.pool, proposal or self.event, measure, veto=veto)

    def test_exact_caps_pair_limit_and_conservative_noise(self):
        result = self.apply()
        self.assertEqual(self.event['invalidate'], ['W_clock', 'W_reset'])
        self.assertEqual(result['allocations'][CLOCK]['area_nm2'], 152000000)
        self.assertEqual(result['allocations']['W_reset']['area_nm2'], 108000000)
        self.assertEqual(result['reserve'], self.plan['reserve'])
        self.assertEqual(result['total'], self.plan['total'])
        self.plan['history'] = [list(lab.PAIR), list(reversed(lab.PAIR))]
        self.assertEqual(lab.stage(self.plan, self.rows)['level'], 2)
        self.plan['rules']['noise_nv'] = 'RSS'
        with self.assertRaises(ValueError):
            meso.validate(self.plan)
        self.assertEqual(budget.donor_caps({'a': {'r': 4}, 'b': {'r': 4}}, {'r': 5}, 'b',
                                           {'r': 3}, {'r': 'RSS'}), {'r': 3})

    def test_insufficient_donor_and_human_only(self):
        p = deepcopy(self.plan)
        p['allocations']['W_reset']['area_nm2'] -= 60000000
        p['allocations']['W_enable']['area_nm2'] += 60000000
        proposal = lab.stage(p, self.rows)
        self.assertEqual(proposal['level'], 2)
        self.assertNotIn('candidate', proposal)
        with self.assertRaises(ValueError):
            self.apply(proposal=proposal)

    def test_mode_overlap_even_when_individual_works_pass(self):
        p = self.apply()
        usage = {k: v['budget'] for k, v in gate.measured(self.rows).items()}
        p['modes']['concurrent']['peak_na'] = 1400000
        self.assertTrue(meso.audit(p, usage)['balanced'])
        p['modes']['concurrent']['peak_na'] -= 1
        report = meso.audit(p, usage)
        self.assertFalse(any(report['deficits'].values()))
        self.assertFalse(report['balanced'])
        self.assertEqual(report['total']['noise_nv']['used_ceil'], 30000)
        self.plan['modes'] = p['modes']
        self.assertEqual(lab.stage(self.plan, self.rows)['level'], 3)
        with self.assertRaises(ValueError):
            meso.audit(p, {CLOCK: usage[CLOCK]})

    def test_refusal_partial_failure_and_conflict(self):
        original = self.state()
        for veto in (True, None, 0):
            with self.assertRaises(ValueError):
                self.apply(veto=veto)
        def interrupted(source):
            if source['work'] == CLOCK:
                raise TimeoutError
            return sample(source)
        with self.assertRaises(TimeoutError):
            self.apply(interrupted)
        with self.assertRaises(ValueError):
            self.apply(proposal=dict(self.event, base='a'*64))
        with self.assertRaises(ValueError):
            self.apply(lambda s: sample({**s, 'width_um': 1}))
        self.assertEqual(original, self.state())
        self.apply()
        committed = self.state()
        with self.assertRaisesRegex(ValueError, 'concurrent'):
            self.apply()
        self.assertEqual(self.state(), committed)
        self.assertNotEqual(original, committed)

    def test_lean_decision_and_exhaustion(self):
        flags = list(product((True, False), repeat=6))
        self.assertEqual([s for s in flags if meso.apply_allowed(*s)], [(True,)*5+(False,)])
        self.assertFalse(meso.apply_allowed(1, True, True, True, True, False))
        self.plan['allocations'][CLOCK]['area_nm2'] = 99000000
        with self.assertRaisesRegex(ValueError, 'alternative'):
            lab.decide(self.pool, self.plan)

    def test_node_local_invalidation_no_collateral_loss(self):
        report = lab.exercise(sample, sample, HEAD)
        self.assertFalse(report['can_promote'])
        self.assertEqual(report['expired']['nodes']['W_enable']['status'], 'Valid')
        self.assertEqual(report['after']['nodes'][gate.FINAL]['status'], 'Valid')
        for k in lab.PAIR:
            self.assertEqual(report['expired']['nodes'][k]['status'], 'Stale')
        self.assertEqual(report['expired']['nodes'][gate.CHECK]['status'], 'Blocked')

    def test_no_ports_on_missing_stale_or_unreviewed(self):
        plan = self.apply()
        votes = {w: digest(r) for w, r in self.rows.items()}
        for status, live, replay, reviews in [('Unverified', HEAD, None, votes),
                ('Stale', 'd'*40, self.rows, votes), ('Fail', HEAD, self.rows, {**votes, CLOCK: None})]:
            result = gate.project(plan, self.rows, head=HEAD, current=live, reviews=reviews, independent=replay)
            self.assertEqual(result['nodes'][CLOCK]['status'], status)
            self.assertFalse(result['nodes'][CLOCK]['ports'])
            self.assertEqual(result['nodes'][gate.FINAL]['status'], 'Blocked')

    @unittest.skipUnless(os.environ.get('PRISM_TEST_BANK') == '1', 'requires fixed SKY130A and Pi')
    def test_physical_reference(self):
        bridge = Path(__file__).parents[2]/'pi-extension/functions/buffer-batch.mjs'
        report = lab.exercise(lambda src: runtime.measure(src, 8, bridge), runtime.measure, HEAD)
        self.assertEqual(report['after']['nodes'][gate.FINAL]['status'], 'Valid')


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.records = collection()
        pinned = 'd'*40
        self.history = [deepcopy(self.records)]
        self.req = {'schema': 'prism.bank-request/v2', 'head': HEAD, 'ci_sha': pinned, 'engine_sha': 'b'*40,
                    'sources': {w: r['source'] for w, r in self.records.items()}, 'environment': ENV,
                    'repo_id': 53, 'plan': lab.stage(gate.initial(), self.records)['candidate'],
                    'transfers': [policy.transfer_inputs(r) for r in self.history]}
        self.grant = dict(request_sha256=policy.subject(self.req), run=61, attempt=1, runner_id=65)
        self.workflow = {'id': 42, 'state': 'active', 'path': policy.CALLER}
        repo = dict(full_name=policy.REPO, id=53)
        success = dict(status='completed', conclusion='success')
        newest = dict(success, id=61, run_number=12, run_attempt=1, workflow_id=42, head_sha=HEAD, path=policy.CALLER,
                      head_branch='main', repository=repo, head_repository=repo, event='workflow_dispatch')
        self.runs = {'total_count': 1, 'workflow_runs': [newest]}
        self.detail = dict(newest, referenced_workflows=[dict(path=bank_ci.reusable(pinned), sha=pinned)])
        self.retry = deepcopy(self.detail)
        self.result = policy.proof(self.req, self.records, 61, 1, history_records=self.history)
        base = dict(success, run_id=61, run_attempt=1, head_sha=HEAD)
        self.jobs = {'total_count': 2, 'jobs': [
            dict(base, id=63, runner_id=65, name='independent / prism-bank',
                 labels=['self-hosted', 'prism-undine-ephemeral-v1'], steps=[dict(success, name='Rebuild reference bank')]),
            dict(base, id=64, name=policy.PREFIX+self.result, labels=['ubuntu-24.04'],
                 steps=[dict(success, name='Check comparison')])]}

    def verify(self):
        return policy.verify(self.req, self.records, self.grant, self.workflow, self.runs, self.detail, self.retry,
                             self.jobs, bank_ci.reusable(self.req['ci_sha']), history_records=self.history)

    def test_transfer_history_uses_its_own_measurements(self):
        first = self.records
        second = {**first, CLOCK: trial(2), 'W_reset': sample(bank.design('W_reset', 4, 2))}
        facts = gate.measured(second)
        change = meso.propose(self.req['plan'], {w: r['budget'] for w, r in facts.items()},
                              {w: r['digest'] for w, r in facts.items()}, 'W_reset', CLOCK)
        self.assertEqual(change['level'], 1)
        request = {**self.req, 'plan': change['candidate'], 'sources': {w: r['source'] for w, r in second.items()},
                   'transfers': [policy.transfer_inputs(first), policy.transfer_inputs(second)]}
        self.assertEqual(len(policy.proof(request, second, 61, 1, history_records=[first, second])), 64)
        for rows in ([second, second], [second, first], [first]):
            with self.assertRaises(ValueError):
                policy.proof(request, second, 61, 1, history_records=rows)
        shrunk = {**first, CLOCK: trial(2)}
        request = {**self.req, 'sources': {w: r['source'] for w, r in shrunk.items()}}
        self.assertEqual(len(policy.proof(request, shrunk, 61, 1, history_records=[first])), 64)

    def test_fresh_only_no_saved_status(self):
        env = dict(GITHUB_ACTIONS='true', GITHUB_REPOSITORY=policy.REPO, GITHUB_REPOSITORY_ID='53',
                   GITHUB_SHA=HEAD, GITHUB_REF='refs/heads/main', GITHUB_RUN_ID='61', GITHUB_RUN_ATTEMPT='1',
                   GITHUB_EVENT_NAME='workflow_dispatch', PRISM_REQUEST_SHA256=self.grant['request_sha256'])
        with patch.object(bank_ci, 'measure', side_effect=sample) as m:
            self.assertEqual(bank_ci.execute(self.req, env), self.result)
            self.assertEqual(m.call_count, 6)
            for k in ('GITHUB_SHA', 'GITHUB_RUN_ATTEMPT', 'PRISM_REQUEST_SHA256'):
                with self.assertRaises(ValueError):
                    bank_ci.execute(self.req, dict(env, **{k: '2'}))
            self.assertEqual(m.call_count, 6)
        self.assertEqual(self.verify()['proof'], self.result)
        self.req['plan']['total']['noise_nv'] += 1
        with self.assertRaises(ValueError):
            self.verify()

    def test_independent_scope_and_job_identity(self):
        j1, j2 = self.jobs['jobs']
        for obj, key, value in [(self.retry, 'run_attempt', 2), (self.retry['referenced_workflows'][0], 'sha', HEAD),
                                (self.grant, 'runner_id', 1234), (self.jobs, 'total_count', 3),
                                (j1, 'head_sha', '1'*40), (j1, 'conclusion', 'cancelled'), (j2, 'steps', []),
                                (j2, 'name', 'PRISM bank proof '+self.result), (j2, 'id', 63),
                                (self.records[CLOCK]['samples']['extracted'][1]['values'], 'rise_ps', 270)]:
            old = obj[key]
            obj[key] = value
            with self.assertRaises(ValueError, msg=key):
                self.verify()
            obj[key] = old
        self.runs['workflow_runs'].append(dict(self.detail, id=72, run_number=13, status='in_progress'))
        self.runs['total_count'] = 2
        with self.assertRaises(ValueError):
            self.verify()

    def test_two_reads_with_checked_caller(self):
        from base64 import b64encode
        from hashlib import sha1

        raw = bank_ci.caller(self.req['ci_sha'])
        blob = {'type': 'file', 'path': policy.CALLER, 'encoding': 'base64', 'size': len(raw),
                'content': b64encode(raw).decode(), 'sha': sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()}
        inputs = []
        for name, src in self.req['sources'].items():
            data = canonical(src)
            inputs.append(dict(blob, path=f'workspace/cells/{name}/design.json', content=b64encode(data).decode(),
                               size=len(data), sha=sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()))
        reads = [blob, *inputs, self.workflow, self.runs, self.detail, self.retry, self.jobs]
        for changed in (False, True):
            later = deepcopy(reads)
            if changed:
                later[-1]['jobs'][0]['runner_id'] += 1
            with patch.object(bank_ci.github, 'require_target', return_value={'id': 53}), \
                    patch.object(bank_ci.github, 'get', side_effect=reads+later):
                if changed:
                    with self.assertRaises(ValueError):
                        bank_ci.observe(self.req, self.records, self.grant, history_records=self.history)
                else:
                    votes = {w: digest(r) for w, r in self.records.items()}
                    result = bank_ci.recheck(self.req, self.records, self.grant, votes, history_records=self.history)
                    self.assertEqual(result['independent_ci']['proof'], self.result)
                    self.assertEqual(result['nodes'][gate.FINAL]['status'], 'Valid')
                    self.assertFalse(result['can_promote'])
