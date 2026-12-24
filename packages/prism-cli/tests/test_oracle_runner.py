"""Adversarial & integration tests for the isolated frozen-commit Oracle runner."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical
from prism_runtime.cli import main
from prism_runtime.oracle_runner import oracle_tree_digest, run_l1_oracle, run_work_oracle


L1_SCRIPT = """import json, os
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

WORK_SCRIPT = """import json, os
from pathlib import Path
work = os.environ["PRISM_WORK_ID"]
design = json.loads(Path(f"workspace/cells/{work}/design.json").read_text())
area = int(design["area_um2"])
idd = int(design["idd_ua"])
print(json.dumps({
    "schema": "prism.work-measurement/v1",
    "work": work,
    "recipe": "generic-l3/v1",
    "corners": ["tt", "ss", "ff"],
    "checks": {"headroom": "Pass", "drc": "Pass", "lvs": "Pass"},
    "metrics": {"gain_db": int(design.get("gain_db", 42))},
    "budget_usage": {"area_um2": area, "idd_ua": idd},
    "artifacts": {"raw_sha256": "b" * 64},
}))
"""


def _git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def _commit(root, msg):
    _git(root, 'add', '-A')
    _git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)
    return _git(root, 'rev-parse', 'HEAD')


def _make_chip_repo(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-q', '-b', 'main')
    (root / 'governance').mkdir()
    (root / 'verify').mkdir()
    (root / 'workspace/cells/W_analog').mkdir(parents=True)

    (root / 'governance/dag.yaml').write_text(
        'schema: prism.dag/v1\nnodes:\n'
        '  - {id: C_if, kind: Contract, ports: [spec]}\n'
        '  - {id: C_budget, kind: Contract, ports: [W_analog, total]}\n'
        '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
        '  - {id: W_analog, kind: Work, level: L3, ports: [budget, out], write_scope: [workspace/cells/W_analog/design.json]}\n'
        '  - {id: I_top, kind: Integration, ports: [status]}\n'
        'edges:\n'
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_analog}\n'
        '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}\n'
        '  - {kind: bind, from: W_analog, port: out, to: I_top}\n',
        encoding='utf-8',
    )
    (root / 'governance/budget.yaml').write_text(
        'epoch: 1\n'
        'total: {area_um2: 30000, idd_ua: 40}\n'
        'allocations:\n'
        '  W_analog: {area_um2: 20000, idd_ua: 30}\n',
        encoding='utf-8',
    )
    plan = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': ['W_analog'], 'integration_nodes': ['I_top']},
        'atomic_gates': {
            'W_analog': {
                'recipe': 'generic-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss', 'ff'],
                'required_checks': ['headroom', 'drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            },
        },
        'subagent_tasks': {
            'W_analog': {
                'write_scope': ['workspace/cells/W_analog/design.json'],
                'architect': 'Design analog block',
                'builder': 'Edit W_analog design.json only',
                'reviewer': 'Audit W_analog',
                'max_attempts': 3,
                'escalation': 'human_review',
            },
        },
        'compute_budget': {
            'hard_cap_usd_cents': 1000, 'max_tokens': 2000000, 'max_cpu_minutes': 60,
            'reserve_pct': 15, 'warn_pct': 80, 'stop_pct': 100,
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }
    (root / 'governance/plan.json').write_bytes(canonical(plan))
    (root / 'verify/run_l1.py').write_text(L1_SCRIPT, encoding='utf-8')
    (root / 'verify/run_work.py').write_text(WORK_SCRIPT, encoding='utf-8')
    (root / 'workspace/cells/W_analog/design.json').write_text(
        json.dumps({'area_um2': 18000, 'idd_ua': 25, 'gain_db': 44}),
        encoding='utf-8',
    )
    return _commit(root, 'hg1 frozen baseline')


class OracleRunnerTests(unittest.TestCase):
    def test_l1_and_work_oracle_pass_and_budget_fail_closed(self):
        with TemporaryDirectory(prefix='prism-oracle-test-') as td:
            root = Path(td) / 'chip'
            frozen = _make_chip_repo(root)

            l1 = run_l1_oracle(root, frozen)
            self.assertEqual(l1['measurement']['metrics']['margin_uv'], 5000)
            oracle_sha = l1['oracle_tree_sha256']

            # Valid Builder change strictly inside write_scope -> Pass.
            (root / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 19000, 'idd_ua': 28, 'gain_db': 46}),
                encoding='utf-8',
            )
            cand_pass = _commit(root, 'builder: valid sizing')
            # Without HG1 Freeze (--repo-id) or explicit dry-run, Work execution is blocked fail-closed.
            with self.assertRaisesRegex(ValueError, 'HG1 Freeze required'):
                run_work_oracle(root, frozen, cand_pass, 'W_analog', expected_oracle_sha256=oracle_sha)

            res = run_work_oracle(root, frozen, cand_pass, 'W_analog',
                                  allow_unfrozen_dry_run=True, expected_oracle_sha256=oracle_sha)
            self.assertEqual(res['gate']['result'], 'Pass')
            self.assertIs(res['freeze_verified'], False)
            self.assertIs(res['work_released'], False)
            self.assertEqual(res['gate']['margins'], {'area_um2': 1000, 'idd_ua': 2})
            self.assertEqual(res['changed_files'], ['workspace/cells/W_analog/design.json'])

            # Over-budget Builder change -> Fail with exact reason.
            (root / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 25000, 'idd_ua': 28}),
                encoding='utf-8',
            )
            cand_over = _commit(root, 'builder: over area budget')
            res_over = run_work_oracle(root, frozen, cand_over, 'W_analog',
                                       allow_unfrozen_dry_run=True, expected_oracle_sha256=oracle_sha)
            self.assertEqual(res_over['gate']['result'], 'Fail')
            self.assertIn('budget_exceeded:area_um2', res_over['gate']['reasons'])

    def test_tampering_with_verify_or_governance_is_blocked_fail_closed(self):
        with TemporaryDirectory(prefix='prism-oracle-adv-') as td:
            root = Path(td) / 'chip'
            frozen = _make_chip_repo(root)

            # Adversarial Builder tries to tamper with verify/run_work.py.
            (root / 'verify/run_work.py').write_text('print("{}")\n', encoding='utf-8')
            tampered_oracle = _commit(root, 'builder: tamper oracle')
            with self.assertRaisesRegex(ValueError, 'change outside write_scope: verify/run_work.py'):
                run_work_oracle(root, frozen, tampered_oracle, 'W_analog', allow_unfrozen_dry_run=True)

            # Reset and try tampering with governance/budget.yaml.
            _git(root, 'reset', '--hard', frozen)
            (root / 'governance/budget.yaml').write_text(
                'epoch: 1\ntotal: {area_um2: 999999, idd_ua: 999}\n'
                'allocations:\n  W_analog: {area_um2: 999999, idd_ua: 999}\n',
                encoding='utf-8',
            )
            tampered_gov = _commit(root, 'builder: tamper budget')
            with self.assertRaisesRegex(ValueError, 'change outside write_scope: governance/budget.yaml'):
                run_work_oracle(root, frozen, tampered_gov, 'W_analog', allow_unfrozen_dry_run=True)

            # Wrong expected_oracle_sha256 is rejected.
            _git(root, 'reset', '--hard', frozen)
            with self.assertRaisesRegex(ValueError, 'oracle tree hash mismatch'):
                run_work_oracle(root, frozen, frozen, 'W_analog',
                                allow_unfrozen_dry_run=True, expected_oracle_sha256='f' * 64)
            self.assertEqual(len(oracle_tree_digest({'verify/a.py': b'x'})), 64)

    def test_cli_oracle_l1_and_oracle_work_commands(self):
        with TemporaryDirectory(prefix='prism-oracle-cli-') as td:
            root = Path(td) / 'chip'
            frozen = _make_chip_repo(root)

            buf = StringIO()
            with redirect_stdout(buf):
                rc = main(['oracle-l1', '--root', str(root), '--json'])
            self.assertEqual(rc, 0)
            l1 = json.loads(buf.getvalue())
            self.assertIs(l1['can_promote'], False)
            sha = l1['oracle_tree_sha256']

            # Without --repo-id or --dry-run-unfrozen, CLI oracle-work fails closed (exit 2).
            buf_block = StringIO()
            with redirect_stdout(buf_block):
                rc_block = main(['oracle-work', '--root', str(root), '--frozen', frozen,
                                 '--work', 'W_analog', '--oracle-sha256', sha, '--json'])
            self.assertEqual(rc_block, 2)
            self.assertEqual(json.loads(buf_block.getvalue())['result'], 'Blocked')

            # Explicit --dry-run-unfrozen succeeds for diagnostics with work_released=False.
            buf2 = StringIO()
            with redirect_stdout(buf2):
                rc2 = main(['oracle-work', '--root', str(root), '--frozen', frozen,
                            '--work', 'W_analog', '--dry-run-unfrozen', '--oracle-sha256', sha, '--json'])
            self.assertEqual(rc2, 0)
            work_res = json.loads(buf2.getvalue())
            self.assertEqual(work_res['gate']['result'], 'Pass')
            self.assertIs(work_res['work_released'], False)
            self.assertIs(work_res['can_promote'], False)

            # Dashboard progress rejects contradictory unapproved HG1 + frozen/Work Pass fail-closed.
            from prism_runtime.dashboard_view import project
            bad_progress = {
                'schema': 'prism.chip-progress/v1', 'domain': 'undine', 'can_promote': False,
                'can_tapeout': False, 'project': 'test', 'profile': 'test/v1', 'commit_sha': frozen,
                'work_nodes': ['W_analog'], 'states': {'hg1': 'ready_for_checkpoint', 'freeze': 'frozen'},
            }
            with self.assertRaises(ValueError):
                project('undine', bad_progress)
            bad_unfrozen_work = {
                'schema': 'prism.chip-progress/v1', 'domain': 'undine', 'can_promote': False,
                'can_tapeout': False, 'project': 'test', 'profile': 'test/v1', 'commit_sha': frozen,
                'work_nodes': ['W_analog'], 'states': {'hg1': 'ready_for_checkpoint', 'freeze': 'unfrozen'},
                'work': {'W_analog': 'Pass'},
            }
            with self.assertRaises(ValueError):
                project('undine', bad_unfrozen_work)
