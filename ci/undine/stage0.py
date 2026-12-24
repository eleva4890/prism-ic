"""Operator-only admission for one release-bound HG1 or Work DAC PR. Does not dispatch, publish, approve or judge the gate."""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time

from assemble import CI, ENGINE, check, sha
from jit import OWNER_ID, one_runner, operator_api
from netcheck import boot
from offline import FILES

REPO = 'eleva4890/prism-stage0-dac4'
REPO_ID = 1504426213
WORKFLOW = 461414101
CALLER = '.github/workflows/prism-ci.yml'
REQUEST = 'governance/hg1-001.json'
LABEL = 'prism-undine-ephemeral-v1'
GATE = 'governance / prism-gate'


SCOPES = {'hg1': (REQUEST, 'added'), 'work': ('workspace/cells/W_dac/design.json', 'modified')}


def policy(profile):
    """The operator pins both the release and the reviewed base. HG2 is a separate dispatch, never a chip PR."""
    rule = profile['admission']
    check(set(rule) == {'gate', 'base', 'caller_blob', 'engine_sha', 'ci_sha'}
          and rule['gate'] in SCOPES and rule['engine_sha'] == ENGINE and rule['ci_sha'] == CI
          and ENGINE != CI and all(re.fullmatch('[a-f0-9]{40}', rule[k]) and rule[k] != '0'*40
                                   for k in ('base', 'caller_blob')), 'unqualified gate or release')
    return rule


def branch(rule):
    return 'prism/'+rule['gate']+'-1-'+rule['base']


def target(api, rule, head=None):
    repo = api('')
    check(repo['id'] == REPO_ID and repo['full_name'] == REPO and repo['private'] and repo['permissions']['admin']
          and repo['owner']['type'] == 'User' and repo['owner']['id'] == OWNER_ID and not repo['fork']
          and not repo['archived'] and repo['default_branch'] == 'main', 'expected private DAC repository')
    check([c['id'] for c in api('/collaborators')] == [OWNER_ID] and not api('/keys') and not api('/tags')
          and not api('/actions/variables')['total_count'], 'unexpected collaborators, keys, tags or variables')
    branches = {'main': rule['base'], **({branch(rule): head} if head else {})}
    check({b['name']: b['commit']['sha'] for b in api('/branches')} == branches, 'unexpected branches or refs')
    workflow, = api('/actions/workflows')['workflows']
    check(workflow['id'] == WORKFLOW and workflow['path'] == CALLER and workflow['state'] == 'active'
          and api('/contents/'+CALLER+'?ref='+rule['base'])['sha'] == rule['caller_blob'], 'unexpected workflow or caller')
    secrets = api('/actions/secrets')  # Metadata only. The operator must separately confirm the PAT scope.
    check(secrets['total_count'] == len(secrets['secrets']) <= 1, 'unexpected repository secrets')
    if secrets['secrets']:
        check(secrets['secrets'][0]['name'] == 'PRISM_ENGINE_TOKEN', 'unexpected repository secret')
    return bool(secrets['secrets'])


def admission(api, args):
    rule = policy(args.profile_data)
    path, status = SCOPES[rule['gate']]
    base = rule['base']
    check(len({args.head, args.merge, base}) == 3, 'expected distinct PR refs')
    check(target(api, rule, args.head), 'missing PRISM_ENGINE_TOKEN')
    pr, = api('/pulls')
    check(pr['number'] == args.pr and pr['user']['id'] == OWNER_ID and pr['state'] == 'open', 'unexpected PR')
    pr = api(f'/pulls/{args.pr}')
    check(pr['state'] == 'open' and not pr['merged'] and pr['mergeable'] is True and pr['merge_commit_sha'] == args.merge
          and pr['commits'] == pr['changed_files'] == 1 and pr['user']['id'] == OWNER_ID, 'not the current PR')
    for side, name, pin in [('base', 'main', base), ('head', branch(rule), args.head)]:
        ref = pr[side]
        check(ref['repo']['id'] == REPO_ID and ref['ref'] == name and ref['sha'] == pin, 'unexpected PR ref')
    diff, = api(f'/pulls/{args.pr}/files')
    check(diff['status'] == status and diff['filename'] == path and 'previous_filename' not in diff, 'unexpected PR scope')
    head = api('/git/commits/'+args.head)
    merge = api('/git/commits/'+args.merge)
    check([p['sha'] for p in head['parents']] == [base] and [p['sha'] for p in merge['parents']] == [base, args.head]
          and merge['tree']['sha'] == head['tree']['sha'] and merge['sha'] == args.merge and head['sha'] == args.head,
          'unexpected PR ancestry or merge tree')
    blob = api('/contents/'+path+'?ref='+args.head)
    check(blob['type'] == 'file' and blob['sha'] == diff['sha'] and blob['encoding'] == 'base64' and blob['size'] <= 4096
          and sha256(base64.b64decode(blob['content'].replace('\n', ''), validate=True)).hexdigest() == args.request_sha256,
          'different request commitment')
    runs = api('/actions/runs?per_page=100')
    history = runs['workflow_runs']
    check(history and len(history) == runs['total_count'] and history[0]['id'] == args.run
          and all(r['status'] == 'completed' for r in history[1:]), 'other running or newer workflows')
    run = api(f'/actions/runs/{args.run}')
    linked, = run['pull_requests']
    reusable, = run['referenced_workflows']
    check(run['id'] == args.run and run['workflow_id'] == WORKFLOW and run['path'] == CALLER
          and run['status'] in ('queued', 'in_progress') and run['event'] == 'pull_request' and run['run_attempt'] == 1
          and run['repository']['id'] == run['head_repository']['id'] == REPO_ID and run['head_sha'] == args.head
          and run['actor']['id'] == run['triggering_actor']['id'] == OWNER_ID and linked['number'] == args.pr
          and linked['head']['sha'] == args.head and linked['base']['sha'] == base and reusable['sha'] == CI
          and reusable['path'] == 'eleva4890/prism/.github/workflows/prism-gate.yml@'+CI, 'untrusted run or reusable')
    job, = api(f'/actions/runs/{args.run}/attempts/1/jobs')['jobs']
    check(job['name'] == GATE and job['run_id'] == args.run and job['head_sha'] == args.head and not job['runner_id']
          and job['status'] == 'queued' and job['labels'] == [LABEL], 'not the single queued native gate')
    return job['id']


