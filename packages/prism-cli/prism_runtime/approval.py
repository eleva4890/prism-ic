"""Personal HG1. Verify original Pi records, live CI and a signed decision before manual merge."""
import os
from pathlib import Path
import pwd
import subprocess
from tempfile import TemporaryDirectory
from time import time

from prism_core import hg1
from prism_core.attestation import (
    RUN_ID,
    challenge,
    checkpoint_subject,
    positive_id,
    rejection,
)
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest
from prism_core.dag import compile_dag
from prism_core.plan import PLAN_PATH, validate_plan

from prism_runtime import intake, personal, release
from prism_runtime.documents import load_json, parse_dag, parse_json, parse_quantities, read_file, safe_path
from prism_runtime.git_snapshot import Revision, Source, commit_parents, git, require_external
from .observe import verify_external

FREEZE_ATTESTATION_SCHEMA = 'prism.hg1-freeze-attestation/v1'
FREEZE_ATTESTATION_NAMESPACE = 'prism-hg1-freeze-attestation-v1'
FREEZE_ATTESTATION_DEFAULT_TTL_SEC = 7 * 86_400
FREEZE_ATTESTATION_MAX_TTL_SEC = 30 * 86_400


def _live(owner):
    if owner['schema'] not in hg1.MODES:
        raise ValueError('legacy Ed25519 history is read-only')


def enroll(args):
    """Read the completed review at the original base. Never turn it into a human vote."""
    with personal.locked(args.root, args.repo_id) as (folder, owner):
        _live(owner)
        bindings, report = intake.inspect(args)
        record = dict(bindings, schema='prism.personal-intake/v1', pr=positive_id(args.pr),
                      head_sha=commit_sha(args.head), merge_sha=commit_sha(args.merge),
                      records_sha256=digest(report['records_sha256']), owner_sha256=digest(owner))
        personal.store(folder/f'review-{args.merge}.json', record)
        return dict(report, status='review_imported', intake_sha256=digest(record), approval_mode=hg1.MODES[owner['schema']])


def _profile(folder, owner, merge, revision, ci):
    record = load_json(safe_path(folder, f'review-{commit_sha(merge)}.json'))
    fields(record, {'schema', 'pr', 'base_sha', 'head_sha', 'merge_sha', 'engine_sha', 'ci_sha',
                    'pi_run_id', 'pi_manifest', 'pi_manifest_sha256', 'evidence', 'submission',
                    'records_sha256', 'owner_sha256'}, 'Personal intake')
    if (record['schema'] != 'prism.personal-intake/v1' or record['owner_sha256'] != digest(owner)
            or record['merge_sha'] != merge or record['engine_sha'] != commit_sha(revision)
            or record['ci_sha'] != commit_sha(ci) or not RUN_ID.fullmatch(record['pi_run_id'])):
        raise ValueError('wrong Personal intake or release pins')
    hex_digest(record['records_sha256'], 'original Pi record digest')
    return {**owner, **record}


def _anchor(repo_id, last, merged):
    subject = last['response']['signed']['subject']
    hg1_part = subject['hg1']
    extra = {}
    for key in ('ralplan_sha256', 'hg1_manifest_sha256'):
        if key in hg1_part:
            extra[key] = hex_digest(hg1_part[key], key)
    return {'schema': 'prism.personal-freeze/v1', 'epoch': int(hg1_part.get('epoch', 1)), 'repository_id': repo_id,
            'subject_sha256': digest(subject), 'decision_sha256': digest(last), 'merged_sha': commit_sha(merged),
            'contract_sha256': hg1_part['contract_sha256'], 'work': subject['work'],
            'watchlist': subject['watchlist'], **extra}


def active_freeze(folder, owner, revision, ci, merged, request, head):
    """Read the already activated vote. Never activate on a descendant or depend on a moving PR ref."""
    _live(owner)
    last, _, phase = personal.history(folder, owner)
    if not last or not last['checkpoint'] or last['response']['signed']['decision'] != 'Approve':
        raise ValueError('no active Personal approval')
    vote = last['response']['signed']
    subject = vote['subject']
    refs = subject['ci']
    policy = _profile(folder, owner, refs['merge_sha'], revision, ci)
    anchor = _anchor(owner['repo_id'], last, merged)
    stored = read_file(safe_path(folder, f"freeze-{vote['sequence']:08d}.json"))
    if (digest(policy) != subject['profile_sha256']
            or not isinstance(subject['work'], list) or not subject['work']
            or any(not isinstance(w, str) or not w for w in subject['work'])
            or refs['base_sha'] != request['base_sha'] or refs['head_sha'] != head
            or refs['engine_sha'] != revision or refs['ci_sha'] != ci
            or anchor['contract_sha256'] != request['contract_sha256']
            or digest(request) != subject['hg1']['request_sha256']):
        raise ValueError('different Personal Freeze, HG1 history, release or contract')
    hg1.authority(phase, owner, last, anchor, stored=stored, merged=merged, activate=False)
    return anchor


