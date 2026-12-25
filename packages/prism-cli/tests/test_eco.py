"""Level 1: actual Git objects, replayed measurements and no authenticated approvals."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.mock import design
from prism_fixtures import DONOR, PIN, RECEIVER, bind_fixture, exhaust, request_for, setup
from prism_core.budget import eco_event, transfer
from prism_core.canonical import canonical, digest
from prism_core.dag import G1, compile_dag
from prism_core.merkle import evaluate_nodes
from prism_fixtures import FRONT, OTHER, commit, create_chip, git, simulate_pass
from prism_runtime.audit import audit_project
from prism_runtime.ci import gate_ci
from prism_runtime.cli import main
from prism_runtime.documents import load_dag, load_json, parse_quantities
from prism_runtime.eco import eco
from prism_runtime.gate import DAG, FLOORPLAN, HISTORY, PLAN, gate_check, load_project, project, verify_work
from prism_runtime.git_snapshot import Source


def merge(root, head):
    git(root, 'merge', '-q', '--no-edit', '--no-ff', head)
    return git(root, 'rev-parse', 'HEAD')


def accept(root, key, folder):
    base = git(root, 'rev-parse', 'HEAD')
    gate_check(root, base, key, output=folder)
    (root / HISTORY).write_bytes((folder / 'passes.json').read_bytes())
    return commit(root, 'Retain full measurement in test fixture')


class EcoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._class_tmp = TemporaryDirectory(prefix='prism-eco-class-')
        cls._template = Path(cls._class_tmp.name) / 'chip'
        cls._base_base, cls._base_launch = setup(cls._template)
        cls._base_event = exhaust(cls._template, cls._base_base)['eco_event']
        cls._base_plan = parse_quantities((cls._template / PLAN).read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls._class_tmp.cleanup()

    def setUp(self):
        tmp = TemporaryDirectory(prefix='prism-eco-test-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'
        shutil.copytree(self._template, self.root)
        self.base, self.launch = self._base_base, self._base_launch
        bind_fixture(self.root, self.base)
        self.plan = deepcopy(self._base_plan)

    def event(self):
        if self.base == self._base_base and git(self.root, 'rev-parse', 'HEAD') == self._base_launch:
            return deepcopy(self._base_event)
        return exhaust(self.root, self.base)['eco_event']

    def branch(self, request):
        return eco(self.root, self.launch, PIN, request, branch=True, sha256_pin=digest(request))

    def cli(self, path, *opts):
        stream = StringIO()
        with redirect_stdout(stream):
            code = main(['eco', '--root', str(self.root), '--base', self.launch, '--ci-sha', PIN,
                         '--mode', 'mock', '--request', str(path), '--json', *opts])
        return code, json.loads(stream.getvalue())

    def test_full_transaction_cli_clean_ref_and_independent_test_merge(self):
        root, launch = self.root, self.launch
        original = Source.open(root, launch).read_head()
        event = self.event()
        self.assertEqual((event['level'], event['human_review_required']), (1, False))
        request = request_for(event)
        path = self.folder / 'eco.json'
        path.write_bytes(canonical(request))
        pin = digest(request)
        refs = git(root, 'show-ref')
        git(root, 'gc', '--prune=now')
        rc, preview = self.cli(path)
        self.assertEqual((rc, preview['status']), (0, 'dry_run'))
        self.assertIsNone(preview['head_sha'])
        self.assertEqual(self.cli(path, '--branch')[0], 2)
        self.assertEqual(self.cli(path, '--branch', '--sha256', 'f'*64)[0], 2)
        path.write_bytes(canonical(request) + b'\n')
        self.assertEqual(self.cli(path, '--branch', '--sha256', pin)[0], 2)
        path.write_bytes(canonical(request))
        self.assertEqual(git(root, 'show-ref'), refs)
        rc, result = self.cli(path, '--branch', '--sha256', pin)
        self.assertEqual((rc, result['status']), (0, 'branch_created'))
        self.assertEqual(result['stage1'], preview['stage1'])
        self.assertEqual(Source.open(root, launch).read_head(), original)
        self.assertFalse(any(result[k] for k in ('can_apply_eco', 'can_promote', 'can_checkpoint', 'can_merge')))
        self.assertEqual([(s['node'], s['result'], s['corners']) for s in result['stage1']],
                         [(k, 'Pass', ['tt', 'ss', 'ff']) for k in (DONOR, RECEIVER)])
        self.assertEqual(result['after'][DONOR], dict(self.plan['allocations'][DONOR], i_tx_ua=60, power_uw=72))
        self.assertEqual(result['after'][RECEIVER], dict(self.plan['allocations'][RECEIVER], i_tx_ua=90, power_uw=108))
        head = result['head_sha']
        self.assertEqual(set(git(root, 'diff', '--name-only', launch, head).splitlines()), {PLAN, HISTORY})
        self.assertEqual(self.cli(path, '--branch', '--sha256', pin)[0], 2)
        self.assertEqual(git(root, 'rev-parse', result['branch']), head)
        test = merge(root, head)
        ci = gate_ci(root, launch, head, test, mode='mock')
        self.assertEqual([g['commit_sha'] for g in ci['merge_checks']], [test, test])
        self.assertEqual(ci['result'], 'Pass')
        self.assertFalse(ci['review_authenticated'] or ci['can_promote'] or ci['can_apply_eco'])
        self.assertEqual(audit_project(root)['check'], 'Pass')
        nodes = compile_dag(load_dag(root / DAG))
        state, _, history, plan = load_project(nodes, Source.open(root, test).read_head(), test)
        self.assertTrue(all(s['status'] == 'Valid' for s in evaluate_nodes(nodes, state, history)['nodes'].values()))
        self.assertEqual(plan['eco_history'], [[DONOR, RECEIVER]])
        self.assertEqual(plan['total'], self.plan['total'])
        self.assertEqual(history['records'][G1], json.loads(original[HISTORY])['records'][G1])
        self.assertEqual(self.cli(path, '--branch', '--sha256', pin)[0], 2)

    def test_invalid_history_of_another_pair_cannot_be_extended(self):
        audit = self.event()['audit']
        plan = deepcopy(self.plan)
        third = 'W_auxiliary'
        plan['allocations'][third] = plan['allocations'][DONOR].copy()
        for axis, extra in plan['allocations'][third].items():
            plan['total'][axis] += extra
        pair = [third, DONOR]
        plan['eco_history'] = [pair, pair[::-1], pair]
        audit['budget_sha256'] = digest(plan)
        before = deepcopy((plan, audit))
        with self.assertRaisesRegex(ValueError, 'pair_limit_exceeded'):
            transfer(plan, audit, DONOR)
        self.assertEqual((plan, audit), before)

    def test_rss_uses_integer_variance_not_linear_slack_and_never_reduces_other_axes(self):
        audit = self.event()['audit']
        audit['exhausted']['budget'] = dict(self.plan['allocations'][RECEIVER], noise_uv=46)
        before = deepcopy((self.plan, audit))
        plan = transfer(self.plan, audit, DONOR)
        self.assertEqual(plan['allocations'][DONOR], dict(self.plan['allocations'][DONOR], noise_uv=38))
        self.assertEqual((self.plan, audit), before)
        audit['exhausted']['budget']['noise_uv'] = 47
        with self.assertRaisesRegex(ValueError, 'rebudget_review'):
            transfer(self.plan, audit, DONOR)
        audit['exhausted']['budget'] = dict(self.plan['allocations'][RECEIVER], area_um2=910)
        with self.assertRaisesRegex(ValueError, 'unallocated_capacity'):
            transfer(self.plan, audit, DONOR)

    def test_altered_archive_measurement_or_changed_parent_cannot_move_refs(self):
        request = request_for(self.event())
        before = git(self.root, 'show-ref')
        for change in [lambda r: r.update(audit_sha256='e'*64), lambda r: r['proposal'].update(donor=RECEIVER),
                       lambda r: r['proposal'].update(power_uw=1000), lambda r: r['proof'].update(ci_sha='b'*40),
                       lambda r: r['proof'].update(selection_sha256='e'*64), lambda r: r['proof']['turns'].pop('split'),
                       lambda r: r['proof']['turns']['direct'][0]['proposal'].update(fingers=20),
                       lambda r: r['proof']['turns']['direct'][0].update(commit_sha='a'*40)]:
            bad = deepcopy(request)
            change(bad)
            with self.assertRaises(ValueError):
                self.branch(bad)  # Even under a recomputed archive pin.
        (self.root / FRONT).write_bytes(canonical(design(24)))
        with self.assertRaises(ValueError):
            self.branch(request)
        self.assertEqual(git(self.root, 'show-ref'), before)
        commit(self.root, 'move launch')
        with self.assertRaises(ValueError):
            self.branch(request)

    def test_donor_and_receiver_failure_or_interruption_leave_no_visible_changes(self):
        request = request_for(self.event())
        original = Source.open(self.root, self.launch).read_head()
        before = git(self.root, 'show-ref')
        for fault in [DONOR, RECEIVER, 'drift', 'interrupt']:
            def fail(source, node, **kw):
                report, files, audit = verify_work(source, node, **kw)
                if fault == 'interrupt' and node == RECEIVER:
                    raise KeyboardInterrupt()
                if fault == 'drift' and node == RECEIVER:
                    record = json.loads(files['EvidenceRecord.json'])
                    files['EvidenceRecord.json'] = canonical(dict(record, raw_sha256='e'*64))
                if fault == node:
                    report['result'] = 'Fail'
                return report, files, audit
            with patch('prism_runtime.eco.verify_work', side_effect=fail), self.assertRaises(
                    KeyboardInterrupt if fault == 'interrupt' else ValueError):
                self.branch(request)
            self.assertEqual(Source.open(self.root, self.launch).read_head(), original)
            self.assertEqual(git(self.root, 'show-ref'), before)

    def test_merges_cannot_rewrite_plan_history_or_introduce_a_third_file(self):
        head = self.branch(request_for(self.event()))['head_sha']
        root = self.root
        for path in (PLAN, HISTORY, FRONT):
            git(root, 'switch', '--detach', '-q', head)
            if path == PLAN:
                plan = parse_quantities((root / path).read_bytes())
                plan['eco_history'].clear()
                (root / path).write_bytes(canonical(plan))
            else:
                (root / path).write_bytes((root / path).read_bytes() + b' ')
            git(root, 'add', path)
            git(root, 'commit', '--amend', '--no-edit', '-q')
            forged = git(root, 'rev-parse', 'HEAD')
            git(root, 'switch', '--detach', '-q', self.launch)
            test = merge(root, forged)
            with self.assertRaisesRegex(ValueError, 'differs from replay|write_scope'):
                gate_ci(root, self.launch, forged, test, mode='mock')

    def test_one_good_lane_prevents_transfer_even_with_two_failed_lanes(self):
        result = exhaust(self.root, self.base, sizes=(24, 20, 10))
        self.assertEqual(result['status'], 'ready_for_audit')
        self.assertNotIn('eco_event', result)

    def test_frozen_contract_cannot_be_reapproved_by_a_local_transfer(self):
        history = load_json(self.root / HISTORY)
        entry = history['records']['C_budget']
        entry['evidence']['frozen'] = True
        entry['evidence_sha256'] = digest(entry['evidence'])
        (self.root / HISTORY).write_bytes(canonical(history))
        self.base = self.launch = bind_fixture(self.root, commit(self.root, 'test-only immutable contract'))
        with self.assertRaisesRegex(ValueError, 'mutable valid budget'):
            self.branch(request_for(self.event()))

    def test_unmeasured_donor_and_system_limit_require_human_review_not_a_transfer(self):
        for label, size, route, level in [('no-donor', 25, 'rebudget_review', 2), ('over', 51, 'system_review', 3)]:
            root = self.folder / label
            base = create_chip(root)
            (root / FRONT).write_bytes(canonical(design(size)))
            launch = commit(root, label)
            event = exhaust(root, base)['eco_event']
            self.assertEqual((event['route'], event['level']), (route, level))
            self.assertTrue(event['human_review_required'])
            self.assertFalse(event['can_checkpoint'] or event['can_apply_eco'])
            with self.assertRaisesRegex(ValueError, 'non-Level 1'):
                eco(root, launch, PIN, request_for(event))

    def test_two_actual_transfers_then_reverse_direction_pair_limit(self):
        root = self.root
        one = self.branch(request_for(self.event()))
        merge(root, one['head_sha'])
        (root / FRONT).write_bytes(canonical(design(18)))
        commit(root, 'reduce frontend demand')
        base = accept(root, RECEIVER, self.folder / 'second-donor')
        (root / OTHER).write_bytes(canonical(design(19, 30)))
        self.launch = commit(root, 'qualifier over revised budget')
        event = exhaust(root, base, DONOR, sizes=(18, 15, 9))['eco_event']
        two = self.branch(request_for(event, RECEIVER))
        merge(root, two['head_sha'])
        self.assertEqual(two['history'], [[DONOR, RECEIVER], [RECEIVER, DONOR]])
        (root / OTHER).write_bytes(canonical(design(16, 30)))
        commit(root, 'reduce qualifier demand')
        self.base = accept(root, DONOR, self.folder / 'third-donor')
        (root / FRONT).write_bytes(canonical(design(25)))
        self.launch = commit(root, 'attempt another transfer')
        third = self.event()
        self.assertEqual(third['route'], 'pair_limit_review')
        self.assertTrue(third['human_review_required'])
        with self.assertRaisesRegex(ValueError, 'non-Level 1'):
            self.branch(request_for(third))
        self.assertEqual(parse_quantities((root / PLAN).read_bytes())['eco_history'], two['history'])
        changed = parse_quantities((root / PLAN).read_bytes())
        changed['eco_history'].clear()
        (root / PLAN).write_bytes(canonical(changed))
        commit(root, 'attempt to reset ledger without contract verification')
        with self.assertRaisesRegex(ValueError, 'invalid budget contract'):
            audit_project(root)

    def test_unrelated_work_receipt_survives_two_port_transfer(self):
        root = self.root
        dag = load_dag(root / DAG)
        extra = 'W_extra'
        path = OTHER.replace(DONOR, extra)
        budget = next(n for n in dag['nodes'] if n['id'] == 'C_budget')
        budget['ports'].append(extra)
        dag['nodes'].append(json.loads(json.dumps(next(n for n in dag['nodes'] if n['id'] == DONOR)).replace(DONOR, extra)))
        dag['edges'] += [json.loads(json.dumps(e).replace(DONOR, extra)) for e in dag['edges'] if DONOR in e.values()]
        (root / DAG).write_bytes(canonical(dag))
        (root / path).parent.mkdir()
        (root / path).write_bytes((root / OTHER).read_bytes())
        plan = self.plan
        for field in ('allocations', 'estimates'):
            plan[field][extra] = plan[field][DONOR]
        plan['total'].update(area_um2=2600, i_tx_ua=215, power_uw=260, noise_uv=80)
        (root / PLAN).write_bytes(canonical(plan))
        floor = parse_quantities((root / FLOORPLAN).read_bytes())
        floor['die_um'][0] = 90
        floor['regions_um'][extra] = [60, 0, 30, 30]
        (root / FLOORPLAN).write_bytes(canonical(floor))
        base = commit(root, 'isolated three-Work setup')
        current, _, _ = project(compile_dag(dag), Source.open(root, base).read_head(), base)
        history = {'schema': 'prism.passes/v1', 'records': {}}
        for key in ('C_if', 'C_budget', G1):
            simulate_pass(dag, current, history, key, frozen=key == G1)
        (root / HISTORY).write_bytes(canonical(history))
        bind_fixture(root, commit(root, 'seed isolated declarations only'))
        accept(root, extra, self.folder / 'extra')
        self.launch = self.base = accept(root, DONOR, self.folder / 'sibling')
        prior = load_json(root / HISTORY)['records'][extra]
        result = self.branch(request_for(self.event()))
        merge(root, result['head_sha'])
        self.assertEqual(load_json(root / HISTORY)['records'][extra], prior)
        self.assertEqual(audit_project(root)['blocks'][extra]['status'], 'Valid')

    def test_no_trigger_on_clean_pass_or_single_failure_and_forecast_never_authorizes(self):
        self.assertNotIn('eco_event', gate_check(self.root, self.base, RECEIVER))
        self.assertIsNone(eco_event(audit_project(self.root)))
        root = self.folder / 'forecast'
        create_chip(root)
        self.plan['estimates'][DONOR]['power_uw'] = 85
        (root / PLAN).write_bytes(canonical(self.plan))
        head = bind_fixture(root, commit(root, 'forecast exceeds allocation'))
        result = gate_check(root, head, RECEIVER)
        self.assertEqual(result['result'], 'Pass')
        event = result['eco_event']
        self.assertEqual(event['trigger'], 'atomic_pass')
        self.assertNotIn('proof', event)
        self.assertEqual(event['schemas']['proposal']['properties']['donor'], {'type': 'null'})
