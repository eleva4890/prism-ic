"""End-to-end tests for `prism.json` SSOT, generic `chip` mode, strict prism-ic origin, and fail-closed checks."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from prism_core.canonical import canonical
from prism_core.dag import compile_dag
from prism_core.graph_compiler import compile_execution_graph
from prism_fixtures import commit, git
from prism_runtime.doctor import doctor
from prism_runtime.documents import parse_dag, parse_json, parse_quantities
from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
from prism_runtime.release import EXT, identity, render_workflow, workflow as verify_workflow
from prism_runtime.scaffold import (
    CALLER,
    CHIP_REPOSITORY,
    CHIP_WORKFLOW,
    PRISM_CONFIG,
    PROJECT,
    REPOSITORY,
    SETTINGS,
    WORKFLOW,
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
AVAILABLE = ({v.rsplit(':', 1)[0] for v in CROSS_MODELS.values()}, set(WRAPPERS.values()))

CONNECTED_L1_PY = (
    'from hashlib import sha256\nimport json\nfrom pathlib import Path\n'
    'def main():\n'
    '    a = json.loads(Path("workspace/cells/W_analog/design.json").read_text())\n'
    '    d = json.loads(Path("workspace/cells/W_digital/design.json").read_text())\n'
    '    raw = sha256(json.dumps({"a": a, "d": d}, sort_keys=True).encode()).hexdigest()\n'
    '    print(json.dumps({"schema": "prism.l1-measurement/v1", "recipe": "test-l1/v1", "corners": ["tt"], '
    '"metrics": {"margin_uv": int(a["headroom_uv"]) - 5000}, "blockers": [], "raw_sha256": raw, "visuals": []}, sort_keys=True))\n'
    'if __name__ == "__main__": main()\n'
)

CONNECTED_WORK_PY = (
    'from hashlib import sha256\nimport json, os\nfrom pathlib import Path\n'
    'def main():\n'
    '    wid = os.environ["PRISM_WORK_ID"]\n'
    '    raw = Path(f"workspace/cells/{wid}/design.json").read_bytes()\n'
    '    d = json.loads(raw.decode())\n'
    '    checks = {"headroom": "Pass", "drc": "Pass", "lvs": "Pass"} if wid == "W_analog" else {"functional": "Pass", "drc": "Pass", "lvs": "Pass"}\n'
    '    metrics = {"headroom_uv": int(d["headroom_uv"])} if wid == "W_analog" else {"cell_count": int(d["cell_count"])}\n'
    '    recipe = "chip-analog-l3/v1" if wid == "W_analog" else "chip-digital-l3/v1"\n'
    '    print(json.dumps({"schema": "prism.work-measurement/v1", "work": wid, "recipe": recipe, "corners": ["tt", "ss", "ff"], '
    '"checks": checks, "metrics": metrics, "budget_usage": {"area_um2": int(d["area_um2"]), "idd_ua": int(d["idd_ua"])}, '
    '"artifacts": {"design_sha256": sha256(raw).hexdigest()}}, sort_keys=True))\n'
    'if __name__ == "__main__": main()\n'
)


def _install_stub_sky130_toolchain(root: Path, base: Path) -> tuple[Path, Path]:
    rev = '0fe599b2afb6708d281543108caf8310912f54af'
    tools_base = base / 'tools'
    pdk_base = base / 'pdk'
    pdir = pdk_base / 'sky130A' / rev
    for sub in ('libs.tech/ngspice', 'libs.tech/magic', 'libs.tech/klayout', 'libs.ref/sky130_fd_sc_hd/lib'):
        (pdir / sub).mkdir(parents=True, exist_ok=True)
    (pdir / '.prism-pdk-revision').write_text(rev + '\n', encoding='utf-8')
    for rel in (
        'libs.tech/ngspice/sky130.lib.spice',
        'libs.tech/magic/sky130A.tech',
        'libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib',
    ):
        (pdir / rel).write_text(f'* stub {rel}\n', encoding='utf-8')
    ng = tools_base / 'ngspice/42/bin/ngspice'
    ng.parent.mkdir(parents=True, exist_ok=True)
    ng.write_text(
        '#!/usr/bin/env bash\n'
        'if [[ "$*" == *"--version"* ]]; then echo "ngspice-42"; exit 0; fi\n'
        'echo "id_abs = 1.250000e-04"\nexit 0\n',
        encoding='utf-8',
    )
    ng.chmod(0o755)
    contract_p = root / 'governance/contract.json'
    contract = json.loads(contract_p.read_text(encoding='utf-8'))
    contract['pdk'] = 'sky130A'
    contract_p.write_text(json.dumps(contract, indent=2) + '\n', encoding='utf-8')
    (root / 'governance/toolchain.json').write_text(
        json.dumps({
            'schema': 'prism.toolchain/v1',
            'pdk': {'id': 'sky130A', 'recipe': 'sky130a', 'revision': rev},
            'tools': [{'id': 'ngspice', 'version': '==42'}],
        }, indent=2) + '\n',
        encoding='utf-8',
    )
    return tools_base, pdk_base


class ChipModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='prism-chip-mode-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'

    def test_chip_init_sync_and_fail_closed_starter_even_with_self_reported_true(self):
        res = initialize(self.root, 'chip', PIN, CROSS_MODELS)
        self.assertEqual(res['mode'], 'chip')
        self.assertEqual(REPOSITORY, 'eleva4890/prism-ic')
        self.assertTrue((self.root / PRISM_CONFIG).is_file())
        self.assertFalse((self.root / PROJECT).exists())

        cfg = project_config(self.root)
        self.assertEqual(cfg['mode'], 'chip')
        self.assertEqual(cfg['models'], CROSS_MODELS)

        guide = (self.root / 'AGENTS.md').read_text()
        self.assertIn('ralplan-evidence', guide)
        self.assertIn('verify/fixtures/', guide)
        self.assertIn('.agents/skills/prism-pre-hg1/SKILL.md', guide)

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

        # R-06: Even if Builder self-reports drc_clean/lvs_clean/functional_pass=true with area=1/cells=0,
        # the unconnected generic starter MUST NOT return EVIDENCE_READY.
        dig_path = self.root / 'workspace/cells/W_digital/design.json'
        dig_path.write_text(
            json.dumps({'area_um2': 1, 'cell_count': 0, 'idd_ua': 1, 'drc_clean': True, 'lvs_clean': True, 'functional_pass': True}),
            encoding='utf-8',
        )
        base = commit(self.root, 'chore: bootstrap generic chip with self-reported true')
        ev = run_ralplan_evidence_pass(self.root, base)
        self.assertEqual(ev['status'], 'MECHANICAL_BLOCKED')
        self.assertFalse(ev['walking_skeleton_evidence']['l1_passed'])
        self.assertFalse(ev['walking_skeleton_evidence']['dag_dry_run_passed'])

    def test_connected_oracles_reach_evidence_ready_and_snapshot_tracks_all_inputs(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        (self.root / 'verify/run_l1.py').write_text(CONNECTED_L1_PY, encoding='utf-8')
        (self.root / 'verify/run_work.py').write_text(CONNECTED_WORK_PY, encoding='utf-8')

        # H-09: Missing governance/toolchain.json in chip mode MUST block ralplan-evidence!
        (self.root / 'governance/toolchain.json').unlink()
        base0 = commit(self.root, 'missing toolchain declaration')
        ev0 = run_ralplan_evidence_pass(self.root, base0)
        self.assertEqual(ev0['status'], 'MECHANICAL_BLOCKED')
        self.assertEqual(ev0['blocked_reasons'][0]['code'], 'TOOLCHAIN_DECLARATION_MISSING')

        # Now install valid toolchain declaration + stub PDK/tool -> EVIDENCE_READY.
        tools_base, pdk_base = _install_stub_sky130_toolchain(self.root, self.folder)
        base1 = commit(self.root, 'connect test oracles and toolchain')
        with patch.dict(os.environ, {'PRISM_TOOLS_BASE': str(tools_base), 'PRISM_PDK_BASE': str(pdk_base)}):
            unmeasured = run_ralplan_evidence_pass(self.root, base1)
            self.assertEqual(unmeasured['blocked_reasons'][0]['code'], 'FEASIBILITY_TEMPLATE')
            # This synthetic circuit has numeric inputs; verify the actual margin
            # against its contract rather than inheriting the starter declaration.
            script = self.root / 'verify/run_feasibility.py'
            script.write_text(script.read_text().replace('chip-template-feasibility/v1', 'synthetic-area-idd/v1')
                              .replace('    ok = headroom', '    assert 0 < est_area and 0 < est_idd\n    ok = headroom'))
            base1 = commit(self.root, 'bind synthetic feasibility inputs')
            ev1 = run_ralplan_evidence_pass(self.root, base1)
            self.assertEqual(ev1['status'], 'EVIDENCE_READY', ev1)
            self.assertTrue(ev1['walking_skeleton_evidence']['l1_passed'])
            self.assertTrue(ev1['walking_skeleton_evidence']['dag_dry_run_passed'])
            self.assertTrue(ev1['walking_skeleton_evidence']['write_scope_tamper_rejected'])

            # F-07: Changing workspace design.json MUST change snapshot_sha256 so stale evidence is rejected.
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

    def test_strict_doctor_accepts_public_prism_ic_origin_and_executable_start_sh(self):
        engine = self.folder / 'prism-ic'
        engine.mkdir()
        git(engine, 'init', '-q')
        git(engine, 'remote', 'add', 'origin', 'https://github.com/eleva4890/prism-ic.git')
        pkg_root = Path(__file__).parents[1]
        for package in ('prism_core', 'prism_runtime', 'adapters'):
            shutil.copytree(pkg_root / package, engine / 'packages/prism-cli' / package,
                            ignore=shutil.ignore_patterns('__pycache__'))
        for key in ('pyproject.toml', 'uv.lock'):
            shutil.copy(pkg_root / key, engine / 'packages/prism-cli' / key)
        shutil.copytree(pkg_root.parent / 'pi-extension', engine / EXT, ignore=shutil.ignore_patterns('node_modules', 'tests'))
        for file in engine.joinpath('packages').rglob('*'):
            if file.is_file():
                file.chmod(0o755 if file.name == 'start.sh' else 0o644)
        (engine / CHIP_WORKFLOW).parent.mkdir(parents=True, exist_ok=True)
        (engine / CHIP_WORKFLOW).write_text('name: PRISM chip gate\non: {workflow_call: {}}\n')
        engine_sha = commit(engine, 'engine commit')

        wf_gate = engine / WORKFLOW
        wf_gate.parent.mkdir(parents=True, exist_ok=True)
        wf_gate.write_bytes(render_workflow(engine_sha))
        wf_chip = engine / CHIP_WORKFLOW
        wf_chip.write_text('name: PRISM chip gate\non: {workflow_call: {}}\n', encoding='utf-8')
        ci_sha = commit(engine, 'ci commit')

        initialize(self.root, 'chip', ci_sha, CROSS_MODELS)
        commit(self.root, 'chip baseline unfilled toolchain')
        identity(self.root, engine, engine_sha)
        verify_workflow(engine, engine_sha, ci_sha)

        # H-09: Fresh chip with unfilled governance/toolchain.json MUST fail pdk & eda in doctor --strict.
        with patch('prism_runtime.doctor._toolchain'), \
             patch('prism_runtime.release.extensions', return_value=[engine / EXT]), \
             patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            diag_unfilled = doctor(self.root, mode='chip', strict=True, expected_ci=ci_sha, engine=engine, engine_sha=engine_sha)
        unfilled_by = {c['name']: c['status'] for c in diag_unfilled['checks']}
        self.assertFalse(diag_unfilled['ok'])
        self.assertEqual(unfilled_by['pdk'], 'FAIL')
        self.assertEqual(unfilled_by['eda'], 'FAIL')

        # Now populate valid governance/toolchain.json + stub PDK/tool -> all checks PASS.
        tools_base, pdk_base = _install_stub_sky130_toolchain(self.root, self.folder)
        commit(self.root, 'populate toolchain')
        with patch.dict(os.environ, {'PRISM_TOOLS_BASE': str(tools_base), 'PRISM_PDK_BASE': str(pdk_base)}), \
             patch('prism_runtime.doctor._toolchain'), \
             patch('prism_runtime.release.extensions', return_value=[engine / EXT]), \
             patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            diag = doctor(self.root, mode='chip', strict=True, expected_ci=ci_sha, engine=engine, engine_sha=engine_sha)
        by_name = {c['name']: c['status'] for c in diag['checks']}
        self.assertTrue(diag['ok'], diag['checks'])
        self.assertEqual(by_name['engine'], 'PASS')
        self.assertEqual(by_name['workflow'], 'PASS')
        self.assertEqual(by_name['chip'], 'PASS')
        self.assertEqual(by_name['pdk'], 'PASS')
        self.assertEqual(by_name['eda'], 'PASS')
        self.assertEqual(by_name['project_trust'], 'PASS')
        self.assertEqual(by_name['entrypoints'], 'PASS')

        # PHY-007: When the chip contains trust-requiring resources (.agents/skills),
        # doctor --strict MUST catch untrusted status before Planner ever runs.
        skill_file = self.root / '.agents/skills/prism-pre-hg1/SKILL.md'
        skill_file.parent.mkdir(parents=True, exist_ok=True)
        skill_file.write_text('# skill\n', encoding='utf-8')
        agent_dir = self.folder / 'pi-agent'
        agent_dir.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {
            'PRISM_TOOLS_BASE': str(tools_base),
            'PRISM_PDK_BASE': str(pdk_base),
            'PI_CODING_AGENT_DIR': str(agent_dir),
        }), patch('prism_runtime.doctor._toolchain'), \
            patch('prism_runtime.release.extensions', return_value=[engine / EXT]), \
            patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            diag_untrusted = doctor(self.root, mode='chip', strict=True, expected_ci=ci_sha, engine=engine, engine_sha=engine_sha)
            untrusted_by = {c['name']: c for c in diag_untrusted['checks']}
            self.assertFalse(diag_untrusted['ok'])
            self.assertEqual(untrusted_by['project_trust']['status'], 'FAIL')
            self.assertIn('--approve', untrusted_by['project_trust']['detail'])

            # Explicitly denying trust fails even in non-strict mode.
            (agent_dir / 'trust.json').write_text(json.dumps({str(self.root.resolve()): False}), encoding='utf-8')
            diag_denied = doctor(self.root, mode='chip', strict=False, expected_ci=ci_sha, engine=engine, engine_sha=engine_sha)
            self.assertEqual({c['name']: c['status'] for c in diag_denied['checks']}['project_trust'], 'FAIL')

            # Trusting the project (or parent directory) passes doctor --strict cleanly.
            (agent_dir / 'trust.json').write_text(json.dumps({str(self.root.resolve()): True}), encoding='utf-8')
            diag_trusted = doctor(self.root, mode='chip', strict=True, expected_ci=ci_sha, engine=engine, engine_sha=engine_sha)
            self.assertTrue(diag_trusted['ok'], diag_trusted['checks'])
            self.assertEqual({c['name']: c['status'] for c in diag_trusted['checks']}['project_trust'], 'PASS')

        from prism_runtime.doctor import _check_pi_project_trust, _parse_pi_trust_override
        self.assertIs(_parse_pi_trust_override(['--approve', '-p', 'hi']), True)
        self.assertIs(_parse_pi_trust_override(['-a']), True)
        self.assertIs(_parse_pi_trust_override(['--approve', '--no-approve']), False)
        self.assertTrue(_check_pi_project_trust(self.root, trust_override=True)[0])
        self.assertFalse(_check_pi_project_trust(self.root, trust_override=False)[0])

    def test_phy009_chip_inputs_contain_no_foreign_project_or_approved_records(self):
        from prism_runtime.scaffold import chip_inputs
        files = chip_inputs()
        for rel, raw in files.items():
            self.assertNotIn('rc_filter', rel)
            self.assertNotIn('prism-rc', rel)
            self.assertNotIn(b'reviewApproved', raw)

    def test_prism_json_ssot_and_legacy_conflict_fails_closed(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        legacy = self.root / PROJECT
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes((self.root / PRISM_CONFIG).read_bytes())
        self.assertEqual(project_config(self.root)['models'], CROSS_MODELS)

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

    def test_compile_graph_reports_budget_overcommit_warning(self):
        initialize(self.root, 'chip', PIN, CROSS_MODELS)
        budget_path = self.root / 'governance/budget.yaml'
        text = budget_path.read_text(encoding='utf-8').replace('area_um2: 60000', 'area_um2: 30000')
        budget_path.write_text(text, encoding='utf-8')
        nodes = compile_dag(parse_dag((self.root / 'governance/dag.yaml').read_bytes()))
        plan = parse_json((self.root / 'governance/plan.json').read_bytes())
        budget = parse_quantities(budget_path.read_bytes())
        compiled = compile_execution_graph(nodes, plan, budget)
        self.assertTrue(any('area_um2' in w for w in compiled['budget_warnings']))


if __name__ == '__main__':
    unittest.main()
