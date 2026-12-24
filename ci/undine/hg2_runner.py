"""Operator for the private reference appliance only. No dispatch or production permissions."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
from tempfile import TemporaryDirectory
import time
import sys
import uuid

from assemble import CI, ENGINE, REPO as ENGINE_ROOT, check, sha, squash
from jit import OWNER_ID, one_runner, operator_api
from netcheck import boot
from offline import HG2_FILES, command
from prism_core import dac_rehearsal as policy, hg2_ci as ci, tt_origin as origin
from prism_core.attestation import positive_id
from prism_core.canonical import canonical, digest, fields, hex_digest
from prism_runtime import hg2_ci, hg2_rehearsal as job, release
from prism_runtime.documents import load_json, publish, safe_path
from prism_runtime.tt_inspect import Toolchain
from prism_runtime.scaffold import outside_git

REPO_ID = 1507844533
ARTIFACT_ID = 1507844673
WORKFLOW = 464629666
STATIC = HG2_FILES[:-1]
LABELS = ('self-hosted', ci.RUNNER)


def target(api, head):
    workflows = rehearsal_target(api, head, {ci.CALLER: hg2_ci.caller(CI, rehearsal=True)})
    workflow, = workflows
    origin.require(workflow, id=WORKFLOW, path=ci.CALLER, state='active')


def rehearsal_target(api, head, files):
    repo = api('')
    origin.require(repo, id=REPO_ID, full_name=policy.REPO, private=True, visibility='private',
                   fork=False, archived=False, default_branch='main')
    origin.require(repo['owner'], id=OWNER_ID, type='User', login=policy.REPO.split('/')[0])
    origin.require(repo['permissions'], admin=True)
    check([c['id'] for c in api('/collaborators')] == [OWNER_ID] and not api('/keys') and not api('/tags')
          and not api('/pulls'), 'expected a dedicated owner-only rehearsal')
    for kind in ('variables', 'secrets'):
        origin.require(api('/actions/'+kind), total_count=0)
    branch, = api('/branches')
    check(branch['name'] == 'main' and branch['commit']['sha'] == head, 'unexpected rehearsal branch')
    workflows = origin.page(api('/actions/workflows'), 'workflows')
    commit = api('/git/commits/'+head)
    origin.require(commit, sha=head)
    root = commit['tree']['sha']
    tree = api('/git/trees/'+root+'?recursive=1')
    origin.verify_tree(tree, root, files)
    return workflows


def queued(api, request, run):
    policy.validate(request)
    check(positive_id(run) != request['artifact_run'], 'independent run required')
    head = request['head']
    check((request['repo_id'], request['artifact_repo_id'], request['engine_sha'], request['ci_sha'])
          == (REPO_ID, ARTIFACT_ID, ENGINE, CI), 'different reference repositories or release')
    target(api, head)
    return queued_job(api, head, run, WORKFLOW, ci.CALLER, ci.MEASURE, hg2_ci.reusable(CI), CI)


def queued_job(api, head, run, workflow, caller, name, reusable, pin):
    positive_id(run)
    runs = origin.page(api('/actions/runs?per_page=100'), 'workflow_runs')
    check(all(r['id'] == run or r['status'] == 'completed' for r in runs), 'another active dispatch')
    # Workflow run numbers are local to a workflow. Check queue exclusivity across the repository.
    own = [r for r in runs if r['workflow_id'] == workflow]
    check(own and len({r['run_number'] for r in own}) == len(own), 'empty or ambiguous run history')
    newest = max(own, key=lambda r: positive_id(r['run_number']))
    path = f'/actions/runs/{run}'
    detail = api(path)
    for row in (newest, detail):
        origin.require(row, id=run, workflow_id=workflow, event='workflow_dispatch', head_sha=head,
                       head_branch='main', path=caller, run_attempt=1, status='queued',
                       run_number=newest['run_number'], conclusion=None)
        for key in ('actor', 'triggering_actor'):
            origin.require(row[key], id=OWNER_ID, type='User')
        for key in ('repository', 'head_repository'):
            origin.require(row[key], id=REPO_ID, full_name=policy.REPO, private=True)
    ref, = detail['referenced_workflows']
    origin.require(ref, path=reusable, sha=pin)
    item, = origin.page(api(path+'/attempts/1/jobs?per_page=100'), 'jobs')
    origin.require(item, name=name, run_id=run, run_attempt=1, head_sha=head, status='queued',
                   labels=list(LABELS))
    check(item['runner_id'] in (None, 0) and not item.get('runner_name'), 'already assigned')
    return positive_id(item['id'])


def profile(path, expected):
    return checked_media(path, expected, STATIC, ENGINE, CI)


def checked_media(path, expected, disks, engine, ci_sha):
    check(sha(path) == hex_digest(expected, 'appliance profile'), 'unexpected VM profile')
    doc = load_json(path)
    fields(doc, ('engine_sha', 'ci_sha', 'qemu', 'proxy', 'images'), 'reference appliance')
    fields(doc['images'], disks, 'reference disks')
    check(doc['engine_sha'] == engine and doc['ci_sha'] == ci_sha and engine != ci_sha
          and all(re.fullmatch('sha256:[a-f0-9]{64}', doc[k]) for k in ('qemu', 'proxy'))
          and doc['qemu'] != doc['proxy'], 'unexpected release or VM container')
    for name, pin in doc['images'].items():
        src = safe_path(path.parent, name)
        check(sha(src) == hex_digest(pin, name), 'unexpected VM disk')
    check(sha(path) == expected, 'profile changed')
    return doc


@contextmanager
def disks(base, doc, request, data, run, runner):
    grant = canonical(policy.authorize(request, run, 1, runner))
    files = {**job.request_files(request, data), 'authorization.json': grant}
    with media_copy(base, doc, files) as copy:
        yield copy


@contextmanager
def media_copy(base, doc, files):
    with TemporaryDirectory(prefix='prism-rehearsal-') as tmp:
        root = Path(tmp)
        # The uploaded job never sees its source repo, the host, or a prior run's grant.
        for key in doc['images']:
            source = safe_path(base, key)
            check(sha(source) == doc['images'][key], 'changed appliance')
            shutil.copyfile(source, root/key)
            (root/key).chmod(0o444)
            check(sha(root/key) == doc['images'][key], 'changed disk during copy')
        publish(root/'input', files)
        (root/'input').chmod(0o755)
        for name in files:
            (root/'input'/name).chmod(0o644)
        squash(root/'input', root/'input.sqfs', quiet=True)
        (root/'input.sqfs').chmod(0o444)
        hashes = {**doc['images'], 'input.sqfs': sha(root/'input.sqfs')}
        yield root, hashes
        check(all(sha(root/k) == v for k, v in hashes.items()), 'changed disk during execution')


def offline_result(lines, expected, *, marker='PRISM_HG2_OFFLINE='):
    value = sha256(('proof='+expected+'\n').encode('ascii')).hexdigest()
    check(lines.count('2.339.1') == lines.count('PRISM_GUEST_EXIT=0') == 1
          and [s for s in lines if s.startswith('PRISM_') and '_OFFLINE=' in s] == [marker+value]
          and not any(s.startswith(('PRISM_LISTENER', 'PRISM_EGRESS', 'PRISM_VM_RESULT')) for s in lines),
          'local guest failed or differs from independent host measurement')
    return value


def run_offline(root, doc, offline, *, bank=False):
    name = 'prism-reference-offline-'+uuid.uuid4().hex
    with offline.open('x') as log:
        try:
            sp.run(command(root, doc['qemu'], name, hg2=not bank, bank=bank), stdin=sp.DEVNULL, stdout=log,
                   stderr=sp.STDOUT, check=True, timeout=780)
        except (sp.TimeoutExpired, KeyboardInterrupt):
            sp.run(['docker', 'stop', '-t', '2', name], check=False)
            raise


def qualify(base, doc, folder, pin, paths, output, *, online=False):
    request, data = job._inputs(folder, pin)
    check((request['engine_sha'], request['ci_sha']) == (ENGINE, CI), 'different release')
    release.identity(folder, ENGINE_ROOT, ENGINE)
    release.locked(ENGINE_ROOT, ENGINE)
    check(release.workflow_blob(ENGINE_ROOT, ENGINE, CI, ci.CALLER) == job.workflow(ENGINE),
          'unexpected reusable workflow')
    # These IDs exist only on the disconnected test disk. Never send or accept its output on GitHub.
    run, runner = (2 if request['artifact_run'] == 1 else 1), 1
    result, expected = job.measure(folder, pin, paths, run=run, runner=runner)
    if online:
        job._origin(request, data, result['projection']['mask']['top'])
    offline, network = output/'offline.log', output/'network.log'
    with disks(base, doc, request, data, run, runner) as (root, hashes):
        run_offline(root, doc, offline)
        proof = offline_result(offline.read_text().splitlines(), expected)
        boot(root, doc['qemu'], doc['proxy'], network, hashes, hg2=True)
    check(job._inputs(folder, pin) == (request, data), 'input changed during qualification')
    return {'schema': 'prism.hg2-vm-qualification/v1', 'profile': digest(doc), 'request_sha256': pin,
            'result_sha256': digest(result), 'offline_sha256': sha(offline), 'network_sha256': sha(network),
            'offline_output_sha256': proof, 'external_ci': False, 'registered': False, 'can_tapeout': False}


def guest_result(log, run, pin):
    lines = log.splitlines()
    for marker in ('PRISM_EGRESS_OK', 'PRISM_LISTENER_START', 'PRISM_LISTENER_EXIT', 'PRISM_GUEST_EXIT=0'):
        check(lines.count(marker) == 1, 'missing or duplicate listener stage')
    summary, = [s for s in lines if s.startswith('PRISM_VM_RESULT')]
    match = re.fullmatch(rf'PRISM_VM_RESULT run={run} manifest={pin} free_mib=([0-9]+)', summary)
    check(match and int(match[1]) >= 512, 'wrong VM request or inadequate free space')


def supply(api, gh, endpoint, base, doc, folder, pin, paths, output, run):
    request, data = job._inputs(folder, pin)
    job_id = queued(api, request, run)
    qualification = qualify(base, doc, folder, pin, paths, output, online=True)
    check(queued(api, request, run) == job_id, 'dispatch changed before registration')
    log = output/'guest.log'
    with one_runner(api, gh, endpoint, f'prism-hg2-{run}', *LABELS) as (runner, config):
        with disks(base, doc, request, data, run, runner) as (root, hashes):
            check(job._inputs(folder, pin) == (request, data) and queued(api, request, run) == job_id,
                  'dispatch or request changed after registration')
            boot(root, doc['qemu'], doc['proxy'], log, hashes, config=config, hg2=True)
    guest_result(log.read_text(), run, pin)
    for _ in range(45):
        if api(f'/actions/runs/{run}')['status'] == 'completed':
            break
        time.sleep(2)
    verified = verify(api, folder, pin, paths, run, runner, job_id)
    check(verified['result_sha256'] == qualification['result_sha256'], 'independent measurement changed')
    return {**verified, 'qualification': qualification, 'guest_log_sha256': sha(log)}


def verify(api, folder, pin, paths, run, runner, job_id):
    answer = job.verify(folder, pin, paths, runner_id=runner, run=run, engine_root=ENGINE_ROOT)
    audit = answer['observation']['audit']
    check((audit['job_id'], audit['workflow_id']) == (positive_id(job_id), WORKFLOW), 'unexpected verification job')
    target(api, answer['observation']['head'])
    for endpoint in ('/actions/runners', f'/actions/runs/{run}/artifacts'):
        origin.require(api(endpoint), total_count=0)
    return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('profile', 'input', 'python', 'magic', 'tools', 'pdk-root', 'klayout-deb', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--profile-sha256', required=True)
    parser.add_argument('--request-sha256', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--qualify', action='store_true')
    mode.add_argument('--supply', type=int, metavar='RUN')
    mode.add_argument('--verify', nargs=3, type=int, metavar=('RUN', 'RUNNER', 'JOB'))
    args = parser.parse_args()
    check(os.getuid() != 0 and not os.getenv('GH_DEBUG') and not sys.flags.optimize, 'invalid execution environment')
    os.umask(0o077)
    path, folder = args.profile.resolve(strict=True), args.input.resolve(strict=True)
    check(not any(p.is_relative_to('/mnt') for p in (path, folder, args.output.resolve())), 'use Linux private paths')
    doc = profile(path, args.profile_sha256)
    paths = Toolchain(args.python, args.magic, args.tools, args.pdk_root, args.klayout_deb)
    args.output, _ = outside_git(args.output)
    args.output.mkdir(mode=0o700)
    pin = args.request_sha256
    if args.qualify:
        answer = qualify(path.parent, doc, folder, pin, paths, args.output)
    else:
        api, gh, endpoint = operator_api('gh', policy.REPO)
        if args.verify:
            answer = verify(api, folder, pin, paths, *args.verify)
        else:
            answer = supply(api, gh, endpoint, path.parent, doc, folder, pin, paths, args.output, args.supply)
    with (args.output/'result.json').open('xb') as stream:
        stream.write(canonical(answer))
    print(json.dumps({k: answer[k] for k in ('request_sha256', 'result_sha256', 'can_tapeout')}))


if __name__ == '__main__':
    main()
