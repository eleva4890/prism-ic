"""Rebuild one measured reference generation. No inherited gate state or release authority."""
from . import analysis, buffer_bank as bank, knowledge
from .canonical import canonical, digest, fields, hex_digest

WORK = 'W_clock'
GRID = [(4, 4), (2, 2), (4, 2)]
NOMINAL = ['tt', 1800, 27]


def designs():
    return [bank.design(WORK, w, n) for w, n in GRID]


def nominal(record):
    return record['samples']['schematic'][bank.CASES.index(NOMINAL)]['values']


def scope(environment, budget):
    fields(budget, bank.METRICS, 'reference allocation')
    if any(type(n) is not int or not 0 < n < 2**53 for n in budget.values()):
        raise ValueError('unknown reference allocation')
    return digest([bank.PROFILE, WORK, hex_digest(environment, 'reference environment'), budget])


def _replay(packet, rounds):
    if not isinstance(rounds, list) or not rounds:
        raise ValueError('missing EDV history')
    active: dict[str, dict] = {}
    expired: list[str] = []
    retired: set[str] = set()
    reviewed = []
    seen: set[str] = set()
    previous = packet['scope_sha256']
    for index, row in enumerate(rounds, 1):
        fields(row, ('sequence', 'previous', 'architect', 'reviewer', 'edv'), 'EDV history')
        if type(row['sequence']) is not int or row['sequence'] != index or row['previous'] != previous:
            raise ValueError('missing or reordered EDV history')
        vendors = [analysis.vendor(row[k]) for k in ('architect', 'reviewer')]
        if None in vendors or len(set(vendors)) != 2:
            raise ValueError('independent EDV review required')
        envelope, rejected = knowledge.adjudicate(packet, row['edv'], list(active.values()))
        ids = {d['id'] for d in row['edv']['proposal']['deltas']}
        if not ids or ids & seen:
            raise ValueError('empty round or reused historical Delta')
        seen.update(ids)
        accepted = envelope['packet']['deltas']
        # No reintroduction by relabelling an expired action, including in the same ballot.
        for d in accepted:
            if d['target'] is not None:
                retired.add(knowledge.action_key(active[d['target']]))
        if any(knowledge.action_key(d) in retired for d in accepted if d['op'] != 'EXPIRE'):
            raise ValueError('retired EDV action')
        knowledge.advance(active, expired, accepted, packet['epoch'])
        previous = digest(row)
        reviewed.append({'round_sha256': previous, 'accepted': accepted, 'rejected': rejected,
                         'votes': row['edv']['review']['votes']})
    return {'rounds': reviewed, 'active': list(active.values()), 'expired': expired}


def rebuild(history, environment, expected_sha256):
    """The pin is external to the archive. Projections are never accepted as evidence."""
    fields(history, ('schema', 'epoch', 'profile_sha256', 'environment', 'budget', 'observations',
                     'rounds'), 'reference history')
    if (history['schema'] != 'prism.bank-history/v1' or type(history['epoch']) is not int or history['epoch'] != 1
            or history['profile_sha256'] != digest(bank.PROFILE) or history['environment'] != environment
            or digest(history) != hex_digest(expected_sha256, 'pinned history')):
        raise ValueError('different Epoch, environment or history')
    budget = history['budget']
    key = scope(environment, budget)
    rows = history['observations']
    if not isinstance(rows, list) or len(rows) != len(GRID):
        raise ValueError('incomplete candidate inventory')
    calibration, guards, assets = [], [], {}
    records, verdicts = [], {}
    for source, pair in zip(designs(), rows, strict=True):
        fields(pair, ('original', 'repeat', 'verdict'), 'repeated observation')
        record = pair['original']
        facts = bank.evaluate(record)
        if (canonical(source) != canonical(facts['source']) or record['environment'] != environment
                or canonical(record) != canonical(pair['repeat'])):
            raise ValueError('different source, environment or repeat')
        receipt = facts['key']
        records.append(record)
        verdicts[receipt] = pair['verdict']
        result = facts['extracted']
        ref = {'source': source, 'receipt_sha256': receipt, 'scope_sha256': key}
        if facts['schematic']['failures'] or result['failures']:
            if 'delay' in result['failures']:
                guards.append({**ref, 'case': result['worst'], 'delay_ps': result['delay_ps'],
                               'limit_ps': bank.PROFILE['delay_ps'], 'observations_sha256': digest(pair)})
            continue
        if pair['verdict'] != 'ALLOW':
            continue
        point = nominal(record)
        estimate = max(point['rise_ps'], point['fall_ps'])
        calibration.append({**ref, 'unit': 'ps', 'from_case': NOMINAL, 'to_case': result['worst'],
                            'ratio': knowledge.ratio_of(estimate, result['delay_ps'])})
        assets[receipt] = {**ref, 'budget': result['budget'], 'delay_ps': result['delay_ps']}
    selection = bank.select(records, planned=designs(), verdicts=verdicts, remaining=len(records))
    if not selection['selected'] or not guards:
        raise ValueError('missing measured asset or reproducible counterexample')
    frontier = [assets[k] for k in selection['pareto']]
    packet = {'schema': 'prism.bank-knowledge/v1', 'epoch': 1, 'history_sha256': expected_sha256,
              'scope_sha256': key, 'can_promote': False, 'calibration': calibration, 'compiled_guards': guards,
              'archive': {'prior_champion': None, 'champion': frontier[0], 'stepping_stones': frontier[1:],
                          'pareto': selection['pareto'], 'carry_over_candidates': {WORK: frontier[0]}}}
    edv = _replay(packet, history['rounds'])
    return {**packet, 'edv': edv}


