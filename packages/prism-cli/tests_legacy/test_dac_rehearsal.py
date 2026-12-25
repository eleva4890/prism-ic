"""Reference runner only. These fixtures cannot sign, dispatch or target a chip."""
from base64 import encodebytes
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from prism_core import dac_rehearsal as policy, hg2, hg2_ci as ci, tt_origin
from prism_core.canonical import canonical, digest
from prism_runtime import dac_rebuild, github, hg2_ci, hg2_rehearsal as ref
from prism_runtime.documents import file_hashes, publish
from prism_runtime.tt_archive import pack
from prism_runtime.tt_test import kit
from test_dac_lvs import simulated_evidence
from test_dac_rebuild import rebuild_facts
from test_hg2 import OWNER, artifact, fixture
from test_hg2_ci import Dispatch


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root/'input'
        f = fixture(dict(OWNER, repo=policy.REPO), reference=True)
        c, build, rows = f['candidate'], f['build'], f['receipts']
        self.build, self.lock = build, c['lock_sha256']
        self.data = {'design.json': canonical(f['tile']['scope']['design']), 'submission.zip': pack(artifact(c)),
                     'test.zip': kit(build['contracts'], c['files']), 'independent-lvs.zip': simulated_evidence(build)}
        pins = dict(repo=policy.ARTIFACT, head='8'*40, run=42, license_sha256=c['files']['license'],
                    artifact_sha256=c['files']['archive'])
        self.request = dict(schema=policy.REQUEST, repo=policy.REPO, repo_id=123, artifact_repo_id=456,
                            head='4'*40, engine_sha='6'*40, ci_sha='7'*40, artifact_run=42, pins=pins,
                            checks_sha256=policy.checks_sha256(), files=file_hashes(self.data), reference_sha256=digest('reference'))
        facts = rebuild_facts(f, self.request['reference_sha256'])
        inspection = rows['precheck']['inspection']
        self.report = {'schema': 'prism.dac-tt-rebuild/v1', 'preview': None, 'reference_only': True,
                       'can_promote': False, 'can_tapeout': False, 'submission_pins': pins,
                       'submission_files': file_hashes(artifact(c)), 'reference_sha256': facts['reference_sha256'],
                       'rebuild': facts, 'sources': facts['sources'], 'mask': rows['DRC']['mask'],
                       'lvs_audit': rows['independent_lvs']['lvs'], 'test': rows['test']['interface'],
                       'precheck': inspection['streams'], 'tools_commit': inspection['tools_sha'],
                       'action_recipe': inspection['action_sha'], 'pdk': inspection['pdk_sha'],
                       'geometry': inspection['geometry'], 'converter_sha256': inspection['converter_sha256'],
                       'def_sha256': inspection['def_sha256'], 'tool_files': {}, 'pdk_files': {}}
        self.report['hg2_inventory'] = hg2.reference_inventory(build['contracts'], self.report)
        self.pin = policy.validate(self.request)
        self.grant = dict(request_sha256=self.pin, run=43, attempt=1, runner_id=64)
        publish(self.folder, {**ref.request_files(self.request, self.data), 'authorization.json': canonical(self.grant)})
        self.env = {'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/main',
                    'GITHUB_REPOSITORY': policy.REPO, 'GITHUB_REPOSITORY_ID': '123', 'GITHUB_SHA': '4'*40,
                    'GITHUB_RUN_ID': '43', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_ACTOR': 'eleva4890',
                    'RUNNER_NAME': 'prism-hg2-43', 'PRISM_ENGINE_SHA': '6'*40, 'PRISM_REQUEST_SHA256': self.pin}

    def test_protected_dispatch_does_not_accept_unbound_inputs(self):
        self.assertEqual(ref._context(self.folder, self.env), (self.request, self.grant))
        for key in self.env:
            with self.subTest(key=key), patch.dict(self.env, {key: 'other'}), self.assertRaises(ValueError):
                ref._context(self.folder, self.env)
        for key in policy.SOURCES:
            target = self.folder/key
            target.write_bytes(self.data[key]+b'x')
            with self.assertRaises(ValueError):
                ref._context(self.folder, self.env)
            target.write_bytes(self.data[key])
        for key, value in [('repo', 'eleva4890/prism-stage0-dac4'), ('repo_id', 456), ('ci_sha', '6'*40),
                           ('artifact_run', 43), ('extra', True), ('head', '8'*40), ('checks_sha256', digest('old'))]:
            with patch.dict(self.request, {key: value}), self.assertRaises(ValueError):
                policy.validate(self.request)
        with patch.dict(self.request['pins'], repo=policy.REPO), self.assertRaises(ValueError):
            policy.validate(self.request)

    def project(self, report):
        return policy.proof(self.request, report, self.build, self.lock, 43, 1, 64)

    def dispatch(self):
        f = fixture(dict(OWNER, repo=policy.REPO), reference=True)
        f['candidate'].update(head=self.request['head'])
        f['live']['ci'].update(run=43, attempt=1)
        api = Dispatch(f)
        caller = hg2_ci.caller('7'*40, rehearsal=True)
        self.assertNotIn(b'secrets:', caller)
        api.caller.update(size=len(caller), sha=tt_origin.git_object('blob', caller), content=encodebytes(caller).decode())
        return api

    def test_receipt_requires_separate_run_and_latest_successful_jobs(self):
        api = self.dispatch()
        workflow = ref.workflow('6'*40)
        self.assertIn(b'6'*40, workflow)
        self.assertIn(policy.REPO.encode(), workflow)
        self.assertNotIn(b'checkout', workflow)
        measured, suffix = self.project(self.report)
        result = digest(measured)
        api.proof['name'] = ci.PREFIX + suffix
        for run, attempt in ((42, 1), (43, 2)):
            with self.assertRaises(ValueError):
                policy.authorize(self.request, run, attempt, 64)
        with patch.object(github, '_api', side_effect=api.get):
            def observe():
                return hg2_ci.observe_reference(self.request, self.pin, result, grant=self.grant)
            checked = observe()
            self.assertEqual(checked['audit']['execution_sha256'], ci.execution(self.pin, result, 43, 1, 64, rehearsal=True))
            with patch.dict(api.measure, runner_id=175), self.assertRaisesRegex(ValueError, 'runner'):
                observe()
            with patch.dict(api.proof, name=ci.receipt(self.pin, result, 43, 1, 64, rehearsal=False)), self.assertRaisesRegex(
                    ValueError, 'receipt'):
                observe()
            with patch.dict(api.measure, run_attempt=2), self.assertRaises(ValueError):
                observe()
            with patch.dict(api.proof, conclusion='skipped'), self.assertRaises(ValueError):
                observe()
            with patch.dict(api.caller, sha='8'*40), self.assertRaises(ValueError):
                observe()
            with self.assertRaises(ValueError):
                hg2_ci.observe_reference(self.request, self.pin, digest('foreign'), grant=self.grant)
            with patch.dict(api.newest, status='queued'), self.assertRaises(ValueError):
                observe()

    def test_fresh_outputs_only_and_no_production_authority(self):
        path = self.root/dac_rebuild.DEF
        path.parent.mkdir(parents=True)
        path.write_bytes(b'fixture')
        paths = SimpleNamespace(tools=self.root)
        with patch.object(dac_rebuild, 'inspect', return_value=(self.report, self.data.copy())) as inspect:
            def run():
                return ref.measure(self.folder, self.pin, paths, run=43, runner=64)[0]
            a = run()
            self.assertFalse(a['can_tapeout'] or a['can_promote'])
            self.assertTrue(a['reference_only'])
            projection = a['projection']
            covered = {'DRC', 'antenna', 'test', 'archive_replay', 'independent_lvs', 'precheck'}
            self.assertEqual(set(projection['receipts']), covered)
            self.assertEqual(projection['checks_sha256'], digest(hg2.checklist()))
            self.assertEqual(projection['missing'], [k for k in (*hg2.REQUIRED, 'W_dac', 'A_budget_check', 'I_dac')
                                                     if k not in covered])
            self.assertEqual(projection['failed'], [])
            self.assertIsNone(projection['integration'])
            for key, row in projection['receipts'].items():
                self.assertEqual((key, self.pin, 'Pass'), (row['check'], row['subject_sha256'], row['result']))
            self.assertEqual(inspect.call_args.kwargs['payload'], self.data['submission.zip'])
            for name in ('test.zip', 'independent-lvs.zip'):
                with patch.dict(inspect.return_value[1], {name: b'other'}), self.assertRaises(ValueError):
                    run()
            inspect.side_effect = lambda *a, **kw: (path.write_bytes(b'other'), self.data)
            with self.assertRaisesRegex(ValueError, 'changed request or files'):
                run()
            inspect.side_effect = ValueError('DRC failure')
            with self.assertRaisesRegex(ValueError, 'DRC failure'):
                run()

    def test_proof_rejects_partial_stale_or_mixed_measurements(self):
        result, issued = self.project(self.report)
        for invalid in (digest(result), result, {'can_tapeout': False}, {}, dict(self.report, can_promote=True)):
            with self.assertRaises(ValueError):
                self.project(invalid)
        for key in ('design_sha256', 'def_sha256', 'build_sha256', 'core_sha256', 'lvs_sha256', 'reference_sha256'):
            with self.subTest(key=key), patch.dict(self.report['rebuild'], {key: digest('mixed')}), self.assertRaises(ValueError):
                self.project(self.report)
        for name in ('test.zip', 'independent-lvs.zip', 'design.json'):
            with patch.dict(self.request['files'], {name: digest('other')}), self.assertRaises(ValueError):
                self.project(self.report)
        for key, value in [('nominal', {'result': 'Fail'}), ('sources', {})]:
            with patch.dict(self.report['rebuild'], {key: value}), self.assertRaises(ValueError):
                self.project(self.report)
        timed = deepcopy(self.report)
        timed['precheck']['gds']['xml_sha256'] = digest('elapsed')
        self.assertEqual(self.project(timed), (result, issued))
        timed['precheck']['gds']['checks'].pop()
        with self.assertRaises(ValueError):
            self.project(timed)
        with patch.object(hg2, 'REQUIRED', hg2.REQUIRED + ('new_check',)), self.assertRaises(ValueError):
            self.project(self.report)

    def test_runner_to_gatekeeper_replays_before_emitting_or_accepting_a_receipt(self):
        path = self.root/'tt'/dac_rebuild.DEF
        path.parent.mkdir(parents=True)
        path.write_bytes(b'fixture')
        output = self.root/'output'
        self.enterContext(patch.object(ref, 'BASE', self.root))
        self.enterContext(patch.dict(os.environ, self.env, GITHUB_OUTPUT=str(output)))
        for method in ('locked', 'identity'):
            self.enterContext(patch.object(ref.release, method))
        self.enterContext(patch.object(ref.release, 'workflow_blob', return_value=ref.workflow('6'*40)))
        self.enterContext(patch.object(ref, '_origin', return_value={}))
        inspect = self.enterContext(patch.object(dac_rebuild, 'inspect', return_value=(self.report, self.data.copy())))
        with patch.dict(self.report['rebuild'], nominal={'result': 'Fail'}), self.assertRaises(ValueError):
            ref.main()
        self.assertFalse(output.exists())
        ref.main()
        emitted = output.read_text().strip()
        self.assertTrue(emitted.startswith('proof='))
        api = self.dispatch()
        api.proof['name'] = ci.PREFIX + emitted.removeprefix('proof=')
        self.enterContext(patch.object(github, '_api', side_effect=api.get))

        def verify():
            return ref.verify(self.folder, self.pin, SimpleNamespace(tools=self.root/'tt'), runner_id=64,
                              run=43, engine_root=self.root/'engine')

        reviewed = verify()
        self.assertFalse(reviewed['can_tapeout'] or reviewed['can_promote'])
        self.assertEqual(reviewed['observation']['result_sha256'], reviewed['result_sha256'])
        self.assertEqual(inspect.call_count, 3)
        with patch.dict(self.report['tool_files'], changed=digest('tool')), self.assertRaisesRegex(ValueError, 'receipt'):
            verify()
        inspect.side_effect = ValueError('no fresh EDA')
        with self.assertRaisesRegex(ValueError, 'no fresh EDA'):
            verify()
