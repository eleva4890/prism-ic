"""Phase 0 requests bind an immutable skeleton and external review; they never freeze it."""
from hashlib import sha256
import re

from prism_core.canonical import canonical, digest, hex_digest
from prism_core.review import HG1
from .documents import parse_json, parse_quantities, read_file
from .gate import DAG, FLOORPLAN, HISTORY, PLAN, TB
from .git_snapshot import Source, same_child_tree, require_external
from .reviews import review_project
from .trials import insert_tree

REQUEST = re.compile(r'governance/hg1-[0-9]{3}\.json')


def submission_data(root, path, pin):
    if path is None:
        raise ValueError('expected external HG1 submission archive')
    require_external(root, path)
    data = read_file(path)
    if len(data) > 65536 or sha256(data).hexdigest() != hex_digest(pin, 'trusted HG1 submission'):
        raise ValueError('HG1 archive size or SHA-256 mismatch')
    answer = parse_json(data)
    if canonical(answer) != data:
        raise ValueError('HG1 archive not canonical')
    return answer


def reviewed_submission(root, base, epoch, ci_sha, path, pin):
    review = review_project(root, HG1, epoch, ci_sha=ci_sha, revision=base, submission=submission_data(root, path, pin))
    if review['status'] != 'pending_external_ci' or review['submission_sha256'] != pin:
        raise ValueError('HG1 review vetoed or archive not canonical')
    return review


def _request(files, report, submission_sha):
    facts = report['facts']
    path = f"governance/hg1-{facts['epoch']:03d}.json"
    if (path in files or facts['blockers'] or parse_json(files[HISTORY])['records']
            or parse_quantities(files[PLAN])['eco_history']):
        raise ValueError('HG1 requires an open, unapproved skeleton with no receipts or transfers')
    boundaries = (DAG, FLOORPLAN, PLAN, 'governance/inputs.json', TB, 'workspace/undine.lock')
    return path, {'schema': 'prism.hg1-request/v1', 'domain': 'mock', 'epoch': facts['epoch'],
                  'base_sha': facts['commit_sha'], 'ci_sha': facts['ci_sha'],
                  'contract_sha256': digest({p: sha256(files[p]).hexdigest() for p in boundaries}),
                  'facts_sha256': report['facts_sha256'], 'submission_sha256': hex_digest(submission_sha, 'submission')}


def hg1_request(root, base, epoch, ci_sha, submission, sha256_pin, *, branch=False):
    source = Source.open(root, base)
    files = source.read_head()
    review = reviewed_submission(source.root, base, epoch, ci_sha, submission, sha256_pin)
    path, request = _request(files, review, sha256_pin)
    return propose(source, files, path, request, branch)


def propose(source, files, path, request, branch):
    base = source.base
    name = f"prism/hg1-{request['epoch']}-{base}"
    if source.read_head() != files:
        raise ValueError('changed HG1 base')
    head = None
    if branch:
        tree = insert_tree(source.root, base, path, canonical(request))
        head = source.create_proposal(name, tree, base, b'Request Phase 0 machine verification only; no Freeze\n')
    return {'schema': 'prism.hg1-proposal/v1', 'domain': request['domain'],
            'status': 'branch_created' if branch else 'dry_run',
            'branch': name, 'head_sha': head, 'path': path, 'request': request, 'request_sha256': digest(request),
            'can_checkpoint': False, 'can_freeze': False, 'can_promote': False, 'can_merge': False}


def require_request_child(source, head, path):
    root, base, merge = source.root, source.base, source.head
    if path in source.original or not same_child_tree(root, base, head, merge):
        raise ValueError('expected an add-only HG1 request with one current parent')


def verify_hg1_merge(source, head, path, ci_sha):
    root, base, merge = source.root, source.base, source.head
    require_request_child(source, head, path)
    live = Source.open(root, merge)
    files = live.read_head()
    request = parse_json(files[path])
    epoch = parse_json(files['governance/inputs.json']).get('epoch')
    initial = review_project(root, HG1, epoch, ci_sha=ci_sha, revision=base)
    expected_path, expected = _request({p: data for p, data in files.items() if p != path}, initial,
                                       request.get('submission_sha256'))
    if expected_path != path or canonical(expected) != files[path]:
        raise ValueError('HG1 request differs from base facts or contracts')
    reviewed = review_project(root, HG1, epoch, ci_sha=ci_sha)
    if reviewed['facts'] != {**initial['facts'], 'commit_sha': merge} or live.read_head() != files:
        raise ValueError('HG1 skeleton changed on the test merge')
    # The submission hash is a commitment, not evidence that a review took place.
    return {'schema': 'prism.mock-hg1-ci/v1', 'domain': 'mock', 'target': 'pull_request_merge', 'node': HG1,
            'epoch': epoch, 'base_sha': base, 'head_sha': head, 'merge_sha': merge, 'base_ci_sha': ci_sha,
            'request_sha256': digest(expected), 'submission_sha256': expected['submission_sha256'],
            'contract_sha256': expected['contract_sha256'], 'base_facts_sha256': initial['facts_sha256'],
            'merge_facts_sha256': reviewed['facts_sha256'], 'l1_trace_sha256': reviewed['facts']['l1_trace_sha256'],
            'result': 'Pass', 'failures': [], 'review_authenticated': False,
            'can_checkpoint': False, 'can_freeze': False, 'can_promote': False}
