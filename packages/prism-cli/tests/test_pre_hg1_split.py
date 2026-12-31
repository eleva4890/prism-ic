"""W4-F1b: the Pre-HG1 split keeps every result, every public name and an acyclic module graph.

The original e5db920f baseline was updated for the Rev.5.3 intent and attempt-only records,
and controls_* cache-key digests were updated in Rev.6 BF-2 to isolate caches by Epoch/repo/contract.
"""
import ast
import copy
import importlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core import pre_hg1
from prism_core.canonical import digest
from prism_runtime import pre_hg1_runner
from tests.test_architecture import _core_import_graph, _modules_in_cycles
from tests.test_oracle_tree_scc import _runtime_import_edges, _runtime_modules, _tarjan_scc
from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent

PACKAGE = Path(__file__).parents[1]
CORE = ('pre_hg1', 'pre_hg1_feasibility', 'pre_hg1_ralplan')
RUNTIME = ('pre_hg1_runner', 'pre_hg1_controls', 'pre_hg1_bundle')
SPLIT = [f'prism_core/{name}.py' for name in CORE] + [f'prism_runtime/{name}.py' for name in RUNTIME]

PINNED = {
    'evidence_ready': '86ba2c57506651ba03fdaacbe57797d8f0fc670a4c96c78c54b489e60ca5f11c',
    'gate_ready': 'bb6cd82a195905f7addd443e782c0f591b4e881f477c0a0b5504f2e91aed5ad1',
    'gate_blocked': 'b88e84dca7d822d0f80bc5e747e78c9914a5a26fecb65c773487e4f67bb1150f',
    'manifest': '186b39d4c42376544afe8d375e292c6f4b6d610eb74c1dce7367fa577d5df5f1',
    'visuals': 'ed56017256dddef989202ef24615a60800a585e9f340d0565b7711c44c25316c',
    'controls_cold': 'e0b4909cc6a642411f1596dbebefe3b0fae5b17cfbe7d0d9b83004607f0cdc2f',
    'controls_cached': '0a2b4dc6da8779d3bda5ccc03ddfa9fd956a7315d48878fe6588c52e33ad4604',
    'controls_failed': '5829ee1963667d6353743e79b8db4e9824a6d413f2927069c11066f54642bdfa',
    'contract_invalid': 'e3f08cf9a9dfed06530142dcf97bfbae4be940fcee27b53ae88c7e74bff359a3',
    'infeasible': '60f536533ced43f55c75f4f1065849b5cc1a8cbaa34e13481c3c56847130b287',
}


def _complexity(function: ast.AST) -> int:
    """McCabe complexity. Nested functions count toward the outer one."""
    total = 1
    for node in ast.walk(function):
        if isinstance(node, (ast.If, ast.For, ast.While, ast.IfExp, ast.ExceptHandler, ast.Assert)):
            total += 1
        elif isinstance(node, ast.BoolOp):
            total += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            total += 1 + len(node.ifs)
    return total


