"""WSL side of the explicitly launched Windows HG1 console, using the installed PRISM runtime."""
import argparse
import os
from pathlib import Path
import pwd
import re
from secrets import token_bytes
import sys

from prism_core.canonical import canonical, digest
from prism_runtime import confirmation, personal, release, webauthn
from prism_runtime.documents import parse_json, read_file
from prism_runtime.git_snapshot import git, require_external
from prism_runtime.github import require_origin
from prism_runtime.scaffold import read_declaration

# Check the standalone CLI environment before probe adds its own pinned SDK.
# A probe-only setup must not enroll a user who cannot later read the ledger.
if __name__ == '__main__':
    try:
        webauthn.require_sdk()
    except ValueError:
        print('{"step":"stopped","reason":"sdk"}', flush=True)
        sys.exit(2)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe
from fido2.webauthn import AttestedCredentialData, PublicKeyCredentialUserEntity

HERE = Path(__file__).resolve().parent


def emit(value):
    line = canonical(value)
    limit = probe.REVIEW_LIMIT if value.get('step') == 'confirm' else probe.LIMIT
    if len(line) > limit - 1:
        raise probe.Stopped('message')
    sys.stdout.buffer.write(line + b'\n')
    sys.stdout.buffer.flush()


def prompt(card):
    emit({'step': 'confirm', 'card': card})
    raw = sys.stdin.buffer.readline(probe.LIMIT + 1)
    if len(raw) > probe.LIMIT or not raw.endswith(b'\n'):
        raise probe.Stopped('bridge')
    return parse_json(raw)


def project_mode(root):
    mode = read_declaration(root)['mode']
    if mode not in ('chip', 'undine'):
        raise ValueError('Strict requires a chip or Undine project')
    return mode


def enroll(root, repo_id, repo, approver, server, ask, send):
    mode = project_mode(root)
    require_origin(root, repo, mode=mode)
    folder = personal.directory(root, repo_id)
    if folder.exists() or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', approver):
        raise ValueError('existing registration or invalid approver')
    card = {'action': 'Register', 'repository': repo, 'repository_id': repo_id, 'approver': approver}
    if canonical(ask(card)) != canonical({'confirm': True, 'feedback': {}}):
        raise probe.Stopped('cancelled')
    user = PublicKeyCredentialUserEntity(id=token_bytes(32), name=approver, display_name=approver)
    key = probe.register(server, send, user)
    # Prove possession of this new credential before publishing any local registration.
    probe.authenticate(server, send, key, user.id)
    identity = {'credential': key.hex(), 'user_id': user.id.hex(), 'rp': personal.RP}
    owner = dict(identity, schema=personal.YUBIKEY, fingerprint=digest(identity),
                 repo=repo, repo_id=repo_id, approver=approver)
    return personal.register_owner(root, owner, mode=mode)


def authenticate(server, owner, challenge, send):
    personal.check_yubikey(owner)
    key = AttestedCredentialData(bytes.fromhex(owner['credential']))
    if not key.credential_id or key.public_key[3] != -7:
        raise probe.Stopped('credential')
    get, _ = server.authenticate_begin([key], challenge=challenge, user_verification=probe.UV, hints=probe.HINTS)
    reply = probe.request(send, 'authenticate', get)
    # Persist only the public verification material. The runtime verifies it
    # now and again on each read, including after the bridge has exited.
    data = reply['response']
    return {**{name: reply[name] for name in ('id', 'rawId', 'type')},
            'response': {name: data.get(name) for name in
                         ('clientDataJSON', 'authenticatorData', 'signature', 'userHandle')}}


