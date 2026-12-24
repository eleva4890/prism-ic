"""Derive the complete tile testbench inventory from the installed DAC, before observing results."""
from hashlib import sha256
from pathlib import Path

from adapters.undine import dac_rc
from adapters.undine.sky130 import run_tool
from prism_core import dac_gates, dac_release
from prism_core.dac_layout import placement
from prism_core.canonical import canonical, digest
from prism_core.dac_work import pvt_cases
from .documents import load_json, parse_dag, parse_json, parse_quantities, read_file
from .scaffold import TEMPLATES


def decks(spec):
    # The RC device under test is external. Driver geometry never changes the testbench.
    tile = {'name': spec['interface']['top'], 'pins': {k: [v] for k, v in dac_rc.DIRECTIONS.items()}}
    return [(case, dac_rc.testbench(4, case, tile=tile).encode('ascii')) for case in pvt_cases(spec)[1]]


def benches(spec):
    return [{'case': case, 'tb_sha256': sha256(data).hexdigest()} for case, data in decks(spec)]


def recipe(files):
    spec = parse_json(files['governance/contract.json'])
    build = dict(contracts=spec, budget=parse_quantities(files['governance/budget.yaml']),
                 floorplan=parse_quantities(files['governance/floorplan.yaml']),
                 dag=parse_dag(files['governance/dag.yaml']), tile_benches=benches(spec))
    profile = dac_release.frozen(spec)
    if profile is not None:
        from .tt_origin import caller
        workflow = caller(spec['interface']['top'], rehearsal=False)
        if (sha256(workflow).hexdigest() != profile['target']['submission']['caller_sha256']
                or digest(build['tile_benches']) != profile['tile_benches_sha256']):
            raise ValueError('release differs from installed caller or tile benches')
        build['risk_limits'] = profile['risk_limits']
    dac_gates.validate(build, epoch=1)
    return build


def verify_spec(spec):
    # The approved shuttle can change. This release only implements one electrical recipe.
    installed = parse_json(read_file(TEMPLATES/'dac'/'contract.json'))
    for key in ('l1', 'limits', 'interface', 'architecture', 'post_hg1', 'die_nm', 'def_sha256'):
        if canonical(spec[key]) != canonical(installed[key]):
            raise ValueError('DAC contract differs from the installed measurement recipe')


def verify_recipe(build):
    spec = build['contracts']
    verify_spec(spec)
    if canonical(build['tile_benches']) != canonical(benches(spec)):
        raise ValueError('HG2 testbenches differ from the installed DAC')


def tile_inputs(width, data):
    return placement(width, data, load_json(TEMPLATES/'dac'/'contract.json'),
                     parse_quantities(read_file(TEMPLATES/'dac'/'floorplan.yaml')))


def render(folder, env, layout, gds):
    core, plan = folder/'core.gds', folder/'plan.json'
    core.write_bytes(gds)
    plan.write_bytes(canonical(layout))
    script = Path(__file__).resolve().parents[1]/'adapters/dac_tile_gds.py'
    run_tool(folder, {**env, 'QT_QPA_PLATFORM': 'offscreen'}, ['klayout', '-b', '-r', str(script)])
    drawing = read_file(folder/'probe.gds')
    measured = load_json(folder/'readback.json')
    if (measured['gds_sha256'] != sha256(drawing).hexdigest()
            or read_file(core) != gds or read_file(plan) != canonical(layout)):
        raise ValueError('tile changed after readback')
    return drawing, measured
