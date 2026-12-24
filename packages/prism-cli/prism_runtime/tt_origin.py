"""Prepare custom_gds source trees and verify GitHub origins via GET. Never dispatch or sign."""
from functools import cache
from hashlib import sha256

from prism_core import dac_submission as policy, tt_origin as origin
from prism_core.attestation import positive_id
from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from . import github
from .documents import file_hashes, publish, read_file
from .scaffold import OWNER, outside_git
from .tt_archive import pack, reference, submission_bytes, verify_payload


def caller(top, *, rehearsal):
    checkout, build = origin.STEPS['gds']
    check, = origin.STEPS['precheck']
    return f"""name: DAC {"reference" if rehearsal else "submission"}
on: workflow_dispatch
permissions:
  contents: read

jobs:
  gds:
    runs-on: ubuntu-24.04
    steps:
      - name: {checkout}
        uses: actions/checkout@{origin.CHECKOUT}
        with:
          persist-credentials: false
      - name: {build}
        uses: TinyTapeout/tt-gds-action/custom_gds@{policy.ACTION}
        with:
          pdk: sky130A
          top_module: {top}
          gds_path: gds/{top}.gds
          lef_path: lef/{top}.lef
          verilog_path: src/project.v
          tools-ref: {policy.TOOLS}
  precheck:
    needs: gds
    runs-on: ubuntu-24.04
    steps:
      - name: {check}
        uses: TinyTapeout/tt-gds-action/precheck@{policy.ACTION}
        with:
          tools-ref: {policy.TOOLS}
""".encode()


def _inputs(args):
    spec, sources = reference(args.reference, args.reference_sha256)
    top = policy.profile(spec)
    return top, sources, _tree(top, sources, rehearsal=True)


def _tree(top, sources, *, rehearsal):
    return {**{src: sources[dst] for src, dst in policy.source_paths(top).items()},
            origin.WORKFLOW: caller(top, rehearsal=rehearsal)}


def _report(args, tree):
    return {'reference_shuttle': 'ttsky26e', 'reference_only': True, 'can_promote': False, 'can_tapeout': False,
            'reference_sha256': args.reference_sha256, 'files': file_hashes(tree),
            'checkout_sha': origin.CHECKOUT, 'action_sha': policy.ACTION, 'tools_sha': policy.TOOLS}


def stage(args):
    out, _ = outside_git(args.output)
    _, _, tree = _inputs(args)
    exports = {'gds.yaml': tree[origin.WORKFLOW]}
    if (args.license is None) != (args.license_sha256 is None):
        raise ValueError('provide both --license and --license-sha256, or neither for a caller preview')
    if args.license is not None:
        data = read_file(args.license)
        if (not data.strip() or len(data) > 2 * 1024**2
                or sha256(data).hexdigest() != hex_digest(args.license_sha256, 'license digest')):
            raise ValueError('invalid or changed license')
        tree['LICENSE'] = data
        exports['sources.zip'] = pack(tree)
    result = {**_report(args, tree), 'schema': 'prism.dac-tt-stage/v1', 'exports': file_hashes(exports),
              'github_verified': False, 'missing': ['LICENSE'] if args.license is None else []}
    publish(out, {**exports, 'stage.json': canonical(result)})
    return result


def _observe(pins, repo_id, checked_root, size):
    repo, head, run = pins['repo'], pins['head'], pins['run']

    def get(path):
        return github.get(repo, path)

    origin.require(github.require_target(repo, head), id=repo_id)
    root = checked_root()
    workflow = get('actions/workflows/gds.yaml')
    base = f'actions/runs/{run}'
    jobs = origin.verify_jobs(pins, get(base + '/attempts/1/jobs?per_page=100'))
    item = origin.select_artifact(get(base + '/artifacts?per_page=100'))
    detail = get('actions/artifacts/' + str(positive_id(item['id'])))
    artifact_id = origin.verify_artifact(pins, repo_id, size, item, detail)
    runs = get(f'actions/workflows/gds.yaml/runs?head_sha={head}&per_page=100')
    info = origin.verify_run(pins, repo_id, workflow, runs, get(base))
    return {**info, 'repo_id': repo_id, 'tree': root, 'jobs': jobs, 'artifact_id': artifact_id, 'size': size}


def _stable(pins, repo_id, tree, size):
    # Git objects are immutable by SHA. Discard this cache at the end of each double observation.
    @cache
    def checked_root():
        repo, head = pins['repo'], pins['head']
        commit = github.get(repo, 'git/commits/' + head)
        origin.require(commit, sha=head)
        root = commit_sha(commit['tree']['sha'])
        origin.verify_tree(github.get(repo, f'git/trees/{root}?recursive=1'), root, tree)
        return root

    observed = _observe(pins, repo_id, checked_root, size)
    if _observe(pins, repo_id, checked_root, size) != observed:
        raise ValueError('origin changed during verification')
    origin.require(github.require_target(pins['repo'], pins['head']), id=repo_id)
    return observed


def observe_submission(data, candidate, top):
    """Reconstruct all seven publication files locally before issuing any authenticated GET."""
    pins = origin.pins(candidate)
    if not pins['repo'].startswith(OWNER + '/'):
        raise ValueError('expected a personal submission repository')
    policy.require_recipe(candidate['target'])
    files = verify_payload(data, candidate, top)
    tree = {**_tree(top, files, rehearsal=False), 'LICENSE': files['LICENSE']}
    hashes = file_hashes(tree)
    if origin.source_hashes(candidate, top) != hashes:
        raise ValueError('different submission workflow or source files')
    repo_id = candidate['target']['submission']['repo_id']
    observed = _stable(pins, repo_id, tree, len(data))
    return origin.bind({'schema': 'prism.dac-submission-origin/v1', **pins, **observed,
                        'sources_sha256': digest(hashes)}, candidate, top)


def observe_reference(data, pins, repo_id, sources, top):
    files = submission_bytes(data, pins, sources, top)
    tree = {**_tree(top, sources, rehearsal=True), 'LICENSE': files['LICENSE']}
    return _stable(pins, positive_id(repo_id), tree, len(data))


def verify(args):
    out, _ = outside_git(args.output)
    top, sources, tree = _inputs(args)
    archive = read_file(args.submission)
    pins = {'repo': args.repo, 'head': args.head, 'run': args.run, 'license_sha256': args.license_sha256,
            'artifact_sha256': sha256(archive).hexdigest()}
    if not args.repo.startswith(OWNER + '/'):
        raise ValueError('expected a personal reference repository')
    repo_id = positive_id(args.repo_id)
    files = submission_bytes(archive, pins, sources, top)
    tree['LICENSE'] = files['LICENSE']
    observed = _stable(pins, repo_id, tree, len(archive))
    if _inputs(args)[1] != sources or read_file(args.submission) != archive:
        raise ValueError('input changed during verification')
    result = {**_report(args, tree), **observed, 'schema': 'prism.dac-tt-origin/v1', 'github_verified': True,
              'submission_pins': pins, 'submission_files': file_hashes(files)}
    publish(out, {'pins.json': canonical(pins), 'origin.json': canonical(result)})
    return result
