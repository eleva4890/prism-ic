"""Synthetic GitHub GET responses, no network, dispatch, registration or production evidence."""
from base64 import encodebytes
from copy import deepcopy
from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core import hg2, hg2_ci as policy
from prism_core.canonical import digest
from prism_fixtures import git
from prism_runtime import github, hg2_ci
from prism_runtime.scaffold import REPOSITORY
import test_hg2 as cases
from test_undine_ci import REPO

PATH = '.github/workflows/prism-hg2.yml'


class Dispatch:
    def __init__(self, inputs):
        c, ci = inputs['candidate'], inputs['live']['ci']
        self.prefix = 'repos/' + c['repo']
        self.calls = []
        self.interrupt = None
        repo = {'id': c['repo_id'], 'full_name': c['repo']}
        head, pin = c['head'], c['ci_sha']
        run, attempt = ci['run'], ci['attempt']
        success = {'status': 'completed', 'conclusion': 'success'}
        self.target = dict(repo, owner={'login': REPO.split('/')[0], 'type': 'User'},
                           private=True, visibility='private', default_branch='main', archived=False, fork=False)
        self.ref = {'type': 'commit', 'sha': head}
        expected = hg2_ci.caller(pin)
        self.caller = {'type': 'file', 'path': PATH, 'encoding': 'base64', 'size': len(expected),
                       'sha': sha1(f'blob {len(expected)}\0'.encode()+expected).hexdigest(),
                       'content': encodebytes(expected).decode()}
        self.workflow = {'id': 61, 'path': PATH, 'state': 'active'}
        self.newest = dict(success, id=run, run_number=62, run_attempt=attempt, workflow_id=61,
                           event='workflow_dispatch', head_branch='main', path=PATH, head_sha=head,
                           repository=repo, head_repository=deepcopy(repo))
        self.runs = {'workflow_runs': [self.newest], 'total_count': 1}
        self.detail = deepcopy(self.newest)
        self.detail['referenced_workflows'] = [{'path': f'{REPOSITORY}/{PATH}@{pin}', 'sha': pin}]
        self.attempt = deepcopy(self.detail)
        execution = cases.execution(cases.assignment(inputs), ci['result_sha256'])
        binding = digest({'schema': 'prism.hg2-ci/v1', 'subject_sha256': hg2.subject(c, inputs['build']),
                          'result_sha256': ci['result_sha256'], 'execution_sha256': execution,
                          'run': run, 'attempt': attempt})
        job = dict(success, run_id=run, run_attempt=attempt, head_sha=head)
        self.measure = dict(job, id=63, name='independent / prism-hg2', runner_id=64,
                            labels=['self-hosted', 'prism-undine-ephemeral-v1'],
                            steps=[dict(success, name='Remeasure frozen DAC')])
        self.proof = dict(job, id=65, name=f'independent / PRISM HG2 receipt {binding}.{execution}',
                          labels=['ubuntu-24.04'], steps=[dict(success, name='Confirm HG2 receipt')])
        self.jobs = {'jobs': [self.proof, self.measure], 'total_count': 2}
        endpoint = '/actions/workflows/prism-hg2.yml'
        path = f'/actions/runs/{run}'
        retry = path + f'/attempts/{attempt}'
        self.rest = {'': self.target, '/git/ref/heads/main': {'ref': 'refs/heads/main', 'object': self.ref},
                     f'/contents/{PATH}?ref={head}': self.caller, endpoint: self.workflow,
                     endpoint+f'/runs?head_sha={head}&per_page=100': self.runs, path: self.detail,
                     retry: self.attempt, retry+'/jobs?per_page=100': self.jobs}

    def get(self, endpoint):
        assert endpoint.startswith(self.prefix)
        key = endpoint.removeprefix(self.prefix)
        self.calls.append(key)
        if self.interrupt:
            self.interrupt(self)
        return deepcopy(self.rest[key])


class IndependentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        git(self.root, 'init', '-q', '-b', 'main', '--template=')
        git(self.root, 'remote', 'add', 'origin', 'https://github.com/'+REPO+'.git')
        self.case = cases.fixture(dict(cases.OWNER, repo=REPO))
        self.c = self.case['candidate']
        self.live = self.case['live']
        self.grant = cases.assignment(self.case)
        self.api = Dispatch(self.case)
        self.enterContext(patch.object(github, '_api', side_effect=lambda endpoint: self.api.get(endpoint)))

    def observe(self):
        return hg2_ci.observe(self.root, self.c, hg2.subject(self.c, self.case['build']),
                              self.live['ci']['result_sha256'], grant=self.grant)

    def test_pinned_caller_current_attempt_and_second_observation(self):
        c = self.c
        path = self.root/PATH
        path.parent.mkdir(parents=True)
        path.write_bytes(hg2_ci.caller(c['ci_sha']))
        self.assertEqual(git(self.root, 'hash-object', PATH), self.api.caller['sha'])
        self.assertIn(f'uses: {REPOSITORY}/{PATH}@{c["ci_sha"]}', path.read_text())
        self.assertNotIn('secrets: inherit', path.read_text())
        for attempt in (1, 2):
            self.live['ci']['attempt'] = attempt
            cases.sync_execution(self.case)
            self.grant = cases.assignment(self.case)
            self.api = Dispatch(self.case)
            older = dict(self.api.newest, id=39, run_number=61, conclusion='failure')
            self.api.runs.update(total_count=2, workflow_runs=[self.api.newest, older])
            self.assertEqual(self.observe(), self.live['ci'])
            self.assertEqual(self.api.calls.count('/git/ref/heads/main'), 3)
            self.assertEqual(self.api.calls.count(f'/contents/{PATH}?ref={c["head"]}'), 1)
            self.assertEqual(self.api.calls.count(f'/actions/runs/42/attempts/{attempt}/jobs?per_page=100'), 2)

    def test_runner_assignment_is_independent_of_both_the_job_and_the_receipt(self):
        first = self.observe()
        old_name = self.api.proof['name']
        self.api.measure['runner_id'] = 175
        with self.assertRaisesRegex(ValueError, 'different run, attempt or runner'):
            self.observe()
        # Reassigning alone still cannot reuse the old proof.
        with patch.dict(self.grant, runner_id=175), self.assertRaisesRegex(ValueError, 'receipt'):
            self.observe()
        first['audit']['runner_id'] = 175
        self.live['ci'] = first
        blocked = hg2.assess(**self.case, now=cases.NOW, grant=self.grant)
        self.assertFalse(blocked['can_tapeout'])
        self.assertIn('ci_mismatch', blocked['blockers'])
        self.assertEqual(blocked['nodes']['W_dac']['status'], 'Stale')
        cases.sync_execution(self.case)
        self.assertFalse(hg2.assess(**self.case, now=cases.NOW, grant=self.grant)['can_tapeout'])
        self.api.proof['name'] = Dispatch(self.case).proof['name']
        self.assertNotEqual(old_name, self.api.proof['name'])
        with self.assertRaisesRegex(ValueError, 'different run, attempt or runner'):
            self.observe()
        with patch.dict(self.grant, runner_id=175):
            self.assertEqual(self.observe(), self.live['ci'])

    def test_grant_is_complete_and_strict_before_any_network_access(self):
        good = self.grant
        for bad in (None, {}, dict(good, claim=True), dict(good, request_sha256=digest('another')),
                    dict(good, run=self.c['artifact_run']), dict(good, attempt=True),
                    dict(good, runner_id=0), dict(good, runner_id=True), dict(good, run=2**53)):
            self.grant = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.observe()
        self.assertEqual(self.api.calls, [])

    def test_matching_outer_digest_cannot_bless_an_arbitrary_execution(self):
        subject = self.grant['request_sha256']
        checksum = self.live['ci']['result_sha256']
        unrelated = digest('unrelated execution')
        binding = digest({'schema': 'prism.hg2-ci/v1', 'subject_sha256': subject, 'result_sha256': checksum,
                          'execution_sha256': unrelated, 'run': 42, 'attempt': 1})
        for name in (policy.PREFIX + binding + '.' + unrelated,
                     policy.receipt(subject, checksum, 42, 1, 64, rehearsal=True)):
            with patch.dict(self.api.proof, name=name), self.assertRaisesRegex(ValueError, 'receipt'):
                self.observe()
        for labels in ([policy.RUNNER], ['self-hosted', policy.RUNNER, 'extra'], [policy.RUNNER]*2):
            with patch.dict(self.api.measure, labels=labels), self.assertRaisesRegex(ValueError, 'runner'):
                self.observe()

    def test_unrelated_origins_stop_before_any_request(self):
        with patch.dict(self.c, repo=REPO+'-other'):
            with self.assertRaises(ValueError):
                self.observe()
        git(self.root, 'remote', 'set-url', 'origin', 'https://github.com/test/other')
        with self.assertRaises(ValueError):
            self.observe()
        self.assertFalse(self.api.calls)

    def test_latest_includes_queued_cancelled_and_ambiguous_runs(self):
        a = self.api
        for change in (dict(status='queued', conclusion=None), dict(conclusion='cancelled'),
                       dict(run_number=62), dict(id=42), dict(head_sha='a'*40), dict(workflow_id=33)):
            second = dict(a.newest, id=43, run_number=63)
            second.update(change)
            with self.subTest(change=change), patch.dict(a.runs, total_count=2, workflow_runs=[a.newest, second]):
                with self.assertRaises(ValueError):
                    self.observe()
        self.assertNotIn('/actions/runs/42', a.calls)

    def test_wrong_caller_reusable_attempt_or_truncated_pages_never_match(self):
        a = self.api
        for row, changes in (
            (a.target, dict(id=99, private=False, fork=True, default_branch='new')),
            (a.ref, dict(sha='a'*40)),
            (a.caller, dict(content=encodebytes(b'unrelated').decode(), sha='1'*40, type='symlink',
                            target='somewhere', path=PATH+'.old', size=True, encoding='none')),
            (a.workflow, dict(id=8, path='prism-ci.yml', state='disabled_manually')),
            (a.runs, dict(total_count=True, workflow_runs=[])),
            (a.newest, dict(run_number=False, event='pull_request', head_branch='other', path='prism-ci.yml')),
            (a.detail, dict(id=1, run_attempt=True, workflow_id=23, head_repository=None, referenced_workflows=[])),
            (a.attempt, dict(run_attempt=2, repository=None, conclusion='skipped', head_sha='1'*40,
                             referenced_workflows=a.detail['referenced_workflows']*2)),
            (a.attempt['referenced_workflows'][0], dict(sha='1'*40, path='different')),
            (a.detail['referenced_workflows'][0], dict(sha='2'*40, path='mutable@main')),
            (a.jobs, dict(total_count=3, jobs=[a.measure, a.proof, a.measure])),
            (a.measure, dict(id=65, labels=['ubuntu-24.04'], name='governance / prism-gate',
                             runner_id=True, conclusion='failure', run_attempt=3, run_id=5, steps=[])),
            (a.proof, dict(labels=['self-hosted'], name='other', head_sha='d'*40, status='queued',
                           run_attempt=True, steps=a.proof['steps']*2)),
            (a.proof['steps'][0], dict(name='other', conclusion='skipped')),
            (a.measure['steps'][0], dict(name='other', status='pending'))):
            for field, value in changes.items():
                with self.subTest(field=field, value=value), patch.dict(row, {field: value}):
                    with self.assertRaises(ValueError):
                        self.observe()

    def test_job_cannot_be_copied_between_subjects_results_or_retries(self):
        a = self.api
        with patch.dict(self.c, artifact_run=42), self.assertRaises(ValueError):
            self.observe()
        for row, key, other in ((self.c, 'engine_sha', 'a'*40), (self.c, 'freeze_sha256', digest('other')),
                                (self.c['files'], 'test', digest('unseen test')),
                                (self.live['ci'], 'result_sha256', digest('other')),
                                (a.proof, 'name', a.proof['name'][:-64]+digest('other'))):
            reason = 'assignment' if row is self.c or row is self.c['files'] else 'receipt'
            with self.subTest(key=key), patch.dict(row, {key: other}), self.assertRaisesRegex(ValueError, reason):
                self.observe()
            with self.subTest(rebound=key), patch.dict(row, {key: other}):
                with patch.dict(self.grant, cases.assignment(self.case)), self.assertRaisesRegex(ValueError, 'receipt'):
                    self.observe()
        for name in ('attempt', 'run'):
            with patch.dict(self.live['ci'], {name: 3}):
                self.api = Dispatch(self.case)
                self.api.proof['name'] = a.proof['name']
                with self.assertRaisesRegex(ValueError, 'receipt'):
                    self.observe()

    def test_races_and_unavailable_api_do_not_use_the_first_success(self):
        def interrupt(a):
            if a.calls.count('') == 2:
                a.measure['id'] = 74

        self.api.interrupt = interrupt
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.observe()

        def move(a):
            if a.calls.count('') == 3:
                a.ref['sha'] = '4'*40

        self.api = Dispatch(self.case)
        self.api.interrupt = move
        with self.assertRaisesRegex(ValueError, 'branch SHA'):
            self.observe()
        with patch.object(github, '_api', side_effect=ValueError('unavailable')):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                self.observe()

    def test_job_identity_belongs_to_review_and_verification_key(self):
        before = hg2.assess(**self.case, now=cases.NOW, grant=self.grant)
        self.assertTrue(before['can_tapeout'])
        audit = self.live['ci']['audit']
        for key in tuple(audit):
            with self.subTest(key=key), patch.dict(audit, {key: True}), self.assertRaises(ValueError):
                hg2.assess(**self.case, now=cases.NOW, grant=self.grant)
        with patch.dict(audit, job_id=audit['receipt_job_id']), self.assertRaises(ValueError):
            hg2.assess(**self.case, now=cases.NOW, grant=self.grant)
        before = deepcopy(before)
        audit['job_id'] += 100
        after = hg2.assess(**self.case, now=cases.NOW, grant=self.grant)
        self.assertNotEqual(digest(before), digest(after))
        for name in before['nodes']:
            self.assertNotEqual(before['nodes'][name]['verification_key'], after['nodes'][name]['verification_key'])
