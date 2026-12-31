"""Tests for pure SPICE PEX equivalence, extraction bug guards, and cross-run signoff consistency."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from prism_core import design_contract as dc
from prism_core.canonical import canonical, digest
from prism_core.hg2_dossier import build_chip_layer0_signoff
from prism_core.pex_netlist import (
    PEX_DIAGNOSTICS_SCHEMA,
    compare_pex_netlists,
    evaluate_pex_policy,
    inspect_pex_netlist,
    is_spice_pex_filename,
)
from prism_core.review_comparison import compare_review, is_equivalent_layer0_pex
from prism_core.review_plots import assess_plots
from prism_runtime.hg2_chip import _assert_fresh_layer0_matches, verify_archived_artifacts
from prism_runtime.hg2_fresh_receipt import (
    issue_fresh_verification_receipt,
    verify_fresh_verification_receipt,
)
from prism_runtime.oracle_isolation import SANDBOX_ROOT, isolate


SKY_RUN_A = """\
* Extracted inverter netlist (run A)
.subckt inv_top IN OUT VDD VSS
R0 IN IN.t0 12.5
R1 IN.t0 a_10_n20# 3.5
R2 OUT a_30_n40# 8.0
M0 a_30_n40# a_10_n20# VSS VSS nmos_cell w=0.30 l=0.4
M1 a_30_n40# a_10_n20# VDD VDD pmos_cell w=0.6 l=0.40
C0 IN VSS 0.00379f
C1 IN OUT 0.12000f
C2 a_10_n20# VSS 0.05000f
C3 OUT VSS 0.25000f
.ends inv_top
"""

SKY_RUN_B = """\
* Extracted inverter netlist (run B, shuffled + midpoint rename + terminal swap)
.subckt inv_top IN OUT VDD VSS
C3 VSS OUT 0.25f
M1 a_30_n40# a_10_n20# VDD VDD pmos_cell w=0.60 l=4e-1
R2 a_30_n40# OUT 8
C0 VSS IN 0.00379f
M0 a_30_n40# a_10_n20# VSS VSS nmos_cell w=0.3 l=0.40
R1 a_10_n20# IN.t1 3.50
C2 a_10_n20# VSS 0.05f
R0 IN.t1 IN 12.50
C1 OUT IN 0.12f
.ends inv_top
"""

GF_SIX_PORT_A = """\
* 6-port well-tied inverter (unit A)
.subckt inv_6p I ZN VDD VSS VNW VPW
M0 ZN I VSS VPW nfet w=0.82u l=0.28u ad=0.3608p
M1 ZN I VDD VNW pfet w=1.64u l=0.28u ad=0.7216p
R0 VPW VSS 875.0
R1 VNW VDD 306.0
C0 ZN VPW 0.45f
C1 I ZN 0.08f
.ends inv_6p
"""

GF_SIX_PORT_B = """\
* 6-port well-tied inverter (unit B, SI normalized)
.subckt inv_6p I ZN VDD VSS VNW VPW
C1 ZN I 80aF
R1 VDD VNW 0.306k
M1 ZN I VDD VNW pfet w=1640n l=280n ad=721.6f
C0 VPW ZN 0.45e-15F
R0 VSS VPW 875ohm
M0 ZN I VSS VPW nfet w=820n l=280n ad=360.8f
.ends inv_6p
"""

BICMOS_INTENTIONAL_A = """\
* BiCMOS deck with HBT and intentional model-backed R/C
.subckt amp_top IN OUT VCC VEE
Q0 OUT IN VEE VEE npn_cell nx=2
R_bias IN mid r_poly w=1u l=10u
C_comp OUT mid $[c_mim] w=5u l=5u
X0 mid OUT VCC VEE op_core $PINS p=mid n=OUT vcc=VCC vee=VEE
R0 OUT out_p 1.25
C0 out_p VEE 0.5f
.ends amp_top
"""

BICMOS_INTENTIONAL_B = """\
* BiCMOS deck shuffled
.subckt amp_top IN OUT VCC VEE
C0 VEE out_p 500aF
R0 out_p OUT 1.25ohm
X0 mid OUT VCC VEE op_core $PINS vee=VEE vcc=VCC n=OUT p=mid
C_comp OUT mid $[c_mim] l=5000n w=5u
R_bias IN mid r_poly l=10u w=1000n
Q0 OUT IN VEE VEE npn_cell nx=2
.ends amp_top
"""


def _make_signed_pair(
    *,
    left_pex: str,
    right_pex: str,
    pex_name: str = 'extracted_netlist.spice',
    ref_pair: tuple[str, str] | None = None,
    lvs_left: str = 'PASS',
    lvs_right: str = 'PASS',
    gds_left: bytes = b'GDS-BYTES-V1',
    gds_right: bytes = b'GDS-BYTES-V1',
    v_left: int = 1000,
    v_right: int = 1002,
    ind_left: int = 1000,
    ind_right: int = 1001,
    in_left: bytes = b'raw-primary-run-a',
    in_right: bytes = b'raw-primary-run-b',
    plot_y_left: str = '1.000',
    plot_y_right: str = '1.002',
    plot_mid_left: str = '0.500',
    plot_mid_right: str = '0.500',
    plot_x_right: list[str] | None = None,
    extra_right: dict[str, bytes] | None = None,
    tol: int = 5,
    include_pex_policy: bool = True,
):
    node = 'I_top'
    gds_sha_l = sha256(gds_left).hexdigest()
    gds_sha_r = sha256(gds_right).hexdigest()
    conds = {'tt': {'corner': 'TT'}}
    domain = {'corner': ['TT']}
    rule = {
        'node': node,
        'check': 'post_sim',
        'metric': 'gain',
        'owner': 'analog',
        'stimulus': 'ac',
        'window': 'dc',
        'calculation': 'dc_gain',
        'rounding': 'int',
        'invalid_policy': 'reject',
        'evidence': 'gain.values.json',
        'evidence_format': 'condition-values/v1',
        'direction': 'max',
        'limit_scaled': 1200,
        'scale': 1000,
        'unit': 'V',
        'mode': 'deterministic',
        'domain': domain,
        'conditions': conds,
        'idealizations': [],
        'independent_method': 'alt_solver',
        'independent_cmd': 'verify/run_ind.py',
        'independent_input': 'raw.txt',
    }
    contract = {
        'schema': 'prism.design-contract/v1',
        'requirements': {'R1': rule},
        'obligations': [],
        'inspection': {'node': node, 'schematic': 'top.sch', 'gds': 'final_gds.gds'},
    }
    if include_pex_policy:
        policy = {'mode': 'rc', 'require_devices': True}
        if ref_pair is not None:
            policy['reference_netlist'] = 'c_only_ref.spice'
        contract['pex_policy'] = policy
    plot_spec = {
        'id': 'P1',
        'block': node,
        'title': 'Gain sweep',
        'plot_type': 'dc_sweep',
        'x_axis': 'V',
        'y_axis': 'V',
        'sweep_conditions': 'TT',
        'spec_overlay': 'limit',
        'metric': 'gain',
        'unit': 'V',
        'node': node,
        'check': 'post_sim',
        'required': True,
        'conditions': ['TT'],
        'direction': 'max',
        'limit': '1.2',
        'x_range': ['0', '2'],
        'y_range': ['0', '2'],
        'x_scale': 'linear',
        'y_scale': 'linear',
        'x_points': ['0', '1', '2'],
    }
    plot_plan = {'schema': 'prism.plot-plan/v1', 'plots': [plot_spec]}

    def _build_one(pex_text, ref_text, lvs_state, gds_sha, val, ind_val, in_bytes, py, pmid, px, extra):
        pex_bytes = pex_text.encode('utf-8')
        net_sha = sha256(pex_bytes).hexdigest()
        rows = {
            'tt': {
                'valid': True,
                'point': {'corner': 'TT'},
                'file': 'gain.values.json',
                'value': val,
                'contract_sha256': digest(rule),
                'idealizations': [],
            },
        }
        vec = dc.condition_values(rule, rows)
        vec_bytes = canonical(vec)
        vec_sha = sha256(vec_bytes).hexdigest()
        in_sha = sha256(in_bytes).hexdigest()
        rows['tt']['sha256'] = vec_sha
        rows['tt']['independent'] = {
            'valid': True,
            'method': 'alt_solver',
            'command': 'verify/run_ind.py',
            'point': {'corner': 'TT'},
            'contract_sha256': digest(rule),
            'idealizations': [],
            'file': 'ind.json',
            'input_sha256': in_sha,
            'value': ind_val,
        }
        ind_bytes = canonical({'value': ind_val})
        ind_sha = sha256(ind_bytes).hexdigest()
        rows['tt']['independent']['sha256'] = ind_sha
        x_pts = px if px is not None else ['0', '1', '2']
        plot_rec = {
            'spec_sha256': digest(plot_spec),
            'traces': {'TT': [[x_pts[0], pmid], [x_pts[1], py], [x_pts[2], '0.200']]},
        }
        doc = {
            'schema': 'prism.review-measurements/v1',
            'node': node,
            'candidate_commit': 'a' * 40,
            'frozen_commit': 'b' * 40,
            'requirements': {'R1': rows},
            'plots': {'P1': plot_rec},
        }
        doc_bytes = canonical(doc)
        raw_files = {
            'gain.values.json': vec_bytes,
            'raw.txt': in_bytes,
            'ind.json': ind_bytes,
            'prism_review.json': doc_bytes,
            pex_name: pex_bytes,
            'other.bin': b'fixed-other',
        }
        if ref_text is not None:
            raw_files['c_only_ref.spice'] = ref_text.encode('utf-8')
        if extra:
            raw_files.update(extra)
        files_meta = {
            fname: {
                'relpath': f'{node}/{fname}',
                'sha256': sha256(content).hexdigest(),
                'bytes': len(content),
            }
            for fname, content in sorted(raw_files.items())
        }
        archive = {
            'schema': 'prism.artifact-manifest/v1',
            'frozen_commit': 'b' * 40,
            'candidate_commit': 'a' * 40,
            'oracle_tree_sha256': 'c' * 64,
            'plan_sha256': 'd' * 64,
            'nodes': {
                node: {
                    'files': files_meta,
                    'total_bytes': sum(m['bytes'] for m in files_meta.values()),
                },
            },
        }
        diag = None
        if is_spice_pex_filename(pex_name):
            diag = {'node': node, 'relpath': f'{node}/{pex_name}', **inspect_pex_netlist(pex_text)}
            if ref_text is not None:
                diag['reference_diagnostics'] = {
                    'relpath': f'{node}/c_only_ref.spice',
                    **inspect_pex_netlist(ref_text),
                }
        ev = {
            'design_contract': contract,
            'design_contract_sha256': digest(contract),
            'signoff_plot_plan': plot_plan,
            'signoff_plot_plan_sha256': digest(plot_plan),
            'frozen_commit': 'b' * 40,
            'archive': archive,
            'documents': {node: doc},
            'plots': assess_plots(plot_plan, {node: doc}),
        }
        if diag is not None:
            ev['pex_diagnostics'] = diag
        return {
            'project': 'pex-test',
            'parent_hg1': {'epoch': 1, 'manifest_sha256': '1' * 64, 'plan_sha256': 'd' * 64},
            'candidate_id': 'cand-1',
            'worktree_ref': 'a' * 40,
            'fallback_archive_refs': [],
            'tapeout_artifacts': {
                'final_gds_sha256': gds_sha,
                'extracted_netlist_sha256': net_sha,
                'ci_signoff_sha256': '2' * 64,
            },
            'artifact_manifest_sha256': digest(archive),
            'all_can_tapeout': True,
            'hg1_freeze_intact': True,
            'official_ci_run_id': 'run-1',
            'nodes': [
                {
                    'id': node,
                    'node_type': 'integration',
                    'formal': 'N/A',
                    'pre_sim': 'PASS',
                    'drc': 'PASS',
                    'lvs': lvs_state,
                    'pex_post_sim': 'PASS',
                    'can_tapeout': True,
                },
            ],
            'must_checks': [
                {
                    'contract_id': node,
                    'metric': 'post_sim',
                    'must_limit': 'Pass',
                    'worst_measured': 'Pass',
                    'worst_corner': 'TT',
                    'margin': 'PASS',
                    'passed': True,
                    'ci_ref': 'run-1#I_top.post_sim',
                },
            ],
            'budget_accounting': {'attempts_used': 1, 'max_attempts': 5, 'usage_verified': True},
            'visuals': [],
            'hard_blockers': [],
            'review_evidence': ev,
        }

    ref_l, ref_r = ref_pair if ref_pair is not None else (None, None)
    left = _build_one(left_pex, ref_l, lvs_left, gds_sha_l, v_left, ind_left, in_left, plot_y_left, plot_mid_left, None, None)
    right = _build_one(right_pex, ref_r, lvs_right, gds_sha_r, v_right, ind_right, in_right, plot_y_right, plot_mid_right, plot_x_right, extra_right)
    return left, right, {f'{node}.gain': tol}


class PexNetlistKernelTests(unittest.TestCase):
    def test_filename_classification_excludes_verilog(self):
        for name in ('extracted_netlist.spice', 'top.SP', 'a/b/c.pex', 'x.cdl', 'y.cir'):
            self.assertTrue(is_spice_pex_filename(name), name)
        for name in ('extracted_netlist.nl.v', 'top.pnl.v', 'top.v', 'top.sv', 'top.gds', 'top.txt'):
            self.assertFalse(is_spice_pex_filename(name), name)

    def test_aslr_shuffling_precision_and_six_port_equivalence(self):
        res_sky = compare_pex_netlists(SKY_RUN_A, SKY_RUN_B, expected_top='inv_top')
        self.assertTrue(res_sky['ok'], res_sky)
        d_sky = inspect_pex_netlist(SKY_RUN_A, expected_top='inv_top')
        # 0.00379f (3790 zF) + 0.12f (120000 zF) + 0.05f (50000 zF) + 0.25f (250000 zF) = 423790 zF
        self.assertEqual(d_sky['c_total_zf'], 423_790)
        self.assertEqual(d_sky['c_inter_net_zf'], 423_790)
        self.assertEqual(d_sky['c_intra_net_zf'], 0)
        self.assertEqual(d_sky['r_total_uohm'], 24 * 10**6)
        self.assertEqual(d_sky['dangling_active_stubs'], [])
        self.assertEqual(d_sky['severed_ports'], [])
        self.assertEqual(d_sky['unported_substrate_islands'], [])
        self.assertEqual(d_sky['schema'], PEX_DIAGNOSTICS_SCHEMA)

        res_gf = compare_pex_netlists(GF_SIX_PORT_A, GF_SIX_PORT_B, expected_top='inv_6p')
        self.assertTrue(res_gf['ok'], res_gf)
        d_gf = inspect_pex_netlist(GF_SIX_PORT_A)
        self.assertEqual(d_gf['r_total_uohm'], 1181 * 10**6)
        self.assertEqual(d_gf['c_total_zf'], 530_000)

    def test_scientific_notation_and_meg_vs_milli(self):
        deck_a = '.subckt t a b vss\nM0 b a vss vss nmos\nR0 a b 2.2meg\nC0 a vss 1.25e-15F\n.ends t\n'
        deck_b = '.subckt t a b vss\nM0 b a vss vss nmos\nR0 b a 2200k\nC0 vss a 1.25f\n.ends t\n'
        deck_c = '.subckt t a b vss\nM0 b a vss vss nmos\nR0 a b 2.2m\nC0 a vss 1250aF\n.ends t\n'
        self.assertTrue(compare_pex_netlists(deck_a, deck_b)['ok'])
        self.assertFalse(compare_pex_netlists(deck_a, deck_c)['ok'])
        self.assertEqual(inspect_pex_netlist(deck_a)['c_total_zf'], 1_250_000)
        self.assertEqual(inspect_pex_netlist(deck_a)['r_total_uohm'], 2_200_000 * 10**6)

    def test_intentional_model_backed_r_and_c_not_collapsed(self):
        res = compare_pex_netlists(BICMOS_INTENTIONAL_A, BICMOS_INTENTIONAL_B, expected_top='amp_top')
        self.assertTrue(res['ok'], res)
        diag = inspect_pex_netlist(BICMOS_INTENTIONAL_A)
        # Only R0 (1.25 ohm) and C0 (0.5f) are wire parasitics; R_bias and C_comp are intentional devices.
        self.assertEqual(diag['device_count'], 4)
        self.assertEqual(diag['parasitic_r_count'], 1)
        self.assertEqual(diag['parasitic_c_count'], 1)
        self.assertEqual(diag['r_total_uohm'], 1_250_000)
        self.assertEqual(diag['c_total_zf'], 500_000)

        # Dropping HBT nx=2 multiplier changes devices_sha256 and fails equivalence.
        dropped_nx = BICMOS_INTENTIONAL_A.replace('nx=2', '')
        self.assertFalse(compare_pex_netlists(BICMOS_INTENTIONAL_A, dropped_nx)['ok'])

    def test_real_extraction_bug_counterexamples(self):
        # 1. Severed input port (only coupling C, no R/device path to MOSFET gate).
        severed = """\
