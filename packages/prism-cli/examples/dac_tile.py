"""Build a reference SKY130A 1x2 tile from a generated core and the HG1-pinned DEF."""
import argparse
from hashlib import sha256
from pathlib import Path
from shutil import which
import re

from examples import dac_top as top
from prism_runtime import dac_lvs
from examples.dac_candidates import checked, plan
from adapters.undine.sky130 import environment, run_magic
from adapters.undine.sky130 import EXTRACT, compare_lvs
from prism_core import dac_density, dac_pex
from prism_core.canonical import canonical, digest
from prism_core.dac_work import WIDTHS, area_audit, screen, tile_integration
from prism_core.dac_lvs import PDK
from prism_runtime import dac_physical, tt_density
from prism_core.dac_layout import lef
from prism_runtime.dac_tile import benches, render, tile_inputs
from prism_runtime.documents import load_json, publish, read_file
from prism_runtime.scaffold import outside_git
def reference(width, layout):
    # Only after readback proves all 24 output aliases terminate at VGND. Every other
    # port, including every unused input and analog stub, remains in the reference.
    names = sorted(pin for pin, info in layout['pins'].items() if info[0] != 'OUTPUT')
    mapping = {f'D{i}': f'ui_in[{i}]' for i in range(4)}
    mapping.update(VDD='VDPWR', VSS='VGND', UA0='ua[0]')
    cards = [' '.join(mapping.get(k, k) for k in line.split()) for line in top.reference(width).splitlines()
             if line.startswith('X')]
    name = layout['name']
    return '\n'.join(['* independent DAC tile', '.subckt '+name+' '+' '.join(names), *cards,
                      '.ends '+name, '.end', ''])


def tile_lvs(folder, pdk, env, layout, width):
    name = layout['name']
    ref = reference(width, layout)
    (folder/'ref.spice').write_text(ref)
    circuit, pex = [(folder/file).read_text().replace('\n+ ', ' ') for file in ('extract.spice', 'pex.spice')]
    stats = top.inspect_cell(name, ref, circuit, pex)
    if (stats['devices'], stats['nets'], len(stats['pins'])) != (29, 23, 29):
        raise ValueError('wrong tile device, net or terminal count')
    compare_lvs(folder, pdk, env, name, 'extract.spice')
    if (folder/'ref.spice').read_text() != ref or (folder/'extract.spice').read_text().replace('\n+ ', ' ') != circuit:
        raise ValueError('changed tile LVS input')
    return {'lvs': 'matched', 'devices': stats['devices'], 'active_nets': stats['nets'],
            'terminals_after_ties': len(stats['pins']), 'reference_sha256': sha256(ref.encode()).hexdigest()}


def physical(folder, pdk, env, layout, gds, width):
    folder.mkdir()
    drawing, measured = render(folder, env, layout, gds)
    name = layout['name']
    magic = which('magic', path=env['PATH'])
    if not magic:
        raise ValueError('missing Magic')
    mask = dac_physical.measure(folder/'physical', Path(magic), pdk.parent, PDK, drawing)
    if mask['driver_n_um'] != width or mask['gds_sha256'] != measured['gds_sha256']:
        raise ValueError('different mask or driver during physical verification')
    measured.update(mask=mask, drc_errors=mask['drc_errors'], antenna_errors=mask['antenna_errors'])
    facts = tt_density.measure(folder/'coverage', pdk, env, name, 'gds', drawing)
    clear = dac_density.assess(facts, name, layout['die'], measured['gds_sha256'])
    dac_density.match_routing(clear, measured['areas']['metal_nm2'])
    measured.update(clear_area=facts, clear_area_audit=clear, density=clear['density'])
    run_magic(folder, pdk, env, EXTRACT.format(cell=name))
    measured.update(tile_lvs(folder, pdk, env, layout, width))
    if (folder/'probe.gds').read_bytes() != drawing:
        raise ValueError('changed tile during verification')
    return drawing, measured


