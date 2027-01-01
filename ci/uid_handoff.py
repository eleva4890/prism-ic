"""Opt-in Linux integration test. Only the parent owns the disposable test directories."""
from hashlib import sha256
import json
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
from prism_runtime import approval, confirmation, gate_card as card, handoff, hg2_audit, intake, oracle_runner, personal, trustful


def child(account, task, *, home_dir='/nonexistent'):
    pid = os.fork()
    if pid:
        return pid
    try:
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
        os.environ.clear()
        os.environ.update(PATH='/usr/bin:/bin', HOME=str(home_dir), GIT_CONFIG_NOSYSTEM='1')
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
        req_sha = 'a' * 64
        facts_sha = 'b' * 64
        audit_doc = {'verdict': 'PASS'}
        sess_obj = {'transport': 'local', 'sessionId': 'sess-uid-1'}
        review_res = {
            'archive': {},
            'report': {
                'schema': 'prism.work-review-result/v1',
                'request_sha256': req_sha,
                'facts_sha256': facts_sha,
                'audit': audit_doc,
            },
        }
        (review/'workflow.js').write_bytes(hg2_audit.WRAPPER.encode())
        (review/'snapshot.json').write_bytes(canonical({
            'script': hg2_audit.WRAPPER,
            'metadata': {'name': 'tapeout-gate'},
            'identityVersion': 6,
            'launchMode': 'foreground',
            'tools': [],
            'args': {'work_review_sha256': req_sha},
            'budget': {'agentLaunches': {'hard': 1}},
            'agentConfigurations': {'agent/work_review/1': {'role': 'prism-reviewer'}},
        }))
        (review/'state.json').write_bytes(canonical({
            'id': review.name,
            'sessionId': review.parent.parent.name,
            'workflowName': 'tapeout-gate',
            'state': 'completed',
            'delivery': {'mode': 'foreground', 'state': 'delivered'},
            'scriptCalls': [],
            'budget': {'agentLaunches': {'hard': 1}},
            'usage': {'agentLaunches': 1},
            'agents': [{
                'label': hg2_audit.LABEL,
                'name': hg2_audit.LABEL,
                'resultPath': 'agent/work_review/1',
                'state': 'completed',
                'attempts': 1,
                'tools': [],
                'toolCalls': [],
                'attemptDetails': [{'attempt': 1, 'error': None, 'transport': 'local', 'session': sess_obj}],
            }],
            'agentSessions': [sess_obj],
        }))
        (review/'journal.json').write_bytes(canonical({
            'awaiting': {},
            'decisions': {},
            'completed': {
                'agent/work_review/1': {'path': 'agent/work_review/1', 'value': audit_doc},
                'function/prismTapeoutGate/1': {'path': 'function/prismTapeoutGate/1', 'value': review_res},
            },
        }))
        (review/'result.json').write_bytes(canonical(review_res))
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


