"""Source-only DAC cell diagnostics. Never read user-provided layout or SPICE."""
import argparse
from hashlib import sha256
from pathlib import Path
import re

from adapters.undine import dac
from adapters.undine.sky130 import environment, run_tool
from adapters.undine.sky130 import extract_cell, inspect_cell
from prism_core.canonical import canonical
from prism_core.dac_work import WIDTHS
from prism_core.dac_layout import driver, resistor
from prism_runtime.documents import publish
from prism_runtime.scaffold import outside_git

UNIT = 'unit_r'


def reference(width):
    """Select the first bit's device cards directly from the independent schematic oracle."""
    cell = UNIT if width is None else f'driver_{width}'
    deck = dac.work_inputs(4 if width is None else width)[1].decode('ascii')
    names: tuple[str, ...]
    if width is None:
        names = ('XRa0',)
        pins = 'B R1 R2'
        nets = {'drv0': 'R1', 'mid0': 'R2', '0': 'B'}
    else:
        names = ('XMpa0', 'XMna0', 'XMpb0', 'XMnb0')
        pins = 'A Y VDD VSS'
        nets = {'d0': 'A', 'drv0': 'Y', 'vdd': 'VDD', '0': 'VSS', 'bar0': 'internal'}
    cards = []
    for name in names:
        card, = [s.split() for s in deck.splitlines() if s.startswith(name+' ')]
        count = 3 if width is None else 4
        # Device, pins and dimensions only. The physical junctions come from extraction.
        cards.append(' '.join([name, *(nets[k] for k in card[1:count+1]), *card[count+1:]]))
    return f'* DAC reference\n.subckt {cell} {pins}\n'+'\n'.join(cards)+f'\n.ends {cell}\n.end\n'


def transient(root, pdk, env, width):
    """Connect two separately extracted cells in a fixed single-bit testbench."""
    name = f'driver_{width}'
    bench = root/f'{name}.cir'
    bench.write_text(f"""* Bit driver with one high-poly series resistor
.lib "{pdk/dac.LIB}" tt
.include {name}/pex.spice
.include {UNIT}/pex.spice
.temp 27
Vs vdd 0 1.8
Vin a 0 PWL(0 0 50u 0 50.01u 1.8 100u 1.8 100.01u 0)
Xdriver a y vdd 0 {name}
Xunit 0 y out {UNIT}
Cload out 0 50p
Rload out 0 1meg
.tran 50n 150u 0 50n
.meas tran before_v find v(out) at=48u
.meas tran high_v find v(out) at=98u
.meas tran low_v find v(out) at=148u
.end
""")
    log = run_tool(root, env, ['ngspice', '-n', '-b', bench.name])
    values = {}
    for key in ('before', 'high', 'low'):
        v, = re.findall(rf'^{key}_v\s*=\s*(\S+)', log, re.M)
        values[key+'_uv'] = round(1e6*float(v))
    if (not 1_700_000 < values['high_uv'] < 1_810_000 or abs(values['before_uv']) > 100_000
            or abs(values['low_uv']) > 100_000 or re.search(r'(?im)^\s*(error|fatal|warning)', log)):
        raise ValueError('unexpected extracted DAC cell transient')
    return {'driver_n_um': width, **values}


def generate(output=None):
    if output is not None:
        output, _ = outside_git(output)
    with environment() as (root, pdk, env, lock):
        cells = {}
        files = {}
        for width in (None, *WIDTHS):
            name = UNIT if width is None else f'driver_{width}'
            folder = root/name
            folder.mkdir()
            ref = reference(width)
            layout = resistor() if width is None else driver(width)
            fingerprint = extract_cell(folder, pdk, env, name, layout, ref)
            gds = (folder/'probe.gds').read_bytes()
            circuit = (folder/'extract.spice').read_text()
            pex = (folder/'pex.spice').read_text()
            if sha256(gds).hexdigest() != fingerprint:
                raise ValueError('changed GDS after LVS')
            files[name+'.gds'] = gds
            cells[name] = {**inspect_cell(name, ref, circuit, pex), 'gds_sha256': fingerprint,
                           'reference_sha256': sha256(ref.encode()).hexdigest(),
                           'pex_sha256': sha256(pex.encode()).hexdigest(), 'drc_errors': 0, 'lvs': 'matched'}
        results = [transient(root, pdk, env, w) for w in WIDTHS]
        for name, cell in cells.items():
            if sha256((root/name/'pex.spice').read_bytes()).hexdigest() != cell['pex_sha256']:
                raise ValueError('changed extraction during transient')
        report = {'schema': 'prism.dac-cells/v1', 'status': 'diagnostic_only', 'cells': cells,
                  'pdk': lock['pdk_pin']['commit'], 'tools': lock['tools'], 'transients': results,
                  'case': ['tt', 1800, 27], 'work_released': False, 'can_promote': False, 'can_tapeout': False}
        if output is not None:
            publish(output, {**files, 'cells.json': canonical(report)})
        return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='new private directory outside Git')
    print(canonical(generate(parser.parse_args().output)).decode())
