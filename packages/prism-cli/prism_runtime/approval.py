"""Personal HG1. Verify original Pi records, live CI and a signed decision before manual merge."""
from contextlib import ExitStack, contextmanager
import fcntl
import os
from pathlib import Path
import pwd
import stat
import subprocess
from tempfile import TemporaryDirectory
from time import time
from typing import Iterator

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
from prism_core.plan import PLAN_PATH, require_chip_release_epoch, validate_plan

from prism_runtime import intake, personal, release, webauthn
from prism_runtime.documents import load_json, parse_dag, parse_json, parse_quantities, read_file, safe_path
from prism_runtime.git_snapshot import Revision, Source, commit_parents, git, require_external
from .observe import verify_external
from .oracle_tree import oracle_tree_digest

FREEZE_ATTESTATION_SCHEMA = 'prism.hg1-freeze-attestation/v1'
FREEZE_ATTESTATION_NAMESPACE = 'prism-hg1-freeze-attestation-v1'
FREEZE_REVOCATION_LIST_SCHEMA = 'prism.freeze-revocation-list/v1'
FREEZE_REVOCATION_ENTRY_SCHEMA = 'prism.freeze-revocation-entry/v1'
FREEZE_REVOCATION_NAMESPACE = 'prism-hg1-freeze-revocation-v1'
FREEZE_REVOCATION_FILENAME = '.prism-freeze-revocations.json'
FREEZE_ATTESTATION_DEFAULT_TTL_SEC = 7 * 86_400
FREEZE_ATTESTATION_MAX_TTL_SEC = 30 * 86_400
EPOCH_TRANSITION_BINDING_KEYS = frozenset({
    'from_epoch', 'to_epoch', 'hg2_ballot_sha256',
    'retired_decision_sha256', 'retired_subject_sha256', 'prior_attestations_revoked',
})


def _revocation_lock_path(rev_path: Path) -> Path:
    return rev_path.with_name(f'.{rev_path.name}.lock')


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in '0123456789abcdef' for ch in value)


def _load_tracked_attestations(folder: Path) -> tuple[list[str], list[dict]]:
    """Strictly parse `freeze-attestations.json`; fail closed on any corruption (RR-01)."""
    tracker = safe_path(folder, 'freeze-attestations.json')
    if not tracker.exists() and not tracker.is_symlink():
        return [], []
    if tracker.is_symlink() or not tracker.is_file():
        raise ValueError(f'untrusted freeze-attestations.json: {tracker}')
    raw = load_json(tracker)
    if not isinstance(raw, dict) or raw.get('schema') != 'prism.freeze-attestation-index/v1':
        raise ValueError(f'corrupt freeze-attestations.json schema: {tracker}')
    raw_paths = raw.get('paths')
    if not isinstance(raw_paths, list):
        raise ValueError(f'corrupt freeze-attestations.json: paths must be a list ({tracker})')
    paths: list[str] = []
    seen_paths: set[str] = set()
    for item in raw_paths:
        if not isinstance(item, str) or not item.strip() or not Path(item).is_absolute():
            raise ValueError(f'corrupt freeze-attestations.json path entry: {item!r}')
        norm = str(Path(item).resolve())
        if norm not in seen_paths:
            seen_paths.add(norm)
            paths.append(norm)
    entries: list[dict] = []
    if 'entries' in raw:
        raw_entries = raw['entries']
        if not isinstance(raw_entries, list):
            raise ValueError(f'corrupt freeze-attestations.json: entries must be a list ({tracker})')
        for ent in raw_entries:
            if not isinstance(ent, dict):
                raise ValueError(f'corrupt freeze-attestations.json entry: {ent!r}')
            ep_path = ent.get('path')
            ep_num = ent.get('epoch')
            ep_dec = ent.get('decision_sha256')
            ep_sub = ent.get('subject_sha256')
            if (not isinstance(ep_path, str) or not ep_path.strip() or not Path(ep_path).is_absolute()
                    or type(ep_num) is not int or ep_num < 1
                    or not _is_hex64(ep_dec) or not _is_hex64(ep_sub)):
                raise ValueError(f'corrupt freeze-attestations.json entry fields: {ent!r}')
            entries.append({
                'path': str(Path(ep_path).resolve()),
                'epoch': ep_num,
                'decision_sha256': ep_dec,
                'subject_sha256': ep_sub,
            })
    return paths, entries


def _build_epoch_transition_binding(folder: Path, epoch: int) -> dict | None:
    """Build signed transition binding for Epoch 2 Worker attestations (RR-03/P1-18)."""
    if int(epoch) != 2:
        return None
    tr = personal.load_active_epoch_transition(folder, to_epoch=2, require_completed=True)
    retired_dec = str(tr.get('retired_decision_sha256') or '')
    retired_sub = str(tr.get('retired_subject_sha256') or '')
    if retired_dec and not _is_hex64(retired_dec):
        raise ValueError('corrupt retired_decision_sha256 in Epoch 1 -> 2 transition record')
    if retired_sub and not _is_hex64(retired_sub):
        raise ValueError('corrupt retired_subject_sha256 in Epoch 1 -> 2 transition record')
    verify_prior_attestations_revoked(
        folder,
        retired_decision_sha256=retired_dec or None,
        retired_subject_sha256=retired_sub or None,
        prior_max_epoch=1,
    )
    return {
        'from_epoch': 1,
        'to_epoch': 2,
        'hg2_ballot_sha256': hex_digest(tr['hg2_ballot_sha256'], 'hg2_ballot_sha256'),
        'retired_decision_sha256': retired_dec,
        'retired_subject_sha256': retired_sub,
        'prior_attestations_revoked': True,
    }


def strict_freeze_attestation_challenge(
    owner_public: dict,
    payload_sha256: str,
    decision_bundle_sha256: str,
    revocation_public_key: str | None = None,
) -> bytes:
    """Return 32-byte domain-separated WebAuthn challenge binding Strict HG1 payload, bundle, and revocation key (RC-01/RC2-02/RC3-02)."""
    hex_digest(payload_sha256, 'payload_sha256')
    hex_digest(decision_bundle_sha256, 'decision_bundle_sha256')
    fp = str((owner_public or {}).get('fingerprint') or '')
    if not fp:
        raise ValueError('missing owner_public.fingerprint for strict freeze attestation challenge')
    obj: dict = {
        'schema': 'prism.strict-freeze-attestation-challenge/v1',
        'owner_fingerprint': fp,
        'payload_sha256': payload_sha256,
        'decision_bundle_sha256': decision_bundle_sha256,
    }
    if revocation_public_key is not None:
        if not isinstance(revocation_public_key, str) or not revocation_public_key.strip():
            raise ValueError('invalid revocation_public_key for strict freeze attestation challenge')
        obj['revocation_public_key_sha256'] = digest({'public_key': revocation_public_key.strip()})
    return bytes.fromhex(digest(obj))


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
    for key in ('ralplan_sha256', 'hg1_manifest_sha256', 'parent_hg2_ballot_sha256'):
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


def _check_epoch_release_binding(folder, hg1_part, plan=None):
    epoch = int(hg1_part.get('epoch', 1))
    min_ep = personal.minimum_permitted_epoch(folder)
    if epoch < min_ep:
        raise ValueError(f'PND-MACRO-EPOCH: Epoch {epoch} authority is retired (minimum permitted Epoch is {min_ep})')
    if epoch == 1:
        require_chip_release_epoch(epoch, plan)
        return
    if epoch == 2:
        tr = personal.load_active_epoch_transition(folder, to_epoch=2, require_completed=True)
        ballot_sha = hg1_part.get('parent_hg2_ballot_sha256')
        if not ballot_sha or ballot_sha != tr.get('hg2_ballot_sha256'):
            raise ValueError('PND-MACRO-EPOCH: Epoch 2 HG1 is not bound to committed Epoch 1 HG2 transition')
        if not verify_prior_attestations_revoked(
            folder,
            retired_decision_sha256=tr.get('retired_decision_sha256'),
            retired_subject_sha256=tr.get('retired_subject_sha256'),
            prior_max_epoch=1,
        ):
            raise ValueError('PND-MACRO-EPOCH: prior Epoch 1 Worker attestations are not fully revoked')
        if plan is not None:
            require_chip_release_epoch(epoch, plan)
        return
    require_chip_release_epoch(epoch, plan)