def verify_oracle_freeze_locked(folder, owner, merged, work_id=None):
    """Verify an already-activated Personal HG1 Freeze while caller holds `personal.locked`."""
    _live(owner)
    last, _, phase = personal.history(folder, owner)
    if not last or not last['checkpoint'] or last['response']['signed']['decision'] != 'Approve':
        raise ValueError('no active Personal HG1 approval')
    vote = last['response']['signed']
    if vote['subject']['ci'].get('gate') == 'prism.v1-hg1/v1':
        hg1_part = vote['subject'].get('hg1') or {}
        hex_digest(hg1_part.get('ralplan_sha256'), 'v1 HG1 ralplan_sha256')
        hex_digest(hg1_part.get('hg1_manifest_sha256'), 'v1 HG1 hg1_manifest_sha256')
    anchor = _anchor(owner['repo_id'], last, merged)
    stored = read_file(safe_path(folder, f"freeze-{vote['sequence']:08d}.json"))
    hg1.authority(phase, owner, last, anchor, stored=stored, merged=merged, activate=False)
    if work_id is not None and work_id not in anchor['work']:
        raise ValueError(f'work {work_id} is not unlocked by the active HG1 Freeze')
    return anchor


def verify_oracle_freeze(root, repo_id, merged, work_id=None):
    """Verify an already-activated Personal HG1 Freeze (Strict YubiKey or trustful) for Work execution."""
    with personal.locked(root, repo_id, mode='chip') as (folder, owner):
        return verify_oracle_freeze_locked(folder, owner, merged, work_id=work_id)


def _sign_freeze_attestation_trustful(folder: Path, owner: dict, payload_hex: str) -> str:
    personal.check_trustful(owner)
    key = safe_path(folder, 'signer')
    if (folder.resolve(strict=True) != folder or folder.stat().st_uid != os.geteuid()
            or folder.stat().st_mode & 0o077 or key.stat().st_uid != os.geteuid() or key.stat().st_mode & 0o077
            or load_json(safe_path(folder, 'owner.json')) != owner):
        raise ValueError('untrusted trustful key or registration')
    proc = subprocess.run(
        [personal.KEYGEN, '-q', '-Y', 'sign', '-f', 'signer', '-n', FREEZE_ATTESTATION_NAMESPACE],
        cwd=folder, env=personal.KEY_ENV, input=payload_hex.encode('ascii'), capture_output=True,
        start_new_session=True, timeout=10,
    )
    if proc.returncode:
        raise ValueError('trustful freeze attestation signing failed')
    return proc.stdout.decode('ascii')


def _verify_freeze_attestation_trustful(owner_public: dict, payload_hex: str, signature: str) -> None:
    pub_key = owner_public.get('public_key')
    principal = owner_public.get('approver')
    fp = owner_public.get('fingerprint')
    if (not isinstance(pub_key, str) or not isinstance(principal, str) or not principal
            or fp != personal._fingerprint(pub_key)
            or not isinstance(signature, str) or not 0 < len(signature) <= 4096):
        raise ValueError('invalid trustful freeze attestation key or signature')
    with TemporaryDirectory(prefix='prism-frz-sig-', dir='/tmp') as scratch:
        td = Path(scratch)
        (td / 'signers').write_text(
            f'{principal} namespaces="{FREEZE_ATTESTATION_NAMESPACE}" {pub_key}\n', encoding='ascii',
        )
        (td / 'signature').write_bytes(signature.encode('ascii'))
        proc = subprocess.run(
            [personal.KEYGEN, '-Y', 'verify', '-f', 'signers', '-I', principal,
             '-n', FREEZE_ATTESTATION_NAMESPACE, '-s', 'signature'],
            input=payload_hex.encode('ascii'), cwd=td, capture_output=True, env=personal.KEY_ENV, timeout=10,
        )
    if proc.returncode:
        raise ValueError('invalid trustful freeze attestation signature')


