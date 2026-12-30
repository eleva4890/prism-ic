"""Tests for generic chip Merkle DAG evaluation, parallel waves, Meso Level-1 transfers, and PR CI."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import yaml

from prism_core.canonical import canonical
from prism_core.chip_dag import (
    build_integration_receipt,
    build_work_receipt,
    evaluate_chip_dag,
    parallel_work_waves,
    propose_chip_meso_transfer,
)
from prism_core.dag import compile_dag
from prism_runtime.cli import main
from prism_runtime.documents import parse_dag
from prism_runtime.oracle_runner import run_chip_dag, run_chip_pr_ci
from prism_runtime.scaffold import initialize


class TemplateDistributionTests(unittest.TestCase):
    repo = 'eleva4890/prism-chip-template-public'
    repo_id = '1509984911'
    pin = 'a4' * 20

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cli = Path(__file__).resolve().parents[1]
        workflow = self.cli.parents[1] / '.github/workflows/prism-chip-gate.yml'
        steps = yaml.safe_load(workflow.read_text())['jobs']['chip-gate']['steps']
        self.steps = {s['id']: s for s in steps if 'id' in s}
        self.out = self.root / 'output'
        self.env = dict(os.environ, GITHUB_REPOSITORY=self.repo, GITHUB_REPOSITORY_ID=self.repo_id,
                        HEAD_REPO=self.repo, GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/2/merge',
                        GITHUB_OUTPUT=str(self.out), GITHUB_WORKSPACE=str(self.root), RUNNER_TEMP=str(self.root),
                        ENGINE_REPOSITORY='eleva4890/prism-ic', ENGINE_REF=self.pin, WORKFLOW_SHA=self.pin)
        (self.root / 'prism-env').symlink_to(sys.prefix, target_is_directory=True)

    def run_step(self, name, **env):
        self.out.write_text('')
        return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', self.steps[name]['run']],
                              cwd=self.cli, env={**self.env, **env}, capture_output=True, text=True)

    def test_only_official_repository_uses_template_check(self):
        self.assertEqual(self.steps['template']['if'], "steps.scope.outputs.template == 'true'")
        self.assertEqual(self.steps['verify']['if'], "steps.scope.outputs.template != 'true'")
        for name, repo_id, expected in [
            (self.repo, self.repo_id, True), (self.repo, '42', False), (self.repo, '', False),
            ('other/prism-chip-template-public', self.repo_id, False), ('eleva4890/chip', '42', False),
        ]:
            with self.subTest(name=name, repo_id=repo_id):
                proc = self.run_step('scope', GITHUB_REPOSITORY=name, GITHUB_REPOSITORY_ID=repo_id, HEAD_REPO=name)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual('template=true' in self.out.read_text().splitlines(), expected)
        for env in [{'HEAD_REPO': 'other/fork'}, {'WORKFLOW_SHA': ''}, {'ENGINE_REF': 'b' * 40},
                    {'ENGINE_REPOSITORY': 'other/engine'}]:
            self.assertNotEqual(self.run_step('scope', **env).returncode, 0)
            self.assertEqual(self.out.read_text(), '')

    def prepare_merge(self, change=None, folder=None, *, missing=None, base_plan=None):
        chip = (folder or self.root) / 'chip'
        initialize(chip, 'chip', self.pin, {
            'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
            'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-6:high',
        })
        if base_plan is not None:
            (chip / 'governance/plan.json').write_bytes(base_plan)
        if missing:
            (chip / missing).unlink()
        self.env['BASE_SHA'] = _commit(chip, 'template')
        _git(chip, 'branch', '-m', 'main')
        _git(chip, 'checkout', '-q', '-b', 'update')
        (chip / 'README.md').write_text('distribution update')
        if change:
            change(chip)
        self.env['HEAD_SHA'] = _commit(chip, 'candidate')
        _git(chip, 'checkout', '-q', 'main')
        _git(chip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-q', 'update', '-m', 'merge')
        self.env['MERGE_SHA'] = _git(chip, 'rev-parse', 'HEAD')
        return chip

    def test_template_sync_does_not_issue_an_oracle_result(self):
        chip = self.prepare_merge()
        proc = self.run_step('template')
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.out.read_text(), '')
        self.assertEqual(_git(chip, 'status', '--porcelain'), '')
        mismatch = self.run_step('template', WORKFLOW_SHA='b' * 40)
        self.assertEqual(mismatch.returncode, 2)
        self.assertIn('CI pin differs from external expectation', mismatch.stderr)
        self.assertNotEqual(self.run_step('template', BASE_SHA=self.env['HEAD_SHA']).returncode, 0)
        # The very same unconfigured merge is still blocked on the chip path.
        proc = self.run_step('verify')
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn('unfilled_pdk_declaration', proc.stdout)
        self.assertEqual(self.out.read_text(), '')

    def test_unconnected_eda_still_fails_with_configured_pdk(self):
        from test_chip_mode import _install_stub_sky130_toolchain

        self.prepare_merge(lambda chip: _install_stub_sky130_toolchain(chip, self.root))
        proc = self.run_step('verify', PRISM_TOOLS_BASE=str(self.root / 'tools'), PRISM_PDK_BASE=str(self.root / 'pdk'))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn('unconnected_eda_oracle', proc.stdout)
        self.assertEqual(self.out.read_text(), 'phase=pre_hg1_l1\nresult=Fail\n')

    def test_only_reviewed_template_cpu_removal_is_a_distribution_change(self):
        # Replay the published starter bytes, not the independent CLI scaffold.
        current = (self.cli / 'tests/fixtures/rev53-template-plan.json').read_bytes()
        previous = dict(json.loads(current), compute_budget=dict(
            hg2_cpu_minutes=27, max_cpu_minutes=180, reserve_pct=15, stop_pct=85, warn_pct=70))
        original = (json.dumps(previous, sort_keys=True, indent=2) + '\n').encode()
        for case in ('migration', 'other-base', 'other-target', 'extra-file', 'mode-change'):
            with self.subTest(case=case), TemporaryDirectory(dir=self.root) as folder:
                self.env['GITHUB_WORKSPACE'] = folder
                def migrate(chip):
                    plan = chip / 'governance/plan.json'
                    plan.write_bytes(current + (b' ' if case == 'other-target' else b''))
                    if case == 'extra-file':
                        (chip / 'verify/extra.py').write_text('pass\n')
                    if case == 'mode-change':
                        plan.chmod(0o755)

                source = original + (b' ' if case == 'other-base' else b'')
                self.prepare_merge(migrate, Path(folder), base_plan=source)
                proc = self.run_step('template')
                if case == 'migration':
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                else:
                    self.assertNotEqual(proc.returncode, 0, case)
                    self.assertIn('Starter inputs changed', proc.stdout)
                self.assertEqual(self.out.read_text(), '')

    def test_rejects_modified_starter_inputs(self):
        for key in ('verify/run_l1.py', 'governance/plan.json', 'governance/toolchain.json',
                    'workspace/cells/W_analog/design.json'):
            with self.subTest(key=key), TemporaryDirectory(dir=self.root) as folder:
                self.env['GITHUB_WORKSPACE'] = folder
                self.prepare_merge(lambda chip: (chip / key).write_text('changed'), Path(folder))
                proc = self.run_step('template')
                self.assertEqual(proc.returncode, 1)
                self.assertIn('Starter inputs changed', proc.stdout)

    def test_rejects_missing_starter_even_if_unchanged(self):
        self.prepare_merge(missing='verify/run_l1.py')
        proc = self.run_step('template')
        self.assertEqual(proc.returncode, 1)
        self.assertIn('Missing starter input: verify/run_l1.py', proc.stderr)

    def test_rejects_unsynced_wrapper(self):
        self.prepare_merge(lambda chip: (chip / 'workflows/pre-hg1.js').write_text('changed'))
        proc = self.run_step('template')
        self.assertEqual(proc.returncode, 1)
        self.assertIn('changed: workflows/pre-hg1.js', proc.stdout)

    def test_rejects_non_independent_reviewer(self):
        def same_vendor(chip):
            path = chip / 'prism.json'
            config = json.loads(path.read_text())
            config['models']['prism-reviewer'] = config['models']['prism-architect']
            path.write_bytes(canonical(config))
        self.prepare_merge(same_vendor)
        proc = self.run_step('template')
        self.assertEqual(proc.returncode, 2)
        self.assertIn('expected a known independent reviewer vendor', proc.stderr)


class ChipWorkflowOutput(unittest.TestCase):
    def test_actual_verify_step(self):
        workflow = Path(__file__).resolve().parents[3] / ".github/workflows/prism-chip-gate.yml"
        steps = yaml.safe_load(workflow.read_text())["jobs"]["chip-gate"]["steps"]
        script = next(step["run"] for step in steps if step.get("id") == "verify")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            python = root / "prism-env/bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            (root / "prism_runtime.py").write_text(
                "import os, sys\nprint(open('payload').read())\nsys.exit(int(os.environ['STATUS']))\n"
            )
            for payload, status, expected in [
                ('{"phase":"pre_hg1_l1","result":"Pass"}', 0, "phase=pre_hg1_l1\nresult=Pass\n"),
                ('{"phase":"post_hg1_work_dag","result":"Pass"}', 0, "phase=post_hg1_work_dag\nresult=Pass\n"),
                ('{"phase":"pre_hg1_l1","result":"Fail","l1":{"measurement":{"blockers":["LVS"]}}}', 1,
                 "phase=pre_hg1_l1\nresult=Fail\n"),
                ('{"phase":"post_hg1_work_dag","result":"Fail","stop_reasons":["budget_stopped"]}', 2,
                 "phase=post_hg1_work_dag\nresult=Fail\n"),
                ('{"error":"timeout"}', 2, ""),
                ('{"phase":"WORK","result":"FAIL"}', 7, ""),
                ("{", 2, ""), ("", 124, ""),
                (json.dumps({"phase": "pre_hg1_l1", "result": "Pass\nother=Pass"}), 0, ""),
                (json.dumps({"phase": "post_hg1_work_dag", "result": "Pass", "data": "x" * 160000}), 0, "phase=post_hg1_work_dag\nresult=Pass\n"),
                ("{", 0, ""), ("{}", 0, ""),
            ]:
                output = root / "out"
                output.write_text("")
                (root / "payload").write_text(payload)
                env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=str(output), STATUS=str(status))
                proc = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], env=env, cwd=root, capture_output=True)
                self.assertEqual(output.read_text(), expected, proc.stderr)
                if status:
                    self.assertIn(f'Oracle exit {status}'.encode(), proc.stderr)
                if status == 1:
                    self.assertIn(b'LVS', proc.stdout)
                if 'budget_stopped' in payload:
                    self.assertIn(b'budget_stopped', proc.stdout)
                if 'timeout' in payload:
                    self.assertIn(b'timeout', proc.stdout)
                if expected or status:
                    self.assertEqual(proc.returncode, status)
                else:
                    self.assertNotEqual(proc.returncode, 0)


L1_SCRIPT = """import json
print(json.dumps({
    "schema": "prism.l1-measurement/v1",
    "recipe": "generic-l1/v1",
    "corners": ["tt"],
    "metrics": {"headroom_mv": 150},
    "blockers": [],
    "raw_sha256": "a" * 64,
    "visuals": [],
}))
"""

WORK_SCRIPT = """import json, os
from pathlib import Path
work = os.environ["PRISM_WORK_ID"]
design = json.loads(Path(f"workspace/cells/{work}/design.json").read_text())
out = {
    "schema": "prism.work-measurement/v1",
    "work": work,
    "recipe": "generic-l3/v1",
    "corners": ["tt", "ss", "ff"],
    "checks": {"drc": design.get("drc", "Pass"), "lvs": "Pass"},
    "metrics": {"gain_db": int(design.get("gain_db", 45))},
    "budget_usage": {"area_um2": int(design["area_um2"]), "idd_ua": int(design["idd_ua"])},
    "artifacts": {"raw_sha256": "b" * 64},
}
if "published_ports" in design:
    out["published_ports"] = design["published_ports"]
