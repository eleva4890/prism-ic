"""Live HG1 authentication. Only a fresh, revalidated transaction can commit a vote."""
from pathlib import Path
from secrets import token_bytes
from time import monotonic, time
from uuid import uuid4

from prism_core import hg1
from prism_core.attestation import (PERSONAL, REJECT_TAGS, RUN_ID, challenge, signature_challenge, validate_checkpoint,
                                    validate_decision, validate_revocation)
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest
from prism_core.dag import compile_dag
from prism_core.plan import validate_plan

from . import approval, intake, oracle_runner, personal, release
from .documents import file_hashes, load_json, parse_dag, parse_json, parse_quantities, safe_path
from .git_snapshot import Source, require_external


def _require_method(owner, method):
    if method not in hg1.MODES or owner['schema'] != method:
        raise ValueError('dedicated YubiKey registration required' if method == hg1.YUBIKEY
                         else 'dedicated trustful registration required')


def _snapshot(folder, owner, root, repo_id, engine, revision, ci, run, method):
    _require_method(owner, method)
    if not run.is_absolute() or not RUN_ID.fullmatch(run.name):
        raise ValueError('expected an absolute Pi checkpoint run directory')
    require_external(root, run)
    uid = intake.controller()
    records = intake.controller_records(run, uid)
    result = parse_json(records['result.json'])
    pin = hex_digest(result['archive']['HG1Intent.json']['sha256'], 'checkpoint evidence')
    # Resolve only the fixed location under the selected run, never a path from JSON.
    path = safe_path(run, 'evidence/' + pin + '.txt')
    require_external(root, path)
    raw = intake.controller_evidence(run, path, uid)
    vote = parse_json(raw)
    if vote['checkpoint_run_id'] != run.name or digest(vote) != pin:
        raise ValueError('different checkpoint run or intent')
    ready = approval.decide_locked(folder, owner, root, repo_id, engine, revision, ci)
    subject, intent = ready['subject'], ready['intent']
    if (ready['status'] != 'ready_for_checkpoint' or ready['can_checkpoint'] is not True
            or subject['fingerprint'] != owner['fingerprint'] or subject['approver'] != owner['approver']
            or subject['ci']['repository'] != owner['repo'] or subject['ci']['repository_id'] != repo_id):
        raise ValueError('different Personal registration or HG1 target')
    validate_checkpoint(subject, vote, personal.receipt_time(vote.get('issued_at'), time),
                        sequence=intent['sequence'], previous=intent['previous'])
    # Only the fresh query's clock differs from the historical foreground request.
    expected = dict(ready, intent=dict(intent, issued_at=vote['issued_at']))
    proof = intake.checkpoint(root, path, vote, expected_card=expected)
    if intake.controller_records(run, uid) != records or intake.controller_evidence(run, path, uid) != raw:
        raise ValueError('changed Controller checkpoint originals')
    return owner, proof, ready['brief_sha256'], ready['context'], digest(file_hashes(records))


def _card(vote, context):
    subject = vote['subject']
    ci = subject['ci']
    return {'action': vote['decision'], 'approver': vote['approver'], 'sequence': vote['sequence'],
            'issued_at': vote['issued_at'], 'checkpoint': vote['checkpoint_run_id'],
            'subject_sha256': vote['subject_sha256'], 'fingerprint': subject['fingerprint'],
            'review': subject['verdict'], 'work': subject['work'], 'context': context,
            'watchlist': [item['id'] for item in subject['watchlist'] if item['status'] == 'open'],
            **{k: ci[k] for k in ('repository', 'repository_id', 'pr', 'base_sha', 'head_sha', 'merge_sha',
                                   'run_id', 'attempt', 'engine_sha', 'ci_sha')}}