def _write_public_attestation(out_path: Path, doc: dict) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f'.{out_path.name}.tmp.{os.getpid()}')
    with os.fdopen(os.open(tmp_path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o644), 'wb') as stream:
        stream.write(canonical(doc) + b'\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(tmp_path, 0o644)
    os.replace(tmp_path, out_path)


def _track_attestation_path(folder: Path, out_path: Path) -> None:
    tracker = safe_path(folder, 'freeze-attestations.json')
    paths: list[str] = []
    if tracker.is_file():
        raw = load_json(tracker)
        raw_paths = raw.get('paths') if isinstance(raw, dict) else None
        if isinstance(raw_paths, list):
            paths = [str(x) for x in raw_paths if isinstance(x, str)]
    resolved = str(out_path.resolve())
    if resolved not in paths:
        paths.append(resolved)
    tmp = safe_path(folder, f'.freeze-attestations.tmp.{os.getpid()}')
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), 'wb') as stream:
        stream.write(canonical({'schema': 'prism.freeze-attestation-index/v1', 'paths': paths}))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, tracker)


def invalidate_freeze_attestations(folder: Path) -> list[str]:
    """Mark any Gate-exported HG1 freeze attestation files as revoked on HG1 revocation (P1-01)."""
    tracker = folder / 'freeze-attestations.json'
    if not tracker.is_file():
        return []
    raw = load_json(tracker)
    revoked_paths: list[str] = []
    raw_paths = raw.get('paths') if isinstance(raw, dict) else None
    if not isinstance(raw_paths, list):
        return revoked_paths
    for p_str in raw_paths:
        p = Path(str(p_str))
        if not p.is_file() or p.is_symlink():
            continue
        try:
            doc = load_json(p)
            if isinstance(doc, dict) and doc.get('schema') == FREEZE_ATTESTATION_SCHEMA:
                doc['revoked'] = True
                doc['revoked_at'] = int(time())
                doc['proof'] = {'revoked': True}
                _write_public_attestation(p, doc)
                revoked_paths.append(str(p))
        except (OSError, ValueError):
            continue
    return revoked_paths


