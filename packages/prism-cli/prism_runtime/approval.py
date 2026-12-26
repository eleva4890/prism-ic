"""Personal HG1. Verify original Pi records, live CI and a signed decision before manual merge."""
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

from prism_runtime import intake, personal, release
from prism_runtime.documents import load_json, read_file, safe_path
from prism_runtime.git_snapshot import Source, commit_parents, git, require_external
from .observe import verify_external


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


def activate_v1_freeze(root, repo_id, merged):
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
        return {'status': 'frozen', 'approval_mode': hg1.MODES[owner['schema']], 'anchor': anchor,
                'g1_frozen': True, 'work_released': True, 'can_tapeout': False}


def decide(root, repo_id, engine, revision, ci, *, activate=False, status=False,
           export_response=None, latest=False, mode='undine', commit=None):
    if (export_response is not None) + activate + status + latest > 1:
        raise ValueError('choose one Personal action')
    root = root.resolve(strict=True)
    if mode == 'chip':
        if activate:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            return activate_v1_freeze(root, repo_id, target)
        if status:
            release.verify_local(root, engine, revision, ci)
            target = commit_sha(commit) if commit is not None else Source.current(root).head
            anchor = verify_oracle_freeze(root, repo_id, target, work_id=None)
            with personal.locked(root, repo_id, mode='chip') as (_, owner):
                amode = hg1.MODES.get(owner['schema'], 'legacy')
            return {'status': 'frozen', 'approval_mode': amode, 'anchor': anchor,
                    'freeze_verified': True, 'can_tapeout': False}
        if commit is not None:
            raise ValueError('--commit is only valid with --mode chip and --activate or --status')
        if not (latest or export_response is not None):
            raise ValueError('chip mode hg1-decision supports --activate, --status, --latest, or --export-response')
    elif commit is not None:
        raise ValueError('--commit is only supported with --mode chip')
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
