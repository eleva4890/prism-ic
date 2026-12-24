"""Pull evaluation. A consistency report is not a CI attestation or a promotion."""
from .atomic import assess
from .budget import CHECK, contract_ports, summarize, transfer
from .canonical import commit_sha, digest, fields, hex_digest, port_digest
from .dag import G1, compile_dag, name


def _snapshot(snapshot, nodes):
    fields(snapshot, {'schema', 'domain', 'epoch', 'commit_sha', 'undine_lock_hash', 'recipe_sha256', 'nodes'}, 'snapshot')
    if snapshot['schema'] != 'prism.snapshot/v1' or snapshot['domain'] != 'mock':
        raise ValueError('only prism.snapshot/v1 mock inspection is supported')
    if type(snapshot['epoch']) is not int or not 1 <= snapshot['epoch'] < 2**53:
        raise ValueError('expected a positive epoch')
    commit_sha(snapshot['commit_sha'])
    hex_digest(snapshot['undine_lock_hash'], 'undine_lock_hash')
    hex_digest(snapshot['recipe_sha256'], 'recipe_sha256')
    fields(snapshot['nodes'], {node.id for node in nodes}, 'snapshot nodes')


def atomic_pass(build, record):
    """Derive, never deserialize on trust, a full mock Work receipt from its evidence."""
    result = assess(build, record)
    if build['run'] != 'full' or result['failures']:
        raise ValueError('failed or fast measurements cannot issue a mock pass')
    key = build['node']
    ports = {'budget': port_digest(key, 'budget', result['budget'])}
    subject = _subject(key, 'Work', build['level'], build['design_sha256'], build['recipe_sha256'], ports)
    evidence = {k: build[k] for k in ('domain', 'epoch', 'node', 'commit_sha', 'undine_lock_hash', 'recorded_inputs')}
    evidence.update(schema='prism.work-pass/v1', result='Pass', frozen=False, node_digest=subject,
                    build=build, measurement=record, budget=result['budget'])
    return {'evidence': evidence, 'evidence_sha256': digest(evidence)}


def validated_passes(bundle, snapshot, nodes):
    """One latest pass per vertex, never a caller-supplied Valid flag or Fast result."""
    _snapshot(snapshot, nodes)
    if bundle is None:
        return {}
    fields(bundle, {'schema', 'records'}, 'passes')
    if bundle['schema'] != 'prism.passes/v1' or not isinstance(bundle['records'], dict):
        raise ValueError('expected prism.passes/v1')
    known = {n.id: n for n in nodes}
    passes = {}
    for key, record in bundle['records'].items():
        if key not in known:
            raise ValueError(f'pass for unknown node: {key}')
        fields(record, {'evidence_sha256', 'evidence'}, 'pass')
        evidence = record['evidence']
        if digest(evidence) != record['evidence_sha256']:
            raise ValueError(f'evidence SHA-256 mismatch: {key}')
        required = {'schema', 'domain', 'epoch', 'node', 'result', 'commit_sha', 'undine_lock_hash',
                    'node_digest', 'recorded_inputs', 'frozen'}
        node = known[key]
        if node.kind == 'Work':
            fields(evidence, required | {'build', 'measurement', 'budget'}, 'atomic evidence')
            expected = atomic_pass(evidence['build'], evidence['measurement'])
            if (expected['evidence_sha256'] != record['evidence_sha256']
                    or (evidence['build']['views']['dut'],) != node.write_scope):
                raise ValueError(f'atomic evidence mismatch: {key}')
        elif key == CHECK:
            fields(evidence, required | {'plan'}, 'budget evidence')
            if evidence['schema'] != 'prism.budget-pass/v1' or evidence['frozen'] is not False:
                raise ValueError('incompatible budget receipt')
        else:
            fields(evidence, required, 'declaration evidence')
            if (node.kind != 'Contract' and key != G1) or evidence['schema'] != 'prism.declaration-pass/v1':
                raise ValueError(f'incompatible pass: {key}')
        if (evidence['domain'] != snapshot['domain']
                or type(evidence['epoch']) is not int or evidence['epoch'] != snapshot['epoch']
                or evidence['node'] != key or evidence['result'] != 'Pass' or type(evidence['frozen']) is not bool):
            raise ValueError(f'incompatible pass: {key}')
        commit_sha(evidence['commit_sha'])
        hex_digest(evidence['undine_lock_hash'], 'pass undine_lock_hash')
        hex_digest(evidence['node_digest'], 'node_digest')
        recorded = evidence['recorded_inputs']
        if not isinstance(recorded, dict):
            raise ValueError('expected recorded_inputs map')
        # Historic binds need not exist in today's DAG. Removal must invalidate, not disappear.
        for ref, value in recorded.items():
            if ref.count('.') != 1:
                raise ValueError('expected producer.port key')
            producer, port = ref.split('.')
            name(producer)
            name(port)
            hex_digest(value, 'recorded input')
        passes[key] = evidence
    return passes


