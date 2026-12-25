"""Type A search uses real linked worktrees and Git objects, never simulated candidate passes."""
from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from adapters import mock
from adapters.mock import design
from prism_fixtures import FRONT, OTHER, bind_fixture, commit, create_chip, git
from prism_core.canonical import canonical, digest
from prism_core.analysis import AXES
from prism_core.search import ANCHORS, validate_charter, validate_proposal
from prism_runtime.search import search

PIN = 'a' * 40
NODE = 'W_frontend'


def charter(turns=2):
    return {'strategies': [
        {'topology_class': key, 'pareto_anchor': anchor, 'contrarian': key == 'split',
         'distinctness_rationale': f'Use {key} network',
         'forbidden_space': {'fingers': {'below': 2, 'above': 40}, 'spacing_nm': {'below': 80, 'above': 1000}},
         'early_abort_criteria': {'max_attempts': turns, 'max_fast_value': 100}}
        for key, anchor in zip(mock.TOPOLOGIES, ANCHORS, strict=True)]}


def proposal(key, fingers):
    return {'topology_class': key, 'fingers': fingers, 'spacing_nm': 100,
            'assumptions': 'nominal load', 'compromise': 'routing', 'handoff_risk': 'coupling'}


def audit(sha, verdict='WARN'):
    return {'selection_sha256': sha, 'report': {'verdict': verdict, 'axes': {k: f'check {k}' for k in AXES},
            'falsification_scenarios': ['startup', 'droop', 'thermal'],
            'unverified_blind_spots': ['coupling'], 'assertion_candidate': 'check startup time'}}


class SearchFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._class_tmp = tempfile.TemporaryDirectory(prefix='prism-search-class-')
        cls._template = Path(cls._class_tmp.name) / 'chip'
        cls._base_base = create_chip(cls._template)
        (cls._template / FRONT).write_bytes(canonical(design(26)))
        cls._base_head = commit(cls._template, '26 fingers exceed current and power')
        cls._base_ready = search(cls._template, NODE, cls._base_base, PIN, 'prepare')

    @classmethod
    def tearDownClass(cls):
        cls._class_tmp.cleanup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='prism-search-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'chip'
        shutil.copytree(self._template, self.root)
        self.base = self._base_base
        self.head = self._base_head
        bind_fixture(self.root, self.base)
        self.work = Path(folder.name) / 'trial'
        git(self.root, 'worktree', 'add', '--detach', '-q', str(self.work), self.head)
        self.ready = deepcopy(self._base_ready)
        self.request = {'context_sha256': self.ready['context_sha256'], 'charter': charter()}

    def run_cli(self, operation, request=None, root=None):
        return search(root or self.root, NODE, self.base, PIN, operation, request)

    def trial(self, key, *items, root=None):
        data = {**self.request, 'topology_class': key, 'proposals': []}
        pin = None
        for item in items:
            data['proposals'].append(item)
            result = search(root or self.work, NODE, self.base, PIN, 'try-design', deepcopy(data), retry_sha=pin)
            pin = result.get('retry_sha256')
            if pin:
                data['retry'] = result['retry']
        return result['lane']

    def candidates(self):
        # Buffered 16+4 and direct 20 have identical costs, but the extra stage loses voltage margin.
        lanes = {k: self.trial(k, proposal(k, size)) for k, size in [('split', 10), ('direct', 20), ('buffered', 16)]}
        return {**self.request, 'lanes': lanes}