def _authenticate(owner, ballot, card, proof, brief, authenticate):
    binding = {'schema': hg1.BINDINGS[owner['schema']], 'nonce': token_bytes(32).hex(),
               'owner_sha256': digest(owner), 'checkpoint_sha256': digest(proof) if proof else None,
               'brief_sha256': brief, 'display_sha256': digest(card)}
    challenge = signature_challenge(owner, ballot, binding)
    start = monotonic()
    assertion = authenticate(owner, challenge)
    strict = owner['schema'] == hg1.YUBIKEY
    if not isinstance(assertion, dict if strict else str) or monotonic() - start > 120:
        raise ValueError('authentication incomplete or expired')
    bundle = {'signed': ballot, 'binding': binding, ('assertion' if strict else 'signature'): assertion}
    personal.signed_ballot(owner, bundle)
    return bundle


def _result(status, subject, sequence, method):
    return {'status': status, 'approval_mode': hg1.MODES[method], 'subject_sha256': digest(subject), 'sequence': sequence,
            'decision_recorded': True, 'work_released': False, 'can_merge': False, 'can_tapeout': False}


def confirm(root: Path, repo_id, engine, revision, ci, run, *, prompt, authenticate, method=hg1.YUBIKEY):
    root = root.resolve(strict=True)
    args = (root, repo_id, engine, revision, ci, run, method)
    with personal.locked(root, repo_id) as (folder, owner):
        before = _snapshot(folder, owner, *args)
    _, proof, brief, context, _ = before
    vote = proof['vote']
    card = _card(vote, context)
    answer = prompt(card)
    fields(answer, {'confirm', 'feedback'}, 'confirmation')
    if answer['confirm'] is not True:
        raise ValueError('cancelled')
    feedback = answer['feedback']
    fields(feedback, set(REJECT_TAGS) if vote['decision'] == 'Reject' else set(), 'rejection fields')
    ballot = {**vote, **feedback}
    validate_decision(vote['subject'], ballot, personal.receipt_time(vote['issued_at'], time),
                      sequence=vote['sequence'], previous=vote['previous'])
    bundle = _authenticate(owner, ballot, card, proof, brief, authenticate)
    # No lock across the human interaction. Serialize the complete second
    # observation, sequence check and append with revocation and activation.
    with personal.locked(root, repo_id) as (folder, current):
        after = _snapshot(folder, current, *args)
        if canonical(list(after)) != canonical(list(before)):
            raise ValueError('HG1 changed during confirmation')
        now = personal.receipt_time(ballot['issued_at'], time)
        phase = personal.append(folder, current, bundle, now, proof)
    return _result('approved_pending_merge' if phase == 'pending' else 'rejected', vote['subject'], vote['sequence'], method)


def _v1_subject(owner, root, engine, revision, ci, l1_report_path):
    release.verify_local(root, engine, revision, ci)
    require_external(root, l1_report_path)
    l1 = load_json(l1_report_path)
    source = Source.current(root)
    head = source.head
    files = source.read_head()
    meas = l1.get('measurement')
    if (not isinstance(meas, dict) or l1.get('commit_sha') != head
            or l1.get('oracle_tree_sha256') != oracle_runner.oracle_tree_digest(files)
            or digest(meas) != l1.get('measurement_sha256') or meas.get('blockers') != []):
        raise ValueError('unbound or blocked v1 L1 measurement')
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan_doc = validate_plan(parse_json(files['governance/plan.json']), nodes, budget)
    contract = parse_json(files['governance/contract.json'])
    work = sorted(n.id for n in nodes if n.kind == 'Work')
    if not hg1.valid_work_scope(work):
        raise ValueError('invalid v1 HG1 work scope')
    raw_hex = digest(plan_doc)[:32]
    pi_run_id = f'{raw_hex[:8]}-{raw_hex[8:12]}-{raw_hex[12:16]}-{raw_hex[16:20]}-{raw_hex[20:32]}'
    ci_ref = {
        'schema': 'prism.ci-subject/v1', 'domain': 'undine',
        'repository': owner['repo'], 'repository_id': owner['repo_id'],
        'pr': 1, 'base_sha': head, 'head_sha': head, 'merge_sha': head,
        'engine_sha': commit_sha(revision), 'ci_sha': commit_sha(ci),
        'run_id': 1, 'attempt': 1, 'gate': 'prism.v1-hg1/v1', 'node': 'hg1_skeleton',
        'result_sha256': digest(l1),
    }
    subject = {
        'schema': 'prism.personal-hg1-subject/v1', 'domain': 'undine', 'ci': ci_ref,
        'hg1': {
            'gate_type': 'hg1_skeleton', 'epoch': 1,
            'contract_sha256': digest(contract), 'plan_sha256': digest(plan_doc),
            'oracle_tree_sha256': l1['oracle_tree_sha256'],
            'l1_measurement_sha256': l1['measurement_sha256'],
            'recipe': meas['recipe'],
        },
        'fingerprint': owner['fingerprint'], 'pi_run_id': pi_run_id,
        'approver': owner['approver'], 'verdict': 'PASS', 'work': work, 'watchlist': [],
    }
    metrics = meas.get('metrics', {})
    summary = ', '.join(f'{k}={v}' for k, v in list(metrics.items())[:6])
    context = f"v1 Generic L1 ({meas['recipe']}) blockers=0 · {summary}"
    return subject, l1, context


