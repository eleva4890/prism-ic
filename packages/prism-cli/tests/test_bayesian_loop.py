"""Unit and decision-theoretic invariant tests for Bayesian 3-loop uncertainty & regret minimization."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.bayesian_loop import (
    PPM,
    beta_posterior,
    evaluate_loop_regret,
    killer_corner_ranking,
    margin_posterior,
)
from prism_core.canonical import canonical
from prism_core.dag import compile_dag
from prism_core.evidence_graph import compile_evidence_graph
from prism_core.knowledge import extract_bayesian_priors
from prism_core.plan import validate_plan
from prism_runtime.documents import parse_dag
from prism_runtime.oracle_runner import run_work_oracle
from prism_runtime.review_sheet import (
    compile_review_html,
    evaluate_signoff_ssot,
    hg2_review_md,
    render_uncertainty_regret_svg,
)


class BayesianLoopRegretTests(unittest.TestCase):
    def test_uncertainty_monotonicity_across_fidelity_and_monte_carlo(self):
        # 1. Beta-Binomial discrete coverage / Monte Carlo posterior shrinks monotonically with N
        b0 = beta_posterior(0, 0, planned=200)
        b50 = beta_posterior(50, 0, planned=200)
        b200 = beta_posterior(200, 0, planned=200)
        for item in (b0, b50, b200):
            canonical(item)
        self.assertGreater(b0['mean_defect_ppm'], b50['mean_defect_ppm'])
        self.assertGreater(b50['mean_defect_ppm'], b200['mean_defect_ppm'])
        self.assertGreater(b0['ucb95_defect_ppm'], b50['ucb95_defect_ppm'])
        self.assertGreater(b50['ucb95_defect_ppm'], b200['ucb95_defect_ppm'])

        # 2. Continuous margin posterior: pre_layout -> partial_pex -> full_pex -> MC=50 -> MC=200
        stages = [
            margin_posterior(200_000, fidelity_stage='pre_layout', coverage_ratio_ppm=500_000, mc_executed=0),
            margin_posterior(200_000, fidelity_stage='partial_pex', coverage_ratio_ppm=1_000_000, mc_executed=0),
            margin_posterior(200_000, fidelity_stage='full_pex', coverage_ratio_ppm=1_000_000, mc_executed=0),
            margin_posterior(200_000, fidelity_stage='full_pex', coverage_ratio_ppm=1_000_000, mc_executed=50),
            margin_posterior(200_000, fidelity_stage='full_pex', coverage_ratio_ppm=1_000_000, mc_executed=200),
        ]
        for st in stages:
            canonical(st)
        for prev, cur in zip(stages, stages[1:], strict=False):
            self.assertGreater(prev['total_std_ppm'], cur['total_std_ppm'])
            self.assertGreaterEqual(prev['defect_prob_ppm'], cur['defect_prob_ppm'])
            self.assertLess(prev['lcb95_margin_ppm'], cur['lcb95_margin_ppm'])

        # 3. Asymmetric fail-closed invariant: observed failure (< 0) is ALWAYS 100% defect_prob_ppm
        failed_post = margin_posterior(-1_000, fidelity_stage='full_pex', coverage_ratio_ppm=PPM, mc_executed=500)
        self.assertEqual(failed_post['defect_prob_ppm'], PPM)

    def test_unknown_currency_does_not_recommend_aborting(self):
        def advice(remaining):
            return evaluate_loop_regret(
                specs=[{'id': 'area', 'name': 'Area', 'block': 'W_a', 'tier': 'hard', 'margin_ppm': -100000}],
                trials=[{'trial_id': 't1', 'result': 'Fail', 'worst_margin_ppm': -100000}],
                hard_blocker_count=1, pending_check_count=0,
                budget_state={'remaining_usd_cents': remaining, 'spent_usd_cents': None,
                              'attempts_used': 1, 'attempts_max': 5},
            )['decision']
        self.assertEqual(advice(0)['recommended_transition'], 'RECOMMEND_ABORT')
        self.assertIsNone(advice(None)['recommended_transition'])
        self.assertFalse(advice(None)['can_auto_stop_within_envelope'])

    def test_optimal_early_stopping_when_evi_exhausted(self):
        # Even with 1/8 attempts used and $48 remaining, high verified margin + MC=200 + 0 target gap stops immediately!
        rep = evaluate_loop_regret(
            specs=[
                {'id': 'C-01', 'name': 'Phase Margin', 'block': 'W_analog', 'tier': 'hard', 'margin_ppm': 320_000},
                {'id': 'C-02', 'name': 'Transient US', 'block': 'W_analog', 'tier': 'hard', 'margin_ppm': 450_000},
            ],
            coverage=[
                {'test': 'Post-PEX AC/Tran', 'planned': 51, 'executed': 51, 'failed': 0, 'required': True},
                {'test': 'Monte Carlo Mismatch', 'planned': 200, 'executed': 200, 'failed': 0, 'required': True},
            ],
            trials=[{'trial_id': 'cand_001', 'result': 'Pass', 'worst_margin_ppm': 320_000, 'is_current': True}],
            hard_blocker_count=0,
            pending_check_count=0,
            budget_state={'remaining_usd_cents': 4800, 'spent_usd_cents': 200, 'attempts_used': 1, 'attempts_max': 8},
            fallback_shippable=False,
        )
        canonical(rep)
        self.assertEqual(rep['decision']['recommended_transition'], 'CONVERGE_WORK_GATE')
        self.assertTrue(rep['decision']['can_auto_stop_within_envelope'])
        self.assertLess(rep['regret']['actions']['micro_continue']['net_regret_reduction_cents'], 25)

    def test_early_meso_escalation_and_stale_rework_cost_guard(self):
        # Stagnating local deficit in W_analog (attempt 3 of 8) while W_digital has ample slack -> early Meso transfer!
        trials = [
            {'trial_id': 't1', 'result': 'Fail', 'worst_margin_ppm': -140_000},
            {'trial_id': 't2', 'result': 'Fail', 'worst_margin_ppm': -138_000},
            {'trial_id': 't3', 'result': 'Fail', 'worst_margin_ppm': -139_000, 'is_current': True},
        ]
        rep_meso = evaluate_loop_regret(
            specs=[{'id': 'area', 'name': 'Area', 'block': 'W_analog', 'tier': 'hard', 'margin_ppm': -139_000}],
            trials=trials,
            hard_blocker_count=1,
            pending_check_count=0,
            budget_state={'remaining_usd_cents': 4000, 'spent_usd_cents': 300, 'attempts_used': 3, 'attempts_max': 8},
            meso_siblings=[
                {'work': 'W_digital', 'allocation': 30_000, 'estimate': 10_000,
                 'measured_complete': False, 'pair_allowed': True, 'stale_nodes': 1},
            ],
            deficit_amount=4_000,
            fidelity_override='full_pex',
        )
        self.assertEqual(rep_meso['decision']['recommended_transition'], 'ESCALATE_MESO_TRANSFER')
        self.assertEqual(rep_meso['regret']['actions']['meso_transfer']['candidate_donor'], 'W_digital')

        # If downstream Stale re-verification cost exceeds the value of transfer, Meso transfer is suppressed!
        rep_costly_stale = evaluate_loop_regret(
            specs=[{'id': 'area', 'name': 'Area', 'block': 'W_analog', 'tier': 'hard', 'margin_ppm': -139_000}],
            trials=trials,
            hard_blocker_count=1,
            pending_check_count=0,
            budget_state={'remaining_usd_cents': 4000, 'spent_usd_cents': 300, 'attempts_used': 3, 'attempts_max': 8},
            meso_siblings=[
                {'work': 'W_digital', 'allocation': 30_000, 'estimate': 10_000,
                 'measured_complete': False, 'pair_allowed': True, 'stale_nodes': 12},
            ],
            deficit_amount=4_000,
            fidelity_override='full_pex',
            regret_policy={'stale_reverify_cost_usd_cents': 200_000},
        )
        self.assertNotEqual(rep_costly_stale['decision']['recommended_transition'], 'ESCALATE_MESO_TRANSFER')
        self.assertLess(rep_costly_stale['regret']['actions']['meso_transfer']['net_regret_reduction_cents'], 0)

    def test_pending_verification_dominates_minor_target_tuning(self):
        # GF180 LDO scenario: Hard Specs pass (+20%..+49%), minor Target miss (-15%), 2 Pending Checks + MC 0/200
        rep = evaluate_loop_regret(
            specs=[
                {'id': 'PM', 'name': 'Phase Margin', 'block': 'LDO', 'tier': 'hard', 'margin_ppm': 200_000},
                {'id': 'US', 'name': 'Undershoot', 'block': 'LDO', 'tier': 'hard', 'margin_ppm': 493_333},
                {'id': 'PSRR1M', 'name': 'PSRR @ 1MHz', 'block': 'LDO', 'tier': 'target', 'margin_ppm': -154_286},
            ],
            coverage=[
                {'test': 'AC Stability (PEX)', 'planned': 45, 'executed': 45, 'failed': 0, 'required': True},
                {'test': 'Monte Carlo Mismatch', 'planned': 200, 'executed': 0, 'failed': 0, 'required': True},
                {'test': 'Full-Chip Top DRC/LVS', 'planned': 1, 'executed': 0, 'failed': 0, 'required': True},
            ],
            trials=[
                {'trial_id': 'cand_002', 'result': 'Pass', 'worst_margin_ppm': 400_000},
                {'trial_id': 'cand_003_pex', 'result': 'Fail', 'worst_margin_ppm': -230_000},
                {'trial_id': 'cand_004_loop2', 'result': 'Pass', 'worst_margin_ppm': 200_000, 'is_current': True},
            ],
            hard_blocker_count=0,
            pending_check_count=4,
            budget_state={'remaining_usd_cents': 4590, 'spent_usd_cents': 410, 'attempts_used': 4, 'attempts_max': 5},
        )
        self.assertEqual(rep['decision']['recommended_transition'], 'VERIFY_PENDING_CHECKS')
        act = rep['regret']['actions']
        self.assertGreater(
            act['verify_pending']['net_regret_reduction_cents'],
            act['micro_continue']['net_regret_reduction_cents'],
        )
        svg = render_uncertainty_regret_svg(rep)
        self.assertIn('<svg', svg)
        self.assertIn('VERIFY_PENDING_CHECKS', svg)

    def test_scrap_and_rebuild_bounded_regret_and_asymmetric_hard_gate_safety(self):
        # 1. Shippable candidate with large Target opportunity gap + sufficient budget -> PROPOSE_SCRAP_AND_REBUILD
        rep_sr = evaluate_loop_regret(
            specs=[
                {'id': 'PM', 'name': 'Phase Margin', 'block': 'LDO', 'tier': 'hard', 'margin_ppm': 350_000},
                {'id': 'FOM', 'name': 'FoM1', 'block': 'LDO', 'tier': 'target', 'margin_ppm': -600_000},
            ],
            coverage=[
                {'test': 'Post-PEX Signoff', 'planned': 50, 'executed': 50, 'failed': 0, 'required': True},
                {'test': 'Monte Carlo Mismatch', 'planned': 200, 'executed': 200, 'failed': 0, 'required': True},
            ],
            hard_blocker_count=0,
            pending_check_count=0,
            budget_state={'remaining_usd_cents': 4500, 'spent_usd_cents': 300, 'attempts_used': 2, 'attempts_max': 5},
            fallback_shippable=True,
            regret_policy={'target_gap_cost_usd_cents': 80_000},
        )
        self.assertEqual(rep_sr['decision']['recommended_transition'], 'PROPOSE_SCRAP_AND_REBUILD')
        self.assertTrue(rep_sr['regret']['actions']['macro_explore_or_eco']['fallback_protected'])

        # 2. Asymmetric safety: even with +90% margin, 1 Pending Check MUST keep tapeout_allowed == False!
        manifest = {
            'project': 'SafetyChip',
            'candidate_id': 'cand_safe',
            'fallback_archive_refs': [],
            'parent_hg1': {'epoch': 1, 'manifest_sha256': '1' * 64},
            'layer0_ci': {
                'all_can_tapeout': False,
                'hg1_freeze_intact': True,
                'nodes': [{'id': 'I_top', 'can_tapeout': False, 'lvs': 'PENDING'}],
                'must_checks': [],
                'budget_accounting': {'hard_cap_usd_cents': 5000, 'spent_usd_cents': 200,
                                      'max_cpu_minutes': 300, 'spent_cpu_minutes': 10},
            },
            'layer1_reviewer': {'model_id': 'openai-codex/gpt-6.3-astra', 'verdict': 'BLOCK', 'p0_count': 0},
        }
        audit = {'verdict': 'BLOCK', 'rationale': 'LVS pending.', 'findings': [], 'waivers': []}
        ssot = evaluate_signoff_ssot(
            manifest,
            audit,
            scorecard=[
                {'block': 'Top', 'name': 'Gain', 'spec_tier': 'hard', 'direction': 'min',
                 'limit': 40.0, 'typ': 78.0, 'measured': 76.0, 'unit': 'dB', 'corner': 'ss/125C'},
            ],
            trials=[
                {'trial_id': 'cand_001', 'work': 'W_analog', 'result': 'Fail', 'dut_sha256': '2' * 64,
                 'summary': 'Initial trial'},
                {'trial_id': 'cand_safe', 'work': 'W_analog', 'result': 'Pass', 'dut_sha256': '3' * 64,
                 'summary': 'Gain 76dB', 'is_current': True},
            ],
        )
        self.assertFalse(ssot['tapeout_allowed'])
        md = hg2_review_md(manifest, audit, ssot=ssot)
        self.assertIn('5.1 3-Loop Bayesian Uncertainty & Expected Regret Analysis', md)
        html = compile_review_html('Safety TRR', md, {}, manifest, ssot=ssot)
        self.assertIn('Bayesian Uncertainty Contraction', html)

    def test_killer_corner_scheduler_macro_priors_plan_and_oracle_hook(self):
        ranked = killer_corner_ranking([
            {'corner': 'tt/27C_25mA', 'passed': 12, 'failed': 0, 'cost_s': 4},
            {'corner': 'ss/125C_0.1mA_100pF', 'passed': 1, 'failed': 3, 'cost_s': 2},
            {'corner': 'ff/-40C_50mA', 'passed': 8, 'failed': 1, 'cost_s': 4},
        ])
        self.assertEqual(ranked[0]['corner'], 'ss/125C_0.1mA_100pF')

        graph = compile_evidence_graph(
            project='MacroChip',
            epoch=1,
            candidate_id='cand_002',
            requirements=[
                {'block': 'W_analog', 'name': 'PM', 'spec_tier': 'hard', 'direction': 'min',
                 'limit': 50.0, 'measured': 60.0, 'unit': 'deg', 'margin_text': '+10.0°',
                 'tone': 'pass', 'corner': 'ss/125C_0.1mA_100pF'},
            ],
            trials=[
                {'trial_id': 'cand_001', 'work': 'W_analog', 'result': 'Fail', 'dut_sha256': 'a' * 64,
                 'summary': 'PM 38.5 deg'},
                {'trial_id': 'cand_002', 'work': 'W_analog', 'result': 'Pass', 'dut_sha256': 'b' * 64,
                 'summary': 'PM 60.0 deg', 'is_current': True},
            ],
        )
        priors = extract_bayesian_priors(
            graph,
            corner_observations=[
                {'corner': 'tt/27C', 'passed': 5, 'failed': 0, 'cost_s': 2},
                {'corner': 'ss/125C_0.1mA_100pF', 'passed': 1, 'failed': 2, 'cost_s': 2},
            ],
            scope_digests={'W_analog': 'c' * 64},
        )
        canonical(priors)
        self.assertEqual(priors['killer_corners'][0]['corner'], 'ss/125C_0.1mA_100pF')
        self.assertEqual(priors['topology_viability']['alpha_pass'], 2)
        self.assertEqual(priors['topology_viability']['beta_fail'], 2)

        # Verify plan.py optional regret_policy + oracle_runner loop_advice integration
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            chip.mkdir()
            subprocess.check_call(['git', '-C', str(chip), 'init', '-q', '-b', 'main'])
            (chip / 'governance').mkdir()
            (chip / 'verify').mkdir()
            (chip / 'workspace/cells/W_analog').mkdir(parents=True)
            (chip / 'workspace/cells/W_digital').mkdir(parents=True)

            dag_txt = (
                'schema: prism.dag/v1\nnodes:\n'
                '  - {id: C_if, kind: Contract, ports: [spec]}\n'
                '  - {id: C_budget, kind: Contract, ports: [W_analog, W_digital, total]}\n'
                '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
                '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
                '  - {id: W_analog, kind: Work, level: L3, ports: [budget, out],'
                ' write_scope: [workspace/cells/W_analog/design.json]}\n'
                '  - {id: W_digital, kind: Work, level: L3, ports: [budget, out],'
                ' write_scope: [workspace/cells/W_digital/design.json]}\n'
                '  - {id: I_top, kind: Integration, ports: [status]}\n'
                'edges:\n'
                '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
                '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
                '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
                '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}\n'
                '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_digital}\n'
                '  - {kind: bind, from: C_if, port: spec, to: W_analog}\n'
                '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}\n'
                '  - {kind: bind, from: C_if, port: spec, to: W_digital}\n'
                '  - {kind: bind, from: C_budget, port: W_digital, to: W_digital}\n'
                '  - {kind: bind, from: W_analog, port: out, to: I_top}\n'
                '  - {kind: bind, from: W_digital, port: out, to: I_top}\n'
            )
            (chip / 'governance/dag.yaml').write_text(dag_txt, encoding='utf-8')
            (chip / 'governance/budget.yaml').write_text(
                'epoch: 1\ntotal: {area_um2: 50000}\n'
                'allocations:\n  W_analog: {area_um2: 20000}\n  W_digital: {area_um2: 30000}\n'
                'estimates:\n  W_analog: {area_um2: 18000}\n  W_digital: {area_um2: 10000}\n'
                'eco:\n  allowed_pairs:\n    - [W_analog, W_digital]\n',
                encoding='utf-8',
            )
            plan = {
                'schema': 'prism.development-plan/v1',
                'epoch': 1,
                'dag': {'work_nodes': ['W_analog', 'W_digital'], 'integration_nodes': ['I_top']},
                'atomic_gates': {
                    'W_analog': {'recipe': 'r/v1', 'testbench': 'verify/run_work.py',
                                 'oracle_cmd': 'verify/run_work.py', 'corners': ['tt'],
                                 'required_checks': ['ok'], 'budget_axes': ['area_um2']},
                    'W_digital': {'recipe': 'r/v1', 'testbench': 'verify/run_work.py',
                                  'oracle_cmd': 'verify/run_work.py', 'corners': ['tt'],
                                  'required_checks': ['ok'], 'budget_axes': ['area_um2']},
                },
                'subagent_tasks': {
                    'W_analog': {'write_scope': ['workspace/cells/W_analog/design.json'],
                                 'architect': 'A', 'builder': 'B', 'reviewer': 'R',
                                 'max_attempts': 5, 'escalation': 'human'},
                    'W_digital': {'write_scope': ['workspace/cells/W_digital/design.json'],
                                  'architect': 'A', 'builder': 'B', 'reviewer': 'R',
                                  'max_attempts': 5, 'escalation': 'human'},
                },
                'compute_budget': {'hard_cap_usd_cents': 2000, 'max_tokens': 100000, 'max_cpu_minutes': 60,
                                   'reserve_pct': 15, 'warn_pct': 80, 'stop_pct': 100},
                'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
                'regret_policy': {'failure_cost_usd_cents': 800_000, 'target_gap_cost_usd_cents': 5_000,
                                  'max_defect_risk_ppm': 5_000, 'min_net_evi_usd_cents': 20,
                                  'stale_reverify_cost_usd_cents': 100},
            }
            nodes = compile_dag(parse_dag(dag_txt.encode('utf-8')))
            validate_plan(plan, nodes, epoch=1)
            with self.assertRaises(ValueError):
                validate_plan({**plan, 'regret_policy': {'failure_cost_usd_cents': -5}}, nodes, epoch=1)

            (chip / 'governance/plan.json').write_bytes(canonical(plan))
            (chip / 'verify/run_work.py').write_text(
                'import json, os\nfrom pathlib import Path\n'
                'w = os.environ["PRISM_WORK_ID"]\n'
                'd = json.loads(Path(f"workspace/cells/{w}/design.json").read_text())\n'
                'print(json.dumps({"schema": "prism.work-measurement/v1", "work": w, "recipe": "r/v1",'
                ' "corners": ["tt"], "checks": {"ok": "Pass"}, "metrics": {"m": 1},'
                ' "budget_usage": {"area_um2": d["area"]}, "artifacts": {"raw_sha256": "a" * 64}}))\n',
                encoding='utf-8',
            )
            (chip / 'workspace/cells/W_analog/design.json').write_text(json.dumps({'area': 23000}), encoding='utf-8')
            (chip / 'workspace/cells/W_digital/design.json').write_text(json.dumps({'area': 10000}), encoding='utf-8')

            def git_commit(msg):
                subprocess.check_call(['git', '-C', str(chip), 'add', '-A'])
                subprocess.check_call(['git', '-C', str(chip), '-c', 'user.name=t', '-c', 'user.email=t@t',
                                       'commit', '-q', '-m', msg])
                return subprocess.check_output(['git', '-C', str(chip), 'rev-parse', 'HEAD'], text=True).strip()

            frozen = git_commit('freeze')
            ledger = base / 'trials.jsonl'
            # 3 stagnating budget-deficit trials on W_analog while W_digital has 20,000 um^2 slack!
            for idx_t, area_v in enumerate((23100, 22950, 23010), 1):
                (chip / 'workspace/cells/W_analog/design.json').write_text(
                    json.dumps({'area': area_v}), encoding='utf-8'
                )
                c_sha = git_commit(f't{idx_t}')
                res = run_work_oracle(chip, frozen, c_sha, 'W_analog',
                                      allow_unfrozen_dry_run=True, trial_ledger=ledger)
            canonical(res['loop_advice'])
            self.assertEqual(res['loop_advice']['decision']['recommended_transition'], 'ESCALATE_MESO_TRANSFER')
            self.assertEqual(
                res['loop_advice']['regret']['actions']['meso_transfer']['candidate_donor'],
                'W_digital',
            )


if __name__ == '__main__':
    unittest.main()
