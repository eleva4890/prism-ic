"""Epoch evidence projection and item-level EDV policy. Never authorize a transition."""
from .analysis import DELTA, MAX_DELTAS, MAX_TTL, OPERATIONS, VETO_TESTS, VOTE, text
from .atomic import BUDGET
from .canonical import digest, fields
from .dag import name


def scope_key(snapshot, state, floorplan):
    return digest({'environment': snapshot['undine_lock_hash'], 'recipe': snapshot['recipe_sha256'],
                   'contracts': state['inputs'], 'floorplan': floorplan})


def ratio_of(estimate, measured):
    if (type(estimate) is not int or type(measured) is not int or
            not 0 < estimate < 2**53 or not 0 <= measured < 2**53):
        raise ValueError('expected a positive baseline and known nonnegative measurement')
    return {'numerator': measured, 'denominator': estimate}


def extract(facts):
    """Only full, currently Valid evidence is eligible, even on a partial early pivot."""
    calibration, candidates = {}, {}
    for key, item in facts['evidence'].items():
        estimate = facts['estimates'][key]
        calibration[key] = {m: ratio_of(estimate[m], item['measured'][m]) if estimate[m] else None for m in BUDGET}
        candidates[key] = {k: item[k] for k in ('receipt_sha256', 'commit_sha', 'design_sha256', 'scope_sha256')}
    baseline = None
    if facts['measured_closure']:
        baseline = {k: row['used_ceil'] for k, row in facts['budget']['forecast'].items()}
    return {'schema': 'prism.knowledge/v1', 'domain': 'mock', 'epoch': facts['epoch'],
            'commit_sha': facts['commit_sha'], 'undine_lock_hash': facts['undine_lock_hash'],
            'recipe_sha256': facts['recipe_sha256'], 'can_promote': False,
            'calibration': calibration,
            # Successful measurements cannot prove an impossible region. No approved TB changes in Mock.
            'compiled_guards': {'proven_infeasibilities': [], 'promoted_assertions': []},
            'archive': {'champion': None, 'stepping_stones': [], 'carry_over_candidates': candidates,
                        'mock_baseline': baseline}, 'deltas': []}


def _delta(item, candidates):
    fields(item, DELTA['required'], 'Delta')
    name(item['id'])
    key = name(item['scope'])
    if key not in candidates or item['valid_while'] != candidates[key]['scope_sha256']:
        raise ValueError('Delta outside measured scope')
    if item['evidence_refs'] != [candidates[key]['receipt_sha256']]:
        raise ValueError('Delta must reference the measured receipt for its scope')
    if item['op'] not in OPERATIONS or (item['op'] == 'ADD') != (item['target'] is None):
        raise ValueError('invalid Delta operation or target')
    if item['target'] is not None:
        name(item['target'])
    if type(item['ttl_epochs']) is not int or not 1 <= item['ttl_epochs'] <= MAX_TTL:
        raise ValueError('invalid Delta TTL')
    text(item['action'], 'action')


def action_key(delta):
    """Use one identity for current conflicts and retirement, preserving the signed wording."""
    return ' '.join(delta['action'].casefold().split())


def adjudicate(packet, edv, active):
    """Require exactly one independent, four-criterion ballot per ID. No content edits by reviewers."""
    fields(edv, {'proposal', 'review'}, 'EDV')
    fields(edv['proposal'], {'deltas'}, 'EDV proposal')
    fields(edv['review'], {'votes'}, 'EDV review')
    items, votes = edv['proposal']['deltas'], edv['review']['votes']
    if not isinstance(items, list) or not isinstance(votes, list) or len(votes) != len(items) or len(items) > MAX_DELTAS:
        raise ValueError('incomplete or oversized EDV ballots')
    ballots = {}
    for vote in votes:
        fields(vote, VOTE['required'], 'EDV ballot')
        key = name(vote['id'])
        if key in ballots or any(type(vote[k]) is not bool for k in VETO_TESTS):
            raise ValueError('invalid or duplicate EDV ballot')
        text(vote['reason'], 'reason')
        ballots[key] = vote
    previous = {d['id']: d for d in active}
    # Keep the pre-ballot set immutable. A replacement may repeat only its own action.
    actions = {d['id']: action_key(d) for d in active}
    accepted, rejected = [], []
    targets: set[str] = set()
    for item in items:
        _delta(item, packet['archive']['carry_over_candidates'])
        key, target = item['id'], item['target']
        if key in previous or key not in ballots:
            raise ValueError('reused Delta ID or missing vote')
        vote = ballots.pop(key)
        if target is not None:
            if target not in previous or previous[target]['scope'] != item['scope'] or target in targets:
                raise ValueError('invalid or conflicting Delta target')
            targets.add(target)
        veto = [k for k in VETO_TESTS if vote[k]]
        action = action_key(item)
        if any(other != target and value == action for other, value in actions.items()) and 'duplicate_or_conflict' not in veto:
            veto.append('duplicate_or_conflict')
        if veto:
            rejected.append({'id': key, 'veto': veto})
        else:
            accepted.append(item)
            actions[key] = action
    resolved = {**packet, 'deltas': accepted}
    kept = {d['id'] for d in accepted}
    envelope = {'packet': resolved, 'votes': [v for v in votes if v['id'] in kept]}
    return {**envelope, 'sha256': digest(envelope)}, rejected


