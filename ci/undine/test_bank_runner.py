"""No dispatch, network, credentials, production profiles or signing."""
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from types import SimpleNamespace
import stat
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assemble import REPO
from offline import BANK_FILES, command, media

sys.path[:0] = [str(REPO/'packages/prism-cli'), str(REPO/'packages/prism-cli/tests'), str(REPO/'packages/prism-cli/tests_legacy')]
import bank_guest as guest  # noqa: E402
import bank_runner as op  # noqa: E402
from prism_core.canonical import canonical, digest  # noqa: E402
from prism_runtime.documents import publish  # noqa: E402
from test_bank import sample  # noqa: E402
from test_hg2_runner import fixture, HEAD, RUN, RUNNER  # noqa: E402


def bank_fixture():
    _, _, api = fixture()
    with patch.object(op, 'measure', side_effect=sample):
        request, records, history = op.prepare(HEAD)
    wf = api['/actions/workflows']
    wf['workflows'].append({'id': 102, 'path': op.policy.CALLER, 'state': 'active'})
    wf['total_count'] += 1
    run = api[f'/actions/runs/{RUN}']
    run.update(workflow_id=102, path=op.policy.CALLER,
               referenced_workflows=[dict(sha=op.CI, path=op.job.reusable(op.CI))])
    runs = api['/actions/runs?per_page=100']
    runs['workflow_runs'][0].update(id=41, status='completed', run_number=2)
    runs['workflow_runs'].append(deepcopy(run))
    runs['total_count'] += 1
    api[f'/actions/runs/{RUN}/attempts/1/jobs?per_page=100']['jobs'][0]['name'] = op.MEASURE
    return request, records, history, api


def git_tree(files):
    with TemporaryDirectory() as tmp:
        repo = Path(tmp)

        def git(*args):
            return sp.check_output(['git', '-C', repo, *args]).decode().strip()

        git('init', '-q', '--template=')
        for name, data in files.items():
            (repo/name).parent.mkdir(parents=True, exist_ok=True)
            (repo/name).write_bytes(data)
        git('add', '-A')
        oid = git('write-tree')
        tree = []
        for line in git('ls-tree', '-rt', oid).splitlines():
            mode, kind, sha, path = line.split()
            item = dict(mode=mode, type=kind, sha=sha, path=path)
            if kind == 'blob':
                item['size'] = len(files[path])
            tree.append(item)
        return dict(sha=oid, tree=tree, truncated=False)


