"""Flat SKY130A DAC core. Fixed prototype for source-tree diagnostics only."""
import argparse
from hashlib import sha256
from decimal import Decimal
from pathlib import Path
import re

from adapters.undine import dac
from adapters.undine.dac_rc import OBSERVED, testbench
from examples.dac_candidates import checked, plan
from adapters.undine.sky130 import devices, inspect_cell, terminals
from prism_core.dac_layout import PITCH, geometry
from adapters.undine.sky130 import READ, environment, run_magic, run_tool, transient
from adapters.undine.sky130 import compare_lvs, extract_cell
from prism_core.canonical import canonical, digest
from prism_core.dac import electrical
from prism_core.dac_micro import ROUTES, feedback
from prism_core.dac_pex import EXTRACTIONS, compare_replay, rc_cards
from prism_core.dac_work import WIDTHS, pvt_cases, pvt_summary
from prism_runtime.documents import load_json, publish
from prism_runtime.scaffold import outside_git

PINS = 'D0 D1 D2 D3 UA0 VDD VSS'.split()
_LOCATIONS = [(3*i*PITCH+450, -4200) for i in range(4)]
_LOCATIONS += [(3*i*PITCH+1080, 4900+i*180) for i in range(3)] + [(11*PITCH+450, -4200)]
OBSERVE = [(name, x, y) for name, (x, y) in zip(OBSERVED, _LOCATIONS, strict=True)]
PORTS = PINS+OBSERVED


def reference(width):
    """The circuit graph comes from the schematic SPICE, independently of placement."""
    deck = dac.work_inputs(width)[1].decode('ascii')
    cards = []
    for line in deck.splitlines():
        if line.startswith(('XM', 'XR')):
            fields = line.split()
            cards.append(' '.join('VSS' if v == '0' else v.upper() if v in (
                'd0', 'd1', 'd2', 'd3', 'ua0', 'vdd') else v for v in fields))
    return '* independent DAC core\n.subckt dac4 D0 D1 D2 D3 UA0 VDD VSS\n'+'\n'.join(cards)+'\n.ends dac4\n.end\n'


def rc_commands(*, cell='dac4', origin=None, ignore=()):
    # extresist skips resistor-only internal nets without drive points. Mark eight
    # existing metal1 points in the extraction process only. Never re-stream that cell.
    commands = READ.format(cell=cell)+'units internal\nsnap internal\n'
    # The tile is rotated by 180 degrees. Keep diagnostic ports outside Magic's
    # assigned terminal indices (including electrically equivalent outputs).
    for j, (name, x, y) in enumerate(OBSERVE, 8 if origin is None else 101):
        if origin is not None:
            x, y = origin[0]//5-x, origin[1]//5-y
        commands += f'box {x-5} {y-5} {x+5} {y+5}\nlabel {name} center metal1\nport make {j}\n'
    skip = ''.join(f'extresist ignore {{{name}}}\n' for name in ignore)
    return commands+f"""extract all
extresist threshold 0
extresist minresist 10
extresist mindelay 0
extresist simplify on
{skip}extresist all
ext2spice lvs
ext2spice subcircuit top on
ext2spice cthresh 0
ext2spice extresist on
ext2spice -o rc.spice
"""


