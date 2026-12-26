"""Stage 0: static 4-bit R-2R DAC. Stimuli and switch/load model are bench-only."""
from bisect import bisect_left, bisect_right
from functools import lru_cache
from math import fsum

from . import FIXTURES, native
from .projection import measurements, render_waveform, sampler

PDK = 'sky130A@8afc8346a57f'
RECIPE = 'dac4-tran/v1'
PROJECT = 'dac4-l1'
TB = 'tb_dac4'
VIEWS = FIXTURES / 'dac'
SPICE = 'dac4.spice'
LIB = 'libs.tech/ngspice/sky130.lib.spice'
LIB_TOKEN = '@SKY@'
OSDI = EXTRA_TOOLS = EXTRA_ARTIFACTS = ()
PROBES = ('ua0', 'out')
CODES = (*range(16), 0, 15)
NUMERIC_RECIPE = 'dac4-numerics/v1'
# No simulator options come from the chip or the caller. Vary one axis at a time.
NUMERICS = {f'{method}-{step}ns': (method, step) for method in ('default', 'gear') for step in (500, 50)}


def _stimulus(bit, high):
    points = ['0 0']
    last = '0'
    for i, code in enumerate(CODES):
        level = high if code & (1 << bit) else '0'
        if level != last:
            points.extend((f'{50*i}u {last}', f'{50*i}.01u {level}'))
            last = level
    return 'PWL('+' '.join(points)+')'


def schematic(driver_um=4, *, corner='tt', rail='1.8', temp_c=27):
    lines = ['v {xschem version=3.4.5 file_version=1.2}', 'G {}', 'K {}', 'V {}', 'S {}', 'E {}']

    def sym(part, x, y, attrs):
        lines.append(f'C {{{part}.sym}} {x} {y} 0 0 {{{attrs}}}')

    def pin(x, y, net):
        sym('devices/lab_pin', x, y, f'name=l{len(lines)} lab={net}')

    def two(part, x, y, name, a, b, value):
        sym(part, x, y, f'name={name} value="{value}"')
        pin(x, y-30, a)
        pin(x, y+30, b)

    def unit(x, y, name, a, b):
        sym('sky130_fd_pr/res_high_po_1p41', x, y, f'name=R{name} L=40 mult=1 model=res_high_po_1p41 spiceprefix=X')
        pin(x, y+30, a)
        pin(x, y-30, b)
        pin(x-20, y, '0')

    def inverter(x, y, name, gate, drain, width):
        for kind, rail, sign, w in [('p', 'vdd', -1, 2*width), ('n', '0', 1, width)]:
            model = kind+'fet_01v8'
            cy = y+sign*60
            sym('sky130_fd_pr/'+model, x, cy, f'name=M{kind}{name} model={model} spiceprefix=X L=0.15 W={w} '
                f'nf=1 mult=1 ad={w*29/100} as={w*29/100} pd={2*w+0.58} ps={2*w+0.58} '
                f'nrd={0.29/w} nrs={0.29/w} sa=0 sb=0 sd=0')
            pin(x-20, cy, gate)
            pin(x+20, cy-sign*30, drain)
            pin(x+20, cy+sign*30, rail)
            pin(x+20, cy, rail)

    source = 'analog/step/step'
    two(source, -600, -170, 'Vrail', 'vdd', '0', rail)
    taps = ('tap0', 'tap1', 'tap2', 'ua0')
    for i, tap in enumerate(taps):
        y = 290*i
        two(source, -600, y, f'Vin{i}', f'd{i}', '0', _stimulus(i, rail))
        inverter(0, y, f'a{i}', f'd{i}', f'bar{i}', 1)
        inverter(260, y, f'b{i}', f'bar{i}', f'drv{i}', driver_um)
        unit(540, y, f'a{i}', f'drv{i}', f'mid{i}')
        unit(800, y, f'b{i}', f'mid{i}', tap)
        if i:
            unit(1060, y-145, f's{i}', tap, taps[i-1])
    unit(1060, -145, 't0', 'tap0', 'term')
    unit(1300, -145, 't1', 'term', '0')
    two('devices/capa', 1060, 870, 'Cpath', 'ua0', '0', '5p')
    two('devices/res', 1200, 870, 'Rpath', 'ua0', 'out', '500')
    two('devices/capa', 1340, 870, 'Cload', 'out', '0', '50p')
    two('devices/res', 1480, 870, 'Rload', 'out', '0', '1meg')
    commands = [f'.lib $::PDK_ROOT/$::PDK/{LIB} {corner}', f'.temp {temp_c}', '.tran 0.5u 900u 0 0.5u',
                '.save v(vdd) v(d0) v(d1) v(d2) v(d3) v(ua0) v(out) i(vrail)',
                *(f'.meas tran pad{i} find v(out) at={50*i+48}u' for i in range(len(CODES)))]
    sym('devices/code_shown', -640, 1040, 'name=commands only_toplevel=true value="'+'\n'.join(commands)+'"')
    return ('\n'.join(lines)+'\n').encode()


