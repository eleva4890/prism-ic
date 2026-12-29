"""Owner operations for a signed verification distribution. No Git publication."""
from pathlib import Path
from subprocess import TimeoutExpired

from prism_core.canonical import canonical, commit_sha, digest
from prism_core.dag import compile_dag
from prism_core.graph_compiler import compile_execution_graph
from prism_core.oracle_amendment import validate_oracle_amendment
from . import epoch_usage
from .documents import parse_json, parse_dag, parse_quantities
from .git_snapshot import Revision
from .oracle_amendment_runner import requalify
from .oracle_sandbox import BudgetAccountant
from .oracle_tree import oracle_tree_digest
from .toolchain_runner import resolve_oracle_toolchain_env
from .work_ledger import exclusive_work_ledgers


def preflight(root, current, proposal, new_plan, revision, dag, transition):
    record = current['record']
    if not revision or proposal.get('epoch') != record['epoch']:
        raise ValueError('specify --amended-oracle-revision for the frozen Epoch')
    plan = parse_json(current['files']['governance/plan.json'])
    candidate = Revision.at(root, commit_sha(revision)).read_head()
    preview = validate_oracle_amendment(
        proposal, existing_count=len(record['amendments']), max_amendments=plan.get('max_oracle_amendments', 3),
        dag_nodes=dag, plan=plan, base_plan=plan, new_plan=new_plan)
    proposed = parse_json(candidate['governance/plan.json'])
    from prism_core.design_contract import qualification_jobs
    from prism_core.review_facts import gates
    from hashlib import sha256
    for gate in gates(proposed).values():
        for field in ('oracle_cmd', 'testbench'):
            if gate.get(field) and gate[field] not in candidate:
                raise ValueError(f'amendment is missing {field}: {gate[field]}')
    for _, _, cmd, case in qualification_jobs(proposed):
        if cmd not in candidate or case['input'] not in candidate or sha256(candidate[case['input']]).hexdigest() != case['sha256']:
            raise ValueError('amendment is missing an executable or frozen input')
    for rule in proposed['design_contract']['requirements'].values():
        if 'independent_cmd' in rule and rule['independent_cmd'] not in candidate:
            raise ValueError('amendment is missing an independent verification command')
    budget = parse_quantities(current['files']['governance/budget.yaml'])
    compile_execution_graph(dag, proposed, budget, models=parse_json(current['files']['prism.json']).get('models'))
    transition(current['files'], candidate, preview, dag)
    if (oracle_tree_digest(candidate) != preview['new_oracle_tree_sha256']
            or digest(parse_json(candidate['governance/plan.json'])) != preview.get('new_plan_sha256', record['plan_sha256'])):
        raise ValueError('amendment revision does not match proposed tree and plan')
    path = epoch_usage.ledger(root, None, plan)
    with exclusive_work_ledgers(root, path, None, read_only=True):
        state = epoch_usage.inspect(path, record['frozen_commit'], record['repository_id'], plan)
        cpu = plan['compute_budget']
        used = state['spent_cpu_ms']
        reserve = (cpu['max_cpu_minutes'] - cpu['hg2_cpu_minutes']) * 60000
        if (used >= reserve or used * 100 > cpu['max_cpu_minutes'] * 60000 * cpu['stop_pct']
                or used + proposal['estimated_reverify_cpu_minutes'] * 60000 > reserve):
            raise ValueError('insufficient search CPU for requalification; review resources before signing')


def measure(root, files, plan, frozen, repo, folder, change):
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    graph = compile_execution_graph(nodes, plan, budget, models=parse_json(files['prism.json']).get('models'))
    env = resolve_oracle_toolchain_env(files)
    timeout = int((plan.get('timeouts') or {}).get('oracle_sec', 120))
    path = epoch_usage.ledger(root, None, plan)
    with exclusive_work_ledgers(root, path, None) as session:
        acc = BudgetAccountant(root_path=root, plan=plan, work_ids=list(plan['atomic_gates']), budget_ledger=path)
        epoch_usage.bind(acc, path, frozen, repo, plan)
        start = acc.state['spent_cpu_ms']
        session.begin(acc)
        try:
            result = requalify(plan, files, frozen, acc, env, timeout, budget, graph)
            ok = True
        except (ValueError, OSError, TimeoutExpired) as exc:
            if not any(exc is known for known in acc.failed_oracles) or acc.budget_stopped:
                raise
            ok, result = False, dict(reason=str(exc))
        history = dict(frozen_commit=frozen, repository_id=repo, amendment_sha256=digest(change),
                       qualified=ok, result=result, cpu_start_ms=start, cpu_end_ms=acc.state['spent_cpu_ms'])
        # Immutable, private observation. Only its result digest is distributed.
        target = Path(folder) / ('qualification-' + digest(history) + '.json')
        if not target.exists():
            with target.open('xb') as stream:
                stream.write(canonical(history))
        if target.is_symlink() or target.read_bytes() != canonical(history):
            raise ValueError('qualification history mismatch')
        if acc.evaluate_locked(completing=True)['hard_stop']:
            session.finish()
            raise ValueError('compute budget reached during qualification')
        return ok, result


def initialize(root, frozen, repo, plan):
    """Only signed generation-zero staging can create the search account."""
    path = epoch_usage.ledger(root, None, plan)
    with exclusive_work_ledgers(root, path, None) as session:
        acc = BudgetAccountant(root_path=root, plan=plan, work_ids=list(plan['atomic_gates']), budget_ledger=path)
        epoch_usage.bind(acc, path, frozen, repo, plan, initial=True)
        if not path.exists():
            session.begin(acc)
            acc._persist_locked()
