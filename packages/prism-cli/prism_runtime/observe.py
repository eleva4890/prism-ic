"""Explicit read-only GitHub observation. Never accept API results from chip data or stdin."""
from datetime import datetime
from prism_core.attestation import UNDINE_GATE, ci_subject, hg1_dossier, positive_id
from prism_core.canonical import commit_sha, digest
from prism_runtime import github, release
from prism_runtime.github import get, require_origin, require_target
from prism_runtime.ci import gate_ci
from prism_runtime.documents import load_json
from prism_runtime.git_snapshot import Source, require_external
from prism_runtime.phase0 import reviewed_submission
from prism_runtime.scaffold import CALLER, REPOSITORY, WORKFLOW


def _matches(obj, **expected):
    return isinstance(obj, dict) and all(type(obj.get(k)) is type(v) and obj[k] == v for k, v in expected.items())


def _check(ok, label):
    if not ok:
        raise ValueError('external CI not established: ' + label)


def _pr(repo, repo_id, number, result, merged=None, approved_at=None):
    data = require_target(repo, merged or result['base_sha'])
    _check(_matches(data, id=repo_id), 'repository identity')
    pr = get(repo, f'pulls/{number}')
    if merged:
        _check(_matches(pr, number=number, state='closed', merged=True, merge_commit_sha=merged)
               and isinstance(pr.get('merged_at'), str) and pr['merged_at'].endswith('Z')
               and type(approved_at) is int and datetime.fromisoformat(pr['merged_at']).timestamp() >= approved_at,
               'exact manual PR merge after approval required')
    else:
        _check(_matches(pr, number=number, state='open', merged=False, mergeable=True,
                        merge_commit_sha=result['merge_sha']), 'open, current, mergeable PR')
    for side in ('base', 'head'):
        ref = pr.get(side)
        _check(_matches(ref, sha=result[side + '_sha']) and (side != 'base' or ref.get('ref') == 'main')
               and _matches(ref.get('repo'), id=repo_id, full_name=repo), 'PR ' + side)
    if merged:
        return pr
    merge = get(repo, f'git/ref/pull/{number}/merge')
    _check(_matches(merge, ref=f'refs/pull/{number}/merge') and
           _matches(merge.get('object'), type='commit', sha=result['merge_sha']), 'current test merge')


def _merged_links(repo, pr, run, latest):
    """An empty Actions link list is usable only after a verified manual merge."""
    branch = pr['head'].get('ref')
    _check(isinstance(branch, str) and branch and run.get('head_branch') == branch
           and latest.get('head_branch') == branch and latest.get('pull_requests') == [],
           'inconsistent merged run or branch')
    identity = dict(id=positive_id(pr.get('id')), number=pr['number'], state='closed',
                    merge_commit_sha=pr['merge_commit_sha'], merged_at=pr['merged_at'])
    for sha in (pr['head']['sha'], pr['merge_commit_sha']):
        # Ask for two entries so a second association cannot hide on page two.
        hits = github._api(f'repos/{repo}/commits/{commit_sha(sha)}/pulls?per_page=2')
        _check(isinstance(hits, list) and len(hits) == 1, 'commit is not uniquely bound to a PR')
        linked = hits[0]
        _check(_matches(linked, **identity), 'commit points to a different merged PR')
        for side in ('base', 'head'):
            ref, expected = linked.get(side), pr[side]
            _check(_matches(ref, ref=expected['ref'], sha=expected['sha'])
                   and _matches(ref.get('repo'), id=expected['repo']['id'], full_name=repo),
                   'different merged PR ' + side)
    return identity['id'], identity['merged_at'], branch


