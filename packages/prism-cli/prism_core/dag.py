"""Compile a declarative inner DAG. Scheduling and validity have separate edges."""
from dataclasses import dataclass
import heapq
import re

from .canonical import fields

G1 = 'G1_walking_skeleton'
IDENTIFIER = r'[A-Za-z][A-Za-z0-9_]{0,95}'
_NAME = re.compile(IDENTIFIER)


def name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError(f'invalid identifier: {value!r}')
    return value


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    level: str | None
    ports: tuple[str, ...]
    write_scope: tuple[str, ...]
    binds: tuple[tuple[str, str], ...]    # (producer, port)
    unlocks: tuple[tuple[str, str], ...]  # (predecessor, Pass | Frozen)


def compile_dag(doc):
    """Return deterministic topological order, rejecting even mixed bind/unlock cycles.

    A tightly coupled L2/L3 block is declared as one Work vertex. The external
    graph must be acyclic; an arbitrary cycle is never silently collapsed.
    """
    fields(doc, {'schema', 'nodes', 'edges'}, 'dag')
    if doc['schema'] != 'prism.dag/v1' or not all(isinstance(doc[k], list) for k in ('nodes', 'edges')):
        raise ValueError('expected prism.dag/v1 with nodes and edges arrays')
    nodes = {}
    for spec in doc['nodes']:
        if not isinstance(spec, dict) or spec.get('kind') not in ('Contract', 'Work', 'Integration', 'Check'):
            raise ValueError('invalid node kind')
        work = spec['kind'] == 'Work'
        required = {'id', 'kind', 'ports'}
        if work:
            required.update(('level', 'write_scope'))
        fields(spec, required, 'node')
        key = name(spec['id'])
        # File formats belong to adapters. Only literal, node-owned cell files
        # may be writable; no directories, wildcards, traversal or shared TB.
        if work:
            scope = spec['write_scope']
            if (not isinstance(scope, list) or not scope
                    or any(not isinstance(p, str) or not re.fullmatch(
                        rf'workspace/cells/{key}/[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*',
                        p) for p in scope)
                    or len(set(scope)) != len(scope)
                    or any(p2.startswith(p1 + '/') for p1 in scope for p2 in scope)):
                raise ValueError(f'unsupported write_scope: {key}')
        if key in nodes:
            raise ValueError(f'duplicate node: {key}')
        if work and spec['level'] not in ('L1', 'L2', 'L3'):
            raise ValueError(f'invalid Work level: {key}')
        ports = spec['ports']
        if not isinstance(ports, list) or len({name(p) for p in ports}) != len(ports):
            raise ValueError(f'invalid or duplicate ports: {key}')
        nodes[key] = spec
    if nodes.get(G1, {}).get('kind') not in ('Integration', 'Check'):
        raise ValueError(f'missing Integration/Check: {G1}')

    binds: dict[str, set[tuple[str, str]]] = {key: set() for key in nodes}
    unlocks: dict[str, dict[str, str]] = {key: {} for key in nodes}
    outgoing: dict[str, set[str]] = {key: set() for key in nodes}
    degree = dict.fromkeys(nodes, 0)
    for edge in doc['edges']:
        if not isinstance(edge, dict) or edge.get('kind') not in ('bind', 'unlock'):
            raise ValueError('invalid edge kind')
        bind = edge['kind'] == 'bind'
        fields(edge, {'from', 'to', 'kind', 'port' if bind else 'requires'}, 'edge')
        src, dst = name(edge['from']), name(edge['to'])
        if src not in nodes or dst not in nodes:
            raise ValueError(f'unknown endpoint: {src} -> {dst}')
        if bind:
            port = name(edge['port'])
            if port not in nodes[src]['ports']:
                raise ValueError(f'unknown port: {src}.{port}')
            if (src, port) in binds[dst]:
                raise ValueError(f'duplicate bind: {src}.{port} -> {dst}')
            binds[dst].add((src, port))
        else:
            condition = edge['requires']
            if condition not in ('Pass', 'Frozen') or (src == G1 and condition != 'Frozen'):
                raise ValueError(f'invalid unlock requirement: {src} -> {dst}')
            if src in unlocks[dst]:
                raise ValueError(f'duplicate unlock: {src} -> {dst}')
            unlocks[dst][src] = condition
        # Multiple ports and an unlock may share the same pair of vertices.
        if dst not in outgoing[src]:
            outgoing[src].add(dst)
            degree[dst] += 1

    ready = [key for key, count in degree.items() if not count]
    heapq.heapify(ready)
    ordered = []
    dominated = set()
    while ready:
        key = heapq.heappop(ready)
        spec = nodes[key]
        # Only unlock edges count for dominance. Contract binds are NOT bypasses.
        if key == G1 or (unlocks[key] and all(u in dominated for u in unlocks[key])):
            dominated.add(key)
        ordered.append(Node(key, spec['kind'], spec.get('level'), tuple(sorted(spec['ports'])),
                            tuple(spec.get('write_scope', [])), tuple(sorted(binds[key])),
                            tuple(sorted(unlocks[key].items()))))
        for dst in outgoing[key]:
            degree[dst] -= 1
            if degree[dst] == 0:
                heapq.heappush(ready, dst)
    if len(ordered) != len(nodes):
        raise ValueError('cycle blocks: ' + ', '.join(sorted(k for k, count in degree.items() if count)))
    for node in ordered:
        if node.level in ('L2', 'L3') and node.id not in dominated:
            raise ValueError(f'{G1} unlock bypass: {node.id}')
    return tuple(ordered)