def confirm_v1_strict(root: Path, repo_id, engine, revision, ci, l1_report_path: Path, decision, *,
                      prompt, authenticate):
    """Strict YubiKey-only HG1 confirmation for v1 chip-agnostic Oracle repositories."""
    if decision not in ('Approve', 'Reject'):
        raise ValueError('expected Approve or Reject')
    root = root.resolve(strict=True)
    l1_report_path = l1_report_path.resolve(strict=True)
    with personal.locked(root, repo_id) as (folder, owner):
        _require_method(owner, hg1.YUBIKEY)
        last, seen, _ = personal.history(folder, owner)
        prior = last['response']['signed'] if last else None
        if prior and prior['decision'] == 'Approve':
            raise ValueError('HG1 already approved')
        subject, l1, context = _v1_subject(owner, root, engine, revision, ci, l1_report_path)
        if subject['ci']['base_sha'] in seen:
            raise ValueError('HG1 already decided on this base')
        seq = prior['sequence'] + 1 if prior else 1
        previous = digest(prior) if prior else None
        now = int(time())
        intent = challenge(subject, now, seq, previous)
        vote = {**intent, 'decision': decision, 'checkpoint_run_id': str(uuid4()),
                **(dict.fromkeys(REJECT_TAGS, '') if decision == 'Reject' else {})}
        proof = {'journal_sha256': digest(l1), 'vote': vote}
    card = _card(vote, context)
    answer = prompt(card)
    fields(answer, {'confirm', 'feedback'}, 'confirmation')
    if answer['confirm'] is not True:
        raise ValueError('cancelled')
    feedback = answer['feedback']
    fields(feedback, set(REJECT_TAGS) if decision == 'Reject' else set(), 'rejection fields')
    ballot = {**vote, **feedback}
    validate_decision(subject, ballot, personal.receipt_time(ballot['issued_at'], time),
                      sequence=seq, previous=previous)
    bundle = _authenticate(owner, ballot, card, proof, digest(l1), authenticate)
    with personal.locked(root, repo_id) as (folder, current):
        _require_method(current, hg1.YUBIKEY)
        cur_subject, _, _ = _v1_subject(current, root, engine, revision, ci, l1_report_path)
        if canonical(cur_subject) != canonical(subject):
            raise ValueError('HG1 changed during confirmation')
        now = personal.receipt_time(ballot['issued_at'], time)
        phase = personal.append(folder, current, bundle, now, proof)
    return _result('approved_pending_merge' if phase == 'pending' else 'rejected', subject, seq, hg1.YUBIKEY)


