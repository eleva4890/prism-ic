"""W3-F1 verification tests for behavior-invariant oracle_runner decomposition."""
from __future__ import annotations

import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical, digest
from prism_core.chip_dag import RECEIPT_BUNDLE_SCHEMA, build_integration_receipt, build_work_receipt
from prism_runtime import (
    oracle_artifacts,
    oracle_receipts,
    oracle_runner,
    oracle_sandbox,
    oracle_tree,
)

PACKAGE = Path(__file__).resolve().parents[1]
RUNTIME_DIR = PACKAGE / 'prism_runtime'
GOLDEN_DIR = PACKAGE / 'tests' / 'fixtures' / 'golden'
SPLIT_MODULES = ('oracle_runner', 'oracle_sandbox', 'oracle_receipts', 'oracle_artifacts')


def _mccabe_cc(node: ast.AST) -> int:
    cc = 1
    for child in ast.walk(node):
        if isinstance(
            child,
            (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.AsyncWith, ast.IfExp, ast.comprehension),
        ):
            cc += 1
        elif isinstance(child, ast.BoolOp):
            cc += len(child.values) - 1
    return cc


def _runtime_import_edges(modules: dict[str, Path]) -> list[dict]:
    edges: list[dict] = []

    def visit(body: list[ast.stmt], module: str, lazy: bool) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node.body, module, True)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, module, lazy)
            elif isinstance(node, ast.Try):
                visit(node.body, module, lazy)
                for h in node.handlers:
                    visit(h.body, module, lazy)
                visit(node.orelse, module, lazy)
                visit(node.finalbody, module, lazy)
            elif isinstance(node, (ast.If, ast.For, ast.While)):
                visit(node.body, module, lazy)
                visit(node.orelse, module, lazy)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                visit(node.body, module, lazy)
            elif isinstance(node, ast.ImportFrom):
                targets: list[str] = []
                if node.level:
                    if node.module:
                        targets.append(node.module.split('.')[0])
                    else:
                        targets.extend(al.name.split('.')[0] for al in node.names)
                else:
                    parts = (node.module or '').split('.')
                    if parts[0] != 'prism_runtime':
                        continue
                    targets.extend(
                        [al.name.split('.')[0] for al in node.names] if len(parts) == 1 else [parts[1]]
                    )
                for target in targets:
                    if target in modules and target != module:
                        edges.append({'from': module, 'to': target, 'lazy': lazy})
            elif isinstance(node, ast.Import):
                for al in node.names:
                    parts = al.name.split('.')
                    if parts[0] == 'prism_runtime' and len(parts) > 1 and parts[1] in modules and parts[1] != module:
                        edges.append({'from': module, 'to': parts[1], 'lazy': lazy})

    for name, path in sorted(modules.items()):
        visit(ast.parse(path.read_text(encoding='utf-8')).body, name, False)
    return edges


def _tarjan_scc(nodes: list[str], edges: list[dict]) -> list[list[str]]:
    adj: dict[str, set[str]] = {n: set() for n in nodes}
    for e in edges:
        if e['from'] in adj and e['to'] in adj:
            adj[e['from']].add(e['to'])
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
        for nxt in sorted(adj[node]):
            if nxt not in index:
                strong(nxt)
                low[node] = min(low[node], low[nxt])
            elif on_stack.get(nxt):
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            comp: list[str] = []
            while True:
                m = stack.pop()
                on_stack[m] = False
                comp.append(m)
                if m == node:
                    break
            if len(comp) > 1:
                clusters.append(sorted(comp))

    for n in sorted(nodes):
        if n not in index:
            strong(n)
    return sorted(clusters)


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def _commit(root: Path, msg: str) -> str:
    _git(root, 'add', '-A')
    _git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)
    return _git(root, 'rev-parse', 'HEAD')


