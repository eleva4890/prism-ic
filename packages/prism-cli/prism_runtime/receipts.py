"""Recover a single committed Work at its actual base. Never accept a supplied receipt."""
from prism_core.canonical import digest
from .documents import parse_json
from .gate import HISTORY, verify_work
from .git_snapshot import Revision, Source, same_child_tree
from .scaffold import PROJECT, validate_project
from .trials import replace_tree


def _renew(source, node, ci_sha):
    validate_project(parse_json(source.original_file(PROJECT)), ci_sha, mode='mock')
    gate, bundle, audit = verify_work(source, node, waveform=False, check_history=True)
    if gate['result'] != 'Pass' or not gate['receipt_sha256'] or not audit or gate['local_blockers']:
        raise ValueError('Stage 1 requires a full Work pass and no dependent or budget violations')
    data = bundle['passes.json']
    if gate['status_before'] == 'Valid' or data == source.original_file(HISTORY):
        raise ValueError('unchanged Work receipt')
    return gate, data


def work_receipt(root, base, node, ci_sha, *, branch=False):
    source = Source.open(root, base)
    source.read_head()
    gate, data = _renew(source, node, ci_sha)
    name = f'prism/receipt-{node}-{base}'
    head = None
    if branch:
        tree = replace_tree(source.root, base, HISTORY, data)
        head = source.create_proposal(name, tree, base, f'Reverify {node} on {base}; no promotion\n'.encode())
    return {'schema': 'prism.mock-receipt/v1', 'domain': 'mock', 'status': 'branch_created' if head else 'dry_run',
            'head_sha': head, 'base_sha': base, 'branch': name, 'gate': gate, 'history_sha256': digest(parse_json(data)),
            'can_checkpoint': False, 'can_promote': False, 'can_merge': False}


def verify_receipt_merge(source, head, ci_sha):
    root, base, merge = source.root, source.base, source.head
    files = source.capture((HISTORY,), fast=False)
    if not same_child_tree(root, base, head, merge):
        raise ValueError('expected a receipt-only child of current base')
    def records(raw):
        doc = parse_json(raw)
        if not isinstance(doc, dict) or not isinstance(doc.get('records'), dict):
            raise ValueError('invalid proposed receipts')
        return doc['records']

    old, new = records(source.original_file(HISTORY)), records(files[HISTORY])
    changed = [k for k, v in new.items() if old.get(k) != v and isinstance(v, dict)
               and isinstance(v.get('evidence'), dict) and v['evidence'].get('schema') == 'prism.work-pass/v1']
    if len(changed) != 1:
        raise ValueError('expected one changed Work receipt')
    node, = changed
    prior, data = _renew(Revision.at(root, base), node, ci_sha)
    if data != files[HISTORY]:
        raise ValueError('history differs from independent full Stage 1 replay')
    check, _, _ = verify_work(Source.open(root, merge), node, waveform=False, check_history=True)
    if (check['status_before'] != 'Valid' or check['result'] != 'Pass' or check['budget'] != prior['budget']
            or check['local_blockers'] or source.capture((HISTORY,), fast=False) != files):
        raise ValueError('invalid Stage 1 receipt on test merge')
    return {'schema': 'prism.mock-receipt-ci/v1', 'domain': 'mock', 'target': 'pull_request_merge',
            'base_sha': base, 'head_sha': head, 'merge_sha': merge, 'base_ci_sha': ci_sha, 'node': node,
            'result': 'Pass', 'failures': [], 'receipt_sha256': prior['receipt_sha256'], 'merge_check': check,
            'budget_audit': check['budget_audit'], 'review_authenticated': False,
            'can_checkpoint': False, 'can_promote': False, 'can_merge': False}