def calibrate(estimate, ratio):
    fields(ratio, ('numerator', 'denominator'), 'calibration ratio')
    n, d = ratio['numerator'], ratio['denominator']
    ratio_of(d, n)
    ratio_of(estimate, n)
    result = (estimate*n + d - 1) // d
    if result >= 2**53:
        raise ValueError('calibrated estimate is out of range')
    return result


def advance(active, expired, deltas, number, retire=()):
    """Apply an adjudicated batch, including supersession and TTL, to a private replay state."""
    # A later return to an old scope must not revive a previously expired lesson.
    for key in retire:
        if key in active:
            expired.append(key)
            del active[key]
    for delta in deltas:
        key, target = delta['id'], delta['target']
        if key in active or key in expired:
            raise ValueError('duplicate historical Delta ID')
        if target is not None:
            if target not in active or active[target]['scope'] != delta['scope']:
                raise ValueError('unknown historical Delta target')
            del active[target]
            expired.append(target)
        if delta['op'] != 'EXPIRE':
            active[key] = {**delta, 'expires_after': number + delta['ttl_epochs']}
        else:
            expired.append(key)
    for key, delta in list(active.items()):
        if delta['expires_after'] <= number:
            expired.append(key)
            del active[key]


def compile_history(snapshot, states, plan, packets, floorplan, *, expirations):
    """Compile a preview only. Never write back a forecast, grant carry-over or modify a TB."""
    epoch = snapshot['epoch']
    estimates = {k: dict(v) for k, v in plan['estimates'].items()}
    active: dict[str, dict] = {}
    expired: list[str] = []
    carry = []
    applied = {}
    baseline = None
    # The runtime only supplies packets regenerated from earlier Git snapshots and re-adjudicated.
    if len(packets) != epoch - 1 or len(expirations) != len(packets):
        raise ValueError('incomplete Epoch history')
    for number, p in enumerate(packets, 1):
        if p['epoch'] != number or p['domain'] != 'mock':
            raise ValueError('incompatible knowledge')
        if number == epoch - 1:
            for key, ref in p['archive']['carry_over_candidates'].items():
                if key not in estimates or scope_key(snapshot, states[key], floorplan) != ref['scope_sha256']:
                    continue
                carry.append(key)
                applied[key] = p['calibration'][key]
                for metric, ratio in applied[key].items():
                    if ratio is not None and estimates[key][metric]:
                        estimates[key][metric] = calibrate(estimates[key][metric], ratio)
            if set(carry) == set(estimates):
                baseline = p['archive']['mock_baseline']
        advance(active, expired, p['deltas'], number, expirations[number - 1])
    for key, delta in list(active.items()):
        work = delta['scope']
        if work not in estimates or delta['valid_while'] != scope_key(snapshot, states[work], floorplan):
            expired.append(key)
            del active[key]
    return {'estimates': estimates, 'applied_calibration': applied,
            'carry_over_candidates': sorted(carry), 'active_deltas': list(active.values()),
            'expired': expired, 'mock_baseline': baseline, 'proven_infeasibilities': [], 'promoted_assertions': []}


def extract_compiled_guards(graph, *, scope_digests=None):
    """Distill verified falsifications and hard blockers from Evidence Graph G into Macro Loop guard candidates.

    Never auto-mutates frozen testbenches; produces canonical candidates for EDV / next-Epoch HG1 review.
    """
    from .evidence_graph import verify_graph
    graph_sha = verify_graph(graph)
    scopes = scope_digests or {}
    infeasibilities = []
    assertions = []
    for tr in graph['tables']['trials']:
        if tr['result'] == 'Fail' and not tr['is_current']:
            infeasibilities.append({
                'trial_id': tr['trial_id'],
                'scope': tr['work'],
                'dut_sha256': tr['dut_sha256'],
                'failure_summary': tr['summary'],
                'scope_sha256': scopes.get(tr['work'], ''),
                'source_graph_sha256': graph_sha,
            })
    for n in graph['nodes']:
        if n['kind'] == 'Risk' and n['attrs'].get('risk_class') in ('HARD_BLOCKER', 'PENDING_CHECK'):
            assertions.append({
                'id': str(n['attrs'].get('code') or n['id']),
                'scope': n['scope'],
                'risk_class': n['attrs']['risk_class'],
                'assertion': n['summary'],
                'resolution': str(n['attrs'].get('resolution') or ''),
                'source_graph_sha256': graph_sha,
            })
    return {
        'proven_infeasibilities': infeasibilities,
        'promoted_assertions': assertions,
    }


def extract_bayesian_priors(graph, *, corner_observations=None, scope_digests=None):
    """Extract conjugate Bayesian priors and killer-corner schedules for Macro Loop Epoch N -> N+1."""
    from .bayesian_loop import distill_bayesian_priors
    from .evidence_graph import verify_graph
    graph_sha = verify_graph(graph)
    priors = distill_bayesian_priors(
        graph,
        corner_observations=corner_observations,
        scope_digests=scope_digests,
    )
    return {**priors, 'source_graph_sha256': graph_sha}
