"""Unit and adversarial tests for the two-tier Merkle Evidence Graph G and P = T(G, Q, H)."""
import copy
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical
from prism_core.evidence_graph import (
    compile_evidence_graph,
    project_view,
    verify_graph,
    verify_lossless_risk,
)
from prism_core.knowledge import extract_compiled_guards
from prism_core.work_contract import validate_work_measurement
from prism_runtime.oracle_runner import run_work_oracle
from prism_runtime.review_sheet import (
    compile_review_html,
    evaluate_signoff_ssot,
    hg2_review_md,
)
from prism_runtime.trial_ledger import (
    append_trial_record,
    load_trial_ledger,
    project_trials_for_graph,
)


def _sample_manifest(*, all_can_tapeout=True, verdict='PASS_TO_HUMAN', p0_count=0):
    return {
        'project': 'GF180MCU Hybrid LDO',
        'candidate_id': 'cand_004_loop2',
        'fallback_archive_refs': ['cand_003_pex'],
        'parent_hg1': {'epoch': 1, 'manifest_sha256': '1' * 64},
        'layer0_ci': {
            'all_can_tapeout': all_can_tapeout,
            'hg1_freeze_intact': True,
            'nodes': [
                {'id': 'W_analog', 'can_tapeout': True, 'sim': 'PASS'},
                {'id': 'I_top', 'can_tapeout': all_can_tapeout, 'drc': 'PASS' if all_can_tapeout else 'PENDING'},
            ],
            'must_checks': [],
            'budget_accounting': {
                'hard_cap_usd_cents': 5000,
                'spent_usd_cents': 1200,
                'max_cpu_minutes': 2400,
                'spent_cpu_minutes': 360,
            },
        },
        'layer1_reviewer': {
            'model_id': 'openai-codex/gpt-6.3-astra',
            'verdict': verdict,
            'p0_count': p0_count,
        },
    }


def _sample_scorecard():
    return [
        {'block': 'A-Loop', 'name': 'Phase Margin', 'spec_tier': 'hard', 'direction': 'min',
         'limit': 50.0, 'typ': 74.2, 'measured': 60.0, 'unit': 'deg', 'corner': 'ss/125C'},
        {'block': 'Top', 'name': 'Transient Undershoot', 'spec_tier': 'hard', 'direction': 'max',
         'limit': 120.0, 'typ': 48.0, 'measured': 60.8, 'unit': 'mV', 'corner': 'ss/125C'},
        {'block': 'Top', 'name': 'Quiescent Current', 'spec_tier': 'hard', 'direction': 'max',
         'limit': 80.0, 'typ': 36.5, 'measured': 41.2, 'unit': 'uA', 'corner': 'ff/125C'},
        {'block': 'Power', 'name': 'Dropout Voltage', 'spec_tier': 'hard', 'direction': 'max',
         'limit': 250.0, 'typ': 158.0, 'measured': 192.0, 'unit': 'mV', 'corner': 'ss/125C'},
    ]