def run(args):
    root = args.root.resolve(strict=True)
    engine = args.engine_root.resolve(strict=True)
    require_external(root, HERE)
    release.verify_local(root, engine, args.engine_sha, args.ci_sha)
    for name in ('bridge.py', 'confirm.py', 'prepare.py', 'windows.py', 'probe.py'):
        if read_file(HERE / name) != git(engine, 'cat-file', 'blob', args.engine_sha + ':tools/yubikey/' + name):
            raise ValueError('wrong bridge release')
    server = probe.verifier(personal.RP, 'PRISM Personal HG1', probe.issuers())
    if args.register:
        if not args.repo or not args.approver:
            raise ValueError('missing owner')
        return enroll(root, args.repo_id, args.repo, args.approver, server, prompt, probe.exchange)
    if args.repo is not None or args.approver is not None:
        raise ValueError('registration-only arguments')
    def sign(owner, challenge):
        return authenticate(server, owner, challenge, probe.exchange)
    if args.revoke:
        return confirmation.revoke(root, args.repo_id, prompt=prompt, authenticate=sign, mode=project_mode(root))
    if args.v1_hg1:
        if args.l1_report is None or args.ralplan is None or args.hg1_manifest is None:
            raise ValueError('missing --l1-report, --ralplan, or --hg1-manifest for --v1-hg1')
        return confirmation.confirm_v1_strict(
            root, args.repo_id, engine, args.engine_sha, args.ci_sha, args.l1_report, args.v1_hg1,
            ralplan_path=args.ralplan, hg1_manifest_path=args.hg1_manifest,
            intent_path=args.intent, skip_interview=bool(args.skip_interview),
            prompt=prompt, authenticate=sign)
    # A WSL process started by Windows does not inherit an interactive Linux shell.
    for name, path in (('PRISM_UNDINE_ROOT', args.undine_root), ('PRISM_PDK_ROOT', args.pdk_root),
                       ('PRISM_OSDI_STORE', args.osdi_store)):
        if path is None and name == 'PRISM_OSDI_STORE':
            continue
        if path is None or not path.is_absolute() or not path.is_dir():
            raise probe.Stopped('environment')
        require_external(root, path)
        os.environ[name] = str(path)
    return confirmation.confirm(root, args.repo_id, engine, args.engine_sha, args.ci_sha, args.checkpoint_run,
                           prompt=prompt, authenticate=sign)


def main(argv):
    account = pwd.getpwuid(os.geteuid())
    if (os.environ.get('WSL_DISTRO_NAME') != 'PRISM' or account.pw_name != 'prism-gate'
            or os.geteuid() <= 0 or Path.home() != Path(account.pw_dir) or Path.home().stat().st_uid != os.geteuid()
            or HERE.parents[1] != Path('/opt/prism-gate/engine') or Path.cwd() != HERE.parents[1]
            or sys.prefix != '/opt/prism-gate/venv'):
        raise ValueError('expected dedicated PRISM Gatekeeper')
    if argv == ['--check']:
        probe.verifier(personal.RP, 'PRISM Personal HG1', probe.issuers())
        emit({'step': 'ready', 'rp': personal.RP, 'hardware_tested': False})
        return 0
    parser = argparse.ArgumentParser(allow_abbrev=False)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--register', action='store_true')
    action.add_argument('--revoke', action='store_true')
    action.add_argument('--checkpoint-run', type=Path)
    action.add_argument('--v1-hg1', choices=('Approve', 'Reject'))
    parser.add_argument('--l1-report', type=Path)
    parser.add_argument('--ralplan', type=Path)
    parser.add_argument('--hg1-manifest', type=Path)
    parser.add_argument('--intent', type=Path)
    parser.add_argument('--skip-interview', action='store_true')
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--repo-id', required=True, type=int)
    parser.add_argument('--engine-root', required=True, type=Path)
    parser.add_argument('--engine-sha', required=True)
    parser.add_argument('--ci-sha', required=True)
    parser.add_argument('--repo')
    parser.add_argument('--approver')
    parser.add_argument('--undine-root', type=Path)
    parser.add_argument('--pdk-root', type=Path)
    parser.add_argument('--osdi-store', type=Path)
    args = parser.parse_args(argv)
    if (args.engine_root != HERE.parents[1] or args.root.parent != Path(account.pw_dir)/'prism-chips'
            or args.root.resolve(strict=True) != args.root or args.root.stat().st_uid != os.geteuid()):
        raise ValueError('expected fixed engine and independent Gatekeeper checkout')
    result = run(args)
    emit({'step': 'done', 'result': result})
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:
        # No native exception, device identifier, response or local path crosses the UI boundary.
        emit({'step': 'stopped', 'reason': str(exc) if isinstance(exc, probe.Stopped) else 'verification'})
        sys.exit(2)
