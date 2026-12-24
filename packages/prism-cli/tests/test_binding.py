"""Real Git snapshots, external inputs, and simulated read-only Actions responses. No network."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.mock import design
from prism_core.attestation import ci_subject, hg1_dossier
from prism_core.canonical import canonical, digest
from prism_core.review import HG1
from prism_fixtures import FRONT, commit, create_chip, git
from prism_runtime.ci import gate_ci, write_runner_digest
from prism_runtime.cli import main
from prism_runtime.gate import HISTORY, gate_check
from prism_runtime.observe import observe, verify_external
from prism_runtime.phase0 import hg1_request, reviewed_submission
from prism_runtime.reviews import review_project
from prism_runtime.scaffold import CALLER, MODELS, OWNER, REPOSITORY, WORKFLOW, initialize
from test_reviews import analysis

PIN = 'a'*40
ENGINE = 'e'*40
REPO = f'{OWNER}/prism-mock-test'
IDENTITY = dict(repo=REPO, repo_id=123, number=7, ci_sha=PIN, engine_sha=ENGINE)


def subject(result, *, repo=REPO, execution=None):
    return ci_subject(result, repository=repo, repository_id=123, pr=7, engine_sha=ENGINE,
                      ci_sha=PIN, run_id=42, attempt=2, execution=execution)


def responses(result, *, repository=REPO, execution=None):
    base, head, merge = (result[k + '_sha'] for k in ('base', 'head', 'merge'))
    repo = dict(id=123, full_name=repository, private=True, visibility='private', fork=False, archived=False,
                default_branch='main', owner=dict(type='User', login=OWNER))
    pr = dict(number=7, state='open', merged=False, mergeable=True, merge_commit_sha=merge,
              base=dict(ref='main', sha=base, repo=repo), head=dict(ref='review', sha=head, repo=repo))
    ok = dict(head_sha=head, run_attempt=2, status='completed', conclusion='success')
    latest = dict(ok, id=42, event='pull_request', path=CALLER, workflow_id=99, run_number=30,
                  pull_requests=[deepcopy(pr)])
    run = dict(deepcopy(latest), repository=repo, head_repository=repo,
               referenced_workflows=[{'path': f'{REPOSITORY}/{WORKFLOW}@{PIN}', 'sha': PIN}])
    receipt = digest(subject(result, repo=repository, execution=execution)) + ('.'+execution if execution else '')
    names = ('governance / prism-gate', 'governance / PRISM receipt ' + receipt)
    jobs = [dict(ok, name=name, id=i+1, run_id=42) for i, name in enumerate(names)]
    if execution:
        jobs[0].update(labels=['prism-undine-ephemeral-v1'], runner_id=1234)
    return {'': repo, 'git/ref/heads/main': {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': base}},
            'pulls/7': pr, 'git/ref/pull/7/merge': {'ref': 'refs/pull/7/merge', 'object': {'type': 'commit', 'sha': merge}},
            'actions/workflows/prism-ci.yml': dict(id=99, path=CALLER, state='active'),
            f'actions/workflows/prism-ci.yml/runs?event=pull_request&head_sha={head}&per_page=100':
                dict(total_count=2, workflow_runs=[dict(latest, id=41, run_number=29), latest]),
            'actions/runs/42': run, 'actions/runs/42/attempts/2/jobs?per_page=100': dict(total_count=2, jobs=jobs)}


def fake_api(table, mutate=None, *, repository=REPO):
    calls = {}

    def get(endpoint):  # accepting only one argument also prohibits POST
        prefix = f'repos/{repository}'
        if not endpoint.startswith(prefix):
            raise AssertionError('unexpected endpoint')
        key = endpoint[len(prefix):].lstrip('/')
        calls[key] = calls.get(key, 0) + 1
        data = deepcopy(table[key])
        if mutate:
            mutate(key, data, calls[key])
        return data
    return patch('prism_runtime.github._api', side_effect=get)


def merge(root, head):
    git(root, 'merge', '--no-ff', '--no-edit', '-q', head)
    return git(root, 'rev-parse', 'HEAD')


class Phase0Tests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix='prism-hg1-test-')
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.root = self.folder / 'chip'
        initialize(self.root, 'mock', PIN, MODELS)
        git(self.root, 'config', '--local', 'user.name', 'Local fixture')
        git(self.root, 'config', '--local', 'user.email', 'test@example.invalid')
        self.base = commit(self.root, 'fresh')
        self.archive = self.folder / 'submission.json'
        self.answer = analysis(review_project(self.root, HG1, 1)['facts'])
        self.archive.write_bytes(canonical(self.answer))
        self.pin = digest(self.answer)

    def prepare(self):
        return hg1_request(self.root, self.base, 1, PIN, self.archive, self.pin, branch=True)

    def test_cli_exact_request_and_test_merge_cannot_unlock_or_grant_authority(self):
        args = ['hg1-request', '--root', str(self.root), '--mode', 'mock', '--base', self.base,
                '--ci-sha', PIN, '--epoch', '1', '--submission', str(self.archive), '--sha256', self.pin, '--json']
        refs = git(self.root, 'show-ref')
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(main(args), 0)
        preview = json.loads(out.getvalue())
        self.assertIsNone(preview['head_sha'])
        self.assertEqual(git(self.root, 'show-ref'), refs)
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(main(args + ['--branch']), 0)
        request = json.loads(out.getvalue())
        self.assertEqual(request['request'], preview['request'])
        self.assertEqual(git(self.root, 'rev-parse', 'HEAD'), self.base)
        with self.assertRaises(ValueError):
            self.prepare()
        head = request['head_sha']
        self.assertEqual(git(self.root, 'diff', '--name-only', self.base, head), 'governance/hg1-001.json')
        merged = merge(self.root, head)
        body = (self.root / request['path']).read_bytes()
        self.assertEqual(body, canonical(request['request']))
        self.assertNotIn('低電力化'.encode(), body)
        result = gate_ci(self.root, self.base, head, merged, mode='mock')
        self.assertEqual((result['result'], result['node']), ('Pass', HG1))
        self.assertEqual(result['base_facts_sha256'], self.answer['facts_sha256'])
        self.assertNotEqual(result['base_facts_sha256'], result['merge_facts_sha256'])
        self.assertEqual(result['submission_sha256'], self.pin)
        self.assertFalse(any(result[k] for k in ('review_authenticated', 'can_freeze', 'can_checkpoint', 'can_promote')))
        self.assertEqual(json.loads((self.root / HISTORY).read_bytes())['records'], {})
        with self.assertRaisesRegex(ValueError, 'blocked'):
            gate_check(self.root, merged, 'W_frontend')

    def test_veto_tampering_stale_review_and_changed_checkout_never_create_ref(self):
        prior = git(self.root, 'show-ref')
        self.archive.write_bytes(canonical(self.answer)+b' ')
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            self.prepare()
        self.answer['audit']['verdict'] = 'VETO'
        self.archive.write_bytes(canonical(self.answer))
        self.pin = digest(self.answer)
        with self.assertRaisesRegex(ValueError, 'vetoed'):
            self.prepare()
        (self.root / FRONT).write_bytes(canonical(design(18)))
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(git(self.root, 'show-ref'), prior)
        self.base = commit(self.root, 'changed design')
        with self.assertRaisesRegex(ValueError, 'changed review snapshot'):
            self.prepare()

    def test_request_cannot_smuggle_an_approval_contract_rewrite_or_extra_dut(self):
        request = self.prepare()
        for mode in ('approve', 'contracts', 'dut', 'epoch'):
            with self.subTest(mode=mode):
                git(self.root, 'switch', '--detach', '-q', self.base)
                data = deepcopy(request['request'])
                if mode == 'approve':
                    data['approved'] = True
                elif mode == 'contracts':
                    data['contract_sha256'] = 'f'*64
                elif mode == 'dut':
                    (self.root / FRONT).write_bytes(canonical(design(21)))
                path = request['path'] if mode != 'epoch' else 'governance/hg1-002.json'
                (self.root / path).write_bytes(canonical(data))
                head = commit(self.root, 'untrusted request')
                git(self.root, 'switch', '--detach', '-q', self.base)
                with self.assertRaises(ValueError):
                    gate_ci(self.root, self.base, head, merge(self.root, head), mode='mock')

    def test_verified_observation_binds_external_review_and_only_a_reject_draft(self):
        head = self.prepare()['head_sha']
        merged = merge(self.root, head)
        result = gate_ci(self.root, self.base, head, merged, mode='mock')
        git(self.root, 'config', '--local', 'remote.origin.url', f'https://github.com/{REPO}.git')
        pins = dict(IDENTITY, mode='mock', engine=self.folder, submission=self.archive, sha256_pin=self.pin)
        review = reviewed_submission(self.root, self.base, 1, PIN, self.archive, self.pin)
        with (patch('prism_runtime.release.identity') as identity, patch('prism_runtime.release.locked'),
              patch('prism_runtime.release.workflow') as workflow, fake_api(responses(result))):
            report = verify_external(self.root, self.base, head, merged, **pins)
            identity.assert_called_once_with(self.root, self.folder, ENGINE)
            workflow.assert_called_once_with(self.folder, ENGINE, PIN)
            self.assertEqual(report['status'], 'matched')
            self.assertFalse(any(v for k, v in report.items() if k.startswith('can_')))
            self.assertIsNone(report['hg1']['human_decision'])
            draft = {'decision': 'Reject', 'subject_sha256': report['hg1']['subject_sha256'],
                     'Reject理由': '余裕不足', '追加制約': '電流', '方針ヒント': '負荷を再確認'}
            path = self.folder / 'draft.json'
            path.write_bytes(canonical(draft))
            again = verify_external(self.root, self.base, head, merged, feedback=path, **pins)
            self.assertIsNone(again['hg1']['human_decision'])
            self.assertEqual(again['hg1']['feedback']['replan'], '[Reject理由] 余裕不足\n[追加制約] 電流\n[方針ヒント] 負荷を再確認')
            changed = deepcopy(self.answer)
            changed['narrative']['decision'] = '別案'
            self.archive.write_bytes(canonical(changed))
            with self.assertRaisesRegex(ValueError, 'different HG1 submission'):
                verify_external(self.root, self.base, head, merged, **dict(pins, sha256_pin=digest(changed)))
        for changes in ({'decision': 'Approve'}, {'subject_sha256': 'f'*64}, {'追加制約': ''},
                        {'方針ヒント': '[Reject理由] spoof'}, {'approved': True}):
            with self.assertRaises(ValueError):
                hg1_dossier(result, subject(result), review, {**draft, **changes})
        with self.assertRaises(ValueError):
            hg1_dossier(result, dict(subject(result), attempt=3), review, draft)


class ActionsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix='prism-actions-test-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'chip'
        base = create_chip(self.root, ci_sha=PIN)
        (self.root / FRONT).write_bytes(canonical(design(20)))
        head = commit(self.root, 'Work candidate')
        git(self.root, 'switch', '-q', '--detach', base)
        self.refs = (base, head, merge(self.root, head))
        self.result = gate_ci(self.root, *self.refs, mode='mock')
        git(self.root, 'config', '--local', 'remote.origin.url', f'https://github.com/{REPO}.git')
        self.api = responses(self.result)

    def test_runner_emits_one_exact_digest_only_on_matching_pass(self):
        file = self.root.parent / 'output'
        file.touch()
        env = dict(GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/7/merge', GITHUB_SHA=self.refs[2],
                   GITHUB_REPOSITORY=REPO, GITHUB_REPOSITORY_ID='123', GITHUB_RUN_ID='42', GITHUB_RUN_ATTEMPT='2',
                   PRISM_ENGINE_SHA=ENGINE, GITHUB_OUTPUT=str(file))
        with patch.dict('os.environ', env):
            write_runner_digest(self.root, self.result)
            with self.assertRaises(ValueError):
                write_runner_digest(self.root, dict(self.result, result='Fail'))
        for k, v in [('GITHUB_REF', 'refs/heads/main'), ('GITHUB_SHA', self.refs[1]),
                     ('GITHUB_OUTPUT', str(self.root / HISTORY)), ('GITHUB_RUN_ATTEMPT', '0')]:
            with patch.dict('os.environ', {**env, k: v}), self.assertRaises(ValueError):
                write_runner_digest(self.root, self.result)
        self.assertEqual(file.read_text(), 'subject='+digest(subject(self.result))+'\n')
        with fake_api(self.api):
            self.assertEqual(observe(self.root, self.result, **IDENTITY), subject(self.result))

    def test_wrong_identity_stale_attempt_fake_job_and_pin_mismatches_block(self):
        run = 'actions/runs/42'
        jobs = run+'/attempts/2/jobs?per_page=100'
        listing = next(k for k in self.api if '/runs?' in k)
        for path, mutate in [('', lambda x: x.update(private=False)), ('', lambda x: x.update(id=234)),
                ('pulls/7', lambda x: x.update(mergeable=None)), ('pulls/7', lambda x: x.update(merged=True)),
                ('pulls/7', lambda x: x['head']['repo'].update(id=900)),
                ('git/ref/pull/7/merge', lambda x: x['object'].update(sha='f'*40)),
                ('actions/workflows/prism-ci.yml', lambda x: x.update(state='disabled_manually')),
                ('actions/workflows/prism-ci.yml', lambda x: x.update(id=98)),
                (listing, lambda x: x.update(total_count=500)), (listing, lambda x: x['workflow_runs'][1].update(status='queued')),
                (listing, lambda x: x['workflow_runs'][1].update(conclusion='failure')),
                (run, lambda x: x.update(path='fake.yml')), (run, lambda x: x.update(run_attempt=3)),
                (run, lambda x: x.update(pull_requests=[])), (run, lambda x: x['pull_requests'][0]['base'].update(sha='b'*40)),
                (run, lambda x: x.update(referenced_workflows=[])), (run, lambda x: x['referenced_workflows'][0].update(sha='f'*40)),
                (jobs, lambda x: x['jobs'][0].update(conclusion='skipped')), (jobs, lambda x: x['jobs'][1].update(run_attempt=1)),
                (jobs, lambda x: x['jobs'][1].update(name='governance / PRISM receipt '+'e'*64)),
                (jobs, lambda x: x['jobs'].pop()), (jobs, lambda x: x['jobs'][0].update(id=2))]:
            table = deepcopy(self.api)
            mutate(table[path])
            with self.subTest(path=path), fake_api(table), self.assertRaises(ValueError):
                observe(self.root, self.result, **IDENTITY)
        for params in (dict(engine_sha='f'*40), dict(ci_sha='e'*40), dict(repo_id=True)):
            with fake_api(self.api), self.assertRaises(ValueError):
                observe(self.root, self.result, **{**IDENTITY, **params})
        with fake_api(self.api), self.assertRaises(ValueError):
            observe(self.root, dict(self.result, evidence_sha256='3'*64), **IDENTITY)

    def test_recheck_catches_pr_movement_and_new_attempt(self):
        def move(key, data, n):
            if key == 'pulls/7' and n == 2:
                data['head']['sha'] = 'b'*40

        def restart(key, data, n):
            if '/runs?' in key and n == 2:
                data['workflow_runs'][1].update(status='in_progress', run_attempt=3)

        for mutate in (move, restart):
            with fake_api(self.api, mutate), self.assertRaisesRegex(ValueError, 'external CI not established'):
                observe(self.root, self.result, **IDENTITY)
        with patch('prism_runtime.github._api') as api, self.assertRaisesRegex(ValueError, 'dedicated Mock'):
            observe(self.root, self.result, **dict(IDENTITY, repo=REPOSITORY))
        api.assert_not_called()