def export_freeze_attestation_locked(
    folder: Path,
    owner: dict,
    root: Path,
    merged: str,
    output_path: Path,
    *,
    ttl_sec: int = FREEZE_ATTESTATION_DEFAULT_TTL_SEC,
) -> dict:
    """Export a Gate-signed, read-only public HG1 Freeze Attestation readable by `prism-worker` (P1-01)."""
    if type(ttl_sec) is not int or not (60 <= ttl_sec <= FREEZE_ATTESTATION_MAX_TTL_SEC):
        raise ValueError(f'ttl_sec must be integer in [60, {FREEZE_ATTESTATION_MAX_TTL_SEC}]')
    out_path = Path(output_path)
    require_external(root, out_path)
    if out_path.resolve().is_relative_to(folder.parent.resolve()):
        raise ValueError('freeze attestation must be written outside the private Personal store')

    target = commit_sha(merged)
    anchor = verify_oracle_freeze_locked(folder, owner, target, work_id=None)
    last, _, _ = personal.history(folder, owner)
    vote = last['response']['signed']
    subject = vote['subject']
    hg1_part = subject.get('hg1') or {}

    files = Revision.at(root, target).read_head()
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan = parse_json(files[PLAN_PATH])
    plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
    contract_sha = digest(parse_json(files['governance/contract.json']))
    if contract_sha != anchor['contract_sha256']:
        raise ValueError('frozen commit contract_sha256 disagrees with active HG1 Freeze')
    if 'plan_sha256' in hg1_part and hg1_part['plan_sha256'] != plan_sha:
        raise ValueError('frozen commit plan_sha256 disagrees with active HG1 Freeze')
    from .oracle_runner import oracle_tree_digest
    oracle_sha = oracle_tree_digest(files)
    if 'oracle_tree_sha256' in hg1_part and hg1_part['oracle_tree_sha256'] != oracle_sha:
        raise ValueError('frozen commit oracle_tree_sha256 disagrees with active HG1 Freeze')

    work_scopes = {
        wid: list(plan['subagent_tasks'][wid]['write_scope'])
        for wid in sorted(anchor['work'])
        if wid in (plan.get('subagent_tasks') or {})
    }
    amode = hg1.MODES[owner['schema']]
    if owner['schema'] == personal.TRUSTFUL:
        owner_public = {
            'schema': owner['schema'],
            'repo': owner['repo'],
            'repo_id': owner['repo_id'],
            'approver': owner['approver'],
            'fingerprint': owner['fingerprint'],
            'public_key': owner['public_key'],
        }
    else:
        owner_public = {
            'schema': owner['schema'],
            'repo': owner['repo'],
            'repo_id': owner['repo_id'],
            'approver': owner['approver'],
            'fingerprint': owner['fingerprint'],
            'rp': owner['rp'],
            'credential': owner['credential'],
            'user_id': owner['user_id'],
        }

    now = int(time())
    payload = {
        'schema': FREEZE_ATTESTATION_SCHEMA,
        'repository_id': owner['repo_id'],
        'repository': owner['repo'],
        'epoch': anchor['epoch'],
        'sequence': int(vote['sequence']),
        'merged_sha': target,
        'contract_sha256': contract_sha,
        'plan_sha256': plan_sha,
        'oracle_tree_sha256': oracle_sha,
        'hg1_manifest_sha256': anchor.get('hg1_manifest_sha256', ''),
        'ralplan_sha256': anchor.get('ralplan_sha256', ''),
        'subject_sha256': anchor['subject_sha256'],
        'decision_sha256': anchor['decision_sha256'],
        'work': list(anchor['work']),
        'work_scopes': work_scopes,
        'approval_mode': amode,
        'issued_at': now,
        'expires_at': now + ttl_sec,
        'owner_public': owner_public,
    }
    payload_sha = digest(payload)
    if amode == 'trustful':
        proof: dict = {
            'kind': 'trustful_ed25519',
            'signature': _sign_freeze_attestation_trustful(folder, owner, payload_sha),
        }
    else:
        proof = {
            'kind': 'strict_webauthn_decision_bundle',
            'decision_bundle': last['response'],
        }

    doc = {
        'schema': FREEZE_ATTESTATION_SCHEMA,
        'revoked': False,
        'payload': payload,
        'payload_sha256': payload_sha,
        'proof': proof,
    }
    _write_public_attestation(out_path, doc)
    _track_attestation_path(folder, out_path)
    return {
        'status': 'freeze_attestation_exported',
        'approval_mode': amode,
        'attestation_path': str(out_path),
        'attestation_sha256': digest(doc),
        'payload_sha256': payload_sha,
        'repository_id': owner['repo_id'],
        'epoch': anchor['epoch'],
        'merged_sha': target,
        'expires_at': payload['expires_at'],
        'work': list(anchor['work']),
        'can_tapeout': False,
    }


def export_freeze_attestation(
    root: Path,
    repo_id: int,
    merged: str,
    output_path: Path,
    *,
    ttl_sec: int = FREEZE_ATTESTATION_DEFAULT_TTL_SEC,
) -> dict:
    """Gate-side entry to export a signed, read-only HG1 Freeze Attestation for `prism-worker` (P1-01)."""
    root = Path(root).resolve(strict=True)
    with personal.locked(root, repo_id, mode='chip') as (folder, owner):
        return export_freeze_attestation_locked(
            folder, owner, root, merged, Path(output_path), ttl_sec=ttl_sec,
        )


