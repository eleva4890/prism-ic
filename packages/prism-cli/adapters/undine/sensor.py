"""Pinned L1 characterization cell. No chip path or SPICE is passed to Undine."""
from . import FIXTURES
from .projection import measurements, render_waveform
from . import converter, native

RECIPE = 'sensor-dc/v1'
SPICE = 'sensor.spice'
LIB_TOKEN = '@HBT@'
EXTRA_TOOLS = ('iverilog', 'vvp', 'yosys', 'yosys-abc')
EXTRA_ARTIFACTS = ('bits.txt', 'rtl.log', 'mapping.log')

PDK = 'ihp-sg13g2@e73adb404573'
PROJECT = 'sensor-l1'
TB = 'tb_sensor_dc'
CELL = f'libs/analog/{TB}/{TB}.sch'
VIEWS = FIXTURES / 'sensor'
PROBES = ('pl', 'ph', 'nl', 'nh')
OSDI = ('psp103', 'psp103_nqs', 'r3_cmc', 'mosvar', 'cap_cmomi', 'cap_cmomf')
LIB = 'libs.tech/ngspice/models/cornerHBT.lib'


def schematic():
    """Draw the two diode-connected pairs. Zero-volt collector probes separate Ic from Ib."""
    lines = ['v {xschem version=3.4.5 file_version=1.2}', 'G {}', 'K {}', 'V {}', 'S {}', 'E {}']

    def sym(part, x, y, attrs):
        lines.append(f'C {{{part}.sym}} {x} {y} 0 0 {{{attrs}}}')

    def pin(x, y, net):
        sym('devices/lab_pin', x, y, f'name=l{len(lines)} lab={net}')

    def source(kind, x, y, name, value, pos, neg):
        sym('analog/step/step' if kind == 'v' else 'devices/isource', x, y, f'name={name} value={value}')
        pin(x, y-30, pos)
        pin(x, y+30, neg)

    source('v', -200, 0, 'Vrail', '1.08', 'vdd', '0')
    for j, net in enumerate(PROBES):
        x = 320*j
        pnp = net.startswith('p')
        source('i', x+20, -120, 'I'+net, '500n' if net.endswith('l') else '4u', 'vdd', net)
        source('v', x+145, 115, 'Vc'+net, '0', 'c'+net if pnp else net, '0' if pnp else 'c'+net)
        if pnp:
            sym('analog/pnp/pnp', x, 0, f'name=Q{net}')
        else:
            sym('sg13g2_pr/npn13G2', x, 0, f'name=Q{net} model=npn13G2 spiceprefix=X Nx=1 mm_ok=0')
        pin(x-20, 0, '0' if pnp else net)
        pin(x+20, -30, net if pnp else 'c'+net)
        pin(x+20, 30, 'c'+net if pnp else '0')
        if not pnp:
            pin(x+20, 0, '0')
    commands = [f'.lib $::PDK_ROOT/$::PDK/{LIB} hbt_typ', '.dc temp -40 125 1',
                *(f'.meas dc cold_{n} find v({n}) at=-40' for n in PROBES)]
    sym('devices/code_shown', -180, 220, 'name=commands only_toplevel=true value="' + '\n'.join(commands) + '"')
    return ('\n'.join(lines)+'\n').encode()


def execute(root, chip, build=None):
    native.execute('sensor', root, chip, build)


def views():
    return {CELL: schematic(), 'libs/analog/pnp/pnp.sym': (VIEWS / 'pnp.sym').read_bytes(),
            'libs/analog/step/step.sym': (FIXTURES / 'step.sym').read_bytes()}


def _project_dc(raw, log):
    data = raw['data']
    temps = list(range(-40, 126))
    if (raw['plot'] != 'DC transfer characteristic' or data['temp-sweep'].tolist() != temps
            or any(len(x) != len(temps) for x in data.values())):
        raise ValueError('missing DC sweep points')
    volts = {n: data[f'v({n})'].tolist() for n in PROBES}
    scalars = measurements(log.decode(), ['cold_'+n for n in PROBES])
    cold = {n: round(1e6*scalars['cold_'+n]) for n in PROBES}
    rows: list[dict] = []
    for i, temp in enumerate(temps):
        vbe = {n: round(1e6*v[i]) for n, v in volts.items()}
        beta = {}
        for n in PROBES:
            forced = 500_000 if n.endswith('l') else 4_000_000
            ic = round(float(data[f'i(vc{n})'][i])*1e12)
            if not 0 < ic < forced:
                raise ValueError('invalid collector or base current')
            beta[n] = round(1000*ic/(forced-ic))
        if round(float(data['v(vdd)'][i])*1e6) != 1080000:
            raise ValueError('unexpected supply')
        rows.append({'temp_c': temp, 'vbe_uv': vbe, 'beta_eff_milli': beta,
                     'bench_na': round(-float(data['i(vrail)'][i])*1e9)})
    if any(abs(rows[0]['vbe_uv'][n]-cold[n]) > 1 for n in PROBES):
        raise ValueError('raw and .meas differ')
    return rows, cold, volts


def project_run(root, pdk, job, raw_sha, raw, log):
    rows, cold, volts = _project_dc(raw, log)
    summary, streams = converter.sweep(rows)
    digital, artifacts = converter.digital(root, VIEWS, streams, pdk)
    bench = max(r['bench_na'] for r in rows)
    metrics = {'meas_uv': cold, 'dc': rows,
               'anomalies': {'vbe_non_decreasing': sum(a['vbe_uv'][n] <= b['vbe_uv'][n]
                             for a, b in zip(rows, rows[1:]) for n in PROBES)},
               'bench_budget': {'peak_na': bench, 'peak_nw': round(bench*1.08)},
               'behavioral': summary, 'rtl': digital}
    artifacts['WalkingSkeleton.html'] = render_waveform(job, raw_sha, list(range(-40, 126)), volts, dc=True).encode()
    return metrics, artifacts