def _latest(repo, repo_id, number, result, merged_pr):
    # Never filter by successful conclusion. An intervening queued run must supersede old success.
    head = result['head_sha']
    endpoint = 'actions/workflows/' + CALLER.rsplit('/', 1)[1]
    workflow = get(repo, endpoint)
    _check(_matches(workflow, path=CALLER, state='active'), 'caller is missing or disabled')
    page = get(repo, f'{endpoint}/runs?event=pull_request&head_sha={head}&per_page=100')
    runs = page.get('workflow_runs')
    _check(isinstance(runs, list) and 0 < len(runs) <= 100 and _matches(page, total_count=len(runs))
           and all(isinstance(run, dict) for run in runs), 'missing or incomplete run list')
    numbers = [positive_id(run.get('run_number')) for run in runs]
    _check(len(set(numbers)) == len(numbers), 'ambiguous run order')
    latest = runs[numbers.index(max(numbers))]
    run_id, attempt = positive_id(latest.get('id')), positive_id(latest.get('run_attempt'))
    expected = dict(id=run_id, run_number=max(numbers), run_attempt=attempt, event='pull_request',
                    path=CALLER, head_sha=head, status='completed', conclusion='success',
                    workflow_id=positive_id(workflow.get('id')))
    _check(_matches(latest, **expected), 'latest run not successful for this caller and head')
    run = get(repo, f'actions/runs/{run_id}')
    _check(_matches(run, **expected) and all(_matches(run.get(k), id=repo_id, full_name=repo)
           for k in ('repository', 'head_repository')), 'run identity or attempt changed')
    refs = run.get('referenced_workflows')
    pin = result['base_ci_sha']
    _check(isinstance(refs, list) and len(refs) == 1 and
           _matches(refs[0], path=f'{REPOSITORY}/{WORKFLOW}@{pin}', sha=pin), 'reusable workflow pin')
    if merged_pr is not None and run.get('pull_requests') == []:
        return run_id, attempt, _merged_links(repo, merged_pr, run, latest)
    for source in ((run, latest) if merged_pr is not None else (run,)):
        links = source.get('pull_requests')
        _check(isinstance(links, list) and len(links) == 1 and _matches(links[0], number=number)
               and all(_matches(links[0].get(side), sha=result[side + '_sha']) for side in ('base', 'head')),
               'run is not uniquely bound to the PR')
    return run_id, attempt, None