_WORK_SCRIPT = """import hashlib, json, os
from pathlib import Path
work = os.environ["PRISM_WORK_ID"]
design = json.loads(Path(f"workspace/cells/{work}/design.json").read_text())
art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")
art_map = {"raw_sha256": "b" * 64}
if art_dir:
    payload = f"netlist:{work}:{design['area_um2']}:{design['idd_ua']}\\n".encode("utf-8")
    (Path(art_dir) / "dut.spice").write_bytes(payload)
    art_map["dut.spice"] = hashlib.sha256(payload).hexdigest()
print(json.dumps({
    "schema": "prism.work-measurement/v1",
    "work": work,
    "recipe": "generic-l3/v1",
    "corners": ["tt", "ss", "ff"],
    "checks": {"headroom": "Pass", "drc": "Pass", "lvs": "Pass"},
    "metrics": {"gain_db": int(design.get("gain_db", 42))},
    "budget_usage": {"area_um2": int(design["area_um2"]), "idd_ua": int(design["idd_ua"])},
    "artifacts": art_map,
}))
"""

_INTEG_SCRIPT = """import hashlib, json, os
from pathlib import Path
art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")
art_map = {"raw_sha256": "c" * 64}
if art_dir:
    payload = b"top-integration-signoff\\n"
    (Path(art_dir) / "top.gds.txt").write_bytes(payload)
    art_map["top.gds.txt"] = hashlib.sha256(payload).hexdigest()
print(json.dumps({
    "schema": "prism.integration-measurement/v1",
    "node": "I_top",
    "recipe": "generic-top/v1",
    "corners": ["tt", "ss", "ff"],
    "checks": {"drc": "Pass", "lvs": "Pass", "interface": "Pass"},
    "metrics": {"top_margin_mv": 120},
    "artifacts": art_map,
}))
"""

_L1_SCRIPT = """import json
print(json.dumps({
    "schema": "prism.l1-measurement/v1",
    "recipe": "generic-l1/v1",
    "corners": ["tt"],
    "metrics": {"margin_uv": 5000},
    "blockers": [],
    "raw_sha256": "a" * 64,
    "visuals": ["WalkingSkeleton.html"],
}))
"""


