"""GitHub observations for custom_gds. The chip and submission repository have distinct Git histories."""
import hashlib
import re

from .attestation import positive_id
from .canonical import commit_sha, digest, fields, hex_digest
from .dac_submission import require_recipe, source_paths, submission_paths

WORKFLOW = '.github/workflows/gds.yaml'
CHECKOUT = 'de0fac2e4500dabe0009e67214ff5f5447ce83dd'
STEPS = {'gds': ('Checkout sources', 'Build tt_submission'), 'precheck': ('Check tt_submission',)}


def require(row, **expected):
    if not isinstance(row, dict):
        raise ValueError('invalid GitHub object')
    for key, value in expected.items():
        if type(row.get(key)) is not type(value) or row[key] != value:
            raise ValueError(f'GitHub origin mismatch: {key}')


def rows_by(items, key):
    if not isinstance(items, list) or not items:
        raise ValueError(f'empty or invalid GitHub list: {key}')
    indexed = {}
    for item in items:
        value = item.get(key) if isinstance(item, dict) else None
        if type(value) is not str or not value or value in indexed:
            raise ValueError(f'duplicate or invalid GitHub entry: {key}')
        indexed[value] = item
    return indexed


def page(data, key):
    items = data.get(key) if isinstance(data, dict) else None
    if (not isinstance(items, list) or not 0 < len(items) <= 100
            or not all(isinstance(row, dict) for row in items)
            or len({positive_id(row.get('id')) for row in items}) != len(items)):
        raise ValueError(f'incomplete or ambiguous GitHub page: {key}')
    require(data, total_count=len(items))
    return items


def git_object(kind, data):
    return hashlib.sha1(f'{kind} {len(data)}\0'.encode() + data).hexdigest()


def verify_tree(tree, root, files):
    """Rebuild all directory IDs from the expected bytes. Git sorts directories as name/."""
    require(tree, sha=commit_sha(root), truncated=False)
    rows = rows_by(tree['tree'], 'path')
    dirs = {k[:i] for k in files for i, c in enumerate(k) if c == '/'}
    if set(rows) != set(files) | dirs:
        raise ValueError('unexpected submission repository contents')
    objects = {}
    for path, data in files.items():
        blob = git_object('blob', data)
        require(rows[path], type='blob', mode='100644', size=len(data), sha=blob)
        objects[path] = blob
    for directory in sorted(dirs | {''}, key=len, reverse=True):
        entries = {}
        for path, oid in objects.items():
            parent, _, name = path.rpartition('/')
            if parent == directory:
                mode = '40000' if path in dirs else '100644'
                entries[name+('/' if path in dirs else '')] = f'{mode} {name}\0'.encode() + bytes.fromhex(oid)
        calculated = git_object('tree', b''.join(entries[k] for k in sorted(entries)))
        if directory:
            require(rows[directory], type='tree', mode='040000', sha=calculated)
            objects[directory] = calculated
        elif calculated != root:
            raise ValueError('different submission Git root tree')


def latest(workflow, runs, path, head):
    """All statuses count. Refuse hidden pages or an ambiguous order."""
    require(workflow, path=path, state='active')
    workflow_id = positive_id(workflow.get('id'))
    items = page(runs, 'workflow_runs')
    numbers = {positive_id(row.get('run_number')) for row in items}
    if len(numbers) != len(items):
        raise ValueError('ambiguous run order')
    for row in items:
        require(row, workflow_id=workflow_id, head_sha=head)
    return max(items, key=lambda run: run['run_number'])


def require_dispatch(row, newest, repo, repo_id, head, path, run, attempt):
    require(row, id=positive_id(run), run_number=newest['run_number'], run_attempt=positive_id(attempt),
            event='workflow_dispatch', workflow_id=newest['workflow_id'], path=path,
            head_sha=head, head_branch='main', status='completed', conclusion='success')
    for key in ('repository', 'head_repository'):
        require(row.get(key), id=positive_id(repo_id), full_name=repo)