def collapse_rc(text, *, tile=None):
    """Short only interconnect R and drop C for a second LVS. Never simulate this copy."""
    parent: dict[str, str] = {}

    def root(node):
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    ports, cell = PORTS, 'dac4'
    unused: set[str] = set()
    aliases: set[str] = set()
    translation = {name: name for name in PINS}
    if tile is not None:
        cell = tile['name']
        ports = sorted(tile['pins']) + PORTS[len(PINS):]
        text = text.replace('\n+ ', ' ')
        translation = {**{f'D{i}': f'ui_in[{i}]' for i in range(4)}, 'UA0': 'ua[0]', 'VSS': 'VGND', 'VDD': 'VDPWR'}
        aliases = {name for name, (direction, _, _) in tile['pins'].items() if direction == 'OUTPUT'}
        unused = set(tile['pins']) - set(translation.values()) - aliases
    cards = []
    caps = []
    resistors = []
    for row in rc_cards(text, ports, cell=cell):
        name = row[0]
        if name.startswith('X'):
            cards.append(row)
            continue
        _, a, b, number = row
        value = Decimal(number.removesuffix('f'))
        if value > 10**9:
            raise ValueError('extracted parasitic out of range')
        if name.startswith('C'):
            caps.append((a, b, value))
        else:
            resistors.append((a, value))
            for pin in (a, b):
                parent.setdefault(pin, pin)
            parent[root(a)] = root(b)
    nodes = {pin for card in cards for pin in card[1:terminals(card)+1]}
    # Unused tile stubs may couple capacitively but cannot conduct. Named output
    # ties must each reach the actual ground through the extracted resistance graph.
    required = set(ports) - unused
    endpoints = nodes.union(required, (p for a, b, _ in caps for p in (a, b) if p not in unused))
    if (not any(v for _, _, v in caps) or not endpoints <= parent.keys() or unused.intersection(parent)
            or len({root(p) for p in required - aliases}) != len(PORTS)
            or any(root(p) != root(translation['VSS']) for p in aliases)
            or len({root(p) for p in nodes}) != 23 or len({root(p) for p in parent}) != 23):
        raise ValueError('incomplete or shorted DAC RC network')
    names = {root(translation[p]): p for p in PINS}
    for stub in unused:
        parent[stub] = stub
    out = ['* connectivity check only', '.subckt dac4 '+' '.join(PINS)]
    for card in cards:
        for i in range(1, terminals(card)+1):
            card[i] = names.setdefault(root(card[i]), f'n{len(names)}')
        out.append(' '.join(card))
    # Count a coupling capacitor once; split segments of the same net are not aggressors.
    rails = {root(translation['VDD']), root(translation['VSS'])}
    coupled = [(root(a), root(b), v) for a, b, v in caps
               if root(a) != root(b) and not rails.intersection((root(a), root(b)))]
    output = root(translation['UA0'])
    stats = {'wire_resistors': len(resistors), 'capacitors': len(caps),
             'ua0_max_segment_mohm': round(max(v for a, v in resistors if root(a) == output)*1000),
             'capacitance_zf': round(sum(v for _, _, v in caps)*10**6),
             'signal_coupling_zf': round(sum(v for _, _, v in coupled)*10**6),
             'ua0_coupling_zf': round(sum(v for a, b, v in coupled if output in (a, b))*10**6)}
    return '\n'.join([*out, '.ends dac4', '.end', '']), stats


# Batch script runs under the pinned KLayout Python, independently of Magic.
READBACK = """
import json
from pathlib import Path
import pya

layout = pya.Layout()
layout.read('probe.gds')
cell, = layout.top_cells()
if cell.name != 'dac4' or layout.cells() != 1:
    raise ValueError('expected a flat DAC core')
box = cell.bbox()
def nm(value):
    return round(value*layout.dbu*1000)
labels = [s.text.string for index in layout.layer_indices() for s in cell.shapes(index).each() if s.is_text()]
def region(layer, datatype):
    return pya.Region(cell.begin_shapes_rec(layout.layer(layer, datatype)))
def sizes(polygons):
    return sorted([nm(p.bbox().width()), nm(p.bbox().height())] for p in polygons.each_merged())
result = {'bbox_nm': [nm(box.width()), nm(box.height())], 'labels': sorted(labels),
          'channels_nm': sizes(region(65, 20) & region(66, 20)), 'resistors_nm': sizes(region(66, 13))}
Path('layout.json').write_text(json.dumps(result))
"""


def readback(folder, env, width):
    (folder/'readback.py').write_text(READBACK)
    run_tool(folder, {**env, 'QT_QPA_PLATFORM': 'offscreen'}, ['klayout', '-b', '-r', 'readback.py'])
    data = load_json(folder/'layout.json')
    sizes = sorted([1000, 2000, width*1000, width*2000]*4)
    if (data['labels'] != sorted(PINS) or data['channels_nm'] != [[150, w] for w in sizes]
            or data['resistors_nm'] != [[1410, 40000]]*13):
        raise ValueError('unexpected GDS labels, channels or resistors')
    return data


