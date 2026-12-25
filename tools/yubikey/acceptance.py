"""M2.5-4 WSL hardware exercise. Only disposable Git, HOME and evidence."""
from contextlib import ExitStack, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare

CLI = prepare.ROOT/'packages/prism-cli'
SCOPE = 'prism.hg1-hardware-acceptance/v1'
STAGES = ('Register', 'Cancel', 'Approve', 'Merge', 'Revoke', 'Reject')
USER = 'prism-hg1-test'


def source_digest():
    files = [CLI/'uv.lock', CLI/'pyproject.toml', CLI/'prism_fixtures.py', prepare.ROOT/'docs/Stage0.md']
    for folder in (CLI/'prism_core', CLI/'prism_runtime', CLI/'adapters', CLI/'tests', CLI/'tests_legacy', prepare.ROOT/'tools/yubikey'):
        files.extend(folder.rglob('*.py'))
    files.extend(f for f in (CLI/'prism_runtime/templates').rglob('*') if f.is_file())
    pins = {f.relative_to(prepare.ROOT).as_posix(): sha256(f.read_bytes()).hexdigest() for f in files}
    return sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError('incomplete isolated HG1 acceptance')


class DeviceCancelled(Exception):
    """Only accepted at the designated cancellation step."""


def dependencies():
    wheel, expected, _ = prepare.yaml_wheel()
    sys.path[:0] = [prepare.unpack(wheel, expected), str(CLI), str(CLI/'tests'), str(CLI/'tests_legacy')]
    import probe
    import bridge
    import test_undine_ci as ci
    require(Path(bridge.personal.__file__).resolve().parent == CLI/'prism_runtime')
    server = probe.verifier(bridge.personal.RP, 'PRISM HG1 TEST ONLY', probe.issuers())
    return bridge, ci, server


def work_status(chip, ci, *, allowed):
    with redirect_stdout(StringIO()) as output:
        code = ci.main(['undine-work', '--root', str(chip.root), '--mode', 'undine', '--repo-id', '123',
                        '--engine-root', str(chip.temp), '--engine-sha', ci.ENGINE, '--ci-sha', ci.PIN, '--json', '--status'])
    result = json.loads(output.getvalue())
    if allowed:
        require(code == 0 and result['work_released'] is True and result['node'] == 'W_dac'
                and result['can_merge'] is False and result['can_tapeout'] is False)
    else:
        require(code == 2 and result['result'] == 'Blocked' and 'no active Personal approval' in result['error'])


def exercise(check):
    # Set HOME before even importing the test support. Each project then
    # confines the Personal ledger to the first disposable project's home.
    with TemporaryDirectory(dir='/tmp', prefix='prism-hg1-home-') as home:
        with patch.dict(os.environ, {'HOME': home, 'XDG_CONFIG_HOME': home + '/.config',
                                     'TMPDIR': '/tmp', 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}):
            require(Path.home() == Path(home))
            return isolated(check)


def isolated(check):
    bridge, ci, server = dependencies()
    from probe import exchange
    source = source_digest()
    with ExitStack() as stack:
        directories: list[Path] = []
        # These fixtures model only Pi, EDA, CI and the remote transport. All
        # WebAuthn verification and every authorization decision are real.
        def project(previous=None):
            chip = ci.UndineCITests()
            stack.callback(chip.doCleanups)
            chip.setup_project(register=False, previous=previous)
            directories.append(chip.temp)
            home = previous.temp if previous is not None else chip.temp
            require(Path.home() == home and chip.root.is_relative_to(chip.temp) and chip.ledger.is_relative_to(home))
            return chip

        first = project()
        require(not first.ledger.exists())
        if not check:
            run_steps(first, project, server, bridge, ci, exchange)
    require(all(not folder.exists() for folder in directories) and source_digest() == source)
    return source, bridge.personal.RP


