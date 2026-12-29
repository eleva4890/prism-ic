"""Comprehensive unit & E2E tests for r16 findings (F-13 through F-24)."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core.canonical import canonical, digest
from prism_core.dag import compile_dag
from prism_core.schemas import validate_structured_output
from prism_runtime import cli, git_snapshot, hg2_chip, oracle_runner, pre_hg1_runner, toolchain_runner


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        'GIT_AUTHOR_NAME': 'PRISM Test',
        'GIT_AUTHOR_EMAIL': 'test@example.invalid',
        'GIT_COMMITTER_NAME': 'PRISM Test',
        'GIT_COMMITTER_EMAIL': 'test@example.invalid',
    }
    proc = subprocess.run(['git', '-C', str(cwd), *args], env=env, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _write_chip_files(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding='utf-8')


def _make_full_chip_repo(root: Path, *, with_integration_gate: bool = True, with_toolchain: bool = False) -> dict[str, object]:
    """Create a minimal chip/v1 repo using nested write_scope, real Python oracles, and optional I_top gate."""
    dag_yaml = """schema: prism.dag/v1
nodes:
  - id: C_if
    kind: Contract
    ports: [spec]
  - id: C_budget
    kind: Contract
    ports: [W_digital, total]
  - id: G1_walking_skeleton
    kind: Integration
    ports: [skeleton]
  - id: W_digital
    kind: Work
    level: L2
    ports: [rtl, budget]
    write_scope:
      - workspace/cells/W_digital/rtl/sar_ctrl.v
      - workspace/cells/W_digital/design.json
  - id: A_budget_check
    kind: Check
    ports: [verdict]
  - id: I_top
    kind: Integration
    ports: [top]
edges:
  - {from: C_if, to: G1_walking_skeleton, kind: bind, port: spec}
  - {from: G1_walking_skeleton, to: W_digital, kind: unlock, requires: Frozen}
  - {from: C_if, to: W_digital, kind: bind, port: spec}
  - {from: C_budget, to: W_digital, kind: bind, port: W_digital}
  - {from: W_digital, to: A_budget_check, kind: bind, port: budget}
  - {from: C_budget, to: A_budget_check, kind: bind, port: total}
  - {from: W_digital, to: I_top, kind: bind, port: rtl}
  - {from: A_budget_check, to: I_top, kind: unlock, requires: Pass}
"""
    budget_yaml = """schema: prism.budget/v1
epoch: 1
total:
  area_um2: 50000
  idd_ua: 500
reserve:
  area_um2: 10000
  idd_ua: 100
allocations:
  W_digital:
    area_um2: 30000
    idd_ua: 300
estimates:
  W_digital:
    area_um2: 15000
    idd_ua: 100
rules:
  area_um2: Sum
  idd_ua: Sum
"""
    plan_doc: dict[str, object] = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {
            'work_nodes': ['W_digital'],
            'integration_nodes': ['I_top'],
        },
        'atomic_gates': {
            'W_digital': {
                'oracle_cmd': 'verify/run_work.py',
                'recipe': 'dig-rtl/v1',
                'testbench': 'verify/run_work.py',
                'corners': ['tt'],
                'required_checks': ['func_tb', 'drc_clean', 'lvs_clean'],
                'budget_axes': ['area_um2', 'idd_ua'],
            },
        },
        'subagent_tasks': {
            'W_digital': {
                'write_scope': [
                    'workspace/cells/W_digital/rtl/sar_ctrl.v',
                    'workspace/cells/W_digital/design.json',
                ],
                'architect': 'prism-architect',
                'builder': 'prism-builder',
                'reviewer': 'prism-reviewer',
                'max_attempts': 4,
                'escalation': 'human_hg1',
            },
        },
        'compute_budget': {


            'max_cpu_minutes': 120,
            'reserve_pct': 15,
            'warn_pct': 70,
            'stop_pct': 85,
        },
        'abort_policy': {
            'stagnation_limit': 3,
            'physical_impossibility_pct': 30,
            'max_oracle_failures': 2,
        },
    }
    if with_integration_gate:
        plan_doc['integration_gate'] = {
            'node': 'I_top',
            'oracle_cmd': 'verify/run_integration.py',
            'recipe': 'top-signoff/v1',
            'corners': ['tt'],
            'required_checks': ['top_drc', 'top_lvs', 'top_pex_sim'],
        }

    contract_doc = {
        'schema': 'prism.contract/v1',
        'chip_name': 'r16-test-chip',
        'pdk': 'generic-demo',
        'must': {'max_area_um2': 50000, 'max_idd_ua': 500},
    }
    toolchain_doc = {
        'schema': 'prism.toolchain/v1',
        'pdk': {
            'id': 'generic-demo',
            'recipe': 'demo-pdk',
            'revision': '2' * 40,
        },
        'tools': [
            {'id': 'demo-py', 'version': '>=3.0'},
        ],
    }
    prism_doc = {
        'schema': 'prism.project/v1',
        'mode': 'chip',
        'ci_sha': 'a' * 40,
        'models': {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-helium:medium',
            'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
        },
    }
    floorplan_yaml = 'die_um: [200, 250]\nregions_um:\n  W_digital: [0, 0, 150, 200]\n'

    run_feas_py = """import hashlib, json
raw_sha = hashlib.sha256(b"probe").hexdigest()
out = {
  "schema": "prism.feasibility-study/v1",
  "recipe": "r16-feas/v1",
  "verdict": "FEASIBLE",
  "selected_option_id": "OPT1",
  "options_evaluated": [
    {"option_id": "OPT1", "title": "Standard RTL", "status": "SELECTED", "dag_wave_summary": "W_digital -> I_top", "key_metrics": "Area=15000/50000", "verdict_reason": "Fits with >=20% reserve"},
    {"option_id": "OPT2", "title": "Custom", "status": "RULED_OUT", "dag_wave_summary": "Custom", "key_metrics": "Slow", "verdict_reason": "Higher complexity"}
  ],
  "analytical_bounds": [
    {"id": "FB-AREA", "block": "Top", "parameter": "Total Area", "direction": "max", "hard_limit_scaled": 50000, "predicted_worst_scaled": 15000, "scale": 1, "hard_limit_text": "50000", "predicted_worst_text": "15000", "unit": "um2", "worst_condition": "tt", "margin_ppm": 700000, "margin_text": "+35000 um2", "passed": True}
  ],
  "pdk_probes": [
    {"probe_id": "P1", "tool": "demo-probe/v1", "corners": ["tt"], "passed": True, "summary": "OK", "raw_sha256": raw_sha}
  ],
  "budget_envelope": {
    "area_um2": {"total_cap": 50000, "estimated_used": 15000, "reserve_amount": 35000, "reserve_permille": 700, "unit": "um2"},
    "idd_ua": {"total_cap": 500, "estimated_used": 100, "reserve_amount": 400, "reserve_permille": 800, "unit": "uA"}
  },
  "bottlenecks": ["Routing density"],
  "raw_sha256": raw_sha
}
print(json.dumps(out))
"""
    run_l1_py = """import hashlib, json
out = {
  "schema": "prism.l1-measurement/v1",
  "recipe": "l1-skeleton/v1",
  "corners": ["tt"],
  "metrics": {"smoke_ok": 1},
  "blockers": [],
  "raw_sha256": hashlib.sha256(b"l1").hexdigest(),
  "visuals": []
}
print(json.dumps(out))
"""
    run_work_py = """import hashlib, json, os
