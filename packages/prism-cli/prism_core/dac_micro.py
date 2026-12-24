"""Bounded, diagnostic-only feedback for a single nominal DAC core."""
from .budget import combine
from .canonical import digest, fields
from .dac_work import WORK, WIDTHS, audit

ROUTES = ('direct', 'detour')
MAX_TRIALS = len(WIDTHS)*len(ROUTES)
PARASITICS = ('wire_resistors', 'capacitors', 'ua0_max_segment_mohm',
              'capacitance_zf', 'signal_coupling_zf', 'ua0_coupling_zf')


def validate_proposal(value):
    # The stress route is an example input, never a new Work design field.
    fields(value, {'driver_n_um', 'msb_route'}, 'DAC micro-loop proposal')
    if (type(value['driver_n_um']) is not int or value['driver_n_um'] not in WIDTHS
            or value['msb_route'] not in ROUTES):
        raise ValueError('unsupported DAC geometry')


def feedback(build, metrics, bbox_nm, rc):
    """Project the existing electrical verdict plus the measured core reservation."""
    spec, plan = build['contracts'], build['budget']
    if len(bbox_nm) != 2 or any(type(x) is not int or x <= 0 for x in bbox_nm):
        raise ValueError('invalid DAC bounding box')
    parasitics = {k: rc[k] for k in PARASITICS}
    if (any(type(x) is not int or x < 0 for x in parasitics.values())
            or not rc['wire_resistors'] or not rc['capacitors']
            or not rc['ua0_coupling_zf'] <= rc['signal_coupling_zf'] <= rc['capacitance_zf']):
        raise ValueError('invalid DAC parasitic projection')
    area = (bbox_nm[0]*bbox_nm[1]+999999)//1000000
    static = audit(plan, metrics['max_static_na'], spec['l1']['vdd_mv'])
    margins = dict(metrics['margins'])
    limits = {k: spec['limits'][k] for k in margins}
    limits['max_static_na'] = plan['allocations'][WORK]['static_na']
    deficits = {}
    for scope, cap in (('allocation', plan['allocations'][WORK]), ('total', plan['total'])):
        budget = {**static[scope], 'area_um2': combine('Sum', [area], cap['area_um2'])}
        for axis, row in budget.items():
            key = scope+'.'+axis
            margins[key] = row['remaining_floor']
            limits[key] = cap[axis]
            if row['over']:
                deficits[key] = -margins[key]
    # Normalize for ranking only. The unrounded integer margins govern acceptance.
    ppm = {k: v*1000000//limits[k] for k, v in margins.items()}
    worst = min(ppm, key=lambda k: (ppm[k], k))
    rows = metrics['samples']
    first = min(range(30), key=lambda i: rows[i+2]['out_uv']-rows[i]['out_uv'])
    step = [rows[first], rows[first+2]]
    if step[1]['out_uv']-step[0]['out_uv'] != metrics['min_step_uv']:
        raise ValueError('inconsistent minimum step')
    return {'bbox_nm': bbox_nm, 'core_reservation_um2': area, 'parasitics': parasitics,
            'min_step_samples': step, 'margins': margins,
            'worst': {'axis': worst, 'margin': margins[worst], 'ppm': ppm[worst]},
            'failures': [*metrics['blockers'], *deficits], 'budget_deficits': deficits}


def propose(design, facts):
    """Fixed local builder policy: remove the MSB detour before resizing drivers."""
    if design['msb_route'] == 'detour':
        return {**design, 'msb_route': 'direct'}
    width = 2 if facts['budget_deficits'] else 4
    return {**design, 'driver_n_um': width}


def advance(trials, limit):
    """Stop before remeasuring an existing proposal or issuing any approval."""
    if type(limit) is not int or not 1 <= limit <= MAX_TRIALS or not 1 <= len(trials) <= limit:
        raise ValueError('invalid DAC trial limit')
    last = trials[-1]
    facts = last['feedback']
    if not facts['failures']:
        return 'converged', None
    if len(trials) > 1 and facts['worst']['ppm'] <= trials[-2]['feedback']['worst']['ppm']:
        return 'no_improvement', None
    if len(trials) == limit:
        return 'attempt_limit', None
    candidate = propose(last['design'], facts)
    validate_proposal(candidate)
    if any(digest(candidate) == row['design_sha256'] for row in trials):
        return 'repeated_design', None
    return 'retry', candidate


def handoff(trials, reason):
    """An unprivileged counterexample for M6. Electrical shortfalls are not ECO requests."""
    if reason == 'converged':
        return None
    best = max(trials, key=lambda row: row['feedback']['worst']['ppm'])
    facts = best['feedback']
    return {'schema': 'prism.dac-micro-counterexample/v1', 'reason': reason, 'work': WORK,
            'design_sha256': best['design_sha256'], 'gds_sha256': best['gds_sha256'],
            'worst': facts['worst'], 'min_step_samples': facts['min_step_samples'],
            'electrical_shortfalls': {k: -facts['margins'][k] for k in facts['failures']
                                      if k not in facts['budget_deficits']},
            'budget_deficits': facts['budget_deficits'], 'can_apply_eco': False, 'can_promote': False}
