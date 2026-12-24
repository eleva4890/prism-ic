"""Stateless audit and exact, single-pair redistribution. No approval or external writes."""
from collections import Counter
from math import isqrt

from .analysis import TEXT, choice, obj
from .atomic import BUDGET, SUM_METRICS, assess
from .canonical import canonical, digest, fields

CHECK = 'A_budget_check'
PAIR_LIMIT = 2
RULES = {m: 'Sum' if m in SUM_METRICS else 'RSS' for m in BUDGET}


def _vector(values, *, estimate=False):
    fields(values, BUDGET, 'budget vector')
    for metric, value in values.items():
        minimum = 0 if estimate and metric != 'area_um2' else 1
        if type(value) is not int or not minimum <= value < 2**53:
            raise ValueError(f'invalid budget quantity: {metric}')


def contract_ports(plan, nodes, epoch):
    """Project the only allocation source to a port per Work and one chip limit."""
    fields(plan, {'schema', 'epoch', 'rules', 'total', 'allocations', 'estimates',
                  'max_eco_per_pair', 'eco_history'}, 'budget.yaml')
    if (plan['schema'] != 'prism.budget/v1' or type(plan['epoch']) is not int or plan['epoch'] != epoch
            or plan['rules'] != RULES or type(plan['max_eco_per_pair']) is not int
            or plan['max_eco_per_pair'] != PAIR_LIMIT or not isinstance(plan['eco_history'], list)):
        raise ValueError('unsupported budget schema, epoch, rules or ECO policy')
    work = {n.id for n in nodes if n.kind == 'Work'}
    by_id = {n.id: n for n in nodes}
    if (not work or 'total' in work or 'C_budget' not in by_id or by_id['C_budget'].kind != 'Contract'
            or set(by_id['C_budget'].ports) != work | {'total'}):
        raise ValueError('C_budget must expose one port per Work plus total')
    check = by_id.get(CHECK)
    required = {(k, 'budget') for k in work} | {('C_budget', 'total')}
    if not check or check.kind != 'Check' or check.ports or check.unlocks or set(check.binds) != required:
        raise ValueError('A_budget_check requires all Work budgets and C_budget.total')
    fields(plan['allocations'], work, 'allocations')
    fields(plan['estimates'], work, 'estimates')
    _vector(plan['total'])
    for key in sorted(work):
        node = by_id[key]
        links = [port for src, port in node.binds if src == 'C_budget']
        if links != [key] or not node.write_scope or node.ports != ('budget',):
            raise ValueError(f'invalid budget binding or scope: {key}')
        _vector(plan['allocations'][key])
        _vector(plan['estimates'][key], estimate=True)
    for pair in plan['eco_history']:
        if (not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]
                or not all(isinstance(k, str) and k in work for k in pair)):
            raise ValueError('expected distinct Work pairs in eco_history')
    return {**plan['allocations'], 'total': plan['total']}


def aggregate(metric, values, limit):
    return combine(RULES[metric], values, limit)


def combine(rule, values, limit):
    """Exact integer conservation shared by the pinned profiles; round only for display."""
    values = tuple(values)
    if rule not in ('Sum', 'RSS') or any(type(x) is not int or not 0 <= x < 2**53 for x in (*values, limit)):
        raise ValueError('invalid budget rule or nonnegative quantity')
    if rule == 'RSS':
        squares = sum(v * v for v in values)
        floor = isqrt(squares)
        used = floor + int(floor * floor != squares)
        # Decimal strings preserve exact squares even beyond the JSON safe integer range.
        extra = {'sum_squares': str(squares), 'remaining_squared': str(limit * limit - squares)}
        over = squares > limit * limit
    else:
        used = sum(values)
        extra = {}
        over = used > limit
    if used >= 2**53:
        raise ValueError('aggregate outside JSON safe integer range')
    return {'used_ceil': used, 'remaining_floor': limit - used, 'over': over, **extra}


def _totals(vectors, caps):
    return {m: aggregate(m, (v[m] for v in vectors.values()), caps[m]) for m in BUDGET}


def _fits(vectors, caps):
    return not any(row['over'] for row in _totals(vectors, caps).values())


def _transfer(proposed, caps, donor, measured):
    return donor_caps(proposed, caps, donor, measured, RULES)


def donor_caps(proposed, caps, donor, measured, rules):
    """Use free capacity first. Leave the largest integral allocation possible with the donor."""
    fields(rules, caps, 'aggregation rules')
    if donor not in proposed:
        raise ValueError('missing donor')
    for vector in (*proposed.values(), measured):
        fields(vector, caps, 'transfer vector')
        for axis, value in vector.items():
            combine(rules[axis], (value,), caps[axis])
    rest = {m: combine(rules[m], (v[m] for k, v in proposed.items() if k != donor), caps[m]) for m in caps}
    remaining = {}
    for metric, row in rest.items():
        if row['over']:
            return None
        available = (isqrt(int(row['remaining_squared'])) if rules[metric] == 'RSS'
                     else row['remaining_floor'])
        remaining[metric] = min(proposed[donor][metric], available)
        if remaining[metric] < measured[metric]:
            return None
    return remaining