@lru_cache(maxsize=4)
def _base_spice(driver_um):
    lines = (VIEWS / SPICE).read_bytes().splitlines(keepends=True)
    if driver_um == 2:
        # The 2/4 um devices already exist in the audited deck. Keep connectivity verbatim.
        reference = lines.copy()
        for i, line in enumerate(lines):
            if line.startswith((b'XMpb', b'XMnb')):
                width = b'4' if line.startswith(b'XMpb') else b'2'
                j, = [k for k, ref in enumerate(reference) if ref.startswith((b'XMpa0 ', b'XMnb0 '))
                      and ref.endswith(b' W='+width+b'\n')]
                lines[i] = line.partition(b' W=')[0] + b' W='+width+b'\n'
                lines[i+1:i+4] = reference[j+1:j+4]
    return b''.join(lines)


def _validate_case(case):
    if not isinstance(case, list) or len(case) != 3:
        raise ValueError('expected DAC PVT triple')
    corner, mv, temp = case
    if (corner not in ('tt', 'ss', 'ff') or type(mv) is not int or mv not in (1710, 1800, 1890)
            or type(temp) is not int or temp not in (0, 27, 70)):
        raise ValueError('unsupported SKY130A DAC conditions')
    rail = f'{mv//1000}.{mv%1000:03d}'.rstrip('0')
    return corner, rail, temp


def spice_deck(driver_um, case=None):
    """Build only the independent SPICE deck for a fixed driver width and optional PVT case."""
    if type(driver_um) is not int or driver_um not in (2, 4):
        raise ValueError('unsupported DAC output driver width')
    deck = _base_spice(driver_um)
    if case is None:
        return deck
    corner, rail, temp = _validate_case(case)
    rows = deck.decode('ascii').splitlines(keepends=True)
    for i, line in enumerate(rows):
        if line.startswith(('Vrail ', 'Vin0 ', 'Vin1 ', 'Vin2 ', 'Vin3 ')):
            rows[i] = line.replace(' 1.8', ' '+rail)
        elif line == '.lib @SKY@ tt\n':
            rows[i] = f'.lib @SKY@ {corner}\n'
        elif line == '.temp 27\n':
            rows[i] = f'.temp {temp}\n'
    return ''.join(rows).encode('ascii')


@lru_cache(maxsize=1)
def _step_sym():
    return (FIXTURES / 'step.sym').read_bytes()


def views():
    return {f'libs/analog/{TB}/{TB}.sch': schematic(), 'libs/analog/step/step.sym': _step_sym()}


def pvt_inputs(case, driver_um=4):
    """Vary only the PVT axes of the reference DAC. Keep an independent SPICE oracle."""
    corner, rail, temp = _validate_case(case)
    deck = spice_deck(driver_um, case)
    files = {
        f'libs/analog/{TB}/{TB}.sch': schematic(driver_um, corner=corner, rail=rail, temp_c=temp),
        'libs/analog/step/step.sym': _step_sym(),
    }
    return files, deck


def work_inputs(driver_um):
    """Fixed driver variants. Use the independent SPICE fixture's geometry cards as references."""
    deck = spice_deck(driver_um)
    files = {
        f'libs/analog/{TB}/{TB}.sch': schematic(driver_um),
        'libs/analog/step/step.sym': _step_sym(),
    }
    return files, deck


def solver_view(data, case):
    """Apply the same controlled solver choice to a schematic or to its independent oracle."""
    if case not in NUMERICS:
        raise ValueError('unknown DAC numerical experiment')
    method, step = NUMERICS[case]
    original = b'\n.tran 0.5u 900u 0 0.5u\n'
    tran = original if step == 500 else b'\n.tran 0.5u 900u 0 50n\n'
    if method == 'gear':
        tran = b'\n.options method=gear maxord=2' + tran

    if data.count(original) != 1:
        raise ValueError('unexpected nominal DAC transient directive')
    return data.replace(original, tran)