def _make_p101_chip_repo(path: Path) -> str:
    path.mkdir()
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=path, stderr=subprocess.DEVNULL)
    git('init', '-q', '--template=', '-b', 'main')
    git('remote', 'add', 'origin', 'https://github.com/eleva4890/uid-p101-chip.git')
    files = {
        'prism.json': json.dumps({
            'schema': 'prism.project/v1',
            'mode': 'chip',
            'ci_sha': 'b' * 40,
            'models': {
                'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
                'prism-builder': 'google-ai-ultra/gemini-helium:medium',
                'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
            },
        }) + '\n',
        'governance/dag.yaml': (
            'schema: prism.dag/v1\n'
            'nodes:\n'
            '  - id: G1_walking_skeleton\n    kind: Integration\n    ports: [ok]\n'
            '  - id: W_digital\n    kind: Work\n    level: L2\n    ports: [rtl, budget]\n'
            '    write_scope: [workspace/cells/W_digital/design.json]\n'
            '  - id: A_budget_check\n    kind: Check\n    ports: [verdict]\n'
            'edges:\n'
            '  - {from: G1_walking_skeleton, to: W_digital, kind: unlock, requires: Frozen}\n'
            '  - {from: W_digital, to: A_budget_check, kind: bind, port: budget}\n'
        ),
        'governance/budget.yaml': (
            'schema: prism.budget/v1\nepoch: 1\n'
            'total:\n  area_um2: 50000\nreserve:\n  area_um2: 10000\n'
            'allocations:\n  W_digital:\n    area_um2: 30000\n'
            'estimates:\n  W_digital:\n    area_um2: 15000\n'
            'rules:\n  area_um2: Sum\n'
        ),
        'governance/plan.json': json.dumps({
            'schema': 'prism.development-plan/v1',
            'epoch': 1,
            'dag': {'work_nodes': ['W_digital'], 'integration_nodes': []},
            'atomic_gates': {
                'W_digital': {
                    'oracle_cmd': 'verify/run_work.py',
                    'recipe': 'dig/v1',
                    'testbench': 'verify/run_work.py',
                    'corners': ['tt'],
                    'required_checks': ['func_tb'],
                    'budget_axes': ['area_um2'],
                },
            },
            'subagent_tasks': {
                'W_digital': {
                    'write_scope': ['workspace/cells/W_digital/design.json'],
                    'architect': 'prism-architect',
                    'builder': 'prism-builder',
                    'reviewer': 'prism-reviewer',
                    'max_attempts': 3,
                    'escalation': 'human_hg1',
                },
            },
            'abort_policy': {
                'stagnation_limit': 3,
                'physical_impossibility_pct': 30,
                'max_oracle_failures': 2,
            },
        }) + '\n',
        'governance/contract.json': json.dumps({
            'schema': 'prism.contract/v1',
            'chip_name': 'uid-p101',
            'pdk': 'generic-demo',
            'must': {'max_area_um2': 50000},
        }) + '\n',
        'governance/floorplan.yaml': 'die_um: [200, 200]\n',
        'verify/run_work.py': (
            'import json\n'
            'from pathlib import Path\n'
            'd = json.loads(Path("workspace/cells/W_digital/design.json").read_text())\n'
            'ok = bool(d.get("ok"))\n'
            'print(json.dumps({"schema":"prism.work-measurement/v1","work":"W_digital","recipe":"dig/v1",'
            '"corners":["tt"],"checks":{"func_tb":"Pass" if ok else "Fail"},"metrics":{"v":1},'
            '"budget_usage":{"area_um2":int(d.get("area_um2",12000))},"artifacts":{},"published_ports":{}}))\n'
        ),
        'workspace/cells/W_digital/design.json': json.dumps({'ok': True, 'area_um2': 12000}) + '\n',
    }
    for rel, body in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding='utf-8')
    date = '2026-01-01T00:00:00Z'
    os.environ.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    git('add', '.')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '-qm', 'Frozen chip commit')
    return card.head_sha(path)


