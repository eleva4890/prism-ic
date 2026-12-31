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


def _v1_subject(
    owner,
    root,
    engine,
    revision,
    ci,
    l1_report_path,
    *,
    ralplan_path: Path,
    hg1_manifest_path: Path,
    intent_path: Path | None = None,
    epoch_handoff_path: Path | None = None,
    skip_interview: bool = False,
    review_card: dict | None = None,
    approving: bool = False,
    ledger_folder: Path | None = None,
    prior_vote: dict | None = None,
):
    from prism_core.pre_hg1 import evaluate_pre_hg1_gate, synthesize_skipped_intent
    from prism_core.review_facts import manifest_review
    from .pre_hg1_runner import compute_pre_hg1_snapshot_sha256
    from .git_snapshot import Revision

    release.verify_local(root, engine, revision, ci)
    require_external(root, l1_report_path)
    require_external(root, ralplan_path)
    require_external(root, hg1_manifest_path)
    if intent_path is not None:
        require_external(root, intent_path)
    if epoch_handoff_path is not None:
        require_external(root, epoch_handoff_path)

    l1 = load_json(l1_report_path)
    ralplan = load_json(ralplan_path)
    hg1_manifest = load_json(hg1_manifest_path)
    epoch_handoff = load_json(epoch_handoff_path) if epoch_handoff_path is not None else None

    source = Source.current(root)
    head = source.head
    if not isinstance(ralplan, dict) or ralplan.get('commit_sha') != head:
        raise ValueError('ralplan commit differs from HEAD')
    files = source.read_head()
    meas = l1.get('measurement')
    if (not isinstance(meas, dict) or l1.get('commit_sha') != head
            or l1.get('oracle_tree_sha256') != oracle_runner.oracle_tree_digest(files)
            or digest(meas) != l1.get('measurement_sha256') or meas.get('blockers') != []):
        raise ValueError('unbound or blocked v1 L1 measurement')
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    raw_plan = parse_json(files['governance/plan.json'])
    plan_epoch = int(raw_plan.get('epoch', 1))
    plan_sha = validate_plan(raw_plan, nodes, budget, epoch=plan_epoch)
    prior_files = None
    prior_dag_nodes = None
    current_dag_nodes = None
    parent_hg2_ballot_sha = None
    if ledger_folder is not None:
        min_ep = personal.minimum_permitted_epoch(ledger_folder)
        if plan_epoch < min_ep:
            raise ValueError(
                f'PND-MACRO-EPOCH: Epoch {plan_epoch} authority is retired (minimum permitted Epoch is {min_ep})'
            )
    if plan_epoch == 2:
        from prism_core.plan import require_chip_release_epoch
        require_chip_release_epoch(2, raw_plan)
        if ledger_folder is not None:
            tr = personal.load_active_epoch_transition(ledger_folder, to_epoch=2, require_completed=True)
            parent_hg2_ballot_sha = str(tr['hg2_ballot_sha256'])
            if raw_plan['epoch_lineage']['parent_hg2_ballot_sha256'] != parent_hg2_ballot_sha:
                raise ValueError('Epoch 2 plan.epoch_lineage disagrees with committed Epoch transition record')
            if not personal.has_active_epoch_transition_vote(
                ledger_folder, owner, hg2_ballot_sha256=parent_hg2_ballot_sha,
            ):
                raise ValueError('Epoch 2 HG1 requires prior EpochTransition event in Personal ledger')
            if not approval.verify_prior_attestations_revoked(
                ledger_folder,
                retired_decision_sha256=tr.get('retired_decision_sha256'),
                retired_subject_sha256=tr.get('retired_subject_sha256'),
                prior_max_epoch=1,
            ):
                raise ValueError('PND-MACRO-EPOCH: prior Epoch 1 Worker attestations are not fully revoked')
            if epoch_handoff is None:
                epoch_handoff = dict(tr['handoff'])
            elif digest(epoch_handoff) != digest(tr['handoff']):
                raise ValueError('provided epoch_handoff.json disagrees with committed Epoch transition record')
        prior_commit = raw_plan['epoch_lineage']['prior_frozen_commit']
        prior_frozen_files = Revision.at(root, prior_commit).read_head()
        from .epoch_transition import resolve_prior_closure_files
        prior_files = resolve_prior_closure_files(root, epoch_handoff, prior_frozen_files)
        if prior_files is not None and 'governance/dag.yaml' in prior_files:
            prior_dag_nodes = compile_dag(parse_dag(prior_files['governance/dag.yaml']))
        current_dag_nodes = nodes
    elif plan_epoch > 2:
        from prism_core.plan import require_chip_release_epoch
        require_chip_release_epoch(plan_epoch, raw_plan)
    if approving and 'design_contract' not in raw_plan:
        raise ValueError('HG1 freeze requires governance/plan.json design_contract; run preparation before approval')
    if 'design_contract' in raw_plan:
        from prism_core.design_contract import confirm_assumptions, verify_g1
        from prism_core.assumptions import ASSUMPTIONS_PATH, validate_assumptions
        import yaml
        physical = yaml.safe_load(files[ASSUMPTIONS_PATH]) if ASSUMPTIONS_PATH in files else None
        if physical is not None:
            validate_assumptions(physical, epoch=raw_plan['epoch'], valid_works=set(raw_plan['atomic_gates']),
                                 valid_nodes={n.id for n in nodes})
        confirm_assumptions(raw_plan, physical)
        from .verification_release import anchor
        anchor(raw_plan, owner['repo_id'])
        verify_g1(raw_plan, meas)
        from hashlib import sha256
        for row in meas['observed_controls']:
            for key in ('input', 'command'):
                if row[key] not in files or row[key + '_sha256'] != sha256(files[row[key]]).hexdigest():
                    raise ValueError('G1 execution does not match frozen inputs')
        tc = oracle_runner.resolve_oracle_toolchain_env(files)
        if (not tc or not tc.get('provenance')
                or any(r.get('toolchain_sha256') != digest(tc['provenance']) for r in meas['observed_controls'])
                or digest(tc['provenance']) != digest(l1.get('toolchain_provenance'))
                or l1.get('oracle_cmd') != raw_plan['design_contract'].get('qualification_cmd', 'verify/run_l1.py')
                or digest(hg1_manifest.get('g1_measurement')) != digest(meas)
                or ralplan['iterations'][-1]['walking_skeleton_evidence']['l1_measurement_sha256'] != digest(meas)
                or digest(hg1_manifest.get('design_contract')) != digest(raw_plan['design_contract'])
                or hg1_manifest.get('design_contract_sha256') != digest(raw_plan['design_contract'])):
            raise ValueError('HG1 contract or G1 measurement changed')
    contract = parse_json(files['governance/contract.json'])
    models = None
    if 'prism.json' in files:
        p_doc = parse_json(files['prism.json'])
        if isinstance(p_doc, dict) and isinstance(p_doc.get('models'), dict):
            models = p_doc['models']

    # Mandatory prism-ralplan consensus & hg1_manifest cryptographic binding for HG1 approval/freeze.
    snap_sha = compute_pre_hg1_snapshot_sha256(files)
    if not isinstance(ralplan, dict) or ralplan.get('status') != 'REVIEW_COMPLETE':
        raise ValueError('HG1 approval requires a REVIEW_COMPLETE prism.ralplan/v2 record')
    if intent_path is not None and skip_interview:
        raise ValueError('--intent and --skip-interview are mutually exclusive')
    if intent_path is not None:
        intent_spec = load_json(intent_path)
        if intent_spec.get('interview_skipped') is True:
            raise ValueError('external intent_spec cannot set interview_skipped=true; pass explicit --skip-interview')
        if ralplan.get('interview_skipped') is True:
            raise ValueError('ralplan skipped prism-interview; human approver must explicitly pass --skip-interview to acknowledge')
        eff_skip = False
    elif skip_interview:
        fp_text = files['governance/floorplan.yaml'].decode('utf-8', errors='replace') if 'governance/floorplan.yaml' in files else ''
        intent_spec = synthesize_skipped_intent(
            project_name=root.name or 'prism-chip',
            contract=contract,
            budget=budget,
            floorplan_text=fp_text,
            plan=raw_plan,
        )
        eff_skip = True
    else:
        raise ValueError(
            'HG1 approval requires --intent <intent.json> or explicit human --skip-interview acknowledgment'
        )

    spec_traceability = (
        parse_json(files['governance/spec_traceability.json'])
        if 'governance/spec_traceability.json' in files
        else None
    )

    gate = evaluate_pre_hg1_gate(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=raw_plan,
        budget=budget,
        contract=contract,
        models=models,
        expected_snapshot_sha256=snap_sha,
        epoch_handoff=epoch_handoff,
        prior_files=prior_files,
        current_files=files if prior_files is not None else None,
        prior_dag_nodes=prior_dag_nodes,
        current_dag_nodes=current_dag_nodes,
        spec_traceability=spec_traceability,
        interview_skipped=eff_skip,
    )
    if gate['freeze_allowed'] is not True:
        raise ValueError(
            f'ralplan-check rejected HG1 freeze ({gate["overall_status"]}; '
            f'blockers={len(gate["hard_blockers"])}, pending={len(gate["pending_checks"])})'
        )

    from prism_core.review_plots import verify_freeze
    if isinstance(hg1_manifest, dict):
        verify_freeze(raw_plan, hg1_manifest)
    expected_review = manifest_review(gate)
    ralplan_sha = digest(ralplan)
    if (not isinstance(hg1_manifest, dict)
            or hg1_manifest.get('schema') != 'prism.hg1-manifest/v1'
            or hg1_manifest.get('commit_sha') != head
            or hg1_manifest.get('snapshot_sha256') != snap_sha
            or hg1_manifest.get('ralplan_sha256') != ralplan_sha
            or hg1_manifest.get('hg2_closure_items', []) != gate['hg2_closure_items']
            or any(canonical(hg1_manifest.get(key)) != canonical(value) for key, value in expected_review.items())
            or any((key in hg1_manifest) != (key in expected_review)
                   for key in ('review_acceptance_sha256', 'owner_assumption_count'))
            or hg1_manifest.get('freeze_allowed') is not True):
        raise ValueError('unbound, stale, or blocked hg1_manifest.json for target commit')
    if review_card is not None:
        review_card.update(expected_review, review_dissent=gate['review_dissent'])
        if gate.get('owner_assumptions'):
            review_card['owner_assumptions'] = gate['owner_assumptions']
    hg1_manifest_sha = digest(hg1_manifest)

    work = sorted(n.id for n in nodes if n.kind == 'Work')
    if not hg1.valid_work_scope(work):
        raise ValueError('invalid v1 HG1 work scope')
    raw_hex = plan_sha[:32]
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
            'gate_type': 'hg1_skeleton', 'epoch': int(raw_plan.get('epoch', 1)),
            **({'parent_hg2_ballot_sha256': parent_hg2_ballot_sha} if parent_hg2_ballot_sha else {}),
            'contract_sha256': digest(contract), 'plan_sha256': plan_sha,
            'oracle_tree_sha256': l1['oracle_tree_sha256'],
            'l1_measurement_sha256': l1['measurement_sha256'],
            'snapshot_sha256': snap_sha,
            'ralplan_sha256': ralplan_sha,
            'hg1_manifest_sha256': hg1_manifest_sha,
            'interview_skipped': eff_skip,
            'interview_skip_acknowledged': eff_skip,
            'recipe': meas['recipe'],
        },
        'fingerprint': owner['fingerprint'], 'pi_run_id': pi_run_id,
        'approver': owner['approver'], 'verdict': 'PASS', 'work': work, 'watchlist': [],
    }
    metrics = meas.get('metrics', {})
    summary = ', '.join(f'{k}={v}' for k, v in list(metrics.items())[:6])
    iv_tag = '⚠️ INTERVIEW SKIPPED (explicit human ack)' if eff_skip else 'interview=checked'
    context = f"v1 Generic L1 ({meas['recipe']}) blockers=0 · {iv_tag} · manifest={hg1_manifest_sha[:12]} · {summary}"
    return subject, l1, hg1_manifest_sha, context


