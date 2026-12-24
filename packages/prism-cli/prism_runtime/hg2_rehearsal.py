"""One-shot 26e rehearsal. No access to any HG1 ledger or production decision."""
import os
from pathlib import Path

from adapters.undine import dac
from prism_core import dac_rehearsal as policy, dac_submission, hg2_ci as ci
from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from . import dac_rebuild, dac_tile, hg2_ci, release, tt_archive, tt_origin, undine_phase0, undine_work
from .documents import file_hashes, parse_json, read_file, safe_path
from .scaffold import TEMPLATES
from .tt_inspect import Toolchain

BASE = Path('/opt/prism/hg2')


def workflow(engine_sha):
    template = read_file(TEMPLATES/'prism-hg2.yml.in')
    return template.replace(b'__ENGINE_SHA__', commit_sha(engine_sha).encode())


def request_files(request, data):
    """Measure only the canonical design and exact ZIPs in this protected request."""
    policy.validate(request)
    if file_hashes(data) != request['files']:
        raise ValueError('different measurement inputs')
    undine_work.design_bytes(data['design.json'])
    return {'request.json': canonical(request), **data}


def _inputs(folder, expected):
    raw = read_file(safe_path(folder, 'request.json'))
    request = parse_json(raw)
    if canonical(request) != raw or policy.validate(request) != hex_digest(expected, 'request'):
        raise ValueError('untrusted or changed request')
    data = {name: read_file(safe_path(folder, name)) for name in policy.SOURCES}
    request_files(request, data)
    return request, data


def measure(folder, expected, paths, *, run, runner):
    """Only this fresh replay may issue the reference result and its job suffix."""
    request, data = _inputs(folder, expected)
    policy.authorize(request, run, 1, runner)
    installed = undine_phase0.inputs(dac)
    template = safe_path(paths.tools, dac_rebuild.DEF)
    original = read_file(template)
    report, exports = dac_rebuild.inspect(
        data['design.json'], request['files']['design.json'], original, paths,
        expected=request['reference_sha256'], payload=data['submission.zip'], pins=request['pins'])
    if any(exports[key] != data[key] for key in ('test.zip', 'independent-lvs.zip')):
        raise ValueError('independently generated companion ZIP differs')
    if (_inputs(folder, expected) != (request, data) or read_file(template) != original
            or undine_phase0.inputs(dac) != installed):
        raise ValueError('changed request or files during independent measurement')
    lock = digest(parse_json(installed[undine_phase0.LOCK]))
    return policy.proof(request, report, dac_tile.recipe(installed), lock, run, 1, runner)


def _origin(request, data, top):
    pins = request['pins']
    keys = dac_submission.source_paths(top)
    files = tt_archive.artifact(data['submission.zip'], pins, top)
    sources = {dest: files[dest] for dest in keys.values()}
    return tt_origin.observe_reference(data['submission.zip'], pins, request['artifact_repo_id'], sources, top)


def verify(folder, expected, paths, *, runner_id, run, engine_root):
    """Gatekeeper-side independent replay. Every mutable GitHub fact is observed twice."""
    request, data = _inputs(folder, expected)
    grant = policy.authorize(request, run, 1, runner_id)
    engine, revision = request['engine_sha'], request['ci_sha']
    release.identity(folder.resolve(strict=True), engine_root, engine)
    release.locked(engine_root, engine)
    if release.workflow_blob(engine_root, engine, revision, ci.CALLER) != workflow(engine):
        raise ValueError('different rehearsal workflow or engine')
    result, _ = measure(folder, expected, paths, run=run, runner=runner_id)
    original = _origin(request, data, result['projection']['mask']['top'])
    checksum = digest(result)
    first = hg2_ci.observe_reference(request, expected, checksum, grant=grant)
    if _inputs(folder, expected) != (request, data):
        raise ValueError('rehearsal inputs changed during origin verification')
    return {**result, 'origin': original, 'observation': first, 'result_sha256': checksum}


def _context(folder, env):
    expected = env['PRISM_REQUEST_SHA256']
    request, _ = _inputs(folder, expected)
    raw = read_file(safe_path(folder, 'authorization.json'))
    grant = ci.check_assignment(parse_json(raw), expected, request['artifact_run'], rehearsal=True)
    if raw != canonical(grant):
        raise ValueError('noncanonical runner assignment')
    run = grant['run']
    binding = {'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/main',
               'GITHUB_REPOSITORY': request['repo'], 'GITHUB_REPOSITORY_ID': str(request['repo_id']),
               'GITHUB_SHA': request['head'], 'GITHUB_RUN_ID': str(run), 'GITHUB_RUN_ATTEMPT': '1',
               'GITHUB_ACTOR': request['repo'].split('/')[0], 'RUNNER_NAME': 'prism-hg2-'+str(run),
               'PRISM_ENGINE_SHA': request['engine_sha']}
    if any(env.get(k) != v for k, v in binding.items()):
        raise ValueError('job does not match preauthorized single-use rehearsal')
    return request, grant


def main():
    folder = BASE/'input'
    request, grant = _context(folder, os.environ)
    release.identity(folder, BASE/'engine', request['engine_sha'])
    release.locked(BASE/'engine', request['engine_sha'])
    paths = Toolchain(BASE/'venv/bin/python', Path('/opt/prism/undine/.pixi/envs/default/bin/magic'),
                      BASE/'tt', BASE/'pdk', BASE/'klayout.deb')
    _, suffix = measure(folder, grant['request_sha256'], paths, run=grant['run'], runner=grant['runner_id'])
    if _context(folder, os.environ) != (request, grant):
        raise ValueError('rehearsal authorization changed')
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='ascii') as stream:
        stream.write('proof='+suffix+'\n')


if __name__ == '__main__':
    main()
