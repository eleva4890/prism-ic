"""Exact multi-Work budgets, proposals, and conditional revalidation. No persistent grants."""
from . import budget
from .canonical import canonical, digest, fields, hex_digest


def validate(plan):
    fields(plan, ('rules', 'total', 'reserve', 'allocations', 'modes', 'pairs', 'history'), 'system plan')
    rules, allocations = plan['rules'], plan['allocations']
    if not rules or len(allocations) < 2 or not plan['modes']:
        raise ValueError('empty budget inventory')
    if ('@reserve' in allocations or len(allocations) > 128 or
            any(rule != 'Sum' for rule in rules.values())):
        raise ValueError('expected independent inventory and conservative sums')
    for vec in (plan['total'], plan['reserve'], *allocations.values()):
        fields(vec, rules, 'system vector')
        for metric, v in vec.items():
            budget.combine(rules[metric], [v], plan['total'][metric])
    for key, mode in plan['modes'].items():
        fields(mode, ('active', 'peak_na'), 'current mode')
        if (not key or not isinstance(mode['active'], list) or not mode['active']
                or len(set(mode['active'])) != len(mode['active']) or not set(mode['active']) <= allocations.keys()
                or type(mode['peak_na']) is not int or not 0 < mode['peak_na'] <= plan['total']['peak_na']):
            raise ValueError('invalid operating mode')
    if not any(set(m['active']) == set(allocations) for m in plan['modes'].values()):
        raise ValueError('missing concurrent mode')
    for pair in [*plan['pairs'], *plan['history']]:
        if (not isinstance(pair, list) or len(pair) != 2 or len(set(pair)) != 2
                or not set(pair) <= allocations.keys() or pair not in plan['pairs']):
            raise ValueError('unapproved transfer pair')
    if any(uses(plan, pair) > budget.PAIR_LIMIT for pair in plan['pairs']):
        raise ValueError('pair limit exceeded')
    if any(row['over'] for row in totals(plan, allocations).values()):
        raise ValueError('overallocated system')
    canonical(plan)


def uses(plan, pair):
    return sum(set(row) == set(pair) for row in plan['history'])


def totals(plan, vectors):
    return {m: budget.combine(rule, [plan['reserve'][m], *(v[m] for v in vectors.values())], plan['total'][m])
            for m, rule in plan['rules'].items()}


def audit(plan, measured):
    """Idle blocks still draw static current. Never replace missing evidence with an allocation."""
    validate(plan)
    fields(measured, plan['allocations'], 'measured inventory')
    deficits = {}
    for w, v in measured.items():
        caps = plan['allocations'][w]
        fields(v, caps, 'measured quantities')
        if v['peak_na'] < v['static_na']:
            raise ValueError('inconsistent peak')
        deficits[w] = {m: v[m]-caps[m] for m in caps if v[m] > caps[m]}
    modes = {k: budget.combine('Sum', [plan['reserve']['peak_na'], *(
        v['peak_na' if w in mode['active'] else 'static_na'] for w, v in measured.items())], mode['peak_na'])
        for k, mode in plan['modes'].items()}
    summed = totals(plan, measured)
    return {'modes': modes, 'total': summed, 'deficits': deficits,
            'balanced': not any(deficits.values()) and not any(v['over'] for v in (*modes.values(), *summed.values()))}


def propose(plan, measured, evidence, receiver, donor):
    """Produce a review brief or a conservation-preserving candidate. Neither mutates the plan."""
    report = audit(plan, measured)
    fields(evidence, measured, 'evidence inventory')
    for pin in evidence.values():
        hex_digest(pin, 'measurement')
    pair = [donor, receiver]
    if donor not in measured or receiver not in measured or donor == receiver or not report['deficits'][receiver]:
        raise ValueError('expected a measured deficit and distinct donor')
    requested = {m: max(q, measured[receiver][m]) for m, q in plan['allocations'][receiver].items()}
    proposed = {**plan['allocations'], receiver: requested}
    result = {'base': digest([plan, evidence]), 'pair': pair, 'demand': requested,
              'deficit': report['deficits'][receiver], 'measurements': evidence, 'audit': report,
              'alternatives': ['reduce_demand', 'reallocate_after_review'], 'requires_hg1': True}
    if any(v['over'] for v in (*report['total'].values(), *report['modes'].values())):
        return {**result, 'level': 3, 'reason': 'system_or_mode_limit'}
    if (pair not in plan['pairs'] or uses(plan, pair) >= budget.PAIR_LIMIT
            or any(d for w, d in report['deficits'].items() if w != receiver)):
        return {**result, 'level': 2, 'reason': 'outside_authorized_pair_or_limit'}
    # Reserve is an immutable additional consumer. Never donate its allowance.
    caps = budget.donor_caps({**proposed, '@reserve': plan['reserve']}, plan['total'], donor,
                             measured[donor], plan['rules'])
    if caps is None:
        return {**result, 'level': 2, 'reason': 'insufficient_slack'}
    proposed[donor] = caps
    updated = {**plan, 'allocations': proposed, 'history': [*plan['history'], pair]}
    validate(updated)
    changed = sorted(w for w in measured if proposed[w] != plan['allocations'][w])
    return {**result, 'level': 1, 'reason': 'within_frozen_limits', 'requires_hg1': False,
            'candidate': updated, 'invalidate': changed}


def apply_allowed(level_one, exhausted, current, pair_equal, balanced, veto):
    """Decision kernel shared with the bounded ECO proof. Unknown is never affirmative."""
    return veto is False and all(value is True for value in (level_one, exhausted, current, pair_equal, balanced))


def finalize(plan, before, proposal, fresh, *, veto, exhausted):
    """Rebuild the proposal from current facts. The runtime must CAS this entire result."""
    if proposal.get('level') != 1:
        raise ValueError('HG1 review required')
    donor, receiver = proposal['pair']
    fields(before, plan['allocations'], 'current inventory')
    current = propose(plan, {w: row['budget'] for w, row in before.items()},
                      {w: row['digest'] for w, row in before.items()}, receiver, donor)
    fields(fresh, (donor, receiver), 'remeasured pair')
    equal = all(canonical(row) == canonical(before[w]) for w, row in fresh.items())
    if not apply_allowed(current['level'] == 1, exhausted, canonical(current) == canonical(proposal), equal,
                         current['level'] == 1 and audit(current['candidate'], {
                             w: row['budget'] for w, row in {**before, **fresh}.items()})['balanced'], veto):
        raise ValueError('stale, incomplete, vetoed or unbalanced ECO')
    return current['candidate']
