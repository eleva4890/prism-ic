"""Offline DAC response to a varying supply with fixed or supply-tracking inputs."""
from bisect import bisect_right
from math import ceil, floor

from . import dac
from .projection import measurements, sampler

SCHEMA = 'prism.dac-rail-probe/v1'
# Offsets in ns, source levels in mV. 9 mV/ns on each ramp.
BREAKS = ((25000, 1800), (25010, 1890), (41000, 1890), (41020, 1710), (49000, 1710), (49010, 1800))
POINTS = [(0, 1800), *((i*50000+t, v) for i in range(len(dac.CODES)) for t, v in BREAKS), (900000, 1800)]
TIMES = [t for t, _ in POINTS]


def _readings():
    for i, code in enumerate(dac.CODES):
        for delay in (24, 40, 48):
            us = i*50 + delay
            yield code, us, {'v(out)': f'pad{i}' if delay == 48 else f'out{us}',
                             'v(vdd)': f'rail{us}', 'i(vrail)': f'current{us}'}


def _tracking_stimulus(bit):
    points = ['0 0']
    previous = '0'
    for i, code in enumerate(dac.CODES):
        high = bool(code & (1 << bit))
        level = '1.8' if high else '0'
        if level != previous:
            points.extend((f'{50*i}u {previous}', f'{50*i}.01u {level}'))
        if high:
            points.extend(f'{i*50000+t}n {mv/1000:g}' for t, mv in BREAKS)
        previous = level
    return 'PWL('+' '.join(points)+')'


def inputs(case, width):
    """Keep the original DUT, stimuli and 48 us measurements in both independently sourced decks."""
    corner, temp, load, logic = case
    if logic not in ('fixed', 'tracking'):
        raise ValueError('unsupported DAC logic supply')
    if type(load) is not int or load not in (10, 50, 100):
        raise ValueError('unsupported DAC load')
    views, oracle = dac.pvt_inputs([corner, 1800, temp], width)
    wave = 'PWL('+' '.join(f'{t}n {v/1000:g}' for t, v in POINTS)+')'
    extra = ''.join(f'.meas tran {name} find {signal} at={us}u\n' for _, us, signals in _readings()
                    for signal, name in signals.items() if not name.startswith('pad'))

    def configure(data, source, cap):
        text = dac.solver_view(data, 'default-50ns').decode('ascii')
        first = '.meas tran pad0 find v(out) at=48u'
        for old, new in ((source+'1.8', source+wave), (cap+'50p', cap+f'{load}p'), (first, extra+first)):
            if text.count(old) != 1:
                raise ValueError('unexpected DAC rail bench')
            text = text.replace(old, new)
        if logic == 'tracking':
            for bit in range(4):
                stimulus = dac._stimulus(bit, '1.8')
                if text.count(stimulus) != 1:
                    raise ValueError('unexpected reference logic source')
                text = text.replace(stimulus, _tracking_stimulus(bit))
        return text.encode('ascii')

    key = f'libs/analog/{dac.TB}/{dac.TB}.sch'
    views[key] = configure(views[key], 'name=Vrail value="', 'name=Cload value="')
    return views, configure(oracle, 'Vrail vdd 0 ', 'Cload out 0 ')


def expected_uv(ns):
    i = max(1, min(len(POINTS)-1, bisect_right(TIMES, ns)))
    a, b = POINTS[i-1], POINTS[i]
    return 1000*(a[1] + (b[1]-a[1])*(ns-a[0])/(b[0]-a[0]))


def _logic_uv(ns, bit, rail, logic):
    i = min(int(ns//50000), len(dac.CODES)-1)
    dt = ns-i*50000
    level = (rail if logic == 'tracking' else 1800000) if dac.CODES[i] & (1 << bit) else 0
    if i and dt < 10:
        before = 1800000 if dac.CODES[i-1] & (1 << bit) else 0
        return before + (level-before)*dt/10
    return level


def observe(raw, log, logic):
    data = {key: trace.tolist() for key, trace in raw['data'].items()}
    times = data.pop('time')
    sample = sampler(times, data)
    if (raw['plot'] != 'Transient Analysis' or times[0] != 0 or abs(times[-1]-0.0009) > 1e-12
            or max(b-a for a, b in zip(times, times[1:])) > 50.001e-9):
        raise ValueError('incomplete DAC rail transient')
    volts, current = data['v(vdd)'], data['i(vrail)']
    if (any(abs(v*1e6 - expected_uv(t*1e9)) > 0.5 for t, v in zip(times, volts, strict=True))
            or any(abs(sample('v(vdd)', t)*1e6 - v*1000) > 0.5 for t, v in POINTS)):
        raise ValueError('wrong or unresolved DAC supply ramp')
    if logic not in ('fixed', 'tracking'):
        raise ValueError('invalid logic source')
    gate_bias = {}
    for bit in range(4):
        gate = data[f'v(d{bit})']
        diffs = []
        for t, vg, vdd in zip(times, gate, volts, strict=True):
            if abs(vg*1e6 - _logic_uv(t*1e9, bit, vdd*1e6, logic)) > 0.5:
                raise ValueError('wrong logic waveform during rail experiment')
            diffs.append(vg-vdd)
        low, high = min(diffs), max(diffs)
        gate_bias[f'XMpa{bit}'] = {'min_nv': floor(low*1e9), 'max_nv': ceil(high*1e9),
                                   'max_at_ps': round(times[diffs.index(high)]*1e12)}
    readings = list(_readings())
    values = measurements(log.decode(), [n for _, _, signals in readings for n in signals.values()])
    rows = []
    for code, us, signals in readings:
        ns = us*1000
        high_uv = round(sample('v(vdd)', ns)*1e6) if logic == 'tracking' else 1800000
        for bit in range(4):
            if round(sample(f'v(d{bit})', ns)*1e6) != (high_uv if code & (1 << bit) else 0):
                raise ValueError('wrong input during rail experiment')
        for signal, name in signals.items():
            if float(format(sample(signal, ns), '.5e')) != values[name]:
                raise ValueError('rail raw and .meas differ')
        rows.append({'code': code, 'us': us, 'rail_uv': round(sample('v(vdd)', ns)*1e6),
                     'out_uv': round(sample('v(out)', ns)*1e6), 'idd_na': round(-sample('i(vrail)', ns)*1e9)})

    def peak(values):
        index = max(range(len(times)), key=lambda i: abs(values[i]))
        return {'absolute': ceil(abs(values[index])*1e9), 'at_ps': round(times[index]*1e12)}

    path = [(v-out)/500 for v, out in zip(data['v(ua0)'], data['v(out)'], strict=True)]
    return {'samples': rows, 'points': len(times), 'input_vgs': gate_bias,
            'path_na': peak(path), 'supply_na': peak(current),
            'supply_nw': peak([v*i for v, i in zip(volts, current, strict=True)])}