def _commit(root: Path, files: dict[str, str]) -> str:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8')
    git = ['git', '-c', 'user.name=PRISM Test', '-c', 'user.email=test@example.invalid']
    subprocess.run([*git, 'add', '.'], cwd=root, check=True)
    subprocess.run([*git, 'commit', '-q', '-m', 'edit'], cwd=root, check=True)
    return subprocess.run([*git, 'rev-parse', 'HEAD'], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


# A Work oracle that reports the checks which the design file asks for.
_WORK_ORACLE = '''import hashlib, json, os
from pathlib import Path
wid = os.environ["PRISM_WORK_ID"]
gate = json.loads(Path("governance/plan.json").read_text())["atomic_gates"][wid]
raw = Path(f"workspace/cells/{wid}/design.json").read_bytes()
fails = json.loads(raw).get("fails", [])
assert not Path("verify/fixtures").exists()
print(json.dumps({
    "schema": "prism.work-measurement/v1", "work": wid, "recipe": gate["recipe"], "corners": gate["corners"],
    "checks": {c: "Fail" if c in fails else "Pass" for c in gate["required_checks"]},
    "metrics": {"n": len(fails)}, "budget_usage": {"area_um2": 100, "idd_ua": 1},
    "artifacts": {"dut_netlist": hashlib.sha256(raw).hexdigest()},
}))
'''


def _fixtures(*, digital_bad: dict[str, list[str]] | None = None) -> dict[str, str]:
    """Whole-Work fixtures for W_analog, per-check fixtures for W_digital."""
    base = 'verify/fixtures'
    files = {
        'verify/run_work.py': _WORK_ORACLE,
        f'{base}/W_analog/good/design.json': '{"fails": [], "area_um2": 1}',
        f'{base}/W_analog/bad/design.json': '{"fails": ["headroom"]}',
        f'{base}/W_analog/expected-fail.json': '{"expected_fail_checks": ["headroom"]}',
    }
    # The good fixture of `drc` already fails `lvs`, so its bad fixture does not newly break `lvs`.
    for check, good, bad in (('functional', [], ['functional']), ('drc', ['lvs'], ['drc', 'lvs']), ('lvs', [], ['lvs'])):
        fixture = f'{base}/W_digital/checks/{check}'
        files[f'{fixture}/good/design.json'] = json.dumps({'fails': good, 'idd_ua': 1})
        files[f'{fixture}/bad/design.json'] = json.dumps({'fails': (digital_bad or {}).get(check, bad)})
    return files


def _evidence(root: Path, sha: str, **options) -> dict:
    with TemporaryDirectory(prefix='prism-split-progress-', dir='/tmp') as td:
        payload = pre_hg1_runner.run_ralplan_evidence_pass(root, sha, progress_out=Path(td) / 'progress.json', **options)
    return {k: v for k, v in payload.items() if k not in ('commit_sha', 'cpu_observations')}


def results() -> dict[str, dict]:
    """Every pinned document. Uses only names that existed before the split."""
    out: dict[str, dict] = {}
    with TemporaryDirectory(prefix='prism-split-', dir='/tmp') as td:
        chip = Path(td) / 'chip'
        sha = _init_chip_repo(chip)
        ready = pre_hg1_runner.run_ralplan_evidence_pass(chip, sha)
        out['evidence_ready'] = {k: v for k, v in ready.items() if k not in ('commit_sha', 'cpu_observations')}
        intent = _sample_intent(1)
        ralplan = _build_ralplan_from_evidence(intent, ready)
        gate_inputs = {
            'intent_spec': intent,
            'plan': json.loads((chip / 'governance/plan.json').read_text()),
            'budget': pre_hg1_runner.parse_quantities((chip / 'governance/budget.yaml').read_bytes()),
            'contract': json.loads((chip / 'governance/contract.json').read_text()),
            'expected_snapshot_sha256': ready['snapshot_sha256'],
        }
        out['gate_ready'] = pre_hg1.evaluate_pre_hg1_gate(ralplan=ralplan, **gate_inputs)

        blocked = copy.deepcopy(ralplan)
        last = blocked['iterations'][-1]
        last['walking_skeleton_evidence'].update(
            l1_blockers=['x'], failed_works=['W_analog'], write_scope_tamper_rejected=False, check_mode='fast',
            negative_only_works={'W_digital': 'not built yet'},
        )
        last['planner_blueprint'].update(plot_plan=[], pre_mortem=last['planner_blueprint']['pre_mortem'][:1])
        last['challenger_review']['verdict'] = 'REVISE'
        last['critic_review'].update(verdict='REJECT', model='google-ai-ultra/gemini-4-carbon:high')
        guards = {'promoted_assertions': [{'id': 'G1', 'scope': 'Top', 'assertion': 'a'}]}
        gate_inputs['budget']['reserve_policy'] = {'min_reserve_permille': 100, 'rationale': 'fixed tile'}
        gate_inputs['expected_snapshot_sha256'] = 'd' * 64
        out['gate_blocked'] = pre_hg1.evaluate_pre_hg1_gate(
            ralplan=blocked, prior_guards=guards, models={'prism-architect': 'google/gemini-4', 'prism-builder': 'x'}, **gate_inputs,
        )

        bundle = pre_hg1_runner.compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=ralplan, revision=sha)
        out['manifest'] = {k: v for k, v in bundle['manifest'].items() if k not in ('commit_sha', 'cpu_observations')}
        # PDR uses coverage instead of inferring electrical connections from a work DAG.
        assert set(bundle['visuals']) == {'hg1_coverage.svg', 'hg1_budget_breakdown.svg', 'hg1_dag_topology.svg'}
        out['visuals'] = bundle['visuals']

        cache = {'cache_dir': Path(td) / 'cache', 'use_cache': True}
        sha = _commit(chip, _fixtures())
        out['controls_cold'] = _evidence(chip, sha, **cache)
        out['controls_cached'] = _evidence(chip, sha, **cache)
        sha = _commit(chip, _fixtures(digital_bad={'drc': ['drc', 'functional'], 'lvs': []}))
        out['controls_failed'] = _evidence(chip, sha, check_mode='fast')
        sha = _commit(chip, {'governance/contract.json': '{"limit": 1.5}'})
        out['contract_invalid'] = _evidence(chip, sha)

        infeasible = Path(td) / 'infeasible'
        out['infeasible'] = _evidence(infeasible, _init_chip_repo(infeasible, headroom_uv=100))
    return out


