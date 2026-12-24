"""Opt-in Linux integration test. Only the parent owns the disposable test directories."""
from hashlib import sha256
import os
from pathlib import Path
import pwd
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import traceback
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'packages/prism-cli'))
from prism_core.canonical import canonical, digest
from prism_runtime import gate_card as card, handoff, hg2_audit, intake, trustful


def child(account, task):
    pid = os.fork()
    if pid:
        return pid
    try:
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
        os.environ.clear()
        os.environ.update(PATH='/usr/bin:/bin', HOME='/nonexistent', GIT_CONFIG_NOSYSTEM='1')
        task()
    except BaseException:
        traceback.print_exc()
        os._exit(1)
    os._exit(0)


def wait(pid):
    if os.waitpid(pid, 0)[1]:
        raise RuntimeError('UID test failed')


def checkout(path):
    path.mkdir()
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=path, stderr=subprocess.DEVNULL)
    git('init', '-q', '--template=', '-b', 'test')
    date = '2026-01-01T00:00:00Z'
    os.environ.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '-qm', 'Temporary UID test only', '--allow-empty')
    return card.head_sha(path)


def exercise(root, home):
    gate, worker, other = [pwd.getpwnam(n) for n in ('prism-gate', 'prism-worker', 'nobody')]
    assert len({gate.pw_uid, worker.pw_uid, other.pw_uid, 0}) == 4
    card.SOCKET_DIR = root/'cards'
    intake.GATE_CHIPS, intake.WORKER_CHIPS = root/'gate', root/'worker'
    for path, owner in [(card.SOCKET_DIR, gate), (intake.GATE_CHIPS, gate), (intake.WORKER_CHIPS, worker)]:
        path.mkdir()
        os.chown(path, owner.pw_uid, owner.pw_gid)
    card.SOCKET_DIR.chmod(0o711)
    root.chmod(0o711)
    os.chown(home, worker.pw_uid, worker.pw_gid)
    run = home/'.pi/workflows/projects/test/sessions'/str(uuid4())/'runs'/str(uuid4())
    review = run.parent/str(uuid4())
    left, right = intake.GATE_CHIPS/'chip', intake.WORKER_CHIPS/'chip'
    args = SimpleNamespace(repo_id=123, engine_sha='a'*40, ci_sha='b'*40, engine_root=root,
                           root=left, request_card=None)
    payload = b'opaque test-only evidence'
    pin = sha256(payload).hexdigest()
    item = run/'evidence'/(pin+'.txt')
    def produce():
        try:
            trustful._operator()
        except ValueError:
            pass
        else:
            raise AssertionError('a Worker cannot be a trustful signer')
        checkout(right)
        item.parent.mkdir(parents=True)
        item.write_bytes(payload)
        for name in intake.RECORDS:
            (run/name).write_bytes(b'{}')
        (run/'result.json').write_bytes(canonical({'archive': {'HG1Intent.json': {'path': str(item), 'sha256': pin}}}))
        (run/'unrelated').write_bytes(b'private')
        assert not os.access(left.parent, os.X_OK) and not os.access(card.SOCKET_DIR, os.W_OK)
        handoff.share(home, run, None, gate.pw_uid)
        review.mkdir()
        for name in intake.RECORDS:
            (review/name).write_bytes(b'{}')
        (review/'result.json').write_bytes(canonical({'archive': {}, 'report': {'schema': 'prism.work-review-result/v1'}}))
        (review/'unrelated').write_bytes(b'private')
        handoff.share(home, review, None, gate.pw_uid, work_review=True)
    wait(child(worker, produce))
    def serve():
        merge = checkout(left)
        assert intake.controller_checkout(left) == right and not os.access(right, os.X_OK)
        assert set(hg2_audit._records(review, worker.pw_uid)) == set(intake.RECORDS)
        assert set(intake.controller_records(run, intake.controller())) == set(intake.RECORDS)
        assert intake.controller_evidence(run, item, intake.controller()) == payload
        try:
            intake.controller_records(run, other.pw_uid)
        except ValueError:
            pass
        else:
            raise AssertionError('wrong owner accepted as HG1 Controller')
        assert not os.access(review/'unrelated', os.R_OK) and not os.access(review, os.R_OK)
        assert not os.access(review/'journal.json', os.W_OK)
        try:
            hg2_audit._records(review, other.pw_uid)
        except ValueError:
            pass
        else:
            raise AssertionError('wrong owner accepted as review Controller')
        assert item.read_bytes() == payload and not os.access(item, os.W_OK)
        assert not os.access(run/'unrelated', os.R_OK) and not os.access(run, os.R_OK)
        subject = {'ci': dict(repository_id=123, engine_sha=args.engine_sha, ci_sha=args.ci_sha, merge_sha=merge)}
        ready = dict(subject=subject, subject_sha256=digest(subject), intent={'subject': subject},
                     schema='prism.personal-hg1-state/v1', approval_mode='strict', status='ready_for_checkpoint',
                     can_checkpoint=True, human_decision=None, can_tapeout=False, work_released=False,
                     can_merge=False, can_promote=False, can_transition=False, g1_frozen=False)
        with patch.object(card.approval, 'decide', return_value=ready) as decide:
            assert card.serve(args)['status'] == 'card_delivered'
            decide.assert_called_once()
    card.WAIT = 5
    server = child(gate, serve)
    try:
        deadline = monotonic() + 5
        while not list(card.SOCKET_DIR.iterdir()) and monotonic() < deadline:
            sleep(0.02)
        address, = card.SOCKET_DIR.iterdir()
        def interrupt():
            assert not os.access(item, os.R_OK) and not os.access(card.SOCKET_DIR, os.W_OK)
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(2)
                conn.connect(str(address))
                conn.shutdown(socket.SHUT_WR)
                assert conn.recv(1) == b''
        wait(child(other, interrupt))
        def request():
            args.root, args.request_card = right, gate.pw_uid
            assert not card.request(args)['work_released']
        wait(child(worker, request))
    finally:
        wait(server)
    assert not address.exists()


if __name__ == '__main__':
    if not __debug__ or os.geteuid() != 0:
        raise SystemExit('Run in an isolated test environment as root, without -O')
    os.umask(0o077)
    with TemporaryDirectory(dir='/tmp') as root, TemporaryDirectory(prefix='prism-pi.', dir='/var/tmp') as home:
        os.chdir('/')
        exercise(Path(root), Path(home))
    print('PASS separate Git owners, trustful Worker denied, selective ACL including Work audit, unrelated UID rejected, one card delivered, cleanup')
