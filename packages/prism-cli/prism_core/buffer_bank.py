"""Fixed, non-production SKY130A profile for exercising the Work and Integration rules."""
from .canonical import digest, fields, hex_digest
from .dac_layout import buffer_cell

LOADS = {'W_clock': 80, 'W_reset': 40, 'W_enable': 20}
CASES: list = [[c, v, t] for c in ('tt', 'ss', 'ff') for v in (1710, 1800, 1890) for t in (0, 27, 70)]
PROFILE = {'schema': 'prism.buffer-bank/v1', 'loads_ff': LOADS, 'pvt': CASES, 'delay_ps': 300,
           'max_span_uv': 2300000, 'min_li_percent': 10, 'max_li_percent': 35,
           'max_area_nm2': 320000000, 'mode': 'cell_capacitance', 'band_hz': [1000, 100000000]}
MEASURES = ('rise_ps', 'fall_ps', 'high_uv', 'low_uv', 'peak_na', 'static_na', 'span_uv',
            'noise_nv', 'conductance_defaults')
METRICS = ('area_nm2', 'static_na', 'static_nw', 'peak_na', 'noise_nv')
STAGES = ('schematic', 'extracted')
PINS = ('gds_sha256', 'pex_sha256', 'netlist_sha256')


def design(work, width, stages, extension=0):
    if work not in LOADS:
        raise ValueError('unexpected Work')
    buffer_cell(width, stages, extension)
    return {'work': work, 'width_um': width, 'stages': stages, 'extension': extension}


def geometry(source):
    fields(source, ('work', 'width_um', 'stages', 'extension'), 'buffer design')
    if source['work'] not in LOADS:
        raise ValueError('unexpected Work')
    return buffer_cell(source['width_um'], source['stages'], source['extension'])


def _physical(source, mask):
    fields(mask, (*PINS, 'devices', 'nets', 'pins', 'capacitors', 'area_nm2', 'li_nm2',
                  'cap_zf', 'coupling_zf'), 'physical measurements')
    for name in PINS:
        hex_digest(mask[name], name)
    if any(type(x) is not int or x <= 0 for k, x in mask.items() if k not in (*PINS, 'pins')):
        raise ValueError('invalid physical quantities')
    if (mask['devices'] != 2*source['stages'] or mask['nets'] != 3+source['stages']
            or mask['pins'] != ['A', 'Y', 'VDD', 'VSS'] or mask['coupling_zf'] > mask['cap_zf']):
        raise ValueError('different devices or ports')
    area = mask['area_nm2']
    return {'cell_density': PROFILE['min_li_percent']*area <= 100*mask['li_nm2'] <= PROFILE['max_li_percent']*area,
            'cell_area': area <= PROFILE['max_area_nm2']}


def batch_key(source, environment, mask):
    geometry(source)
    _physical(source, mask)
    return digest([PROFILE, source, hex_digest(environment, 'tool environment'), mask])


