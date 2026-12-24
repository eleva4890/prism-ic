"""Supplemental transient and fixed-seed mismatch experiments. Never Work evidence."""
from bisect import bisect_left, bisect_right
from math import fsum
import re

from . import dac
from .projection import sampler

SCHEMA = 'prism.dac-transient-probe/v1'
EVENTS = (8, 16, 17)
CASES = ('default-50ns', 'default-500ns', 'gear-50ns', 'gear-500ns', 'load-10pf', 'load-10meg',
         'overload-100pf', 'late-msb', 'late-msb-gear', 'late-low-bits', 'rail-dip',
         'long-msb-unit', 'long-msb-nfet')

# Select the complete panel before measuring. A seeded TT control must reproduce the unseeded run.
SEEDS = tuple(17011 + 22*i for i in range(16))
CONTROL = 'seed-control'
MISMATCH = {CONTROL: SEEDS[0], **{f'tt_mm-{seed}': seed for seed in SEEDS}}
PANEL = ('default-50ns', *MISMATCH)


def check_seed(log, case):
    expected = [str(MISMATCH[case])] if case in MISMATCH else []
    found = re.findall(r'^Seed value for random number generator is set to (.*)$', log.decode(), re.M)
    if found != expected:
        raise ValueError('missing, repeated or incorrect simulator seed')


def step_ns(case):
    return dac.NUMERICS.get(case, ('default', 50))[1]


def _delayed(case, bit):
    return (case in ('late-msb', 'late-msb-gear') and bit == 3) or (case == 'late-low-bits' and bit < 3)


def _change(text, old, new):
    if text.count(old) != 1:
        raise ValueError('unexpected DAC source for single-factor experiment')
    return text.replace(old, new)


def inputs(case, width):
    if case not in CASES and case not in MISMATCH:
        raise ValueError('unknown transient experiment')
    solver = 'gear-50ns' if case == 'late-msb-gear' else 'default-50ns'
    views, original = dac.numeric_inputs(case if case in dac.NUMERICS else solver, width)
    key = f'libs/analog/{dac.TB}/{dac.TB}.sch'
    schematic, spice = views[key].decode('ascii'), original.decode('ascii')

    def both(left, right, before, after):
        nonlocal schematic, spice
        schematic = _change(schematic, left+before, left+after)
        spice = _change(spice, right+before, right+after)

    if case in MISMATCH:
        section = 'tt' if case == CONTROL else 'tt_mm'
        option = f'.option seed={MISMATCH[case]} seedinfo\n'

        def seeded(text, library):
            return _change(text, library+' tt\n', option+library+' '+section+'\n')
        schematic = seeded(schematic, f'.lib $::PDK_ROOT/$::PDK/{dac.LIB}')
        spice = seeded(spice, '.lib @SKY@')
    elif case in ('load-10pf', 'overload-100pf'):
        both('name=Cload value="', 'Cload out 0 ', '50p', '10p' if case == 'load-10pf' else '100p')
    elif case == 'load-10meg':
        both('name=Rload value="', 'Rload out 0 ', '1meg', '10meg')
    elif case == 'long-msb-unit':
        both('name=Ra3 L=', 'XRa3 drv3 mid3 0 sky130_fd_pr__res_high_po_1p41 L=', '40 ', '40.4 ')
    elif case == 'long-msb-nfet':
        both('name=Mnb3 model=nfet_01v8 spiceprefix=X L=',
             'XMnb3 drv3 bar3 0 0 sky130_fd_pr__nfet_01v8 L=', '0.15 ', '0.155 ')
    elif case == 'rail-dip':
        edges = ' '.join(f'{us}u 1.8 {us}.01u 1.71 {us+2}u 1.71 {us+2}.01u 1.8'
                         for us in (400, 800, 850))
        both('name=Vrail value="', 'Vrail vdd 0 ', '1.8', f'PWL(0 1.8 {edges})')
    elif case in ('late-msb', 'late-msb-gear', 'late-low-bits'):
        for bit in range(4):
            if not _delayed(case, bit):
                continue
            original_pwl = dac._stimulus(bit, '1.8')
            delayed = original_pwl
            for us in (400, 800, 850):
                old = '1.8' if dac.CODES[us//50-1] & (1 << bit) else '0'
                delayed = _change(delayed, f'{us}u {old} {us}.01u', f'{us}.02u {old} {us}.03u')
            both(f'name=Vin{bit} value="', f'Vin{bit} d{bit} 0 ', original_pwl, delayed)

    views[key] = schematic.encode('ascii')
    return views, spice.encode('ascii')


def positive_area(a, b, dt):
    """Exact integral of max(0, linear segment) including intra-step zero crossings."""
    if a <= 0 and b <= 0:
        return 0.0
    if a >= 0 and b >= 0:
        return (a+b)*dt/2
    return max(a, b)**2 * dt / (2*abs(a-b))


def excursion(times_ns, values_uv):
    low, high = sorted((values_uv[0], values_uv[-1]))
    area = fsum(positive_area(a-high, b-high, end-start) + positive_area(low-a, low-b, end-start)
                for a, b, start, end in zip(values_uv, values_uv[1:], times_ns, times_ns[1:]))
    return {'from_uv': round(values_uv[0]), 'to_uv': round(values_uv[-1]),
            'above_uv': round(max(values_uv)-high), 'below_uv': round(low-min(values_uv)),
            'outside_uv_ns': round(area)}


def expected_rail(case, ns):
    if case == 'rail-dip':
        for event in EVENTS:
            dt = ns - 50000*event
            if 0 <= dt <= 2010:
                return 1800000 - 9000 * min(10, dt, 2010-dt)
    return 1800000


def observe(raw, case):
    data = {k: v.tolist() for k, v in raw['data'].items()}
    times = data.pop('time')
    sample = sampler(times, data)
    step = step_ns(case)
    max_ps = round(max(b-a for a, b in zip(times, times[1:]))*1e12)
    if ((case not in CASES and case not in MISMATCH) or max_ps > step*1000
            or any(abs(v*1e6 - expected_rail(case, t*1e9)) > 0.5
                   for t, v in zip(times, data['v(vdd)'], strict=True))):
        raise ValueError('unexpected transient experiment step or supply')
    results = []
    for index in EVENTS:
        t0 = index*50000
        for delay in (0, 10, 2000, 2010):
            if round(sample('v(vdd)', t0+delay)*1e6) != expected_rail(case, t0+delay):
                raise ValueError('supply transient missing')
        for bit in range(4):
            edge = t0 + (20 if _delayed(case, bit) else 0)
            for ns, code in ((edge, dac.CODES[index-1]), (edge+10, dac.CODES[index])):
                if round(sample(f'v(d{bit})', ns)*1e6) != (1800000 if code & (1 << bit) else 0):
                    raise ValueError('wrong relative input edge')
        t1 = t0+40000
        first, stop = bisect_right(times, t0/1e9), bisect_left(times, t1/1e9)
        grid = [t0, *(t*1e9 for t in times[first:stop]), t1]
        out = [sample('v(out)', t0), *data['v(out)'][first:stop], sample('v(out)', t1)]
        results.append({'codes': [dac.CODES[index-1], dac.CODES[index]],
                        **excursion(grid, [v*1e6 for v in out])})
    return {'edges': results, 'max_step_ps': max_ps}
