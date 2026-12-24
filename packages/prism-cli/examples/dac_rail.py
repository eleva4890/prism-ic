"""Isolated supply/load characterization of the bundled DAC. No receipt, freeze or sign-off."""
import argparse
from hashlib import sha256

from adapters.undine import dac_rail as bench
from examples import dac_pvt
from prism_core import dac_rail
from prism_core.canonical import canonical, digest
from prism_core.dac_work import WIDTHS
from prism_runtime.documents import file_hashes


def plan(width, logic):
    build, _, meta = dac_pvt.plan(width)
    probes = []
    for case in dac_rail.cases(build['contracts'], logic):
        views, deck = bench.inputs(case, width)
        probe = {'schema': bench.SCHEMA, 'case': case, 'driver_n_um': width, 'undine_lock_hash': meta['undine_lock_hash']}
        probes.append((probe, digest([probe, file_hashes(views), sha256(deck).hexdigest()])))
    return build, meta, probes


def assemble(width, jobs, logic):
    build, meta, probes = plan(width, logic)
    if (len(jobs) != len(probes) or any(type(i) is not int for i, _ in jobs)
            or {i for i, _ in jobs} != set(range(len(probes)))):
        raise ValueError('expected each fixed supply/load case exactly once')
    samples = dict(jobs)
    rows = []
    for index, (probe, pin) in enumerate(probes):
        sample = samples[index]
        identity = dac_pvt.sample_identity(probe, sample)
        facts = dac_rail.inspect(build, probe['case'], sample['metrics'])
        rows.append({**identity, 'input_sha256': pin, **sample['metrics'], **facts})
    for key in ('raw_sha256', 'body_sha256'):
        if len({row[key] for row in rows}) != len(rows):
            raise ValueError('repeated supply sweep deck or waveform')
    result = {'schema': 'prism.dac-rail-study/v1', 'status': 'diagnostic_only', **meta,
              'source': 'bundled_reference', 'logic': logic, 'cases': rows, 'can_promote': False, 'work_released': False,
              'can_tapeout': False, 'device_stress': 'Unverified'}
    stable = [{k: v for k, v in row.items() if k not in ('run_id', 'raw_sha256', 'netlist_sha256')} for row in rows]
    return {**result, 'comparison_sha256': digest({**result, 'cases': stable})}


def characterize(width, logic, lanes=1):
    if type(lanes) is not int or not 1 <= lanes <= 8:
        raise ValueError('invalid supply measurement parallelism')
    initial = plan(width, logic)
    probes = initial[2]
    if lanes == 1:
        jobs = [(i, dac_pvt.measure(probe)) for i, (probe, _) in enumerate(probes)]
    else:
        jobs = list(dac_pvt.parallel(range(len(probes)), lanes, suite='rail-'+logic, width=width))
    if initial != plan(width, logic):
        raise ValueError('supply experiment inputs changed')
    return assemble(width, jobs, logic)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, required=True, choices=WIDTHS)
    parser.add_argument('--logic', required=True, choices=('fixed', 'tracking'))
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--lanes', type=int, choices=range(1, 9), default=1)
    group.add_argument('--sample', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.sample is None:
        report = characterize(args.width, args.logic, args.lanes)
    else:
        probes = plan(args.width, args.logic)[2]
        if not 0 <= args.sample < len(probes):
            parser.error('unknown supply case')
        report = dac_pvt.measure(probes[args.sample][0])
    print(canonical(report).decode())