.subckt inv_top IN OUT VDD VSS
C0 IN a_1560_n80# 0.03144f
M0 OUT a_1560_n80# VSS VSS nmos_cell w=0.3 l=0.4
M1 OUT a_1560_n80# VDD VDD pmos_cell w=0.6 l=0.4
.ends inv_top
"""
        d_sev = inspect_pex_netlist(severed)
        self.assertEqual(d_sev['severed_ports'], ['IN'])
        self.assertIn('a_1560_n80#', d_sev['dangling_active_stubs'])
        self.assertTrue(evaluate_pex_policy(d_sev, {'mode': 'c_only'}))

        # 2. Dangling HBT emitter on internal dummy net (device_pin_count == 1).
        dangling_hbt = """\
.subckt bjt_top C B E_PAD SUB
Q0 C B a_1031_n93# SUB npn_dev nx=2
.ends bjt_top
"""
        d_hbt = inspect_pex_netlist(dangling_hbt)
        self.assertIn('a_1031_n93#', d_hbt['dangling_active_stubs'])
        self.assertIn('E_PAD', d_hbt['severed_ports'])
        self.assertTrue(evaluate_pex_policy(d_hbt, {'mode': 'no_parasitics'}))

        # 3. Unported VSUBS floating substrate island.
        vsubs_deck = """\
