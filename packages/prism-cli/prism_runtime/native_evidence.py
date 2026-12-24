"""Shared native measurement files and temporary CI workspace for L1 and DAC Work."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from prism_core.canonical import canonical
from .documents import parse_json, read_file, safe_path
from .git_snapshot import Source, require_external

ARTIFACTS = ('EvidenceRecord.json', 'simulation.raw', 'simulation.log', 'netlist.cir', 'WalkingSkeleton.html')


def fixed_inputs(bench, build, env, schematic, spice):
    return {'BuildSpec.json': canonical(build), 'EnvDigest.json': canonical(env),
            bench.TB+'.sch': schematic, bench.SPICE: spice}


def measure(bench, root, work, build, fixed):
    bench.execute(work, root, build)
    outputs = {k: read_file(safe_path(work, k)) for k in (*ARTIFACTS, *bench.EXTRA_ARTIFACTS)}
    return {**outputs, **fixed}


def read_record(artifacts):
    """Check file bindings here. Core validates the record against the build."""
    record = parse_json(artifacts['EvidenceRecord.json'])
    if (record.get('raw_sha256') != sha256(artifacts['simulation.raw']).hexdigest()
            or record['raw_sha256'].encode() not in artifacts['WalkingSkeleton.html']
            or artifacts['EvidenceRecord.json'] != canonical(record)):
        raise ValueError('raw, waveform or record binding mismatch')
    return record


def vector_digest(raw, raw_sha256):
    # ngspice 47 varies the scratch title, timestamp and command. All descriptors, point
    # counts, axes and binary samples must match, not merely the rounded scalar criteria.
    parts = raw.split(b'\n', 3)
    if (len(parts) != 4 or not all(line.startswith(name) for line, name in zip(parts,
            (b'Title:', b'Date:', b'Command:', b'Plotname:'), strict=True)) or not parts[3].partition(b'Binary:\n')[2]
            or sha256(raw).hexdigest() != raw_sha256):
        raise ValueError('invalid or changed native raw')
    return sha256(parts[3]).hexdigest()


def create_output(root, path):
    if not path.is_absolute():
        raise ValueError('expected a new absolute external output directory')
    require_external(root, path)
    path.mkdir(mode=0o700, parents=True, exist_ok=False)


@contextmanager
def replay(source):
    """Validate the live test merge on both sides of an independent measurement."""
    live = Source.open(source.root, source.head)
    files = live.read_head()
    yield live, files
    if live.read_head() != files:
        raise ValueError('changed Undine test merge')


@contextmanager
def measurement_output(root, output):
    """Allocate only after input validation. Keep requested evidence even if measurement fails."""
    if output is None:
        require_external(root, Path('/tmp'))
        with TemporaryDirectory(prefix='prism-replay-', dir='/tmp') as folder:
            yield Path(folder)
    else:
        create_output(root, output)
        yield output
