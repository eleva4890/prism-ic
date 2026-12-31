"""Single-user Personal store. The PC and its owner are trusted, chip files are not."""
import base64
import fcntl
import os
import pwd
import re
import subprocess
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from time import monotonic, sleep, time

from prism_core import hg1
from prism_core.attestation import (
    REJECT_TAGS,
    positive_id,
    signature_challenge,
    validate_decision,
    validate_epoch_transition_vote,
    validate_revocation,
)
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest

from .documents import load_json, read_file, safe_path
from .git_snapshot import require_external
from .github import diagnose_origin, require_origin

NAMESPACE = 'prism-personal-hg1-v1'
TRUSTFUL_NAMESPACE = 'prism-trustful-hg1-v1'
TRUSTFUL_HG2_NAMESPACE = 'prism-trustful-hg2-v1'
EPOCH_TRANSITION_RECORD_SCHEMA = 'prism.epoch-transition-record/v1'
EPOCH_TRANSITION_FILENAME = 'epoch-transition-00000002.json'
EPOCH_TRANSITION_COMPLETED_SCHEMA = 'prism.epoch-transition-completed/v1'
EPOCH_TRANSITION_COMPLETED_FILENAME = 'epoch-transition-00000002.completed.json'
YUBIKEY = hg1.YUBIKEY
TRUSTFUL = hg1.TRUSTFUL
LEGACY = 'prism.personal-owner/v1'
KEYGEN = '/usr/bin/ssh-keygen'
KEY_ENV = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}
RP = hg1.RP
LOCK_WAIT = 20.0


def receipt_time(earliest, clock=None):
    """Wait out a backwards second boundary. Never round a future instant into validity."""
    clock = clock or time
    now = int(clock())
    if type(earliest) is int and earliest == now + 1:
        deadline = monotonic() + 1.1
        while now < earliest and monotonic() < deadline:
            sleep(0.025)
            now = int(clock())
    return now


def directory(root, repo_id):
    if pwd.getpwuid(os.geteuid()).pw_name == 'prism-worker':
        raise ValueError('the Pi controller cannot access Personal state')
    folder = Path.home()/'.local/state/prism/personal-v1'/str(positive_id(repo_id))
    require_external(root, folder)
    require_external(root, Path('/tmp'))
    return folder


