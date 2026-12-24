"""Independent, reference-only bank measurement. No HG1, HG2 or production receipt."""
from . import bank_gates, buffer_bank, meso
from .attestation import positive_id
from .canonical import commit_sha, digest, fields, hex_digest
from .tt_origin import latest, page, require, require_dispatch, rows_by

CALLER = '.github/workflows/prism-bank.yml'
REPO = 'eleva4890/prism-dac4-hg2-rehearsal'
PREFIX = 'independent / PRISM bank proof '


def _sources(sources):
    fields(sources, bank_gates.WORKS, 'source inventory')
    for name, source in sources.items():
        buffer_bank.geometry(source)
        if name != source['work']:
            raise ValueError('out-of-scope source')


def transfer_inputs(records):
    bank_gates.measured(records)
    return {'sources': {w: r['source'] for w, r in records.items()},
            'measurements': {w: digest(r) for w, r in records.items()}}


def subject(request):
    fields(request, ('schema', 'repo_id', 'head', 'ci_sha', 'engine_sha', 'sources', 'plan', 'environment', 'transfers'),
           'protected bank request')
    positive_id(request['repo_id'])
    hex_digest(request['environment'], 'environment')
    if (request['schema'] != 'prism.bank-request/v2'
            or len({commit_sha(request[k]) for k in ('head', 'ci_sha', 'engine_sha')}) != 3):
        raise ValueError('different bank domain or pins')
    _sources(request['sources'])
    meso.validate(request['plan'])
    transfers = request['transfers']
    if not isinstance(transfers, list) or len(transfers) != len(request['plan']['history']):
        raise ValueError('incomplete transfer inputs')
    for step in transfers:
        fields(step, ('sources', 'measurements'), 'transfer inputs')
        _sources(step['sources'])
        fields(step['measurements'], bank_gates.WORKS, 'transfer measurement inventory')
        for pin in step['measurements'].values():
            hex_digest(pin, 'transfer measurement')
    fields(request['plan']['allocations'], bank_gates.WORKS, 'budget inventory')
    frozen = bank_gates.initial()
    if any(request['plan'][k] != frozen[k] for k in ('rules', 'total', 'reserve', 'modes', 'pairs')):
        raise ValueError('outside frozen bank profile')
    return digest([REPO, CALLER, request, buffer_bank.PROFILE, bank_gates.graph()])


def proof(request, records, run, attempt, *, history_records):
    pin = subject(request)
    if positive_id(attempt) != 1:
        raise ValueError('retry not allowed')
    facts = bank_gates.measured(records)
    for name, record in records.items():
        if record['source'] != request['sources'][name] or record['environment'] != request['environment']:
            raise ValueError('changed design or toolchain')
    report = meso.audit(request['plan'], {w: row['budget'] for w, row in facts.items()})
    plan = bank_gates.initial()
    if len(history_records) != len(request['transfers']):
        raise ValueError('incomplete transfer measurement history')
    for (donor, receiver), step, rows in zip(request['plan']['history'], request['transfers'], history_records, strict=True):
        if transfer_inputs(rows) != step or any(r['environment'] != request['environment'] for r in rows.values()):
            raise ValueError('changed transfer design, measurement or toolchain')
        measured = bank_gates.measured(rows)
        change = meso.propose(plan, {w: row['budget'] for w, row in measured.items()},
                              {w: row['digest'] for w, row in measured.items()}, receiver, donor)
        if change['level'] != 1:
            raise ValueError('unapproved redistribution')
        plan = change['candidate']
    if plan != request['plan'] or not report['balanced']:
        raise ValueError('bank not balanced')
    return digest({'schema': 'prism.bank-execution/v1', 'run': positive_id(run), 'attempt': attempt,
                   'subject': pin, 'measurements': facts, 'audit': report})


def verify(request, records, grant, workflow, runs, detail, retry, jobs, reusable, *, history_records):
    fields(grant, ('request_sha256', 'run', 'attempt', 'runner_id'), 'runner grant')
    head = request['head']
    newest = latest(workflow, runs, CALLER, head)
    run, attempt = newest['id'], newest['run_attempt']
    if (positive_id(grant['run']) != run or positive_id(grant['attempt']) != attempt
            or grant['request_sha256'] != subject(request)):
        raise ValueError('stale runner grant')
    for row in (newest, detail, retry):
        require_dispatch(row, newest, REPO, request['repo_id'], head, CALLER, run, attempt)
    for row in (detail, retry):
        refs = row.get('referenced_workflows')
        if not isinstance(refs, list) or len(refs) != 1:
            raise ValueError('wrong number of pinned workflows')
        require(refs[0], path=reusable, sha=request['ci_sha'])
    expected = proof(request, records, run, attempt, history_records=history_records)
    rows = rows_by(page(jobs, 'jobs'), 'name')
    fields(rows, ('independent / prism-bank', PREFIX+expected), 'bank jobs')
    measure, receipt = rows['independent / prism-bank'], rows[PREFIX+expected]
    if positive_id(measure['id']) == positive_id(receipt['id']):
        raise ValueError('duplicate job')
    require(measure, labels=['self-hosted', 'prism-undine-ephemeral-v1'], runner_id=positive_id(grant['runner_id']))
    require(receipt, labels=['ubuntu-24.04'])
    for job, label in ((measure, 'Rebuild reference bank'), (receipt, 'Check comparison')):
        require(job, head_sha=head, run_id=run, run_attempt=attempt, status='completed', conclusion='success')
        require(rows_by(job.get('steps'), 'name').get(label), status='completed', conclusion='success')
    return {'proof': expected, 'grant': grant, 'jobs': [measure['id'], receipt['id']],
            'verified_keys': {w: digest(r) for w, r in records.items()}, 'reference_only': True}
