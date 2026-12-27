"""Regression and acceptance tests for BLE Field Proposal Phase 5A (E-1 worker timeouts & G-1 headless ralplan)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from prism_runtime.ralplan_headless import (
    EXIT_BLOCKED_OR_REJECTED,
    EXIT_CONSENSUS,
    EXIT_INTERNAL_ERROR,
    EXIT_TIMEOUT_OR_STALL,
    classify_ralplan_exit_code,
    collect_ralplan_artifacts,
    inspect_ralplan_status,
    run_ralplan_headless,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


class Phase5AE1StaticChecks(unittest.TestCase):
    def test_e1_isolation_and_worker_use_configurable_timeout_and_timeout_error(self) -> None:
        iso = (REPO_ROOT / 'packages/pi-extension/isolation.mjs').read_text(encoding='utf-8')
        self.assertIn('PRISM_WORKER_TIMEOUT_MS', iso)
        self.assertNotIn('setTimeout(() => process.exit(124), 720000)', iso)

        wrk = (REPO_ROOT / 'packages/pi-extension/functions/worker.ts').read_text(encoding='utf-8')
        self.assertIn("err.name = 'TimeoutError'", wrk)
        self.assertIn('childExitCode === 124', wrk)
        self.assertNotIn('reject(invalid()), 720000', wrk)


class Phase5AG1HeadlessRalplanTests(unittest.TestCase):
    def test_exit_code_classification(self) -> None:
        self.assertEqual(classify_ralplan_exit_code({'status': 'READY_FOR_HG1_DOSSIER'}), EXIT_CONSENSUS)
        self.assertEqual(classify_ralplan_exit_code({'status': 'REVISE_REQUIRED'}), EXIT_BLOCKED_OR_REJECTED)
        self.assertEqual(classify_ralplan_exit_code({'status': 'CRITIC_REJECTED'}), EXIT_BLOCKED_OR_REJECTED)
        self.assertEqual(classify_ralplan_exit_code({'status': 'STEP_TIMEOUT_ESCALATION'}), EXIT_TIMEOUT_OR_STALL)
        self.assertEqual(classify_ralplan_exit_code({'status': 'TOTAL_TIME_EXCEEDED'}), EXIT_TIMEOUT_OR_STALL)
        self.assertEqual(classify_ralplan_exit_code({'status': 'INTERNAL_ERROR'}), EXIT_INTERNAL_ERROR)
        self.assertEqual(classify_ralplan_exit_code(None), EXIT_INTERNAL_ERROR)

    def test_headless_run_passes_64_relaxations_via_file_and_returns_nonzero_on_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            chip_root = base / 'chip'
            chip_root.mkdir()
            subprocess.check_call(['git', 'init', '-q', '-b', 'main'], cwd=chip_root)
            out_dir = base / 'run-out'
            args_file = base / 'args.json'
            relaxations = [
                {'file': 'verify/run_work.py', 'target': f'LIM_{i}', 'reason': f'approved #{i}'}
                for i in range(64)
            ]
            args_file.write_text(json.dumps({
                'step_sec': 1200,
                'approved_relaxations': relaxations,
            }), encoding='utf-8')

            # Simulate a runner that exits 0 at OS level (like Pi) while reporting STEP_TIMEOUT_ESCALATION
            stub_script = (
                'import json, os; from pathlib import Path; '
                'args = json.loads(Path(os.environ["PRISM_RALPLAN_ARGS_FILE"]).read_text()); '
                'assert len(args["approved_relaxations"]) == 64; '
                'out = Path(os.environ["PRISM_RALPLAN_OUT_DIR"]); '
                '(out / "report.json").write_text(json.dumps({"status": "STEP_TIMEOUT_ESCALATION", "iterations_used": 2}))'
            )
            code, summary = run_ralplan_headless(
                chip_root,
                args_file,
                out_dir,
                runner_cmd=[sys.executable, '-c', stub_script],
            )
            self.assertEqual(code, EXIT_TIMEOUT_OR_STALL)
            self.assertEqual(summary['status'], 'STEP_TIMEOUT_ESCALATION')

            st = inspect_ralplan_status(out_dir)
            self.assertEqual(st['exit_code'], EXIT_TIMEOUT_OR_STALL)
            self.assertEqual(st['status'], 'STEP_TIMEOUT_ESCALATION')

    def test_collect_normalizes_hashed_artifacts_to_canonical_names(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / 'run'
            ev_dir = run_dir / 'evidence'
            ev_dir.mkdir(parents=True)
            (ev_dir / 'deadbeef1.json').write_text(json.dumps({
                'options': [{'option_id': 'A'}], 'adr': {'decision': 'A'}, 'pre_mortem': [],
            }), encoding='utf-8')
            (ev_dir / 'deadbeef2.json').write_text(json.dumps({
                'steelman_summary': 'ok', 'work_convergence_ok': True, 'verdict': 'PASS',
            }), encoding='utf-8')
            (ev_dir / 'deadbeef3.json').write_text(json.dumps({
                'p0_loopholes': [], 'macro_guards_verified': True, 'verdict': 'APPROVE',
            }), encoding='utf-8')
            (ev_dir / 'deadbeef4.json').write_text(json.dumps({
                'schema': 'prism.ralplan-evidence/v1', 'status': 'EVIDENCE_READY',
            }), encoding='utf-8')

            out_dir = Path(td) / 'collected'
            res = collect_ralplan_artifacts(run_dir, out_dir)
            for fname in ('blueprint.json', 'challenger.json', 'critic.json', 'evidence.json'):
                self.assertIn(fname, res['collected'])
                self.assertTrue((out_dir / fname).is_file())


if __name__ == '__main__':
    unittest.main()
