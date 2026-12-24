"""Immutable Phase 0 handoff. The runner never needs Pi credentials or the private narrative."""
from prism_core.attestation import UNDINE_GATE, l1_projection
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest
from prism_core.plan import PLAN_PATH
from prism_core.review import HG1
from . import native_evidence as native, release, undine_phase0 as phase
from .documents import file_hashes, parse_json
from .git_snapshot import Revision, Source, commit_parents, require_external
from .phase0 import propose, require_request_child, submission_data
from .scaffold import OWNER, PROJECT, validate_project

REQUEST = 'governance/hg1-001.json'
PINS = {'contract_sha256', 'environment_sha256', 'manifest_sha256', 'facts_sha256', 'submission_sha256',
        'raw_sha256', 'l1_trace_sha256'}


def repository(recipe):
    names = {phase.dac.RECIPE: 'stage0-dac4', phase.sensor.RECIPE: 'stage1-temperature'}
    if recipe not in names:
        raise ValueError('unsupported Undine CI recipe')
    return f'{OWNER}/prism-{names[recipe]}'


def validate_request(request, ci):
    fields(request, PINS | {'schema', 'domain', 'epoch', 'recipe', 'base_sha', 'engine_sha', 'ci_sha'}, 'Undine HG1')
    if (request['schema'] != 'prism.undine-hg1-request/v1' or request['domain'] != 'undine'
            or type(request['epoch']) is not int or request['epoch'] != 1 or request['ci_sha'] != commit_sha(ci)
            or request['recipe'] not in (phase.dac.RECIPE, phase.sensor.RECIPE)
            or commit_sha(request['engine_sha']) == ci):
        raise ValueError('unexpected Undine HG1 declaration')
    commit_sha(request['base_sha'])
    for key in PINS:
        hex_digest(request[key], key)


def _projection(measurement, facts):
    # Project exactly the bytes already authenticated by the measurement or resume.
    record, raw = measurement
    return l1_projection(facts, record, native.vector_digest(raw, facts['raw_sha256']))


def contract_digest(files):
    return digest(file_hashes({k: v for k, v in files.items() if k != REQUEST}))


def reviewed(root, base, ci, revision, submission, sha256_pin, evidence, manifest_pin):
    if evidence is None or not evidence.is_absolute():
        raise ValueError('original external Undine measurement required')
    require_external(root, evidence)
    files = Revision.at(root, base).read_head()
    config = validate_project(parse_json(files[PROJECT]), ci, mode='undine')
    bench, nodes = phase.validate_inputs(files, config)
    build, env = phase.build_inputs(bench, nodes, files, base, revision, ci)
    answer = submission_data(root, submission, sha256_pin)
    dev_plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
    report, measurement = phase.resume_l1(bench, evidence, manifest_pin, build, env, answer,
                                          plan=dev_plan, models=config['models'])
    if report['status'] != 'pending_external_ci' or report['submission_sha256'] != sha256_pin:
        raise ValueError('Undine HG1 requires the original non-vetoed submission')
    facts = report['facts']
    request = {'schema': 'prism.undine-hg1-request/v1', 'domain': 'undine', 'epoch': 1,
               'recipe': bench.RECIPE, 'base_sha': base, 'engine_sha': revision, 'ci_sha': ci,
               'contract_sha256': contract_digest(files), 'environment_sha256': digest(env),
               'facts_sha256': report['facts_sha256'], 'raw_sha256': facts['raw_sha256'],
               'manifest_sha256': manifest_pin, 'submission_sha256': sha256_pin,
               'l1_trace_sha256': _projection(measurement, facts)}
    validate_request(request, ci)
    return report, request


def request_branch(root, base, epoch, ci, engine, revision, submission, sha256_pin, evidence, manifest_pin, *, branch):
    if epoch != 1 or engine is None:
        raise ValueError('Undine HG1 requires Epoch 1 and an external engine')
    source = Source.open(root, base)
    files = source.read_head()
    release.verify_local(source.root, engine, revision, ci)
    _, request = reviewed(source.root, base, ci, revision, submission, sha256_pin, evidence, manifest_pin)
    return propose(source, files, REQUEST, request, branch)


def diagnose_request(root, merge, files, config, revision):
    # A request is not allowed in a bootstrap, a one-parent checkout, or a design PR.
    parents = commit_parents(root, merge)
    if len(parents) != 2 or len({merge, *parents}) != 3:
        raise ValueError('expected an HG1 request merge')
    base, head = parents
    source = Source.open(root, base)
    if source.head != merge:
        raise ValueError('changed HG1 request merge')
    bench, *_ = _inputs(source, head, files, config, commit_sha(revision))
    return bench


def _inputs(source, head, files, config, revision):
    merge = source.head
    if source.changed_paths() != {REQUEST}:
        raise ValueError('expected only the new Undine Epoch 1 HG1 request')
    require_request_child(source, head, REQUEST)
    request = parse_json(files[REQUEST])
    ci = config['ci_sha']
    validate_request(request, ci)
    # Removing the unique added path yields the exact, previously reviewed base.
    bench, nodes = phase.validate_inputs({k: v for k, v in files.items() if k != REQUEST}, config)
    build, env = phase.build_inputs(bench, nodes, files, merge, revision, ci)
    if (files[REQUEST] != canonical(request) or request['base_sha'] != source.base
            or request['engine_sha'] != revision or request['recipe'] != bench.RECIPE
            or request['contract_sha256'] != contract_digest(files) or request['environment_sha256'] != digest(env)):
        raise ValueError('changed Undine HG1 scope, contract, environment or engine')
    return bench, request, build, env


def verify_merge(source, head, config, revision, output):
    root, merge = source.root, source.head
    with native.replay(source) as (live, files):
        bench, request, build, env = _inputs(source, head, files, config, revision)
        with native.measurement_output(root, output) as work:
            report, _, measurement = phase.measure_l1(bench, root, work, build, env, live, files)
        if (report['status'] != 'ready_for_review'
                or _projection(measurement, report['facts']) != request['l1_trace_sha256']):
            raise ValueError('independent Undine measurement disagrees with the reviewed trace')
    return {'schema': UNDINE_GATE, 'domain': 'undine', 'target': 'pull_request_merge', 'node': HG1,
            'epoch': 1, 'base_sha': source.base, 'head_sha': head, 'merge_sha': merge, 'base_ci_sha': config['ci_sha'],
            'engine_sha': revision, 'request_sha256': digest(request), 'recipe': bench.RECIPE,
            'base_facts_sha256': request['facts_sha256'], **{k: request[k] for k in PINS - {'facts_sha256'}},
            'result': 'Pass', 'failures': [], 'review_authenticated': False, 'can_checkpoint': False,
            'can_freeze': False, 'can_promote': False, 'can_merge': False}
