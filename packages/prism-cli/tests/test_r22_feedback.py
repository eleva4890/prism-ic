"""Regression tests for r22 field-test feedback (J-01..J-11, V-16, V-24..V-31)."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.dag import compile_dag
from prism_core.graph_compiler import compile_execution_graph
from prism_core.plan import validate_plan
from prism_core.pre_hg1_coverage import SPEC_TRACEABILITY_SCHEMA, evaluate_spec_traceability
from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
from prism_core.schemas import export_json_schema, validate_structured_output
from prism_core.spice_guard import validate_spice_subckt
from prism_core.toolchain import compile_toolchain_lock
from prism_core.work_contract import evaluate_work_gate
from prism_runtime.documents import parse_dag
from prism_runtime.pre_hg1_runner import (
    build_pre_hg1_blocked_reasons,
    probe_work_oracle_controls,
)
from prism_runtime.toolchain_runner import check_toolchain, load_recipes

REPO_ROOT = Path(__file__).resolve().parents[3]


class TestR22ToolchainAndProvisioning(unittest.TestCase):
    """J-01, J-02, J-09, J-10: recipes, provisioning scripts, OSDI v0.3, and klayout.db probe."""

    def test_j01_j02_recipes_and_mirror_parity(self):
        src_dir = REPO_ROOT / 'toolchains/recipes'
        mir_dir = REPO_ROOT / 'packages/prism-cli/prism_runtime/toolchain_recipes'
        for kind in ('tools', 'pdk'):
            for f in sorted((src_dir / kind).glob('*.json')):
                mir = mir_dir / kind / f.name
                self.assertTrue(mir.is_file(), f'missing mirrored recipe {mir}')
                self.assertEqual(f.read_bytes(), mir.read_bytes(), f'recipe mirror drift: {kind}/{f.name}')

        openvaf = json.loads((src_dir / 'tools/openvaf.json').read_text(encoding='utf-8'))
        self.assertIn('libllvm18', openvaf['build_deps_apt'])
        osdi03 = [r for r in openvaf['releases'] if r['version'] == '23.5.0']
        self.assertEqual(len(osdi03), 1)
        self.assertEqual(osdi03[0]['build_profile'], 'prebuilt-openvaf-osdi03')
        self.assertTrue(osdi03[0].get('extra_archives'))

        klayout = json.loads((src_dir / 'tools/klayout.json').read_text(encoding='utf-8'))
        self.assertIn('libgit2-1.7', klayout['build_deps_apt'])

        ihp = json.loads((src_dir / 'pdk/ihp-open-pdk.json').read_text(encoding='utf-8'))
        kl_req_files = ihp['smoke_checks']['klayout']['required_files']
        self.assertTrue(any(p.endswith('*.drc') for p in kl_req_files))
        self.assertFalse(any(p.endswith('*.lydrc') for p in kl_req_files))
        self.assertEqual(ihp.get('required_tool_python_modules'), {'klayout': 'klayout.db'})
        self.assertTrue(any('23.5.0' in h['url'] for h in ihp['source'].get('helper_archives', [])))

    def test_j01_j09_shell_scripts_have_pipe_tsv_and_chown(self):
        prov_tc = (REPO_ROOT / 'tools/worker/provision-toolchain.sh').read_text(encoding='utf-8')
        prov_rel = (REPO_ROOT / 'tools/worker/provision-release.sh').read_text(encoding='utf-8')
        # J-01 #2: non-whitespace delimiter prevents empty python_module shifting smoke_args
        self.assertIn("IFS='|' read -r", prov_tc)
        self.assertIn('NONE', prov_tc)
        self.assertIn('Step 4.5', prov_tc)
        # J-09: chown before git on re-provision prevents dubious ownership exit 128
        self.assertIn('chown -R root:root "$SRC"', prov_rel)

    def test_j10_pdk_required_tool_python_modules_checked(self):
        recipes = load_recipes(REPO_ROOT / 'toolchains/recipes')
        decl = {
            'schema': 'prism.toolchain/v1',
            'pdk': {'id': 'ihp-sg13g2', 'recipe': 'ihp-open-pdk', 'revision': 'a' * 40},
            'tools': [{'id': 'klayout', 'version': '>=0.29.11'}],  # python_module intentionally omitted!
        }
        lock = compile_toolchain_lock(decl, recipes)
        self.assertEqual(lock['pdk']['required_tool_python_modules'], {'klayout': 'klayout.db'})
        # Smoke check against a temp chip with fake klayout binary that lacks klayout.db
        with TemporaryDirectory(prefix='prism-j10-') as td:
            root = Path(td) / 'chip'
            (root / 'governance').mkdir(parents=True)
            (root / 'governance/toolchain.json').write_text(json.dumps(decl), encoding='utf-8')
            fake_bin = Path(td) / 'tools/klayout/0.30.5/bin'
            fake_bin.mkdir(parents=True)
            kl = fake_bin / 'klayout'
            kl.write_text('#!/bin/sh\necho "KLayout 0.30.5"\n', encoding='utf-8')
            kl.chmod(0o755)
            fake_pdk = Path(td) / 'pdk/ihp-sg13g2' / ('a' * 40)
            (fake_pdk / 'ihp-sg13g2/libs.tech/klayout/tech/drc').mkdir(parents=True)
            (fake_pdk / 'ihp-sg13g2/libs.tech/klayout/tech/drc/sg13g2.drc').write_text('# drc\n', encoding='utf-8')
            (fake_pdk / 'ihp-sg13g2/libs.tech/ngspice/models').mkdir(parents=True)
            (fake_pdk / 'ihp-sg13g2/libs.tech/ngspice/models/cornerMOSlv.lib').write_text('* mos\n', encoding='utf-8')
            (fake_pdk / 'ihp-sg13g2/libs.tech/ngspice/osdi').mkdir(parents=True)
            (fake_pdk / 'ihp-sg13g2/libs.tech/ngspice/osdi/psp103_nqs.osdi').write_bytes(b'osdi')
            rep = check_toolchain(
                root,
                recipes_dir=REPO_ROOT / 'toolchains/recipes',
                tools_base=Path(td) / 'tools',
                pdk_base=Path(td) / 'pdk',
                run_smoke=True,
            )
            kl_entry = next(t for t in rep['tools'] if t['id'] == 'klayout')
            self.assertEqual(kl_entry.get('pdk_required_python_module'), 'klayout.db')
            if not kl_entry['python_module_ok']:
                self.assertFalse(kl_entry['ok'])
                self.assertIn('klayout.db', kl_entry['detail'])
                self.assertIn('python_module', kl_entry['detail'])


class TestR22AstConditionDiff(unittest.TestCase):
    """J-06: Real Python AST diff catches all 15 relaxation classes fail-closed."""

    def _diff_py(self, before_src: str, after_src: str):
        return compute_pre_hg1_condition_diff(
            {'verify/run_work.py': before_src.encode('utf-8')},
            {'verify/run_work.py': after_src.encode('utf-8')},
            base_revision='a' * 40,
            head_revision='b' * 40,
        )

    def test_j06_catches_arbitrary_constants_expressions_dicts_bools_sweeps_and_returns(self):
        # 1. Arbitrary constant (R_VDD_OHM: 5.0 -> 0.5)
        d1 = self._diff_py('R_VDD_OHM = 5.0\n', 'R_VDD_OHM = 0.5\n')
        self.assertTrue(d1['relaxation_detected'])

        # 2. Constant arithmetic expression (150e-15 + 22e-15 -> 10e-15)
        d2 = self._diff_py('C_LOAD_F = 150e-15 + 22e-15\n', 'C_LOAD_F = 10e-15\n')
        self.assertTrue(d2['relaxation_detected'])

        # 3. Dict literal bounds ({"lo": 0.9, "hi": 1.1} -> {"lo": 0.5, "hi": 1.5})
        d3 = self._diff_py('BOUNDS = {"lo": 0.9, "hi": 1.1}\n', 'BOUNDS = {"lo": 0.5, "hi": 1.5}\n')
        self.assertTrue(d3['relaxation_detected'])

        # 4. Bool flip (ALLOW_IDEAL_R = False -> True)
        d4 = self._diff_py('ALLOW_IDEAL_R = False\n', 'ALLOW_IDEAL_R = True\n')
        self.assertTrue(d4['relaxation_detected'])

        # 5. Numeric temperature sweep narrowing ([-40, 27, 125] -> [27])
        d5 = self._diff_py('TEMPS = [-40, 27, 125]\n', 'TEMPS = [27]\n')
        self.assertTrue(d5['relaxation_detected'])

        # 6. Function return trivialized (return val >= 50 -> return True)
        d6 = self._diff_py(
            'def check_pm(val):\n    return val >= 50\n',
            'def check_pm(val):\n    return True\n',
        )
        self.assertTrue(d6['relaxation_detected'])

        # 7. Assert removed
        d7 = self._diff_py(
            'def check_x(x):\n    assert x > 0\n    return x\n',
            'def check_x(x):\n    return x\n',
        )
        self.assertTrue(d7['relaxation_detected'])

        # 8. Unclassified code change (e.g. inline condition weakening) reported fail-closed with line numbers!
        d8 = self._diff_py(
            'def run(v):\n    if v < 10:\n        return "Fail"\n    return "Pass"\n',
            'def run(v):\n    if v < 2:\n        return "Fail"\n    return "Pass"\n',
        )
        self.assertTrue(d8['relaxation_detected'])
        self.assertGreater(d8.get('unclassified_change_count', 0), 0)

        # 9. Pure comment / docstring / formatting change does NOT trigger false positive
        d9 = self._diff_py(
            'LIMIT_MAX = 100\n# old comment\n',
            'LIMIT_MAX = 100\n# clearer comment\n',
        )
        self.assertFalse(d9['relaxation_detected'])

        # 10. Strict tightening on known directional constant (LIMIT_MAX 100 -> 80) is NOT a relaxation
        d10 = self._diff_py('LIMIT_MAX = 100\n', 'LIMIT_MAX = 80\n')
        self.assertFalse(d10['relaxation_detected'])
        self.assertGreaterEqual(d10['tightening_count'], 1)


class TestR22SpiceGuardLoopholes(unittest.TestCase):
    """V-16: Close all 9 remaining SPICE guard loopholes."""

    def test_v16_closes_all_9_loopholes(self):
        # 1. Single ideal cap over limit (10pF > 100fF)
        r1 = validate_spice_subckt(
            '.subckt dut a vss\nC1 a vss 10p\n.ends dut\n',
            allowed_ideal_elements=('C',),
            max_ideal_cap_ff=100,
        )
        self.assertFalse(r1['ok'])
        self.assertTrue(any(v['code'] == 'ideal_cap_exceeds_limit' for v in r1['violations']))

        # 2. Many small caps exceeding total cap (200 x 8fF = 1600fF > 100fF)
        many = '\n'.join(f'C{i} a vss 8f' for i in range(200))
        r2 = validate_spice_subckt(
            f'.subckt dut a vss\n{many}\n.ends dut\n',
            allowed_ideal_elements=('C',),
            max_ideal_cap_ff=100,
            max_total_ideal_cap_ff=100,
            max_ideal_count=16,
        )
        self.assertFalse(r2['ok'])
        codes2 = {v['code'] for v in r2['violations']}
        self.assertIn('total_ideal_cap_exceeds_limit', codes2)
        self.assertIn('ideal_count_exceeds_limit', codes2)

        # 3. Multiplier m=1000 bypass on 8fF -> 8000fF > 100fF
        r3 = validate_spice_subckt(
            '.subckt dut a vss\nC1 a vss 8f m=1000\n.ends dut\n',
            allowed_ideal_elements=('C',),
            max_ideal_cap_ff=100,
        )
        self.assertFalse(r3['ok'])
        self.assertEqual(r3['total_ideal_cap_ff'], 8000)

        # 4. Signal-to-signal ideal cap rejected when forbid_signal_ideal_cap=True
        r4 = validate_spice_subckt(
            '.subckt dut in out vss\nC1 in out 5f\n.ends dut\n',
            allowed_ideal_elements=('C',),
            forbid_signal_ideal_cap=True,
        )
        self.assertFalse(r4['ok'])
        self.assertTrue(any(v['code'] == 'signal_to_signal_ideal_cap' for v in r4['violations']))

        # 5. Shadowing PDK subckt prefix even with allow_multiple_subckts=True
        r5 = validate_spice_subckt(
            '.subckt sg13_lv_nmos d g s b\n.ends\n.subckt dut a vss\nX1 a a vss vss sg13_lv_nmos\n.ends\n',
            expected_subckt='dut',
            allowed_subckt_prefixes=('sg13_',),
            allow_multiple_subckts=True,
        )
        self.assertFalse(r5['ok'])
        self.assertTrue(any(v['code'] == 'shadowed_pdk_subckt' for v in r5['violations']))

        # 6. Duplicate .subckt name rejected even with allow_multiple_subckts=True
        r6 = validate_spice_subckt(
            '.subckt helper a b\n.ends\n.subckt helper a b\n.ends\n.subckt dut a b\n.ends\n',
            expected_subckt='dut',
            allow_multiple_subckts=True,
        )
        self.assertFalse(r6['ok'])
        self.assertTrue(any(v['code'] == 'duplicate_subckt' for v in r6['violations']))

        # 7. Temperature-spoofing dtemp / temp / trise rejected on any element
        r7 = validate_spice_subckt(
            '.subckt dut a vss\nX1 a a vss vss sg13_lv_nmos w=1u l=0.13u dtemp=-80\n.ends\n',
            allowed_subckt_prefixes=('sg13_',),
        )
        self.assertFalse(r7['ok'])
        self.assertTrue(any(v['code'] == 'temperature_override_param' for v in r7['violations']))

        # 8. Braced expression params rejected when forbid_expr_params=True
        r8 = validate_spice_subckt(
            '.subckt dut a vss\nX1 a a vss vss sg13_lv_nmos w={1u*2} l=0.13u\n.ends\n',
            allowed_subckt_prefixes=('sg13_',),
            forbid_expr_params=True,
        )
        self.assertFalse(r8['ok'])
        self.assertTrue(any(v['code'] == 'forbidden_expression_param' for v in r8['violations']))

        # 9. Clean PDK netlist + bounded rail parasitic cap passes
        r9 = validate_spice_subckt(
            '.subckt dut a vss\nX1 a a vss vss sg13_lv_nmos w=1u l=0.13u\nCpar a vss 10f\n.ends dut\n',
            expected_subckt='dut',
            allowed_subckt_prefixes=('sg13_',),
            allowed_ideal_elements=('C',),
            max_ideal_cap_ff=50,
            max_total_ideal_cap_ff=100,
            max_ideal_count=4,
            forbid_signal_ideal_cap=True,
            forbid_expr_params=True,
        )
        self.assertTrue(r9['ok'], r9['violations'])
        self.assertEqual(r9['total_ideal_cap_ff'], 10)


class TestR22FixturesTraceabilityAndPlan(unittest.TestCase):
    """V-24, V-25, V-29, V-30, V-31, J-07, J-11."""

    def test_j07_pre_hg1_repo_patch_accepts_partial_edits(self):
        schema = export_json_schema('pre_hg1_repo_patch')
        self.assertIn('edits', schema['properties'])
        payload = {
            'finding_id': 'P0-1',
            'edits': [
                {'path': 'verify/run_work.py', 'target': 'LIMIT = 10', 'replacement': 'LIMIT = 20'},
            ],
            'commit_message': 'fix(pre-hg1): tighten check',
            'handoff': {'done': ['updated limit'], 'remaining': [], 'next': 'verify', 'completed': True},
            'rationale': 'Compact search/replace patch',
        }
        res = validate_structured_output('pre_hg1_repo_patch', payload)
        self.assertTrue(res['valid'], res['errors'])

        # Path traversal in edits must still be rejected fail-closed
        bad = dict(payload, edits=[{'path': 'workspace/cells/W_a/x.py', 'target': 'a', 'replacement': 'b'}])
        res_bad = validate_structured_output('pre_hg1_repo_patch', bad)
        self.assertFalse(res_bad['valid'])

    def test_v25_v31_plan_area_estimate_and_reads_allocations_of(self):
        dag_yaml = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_ana, W_sys, total]}\n'
            b'  - {id: G1_walking_skeleton, kind: Check, ports: [status]}\n'
            b'  - {id: W_ana, kind: Work, level: L3, ports: [budget, out], write_scope: [workspace/cells/W_ana/design.json]}\n'
            b'  - {id: W_sys, kind: Work, level: L3, ports: [budget, top], write_scope: [workspace/cells/W_sys/design.json]}\n'
            b'  - {id: I_top, kind: Integration, ports: [signoff]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_ana}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_sys}\n'
            b'  - {kind: bind, from: C_if, port: spec, to: W_ana}\n'
            b'  - {kind: bind, from: C_if, port: spec, to: W_sys}\n'
            b'  - {kind: bind, from: C_budget, port: W_ana, to: W_ana}\n'
            b'  - {kind: bind, from: C_budget, port: W_sys, to: W_sys}\n'
            b'  - {kind: bind, from: W_ana, port: out, to: I_top}\n'
            b'  - {kind: bind, from: W_sys, port: top, to: I_top}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_ana, port: budget, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_sys, port: budget, to: A_budget_check}\n'
        )
        nodes = compile_dag(parse_dag(dag_yaml))
        budget = {
            'total': {'area_um2': 10000, 'power_uw': 500},
            'reserve': {'area_um2': 2000, 'power_uw': 100},
            'allocations': {
                'W_ana': {'area_um2': 4000, 'power_uw': 200},
                'W_sys': {'area_um2': 4000, 'power_uw': 200},
            },
        }
        plan = {
            'schema': 'prism.development-plan/v1',
            'epoch': 1,
            'dag': {'work_nodes': ['W_ana', 'W_sys'], 'integration_nodes': ['I_top']},
            'atomic_gates': {
                'W_ana': {
                    'recipe': 'r_ana', 'testbench': 'tb_ana', 'corners': ['tt'],
                    'required_checks': ['gain', 'ugbw'], 'budget_axes': ['power_uw'],
                    'require_area_estimate': True,
                    'expected_fail_checks': {'gain': ['gain', 'ugbw']},
                },
                'W_sys': {
                    'recipe': 'r_sys', 'testbench': 'tb_sys', 'corners': ['tt'],
                    'required_checks': ['sys'], 'budget_axes': ['area_um2', 'power_uw'],
                    'reads_allocations_of': ['W_ana'],
                },
            },
            'subagent_tasks': {
                'W_ana': {
                    'write_scope': ['workspace/cells/W_ana/design.json'],
                    'architect': 'a', 'builder': 'b', 'reviewer': 'r', 'max_attempts': 3, 'escalation': 'e',
                },
                'W_sys': {
                    'write_scope': ['workspace/cells/W_sys/design.json'],
                    'architect': 'a', 'builder': 'b', 'reviewer': 'r', 'max_attempts': 3, 'escalation': 'e',
                },
            },
            'compute_budget': {
                'hard_cap_usd_cents': 1000, 'max_tokens': 100000, 'max_cpu_minutes': 60,
                'reserve_pct': 15, 'warn_pct': 80, 'stop_pct': 100,
            },
            'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
        }
        validate_plan(plan, nodes, budget, epoch=1)

        # V-31: compiled graph exposes reads_allocations_of and reverse allocation_readers + blast_radius
        cg = compile_execution_graph(nodes, plan, budget)
        self.assertEqual(cg['works']['W_sys']['reads_allocations_of'], ['W_ana'])
        self.assertEqual(cg['works']['W_ana']['allocation_readers'], ['W_sys'])
        self.assertGreaterEqual(cg['works']['W_ana']['blast_radius'], 1)

        # V-25: schematic-only Work with require_area_estimate=True fails if area_um2 missing or 0
        meas_no_area = {
            'schema': 'prism.work-measurement/v1', 'work': 'W_ana', 'recipe': 'r_ana',
            'corners': ['tt'], 'checks': {'gain': 'Pass', 'ugbw': 'Pass'},
            'metrics': {'gain_db': 40}, 'budget_usage': {'power_uw': 100}, 'artifacts': {},
        }
        ev1 = evaluate_work_gate(plan, budget, meas_no_area)
        self.assertEqual(ev1['result'], 'Fail')
        self.assertIn('missing_area_estimate', ev1['reasons'])

        meas_with_area = dict(meas_no_area, budget_usage={'power_uw': 100, 'area_um2': 1200})
        ev2 = evaluate_work_gate(plan, budget, meas_with_area)
        self.assertEqual(ev2['result'], 'Pass')

    def test_v30_spec_traceability_blocks_unbound_items(self):
        plan = {'atomic_gates': {'W_pa': {'required_checks': ['rf_power']}}}
        trace_bad = {
            'schema': SPEC_TRACEABILITY_SCHEMA,
            'items': [
                {'id': 'P0-1', 'source_ref': 'spec.md#L10', 'parameter': 'RF Power', 'bound_check': 'W_pa.rf_power', 'exclusion_rationale': ''},
                {'id': 'P0-2', 'source_ref': 'spec.md#L20', 'parameter': 'Harmonic', 'bound_check': '', 'exclusion_rationale': ''},
            ],
        }
        res_bad = evaluate_spec_traceability(trace_bad, plan=plan)
        self.assertFalse(res_bad['all_accounted_for'])
        self.assertEqual(res_bad['unbound_item_ids'], ['P0-2'])
        self.assertEqual(res_bad['pending_checks'][0]['code'], 'PND-SPEC-TRACEABILITY-P0-2')

        trace_ok = {
            'schema': SPEC_TRACEABILITY_SCHEMA,
            'items': [
                {'id': 'P0-1', 'source_ref': 'spec.md#L10', 'parameter': 'RF Power', 'bound_check': 'W_pa.rf_power', 'exclusion_rationale': ''},
                {'id': 'P0-2', 'source_ref': 'spec.md#L20', 'parameter': 'Package L', 'bound_check': '', 'exclusion_rationale': 'On-die RF probe measurement assumed at HG1.'},
            ],
        }
        res_ok = evaluate_spec_traceability(trace_ok, plan=plan)
        self.assertTrue(res_ok['all_accounted_for'])
        self.assertEqual(res_ok['bound_items'], 1)
        self.assertEqual(res_ok['excluded_items'], 1)
        self.assertEqual(len(res_ok['advisories']), 1)

    def test_v24_v29_j11_empty_or_coupled_bad_fixtures_and_concrete_blocked_reason(self):
        dag_bytes = (
            b'schema: prism.dag/v1\n'
            b'nodes:\n'
            b'  - {id: C_if, kind: Contract, ports: [spec]}\n'
            b'  - {id: C_budget, kind: Contract, ports: [W_ana, total]}\n'
            b'  - {id: G1_walking_skeleton, kind: Check, ports: [status]}\n'
            b'  - {id: W_ana, kind: Work, level: L3, ports: [budget, out], write_scope: [workspace/cells/W_ana/design.json]}\n'
            b'  - {id: A_budget_check, kind: Check, ports: []}\n'
            b'edges:\n'
            b'  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
            b'  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_ana}\n'
            b'  - {kind: bind, from: C_if, port: spec, to: W_ana}\n'
            b'  - {kind: bind, from: C_budget, port: W_ana, to: W_ana}\n'
            b'  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
            b'  - {kind: bind, from: W_ana, port: budget, to: A_budget_check}\n'
        )
        nodes = compile_dag(parse_dag(dag_bytes))
        budget = {
            'total': {'area_um2': 10000},
            'reserve': {'area_um2': 2000},
            'allocations': {'W_ana': {'area_um2': 5000}},
        }
        plan = {
            'schema': 'prism.development-plan/v1', 'epoch': 1,
            'dag': {'work_nodes': ['W_ana'], 'integration_nodes': []},
            'atomic_gates': {
                'W_ana': {
                    'oracle_cmd': 'verify/run_work.py',
                    'recipe': 'r_ana', 'testbench': 'tb', 'corners': ['tt'],
                    'required_checks': ['gain', 'bw'], 'budget_axes': ['area_um2'],
                },
            },
            'subagent_tasks': {
                'W_ana': {
                    'write_scope': ['workspace/cells/W_ana/design.json'],
                    'architect': 'a', 'builder': 'b', 'reviewer': 'r', 'max_attempts': 3, 'escalation': 'e',
                },
            },
            'compute_budget': {
                'hard_cap_usd_cents': 1000, 'max_tokens': 100000, 'max_cpu_minutes': 60,
                'reserve_pct': 15, 'warn_pct': 80, 'stop_pct': 100,
            },
            'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
        }
        cg = compile_execution_graph(nodes, plan, budget)
        oracle_src = (
            b'import json\nfrom pathlib import Path\n'
            b'd = json.loads(Path("workspace/cells/W_ana/design.json").read_text())\n'
            b'print(json.dumps({"schema":"prism.work-measurement/v1","work":"W_ana","recipe":"r_ana",'
            b'"corners":["tt"],"checks":{"gain":"Pass" if d.get("gain",0)>=40 else "Fail",'
            b'"bw":"Pass" if d.get("bw",0)>=10 else "Fail"},'
            b'"metrics":{"gain":int(d.get("gain",0))},"budget_usage":{"area_um2":int(d.get("area_um2",100))},"artifacts":{}}))\n'
        )
        good_bytes = json.dumps({'gain': 50, 'bw': 20, 'area_um2': 1000}).encode('utf-8')
        base_files: dict[str, bytes] = {
            'governance/dag.yaml': dag_bytes,
            'governance/budget.yaml': b'total: {area_um2: 10000}\nreserve: {area_um2: 2000}\nallocations: {W_ana: {area_um2: 5000}}\n',
            'governance/plan.json': json.dumps(plan).encode('utf-8'),
            'workspace/cells/W_ana/design.json': json.dumps({'gain': 0, 'bw': 0, 'area_um2': 100}).encode('utf-8'),
            'verify/run_work.py': oracle_src,
            'verify/fixtures/W_ana/checks/gain/good/workspace/cells/W_ana/design.json': good_bytes,
            'verify/fixtures/W_ana/checks/bw/good/workspace/cells/W_ana/design.json': good_bytes,
            'verify/fixtures/W_ana/checks/bw/bad/workspace/cells/W_ana/design.json': json.dumps({'gain': 50, 'bw': 1, 'area_um2': 1000}).encode('utf-8'),
        }

        # 1. V-24: Trivial empty `{}` bad fixture MUST be rejected!
        files_empty = {**base_files, 'verify/fixtures/W_ana/checks/gain/bad/workspace/cells/W_ana/design.json': b'{}'}
        ctrl1 = probe_work_oracle_controls(files_empty, plan, budget, cg, 'a' * 40, ['W_ana'], max_workers=2)
        self.assertFalse(ctrl1['passed'])
        self.assertIn('V-24', ctrl1['results']['W_ana']['detail'])
        # J-11: Concrete detail surfaced in blocked_reasons[].actual!
        br = build_pre_hg1_blocked_reasons(feas_eval={'feasible': True, 'reserve_violations': []}, feas_report={}, controls=ctrl1)
        self.assertTrue(any('V-24' in r['actual'] for r in br))

        # 2. V-24/V-29: Coupled bad fixture breaks both gain & bw -> rejected until expected-fail.json declares both!
        files_coupled = {
            **base_files,
            'verify/fixtures/W_ana/checks/gain/bad/workspace/cells/W_ana/design.json': json.dumps({'gain': 5, 'bw': 1, 'area_um2': 1000}).encode('utf-8'),
        }
        ctrl2 = probe_work_oracle_controls(files_coupled, plan, budget, cg, 'b' * 40, ['W_ana'], max_workers=2)
        self.assertFalse(ctrl2['passed'])
        self.assertIn('unrelated check', ctrl2['results']['W_ana']['detail'])

        # 3. Declare coupled checks in expected-fail.json -> now PASSES!
        files_declared = {
            **files_coupled,
            'verify/fixtures/W_ana/checks/gain/expected-fail.json': json.dumps({'expected_fail_checks': ['gain', 'bw']}).encode('utf-8'),
        }
        ctrl3 = probe_work_oracle_controls(files_declared, plan, budget, cg, 'c' * 40, ['W_ana'], max_workers=2)
        self.assertTrue(ctrl3['passed'], ctrl3['results'])


if __name__ == '__main__':
    unittest.main()
