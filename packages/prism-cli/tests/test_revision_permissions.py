"""Exact, untruncated relaxation approvals for generic chip plans and verification files."""
import json
import unittest

from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff


def changes(before, after, path='governance/plan.json'):
    def files(value):
        if value is None:
            return {}
        return {path: value if isinstance(value, bytes) else json.dumps(value).encode()}

    return compute_pre_hg1_condition_diff(files(before), files(after), full=True)['relaxations']


class PermissionTests(unittest.TestCase):
    def test_effective_gate_and_attempt_limits(self):
        ig = 'integration_gate'
        mode = 'pre_hg1_control_mode'
        for default in [{}, {mode: 'full'}]:
            self.assertTrue(changes({ig: default}, {ig: {mode: 'negative_only'}}))
        self.assertFalse(changes({ig: {mode: 'full'}}, {ig: {}}))
        self.assertFalse(changes({ig: {mode: 'negative_only'}}, {ig: {}}))
        self.assertFalse(changes({ig: {mode: 'negative_only', 'pre_hg1_negative_only_reason': 'defer positive'}}, {ig: {}}))

        def tasks(n):
            return {'subagent_tasks': {'W': {'max_attempts': n}}}
        self.assertTrue(changes(tasks(4), tasks(8)))
        self.assertFalse(changes(tasks(8), tasks(4)))

    def test_tiers_and_stages(self):
        for key, old, new in [('check_tiers', 'T2', 'T1'), ('check_stages', 'drc', 'pre_sim')]:
            for dest in [{}, {key: {}}, {key: {'check': new}}]:
                a = {'required_checks': ['check'], key: {'check': old}}
                b = {'required_checks': ['check'], **dest}
                self.assertTrue(changes({'atomic_gates': {'W': a}}, {'atomic_gates': {'W': b}}))
                if key == 'check_stages':
                    self.assertTrue(changes({'integration_gate': a}, {'integration_gate': b}))

    def test_order_of_guard_and_return_matters(self):
        old = b'def check(m):\n    assert m < 50\n    return m > 0\n'
        new = b'def check(m):\n    return m > 0\n    assert m < 50\n'
        self.assertTrue(changes(old, new, 'verify/order.py'))
        for prefix in (b'', b'LIMIT_MAX = 20\n'):
            self.assertTrue(changes(prefix + old, b'LIMIT_MAX = 19\n' + new, 'verify/order.py'))
        self.assertFalse(changes(b'LIMIT_MAX = 20\n' + old, b'LIMIT_MAX = 19\n' + old, 'verify/order.py'))
        self.assertFalse(changes(old, b'# comment\n' + old, 'verify/order.py'))

    def test_exact_identity(self):
        import hashlib
        for filename in ['verify/fixtures/W/bad/sample', 'verify/test.py']:
            for data in [b'a = 1', b'b = 2']:
                self.assertIn(hashlib.sha256(data).hexdigest(), [r['before'] for r in changes(data, None, filename)])
        for fmt, new, kind in [('return {}', 'True', 'predicate_replaced_with_true'),
                               ('assert {}', 'True', 'assertion_removed_or_trivialized')]:
            def identity(expr):
                def body(e):
                    return ('def check(m):\n    ' + fmt.format(e) + '\n').encode()
                item = next(r for r in changes(body(expr), body(new), 'verify/w.py') if r['kind'] == kind)
                return tuple(item[k] for k in ('file', 'target', 'before', 'after'))
            self.assertNotEqual(identity('m > 0'), identity('m < 10'))


class PriorReviewTests(unittest.TestCase):
    def test_resolution_requires_all_current_references(self):
        from prism_core.pre_hg1_ralplan import validate_prior_issue_reviews
        ids = [str(i).zfill(48) for i in range(24)]
        current = {'walking_skeleton_evidence': {'oracle_controls_passed': True}}
        rows = [{'issue_id': i, 'disposition': 'resolved', 'reason': '以前は証拠不足。現測定で確認済み',
                 'evidence_ref': 'walking_skeleton_evidence.oracle_controls_passed'} for i in ids]
        review = {'verdict': 'APPROVE', 'p0_loopholes': [], 'rationale': 'See measurements'}
        validate_prior_issue_reviews({**review, 'prior_issue_reviews': rows}, ids, current)
        nested = {'measured': {'oracle_controls': {'results': {'W_digital': {'bad_failed_checks': ['drc']}}}}}
        reply = {**rows[0], 'evidence_ref': 'measured.oracle_controls.results.W_digital.bad_failed_checks.0'}
        validate_prior_issue_reviews({**review, 'prior_issue_reviews': [reply]}, ids[:1], nested)
        dotted = {'measured': {'oracle_controls': {'checks': {'drc.width': {'bad': 'Fail'}}}}}
        pointer = {**reply, 'evidence_ref': '/measured/oracle_controls/checks/drc.width/bad'}
        validate_prior_issue_reviews({**review, 'prior_issue_reviews': [pointer]}, ids[:1], dotted)
        from prism_core.schemas import validate_structured_output
        ballot = {**review, 'prior_issue_reviews': [reply], 'snapshot_sha256': 'd' * 64, 'model': 'test/model',
                  'p1_findings': [], 'macro_guards_verified': True, 'requires_repo_edit': False}
        for evidence, valid in ((nested, True), (current, False)):
            result = validate_structured_output('critic_review', ballot, review_context={'prior_issue_ids': ids[:1], 'current': evidence})
            self.assertEqual(result['valid'], valid, result)
        with self.assertRaises(ValueError):
            validate_prior_issue_reviews({**review, 'prior_issue_reviews': [reply]}, ids[:1], current)
        for bad in [[], rows[:-1], rows + [rows[0]], [{**rows[0], 'issue_id': 'X'}, *rows[1:]],
                    [{**rows[0], 'disposition': 'unresolved'}, *rows[1:]],
                    [{**rows[0], 'evidence_ref': 'walking_skeleton_evidence.old'}, *rows[1:]]]:
            with self.assertRaises(ValueError):
                validate_prior_issue_reviews({**review, 'prior_issue_reviews': bad}, ids, current)