def inspect_v1_subject(
    root: Path,
    repo_id,
    engine,
    revision,
    ci,
    l1_report_path: Path,
    *,
    ralplan_path: Path,
    hg1_manifest_path: Path,
    intent_path: Path | None = None,
    epoch_handoff_path: Path | None = None,
    skip_interview: bool = False,
    decision: str = 'Approve',
    method: str | None = None,
):
    """Read-only non-interactive inspection of a chip/v1 HG1 subject_sha256 and approval card (F-20)."""
    if decision not in ('Approve', 'Reject'):
        raise ValueError('expected Approve or Reject')
    root = root.resolve(strict=True)
    l1_report_path = l1_report_path.resolve(strict=True)
    ralplan_path = ralplan_path.resolve(strict=True)
    hg1_manifest_path = hg1_manifest_path.resolve(strict=True)
    eff_intent = intent_path.resolve(strict=True) if intent_path is not None else None
    eff_handoff = epoch_handoff_path.resolve(strict=True) if epoch_handoff_path is not None else None
    with personal.locked(root, repo_id, mode='chip') as (folder, owner):
        if method is not None:
            _require_method(owner, method)
        last, seen, phase = personal.history(folder, owner)
        prior = last['response']['signed'] if last else None
        review_card: dict = {}
        subject, _l1, manifest_sha, context = _v1_subject(
            owner, root, engine, revision, ci, l1_report_path,
            ralplan_path=ralplan_path, hg1_manifest_path=hg1_manifest_path,
            review_card=review_card,
            intent_path=eff_intent, epoch_handoff_path=eff_handoff,
            skip_interview=skip_interview, ledger_folder=folder, prior_vote=prior,
        )
        seq = prior['sequence'] + 1 if prior else 1
        sub_sha = digest(subject)
        ci_part = subject['ci']
        hg1_part = subject['hg1']
        card = {
            **review_card,
            'action': decision,
            'approver': subject['approver'],
            'sequence': seq,
            'subject_sha256': sub_sha,
            'fingerprint': subject['fingerprint'],
            'review': subject['verdict'],
            'work': subject['work'],
            'context': context,
            'interview_skipped': hg1_part['interview_skipped'],
            'ralplan_sha256': hg1_part['ralplan_sha256'],
            'hg1_manifest_sha256': manifest_sha,
            **{k: ci_part[k] for k in ('repository', 'repository_id', 'base_sha', 'merge_sha',
                                       'engine_sha', 'ci_sha')},
        }
        return {
            'status': 'inspect_ready',
            'approval_mode': hg1.MODES.get(owner['schema'], 'legacy'),
            'ledger_phase': phase,
            'already_approved': bool(prior and prior['decision'] == 'Approve'),
            'already_decided_on_head': ci_part['base_sha'] in seen,
            'subject_sha256': sub_sha,
            'subject': subject,
            'card': card,
            'context': context,
            'can_promote': False,
            'work_released': False,
            'can_tapeout': False,
        }


