"""Audit the DAG theorems and compare their executable definitions with compile_dag and evaluate_nodes."""
from collections import Counter
from hashlib import sha256
from itertools import product
from pathlib import Path
from random import Random
import subprocess
import sys
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli'))
from prism_core import merkle
from prism_core.dag import G1, compile_dag
from prover import build, check

HERE = Path(__file__).resolve().parent
THEOREMS = """schedule_ordered schedule_blocked schedule_complete dominated_gated compile_sound evaluate_fixpoint
gate_first start_needs_gate valid_iff valid_upstream early_cutoff""".split()
FAILURES = {'duplicate node': 'duplicate', 'invalid unlock requirement': 'gateRule', 'cycle blocks': 'cycle',
            'unlock bypass': 'bypass'}
PORTS = ('p0', 'p1')
SHA = 'a'*40


def ask(exe, requests):
    lines = '\n'.join(' '.join(map(str, r)) for r in requests) + '\n'
    return subprocess.check_output([exe], input=lines, text=True).splitlines()


def names(size, gate):
    """Sorted names with the gate at the requested place, because the scheduler breaks ties by name."""
    return [f'A{i}' for i in range(gate)] + [G1] + [f'W{i}' for i in range(size-gate-1)]


def document(ids, guarded, edges):
    """Edges are (source, target, port or None, requirement or None)."""
    nodes: list[dict[str, Any]] = []
    for i, key in enumerate(ids):
        spec: dict[str, Any] = {'id': key, 'ports': list(PORTS), 'kind': 'Integration' if key == G1 else 'Contract'}
        if guarded[i]:
            spec.update(kind='Work', level='L3' if i % 2 else 'L2', write_scope=[f'workspace/cells/{key}/cell.v'])
        elif i % 3 == 2 and key != G1:
            spec.update(kind='Work', level='L1', write_scope=[f'workspace/cells/{key}/cell.v'])
        nodes.append(spec)
    links = [{'from': ids[a], 'to': ids[b], 'kind': 'bind', 'port': PORTS[port]} if rule is None else
             {'from': ids[a], 'to': ids[b], 'kind': 'unlock', 'requires': rule} for a, b, port, rule in edges]
    return {'schema': 'prism.dag/v1', 'nodes': nodes, 'edges': links}


def encode(ids, guarded, edges):
    out = [ids.index(G1), len(ids)]
    for i in range(len(ids)):
        binds = [(a, port) for a, b, port, rule in edges if b == i and rule is None]
        unlocks = [(a, int(rule == 'Frozen')) for a, b, _, rule in edges if b == i and rule is not None]
        out += [i, int(guarded[i]), len(binds), *(x for e in binds for x in e),
                len(unlocks), *(x for e in unlocks for x in e)]
    return out


def compiled(doc):
    try:
        return compile_dag(doc)
    except ValueError as error:
        return next(v for k, v in FAILURES.items() if str(error).startswith(k) or k in str(error))


def order(ids, nodes):
    return nodes if isinstance(nodes, str) else ' '.join(str(ids.index(n.id)) for n in nodes)


def random_graph(random):
    size = random.randint(2, 7)
    ids = names(size, random.randrange(size))
    gate = ids.index(G1)
    guarded = [i != gate and random.random() < .5 for i in range(size)]
    rank = random.sample(range(size), size)
    edges: list[tuple[int, int, int | None, str | None]] = []
    for a, b in product(range(size), repeat=2):
        if rank[a] >= rank[b] and random.random() > .01:
            continue
        edges += [(a, b, port, None) for port in range(2) if random.random() < .2]
        if random.random() < (.7 if a == gate else .25):
            edges.append((a, b, None, 'Frozen' if random.random() < (.98 if a == gate else .5) else 'Pass'))
    return ids, guarded, edges


def compilation(exe, random):
    """Every three-node graph with one edge per ordered pair, then larger graphs with parallel edges."""
    cases = []
    pairs = [(a, b) for a, b in product(range(3), repeat=2) if a != b]
    for gate in range(3):
        for kinds in product(range(4), repeat=len(pairs)):
            edges = [(a, b, *((0, None), (None, 'Pass'), (None, 'Frozen'))[k-1])
                     for (a, b), k in zip(pairs, kinds, strict=True) if k]
            guarded = [i != gate and bool(sum(kinds) + i & 1 or i == 2) for i in range(3)]
            cases.append((names(3, gate), guarded, edges))
    cases += [random_graph(random) for _ in range(6000)]
    seen: Counter[str] = Counter()
    for case, expected in zip(cases, ask(exe, [encode(*c) for c in cases]), strict=True):
        got = order(case[0], compiled(document(*case)))
        seen[got if got in FAILURES.values() else 'accepted'] += 1
        check(expected == got, f'divergent compilation: {case}: {expected} / {got}')
    duplicate = document(['A0', G1, 'A0'], [False]*3, [])
    check(compiled(duplicate) == 'duplicate', 'duplicate node accepted')
    check(ask(exe, [[1, 2, 0, 0, 0, 0, 0, 0, 0, 0]]) == ['duplicate'], 'duplicate node accepted by Lean')
    check(all(seen[k] > 100 for k in ('accepted', 'gateRule', 'cycle', 'bypass')), f'missing outcome: {seen}')
    print(f'{len(cases)} graphs agree: {dict(sorted(seen.items()))}')