def verify_run(pins, repo_id, workflow, runs, detail):
    newest = latest(workflow, runs, WORKFLOW, pins['head'])
    for row in (newest, detail):
        # Artifact metadata identifies a run, but cannot disambiguate its attempts.
        require_dispatch(row, newest, pins['repo'], repo_id, pins['head'], WORKFLOW, pins['run'], 1)
    return {'workflow_id': newest['workflow_id'], 'run_number': newest['run_number'], 'attempt': 1}


def verify_jobs(pins, jobs):
    rows = rows_by(page(jobs, 'jobs'), 'name')
    if set(rows) != set(STEPS):
        raise ValueError('unexpected job set')
    for name, required in STEPS.items():
        row = rows[name]
        require(row, run_id=pins['run'], run_attempt=1, head_sha=pins['head'],
                status='completed', conclusion='success')
        steps = rows_by(row['steps'], 'name')
        numbers = []
        for step in required:
            if step not in steps:
                raise ValueError('missing custom_gds step')
            require(steps[step], status='completed', conclusion='success')
            numbers.append(positive_id(steps[step]['number']))
        if numbers != sorted(set(numbers)):
            raise ValueError('incorrect custom_gds step order')
    return {name: row['id'] for name, row in rows.items()}


def select_artifact(artifacts):
    matches = [a for a in page(artifacts, 'artifacts') if a['name'] == 'tt_submission']
    if len(matches) != 1:
        raise ValueError('expected one tt_submission artifact')
    return matches[0]


def verify_artifact(pins, repo_id, size, listed, detail):
    for row in (listed, detail):
        require(row, id=positive_id(listed['id']), name='tt_submission', size_in_bytes=size, expired=False,
                digest='sha256:' + pins['artifact_sha256'])
        if row is detail or 'workflow_run' in row:
            require(row['workflow_run'], id=pins['run'], repository_id=repo_id, head_repository_id=repo_id,
                    head_sha=pins['head'], head_branch='main')
    return listed['id']


def publication(candidate):
    """HG1 fixes the publication project and caller. The release commit is made after design."""
    if commit_sha(candidate['artifact_head']) == commit_sha(candidate['head']):
        raise ValueError('expected a separate submission commit')
    return validate_publication(candidate['target']['submission'], candidate['repo'], candidate['repo_id'])


def validate_publication(project, chip, chip_id):
    fields(project, ('repo', 'repo_id', 'caller_sha256'), 'submission project')
    repo = project['repo']
    if (not isinstance(repo, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*', repo)
            or repo.split('/')[0] != chip.split('/')[0]
            or repo.lower() == chip.lower() or repo.lower().endswith('.git')
            or positive_id(project['repo_id']) == positive_id(chip_id)):
        raise ValueError('expected a separate submission repository and commit under the chip owner')
    hex_digest(project['caller_sha256'], 'submission workflow')
    return project


def pins(candidate):
    return {'repo': publication(candidate)['repo'], 'head': candidate['artifact_head'],
            'run': positive_id(candidate['artifact_run']), 'license_sha256': candidate['files']['license'],
            'artifact_sha256': candidate['files']['archive']}


def source_hashes(candidate, top):
    paths = submission_paths(top)
    files = {path: candidate['files'][k] for k, path in paths.items()}
    return {**{src: files[dst] for src, dst in source_paths(top).items()}, 'LICENSE': files['LICENSE'],
            WORKFLOW: publication(candidate)['caller_sha256']}


def bind(audit, candidate, top):
    """Validate the projection shared by the independent verifier and the live GitHub reader."""
    require_recipe(candidate['target'])
    expected = pins(candidate)
    fields(audit, (*expected, 'schema', 'repo_id', 'tree', 'workflow_id', 'run_number', 'attempt',
                   'jobs', 'artifact_id', 'size', 'sources_sha256'), 'custom_gds origin')
    require(audit, **expected, schema='prism.dac-submission-origin/v1',
            repo_id=candidate['target']['submission']['repo_id'], attempt=1,
            sources_sha256=digest(source_hashes(candidate, top)))
    commit_sha(audit['tree'])
    for key in ('workflow_id', 'run_number', 'artifact_id', 'size'):
        positive_id(audit[key])
    fields(audit['jobs'], STEPS, 'custom_gds jobs')
    if len({positive_id(value) for value in audit['jobs'].values()}) != len(STEPS):
        raise ValueError('duplicate custom_gds jobs')
    return audit
