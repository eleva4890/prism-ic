"""Bounded, resumable SKY130A characterization of the bundled reference. No chip or verdict."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from adapters.undine import dac, dac_bias as capture
from prism_core import dac_bias
from prism_core.canonical import canonical, digest, fields, hex_digest
from prism_core.dac_work import WIDTHS, pvt_cases, pvt_point, pvt_summary, validate_design
from prism_runtime.documents import load_json, parse_json, parse_quantities
from prism_runtime.scaffold import outside_git
from prism_runtime.undine_phase0 import LOCK, SPEC, inputs

CLI = Path(__file__).resolve().parents[1]
PI = CLI.parent / 'pi-extension/tests/dac-pvt.mjs'


def plan(width=4):
    design = {'schema': 'prism.dac-design/v1', 'work': 'W_dac', 'driver_n_um': width}
    validate_design(design)
    files = inputs(dac)
    spec = parse_json(files[SPEC])
    _, cases = pvt_cases(spec)
    budget = parse_quantities(files['governance/budget.yaml'])
    lock = digest(parse_json(files[LOCK]))
    probes = [{'schema': capture.SCHEMA, 'case': case, 'driver_n_um': width,
               'undine_lock_hash': lock} for case in cases]
    meta = {'design': design, 'design_sha256': digest(design), 'budget_sha256': digest(budget),
            'undine_lock_hash': lock, 'contract_sha256': sha256(files[SPEC]).hexdigest(),
            'spice_sha256': sha256(files['workspace/testbenches/'+dac.SPICE]).hexdigest()}
    return {'contracts': spec, 'budget': budget}, probes, meta


def measure(probe):
    with TemporaryDirectory(prefix='prism-pvt-') as folder:
        root = Path(folder)
        dac.execute(root, CLI, probe)
        return load_json(root / 'DacSample.json')


def sample_identity(probe, sample):
    if sample.get('probe_sha256') != digest(probe):
        raise ValueError('stale DAC job')
    keys = {'probe_sha256', 'run_id', 'netlist_sha256', 'body_sha256', 'raw_sha256', 'metrics'}
    pvt = probe['schema'] == capture.SCHEMA
    fields(sample, keys | {'bias'} if pvt else keys, 'DAC sample')
    if not isinstance(sample['run_id'], str) or not sample['run_id'].strip():
        raise ValueError('invalid DAC job')
    bias = {'bias': dac_bias.inspect(probe, sample['bias'])} if pvt else {}
    return {**bias, 'run_id': sample['run_id'], 'probe_sha256': digest(probe),
            **{k: hex_digest(sample[k], k) for k in ('netlist_sha256', 'body_sha256', 'raw_sha256')}}


def assemble(build, probes, meta, samples):
    if (build, probes, meta) != plan(meta['design']['driver_n_um']):
        raise ValueError('changed DAC PVT plan')
    if len(samples) != len(probes):
        raise ValueError('incomplete PVT matrix')
    indexed = {sample['probe_sha256']: sample for sample in samples}
    # Undine job IDs are local to each isolated project and can collide within a second.
    for key in ('probe_sha256', 'body_sha256', 'raw_sha256'):
        if len({s[key] for s in samples}) != len(probes):
            raise ValueError('duplicate PVT input or measurement')
    if set(indexed) != {digest(p) for p in probes}:
        raise ValueError('unexpected PVT input')
    ordered = [indexed[digest(p)] for p in probes]
    summary = pvt_summary(build, [(p['case'], sample['metrics']) for p, sample in zip(probes, ordered, strict=True)])
    rows = [{**row, **sample_identity(probe, sample)}
            for row, probe, sample in zip(summary['cases'], probes, ordered, strict=True)]
    report = {'schema': 'prism.dac-pvt-diagnostic/v3', 'status': 'diagnostic_only', 'source': 'bundled_reference',
              **meta, **summary, 'cases': rows, 'model_domain': dac_bias.summarize(rows),
              'work_released': False, 'can_promote': False, 'can_tapeout': False}
    # Only the per-job IDs, scratch-path header and raw file fingerprint vary between runs.
    stable = [{k: v for k, v in r.items() if k not in ('run_id', 'netlist_sha256', 'raw_sha256')} for r in rows]
    return {**report, 'comparison_sha256': digest({**report, 'cases': stable})}


def fingerprint(probes, meta):
    extension = PI.parents[1]
    sources = [Path(__file__), PI, PI.with_name('batch-host.mjs'), extension/'functions/batch-host.mjs',
               extension/'functions/parallel.ts', extension/'package-lock.json',
               CLI/'prism_core/dac.py', CLI/'prism_core/dac_work.py',
               CLI/'prism_core/dac_bias.py',
               *sorted((CLI/'adapters/undine').glob('*.py')), dac.VIEWS.parent/'step.sym']
    return digest({'metadata': meta, 'probes': probes, 'sources': [sha256(p.read_bytes()).hexdigest() for p in sources]})


@contextmanager
def checkpoint(path, resume, pin):
    """Only the parent writes a private diagnostic snapshot. Never used by the Work gate."""
    import fcntl
    if path is None:
        yield [], lambda samples: None
        return
    root, _ = outside_git(path)
    if not resume:
        root.mkdir(mode=0o700)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError('expected a private PVT directory')
        state = root/'state.json'
        if resume:
            saved = load_json(state)
            fields(saved, {'input_sha256', 'samples', 'sha256'}, 'PVT state')
            samples = saved['samples']
            if (not isinstance(samples, list) or saved['input_sha256'] != pin
                    or saved['sha256'] != digest([pin, samples])):
                raise ValueError('changed PVT inputs or checkpoint')
        else:
            samples = []

        def save(items):
            temp = root/('.pending-'+uuid4().hex)
            with temp.open('xb') as stream:
                stream.write(canonical({'input_sha256': pin, 'samples': items, 'sha256': digest([pin, items])}))
            temp.replace(state)

        if not resume:
            save([])
        yield samples, save
    finally:
        os.close(fd)


def parallel(indices, lanes, *, suite='pvt', width=4):
    # The bridge accepts only numbered cases, never command strings from a project.
    with TemporaryDirectory(prefix='prism-lanes-') as scratch:
        mode = {'drivers': ['--drivers'], 'pvt': ['--width', str(width)],
                'rail-fixed': ['--rail-fixed', str(width)], 'rail-tracking': ['--rail-tracking', str(width)],
                'stress': ['--stress', str(width)],
                'mismatch': ['--mismatch', str(width)]}[suite]
        cmd = ['node', str(PI), sys.executable, str(lanes), *mode, *map(str, indices)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, cwd=CLI, start_new_session=True,
                                env={**os.environ, 'TMPDIR': scratch})
        try:
            assert proc.stdout is not None
            with proc.stdout:
                for line in proc.stdout:
                    msg = parse_json(line)
                    yield msg['index'], msg['sample']
            if proc.wait():
                raise ValueError('Pi DAC execution interrupted or failed')
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait()


def characterize(lanes=1, cache=None, resume=False, *, width=4):
    if type(lanes) is not int or not 1 <= lanes <= 8 or (resume and cache is None):
        raise ValueError('invalid PVT parallelism or resume directory')
    build, probes, meta = plan(width)
    pin = fingerprint(probes, meta)
    with checkpoint(cache, resume, pin) as (samples, save):
        pending = {digest(p): i for i, p in enumerate(probes)}
        raw, bodies = set(), set()

        def validate(i, sample):
            row = sample_identity(probes[i], sample)
            row.update(pvt_point(build, probes[i]['case'], sample['metrics']))
            if row['raw_sha256'] in raw or row['body_sha256'] in bodies:
                raise ValueError('repeated DAC PVT job or deck')
            raw.add(row['raw_sha256'])
            bodies.add(row['body_sha256'])
            return row

        for sample in samples:
            i = pending.pop(sample['probe_sha256'], None)
            if i is None:
                raise ValueError('unexpected or duplicate cached condition')
            validate(i, sample)
        indices = list(pending.values())
        print(f'PVT requested={len(indices)} reused={len(samples)} parallel={lanes}', file=sys.stderr, flush=True)
        jobs = (parallel(indices, lanes, width=width) if lanes > 1 and indices else
                ((i, measure(probes[i])) for i in indices))
        try:
            for i, sample in jobs:
                if type(i) is not int or i not in indices or pending.pop(digest(probes[i]), None) != i:
                    raise ValueError('unexpected or duplicate PVT condition')
                row = validate(i, sample)
                samples.append(sample)
                save(samples)
                print(f'PVT {len(samples)}/{len(probes)} {row["case"]}', file=sys.stderr, flush=True)
        finally:
            jobs.close()
        if fingerprint(*plan(width)[1:]) != pin:
            raise ValueError('PVT inputs changed during execution')
        return assemble(build, probes, meta, samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--width', type=int, choices=WIDTHS, default=4)
    parser.add_argument('--parallel', type=int, choices=range(1, 9), default=1)
    cache = parser.add_mutually_exclusive_group()
    cache.add_argument('--cache', type=Path)
    cache.add_argument('--resume', type=Path)
    parser.add_argument('--sample', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.sample is not None:
        probes = plan(args.width)[1]
        if not 0 <= args.sample < len(probes) or args.cache or args.resume or args.parallel != 1:
            parser.error('invalid PVT lane')
        result = measure(probes[args.sample])
    else:
        result = characterize(args.parallel, args.cache or args.resume, args.resume is not None, width=args.width)
    print(canonical(result).decode())


if __name__ == '__main__':
    # Convert termination into a normal unwind so the separate Pi process group is stopped.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()