from pathlib import Path
rtl = Path("workspace/cells/W_digital/rtl/sar_ctrl.v").read_text(encoding="utf-8")
cfg = json.loads(Path("workspace/cells/W_digital/design.json").read_text(encoding="utf-8"))
ok = ("module sar_ctrl" in rtl) and (cfg.get("ok") is True)
art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")
gds_bytes = b"GDS-W_digital-" + rtl.encode("utf-8")
gds_sha = hashlib.sha256(gds_bytes).hexdigest()
if art_dir:
    (Path(art_dir) / "dut.gds").write_bytes(gds_bytes)
out = {
  "schema": "prism.work-measurement/v1",
  "work": "W_digital",
  "recipe": "dig-rtl/v1",
  "corners": ["tt"],
  "checks": {"func_tb": "Pass" if ok else "Fail", "drc_clean": "Pass" if ok else "Fail", "lvs_clean": "Pass" if ok else "Fail"},
  "metrics": {"gate_count": 42},
  "budget_usage": {"area_um2": int(cfg.get("area_um2", 12000)), "idd_ua": int(cfg.get("idd_ua", 80))},
  "artifacts": {"dut": gds_sha, "dut.gds": gds_sha},
  "published_ports": {"rtl": {"pins": 4}}
}
print(json.dumps(out))
"""
    run_integ_py = """import hashlib, json, os
from pathlib import Path
rtl = Path("workspace/cells/W_digital/rtl/sar_ctrl.v").read_text(encoding="utf-8")
ok = "module sar_ctrl" in rtl
gds_bytes = b"TOP-GDS-" + rtl.encode("utf-8")
pex_bytes = b"* TOP PEX NETLIST\\n.subckt top vdd vss\\n.ends\\n"
gds_sha = hashlib.sha256(gds_bytes).hexdigest()
pex_sha = hashlib.sha256(pex_bytes).hexdigest()
art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")
if art_dir:
    (Path(art_dir) / "final_gds.gds").write_bytes(gds_bytes)
    (Path(art_dir) / "extracted_netlist.spice").write_bytes(pex_bytes)