class BankRunnerTests(unittest.TestCase):
    def test_fixed_caller_tree_and_all_works(self):
        files = op.inventory()
        self.assertEqual(len(files), 5)
        self.assertEqual(files[op.policy.CALLER], op.job.caller(op.CI))
        for work, source in op.SOURCES.items():
            self.assertEqual(files[f'workspace/cells/{work}/design.json'], canonical(source))
        request, _, _, api = bank_fixture()
        # A genuine HG2-only repository has no bank sources. Never provision on that tree.
        with self.assertRaisesRegex(ValueError, 'repository contents'):
            op.queued(api.__getitem__, request, RUN)
        self.assertEqual(op.vm.policy.REPO, op.policy.REPO)
        tree = git_tree(files)
        api['/git/commits/'+HEAD]['tree']['sha'] = tree['sha']
        api['/git/trees/'+tree['sha']+'?recursive=1'] = tree
        self.assertEqual(op.queued(api.__getitem__, request, RUN), (102, 73))
        tree['tree'][-1]['sha'] = '0'*40
        with self.assertRaises(ValueError):
            op.queued(api.__getitem__, request, RUN)

    def test_assignment_bound_to_supply_and_cleanup_without_approving(self):
        request, records, history, api = bank_fixture()
        output = Path(self.enterContext(TemporaryDirectory()))
        api['/actions/runners'] = api['/actions/runs/43/artifacts'] = {'total_count': 0}
        config = object()
        pin = op.policy.subject(request)

        def boot(root, qemu, proxy, log, hashes, **args):
            self.assertEqual(args, {'config': config, 'bank': True})
            api['/actions/runs/43']['status'] = 'completed'
            log.write_text('PRISM_EGRESS_OK\nPRISM_LISTENER_START\n'
                           f'PRISM_VM_RESULT run=43 manifest={pin} free_mib=513\n'
                           'PRISM_LISTENER_EXIT\nPRISM_GUEST_EXIT=0\n')

        with patch.object(op.origin, 'verify_tree'), patch.object(op, 'qualify', return_value={}), \
                patch.object(op.vm, 'one_runner', return_value=nullcontext((RUNNER, config))), \
                patch.object(op, 'disks', return_value=nullcontext((output, {}))), \
                patch.object(op.vm, 'boot', side_effect=boot), \
                patch.object(op.job, 'observe', return_value={'jobs': [73, 75]}) as observe:
            result = op.supply(api.__getitem__, None, None, None, {'qemu': 0, 'proxy': 1},
                               request, records, history, output, RUN)
            observe.assert_called_once_with(request, records, op.assignment(request, RUN, RUNNER),
                                            history_records=history)
            self.assertTrue(result['external_ci'])
            self.assertFalse(result['can_promote'] or result['can_tapeout'])
            self.assertEqual(result['review'], 'Unverified')

    def test_mixed_or_unexpected_dispatch_is_not_eligible(self):
        request, _, _, api = bank_fixture()
        run = '/actions/runs/43'
        jobs = run+'/attempts/1/jobs?per_page=100'
        for path, change in [
                (('',), {'private': False}), (('/actions/variables',), {'total_count': 1}),
                (('/actions/workflows', 'workflows', 1), {'state': 'disabled_manually'}),
                (('/actions/runs?per_page=100', 'workflow_runs', 0), {'status': 'queued'}),
                ((run,), {'run_attempt': 2}), ((run,), {'workflow_id': op.vm.WORKFLOW}),
                ((run, 'actor'), {'id': 124}), ((run, 'referenced_workflows', 0), {'sha': '1'*40}),
                ((jobs, 'jobs', 0), {'name': op.vm.ci.MEASURE}), ((jobs, 'jobs', 0), {'runner_id': 15})]:
            bad = deepcopy(api)
            row = bad
            for key in path:
                row = row[key]
            row.update(change)
            with self.subTest(path=path, change=change), patch.object(op.origin, 'verify_tree'), \
                    self.assertRaises(ValueError):
                op.queued(bad.__getitem__, request, RUN)
        for k, v in [('repo_id', 123), ('ci_sha', '1'*40), ('engine_sha', '2'*40)]:
            with self.assertRaises(ValueError):
                op.queued(api.__getitem__, {**request, k: v}, RUN)

    def test_changed_queue_after_qualification_never_registers(self):
        request, rows, history, api = bank_fixture()
        with patch.object(op, 'queued', side_effect=[(102, 73), (102, 74)]), \
                patch.object(op, 'qualify', return_value={}), patch.object(op.vm, 'one_runner') as register:
            with self.assertRaises(ValueError):
                op.supply(api.__getitem__, None, None, None, {}, request, rows, history, None, RUN)
            register.assert_not_called()

    def test_one_vm_role_and_no_offline_receipt_reuse(self):
        with patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFCHR, st_gid=12)):
            cmd = command(Path('/private'), op.QEMU, 'test', bank=True)
        self.assertIn('prism_bank', cmd[cmd.index('-append')+1])
        self.assertEqual(media(bank=True), BANK_FILES)
        for other in ('chip', 'hg2'):
            with self.assertRaises(ValueError):
                media(bank=True, **{other: True})
        self.assertIn('--network=none', cmd)
        self.assertFalse(any('hg2.sqfs' in s or 'qualification.sqfs' in s for s in cmd))
        expected = digest('one measurement')
        output = sha256(('proof='+expected+'\n').encode()).hexdigest()
        lines = ['2.339.1', 'PRISM_BANK_OFFLINE='+output, 'PRISM_GUEST_EXIT=0']
        marker = 'PRISM_BANK_OFFLINE='
        self.assertEqual(op.vm.offline_result(lines, expected, marker=marker), output)
        with self.assertRaises(ValueError):
            op.vm.offline_result(lines, expected)
        for bad in (lines[:-1], lines+lines, lines+['PRISM_EGRESS_OK'], lines+['PRISM_HG2_OFFLINE='+output]):
            with self.assertRaises(ValueError):
                op.vm.offline_result(bad, expected, marker=marker)

    def test_free_space_grant_request_and_hook_order(self):
        request, _, _, _ = bank_fixture()
        grant = op.assignment(request, RUN, RUNNER)
        root = Path(self.enterContext(TemporaryDirectory()))
        (root/'engine.sha').write_text(op.ENGINE)
        publish(root/'input', {'request.json': canonical(request), 'authorization.json': canonical(grant)})
        event = root/'event'
        event.write_bytes(canonical({'inputs': {'request_sha256': grant['request_sha256']},
                                     'repository': {'private': True}}))
        context = dict(HOME=str(root), GITHUB_EVENT_PATH=str(event), RUNNER_TEMP=str(root), GITHUB_ACTIONS='true',
                       GITHUB_REPOSITORY=op.policy.REPO, GITHUB_REPOSITORY_ID=str(op.vm.REPO_ID), GITHUB_SHA=HEAD,
                       GITHUB_RUN_ID=str(RUN), GITHUB_RUN_ATTEMPT='1', GITHUB_ACTOR='eleva4890',
                       GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF='refs/heads/main', RUNNER_NAME='prism-bank-43')
        with patch.dict(os.environ, context, clear=True), patch.object(guest, 'BASE', root), \
                patch.object(Path, 'is_block_device', return_value=True), patch.object(guest.shutil, 'disk_usage') as size:
            size.return_value = SimpleNamespace(free=511*1024**2)
            with self.assertRaises(ValueError):
                guest.execute('bank-start.sh')
            size.return_value = SimpleNamespace(free=512*1024**2)
            with self.assertRaises((ValueError, FileNotFoundError)):
                guest.execute('bank-complete.sh')
            for k in ('GITHUB_SHA', 'GITHUB_RUN_ID', 'RUNNER_NAME', 'GITHUB_RUN_ATTEMPT', 'GITHUB_REPOSITORY_ID'):
                with patch.dict(os.environ, {k: 'changed'}), self.assertRaises(ValueError):
                    guest.execute('bank-start.sh')
            with self.assertRaises(ValueError):
                guest.execute('offline')
            guest.execute('bank-start.sh')
            with self.assertRaises(FileExistsError):
                guest.execute('bank-start.sh')
            (root/'input/authorization.json').write_bytes(canonical(dict(grant, runner_id=22)))
            with self.assertRaises(ValueError):
                guest.execute('bank-complete.sh')
            (root/'input/authorization.json').write_bytes(canonical(grant))
            guest.execute('bank-complete.sh')
            self.assertEqual((root/'bank-result').read_text(), f"43 {grant['request_sha256']} 512\n")