def exercise_p1_01_freeze_attestation(base_dir: Path):
    """Real multi-UID proof for P1-01: Gate exports signed read-only freeze attestation; Worker verifies formally without touching Gate ledger or private key."""
    gate, worker = [pwd.getpwnam(n) for n in ('prism-gate', 'prism-worker')]
    base_dir.chmod(0o711)
    p101 = base_dir / 'p101'
    p101.mkdir()
    p101.chmod(0o711)
    gate_home = p101 / 'gate_home'
    worker_home = p101 / 'worker_home'
    att_dir = p101 / 'attestations'
    gate_chip = gate_home / 'chip'
    worker_chip = worker_home / 'chip'
    for d, owner, mode in (
        (gate_home, gate, 0o700),
        (worker_home, worker, 0o700),
        (att_dir, gate, 0o755),
    ):
        d.mkdir()
        os.chown(d, owner.pw_uid, owner.pw_gid)
        d.chmod(mode)
    att_path = att_dir / 'hg1_freeze_attestation.json'
    repo_id = 777001
    engine_sha, ci_sha = 'a' * 40, 'b' * 40
    frozen_sha_file = att_dir / 'frozen_sha.txt'

    def gate_setup():
        os.umask(0o077)
        frozen_sha = _make_p101_chip_repo(gate_chip)
        frozen_sha_file.write_text(frozen_sha, encoding='ascii')
        frozen_sha_file.chmod(0o644)
        # Register trustful owner inside prism-gate's 0700 HOME and record signed HG1 Approve + Freeze + Attestation
        personal.register_owner(
            gate_chip,
            {'schema': personal.TRUSTFUL, 'repo': 'eleva4890/uid-p101-chip', 'repo_id': repo_id, 'approver': 'gate-op'},
            mode='chip',
        )
        folder = personal.directory(gate_chip, repo_id)
        owner = approval.load_json(folder / 'owner.json')
        files = approval.Revision.at(gate_chip, frozen_sha).read_head()
        plan = approval.parse_json(files[approval.PLAN_PATH])
        contract_sha = digest(approval.parse_json(files['governance/contract.json']))
        oracle_sha = oracle_runner.oracle_tree_digest(files)
        plan_sha = approval.validate_plan(
            plan, approval.compile_dag(approval.parse_dag(files['governance/dag.yaml'])),
            approval.parse_quantities(files['governance/budget.yaml']), epoch=1,
        )
        raw_hex = plan_sha[:32]
        pi_run_id = f'{raw_hex[:8]}-{raw_hex[8:12]}-{raw_hex[12:16]}-{raw_hex[16:20]}-{raw_hex[20:32]}'
        subject = {
            'schema': 'prism.personal-hg1-subject/v1',
            'domain': 'undine',
            'ci': {
                'schema': 'prism.ci-subject/v1',
                'domain': 'undine',
                'repository': owner['repo'],
                'repository_id': repo_id,
                'pr': 1,
                'base_sha': frozen_sha,
                'head_sha': frozen_sha,
                'merge_sha': frozen_sha,
                'engine_sha': engine_sha,
                'ci_sha': ci_sha,
                'run_id': 1,
                'attempt': 1,
                'gate': 'prism.v1-hg1/v1',
                'node': 'hg1_skeleton',
                'result_sha256': '1' * 64,
            },
            'hg1': {
                'gate_type': 'hg1_skeleton',
                'epoch': 1,
                'contract_sha256': contract_sha,
                'plan_sha256': plan_sha,
                'oracle_tree_sha256': oracle_sha,
                'l1_measurement_sha256': '2' * 64,
                'snapshot_sha256': '4' * 64,
                'ralplan_sha256': '2' * 64,
                'hg1_manifest_sha256': '1' * 64,
                'interview_skipped': False,
                'interview_skip_acknowledged': False,
                'recipe': 'l1-uid/v1',
            },
            'fingerprint': owner['fingerprint'],
            'pi_run_id': pi_run_id,
            'approver': owner['approver'],
            'verdict': 'PASS',
            'work': ['W_digital'],
            'watchlist': [],
        }
        now = int(personal.time())
        intent = confirmation.challenge(subject, now, 1, None)
        ballot = {**intent, 'decision': 'Approve', 'checkpoint_run_id': str(uuid4())}
        proof = {'journal_sha256': '1' * 64, 'vote': ballot}
        card_view = confirmation._card(ballot, 'uid-p101')
        bundle = confirmation._authenticate(
            owner, ballot, card_view, proof, '1' * 64,
            lambda own, ch: trustful._sign(gate_chip, own, ch),
        )
        personal.append(folder, owner, bundle, personal.receipt_time(ballot['issued_at']), proof)
        act = approval.activate_v1_freeze(gate_chip, repo_id, frozen_sha, freeze_attestation_out=att_path)
        assert act['status'] == 'frozen' and act['work_released'] is True
        assert att_path.is_file() and (att_path.stat().st_mode & 0o777) == 0o644
        sib_rev = att_path.parent / approval.FREEZE_REVOCATION_FILENAME
        sib_lock = approval._revocation_lock_path(sib_rev)
        assert sib_rev.is_file() and (sib_rev.stat().st_mode & 0o777) == 0o644
        assert sib_lock.is_file() and (sib_lock.stat().st_mode & 0o777) == 0o644

    wait(child(gate, gate_setup, home_dir=gate_home))
    frozen_sha = frozen_sha_file.read_text(encoding='ascii').strip()

    def worker_run():
        os.umask(0o077)
        # Drop-in system python3 for oracle subprocesses since parent venv lives under root/runner's private HOME.
        sys.executable = '/usr/bin/python3'
        # Worker must have ZERO access to prism-gate's personal ledger or private signing key
        assert not os.access(gate_home, os.R_OK) and not os.access(gate_home, os.X_OK)
        assert not os.access(att_path, os.W_OK)
        w_sha = _make_p101_chip_repo(worker_chip)
        assert w_sha == frozen_sha

        # Direct Personal ledger lookup from Worker MUST still fail closed (isolation preserved!)
        try:
            oracle_runner.run_work_oracle(worker_chip, frozen_sha, w_sha, 'W_digital', repo_id=repo_id)
        except ValueError:
            pass
        else:
            raise AssertionError('Worker must not access Gate Personal ledger directly')

        # Formal verification via Gate-signed read-only Freeze Attestation MUST succeed!
        res = oracle_runner.run_work_oracle(
            worker_chip, frozen_sha, w_sha, 'W_digital',
            repo_id=repo_id, freeze_attestation=att_path,
        )
        assert res['freeze_verified'] is True and res['work_released'] is True
        assert res['gate']['result'] == 'Pass'

        # Wrong repo_id MUST be rejected
        try:
            oracle_runner.run_work_oracle(
                worker_chip, frozen_sha, w_sha, 'W_digital',
                repo_id=repo_id + 1, freeze_attestation=att_path,
            )
        except ValueError:
            pass
        else:
            raise AssertionError('mismatched repo_id accepted with freeze attestation')

        # Worker-owned copy (self-owned file / forged attempt) MUST be rejected!
        forged_copy = worker_home / 'copied_att.json'
        forged_copy.write_bytes(att_path.read_bytes())
        forged_copy.chmod(0o644)
        try:
            oracle_runner.run_work_oracle(
                worker_chip, frozen_sha, w_sha, 'W_digital',
                repo_id=repo_id, freeze_attestation=forged_copy,
            )
        except ValueError:
            pass
        else:
            raise AssertionError('Worker-owned attestation copy was accepted')

    wait(child(worker, worker_run, home_dir=worker_home))

    # Gate invalidates attestation on revocation -> Worker MUST be rejected immediately
    def gate_revoke():
        folder = personal.directory(gate_chip, repo_id)
        revoked = approval.invalidate_freeze_attestations(folder)
        assert len(revoked) == 1

    wait(child(gate, gate_revoke, home_dir=gate_home))

    def worker_after_revoke():
        try:
            oracle_runner.run_work_oracle(
                worker_chip, frozen_sha, frozen_sha, 'W_digital',
                repo_id=repo_id, freeze_attestation=att_path,
            )
        except ValueError as exc:
            assert 'revoked' in str(exc).lower()
        else:
            raise AssertionError('revoked freeze attestation was accepted')

    wait(child(worker, worker_after_revoke, home_dir=worker_home))


if __name__ == '__main__':
    if not __debug__ or os.geteuid() != 0:
        raise SystemExit('Run in an isolated test environment as root, without -O')
    os.umask(0o077)
    with (
        TemporaryDirectory(dir='/tmp') as root,
        TemporaryDirectory(prefix='prism-pi.', dir='/var/tmp') as home,
        TemporaryDirectory(prefix='prism-p101.', dir='/var/tmp') as p101_root,
    ):
        os.chdir('/')
        exercise(Path(root), Path(home))
        exercise_p1_01_freeze_attestation(Path(p101_root))
    print('PASS separate Git owners, trustful Worker denied, selective ACL including Work audit, P1-01 Gate->Worker freeze attestation & revocation, unrelated UID rejected, one card delivered, cleanup')