def evaluate(record):
    fields(record, ('source', 'environment', 'mask', 'samples'), 'measurement')
    source, mask = record['source'], record['mask']
    key = batch_key(source, record['environment'], mask)
    fields(record['samples'], STAGES, 'bench stages')
    result = {}
    for stage in STAGES:
        points = record['samples'][stage]
        if not isinstance(points, list) or len(points) != len(CASES):
            raise ValueError('missing PVT point')
        rows = []
        for case, point in zip(CASES, points, strict=True):
            fields(point, ('binding', 'values'), 'point')
            if digest([key, stage, case]) != point['binding']:
                raise ValueError('mixed or repeated PVT point')
            row = point['values']
            fields(row, MEASURES, 'measured values')
            if (any(type(v) is not int or abs(v) >= 2**53 for v in row.values())
                    or min(row[k] for k in MEASURES if k not in ('conductance_defaults', 'low_uv')) <= 0
                    or row['peak_na'] < row['static_na'] or row['conductance_defaults'] not in (0, 4*source['stages'])):
                raise ValueError('invalid measurement')
            rows.append(row)
        delays = [max(r['rise_ps'], r['fall_ps']) for r in rows]
        checks = {'delay': max(delays) <= PROFILE['delay_ps'],
                  'swing': all(r['high_uv'] >= c[1]*900 and r['low_uv'] <= c[1]*100
                               for c, r in zip(CASES, rows, strict=True)),
                  'terminal_span': max(r['span_uv'] for r in rows) <= PROFILE['max_span_uv']}
        if stage == 'extracted':
            checks.update(_physical(source, mask))
        budget = {k: max(r[k] for r in rows) for k in ('static_na', 'peak_na', 'noise_nv')}
        budget.update(area_nm2=mask['area_nm2'],
                      static_nw=max((r['static_na']*c[1]+999)//1000 for c, r in zip(CASES, rows, strict=True)))
        result[stage] = {'failures': [k for k, passed in checks.items() if not passed],
                         'worst': CASES[delays.index(max(delays))], 'delay_ps': max(delays),
                         'margin_ps': PROFILE['delay_ps']-max(delays), 'budget': budget}
    return {'source': source, 'key': digest(record), 'topology': digest(['inverter_chain', source['stages']]),
            'mask': mask, **result}


def search(history, *, remaining, veto):
    """An exhausted loop can report demand, never change its own contract or promote a Work."""
    if type(remaining) is not int or remaining < 0 or type(veto) is not bool or not history:
        raise ValueError('invalid search state')
    facts = [evaluate(record) for record in history]
    last = facts[-1]
    src = last['source']
    if len({(r['source']['work'], r['environment']) for r in history}) != 1:
        raise ValueError('mixed search context')
    if veto:
        route = 'veto'
    elif len({digest(f['source']) for f in facts}) != len(facts):
        route = 'repeated'
    elif not last['schematic']['failures'] and not last['extracted']['failures']:
        route = 'remeasured_pass'
    elif not remaining or len(history) >= 3:
        route = 'exhausted'
    elif len(facts) > 1 and last['extracted']['margin_ps'] <= facts[-2]['extracted']['margin_ps']:
        route = 'stalled'
    else:
        route = 'redesign' if last['schematic']['failures'] else 'micro_loop'
    return {'route': route, 'design': src, 'feedback': last, 'can_promote': False,
            'infer': route in ('redesign', 'micro_loop')}


def select(records, *, planned, verdicts, remaining):
    """Deterministic Pareto selection after independent review of the complete proposed set."""
    if type(remaining) is not int or remaining < 0 or not planned:
        raise ValueError('invalid trial budget')
    expected = {digest(s) for s in planned}
    if len(expected) != len(planned) or len(records) != len(planned) or {digest(r['source']) for r in records} != expected:
        raise ValueError('different candidate set')
    if len({(r['source']['work'], r['environment']) for r in records}) != 1:
        raise ValueError('different contexts')
    facts = [evaluate(r) for r in records]
    fields(verdicts, [f['key'] for f in facts], 'reviewed measurements')
    if any(v not in ('ALLOW', 'VETO') for v in verdicts.values()):
        raise ValueError('missing review')

    def cost(f):
        point = f['extracted']
        return (point['delay_ps'], point['budget']['area_nm2'], point['budget']['peak_na'])

    def dominates(a, b):
        return cost(a) != cost(b) and all(x <= y for x, y in zip(cost(a), cost(b), strict=True))

    good = [f for f in facts if not any(f[s]['failures'] for s in STAGES) and verdicts[f['key']] == 'ALLOW']
    frontier = sorted((f for f in good if not any(dominates(a, f) for a in good)), key=lambda f: (*cost(f), f['key']))
    reason = ('budget_exhausted' if remaining < len(records) else 'no_eligible_design' if not frontier
              else 'minimum_delay_then_area_then_peak_then_digest')
    return {'reason': reason, 'pareto': [f['key'] for f in frontier], 'topologies': len({f['topology'] for f in facts}),
            'selected': frontier[0]['key'] if frontier and remaining >= len(records) else None, 'can_promote': False}
