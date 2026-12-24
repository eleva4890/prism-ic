"""Isolated, single-job Undine runner for the two engine-owned Phase 0 benches."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from prism_core.canonical import canonical, digest


def wait_for_run(server, job):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        status = job.status()
        if status['state'] == 'done':
            return status
        if status['state'] not in ('queued', 'running'):
            raise ValueError(f'Undine simulation {status["state"]}')
        time.sleep(0.1)
    server.jobs.cancel(job)
    raise ValueError('Undine simulation timed out')


def _hash(path):
    return sha256(path.read_bytes()).hexdigest()


def _project(root, bench, views):
    from undine.pdks.pdk import discover
    from undine.pdks.pin import pin_object
    from undine.server.api import Server

    pdk = discover([Path(os.environ['PDK_ROOT'])])[bench.PDK]
    if bench.OSDI:
        rel = Path('build') / pdk.commit / pdk.name / 'osdi'
        store = Path(os.environ['UNDINE_STORE'])
        (store / rel).mkdir(parents=True)
        for key in bench.OSDI:
            name = rel / (key+'.osdi')
            shutil.copyfile(Path(os.environ['PRISM_OSDI_STORE']) / name, store / name)
    server = Server(root / 'projects', {bench.PDK: pdk}, [], llm_policy='none', job_root=False)
    prj = server.store.create(bench.PROJECT, bench.PDK)
    prj.create_library('analog')
    lock = json.loads((prj.path / 'undine.lock').read_bytes())
    if lock['pdk'] != bench.PDK:
        raise ValueError('wrong project PDK')
    lock['pdk_pin'] = pin_object(pdk)
    lock['osdi_sha256'] = {p.name: _hash(p) for p in pdk.osdi_files()}
    lock['tools_sha256'] = {k: _hash(Path(shutil.which(k) or '')) for k in ('ngspice', *bench.EXTRA_TOOLS)}
    for tool in bench.EXTRA_TOOLS:
        if tool != 'yosys-abc':
            lock['tools'][tool] = subprocess.check_output([tool, '-V'], stderr=subprocess.STDOUT, timeout=10,
                                                           text=True).splitlines()[0]
    import undine
    package = Path(undine.__file__).parent
    lock['undine_commit'] = subprocess.check_output(['git', '--no-replace-objects', 'rev-parse', 'HEAD'],
                                                   cwd=package.parents[1], text=True, timeout=10).strip()
    lock['undine_sha256'] = digest({str(p.relative_to(package)): _hash(p) for p in package.rglob('*')
                                   if p.suffix in ('.py', '.so', '.json', '.toml')})
    for key, data in views.items():
        path = prj.path / key
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
    return server, prj, lock


def verify_export(server, project, bench, spice):
    library = str(project.pdk.root / bench.LIB)
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', library):
        raise ValueError('unsafe PDK model path')
    result = server.sim_netlist(project, 'analog', bench.TB)
    expected = spice.decode().replace(bench.LIB_TOKEN, library)
    if result.warnings or result.text.partition('\n')[2] != expected:
        raise ValueError('schematic differs from trusted SPICE')
    return expected


def _worker(name):
    from undine.simulation.sim import read_raw, spiceinit
    from undine.pdks.pin import pin_object
    from . import dac, dac_bias, dac_rail, dac_stress, sensor

    bench = {'dac': dac, 'sensor': sensor}[name]
    root = Path.cwd()
    build = json.load(sys.stdin)
    diagnostic = bench is dac and build is not None and build.get('recipe') == dac.NUMERIC_RECIPE
    work = bench is dac and build is not None and build.get('schema') == 'prism.dac-work-build/v1'
    pvt = bench is dac and build is not None and build.get('schema') == dac_bias.SCHEMA
    variant = bench is dac and build is not None and build.get('schema') == 'prism.dac-driver-probe/v1'
    stress = bench is dac and build is not None and build.get('schema') == dac_stress.SCHEMA
    rail = bench is dac and build is not None and build.get('schema') == dac_rail.SCHEMA
    if rail:
        views, spice = dac_rail.inputs(build['case'], build['driver_n_um'])
    elif stress:
        views, spice = dac_stress.inputs(build['case'], build['driver_n_um'])
    elif variant:
        views, spice = dac.work_inputs(build['driver_n_um'])
    elif pvt:
        views, spice = dac_bias.inputs(build['case'], build['driver_n_um'])
    elif work:
        views, spice = dac.work_inputs(build['design']['driver_n_um'])
    elif diagnostic:
        views, spice = dac.numeric_inputs(build['case'])
        schematic = views[f'libs/analog/{dac.TB}/{dac.TB}.sch']
        if build.get('diagnostic_inputs') != {dac.SPICE: sha256(spice).hexdigest(),
                                              dac.TB+'.sch': sha256(schematic).hexdigest()}:
            raise ValueError('unexpected DAC numerical inputs')
    else:
        views, spice = bench.views(), (bench.VIEWS / bench.SPICE).read_bytes()
    server, project, lock = _project(root, bench, views)
    if lock != json.loads((bench.VIEWS / 'undine.lock').read_bytes()):
        raise ValueError('tool, OSDI, PDK tree or Undine mismatch')
    lock_path = project.path / 'undine.lock'
    lock_path.write_bytes(canonical(lock))
    exported = verify_export(server, project, bench, spice)
    if build is None:
        return  # strict diagnosis: no simulation
    schema = 'prism.dac-numerics-build/v1' if diagnostic else 'prism.l1-build/v1'
    if work:
        schema = 'prism.dac-work-build/v1'
    if pvt or variant or stress or rail:
        keys = {'schema', 'driver_n_um', 'undine_lock_hash'}
        if pvt or stress or rail:
            keys.add('case')
        if set(build) != keys or build['undine_lock_hash'] != digest(lock):
            raise ValueError('unexpected DAC diagnostic inputs')
    elif (build.get('schema') != schema or build.get('level') != ('schematic' if work else 'L1')
          or build.get('domain') != 'undine' or build['undine_lock_hash'] != digest(lock)
          or (not diagnostic and build['recipe'] != bench.RECIPE)):
        raise ValueError('BuildSpec environment or recipe mismatch')
    job = server.start_sim(bench.PROJECT, 'analog', bench.TB, timeout_s=30)
    status = wait_for_run(server, job)
    deck = (job.path / 'netlist.cir').read_bytes()
    expected = exported.removesuffix('.end\n')+'.control\nrun\nwrite out.raw\nquit\n.endc\n.end\n'
    raw_path, = job.raw_files()
    log = (job.path / 'log.txt').read_bytes()
    if (status.get('warnings') or status.get('netlist_warnings') or re.search(rb'(?im)^\s*(warning|error|fatal)', log)
            or status['inputs']['tools']['ngspice'] != lock['tools']['ngspice']
            or (job.path / '.spiceinit').read_text() != spiceinit(project.pdk.osdi_files())
            or deck.partition(b'\n')[2] != expected.encode() or not 0 < raw_path.stat().st_size <= 4*1024**2
            or any((project.path / k).read_bytes() != v for k, v in views.items())):
        raise ValueError('unexpected executed deck, job or environment')
    raw = raw_path.read_bytes()
    raw_sha = sha256(raw).hexdigest()
    traces = read_raw(raw_path)
    if rail:
        metrics = dac_rail.observe(traces, log, build['case'][3])
    elif stress:
        dac_stress.check_seed(log, build['case'])
        windows = dac_stress.observe(traces, build['case'])
        metrics, artifacts = dac.project_transfer(job.id, raw_sha, traces, log, 1800)
        metrics.update(windows)
    else:
        options = {'vdd_mv': build['case'][1]} if pvt else {}
        metrics, artifacts = bench.project_run(root, project.pdk.root, job.id, raw_sha, traces, log, **options)
    if diagnostic:
        metrics.update(dac.numeric_windows(traces, build['case']), case=build['case'])
    if (raw_path.read_bytes() != raw or lock_path.read_bytes() != canonical(lock)
            or pin_object(project.pdk) != lock['pdk_pin']
            or {p.name: _hash(p) for p in project.pdk.osdi_files()} != lock['osdi_sha256']
            or any(_hash(Path(shutil.which(k) or '')) != v for k, v in lock['tools_sha256'].items())):
        raise ValueError('changed raw, PDK or tool during Phase 0')
    if pvt or variant or stress or rail:
        # Diagnostics never produce a review, Work record or receipt.
        sample = {'probe_sha256': digest(build), 'run_id': job.id, 'raw_sha256': raw_sha,
                  'netlist_sha256': sha256(deck).hexdigest(), 'body_sha256': sha256(deck.partition(b'\n')[2]).hexdigest(),
                  'metrics': metrics}
        if pvt:
            sample['bias'] = dac_bias.observe(traces, build)
        (root / 'DacSample.json').write_bytes(canonical(sample))
        return
    record_schema = 'prism.dac-numerics-evidence/v1' if diagnostic else 'prism.l1-evidence/v1'
    if work:
        record_schema = 'prism.dac-work-evidence/v1'
    record = {**metrics, 'schema': record_schema, 'level': build['level'], 'recipe': build['recipe'],
              'domain': 'undine', 'run_id': job.id,
              'commit_sha': build['commit_sha'], 'build_sha256': digest(build), 'env_sha256': digest(lock),
              'netlist_match': True, 'raw_sha256': raw_sha, 'chip_budget': None, 'can_promote': False}
    artifacts.update({'simulation.raw': raw, 'simulation.log': log, 'netlist.cir': deck,
                      'EvidenceRecord.json': canonical(record)})
    for key, data in artifacts.items():
        (root / key).write_bytes(data)


def execute(name, root, chip, build=None):
    """Do not inherit credentials, run chip code or touch the user's Undine projects."""
    if (name not in ('dac', 'sensor') or not root.is_absolute() or root.resolve().is_relative_to(chip)
            or any(root.iterdir()) or not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(root))):
        raise ValueError('expected a fixed bench and clean, external native job directory with a safe SPICE path')

    def external(key):
        path = Path(os.getenv(key, ''))
        if not path.is_absolute() or not path.is_dir() or path.resolve().is_relative_to(chip):
            raise ValueError(f'expected external absolute {key}')
        return path.resolve()

    tools = external('PRISM_UNDINE_ROOT') / '.pixi/envs/default/bin'
    if (tools / 'python').resolve().is_relative_to(chip):
        raise ValueError('expected external native Python')
    env = {'HOME': str(root), 'UNDINE_STORE': str(root / 'store'), 'PDK_ROOT': str(external('PRISM_PDK_ROOT')),
           'PATH': f'{tools}:/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'}
    if name == 'sensor':
        env['PRISM_OSDI_STORE'] = str(external('PRISM_OSDI_STORE'))
    else:
        # Never substitute a generated, pruned model library for the pinned SKY130 deck.
        env['UNDINE_SIM_FULL_MODELS'] = '1'
    code = 'import sys; sys.path.insert(0,sys.argv[1]); from adapters.undine.native import _worker; _worker(sys.argv[2])'
    proc = subprocess.run([tools / 'python', '-IB', '-c', code, str(Path(__file__).resolve().parents[2]), name],
                          input=canonical(build), cwd=root, env=env, capture_output=True, timeout=100)
    if proc.returncode:
        raise ValueError(f'Undine {name} environment or L1 job failed; check pinned PDK, views and tools')