def _ground_aliases(folder, pdk, env, layout):
    """Find the 24 redundant ground port aliases so extresist extracts VGND once."""
    cell = layout['name']
    run_magic(folder, pdk, env, top.READ.format(cell=cell)+'extract all\n')
    text = (folder/f'{cell}.ext').read_text(encoding='ascii')
    ground = {'VGND'} | {name for name, (direction, _, _) in layout['pins'].items() if direction == 'OUTPUT'}
    equiv = re.findall(r'^equiv "([^"]+)" "([^"]+)"$', text, re.M)
    canon = {a for a, b in equiv if a in ground and b in ground}
    if len(canon) != 1:
        raise ValueError('expected one canonical ground net in tile extraction')
    root = next(iter(canon))
    aliases = sorted(b for a, b in equiv if a == root and b in ground)
    if set(aliases) | {root} != ground or len(aliases) != 24:
        raise ValueError('incomplete ground port equivalence in tile extraction')
    return aliases


def extract_tile(folder, pdk, env, layout, gds, width):
    """Re-read the final stream. A structural RC audit alone gives no electrical credit."""
    folder.mkdir()
    (folder/'probe.gds').write_bytes(gds)
    aliases = _ground_aliases(folder, pdk, env, layout)
    commands = top.rc_commands(cell=layout['name'], origin=layout['origin'], ignore=aliases)
    log = run_magic(folder, pdk, env, commands)
    for key in ('extracted', 'output'):
        if re.findall(rf'^Nets {key}: (\d+) ', log, re.M) != ['45']:
            raise ValueError('incomplete DAC tile resistance extraction')
    data = (folder/'rc.spice').read_bytes()
    collapsed, stats = top.collapse_rc(data.decode('ascii'), tile=layout)
    ref = top.reference(width)
    if top.devices(ref) != top.devices(collapsed):
        raise ValueError('tile RC device mismatch')
    (folder/'ref.spice').write_text(ref)
    (folder/'collapsed.spice').write_text(collapsed)
    compare_lvs(folder, pdk, env, 'dac4', 'collapsed.spice')
    if ((folder/'probe.gds').read_bytes() != gds or (folder/'rc.spice').read_bytes() != data
            or (folder/'ref.spice').read_text() != ref or (folder/'collapsed.spice').read_text() != collapsed):
        raise ValueError('changed tile RC source or comparison')
    return data, {**stats, 'sha256': sha256(data).hexdigest(), 'gds_sha256': sha256(gds).hexdigest(),
                  'active_nets': 23, 'lvs': 'matched', 'electrical': 'Unverified'}


def integrate(folder, pdk, env, width, build, lock_hash, layout, measured, drawing, data, summary):
    gds = sha256(drawing).hexdigest()
    rc = sha256(data).hexdigest()
    if (measured['gds_sha256'] != gds or summary['gds_sha256'] != gds or summary['sha256'] != rc
            or measured['boundary_nm'] != build['contracts']['die_nm']
            or layout['name'] != build['contracts']['interface']['top']
            or layout['def_sha256'] != build['contracts']['def_sha256']
            or measured['pins'] != 53 or measured['grounded_outputs'] != 24
            or any(row['lvs'] != 'matched' or row['active_nets'] != 23 for row in (measured, summary))
            or measured['metal_connectivity'] != 'matched' or len(layout['pins']) != 53):
        raise ValueError('wrong tile, interface or extracted network')
    scope = {'source': 'full_tile_extraction', 'gds_sha256': gds, 'rc_sha256': rc,
             'design': {'schema': 'prism.dac-design/v1', 'work': 'W_dac', 'driver_n_um': width},
             'areas': measured['areas'], 'plan_sha256': digest(layout), 'undine_lock_hash': lock_hash,
             'contract_sha256': digest(build['contracts']), 'budget_sha256': digest(build['budget'])}
    pin = digest(scope)
    build = {**build, 'tile_benches': benches(build['contracts'])}
    points = top.sweep_rc(folder, pdk, env, width, build, drawing, data, None, tile=layout)
    return tile_integration(build, scope, ({'source_sha256': pin, **p} for p in points))


def repeat_extraction(folder, pdk, env, layout, gds, width, first, count):
    """Measure drift, never select the best extraction or average its resistances."""
    runs = [(folder/'rc', first)]
    for index in range(2, count+1):
        work = folder/f'rc-{index}'
        deck, _ = extract_tile(work, pdk, env, layout, gds, width)
        runs.append((work, deck))
    for work, deck in runs:
        if (work/'probe.gds').read_bytes() != gds or (work/'rc.spice').read_bytes() != deck:
            raise ValueError('changed tile network during replay')
    ports = sorted(layout['pins']) + top.OBSERVED
    return dac_pex.compare_networks(ports, [deck for _, deck in runs], cell=layout['name'])


