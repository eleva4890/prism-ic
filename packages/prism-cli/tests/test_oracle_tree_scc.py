"""W2-F1A regression tests: oracle_tree leaf extraction, controller_uid relocation, and Active Chip Runtime SCC=0."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from prism_core.canonical import canonical, digest
from prism_runtime import gate_card, intake, oracle_runner, oracle_tree

PACKAGE = Path(__file__).resolve().parents[1]
GOLDEN_DIR = PACKAGE / 'tests' / 'fixtures' / 'golden'


def _runtime_modules() -> dict[str, Path]:
    return {path.stem: path for path in sorted((PACKAGE / 'prism_runtime').glob('*.py'))}


def _runtime_import_edges(modules: dict[str, Path]) -> list[dict]:
    """Extract all intra-prism_runtime import edges, including lazy and `from prism_runtime import <mod>` forms."""
    edges: list[dict] = []

    def visit(body: list[ast.stmt], module: str, lazy: bool) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node.body, module, True)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, module, lazy)
            elif isinstance(node, ast.Try):
                visit(node.body, module, lazy)
                for handler in node.handlers:
                    visit(handler.body, module, lazy)
                visit(node.orelse, module, lazy)
                visit(node.finalbody, module, lazy)
            elif isinstance(node, (ast.If, ast.For, ast.While)):
                visit(node.body, module, lazy)
                visit(node.orelse, module, lazy)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit(node.body, module, lazy)
            elif isinstance(node, ast.ImportFrom):
                targets: list[tuple[str, str]] = []
                if node.level:
                    if node.module:
                        targets.append((node.module.split('.')[0], 'relative-module'))
                    else:
                        targets.extend((alias.name.split('.')[0], 'relative-names') for alias in node.names)
                else:
                    parts = (node.module or '').split('.')
                    if parts[0] != 'prism_runtime':
                        continue
                    if len(parts) == 1:
                        targets.extend((alias.name.split('.')[0], 'absolute-names') for alias in node.names)
                    else:
                        targets.append((parts[1], 'absolute-module'))
                for target, form in targets:
                    if target in modules and target != module:
                        edges.append({
                            'from': module,
                            'to': target,
                            'line': node.lineno,
                            'lazy': lazy,
                            'form': form,
                        })
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split('.')
                    if parts[0] == 'prism_runtime' and len(parts) > 1 and parts[1] in modules and parts[1] != module:
                        edges.append({
                            'from': module,
                            'to': parts[1],
                            'line': node.lineno,
                            'lazy': lazy,
                            'form': 'import',
                        })

    for name, path in sorted(modules.items()):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        visit(tree.body, name, False)
    edges.sort(key=lambda e: (e['from'], e['to'], e['line'], e['form']))
    return edges


def _tarjan_scc(nodes: list[str], edges: list[dict]) -> list[list[str]]:
    adjacency: dict[str, set[str]] = {node: set() for node in nodes}
    for edge in edges:
        src, dst = edge['from'], edge['to']
        if src in adjacency and dst in adjacency:
            adjacency[src].add(dst)

    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: dict[str, bool] = {}
    stack: list[str] = []
    clusters: list[list[str]] = []
    counter = [0]

    def strong(node: str) -> None:
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack[node] = True
        for target in sorted(adjacency[node]):
            if target not in index:
                strong(target)
                low[node] = min(low[node], low[target])
            elif on_stack.get(target):
                low[node] = min(low[node], index[target])
        if low[node] == index[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack[member] = False
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                clusters.append(sorted(component))

    for node in sorted(nodes):
        if node not in index:
            strong(node)
    return sorted(clusters)


class OracleTreeAndRuntimeSccTests(unittest.TestCase):
    def test_oracle_tree_digest_hash_matches_runner_reexport_and_golden(self):
        self.assertEqual(oracle_tree.ORACLE_PREFIX, 'verify/')
        self.assertEqual(oracle_runner.ORACLE_PREFIX, oracle_tree.ORACLE_PREFIX)
        self.assertIs(oracle_runner.oracle_tree_digest, oracle_tree.oracle_tree_digest)

        files = {
            'governance/plan.json': canonical({'schema': 'prism.development-plan/v1', 'epoch': 1}),
            'governance/contract.json': canonical({'schema': 'prism.contract/v1', 'chip_name': 'golden-chip'}),
            'verify/run_l1.py': b'print("l1")\n',
            'verify/run_work.py': b'print("work")\n',
            'verify/fixtures/expected.json': b'{}\n',
            'workspace/cells/W_core/design.json': b'{"area_um2": 11000}\n',
        }
        direct = oracle_tree.oracle_tree_digest(files)
        reexported = oracle_runner.oracle_tree_digest(files)
        self.assertEqual(direct, reexported)
        self.assertEqual(len(direct), 64)

        # Non-verify/ file edits must not alter oracle_tree_digest; verify/ edits must.
        mutated_ws = dict(files, **{'workspace/cells/W_core/design.json': b'{"area_um2": 99999}\n'})
        self.assertEqual(oracle_tree.oracle_tree_digest(mutated_ws), direct)
        mutated_verify = dict(files, **{'verify/run_work.py': b'print("tampered")\n'})
        self.assertNotEqual(oracle_tree.oracle_tree_digest(mutated_verify), direct)

        # Must match the frozen W1-L2 golden digest identically.
        digests_golden = json.loads((GOLDEN_DIR / 'digests_golden.json').read_text(encoding='utf-8'))
        self.assertEqual(digest(direct), digests_golden['cases']['oracle_tree_digest']['output_sha256'])

        with self.assertRaisesRegex(ValueError, 'no verify/ oracle files'):
            oracle_tree.oracle_tree_digest({'workspace/cells/W_core/design.json': b'{}\n'})

    def test_oracle_tree_is_a_leaf_helper(self):
        modules = _runtime_modules()
        edges = _runtime_import_edges(modules)
        out_runtime = [e for e in edges if e['from'] == 'oracle_tree']
        self.assertEqual({e['to'] for e in out_runtime}, {'documents'})
        self.assertTrue(all(not e['lazy'] for e in out_runtime))
        # documents.py itself has zero intra-runtime outgoing edges.
        self.assertEqual([e for e in edges if e['from'] == 'documents'], [])

        source = (PACKAGE / 'prism_runtime' / 'oracle_tree.py').read_text(encoding='utf-8')
        core_targets: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and not node.level and (node.module or '').startswith('prism_core'):
                core_targets.add(node.module or '')
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith('prism_core'):
                        core_targets.add(alias.name)
        self.assertEqual(core_targets, {'prism_core.canonical'})

    def test_approval_has_zero_dependency_on_oracle_runner(self):
        modules = _runtime_modules()
        edges = _runtime_import_edges(modules)
        approval_to_runner = [e for e in edges if e['from'] == 'approval' and e['to'] == 'oracle_runner']
        self.assertEqual(approval_to_runner, [])
        approval_to_tree = [e for e in edges if e['from'] == 'approval' and e['to'] == 'oracle_tree']
        self.assertTrue(approval_to_tree)
        self.assertTrue(all(not e['lazy'] for e in approval_to_tree))

    def test_intake_has_zero_dependency_on_gate_card_and_compat_reexport_works(self):
        modules = _runtime_modules()
        edges = _runtime_import_edges(modules)
        intake_to_gate_card = [e for e in edges if e['from'] == 'intake' and e['to'] == 'gate_card']
        self.assertEqual(intake_to_gate_card, [])

        self.assertEqual(intake.CONTROLLER, 'prism-worker')
        self.assertEqual(gate_card.CONTROLLER, intake.CONTROLLER)
        self.assertIs(gate_card.controller_uid, intake.controller_uid)

        with patch.object(intake.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=4102)) as getpwnam:
            self.assertEqual(intake.controller_uid(), 4102)
            self.assertEqual(gate_card.controller_uid(), 4102)
            self.assertEqual(getpwnam.call_count, 2)

        # Compatibility for callers/tests patching gate_card.controller_uid or intake.controller_uid.
        with patch.object(gate_card, 'controller_uid', return_value=4242):
            self.assertEqual(gate_card.controller_uid(), 4242)
        with patch.object(intake, 'controller_uid', return_value=4343), \
                patch.object(os, 'geteuid', return_value=4101):
            self.assertEqual(intake.controller(), 4343)

    def test_active_chip_runtime_scc_is_zero_with_full_edges(self):
        modules = _runtime_modules()
        edges = _runtime_import_edges(modules)

        # Confirm full-edge resolver captures `from prism_runtime import <mod>` absolute-names imports.
        self.assertTrue(
            any(e['from'] == 'approval' and e['to'] == 'intake' and e['form'] == 'absolute-names' for e in edges),
            'expected absolute-names edge approval -> intake to be captured',
        )

        baseline = json.loads((GOLDEN_DIR / 'scc_baseline.json').read_text(encoding='utf-8'))
        locked = baseline['enforcement']['locked_classifications']['prism_runtime']
        mock_mods = set(locked['legacy_mock_runtime'])
        legacy_mods = set(locked['legacy_undine_dac_runtime'])
        active_mods = sorted(set(modules) - mock_mods - legacy_mods)
        active_and_mock = sorted(set(active_mods) | mock_mods)
        all_mods = sorted(modules)

        self.assertEqual(_tarjan_scc(active_mods, edges), [], 'Active Chip Runtime SCC must be 0')
        self.assertEqual(
            _tarjan_scc(all_mods, [e for e in edges if not e['lazy']]),
            [],
            'Top-level prism_runtime SCC must be 0',
        )
        self.assertEqual(
            _tarjan_scc(active_and_mock, edges),
            [['authority', 'gate']],
            'Only the frozen Mock pair may remain in Active+Mock Runtime SCC',
        )

        full_scc = _tarjan_scc(all_mods, edges)
        self.assertEqual(len(full_scc), 1)
        self.assertLessEqual(len(full_scc[0]), 23)
        self.assertNotIn('oracle_runner', full_scc[0])
        self.assertNotIn('gate_card', full_scc[0])
        self.assertNotIn('oracle_tree', full_scc[0])


if __name__ == '__main__':
    unittest.main()
