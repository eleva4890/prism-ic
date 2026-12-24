"""Prepare a private reference request from exact GitHub artifact bytes. No dispatch or upload."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import select
import subprocess as sp
import time
from tempfile import TemporaryDirectory

from assemble import CI, ENGINE, REPO as ENGINE_ROOT, check
from hg2_runner import ARTIFACT_ID, REPO_ID, target
from jit import operator_api
from prism_core import dac_rehearsal as policy, hg2_ci, tt_origin as origin
from prism_core.attestation import positive_id
from prism_core.canonical import commit_sha, hex_digest
from prism_runtime import dac_rebuild, github, hg2_rehearsal as job, release
from prism_runtime.documents import file_hashes, publish, read_file, safe_path
from prism_runtime.scaffold import outside_git
from prism_runtime.tt_inspect import Toolchain


def _bounded(stream, size):
    limit = time.monotonic()+90
    raw = bytearray()
    while len(raw) <= size:
        remaining = limit-time.monotonic()
        check(remaining > 0 and select.select([stream], [], [], remaining)[0], 'artifact transfer timed out')
        chunk = os.read(stream.fileno(), min(65536, size+1-len(raw)))
        if not chunk:
            return bytes(raw)
        raw.extend(chunk)
    raise ValueError('oversized artifact transfer')


def download(head, run):
    """The exact ZIP digest and size must be checked before parsing, including after the redirect."""
    repo = policy.ARTIFACT
    origin.require(github.require_target(repo, commit_sha(head)), id=ARTIFACT_ID)
    item = origin.select_artifact(github.get(repo, f'actions/runs/{positive_id(run)}/artifacts?per_page=100'))
    identifier = positive_id(item['id'])
    value = item['digest']
    check(isinstance(value, str) and value.startswith('sha256:'), 'missing GitHub artifact digest')
    pin = hex_digest(value[7:], 'artifact')
    size = positive_id(item['size_in_bytes'])
    check(size <= 4*1024**2, 'oversized artifact')
    detail = github.get(repo, f'actions/artifacts/{identifier}')
    origin.verify_artifact({'artifact_sha256': pin, 'head': head, 'run': run}, ARTIFACT_ID, size, item, detail)
    with TemporaryDirectory(prefix='prism-hg2-download-') as cwd:
        cmd = ['gh', 'api', '--hostname', 'github.com', '--method', 'GET',
               f'repos/{repo}/actions/artifacts/{identifier}/zip']
        with sp.Popen(cmd, cwd=cwd, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL) as proc:
            try:
                raw = _bounded(proc.stdout, size)
                check(len(raw) == size and sha256(raw).hexdigest() == pin, 'download differs from GitHub artifact')
                check(proc.wait(timeout=30) == 0, 'failed GitHub artifact download')
            finally:
                if proc.poll() is None:
                    proc.kill()
    return raw


def prepare(args, paths):
    output, _ = outside_git(args.output)
    check(not output.exists() and not output.is_relative_to('/mnt'), 'new Linux directory required')
    release.identity(output, ENGINE_ROOT, ENGINE)
    release.locked(ENGINE_ROOT, ENGINE)
    check(release.workflow_blob(ENGINE_ROOT, ENGINE, CI, hg2_ci.CALLER) == job.workflow(ENGINE), 'wrong workflow')
    api, _, _ = operator_api('gh', policy.REPO)
    head = commit_sha(args.head)
    target(api, head)
    origin.require(api('/actions/runners'), total_count=0)
    design, license_bytes = read_file(args.design), read_file(args.license)
    check(license_bytes.strip() and sha256(license_bytes).hexdigest() == hex_digest(args.license_sha256, 'license')
          and sha256(design).hexdigest() == hex_digest(args.design_sha256, 'design'), 'unexpected private inputs')
    # Refuse incomplete, retried or superseded generation before paying for a local replay.
    # The post-measurement observation repeats these mutable checks against the exact bytes.
    repo, ref, run = policy.ARTIFACT, commit_sha(args.artifact_head), positive_id(args.artifact_run)
    wf = 'actions/workflows/gds.yaml'
    origin.verify_run({'repo': repo, 'head': ref, 'run': run}, ARTIFACT_ID, github.get(repo, wf),
                      github.get(repo, f'{wf}/runs?head_sha={ref}&per_page=100'), github.get(repo, f'actions/runs/{run}'))
    payload = download(ref, run)
    pins = {'repo': policy.ARTIFACT, 'head': args.artifact_head, 'run': args.artifact_run,
            'artifact_sha256': sha256(payload).hexdigest(), 'license_sha256': args.license_sha256}
    report, exports = dac_rebuild.inspect(design, args.design_sha256, read_file(safe_path(paths.tools, dac_rebuild.DEF)),
                                           paths, expected=hex_digest(args.reference_sha256, 'reference'),
                                           payload=payload, pins=pins)
    data = {'design.json': design, 'submission.zip': payload,
            **{k: exports[k] for k in ('test.zip', 'independent-lvs.zip')}}
    request = {'schema': policy.REQUEST, 'checks_sha256': policy.checks_sha256(), 'repo': policy.REPO,
               'repo_id': REPO_ID, 'head': head,
               'engine_sha': ENGINE, 'ci_sha': CI, 'artifact_repo_id': ARTIFACT_ID, 'artifact_run': args.artifact_run,
               'files': file_hashes(data), 'reference_sha256': args.reference_sha256, 'pins': pins}
    files = job.request_files(request, data)
    observation = job._origin(request, data, report['mask']['top'])
    target(api, head)
    check(design == read_file(args.design) and license_bytes == read_file(args.license), 'private inputs changed')
    publish(output, files)
    return policy.validate(request), observation['artifact_id']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('design', 'license', 'python', 'magic', 'tools', 'pdk-root', 'klayout-deb', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    for name in ('head', 'artifact-head', 'design-sha256', 'reference-sha256', 'license-sha256'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--artifact-run', type=int, required=True)
    args = parser.parse_args()
    check(os.getuid() != 0 and not os.getenv('GH_DEBUG'), 'invalid execution environment')
    os.umask(0o077)
    pin, artifact = prepare(args, Toolchain(args.python, args.magic, args.tools, args.pdk_root, args.klayout_deb))
    print(f'artifact_id={artifact} request_sha256={pin}')


if __name__ == '__main__':
    main()
