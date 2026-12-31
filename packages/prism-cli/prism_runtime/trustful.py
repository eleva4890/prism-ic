"""Operator-delegated software signing for trustful mode (interactive TTY or explicit chat flags)."""
import json
import os
from pathlib import Path
import subprocess
import sys

from prism_core.attestation import REJECT_TAGS
from prism_core.canonical import hex_digest
from . import approval, confirmation, personal, release
from .documents import load_json, safe_path
from .git_snapshot import Source
from .github import require_origin


def _operator():
    uid = os.geteuid()
    if not uid:
        raise ValueError('trustful signing cannot run as root')
    home = Path.home()
    try:
        resolved = home.resolve(strict=True)
        owner = home.stat().st_uid
    except OSError as exc:
        raise ValueError('trustful signing requires a non-root user with its own HOME') from exc
    if resolved != home or owner != uid:
        raise ValueError('trustful signing requires a non-root user with its own HOME')


def _prompt(card):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError('trustful requires an interactive operator terminal or explicit chat confirmation flags')
    print('PRISM HG1 / trustful  この端末の専用鍵で署名します。YubiKey による本人確認はありません。',
          file=sys.stderr)
    if card['action'] == 'Register':
        print('裁定はローカル台帳に記録します。古い状態を復元すると取消が失われる場合があります。', file=sys.stderr)
    for key, value in card.items():
        # Escape terminal control sequences and bidi overrides in untrusted review text.
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
        print(key, ''.join(c if c.isprintable() else ascii(c)[1:-1] for c in text), file=sys.stderr)

    def answer(label):
        print(label, file=sys.stderr, end=' > ', flush=True)
        line = sys.stdin.readline(4096)
        if not line.endswith('\n') or not line.strip():
            raise ValueError('cancelled')
        return line.strip()

    feedback = {key: answer(key) for key in REJECT_TAGS} if card['action'] == 'Reject' else {}
    expected = f"{card['action']} {card['repository_id']}"
    accepted = {}
    from prism_core.review_facts import acceptance_digest
    if acceptance := acceptance_digest(card):
        expected += ' ACCEPT ' + acceptance
        accepted['accept_review_dissent'] = acceptance
    if answer(f'続行する場合は {expected} と入力（空欄で中止）') != expected:
        raise ValueError('cancelled')
    return {'confirm': True, 'feedback': feedback, **accepted}


def _feedback_args(args, *, required):
    values = (args.reason, args.constraints, args.hints)
    if required:
        if any(not v for v in values):
            raise ValueError('Reject requires --reason, --constraints and --hints')
        return dict(zip(REJECT_TAGS, values, strict=True))
    if any(v is not None for v in values):
        raise ValueError('--reason, --constraints and --hints are only valid with Reject')
    return {}


def _sign(root, owner, challenge):
    personal.check_trustful(owner)
    folder = personal.directory(root, owner['repo_id'])
    key = safe_path(folder, 'signer')
    if (folder.resolve(strict=True) != folder or folder.stat().st_uid != os.geteuid()
            or folder.stat().st_mode & 0o077 or key.stat().st_uid != os.geteuid() or key.stat().st_mode & 0o077
            or load_json(safe_path(folder, 'owner.json')) != owner):
        raise ValueError('untrusted trustful key or registration')
    proc = subprocess.run([personal.KEYGEN, '-q', '-Y', 'sign', '-f', 'signer', '-n', personal.TRUSTFUL_NAMESPACE],
                          cwd=folder, env=personal.KEY_ENV, input=challenge, capture_output=True,
                          start_new_session=True, timeout=10)
    if proc.returncode:
        raise ValueError('trustful signing failed')
    return proc.stdout.decode('ascii')