class SearchTests(SearchFixture):
    def test_invalid_pair_history_exhaustion_returns_human_review(self):
        folder = self.root.parent
        for fingers in (26, 10):  # Budget-only HEAD and electrical failure at HEAD.
            with self.subTest(fingers=fingers):
                self.root, self.work = folder/f'overlimit-{fingers}', folder/f'trial-{fingers}'
                self.base = create_chip(self.root, plan_change=lambda p: p.update(eco_history=[['W_frontend', 'W_qualifier']]*3))
                (self.root/FRONT).write_bytes(canonical(design(fingers)))
                self.head = commit(self.root, 'fixture: exhausted budget with over-limit history')
                git(self.root, 'worktree', 'add', '--detach', '-q', str(self.work), self.head)
                self.ready = self.run_cli('prepare')
                self.request = {'context_sha256': self.ready['context_sha256'], 'charter': charter(1)}
                failed = self.trial('direct', proposal('direct', 25))
                lanes = {k: self.trial(k, {'topology_class': k, 'infeasible_report': 'limit'}) for k in ('buffered', 'split')}
                result = self.run_cli('select-winner', dict(self.request, lanes={**lanes, 'direct': failed}))
                self.assertEqual(result['status'], 'exhausted')
                event = result['eco_event']
                self.assertEqual(event['route'], 'pair_limit_review')
                self.assertTrue(event['human_review_required'])
                self.assertFalse(event['can_apply_eco'])
                self.assertIsNone(event['budget_candidates']['direct']['signal'])

    def test_context_matches_head_and_cannot_skip_stage_one(self):
        context = self.ready['context']
        self.assertEqual(self.request['context_sha256'], digest(context))
        self.assertEqual(context['stage1']['commit_sha'], self.head)
        self.assertEqual(context['stage1']['result'], 'Fail')
        self.assertEqual(context['tb'], mock.TB)
        self.assertEqual(len(self.run_cli('prepare', self.request)['strategies']), 3)
        (self.root / FRONT).write_bytes(canonical(design(20)))
        commit(self.root, 'working')
        passing = self.run_cli('prepare')
        self.assertEqual(passing['context']['stage1']['result'], 'Pass')
        self.request['context_sha256'] = passing['context_sha256']
        with self.assertRaisesRegex(ValueError, 'Stage 2 requires'):
            self.run_cli('prepare', self.request)

    def test_no_parametric_clones_missing_anchors_weak_limits_or_privileged_fields(self):
        for change in [lambda x: x.pop(), lambda x: x[1].update(topology_class='direct'),
                       lambda x: x[2].update(topology_class='imaginary'), lambda x: x[2].update(contrarian=False),
                       lambda x: x[0].update(pareto_anchor='min_area'), lambda x: x[0].update(approved=True),
                       lambda x: x[0].update(distinctness_rationale=' USE  SPLIT Network '),
                       lambda x: x[1]['forbidden_space']['fingers'].update(above=1),
                       lambda x: x[1]['forbidden_space']['spacing_nm'].update(below=79),
                       lambda x: x[1]['forbidden_space'].update(max_fingers=1),
                       lambda x: x[1]['early_abort_criteria'].update(max_attempts=True),
                       lambda x: x[0]['early_abort_criteria'].update(max_attempts=4)]:
            data = charter()
            change(data['strategies'])
            with self.assertRaises(ValueError):
                validate_charter(data, mock.TOPOLOGIES, mock.PARAMETERS, mock.FAST_LIMIT[1])
        for fields in [dict(topology_class='split'), dict(path=OTHER), dict(load_ff=1), dict(fingers=True),
                       dict(handoff_risk=''), dict(fingers=41), dict(spacing_nm=79), dict(infeasible_report='abort')]:
            with self.assertRaises(ValueError):
                validate_proposal(charter()['strategies'][0], {**proposal('direct', 20), **fields})

    def test_parameterized_exclusions_drive_both_cli_and_output_schema(self):
        from prism_core.search import proposal_schema
        plan = charter()
        for item in plan['strategies']:
            item['forbidden_space'] = {'ohms': {'below': 900, 'above': 1100}}
        lanes = validate_charter(plan, mock.TOPOLOGIES, {'ohms': [800, 1400]}, 500)
        rule = lanes['direct']
        sizing = proposal_schema(rule)['properties']['proposal']['anyOf'][0]['properties']
        self.assertEqual(sizing['ohms'], {'type': 'integer', 'minimum': 900, 'maximum': 1100})
        data = {k: v for k, v in proposal('direct', 1).items() if k not in mock.PARAMETERS}
        for n in [900, 1100]:
            validate_proposal(rule, dict(data, ohms=n))
        for n in [899, 1101]:
            with self.assertRaises(ValueError):
                validate_proposal(rule, dict(data, ohms=n))

    def test_selection_rebuilds_garbage_collected_trials_from_bound_proposals(self):
        request = self.candidates()
        original = self.run_cli('select-winner', request)
        before = git(self.root, 'show-ref')
        git(self.root, 'gc', '--prune=now')
        sha = original['facts']['selected']['commit_sha']
        self.assertEqual(git(self.root, 'cat-file', '--batch-check=%(objectname)', '--batch-all-objects').count(sha), 0)
        self.assertEqual(self.run_cli('select-winner', request), original)
        self.assertEqual(git(self.root, 'show-ref'), before)

    def test_retry_reprojects_only_pinned_prefix_and_selection_still_remeasures(self):
        self.request['charter'] = charter(3)
        with patch.object(mock, '_simulate', wraps=mock._simulate) as measured, patch.object(mock, 'render') as render:
            lane = self.trial('direct', *(proposal('direct', i) for i in [4, 6, 20]))
            self.assertEqual(measured.call_count, 7)  # 3 Stage 1 checks, 3 new Fast, 1 Full
            render.assert_not_called()
        request = self.candidates()
        request['lanes']['direct'] = lane
        with patch.object(mock, '_simulate', wraps=mock._simulate) as measured:
            self.run_cli('select-winner', request)
            self.assertEqual(measured.call_count, 9)  # Stage 1, all five Fast, all three Full
        bad = deepcopy(request)
        bad['lanes']['direct']['attempts'][0]['fast']['gate']['failures'] = []
        with self.assertRaisesRegex(ValueError, 'replay'):
            self.run_cli('select-winner', bad)

    def test_retry_rejects_drift_and_cannot_continue_a_success(self):
        data = {**self.request, 'topology_class': 'direct', 'proposals': [proposal('direct', 5)]}
        reply = self.run_cli('try-design', deepcopy(data), self.work)
        data['proposals'].append(proposal('direct', 20))
        with self.assertRaises(ValueError):
            self.run_cli('try-design', data, self.work)
        for corrupt in [lambda d: d['retry']['traces'][0]['fast'].update(area_um2=1),
                        lambda d: d['proposals'][0].update(fingers=6),
                        lambda d: d['charter']['strategies'][0].update(distinctness_rationale='new')]:
            changed = deepcopy(dict(data, retry=reply['retry']))
            corrupt(changed)
            with self.assertRaisesRegex(ValueError, 'retry evidence mismatch'):
                search(self.work, NODE, self.base, PIN, 'try-design', changed, retry_sha=reply['retry_sha256'])
        data['proposals'].reverse()
        done = self.run_cli('try-design', dict(data, proposals=data['proposals'][:1]), self.work)
        self.assertNotIn('retry', done)
        self.assertNotIn('retry_sha256', done)
        with self.assertRaises(ValueError):
            self.run_cli('try-design', data, self.work)

    def test_fast_failure_then_full_success_same_lane_never_writes_index_or_branch(self):
        first, second = proposal('direct', 5), proposal('direct', 20)
        before = git(self.root, 'show-ref')
        retry = self.trial('direct', first)
        self.assertEqual(retry['status'], 'retry')
        self.assertNotIn('full', retry['attempts'][0])
        self.assertIsNone(retry['attempts'][0]['fast']['gate']['receipt_sha256'])
        result = self.trial('direct', first, second)
        self.assertEqual(result['attempts'][0], retry['attempts'][0])
        self.assertEqual(result['status'], 'passed')
        attempt = result['attempts'][1]
        revision = attempt['commit_sha']
        self.assertEqual(git(self.work, 'rev-parse', revision + '^'), self.head)
        self.assertEqual(git(self.work, 'diff', '--name-only', self.head, revision), FRONT)
        self.assertEqual(git(self.work, 'show', f'{revision}:{FRONT}'), canonical(design(20)).decode())
        for mode in ['fast', 'full']:
            job = attempt[mode]
            self.assertEqual(job['build']['commit_sha'], revision)
            self.assertEqual(job['measurement']['build_sha256'], digest(job['build']))
            self.assertEqual(job['gate']['evidence_sha256'], digest(job['measurement']))
        self.assertIsNotNone(attempt['full']['gate']['receipt_sha256'])
        self.assertEqual(git(self.root, 'show-ref'), before)
        for work in (self.root, self.work):
            self.assertEqual(git(work, 'rev-parse', 'HEAD'), self.head)
            self.assertEqual(git(work, 'status', '--porcelain'), '')

    def test_tt_pass_ff_fail_cannot_win_and_exhaustion_projects_eco(self):
        self.request['charter'] = charter(1)
        failed = self.trial('direct', proposal('direct', 25))
        self.assertEqual(failed['status'], 'exhausted')
        attempt = failed['attempts'][0]
        self.assertEqual(attempt['fast']['gate']['result'], 'Pass')
        self.assertEqual(attempt['full']['gate']['result'], 'Fail')
        self.assertEqual(attempt['full']['budget_audit']['exhausted']['node'], NODE)
        lanes = {k: self.trial(k, {'topology_class': k, 'infeasible_report': 'limit'}) for k in ('buffered', 'split')}
        request = dict(self.request, lanes={**lanes, 'direct': failed})
        report = self.run_cli('select-winner', request)
        self.assertEqual(report['status'], 'exhausted')
        self.assertIsNone(report['winner'])
        with self.assertRaises(ValueError):
            self.run_cli('select-winner', dict(request, audit=audit(report['selection_sha256'])))

    def test_threshold_honest_abort_duplicate_and_extra_turn_are_enforced(self):
        self.request['charter']['strategies'][0]['early_abort_criteria']['max_fast_value'] = 50
        first = proposal('direct', 20)
        stopped = self.trial('direct', first)
        self.assertEqual(stopped['status'], 'early_abort')
        self.assertNotIn('full', stopped['attempts'][0])
        for item in [first, {'topology_class': 'direct', 'infeasible_report': 'no safe sizing'}]:
            with self.assertRaisesRegex(ValueError, 'retry'):
                self.trial('direct', item, proposal('direct', 19))
        extra = self.candidates()
        lane = extra['lanes']['direct']
        lane['attempts'].append({**lane['attempts'][0], 'proposal': proposal('direct', 19)})
        with self.assertRaisesRegex(ValueError, 'after stop'):
            self.run_cli('select-winner', extra)
        with self.assertRaisesRegex(ValueError, 'repeated'):
            self.trial('direct', proposal('direct', 6), proposal('direct', 6))

    def test_linked_worktree_clean_scope_and_pin_are_required(self):
        with self.assertRaisesRegex(ValueError, 'linked'):
            self.trial('split', proposal('split', 10), root=self.root)
        with self.assertRaisesRegex(ValueError, 'pin'):
            search(self.root, NODE, self.base, 'b'*40, 'prepare')
        (self.work / OTHER).write_bytes(canonical(design(20)))
        with self.assertRaisesRegex(ValueError, 'uncommitted'):
            self.trial('split', proposal('split', 10))
        commit(self.work, 'sibling edit')
        with self.assertRaisesRegex(ValueError, 'write_scope'):
            self.trial('split', proposal('split', 10))

    def test_pareto_ranking_audited_recommendation_and_no_veto_fallback(self):
        request = self.candidates()
        report = self.run_cli('select-winner', request)
        self.assertEqual(report['status'], 'ready_for_audit')
        self.assertIsNone(report['winner'])
        self.assertEqual(report['facts']['selected']['topology_class'], 'split')
        self.assertEqual(len(report['facts']['selected']['margins']), 5)
        self.assertEqual({r['topology_class'] for r in report['facts']['pareto']}, {'direct', 'split'})
        for verdict in ('PASS', 'WARN', 'VETO'):
            audited = self.run_cli('select-winner', dict(request, audit=audit(report['selection_sha256'], verdict)))
            self.assertFalse(audited['can_promote'] or audited['can_checkpoint'])
            if verdict == 'VETO':
                self.assertIsNone(audited['winner'])
                self.assertNotIn('design', audited)
                self.assertEqual(audited['status'], 'vetoed')
            else:
                self.assertEqual(audited['status'], 'mock_recommendation')
                self.assertEqual(audited['design'], design(10, topology='split'))
        self.assertEqual(git(self.root, 'rev-parse', 'HEAD'), self.head)

    def test_replay_rejects_false_measurements_omitted_lanes_mixed_commits_and_rehashed_votes(self):
        request = self.candidates()
        for corrupt in [lambda x: x['lanes'].pop('split'),
                        lambda x: x['lanes']['buffered']['attempts'][0]['full']['measurement'].update(area_um2=1),
                        lambda x: x['lanes']['buffered']['attempts'][0].update(commit_sha=self.head),
                        lambda x: x['lanes']['buffered']['attempts'][0]['proposal'].update(fingers=19),
                        lambda x: x['charter']['strategies'][1].update(distinctness_rationale='post hoc'),
                        lambda x: x['lanes']['direct']['attempts'][0]['proposal'].update(assumptions='post hoc'),
                        lambda x: x.update(audit=audit('f'*64))]:
            forged = deepcopy(request)
            corrupt(forged)
            with self.assertRaises(ValueError):
                self.run_cli('select-winner', forged)
        (self.root / FRONT).write_bytes(canonical(design(27)))
        commit(self.root, 'another failing DUT')
        with self.assertRaisesRegex(ValueError, 'same full failed'):
            self.run_cli('select-winner', request)
