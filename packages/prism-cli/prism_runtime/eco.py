"""One Level 1 Mock transaction. Only the final, explicitly requested local ref is visible."""
from prism_core.analysis import text
from prism_core.budget import transfer
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest
from prism_core.dag import compile_dag
from prism_core.merkle import evaluate_nodes, rebind_budget
from .documents import parse_dag, parse_json
from .gate import DAG, HISTORY, PLAN, load_project, replay_history, verify_work
from .git_snapshot import Revision, Source, commit_parents, git, read_tree
from .search import replay_exhaustion
from .trials import isolated_commit, replace_tree

MAX_REQUEST = 65536
TITLE = b'Verify Level 1 Mock budget transfer; no approval\n\nPRISM-ECO: '


def _message(request):
    return TITLE + canonical(request) + b'\n'


def _transaction(root, launch, ci_sha, request):
    """Derive every byte, intermediate tree and measurement from the unchanged base.

    Immutable staging commits break the cycle between a measurement's input SHA
    and its receipt. The same recipe runs locally and on the PR test merge.
    """
    fields(request, {'proof', 'audit_sha256', 'proposal'}, 'ECO request')
    fields(request['proposal'], {'donor', 'reason'}, 'ECO proposal')
    text(request['proposal']['reason'], 'Architect ECO rationale')
    donor = request['proposal']['donor']
    if not isinstance(donor, str) or len(canonical(request)) > MAX_REQUEST:
        raise ValueError('expected a bounded Level 1 request with a named donor')
    event = replay_exhaustion(root, launch, ci_sha, request['proof'])
    if event['audit_sha256'] != request['audit_sha256'] or event['level'] != 1:
        raise ValueError('changed audit or non-Level 1 route; no transfer')
    audit = event['audit']
    receiver = audit['exhausted']['node']
    files = Revision.at(root, launch).read_head()
    nodes = compile_dag(parse_dag(files[DAG]))
    before, _, history, plan = load_project(nodes, files, launch)
    proposed = transfer(plan, audit, donor)
    pin = digest(request)
    plan_sha = isolated_commit(root, launch, PLAN, canonical(proposed), pin)
    after, _, _, _ = load_project(nodes, Revision.at(root, plan_sha).read_head(), plan_sha)
    renewed = rebind_budget(nodes, before, after, history, plan, audit, donor)
    parent = isolated_commit(root, plan_sha, HISTORY, canonical(renewed), pin)
    gates = []
    for key in (donor, receiver):
        # This is deliberately the unedited DUT, never the best failed trial.
        gate, bundle, final = verify_work(Revision.at(root, parent), key, waveform=False, check_history=False)
        prior = audit['blocks'][donor]['measured'] if key == donor else audit['exhausted']['budget']
        if gate['result'] != 'Pass' or gate['budget'] != prior or not gate['receipt_sha256']:
            raise ValueError(f'Level 1 Stage 1 re-verification failed: {key}')
        old = history['records'][key]['evidence']['measurement'] if key == donor else audit['exhausted']
        if parse_json(bundle['EvidenceRecord.json'])['raw_sha256'] != old['raw_sha256']:
            raise ValueError(f'measurement changed during transfer: {key}')
        if key == donor:
            parent = isolated_commit(root, parent, HISTORY, bundle['passes.json'], pin)
        gates.append({k: gate[k] for k in ('node', 'commit_sha', 'run', 'result', 'corners', 'budget',
                                          'evidence_sha256', 'receipt_sha256')})
        gates[-1]['raw_sha256'] = old['raw_sha256']
    if final['flags'] or final['check'] not in ('Pass', 'Pending'):
        raise ValueError('remaining chip budget flags after transfer')
    for key, block in audit['blocks'].items():
        if key not in (donor, receiver) and final['blocks'][key] != block:
            raise ValueError(f'unrelated Work changed during ECO: {key}')
    tree = replace_tree(root, parent, HISTORY, bundle['passes.json'])
    report = {'schema': 'prism.eco/v1', 'domain': 'mock', 'level': 1, 'base_sha': launch, 'ci_sha': ci_sha,
              'epoch': plan['epoch'], 'request_sha256': pin, 'donor': donor, 'receiver': receiver,
              'before': plan['allocations'], 'after': proposed['allocations'], 'limits': proposed['total'],
              'history': proposed['eco_history'], 'stage1': gates, 'budget_audit': final,
              'can_apply_eco': False, 'can_promote': False, 'can_checkpoint': False, 'can_merge': False,
              'review_authenticated': False, 'external_ci': 'unverified'}
    return report, tree, parent


def eco(root, launch, ci_sha, request, *, branch=False, sha256_pin=None):
    source = Source.open(root, commit_sha(launch))
    original = source.read_head()
    if (branch or sha256_pin is not None) and digest(request) != hex_digest(sha256_pin, 'trusted ECO request'):
        raise ValueError('ECO archive mismatch')
    report, tree, parent = _transaction(source.root, launch, commit_sha(ci_sha), request)
    name = f'prism/eco-{launch}'
    if source.read_head() != original:
        raise ValueError('changed ECO parent')
    head = source.create_proposal(name, tree, parent, _message(request)) if branch else None
    return {**report, 'status': 'branch_created' if branch else 'dry_run', 'branch': name, 'head_sha': head}


def verify_eco_commit(root, base, head, merge, ci_sha):
    """Shared reconstruction for a new test merge and for a historical Level 1 binding."""
    if read_tree(root, head) != read_tree(root, merge):
        raise ValueError('ECO merge differs from submitted branch')
    if int(git(root, 'cat-file', '-s', head)) > MAX_REQUEST + 8192:
        raise ValueError('oversized ECO commit')
    message = git(root, 'cat-file', 'commit', head).partition(b'\n\n')[2]
    if not message.startswith(TITLE):
        raise ValueError('write_scope: missing Level 1 transaction')
    request = parse_json(message[len(TITLE):])
    if message != _message(request):
        raise ValueError('invalid ECO envelope')
    report, tree, parent = _transaction(root, base, ci_sha, request)
    if (commit_parents(root, head) != [parent]
            or git(root, 'rev-parse', head + '^{tree}').decode().strip() != tree):
        raise ValueError('ECO parent, history or allocation differs from replay')
    return report


def verify_eco_merge(source, head, ci_sha):
    root = source.root
    files = source.capture((PLAN, HISTORY), fast=False)
    report = verify_eco_commit(root, source.base, head, source.head, ci_sha)
    nodes = compile_dag(parse_dag(files[DAG]))
    snapshot, _, history, _ = load_project(nodes, files, source.head)
    replay_history(root, source.head, history)
    states = evaluate_nodes(nodes, snapshot, history)['nodes']
    checks = []
    for stage in report['stage1']:
        key = stage['node']
        gate, bundle, audit = verify_work(Source.open(root, source.head), key, waveform=False, check_history=False)
        if (states[key]['status'] != 'Valid' or not states[key]['unlocked'] or gate['result'] != 'Pass'
                or parse_json(bundle['EvidenceRecord.json'])['raw_sha256'] != stage['raw_sha256']
                or gate['budget'] != stage['budget'] or audit['flags']):
            raise ValueError('ECO merge failed independent Stage 1')
        checks.append(gate)
    if source.capture((PLAN, HISTORY), fast=False) != files:
        raise ValueError('changed ECO test merge')
    return {**report, 'schema': 'prism.mock-eco-ci/v1', 'target': 'pull_request_merge', 'result': 'Pass',
            'head_sha': head, 'merge_sha': source.head, 'base_ci_sha': ci_sha, 'node': report['receiver'],
            'merge_checks': checks, 'failures': []}
