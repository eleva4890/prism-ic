"""HG1 risk review, display and diagnostic boundaries. Only disposable Git projects."""
import os
from itertools import product
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core.review_facts import review_dissent
from prism_core.schemas import validate_structured_output
from prism_runtime.hg1_precheck import diagnose
from prism_runtime.i18n import display_language
from prism_runtime.pre_hg1_bundle import compile_hg1_pdr_bundle
from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
from prism_runtime.review_html import compile_review_html
from prism_runtime.review_layout import compose
from prism_runtime.review_prose import condition_summary, text
from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent
from tests.test_pre_hg1_split import _commit, _fixtures


def sample(root):
    intent = _sample_intent()
    intent['tradeoff_hierarchy']['frozen_at_hg1'][-1] = 'Work trial limits'
    rp = _build_ralplan_from_evidence(intent, run_ralplan_evidence_pass(root))
    rp['iterations'][0]['critic_review'].update(
        verdict='REJECT', rationale='起動時の余裕を再確認してください。',
        p0_loopholes=[dict(id='C7', scope='PLL', summary='低電圧での起動は未確認')])
    rp['reconsideration'] = 'not_run'
    return compile_hg1_pdr_bundle(root=root, intent_spec=intent, ralplan=rp)


def pages(root):
    bundle = sample(root)
    summary, manifest = bundle['ssot'], bundle['manifest']
    summary['unconfirmed_items'] = [dict(obligation_id=f'A{i}', summary=f'Proposal-{i:02d}') for i in range(17)]
    rule = dict(node='W_PLL', check='startup', domain={'corner': ['tt','ff','ss']},
                conditions={str(i): dict(corner=p, mV=v, degC=t)
                            for i,(p,v,t) in enumerate(product(('tt','ff','ss'),(1080,1320),(-40,85)))},
                exclusions=[dict(point=dict(load='CL[2]'), reason='別負荷で確認 < 1 pF')])
    contract = dict(requirements={'R1':rule}, obligations=[])
    for model in (manifest, dict(manifest, design_contract=contract)):
        md = compose(summary, model, 'Synthetic source', {})
        yield md, compile_review_html('HG1', md, {}, model, ssot=summary)


