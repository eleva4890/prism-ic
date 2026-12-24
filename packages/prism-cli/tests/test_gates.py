"""Common final-gate policy on the packaged two-Work sensor graph, with test facts only."""
from copy import deepcopy
from itertools import product
from pathlib import Path
import unittest

from prism_core import assurance, decision, gates
from prism_core.canonical import digest, port_digest
from prism_core.dag import G1
from prism_runtime.documents import parse_dag, parse_quantities

SENSOR = Path(__file__).resolve().parents[1]/'prism_runtime/templates/sensor'
ANALOG, DIGITAL, CHECK, FINAL = 'W_analog', 'W_digital', 'A_budget_check', 'I_sensor'


class GateTests(unittest.TestCase):
    def setUp(self):
        plan = parse_quantities((SENSOR/'budget.yaml').read_bytes())
        self.graph = parse_dag((SENSOR/'dag.yaml').read_bytes())
        self.inputs = {
            'terminal': FINAL, 'domain': 'sensor', 'snapshot': digest('test snapshot'),
            'stale': (), 'unverified': (),
            'contracts': {'C_if': {'spec': 'test'}, 'C_floorplan': {'regions': 'test'},
                          'C_budget': {**plan['allocations'], 'total': plan['total']}},
            'required': {ANALOG: ('dc', 'layout'), DIGITAL: ('rtl',), CHECK: ('sum',), FINAL: ('bus',)},
            'checks': {ANALOG: {'dc': True, 'layout': True}, DIGITAL: {'rtl': True},
                       CHECK: {'sum': True}, FINAL: {'bus': True}},
            'outputs': {ANALOG: {'budget': 12, 'bitstream': [0, 1]}, DIGITAL: {'budget': 8, 'bus': 42},
                        CHECK: {}, FINAL: {'status': 'Measured'}},
        }

    def pull(self, **overrides):
        return gates.pull(self.graph, **(self.inputs | overrides))

    def test_sensor_coverage_cannot_be_supplied_by_a_work_or_a_bare_verdict(self):
        rules = {'interaction': ('dc', 'rtl', 'bus'), 'resources': ('layout', 'sum')}
        for dc, rtl, bus in product(('Pass', 'Fail', None), repeat=3):
            statuses = {'dc': dc, 'rtl': rtl, 'bus': bus, 'layout': 'Pass', 'sum': 'Pass'}
            facts = {k: {'result': v} for k, v in statuses.items() if v is not None}
            risks = assurance.resolve(rules, facts)
            self.assertEqual(risks['resources']['status'], 'Pass')
            expected = 'Fail' if 'Fail' in (dc, rtl, bus) else 'Unverified' if None in (dc, rtl, bus) else 'Pass'
            self.assertEqual(risks['interaction']['status'], expected)
            coverage = [row['status'] for row in risks.values()]
            for current, verdict in product((True, False), ('PASS', 'WARN', 'VETO')):
                self.assertEqual(decision.clearance(current, verdict, coverage),
                                 current and verdict != 'VETO' and expected == 'Pass')
        for bad in ({}, {'risk': ()}, {'risk': ('dc', 'dc')}):
            with self.assertRaises(ValueError):
                assurance.resolve(bad, {})
        for invalid in ([], None, {}, 'Pass', [True], iter(())):
            self.assertFalse(decision.clearance(True, 'PASS', invalid))
        self.assertFalse(decision.clearance(1, 'PASS', ['Pass']))

    def test_sensor_limit_cannot_share_a_bench_or_change_its_source(self):
        source = digest(self.inputs['outputs'])
        benches = {'warm': digest('warm'), 'cold': digest('cold')}
        rule = dict(metric='settling', unit='ns', maximum=90, benches=benches)
        limits = {'timing': rule}
        with self.assertRaises(ValueError):
            assurance.validate_limits(limits, ('timing',), [benches['cold']])
        assurance.validate_limits(limits, ('timing',), [])
        data = dict(source_sha256=source, metric='settling', unit='ns',
                    samples={key: dict(tb_sha256=value, value=90) for key, value in benches.items()})
        row = dict(check='timing', measurement=data, evidence_sha256=digest(data), result='Pass')
        self.assertEqual(assurance.evaluate_limit(row, limits, source)['cases'], ['cold', 'warm'])
        with self.assertRaises(ValueError):
            assurance.evaluate_limit(row, limits, digest('another sensor'))

    def test_all_branches_and_join(self):
        for current, a, d, b, i, clear in product((False, True), repeat=6):
            facts = self.inputs['checks']
            facts[ANALOG]['dc'], facts[DIGITAL]['rtl'], facts[CHECK]['sum'], facts[FINAL]['bus'] = a, d, b, i
            states = self.pull(stale=() if current else ('new_run',))
            budget = current and a and d and b
            valid = {ANALOG: current and a, DIGITAL: current and d, CHECK: budget, FINAL: budget and i}
            self.assertEqual({k: v['status'] == 'Valid' for k, v in states.items()}, valid)
            for k, row in states.items():
                if not valid[k]:
                    self.assertEqual((row['inputs'], row['ports'], row['verification_key']), ({}, {}, None))
            self.assertEqual(decision.tapeout(states[FINAL]['status'] == 'Valid', clear),
                             all((current, a, d, b, i, clear)))

    def test_variable_depth_and_fan_in_match_transitive_requirements(self):
        # Compare the local rule with the full ancestor set, without consulting
        # the evaluator's order, output statuses or implementation of closure.
        for count in (1, 3, 8):
            keys = [f'block{i}' for i in range(count)]
            nodes = [{'id': G1, 'kind': 'Check', 'ports': []},
                     {'id': 'system', 'kind': 'Integration', 'ports': []}]
            edges = []
            ancestors = {'system': {*keys, 'system'}}
            for i, key in enumerate(keys):
                nodes.append({'id': key, 'kind': 'Work', 'level': 'L3', 'ports': ['signal'],
                              'write_scope': [f'workspace/cells/{key}/design.json']})
                edges.append({'kind': 'unlock', 'from': G1, 'to': key, 'requires': 'Frozen'})
                edges.append({'kind': 'bind', 'from': key, 'port': 'signal', 'to': 'system'})
                # Two independent pipelines of different lengths feed the same terminal.
                ancestors[key] = set(keys[i % 2:i+1:2])
                if i >= 2:
                    edges.append({'kind': 'bind', 'from': keys[i-2], 'port': 'signal', 'to': key})
            graph = {'schema': 'prism.dag/v1', 'nodes': nodes[::-1], 'edges': edges[::-1]}
            for flags in product((False, True), repeat=count):
                passed = {k for k, v in zip(keys, flags, strict=True) if v} | {'system'}
                facts = {k: {'test': k in passed} for k in ancestors}
                states = gates.pull(graph, terminal='system', domain='test', snapshot=digest(facts),
                                    contracts={}, required={k: ('test',) for k in facts}, checks=facts,
                                    outputs={'system': {}, **{k: {'signal': i} for i, k in enumerate(keys)}},
                                    stale=(), unverified=())
                self.assertEqual({k for k, v in states.items() if v['status'] == 'Valid'},
                                 {k for k, deps in ancestors.items() if deps <= passed})

    def test_absent_check_stops_only_consumers_and_unlocks(self):
        del self.inputs['checks'][ANALOG]['layout']
        states = self.pull()
        self.assertEqual(states[ANALOG]['status'], 'Unverified')
        self.assertEqual(states[ANALOG]['reasons'], ['layout'])
        self.assertEqual(states[DIGITAL]['status'], 'Valid')
        self.assertEqual(states[CHECK]['status'], 'Blocked')
        self.assertEqual(states[CHECK]['reasons'], [ANALOG])
        self.assertEqual(states[FINAL]['reasons'], [CHECK, ANALOG])
        self.inputs['checks'][ANALOG]['layout'] = True
        self.inputs['checks'][CHECK].clear()
        self.assertEqual(self.pull()[FINAL]['reasons'], [CHECK])
        self.inputs['checks'][CHECK]['sum'] = False
        self.assertEqual(self.pull()[CHECK]['status'], 'Fail')

    def test_stable_ports_and_new_verification_keys(self):
        before = deepcopy(self.inputs)
        states = self.pull()
        self.assertEqual(self.inputs, before)
        self.graph['edges'].reverse()
        self.graph['nodes'].reverse()
        self.assertEqual(states, self.pull())
        replay = self.pull(snapshot=digest('new run'))
        for k, row in states.items():
            self.assertNotEqual(row['verification_key'], replay[k]['verification_key'])
            self.assertEqual(row['ports'], replay[k]['ports'])
        self.assertEqual(states[CHECK]['inputs']['W_digital.budget'], port_digest(DIGITAL, 'budget', 8))
        self.assertEqual(states[FINAL]['inputs']['W_analog.bitstream'], states[ANALOG]['ports']['bitstream'])
        self.inputs['outputs'][ANALOG]['budget'] += 1
        changed = self.pull(snapshot=digest('changed measurement'))
        self.assertNotEqual(states[CHECK]['inputs'], changed[CHECK]['inputs'])
        self.assertEqual(states[FINAL]['inputs'], changed[FINAL]['inputs'])
        self.assertEqual(self.pull(stale=['changed'])[ANALOG]['status'], 'Stale')
        self.assertEqual(self.pull(unverified=['ci_missing'])[ANALOG]['status'], 'Unverified')

    def test_no_ignored_checks_ports_or_self_reported_validity(self):
        for mutate in (
            lambda x: x['checks'].pop(CHECK), lambda x: x['checks'].update(foreign={}),
            lambda x: x['checks'][ANALOG].update(status='Valid'),
            lambda x: x['checks'][ANALOG].update(dc=1),
            lambda x: x['required'].update({CHECK: ()}), lambda x: x['required'].update({CHECK: ('sum', 'sum')}),
            lambda x: x['outputs'][DIGITAL].pop('bus'), lambda x: x['outputs'][CHECK].update(extra=True),
            lambda x: x['contracts']['C_budget'].pop(ANALOG), lambda x: x.update(snapshot='0'*64),
            lambda x: x.update(terminal=G1), lambda x: x.update(terminal=ANALOG),
            lambda x: x.update(terminal='missing'), lambda x: x.update(stale='changed'),
        ):
            bad = deepcopy(self.inputs)
            mutate(bad)
            with self.assertRaises(ValueError):
                gates.pull(self.graph, **bad)

    def test_no_orphan_or_implicit_freeze(self):
        edges = self.graph['edges']
        edge, = [e for e in edges if e['from'] == CHECK]
        edge['requires'] = 'Frozen'
        with self.assertRaisesRegex(ValueError, 'anchor'):
            self.pull()
        edges.remove(edge)
        with self.assertRaisesRegex(ValueError, 'closure'):
            self.pull()
        edge['requires'] = 'Pass'
        edges.append(edge)
        edges.append({'kind': 'bind', 'from': G1, 'port': 'status', 'to': FINAL})
        with self.assertRaisesRegex(ValueError, 'anchor'):
            self.pull()

    def test_arbitrary_reviewed_artifacts_cannot_be_omitted_or_relabelled(self):
        for count in (1, 2, 5):
            payloads = {f'role{i}': bytes([i]) for i in range(count)}
            expected = decision.file_digests(payloads)

            def check(actual):
                return decision.release('Ship', True, False, True, True, expected=expected, actual=actual)

            self.assertTrue(check(dict(reversed(list(expected.items())))))
            self.assertFalse(check(expected | {'other': digest(1)}))
            for role in payloads:
                reduced = dict(expected)
                reduced.pop(role)
                self.assertFalse(check(reduced))
                self.assertFalse(check(reduced | {'another': expected[role]}))
                self.assertFalse(check(decision.file_digests(payloads | {role: b'changed'})))
                with self.assertRaises(ValueError):
                    check(expected | {role: '0'*64})
        self.assertFalse(decision.release('Ship', True, False, True, True, expected={}, actual={}))
        for bad in ({}, {'x': b''}, {'x': bytearray(b'x')}, {'x': None}, {'../path': b'x'}):
            with self.assertRaises(ValueError):
                decision.file_digests(bad)
