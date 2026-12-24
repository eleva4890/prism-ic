"""Remeasure a bundled DAC source after each bounded physical revision. No chip or inference."""
import argparse
from hashlib import sha256
from pathlib import Path

from examples import dac_top as top
from examples.dac_candidates import plan
from prism_core.canonical import canonical, digest
from prism_core.dac_micro import MAX_TRIALS, ROUTES, advance, handoff, validate_proposal
from prism_core.dac_work import WIDTHS
from prism_runtime.documents import publish
from prism_runtime.scaffold import outside_git


def pin_inputs():
    # All widths must keep the same stimuli, loads, observations and simulation controls.
    decks = {top.testbench(w) for w in WIDTHS}
    if len(decks) != 1:
        raise ValueError('driver variants changed the DAC testbench')
    return plan()[2], sha256(decks.pop().encode()).hexdigest()


def run(width=4, route='direct', *, limit=MAX_TRIALS, output=None):
    design = {'driver_n_um': width, 'msb_route': route}
    validate_proposal(design)
    if type(limit) is not int or not 1 <= limit <= MAX_TRIALS:
        raise ValueError('invalid DAC trial limit')
    if output is not None:
        output, _ = outside_git(output)
        if output.exists():
            raise FileExistsError(output)
    pin, tb = pin_inputs()
    files = {}
    trials: list[dict] = []
    while True:
        w, path = design['driver_n_um'], design['msb_route']
        core, gds = top.measure_core(w, path)
        if (pin_inputs() != (pin, tb) or core['input_sha256'] != pin or core['tb_sha256'] != tb
                or core['design'] != design or core['design_sha256'] != digest(design)
                or core['geometry_sha256'] != sha256(top.geometry(w, path).encode()).hexdigest()
                or core['gds_sha256'] != sha256(gds).hexdigest()):
            raise ValueError('changed or unbound DAC trial inputs')
        for prev in trials:
            if prev['design']['driver_n_um'] == w and (
                    core['schematic'] != prev['schematic'] or core['reference_sha256'] != prev['reference_sha256']
                    or core['schematic_job']['body_sha256'] != prev['schematic_job']['body_sha256']):
                raise ValueError('non-reproducible DAC schematic')
        trials.append(core)
        files[f'trial-{len(trials)}.gds'] = gds
        reason, candidate = advance(trials, limit)
        if candidate is None:
            break
        design = candidate

    result = {'schema': 'prism.dac-micro/v1', 'status': 'diagnostic_only',
              'input_sha256': pin, 'tb_sha256': tb, 'limit': limit, 'stop': reason, 'trials': trials,
              'm6': handoff(trials, reason), 'work_released': False, 'can_promote': False,
              'can_apply_eco': False, 'can_tapeout': False}
    if output is not None:
        publish(output, {**files, 'micro.json': canonical(result)})
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, choices=WIDTHS, default=4)
    parser.add_argument('--route', choices=ROUTES, default='direct', help='detour starts with a physical stress case')
    parser.add_argument('--max-attempts', type=int, choices=range(1, MAX_TRIALS+1), default=MAX_TRIALS)
    parser.add_argument('--output', type=Path, help='new private directory outside Git')
    args = parser.parse_args()
    report = run(args.width, args.route, limit=args.max_attempts, output=args.output)
    print(canonical(report).decode())
    raise SystemExit(0 if report['stop'] == 'converged' else 1)
