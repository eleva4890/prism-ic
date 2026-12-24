"""Supply exactly one queued qualification job. No deploy, dispatch, chip access or persistent registration."""
import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import time
import zipfile

from assemble import CI, ENGINE, HERE, check, sha
from netcheck import boot
from offline import FILES

REPO = 'eleva4890/prism-eda-qualification'
REPO_ID = 1504395963
OWNER_ID = 359151946
WORKFLOW = 461386452
REVISION = '8cd70b305316605d8bfa9c84bbac6bcaa48376c9'
FILE = '.github/workflows/qualify.yml'
BLOB = '1eff9e7cf150a45a574e38dd1977d3a2421886a2'


def target(api):
    repo = api('')
    check(repo['id'] == REPO_ID and repo['full_name'] == REPO and repo['private'] and not repo['fork']
          and not repo['archived'] and repo['owner']['type'] == 'User' and repo['owner']['id'] == OWNER_ID
          and repo['permissions']['admin'] and repo['default_branch'] == 'main', 'wrong qualification repo')
    check([c['id'] for c in api('/collaborators')] == [OWNER_ID] and not api('/keys') and not api('/tags')
          and not api('/pulls') and not api('/actions/secrets')['total_count']
          and not api('/actions/variables')['total_count'], 'expected an isolated, owner-only repository')
    branch, = api('/branches')
    check(branch['name'] == 'main' and branch['commit']['sha'] == REVISION, 'wrong branch or commit')
    tree = api('/git/trees/'+REVISION+'?recursive=1')
    blobs = [(x['path'], x['mode'], x['sha']) for x in tree['tree'] if x['type'] != 'tree']
    check(not tree['truncated'] and blobs == [(FILE, '100644', BLOB)] and
          sha(HERE/'qualify.yml') == '22623c55cc618f39330a4696d97d0df9cbb67a256127c8e7197e8ed161f95cd2',
          'unexpected qualification workflow or files')
    workflow, = api('/actions/workflows')['workflows']
    check(workflow['id'] == WORKFLOW and workflow['path'] == FILE and workflow['state'] == 'active',
          'unexpected workflow')


def queued(api, run):
    history = api('/actions/runs?per_page=100')
    runs = history['workflow_runs']
    check(len(runs) == history['total_count'] and runs and runs[0]['id'] == run
          and all(x['status'] == 'completed' for x in runs[1:]), 'other active or newer runs')
    first = runs[0]
    check(first['repository']['id'] == REPO_ID and first['event'] == 'workflow_dispatch'
          and first['head_sha'] == REVISION and first['head_branch'] == 'main' and first['path'] == FILE
          and first['actor']['id'] == first['triggering_actor']['id'] == OWNER_ID and first['workflow_id'] == WORKFLOW
          and first['run_attempt'] == 1 and first['status'] == 'queued', 'wrong or non-queued dispatch')
    job, = api(f'/actions/runs/{run}/attempts/1/jobs')['jobs']
    label = f'prism-dac-qa-{run}'
    check(job['name'] == 'qualify' and job['run_id'] == run and job['head_sha'] == REVISION
          and job['labels'] == [label] and job['status'] == 'queued' and not job['runner_id'], 'wrong job')
    return job['id'], label


def completed(api, run, job_id, label, runner_id):
    for _ in range(15):
        run_data = api(f'/actions/runs/{run}')
        if run_data['status'] == 'completed':
            break
        time.sleep(2)
    job, = api(f'/actions/runs/{run}/attempts/1/jobs')['jobs']
    check(run_data['id'] == run and run_data['workflow_id'] == WORKFLOW and run_data['run_attempt'] == 1
          and run_data['event'] == 'workflow_dispatch' and run_data['repository']['id'] == REPO_ID
          and run_data['head_branch'] == 'main' and run_data['path'] == FILE and job['name'] == 'qualify'
          and run_data['actor']['id'] == run_data['triggering_actor']['id'] == OWNER_ID
          and run_data['head_sha'] == job['head_sha'] == REVISION and job['id'] == job_id and job['run_id'] == run
          and job['labels'] == [label] and job['runner_name'] == label and job['runner_id'] == runner_id
          and job['status'] == run_data['status'] == 'completed' and job['conclusion'] == run_data['conclusion']
          == 'success' and any(s['name'] == 'Verify sealed DAC fixture (no chip PR or approval)'
                              and s['conclusion'] == 'success' for s in job['steps']), 'unconfirmed runner result')
    return {'repository': REPO, 'repository_id': REPO_ID, 'commit': REVISION, 'workflow_id': WORKFLOW,
            'run': run, 'attempt': 1, 'job': job_id, 'runner': runner_id, 'label': label,
            'started_at': job['started_at'], 'completed_at': job['completed_at'], 'url': job['html_url'],
            'qualification': 'success', 'chip_external_ci': False, 'can_checkpoint': False, 'can_freeze': False}


