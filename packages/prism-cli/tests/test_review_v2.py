"""Owner review of complete, independent Pre-HG1 rounds."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.pre_hg1 import evaluate_pre_hg1_gate
from prism_runtime.pre_hg1_bundle import compile_hg1_pdr_bundle
from test_pre_hg1 import _init_chip_repo, _sample_intent, _build_ralplan_from_evidence, run_ralplan_evidence_pass


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.chip = Path(tmp.name) / 'chip'
        _init_chip_repo(cls.chip)
        cls.ev = run_ralplan_evidence_pass(cls.chip)
        cls.intent = _sample_intent()
        cls.plan = json.loads((cls.chip / 'governance/plan.json').read_text())
        cls.models = json.loads((cls.chip / 'prism.json').read_text())['models']

    def setUp(self):
        self.rp = _build_ralplan_from_evidence(self.intent, copy.deepcopy(self.ev))
        self.first = self.rp['iterations'][0]
        self.cr = self.first['critic_review']
        self.ch = self.first['challenger_review']

    def evaluate(self):
        return evaluate_pre_hg1_gate(intent_spec=self.intent, ralplan=self.rp, plan=self.plan,
                                     models=self.models, expected_snapshot_sha256=self.ev['snapshot_sha256'])

    def test_no_veto_and_coverage(self):
        self.cr.update(verdict='REJECT', rationale='x' * 600,
                       p0_loopholes=[dict(id='P1', scope='amp', summary='z' * 480, evidence_ref='absent')])
        self.first['planner_blueprint']['pre_mortem'] = []
        self.first['measured'] = {'oracle_controls': {'results': {
            'W_analog': {'bad': 'Fail', 'bad_failed_checks': ['drc_clean']}}}}
        self.rp['reconsideration'] = 'not_run'
        gate = self.evaluate()
        self.assertTrue(gate['freeze_allowed'])
        self.assertEqual(gate['review_dissent'][0]['reference_status'], 'missing')
        out = compile_hg1_pdr_bundle(root=self.chip, intent_spec=self.intent, ralplan=self.rp)
        self.assertTrue(out['ssot']['freeze_allowed'])
        self.assertEqual(out['manifest']['review_dissent_count'], 1)

    def test_skips_and_missing_oracle(self):
        for verdict in ('SKIPPED_CHALLENGER_REVISE', 'SKIPPED_INFEASIBLE'):
            self.cr['verdict'] = verdict
            with self.assertRaises(ValueError):
                self.evaluate()
        self.cr['verdict'] = 'APPROVE'
        self.rp['oracle_audit_requested'] = True
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_disappeared(self):
        second = copy.deepcopy(self.first)
        self.ch.update(verdict='REVISE', kickoff_blockers=['corner risk'])
        second['iteration'] = 2
        self.rp['iterations'].append(second)
        self.rp.update(selected_iteration=2, reconsideration='completed')
        with self.assertRaisesRegex(ValueError, 'planner must answer'):
            self.evaluate()
        self.rp['planner_responses'] = [dict(issue_id='challenger:1:1', response='deferred',
                                             explanation='Repeat corner sweep', evidence_ref='')]
        gate = self.evaluate()
        self.assertEqual(gate['review_dissent'][0]['state'], 'disappeared')
        self.assertTrue(gate['freeze_allowed'])

    def test_integration_node_and_unknown_controls(self):
        from prism_core.review_facts import negative_coverage
        from prism_core.schemas import export_json_schema, validate_schema_instance

        plan = copy.deepcopy(self.plan)
        plan['integration_gate'] = {'node': 'I_top', 'required_checks': ['top_lvs']}
        bp = self.first['planner_blueprint']
        bp['pre_mortem'][0]['mitigation_ref'] = {'kind': 'work_check', 'work': 'I_top', 'target': 'top_lvs'}
        schema = export_json_schema('planner_blueprint', plan=plan)
        self.assertEqual(validate_schema_instance(schema, bp), [])
        self.plan = plan
        self.assertTrue(self.evaluate()['freeze_allowed'])
        bp['pre_mortem'][0]['mitigation_ref']['target'] = 'absent'
        self.assertFalse(self.evaluate()['freeze_allowed'])
        rows = negative_coverage(plan, {'results': {'W_analog': {'checks': {
            'drc': {'bad': 'Pass', 'failed_checks': []}}}}})
        self.assertEqual(rows[0]['not_observed'], ['drc'])
        self.assertIn('lvs', rows[0]['unknown'])

    def test_closures(self):
        check = self.plan['atomic_gates']['W_analog']['required_checks'][0]
        self.cr['hg2_closure_items'] = [
            dict(id='T1', node='L1 and verify controls', check='negative controls', summary='not in plan', rationale='review'),
            dict(id='T2', node='W_analog', check=check, summary='keep', rationale='review')]
        gate = self.evaluate()
        self.assertEqual([item['id'] for item in gate['hg2_closure_items']], ['T2'])
        self.assertEqual(gate['unconfirmed_items'][0]['id'], 'T1')

    def test_v1_or_renamed_v1_never_accepted(self):
        self.rp['schema'] = 'prism.ralplan/v1'
        self.rp['status'] = 'REVIEW_COMPLETE'
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_failed_controls_block_even_with_a_passing_dag(self):
        for bad in [dict(l1_controls_passed=False), dict(oracle_controls_passed=False),
                    dict(integration_controls_present=True, integration_controls_passed=False),
                    dict(integration_controls_present=True)]:
            self.setUp()
            self.first['walking_skeleton_evidence'].update(bad)
            gate = self.evaluate()
            self.assertFalse(gate['freeze_allowed'])
            self.assertIn('BLK-SKEL-CONTROLS', [b['code'] for b in gate['hard_blockers']])

    def test_resolution_must_use_external_current_facts(self):
        self.test_disappeared()
        ch = self.rp['iterations'][1]['challenger_review']
        answer = dict(issue_id='challenger:1:1', disposition='resolved', reason='Current fixture', evidence_ref='')
        ch['prior_issue_reviews'] = [answer]
        self.rp['iterations'][1]['measured'] = {'oracle_controls': {
            'fake': {}, 'results': {'W_analog': {'good': 'Pass', 'bad': 'Fail', 'bad_failed_checks': []}}}}
        self.first['measured'] = copy.deepcopy(self.rp['iterations'][1]['measured'])
        for ref in ('measured.oracle_controls.fake', 'measured.oracle_controls.results.W_analog.unknown',
                    'challenger_review.prior_issue_reviews.0.reason',
                    '/challenger_review/prior_issue_reviews/0/evidence_ref', 'planner_blueprint.missing'):
            answer['evidence_ref'] = ref
            with self.assertRaisesRegex(ValueError, 'unbound'):
                self.evaluate()
        answer['evidence_ref'] = 'measured.oracle_controls.results.W_analog.bad_failed_checks'
        self.assertEqual(self.evaluate()['review_dissent'][0]['state'], 'resolved')
        answer['evidence_ref'] = 'walking_skeleton_evidence.l1_passed'
        self.assertEqual(self.evaluate()['review_dissent'][0]['state'], 'resolved')

    def test_interrupted_closure_is_only_advisory(self):
        self.ch.update(verdict='REVISE', kickoff_blockers=['concern'])
        later = copy.deepcopy(self.ch)
        later.update(kickoff_blockers=['new concern'], hg2_closure_items=[
            dict(id='X', node='W_analog', check='drc', summary='D', rationale='Safety')])
        self.rp.update(reconsideration='interrupted', interruption=dict(iteration=2, reason='model_timeout',
                       snapshot_sha256=self.first['snapshot_sha256'], challenger_review=later))
        out = self.evaluate()
        self.assertEqual([row['state'] for row in out['review_dissent']], ['unresolved', 'interrupted'])
        self.assertEqual(out['hg2_closure_items'], [])
        self.assertEqual(out['unconfirmed_items'][0]['id'], 'X')
        self.rp['interruption']['reason'] = 'total_time_cap'
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_owner_acceptance_and_text_bounds(self):
        from prism_runtime.confirmation import _review_answer
        self.cr.update(verdict='REJECT', rationale='長' * 1024, p0_loopholes=[
            dict(id='X', scope='review', summary='長' * 1024)])
        gate = self.evaluate()
        from prism_core.review_facts import manifest_review
        card = dict(action='Approve', **manifest_review(gate))
        answer = dict(confirm=True, feedback={})
        for extra in ({}, {'accept_review_dissent': '0' * 64}):
            with self.assertRaisesRegex(ValueError, 'acceptance'):
                _review_answer(card, {**answer, **extra})
        _review_answer(card, dict(**answer, accept_review_dissent=card['review_dissent_sha256']))
        _review_answer(dict(card, action='Reject'), answer)
        _review_answer(dict(card, review_dissent_count=0), answer)
        self.cr['rationale'] += '長'
        with self.assertRaises(ValueError):
            self.evaluate()
        self.cr['rationale'] = 'risk'
        self.cr['p0_loopholes'][0]['summary'] += '長'
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_oracle_reuse_does_not_duplicate_or_erase_advice(self):
        self.rp.update(oracle_audit_requested=True, reconsideration='completed', selected_iteration=2)
        self.first['oracle_audit_review'] = dict(
            snapshot_sha256=self.first['snapshot_sha256'], model=self.cr['model'],
            verify_tree_sha256=self.first['walking_skeleton_evidence']['oracle_tree_sha256'],
            verdict='FINDINGS', rationale='Review', adversarial_checks_summary='Review',
            findings=[dict(id='O', severity='P1', target_file='verify/run_work.py',
                           loophole='wrong DUT', required_bad_fixture='swap')])
        self.rp['planner_responses'] = [dict(issue_id='oracle:1:O', response='deferred',
                                            explanation='requires verify change', evidence_ref='')]
        self.rp['iterations'].append(dict(copy.deepcopy(self.first), iteration=2))
        self.assertEqual(len(self.evaluate()['review_dissent']), 1)
        self.rp['iterations'][1]['walking_skeleton_evidence']['l1_passed'] = False
        with self.assertRaisesRegex(ValueError, 'measurements changed'):
            self.evaluate()

    def test_critic_limits_preserve_ballots_and_handoff(self):
        from prism_core.schemas import validate_structured_output
        long_text = '長' * 1023 + '尾'
        issue = dict(id='C', scope='W', summary=long_text)
        self.cr.update(verdict='REJECT', rationale=long_text, p0_loopholes=[issue],
                       p1_findings=[dict(id='P1', scope='W', summary='軽' * 480)])
        self.assertTrue(validate_structured_output('critic_review', self.cr)['valid'])
        self.rp.update(prior_issue_ids=['prior'], prior_issues=[dict(issue, id='prior')])
        self.cr['prior_issue_reviews'] = [dict(issue_id='prior', disposition='unresolved',
                                               evidence_ref='walking_skeleton_evidence.l1_passed', reason='review')]
        before = compile_hg1_pdr_bundle(root=self.chip, intent_spec=self.intent, ralplan=self.rp)
        self.assertEqual([d['summary'] for d in before['ssot']['review_dissent']], [long_text] * 2)
        self.assertIn(long_text, before['review_md'])
        issue['summary'] = long_text[:-1] + '終'
        after = compile_hg1_pdr_bundle(root=self.chip, intent_spec=self.intent, ralplan=self.rp)
        self.assertNotEqual(before['manifest']['review_dissent_sha256'], after['manifest']['review_dissent_sha256'])
        for row, field in [(issue, 'summary'), (self.cr, 'rationale'), (self.cr['p1_findings'][0], 'summary')]:
            row[field] += '超'
            self.assertFalse(validate_structured_output('critic_review', self.cr)['valid'])
            with self.assertRaises(ValueError):
                self.evaluate()
            row[field] = row[field][:-1]

    def test_kickoff_comparison_preserves_absence_and_binding_scope(self):
        from prism_core.review_facts import kickoff_comparison
        graph = {'works': {'W_a': {'bind_upstream_works': []},
                           'W_b': {'upstream_works': ['W_a'], 'bind_upstream_works': []},
                           'W_c': {'bind_upstream_works': ['W_a', 'W_b']}, 'W_d': {}}}
        contract = {'kickoff_requirement': 'W_b consumes W_a at kickoff', 'must': {'limit': 10},
                    'interfaces': ['W_a to W_b'], 'ports': {'W_a': ['out']}}
        plan = {'atomic_gates': {w: {} for w in ('W_a', 'W_b', 'W_c', 'W_d', 'W_e')}}
        info = kickoff_comparison(plan, graph, contract, self.intent)
        self.assertEqual(info['contract'], contract)
        self.assertEqual(info['non_negotiable'], self.intent['tradeoff_hierarchy']['non_negotiable'])
        self.assertEqual(info['hard_specs'], [s for s in self.intent['specifications'] if s['tier'] == 'hard'])
        a, b, c, d, e = info['upstream']
        self.assertEqual([r['receipt_inputs'] for r in (a, b, c, d, e)],
                         [[], [], ['W_a.@design', 'W_b.@design'], None, None])
        self.assertEqual([r['state'] for r in (a, b, c, d, e)],
                         ['none', 'none', 'declared', 'unavailable', 'unavailable'])
        self.assertIsNone(kickoff_comparison(plan, None, None, None)['hard_specs'])

    def test_approved_review_still_shows_owner_comparison(self):
        self.assertEqual(self.cr['verdict'], 'APPROVE')
        ev = run_ralplan_evidence_pass(self.chip, intent_spec=self.intent)
        bundle = compile_hg1_pdr_bundle(root=self.chip, intent_spec=self.intent, ralplan=self.rp)
        self.assertTrue(bundle['ssot']['freeze_allowed'])
        self.assertEqual(bundle['manifest']['review_dissent_count'], 0)
        for output in (bundle['review_html'], bundle['review_md']):
            self.assertIn('上流設計ハッシュ', output)
            self.assertIn('Worst-Corner Headroom', output)
            for row in ev['kickoff_comparison']['upstream']:
                self.assertIn(row['work'], output)
                for key in row['receipt_inputs']:
                    self.assertIn(key, output)

    @staticmethod
    def assumption(n=0, accepted=False, verify=False):
        return dict(id=f'PRE_{n}', scope='Top', summary=f'Owner choice {n}', accepted_at_hg1=accepted,
                    must_verify_in_work=verify)

    def test_owner_flags_and_unsigned_acceptance(self):
        from prism_runtime.confirmation import _review_answer
        from prism_core.review_facts import manifest_review
        for a in (True, False):
            for v in (True, False):
                self.first['planner_blueprint']['assumptions_and_exclusions'] = [self.assumption(0, a, v)]
                gate = self.evaluate()
                self.assertTrue(gate['freeze_allowed'])
                card = dict(action='Approve', **manifest_review(gate))
                self.assertEqual(len(gate.get('owner_assumptions', [])), int(not (a or v)))
                self.assertEqual('review_acceptance_sha256' in card, not (a or v))
                if a or v:
                    _review_answer(card, dict(confirm=True, feedback={}))
                    continue
                self.assertEqual(gate['overall_status'], 'READY_WITH_ASSUMPTIONS')
                for wrong in ({}, dict(accept_review_dissent=card['review_dissent_sha256'])):
                    with self.assertRaisesRegex(ValueError, 'acceptance'):
                        _review_answer(card, dict(confirm=True, feedback={}, **wrong))
                _review_answer(card, dict(confirm=True, feedback={}, accept_review_dissent=card['review_acceptance_sha256']))
                gate['owner_assumptions'][0]['summary'] = 'tampered'
                self.assertNotEqual(card['review_acceptance_sha256'], manifest_review(gate)['review_acceptance_sha256'])

    def test_ble_shape_and_multiple_owner_requests(self):
        self.ch.update(verdict='REVISE', kickoff_blockers=[f'concern {n}' for n in range(6)])
        self.rp['reconsideration'] = 'not_run'
        for n in (1, 6):
            self.first['planner_blueprint']['assumptions_and_exclusions'] = [self.assumption(i) for i in range(n)]
            bundle = compile_hg1_pdr_bundle(root=self.chip, intent_spec=self.intent, ralplan=self.rp)
            self.assertTrue(bundle['ssot']['freeze_allowed'])
            self.assertEqual(bundle['manifest']['owner_assumption_count'], n)
            self.assertEqual(bundle['manifest']['review_dissent_count'], 6)
            for output in (bundle['review_html'], bundle['review_md']):
                self.assertIn(f'一括裁定対象　{6+n}件', output)
                self.assertIn(f'Owner choice {n-1}', output)

    def test_owner_requests_survive_revision_or_interruption(self):
        self.first['planner_blueprint']['assumptions_and_exclusions'] = [self.assumption(i) for i in range(4)]
        second = copy.deepcopy(self.first)
        second['iteration'] = 2
        bp = second['planner_blueprint']
        bp['assumptions_and_exclusions'] = [self.assumption(), self.assumption(1, True),
                                           dict(self.assumption(2), scope='other'), self.assumption(4)]
        self.rp['iterations'].append(second)
        self.rp.update(selected_iteration=2, reconsideration='completed')
        rows = self.evaluate()['owner_assumptions']
        self.assertEqual(len(rows), 6)
        self.assertEqual([x['iteration'] for x in rows[0]['occurrences']], [1, 2])
        self.assertEqual([x['selected_state'] for x in rows[:4]], ['pending', 'accepted', 'changed', 'removed'])
        self.rp['iterations'].pop()
        self.rp.update(selected_iteration=1, reconsideration='interrupted', interruption=dict(
            reason='model_timeout', iteration=2, snapshot_sha256=self.first['snapshot_sha256'], planner_blueprint=bp))
        gate = self.evaluate()
        self.assertEqual(gate['selected_iteration'], 1)
        self.assertEqual(len(gate['owner_assumptions']), 6)
        self.assertTrue(gate['owner_assumptions'][-1]['occurrences'][0]['interrupted'])
        bp['assumptions_and_exclusions'][0]['accepted_at_hg1'] = 'false'
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_same_id_in_one_plan_is_not_a_graph_collision(self):
        a = self.assumption()
        b = dict(a, summary='**untrusted** <script>')
        self.first['planner_blueprint']['assumptions_and_exclusions'] = [a, b, a]
        bundle = compile_hg1_pdr_bundle(root=self.chip, intent_spec=self.intent, ralplan=self.rp)
        self.assertEqual(bundle['ssot']['overall_status'], 'READY_WITH_ASSUMPTIONS')
        self.assertEqual(bundle['manifest']['owner_assumption_count'], 2)
        self.assertIn('**untrusted** &lt;script&gt;', bundle['review_html'])
        self.assertNotIn('**untrusted** <script>', bundle['review_html'])
        self.first['walking_skeleton_evidence']['oracle_controls_passed'] = False
        gate = self.evaluate()
        self.assertFalse(gate['freeze_allowed'])
        self.assertEqual(len(gate['owner_assumptions']), 2)

    def test_critic_citations_are_distinct_from_resolution_evidence(self):
        from prism_core.review_facts import resolve_reference
        from prism_core.review_references import display_reference
        it = dict(planner_blueprint={'options': [{'id': 'opt'}]},
                  oracle_audit_review={'findings': [{'id': 'ORC-02', 'file.name': 'verify'}]},
                  review_material={'kickoff_comparison': {'upstream': [{'receipt_inputs': []}]},
                                   'decision_context': {'search_settings': {}},
                                   'constraints': {'governance/contract.json': {'verification': {}}},
                                   'measured': {'negative_coverage': [{'failed': []}, {'failed': ['DRC']}]}})
        for ref, status in [
            ('/measured/negative_coverage/0/failed', 'present'),
            ('/decision_context/search_settings; /constraints/governance~1contract.json/verification', 'present'),
            ('/facts/measured/negative_coverage/0/failed', 'present'),
            ('measured.negative_coverage[0,1].failed', 'present'),
            ('blueprint.options[0] / measured.negative_coverage', 'present'),
            ('kickoff_comparison.upstream[0] vs blueprint.options', 'present'),
            ('not a path vs blueprint.options', 'malformed'),
            ('/oracle_audit_review/findings/0/file.name', 'present'),
            ('oracle_audit_review.findings[ORC-02] (verify/check.py); blueprint.options.0', 'present'),
            ('kickoff_comparison.upstream[0].receipt_inputs; unknown.path', 'partial'),
            ('measured.negative_coverage[0]; concerns remain', 'partial'),
            ('oracle_audit_review.findings[ORC-03]', 'missing'),
            ('not a path', 'malformed'), ('/a~3b', 'malformed'), ('', 'unspecified')]:
            with self.subTest(ref=ref):
                self.assertEqual(display_reference(it, ref, None)['reference_status'], status)
        it['oracle_audit_review']['findings'].append({'id': 'ORC-02'})
        self.assertEqual(display_reference(it, 'oracle_audit_review.findings[ORC-02]', None)['reference_status'],
                         'malformed')
        for ref in ('/decision_context/search_settings', 'measured.negative_coverage.0.failed', 'kickoff_comparison.upstream.0',
                    'review_material.measured.negative_coverage.0', 'challenge.verdict'):
            self.assertFalse(resolve_reference(it, ref))
        for incomplete in ({}, {'review_material': {'kickoff_comparison': None}}, {'iteration': 0}):
            self.assertEqual(display_reference(incomplete, 'kickoff_comparison.upstream', None)['reference_status'],
                             'unavailable')

    def test_reference_text_and_results_survive_dossier(self):
        ref = 'measured.negative_coverage[0].failed; no such path'
        self.first['measured'] = dict(oracle_controls={'results': {}})
        self.cr.update(verdict='REJECT', p0_loopholes=[dict(id='C', scope='Top', summary='review', evidence_ref=ref)])
        b = compile_hg1_pdr_bundle(root=self.chip, intent_spec=self.intent, ralplan=self.rp)
        self.assertIsInstance(self.evaluate()['negative_coverage'], list)
        self.assertEqual(self.evaluate()['negative_coverage'], b['ssot']['negative_coverage'])
        issue = b['ssot']['review_dissent'][0]
        self.assertEqual(issue['evidence_ref'], ref)
        self.assertEqual([r['status'] for r in issue['reference_checks']], ['present', 'malformed'])
        self.assertIn('一部確認済み', b['review_html'])
        self.assertTrue(b['ssot']['freeze_allowed'])