def _review_answer(card, answer):
    from prism_core.review_facts import acceptance_digest
    acceptance = acceptance_digest(card)
    if acceptance and answer.get('accept_review_dissent') != acceptance:
        raise ValueError('explicit acceptance of outstanding review dissent and owner assumptions is required')
    fields(answer, {'confirm', 'feedback'} | ({'accept_review_dissent'} if acceptance else set()), 'confirmation')


def _confirm_v1_impl(
    root: Path,
    repo_id,
    engine,
    revision,
    ci,
    l1_report_path: Path,
    decision,
    *,
    ralplan_path: Path,
    hg1_manifest_path: Path,
    intent_path: Path | None = None,
    epoch_handoff_path: Path | None = None,
    skip_interview: bool = False,
    prompt,
    authenticate,
    method: str,
):
    if decision not in ('Approve', 'Reject'):
        raise ValueError('expected Approve or Reject')
    root = root.resolve(strict=True)
    l1_report_path = l1_report_path.resolve(strict=True)
    ralplan_path = ralplan_path.resolve(strict=True)
    hg1_manifest_path = hg1_manifest_path.resolve(strict=True)
    eff_intent = intent_path.resolve(strict=True) if intent_path is not None else None
    eff_handoff = epoch_handoff_path.resolve(strict=True) if epoch_handoff_path is not None else None
    with personal.locked(root, repo_id, mode='chip') as (folder, owner):
        _require_method(owner, method)
        last, seen, _ = personal.history(folder, owner)
        prior = last['response']['signed'] if last else None
        if prior and prior['decision'] == 'Approve':
            raise ValueError('HG1 already approved')
        review_card: dict = {}
        subject, l1, manifest_sha, context = _v1_subject(
            owner, root, engine, revision, ci, l1_report_path,
            ralplan_path=ralplan_path, hg1_manifest_path=hg1_manifest_path,
            review_card=review_card,
            intent_path=eff_intent, epoch_handoff_path=eff_handoff,
            skip_interview=skip_interview, approving=decision == "Approve",
            ledger_folder=folder, prior_vote=prior,
        )
        if subject['ci']['base_sha'] in seen:
            raise ValueError('HG1 already decided on this base')
        seq = prior['sequence'] + 1 if prior else 1
        previous = digest(prior) if prior else None
        now = int(time())
        intent = challenge(subject, now, seq, previous)
        vote = {**intent, 'decision': decision, 'checkpoint_run_id': str(uuid4()),
                **(dict.fromkeys(REJECT_TAGS, '') if decision == 'Reject' else {})}
        proof = {'journal_sha256': manifest_sha, 'vote': vote}
    card = {**_card(vote, context), **review_card}
    answer = prompt(card)
    _review_answer(review_card | {'action': decision}, answer)
    if answer['confirm'] is not True:
        raise ValueError('cancelled')
    feedback = answer['feedback']
    fields(feedback, set(REJECT_TAGS) if decision == 'Reject' else set(), 'rejection fields')
    ballot = {**vote, **feedback}
    validate_decision(subject, ballot, personal.receipt_time(ballot['issued_at'], time),
                      sequence=seq, previous=previous)
    bundle = _authenticate(owner, ballot, card, proof, manifest_sha, authenticate)
    with personal.locked(root, repo_id, mode='chip') as (folder, current):
        _require_method(current, method)
        cur_last, _, _ = personal.history(folder, current)
        cur_prior = cur_last['response']['signed'] if cur_last else None
        cur_subject, _, _, _ = _v1_subject(
            current, root, engine, revision, ci, l1_report_path,
            ralplan_path=ralplan_path, hg1_manifest_path=hg1_manifest_path,
            intent_path=eff_intent, epoch_handoff_path=eff_handoff,
            skip_interview=skip_interview, approving=decision == "Approve",
            ledger_folder=folder, prior_vote=cur_prior,
        )
        if canonical(cur_subject) != canonical(subject):
            raise ValueError('HG1 changed during confirmation')
        now = personal.receipt_time(ballot['issued_at'], time)
        phase = personal.append(folder, current, bundle, now, proof)
    return _result('approved_pending_merge' if phase == 'pending' else 'rejected', subject, seq, method)


