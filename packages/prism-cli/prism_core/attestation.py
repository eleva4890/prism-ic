"""Deterministic CI subjects. Neither a digest nor an AI submission is an approval."""
import re

from .analysis import text
from .canonical import canonical, commit_sha, digest, fields, hex_digest
from .review import HG1
from .hg1 import YUBIKEY, credential, timely

UNDINE_GATE = 'prism.undine-hg1-ci/v1'


def l1_projection(facts, record, raw_data_sha256):
    """Compare independent jobs, not wall-clock headers or local paths. Bind every physical result."""
    from .l1 import validate_tags
    validate_tags(facts, 'facts')
    validate_tags(record, 'evidence')
    if (facts['gate_type'] != HG1 or facts['blockers'] or facts['evidence_sha256'] != digest(record)
            or facts['recipe'] != record['recipe'] or facts['raw_sha256'] != record['raw_sha256']
            or facts['run_id'] != record['run_id'] or facts['commit_sha'] != record['commit_sha']
            or facts['undine_lock_hash'] != record['env_sha256'] or record['netlist_match'] is not True
            or record['chip_budget'] is not None or record['can_promote'] is not False
            or any(facts[k] is not False for k in ('work_released', 'g1_frozen', 'can_promote', 'can_checkpoint'))):
        raise ValueError('blocked or unbound Undine L1 measurement')
    volatile = {'run_id', 'commit_sha', 'raw_sha256'}
    return digest({'schema': 'prism.l1-replay/v1', 'raw_data_sha256': hex_digest(raw_data_sha256, 'raw vectors'),
                   'facts': {k: v for k, v in facts.items() if k not in volatile | {'evidence_sha256'}},
                   'record': {k: v for k, v in record.items() if k not in volatile | {'build_sha256'}}})


def positive_id(value):
    if type(value) is not int or not 0 < value < 2**53:
        raise ValueError('expected positive integer identifier')
    return value


def ci_subject(result, *, repository, repository_id, pr, engine_sha, ci_sha, run_id, attempt, execution=None):
    """Identical projection on the external runner and the independent verifier."""
    from .dac_work import GATE as WORK_GATE, WORK
    native = result['schema'] in (UNDINE_GATE, WORK_GATE)
    work = result['schema'] == WORK_GATE
    if work:
        hex_digest(result.get('source_sha256'), 'Work Git observation')
    domain = 'undine' if native else 'mock'
    if (not isinstance(repository, str) or not repository or engine_sha == ci_sha
            or result['schema'] not in ('prism.mock-ci/v1', 'prism.mock-eco-ci/v1', 'prism.mock-hg1-ci/v1',
                                        'prism.mock-receipt-ci/v1', UNDINE_GATE, WORK_GATE)
            or (native and (result.get('engine_sha') != engine_sha or result['node'] != (WORK if work else HG1)))
            or (work and (result['work_result'] != 'Unverified' or result['level'] != 'schematic'
                          or result['can_merge'] is not False or result['can_tapeout'] is not False))
            or result['domain'] != domain or result['target'] != 'pull_request_merge'
            or result['result'] != 'Pass' or result['failures'] != [] or result['base_ci_sha'] != ci_sha
            or result['can_promote'] is not False or result['can_checkpoint'] is not False):
        raise ValueError('expected passing machine result at the pinned CI revision')
    refs = {k: commit_sha(result[k]) for k in ('base_sha', 'head_sha', 'merge_sha')}
    if len(set(refs.values())) != 3:
        raise ValueError('invalid PR subject')
    proof = {'execution_manifest_sha256': hex_digest(execution, 'CI execution')} if native else {}
    if native and not work and execution == result['manifest_sha256']:
        raise ValueError('CI must use its own measurement job')
    return {'schema': 'prism.ci-subject/v1', 'domain': domain, 'repository': repository, **proof,
            'repository_id': positive_id(repository_id), 'pr': positive_id(pr), **refs,
            'engine_sha': commit_sha(engine_sha), 'ci_sha': commit_sha(ci_sha),
            'run_id': positive_id(run_id), 'attempt': positive_id(attempt),
            'gate': result['schema'], 'node': result['node'], 'result_sha256': digest(result)}


REJECT_TAGS = ('Reject理由', '追加制約', '方針ヒント')


def rejection(feedback):
    values = {tag: text(feedback[tag], tag) for tag in REJECT_TAGS}
    if any('[' in line or ']' in line for line in values.values()):
        raise ValueError('unexpected nested Reject tags')
    return '\n'.join(f'[{tag}] {value}' for tag, value in values.items())


