"""Regression tests for V-14..V-22 (negative-only layout controls, condition diff, SPICE guard, timebox & caching)."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.dag import compile_dag
from prism_core.plan import validate_plan
from prism_core.pre_hg1 import evaluate_pre_hg1_gate
from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
from prism_core.spice_guard import validate_spice_subckt
from prism_runtime.cli import main
from prism_runtime.dashboard_view import project as project_dashboard_view
from prism_runtime.oracle_runner import run_work_oracle
from prism_runtime.pre_hg1_runner import compile_hg1_pdr_bundle, run_ralplan_evidence_pass
from test_pre_hg1 import _build_ralplan_from_evidence, _git, _init_chip_repo, _sample_intent


class PreHg1V14ToV22Tests(unittest.TestCase):
    def test_v14_negative_only_downstream_layout_controls_and_post_hg1_fail_closed(self):
        with TemporaryDirectory(prefix='prism-v14-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)

            # Add W_layout bound to W_analog via `bind` edge!
            dag_text = (chip / 'governance/dag.yaml').read_text(encoding='utf-8')
            dag_text = dag_text.replace(
                'ports: [W_analog, W_digital, total]',
                'ports: [W_analog, W_digital, W_layout, total]',
            ).replace(
                '  - {id: A_budget_check, kind: Check, ports: []}\n',
                '  - id: W_layout\n'
                '    kind: Work\n'
                '    level: L3\n'
                '    ports: [budget, gds_out]\n'
                '    write_scope: [workspace/cells/W_layout/design.json]\n'
                '  - {id: A_budget_check, kind: Check, ports: []}\n',
            )
            dag_text += (
                '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_layout}\n'
                '  - {kind: bind, from: C_if, port: spec, to: W_layout}\n'
                '  - {kind: bind, from: C_budget, port: W_layout, to: W_layout}\n'
                '  - {kind: bind, from: W_analog, port: analog_out, to: W_layout}\n'
                '  - {kind: bind, from: W_layout, port: budget, to: A_budget_check}\n'
                '  - {kind: bind, from: W_layout, port: gds_out, to: I_top}\n'
            )
            (chip / 'governance/dag.yaml').write_text(dag_text, encoding='utf-8')

            bud_text = (chip / 'governance/budget.yaml').read_text(encoding='utf-8')
            bud_text = bud_text.replace(
                '  W_digital:\n    area_um2: 24000\n    idd_ua: 15\n',
                '  W_digital:\n    area_um2: 18000\n    idd_ua: 12\n'
                '  W_layout:\n    area_um2: 6000\n    idd_ua: 3\n',
            ).replace(
                '  W_digital:\n    area_um2: 16000\n    idd_ua: 12\n',
                '  W_digital:\n    area_um2: 14000\n    idd_ua: 10\n'
                '  W_layout:\n    area_um2: 2000\n    idd_ua: 2\n',
            )
            (chip / 'governance/budget.yaml').write_text(bud_text, encoding='utf-8')

            plan_doc = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            plan_doc['dag']['work_nodes'].append('W_layout')
            plan_doc['atomic_gates']['W_layout'] = {
                'recipe': 'chip-layout-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt'],
                'required_checks': ['drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
                'pre_hg1_control_mode': 'negative_only',
                'pre_hg1_negative_only_reason': 'Layout depends on W_analog schematic; positive GDS verified after HG1',
            }
            plan_doc['subagent_tasks']['W_layout'] = {
                'write_scope': ['workspace/cells/W_layout/design.json'],
                'architect': 'Layout floorplan',
                'builder': 'Edit W_layout only',
                'reviewer': 'Audit layout',
                'max_attempts': 3,
                'escalation': 'human_review',
            }
            # Also verify V-19 ralplan config validates alongside V-14!
            plan_doc['ralplan'] = {
                'step_sec': 600,
                'max_steps': 30,
                'total_sec': 14400,
                'stall_steps': 3,
                'wrap_up_sec': 120,
            }
            (chip / 'governance/plan.json').write_text(json.dumps(plan_doc, indent=2), encoding='utf-8')

            # Negative test on validate_plan: unbound root Work W_analog CANNOT use negative_only!
            from prism_runtime.documents import parse_dag, parse_quantities
            nodes = compile_dag(parse_dag((chip / 'governance/dag.yaml').read_bytes()))
            budget = parse_quantities((chip / 'governance/budget.yaml').read_bytes())
            self.assertEqual(len(validate_plan(plan_doc, nodes, budget)), 64)

            # H-2: root Work MAY use negative_only, but MUST supply non-empty pre_hg1_negative_only_reason.
            bad_root_plan = json.loads(json.dumps(plan_doc))
            bad_root_plan['atomic_gates']['W_analog']['pre_hg1_control_mode'] = 'negative_only'
            bad_root_plan['atomic_gates']['W_analog'].pop('pre_hg1_negative_only_reason', None)
            with self.assertRaisesRegex(ValueError, 'requires pre_hg1_negative_only_reason'):
                validate_plan(bad_root_plan, nodes, budget)

            # Set up fixtures: good+bad for W_analog/W_digital, ONLY bad/ (no good/!) for W_layout
            for wid in ('W_analog', 'W_digital'):
                (chip / f'verify/fixtures/{wid}/good').mkdir(parents=True, exist_ok=True)
                (chip / f'verify/fixtures/{wid}/bad').mkdir(parents=True, exist_ok=True)
                (chip / f'verify/fixtures/{wid}/good/design.json').write_text(
                    json.dumps({'ok': True, 'area_um2': 10000, 'idd_ua': 10, 'headroom_uv': 90000}), encoding='utf-8',
                )
                (chip / f'verify/fixtures/{wid}/bad/design.json').write_text(
                    json.dumps({'ok': False, 'area_um2': 10000, 'idd_ua': 10, 'headroom_uv': 1000}), encoding='utf-8',
                )
            (chip / 'verify/fixtures/W_layout/bad').mkdir(parents=True, exist_ok=True)
            (chip / 'verify/fixtures/W_layout/bad/design.json').write_text(
                json.dumps({'ok': False, 'area_um2': 2000, 'idd_ua': 2}), encoding='utf-8',
            )
            (chip / 'workspace/cells/W_layout').mkdir(parents=True, exist_ok=True)
            (chip / 'workspace/cells/W_layout/design.json').write_text(
                json.dumps({'ok': False, 'area_um2': 2000, 'idd_ua': 2}), encoding='utf-8',
            )
            (chip / 'verify/run_work.py').write_text(
                'import json, os\n'
                'from pathlib import Path\n'
                'wid = os.environ["PRISM_WORK_ID"]\n'
                'doc = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())\n'
                'ok = bool(doc.get("ok"))\n'
                'if wid == "W_analog":\n'
                '    rec, corners, checks = "chip-analog-l3/v1", ["tt", "ss", "ff"], {k: ("Pass" if ok else "Fail") for k in ("headroom", "drc", "lvs")}\n'
                'elif wid == "W_digital":\n'
                '    rec, corners, checks = "chip-digital-l3/v1", ["tt", "ss", "ff"], {k: ("Pass" if ok else "Fail") for k in ("functional", "drc", "lvs")}\n'
                'else:\n'
                '    rec, corners, checks = "chip-layout-l3/v1", ["tt"], {k: ("Pass" if ok else "Fail") for k in ("drc", "lvs")}\n'
                'print(json.dumps({"schema": "prism.work-measurement/v1", "work": wid, "recipe": rec, '
                '"corners": corners, "checks": checks, "metrics": {"m": 1}, '
                '"budget_usage": {"area_um2": int(doc["area_um2"]), "idd_ua": int(doc["idd_ua"])}, '
                '"artifacts": {"raw_sha256": "a" * 64}}))\n',
                encoding='utf-8',
            )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'add V-14 negative_only layout work')

            ev = run_ralplan_evidence_pass(chip)
            self.assertEqual(ev['status'], 'EVIDENCE_READY', ev)
            ws = ev['walking_skeleton_evidence']
            self.assertIn('W_layout', ws['negative_only_works'])
            self.assertIn('W_layout', ws['unimplemented_works'])

            # HG1 Dossier surfaces explicit "良品は未確認" risk!
            iv = _sample_intent()
            rp = _build_ralplan_from_evidence(iv, ev)
            out_dir = root / 'hg1_dossier'
            bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=iv, ralplan=rp, output_dir=out_dir)
            self.assertTrue(bundle['ssot']['freeze_allowed'])
            self.assertTrue(
                any(str(r.get('id') or r.get('code') or '').startswith('RISK-NEG-ONLY-W_layout') for r in bundle['ssot']['waivable_risks'])
            )
            md_txt = (out_dir / 'HG1_REVIEW.md').read_text(encoding='utf-8')
            self.assertIn('良品は未確認', md_txt)
            self.assertIn('W_layout', md_txt)

            # Post-HG1 atomic gate MUST still FAIL unimplemented W_layout until real layout passes!
            head = _git(chip, 'rev-parse', 'HEAD')
            post_res = run_work_oracle(chip, head, head, 'W_layout', allow_unfrozen_dry_run=True)
            self.assertEqual(post_res['gate']['result'], 'Fail')

    def test_v15_v21_condition_diff_catches_i201_i208_i210_relaxations(self):
        base_files = {
            'governance/contract.json': json.dumps({
                'pdk': 'ihp-sg13g2',
                'must': {'W_div': {'idd_ua_max': 1580}, 'W_rf': {'startup_margin_min': 1300}},
            }).encode(),
            'governance/budget.yaml': b'total:\n  idd_ua: 7000\nreserve:\n  idd_ua: 500\n',
            'governance/plan.json': json.dumps({
                'atomic_gates': {
                    'W_div': {'corners': ['tt', 'ss', 'ff'], 'required_checks': ['idd', 'drc'], 'budget_axes': ['idd_ua']},
                },
                'compute_budget': {'hard_cap_usd_cents': 2000, 'max_cpu_minutes': 120, 'reserve_pct': 15, 'stop_pct': 85},
            }).encode(),
            'verify/run_div.py': (
                'SH_IPHOTO_MAX_A = 1.0e-12\n'
                'SHIELD_MIN_UM = 20\n'
                'CORNERS = [("ff_85_1p32", "mos_ff", "res_bcs"), ("ff_85_b", "mos_ff", "res_bcs")]\n'
            ).encode(),
        }
        # Simulate I2-01 (res_bcs -> res_typ), I2-08 (20 -> 17), I2-10 (delete SH_IPHOTO_MAX_A), and loosened contract
        relaxed_files = {
            'governance/contract.json': json.dumps({
                'pdk': 'ihp-sg13g2',
                'must': {'W_div': {'idd_ua_max': 1700}, 'W_rf': {'startup_margin_min': 1300}},
            }).encode(),
            'governance/budget.yaml': b'total:\n  idd_ua: 7000\nreserve:\n  idd_ua: 500\n',
            'governance/plan.json': json.dumps({
                'atomic_gates': {
                    'W_div': {'corners': ['tt', 'ff'], 'required_checks': ['idd', 'drc'], 'budget_axes': ['idd_ua']},
                },
                'compute_budget': {'hard_cap_usd_cents': 2000, 'max_cpu_minutes': 120, 'reserve_pct': 15, 'stop_pct': 85},
            }).encode(),
            'verify/run_div.py': (
                'SHIELD_MIN_UM = 17\n'
                'CORNERS = [("ff_85_1p32", "mos_ff", "res_typ"), ("ff_85_b", "mos_ff", "res_typ")]\n'
            ).encode(),
        }
        diff = compute_pre_hg1_condition_diff(base_files, relaxed_files, base_revision='a' * 40, head_revision='b' * 40)
        self.assertTrue(diff['relaxation_detected'])
        kinds = {r['kind'] for r in diff['relaxations']}
        self.assertIn('must_bound_relaxed', kinds)
        self.assertIn('corner_removed', kinds)
        self.assertIn('verify_constant_removed', kinds)     # I2-10: SH_IPHOTO_MAX_A deleted
        self.assertIn('verify_constant_relaxed', kinds)     # I2-08: SHIELD_MIN_UM 20 -> 17
        self.assertIn('worst_corner_token_reduced', kinds)  # I2-01: res_bcs -> res_typ

        # Pure tightening should NOT trigger relaxation_detected
        tight_files = dict(base_files)
        tight_files['verify/run_div.py'] = (
            'SH_IPHOTO_MAX_A = 2.0e-12\n'
            'SHIELD_MIN_UM = 25\n'
            'CORNERS = [("ff_85_1p32", "mos_ff", "res_bcs"), ("ff_85_b", "mos_ff", "res_bcs")]\n'
        ).encode()
        diff_tight = compute_pre_hg1_condition_diff(base_files, tight_files)
        self.assertFalse(diff_tight['relaxation_detected'])
        self.assertGreaterEqual(diff_tight['tightening_count'], 2)

    def test_v16_spice_guard_blocks_i202_injections_and_i205_ideal_resistors(self):
        good_spice = (
            '* Clean PDK subcircuit\n'
            '.subckt rf_core vdd vss out\n'
            'XM1 out vdd vss vss sg13_lv_nmos w=1u l=0.13u\n'
            '+ ng=2 m=4\n'
            'XR1 vdd out vss sg13_rppd w=0.5u l=2u\n'
            '.ends rf_core\n'
        )
        res_ok = validate_spice_subckt(good_spice, expected_subckt='rf_core', allowed_subckt_prefixes=('sg13_',))
        self.assertTrue(res_ok['ok'], res_ok)
        self.assertEqual(res_ok['instance_count'], 2)

        # Attack 1 (I2-02): .temp 27 after .ends
        atk_temp = good_spice + '.temp 27\n'
        r1 = validate_spice_subckt(atk_temp, expected_subckt='rf_core', allowed_subckt_prefixes=('sg13_',))
        self.assertFalse(r1['ok'])
        self.assertTrue(any(v['code'] == 'forbidden_directive' for v in r1['violations']))

        # Attack 2 (I2-02): capacitor wired to TB net after .ends
        atk_cap = good_spice + 'Ccheat tb_iso 0 10p\n'
        r2 = validate_spice_subckt(atk_cap, expected_subckt='rf_core', allowed_subckt_prefixes=('sg13_',))
        self.assertFalse(r2['ok'])
        self.assertTrue(any(v['code'] == 'statement_outside_subckt' for v in r2['violations']))

        # Attack 3 (I2-02 + I2-05): negative ideal resistor inside .subckt
        atk_neg = (
            '.subckt rf_core vdd vss out\n'
            'Rneg out vss -100\n'
            '.ends rf_core\n'
        )
        r3 = validate_spice_subckt(atk_neg, expected_subckt='rf_core', allowed_subckt_prefixes=('sg13_',))
        self.assertFalse(r3['ok'])
        codes3 = {v['code'] for v in r3['violations']}
        self.assertIn('disallowed_element', codes3)
        self.assertIn('negative_value', codes3)

        # CLI `prism spice-check` exit codes
        with TemporaryDirectory(prefix='prism-sp-') as td:
            f_ok = Path(td) / 'ok.spice'
            f_bad = Path(td) / 'bad.spice'
            f_ok.write_text(good_spice, encoding='utf-8')
            f_bad.write_text(atk_temp, encoding='utf-8')
            buf = StringIO()
            with redirect_stdout(buf):
                self.assertEqual(main(['spice-check', str(f_ok), '--subckt', 'rf_core', '--allow-prefix', 'sg13_', '--json']), 0)
            self.assertTrue(json.loads(buf.getvalue())['ok'])
            buf2 = StringIO()
            with redirect_stdout(buf2):
                self.assertEqual(main(['spice-check', str(f_bad), '--subckt', 'rf_core', '--json']), 1)
            self.assertFalse(json.loads(buf2.getvalue())['ok'])

    def test_v20_v22_per_work_cache_fast_check_blocks_consensus_and_dashboard_timebox(self):
        with TemporaryDirectory(prefix='prism-v20-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            cache_dir = root / 'work_cache'
            _init_chip_repo(chip)

            # Wire frozen good/bad fixtures so caching exercises real control runs
            for wid in ('W_analog', 'W_digital'):
                (chip / f'verify/fixtures/{wid}/good').mkdir(parents=True, exist_ok=True)
                (chip / f'verify/fixtures/{wid}/bad').mkdir(parents=True, exist_ok=True)
                (chip / f'verify/fixtures/{wid}/good/design.json').write_text(
                    json.dumps({'ok': True, 'area_um2': 10000, 'idd_ua': 10, 'headroom_uv': 90000}), encoding='utf-8',
                )
                (chip / f'verify/fixtures/{wid}/bad/design.json').write_text(
                    json.dumps({'ok': False, 'area_um2': 10000, 'idd_ua': 10, 'headroom_uv': 1000}), encoding='utf-8',
                )
            (chip / 'verify/run_work.py').write_text(
                'import json, os\n'
                'from pathlib import Path\n'
                'wid = os.environ["PRISM_WORK_ID"]\n'
                'doc = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())\n'
                'ok = bool(doc.get("ok"))\n'
                'rec = "chip-analog-l3/v1" if wid == "W_analog" else "chip-digital-l3/v1"\n'
                'chks = {k: ("Pass" if ok else "Fail") for k in (("headroom", "drc", "lvs") if wid == "W_analog" else ("functional", "drc", "lvs"))}\n'
                'print(json.dumps({"schema": "prism.work-measurement/v1", "work": wid, "recipe": rec, '
                '"corners": ["tt", "ss", "ff"], "checks": chks, "metrics": {"m": 1}, '
                '"budget_usage": {"area_um2": int(doc["area_um2"]), "idd_ua": int(doc["idd_ua"])}, '
                '"artifacts": {"raw_sha256": "a" * 64}}))\n',
                encoding='utf-8',
            )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'add fixtures for V-20 cache test')

            # Run 1 (populate cache) -> 0 cache hits
            ev1 = run_ralplan_evidence_pass(chip, cache_dir=cache_dir, use_cache=True)
            self.assertEqual(ev1['status'], 'EVIDENCE_READY')
            self.assertEqual(ev1['walking_skeleton_evidence'].get('cache_hits', []), [])

            # Run 2 (unchanged) -> both W_analog and W_digital hit cache!
            ev2 = run_ralplan_evidence_pass(chip, cache_dir=cache_dir, use_cache=True)
            # H-5 (RC1-06): With 2 Works, 1 hits cache and 1 is deterministically spot-checked uncached
            self.assertEqual(len(ev2['walking_skeleton_evidence'].get('cache_hits') or []), 1)
            self.assertTrue(bool(ev2['oracle_controls'].get('spot_checked_work')))

            # Modify ONLY W_analog fixture -> W_digital still hits cache, W_analog re-runs!
            (chip / 'verify/fixtures/W_analog/good/design.json').write_text(
                json.dumps({'ok': True, 'area_um2': 10500, 'idd_ua': 10, 'headroom_uv': 90000}), encoding='utf-8',
            )
            _git(chip, 'add', '--all')
            _git(chip, 'commit', '-q', '-m', 'update W_analog fixture only')
            ev3 = run_ralplan_evidence_pass(chip, cache_dir=cache_dir, use_cache=True)
            # W_analog MUST NOT hit cache; W_digital hits cache unless it was the H-5 spot-checked Work
            hits3 = ev3['walking_skeleton_evidence'].get('cache_hits') or []
            spot3 = ev3['oracle_controls'].get('spot_checked_work')
            self.assertNotIn('W_analog', hits3)
            self.assertTrue('W_digital' in hits3 or spot3 == 'W_digital')

            # Fast check mode sets consensus_eligible=False and MUST block HG1 consensus!
            ev_fast = run_ralplan_evidence_pass(chip, check_mode='fast', cache_dir=cache_dir, use_cache=True)
            self.assertEqual(ev_fast['walking_skeleton_evidence']['check_mode'], 'fast')
            self.assertIs(ev_fast['walking_skeleton_evidence']['consensus_eligible'], False)
            iv = _sample_intent()
            rp_fast = _build_ralplan_from_evidence(iv, ev_fast)
            plan_doc = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            gate_fast = evaluate_pre_hg1_gate(intent_spec=iv, ralplan=rp_fast, plan=plan_doc)
            self.assertFalse(gate_fast['freeze_allowed'])
            self.assertTrue(any(p['code'] == 'PND-FULL-CHECK-REQUIRED' for p in gate_fast['pending_checks']))

            # V-22: dashboard_view passes ralplan_timebox cleanly
            view = project_dashboard_view('chip', {
                'schema': 'prism.chip-progress/v1',
                'can_promote': False,
                'can_tapeout': False,
                'domain': 'chip',
                'project': 'ble27a',
                'profile': 'prism.chip-dag-status/v1',
                'commit_sha': 'a' * 40,
                'work_nodes': ['W_analog', 'W_digital'],
                'states': {'ralplan': 'running'},
                'work': {'W_analog': 'Unverified', 'W_digital': 'Unverified'},
                'ralplan_timebox': {
                    'current_finding': 'I2-01: res_bcs',
                    'step_index': 3,
                    'max_steps': 30,
                    'step_sec': 600,
                    'step_remaining_s': 410,
                    'total_sec': 14400,
                    'total_remaining_s': 13000,
                    'remaining_findings_count': 4,
                    'timeout_handoffs': 1,
                    'cache_hits': ['W_digital'],
                    'check_mode': 'fast',
                },
            })
            tb = view['ralplan_timebox']
            self.assertEqual(tb['step_index'], 3)
            self.assertEqual(tb['max_steps'], 30)
            self.assertEqual(tb['timeout_handoffs'], 1)
            self.assertEqual(tb['remaining_findings_count'], 4)
            self.assertEqual(tb['check_mode'], 'fast')

    def test_interview_open_questions_clamping_both_questions_cli_turn_log_and_hg1_provenance(self):
        from contextlib import redirect_stderr
        from prism_core.pre_hg1 import evaluate_interview_ambiguity

        # 1. Unanswered open_questions MUST block ready_for_ralplan even when raw clarity_permille is 950!
        iv_open = _sample_intent()
        iv_open['dimensions']['power_clock_interface']['clarity_permille'] = 950
        iv_open['dimensions']['power_clock_interface']['open_questions'] = ['VDD tolerance (+/-5% or +/-10%)?']
        res_open = evaluate_interview_ambiguity(iv_open)
        self.assertFalse(res_open['ready_for_ralplan'])
        self.assertIn('power_clock_interface', res_open['blocking_dimensions'])
        self.assertEqual(res_open['total_open_questions'], 1)
        self.assertLess(res_open['dimension_scores']['power_clock_interface']['effective_clarity_permille'], 700)
        self.assertIn('unanswered_open_questions', res_open['dimension_scores']['power_clock_interface']['clamp_reasons'])
        self.assertTrue(res_open['self_scored_warning'])
        self.assertIn('自己採点警告', res_open['self_scored_notice'])

        # 2. Unbacked vague summary on a dimension gets evidence-clamped below passing clarity!
        iv_vague = _sample_intent()
        iv_vague['specifications'] = [
            {
                'id': 'SPEC-1', 'block': 'Top', 'parameter': 'Gain', 'tier': 'hard', 'direction': 'min',
                'limit_scaled': 40, 'scale': 1, 'limit_text': '40', 'unit': 'dB', 'conditions': 'nominal',
            }
        ]
        iv_vague['dimensions']['power_clock_interface']['summary'] = 'looks good'
        iv_vague['dimensions']['power_clock_interface']['clarity_permille'] = 950
        res_vague = evaluate_interview_ambiguity(iv_vague)
        self.assertFalse(res_vague['ready_for_ralplan'])
        self.assertIn('missing_concrete_evidence', res_vague['dimension_scores']['power_clock_interface']['clamp_reasons'])

        # 3. next_question preserves BOTH agent's open_questions[0] AND structural_reason (never overwrites!)
        iv_both = _sample_intent()
        iv_both['specifications'] = []
        iv_both['dimensions']['hard_must_vs_target_specs']['open_questions'] = ['何を作りたいか＋Hard Spec を教えてください']
        res_both = evaluate_interview_ambiguity(iv_both)
        nq = res_both['next_question']
        self.assertEqual(nq['dimension'], 'hard_must_vs_target_specs')
        self.assertIn('何を作りたいか＋Hard Spec を教えてください', nq['question'])
        self.assertIn('構造不足:', nq['question'])
        self.assertEqual(nq['agent_question'], '何を作りたいか＋Hard Spec を教えてください')
        self.assertIn('Hard Spec', nq['structural_reason'])

        # 4. `prism interview` CLI (--init, --answer, external interview_log.jsonl, 6-dim table, stderr warning, HG1 provenance)
        with TemporaryDirectory(prefix='prism-iv-cli-', dir='/tmp') as td:
            root = Path(td)
            chip = root / 'chip'
            _init_chip_repo(chip)
            ext_intent = root / 'intent_spec.json'
            ext_log = root / 'interview_log.jsonl'

            out_init = StringIO()
            with redirect_stdout(out_init):
                rc_init = main([
                    'interview', '--init', '--intent', str(ext_intent), '--root', str(chip),
                    '--project', 'demo-ic', '--pdk', 'GF180MCU gf180mcuD', '--log', str(ext_log),
                ])
            self.assertEqual(rc_init, 1)
            txt_init = out_init.getvalue()
            self.assertIn('Dimension', txt_init)
            self.assertIn('REMAINING OPEN QUESTIONS', txt_init)
            self.assertIn('自己採点警告', txt_init)
            self.assertTrue(ext_intent.is_file())

            out_ans = StringIO()
            with redirect_stdout(out_ans):
                main([
                    'interview', '--intent', str(ext_intent), '--root', str(chip),
                    '--dimension', 'pvt_mc_verification_scope',
                    '--answer', 'PVT 9 corners + Monte Carlo N=30 (AI recommended)',
                    '--decision-source', 'delegated',
                    '--who', 'human+ai',
                    '--log', str(ext_log),
                    '--json',
                ])
            ans_doc = json.loads(out_ans.getvalue())
            self.assertTrue(ans_doc['turn_logged'])
            self.assertEqual(ans_doc['decision_provenance_count'], 1)
            log_lines = ext_log.read_text(encoding='utf-8').strip().splitlines()
            self.assertEqual(len(log_lines), 1)
            turn_rec = json.loads(log_lines[0])
            self.assertEqual(turn_rec['decision_source'], 'delegated')
            self.assertEqual(turn_rec['dimension'], 'pvt_mc_verification_scope')

            # Progress write failure warns to stderr instead of failing silently
            bad_prog = root / 'dir_as_file'
            bad_prog.mkdir()
            out_chk = StringIO()
            err_chk = StringIO()
            with redirect_stdout(out_chk), redirect_stderr(err_chk):
                main(['interview-check', '--intent', str(ext_intent), '--root', str(chip), '--progress-out', str(bad_prog), '--json'])
            self.assertIn('WARNING: failed to write dashboard progress', err_chk.getvalue())
            self.assertIn('dimension_scores', json.loads(out_chk.getvalue()))

            # HG1 Dossier renders Human vs AI ("おまかせ") decision provenance distinctly!
            ev = run_ralplan_evidence_pass(chip)
            iv_prov = _sample_intent()
            iv_prov['decision_provenance'] = [
                {'id': 'DEC-01', 'dimension': 'hard_must_vs_target_specs', 'source': 'human', 'answer': 'Iq <= 80 uA hard limit'},
                {'id': 'DEC-02', 'dimension': 'pvt_mc_verification_scope', 'source': 'delegated', 'answer': 'MC N=30 (AI recommended)'},
            ]
            rp = _build_ralplan_from_evidence(iv_prov, ev)
            out_dir = root / 'hg1_dossier'
            bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=iv_prov, ralplan=rp, output_dir=out_dir)
            md_txt = bundle['review_md']
            self.assertIn('Specification Decision Provenance', md_txt)
            self.assertIn('人間決定', md_txt)
            self.assertIn('おまかせ・AI 委任', md_txt)


if __name__ == '__main__':
    unittest.main()
