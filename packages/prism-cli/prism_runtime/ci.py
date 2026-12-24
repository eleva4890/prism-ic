"""PR test-merge verifier. No Pi, no network, no approval or promotion."""
import os
from pathlib import Path
import re

from prism_core.attestation import ci_subject
from prism_core.canonical import commit_sha, digest
from prism_core.dag import compile_dag
from prism_core import dac_work
from .documents import parse_dag, parse_json, safe_path
from .gate import DAG, HISTORY, PLAN, verify_work
from .git_snapshot import Source, commit_parents, require_external
from .receipts import verify_receipt_merge
from .phase0 import REQUEST, verify_hg1_merge
from .scaffold import PROJECT, validate_project


def write_runner_digest(root, result, evidence=None):
    """Only a correlation value. Authority requires independently reading the latest Actions jobs."""
    ref = re.fullmatch(r'refs/pull/([1-9][0-9]*)/merge', os.getenv('GITHUB_REF', ''))
    if not ref or os.getenv('GITHUB_EVENT_NAME') != 'pull_request' or os.getenv('GITHUB_SHA') != result['merge_sha']:
        raise ValueError('expected PR merge runner environment')
    execution = None
    if result['domain'] == 'undine':
        from .documents import load_json
        from .undine_ci import repository
        if os.getenv('GITHUB_REPOSITORY') != repository(result['recipe']):
            raise ValueError('wrong runner repository for this recipe')
        if evidence is None:
            raise ValueError('native runner measurement directory required')
        require_external(root, evidence)
        manifest = load_json(safe_path(evidence, 'evidence/ReviewManifest.json'))
        if (not isinstance(manifest, dict) or manifest.get('schema') != 'prism.review/v1'
                or manifest.get('commit_sha') != result['merge_sha'] or manifest.get('domain') != 'undine'
                or manifest.get('gate_type') != result['node']):
            raise ValueError('wrong runner measurement')
        if result['schema'] == dac_work.GATE and any(
                manifest.get(k) != result[k] for k in ('screen_sha256', 'source_sha256')):
            raise ValueError('different runner Work screen or Git observation')
        execution = digest(manifest)
    subject = ci_subject(result, repository=os.getenv('GITHUB_REPOSITORY'), execution=execution,
                         repository_id=int(os.getenv('GITHUB_REPOSITORY_ID', '0')), pr=int(ref[1]),
                         engine_sha=os.getenv('PRISM_ENGINE_SHA'), ci_sha=result['base_ci_sha'],
                         run_id=int(os.getenv('GITHUB_RUN_ID', '0')), attempt=int(os.getenv('GITHUB_RUN_ATTEMPT', '0')))
    output = Path(os.getenv('GITHUB_OUTPUT', ''))
    require_external(root, output)
    if not output.is_absolute() or not output.is_file():
        raise ValueError('expected external runner output file')
    with output.open('a', encoding='ascii') as stream:
        suffix = f'.{execution}' if execution else ''
        stream.write(f'subject={digest(subject)}{suffix}\n')


def gate_ci(root, base, head, merge, *, mode, engine_sha=None, output=None):
    # These three inputs come from the pull_request event, never the candidate tree.
    if len({commit_sha(base), commit_sha(head), commit_sha(merge)}) != 3:
        raise ValueError('expected distinct base, PR head and test merge commits')
    source = Source.open(root, base)
    parents = commit_parents(source.root, merge)
    if source.head != merge or parents != [base, head]:
        raise ValueError('checkout does not match the requested PR test merge and parents')
    # A Work PR may neither select a new CI release nor change its own write scope.
    config = validate_project(parse_json(source.original_file(PROJECT)), mode=mode)
    if mode == 'undine':
        from .undine_ci import verify_merge
        if source.changed_paths() == {dac_work.DESIGN}:
            from .undine_work import verify_merge as verify_work_merge
            return verify_work_merge(source, head, config, commit_sha(engine_sha), output)
        return verify_merge(source, head, config, commit_sha(engine_sha), output)
    if mode != 'mock' or engine_sha is not None or output is not None:
        raise ValueError('native replay options require explicit Undine mode')
    nodes = compile_dag(parse_dag(source.original_file(DAG)))
    changed = source.changed_paths()
    if len(changed) == 1:
        path, = changed
        if path == HISTORY:
            return verify_receipt_merge(source, head, config['ci_sha'])
        if REQUEST.fullmatch(path):
            return verify_hg1_merge(source, head, path, config['ci_sha'])
    if changed == {PLAN, HISTORY}:
        from .eco import verify_eco_merge
        return verify_eco_merge(source, head, config['ci_sha'])
    targets = [n for n in nodes if n.kind == 'Work' and n.write_scope and set(n.write_scope) == changed]
    if len(targets) != 1:
        raise ValueError('write_scope: expected exactly one existing Work design and no other changes')
    result, _, _ = verify_work(source, targets[0].id, waveform=False, check_history=True)
    failures = list(result['failures'])
    if result.get('budget_audit'):
        failures.extend(result['local_blockers'])
    return {'schema': 'prism.mock-ci/v1', 'domain': 'mock', 'target': 'pull_request_merge',
            'base_sha': base, 'head_sha': head, 'merge_sha': merge, 'base_ci_sha': config['ci_sha'],
            'node': result['node'], 'work_result': result['result'], 'failures': failures,
            'result': 'Fail' if failures else result['result'],
            'corners': result['corners'], 'evidence_sha256': result['evidence_sha256'],
            'budget_audit': result.get('budget_audit'), 'review_authenticated': False,
            'can_promote': False, 'can_checkpoint': False}