def _rev_list_contains(rev_path: Path, *, decision_sha: str | None, subject_sha: str | None, payload_sha: str | None,
                       folder: Path | None, owner: dict | None) -> bool:
    if rev_path.is_symlink() or not rev_path.is_file():
        return False
    try:
        doc = load_json(rev_path)
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict) or doc.get('schema') != FREEZE_REVOCATION_LIST_SCHEMA:
        return False
    top_d = set(str(x) for x in (doc.get('revoked_decision_sha256s') or ()) if isinstance(x, str))
    top_s = set(str(x) for x in (doc.get('revoked_subject_sha256s') or ()) if isinstance(x, str))
    top_p = set(str(x) for x in (doc.get('revoked_payload_sha256s') or ()) if isinstance(x, str))
    if decision_sha and decision_sha not in top_d:
        return False
    if subject_sha and subject_sha not in top_s:
        return False
    if payload_sha and payload_sha not in top_p:
        return False
    if owner is not None:
        fp = str(owner.get('fingerprint') or '')
        if owner.get('schema') == personal.TRUSTFUL:
            rev_key = str(owner.get('public_key') or '').strip()
        elif folder is not None:
            rp_file = safe_path(folder, 'revocation-signer.pub')
            rev_key = rp_file.read_text(encoding='ascii').strip() if rp_file.is_file() and not rp_file.is_symlink() else ''
        else:
            rev_key = ''
        if rev_key and fp:
            signed_entries = doc.get('signed_entries')
            if not isinstance(signed_entries, dict) or fp not in signed_entries:
                return False
            ent = signed_entries[fp]
            if not isinstance(ent, dict) or not isinstance(ent.get('payload'), dict):
                return False
            ent_pl = ent['payload']
            try:
                fields(ent, {'payload', 'signature'}, 'freeze revocation entry')
                fields(
                    ent_pl,
                    {
                        'schema', 'owner_fingerprint', 'repository_id', 'list_path',
                        'revoked_payload_sha256s', 'revoked_decision_sha256s', 'revoked_subject_sha256s', 'updated_at',
                    },
                    'freeze revocation entry payload',
                )
                if ent_pl['schema'] != FREEZE_REVOCATION_ENTRY_SCHEMA:
                    return False
                if ent_pl['owner_fingerprint'] != fp:
                    return False
                if positive_id(ent_pl['repository_id']) != positive_id(owner['repo_id']):
                    return False
                if ent_pl['list_path'] != str(rev_path.resolve()):
                    return False
                _verify_revocation_entry_sig(str(owner['approver']), rev_key, digest(ent_pl), str(ent['signature']))
            except (ValueError, KeyError, TypeError):
                return False
            ent_d = set(str(x) for x in (ent_pl.get('revoked_decision_sha256s') or ()) if isinstance(x, str))
            ent_s = set(str(x) for x in (ent_pl.get('revoked_subject_sha256s') or ()) if isinstance(x, str))
            ent_p = set(str(x) for x in (ent_pl.get('revoked_payload_sha256s') or ()) if isinstance(x, str))
            if decision_sha and decision_sha not in ent_d:
                return False
            if subject_sha and subject_sha not in ent_s:
                return False
            if payload_sha and payload_sha not in ent_p:
                return False
    return True


def verify_prior_attestations_revoked(
    folder: Path,
    *,
    retired_decision_sha256: str | None = None,
    retired_subject_sha256: str | None = None,
    prior_max_epoch: int = 1,
) -> bool:
    """Confirm every tracked prior Worker attestation and signed revocation list blocks retired authority (RR-01/RR-03)."""
    owner = None
    owner_path = safe_path(folder, 'owner.json')
    if owner_path.is_symlink():
        raise ValueError(f'untrusted owner.json symlink: {owner_path}')
    if owner_path.is_file():
        loaded = load_json(owner_path)
        if not isinstance(loaded, dict) or not loaded.get('fingerprint'):
            raise ValueError(f'corrupt owner.json: {owner_path}')
        owner = loaded

    # Collect retired decision/subject hashes from stored freeze records when not explicitly passed.
    need_decisions: set[str] = {retired_decision_sha256} if retired_decision_sha256 else set()
    need_subjects: set[str] = {retired_subject_sha256} if retired_subject_sha256 else set()
    if not need_decisions and not need_subjects:
        for ff in sorted(folder.glob('freeze-*.json')):
            if ff.is_symlink() or not ff.is_file():
                continue
            anc = load_json(ff)
            if isinstance(anc, dict) and int(anc.get('epoch', 1)) <= prior_max_epoch:
                if isinstance(anc.get('decision_sha256'), str):
                    need_decisions.add(anc['decision_sha256'])
                if isinstance(anc.get('subject_sha256'), str):
                    need_subjects.add(anc['subject_sha256'])

    raw_paths, entries = _load_tracked_attestations(folder)
    entries_by_path: dict[str, list[dict]] = {}
    for ent in entries:
        entries_by_path.setdefault(ent['path'], []).append(ent)

    if need_decisions or need_subjects:
        central = safe_path(folder, 'revoked-attestations.json')
        for d_sha in sorted(need_decisions):
            if not _rev_list_contains(central, decision_sha=d_sha, subject_sha=None, payload_sha=None, folder=folder, owner=owner):
                raise ValueError('central revoked-attestations.json missing retired prior-epoch decision revocation')
        for s_sha in sorted(need_subjects):
            if not _rev_list_contains(central, decision_sha=None, subject_sha=s_sha, payload_sha=None, folder=folder, owner=owner):
                raise ValueError('central revoked-attestations.json missing retired prior-epoch subject revocation')
        env_rev = os.environ.get('PRISM_FREEZE_REVOCATIONS', '').strip()
        if env_rev:
            env_path = Path(env_rev)
            for d_sha in sorted(need_decisions):
                if not _rev_list_contains(env_path, decision_sha=d_sha, subject_sha=None, payload_sha=None, folder=folder, owner=owner):
                    raise ValueError('PRISM_FREEZE_REVOCATIONS missing retired prior-epoch decision revocation')
            for s_sha in sorted(need_subjects):
                if not _rev_list_contains(env_path, decision_sha=None, subject_sha=s_sha, payload_sha=None, folder=folder, owner=owner):
                    raise ValueError('PRISM_FREEZE_REVOCATIONS missing retired prior-epoch subject revocation')

    for p_str in raw_paths:
        p = Path(p_str)
        if p.is_symlink():
            raise ValueError(f'untrusted tracked freeze attestation symlink: {p}')
        p_ents = entries_by_path.get(p_str, [])
        all_newer_entries = bool(p_ents) and all(
            e['epoch'] > prior_max_epoch
            and e['decision_sha256'] not in need_decisions
            and e['subject_sha256'] not in need_subjects
            for e in p_ents
        )
        p_sha = None
        is_newer_file = False
        if p.is_file():
            doc = load_json(p)
            if not isinstance(doc, dict) or doc.get('schema') != FREEZE_ATTESTATION_SCHEMA:
                raise ValueError(f'corrupt tracked freeze attestation: {p}')
            raw_pl = doc.get('payload')
            pl: dict = raw_pl if isinstance(raw_pl, dict) else {}
            pl_epoch = pl.get('epoch')
            pl_dec = pl.get('decision_sha256')
            pl_sub = pl.get('subject_sha256')
            if (type(pl_epoch) is int and pl_epoch > prior_max_epoch
                    and isinstance(pl_dec, str) and pl_dec not in need_decisions
                    and isinstance(pl_sub, str) and pl_sub not in need_subjects):
                is_newer_file = True
                # Verify sibling revocation list still revokes retired prior-epoch hashes when present.
                sib_new = p.parent / FREEZE_REVOCATION_FILENAME
                if sib_new.exists() and (need_decisions or need_subjects):
                    for d_sha in sorted(need_decisions):
                        if not _rev_list_contains(sib_new, decision_sha=d_sha, subject_sha=None, payload_sha=None, folder=folder, owner=owner):
                            raise ValueError(f'sibling revocation list missing retired prior-epoch decision: {sib_new}')
                    for s_sha in sorted(need_subjects):
                        if not _rev_list_contains(sib_new, decision_sha=None, subject_sha=s_sha, payload_sha=None, folder=folder, owner=owner):
                            raise ValueError(f'sibling revocation list missing retired prior-epoch subject: {sib_new}')
            else:
                if doc.get('revoked') is not True:
                    raise ValueError(f'prior Worker freeze attestation not yet revoked: {p}')
                p_sha = doc.get('payload_sha256') if isinstance(doc.get('payload_sha256'), str) else None
        elif all_newer_entries:
            continue
        if is_newer_file:
            continue
        sib = p.parent / FREEZE_REVOCATION_FILENAME
        if p.is_file() or sib.exists() or p.parent.is_dir():
            if not _rev_list_contains(
                sib,
                decision_sha=next(iter(sorted(need_decisions)), None),
                subject_sha=next(iter(sorted(need_subjects)), None),
                payload_sha=p_sha,
                folder=folder,
                owner=owner,
            ):
                raise ValueError(f'sibling revocation list missing retired prior-epoch entry: {sib}')
    return True