def _subject(key, kind, level, design, recipe, ports):
    return digest({'schema': 'prism.node/v1', 'id': key, 'kind': kind, 'level': level,
                   'design_sha256': design, 'recipe_sha256': recipe, 'ports': ports})


def _project(node, snapshot):
    current = snapshot['nodes'][node.id]
    fields(current, {'design_sha256', 'ports'}, node.id)
    hex_digest(current['design_sha256'], f'{node.id} design_sha256')
    fields(current['ports'], node.ports, f'{node.id} ports')
    # Do not embed the producer's whole identity or recursively hash all its ancestors
    # into an exported port. Stable public values are the boundary for early cutoff.
    ports = {p: port_digest(node.id, p, current['ports'][p]) for p in node.ports}
    subject = _subject(node.id, node.kind, node.level, current['design_sha256'], snapshot['recipe_sha256'], ports)
    return subject, ports


def evaluate(dag, snapshot, passes=None):
    """Evaluate a snapshot in one topological pass, without mutating any inputs.

    commit_sha records provenance, not a global invalidation trigger. This mock
    inspector assumes the runtime supplies complete per-node design projections.
    It neither authenticates them nor grants permission to commit or tape out.
    """
    return evaluate_nodes(compile_dag(dag), snapshot, passes)


def evaluate_nodes(nodes, snapshot, passes):
    history = validated_passes(passes, snapshot, nodes)
    results: dict[str, dict] = {}
    for node in nodes:
        subject, ports = _project(node, snapshot)
        inputs = {f'{src}.{port}': results[src]['ports'][port] for src, port in node.binds}
        waiting = sorted({src for src, _ in node.binds if results[src]['status'] != 'Valid'})
        locked = [src for src, rule in node.unlocks if not results[src]['unlocked']
                  or results[src]['status'] != 'Valid' or (rule == 'Frozen' and not results[src]['frozen'])]
        previous = history.get(node.id)
        reasons = []
        if previous is None:
            status = 'Unverified'
            reasons.append('no_pass')
        else:
            if previous['undine_lock_hash'] != snapshot['undine_lock_hash']:
                reasons.append('environment_changed')
            if previous['node_digest'] != subject:
                reasons.append('node_changed')
            old = previous['recorded_inputs']
            for ref in sorted(old.keys() | inputs.keys()):
                if old.get(ref) != inputs.get(ref):
                    reasons.append(f'bind_changed:{ref}')
            reasons.extend(f'upstream_invalid:{src}' for src in waiting)
            status = 'Stale' if reasons else 'Valid'

        # A locked but still Valid node keeps its evidence. Never schedule AI redesign
        # here: only a separate failed Stage 1 attempt may authorize Stage 2.
        action = {'Valid': 'keep', 'Stale': 'reverify', 'Unverified': 'verify'}[status]
        if locked or waiting:
            action = 'wait'
        results[node.id] = {
            'status': status, 'reasons': reasons, 'unlocked': not locked, 'locked_by': locked,
            'waiting_on': waiting, 'next': action, 'frozen': status == 'Valid' and previous['frozen'],
            'node_digest': subject, 'ports': ports, 'inputs': inputs,
            'verification_key': digest({'schema': 'prism.verification/v1', 'domain': snapshot['domain'],
                                        'epoch': snapshot['epoch'], 'undine_lock_hash': snapshot['undine_lock_hash'],
                                        'node_digest': subject, 'inputs': inputs}),
        }
    # A budget receipt is a derived check, not an assertion of success. Replay
    # against current, already validated Work ports without recursive evaluation.
    check = history.get(CHECK)
    if check and results[CHECK]['status'] == 'Valid':
        replay = summarize(nodes, snapshot, passes, check['plan'], results)
        if replay['check'] != 'Pass' or replay['flags']:
            raise ValueError('budget receipt did not pass replay')
    return {'schema': 'prism.dag-status/v1', 'domain': snapshot['domain'], 'epoch': snapshot['epoch'],
            'commit_sha': snapshot['commit_sha'], 'can_promote': False, 'nodes': results}


