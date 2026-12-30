"""HG1 preparation is a projection of fixed inputs, never an approval."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_runtime.hg1_precheck import _control_summary, _plot_inventory, _preview, diagnose, inventory
from prism_runtime.interview_session import export_clean_intent, format_interview_report_text, run_interview_turn
from prism_runtime.pre_hg1_runner import RALPLAN_EVIDENCE_SCHEMA, compute_pre_hg1_snapshot_sha256
from tests.test_pre_hg1 import _init_chip_repo, _sample_intent
from tests.test_pre_hg1_split import _commit


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.gate = dict(oracle_cmd='verify/top.py', required_checks=['a', 'b'])
        self.plan = dict(integration_gate=self.gate, dag={'integration_nodes': ['I_main']}, atomic_gates={})
        self.files = {'verify/top.py': b'oracle'}
        self.commit = 'a' * 40

    def preview(self, **records):
        evidence = dict(schema=RALPLAN_EVIDENCE_SCHEMA, commit_sha=self.commit,
                        snapshot_sha256=compute_pre_hg1_snapshot_sha256(self.files))
        evidence.update(records)
        rows = inventory(self.plan, self.files)
        _preview(evidence, self.files, self.commit, rows)
        return rows

    def test_integration_is_one_pair_and_only_matching_records_count(self):
        observed = dict(node='I_main', mode='whole_integration', present=True, configured=True,
                        good='Pass', bad='Fail', passed=True)
        rows = self.preview(integration_controls=observed)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['missing'], ['good', 'bad'])
        self.assertEqual(_control_summary(rows)['unimplemented'], 1)
        self.assertEqual(_control_summary(rows)['missing_fixtures'], 2)
        for variant in ['good', 'bad']:
            self.files[f'verify/fixtures/I_main/{variant}/design'] = variant.encode()
        self.assertEqual(self.preview()[0]['status'], 'not_run')
        for wrong in [dict(commit_sha='b' * 40), dict(snapshot_sha256='0' * 64)]:
            self.assertEqual(self.preview(integration_controls=observed, **wrong)[0]['status'], 'not_run')
        for wrong in [dict(node='I_other'), dict(mode='negative_only'), dict(present=False)]:
            record = {**observed, **wrong}
            self.assertEqual(self.preview(integration_controls=record)[0]['status'], 'not_run')
        self.assertEqual(self.preview(integration_controls=observed)[0]['status'], 'passed')
        observed.update(passed=False, good='Fail', bad='Unrun')
        self.assertEqual(self.preview(integration_controls=observed)[0]['status'], 'failed')

    def test_committed_integration_missing_both_fixtures_is_diagnostic_only(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / 'chip'
            _init_chip_repo(root)
            plan = json.loads((root / 'governance/plan.json').read_text())
            plan['integration_gate'] = dict(self.gate, node='I_top')
            _commit(root, {'governance/plan.json': json.dumps(plan), 'verify/top.py': '# fixture oracle'})
            report = diagnose(root)
            self.assertFalse(report['can_promote'])
            self.assertEqual(report['status'], 'DIAGNOSTIC_ONLY')
            top, = [r for r in report['controls'] if r['scope'] == 'whole_integration']
            self.assertEqual(top['work'], 'I_top')
            self.assertEqual(top['missing'], ['good', 'bad'])
            self.assertGreaterEqual(report['control_summary']['unimplemented'], 1)
            self.assertEqual(report['signoff_plots']['status'], 'not_configured')

    def test_negative_only_does_not_claim_a_positive_measurement(self):
        self.gate.update(pre_hg1_control_mode='negative_only')
        self.files['verify/fixtures/I_main/bad/design'] = b'invalid'
        self.assertEqual(self.preview()[0]['issues'], ['missing_negative_only_reason'])
        self.gate.update(pre_hg1_negative_only_reason='physical implementation due later')
        observed = dict(node='I_main', mode='negative_only', present=True, configured=True,
                        good='Deferred (negative_only)', bad='Fail', passed=True)
        row = self.preview(integration_controls=observed)[0]
        self.assertEqual(row['required'], ['bad'])
        self.assertEqual(row['observed'], {'bad': 'Fail'})
        self.assertEqual(row['status'], 'passed')
        self.plan['dag']['integration_nodes'].append('I_other')
        self.assertIn('ambiguous_integration_node', self.preview()[0]['issues'])

    def test_whole_work_coupled_failure_and_missing_oracle(self):
        self.plan = dict(subagent_tasks={'W': {}}, atomic_gates={'W': self.gate})
        for variant in ['good', 'bad']:
            self.files[f'verify/fixtures/W/{variant}/design'] = variant.encode()
        record = dict(results={'W': dict(good='Pass', bad='Fail')}, failures=['W'], passed=False)
        self.assertEqual(self.preview(oracle_controls=record)[0]['status'], 'failed')
        del self.files['verify/top.py']
        self.assertEqual(self.preview(oracle_controls=record)[0]['status'], 'unimplemented')
        del self.files['verify/fixtures/W/bad/design']
        self.assertEqual(_control_summary(self.preview())['missing_fixtures'], 1)

    def test_plots_are_optional_and_use_the_frozen_plan_validator(self):
        self.assertEqual(_plot_inventory(self.plan)['status'], 'not_configured')
        self.gate.update(node='I_main')
        plot = dict(id='INL', title='INL', plot_type='line', node='I_main', check='a', block='DAC',
                    metric='inl', unit='LSB', x_axis='code', y_axis='INL', x_range=[0, 3], y_range=[0, 4],
                    x_scale='linear', y_scale='linear', conditions=['tt', 'ss'], sweep_conditions='two corners',
                    spec_overlay='limit', required=True, direction='max', limit=2, x_points=[0, 1, 2, 3])
        self.plan.update(signoff_plot_plan={'schema': 'prism.plot-plan/v1', 'plots': [plot]})
        report = _plot_inventory(self.plan)
        self.assertEqual(report['required'], ['INL'])
        self.assertEqual(report['plots'][0]['conditions'], ['tt', 'ss'])
        self.assertEqual(report['plots'][0]['x_range'], [0, 3])
        del plot['x_points']
        self.assertEqual(_plot_inventory(self.plan)['status'], 'invalid')


class InterviewSummaryTests(unittest.TestCase):
    def test_latest_active_answer_first_and_omission_visible_without_original_text(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            chip = root / 'chip'
            _init_chip_repo(chip)
            path = root / 'intent.json'
            path.write_text(json.dumps(_sample_intent()), encoding='utf-8')
            dim = 'pvt_mc_verification_scope'

            def turn(**kwargs):
                return run_interview_turn(path, chip_root=chip, log_path=root / 'turns.jsonl', **kwargs)

            first = turn(dimension=dim, answer='obsolete')
            turn(dimension=dim, answer='keep')
            turn(dimension=dim, answer='latest', supersedes=first['decision_id'])
            self.assertEqual(json.loads(path.read_text())['dimensions'][dim]['summary'], 'latest / keep')
            clean = turn(action='export')['exported_intent']
            self.assertEqual(clean['dimensions'][dim]['summary'], 'latest / keep')
            self.assertNotIn('obsolete', str(clean['decision_provenance']))
            long = turn(dimension=dim, answer='X' * 300 + ' private suffix')
            new = turn(dimension=dim, answer='new answer')
            for report in [long, new, turn(action='status'), turn(action='export')]:
                self.assertIn(dim, report['summary_truncated_dimensions'])
                self.assertIn('answer_ledger.jsonl', format_interview_report_text(report))
                self.assertNotIn('private suffix', str(report))
            summary = turn(action='export')['exported_intent']['dimensions'][dim]['summary']
            self.assertTrue(summary.startswith('new answer / X'))
            self.assertLessEqual(len(summary), 300)
            self.assertIn('private suffix', (root / 'answer_ledger.jsonl').read_text(encoding='utf-8'))

    def test_supersession_across_dimensions_removes_old_summary(self):
        intent = _sample_intent()
        old = 'pvt_mc_verification_scope'
        intent['dimensions'][old]['summary'] = 'retracted'
        answers = [dict(decision_id='DEC-01', dimension=old, answer='retracted'),
                   dict(decision_id='DEC-02', dimension='resource_abort_policy', answer='revised', supersedes='DEC-01')]
        self.assertEqual(export_clean_intent(intent, answers)['dimensions'][old]['summary'], '')
