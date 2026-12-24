"""Offline unit tests: no registration, API, secrets, container daemon, KVM or PDK."""
from copy import deepcopy
import io
import ipaddress
import json
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import yaml

import assemble
import jit
from network import connect
import offline

RUN = 97
LABEL = 'prism-dac-qa-97'
SHA = 'e'*64


def fixture():
    owner = {'id': jit.OWNER_ID, 'type': 'User'}
    repo = {'id': jit.REPO_ID, 'full_name': jit.REPO, 'private': True, 'fork': False, 'archived': False,
            'owner': owner, 'permissions': {'admin': True}, 'default_branch': 'main'}
    run = {'repository': repo, 'id': RUN, 'actor': owner, 'triggering_actor': owner, 'workflow_id': jit.WORKFLOW,
           'path': jit.FILE, 'head_branch': 'main', 'head_sha': jit.REVISION, 'event': 'workflow_dispatch',
           'run_attempt': 1, 'status': 'queued'}
    job = {'name': 'qualify', 'id': 53, 'run_id': RUN, 'head_sha': jit.REVISION,
           'labels': [LABEL], 'runner_id': None, 'status': 'queued'}
    return {'': repo, '/collaborators': [owner], '/tags': [], '/keys': [], '/pulls': [],
            '/actions/secrets': {'total_count': 0}, '/actions/variables': {'total_count': 0},
            '/branches': [{'name': 'main', 'commit': {'sha': jit.REVISION}}],
            '/git/trees/'+jit.REVISION+'?recursive=1': {'truncated': False, 'tree': [
                {'path': jit.FILE, 'type': 'blob', 'mode': '100644', 'sha': jit.BLOB}]},
            '/actions/workflows': {'workflows': [{'id': jit.WORKFLOW, 'path': jit.FILE, 'state': 'active'}]},
            '/actions/runs?per_page=100': {'total_count': 1, 'workflow_runs': [run]},
            f'/actions/runs/{RUN}': run, f'/actions/runs/{RUN}/attempts/1/jobs': {'jobs': [job]}}


