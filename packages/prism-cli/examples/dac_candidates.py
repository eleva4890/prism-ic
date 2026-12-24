"""Nominal comparison of two fixed SKY130A drivers. No chip reads, agent calls or Work."""
import argparse
from hashlib import sha256
import signal

from adapters.undine import dac
from examples import dac_pvt
from prism_core.canonical import canonical, digest, fields
from prism_core.dac_work import WIDTHS, compare_drivers, screen
from prism_runtime.documents import parse_json, parse_quantities
from prism_runtime.undine_phase0 import LOCK, SPEC, inputs


def plan():
    files = inputs(dac)
    build = {'contracts': parse_json(files[SPEC]), 'budget': parse_quantities(files['governance/budget.yaml'])}
    lock = digest(parse_json(files[LOCK]))
    probes = {w: {'schema': 'prism.dac-driver-probe/v1', 'driver_n_um': w, 'undine_lock_hash': lock} for w in WIDTHS}
    sources = []
    for w in WIDTHS:
        views, deck = dac.work_inputs(w)
        sources.append([sha256(data).hexdigest() for data in (deck, *[views[k] for k in sorted(views)])])
    pin = digest([build, list(probes.values()), sources])
    return build, probes, pin


def checked(width, probes, sample):
    if type(width) is not int or width not in probes:
        raise ValueError('invalid driver lane')
    identity = dac_pvt.sample_identity(probes[width], sample)
    fields(sample['metrics'], {'samples', 'meas_uv', 'path_abs_peak_na', 'supply_abs_peak_na'}, 'DAC metrics')
    return {'driver_n_um': width, **identity}


def compare(build, probes, jobs):
    identities: dict[int, dict] = {}
    records = {}
    for width, sample in jobs:
        identity = checked(width, probes, sample)
        if width in records or any(identity[key] == item[key] for item in identities.values()
                                   for key in ('body_sha256', 'raw_sha256', 'netlist_sha256')):
            raise ValueError('duplicate driver or measurement')
        identities[width] = identity
        records[width] = sample['metrics']
    return {**compare_drivers(build, records), 'jobs': [identities[w] for w in WIDTHS]}


def run(current=4, *, benchmark=False, lanes=2, remaining=2, veto=False):
    if (type(current) is not int or current not in WIDTHS or type(lanes) is not int or lanes not in (1, 2)
            or type(remaining) is not int or remaining < 0 or type(veto) is not bool or type(benchmark) is not bool):
        raise ValueError('invalid DAC diagnostic request')
    build, probes, pin = plan()
    result = {'schema': 'prism.dac-drivers/v1', 'status': 'diagnostic_only', 'input_sha256': pin,
              'mode': 'benchmark' if benchmark else 'remeasure', 'case': ['tt', 1800, 27],
              'redesign_inferences': 0, 'can_promote': False, 'can_tapeout': False, 'work_released': False,
              'suggested_um': None, 'pareto_um': [], 'candidates': [], 'jobs': []}
    if not benchmark:
        sample = dac_pvt.measure(probes[current])
        identity = checked(current, probes, sample)
        baseline = screen(build, sample['metrics'])
        result['baseline'] = {**identity, **baseline}
    if veto:
        result['reason'] = 'vetoed'
    elif not benchmark and not baseline['failures']:
        result['reason'] = 'baseline_passed'
    elif remaining < len(WIDTHS):
        result['reason'] = 'budget_exhausted'
    else:
        jobs = (dac_pvt.parallel(WIDTHS, lanes, suite='drivers') if lanes == 2 else
                ((w, dac_pvt.measure(probes[w])) for w in WIDTHS))
        try:
            batch = compare(build, probes, jobs)
        finally:
            jobs.close()
        if not benchmark:
            repeated, = [r for r in batch['candidates'] if r['driver_n_um'] == current]
            if repeated != {'driver_n_um': current, **baseline}:
                raise ValueError('non-reproducible baseline measurement')
        result.update(batch)
    if plan()[2] != pin:
        raise ValueError('DAC comparison inputs changed')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--current', type=int, choices=WIDTHS, default=4)
    mode.add_argument('--compare', action='store_true', help='benchmark both widths independently of the current design')
    mode.add_argument('--sample', type=int, choices=WIDTHS, help=argparse.SUPPRESS)
    parser.add_argument('--parallel', type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    if args.sample is not None:
        report = dac_pvt.measure(plan()[1][args.sample])
    else:
        report = run(args.current, benchmark=args.compare, lanes=args.parallel)
    print(canonical(report).decode())


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()
