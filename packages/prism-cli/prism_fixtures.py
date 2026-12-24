"""Shared local-only test fixtures. Excluded from the distribution."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from adapters.mock import TOPOLOGIES, design
from prism_core.search import ANCHORS
from prism_runtime import authority
from prism_runtime.git_snapshot import Revision, common_dir
from prism_runtime.search import search

from prism_core.budget import CHECK
from prism_core.canonical import canonical, digest
from prism_core.dag import G1, compile_dag
from prism_core.merkle import evaluate
from prism_runtime.documents import parse_dag, parse_json, parse_quantities
from prism_runtime.gate import DAG, HISTORY, gate_check, project
from prism_runtime.scaffold import MODELS, initialize, mock_inputs

FRONT = 'workspace/cells/W_frontend/design.json'
OTHER = 'workspace/cells/W_qualifier/design.json'


def git(root, *args):
    return subprocess.check_output(['git', '-c', 'user.name=PRISM Mock', '-c', 'user.email=mock@example.invalid',
                                    '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                                    '-c', 'core.autocrlf=false', *args], cwd=root, text=True,
                                   env={k: v for k, v in os.environ.items() if not k.startswith('GIT_')}).strip()


def commit(root, message):
    git(root, 'add', '-A')
    # Rapid fixture revisions may share the same size and filesystem timestamps.
    # Rehash tracked contents even when Git's index stat cache reports no change.
    git(root, 'add', '--renormalize', '.')
    git(root, 'commit', '-qm', message)
    return git(root, 'rev-parse', 'HEAD')


def simulate_pass(dag, current, history, key, *, frozen=False):
    """Only this isolated test fixture seeds declarations; never synthesize a Work pass."""
    node = next(n for n in compile_dag(dag) if n.id == key)
    state = evaluate(dag, current, history)['nodes'][key]
    if (node.kind != 'Contract' and key != G1) or state['next'] == 'wait':
        raise ValueError(f'cannot seed blocked or non-declaration node: {key}')
    evidence = {'schema': 'prism.declaration-pass/v1', 'domain': 'mock', 'epoch': current['epoch'],
                'result': 'Pass', 'node': key, 'commit_sha': current['commit_sha'],
                'undine_lock_hash': current['undine_lock_hash'], 'node_digest': state['node_digest'],
                'recorded_inputs': state['inputs'], 'frozen': frozen}
    history['records'][key] = {'evidence': evidence, 'evidence_sha256': digest(evidence)}


_BINDINGS: dict[tuple[str, int], tuple[str, str]] = {}


def bind_fixture(root, anchor):
    """Model an external TCB in the test process only. Never called by a shipped executable."""
    git(root, 'merge-base', '--is-ancestor', anchor, 'HEAD')
    data = Revision.at(root, anchor).read_head()
    history = parse_json(data[HISTORY])
    epoch = history['records'][G1]['evidence']['epoch']
    _BINDINGS[str(common_dir(root)), epoch] = (anchor, authority.declaration_subject(data, history))
    authority._MOCK_BINDINGS = _BINDINGS
    return anchor


def host_fixture(folder, cli):
    # Each shell starts a new process. Only these temporary Git dirs have fixture pins.
    path = folder / 'fixture-cli'
    path.write_text(f'#!{sys.executable}\nimport runpy\nfrom prism_runtime import authority\n'
                    f'authority._MOCK_BINDINGS = {_BINDINGS!r}\n'
                    f'runpy.run_path({cli!r}, run_name="__main__")\n')
    path.chmod(0o700)


def create_chip(root, *, ci_sha='a' * 40, models=MODELS, plan_change=None):
    # Isolated no-remote tests only. Never use the synthetic pin for installation.
    initialize(root, 'mock', ci_sha, models)
    files = mock_inputs()
    if plan_change is not None:
        key = 'governance/budget.yaml'
        plan = parse_quantities(files[key])
        plan_change(plan)
        files[key] = canonical(plan)
        (root/key).write_bytes(files[key])
    seed = commit(root, 'Mock inputs')
    dag = parse_dag(files[DAG])
    nodes = compile_dag(dag)
    snapshot, _, _ = project(nodes, files, seed)
    history = {'schema': 'prism.passes/v1', 'records': {}}
    for node in nodes:
        if node.kind != 'Work' and node.id != CHECK:
            simulate_pass(dag, snapshot, history, node.id, frozen=node.id == G1)
    (root / HISTORY).write_bytes(canonical(history))
    return bind_fixture(root, commit(root, 'Seed simulated contracts and HG1 fixture; no Work approvals'))


PIN = 'a' * 40
DONOR, RECEIVER = 'W_qualifier', 'W_frontend'


def setup(root, *, pin=PIN):
    base = create_chip(root, ci_sha=pin)
    git(root, 'config', '--local', 'user.name', 'PRISM isolated demo')
    git(root, 'config', '--local', 'user.email', 'demo@example.invalid')
    bundle = root.parent / (root.name + '-donor-measurement')
    gate_check(root, base, DONOR, output=bundle)
    (root / HISTORY).write_bytes((bundle / 'passes.json').read_bytes())
    base = commit(root, 'Retain measured sibling in isolated fixture')
    (root / FRONT).write_bytes(canonical(design(25)))
    return base, commit(root, 'Demand 90 uA and 108 uW in this fixture')


def exhaust(root, base, node=RECEIVER, sizes=(24, 20, 12), *, pin=PIN):
    """Script proposals only. The CLI must run every measurement and terminal check."""
    prepared = search(root, node, base, pin, 'prepare')
    charter = {'strategies': [
        {'topology_class': key, 'pareto_anchor': anchor, 'contrarian': key == 'split',
         'distinctness_rationale': f'compare {key} network',
         'forbidden_space': {'fingers': {'below': 1, 'above': 35}, 'spacing_nm': {'below': 80, 'above': 300}},
         'early_abort_criteria': {'max_attempts': 1, 'max_fast_value': 100}}
        for key, anchor in zip(TOPOLOGIES, ANCHORS, strict=True)]}
    bound = {'context_sha256': prepared['context_sha256'], 'charter': charter}
    lanes = {}
    with TemporaryDirectory(dir=root.parent) as folder:
        work = Path(folder) / 'trials'
        git(root, 'worktree', 'add', '-q', '--detach', str(work), 'HEAD')
        try:
            for key, size in zip(TOPOLOGIES, sizes, strict=True):
                proposal = {'topology_class': key, 'fingers': size, 'spacing_nm': 100,
                            'assumptions': 'fixed load', 'compromise': 'area', 'handoff_risk': 'coupling'}
                item = {**bound, 'topology_class': key, 'proposals': [proposal]}
                lanes[key] = search(work, node, base, pin, 'try-design', item)['lane']
        finally:
            git(root, 'worktree', 'remove', str(work))
    return search(root, node, base, pin, 'select-winner', {**bound, 'lanes': lanes})


def request_for(event, donor=DONOR):
    return {'proof': event['proof'], 'audit_sha256': event['audit_sha256'],
            'proposal': {'donor': donor, 'reason': 'Measured slack covers every axis.'}}