def numeric_inputs(case, driver_um=4):
    """Derive an isolated diagnostic pair from the two independently authored nominal views."""
    files, original_deck = work_inputs(driver_um)
    key = f'libs/analog/{TB}/{TB}.sch'
    files[key] = solver_view(files[key], case)
    return files, solver_view(original_deck, case)


def numeric_windows(raw, case):
    """Supplementary diagnostics only. Integrate the same linear segments used by the waveform sampler."""
    data = raw['data']
    times = data['time'].tolist()
    current = [-i * 1e12 for i in data['i(vrail)']]
    output = data['v(out)'].tolist()
    sample = sampler(times, {'current': current, 'output': output})
    max_ps = round(max(b-a for a, b in zip(times, times[1:])) * 1e12)
    if max_ps > NUMERICS[case][1]*1000:
        raise ValueError('DAC diagnostic time step exceeded')
    windows = []
    for index, code in enumerate(CODES):
        start = 50*index + 40
        left, right = start/1e6, (start+8)/1e6
        indices = range(bisect_right(times, left), bisect_left(times, right))
        if len(indices) < 2:
            raise ValueError('missing DAC diagnostic interval')
        grid = [left, *(times[i] for i in indices), right]
        points = [current[i] for i in indices]
        series = [sample('current', start*1000), *points, sample('current', (start+8)*1000)]
        mean = fsum((a+b)*(t1-t0)/2 for a, b, t0, t1 in zip(series, series[1:], grid, grid[1:])) / (right-left)
        voltages = [output[i] for i in indices]
        windows.append({'code': code, 'start_us': start, 'interior_points': len(points),
                        'min_pa': round(min(points)), 'max_pa': round(max(points)), 'time_mean_pa': round(mean),
                        'sign_changes': sum(bool(a*b < 0) for a, b in zip(points, points[1:])),
                        'out_span_nv': round((max(voltages)-min(voltages))*1e9)})
    return {'max_step_ps': max_ps, 'windows': windows}


def execute(root, chip, build=None):
    native.execute('dac', root, chip, build)


def project_run(root, pdk, job, raw_sha, raw, log, *, vdd_mv=1800):
    if any(round(v*1e6) != vdd_mv*1000 for v in raw['data']['v(vdd)']):
        raise ValueError('incomplete DAC transient or unexpected rail')
    return project_transfer(job, raw_sha, raw, log, vdd_mv)


def project_transfer(job, raw_sha, raw, log, vdd_mv):
    """Project transfer samples after the calling bench has validated its rail waveform."""
    data = {k: v.tolist() for k, v in raw['data'].items()}
    t = data.pop('time')
    sample = sampler(t, data)
    if (raw['plot'] != 'Transient Analysis' or t[0] != 0 or abs(t[-1]-0.0009) > 1e-12
            or any(b-a > 5.001e-7 for a, b in zip(t, t[1:]))):
        raise ValueError('incomplete DAC transient or unexpected rail')
    scalars = measurements(log.decode(), [f'pad{i}' for i in range(len(CODES))])
    rows = []
    for i, code in enumerate(CODES):
        for delay in (40, 48):
            us = i*50+delay
            bits = [round(sample(f'v(d{bit})', 1000*us)*1e6) for bit in range(4)]
            if bits != [vdd_mv*1000 if code & (1 << bit) else 0 for bit in range(4)]:
                raise ValueError('input code differs from fixed stimulus')
            voltage = sample('v(out)', 1000*us)
            # ngspice prints .meas as %.5e: compare every printed digit, never use it for grading.
            if delay == 48 and float(format(voltage, '.5e')) != scalars[f'pad{i}']:
                raise ValueError('DAC raw and .meas differ')
            rows.append({'code': code, 'us': us, 'out_uv': round(voltage*1e6),
                         'idd_na': round(-sample('i(vrail)', 1000*us)*1e9)})
    measured = [round(v*1e6) for v in scalars.values()]
    # Use every raw point for peak current. The compact human view is sampled at 1 us.
    peak = max(abs(u-v) for u, v in zip(data['v(ua0)'], data['v(out)'], strict=True)) / 500
    grid = range(900)
    traces = {n: [round(sample(f'v({n})', us*1000), 9) for us in grid] for n in PROBES}
    html = render_waveform(job, raw_sha, [us*1e-6 for us in grid], traces)
    return {'samples': rows, 'meas_uv': measured, 'path_abs_peak_na': round(1e9*peak),
            'supply_abs_peak_na': round(max(map(abs, data['i(vrail)']))*1e9)}, {'WalkingSkeleton.html': html.encode()}
