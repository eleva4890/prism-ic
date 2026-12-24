"""Bounded Type A search: diversity, stopping policy and deterministic Pareto selection."""
from .analysis import FLAG, TEXT, array, choice, integer, obj, text, validate_audit
from .atomic import BUDGET, margins_for
from .canonical import digest, fields

ANCHORS = ('min_current', 'min_area', 'max_margin')
MAX_ATTEMPTS = 3


def _bound(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'expected integer in [{low}, {high}]')


def charter_schema(topologies, parameters, fast_limit):
    forbidden = {key: obj(below=integer(*bounds), above=integer(*bounds)) for key, bounds in parameters.items()}
    lane = obj(topology_class=choice(topologies), pareto_anchor=choice(ANCHORS), distinctness_rationale=TEXT,
               contrarian=FLAG, forbidden_space=obj(**forbidden),
               early_abort_criteria=obj(max_attempts=integer(1, MAX_ATTEMPTS), max_fast_value=integer(1, fast_limit)))
    return obj(strategies=array(lane, len(ANCHORS), len(ANCHORS)))


def proposal_schema(strategy):
    topology = choice([strategy['topology_class']])
    sizing = {key: integer(rule['below'], rule['above']) for key, rule in strategy['forbidden_space'].items()}
    return obj(proposal={'anyOf': [
        obj(topology_class=topology, **sizing, assumptions=TEXT, compromise=TEXT, handoff_risk=TEXT),
        obj(topology_class=topology, infeasible_report=TEXT)]})


def validate_charter(charter, topologies, parameters, fast_limit):
    fields(charter, {'strategies'}, 'SearchCharter')
    strategies = charter['strategies']
    if not isinstance(strategies, list) or len(strategies) != len(ANCHORS):
        raise ValueError('expected three orthogonal strategies')
    lanes: dict[str, dict] = {}
    anchors: set[str] = set()
    reasons: set[str] = set()
    for strategy in strategies:
        fields(strategy, {'topology_class', 'pareto_anchor', 'distinctness_rationale', 'contrarian',
                          'forbidden_space', 'early_abort_criteria'}, 'strategy')
        key, anchor = strategy['topology_class'], strategy['pareto_anchor']
        reason = ' '.join(text(strategy['distinctness_rationale'], 'rationale').casefold().split())
        if (not isinstance(key, str) or key not in topologies or key in lanes or anchor not in ANCHORS
                or anchor in anchors or reason in reasons or type(strategy['contrarian']) is not bool):
            raise ValueError('unknown or duplicate topology, anchor or rationale')
        limits, stop = strategy['forbidden_space'], strategy['early_abort_criteria']
        fields(limits, parameters, 'pruning limits')
        for param, (low, high) in parameters.items():
            rule = limits[param]
            fields(rule, {'below', 'above'}, 'exclusions')
            _bound(rule['below'], low, high)
            _bound(rule['above'], rule['below'], high)
        fields(stop, {'max_attempts', 'max_fast_value'}, 'abort criteria')
        _bound(stop['max_attempts'], 1, MAX_ATTEMPTS)
        _bound(stop['max_fast_value'], 1, fast_limit)
        lanes[key] = strategy
        anchors.add(anchor)
        reasons.add(reason)
    if not any(s['contrarian'] for s in strategies):
        raise ValueError('missing contrarian slot')
    return lanes


def validate_proposal(strategy, item):
    if not isinstance(item, dict) or item.get('topology_class') != strategy['topology_class']:
        raise ValueError('Builder left the assigned strategy')
    if 'infeasible_report' in item:
        fields(item, {'topology_class', 'infeasible_report'}, 'honest early abort')
        text(item['infeasible_report'], 'infeasible_report')
        return
    fields(item, {'topology_class', *strategy['forbidden_space'], 'assumptions', 'compromise', 'handoff_risk'}, 'DUT proposal')
    for key in ('assumptions', 'compromise', 'handoff_risk'):
        text(item[key], key)
    for key, rule in strategy['forbidden_space'].items():
        _bound(item[key], rule['below'], rule['above'])


def fast_abort(strategy, fast, metric):
    return fast['budget'][metric] > strategy['early_abort_criteria']['max_fast_value']


def lane_status(strategy, attempts, metric):
    last = attempts[-1]
    if 'infeasible_report' in last['proposal']:
        return 'infeasible'
    if fast_abort(strategy, last['fast']['gate'], metric):
        return 'early_abort'
    if 'full' in last and last['full']['gate']['result'] == 'Pass':
        return 'passed'
    if len(attempts) >= strategy['early_abort_criteria']['max_attempts']:
        return 'exhausted'
    return 'retry'


def _score(lane):
    job = lane['attempts'][-1]['full']
    build, gate = job['build'], job['gate']
    key, contracts = build['node'], build['contracts']
    rows = margins_for(key, {**job['measurement'], 'budget': gate['budget']},
                       contracts['C_if.spec'], contracts[f'C_budget.{key}'])
    margins = sorted(rows, key=lambda row: (row['margin_ppm'], row['constraint']))[:5]
    return {'topology_class': lane['topology_class'], 'commit_sha': gate['commit_sha'],
            'receipt_sha256': gate['receipt_sha256'], 'budget': gate['budget'], 'margins': margins,
            'min_margin_ppm': margins[0]['margin_ppm']}


def _dominates(left, right):
    costs = [left['budget'][k] - right['budget'][k] for k in BUDGET]
    costs.append(right['min_margin_ppm'] - left['min_margin_ppm'])
    return max(costs) <= 0 and min(costs) < 0


def select(context_sha, charter, lanes, audit=None):
    """Only replayed, terminal lanes enter here. A Veto never promotes a runner-up."""
    scores = [_score(lane) for lane in lanes if lane['status'] == 'passed']
    front = [s for s in scores if not any(_dominates(other, s) for other in scores)]
    front.sort(key=lambda s: (-s['min_margin_ppm'], *(s['budget'][k] for k in BUDGET), s['topology_class']))
    best = front[0] if front else None
    facts = {'context_sha256': context_sha, 'charter_sha256': digest(charter),
             'lanes': {lane['topology_class']: digest(lane) for lane in lanes},
             'pareto': front, 'selected': best, 'scores': scores}
    report = {'schema': 'prism.selection/v1', 'domain': 'mock', 'review_authenticated': False,
              'can_promote': False, 'can_checkpoint': False,
              'facts': facts, 'selection_sha256': digest(facts), 'winner': None,
              'status': 'ready_for_audit' if best else 'exhausted'}
    if audit is not None:
        fields(audit, {'selection_sha256', 'report'}, 'bound audit')
        if not best or audit['selection_sha256'] != report['selection_sha256']:
            raise ValueError('no candidate or changed selection during audit')
        validate_audit(audit['report'])
        report['audit'] = audit['report']
        if audit['report']['verdict'] == 'VETO':
            report['status'] = 'vetoed'
        else:
            report.update(status='mock_recommendation', winner=best)
    return report