def audit_budget(dag, snapshot, history, plan, *, exhausted=None):
    """Pull the current validity graph before using any measured budgets."""
    nodes = compile_dag(dag)
    states = evaluate_nodes(nodes, snapshot, history)['nodes']
    return summarize(nodes, snapshot, history, plan, states, exhausted=exhausted)


def rebind_budget(nodes, before, after, history, plan, audit, donor):
    """Renew only an existing, mutable C_budget after a conserved two-port change. Never issue a Freeze."""
    key = 'C_budget'
    old = evaluate_nodes(nodes, before, history)['nodes']
    if (old[key]['status'] != 'Valid' or old[key]['frozen'] or not old[G1]['frozen']
            or before['commit_sha'] != audit['commit_sha'] or before['nodes'][CHECK]['design_sha256'] != digest(plan)
            or before['nodes'][key]['ports'] != contract_ports(plan, nodes, before['epoch'])):
        raise ValueError('expected mutable valid budget, frozen G1 and matching plan')
    expected = transfer(plan, audit, donor)
    if (after['nodes'][key]['ports'] != contract_ports(expected, nodes, before['epoch'])
            or after['nodes'][CHECK]['design_sha256'] != digest(expected)
            or any(after[k] != v for k, v in before.items() if k not in ('commit_sha', 'nodes'))
            or any(after['nodes'][k] != v for k, v in before['nodes'].items() if k not in (key, CHECK))):
        raise ValueError('ECO changed more than the authorized budget ports')
    state = evaluate_nodes(nodes, after, history)['nodes'][key]
    if state['next'] != 'reverify' or state['inputs'] != old[key]['inputs']:
        raise ValueError('cannot rebind budget with changed dependencies')
    prior = history['records'][key]['evidence']
    evidence = {**prior, 'commit_sha': after['commit_sha'], 'node_digest': state['node_digest']}
    receipt = {'evidence': evidence, 'evidence_sha256': digest(evidence)}
    renewed = {**history, 'records': {**history['records'], key: receipt}}
    new = evaluate_nodes(nodes, after, renewed)['nodes']
    if not new[G1]['frozen'] or new[donor]['next'] != 'reverify':
        raise ValueError('G1 changed or donor is not ready for Stage 1')
    return renewed


def budget_after_gate(dag, snapshot, history, plan):
    """Return audit and a new history only when a complete mock budget check passes."""
    nodes = compile_dag(dag)
    states = evaluate_nodes(nodes, snapshot, history)['nodes']
    report = summarize(nodes, snapshot, history, plan, states)
    check = states[CHECK]
    if report['check'] != 'Pass' or report['flags'] or check['status'] == 'Valid':
        return report, history
    evidence = {k: snapshot[k] for k in ('domain', 'epoch', 'commit_sha', 'undine_lock_hash')}
    evidence.update(schema='prism.budget-pass/v1', node=CHECK, result='Pass', frozen=False,
                    node_digest=check['node_digest'], recorded_inputs=check['inputs'], plan=plan)
    receipt = {'evidence': evidence, 'evidence_sha256': digest(evidence)}
    return report, {**history, 'records': {**history['records'], CHECK: receipt}}