def verify_freeze_attestation(
    root: Path,
    attestation_path: Path | str,
    *,
    repo_id: int,
    merged: str,
    work_id: str | None = None,
    frozen_files: dict[str, bytes] | None = None,
    now: int | None = None,
) -> dict:
    """Verify a Gate-signed HG1 Freeze Attestation without touching private Personal state or secret keys (P1-01)."""
    root_path = Path(root).resolve(strict=True)
    att_path = Path(attestation_path)
    if not att_path.is_absolute():
        att_path = att_path.resolve()
    require_external(root_path, att_path)
    if att_path.is_symlink() or not att_path.is_file():
        raise ValueError(f'freeze attestation missing or symlink: {att_path}')
    st = att_path.stat()
    if st.st_mode & 0o022:
        raise ValueError('freeze attestation must not be group- or world-writable (require mode 0644/0640/0444)')
    caller_name = pwd.getpwuid(os.geteuid()).pw_name
    if caller_name == 'prism-worker' and (st.st_uid == os.geteuid() or att_path.parent.stat().st_uid == os.geteuid()):
        raise ValueError(
            'prism-worker cannot own the freeze attestation or its directory (must be owned by prism-gate/root)'
        )

    doc = load_json(att_path)
    if not isinstance(doc, dict) or doc.get('schema') != FREEZE_ATTESTATION_SCHEMA:
        raise ValueError('unsupported HG1 freeze attestation schema')
    if doc.get('revoked') is True:
        raise ValueError('HG1 freeze attestation has been revoked')
    fields(doc, {'schema', 'revoked', 'payload', 'payload_sha256', 'proof'}, 'freeze attestation')
    payload = doc['payload']
    if not isinstance(payload, dict) or digest(payload) != hex_digest(doc['payload_sha256'], 'payload_sha256'):
        raise ValueError('tampered HG1 freeze attestation payload digest')

    fields(
        payload,
        {
            'schema', 'repository_id', 'repository', 'epoch', 'sequence', 'merged_sha',
            'contract_sha256', 'plan_sha256', 'oracle_tree_sha256',
            'hg1_manifest_sha256', 'ralplan_sha256', 'subject_sha256', 'decision_sha256',
            'work', 'work_scopes', 'approval_mode', 'issued_at', 'expires_at', 'owner_public',
        },
        'freeze attestation payload',
    )
    if payload['schema'] != FREEZE_ATTESTATION_SCHEMA:
        raise ValueError('unsupported HG1 freeze attestation payload schema')
    if positive_id(payload['repository_id']) != positive_id(repo_id):
        raise ValueError('freeze attestation repository_id mismatch')
    target = commit_sha(merged)
    if commit_sha(payload['merged_sha']) != target:
        raise ValueError('freeze attestation merged_sha does not match target frozen commit')

    eff_now = int(time()) if now is None else int(now)
    issued_at = payload['issued_at']
    expires_at = payload['expires_at']
    if type(issued_at) is not int or type(expires_at) is not int or expires_at <= issued_at:
        raise ValueError('invalid freeze attestation timestamps')
    if eff_now > expires_at:
        raise ValueError('HG1 freeze attestation has expired; ask prism-gate to re-export')
    if eff_now + 60 < issued_at:
        raise ValueError('HG1 freeze attestation issued_at is in the future')

    # Verify cryptographic proof against public owner identity
    owner_public = payload['owner_public']
    proof = doc['proof']
    if not isinstance(owner_public, dict) or not isinstance(proof, dict):
        raise ValueError('malformed freeze attestation owner_public or proof')
    amode = payload['approval_mode']
    if amode == 'trustful':
        if proof.get('kind') != 'trustful_ed25519':
            raise ValueError('expected trustful_ed25519 proof for trustful freeze attestation')
        personal.check_trustful(owner_public)
        _verify_freeze_attestation_trustful(owner_public, doc['payload_sha256'], str(proof.get('signature') or ''))
    elif amode == 'strict':
        if proof.get('kind') != 'strict_webauthn_decision_bundle':
            raise ValueError('expected strict_webauthn_decision_bundle proof for strict freeze attestation')
        personal.check_yubikey(owner_public)
        bundle = proof.get('decision_bundle')
        if not isinstance(bundle, dict):
            raise ValueError('strict freeze attestation missing decision_bundle object')
        personal.signed_ballot(owner_public, bundle)
        signed_vote = bundle['signed']
        if signed_vote.get('decision') != 'Approve':
            raise ValueError('strict freeze attestation decision is not Approve')
        subj = signed_vote['subject']
        if digest(subj) != payload['subject_sha256']:
            raise ValueError('strict freeze attestation subject_sha256 mismatch')
        if subj['ci'].get('merge_sha') != target or positive_id(subj['ci'].get('repository_id')) != positive_id(repo_id):
            raise ValueError('strict freeze attestation signed commit/repo mismatch')
        if subj['hg1'].get('contract_sha256') != payload['contract_sha256']:
            raise ValueError('strict freeze attestation signed contract_sha256 mismatch')
        if subj['hg1'].get('hg1_manifest_sha256') != payload['hg1_manifest_sha256']:
            raise ValueError('strict freeze attestation signed hg1_manifest_sha256 mismatch')
        if subj['hg1'].get('ralplan_sha256') != payload['ralplan_sha256']:
            raise ValueError('strict freeze attestation signed ralplan_sha256 mismatch')
    else:
        raise ValueError(f'unsupported freeze attestation approval_mode: {amode!r}')

    # Cross-verify every frozen artifact digest against the chip repository's pinned frozen commit
    files = frozen_files if frozen_files is not None else Revision.at(root_path, target).read_head()
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan = parse_json(files[PLAN_PATH])
    plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
    contract_sha = digest(parse_json(files['governance/contract.json']))
    from .oracle_runner import oracle_tree_digest
    oracle_sha = oracle_tree_digest(files)

    if int(payload['epoch']) != int(plan['epoch']):
        raise ValueError('freeze attestation epoch disagrees with frozen governance/plan.json')
    if payload['contract_sha256'] != contract_sha:
        raise ValueError('freeze attestation contract_sha256 disagrees with frozen commit')
    if payload['plan_sha256'] != plan_sha:
        raise ValueError('freeze attestation plan_sha256 disagrees with frozen commit')
    if payload['oracle_tree_sha256'] != oracle_sha:
        raise ValueError('freeze attestation oracle_tree_sha256 disagrees with frozen verify/ tree')
    hex_digest(payload['hg1_manifest_sha256'], 'hg1_manifest_sha256')
    hex_digest(payload['ralplan_sha256'], 'ralplan_sha256')

    if work_id is not None:
        if work_id not in payload['work']:
            raise ValueError(f'work {work_id} is not unlocked by the HG1 freeze attestation')
        att_scope = (payload.get('work_scopes') or {}).get(work_id)
        plan_scope = list((plan.get('subagent_tasks') or {}).get(work_id, {}).get('write_scope') or [])
        if att_scope != plan_scope:
            raise ValueError(f'freeze attestation write_scope mismatch for {work_id}')

    return {
        'schema': 'prism.personal-freeze/v1',
        'epoch': int(payload['epoch']),
        'repository_id': positive_id(payload['repository_id']),
        'subject_sha256': payload['subject_sha256'],
        'decision_sha256': payload['decision_sha256'],
        'merged_sha': target,
        'contract_sha256': contract_sha,
        'plan_sha256': plan_sha,
        'oracle_tree_sha256': oracle_sha,
        'hg1_manifest_sha256': payload['hg1_manifest_sha256'],
        'ralplan_sha256': payload['ralplan_sha256'],
        'work': list(payload['work']),
        'attestation_sha256': digest(doc),
        'approval_mode': amode,
    }