class EvidenceGraphTests(unittest.TestCase):
    def test_ai_unverified_cannot_self_certify_claims(self):
        graph = compile_evidence_graph(
            project='TestChip',
            epoch=1,
            candidate_id='cand_001',
            requirements=[
                {'block': 'W_afe', 'name': 'DC Gain', 'spec_tier': 'hard', 'direction': 'min',
                 'limit': 40.0, 'measured': 46.0, 'unit': 'dB', 'margin_text': '+6.0 dB', 'tone': 'pass'},
            ],
            audit={'rationale': 'AI claims everything is great.'},
        )
        verify_graph(graph)

        tampered = copy.deepcopy(graph)
        tampered['edges'].append({'from': 'DEC:ai_reviewer', 'to': 'CLM:spec:01', 'kind': 'verifies'})
        with self.assertRaisesRegex(ValueError, 'ai_unverified node cannot emit verifies edge'):
            verify_graph(tampered)

        unbacked = copy.deepcopy(graph)
        unbacked['edges'] = [e for e in unbacked['edges'] if e['kind'] != 'verifies']
        with self.assertRaisesRegex(ValueError, 'Verified Claim lacks mechanical verifies edge'):
            verify_graph(unbacked)

    def test_dut_equivalence_mismatch_creates_hard_blocker_and_blocks_tapeout(self):
        graph = compile_evidence_graph(
            project='TestChip',
            epoch=1,
            candidate_id='cand_003',
            check_bindings=[
                {'scope': 'W_analog', 'check': 'AC Stability', 'dut_sha256': 'a' * 64, 'tb_sha256': 'c' * 64},
                {'scope': 'W_analog', 'check': 'Load Transient', 'dut_sha256': 'b' * 64, 'tb_sha256': 'd' * 64},
            ],
        )
        view = project_view(graph, 'hg2_trr')
        self.assertFalse(view['trace']['dut_equivalence_ok'])
        self.assertFalse(view['tapeout_allowed'])
        self.assertEqual(view['overall_status'], 'TAPEOUT_BLOCKED')
        codes = [b['id'] for b in view['falsify']['hard_blockers']]
        self.assertIn('BLK-DUT-W_analog', codes)

        # Removing the auto-generated DUT mismatch blocker must be rejected by verify_graph.
        stripped = copy.deepcopy(graph)
        stripped['nodes'] = [n for n in stripped['nodes'] if n['id'] != 'RSK:dut_eq:W_analog']
        stripped['edges'] = [e for e in stripped['edges'] if e['to'] != 'RSK:dut_eq:W_analog']
        with self.assertRaisesRegex(ValueError, 'unrecorded DUT equivalence mismatch'):
            verify_graph(stripped)

        # When require_dut_sha256=True, an unbound check becomes a non-waivable PENDING_CHECK.
        g_unbound = compile_evidence_graph(
            project='TestChip',
            epoch=1,
            candidate_id='cand_003',
            check_bindings=[{'scope': 'W_analog', 'check': 'PSRR', 'dut_sha256': ''}],
            require_dut_sha256=True,
        )
        v_unbound = project_view(g_unbound, 'hg2_trr')
        self.assertFalse(v_unbound['tapeout_allowed'])
        self.assertTrue(any(p['id'].startswith('PND-DUT-') for p in v_unbound['falsify']['pending_checks']))

    def test_work_measurement_optional_bindings_and_assumptions_validation(self):
        base = {
            'schema': 'prism.work-measurement/v1',
            'work': 'W_analog',
            'recipe': 'generic-l3/v1',
            'corners': ['tt', 'ss', 'ff'],
            'checks': {'ac': 'Pass', 'tran': 'Pass'},
            'metrics': {'pm_deg': 60},
            'budget_usage': {'area_um2': 12000},
            'artifacts': {'raw_sha256': 'e' * 64},
            'check_bindings': [
                {'check': 'ac', 'dut_sha256': 'a' * 64, 'tb_sha256': 'b' * 64,
                 'planned': 45, 'executed': 45, 'failed': 0},
            ],
            'assumptions': [
                {'id': 'ASM-01', 'summary': 'Bondwire L_bond = 2 nH included', 'verified': True},
            ],
        }
        validate_work_measurement(base)
        bad = copy.deepcopy(base)
        bad['check_bindings'][0]['dut_sha256'] = 'not-a-sha'
        with self.assertRaises(ValueError):
            validate_work_measurement(bad)

    def test_merkle_dag_stale_propagation_invalidates_claims(self):
        graph = compile_evidence_graph(
            project='TestChip',
            epoch=1,
            candidate_id='cand_004',
            dag_states={'W_analog': {'status': 'Stale', 'reasons': ['bind_changed:C_if.spec']}},
            requirements=[
                {'block': 'W_analog', 'name': 'Phase Margin', 'spec_tier': 'hard', 'direction': 'min',
                 'limit': 50.0, 'measured': 62.0, 'unit': 'deg', 'margin_text': '+12.0°', 'tone': 'pass'},
            ],
        )
        clm = next(n for n in graph['nodes'] if n['kind'] == 'Claim')
        self.assertEqual(clm['status'], 'Stale')
        view = project_view(graph, 'hg2_trr')
        self.assertFalse(view['tapeout_allowed'])
        self.assertIn('PND-DAG-W_analog', [p['id'] for p in view['falsify']['pending_checks']])

        # Forcing a Stale scope's Claim to Verified must fail verify_graph.
        forced = copy.deepcopy(graph)
        for n in forced['nodes']:
            if n['id'] == clm['id']:
                n['status'] = 'Verified'
        forced['edges'].append({'from': 'VER:spec:01', 'to': clm['id'], 'kind': 'verifies'})
        with self.assertRaisesRegex(ValueError, 'Claim in stale DAG scope cannot be Verified'):
            verify_graph(forced)

    def test_lossless_risk_invariant_blocks_omitted_risks_or_assumptions(self):
        graph = compile_evidence_graph(
            project='TestChip',
            epoch=1,
            candidate_id='cand_004',
            assumptions=[{'id': 'ASM-ESD', 'scope': 'IO', 'summary': 'Standard ESD cell', 'verified': False}],
            pending_checks=[{'id': 'PND-MC', 'category': 'MC', 'summary': 'MC N=200 unexecuted'}],
            waivable_risks=[{'id': 'W-01', 'rule': 'Metal5 edge spacing near pad', 'impact': '0.2mV IR'}],
            requirements=[
                {'block': 'AFE', 'name': 'PM', 'spec_tier': 'hard', 'direction': 'min',
                 'limit': 50.0, 'measured': 38.5, 'unit': 'deg', 'margin_text': '-11.5°', 'tone': 'fail'},
            ],
        )
        view = project_view(graph, 'hg2_trr')
        verify_lossless_risk(graph, view)

        for bucket in ('hard_blockers', 'pending_checks', 'waivable_risks', 'assumptions'):
            lossy = copy.deepcopy(view)
            lossy['falsify'][bucket] = []
            with self.assertRaisesRegex(ValueError, 'lossy risk projection blocked'):
                verify_lossless_risk(graph, lossy)

    def test_external_trial_ledger_hash_chain_and_oracle_runner_hook(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            chip.mkdir()
            subprocess.check_call(['git', '-C', str(chip), 'init', '-q', '-b', 'main'])
            (chip / 'governance').mkdir()
            (chip / 'verify').mkdir()
            (chip / 'workspace/cells/W_analog').mkdir(parents=True)

            (chip / 'governance/dag.yaml').write_text(
                'schema: prism.dag/v1\nnodes:\n'
                '  - {id: C_if, kind: Contract, ports: [spec]}\n'
                '  - {id: C_budget, kind: Contract, ports: [W_analog, total]}\n'
                '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
                '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
                '  - {id: W_analog, kind: Work, level: L3, ports: [budget, out],'
                ' write_scope: [workspace/cells/W_analog/design.json]}\n'
                '  - {id: I_top, kind: Integration, ports: [status]}\n'
                'edges:\n'
                '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
                '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
                '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
                '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}\n'
                '  - {kind: bind, from: C_if, port: spec, to: W_analog}\n'
                '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}\n'
                '  - {kind: bind, from: W_analog, port: out, to: I_top}\n',
                encoding='utf-8',
            )
            (chip / 'governance/budget.yaml').write_text(
                'epoch: 1\ntotal: {area_um2: 30000, idd_ua: 40}\n'
                'allocations:\n  W_analog: {area_um2: 20000, idd_ua: 30}\n',
                encoding='utf-8',
            )
            plan = {
                'schema': 'prism.development-plan/v1',
                'epoch': 1,
                'dag': {'work_nodes': ['W_analog'], 'integration_nodes': ['I_top']},
                'atomic_gates': {
                    'W_analog': {
                        'recipe': 'generic-l3/v1',
                        'testbench': 'verify/run_work.py',
                        'oracle_cmd': 'verify/run_work.py',
                        'corners': ['tt', 'ss', 'ff'],
                        'required_checks': ['stability'],
                        'budget_axes': ['area_um2', 'idd_ua'],
                    },
                },
                'subagent_tasks': {
                    'W_analog': {
                        'write_scope': ['workspace/cells/W_analog/design.json'],
                        'architect': 'Plan', 'builder': 'Build', 'reviewer': 'Audit',
                        'max_attempts': 3, 'escalation': 'human_review',
                    },
                },
                'compute_budget': {
                    'hard_cap_usd_cents': 1000, 'max_tokens': 100000, 'max_cpu_minutes': 60,
                    'reserve_pct': 15, 'warn_pct': 80, 'stop_pct': 100,
                },
                'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
            }
            (chip / 'governance/plan.json').write_bytes(canonical(plan))
            (chip / 'verify/run_work.py').write_text(
                'import json\nfrom pathlib import Path\n'
                'd = json.loads(Path("workspace/cells/W_analog/design.json").read_text())\n'
                'print(json.dumps({"schema": "prism.work-measurement/v1", "work": "W_analog",'
                ' "recipe": "generic-l3/v1", "corners": ["tt", "ss", "ff"],'
                ' "checks": {"stability": d["stability"]}, "metrics": {"pm_deg": d["pm_deg"]},'
                ' "budget_usage": {"area_um2": 15000, "idd_ua": 25},'
                ' "artifacts": {"raw_sha256": "f" * 64}}))\n',
                encoding='utf-8',
            )
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'stability': 'Fail', 'pm_deg': 38}), encoding='utf-8',
            )

            def git_commit(msg):
                subprocess.check_call(['git', '-C', str(chip), 'add', '-A'])
                subprocess.check_call(['git', '-C', str(chip), '-c', 'user.name=t', '-c', 'user.email=t@t',
                                       'commit', '-q', '-m', msg])
                return subprocess.check_output(['git', '-C', str(chip), 'rev-parse', 'HEAD'], text=True).strip()

            frozen_sha = git_commit('freeze')

            # Reject Trial Ledger paths inside chip_root!
            with self.assertRaises(ValueError):
                append_trial_record(
                    chip / 'inside.jsonl',
                    epoch=1, work='W_analog', frozen_commit=frozen_sha, candidate_commit=frozen_sha,
                    dut_sha256='a' * 64, oracle_tree_sha256='b' * 64, changed_files=[],
                    result='Fail', reasons=['check_failed:stability'], margins={}, metrics={},
                    chip_root=chip,
                )

            ext_ledger = base / 'external_trials.jsonl'
            r1 = run_work_oracle(chip, frozen_sha, frozen_sha, 'W_analog',
                                 allow_unfrozen_dry_run=True, trial_ledger=ext_ledger)
            self.assertEqual(r1['gate']['result'], 'Fail')
            self.assertEqual(r1['trial_index'], 1)

            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'stability': 'Pass', 'pm_deg': 61}), encoding='utf-8',
            )
            cand2_sha = git_commit('loop2-fix')
            r2 = run_work_oracle(chip, frozen_sha, cand2_sha, 'W_analog',
                                 allow_unfrozen_dry_run=True, trial_ledger=ext_ledger)
            self.assertEqual(r2['gate']['result'], 'Pass')
            self.assertEqual(r2['trial_index'], 2)

            recs = load_trial_ledger(ext_ledger, chip_root=chip)
            self.assertEqual(len(recs), 2)
            self.assertEqual(recs[1]['prev_record_sha256'], recs[0]['record_sha256'])

            # Macro Loop guard distillation from verified Trial Ledger!
            projected = project_trials_for_graph(recs, current_candidate_commit=cand2_sha)
            graph = compile_evidence_graph(
                project='TestChip',
                epoch=1,
                candidate_id='trial_002',
                trials=projected,
                pending_checks=[{'id': 'PND-LVS', 'category': 'LVS', 'summary': 'Full-chip LVS pending'}],
            )
            guards = extract_compiled_guards(graph, scope_digests={'W_analog': '9' * 64})
            canonical(guards)
            self.assertEqual(len(guards['proven_infeasibilities']), 1)
            self.assertEqual(guards['proven_infeasibilities'][0]['trial_id'], 'trial_001')
            self.assertEqual(guards['proven_infeasibilities'][0]['scope_sha256'], '9' * 64)
            self.assertEqual(guards['promoted_assertions'][0]['id'], 'PND-LVS')

            # Cherry-picking (deleting line 1 failed trial) breaks load_trial_ledger fail-closed!
            raw_lines = ext_ledger.read_text(encoding='utf-8').splitlines()
            ext_ledger.write_text(raw_lines[1] + '\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_trial_ledger(ext_ledger, chip_root=chip)

    def test_cognitive_hg2_review_sheet_near_cliffs_lineage_and_trailing_ai(self):
        manifest = _sample_manifest(all_can_tapeout=False, verdict='BLOCK', p0_count=0)
        audit = {
            'verdict': 'BLOCK',
            'rationale': 'AI_REVIEWER_UNIQUE_PROSE_MARKER: Loop 2 compensation resolved light-load PM.',
            'findings': [],
            'waivers': [],
        }
        ssot = evaluate_signoff_ssot(
            manifest,
            audit,
            scorecard=_sample_scorecard(),
            coverage=[
                {'test': 'Post-PEX AC Stability', 'planned': 45, 'executed': 45, 'failed': 0, 'required': True},
                {'test': 'Monte Carlo Mismatch', 'planned': 200, 'executed': 0, 'failed': 0, 'required': True},
            ],
            check_bindings=[
                {'scope': 'W_analog', 'check': 'AC Stability', 'dut_sha256': '4' * 64, 'tb_sha256': '7' * 64},
                {'scope': 'W_analog', 'check': 'Load Transient', 'dut_sha256': '4' * 64, 'tb_sha256': '8' * 64},
            ],
            assumptions=[
                {'id': 'ASM-BOND', 'scope': 'Package', 'summary': 'L_bond = 2 nH modeled', 'verified': True},
            ],
            trials=[
                {'trial_id': 'cand_003_pex', 'work': 'W_analog', 'result': 'Fail', 'dut_sha256': '3' * 64,
                 'summary': 'PM = 38.5 deg @ ss/125C, 0.1mA', 'resolution': 'Unified Cdec=150pF + Rz=1.6k'},
                {'trial_id': 'cand_004_loop2', 'work': 'W_analog', 'result': 'Pass', 'dut_sha256': '4' * 64,
                 'summary': '45/45 AC PM >= 60.0 deg', 'resolution': 'Current candidate', 'is_current': True},
            ],
        )
        self.assertFalse(ssot['tapeout_allowed'])
        self.assertTrue(ssot['dut_equivalence_ok'])
        self.assertEqual(len(ssot['near_cliff_top3']), 3)
        # Phase Margin (+20% margin = +10/50) is tighter than Dropout (23.2%), Transient (49.3%), IQ (48.5%).
        self.assertEqual(ssot['near_cliff_top3'][0]['name'], 'Phase Margin')

        md = hg2_review_md(
            manifest,
            audit,
            scorecard=_sample_scorecard(),
            architect_rationale='AI_ARCHITECT_UNIQUE_PROSE_MARKER',
            ssot=ssot,
        )
        self.assertIsNone(re.search(r'[0-9a-f]{64}', md), 'raw 64-hex SHA-256 leaked into human review markdown')
        self.assertIn('Near-Cliff Top 3', md)
        self.assertIn('1.3 Assumptions & Mechanical DUT Equivalence', md)
        self.assertIn('2.3 Candidate & Ruled-Out Trial Lineage', md)
        # Cognitive Independence Ordering: AI prose MUST appear strictly AFTER physical evidence & lineage!
        self.assertLess(md.index('2.3 Candidate & Ruled-Out Trial Lineage'),
                        md.index('AI_REVIEWER_UNIQUE_PROSE_MARKER'))
        self.assertLess(md.index('1.3 Assumptions & Mechanical DUT Equivalence'),
                        md.index('AI_ARCHITECT_UNIQUE_PROSE_MARKER'))

        html = compile_review_html('HG2 Cognitive TRR', md, {}, manifest, ssot=ssot)
        self.assertIn('<details class="ai-commentary">', html)
        self.assertLess(html.index('2.3 Candidate &amp; Ruled-Out Trial Lineage'),
                        html.index('<details class="ai-commentary">'))


if __name__ == '__main__':
    unittest.main()
