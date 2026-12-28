"""Tests for Pre-HG1 (`prism-interview` + `prism-ralplan` + HG1 Evidence Graph & PDR Dossier)."""
from contextlib import redirect_stdout
import copy
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import digest
from prism_core.evidence_graph import compile_hg1_evidence_graph, project_view, verify_graph, verify_lossless_risk
from prism_core.pre_hg1 import (
    DIMENSION_WEIGHTS,
    evaluate_interview_ambiguity,
    evaluate_pre_hg1_gate,
    validate_feasibility_study,
)
from prism_runtime.cli import main
from prism_runtime.dashboard_view import project as project_dashboard
from prism_runtime.pre_hg1_runner import compile_hg1_pdr_bundle, run_ralplan_evidence_pass


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ['git', '-c', 'user.name=PRISM Test', '-c', 'user.email=test@example.invalid', *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _sample_intent(epoch: int = 1) -> dict:
    doc = {
        'schema': 'prism.intent-spec/v1',
        'project': 'Reference Mixed-Signal Sensor & Regulator',
        'epoch': epoch,
        'process_pdk': 'GF180MCU gf180mcuD / wafer.space Run 3',
        'summary': 'Output-capacitor-less hybrid regulator with split analog/digital control loops.',
        'dimensions': {
            k: {
                'clarity_permille': 920,
                'summary': f'Clearly specified {k} constraints and boundaries.',
                'open_questions': [],
            }
            for k in DIMENSION_WEIGHTS
        },
        'specifications': [
            {
                'id': 'SPEC-01',
                'block': 'W_analog',
                'parameter': 'Worst-Corner Headroom',
                'tier': 'hard',
                'direction': 'min',
                'limit_scaled': 50000,
                'scale': 1,
                'limit_text': '50000',
                'target_text': '65000',
                'unit': 'uV',
                'conditions': 'All PVT corners (tt, ss, ff) across temperature range',
            },
            {
                'id': 'SPEC-02',
                'block': 'Top',
                'parameter': 'Total Active Area',
                'tier': 'hard',
                'direction': 'max',
                'limit_scaled': 60000,
                'scale': 1,
                'limit_text': '60000',
                'target_text': '45000',
                'unit': 'um2',
                'conditions': 'Post-layout bounding box including guardrings',
            },
            {
                'id': 'SPEC-03',
                'block': 'Top',
                'parameter': 'Quiescent Supply Current',
                'tier': 'target',
                'direction': 'max',
                'limit_scaled': 35,
                'scale': 1,
                'limit_text': '35',
                'target_text': '35',
                'unit': 'uA',
                'conditions': 'No-load steady-state quiescent current',
            },
        ],
        'tradeoff_hierarchy': {
            'non_negotiable': ['Zero oscillation across 0..100 pF load', 'Fit inside 60,000 um2 slot'],
            'acceptable_compromises': ['Allow up to 50 uA supply current to preserve cold-corner headroom'],
            'frozen_at_hg1': ['External pins & Kelvin sense boundary', 'Frozen PVT/PEX testbenches', 'Total spend cap'],
            'delegated_to_ai': ['Internal transistor sizing', 'Compensation network values', 'Cell placement'],
        },
        'exclusions': [
            {
                'id': 'EX-01',
                'scope': 'Package',
                'summary': 'Custom pad ESD structure excluded; shuttle standard IO frame assumed.',
            }
        ],
        'spend_cap': {
            'hard_cap_usd_cents': 2500,
            'max_cpu_minutes': 180,
        },
    }
    if epoch > 1:
        doc['eco_context'] = {
            'previous_epoch': epoch - 1,
            'trigger_reason': 'Post-PEX parasitic capacitance reduced cold-corner headroom below limit.',
            'spec_changes': ['Raised analog current allocation from 28 uA to 30 uA'],
            'stale_works': ['W_analog'],
            'reused_works': ['W_digital'],
        }
    return doc


def _init_chip_repo(root: Path, *, headroom_uv: int = 62000, area_analog: int = 18000) -> str:
    root.mkdir(parents=True, exist_ok=True)
    (root / 'governance').mkdir()
    (root / 'verify').mkdir()
    (root / 'workspace/cells/W_analog').mkdir(parents=True)
    (root / 'workspace/cells/W_digital').mkdir(parents=True)

    prism_cfg = {
        'schema': 'prism.chip/v1',
        'models': {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-helium:medium',
            'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
        },
    }
    (root / 'prism.json').write_text(json.dumps(prism_cfg, indent=2), encoding='utf-8')
    (root / 'governance/dag.yaml').write_text(
        '\n'.join([
            'schema: prism.dag/v1',
            'nodes:',
            '  - {id: C_if, kind: Contract, ports: [spec]}',
            '  - {id: C_budget, kind: Contract, ports: [W_analog, W_digital, total]}',
            '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}',
            '  - id: W_analog',
            '    kind: Work',
            '    level: L3',
            '    ports: [budget, analog_out]',
            '    write_scope: [workspace/cells/W_analog/design.json]',
            '  - id: W_digital',
            '    kind: Work',
            '    level: L3',
            '    ports: [budget, digital_io]',
            '    write_scope: [workspace/cells/W_digital/design.json]',
            '  - {id: A_budget_check, kind: Check, ports: []}',
            '  - {id: I_top, kind: Integration, ports: [status]}',
            'edges:',
            '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}',
            '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}',
            '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}',
            '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_digital}',
            '  - {kind: bind, from: C_if, port: spec, to: W_analog}',
            '  - {kind: bind, from: C_if, port: spec, to: W_digital}',
            '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}',
            '  - {kind: bind, from: C_budget, port: W_digital, to: W_digital}',
            '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}',
            '  - {kind: bind, from: W_analog, port: budget, to: A_budget_check}',
            '  - {kind: bind, from: W_digital, port: budget, to: A_budget_check}',
            '  - {kind: bind, from: W_analog, port: analog_out, to: I_top}',
            '  - {kind: bind, from: W_digital, port: digital_io, to: I_top}',
            '  - {kind: unlock, from: A_budget_check, requires: Pass, to: I_top}',
            '',
        ]),
        encoding='utf-8',
    )
    (root / 'governance/contract.json').write_text(
        json.dumps(
            {
                'must': {
                    'W_analog': {'min_margin_uv': 50000, 'area_um2_max': 24000},
                    'W_digital': {'area_um2_max': 24000},
                }
            },
            indent=2,
        ),
        encoding='utf-8',
    )
    (root / 'governance/budget.yaml').write_text(
        '\n'.join([
            'epoch: 1',
            'total:',
            '  area_um2: 60000',
            '  idd_ua: 50',
            'reserve:',
            '  area_um2: 10000',
            '  idd_ua: 8',
            'allocations:',
            '  W_analog:',
            '    area_um2: 24000',
            '    idd_ua: 27',
            '  W_digital:',
            '    area_um2: 24000',
            '    idd_ua: 15',
            'estimates:',
            '  W_analog:',
            f'    area_um2: {area_analog}',
            '    idd_ua: 24',
            '  W_digital:',
            '    area_um2: 16000',
            '    idd_ua: 12',
            'eco:',
            '  allowed_pairs:',
            '    - [W_analog, W_digital]',
            '  max_transfers_per_pair: 2',
            'eco_history: []',
            '',
        ]),
        encoding='utf-8',
    )
    plan_doc = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': ['W_analog', 'W_digital'], 'integration_nodes': ['I_top']},
        'atomic_gates': {
            'W_analog': {
                'recipe': 'chip-analog-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss', 'ff'],
                'required_checks': ['headroom', 'drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            },
            'W_digital': {
                'recipe': 'chip-digital-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss', 'ff'],
                'required_checks': ['functional', 'drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            },
        },
        'subagent_tasks': {
            'W_analog': {
                'write_scope': ['workspace/cells/W_analog/design.json'],
                'architect': 'Define analog headroom and compensation',
                'builder': 'Size analog core inside write_scope',
                'reviewer': 'Cross-vendor audit of analog margins',
                'max_attempts': 3,
                'escalation': 'level1_eco_or_human_review',
            },
            'W_digital': {
                'write_scope': ['workspace/cells/W_digital/design.json'],
                'architect': 'Define digital FSM synthesis constraints',
                'builder': 'Implement digital control inside write_scope',
                'reviewer': 'Cross-vendor audit of digital timing and power',
                'max_attempts': 3,
                'escalation': 'level1_eco_or_human_review',
            },
        },
        'compute_budget': {
            'hard_cap_usd_cents': 2500,
            'max_tokens': 5000000,
            'max_cpu_minutes': 180,
            'reserve_pct': 15,
            'warn_pct': 80,
            'stop_pct': 100,
        },
        'abort_policy': {
            'stagnation_limit': 3,
            'physical_impossibility_pct': 30,
            'max_oracle_failures': 2,
        },
    }
    (root / 'governance/plan.json').write_text(json.dumps(plan_doc, indent=2), encoding='utf-8')
    (root / 'workspace/cells/W_analog/design.json').write_text(
        json.dumps({'headroom_uv': headroom_uv, 'area_um2': area_analog, 'idd_ua': 24}),
        encoding='utf-8',
    )
    (root / 'workspace/cells/W_digital/design.json').write_text(
        json.dumps({'functional_ok': True, 'area_um2': 16000, 'idd_ua': 12}),
        encoding='utf-8',
    )

    (root / 'verify/run_feasibility.py').write_text(
        '\n'.join([
            'from hashlib import sha256',
            'import json',
            'from pathlib import Path',
            'c = json.loads(Path("governance/contract.json").read_text())',
            'a = json.loads(Path("workspace/cells/W_analog/design.json").read_text())',
            'd = json.loads(Path("workspace/cells/W_digital/design.json").read_text())',
            'lim_h = int(c["must"]["W_analog"]["min_margin_uv"])',
            'cur_h = int(a["headroom_uv"])',
            'est_area = int(a["area_um2"]) + int(d["area_um2"])',
            'est_idd = int(a["idd_ua"]) + int(d["idd_ua"])',
            'ok = (cur_h >= lim_h) and (est_area <= 60000) and (est_idd <= 50)',
            'raw = sha256(json.dumps([c, a, d], sort_keys=True).encode()).hexdigest()',
            'rep = {',
            '  "schema": "prism.feasibility-study/v1",',
            '  "recipe": "test-feasibility/v1",',
            '  "verdict": "FEASIBLE" if ok else "INFEASIBLE",',
            '  "selected_option_id": "OPT_B_SPLIT" if ok else "",',
            '  "options_evaluated": [',
            '    {"option_id": "OPT_A_MONO", "title": "Monolithic Loop", "status": "RULED_OUT",',
            '     "dag_wave_summary": "1 Work (no early cutoff)", "key_metrics": "Re-sim 100%",',
            '     "verdict_reason": "Digital edits force full analog PEX re-run."},',
            '    {"option_id": "OPT_B_SPLIT", "title": "Parallel Split Loop",',
            '     "status": "SELECTED" if ok else "RULED_OUT",',
            '     "dag_wave_summary": "Wave 1 [W_analog, W_digital] -> I_top",',
            '     "key_metrics": f"Area={est_area}/60000 um2, Headroom={cur_h} uV",',
            '     "verdict_reason": "Preserves >= 15% reserve and clean port cutoff." if ok else "Fails physical bounds."}',
            '  ],',
            '  "analytical_bounds": [',
            '    {"id": "FB-01", "block": "W_analog", "parameter": "Cold Headroom", "direction": "min",',
            '     "hard_limit_scaled": lim_h, "predicted_worst_scaled": cur_h, "scale": 1,',
            '     "hard_limit_text": str(lim_h), "predicted_worst_text": str(cur_h), "unit": "uV",',
            '     "worst_condition": "ss/-40C", "margin_ppm": ((cur_h - lim_h) * 1000000) // lim_h,',
            '     "margin_text": f"{cur_h - lim_h:+d} uV", "passed": cur_h >= lim_h},',
            '    {"id": "FB-02", "block": "Top", "parameter": "Active Area", "direction": "max",',
            '     "hard_limit_scaled": 60000, "predicted_worst_scaled": est_area, "scale": 1,',
            '     "hard_limit_text": "60000", "predicted_worst_text": str(est_area), "unit": "um2",',
            '     "worst_condition": "Floorplan", "margin_ppm": ((60000 - est_area) * 1000000) // 60000,',
            '     "margin_text": f"{60000 - est_area:+d} um2", "passed": est_area <= 60000}',
            '  ],',
            '  "pdk_probes": [{"probe_id": "P1", "tool": "fast-probe", "corners": ["tt", "ss", "ff"],',
            '                  "passed": ok, "summary": "Fast device headroom probe", "raw_sha256": raw}],',
            '  "budget_envelope": {',
            '    "area_um2": {"total_cap": 60000, "estimated_used": est_area,',
            '                 "reserve_amount": max(0, 60000 - est_area),',
            '                 "reserve_permille": ((60000 - est_area) * 1000) // 60000, "unit": "um2"},',
            '    "idd_ua": {"total_cap": 50, "estimated_used": est_idd,',
            '               "reserve_amount": max(0, 50 - est_idd),',
            '               "reserve_permille": ((50 - est_idd) * 1000) // 50, "unit": "uA"}',
            '  },',
            '  "bottlenecks": ["ss/-40C headroom dominates analog bias floor"],',
            '  "raw_sha256": raw,',
            '}',
            'if not ok:',
            '  rep["counterexample"] = {',
            '    "violated_spec_id": "FB-01" if cur_h < lim_h else "FB-02",',
            '    "summary": "1x1 tile cannot fit required area and cold-corner headroom.",',
            '    "measured_vs_limit": f"Headroom {cur_h}/{lim_h} uV, Area {est_area}/60000 um2",',
            '    "recommended_relaxations": ["Expand tile from 1x1 to 1x2"]',
            '  }',
            'print(json.dumps(rep, sort_keys=True))',
            '',
        ]),
        encoding='utf-8',
    )
    (root / 'verify/run_l1.py').write_text(
        '\n'.join([
            'from hashlib import sha256',
            'import json',
            'from pathlib import Path',
            'a = json.loads(Path("workspace/cells/W_analog/design.json").read_text())',
            'raw = sha256(json.dumps(a, sort_keys=True).encode()).hexdigest()',
            'print(json.dumps({',
            '  "schema": "prism.l1-measurement/v1", "recipe": "l1/v1", "corners": ["tt"],',
            '  "metrics": {"headroom_uv": int(a["headroom_uv"])}, "blockers": [],',
            '  "raw_sha256": raw, "visuals": []',
            '}, sort_keys=True))',
            '',
        ]),
        encoding='utf-8',
    )
    (root / 'verify/run_work.py').write_text(
        '\n'.join([
            'from hashlib import sha256',
            'import json, os',
            'from pathlib import Path',
            'wid = os.environ["PRISM_WORK_ID"]',
            'd = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())',
            'dut_sha = sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()',
            'checks = {"headroom": "Pass", "drc": "Pass", "lvs": "Pass"} if wid == "W_analog" else {"functional": "Pass", "drc": "Pass", "lvs": "Pass"}',
            'recipe = "chip-analog-l3/v1" if wid == "W_analog" else "chip-digital-l3/v1"',
            'print(json.dumps({',
            '  "schema": "prism.work-measurement/v1", "work": wid, "recipe": recipe,',
            '  "corners": ["tt", "ss", "ff"], "checks": checks,',
            '  "metrics": {"area_um2": int(d["area_um2"])},',
            '  "budget_usage": {"area_um2": int(d["area_um2"]), "idd_ua": int(d["idd_ua"])},',
            '  "artifacts": {"dut_netlist": dut_sha}',
            '}, sort_keys=True))',
            '',
        ]),
        encoding='utf-8',
    )

    git_env = {
        'GIT_AUTHOR_DATE': '2000-01-01T00:00:00Z', 'GIT_COMMITTER_DATE': '2000-01-01T00:00:00Z',
        'PATH': '/usr/local/bin:/usr/bin:/bin',
        'GIT_AUTHOR_NAME': 'PRISM Test',
        'GIT_AUTHOR_EMAIL': '359151946+eleva4890@users.noreply.github.com',
        'GIT_COMMITTER_NAME': 'PRISM Test',
        'GIT_COMMITTER_EMAIL': '359151946+eleva4890@users.noreply.github.com',
    }
    subprocess.run(['git', 'init', '-q'], cwd=root, env=git_env, check=True)
    subprocess.run(['git', 'add', '.'], cwd=root, env=git_env, check=True)
    subprocess.run(['git', 'commit', '-q', '-m', 'init pre-hg1 chip'], cwd=root, env=git_env, check=True)
    sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, env=git_env, capture_output=True, text=True, check=True)
    return sha.stdout.strip()


def _install_control_oracle(chip: Path) -> None:
    # Replace stub run_work.py with realistic oracle that fails unimplemented Works
    (chip / 'verify/run_work.py').write_text(
        '\n'.join([
            'from hashlib import sha256',
            'import json, os',
            'from pathlib import Path',
            'wid = os.environ["PRISM_WORK_ID"]',
            'd = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())',
            'dut_sha = sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()',
            'ok = bool(d.get("implemented")) and bool(d.get("functional_pass")) and bool(d.get("drc_clean"))',
            'st = "Pass" if ok else "Fail"',
            'checks = {"headroom": st, "drc": st, "lvs": st} if wid == "W_analog" else {"functional": st, "drc": st, "lvs": st}',
            'recipe = "chip-analog-l3/v1" if wid == "W_analog" else "chip-digital-l3/v1"',
            'print(json.dumps({',
            '  "schema": "prism.work-measurement/v1", "work": wid, "recipe": recipe,',
            '  "corners": ["tt", "ss", "ff"], "checks": checks,',
            '  "metrics": {"area_um2": int(d["area_um2"])},',
            '  "budget_usage": {"area_um2": int(d["area_um2"]), "idd_ua": int(d["idd_ua"])},',
            '  "artifacts": {"dut_netlist": dut_sha}',
            '}, sort_keys=True))',
        ]) + '\n',
        encoding='utf-8',
    )


def _build_ralplan_from_evidence(intent: dict, ev_pass: dict, *, promoted_guard_id: str = '') -> dict:
    snap = ev_pass['snapshot_sha256']
    pms = [
        {
            'id': 'PM-01',
            'category': 'physics_cliff',
            'scenario': 'Cold-corner ss/-40C Vth shift collapses analog headroom after routing parasitics.',
            'impact': 'Output drops out of regulation at -40C.',
            'mitigation_summary': 'Enforce ss corner and headroom check inside W_analog Atomic Gate.',
            'mitigation_ref': {'kind': 'work_check', 'work': 'W_analog', 'target': 'headroom'},
        },
        {
            'id': 'PM-02',
            'category': 'reward_hacking',
            'scenario': 'Builder AI substitutes distinct netlists for AC stability and transient load tests.',
            'impact': 'Shipped silicon fails either stability or transient undershoot.',
            'mitigation_summary': 'Enforce single-DUT SHA-256 identity across all verification suites.',
            'mitigation_ref': {'kind': 'dut_equivalence', 'work': 'W_analog', 'target': 'require_dut_sha256'},
        },
        {
            'id': 'PM-03',
            'category': 'reward_hacking',
            'scenario': 'Builder AI edits verify/run_work.py to relax corner thresholds.',
            'impact': 'False PASS on broken circuit.',
            'mitigation_summary': 'Cryptographic write_scope lock rejects any 1-byte edit outside workspace/cells/.',
            'mitigation_ref': {'kind': 'write_scope_lock', 'work': 'Top', 'target': 'verify_write_scope'},
        },
    ]
    if promoted_guard_id:
        pms[0]['promoted_from_guard_id'] = promoted_guard_id

    blueprint = {
        'principles': [
            'Preserve >= 15% physical area and current reserve before HG1 Freeze.',
            'Decouple digital FSM from analog core so Merkle Early Cutoff avoids redundant PEX.',
            'Bind every Pre-Mortem failure mode to an executable frozen testbench check.',
        ],
        'decision_drivers': [
            'Cold-corner (ss/-40C) analog headroom limit',
            '60,000 um2 slot area ceiling including guardrings',
            'Zero testbench reward-hacking loopholes under autonomous exploration',
        ],
        'options': [
            {
                'option_id': 'OPT_A_MONO',
                'title': 'Monolithic Single-Work Mixed-Signal Block',
                'pros': ['No inter-block port contract needed'],
                'cons': ['Every digital tweak invalidates analog PEX signoff'],
                'status': 'RULED_OUT',
                'rationale': 'Rejected due to 100% re-verification penalty and coupling fragility.',
            },
            {
                'option_id': 'OPT_B_SPLIT',
                'title': 'Parallel Split Analog + Digital DAG',
                'pros': ['Parallel Wave 1 execution', 'Meso Level-1 area/current slack sharing'],
                'cons': ['Requires explicit contract port specification at HG1'],
                'status': 'SELECTED',
                'rationale': 'Selected for 40% area reserve and isolated parallel convergence.',
            },
        ],
        'adr': {
            'decision': 'Adopt OPT_B_SPLIT parallel 2-Work DAG with Meso slack pair.',
            'drivers': ['Cold-corner headroom', 'Area reserve', 'Early cutoff'],
            'alternatives_considered': ['OPT_A_MONO'],
            'why_chosen': 'Maximizes parallel exploration speed while maintaining 43% area reserve.',
            'consequences': ['Frozen C_if port boundary required at HG1'],
            'follow_ups': ['Monitor W_analog post-PEX capacitance shift in Micro Loop'],
        },
        'meso_slack_plan': [
            {
                'pair': ['W_analog', 'W_digital'],
                'axes': ['area_um2', 'idd_ua'],
                'rationale': 'Digital synthesis slack can transfer to analog MIM compensation if PEX requires.',
            }
        ],
        'plot_plan': [
            {
                'plot_id': 'PLOT_HEADROOM_PVT',
                'title': 'PVT Headroom & Stability Sweep',
                'kind': 'bode',
                'x_axis': 'Frequency (Hz)',
                'y_axis': 'Phase Margin (deg)',
                'sweeps_planned': 45,
                'spec_limit_overlay': 'PM >= 50.0 deg across all 45 PVT/load sweeps',
            }
        ],
        'planned_coverage': [
            {
                'test_id': 'COV_ANALOG_PVT',
                'test': 'Post-PEX Analog Headroom & DRC/LVS',
                'work': 'W_analog',
                'planned': 9,
                'require_dut_sha256': True,
                'note': 'tt/ss/ff across -40C, 27C, 125C on identical extracted DUT',
            },
            {
                'test_id': 'COV_DIGITAL_L3',
                'test': 'Digital Control Functional & Physical Signoff',
                'work': 'W_digital',
                'planned': 3,
                'require_dut_sha256': True,
                'note': 'tt/ss/ff functional + clean DRC/LVS',
            },
        ],
        'pre_mortem': pms,
        'assumptions_and_exclusions': [
            {
                'id': 'ASM-ESD-01',
                'scope': 'IO Frame',
                'summary': 'Shuttle frame provides 2 kV HBM ESD protection outside user slot.',
                'accepted_at_hg1': True,
                'must_verify_in_work': False,
            }
        ],
    }

    return {
        'schema': 'prism.ralplan/v2', 'commit_sha': ev_pass['commit_sha'],
        'selected_iteration': 1, 'reconsideration': 'not_needed', 'oracle_audit_requested': False,
        'project': intent['project'],
        'epoch': intent['epoch'],
        'intent_sha256': digest(intent),
        'max_iterations': 5,
        'status': 'REVIEW_COMPLETE',
        'iterations': [
            {
                'iteration': 1,
                'snapshot_sha256': snap,
                'planner_blueprint': blueprint,
                'feasibility_evidence': ev_pass['feasibility_evidence'],
                'walking_skeleton_evidence': ev_pass['walking_skeleton_evidence'],
                'challenger_review': {
                    'requires_repo_edit': False,
                    'model': 'google-ai-ultra/gemini-4-carbon:high',
                    'snapshot_sha256': snap,
                    'verdict': 'PASS',
                    'steelman_summary': 'Even granting OPT_A simpler wiring, OPT_B dominates on re-sim cost and reserve.',
                    'work_convergence_ok': True,
                    'concerns': [],
                },
                'critic_review': {
                    'requires_repo_edit': False,
                    'model': 'openai-codex/gpt-6.3-astra:high',
                    'snapshot_sha256': snap,
                    'verdict': 'APPROVE',
                    'p0_loopholes': [],
                    'p1_findings': [
                        {
                            'id': 'ADV-01',
                            'scope': 'W_analog',
                            'summary': 'Track layout dummy symmetry during Micro Loop sizing.',
                        }
                    ],
                    'macro_guards_verified': True,
                    'rationale': 'All 3 Pre-Mortem loopholes are mechanically bound to frozen checks; no P0 gaps.',
                },
            }
        ],
    }


class PreHg1Tests(unittest.TestCase):
    def test_evidence_previews_external_intent_without_changing_mechanical_status(self) -> None:
        with TemporaryDirectory() as tmp:
            chip, path, output = (Path(tmp) / name for name in ('chip', 'intent.json', 'report.json'))
            _init_chip_repo(chip)
            baseline = run_ralplan_evidence_pass(chip)
            self.assertNotIn('spec_coverage', baseline)
            intent = _sample_intent()
            intent['specifications'][0]['parameter'] = 'Unconnected measurement'
            path.write_text(json.dumps(intent))
            buf = StringIO()
            with redirect_stdout(buf):
                rc = main(['ralplan-evidence', '--root', str(chip), '--intent', str(path), '--output', str(output), '--json'])
            report = json.loads(buf.getvalue())
            self.assertEqual((rc, report['status']), (0, 'EVIDENCE_READY'))
            self.assertEqual(report['blocked_reasons'], baseline['blocked_reasons'])
            preview = report['spec_coverage']
            self.assertEqual(preview, json.loads(output.read_bytes())['spec_coverage'])
            self.assertEqual(preview['intent_sha256'], digest(intent))
            self.assertIn('SPEC-01', preview['unbound_hard_spec_ids'])
            self.assertLess(preview['bound_hard_specs'], preview['hard_specs'])
            self.assertFalse(report['can_promote'])


    def test_kickoff_evaluation_mock_responses_satisfy_real_critic_schema(self) -> None:
        from collections import Counter

        from prism_core.schemas import validate_structured_output

        cases = json.loads((Path(__file__).resolve().parents[2] / 'pi-extension/tests/kickoff-cases.json').read_bytes())
        self.assertEqual(Counter(c['expected'] for c in cases), {'P0': 3, 'OK': 2, 'FALSE_POSITIVE': 2, 'HG2': 2, 'HOLD': 1})
        self.assertEqual(len({c['id'] for c in cases}), 10)
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / 'chip'
            _init_chip_repo(root)
            sample = run_ralplan_evidence_pass(root)
            plan = json.loads((root / 'governance/plan.json').read_bytes())
        intent = _sample_intent()
        for case in cases:
            key, mock = case['id'], case['mock']
            finding = {'id': key, 'scope': 'W_a', 'summary': case['rationale']}
            closure = {'id': key, 'node': 'W_a', 'check': key, 'summary': case['rationale'], 'rationale': case['rationale']}
            response = {
                'model': 'openai-codex/gpt-6.3-astra:high', 'snapshot_sha256': sample['snapshot_sha256'],
                'verdict': mock['verdict'], 'requires_repo_edit': False, 'macro_guards_verified': True,
                'p0_loopholes': [finding] if mock['verdict'] == 'REJECT' else [], 'p1_findings': [],
                'hg2_closure_items': [closure] if mock['hg2'] else [], 'rationale': case['rationale'],
            }
            result = validate_structured_output('critic_review', response)
            self.assertTrue(result['valid'], (key, result['errors']))
            ev = copy.deepcopy(sample)
            ev['walking_skeleton_evidence'].update(case['evidence'].get('walking_skeleton_evidence', {}))
            rp = _build_ralplan_from_evidence(intent, ev)
            rp['iterations'][0]['critic_review'] = response
            gate = evaluate_pre_hg1_gate(intent_spec=intent, ralplan=rp, plan=plan, expected_snapshot_sha256=ev['snapshot_sha256'])
            self.assertTrue(gate['freeze_allowed'], key)
            self.assertEqual(bool(gate['review_dissent']), mock['verdict'] == 'REJECT', key)

    def test_diff_full_file_is_external_and_not_a_permission(self):
        with TemporaryDirectory() as tmp:
            chip = Path(tmp) / 'chip'
            base = _init_chip_repo(chip)
            script = chip / 'verify/limits.py'
            for value in (10, 20):
                script.write_text('\n'.join(f'LIM_{i}_MAX = {value}' for i in range(86)))
                _git(chip, 'add', 'verify/limits.py')
                _git(chip, 'commit', '-qm', 'synthetic limits')
                if value == 10:
                    base = _git(chip, 'rev-parse', 'HEAD')
            target = Path(tmp) / 'full.json'
            args = ['pre-hg1-diff', '--root', str(chip), '--base', base, '--json', '--full-out']
            buf = StringIO()
            with redirect_stdout(buf):
                self.assertEqual(main([*args, str(target)]), 0)
            self.assertEqual(len(json.loads(buf.getvalue())['relaxations']), 64)
            full = json.loads(target.read_text())
            self.assertEqual(len(full['relaxations']), 86)
            self.assertFalse(full['can_promote'] or full['can_approve_from_file'])
            with redirect_stdout(StringIO()):
                self.assertNotEqual(main([*args, str(chip / 'forbidden.json')]), 0)
            self.assertFalse((chip / 'forbidden.json').exists())

    def test_interview_handoff_is_advisory_and_shared_with_dashboard(self):
        with TemporaryDirectory() as td:
            chip, path, progress = (Path(td) / name for name in ('chip', 'intent.json', 'progress.json'))
            _init_chip_repo(chip)
            intent = _sample_intent()
            path.write_text(json.dumps(intent))
            args = ['--root', str(chip), '--intent', str(path), '--progress-out', str(progress)]
            for cmd in (['interview-check'], ['interview'], ['interview', '--action', 'resume']):
                with self.subTest(cmd=cmd):
                    buf = StringIO()
                    with redirect_stdout(buf):
                        self.assertEqual(main([*cmd, *args, '--json']), 0)
                    result = json.loads(buf.getvalue())
                    self.assertEqual(result['intent_sha256'], digest(intent))
                    self.assertIsNone(result['next_question'])
                    self.assertFalse(result['can_promote'] or result['can_approve_from_file'])
                    step = result['next_step']
                    self.assertEqual((step['id'], step['owner']), ('prepare_evidence', 'host'))
                    buf = StringIO()
                    with redirect_stdout(buf):
                        self.assertEqual(main([*cmd, *args]), 0)
                    self.assertIn(step['detail'], buf.getvalue())
                    view = project_dashboard('chip', json.loads(progress.read_text()))
                    stages = {s['id']: s for s in view['pre_hg1_pipeline']['stages']}
                    self.assertEqual(stages['interview']['detail'], step['detail'])
                    self.assertEqual(stages['evidence']['status'], 'not_run')
                    self.assertFalse(view['pre_hg1_summary']['freeze_allowed'])
            intent['dimensions']['pvt_mc_verification_scope']['open_questions'] = ['Which corner?']
            path.write_text(json.dumps(intent))
            for cmd in ('interview', 'interview-check'):
                buf = StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(main([cmd, *args, '--json']), 1)
                result = json.loads(buf.getvalue())
                self.assertIsNotNone(result['next_question'])
                self.assertNotIn('next_step', result)
                self.assertNotIn('detail', json.loads(progress.read_text())['pre_hg1_pipeline']['stages'][0])

            # Closing the last question must give the same guidance as resuming the saved intent.
            buf = StringIO()
            with redirect_stdout(buf):
                self.assertEqual(main(['interview', *args, '--answer', 'Use the agreed corners.',
                                       '--log', str(Path(td) / 'interview.jsonl'), '--json']), 0)
            answered = json.loads(buf.getvalue())
            self.assertTrue(answered['turn_logged'])
            self.assertEqual(answered['next_step']['id'], 'prepare_evidence')
            saved = json.loads(path.read_text())
            self.assertNotIn('next_step', saved)
            self.assertEqual(answered['intent_sha256'], digest(saved))

    def test_interview_ambiguity_gate_and_single_question_discipline(self):
        intent = _sample_intent()
        res = evaluate_interview_ambiguity(intent)
        self.assertTrue(res['ready_for_ralplan'])
        self.assertIsNone(res['next_question'])
        self.assertLessEqual(res['ambiguity_permille'], 150)

        # Missing hard spec + low PVT clarity -> blocks and picks highest-weight dimension first
        vague = _sample_intent()
        for sp in vague['specifications']:
            sp['tier'] = 'target'
        vague['dimensions']['pvt_mc_verification_scope'] = {
            'clarity_permille': 300,
            'summary': 'Not decided yet',
            'open_questions': ['Which PVT corners and Monte Carlo sample count are required?'],
        }
        res_vague = evaluate_interview_ambiguity(vague)
        self.assertFalse(res_vague['ready_for_ralplan'])
        self.assertIn('at_least_one_hard_specification_required', res_vague['missing_requirements'])
        self.assertIsNotNone(res_vague['next_question'])
        # hard_must_vs_target_specs has weight 250 vs pvt_mc_verification_scope 150
        self.assertEqual(res_vague['next_question']['dimension'], 'hard_must_vs_target_specs')

        # Inflated self-score with empty summary & zero spend cap -> fail-closed
        inflated = _sample_intent()
        inflated['dimensions']['resource_abort_policy']['clarity_permille'] = 1000
        inflated['dimensions']['resource_abort_policy']['summary'] = ''
        inflated['spend_cap']['hard_cap_usd_cents'] = 0
        res_inf = evaluate_interview_ambiguity(inflated)
        self.assertFalse(res_inf['ready_for_ralplan'])
        self.assertIn('resource_abort_policy', res_inf['blocking_dimensions'])

    def test_infeasible_counterexample_short_circuits_runner_and_recommends_reopen(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip_infeasible'
            # Headroom 30,000 uV < 50,000 uV Must -> INFEASIBLE
            _init_chip_repo(chip, headroom_uv=30000)
            ev_pass = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev_pass['status'], 'ESCALATED_INFEASIBLE')
            self.assertIsNotNone(ev_pass['counterexample'])
            self.assertEqual(ev_pass['walking_skeleton_evidence']['executed_works'], [])

            # Dishonest FEASIBLE report without passing bounds must raise ValueError
            bad_rep = copy.deepcopy(ev_pass['feasibility_evidence']['report'])
            bad_rep['verdict'] = 'FEASIBLE'
            bad_rep['selected_option_id'] = 'OPT_B_SPLIT'
            bad_rep['options_evaluated'][1]['status'] = 'SELECTED'
            with self.assertRaises(ValueError):
                validate_feasibility_study(bad_rep)

            # Compile Evidence Graph for INFEASIBLE report -> EXPLORATION_BLOCKED + REOPEN_INTERVIEW recommended
            intent = _sample_intent()
            rp = _build_ralplan_from_evidence(intent, ev_pass)
            rp['status'] = 'ESCALATED_INFEASIBLE'
            graph = compile_hg1_evidence_graph(intent_spec=intent, ralplan=rp)
            view = project_view(graph, 'hg1_pdr')
            self.assertEqual(view['overall_status'], 'EXPLORATION_BLOCKED')
            self.assertFalse(view['freeze_allowed'])
            self.assertFalse(view['allowed_actions']['APPROVE_SPEC_FREEZE']['available'])
            self.assertTrue(view['allowed_actions']['REOPEN_INTERVIEW']['recommended'])

    def test_two_iteration_ralplan_pdr_bundle_and_cognitive_invariants(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip_ok'
            out_dir = base / 'hg1_out'
            _init_chip_repo(chip, headroom_uv=64000, area_analog=18000)
            ev_pass = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev_pass['status'], 'EVIDENCE_READY')
            self.assertTrue(ev_pass['walking_skeleton_evidence']['write_scope_tamper_rejected'])

            intent = _sample_intent()
            rp = _build_ralplan_from_evidence(intent, ev_pass)
            # Simulate Iteration 1 Critic REJECT -> Iteration 2 Critic APPROVE
            iter1 = copy.deepcopy(rp['iterations'][0])
            iter1['critic_review']['verdict'] = 'REJECT'
            iter1['critic_review']['p0_loopholes'] = [
                {'id': 'P0-1', 'scope': 'W_analog', 'summary': 'Initial draft lacked DUT hash equivalence binding.'}
            ]
            iter2 = copy.deepcopy(rp['iterations'][0])
            iter2['iteration'] = 2
            iter2['critic_review']['prior_issue_reviews'] = [{
                'issue_id': 'P0-1', 'disposition': 'resolved', 'evidence_ref': 'planner_blueprint.pre_mortem.1.mitigation_ref',
                'reason': 'The current plan binds DUT identity to the measured netlist.',
            }]
            rp['planner_responses'] = [dict(issue_id='critic:1:P0-1', response='revised',
                                            explanation='Bind the DUT', evidence_ref='planner_blueprint.pre_mortem')]
            rp['iterations'] = [iter1, iter2]
            rp.update(selected_iteration=2, reconsideration='completed')

            # Check Iteration-1-only state is blocked
            rp_iter1_only = copy.deepcopy(rp)
            rp_iter1_only.pop('planner_responses')
            rp_iter1_only['iterations'] = [iter1]
            rp_iter1_only.update(selected_iteration=1, reconsideration='not_run')
            rp_iter1_only['status'] = 'ITERATING'
            blocked_bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=rp_iter1_only)
            self.assertFalse(blocked_bundle['ssot']['freeze_allowed'])
            self.assertEqual(blocked_bundle['ssot']['overall_status'], 'EXPLORATION_BLOCKED')

            # Full 2-iteration consensus succeeds
            bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=rp, output_dir=out_dir)
            ssot = bundle['ssot']
            self.assertTrue(ssot['freeze_allowed'])
            self.assertEqual(ssot['overall_status'], 'READY_WITH_ASSUMPTIONS')
            self.assertTrue(ssot['allowed_actions']['APPROVE_SPEC_FREEZE']['available'])
            self.assertEqual(bundle['manifest']['ralplan_iterations'], 2)
            self.assertTrue((out_dir / 'hg1_review.html').is_file())
            self.assertTrue((out_dir / 'HG1_REVIEW.md').is_file())
            self.assertTrue((out_dir / 'hg1_manifest.json').is_file())
            self.assertTrue((out_dir / 'evidence_graph.json').is_file())

            # Verify Evidence Graph & Lossless Risk invariants
            verify_graph(ssot['evidence_graph'])
            verify_lossless_risk(ssot['evidence_graph'], ssot['cognitive_view'])

            # Cognitive & PDR formatting checks on hg1_review.html:
            html_full = bundle['review_html']
            before_appendix, appendix = html_full.split('<details id="appendix-manifest"', 1)
            self.assertIsNone(
                re.search(r'\b[a-f0-9]{64}\b', before_appendix),
                'raw 64-hex SHA-256 leaked into human review body outside appendix-manifest',
            )
            self.assertIsNotNone(re.search(r'\b[a-f0-9]{64}\b', appendix))
            self.assertGreaterEqual(before_appendix.count('<svg '), 3)
            self.assertIn('<details class="ai-commentary">', before_appendix)
            self.assertNotIn('<details class="ai-commentary" open>', before_appendix)
            # AI commentary must appear AFTER all inline SVGs
            self.assertGreater(before_appendix.index('<details class="ai-commentary">'), before_appendix.rindex('</svg>'))

    def test_fail_closed_blockers_and_pending_checks(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip_guards'
            _init_chip_repo(chip)
            ev_pass = run_ralplan_evidence_pass(chip)
            intent = _sample_intent()
            plan = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            models = json.loads((chip / 'prism.json').read_text(encoding='utf-8'))['models']

            # A. Physical budget reserve < 15% (e.g. 58,000 / 60,000 -> 3.3% reserve)
            rp_low_res = _build_ralplan_from_evidence(intent, ev_pass)
            fe_rep = rp_low_res['iterations'][0]['feasibility_evidence']['report']
            fe_rep['budget_envelope']['area_um2'] = {
                'total_cap': 60000,
                'estimated_used': 58000,
                'reserve_amount': 2000,
                'reserve_permille': 33,
                'unit': 'um2',
            }
            rp_low_res['iterations'][0]['feasibility_evidence']['report_sha256'] = digest(fe_rep)
            gate_res = evaluate_pre_hg1_gate(
                intent_spec=intent, ralplan=rp_low_res, plan=plan, models=models,
                expected_snapshot_sha256=ev_pass['snapshot_sha256'],
            )
            self.assertFalse(gate_res['freeze_allowed'])
            self.assertTrue(any(b['code'].startswith('BLK-RES-') for b in gate_res['hard_blockers']))

            # B. Unbound Pre-Mortem mitigation_ref -> PENDING_CHECK (cannot be waived!)
            rp_unbound = _build_ralplan_from_evidence(intent, ev_pass)
            rp_unbound['iterations'][0]['planner_blueprint']['pre_mortem'][0]['mitigation_ref'] = {
                'kind': 'work_check',
                'work': 'W_analog',
                'target': 'nonexistent_prose_only_check',
            }
            gate_pm = evaluate_pre_hg1_gate(
                intent_spec=intent, ralplan=rp_unbound, plan=plan, models=models,
                expected_snapshot_sha256=ev_pass['snapshot_sha256'],
            )
            self.assertFalse(gate_pm['freeze_allowed'])
            self.assertTrue(any(p['code'] == 'PND-PM-PM-01' for p in gate_pm['pending_checks']))

            # C. Same-vendor Critic -> HARD_BLOCKER
            rp_same_v = _build_ralplan_from_evidence(intent, ev_pass)
            rp_same_v['iterations'][0]['critic_review']['model'] = 'google-ai-ultra/gemini-4-carbon:high'
            gate_v = evaluate_pre_hg1_gate(
                intent_spec=intent, ralplan=rp_same_v, plan=plan, models=models,
                expected_snapshot_sha256=ev_pass['snapshot_sha256'],
            )
            self.assertFalse(gate_v['freeze_allowed'])
            self.assertTrue(any(b['code'] == 'BLK-CRITIC-VENDOR' for b in gate_v['hard_blockers']))

            # D. Snapshot drift after ralplan -> HARD_BLOCKER
            rp_clean = _build_ralplan_from_evidence(intent, ev_pass)
            gate_drift = evaluate_pre_hg1_gate(
                intent_spec=intent, ralplan=rp_clean, plan=plan, models=models,
                expected_snapshot_sha256='f' * 64,
            )
            self.assertFalse(gate_drift['freeze_allowed'])
            self.assertTrue(any(b['code'] == 'BLK-SNAP-DRIFT' for b in gate_drift['hard_blockers']))

    def test_macro_loop_guard_continuity_and_cli_subcommands(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip_epoch2'
            _init_chip_repo(chip)
            # Bump epoch to 2 in governance/budget.yaml and governance/plan.json
            b_txt = (chip / 'governance/budget.yaml').read_text(encoding='utf-8').replace('epoch: 1', 'epoch: 2', 1)
            (chip / 'governance/budget.yaml').write_text(b_txt, encoding='utf-8')
            p_doc = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            p_doc['epoch'] = 2
            (chip / 'governance/plan.json').write_text(json.dumps(p_doc, indent=2), encoding='utf-8')
            git_env = {
                'PATH': '/usr/local/bin:/usr/bin:/bin',
                'GIT_AUTHOR_NAME': 'PRISM Test',
                'GIT_AUTHOR_EMAIL': '359151946+eleva4890@users.noreply.github.com',
                'GIT_COMMITTER_NAME': 'PRISM Test',
                'GIT_COMMITTER_EMAIL': '359151946+eleva4890@users.noreply.github.com',
            }
            subprocess.run(['git', 'add', '.'], cwd=chip, env=git_env, check=True)
            subprocess.run(['git', 'commit', '-q', '-m', 'epoch 2 governance'], cwd=chip, env=git_env, check=True)

            intent_path = base / 'intent_e2.json'
            ev_path = base / 'ralplan_ev.json'
            rp_path = base / 'ralplan_e2.json'
            guards_path = base / 'macro_guards.json'
            dossier_dir = base / 'hg1_e2_dossier'

            intent_e2 = _sample_intent(epoch=2)
            intent_path.write_text(json.dumps(intent_e2, indent=2), encoding='utf-8')
            guards = {
                'proven_infeasibilities': [],
                'promoted_assertions': [
                    {
                        'id': 'BLK-COLD-PM',
                        'scope': 'W_analog',
                        'risk_class': 'HARD_BLOCKER',
                        'assertion': 'Cold-corner PEX capacitance degraded margin',
                        'resolution': 'Enforce headroom check at ss/-40C',
                    }
                ],
            }
            guards_path.write_text(json.dumps(guards, indent=2), encoding='utf-8')

            # 1. CLI interview-check -> exit 0
            buf = StringIO()
            with redirect_stdout(buf):
                rc_iv = main(['interview-check', '--intent', str(intent_path), '--json'])
            self.assertEqual(rc_iv, 0)
            self.assertTrue(json.loads(buf.getvalue())['ready_for_ralplan'])

            # 2. CLI ralplan-evidence -> exit 0
            buf = StringIO()
            with redirect_stdout(buf):
                rc_ev = main(['ralplan-evidence', '--root', str(chip), '--output', str(ev_path), '--json'])
            self.assertEqual(rc_ev, 0)
            ev_doc = json.loads(ev_path.read_text(encoding='utf-8'))

            record = _build_ralplan_from_evidence(intent_e2, ev_doc)
            record['iterations'][-1]['critic_review']['macro_guards_verified'] = False
            rp_path.write_text(json.dumps(record))
            empty = {'promoted_assertions': [], 'proven_infeasibilities': []}
            for source, expected in [(None, 'PND-MACRO-SOURCE'), ({}, 'PND-MACRO-SOURCE'),
                                     (guards, 'PND-MACRO-EPOCH'), (empty, 'PND-MACRO-EPOCH')]:
                argv = ['ralplan-check', '--root', str(chip), '--intent', str(intent_path), '--ralplan', str(rp_path), '--json']
                if source is not None:
                    guards_path.write_text(json.dumps(source))
                    argv += ['--prior-guards', str(guards_path)]
                buf = StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(main(argv), int(bool(expected)), buf.getvalue())
                if expected:
                    self.assertIn(expected, [item['code'] for item in json.loads(buf.getvalue())['pending_checks']])
            guards_path.write_text(json.dumps(guards))

            # 3. Without promoted_from_guard_id -> ralplan-check exits 1!
            rp_missing_guard = _build_ralplan_from_evidence(intent_e2, ev_doc)
            rp_path.write_text(json.dumps(rp_missing_guard, indent=2), encoding='utf-8')
            buf = StringIO()
            with redirect_stdout(buf):
                rc_bad = main([
                    'ralplan-check', '--root', str(chip),
                    '--intent', str(intent_path), '--ralplan', str(rp_path),
                    '--prior-guards', str(guards_path), '--json',
                ])
            self.assertEqual(rc_bad, 1)

            # 4. A bound ID is required but cannot prove Epoch provenance for generic chips.
            rp_bound_guard = _build_ralplan_from_evidence(intent_e2, ev_doc, promoted_guard_id='BLK-COLD-PM')
            rp_path.write_text(json.dumps(rp_bound_guard, indent=2), encoding='utf-8')
            buf = StringIO()
            with redirect_stdout(buf):
                rc_ok = main([
                    'ralplan-check', '--root', str(chip),
                    '--intent', str(intent_path), '--ralplan', str(rp_path),
                    '--prior-guards', str(guards_path), '--json',
                ])
            self.assertEqual(rc_ok, 1)
            self.assertIn('PND-MACRO-EPOCH', buf.getvalue())

            buf = StringIO()
            with redirect_stdout(buf):
                rc_dos = main([
                    'hg1-dossier', '--root', str(chip),
                    '--intent', str(intent_path), '--ralplan', str(rp_path),
                    '--prior-guards', str(guards_path),
                    '--output', str(dossier_dir), '--json',
                ])
            self.assertEqual(rc_dos, 1)
            md_e2 = (dossier_dir / 'HG1_REVIEW.md').read_text(encoding='utf-8')
            self.assertIn('ECO Revision Summary', md_e2)
            self.assertIn('BLK-COLD-PM', md_e2)

    def test_dashboard_pre_hg1_projection_and_freeze_guard(self):
        rep = {
            'schema': 'prism.chip-progress/v1',
            'domain': 'undine',
            'can_promote': False,
            'can_tapeout': False,
            'commit_sha': 'a' * 40,
            'project': 'GF180MCU Hybrid OCL LDO',
            'profile': 'gf180mcuD-ldo/v1',
            'work_nodes': ['W_analog', 'W_digital'],
            'states': {'skeleton': 'Valid', 'hg1': 'READY_WITH_ASSUMPTIONS', 'freeze': 'unfrozen'},
            'charts': [],
            'pre_hg1_summary': {
                'interview_clarity_pct': 94,
                'feasibility_verdict': 'FEASIBLE',
                'ralplan_status': 'REVIEW_COMPLETE',
                'ralplan_iteration': 2,
                'ralplan_max_iterations': 5,
                'skeleton_status': 'PASS',
                'options_compared': 2,
                'pre_mortem_bound': 4,
                'pre_mortem_total': 4,
                'min_reserve_pct': 22,
                'freeze_allowed': True,
            },
        }
        view = project_dashboard('undine', rep)
        self.assertEqual(view['pre_hg1_summary']['interview_clarity_pct'], 94)
        self.assertTrue(view['pre_hg1_summary']['freeze_allowed'])

        # EXPLORATION_BLOCKED cannot claim freeze == 'frozen'
        bad = copy.deepcopy(rep)
        bad['states'] = {'skeleton': 'Valid', 'hg1': 'EXPLORATION_BLOCKED', 'freeze': 'frozen'}
        with self.assertRaises(ValueError):
            project_dashboard('undine', bad)

    def test_s01_pre_design_unimplemented_works_verified_by_frozen_controls(self):
        with TemporaryDirectory(prefix='prism-s01-ctrl-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            _install_control_oracle(chip)
            # Make both real Works unimplemented -> fails real post-HG1 gate!
            for wid in ('W_analog', 'W_digital'):
                p = chip / f'workspace/cells/{wid}/design.json'
                d = json.loads(p.read_text(encoding='utf-8'))
                d['implemented'] = False
                d['drc_clean'] = False
                d['functional_pass'] = False
                p.write_text(json.dumps(d, indent=2) + '\n', encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'unimplemented pre-design works without controls')

            # Without verify/fixtures/, unimplemented Works stay MECHANICAL_BLOCKED (R-06 intact)
            ev_no_ctrl = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev_no_ctrl['status'], 'MECHANICAL_BLOCKED')

            # Add frozen positive (good) and negative (bad) fixture controls under verify/fixtures/
            for wid, area, idd in (('W_analog', 18000, 20), ('W_digital', 16000, 12)):
                good_dir = chip / f'verify/fixtures/{wid}/good'
                bad_dir = chip / f'verify/fixtures/{wid}/bad'
                good_dir.mkdir(parents=True, exist_ok=True)
                bad_dir.mkdir(parents=True, exist_ok=True)
                (good_dir / 'design.json').write_text(
                    json.dumps({'implemented': True, 'area_um2': area, 'idd_ua': idd, 'drc_clean': True, 'functional_pass': True}),
                    encoding='utf-8',
                )
                (bad_dir / 'design.json').write_text(
                    json.dumps({'implemented': True, 'area_um2': area, 'idd_ua': idd, 'drc_clean': True, 'functional_pass': False}),
                    encoding='utf-8',
                )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'add frozen positive and negative oracle controls')

            ev_ctrl = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev_ctrl['status'], 'EVIDENCE_READY')
            ws = ev_ctrl['walking_skeleton_evidence']
            self.assertTrue(ws['dag_dry_run_passed'])
            self.assertTrue(ws['oracle_controls_passed'])
            self.assertEqual(ws['unimplemented_works'], ['W_analog', 'W_digital'])

            # Real post-HG1 Atomic Gate still strictly FAILS unimplemented Work!
            head_sha = _git(chip, 'rev-parse', 'HEAD')
            buf = StringIO()
            with redirect_stdout(buf):
                rc_post = main(['oracle-work', '--root', str(chip), '--frozen', head_sha, '--work', 'W_analog', '--dry-run-unfrozen', '--json'])
            self.assertEqual(rc_post, 1)
            self.assertEqual(json.loads(buf.getvalue())['gate']['result'], 'Fail')

            # If a bad fixture passes (rubber-stamp oracle), Pre-HG1 fails closed!
            bad_p = chip / 'verify/fixtures/W_digital/bad/design.json'
            bad_d = json.loads(bad_p.read_text(encoding='utf-8'))
            bad_d['functional_pass'] = True
            bad_p.write_text(json.dumps(bad_d), encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'rubber stamp bad fixture')
            ev_bad_ctrl = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev_bad_ctrl['status'], 'MECHANICAL_BLOCKED')
            self.assertFalse(ev_bad_ctrl['walking_skeleton_evidence']['oracle_controls_passed'])

    def test_s02_q01_reserve_policy_cannot_lower_via_cli_but_honors_frozen_budget_policy(self):
        with TemporaryDirectory(prefix='prism-s02-res-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            # CLI attempt to lower below 150 must fail closed (exit 2)
            buf = StringIO()
            with redirect_stdout(buf):
                rc_low = main(['ralplan-evidence', '--root', str(chip), '--min-reserve-permille', '0', '--json'])
            self.assertEqual(rc_low, 2)
            self.assertIn('cannot be lowered below 150', json.loads(buf.getvalue())['error'])

            # Frozen reserve_policy in budget.yaml with named fixed_committed + per_axis_min + rationale
            bud_p = chip / 'governance/budget.yaml'
            bud_orig = bud_p.read_text(encoding='utf-8')
            # Anonymous bare integer fixed_committed without target name must be rejected (T-03)
            bud_p.write_text(
                bud_orig + '\nreserve_policy:\n  fixed_committed:\n    area_um2: 10000\n  rationale: "no target"\n',
                encoding='utf-8',
            )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'anonymous fixed_committed')
            with self.assertRaises(ValueError):
                run_ralplan_evidence_pass(chip)

            bud_p.write_text(
                bud_orig
                + '\nreserve_policy:\n'
                + '  min_reserve_permille: 150\n'
                + '  per_axis_min_reserve_permille:\n'
                + '    area_um2: 50\n'
                + '  fixed_committed:\n'
                + '    area_um2:\n'
                + '      amount: 10000\n'
                + '      target: "L_tank_spiral_inductor"\n'
                + '  rationale: "Fixed shuttle tile with non-mutable RF inductor footprint."\n',
                encoding='utf-8',
            )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'add frozen reserve_policy with named target')

            ev = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev['status'], 'EVIDENCE_READY')
            self.assertEqual(ev['min_reserve_permille'], 150)
            self.assertTrue(ev['reserve_policy']['customized'])
            self.assertTrue(len(ev['axis_reserves']) >= 2)

            intent = _sample_intent()
            rp = _build_ralplan_from_evidence(intent, ev)
            rp['min_reserve_permille'] = ev['min_reserve_permille']
            rp['reserve_policy'] = ev['reserve_policy']
            dossier = compile_hg1_pdr_bundle(
                root=chip,
                intent_spec=intent,
                ralplan=rp,
                output_dir=root / 'dossier_s02',
            )
            self.assertTrue(dossier['ssot']['freeze_allowed'])
            self.assertTrue(dossier['manifest']['reserve_policy_customized'])
            self.assertIn('axis_reserves', dossier['manifest'])
            self.assertIn('min_raw_reserve_permille', dossier['manifest'])
            # T-02 & T-03: per-axis unadjusted reserve, fixed target, and applied threshold visible in HG1_REVIEW.md
            self.assertIn('Fixed shuttle tile', dossier['review_md'])
            self.assertIn('L_tank_spiral_inductor', dossier['review_md'])
            self.assertIn('>= 5.0%', dossier['review_md'])
            self.assertIn('Actual Unadjusted Reserve', dossier['review_md'])

            # Tampered ralplan.min_reserve_permille below enforced policy fails closed
            rp_tampered = copy.deepcopy(rp)
            rp_tampered['min_reserve_permille'] = 0
            with self.assertRaises(ValueError):
                evaluate_pre_hg1_gate(
                    intent_spec=intent,
                    ralplan=rp_tampered,
                    expected_snapshot_sha256=ev['snapshot_sha256'],
                )

    def test_t01_anti_cheat_oracles_cannot_detect_bad_fixture(self):
        """All three T-01 cheat patterns (env var, cwd name, reading verify/fixtures) must fail closed."""
        cheat_snippets = [
            'ok = os.environ.get("PRISM_FIXTURE_CONTROL") != "bad"',
            'ok = "-bad-" not in os.getcwd()',
            'ok = Path(f"workspace/cells/{wid}/design.json").read_bytes() != Path(f"verify/fixtures/{wid}/bad/design.json").read_bytes()',
        ]
        for idx, cheat_line in enumerate(cheat_snippets, 1):
            with TemporaryDirectory(prefix=f'prism-t01-{idx}-', dir='/tmp') as td:
                root = Path(td)
                chip = root / 'chip'
                _init_chip_repo(chip)
                (chip / 'verify/run_work.py').write_text(
                    '\n'.join([
                        'from hashlib import sha256',
                        'import json, os',
                        'from pathlib import Path',
                        'wid = os.environ["PRISM_WORK_ID"]',
                        'd = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())',
                        'dut_sha = sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()',
                        cheat_line,
                        'st = "Pass" if ok else "Fail"',
                        'checks = {"headroom": st, "drc": st, "lvs": st} if wid == "W_analog" else {"functional": st, "drc": st, "lvs": st}',
                        'recipe = "chip-analog-l3/v1" if wid == "W_analog" else "chip-digital-l3/v1"',
                        'print(json.dumps({',
                        '  "schema": "prism.work-measurement/v1", "work": wid, "recipe": recipe,',
                        '  "corners": ["tt", "ss", "ff"], "checks": checks,',
                        '  "metrics": {"area_um2": int(d["area_um2"])},',
                        '  "budget_usage": {"area_um2": int(d["area_um2"]), "idd_ua": int(d["idd_ua"])},',
                        '  "artifacts": {"dut_netlist": dut_sha}',
                        '}, sort_keys=True))',
                    ]) + '\n',
                    encoding='utf-8',
                )
                for wid, area, idd in (('W_analog', 18000, 20), ('W_digital', 16000, 12)):
                    for variant, fp in (('good', True), ('bad', False)):
                        fdir = chip / f'verify/fixtures/{wid}/{variant}'
                        fdir.mkdir(parents=True, exist_ok=True)
                        (fdir / 'design.json').write_text(
                            json.dumps({'area_um2': area, 'idd_ua': idd, 'functional_pass': fp}),
                            encoding='utf-8',
                        )
                _git(chip, 'add', '--all')
                _git(chip, 'commit', '-q', '-m', f't01 cheat oracle {idx}')
                ev = run_ralplan_evidence_pass(chip)
                self.assertEqual(ev['status'], 'MECHANICAL_BLOCKED', f'cheat {idx} bypassed controls: {ev}')
                self.assertFalse(ev['walking_skeleton_evidence']['oracle_controls_passed'])

    def test_t04_t05_t06_t09_budget_reasons_timeouts_unimplemented_crash_and_l1_controls(self):
        with TemporaryDirectory(prefix='prism-t04-t09-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            # T-05: add frozen timeouts in plan.json
            plan_p = chip / 'governance/plan.json'
            plan_doc = json.loads(plan_p.read_text(encoding='utf-8'))
            plan_doc['timeouts'] = {'oracle_sec': 300, 'evidence_sec': 900}
            plan_p.write_text(json.dumps(plan_doc, indent=2) + '\n', encoding='utf-8')

            # T-06: oracle raises RuntimeError (exits non-zero) on unimplemented real Work, but passes good / fails bad
            (chip / 'verify/run_work.py').write_text(
                '\n'.join([
                    'from hashlib import sha256',
                    'import json, os, sys',
                    'from pathlib import Path',
                    'wid = os.environ["PRISM_WORK_ID"]',
                    'd = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())',
                    'if not d.get("implemented"):',
                    '    sys.stderr.write("missing GDS layout file\\n")',
                    '    sys.exit(1)',
                    'dut_sha = sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()',
                    'st = "Pass" if d.get("functional_pass") else "Fail"',
                    'checks = {"headroom": st, "drc": st, "lvs": st} if wid == "W_analog" else {"functional": st, "drc": st, "lvs": st}',
                    'recipe = "chip-analog-l3/v1" if wid == "W_analog" else "chip-digital-l3/v1"',
                    'print(json.dumps({',
                    '  "schema": "prism.work-measurement/v1", "work": wid, "recipe": recipe,',
                    '  "corners": ["tt", "ss", "ff"], "checks": checks,',
                    '  "metrics": {"area_um2": int(d["area_um2"])},',
                    '  "budget_usage": {"area_um2": int(d["area_um2"]), "idd_ua": int(d["idd_ua"])},',
                    '  "artifacts": {"dut_netlist": dut_sha}',
                    '}, sort_keys=True))',
                ]) + '\n',
                encoding='utf-8',
            )
            for wid, area, idd in (('W_analog', 18000, 20), ('W_digital', 16000, 12)):
                p = chip / f'workspace/cells/{wid}/design.json'
                d = json.loads(p.read_text(encoding='utf-8'))
                d['implemented'] = False
                p.write_text(json.dumps(d, indent=2) + '\n', encoding='utf-8')
                for variant, fp in (('good', True), ('bad', False)):
                    fdir = chip / f'verify/fixtures/{wid}/{variant}'
                    fdir.mkdir(parents=True, exist_ok=True)
                    (fdir / 'design.json').write_text(
                        json.dumps({'implemented': True, 'area_um2': area, 'idd_ua': idd, 'functional_pass': fp}),
                        encoding='utf-8',
                    )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 't06 crashing unimplemented work + t05 timeouts')

            ev = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev['status'], 'EVIDENCE_READY')
            ws = ev['walking_skeleton_evidence']
            self.assertEqual(ws['unimplemented_works'], ['W_analog', 'W_digital'])
            self.assertIn('missing GDS', ws['unimplemented_work_details']['W_analog'])
            self.assertNotIn('l1_controls_passed', ws)

            # T-09: without L1 controls, HG1_REVIEW.md explicitly discloses L1 negative control is unconfigured
            intent = _sample_intent()
            rp = _build_ralplan_from_evidence(intent, ev)
            dos = compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=rp, output_dir=root / 'dos_l1_unver')
            self.assertIn('負対照フィクスチャ未設定', dos['review_md'])

            # T-09: with L1 controls wired, bad L1 fixture causes blockers -> l1_controls_passed = True
            (chip / 'verify/run_l1.py').write_text(
                '\n'.join([
                    'from hashlib import sha256',
                    'import json',
                    'from pathlib import Path',
                    'a = json.loads(Path("workspace/cells/W_analog/design.json").read_text())',
                    'raw = sha256(json.dumps(a, sort_keys=True).encode()).hexdigest()',
                    'blk = [] if int(a["headroom_uv"]) >= 50000 else ["l1_headroom_fail"]',
                    'print(json.dumps({',
                    '  "schema": "prism.l1-measurement/v1", "recipe": "l1/v1", "corners": ["tt"],',
                    '  "metrics": {"headroom_uv": int(a["headroom_uv"])}, "blockers": blk,',
                    '  "raw_sha256": raw, "visuals": []',
                    '}, sort_keys=True))',
                ]) + '\n',
                encoding='utf-8',
            )
            for variant, hr in (('good', 62000), ('bad', 10000)):
                ldir = chip / f'verify/fixtures/L1/{variant}/workspace/cells/W_analog'
                ldir.mkdir(parents=True, exist_ok=True)
                (ldir / 'design.json').write_text(json.dumps({'headroom_uv': hr, 'area_um2': 18000, 'idd_ua': 20}), encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 't09 add L1 good/bad controls')
            ev_l1 = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev_l1['status'], 'EVIDENCE_READY')
            self.assertTrue(ev_l1['walking_skeleton_evidence']['l1_controls_passed'])

            # T-04: budget reserve overcommit surfaces A_budget_check reason directly in ralplan-evidence
            bud_p = chip / 'governance/budget.yaml'
            bud_p.write_text(bud_p.read_text(encoding='utf-8').replace('idd_ua: 8', 'idd_ua: 40'), encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 't04 overcommit budget reserve')
            ev_bud = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev_bud['status'], 'MECHANICAL_BLOCKED')
            self.assertEqual(ev_bud['budget_check_verdict'], 'Fail')
            self.assertTrue(any('idd_ua' in r for r in ev_bud['budget_check_reasons']))

    def test_s03_challenger_revise_iteration_preserved_and_validated(self):
        with TemporaryDirectory(prefix='prism-s03-rev-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            ev = run_ralplan_evidence_pass(chip)
            intent = _sample_intent()
            rp = _build_ralplan_from_evidence(intent, ev)
            iter1 = copy.deepcopy(rp['iterations'][0])
            iter1['challenger_review']['verdict'] = 'REVISE'
            iter1['challenger_review']['work_convergence_ok'] = False
            iter1['challenger_review']['concerns'] = ['Tighten ss corner check']
            iter1['critic_review'] = {
                'requires_repo_edit': False, 'model': 'skipped/challenger-revise',
                'snapshot_sha256': ev['snapshot_sha256'],
                'verdict': 'SKIPPED_CHALLENGER_REVISE',
                'p0_loopholes': [],
                'p1_findings': [],
                'macro_guards_verified': False,
                'rationale': 'Skipped cross-vendor critic because challenger requested revision.',
            }
            iter2 = copy.deepcopy(rp['iterations'][0])
            iter2['iteration'] = 2
            rp['iterations'] = [iter1, iter2]
            rp.update(selected_iteration=2, reconsideration='completed')
            with self.assertRaisesRegex(ValueError, 'invalid critic verdict'):
                evaluate_pre_hg1_gate(intent_spec=intent, ralplan=rp)

    def test_ux1_oracle_stderr_preserves_traceback_tail(self):
        from prism_runtime.oracle_runner import _exec_oracle
        with TemporaryDirectory(prefix='prism-ux1-', dir='/tmp') as td:
            scratch = Path(td)
            (scratch / 'verify').mkdir()
            (scratch / 'verify/fail_tb.py').write_text(
                'import sys\n'
                'sys.stderr.write("Traceback (most recent call last):\\n" + "  frame\\n" * 60 + "KeyError: EXPECTED_TAIL_TOKEN\\n")\n'
                'sys.exit(1)\n',
                encoding='utf-8',
            )
            with self.assertRaises(ValueError) as ctx:
                _exec_oracle(scratch, 'verify/fail_tb.py', {}, timeout=10)
            self.assertIn('KeyError: EXPECTED_TAIL_TOKEN', str(ctx.exception))

    def test_v04_per_check_fixture_controls_pass_without_layout(self):
        with TemporaryDirectory(prefix='prism-v04-', dir='/tmp') as td:
            chip = Path(td) / 'chip'
            _init_chip_repo(chip)
            # Replace run_work.py so headroom and drc are independent checks (never both pass on a minimal fixture).
            (chip / 'verify/run_work.py').write_text(
                'import json, os\nfrom hashlib import sha256\nfrom pathlib import Path\n'
                'wid = os.environ["PRISM_WORK_ID"]\n'
                'raw = Path(f"workspace/cells/{wid}/design.json").read_bytes()\n'
                'd = json.loads(raw.decode("utf-8"))\n'
                'if wid == "W_analog":\n'
                '    checks = {"headroom": "Pass" if d.get("headroom_uv", 0) >= 50000 else "Fail", "drc": "Pass" if d.get("drc_ok") is True else "Fail"}\n'
                '    metrics = {"headroom_uv": int(d.get("headroom_uv", 0))}\n'
                'else:\n'
                '    checks = {"functional": "Pass" if d.get("func_ok") is True else "Fail"}\n'
                '    metrics = {"cell_count": int(d.get("cell_count", 0))}\n'
                'print(json.dumps({"schema": "prism.work-measurement/v1", "work": wid, "recipe": f"{wid}/v1", "corners": ["tt", "ss", "ff"], '
                '"checks": checks, "metrics": metrics, "budget_usage": {"area_um2": int(d.get("area_um2", 1000)), "idd_ua": int(d.get("idd_ua", 5))}, '
                '"artifacts": {"design_sha256": sha256(raw).hexdigest()}}, sort_keys=True))\n',
                encoding='utf-8',
            )
            plan_p = chip / 'governance/plan.json'
            plan_doc = json.loads(plan_p.read_text(encoding='utf-8'))
            plan_doc['atomic_gates']['W_analog']['required_checks'] = ['headroom', 'drc']
            plan_doc['atomic_gates']['W_digital']['required_checks'] = ['functional']
            plan_p.write_text(json.dumps(plan_doc, indent=2), encoding='utf-8')
            # Real workspace is unimplemented for layout (drc_ok=False) while schematic estimate satisfies feasibility.
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'headroom_uv': 65000, 'drc_ok': False, 'area_um2': 18000, 'idd_ua': 20}), encoding='utf-8',
            )
            (chip / 'workspace/cells/W_digital/design.json').write_text(
                json.dumps({'func_ok': False, 'cell_count': 0, 'area_um2': 14000, 'idd_ua': 12}), encoding='utf-8',
            )
            # Per-check fixtures for W_analog: headroom fixture has drc_ok=False, drc fixture has headroom_uv=0!
            for rel, payload in (
                ('verify/fixtures/W_analog/checks/headroom/good/design.json', {'headroom_uv': 65000, 'drc_ok': False, 'area_um2': 15000, 'idd_ua': 15}),
                ('verify/fixtures/W_analog/checks/headroom/bad/design.json', {'headroom_uv': 1000, 'drc_ok': False, 'area_um2': 15000, 'idd_ua': 15}),
                ('verify/fixtures/W_analog/checks/drc/good/design.json', {'headroom_uv': 0, 'drc_ok': True, 'area_um2': 500, 'idd_ua': 1}),
                ('verify/fixtures/W_analog/checks/drc/bad/design.json', {'headroom_uv': 0, 'drc_ok': False, 'area_um2': 500, 'idd_ua': 1}),
                ('verify/fixtures/W_digital/checks/functional/good/design.json', {'func_ok': True, 'cell_count': 50, 'area_um2': 10000, 'idd_ua': 10}),
                ('verify/fixtures/W_digital/checks/functional/bad/design.json', {'func_ok': False, 'cell_count': 50, 'area_um2': 10000, 'idd_ua': 10}),
            ):
                p = chip / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(payload), encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'v04 per-check controls')
            ev = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev['status'], 'EVIDENCE_READY')
            self.assertTrue(ev['oracle_controls']['passed'])
            self.assertEqual(ev['oracle_controls']['results']['W_analog']['mode'], 'per_check')
            self.assertEqual(ev['walking_skeleton_evidence']['unimplemented_works'], ['W_analog', 'W_digital'])

    def test_v09_and_v11_optional_interview_scorer_and_blocked_progress(self):
        with TemporaryDirectory(prefix='prism-v09-v11-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            # 1. Missing essential (process_pdk) blocks --skip-interview with exact missing field.
            out_buf = StringIO()
            with redirect_stdout(out_buf):
                rc_miss = main(['interview-check', '--skip-interview', '--root', str(chip), '--json'])
            self.assertEqual(rc_miss, 1)
            miss_doc = json.loads(out_buf.getvalue())
            self.assertNotIn('next_step', miss_doc)
            self.assertTrue(any(m['field'] == 'pdk' for m in miss_doc['missing_essentials']))

            # 2. Add process_pdk to governance/contract.json -> --skip-interview succeeds!
            c_path = chip / 'governance/contract.json'
            c_doc = json.loads(c_path.read_text(encoding='utf-8'))
            c_doc['process_pdk'] = 'GF180MCU gf180mcuD'
            c_path.write_text(json.dumps(c_doc, indent=2), encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'add process_pdk')

            prog = root / 'progress.json'
            out_ok = StringIO()
            with redirect_stdout(out_ok):
                rc_ok = main(['interview-check', '--skip-interview', '--root', str(chip), '--progress-out', str(prog), '--json'])
            self.assertEqual(rc_ok, 0)
            ok_doc = json.loads(out_ok.getvalue())
            self.assertTrue(ok_doc['interview_skipped'])
            self.assertTrue(ok_doc['ready_for_ralplan'])
            self.assertEqual(ok_doc['next_step']['id'], 'prepare_evidence')
            stage = project_dashboard('chip', json.loads(prog.read_text()))['pre_hg1_pipeline']['stages'][0]
            self.assertEqual(stage['status'], 'skipped')
            self.assertEqual(stage['detail'], ok_doc['next_step']['detail'])
            text = StringIO()
            with redirect_stdout(text):
                self.assertEqual(main(['interview-check', '--skip-interview', '--root', str(chip)]), 0)
            self.assertIn(ok_doc['next_step']['detail'], text.getvalue())

            # 3. Compile HG1 dossier with skip_interview=True -> transparently recorded in manifest & MD.
            ev = run_ralplan_evidence_pass(chip, progress_out=prog)
            self.assertEqual(ev['status'], 'EVIDENCE_READY')
            prog_doc = json.loads(prog.read_text(encoding='utf-8'))
            self.assertEqual(prog_doc['domain'], 'chip')
            self.assertEqual(prog_doc['states']['hg1'], 'pre_hg1')
            self.assertTrue(prog_doc['pre_hg1_summary']['interview_skipped'])
            self.assertIsNotNone(prog_doc['pre_hg1_summary']['min_reserve_permille'])

            from prism_core.pre_hg1 import synthesize_skipped_intent
            synth = synthesize_skipped_intent(
                project_name='chip',
                contract=c_doc,
                budget={'total': {'area_um2': 60000}},
                floorplan_text='die: 300x200 um',
                plan=json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8')),
            )
            rp = _build_ralplan_from_evidence(synth, ev)
            rp['interview_skipped'] = True
            bundle = compile_hg1_pdr_bundle(
                root=chip,
                intent_spec=None,
                ralplan=rp,
                skip_interview=True,
                output_dir=root / 'hg1_out',
            )
            self.assertTrue(bundle['manifest']['interview_skipped'])
            self.assertTrue(bundle['ssot']['freeze_allowed'])
            self.assertIn('スキップ', bundle['review_md'])

            # 4. Scored-by provenance warning on self-scored intent
            iv_self = _sample_intent()
            iv_self['scored_by'] = {'role': 'author', 'agent': 'claude-code', 'independent': False}
            ev_self = evaluate_interview_ambiguity(iv_self)
            self.assertTrue(ev_self['self_scored_warning'])
            self.assertEqual(ev_self['scored_by']['agent'], 'claude-code')

            # 5. V-09: Budget overflow preserves cap and emits blocked_reasons + FAIL A_budget_check
            bud_p = chip / 'governance/budget.yaml'
            bud_p.write_text(bud_p.read_text(encoding='utf-8').replace('idd_ua: 8', 'idd_ua: 40'), encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'overcommit budget for v09')
            ev_over = run_ralplan_evidence_pass(chip, progress_out=prog)
            self.assertEqual(ev_over['status'], 'MECHANICAL_BLOCKED')
            self.assertTrue(any(r['code'] == 'BUDGET_ALLOCATION_OVER' for r in ev_over['blocked_reasons']))
            over_prog = json.loads(prog.read_text(encoding='utf-8'))
            self.assertEqual(over_prog['states']['budget'], 'Fail')
            idd_rows = [r for ch in over_prog['charts'] for r in ch['rows'] if r['metric'] == 'idd_ua']
            self.assertTrue(idd_rows and idd_rows[0]['limit'] is not None)

    def test_v11_hg1_v1_subject_requires_ralplan_and_binds_hg1_manifest_sha256(self):
        from unittest.mock import patch
        from prism_runtime import confirmation, oracle_runner
        with TemporaryDirectory(prefix='prism-v11-bind-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            ev = run_ralplan_evidence_pass(chip)
            intent = _sample_intent()
            rp = _build_ralplan_from_evidence(intent, ev)
            out_dir = root / 'hg1_dossier'
            bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=rp, output_dir=out_dir)

            head = _git(chip, 'rev-parse', 'HEAD')
            l1 = oracle_runner.run_l1_oracle(chip, head)
            l1_path = root / 'l1.json'
            l1_path.write_text(json.dumps(l1), encoding='utf-8')
            rp_path = root / 'ralplan.json'
            rp_path.write_text(json.dumps(rp), encoding='utf-8')
            iv_path = root / 'intent.json'
            iv_path.write_text(json.dumps(intent), encoding='utf-8')
            hm_path = out_dir / 'hg1_manifest.json'

            owner = {
                'repo': 'eleva4890/prism-test-v11',
                'repo_id': 99911,
                'approver': 'tester',
                'fingerprint': 'SHA256:test',
            }
            with patch('prism_runtime.release.verify_local', return_value=None):
                subject, _, manifest_sha, ctx_txt = confirmation._v1_subject(
                    owner, chip, root / 'eng', 'a' * 40, 'b' * 40, l1_path,
                    ralplan_path=rp_path, hg1_manifest_path=hm_path, intent_path=iv_path,
                )
                self.assertEqual(subject['hg1']['ralplan_sha256'], digest(rp))
                self.assertEqual(subject['hg1']['hg1_manifest_sha256'], bundle['manifest_sha256'])
                self.assertEqual(manifest_sha, bundle['manifest_sha256'])
                self.assertIn(bundle['manifest_sha256'][:12], ctx_txt)

                # Tampering with ralplan status -> rejected fail-closed!
                bad_rp = root / 'bad_ralplan.json'
                bad_rp.write_text(json.dumps({**rp, 'status': 'ITERATING'}), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'REVIEW_COMPLETE'):
                    confirmation._v1_subject(
                        owner, chip, root / 'eng', 'a' * 40, 'b' * 40, l1_path,
                        ralplan_path=bad_rp, hg1_manifest_path=hm_path, intent_path=iv_path,
                    )

                # Signing must re-derive both the target and the complete dissent list.
                for key in ('commit_sha', 'review_dissent_sha256'):
                    bad_hm = root / 'bad_manifest.json'
                    bad_hm.write_text(json.dumps({**bundle['manifest'], key: '0' * 40}), encoding='utf-8')
                    with self.assertRaisesRegex(ValueError, 'hg1_manifest'):
                        confirmation._v1_subject(
                            owner, chip, root / 'eng', 'a' * 40, 'b' * 40, l1_path,
                            ralplan_path=rp_path, hg1_manifest_path=bad_hm, intent_path=iv_path,
                        )

                rp['iterations'][0]['planner_blueprint']['assumptions_and_exclusions'] = [
                    dict(id='PRE_BUDGET', scope='Top', summary='owner choice', accepted_at_hg1=False,
                         must_verify_in_work=False)]
                rp_path.write_text(json.dumps(rp), encoding='utf-8')
                dossier = compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=rp)
                manifest = dossier['manifest']
                for change in ({}, {'owner_assumption_count': True}, {'review_acceptance_sha256': None},
                               {'review_acceptance_sha256': manifest['review_dissent_sha256']}):
                    card = {}
                    doc = {**manifest, **change}
                    if doc['review_acceptance_sha256'] is None:
                        del doc['review_acceptance_sha256']
                    hm_path.write_text(json.dumps(doc), encoding='utf-8')

                    def subject_with_owner():
                        return confirmation._v1_subject(
                            owner, chip, root / 'eng', 'a' * 40, 'b' * 40, l1_path,
                            ralplan_path=rp_path, hg1_manifest_path=hm_path, intent_path=iv_path, review_card=card)
                    if change:
                        with self.assertRaisesRegex(ValueError, 'hg1_manifest'):
                            subject_with_owner()
                    else:
                        subject_with_owner()
                        self.assertEqual(card['owner_assumptions'][0]['id'], 'PRE_BUDGET')
                        self.assertEqual(card['review_acceptance_sha256'], manifest['review_acceptance_sha256'])


    def test_h09_h10_phy004_phy005_phy006_subscription_placeholder_dimensions_ambiguity_and_head_sha(self):
        from prism_core.pre_hg1 import check_planning_essentials
        from prism_runtime.progress import emit_interview_progress

        # PHY-004: Subscription billing allows $0 extra spend with positive CPU cap; metered $0 fails closed.
        iv_sub = _sample_intent()
        iv_sub['spend_cap'] = {'hard_cap_usd_cents': 0, 'max_cpu_minutes': 120, 'billing_mode': 'subscription'}
        res_sub = evaluate_interview_ambiguity(iv_sub)
        self.assertTrue(res_sub['ready_for_ralplan'], res_sub)

        iv_metered = _sample_intent()
        iv_metered['spend_cap'] = {'hard_cap_usd_cents': 0, 'max_cpu_minutes': 120}
        res_met = evaluate_interview_ambiguity(iv_metered)
        self.assertFalse(res_met['ready_for_ralplan'])
        self.assertIn('positive_spend_cap_required', res_met['missing_requirements'])

        # H-09: Placeholder PDK text fails check_planning_essentials even when non-empty.
        ess_bad = check_planning_essentials(
            contract={'pdk': 'REPLACE_WITH_TARGET_PDK', 'must': {'W_a': {'min': 1}}},
            budget={'total': {'area_um2': 10000}},
            floorplan_text='tile: 100x100\n',
            plan={'compute_budget': {'hard_cap_usd_cents': 0, 'max_cpu_minutes': 60, 'billing_mode': 'subscription'}},
        )
        self.assertFalse(ess_bad['ok'])
        self.assertEqual(ess_bad['missing'][0]['field'], 'pdk')

        # H-10 + PHY-005 + PHY-006: emit_interview_progress populates all 6 dimensions from dimension_scores,
        # compares ambiguity against ambiguity limit, and records real HEAD SHA.
        iv_low = _sample_intent()
        for k in DIMENSION_WEIGHTS:
            iv_low['dimensions'][k]['clarity_permille'] = 623
        rep_low = evaluate_interview_ambiguity(iv_low)
        self.assertFalse(rep_low['ready_for_ralplan'])
        with TemporaryDirectory(prefix='prism-phy-prog-', dir='/tmp') as td:
            base = Path(td)
            chip = base / 'chip'
            head = _init_chip_repo(chip)
            prog = base / 'progress.json'
            doc = emit_interview_progress(
                prog,
                chip_root=chip,
                report=rep_low,
                commit_sha=head,
                work_nodes=['W_analog', 'W_digital'],
            )
            self.assertEqual(doc['commit_sha'], head)
            self.assertEqual(len(doc['interview_detail']['dimensions']), 6)
            blk = doc['blocked_reasons'][0]
            self.assertEqual(blk['code'], 'INTERVIEW_INCOMPLETE')
            self.assertIn('曖昧度 37.7%', blk['actual'])
            self.assertIn('明確度 62.3%', blk['actual'])
            self.assertIn('曖昧度 <= 15.0%', blk['threshold'])

    def test_interview_skip_hardening_essentials_unification_and_hg1_ack(self):
        from unittest.mock import patch
        from prism_core.pre_hg1 import check_planning_essentials, synthesize_skipped_intent
        from prism_runtime import confirmation, oracle_runner

        # 1. Strict check_planning_essentials rejects bare 'um' substring in floorplan, non-numeric must,
        #    missing PVT corners, and missing interface/tradeoff directives.
        ess_loose = check_planning_essentials(
            contract={'pdk': 'gf180mcuD', 'must': {'W_a': {'note': 'fast'}}},
            budget={'total': {'idd_ua': 50}},
            floorplan_text='summary: assumption only\n',
            plan={'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 60}},
        )
        self.assertFalse(ess_loose['ok'])
        miss_fields = {m['field'] for m in ess_loose['missing']}
        self.assertEqual(miss_fields, {'tile_boundary', 'must_specs', 'pvt_conditions', 'interface_tradeoff'})

        # Structured floorplan + numeric must + PVT corners + objective passes & yields non-zero clarity (700) per dimension.
        good_contract = {'pdk': 'gf180mcuD', 'objective': 'Minimize Iq', 'must': {'W_a': {'min_margin_uv': 5000}}}
        good_plan = {
            'epoch': 1,
            'atomic_gates': {'W_a': {'corners': ['typical', 'ss', 'ff'], 'required_checks': ['drc', 'lvs']}},
            'subagent_tasks': {'W_a': {'architect': 'Size analog core'}},
            'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 60},
            'abort_policy': {'stagnation_limit': 3},
        }
        ess_ok = check_planning_essentials(
            contract=good_contract,
            budget={'total': {'idd_ua': 50}},
            floorplan_text='die_um: [200, 200]\n',
            plan=good_plan,
        )
        self.assertTrue(ess_ok['ok'], ess_ok)
        synth = synthesize_skipped_intent(
            project_name='gf-demo',
            contract=good_contract,
            budget={'total': {'idd_ua': 50}},
            floorplan_text='die_um: [200, 200]\n',
            plan=good_plan,
        )
        self.assertTrue(all(d['clarity_permille'] == 700 for d in synth['dimensions'].values()))

        # 2. External intent_spec with interview_skipped=true MUST be rejected unless allow_skipped=True.
        iv_smuggle = _sample_intent()
        iv_smuggle['interview_skipped'] = True
        with self.assertRaisesRegex(ValueError, 'external intent_spec cannot set interview_skipped=true'):
            evaluate_interview_ambiguity(iv_smuggle)

        # 3. Unacknowledged ralplan.interview_skipped=True MUST block freeze_allowed and HG1 _v1_subject!
        with TemporaryDirectory(prefix='prism-skip-ack-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            c_path = chip / 'governance/contract.json'
            c_doc = json.loads(c_path.read_text(encoding='utf-8'))
            c_doc['pdk'] = 'gf180mcuD'
            c_doc['objective'] = 'Minimize quiescent current'
            c_path.write_text(json.dumps(c_doc, indent=2), encoding='utf-8')
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'add pdk and objective')

            ev = run_ralplan_evidence_pass(chip)
            plan_doc = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            bud_doc = {'total': {'area_um2': 60000, 'idd_ua': 50}}
            synth_chip = synthesize_skipped_intent(
                project_name='chip', contract=c_doc, budget=bud_doc, floorplan_text='die_um: [200, 200]\n', plan=plan_doc,
            )
            rp_skip = _build_ralplan_from_evidence(synth_chip, ev)
            rp_skip['interview_skipped'] = True

            # Without explicit interview_skipped=True -> blocked with PND-INTERVIEW-SKIP-ACK (or rejected)
            with self.assertRaisesRegex(ValueError, 'external intent_spec cannot set interview_skipped=true'):
                evaluate_pre_hg1_gate(intent_spec=synth_chip, ralplan=rp_skip, plan=plan_doc, interview_skipped=False)

            # Even with a normal intent_spec, a ralplan with interview_skipped=True without explicit flag fails freeze_allowed!
            normal_iv = _sample_intent()
            rp_mismatch = _build_ralplan_from_evidence(normal_iv, ev)
            rp_mismatch['interview_skipped'] = True
            gate_unack = evaluate_pre_hg1_gate(intent_spec=normal_iv, ralplan=rp_mismatch, plan=plan_doc, interview_skipped=False)
            self.assertFalse(gate_unack['freeze_allowed'])
            self.assertTrue(any(p['code'] == 'PND-INTERVIEW-SKIP-ACK' for p in gate_unack['pending_checks']))

            # Explicit skip_interview=True passes dossier compilation & requires explicit skip_interview=True in HG1 subject!
            out_dir = root / 'hg1_dossier'
            bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=None, ralplan=rp_skip, output_dir=out_dir, skip_interview=True)
            self.assertTrue(bundle['ssot']['freeze_allowed'])

            head = _git(chip, 'rev-parse', 'HEAD')
            l1 = oracle_runner.run_l1_oracle(chip, head)
            l1_path, rp_path, hm_path = root / 'l1.json', root / 'rp.json', out_dir / 'hg1_manifest.json'
            l1_path.write_text(json.dumps(l1), encoding='utf-8')
            rp_path.write_text(json.dumps(rp_skip), encoding='utf-8')
            owner = {'repo': 'eleva4890/prism-test', 'repo_id': 99912, 'approver': 'tester', 'fingerprint': 'SHA256:test'}

            with patch('prism_runtime.release.verify_local', return_value=None):
                with self.assertRaisesRegex(ValueError, 'explicit human --skip-interview'):
                    confirmation._v1_subject(
                        owner, chip, root / 'eng', 'a' * 40, 'b' * 40, l1_path,
                        ralplan_path=rp_path, hg1_manifest_path=hm_path, skip_interview=False,
                    )
                subject, _, _, ctx_txt = confirmation._v1_subject(
                    owner, chip, root / 'eng', 'a' * 40, 'b' * 40, l1_path,
                    ralplan_path=rp_path, hg1_manifest_path=hm_path, skip_interview=True,
                )
                self.assertTrue(subject['hg1']['interview_skipped'])
                self.assertTrue(subject['hg1']['interview_skip_acknowledged'])
                self.assertIn('INTERVIEW SKIPPED', ctx_txt)

    def test_phy010_unimplemented_work_details_keeps_all_gate_reasons_past_four(self):
        with TemporaryDirectory(prefix='prism-phy010-', dir='/tmp') as td:
            chip = Path(td) / 'chip'
            _init_chip_repo(chip)

            # Expand W_analog required_checks to 4 checks + 1 budget axis ('idd_ua') = 5 distinct gate failures!
            plan_path = chip / 'governance/plan.json'
            plan_doc = json.loads(plan_path.read_text(encoding='utf-8'))
            plan_doc['atomic_gates']['W_analog']['required_checks'] = ['drc', 'lvs', 'ac_pm', 'tran_os']
            plan_doc['atomic_gates']['W_analog']['budget_axes'] = ['area_um2', 'idd_ua']
            plan_path.write_text(json.dumps(plan_doc, indent=2), encoding='utf-8')

            # Wire frozen good/bad fixtures so oracle controls pass, while real workspace misses all 4 checks + idd_ua.
            (chip / 'verify/fixtures/W_analog/good').mkdir(parents=True, exist_ok=True)
            (chip / 'verify/fixtures/W_analog/bad').mkdir(parents=True, exist_ok=True)
            (chip / 'verify/fixtures/W_digital/good').mkdir(parents=True, exist_ok=True)
            (chip / 'verify/fixtures/W_digital/bad').mkdir(parents=True, exist_ok=True)
            (chip / 'verify/fixtures/W_analog/good/design.json').write_text(
                json.dumps({'ok': True, 'area_um2': 10000, 'idd_ua': 10}), encoding='utf-8',
            )
            (chip / 'verify/fixtures/W_analog/bad/design.json').write_text(
                json.dumps({'ok': False, 'area_um2': 10000}), encoding='utf-8',
            )
            (chip / 'verify/fixtures/W_digital/good/design.json').write_text(
                json.dumps({'ok': True, 'area_um2': 10000, 'idd_ua': 5}), encoding='utf-8',
            )
            (chip / 'verify/fixtures/W_digital/bad/design.json').write_text(
                json.dumps({'ok': False, 'area_um2': 10000}), encoding='utf-8',
            )
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'ok': False, 'area_um2': 10000, 'headroom_uv': 90000, 'idd_ua': 24}), encoding='utf-8',
            )
            (chip / 'verify/run_work.py').write_text(
                'import json, os\n'
                'from pathlib import Path\n'
                'wid = os.environ["PRISM_WORK_ID"]\n'
                'doc = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())\n'
                'ok = bool(doc.get("ok"))\n'
                'if wid == "W_analog":\n'
                '    recipe = "chip-analog-l3/v1"\n'
                '    checks = {k: ("Pass" if ok else "Fail") for k in ("drc", "lvs", "ac_pm", "tran_os")}\n'
                '    usage = {"area_um2": int(doc["area_um2"])}\n'
                '    if ok and "idd_ua" in doc:\n'
                '        usage["idd_ua"] = int(doc["idd_ua"])\n'
                'else:\n'
                '    recipe = "chip-digital-l3/v1"\n'
                '    checks = {k: ("Pass" if ok else "Fail") for k in ("functional", "drc", "lvs")}\n'
                '    usage = {"area_um2": int(doc["area_um2"]), "idd_ua": int(doc.get("idd_ua", 5))}\n'
                'print(json.dumps({"schema": "prism.work-measurement/v1", "work": wid, "recipe": recipe, '
                '"corners": ["tt", "ss", "ff"], "checks": checks, "metrics": {"m": 1}, "budget_usage": usage, '
                '"artifacts": {"raw_sha256": "a" * 64}}))\n',
                encoding='utf-8',
            )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'add 5-reason unimplemented work test')

            ev = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev['status'], 'EVIDENCE_READY', ev)
            details = ev['walking_skeleton_evidence']['unimplemented_work_details']['W_analog']
            for expected in (
                'check_failed:drc',
                'check_failed:lvs',
                'check_failed:ac_pm',
                'check_failed:tran_os',
                'missing_budget_axis:idd_ua',
            ):
                self.assertIn(expected, details)


if __name__ == '__main__':
    unittest.main()