def confirm_direct(root: Path, repo_id, engine, revision, ci, decision, confirm_subject, *,
                   feedback=None, authenticate, method=hg1.TRUSTFUL):
    """Non-interactive chat confirmation for trustful mode only. Never allowed for Strict/YubiKey."""
    if method != hg1.TRUSTFUL:
        raise ValueError('direct chat confirmation is trustful-only')
    if decision not in ('Approve', 'Reject'):
        raise ValueError('expected Approve or Reject')
    expected_sha = hex_digest(confirm_subject, 'confirm subject')
    extra = feedback or {}
    fields(extra, set(REJECT_TAGS) if decision == 'Reject' else set(), 'rejection fields')
    root = root.resolve(strict=True)
    with personal.locked(root, repo_id) as (folder, owner):
        _require_method(owner, method)
        ready = approval.decide_locked(folder, owner, root, repo_id, engine, revision, ci)
        subject, intent = ready['subject'], ready['intent']
        if (ready['status'] != 'ready_for_checkpoint' or ready['can_checkpoint'] is not True
                or subject['fingerprint'] != owner['fingerprint'] or subject['approver'] != owner['approver']
                or subject['ci']['repository'] != owner['repo'] or subject['ci']['repository_id'] != repo_id):
            raise ValueError('different Personal registration or HG1 target')
        if ready['subject_sha256'] != expected_sha:
            raise ValueError('HG1 subject_sha256 mismatch; review the current card before confirming')
        run_id = str(uuid4())
        while run_id == subject['pi_run_id']:
            run_id = str(uuid4())
        vote = {**intent, 'decision': decision, 'checkpoint_run_id': run_id}
        ballot = {**vote, **extra}
        validate_decision(subject, ballot, personal.receipt_time(ballot['issued_at'], time),
                          sequence=intent['sequence'], previous=intent['previous'])
        card = _card(ballot, ready['context'])
        proof = {'journal_sha256': digest({'schema': 'prism.trustful-chat-confirmation/v1',
                                           'subject_sha256': expected_sha, 'decision': decision,
                                           'checkpoint_run_id': run_id}),
                 'vote': vote}
        bundle = _authenticate(owner, ballot, card, proof, ready['brief_sha256'], authenticate)
        after = approval.decide_locked(folder, owner, root, repo_id, engine, revision, ci)
        if (after['subject_sha256'] != expected_sha or after['intent']['sequence'] != intent['sequence']
                or after['intent']['previous'] != intent['previous']):
            raise ValueError('HG1 changed during confirmation')
        now = personal.receipt_time(ballot['issued_at'], time)
        phase = personal.append(folder, owner, bundle, now, proof)
    return _result('approved_pending_merge' if phase == 'pending' else 'rejected', subject, ballot['sequence'], method)


def revoke(root: Path, repo_id, *, prompt, authenticate, method=hg1.YUBIKEY):
    """Revocation remains possible after a merge or CI change. It needs no new PR or Pi vote."""
    root = root.resolve(strict=True)
    with personal.locked(root, repo_id) as (folder, owner):
        _require_method(owner, method)
        last, _, _ = personal.history(folder, owner)
        if not last or last['response']['signed']['decision'] != 'Approve':
            raise ValueError('no approval to revoke')
        prior = last['response']['signed']
    card = _card(prior, 'この承認を取り消し、既存の Freeze による着手許可も失効させます。')
    card.update(action='Revoke', sequence=prior['sequence'] + 1, previous=digest(prior))
    answer = prompt(card)
    if canonical(answer) != canonical({'confirm': True, 'feedback': {}}):
        raise ValueError('cancelled')
    vote = {'schema': PERSONAL, 'decision': 'Revoke', 'issued_at': personal.receipt_time(prior['issued_at'], time),
            'sequence': card['sequence'],
            'previous': digest(prior), 'repository_id': repo_id}
    bundle = _authenticate(owner, vote, card, None, None, authenticate)
    with personal.locked(root, repo_id) as (folder, current):
        latest, _, _ = personal.history(folder, current)
        if canonical(owner) != canonical(current) or canonical(latest) != canonical(last):
            raise ValueError('registration or last approval changed')
        now = personal.receipt_time(vote['issued_at'], time)
        validate_revocation(vote, prior, now)
        personal.append(folder, current, bundle, now, None)
    return _result('revoked', prior['subject'], vote['sequence'], method)
