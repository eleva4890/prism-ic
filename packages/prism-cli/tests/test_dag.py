import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from prism_fixtures import create_chip
from prism_core.canonical import canonical, digest
from prism_core.dag import G1, compile_dag
from prism_runtime.cli import main
from prism_runtime.documents import load_dag
from prism_runtime.gate import HISTORY, gate_check

DAG = Path(__file__).with_name('graph.yaml')


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.dag = load_dag(DAG)

    def test_topology_is_deterministic_and_ports_can_share_an_edge_pair(self):
        self.dag['edges'].extend([
            {'kind': 'bind', 'from': 'W_frontend', 'port': 'physical', 'to': 'A_integration'},
            {'kind': 'unlock', 'from': 'W_frontend', 'requires': 'Pass', 'to': 'A_integration'},
        ])
        expected = compile_dag(self.dag)
        self.dag['nodes'].reverse()
        self.dag['edges'].reverse()
        for node in self.dag['nodes']:
            node['ports'].reverse()
        self.assertEqual(compile_dag(self.dag), expected)
        order = [node.id for node in expected]
        for edge in self.dag['edges']:
            self.assertLess(order.index(edge['from']), order.index(edge['to']))

    def test_duplicate_or_unknown_declarations_fail_closed(self):
        for change, error in [
            (lambda d: d['nodes'].append(d['nodes'][0]), 'duplicate node'),
            (lambda d: d['nodes'][0]['ports'].append('spec'), 'duplicate ports'),
            (lambda d: d['nodes'][0].update(validity='Valid'), 'expected exactly'),
            (lambda d: d['nodes'][0].update(id='bad.ref'), 'invalid identifier'),
            (lambda d: d['nodes'][3].update(level='L4'), 'level'),
            (lambda d: d['edges'].append(d['edges'][0]), 'duplicate bind'),
            (lambda d: d['edges'].append(d['edges'][2]), 'duplicate unlock'),
            (lambda d: d['edges'][0].update(port='typo'), 'unknown port'),
            (lambda d: d['edges'][0].update(to='typo'), 'unknown endpoint'),
            (lambda d: d['edges'][0].update(kind='E_D'), 'invalid edge'),
            (lambda d: d['edges'][2].update(requires='Pass'), 'unlock requirement'),
            (lambda d: d['nodes'].pop(2), 'missing Integration'),
        ]:
            with self.subTest(error=error):
                dag = load_dag(DAG)
                change(dag)
                with self.assertRaisesRegex(ValueError, error):
                    compile_dag(dag)

    def test_long_unlock_chain_needs_no_recursion(self):
        prev = G1
        for i in range(1200):
            key = f'Block_{i}'
            self.dag['nodes'].append({'id': key, 'kind': 'Work', 'level': 'L3', 'ports': [],
                                      'write_scope': [f'workspace/cells/{key}/layout.json']})
            self.dag['edges'].append({'kind': 'unlock', 'from': prev, 'to': key,
                                      'requires': 'Frozen' if prev == G1 else 'Pass'})
            prev = key
        self.assertEqual(len(compile_dag(self.dag)), len(self.dag['nodes']))

    def test_cycles_in_either_or_both_edge_kinds_are_rejected(self):
        for edge in [
            {'kind': 'bind', 'from': 'A_integration', 'port': 'status', 'to': 'W_frontend'},
            {'kind': 'unlock', 'from': 'W_frontend', 'requires': 'Pass', 'to': G1},
            {'kind': 'bind', 'from': 'W_frontend', 'port': 'logical', 'to': G1},
        ]:
            with self.subTest(edge=edge), self.assertRaisesRegex(ValueError, 'cycle'):
                compile_dag({**self.dag, 'edges': [*self.dag['edges'], edge]})

    def test_dominance_uses_only_unlocks_and_covers_all_paths(self):
        extra = {'kind': 'unlock', 'from': 'C_budget', 'requires': 'Pass', 'to': 'W_frontend'}
        self.dag['edges'].append(extra)
        with self.assertRaisesRegex(ValueError, 'bypass'):
            compile_dag(self.dag)
        self.dag['edges'].remove(extra)
        self.dag['edges'].remove(next(e for e in self.dag['edges'] if e['kind'] == 'unlock'))
        self.dag['edges'].append({'kind': 'bind', 'from': G1, 'port': 'status', 'to': 'W_frontend'})
        with self.assertRaisesRegex(ValueError, 'bypass'):
            compile_dag(self.dag)


class BoundaryTests(unittest.TestCase):
    def test_canonical_json_is_utf8_sorted_and_rejects_lossy_values(self):
        self.assertEqual(canonical({'b': ['波形', None], 'a': 1}), '{"a":1,"b":["波形",null]}'.encode())
        value = {'😀': '日本', '\ue000': [True, None], '2': 0, '10': {'3': 1, '11': -1}}
        self.assertEqual(canonical(value), '{"10":{"11":-1,"3":1},"2":0,"\ue000":[true,null],"😀":"日本"}'.encode())
        self.assertNotEqual(digest(True), digest(1))
        self.assertNotEqual(digest([1, 2]), digest([2, 1]))
        for value in (1.0, float('nan'), float('inf'), 2**53, {1: 'ambiguous'}, '\ud800'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                canonical(value)

    def test_cli_is_read_only_deterministic_and_not_a_gate(self):
        with TemporaryDirectory() as tmp:
            root, output_dir = Path(tmp, 'chip'), Path(tmp, 'out')
            gate_check(root, create_chip(root), 'W_frontend', output=output_dir)
            path, receipts = output_dir / 'snapshot.json', root / HISTORY
            before = {f: f.read_bytes() for f in output_dir.iterdir()}
            for accepted, status in [([], 'Unverified'), (['--passes', str(receipts)], 'Valid')]:
                output = StringIO()
                with redirect_stdout(output):
                    code = main(['dag-status', '--dag', str(root / 'governance/dag.yaml'),
                                 '--snapshot', str(path), '--json', *accepted])
                self.assertEqual(code, 0)
                report = json.loads(output.getvalue())
                self.assertFalse(report['can_promote'])
                self.assertEqual(report['nodes'][G1]['status'], status)
                self.assertEqual(output.getvalue().encode(), canonical(report) + b'\n')
            self.assertEqual(before, {f: f.read_bytes() for f in output_dir.iterdir()})

    def test_reject_ambiguous_documents(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'dag.yaml')
            path.write_text('ports: [on, off]')
            self.assertEqual(load_dag(path), {'ports': ['on', 'off']})
            for text in ('a: 1\na: 2', 'a: &id 1\nb: *id', '!!python/object:builtins.str {}', '!!set {a: null}'):
                path.write_text(text)
                with self.subTest(text=text), self.assertRaises((ValueError, yaml.YAMLError)):
                    load_dag(path)
            path.write_text('{"epoch":1,"epoch":2}')
            with redirect_stderr(StringIO()) as err:
                self.assertEqual(main(['dag-status', '--dag', str(DAG), '--snapshot', str(path)]), 2)
            self.assertIn('duplicate key', err.getvalue())