def execution(api, args, job, runner, name):
    # Correlate the ephemeral VM with the hosted receipt. The operator must still run the pinned ci-verify.
    for _ in range(60):
        run = api(f'/actions/runs/{args.run}')
        if run['status'] == 'completed':
            break
        time.sleep(3)
    check(run['status'] == 'completed' and run['conclusion'] == 'success' and run['run_attempt'] == 1
          and run['head_sha'] == args.head, 'gate or hosted receipt incomplete')
    jobs = api(f'/actions/runs/{args.run}/attempts/1/jobs')['jobs']
    check(len(jobs) == 2 and all(j['conclusion'] == 'success' and j['run_id'] == args.run for j in jobs),
          'unexpected Actions jobs')
    gate, = [j for j in jobs if j['name'] == GATE]
    receipt, = [j for j in jobs if j['id'] != job]
    check(gate['id'] == job and gate['runner_id'] == runner and gate['runner_name'] == name and gate['labels'] == [LABEL],
          'different runner or queued job')
    local, = re.findall(r'(?m)^PRISM_VM_RESULT run=(\d+) manifest=([0-9a-f]{64}) free_mib=(\d+)$', args.output.read_text())
    check(local[0] == str(args.run) and int(local[2]) >= 512 and
          re.fullmatch(r'governance / PRISM receipt [0-9a-f]{64}\.'+local[1], receipt['name']), 'different measurement')
    check(not api('/actions/runners')['total_count'] and not api(f'/actions/runs/{args.run}/artifacts')['total_count'],
          'unexpected persistent runner or artifacts')
    return {'status': 'runner_observed', 'run': args.run, 'job': job, 'runner': runner, 'execution_sha256': local[1],
            'requires_ci_verify': True, 'can_checkpoint': False, 'can_freeze': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gh', default='gh')
    parser.add_argument('--profile', type=Path, required=True)
    parser.add_argument('--profile-sha256', required=True)
    parser.add_argument('--supply', action='store_true')
    parser.add_argument('--run', type=int)
    parser.add_argument('--pr', type=int)
    parser.add_argument('--head')
    parser.add_argument('--merge')
    parser.add_argument('--request-sha256')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    check(os.getuid() != 0 and not os.getenv('GH_DEBUG'), 'expected an unprivileged operator without debug logs')
    raw = args.profile.read_bytes()
    check(sha256(raw).hexdigest() == args.profile_sha256, 'unreviewed profile')
    profile = args.profile_data = json.loads(raw)
    rule = policy(profile)
    root = args.profile.resolve(strict=True).parent
    hashes = profile['images']
    check(not root.is_relative_to('/mnt') and ',' not in str(root) and not (root/'qualification.sqfs').exists()
          and set(hashes) == set(FILES[:-1]) and all(not (root/k).is_symlink() and (root/k).is_file()
          and sha(root/k) == v for k, v in hashes.items()) and all(re.fullmatch('sha256:[a-f0-9]{64}', profile[k])
          for k in ('qemu', 'proxy')), 'wrong image set')
    api, gh, base = operator_api(args.gh, REPO)
    check(not api('/actions/runners')['total_count'], 'another runner exists')
    if not args.supply:
        check(all(x is None for x in (args.pr, args.head, args.merge, args.run, args.request_sha256, args.output)),
              'preflight does not register a runner')
        secret = target(api, rule)
        return {'status': 'preflight_only', 'base': rule['base'], 'gate': rule['gate'], 'secret_present': secret, 'registered': False}
    check(args.pr and args.run and min(args.pr, args.run) > 0 and args.output and args.output.is_absolute()
          and args.output.parent.is_dir() and not args.output.exists() and not args.output.is_symlink()
          and all(re.fullmatch('[a-f0-9]{40}', pin or '') for pin in (args.head, args.merge))
          and re.fullmatch('[a-f0-9]{64}', args.request_sha256 or ''), 'expected explicit PR, run and trusted pins')
    job = admission(api, args)
    name = f'prism-stage0-{args.run}'
    with one_runner(api, gh, base, name, LABEL) as (runner, config):
        check(admission(api, args) == job, 'changed queue')
        boot(root, profile['qemu'], profile['proxy'], args.output, hashes, config=config,
             chip=f"{args.run}:{args.pr}:{args.merge}:{rule['gate']}:{rule['base']}")
    return execution(api, args, job, runner, name)


if __name__ == '__main__':
    print(json.dumps(main(), indent=2))
