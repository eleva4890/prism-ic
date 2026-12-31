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


if __name__ == '__main__':
    unittest.main()
