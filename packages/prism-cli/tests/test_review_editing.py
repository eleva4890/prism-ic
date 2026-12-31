"""Check the reader's decision sheet against the existing signed and measured inputs."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.hg2_dossier import build_manifest
from prism_runtime.review_decision import actions, editorial_fields, kickoff, results
from prism_runtime.review_html import compile_review_html
from prism_runtime.review_layout import compose
from prism_runtime.review_sheet import evaluate_signoff_ssot
from test_hg2_dossier import MODELS, _audit
from test_human_review import review_layer


class DecisionReadingTests(unittest.TestCase):
    def test_blocked_attempts_and_verified_measurements(self):
        audit = _audit()
        m = build_manifest(review_layer(worst='38.5'), audit, MODELS)
        s = evaluate_signoff_ssot(
            m, audit, attempt_budget={'used': 3, 'max': 3},
            coverage=[dict(test='PVT', planned=45, executed=9, failed=0),
                      dict(test='MC', planned=1000, executed=0, failed=0)])
        before = deepcopy((m, s['allowed_actions'], s['evidence_graph']))
        md = compose(s, m, '原記録末尾', {}, audit=audit)
        page = compile_review_html('example', md, {}, m, ssot=s)
        for doc in [md.split('## 1. ')[0], page]:
            for part in ['テープアウトできない理由', '38.5°', '11.5°不足', '50°以上', '未実行 36条件',
                         '全1,000回が未実行', '3回中3回を使用済み', '追加試行の承認が必要', '#measurements']:
                self.assertIn(part, doc)
            self.assertNotIn('✓', doc)
        self.assertEqual(before, (m, s['allowed_actions'], s['evidence_graph']))
        for mode in ['decision', 'engineering', 'audit']:
            self.assertIn('data-mode="' + mode + '"', page)
        self.assertIn('原記録末尾', page)

    def test_editorial_scope_is_optional_bound_and_literal(self):
        audit = _audit()
        m = build_manifest(review_layer(), audit, MODELS)
        s = evaluate_signoff_ssot(m, audit)
        before = deepcopy((m, s))
        note = dict(gate='HG2', candidate_id=m['candidate_id'], project=m['project'],
                    worktree_ref=m['worktree_ref'], epoch=m['parent_hg1']['epoch'],
                    decision_context='対象候補のみ', applicability='SSを除く',
                    counterevidence='未評価の温度', reconsider_if='<script>badIdea()</script>')
        with TemporaryDirectory() as folder:
            f = Path(folder) / 'notes.json'
            f.write_text(json.dumps(note))
            md = compose(s, m, '末尾', {}, audit=audit, review_notes=f)
            page = compile_review_html('example', md, {}, m, ssot=s)
            self.assertNotIn('<script>badIdea()', page)
            for part in ['編集者の補足', '対象候補のみ', 'SSを除く', '未評価の温度', '判断を見直す条件']:
                self.assertIn(part, md)
            f.write_text(json.dumps(dict(note, candidate_id='different')))
            self.assertNotIn('SSを除く', compose(s, m, '末尾', {}, audit=audit, review_notes=f))
            self.assertTrue(s['reader']['warnings'])
        s.pop('reader')
        self.assertEqual(before, (m, s))
        self.assertFalse(editorial_fields(dict(reconsider_if=['invalid'])))

    def test_permission_and_acceptance_are_not_the_same_count(self):
        state = dict(mechanical='passed', recommendation='dissent', oracle='not_requested')
        view = dict(trace=[], diff={'rows': [{'id': str(i)} for i in range(42)]},
                    condition_notes={str(i): {'permission': '今回の審議のみ'} for i in range(42)})
        m = dict(review_dissent_count=15, owner_assumption_count=8)
        summary = '\n'.join(kickoff(view, dict(review_status=state), m))
        for part in ['機械検査は合格', '反対する意見', '検証器の独立監査は依頼していません', '計23件', '緩和42件', '今回の審議のみ']:
            self.assertIn(part, summary)
        del view['condition_notes']['41']
        self.assertNotIn('今回の審議のみ', '\n'.join(kickoff(view, dict(review_status=state), m)))

    def test_available_does_not_mean_approved(self):
        s = dict(allowed_actions={k: dict(label=k, available=True)
                                 for k in ('APPROVE_TAPEOUT', 'ECO_ROLLBACK_TO_HG1')})
        brief = actions(s, dict(required_waiver_ids=['W1']), brief=True)
        self.assertIn('例外の個別承認と署名が必要', brief)
        self.assertIn('反例を示し', brief)
        self.assertNotIn('承認済み', brief)

    def test_rounded_margin_is_not_exact_and_unreported_runs_are_not_zero(self):
        spec = dict(tier='hard', claim_status='Verified', margin_ppm=0, measured_str='1000001',
                    limit_str='1000000', name='freq', unit='Hz')
        s = dict(evidence_graph={'tables': {'specs': [spec]}}, tapeout_allowed=False,
                 coverage=[dict(test='MC', planned=1000)])
        lines = '\n'.join(results(s, {'layer0_ci': {}}))
        self.assertIn('実行数不明', lines)
        self.assertNotIn('基準値と同じ', lines)
        self.assertNotIn('全1,000回が未実行', lines)


    def test_interview_acknowledgement_is_separate(self):
        s = dict(review_status=dict(mechanical='pending', independent='incomplete'),
                 waivable_risks=[dict(code='INT-SKIPPED', summary='聞き取りを省略', impact='明示確認')])
        view = dict(trace=[], diff=None)
        md = '\n'.join(kickoff(view, s, dict(review_dissent_count=0)))
        self.assertIn('聞き取りを省略', md)
        self.assertIn('明示確認', md)
        self.assertNotIn('計1件', md)
        self.assertNotIn('監査は完了しました', md)

    def test_reviewer_alone_cannot_be_described_as_a_mechanical_failure(self):
        a = _audit(verdict='BLOCK', findings=[dict(id='F-P0', severity='P0', basis='counterexample', node='W_analog', category='Sanity',
                   evidence_ref='visuals/layout_top.png', summary='Suspected false positive', waiver_id=None)], waivers=[])
        m = build_manifest(review_layer(), a, MODELS)
        s = evaluate_signoff_ssot(m, a)
        self.assertFalse(s['tapeout_allowed'])
        self.assertEqual(s['mechanical_blocker_count'], 0)
        md = compose(s,m,'end',{},audit=a)
        self.assertIn('すべてのP0と例外',md)
        self.assertIn('開発を保留する',md)
        self.assertNotIn('必須条件を満たすまで承認できません',md)
        self.assertFalse(s['allowed_actions']['APPROVE_TAPEOUT']['available'])
