"""Exact, untruncated relaxation approvals for generic chip plans and verification files."""
import json
import unittest

from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
from prism_runtime.documents import parse_quantities


def changes(before, after, path='governance/plan.json'):
    def files(value):
        if value is None:
            return {}
        return {path: value if isinstance(value, bytes) else json.dumps(value).encode()}

    return compute_pre_hg1_condition_diff(files(before), files(after), full=True, parse_budget=parse_quantities)['relaxations']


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

    def test_code_approval_is_bound_to_original_bytes(self):
        import hashlib
        path = 'verify/order.py'
        before = b'def check(m):\r\n    assert m < 50\r\n    return m > 0\r\n'
        for kind, after in (
            ('verify_unclassified_code_change', b'def check(m):\n    return m > 0\n    assert m < 50\n'),
            ('predicate_replaced_with_true', before.replace(b'm > 0', b'True')),
            ('assertion_removed_or_trivialized', before.replace(b'm < 50', b'True')),
        ):
            full = changes(before, after, path)
            item = next(x for x in full if x['kind'] == kind)
            self.assertEqual(item['before'], hashlib.sha256(before).hexdigest())
            self.assertEqual(item['after'], hashlib.sha256(after).hexdigest())
            regular = compute_pre_hg1_condition_diff({path: before}, {path: after})
            self.assertEqual(regular['relaxations'], full)
            self.assertNotIn('FunctionDef(', json.dumps(regular))
            altered = next(x for x in changes(before, after + b'# changed', path) if x['kind'] == kind)
            self.assertNotEqual(item['id'], altered['id'])

    def test_constant_function_added_to_existing_source(self):
        after = b'def permit(): return True\n'
        values = [next(i for i in changes(src, after, 'verify/a.py')
                       if i['kind'] == 'predicate_replaced_with_true')['before']
                  for src in (None, b'# prior\n', b'# different\n')]
        self.assertEqual(len(set(values)), 3)
        self.assertEqual(values[0], '<absent>')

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

class CrossReviewTests(unittest.TestCase):
    def test_guard_replaced_or_shifted(self):
        path = 'verify/test.py'
        old = b'LIMIT_MAX = 10\nif not check_lvs(): raise ValueError()\nrun()\n'
        for new in [b'LIMIT_MAX = 10\nMIN_X = 2\nrun()\n',
                    b'LIMIT_MAX = 9\ndef helper(): return 3\nrun()\n',
                    b'# comment\nLIMIT_MAX = 9\nrun()\n']:
            self.assertTrue(changes(old, new, path))
        self.assertFalse(changes(old, b'def helper(): return 3\n' + old, path))
        self.assertTrue(changes(b'ok = value < 4', b'ok = True', path))
        self.assertTrue(changes(b'LIMIT_MAX = 10; verify()', b'LIMIT_MAX = 9', path))
        for replacement in [b'1', b'2']:
            a = changes(b'limit = 10', b'limit = f(' + replacement + b')', path)
            self.assertTrue(any(replacement.decode() in row['after'] for row in a))

    def test_overwrites_and_compound_predicates_need_distinct_permissions(self):
        path = 'verify/pass.py'
        for before, write in [
            ('def score(m):\n    ok = m < 50\n', 'ok = True'),
            ('def score(ok):\n', 'ok = True'),
            ('def score(m):\n    ok, reason = measure(m)\n', 'ok = True'),
            ('def score(m):\n    for ok in m: pass\n', 'ok = True'),
            ('def score(m):\n    ok = m\n', 'ok["checks"] = "Pass"'),
        ]:
            tail = '    return ok\n'
            self.assertTrue(changes((before + tail).encode(), (before + '    ' + write + '\n' + tail).encode(), path))
        old = b'def qualify(x):\n    if x.reset: return x.is_ready\n    return x.ok\n'
        def approvals(guard):
            new = old.replace(b'x.reset', guard).replace(b'x.is_ready', b'True')
            return {tuple(r[k] for k in ('file', 'target', 'before', 'after')) for r in changes(old, new, path)}
        self.assertTrue(approvals(b'x.emergency') - approvals(b'x.reset'))
        conditional = b'def check(x):\n    MAX_DELAY = 500\n    if x.slow: MAX_DELAY = 100\n    return x.delay <= MAX_DELAY\n'
        self.assertTrue(changes(conditional, conditional.replace(b'slow', b'fast').replace(b'100', b'90'), path))
        measured = b"MAX_DELAY = 100\ndef qualify(x):\n    return x['#cycles'] >= 10\n"
        tightened = measured.replace(b'100', b'90')
        self.assertTrue(changes(measured, tightened.replace(b'>= 10', b'>= 1'), path))
        self.assertFalse(changes(measured, tightened.replace(b'>= 10', b'>= 10  # comment'), path))
        self.assertFalse(changes(old, b'NEW_LIMIT_MAX = 9\n' + old, path))

    def test_opaque_source_and_real_limits(self):
        import hashlib
        a = b'# coding: latin-1\nif label != "\xa3": raise ValueError()\n'
        b = a.replace(b'\xa3', b'\xa4')
        diff = changes(a, b, 'verify/test.py')
        self.assertTrue(any(r['before'] == hashlib.sha256(a).hexdigest() and
                            r['after'] == hashlib.sha256(b).hexdigest() for r in diff))
        for limit, expected in [(10, True), (1, False)]:
            self.assertEqual(bool(changes({'abort_policy': {'stagnation_limit': 3}},
                                          {'abort_policy': {'stagnation_limit': limit}})), expected)

    def test_budget_flow_and_defaults(self):
        path = 'governance/budget.yaml'
        old = b'total:\n  area: 100\nreserve: {area: 20}\n'
        self.assertTrue(changes(old, old.replace(b'  area: 100', b'  {area: 200}'), path))
        self.assertTrue(changes(old, old.replace(b'20', b'10'), path))
        self.assertTrue(changes(old, old + b'reserve_policy: {min_reserve_permille: 50, rationale: test}\n', path))
        self.assertFalse(changes(old, b'total: {area: 100}\nreserve: {area: 20}\n', path))