def _pair_usage(plan):
    counts = Counter(tuple(sorted(pair)) for pair in plan['eco_history'])
    violations = [f'pair_limit_exceeded:{a}:{b}' for (a, b), count in sorted(counts.items()) if count > PAIR_LIMIT]
    return counts, violations


def _eco(plan, blocks, key, demand, pair_counts):
    """Screen one receiver at a time; this is not a joint transfer plan."""
    caps = plan['total']
    requested = {m: max(plan['allocations'][key][m], demand[m]) for m in BUDGET}
    proposed = {**plan['allocations'], key: requested}
    result = {'receiver': key, 'deficit': {m: requested[m] - plan['allocations'][key][m] for m in BUDGET},
              'possible_donors': [], 'pair_limit_reached': [], 'human_review_required': True}
    if any(v > caps[m] for m, v in demand.items()):
        result['route'] = 'system_review'
    elif _fits(proposed, caps):
        result['route'] = 'unallocated_capacity'
        result['human_review_required'] = False
    else:
        for donor, block in blocks.items():
            if donor == key or block['status'] != 'Valid' or block['measured'] is None or not block['unlocked']:
                continue
            if _transfer(proposed, caps, donor, block['measured']) is not None:
                count = pair_counts[tuple(sorted((key, donor)))]
                bucket = 'pair_limit_reached' if count >= plan['max_eco_per_pair'] else 'possible_donors'
                result[bucket].append(donor)
        if result['possible_donors']:
            result['route'] = 'slack_transfer_candidate'
            result['human_review_required'] = False
        elif result['pair_limit_reached']:
            result['route'] = 'pair_limit_review'
        else:
            result['route'] = 'rebudget_review'
    return result


def eco_event(audit, *, exhausted=False):
    """Route anomalies only. A forecast or one failed measurement cannot offer a transfer."""
    if not audit['flags']:
        return None
    trial = audit['exhausted'] if exhausted else None
    signal = next((s for s in audit['eco'] if trial and s['receiver'] == trial['node']), None)
    route = signal['route'] if signal else 'audit_review'
    # A feasible pair must not mask a different block requiring human intervention.
    for risk in ('system_review', 'pair_limit_review', 'rebudget_review'):
        if any(s['route'] == risk for s in audit['eco']):
            route = risk
            break
    if any(flag.startswith('pair_limit_exceeded:') for flag in audit['flags']):
        route = 'pair_limit_review'
    donors = signal['possible_donors'] if signal and route == 'slack_transfer_candidate' else []
    level = {'system_review': 3, 'rebudget_review': 2, 'slack_transfer_candidate': 1}.get(route)
    schema = obj(donor={'anyOf': [choice(donors), {'type': 'null'}]} if donors else {'type': 'null'}, reason=TEXT)
    return {'trigger': 'search_exhausted' if exhausted else 'atomic_pass', 'route': route, 'level': level,
            'human_review_required': level in (2, 3) or route == 'pair_limit_review',
            'can_checkpoint': False, 'can_apply_eco': False, 'audit': audit, 'audit_sha256': digest(audit),
            'schemas': {'proposal': schema}}


def transfer(plan, audit, donor):
    """Compute a fresh plan from a verified exhausted HEAD, not from an AI allocation table."""
    trial = audit['exhausted']
    if (not trial or audit['budget_sha256'] != digest(plan) or audit['epoch'] != plan['epoch']
            or not _fits(plan['allocations'], plan['total'])):
        raise ValueError('expected current exhausted measurement and conserved allocations')
    key = trial['node']
    blocks = audit['blocks']
    if (not isinstance(donor, str) or key == donor or donor not in blocks or not blocks[key]['unlocked']
            or blocks[key]['measured'] is not None or not blocks[donor]['receipt_sha256']):
        raise ValueError('invalid receiver or donor')
    counts, violations = _pair_usage(plan)
    if violations:
        raise ValueError('invalid prior ECO history: ' + violations[0])
    signal = _eco(plan, blocks, key, trial['budget'], counts)
    if (signal['route'] != 'slack_transfer_candidate' or donor not in signal['possible_donors']
            or counts[tuple(sorted((key, donor)))] >= PAIR_LIMIT):
        raise ValueError('ineligible Level 1 transfer: ' + signal['route'])
    proposed = dict(plan['allocations'])
    proposed[key] = {m: proposed[key][m] + signal['deficit'][m] for m in BUDGET}
    remaining = _transfer(proposed, plan['total'], donor, blocks[donor]['measured'])
    if remaining is None or remaining == proposed[donor]:
        raise ValueError('no measured slack transfer')
    proposed[donor] = remaining
    if not _fits(proposed, plan['total']):
        raise ValueError('transfer violates budget conservation')
    return {**plan, 'allocations': proposed, 'eco_history': [*plan['eco_history'], [donor, key]]}


