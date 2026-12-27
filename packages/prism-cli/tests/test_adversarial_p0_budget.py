"""Independent adversarial corpus for r21 P0-01..P0-06 and P1-05 (W1-L1).

Every test synthesizes its own disposable data under ``TemporaryDirectory`` and
compares a known-good baseline against a one-element mutation matching the frozen
contracts C02..C05. No binary fixtures, real EDA tools, or external network calls
are required.
"""
from __future__ import annotations

from contextlib import redirect_stdout
import copy
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest

import yaml

from prism_core import dac_submission as tt_policy
from prism_core.canonical import canonical
from prism_core.dag import compile_dag
from prism_core.evidence_graph import compile_evidence_graph, project_view
from prism_core.hg2_dossier import (
    build_chip_layer0_signoff,
    evaluate_compute_budget_compliance,
)
from prism_core.plan import PLAN_PATH, validate_plan
from prism_core.tt_evidence import build_tt_evidence_bundle
from prism_core.tt_shuttle import resolve_precheck_revision
from prism_runtime import cli, hg2_chip, oracle_runner
from prism_runtime.documents import parse_dag, parse_json, parse_quantities
from prism_runtime.git_snapshot import Revision
from prism_runtime.tt_archive import pack
from prism_runtime.tt_chip import inspect_gds_top_cells
from prism_runtime.tt_xml import validate_precheck_xml


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        'GIT_AUTHOR_NAME': 'PRISM Test',
        'GIT_AUTHOR_EMAIL': 'test@example.invalid',
        'GIT_COMMITTER_NAME': 'PRISM Test',
        'GIT_COMMITTER_EMAIL': 'test@example.invalid',
    }
    return subprocess.run(
        ['git', '-C', str(cwd), *args],
        env=env, capture_output=True, text=True, check=True,
    ).stdout.strip()


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, json.loads(buf.getvalue())


def _minimal_gds(top_cell: str, *, subcells: tuple[str, ...] = (), extra_tops: tuple[str, ...] = ()) -> bytes:
    """Synthesize a minimal valid GDSII stream with one optional referenced subcell set."""
    def _rec(tag: int, payload: bytes = b'') -> bytes:
        return struct.pack('>HH', 4 + len(payload), tag) + payload

    def _str(tag: int, text: str) -> bytes:
        raw = text.encode('ascii')
        if len(raw) % 2:
            raw += b'\x00'
        return _rec(tag, raw)

    ts = b'\x00' * 24
    parts = [
        _rec(0x0002, struct.pack('>H', 600)),
        _rec(0x0102, ts),
        _str(0x0206, 'PRISMLIB'),
        _rec(0x0305, b'\x00' * 16),
    ]
    for sub in subcells:
        parts.extend([_rec(0x0502, ts), _str(0x0606, sub), _rec(0x0700)])
    parts.extend([_rec(0x0502, ts), _str(0x0606, top_cell)])
    for sub in subcells:
        parts.extend([_rec(0x0A00), _str(0x1206, sub), _rec(0x1003, b'\x00' * 8), _rec(0x1100)])
    parts.append(_rec(0x0700))
    for extra in extra_tops:
        parts.extend([_rec(0x0502, ts), _str(0x0606, extra), _rec(0x0700)])
    parts.append(_rec(0x0400))
    return b''.join(parts)


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding='utf-8')


