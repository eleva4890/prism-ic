"""Offline admission, inventory and VM boundary checks. No registration or chip access."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from assemble import REPO

sys.path.insert(0, str(REPO/'packages/prism-cli'))
import hg2_request as prepare  # noqa: E402
import hg2_runner as vm  # noqa: E402
from hg2_guest import execute  # noqa: E402
from prism_core.canonical import canonical, digest  # noqa: E402
from prism_runtime.documents import file_hashes, publish  # noqa: E402


HEAD = '2'*40
RUN = 43
RUNNER = 87


def fixture():
    policy, origin, ci = vm.policy, vm.origin, vm.ci
    owner = {'id': vm.OWNER_ID, 'type': 'User', 'login': 'eleva4890'}
    repo = {'id': vm.REPO_ID, 'full_name': policy.REPO, 'owner': owner, 'permissions': {'admin': True},
            'private': True, 'visibility': 'private', 'archived': False, 'fork': False, 'default_branch': 'main'}
    data = {k: k.encode() for k in policy.SOURCES}
    data['design.json'] = canonical({'schema': 'prism.dac-design/v1', 'work': 'W_dac', 'driver_n_um': 4})
    pins = {'repo': policy.ARTIFACT, 'head': '1'*40, 'run': 42, 'license_sha256': 'a'*64,
            'artifact_sha256': file_hashes(data)['submission.zip']}
    request = {'schema': policy.REQUEST, 'checks_sha256': policy.checks_sha256(), 'repo': policy.REPO,
               'repo_id': vm.REPO_ID, 'head': HEAD,
               'engine_sha': vm.ENGINE, 'ci_sha': vm.CI, 'artifact_repo_id': vm.ARTIFACT_ID, 'artifact_run': 42,
               'pins': pins, 'files': file_hashes(data), 'reference_sha256': 'b'*64}
    body = vm.hg2_ci.caller(vm.CI, rehearsal=True)
    blob = origin.git_object('blob', body)
    rows = [{'type': 'blob', 'mode': '100644', 'path': ci.CALLER, 'size': len(body), 'sha': blob}]
    root = origin.git_object('tree', b'100644 prism-hg2.yml\0'+bytes.fromhex(blob))
    for folder, name in (('.github/workflows', 'workflows'), ('.github', '.github')):
        rows.append({'type': 'tree', 'mode': '040000', 'path': folder, 'sha': root})
        root = origin.git_object('tree', b'40000 '+name.encode()+b'\0'+bytes.fromhex(root))
    run = {'id': RUN, 'head_sha': HEAD, 'head_branch': 'main', 'path': ci.CALLER, 'run_number': 1, 'run_attempt': 1,
           'event': 'workflow_dispatch', 'workflow_id': vm.WORKFLOW, 'status': 'queued', 'conclusion': None,
           'actor': owner, 'triggering_actor': owner, 'repository': repo, 'head_repository': repo,
           'referenced_workflows': [{'sha': vm.CI, 'path': vm.hg2_ci.reusable(vm.CI)}]}
    job = {'id': 73, 'name': ci.MEASURE, 'labels': ['self-hosted', ci.RUNNER], 'head_sha': HEAD, 'run_id': RUN,
           'run_attempt': 1, 'status': 'queued', 'runner_id': None}
    api = {'': repo, '/collaborators': [owner], '/keys': [], '/tags': [], '/pulls': [],
           '/actions/variables': {'total_count': 0}, '/actions/secrets': {'total_count': 0},
           '/branches': [{'name': 'main', 'commit': {'sha': HEAD}}],
           '/actions/workflows': {'total_count': 1, 'workflows': [
               {'id': vm.WORKFLOW, 'path': ci.CALLER, 'state': 'active'}]},
           '/git/commits/'+HEAD: {'sha': HEAD, 'tree': {'sha': root}},
           '/git/trees/'+root+'?recursive=1': {'sha': root, 'truncated': False, 'tree': rows},
           '/actions/runs?per_page=100': {'total_count': 1, 'workflow_runs': [deepcopy(run)]},
           '/actions/runs/43': run, '/actions/runs/43/attempts/1/jobs?per_page=100': {'total_count': 1, 'jobs': [job]}}
    return request, data, api


class HG2RunnerTests(unittest.TestCase):
    def test_admission_is_limited_to_the_exact_first_dispatch(self):
        request, _, api = fixture()
        self.assertEqual(vm.queued(api.__getitem__, request, RUN), 73)
        detail = '/actions/runs/43'
        jobs = detail+'/attempts/1/jobs?per_page=100'
        tree = next(k for k in api if k.startswith('/git/trees/'))
        for path, change in [
                (('',), {'visibility': 'public'}), (('',), {'id': 1504426213}),
                (('/actions/secrets',), {'total_count': 1}), (('/actions/variables',), {'total_count': 1}),
                ((tree,), {'truncated': True}), ((tree, 'tree', 0), {'sha': 'b'*40}),
                ((detail,), {'run_attempt': 2}), ((detail,), {'status': 'in_progress'}),
                ((detail, 'referenced_workflows', 0), {'sha': 'a'*40}),
                ((detail, 'actor'), {'id': 55}), ((detail,), {'event': 'pull_request'}),
                ((jobs,), {'total_count': 2}), ((jobs, 'jobs', 0), {'labels': [vm.ci.RUNNER]}),
                ((jobs, 'jobs', 0), {'runner_id': 5}), ((jobs, 'jobs', 0), {'head_sha': 'f'*40})]:
            with self.subTest(path=path, change=change), self.assertRaises(ValueError):
                bad = deepcopy(api)
                node = bad
                for key in path:
                    node = node[key]
                node.update(change)
                vm.queued(bad.__getitem__, request, RUN)
        for change in ({'artifact_repo_id': 123}, {'repo_id': 456}, {'engine_sha': 'd'*40}, {'ci_sha': 'e'*40}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                vm.queued(api.__getitem__, {**request, **change}, RUN)
        with self.assertRaises(ValueError):
            vm.queued(api.__getitem__, request, request['artifact_run'])

    def test_guest_modes_and_immutable_disks(self):
        device = SimpleNamespace(st_mode=stat.S_IFCHR, st_gid=42)
        with patch.object(Path, 'lstat', return_value=device):
            cmd = vm.command(Path('/sealed'), 'sha256:'+'1'*64, 'test', hg2=True)
            with self.assertRaises(ValueError):
                vm.command(Path('/sealed'), 'sha256:'+'1'*64, 'test', chip=True, hg2=True)
        self.assertIn('prism_hg2', cmd[cmd.index('-append')+1])
        self.assertIn('--network=none', cmd)
        self.assertNotIn('qualification.sqfs', str(cmd))
        self.assertNotIn('prism_stage0', str(cmd))
        self.assertEqual([arg for arg in cmd if arg.startswith('file=')],
                         [f'file=/vm/{name},format=raw,if=virtio,readonly=on' for name in vm.HG2_FILES[1:]])
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            files = {k: k.encode() for k in vm.STATIC}
            for k, raw in files.items():
                (base/k).write_bytes(raw)
            doc = {'engine_sha': vm.ENGINE, 'ci_sha': vm.CI, 'images': file_hashes(files),
                   'qemu': 'sha256:'+'4'*64, 'proxy': 'sha256:'+'8'*64}
            path = base/'profile.json'
            path.write_bytes(canonical(doc))
            self.assertEqual(vm.profile(path, digest(doc)), doc)
            with self.assertRaises(ValueError):
                vm.profile(path, 'd'*64)
            (base/'hg2.sqfs').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                vm.profile(path, digest(doc))

    def test_offline_result_cannot_be_reused_for_another_grant(self):
        request, _, _ = fixture()
        # Exercise only the console transport. The issuer itself is tested by test_dac_rehearsal.
        def suffix(checksum, runner):
            name = vm.ci.receipt(digest(request), checksum, RUN, 1, runner, rehearsal=True)
            return name.removeprefix(vm.ci.PREFIX)

        proof = suffix(digest('transport'), RUNNER)
        pin = sha256(('proof='+proof+'\n').encode()).hexdigest()
        lines = ['2.339.1', 'PRISM_GUEST_EXIT=0', 'PRISM_HG2_OFFLINE='+pin]
        self.assertEqual(vm.offline_result(lines, proof), pin)
        for bad in (lines[:-1], lines+lines, lines+['PRISM_EGRESS_OK'], lines+['PRISM_LISTENER_EXIT']):
            with self.assertRaises(ValueError):
                vm.offline_result(bad, proof)
        for other in (suffix(digest('transport'), RUNNER+1), suffix(digest('other'), RUNNER)):
            with self.assertRaises(ValueError):
                vm.offline_result(lines, other)

    def test_hooks_require_dispatch_input_attempt_and_exact_runner(self):
        request, data, _ = fixture()
        pin = digest(request)
        grant = {'run': RUN, 'runner_id': RUNNER, 'request_sha256': pin, 'attempt': 1}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            publish(root/'input', {**vm.job.request_files(request, data), 'authorization.json': canonical(grant)})
            event = root/'event'
            event.write_bytes(canonical({'inputs': {'request_sha256': pin}, 'repository': {'private': True}}))
            context = {'HOME': tmp, 'GITHUB_EVENT_PATH': str(event), 'GITHUB_REPOSITORY': vm.policy.REPO,
                       'GITHUB_REPOSITORY_ID': str(vm.REPO_ID), 'GITHUB_ACTIONS': 'true', 'GITHUB_SHA': HEAD,
                       'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_RUN_ID': str(RUN),
                       'GITHUB_REF': 'refs/heads/main', 'GITHUB_ACTOR': 'eleva4890', 'RUNNER_NAME': 'prism-hg2-43',
                       'RUNNER_TEMP': tmp}
            with patch.object(vm.job, 'BASE', root), patch.object(Path, 'is_block_device', return_value=True), \
                    patch.dict('os.environ', context, clear=True), \
                    patch('hg2_guest.shutil.disk_usage', return_value=SimpleNamespace(free=512*1024**2)):
                for name in ('GITHUB_REPOSITORY_ID', 'GITHUB_SHA', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'RUNNER_NAME'):
                    with patch.dict('os.environ', {name: 'different'}), self.assertRaises(ValueError):
                        execute('hg2-start.sh')
                with self.assertRaises(ValueError):
                    execute('offline')
                execute('hg2-start.sh')
                with self.assertRaises(FileExistsError):
                    execute('hg2-start.sh')
                execute('hg2-complete.sh')
                log = ('PRISM_EGRESS_OK\nPRISM_LISTENER_START\nPRISM_LISTENER_EXIT\nPRISM_GUEST_EXIT=0\n'
                       f'PRISM_VM_RESULT run={RUN} manifest={pin} free_mib=512')
                self.assertEqual((root/'hg2-result').read_text(), f'{RUN} {pin} 512\n')
                vm.guest_result(log, RUN, pin)
                for bad in (log.replace('512', '511'), log+log, log.replace(pin, 'a'*64)):
                    with self.assertRaises(ValueError):
                        vm.guest_result(bad, RUN, pin)
                event.write_bytes(canonical({'inputs': {'request_sha256': 'f'*64}, 'repository': {'private': True}}))
                with self.assertRaises(ValueError):
                    execute('hg2-start.sh')

    def test_bounded_artifact_never_accepts_large_or_wrong_zip(self):
        for raw, limit, expected in [(b'zip', 3, b'zip'), (b'ab', 3, b'ab'), (b'abcd', 3, None)]:
            reader, writer = os.pipe()
            with os.fdopen(reader, 'rb') as pipe:
                os.write(writer, raw)
                os.close(writer)
                if expected is None:
                    with self.assertRaises(ValueError):
                        prepare._bounded(pipe, limit)
                else:
                    self.assertEqual(prepare._bounded(pipe, limit), expected)
        repo = vm.policy.ARTIFACT
        item = {'id': 91, 'name': 'tt_submission', 'size_in_bytes': 3, 'expired': False,
                'digest': 'sha256:'+sha256(b'zip').hexdigest()}
        detail = {**item, 'workflow_run': {'id': 42, 'repository_id': vm.ARTIFACT_ID,
                                         'head_repository_id': vm.ARTIFACT_ID, 'head_sha': HEAD, 'head_branch': 'main'}}
        replies = {'actions/runs/42/artifacts?per_page=100': {'total_count': 1, 'artifacts': [item]},
                   'actions/artifacts/91': detail}
        with patch.object(prepare.github, 'require_target', return_value={'id': vm.ARTIFACT_ID}), \
                patch.object(prepare.github, 'get', side_effect=lambda name, key: replies[key]), \
                patch.object(prepare.sp, 'Popen') as spawn, patch.object(prepare, '_bounded') as receive:
            proc = spawn.return_value.__enter__.return_value
            proc.wait.return_value = 0
            receive.return_value = b'zip'
            self.assertEqual(prepare.download(HEAD, 42), b'zip')
            self.assertEqual(spawn.call_args.args[0][-1], f'repos/{repo}/actions/artifacts/91/zip')
            for changed in (b'Zip', b'zi'):
                receive.return_value = changed
                with self.assertRaises(ValueError):
                    prepare.download(HEAD, 42)
            for bad in ({'expired': True}, {'size_in_bytes': 99}, {'digest': 'sha256:'+'1'*64}):
                with patch.dict(detail, bad), self.assertRaises(ValueError):
                    prepare.download(HEAD, 42)
            self.assertEqual(spawn.call_count, 3)

    def test_admission_stops_before_registration_on_replacement_or_qualification_failure(self):
        request, data, api = fixture()
        with patch.object(vm, 'qualify') as qualify, patch.object(vm.job, '_inputs', return_value=(request, data)), \
                patch.object(vm, 'one_runner') as register:
            qualify.side_effect = ValueError('measurement failed')
            args = (api.__getitem__, [], 'repos/'+vm.policy.REPO, None, {}, None, digest(request), None, None, RUN)
            with self.assertRaisesRegex(ValueError, 'measurement failed'):
                vm.supply(*args)
            qualify.side_effect = lambda *a, **kw: api['/actions/runs/43'].update(run_attempt=2)
            with self.assertRaises(ValueError):
                vm.supply(*args)
            register.assert_not_called()

    def test_jit_requests_all_labels_and_rejects_an_incomplete_registration(self):
        runner = {'name': 'prism-hg2-43', 'id': RUNNER, 'status': 'offline', 'busy': False}
        for actual in ([vm.ci.RUNNER], ['self-hosted'], [vm.ci.RUNNER, 'self-hosted']):
            item = {**runner, 'labels': [{'name': k} for k in actual]}
            empty = {'total_count': 0, 'runners': []}
            api = Mock(side_effect=[empty, {'total_count': 1, 'runners': [item]}, empty, empty])
            with patch('jit.sp.Popen') as spawn:
                proc = spawn.return_value.__enter__.return_value
                proc.wait.return_value = 0
                proc.poll.return_value = 0
                gate = vm.one_runner(api, ['gh', 'api'], 'repos/'+vm.policy.REPO, runner['name'], *vm.LABELS)
                if len(actual) == 2:
                    with gate as (identifier, config):
                        self.assertEqual(identifier, RUNNER)
                        self.assertIs(config, proc.stdout)
                else:
                    with self.assertRaisesRegex(ValueError, 'labels'), gate:
                        self.fail('missing label should prevent boot')
                flags = [a for a in spawn.call_args.args[0] if a.startswith('labels[]=')]
                self.assertEqual(flags, ['labels[]=self-hosted', 'labels[]='+vm.ci.RUNNER])
