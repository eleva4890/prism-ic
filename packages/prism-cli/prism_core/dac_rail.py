"""Electrical diagnostics at measured VDD. No nominal L1 grading or chip releases."""
from .canonical import fields
from .dac_bias import DOMAINS
from .dac_work import audit, pvt_cases

# Independent expectations for each plateau in the supply experiment.
SAMPLES = ((24, 1800), (40, 1890), (48, 1710))
LOADS_PF = (10, 50, 100)
PEAKS = ('path_na', 'supply_na', 'supply_nw')


def cases(spec, logic):
    if logic not in ('fixed', 'tracking'):
        raise ValueError('unexpected DAC logic supply')
    pvt_cases(spec)
    post, cfg = spec['post_hg1'], spec['l1']
    if (sorted(post['vdd_mv']) != sorted(v for _, v in SAMPLES)
            or cfg['hold_us'] != 50 or cfg['sample_us'] != [40, 48]
            or [cfg[k] for k in ('vdd_mv', 'path_ohm', 'ua_pf', 'load_ohm', 'load_pf')] != [1800, 500, 5, 1000000, 50]):
        raise ValueError('unexpected reference supply or load model')
    return [[c, t, p, logic] for c in post['corners'] for t in post['temp_c'] for p in LOADS_PF]


def _phase(plan, rows, delay, mv):
    outputs = [r['out_uv'] for r in rows]
    steps = [b-a for a, b in zip(outputs[:15], outputs[1:16], strict=True)]
    errors = [r['out_uv']-r['code']*r['rail_uv']//16 for r in rows]
    static = max(abs(r['idd_na']) for r in rows)
    budget = audit(plan, static, mv)
    worst = max(range(len(rows)), key=lambda i: abs(errors[i]))
    return {'delay_us': delay, 'rail_uv': rows[0]['rail_uv'], 'min_step_uv': min(steps),
            'carry_uv': steps[7], 'min_step_to': steps.index(min(steps))+1,
            'max_error_uv': abs(errors[worst]), 'error_at_us': rows[worst]['us'],
            'max_static_na': static, 'static_nw': budget['allocation']['static_nw']['used_ceil'],
            'concerns': (['reversal'] if min(steps) < 0 else []) + budget['excess']}


def inspect(build, case, metrics):
    if (type(case) is not list or len(case) != 4 or case not in cases(build['contracts'], case[3])
            or any(type(n) is not int for n in case[1:3])):
        raise ValueError('unknown DAC rail case')
    fields(metrics, {'samples', 'points', 'input_vgs', *PEAKS}, 'supply measurement')
    rows = metrics['samples']
    if (type(metrics['points']) is not int or not 18001 <= metrics['points'] < 2**53
            or type(rows) is not list or len(rows) != 54):
        raise ValueError('incomplete DAC rail samples')
    for i, row in enumerate(rows):
        fields(row, {'code', 'us', 'rail_uv', 'out_uv', 'idd_na'}, 'supply point')
        delay, mv = SAMPLES[i % 3]
        if (any(type(n) is not int or abs(n) >= 2**53 for n in row.values())
                or (row['code'], row['us'], row['rail_uv']) != ((*range(16), 0, 15)[i//3], i//3*50+delay, mv*1000)):
            raise ValueError('wrong code, time, rail or quantity')
    for key in PEAKS:
        peak = metrics[key]
        fields(peak, {'absolute', 'at_ps'}, 'supply peak')
        if (any(type(n) is not int or not 0 <= n < 2**53 for n in peak.values()) or peak['at_ps'] > 900000000):
            raise ValueError('invalid transient peak')
    # The first-stage PMOS gate is the logic pin, its source is VDD. Compare signed VGS.
    gate_bias = metrics['input_vgs']
    fields(gate_bias, {f'XMpa{i}' for i in range(4)}, 'input PMOS gates')
    outside = []
    expected = 90000000 if case[3] == 'fixed' else 0
    lower, upper = DOMAINS['p']['vgs']
    for name, values in sorted(gate_bias.items()):
        fields(values, {'min_nv', 'max_nv', 'max_at_ps'}, 'input PMOS VGS')
        if (any(type(v) is not int for v in values.values()) or not 0 <= values['max_at_ps'] <= 900000000
                or abs(values['min_nv']+1890000000) > 1 or abs(values['max_nv']-expected) > 1):
            raise ValueError('input PMOS voltages contradict the declared supply experiment')
        if values['min_nv'] < lower or values['max_nv'] > upper:
            outside.append(name)
    phases = [_phase(build['budget'], rows[i::3], delay, mv) for i, (delay, mv) in enumerate(SAMPLES)]
    # Static samples are rounded to one nA. Peak powers come from paired, unrounded raw points.
    if (metrics['supply_na']['absolute'] < max(r['max_static_na'] for r in phases)
            or metrics['supply_nw']['absolute']+1 < max(r['static_nw'] for r in phases)):
        raise ValueError('inconsistent supply extrema')
    # Remove the ideal R-2R response to the observed supply change before reporting tracking error.
    deltas = [(a['out_uv']-b['out_uv'], a['code']*(a['rail_uv']-b['rail_uv'])//16)
              for a, b in zip(rows[1::3], rows[2::3], strict=True)]
    concerns = sorted({reason for r in phases for reason in r['concerns']})
    if metrics['path_na']['absolute'] > build['contracts']['limits']['max_path_na']:
        concerns.append('max_path_na')
    return {'case': case, 'overload': case[2] > build['contracts']['l1']['load_pf'],
            'input_vgs_outside': outside, 'phases': phases, 'concerns': concerns, 'max_change_uv': max(abs(d) for d, _ in deltas),
            'max_tracking_error_uv': max(abs(d-target) for d, target in deltas)}
