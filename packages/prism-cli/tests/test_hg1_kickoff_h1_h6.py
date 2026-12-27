"""Regression and acceptance tests for HG1 Kickoff Redesign (PROPOSAL-3: H-1 through H-6)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from prism_core.canonical import digest
from prism_core.compute_budget import evaluate_pre_hg1_budget, extract_plan_budget_policy
from prism_core.dag import compile_dag
from prism_core.hg2_dossier import build_chip_layer0_signoff
from prism_core.oracle_amendment import AMENDMENT_SCHEMA, compute_amended_stale_works, validate_oracle_amendment
from prism_core.plan import validate_plan
from prism_core.schemas import validate_structured_output
from prism_runtime.hg1_review_sheet import render_kickoff_authorization_card
from prism_runtime.oracle_amendment_runner import approve_oracle_amendment, load_verified_amendments
from prism_runtime.pre_hg1_controls import _compute_work_control_cache_key, select_spot_check_work


class H5SemanticCacheAndSpotCheckTests(unittest.TestCase):
    def test_h5_prose_only_change_preserves_cache_key_and_single_work_budget_change_scopes_invalidation(self) -> None:
        plan = {
            'atomic_gates': {
                'W_osc': {'required_checks': ['osc_ok'], 'corners': ['tt'], 'budget_axes': ['area_um2'], 'note': 'old note'},
                'W_dig': {'required_checks': ['rtl_ok'], 'corners': ['tt'], 'budget_axes': ['area_um2']},
            },
        }
        compiled = {'works': {'W_osc': {'bind_upstream_works': []}, 'W_dig': {'bind_upstream_works': []}}}
        files1 = {
            'governance/budget.yaml': b'# old comment about 20 pF\ntotal:\n  area_um2: 1000\nallocations:\n  W_osc:\n    area_um2: 300\n  W_dig:\n    area_um2: 400\n',
            'governance/contract.json': json.dumps({'pdk': 'generic', 'must': {'top': {'idd_ua': 500}}}).encode(),
            'verify/run_work.py': b'print("{}")\n',
        }
        k_osc_1 = _compute_work_control_cache_key('W_osc', files1, plan, compiled, check_mode='full')
        k_dig_1 = _compute_work_control_cache_key('W_dig', files1, plan, compiled, check_mode='full')

        # 1. Changing only comments/prose in budget.yaml and gate note must NOT change cache key
        files_prose = dict(files1)
        files_prose['governance/budget.yaml'] = b'# updated description about 10 pF\ntotal:\n  area_um2: 1000\nallocations:\n  W_osc:\n    area_um2: 300\n  W_dig:\n    area_um2: 400\n'
        plan_prose = {
            'atomic_gates': {
                'W_osc': {'required_checks': ['osc_ok'], 'corners': ['tt'], 'budget_axes': ['area_um2'], 'note': 'new note'},
                'W_dig': {'required_checks': ['rtl_ok'], 'corners': ['tt'], 'budget_axes': ['area_um2']},
            },
        }
        self.assertEqual(k_osc_1, _compute_work_control_cache_key('W_osc', files_prose, plan_prose, compiled, check_mode='full'))

        # 2. Changing only W_osc allocation invalidates W_osc but preserves W_dig!
        files_osc_chg = dict(files1)
        files_osc_chg['governance/budget.yaml'] = b'total:\n  area_um2: 1000\nallocations:\n  W_osc:\n    area_um2: 350\n  W_dig:\n    area_um2: 400\n'
        self.assertNotEqual(k_osc_1, _compute_work_control_cache_key('W_osc', files_osc_chg, plan, compiled, check_mode='full'))
        self.assertEqual(k_dig_1, _compute_work_control_cache_key('W_dig', files_osc_chg, plan, compiled, check_mode='full'))

        # Deterministic spot-check selection
        self.assertIn(select_spot_check_work(['W_osc', 'W_dig'], seed='abc'), ('W_osc', 'W_dig'))


class H1PreHg1BudgetAndH4ClosureTests(unittest.TestCase):
    def test_h1_pre_hg1_budget_is_independent_and_stops_without_touching_exploration(self) -> None:
        plan = {
            'compute_budget': {
                'hard_cap_usd_cents': 1000, 'max_tokens': 100_000, 'max_cpu_minutes': 1200,
                'pre_hg1_max_cpu_minutes': 60, 'reserve_pct': 15, 'warn_pct': 70, 'stop_pct': 95,
            },
            'subagent_tasks': {'W_osc': {'max_attempts': 4}},
        }
        pol = extract_plan_budget_policy(plan)
        self.assertEqual(pol['pre_hg1_max_cpu_minutes'], 60)

        ok = evaluate_pre_hg1_budget(pol, spent_pre_hg1_cpu_ms=20 * 60_000)
        self.assertFalse(ok['budget_reached'])
        self.assertTrue(ok['exploration_untouched'])

        hit = evaluate_pre_hg1_budget(pol, spent_pre_hg1_cpu_ms=60 * 60_000)
        self.assertTrue(hit['budget_reached'])
        self.assertEqual(hit['status'], 'BUDGET_REACHED')
        self.assertTrue(hit['exploration_untouched'])
        self.assertEqual(hit['owner_options'], ['proceed_with_known_gaps', 'raise_pre_hg1_cap', 'abort'])

    def test_h4_deferred_hg2_closure_items_allow_hg1_approve_and_block_hg2_until_closed(self) -> None:
        models = {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
            'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
        }
        critic_reply = {
            'model': 'openai-codex/gpt-6.3-astra:high',
            'snapshot_sha256': 'a' * 64,
            'verdict': 'APPROVE',
            'requires_repo_edit': False,
            'p0_loopholes': [],
            'p1_findings': [],
            'hg2_closure_items': [{
                'id': 'HG2-MC-01',
                'node': 'W_osc',
                'check': 'mc_3sigma',
                'summary': 'Post-layout Monte Carlo 3-sigma check required before tapeout',
                'rationale': 'Deferred to post-HG1 exploration',
            }],
            'macro_guards_verified': True,
            'rationale': 'Ready for kickoff; MC statistics deferred to HG2 closure list.',
        }
        res = validate_structured_output('critic_review', critic_reply, models=models)
        self.assertTrue(res['valid'], res['errors'])

        # HG2 MUST block while mc_3sigma has not passed!
        frozen = 'a' * 40
        plan = {
            'epoch': 1,
            'dag': {'work_nodes': ['W_osc'], 'integration_nodes': ['I_top']},
            'atomic_gates': {'W_osc': {'required_checks': ['osc_ok'], 'budget_axes': ['area_um2']}},
            'subagent_tasks': {'W_osc': {'max_attempts': 4}},
            'integration_gate': {'node': 'I_top', 'required_checks': ['top_drc', 'top_lvs', 'top_pex'], 'corners': ['tt']},
            'compute_budget': {'hard_cap_usd_cents': 1000, 'max_cpu_minutes': 120},
        }
        dag_report = {
            'frozen_commit': frozen, 'candidate_commit': frozen, 'plan_sha256': digest(plan), 'freeze_verified': True,
            'dag_status': {'nodes': {'W_osc': {'status': 'Valid'}, 'I_top': {'status': 'Valid'}}},
            'executed_works': ['W_osc'],
            'work_results': {'W_osc': {'measurement': {'checks': {'osc_ok': 'Pass'}, 'budget_usage': {'area_um2': 100}}}},
            'integration_results': {'I_top': {'gate': {'result': 'Pass'}, 'measurement': {
                'checks': {'top_drc': 'Pass', 'top_lvs': 'Pass', 'top_pex': 'Pass'},
                'artifacts': {'final_gds': '1' * 64, 'extracted_netlist': '2' * 64},
            }}},
        }
        manifest = {
            'schema': 'prism.hg1-manifest/v1', 'project': 'h4', 'epoch': 1, 'commit_sha': frozen,
            'hg2_closure_items': critic_reply['hg2_closure_items'],
        }
        l0 = build_chip_layer0_signoff(
            dag_report=dag_report, hg1_manifest=manifest, plan=plan,
            budget={'allocations': {'W_osc': {'area_um2': 500}}},
            candidate_id='cand_1', official_ci_run_id='ci-h4',
            spent_usd_cents=0, spent_cpu_minutes=0,
        )
        self.assertFalse(l0['all_can_tapeout'])
        self.assertTrue(any('unclosed_hg2_closure_item:HG2-MC-01:W_osc.mc_3sigma' in b for b in l0['hard_blockers']))


class H3OracleAmendmentAndH2CalibrationAndH6ScreenTests(unittest.TestCase):
    def test_h3_amendment_stales_only_affected_and_downstream_and_enforces_cap_and_scope(self) -> None:
        dag = compile_dag({
            'schema': 'prism.dag/v1',
            'nodes': [
                {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['ok']},
                {'id': 'W_osc', 'kind': 'Work', 'level': 'L2', 'write_scope': ['workspace/cells/W_osc/dut.sp'], 'ports': ['clk']},
                {'id': 'W_pa', 'kind': 'Work', 'level': 'L2', 'write_scope': ['workspace/cells/W_pa/dut.sp'], 'ports': ['rf']},
                {'id': 'W_indep', 'kind': 'Work', 'level': 'L2', 'write_scope': ['workspace/cells/W_indep/dut.sp'], 'ports': ['bias']},
                {'id': 'I_top', 'kind': 'Integration', 'ports': ['top']},
            ],
            'edges': [
                {'from': 'G1_walking_skeleton', 'to': 'W_osc', 'kind': 'unlock', 'requires': 'Frozen'},
                {'from': 'G1_walking_skeleton', 'to': 'W_pa', 'kind': 'unlock', 'requires': 'Frozen'},
                {'from': 'G1_walking_skeleton', 'to': 'W_indep', 'kind': 'unlock', 'requires': 'Frozen'},
                {'from': 'W_osc', 'to': 'W_pa', 'kind': 'bind', 'port': 'clk'},
                {'from': 'W_pa', 'to': 'I_top', 'kind': 'bind', 'port': 'rf'},
                {'from': 'W_indep', 'to': 'I_top', 'kind': 'bind', 'port': 'bias'},
            ],
        })
        stale = compute_amended_stale_works(dag, ['W_osc'])
        self.assertEqual(stale, ['I_top', 'W_osc', 'W_pa'])
        self.assertNotIn('W_indep', stale)

        base_amend = {
            'schema': AMENDMENT_SCHEMA,
            'amendment_id': 'AMD-1',
            'epoch': 1,
            'frozen_commit': 'a' * 40,
            'base_oracle_tree_sha256': '1' * 64,
            'new_oracle_tree_sha256': '2' * 64,
            'changed_files': ['verify/run_osc.py'],
            'affected_works': ['W_osc'],
            'estimated_reverify_cpu_minutes': 15,
            'direction': 'bugfix',
            'reason': 'Fix parasitic cap unit scaling bug in W_osc oracle',
        }
        # Spec contract change MUST be rejected
        with self.assertRaisesRegex(ValueError, 'requires a new HG1'):
            validate_oracle_amendment({**base_amend, 'changed_files': ['governance/contract.json']}, dag_nodes=dag)

        # Owner-signed approval ledger + max cap (3) enforcement
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / 'personal'
            for idx in range(1, 4):
                rec = approve_oracle_amendment(
                    folder,
                    {**base_amend, 'amendment_id': f'AMD-{idx}', 'new_oracle_tree_sha256': str(idx + 1) * 64},
                    dag_nodes=dag,
                    max_amendments=3,
                )
                self.assertEqual(rec['stale_nodes'], ['I_top', 'W_osc', 'W_pa'])
            self.assertEqual(len(load_verified_amendments(folder, frozen_commit='a' * 40, epoch=1)), 3)
            with self.assertRaisesRegex(ValueError, 'cap reached'):
                approve_oracle_amendment(
                    folder,
                    {**base_amend, 'amendment_id': 'AMD-4', 'new_oracle_tree_sha256': '9' * 64},
                    dag_nodes=dag,
                    max_amendments=3,
                )

    def test_h2_root_work_allows_negative_only_and_calibration_tiers_and_h6_card_renders_5_items(self) -> None:
        dag = compile_dag({
            'schema': 'prism.dag/v1',
            'nodes': [
                {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['ok']},
                {'id': 'W_osc', 'kind': 'Work', 'level': 'L2', 'write_scope': ['workspace/cells/W_osc/dut.sp'], 'ports': ['clk']},
            ],
            'edges': [{'from': 'G1_walking_skeleton', 'to': 'W_osc', 'kind': 'unlock', 'requires': 'Frozen'}],
        })
        plan = {
            'schema': 'prism.development-plan/v1',
            'epoch': 1,
            'dag': {'work_nodes': ['W_osc'], 'integration_nodes': []},
            'atomic_gates': {
                'W_osc': {
                    'recipe': 'analog/v1',
                    'testbench': 'verify/tb.sp',
                    'corners': ['tt', 'ss', 'ff'],
                    'required_checks': ['osc_t1', 'osc_t2_full'],
                    'check_tiers': {'osc_t1': 'T1', 'osc_t2_full': 'T2'},
                    'pre_hg1_control_mode': 'negative_only',
                    'pre_hg1_negative_only_reason': 'Oscillator design starts after HG1; calibrated via T1 + bad fixture',
                    'pre_hg1_calibration_evidence': 't1_worst_corner',
                    'budget_axes': ['area_um2'],
                },
            },
            'subagent_tasks': {
                'W_osc': {
                    'write_scope': ['workspace/cells/W_osc/dut.sp'],
                    'architect': 'a', 'builder': 'b', 'reviewer': 'r', 'max_attempts': 4, 'escalation': 'human',
                },
            },
            'compute_budget': {
                'hard_cap_usd_cents': 1000, 'max_tokens': 100_000, 'max_cpu_minutes': 1200,
                'pre_hg1_max_cpu_minutes': 60, 'reserve_pct': 15, 'warn_pct': 70, 'stop_pct': 95,
            },
            'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 20, 'max_oracle_failures': 3},
        }
        # Root Work (no upstream bind edge!) now passes validate_plan with negative_only + T1/T2
        validate_plan(plan, dag, {'allocations': {'W_osc': {'area_um2': 500}}}, epoch=1)

        card = render_kickoff_authorization_card(
            frozen_summary='12 Works / 3 budget axes',
            exploration_cpu_minutes=1200,
            ai_spend_label='計算資源枠管理（追加上限なし）',
            unverified_items=['W_osc: 合格した実物はまだない（Epoch 1 冒頭 T2 で確認）'],
            abort_conditions=['Epoch 1 冒頭 T2 で W_osc 不合格なら即停止'],
            pre_hg1_spent_cpu_minutes=45,
            pre_hg1_cap_cpu_minutes=60,
        )
        for marker in ('1. **凍結する仕様', '2. **許可する探索計算量', '3. **まだ確かめていないこと', '4. **途中で止める条件', '5. **HG1 までに使った計算量'):
            self.assertIn(marker, card)


if __name__ == '__main__':
    unittest.main()
