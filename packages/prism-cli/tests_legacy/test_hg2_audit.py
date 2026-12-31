"""Fictional foreground Pi records in memory or an isolated test Git only."""
from copy import deepcopy
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from prism_core import assurance, hg2
from prism_core.canonical import canonical, digest
from prism_runtime import handoff, hg2_audit, intake
from prism_runtime.documents import file_hashes
from prism_runtime.undine_phase0 import MODELS
from test_hg2 import NOW, assignment, fixture, sync_execution


def packet(case):
    return hg2_audit.request(**{key: case[key] for key in ('candidate', 'build', 'tile', 'receipts')})


def records(root, run, request, audit):
    role = 'prism-reviewer'
    key = 'agent/work_review'
    model = {'provider': 'openai-codex', 'model': 'gpt-6.3-astra', 'thinking': 'high'}
    setup = {'cwd': str(root), 'model': model, 'tools': ['workflow_result'], 'hookNames': ['prismGuard'],
             'resourceSelectors': {'tools': [], 'skills': [], 'extensions': []}}
    session = {'sessionId': '33333333-3333-3333-3333-333333333333', 'transport': 'local'}
    attempt = {'attempt': 1, 'setup': setup, 'transport': 'local', 'session': session}
    agent = {'label': 'work_review', 'name': 'work_review', 'resultPath': key, 'model': model,
             'state': 'completed', 'attempts': 1, 'tools': [], 'toolCalls': [], 'attemptDetails': [attempt]}
    agent['prompt'] = request['instruction']+'\n'+canonical(request['facts']).decode()
    state = {'id': run.name, 'sessionId': run.parent.parent.name, 'cwd': str(root), 'state': 'completed',
             'workflowName': 'tapeout-gate', 'delivery': {'mode': 'foreground', 'state': 'delivered'},
             'agents': [agent], 'agentSessions': [deepcopy(session)],
             'usage': {'agentLaunches': 1}, 'budget': {'agentLaunches': {'hard': 1}}}
    config = {'label': 'work_review', 'model': model, 'projectTrusted': True, 'tools': [], 'contextFiles': []}
    snapshot = {'identityVersion': 6, 'metadata': {'name': 'tapeout-gate'}, 'launchMode': 'foreground',
                'script': hg2_audit.WRAPPER, 'args': {'work_review_sha256': digest(request)},
                'modelAliases': dict(MODELS), 'settings': {'modelAliases': dict(MODELS)}, 'tools': [],
                'agentConfigurations': {key: config}, 'budget': deepcopy(state['budget'])}
    assert model['provider']+'/'+model['model']+':'+model['thinking'] == MODELS[role]
    result = {'report': {'schema': 'prism.work-review-result/v1', 'request_sha256': digest(request),
                         'facts_sha256': request['facts_sha256'], 'audit': audit}, 'archive': {}}
    values = {key: audit, 'function/prismTapeoutGate/1': result}
    journal = {'completed': {k: {'path': k, 'value': deepcopy(v)} for k, v in values.items()},
               'awaiting': {}, 'decisions': {}}
    return {'state.json': state, 'snapshot.json': snapshot, 'journal.json': journal, 'result.json': result}


def encode(documents):
    return {'workflow.js': hg2_audit.WRAPPER.encode(), **{k: canonical(v) for k, v in documents.items()}}


def check_persisted(root, home, run, verdict):
    """Called only from the offline Pi host test. Read each original file without re-encoding it."""
    if not __debug__:
        raise RuntimeError('host test requires Python assertions')
    case = fixture()
    _, paths = handoff.selected(home, run, None, work_review=True)
    assert set(paths) == {run/k for k in intake.RECORDS}
    raw = {p.name: p.read_bytes() for p in paths}
    row = hg2_audit._inspect(root, run, packet(case), raw)
    assert row['audit']['verdict'] == verdict
    assert row['execution']['records_sha256'] == digest(file_hashes(raw))
    case['receipts']['review'] = row
    result = hg2.projection(**{k: v for k, v in case.items() if k != 'live'})
    case['live']['ci']['result_sha256'] = digest(result)
    sync_execution(case)
    brief = hg2.assess(**case, now=NOW, grant=assignment(case))
    eligible = verdict != 'VETO'
    assert bool(brief['nodes']['W_dac']['ports']) == eligible
    assert brief['can_tapeout'] is eligible and ('Ship' in hg2.options(brief)) == eligible
    print('Pi foreground with simulated model and CI', verdict, brief['nodes']['W_dac']['status'])