def _make_chip_repo(root: Path, *, emit_artifacts: bool = True) -> dict:
    """Create a disposable chip repo with a frozen-style governance/plan and oracle scripts."""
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
      - workspace/cells/W_digital/rtl/core.v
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
    plan_doc = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': ['W_digital'], 'integration_nodes': ['I_top']},
        'atomic_gates': {
            'W_digital': {
                'oracle_cmd': 'verify/run_work.py',
                'recipe': 'dig/v1',
                'testbench': 'verify/run_work.py',
                'corners': ['tt'],
                'required_checks': ['func_tb', 'drc_clean', 'lvs_clean'],
                'budget_axes': ['area_um2', 'idd_ua'],
            },
        },
        'subagent_tasks': {
            'W_digital': {
                'write_scope': [
                    'workspace/cells/W_digital/rtl/core.v',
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
            'billing_mode': 'subscription',
            'hard_cap_usd_cents': 1000,
            'max_tokens': 500000,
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
        'integration_gate': {
            'node': 'I_top',
            'oracle_cmd': 'verify/run_integration.py',
            'recipe': 'top/v1',
            'corners': ['tt'],
            'required_checks': ['top_drc', 'top_lvs', 'top_pex_sim'],
        },
    }
    contract_doc = {
        'schema': 'prism.contract/v1',
        'chip_name': 'adversarial-demo',
        'pdk': 'generic-demo',
        'must': {'max_area_um2': 50000, 'max_idd_ua': 500},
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
    work_art_block = """
gds_bytes = b"WORK-GDS-" + rtl.encode("utf-8")
gds_sha = hashlib.sha256(gds_bytes).hexdigest()
if art_dir:
    (Path(art_dir) / "dut.gds").write_bytes(gds_bytes)
arts = {"dut": gds_sha, "dut.gds": gds_sha}
""" if emit_artifacts else 'arts = {}\n'
    run_work_py = f"""import hashlib, json, os
from pathlib import Path
rtl = Path("workspace/cells/W_digital/rtl/core.v").read_text(encoding="utf-8")
cfg = json.loads(Path("workspace/cells/W_digital/design.json").read_text(encoding="utf-8"))
ok = ("module core" in rtl) and (cfg.get("ok") is True)
art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")
{work_art_block}
print(json.dumps({{
  "schema": "prism.work-measurement/v1",
  "work": "W_digital",
  "recipe": "dig/v1",
  "corners": ["tt"],
  "checks": {{"func_tb": "Pass" if ok else "Fail", "drc_clean": "Pass" if ok else "Fail", "lvs_clean": "Pass" if ok else "Fail"}},
  "metrics": {{"gates": 10}},
  "budget_usage": {{"area_um2": int(cfg.get("area_um2", 12000)), "idd_ua": int(cfg.get("idd_ua", 80))}},
  "artifacts": arts,
  "published_ports": {{"rtl": {{"pins": 4}}}}
}}))
"""
    integ_art_block = """
gds_bytes = b"TOP-GDS-" + rtl.encode("utf-8")
pex_bytes = b"* TOP PEX\\n.subckt top vdd vss\\n.ends\\n"
gds_sha = hashlib.sha256(gds_bytes).hexdigest()
pex_sha = hashlib.sha256(pex_bytes).hexdigest()
if art_dir:
    (Path(art_dir) / "final_gds.gds").write_bytes(gds_bytes)
    (Path(art_dir) / "extracted_netlist.spice").write_bytes(pex_bytes)
arts = {"final_gds": gds_sha, "extracted_netlist": pex_sha}
""" if emit_artifacts else 'arts = {}\n'
    run_integ_py = f"""import hashlib, json, os
from pathlib import Path
rtl = Path("workspace/cells/W_digital/rtl/core.v").read_text(encoding="utf-8")
ok = "module core" in rtl
art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")
{integ_art_block}
print(json.dumps({{
  "schema": "prism.integration-measurement/v1",
  "node": "I_top",
  "recipe": "top/v1",
  "corners": ["tt"],
  "checks": {{"top_drc": "Pass" if ok else "Fail", "top_lvs": "Pass" if ok else "Fail", "top_pex_sim": "Pass" if ok else "Fail"}},
  "metrics": {{"top_area_um2": 14000}},
  "artifacts": arts
}}))
"""
    _git(root, 'init', '-b', 'main')
    _git(root, 'remote', 'add', 'origin', 'https://github.com/eleva4890/adversarial-demo-chip.git')
    _write_files(root, {
        'prism.json': json.dumps(prism_doc, indent=2) + '\n',
        'governance/dag.yaml': dag_yaml,
        'governance/budget.yaml': budget_yaml,
        'governance/plan.json': json.dumps(plan_doc, indent=2) + '\n',
        'governance/contract.json': json.dumps(contract_doc, indent=2) + '\n',
        'governance/floorplan.yaml': 'die_um: [200, 250]\nregions_um:\n  W_digital: [0, 0, 150, 200]\n',
        'verify/run_feasibility.py': 'print("{}")\n',
        'verify/run_l1.py': 'print("{}")\n',
        'verify/run_work.py': run_work_py,
        'verify/run_integration.py': run_integ_py,
        'workspace/cells/W_digital/rtl/core.v': 'module core(); endmodule\n',
        'workspace/cells/W_digital/design.json': json.dumps({'ok': True, 'area_um2': 12000, 'idd_ua': 80}) + '\n',
    })
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', 'init adversarial chip')
    return {'head': _git(root, 'rev-parse', 'HEAD'), 'plan': plan_doc, 'prism': prism_doc}


def _run_dag_with_report(repo: Path, head: str, base: Path, *, artifacts_out: Path | None = None):
    dag_rep = oracle_runner.run_chip_dag(
        repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=artifacts_out,
    )
    dag_rep['freeze_verified'] = True
    hg1_m = {
        'schema': 'prism.hg1-manifest/v1',
        'project': 'adversarial-demo',
        'epoch': 1,
        'commit_sha': head,
        'plan_sha256': dag_rep['plan_sha256'],
    }
    dag_p = base / 'dag.json'
    hg1_p = base / 'hg1.json'
    dag_p.write_bytes(canonical(dag_rep))
    hg1_p.write_bytes(canonical(hg1_m))
    return dag_rep, hg1_m, dag_p, hg1_p


def _pinout_base(*, ua: dict[int, str] | None = None) -> dict[str, str]:
    out = {}
    for bank in ('ui', 'uo', 'uio'):
        for i in range(8):
            out[f'{bank}[{i}]'] = f'{bank}_{i}'
    if ua is not None:
        for i, label in ua.items():
            out[f'ua[{i}]'] = label
    return out


def _analog_verilog(top: str, *, uses_vapwr: bool) -> str:
    vapwr_line = '    input  wire       VAPWR,\n' if uses_vapwr else ''
    return f"""`default_nettype none
module {top} (
    input  wire       VGND,
    input  wire       VDPWR,
{vapwr_line}    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    inout  wire [7:0] ua,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
endmodule
"""


def _analog_lef(top: str, *, uses_vapwr: bool, ua_indices: list[int]) -> str:
    pins = ['VGND', 'VDPWR', *(['VAPWR'] if uses_vapwr else []), *(f'ua[{i}]' for i in ua_indices)]
    body = '\n'.join(f'  PIN {p}\n    DIRECTION INOUT ;\n  END {p}' for p in pins)
    return f'VERSION 5.7 ;\nMACRO {top}\n{body}\nEND {top}\nEND LIBRARY\n'


def _make_analog_repo(root: Path, *, top: str) -> None:
    _git(root, 'init', '-b', 'main')
    _git(root, 'remote', 'add', 'origin', 'https://github.com/eleva4890/tt-adversarial-analog.git')
    for d in ('src', 'docs', 'lef', 'gds'):
        (root / d).mkdir(parents=True)
    analog_pins = 2
    info = {
        'yaml_version': 6,
        'project': {
            'title': 'Adversarial Analog',
            'author': 'eleva',
            'language': 'Analog',
            'clock_hz': 0,
            'tiles': '1x1',
            'top_module': top,
            'analog_pins': analog_pins,
            'uses_vapwr': False,
            'source_files': ['project.v'],
        },
        'pinout': _pinout_base(ua={i: f'ain_{i}' for i in range(analog_pins)}),
    }
    (root / 'info.yaml').write_text(yaml.safe_dump(info, sort_keys=False), encoding='utf-8')
    (root / 'docs/info.md').write_text('# Adversarial Analog\n', encoding='utf-8')
    (root / 'LICENSE').write_text('Apache-2.0\n', encoding='utf-8')
    (root / 'src/project.v').write_text(_analog_verilog(top, uses_vapwr=False), encoding='utf-8')
    (root / f'lef/{top}.lef').write_text(
        _analog_lef(top, uses_vapwr=False, ua_indices=list(range(analog_pins))),
        encoding='utf-8',
    )
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', 'init analog repo without gds')


def _precheck_xml(checks: tuple[str, ...]) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="precheck">'
        + ''.join(f'<testcase name="{c.replace("&", "&amp;")}"/>' for c in checks)
        + '</testsuite></testsuites>'
    )


class AdversarialP0BudgetTests(unittest.TestCase):
    # =========================================================================
    # P0-01: missing GDS/PEX, empty artifacts, hash mismatch -> fail closed
    # =========================================================================
    def test_p0_01_missing_gds_pex_empty_artifacts_and_hash_mismatch(self):
        with TemporaryDirectory(prefix='prism-w1l1-p001-') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=False)
            head = info['head']
            dag_rep, hg1_m, dag_p, hg1_p = _run_dag_with_report(repo, head, base)

            def _cli_layer0(rep: dict) -> tuple[int, dict]:
                dag_p.write_bytes(canonical(rep))
                return _run_cli([
                    'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p),
                    '--hg1-manifest', str(hg1_p), '--json',
                ])

            # 1. Empty artifacts map -> both required artifacts MISSING (never synthesized)
            rc, out = _cli_layer0(dag_rep)
            self.assertEqual(rc, 1)
            self.assertFalse(out['all_can_tapeout'])
            self.assertFalse(out['can_tapeout'])
            self.assertEqual(out['layer0']['tapeout_artifacts']['final_gds_sha256'], 'MISSING')
            self.assertEqual(out['layer0']['tapeout_artifacts']['extracted_netlist_sha256'], 'MISSING')
            self.assertEqual(set(out['layer0']['missing_artifacts']), {'final_gds', 'extracted_netlist'})
            self.assertTrue(any('missing_required_artifact:final_gds' in b for b in out['hard_blockers']))
            self.assertTrue(any('missing_required_artifact:extracted_netlist' in b for b in out['hard_blockers']))

            # 2. Missing GDS only -> still rejected
            no_gds = json.loads(canonical(dag_rep))
            no_gds['integration_results']['I_top']['measurement']['artifacts'] = {'extracted_netlist': 'b' * 64}
            rc2, out2 = _cli_layer0(no_gds)
            self.assertEqual(rc2, 1)
            self.assertFalse(out2['all_can_tapeout'])
            self.assertFalse(out2['can_tapeout'])
            self.assertEqual(out2['layer0']['tapeout_artifacts']['final_gds_sha256'], 'MISSING')
            self.assertEqual(out2['layer0']['missing_artifacts'], ['final_gds'])

            # 3. Missing PEX only -> still rejected
            no_pex = json.loads(canonical(dag_rep))
            no_pex['integration_results']['I_top']['measurement']['artifacts'] = {'final_gds': 'a' * 64}
            rc3, out3 = _cli_layer0(no_pex)
            self.assertEqual(rc3, 1)
            self.assertFalse(out3['all_can_tapeout'])
            self.assertFalse(out3['can_tapeout'])
            self.assertEqual(out3['layer0']['tapeout_artifacts']['extracted_netlist_sha256'], 'MISSING')
            self.assertEqual(out3['layer0']['missing_artifacts'], ['extracted_netlist'])

            # 4. Complete artifact pair (normal control) -> technical pass, top-level can_tapeout stays False
            repo_ok = base / 'chip_ok'
            repo_ok.mkdir()
            info_ok = _make_chip_repo(repo_ok, emit_artifacts=True)
            head_ok = info_ok['head']
            art_dir = base / 'arts_ok'
            dag_ok, hg1_ok, dag_p_ok, hg1_p_ok = _run_dag_with_report(
                repo_ok, head_ok, base, artifacts_out=art_dir,
            )
            rc4, out4 = _run_cli([
                'hg2-layer0', '--root', str(repo_ok), '--dag-report', str(dag_p_ok),
                '--hg1-manifest', str(hg1_p_ok), '--artifacts-dir', str(art_dir),
                '--spent-usd-cents', '0', '--spent-cpu-minutes', '0', '--json',
            ])
            self.assertEqual(rc4, 0, out4)
            self.assertTrue(out4['all_can_tapeout'])
            self.assertTrue(out4['layer0']['all_can_tapeout'])
            self.assertFalse(out4['can_tapeout'])
            self.assertEqual(out4['layer0']['missing_artifacts'] if 'missing_artifacts' in out4['layer0'] else [], [])

            # 5. Measurement vs archived manifest hash mismatch -> hard blocker, all_can_tapeout False
            frozen = Revision.at(repo_ok, head_ok).read_head()
            plan = parse_json(frozen[PLAN_PATH])
            budget = parse_quantities(frozen['governance/budget.yaml'])
            manifest_doc = json.loads((art_dir / 'artifact_manifest.json').read_text(encoding='utf-8'))
            bad_dag = json.loads(canonical(dag_ok))
            actual_sha = bad_dag['integration_results']['I_top']['measurement']['artifacts']['final_gds']
            bad_dag['integration_results']['I_top']['measurement']['artifacts']['final_gds'] = (
                ('f' if actual_sha[0] != 'f' else 'e') * 64
            )
            layer0_bad = build_chip_layer0_signoff(
                dag_report=bad_dag,
                hg1_manifest=hg1_ok,
                plan=plan,
                budget=budget,
                candidate_id='cand-p001-hash',
                official_ci_run_id='local-p001-hash',
                artifact_manifest=manifest_doc,
            )
            self.assertFalse(layer0_bad['all_can_tapeout'])
            self.assertTrue(any('artifact_hash_mismatch:final_gds' in b for b in layer0_bad['hard_blockers']))
            self.assertNotEqual(layer0_bad['tapeout_artifacts']['final_gds_sha256'], 'MISSING')

    # =========================================================================
    # P0-02: swapped archive + regenerated manifest, omitted --artifacts-dir
    # =========================================================================
    def test_p0_02_swapped_archive_regenerated_manifest_and_omitted_artifacts_dir(self):
        with TemporaryDirectory(prefix='prism-w1l1-p002-') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'arts'
            dag_rep, _, dag_p, hg1_p = _run_dag_with_report(
                repo, head, base, artifacts_out=art_dir,
            )

            # 1. Normal archive pair -> verified and technical pass, can_tapeout False
            res_ok = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertTrue(res_ok['all_can_tapeout'])
            self.assertFalse(res_ok['can_tapeout'])
            self.assertEqual(res_ok['verified_archived_artifacts'], 3)

            # 2. Omitted --artifacts-dir -> unverified_archived_artifacts hard blocker
            res_omit = hg2_chip.build_layer0_from_dag(repo, dag_p, hg1_p, artifacts_dir=None)
            self.assertFalse(res_omit['all_can_tapeout'])
            self.assertFalse(res_omit['can_tapeout'])
            self.assertTrue(any(
                'unverified_archived_artifacts' in b for b in res_omit['hard_blockers']
            ))

            # 3. Swap GDS bytes and regenerate internal manifest -> digest mismatch rejection
            swapped_gds = art_dir / 'I_top' / 'final_gds.gds'
            swapped_bytes = b'ADVERSARIAL-SWAPPED-GDS'
            swapped_gds.write_bytes(swapped_bytes)
            m_path = art_dir / 'artifact_manifest.json'
            m_doc = json.loads(m_path.read_text(encoding='utf-8'))
            entry = m_doc['nodes']['I_top']['files']['final_gds.gds']
            entry['sha256'] = sha256(swapped_bytes).hexdigest()
            entry['bytes'] = len(swapped_bytes)
            m_path.write_bytes(canonical(m_doc) + b'\n')
            with self.assertRaises(ValueError) as ctx:
                hg2_chip.build_layer0_from_dag(repo, dag_p, hg1_p, artifacts_dir=art_dir)
            self.assertIn('artifact_manifest_sha256 mismatch', str(ctx.exception))

            # 4. Even without expected manifest digest, measurement cross-check rejects swapped GDS
            with self.assertRaises(ValueError) as ctx2:
                hg2_chip.verify_archived_artifacts(
                    art_dir,
                    chip_root=repo,
                    expected_frozen_commit=head,
                    expected_candidate_commit=head,
                    expected_plan_sha256=dag_rep['plan_sha256'],
                    expected_node_artifacts={
                        'I_top': dag_rep['integration_results']['I_top']['measurement']['artifacts'],
                    },
                )
            self.assertIn('disagrees with oracle measurement', str(ctx2.exception))

    # =========================================================================
    # P0-03: GDS A+XML A vs GDS B+XML A, omitted precheck hash, local archive
    # =========================================================================
    def test_p0_03_precheck_gds_binding_missing_hash_and_actions_provenance(self):
        checks_26e = resolve_precheck_revision('ttsky26e', tt_policy.TOOLS)['checks']
        valid_xml = _precheck_xml(checks_26e)
        gds_a = b'GDS-A-CONTENT'
        gds_b = b'GDS-B-DIFFERENT'
        sha_a = sha256(gds_a).hexdigest()
        sha_b = sha256(gds_b).hexdigest()

        # 1. GDS A + XML A -> PASS (normal control)
        res_ok = validate_precheck_xml(
            valid_xml, shuttle='ttsky26e', tools_sha=tt_policy.TOOLS,
            input_gds_sha256=sha_a, expected_gds_sha256=sha_a,
        )
        self.assertTrue(res_ok['ok'])
        self.assertEqual(res_ok['status'], 'PASS')
        self.assertTrue(res_ok['gds_binding_verified'])
        self.assertFalse(res_ok['precheck_sufficient_for_tapeout'])

        # 2. GDS B + XML A (precheck input hash still A) -> FAIL
        res_cross = validate_precheck_xml(
            valid_xml, shuttle='ttsky26e', tools_sha=tt_policy.TOOLS,
            input_gds_sha256=sha_a, expected_gds_sha256=sha_b,
        )
        self.assertFalse(res_cross['ok'])
        self.assertEqual(res_cross['status'], 'FAIL')
        self.assertIn('precheck_gds_sha_mismatch', [e['code'] for e in res_cross['errors']])

        # 3. Omitted --precheck-gds-sha256 -> UNVERIFIED, never backfilled
        res_unver = validate_precheck_xml(
            valid_xml, shuttle='ttsky26e', tools_sha=tt_policy.TOOLS,
            input_gds_sha256=None, expected_gds_sha256=sha_a,
        )
        self.assertFalse(res_unver['ok'])
        self.assertEqual(res_unver['status'], 'UNVERIFIED')
        self.assertFalse(res_unver['gds_binding_verified'])
        self.assertIn('missing_precheck_gds_sha256', [e['code'] for e in res_unver['errors']])

        with TemporaryDirectory(prefix='prism-w1l1-p003-') as td:
            base = Path(td)
            top = 'tt_um_w1l1_p003'
            sub_sha = '2' * 40
            des_sha = '1' * 40

            def _make_sub_zip(gds_bytes: bytes, path: Path) -> str:
                raw = pack({
                    'info.yaml': yaml.safe_dump({
                        'yaml_version': 6,
                        'project': {
                            'top_module': top, 'tiles': '1x1', 'title': 't', 'author': 'a',
                            'language': 'Verilog', 'clock_hz': 0, 'source_files': ['project.v'],
                        },
                        'pinout': {f'{b}[{i}]': '' for b in ('ui', 'uo', 'uio') for i in range(8)},
                    }).encode('utf-8'),
                    'LICENSE': b'Apache-2.0\n',
                    'docs/info.md': b'# Demo\n',
                    f'tt_submission/{top}.gds': gds_bytes,
                    f'tt_submission/{top}.oas': b'OAS',
                    f'tt_submission/{top}.lef': b'MACRO tt_um_w1l1_p003\nEND tt_um_w1l1_p003\n',
                    f'tt_submission/{top}.v': b'module tt_um_w1l1_p003(); endmodule\n',
                    'tt_submission/pdk.json': json.dumps({'PDK': 'sky130A'}).encode('utf-8'),
                    'tt_submission/commit_id.json': json.dumps({
                        'app': 'tt-gds-action',
                        'repo': 'https://github.com/eleva4890/tt-w1l1-p003',
                        'commit': sub_sha,
                        'workflow_url': 'https://github.com/eleva4890/tt-w1l1-p003/actions/runs/77',
                    }).encode('utf-8'),
                })
                path.write_bytes(raw)
                return sha256(raw).hexdigest()

            zip_a = base / 'sub_a.zip'
            zip_b = base / 'sub_b.zip'
            zip_a_sha = _make_sub_zip(gds_a, zip_a)
            _make_sub_zip(gds_b, zip_b)
            xml_p = base / 'results.xml'
            xml_p.write_text(valid_xml, encoding='utf-8')

            # 4. CLI omitted --precheck-gds-sha256 -> exit 2 UNVERIFIED
            rc_missing, doc_missing = _run_cli([
                'tt-chip-verify', '--submission', str(zip_a), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-w1l1-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--precheck-xml', str(xml_p), '--json',
            ])
            self.assertEqual(rc_missing, 2)
            self.assertIn('UNVERIFIED', doc_missing['error'])

            # 5. GDS A + matching hash without Actions artifact -> unverified_local_archive
            rc_local, doc_local = _run_cli([
                'tt-chip-verify', '--submission', str(zip_a), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-w1l1-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--precheck-xml', str(xml_p), '--precheck-gds-sha256', sha_a, '--json',
            ])
            self.assertEqual(rc_local, 0, doc_local)
            self.assertEqual(doc_local['state'], 'unverified_local_archive')
            self.assertFalse(doc_local['official_actions_verified'])
            self.assertFalse(doc_local['can_tapeout'])

            # 6. Actions evidence present -> official_actions_artifact (control)
            rc_off, doc_off = _run_cli([
                'tt-chip-verify', '--submission', str(zip_a), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-w1l1-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--artifact-id', '888', '--artifact-sha256', zip_a_sha,
                '--precheck-xml', str(xml_p), '--precheck-gds-sha256', sha_a, '--json',
            ])
            self.assertEqual(rc_off, 0, doc_off)
            self.assertEqual(doc_off['state'], 'official_actions_artifact')
            self.assertTrue(doc_off['official_actions_verified'])
            self.assertFalse(doc_off['can_tapeout'])

            # 7. GDS B + XML A via CLI -> exit 2 mismatch
            rc_cross, doc_cross = _run_cli([
                'tt-chip-verify', '--submission', str(zip_b), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-w1l1-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--precheck-xml', str(xml_p), '--precheck-gds-sha256', sha_a, '--json',
            ])
            self.assertEqual(rc_cross, 2)
            self.assertIn('differs from verified submission GDS', doc_cross['error'])

            # 8. Direct bundle refuses official_actions_artifact with missing Actions evidence
            with self.assertRaises(ValueError):
                build_tt_evidence_bundle(
                    shuttle='ttsky26e', flow='digital', state='official_actions_artifact',
                    top_module=top, design_sha=des_sha, submission_sha=sub_sha,
                    tools_sha=tt_policy.TOOLS, run_id=77, artifact_id=None, artifact_sha256=zip_a_sha,
                )

    # =========================================================================
    # P0-04: malformed / incomplete / tampered JUnit XML must all fail
    # =========================================================================
    def test_p0_04_strict_precheck_xml_rejects_every_mutation(self):
        checks_26e = resolve_precheck_revision('ttsky26e', tt_policy.TOOLS)['checks']
        valid_xml = _precheck_xml(checks_26e)
        sha = 'a' * 64
        res_ok = validate_precheck_xml(
            valid_xml, shuttle='ttsky26e', tools_sha=tt_policy.TOOLS,
            input_gds_sha256=sha, expected_gds_sha256=sha,
        )
        self.assertTrue(res_ok['ok'])
        self.assertEqual(res_ok['status'], 'PASS')

        malformed_cases: dict[str, tuple[str, str]] = {
            'mismatched_closing_tags': (
                valid_xml.replace('</testsuite></testsuites>', '</testsuites></testsuite>'),
                'malformed_precheck_xml',
            ),
            'truncated_xml': (valid_xml[:len(valid_xml) // 2], 'malformed_precheck_xml'),
            'doctype_entity': (
                valid_xml.replace(
                    '<?xml version="1.0" encoding="utf-8"?>',
                    '<?xml version="1.0" encoding="utf-8"?><!DOCTYPE testsuites [<!ENTITY x "y">]>',
                ),
                'unsafe_xml_entity',
            ),
            'empty_xml': ('', 'empty_precheck_xml'),
            'tests_zero_empty_suite': (
                '<testsuites><testsuite name="precheck" tests="0"></testsuite></testsuites>',
                'empty_testcases',
            ),
            'missing_required_item': (
                '<testsuites><testsuite name="precheck">'
                + ''.join(f'<testcase name="{c.replace("&", "&amp;")}"/>' for c in checks_26e[:-1])
                + '</testsuite></testsuites>',
                'missing_precheck_items',
            ),
            'unexpected_unknown_item': (
                valid_xml.replace('</testsuite>', '<testcase name="ghost_check"/></testsuite>'),
                'unexpected_precheck_items',
            ),
            'duplicate_item': (
                valid_xml.replace(
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"/>',
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"/>'
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"/>',
                ),
                'duplicate_check',
            ),
            'skipped_item': (
                valid_xml.replace(
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"/>',
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"><skipped/></testcase>',
                ),
                'precheck_skipped',
            ),
            'order_swapped': (
                valid_xml.replace(
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"/>'
                    f'<testcase name="{checks_26e[1].replace("&", "&amp;")}"/>',
                    f'<testcase name="{checks_26e[1].replace("&", "&amp;")}"/>'
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"/>',
                ),
                'precheck_order_mismatch',
            ),
            'testsuite_failures_one': (
                valid_xml.replace(
                    '<testsuite name="precheck">',
                    '<testsuite name="precheck" failures="1">',
                ),
                'testsuite_failures_nonzero',
            ),
            'testcase_error': (
                valid_xml.replace(
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"/>',
                    f'<testcase name="{checks_26e[0].replace("&", "&amp;")}"><error message="boom"/></testcase>',
                ),
                'precheck_error',
            ),
        }
        for label, (bad_xml, code) in malformed_cases.items():
            with self.subTest(xml_case=label):
                res = validate_precheck_xml(
                    bad_xml, shuttle='ttsky26e', tools_sha=tt_policy.TOOLS,
                    input_gds_sha256=sha, expected_gds_sha256=sha,
                )
                self.assertFalse(res['ok'], f'{label} unexpectedly passed: {res}')
                self.assertEqual(res['status'], 'FAIL')
                self.assertIn(code, [e['code'] for e in res['errors']])

        # Empty results.md is rejected too (control case passes with missing results_md)
        res_md = validate_precheck_xml(
            valid_xml, shuttle='ttsky26e', tools_sha=tt_policy.TOOLS,
            input_gds_sha256=sha, expected_gds_sha256=sha, results_md_text='  \n',
        )
        self.assertFalse(res_md['ok'])
        self.assertIn('empty_results_md', [e['code'] for e in res_md['errors']])

    # =========================================================================
    # P0-05: missing / corrupt / ambiguous / mismatched GDS, allow-missing flag
    # =========================================================================
    def test_p0_05_gds_inspection_states_and_allow_missing_never_ready(self):
        with TemporaryDirectory(prefix='prism-w1l1-p005-') as td:
            base = Path(td)
            repo = base / 'analog'
            repo.mkdir()
            top = 'tt_um_w1l1_analog'
            _make_analog_repo(repo, top=top)
            gds_p = repo / f'gds/{top}.gds'

            def _import(*extra: str) -> tuple[int, dict]:
                return _run_cli([
                    'tt-chip-import', '--source', str(repo), '--shuttle', 'ttsky26e',
                    '--flow', 'custom_gds', *extra, '--json',
                ])

            # 1. MISSING -> rejected
            inspect_missing = inspect_gds_top_cells(gds_p)
            self.assertEqual(inspect_missing['status'], 'MISSING')
            rc_miss, doc_miss = _import()
            self.assertEqual(rc_miss, 1, doc_miss)
            self.assertFalse(doc_miss['ok'])
            self.assertFalse(doc_miss['ready_for_submission'])
            self.assertEqual(doc_miss['interface_check']['gds_verification_status'], 'MISSING')
            self.assertFalse(doc_miss['interface_check']['gds_verified'])
            self.assertFalse(doc_miss['can_tapeout'])

            # 1b. --allow-missing-gds still must NOT claim ready_for_submission
            rc_allow, doc_allow = _import('--allow-missing-gds')
            self.assertEqual(rc_allow, 0, doc_allow)
            self.assertFalse(doc_allow['ready_for_submission'])
            self.assertFalse(doc_allow['interface_check']['gds_verified'])
            self.assertFalse(doc_allow['can_tapeout'])

            # 2. INVALID corrupt bytes -> rejected
            gds_p.write_bytes(b'NOT-A-VALID-GDSII-STREAM')
            self.assertEqual(inspect_gds_top_cells(gds_p)['status'], 'INVALID')
            rc_inv, doc_inv = _import()
            self.assertEqual(rc_inv, 1, doc_inv)
            self.assertFalse(doc_inv['ok'])
            self.assertFalse(doc_inv['ready_for_submission'])
            self.assertEqual(doc_inv['interface_check']['gds_verification_status'], 'INVALID')

            # 3. Wrong single top cell -> MISMATCH rejected
            gds_p.write_bytes(_minimal_gds('tt_um_wrong_cell'))
            wrong_inspect = inspect_gds_top_cells(gds_p)
            self.assertEqual(wrong_inspect['status'], 'VERIFIED')
            self.assertEqual(wrong_inspect['observed_top_cell'], 'tt_um_wrong_cell')
            rc_mis, doc_mis = _import()
            self.assertEqual(rc_mis, 1, doc_mis)
            self.assertFalse(doc_mis['ready_for_submission'])
            self.assertEqual(doc_mis['interface_check']['gds_verification_status'], 'MISMATCH')

            # 4. Multiple top cells -> AMBIGUOUS rejected
            gds_p.write_bytes(_minimal_gds(top, extra_tops=('extra_orphan_top',)))
            self.assertEqual(inspect_gds_top_cells(gds_p)['status'], 'AMBIGUOUS')
            rc_amb, doc_amb = _import()
            self.assertEqual(rc_amb, 1, doc_amb)
            self.assertFalse(doc_amb['ready_for_submission'])
            self.assertEqual(doc_amb['interface_check']['gds_verification_status'], 'AMBIGUOUS')

            # 5. Valid GDSII with matching single top cell + subcell -> VERIFIED / ready
            gds_p.write_bytes(_minimal_gds(top, subcells=('leaf_amp',)))
            ok_inspect = inspect_gds_top_cells(gds_p)
            self.assertEqual(ok_inspect['status'], 'VERIFIED')
            self.assertEqual(ok_inspect['observed_top_cell'], top)
            rc_ok, doc_ok = _import()
            self.assertEqual(rc_ok, 0, doc_ok)
            self.assertTrue(doc_ok['ready_for_submission'])
            self.assertTrue(doc_ok['interface_check']['gds_verified'])
            self.assertEqual(doc_ok['interface_check']['gds_verification_status'], 'VERIFIED')
            self.assertFalse(doc_ok['can_tapeout'])

    # =========================================================================
    # P0-06: mixed-signal topology blocks; pure digital control stays allowed
    # =========================================================================
    def test_p0_06_mixed_signal_topology_vs_pure_digital_control(self):
        base_bud = {
            'hard_cap_usd_cents': 1000, 'spent_usd_cents': 100,
            'max_cpu_minutes': 120, 'spent_cpu_minutes': 10,
            'attempts_used': 1, 'max_attempts': 4,
        }
        base_l1 = {
            'model_id': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
            'p0_count': 0, 'p1_count': 0, 'p0_ids': [],
        }
        req = [{
            'block': 'Top', 'name': 'Gain', 'limit': 10, 'measured': 12,
            'direction': 'min', 'unit': 'dB', 'corner': 'tt',
            'margin_text': '+2 dB', 'tone': 'pass',
        }]

        def _node(nid: str, node_type: str = 'work', *, covered: list[str] | None = None) -> dict:
            row = {
                'id': nid, 'node_type': node_type, 'formal': 'PASS', 'pre_sim': 'PASS',
                'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True,
            }
            if covered is not None:
                row['covered_works'] = covered
            return row

        def _eval(l0_ci: dict, dag_states: dict | None = None, waivers: list | None = None) -> dict:
            graph = compile_evidence_graph(
                project='w1l1-mixed', epoch=1, candidate_id='cand_mixed',
                dag_states=dag_states, requirements=req,
                layer0_ci={**l0_ci, 'budget_accounting': base_bud},
                layer1_reviewer=base_l1, waivable_risks=waivers,
            )
            return project_view(graph, 'hg2_trr')

        def _pending_ids(view: dict) -> list[str]:
            return [p['id'] for p in view['falsify']['pending_checks']]

        # 1. Mixed W_rx + W_mac without top integration -> non-waivable block
        no_top = {
            'all_can_tapeout': True, 'hg1_freeze_intact': True, 'hard_blockers': [],
            'nodes': [_node('W_rx'), _node('W_mac')],
            'must_checks': [{'contract_id': 'W_rx', 'metric': 'gain', 'passed': True}],
        }
        v1 = _eval(no_top)
        self.assertFalse(v1['tapeout_allowed'])
        self.assertIn('PND-TOP-MIXED-SIGNAL', _pending_ids(v1))

        # Supplying a plain waivable risk cannot clear the structural pending check
        v1_waived = _eval(no_top, waivers=[{
            'id': 'W-TOP', 'classification': 'WAIVABLE_RISK', 'source': 'Reviewer',
            'rule': 'attempted waiver', 'impact': 'none',
        }])
        self.assertFalse(v1_waived['tapeout_allowed'])
        self.assertIn('PND-TOP-MIXED-SIGNAL', _pending_ids(v1_waived))

        # 2. Partial I_sub only covering W_rx -> still blocked
        partial = {
            'all_can_tapeout': True, 'hg1_freeze_intact': True, 'hard_blockers': [],
            'integration_policy': {
                'design_kind': 'mixed_signal', 'top_integration_node': 'I_top',
                'required_work_ids': ['W_rx', 'W_mac'],
                'top_integration_covered_works': ['W_rx'],
            },
            'nodes': [
                _node('W_rx'), _node('W_mac'),
                _node('I_sub', 'integration', covered=['W_rx']),
            ],
            'must_checks': [{'contract_id': 'I_sub', 'metric': 'sub_drc', 'passed': True}],
        }
        v2 = _eval(partial)
        self.assertFalse(v2['tapeout_allowed'])
        self.assertIn('PND-TOP-MIXED-SIGNAL', _pending_ids(v2))

        # 3. Top I_top exists and covers all works, but DAG state is Stale -> blocked
        stale = {
            'all_can_tapeout': True, 'hg1_freeze_intact': True, 'hard_blockers': [],
            'integration_policy': {
                'design_kind': 'mixed_signal', 'top_integration_node': 'I_top',
                'required_work_ids': ['W_rx', 'W_mac'],
                'top_integration_covered_works': ['W_mac', 'W_rx'],
            },
            'nodes': [
                _node('W_rx'), _node('W_mac'),
                _node('I_top', 'integration', covered=['W_mac', 'W_rx']),
            ],
            'must_checks': [{'contract_id': 'I_top', 'metric': 'top_drc', 'passed': True}],
        }
        v3 = _eval(stale, dag_states={'I_top': {'status': 'Stale', 'reasons': ['upstream_changed']}})
        self.assertFalse(v3['tapeout_allowed'])
        self.assertIn('PND-TOP-MIXED-SIGNAL', _pending_ids(v3))

        # 4. Fresh complete top integration -> allowed (normal control)
        fresh = dict(stale)
        fresh['nodes'] = [
            _node('W_rx'), _node('W_mac'),
            _node('I_top', 'integration', covered=['W_mac', 'W_rx']),
        ]
        v4 = _eval(fresh, dag_states={'I_top': {'status': 'Valid', 'reasons': []}})
        self.assertTrue(v4['tapeout_allowed'], v4['falsify'])
        self.assertNotIn('PND-TOP-MIXED-SIGNAL', _pending_ids(v4))

        # 5. Pure digital control (single domain, single work, no integration) -> allowed
        digital_control = {
            'all_can_tapeout': True, 'hg1_freeze_intact': True, 'hard_blockers': [],
            'integration_policy': {
                'design_kind': 'digital_only', 'top_integration_node': '',
                'required_work_ids': ['W_digital'],
                'top_integration_covered_works': [],
            },
            'nodes': [_node('W_digital')],
            'must_checks': [{'contract_id': 'W_digital', 'metric': 'func', 'passed': True}],
        }
        v5 = _eval(digital_control)
        self.assertTrue(v5['tapeout_allowed'], v5['falsify'])
        self.assertNotIn('PND-TOP-MIXED-SIGNAL', _pending_ids(v5))

    # =========================================================================
    # P1-05: all integer budget axes, boundary/type/missing checks, subscription
    # =========================================================================
    def test_p1_05_all_integer_budget_axes_boundaries_types_and_subscription(self):
        def _base_budget() -> dict:
            return {
                'hard_cap_usd_cents': 1000,
                'spent_usd_cents': 100,
                'max_cpu_minutes': 120,
                'spent_cpu_minutes': 10,
                'attempts_used': 1,
                'max_attempts': 4,
                'max_tokens': 500000,
                'spent_tokens': 10000,
                'usage_verified': True,
            }

        axes = [
            ('cpu_minutes', 'spent_cpu_minutes', 'max_cpu_minutes', 120, True),
            ('usd_cents', 'spent_usd_cents', 'hard_cap_usd_cents', 1000, False),
            ('tokens', 'spent_tokens', 'max_tokens', 500000, True),
            ('attempts', 'attempts_used', 'max_attempts', 4, True),
        ]
        for fragment, spent_key, cap_key, cap, cap_positive in axes:
            with self.subTest(axis=fragment):
                b = _base_budget()
                self.assertEqual(evaluate_compute_budget_compliance(b), [])

                # cap - 1 and cap are allowed (integer comparison spent > cap)
                for ok_spent in (cap - 1, cap):
                    b2 = _base_budget()
                    b2[spent_key] = ok_spent
                    self.assertEqual(evaluate_compute_budget_compliance(b2), [], ok_spent)

                # cap + 1 and 999999 exceed
                for over_spent in (cap + 1, 999999):
                    b3 = _base_budget()
                    b3[spent_key] = over_spent
                    violations = evaluate_compute_budget_compliance(b3)
                    self.assertTrue(
                        any(f'compute_budget_exceeded:{fragment}' in v for v in violations),
                        f'{fragment} over={over_spent}: {violations}',
                    )

                # negative / float / bool spent values are rejected fail-closed
                for bad_spent in (-1, 1.5, True, False):
                    b4 = _base_budget()
                    b4[spent_key] = bad_spent
                    with self.assertRaises(ValueError):
                        evaluate_compute_budget_compliance(b4)

                # negative / float / bool cap values are rejected fail-closed
                bad_caps = [-1, 1.5, True, False]
                if cap_positive:
                    bad_caps.append(0)
                for bad_cap in bad_caps:
                    b5 = _base_budget()
                    b5[cap_key] = bad_cap
                    with self.assertRaises(ValueError):
                        evaluate_compute_budget_compliance(b5)

        # Missing usage accounting (usage_verified=False) -> unverified blocker
        unverified = _base_budget()
        unverified['usage_verified'] = False
        violations = evaluate_compute_budget_compliance(unverified)
        self.assertIn('compute_budget_unverified: required usage accounting missing', violations)

        # billing_mode=subscription/included with zero USD cap: 0 ok, >0 exceeds (including 999999)
        for spent_zero in (0,):
            sub_ok = _base_budget()
            sub_ok['hard_cap_usd_cents'] = 0
            sub_ok['spent_usd_cents'] = spent_zero
            self.assertEqual(evaluate_compute_budget_compliance(sub_ok), [])
        for over in (1, 999999):
            sub_bad = _base_budget()
            sub_bad['hard_cap_usd_cents'] = 0
            sub_bad['spent_usd_cents'] = over
            sub_violations = evaluate_compute_budget_compliance(sub_bad)
            self.assertTrue(any('compute_budget_exceeded:usd_cents' in v for v in sub_violations))

        with TemporaryDirectory(prefix='prism-w1l1-p105-') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'arts'
            dag_rep, hg1_m, dag_p, hg1_p = _run_dag_with_report(
                repo, head, base, artifacts_out=art_dir,
            )

            # Plan-level compute_budget integer validation (subscription allows 0 USD cap, metered does not)
            frozen = Revision.at(repo, head).read_head()
            plan_doc = parse_json(frozen[PLAN_PATH])
            nodes = compile_dag(parse_dag(frozen['governance/dag.yaml']))
            budget_doc = parse_quantities(frozen['governance/budget.yaml'])

            plan_sub = copy.deepcopy(plan_doc)
            plan_sub['compute_budget']['billing_mode'] = 'subscription'
            plan_sub['compute_budget']['hard_cap_usd_cents'] = 0
            validate_plan(plan_sub, nodes, budget_doc, epoch=1)

            plan_metered = copy.deepcopy(plan_doc)
            plan_metered['compute_budget']['billing_mode'] = 'metered'
            plan_metered['compute_budget']['hard_cap_usd_cents'] = 0
            with self.assertRaises(ValueError):
                validate_plan(plan_metered, nodes, budget_doc, epoch=1)

            for field, bad_value in (
                ('max_cpu_minutes', -1),
                ('max_cpu_minutes', 1.5),
                ('max_cpu_minutes', True),
                ('hard_cap_usd_cents', -1),
                ('hard_cap_usd_cents', 1.5),
                ('hard_cap_usd_cents', True),
                ('max_tokens', -1),
                ('max_tokens', 1.5),
                ('max_tokens', True),
            ):
                with self.subTest(plan_field=field, bad_value=repr(bad_value)):
                    bad_plan = copy.deepcopy(plan_doc)
                    bad_plan['compute_budget'][field] = bad_value
                    with self.assertRaises(ValueError):
                        validate_plan(bad_plan, nodes, budget_doc, epoch=1)

            # HG2 Layer-0 integration: cap (allowed) vs cap+1 / 999999 / missing (blocked)
            normal = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir,
                spent_cpu_minutes=120, spent_usd_cents=1000, spent_tokens=500000,
            )
            self.assertTrue(normal['all_can_tapeout'])
            self.assertFalse(normal['can_tapeout'])

            over_cases = [
                ('cpu_minutes', {'spent_cpu_minutes': 121}),
                ('cpu_minutes', {'spent_cpu_minutes': 999999}),
                ('usd_cents', {'spent_usd_cents': 1001}),
                ('usd_cents', {'spent_usd_cents': 999999}),
                ('tokens', {'spent_tokens': 500001}),
                ('tokens', {'spent_tokens': 999999}),
            ]
            for fragment, kwargs in over_cases:
                with self.subTest(layer0_over=fragment, kwargs=kwargs):
                    usage_kwargs = {
                        'spent_cpu_minutes': 120,
                        'spent_usd_cents': 1000,
                        'spent_tokens': 500000,
                        **kwargs,
                    }
                    blocked = hg2_chip.build_layer0_from_dag(
                        repo, dag_p, hg1_p, artifacts_dir=art_dir,
                        **usage_kwargs,
                    )
                    self.assertFalse(blocked['all_can_tapeout'])
                    self.assertFalse(blocked['can_tapeout'])
                    self.assertTrue(any(
                        f'compute_budget_exceeded:{fragment}' in b for b in blocked['hard_blockers']
                    ), blocked['hard_blockers'])

            missing_usage = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir,
                spent_cpu_minutes=None, spent_usd_cents=100, spent_tokens=10000,
            )
            self.assertFalse(missing_usage['all_can_tapeout'])
            self.assertFalse(missing_usage['can_tapeout'])
            self.assertTrue(any(
                'compute_budget_unverified' in b for b in missing_usage['hard_blockers']
            ))

            # Attempts axis via build_chip_layer0_signoff: max_attempts=4 (equal allowed, 5 blocked)
            manifest_doc = json.loads((art_dir / 'artifact_manifest.json').read_text(encoding='utf-8'))
            for used, expect_ok in ((4, True), (5, False)):
                with self.subTest(layer0_attempts=used):
                    layer0 = build_chip_layer0_signoff(
                        dag_report=dag_rep,
                        hg1_manifest=hg1_m,
                        plan=plan_doc,
                        budget=budget_doc,
                        candidate_id='cand-w1l1-p105',
                        official_ci_run_id='local-w1l1-p105',
                        artifact_manifest=manifest_doc,
                        spent_usd_cents=100,
                        spent_cpu_minutes=10,
                        spent_tokens=10000,
                        attempts_used=used,
                    )
                    self.assertEqual(layer0['all_can_tapeout'], expect_ok, layer0['hard_blockers'])
                    if not expect_ok:
                        self.assertTrue(any(
                            'compute_budget_exceeded:attempts' in b for b in layer0['hard_blockers']
                        ))

    # =========================================================================
    # P1-05 exploration-side enforcement (landed in W2-F1B)
    # =========================================================================
    def test_p1_05_exploration_budget_enforcement_gap_w2_f1b(self):
        """W2-F1B exploration budget enforcement: oracle_runner cumulative attempt cap."""
        with TemporaryDirectory(prefix='prism-w1l1-p105-gap-') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=False)
            head = info['head']
            ledger = base / 'trials.jsonl'
            for _ in range(4):
                oracle_runner.run_work_oracle(
                    repo, head, head, 'W_digital',
                    allow_unfrozen_dry_run=True, trial_ledger=ledger,
                )
            # 5th attempt exceeds max_attempts=4 and must be stopped once W2-F1B lands
            with self.assertRaises(ValueError):
                oracle_runner.run_work_oracle(
                    repo, head, head, 'W_digital',
                    allow_unfrozen_dry_run=True, trial_ledger=ledger,
                )


if __name__ == '__main__':
    unittest.main()