class RunnerTests(unittest.TestCase):
    def test_qualification_counts_only_real_parents(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            assemble.git(root, 'init', '-q', '--template=')
            for name, value in [('user.name', 'Fixture'), ('user.email', 'test@example.invalid')]:
                assemble.git(root, 'config', '--local', name, value)
            for msg in ('base', 'head'):
                assemble.git(root, '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                             'commit', '--allow-empty', '-qm', msg)
            head = assemble.git(root, 'rev-parse', 'HEAD')
            info = root/'.git/info'
            info.mkdir(exist_ok=True)
            (info/'grafts').write_bytes(head)
            self.assertEqual(len(assemble.git(root, 'rev-list', 'HEAD').split()), 2)
            self.assertEqual(len(assemble.git(root, 'rev-list', '--parents', '-1', 'HEAD').split()), 2)

    def test_dispatch_only_and_no_checkout(self):
        workflow = yaml.safe_load((jit.HERE/'qualify.yml').read_bytes())
        self.assertEqual(workflow[True], 'workflow_dispatch')
        self.assertEqual(workflow['permissions'], {})
        job, = workflow['jobs'].values()
        self.assertEqual(job['runs-on'], 'prism-dac-qa-${{ github.run_id }}')
        step, = job['steps']
        self.assertNotIn('uses', step)
        self.assertNotIn('secrets', str(workflow))
        for script in jit.HERE.glob('guest-*'):
            subprocess.run(['bash', '--noprofile', '--norc', '-n', script], check=True)

    def test_operator_only_reads_identity_policy_and_selected_repository(self):
        with patch.object(jit.sp, 'check_output', return_value=b'0') as gh, self.assertRaises(ValueError):
            jit.operator_api('gh', 'example/stage0')
        self.assertEqual(gh.call_count, 1)
        replies = [str(jit.OWNER_ID).encode(), b'["one.example"]', b'{"id": 9}']
        with patch.object(jit.sp, 'check_output', side_effect=replies) as gh, patch.object(jit, 'results_domains') as policy:
            api, prefix, base = jit.operator_api('gh', 'example/stage0')
            self.assertEqual(api('/actions'), {'id': 9})
            policy.assert_called_once_with(['one.example'])
            self.assertEqual(base, 'repos/example/stage0')
            self.assertEqual(gh.call_args.args[0], [*prefix, '--method', 'GET', base+'/actions'])
            self.assertTrue(all('GET' in call.args[0] for call in gh.call_args_list))

    def test_only_owner_and_single_immutable_workflow(self):
        api = fixture()
        jit.target(api.__getitem__)
        for key, value in [('', dict(api[''], private=False)), ('/keys', [{}]), ('/tags', [{}]),
                           ('/actions/secrets', {'total_count': 1}), ('/collaborators', [{'id': 42}]),
                           ('/branches', [{'name': 'main', 'commit': {'sha': '0'*40}}]),
                           ('/git/trees/'+jit.REVISION+'?recursive=1', {'truncated': True, 'tree': []})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                jit.target({**api, key: value}.__getitem__)

    def test_queue_is_run_specific_and_first_attempt_only(self):
        api = fixture()
        self.assertEqual(jit.queued(api.__getitem__, RUN), (53, LABEL))
        for change in [{'head_sha': 'f'*40}, {'run_attempt': 2}, {'status': 'completed'},
                       {'triggering_actor': {'id': 333}}, {'event': 'pull_request'}]:
            other = deepcopy(api)
            other[f'/actions/runs/{RUN}'].update(change)
            with self.assertRaises(ValueError):
                jit.queued(other.__getitem__, RUN)
        api[f'/actions/runs/{RUN}/attempts/1/jobs']['jobs'][0]['labels'] = ['prism-undine-ephemeral-v1']
        with self.assertRaises(ValueError):
            jit.queued(api.__getitem__, RUN)

    def test_success_requires_known_job_and_runner(self):
        api = fixture()
        api[f'/actions/runs/{RUN}'].update(status='completed', conclusion='success')
        job, = api[f'/actions/runs/{RUN}/attempts/1/jobs']['jobs']
        job.update(status='completed', conclusion='success', runner_id=9, runner_name=LABEL,
                   started_at='start', completed_at='end', html_url='test',
                   steps=[{'name': 'Verify sealed DAC fixture (no chip PR or approval)', 'conclusion': 'success'}])
        self.assertFalse(jit.completed(api.__getitem__, RUN, 53, LABEL, 9)['chip_external_ci'])
        for job_id, runner in [(53, 8), (54, 9)]:
            with self.assertRaises(ValueError):
                jit.completed(api.__getitem__, RUN, job_id, LABEL, runner)

    def test_no_shell_output_or_extraction_and_matching_local_digest(self):
        marker = f'2026-01-01T01:00:00Z PRISM_DAC_QA_ONLY Pass manifest={SHA} free_mib=1536\r\n'
        serial = ('PRISM_EGRESS_OK\nPRISM_LISTENER_START\nPRISM_LISTENER_EXIT\nPRISM_GUEST_EXIT=0\n'
                  f'PRISM_VM_RESULT run={RUN} manifest={SHA} free_mib=1536\n')
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as z:
            z.writestr('qualify/2_Verify.txt', marker)
            z.writestr('0_qualify.txt', '\x1b[0m\n'+marker)
        log = jit.job_log(archive.getvalue()).decode()
        self.assertEqual(jit.confirm_log(log, serial, RUN)['measurement_manifest_sha256'], SHA)
        for bad in ['', marker*2, marker.replace(SHA, 'a'*64), marker.replace('1536', '123')]:
            with self.assertRaises(ValueError):
                jit.confirm_log(bad, serial, RUN)
        with self.assertRaises(ValueError):
            jit.confirm_log(log, serial, RUN+1)

    def test_denied_routes_and_disappearing_results_domain(self):
        domains = {f'productionresultssa{i}.blob.core.windows.net' for i in range(200)}
        jit.results_domains(domains)
        with self.assertRaises(ValueError):
            jit.results_domains(domains-{'productionresultssa0.blob.core.windows.net'})
        with patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFCHR, st_gid=123)):
            cmd = offline.command(Path('/disks'), 'sha256:'+SHA, 'guest')
        self.assertIn('--network=none', cmd)
        self.assertIn('--cap-drop=ALL', cmd)
        self.assertNotIn('--privileged', cmd)
        self.assertTrue(all(x.endswith(',readonly') for x in cmd if x.startswith('type=bind')))
        for addr in ['127.0.0.1', '10.0.2.2', '169.254.169.254', '8.8.8.8']:
            with self.assertRaises(ValueError):
                connect(cmd, 'private', ipaddress.IPv4Address(addr))

    def test_offline_pass_grants_nothing(self):
        gate = {'schema': 'prism.undine-hg1-ci/v1', 'domain': 'undine', 'merge_sha': 'd'*40, 'result': 'Pass',
                'failures': [], 'can_checkpoint': False, 'can_promote': False, 'can_merge': False,
                'can_freeze': False, 'review_authenticated': False}
        lines = f'2.339.1\n{json.dumps(gate)}\nPRISM_OFFLINE_RECEIPT={SHA}.{SHA}\nPRISM_GUEST_EXIT=0\n'
        self.assertFalse(offline.verify(lines, 'd'*40)['external_ci'])
        work = dict(gate, schema='prism.undine-work-ci/v1', node='W_dac', work_result='Unverified',
                    level='schematic', can_tapeout=False)
        report = lines.replace(json.dumps(gate), json.dumps(work))
        self.assertFalse(offline.verify(report, 'd'*40)['external_ci'])
        with self.assertRaises(ValueError):
            offline.verify(report.replace('Unverified', 'Pass'), 'd'*40)
        with self.assertRaises(ValueError):
            offline.verify(lines.replace('false', 'true'), 'd'*40)
        with self.assertRaises(ValueError):
            offline.verify(lines, 'a'*40)