def _check_epoch_work_authority_unlocked(
    root_dir: Path,
    *,
    repo_id: int,
    eff_attestation: Path | str | None,
    frozen_commit: str,
    work_ids: list[str],
    frozen_files: dict[str, bytes],
    release: dict | None,
    loaded_receipts: list[dict] | None,
    check_verifier_sync: bool,
    locked_personal: tuple[Path, dict] | None = None,
) -> bool:
    from prism_core.chip_epoch import chip_epoch_work_admissible

    frozen_plan = parse_json(frozen_files[PLAN_PATH])
    plan_epoch = int(frozen_plan['epoch'])
    require_chip_release_epoch(plan_epoch, frozen_plan)
    has_dc = 'design_contract' in frozen_plan

    active_epoch = plan_epoch
    new_hg1_approved = False
    new_freeze_active = False
    prior_retired = False

    if eff_attestation is not None:
        targets: list[str | None] = list(work_ids) if work_ids else [None]
        for wid in targets:
            att = verify_freeze_attestation(
                root_dir, eff_attestation, repo_id=repo_id, merged=frozen_commit, work_id=wid, frozen_files=frozen_files,
            )
            active_epoch = int(att['epoch'])
            new_hg1_approved = att.get('approval_mode') in ('trustful', 'strict')
            new_freeze_active = (commit_sha(att['merged_sha']) == commit_sha(frozen_commit) and active_epoch == plan_epoch)
            prior_retired = (active_epoch == 1) or (
                active_epoch == 2 and 'epoch_lineage' in frozen_plan and att.get('prior_epoch_retired') is True
            )
    else:
        assert locked_personal is not None
        folder, owner = locked_personal
        _live(owner)
        last, _, phase = personal.history(folder, owner)
        if not last or not last['checkpoint'] or last['response']['signed']['decision'] != 'Approve':
            raise ValueError('no active Personal HG1 approval')
        vote = last['response']['signed']
        hg1_part = (vote.get('subject') or {}).get('hg1') or {}
        vote_epoch = int(hg1_part.get('epoch', 1))
        min_ep = personal.minimum_permitted_epoch(folder)
        if vote_epoch < min_ep or plan_epoch < min_ep:
            raise ValueError(f'PND-MACRO-EPOCH: Epoch {min(vote_epoch, plan_epoch)} authority is retired (minimum permitted Epoch is {min_ep})')
        w_list: list[str | None] = list(work_ids) if work_ids else [None]
        for target_wid in w_list:
            anchor = verify_oracle_freeze_locked(folder, owner, frozen_commit, work_id=target_wid)
            active_epoch = max(min_ep, int(anchor['epoch']))
            new_hg1_approved = (phase in ('pending', 'frozen') and vote.get('decision') == 'Approve' and vote_epoch == plan_epoch)
            new_freeze_active = (commit_sha(anchor['merged_sha']) == commit_sha(frozen_commit) and int(anchor['epoch']) == plan_epoch)
        if active_epoch == 1:
            prior_retired = True
        elif active_epoch == 2:
            tr = personal.load_active_epoch_transition(folder, to_epoch=2, require_completed=True)
            prior_retired = verify_prior_attestations_revoked(
                folder,
                retired_decision_sha256=tr.get('retired_decision_sha256'),
                retired_subject_sha256=tr.get('retired_subject_sha256'),
                prior_max_epoch=1,
            )
        else:
            prior_retired = False

    if release is not None:
        rec = release['record']
        verifier_epoch = int(rec['epoch'])
        verifier_synced = (rec.get('qualified') is True and commit_sha(rec['frozen_commit']) == commit_sha(frozen_commit))
    else:
        verifier_epoch = active_epoch
        verifier_synced = (not has_dc) or (not check_verifier_sync)

    receipt_epochs = [plan_epoch]
    for item in loaded_receipts or ():
        r_obj = item.get('receipt', item) if isinstance(item, dict) else {}
        ep_val = r_obj.get('epoch')
        if type(ep_val) is not int:
            raise ValueError('loaded receipt missing integer epoch')
        receipt_epochs.append(ep_val)

    for r_ep in receipt_epochs:
        if not chip_epoch_work_admissible(
            active_epoch=active_epoch,
            receipt_epoch=r_ep,
            verifier_epoch=verifier_epoch,
            prior_retired=prior_retired,
            new_hg1_approved=new_hg1_approved,
            new_freeze_active=new_freeze_active,
            verifier_synced=verifier_synced,
        ):
            raise ValueError(
                f'PND-MACRO-EPOCH: Work denied by formal Epoch admissibility kernel '
                f'(active={active_epoch}, receipt={r_ep}, verifier={verifier_epoch}, '
                f'prior_retired={prior_retired}, approved={new_hg1_approved}, '
                f'freeze={new_freeze_active}, synced={verifier_synced})'
            )
    return True


def verify_epoch_work_authority(
    root_path: Path | str,
    *,
    repo_id: int | None,
    freeze_attestation: Path | str | None,
    allow_unfrozen_dry_run: bool,
    status_only: bool,
    frozen_commit: str,
    work_ids: list[str],
    frozen_files: dict[str, bytes],
    release: dict | None = None,
    loaded_receipts: list[dict] | None = None,
    check_verifier_sync: bool = False,
    context_label: str = 'Work',
) -> bool:
    """Verify independent live authority facts and evaluate Lean-mirrored chip_epoch_work_admissible (RR-03/RR-09)."""
    eff_attestation: Path | str | None = freeze_attestation or (
        os.environ.get('PRISM_FREEZE_ATTESTATION', '').strip() or None if repo_id is not None else None
    )
    if repo_id is None:
        if not allow_unfrozen_dry_run and not status_only:
            raise ValueError(
                f'HG1 Freeze required before {context_label} execution: pass --repo-id '
                '(and --freeze-attestation when running as prism-worker) or --dry-run-unfrozen for non-authoritative local diagnostics'
            )
        return False
    if allow_unfrozen_dry_run:
        raise ValueError('cannot combine --repo-id with --dry-run-unfrozen')

    root_dir = Path(root_path).resolve(strict=True)
    if eff_attestation is not None:
        return _check_epoch_work_authority_unlocked(
            root_dir, repo_id=repo_id, eff_attestation=eff_attestation,
            frozen_commit=frozen_commit, work_ids=work_ids, frozen_files=frozen_files,
            release=release, loaded_receipts=loaded_receipts, check_verifier_sync=check_verifier_sync,
        )
    with personal.locked(root_dir, repo_id, mode='chip') as locked_pair:
        return _check_epoch_work_authority_unlocked(
            root_dir, repo_id=repo_id, eff_attestation=None,
            frozen_commit=frozen_commit, work_ids=work_ids, frozen_files=frozen_files,
            release=release, loaded_receipts=loaded_receipts, check_verifier_sync=check_verifier_sync,
            locked_personal=locked_pair,
        )