print(json.dumps(out))
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def _commit(root: Path, msg: str) -> str:
    _git(root, 'add', '-A')
    _git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)
    return _git(root, 'rev-parse', 'HEAD')


INTEGRATION_SCRIPT = """import json
print(json.dumps({
    "schema": "prism.integration-measurement/v1",
    "node": "I_top",
    "recipe": "generic-top/v1",
    "corners": ["tt"],
    "checks": {"top_lvs": "Pass"},
    "metrics": {"top_area_um2": 60000},
    "artifacts": {"final_gds": "c" * 64, "extracted_netlist": "d" * 64},
}))
"""


def _build_multi_work_chip(root: Path, *, with_integration_gate: bool = True) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-q', '-b', 'main')
    (root / 'governance').mkdir()
    (root / 'verify').mkdir()
    for wid in ('W_analog', 'W_digital', 'W_io', 'W_top_analog'):
        (root / f'workspace/cells/{wid}').mkdir(parents=True)

    (root / 'prism.json').write_text(
        json.dumps({
            'schema': 'prism.project/v1',
            'mode': 'undine',
            'ci_sha': '1' * 40,
            'models': {
                'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
                'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
                'prism-reviewer': 'anthropic/claude-opus-4-6:high',
            },
        }),
        encoding='utf-8',
    )
    (root / 'governance/dag.yaml').write_text(
        'schema: prism.dag/v1\nnodes:\n'
        '  - {id: C_if, kind: Contract, ports: [spec]}\n'
        '  - {id: C_budget, kind: Contract, ports: [W_analog, W_digital, W_io, W_top_analog, total]}\n'
        '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
        '  - {id: W_analog, kind: Work, level: L3, ports: [budget, analog_out],'
        ' write_scope: [workspace/cells/W_analog/design.json]}\n'
        '  - {id: W_digital, kind: Work, level: L3, ports: [budget, dig_out],'
        ' write_scope: [workspace/cells/W_digital/design.json]}\n'
        '  - {id: W_io, kind: Work, level: L3, ports: [budget, io_out],'
        ' write_scope: [workspace/cells/W_io/design.json]}\n'
        '  - {id: W_top_analog, kind: Work, level: L3, ports: [budget, top_a_out],'
        ' write_scope: [workspace/cells/W_top_analog/design.json]}\n'
        '  - {id: A_budget_check, kind: Check, ports: []}\n'
        '  - {id: I_top, kind: Integration, ports: [status]}\n'
        'edges:\n'
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_digital}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_io}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_top_analog}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_analog}\n'
        '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_digital}\n'
        '  - {kind: bind, from: C_budget, port: W_digital, to: W_digital}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_io}\n'
        '  - {kind: bind, from: C_budget, port: W_io, to: W_io}\n'
        '  - {kind: bind, from: C_budget, port: W_top_analog, to: W_top_analog}\n'
        '  - {kind: bind, from: W_analog, port: analog_out, to: W_top_analog}\n'
        '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
        '  - {kind: bind, from: W_analog, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_digital, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_io, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_top_analog, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_top_analog, port: top_a_out, to: I_top}\n'
        '  - {kind: bind, from: W_digital, port: dig_out, to: I_top}\n'
        '  - {kind: bind, from: W_io, port: io_out, to: I_top}\n'
        '  - {kind: unlock, from: A_budget_check, requires: Pass, to: I_top}\n',
        encoding='utf-8',
    )
    (root / 'governance/budget.yaml').write_text(
        'epoch: 1\n'
        'total: {area_um2: 75000, idd_ua: 75}\n'
        'reserve: {area_um2: 5000, idd_ua: 5}\n'
        'allocations:\n'
        '  W_analog: {area_um2: 20000, idd_ua: 25}\n'
        '  W_digital: {area_um2: 25000, idd_ua: 20}\n'
        '  W_io: {area_um2: 15000, idd_ua: 15}\n'
        '  W_top_analog: {area_um2: 10000, idd_ua: 10}\n'
        'estimates:\n'
        '  W_analog: {area_um2: 18000, idd_ua: 20}\n'
        '  W_digital: {area_um2: 12000, idd_ua: 10}\n'
        '  W_io: {area_um2: 10000, idd_ua: 8}\n'
        '  W_top_analog: {area_um2: 8000, idd_ua: 6}\n'
        'eco:\n'
        '  allowed_pairs:\n'
        '    - [W_analog, W_digital]\n'
        '  max_transfers_per_pair: 2\n'
        'eco_history: []\n',
        encoding='utf-8',
    )
    works = ('W_analog', 'W_digital', 'W_io', 'W_top_analog')
    plan = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': list(works), 'integration_nodes': ['I_top']},
        'atomic_gates': {
            w: {
                'recipe': 'generic-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss', 'ff'],
                'required_checks': ['drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            }
            for w in works
        },
        'subagent_tasks': {
            w: {
                'write_scope': [f'workspace/cells/{w}/design.json'],
                'architect': 'Plan',
                'builder': f'Edit {w} only',
                'reviewer': 'Audit',
                'max_attempts': 3,
                'escalation': 'level1_eco_or_human_review',
            }
            for w in works
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }
    if with_integration_gate:
        plan['integration_gate'] = {
            'node': 'I_top',
            'recipe': 'generic-top/v1',
            'oracle_cmd': 'verify/run_integration.py',
            'corners': ['tt'],
            'required_checks': ['top_lvs'],
        }
        (root / 'verify/run_integration.py').write_text(INTEGRATION_SCRIPT, encoding='utf-8')
    (root / 'governance/plan.json').write_bytes(canonical(plan))
    (root / 'verify/run_l1.py').write_text(L1_SCRIPT, encoding='utf-8')
    (root / 'verify/run_work.py').write_text(WORK_SCRIPT, encoding='utf-8')

    (root / 'workspace/cells/W_analog/design.json').write_text(
        json.dumps({'area_um2': 18000, 'idd_ua': 20, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
        encoding='utf-8',
    )
    (root / 'workspace/cells/W_digital/design.json').write_text(
        json.dumps({'area_um2': 11000, 'idd_ua': 9}), encoding='utf-8',
    )
    (root / 'workspace/cells/W_io/design.json').write_text(
        json.dumps({'area_um2': 10000, 'idd_ua': 8}), encoding='utf-8',
    )
    (root / 'workspace/cells/W_top_analog/design.json').write_text(
        json.dumps({'area_um2': 8000, 'idd_ua': 6}), encoding='utf-8',
    )
    return _commit(root, 'hg1-freeze')


class GenericChipDagAndMesoTests(unittest.TestCase):
    def test_parallel_waves_merkle_early_cutoff_and_selective_stale(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            frozen = _build_multi_work_chip(chip)
            nodes = compile_dag(parse_dag((chip / 'governance/dag.yaml').read_bytes()))
            self.assertEqual(
                parallel_work_waves(nodes),
                [['W_analog', 'W_digital', 'W_io'], ['W_top_analog']],
            )

            # Unfrozen status-only check keeps all Works locked behind G1_walking_skeleton
            locked_rep = run_chip_dag(chip, frozen, frozen, status_only=True)
            self.assertFalse(locked_rep['dag_status']['nodes']['W_analog']['unlocked'])
            self.assertIn('G1_walking_skeleton', locked_rep['dag_status']['nodes']['W_analog']['locked_by'])

            # Wave execution runs all 4 Works across 2 parallel waves and unlocks I_top via A_budget_check
            rec_file = base / 'receipts.json'
            ledger_file = base / 'trials.jsonl'
            r1 = run_chip_dag(
                chip, frozen, frozen, allow_unfrozen_dry_run=True,
                receipts_out=rec_file, trial_ledger=ledger_file, max_workers=3,
            )
            self.assertEqual(r1['executed_works'], ['W_analog', 'W_digital', 'W_io', 'W_top_analog'])
            self.assertEqual(r1['reused_works'], [])
            self.assertEqual(r1['dag_status']['nodes']['A_budget_check']['verdict'], 'Pass')
            self.assertTrue(r1['dag_status']['nodes']['I_top']['unlocked'])

            # Re-run on identical snapshot reuses 100% of Valid receipts (0 oracle executions)
            r2 = run_chip_dag(
                chip, frozen, frozen, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=rec_file,
            )
            self.assertEqual(r2['executed_works'], [])
            self.assertEqual(r2['reused_works'], ['W_analog', 'W_digital', 'W_io', 'W_top_analog'])

            # Internal tuning of W_analog keeping published_ports.analog_out identical:
            # W_top_analog mounts W_analog via overlay_write_scope, so D2 Option A binds W_analog.@design
            # and re-executes W_top_analog (guaranteeing fresh == resumed == CI), while independent
            # sibling Works W_digital and W_io remain 100% reused!
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 17500, 'idd_ua': 19, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                encoding='utf-8',
            )
            c_internal = _commit(chip, 'analog-internal-tune')
            r3 = run_chip_dag(
                chip, frozen, c_internal, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=rec_file,
            )
            self.assertEqual(r3['executed_works'], ['W_analog', 'W_top_analog'])
            self.assertEqual(sorted(r3['reused_works']), ['W_digital', 'W_io'])

            # Changing published_ports.analog_out also re-verifies W_analog and W_top_analog while preserving W_digital and W_io!
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 17500, 'idd_ua': 19, 'published_ports': {'analog_out': {'vref_mv': 1210}}}),
                encoding='utf-8',
            )
            c_port_change = _commit(chip, 'analog-port-change')
            r4 = run_chip_dag(
                chip, frozen, c_port_change, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=rec_file,
            )
            self.assertEqual(r4['executed_works'], ['W_analog', 'W_top_analog'])
            self.assertEqual(sorted(r4['reused_works']), ['W_digital', 'W_io'])

    def test_generic_meso_level1_transfer_reserve_protection_and_level_escalation(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            frozen = _build_multi_work_chip(chip)
            rec_file = base / 'receipts.json'
            run_chip_dag(chip, frozen, frozen, allow_unfrozen_dry_run=True, receipts_out=rec_file)

            # W_analog exceeds its 20,000 um^2 allocation (24,000 um^2); W_digital has 14,000 um^2 measured slack!
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 24000, 'idd_ua': 22, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                encoding='utf-8',
            )
            c_over = _commit(chip, 'analog-over-budget')
            rep = run_chip_dag(chip, frozen, c_over, allow_unfrozen_dry_run=True, receipts_in=rec_file)
            self.assertIn('W_analog', rep['failed_works'])
            self.assertEqual(len(rep['meso_proposals']), 1)
            prop = rep['meso_proposals'][0]
            self.assertEqual(prop['level'], 1)
            self.assertEqual(prop['route'], 'within_frozen_limits')
            self.assertFalse(prop['requires_hg1'])
            self.assertEqual(prop['pair'], ['W_digital', 'W_analog'])
            self.assertEqual(prop['invalidated_works'], ['W_analog', 'W_digital'])
            self.assertIn('W_io', prop['preserved_valid_works'])
            self.assertGreater(prop['net_regret_reduction_points'], 0)

            # Unauthorized donor W_io -> Level 2 escalation (requires_hg1=True)
            nodes = compile_dag(parse_dag((chip / 'governance/dag.yaml').read_bytes()))
            budget_doc = json.loads(json.dumps(prop['candidate_budget']))
            plan = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            l2_prop = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=budget_doc,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_io',
                demand_usage={'area_um2': 26000, 'idd_ua': 22, '__donor_measured_area_um2__': 10000,
                              '__donor_measured_idd_ua__': 8},
            )
            self.assertEqual(l2_prop['level'], 2)
            self.assertTrue(l2_prop['requires_hg1'])

            # Demand exceeding total chip cap after reserve (71,000 + 5,000 reserve > 75,000 total) -> Level 3
            l3_prop = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=budget_doc,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_digital',
                demand_usage={'area_um2': 71000, 'idd_ua': 22},
            )
            self.assertEqual(l3_prop['level'], 3)
            self.assertEqual(l3_prop['route'], 'system_review')

            # BUG-02 regression: Unallocated die/padring area (e.g. 640,000 total vs 325,000 allocated, 0 explicit reserve)
            # must NEVER be cannibalized by Meso Level-1 or mask an insufficient donor!
            loose_budget = {
                'epoch': 1,
                'total': {'area_um2': 640000, 'idd_ua': 80},
                'allocations': {
                    'W_analog': {'area_um2': 250000, 'idd_ua': 25},
                    'W_digital': {'area_um2': 50000, 'idd_ua': 20},
                    'W_io': {'area_um2': 15000, 'idd_ua': 15},
                    'W_top_analog': {'area_um2': 10000, 'idd_ua': 10},
                },
                'eco': {'allowed_pairs': [['W_analog', 'W_digital']], 'max_transfers_per_pair': 2},
                'eco_history': [],
            }
            conserved = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=loose_budget,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_digital',
                demand_usage={
                    'area_um2': 270000,
                    'idd_ua': 22,
                    '__donor_measured_area_um2__': 15000,
                    '__donor_measured_idd_ua__': 9,
                },
            )
            self.assertEqual(conserved['level'], 1)
            self.assertEqual(
                sum(v['area_um2'] for v in conserved['candidate_budget']['allocations'].values()),
                325000,
            )
            self.assertEqual(conserved['candidate_budget']['allocations']['W_digital']['area_um2'], 30000)
            self.assertEqual(conserved['invalidated_works'], ['W_analog', 'W_digital'])

            fake_donor = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=loose_budget,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_digital',
                demand_usage={
                    'area_um2': 270000,
                    'idd_ua': 22,
                    '__donor_measured_area_um2__': 44000,  # Only 6,000 slack < 20,000 deficit!
                    '__donor_measured_idd_ua__': 9,
                },
            )
            self.assertEqual(fake_donor['level'], 2)
            self.assertEqual(fake_donor['route'], 'insufficient_slack')
            self.assertTrue(fake_donor['requires_hg1'])

    def test_generic_pr_merge_ci_verifier_and_cli_oracle_dag(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            base_sha = _build_multi_work_chip(chip)

            # 1. Post-HG1 multi-Work PR branch modifying W_analog and W_digital simultaneously
            _git(chip, 'checkout', '-q', '-b', 'pr-work')
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 19000, 'idd_ua': 21, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                encoding='utf-8',
            )
            (chip / 'workspace/cells/W_digital/design.json').write_text(
                json.dumps({'area_um2': 12500, 'idd_ua': 10}), encoding='utf-8',
            )
            head_work = _commit(chip, 'parallel-work-edits')
            _git(chip, 'checkout', '-q', 'main')
            _git(chip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-q', 'pr-work', '-m', 'merge-work')
            merge_work = _git(chip, 'rev-parse', 'HEAD')

            buf = StringIO()
            with redirect_stdout(buf):
                rc = main([
                    'oracle-dag', '--root', str(chip), '--frozen', base_sha,
                    '--candidate', head_work, '--pr-merge', merge_work, '--json',
                ])
            self.assertEqual(rc, 0)
            ci_out = json.loads(buf.getvalue())
            self.assertEqual(ci_out['phase'], 'post_hg1_work_dag')
            self.assertEqual(ci_out['result'], 'Pass')
            self.assertEqual(sorted(ci_out['executed_works']), ['W_analog', 'W_digital', 'W_io', 'W_top_analog'])

            # 2. Pre-HG1 Governance PR modifying governance/contract.json -> runs L1 Walking Skeleton
            _git(chip, 'checkout', '-q', '-b', 'pr-gov', base_sha)
            (chip / 'governance/contract.json').write_text('{"vout_mv": 1200}\n', encoding='utf-8')
            head_gov = _commit(chip, 'gov-edit')
            _git(chip, 'checkout', '-q', '-B', 'merge-gov-test', base_sha)
            _git(chip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-q', 'pr-gov', '-m', 'merge-gov')
            merge_gov = _git(chip, 'rev-parse', 'HEAD')
            gov_rep = run_chip_pr_ci(chip, base_sha, head_gov, merge_gov)
            self.assertEqual(gov_rep['phase'], 'pre_hg1_l1')
            self.assertEqual(gov_rep['result'], 'Pass')

            # 3. Adversarial PR mixing workspace/cells edit with verify/ tampering -> rejected fail-closed!
            _git(chip, 'checkout', '-q', '-b', 'pr-evil', base_sha)
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 999999, 'idd_ua': 999}), encoding='utf-8',
            )
            (chip / 'verify/run_work.py').write_text('# tampered\n' + WORK_SCRIPT, encoding='utf-8')
            head_evil = _commit(chip, 'evil-edit')
            _git(chip, 'checkout', '-q', '-B', 'merge-evil-test', base_sha)
            _git(chip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-q', 'pr-evil', '-m', 'merge-evil')
            merge_evil = _git(chip, 'rev-parse', 'HEAD')
            with self.assertRaisesRegex(ValueError, 'cannot mix governance/verify edits'):
                run_chip_pr_ci(chip, base_sha, head_evil, merge_evil)

    def test_integration_receipt_binds_physical_work_design_and_blocks_published_ports_cutoff(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            _build_multi_work_chip(chip)
            # Attach a top Integration gate whose final GDS hashes W_analog's physical design.
            (chip / 'verify/run_integration.py').write_text(
                'import hashlib, json, os\n'
                'from pathlib import Path\n'
                'raw = Path("workspace/cells/W_analog/design.json").read_bytes()\n'
                'gds = b"GDS-" + raw\n'
                'pex = b"PEX-" + raw\n'
                'art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")\n'
                'if art_dir:\n'
                '    (Path(art_dir) / "final_gds.gds").write_bytes(gds)\n'
                '    (Path(art_dir) / "extracted_netlist.spice").write_bytes(pex)\n'
                'print(json.dumps({\n'
                '    "schema": "prism.integration-measurement/v1",\n'
                '    "node": "I_top",\n'
                '    "recipe": "generic-top/v1",\n'
                '    "corners": ["tt"],\n'
                '    "checks": {"top_drc": "Pass", "top_lvs": "Pass"},\n'
                '    "metrics": {"top_area_um2": 47000},\n'
                '    "artifacts": {\n'
                '        "final_gds": hashlib.sha256(gds).hexdigest(),\n'
                '        "extracted_netlist": hashlib.sha256(pex).hexdigest(),\n'
                '    },\n'
                '}))\n',
                encoding='utf-8',
            )
            plan_doc = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            plan_doc['integration_gate'] = {
                'node': 'I_top',
                'oracle_cmd': 'verify/run_integration.py',
                'recipe': 'generic-top/v1',
                'corners': ['tt'],
                'required_checks': ['top_drc', 'top_lvs'],
            }
            (chip / 'governance/plan.json').write_bytes(canonical(plan_doc))
            frozen = _commit(chip, 'add-integration-gate')

            rec_file = base / 'receipts.json'
            art_dir = base / 'arts'
            r1 = run_chip_dag(
                chip, frozen, frozen, allow_unfrozen_dry_run=True,
                receipts_out=rec_file, artifacts_out=art_dir, max_workers=3,
            )
            self.assertFalse(r1['integration_results']['I_top'].get('reused'))
            gds_a = r1['integration_results']['I_top']['measurement']['artifacts']['final_gds']

            # Identical commit reuses both all Works and I_top.
            r_same = run_chip_dag(
                chip, frozen, frozen, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=base / 'receipts_same.json',
            )
            self.assertEqual(r_same['executed_works'], [])
            self.assertTrue(r_same['integration_results']['I_top'].get('reused'))
            self.assertEqual(r_same['integration_results']['I_top']['measurement']['artifacts']['final_gds'], gds_a)

            # Modify W_analog internally while keeping published_ports.analog_out identical.
            # Both bind-downstream W_top_analog (which mounts W_analog via overlay_write_scope)
            # and I_top (physical Integration) MUST re-execute, while independent siblings
            # W_digital and W_io are reused!
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 17500, 'idd_ua': 19, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                encoding='utf-8',
            )
            cand_b = _commit(chip, 'analog-internal-unchanged-ports')
            r_b = run_chip_dag(
                chip, frozen, cand_b, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=base / 'receipts_b.json', artifacts_out=art_dir,
            )
            self.assertEqual(r_b['executed_works'], ['W_analog', 'W_top_analog'])
            self.assertEqual(sorted(r_b['reused_works']), ['W_digital', 'W_io'])
            self.assertFalse(r_b['integration_results']['I_top'].get('reused'))
            gds_b = r_b['integration_results']['I_top']['measurement']['artifacts']['final_gds']
            self.assertNotEqual(gds_b, gds_a)

            # Direct Core check: mixing Candidate B Work receipts with Candidate A I_top receipt
            # (or a legacy pre-fix I_top receipt missing *.@design keys) MUST mark I_top Stale.
            nodes = compile_dag(parse_dag((chip / 'governance/dag.yaml').read_bytes()))
            budget_doc = json.loads(json.dumps({
                'epoch': 1,
                'total': {'area_um2': 75000, 'idd_ua': 75},
                'reserve': {'area_um2': 5000, 'idd_ua': 5},
                'allocations': {
                    'W_analog': {'area_um2': 20000, 'idd_ua': 25},
                    'W_digital': {'area_um2': 25000, 'idd_ua': 20},
                    'W_io': {'area_um2': 15000, 'idd_ua': 15},
                    'W_top_analog': {'area_um2': 10000, 'idd_ua': 10},
                },
            }))
            bundle_a = json.loads(rec_file.read_text(encoding='utf-8'))
            bundle_b = json.loads((base / 'receipts_b.json').read_text(encoding='utf-8'))
            design_b = {w: bundle_b['receipts'][w]['receipt']['design_sha256'] for w in bundle_b['receipts']}
            # A declared bind must still be enforced on actual Work receipts, independently of AI advice.
            work = 'W_top_analog'
            rec = bundle_b['receipts'][work]['receipt']
            inputs = dict(rec['recorded_inputs'])
            self.assertEqual(inputs.pop('W_analog.@design'), design_b['W_analog'])
            incomplete = build_work_receipt(
                epoch=1, work_id=work, oracle_tree_sha256=bundle_b['oracle_tree_sha256'],
                design_sha256=design_b[work], recorded_inputs=inputs, measurement=rec['measurement'],
                plan=plan_doc, budget_doc=budget_doc,
            )
            stale = evaluate_chip_dag(
                nodes=nodes, plan=plan_doc, budget_doc=budget_doc, contract_digests={}, design_digests=design_b,
                oracle_tree_sha256=bundle_b['oracle_tree_sha256'], skeleton_frozen=True, l1_passed=True,
                work_receipts={**bundle_b['receipts'], work: incomplete},
            )['nodes'][work]
            self.assertEqual(stale['status'], 'Stale')
            self.assertIn('bind_changed:W_analog.@design', stale['reasons'])
            mixed_eval = evaluate_chip_dag(
                nodes=nodes, plan=plan_doc, budget_doc=budget_doc, contract_digests={},
                design_digests=design_b, oracle_tree_sha256=bundle_b['oracle_tree_sha256'],
                skeleton_frozen=True, l1_passed=True,
                work_receipts=bundle_b['receipts'], integration_receipts=bundle_a['integration_receipts'],
            )
            self.assertEqual(mixed_eval['nodes']['I_top']['status'], 'Stale')
            self.assertIn('bind_changed:W_analog.@design', mixed_eval['nodes']['I_top']['reasons'])

            legacy_inputs = {
                k: v for k, v in bundle_b['integration_receipts']['I_top']['receipt']['recorded_inputs'].items()
                if not k.endswith('.@design')
            }
            legacy_i_rec = build_integration_receipt(
                epoch=1, node_id='I_top', oracle_tree_sha256=bundle_b['oracle_tree_sha256'],
                recorded_inputs=legacy_inputs,
                measurement=bundle_b['integration_receipts']['I_top']['receipt']['measurement'],
                plan=plan_doc,
            )
            legacy_eval = evaluate_chip_dag(
                nodes=nodes, plan=plan_doc, budget_doc=budget_doc, contract_digests={},
                design_digests=design_b, oracle_tree_sha256=bundle_b['oracle_tree_sha256'],
                skeleton_frozen=True, l1_passed=True,
                work_receipts=bundle_b['receipts'], integration_receipts={'I_top': legacy_i_rec},
            )
            self.assertEqual(legacy_eval['nodes']['I_top']['status'], 'Stale')
            self.assertIn('bind_changed:W_analog.@design', legacy_eval['nodes']['I_top']['reasons'])

            # Defense in depth: if Candidate B stops on compute budget before I_top runs,
            # Candidate A's stale I_top receipt must be evicted and NOT written into receipts_out.
            stopped_rec = base / 'receipts_stopped.json'
            r_stop = run_chip_dag(
                chip, frozen, cand_b, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=stopped_rec, usage_verified=False,
            )
            self.assertNotIn('I_top', r_stop['integration_results'])
            stopped_bundle = json.loads(stopped_rec.read_text(encoding='utf-8'))
            self.assertNotIn('I_top', stopped_bundle.get('integration_receipts') or {})

            # Partial integration I_sub (not integration_gate.node) only binds its own upstream Works,
            # so editing an unrelated Work preserves I_sub's Valid receipt.
            sub_dag = compile_dag({
                'schema': 'prism.dag/v1',
                'nodes': [
                    {'id': 'C_if', 'kind': 'Contract', 'ports': ['spec']},
                    {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['ok']},
                    {'id': 'W_a', 'kind': 'Work', 'level': 'L3', 'ports': ['out'],
                     'write_scope': ['workspace/cells/W_a/a.json']},
                    {'id': 'W_b', 'kind': 'Work', 'level': 'L3', 'ports': ['out'],
                     'write_scope': ['workspace/cells/W_b/b.json']},
                    {'id': 'I_sub', 'kind': 'Integration', 'ports': ['ok']},
                    {'id': 'I_top', 'kind': 'Integration', 'ports': ['ok']},
                ],
                'edges': [
                    {'kind': 'bind', 'from': 'C_if', 'port': 'spec', 'to': 'G1_walking_skeleton'},
                    {'kind': 'unlock', 'from': 'G1_walking_skeleton', 'requires': 'Frozen', 'to': 'W_a'},
                    {'kind': 'unlock', 'from': 'G1_walking_skeleton', 'requires': 'Frozen', 'to': 'W_b'},
                    {'kind': 'bind', 'from': 'W_a', 'port': 'out', 'to': 'I_sub'},
                    {'kind': 'bind', 'from': 'I_sub', 'port': 'ok', 'to': 'I_top'},
                    {'kind': 'bind', 'from': 'W_b', 'port': 'out', 'to': 'I_top'},
                ],
            })
            sub_plan = {
                'schema': 'prism.development-plan/v1',
                'epoch': 1,
                'dag': {'work_nodes': ['W_a', 'W_b'], 'integration_nodes': ['I_sub', 'I_top']},
                'atomic_gates': {
                    w: {'recipe': 'r', 'testbench': 'verify/run.py', 'oracle_cmd': 'verify/run.py',
                        'corners': ['tt'], 'required_checks': ['drc'], 'budget_axes': ['area_um2']}
                    for w in ('W_a', 'W_b')
                },
                'subagent_tasks': {
                    'W_a': {'write_scope': ['workspace/cells/W_a/a.json'], 'architect': 'a', 'builder': 'b',
                            'reviewer': 'r', 'max_attempts': 2, 'escalation': 'human_hg1'},
                    'W_b': {'write_scope': ['workspace/cells/W_b/b.json'], 'architect': 'a', 'builder': 'b',
                            'reviewer': 'r', 'max_attempts': 2, 'escalation': 'human_hg1'},
                },
                'integration_gate': {
                    'node': 'I_top', 'oracle_cmd': 'verify/run_integration.py',
                    'recipe': 'top/v1', 'corners': ['tt'], 'required_checks': ['top_drc'],
                },
                'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
            }
            sub_budget = {
                'total': {'area_um2': 1000}, 'reserve': {'area_um2': 0},
                'allocations': {'W_a': {'area_um2': 400}, 'W_b': {'area_um2': 400}},
            }
            ora = '1' * 64
            d_a, d_b1, d_b2 = '2' * 64, '3' * 64, '4' * 64
            w_recs = {}
            for wid, dsha in (('W_a', d_a), ('W_b', d_b2)):
                meas = {'schema': 'prism.work-measurement/v1', 'work': wid, 'recipe': 'r', 'corners': ['tt'],
                        'checks': {'drc': 'Pass'}, 'metrics': {}, 'budget_usage': {'area_um2': 100},
                        'artifacts': {}, 'published_ports': {'out': {'v': 1}}}
                w_recs[wid] = build_work_receipt(
                    epoch=1, work_id=wid, oracle_tree_sha256=ora, design_sha256=dsha,
                    recorded_inputs={}, measurement=meas, plan=sub_plan, budget_doc=sub_budget,
                )
            base_eval = evaluate_chip_dag(
                nodes=sub_dag, plan=sub_plan, budget_doc=sub_budget, contract_digests={},
                design_digests={'W_a': d_a, 'W_b': d_b1}, oracle_tree_sha256=ora,
                skeleton_frozen=True, l1_passed=True,
                work_receipts={'W_a': w_recs['W_a']},
            )
            sub_inputs_1 = dict(base_eval['nodes']['I_sub']['inputs'])
            top_inputs_1 = dict(base_eval['nodes']['I_top']['inputs'])
            self.assertIn('W_a.@design', sub_inputs_1)
            self.assertNotIn('W_b.@design', sub_inputs_1)
            self.assertIn('W_a.@design', top_inputs_1)
            self.assertIn('W_b.@design', top_inputs_1)

            re_eval = evaluate_chip_dag(
                nodes=sub_dag, plan=sub_plan, budget_doc=sub_budget, contract_digests={},
                design_digests={'W_a': d_a, 'W_b': d_b2}, oracle_tree_sha256=ora,
                skeleton_frozen=True, l1_passed=True,
                work_receipts=w_recs,
            )
            self.assertEqual(re_eval['nodes']['I_sub']['inputs'], sub_inputs_1)
            self.assertNotEqual(re_eval['nodes']['I_top']['inputs']['W_b.@design'], top_inputs_1['W_b.@design'])

    def test_check_node_enforces_unlock_edges_and_prevents_bypass(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            # Case 1: G1 -> A_gate (Check) -> W_digital (unfrozen status-only keeps W locked)
            chip1 = base / 'chip_gate'
            _build_multi_work_chip(chip1)
            (chip1 / 'governance/dag.yaml').write_text(
                'schema: prism.dag/v1\nnodes:\n'
                '  - {id: C_if, kind: Contract, ports: [spec]}\n'
                '  - {id: C_budget, kind: Contract, ports: [W_analog, W_digital, W_io, W_top_analog, total]}\n'
                '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
                '  - {id: A_gate, kind: Check, ports: [ok]}\n'
                '  - {id: W_analog, kind: Work, level: L3, ports: [budget, analog_out],'
                ' write_scope: [workspace/cells/W_analog/design.json]}\n'
                '  - {id: W_digital, kind: Work, level: L3, ports: [budget, dig_out],'
                ' write_scope: [workspace/cells/W_digital/design.json]}\n'
                '  - {id: W_io, kind: Work, level: L3, ports: [budget, io_out],'
                ' write_scope: [workspace/cells/W_io/design.json]}\n'
                '  - {id: W_top_analog, kind: Work, level: L3, ports: [budget, top_a_out],'
                ' write_scope: [workspace/cells/W_top_analog/design.json]}\n'
                '  - {id: I_top, kind: Integration, ports: [status]}\n'
                'edges:\n'
                '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
                '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: A_gate}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_analog}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_digital}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_io}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_top_analog}\n'
                '  - {kind: bind, from: W_digital, port: dig_out, to: I_top}\n',
                encoding='utf-8',
            )
            head1 = _commit(chip1, 'check-unlock-dag')
            st1 = run_chip_dag(chip1, head1, head1, status_only=True)
            self.assertFalse(st1['dag_status']['nodes']['A_gate']['unlocked'])
            self.assertEqual(st1['dag_status']['nodes']['A_gate']['locked_by'], ['G1_walking_skeleton'])
            self.assertFalse(st1['dag_status']['nodes']['W_digital']['unlocked'])
            self.assertEqual(st1['dag_status']['nodes']['W_digital']['locked_by'], ['A_gate'])
            self.assertEqual(st1['dag_status']['nodes']['W_digital']['next'], 'wait')

            # Case 2: G1 -> I_sub -> A_gate -> W_digital (even with G1 valid/frozen via dry-run,
            # unverified I_sub locks A_gate and blocks W_digital from executing!)
            chip2 = base / 'chip_sub_gate'
            _build_multi_work_chip(chip2)
            (chip2 / 'governance/dag.yaml').write_text(
                'schema: prism.dag/v1\nnodes:\n'
                '  - {id: C_if, kind: Contract, ports: [spec]}\n'
                '  - {id: C_budget, kind: Contract, ports: [W_analog, W_digital, W_io, W_top_analog, total]}\n'
                '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
                '  - {id: I_sub, kind: Integration, ports: [ok]}\n'
                '  - {id: A_gate, kind: Check, ports: [ok]}\n'
                '  - {id: W_analog, kind: Work, level: L3, ports: [budget, analog_out],'
                ' write_scope: [workspace/cells/W_analog/design.json]}\n'
                '  - {id: W_digital, kind: Work, level: L3, ports: [budget, dig_out],'
                ' write_scope: [workspace/cells/W_digital/design.json]}\n'
                '  - {id: W_io, kind: Work, level: L3, ports: [budget, io_out],'
                ' write_scope: [workspace/cells/W_io/design.json]}\n'
                '  - {id: W_top_analog, kind: Work, level: L3, ports: [budget, top_a_out],'
                ' write_scope: [workspace/cells/W_top_analog/design.json]}\n'
                '  - {id: I_top, kind: Integration, ports: [status]}\n'
                'edges:\n'
                '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
                '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: I_sub}\n'
                '  - {kind: unlock, from: I_sub, requires: Pass, to: A_gate}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_analog}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_digital}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_io}\n'
                '  - {kind: unlock, from: A_gate, requires: Pass, to: W_top_analog}\n'
                '  - {kind: bind, from: W_digital, port: dig_out, to: I_top}\n',
                encoding='utf-8',
            )
            p2 = json.loads((chip2 / 'governance/plan.json').read_text(encoding='utf-8'))
            p2['dag']['integration_nodes'] = ['I_sub', 'I_top']
            (chip2 / 'governance/plan.json').write_bytes(canonical(p2))
            head2 = _commit(chip2, 'isub-check-unlock-dag')
            buf = StringIO()
            with redirect_stdout(buf):
                rc = main([
                    'oracle-dag', '--root', str(chip2), '--frozen', head2, '--dry-run-unfrozen', '--json',
                ])
            self.assertEqual(rc, 1)
            out2 = json.loads(buf.getvalue())
            self.assertEqual(out2['executed_works'], [])
            self.assertFalse(out2['dag_status']['nodes']['A_gate']['unlocked'])
            self.assertEqual(out2['dag_status']['nodes']['A_gate']['locked_by'], ['I_sub'])
            self.assertFalse(out2['dag_status']['nodes']['W_digital']['unlocked'])
            self.assertEqual(out2['dag_status']['nodes']['W_digital']['next'], 'wait')

    def test_d2_work_reuse_matches_fresh_when_downstream_reads_mounted_upstream_file(self):
        # PRE-RELEASE-REVIEW §2 (D2 Option A): downstream W_top_analog mounts W_analog via
        # overlay_write_scope and checks W_analog's physical area; fresh and resumed runs MUST agree
        # even when W_analog keeps published_ports identical.
        for publish in (True, False):
            with self.subTest(published_ports=publish), TemporaryDirectory() as td:
                base = Path(td)
                chip = base / 'chip'
                _build_multi_work_chip(chip)
                (chip / 'verify/run_work.py').write_text(
                    'import json, os\n'
                    'from pathlib import Path\n'
                    'w = os.environ["PRISM_WORK_ID"]\n'
                    'read = lambda k: json.loads(Path(f"workspace/cells/{k}/design.json").read_text())\n'
                    'own = read(w)\n'
                    'ok = True if w != "W_top_analog" else int(read("W_analog")["area_um2"]) <= 18500\n'
                    'out = {\n'
                    '    "schema": "prism.work-measurement/v1", "work": w, "recipe": "generic-l3/v1",\n'
                    '    "corners": ["tt", "ss", "ff"], "checks": {"drc": "Pass" if ok else "Fail", "lvs": "Pass"},\n'
                    '    "metrics": {"gain_db": 45},\n'
                    '    "budget_usage": {"area_um2": int(own["area_um2"]), "idd_ua": int(own["idd_ua"])},\n'
                    '    "artifacts": {"raw_sha256": "b" * 64},\n'
                    '}\n'
                    + ('if w == "W_analog": out["published_ports"] = {"analog_out": {"vref_mv": 1200}}\n' if publish else '')
                    + 'print(json.dumps(out))\n',
                    encoding='utf-8',
                )
                frozen = _commit(chip, 'oracle-reads-upstream')
                rec = base / 'receipts.json'
                r_a = run_chip_dag(chip, frozen, frozen, allow_unfrozen_dry_run=True, receipts_out=rec)
                self.assertEqual(r_a['failed_works'], {})
                self.assertEqual(r_a['dag_status']['nodes']['A_budget_check']['verdict'], 'Pass')

                # Grow W_analog from 18000 -> 19500 (still <= 20000 allocation, same published_ports),
                # which makes W_top_analog fail its upstream physical check!
                (chip / 'workspace/cells/W_analog/design.json').write_text(
                    json.dumps({'area_um2': 19500, 'idd_ua': 20, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                    encoding='utf-8',
                )
                cand_b = _commit(chip, 'grow-w-analog')
                r_fresh = run_chip_dag(chip, frozen, cand_b, allow_unfrozen_dry_run=True)
                r_resumed = run_chip_dag(chip, frozen, cand_b, allow_unfrozen_dry_run=True, receipts_in=rec)

                self.assertIn('W_top_analog', r_fresh['failed_works'])
                self.assertIn('W_top_analog', r_resumed['failed_works'])
                self.assertEqual(r_resumed['executed_works'], ['W_analog', 'W_top_analog'])
                self.assertEqual(sorted(r_resumed['reused_works']), ['W_digital', 'W_io'])
                self.assertEqual(
                    r_resumed['dag_status']['nodes']['W_top_analog']['status'],
                    r_fresh['dag_status']['nodes']['W_top_analog']['status'],
                )
                self.assertEqual(
                    r_resumed['dag_status']['nodes']['A_budget_check']['verdict'],
                    r_fresh['dag_status']['nodes']['A_budget_check']['verdict'],
                )
                self.assertEqual(r_resumed['dag_status']['nodes']['A_budget_check']['verdict'], 'Pending')


if __name__ == '__main__':
    unittest.main()
