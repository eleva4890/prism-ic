"""Synthetic GitHub responses only. Never register, contact GitHub, or create an HG1 submission."""
import base64
import hashlib
from ipaddress import IPv4Address
from pathlib import Path
import stat
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import stage0 as gate
from network import connect
from offline import command


BASE, BLOB = '1'*40, '2'*40


def setup(kind='hg1'):
    rule = {'base': BASE, 'caller_blob': BLOB, 'gate': kind, 'engine_sha': gate.ENGINE, 'ci_sha': gate.CI}
    branch = gate.branch(rule)
    path, status = gate.SCOPES[kind]
    data = b'test-only commitment'
    args = SimpleNamespace(profile_data={'admission': rule}, head='b'*40, merge='c'*40, run=17, pr=2, request_sha256=hashlib.sha256(data).hexdigest())
    owner = {'id': gate.OWNER_ID, 'type': 'User'}
    repo = {'id': gate.REPO_ID, 'full_name': gate.REPO, 'private': True, 'fork': False, 'archived': False,
            'owner': owner, 'permissions': {'admin': True}, 'default_branch': 'main'}
    branches = [{'name': k, 'commit': {'sha': v}} for k, v in [('main', BASE), (branch, args.head)]]
    pr = {'number': 2, 'state': 'open', 'merged': False, 'mergeable': True, 'merge_commit_sha': args.merge,
          'user': owner, 'commits': 1, 'changed_files': 1,
          'head': {'repo': repo, 'sha': args.head, 'ref': branch}, 'base': {'repo': repo, 'sha': BASE, 'ref': 'main'}}
    run = {'id': 17, 'workflow_id': gate.WORKFLOW, 'head_sha': args.head, 'path': gate.CALLER, 'run_attempt': 1,
           'event': 'pull_request', 'status': 'queued', 'actor': owner, 'triggering_actor': owner, 'pull_requests': [pr],
           'repository': repo, 'head_repository': repo, 'referenced_workflows': [
               {'path': 'eleva4890/prism/.github/workflows/prism-gate.yml@'+gate.CI, 'sha': gate.CI}]}
    job = {'id': 42, 'name': gate.GATE, 'run_id': 17, 'head_sha': args.head, 'labels': [gate.LABEL],
           'status': 'queued', 'runner_id': None}
    api = {'': repo, '/collaborators': [owner], '/keys': [], '/tags': [], '/actions/variables': {'total_count': 0},
           '/actions/secrets': {'total_count': 1, 'secrets': [{'name': 'PRISM_ENGINE_TOKEN'}]}, '/branches': branches,
           '/actions/workflows': {'workflows': [{'id': gate.WORKFLOW, 'path': gate.CALLER, 'state': 'active'}]},
           '/contents/'+gate.CALLER+'?ref='+BASE: {'sha': BLOB}, '/pulls': [pr], '/pulls/2': pr,
           '/pulls/2/files': [{'filename': path, 'status': status, 'sha': 'd'*40}],
           '/git/commits/'+args.head: {'sha': args.head, 'parents': [{'sha': BASE}], 'tree': {'sha': 'e'*40}},
           '/git/commits/'+args.merge: {'sha': args.merge, 'tree': {'sha': 'e'*40},
                                       'parents': [{'sha': BASE}, {'sha': args.head}]},
           '/contents/'+path+'?ref='+args.head: {'type': 'file', 'encoding': 'base64', 'size': len(data),
                                                        'content': base64.b64encode(data).decode(), 'sha': 'd'*40},
           '/actions/runs?per_page=100': {'total_count': 1, 'workflow_runs': [run]}, '/actions/runs/17': run,
           '/actions/runs/17/attempts/1/jobs': {'jobs': [job]}}
    return args, api, pr, run, job