class RiskReview(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/'chip'
        self.commit = _init_chip_repo(self.root)

    def test_role_scoped_ids_and_human_decision(self):
        rp = _build_ralplan_from_evidence(_sample_intent(), run_ralplan_evidence_pass(self.root))
        rp.update(prior_issue_ids=['C7'], prior_issues=[dict(id='C7', scope='PLL', summary='risk')])
        first = rp['iterations'][0]
        first['challenger_review'].update(verdict='REVISE', kickoff_blockers=['swing'])
        first['critic_review'].update(verdict='REJECT', prior_issue_reviews=[
            dict(issue_id='C7', disposition='needs_human', reason='risk', evidence_ref='walking_skeleton_evidence.l1_passed')])
        ch = dict(first['challenger_review'], prior_issue_reviews=[])
        answer = dict(issue_id='challenger:1:1', disposition='unresolved',
                      reason='needs measurement', evidence_ref='walking_skeleton_evidence.l1_passed')
        ch.update(prior_issue_reviews=[answer], kickoff_blockers=['swing remains'])
        rp['iterations'].append(dict(first, iteration=2, challenger_review=ch))
        issues = review_dissent(rp, False)
        self.assertEqual(issues[0]['issue_id'], 'critic:0:C7')
        self.assertEqual(issues[1]['review_reply'], answer)
        self.assertNotEqual(issues[0]['state'], 'resolved')
        interrupted = dict(rp, iterations=[first], reconsideration='interrupted',
                           interruption=dict(iteration=2, challenger_review=dict(ch, prior_issue_reviews=[
                               dict(answer, disposition='resolved', evidence_ref='walking_skeleton_evidence.l1_passed')])))
        self.assertNotEqual(review_dissent(interrupted, False)[1]['state'], 'resolved')
        context = dict(prior_issue_ids=['challenger:1:1'], current=first)
        for rows in ([dict(answer, issue_id='C7')], [dict(answer, issue_id='critic:0:C7')],
                     [answer, answer], [dict(answer, disposition='resolved', evidence_ref='not.found')]):
            invalid = validate_structured_output('challenger_review', dict(ch, prior_issue_reviews=rows),
                                                 review_context=context)
            self.assertIn('prior_reference_error', [e['code'] for e in invalid['errors']])
        bundle = sample(self.root)
        self.assertTrue(bundle['ssot']['freeze_allowed'])
        self.assertEqual(bundle['manifest']['review_dissent_count'], 1)

    def test_proposals_follow_decision_and_anchors_are_stable(self):
        for language in ('ja','en'):
            with self.subTest(language=language), display_language(language):
                for i,(md,html) in enumerate(pages(self.root)):
                    for name in ('summary','architecture','feasibility','requirements','dissent','decision'):
                        self.assertEqual(md.count(f'<a id="sec-{name}"></a>'), 1)
                        self.assertIn(f'id="sec-{name}"', html)
                    for href in re.findall('href="#(sec-[a-z]+)"', html):
                        self.assertIn(f'id="{href}"', html)
                    if i:
                        summary, detail = md.split('<a id="sec-contract"></a>')
                        self.assertIn('低電圧での起動は未確認', summary)
                        self.assertIn('17', summary)
                        self.assertNotIn('Proposal-', summary)
                        for j in range(17):
                            self.assertIn(f'Proposal-{j:02d}', detail)
                        self.assertNotIn('{"corner"', detail)
                        self.assertIn('別負荷で確認', detail)
                        self.assertIn('CL[2]', __import__('html').unescape(html))
                        self.assertIn(' × ', detail)

    def test_sparse_conditions_and_escaped_text(self):
        points = {'A': {'P':'tt','V':1}, 'B':{'P':'ss','V':2}}
        self.assertNotIn(' × ', condition_summary(points))
        self.assertNotIn('<', text('<img src=x>'))
        self.assertNotIn('|', text('a|b'))
        self.assertNotIn('［', text('CL[0]'))

    def test_preparation_and_single_control_are_non_promotable(self):
        fixtures = {k:v for k,v in _fixtures().items() if 'checks/' not in k or '/drc/' in k}
        from tests.test_chip_mode import _install_stub_sky130_toolchain
        tools, pdk = _install_stub_sky130_toolchain(self.root, self.root.parent)
        env = patch.dict(os.environ, PRISM_TOOLS_BASE=str(tools), PRISM_PDK_BASE=str(pdk))
        env.start()
        self.addCleanup(env.stop)
        head = _commit(self.root, fixtures)
        (self.root/'governance/plan.json').write_text('{}')
        with patch('prism_runtime.hg1_precheck.check_toolchain', side_effect=AssertionError):
            read = diagnose(self.root, intent=_sample_intent())
        self.assertFalse(read['can_promote'])
        self.assertIn('governance/plan.json', read['input']['different_worktree_inputs'])
        self.assertEqual(read['input']['commit_sha'], head)
        self.assertEqual(diagnose(self.root, work='W_digital', check='lvs')['status'], 'UNIMPLEMENTED')
        from prism_runtime.oracle_isolation import isolate
        with patch('prism_runtime.oracle_isolation.isolate', wraps=isolate) as isolated:
            result = diagnose(self.root, work='W_digital', check='drc')
        self.assertGreaterEqual(isolated.call_count, 2)
        self.assertFalse(result['can_promote'])
        self.assertEqual(result['status'], 'DIAGNOSTIC_PASS', result)
        self.assertEqual(run_ralplan_evidence_pass(self.root)['status'], 'MECHANICAL_BLOCKED')

    def test_work_process_failure_is_not_an_unimplemented_design(self):
        from prism_runtime.oracle_cpu import OracleExecutionError
        from subprocess import TimeoutExpired
        _commit(self.root, _fixtures())
        for exc in [TimeoutExpired('probe', 1), OracleExecutionError('cleanup unknown')]:
            with self.subTest(exc=exc), patch('prism_runtime.pre_hg1_runner._execute_work_in_isolated_scratch',
                                              side_effect=exc):
                report = run_ralplan_evidence_pass(self.root)
                self.assertEqual(report['status'], 'MECHANICAL_BLOCKED')
                self.assertEqual(report['blocked_reasons'][0]['code'], 'WORK_PROBE_INTERRUPTED')

    def test_no_measurement_on_feasibility_process_failure(self):
        _commit(self.root, {'verify/run_feasibility.py':'raise SystemExit(7)'})
        report = run_ralplan_evidence_pass(self.root)
        self.assertEqual(report['status'], 'MECHANICAL_BLOCKED')
        self.assertEqual(report['blocked_reasons'][0]['code'], 'FEASIBILITY_ORACLE_ERROR')
        preview = diagnose(self.root, evidence=report)
        self.assertFalse(preview['can_promote'])
        self.assertEqual(preview['reported_evidence']['reported_status'], 'MECHANICAL_BLOCKED')
        other = diagnose(self.root, evidence=dict(report, commit_sha='a'*40))
        self.assertEqual(other['reported_evidence'], {'status': 'unmatched'})

    def test_dac_guide_selects_real_tests_without_running_eda(self):
        base = Path(__file__).resolve().parents[1]
        for f in (base/'adapters/undine').glob('README*.md'):
            folder, name = re.search(r'discover -s (\w+) -p (test_dac\.py)', f.read_text()).groups()
            suite = unittest.TestLoader().discover(str(base/folder), pattern=name)
            self.assertGreater(suite.countTestCases(), 0)
            self.assertNotIn('_FailedTest', repr(suite))