def hg1_dossier(result, subject, review, feedback=None):
    """Keep the external observation, reviewed material and optional draft feedback separate."""
    native = result['schema'] == UNDINE_GATE
    if (result['schema'] not in ('prism.mock-hg1-ci/v1', UNDINE_GATE) or subject['result_sha256'] != digest(result)
            or subject['domain'] != result['domain'] or review['domain'] != result['domain']
            or review['gate_type'] != HG1 or review['status'] != 'pending_external_ci'
            or review['facts_sha256'] != result['base_facts_sha256']
            or review['submission_sha256'] != result['submission_sha256']
            or review['facts']['commit_sha'] != subject['base_sha']):
        raise ValueError('HG1 submission is vetoed, stale or unbound')
    binding = {'gate_type': HG1, 'epoch': result['epoch'], 'ci_subject_sha256': digest(subject),
               'facts_sha256': result['base_facts_sha256'], 'submission_sha256': result['submission_sha256'],
               'contract_sha256': result['contract_sha256'], 'l1_trace_sha256': result['l1_trace_sha256']}
    if native:
        binding.update(request_sha256=result['request_sha256'], manifest_sha256=result['manifest_sha256'],
                       recipe=result['recipe'], environment_sha256=result['environment_sha256'])
    key = digest(binding)
    draft = None
    if feedback is not None:
        fields(feedback, {'subject_sha256', 'decision', *REJECT_TAGS}, 'HG1 feedback draft')
        if feedback['decision'] != 'Reject' or hex_digest(feedback['subject_sha256'], 'HG1 subject') != key:
            raise ValueError('only a Reject draft for this exact HG1 subject is supported')
        draft = {'status': 'draft_only', 'subject_sha256': key, 'replan': rejection(feedback)}
    return {'schema': 'prism.hg1-dossier/v1', 'domain': result['domain'], 'subject': binding, 'subject_sha256': key,
            'reviewer_verdict': review['audit']['verdict'], 'human_decision': None, 'feedback': draft,
            'can_checkpoint': False, 'can_freeze': False, 'can_promote': False,
            'blockers': (['personal_intake_required', 'signed_human_decision_required'] if native else
                         ['mock_domain', 'no_authenticated_reviewer', 'no_human_decision_provider'])}


def checkpoint_subject(observation, policy, facts):
    """The human signs the exact reviewed inputs, CI attempt and locally checked Pi archive."""
    ci, dossier = observation['subject'], observation['hg1']
    if 'release' in facts and any(facts['release'][k] != policy[k] for k in ('repo', 'repo_id')):
        raise ValueError('different HG1 release repository')
    if (observation['status'] != 'matched' or ci['gate'] != UNDINE_GATE or ci['domain'] != 'undine'
            or ci['repository_id'] != policy['repo_id'] or ci['repository'] != policy['repo']
            or ci['pr'] != policy['pr'] or digest(ci) != dossier['subject']['ci_subject_sha256']
            or any(policy[k] != ci[k] for k in ('base_sha', 'head_sha', 'merge_sha', 'engine_sha', 'ci_sha'))
            or dossier['subject']['facts_sha256'] != digest(facts) or facts['blockers']
            or dossier['reviewer_verdict'] not in ('PASS', 'WARN') or facts['epoch'] != 1
            or set(facts['official_blockers']) - {'external_ci_unavailable', 'human_decision_missing',
                                                  'physical_signoff_missing', 'ttsky26e_already_taped_out'}):
        raise ValueError('ineligible HG1 checkpoint or different CI subject')
    extra = {'plan_sha256': facts['plan_sha256']} if 'plan_sha256' in facts else {}
    return {'schema': 'prism.personal-hg1-subject/v1', 'domain': 'undine', 'ci': ci, 'hg1': dossier['subject'],
            'profile_sha256': digest(policy), 'fingerprint': policy['fingerprint'],
            'pi_run_id': policy['pi_run_id'],
            'pi_manifest_sha256': policy['pi_manifest_sha256'], 'approver': policy['approver'],
            'verdict': dossier['reviewer_verdict'], 'work': sorted(facts['budget']['allocations']),
            'watchlist': facts['watchlist'], **extra,
            'measurements': {k: facts[k] for k in ('min_step_uv', 'max_error_uv', 'max_drift_uv',
                             'max_static_na', 'path_abs_peak_na', 'supply_abs_peak_na') if k in facts}}


PERSONAL = 'prism.personal-hg1/v1'
RUN_ID = re.compile(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}')


def challenge(subject, now, sequence, previous):
    return {'schema': PERSONAL, 'issued_at': now, 'approver': subject['approver'], 'subject': subject,
            'subject_sha256': digest(subject), 'sequence': positive_id(sequence), 'previous': previous}