.subckt sub_top IN OUT VDD VSS
M0 OUT IN VSS VSUBS nmos_cell w=0.3 l=0.4
M1 OUT IN VDD VDD pmos_cell w=0.6 l=0.4
C0 OUT VSUBS 0.1f
.ends sub_top
"""
        d_sub = inspect_pex_netlist(vsubs_deck)
        self.assertIn('VSUBS', d_sub['unported_substrate_islands'])
        self.assertTrue(evaluate_pex_policy(d_sub, {'mode': 'c_only'}))

        # 4. Nets output: 0 (C-only when RC is required).
        c_only_deck = SKY_RUN_A.replace('R0 IN IN.t0 12.5\n', 'R0 IN a_10_n20# 0\n')
        c_only_no_r = '\n'.join(ln for ln in SKY_RUN_A.splitlines() if not ln.startswith('R'))
        c_only_no_r = c_only_no_r.replace('a_10_n20#', 'IN').replace('a_30_n40#', 'OUT')
        d_co = inspect_pex_netlist(c_only_no_r)
        self.assertEqual(d_co['observed_mode'], 'c_only')
        self.assertTrue(any("expected PEX mode 'rc'" in e for e in evaluate_pex_policy(d_co, {'mode': 'rc'})))
        self.assertFalse(compare_pex_netlists(SKY_RUN_A, c_only_deck)['ok'])

        # 5. ResReadNode 40% node-to-ground C drop caught vs reference_netlist.
        dropped_c = SKY_RUN_A.replace('C3 OUT VSS 0.25000f', 'C3 OUT VSS 0.05000f')
        errs = evaluate_pex_policy(
            inspect_pex_netlist(dropped_c),
            {'mode': 'rc', 'reference_netlist': 'ref.spice', 'max_c_drop_ppm': 50_000},
            reference_inspection=d_co,
        )
        self.assertTrue(any('capacitance conservation violated' in e for e in errs), errs)

        # 6. Coupling C lumped into ground C (same c_total_zf, different c_values_sha256).
        lumped = SKY_RUN_A.replace('C1 IN OUT 0.12000f', 'C1 IN VSS 0.12000f')
        self.assertEqual(inspect_pex_netlist(SKY_RUN_A)['c_total_zf'], inspect_pex_netlist(lumped)['c_total_zf'])
        self.assertFalse(compare_pex_netlists(SKY_RUN_A, lumped)['ok'])

        # 7. Intra-net RC Elmore endpoint swap (port side vs gate side of series R).
        elmore_moved = SKY_RUN_A.replace('C0 IN VSS 0.00379f', 'C0 a_10_n20# VSS 0.00379f')
        self.assertFalse(compare_pex_netlists(SKY_RUN_A, elmore_moved)['ok'])

        # 8. Zero fuzzy drift: 1-zF C drift or 1-pOhm R drift MUST fail.
        drift_c = SKY_RUN_A.replace('C0 IN VSS 0.00379f', 'C0 IN VSS 0.003791f')
        drift_r = SKY_RUN_A.replace('R0 IN IN.t0 12.5', 'R0 IN IN.t0 12.500000000001')
        self.assertFalse(compare_pex_netlists(SKY_RUN_A, drift_c)['ok'])
        self.assertFalse(compare_pex_netlists(SKY_RUN_A, drift_r)['ok'])

        # 9. Zero-device empty subckt rejected on equivalence and policy.
        empty = '* empty\n.subckt top vdd vss\n.ends top\n'
        self.assertFalse(compare_pex_netlists(empty, empty)['ok'])
        self.assertTrue(evaluate_pex_policy(inspect_pex_netlist(empty), {'mode': 'no_parasitics'}))

        # 10. Duplicate .subckt definition rejected fail-closed.
        dup_sub = SKY_RUN_A + '\n' + SKY_RUN_A
        d_dup = inspect_pex_netlist(dup_sub)
        self.assertFalse(d_dup['ok'])
        self.assertTrue(any('duplicate .subckt' in e for e in d_dup['parse_errors']), d_dup)

        # 11. Large capacitance (>= 2**53 zF, i.e. 10 uF) stays canonical-JSON safe.
        big_cap = '.subckt big_c a b vss\nM0 b a vss vss nmos\nC0 a vss 10u\n.ends big_c\n'
        d_big = inspect_pex_netlist(big_cap)
        self.assertTrue(d_big['ok'])
        self.assertIsInstance(d_big['c_total_zf'], str)
        self.assertEqual(int(d_big['c_total_zf']), 10 * 10**15)
        self.assertTrue(canonical(d_big))


class PexSignoffIntegrationTests(unittest.TestCase):
    def test_cross_run_equivalent_pex_plots_independent_and_fresh_receipt(self):
        ref_a = '\n'.join(ln for ln in SKY_RUN_A.splitlines() if not ln.startswith('R')).replace('a_10_n20#', 'IN').replace('a_30_n40#', 'OUT')
        ref_b = '\n'.join(reversed(ref_a.splitlines()[2:-1]))
        ref_b = f'.subckt inv_top IN OUT VDD VSS\n{ref_b}\n.ends inv_top\n'
        left, right, tols = _make_signed_pair(
            left_pex=SKY_RUN_A,
            right_pex=SKY_RUN_B,
            ref_pair=(ref_a, ref_b),
        )
        self.assertNotEqual(
            left['tapeout_artifacts']['extracted_netlist_sha256'],
            right['tapeout_artifacts']['extracted_netlist_sha256'],
        )
        self.assertTrue(is_equivalent_layer0_pex(left, right))
        _assert_fresh_layer0_matches(left, right, strict_budget_exact=True, tolerances=tols)

        # Fresh receipt roundtrip preserves pex_diagnostics and allows verified equivalent netlist.
        with TemporaryDirectory() as td:
            folder = Path(td)
            rec = issue_fresh_verification_receipt(
                folder,
                frozen_commit='b' * 40,
                candidate_commit='a' * 40,
                plan_sha256='d' * 64,
                oracle_tree_sha256='c' * 64,
                toolchain_provenance_sha256='e' * 64,
                budget_ledger_sha256='f' * 64,
                layer0_sha256=digest(left),
                owner_fingerprint='fp-owner',
                fresh_l0=right,
                engine_sha='9' * 40,
            )
            verified_fresh = verify_fresh_verification_receipt(
                folder,
                rec,
                expected_frozen_commit='b' * 40,
                expected_candidate_commit='a' * 40,
                expected_plan_sha256='d' * 64,
                expected_oracle_tree_sha256='c' * 64,
                expected_toolchain_provenance_sha256='e' * 64,
                expected_budget_ledger_sha256='f' * 64,
                expected_layer0_sha256=digest(left),
                expected_owner_fingerprint='fp-owner',
                expected_engine_sha='9' * 40,
            )
            _assert_fresh_layer0_matches(left, verified_fresh, strict_budget_exact=True, tolerances=tols)

    def test_cross_run_negative_guards(self):
        # GDS 1-byte mismatch.
        left, right, tols = _make_signed_pair(left_pex=SKY_RUN_A, right_pex=SKY_RUN_B, gds_right=b'GDS-BYTES-V2')
        with self.assertRaisesRegex(ValueError, 'final_gds_sha256|electrically'):
            _assert_fresh_layer0_matches(left, right, strict_budget_exact=True, tolerances=tols)

        # GDS-as-netlist SHA collision.
        left, right, tols = _make_signed_pair(left_pex=SKY_RUN_A, right_pex=SKY_RUN_B)
        right['tapeout_artifacts']['extracted_netlist_sha256'] = right['tapeout_artifacts']['final_gds_sha256']
        self.assertFalse(is_equivalent_layer0_pex(left, right))

        # LVS FAIL / PENDING.
        for bad_lvs in ('FAIL', 'PENDING'):
            left, right, tols = _make_signed_pair(left_pex=SKY_RUN_A, right_pex=SKY_RUN_B, lvs_right=bad_lvs)
            self.assertFalse(is_equivalent_layer0_pex(left, right))
            with self.assertRaises(ValueError):
                compare_review(left, right, tols)

        # Verilog .nl.v byte difference must still fail closed.
        left, right, tols = _make_signed_pair(
            left_pex='module top(input a); endmodule\n',
            right_pex='module top( input a ); endmodule\n',
            pex_name='extracted_netlist.nl.v',
            include_pex_policy=False,
        )
        with self.assertRaises(ValueError):
            _assert_fresh_layer0_matches(left, right, strict_budget_exact=True, tolerances=tols)

        # Undeclared `other.bin` tamper alongside valid PEX shuffle.
        left, right, tols = _make_signed_pair(
            left_pex=SKY_RUN_A,
            right_pex=SKY_RUN_B,
            extra_right={'other.bin': b'tampered-other'},
        )
        with self.assertRaises(ValueError):
            compare_review(left, right, tols)

        # Plot pass/fail flip within tolerance (non-worst point crosses limit 1.2: 1.199 -> 1.201).
        left, right, tols = _make_signed_pair(
            left_pex=SKY_RUN_A,
            right_pex=SKY_RUN_B,
            plot_mid_left='1.199',
            plot_mid_right='1.201',
            plot_y_left='1.000',
            plot_y_right='1.000',
        )
        with self.assertRaisesRegex(ValueError, 'flipped across limit|pass/fail'):
            compare_review(left, right, tols)

        # Plot viewport `outside` flip within tolerance (1.999 inside [0,2] vs 2.001 outside).
        left, right, tols = _make_signed_pair(
            left_pex=SKY_RUN_A,
            right_pex=SKY_RUN_B,
            plot_mid_left='1.999',
            plot_mid_right='2.001',
            plot_y_left='1.000',
            plot_y_right='1.000',
        )
        with self.assertRaisesRegex(ValueError, 'outside|flipped'):
            compare_review(left, right, tols)

        # Plot x_points shift.
        left, right, tols = _make_signed_pair(
            left_pex=SKY_RUN_A,
            right_pex=SKY_RUN_B,
            plot_x_right=['0', '1.1', '2'],
        )
        with self.assertRaisesRegex(ValueError, '掃引点|mismatch|grid'):
            compare_review(left, right, tols)

        # Fresh independent reading disagreeing with fresh primary reading beyond tolerance.
        left, right, tols = _make_signed_pair(
            left_pex=SKY_RUN_A,
            right_pex=SKY_RUN_B,
            v_left=1000,
            v_right=1004,
            ind_left=1000,
            ind_right=998,
            tol=5,
        )
        with self.assertRaisesRegex(ValueError, 'fresh independent result disagrees'):
            compare_review(left, right, tols)

        # 0-device netlist byte change rejected.
        empty_a = '* a\n.subckt top vdd vss\n.ends top\n'
        empty_b = '* b\n.subckt top vdd vss\n.ends top\n'
        left, right, tols = _make_signed_pair(left_pex=empty_a, right_pex=empty_b, include_pex_policy=False)
        with self.assertRaises(ValueError):
            _assert_fresh_layer0_matches(left, right, strict_budget_exact=True, tolerances=tols)

        # Shuffled reference_netlist must also be rejected if LVS is not PASS or GDS differs.
        ref_a = '\n'.join(ln for ln in SKY_RUN_A.splitlines() if not ln.startswith('R')).replace('a_10_n20#', 'IN').replace('a_30_n40#', 'OUT')
        ref_b = '\n'.join(reversed(ref_a.splitlines()[2:-1]))
        ref_b = f'.subckt inv_top IN OUT VDD VSS\n{ref_b}\n.ends inv_top\n'
        left, right, tols = _make_signed_pair(
            left_pex=SKY_RUN_A, right_pex=SKY_RUN_A, ref_pair=(ref_a, ref_b), lvs_right='FAIL',
        )
        with self.assertRaisesRegex(ValueError, 'reference_netlist'):
            compare_review(left, right, tols)

    def test_validate_pex_policy_schema(self):
        dc.validate_pex_policy({'mode': 'rc', 'reference_netlist': 'c_only.spice', 'max_c_drop_ppm': 10_000})
        for bad in (
            {'mode': 'invalid'},
            {'mode': 'rc', 'extra': 1},
            {'mode': 'rc', 'reference_netlist': '../escape.spice'},
            {'mode': 'rc', 'reference_netlist': 'top.nl.v'},
            {'mode': 'rc', 'max_c_drop_ppm': 1_000_001},
        ):
            with self.assertRaises(ValueError):
                dc.validate_pex_policy(bad)

    def test_verify_archived_artifacts_and_layer0_pex_diagnostics(self):
        with TemporaryDirectory() as td:
            art = Path(td) / 'art'
            node_dir = art / 'I_top'
            node_dir.mkdir(parents=True)
            pex_bytes = SKY_RUN_A.encode('utf-8')
            gds_bytes = b'GDS-RAW'
            (node_dir / 'extracted_netlist.spice').write_bytes(pex_bytes)
            (node_dir / 'final_gds.gds').write_bytes(gds_bytes)
            files_meta = {
                name: {
                    'relpath': f'I_top/{name}',
                    'sha256': sha256(data).hexdigest(),
                    'bytes': len(data),
                }
                for name, data in (('extracted_netlist.spice', pex_bytes), ('final_gds.gds', gds_bytes))
            }
            manifest = {
                'schema': 'prism.artifact-manifest/v1',
                'frozen_commit': 'b' * 40,
                'candidate_commit': 'a' * 40,
                'oracle_tree_sha256': 'c' * 64,
                'plan_sha256': 'd' * 64,
                'nodes': {'I_top': {'files': files_meta, 'total_bytes': sum(m['bytes'] for m in files_meta.values())}},
            }
            (art / 'artifact_manifest.json').write_bytes(canonical(manifest))
            info = verify_archived_artifacts(
                art,
                expected_frozen_commit='b' * 40,
                expected_candidate_commit='a' * 40,
                expected_plan_sha256='d' * 64,
            )
            diag = info['pex_inspections']['I_top']['extracted_netlist.spice']
            self.assertTrue(diag['ok'])
            self.assertEqual(diag['observed_mode'], 'rc')
            self.assertNotIn('sha256', diag)

            # Verify build_chip_layer0_signoff emits pex_diagnostics without raw file SHA-256.
            plan = {
                'epoch': 1,
                'atomic_gates': {
                    'W_a': {'required_checks': ['post_sim'], 'budget_axes': ['area'], 'corners': ['tt']},
                },
                'subagent_tasks': {'W_a': {'write_scope': ['x'], 'max_attempts': 2}},
                'dag': {'integration_nodes': ['I_top']},
                'integration_gate': {'node': 'I_top', 'required_checks': ['lvs', 'post_sim'], 'corners': ['tt']},
                'design_contract': {
                    'schema': 'prism.design-contract/v1',
                    'requirements': {},
                    'obligations': [],
                    'inspection': {'node': 'I_top', 'schematic': 'top.sch', 'gds': 'final_gds.gds'},
                    'pex_policy': {'mode': 'rc'},
                },
            }
            dag_report = {
                'frozen_commit': 'b' * 40,
                'candidate_commit': 'a' * 40,
                'plan_sha256': 'd' * 64,
                'freeze_verified': True,
                'executed_works': ['W_a'],
                'dag_status': {'nodes': {'W_a': {'status': 'Valid'}, 'I_top': {'status': 'Valid'}}},
                'work_results': {
                    'W_a': {'measurement': {'checks': {'post_sim': 'Pass'}, 'budget_usage': {'area': 1}, 'artifacts': {}}},
                },
                'integration_results': {
                    'I_top': {
                        'gate': {'result': 'Pass'},
                        'measurement': {
                            'checks': {'lvs': 'Pass', 'post_sim': 'Pass'},
                            'artifacts': {
                                'final_gds': sha256(gds_bytes).hexdigest(),
                                'extracted_netlist': sha256(pex_bytes).hexdigest(),
                            },
                        },
                    },
                },
            }
            hg1_manifest = {
                'schema': 'prism.hg1-manifest/v1',
                'project': 'pex-test',
                'commit_sha': 'b' * 40,
                'design_contract': plan['design_contract'],
                'design_contract_sha256': digest(plan['design_contract']),
                'hg2_closure_items': [],
            }
            layer0 = build_chip_layer0_signoff(
                dag_report=dag_report,
                hg1_manifest=hg1_manifest,
                plan=plan,
                budget={'allocations': {'W_a': {'area': 10}}},
                candidate_id='cand-1',
                official_ci_run_id='run-1',
                artifact_manifest=manifest,
                pex_inspections=info['pex_inspections'],
                artifact_manifest_sha256=info['manifest_sha256'],
                attempts_used=1,
            )
            pex_ev = layer0['review_evidence']['pex_diagnostics']
            self.assertEqual(pex_ev['node'], 'I_top')
            self.assertEqual(pex_ev['relpath'], 'I_top/extracted_netlist.spice')
            self.assertEqual(pex_ev['c_total_zf'], 423_790)
            self.assertNotEqual(pex_ev.get('electrical_sha256'), sha256(pex_bytes).hexdigest())
            self.assertFalse(any('pex_policy:' in b for b in layer0['hard_blockers']))

    def test_sandbox_canonical_mount_path(self):
        if not shutil.which('bwrap'):
            self.skipTest('requires bubblewrap')
        with TemporaryDirectory(dir='/tmp') as td:
            scratch = Path(td) / 'scratch'
            (scratch / '.prism_artifacts').mkdir(parents=True)
            marker = scratch / 'verify/check.py'
            marker.parent.mkdir(parents=True)
            marker.write_text('import os, sys; print(os.getcwd()); print(sys.argv[0])', encoding='utf-8')
            cmd = isolate([sys.executable, str(marker)], scratch, None)
            out = subprocess.check_output(cmd, text=True).splitlines()
            self.assertEqual(out, [SANDBOX_ROOT, f'{SANDBOX_ROOT}/verify/check.py'])
            # Verify host scratch path is never leaked into mapped cmd.
            self.assertEqual(cmd[-1], f'{SANDBOX_ROOT}/verify/check.py')
            self.assertIn(SANDBOX_ROOT, cmd)

    def test_phase45_pex_adversarial_regressions(self):
        # BF1-01: Forbidden / unknown directives fail closed; electrical directives alter hash.
        for bad in (
            '.subckt t A B\n.include foo.sp\nM0 A B B B nmos w=1u l=0.15u\n.ends t\n',
            '.subckt t A B\n.lib sky.lib tt\nM0 A B B B nmos w=1u l=0.15u\n.ends t\n',
            '.subckt t A B\n.control\nrun\n.endc\nM0 A B B B nmos w=1u l=0.15u\n.ends t\n',
            '.subckt t A B\n.mystery 123\nM0 A B B B nmos w=1u l=0.15u\n.ends t\n',
        ):
            self.assertTrue(inspect_pex_netlist(bad)['parse_errors'], bad)
        opt_a = inspect_pex_netlist('.option scale=1u\n.subckt t A B\nM0 A B B B nmos w=1 l=0.15\n.ends t\n')
        opt_b = inspect_pex_netlist('.option scale=2u\n.subckt t A B\nM0 A B B B nmos w=1 l=0.15\n.ends t\n')
        self.assertNotEqual(opt_a['devices_sha256'], opt_b['devices_sha256'])
        self.assertNotEqual(opt_a['electrical_sha256'], opt_b['electrical_sha256'])

        # BF1-02: Braced expr, spaced '=', params: marker, and '$' prefix preservation.
        br_a = inspect_pex_netlist('.subckt t A B\nX0 A B sub params: w = {1 + 2} $x=1\n.ends t\n')
        br_b = inspect_pex_netlist('.subckt t A B\nX0 A B sub w={1 + 2} $x=1\n.ends t\n')
        br_c = inspect_pex_netlist('.subckt t A B\nX0 A B sub w={1 + 2} x=1\n.ends t\n')
        self.assertEqual(br_a['electrical_sha256'], br_b['electrical_sha256'])
        self.assertNotEqual(br_a['electrical_sha256'], br_c['electrical_sha256'])

        # BF1-05: Negative scalar R/C and overflow exponents fail closed; 0F cap doesn't flag substrate.
        neg_r = inspect_pex_netlist('.subckt t A B\nR0 A B -10\nM0 A B B B nmos w=1u l=0.15u\n.ends t\n')
        ovf_c = inspect_pex_netlist('.subckt t A B\nC0 A B 1e500f\nM0 A B B B nmos w=1u l=0.15u\n.ends t\n')
        self.assertTrue(neg_r['parse_errors'])
        self.assertTrue(ovf_c['parse_errors'])
        zero_c = inspect_pex_netlist('.subckt t A B\nC0 float_n B 0f\nM0 A B B B nmos w=1u l=0.15u\n.ends t\n')
        self.assertEqual(zero_c['unported_substrate_islands'], [])
        self.assertEqual(zero_c['parse_errors'], [])

        # BF1-06: Resistor-chain Elmore shift alters electrical hash while staying permutation-invariant.
        el_a = inspect_pex_netlist(
            '.subckt t IN OUT VDD VSS\n'
            'R1 IN n1 10\nR2 n1 n2 20\nR3 n2 n3 30\nR4 n3 n4 40\n'
            'C1 n1 VSS 1f\nC2 n4 VSS 1f\n'
            'M0 OUT n4 VSS VSS nmos w=1u l=0.15u\n'
            '.ends t\n'
        )
        el_b = inspect_pex_netlist(
            '.subckt t IN OUT VDD VSS\n'
            'R1 IN n1 10\nR2 n1 n2 20\nR3 n2 n3 30\nR4 n3 n4 40\n'
            'C1 n2 VSS 1f\nC2 n3 VSS 1f\n'
            'M0 OUT n4 VSS VSS nmos w=1u l=0.15u\n'
            '.ends t\n'
        )
        el_a_perm = inspect_pex_netlist(
            '.subckt t IN OUT VDD VSS\n'
            'M0 OUT p4 VSS VSS nmos w=1u l=0.15u\n'
            'C2 p4 VSS 1f\nR4 p3 p4 40\nR2 p1 p2 20\nC1 p1 VSS 1f\nR3 p2 p3 30\nR1 IN p1 10\n'
            '.ends t\n'
        )
        self.assertNotEqual(el_a['electrical_sha256'], el_b['electrical_sha256'])
        self.assertEqual(el_a['electrical_sha256'], el_a_perm['electrical_sha256'])

        # BF1-07: Hierarchy instance-weighted counts, cycle guard, multi-root ambiguity & expected_top.
        hier = inspect_pex_netlist(
            '.subckt leaf A B\nC0 A B 10f\nM0 A B B B nmos w=1u l=0.15u\n.ends leaf\n'
            '.subckt top A B\nX1 A B leaf\nX2 A B leaf\n.ends top\n'
        )
        self.assertEqual(hier['c_total_zf'], 20_000_000)
        cyc = inspect_pex_netlist(
            '.subckt a A B\nX1 A B b\n.ends a\n'
            '.subckt b A B\nX1 A B a\n.ends b\n'
        )
        self.assertTrue(cyc['parse_errors'])
        multi = (
            '.subckt r1 A B\nM0 A B B B nmos w=1u l=0.15u\n.ends r1\n'
            '.subckt r2 A B\nM0 A B B B nmos w=1u l=0.15u\n.ends r2\n'
        )
        self.assertTrue(inspect_pex_netlist(multi)['parse_errors'])
        self.assertEqual(inspect_pex_netlist(multi, expected_top='r1')['parse_errors'], [])

        # BF1-08: 1-node IR distinguishes C6 vs K3+K3 regular graphs.
        c6 = inspect_pex_netlist(
            '.subckt g V0\n'
            'C0 V0 n1 1f\nC1 n1 n2 1f\nC2 n2 n3 1f\nC3 n3 n4 1f\nC4 n4 n5 1f\nC5 n5 V0 1f\n'
            'M0 V0 V0 V0 V0 nmos w=1u l=0.15u\n'
            '.ends g\n'
        )
        k3k3 = inspect_pex_netlist(
            '.subckt g V0\n'
            'C0 V0 n1 1f\nC1 n1 n2 1f\nC2 n2 V0 1f\n'
            'C3 n3 n4 1f\nC4 n4 n5 1f\nC5 n5 n3 1f\n'
            'M0 V0 V0 V0 V0 nmos w=1u l=0.15u\n'
            '.ends g\n'
        )
        self.assertNotEqual(c6['electrical_sha256'], k3k3['electrical_sha256'])

        # BF1-10: Active R-collapsed topology stays equal between c_only and rc.
        c_only = inspect_pex_netlist(
            '.subckt t IN OUT VDD VSS\nC0 IN OUT 1f\nM0 OUT IN VSS VSS nmos w=1u l=0.15u\n.ends t\n'
        )
        rc_net = inspect_pex_netlist(
            '.subckt t IN OUT VDD VSS\nR0 IN n1 5\nC0 n1 OUT 1f\nM0 OUT n1 VSS VSS nmos w=1u l=0.15u\n.ends t\n'
        )
        self.assertEqual(c_only['r_collapsed_topology_sha256'], rc_net['r_collapsed_topology_sha256'])

        # BF1-12: Generic 4-pin X instance does not falsely flag unported substrate.
        x4 = inspect_pex_netlist('.subckt t A B C\nX0 A B C mystery_n subcell\n.ends t\n')
        self.assertEqual(x4['unported_substrate_islands'], [])

        # BF1-03 / BF1-04 / BF1-09 / BF1-13: strict LVS, optional plot symmetry, non-vector & orig_shas.
        from prism_core.review_comparison import (
            _compare_independent_files,
            _compare_plots,
            _reconcile_equivalent_pex,
            _strict_lvs_passed,
        )
        self.assertTrue(_strict_lvs_passed('PASS'))
        for bad_lvs in ('N/A', 'NA', '0', 'NONE', 'WAIVED', 'PASS_WITH_ERRORS', 'OK_SKIPPED'):
            self.assertFalse(_strict_lvs_passed(bad_lvs), bad_lvs)

        opt_plan = {
            'plots': [{
                'id': 'opt', 'node': 'n', 'metric': 'm', 'unit': 'V',
                'direction': 'min', 'limit': '1', 'x_range': ['0', '1'], 'y_range': ['0', '2'],
                'conditions': ['c0'], 'required': False,
            }],
        }
        a_opt = {
            'signoff_plot_plan': opt_plan,
            'signoff_plot_plan_sha256': digest(opt_plan),
            'documents': {'n': {'plots': {}}},
            'design_contract': {'requirements': {'r': {
                'node': 'n', 'metric': 'm', 'unit': 'V', 'mode': 'deterministic',
                'direction': 'min', 'scale': 1,
            }}},
        }
        a_opt['plots'] = assess_plots(opt_plan, a_opt['documents'])
        b_opt_missing = {**a_opt, 'documents': {'n': {'plots': {}}}}
        b_opt_missing['plots'] = assess_plots(opt_plan, b_opt_missing['documents'])
        _compare_plots(a_opt, b_opt_missing, {'n.m': 1})

        b_opt_present = {
            **a_opt,
            'documents': {'n': {'plots': {'opt': {'traces': {'c0': [['0', '1.5']]}}}}},
        }
        b_opt_present['plots'] = assess_plots(opt_plan, b_opt_present['documents'])
        with self.assertRaises(ValueError):
            _compare_plots(a_opt, b_opt_present, {'n.m': 1})

        # BF1-04: No `or {1}` fallback when unit-matched deterministic requirement is absent.
        req_plan = {
            'plots': [{
                'id': 'p', 'node': 'n', 'metric': 'm', 'unit': 'GHz',
                'direction': 'min', 'limit': '1', 'x_range': ['0', '1'], 'y_range': ['0', '2'],
                'conditions': ['c0'], 'required': True,
            }],
        }
        a_unit = {
            'signoff_plot_plan': req_plan,
            'signoff_plot_plan_sha256': digest(req_plan),
            'documents': {'n': {'plots': {'p': {'traces': {'c0': [['0', '1.5']]}}}}},
            'design_contract': {'requirements': {'r': {
                'node': 'n', 'metric': 'm', 'unit': 'mV', 'mode': 'deterministic',
                'direction': 'min', 'scale': 1,
            }}},
        }
        a_unit['plots'] = assess_plots(req_plan, a_unit['documents'])
        b_unit = {
            **a_unit,
            'documents': {'n': {'plots': {'p': {'traces': {'c0': [['0', '1.6']]}}}}},
        }
        b_unit['plots'] = assess_plots(req_plan, b_unit['documents'])
        with self.assertRaises(ValueError):
            _compare_plots(a_unit, b_unit, {'n.m': 1})

        # BF1-09: Non-vector independent_input cannot equal primary evidence hash.
        same_sha = 'a' * 64
        rule = {
            'node': 'n', 'direction': 'min', 'conditions': ['c0'],
            'evidence': 'prim.txt', 'independent_method': 'alt', 'independent_input': 'in.txt',
        }
        ind_meta = {
            'valid': True, 'method': 'alt', 'command': 'cmd', 'contract_sha256': 'c' * 64,
            'point': {'v': 1}, 'file': 'ind.txt', 'sha256': 'b' * 64, 'input_sha256': same_sha,
            'value': 10,
        }
        ev_a = {'archive': {'nodes': {'n': {'files': {
            'prim.txt': {'sha256': 'd' * 64},
            'in.txt': {'sha256': same_sha},
            'ind.txt': {'sha256': 'b' * 64},
        }}}}}
        ev_b = {'archive': {'nodes': {'n': {'files': {
            'prim.txt': {'sha256': same_sha},
            'in.txt': {'sha256': same_sha},
            'ind.txt': {'sha256': 'b' * 64},
        }}}}}
        with self.assertRaises(ValueError):
            _compare_independent_files(
                ev_a, ev_b, rule,
                {'c0': {'value': 10, 'independent': dict(ind_meta)}},
                {'c0': {'value': 10, 'independent': dict(ind_meta)}},
                1, {},
            )

        # BF1-13: Prior reconciliation cannot bypass orig_shas check on reference_netlist.
        gds_sha = 'e' * 64
        ref_left = {'node': 'n', 'relpath': 'n/ref.spice', 'electrical_sha256': '1' * 64}
        ref_right = {'node': 'n', 'relpath': 'n/ref.spice', 'electrical_sha256': '2' * 64}
        layer_l = {'tapeout_artifacts': {'final_gds_sha256': gds_sha, 'extracted_netlist_sha256': 'a' * 64},
                   'nodes': [{'id': 'n', 'lvs': 'PASS'}]}
        layer_r = {'tapeout_artifacts': {'final_gds_sha256': gds_sha, 'extracted_netlist_sha256': 'a' * 64},
                   'nodes': [{'id': 'n', 'lvs': 'PASS'}]}
        doc_a = {
            'design_contract': {'pex_policy': {'reference_netlist': 'ref.spice'}},
            'pex_diagnostics': {'node': 'n', 'reference_diagnostics': ref_left},
            'archive': {'nodes': {'n': {'files': {'ref.spice': {'sha256': '1' * 64, 'relpath': 'n/ref.spice'}}}}},
        }
        doc_b = {
            'design_contract': {'pex_policy': {'reference_netlist': 'ref.spice'}},
            'pex_diagnostics': {'node': 'n', 'reference_diagnostics': ref_right},
            'archive': {'nodes': {'n': {'files': {'ref.spice': {'sha256': '1' * 64, 'relpath': 'n/ref.spice'}}}}},
        }
        with self.assertRaises(ValueError):
            _reconcile_equivalent_pex(layer_l, layer_r, doc_a, doc_b, {('n', 'ref.spice'): '2' * 64})

    # === Codex Axis 1 1-to-1 BF-1 Regression Suite (P0-01, P1-01..P1-09, P2-03, P2-04) ===

    def test_p0_01_and_p1_08_fresh_rebinds_original_pex_before_receipt_and_enforces_syntax_safety(self):
        from unittest.mock import patch
        from prism_core.pex_netlist import verify_bound_pex_diagnostics
        from prism_runtime import hg2_chip

        # P0-01: Tampered original PEX bytes with forged matching pex_diagnostics MUST fail!
        sky_tampered = SKY_RUN_A.replace('0.25000f', '0.35000f')
        left, right, tols = _make_signed_pair(left_pex=sky_tampered, right_pex=SKY_RUN_B)
        # Recompute forge attempt: swap left diagnostics to match SKY_RUN_B while keeping tampered file SHA.
        left['review_evidence']['pex_diagnostics'] = dict(right['review_evidence']['pex_diagnostics'])
        with TemporaryDirectory() as td:
            art = Path(td) / 'art'
            nd = art / 'I_top'
            nd.mkdir(parents=True)
            (nd / 'extracted_netlist.spice').write_bytes(sky_tampered.encode('utf-8'))
            (nd / 'final_gds.gds').write_bytes(b'GDS-BYTES-V1')
            arch_files = left['review_evidence']['archive']['nodes']['I_top']['files']
            pex_insp = {'I_top': {'extracted_netlist.spice': inspect_pex_netlist(sky_tampered, expected_top='inv_top')}}
            with self.assertRaisesRegex(ValueError, 'pex_diagnostics|disagrees|mismatch|electrical'):
                verify_bound_pex_diagnostics(left, pex_insp, effective_plan={'design_contract': {'pex_policy': {'top_subckt': 'inv_top'}}})
            # Positive control: authentic SKY_RUN_A passes verify_bound_pex_diagnostics.
            ok_left, ok_right, ok_tols = _make_signed_pair(left_pex=SKY_RUN_A, right_pex=SKY_RUN_B)
            ok_insp = {'I_top': {'extracted_netlist.spice': inspect_pex_netlist(SKY_RUN_A, expected_top='inv_top')}}
            verify_bound_pex_diagnostics(ok_left, ok_insp, effective_plan={'design_contract': {'pex_policy': {'top_subckt': 'inv_top'}}})
            _assert_fresh_layer0_matches(ok_left, ok_right, strict_budget_exact=True, tolerances=ok_tols)
            self.assertIn('extracted_netlist.spice', arch_files)

        # RR-20 / P0-01: Actually reach verify_bound_pex_diagnostics inside _rebuild_and_bind!
        with TemporaryDirectory() as td:
            base = Path(td)
            chip_d = base / 'chip'
            chip_d.mkdir()
            eng_d = base / 'engine'
            eng_d.mkdir()
            l0_p, a_p, m_p, man_p = base / 'l0.json', base / 'a.json', base / 'm.json', base / 'man.json'
            hg1_p, art_d = base / 'hg1.json', base / 'art'
            (art_d / 'I_top').mkdir(parents=True)
            (art_d / 'I_top' / 'extracted_netlist.spice').write_text(sky_tampered, encoding='utf-8')
            ledger_p = base / 'ledger.json'
            ledger_p.write_bytes(b'{}')
            rec_out = base / 'receipt.json'
            left['parent_hg1'] = {'manifest_sha256': '3' * 64, 'plan_sha256': '1' * 64, 'epoch': 1}
            left['worktree_ref'] = 'a' * 40
            left['all_can_tapeout'] = False
            right['parent_hg1'] = dict(left['parent_hg1'])
            right['worktree_ref'] = 'a' * 40
            right['all_can_tapeout'] = False
            l0_p.write_bytes(canonical(left))
            a_p.write_bytes(canonical({'verdict': 'PASS_TO_HUMAN'}))
            m_p.write_bytes(canonical({'models': {}}))
            full_hg2_man = {
                'schema': 'prism.hg2-manifest/v1', 'candidate_id': 'cand-1',
                'tapeout_artifacts': {},
                'escalation_state': 'PASS_TO_HUMAN', 'required_waiver_ids': [],
                'layer0_ci': {'all_can_tapeout': False}, 'layer1_reviewer': {'verdict': 'PASS_TO_HUMAN'},
            }
            man_p.write_bytes(canonical(full_hg2_man))
            hg1_p.write_bytes(canonical({'schema': 'prism.hg1-manifest/v1', 'commit_sha': 'b' * 40}))
            fake_hg1_row = {'checkpoint': True, 'response': {'signed': {'decision': 'Approve', 'subject': {'ci': {'merge_sha': 'b' * 40}}}}}
            tampered_insp = {'I_top': {'extracted_netlist.spice': inspect_pex_netlist(sky_tampered, expected_top='inv_top')}}
            rebuilt_ok = {'layer0': right, 'dag_report': {'plan_sha256': '1' * 64, 'effective_plan_sha256': '1' * 64}}
            with patch.object(hg2_chip.release, 'verify_local', return_value=None), \
                 patch.object(hg2_chip, 'require_external', return_value=None), \
                 patch('prism_runtime.epoch_usage.ledger', return_value=ledger_p), \
                 patch.object(hg2_chip, 'commit_sha', side_effect=lambda x: x), \
                 patch.object(hg2_chip, 'build_manifest', return_value=full_hg2_man), \
                 patch.object(hg2_chip, 'evaluate_signoff_ssot', return_value={}), \
                 patch.object(hg2_chip, 'bind_signoff_state', return_value=full_hg2_man), \
                 patch.object(hg2_chip.personal, 'history', return_value=(fake_hg1_row, [], 'frozen')), \
                 patch.object(hg2_chip.approval, 'verify_oracle_freeze_locked', return_value={'hg1_manifest_sha256': '3' * 64}), \
                 patch.object(hg2_chip, 'verify_archived_artifacts', return_value={
                     'manifest_sha256': left['artifact_manifest_sha256'], 'verified_files': 1,
                     'pex_inspections': tampered_insp, 'review_documents': {}, 'manifest': {},
                 }), \
                 patch.object(hg2_chip, 'issue_fresh_verification_receipt') as mock_issue, \
                 patch.object(hg2_chip, 'build_layer0_from_dag', return_value=rebuilt_ok), \
                 patch.object(hg2_chip, '_execute_fresh_verification', return_value=rebuilt_ok), \
                 patch.object(hg2_chip, 'Revision') as mock_rev, \
                 patch.object(hg2_chip, 'verify_bound_pex_diagnostics', wraps=verify_bound_pex_diagnostics) as spy_bind:
                mock_rev.at.return_value.read_head.return_value = {
                    'governance/plan.json': canonical({'epoch': 1, 'pex_policy': {'top_subckt': 'inv_top'}}),
                    'verify/w.py': b'print("ok")\n',
                }
                with self.assertRaisesRegex(ValueError, 'tamper|mismatch|hash|SHA|diagnostics|differs'):
                    hg2_chip._rebuild_and_bind(
                        root=chip_d, folder=base, owner={'fingerprint': 'fp', 'repo_id': 1, 'schema': 'prism.personal-trustful-owner/v2'},
                        repo_id=1, engine_root=eng_d, engine_sha='9' * 40, ci_sha='8' * 40,
                        layer0_path=l0_p, audit_path=a_p, models_path=m_p, hg2_manifest_path=man_p,
                        hg1_manifest_path=hg1_p, artifacts_dir=art_d, verify_fresh=True, write_fresh_receipt_path=rec_out,
                    )
                self.assertGreaterEqual(spy_bind.call_count, 1, 'must genuinely reach verify_bound_pex_diagnostics')
                self.assertEqual(mock_issue.call_count, 0)
                self.assertFalse(rec_out.exists())

            # Positive control (RR-20): Genuine SKY_RUN_A on disk vs reordered SKY_RUN_B passes verify_bound_pex_diagnostics!
            ok_left, ok_right, _ok_tols = _make_signed_pair(left_pex=SKY_RUN_A, right_pex=SKY_RUN_B)
            ok_left['parent_hg1'] = dict(left['parent_hg1'])
            ok_left['worktree_ref'] = 'a' * 40
            ok_left['all_can_tapeout'] = False
            ok_right['parent_hg1'] = dict(left['parent_hg1'])
            ok_right['worktree_ref'] = 'a' * 40
            ok_right['all_can_tapeout'] = False
            (art_d / 'I_top' / 'extracted_netlist.spice').write_text(SKY_RUN_A, encoding='utf-8')
            l0_p.write_bytes(canonical(ok_left))
            good_insp = {'I_top': {'extracted_netlist.spice': inspect_pex_netlist(SKY_RUN_A, expected_top='inv_top')}}
            dag_p = base / 'dag_report.json'
            dag_p.write_bytes(canonical({'plan_sha256': '1' * 64, 'effective_plan_sha256': '1' * 64}))
            from contextlib import nullcontext
            for dp in (None, dag_p):
                with self.subTest(dag_report=dp is not None):
                    rebuilt_pos = {
                        'layer0': ok_left if dp is not None else ok_right,
                        'fresh_l0': ok_right,
                        'strict_budget_exact': True,
                        'frozen_commit': 'b' * 40, 'candidate_commit': 'a' * 40,
                        'dag_report': {'plan_sha256': '1' * 64, 'effective_plan_sha256': '1' * 64},
                        'artifact_manifest_sha256': ok_right['artifact_manifest_sha256'],
                    }
                    rebuilt_fresh = {
                        'layer0': ok_right,
                        'fresh_l0': ok_right,
                        'strict_budget_exact': True,
                        'frozen_commit': 'b' * 40, 'candidate_commit': 'a' * 40,
                        'dag_report': {'plan_sha256': '1' * 64, 'effective_plan_sha256': '1' * 64},
                        'artifact_manifest_sha256': ok_right['artifact_manifest_sha256'],
                    }
                    with patch.object(hg2_chip.release, 'verify_local', return_value=None), \
                         patch.object(hg2_chip, 'require_external', return_value=None), \
                         patch('prism_runtime.epoch_usage.ledger', return_value=ledger_p), \
                         patch('prism_runtime.usage_snapshot.decision_window', return_value=nullcontext()), \
                         patch.object(hg2_chip, 'commit_sha', side_effect=lambda x: x), \
                         patch.object(hg2_chip, 'build_manifest', return_value=full_hg2_man), \
                         patch.object(hg2_chip, 'evaluate_signoff_ssot', return_value={}), \
                         patch.object(hg2_chip, 'bind_signoff_state', return_value=full_hg2_man), \
                         patch.object(hg2_chip.personal, 'history', return_value=(fake_hg1_row, [], 'frozen')), \
                         patch.object(hg2_chip.approval, 'verify_oracle_freeze_locked', return_value={'hg1_manifest_sha256': '3' * 64}), \
                         patch.object(hg2_chip, 'verify_archived_artifacts', return_value={
                             'manifest_sha256': ok_left['artifact_manifest_sha256'], 'verified_files': 1,
                             'pex_inspections': good_insp, 'review_documents': {}, 'manifest': {},
                         }), \
                         patch.object(hg2_chip, 'issue_fresh_verification_receipt', return_value={'receipt': 'ok'}) as mock_issue_ok, \
                         patch.object(hg2_chip, 'build_layer0_from_dag', return_value=rebuilt_pos), \
                         patch.object(hg2_chip, '_execute_fresh_verification', return_value=rebuilt_fresh), \
                         patch.object(hg2_chip, 'Revision') as mock_rev_ok, \
                         patch.object(hg2_chip, 'verify_bound_pex_diagnostics', wraps=verify_bound_pex_diagnostics) as spy_bind_ok:
                        mock_rev_ok.at.return_value.read_head.return_value = {
                            'governance/plan.json': canonical({'epoch': 1, 'measurement_tolerances': _ok_tols, 'pex_policy': {'top_subckt': 'inv_top'}}),
                            'verify/w.py': b'print("ok")\n',
                        }
                        hg2_chip._rebuild_and_bind(
                            root=chip_d, folder=base, owner={'fingerprint': 'fp', 'repo_id': 1, 'repo': 'local/c', 'approver': 'alice', 'schema': 'prism.personal-trustful-owner/v2'},
                            repo_id=1, engine_root=eng_d, engine_sha='9' * 40, ci_sha='8' * 40,
                            layer0_path=l0_p, audit_path=a_p, models_path=m_p, hg2_manifest_path=man_p,
                            hg1_manifest_path=hg1_p, dag_report_path=dp, artifacts_dir=art_d, verify_fresh=True,
                            write_fresh_receipt_path=rec_out,
                        )
                        self.assertGreaterEqual(spy_bind_ok.call_count, 1)
                        self.assertEqual(mock_issue_ok.call_count, 1)

        # P1-08: Adopted SPICE syntax/forbidden directives fail unconditionally even with
        # include_pex_policy=False and identical SHAs across runs.
        for label, bad_text in (
            ('forbidden_include', '.subckt inv_top IN OUT VDD VSS\n.include library.sp\nM0 OUT IN VSS VSS nmos\n.ends inv_top\n'),
            ('unknown_directive', '.subckt inv_top IN OUT VDD VSS\n.control\nrun\n.endc\nM0 OUT IN VSS VSS nmos\n.ends inv_top\n'),
        ):
            with self.subTest(case=label):
                l_bad, r_bad, t_bad = _make_signed_pair(
                    left_pex=bad_text, right_pex=bad_text, include_pex_policy=False,
                )
                with self.assertRaisesRegex(ValueError, 'syntax|parse_error|safety|invalid|forbidden|SPICE'):
                    compare_review(l_bad, r_bad, t_bad)
        # Valid SPICE with pex_policy absent passes.
        l_ok, r_ok, t_ok = _make_signed_pair(left_pex=SKY_RUN_A, right_pex=SKY_RUN_B, include_pex_policy=False)
        compare_review(l_ok, r_ok, t_ok)

    def test_p1_01_subckt_default_params_in_electrical_signature(self):
        base_a = '.subckt T d g s params: size=1u\nM1 d g s s n w={size} l=1u\nC1 d s 1f\n.ends T\n'
        base_b = '.subckt T d g s params: size=2u\nM1 d g s s n w={size} l=1u\nC1 d s 1f\n.ends T\n'
        equiv_a = '.subckt T d g s params: size = 1000n\nM1 d g s s n w={size} l=1u\nC1 d s 1f\n.ends T\n'
        equiv_sci = '.subckt T d g s params: size=1e-6\nM1 d g s s n w={size} l=1u\nC1 d s 1f\n.ends T\n'
        equiv_dec = '.subckt T d g s params: size=0.000001\nM1 d g s s n w={size} l=1u\nC1 d s 1f\n.ends T\n'
        bad_hdr = '.subckt T d g s params: broken_token\nM1 d g s s n w=1u l=1u\n.ends T\n'
        dup_port = '.subckt T d d s\nM1 d d s s n w=1u l=1u\n.ends T\n'
        self.assertFalse(compare_pex_netlists(base_a, base_b)['ok'])
        self.assertTrue(compare_pex_netlists(base_a, equiv_a)['ok'])
        # RR-18: SI vs scientific vs decimal notations of identical physical value MUST match.
        self.assertTrue(compare_pex_netlists(base_a, equiv_sci)['ok'])
        self.assertTrue(compare_pex_netlists(base_a, equiv_dec)['ok'])
        self.assertFalse(compare_pex_netlists(base_a, base_a.replace('1u', '2e-6'))['ok'])
        self.assertTrue(inspect_pex_netlist(bad_hdr)['parse_errors'])
        self.assertFalse(inspect_pex_netlist(dup_port)['ok'])

    def test_p1_02_mixed_hierarchy_and_trailing_tokens_after_end_rejected(self):
        hier = '.subckt leaf a b\nM0 a b b b nmos w=1u l=1u\n.ends leaf\n.subckt top a b\nX0 a b leaf\n.ends top\n'
        flat = '* flat\nM0 d g s s nmos w=1u l=1u\nC0 d s 1f\n.end\n'
        mixed = hier + '\nRext 1 0 10\n'
        after_end_inc = flat + '.include library.sp\n'
        after_end_el = flat + 'R1 d s 5\n'
        two_ends = flat + '.end\n'
        ok_comment_tail = flat + '* trailing comment\n   \n'
        self.assertTrue(inspect_pex_netlist(hier)['ok'])
        self.assertTrue(inspect_pex_netlist(flat)['ok'])
        self.assertTrue(inspect_pex_netlist(ok_comment_tail)['ok'])
        for label, bad in (
            ('mixed', mixed), ('after_end_inc', after_end_inc),
            ('after_end_el', after_end_el), ('two_ends', two_ends),
        ):
            with self.subTest(case=label):
                d = inspect_pex_netlist(bad)
                self.assertFalse(d['ok'], f'{label}: expected failure')
                self.assertTrue(d['parse_errors'], f'{label}: expected parse_errors')

    def test_p1_03_order_sensitive_directive_redefinitions_rejected(self):
        body = '.subckt t d g s\nM0 d g s s nmos w=1u l=1u\nC0 d s 1f\n.ends t\n'
        for label, deck in (
            ('dup_param', '.param size=1u\n.param size=2u\n' + body),
            ('dup_param_rev', '.param size=2u\n.param size=1u\n' + body),
            ('dup_option', '.option scale=1\n.option scale=2\n' + body),
            ('dup_temp', '.temp 25\n.temp 125\n' + body),
            ('dup_ic', '.ic v(d)=0\n.ic v(d)=1\n' + body),
            ('dup_model', '.model nmos nmos level=1\n.model nmos nmos level=2\n' + body),
        ):
            with self.subTest(case=label):
                self.assertFalse(inspect_pex_netlist(deck)['ok'], label)
        # Distinct keys in opposite order stay equivalent.
        d1 = inspect_pex_netlist('.param a=1u\n.param b=2u\n' + body)
        d2 = inspect_pex_netlist('.param b=2u\n.param a=1u\n' + body)
        self.assertTrue(d1['ok'] and d2['ok'])
        self.assertEqual(d1['electrical_sha256'], d2['electrical_sha256'])
        # Same parameter name in distinct subckt scopes stays valid.
        scoped = (
            '.param size=1u\n'
            '.subckt c1 a b\n.param size=2u\nM0 a b b b nmos w={size} l=1u\n.ends c1\n'
            '.subckt top a b\nX0 a b c1\n.ends top\n'
        )
        self.assertTrue(inspect_pex_netlist(scoped)['ok'])

    def test_p1_04_appendix_a_mos_gate_swap_and_series_cap_shift_detected(self):
        # Appendix A: two identical MOSFETs whose gates are swapped across distinct RC branches.
        app_a_1 = (
            '.subckt t IN1 IN2 OUT1 OUT2 VSS\n'
            'R1 IN1 g1 10\nR2 IN2 g2 10\n'
            'C1 g1 VSS 1f\nC2 g2 VSS 2f\n'
            'M1 OUT1 g1 VSS VSS nmos w=1u l=0.15u\n'
            'M2 OUT2 g2 VSS VSS nmos w=1u l=0.15u\n'
            '.ends t\n'
        )
        app_a_swapped = app_a_1.replace('M1 OUT1 g1', 'M1 OUT1 g2').replace('M2 OUT2 g2', 'M2 OUT2 g1')
        self.assertFalse(compare_pex_netlists(app_a_1, app_a_swapped)['ok'])
        # Node rename + card reorder + symmetric R/C pin swap stay equivalent.
        app_a_renamed = (
            '.subckt t IN1 IN2 OUT1 OUT2 VSS\n'
            'M2 OUT2 net_b VSS VSS nmos w=1u l=0.15u\n'
            'C2 VSS net_b 2f\nR2 net_b IN2 10\n'
            'M1 OUT1 net_a VSS VSS nmos w=1u l=0.15u\n'
            'C1 VSS net_a 1f\nR1 net_a IN1 10\n'
            '.ends t\n'
        )
        self.assertTrue(compare_pex_netlists(app_a_1, app_a_renamed)['ok'])

    def test_p1_05_appendix_b_cfi_ring_pairs_and_search_budget_fail_closed(self):
        def make_ring_deck(cycles: list[int]) -> str:
            lines = ['.subckt g V0', 'M0 V0 V0 V0 V0 nmos w=1u l=1u']
            idx = 0
            cidx = 0
            for sz in cycles:
                nodes = [f'n{idx + k}' for k in range(sz)]
                idx += sz
                for u in nodes:
                    lines.append(f'R{u} V0 {u} 1')
                for k in range(sz):
                    lines.append(f'C{cidx} {nodes[k]} {nodes[(k + 1) % sz]} 1f')
                    cidx += 1
            lines.append('.ends g')
            return '\n'.join(lines) + '\n'

        for n in (6, 32, 66):
            with self.subTest(ring_n=n):
                single = make_ring_deck([n])
                split = make_ring_deck([n // 2, n // 2])
                res = compare_pex_netlists(single, split)
                self.assertFalse(res['ok'], f'C_{n} vs C_{n//2}+C_{n//2} must not match')
        # Isomorphic renamed C_32 passes.
        import re as _re
        c32_a = make_ring_deck([32])
        c32_b = _re.sub(r'\bn(\d+)\b', r'm\1', c32_a)
        self.assertTrue(compare_pex_netlists(c32_a, c32_b)['ok'])
        # Artificially tiny search budget fails closed as uncertified.
        res_small_insp = inspect_pex_netlist(c32_a, max_search_steps=2)
        self.assertFalse(res_small_insp['ok'])
        self.assertFalse(res_small_insp.get('isomorphism_certified', True))

    def test_p1_06_negative_and_overflow_rc_values_rejected_across_card_lengths(self):
        hdr = '.subckt t d g s\nM0 d g s s nmos w=1u l=1u\n'
        tail = '.ends t\n'
        for label, card in (
            ('neg_r_4tok', 'R0 d g -10\n'),
            ('neg_r_5tok', 'R0 d g -10 tc=0\n'),
            ('neg_r_named', 'R0 d g r=-1\n'),
            ('ovf_c_5tok', 'C0 d g 1e500 m=1\n'),
            # RR-11: Quoted/braced negative & overflow scalars, valueless R card.
            ('quoted_neg_r', "R0 d g '-10' tc=0\n"),
            ('quoted_ovf_c', "C2 d g c='1e500'\n"),
            ('dquoted_neg_c', 'C2 d g "-5f"\n'),
            ('braced_neg_c', 'C2 d g {-1f} m=1\n'),
            ('valueless_r', 'R0 d g\n'),
            ('valueless_r_tc', 'R0 d g tc1=0\n'),
        ):
            with self.subTest(case=label):
                d = inspect_pex_netlist(hdr + card + tail)
                self.assertFalse(d['ok'], label)
                self.assertTrue(d['parse_errors'], label)
        # RR-11: Mismatched .ends name MUST be rejected even with no pex_policy!
        bad_ends = inspect_pex_netlist(hdr + 'C0 d g 1f\n.ends BAD\n')
        self.assertFalse(bad_ends['ok'])
        self.assertTrue(any('mismatched .ends' in e for e in bad_ends['parse_errors']))
        # Valid model-backed R/C, bracket model, and 0F cap stay valid.
        ok = inspect_pex_netlist(hdr + 'R0 d g rpoly l=1u w=1u\nR1 d s $[rmod] w=1u\nC0 d g 0f\n' + tail)
        self.assertTrue(ok['ok'], ok['parse_errors'])

    def test_rr12_ic_and_nodeset_bound_to_graph_isomorphism_vertices(self):
        for kw in ('.ic', '.nodeset'):
            with self.subTest(directive=kw):
                d_a = (
                    f'.global d g s\n{kw} v(na)=1\n'
                    'M0 d g s s n\nR0 d na 1\nR1 na nb 10\nC1 na s 1f\nC2 nb s 2f\n.end\n'
                )
                d_swap_only = (
                    f'.global d g s\n{kw} v(na)=1\n'
                    'M0 d g s s n\nR0 d nb 1\nR1 nb na 10\nC1 nb s 1f\nC2 na s 2f\n.end\n'
                )
                d_swap_both = (
                    f'.global d g s\n{kw} v(nb)=1\n'
                    'M0 d g s s n\nR0 d nb 1\nR1 nb na 10\nC1 nb s 1f\nC2 na s 2f\n.end\n'
                )
                self.assertFalse(compare_pex_netlists(d_a, d_swap_only)['ok'])
                self.assertTrue(compare_pex_netlists(d_a, d_swap_both)['ok'])
        # Unsupported current initial condition and duplicate .ic on same node rejected.
        self.assertFalse(inspect_pex_netlist('.global d g s\n.ic i(l1)=0\nM0 d g s s n\n.end\n')['ok'])
        self.assertFalse(inspect_pex_netlist('.global d g s\n.ic v(d)=0\n.ic v(d)=1\nM0 d g s s n\n.end\n')['ok'])

    def test_rr13_duplicate_device_parameters_and_pins_rejected(self):
        hdr = '.subckt t d g s\n'
        tail = '.ends t\n'
        self.assertFalse(inspect_pex_netlist(hdr + 'M0 d g s s n w=1u w=2u\n' + tail)['ok'])
        self.assertFalse(inspect_pex_netlist(hdr + 'M0 d g s s n w=1u W=2u\n' + tail)['ok'])
        self.assertFalse(inspect_pex_netlist(hdr + 'X0 $pins a=d a=g leaf\n' + tail)['ok'])
        self.assertFalse(inspect_pex_netlist('.subckt t d g params: w=1u w=2u\nM0 d g g g n\n.ends t\n')['ok'])
        # Distinct parameters in opposite order stay equivalent.
        p1 = hdr + 'M0 d g s s n w=1u l=2u\n' + tail
        p2 = hdr + 'M0 d g s s n l=2u w=1u\n' + tail
        self.assertTrue(compare_pex_netlists(p1, p2)['ok'])

    def test_rr17_shared_hierarchy_depth_limit_is_order_invariant(self):
        def build_deck(shared_name: str, chain_len: int) -> str:
            # Shared 35-level subtree reachable directly from TOP AND via chain_len chain.
            lines = [f'.subckt {shared_name} a b', 'M0 a b b b nmos w=1u l=1u', '.ends ' + shared_name]
            prev = shared_name
            for i in range(1, 35):
                cur = f'sh_{i:02d}'
                lines.extend([f'.subckt {cur} a b', f'X0 a b {prev}', '.ends ' + cur])
                prev = cur
            shared_top = prev
            chain_prev = shared_top
            for j in range(1, chain_len + 1):
                cur = f'ch_{j:02d}'
                lines.extend([f'.subckt {cur} a b', f'X0 a b {chain_prev}', '.ends ' + cur])
                chain_prev = cur
            lines.extend(['.subckt top a b', f'X_direct a b {shared_top}', f'X_chain a b {chain_prev}', '.ends top'])
            return '\n'.join(lines) + '\n'

        # Total height = 35 + chain_len: chain_len=25 -> 60 (ok), 29 -> 64 (ok), 30 -> 65 (reject), 35 -> 70 (reject).
        for chain_len, expect_ok in ((25, True), (29, True), (30, False), (35, False)):
            r_early = inspect_pex_netlist(build_deck('a_shared', chain_len))
            r_late = inspect_pex_netlist(build_deck('z_shared', chain_len))
            self.assertEqual(r_early['ok'], expect_ok, f'chain={chain_len} early: {r_early["parse_errors"]}')
            self.assertEqual(r_late['ok'], expect_ok, f'chain={chain_len} late: {r_late["parse_errors"]}')

    def test_rr19_internal_node_named_like_dev_vertex_does_not_collide(self):
        base = '.subckt t d g s\nM0 d g s s n\nR0 d n_int 1\nC0 n_int s 1f\n.ends t\n'
        for alias in ('foo', '$dev:0', '$dev:1', 'd:0', 'n:foo'):
            with self.subTest(node=alias):
                renamed = base.replace('n_int', alias)
                self.assertTrue(compare_pex_netlists(base, renamed)['ok'], f'failed for {alias}')

    def test_p1_07_severed_ports_checked_beyond_32_item_cap(self):
        ports = [f'p{i:02d}' for i in range(33)]
        deck = f'.subckt t {" ".join(ports)}\nM0 p00 p00 p00 p00 nmos w=1u l=1u\n.ends t\n'
        d = inspect_pex_netlist(deck)
        # p01..p32 are disconnected (32 ports); add p33 so 33 ports disconnected.
        ports34 = [f'p{i:02d}' for i in range(34)]
        deck34 = f'.subckt t {" ".join(ports34)}\nM0 p00 p00 p00 p00 nmos w=1u l=1u\n.ends t\n'
        d34 = inspect_pex_netlist(deck34)
        errs_tail = evaluate_pex_policy(d34, {'mode': 'no_parasitics', 'allowed_disconnected_ports': ports34[1:33]})
        self.assertTrue(any('p33' in e for e in errs_tail), errs_tail)
        errs_head = evaluate_pex_policy(d34, {'mode': 'no_parasitics', 'allowed_disconnected_ports': ports34[2:]})
        self.assertTrue(any('p01' in e for e in errs_head), errs_head)
        errs_all = evaluate_pex_policy(d34, {'mode': 'no_parasitics', 'allowed_disconnected_ports': ports34[1:]})
        self.assertEqual(errs_all, [])
        self.assertTrue(len(d['severed_ports']) >= 32)

    def test_p1_09_independent_input_alias_rejected_regardless_of_tolerance(self):
        for tol in (0, 5):
            with self.subTest(tol=tol):
                same = b'identical-evidence-bytes'
                l_doc, r_doc, tols = _make_signed_pair(
                    left_pex=SKY_RUN_A, right_pex=SKY_RUN_A, in_left=same, in_right=same, tol=tol,
                )
                # Point independent_input SHA to equal primary evidence SHA in left run.
                l_files = l_doc['review_evidence']['archive']['nodes']['I_top']['files']
                prim_sha = l_files['gain.values.json']['sha256']
                l_files['raw.txt']['sha256'] = prim_sha
                new_arch_sha = digest(l_doc['review_evidence']['archive'])
                l_doc['artifact_manifest_sha256'] = new_arch_sha
                l_doc['review_evidence']['documents']['I_top']['requirements']['R1']['tt']['independent']['input_sha256'] = prim_sha
                l_doc['review_evidence']['documents']['I_top']['artifact_manifest_sha256'] = new_arch_sha
                with self.assertRaisesRegex(ValueError, 'independent|copy'):
                    compare_review(l_doc, r_doc, {} if tol == 0 else tols)

    def test_p2_03_strict_lvs_pass_token_required(self):
        from prism_core.review_comparison import _strict_lvs_passed
        self.assertTrue(_strict_lvs_passed('PASS'))
        self.assertTrue(_strict_lvs_passed('  PASS  '))
        for bad in ('PASS_WITH_WARNINGS', 'BYPASS', 'NOT_PASS', True, 1, None, ''):
            with self.subTest(val=bad):
                self.assertFalse(_strict_lvs_passed(bad))

    def test_p2_04_shared_hierarchy_dag_memoization_and_depth_guard(self):
        import time
        # 17-level shared binary DAG (2^17 = 131,072 virtual leaf instances).
        lines = ['.subckt lv0 a b', 'M0 a b b b nmos w=1u l=1u', 'C0 a b 1f', '.ends lv0']
        for i in range(1, 18):
            lines.extend([
                f'.subckt lv{i} a b',
                f'X1 a b lv{i - 1}',
                f'X2 a b lv{i - 1}',
                f'.ends lv{i}',
            ])
        t0 = time.monotonic()
        d = inspect_pex_netlist('\n'.join(lines) + '\n', expected_top='lv17')
        elapsed = time.monotonic() - t0
        self.assertTrue(d['ok'], d['parse_errors'])
        self.assertLess(elapsed, 0.5, f'DAG aggregation too slow: {elapsed:.3f}s')
        self.assertEqual(d['device_count'], 2**17)
        self.assertEqual(d['c_total_zf'], 2**17 * 1_000_000)

        # Depth > 64 fails closed cleanly.
        deep = ['.subckt d0 a b', 'M0 a b b b nmos w=1u l=1u', '.ends d0']
        for i in range(1, 70):
            deep.extend([f'.subckt d{i} a b', f'X1 a b d{i - 1}', f'.ends d{i}'])
        d_deep = inspect_pex_netlist('\n'.join(deep) + '\n', expected_top='d69')
        self.assertFalse(d_deep['ok'])
        self.assertTrue(d_deep['parse_errors'])


if __name__ == '__main__':
    unittest.main()
