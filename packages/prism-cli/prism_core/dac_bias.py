"""Stage 0 schematic terminal voltages. SPICE model domains are not reliability ratings."""
from .canonical import digest, fields

MOS = tuple(f'XM{kind}{stage}{bit}' for bit in range(4) for stage in 'ab' for kind in 'pn')
# SKY130 device details, standard (not LVT/HVT) nfet_01v8 and pfet_01v8.
# All intervals are signed terminal differences in nanovolts, inclusive.
DOMAINS = {
    'n': {'vds': [0, 1950000000], 'vgs': [0, 1950000000], 'vbs': [-1950000000, 300000000]},
    'p': {'vds': [-1950000000, 0], 'vgs': [-1950000000, 0], 'vbs': [-100000000, 1950000000]},
}


def inspect(probe, bias):
    fields(bias, {'probe_sha256', 'points', 'devices'}, 'terminal voltage measurement')
    if (bias['probe_sha256'] != digest(probe)
            or type(bias['points']) is not int or bias['points'] < 1801):
        raise ValueError('unbound or incomplete DAC bias sweep')
    rows = bias['devices']
    fields(rows, MOS, 'DAC bias devices')
    outside = []
    for name in MOS:
        limits = DOMAINS[name[2]]
        fields(rows[name], {*limits, 'vgd'}, 'terminal pairs')
        for pair in (*limits, 'vgd'):
            observation = rows[name][pair]
            fields(observation, {'min_nv', 'max_nv', 'min_at_ps', 'max_at_ps'}, 'bias extrema')
            lo, hi = observation['min_nv'], observation['max_nv']
            if (any(type(x) is not int or abs(x) >= 2**53 for x in observation.values())
                    or lo > hi or any(not 0 <= observation[k] <= 900000000 for k in ('min_at_ps', 'max_at_ps'))
                    or (pair == 'vbs' and (lo != 0 or hi != 0))):
                raise ValueError('invalid bias extrema or unexpected schematic body connection')
            if pair == 'vgd':
                continue  # Measured, but no independent VGD limit in this model-domain table.
            low, high = limits[pair]
            for side, delta in (('min', low-lo), ('max', hi-high)):
                if delta > 0:
                    outside.append({'device': name, 'pair': pair, 'side': side, 'outside_nv': delta,
                                    'at_ps': observation[side+'_at_ps']})
    # The same drain drives both switches and becomes the second-stage gate.
    rail = probe['case'][1] * 1000000
    for bit in range(4):
        for stage in ('a', 'b'):
            n, p = (rows[f'XM{k}{stage}{bit}'] for k in ('n', 'p'))
            if n['vgd'] != p['vgd'] or (stage == 'a' and n['vds'] != rows[f'XMnb{bit}']['vgs']):
                raise ValueError('inconsistent shared DAC node')
            for pair in ('vgs', 'vds'):
                # Outward quantisation and binary subtraction can differ by one nanovolt.
                if any(abs(n[pair][key] - p[pair][key] - rail) > 1 for key in ('min_nv', 'max_nv')):
                    raise ValueError('wrong DAC voltage reference')
                if (stage == 'a' and pair == 'vgs'
                        and (abs(n[pair]['min_nv']) > 1 or abs(n[pair]['max_nv'] - rail) > 1)):
                    raise ValueError('incomplete gate swing')
    return {**bias, 'outside': outside}


def summarize(rows):
    """Keep the signed range and the responsible case, device and time for each pair."""
    worst = {}
    for pair in ('vds', 'vgs', 'vbs', 'vgd'):
        candidates = ((row['case'], name, values[pair]) for row in rows
                      for name, values in sorted(row['bias']['devices'].items()))
        extremes = [{'case': case, 'device': name, 'nv': item[side+'_nv'], 'at_ps': item[side+'_at_ps']}
                    for case, name, item in candidates for side in ('min', 'max')]
        worst[pair] = max(extremes, key=lambda v: abs(v['nv']))
    # Zero-crossings and overvoltage point to different risks. One case can have both.
    outside_cases = [r['case'] for r in rows if r['bias']['outside']]
    forward, reverse = [], []
    for row in rows:
        directions = {v['side'] == ('max' if v['device'][2] == 'n' else 'min')
                      for v in row['bias']['outside']}
        if True in directions:
            forward.append(row['case'])
        if False in directions:
            reverse.append(row['case'])
    return {'scope': 'schematic_model_domain', 'limits_nv': DOMAINS, 'peak_abs': worst,
            'status': 'Outside' if outside_cases else 'Within', 'outside_cases': outside_cases,
            'above_forward_limit_cases': forward, 'reverse_polarity_cases': reverse,
            'outside_count': sum(len(r['bias']['outside']) for r in rows)}