def confirm_v1_strict(
    root: Path,
    repo_id,
    engine,
    revision,
    ci,
    l1_report_path: Path,
    decision,
    *,
    ralplan_path: Path,
    hg1_manifest_path: Path,
    intent_path: Path | None = None,
    epoch_handoff_path: Path | None = None,
    skip_interview: bool = False,
    prompt,
    authenticate,
):
    """Strict YubiKey-only HG1 confirmation for v1 chip-agnostic Oracle repositories (ralplan mandatory)."""
    return _confirm_v1_impl(
        root, repo_id, engine, revision, ci, l1_report_path, decision,
        ralplan_path=ralplan_path, hg1_manifest_path=hg1_manifest_path,
        intent_path=intent_path, epoch_handoff_path=epoch_handoff_path,
        skip_interview=skip_interview,
        prompt=prompt, authenticate=authenticate, method=hg1.YUBIKEY,
    )


def confirm_v1_trustful(
    root: Path,
    repo_id,
    engine,
    revision,
    ci,
    l1_report_path: Path,
    decision,
    *,
    ralplan_path: Path,
    hg1_manifest_path: Path,
    intent_path: Path | None = None,
    epoch_handoff_path: Path | None = None,
    skip_interview: bool = False,
    prompt,
    authenticate,
):
    """Trustful local-key HG1 confirmation for v1 chip-agnostic repositories (ralplan mandatory)."""
    return _confirm_v1_impl(
        root, repo_id, engine, revision, ci, l1_report_path, decision,
        ralplan_path=ralplan_path, hg1_manifest_path=hg1_manifest_path,
        intent_path=intent_path, epoch_handoff_path=epoch_handoff_path,
        skip_interview=skip_interview,
        prompt=prompt, authenticate=authenticate, method=hg1.TRUSTFUL,
    )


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


def revoke(root: Path, repo_id, *, prompt, authenticate, method=hg1.YUBIKEY, mode='undine'):
    """Revocation remains possible after a merge or CI change. It needs no new PR or Pi vote."""
    root = root.resolve(strict=True)
    with personal.locked(root, repo_id, mode=mode) as (folder, owner):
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
    with personal.locked(root, repo_id, mode=mode) as (folder, current):
        latest, _, _ = personal.history(folder, current)
        if canonical(owner) != canonical(current) or canonical(latest) != canonical(last):
            raise ValueError('registration or last approval changed')
        now = personal.receipt_time(vote['issued_at'], time)
        validate_revocation(vote, prior, now)
        personal.append(folder, current, bundle, now, None)
        approval.invalidate_freeze_attestations(folder)
    return _result('revoked', prior['subject'], vote['sequence'], method)