def simulate_rc(folder, pdk, env, bench, data, mv=1800):
    rc = folder/'rc.spice'
    if rc.read_bytes() != data:
        raise ValueError('changed RC deck before transient')
    record = transient(folder, pdk, env, bench, mv)
    if rc.read_bytes() != data:
        raise ValueError('changed RC deck during transient')
    return record


def extract_rc(folder, pdk, env, gds, ref, bench):
    """Give each extraction a clean process and directory, including the first."""
    folder.mkdir()
    (folder/'probe.gds').write_bytes(gds)
    (folder/'ref.spice').write_text(ref)
    log = run_magic(folder, pdk, env, rc_commands())
    for key in ('extracted', 'output'):
        if re.findall(rf'^Nets {key}: (\d+) ', log, re.M) != ['23']:
            raise ValueError('partial DAC resistance extraction')
    data = (folder/'rc.spice').read_bytes()
    collapsed, counts = collapse_rc(data.decode('ascii'))
    if devices(ref) != devices(collapsed):
        raise ValueError('RC device, dimension or connectivity mismatch')
    (folder/'collapsed.spice').write_text(collapsed)
    compare_lvs(folder, pdk, env, 'dac4', 'collapsed.spice')
    if (folder/'ref.spice').read_text() != ref or (folder/'collapsed.spice').read_text() != collapsed:
        raise ValueError('changed DAC LVS inputs')
    record = simulate_rc(folder, pdk, env, bench, data)
    if (folder/'probe.gds').read_bytes() != gds:
        raise ValueError('changed GDS during RC extraction')
    return data, record, counts


def sweep_rc(folder, pdk, env, width, build, gds, data, record, *, tile=None):
    """Never reuse a core sample for a tile or carry an earlier GDS into a new sweep."""
    nominal, cases = pvt_cases(build['contracts'])
    if (tile is None) != (record is not None):
        raise ValueError('only the core sweep reuses a nominal observation')
    source = (folder/'rc-1' if tile is None else folder)/'rc.spice'

    def verify():
        if source.read_bytes() != data or (folder/'probe.gds').read_bytes() != gds:
            raise ValueError('changed GDS or RC source during PVT')

    for i, case in enumerate(cases):
        verify()
        bench = testbench(width, case, tile=tile)
        if case == nominal and bench != testbench(width, tile=tile):
            raise ValueError('changed DAC nominal stimulus')
        if case == nominal and record is not None:
            point = record
        else:
            target = folder/f'pvt-{i}'
            target.mkdir()
            (target/'rc.spice').write_bytes(data)
            point = simulate_rc(target, pdk, env, bench, data, case[1])
        verify()
        yield {'case': case, 'tb_sha256': sha256(bench.encode()).hexdigest(), 'measurement': point}


def characterize_rc(folder, pdk, env, width, build, gds, data, record):
    """Every point uses the first, LVS-checked RC network. Never mix extractions."""
    inputs = {'gds_sha256': sha256(gds).hexdigest(), 'rc_sha256': sha256(data).hexdigest(),
              'contracts_sha256': digest(build['contracts']), 'budget_sha256': digest(build['budget'])}
    points = list(sweep_rc(folder, pdk, env, width, build, gds, data, record))
    observations = [(p['case'], p['measurement']) for p in points]
    bindings = [{'case': p['case'], 'tb_sha256': p['tb_sha256'],
                 'measurement_sha256': digest(p['measurement'])} for p in points]
    return {**inputs, **pvt_summary(build, observations), 'bindings': bindings, 'scope': 'single_core_extraction'}


def build_gds(folder, pdk, env, width, layout, ref):
    fingerprint = extract_cell(folder, pdk, env, 'dac4', layout, ref)
    shapes = readback(folder, env, width)
    cell = inspect_cell('dac4', ref, (folder/'extract.spice').read_text(), (folder/'pex.spice').read_text())
    gds = (folder/'probe.gds').read_bytes()
    if ((cell['devices'], cell['nets']) != (29, 23) or sha256(gds).hexdigest() != fingerprint
            or (folder/'ref.spice').read_text() != ref):
        raise ValueError('unexpected DAC core or changed GDS/reference')
    return gds, shapes, cell