out = {
  "schema": "prism.integration-measurement/v1",
  "node": "I_top",
  "recipe": "top-signoff/v1",
  "corners": ["tt"],
  "checks": {"top_drc": "Pass" if ok else "Fail", "top_lvs": "Pass" if ok else "Fail", "top_pex_sim": "Pass" if ok else "Fail"},
  "metrics": {"top_area_um2": 14000},
  "artifacts": {"final_gds": gds_sha, "extracted_netlist": pex_sha}
}
print(json.dumps(out))
"""
    files = {
        'prism.json': json.dumps(prism_doc, indent=2) + '\n',
        'governance/dag.yaml': dag_yaml,
        'governance/budget.yaml': budget_yaml,
        'governance/plan.json': json.dumps(plan_doc, indent=2) + '\n',
        'governance/contract.json': json.dumps(contract_doc, indent=2) + '\n',
        **({'governance/toolchain.json': json.dumps(toolchain_doc, indent=2) + '\n'} if with_toolchain else {}),
        'governance/floorplan.yaml': floorplan_yaml,
        'verify/run_feasibility.py': run_feas_py,
        'verify/run_l1.py': run_l1_py,
        'verify/run_work.py': run_work_py,
        'verify/run_integration.py': run_integ_py,
        'workspace/cells/W_digital/rtl/sar_ctrl.v': 'module sar_ctrl(); endmodule\n',
        'workspace/cells/W_digital/design.json': json.dumps({'ok': True, 'area_um2': 12000, 'idd_ua': 80}) + '\n',
        'verify/fixtures/W_digital/good/rtl/sar_ctrl.v': 'module sar_ctrl(); endmodule\n',
        'verify/fixtures/W_digital/good/design.json': json.dumps({'ok': True, 'area_um2': 12000, 'idd_ua': 80}) + '\n',
        'verify/fixtures/W_digital/bad/rtl/sar_ctrl.v': 'module broken(); endmodule\n',
        'verify/fixtures/W_digital/bad/design.json': json.dumps({'ok': False, 'area_um2': 12000, 'idd_ua': 80}) + '\n',
    }
    _git(root, 'init', '-b', 'main')
    _write_chip_files(root, files)
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', 'init chip')
    return {'plan': plan_doc, 'prism': prism_doc, 'head': _git(root, 'rev-parse', 'HEAD')}


class R16FindingsTests(unittest.TestCase):
    def test_f13_nested_write_scope_and_traversal_rejection(self):
        doc = {
            'schema': 'prism.dag/v1',
            'nodes': [
                {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['ok']},
                {
                    'id': 'W_digital',
                    'kind': 'Work',
                    'level': 'L2',
                    'ports': ['rtl'],
                    'write_scope': [
                        'workspace/cells/W_digital/rtl/sar_ctrl.v',
                        'workspace/cells/W_digital/rtl/sub/fsm.v',
                        'workspace/cells/W_digital/design.json',
                    ],
                },
            ],
            'edges': [{'from': 'G1_walking_skeleton', 'to': 'W_digital', 'kind': 'unlock', 'requires': 'Frozen'}],
        }
        nodes = compile_dag(doc)
        w = [n for n in nodes if n.id == 'W_digital'][0]
        self.assertIn('workspace/cells/W_digital/rtl/sar_ctrl.v', w.write_scope)

        # Structured output work_design_patch schema also accepts nested paths
        res = validate_structured_output(
            'work_design_patch',
            {
                'work': 'W_digital',
                'files': [{'path': 'workspace/cells/W_digital/rtl/sar_ctrl.v', 'content': 'module a; endmodule'}],
                'rationale': 'nested rtl update',
            },
        )
        self.assertTrue(res['valid'], res)

        # Reject traversal, empty segments, trailing slash, hidden dot segments, and file/dir collisions
        bad_scopes = [
            ['workspace/cells/W_digital/../other/a.v'],
            ['workspace/cells/W_digital/./a.v'],
            ['workspace/cells/W_digital//a.v'],
            ['workspace/cells/W_digital/rtl/'],
            ['workspace/cells/W_digital/.hidden'],
            ['workspace/cells/W_digital/rtl', 'workspace/cells/W_digital/rtl/a.v'],
        ]
        for bad in bad_scopes:
            doc_bad = json.loads(json.dumps(doc))
            doc_bad['nodes'][1]['write_scope'] = bad
            with self.assertRaises(ValueError, msg=f'expected reject for {bad}'):
                compile_dag(doc_bad)

    def test_f14_read_tree_executable_hint(self):
        with TemporaryDirectory(prefix='prism-f14-', dir='/tmp') as td:
            repo = Path(td) / 'repo'
            repo.mkdir()
            _git(repo, 'init', '-b', 'main')
            p = repo / 'verify/run_work.py'
            p.parent.mkdir(parents=True)
            p.write_text('print("{}")\n', encoding='utf-8')
            os.chmod(p, 0o755)
            _git(repo, 'add', '.')
            _git(repo, 'update-index', '--chmod=+x', 'verify/run_work.py')
            _git(repo, 'commit', '-m', 'exec file')
            head = _git(repo, 'rev-parse', 'HEAD')
            with self.assertRaises(ValueError) as ctx:
                git_snapshot.read_tree(repo, head)
            msg = str(ctx.exception)
            self.assertIn('snapshot requires regular non-executable files', msg)
            self.assertIn('git update-index --chmod=-x verify/run_work.py', msg)

    def test_f15_clean_path_prioritizes_custom_over_usr_bin(self):
        fake_chk = {
            'ok': True,
            'pdk': {'id': 'demo', 'path': '/tmp/pdk/demo', 'detected_revision': '1' * 40, 'required_revision': '1' * 40},
            'pdk_recipe': {'env_vars': {}, 'spiceinit': []},
            'tools': [
                {'name': 'iverilog', 'bin_dir': '/usr/bin'},
                {'name': 'localtool', 'bin_dir': '/usr/local/bin'},
                {'name': 'magic', 'bin_dir': '/home/u/.local/bin'},
                {'name': 'opttool', 'bin_dir': '/opt/prism-tools/bin'},
            ],
            'optional': [{'name': 'opt2', 'ok': True, 'bin_dir': '/opt/extra/bin'}],
            'provenance': {'pdk_id': 'demo'},
        }
        with patch.object(toolchain_runner, 'check_toolchain', return_value=fake_chk):
            env_info = toolchain_runner.resolve_oracle_toolchain_env({'governance/toolchain.json': b'{}'})
        assert env_info is not None
        parts = env_info['path'].split(os.pathsep)
        self.assertEqual(
            parts,
            ['/home/u/.local/bin', '/opt/prism-tools/bin', '/opt/extra/bin', '/usr/local/bin', '/usr/bin', '/bin'],
        )

    def test_f17_unoverlaid_write_scope_hint_on_good_fixture_failure(self):
        with TemporaryDirectory(prefix='prism-f17-', dir='/tmp') as td:
            repo = Path(td) / 'chip'
            repo.mkdir()
            _make_full_chip_repo(repo)
            # Break workspace design.json and remove it from good/ fixture so stale workspace file remains unoverlaid
            (repo / 'workspace/cells/W_digital/design.json').write_text(
                json.dumps({'ok': False, 'area_um2': 12000, 'idd_ua': 80}) + '\n', encoding='utf-8',
            )
            (repo / 'verify/fixtures/W_digital/good/design.json').unlink()
            _git(repo, 'add', '-A')
            _git(repo, 'commit', '-m', 'partial good fixture')
            head = _git(repo, 'rev-parse', 'HEAD')
            files = git_snapshot.Revision.at(repo, head).read_head()
            nodes = compile_dag(pre_hg1_runner.parse_dag(files['governance/dag.yaml']))
            plan = pre_hg1_runner.parse_json(files['governance/plan.json'])
            budget = pre_hg1_runner.parse_quantities(files['governance/budget.yaml'])
            cg = pre_hg1_runner.compile_execution_graph(nodes, plan, budget)
            ctrl = pre_hg1_runner.probe_work_oracle_controls(files, plan, budget, cg, head, ['W_digital'])
            self.assertFalse(ctrl['passed'])
            detail = ctrl['results']['W_digital']['detail']
            self.assertIn('unoverlaid write_scope files', detail)
            self.assertIn('workspace/cells/W_digital/design.json', detail)

    def test_f18_to_f24_full_chip_v1_hg1_dag_integration_artifacts_hg2_e2e(self):
        with TemporaryDirectory(prefix='prism-r16-e2e-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            ext = base / 'ext'
            ext.mkdir()
            engine_root = Path(__file__).resolve().parents[3]
            engine_sha = '1' * 40
            ci_sha = 'a' * 40

            # Set up a minimal synthetic PDK & recipe tree for chip-mode toolchain verification
            recipes_dir = base / 'recipes'
            (recipes_dir / 'pdk').mkdir(parents=True)
            (recipes_dir / 'tools').mkdir(parents=True)
            (recipes_dir / 'pdk/demo-pdk.json').write_text(json.dumps({
                'schema': 'prism.toolchain-recipe/v1',
                'kind': 'pdk',
                'id': 'demo-pdk',
                'license': 'MIT',
                'description': 'Synthetic test PDK',
                'supported_ids': ['generic-demo'],
                'install_root_template': '/opt/prism-pdk/{pdk_id}/{revision}',
                'required_files': ['pdk.marker'],
                'env_vars': {'PDK_ROOT': '{pdk_root}'},
                'spiceinit': [],
                'source': {'type': 'git', 'url': 'https://example.invalid/demo.git', 'pinned_revisions': {'2' * 40: []}},
            }), encoding='utf-8')
            (recipes_dir / 'tools/demo-py.json').write_text(json.dumps({
                'schema': 'prism.toolchain-recipe/v1',
                'kind': 'tool',
                'id': 'demo-py',
                'license': 'PSF',
                'description': 'Python 3 test tool',
                'binary': 'python3',
                'install_root_template': '/opt/prism-tools/{id}/{version}',
                'version_args': ['--version'],
                'version_regex': r'Python\s+([0-9]+\.[0-9]+\.[0-9]+)',
                'smoke_args': ['--version'],
                'releases': [{
                    'version': '3.11.0',
                    'source_type': 'source_tarball',
                    'url': 'https://example.invalid/python.tar.gz',
                    'sha256': '3' * 64,
                }],
            }), encoding='utf-8')
            pdk_base = base / 'pdk_base'
            pdk_ver = pdk_base / 'generic-demo' / ('2' * 40)
            pdk_ver.mkdir(parents=True)
            (pdk_ver / 'pdk.marker').write_text('ok\n', encoding='utf-8')

            info = _make_full_chip_repo(repo, with_integration_gate=True, with_toolchain=True)
            head = str(info['head'])
            models_path = ext / 'prism_models.json'
            models_path.write_text(json.dumps(info['prism']), encoding='utf-8')

            tc_env_patch = {
                'HOME': str(fake_home),
                'PRISM_TOOLCHAIN_RECIPES': str(recipes_dir),
                'PRISM_PDK_BASE': str(pdk_base),
            }
            with patch.dict(os.environ, tc_env_patch), \
                    patch('prism_runtime.release.verify_local', return_value={'ok': True}):
                from tests.rev52_fixture import configure
                head = configure(self, repo, ext, _git)
                # Run L1 & ralplan-evidence (verifies nested write_scope fixtures work too!)
                l1_rep = oracle_runner.run_l1_oracle(repo, head)
                l1_path = ext / 'l1.json'
                l1_path.write_bytes(canonical(l1_rep))
                ev = pre_hg1_runner.run_ralplan_evidence_pass(repo, head)
                self.assertEqual(ev['status'], 'EVIDENCE_READY', ev)

                # Build valid prism.ralplan/v2 + hg1_manifest for HG1 Freeze
                from prism_core.pre_hg1 import synthesize_skipped_intent
                synth_intent = synthesize_skipped_intent(
                    project_name=repo.name,
                    contract=json.loads((repo / 'governance/contract.json').read_text(encoding='utf-8')),
                    budget=pre_hg1_runner.parse_quantities((repo / 'governance/budget.yaml').read_bytes()),
                    floorplan_text=(repo / 'governance/floorplan.yaml').read_text(encoding='utf-8'),
                    plan=json.loads((repo / 'governance/plan.json').read_text(encoding='utf-8')),
                )
                blueprint = {
                    'principles': ['Safety first', 'Measured gates', 'Exact integers'],
                    'decision_drivers': ['Area <= 50000 um2', 'Current <= 500 uA', 'Clean DRC/LVS'],
                    'options': [
                        {'option_id': 'OPT1', 'title': 'Standard RTL', 'pros': ['Simple'], 'cons': ['None'], 'status': 'SELECTED', 'rationale': 'Fits cleanly'},
                        {'option_id': 'OPT2', 'title': 'Custom', 'pros': ['Compact'], 'cons': ['Slow'], 'status': 'RULED_OUT', 'rationale': 'Too complex'},
                    ],
                    'adr': {
                        'decision': 'Use OPT1',
                        'drivers': ['Area', 'Current', 'Clean DRC/LVS'],
                        'alternatives_considered': ['OPT2'],
                        'why_chosen': 'Lowest risk and highest reserve',
                        'consequences': ['Frozen C_if'],
                        'follow_ups': ['Verify I_top'],
                    },
                    'meso_slack_plan': [],
                    'plot_plan': [{'plot_id': 'P1', 'title': 'Gate count', 'kind': 'bar', 'x_axis': 'corner', 'y_axis': 'gates', 'sweeps_planned': 1, 'spec_limit_overlay': 'ok'}],
                    'planned_coverage': [{'test_id': 'T1', 'test': 'func_tb', 'work': 'W_digital', 'planned': 1, 'require_dut_sha256': True, 'note': ''}],
                    'pre_mortem': [
                        {'id': 'PM1', 'category': 'physics_cliff', 'scenario': 'Area over', 'impact': 'Fail', 'mitigation_summary': 'Check DRC', 'mitigation_ref': {'kind': 'work_check', 'work': 'W_digital', 'target': 'drc_clean'}},
                        {'id': 'PM2', 'category': 'reward_hacking', 'scenario': 'Swap DUT', 'impact': 'Cheat', 'mitigation_summary': 'DUT hash lock', 'mitigation_ref': {'kind': 'dut_equivalence', 'work': 'W_digital', 'target': 'require_dut_sha256'}},
                        {'id': 'PM3', 'category': 'reward_hacking', 'scenario': 'TB edit', 'impact': 'Cheat', 'mitigation_summary': 'Tamper lock', 'mitigation_ref': {'kind': 'write_scope_lock', 'work': 'Top', 'target': 'verify_write_scope'}},
                    ],
                    'assumptions_and_exclusions': [],
                }
                ralplan_doc = {
                    'schema': 'prism.ralplan/v2', 'commit_sha': ev['commit_sha'],
                    'selected_iteration': 1, 'reconsideration': 'not_needed', 'oracle_audit_requested': False,
                    'project': synth_intent['project'],
                    'epoch': 1,
                    'intent_sha256': digest(synth_intent),
                    'interview_skipped': True,
                    'max_iterations': 5,
                    'status': 'REVIEW_COMPLETE',
                    'iterations': [
                        {
                            'iteration': 1,
                            'snapshot_sha256': ev['snapshot_sha256'],
                            'planner_blueprint': blueprint,
                            'feasibility_evidence': ev['feasibility_evidence'],
                            'walking_skeleton_evidence': ev['walking_skeleton_evidence'],
                            'challenger_review': {
                                'requires_repo_edit': False,
                                'model': 'google-ai-ultra/gemini-4-carbon:high',
                                'snapshot_sha256': ev['snapshot_sha256'],
                                'verdict': 'PASS',
                                'steelman_summary': 'Feasible and bounded',
                                'work_convergence_ok': True,
                                'concerns': [],
                            },
                            'critic_review': {
                                'requires_repo_edit': False,
                                'model': 'openai-codex/gpt-6.3-astra:high',
                                'snapshot_sha256': ev['snapshot_sha256'],
                                'verdict': 'APPROVE',
                                'p0_loopholes': [],
                                'p1_findings': [],
                                'macro_guards_verified': True,
                                'rationale': 'All controls verified',
                            },
                        }
                    ],
                }
                ralplan_path = ext / 'ralplan.json'
                ralplan_path.write_bytes(canonical(ralplan_doc))
                hg1_dir = ext / 'hg1_dossier'
                hg1_bundle = pre_hg1_runner.compile_hg1_pdr_bundle(
                    root=repo, intent_spec=None, ralplan=ralplan_doc, output_dir=hg1_dir,
                    revision=head, skip_interview=True,
                )
                self.assertTrue(hg1_bundle['ssot']['freeze_allowed'], hg1_bundle['ssot'])
                hg1_manifest_path = hg1_dir / 'hg1_manifest.json'

                def _run_cli(*argv: str) -> tuple[int, dict]:
                    import io
                    from contextlib import redirect_stdout
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = cli.main(list(argv))
                    return rc, json.loads(buf.getvalue())

                # F-22: Register local chip repo without GitHub remote!
                rc, reg = _run_cli(
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--register', '--repo', 'local/r16-test-chip', '--approver', 'alice',
                    '--confirm-register', '--json',
                )
                self.assertEqual(rc, 0, reg)
                self.assertEqual(reg['status'], 'registered')

                # A manifest cannot change deferred verification obligations before signing.
                altered = ext / 'altered-manifest.json'
                altered.write_bytes(canonical({**json.loads(hg1_manifest_path.read_bytes()),
                                               'hg2_closure_items': [{'id': 'different'}]}))
                rc, denied = _run_cli(
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo), '--repo-id', '77',
                    '--engine-root', str(engine_root), '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--inspect', '--l1-report', str(l1_path), '--ralplan', str(ralplan_path),
                    '--hg1-manifest', str(altered), '--skip-interview', '--json',
                )
                self.assertEqual(rc, 2)
                self.assertIn('unbound', denied['error'])

                # F-20: Non-interactive read-only --inspect
                rc, insp = _run_cli(
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--inspect', '--l1-report', str(l1_path),
                    '--ralplan', str(ralplan_path), '--hg1-manifest', str(hg1_manifest_path),
                    '--skip-interview', '--json',
                )
                self.assertEqual(rc, 0, insp)
                self.assertEqual(insp['status'], 'inspect_ready')
                sub_sha = insp['subject_sha256']
                self.assertEqual(len(sub_sha), 64)

                # Approve HG1 using inspected subject_sha256
                rc, appr = _run_cli(
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--decision', 'Approve', '--confirm-subject', sub_sha,
                    '--l1-report', str(l1_path), '--ralplan', str(ralplan_path),
                    '--hg1-manifest', str(hg1_manifest_path), '--skip-interview', '--json',
                )
                self.assertEqual(rc, 0, appr)
                self.assertEqual(appr['status'], 'approved_pending_merge')

                # F-18: Activate v1 HG1 Freeze via CLI (`hg1-trustful --activate` + `hg1-decision --mode chip --status`)
                rc, act = _run_cli(
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--activate', '--json',
                )
                self.assertEqual(rc, 0, act)
                self.assertEqual(act['status'], 'frozen')
                self.assertTrue(act['g1_frozen'])
                self.assertTrue(act['work_released'])

                rc, st = _run_cli(
                    'hg1-decision', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--status', '--json',
                )
                self.assertEqual(rc, 0, st)
                self.assertEqual(st['status'], 'frozen')

                self.stage_publication(l1_rep['measurement'], hg1_manifest_path)
                # F-21 & F-23: Run oracle-dag with verified HG1 Freeze, I_top integration gate, and --artifacts-out
                art_dir = ext / 'archived_artifacts'
                trials = ext / 'trial.jsonl'
                rc, dag_rep = _run_cli(
                    'oracle-dag', '--root', str(repo), '--frozen', head, '--candidate', head,
                    '--repo-id', '77', '--artifacts-out', str(art_dir), '--trial-ledger', str(trials), '--json',
                )
                self.assertEqual(rc, 0, dag_rep)
                self.assertTrue(dag_rep['freeze_verified'])
                self.assertEqual(dag_rep['dag_status']['nodes']['W_digital']['status'], 'Valid')
                self.assertEqual(dag_rep['dag_status']['nodes']['I_top']['status'], 'Valid')
                self.assertIn('I_top', dag_rep['integration_results'])
                self.assertTrue((art_dir / 'artifact_manifest.json').is_file())
                self.assertTrue((art_dir / 'W_digital/dut.gds').is_file())
                self.assertTrue((art_dir / 'I_top/final_gds.gds').is_file())
                self.assertTrue((art_dir / 'I_top/extracted_netlist.spice').is_file())

                dag_report_path = ext / 'dag_report.json'
                dag_report_path.write_bytes(canonical(dag_rep))

                # F-19: Deterministically build HG2 Layer-0 signoff JSON from oracle-dag + archived artifacts
                layer0_path = ext / 'layer0.json'
                rc, l0_out = _run_cli(
                    'hg2-layer0', '--root', str(repo),
                    '--dag-report', str(dag_report_path),
                    '--hg1-manifest', str(hg1_manifest_path),
                    '--artifacts-dir', str(art_dir),
                    '--spent-cpu-minutes', '0',
                    '--output', str(layer0_path), '--json',
                )
                self.assertEqual(rc, 0, l0_out)
                self.assertTrue(l0_out['all_can_tapeout'])
                self.assertEqual(l0_out['verified_archived_artifacts'], 6)
                from tests.test_adversarial_p0_budget import _minimal_gds
                archived = json.loads((art_dir/'artifact_manifest.json').read_bytes())
                measured = {f'{n}/{key}': entry['sha256'] for n, item in archived['nodes'].items()
                            for key, entry in item['files'].items()}
                expected_files = {
                    'W_digital/dut.gds': b'GDS-W_digital-' + (repo/'workspace/cells/W_digital/rtl/sar_ctrl.v').read_bytes(),
                    'I_top/final_gds.gds': _minimal_gds('top'),
                    'I_top/extracted_netlist.spice': b'* TOP PEX NETLIST\n.subckt top vdd vss\n.ends\n',
                    'I_top/top.sch': b'v {xschem version=3.4.5 file_version=1.2}\nN 0 0 1 0 {}',
                    'W_digital/resources.json': json.dumps({'area_um2': 12000, 'idd_ua': 80}, sort_keys=True).encode(),
                }
                cond = json.loads((art_dir/'W_digital/prism_review.json').read_bytes())
                self.assertEqual((cond['node'], cond['candidate_commit'], cond['frozen_commit']), ('W_digital', head, head))
                self.assertEqual({rid: pts['tt']['value'] for rid, pts in cond['requirements'].items()},
                                 {'MUST-01': 12000, 'MUST-02': 80})
                self.assertTrue(all(v['tt']['sha256'] == sha256(expected_files['W_digital/resources.json']).hexdigest()
                                    for v in cond['requirements'].values()))
                expected_files['W_digital/prism_review.json'] = json.dumps(cond, sort_keys=True).encode()
                self.assertEqual(measured, {key: sha256(data).hexdigest() for key, data in expected_files.items()})
                for key, payload in expected_files.items():
                    self.assertEqual((art_dir/key).read_bytes(), payload)
                expected_gds_sha = sha256((art_dir / 'I_top/final_gds.gds').read_bytes()).hexdigest()
                self.assertEqual(l0_out['layer0']['tapeout_artifacts']['final_gds_sha256'], expected_gds_sha)

                self.assertTrue(trials.stat().st_size)
                sidecar = ext / 'trial.jsonl.budget.json'
                marker = ext / 'trial.jsonl.budget.json.lock'
                marker_before = marker.read_bytes()
                hg2_chip.build_layer0_from_dag(
                    repo, dag_report_path, hg1_manifest_path, artifacts_dir=art_dir, budget_ledger=ext/"epoch.json", trial_ledger=trials,
                    spent_cpu_minutes=0,
                )
                self.assertEqual(marker_before, marker.read_bytes())
                sidecar.unlink()
                with self.assertRaisesRegex(ValueError, 'unverified'):
                    hg2_chip.build_layer0_from_dag(
                        repo, dag_report_path, hg1_manifest_path, artifacts_dir=art_dir, trial_ledger=trials,
                        spent_cpu_minutes=0,
                    )
                self.assertEqual(marker_before, marker.read_bytes())
                marker.unlink()  # Legacy ledgers also require an intact sidecar. Reading never creates a lock.
                with self.assertRaisesRegex(ValueError, 'unverified'):
                    hg2_chip.build_layer0_from_dag(
                        repo, dag_report_path, hg1_manifest_path, artifacts_dir=art_dir, trial_ledger=trials,
                        spent_cpu_minutes=0,
                    )
                self.assertFalse(marker.exists())

                # Build Layer-1 Reviewer audit (with 1 waivable P1 W-01) and run hg2-dossier
                audit_doc = {
                    'schema': 'prism.hg2-reviewer-audit/v1',
                    'candidate_id': l0_out['layer0']['candidate_id'],
                    'reviewer_model': 'openai-codex/gpt-6.3-astra:high',
                    'verdict': 'ESCALATE_WITH_WAIVERS',
                    'integrity_checks': {
                        'hg1_oracle_intact': True,
                        'test_conditions_valid': True,
                        'physical_sanity_ok': True,
                        'no_margin_cliff': True,
                    },
                    'findings': [
                        {
                            'id': 'F-01',
                            'severity': 'P1',
                            'node': 'I_top',
                            'category': 'package_model',
                            'evidence_ref': 'I_top#top_pex_sim',
                            'summary': 'Bondwire inductance modeled parametrically',
                            'waiver_id': 'W-01',
                        },
                    ],
                    'waivers': [
                        {
                            'id': 'W-01',
                            'source': 'I_top',
                            'rule': 'Package parasitics',
                            'impact': 'Minor ringing margin',
                            'reviewer_assessment': 'ACCEPTABLE_WITH_CAUTION',
                        },
                    ],
                    'recommendation': 'APPROVE_WITH_WAIVER',
                    'rationale': 'All Layer-0 gates passed; one minor waiver',
                }
                audit_path = ext / 'audit.json'
                audit_path.write_bytes(canonical(audit_doc))
                hg2_dir = ext / 'hg2_dossier'
                rc, h2_doc = _run_cli(
                    'hg2-dossier', '--layer0', str(layer0_path),
                    '--audit', str(audit_path), '--models', str(models_path),
                    '--output', str(hg2_dir), '--json',
                )
                self.assertEqual(rc, 0, h2_doc)
                self.assertEqual(h2_doc['escalation_state'], 'READY_WITH_WAIVERS')
                hg2_manifest_path = hg2_dir / 'hg2_manifest.json'

                from tests.rev52_fixture import install_controller
                audit_path = install_controller(self, repo, ext, l0_out['layer0'], hg1_manifest_path,
                                                engine_sha, ci_sha, audit_doc)
                # F-24: HG2 --inspect preflight (with mandatory --dag-report + --hg1-manifest)
                rc, h2_insp = _run_cli(
                    'hg2-decision', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--layer0', str(layer0_path), '--audit', str(audit_path),
                    '--models', str(models_path), '--hg2-manifest', str(hg2_manifest_path),
                    '--dag-report', str(dag_report_path), '--hg1-manifest', str(hg1_manifest_path),
                    '--artifacts-dir', str(art_dir), '--inspect', '--json',
                )
                self.assertEqual(rc, 0, h2_insp)
                self.assertEqual(h2_insp['status'], 'hg2_preflight_ready')
                self.assertEqual(h2_insp['required_waiver_ids'], ['W-01'])
                self.assertFalse(h2_insp['decision_matrix']['APPROVE_TAPEOUT']['unsigned_allowed'])
                self.assertFalse(h2_insp['decision_matrix']['APPROVE_TAPEOUT']['signed_without_waivers_allowed'])
                self.assertTrue(h2_insp['decision_matrix']['APPROVE_TAPEOUT']['signed_with_required_waivers_allowed'])
                h2_sub_sha = h2_insp['subject_sha256']

                # F-24: Missing required waiver must fail closed!
                rc, h2_fail = _run_cli(
                    'hg2-decision', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--layer0', str(layer0_path), '--audit', str(audit_path),
                    '--models', str(models_path), '--hg2-manifest', str(hg2_manifest_path),
                    '--dag-report', str(dag_report_path), '--hg1-manifest', str(hg1_manifest_path),
                    '--artifacts-dir', str(art_dir),
                    '--decision', 'APPROVE_TAPEOUT', '--confirm-subject', h2_sub_sha, '--json',
                )
                self.assertEqual(rc, 2)
                self.assertIn('rejected by Layer-2 kernel', h2_fail['error'])

                # F-24: Record signed APPROVE_TAPEOUT with W-01 accepted
                rc, h2_rec = _run_cli(
                    'hg2-decision', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--layer0', str(layer0_path), '--audit', str(audit_path),
                    '--models', str(models_path), '--hg2-manifest', str(hg2_manifest_path),
                    '--dag-report', str(dag_report_path), '--hg1-manifest', str(hg1_manifest_path),
                    '--artifacts-dir', str(art_dir),
                    '--decision', 'APPROVE_TAPEOUT', '--accept-waiver', 'W-01',
                    '--confirm-subject', h2_sub_sha, '--json',
                )
                self.assertEqual(rc, 0, h2_rec)
                self.assertEqual(h2_rec['status'], 'hg2_recorded')
                self.assertEqual(h2_rec['accepted_waiver_ids'], ['W-01'])
                self.assertFalse(h2_rec['can_ship'])

                # F-24: Post-signing pre-ship verification (trustful = rehearsal verified, can_ship stays False)
                rc, preship = _run_cli(
                    'hg2-decision', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--layer0', str(layer0_path), '--audit', str(audit_path),
                    '--models', str(models_path), '--hg2-manifest', str(hg2_manifest_path),
                    '--dag-report', str(dag_report_path), '--hg1-manifest', str(hg1_manifest_path),
                    '--artifacts-dir', str(art_dir), '--verify-preship', '--json',
                )
                self.assertEqual(rc, 0, preship)
                self.assertEqual(preship['status'], 'trustful_rehearsal_verified')
                self.assertTrue(preship['signature_verified'])
                self.assertTrue(preship['rehearsal_preship_ok'])
                self.assertFalse(preship['can_ship'])
                self.assertEqual(preship['verified_archived_artifacts'], len(expected_files))

                # F-23/F-24: Tampering an archived GDS on disk fails pre-ship immediately!
                (art_dir / 'I_top/final_gds.gds').write_bytes(b'TAMPERED')
                with self.assertRaises(ValueError):
                    hg2_chip.verify_archived_artifacts(art_dir, chip_root=repo)
                rc, tamper_err = _run_cli(
                    'hg2-decision', '--mode', 'chip', '--root', str(repo),
                    '--repo-id', '77', '--engine-root', str(engine_root),
                    '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--layer0', str(layer0_path), '--audit', str(audit_path),
                    '--models', str(models_path), '--hg2-manifest', str(hg2_manifest_path),
                    '--dag-report', str(dag_report_path), '--hg1-manifest', str(hg1_manifest_path),
                    '--artifacts-dir', str(art_dir), '--verify-preship', '--json',
                )
                self.assertEqual(rc, 2)
                self.assertIn('tampered on disk', tamper_err['error'])

    def test_f21_without_integration_gate_preserves_unverified(self):
        with TemporaryDirectory(prefix='prism-f21-none-', dir='/tmp') as td:
            repo = Path(td) / 'chip'
            repo.mkdir()
            info = _make_full_chip_repo(repo, with_integration_gate=False)
            head = str(info['head'])
            rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True)
            self.assertEqual(rep['dag_status']['nodes']['W_digital']['status'], 'Valid')
            self.assertEqual(rep['dag_status']['nodes']['I_top']['status'], 'Unverified')
            self.assertEqual(rep['dag_status']['nodes']['I_top']['reasons'], ['ready_for_top_signoff'])

    def test_r17_contract_float_reported_as_contract_error_not_toolchain_failure(self):
        with TemporaryDirectory(prefix='prism-r17-float-', dir='/tmp') as td:
            repo = Path(td) / 'chip'
            repo.mkdir()
            _make_full_chip_repo(repo, with_integration_gate=False, with_toolchain=True)
            # Inject a floating-point value (e.g. 0.5 seconds) into governance/contract.json
            (repo / 'governance/contract.json').write_text(
                json.dumps({'schema': 'prism.contract/v1', 'pdk': 'generic-demo', 'startup_sec': 0.5}) + '\n',
                encoding='utf-8',
            )
            _git(repo, 'add', 'governance/contract.json')
            _git(repo, 'commit', '-m', 'add float to contract')
            head = _git(repo, 'rev-parse', 'HEAD')

            ev = pre_hg1_runner.run_ralplan_evidence_pass(repo, head)
            self.assertEqual(ev['status'], 'MECHANICAL_BLOCKED')
            codes = [r['code'] for r in ev['blocked_reasons']]
            self.assertEqual(codes, ['CONTRACT_JSON_INVALID'])
            self.assertNotIn('TOOLCHAIN_MISSING_OR_MISMATCH', codes)
            self.assertEqual(ev['blocked_reasons'][0]['target'], 'governance/contract.json')
            self.assertEqual(ev['walking_skeleton_evidence']['l1_blockers'], ['contract_json_invalid'])
            self.assertNotIn('toolchain_check', ev)

            # Direct toolchain_runner check also attributes error clearly to governance/contract.json
            with self.assertRaises(ValueError) as ctx:
                toolchain_runner.check_toolchain(repo)
            self.assertIn('governance/contract.json', str(ctx.exception))
            self.assertIn('no floats', str(ctx.exception))
            self.assertIn('scaled integer units', str(ctx.exception))

    def test_r18_zero_hardcoded_dollar_displays_in_ui_and_reports(self):
        import re
        runtime_dir = Path(__file__).resolve().parents[1] / 'prism_runtime'
        py_dollar_pat = re.compile(r'(\$[0-9]|[\+\-]\$|USD 換算|\$\{yv|\$\{regrets|def _usd\()')
        for rel in ('review_sheet.py', 'brief.py', 'signoff_plots.py'):
            txt = (runtime_dir / rel).read_text(encoding='utf-8')
            self.assertIsNone(py_dollar_pat.search(txt), f'Found hardcoded dollar currency display in {rel}')
        js_txt = (runtime_dir / 'dashboard_assets/app.js').read_text(encoding='utf-8')
        js_dollar_pat = re.compile(r"(fmtUsd|現在停止損失 \$|'USD'|\"USD\"|'\+\$'|'-\$'|\"\+\$\"|\"-\$\")")
        self.assertIsNone(js_dollar_pat.search(js_txt), 'Found hardcoded dollar currency display in app.js')
        # Verify SVG uncertainty/regret chart renders index points (pts), never $ or USD
        from prism_runtime.signoff_plots import render_uncertainty_regret_svg
        svg = render_uncertainty_regret_svg({
            'uncertainty_trajectory': [
                {'trial_id': 'T1', 'result': 'Fail', 'posterior_mean_ppm': -50_000, 'uncertainty_std_ppm': 120_000, 'expected_regret_points': 450_000},
                {'trial_id': 'T2', 'result': 'Pass', 'posterior_mean_ppm': 180_000, 'uncertainty_std_ppm': 40_000, 'expected_regret_points': 12_000},
            ],
            'decision': {'recommended_transition': 'STOP_AND_SHIP'},
        })
        self.assertIn('pts', svg)
        self.assertNotIn('$', svg)
        self.assertNotIn('USD', svg)

    def test_r19_oracle_work_patch_and_hg1_decision_activate_commit(self):
        """P1 fixes: public hg1-decision --mode chip --activate [--commit] and oracle-work --patch."""
        import io
        from contextlib import redirect_stdout
        with TemporaryDirectory(prefix='prism-r19-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            ext = base / 'ext'
            ext.mkdir()
            engine_root = Path(__file__).resolve().parents[3]
            engine_sha = '1' * 40
            ci_sha = 'a' * 40

            recipes_dir = base / 'recipes'
            (recipes_dir / 'pdk').mkdir(parents=True)
            (recipes_dir / 'tools').mkdir(parents=True)
            (recipes_dir / 'pdk/demo-pdk.json').write_text(json.dumps({
                'schema': 'prism.toolchain-recipe/v1',
                'kind': 'pdk',
                'id': 'demo-pdk',
                'license': 'MIT',
                'description': 'Synthetic test PDK',
                'supported_ids': ['generic-demo'],
                'install_root_template': '/opt/prism-pdk/{pdk_id}/{revision}',
                'required_files': ['pdk.marker'],
                'env_vars': {'PDK_ROOT': '{pdk_root}'},
                'spiceinit': [],
                'source': {'type': 'git', 'url': 'https://example.invalid/demo.git', 'pinned_revisions': {'2' * 40: []}},
            }), encoding='utf-8')
            (recipes_dir / 'tools/demo-py.json').write_text(json.dumps({
                'schema': 'prism.toolchain-recipe/v1',
                'kind': 'tool',
                'id': 'demo-py',
                'license': 'PSF',
                'description': 'Python 3 test tool',
                'binary': 'python3',
                'install_root_template': '/opt/prism-tools/{id}/{version}',
                'version_args': ['--version'],
                'version_regex': r'Python\s+([0-9]+\.[0-9]+\.[0-9]+)',
                'smoke_args': ['--version'],
                'releases': [{
                    'version': '3.11.0',
                    'source_type': 'source_tarball',
                    'url': 'https://example.invalid/python.tar.gz',
                    'sha256': '3' * 64,
                }],
            }), encoding='utf-8')
            pdk_base = base / 'pdk_base'
            pdk_ver = pdk_base / 'generic-demo' / ('2' * 40)
            pdk_ver.mkdir(parents=True)
            (pdk_ver / 'pdk.marker').write_text('ok\n', encoding='utf-8')

            _make_full_chip_repo(repo, with_integration_gate=False, with_toolchain=True)
            # Start with a failing W_digital design so Stage 1 fails and --patch fixes it cleanly
            (repo / 'workspace/cells/W_digital/rtl/sar_ctrl.v').write_text('module broken(); endmodule\n', encoding='utf-8')
            (repo / 'workspace/cells/W_digital/design.json').write_text(
                json.dumps({'ok': False, 'area_um2': 12000, 'idd_ua': 80}) + '\n',
                encoding='utf-8',
            )
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'initial failing W_digital before freeze')
            head = _git(repo, 'rev-parse', 'HEAD')

            def run_cli(argv: list[str], *, stdin_text: str | None = None) -> tuple[int, dict]:
                buf = io.StringIO()
                old_stdin = cli.sys.stdin
                if stdin_text is not None:
                    cli.sys.stdin = type(
                        '_FakeStdin', (), {'buffer': io.BytesIO(stdin_text.encode('utf-8'))},
                    )()
                try:
                    with redirect_stdout(buf):
                        rc = cli.main(argv)
                finally:
                    cli.sys.stdin = old_stdin
                return rc, json.loads(buf.getvalue())

            tc_env_patch = {
                'HOME': str(fake_home),
                'PRISM_TOOLCHAIN_RECIPES': str(recipes_dir),
                'PRISM_PDK_BASE': str(pdk_base),
            }
            with (
                patch.dict(os.environ, tc_env_patch),
                patch('prism_runtime.release.verify_local', return_value={'ok': True}),
                patch('prism_runtime.trustful._operator', return_value=None),
            ):
                from tests.rev52_fixture import configure
                head = configure(self, repo, ext, _git)
                # 1. Pre-HG1 L1 + ralplan + hg1-dossier
                l1 = oracle_runner.run_l1_oracle(repo, head)
                l1_path = ext / 'l1.json'
                l1_path.write_text(canonical(l1).decode('utf-8'), encoding='utf-8')
                ev = pre_hg1_runner.run_ralplan_evidence_pass(repo, head)
                self.assertEqual(ev['status'], 'EVIDENCE_READY', ev)
                from prism_core.pre_hg1 import synthesize_skipped_intent
                synth_intent = synthesize_skipped_intent(
                    project_name=repo.name,
                    contract=json.loads((repo / 'governance/contract.json').read_text(encoding='utf-8')),
                    budget=pre_hg1_runner.parse_quantities((repo / 'governance/budget.yaml').read_bytes()),
                    floorplan_text=(repo / 'governance/floorplan.yaml').read_text(encoding='utf-8'),
                    plan=json.loads((repo / 'governance/plan.json').read_text(encoding='utf-8')),
                )
                ralplan = {
                    'schema': 'prism.ralplan/v2', 'commit_sha': ev['commit_sha'],
                    'selected_iteration': 1, 'reconsideration': 'not_needed', 'oracle_audit_requested': False,
                    'project': synth_intent['project'],
                    'epoch': 1,
                    'intent_sha256': digest(synth_intent),
                    'interview_skipped': True,
                    'max_iterations': 5,
                    'status': 'REVIEW_COMPLETE',
                    'iterations': [{
                        'iteration': 1,
                        'snapshot_sha256': ev['snapshot_sha256'],
                        'planner_blueprint': {
                            'principles': ['Preserve >=15% reserve', 'Keep write_scope strict', 'Use real oracles'],
                            'decision_drivers': ['Area <= 50000', 'Current <= 500', 'Clean RTL/DRC/LVS'],
                            'options': [
                                {'option_id': 'OPT1', 'title': 'Standard RTL', 'pros': ['Low area'], 'cons': ['None'],
                                 'status': 'SELECTED', 'rationale': 'Fits reserve'},
                                {'option_id': 'OPT2', 'title': 'Custom', 'pros': ['Fast'], 'cons': ['Complex'],
                                 'status': 'RULED_OUT', 'rationale': 'Not needed'},
                            ],
                            'adr': {'decision': 'OPT1', 'drivers': ['Area'], 'alternatives_considered': ['OPT2'],
                                    'why_chosen': 'Lowest risk', 'consequences': ['Need RTL fix'], 'follow_ups': []},
                            'meso_slack_plan': [],
                            'plot_plan': [{'plot_id': 'P1', 'title': 'RTL', 'kind': 'table', 'x_axis': 'corner',
                                           'y_axis': 'pass', 'sweeps_planned': 1, 'spec_limit_overlay': 'all Pass'}],
                            'planned_coverage': [{'test_id': 'T1', 'test': 'func_tb', 'work': 'W_digital',
                                                  'planned': 1, 'require_dut_sha256': True, 'note': ''}],
                            'pre_mortem': [
                                {'id': 'PM1', 'category': 'physics_cliff', 'scenario': 'Area grows', 'impact': 'Fail',
                                 'mitigation_summary': 'Check DRC', 'mitigation_ref': {'kind': 'work_check', 'work': 'W_digital', 'target': 'drc_clean'}},
                                {'id': 'PM2', 'category': 'reward_hacking', 'scenario': 'Swap DUT', 'impact': 'Cheat',
                                 'mitigation_summary': 'DUT hash lock', 'mitigation_ref': {'kind': 'dut_equivalence', 'work': 'W_digital', 'target': 'require_dut_sha256'}},
                                {'id': 'PM3', 'category': 'reward_hacking', 'scenario': 'TB edit', 'impact': 'Cheat',
                                 'mitigation_summary': 'Tamper lock', 'mitigation_ref': {'kind': 'write_scope_lock', 'work': 'Top', 'target': 'verify_write_scope'}},
                            ],
                            'assumptions_and_exclusions': [],
                        },
                        'feasibility_evidence': ev['feasibility_evidence'],
                        'walking_skeleton_evidence': ev['walking_skeleton_evidence'],
                        'challenger_review': {
                            'requires_repo_edit': False,
                            'model': 'google-ai-ultra/gemini-4-carbon:high',
                            'snapshot_sha256': ev['snapshot_sha256'],
                            'verdict': 'PASS',
                            'steelman_summary': 'Feasible with 70% reserve',
                            'work_convergence_ok': True,
                            'concerns': [],
                        },
                        'critic_review': {
                            'requires_repo_edit': False,
                            'model': 'openai-codex/gpt-6.3-astra:high',
                            'snapshot_sha256': ev['snapshot_sha256'],
                            'verdict': 'APPROVE',
                            'p0_loopholes': [],
                            'p1_findings': [],
                            'macro_guards_verified': True,
                            'rationale': 'All controls verified',
                        },
                    }],
                }
                rp_path = ext / 'ralplan.json'
                rp_path.write_text(canonical(ralplan).decode('utf-8'), encoding='utf-8')
                hg1_dir = ext / 'hg1'
                rc_dos, _ = run_cli([
                    'hg1-dossier', '--root', str(repo), '--skip-interview',
                    '--ralplan', str(rp_path), '--output', str(hg1_dir), '--json',
                ])
                self.assertEqual(rc_dos, 0)
                hm_path = hg1_dir / 'hg1_manifest.json'

                # 2. Register, Approve, and ACTIVATE via public CLI `hg1-decision --mode chip --activate --commit`
                rc_reg, _ = run_cli([
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo), '--repo-id', '77',
                    '--engine-root', str(engine_root), '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--register', '--repo', 'local/r19-chip', '--approver', 'tester', '--confirm-register', '--json',
                ])
                self.assertEqual(rc_reg, 0)
                rc_ins, ins_doc = run_cli([
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo), '--repo-id', '77',
                    '--engine-root', str(engine_root), '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--inspect', '--l1-report', str(l1_path), '--ralplan', str(rp_path),
                    '--hg1-manifest', str(hm_path), '--skip-interview', '--json',
                ])
                self.assertEqual(rc_ins, 0)
                rc_app, _ = run_cli([
                    'hg1-trustful', '--mode', 'chip', '--root', str(repo), '--repo-id', '77',
                    '--engine-root', str(engine_root), '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--decision', 'Approve', '--confirm-subject', ins_doc['subject_sha256'],
                    '--l1-report', str(l1_path), '--ralplan', str(rp_path),
                    '--hg1-manifest', str(hm_path), '--skip-interview', '--json',
                ])
                self.assertEqual(rc_app, 0, _)

                rc_act, act_doc = run_cli([
                    'hg1-decision', '--mode', 'chip', '--root', str(repo), '--repo-id', '77',
                    '--engine-root', str(engine_root), '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--activate', '--commit', head, '--json',
                ])
                self.assertEqual(rc_act, 0, act_doc)
                self.assertEqual(act_doc['status'], 'frozen')
                self.assertTrue(act_doc['g1_frozen'])
                self.assertTrue(act_doc['work_released'])

                self.stage_publication(l1['measurement'], hm_path)
                rc_st, st_doc = run_cli([
                    'hg1-decision', '--mode', 'chip', '--root', str(repo), '--repo-id', '77',
                    '--engine-root', str(engine_root), '--engine-sha', engine_sha, '--ci-sha', ci_sha,
                    '--status', '--commit', head, '--json',
                ])
                self.assertEqual(rc_st, 0, st_doc)
                self.assertTrue(st_doc['freeze_verified'])

                # 3. Stage 1 oracle-work fails on frozen HEAD; then `--patch -` fixes it in an isolated commit!
                rc_s1, s1_doc = run_cli([
                    'oracle-work', '--root', str(repo), '--frozen', head, '--candidate', head,
                    '--work', 'W_digital', '--repo-id', '77', '--json',
                ])
                self.assertEqual(rc_s1, 1)
                self.assertEqual(s1_doc['gate']['result'], 'Fail')
                self.assertTrue(s1_doc['freeze_verified'])

                # 3a. Out-of-scope patch is rejected fail-closed
                evil_patch = {
                    'work': 'W_digital',
                    'files': [{'path': 'verify/run_work.py', 'content': 'print("hack")'}],
                    'rationale': 'attempt to edit oracle',
                }
                rc_evil, evil_doc = run_cli([
                    'oracle-work', '--root', str(repo), '--frozen', head, '--candidate', head,
                    '--work', 'W_digital', '--repo-id', '77', '--patch', '-', '--json',
                ], stdin_text=json.dumps(evil_patch))
                self.assertEqual(rc_evil, 2)
                self.assertEqual(evil_doc['result'], 'Blocked')

                # 3b. Unchanged patch is rejected fail-closed
                noop_patch = {
                    'work': 'W_digital',
                    'files': [{'path': 'workspace/cells/W_digital/rtl/sar_ctrl.v', 'content': 'module broken(); endmodule\n'}],
                    'rationale': 'no change',
                }
                rc_noop, noop_doc = run_cli([
                    'oracle-work', '--root', str(repo), '--frozen', head, '--candidate', head,
                    '--work', 'W_digital', '--repo-id', '77', '--patch', '-', '--json',
                ], stdin_text=json.dumps(noop_patch))
                self.assertEqual(rc_noop, 2)
                self.assertIn('unchanged work_design_patch', noop_doc['error'])

                # 3c. Valid multi-file nested write_scope patch materializes isolated commit and PASSES!
                fix_patch = {
                    'work': 'W_digital',
                    'files': [
                        {'path': 'workspace/cells/W_digital/rtl/sar_ctrl.v', 'content': 'module sar_ctrl(); endmodule\n'},
                        {'path': 'workspace/cells/W_digital/design.json',
                         'content': json.dumps({'ok': True, 'area_um2': 12000, 'idd_ua': 80}) + '\n'},
                    ],
                    'rationale': 'Implement sar_ctrl module and mark ok=true inside W_digital write_scope',
                }
                rc_fix, fix_doc = run_cli([
                    'oracle-work', '--root', str(repo), '--frozen', head, '--candidate', head,
                    '--work', 'W_digital', '--repo-id', '77', '--patch', '-', '--json',
                ], stdin_text=json.dumps(fix_patch))
                self.assertEqual(rc_fix, 0, fix_doc)
                self.assertEqual(fix_doc['gate']['result'], 'Pass')
                self.assertEqual(fix_doc['parent_commit'], head)
                self.assertNotEqual(fix_doc['candidate_commit'], head)
                self.assertEqual(len(fix_doc['patch_sha256']), 64)
                # Working tree and HEAD must remain 100% untouched!
                self.assertEqual(_git(repo, 'rev-parse', 'HEAD'), head)
                self.assertEqual(_git(repo, 'status', '--porcelain'), '')
                # Materialized commit is a real Git object that can be re-evaluated directly
                rc_re, re_doc = run_cli([
                    'oracle-work', '--root', str(repo), '--frozen', head, '--candidate', fix_doc['candidate_commit'],
                    '--work', 'W_digital', '--repo-id', '77', '--json',
                ])
                self.assertEqual(rc_re, 0, re_doc)
                self.assertEqual(re_doc['gate']['result'], 'Pass')
                from tests.rev52_fixture import exercise_generations
                exercise_generations(self, repo, ext, _git, run_cli, head, fix_doc['candidate_commit'], hm_path)


if __name__ == '__main__':
    unittest.main()