def draft(history, environment, expected_sha256, decision_sha256):
    packet = rebuild(history, environment, expected_sha256)
    champion = packet['archive']['champion']
    guards = [g['source'] for g in packet['compiled_guards']]
    forbidden = [s for s, row in zip(designs(), history['observations'], strict=True)
                 if s in guards or row['verdict'] == 'VETO']
    candidates = [champion['source']] + [s for s in designs() if s not in forbidden and s != champion['source']]
    estimates = []
    for item in packet['calibration']:
        # Only apply the ratio to its own source and measured nominal estimate.
        point = nominal(history['observations'][designs().index(item['source'])]['original'])
        estimate = max(point['rise_ps'], point['fall_ps'])
        estimates.append({'source': item['source'], 'nominal_ps': estimate,
                          'worst_ps': knowledge.calibrate(estimate, item['ratio'])})
    return {'schema': 'prism.bank-draft/v1', 'epoch': 2,
            'decision_sha256': hex_digest(decision_sha256, 'NextEpoch decision'),
            'packet_sha256': digest(packet), 'scope_sha256': packet['scope_sha256'],
            'contract': {'profile_sha256': digest(bank.PROFILE), 'environment': environment,
                         'work': WORK, 'load_ff': bank.LOADS[WORK], 'budget': history['budget'],
                         'delay_ps': bank.PROFILE['delay_ps']},
            'estimates': estimates, 'exclude': forbidden, 'candidates': candidates,
            'guidance': packet['edv']['active'], 'freeze': None, 'approval': None, 'receipts': []}


def skeleton(plan, history, environment, history_sha256, decision_sha256, samples):
    expected = draft(history, environment, history_sha256, decision_sha256)
    if canonical(plan) != canonical(expected):
        raise ValueError('different draft or inherited authority')
    source = expected['candidates'][0]
    record = history['observations'][designs().index(source)]['original']
    if canonical(samples) != canonical([nominal(record), nominal(record)]):
        raise ValueError('Walking Skeleton requires two matching nominal results')
    return {'schema': 'prism.bank-skeleton/v1', 'epoch': expected['epoch'], 'draft_sha256': digest(expected),
            'source': source, 'case': NOMINAL, 'samples': samples}


def fresh_generation(current, observed, frozen, approved, carried, bound):
    return (type(current) is int and type(observed) is int and current == 2 and observed == current
            and frozen is False and approved is False and carried is False and bound is True)


def review_subject(plan, receipt):
    if receipt.get('schema') != 'prism.bank-skeleton/v1' or not fresh_generation(
            plan['epoch'], receipt.get('epoch'), plan['freeze'] is not None, plan['approval'] is not None,
            plan['receipts'] != [], receipt.get('draft_sha256') == digest(plan)):
        raise ValueError('foreign generation or inherited authority')
    return {'schema': 'prism.bank-hg1/v1', 'epoch': plan['epoch'], 'draft_sha256': digest(plan),
            'skeleton_sha256': digest(receipt)}


def summarize(records, planned, environment):
    if len(records) != 2 or len(planned) != 2 or planned[0] == planned[1]:
        raise ValueError('expected two distinct measured candidates')
    rows = []
    for record, source in zip(records, planned, strict=True):
        f = bank.evaluate(record)
        if record['environment'] != environment or canonical(f['source']) != canonical(source):
            raise ValueError('mixed comparison evidence')
        result = f['extracted']
        rows.append({'source': source, 'measurement_sha256': f['key'], 'margin_ps': result['margin_ps'],
                     'budget': result['budget'], 'failures': {stage: f[stage]['failures'] for stage in bank.STAGES}})
    passed = sum(not any(row['failures'].values()) for row in rows)
    return {'results': rows, 'pass_rate': knowledge.ratio_of(len(rows), passed),
            'worst_extracted_delay_margin_ps': min(row['margin_ps'] for row in rows),
            'points': len(rows)*len(bank.STAGES)*len(bank.CASES)}
