"""Read-only review transactions on clean Git data. Rebuild before accepting AI projections."""
from adapters import mock
from prism_core.atomic import interface_limits
from prism_core.canonical import canonical, commit_sha, digest, fields
from prism_core.dag import G1, compile_dag
from prism_core.plan import PLAN_PATH
from prism_core.review import DISTILL, HG1, machine_facts, review_result
from .authority import require_declarations
from .brief import decision_brief
from .documents import parse_dag, parse_json, parse_quantities
from .gate import DAG, FLOORPLAN, load_project, replay_history
from .git_snapshot import Revision, Source, git
from .scaffold import PROJECT, TEMPLATES, validate_project


def _snapshot(root, files, head, gate, epoch, packets, expirations, ci_sha=None, *, visuals_needed=False):
    if DAG not in files or PROJECT not in files:
        raise ValueError('missing project or DAG')
    config = validate_project(parse_json(files[PROJECT]), ci_sha, mode='mock')
    dag = parse_dag(files[DAG])
    nodes = compile_dag(dag)
    # Budget dependencies do not alter the two-cell L1 signal model. All skeleton
    # edges and Work definitions must still be present, independent of declaration order.
    if gate != DISTILL:
        model = parse_dag((TEMPLATES / 'dag.yaml').read_bytes())
        work_ids = {n.id for n in nodes if n.kind == 'Work'}
        structural = [edge for edge in dag['edges'] if not (edge['kind'] == 'bind' and edge['from'] in work_ids
                      and edge['to'] in work_ids and edge['port'] == 'budget')]
        if compile_dag({**dag, 'edges': structural}) != compile_dag(model):
            raise ValueError('unsupported Mock review graph or missing signal path')
    works = [n for n in nodes if n.kind == 'Work']
    current, _, history, plan = load_project(nodes, files, head)
    if current['epoch'] != epoch or current['nodes'][G1]['ports'] != {'status': 'mock-only'}:
        raise ValueError('wrong Epoch or non-Mock G1')
    require_declarations(root, head, files, history)
    spec = interface_limits(current['nodes']['C_if']['ports']['spec'])
    trace = None
    if gate == HG1:
        designs = {node.id: parse_json(files[node.write_scope[0]]) for node in works}
        trace = mock.skeleton(designs, spec['min_final_mv'])
    facts = machine_facts(gate, nodes, current, history, plan, parse_quantities(files[FLOORPLAN]), packets, trace,
                          ci_sha=config['ci_sha'], expirations=expirations)
    render = gate != DISTILL and (visuals_needed or bool(facts['blockers']))
    visuals = replay_history(root, head, history, render=facts['evidence'] if render and trace is None else ())
    if trace and render:
        visuals = {'WalkingSkeleton.html': mock.waveform.skeleton(trace, facts['floorplan'], head)}
    return facts, visuals


def _history(root, files, epoch, head):
    paths = [f'governance/knowledge/epoch_{i:03}.json' for i in range(1, epoch)]
    if {k for k in files if k.startswith('governance/knowledge/')} != set(paths):
        raise ValueError('missing or unexpected Epoch packet')
    packets: list[dict] = []
    expirations: list[list[str]] = []
    for number, path in enumerate(paths, 1):
        saved = parse_json(files[path])
        fields(saved, {'packet', 'votes', 'sha256'}, 'knowledge envelope')
        packet = saved['packet']
        if not isinstance(packet, dict):
            raise ValueError('invalid packet')
        revision = commit_sha(packet.get('commit_sha'))
        if packets:
            git(root, 'merge-base', '--is-ancestor', packets[-1]['commit_sha'], revision)
        git(root, 'merge-base', '--is-ancestor', revision, head)
        old = Revision.at(root, revision).read_head()
        if {k: v for k, v in old.items() if k.startswith('governance/knowledge/')} != {
                k: files[k] for k in paths[:number - 1]}:
            raise ValueError('rewritten knowledge history')
        facts, _ = _snapshot(root, old, revision, DISTILL, number, packets, expirations)
        edv = {'proposal': {'deltas': packet.get('deltas')}, 'review': {'votes': saved['votes']}}
        submission = {'facts_sha256': digest(facts), 'edv': edv}
        replay = review_result(facts, submission)['knowledge']
        if canonical(replay) != canonical(saved):
            raise ValueError('packet differs from historical measurements or votes')
        packets.append(replay['packet'])
        expirations.append(facts['environment']['expired'])
    return packets, expirations


def review_project(root, gate, epoch, *, ci_sha=None, submission=None, revision=None, include_brief=False):
    if type(epoch) is not int or not 1 <= epoch <= 32:
        raise ValueError('expected Epoch 1..32')
    source = Source.current(root) if revision is None else Revision.at(root, revision)
    head = source.head
    files = source.read_head()
    packets, expirations = _history(root, files, epoch, head)
    facts, visuals = _snapshot(root, files, head, gate, epoch, packets, expirations, ci_sha,
                               visuals_needed=include_brief or submission is not None)
    report = review_result(facts, submission)
    if gate != DISTILL and (include_brief or report['status'] != 'ready_for_review'):
        report['visuals'] = visuals
        dev_plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
        models = parse_json(files[PROJECT]).get('models') if PROJECT in files else None
        report['brief'] = decision_brief(report, plan=dev_plan, models=models)
    if len(canonical(report)) > 256 * 1024:
        raise ValueError('review payload exceeds RPC budget')
    if source.read_head() != files:
        raise ValueError('source changed during review')
    return report
