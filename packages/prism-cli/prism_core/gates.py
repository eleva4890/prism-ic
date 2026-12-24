"""Pull final-gate state from a frozen graph and one verified measurement projection.

The adapter owns the frozen inventory and verifies evidence. This reducer never
loads receipts, accepts stored node states, grants a Freeze or issues authority.
"""
from .canonical import digest, fields, hex_digest, port_digest
from .dag import G1, compile_dag, name


def admit(current, complete, predecessors):
    """Lean-checked local rule, including arbitrary fan-in and roots."""
    return current is True and complete is True and all(value is True for value in predecessors)


def _graph(dag, terminal, contracts, required):
    nodes = compile_dag(dag)
    roots = {n.id for n in nodes if n.kind == 'Contract'}
    measured = {n.id for n in nodes} - roots - {G1}
    fields(contracts, roots, 'frozen contract inventory')
    fields(required, measured, 'gate inventory')
    # Everything measured must contribute to the final Integration. A disconnected
    # Work or Check must not quietly disappear by changing the terminal or an edge.
    if not any(n.kind == 'Work' for n in nodes):
        raise ValueError('missing measured Work')
    closure = {terminal}
    for n in reversed(nodes):
        if n.id == terminal and n.kind != 'Integration':
            raise ValueError('expected a final Integration')
        if n.id in closure:
            closure.update(src for src, _ in (*n.binds, *n.unlocks))
        if n.id in roots:
            if n.binds or n.unlocks:
                raise ValueError('contract must be a root')
            fields(contracts[n.id], n.ports, 'frozen contract ports')
        elif n.id == G1:
            if n.unlocks or any(src not in roots for src, _ in n.binds):
                raise ValueError('G1 depends on an unfrozen node')
        else:
            checks = required[n.id]
            if (not isinstance(checks, tuple) or not checks or any(not isinstance(k, str) or not k for k in checks)
                    or len(set(checks)) != len(checks)):
                raise ValueError('expected nonempty distinct gate checks')
            if (any(src == G1 for src, _ in n.binds)
                    or any(src in roots or (rule == 'Frozen') != (src == G1) for src, rule in n.unlocks)):
                raise ValueError('unsupported final-gate anchor')
    if terminal not in measured or not (measured | {G1}) <= closure:
        raise ValueError('incomplete final Integration dependency closure')
    anchored = {G1}
    for n in nodes:
        if n.id in measured:
            if not any(src in anchored for src, _ in (*n.binds, *n.unlocks)):
                raise ValueError('unanchored final-gate node')
            anchored.add(n.id)
    return [n for n in nodes if n.id in measured]


def pull(dag, *, terminal, contracts, required, checks, outputs, snapshot, domain, stale, unverified,
         stale_nodes=()):
    """Reduce trusted check facts. Omitted checks stay unverified, even on portless nodes.

    The snapshot digest covers the frozen graph, measurement inputs, results and
    independent comparison. Stable exported values deliberately exclude provenance.
    """
    nodes = _graph(dag, terminal, contracts, required)
    hex_digest(snapshot, 'gate snapshot')
    schema = f'prism.{name(domain)}-verification/v1'
    fields(checks, required, 'gate observations')
    fields(outputs, required, 'gate outputs')
    if any(not isinstance(xs, (list, tuple)) or any(not isinstance(x, str) or not x for x in xs)
           for xs in (stale, unverified)):
        raise ValueError('invalid snapshot blockers')
    if not isinstance(stale_nodes, (list, tuple)) or any(k not in required for k in stale_nodes):
        raise ValueError('unknown invalidation target')
    states: dict[str, dict] = {}
    for node in nodes:
        key = node.id
        expired = [*stale, *(['changed_input'] if key in stale_nodes else [])]
        current = not (expired or unverified)
        observed = checks[key]
        if (not isinstance(observed, dict) or observed.keys() - set(required[key])
                or any(type(v) is not bool for v in observed.values())):
            raise ValueError(f'invalid check observation: {key}')
        failed = [k for k in required[key] if observed.get(k) is False]
        missing = [k for k in required[key] if k not in observed]
        dependencies = {src for src, _ in (*node.binds, *node.unlocks)} - contracts.keys() - {G1}
        predecessors = {src: states[src]['status'] == 'Valid' for src in sorted(dependencies)}
        if admit(current, not (failed or missing), predecessors.values()):
            fields(outputs[key], node.ports, f'{key} output ports')
            inputs = {f'{src}.{p}': (port_digest(src, p, contracts[src][p]) if src in contracts
                                     else states[src]['ports'][p]) for src, p in node.binds}
            ports = {p: port_digest(key, p, outputs[key][p]) for p in node.ports}
            verification = digest({'schema': schema, 'node': key, 'snapshot': snapshot,
                                   'inputs': inputs, 'ports': ports})
            states[key] = {'status': 'Valid', 'reasons': [], 'inputs': inputs, 'ports': ports,
                           'verification_key': verification}
            continue
        waiting = [src for src, passed in predecessors.items() if not passed]
        if waiting:
            status, reasons = 'Blocked', waiting
        elif failed:
            status, reasons = 'Fail', failed
        elif missing:
            status, reasons = 'Unverified', missing
        else:
            status = 'Unverified' if unverified else 'Stale'
            reasons = [*expired, *unverified]
        states[key] = {'status': status, 'reasons': reasons, 'inputs': {}, 'ports': {}, 'verification_key': None}
    return states