class World:
    """A snapshot and receipts whose digests are interned as numbers for Lean."""
    def __init__(self, random, ids, nodes):
        self.random, self.ids, self.nodes = random, ids, nodes
        self.numbers: dict[str, int] = {}
        self.snapshot = {'domain': 'mock', 'epoch': 1, 'commit_sha': SHA, 'undine_lock_hash': 'b'*64,
                         'recipe_sha256': 'c'*64,
                         'nodes': {k: {'design_sha256': f'{i+1:064x}', 'ports': {p: i*2+j for j, p in enumerate(PORTS)}}
                                   for i, k in enumerate(ids)}}
        # Half of the worlds are fully verified except for one node, so that a single cause is visible.
        single = random.choice(ids) if random.random() < .5 else None
        self.receipts = {}
        for node in nodes:
            receipt = self.receipt(node, single is None and random.random() < .25 or node.id == single)
            if receipt:
                self.receipts[node.id] = receipt

    def number(self, value):
        return self.numbers.setdefault(value, len(self.numbers) + 1)

    def project(self, node):
        return merkle._project(node, self.snapshot)

    def receipt(self, node, broken):
        random = self.random
        by_id = {n.id: n for n in self.nodes}
        inputs = {f'{a}.{p}': self.project(by_id[a])[1][p] for a, p in node.binds}
        result = {'undine_lock_hash': 'b'*64, 'node_digest': self.project(node)[0], 'recorded_inputs': inputs,
                  'frozen': random.random() < .8}
        if broken:
            fault = random.choice(('missing', 'env', 'subject', 'added', 'removed', 'changed', 'thawed'))
            if fault == 'missing':
                return None
            if fault in ('removed', 'changed') and not inputs:
                fault = 'subject'
            if fault == 'env':
                result['undine_lock_hash'] = 'd'*64
            elif fault == 'subject':
                result['node_digest'] = 'e'*64
            elif fault == 'added':
                unused = [f'{k}.{p}' for k in self.ids for p in PORTS if f'{k}.{p}' not in inputs]
                if unused:
                    inputs[random.choice(unused)] = 'f'*64
            elif fault == 'removed':
                del inputs[random.choice(list(inputs))]
            elif fault == 'changed':
                inputs[random.choice(list(inputs))] = 'f'*64
            else:
                result['frozen'] = False
        return result

    def encode(self):
        projected = {n.id: self.project(n) for n in self.nodes}
        out = [self.number('b'*64), len(self.ids)]
        for i, key in enumerate(self.ids):
            out += [i, self.number(projected[key][0])]
        out.append(len(self.ids)*len(PORTS))
        for i, key in enumerate(self.ids):
            for j, port in enumerate(PORTS):
                out += [i, j, self.number(projected[key][1][port])]
        out.append(len(self.receipts))
        for key, r in self.receipts.items():
            out += [self.ids.index(key), self.number(r['undine_lock_hash']), self.number(r['node_digest']),
                    len(r['recorded_inputs'])]
            for ref, value in r['recorded_inputs'].items():
                producer, port = ref.split('.')
                out += [self.ids.index(producer), PORTS.index(port), self.number(value)]
            out.append(int(r['frozen']))
        return out


def evaluation(exe, random):
    """Receipt authentication runs before this point. Everything after it is the unmodified evaluator."""
    requests: list[list[int]] = []
    actual: list[str] = []
    seen: Counter[str] = Counter()
    while len(requests) < 8000:
        graph = random_graph(random)
        nodes = compiled(document(*graph))
        if isinstance(nodes, str):
            continue
        ids = graph[0]
        world = World(random, ids, nodes)
        with patch.object(merkle, 'validated_passes', lambda bundle, snapshot, nodes: bundle):
            states = merkle.evaluate_nodes(nodes, world.snapshot, world.receipts)['nodes']
        rows = []
        for node in nodes:
            s = states[node.id]
            start = s['next'] in ('verify', 'reverify')
            seen[s['status'] + ('' if s['unlocked'] else ' locked')] += 1
            rows.append(''.join(str(int(x)) for x in (s['status'] == 'Valid', s['unlocked'], s['frozen'], start)))
        requests.append(encode(*graph) + world.encode())
        actual.append(order(ids, nodes) + ' | ' + ' '.join(rows))
    for request, expected, got in zip(requests, ask(exe, requests), actual, strict=True):
        check(expected == got, f'divergent evaluation: {request}: {expected} / {got}')
    check(len(seen) == 6 and min(seen.values()) > 100, f'missing state: {seen}')
    print(f'{len(actual)} evaluations agree: {dict(sorted(seen.items()))}')


def main():
    with build(HERE, 'Dag', THEOREMS) as exe:
        random = Random(0)
        compilation(exe, random)
        evaluation(exe, random)
        print('Lean source SHA-256', sha256((HERE/'Dag.lean').read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