def job_log(archive):
    # gh may reject terminal control bytes on the single-job endpoint. Use the attempt ZIP as data only.
    check(0 < len(archive) < 1024**2, 'missing or oversized Actions log archive')
    with zipfile.ZipFile(io.BytesIO(archive)) as logs:
        entry, = [entry for entry in logs.infolist() if entry.filename == '0_qualify.txt']
        check(0 < entry.file_size < 1024**2, 'missing or oversized job log')
        return logs.read(entry)


def confirm_log(log, serial, run):
    for marker in ('PRISM_EGRESS_OK', 'PRISM_LISTENER_START', 'PRISM_LISTENER_EXIT', 'PRISM_GUEST_EXIT=0'):
        check(serial.splitlines().count(marker) == 1, 'incomplete guest log')
    local, = re.findall(r'(?m)^PRISM_VM_RESULT run=(\d+) manifest=([0-9a-f]{64}) free_mib=(\d+)$', serial)
    remote, = re.findall(r'(?m)(?:^| )PRISM_DAC_QA_ONLY Pass manifest=([0-9a-f]{64}) free_mib=(\d+)\r?$', log)
    check(local[0] == str(run) and remote == local[1:] and int(remote[1]) >= 512,
          'runner manifest or workspace capacity mismatch')
    return {'measurement_manifest_sha256': remote[0], 'free_mib': int(remote[1])}


def results_domains(domains):
    # Refuse a stale or broadened allowlist before registering a runner.
    check(sha(HERE/'egress.conf') == '8708add746aab96fe92316bc8a1ff0546a24a139e2dc217a5af84035ad5ce645',
          'unreviewed outbound policy')
    pattern, = re.findall(r'(?m)^acl logs dstdom_regex -n (.+)$', (HERE/'egress.conf').read_text())
    expected = {f'productionresultssa{i}.blob.core.windows.net' for i in (*range(20), *range(30, 50), *range(100, 200))}
    check(expected <= set(domains) and all(re.fullmatch(pattern, host) for host in expected),
          'unconfirmed GitHub results endpoints')


def operator_api(executable, repository):
    """Check the authenticated operator and egress policy before any runner can be supplied."""
    gh = [executable, 'api', '--hostname', 'github.com']
    base = 'repos/'+repository

    def api(path):
        return json.loads(sp.check_output([*gh, '--method', 'GET', base+path], timeout=20))

    check(sp.check_output([*gh, '--method', 'GET', 'user', '--jq', '.id'], timeout=20).strip()
          == str(OWNER_ID).encode(), 'expected the owner account')
    results_domains(json.loads(sp.check_output([*gh, '--method', 'GET', 'meta', '--jq', '.domains.actions'], timeout=20)))
    return api, gh, base


def supply(args):
    check(args.run > 0 and os.getuid() != 0 and not os.getenv('GH_DEBUG') and
          all(re.fullmatch('sha256:[a-f0-9]{64}', i) for i in (args.image, args.proxy)), 'invalid execution environment')
    root = args.directory.resolve(strict=True)
    offline = json.loads(args.offline.read_bytes())
    gate = offline['gate']
    check(offline['mode'] == 'offline' and not offline['external_ci'] and not offline['registered']
          and gate['engine_sha'] == ENGINE and gate['base_ci_sha'] == CI and gate['recipe'] == 'dac4-tran/v1'
          and gate['result'] == 'Pass' and not gate['can_checkpoint'] and not gate['can_freeze']
          and not gate['can_promote'] and not gate['review_authenticated'], 'expected the local qualification record')
    hashes = offline['images']
    check((args.output.is_file() if args.verify else not args.output.exists()) and not args.output.is_symlink()
          and args.output.parent.resolve(strict=True).is_dir() and not root.is_relative_to('/mnt')
          and ',' not in str(root) and all(not (root/k).is_symlink() and (root/k).is_file()
                                           and sha(root/k) == hashes[k] for k in FILES), 'invalid log or disk set')
    api, gh, base = operator_api(args.gh, REPO)
    target(api)
    check(not api('/actions/runners')['total_count'], 'another runner exists')
    if args.verify:
        job_id, runner_id = args.verify
        check(job_id > 0 and runner_id > 0, 'expected positive job and runner IDs')
        result = completed(api, args.run, job_id, f'prism-dac-qa-{args.run}', runner_id)
    else:
        check(args.supply, 'explicit supply required')
        result = register(args, api, gh, base, root, hashes)
    for _ in range(6):
        log = sp.run([*gh, '--method', 'GET', base+f'/actions/runs/{args.run}/attempts/1/logs'],
                     capture_output=True, timeout=25)
        if not log.returncode and len(log.stdout) > 22:  # an empty ZIP has only its end record
            break
        time.sleep(3)
    check(not log.returncode, 'missing Actions logs')
    raw = job_log(log.stdout)
    proof = confirm_log(raw.decode(), args.output.read_text(), args.run)
    check(proof['measurement_manifest_sha256'] not in (gate['manifest_sha256'], offline['receipt'].split('.')[1]),
          'expected an independent Actions measurement')
    check(not api(f'/actions/runs/{args.run}/artifacts')['total_count'], 'unexpected uploaded artifacts')
    check(not api('/actions/runners')['total_count'], 'runner still registered')
    return {**result, **proof, 'registered_after': 0, 'images': hashes, 'qemu': args.image, 'proxy': args.proxy,
            'vm_log_sha256': sha(args.output), 'actions_log_sha256': hashlib.sha256(raw).hexdigest()}


