"""Create a single-DUT branch from the trusted base, never from a failed experiment."""
from hashlib import sha256

from prism_core.canonical import canonical, commit_sha, hex_digest
from .documents import parse_json, read_file
from .gate import verify_work
from .git_snapshot import Source, commit_parents, git, require_external
from .search import search
from .trials import Trial


def _tree_id(root, revision):
    return git(root, 'rev-parse', '--verify', revision + '^{tree}').decode().strip()


def _verify(source, revision, path, design, node, selected):
    projected = Trial.checked(source, revision, path, design, source.base)
    gate, bundle, audit = verify_work(projected, node, waveform=False, check_history=False)
    record = parse_json(bundle['EvidenceRecord.json'])
    previous = selected['measurement']
    # Only the commit and its BuildSpec digest change on a clean rebind. Reuse no receipt.
    expected = {**previous, 'commit_sha': revision, 'build_sha256': record['build_sha256']}
    if (gate['result'] != 'Pass' or gate['run'] != 'full' or not gate['receipt_sha256']
            or not audit or gate['local_blockers'] or audit['check'] not in ('Pass', 'Pending')
            or record != expected or gate['budget'] != selected['gate']['budget']):
        raise ValueError('Work remeasurement, raw trace or budget check failed')
    return gate


def work_pr(root, node, base, ci_sha, candidates, sha256_pin, *, branch=False, publish=None, head=None):
    if (publish is None) != (head is None) or (branch and publish is not None):
        raise ValueError('use --branch first, then --publish with the exact --head')
    source = Source.open(root, base)
    require_external(source.root, candidates)
    raw = read_file(candidates)
    if len(raw) > 102400 or sha256(raw).hexdigest() != hex_digest(sha256_pin, 'external candidate archive'):
        raise ValueError('candidate archive size or SHA-256 mismatch')
    request = parse_json(raw)
    selected = search(root, node, base, ci_sha, 'select-winner', request)
    if selected['status'] != 'mock_recommendation' or not selected['winner']:
        raise ValueError('no audited recommendation; no branch or PR')
    best = selected['winner']
    job = request['lanes'][best['topology_class']]['attempts'][-1]['full']
    path = job['build']['views']['dut']
    body = canonical(selected['design'])
    if source.original_file(path) == body:
        raise ValueError('winner has no design change relative to the trusted base')
    trial = best['commit_sha']
    tree = _tree_id(root, trial)
    name = f'prism/work-{node}-{sha256_pin[:16]}'
    ref = 'refs/heads/' + name
    message = f'Update {node} from reviewed Mock search\n\nPRISM-Candidates: {sha256_pin}\n'
    status, revision = 'dry_run', trial
    if branch:
        revision = source.proposal_commit(tree, base, message.encode())
    elif publish is not None:
        revision = commit_sha(head)
        if git(root, 'show-ref', '--verify', '--hash', ref).decode().strip() != revision:
            raise ValueError('local Work branch moved')
    if branch or publish is not None:
        if (commit_parents(root, revision) != [base]
                or _tree_id(root, revision) != tree or git(root, 'cat-file', 'commit', revision).split(b'\n\n', 1)[-1]
                != message.encode()):
            raise ValueError('unexpected Work commit, parent or tree')
    gate = _verify(source, revision, path, body, node, job)
    source.capture((path,), fast=False)
    url = None
    if branch:
        source.create_branch(name, revision)
        status = 'branch_created'
    elif publish is not None:
        from .github import create_pr
        url = create_pr(source, publish, name, revision, path, body, selected['brief'])
        status = 'pr_created'
    return {'schema': 'prism.work-pr/v1', 'domain': 'mock', 'status': status, 'node': node,
            'base_sha': base, 'launch_sha': source.head, 'trial_sha': trial, 'branch': name,
            'head_sha': revision if status != 'dry_run' else None, 'path': path, 'ci_sha': ci_sha,
            'candidates_sha256': sha256_pin, 'selection_sha256': selected['selection_sha256'],
            'audit': selected['audit']['verdict'], 'gate': gate, 'brief': selected['brief'], 'url': url,
            'external_ci': 'unverified', 'review_authenticated': False,
            'can_promote': False, 'can_checkpoint': False, 'can_merge': False}
