"""Observe every schematic MOS at the solver's time points, including switching transients."""
from math import ceil, floor

from prism_core.canonical import digest
from . import dac
from .projection import summarize

SCHEMA = 'prism.dac-pvt-probe/v3'
SAVE = b'.save v(vdd) v(d0) v(d1) v(d2) v(d3) v(ua0) v(out) i(vrail)'
EXTRA = b''.join(f' v({key}{i})'.encode() for key in ('bar', 'drv') for i in range(4))


def devices():
    """Expected SPICE name and D, G, S, B nodes of the fixed two-stage inverters."""
    for bit in range(4):
        for stage, drain, gate in (('a', f'bar{bit}', f'd{bit}'), ('b', f'drv{bit}', f'bar{bit}')):
            for kind, source in (('p', 'vdd'), ('n', '0')):
                yield f'XM{kind}{stage}{bit}', (drain, gate, source, source)


def inputs(case, width):
    views, spice = dac.pvt_inputs(case, width)
    # Verify the D/G/S/B orientation used below against the independent SPICE oracle.
    cards = [line.split()[:6] for line in spice.decode('ascii').splitlines() if line.startswith('XM')]
    if cards != [[name, *pins, f'sky130_fd_pr__{name[2]}fet_01v8'] for name, pins in devices()]:
        raise ValueError('unexpected DAC MOS terminal map')

    def probes(data):
        if data.count(SAVE+b'\n') != 1:
            raise ValueError('unexpected DAC probe list')
        return data.replace(SAVE, SAVE+EXTRA)

    key = f'libs/analog/{dac.TB}/{dac.TB}.sch'
    views[key] = probes(views[key])
    return views, probes(spice)


def observe(raw, probe):
    data = raw['data']
    times = data['time']
    channels = {key: values for key, values in data.items() if key != 'time'}
    if (set(channels) != set((SAVE+EXTRA).decode().split()[1:]) or raw['plot'] != 'Transient Analysis'
            or len(times) < 1801 or times[0] != 0 or abs(times[-1]-0.0009) > 1e-12):
        raise ValueError('incomplete terminal voltage traces')
    summarize(times, channels)
    if (any(b-a > 5.001e-7 for a, b in zip(times, times[1:]))
            or any(abs(v*1e9 - probe['case'][1]*1000000) > 0.5 for v in channels['v(vdd)'])):
        raise ValueError('unexpected sample interval or rail in DAC bias sweep')
    ground = [0.0]*len(times)

    def net(name):
        return ground if name == '0' else channels[f'v({name})']

    def extrema(a, b):
        values = [float(x)-float(y) for x, y in zip(net(a), net(b), strict=True)]
        low, high = min(values), max(values)
        return {'min_nv': floor(low*1e9), 'max_nv': ceil(high*1e9),
                'min_at_ps': round(float(times[values.index(low)])*1e12),
                'max_at_ps': round(float(times[values.index(high)])*1e12)}

    rows = {name: {'vds': extrema(d, s), 'vgs': extrema(g, s), 'vbs': extrema(b, s), 'vgd': extrema(g, d)}
            for name, (d, g, s, b) in devices()}
    return {'probe_sha256': digest(probe), 'points': len(times), 'devices': rows}
