"""Adversarial & abnormal-case regression suite for all 12 r23 audit findings (P0-01..P0-06, P1-01..P1-05, P2-01)."""
from __future__ import annotations

from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import yaml

from prism_core import dac_submission as tt_policy
from prism_core.canonical import canonical, digest
from prism_core.dag import compile_dag
from prism_core.evidence_graph import compile_evidence_graph, project_view
from prism_core.hg2_dossier import (
    build_chip_layer0_signoff,
    build_manifest,
    evaluate_compute_budget_compliance,
    validate_layer0,
)
from prism_core.plan import PLAN_PATH, validate_plan
from prism_core.repo_identity import validate_repo_name
from prism_core.tt_evidence import build_tt_evidence_bundle
from prism_core.tt_shuttle import resolve_precheck_revision
from prism_runtime import (
    approval,
    cli,
    confirmation,
    doctor,
    hg2_chip,
    oracle_runner,
    personal,
    review_sheet,
    trials,
    trustful,
    webauthn,
)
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
    return subprocess.run(['git', '-C', str(cwd), *args], env=env, capture_output=True, text=True, check=True).stdout.strip()


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, json.loads(buf.getvalue())


def _gds_rec(tag: int, payload: bytes = b'') -> bytes:
    """One raw GDSII record (payload padded to an even length)."""
    payload += b'\x00' * (len(payload) % 2)
    return struct.pack('>HH', 4 + len(payload), tag) + payload


_GDS_BGNLIB = _gds_rec(0x0102, b'\x00' * 24)


def _minimal_gds(top_cell: str, *, subcells: tuple[str, ...] = (), extra_tops: tuple[str, ...] = ()) -> bytes:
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