def activate_v1_freeze(root, repo_id, merged, *, freeze_attestation_out=None, ttl_sec=FREEZE_ATTESTATION_DEFAULT_TTL_SEC):
    """Activate a v1 Personal HG1 Freeze after a verified Approve ballot bound to ralplan + hg1_manifest."""
    root = root.resolve(strict=True)
    target = commit_sha(merged)
    with personal.locked(root, repo_id, mode='chip') as (folder, owner):
        _live(owner)
        last, _, phase = personal.history(folder, owner)
        if not last or not last['checkpoint'] or last['response']['signed']['decision'] != 'Approve':
            raise ValueError('no active Personal HG1 approval')
        vote = last['response']['signed']
        if vote['subject']['ci']['merge_sha'] != target:
            raise ValueError('signed HG1 commit differs from target commit')
        hg1_part = vote['subject'].get('hg1') or {}
        hex_digest(hg1_part.get('ralplan_sha256'), 'v1 HG1 ralplan_sha256')
        hex_digest(hg1_part.get('hg1_manifest_sha256'), 'v1 HG1 hg1_manifest_sha256')
        anchor = _anchor(repo_id, last, target)
        frozen = safe_path(folder, f"freeze-{vote['sequence']:08d}.json")
        if frozen.exists():
            raise ValueError('HG1 already activated')
        hg1.authority(phase, owner, last, anchor, stored=None, merged=target, activate=True)
        personal.store(frozen, anchor)
        stored = read_file(frozen)
        hg1.authority(phase, owner, last, anchor, stored=stored, merged=target, activate=False)
        out = {'status': 'frozen', 'approval_mode': hg1.MODES[owner['schema']], 'anchor': anchor,
               'g1_frozen': True, 'work_released': True, 'can_tapeout': False}
        if freeze_attestation_out is not None:
            att_info = export_freeze_attestation_locked(
                folder, owner, root, target, Path(freeze_attestation_out), ttl_sec=ttl_sec,
            )
            out['freeze_attestation'] = att_info
        return out