def _make_two_work_chip_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-q', '-b', 'main')
    (root / 'governance').mkdir()
    (root / 'verify').mkdir()
    (root / 'workspace/cells/W_a').mkdir(parents=True)
    (root / 'workspace/cells/W_b').mkdir(parents=True)

    (root / 'governance/dag.yaml').write_text(
        'schema: prism.dag/v1\nnodes:\n'
        '  - {id: C_if, kind: Contract, ports: [spec]}\n'
        '  - {id: C_budget, kind: Contract, ports: [W_a, W_b, total]}\n'
        '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
        '  - {id: W_a, kind: Work, level: L3, ports: [budget, out], write_scope: [workspace/cells/W_a/design.json]}\n'
        '  - {id: W_b, kind: Work, level: L3, ports: [budget, out], write_scope: [workspace/cells/W_b/design.json]}\n'
        '  - {id: I_top, kind: Integration, ports: [status]}\n'
        'edges:\n'
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_a}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_b}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_a}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_b}\n'
        '  - {kind: bind, from: C_budget, port: W_a, to: W_a}\n'
        '  - {kind: bind, from: C_budget, port: W_b, to: W_b}\n'
        '  - {kind: bind, from: W_a, port: out, to: I_top}\n'
        '  - {kind: bind, from: W_b, port: out, to: I_top}\n',
        encoding='utf-8',
    )
    (root / 'governance/budget.yaml').write_text(
        'epoch: 1\n'
        'total: {area_um2: 50000, idd_ua: 80}\n'
        'allocations:\n'
        '  W_a: {area_um2: 20000, idd_ua: 30}\n'
        '  W_b: {area_um2: 20000, idd_ua: 30}\n'
        'pairs: [[W_a, W_b]]\n',
        encoding='utf-8',
    )
    (root / 'governance/contract.json').write_bytes(
        canonical({'schema': 'prism.contract/v1', 'chip_name': 'split-test-chip'})
    )
    plan = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': ['W_a', 'W_b'], 'integration_nodes': ['I_top']},
        'atomic_gates': {
            wid: {
                'recipe': 'generic-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss', 'ff'],
                'required_checks': ['headroom', 'drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            }
            for wid in ('W_a', 'W_b')
        },
        'integration_gate': {
            'node': 'I_top',
            'recipe': 'generic-top/v1',
            'oracle_cmd': 'verify/run_integ.py',
            'corners': ['tt', 'ss', 'ff'],
            'required_checks': ['drc', 'lvs', 'interface'],
        },
        'subagent_tasks': {
            wid: {
                'write_scope': [f'workspace/cells/{wid}/design.json'],
                'architect': f'Design {wid}',
                'builder': f'Edit {wid} only',
                'reviewer': f'Audit {wid}',
                'max_attempts': 5,
                'escalation': 'human_review',
            }
            for wid in ('W_a', 'W_b')
        },
        'compute_budget': {
            'hard_cap_usd_cents': 1000,
            'max_tokens': 2_000_000,
            'max_cpu_minutes': 60,
            'reserve_pct': 15,
            'warn_pct': 80,
            'stop_pct': 100,
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }
    (root / 'governance/plan.json').write_bytes(canonical(plan))
    (root / 'verify/run_l1.py').write_text(_L1_SCRIPT, encoding='utf-8')
    (root / 'verify/run_work.py').write_text(_WORK_SCRIPT, encoding='utf-8')
    (root / 'verify/run_integ.py').write_text(_INTEG_SCRIPT, encoding='utf-8')
    (root / 'workspace/cells/W_a/design.json').write_text(json.dumps({'area_um2': 15000, 'idd_ua': 20}), encoding='utf-8')
    (root / 'workspace/cells/W_b/design.json').write_text(json.dumps({'area_um2': 14000, 'idd_ua': 18}), encoding='utf-8')
    return _commit(root, 'hg1 frozen baseline')


class OracleSplitArchitectureTests(unittest.TestCase):
    def test_module_loc_complexity_and_unidirectional_dag(self):
        for name in SPLIT_MODULES:
            path = RUNTIME_DIR / f'{name}.py'
            text = path.read_text(encoding='utf-8')
            loc = len(text.splitlines())
            self.assertGreaterEqual(loc, 100, f'{name}.py must not be a micro-file (< 100 LOC): {loc}')
            self.assertLessEqual(loc, 550, f'{name}.py exceeds 550 LOC cap: {loc}')
            tree = ast.parse(text, filename=str(path))
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    cc = _mccabe_cc(node)
                    self.assertLessEqual(cc, 60, f'{name}.{node.name} CC={cc} exceeds 60')
                elif isinstance(node, ast.ClassDef):
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            cc = _mccabe_cc(item)
                            self.assertLessEqual(cc, 60, f'{name}.{node.name}.{item.name} CC={cc} exceeds 60')

        modules = {p.stem: p for p in sorted(RUNTIME_DIR.glob('*.py'))}
        edges = _runtime_import_edges(modules)
        oracle_family = set(SPLIT_MODULES) | {'oracle_tree'}
        intra = {m: sorted({e['to'] for e in edges if e['from'] == m and e['to'] in oracle_family}) for m in oracle_family}

        self.assertEqual(intra['oracle_tree'], [])
        self.assertEqual(intra['oracle_artifacts'], [])
        self.assertEqual(intra['oracle_sandbox'], ['oracle_artifacts', 'oracle_tree'])
        self.assertEqual(intra['oracle_receipts'], ['oracle_artifacts'])
        self.assertEqual(
            intra['oracle_runner'],
            ['oracle_artifacts', 'oracle_receipts', 'oracle_sandbox', 'oracle_tree'],
        )
        for helper in ('oracle_sandbox', 'oracle_receipts', 'oracle_artifacts', 'oracle_tree'):
            self.assertNotIn('oracle_runner', intra[helper])

        # Active Chip Runtime SCC remains 0 with the new split modules present.
        baseline = json.loads((GOLDEN_DIR / 'scc_baseline.json').read_text(encoding='utf-8'))
        locked = baseline['enforcement']['locked_classifications']['prism_runtime']
        inactive = set(locked['legacy_mock_runtime']) | set(locked['legacy_undine_dac_runtime'])
        active_mods = sorted(set(modules) - inactive)
        self.assertEqual(_tarjan_scc(active_mods, edges), [])

    def test_all_split_modules_are_chip_and_pdk_agnostic(self):
        forbidden_imports = ('dac', 'sensor', 'bank', 'buffer_bank', 'sky130', 'sg13g2', 'tt_', 'adapters')
        for name in SPLIT_MODULES:
            path = RUNTIME_DIR / f'{name}.py'
            source = path.read_text(encoding='utf-8')
            for node in ast.walk(ast.parse(source)):
                targets: list[str] = []
                if isinstance(node, ast.ImportFrom):
                    if node.module:
                        targets.append(node.module)
                    targets.extend(al.name for al in node.names)
                elif isinstance(node, ast.Import):
                    targets.extend(al.name for al in node.names)
                for target in targets:
                    for part in target.split('.'):
                        self.assertFalse(part.startswith(forbidden_imports), f'{name}.py forbidden import {target!r}')

    def test_oracle_runner_preserves_all_public_and_compat_reexports(self):
        self.assertEqual(oracle_runner.ORACLE_PREFIX, oracle_tree.ORACLE_PREFIX)
        self.assertIs(oracle_runner.oracle_tree_digest, oracle_tree.oracle_tree_digest)
        self.assertEqual(oracle_runner.ARTIFACT_MANIFEST_SCHEMA, oracle_artifacts.ARTIFACT_MANIFEST_SCHEMA)
        self.assertIs(oracle_runner._collect_and_archive_artifacts, oracle_artifacts._collect_and_archive_artifacts)
        self.assertEqual(oracle_runner.FIXTURES_PREFIX, oracle_sandbox.FIXTURES_PREFIX)
        self.assertEqual(oracle_runner.GOVERNANCE_PREFIX, oracle_sandbox.GOVERNANCE_PREFIX)
        self.assertIs(oracle_runner._oracle_runtime_files, oracle_sandbox._oracle_runtime_files)
        self.assertIs(oracle_runner.verify_write_scope, oracle_sandbox.verify_write_scope)
        self.assertIs(oracle_runner._write_tree, oracle_sandbox._write_tree)
        self.assertIs(oracle_runner._exec_oracle, oracle_sandbox._exec_oracle)
        self.assertIs(oracle_runner.run_l1_oracle, oracle_sandbox.run_l1_oracle)
        self.assertIs(
            oracle_runner._execute_work_in_isolated_scratch,
            oracle_sandbox._execute_work_in_isolated_scratch,
        )
        self.assertIs(
            oracle_runner._execute_integration_in_isolated_scratch,
            oracle_sandbox._execute_integration_in_isolated_scratch,
        )
        self.assertIs(oracle_runner._resolve_budget_paths, oracle_sandbox._resolve_budget_paths)
        self.assertIs(oracle_runner._load_budget_accounting, oracle_sandbox._load_budget_accounting)
        self.assertIs(oracle_runner._write_budget_accounting, oracle_sandbox._write_budget_accounting)
        self.assertIs(oracle_runner._merge_budget_statuses, oracle_sandbox._merge_budget_statuses)
        self.assertIs(oracle_runner._contract_and_design_digests, oracle_receipts._contract_and_design_digests)
        for entry in ('run_l1_oracle', 'run_work_oracle', 'run_chip_dag', 'run_chip_pr_ci'):
            self.assertTrue(callable(getattr(oracle_runner, entry)))


class OracleArtifactsUnitTests(unittest.TestCase):
    def test_collect_and_archive_artifacts_and_manifest_determinism(self):
        with TemporaryDirectory(prefix='prism-art-split-') as td:
            root = Path(td) / 'chip'
            root.mkdir()
            scratch = Path(td) / 'scratch'
            (scratch / 'sub').mkdir(parents=True)
            data = b'waveform-bytes-v1\n'
            (scratch / 'sub' / 'sim.raw').write_bytes(data)
            expected_sha = sha256(data).hexdigest()

            dest = Path(td) / 'out' / 'W_a'
            archived = oracle_artifacts._collect_and_archive_artifacts(
                scratch,
                dest,
                {'artifacts': {'sub/sim.raw': expected_sha}},
                owner_label='W_a',
            )
            self.assertEqual(archived['owner'], 'W_a')
            self.assertEqual(archived['file_count'], 1)
            self.assertEqual(archived['total_bytes'], len(data))
            self.assertEqual(archived['files']['sub/sim.raw']['sha256'], expected_sha)
            self.assertEqual((dest / 'sub' / 'sim.raw').read_bytes(), data)

            # Digest mismatch must fail closed.
            with self.assertRaisesRegex(ValueError, 'disagrees with measurement.artifacts'):
                oracle_artifacts._collect_and_archive_artifacts(
                    scratch,
                    Path(td) / 'out_bad',
                    {'artifacts': {'sim.raw': '0' * 64}},
                    owner_label='W_a',
                )

            # Symlinks inside PRISM_ARTIFACTS_DIR are forbidden.
            os.symlink(scratch / 'sub' / 'sim.raw', scratch / 'evil_link')
            with self.assertRaisesRegex(ValueError, 'non-regular file forbidden'):
                oracle_artifacts._collect_and_archive_artifacts(
                    scratch, Path(td) / 'out_sym', {}, owner_label='W_a',
                )

            # External-dir enforcement & manifest digest invariance.
            with self.assertRaises(ValueError):
                oracle_artifacts.validate_artifacts_out_dir(root, root / 'inside_artifacts')
            m_path_str, m_sha = oracle_artifacts.write_artifact_manifest(
                art_out_path=Path(td) / 'manifest_out',
                frozen_commit='1' * 40,
                candidate_commit='2' * 40,
                oracle_tree_sha256='3' * 64,
                plan_sha256='4' * 64,
                work_results={'W_a': {'archived_artifacts': archived}},
                integration_results={},
            )
            doc = json.loads(Path(m_path_str).read_text(encoding='utf-8'))
            self.assertEqual(doc['schema'], oracle_artifacts.ARTIFACT_MANIFEST_SCHEMA)
            self.assertEqual(digest(doc), m_sha)


class OracleSandboxUnitTests(unittest.TestCase):
    def test_write_scope_readonly_tree_and_budget_ledger_roundtrip(self):
        frozen = {
            'governance/plan.json': b'{"epoch":1}',
            'verify/run_work.py': b'print(1)\n',
            'verify/fixtures/control.json': b'{}\n',
            'workspace/cells/W_a/design.json': b'{"a":1}\n',
        }
        runtime_files = oracle_sandbox._oracle_runtime_files(frozen)
        self.assertEqual(set(runtime_files), {'verify/run_work.py'})

        cand_ok = dict(frozen, **{'workspace/cells/W_a/design.json': b'{"a":2}\n'})
        self.assertEqual(
            oracle_sandbox.verify_write_scope(frozen, cand_ok, ['workspace/cells/W_a/design.json']),
            ['workspace/cells/W_a/design.json'],
        )
        cand_bad = dict(frozen, **{'verify/run_work.py': b'print(2)\n'})
        with self.assertRaisesRegex(ValueError, 'change outside write_scope'):
            oracle_sandbox.verify_write_scope(frozen, cand_bad, ['workspace/cells/W_a/design.json'])

        with TemporaryDirectory(prefix='prism-sbx-split-') as td:
            scratch = Path(td) / 'scratch'
            scratch.mkdir()
            oracle_sandbox.populate_readonly_sandbox(
                scratch, frozen, {'workspace/cells/W_a/design.json': b'{"a":2}\n'},
            )
            self.assertFalse((scratch / 'verify/fixtures/control.json').exists())
            self.assertEqual((scratch / 'workspace/cells/W_a/design.json').read_bytes(), b'{"a":2}\n')
            py_mode = stat.S_IMODE((scratch / 'verify/run_work.py').stat().st_mode)
            data_mode = stat.S_IMODE((scratch / 'governance/plan.json').stat().st_mode)
            self.assertEqual(py_mode, 0o500)
            self.assertEqual(data_mode, 0o400)
            with self.assertRaisesRegex(ValueError, 'unsafe relative path'):
                oracle_sandbox._write_tree(scratch, {'../escape.txt': b'x'})

            # Budget ledger roundtrip & symlink rejection.
            chip_root = Path(td) / 'chip'
            chip_root.mkdir()
            _git(chip_root, 'init', '-q', '-b', 'main')
            ledger = Path(td) / 'budget.json'
            state = {
                'spent_cpu_ms': 2500, 'attempts_used': 2, 'attempts_by_work': {'W_a': 2},
                'spent_usd_cents': 45, 'spent_tokens': 1000,
            }
            oracle_sandbox._write_budget_accounting(chip_root, ledger, epoch=1, state=state, prior_epochs={})
            loaded, epochs = oracle_sandbox._load_budget_accounting(chip_root, ledger, epoch=1)
            self.assertEqual(loaded['spent_cpu_ms'], 2500)
            self.assertEqual(loaded['attempts_by_work'], {'W_a': 2})
            self.assertIn('1', epochs)

            sym_ledger = Path(td) / 'sym_budget.json'
            os.symlink(ledger, sym_ledger)
            with self.assertRaisesRegex(ValueError, 'must not be a symlink'):
                oracle_sandbox._resolve_budget_paths(chip_root, budget_ledger=sym_ledger)

        # Conservative fail-closed merge priority: UNVERIFIED > STOP > WARN > OK.
        ok = {'status': 'OK', 'hard_stop': False, 'usage_verified': True, 'warnings': [], 'violations': [], 'tag': 'p'}
        warn = {'status': 'WARN', 'hard_stop': False, 'usage_verified': True, 'warnings': ['w1'], 'violations': []}
        stop = {'status': 'STOP', 'hard_stop': True, 'usage_verified': True, 'warnings': [], 'violations': ['v1']}
        unv = {'status': 'UNVERIFIED', 'hard_stop': True, 'usage_verified': False, 'warnings': [], 'violations': ['u1']}
        self.assertEqual(oracle_sandbox._merge_budget_statuses(ok, warn)['status'], 'WARN')
        self.assertEqual(oracle_sandbox._merge_budget_statuses(warn, stop)['status'], 'STOP')
        merged_unv = oracle_sandbox._merge_budget_statuses(ok, unv)
        self.assertEqual(merged_unv['status'], 'UNVERIFIED')
        self.assertEqual(merged_unv['tag'], 'p')


class OracleReceiptsUnitTests(unittest.TestCase):
    def test_receipt_bundle_roundtrip_and_p1_03_restoration_paths(self):
        plan = {
            'schema': 'prism.development-plan/v1',
            'epoch': 1,
            'dag': {'work_nodes': ['W_a'], 'integration_nodes': ['I_top']},
            'atomic_gates': {
                'W_a': {
                    'recipe': 'generic-l3/v1',
                    'testbench': 'verify/run_work.py',
                    'oracle_cmd': 'verify/run_work.py',
                    'corners': ['tt'],
                    'required_checks': ['drc'],
                    'budget_axes': ['area_um2'],
                },
            },
            'integration_gate': {
                'node': 'I_top',
                'recipe': 'generic-top/v1',
                'oracle_cmd': 'verify/run_integ.py',
                'corners': ['tt'],
                'required_checks': ['drc'],
            },
            'subagent_tasks': {
                'W_a': {'write_scope': ['workspace/cells/W_a/design.json'], 'max_attempts': 3},
            },
        }
        budget = {'epoch': 1, 'total': {'area_um2': 30000}, 'allocations': {'W_a': {'area_um2': 20000}}}
        work_meas = {
            'schema': 'prism.work-measurement/v1', 'work': 'W_a', 'recipe': 'generic-l3/v1',
            'corners': ['tt'], 'checks': {'drc': 'Pass'}, 'metrics': {'gain_db': 40},
            'budget_usage': {'area_um2': 12000}, 'artifacts': {'raw_sha256': 'b' * 64},
        }
        integ_meas = {
            'schema': 'prism.integration-measurement/v1', 'node': 'I_top', 'recipe': 'generic-top/v1',
            'corners': ['tt'], 'checks': {'drc': 'Pass'}, 'metrics': {'top_margin_mv': 100},
            'artifacts': {'raw_sha256': 'c' * 64},
        }
        w_rec = build_work_receipt(
            epoch=1, work_id='W_a', oracle_tree_sha256='1' * 64, design_sha256='2' * 64,
            recorded_inputs={'design': '2' * 64}, measurement=work_meas, plan=plan, budget_doc=budget,
        )
        i_rec = build_integration_receipt(
            epoch=1, node_id='I_top', oracle_tree_sha256='1' * 64,
            recorded_inputs={'W_a': w_rec['receipt_sha256']}, measurement=integ_meas, plan=plan,
        )

        with TemporaryDirectory(prefix='prism-rec-split-') as td:
            root = Path(td) / 'chip'
            root.mkdir()
            _git(root, 'init', '-q', '-b', 'main')
            bundle_path = Path(td) / 'receipts.json'
            oracle_receipts.write_receipt_bundle(
                root, bundle_path, epoch=1, oracle_tree_sha256='1' * 64,
                active_receipts={'W_a': w_rec}, active_integration_receipts={'I_top': i_rec},
                work_results={'W_a': {'archived_artifacts': {'owner': 'W_a', 'files': {}, 'file_count': 0, 'total_bytes': 0}}},
                integration_results={},
            )
            r_w, r_i, r_art = oracle_receipts.load_receipt_bundle(root, bundle_path)
            self.assertEqual(r_w['W_a']['receipt_sha256'], w_rec['receipt_sha256'])
            self.assertEqual(r_i['I_top']['receipt_sha256'], i_rec['receipt_sha256'])
            self.assertIn('W_a', r_art)

            bad_bundle = Path(td) / 'bad.json'
            bad_bundle.write_text(json.dumps({'schema': 'wrong/v0'}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'unsupported Work receipts bundle schema'):
                oracle_receipts.load_receipt_bundle(root, bad_bundle)

            # P1-03 Work restoration reuses valid receipt without invoking execute_work.
            work_results: dict = {}
            failed_works: dict = {}
            reused = {'W_a'}
            executed_calls: list[str] = []
            exec_w, reused_w = oracle_receipts.restore_reused_works(
                work_ids=['W_a'], reused_set=reused, work_results=work_results,
                active_receipts=dict(r_w), failed_works=failed_works,
                receipt_archived_artifacts=r_art, initial_dag={'nodes': {'W_a': {'inputs': {}}}},
                plan=plan, budget=budget, oracle_sha='1' * 64, design_digests={'W_a': '2' * 64},
                admit_work=lambda _w: True,
                execute_work=lambda w: executed_calls.append(w) or {},
                mark_budget_stopped=lambda _w: None,
            )
            self.assertEqual(executed_calls, [])
            self.assertEqual(exec_w, [])
            self.assertEqual(reused_w, ['W_a'])
            self.assertTrue(work_results['W_a']['reused'])
            self.assertEqual(work_results['W_a']['receipt_sha256'], w_rec['receipt_sha256'])

            # P1-03 Integration restoration reuses valid I_top receipt without invoking execute_integration.
            ig_dag = {'nodes': {'I_top': {'unlocked': True, 'status': 'Valid', 'inputs': {'W_a': w_rec['receipt_sha256']}}}}
            ig_res, out_dag = oracle_receipts.resolve_integration_gate(
                plan=plan, final_dag=ig_dag, oracle_sha='1' * 64,
                active_integration_receipts=dict(r_i), receipt_archived_artifacts={},
                admit_integration=lambda _n: True,
                execute_integration=lambda _n: self.fail('should not re-execute valid integration receipt'),
                mark_budget_stopped=lambda _n: None,
                reevaluate_dag=lambda _f: ig_dag,
            )
            self.assertTrue(ig_res['I_top']['reused'])
            self.assertEqual(ig_res['I_top']['receipt_sha256'], i_rec['receipt_sha256'])
            self.assertIs(out_dag, ig_dag)


class OracleSplitEndToEndHashInvarianceTests(unittest.TestCase):
    def test_frontier_wave_and_resumed_runs_preserve_identical_receipt_and_manifest_hashes(self):
        with TemporaryDirectory(prefix='prism-e2e-split-') as td:
            root = Path(td) / 'chip'
            frozen = _make_two_work_chip_repo(root)

            # L1 oracle parity.
            l1 = oracle_runner.run_l1_oracle(root, frozen)
            self.assertEqual(l1['oracle_tree_sha256'], oracle_sandbox.run_l1_oracle(root, frozen)['oracle_tree_sha256'])

            # Single Work + trial ledger + artifacts.
            tl_path = Path(td) / 'trials.jsonl'
            w_art = Path(td) / 'work_art'
            w_res = oracle_runner.run_work_oracle(
                root, frozen, frozen, 'W_a',
                allow_unfrozen_dry_run=True, trial_ledger=tl_path, artifacts_out=w_art,
            )
            self.assertEqual(w_res['gate']['result'], 'Pass')
            self.assertIn('loop_advice', w_res)
            self.assertIn('archived_artifacts', w_res)
            self.assertEqual(w_res['archived_artifacts']['file_count'], 1)
            self.assertEqual(w_res['compute_budget_status']['usage']['attempts_used'], 1)

            # DAG frontier run vs wave run vs resumed Early-Cutoff run.
            rec_frontier = Path(td) / 'receipts_frontier.json'
            art_frontier = Path(td) / 'art_frontier'
            rep_f = oracle_runner.run_chip_dag(
                root, frozen, frozen,
                allow_unfrozen_dry_run=True, scheduler='frontier',
                receipts_out=rec_frontier, artifacts_out=art_frontier,
            )
            rec_wave = Path(td) / 'receipts_wave.json'
            art_wave = Path(td) / 'art_wave'
            rep_w = oracle_runner.run_chip_dag(
                root, frozen, frozen,
                allow_unfrozen_dry_run=True, scheduler='wave',
                receipts_out=rec_wave, artifacts_out=art_wave,
            )
            rec_resume = Path(td) / 'receipts_resume.json'
            art_resume = Path(td) / 'art_resume'
            rep_r = oracle_runner.run_chip_dag(
                root, frozen, frozen,
                allow_unfrozen_dry_run=True, scheduler='frontier',
                receipts_in=rec_frontier, receipts_out=rec_resume, artifacts_out=art_resume,
            )

            # Receipt hashes and artifact manifest hashes must be bit-for-bit identical across all 3 runs!
            b_f = json.loads(rec_frontier.read_text(encoding='utf-8'))
            b_w = json.loads(rec_wave.read_text(encoding='utf-8'))
            b_r = json.loads(rec_resume.read_text(encoding='utf-8'))
            self.assertEqual(b_f['schema'], RECEIPT_BUNDLE_SCHEMA)
            self.assertEqual(b_f, b_w)
            self.assertEqual(b_f, b_r)

            self.assertEqual(rep_f['artifact_manifest_sha256'], rep_w['artifact_manifest_sha256'])
            self.assertEqual(rep_f['artifact_manifest_sha256'], rep_r['artifact_manifest_sha256'])
            self.assertEqual(rep_f['executed_works'], ['W_a', 'W_b'])
            self.assertEqual(rep_r['executed_works'], [])
            self.assertEqual(rep_r['reused_works'], ['W_a', 'W_b'])
            self.assertTrue(rep_r['work_results']['W_a']['reused'])
            self.assertTrue(rep_r['integration_results']['I_top']['reused'])


if __name__ == '__main__':
    unittest.main()