def _make_chip_repo(
    root: Path,
    *,
    emit_artifacts: bool = True,
    with_integration: bool = True,
    origin_url: str = 'https://github.com/eleva4890/r23-audit-chip.git',
) -> dict:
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
    plan_doc: dict = {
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
    }
    if with_integration:
        plan_doc['integration_gate'] = {
            'node': 'I_top',
            'oracle_cmd': 'verify/run_integration.py',
            'recipe': 'top/v1',
            'corners': ['tt'],
            'required_checks': ['top_drc', 'top_lvs', 'top_pex_sim'],
        }
    contract_doc = {
        'schema': 'prism.contract/v1',
        'chip_name': 'r23-audit',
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
    _git(root, 'remote', 'add', 'origin', origin_url)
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
    _git(root, 'commit', '-m', 'init r23 chip')
    return {'head': _git(root, 'rev-parse', 'HEAD'), 'plan': plan_doc, 'prism': prism_doc}


def _setup_trustful_hg1_freeze(repo: Path, head: str, repo_id: int, engine_root: Path, engine_sha: str, ci_sha: str,
                               *, att_out: Path | None = None) -> dict:
    personal.register_owner(
        repo,
        {'schema': personal.TRUSTFUL, 'repo': 'eleva4890/r23-audit-chip', 'repo_id': repo_id, 'approver': 'tester'},
        mode='chip',
    )
    folder = personal.directory(repo, repo_id)
    owner = parse_json((folder / 'owner.json').read_bytes())
    files = Revision.at(repo, head).read_head()
    plan = parse_json(files[PLAN_PATH])
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan_sha = validate_plan(plan, nodes, budget, epoch=1)
    contract_sha = digest(parse_json(files['governance/contract.json']))
    oracle_sha = oracle_runner.oracle_tree_digest(files)
    hg1_manifest = {
        'schema': 'prism.hg1-manifest/v1',
        'project': 'r23-audit',
        'epoch': 1,
        'commit_sha': head,
        'plan_sha256': plan_sha,
    }
    hg1_manifest_sha = digest(hg1_manifest)
    raw_hex = plan_sha[:32]
    pi_run_id = f'{raw_hex[:8]}-{raw_hex[8:12]}-{raw_hex[12:16]}-{raw_hex[16:20]}-{raw_hex[20:32]}'
    subject = {
        'schema': 'prism.personal-hg1-subject/v1',
        'domain': 'undine',
        'ci': {
            'schema': 'prism.ci-subject/v1',
            'domain': 'undine',
            'repository': owner['repo'],
            'repository_id': repo_id,
            'pr': 1,
            'base_sha': head,
            'head_sha': head,
            'merge_sha': head,
            'engine_sha': engine_sha,
            'ci_sha': ci_sha,
            'run_id': 1,
            'attempt': 1,
            'gate': 'prism.v1-hg1/v1',
            'node': 'hg1_skeleton',
            'result_sha256': '1' * 64,
        },
        'hg1': {
            'gate_type': 'hg1_skeleton',
            'epoch': 1,
            'contract_sha256': contract_sha,
            'plan_sha256': plan_sha,
            'oracle_tree_sha256': oracle_sha,
            'l1_measurement_sha256': '2' * 64,
            'snapshot_sha256': '4' * 64,
            'ralplan_sha256': '3' * 64,
            'hg1_manifest_sha256': hg1_manifest_sha,
            'interview_skipped': False,
            'interview_skip_acknowledged': False,
            'recipe': 'l1-demo/v1',
        },
        'fingerprint': owner['fingerprint'],
        'pi_run_id': pi_run_id,
        'approver': owner['approver'],
        'verdict': 'PASS',
        'work': ['W_digital'],
        'watchlist': [],
    }
    now = int(personal.time())
    intent = confirmation.challenge(subject, now, 1, None)
    ballot = {**intent, 'decision': 'Approve', 'checkpoint_run_id': str(uuid4())}
    proof = {'journal_sha256': hg1_manifest_sha, 'vote': ballot}
    card = confirmation._card(ballot, 'test-r23-p101')
    bundle = confirmation._authenticate(
        owner, ballot, card, proof, hg1_manifest_sha,
        lambda own, ch: trustful._sign(repo, own, ch),
    )
    personal.append(folder, owner, bundle, personal.receipt_time(ballot['issued_at']), proof)
    act = approval.activate_v1_freeze(repo, repo_id, head, freeze_attestation_out=att_out)
    return {'owner': owner, 'folder': folder, 'hg1_manifest': hg1_manifest, 'activation': act}


class R23AuditTests(unittest.TestCase):
    # =========================================================================
    # P0-01: Missing GDS / PEX / empty artifacts must NEVER pass HG2
    # =========================================================================
    def test_p0_01_missing_gds_pex_and_empty_artifacts_fail_closed(self):
        with TemporaryDirectory(prefix='prism-p001-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=False)
            head = info['head']
            dag_rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True)
            dag_rep['freeze_verified'] = True  # isolate P0-01 artifact check
            hg1_m = {
                'schema': 'prism.hg1-manifest/v1',
                'project': 'r23-audit',
                'epoch': 1,
                'commit_sha': head,
                'plan_sha256': dag_rep['plan_sha256'],
            }
            dag_p = base / 'dag.json'
            hg1_p = base / 'hg1.json'
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical(hg1_m))

            # Empty artifact map -> MUST FAIL (all_can_tapeout=False, missing_artifacts listed, CLI exit=1)
            rc, out = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p),
                '--hg1-manifest', str(hg1_p), '--json',
            ])
            self.assertEqual(rc, 1)
            self.assertFalse(out['all_can_tapeout'])
            self.assertEqual(out['layer0']['tapeout_artifacts']['final_gds_sha256'], 'MISSING')
            self.assertEqual(out['layer0']['tapeout_artifacts']['extracted_netlist_sha256'], 'MISSING')
            self.assertEqual(set(out['layer0']['missing_artifacts']), {'final_gds', 'extracted_netlist'})

            # Missing PEX only (GDS present) -> still FAIL
            dag_rep_gds_only = json.loads(canonical(dag_rep))
            dag_rep_gds_only['integration_results']['I_top']['measurement']['artifacts'] = {'final_gds': 'a' * 64}
            dag_p.write_bytes(canonical(dag_rep_gds_only))
            rc2, out2 = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p),
                '--hg1-manifest', str(hg1_p), '--json',
            ])
            self.assertEqual(rc2, 1)
            self.assertFalse(out2['all_can_tapeout'])
            self.assertEqual(out2['layer0']['missing_artifacts'], ['extracted_netlist'])

            # Dossier markdown explicitly shows missing artifacts
            audit = {
                'schema': 'prism.hg2-reviewer-audit/v1',
                'candidate_id': out['layer0']['candidate_id'],
                'reviewer_model': 'openai-codex/gpt-6.3-astra:high',
                'verdict': 'BLOCK',
                'integrity_checks': {'hg1_oracle_intact': True, 'test_conditions_valid': True, 'physical_sanity_ok': False, 'no_margin_cliff': True},
                'findings': [],
                'waivers': [],
                'recommendation': 'ITERATE',
                'rationale': 'Missing required GDS and PEX artifacts',
            }
            manifest = build_manifest(out['layer0'], audit, info['prism']['models'])
            md = review_sheet.hg2_review_md(manifest, audit)
            self.assertIn('Missing Required Tapeout Artifacts', md)
            self.assertIn('final_gds', md)

            # validate_layer0 rejects forged all_can_tapeout=True with MISSING artifact
            forged = json.loads(canonical(out['layer0']))
            forged['hard_blockers'] = []
            forged['all_can_tapeout'] = True
            with self.assertRaises(ValueError):
                validate_layer0(forged)

            # Complete valid GDS + PEX passes cleanly
            dag_ok = json.loads(canonical(dag_rep))
            dag_ok['integration_results']['I_top']['measurement']['artifacts'] = {
                'final_gds': 'a' * 64,
                'extracted_netlist': 'b' * 64,
            }
            dag_p.write_bytes(canonical(dag_ok))
            rc3, out3 = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p),
                '--hg1-manifest', str(hg1_p), '--spent-usd-cents', '0', '--spent-cpu-minutes', '0', '--json',
            ])
            self.assertEqual(rc3, 0, out3)
            self.assertTrue(out3['all_can_tapeout'])

    def test_p0_01_work_gds_never_substitutes_for_missing_pex(self):
        with TemporaryDirectory(prefix='prism-p001b-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            head = _make_chip_repo(repo, emit_artifacts=True)['head']
            art_dir = base / 'artifacts'
            archived = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir,
            )
            archived['freeze_verified'] = True  # isolate P0-01 artifact classification
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'r23-audit', 'epoch': 1,
                'commit_sha': head, 'plan_sha256': archived['plan_sha256'],
            }))

            def _layer0(report: dict, artifacts_dir: Path | None = None) -> dict:
                dag_p.write_bytes(canonical(report))
                out = hg2_chip.build_layer0_from_dag(
                    repo, dag_p, hg1_p, artifacts_dir=artifacts_dir,
                    spent_usd_cents=0, spent_cpu_minutes=0,
                )
                self.assertIs(out['can_tapeout'], False)
                return out['layer0']

            def _assert_pex_missing(layer0: dict) -> None:
                self.assertFalse(layer0['all_can_tapeout'])
                self.assertEqual(layer0['tapeout_artifacts']['extracted_netlist_sha256'], 'MISSING')
                self.assertEqual(layer0['missing_artifacts'], ['extracted_netlist'])
                self.assertTrue(any('missing_required_artifact:extracted_netlist' in b for b in layer0['hard_blockers']))

            # Measurement-only report (no archive binding). The Work publishes its GDS digest as `dut` and `dut.gds`.
            measured = json.loads(canonical(archived))
            del measured['artifact_manifest_sha256']
            work_arts = measured['work_results']['W_digital']['measurement']['artifacts']
            top_arts = measured['integration_results']['I_top']['measurement']['artifacts']
            self.assertEqual(work_arts['dut'], work_arts['dut.gds'])
            pex_sha = top_arts['extracted_netlist']

            # Normal controls: complete evidence still passes and selects the real top PEX.
            for label, ok in (('measured', _layer0(measured)), ('archived', _layer0(archived, art_dir))):
                with self.subTest(control=label):
                    self.assertTrue(ok['all_can_tapeout'], ok['hard_blockers'])
                    self.assertEqual(ok['tapeout_artifacts']['extracted_netlist_sha256'], pex_sha)
                    self.assertNotIn('missing_artifacts', ok)

            # F3 reproduction: drop only the top PEX and keep the Work evidence untouched.
            del top_arts['extracted_netlist']
            _assert_pex_missing(_layer0(measured))

            # An explicit netlist key that carries GDS bytes is contradictory evidence, not a PEX.
            for label, gds_sha in (('own final_gds', top_arts['final_gds']), ('work dut.gds', work_arts['dut.gds'])):
                with self.subTest(collision=label):
                    top_arts['extracted_netlist'] = gds_sha
                    collided = _layer0(measured)
                    _assert_pex_missing(collided)
                    self.assertTrue(any('artifact_class_collision' in b for b in collided['hard_blockers']))

            # Archive path: file extensions decide the class, so only a netlist file can supply the PEX.
            manifest_p = art_dir / 'artifact_manifest.json'
            pristine = json.loads(manifest_p.read_text(encoding='utf-8'))
            no_pex = json.loads(canonical(archived))
            del no_pex['integration_results']['I_top']['measurement']['artifacts']['extracted_netlist']
            body = b'* archived evidence\n.subckt top vdd vss\n.ends\n'
            for name, accepted in (
                (None, False),
                ('extracted_netlist.gds', False), ('extracted_netlist.oas', False),
                ('extracted_netlist.txt', False), ('dut.spice', False),
                ('extracted_netlist.cdl', True), ('extracted_netlist.nl.v', True), ('top_pex.PEX', True),
            ):
                with self.subTest(archived_file=name):
                    doc = json.loads(canonical(pristine))
                    files = doc['nodes']['I_top']['files']
                    del files['extracted_netlist.spice']
                    if name is not None:
                        (art_dir / 'I_top' / name).write_bytes(body)
                        files[name] = {
                            'sha256': sha256(body).hexdigest(), 'bytes': len(body), 'relpath': f'I_top/{name}',
                        }
                    manifest_p.write_bytes(canonical(doc) + b'\n')
                    no_pex['artifact_manifest_sha256'] = digest(doc)
                    layer0 = _layer0(no_pex, art_dir)
                    if accepted:
                        self.assertTrue(layer0['all_can_tapeout'], layer0['hard_blockers'])
                        self.assertEqual(
                            layer0['tapeout_artifacts']['extracted_netlist_sha256'], sha256(body).hexdigest(),
                        )
                    else:
                        _assert_pex_missing(layer0)

    # =========================================================================
    # R3: Block-level artifacts never stand in for missing top-level tapeout artifacts
    # =========================================================================
    def test_r3_tapeout_artifacts_come_only_from_the_top_integration(self):
        frozen = 'c' * 40
        sha = {name: sha256(name.encode()).hexdigest() for name in ('top.gds', 'top.pex', 'a.gds', 'a.net', 'b.gds', 'b.net')}
        top = {'final_gds': 'top.gds', 'extracted_netlist': 'top.pex'}
        block = {'gds': 'a.gds', 'dut_netlist': 'a.net'}
        both = {'final_gds', 'extracted_netlist'}

        def _layer0(works: list[str], integrations: list[str], measured: dict, archived: dict) -> dict:
            """Every check passes, so only the artifacts decide. Values name entries of `sha`."""
            def _measurement(nid: str, checks: dict) -> dict:
                return {'checks': checks, 'artifacts': {k: sha[v] for k, v in measured.get(nid, {}).items()}}

            plan: dict = {
                'epoch': 1,
                'dag': {'work_nodes': works, 'integration_nodes': integrations},
                'atomic_gates': {w: {'required_checks': ['drc_clean'], 'budget_axes': ['area_um2']} for w in works},
                'subagent_tasks': {w: {'max_attempts': 4} for w in works},
                'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 120},
            }
            if integrations:
                plan['integration_gate'] = {
                    'node': integrations[-1],
                    'required_checks': ['top_drc', 'top_lvs', 'top_pex'],
                    'corners': ['tt'],
                }
            layer0 = build_chip_layer0_signoff(
                dag_report={
                    'frozen_commit': frozen, 'candidate_commit': frozen, 'plan_sha256': digest(plan), 'freeze_verified': True,
                    'dag_status': {'nodes': {n: {'status': 'Valid', 'verdict': 'Pass'} for n in (*works, *integrations)}},
                    'executed_works': works,
                    'work_results': {
                        w: {'measurement': {**_measurement(w, {'drc_clean': 'Pass'}), 'budget_usage': {'area_um2': 100}}}
                        for w in works
                    },
                    'integration_results': {
                        i: {'gate': {'result': 'Pass'}, 'measurement': _measurement(i, {'top_drc': 'Pass', 'top_lvs': 'Pass', 'top_pex': 'Pass'})} for i in integrations
                    },
                },
                hg1_manifest={'schema': 'prism.hg1-manifest/v1', 'project': 'r3', 'epoch': 1, 'commit_sha': frozen},
                plan=plan, budget={'allocations': {w: {'area_um2': 300} for w in works}},
                candidate_id='cand_1', official_ci_run_id='local-r3',
                spent_usd_cents=0, spent_cpu_minutes=0,
                artifact_manifest={'nodes': {
                    nid: {'files': {name: {'sha256': sha[v]} for name, v in files.items()}} for nid, files in archived.items()
                }} if archived else None,
            )
            validate_layer0(layer0)
            return layer0

        one, two, i_top = ['W_a'], ['W_a', 'W_b'], ['I_top']
        # label: (works, integrations, measured artifacts, archived files, missing kinds, expected reason codes)
        rejected: dict[str, tuple] = {
            'top has nothing, Work has block files': (one, i_top, {'W_a': block}, {}, both, []),
            'top has only GDS': (one, i_top, {'I_top': {'final_gds': 'top.gds'}, 'W_a': block}, {}, {'extracted_netlist'}, []),
            'top has only netlist': (one, i_top, {'I_top': {'extracted_netlist': 'top.pex'}, 'W_a': block}, {}, {'final_gds'}, []),
            'no top, two Works, block keys only': (two, [], {'W_a': block}, {}, both, []),
            'no top, two Works disagree on final_gds': (
                two, [], {'W_a': {**top, 'final_gds': 'a.gds'}, 'W_b': {'final_gds': 'b.gds'}}, {}, set(),
                ['ambiguous_top_artifact:final_gds']),
            'Work uses chip-level names below a top': (one, i_top, {'W_a': top}, {}, both, []),
            'intermediate Integration below the top': (one, ['I_sub', 'I_top'], {'I_sub': top}, {}, both, []),
            'archive only, Work files below a top': (
                one, i_top, {}, {'W_a': {'gds.gds': 'a.gds', 'final_gds.gds': 'a.gds', 'dut_netlist.spice': 'a.net'}}, both, []),
            'archive only, two Works disagree on final_gds': (
                two, [], {}, {'W_a': {'final_gds.gds': 'a.gds', 'extracted_netlist.spice': 'a.net'}, 'W_b': {'final_gds.gds': 'b.gds'}},
                set(), ['ambiguous_top_artifact:final_gds']),
            'archive only, two Works disagree on netlist': (
                two, [], {}, {'W_a': {'final_gds.gds': 'a.gds', 'top_pex.spice': 'a.net'}, 'W_b': {'extracted_netlist.v': 'b.net'}},
                set(), ['ambiguous_top_artifact:extracted_netlist']),
            'archive only, one Work offers two layouts': (
                two, [], {}, {'W_a': {'final_gds.gds': 'a.gds', 'final_gds.oas': 'b.gds', 'top_pex.sp': 'a.net'}}, set(),
                ['ambiguous_top_artifact:final_gds']),
            'measured in one Work, archived differently in another': (
                two, [], {'W_a': top}, {'W_b': {'top_gds.gds': 'b.gds'}}, set(),
                ['ambiguous_top_artifact:final_gds', 'artifact_hash_mismatch:final_gds']),
            'a Work archive cannot hide a top mismatch': (
                one, i_top, {'I_top': top}, {'I_top': {'final_gds.gds': 'b.gds'}, 'W_a': {'final_gds.gds': 'top.gds'}}, set(),
                ['artifact_hash_mismatch:final_gds']),
            'top netlist reuses the GDS bytes of a Work': (
                one, i_top, {'I_top': {**top, 'extracted_netlist': 'a.gds'}}, {'W_a': {'dut.gds': 'a.gds'}}, {'extracted_netlist'},
                ['artifact_class_collision:extracted_netlist']),
            'class collision in a node that a later node used to overwrite': (
                two, i_top, {'I_top': top}, {'W_a': {'netlist.spice': 'top.gds'}, 'W_b': {'netlist.spice': 'b.net'}},
                {'extracted_netlist'}, ['artifact_class_collision:extracted_netlist']),
        }
        for label, (works, integrations, measured, archived, missing, codes) in rejected.items():
            with self.subTest(rejected=label):
                layer0 = _layer0(works, integrations, measured, archived)
                self.assertFalse(layer0['all_can_tapeout'])
                self.assertEqual(set(layer0.get('missing_artifacts', [])), missing)
                for kind in both:
                    self.assertEqual(layer0['tapeout_artifacts'][f'{kind}_sha256'] == 'MISSING', kind in missing, kind)
                expected = {*codes, *(f'missing_required_artifact:{kind}' for kind in missing)}
                self.assertEqual({b.split(' ')[0] for b in layer0['hard_blockers']}, expected)

        # label: (works, integrations, measured artifacts, archived files, adopted GDS, adopted netlist)
        accepted: dict[str, tuple] = {
            'top has both, Work has block files': (one, i_top, {'I_top': top, 'W_a': block}, {}, 'top.gds', 'top.pex'),
            'no top, single Work, block keys': (one, [], {'W_a': block}, {}, 'a.gds', 'a.net'),
            'no top, single Work, chip-level keys': (one, [], {'W_a': top}, {}, 'top.gds', 'top.pex'),
            'no top, one of two Works offers chip-level keys': (two, [], {'W_a': block, 'W_b': top}, {}, 'top.gds', 'top.pex'),
            'no top, two Works agree': (two, [], {'W_a': top, 'W_b': top}, {}, 'top.gds', 'top.pex'),
            'archive only, top files beside Work files': (
                one, i_top, {}, {'I_top': {'final_gds.gds': 'top.gds', 'extracted_netlist.spice': 'top.pex'},
                                 'W_a': {'final_gds.gds': 'a.gds', 'extracted_netlist.spice': 'a.net'}}, 'top.gds', 'top.pex'),
            'archive only, single Work': (one, [], {}, {'W_a': {'gds.gds': 'a.gds', 'dut_netlist.spice': 'a.net'}}, 'a.gds', 'a.net'),
            'archive only, two Works agree': (
                two, [], {}, {'W_a': {'final_gds.gds': 'top.gds', 'top_pex.spice': 'top.pex'}, 'W_b': {'final_gds.gds': 'top.gds'}},
                'top.gds', 'top.pex'),
            'archive of a node outside the plan is ignored': (
                two, [], {'W_a': top}, {'W_a': {'final_gds.gds': 'top.gds'}, 'W_x': {'top_gds.gds': 'b.gds'}}, 'top.gds', 'top.pex'),
        }
        for label, (works, integrations, measured, archived, gds, netlist) in accepted.items():
            with self.subTest(accepted=label):
                layer0 = _layer0(works, integrations, measured, archived)
                self.assertTrue(layer0['all_can_tapeout'], layer0['hard_blockers'])
            with self.subTest(adopted_from_the_right_node=label):
                self.assertEqual(layer0['tapeout_artifacts']['final_gds_sha256'], sha[gds])
                self.assertEqual(layer0['tapeout_artifacts']['extracted_netlist_sha256'], sha[netlist])

    def test_r3_gds_reused_as_any_netlist_file_is_a_class_collision(self):
        frozen = 'c' * 40
        sha = {name: sha256(name.encode()).hexdigest() for name in ('gds', 'net', 'net2', 'block.gds', 'block.net')}

        def _layer0(works: list[str], top: str | None, measured: dict, archived: dict) -> dict:
            """Every check passes, so only the artifacts decide. Values name entries of `sha`."""
            def _artifacts(nid: str) -> dict:
                return {key: sha[value] for key, value in measured.get(nid, {}).items()}

            plan: dict = {
                'epoch': 1,
                'dag': {'work_nodes': works, 'integration_nodes': [top] if top else []},
                'atomic_gates': {w: {'required_checks': ['drc_clean'], 'budget_axes': ['area_um2']} for w in works},
                'subagent_tasks': {w: {'max_attempts': 4} for w in works},
                'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 120},
            }
            if top:
                plan['integration_gate'] = {
                    'node': top,
                    'required_checks': ['top_drc', 'top_lvs', 'top_pex'],
                    'corners': ['tt'],
                }
            return build_chip_layer0_signoff(
                dag_report={
                    'frozen_commit': frozen, 'candidate_commit': frozen, 'plan_sha256': digest(plan), 'freeze_verified': True,
                    'dag_status': {'nodes': {n: {'status': 'Valid'} for n in (*works, *([top] if top else []))}},
                    'executed_works': works,
                    'work_results': {w: {'measurement': {
                        'checks': {'drc_clean': 'Pass'}, 'budget_usage': {'area_um2': 100}, 'artifacts': _artifacts(w),
                    }} for w in works},
                    'integration_results': {top: {
                        'gate': {'result': 'Pass'}, 'measurement': {'checks': {'top_drc': 'Pass', 'top_lvs': 'Pass', 'top_pex': 'Pass'}, 'artifacts': _artifacts(top)},
                    }} if top else {},
                },
                hg1_manifest={'schema': 'prism.hg1-manifest/v1', 'project': 'r3-collision', 'epoch': 1, 'commit_sha': frozen},
                plan=plan, budget={'allocations': {w: {'area_um2': 300} for w in works}},
                candidate_id='cand_1', official_ci_run_id='local-r3',
                spent_usd_cents=0, spent_cpu_minutes=0,
                artifact_manifest={'nodes': {
                    nid: {'files': {name: {'sha256': sha[value]} for name, value in files.items()}}
                    for nid, files in archived.items()
                }} if archived else None,
            )

        def _pair(cdl: str, spice: str, *, stem: str = 'extracted_netlist') -> dict:
            return {'final_gds.gds': 'gds', f'{stem}.cdl': cdl, f'{stem}.spice': spice}

        work, top_measured = ['W_a'], {'I_top': {'final_gds': 'gds', 'extracted_netlist': 'net'}}
        top_files = {'final_gds.gds': 'gds', 'extracted_netlist.spice': 'net'}
        block = {'dut_netlist.cdl': 'gds', 'dut_netlist.spice': 'block.net'}
        # label: (top Integration, measured artifacts, archived files)
        collisions: dict[str, tuple] = {
            'top, .cdl holds the GDS': ('I_top', {}, {'I_top': _pair('gds', 'net')}),
            'top, .spice holds the GDS': ('I_top', {}, {'I_top': _pair('net', 'gds')}),
            'single Work, .cdl holds the GDS': (None, {}, {'W_a': _pair('gds', 'net')}),
            'single Work, .spice holds the GDS': (None, {}, {'W_a': _pair('net', 'gds')}),
            'top archive, GDS in a Work .cdl': ('I_top', {}, {'I_top': top_files, 'W_a': block}),
            'top measured only, GDS in a Work .cdl': ('I_top', top_measured, {'W_a': block}),
            'top measured and archived, GDS in a Work .cdl': ('I_top', top_measured, {'I_top': top_files, 'W_a': block}),
            'measured file name with an extension': (
                'I_top', {'I_top': {**top_measured['I_top'], 'extracted_netlist.cdl': 'gds'}}, {}),
            'GDS file without an extension beside another layout': (
                'I_top', {}, {'I_top': {'final_gds': 'gds', 'final_gds.gds': 'block.gds', 'extracted_netlist.spice': 'gds'}}),
        }
        for label, (top, measured, archived) in collisions.items():
            with self.subTest(collision=label):
                layer0 = _layer0(work, top, measured, archived)
                self.assertFalse(layer0['all_can_tapeout'])
                self.assertEqual(layer0['tapeout_artifacts']['extracted_netlist_sha256'], 'MISSING')
                self.assertEqual(layer0['missing_artifacts'], ['extracted_netlist'])
                self.assertEqual(
                    {b.split(' ')[0] for b in layer0['hard_blockers']},
                    {'artifact_class_collision:extracted_netlist', 'missing_required_artifact:extracted_netlist'},
                )

        clean: dict[str, tuple] = {
            'complete top': ('I_top', {}, {'I_top': top_files}),
            'complete top with two netlist formats': ('I_top', {}, {'I_top': _pair('net2', 'net')}),
            'complete top beside Work files': (
                'I_top', top_measured, {'I_top': top_files, 'W_a': {'gds.gds': 'block.gds', **_pair('net2', 'block.net', stem='dut_netlist')}}),
            'single Work with two netlist formats': (None, {}, {'W_a': _pair('net2', 'net')}),
        }
        for label, (top, measured, archived) in clean.items():
            with self.subTest(clean=label):
                layer0 = _layer0(work, top, measured, archived)
                self.assertTrue(layer0['all_can_tapeout'], layer0['hard_blockers'])
                self.assertEqual(layer0['tapeout_artifacts']['final_gds_sha256'], sha['gds'])
                self.assertEqual(layer0['tapeout_artifacts']['extracted_netlist_sha256'], sha['net'])

    def test_r3_cli_blocks_gds_bytes_in_either_netlist_format_of_the_top(self):
        for label, cdl, spice, expected_rc in (
            ('.cdl holds the GDS', 'gds_bytes', 'pex_bytes', 1), ('.spice holds the GDS', 'pex_bytes', 'gds_bytes', 1),
            ('no collision', 'pex_bytes + b"* cdl"', 'pex_bytes', 0),
        ):
            with self.subTest(case=label), TemporaryDirectory(prefix='prism-r3-col-', dir='/tmp') as td:
                base = Path(td)
                repo = base / 'chip'
                repo.mkdir()
                _make_chip_repo(repo, emit_artifacts=True)
                top_py = repo / 'verify/run_integration.py'
                source = top_py.read_text(encoding='utf-8')
                edited = source.replace(
                    '    (Path(art_dir) / "extracted_netlist.spice").write_bytes(pex_bytes)\n',
                    f'    (Path(art_dir) / "extracted_netlist.cdl").write_bytes({cdl})\n'
                    f'    (Path(art_dir) / "extracted_netlist.spice").write_bytes({spice})\n',
                ).replace('arts = {"final_gds": gds_sha, "extracted_netlist": pex_sha}', 'arts = {}')
                self.assertIn('extracted_netlist.cdl', edited)
                self.assertIn('arts = {}', edited)
                top_py.write_text(edited, encoding='utf-8')
                _git(repo, 'commit', '-q', '-a', '-m', 'top emits two netlist formats')
                head = _git(repo, 'rev-parse', 'HEAD')

                art_dir = base / 'artifacts'
                report = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
                self.assertEqual(report['failed_works'], {})
                report['freeze_verified'] = True  # isolate the artifact class rule
                dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
                dag_p.write_bytes(canonical(report))
                hg1_p.write_bytes(canonical({
                    'schema': 'prism.hg1-manifest/v1', 'project': 'r23-audit', 'epoch': 1,
                    'commit_sha': head, 'plan_sha256': report['plan_sha256'],
                }))
                rc, out = _run_cli([
                    'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p), '--hg1-manifest', str(hg1_p),
                    '--artifacts-dir', str(art_dir), '--spent-usd-cents', '0', '--spent-cpu-minutes', '0', '--json',
                ])
                self.assertEqual(rc, expected_rc, out)
                self.assertIs(out['can_tapeout'], False)
                self.assertIs(out['all_can_tapeout'], expected_rc == 0)
                self.assertEqual(any('artifact_class_collision' in b for b in out['hard_blockers']), expected_rc == 1)

    def test_r3_cli_blocks_when_only_a_work_produced_gds_and_netlist(self):
        for label, top_emits, expected_rc in (('rejected: top emits nothing', False, 1), ('accepted: top emits both', True, 0)):
            with self.subTest(case=label), TemporaryDirectory(prefix='prism-r3-', dir='/tmp') as td:
                base = Path(td)
                repo = base / 'chip'
                repo.mkdir()
                _make_chip_repo(repo, emit_artifacts=True)
                work_py, top_py = repo / 'verify/run_work.py', repo / 'verify/run_integration.py'
                source = work_py.read_text(encoding='utf-8')
                block = source.replace(
                    '"dut.gds").write_bytes(gds_bytes)',
                    '"gds.gds").write_bytes(gds_bytes)\n    (Path(art_dir) / "dut_netlist.spice").write_bytes(b"* block")',
                ).replace(
                    'arts = {"dut": gds_sha, "dut.gds": gds_sha}',
                    'arts = {"gds": gds_sha, "dut_netlist": hashlib.sha256(b"* block").hexdigest()}',
                )
                self.assertEqual(block.count('dut_netlist'), 2)
                work_py.write_text(block, encoding='utf-8')
                if not top_emits:
                    source = top_py.read_text(encoding='utf-8')
                    silent = source.replace('if art_dir:', 'if False:').replace(
                        'arts = {"final_gds": gds_sha, "extracted_netlist": pex_sha}', 'arts = {}')
                    self.assertIn('arts = {}', silent)
                    top_py.write_text(silent, encoding='utf-8')
                _git(repo, 'commit', '-q', '-a', '-m', 'block-level artifacts')
                head = _git(repo, 'rev-parse', 'HEAD')

                art_dir = base / 'artifacts'
                report = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
                self.assertEqual(report['failed_works'], {})
                report['freeze_verified'] = True  # isolate the artifact source rule
                dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
                dag_p.write_bytes(canonical(report))
                hg1_p.write_bytes(canonical({
                    'schema': 'prism.hg1-manifest/v1', 'project': 'r23-audit', 'epoch': 1,
                    'commit_sha': head, 'plan_sha256': report['plan_sha256'],
                }))
                rc, out = _run_cli([
                    'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p), '--hg1-manifest', str(hg1_p),
                    '--artifacts-dir', str(art_dir), '--spent-usd-cents', '0', '--spent-cpu-minutes', '0', '--json',
                ])
                self.assertEqual(rc, expected_rc, out)
                self.assertIs(out['can_tapeout'], False)
                self.assertIs(out['all_can_tapeout'], top_emits)
                self.assertEqual(out['layer0'].get('missing_artifacts', []), [] if top_emits else ['final_gds', 'extracted_netlist'])
                if top_emits:
                    measured = report['integration_results']['I_top']['measurement']['artifacts']
                    self.assertEqual(out['layer0']['tapeout_artifacts']['final_gds_sha256'], measured['final_gds'])

    # =========================================================================
    # P0-02: Swapped artifact archive with re-generated internal manifest MUST FAIL
    # =========================================================================
    def test_p0_02_swapped_artifact_archive_and_omitted_artifacts_dir_rejected(self):
        with TemporaryDirectory(prefix='prism-p002-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'artifacts'
            dag_rep = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir,
            )
            dag_rep['freeze_verified'] = True
            hg1_m = {
                'schema': 'prism.hg1-manifest/v1',
                'project': 'r23-audit',
                'epoch': 1,
                'commit_sha': head,
                'plan_sha256': dag_rep['plan_sha256'],
            }
            dag_p = base / 'dag.json'
            hg1_p = base / 'hg1.json'
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical(hg1_m))

            # 1. Valid archive succeeds
            res_ok = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertTrue(res_ok['all_can_tapeout'])
            self.assertEqual(res_ok['verified_archived_artifacts'], 3)

            # 2. Omitting --artifacts-dir when dag_report binds artifact_manifest_sha256 -> UNVERIFIED / FAIL
            res_omit = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=None, spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertFalse(res_omit['all_can_tapeout'])
            self.assertTrue(any('unverified_archived_artifacts' in b for b in res_omit['hard_blockers']))

            # 3. Swap GDS bytes AND regenerate internal artifact_manifest.json -> REJECTED!
            swapped_gds = art_dir / 'I_top' / 'final_gds.gds'
            swapped_bytes = b'EVIL-SWAPPED-GDS-PAYLOAD'
            swapped_gds.write_bytes(swapped_bytes)
            m_path = art_dir / 'artifact_manifest.json'
            m_doc = json.loads(m_path.read_text(encoding='utf-8'))
            m_doc['nodes']['I_top']['files']['final_gds.gds'] = {
                'sha256': sha256(swapped_bytes).hexdigest(),
                'size_bytes': len(swapped_bytes),
            }
            m_path.write_bytes(canonical(m_doc) + b'\n')
            with self.assertRaises(ValueError) as ctx:
                hg2_chip.build_layer0_from_dag(repo, dag_p, hg1_p, artifacts_dir=art_dir)
            self.assertIn('manifest_sha256 mismatch', str(ctx.exception))

            # 4. Even if expected_manifest_sha256 were omitted, measurement-vs-archive cross-check rejects swapped GDS!
            with self.assertRaises(ValueError) as ctx2:
                hg2_chip.verify_archived_artifacts(
                    art_dir,
                    chip_root=repo,
                    expected_frozen_commit=head,
                    expected_candidate_commit=head,
                    expected_plan_sha256=dag_rep['plan_sha256'],
                    expected_node_artifacts={'I_top': dag_rep['integration_results']['I_top']['measurement']['artifacts']},
                )
            self.assertIn('disagrees with oracle measurement', str(ctx2.exception))

    # =========================================================================
    # P0-03 & P0-04: Precheck GDS cross-reuse + malformed JUnit XML + provenance
    # =========================================================================
    def test_p0_03_and_p0_04_precheck_gds_binding_provenance_and_strict_xml(self):
        checks_26e = resolve_precheck_revision('ttsky26e', tt_policy.TOOLS)['checks']
        valid_xml = (
            '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="precheck">'
            + ''.join(f'<testcase name="{c.replace("&", "&amp;")}"/>' for c in checks_26e)
            + '</testsuite></testsuites>'
        )
        gds_a = b'GDS-A-CONTENT'
        gds_b = b'GDS-B-DIFFERENT'
        sha_a = sha256(gds_a).hexdigest()

        # P0-04: All malformed / broken / skipped / error / missing XML cases MUST FAIL!
        malformed_cases = {
            'mismatched_tags': valid_xml.replace('</testsuite></testsuites>', '</testsuites></testsuite>'),
            'truncated_xml': valid_xml[:len(valid_xml) // 2],
            'empty_xml': '',
            'whitespace_xml': '   \n  ',
            'missing_required': (
                '<testsuites><testsuite name="precheck">'
                + ''.join(f'<testcase name="{c.replace("&", "&amp;")}"/>' for c in checks_26e[:-1])
                + '</testsuite></testsuites>'
            ),
            'failure_present': valid_xml.replace(
                '<testcase name="Magic DRC"/>',
                '<testcase name="Magic DRC"><failure message="drc err"/></testcase>',
            ),
            'error_present': valid_xml.replace(
                '<testcase name="Magic DRC"/>',
                '<testcase name="Magic DRC"><error message="crash"/></testcase>',
            ),
            'skipped_tag': valid_xml.replace(
                '<testcase name="Pin check"/>',
                '<testcase name="Pin check"><skipped/></testcase>',
            ),
            'skipped_attr': valid_xml.replace(
                '<testcase name="Pin check"/>',
                '<testcase name="Pin check" status="skipped"/>',
            ),
            'testsuite_nonzero_failures': valid_xml.replace(
                '<testsuite name="precheck">',
                '<testsuite name="precheck" failures="1">',
            ),
        }
        for label, bad_xml in malformed_cases.items():
            with self.subTest(xml_case=label):
                res = validate_precheck_xml(
                    bad_xml,
                    shuttle='ttsky26e',
                    tools_sha=tt_policy.TOOLS,
                    input_gds_sha256=sha_a,
                    expected_gds_sha256=sha_a,
                )
                self.assertFalse(res['ok'], f'{label} unexpectedly passed: {res}')
                self.assertEqual(res['status'], 'FAIL')

        # Valid official XML with matching GDS hash -> PASS
        res_ok = validate_precheck_xml(
            valid_xml,
            shuttle='ttsky26e',
            tools_sha=tt_policy.TOOLS,
            input_gds_sha256=sha_a,
            expected_gds_sha256=sha_a,
        )
        self.assertTrue(res_ok['ok'])
        self.assertEqual(res_ok['status'], 'PASS')
        self.assertTrue(res_ok['gds_binding_verified'])

        # P0-03: Missing input_gds_sha256 -> UNVERIFIED (never backfilled!)
        res_unver = validate_precheck_xml(
            valid_xml,
            shuttle='ttsky26e',
            tools_sha=tt_policy.TOOLS,
            input_gds_sha256=None,
            expected_gds_sha256=sha_a,
        )
        self.assertFalse(res_unver['ok'])
        self.assertEqual(res_unver['status'], 'UNVERIFIED')
        self.assertFalse(res_unver['gds_binding_verified'])

        # P0-03 CLI E2E: GDS A + XML A passes; GDS B + XML A (hash A) FAILS; missing hash -> UNVERIFIED;
        # without --artifact-id/--artifact-sha256 -> state='unverified_local_archive' (NOT official_actions_artifact!)
        with TemporaryDirectory(prefix='prism-p003-', dir='/tmp') as td:
            base = Path(td)
            top = 'tt_um_p003_demo'
            sub_sha = '2' * 40
            des_sha = '1' * 40

            def _make_sub_zip(gds_bytes: bytes, path: Path) -> str:
                raw = pack({
                    'info.yaml': yaml.safe_dump({
                        'yaml_version': 6,
                        'project': {'top_module': top, 'tiles': '1x1', 'title': 't', 'author': 'a', 'language': 'Verilog', 'clock_hz': 0, 'source_files': ['project.v']},
                        'pinout': {f'{b}[{i}]': '' for b in ('ui', 'uo', 'uio') for i in range(8)},
                    }).encode('utf-8'),
                    'LICENSE': b'Apache-2.0\n',
                    'docs/info.md': b'# Demo\n',
                    f'tt_submission/{top}.gds': gds_bytes,
                    f'tt_submission/{top}.oas': b'OAS',
                    f'tt_submission/{top}.lef': b'MACRO tt_um_p003_demo\nEND tt_um_p003_demo\n',
                    f'tt_submission/{top}.v': b'module tt_um_p003_demo(); endmodule\n',
                    'tt_submission/pdk.json': json.dumps({'PDK': 'sky130A'}).encode('utf-8'),
                    'tt_submission/commit_id.json': json.dumps({
                        'app': 'tt-gds-action',
                        'repo': 'https://github.com/eleva4890/tt-p003',
                        'commit': sub_sha,
                        'workflow_url': 'https://github.com/eleva4890/tt-p003/actions/runs/77',
                    }).encode('utf-8'),
                })
                path.write_bytes(raw)
                return sha256(raw).hexdigest()

            zip_a = base / 'sub_a.zip'
            zip_b = base / 'sub_b.zip'
            zip_a_sha = _make_sub_zip(gds_a, zip_a)
            zip_b_sha = _make_sub_zip(gds_b, zip_b)
            xml_p = base / 'results.xml'
            xml_p.write_text(valid_xml, encoding='utf-8')

            # Missing --precheck-gds-sha256 -> Blocked (UNVERIFIED)
            rc_no_hash, doc_no_hash = _run_cli([
                'tt-chip-verify', '--submission', str(zip_a), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--precheck-xml', str(xml_p), '--json',
            ])
            self.assertEqual(rc_no_hash, 2)
            self.assertIn('UNVERIFIED', doc_no_hash['error'])

            # GDS A + matching precheck hash A, WITHOUT artifact_id -> succeeds as unverified_local_archive (NOT official!)
            rc_local, doc_local = _run_cli([
                'tt-chip-verify', '--submission', str(zip_a), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--precheck-xml', str(xml_p), '--precheck-gds-sha256', sha_a, '--json',
            ])
            self.assertEqual(rc_local, 0, doc_local)
            self.assertEqual(doc_local['state'], 'unverified_local_archive')
            self.assertFalse(doc_local['official_actions_verified'])

            # GDS A + matching precheck hash A + artifact_id + artifact_sha256 -> official_actions_artifact
            rc_off, doc_off = _run_cli([
                'tt-chip-verify', '--submission', str(zip_a), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--artifact-id', '888', '--artifact-sha256', zip_a_sha,
                '--precheck-xml', str(xml_p), '--precheck-gds-sha256', sha_a, '--json',
            ])
            self.assertEqual(rc_off, 0, doc_off)
            self.assertEqual(doc_off['state'], 'official_actions_artifact')
            self.assertTrue(doc_off['official_actions_verified'])

            # GDS B + XML A (hash A) -> FAIL!
            rc_cross, doc_cross = _run_cli([
                'tt-chip-verify', '--submission', str(zip_b), '--shuttle', 'ttsky26e', '--flow', 'digital',
                '--repo', 'eleva4890/tt-p003', '--design-sha', des_sha, '--submission-sha', sub_sha,
                '--run-id', '77', '--artifact-id', '889', '--artifact-sha256', zip_b_sha,
                '--precheck-xml', str(xml_p), '--precheck-gds-sha256', sha_a, '--json',
            ])
            self.assertEqual(rc_cross, 2)
            self.assertIn('differs from verified submission GDS', doc_cross['error'])

            # build_tt_evidence_bundle refuses official_actions_artifact without artifact_id
            with self.assertRaises(ValueError):
                build_tt_evidence_bundle(
                    shuttle='ttsky26e', flow='digital', state='official_actions_artifact',
                    top_module=top, design_sha=des_sha, submission_sha=sub_sha,
                    tools_sha=tt_policy.TOOLS, run_id=77, artifact_id=None, artifact_sha256=zip_a_sha,
                )

    # =========================================================================
    # P0-05: Missing / corrupt / mismatched GDS MUST FAIL analog import & stage
    # =========================================================================
    def test_p0_05_analog_gds_inspection_missing_corrupt_mismatch_and_valid(self):
        with TemporaryDirectory(prefix='prism-p005-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'ana'
            repo.mkdir()
            top = 'tt_um_p005_analog'
            _git(repo, 'init', '-b', 'main')
            _git(repo, 'remote', 'add', 'origin', 'https://github.com/eleva4890/tt-p005-analog.git')
            for d in ('src', 'docs', 'lef', 'gds'):
                (repo / d).mkdir()
            info = {
                'yaml_version': 6,
                'project': {
                    'title': 'P005', 'author': 'eleva', 'language': 'Analog',
                    'clock_hz': 0, 'tiles': '1x1', 'top_module': top,
                    'analog_pins': 2, 'uses_vapwr': False, 'source_files': ['project.v'],
                },
                'pinout': {
                    **{f'{b}[{i}]': '' for b in ('ui', 'uo', 'uio') for i in range(8)},
                    'ua[0]': 'in0', 'ua[1]': 'out0',
                },
            }
            (repo / 'info.yaml').write_text(yaml.safe_dump(info, sort_keys=False), encoding='utf-8')
            (repo / 'docs/info.md').write_text('# P005\n', encoding='utf-8')
            (repo / 'LICENSE').write_text('Apache-2.0\n', encoding='utf-8')
            (repo / 'src/project.v').write_text(
                f'module {top} (input VGND, input VDPWR, input [7:0] ui_in, output [7:0] uo_out, '
                'input [7:0] uio_in, output [7:0] uio_out, output [7:0] uio_oe, inout [7:0] ua, '
                'input ena, input clk, input rst_n); endmodule\n',
                encoding='utf-8',
            )
            (repo / f'lef/{top}.lef').write_text(
                f'VERSION 5.7 ;\nMACRO {top}\n  PIN VGND\n  END VGND\n  PIN VDPWR\n  END VDPWR\n'
                f'  PIN ua[0]\n  END ua[0]\n  PIN ua[1]\n  END ua[1]\nEND {top}\nEND LIBRARY\n',
                encoding='utf-8',
            )
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'init without gds')

            # 1. Missing GDS -> import FAILS (rc=1, gds_verified=False, status=MISSING)
            rc_miss, doc_miss = _run_cli([
                'tt-chip-import', '--source', str(repo), '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--json',
            ])
            self.assertEqual(rc_miss, 1, doc_miss)
            self.assertFalse(doc_miss['ok'])
            self.assertFalse(doc_miss['ready_for_submission'])
            self.assertEqual(doc_miss['interface_check']['gds_verification_status'], 'MISSING')
            self.assertIsNone(doc_miss['interface_check']['observed_gds_top_cell'])

            # 1b. --allow-missing-gds explicitly marks gds_verified=False & ready_for_submission=False
            rc_allow, doc_allow = _run_cli([
                'tt-chip-import', '--source', str(repo), '--shuttle', 'ttsky26e', '--flow', 'custom_gds',
                '--allow-missing-gds', '--json',
            ])
            self.assertEqual(rc_allow, 0, doc_allow)
            self.assertFalse(doc_allow['ready_for_submission'])
            self.assertFalse(doc_allow['interface_check']['gds_verified'])

            # 2. Corrupt/dummy non-GDS file -> INVALID & FAIL
            gds_p = repo / f'gds/{top}.gds'
            gds_p.write_bytes(b'NOT-A-VALID-GDS-BINARY-STREAM')
            rc_bad, doc_bad = _run_cli([
                'tt-chip-import', '--source', str(repo), '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--json',
            ])
            self.assertEqual(rc_bad, 1, doc_bad)
            self.assertEqual(doc_bad['interface_check']['gds_verification_status'], 'INVALID')

            # 3. Valid GDS with WRONG top cell -> MISMATCH & FAIL (both import and stage)
            gds_p.write_bytes(_minimal_gds('tt_um_wrong_cell'))
            rc_mis, doc_mis = _run_cli([
                'tt-chip-import', '--source', str(repo), '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--json',
            ])
            self.assertEqual(rc_mis, 1, doc_mis)
            self.assertEqual(doc_mis['interface_check']['gds_verification_status'], 'MISMATCH')
            self.assertEqual(doc_mis['interface_check']['observed_gds_top_cell'], 'tt_um_wrong_cell')
            rc_stg_mis, _ = _run_cli([
                'tt-chip-stage', '--source', str(repo), '--output', str(base / 'stg_bad'),
                '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--json',
            ])
            self.assertEqual(rc_stg_mis, 2)

            # 4. Ambiguous multiple top cells -> AMBIGUOUS & FAIL
            gds_p.write_bytes(_minimal_gds(top, extra_tops=('extra_orphan_top',)))
            self.assertEqual(inspect_gds_top_cells(gds_p)['status'], 'AMBIGUOUS')

            # 5. Valid GDS with matching top cell + subcell -> VERIFIED & PASS
            gds_p.write_bytes(_minimal_gds(top, subcells=('leaf_amp',)))
            rc_ok, doc_ok = _run_cli([
                'tt-chip-import', '--source', str(repo), '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--json',
            ])
            self.assertEqual(rc_ok, 0, doc_ok)
            self.assertTrue(doc_ok['ready_for_submission'])
            self.assertEqual(doc_ok['interface_check']['gds_verification_status'], 'VERIFIED')
            self.assertEqual(doc_ok['interface_check']['observed_gds_top_cell'], top)

            # 6. No BGNLIB, or a stray SNAME hiding a second top cell -> INVALID & FAIL (both import and stage)
            two_tops = _minimal_gds(top, extra_tops=('orphan',))
            for label, broken in (
                ('no_bgnlib', _minimal_gds(top).replace(_GDS_BGNLIB, b'', 1)),
                ('stray_sname', two_tops[:-4] + _gds_rec(0x1206, b'orphan') + two_tops[-4:]),
            ):
                with self.subTest(broken_stream=label):
                    gds_p.write_bytes(broken)
                    rc_brk, doc_brk = _run_cli([
                        'tt-chip-import', '--source', str(repo), '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--json',
                    ])
                    self.assertEqual(rc_brk, 1, doc_brk)
                    self.assertEqual(doc_brk['interface_check']['gds_verification_status'], 'INVALID')
                    self.assertFalse(doc_brk['interface_check']['gds_verified'])
                    self.assertFalse(doc_brk['ready_for_submission'])
                    self.assertIs(doc_brk['can_tapeout'], False)
                    rc_stg_brk, _ = _run_cli([
                        'tt-chip-stage', '--source', str(repo), '--output', str(base / f'stg_{label}'),
                        '--shuttle', 'ttsky26e', '--flow', 'custom_gds', '--json',
                    ])
                    self.assertEqual(rc_stg_brk, 2)

    def test_p0_05_gds_library_framing_and_reference_elements(self):
        top = 'tt_um_p005_stream'
        two_tops = _minimal_gds(top, extra_tops=('orphan',))
        single = _minimal_gds(top)
        endstr, endlib = _gds_rec(0x0700), _gds_rec(0x0400)
        sref, aref, boundary, endel = (_gds_rec(t) for t in (0x0A00, 0x0B00, 0x0800, 0x1100))
        sname = _gds_rec(0x1206, b'orphan')
        self.assertEqual((single.count(_GDS_BGNLIB), single.count(endstr), two_tops.count(endstr)), (1, 1, 2))

        def in_top(records: bytes) -> bytes:
            """Insert records at the end of the first (real top) structure."""
            return two_tops.replace(endstr, records + endstr, 1)

        def before_endlib(records: bytes) -> bytes:
            return two_tops[:-len(endlib)] + records + endlib

        no_lib = single.replace(_GDS_BGNLIB, b'', 1)
        cases = {
            # Normal controls: a real reference inside an SREF/AREF element makes `orphan` a child cell.
            'plain_single_top': (single, 'VERIFIED'),
            'sref': (in_top(sref + sname + endel), 'VERIFIED'),
            'aref': (in_top(aref + sname + endel), 'VERIFIED'),
            'boundary_then_sref': (in_top(boundary + endel + sref + sname + endel), 'VERIFIED'),
            'nul_tape_padding': (single + b'\x00' * 64, 'VERIFIED'),
            'unreferenced_second_top': (two_tops, 'AMBIGUOUS'),
            # BGNLIB must be present once, 28 bytes long, and precede every structure.
            'no_bgnlib': (no_lib, 'INVALID'),
            'short_bgnlib': (single.replace(_GDS_BGNLIB, _gds_rec(0x0102, b'\x00' * 22), 1), 'INVALID'),
            'duplicate_bgnlib': (single.replace(_GDS_BGNLIB, _GDS_BGNLIB * 2, 1), 'INVALID'),
            'bgnlib_in_structure': (single.replace(endstr, _GDS_BGNLIB + endstr, 1), 'INVALID'),
            'bgnlib_after_structure': (no_lib[:-len(endlib)] + _GDS_BGNLIB + endlib, 'INVALID'),
            # SNAME counts only inside an SREF/AREF element of a structure.
            'sname_outside_structure': (before_endlib(sname), 'INVALID'),
            'sref_outside_structure': (before_endlib(sref + sname + endel), 'INVALID'),
            'aref_outside_structure': (before_endlib(aref + sname + endel), 'INVALID'),
            'endel_outside_structure': (before_endlib(endel), 'INVALID'),
            'sname_without_element': (in_top(sname), 'INVALID'),
            'sname_after_endel': (in_top(boundary + endel + sname), 'INVALID'),
            'sname_in_boundary': (in_top(boundary + sname + endel), 'INVALID'),
            'second_sname_in_sref': (in_top(sref + _gds_rec(0x1206, b'leaf') + sname + endel), 'INVALID'),
            'sref_without_sname': (in_top(sref + endel), 'INVALID'),
            'unclosed_sref': (in_top(sref + sname), 'INVALID'),
            'sref_in_open_boundary': (in_top(boundary + sref + sname + endel), 'INVALID'),
            'non_ascii_sname': (in_top(sref + _gds_rec(0x1206, b'orph\xe4n') + endel), 'INVALID'),
            'empty_sname': (in_top(sref + _gds_rec(0x1206, b'\x00\x00') + endel), 'INVALID'),
        }
        with TemporaryDirectory(prefix='prism-p005b-', dir='/tmp') as td:
            gds_p = Path(td) / 'stream.gds'
            for label, (stream, expected) in cases.items():
                with self.subTest(stream=label):
                    gds_p.write_bytes(stream)
                    res = inspect_gds_top_cells(gds_p)
                    self.assertEqual(res['status'], expected, res['detail'])
                    self.assertEqual(res['observed_top_cell'], top if expected == 'VERIFIED' else None)
                    if expected == 'INVALID':
                        self.assertEqual(res['top_cells'], [])

    def test_p0_05_gds_reference_graph_must_be_named_resolved_and_acyclic(self):
        top = 'tt_um_p005_graph'
        head = _gds_rec(0x0002, struct.pack('>H', 600)) + _GDS_BGNLIB + _gds_rec(0x0206, b'LIB') + _gds_rec(0x0305, b'\x00' * 16)
        begin, end, endlib = _gds_rec(0x0502, b'\x00' * 24), _gds_rec(0x0700), _gds_rec(0x0400)

        def name(text: str) -> bytes:
            return _gds_rec(0x0606, text.encode('ascii'))

        def ref(target: str, element: int = 0x0A00) -> bytes:
            return (_gds_rec(element) + _gds_rec(0x1206, target.encode('ascii'))
                    + _gds_rec(0x1003, b'\x00' * 8) + _gds_rec(0x1100))

        def cell(text: str, *targets: str) -> bytes:
            return begin + name(text) + b''.join(ref(t) for t in targets) + end

        def lib(*structures: bytes) -> bytes:
            return head + b''.join(structures) + endlib

        chain = [f'c{i}' for i in range(3000)]
        cases = {
            # Normal controls. A shared leaf (diamond) is a legal DAG and must not look like a cycle.
            'single': (lib(cell(top)), 'VERIFIED'),
            'child_defined_later': (lib(cell(top, 'a'), cell('a')), 'VERIFIED'),
            'diamond': (lib(cell('leaf'), cell('a', 'leaf'), cell('b', 'leaf'), cell(top, 'a', 'b')), 'VERIFIED'),
            'diamond_and_direct_leaf': (lib(cell(top, 'a', 'leaf'), cell('a', 'leaf'), cell('leaf')), 'VERIFIED'),
            'repeated_instances': (lib(cell(top, 'a', 'a', 'a'), cell('a')), 'VERIFIED'),
            'aref_child': (lib(begin + name(top) + ref('a', 0x0B00) + end, cell('a')), 'VERIFIED'),
            'deep_hierarchy': (
                lib(cell(top, chain[0]), *(cell(c, *chain[i + 1:i + 2]) for i, c in enumerate(chain))), 'VERIFIED',
            ),
            'nul_tape_padding': (lib(cell(top, 'a'), cell('a')) + b'\x00' * 512, 'VERIFIED'),
            # Every structure carries exactly one unique STRNAME ahead of its elements.
            'unnamed_structure': (lib(cell(top), begin + end), 'INVALID'),
            'two_names_in_structure': (lib(begin + name(top) + name('orphan') + end), 'INVALID'),
            'duplicate_definition': (lib(cell(top), cell(top)), 'INVALID'),
            'element_before_name': (lib(cell('a'), begin + ref('a') + name(top) + end), 'INVALID'),
            # References resolve inside the file and never form a cycle, even below a valid single top.
            'undefined_reference': (lib(cell(top, 'nowhere')), 'INVALID'),
            'undefined_reference_in_child': (lib(cell(top, 'a'), cell('a', 'nowhere')), 'INVALID'),
            'self_referencing_orphan': (lib(cell(top), cell('orphan', 'orphan')), 'INVALID'),
            'self_referencing_top': (lib(cell(top, top)), 'INVALID'),
            'cyclic_orphan_pair': (lib(cell(top), cell('a', 'b'), cell('b', 'a')), 'INVALID'),
            'cyclic_orphan_triple': (lib(cell(top), cell('a', 'b'), cell('b', 'c'), cell('c', 'a')), 'INVALID'),
            'cycle_below_top': (lib(cell(top, 'a'), cell('a', 'b'), cell('b', 'a')), 'INVALID'),
            'cycle_without_top': (lib(cell(top, 'a'), cell('a', top)), 'INVALID'),
            # An acyclic island that the expected top cannot reach has its own root.
            'acyclic_island': (lib(cell(top, 'a'), cell('a'), cell('isle', 'isle_leaf'), cell('isle_leaf')), 'AMBIGUOUS'),
            'island_sharing_a_leaf': (lib(cell(top, 'a'), cell('a'), cell('isle', 'a')), 'AMBIGUOUS'),
        }
        with TemporaryDirectory(prefix='prism-p005c-', dir='/tmp') as td:
            gds_p = Path(td) / 'graph.gds'
            for label, (stream, expected) in cases.items():
                with self.subTest(graph=label):
                    gds_p.write_bytes(stream)
                    res = inspect_gds_top_cells(gds_p)
                    self.assertEqual(res['status'], expected, res['detail'])
                    self.assertEqual(res['observed_top_cell'], top if expected == 'VERIFIED' else None)
                    if expected == 'VERIFIED':
                        self.assertEqual(res['top_cells'], [top])
                        self.assertEqual(res['sha256'], sha256(stream).hexdigest())

    # =========================================================================
    # P0-06: Mixed-signal top integration cannot be bypassed by node names or partial I_sub
    # =========================================================================
    def test_p0_06_mixed_signal_top_integration_topology_enforced(self):
        base_bud = {
            'hard_cap_usd_cents': 1000, 'spent_usd_cents': 100,
            'max_cpu_minutes': 120, 'spent_cpu_minutes': 10,
            'attempts_used': 1, 'max_attempts': 4,
        }
        base_l1 = {'model_id': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN', 'p0_count': 0, 'p1_count': 0, 'p0_ids': []}
        req = [{'block': 'Top', 'name': 'Gain', 'limit': 10, 'measured': 12, 'direction': 'min', 'unit': 'dB', 'corner': 'tt', 'margin_text': '+2 dB', 'tone': 'pass'}]

        def _eval(l0_ci: dict, dag_states: dict | None = None, waivers: list | None = None) -> dict:
            g = compile_evidence_graph(
                project='p006-mixed', epoch=1, candidate_id='cand_1',
                dag_states=dag_states, requirements=req,
                layer0_ci={**l0_ci, 'budget_accounting': base_bud},
                layer1_reviewer=base_l1, waivable_risks=waivers,
            )
            return project_view(g, 'hg2_trr')

        # 1. W_rx + W_mac (no "analog"/"digital" substring in names!) without top integration -> BLOCKED!
        v1 = _eval({
            'all_can_tapeout': True,
            'hg1_freeze_intact': True,
            'hard_blockers': [],
            'nodes': [
                {'id': 'W_rx', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
                {'id': 'W_mac', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
            ],
            'must_checks': [{'contract_id': 'W_rx', 'metric': 'gain', 'passed': True}],
        })
        self.assertFalse(v1['tapeout_allowed'])
        self.assertIn('PND-TOP-MIXED-SIGNAL', [p['id'] for p in v1['falsify']['pending_checks']])

        # 2. Partial integration I_sub (does not cover all blocks) -> BLOCKED!
        v2 = _eval({
            'all_can_tapeout': True,
            'hg1_freeze_intact': True,
            'hard_blockers': [],
            'integration_policy': {
                'design_kind': 'mixed_signal',
                'top_integration_node': 'I_top',
                'required_work_ids': ['W_rx', 'W_mac'],
                'top_integration_covered_works': ['W_rx'],
            },
            'nodes': [
                {'id': 'W_rx', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
                {'id': 'W_mac', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
                {'id': 'I_sub', 'node_type': 'integration', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True, 'covered_works': ['W_rx']},
            ],
            'must_checks': [{'contract_id': 'I_sub', 'metric': 'sub_drc', 'passed': True}],
        })
        self.assertFalse(v2['tapeout_allowed'])
        self.assertIn('PND-TOP-MIXED-SIGNAL', [p['id'] for p in v2['falsify']['pending_checks']])

        # 3. Top integration exists but is Stale in dag_states -> BLOCKED!
        v3 = _eval(
            {
                'all_can_tapeout': True,
                'hg1_freeze_intact': True,
                'hard_blockers': [],
                'integration_policy': {
                    'design_kind': 'mixed_signal',
                    'top_integration_node': 'I_top',
                    'required_work_ids': ['W_rx', 'W_mac'],
                    'top_integration_covered_works': ['W_mac', 'W_rx'],
                },
                'nodes': [
                    {'id': 'W_rx', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
                    {'id': 'W_mac', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
                    {'id': 'I_top', 'node_type': 'integration', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True, 'covered_works': ['W_mac', 'W_rx']},
                ],
                'must_checks': [{'contract_id': 'I_top', 'metric': 'top_drc', 'passed': True}],
            },
            dag_states={'I_top': {'status': 'Stale', 'reasons': ['upstream_changed']}},
        )
        self.assertFalse(v3['tapeout_allowed'])

        # 4. Complete fresh I_top covering all works with real evidence -> PASS!
        v4 = _eval(
            {
                'all_can_tapeout': True,
                'hg1_freeze_intact': True,
                'hard_blockers': [],
                'integration_policy': {
                    'design_kind': 'mixed_signal',
                    'top_integration_node': 'I_top',
                    'required_work_ids': ['W_rx', 'W_mac'],
                    'top_integration_covered_works': ['W_mac', 'W_rx'],
                },
                'nodes': [
                    {'id': 'W_rx', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
                    {'id': 'W_mac', 'node_type': 'work', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True},
                    {'id': 'I_top', 'node_type': 'integration', 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True, 'covered_works': ['W_mac', 'W_rx']},
                ],
                'must_checks': [{'contract_id': 'I_top', 'metric': 'top_drc', 'passed': True}],
            },
            dag_states={'I_top': {'status': 'Valid', 'reasons': []}},
        )
        self.assertTrue(v4['tapeout_allowed'], v4['falsify'])

    def test_p0_06_zero_coverage_integration_cannot_satisfy_top_requirement(self):
        works = ['W_mac', 'W_rx']
        absent = object()

        def _node(nid: str, node_type: str) -> dict:
            return {
                'id': nid, 'node_type': node_type, 'formal': 'PASS', 'pre_sim': 'PASS', 'drc': 'PASS',
                'lvs': 'PASS', 'pex_post_sim': 'PASS', 'can_tapeout': True,
            }

        def _eval(top_id: str, *, node_cov: object, policy_cov: object, declared: bool = True,
                  work_ids: list[str] = works, design_kind: str = 'mixed_signal') -> dict:
            integ = _node(top_id, 'integration')
            if node_cov is not absent:
                integ['covered_works'] = node_cov
            policy = {'design_kind': design_kind, 'required_work_ids': work_ids}
            if declared:
                policy['top_integration_node'] = top_id
            if policy_cov is not absent:
                policy['top_integration_covered_works'] = policy_cov
            graph = compile_evidence_graph(
                project='p006-zero', epoch=1, candidate_id='cand_1',
                dag_states={top_id: {'status': 'Valid', 'reasons': []}},
                requirements=[{
                    'block': 'Top', 'name': 'Gain', 'limit': 10, 'measured': 12, 'direction': 'min', 'unit': 'dB',
                    'corner': 'tt', 'margin_text': '+2 dB', 'tone': 'pass',
                }],
                layer0_ci={
                    'all_can_tapeout': True, 'hg1_freeze_intact': True, 'hard_blockers': [],
                    'integration_policy': policy,
                    'nodes': [*(_node(w, 'work') for w in work_ids), integ],
                    'must_checks': [{'contract_id': top_id, 'metric': 'top_lvs', 'passed': True}],
                    'budget_accounting': {
                        'hard_cap_usd_cents': 1000, 'spent_usd_cents': 100, 'max_cpu_minutes': 120,
                        'spent_cpu_minutes': 10, 'attempts_used': 1, 'max_attempts': 4,
                    },
                },
                layer1_reviewer={
                    'model_id': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'PASS_TO_HUMAN',
                    'p0_count': 0, 'p1_count': 0, 'p0_ids': [],
                },
            )
            return project_view(graph, 'hg2_trr')

        blocked = {
            'f3_zero_edges_i_sub': ('I_sub', {'node_cov': [], 'policy_cov': []}),
            'neutral_name_zero': ('I_join', {'node_cov': [], 'policy_cov': []}),
            'policy_only_zero': ('I_join', {'node_cov': absent, 'policy_cov': []}),
            'node_only_zero': ('I_join', {'node_cov': [], 'policy_cov': absent}),
            'undeclared_node_zero': ('I_join', {'node_cov': [], 'policy_cov': absent, 'declared': False}),
            'declared_without_coverage_record': ('I_join', {'node_cov': absent, 'policy_cov': absent}),
            'node_zero_policy_full': ('I_join', {'node_cov': [], 'policy_cov': works}),
            'node_full_policy_zero': ('I_join', {'node_cov': works, 'policy_cov': []}),
            'one_of_two': ('I_join', {'node_cov': ['W_rx'], 'policy_cov': ['W_rx']}),
        }
        for label, (top_id, kwargs) in blocked.items():
            with self.subTest(blocked=label):
                view = _eval(top_id, **kwargs)
                self.assertFalse(view['tapeout_allowed'])
                self.assertEqual(view['overall_status'], 'TAPEOUT_BLOCKED')
                self.assertIn('PND-TOP-MIXED-SIGNAL', [p['id'] for p in view['falsify']['pending_checks']])

        allowed = {
            'full_node_and_policy': {'node_cov': works, 'policy_cov': works},
            'full_policy_only': {'node_cov': absent, 'policy_cov': works},
            'full_node_only': {'node_cov': works, 'policy_cov': absent},
            'digital_single_work': {
                'node_cov': ['W_fsm'], 'policy_cov': ['W_fsm'], 'work_ids': ['W_fsm'], 'design_kind': 'digital_only',
            },
        }
        for label, kwargs in allowed.items():
            with self.subTest(allowed=label):
                view = _eval('I_top', **kwargs)
                self.assertTrue(view['tapeout_allowed'], view['falsify'])
                self.assertEqual(view['overall_status'], 'READY_FOR_SIGNOFF')

    def test_p0_06_only_work_and_integration_edges_count_as_physical_coverage(self):
        works = ['W_mac', 'W_rx']
        frozen = 'c' * 40
        models = {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-helium:medium',
            'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
        }

        def _bind(src: str, dst: str) -> dict:
            return {'from': src, 'to': dst, 'kind': 'bind', 'port': 'out'}

        budget_unlock = {'from': 'A_budget_check', 'kind': 'unlock', 'requires': 'Pass'}

        def _signoff(edges: list[dict], integrations: list[str]) -> tuple[dict, dict]:
            """Compile a real mixed-signal DAG, build Layer-0 from it and evaluate the production signoff view."""
            nodes = compile_dag({
                'schema': 'prism.dag/v1',
                'nodes': [
                    {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['out']},
                    {'id': 'C_relay', 'kind': 'Contract', 'ports': ['out']},
                    *({
                        'id': w, 'kind': 'Work', 'level': 'L2', 'ports': ['out'],
                        'write_scope': [f'workspace/cells/{w}/design.json'],
                    } for w in works),
                    {'id': 'A_budget_check', 'kind': 'Check', 'ports': ['out']},
                    *({'id': i, 'kind': 'Integration', 'ports': ['out']} for i in integrations),
                ],
                'edges': [
                    *({'from': 'G1_walking_skeleton', 'to': w, 'kind': 'unlock', 'requires': 'Frozen'} for w in works),
                    *(_bind(w, 'A_budget_check') for w in works),
                    *edges,
                ],
            })
            plan = {
                'epoch': 1,
                'dag': {'work_nodes': works, 'integration_nodes': integrations},
                'atomic_gates': {w: {'required_checks': ['drc_clean'], 'budget_axes': ['area_um2']} for w in works},
                'subagent_tasks': {w: {'max_attempts': 4} for w in works},
                'integration_gate': {'node': 'I_top', 'required_checks': ['top_drc', 'top_lvs', 'top_pex'], 'corners': ['tt']},
                'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 120},
            }
            hg1_manifest = {
                'schema': 'prism.hg1-manifest/v1', 'project': 'p006-physical', 'epoch': 1, 'commit_sha': frozen,
            }
            states = {n: {'status': 'Valid', 'verdict': 'Pass'} for n in (*works, 'A_budget_check', *integrations)}
            layer0 = build_chip_layer0_signoff(
                dag_report={
                    'frozen_commit': frozen, 'candidate_commit': frozen, 'plan_sha256': digest(plan),
                    'freeze_verified': True, 'dag_status': {'nodes': states}, 'executed_works': works,
                    'work_results': {
                        w: {'measurement': {'checks': {'drc_clean': 'Pass'}, 'budget_usage': {'area_um2': 100}}}
                        for w in works
                    },
                    'integration_results': {
                        i: {'gate': {'result': 'Pass'}, 'measurement': {
                            'checks': {'top_drc': 'Pass', 'top_lvs': 'Pass', 'top_pex': 'Pass'},
                            'artifacts': {'final_gds': 'a' * 64, 'extracted_netlist': 'b' * 64},
                        }} for i in integrations
                    },
                },
                hg1_manifest=hg1_manifest, plan=plan, budget={'allocations': {w: {'area_um2': 300} for w in works}},
                candidate_id='cand_1', official_ci_run_id='local-p006',
                contract={'design_kind': 'mixed_signal'}, dag_nodes_def=nodes,
                spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertTrue(layer0['all_can_tapeout'], layer0['hard_blockers'])  # isolate the coverage rule
            audit = {
                'schema': 'prism.hg2-reviewer-audit/v1', 'candidate_id': 'cand_1',
                'reviewer_model': models['prism-reviewer'], 'verdict': 'PASS_TO_HUMAN',
                'integrity_checks': {
                    'hg1_oracle_intact': True, 'test_conditions_valid': True,
                    'physical_sanity_ok': True, 'no_margin_cliff': True,
                },
                'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'synthetic input',
            }
            view = review_sheet.evaluate_signoff_ssot(build_manifest(layer0, audit, models), audit, dag_states=states)
            return layer0, view

        direct = [_bind(w, 'I_top') for w in works]
        gate = {**budget_unlock, 'to': 'I_top'}
        cases = {
            # Normal controls: direct and staged physical integration, with the usual budget unlock beside them.
            'direct_works': ([*direct, gate], ['I_top'], works),
            'staged_through_i_sub': (
                [*(_bind(w, 'I_sub') for w in works), _bind('I_sub', 'I_top'), gate], ['I_sub', 'I_top'], works,
            ),
            'work_chain': ([_bind('W_mac', 'W_rx'), _bind('W_rx', 'I_top'), gate], ['I_top'], works),
            # A budget check or a contract reaches every Work without integrating any of them.
            'budget_unlock_only': ([gate], ['I_top'], []),
            'budget_bind_only': ([_bind('A_budget_check', 'I_top')], ['I_top'], []),
            'budget_unlock_behind_i_sub': (
                [{**budget_unlock, 'to': 'I_sub'}, _bind('I_sub', 'I_top')], ['I_sub', 'I_top'], [],
            ),
            'contract_relay': ([*(_bind(w, 'C_relay') for w in works), _bind('C_relay', 'I_top')], ['I_top'], []),
            'one_work_plus_budget': ([_bind('W_rx', 'I_top'), gate], ['I_top'], ['W_rx']),
        }
        for label, (edges, integrations, covered) in cases.items():
            with self.subTest(topology=label):
                layer0, view = _signoff(edges, integrations)
                self.assertEqual(layer0['integration_policy']['top_integration_covered_works'], covered)
                top_row = next(n for n in layer0['nodes'] if n['id'] == 'I_top')
                self.assertEqual(top_row['covered_works'], covered)
                complete = covered == works
                self.assertIs(view['tapeout_allowed'], complete, view['headline_reason'])
                self.assertEqual(view['overall_status'], 'READY_FOR_SIGNOFF' if complete else 'TAPEOUT_BLOCKED')
                pending = {p['id'] for p in view['pending_checks']}
                self.assertEqual('PND-TOP-MIXED-SIGNAL' in pending, not complete)

    # =========================================================================
    # P1-01: Gate-signed Freeze Attestation works without touching Gate HOME
    # =========================================================================
    def test_p1_01_freeze_attestation_export_verify_tamper_expiry_and_revoke(self):
        with TemporaryDirectory(prefix='prism-p101-', dir='/tmp') as td:
            base = Path(td)
            gate_home = base / 'gate_home'
            worker_home = base / 'worker_home'
            gate_home.mkdir(mode=0o700)
            worker_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo)
            head = info['head']
            repo_id = 55001
            att_path = base / 'hg1_freeze_attestation.json'

            with patch.dict(os.environ, {'HOME': str(gate_home)}):
                setup = _setup_trustful_hg1_freeze(repo, head, repo_id, base, 'a' * 40, 'b' * 40, att_out=att_path)
                self.assertTrue(att_path.is_file())
                self.assertEqual(att_path.stat().st_mode & 0o777, 0o644)

            # Worker has a completely separate empty HOME (no personal-v1 ledger, no private key!)
            with patch.dict(os.environ, {'HOME': str(worker_home)}):
                # Without attestation, Worker fails closed (cannot access Gate ledger)
                with self.assertRaises(ValueError):
                    oracle_runner.run_work_oracle(repo, head, head, 'W_digital', repo_id=repo_id)

                # With Gate-signed read-only attestation, formal verification SUCCEEDS!
                res = oracle_runner.run_work_oracle(
                    repo, head, head, 'W_digital', repo_id=repo_id, freeze_attestation=att_path,
                )
                self.assertTrue(res['freeze_verified'])
                self.assertTrue(res['work_released'])
                self.assertEqual(res['gate']['result'], 'Pass')

                # Env var PRISM_FREEZE_ATTESTATION also works seamlessly
                with patch.dict(os.environ, {'PRISM_FREEZE_ATTESTATION': str(att_path)}):
                    res_env = oracle_runner.run_chip_dag(repo, head, head, repo_id=repo_id)
                    self.assertTrue(res_env['freeze_verified'])
                    self.assertTrue(res_env['work_released'])

                # Tampered payload -> REJECTED
                tampered = base / 'tampered_att.json'
                doc = json.loads(att_path.read_text(encoding='utf-8'))
                doc['payload']['epoch'] = 99
                tampered.write_bytes(canonical(doc))
                tampered.chmod(0o644)
                with self.assertRaises(ValueError):
                    approval.verify_freeze_attestation(repo, tampered, repo_id=repo_id, merged=head, work_id='W_digital')

                # Wrong repo_id -> REJECTED
                with self.assertRaises(ValueError):
                    approval.verify_freeze_attestation(repo, att_path, repo_id=repo_id + 1, merged=head, work_id='W_digital')

                # Expired attestation -> REJECTED
                with self.assertRaises(ValueError) as ctx_exp:
                    approval.verify_freeze_attestation(
                        repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital',
                        now=int(doc['payload']['expires_at']) + 10,
                    )
                self.assertIn('expired', str(ctx_exp.exception))

                # Group/world-writable attestation -> REJECTED
                writable = base / 'writable_att.json'
                writable.write_bytes(att_path.read_bytes())
                writable.chmod(0o666)
                with self.assertRaises(ValueError):
                    approval.verify_freeze_attestation(repo, writable, repo_id=repo_id, merged=head, work_id='W_digital')

            # Gate revokes / invalidates attestation -> Worker immediately REJECTED
            with patch.dict(os.environ, {'HOME': str(gate_home)}):
                self.assertEqual(len(approval.invalidate_freeze_attestations(setup['folder'])), 1)
            with patch.dict(os.environ, {'HOME': str(worker_home)}):
                with self.assertRaises(ValueError) as ctx_rev:
                    approval.verify_freeze_attestation(repo, att_path, repo_id=repo_id, merged=head, work_id='W_digital')
                self.assertIn('revoked', str(ctx_rev.exception))

    # =========================================================================
    # P1-02: Multi-trial ancestry verification & cumulative cherry-pick range
    # =========================================================================
    def test_p1_02_verify_trial_chain_cumulative_commits_and_unrelated_reject(self):
        with TemporaryDirectory(prefix='prism-p102-', dir='/tmp') as td:
            repo = Path(td) / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo)
            base_sha = info['head']

            # Create 3 cumulative trial commits on top of base_sha touching distinct files
            (repo / 'workspace/cells/W_digital/rtl/core.v').write_text('module core(); /* A */ endmodule\n', encoding='utf-8')
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'trial A')
            sha_a = _git(repo, 'rev-parse', 'HEAD')

            (repo / 'workspace/cells/W_digital/design.json').write_text(json.dumps({'ok': True, 'area_um2': 11000, 'idd_ua': 70}) + '\n', encoding='utf-8')
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'trial B')
            sha_b = _git(repo, 'rev-parse', 'HEAD')

            (repo / 'workspace/cells/W_digital/rtl/core.v').write_text('module core(); /* A+C */ endmodule\n', encoding='utf-8')
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'trial C')
            sha_c = _git(repo, 'rev-parse', 'HEAD')

            chain = trials.verify_trial_chain(repo, base_sha, sha_c)
            self.assertEqual(chain['trial_commits'], [sha_a, sha_b, sha_c])
            self.assertEqual(chain['commit_range'], f'{base_sha}..{sha_c}')
            self.assertEqual(chain['apply_hint'], f'git cherry-pick {base_sha}..{sha_c}')

            # Applying range onto fresh branch at base_sha reproduces EXACT winning_tree_sha
            _git(repo, 'checkout', '-b', 'clean-apply', base_sha)
            _git(repo, 'cherry-pick', f'{base_sha}..{sha_c}')
            self.assertEqual(_git(repo, 'rev-parse', 'HEAD^{tree}'), chain['winning_tree_sha'])

            # Unrelated commit (not a descendant of base_sha) is rejected
            _git(repo, 'checkout', '--orphan', 'unrelated')
            _git(repo, 'commit', '--allow-empty', '-m', 'orphan')
            orphan_sha = _git(repo, 'rev-parse', 'HEAD')
            with self.assertRaises(ValueError):
                trials.verify_trial_chain(repo, base_sha, orphan_sha)

    # =========================================================================
    # P1-03: --receipts-in reuse preserves integration_results & work_results for hg2-layer0
    # =========================================================================
    def test_p1_03_receipts_reuse_preserves_integration_results_for_hg2_layer0(self):
        with TemporaryDirectory(prefix='prism-p103-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True, with_integration=True)
            head = info['head']
            receipts_p = base / 'receipts.json'
            art_dir = base / 'arts'

            # Run 1: executes W_digital and I_top, writes receipts
            rep1 = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True,
                receipts_out=receipts_p, artifacts_out=art_dir,
            )
            self.assertEqual(rep1['executed_works'], ['W_digital'])
            self.assertIn('I_top', rep1['integration_results'])

            # Run 2: reuses both W_digital and I_top from --receipts-in
            rep2 = oracle_runner.run_chip_dag(
                repo, head, head, allow_unfrozen_dry_run=True,
                receipts_in=receipts_p,
            )
            self.assertEqual(rep2['executed_works'], [])
            self.assertEqual(rep2['reused_works'], ['W_digital'])
            self.assertIn('W_digital', rep2['work_results'])
            self.assertIn('I_top', rep2['integration_results'])
            self.assertTrue(rep2['integration_results']['I_top'].get('reused'))
            self.assertEqual(rep2['integration_results']['I_top']['gate']['result'], 'Pass')

            # Feed reused dag_report directly into hg2-layer0 -> PASSES cleanly!
            rep2['freeze_verified'] = True
            dag_p = base / 'dag2.json'
            hg1_p = base / 'hg1.json'
            dag_p.write_bytes(canonical(rep2))
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1',
                'project': 'r23-audit',
                'epoch': 1,
                'commit_sha': head,
                'plan_sha256': rep2['plan_sha256'],
            }))
            # RC-04 (Decision B1): Reused unsigned receipts are blocked by default on official hg2-layer0
            l0_default = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_usd_cents=0, spent_cpu_minutes=0,
            )
            self.assertFalse(l0_default['all_can_tapeout'])
            self.assertTrue(any('unverified_reused_receipts' in b for b in l0_default['hard_blockers']))
            # Diagnostic opt-in restores P1-03 Layer-0 pass cleanly
            l0 = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_usd_cents=0, spent_cpu_minutes=0,
                allow_reused_receipts=True,
            )
            self.assertTrue(l0['all_can_tapeout'], l0)

    # =========================================================================
    # P1-04: Strict HG2 two-phase challenge (prepare -> sign -> record, expiry & replay reject)
    # =========================================================================
    def test_p1_04_strict_hg2_two_phase_challenge_and_replay_expiry_guards(self):
        with TemporaryDirectory(prefix='prism-p104-', dir='/tmp') as td:
            base = Path(td)
            fake_home = base / 'home'
            fake_home.mkdir(mode=0o700)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            repo_id = 55004
            engine_sha, ci_sha = 'a' * 40, 'b' * 40

            art_dir = base / 'arts'
            dag_rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            dag_rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            hg1_m = {'schema': 'prism.hg1-manifest/v1', 'project': 'r23-audit', 'epoch': 1, 'commit_sha': head, 'plan_sha256': dag_rep['plan_sha256']}
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical(hg1_m))
            l0_p = base / 'layer0.json'
            l0_res = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir,
                spent_usd_cents=0, spent_cpu_minutes=0, output_path=l0_p,
            )
            self.assertTrue(l0_res['all_can_tapeout'])

            audit_doc = {
                'schema': 'prism.hg2-reviewer-audit/v1',
                'candidate_id': l0_res['layer0']['candidate_id'],
                'reviewer_model': 'openai-codex/gpt-6.3-astra:high',
                'verdict': 'PASS_TO_HUMAN',
                'integrity_checks': {'hg1_oracle_intact': True, 'test_conditions_valid': True, 'physical_sanity_ok': True, 'no_margin_cliff': True},
                'findings': [],
                'waivers': [],
                'recommendation': 'APPROVE_TAPEOUT',
                'rationale': 'All checks verified',
            }
            audit_p = base / 'audit.json'
            audit_p.write_bytes(canonical(audit_doc))
            models_p = base / 'models.json'
            models_p.write_bytes(canonical(info['prism']))
            hg2_m = build_manifest(l0_res['layer0'], audit_doc, info['prism']['models'])
            hg2_m_p = base / 'hg2_manifest.json'
            hg2_m_p.write_bytes(canonical(hg2_m))
            assertion_p = base / 'assertion.json'
            assertion_p.write_bytes(canonical({'authenticatorData': 'AA==', 'clientDataJSON': 'AA==', 'signature': 'AA=='}))

            with patch.dict(os.environ, {'HOME': str(fake_home)}):
                # Register Strict YubiKey owner + freeze anchor
                yk_id = {'rp': personal.RP, 'credential': 'abcd1234', 'user_id': '9' * 64}
                personal.register_owner(
                    repo,
                    {
                        'schema': personal.YUBIKEY,
                        'repo': 'eleva4890/r23-audit-chip',
                        'repo_id': repo_id,
                        'approver': 'strict-op',
                        **yk_id,
                        'fingerprint': digest(yk_id),
                    },
                    mode='chip',
                )
                fake_freeze = {
                    'schema': 'prism.personal-freeze/v1',
                    'epoch': 1,
                    'repository_id': repo_id,
                    'subject_sha256': '4' * 64,
                    'decision_sha256': '5' * 64,
                    'merged_sha': head,
                    'contract_sha256': '6' * 64,
                    'hg1_manifest_sha256': digest(hg1_m),
                    'ralplan_sha256': '7' * 64,
                    'work': ['W_digital'],
                }
                fake_last = {'checkpoint': True, 'response': {'signed': {'decision': 'Approve', 'subject': {'ci': {'merge_sha': head}}}}}

                verified_challenges: list[str] = []
                def _fake_verify_chip_hg2(own, challenge_bytes, assertion):
                    verified_challenges.append(challenge_bytes.hex())

                with (
                    patch.object(hg2_chip.release, 'verify_local'),
                    patch.object(personal, 'history', return_value=(fake_last, 1, 'frozen')),
                    patch.object(approval, 'verify_oracle_freeze_locked', return_value=fake_freeze),
                    patch.object(webauthn, 'verify_chip_hg2', side_effect=_fake_verify_chip_hg2),
                ):
                    insp = hg2_chip.inspect_hg2(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=hg2_m_p, hg1_commit=head, artifacts_dir=art_dir,
                        dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                    )
                    sub_sha = insp['subject_sha256']

                    # Direct --decision without --prepare-challenge / --challenge-sha256 -> REJECTED!
                    with self.assertRaises(ValueError):
                        hg2_chip.record(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=hg2_m_p, human_decision='APPROVE_TAPEOUT',
                            confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                            dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                            webauthn_assertion_path=assertion_p,
                        )

                    # Phase 1: prepare challenge at t=1000 with TTL=60
                    prep = hg2_chip.prepare_strict_challenge(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=hg2_m_p, human_decision='APPROVE_TAPEOUT',
                        confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                        dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        ttl_sec=60, now_override=1000,
                    )
                    ch_hex = prep['challenge_sha256']

                    # Expired challenge (t=1061) -> REJECTED!
                    with self.assertRaises(ValueError) as ctx_exp:
                        hg2_chip.record(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=hg2_m_p, human_decision='APPROVE_TAPEOUT',
                            confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                            dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                            webauthn_assertion_path=assertion_p, challenge_sha256=ch_hex,
                            now_override=1061,
                        )
                    self.assertIn('expired', str(ctx_exp.exception))

                    # Phase 2 at t=1045 (different wall-clock timestamp!) -> SUCCEEDS with EXACT same challenge_sha256!
                    rec = hg2_chip.record(
                        repo, repo_id, base, engine_sha, ci_sha,
                        layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                        hg2_manifest_path=hg2_m_p, human_decision='APPROVE_TAPEOUT',
                        confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                        dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                        webauthn_assertion_path=assertion_p, challenge_sha256=ch_hex,
                        now_override=1045,
                    )
                    self.assertEqual(rec['status'], 'hg2_recorded')
                    self.assertEqual(verified_challenges[-1], ch_hex)

                    # Replaying the consumed challenge -> REJECTED!
                    with self.assertRaises(ValueError) as ctx_rep:
                        hg2_chip.record(
                            repo, repo_id, base, engine_sha, ci_sha,
                            layer0_path=l0_p, audit_path=audit_p, models_path=models_p,
                            hg2_manifest_path=hg2_m_p, human_decision='APPROVE_TAPEOUT',
                            confirm_subject=sub_sha, hg1_commit=head, artifacts_dir=art_dir,
                            dag_report_path=dag_p, hg1_manifest_path=hg1_p,
                            webauthn_assertion_path=assertion_p, challenge_sha256=ch_hex,
                            now_override=1050,
                        )
                    self.assertIn('consumed', str(ctx_rep.exception))

    # =========================================================================
    # P1-05: Compute budget hard caps MUST be enforced by HG2 Layer-0
    # =========================================================================
    def test_p1_05_compute_budget_hard_cap_enforcement(self):
        with TemporaryDirectory(prefix='prism-p105-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            info = _make_chip_repo(repo, emit_artifacts=True)
            head = info['head']
            art_dir = base / 'arts'
            dag_rep = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, artifacts_out=art_dir)
            dag_rep['freeze_verified'] = True
            dag_p, hg1_p = base / 'dag.json', base / 'hg1.json'
            dag_p.write_bytes(canonical(dag_rep))
            hg1_p.write_bytes(canonical({
                'schema': 'prism.hg1-manifest/v1', 'project': 'r23-audit', 'epoch': 1,
                'commit_sha': head, 'plan_sha256': dag_rep['plan_sha256'],
            }))

            # CPU exceeded (999999 > 120) -> BLOCKED!
            rc_cpu, out_cpu = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p), '--hg1-manifest', str(hg1_p),
                '--artifacts-dir', str(art_dir), '--spent-cpu-minutes', '999999', '--json',
            ])
            self.assertEqual(rc_cpu, 1)
            self.assertFalse(out_cpu['all_can_tapeout'])
            self.assertTrue(any('compute_budget_exceeded:cpu_minutes' in b for b in out_cpu['hard_blockers']))

            # USD exceeded (5000 > 1000) -> BLOCKED!
            rc_usd, out_usd = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p), '--hg1-manifest', str(hg1_p),
                '--artifacts-dir', str(art_dir), '--spent-usd-cents', '5000', '--json',
            ])
            self.assertEqual(rc_usd, 1)
            self.assertTrue(any('compute_budget_exceeded:usd_cents' in b for b in out_usd['hard_blockers']))

            # Tokens exceeded (600000 > 500000) -> BLOCKED!
            rc_tok, out_tok = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p), '--hg1-manifest', str(hg1_p),
                '--artifacts-dir', str(art_dir), '--spent-tokens', '600000', '--json',
            ])
            self.assertEqual(rc_tok, 1)
            self.assertTrue(any('compute_budget_exceeded:tokens' in b for b in out_tok['hard_blockers']))

            # Missing usage (spent_cpu_minutes=None) -> UNVERIFIED / BLOCKED!
            res_unver = hg2_chip.build_layer0_from_dag(
                repo, dag_p, hg1_p, artifacts_dir=art_dir, spent_cpu_minutes=None,
            )
            self.assertFalse(res_unver['all_can_tapeout'])
            self.assertTrue(any('compute_budget_unverified' in b for b in res_unver['hard_blockers']))

            # Attempts exceeded directly checked by evaluate_compute_budget_compliance
            v_att = evaluate_compute_budget_compliance({
                'hard_cap_usd_cents': 1000, 'spent_usd_cents': 0,
                'max_cpu_minutes': 120, 'spent_cpu_minutes': 10,
                'attempts_used': 5, 'max_attempts': 4, 'usage_verified': True,
            })
            self.assertTrue(any('compute_budget_exceeded:attempts' in v for v in v_att))

            # Within budget -> PASS
            rc_ok, out_ok = _run_cli([
                'hg2-layer0', '--root', str(repo), '--dag-report', str(dag_p), '--hg1-manifest', str(hg1_p),
                '--artifacts-dir', str(art_dir), '--spent-cpu-minutes', '10', '--spent-usd-cents', '50',
                '--spent-tokens', '10000', '--json',
            ])
            self.assertEqual(rc_ok, 0, out_ok)
            self.assertTrue(out_ok['all_can_tapeout'])

    # =========================================================================
    # P2-01: Contract float error must NOT misreport PDK & EDA as FAIL
    # =========================================================================
    def test_p2_01_contract_float_error_separates_chip_fail_from_pdk_eda(self):
        with TemporaryDirectory(prefix='prism-p201-', dir='/tmp') as td:
            repo = Path(td) / 'chip'
            repo.mkdir()
            _make_chip_repo(repo)
            # Inject forbidden floating-point literal into governance/contract.json
            (repo / 'governance/contract.json').write_text(
                '{\n  "schema": "prism.contract/v1",\n  "chip_name": "r23",\n  "pdk": "generic-demo",\n  "must": {"max_area_um2": 122.4}\n}\n',
                encoding='utf-8',
            )
            (repo / 'governance/toolchain.json').write_text(
                json.dumps({
                    'schema': 'prism.toolchain/v1',
                    'pdk': {'id': 'generic-demo', 'recipe': 'demo-pdk', 'revision': '2' * 40},
                    'tools': [{'id': 'demo-tool', 'version': '>=1.0'}],
                }) + '\n',
                encoding='utf-8',
            )

            # Case A: toolchain check independently passes when contract cross-check is skipped
            fake_tc_pass = {
                'pdk_ok': True,
                'eda_ok': True,
                'pdk': {'detail': 'generic-demo OK'},
                'tools': [{'id': 'demo-tool', 'detected': '1.2', 'ok': True, 'detail': 'demo-tool 1.2 OK'}],
                'containers': [],
                'next_command': 'prism toolchain plan',
            }
            with (
                patch.object(doctor, '_pi_rpc', return_value=(set(), set())),
                patch('prism_runtime.toolchain_runner.check_toolchain', return_value=fake_tc_pass) as mock_tc,
            ):
                rep = doctor.doctor(repo, mode='chip')
            self.assertFalse(rep['ok'])
            by_name = {c['name']: c for c in rep['checks']}
            self.assertEqual(by_name['chip']['status'], 'FAIL')
            self.assertIn('governance/contract.json', by_name['chip']['detail'])
            self.assertIn('must.max_area_um2', by_name['chip']['detail'])
            self.assertIn('expected integer, got float', by_name['chip']['detail'])
            # PDK & EDA ran independently and are NOT misreported as FAIL!
            self.assertEqual(by_name['pdk']['status'], 'PASS')
            self.assertEqual(by_name['eda']['status'], 'PASS')
            self.assertTrue(mock_tc.call_args.kwargs.get('skip_contract_crosscheck'))

            # Case B: if independent toolchain check cannot complete -> pdk & eda are SKIPPED (NOT FAIL!)
            with (
                patch.object(doctor, '_pi_rpc', return_value=(set(), set())),
                patch('prism_runtime.toolchain_runner.check_toolchain', side_effect=ValueError('unknown recipe')),
            ):
                rep_skip = doctor.doctor(repo, mode='chip')
            by_skip = {c['name']: c for c in rep_skip['checks']}
            self.assertEqual(by_skip['chip']['status'], 'FAIL')
            self.assertEqual(by_skip['pdk']['status'], 'SKIPPED')
            self.assertEqual(by_skip['eda']['status'], 'SKIPPED')
            self.assertIn('Contract validation failed', by_skip['pdk']['detail'])

            # Regression preservation: existing TT repo names without `prism-` prefix stay accepted!
            self.assertTrue(validate_repo_name('eleva4890/ttsky26e-existing-proj', mode='chip', role='chip_dev')['ok'])
            self.assertFalse(validate_repo_name('eleva4890/prism-mock-demo', mode='chip', role='chip_dev')['ok'])

    # =========================================================================
    # W5-P0-DAG-FIX (§6): Stale top GDS must NEVER pass HG2 via published_ports
    # =========================================================================
    def test_w5_p0_dag_fix_stale_top_gds_rejected_when_published_ports_unchanged(self):
        for label, rel_path, new_text in (
            ('rtl_body_changed', 'rtl/core.v', 'module core(); wire changed; endmodule\n'),
            ('sizing_changed', 'design.json', json.dumps({'ok': True, 'area_um2': 11000, 'idd_ua': 70}) + '\n'),
        ):
            with self.subTest(case=label), TemporaryDirectory(prefix='prism-s6-', dir='/tmp') as td:
                base = Path(td)
                repo = base / 'chip'
                repo.mkdir()
                head = _make_chip_repo(repo, emit_artifacts=True, with_integration=True)['head']
                rec_p = base / 'receipts.json'
                art_a = base / 'art_a'

                first = oracle_runner.run_chip_dag(
                    repo, head, head, allow_unfrozen_dry_run=True,
                    receipts_out=rec_p, artifacts_out=art_a,
                )
                old_gds = first['integration_results']['I_top']['measurement']['artifacts']['final_gds']

                # Candidate B modifies design inside W_digital while published_ports stays identical.
                (repo / 'workspace/cells/W_digital' / rel_path).write_text(new_text, encoding='utf-8')
                _git(repo, 'add', '.')
                _git(repo, 'commit', '-m', f'candidate-b-{label}')
                cand_b = _git(repo, 'rev-parse', 'HEAD')

                fresh = oracle_runner.run_chip_dag(
                    repo, head, cand_b, allow_unfrozen_dry_run=True, artifacts_out=base / 'fresh',
                )
                expected_gds = fresh['integration_results']['I_top']['measurement']['artifacts']['final_gds']
                if label == 'rtl_body_changed':
                    self.assertNotEqual(expected_gds, old_gds)

                for mode_name, out_dir in (
                    ('same_archive', art_a),
                    ('new_archive', base / 'art_new'),
                    ('no_archive', None),
                ):
                    with self.subTest(mode=mode_name):
                        rep = oracle_runner.run_chip_dag(
                            repo, head, cand_b, allow_unfrozen_dry_run=True,
                            receipts_in=rec_p,
                            **({'artifacts_out': out_dir} if out_dir is not None else {}),
                        )
                        self.assertEqual(rep['executed_works'], ['W_digital'])
                        self.assertFalse(rep['integration_results']['I_top'].get('reused'))
                        got_gds = rep['integration_results']['I_top']['measurement']['artifacts']['final_gds']
                        self.assertEqual(got_gds, expected_gds)

                        rep['freeze_verified'] = True
                        dag_p = base / f'dag_{mode_name}.json'
                        hg1_p = base / f'hg1_{mode_name}.json'
                        dag_p.write_bytes(canonical(rep))
                        hg1_p.write_bytes(canonical({
                            'schema': 'prism.hg1-manifest/v1',
                            'project': 'r23-audit',
                            'epoch': 1,
                            'commit_sha': head,
                            'plan_sha256': rep['plan_sha256'],
                        }))
                        cli_args = [
                            'hg2-layer0', '--root', str(repo),
                            '--dag-report', str(dag_p), '--hg1-manifest', str(hg1_p),
                            '--spent-usd-cents', '0', '--spent-cpu-minutes', '0',
                            *(['--artifacts-dir', str(out_dir)] if out_dir is not None else []),
                            '--json',
                        ]
                        rc, out = _run_cli(cli_args)
                        self.assertEqual(rc, 0, out)
                        self.assertFalse(out['can_tapeout'])
                        self.assertTrue(out['all_can_tapeout'])
                        self.assertEqual(out['layer0']['worktree_ref'], cand_b)
                        self.assertEqual(out['layer0']['tapeout_artifacts']['final_gds_sha256'], expected_gds)
                        if label == 'rtl_body_changed':
                            self.assertNotEqual(out['layer0']['tapeout_artifacts']['final_gds_sha256'], old_gds)

    def test_w5_p0_dag_fix_status_only_prunes_stale_integration_receipts_and_keeps_valid(self):
        with TemporaryDirectory(prefix='prism-s6-status-', dir='/tmp') as td:
            base = Path(td)
            repo = base / 'chip'
            repo.mkdir()
            head_a = _make_chip_repo(repo, emit_artifacts=True, with_integration=True)['head']
            rec_a = base / 'receipts_a.json'
            oracle_runner.run_chip_dag(
                repo, head_a, head_a, allow_unfrozen_dry_run=True,
                receipts_out=rec_a, artifacts_out=base / 'art_a',
            )
            raw_a = rec_a.read_bytes()
            bundle_a = json.loads(raw_a.decode('utf-8'))

            # Commit B changes RTL body (published_ports unchanged).
            (repo / 'workspace/cells/W_digital/rtl/core.v').write_text(
                'module core();wire f3;endmodule\n', encoding='utf-8',
            )
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'candidate-b-status-only')
            cand_b = _git(repo, 'rev-parse', 'HEAD')

            rec_b = base / 'receipts_b.json'
            oracle_runner.run_chip_dag(
                repo, head_a, cand_b, allow_unfrozen_dry_run=True,
                receipts_out=rec_b, artifacts_out=base / 'art_b',
            )
            raw_b = rec_b.read_bytes()
            bundle_b = json.loads(raw_b.decode('utf-8'))

            # Build mixed bundle (B's Work + A's I_top) and legacy bundle (B's I_top without W_digital.@design).
            rec_mixed = base / 'receipts_mixed.json'
            mixed_bundle = {
                **bundle_b,
                'integration_receipts': {'I_top': bundle_a['integration_receipts']['I_top']},
            }
            rec_mixed.write_bytes(canonical(mixed_bundle) + b'\n')
            raw_mixed = rec_mixed.read_bytes()

            rec_legacy = base / 'receipts_legacy.json'
            legacy_body = dict(bundle_b['integration_receipts']['I_top']['receipt'])
            legacy_body['recorded_inputs'] = {
                k: v for k, v in legacy_body['recorded_inputs'].items() if k != 'W_digital.@design'
            }
            legacy_bundle = {
                **bundle_b,
                'integration_receipts': {'I_top': {'receipt': legacy_body, 'receipt_sha256': digest(legacy_body)}},
            }
            rec_legacy.write_bytes(canonical(legacy_bundle) + b'\n')
            raw_legacy = rec_legacy.read_bytes()

            # All 3 stale cases via CLI `--status-only --receipts-out`:
            # exit 0, zero oracles executed, input bundle untouched, and stale I_top omitted from output bundle.
            for case_name, in_path, orig_bytes in (
                ('full_a_bundle', rec_a, raw_a),
                ('mixed_b_work_a_top', rec_mixed, raw_mixed),
                ('legacy_top_without_design_key', rec_legacy, raw_legacy),
            ):
                with self.subTest(case=case_name):
                    out_path = base / f'out_{case_name}.json'
                    rc, out = _run_cli([
                        'oracle-dag', '--root', str(repo), '--frozen', head_a, '--candidate', cand_b,
                        '--receipts-in', str(in_path), '--receipts-out', str(out_path), '--status-only', '--json',
                    ])
                    self.assertEqual(rc, 0, out)
                    self.assertEqual(out['executed_works'], [])
                    self.assertFalse(out['dag_status']['can_tapeout'])
                    self.assertEqual(out['dag_status']['nodes']['I_top']['status'], 'Stale')
                    self.assertIn('bind_changed:W_digital.@design', out['dag_status']['nodes']['I_top']['reasons'])
                    self.assertEqual(in_path.read_bytes(), orig_bytes)
                    written = json.loads(out_path.read_text(encoding='utf-8'))
                    self.assertNotIn('I_top', written.get('integration_receipts') or {})
                    if case_name == 'full_a_bundle':
                        self.assertNotIn('W_digital', written.get('receipts') or {})
                    else:
                        self.assertEqual(written['receipts']['W_digital'], bundle_b['receipts']['W_digital'])

            # Control: same candidate B with valid bundle preserves I_top identically in --receipts-out.
            out_ctrl = base / 'out_valid_b.json'
            rc_c, out_c = _run_cli([
                'oracle-dag', '--root', str(repo), '--frozen', head_a, '--candidate', cand_b,
                '--receipts-in', str(rec_b), '--receipts-out', str(out_ctrl), '--status-only', '--json',
            ])
            self.assertEqual(rc_c, 0, out_c)
            self.assertEqual(out_c['executed_works'], [])
            self.assertEqual(out_c['dag_status']['nodes']['I_top']['status'], 'Valid')
            self.assertEqual(rec_b.read_bytes(), raw_b)
            written_ctrl = json.loads(out_ctrl.read_text(encoding='utf-8'))
            self.assertEqual(
                written_ctrl['integration_receipts']['I_top'],
                bundle_b['integration_receipts']['I_top'],
            )


if __name__ == '__main__':
    unittest.main()
