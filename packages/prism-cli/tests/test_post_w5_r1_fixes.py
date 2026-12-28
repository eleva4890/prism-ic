"""Adversarial & E2E regression tests for Post-Wave5 Round 1 Review fixes (RA1, RB1, RC1)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from prism_core.assumptions import ASSUMPTIONS_SCHEMA, evaluate_assumptions_against_measurements
from prism_core.canonical import canonical, digest
from prism_core.connectivity import CONNECTIVITY_SCHEMA, validate_connectivity
from prism_core.dag import compile_dag
from prism_core.hg2_dossier import (
    build_chip_layer0_signoff,
    build_manifest,
    compare_must_checks_with_tolerance,
    evaluate_human_decision,
    validate_layer0,
)
from prism_core.oracle_amendment import (
    AMENDMENT_SCHEMA,
    validate_amendment_paths,
    validate_oracle_amendment,
)
from prism_core.plan import validate_plan
from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
from prism_runtime.hg2_fresh_receipt import (
    fresh_receipt_signer_fingerprint,
    issue_fresh_verification_receipt,
    verify_fresh_verification_receipt,
)
from prism_runtime.oracle_amendment_runner import (
    amendment_signer_fingerprint,
    approve_oracle_amendment,
    load_verified_amendments,
)
from prism_runtime.pre_hg1_controls import _compute_work_control_cache_key, _read_work_cache, _write_work_cache
from prism_runtime.ralplan_headless import (
    EXIT_IN_PROGRESS,
    EXIT_INTERNAL_ERROR,
    inspect_ralplan_status,
    run_ralplan_headless,
)


def _sample_dag():
    return compile_dag({
        'schema': 'prism.dag/v1',
        'nodes': [
            {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['ok']},
            {'id': 'W_a', 'kind': 'Work', 'level': 'L2', 'write_scope': ['workspace/cells/W_a/dut.sp'], 'ports': ['p']},
            {'id': 'W_b', 'kind': 'Work', 'level': 'L2', 'write_scope': ['workspace/cells/W_b/dut.sp'], 'ports': ['q']},
            {'id': 'I_top', 'kind': 'Integration', 'ports': ['top']},
        ],
        'edges': [
            {'from': 'G1_walking_skeleton', 'to': 'W_a', 'kind': 'unlock', 'requires': 'Frozen'},
            {'from': 'G1_walking_skeleton', 'to': 'W_b', 'kind': 'unlock', 'requires': 'Frozen'},
            {'from': 'W_a', 'to': 'I_top', 'kind': 'bind', 'port': 'p'},
            {'from': 'W_b', 'to': 'I_top', 'kind': 'bind', 'port': 'q'},
        ],
    })


def _sample_plan():
    return {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': ['W_a', 'W_b'], 'integration_nodes': ['I_top']},
        'atomic_gates': {
            'W_a': {
                'recipe': 'r', 'testbench': 'verify/tb_a.py', 'oracle_cmd': 'verify/run_a.py',
                'corners': ['tt'], 'required_checks': ['chk_a'], 'budget_axes': ['area_um2'],
            },
            'W_b': {
                'recipe': 'r', 'testbench': 'verify/tb_b.py', 'oracle_cmd': 'verify/run_b.py',
                'corners': ['tt'], 'required_checks': ['chk_b'], 'budget_axes': ['area_um2'],
            },
        },
        'subagent_tasks': {
            'W_a': {'write_scope': ['workspace/cells/W_a/dut.sp'], 'architect': 'a', 'builder': 'b', 'reviewer': 'r', 'max_attempts': 2, 'escalation': 'e'},
            'W_b': {'write_scope': ['workspace/cells/W_b/dut.sp'], 'architect': 'a', 'builder': 'b', 'reviewer': 'r', 'max_attempts': 2, 'escalation': 'e'},
        },
        'compute_budget': {
            'hard_cap_usd_cents': 1000, 'max_tokens': 100000, 'max_cpu_minutes': 60,
            'reserve_pct': 15, 'warn_pct': 70, 'stop_pct': 90,
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 20, 'max_oracle_failures': 2},
        'max_oracle_amendments': 2,
    }


class Round1OracleAmendmentSecurityTests(unittest.TestCase):
    def test_ra1_01_plan_json_mutation_outside_verification_keys_rejected(self) -> None:
        dag = _sample_dag()
        base_plan = _sample_plan()
        mutated = json.loads(json.dumps(base_plan))
        mutated['compute_budget']['hard_cap_usd_cents'] = 99_999_999
        amend = {
            'schema': AMENDMENT_SCHEMA,
            'amendment_id': 'AMD-PLAN-1',
            'epoch': 1,
            'frozen_commit': 'a' * 40,
            'base_oracle_tree_sha256': '1' * 64,
            'new_oracle_tree_sha256': '2' * 64,
            'changed_files': ['governance/plan.json'],
            'affected_works': ['W_a'],
            'estimated_reverify_cpu_minutes': 5,
            'direction': 'bugfix',
            'reason': 'Attempt to raise compute budget via oracle amendment',
        }
        with self.assertRaisesRegex(ValueError, 'cannot modify governance/plan.json top-level key'):
            validate_oracle_amendment(amend, dag_nodes=dag, base_plan=base_plan, new_plan=mutated)

        # Missing base_plan/new_plan when touching governance/plan.json also fails closed
        with self.assertRaises(ValueError):
            validate_oracle_amendment(amend, dag_nodes=dag)

    def test_ra1_02_windows_backslash_traversal_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, 'unsafe path'):
            validate_amendment_paths([r'verify\..\..\governance\contract.json'])
        with self.assertRaisesRegex(ValueError, 'unsafe path'):
            validate_amendment_paths(['verify/a/../contract.json'])

    def test_ra1_03_04_05_12_epoch_cap_hash_chain_fingerprint_and_shared_verify_stale(self) -> None:
        dag = _sample_dag()
        plan = _sample_plan()
        base = {
            'schema': AMENDMENT_SCHEMA,
            'amendment_id': 'AMD-1',
            'epoch': 1,
            'frozen_commit': 'a' * 40,
            'base_oracle_tree_sha256': '1' * 64,
            'new_oracle_tree_sha256': '2' * 64,
            'changed_files': ['verify/common.py'],
            'affected_works': ['W_a'],
            'estimated_reverify_cpu_minutes': 10,
            'direction': 'bugfix',
            'reason': 'Fix shared helper',
        }
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / 'personal'
            fp = amendment_signer_fingerprint(folder)
            # RA1-12: shared verify/common.py must mark ALL works (W_a AND W_b) + I_top stale!
            rec1 = approve_oracle_amendment(folder, base, dag_nodes=dag, plan=plan, expected_signer_fingerprint=fp)
            self.assertEqual(rec1['stale_nodes'], ['I_top', 'W_a', 'W_b'])

            # RA1-03: Changing frozen_commit in same Epoch MUST NOT reset cap (plan.max_oracle_amendments == 2)
            rec2 = approve_oracle_amendment(
                folder,
                {**base, 'amendment_id': 'AMD-2', 'frozen_commit': 'b' * 40, 'new_oracle_tree_sha256': '3' * 64},
                dag_nodes=dag, plan=plan, expected_signer_fingerprint=fp,
            )
            self.assertEqual(rec2['sequence'], 2)
            with self.assertRaisesRegex(ValueError, 'cap reached'):
                approve_oracle_amendment(
                    folder,
                    {**base, 'amendment_id': 'AMD-3', 'frozen_commit': 'c' * 40, 'new_oracle_tree_sha256': '4' * 64},
                    dag_nodes=dag, plan=plan, expected_signer_fingerprint=fp,
                )

            # RA1-05: Wrong signer fingerprint MUST fail closed
            with self.assertRaisesRegex(ValueError, 'fingerprint mismatch'):
                load_verified_amendments(folder, expected_signer_fingerprint='0' * 64)

            # RA1-04: Deleting an entry from oracle_amendments.json MUST break hash chain / signed head
            lpath = folder / 'oracle_amendments.json'
            doc = json.loads(lpath.read_text(encoding='utf-8'))
            doc['entries'] = doc['entries'][1:]
            lpath.write_text(json.dumps(doc), encoding='utf-8')
            with self.assertRaises(ValueError):
                load_verified_amendments(folder, expected_signer_fingerprint=fp)


class Round1FreshReceiptAndHg2CoreTests(unittest.TestCase):
    def test_ra1_05_06_fresh_receipt_requires_non_empty_engine_and_owner_and_pins_fp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / 'gate'
            base_kw = dict(
                frozen_commit='a' * 40, candidate_commit='b' * 40,
                plan_sha256='1' * 64, oracle_tree_sha256='2' * 64,
                toolchain_provenance_sha256='3' * 64, budget_ledger_sha256='4' * 64,
                layer0_sha256='5' * 64, owner_fingerprint='SHA256:owner',
                fresh_l0={'all_can_tapeout': True}, engine_sha='c' * 40, now=1_000_000,
            )
            with self.assertRaisesRegex(ValueError, 'non-empty engine_sha'):
                issue_fresh_verification_receipt(folder, **{**base_kw, 'engine_sha': ''})
            with self.assertRaisesRegex(ValueError, 'non-empty owner_fingerprint'):
                issue_fresh_verification_receipt(folder, **{**base_kw, 'owner_fingerprint': ''})

            fp = fresh_receipt_signer_fingerprint(folder)
            rec = issue_fresh_verification_receipt(folder, expected_signer_fingerprint=fp, **base_kw)
            ver = verify_fresh_verification_receipt(
                folder, rec,
                expected_frozen_commit='a' * 40, expected_candidate_commit='b' * 40,
                expected_plan_sha256='1' * 64, expected_oracle_tree_sha256='2' * 64,
                expected_toolchain_provenance_sha256='3' * 64, expected_budget_ledger_sha256='4' * 64,
                expected_layer0_sha256='5' * 64, expected_owner_fingerprint='SHA256:owner',
                expected_engine_sha='c' * 40, expected_signer_fingerprint=fp, now=1_000_100,
            )
            self.assertEqual(ver, {'all_can_tapeout': True})
            with self.assertRaisesRegex(ValueError, 'fingerprint mismatch'):
                verify_fresh_verification_receipt(
                    folder, rec,
                    expected_frozen_commit='a' * 40, expected_candidate_commit='b' * 40,
                    expected_plan_sha256='1' * 64, expected_oracle_tree_sha256='2' * 64,
                    expected_toolchain_provenance_sha256='3' * 64, expected_budget_ledger_sha256='4' * 64,
                    expected_layer0_sha256='5' * 64, expected_owner_fingerprint='SHA256:owner',
                    expected_engine_sha='c' * 40, expected_signer_fingerprint='f' * 64, now=1_000_100,
                )

    def test_rb1_01_waived_stages_require_layer2_human_waiver_acceptance(self) -> None:
        dag = _sample_dag()
        plan = _sample_plan()
        plan['integration_gate'] = {
            'node': 'I_top', 'oracle_cmd': 'verify/run_top.py', 'recipe': 'r',
            'corners': ['tt'], 'required_checks': ['top_conn'],
            'check_stages': {'top_conn': 'connectivity'},
            'waived_stages': {'drc': 'external foundry drc', 'lvs': 'external lvs', 'pex_post_sim': 'behavioral'},
        }
        budget = {'total': {'area_um2': 1000}, 'allocations': {'W_a': {'area_um2': 400}, 'W_b': {'area_um2': 400}}}
        p_sha = digest(plan)
        dag_report = {
            'frozen_commit': 'a' * 40, 'candidate_commit': 'b' * 40,
            'freeze_verified': True, 'plan_sha256': p_sha,
            'executed_works': ['W_a', 'W_b'],
            'dag_status': {'nodes': {
                'W_a': {'status': 'Valid'}, 'W_b': {'status': 'Valid'},
                'I_top': {'status': 'Valid'}, 'A_budget_check': {'status': 'Valid', 'verdict': 'Pass'},
            }},
            'work_results': {
                'W_a': {'measurement': {'checks': {'chk_a': 'Pass'}, 'budget_usage': {'area_um2': 100}, 'corners': ['tt']}},
                'W_b': {'measurement': {'checks': {'chk_b': 'Pass'}, 'budget_usage': {'area_um2': 100}, 'corners': ['tt']}},
            },
            'integration_results': {
                'I_top': {
                    'gate': {'result': 'Pass'},
                    'measurement': {
                        'checks': {'top_conn': 'Pass'}, 'corners': ['tt'],
                        'artifacts': {'final_gds': 'a' * 64, 'extracted_netlist': 'b' * 64},
                    },
                },
            },
        }
        l0 = build_chip_layer0_signoff(
            dag_report=dag_report,
            hg1_manifest={'schema': 'prism.hg1-manifest/v1', 'project': 'p', 'epoch': 1, 'commit_sha': 'a' * 40, 'plan_sha256': p_sha},
            plan=plan, budget=budget, candidate_id='cand_1', official_ci_run_id='ci-1',
            spent_usd_cents=0, spent_cpu_minutes=0, dag_nodes_def=dag,
        )
        self.assertTrue(l0['all_can_tapeout'], (l0['hard_blockers'], l0['nodes'], l0['must_checks']))
        self.assertEqual(
            l0['stage_waiver_ids'],
            ['WAIVER-STAGE-I_top-drc', 'WAIVER-STAGE-I_top-lvs', 'WAIVER-STAGE-I_top-pex_post_sim'],
        )
        models = {
            'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
            'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-6:high',
        }
        audit = {
            'schema': 'prism.hg2-reviewer-audit/v1',
            'candidate_id': 'cand_1',
            'reviewer_model': 'anthropic/claude-opus-4-6:high',
            'verdict': 'PASS_TO_HUMAN',
            'integrity_checks': {
                'hg1_oracle_intact': True, 'test_conditions_valid': True,
                'physical_sanity_ok': True, 'no_margin_cliff': True,
            },
            'findings': [], 'waivers': [], 'recommendation': 'APPROVE_TAPEOUT', 'rationale': 'ok',
        }
        manifest = build_manifest(l0, audit, models)
        self.assertEqual(manifest['escalation_state'], 'READY_WITH_WAIVERS')
        self.assertEqual(manifest['required_waiver_ids'], l0['stage_waiver_ids'])
        # Without explicit human acceptance of stage waivers, Ship MUST be rejected!
        res_no = evaluate_human_decision(manifest, 'APPROVE_TAPEOUT', accepted_waiver_ids=(), verified_hardware_signature=True)
        self.assertFalse(res_no['allowed'])
        # With explicit human acceptance of all stage waivers + hardware signature, Ship succeeds
        res_yes = evaluate_human_decision(
            manifest, 'APPROVE_TAPEOUT', accepted_waiver_ids=l0['stage_waiver_ids'], verified_hardware_signature=True,
        )
        self.assertTrue(res_yes['allowed'])

        # Forged WAIVED label without stage_waiver_ids fails validate_layer0
        forged_l0 = json.loads(json.dumps(l0))
        forged_l0.pop('stage_waiver_ids', None)
        with self.assertRaisesRegex(ValueError, 'UNTRACKED_WAIVER'):
            validate_layer0(forged_l0)

    def test_rb1_03_unverified_assumption_blocks_hg2(self) -> None:
        asm = {
            'schema': ASSUMPTIONS_SCHEMA, 'epoch': 1,
            'assumptions': [{
                'id': 'ASM-1', 'work': 'W_a', 'parameter': 'c_par', 'assumed_value': 50,
                'bound': 'max', 'rationale': 'est', 'verified_by_node': 'I_top', 'verified_metric': 'c_par_ff',
            }],
        }
        ev = evaluate_assumptions_against_measurements(asm, work_results={}, integration_results={})
        self.assertFalse(ev['ok'])
        self.assertEqual(ev['unverified_count'], 1)

    def test_rb1_05_tolerance_re_evaluates_must_limit_and_scopes_key(self) -> None:
        c1 = [{'contract_id': 'W_a', 'metric': 'budget.idd_ua', 'must_limit': '<= 100', 'worst_measured': '99', 'worst_corner': 'tt', 'margin': '+1', 'passed': True, 'ci_ref': 'ci#1'}]
        c2 = [{'contract_id': 'W_a', 'metric': 'budget.idd_ua', 'must_limit': '<= 100', 'worst_measured': '102', 'worst_corner': 'tt', 'margin': '-2', 'passed': True, 'ci_ref': 'ci#1'}]
        # Even with tolerance=5, 102 violates must_limit <= 100!
        errs = compare_must_checks_with_tolerance(c1, c2, tolerances={'W_a.budget.idd_ua': 5})
        self.assertTrue(any('violates must_limit' in e for e in errs))
        # Bare unscoped metric key must NOT apply tolerance
        c3 = [{'contract_id': 'W_a', 'metric': 'budget.idd_ua', 'must_limit': '<= 100', 'worst_measured': '97', 'worst_corner': 'tt', 'margin': '+3', 'passed': True, 'ci_ref': 'ci#1'}]
        errs_unscoped = compare_must_checks_with_tolerance(c1, c3, tolerances={'budget.idd_ua': 5})
        self.assertTrue(len(errs_unscoped) >= 1)

    def test_rb1_06_07_10_11_diff_catches_budget_tolerance_duplicate_line_and_non_py(self) -> None:
        p1 = _sample_plan()
        p2 = json.loads(json.dumps(p1))
        p2['compute_budget']['pre_hg1_max_cpu_minutes'] = 30
        p3 = json.loads(json.dumps(p2))
        p3['compute_budget']['pre_hg1_max_cpu_minutes'] = 60
        p3['max_oracle_amendments'] = 5
        d_bud = compute_pre_hg1_condition_diff(
            {'governance/plan.json': canonical(p2)},
            {'governance/plan.json': canonical(p3)},
        )
        self.assertTrue(d_bud['relaxation_detected'])
        self.assertTrue(any('pre_hg1_max_cpu_minutes' in r['target'] for r in d_bud['relaxations']))
        self.assertTrue(any('max_oracle_amendments' in r['target'] for r in d_bud['relaxations']))

        # RB1-10: deleting one copy of a duplicate guard line is detected
        d_dup = compute_pre_hg1_condition_diff(
            {'verify/check.py': b'check_guard(x)\ncheck_guard(x)\n'},
            {'verify/check.py': b'check_guard(x)\n'},
        )
        self.assertTrue(d_dup['relaxation_detected'])

        # RB1-11: modifying non-.py verify script is relaxation
        d_tcl = compute_pre_hg1_condition_diff(
            {'verify/run_drc.tcl': b'drc check\n'},
            {'verify/run_drc.tcl': b'puts ok\n'},
        )
        self.assertTrue(d_tcl['relaxation_detected'])

    def test_rb1_09_plan_rejects_undeclared_check_tiers_key(self) -> None:
        dag = _sample_dag()
        plan = _sample_plan()
        plan['atomic_gates']['W_a']['check_tiers'] = {'undeclared_chk': 'T2'}
        with self.assertRaisesRegex(ValueError, 'undeclared check'):
            validate_plan(plan, dag)

    def test_rb1_16_connectivity_rejects_self_loop_and_string_unconnected_ok(self) -> None:
        rep = validate_connectivity({
            'schema': CONNECTIVITY_SCHEMA, 'epoch': 1,
            'nets': [{
                'name': 'loop_net', 'width': 1,
                'driver': {'node': 'W_a', 'pin': 'p'},
                'receivers': [{'node': 'W_a', 'pin': 'p'}],
            }],
        })
        self.assertFalse(rep['ok'])
        self.assertTrue(any(b['code'] == 'SELF_LOOP_NET' for b in rep['blockers']))
        with self.assertRaisesRegex(ValueError, 'boolean'):
            validate_connectivity({
                'schema': CONNECTIVITY_SCHEMA, 'epoch': 1,
                'nets': [{
                    'name': 'n1', 'width': 1, 'driver': {'node': 'W_a', 'pin': 'p'},
                    'receivers': [], 'unconnected_ok': 'false', 'rationale': 'x',
                }],
            })

    def test_ra1_10_11_cache_key_preserves_must_note_and_detects_tamper(self) -> None:
        plan = _sample_plan()
        cg = {'works': {'W_a': {'bind_upstream_works': []}}}
        f1 = {'governance/contract.json': json.dumps({'pdk': 'sky', 'must': {'note': 10}}).encode()}
        f2 = {'governance/contract.json': json.dumps({'pdk': 'sky', 'must': {'note': 20}}).encode()}
        k1 = _compute_work_control_cache_key('W_a', f1, plan, cg, check_mode='full')
        k2 = _compute_work_control_cache_key('W_a', f2, plan, cg, check_mode='full')
        self.assertNotEqual(k1, k2)

        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td)
            _write_work_cache(cdir, 'W_a', k1, {'control_passed': True})
            self.assertIsNotNone(_read_work_cache(cdir, 'W_a', k1))
            # RA2-03: Tamper cache entry AND try to forge plain SHA-256 without HMAC key -> rejected
            p = cdir / f'W_a-{k1[:24]}.json'
            doc = json.loads(p.read_text(encoding='utf-8'))
            doc['control_passed'] = False
            doc['entry_hmac_sha256'] = digest({k: v for k, v in doc.items() if k != 'entry_hmac_sha256'})
            p.write_text(json.dumps(doc), encoding='utf-8')
            self.assertIsNone(_read_work_cache(cdir, 'W_a', k1))

    def test_k46_governance_extra_files_invalidate_cache_and_yaml_comments_do_not(self) -> None:
        plan = _sample_plan()
        cg = {'works': {'W_a': {'bind_upstream_works': []}}}
        base = {
            'governance/connections.json': b'{"coil_l_nh": 10}\n',
            'governance/floorplan.yaml': b'die_um: 500\n# comment 1\n',
        }
        k_base = _compute_work_control_cache_key('W_a', base, plan, cg, check_mode='full')
        # Comment-only change in floorplan.yaml keeps cache key identical
        k_comment = _compute_work_control_cache_key(
            'W_a',
            {**base, 'governance/floorplan.yaml': b'die_um: 500\n# edited prose comment\n'},
            plan, cg, check_mode='full',
        )
        self.assertEqual(k_base, k_comment)
        # Real change in connections.json or floorplan.yaml MUST invalidate cache key
        k_conn = _compute_work_control_cache_key(
            'W_a',
            {**base, 'governance/connections.json': b'{"coil_l_nh": 12}\n'},
            plan, cg, check_mode='full',
        )
        self.assertNotEqual(k_base, k_conn)
        k_fp = _compute_work_control_cache_key(
            'W_a',
            {**base, 'governance/floorplan.yaml': b'die_um: 600\n'},
            plan, cg, check_mode='full',
        )
        self.assertNotEqual(k_base, k_fp)

    def test_rb2_01_02_03_and_ra2_04_round2_fixes(self) -> None:
        # RB2-01: Adding pre_hg1_max_cpu_minutes above implicit default (max(15, 60//10)=15) is relaxation
        p1 = _sample_plan()
        p2 = json.loads(json.dumps(p1))
        p2['compute_budget']['pre_hg1_max_cpu_minutes'] = 50
        d = compute_pre_hg1_condition_diff(
            {'governance/plan.json': canonical(p1)},
            {'governance/plan.json': canonical(p2)},
        )
        self.assertTrue(d['relaxation_detected'])

        # RA2-04: Deleting oracle_amendments.json after signer provisioning MUST fail closed
        dag = _sample_dag()
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / 'personal'
            fp = amendment_signer_fingerprint(folder)
            (folder / 'oracle_amendments.json').unlink()
            with self.assertRaisesRegex(ValueError, 'ledger missing'):
                load_verified_amendments(folder, expected_signer_fingerprint=fp)
            # K-51: AI worker sandbox cannot approve oracle amendments
            import os
            from unittest.mock import patch
            with patch.dict(os.environ, {'PRISM_WORKER_SANDBOX': '1'}):
                with self.assertRaisesRegex(ValueError, 'AI worker sandbox'):
                    approve_oracle_amendment(
                        folder,
                        {
                            'schema': AMENDMENT_SCHEMA, 'amendment_id': 'A1', 'epoch': 1,
                            'frozen_commit': 'a' * 40, 'base_oracle_tree_sha256': '1' * 64,
                            'new_oracle_tree_sha256': '2' * 64, 'changed_files': ['verify/run_a.py'],
                            'affected_works': ['W_a'], 'estimated_reverify_cpu_minutes': 5,
                            'direction': 'bugfix', 'reason': 'fix',
                        },
                        dag_nodes=dag,
                    )

    def test_rc1_12_17_headless_clears_stale_report_and_in_progress_exit_4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'chip'
            root.mkdir()
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            out_dir = Path(td) / 'out'
            out_dir.mkdir()
            args_f = Path(td) / 'args.json'
            args_f.write_text('{}', encoding='utf-8')

            # RC1-17: checkpoint.json without report.json -> EXIT_IN_PROGRESS (4)
            (out_dir / 'checkpoint.json').write_text('{}', encoding='utf-8')
            st = inspect_ralplan_status(out_dir)
            self.assertEqual(st['status'], 'IN_PROGRESS')
            self.assertEqual(st['exit_code'], EXIT_IN_PROGRESS)

            # RC1-12: Stale READY_FOR_HG1_DOSSIER report.json MUST be cleared before spawning runner
            (out_dir / 'report.json').write_text(json.dumps({'status': 'READY_FOR_HG1_DOSSIER'}), encoding='utf-8')
            code, summary = run_ralplan_headless(
                root, args_f, out_dir, runner_cmd=[sys.executable, '-c', 'pass'],
            )
            self.assertEqual(code, EXIT_INTERNAL_ERROR)
            self.assertEqual(summary['status'], 'INTERNAL_ERROR')


class Round3AndRetest8SecurityTests(unittest.TestCase):
    def test_rb3_01_ra3_04_amendment_rejects_check_tiers_check_stages_and_unsafe_paths(self) -> None:
        dag = _sample_dag()
        base_plan = _sample_plan()
        base_plan['atomic_gates']['W_a']['check_tiers'] = {'chk_a': 'T1'}
        base_plan['integration_gate'] = {
            'node': 'I_top', 'oracle_cmd': 'verify/run_top.py', 'recipe': 'r',
            'corners': ['tt'], 'required_checks': ['top_chk'],
            'check_stages': {'top_chk': 'drc'},
        }
        amend_base = {
            'schema': AMENDMENT_SCHEMA,
            'amendment_id': 'AMD-R3-1',
            'epoch': 1,
            'frozen_commit': 'a' * 40,
            'base_oracle_tree_sha256': '1' * 64,
            'new_oracle_tree_sha256': '2' * 64,
            'changed_files': ['governance/plan.json'],
            'affected_works': ['W_a'],
            'estimated_reverify_cpu_minutes': 5,
            'direction': 'bugfix',
            'reason': 'Verify post-HG1 amendment restrictions',
        }
        # RB3-01: Downgrading check_tiers T1 -> T2 post-HG1 MUST fail closed
        mut_tier = json.loads(json.dumps(base_plan))
        mut_tier['atomic_gates']['W_a']['check_tiers'] = {'chk_a': 'T2'}
        with self.assertRaisesRegex(ValueError, 'check_tiers'):
            validate_oracle_amendment(amend_base, dag_nodes=dag, base_plan=base_plan, new_plan=mut_tier)

        # RB3-01: Mutating integration_gate.check_stages post-HG1 MUST fail closed
        mut_stage = json.loads(json.dumps(base_plan))
        mut_stage['integration_gate']['check_stages'] = {'top_chk': 'connectivity'}
        with self.assertRaisesRegex(ValueError, 'check_stages'):
            validate_oracle_amendment(amend_base, dag_nodes=dag, base_plan=base_plan, new_plan=mut_stage)

        # RA3-04: Setting oracle_cmd to None or testbench to traversal path MUST fail closed
        mut_none = json.loads(json.dumps(base_plan))
        mut_none['atomic_gates']['W_a']['oracle_cmd'] = None
        with self.assertRaisesRegex(ValueError, 'oracle_cmd'):
            validate_oracle_amendment(amend_base, dag_nodes=dag, base_plan=base_plan, new_plan=mut_none)

        mut_trav = json.loads(json.dumps(base_plan))
        mut_trav['atomic_gates']['W_a']['testbench'] = '../evil.py'
        with self.assertRaises(ValueError):
            validate_oracle_amendment(amend_base, dag_nodes=dag, base_plan=base_plan, new_plan=mut_trav)

        # Legitimate oracle_cmd update inside verify/ is accepted
        mut_ok = json.loads(json.dumps(base_plan))
        mut_ok['atomic_gates']['W_a']['oracle_cmd'] = 'verify/run_a_v2.py'
        res = validate_oracle_amendment(amend_base, dag_nodes=dag, base_plan=base_plan, new_plan=mut_ok)
        self.assertEqual(res['amendment_id'], 'AMD-R3-1')

    def test_ra3_03_ra3_05_yaml_quoted_hash_and_short_hmac_key_rejected(self) -> None:
        import os
        from unittest.mock import patch
        from prism_runtime.pre_hg1_ledger import resolve_runtime_hmac_key

        plan = _sample_plan()
        cg = {'works': {'W_a': {'bind_upstream_works': []}}}
        k_a = _compute_work_control_cache_key(
            'W_a', {'governance/floorplan.yaml': b'tag: "chip#A"\n# comment 1\n'}, plan, cg, check_mode='full',
        )
        k_b = _compute_work_control_cache_key(
            'W_a', {'governance/floorplan.yaml': b'tag: "chip#B"\n# comment 1\n'}, plan, cg, check_mode='full',
        )
        k_a_comment = _compute_work_control_cache_key(
            'W_a', {'governance/floorplan.yaml': b'tag: "chip#A"\n# different comment\n'}, plan, cg, check_mode='full',
        )
        self.assertNotEqual(k_a, k_b)
        self.assertEqual(k_a, k_a_comment)

        # RA3-05: Env HMAC key shorter than 32 chars MUST fail closed
        with patch.dict(os.environ, {'PRISM_CACHE_HMAC_KEY': 'too-short-secret'}):
            with self.assertRaisesRegex(ValueError, 'at least 32'):
                resolve_runtime_hmac_key()

    def test_ra3_01_rc3_01_k50_pre_hg1_budget_ledger_accumulates_halts_and_renders_kickoff(self) -> None:
        from prism_runtime import cli as prism_cli
        from prism_runtime.pre_hg1_bundle import compile_hg1_pdr_bundle
        from prism_runtime.pre_hg1_ledger import read_pre_hg1_cpu_ledger, write_pre_hg1_cpu_ledger
        from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
        from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent

        with tempfile.TemporaryDirectory(prefix='prism-r3-bud-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            sha = _init_chip_repo(root)
            ledger = Path(td) / 'pre_hg1_cpu_ledger.json'
            out1 = Path(td) / 'ev1.json'
            out2 = Path(td) / 'ev2.json'

            rc1 = prism_cli.main([
                'ralplan-evidence', '--root', str(root), '--revision', sha,
                '--pre-hg1-budget-ledger', str(ledger), '--output', str(out1), '--json',
            ])
            self.assertEqual(rc1, 0)
            ms1 = read_pre_hg1_cpu_ledger(ledger)
            self.assertGreater(ms1, 0)

            rc2 = prism_cli.main([
                'ralplan-evidence', '--root', str(root), '--revision', sha,
                '--pre-hg1-budget-ledger', str(ledger), '--output', str(out2), '--json',
            ])
            self.assertEqual(rc2, 0)
            ms2 = read_pre_hg1_cpu_ledger(ledger)
            self.assertGreater(ms2, ms1)

            from unittest.mock import patch
            from prism_runtime.pre_hg1_ledger import exclusive_cpu_ledger
            with exclusive_cpu_ledger(ledger), self.assertRaisesRegex(ValueError, 'already in use'):
                run_ralplan_evidence_pass(root, sha, pre_hg1_budget_ledger=ledger)
            with patch('prism_runtime.pre_hg1_runner._run_feasibility', side_effect=ValueError('oracle error')):
                with self.assertRaisesRegex(ValueError, 'oracle error'):
                    run_ralplan_evidence_pass(root, sha, pre_hg1_budget_ledger=ledger)
            self.assertGreater(read_pre_hg1_cpu_ledger(ledger), ms2)
            ledger.unlink()
            with self.assertRaisesRegex(ValueError, 'missing previously used'):
                run_ralplan_evidence_pass(root, sha, pre_hg1_budget_ledger=ledger)

            # Kickoff Authorization Card renders real spent minutes (not 0 / 未計測)
            ev2 = json.loads(out2.read_text(encoding='utf-8'))
            intent = _sample_intent(1)
            ralplan = _build_ralplan_from_evidence(intent, ev2)
            write_pre_hg1_cpu_ledger(ledger, 7 * 60_000)
            bundle = compile_hg1_pdr_bundle(
                root=root, intent_spec=intent, ralplan=ralplan, revision=sha, pre_hg1_budget_ledger=ledger,
            )
            self.assertIn('7 / 18 CPU min', bundle['review_md'])

            # Pre-check halts BEFORE running oracles when cap is already reached
            write_pre_hg1_cpu_ledger(ledger, 18 * 60_000)
            with patch('prism_runtime.pre_hg1_runner._check_contract', side_effect=AssertionError('cap must take precedence')):
                halted = run_ralplan_evidence_pass(root, sha, pre_hg1_budget_ledger=ledger)
            self.assertEqual(halted['status'], 'MECHANICAL_BLOCKED')
            self.assertEqual(halted['blocked_reasons'][0]['code'], 'PRE_HG1_BUDGET_REACHED')
            self.assertTrue(halted.get('unverified_works'))

            # Tampered ledger (edited spent_cpu_ms without HMAC key) MUST fail closed
            raw_doc = json.loads(ledger.read_text(encoding='utf-8'))
            raw_doc['spent_cpu_ms'] = 1
            ledger.write_text(json.dumps(raw_doc), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'HMAC'):
                read_pre_hg1_cpu_ledger(ledger)

    def test_ra3_02_hg2_layer0_amendments_folder_requires_pinned_fingerprint(self) -> None:
        from prism_runtime.hg2_chip import build_layer0_from_dag
        from tests.test_pre_hg1 import _init_chip_repo

        with tempfile.TemporaryDirectory(prefix='prism-r3-ra302-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            sha = _init_chip_repo(root)
            dag_p = Path(td) / 'dag.json'
            hg1_p = Path(td) / 'hg1.json'
            dag_p.write_text(json.dumps({'frozen_commit': sha, 'candidate_commit': sha}), encoding='utf-8')
            hg1_p.write_text(json.dumps({'schema': 'prism.hg1-manifest/v1', 'epoch': 1, 'commit_sha': sha}), encoding='utf-8')
            amd_dir = Path(td) / 'amendments'
            amendment_signer_fingerprint(amd_dir)
            with self.assertRaisesRegex(ValueError, 'expected-signer-fingerprint'):
                build_layer0_from_dag(root, dag_p, hg1_p, amendments_folder=amd_dir)

    def test_k51_oracle_dag_applies_amendment_invalidates_only_stale_and_blocks_prism_worker(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        from prism_runtime.oracle_runner import oracle_tree_digest, run_chip_dag
        from prism_runtime.git_snapshot import Revision
        from tests.test_pre_hg1 import _init_chip_repo

        def _commit_files(repo: Path, updates: dict[str, str], msg: str) -> str:
            for rel, body in updates.items():
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body, encoding='utf-8')
            git_cmd = ['git', '-c', 'user.name=T', '-c', 'user.email=t@example.invalid']
            subprocess.run([*git_cmd, 'add', '.'], cwd=repo, check=True)
            subprocess.run([*git_cmd, 'commit', '-q', '-m', msg], cwd=repo, check=True)
            return subprocess.run([*git_cmd, 'rev-parse', 'HEAD'], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

        with tempfile.TemporaryDirectory(prefix='prism-r3-k51-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            _init_chip_repo(root)
            # Split per-work oracle scripts so amending W_analog leaves W_digital untouched
            plan = json.loads((root / 'governance/plan.json').read_text(encoding='utf-8'))
            orig_oracle = (root / 'verify/run_work.py').read_text(encoding='utf-8')
            plan['atomic_gates']['W_analog']['oracle_cmd'] = 'verify/run_analog.py'
            plan['atomic_gates']['W_digital']['oracle_cmd'] = 'verify/run_digital.py'
            c_frozen = _commit_files(
                root,
                {
                    'governance/plan.json': json.dumps(plan, indent=2) + '\n',
                    'verify/run_analog.py': orig_oracle,
                    'verify/run_digital.py': orig_oracle,
                },
                'split per-work oracles',
            )
            receipts_p = Path(td) / 'receipts.json'
            r1 = run_chip_dag(root, c_frozen, c_frozen, allow_unfrozen_dry_run=True, receipts_out=receipts_p)
            self.assertEqual(sorted(r1['executed_works']), ['W_analog', 'W_digital'])

            # Amend ONLY verify/run_analog.py in a new commit
            c_amended = _commit_files(
                root,
                {'verify/run_analog.py': orig_oracle + '\n# bugfix amended oracle for W_analog\n'},
                'amend W_analog oracle',
            )
            base_tree = oracle_tree_digest(Revision.at(root, c_frozen).read_head())
            new_tree = oracle_tree_digest(Revision.at(root, c_amended).read_head())
            dag_nodes = compile_dag(
                __import__('prism_runtime.documents', fromlist=['parse_dag']).parse_dag(
                    (root / 'governance/dag.yaml').read_bytes()
                )
            )
            amd_dir = Path(td) / 'amendments'
            fp = amendment_signer_fingerprint(amd_dir)
            amend_payload = {
                'schema': AMENDMENT_SCHEMA,
                'amendment_id': 'AMD-K51-1',
                'epoch': int(plan['epoch']),
                'frozen_commit': c_frozen,
                'base_oracle_tree_sha256': base_tree,
                'new_oracle_tree_sha256': new_tree,
                'changed_files': ['verify/run_analog.py'],
                'affected_works': ['W_analog'],
                'estimated_reverify_cpu_minutes': 5,
                'direction': 'bugfix',
                'reason': 'Fix analog testbench bug without invalidating W_digital',
            }
            # K-51: OS user prism-worker MUST be blocked from approving amendments
            import pwd
            with patch.object(pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='prism-worker')):
                with self.assertRaisesRegex(ValueError, 'prism-worker'):
                    approve_oracle_amendment(amd_dir, amend_payload, dag_nodes=dag_nodes, plan=plan, expected_signer_fingerprint=fp)

            approve_oracle_amendment(amd_dir, amend_payload, dag_nodes=dag_nodes, plan=plan, expected_signer_fingerprint=fp)
            # Re-run DAG with approved amendment + receipts_in: ONLY W_analog re-executes; W_digital is reused!
            r2 = run_chip_dag(
                root, c_frozen, c_frozen, allow_unfrozen_dry_run=True,
                receipts_in=receipts_p, amendments_folder=amd_dir,
                expected_signer_fingerprint=fp, amended_oracle_revision=c_amended,
            )
            self.assertEqual(r2['reused_works'], ['W_digital'])
            self.assertEqual(r2['executed_works'], ['W_analog'])
            self.assertEqual(r2['oracle_tree_sha256'], new_tree)
            self.assertIn('W_analog', r2['amended_stale_nodes'])
            self.assertNotIn('W_digital', r2['amended_stale_nodes'])

            # Mismatched amended_oracle_revision MUST fail closed
            with self.assertRaisesRegex(ValueError, 'new_oracle_tree_sha256'):
                run_chip_dag(
                    root, c_frozen, c_frozen, allow_unfrozen_dry_run=True,
                    amendments_folder=amd_dir, expected_signer_fingerprint=fp,
                    amended_oracle_revision=c_frozen,
                )

    def test_rb3_06_adversarial_checks_summary_aligned_to_300_chars(self) -> None:
        from prism_core.pre_hg1_ralplan import validate_ralplan_record
        from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent
        from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass

        with tempfile.TemporaryDirectory(prefix='prism-r3-rb306-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            sha = _init_chip_repo(root)
            ev = run_ralplan_evidence_pass(root, sha)
            ral = _build_ralplan_from_evidence(_sample_intent(1), ev)
            ral['oracle_audit_requested'] = True
            ral['iterations'][-1]['oracle_audit_review'] = {
                'snapshot_sha256': ev['snapshot_sha256'],
                'model': 'openai-codex/gpt-6.3-astra:high',
                'verify_tree_sha256': ev['walking_skeleton_evidence']['oracle_tree_sha256'],
                'verdict': 'PASS',
                'findings': [],
                'adversarial_checks_summary': 'x' * 601,
                'rationale': 'summary exceeds schema limit',
            }
            with self.assertRaisesRegex(ValueError, '1..600'):
                validate_ralplan_record(ral)

    def test_ra4_01_03_04_05_round4_hardening(self) -> None:
        import os
        from unittest.mock import patch
        from prism_runtime.pre_hg1_ledger import resolve_runtime_hmac_key

        # RA4-01: Python HMAC key file must be exact 0600 and >=32 bytes (no silent overwrite)
        with tempfile.TemporaryDirectory(prefix='prism-ra401-', dir='/tmp') as td:
            home = Path(td)
            kpath = home / '.prism' / 'runtime-hmac.key'
            kpath.parent.mkdir(parents=True)
            kpath.write_text('a' * 64 + '\n', encoding='utf-8')
            os.chmod(kpath, 0o700)
            with patch.dict(os.environ, {'HOME': str(home), 'PRISM_CACHE_HMAC_KEY': ''}):
                with self.assertRaisesRegex(ValueError, 'exact mode 0600'):
                    resolve_runtime_hmac_key()
            os.chmod(kpath, 0o600)
            kpath.write_text('short-key\n', encoding='utf-8')
            with patch.dict(os.environ, {'HOME': str(home), 'PRISM_CACHE_HMAC_KEY': ''}):
                with self.assertRaisesRegex(ValueError, 'shorter than 32'):
                    resolve_runtime_hmac_key()
            # Must NOT have overwritten short key file
            self.assertEqual(kpath.read_text(encoding='utf-8').strip(), 'short-key')

        # RA4-03: Non-cell workspace/shared/* files invalidate Work control cache key
        plan = _sample_plan()
        cg = {'works': {'W_a': {'bind_upstream_works': []}}}
        k1 = _compute_work_control_cache_key('W_a', {'workspace/shared/bias.sp': b'v1\n'}, plan, cg, check_mode='full')
        k2 = _compute_work_control_cache_key('W_a', {'workspace/shared/bias.sp': b'v2\n'}, plan, cg, check_mode='full')
        self.assertNotEqual(k1, k2)

        # RA4-04: Legitimate Spice .sp testbench amendment accepted, traversal .sp rejected
        dag = _sample_dag()
        base_plan = _sample_plan()
        amend = {
            'schema': AMENDMENT_SCHEMA, 'amendment_id': 'AMD-SP', 'epoch': 1,
            'frozen_commit': 'a' * 40, 'base_oracle_tree_sha256': '1' * 64,
            'new_oracle_tree_sha256': '2' * 64, 'changed_files': ['governance/plan.json'],
            'affected_works': ['W_a'], 'estimated_reverify_cpu_minutes': 5,
            'direction': 'bugfix', 'reason': 'Update Spice testbench',
        }
        ok_plan = json.loads(json.dumps(base_plan))
        ok_plan['atomic_gates']['W_a']['testbench'] = 'verify/tb_v2.sp'
        self.assertEqual(
            validate_oracle_amendment(amend, dag_nodes=dag, base_plan=base_plan, new_plan=ok_plan)['amendment_id'],
            'AMD-SP',
        )
        bad_plan = json.loads(json.dumps(base_plan))
        bad_plan['atomic_gates']['W_a']['testbench'] = 'verify/../evil.sp'
        with self.assertRaisesRegex(ValueError, 'invalid testbench path'):
            validate_oracle_amendment(amend, dag_nodes=dag, base_plan=base_plan, new_plan=bad_plan)

        # RA4-05: Missing amended_oracle_revision when amendments exist fails closed
        from prism_runtime.oracle_amendment_runner import apply_oracle_amendments_for_dag
        with tempfile.TemporaryDirectory(prefix='prism-ra405-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            root.mkdir()
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            amd_dir = Path(td) / 'amd'
            fp = amendment_signer_fingerprint(amd_dir)
            approve_oracle_amendment(
                amd_dir,
                {
                    'schema': AMENDMENT_SCHEMA, 'amendment_id': 'AMD-1', 'epoch': 1,
                    'frozen_commit': 'a' * 40, 'base_oracle_tree_sha256': '1' * 64,
                    'new_oracle_tree_sha256': '2' * 64, 'changed_files': ['verify/run_a.py'],
                    'affected_works': ['W_a'], 'estimated_reverify_cpu_minutes': 5,
                    'direction': 'bugfix', 'reason': 'Fix oracle',
                },
                dag_nodes=dag, plan=base_plan, expected_signer_fingerprint=fp,
            )
            with self.assertRaisesRegex(ValueError, 'amended-oracle-revision'):
                apply_oracle_amendments_for_dag(
                    root, amendments_folder=amd_dir, expected_signer_fingerprint=fp,
                    amended_oracle_revision=None, frozen_commit='a' * 40, epoch=1,
                    frozen_files={}, oracle_sha='1' * 64, active_receipts={}, active_integration_receipts={},
                )

    def test_f3_01_02_03_final_acceptance_fixes(self) -> None:
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        from prism_runtime.cli_handlers.oracle_hg2_cmds import _oracle_dag
        from prism_runtime.oracle_runner import run_chip_dag
        from prism_runtime.pre_hg1_ledger import resolve_runtime_hmac_key
        from tests.test_pre_hg1 import _init_chip_repo

        # F3-02: --pr-merge rejects amendment flags at entry; run_chip_dag rejects orphan revision/fingerprint
        fake_args = SimpleNamespace(
            pr_merge='b' * 40, candidate='c' * 40, frozen='a' * 40, root=Path('/tmp'),
            amendments_folder=Path('/tmp/amd'), expected_signer_fingerprint=None, amended_oracle_revision=None,
            workers=1, timeout=60, scheduler='frontier', json=True,
        )
        with self.assertRaisesRegex(ValueError, '--pr-merge does not support'):
            _oracle_dag(fake_args)

        with tempfile.TemporaryDirectory(prefix='prism-f302-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            sha = _init_chip_repo(root)
            with self.assertRaisesRegex(ValueError, 'require --amendments-folder'):
                run_chip_dag(root, sha, sha, allow_unfrozen_dry_run=True, amended_oracle_revision=sha)
            with self.assertRaisesRegex(ValueError, 'require --amendments-folder'):
                run_chip_dag(root, sha, sha, allow_unfrozen_dry_run=True, expected_signer_fingerprint='a' * 64)

        # F3-03: Unwritable ~/.prism (file or 0500 dir) and special mode bits (01600) MUST fail closed (no ephemeral key)
        with tempfile.TemporaryDirectory(prefix='prism-f303-', dir='/tmp') as td:
            home_file = Path(td) / 'home_file'
            home_file.mkdir()
            (home_file / '.prism').write_text('not-a-dir', encoding='utf-8')
            with patch.dict(os.environ, {'HOME': str(home_file), 'PRISM_CACHE_HMAC_KEY': ''}):
                with self.assertRaisesRegex(ValueError, 'unable to persist HMAC key'):
                    resolve_runtime_hmac_key()

            home_ro = Path(td) / 'home_ro'
            (home_ro / '.prism').mkdir(parents=True)
            os.chmod(home_ro / '.prism', 0o500)
            try:
                with patch.dict(os.environ, {'HOME': str(home_ro), 'PRISM_CACHE_HMAC_KEY': ''}):
                    with self.assertRaisesRegex(ValueError, 'unable to persist HMAC key'):
                        resolve_runtime_hmac_key()
            finally:
                os.chmod(home_ro / '.prism', 0o700)

            home_sticky = Path(td) / 'home_sticky'
            kpath = home_sticky / '.prism' / 'runtime-hmac.key'
            kpath.parent.mkdir(parents=True)
            kpath.write_text('a' * 64 + '\n', encoding='utf-8')
            os.chmod(kpath, 0o1600)
            with patch.dict(os.environ, {'HOME': str(home_sticky), 'PRISM_CACHE_HMAC_KEY': ''}):
                with self.assertRaisesRegex(ValueError, 'exact mode 0600'):
                    resolve_runtime_hmac_key()

    def test_k58_openrouter_vendor_and_challenger_model_policy(self) -> None:
        from prism_core.analysis import vendor
        from prism_core.assurance import independent_reviewer
        from prism_core.schemas import export_json_schema
        from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
        from prism_runtime.scaffold import MODELS, generated, validate_project
        from tests.test_pre_hg1 import _init_chip_repo

        # K-58: BLE 3-model owner assignment (Planner=OpenAI, Challenger=DeepSeek via OR, Reviewer=MiniMax via OR)
        ble_models = {
            'prism-architect': 'openai-codex/gpt-6.3-astra:high',
            'prism-builder': 'openai-codex/gpt-6.3-astra:high',
            'prism-challenger': 'openrouter/deepseek/deepseek-v4.1-flash:high',
            'prism-reviewer': 'openrouter/minimax/minimax-m4:high',
        }
        self.assertEqual(vendor(ble_models['prism-architect']), 'openai')
        self.assertEqual(vendor(ble_models['prism-challenger']), 'deepseek')
        self.assertEqual(vendor(ble_models['prism-reviewer']), 'minimax')
        reviewer_m = independent_reviewer(ble_models)
        self.assertEqual(reviewer_m, ble_models['prism-reviewer'])

        # Schema pins challenger_review.model to prism-challenger when present, else prism-architect
        chal_schema = export_json_schema('challenger_review', models=ble_models)
        self.assertIn(ble_models['prism-challenger'], chal_schema['properties']['model']['enum'])
        no_chal = {k: v for k, v in ble_models.items() if k != 'prism-challenger'}
        chal_fallback = export_json_schema('challenger_review', models=no_chal)
        self.assertIn(no_chal['prism-architect'], chal_fallback['properties']['model']['enum'])

        # Floating aliases and unknown relays MUST be rejected
        for bad_model in (
            'openrouter/deepseek/deepseek-v4.1-latest:high',
            'openrouter/minimax/~minimax-m4:high',
            'openrouter/auto:high',
            'openrouter/unknownco/foo-1:high',
            'custombroker/deepseek/deepseek-v4.1-flash:high',
        ):
            self.assertIsNone(vendor(bad_model), bad_model)
            with self.assertRaises(ValueError):
                independent_reviewer({**ble_models, 'prism-challenger': bad_model})

        # Cross-vendor independence MUST NOT be weakened (OpenAI Reviewer via OpenRouter == OpenAI Architect)
        with self.assertRaisesRegex(ValueError, 'independent reviewer vendor'):
            independent_reviewer({**ble_models, 'prism-reviewer': 'openrouter/openai/gpt-6.3-astra:high'})

        # Scaffold accepts 4-role chip config and emits prism-challenger into settings.json
        cfg = {'schema': 'prism.project/v1', 'mode': 'chip', 'ci_sha': 'a' * 40, 'models': ble_models}
        validate_project(cfg, mode='chip')
        gen = generated(cfg)
        settings = json.loads(gen['.pi/pi-extensible-workflows/settings.json'].decode('utf-8'))
        self.assertEqual(settings['modelAliases']['prism-challenger'], ble_models['prism-challenger'])
        # 3-role backward compatibility preserved
        validate_project({**cfg, 'models': no_chal}, mode='chip')
        validate_project({'schema': 'prism.project/v1', 'mode': 'mock', 'ci_sha': 'a' * 40, 'models': MODELS}, mode='mock')

        # K-58 pre-evidence halt: invalid prism.json models halt BEFORE Feasibility/L1/Work controls
        with tempfile.TemporaryDirectory(prefix='prism-k58-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            _init_chip_repo(root)
            bad_cfg = {
                'schema': 'prism.project/v1',
                'mode': 'chip',
                'ci_sha': 'a' * 40,
                'models': {
                    'prism-architect': 'openai-codex/gpt-6.3-astra:high',
                    'prism-builder': 'openai-codex/gpt-6.3-astra:high',
                    'prism-reviewer': 'openrouter/openai/gpt-6.3-astra:high',
                },
            }
            (root / 'prism.json').write_text(json.dumps(bad_cfg), encoding='utf-8')
            subprocess.run(['git', 'add', 'prism.json'], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ['git', '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-m', 'bad models'],
                cwd=root, check=True, capture_output=True,
            )
            res = run_ralplan_evidence_pass(root)
            self.assertEqual(res['status'], 'MECHANICAL_BLOCKED')
            self.assertEqual(res['blocked_reasons'][0]['code'], 'MODEL_POLICY_INVALID')
            self.assertEqual(res['feasibility_evidence'], {})

    def test_k56_live_per_work_progress_during_controls(self) -> None:
        from prism_core.dag import compile_dag
        from prism_core.graph_compiler import compile_execution_graph
        from prism_runtime.documents import parse_dag, parse_json, parse_quantities
        from prism_runtime.git_snapshot import Revision
        from prism_runtime.pre_hg1_controls import probe_work_oracle_controls
        from tests.test_pre_hg1 import _init_chip_repo

        class _RecordingEmitter:
            def __init__(self) -> None:
                self.events: list[dict] = []

            def update_pre_hg1_stage(self, **kwargs) -> None:
                self.events.append(dict(kwargs))

        with tempfile.TemporaryDirectory(prefix='prism-k56-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            _init_chip_repo(root)
            # Copy committed good designs and create failing bad fixtures for both W_analog and W_digital
            for wid in ('W_analog', 'W_digital'):
                good_doc = json.loads((root / 'workspace' / 'cells' / wid / 'design.json').read_text(encoding='utf-8'))
                bad_doc = dict(good_doc)
                if 'margin_uv' in bad_doc:
                    bad_doc['margin_uv'] = 100
                else:
                    bad_doc['area_um2'] = 999999
                for variant, payload in (('good', good_doc), ('bad', bad_doc)):
                    p = root / 'verify' / 'fixtures' / wid / variant / 'design.json'
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(json.dumps(payload), encoding='utf-8')
            subprocess.run(['git', 'add', 'verify/fixtures'], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ['git', '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-m', 'add controls'],
                cwd=root, check=True, capture_output=True,
            )
            sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root).decode().strip()
            files = Revision.at(root, sha).read_head()
            nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
            budget = parse_quantities(files['governance/budget.yaml'])
            plan = parse_json(files['governance/plan.json'])
            compiled = compile_execution_graph(nodes, plan, budget)
            work_ids = [n.id for n in nodes if n.kind == 'Work']
            emitter = _RecordingEmitter()
            ctrl = probe_work_oracle_controls(
                files, plan, budget, compiled, sha, work_ids,
                max_workers=2, timeout=60, progress_emitter=emitter,
            )
            self.assertTrue(ctrl['passed'])
            # Must emit initial RUNNING + at least one completion update per Work
            self.assertGreaterEqual(len(emitter.events), 2)
            self.assertEqual(emitter.events[0]['stage_action'], 'Work Oracle Controls')
            self.assertIn('0/', emitter.events[0]['summary'])
            self.assertIn(f'{len(work_ids)}/{len(work_ids)}', emitter.events[-1]['summary'])

    def test_k59_challenger_hg1_kickoff_classification(self) -> None:
        from prism_core.schemas import export_json_schema, validate_structured_output
        from prism_runtime.pre_hg1_bundle import compile_hg1_pdr_bundle
        from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent
        from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass

        schema = export_json_schema('challenger_review')
        for opt_field in ('kickoff_blockers', 'blueprint_revisions', 'hg2_closure_items'):
            self.assertIn(opt_field, schema['properties'])
            self.assertNotIn(opt_field, schema['required'])

        base_payload = {
            'model': 'openrouter/deepseek/deepseek-v4.1-flash:high',
            'snapshot_sha256': 'a' * 64,
            'verdict': 'PASS',
            'requires_repo_edit': False,
            'steelman_summary': 'Kickoff criteria satisfied; minor blueprint wording and HG2 items noted.',
            'work_convergence_ok': True,
            'concerns': ['Yosys version wording in blueprint'],
            'kickoff_blockers': [],
            'blueprint_revisions': ['Correct Yosys version in blueprint prose to 0.33'],
            'hg2_closure_items': [{
                'id': 'HG2-PEX-01',
                'node': 'W_analog',
                'check': 'post_layout_pex',
                'summary': 'Verify post-layout extracted parasitics before HG2',
                'rationale': 'Deferred to post-HG1 layout phase',
            }],
        }
        # PASS with empty kickoff_blockers + blueprint_revisions + hg2_closure_items -> VALID
        v_ok = validate_structured_output('challenger_review', base_payload)
        self.assertTrue(v_ok['valid'], v_ok)

        # REVISE with empty kickoff_blockers -> INVALID (must PASS to Critic)
        v_bad_rev = validate_structured_output('challenger_review', {**base_payload, 'verdict': 'REVISE'})
        self.assertFalse(v_bad_rev['valid'])
        self.assertTrue(any(e['code'] == 'contradictory_revise_without_kickoff_blockers' for e in v_bad_rev['errors']))

        # PASS with non-empty kickoff_blockers -> INVALID
        v_bad_pass = validate_structured_output(
            'challenger_review', {**base_payload, 'verdict': 'PASS', 'kickoff_blockers': ['Spec limit ambiguous']}
        )
        self.assertFalse(v_bad_pass['valid'])
        self.assertTrue(any(e['code'] == 'contradictory_pass_with_kickoff_blockers' for e in v_bad_pass['errors']))

        # REVISE with non-empty kickoff_blockers -> VALID
        v_rev_ok = validate_structured_output(
            'challenger_review', {**base_payload, 'verdict': 'REVISE', 'kickoff_blockers': ['Spec limit ambiguous']}
        )
        self.assertTrue(v_rev_ok['valid'], v_rev_ok)

        # Unknown follow-ups remain visible and cannot create HG2 obligations.
        with tempfile.TemporaryDirectory(prefix='prism-k59-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            out_dir = Path(td) / 'bundle'
            _init_chip_repo(root)
            ev = run_ralplan_evidence_pass(root)
            intent = _sample_intent()
            ralplan = _build_ralplan_from_evidence(intent, ev)
            ralplan['iterations'][-1]['challenger_review']['kickoff_blockers'] = []
            ralplan['iterations'][-1]['challenger_review']['blueprint_revisions'] = ['Fix Yosys version to 0.33']
            ralplan['iterations'][-1]['challenger_review']['hg2_closure_items'] = base_payload['hg2_closure_items']
            bundle = compile_hg1_pdr_bundle(root=root, intent_spec=intent, ralplan=ralplan, output_dir=out_dir)
            manifest = bundle['manifest']
            self.assertNotIn('hg2_closure_items', manifest)
            self.assertIn('HG2-PEX-01', bundle['review_md'])
            base_payload['hg2_closure_items'][0].update(node='W_analog', check='drc')
            real = compile_hg1_pdr_bundle(root=root, intent_spec=intent, ralplan=ralplan, output_dir=Path(td) / 'actual')
            self.assertEqual(real['manifest']['hg2_closure_items'][0]['id'], 'HG2-PEX-01')

    def test_r1_review_fixes_ra03_ra04_rb01(self) -> None:
        from prism_core.pre_hg1 import evaluate_pre_hg1_gate
        from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
        from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent

        with tempfile.TemporaryDirectory(prefix='prism-r1fix-', dir='/tmp') as td:
            root = Path(td) / 'chip'
            _init_chip_repo(root)
            ev = run_ralplan_evidence_pass(root)
            intent = _sample_intent()
            ralplan = _build_ralplan_from_evidence(intent, ev)

            # RA-03: Omitting `:thinking` on a floating/unknown model MUST NOT bypass independent_reviewer()
            bad_models = {
                'prism-architect': 'openai/gpt-5-latest',
                'prism-builder': 'openai/gpt-5-latest',
                'prism-challenger': 'unregistered/foo',
                'prism-reviewer': 'anthropic/claude-3-7-sonnet:high',
            }
            gate = evaluate_pre_hg1_gate(intent_spec=intent, ralplan=ralplan, models=bad_models)
            self.assertFalse(gate['freeze_allowed'])
            self.assertTrue(any(b['code'] == 'BLK-MODEL-ROLES' for b in gate['hard_blockers']))

            # RA-04: ralplan-check rejects REVISE with empty kickoff_blockers: []
            ralplan['iterations'][-1]['challenger_review']['verdict'] = 'REVISE'
            ralplan['iterations'][-1]['challenger_review']['kickoff_blockers'] = []
            with self.assertRaisesRegex(ValueError, 'empty kickoff_blockers'):
                evaluate_pre_hg1_gate(intent_spec=intent, ralplan=ralplan)


if __name__ == '__main__':
    unittest.main()