@contextmanager
def hold_epoch_work_authority(
    root_path: Path | str,
    *,
    repo_id: int | None,
    freeze_attestation: Path | str | None,
    allow_unfrozen_dry_run: bool,
    frozen_commit: str,
    work_ids: list[str],
    frozen_files: dict[str, bytes],
    release: dict | None = None,
    loaded_receipts: list[dict] | None = None,
    check_verifier_sync: bool = False,
    context_label: str = 'Work',
) -> Iterator[tuple[bool, str | None]]:
    """Hold Personal / revocation lock atomically across final authority verification and receipt write (RR-09)."""
    eff_attestation: Path | str | None = freeze_attestation or (
        os.environ.get('PRISM_FREEZE_ATTESTATION', '').strip() or None if repo_id is not None else None
    )
    if repo_id is None or allow_unfrozen_dry_run:
        yield False, None
        return
    root_dir = Path(root_path).resolve(strict=True)
    with ExitStack() as stack:
        locked_personal: tuple[Path, dict] | None = None
        if eff_attestation is not None:
            att_p = Path(eff_attestation)
            if not att_p.is_absolute():
                att_p = att_p.resolve()
            lock_candidates = [_revocation_lock_path(att_p.parent / FREEZE_REVOCATION_FILENAME)]
            env_rev = os.environ.get('PRISM_FREEZE_REVOCATIONS', '').strip()
            if env_rev:
                lock_candidates.append(_revocation_lock_path(Path(env_rev).resolve()))
            for lp in sorted({p for p in lock_candidates}):
                if lp.is_symlink():
                    yield False, f'untrusted revocation lock symlink: {lp}'
                    return
                if lp.exists():
                    try:
                        fd = os.open(
                            lp,
                            os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0),
                        )
                    except OSError as exc:
                        yield False, f'unreadable freeze revocation lock {lp}: {exc}'
                        return
                    stack.callback(os.close, fd)
                    st_lp = os.fstat(fd)
                    if not stat.S_ISREG(st_lp.st_mode) or (st_lp.st_mode & 0o022) != 0:
                        yield False, f'untrusted freeze revocation lock permissions: {lp}'
                        return
                    if pwd.getpwuid(os.geteuid()).pw_name == 'prism-worker' and st_lp.st_uid == os.geteuid():
                        yield False, f'prism-worker cannot own freeze revocation lock: {lp}'
                        return
                    fcntl.flock(fd, fcntl.LOCK_SH)
        else:
            locked_personal = stack.enter_context(personal.locked(root_dir, repo_id, mode='chip'))
        try:
            _check_epoch_work_authority_unlocked(
                root_dir, repo_id=repo_id, eff_attestation=eff_attestation,
                frozen_commit=frozen_commit, work_ids=work_ids, frozen_files=frozen_files,
                release=release, loaded_receipts=loaded_receipts, check_verifier_sync=check_verifier_sync,
                locked_personal=locked_personal,
            )
        except ValueError as auth_err:
            yield False, str(auth_err)
            return
        yield True, None


def verify_oracle_freeze_locked(folder, owner, merged, work_id=None):
    """Verify an already-activated Personal HG1 Freeze while caller holds `personal.locked`."""
    _live(owner)
    last, _, phase = personal.history(folder, owner)
    if not last or not last['checkpoint'] or last['response']['signed']['decision'] != 'Approve':
        raise ValueError('no active Personal HG1 approval')
    vote = last['response']['signed']
    if vote['subject']['ci'].get('gate') == 'prism.v1-hg1/v1':
        hg1_part = vote['subject'].get('hg1') or {}
        _check_epoch_release_binding(folder, hg1_part)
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


def _track_attestation_path(
    folder: Path,
    out_path: Path,
    *,
    epoch: int | None = None,
    decision_sha256: str | None = None,
    subject_sha256: str | None = None,
) -> None:
    paths, entries = _load_tracked_attestations(folder)
    resolved = str(out_path.resolve())
    if resolved not in paths:
        paths.append(resolved)
    if epoch is not None and decision_sha256 is not None and subject_sha256 is not None:
        if type(epoch) is not int or epoch < 1 or not _is_hex64(decision_sha256) or not _is_hex64(subject_sha256):
            raise ValueError('invalid attestation tracking metadata')
        key = (resolved, decision_sha256)
        existing_keys = {(e['path'], e['decision_sha256']) for e in entries}
        if key not in existing_keys:
            entries.append({
                'path': resolved,
                'epoch': epoch,
                'decision_sha256': decision_sha256,
                'subject_sha256': subject_sha256,
            })
    tracker = safe_path(folder, 'freeze-attestations.json')
    tmp = safe_path(folder, f'.freeze-attestations.tmp.{os.getpid()}')
    payload = {'schema': 'prism.freeze-attestation-index/v1', 'paths': paths, 'entries': entries}
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), 'wb') as stream:
        stream.write(canonical(payload))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, tracker)


def _ensure_revocation_signer(folder: Path, owner: dict) -> tuple[str, str]:
    """Return Gate-owned Ed25519 key name & public key for signing freeze revocation lists (RC3-02)."""
    if owner.get('schema') == personal.TRUSTFUL:
        personal.check_trustful(owner)
        return 'signer', str(owner['public_key']).strip()
    key = safe_path(folder, 'revocation-signer')
    pub = safe_path(folder, 'revocation-signer.pub')
    if (folder.resolve(strict=True) != folder or folder.stat().st_uid != os.geteuid()
            or folder.stat().st_mode & 0o077 or load_json(safe_path(folder, 'owner.json')) != owner):
        raise ValueError('untrusted Personal folder for revocation signer')
    if not key.exists():
        proc = subprocess.run(
            [personal.KEYGEN, '-q', '-t', 'ed25519', '-N', '', '-f', str(key)],
            cwd=folder, env=personal.KEY_ENV, capture_output=True, start_new_session=True, timeout=10,
        )
        if proc.returncode:
            raise ValueError('failed to initialize Gate revocation signing key')
        os.chmod(key, 0o600)
    if key.stat().st_uid != os.geteuid() or key.stat().st_mode & 0o077 or not pub.is_file():
        raise ValueError('untrusted Gate revocation signing key permissions')
    return 'revocation-signer', pub.read_text(encoding='ascii').strip()


def _sign_revocation_entry(folder: Path, owner: dict, key_name: str, entry_digest_hex: str) -> str:
    key = safe_path(folder, key_name)
    if (folder.resolve(strict=True) != folder or folder.stat().st_uid != os.geteuid()
            or folder.stat().st_mode & 0o077 or key.stat().st_uid != os.geteuid() or key.stat().st_mode & 0o077
            or load_json(safe_path(folder, 'owner.json')) != owner):
        raise ValueError('untrusted Gate key or registration for revocation list signing')
    proc = subprocess.run(
        [personal.KEYGEN, '-q', '-Y', 'sign', '-f', key_name, '-n', FREEZE_REVOCATION_NAMESPACE],
        cwd=folder, env=personal.KEY_ENV, input=entry_digest_hex.encode('ascii'), capture_output=True,
        start_new_session=True, timeout=10,
    )
    if proc.returncode:
        raise ValueError('Gate freeze revocation list signing failed')
    return proc.stdout.decode('ascii')


def _verify_revocation_entry_sig(principal: str, pub_key: str, entry_digest_hex: str, signature: str) -> None:
    if (not isinstance(principal, str) or not principal
            or not isinstance(pub_key, str) or not pub_key.strip()
            or not isinstance(signature, str) or not 0 < len(signature) <= 4096):
        raise ValueError('invalid Gate signature on freeze revocation list')
    with TemporaryDirectory(prefix='prism-rev-sig-', dir='/tmp') as scratch:
        td = Path(scratch)
        (td / 'signers').write_text(
            f'{principal} namespaces="{FREEZE_REVOCATION_NAMESPACE}" {pub_key.strip()}\n', encoding='ascii',
        )
        (td / 'signature').write_bytes(signature.encode('ascii'))
        proc = subprocess.run(
            [personal.KEYGEN, '-Y', 'verify', '-f', 'signers', '-I', principal,
             '-n', FREEZE_REVOCATION_NAMESPACE, '-s', 'signature'],
            input=entry_digest_hex.encode('ascii'), cwd=td, capture_output=True, env=personal.KEY_ENV, timeout=10,
        )
    if proc.returncode:
        raise ValueError('invalid Gate signature on freeze revocation list')


