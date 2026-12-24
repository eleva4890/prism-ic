"""PDK-free reference measurements only. Never execute a chip-supplied netlist."""
from bisect import bisect_right
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, mkdtemp

from prism_core.canonical import canonical, digest
from . import skeleton
from .netlist import equivalent, parse
from adapters.undine import FIXTURES as NATIVE_FIXTURES
from adapters.undine.native import wait_for_run
from adapters.undine.projection import measurements, render_waveform, sampler, summarize

FIXTURES = Path(__file__).with_name('fixtures')
RC = FIXTURES / 'rc'
PROJECT = 'prism-reference'
PROBES = ['v(in)', 'v(out)']


def _inputs(case, ohms, candidate):
    files = {'libs/analog/step/step.sym': (NATIVE_FIXTURES / 'step.sym').read_bytes()}
    if case == 'skeleton' and candidate is None and ohms is None:
        for key in ('qualifier.sv', 'tb_qualifier.sv', 'top.svg'):
            files[key] = (skeleton.MODEL / key).read_bytes()
        tb = (skeleton.MODEL / 'tb_frontend.sch').read_bytes()
        files['libs/analog/tb_frontend/tb_frontend.sch'] = tb.replace(b'__ANALYSIS__', skeleton.ANALYSIS.encode())
        return files, skeleton.DECK, 'tb_frontend', [f's{i}' for i in range(len(skeleton.TIMES_NS))]
    if case != 'rc' or (ohms is not None and (type(ohms) is not int or not 800 <= ohms <= 1400)):
        raise ValueError('expected fixed skeleton or RC with 800–1400 integer ohms')
    for path in sorted((RC / 'libs').rglob('*')):
        if path.suffix in ('.sch', '.sym'):
            files[path.relative_to(RC).as_posix()] = path.read_bytes()
    files['candidate.spice'] = (candidate or RC / 'candidate.spice').read_bytes()
    files['replay.cir'] = (RC / 'replay.cir').read_bytes().split(b'\n', 1)[1]
    if ohms is not None:
        if candidate is not None:
            raise ValueError('choose a resistance or a candidate, not both')
        for key, marker in [('candidate.spice', b'R1 input output 1k'), ('replay.cir', b'R1 OUT IN 1k'),
                            ('libs/analog/rc_filter/rc_filter.sch', b'name=R1 value=1k')]:
            if files[key].count(marker) != 1:
                raise ValueError('ambiguous RC template')
            files[key] = files[key].replace(marker, marker.replace(b'1k', str(ohms).encode()))
    deck = files.pop('replay.cir')
    if not equivalent(parse(files['candidate.spice'].decode(), 'rc_filter'),
                      parse(deck.decode(), 'rc_filter', embedded=True)):
        raise ValueError('candidate is not equivalent to the trusted reference')
    return files, deck, 'tb_rc_filter', ['out_final', 'out_peak']


def _metrics(log, names, files):
    volts = measurements(log.decode(), names)
    values = {name: round(value * 1_000_000) for name, value in volts.items()}
    result = {'measurements_uv': values}
    rtl_log = None
    if 'qualifier.sv' in files:
        result['trace'], rtl_log = skeleton.digital(list(values.values()), files)
    return result, rtl_log


def replay(case, *, ohms=None):
    """Independent ngspice/RTL regression on exactly the trusted circuit body."""
    files, deck, _, names = _inputs(case, ohms, None)
    with TemporaryDirectory(prefix='prism-reference-') as work:
        Path(work, 'fixed.cir').write_bytes(b'* PRISM reference\n' + deck)
        log = subprocess.run(['ngspice', '-n', '-b', 'fixed.cir'], cwd=work, timeout=30,
                             check=True, capture_output=True).stdout
        if not Path(work, 'out.raw').stat().st_size:
            raise ValueError('empty replay')
    return _metrics(log, names, files)[0]