def initial_budget(plan, estimates):
    """Evaluate an unfrozen L1 plan without inventing Valid contracts or Work passes."""
    _, violations = _pair_usage(plan)
    return _balance(plan, estimates, violations)


def _balance(plan, estimates, violations):
    allocated = _totals(plan['allocations'], plan['total'])
    forecast = _totals(estimates, plan['total'])
    flags = [f'{category}_over:{metric}' for category, rows in [('allocation', allocated), ('forecast', forecast)]
             for metric, row in rows.items() if row['over']]
    flags.extend(f'block_over:{key}:{metric}' for key, row in sorted(estimates.items())
                 for metric in BUDGET if row[metric] > plan['allocations'][key][metric])
    return {'allocated': allocated, 'forecast': forecast, 'flags': violations + flags}


def local_blockers(nodes, key, audit):
    """Only an unrelated Stale may wait for its own Stage 1. Never change the global audit."""
    # Walk each direction once in topological order. Sharing an upstream contract is not dependence.
    upstream, downstream = {key}, {key}
    for node in nodes:
        if any(parent in downstream for parent, _ in (*node.binds, *node.unlocks)):
            downstream.add(node.id)
    for node in reversed(nodes):
        if node.id in upstream:
            upstream.update(parent for parent, _ in (*node.binds, *node.unlocks))
    related = upstream | downstream
    deferred = {f'stale:{k}' for k in audit['blocks'].keys() - related if audit['check'] == 'Pending'}
    return [flag for flag in audit['flags'] if flag not in deferred]


def summarize(nodes, snapshot, history, plan, states, *, exhausted=None):
    """Summarize an already evaluated DAG; never accept external Valid flags via the CLI."""
    ports = contract_ports(plan, nodes, snapshot['epoch'])
    if (snapshot['nodes']['C_budget']['ports'] != ports or states['C_budget']['status'] != 'Valid'
            or snapshot['nodes'][CHECK]['design_sha256'] != digest(plan)):
        raise ValueError('invalid budget contract or plan mismatch')
    blocks, flags = {}, []
    for key in sorted(plan['allocations']):
        state = states[key]
        allocation, estimate = ports[key], plan['estimates'][key]
        measured = receipt = None
        if state['status'] == 'Valid':
            entry = history['records'][key]
            measured = entry['evidence']['budget']  # Recomputed by validated_passes before this projection.
            _vector(measured)
            receipt = entry['evidence_sha256']
        elif state['status'] == 'Stale':
            flags.append(f'stale:{key}')
        effective = measured if measured is not None else estimate
        slack = {m: allocation[m] - effective[m] for m in BUDGET}
        blocks[key] = {'status': state['status'], 'unlocked': state['unlocked'], 'allocation': allocation,
                       'estimate': estimate, 'measured': measured, 'receipt_sha256': receipt,
                       'effective': effective, 'slack': slack}
    effective = {key: row['effective'] for key, row in blocks.items()}
    pair_counts, invalid_history = _pair_usage(plan)
    totals = _balance(plan, effective, invalid_history)
    violations = totals['flags']
    flags.extend(violations)
    complete = all(row['measured'] is not None for row in blocks.values())
    verdict = 'Fail' if violations else 'Pass' if complete else 'Pending'
    # Never substitute an exhausted attempt for a successful port or count it as a donor.
    trial = None
    demand = {k: v for k, v in effective.items() if any(v[m] > ports[k][m] for m in BUDGET)}
    if exhausted is not None:
        build, record = exhausted
        decision = assess(build, record)
        key = build['node']
        if (key not in blocks or build['run'] != 'full' or not decision['failures']
                or not all(f.startswith('budget:') for f in decision['failures'])
                or any(build[k] != snapshot[k] for k in ('epoch', 'commit_sha', 'undine_lock_hash', 'recipe_sha256'))
                or build['design_sha256'] != snapshot['nodes'][key]['design_sha256']
                or build['recorded_inputs'] != states[key]['inputs'] or states[key]['next'] == 'wait'
                or blocks[key]['measured'] is not None):
            raise ValueError('expected current budget-only exhausted attempt without a valid receipt')
        demand[key] = decision['budget']
        trial = {'node': key, 'evidence_sha256': digest(record), 'raw_sha256': record['raw_sha256'],
                 'budget': decision['budget'],
                 'forecast': _totals({**effective, key: decision['budget']}, plan['total'])}
        flags.append(f'exhausted:{key}')
    eco = [] if invalid_history else [_eco(plan, blocks, key, values, pair_counts)
                                      for key, values in sorted(demand.items())]
    report = {'schema': 'prism.budget-audit/v1', 'domain': snapshot['domain'], 'epoch': snapshot['epoch'],
              'commit_sha': snapshot['commit_sha'], 'budget_sha256': digest(plan), 'can_promote': False,
              'rules': RULES, 'limits': plan['total'], 'blocks': blocks, 'allocated': totals['allocated'],
              'forecast': totals['forecast'], 'all_measured': complete, 'check': verdict, 'flags': flags,
              'exhausted': trial, 'eco': eco, 'can_apply_eco': False}
    canonical(report)
    return report
