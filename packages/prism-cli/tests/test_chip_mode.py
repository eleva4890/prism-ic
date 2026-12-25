"""End-to-end tests for `prism.json` SSOT, generic `chip` mode, and Pre-HG1 fail-closed checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from prism_core.canonical import canonical
from prism_fixtures import commit, git
from prism_runtime.doctor import doctor
from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
from prism_runtime.scaffold import (
    CALLER,
    CHIP_REPOSITORY,
    CHIP_WORKFLOW,
    PRISM_CONFIG,
    PROJECT,
    SETTINGS,
    WRAPPERS,
    initialize,
    project_config,
    sync,
)

PIN = 'b4' * 20
CROSS_MODELS = {
    'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
    'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
    'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
}
AVAILABLE = ({v.rsplit(':', 1)[0] for v in CROSS_MODELS.values()}, {'prismPreHg1Ralplan', 'prismRefineBlock'})


class ChipModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='prism-chip-mode-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'

    def test_chip_init_sync_doctor_and_ralplan_evidence(self):
        res = initialize(self.root, 'chip', PIN, CROSS_MODELS)
        self.assertEqual(res['mode'], 'chip')
        self.assertTrue((self.root / PRISM_CONFIG).is_file())
        self.assertFalse((self.root / PROJECT).exists())

        cfg = project_config(self.root)
        self.assertEqual(cfg['mode'], 'chip')
        self.assertEqual(cfg['models'], CROSS_MODELS)

        # sync generates modelAliases and all 5 wrappers including pre-hg1.js
        settings = json.loads((self.root / SETTINGS).read_text(encoding='utf-8'))
        self.assertEqual(settings['modelAliases'], CROSS_MODELS)
        self.assertIn('pre-hg1', WRAPPERS)
        for key, fn in WRAPPERS.items():
            self.assertEqual(
                (self.root / f'workflows/{key}.js').read_text(encoding='utf-8'),
                f'return await {fn}(args);\n',
            )
        caller = (self.root / CALLER).read_text(encoding='utf-8')
        self.assertIn(f'{CHIP_REPOSITORY}/{CHIP_WORKFLOW}@{PIN}', caller)
        self.assertTrue(sync(self.root, check=True)['ok'])

        # Commit and run doctor + ralplan-evidence E2E
        base = commit(self.root, 'chore: bootstrap generic chip')
        with patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            diag = doctor(self.root, expected_ci=PIN, mode='chip')
        by_name = {c['name']: c['status'] for c in diag['checks']}
        self.assertEqual(by_name['chip'], 'PASS')
        self.assertEqual(by_name['vendors'], 'PASS')

        ev = run_ralplan_evidence_pass(self.root, base)
        self.assertEqual(ev['status'], 'EVIDENCE_READY')
        self.assertTrue(ev['walking_skeleton_evidence']['l1_passed'])
        self.assertTrue(ev['walking_skeleton_evidence']['dag_dry_run_passed'])
        self.assertTrue(ev['walking_skeleton_evidence']['write_scope_tamper_rejected'])

    def test_prism_json_ssot_and_legacy_conflict_fails_closed(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        # Identical duplicate is accepted (transitional safety)
        legacy = self.root / PROJECT
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes((self.root / PRISM_CONFIG).read_bytes())
        self.assertEqual(project_config(self.root)['models'], CROSS_MODELS)

        # Differing duplicate MUST fail closed
        diverged = dict(json.loads(legacy.read_text(encoding='utf-8')))
        diverged['ci_sha'] = 'c5' * 20
        legacy.write_bytes(canonical(diverged) + b'\n')
        with self.assertRaisesRegex(ValueError, 'conflict|differ|mismatch'):
            project_config(self.root)

    def test_legacy_project_json_fallback_still_works(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        legacy = self.root / PROJECT
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes((self.root / PRISM_CONFIG).read_bytes())
        (self.root / PRISM_CONFIG).unlink()
        self.assertEqual(project_config(self.root)['mode'], 'chip')

    def test_generated_work_oracle_fails_closed_when_checks_missing(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        analog_path = self.root / 'workspace/cells/W_analog/design.json'
        analog = json.loads(analog_path.read_text(encoding='utf-8'))
        del analog['drc_clean']
        analog_path.write_text(json.dumps(analog), encoding='utf-8')
        env = dict(os.environ, PRISM_WORK_ID='W_analog')
        proc = subprocess.run(
            [sys.executable, 'verify/run_work.py'],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('drc_clean', proc.stderr)
        self.assertEqual(git(self.root, 'rev-list', '--all'), '')

    def test_snapshot_hash_changes_when_feasibility_input_changes(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        base1 = commit(self.root, 'baseline')
        ev1 = run_ralplan_evidence_pass(self.root, base1)

        analog_path = self.root / 'workspace/cells/W_analog/design.json'
        analog = json.loads(analog_path.read_text(encoding='utf-8'))
        analog['area_um2'] = int(analog['area_um2']) + 1900
        analog_path.write_text(json.dumps(analog), encoding='utf-8')
        base2 = commit(self.root, 'update analog area estimate')
        ev2 = run_ralplan_evidence_pass(self.root, base2)

        self.assertNotEqual(ev1['snapshot_sha256'], ev2['snapshot_sha256'])
        self.assertNotEqual(
            ev1['feasibility_evidence']['report_sha256'],
            ev2['feasibility_evidence']['report_sha256'],
        )

    def test_compile_graph_reports_budget_overcommit_warning(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        budget_path = self.root / 'governance/budget.yaml'
        text = budget_path.read_text(encoding='utf-8').replace('area_um2: 60000', 'area_um2: 30000')
        budget_path.write_text(text, encoding='utf-8')
        from prism_core.dag import compile_dag
        from prism_core.graph_compiler import compile_execution_graph
        from prism_runtime.documents import parse_dag, parse_json, parse_quantities
        nodes = compile_dag(parse_dag((self.root / 'governance/dag.yaml').read_bytes()))
        plan = parse_json((self.root / 'governance/plan.json').read_bytes())
        budget = parse_quantities(budget_path.read_bytes())
        compiled = compile_execution_graph(nodes, plan, budget)
        self.assertTrue(any('area_um2' in w for w in compiled['budget_warnings']))


if __name__ == '__main__':
    unittest.main()
