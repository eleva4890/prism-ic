"""Two pinned Phase 0 benches. No chip-supplied programs, Work passes or G1 state changes."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from adapters.undine import dac, sensor
from prism_core import dac_release, hg2_ci
from prism_core.assurance import independent_reviewer
from prism_core.canonical import canonical, digest, hex_digest
from prism_core.dac import build_spec as dac_build, dac_facts
from prism_core.dag import compile_dag
from prism_core.l1 import validate_record
from prism_core.plan import PLAN_PATH, validate_plan
from prism_core.review import review_result
from prism_core.sensor import build_spec, sensor_facts
from . import native_evidence as native
from .brief import decision_brief
from .documents import file_hashes, parse_dag, parse_json, parse_quantities, publish, read_file, resolve_root, safe_path
from .git_snapshot import Source, git, index_entries, require_external, working_paths
from .scaffold import PROJECT, TEMPLATES, generated, project_config

PROFILES = {dac: TEMPLATES / 'dac', sensor: TEMPLATES / 'sensor'}
SPEC = 'governance/contract.json'
LOCK = 'workspace/undine.lock'
MODELS = {'prism-architect': 'openrouter/google/gemini-4-carbon:high',
          'prism-builder': 'openrouter/google/gemini-4-neon:medium',
          'prism-reviewer': 'openai-codex/gpt-6.3-astra:high'}


def release_workflow(contract, ci):
    # A project-supplied flag must never enable an extra managed workflow.
    if contract is None or contract != read_file(PROFILES[dac]/'contract.json'):
        return {}
    if dac_release.frozen(parse_json(contract)) is None:
        return {}
    from .hg2_ci import caller
    return {hg2_ci.CALLER: caller(ci)}


def inputs(bench):
    profile = PROFILES[bench]
    files = {'governance/'+k: read_file(profile / k)
             for k in ('dag.yaml', 'budget.yaml', 'floorplan.yaml', 'contract.json', 'plan.json')}
    files['governance/passes.json'] = canonical({'schema': 'prism.passes/v1', 'records': {}})
    files['.gitignore'] = b'# Keep all simulation and review output outside the chip.\n'
    files[LOCK] = read_file(bench.VIEWS / 'undine.lock')
    files['workspace/testbenches/'+bench.TB+'.sch'] = bench.schematic()
    files['workspace/testbenches/'+bench.SPICE] = read_file(bench.VIEWS / bench.SPICE)
    if bench is dac:
        if dac_release.frozen(parse_json(files[SPEC])) is not None:
            from .dac_tile import recipe
            recipe(files)
        for key in ('info.yaml', 'src/project.v', 'docs/info.md'):
            files[key] = read_file(profile / Path(key).name)
    else:
        for key in ('sensor.sv', 'tb_sensor.sv'):
            files['workspace/testbenches/'+key] = read_file(bench.VIEWS / key)
    for node in compile_dag(parse_dag(files['governance/dag.yaml'])):
        if node.kind == 'Work':
            files[node.write_scope[0]] = canonical({'work': node.id, 'implemented': False})
    return files


def probe_bench(root, config, bench):
    independent_reviewer(config['models'])
    if (root / '.git').exists():
        require_external(root, Path('/tmp'))
    with TemporaryDirectory(prefix='prism-eda-', dir='/tmp') as work:
        bench.execute(Path(work), root)


def bootstrap(root, config, spec):
    if root.is_relative_to('/mnt/c'):
        raise ValueError('use a dedicated Linux filesystem')
    if spec is not None and spec.is_absolute():
        pin = sha256(read_file(spec)).hexdigest()
        for bench, profile in PROFILES.items():
            if pin == parse_json(read_file(profile / 'contract.json'))['source_sha256']:
                probe_bench(root, config, bench)
                return inputs(bench)
    raise ValueError('expected --spec with a pinned absolute Stage 0 or Stage 1 specification')


def validate_inputs(files, config):
    bench = next((b for b, p in PROFILES.items() if files.get(SPEC) == read_file(p / 'contract.json')), None)
    if bench is None:
        raise ValueError('unknown Phase 0 contract')
    independent_reviewer(config['models'])
    expected = {**inputs(bench), **generated(config, contract=files[SPEC]), PROJECT: canonical(config)+b'\n'}
    if (files.keys() != expected.keys() | {'AGENTS.local.md'} or config['mode'] != 'undine'
            or any(files[k] != v for k, v in expected.items())):
        raise ValueError('unexpected Phase 0 inputs, models, histories or managed bytes')
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    validate_plan(parse_json(files[PLAN_PATH]), nodes, parse_quantities(files['governance/budget.yaml']), epoch=1)
    return bench, nodes


def diagnose(root, config, revision=None):
    if git(root, 'rev-list', '--all', '--max-count=1').strip():
        live = Source.current(root)
        files = live.read_head()
    else:
        live = None
        files = {k: read_file(safe_path(root, k)) for k in working_paths(root)}
        index = index_entries(root)
        if index:
            staged = {name: git(root, 'cat-file', 'blob', oid) for name, oid in index.items()}
            if staged != files:
                raise ValueError('unexpected staged bootstrap')
    # A checkpoint runs on the clean request test merge, never on a design change.
    from .undine_ci import REQUEST, diagnose_request
    if REQUEST in files:
        if live is None:
            raise ValueError('expected a committed HG1 request')
        from prism_core.dac_work import DESIGN
        if DESIGN in files and files[DESIGN] != inputs(dac)[DESIGN]:
            from .undine_work import inputs as work_inputs
            work_inputs(root, live.head, files, revision, config['ci_sha'])
            bench = dac
        else:
            bench = diagnose_request(root, live.head, files, config, revision)
    else:
        bench, _ = validate_inputs(files, config)
    probe_bench(root, config, bench)


def _manifest(bench, build, record, artifacts):
    return {'schema': 'prism.review/v1', 'domain': 'undine', 'node': build['node'], 'gate_type': 'hg1_skeleton',
            'run_id': record['run_id'], 'commit_sha': build['commit_sha'], 'changeset_url': None,
            'metric_delta': None, 'schematics': [bench.TB+'.sch'], 'waveform': 'WalkingSkeleton.html',
            'probes': list(bench.PROBES), 'scratch_only': '../projects/'+bench.PROJECT,
            'sha256': file_hashes(artifacts)}


def _facts(bench, build, record):
    project = dac_facts if bench is dac else sensor_facts
    return project(build, record)


def _dac_numerics(root, work, build, env, source, files):
    """Independent numerical controls, never an HG1 review or a source of submissions."""
    results = {}
    for case in dac.NUMERICS:
        folder = work / case
        folder.mkdir(mode=0o700)
        views, spice = dac.numeric_inputs(case)
        schematic = views[f'libs/analog/{dac.TB}/{dac.TB}.sch']
        probe = {**build, 'schema': 'prism.dac-numerics-build/v1', 'recipe': dac.NUMERIC_RECIPE, 'case': case,
                 'diagnostic_inputs': file_hashes({dac.TB+'.sch': schematic, dac.SPICE: spice})}
        fixed = native.fixed_inputs(dac, probe, env, schematic, spice)
        artifacts = native.measure(dac, root, folder, probe, fixed)
        record = native.read_record(artifacts)
        validate_record(probe, record, 'prism.dac-numerics-evidence/v1')
        if record['case'] != case or source.read_head() != files:
            raise ValueError('changed DAC numerical experiment or source')
        publish(folder / 'evidence', artifacts)
        results[case] = {'run_id': record['run_id'], 'sha256': file_hashes(artifacts), 'windows': record['windows'],
                         'max_step_ps': record['max_step_ps']}
    summary = {'schema': 'prism.dac-numerics/v1', 'domain': 'undine', 'status': 'diagnostic_only',
               'commit_sha': build['commit_sha'], 'nominal_build_sha256': digest(build), 'cases': results,
               'can_promote': False, 'can_checkpoint': False, 'work_released': False, 'g1_frozen': False,
               'can_tapeout': False, 'can_transition': False}
    publish(work / 'summary', {'Numerics.json': canonical(summary)})
    return {**summary, 'summary_sha256': digest(summary)}


def measure_l1(bench, root, work, build, env, source, files, *, models=None):
    fixed = native.fixed_inputs(bench, build, env, bench.schematic(), read_file(bench.VIEWS / bench.SPICE))
    artifacts = native.measure(bench, root, work, build, fixed)
    record = native.read_record(artifacts)
    facts = _facts(bench, build, record)
    report = review_result(facts)
    dev_plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
    report['brief'] = decision_brief(report, plan=dev_plan, models=models)
    if source.read_head() != files:
        raise ValueError('HEAD changed during Phase 0')
    artifacts.update({'MachineFacts.json': canonical(facts), 'review_manifest.md': report['brief']['markdown'].encode()})
    manifest = _manifest(bench, build, record, artifacts)
    publish(work / 'evidence', {**artifacts, 'ReviewManifest.json': canonical(manifest)})
    publish(work / 'dossier', {'HG1_DOSSIER.md': report['brief']['dossier'].encode(),
                               'hg1_manifest.json': canonical(report['brief']['manifest'])})
    report['visuals'] = {'WalkingSkeleton.html': artifacts['WalkingSkeleton.html'].decode()}
    return report, digest(manifest), (record, artifacts['simulation.raw'])


def resume_l1(bench, work, pin, build, env, submission, *, plan=None, models=None):
    folder = resolve_root(work / 'evidence')
    raw = read_file(safe_path(folder, 'ReviewManifest.json'))
    if sha256(raw).hexdigest() != hex_digest(pin, 'external ReviewManifest'):
        raise ValueError('untrusted ReviewManifest')
    keys = (*native.ARTIFACTS, *bench.EXTRA_ARTIFACTS, 'BuildSpec.json', 'EnvDigest.json', bench.TB+'.sch', bench.SPICE,
            'MachineFacts.json', 'review_manifest.md')
    artifacts = {key: read_file(safe_path(folder, key)) for key in keys}
    fixed = native.fixed_inputs(bench, build, env, bench.schematic(), read_file(bench.VIEWS / bench.SPICE))
    record = native.read_record(artifacts)
    if (canonical(_manifest(bench, build, record, artifacts)) != raw
            or any(artifacts[k] != v for k, v in fixed.items())):
        raise ValueError('changed evidence, build or environment')
    facts = _facts(bench, build, record)
    if canonical(facts) != artifacts['MachineFacts.json']:
        raise ValueError('changed facts')
    report = review_result(facts, submission)
    report['brief'] = decision_brief(report, plan=plan, models=models)
    report['visuals'] = {'WalkingSkeleton.html': artifacts['WalkingSkeleton.html'].decode()}
    return report, (record, artifacts['simulation.raw'])


def build_inputs(bench, nodes, files, commit, revision, ci):
    lock = parse_json(files[LOCK])
    env = {'schema': 'prism.env/v1', 'domain': 'undine', 'undine_lock_hash': digest(lock), 'lock': lock}
    builder = dac_build if bench is dac else build_spec
    build = builder(commit, revision, ci, file_hashes(files), digest(lock), parse_json(files[SPEC]),
                    parse_quantities(files['governance/budget.yaml']),
                    parse_quantities(files['governance/floorplan.yaml']), nodes,
                    dev_plan=parse_json(files[PLAN_PATH]))
    return build, env


def review(root, ci, engine, revision, *, output=None, evidence=None, pin=None, submission=None, dac_numerics=False):
    from .doctor import review_preflight
    root = resolve_root(root)
    config = project_config(root, ci)
    if not ci or not engine or not revision or config['mode'] != 'undine':
        raise ValueError('expected Undine project and external release pins')
    if (submission is None and (evidence is not None or pin is not None)) or (
            submission is not None and (not evidence or not pin or output is not None)):
        raise ValueError('submission requires its original evidence directory and external manifest pin only')
    if dac_numerics and (output is None or submission is not None):
        raise ValueError('DAC diagnostics require new --output only, not a submission')
    destination = output or evidence or Path('/tmp')
    if not destination.is_absolute():
        raise ValueError('use external absolute Phase 0 directories')
    require_external(root, destination)
    source = Source.current(root)
    files = source.read_head()
    bench, nodes = validate_inputs(files, config)
    if dac_numerics and bench is not dac:
        raise ValueError('DAC diagnostics require the fixed SKY130A DAC')
    review_preflight(root, config, engine, revision, ci, bench, resume=submission is not None)
    build, env = build_inputs(bench, nodes, files, source.head, revision, ci)
    if submission is None:
        if output:
            work = resolve_root(output)
            work.mkdir(mode=0o700, parents=True, exist_ok=False)
        else:
            work = Path(mkdtemp(prefix='prism-'+bench.PROJECT+'-', dir='/tmp'))
        if dac_numerics:
            return _dac_numerics(root, work, build, env, source, files)
        report, pin, _ = measure_l1(bench, root, work, build, env, source, files, models=config['models'])
    else:
        work = resolve_root(evidence)
        dev_plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
        report, _ = resume_l1(bench, work, pin, build, env, submission, plan=dev_plan, models=config['models'])
    if source.read_head() != files:
        raise ValueError('changed review snapshot')
    report['measurement'] = {'path': str(work), 'manifest_sha256': pin}
    if len(canonical(report)) > 256 * 1024:
        raise ValueError('review payload exceeds RPC budget')
    return report
