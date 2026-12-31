"""Pure HG1 decision kernel. The program and lifetime come from Lean, not from the chip."""
import re

from ._hg1_table import RULES, TTL
from .canonical import canonical, digest

RP = 'prism-hg1.invalid'
YUBIKEY = 'prism.personal-yubikey-owner/v3'
TRUSTFUL = 'prism.personal-trustful-owner/v2'
MODES = {YUBIKEY: 'strict', TRUSTFUL: 'trustful'}
BINDINGS = {YUBIKEY: 'prism.webauthn-hg1/v1', TRUSTFUL: 'prism.trustful-hg1/v1'}
_WORK_ID = re.compile(r'^W_[A-Za-z0-9_]+$')


def valid_work_scope(work):
    """Any non-empty list of distinct W_* work IDs declared by the approved plan."""
    return (isinstance(work, list) and bool(work) and len(set(work)) == len(work)
            and all(isinstance(w, str) and bool(_WORK_ID.fullmatch(w)) for w in work))


def credential(owner, binding):
    """After signature verification, require the registered method and identity as well."""
    schema = owner['schema']
    return (schema in MODES and binding.get('schema') == BINDINGS[schema]
            and binding.get('owner_sha256') == digest(owner))


def transition(phase, op, facts):
    rule = RULES.get((phase, op))
    if rule is None:
        return None
    target, checks = rule
    return target if all(facts.get(name) is True for name in checks.split()) else None


def require(phase, op, **facts):
    result = transition(phase, op, facts)
    if result is None:
        detail = ' (invalid Freeze binding)' if op == 'work' and facts.get('anchor') is False else ''
        raise ValueError('HG1 policy denied ' + op + detail)
    return result


def timely(issued, now):
    return type(issued) is int and type(now) is int and 0 < issued <= now <= issued + TTL


def ruling(owner, phase, last, row, *, sequence, seen, nonces):
    """Evaluate one authenticated record against its local predecessors."""
    vote = row['response']['signed']
    binding = row['response']['binding']
    prior = last['response']['signed'] if last else None
    proof = row['checkpoint']
    action = vote['decision']
    op = {'Approve': 'approve', 'Reject': 'reject', 'Revoke': 'revoke', 'EpochTransition': 'revoke'}[action]
    cred_ok = (
        owner['schema'] in MODES
        and binding.get('schema') == 'prism.hg2-epoch-transition/v1'
        and binding.get('owner_sha256') == digest(owner)
    ) if action == 'EpochTransition' else credential(owner, binding)
    bound = binding['owner_sha256'] == digest(owner)
    fresh_base = False
    if action in ('Revoke', 'EpochTransition'):
        bound = (bound and prior is not None and prior['decision'] == 'Approve'
                 and vote['repository_id'] == owner['repo_id'] and proof is None)
    else:
        subject = vote['subject']
        fresh_base = subject['ci']['base_sha'] not in seen
        bound = (bound and vote['subject_sha256'] == digest(subject) and subject['fingerprint'] == owner['fingerprint']
                 and subject['ci']['repository_id'] == owner['repo_id'] and subject['ci']['repository'] == owner['repo']
                 and subject['approver'] == owner['approver'] and valid_work_scope(subject.get('work')))
    return require(phase, op, credential=cred_ok,
                   bound=bound, foreground=proof is not None and binding['checkpoint_sha256'] == digest(proof),
                   timely=timely(vote['issued_at'], row['recorded_at']),
                   ordered=vote['sequence'] == sequence and vote['previous'] == (digest(prior) if prior else None),
                   unused=binding['nonce'] not in nonces, newBase=fresh_base)


def replay(owner, rows):
    """Reconstruct the phase from authenticated decisions at their original receipt times."""
    seen: set[str] = set()
    nonces: set[str] = set()
    phase, last = 'clear', None
    min_epoch = 1
    for index, row in enumerate(rows, 1):
        vote = row['response']['signed']
        phase = ruling(owner, phase, last, row, sequence=index, seen=seen, nonces=nonces)
        if vote['decision'] == 'EpochTransition':
            min_epoch = max(min_epoch, int(vote.get('to_epoch', 2)))
        elif vote['decision'] in ('Approve', 'Reject'):
            hg1_part = (vote.get('subject') or {}).get('hg1') or {}
            if (vote.get('subject') or {}).get('ci', {}).get('gate') == 'prism.v1-hg1/v1':
                ep = int(hg1_part.get('epoch', 1))
                if ep < min_epoch:
                    raise ValueError(f'cannot submit Epoch {ep} HG1 decision after EpochTransition to Epoch {min_epoch}')
        last = row
        nonces.add(row['response']['binding']['nonce'])
        if vote['decision'] not in ('Revoke', 'EpochTransition'):
            seen.add(vote['subject']['ci']['base_sha'])
    return phase


def authority(phase, owner, last, anchor, *, merged, activate, stored):
    """Caller supplies a verified chain and the independently observed merge or ancestor."""
    vote = last['response']['signed']
    subject = vote['subject']
    same = (anchor['repository_id'] == owner['repo_id'] and anchor['decision_sha256'] == digest(last)
            and anchor['subject_sha256'] == digest(subject) == vote['subject_sha256']
            and anchor['contract_sha256'] == subject['hg1']['contract_sha256']
            and subject['fingerprint'] == owner['fingerprint'] and anchor['merged_sha'] == merged)
    checks = dict(credential=credential(owner, last['response']['binding']),
                  same=same, scopeOK=valid_work_scope(subject.get('work')) and subject['work'] == anchor.get('work'))
    # Reconstruct the Freeze transition from the original live receipt and
    # independently verified merge. A file or phase label is never a grant.
    manual = bool(merged) and (not activate or stored is None)
    frozen = require(phase, 'freeze', **checks, manual=manual)
    if activate:
        return frozen
    return require(frozen, 'work', **checks, anchor=stored == canonical(anchor))