def _validate_vote(subject, decision, now, sequence, previous):
    if not isinstance(decision, dict) or not decision:
        raise ValueError('expected a signed Personal HG1 object')
    issued = decision.get('issued_at')
    run = decision.get('checkpoint_run_id')
    reject = decision.get('decision') == 'Reject'
    base = challenge(subject, issued, sequence, previous)
    fields(decision, {*base, 'decision', 'checkpoint_run_id'} | (set(REJECT_TAGS) if reject else set()),
           'Personal HG1 decision')
    if (subject.get('schema') != 'prism.personal-hg1-subject/v1'
            or canonical({k: decision[k] for k in base}) != canonical(base)
            or decision['decision'] not in ('Approve', 'Reject')
            or not isinstance(run, str) or not RUN_ID.fullmatch(run) or run == subject['pi_run_id']):
        raise ValueError('mismatched Personal HG1 decision')
    if type(issued) is not int or type(now) is not int or not 0 < issued <= now:
        raise ValueError('invalid or future Personal HG1 issue time')
    if not timely(issued, now):
        raise ValueError('stale Personal HG1 decision')
    return reject


def validate_checkpoint(subject, vote, now, *, sequence, previous):
    """Pi records the choice. Only the human confirmation UI may supply rejection reasons."""
    if _validate_vote(subject, vote, now, sequence, previous) and any(vote[k] != '' for k in REJECT_TAGS):
        raise ValueError('expected empty Pi rejection fields')


def validate_decision(subject, decision, now, *, sequence, previous):
    """For stored votes, now is the original receipt time. A Freeze has no 24-hour expiry."""
    reject = _validate_vote(subject, decision, now, sequence, previous)
    return rejection(decision) if reject else None


def validate_revocation(decision, prior, now):
    """A revocation can only close the immediately preceding approval."""
    fields(decision, {'schema', 'decision', 'issued_at', 'sequence', 'previous', 'repository_id'}, 'revocation')
    issued = decision['issued_at']
    if (prior is None or prior['decision'] != 'Approve' or decision['decision'] != 'Revoke'
            or decision['schema'] != PERSONAL or decision['previous'] != digest(prior)
            or positive_id(decision['sequence']) != prior['sequence'] + 1
            or positive_id(decision['repository_id']) != prior['subject']['ci']['repository_id']
            or type(issued) is not int or not prior['issued_at'] <= issued <= now):
        raise ValueError('invalid Personal revocation')


def validate_epoch_transition_vote(decision, prior, now):
    """An EpochTransition retires a prior Epoch approval using a signed HG2 NextEpoch ballot.

    Kept distinct from Revoke so planned generational turnover is never conflated with approval cancellation.
    """
    fields(
        decision,
        {
            'schema', 'decision', 'issued_at', 'sequence', 'previous', 'repository_id',
            'from_epoch', 'to_epoch', 'hg2_sequence', 'hg2_ballot_sha256', 'retired_freeze_sha256',
        },
        'epoch transition',
    )
    issued = decision['issued_at']
    prior_epoch = int((prior.get('subject', {}).get('hg1') or {}).get('epoch', 1)) if isinstance(prior, dict) else 0
    if (prior is None or prior['decision'] != 'Approve' or decision['decision'] != 'EpochTransition'
            or decision['schema'] != PERSONAL or decision['previous'] != digest(prior)
            or positive_id(decision['sequence']) != prior['sequence'] + 1
            or positive_id(decision['repository_id']) != prior['subject']['ci']['repository_id']
            or type(decision['from_epoch']) is not int or type(decision['to_epoch']) is not int
            or decision['from_epoch'] != prior_epoch or decision['from_epoch'] != 1 or decision['to_epoch'] != 2
            or positive_id(decision['hg2_sequence']) < 1
            or type(issued) is not int or not prior['issued_at'] <= issued <= now):
        raise ValueError('invalid Personal EpochTransition record')
    hex_digest(decision['hg2_ballot_sha256'], 'hg2_ballot_sha256')
    hex_digest(decision['retired_freeze_sha256'], 'retired_freeze_sha256')


def webauthn_challenge(owner, vote, binding):
    if owner['schema'] != YUBIKEY:
        raise ValueError('Strict YubiKey registration required')
    return signature_challenge(owner, vote, binding)


def signature_challenge(owner, vote, binding):
    """The credential signs one purpose, one ledger position and the complete human answer."""
    fields(binding, {'schema', 'owner_sha256', 'nonce', 'checkpoint_sha256', 'brief_sha256',
                     'display_sha256'}, 'HG1 signature binding')
    if not credential(owner, binding):
        raise ValueError('different HG1 registration or signing mode')
    hex_digest(binding['nonce'], 'HG1 nonce')
    hex_digest(binding['display_sha256'], 'confirmation card')
    if vote['decision'] == 'Revoke':
        if binding['checkpoint_sha256'] is not None or binding['brief_sha256'] is not None:
            raise ValueError('unexpected checkpoint for revocation')
    else:
        hex_digest(binding['checkpoint_sha256'], 'original checkpoint')
        hex_digest(binding['brief_sha256'], 'review brief')
    return bytes.fromhex(digest({'binding': binding, 'signed': vote}))