def generate(width, template, output, *, rc=False, nominal=False, pvt=False, extractions=None):
    if extractions is not None and (type(extractions) is not int or extractions not in dac_pex.EXTRACTIONS
                                    or rc or nominal or pvt):
        raise ValueError('expected only a full-tile replay with 2 to 8 extractions')
    target, _ = outside_git(output)
    if target.exists():
        raise FileExistsError(target)
    layout = tile_inputs(width, read_file(template))
    build, probes, pin = plan()
    name = layout['name']
    abstract = lef(name, layout['pins'], layout['die'])
    with environment(probes[width]) as (folder, pdk, env, lock):
        sample = load_json(folder/'DacSample.json')
        identity = checked(width, probes, sample)
        core, _, _ = top.build_gds(folder, pdk, env, width, top.geometry(width), top.reference(width))
        drawing, measured = physical(folder/'tile', pdk, env, layout, core, width)
        if name != dac_lvs.TOP:
            raise ValueError('unknown independent tile schematic')
        independent, checks = dac_lvs.check_masks(folder/'xschem', pdk, env, width, core, drawing, measured,
                                                  lock, build, sample['metrics'])
        if measured['mask']['extract_sha256'] != independent['files'][name+'/extract.spice']:
            raise ValueError('physical and independent LVS extractions disagree')
        measured['independent_lvs'] = independent
        if rc or nominal or pvt or extractions is not None:
            sub = folder/'rc'
            data, summary = extract_tile(sub, pdk, env, layout, drawing, width)
            if extractions is not None:
                summary['replay'] = repeat_extraction(folder, pdk, env, layout, drawing, width, data, extractions)
            elif pvt:
                integrated = integrate(sub, pdk, env, width, build, digest(lock), layout, measured, drawing, data, summary)
                budget = integrated.pop('budget')
                measured['integration'] = integrated
                summary['electrical'] = integrated['pvt']['electrical_screen']
            elif nominal:
                bench = top.testbench(width, tile=layout)
                projection = top.simulate_rc(sub, pdk, env, bench, data)
                summary.update(electrical=screen(build, projection), tb_sha256=sha256(bench.encode()).hexdigest())
            measured['rc'] = summary
        if not pvt:
            budget = area_audit(build['budget'], measured['areas'])
        if pin != plan()[2] or tile_inputs(width, read_file(template)) != layout:
            raise ValueError('changed DAC tile inputs')
        result = {'schema': 'prism.dac-tile/v2', 'status': 'diagnostic_only', 'driver_n_um': width,
                  'reference_only': build['contracts']['reference_only'], 'pdk': lock['pdk_pin']['commit'],
                  'input_sha256': pin, 'plan_sha256': digest(layout), 'def_sha256': layout['def_sha256'],
                  'schematic_job': identity, 'core_sha256': sha256(core).hexdigest(),
                  'budget': budget,
                  'lef_sha256': sha256(abstract).hexdigest(), **measured,
                  'work_released': False, 'can_promote': False, 'can_tapeout': False}
        publish(target, {name+'.gds': drawing, name+'.lef': abstract, 'independent-lvs.zip': checks,
                         'tile.json': canonical(result)})
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, required=True, choices=WIDTHS)
    parser.add_argument('--template', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--rc', action='store_true', help='extract and audit the complete tile resistance network')
    group.add_argument('--pvt', action='store_true', help='measure all tile conditions and integrate budgets')
    group.add_argument('--nominal-rc', action='store_true', help='also run the full nominal transient')
    group.add_argument('--extractions', type=int, choices=dac_pex.EXTRACTIONS,
                       help='compare independent RC extractions of the identical final tile, without simulation')
    args = parser.parse_args()
    result = generate(args.width, args.template, args.output, rc=args.rc, nominal=args.nominal_rc,
                      pvt=args.pvt, extractions=args.extractions)
    print(canonical(result).decode())
    if args.extractions is not None and not result['rc']['replay']['consistent']:
        raise SystemExit(1)