def run(output, case, *, ohms=None, candidate=None):
    """Produce one isolated review bundle, never a Work receipt or an HG approval."""
    from undine.schematics import schematic, xschem
    from undine.server.api import Server
    from undine.simulation.sim import read_raw

    files, body, tb, names = _inputs(case, ohms, candidate)
    output.mkdir(parents=True, exist_ok=True)
    root = Path(mkdtemp(dir=output, prefix='prism-reference-'))
    server = Server(root / 'projects', {}, [], llm_policy='none', job_root=False)
    project = server.store.create(PROJECT)
    project.create_library('analog')
    for key, data in files.items():
        if key.startswith('libs/'):
            dest = project.path / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    lock = json.loads((FIXTURES / 'undine.lock').read_bytes())
    lock_path = project.path / 'undine.lock'
    if json.loads(lock_path.read_bytes()) != lock:
        raise ValueError('unexpected Undine installation')
    if case == 'rc':
        resolver = xschem.SymbolResolver(project.symbol_paths())
        dut = project.library('analog').cell_path('rc_filter', '.sch')
        export = schematic.spice(dut, resolver, server.model_env(project), top_subckt=True)
        if export.warnings or not equivalent(parse(files['candidate.spice'].decode(), 'rc_filter'),
                                             parse(export.text, 'rc_filter', embedded=True)):
            raise ValueError('candidate is not equivalent to the schematic')
    job = server.start_sim(PROJECT, 'analog', tb, timeout_s=30)
    status = wait_for_run(server, job)
    deck = (job.path / 'netlist.cir').read_bytes()
    if (status.get('warnings') or status.get('netlist_warnings') or deck.partition(b'\n')[2] != body
            or status['inputs']['tools']['ngspice'] != lock['tools']['ngspice']
            or json.loads(lock_path.read_bytes()) != lock or any(
                (project.path / k).read_bytes() != v for k, v in files.items() if k.startswith('libs/'))):
        raise ValueError('unexpected executed deck, environment, sources or simulation warnings')
    raw_files = job.raw_files()
    if len(raw_files) != 1 or not 0 < raw_files[0].stat().st_size <= 8 * 1024**2:
        raise ValueError('expected one bounded raw artifact')
    log = (job.path / 'log.txt').read_bytes()
    raw_bytes = raw_files[0].read_bytes()
    raw = read_raw(raw_files[0])
    if not raw['plot'].lower().startswith('transient'):
        raise ValueError('expected transient data')
    times = raw['data']['time'].tolist()
    probes = {name: raw['data'][name].tolist() for name in PROBES}
    summary = summarize(times, probes)
    metrics, rtl_log = _metrics(log, names, files)
    sample = sampler(times, probes)
    actual = ([sample('v(out)', 4900), summary['v(out)']['max']] if case == 'rc'
              else [sample('v(out)', t) for t in skeleton.TIMES_NS])
    if raw_files[0].read_bytes() != raw_bytes or any(
            abs(round(a * 1_000_000) - b) > 1 for a, b in zip(actual, metrics['measurements_uv'].values(), strict=True)):
        raise ValueError('raw and log projections disagree')
    raw_sha = sha256(raw_bytes).hexdigest()
    artifacts = {'simulation.raw': raw_bytes, 'simulation.log': log, 'netlist.cir': deck}
    env = {'schema': 'prism.env/v1', 'domain': 'undine', 'undine_lock_hash': digest(lock)}
    if rtl_log is not None:
        env['iverilog'] = subprocess.check_output(['iverilog', '-V'], text=True, timeout=5).splitlines()[0]
        artifacts.update({'rtl.log': rtl_log, 'top.svg': files['top.svg']})
        ready = '0' + metrics['trace']['ready']
        probes['ready (RTL)'] = [int(ready[bisect_right(skeleton.TIMES_NS, t * 1e9)]) for t in times]
    else:
        artifacts['candidate.spice'] = files['candidate.spice']
    spec = {'schema': 'prism.reference-build/v1', 'domain': 'undine', 'node': case,
            'level': 'L2' if case == 'rc' else 'L1', 'corners': ['nominal'], 'testbench': tb,
            'source_sha256': {k: sha256(v).hexdigest() for k, v in files.items()},
            'deck_body_sha256': sha256(body).hexdigest()}
    record = {'schema': 'prism.reference-measurement/v1', 'domain': 'undine', 'run_id': job.id,
              'build_sha256': digest(spec), 'env_sha256': digest(env), 'raw_sha256': raw_sha,
              'netlist_match': True if case == 'rc' else None, 'sample_count': len(times),
              'summary_uv': {k: {m: round(v * 1_000_000) for m, v in s.items()} for k, s in summary.items()},
              'can_promote': False, **metrics}
    artifacts.update({'BuildSpec.json': canonical(spec), 'EnvDigest.json': canonical(env),
                      'EvidenceRecord.json': canonical(record),
                      'waveform.html': render_waveform(job.id, raw_sha, times, probes).encode()})
    manifest = {'schema': 'prism.review/v1', 'domain': 'undine', 'node': case, 'run_id': job.id,
                'schematics': [f'projects/{PROJECT}/{k}' for k in files if k.endswith('.sch')],
                'waveform': 'waveform.html', 'probes': list(probes), 'changeset_url': None,
                'sha256': {k: sha256(v).hexdigest() for k, v in artifacts.items()}}
    stage = root / '.pending'
    stage.mkdir()
    for key, data in artifacts.items():
        (stage / key).write_bytes(data)
    (stage / 'ReviewManifest.json').write_bytes(canonical(manifest))
    stage.rename(root / 'evidence')
    return root
