"""Offline sensitivity and fixed-seed mismatch studies. No chip inputs, gate evidence or design authority."""
import argparse
from hashlib import sha256

from adapters.undine import dac_stress
from examples import dac_pvt
from prism_core.canonical import canonical, digest
from prism_core.dac_work import WIDTHS, mismatch_summary, transient_point


def plan(width, *, mismatch=False):
    build, _, meta = dac_pvt.plan(width)
    probes = {}
    for case in (dac_stress.PANEL if mismatch else dac_stress.CASES):
        views, deck = dac_stress.inputs(case, width)
        probe = {'schema': dac_stress.SCHEMA, 'driver_n_um': width, 'case': case,
                 'undine_lock_hash': meta['undine_lock_hash']}
        probes[case] = (probe, digest([probe, sha256(deck).hexdigest(),
                                      {k: sha256(v).hexdigest() for k, v in views.items()}]))
    return build, meta, probes


def assemble(width, jobs, *, mismatch=False):
    build, meta, probes = plan(width, mismatch=mismatch)
    if len(probes) != len(jobs) or set(probes) != {key for key, sample in jobs}:
        raise ValueError('expected every fixed transient case exactly once')
    samples = dict(jobs)
    rows = {}
    for case in probes:
        sample = samples[case]
        probe, pin = probes[case]
        identity = dac_pvt.sample_identity(probe, sample)
        metrics = transient_point(build, sample['metrics'])
        if metrics['max_step_ps'] > dac_stress.step_ns(case)*1000:
            raise ValueError('unexpected time resolution')
        rows[case] = {'input_sha256': pin, **identity, **metrics}
    for key in ('raw_sha256', 'body_sha256'):
        # The two TT controls can write byte-identical waveforms within the same second.
        values = [row[key] for name, row in rows.items()
                  if not (name == dac_stress.CONTROL and key == 'raw_sha256' and row[key] == rows['default-50ns'][key])]
        if len(set(values)) != len(values):
            raise ValueError('repeated transient data or deck')
    baseline = rows['default-50ns']
    for row in rows.values():
        row['change_from_baseline'] = {
            'error_uv': row['max_error_uv']-baseline['max_error_uv'],
            'step_uv': row['min_step_uv']-baseline['min_step_uv'],
            'outside_uv_ns': [edge['outside_uv_ns']-base['outside_uv_ns']
                              for edge, base in zip(row['edges'], baseline['edges'], strict=True)]}
    report = {'schema': 'prism.dac-transient-study/v1', 'status': 'diagnostic_only', **meta,
              'source': 'bundled_reference', 'cases': rows, 'baseline': 'default-50ns',
              'can_promote': False, 'can_tapeout': False, 'work_released': False}
    if mismatch:
        control = dac_stress.CONTROL
        draws = {name: samples[name]['metrics'] for name in dac_stress.MISMATCH if name != control}
        summary = mismatch_summary(build, samples['default-50ns']['metrics'], samples[control]['metrics'], draws)
        for name, sample in samples.items():
            rows[name]['measurement_sha256'] = digest(sample['metrics'])
        for name, seed in dac_stress.MISMATCH.items():
            rows[name].update(seed=seed, section='tt' if name == control else 'tt_mm')
        report.update(schema='prism.dac-mismatch-study/v1', mismatch=summary)
        stable = {case: {k: v for k, v in row.items() if k not in ('run_id', 'raw_sha256', 'netlist_sha256')}
                  for case, row in rows.items()}
        report['comparison_sha256'] = digest({**report, 'cases': stable})
    return report


def characterize(width, lanes=1, *, mismatch=False):
    if type(lanes) is not int or not 1 <= lanes <= 8:
        raise ValueError('invalid transient parallelism')
    baseline = plan(width, mismatch=mismatch)
    probes = baseline[2]
    cases = list(probes)
    if lanes == 1:
        jobs = [(case, dac_pvt.measure(probe)) for case, (probe, _) in probes.items()]
    else:
        jobs = []
        suite = 'mismatch' if mismatch else 'stress'
        runs = dac_pvt.parallel(range(len(cases)), lanes, suite=suite, width=width)
        try:
            for i, sample in runs:
                if type(i) is not int or not 0 <= i < len(cases):
                    raise ValueError('unexpected transient index')
                jobs.append((cases[i], sample))
        finally:
            runs.close()
    if plan(width, mismatch=mismatch) != baseline:
        raise ValueError('transient source changed during measurement')
    return assemble(width, jobs, mismatch=mismatch)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, required=True, choices=WIDTHS)
    parser.add_argument('--mismatch', action='store_true', help='fixed SKY130A tt_mm seeds and TT controls')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--lanes', type=int, choices=range(1, 9), default=1)
    group.add_argument('--sample', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.sample is not None:
        probes = plan(args.width, mismatch=args.mismatch)[2]
        if not 0 <= args.sample < len(probes):
            parser.error('unknown transient sample')
        result = dac_pvt.measure(list(probes.values())[args.sample][0])
    else:
        result = characterize(args.width, args.lanes, mismatch=args.mismatch)
    print(canonical(result).decode())