def store(path, value):
    # A partial record fails closed. Never replace a previous vote or anchor.
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    parent = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def register_owner(root, profile, *, mode='undine'):
    repo_id = positive_id(profile['repo_id'])
    require_origin(root, profile['repo'], mode=mode)
    folder = directory(root, repo_id)
    if profile['schema'] == TRUSTFUL:
        fields(profile, {'schema', 'repo', 'repo_id', 'approver'}, 'trustful enrollment')
        if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', profile['approver']):
            raise ValueError('invalid trustful approver')
        if folder.exists():
            raise FileExistsError('existing Personal registration')
    else:
        check_yubikey(profile)
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    if profile['schema'] == TRUSTFUL:
        # Only generate inside the newly claimed private folder. Never import a caller-supplied key.
        proc = subprocess.run([KEYGEN, '-q', '-t', 'ed25519', '-N', '', '-C', 'PRISM-trustful', '-f', 'signer'],
                              cwd=folder, env=KEY_ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        if proc.returncode:
            raise ValueError('trustful key generation failed')
        public = ' '.join(read_file(safe_path(folder, 'signer.pub')).decode('ascii').split()[:2])
        profile = dict(profile, public_key=public, fingerprint=_fingerprint(public))
        check_trustful(profile)
    store(folder/'owner.json', profile)
    return {'status': 'registered', 'repo': profile['repo'], 'repo_id': repo_id, 'fingerprint': profile['fingerprint'],
            'approval_mode': hg1.MODES[profile['schema']]}


def check_yubikey(owner):
    fields(owner, {'schema', 'repo', 'repo_id', 'approver', 'fingerprint', 'rp', 'credential', 'user_id'},
           'Personal YubiKey owner')
    identity = {key: owner[key] for key in ('rp', 'credential', 'user_id')}
    if (owner['schema'] != YUBIKEY or owner['rp'] != RP
            or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', owner['approver'])
            or not re.fullmatch('[a-f0-9]{64}', owner['user_id'])
            or not re.fullmatch('[a-f0-9]{2,8192}', owner['credential']) or len(owner['credential']) % 2
            or owner['fingerprint'] != digest(identity)):
        raise ValueError('invalid Personal YubiKey registration')


def record_rename_alias(root, repo_id, *, new_repo, owner_id, verified_sha, confirmed_by, mode='chip'):
    """Record an append-only rename alias after human confirmation without modifying owner.json or old signatures."""
    folder = directory(root, repo_id)
    if not folder.is_dir() or folder.stat().st_uid != os.geteuid() or folder.stat().st_mode & 0o077:
        raise ValueError('expected an existing private Personal registration directory')
    owner = load_json(safe_path(folder, 'owner.json'))
    if positive_id(owner['repo_id']) != positive_id(repo_id):
        raise ValueError('wrong Personal registration')
    require_origin(root, new_repo, mode=mode)
    alias_path = safe_path(folder, 'origin-alias.json')
    if alias_path.exists():
        raise FileExistsError('origin alias already recorded for this repository')
    record = {
        'schema': 'prism.personal-origin-alias/v1',
        'repo_id': positive_id(repo_id),
        'owner_id': positive_id(owner_id),
        'old_repo': owner['repo'],
        'new_repo': new_repo,
        'verified_sha': commit_sha(verified_sha),
        'confirmed_by': str(confirmed_by).strip() or owner['approver'],
        'preserves_owner_and_signatures': True,
    }
    store(alias_path, record)
    return record


def _check_origin_or_alias(root, folder, owner, eff_mode):
    try:
        require_origin(root, owner['repo'], mode=eff_mode)
        return
    except ValueError:
        alias_path = folder / 'origin-alias.json'
        if not alias_path.is_file():
            raise
        alias = load_json(safe_path(folder, 'origin-alias.json'))
        fields(
            alias,
            {'schema', 'repo_id', 'owner_id', 'old_repo', 'new_repo', 'verified_sha', 'confirmed_by',
             'preserves_owner_and_signatures'},
            'Personal origin alias',
        )
        if (
            alias['schema'] != 'prism.personal-origin-alias/v1'
            or positive_id(alias['repo_id']) != positive_id(owner['repo_id'])
            or alias['old_repo'] != owner['repo']
            or alias['preserves_owner_and_signatures'] is not True
        ):
            raise ValueError('invalid Personal origin alias') from None
        diag = diagnose_origin(root, mode=eff_mode, expected_repo=alias['new_repo'])
        if not diag['ok']:
            raise ValueError(f'GitHub check failed: origin alias mismatch ({diag["reason"]})') from None


_LOCK_STATE = threading.local()


def _validate_locked_owner(root, folder, repo_id, mode):
    owner = load_json(safe_path(folder, 'owner.json'))
    if positive_id(owner['repo_id']) != repo_id:
        raise ValueError('wrong Personal registration')
    if owner['schema'] == YUBIKEY:
        check_yubikey(owner)
    elif owner['schema'] == TRUSTFUL:
        check_trustful(owner)
    elif owner['schema'] == LEGACY:
        fields(owner, {'schema', 'repo', 'repo_id', 'public_key', 'approver', 'fingerprint'}, 'Personal owner')
        _signer(owner)
    else:
        raise ValueError('unknown Personal registration')
    eff_mode = mode if mode is not None else ('chip' if str(owner.get('repo', '')).startswith('local/') else 'undine')
    _check_origin_or_alias(root, folder, owner, eff_mode)
    return owner


@contextmanager
def locked(root, repo_id, *, mode=None):
    folder = directory(root, repo_id)
    if not folder.is_dir() or folder.stat().st_uid != os.geteuid() or folder.stat().st_mode & 0o077:
        raise ValueError('expected a private Personal registration directory')
    st_folder = folder.lstat()
    lock_key = (st_folder.st_dev, st_folder.st_ino, os.getpid())
    held: set[tuple[int, int, int]] | None = getattr(_LOCK_STATE, 'held', None)
    if held is None:
        held = set()
        _LOCK_STATE.held = held
    if lock_key in held:
        owner = _validate_locked_owner(root, folder, repo_id, mode)
        yield folder, owner
        return
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        deadline = monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if monotonic() >= deadline:
                    raise ValueError('Personal ledger busy, timed out waiting for lock') from None
                sleep(0.05)
        if not os.path.samestat(os.fstat(fd), folder.lstat()):
            raise ValueError('changed Personal registration during lock wait')
        owner = _validate_locked_owner(root, folder, repo_id, mode)
        held.add(lock_key)
        try:
            yield folder, owner
        finally:
            held.discard(lock_key)
    finally:
        os.close(fd)


def check_trustful(owner):
    fields(owner, {'schema', 'repo', 'repo_id', 'approver', 'fingerprint', 'public_key'},
           'trustful registration')
    if owner['schema'] != TRUSTFUL:
        raise ValueError('trustful registration required')
    _signer(owner)


def _fingerprint(key):
    if not isinstance(key, str) or not re.fullmatch('ssh-ed25519 [a-zA-Z0-9+/]{68}', key):
        raise ValueError('invalid Ed25519 public key')
    blob = base64.b64decode(key.split()[1], validate=True)
    if not blob.startswith(b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20'):
        raise ValueError('invalid Ed25519 public key')
    return 'SHA256:' + base64.b64encode(sha256(blob).digest()).decode().rstrip('=')


def _signer(policy):
    if policy.get('schema') not in (LEGACY, TRUSTFUL):
        raise ValueError('not an Ed25519 Personal registration')
    principal, key = policy['approver'], policy['public_key']
    if not isinstance(principal, str) or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', principal):
        raise ValueError('invalid HG1 signer')
    if _fingerprint(key) != policy['fingerprint']:
        raise ValueError('different Ed25519 public key fingerprint')
    return principal, key


def _signature(policy, payload, signature):
    # Match only a single plain Ed25519 key and a literal principal (no signer patterns/options).
    principal, key = _signer(policy)
    namespace = TRUSTFUL_NAMESPACE if policy['schema'] == TRUSTFUL else NAMESPACE
    if not 0 < len(signature) <= 4096 or not 0 < len(payload) <= 32768:
        raise ValueError('invalid HG1 document size')
    with TemporaryDirectory(prefix='prism-signature-', dir='/tmp') as scratch:
        folder = Path(scratch)
        (folder/'signers').write_text(f'{principal} namespaces="{namespace}" {key}\n', encoding='ascii')
        (folder/'signature').write_bytes(signature)
        proc = subprocess.run([KEYGEN, '-Y', 'verify', '-f', 'signers', '-I', principal,
                               '-n', namespace, '-s', 'signature'], input=payload, cwd=folder, capture_output=True,
                              env=KEY_ENV, timeout=10)
    if proc.returncode:
        raise ValueError('invalid human HG1 signature')


def signed_ballot(owner, bundle):
    if owner['schema'] == YUBIKEY:
        from .webauthn import verify
        check_yubikey(owner)
        if isinstance(bundle, dict) and isinstance(bundle.get('signed'), dict) and bundle['signed'].get('decision') == 'EpochTransition':
            return _verify_epoch_transition_bundle(owner, bundle)
        return verify(owner, bundle)
    software = owner['schema'] == TRUSTFUL
    if software:
        check_trustful(owner)
    if (isinstance(bundle, dict) and isinstance(bundle.get('signed'), dict)
            and bundle['signed'].get('decision') == 'EpochTransition'):
        return _verify_epoch_transition_bundle(owner, bundle)
    fields(bundle, {'signed', 'signature', 'binding'} if software else {'signed', 'signature'}, 'Personal signed response')
    vote, sig = bundle['signed'], bundle['signature']
    if not isinstance(vote, dict) or not isinstance(sig, str) or not sig:
        raise ValueError('invalid Personal signed response')
    payload = signature_challenge(owner, vote, bundle['binding']) if software else canonical(vote)
    _signature(owner, payload, sig.encode('ascii'))
    return vote


def _verify_epoch_transition_bundle(owner, bundle):
    from prism_core.hg2_dossier import chip_hg2_challenge_sha256
    fields(bundle, {'signed', 'binding'}, 'EpochTransition bundle')
    vote, binding = bundle['signed'], bundle['binding']
    fields(
        binding,
        {'schema', 'owner_sha256', 'nonce', 'checkpoint_sha256', 'brief_sha256',
         'display_sha256', 'hg2_auth_mode', 'hg2_ballot', 'hg2_proof'},
        'EpochTransition binding',
    )
    if (binding['schema'] != 'prism.hg2-epoch-transition/v1'
            or binding['owner_sha256'] != digest(owner)
            or binding['checkpoint_sha256'] is not None
            or binding['brief_sha256'] is not None):
        raise ValueError('invalid EpochTransition binding')
    ballot = binding['hg2_ballot']
    ballot_sha = digest(ballot)
    if (not isinstance(ballot, dict)
            or not isinstance(ballot.get('subject'), dict)
            or ballot_sha != vote.get('hg2_ballot_sha256')
            or ballot_sha != binding['display_sha256']
            or ballot.get('effect') != 'NextEpoch'
            or ballot.get('decision') not in ('SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1')
            or ballot['subject'].get('hg1_freeze_sha256') != vote.get('retired_freeze_sha256')
            or ballot.get('sequence') != vote.get('hg2_sequence')
            or ballot['subject'].get('repository_id') != vote.get('repository_id')
            or vote.get('repository_id') != owner['repo_id']):
        raise ValueError('EpochTransition does not match signed HG2 NextEpoch ballot')
    challenge_hex = chip_hg2_challenge_sha256(owner, ballot)
    if owner['schema'] == YUBIKEY:
        from . import webauthn
        if binding['hg2_auth_mode'] != 'strict':
            raise ValueError('strict owner requires strict HG2 proof for EpochTransition')
        webauthn.verify_chip_hg2(owner, bytes.fromhex(challenge_hex), binding['hg2_proof'])
    elif owner['schema'] == TRUSTFUL:
        if binding['hg2_auth_mode'] != 'trustful':
            raise ValueError('trustful owner requires trustful HG2 proof for EpochTransition')
        _verify_trustful_hg2_sig(owner, challenge_hex.encode('ascii'), binding['hg2_proof'])
    else:
        raise ValueError('legacy owner cannot execute EpochTransition')
    return vote


def _verify_trustful_hg2_sig(owner, payload, signature):
    check_trustful(owner)
    principal, pub_key = owner['approver'], owner['public_key']
    if not isinstance(signature, str) or not 0 < len(signature) <= 4096:
        raise ValueError('invalid trustful HG2 signature')
    with TemporaryDirectory(prefix='prism-hg2-sig-', dir='/tmp') as scratch:
        td = Path(scratch)
        (td / 'signers').write_text(
            f'{principal} namespaces="{TRUSTFUL_HG2_NAMESPACE}" {pub_key}\n', encoding='ascii',
        )
        (td / 'signature').write_bytes(signature.encode('ascii'))
        proc = subprocess.run(
            [KEYGEN, '-Y', 'verify', '-f', 'signers', '-I', principal,
             '-n', TRUSTFUL_HG2_NAMESPACE, '-s', 'signature'],
            input=payload, cwd=td, capture_output=True, env=KEY_ENV, timeout=10,
        )
    if proc.returncode:
        raise ValueError('invalid trustful HG2 signature')


def minimum_permitted_epoch(folder: Path) -> int:
    """Return the minimum HG1 Epoch still permitted for this repository (P0-02/P1-13)."""
    min_ep = 1
    for fname in (EPOCH_TRANSITION_FILENAME, EPOCH_TRANSITION_COMPLETED_FILENAME):
        if safe_path(folder, fname).exists():
            min_ep = max(min_ep, 2)
    for i, path in enumerate(sorted(folder.glob('event-*.json')), start=1):
        if path != safe_path(folder, f'event-{i:08d}.json'):
            raise ValueError('Personal sequence gap')
        rec = load_json(path)
        vote = rec['response']['signed']
        if vote.get('decision') == 'EpochTransition':
            min_ep = max(min_ep, int(vote.get('to_epoch', 2)))
        elif vote.get('decision') in ('Approve', 'Reject'):
            subj = vote.get('subject') or {}
            if subj.get('ci', {}).get('gate') == 'prism.v1-hg1/v1':
                min_ep = max(min_ep, int((subj.get('hg1') or {}).get('epoch', 1)))
    return min_ep


def load_active_epoch_transition(folder: Path, *, to_epoch: int = 2, require_completed: bool = True) -> dict:
    """Load the committed Epoch transition record; by default require durable completion (P0-02)."""
    if to_epoch != 2:
        raise ValueError(f'PND-MACRO-EPOCH: no released transition record for Epoch {to_epoch}')
    path = safe_path(folder, EPOCH_TRANSITION_FILENAME)
    if not path.is_file() or path.is_symlink():
        raise ValueError('missing committed Epoch 1 -> 2 transition record; run prism epoch-transition first')
    rec = load_json(path)
    if not isinstance(rec, dict) or rec.get('schema') != EPOCH_TRANSITION_RECORD_SCHEMA:
        raise ValueError('corrupted Epoch transition record schema')
    if require_completed:
        comp_path = safe_path(folder, EPOCH_TRANSITION_COMPLETED_FILENAME)
        if not comp_path.is_file() or comp_path.is_symlink():
            raise ValueError(
                'Epoch 1 -> 2 transition is incomplete (prior Worker revocations not yet finalized); '
                'resume prism epoch-transition before approving Epoch 2'
            )
        comp = load_json(comp_path)
        if (not isinstance(comp, dict)
                or comp.get('schema') != EPOCH_TRANSITION_COMPLETED_SCHEMA
                or comp.get('repository_id') != rec.get('repository_id')
                or comp.get('from_epoch') != rec.get('from_epoch')
                or comp.get('to_epoch') != int(to_epoch)
                or comp.get('hg2_ballot_sha256') != rec.get('hg2_ballot_sha256')
                or comp.get('retired_freeze_sha256') != rec.get('retired_freeze_sha256')
                or type(comp.get('transition_event_sequence')) is not int
                or comp['transition_event_sequence'] < 2
                or comp.get('revocations_verified') is not True):
            raise ValueError('corrupted or mismatched Epoch 1 -> 2 transition completion record')
    return rec


def has_active_epoch_transition_vote(folder: Path, owner: dict, *, hg2_ballot_sha256: str) -> bool:
    """Return True iff the transition is durably completed and latest non-Reject decision matches."""
    last, _, phase = history(folder, owner)
    if last is None or phase != 'clear':
        return False
    comp_path = safe_path(folder, EPOCH_TRANSITION_COMPLETED_FILENAME)
    if not comp_path.is_file() or comp_path.is_symlink():
        return False
    comp = load_json(comp_path)
    if (not isinstance(comp, dict)
            or comp.get('schema') != EPOCH_TRANSITION_COMPLETED_SCHEMA
            or comp.get('hg2_ballot_sha256') != hg2_ballot_sha256):
        return False
    last_non_reject = None
    for i, path in enumerate(sorted(folder.glob('event-*.json')), start=1):
        if path != safe_path(folder, f'event-{i:08d}.json'):
            raise ValueError('Personal sequence gap')
        rec = load_json(path)
        vote = rec['response']['signed']
        if vote.get('decision') != 'Reject':
            last_non_reject = vote
    return (
        isinstance(last_non_reject, dict)
        and last_non_reject.get('decision') == 'EpochTransition'
        and last_non_reject.get('hg2_ballot_sha256') == hg2_ballot_sha256
    )


def check_owner(owner, vote):
    if vote.get('decision') not in ('Approve', 'Reject') or not isinstance(vote.get('subject'), dict):
        raise ValueError('expected a Personal Approve or Reject decision')
    subject = vote['subject']
    ci = subject['ci']
    if (subject['fingerprint'] != owner['fingerprint'] or subject['approver'] != owner['approver']
            or ci['repository'] != owner['repo'] or positive_id(ci['repository_id']) != owner['repo_id']):
        raise ValueError('wrong Personal signer or project')
    return commit_sha(ci['base_sha'])


def original_vote(vote):
    return {**vote, **(dict.fromkeys(REJECT_TAGS, '') if vote['decision'] == 'Reject' else {})}


def history(folder, owner, *, candidate=None):
    """Verify every available local record. The Gatekeeper owns the ledger and its retention."""
    prior = None
    seen: set[str] = set()
    last = None
    records = []
    for i, path in enumerate(sorted(folder.glob('event-*.json')), start=1):
        if path != safe_path(folder, f'event-{i:08d}.json'):
            raise ValueError('Personal sequence gap')
        records.append(load_json(path))
    if candidate is not None:
        records.append(candidate)
    for i, last in enumerate(records, start=1):
        fields(last, {'response', 'recorded_at', 'checkpoint'}, 'Personal record')
        vote = signed_ballot(owner, last['response'])
        recorded = last['recorded_at']
        if type(recorded) is not int or not 0 < recorded <= receipt_time(recorded):
            raise ValueError('invalid receipt time')
        if vote['decision'] == 'Revoke':
            validate_revocation(vote, prior, recorded)
            if last['checkpoint'] is not None:
                raise ValueError('unexpected checkpoint for revocation')
        elif vote['decision'] == 'EpochTransition':
            validate_epoch_transition_vote(vote, prior, recorded)
            if last['checkpoint'] is not None:
                raise ValueError('unexpected checkpoint for EpochTransition')
        else:
            base = check_owner(owner, vote)
            proof = last['checkpoint']
            if owner['schema'] in hg1.MODES and proof is None:
                raise ValueError('missing foreground checkpoint')
            if proof is not None:
                fields(proof, {'journal_sha256', 'vote'}, 'Personal checkpoint')
                hex_digest(proof['journal_sha256'], 'checkpoint journal')
                if canonical(proof['vote']) != canonical(original_vote(vote)):
                    raise ValueError('changed checkpoint')
            validate_decision(vote['subject'], vote, recorded if proof else vote['issued_at'],
                              sequence=i, previous=digest(prior) if prior else None)
            if base in seen or (prior and prior['decision'] == 'Approve') or vote['issued_at'] > recorded:
                raise ValueError('duplicate decision or changed checkpoint')
            seen.add(base)
        prior = vote
    phase = hg1.replay(owner, records) if owner['schema'] in hg1.MODES else None
    return last, seen, phase


def append(folder, owner, response, now, checkpoint):
    """Validate under the caller's exclusive lock before committing one signed receipt."""
    if owner['schema'] not in hg1.MODES:
        raise ValueError('read-only HG1 registration')
    row = {'response': response, 'recorded_at': now, 'checkpoint': checkpoint}
    _, _, phase = history(folder, owner, candidate=row)
    vote = response['signed']
    dispatch = receipt_time(now)
    if dispatch < now or not hg1.timely(vote['issued_at'], dispatch):
        raise ValueError('invalid commit time or expired HG1 decision')
    store(folder/f"event-{vote['sequence']:08d}.json", row)
    return phase