def measure_core(width, route, *, extractions=None, pvt=False):
    if extractions is not None and (type(extractions) is not int or extractions not in EXTRACTIONS):
        raise ValueError('invalid DAC extraction count')
    layout = geometry(width, route)
    design = {'driver_n_um': width, 'msb_route': route}
    build, probes, pin = plan()
    ref = reference(width)
    bench = testbench(width)
    with environment(probes[width]) as (folder, pdk, env, lock):
        sample = load_json(folder/'DacSample.json')
        identity = checked(width, probes, sample)
        schematic = electrical(build, sample['metrics'])
        gds, shapes, cell = build_gds(folder, pdk, env, width, layout, ref)
        data, record, counts = extract_rc(folder/'rc-1', pdk, env, gds, ref, bench)
        metrics = electrical(build, record)
        physical = feedback(build, metrics, shapes['bbox_nm'], counts)
        report = {'schema': 'prism.dac-core/v1', 'status': 'diagnostic_only', 'driver_n_um': width,
                  'case': ['tt', 1800, 27], 'pdk': lock['pdk_pin']['commit'], 'tools': lock['tools'],
                  'gds_sha256': sha256(gds).hexdigest(), 'reference_sha256': sha256(ref.encode()).hexdigest(),
                  'drc_errors': 0, 'lvs': 'matched', 'devices': cell['devices'], 'nets': cell['nets'],
                  'pins': PINS, 'rc': {**counts, 'sha256': sha256(data).hexdigest(), 'nets': 23,
                                       'lvs': 'matched', 'observation_ports': PORTS[len(PINS):]},
                  'layout': shapes, 'feedback': physical, 'design': design, 'design_sha256': digest(design),
                  'geometry_sha256': sha256(layout.encode()).hexdigest(), 'tb_sha256': sha256(bench.encode()).hexdigest(),
                  'input_sha256': pin, 'schematic_job': identity, 'schematic': schematic,
                  'nominal': metrics, 'work_released': False, 'can_promote': False, 'can_tapeout': False}
        if pvt:
            report['pvt'] = characterize_rc(folder, pdk, env, width, build, gds, data, record)
        if extractions is not None:
            frozen = folder/'frozen'
            frozen.mkdir()
            (frozen/'rc.spice').write_bytes(data)
            replay = simulate_rc(frozen, pdk, env, bench, data)
            runs = [(data, record)]
            for i in range(2, extractions+1):
                deck, observation, _ = extract_rc(folder/f'rc-{i}', pdk, env, gds, ref, bench)
                runs.append((deck, observation))
            rebuilt = folder/'rebuilt'
            rebuilt.mkdir()
            fresh, _, _ = build_gds(rebuilt, pdk, env, width, geometry(width, route), ref)
            report['replay'] = compare_replay(build, PORTS, runs, ((frozen/'rc.spice').read_bytes(), replay),
                                              original_gds=gds, rebuilt_gds=fresh)
        if (folder/'probe.gds').read_bytes() != gds or plan()[2] != pin:
            raise ValueError('DAC inputs or GDS changed during inspection')
        return report, gds


def generate(width, output=None, *, route='direct', extractions=None, pvt=False):
    if output is not None:
        output, _ = outside_git(output)
        if output.exists():
            raise FileExistsError(output)
    report, gds = measure_core(width, route, extractions=extractions, pvt=pvt)
    if output is not None:
        publish(output, {'dac4.gds': gds, 'core.json': canonical(report)})
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, required=True, choices=WIDTHS)
    parser.add_argument('--route', choices=ROUTES, default='direct')
    parser.add_argument('--pvt', action='store_true', help='measure all 27 conditions on the first RC deck')
    parser.add_argument('--extractions', type=int, choices=EXTRACTIONS,
                        help='audit repeated PEX plus one frozen-deck replay, exit 1 on any difference')
    parser.add_argument('--output', type=Path, help='new private directory outside Git')
    args = parser.parse_args()
    result = generate(args.width, args.output, route=args.route, extractions=args.extractions, pvt=args.pvt)
    print(canonical(result).decode())
    if args.extractions is not None and not result['replay']['consistent']:
        raise SystemExit(1)