def decide(root, repo_id, engine, revision, ci, *, activate=False, status=False,
           export_response=None, export_freeze_attestation_path=None, freeze_attestation_out=None,
           latest=False, mode='undine', commit=None):
    if (export_response is not None) + (export_freeze_attestation_path is not None) + activate + status + latest > 1:
        raise ValueError('choose one Personal action')
    root = root.resolve(strict=True)
    if mode == 'chip':
        if activate:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            return activate_v1_freeze(root, repo_id, target, freeze_attestation_out=freeze_attestation_out)
        if export_freeze_attestation_path is not None:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            return export_freeze_attestation(root, repo_id, target, Path(export_freeze_attestation_path))
        if status:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            anchor = verify_oracle_freeze(root, repo_id, target, work_id=None)
            with personal.locked(root, repo_id, mode='chip') as (_, owner):
                amode = hg1.MODES.get(owner['schema'], 'legacy')
            return {'status': 'frozen', 'approval_mode': amode, 'anchor': anchor,
                    'freeze_verified': True, 'can_tapeout': False}
        if commit is not None:
            raise ValueError('--commit is only valid with --mode chip and --activate, --status, or --export-freeze-attestation')
        if not (latest or export_response is not None):
            raise ValueError('chip mode hg1-decision supports --activate, --status, --latest, --export-response, or --export-freeze-attestation')
    elif commit is not None or export_freeze_attestation_path is not None:
        raise ValueError('--commit and --export-freeze-attestation are only supported with --mode chip')
    with personal.locked(root, repo_id, mode=mode) as (folder, owner):
        if not (latest or export_response is not None):
            _live(owner)
        return decide_locked(folder, owner, root, repo_id, engine, revision, ci, activate=activate,
                             status=status, export_response=export_response, latest=latest)


def _scope(target, root, owner, last, current):
    """Bind the separate verifier to the exact existing receipt and manual merge."""
    vote = last['response']['signed']
    refs = vote['subject']['ci']
    actual = dict(repo=owner['repo'], repo_id=owner['repo_id'], pr=refs['pr'], sequence=vote['sequence'],
                  run_id=refs['run_id'], attempt=refs['attempt'], engine_sha=refs['engine_sha'], ci_sha=refs['ci_sha'],
                  subject_sha256=digest(vote['subject']), decision_sha256=digest(last), merged_sha=current)
    if (canonical(target) != canonical(actual) or not hg1.valid_work_scope(vote['subject'].get('work'))
            or git(root, 'symbolic-ref', '-q', 'HEAD') != b'refs/heads/main\n'
            or git(root, 'rev-parse', 'refs/heads/main').decode().strip() != current):
        raise ValueError('wrong scoped Strict decision or main')
    test = commit_sha(refs['merge_sha'])
    expected = [refs['base_sha'], refs['head_sha']]
    if (commit_parents(root, test) != expected or commit_parents(root, current) != expected
            or git(root, 'rev-parse', '--verify', test+'^{tree}') != git(root, 'rev-parse', '--verify', current+'^{tree}')):
        raise ValueError('different signed test merge and manual merge')