class PreHg1SplitTests(unittest.TestCase):
    maxDiff = None

    def test_results_match_the_unsplit_modules(self):
        actual = results()
        self.assertEqual(actual['evidence_ready']['status'], 'EVIDENCE_READY')
        self.assertEqual(actual['infeasible']['status'], 'ESCALATED_INFEASIBLE')
        self.assertEqual(actual['controls_cold']['status'], 'EVIDENCE_READY')
        # H-5 (RC1-06): With 2 Works, 1 hits cache and 1 is deterministically spot-checked uncached
        self.assertEqual(len(actual['controls_cached']['walking_skeleton_evidence']['cache_hits']), 1)
        self.assertTrue(bool(actual['controls_cached']['oracle_controls'].get('spot_checked_work')))
        self.assertEqual(actual['controls_failed']['walking_skeleton_evidence']['failed_works'], ['W_digital'])
        self.assertEqual(actual['contract_invalid']['blocked_reasons'][0]['code'], 'CONTRACT_JSON_INVALID')
        self.assertTrue(actual['gate_ready']['freeze_allowed'])
        self.assertFalse(actual['gate_blocked']['freeze_allowed'])
        self.assertIs(actual['manifest']['can_promote'], False)
        self.assertEqual({name: digest(doc) for name, doc in actual.items()}, PINNED)

    def test_facades_reexport_the_same_objects(self):
        moved = {
            'prism_core.pre_hg1_feasibility': (
                pre_hg1, ('DEFAULT_MIN_RESERVE_PERMILLE', 'FEASIBILITY_SCHEMA', 'FEASIBILITY_VERDICTS',
                          'resolve_reserve_policy', 'validate_feasibility_study')),
            'prism_core.pre_hg1_ralplan': (
                pre_hg1, ('MITIGATION_REF_KINDS', 'PRE_MORTEM_CATEGORIES', 'RALPLAN_SCHEMA', 'RALPLAN_STATUSES',
                          '_validate_planner_blueprint', 'validate_ralplan_record', 'verify_pre_mortem_binding')),
            'prism_runtime.pre_hg1_controls': (
                pre_hg1_runner, ('probe_l1_oracle_controls', 'probe_work_oracle_controls', 'probe_write_scope_tamper_lock')),
            'prism_runtime.pre_hg1_bundle': (
                pre_hg1_runner, ('HG1_MANIFEST_SCHEMA', 'build_pre_hg1_blocked_reasons', 'compile_hg1_pdr_bundle',
                                 'compute_pre_hg1_snapshot_sha256')),
        }
        for module, (facade, names) in moved.items():
            for name in names:
                with self.subTest(module=module, name=name):
                    self.assertIs(getattr(facade, name), getattr(importlib.import_module(module), name))
        for facade, expected in ((pre_hg1, 45), (pre_hg1_runner, 15)):
            self.assertEqual(len(set(facade.__all__)), expected)
            for name in facade.__all__:
                self.assertTrue(hasattr(facade, name), name)
        # Existing callers reach these parsers through the runner.
        for name in ('compile_execution_graph', 'parse_dag', 'parse_json', 'parse_quantities'):
            self.assertTrue(callable(getattr(pre_hg1_runner, name)), name)

    def test_modules_stay_small(self):
        # Thresholds were intentionally raised from Wave 4's 650 lines / 60 McCabe to 1000 / 100 after
        # Phase 1-7 BLE field additions (integration controls, connectivity, assumptions, spot-check, Pre-HG1 CPU budget).
        for name in SPLIT:
            source = (PACKAGE / name).read_text(encoding='utf-8')
            with self.subTest(module=name):
                self.assertLessEqual(len(source.splitlines()), 1000)
                for node in ast.walk(ast.parse(source)):
                    if isinstance(node, ast.FunctionDef):
                        self.assertLessEqual(_complexity(node), 100, node.name)

    def test_dependencies_point_one_way(self):
        core = _core_import_graph()
        self.assertIn('pre_hg1_feasibility', core['pre_hg1_ralplan'])
        self.assertFalse(core['pre_hg1_feasibility'] & {'pre_hg1', 'pre_hg1_ralplan'})
        self.assertNotIn('pre_hg1', core['pre_hg1_ralplan'])
        self.assertFalse(_modules_in_cycles(core) & set(CORE))

        modules = _runtime_modules()
        edges = _runtime_import_edges(modules)
        for component in _tarjan_scc(sorted(modules), edges):
            if len(component) > 1:
                self.assertFalse(set(component) & set(RUNTIME), component)
        targets = {(edge['from'], edge['to']) for edge in edges}
        self.assertIn(('pre_hg1_runner', 'pre_hg1_controls'), targets)
        self.assertIn(('pre_hg1_runner', 'pre_hg1_bundle'), targets)
        self.assertFalse({
            (a, b) for a, b in targets if a in ('pre_hg1_controls', 'pre_hg1_bundle') and b in RUNTIME
        })


if __name__ == '__main__':
    unittest.main()