def run_steps(first, project, server, bridge, ci, exchange):
    feedback = {}

    def ask(stage):
        def prompt(card):
            answer = bridge.prompt(dict(card, test_stage=stage))
            if stage == 'Reject':
                feedback.update(answer['feedback'])
            return answer
        return prompt

    registration = bridge.enroll(first.root, 123, first.repo, USER, server, ask('Register'), exchange)
    require(registration['status'] == 'registered' and registration['approval_mode'] == 'strict')
    first.prepare()
    approved = first.cast(first.query(), 'Approve')
    require(approved['subject']['fingerprint'] == registration['fingerprint'])

    def sign(owner, challenge):
        return bridge.authenticate(server, owner, challenge, exchange)

    def cancel_device(kind, options):
        start = monotonic()
        if (kind == 'authenticate' and exchange(kind, options) == {'event': 'device_cancelled'}
                and monotonic() - start <= bridge.probe.TIMEOUT):
            raise DeviceCancelled
        # Never forward a signature from the cancellation trial, even if the
        # user accidentally touched the key.
        raise ValueError('expected Windows cancellation')

    def confirm(chip, stage, authenticate):
        with ci.fake_api(chip.api, repository=chip.repo):
            return bridge.confirmation.confirm(*chip.args, chip.checkpoint.parent.parent, prompt=ask(stage),
                                          authenticate=authenticate)

    original = {p.name: p.read_bytes() for p in first.ledger.iterdir()}
    with first.assertRaises(DeviceCancelled):
        confirm(first, 'Cancel', lambda owner, challenge: bridge.authenticate(server, owner, challenge, cancel_device))
    require(first.query(latest=True) == {'status': 'empty_history', 'approval_mode': 'strict', 'work_released': False,
                                         'can_merge': False, 'can_tapeout': False} and not first.frozen.exists()
            and original == {p.name: p.read_bytes() for p in first.ledger.iterdir()})
    work_status(first, ci, allowed=False)

    def verify(chip, result, status, number, vote):
        require(result == {'status': status, 'subject_sha256': vote['subject_sha256'], 'sequence': number,
                           'approval_mode': 'strict', 'decision_recorded': True, 'work_released': False, 'can_merge': False, 'can_tapeout': False})
        latest = chip.query(latest=True)
        require(latest['status'] == 'history_verified' and latest['sequence'] == number
                and latest['checkpoint_verified'] is (status != 'revoked')
                and latest['subject_sha256'] == (None if status == 'revoked' else vote['subject_sha256'])
                and not any(latest[key] for key in ('work_released', 'can_merge', 'can_tapeout'))
                and latest['decision'] == ('Revoke' if status == 'revoked' else vote['decision']))
        return latest

    verify(first, confirm(first, 'Approve', sign), 'approved_pending_merge', 1, approved)
    with first.assertRaises(ValueError):
        first.query(activate=True)
    require(not first.frozen.exists())
    # A distinct user action is required even for this disposable merge.
    answer = ask('Merge')({'action': 'Merge', 'repository_id': 123, 'subject_sha256': approved['subject_sha256']})
    require(bridge.canonical(answer) == bridge.canonical({'confirm': True, 'feedback': {}}))
    merged = first.manual_merge()
    active = first.query(activate=True)
    require(active['g1_frozen'] is True and active['signature_verified'] is True and active['work_released'] is True
            and not any(active[key] for key in ('can_promote', 'can_merge', 'can_tapeout'))
            and active['anchor']['merged_sha'] == merged
            and active['anchor']['work'] == ['W_dac'] and first.query(status=True) == active)
    work_status(first, ci, allowed=True)
    result = bridge.confirmation.revoke(first.root, 123, prompt=ask('Revoke'), authenticate=sign)
    verify(first, result, 'revoked', 2, approved)
    work_status(first, ci, allowed=False)
    with first.assertRaisesRegex(ValueError, 'no active'):
        first.query(activate=True)

    # A Reject must bind a different base. Keep the same verified owner and ledger
    # while using a new review and foreground run in another temp Git.
    with patch.object(ci, 'RUN', str(uuid4())), patch.object(ci, 'CHECKPOINT', str(uuid4())):
        second = project(first)
        require(second.ledger == first.ledger and second.base != first.base)
        second.prepare()
        rejected = second.cast(second.query(), 'Reject')
        require(rejected['subject']['fingerprint'] == registration['fingerprint'])
        with second.assertRaisesRegex(ValueError, 'WebAuthn'):
            ci.personal.signed_ballot(ci.load_json(second.ledger/'owner.json'), ci.load_json(second.sign(rejected)['decision']))
        require(second.query(latest=True)['sequence'] == 2)
        latest = verify(second, confirm(second, 'Reject', sign), 'rejected', 3, rejected)
        require(latest['replan'] == '\n'.join(f'[{tag}] {feedback[tag]}' for tag in ci.REJECT_TAGS))
        with second.assertRaisesRegex(ValueError, 'no active'):
            second.query(activate=True)
        work_status(first, ci, allowed=False)
        require(len(list(first.ledger.glob('freeze-*.json'))) == 1)


def main():
    if sys.platform != 'linux' or len(sys.argv) != 3 or sys.argv[1] not in ('--check', '--run'):
        return 2
    try:
        # Different filesystems: reject a stale copy before opening a device request.
        import pwd
        if (os.environ.get('WSL_DISTRO_NAME') != 'PRISM' or pwd.getpwuid(os.geteuid()).pw_name != 'prism-gate'
                or prepare.ROOT != Path('/opt/prism-acceptance') or source_digest() != sys.argv[2]):
            print(json.dumps({'step': 'stopped', 'reason': 'acceptance_source'}), flush=True)
            return 2
        # Keep the isolated fixtures off user configuration and outside the source tree.
        check = sys.argv[1] == '--check'
        source, rp = exercise(check)
        result = {'step': 'ready' if check else 'complete', 'scope': SCOPE, 'source_sha256': source,
                  'rp': rp, 'stages': [] if check else list(STAGES), 'hardware_tested': not check}
        print(json.dumps(result), flush=True)
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, getattr(sys.modules.get('probe'), 'Stopped', ())) else 'verification'
        print(json.dumps({'step': 'stopped', 'reason': reason}), flush=True)
        return 2


if __name__ == '__main__':
    sys.exit(main())
