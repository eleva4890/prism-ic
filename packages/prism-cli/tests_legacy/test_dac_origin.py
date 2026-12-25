"""Reference publication boundary. Real local Git objects with test-only REST responses."""
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.undine import dac
from prism_core.canonical import canonical, digest
from prism_core.dac_submission import ACTION, ACTION_PDK, TOOLS, profile, source_paths, stream_facts, submission_paths
from prism_core.tt_origin import WORKFLOW
from prism_runtime import github, tt_origin
from prism_runtime.cli import main
from prism_runtime.documents import parse_json
from prism_runtime.scaffold import OWNER
from prism_runtime.tt_archive import members, pack, reference, submission
from prism_runtime.tt_inspect import Toolchain, recheck_submission
from prism_runtime.undine_phase0 import inputs


def checksum(data):
    return sha256(data).hexdigest()


class OriginTests(unittest.TestCase):
    def invoke(self, command, *args, out='check', ok=True):
        buf = StringIO()
        dest = self.root/out
        argv = [command, '--reference', self.reference, '--reference-sha256', self.ref_sha,
                '--output', dest, '--json', *args]
        with redirect_stdout(buf):
            code = main(list(map(str, argv)))
        self.assertEqual(code, 0 if ok else 2, buf.getvalue())
        result = parse_json(buf.getvalue().encode())
        self.assertIs(result['can_promote'], False)
        if ok:
            self.assertIs(result['can_tapeout'], False)
        else:
            self.assertFalse(dest.exists())
        return result

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.repo = OWNER + '/fixture'
        protected = inputs(dac)
        self.top = profile(parse_json(protected['governance/contract.json']))
        self.data = {k: protected.get(k, k.encode()) for k in source_paths(self.top)}
        self.sources = {v: self.data[k] for k, v in source_paths(self.top).items()}
        self.reference = self.root/'reference.zip'
        self.reference.write_bytes(pack(self.data))
        self.ref_sha = checksum(self.reference.read_bytes())
        self.license = self.root/'LICENSE'
        self.license.write_bytes(b'fixture only')
        self.license_sha = checksum(self.license.read_bytes())
        self.api = self.enterContext(patch.object(github, '_api', side_effect=self.get))
        self.calls = []

    def get(self, path):
        # A POST, foreign host/repository or unanticipated endpoint fails the test.
        prefix = 'repos/' + self.repo
        self.assertTrue(path == prefix or path.startswith(prefix+'/'))
        key = path.removeprefix(prefix).lstrip('/')
        self.calls.append(key)
        if key == '' and self.calls.count('') == 3 and self.final_change:
            self.final_change()
        if key == '' and self.calls.count('') == 2 and self.change:
            self.change()
        return deepcopy(self.rest[key])

    def test_license_opt_in_and_no_implicit_publication(self):
        preview = self.invoke('tt-stage', out='preview')
        self.assertEqual(preview['missing'], ['LICENSE'])
        self.assertEqual(set(preview['exports']), {'gds.yaml'})
        self.assertFalse((self.root/'preview/sources.zip').exists())
        caller = (self.root/'preview/gds.yaml').read_text()
        self.assertEqual((caller.count(ACTION), caller.count(TOOLS)), (2, 2))
        for text in ('on: workflow_dispatch', 'contents: read', 'persist-credentials: false', 'needs: gds'):
            self.assertIn(text, caller)
        for text in ('push:', 'pull_request', 'secrets.', 'write', 'run:'):
            self.assertNotIn(text, caller)
        for args in (['--license', self.license], ['--license-sha256', self.license_sha],
                     ['--license', self.license, '--license-sha256', 'a'*64]):
            self.invoke('tt-stage', *args, ok=False)
        self.license.write_bytes(b'  ')
        self.invoke('tt-stage', '--license', self.license, '--license-sha256', checksum(b'  '), ok=False)
        self.api.assert_not_called()

    def prepare(self, *, publication=False):
        args = ['--license', self.license, '--license-sha256', self.license_sha]
        stage = self.invoke('tt-stage', *args, out='stage')
        self.assertEqual(stage['missing'], [])
        self.assertIs(stage['github_verified'], False)
        self.assertEqual(stage, self.invoke('tt-stage', *args, out='duplicate'))
        expected = {**self.data, 'LICENSE': self.license.read_bytes(), WORKFLOW: (self.root/'stage/gds.yaml').read_bytes()}
        archive = (self.root/'stage/sources.zip').read_bytes()
        self.assertEqual(members(archive, stage['exports']['sources.zip'], expected), expected)
        if publication:
            expected[WORKFLOW] = tt_origin.caller(self.top, rehearsal=False)
        root = self.root/'git'
        root.mkdir()

        def git(*argv):
            return subprocess.check_output(['git', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                                            '-c', 'core.autocrlf=false', *argv], cwd=root).decode().strip()

        git('init', '-q', '-b', 'main', '--template=')
        for path, data in expected.items():
            (root/path).parent.mkdir(parents=True, exist_ok=True)
            (root/path).write_bytes(data)
        git('add', '-A')
        git('commit', '-qm', 'temporary reference fixture')
        self.head = git('rev-parse', 'HEAD')
        root_sha = git('rev-parse', 'HEAD^{tree}')
        self.tree = {}
        for line in git('ls-tree', '-r', '-t', '-l', 'HEAD').splitlines():
            mode, kind, sha, size, name = line.split()
            self.tree[name] = {'mode': mode, 'type': kind, 'sha': sha, 'path': name}
            if kind == 'blob':
                self.tree[name]['size'] = int(size)
        url = 'https://github.com/' + self.repo
        meta = {'repo': url, 'app': 'custom_gds action', 'commit': self.head, 'workflow_url': url+'/actions/runs/42'}
        files = {**self.sources, 'tt_submission/commit_id.json': canonical(meta), 'LICENSE': self.license.read_bytes(),
                 'tt_submission/pdk.json': b'{"PDK":"sky130A"}', 'tt_submission/'+self.top+'.oas': b'test'}
        self.zip = self.root/'tt_submission.zip'
        self.zip.write_bytes(pack(files))
        self.argv = ['--repo', self.repo, '--repo-id', 123, '--run', 42, '--head', self.head,
                     '--submission', self.zip, '--license-sha256', self.license_sha]
        identity = {'id': 123, 'full_name': self.repo}
        self.target = {**identity, 'private': True, 'visibility': 'private', 'archived': False, 'fork': False,
                       'default_branch': 'main', 'owner': {'login': OWNER, 'type': 'User'}}
        self.run_data = {'id': 42, 'workflow_id': 99, 'run_number': 3, 'head_sha': self.head, 'head_branch': 'main',
                         'run_attempt': 1, 'event': 'workflow_dispatch', 'repository': identity, 'head_repository': identity,
                         'path': WORKFLOW, 'conclusion': 'success', 'status': 'completed'}
        self.runs = {'total_count': 1, 'workflow_runs': [deepcopy(self.run_data)]}
        self.jobs = [{'id': n, 'name': name, 'status': 'completed', 'conclusion': 'success', 'run_id': 42,
                      'head_sha': self.head, 'run_attempt': 1,
                      'steps': [{'number': i, 'name': step, 'status': 'completed', 'conclusion': 'success'}
                                for i, step in enumerate(steps, 1)]}
                     for n, name, steps in [(51, 'gds', ['Checkout sources', 'Build tt_submission']),
                                            (52, 'precheck', ['Check tt_submission'])]]
        self.listed = {'id': 57, 'name': 'tt_submission', 'digest': 'sha256:'+checksum(self.zip.read_bytes()),
                       'size_in_bytes': self.zip.stat().st_size, 'expired': False}
        self.detail = {**self.listed, 'workflow_run': {'id': 42, 'head_sha': self.head, 'head_branch': 'main',
                                                       'repository_id': 123, 'head_repository_id': 123}}
        self.artifacts = {'total_count': 2, 'artifacts': [self.listed, {'id': 59, 'name': 'precheck_reports'}]}
        self.ref = {'type': 'commit', 'sha': self.head}
        self.tree_data = {'sha': root_sha, 'truncated': False, 'tree': list(self.tree.values())}
        self.rest = {'': self.target, 'git/ref/heads/main': {'ref': 'refs/heads/main', 'object': self.ref},
                     'git/commits/'+self.head: {'sha': self.head, 'tree': {'sha': root_sha}},
                     'git/trees/'+root_sha+'?recursive=1': self.tree_data,
                     'actions/workflows/gds.yaml': {'path': WORKFLOW, 'state': 'active', 'id': 99},
                     'actions/workflows/gds.yaml/runs?head_sha='+self.head+'&per_page=100': self.runs,
                     'actions/runs/42': self.run_data,
                     'actions/runs/42/attempts/1/jobs?per_page=100': {'total_count': 2, 'jobs': self.jobs},
                     'actions/runs/42/artifacts?per_page=100': self.artifacts, 'actions/artifacts/57': self.detail}
        self.change = self.final_change = None
        self.api.assert_not_called()

    def candidate(self):
        payload = self.zip.read_bytes()
        paths = submission_paths(self.top)
        contents = members(payload, checksum(payload), {*paths.values(), 'tt_submission/commit_id.json',
                                                        'tt_submission/pdk.json'})
        manifest = {k: checksum(contents[path]) for k, path in paths.items()}
        manifest['archive'] = checksum(payload)
        project = {'repo': self.repo, 'repo_id': 123,
                   'caller_sha256': checksum(tt_origin.caller(self.top, rehearsal=False))}
        return {'repo': OWNER+'/chip', 'repo_id': 124, 'head': '6'*40, 'artifact_head': self.head,
                'artifact_run': 42, 'files': manifest, 'target': {'submission': project, 'action_sha': ACTION,
                                                                  'tools_sha': TOOLS, 'pdk_sha': ACTION_PDK}}

    def test_submission_git_and_archive_share_all_seven_inputs(self):
        self.prepare(publication=True)
        data, candidate = self.zip.read_bytes(), self.candidate()
        observed = tt_origin.observe_submission(data, candidate, self.top)
        self.assertNotEqual(candidate['head'], observed['head'])
        self.assertEqual((observed['repo'], observed['repo_id'], observed['head']), (self.repo, 123, self.head))
        self.assertEqual(observed['jobs'], {'gds': 51, 'precheck': 52})
        self.assertEqual(observed['artifact_sha256'], checksum(data))
        self.assertEqual(observed['tree'], self.tree_data['sha'])
        self.assertEqual(self.calls.count('git/commits/'+self.head), 1)
        self.assertEqual(self.calls.count('git/trees/'+observed['tree']+'?recursive=1'), 1)
        self.assertEqual(self.calls.count('actions/runs/42'), 2)
        expected = {k: checksum((self.root/'git'/k).read_bytes()) for k, v in self.tree.items() if v['type']=='blob'}
        self.assertEqual(len(expected), 7)
        self.assertEqual(observed['sources_sha256'], digest(expected))
        for endpoint in self.rest:
            minimum = 1 if endpoint.startswith(('git/commits/', 'git/trees/')) else 2
            self.assertGreaterEqual(self.calls.count(endpoint), minimum)
        self.calls.clear()
        self.change = lambda: self.jobs[0].update(id=888)
        with self.assertRaisesRegex(ValueError, 'changed'):
            tt_origin.observe_submission(data, candidate, self.top)

    def test_hg2_never_accepts_rehearsal_workflow_or_local_substitution(self):
        self.prepare()
        data, candidate = self.zip.read_bytes(), self.candidate()
        project = candidate['target']['submission']
        for obj, field, bad in ((project, 'repo', OWNER+'/other'), (project, 'repo_id', candidate['repo_id']),
                                (project, 'caller_sha256', checksum(tt_origin.caller(self.top, rehearsal=True))),
                                (candidate, 'artifact_head', 'b'*40), (candidate, 'artifact_run', 7),
                                (candidate['files'], 'license', 'b'*64), (candidate['files'], 'gds', '1'*64)):
            with self.subTest(field=field), patch.dict(obj, {field: bad}), self.assertRaises(ValueError):
                tt_origin.observe_submission(data, candidate, self.top)
        self.api.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'GitHub origin mismatch'):
            tt_origin.observe_submission(data, candidate, self.top)

    def test_exact_tree_and_original_artifact_produce_inspection_pins(self):
        self.prepare()
        result = self.invoke('tt-origin', *self.argv)
        self.assertIs(result['github_verified'], True)
        self.assertEqual(result['jobs'], {'gds': 51, 'precheck': 52})
        self.assertEqual(result['artifact_id'], 57)
        self.assertEqual(result, parse_json((self.root/'check/origin.json').read_bytes()))
        pins = parse_json((self.root/'check/pins.json').read_bytes())
        self.assertEqual(pins, result['submission_pins'])
        submission(self.zip, pins, self.sources, self.top)
        for endpoint in self.rest:
            minimum = 1 if endpoint.startswith(('git/commits/', 'git/trees/')) else 2
            self.assertGreaterEqual(self.calls.count(endpoint), minimum)

    @unittest.skipUnless(all(os.getenv('PRISM_TEST_TT_'+v) for v in
                             ('ZIP', 'SHA256', 'PDK', 'MAGIC', 'TOOLS', 'KLAYOUT_DEB')),
                         'requires the reference DAC and full pinned TT toolchain')
    def test_recheck_submission_from_archive_with_real_tools(self):
        self.reference = Path(os.environ['PRISM_TEST_TT_ZIP'])
        self.ref_sha = os.environ['PRISM_TEST_TT_SHA256']
        spec, self.sources = reference(self.reference, self.ref_sha)
        self.data = {k: self.sources[v] for k, v in source_paths(self.top).items()}
        self.prepare()
        paths = Toolchain(Path(sys.executable), *(Path(os.environ['PRISM_TEST_TT_'+v])
                                                for v in ('MAGIC', 'TOOLS', 'PDK', 'KLAYOUT_DEB')))
        local = self.invoke('tt-inspect', '--python', paths.python, '--magic', paths.magic, '--tools', paths.tools,
                            '--pdk-root', paths.pdk_root, '--klayout-deb', paths.klayout_deb, out='local')
        files = submission(self.zip, {'repo': self.repo, 'head': self.head, 'run': 42,
                                      'artifact_sha256': checksum(self.zip.read_bytes()),
                                      'license_sha256': self.license_sha}, self.sources, self.top)
        oas = submission_paths(self.top)['oas']
        files[oas] = (self.root/'local'/(self.top+'.oas')).read_bytes()
        payload = pack(files)
        self.zip.write_bytes(payload)
        for row in (self.listed, self.detail):
            row.update(digest='sha256:'+checksum(payload), size_in_bytes=len(payload))
        origin = self.invoke('tt-origin', *self.argv)
        pins = origin['submission_pins']
        manifest = {**local['hg2_inventory']['files'], 'license': pins['license_sha256'],
                    'archive': pins['artifact_sha256']}
        design = {'schema': 'prism.dac-design/v1', 'work': 'W_dac', 'driver_n_um': local['mask']['driver_n_um']}
        candidate = self.candidate()
        candidate.update(files=manifest, design_sha256=digest(design))
        self.api.reset_mock()
        # The second measurement sees no reference path or previous report.
        result = recheck_submission(payload, candidate, spec, paths)
        self.assertEqual(result, {'inspection': stream_facts(local, self.top), 'mask': local['mask'],
                                  'interface': local['test']})
        self.assertEqual(digest(result['inspection']), local['hg2_inventory']['precheck_sha256'])
        files[oas] += b' '
        changed = pack(files)
        manifest.update(oas=checksum(files[oas]), archive=checksum(changed))
        with self.assertRaisesRegex(ValueError, 'deterministic strm2oas'):
            recheck_submission(changed, candidate, spec, paths)
        self.api.assert_not_called()

    def test_drift_and_malformed_metadata_stop_without_output(self):
        self.prepare()
        for row, key, bad in [
            (self.target, 'id', 124), (self.target, 'fork', True), (self.ref, 'sha', '1'*40),
            (self.tree_data, 'truncated', True), (self.tree[WORKFLOW], 'mode', '120000'),
            (self.tree_data, 'tree', self.tree_data['tree'] + [self.tree['LICENSE']]),
            (self.tree_data, 'tree', self.tree_data['tree'] + [dict(self.tree['LICENSE'], path='.gitattributes')]),
            (self.runs, 'total_count', True), (self.run_data, 'head_branch', 'other'),
            (self.run_data, 'run_attempt', 2), (self.run_data, 'run_attempt', True),
            (self.run_data, 'head_repository', {'id': 124, 'full_name': self.repo}),
            (self.run_data, 'event', 'push'), (self.run_data, 'workflow_id', 88),
            (self.jobs[0], 'conclusion', 'failure'), (self.jobs[1], 'id', 51),
            (self.jobs[1], 'name', 'other'), (self.jobs[0], 'run_attempt', 2),
            (self.jobs[1]['steps'][0], 'conclusion', 'skipped'), (self.jobs[0], 'steps', []),
            (self.artifacts, 'total_count', 101), (self.listed, 'expired', True),
            (self.detail, 'expired', 0), (self.detail, 'digest', None), (self.detail, 'size_in_bytes', 2),
            (self.listed, 'digest', 'sha256:'+'1'*64), (self.detail['workflow_run'], 'head_repository_id', 37),
            (self.detail['workflow_run'], 'id', 43), (self.detail, 'workflow_run', None),
            *[(v, 'sha', '1'*40) for v in self.tree.values()],
        ]:
            with self.subTest(key=key, bad=bad), patch.dict(row, {key: bad}):
                self.invoke('tt-origin', *self.argv, ok=False)
        with patch.dict(self.artifacts, artifacts=[self.listed, dict(self.listed, id=59)]):
            self.invoke('tt-origin', *self.argv, ok=False)
        newer = dict(self.run_data, id=43, run_number=4, status='queued', conclusion=None)
        with patch.dict(self.runs, total_count=2, workflow_runs=[self.run_data, newer]):
            self.invoke('tt-origin', *self.argv, ok=False)

    def test_matching_api_labels_cannot_replace_recomputed_git_root(self):
        self.prepare(publication=True)
        forged = 'e'*40
        self.rest['git/commits/'+self.head]['tree']['sha'] = forged
        self.rest['git/trees/'+forged+'?recursive=1'] = dict(self.tree_data, sha=forged)
        with self.assertRaisesRegex(ValueError, 'Git root tree'):
            tt_origin.observe_submission(self.zip.read_bytes(), self.candidate(), self.top)

    def test_invalid_inputs_do_not_trigger_get(self):
        self.prepare()
        for key, value in (('--repo', OWNER+'/x?y'), ('--repo', 'other/fixture'), ('--head', '2'*40),
                           ('--repo-id', 0), ('--license-sha256', '2'*64), ('--run', 43)):
            args = self.argv.copy()
            args[args.index(key)+1] = value
            self.invoke('tt-origin', *args, ok=False)
        self.invoke('tt-origin', *self.argv, out='git/nested', ok=False)
        self.api.assert_not_called()

    def test_remote_failure_and_final_target_change(self):
        self.prepare()
        self.final_change = lambda: self.ref.update(sha='4'*40)
        self.invoke('tt-origin', *self.argv, ok=False)
        self.calls.clear()
        self.api.side_effect = ValueError('unavailable')
        self.invoke('tt-origin', *self.argv, ok=False)

    def test_second_observation_and_final_local_read(self):
        self.prepare()
        self.change = lambda: self.jobs[1].update(id=1234)
        self.invoke('tt-origin', *self.argv, ok=False)
        self.calls.clear()
        self.change = lambda: self.zip.write_bytes(b'changed')
        self.invoke('tt-origin', *self.argv, ok=False)
