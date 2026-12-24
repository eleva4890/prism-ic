"""Bind a protected runner assignment, live jobs and fresh independent measurements."""
from .attestation import positive_id
from .canonical import digest, fields, hex_digest
from .tt_origin import page, require, require_dispatch, rows_by

CALLER = '.github/workflows/prism-hg2.yml'
MEASURE = 'independent / prism-hg2'
PREFIX = 'independent / PRISM HG2 receipt '
RUNNER = 'prism-undine-ephemeral-v1'
IDS = ('workflow_id', 'run_number', 'job_id', 'runner_id', 'receipt_job_id')


def audit(row):
    fields(row, (*IDS, 'execution_sha256'), 'independent CI audit')
    for key in IDS:
        positive_id(row[key])
    if row['job_id'] == row['receipt_job_id']:
        raise ValueError('expected distinct measurement and receipt jobs')
    hex_digest(row['execution_sha256'], 'independent execution')
    return row


def assignment(subject, run, attempt, runner):
    """Non-secret tuple supplied by the trusted scheduler, never by the job result."""
    return {'request_sha256': hex_digest(subject, 'measurement request'), 'run': positive_id(run),
            'attempt': positive_id(attempt), 'runner_id': positive_id(runner)}


def check_assignment(grant, subject, generation, *, rehearsal):
    fields(grant, ('request_sha256', 'run', 'attempt', 'runner_id'), 'independent runner assignment')
    expected = assignment(subject, grant['run'], grant['attempt'], grant['runner_id'])
    if (type(rehearsal) is not bool or grant != expected or grant['run'] == positive_id(generation)
            or (rehearsal and grant['attempt'] != 1)):
        raise ValueError('different request or invalid independent runner assignment')
    return expected


def execution(subject, result, run, attempt, runner, *, rehearsal):
    """Reconstruct the execution digest without reading a claimed receipt suffix."""
    if type(rehearsal) is not bool:
        raise ValueError('invalid independent measurement domain')
    schema = 'prism.dac-reference-execution/v1' if rehearsal else 'prism.hg2-execution/v1'
    return digest({'schema': schema, 'request': hex_digest(subject, 'measurement request'),
                   'run': positive_id(run), 'attempt': positive_id(attempt), 'runner_id': positive_id(runner),
                   'result': hex_digest(result, 'independent result')})


def receipt(subject, result, run, attempt, runner, *, rehearsal):
    """Expected check name only. The two domains cannot accept each other's receipts."""
    record = execution(subject, result, run, attempt, runner, rehearsal=rehearsal)
    schema = 'prism.dac-hg2-ci/v1' if rehearsal else 'prism.hg2-ci/v1'
    binding = digest({'schema': schema, 'subject_sha256': subject, 'result_sha256': result,
                      'run': run, 'attempt': attempt, 'execution_sha256': record})
    return PREFIX + binding + '.' + record


def identify(candidate, newest):
    run = positive_id(newest.get('id'))
    attempt = positive_id(newest.get('run_attempt'))
    if run == candidate['artifact_run']:
        raise ValueError('independent CI cannot reuse the submission run')
    require_dispatch(newest, newest, candidate['repo'], candidate['repo_id'], candidate['head'], CALLER, run, attempt)
    return run, attempt


def verify_dispatch(candidate, newest, detail, retry, reusable):
    run, attempt = newest['id'], newest['run_attempt']
    for row in (detail, retry):
        require_dispatch(row, newest, candidate['repo'], candidate['repo_id'], candidate['head'], CALLER, run, attempt)
        refs = row.get('referenced_workflows')
        if not isinstance(refs, list) or len(refs) != 1:
            raise ValueError('expected exactly one independent reusable workflow')
        require(refs[0], path=reusable, sha=candidate['ci_sha'])


def verify_jobs(candidate, subject, result, newest, jobs, grant, *, rehearsal):
    run, attempt = newest['id'], newest['run_attempt']
    rows = rows_by(page(jobs, 'jobs'), 'name')
    if len(rows) != 2 or MEASURE not in rows:
        raise ValueError('expected HG2 measurement and receipt jobs')
    measure = rows.pop(MEASURE)
    name, proof = rows.popitem()
    authorized = check_assignment(grant, subject, candidate['artifact_run'], rehearsal=rehearsal)
    runner = positive_id(measure.get('runner_id'))
    if authorized != assignment(subject, run, attempt, runner):
        raise ValueError('independent HG2 receipt from a different run, attempt or runner')
    expected = receipt(subject, result, run, attempt, runner, rehearsal=rehearsal)
    if name != expected:
        raise ValueError('different independent HG2 receipt')
    for job, step in ((measure, 'Remeasure frozen DAC'), (proof, 'Confirm HG2 receipt')):
        require(job, run_id=run, run_attempt=attempt, head_sha=candidate['head'],
                status='completed', conclusion='success')
        steps = rows_by(job.get('steps'), 'name')
        require(steps.get(step), status='completed', conclusion='success')
    labels = measure.get('labels')
    if labels != ['self-hosted', RUNNER]:
        raise ValueError('different independent HG2 runner')
    require(proof, labels=['ubuntu-24.04'])
    observation = audit({'workflow_id': newest['workflow_id'], 'run_number': newest['run_number'],
                         'job_id': measure['id'], 'runner_id': runner,
                         'receipt_job_id': proof['id'], 'execution_sha256': expected.rsplit('.', 1)[1]})
    return {'run': run, 'attempt': attempt, 'head': candidate['head'], 'repo_id': candidate['repo_id'],
            'ci_sha': candidate['ci_sha'], 'result_sha256': result, 'conclusion': 'success', 'audit': observation}
