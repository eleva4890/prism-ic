"""Pull a complete reference bank. These ports never enter an HG1/HG2 repository."""
from . import buffer_bank as bank, gates, meso
from .budget import CHECK
from .canonical import canonical, commit_sha, digest, fields
from .dag import G1

WORKS = tuple(bank.LOADS)
FINAL = 'I_bank'
TESTS = ('physical', 'schematic', 'extracted', 'budget', 'review', 'independent')


def initial():
    def limits(area, peak):
        return dict(area_nm2=area*1000000, static_na=3000, static_nw=6000, peak_na=peak, noise_nv=120000)
    allocations = {w: limits(area, peak) for w, area, peak in
                   zip(WORKS, (90, 170, 75), (5000000, 3000000, 2000000), strict=True)}
    reserve = dict.fromkeys(bank.METRICS, 0)
    reserve['area_nm2'] = 10000000
    total = {m: reserve[m] + sum(v[m] for v in allocations.values()) for m in bank.METRICS}
    return {'rules': dict.fromkeys(bank.METRICS, 'Sum'), 'allocations': allocations,
            'total': total, 'reserve': reserve, 'pairs': [['W_reset', 'W_clock'], ['W_clock', 'W_reset']],
            'history': [], 'modes': {'idle': {'active': ['W_enable'], 'peak_na': 2010000},
                                    'concurrent': {'active': list(WORKS), 'peak_na': total['peak_na']}}}


def graph():
    nodes = [{'id': 'C_budget', 'kind': 'Contract', 'ports': [*WORKS, 'total']},
             {'id': G1, 'kind': 'Integration', 'ports': ['status']},
             {'id': CHECK, 'kind': 'Check', 'ports': []},
             {'id': FINAL, 'kind': 'Integration', 'ports': ['status']}]
    edges = [{'from': 'C_budget', 'to': k, 'kind': 'bind', 'port': 'total'} for k in (G1, CHECK)]
    edges.append({'from': CHECK, 'to': FINAL, 'kind': 'unlock', 'requires': 'Pass'})
    for w in WORKS:
        nodes.append({'id': w, 'kind': 'Work', 'level': 'L3', 'ports': ['budget', 'signal'],
                      'write_scope': [f'workspace/cells/{w}/design.json']})
        edges.extend([{'from': G1, 'to': w, 'kind': 'unlock', 'requires': 'Frozen'},
                      {'from': 'C_budget', 'to': w, 'kind': 'bind', 'port': w},
                      {'from': w, 'to': CHECK, 'kind': 'bind', 'port': 'budget'},
                      {'from': w, 'to': FINAL, 'kind': 'bind', 'port': 'signal'}])
    return {'schema': 'prism.dag/v1', 'nodes': nodes, 'edges': edges}


def inventory(records):
    fields(records, WORKS, 'complete Work inventory')
    facts = {w: bank.evaluate(r) for w, r in records.items()}
    if (len({r['environment'] for r in records.values()}) != 1
            or any(f['source']['work'] != w for w, f in facts.items())):
        raise ValueError('mixed physical measurements')
    return facts


def measured(records):
    facts = inventory(records)
    if any(f[s]['failures'] for f in facts.values() for s in bank.STAGES):
        raise ValueError('cannot transfer against an electrical or physical failure')
    return {w: {'budget': f['extracted']['budget'], 'digest': f['key']} for w, f in facts.items()}


def project(plan, records, *, head, current, independent, reviews, previous=None, verified_keys=None):
    """Caller owns protected retrieval. No status field in an artifact is trusted."""
    commit_sha(head)
    commit_sha(current)
    facts = inventory(records)
    fields(reviews, WORKS, 'reviews')
    if independent is not None:
        if verified_keys is not None:
            raise ValueError('mixed local replay and independent CI')
        inventory(independent)
    if verified_keys is not None:
        fields(verified_keys, WORKS, 'verified CI inventory')
    usage = {w: f['extracted']['budget'] for w, f in facts.items()}
    report = meso.audit(plan, usage)
    if any(rule != 'Sum' for rule in plan['rules'].values()):
        raise ValueError('no proof of independence for shared supplies')
    required = {**dict.fromkeys(WORKS, TESTS), CHECK: ('conservation',), FINAL: ('load_and_pins',)}
    checks = {CHECK: {'conservation': report['balanced']}, FINAL: {'load_and_pins': all(
        f['mask']['pins'] == ['A', 'Y', 'VDD', 'VSS'] and bank.LOADS[w] > 0 for w, f in facts.items())}}
    outputs: dict[str, dict] = {CHECK: {}, FINAL: {'status': 'reference_only'}}
    stale = []
    dependencies = {}
    for w, f in facts.items():
        scope = digest([plan['allocations'][w], f['key'], bank.PROFILE])
        dependencies[w] = scope
        if previous is not None and previous.get(w) != scope:
            stale.append(w)
        checks[w] = {'physical': not any(k.startswith('cell_') for k in f['extracted']['failures']),
                     'schematic': not f['schematic']['failures'], 'extracted': not f['extracted']['failures'],
                     'budget': not report['deficits'][w], 'review': reviews[w] == f['key']}
        if independent is not None:
            checks[w]['independent'] = canonical(records[w]) == canonical(independent[w])
        elif verified_keys is not None:
            checks[w]['independent'] = verified_keys[w] == f['key']
        outputs[w] = {'budget': usage[w], 'signal': {'load_ff': bank.LOADS[w], 'gds': f['mask']['gds_sha256']}}
    contracts = {'C_budget': {**plan['allocations'], 'total': {k: v for k, v in plan.items()
                                                              if k not in ('history', 'allocations')}}}
    states = gates.pull(graph(), terminal=FINAL, contracts=contracts, required=required, checks=checks,
                        outputs=outputs, snapshot=digest([head, dependencies, plan, checks]), domain='buffer_bank',
                        stale=['HEAD'] if head != current else [], stale_nodes=stale, unverified=[])
    return {'nodes': states, 'dependencies': dependencies, 'audit': report, 'reference_only': True,
            'can_promote': False, 'can_tapeout': False}