class AuditTests(TestCase):
    def setUp(self):
        self.case = fixture()
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        subprocess.run(['git', 'init', '--template=', '-q', '-b', 'test'], cwd=self.root, check=True)
        self.run = Path('/var/tmp/prism-pi.12345678/.pi/workflows/projects/test/sessions/'
                        '11111111-1111-1111-1111-111111111111/runs/22222222-2222-2222-2222-222222222222')
        self.request = packet(self.case)
        self.docs = records(self.root, self.run, self.request, self.case['receipts']['review']['audit'])

    def inspect(self, docs):
        return hg2_audit._inspect(self.root, self.run, self.request, encode(docs))

    def test_chip_foreground_binds_candidate_measurements_and_original_prompt(self):
        from prism_runtime.chip_audit import audit_request
        from tests.test_hg2_dossier import _layer0, _audit
        layer = _layer0()
        audit = dict(_audit(verdict='PASS_TO_HUMAN', findings=[], waivers=[]), reviewer_model=MODELS['prism-reviewer'])
        files = {'verify/eval.py': b'example', 'verify/other.tcl': b'not sent'}
        req = audit_request(dict(layer0=layer, layer0_sha256=digest(layer)), files, ['verify/eval.py'], MODELS, 'b'*40, 'c'*40)
        self.assertEqual(req['facts']['omitted_sources'], ['verify/other.tcl'])
        docs = records(self.root, self.run, req, audit)
        docs['result.json']['report']['schema'] = 'prism.chip-review-result/v1'
        docs['journal.json']['completed']['function/prismTapeoutGate/1']['value'] = deepcopy(docs['result.json'])
        result = hg2_audit._inspect(self.root, self.run, req, encode(docs), chip_models=MODELS)
        self.assertEqual(result['audit'], audit)
        docs['state.json']['agents'][0]['prompt'] += ' extra context'
        with self.assertRaises(ValueError):
            hg2_audit._inspect(self.root, self.run, req, encode(docs), chip_models=MODELS)

    def test_role_uses_pinned_provider_and_is_independent_of_both_other_roles(self):
        self.assertEqual(assurance.independent_reviewer(MODELS), MODELS['prism-reviewer'])
        for role in MODELS:
            for model in ('unknown/gpt-test:high', 'missing', None, True,
                          MODELS['prism-builder'] if role == 'prism-reviewer' else MODELS['prism-reviewer']):
                with self.subTest(role=role, model=model), self.assertRaises(ValueError):
                    assurance.independent_reviewer({**MODELS, role: model})

    def test_execution_binds_one_run_to_recomputed_work_and_all_five_originals(self):
        row = self.inspect(self.docs)
        assurance.verify_review(row)
        self.assertEqual(row['execution']['records_sha256'], digest(file_hashes(encode(self.docs))))
        self.assertEqual(row['execution']['model'], MODELS['prism-reviewer'])
        self.assertEqual(row['facts_sha256'], digest(self.request['facts']))
        self.assertNotIn('review', self.request['facts']['checks'])
        self.assertNotIn('test', self.request['facts']['checks'])
        self.assertNotIn('live', self.request)
        for key in row['execution']:
            bad = deepcopy(row)
            bad['execution'][key] = 'x'
            with self.assertRaises(ValueError):
                assurance.verify_review(bad)
        self.case['receipts']['review'] = row
        self.assertEqual(packet(self.case), self.request)
        self.case['tile']['observations'][0]['measurement']['samples'][0]['idd_na'] -= 1
        self.request = packet(self.case)
        with self.assertRaises(ValueError):
            self.inspect(self.docs)

    def test_no_script_calls_may_be_omitted_or_empty_only(self):
        state = self.docs['state.json']
        self.inspect(self.docs)
        state['scriptCalls'] = []
        self.inspect(self.docs)
        for value in (False, 0, None, {}, '', [{'kind': 'tool'}], [{'kind': 'shell'}]):
            state['scriptCalls'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.inspect(self.docs)

    def test_standalone_run_and_single_agent_session(self):
        sessions = self.docs['state.json']['agentSessions']
        for field, value in [('parentRunId', self.run.name), ('retry', {'sourceRunId': self.run.name}),
                             ('agentSessions', []), ('agentSessions', sessions*2),
                             ('agentSessions', [dict(sessions[0], sessionId='other')])]:
            docs = deepcopy(self.docs)
            docs['state.json'][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.inspect(docs)
        for field, value in [('sessionId', ''), ('sessionId', False), ('transport', 'remote')]:
            docs = deepcopy(self.docs)
            state = docs['state.json']
            state['agentSessions'][0][field] = value
            state['agents'][0]['attemptDetails'][0]['session'][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.inspect(docs)

    def test_rehashing_an_unrelated_request_cannot_satisfy_core(self):
        row = self.case['receipts']['review']
        row['execution']['request_sha256'] = digest('other request')
        row['evidence_sha256'] = assurance.review_binding(row['audit'], row['facts_sha256'], row['execution'])
        with self.assertRaisesRegex(ValueError, 'differs from Work request'):
            hg2.projection(**{k: v for k, v in self.case.items() if k != 'live'})

    def test_reject_wrong_attempt_agent_budget_permissions_and_bindings(self):
        for index in range(21):
            docs = deepcopy(self.docs)
            state, snapshot, journal = (docs[k+'.json'] for k in ('state', 'snapshot', 'journal'))
            agent = state['agents'][0]
            attempt = agent['attemptDetails'][0]
            counterexamples = [
                (state, 'state', 'running'), (state['delivery'], 'mode', 'background'),
                (state, 'scriptCalls', ['shell']), (state['usage'], 'agentLaunches', True),
                (snapshot['budget']['agentLaunches'], 'hard', True), (snapshot, 'script', 'return true'),
                (snapshot, 'args', {'work_review_sha256': digest('foreign')}),
                (snapshot['modelAliases'], 'prism-reviewer', MODELS['prism-builder']),
                (agent, 'prompt', 'changed\n'+canonical(self.request['facts']).decode()),
                (agent, 'prompt', assurance.INSTRUCTION+'\n{}'), (agent, 'attempts', 2), (agent, 'label', 'prism-builder'), (agent, 'tools', ['read']),
                (attempt, 'error', {'code': 'timeout'}), (attempt, 'transport', 'remote'),
                (attempt['setup'], 'tools', ['bash']), (attempt['setup']['model'], 'thinking', 'low'),
                (journal, 'decisions', {'approve': True}),
                (journal['completed']['agent/work_review']['value'], 'verdict', 'VETO'),
                (docs['result.json']['report'], 'facts_sha256', digest('another')),
                (docs['result.json'], 'archive', {'extra': {}})]
            target, key, value = counterexamples[index]
            target[key] = value
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.inspect(docs)

    def test_private_selection_and_repeated_observation(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        home = folder/'hg2'
        home.mkdir(mode=0o700)
        raw = encode(self.docs)
        selector = home/'reviewer.json'
        selector.write_bytes(canonical({'run': str(self.run), 'records_sha256': digest(file_hashes(raw))}))
        selector.chmod(0o600)
        with patch.object(hg2_audit.gate_card, 'controller_uid', return_value=1234), patch.object(
                hg2_audit, '_records', return_value=raw) as reader:
            row = hg2_audit.observe(self.root, folder, self.case)
            self.assertEqual(row, self.inspect(self.docs))
            self.assertEqual(reader.call_count, 2)
            reader.side_effect = [raw, {**raw, 'journal.json': b'{}'}]
            with self.assertRaisesRegex(ValueError, 'changed during intake'):
                hg2_audit.observe(self.root, folder, self.case)
            reader.side_effect = [{**raw, 'state.json': b'{}'}]
            with self.assertRaisesRegex(ValueError, 'selected Work review'):
                hg2_audit.observe(self.root, folder, self.case)
            selector.chmod(0o644)
            with self.assertRaisesRegex(ValueError, 'private'):
                hg2_audit.observe(self.root, folder, self.case)
        with self.assertRaises(ValueError):
            hg2_audit._records(self.run, os.geteuid())

    def test_veto_survives_intake_and_cannot_issue_work_ports(self):
        audit = dict(self.case['receipts']['review']['audit'], verdict='VETO')
        row = self.inspect(records(self.root, self.run, self.request, audit))
        self.assertEqual(row['result'], 'Fail')
        self.case['receipts']['review'] = row
        result = hg2.projection(**{k: v for k, v in self.case.items() if k != 'live'})
        self.assertEqual(result['failed'], ['review'])
        self.case['live']['ci']['result_sha256'] = digest(result)
        sync_execution(self.case)
        brief = hg2.assess(**self.case, now=NOW, grant=assignment(self.case))
        self.assertEqual(brief['nodes']['W_dac']['ports'], {})
        self.assertNotIn('Ship', hg2.options(brief))
        self.assertEqual(set(encode(self.docs)), set(intake.RECORDS))
