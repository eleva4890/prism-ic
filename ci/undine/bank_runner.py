"""Qualification and operator for the private bank experiment. Never push, dispatch or approve."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

from assemble import REPO, check, sha
from bank_image import BASE, CI, ENGINE, PROXY, QEMU
import hg2_runner as vm
from offline import BANK_FILES
from prism_core import bank_ci as policy, bank_gates as gates, buffer_bank as bank, tt_origin as origin
from prism_core.attestation import positive_id
from prism_core.canonical import canonical, commit_sha, digest, fields
from prism_runtime import bank_acceptance, bank_ci as job, release
from prism_runtime.buffer_bank import measure
from prism_runtime.scaffold import outside_git

MEASURE = 'independent / prism-bank'
SOURCES = {w: bank.design(w, width, 2) for w, width in zip(gates.WORKS, (4, 2, 1), strict=True)}


def inventory():
    sources = {f'workspace/cells/{w}/design.json': canonical(s) for w, s in SOURCES.items()}
    return {vm.ci.CALLER: vm.hg2_ci.caller(vm.CI, rehearsal=True), policy.CALLER: job.caller(CI), **sources}


def identity():
    release.identity(Path('/opt/prism/bank/input'), REPO, ENGINE)
    release.locked(REPO, ENGINE)
    blob = release.workflow_blob(REPO, ENGINE, CI, policy.CALLER)
    check(blob == (REPO/policy.CALLER).read_bytes() and blob.count(ENGINE.encode()) == 1,
          'different bank workflow or engine')


def profile(path, expected):
    doc = vm.checked_media(path, expected, BANK_FILES[:-1], ENGINE, CI)
    check(doc['qemu'] == QEMU and doc['proxy'] == PROXY and
          all(doc['images'][k] == BASE[k] for k in ('kernel', 'eda.sqfs')), 'unexpected bank base')
    return doc


def prepare(head):
    """Recompute both design selection and the authorized Level 1 change before any dispatch."""
    commit_sha(head)
    records = {}

    def run(source):
        row = measure(source)
        if source == SOURCES[source['work']]:
            records[source['work']] = row
        return row

    result = bank_acceptance.exercise(run, measure, head)
    check(all(result['measurements'][w]['source'] == s for w, s in SOURCES.items()), 'reference selection changed')
    history = [records]
    request = {'schema': 'prism.bank-request/v2', 'head': head, 'engine_sha': ENGINE, 'ci_sha': CI,
               'repo_id': vm.REPO_ID, 'sources': SOURCES, 'plan': result['proposal']['candidate'],
               'environment': records['W_clock']['environment'], 'transfers': [policy.transfer_inputs(r) for r in history]}
    policy.proof(request, records, 1, 1, history_records=history)
    return request, records, history


def target(api, request):
    policy.subject(request)
    check((request['engine_sha'], request['ci_sha'], request['repo_id'], request['sources'])
          == (ENGINE, CI, vm.REPO_ID, SOURCES) and policy.REPO == vm.policy.REPO, 'unexpected reference target')
    workflows = vm.rehearsal_target(api, request['head'], inventory())
    indexed = origin.rows_by(workflows, 'path')
    fields(indexed, (vm.ci.CALLER, policy.CALLER), 'reference workflow inventory')
    origin.require(indexed[vm.ci.CALLER], id=vm.WORKFLOW, state='active')
    origin.require(indexed[policy.CALLER], state='active')
    return positive_id(indexed[policy.CALLER]['id'])


def queued(api, request, run):
    workflow = target(api, request)
    return workflow, vm.queued_job(api, request['head'], run, workflow, policy.CALLER, MEASURE, job.reusable(CI), CI)


def assignment(request, run, runner):
    return {'request_sha256': policy.subject(request), 'run': positive_id(run),
            'runner_id': positive_id(runner), 'attempt': 1}


def disks(base, doc, request, grant):
    check(grant == assignment(request, grant['run'], grant['runner_id']), 'unexpected grant')
    return vm.media_copy(base, doc, {'request.json': canonical(request), 'authorization.json': canonical(grant)})


def qualify(base, doc, request, records, history, output, *, network=False):
    grant = assignment(request, 1, 1)
    expected = policy.proof(request, records, 1, 1, history_records=history)
    offline = output/'offline.log'
    with disks(base, doc, request, grant) as (root, hashes):
        vm.run_offline(root, doc, offline, bank=True)
        value = vm.offline_result(offline.read_text().splitlines(), expected, marker='PRISM_BANK_OFFLINE=')
        if network:
            vm.boot(root, doc['qemu'], doc['proxy'], output/'network.log', hashes, bank=True)
    return {'schema': 'prism.bank-vm-qualification/v1', 'profile': digest(doc), 'request_sha256': policy.subject(request),
            'measurements': {w: digest(r) for w, r in records.items()}, 'offline_sha256': sha(offline),
            'output_sha256': value, 'network_checked': network, 'registered': False, 'external_ci': False,
            'reference_only': True, 'can_promote': False, 'can_tapeout': False}


def supply(api, gh, endpoint, base, doc, request, records, history, output, run):
    workflow, job_id = queued(api, request, run)
    result = qualify(base, doc, request, records, history, output, network=True)
    check(queued(api, request, run) == (workflow, job_id), 'dispatch changed during qualification')
    log = output/'guest.log'
    with vm.one_runner(api, gh, endpoint, f'prism-bank-{run}', *vm.LABELS) as (runner, config):
        grant = assignment(request, run, runner)
        with disks(base, doc, request, grant) as (root, hashes):
            check(queued(api, request, run) == (workflow, job_id), 'dispatch changed before boot')
            vm.boot(root, doc['qemu'], doc['proxy'], log, hashes, config=config, bank=True)
    vm.guest_result(log.read_text(), run, grant['request_sha256'])
    for _ in range(45):
        if api(f'/actions/runs/{run}')['status'] == 'completed':
            break
        time.sleep(2)
    check(target(api, request) == workflow, 'workflow changed')
    for path in ('/actions/runners', f'/actions/runs/{run}/artifacts'):
        origin.require(api(path), total_count=0)
    live = job.observe(request, records, grant, history_records=history)
    check(live['jobs'][0] == job_id, 'different measurement job')
    # The authenticated comparison proves measurements only. Do not synthesize Reviewer decisions.
    return {'qualification': result, 'independent_ci': live, 'guest_log_sha256': sha(log), 'external_ci': True,
            'review': 'Unverified', 'reference_only': True, 'can_promote': False, 'can_tapeout': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--head')
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--profile-sha256')
    parser.add_argument('--request-sha256')
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument('--stage', action='store_true')
    options.add_argument('--plan', action='store_true')
    options.add_argument('--offline', action='store_true')
    options.add_argument('--supply', type=int, metavar='RUN')
    args = parser.parse_args()
    check(os.getuid() != 0 and not os.getenv('GH_DEBUG') and not sys.flags.optimize, 'invalid operator environment')
    os.umask(0o077)
    identity()
    output, _ = outside_git(args.output)
    check(not output.is_relative_to('/mnt'), 'use private Linux storage')
    output.mkdir(mode=0o700)
    if args.stage:
        for name, data in inventory().items():
            (output/name).parent.mkdir(parents=True, exist_ok=True)
            with (output/name).open('xb') as stream:
                stream.write(data)
        return
    request, records, history = prepare(args.head)
    pin = policy.subject(request)
    if args.plan:
        answer = {'request': request, 'request_sha256': pin, 'external_ci': False}
    else:
        check(pin == args.request_sha256, 'changed request')
        path = args.profile.resolve(strict=True)
        check(not path.is_relative_to('/mnt'), 'expected private VM media')
        doc = profile(path, args.profile_sha256)
        if args.offline:
            answer = qualify(path.parent, doc, request, records, history, output)
        else:
            api, gh, endpoint = vm.operator_api('gh', policy.REPO)
            answer = supply(api, gh, endpoint, path.parent, doc, request, records, history, output, args.supply)
    with (output/'result.json').open('xb') as stream:
        stream.write(canonical(answer))
    print(json.dumps({'request_sha256': pin, 'external_ci': answer['external_ci'], 'can_promote': False}))


if __name__ == '__main__':
    main()