class Stage0AdmissionTests(TestCase):
    def test_preflight_without_secret_never_admits(self):
        args, api, *_ = setup()
        api['/actions/secrets'] = {'total_count': 0, 'secrets': []}
        self.assertFalse(gate.target(api.__getitem__, gate.policy(args.profile_data), args.head))
        with self.assertRaisesRegex(ValueError, 'missing PRISM_ENGINE_TOKEN'):
            gate.admission(api.__getitem__, args)

    def test_work_and_unqualified_gates(self):
        args, api, *_ = setup('work')
        self.assertEqual(gate.admission(api.__getitem__, args), 42)
        rule = args.profile_data['admission']
        for changes in ({'gate': 'hg2'}, {'gate': 'hg1'}, {'engine_sha': 'd'*40}, {'ci_sha': 'd'*40},
                        {'caller_blob': 'd'*40}, {'base': 'd'*40}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                args.profile_data['admission'] = {**rule, **changes}
                gate.admission(api.__getitem__, args)
        args.profile_data['admission'] = rule
        for changes in ({'status': 'added'}, {'filename': gate.REQUEST}, {'previous_filename': 'outside'}):
            args, api, *_ = setup('work')
            api['/pulls/2/files'][0].update(changes)
            with self.assertRaises(ValueError):
                gate.admission(api.__getitem__, args)

    def test_scope_and_request_pins(self):
        args, api, *_ = setup()
        self.assertEqual(gate.admission(api.__getitem__, args), 42)
        for change in ('digest', 'other', 'caller', 'parents', 'file', 'tree', 'retry', 'merge', 'runner', 'workflow'):
            args, api, pr, run, job = setup()
            if change == 'digest':
                args.request_sha256 = 'f'*64
            if change == 'other':
                api['/collaborators'].append({'id': 123})
            if change == 'caller':
                api['/contents/'+gate.CALLER+'?ref='+BASE]['sha'] = 'e'*40
            if change == 'parents':
                api['/git/commits/'+args.merge]['parents'].reverse()
            if change == 'file':
                api['/pulls/2/files'][0]['filename'] = gate.CALLER
            if change == 'tree':
                api['/git/commits/'+args.merge]['tree']['sha'] = 'f'*40
            if change == 'retry':
                run['run_attempt'] = 2
            if change == 'merge':
                pr['mergeable'] = False
            if change == 'runner':
                job['labels'] = ['prism-dac-qa-17']
            if change == 'workflow':
                run['referenced_workflows'][0]['sha'] = '0'*40
            with self.subTest(change=change), self.assertRaises(ValueError):
                gate.admission(api.__getitem__, args)

    def test_gate_runner_must_match_its_own_measurement(self):
        args, api, _, run, job = setup()
        run.update(status='completed', conclusion='success')
        job.update(status='completed', runner_name='prism-stage0-17', runner_id=13, conclusion='success')
        local = 'a'*64
        args.output = SimpleNamespace(read_text=lambda: f'PRISM_VM_RESULT run=17 manifest={local} free_mib=750\n')
        receipt = {'id': 43, 'run_id': 17, 'conclusion': 'success',
                   'name': 'governance / PRISM receipt '+'b'*64+'.'+local}
        api['/actions/runs/17/attempts/1/jobs']['jobs'].append(receipt)
        api['/actions/runners'] = api['/actions/runs/17/artifacts'] = {'total_count': 0}
        result = gate.execution(api.__getitem__, args, 42, 13, 'prism-stage0-17')
        self.assertTrue(result['requires_ci_verify'])
        self.assertFalse(result['can_checkpoint'] or result['can_freeze'])
        receipt['name'] = receipt['name'].replace(local, 'c'*64)
        with self.assertRaisesRegex(ValueError, 'different measurement'):
            gate.execution(api.__getitem__, args, 42, 13, 'prism-stage0-17')

    def test_chip_command_never_attaches_the_qualification_bundle(self):
        with patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFCHR, st_gid=123)):
            cmd = command(Path('/disks'), 'sha256:'+'a'*64, 'chip', chip=True)
        vm = connect(cmd, 'private', IPv4Address('172.19.0.2'))
        self.assertNotIn('qualification.sqfs', ' '.join(vm))
        self.assertEqual(vm.count('-drive'), 2)
        self.assertNotIn('docker.sock', ' '.join(vm))
