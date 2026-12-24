"""Repeat a selected schematic PVT point with independent ngspice solver controls. No grading."""
import argparse
from hashlib import sha256

from adapters.undine import dac, dac_bias as capture
from examples import dac_pvt, dac_top
from adapters.undine.sky130 import environment
from prism_core import dac_bias
from prism_core.canonical import canonical, digest
from prism_core.dac_work import WIDTHS, pvt_point
from prism_runtime.documents import load_json

TOLERANCES = {f'{label}{gear}-500ns': (tol, bool(gear)) for label, tol in (('tight', '1e-5'), ('finer', '1e-6'))
              for gear in ('', '-gear')}
CONTROLS = (*dac.NUMERICS, *TOLERANCES)


def control(oracle, mode):
    """No user-specified SPICE. Change only solver directives in a fixed engine deck."""
    if mode in TOLERANCES:
        tol, gear = TOLERANCES[mode]
        options = f'.options reltol={tol} trtol=1' + (' method=gear maxord=2' if gear else '')
        original = b'\n.tran 0.5u 900u 0 0.5u\n'
        if oracle.count(original) != 1:
            raise ValueError('unexpected DAC transient directive')
        data = oracle.replace(original, b'\n'+options.encode()+original)
    else:
        data = dac.solver_view(oracle, mode)
    if not data.endswith(b'.end\n') or data.count(b'\n.end\n') != 1 or b'.control' in data:
        raise ValueError('unexpected DAC bias deck')
    return '* DAC schematic bias check\n'+data[:-5].decode('ascii')+'.control\nrun\nwrite out.raw\nquit\n.endc\n.end\n'


def replay(width, case):
    build, probes, meta = dac_pvt.plan(width)
    _, oracle = capture.inputs(case, width)
    probe, = [item for item in probes if item['case'] == case]
    results = {}
    with environment(probe) as (folder, pdk, env, lock):
        measured = load_json(folder/'DacSample.json')
        identity = dac_pvt.sample_identity(probe, measured)
        for mode in CONTROLS:
            work = folder/mode
            work.mkdir()
            deck = control(oracle, mode)
            values = dac_top.transient(work, pdk, env, deck, case[1], bias_probe=probe)
            bias = dac_bias.inspect(probe, values['bias'])
            step = dac.NUMERICS.get(mode, ('', 500))[1]
            if values['max_step_ps'] > step*1000:
                raise ValueError('unexpected solver time step')
            if mode == 'default-500ns' and (bias != identity['bias'] or measured['metrics'] != values['metrics']):
                raise ValueError('independent SPICE does not reproduce the Undine reference')
            results[mode] = {'input_sha256': sha256(deck.encode()).hexdigest(), 'bias': bias,
                             'max_step_ps': values['max_step_ps'], 'metrics_sha256': digest(values['metrics']),
                             'transfer': pvt_point(build, case, values['metrics']),
                             'model_domain': dac_bias.summarize([{'case': case, 'bias': bias}])}
        if (digest(lock) != probe['undine_lock_hash'] or capture.inputs(case, width)[1] != oracle
                or (build, probes, meta) != dac_pvt.plan(width)):
            raise ValueError('changed DAC source or environment')
    return {'schema': 'prism.dac-bias-study/v1', 'status': 'diagnostic_only', 'case': case, **meta,
            'probe_sha256': digest(probe), 'results': results, 'device_stress': 'Unverified',
            'work_released': False, 'can_promote': False, 'can_tapeout': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, choices=WIDTHS, required=True)
    parser.add_argument('--case', nargs=3, metavar=('CORNER', 'MV', 'CELSIUS'), required=True)
    args = parser.parse_args()
    corner, mv, temp = args.case
    print(canonical(replay(args.width, [corner, int(mv), int(temp)])).decode())