def decide_locked(folder, owner, root, repo_id, engine, revision, ci, *, activate=False, status=False,
                  export_response=None, latest=False, preflight=False, target=None):
    """Caller holds the Personal lock through the entire observation or commit."""
    if target is not None or preflight:
        if (target is None or sum((activate, status, preflight)) != 1 or latest or export_response is not None
                or owner['schema'] != personal.YUBIKEY):
            raise ValueError('expected one scoped Strict post-merge operation')
    last, seen, phase = personal.history(folder, owner)
    prior = last['response']['signed'] if last else None
    mode = hg1.MODES.get(owner['schema'], 'legacy')
    if latest:
        result = {'status': 'empty_history', 'approval_mode': mode, 'work_released': False,
                  'can_merge': False, 'can_tapeout': False}
        if prior is None or not last:
            return result
        return {**result, 'status': 'history_verified', 'sequence': prior['sequence'], 'decision': prior['decision'],
                'subject_sha256': prior.get('subject_sha256'), 'checkpoint_verified': last['checkpoint'] is not None,
                'replan': rejection(prior) if prior['decision'] == 'Reject' else None}
    if export_response is not None:
        require_external(root, export_response)
        if prior is None or not last or export_response.resolve().is_relative_to(folder.parent.resolve()):
            raise ValueError('expected a recorded response and a destination outside the Personal store')
        personal.store(export_response, last['response'])
        return {'status': 'response_exported', 'approval_mode': mode, 'sequence': prior['sequence'], 'decision': prior['decision'],
                'work_released': False, 'can_merge': False, 'can_tapeout': False}
    _live(owner)
    post = activate or status or preflight
    source = Source.current(root)
    current = source.head
    if not post and prior and prior['decision'] == 'Approve':
        raise ValueError('HG1 already approved')
    approved_ci = None
    if post:
        if prior is None or prior['decision'] != 'Approve' or not last['checkpoint']:
            raise ValueError('no active Personal approval')
        approved_ci = prior['subject']['ci']
        merge = approved_ci['merge_sha']
        if target is not None:
            _scope(target, root, owner, last, current)
    else:
        merge = current
    policy = _profile(folder, owner, merge, revision, ci)
    base, head = (commit_sha(policy[k+'_sha']) for k in ('base', 'head'))
    if not post and base in seen:
        raise ValueError('HG1 already decided on this base')
    files = source.read_head()
    review, opts = intake.review_archive(root, policy)
    observed = verify_external(root, base, head, merge, repo=policy['repo'], repo_id=repo_id,
                               number=positive_id(policy['pr']), engine=engine, engine_sha=revision, ci_sha=ci,
                               mode='undine', merged=current if post else None,
                               approved_at=last['recorded_at'] if post else None,
                               approved_ci=approved_ci, **opts)
    subject = checkpoint_subject(observed, policy, review['facts'])
    if (source.read_head() != files or load_json(safe_path(folder, 'owner.json')) != owner
            or _profile(folder, owner, merge, revision, ci) != policy):
        raise ValueError('changed Personal registration or chip during HG1')
    result = {'schema': 'prism.personal-hg1-state/v1', 'domain': 'undine', 'subject': subject, 'approval_mode': mode,
              'subject_sha256': digest(subject), 'human_decision': None, 'can_checkpoint': False,
              'g1_frozen': False, 'work_released': False, 'can_promote': False, 'can_merge': False,
              'can_tapeout': False, 'can_transition': False}
    if post:
        if prior is None or canonical(prior['subject']) != canonical(subject):
            raise ValueError('approval subject changed since human decision')
        if target is not None:
            release.verify_local(root, engine, revision, ci)
            latest_row, _, latest_phase = personal.history(folder, owner)
            if (latest_phase != phase or canonical(latest_row) != canonical(last)
                    or source.read_head() != files or load_json(safe_path(folder, 'owner.json')) != owner
                    or _profile(folder, owner, merge, revision, ci) != policy):
                raise ValueError('changed scoped HG1 inputs')
            _scope(target, root, owner, last, current)
        anchor = _anchor(repo_id, last, current)
        frozen = safe_path(folder, f"freeze-{prior['sequence']:08d}.json")
        if activate or preflight:
            if frozen.exists():
                raise ValueError('HG1 already activated')
            hg1.authority(phase, owner, last, anchor, stored=None, merged=observed['verified_merge'], activate=True)
            if preflight:
                return {**result, 'status': 'verified_pending_activation', 'signature_verified': True}
            personal.store(frozen, anchor)
        stored = read_file(frozen)
        latest_row, _, phase = personal.history(folder, owner)
        if canonical(latest_row) != canonical(last):
            raise ValueError('HG1 changed during activation')
        hg1.authority(phase, owner, latest_row, anchor, stored=stored, merged=current, activate=False)
        return {**result, 'status': 'frozen', 'human_decision': prior, 'signature_verified': True,
                'g1_frozen': True, 'work_released': True, 'anchor': anchor}
    seq = prior['sequence']+1 if prior else 1
    previous = digest(prior) if prior else None
    now = int(time())
    intent = challenge(subject, now, seq, previous)
    facts = review['facts']
    context = review['brief']['card']['context']
    if facts['recipe'] == 'dac4-tran/v1':
        slack = facts['budget']['allocations']['W_dac']['static_na'] - facts['max_static_na']
        context += f' 静止電流余裕 {slack} nA。過渡ピーク・実パッド・PVT は未保証。'
    return {**result, 'status': 'ready_for_checkpoint', 'intent': intent, 'can_checkpoint': True,
            'context': context, 'brief_sha256': digest(review['brief'])}
