"""Record-link tests only. Never enroll a policy, construct a vote or use live Pi data."""
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from prism_core.canonical import canonical
from prism_runtime.documents import parse_json, parse_metadata
from prism_runtime.intake import BIND, MEASURE, RECORDS, controller_records, journal_links, review_prompts


class IntakeTests(TestCase):
    def setUp(self):
        self.chip = Path('/fixture/chip')
        self.run = Path('/fixture/sessions/session/runs/review')
        self.script = 'return await prismSkeletonGate(args);\n'
        self.models = {}
        self.entries = {}
        self.journal = {'completed': self.entries, 'awaiting': {}, 'decisions': {}}
        self.result = {'report': {'facts': {'recipe': 'fixture'}, 'narrative': {'text': 'fixture'}, 'audit': {'text': 'fixture audit'}},
                           'archive': {str(i): {'sha256': str(i)} for i in range(7)}}
        self.state = {'id': 'review', 'sessionId': 'session', 'cwd': str(self.chip), 'state': 'completed',
                          'workflowName': 'test', 'delivery': {'mode': 'foreground', 'state': 'delivered'},
                          'agents': [], 'agentSessions': [], 'scriptCalls': [], 'usage': {'agentLaunches': 2},
                          'budget': {'agentLaunches': {'hard': 2}}}
        self.snapshot = {'identityVersion': 6, 'metadata': {'name': 'test'}, 'launchMode': 'foreground',
                             'script': self.script, 'args': {'epoch': 1},
                             'modelAliases': self.models, 'settings': {'modelAliases': self.models}, 'tools': [],
                             'agentConfigurations': {}, 'budget': deepcopy(self.state['budget'])}
        for role, field in [('architect', 'narrative'), ('reviewer', 'audit')]:
            self.models['prism-'+role] = 'fixture/'+role+':high'
            model = {'provider': 'fixture', 'model': role, 'thinking': 'high'}
            setup = {'cwd': str(self.chip), 'model': model, 'tools': ['workflow_result'], 'hookNames': ['prismGuard'],
                         'resourceSelectors': {'tools': [], 'skills': [], 'extensions': []}}
            key = 'agent/'+role
            self.snapshot['agentConfigurations'][key] = {'label': role, 'model': model, 'projectTrusted': True,
                                                             'tools': [], 'contextFiles': []}
            session = {'sessionId': str(uuid4()), 'transport': 'local'}
            self.state['agentSessions'].append(deepcopy(session))
            attempt = {'attempt': 1, 'setup': setup, 'transport': 'local', 'session': session}
            self.state['agents'].append({'resultPath': key, 'model': model, 'state': 'completed', 'attempts': 1,
                                             'label': role, 'name': role, 'tools': [], 'toolCalls': [], 'attemptDetails': [attempt]})
            self.entry(key, self.result['report'][field])
        self.set_prompts(self.result['report'])
        for phase, cmd in [('measure', MEASURE), ('bind', BIND)]:
            self.state['scriptCalls'].append({'kind': 'shell', 'name': 'shell', 'path': 'shell/'+phase,
                                                  'input': {'command': cmd, 'timeoutMs': 240000}})
            self.entry('shell/'+phase, {'stdout': phase, 'stderr': '', 'exitCode': 0})
        for ref in self.result['archive'].values():
            self.entry('evidence/'+ref['sha256'], ref)
        self.entry('function/prismSkeletonGate/1', self.result)

    def entry(self, key, value):
        self.entries[key] = {'path': key, 'value': deepcopy(value)}

    def set_prompts(self, report):
        for agent, (instruction, data) in zip(self.state['agents'], review_prompts(report['facts'], report['narrative']), strict=True):
            agent['prompt'] = instruction+'\n'+canonical(data).decode()

    def check(self):
        return journal_links(self.state, self.snapshot, self.journal, self.result, self.models,
                             self.script, self.chip, self.run)

    def test_links_cover_each_archive_and_both_role_outputs(self):
        values, outputs = self.check()
        self.assertEqual(outputs, ['measure', 'bind'])
        self.assertEqual(values, {k: v['value'] for k, v in self.entries.items()})
        self.assertEqual(len(values), 12)
        self.entries['agent/reviewer']['value']['text'] = 'different'
        # Expected values come from the result, not from the journal under inspection.
        self.assertNotEqual(self.check()[0]['agent/reviewer'], self.entries['agent/reviewer']['value'])

    def test_wrong_session_background_and_non_review_inputs(self):
        for obj, key, change in [(self.state, 'sessionId', 'other'), (self.state, 'state', 'running'),
                                 (self.state['delivery'], 'state', 'queued'), (self.snapshot, 'launchMode', 'background'),
                                 (self.snapshot, 'args', {'epoch': True}), (self.snapshot, 'args', {'checkpoint': True}),
                                 (self.snapshot, 'budget', {}), (self.snapshot, 'script', 'return true;'),
                                 (self.journal, 'awaiting', {'task': 1}), (self.journal, 'decisions', {'task': 1})]:
            with self.subTest(key=key, change=change):
                old, obj[key] = obj[key], change
                with self.assertRaises(ValueError):
                    self.check()
                obj[key] = old

    def test_role_switch_retry_and_tools(self):
        a = self.state['agents'][0]
        setup = a['attemptDetails'][0]['setup']
        for obj, key, change in [(a, 'model', self.state['agents'][1]['model']), (a, 'attempts', 2),
                                 (a, 'toolCalls', ['shell']), (setup, 'tools', ['shell']), (setup, 'hookNames', []),
                                 (setup['resourceSelectors'], 'extensions', ['other']),
                                 (self.state['scriptCalls'][1]['input'], 'command', MEASURE),
                                 (self.snapshot['agentConfigurations']['agent/reviewer'], 'projectTrusted', False)]:
            with self.subTest(key=key):
                old, obj[key] = obj[key], change
                with self.assertRaises(ValueError):
                    self.check()
                obj[key] = old

    def test_only_usage_metadata_accepts_decimal_costs(self):
        raw = b'{"cost":0.125}'
        self.assertEqual(parse_metadata(raw), {'cost': 0.125})
        with self.assertRaises(ValueError):
            parse_json(raw)
        for bad in (b'{"a":1,"a":2}', b'{"cost":NaN}', b'{"cost":1e999}', b'[]'):
            with self.assertRaises(ValueError):
                parse_metadata(bad)

    def test_partial_duplicate_or_extra_operations(self):
        with self.assertRaises(ValueError):
            self.entry('shell/extra', {})
            self.check()
        del self.entries['shell/extra']
        self.entries['shell/measure']['value']['exitCode'] = 2
        with self.assertRaises(ValueError):
            self.check()
        self.entries['shell/measure']['value']['exitCode'] = 0
        self.entries.pop('evidence/4')
        with self.assertRaises(ValueError):
            self.check()
        self.result['archive']['4']['sha256'] = '3'
        with self.assertRaises(ValueError):
            self.check()

    def test_reject_retry_shared_sessions_errors_and_unbound_prompts(self):
        a, b = self.state['agents']
        for obj, key, change in [(self.state, 'parentRunId', 'parent'), (self.state, 'retry', {}),
                                 (a['attemptDetails'][0], 'error', 'timeout'), (a, 'prompt', 'other\n{}'),
                                 (b, 'prompt', a['prompt']), (self.state, 'agentSessions', []),
                                 (b['attemptDetails'][0], 'session', a['attemptDetails'][0]['session'])]:
            with self.subTest(key=key):
                old = obj.get(key)
                present = key in obj
                obj[key] = change
                with self.assertRaises(ValueError):
                    self.check()
                if present:
                    obj[key] = old
                else:
                    del obj[key]

    def test_controller_record_owner_permissions_and_links(self):
        with TemporaryDirectory() as folder:
            run = Path(folder)/'sessions'/str(uuid4())/'runs'/str(uuid4())
            run.mkdir(parents=True)
            for path in (run, *run.parents[:3]):
                path.chmod(0o700)
            for name in RECORDS:
                path = run/name
                path.write_bytes(b'{}')
                path.chmod(0o600)
            uid = os.geteuid()
            self.assertEqual(set(controller_records(run, uid)), set(RECORDS))
            with self.assertRaises(ValueError):
                controller_records(run, uid+1)
            target = run/'state.json'
            target.chmod(0o660)
            with self.assertRaises(ValueError):
                controller_records(run, uid)
            target.chmod(0o600)
            os.link(target, run/'extra')
            with self.assertRaises(ValueError):
                controller_records(run, uid)