def observe(root, result, *, repo, repo_id, number, engine_sha, ci_sha, merged=None, approved_at=None, approved_ci=None):
    """Check current PR, latest attempt, and both exact job names across a second read."""
    require_origin(root, repo, mode=result['domain'])
    if result['domain'] == 'undine':
        from prism_runtime.undine_ci import repository
        _check(repo == repository(result['recipe']), 'wrong repository for this Undine recipe')
    positive_id(repo_id)
    positive_id(number)
    if merged is not None:
        commit_sha(merged)
        _check(result.get('schema') == UNDINE_GATE and isinstance(approved_ci, dict),
               'signed HG1 CI subject required for merged PR')
    pr = _pr(repo, repo_id, number, result, merged, approved_at)
    run_id, attempt, binding = _latest(repo, repo_id, number, result, pr)
    data = get(repo, f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100')
    jobs = data.get('jobs')
    _check(_matches(data, total_count=2) and isinstance(jobs, list) and len(jobs) == 2 and all(
        _matches(job, run_id=run_id, run_attempt=attempt, head_sha=result['head_sha'], status='completed',
                 conclusion='success') and isinstance(job.get('name'), str) for job in jobs)
        and len({positive_id(j.get('id')) for j in jobs}) == 2, 'missing, failed or different machine receipt')
    prefix = 'governance / PRISM receipt '
    execution = None
    if result['domain'] == 'undine':
        proofs = [j['name'].partition('.')[2] for j in jobs if j['name'].startswith(prefix)]
        _check(len(proofs) == 1, 'missing native execution proof')
        execution = proofs[0]
    subject = ci_subject(result, repository=repo, repository_id=repo_id, pr=number, engine_sha=engine_sha,
                         ci_sha=ci_sha, run_id=run_id, attempt=attempt, execution=execution)
    expected = {'governance / prism-gate', prefix + digest(subject) + ('.'+execution if execution else '')}
    _check({job['name'] for job in jobs} == expected, 'missing, failed or different machine receipt')
    if result['domain'] == 'undine':
        gate = next(j for j in jobs if j['name'] == 'governance / prism-gate')
        _check(isinstance(gate.get('labels'), list) and 'prism-undine-ephemeral-v1' in gate['labels']
               and positive_id(gate.get('runner_id')), 'wrong native runner')
    if merged is not None:
        _check(digest(subject) == digest(approved_ci), 'different signed CI subject')
        if binding is not None:
            _check(all(isinstance(j.get('completed_at'), str) and j['completed_at'].endswith('Z')
                       and datetime.fromisoformat(j['completed_at']).timestamp() <= approved_at for j in jobs),
                   'CI jobs must have completed before approval')
    _check(_latest(repo, repo_id, number, result, pr) == (run_id, attempt, binding),
           'new run or retry or changed PR binding')
    again = _pr(repo, repo_id, number, result, merged, approved_at)
    if binding is not None:
        _check((positive_id(again.get('id')), again['merged_at'], again['head'].get('ref')) == binding,
               'merged PR changed during verification')
    return subject


def verify_external(root, base, head, merge, *, repo, repo_id, number, engine, engine_sha, ci_sha,
                    mode, submission=None, sha256_pin=None, feedback=None, evidence=None, manifest_pin=None,
                    merged=None, approved_at=None, approved_ci=None):
    root, engine = root.resolve(strict=True), engine.resolve(strict=True)
    if mode not in ('mock', 'undine'):
        raise ValueError('explicit PRISM mode required')
    native = mode == 'undine'
    if not native and any(x is not None for x in (evidence, manifest_pin, merged)):
        raise ValueError('native evidence and activation require Undine mode')
    if native:
        if None in (submission, sha256_pin, evidence, manifest_pin):
            raise ValueError('expected original Undine submission and measurement with trusted digests')
        release.verify_local(root, engine, engine_sha, ci_sha)
    else:
        release.verify_engine(root, engine, engine_sha, ci_sha)
    current = Source.open(root, commit_sha(merged or merge))
    files = current.read_head()
    result = gate_ci(root, base, head, merged or merge, mode=mode, engine_sha=engine_sha if native else None)
    _check(result['base_ci_sha'] == ci_sha and result['result'] == 'Pass', 'local replay or expected pin')
    review = draft = None
    if native or result['schema'] == 'prism.mock-hg1-ci/v1':
        if native:
            from prism_runtime.undine_ci import reviewed
            review, request = reviewed(root, base, ci_sha, engine_sha, submission, sha256_pin, evidence, manifest_pin)
            _check(digest(request) == result['request_sha256'], 'different Undine review, manifest or raw')
        else:
            review = reviewed_submission(root, base, result['epoch'], ci_sha, submission, sha256_pin)
        _check(review['submission_sha256'] == result['submission_sha256'], 'different HG1 submission')
        if feedback is not None:
            require_external(root, feedback)
            draft = load_json(feedback)
    elif any(x is not None for x in (submission, sha256_pin, feedback)):
        raise ValueError('only an HG1 request can carry review material')
    # Activation independently replayed the actual ordered merge above. The API receipt was for
    # the ephemeral test SHA with identical tree/parents. Never claim CI ran on the final SHA.
    if merged:
        result = {**result, 'merge_sha': commit_sha(merge)}
    subject = observe(root, result, repo=repo, repo_id=repo_id, number=number, engine_sha=engine_sha,
                      ci_sha=ci_sha, merged=merged, approved_at=approved_at, approved_ci=approved_ci)
    if current.read_head() != files:
        raise ValueError('changed local test merge during CI verification')
    return {'schema': 'prism.ci-observation/v1', 'domain': mode, 'status': 'matched', 'subject': subject,
            'subject_sha256': digest(subject), 'hg1': hg1_dossier(result, subject, review, draft) if review else None,
            'review_authenticated': False, 'can_promote': False, 'can_freeze': False, 'can_checkpoint': False,
            'can_merge': False, 'can_apply_eco': False, **({'verified_merge': merged} if merged else {})}