def run(args):
    _operator()
    root = args.root.resolve(strict=True)
    mode = getattr(args, 'mode', 'undine')
    release.verify_local(root, args.engine_root, args.engine_sha, args.ci_sha)
    if args.register:
        if not args.repo or not args.approver:
            raise ValueError('registration requires --repo and --approver')
        require_origin(root, args.repo, mode=mode)
        if personal.directory(root, args.repo_id).exists():
            raise ValueError('existing Personal registration, cannot switch approval mode')
        if not getattr(args, 'confirm_register', False):
            _prompt(dict(action='Register', repository=args.repo, repository_id=args.repo_id,
                         approver=args.approver))
        return personal.register_owner(
            root,
            dict(schema=personal.TRUSTFUL, repo=args.repo, repo_id=args.repo_id, approver=args.approver),
            mode=mode,
        )
    if any(x is not None for x in (args.repo, args.approver)):
        raise ValueError('registration-only arguments')

    if getattr(args, 'inspect', False):
        if mode != 'chip':
            raise ValueError('--inspect is only supported with --mode chip')
        l1_rep = getattr(args, 'l1_report', None)
        rp_path = getattr(args, 'ralplan', None)
        hm_path = getattr(args, 'hg1_manifest', None)
        if l1_rep is None or rp_path is None or hm_path is None:
            raise ValueError('chip HG1 --inspect requires --l1-report, --ralplan, and --hg1-manifest')
        return confirmation.inspect_v1_subject(
            root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha, l1_rep,
            ralplan_path=rp_path, hg1_manifest_path=hm_path,
            intent_path=getattr(args, 'intent', None),
            epoch_handoff_path=getattr(args, 'epoch_handoff', None),
            skip_interview=bool(getattr(args, 'skip_interview', False)),
            method=personal.TRUSTFUL,
        )

    if getattr(args, 'activate', False):
        if mode != 'chip':
            raise ValueError('--activate on hg1-trustful is only supported with --mode chip (use hg1-decision for undine)')
        target = getattr(args, 'commit', None) or Source.current(root).head
        return approval.activate_v1_freeze(
            root, args.repo_id, target,
            freeze_attestation_out=getattr(args, 'freeze_attestation_out', None),
        )

    if getattr(args, 'latest', False):
        return approval.decide(
            root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
            latest=True, mode=mode,
        )

    def sign(owner, challenge):
        return _sign(root, owner, challenge)

    if args.revoke:
        confirm_id = getattr(args, 'confirm_repo_id', None)
        if confirm_id is not None:
            if confirm_id != args.repo_id:
                raise ValueError('confirm_repo_id mismatch')

            def revoke_prompt(_card):
                return {'confirm': True, 'feedback': {}}

            prompt_fn = revoke_prompt
        else:
            prompt_fn = _prompt
        return confirmation.revoke(root, args.repo_id, method=personal.TRUSTFUL, prompt=prompt_fn, authenticate=sign,
                                   mode=mode)

    if mode == 'chip' and getattr(args, 'decision', None) is not None:
        l1_rep = getattr(args, 'l1_report', None)
        rp_path = getattr(args, 'ralplan', None)
        hm_path = getattr(args, 'hg1_manifest', None)
        if l1_rep is None or rp_path is None or hm_path is None:
            raise ValueError('chip HG1 approval requires --l1-report, --ralplan, and --hg1-manifest')
        confirm_subject = getattr(args, 'confirm_subject', None)
        if confirm_subject is not None:
            expected_sha = hex_digest(confirm_subject, 'confirm subject')

            def chip_prompt(card):
                if card['subject_sha256'] != expected_sha:
                    raise ValueError('HG1 subject_sha256 mismatch')
                answer = {'confirm': True, 'feedback': _feedback_args(args, required=args.decision == 'Reject')}
                if getattr(args, 'accept_review_dissent', None):
                    answer['accept_review_dissent'] = args.accept_review_dissent
                return answer

            v1_prompt = chip_prompt
        else:
            v1_prompt = _prompt
        return confirmation.confirm_v1_trustful(
            root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha, l1_rep, args.decision,
            ralplan_path=rp_path, hg1_manifest_path=hm_path,
            intent_path=getattr(args, 'intent', None),
            epoch_handoff_path=getattr(args, 'epoch_handoff', None),
            skip_interview=bool(getattr(args, 'skip_interview', False)),
            prompt=v1_prompt, authenticate=sign,
        )

    if getattr(args, 'decision', None) is not None:
        if not getattr(args, 'confirm_subject', None):
            raise ValueError('--decision requires --confirm-subject <subject_sha256>')
        feedback = _feedback_args(args, required=args.decision == 'Reject')
        return confirmation.confirm_direct(root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
                                           args.decision, args.confirm_subject, feedback=feedback,
                                           authenticate=sign, method=personal.TRUSTFUL)

    confirm_subject = getattr(args, 'confirm_subject', None)
    if confirm_subject is not None:
        expected_sha = hex_digest(confirm_subject, 'confirm subject')

        def chat_prompt(card):
            if card['subject_sha256'] != expected_sha:
                raise ValueError('HG1 subject_sha256 mismatch')
            return {'confirm': True, 'feedback': _feedback_args(args, required=card['action'] == 'Reject')}

        confirm_prompt = chat_prompt
    else:
        confirm_prompt = _prompt
    return confirmation.confirm(root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
                                args.checkpoint_run, method=personal.TRUSTFUL,
                                prompt=confirm_prompt, authenticate=sign)