def register(args, api, gh, base, root, hashes):
    job_id, label = queued(api, args.run)
    print(f'Pinned dispatch {args.run} / {job_id} verified', file=sys.stderr, flush=True)
    with one_runner(api, gh, base, label, label) as (runner_id, config):
        check(queued(api, args.run) == (job_id, label), 'dispatch changed')
        boot(root, args.image, args.proxy, args.output, hashes, config=config)
    return completed(api, args.run, job_id, label, runner_id)


@contextmanager
def one_runner(api, gh, base, name, label, *additional):
    # gh sends the opaque one-use configuration straight to Docker stdin. Never print or persist it.
    check(not api('/actions/runners')['total_count'], 'another runner exists')
    # JIT runners do not implicitly receive the self-hosted label. Match every required label.
    labels = (label, *additional)
    check(len(set(labels)) == len(labels) and all(re.fullmatch('[a-z0-9-]+', key) for key in labels),
          'invalid JIT labels')
    cmd = [*gh, '--method', 'POST', base+'/actions/runners/generate-jitconfig', '-f', 'name='+name,
           '-F', 'runner_group_id=1', *(word for key in labels for word in ('-f', 'labels[]='+key)),
           '-f', 'work_folder=_work', '--jq', '.encoded_jit_config']
    runner_id = None
    try:
        with sp.Popen(cmd, stdin=sp.DEVNULL, stdout=sp.PIPE) as registration:
            try:
                for _ in range(12):
                    runners = api('/actions/runners')['runners']
                    if runners or registration.poll() not in (None, 0):
                        break
                    time.sleep(1)
                check(len(runners) == 1 and runners[0]['name'] == name and runners[0]['status'] == 'offline',
                      'JIT registration not confirmed')
                runner_id = runners[0]['id']
                check(set(labels) == {item['name'] for item in runners[0]['labels']},
                      'registered runner labels differ from the job')
                print(f'Starting ephemeral runner {runner_id}', file=sys.stderr, flush=True)
                yield runner_id, registration.stdout
                check(registration.wait(timeout=10) == 0, 'JIT provisioner failed')
            finally:
                if registration.poll() is None:
                    registration.kill()
    finally:
        # Never remove another runner. A crashed VM may leave its exact offline JIT registration behind.
        for _ in range(10):
            remaining = api('/actions/runners')['runners']
            if not remaining:
                break
            time.sleep(2)
        if remaining:
            item, = remaining
            check(item['id'] == runner_id and item['name'] == name and item['status'] == 'offline'
                  and not item['busy'], 'manual registration cleanup required')
            sp.run([*gh, '--method', 'DELETE', base+f'/actions/runners/{runner_id}'], timeout=20, check=True)
        check(not api('/actions/runners')['total_count'], 'runner still registered')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--image', required=True)
    parser.add_argument('--proxy', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--offline', required=True, type=Path)
    parser.add_argument('--run', required=True, type=int)
    parser.add_argument('--gh', default='gh')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--supply', action='store_true', help='register and supply a new JIT runner')
    mode.add_argument('--verify', nargs=2, type=int, metavar=('JOB_ID', 'RUNNER_ID'), help='read-only recheck')
    options = parser.parse_args()
    print(json.dumps(supply(options), indent=2))