def _merge_revocation_list(
    path: Path,
    *,
    mode: int,
    payloads: set[str],
    decisions: set[str],
    subjects: set[str],
    signer_folder: Path | None = None,
    signer_owner: dict | None = None,
) -> None:
    """Atomically and fail-closed update a Gate-signed freeze revocation list under an exclusive file lock (RC-08/RB2-03/RC3-02)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _revocation_lock_path(path)
    if lock_path.is_symlink():
        raise ValueError(f'untrusted freeze revocation lock symlink: {lock_path}')
    with os.fdopen(
        os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), mode),
        'r+b',
    ) as lock_fd:
        os.fchmod(lock_fd.fileno(), mode)
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        existing_p: set[str] = set()
        existing_d: set[str] = set()
        existing_s: set[str] = set()
        signed_entries: dict[str, dict] = {}
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file():
                raise ValueError(f'untrusted freeze revocation list: {path}')
            try:
                cur = load_json(path)
            except (OSError, ValueError) as exc:
                raise ValueError(f'corrupt freeze revocation list (refusing to overwrite): {path}') from exc
            if not isinstance(cur, dict) or cur.get('schema') != FREEZE_REVOCATION_LIST_SCHEMA:
                raise ValueError(f'corrupt freeze revocation list schema (refusing to overwrite): {path}')
            for key, dest in (
                ('revoked_payload_sha256s', existing_p),
                ('revoked_decision_sha256s', existing_d),
                ('revoked_subject_sha256s', existing_s),
            ):
                vals = cur.get(key)
                if not isinstance(vals, list) or any(not isinstance(x, str) for x in vals):
                    raise ValueError(f'corrupt freeze revocation list field {key}: {path}')
                dest.update(vals)
            raw_entries = cur.get('signed_entries')
            if raw_entries is not None:
                if not isinstance(raw_entries, dict):
                    raise ValueError(f'corrupt freeze revocation list signed_entries: {path}')
                for fp_k, ent in raw_entries.items():
                    if not isinstance(fp_k, str) or not isinstance(ent, dict):
                        raise ValueError(f'corrupt freeze revocation list entry: {path}')
                    signed_entries[fp_k] = ent
        now_ts = int(time())
        if signer_folder is not None and signer_owner is not None:
            fp = str(signer_owner.get('fingerprint') or '')
            if not fp:
                raise ValueError('missing signer_owner.fingerprint for revocation list')
            ep, ed, es = set(payloads), set(decisions), set(subjects)
            prior_ent = signed_entries.get(fp)
            if prior_ent is not None:
                prior_pl = prior_ent.get('payload')
                if not isinstance(prior_pl, dict) or prior_pl.get('schema') != FREEZE_REVOCATION_ENTRY_SCHEMA:
                    raise ValueError(f'corrupt signed revocation entry for owner: {path}')
                for key, dest in (
                    ('revoked_payload_sha256s', ep),
                    ('revoked_decision_sha256s', ed),
                    ('revoked_subject_sha256s', es),
                ):
                    vals = prior_pl.get(key)
                    if not isinstance(vals, list) or any(not isinstance(x, str) for x in vals):
                        raise ValueError(f'corrupt signed revocation entry field {key}: {path}')
                    dest.update(vals)
            key_name, _ = _ensure_revocation_signer(signer_folder, signer_owner)
            entry_payload = {
                'schema': FREEZE_REVOCATION_ENTRY_SCHEMA,
                'owner_fingerprint': fp,
                'repository_id': int(signer_owner['repo_id']),
                'list_path': str(path.resolve()),
                'revoked_payload_sha256s': sorted(ep),
                'revoked_decision_sha256s': sorted(ed),
                'revoked_subject_sha256s': sorted(es),
                'updated_at': now_ts,
            }
            sig = _sign_revocation_entry(signer_folder, signer_owner, key_name, digest(entry_payload))
            signed_entries[fp] = {'payload': entry_payload, 'signature': sig}
            existing_p.update(ep)
            existing_d.update(ed)
            existing_s.update(es)
        doc: dict = {
            'schema': FREEZE_REVOCATION_LIST_SCHEMA,
            'revoked_payload_sha256s': sorted(existing_p | payloads),
            'revoked_decision_sha256s': sorted(existing_d | decisions),
            'revoked_subject_sha256s': sorted(existing_s | subjects),
            'updated_at': now_ts,
        }
        if signed_entries:
            doc['signed_entries'] = signed_entries
        tmp = path.with_name(f'.{path.name}.tmp.{os.getpid()}')
        with os.fdopen(os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, mode), 'wb') as stream:
            stream.write(canonical(doc) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)


def ensure_revocation_list(
    path: Path,
    *,
    mode: int = 0o644,
    signer_folder: Path | None = None,
    signer_owner: dict | None = None,
) -> None:
    """Create or validate a Gate-signed freeze revocation list without erasing existing revocations (RC-08/RC3-02)."""
    _merge_revocation_list(
        path, mode=mode, payloads=set(), decisions=set(), subjects=set(),
        signer_folder=signer_folder, signer_owner=signer_owner,
    )


def _check_revocation_file(
    rev_path: Path,
    *,
    payload_sha: str,
    decision_sha: str,
    subject_sha: str,
    caller_name: str,
    require_public_perms: bool,
    require_exists: bool = False,
    owner_fingerprint: str | None = None,
    repository_id: int | None = None,
    verifier_principal: str | None = None,
    verifier_public_key: str | None = None,
) -> dict | None:
    if not rev_path.exists() and not rev_path.is_symlink():
        if require_exists:
            raise ValueError(f'missing Gate-owned freeze revocation list: {rev_path}')
        return None
    if rev_path.is_symlink() or not rev_path.is_file():
        raise ValueError(f'untrusted freeze revocation list: {rev_path}')
    st = rev_path.stat()
    if require_public_perms:
        if st.st_mode & 0o022:
            raise ValueError('freeze revocation list must not be group- or world-writable')
        if caller_name == 'prism-worker' and (
            st.st_uid == os.geteuid()
            or rev_path.parent.stat().st_uid == os.geteuid()
            or (rev_path.parent.stat().st_mode & 0o022) != 0
        ):
            raise ValueError('prism-worker cannot own the freeze revocation list or its directory')
    raw = load_json(rev_path)
    if not isinstance(raw, dict) or raw.get('schema') != FREEZE_REVOCATION_LIST_SCHEMA:
        raise ValueError('unsupported freeze revocation list schema')
    if (
        payload_sha in (raw.get('revoked_payload_sha256s') or ())
        or decision_sha in (raw.get('revoked_decision_sha256s') or ())
        or subject_sha in (raw.get('revoked_subject_sha256s') or ())
    ):
        raise ValueError('HG1 freeze attestation has been revoked')
    # RC3-02: Cryptographically verify Gate signature over owner's revocation entry (blocks self-planted empty lists!).
    if owner_fingerprint is not None and verifier_principal is not None and verifier_public_key is not None:
        raw_entries = raw.get('signed_entries')
        if not isinstance(raw_entries, dict) or owner_fingerprint not in raw_entries:
            raise ValueError(f'freeze revocation list missing Gate-signed entry for owner: {rev_path}')
        ent = raw_entries[owner_fingerprint]
        if not isinstance(ent, dict):
            raise ValueError('malformed Gate-signed freeze revocation entry')
        fields(ent, {'payload', 'signature'}, 'freeze revocation entry')
        ent_pl = ent['payload']
        if not isinstance(ent_pl, dict):
            raise ValueError('malformed Gate-signed freeze revocation entry payload')
        fields(
            ent_pl,
            {
                'schema', 'owner_fingerprint', 'repository_id', 'list_path',
                'revoked_payload_sha256s', 'revoked_decision_sha256s', 'revoked_subject_sha256s', 'updated_at',
            },
            'freeze revocation entry payload',
        )
        if ent_pl['schema'] != FREEZE_REVOCATION_ENTRY_SCHEMA:
            raise ValueError('unsupported freeze revocation entry schema')
        if ent_pl['owner_fingerprint'] != owner_fingerprint:
            raise ValueError('freeze revocation entry owner_fingerprint mismatch')
        if repository_id is not None and positive_id(ent_pl['repository_id']) != positive_id(repository_id):
            raise ValueError('freeze revocation entry repository_id mismatch')
        if ent_pl['list_path'] != str(rev_path.resolve()):
            raise ValueError('freeze revocation entry list_path mismatch (relocated revocation list rejected)')
        _verify_revocation_entry_sig(verifier_principal, verifier_public_key, digest(ent_pl), str(ent['signature']))
        if (
            payload_sha in (ent_pl.get('revoked_payload_sha256s') or ())
            or decision_sha in (ent_pl.get('revoked_decision_sha256s') or ())
            or subject_sha in (ent_pl.get('revoked_subject_sha256s') or ())
        ):
            raise ValueError('HG1 freeze attestation has been revoked')
    return raw


def invalidate_freeze_attestations(folder: Path, *, signer_owner: dict | None = None) -> list[str]:
    """Mark Gate-exported HG1 freeze attestations and signed revocation lists revoked atomically (P1-01/RC-08/RB2-03/RB3-02)."""
    revoked_paths: list[str] = []
    all_payloads: set[str] = set()
    all_decisions: set[str] = set()
    all_subjects: set[str] = set()
    by_dir: dict[Path, tuple[set[str], set[str], set[str]]] = {}
    to_mark_revoked: list[tuple[Path, dict]] = []
    errors: list[Exception] = []

    if signer_owner is None:
        owner_path = safe_path(folder, 'owner.json')
        if owner_path.is_file() and not owner_path.is_symlink():
            try:
                loaded_owner = load_json(owner_path)
                if isinstance(loaded_owner, dict) and loaded_owner.get('fingerprint'):
                    signer_owner = loaded_owner
            except (OSError, ValueError) as exc:
                errors.append(exc)

    # Phase 1 (Read-only collection): gather all revocation identifiers before mutating any file.
    for freeze_file in sorted(folder.glob('freeze-*.json')):
        if freeze_file.is_symlink() or not freeze_file.is_file():
            continue
        try:
            anc = load_json(freeze_file)
            if isinstance(anc, dict):
                if isinstance(anc.get('decision_sha256'), str):
                    all_decisions.add(anc['decision_sha256'])
                if isinstance(anc.get('subject_sha256'), str):
                    all_subjects.add(anc['subject_sha256'])
        except (OSError, ValueError) as exc:
            errors.append(exc)

    raw_paths: list[str] = []
    try:
        raw_paths, _ = _load_tracked_attestations(folder)
    except (OSError, ValueError) as exc:
        errors.append(exc)

    for p_str in raw_paths:
        p = Path(p_str)
        dir_sets = by_dir.setdefault(p.parent, (set(), set(), set()))
        if not p.exists() and not p.is_symlink():
            continue
        if p.is_symlink() or not p.is_file():
            errors.append(ValueError(f'untrusted tracked freeze attestation path: {p}'))
            continue
        try:
            doc = load_json(p)
        except (OSError, ValueError) as exc:
            errors.append(exc)
            continue
        if isinstance(doc, dict) and doc.get('schema') == FREEZE_ATTESTATION_SCHEMA:
            p_sha = doc.get('payload_sha256')
            raw_pl = doc.get('payload')
            pl: dict = raw_pl if isinstance(raw_pl, dict) else {}
            d_sha = pl.get('decision_sha256')
            s_sha = pl.get('subject_sha256')
            if isinstance(p_sha, str):
                all_payloads.add(p_sha)
                dir_sets[0].add(p_sha)
            if isinstance(d_sha, str):
                all_decisions.add(d_sha)
                dir_sets[1].add(d_sha)
            if isinstance(s_sha, str):
                all_subjects.add(s_sha)
                dir_sets[2].add(s_sha)
            to_mark_revoked.append((p, doc))

    # Phase 2 (Authoritative revocation lists FIRST): ensure pre-existing copies are blocked even on partial tracked-file failure!
    eff_signer_folder: Path | None = folder if signer_owner is not None else None
    if all_payloads or all_decisions or all_subjects:
        try:
            _merge_revocation_list(
                safe_path(folder, 'revoked-attestations.json'),
                mode=0o600, payloads=all_payloads, decisions=all_decisions, subjects=all_subjects,
                signer_folder=eff_signer_folder, signer_owner=signer_owner,
            )
        except (OSError, ValueError) as exc:
            errors.append(exc)
        env_rev = os.environ.get('PRISM_FREEZE_REVOCATIONS', '').strip()
        if env_rev:
            try:
                _merge_revocation_list(
                    Path(env_rev),
                    mode=0o644, payloads=all_payloads, decisions=all_decisions, subjects=all_subjects,
                    signer_folder=eff_signer_folder, signer_owner=signer_owner,
                )
            except (OSError, ValueError) as exc:
                errors.append(exc)
    for att_dir, (dp, dd, ds) in by_dir.items():
        if dp or dd or ds or all_payloads or all_decisions or all_subjects:
            try:
                _merge_revocation_list(
                    att_dir / FREEZE_REVOCATION_FILENAME,
                    mode=0o644, payloads=dp | all_payloads, decisions=dd | all_decisions, subjects=ds | all_subjects,
                    signer_folder=eff_signer_folder, signer_owner=signer_owner,
                )
            except (OSError, ValueError) as exc:
                errors.append(exc)

    # Phase 3 (Tracked attestation rewrite AFTER revocation lists are safely persisted)
    for p, doc in to_mark_revoked:
        try:
            doc['revoked'] = True
            doc['revoked_at'] = int(time())
            doc['proof'] = {'revoked': True}
            _write_public_attestation(p, doc)
            revoked_paths.append(str(p))
        except (OSError, ValueError) as exc:
            errors.append(exc)

    if errors:
        raise errors[0]
    return revoked_paths


def export_freeze_attestation_locked(
    folder: Path,
    owner: dict,
    root: Path,
    merged: str,
    output_path: Path,
    *,
    ttl_sec: int = FREEZE_ATTESTATION_DEFAULT_TTL_SEC,
    strict_assertion: dict | None = None,
    issued_at: int | None = None,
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
    require_chip_release_epoch(plan['epoch'], plan)
    contract_sha = digest(parse_json(files['governance/contract.json']))
    if contract_sha != anchor['contract_sha256']:
        raise ValueError('frozen commit contract_sha256 disagrees with active HG1 Freeze')
    if 'plan_sha256' in hg1_part and hg1_part['plan_sha256'] != plan_sha:
        raise ValueError('frozen commit plan_sha256 disagrees with active HG1 Freeze')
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

    now = int(time()) if issued_at is None else int(issued_at)
    epoch_transition_binding = _build_epoch_transition_binding(folder, anchor['epoch'])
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
        **({'epoch_transition_binding': epoch_transition_binding} if epoch_transition_binding is not None else {}),
    }
    payload_sha = digest(payload)
    if amode == 'trustful':
        proof: dict = {
            'kind': 'trustful_ed25519',
            'signature': _sign_freeze_attestation_trustful(folder, owner, payload_sha),
        }
    else:
        if not isinstance(strict_assertion, dict):
            raise ValueError(
                'strict HG1 freeze attestation requires a WebAuthn assertion bound to payload_sha256 '
                '(RC-01: unsigned decision_bundle reuse is forbidden)'
            )
        _, rev_pub_key = _ensure_revocation_signer(folder, owner)
        att_challenge = strict_freeze_attestation_challenge(
            owner_public, payload_sha, digest(last['response']), revocation_public_key=rev_pub_key,
        )
        webauthn.verify_freeze_attestation(owner_public, att_challenge, strict_assertion)
        proof = {
            'kind': 'strict_webauthn_attestation',
            'decision_bundle': last['response'],
            'attestation_assertion': strict_assertion,
            'revocation_public_key': rev_pub_key,
        }

    doc = {
        'schema': FREEZE_ATTESTATION_SCHEMA,
        'revoked': False,
        'payload': payload,
        'payload_sha256': payload_sha,
        'proof': proof,
    }
    # RR-01: Persist tracking entry and Gate-signed revocation list BEFORE publishing the Worker attestation!
    _track_attestation_path(
        folder,
        out_path,
        epoch=int(anchor['epoch']),
        decision_sha256=str(anchor['decision_sha256']),
        subject_sha256=str(anchor['subject_sha256']),
    )
    retired_dec_set = (
        {epoch_transition_binding['retired_decision_sha256']}
        if epoch_transition_binding and epoch_transition_binding.get('retired_decision_sha256')
        else set()
    )
    retired_sub_set = (
        {epoch_transition_binding['retired_subject_sha256']}
        if epoch_transition_binding and epoch_transition_binding.get('retired_subject_sha256')
        else set()
    )
    _merge_revocation_list(
        out_path.parent / FREEZE_REVOCATION_FILENAME,
        mode=0o644,
        payloads=set(),
        decisions=retired_dec_set,
        subjects=retired_sub_set,
        signer_folder=folder,
        signer_owner=owner,
    )
    env_rev = os.environ.get('PRISM_FREEZE_REVOCATIONS', '').strip()
    if env_rev:
        _merge_revocation_list(
            Path(env_rev),
            mode=0o644,
            payloads=set(),
            decisions=retired_dec_set,
            subjects=retired_sub_set,
            signer_folder=folder,
            signer_owner=owner,
        )
    _write_public_attestation(out_path, doc)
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


def prepare_strict_freeze_attestation(
    root: Path,
    repo_id: int,
    merged: str,
    output_path: Path,
    *,
    ttl_sec: int = FREEZE_ATTESTATION_DEFAULT_TTL_SEC,
    issued_at: int | None = None,
) -> dict:
    """Gate-side Phase 1 helper (RC2-03): compute deterministic WebAuthn challenge for Strict freeze attestation export."""
    if type(ttl_sec) is not int or not (60 <= ttl_sec <= FREEZE_ATTESTATION_MAX_TTL_SEC):
        raise ValueError(f'ttl_sec must be integer in [60, {FREEZE_ATTESTATION_MAX_TTL_SEC}]')
    root_p = Path(root).resolve(strict=True)
    out_path = Path(output_path)
    require_external(root_p, out_path)
    with personal.locked(root_p, repo_id, mode='chip') as (folder, owner):
        if out_path.resolve().is_relative_to(folder.parent.resolve()):
            raise ValueError('freeze attestation must be written outside the private Personal store')
        if hg1.MODES[owner['schema']] != 'strict':
            raise ValueError('--prepare-freeze-attestation is only for Strict YubiKey registrations')
        target = commit_sha(merged)
        anchor = verify_oracle_freeze_locked(folder, owner, target, work_id=None)
        last, _, _ = personal.history(folder, owner)
        vote = last['response']['signed']
        files = Revision.at(root_p, target).read_head()
        nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
        budget = parse_quantities(files['governance/budget.yaml'])
        plan = parse_json(files[PLAN_PATH])
        plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
        require_chip_release_epoch(plan['epoch'], plan)
        contract_sha = digest(parse_json(files['governance/contract.json']))
        oracle_sha = oracle_tree_digest(files)
        work_scopes = {
            wid: list(plan['subagent_tasks'][wid]['write_scope'])
            for wid in sorted(anchor['work'])
            if wid in (plan.get('subagent_tasks') or {})
        }
        owner_public = {
            'schema': owner['schema'], 'repo': owner['repo'], 'repo_id': owner['repo_id'],
            'approver': owner['approver'], 'fingerprint': owner['fingerprint'],
            'rp': owner['rp'], 'credential': owner['credential'], 'user_id': owner['user_id'],
        }
        now = int(time()) if issued_at is None else int(issued_at)
        epoch_transition_binding = _build_epoch_transition_binding(folder, anchor['epoch'])
        payload = {
            'schema': FREEZE_ATTESTATION_SCHEMA, 'repository_id': owner['repo_id'], 'repository': owner['repo'],
            'epoch': anchor['epoch'], 'sequence': int(vote['sequence']), 'merged_sha': target,
            'contract_sha256': contract_sha, 'plan_sha256': plan_sha, 'oracle_tree_sha256': oracle_sha,
            'hg1_manifest_sha256': anchor.get('hg1_manifest_sha256', ''),
            'ralplan_sha256': anchor.get('ralplan_sha256', ''),
            'subject_sha256': anchor['subject_sha256'], 'decision_sha256': anchor['decision_sha256'],
            'work': list(anchor['work']), 'work_scopes': work_scopes, 'approval_mode': 'strict',
            'issued_at': now, 'expires_at': now + ttl_sec, 'owner_public': owner_public,
            **({'epoch_transition_binding': epoch_transition_binding} if epoch_transition_binding is not None else {}),
        }
        payload_sha = digest(payload)
        _, rev_pub_key = _ensure_revocation_signer(folder, owner)
        chal = strict_freeze_attestation_challenge(
            owner_public, payload_sha, digest(last['response']), revocation_public_key=rev_pub_key,
        )
        return {
            'status': 'freeze_attestation_prepared',
            'approval_mode': 'strict',
            'attestation_path': str(out_path),
            'payload_sha256': payload_sha,
            'challenge_sha256': chal.hex(),
            'revocation_public_key': rev_pub_key,
            'issued_at': now,
            'expires_at': now + ttl_sec,
            'ttl_sec': ttl_sec,
            'merged_sha': target,
            'can_tapeout': False,
        }


def export_freeze_attestation(
    root: Path,
    repo_id: int,
    merged: str,
    output_path: Path,
    *,
    ttl_sec: int = FREEZE_ATTESTATION_DEFAULT_TTL_SEC,
    strict_assertion: dict | None = None,
    issued_at: int | None = None,
) -> dict:
    """Gate-side entry to export a signed, read-only HG1 Freeze Attestation for `prism-worker` (P1-01/RC-01)."""
    root = Path(root).resolve(strict=True)
    with personal.locked(root, repo_id, mode='chip') as (folder, owner):
        return export_freeze_attestation_locked(
            folder, owner, root, merged, Path(output_path),
            ttl_sec=ttl_sec, strict_assertion=strict_assertion, issued_at=issued_at,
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
    revocation_list: Path | str | None = None,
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
    if caller_name == 'prism-worker' and (
        st.st_uid == os.geteuid()
        or att_path.parent.stat().st_uid == os.geteuid()
        or (att_path.parent.stat().st_mode & 0o022) != 0
    ):
        raise ValueError(
            'prism-worker cannot own the freeze attestation or its directory (must be non-writable and owned by prism-gate/root)'
        )

    doc = load_json(att_path)
    if not isinstance(doc, dict) or doc.get('schema') != FREEZE_ATTESTATION_SCHEMA:
        raise ValueError('unsupported HG1 freeze attestation schema')
    if type(doc.get('revoked')) is not bool:
        raise ValueError('invalid HG1 freeze attestation revoked flag (must be boolean)')
    if doc['revoked'] is True:
        raise ValueError('HG1 freeze attestation has been revoked')
    fields(doc, {'schema', 'revoked', 'payload', 'payload_sha256', 'proof'}, 'freeze attestation')
    payload = doc['payload']
    if not isinstance(payload, dict) or digest(payload) != hex_digest(doc['payload_sha256'], 'payload_sha256'):
        raise ValueError('tampered HG1 freeze attestation payload digest')

    base_payload_keys = {
        'schema', 'repository_id', 'repository', 'epoch', 'sequence', 'merged_sha',
        'contract_sha256', 'plan_sha256', 'oracle_tree_sha256',
        'hg1_manifest_sha256', 'ralplan_sha256', 'subject_sha256', 'decision_sha256',
        'work', 'work_scopes', 'approval_mode', 'issued_at', 'expires_at', 'owner_public',
    }
    if int(payload.get('epoch', 1)) == 2 and 'epoch_transition_binding' in payload:
        expected_payload_keys = base_payload_keys | {'epoch_transition_binding'}
    else:
        expected_payload_keys = base_payload_keys
    fields(payload, expected_payload_keys, 'freeze attestation payload')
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

    # Verify cryptographic proof against public owner identity first so revocation-list verifier key is authenticated.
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
        rev_verifier_key = str(owner_public['public_key']).strip()
    elif amode == 'strict':
        if proof.get('kind') != 'strict_webauthn_attestation':
            raise ValueError('expected strict_webauthn_attestation proof bound to payload_sha256')
        personal.check_yubikey(owner_public)
        bundle = proof.get('decision_bundle')
        att_assertion = proof.get('attestation_assertion')
        rev_pub_key = proof.get('revocation_public_key')
        if not isinstance(bundle, dict):
            raise ValueError('strict freeze attestation missing decision_bundle object')
        if not isinstance(att_assertion, dict):
            raise ValueError('strict freeze attestation missing attestation_assertion object')
        if not isinstance(rev_pub_key, str) or not rev_pub_key.strip():
            raise ValueError('strict freeze attestation missing Gate revocation_public_key')
        # RC-01 / RC2-02 / RC3-02 (Option A1): Cryptographically bind payload, decision_bundle, and Gate
        # revocation_public_key to the hardware WebAuthn assertion!
        webauthn.verify_freeze_attestation(
            owner_public,
            strict_freeze_attestation_challenge(
                owner_public, doc['payload_sha256'], digest(bundle), revocation_public_key=rev_pub_key.strip(),
            ),
            att_assertion,
        )
        rev_verifier_key = rev_pub_key.strip()
        personal.signed_ballot(owner_public, bundle)
        signed_vote = bundle['signed']
        if signed_vote.get('decision') != 'Approve':
            raise ValueError('strict freeze attestation decision is not Approve')
        subj = signed_vote['subject']
        if digest(subj) != payload['subject_sha256']:
            raise ValueError('strict freeze attestation subject_sha256 mismatch')
        if int(signed_vote.get('sequence', -1)) != int(payload['sequence']):
            raise ValueError('strict freeze attestation signed sequence mismatch')
        if int((subj.get('hg1') or {}).get('epoch', 1)) != int(payload['epoch']):
            raise ValueError('strict freeze attestation signed epoch mismatch')
        if list(subj.get('work') or []) != list(payload['work']):
            raise ValueError('strict freeze attestation signed work list mismatch')
        if subj['ci'].get('merge_sha') != target or positive_id(subj['ci'].get('repository_id')) != positive_id(repo_id):
            raise ValueError('strict freeze attestation signed commit/repo mismatch')
        if subj['hg1'].get('contract_sha256') != payload['contract_sha256']:
            raise ValueError('strict freeze attestation signed contract_sha256 mismatch')
        if subj['hg1'].get('hg1_manifest_sha256') != payload['hg1_manifest_sha256']:
            raise ValueError('strict freeze attestation signed hg1_manifest_sha256 mismatch')
        if subj['hg1'].get('ralplan_sha256') != payload['ralplan_sha256']:
            raise ValueError('strict freeze attestation signed ralplan_sha256 mismatch')
        # RC2-02: Require plan_sha256 and oracle_tree_sha256 unconditionally in strict signed subject.
        if subj['hg1'].get('plan_sha256') != payload['plan_sha256']:
            raise ValueError('strict freeze attestation signed plan_sha256 mismatch')
        if subj['hg1'].get('oracle_tree_sha256') != payload['oracle_tree_sha256']:
            raise ValueError('strict freeze attestation signed oracle_tree_sha256 mismatch')
        if 'decision_bundle_sha256' in proof and proof['decision_bundle_sha256'] != digest(bundle):
            raise ValueError('strict freeze attestation decision_bundle_sha256 mismatch')
    else:
        raise ValueError(f'unsupported freeze attestation approval_mode: {amode!r}')

    # RC-08 / RB2-03 / RC3-02: Require an existing Gate-signed revocation list without touching private Personal state (P1-01).
    # Deleting the list, copying to an untracked dir, or planting an unsigned empty list MUST all fail closed!
    p_sha = doc['payload_sha256']
    d_sha = hex_digest(payload['decision_sha256'], 'decision_sha256')
    s_sha = hex_digest(payload['subject_sha256'], 'subject_sha256')
    rev_check_kw = {
        'payload_sha': p_sha,
        'decision_sha': d_sha,
        'subject_sha': s_sha,
        'caller_name': caller_name,
        'require_public_perms': True,
        'owner_fingerprint': str(owner_public['fingerprint']),
        'repository_id': positive_id(payload['repository_id']),
        'verifier_principal': str(owner_public['approver']),
        'verifier_public_key': rev_verifier_key,
    }
    eff_rev_list = revocation_list or os.environ.get('PRISM_FREEZE_REVOCATIONS', '').strip() or None
    sibling_rev = att_path.parent / FREEZE_REVOCATION_FILENAME
    verified_rev_docs: list[dict] = []
    sib_doc = _check_revocation_file(sibling_rev, require_exists=(eff_rev_list is None), **rev_check_kw)
    if sib_doc is not None:
        verified_rev_docs.append(sib_doc)
    if eff_rev_list is not None:
        rev_p = Path(eff_rev_list)
        if not rev_p.is_absolute():
            rev_p = rev_p.resolve()
        require_external(root_path, rev_p)
        env_doc = _check_revocation_file(rev_p, require_exists=True, **rev_check_kw)
        if env_doc is not None:
            verified_rev_docs.append(env_doc)

    # Cross-verify every frozen artifact digest against the chip repository's pinned frozen commit
    files = frozen_files if frozen_files is not None else Revision.at(root_path, target).read_head()
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan = parse_json(files[PLAN_PATH])
    plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
    require_chip_release_epoch(plan['epoch'], plan)
    contract_sha = digest(parse_json(files['governance/contract.json']))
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

    prior_epoch_retired = False
    if int(payload['epoch']) == 2:
        etb = payload.get('epoch_transition_binding')
        if not isinstance(etb, dict):
            raise ValueError('Epoch 2 freeze attestation missing epoch_transition_binding')
        fields(etb, EPOCH_TRANSITION_BINDING_KEYS, 'epoch_transition_binding')
        if etb['from_epoch'] != 1 or etb['to_epoch'] != 2 or etb['prior_attestations_revoked'] is not True:
            raise ValueError('invalid Epoch 2 epoch_transition_binding flags')
        expected_ballot = (plan.get('epoch_lineage') or {}).get('parent_hg2_ballot_sha256')
        if hex_digest(etb['hg2_ballot_sha256'], 'hg2_ballot_sha256') != expected_ballot:
            raise ValueError('Epoch 2 freeze attestation transition ballot mismatch')
        ret_dec = str(etb['retired_decision_sha256'] or '')
        ret_sub = str(etb['retired_subject_sha256'] or '')
        if ret_dec and not _is_hex64(ret_dec):
            raise ValueError('invalid retired_decision_sha256 in epoch_transition_binding')
        if ret_sub and not _is_hex64(ret_sub):
            raise ValueError('invalid retired_subject_sha256 in epoch_transition_binding')
        if not verified_rev_docs:
            raise ValueError('Epoch 2 freeze attestation requires a verified revocation list')
        fp = str(owner_public['fingerprint'])
        for rdoc in verified_rev_docs:
            ent_pl = ((rdoc.get('signed_entries') or {}).get(fp) or {}).get('payload') or {}
            if ret_dec and (
                ret_dec not in (rdoc.get('revoked_decision_sha256s') or ())
                or ret_dec not in (ent_pl.get('revoked_decision_sha256s') or ())
            ):
                raise ValueError('Epoch 2 revocation list does not confirm retired Epoch 1 decision')
            if ret_sub and (
                ret_sub not in (rdoc.get('revoked_subject_sha256s') or ())
                or ret_sub not in (ent_pl.get('revoked_subject_sha256s') or ())
            ):
                raise ValueError('Epoch 2 revocation list does not confirm retired Epoch 1 subject')
        prior_epoch_retired = True

    if not isinstance(payload['work'], list) or not payload['work'] or any(not isinstance(w, str) or not w for w in payload['work']):
        raise ValueError('invalid freeze attestation work list')
    scopes_map = payload.get('work_scopes')
    if not isinstance(scopes_map, dict) or set(scopes_map.keys()) != set(payload['work']):
        raise ValueError('freeze attestation write_scope mismatch: work_scopes keys disagree with payload.work')
    for wid_check in payload['work']:
        expected_scope = list((plan.get('subagent_tasks') or {}).get(wid_check, {}).get('write_scope') or [])
        if scopes_map.get(wid_check) != expected_scope:
            raise ValueError(f'freeze attestation write_scope mismatch for {wid_check}')

    if work_id is not None:
        if work_id not in payload['work']:
            raise ValueError(f'work {work_id} is not unlocked by the HG1 freeze attestation')

    return {
        'schema': 'prism.personal-freeze/v1',
        'epoch': int(payload['epoch']),
        'sequence': int(payload['sequence']),
        'prior_epoch_retired': prior_epoch_retired,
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
        _check_epoch_release_binding(folder, hg1_part)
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
           export_response=None, export_freeze_attestation_path=None, prepare_freeze_attestation_path=None,
           freeze_attestation_out=None, strict_attestation_assertion_path=None, attestation_issued_at=None,
           attestation_ttl_sec=FREEZE_ATTESTATION_DEFAULT_TTL_SEC,
           latest=False, mode='undine', commit=None):
    actions = (
        (export_response is not None)
        + (export_freeze_attestation_path is not None)
        + (prepare_freeze_attestation_path is not None)
        + activate + status + latest
    )
    if actions > 1:
        raise ValueError('choose one Personal action')
    root = root.resolve(strict=True)
    if mode == 'chip':
        strict_assertion = None
        if strict_attestation_assertion_path is not None:
            ass_p = Path(strict_attestation_assertion_path)
            require_external(root, ass_p)
            strict_assertion = load_json(ass_p)
        if activate:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            return activate_v1_freeze(
                root, repo_id, target, freeze_attestation_out=freeze_attestation_out,
                ttl_sec=attestation_ttl_sec,
            )
        if prepare_freeze_attestation_path is not None:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            return prepare_strict_freeze_attestation(
                root, repo_id, target, Path(prepare_freeze_attestation_path),
                ttl_sec=attestation_ttl_sec, issued_at=attestation_issued_at,
            )
        if export_freeze_attestation_path is not None:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            return export_freeze_attestation(
                root, repo_id, target, Path(export_freeze_attestation_path),
                ttl_sec=attestation_ttl_sec, strict_assertion=strict_assertion,
                issued_at=attestation_issued_at,
            )
        if status:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            anchor = verify_oracle_freeze(root, repo_id, target, work_id=None)
            with personal.locked(root, repo_id, mode='chip') as (_, owner):
                amode = hg1.MODES.get(owner['schema'], 'legacy')
            return {'status': 'frozen', 'approval_mode': amode, 'anchor': anchor,
                    'freeze_verified': True, 'can_tapeout': False}
        if commit is not None:
            raise ValueError(
                '--commit is only valid with --mode chip and --activate, --status, '
                '--prepare-freeze-attestation, or --export-freeze-attestation'
            )
        if not (latest or export_response is not None):
            raise ValueError(
                'chip mode hg1-decision supports --activate, --status, --latest, --export-response, '
                '--prepare-freeze-attestation, or --export-freeze-attestation'
            )
    elif (
        commit is not None
        or export_freeze_attestation_path is not None
        or prepare_freeze_attestation_path is not None
        or strict_attestation_assertion_path is not None
    ):
        raise ValueError('--commit and freeze attestation options are only supported with --mode chip')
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
