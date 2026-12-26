"""Real Git, disposable Ed25519 keys and simulated GitHub GETs. Real SKY130A is separately opt-in."""
import os
import subprocess
import sys
import unittest
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from adapters.undine import dac
from prism_core.attestation import REJECT_TAGS, validate_decision, webauthn_challenge
from prism_core.canonical import canonical, digest
from prism_fixtures import commit, git
from prism_runtime import approval, confirmation, intake, native_evidence, personal
from prism_runtime import undine_ci as native
from prism_runtime import undine_phase0 as phase
from prism_runtime.ci import gate_ci, write_runner_digest
from prism_runtime.cli import main
from prism_runtime.documents import load_json
from prism_runtime.observe import observe
from prism_runtime.scaffold import OWNER, initialize

_CORE_TESTS = str(Path(__file__).resolve().parents[1] / 'tests')
if _CORE_TESTS not in sys.path:
    sys.path.append(_CORE_TESTS)

import test_hg1_intake  # noqa: E402
from test_binding import ENGINE, PIN, fake_api, merge, responses  # noqa: E402
from test_dac import SPEC  # noqa: E402
from test_reviews import analysis  # noqa: E402

REPO = OWNER+'/prism-stage0-dac4'
JOBS = 'actions/runs/42/attempts/2/jobs?per_page=100'
RUN = '00000001-0000-4000-8000-000000000001'
CHECKPOINT = '00000001-0000-4000-8000-000000000002'
_KEYPAIR_CACHE: tuple[bytes, bytes, str] | None = None


def _fixture_keypair() -> tuple[bytes, bytes, str]:
    global _KEYPAIR_CACHE
    if _KEYPAIR_CACHE is None:
        with TemporaryDirectory(prefix='prism-key-cache-') as folder:
            key = Path(folder) / 'human'
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', key], check=True)
            pub = Path(folder) / 'human.pub'
            fp = subprocess.check_output(['ssh-keygen', '-lf', pub, '-E', 'sha256']).decode().split()[1]
            _KEYPAIR_CACHE = (key.read_bytes(), pub.read_bytes(), fp)
    return _KEYPAIR_CACHE


def fixture_adapter(folder, chip, build=None):
    if not build:
        return
    # A deliberately non-physical test input, never shipped or accepted by native Undine.
    raw = b'Title: test\nDate: fixture\nCommand: fixture\nPlotname: fixture\nBinary:\nfixture'
    rows = [{'code': c, 'us': i*50+d, 'out_uv': c*112500, 'idd_na': 1000}
            for i, c in enumerate(dac.CODES) for d in (40, 48)]
    record = {'schema': 'prism.l1-evidence/v1', 'domain': 'undine', 'level': 'L1', 'recipe': dac.RECIPE,
              'raw_sha256': sha256(raw).hexdigest(), 'commit_sha': build['commit_sha'], 'build_sha256': digest(build),
              'env_sha256': build['undine_lock_hash'], 'netlist_match': True, 'run_id': folder.name,
              'samples': rows, 'meas_uv': [r['out_uv'] for r in rows[1::2]], 'path_abs_peak_na': 17,
              'supply_abs_peak_na': 1000, 'can_promote': False, 'chip_budget': None}
    for k, blob in zip(native_evidence.ARTIFACTS, (canonical(record), raw, b'fixture', b'fixture', record['raw_sha256'].encode()),
                       strict=True):
        (folder/k).write_bytes(blob)


class UndineCITests(unittest.TestCase):
    def setup_project(self, *, real=False, sensor=False, register=True, previous=None, engine_root=None):
        self.repo = OWNER+'/prism-stage1-temperature' if sensor else REPO
        stack = ExitStack()
        self.addCleanup(stack.close)
        mask = os.umask(0o077)
        stack.callback(os.umask, mask)
        stack.enter_context(patch.object(intake, 'controller', return_value=os.geteuid()))
        self.temp = t = Path(stack.enter_context(TemporaryDirectory(prefix='prism-native-test-')))
        self.root, self.work = t/'chip', t/'measurement'
        # A second isolated review can continue the first test's disposable ledger.
        if previous is not None and (register or real or not previous.ledger.is_dir()):
            raise ValueError('expected the previous isolated project and its registration')
        stack.enter_context(patch.dict(os.environ, HOME=str(previous.temp if previous else t)))
        self.run = t/'sessions'/CHECKPOINT/'runs'/RUN
        (self.run/'evidence').mkdir(parents=True)
        self.checkpoint = t/'missing-checkpoint'
        if not real:
            stack.enter_context(patch.object(dac, 'execute', side_effect=fixture_adapter))
        stack.enter_context(patch('prism_runtime.doctor.review_preflight'))
        self.engine_root = engine_root or t
        if engine_root is None:
            stack.enter_context(patch('prism_runtime.release.verify_local'))
        spec = Path(os.environ['PRISM_STAGE1_SPEC']) if sensor else SPEC
        initialize(self.root, 'undine', PIN, phase.MODELS, spec=spec)
        for key, value in [('user.name', 'Fixture'), ('user.email', 'fixture@example.invalid'),
                           ('remote.origin.url', f'https://github.com/{self.repo}.git')]:
            git(self.root, 'config', '--local', key, value)
        self.base = commit(self.root, 'replanned isolated skeleton' if previous else 'isolated skeleton')
        args = (self.root, PIN, self.engine_root, ENGINE)
        initial = phase.review(*args, output=self.work)
        self.pin = initial['measurement']['manifest_sha256']
        answer = analysis(initial['facts'])
        self.sub = t/'submission.json'
        self.sub.write_bytes(canonical(answer))
        self.report = report = phase.review(*args, submission=answer, evidence=self.work, pin=self.pin)
        self.first, self.bound = initial, deepcopy(report)
        artifacts = {'WalkingSkeleton.html': report.pop('visuals')['WalkingSkeleton.html'].encode(),
                     'HG1Submission.json': canonical(answer), 'MachineFacts.json': canonical(report['facts']),
                     'Narrative.json': canonical(answer['narrative']), 'AuditReport.json': canonical(answer['audit']),
                     'review_manifest.md': report['brief']['markdown'].encode()}
        pi = {'report': report, 'artifacts': {}}
        for name, data in artifacts.items():
            pin = sha256(data).hexdigest()
            pi['artifacts'][name] = {'bytes': len(data), 'sha256': pin, 'ref': 'ref:sha256:'+pin[:16],
                                     'path': str(self.run/'evidence'/f'{pin}.txt')}
            (self.run/'evidence'/f'{pin}.txt').write_bytes(data)
        self.pi = self.run/'evidence'/(digest(pi)+'.txt')
        self.pi.write_bytes(canonical(pi))
        self.request_args = (self.root, self.base, 1, PIN, self.engine_root, ENGINE, self.sub, digest(answer), self.work, self.pin)
        self.args = (self.root, 123, self.engine_root, ENGINE, PIN)
        self.key = t/'human'
        priv_bytes, pub_bytes, fp = _fixture_keypair()
        self.key.write_bytes(priv_bytes)
        self.key.chmod(0o600)
        pub = t/'human.pub'
        pub.write_bytes(pub_bytes)
        self.registration = (self.root, 123, self.repo, 'test-human', pub, fp)
        if register:
            identity = {'credential': 'ab'*128, 'user_id': 'b'*64, 'rp': personal.RP}
            self.owner = dict(identity, schema=personal.YUBIKEY, fingerprint=digest(identity),
                              approver='test-human', repo=self.repo, repo_id=123)
            personal.register_owner(self.root, self.owner)
            # Only the verifier is stubbed in dependency-free CLI unit tests.
            # The separate SDK integration suite verifies real ES256 assertions.
            self.issued: set[str] = set()
            stack.enter_context(patch('prism_runtime.webauthn.verify', self.verify_fixture))
        self.ledger = personal.directory(self.root, 123)
        self.frozen = self.ledger/'freeze-00000001.json'

    def review_run(self):
        records = test_hg1_intake.IntakeTests()
        records.setUp()
        records.state.update(id=RUN, sessionId=CHECKPOINT, cwd=str(self.root))
        script = (self.root/'workflows/phase0-skeleton.js').read_bytes()
        records.snapshot.update(script=script.decode())
        records.models.update(phase.MODELS)
        for agent, role, field in zip(records.state['agents'], ('prism-architect', 'prism-reviewer'),
                                      ('narrative', 'audit'), strict=True):
            model, thinking = phase.MODELS[role].rsplit(':', 1)
            provider, name = model.split('/', 1)
            agent['model'].update(provider=provider, model=name, thinking=thinking)
            agent['attemptDetails'][0]['setup']['cwd'] = str(self.root)
            records.entry(agent['resultPath'], self.report[field])
        for name, value in [('measure', self.first), ('bind', self.bound)]:
            records.entry('shell/'+name, {'stdout': canonical(value).decode(), 'stderr': '', 'exitCode': 0})
        pi = load_json(self.pi)
        archive = pi['artifacts']
        pin = self.pi.stem
        archive['ReviewManifest.json'] = {'sha256': pin, 'bytes': self.pi.stat().st_size, 'ref': 'ref:sha256:'+pin[:16],
                                              'path': str(self.pi)}
        records.result = {'report': self.report, 'archive': archive}
        records.set_prompts(self.report)
        for i in range(7):
            del records.entries['evidence/'+str(i)]
        for item in archive.values():
            records.entry('evidence/'+item['sha256'], item)
        records.entry('function/prismSkeletonGate/1', records.result)
        (self.run/'workflow.js').write_bytes(script)
        for key in ('state', 'snapshot', 'journal', 'result'):
            (self.run/(key+'.json')).write_bytes(canonical(getattr(records, key)))
        args = SimpleNamespace(root=self.root, repo_id=123, pr=7, pi_run=self.run, evidence=self.work,
                               base=self.base, head=self.head, merge=self.merge, engine_root=self.engine_root,
                               engine_sha=ENGINE, ci_sha=PIN, pi_manifest_sha256=pin)
        git(self.root, 'switch', '-q', '--detach', self.base)
        self.assertEqual(approval.enroll(args)['status'], 'review_imported')
        git(self.root, 'switch', '-q', '--detach', self.merge)
        self.record = self.ledger/f'review-{self.merge}.json'

    def prepare(self):
        proposal = native.request_branch(*self.request_args, branch=False)
        self.assertIsNone(proposal['head_sha'])
        self.assertNotIn('narrative', str(proposal))
        self.head = native.request_branch(*self.request_args, branch=True)['head_sha']
        self.merge = merge(self.root, self.head)
        with patch.object(phase, 'probe_bench'):
            config = load_json(self.root/'governance/project.json')
            phase.diagnose(self.root, config, ENGINE)
            with self.assertRaisesRegex(ValueError, 'environment or engine'):
                phase.diagnose(self.root, config, 'f'*40)
        self.review_run()
        self.refs = (self.root, self.base, self.head, self.merge)
        out = self.temp/'runner'
        result = gate_ci(*self.refs, mode='undine', engine_sha=ENGINE, output=out)
        self.assertFalse(result['can_checkpoint'] or result['review_authenticated'])
        self.assertEqual(result['request_sha256'], proposal['request_sha256'])
        runner = load_json(out/'evidence/ReviewManifest.json')
        self.assertEqual(runner['commit_sha'], self.merge)
        self.assertNotEqual(digest(runner), self.pin)
        self.result = result
        self.api = responses(result, repository=self.repo, execution=digest(runner))
        output = self.temp/'runner-output'
        output.touch()
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_REF': 'refs/pull/7/merge',
                        'GITHUB_SHA': self.merge, 'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '2', 'GITHUB_REPOSITORY': self.repo,
                        'GITHUB_REPOSITORY_ID': '123', 'GITHUB_OUTPUT': str(output), 'PRISM_ENGINE_SHA': ENGINE}):
            write_runner_digest(self.root, result, out)
        job = self.api[JOBS]['jobs'][1]['name']
        self.assertEqual(output.read_text(), 'subject='+job.split()[-1]+'\n')

    def query(self, **opts):
        with fake_api(self.api, repository=self.repo):
            return approval.decide(*self.args, **opts)

    def sign(self, value, namespace=personal.NAMESPACE):
        signed = self.temp/'signed'
        sig = subprocess.check_output(['ssh-keygen', '-q', '-Y', 'sign', '-f', self.key, '-n', namespace],
                                      input=canonical(value))
        signed.write_bytes(canonical({'signed': value, 'signature': sig.decode()}))
        return {'decision': signed, 'checkpoint': self.checkpoint}

    def cast(self, challenge, choice='Approve'):
        run = self.run.parent/CHECKPOINT
        (run/'evidence').mkdir(parents=True, exist_ok=True)
        vote = dict(challenge['intent'], decision=choice, checkpoint_run_id=CHECKPOINT)
        if choice == 'Reject':
            vote.update(dict.fromkeys(REJECT_TAGS, ''))
        pin = digest(vote)
        self.checkpoint = run/'evidence'/(pin+'.txt')
        self.checkpoint.write_bytes(canonical(vote))
        script = (self.root/'workflows/phase0-skeleton.js').read_bytes()
        (run/'workflow.js').write_bytes(script)
        state = {'id': CHECKPOINT, 'sessionId': CHECKPOINT, 'state': 'completed', 'cwd': str(self.root), 'agents': [],
                     'delivery': {'mode': 'foreground', 'state': 'delivered'},
                     'scriptCalls': [{'kind': 'shell', 'name': 'shell', 'path': 'shell/1',
                                   'input': {'command': intake.CHECKPOINT_COMMAND, 'timeoutMs': 240000}}]}
        snapshot = {'identityVersion': 6, 'launchMode': 'foreground', 'args': {'epoch': 1, 'checkpoint': True},
                        'script': script.decode()}
        ref = {'sha256': pin, 'bytes': len(canonical(vote)), 'path': str(self.checkpoint), 'ref': 'ref:sha256:'+pin[:16]}
        result = {'report': dict(challenge, status='awaiting_human_signature', can_checkpoint=False),
                      'archive': {'HG1Intent.json': ref}}
        entries = {'checkpoint/hg1-'+vote['subject_sha256']: choice == 'Approve',
                   'function/prismSkeletonGate/1': result, 'evidence/'+pin: ref,
                   'shell/1': {'stdout': canonical(challenge).decode(), 'stderr': '', 'exitCode': 0}}
        journal = {'completed': {k: {'path': k, 'value': v} for k, v in entries.items()}, 'decisions': {}, 'awaiting': {}}
        for k, value in {'state': state, 'result': result, 'snapshot': snapshot, 'journal': journal}.items():
            (run/(k+'.json')).write_bytes(canonical(value))
        return vote

    def verify_fixture(self, owner, bundle):
        if set(bundle) != {'signed', 'binding', 'assertion'}:
            raise ValueError('invalid WebAuthn fixture')
        expected = webauthn_challenge(owner, bundle['signed'], bundle['binding']).hex()
        if expected not in self.issued or bundle['assertion'] != {'test': expected}:
            raise ValueError('invalid assertion')
        return bundle['signed']

    def authenticate(self, owner, challenge):
        self.assertEqual(owner, self.owner)
        self.issued.add(challenge.hex())
        return {'test': challenge.hex()}

    def confirm(self, feedback=None):
        with fake_api(self.api, repository=self.repo):
            return confirmation.confirm(*self.args, self.checkpoint.parent.parent,
                                   prompt=lambda _: {'confirm': True, 'feedback': feedback or {}},
                                   authenticate=self.authenticate)

    def cancel_approval(self):
        return confirmation.revoke(self.root, 123, prompt=lambda _: {'confirm': True, 'feedback': {}},
                              authenticate=self.authenticate)

    def manual_merge(self):
        git(self.root, 'switch', '--detach', '-q', self.base)
        git(self.root, 'merge', '-q', '--no-ff', '-m', 'operator merge, not the test merge', self.head)
        current = git(self.root, 'rev-parse', 'HEAD')
        self.assertNotEqual(current, self.merge)
        # This fixture models a GitHub event occurring after a local decision.
        # Wait out a one-second wall-clock step, never invent a later merge time.
        events = sorted(self.ledger.glob('event-*.json'))
        recorded = load_json(events[-1])['recorded_at'] if events else None
        stamp = datetime.fromtimestamp(personal.receipt_time(recorded), UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.api['pulls/7'].update(state='closed', merged=True, merged_at=stamp, merge_commit_sha=current)
        self.api['git/ref/heads/main']['object']['sha'] = current
        return current

    def lifecycle(self):
        self.prepare()
        challenge = self.query()
        self.assertTrue(challenge['can_checkpoint'])
        self.assertFalse(challenge['work_released'])
        self.cast(challenge)
        stored = self.confirm()
        self.assertEqual(stored['status'], 'approved_pending_merge')
        self.assertFalse(stored['work_released'] or stored['can_merge'])
        with self.assertRaisesRegex(ValueError, 'already'):
            self.confirm()
        with self.assertRaises(ValueError):
            self.query(activate=True)
        self.assertFalse((self.frozen).exists())
        current = self.manual_merge()
        active = self.query(activate=True)
        self.assertEqual(active['anchor']['work'], ['W_dac'])
        self.assertEqual(active['anchor']['merged_sha'], current)
        self.assertTrue(active['g1_frozen'] and active['work_released'])
        self.assertFalse(active['can_merge'] or active['can_promote'] or active['can_tapeout'])
        self.assertEqual(self.query(status=True), active)
        with self.assertRaises(ValueError):
            self.query(activate=True)
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')
        self.assertEqual(load_json(self.root/'governance/passes.json')['records'], {})

    def test_core_denial_stops_commit_activation_and_work(self):
        from prism_core import hg1
        self.setup_project()
        self.prepare()
        self.cast(self.query())
        transition = hg1.transition
        def deny(op):
            return patch.object(hg1, 'transition', lambda p, a, f: None if a == op else transition(p, a, f))
        with deny('approve'), self.assertRaisesRegex(ValueError, 'policy denied approve'):
            self.confirm()
        self.assertEqual(self.query(latest=True)['status'], 'empty_history')
        self.confirm()
        self.manual_merge()
        with deny('freeze'), self.assertRaisesRegex(ValueError, 'policy denied freeze'):
            self.query(activate=True)
        self.assertFalse(self.frozen.exists())
        self.query(activate=True)
        with deny('work'), self.assertRaisesRegex(ValueError, 'policy denied work'):
            self.query(status=True)
        with deny('revoke'), self.assertRaisesRegex(ValueError, 'policy denied revoke'):
            self.cancel_approval()
        self.assertEqual(self.query(latest=True)['decision'], 'Approve')
        self.cancel_approval()
        self.assertEqual(self.query(latest=True)['decision'], 'Revoke')

    def test_manual_merge_verified_anchor_and_late_changes_rejected(self):
        self.setup_project()
        self.lifecycle()
        self.api['actions/runs/42']['run_attempt'] = 3
        with self.assertRaises(ValueError):
            self.query(status=True)
        self.api['actions/runs/42']['run_attempt'] = 2
        (self.frozen).write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'binding'):
            self.query(status=True)
        (self.root/'governance/budget.yaml').write_bytes(b'{}')
        commit(self.root, 'unapproved re-budget')
        with self.assertRaises(ValueError):
            self.query(status=True)

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires real SKY130A and Undine')
    def test_real_dac_independent_native_replays_offline_authority_fixture(self):
        self.setup_project(real=True)
        self.lifecycle()

    @unittest.skipUnless(os.getenv('PRISM_TEST_SENSOR') == '1', 'requires real SG13G2 and Undine')
    def test_sensor_1x2_clears_area_blocker_and_prepares_checkpoint_card(self):
        self.setup_project(real=True, sensor=True)
        self.prepare()
        self.assertGreaterEqual(self.report['facts']['gate1_area_margin_estimate_um2'], 0)
        self.assertNotIn('digital_area_forecast_exceeds_limit', self.report['facts']['official_blockers'])
        card = self.query()
        self.assertEqual(card['status'], 'ready_for_checkpoint')
        self.assertEqual(card['subject']['work'], ['W_analog', 'W_digital'])
        self.assertEqual(len(card['subject']['plan_sha256']), 64)
        self.assertFalse(card['work_released'])
        self.assertFalse(list(self.ledger.glob('event-*')))

    def test_changed_foreground_records_after_intake_are_rejected(self):
        self.setup_project()
        self.prepare()
        path = self.run/'state.json'
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'changed foreground records'):
            self.query()

    def test_wrong_permissions_and_owner_stop_original_review_and_checkpoint(self):
        self.setup_project()
        self.prepare()
        for path in (self.run/'state.json', self.pi, self.work/'evidence/BuildSpec.json'):
            mode = path.stat().st_mode & 0o777
            path.chmod(0o660)
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, 'owner or permissions'):
                self.query()
            path.chmod(mode)
        with patch.object(intake, 'controller', return_value=os.geteuid()+1), \
                self.assertRaisesRegex(ValueError, 'owner or permissions'):
            self.query()
        self.cast(self.query())
        self.checkpoint.chmod(0o660)
        with self.assertRaisesRegex(ValueError, 'owner or permissions'):
            self.confirm()
        self.checkpoint.chmod(0o600)
        state = self.checkpoint.parent.parent/'state.json'

        def changed(_):
            # The decoded state and journal stay equal, but the original bytes change during signing.
            state.write_bytes(state.read_bytes()+b' ')
            return {'confirm': True, 'feedback': {}}

        with fake_api(self.api, repository=self.repo), self.assertRaisesRegex(ValueError, 'HG1 changed during confirmation'):
            confirmation.confirm(*self.args, self.checkpoint.parent.parent, prompt=changed, authenticate=self.authenticate)
        self.assertFalse(list(self.ledger.glob('event-*')))

    def test_expiry_before_local_commit_writes_nothing(self):
        self.setup_project()
        self.prepare()
        vote = self.cast(self.query())
        with patch.object(personal, 'time', return_value=vote['issued_at']+86401), \
                patch.object(personal, 'store') as append, self.assertRaisesRegex(ValueError, 'expired'):
            self.confirm()
        append.assert_not_called()
        self.assertFalse(list(self.ledger.glob('event-*')))

    def test_clock_step_after_write_does_not_change_receipt(self):
        self.assertEqual(personal.receipt_time(45, iter([44, 45]).__next__), 45)
        self.assertEqual(personal.receipt_time(45, lambda: 42), 42)
        self.setup_project()
        self.prepare()
        self.cast(self.query())
        append = personal.store
        def delayed(*args):
            append(*args)
            clock.return_value = args[1]['recorded_at'] + 86401
        with patch.object(personal, 'time', wraps=personal.time) as clock, \
                patch.object(personal, 'store', delayed):
            self.assertEqual(self.confirm()['status'], 'approved_pending_merge')
        self.assertTrue((self.ledger/'event-00000001.json').is_file())
        self.assertEqual(personal.history(self.ledger, self.owner)[2], 'pending')

    def test_yubikey_checkpoint_origin_cancel_and_boolean_auth(self):
        self.setup_project(register=False)
        identity = {'credential': 'aa'*128, 'user_id': 'b'*64, 'rp': personal.RP}
        owner = dict(identity, schema=personal.YUBIKEY, fingerprint=digest(identity),
                     approver='test-human', repo=self.repo, repo_id=123)
        personal.register_owner(self.root, owner)
        self.prepare()
        vote = self.cast(self.query())
        with self.assertRaisesRegex(ValueError, 'WebAuthn'):
            personal.signed_ballot(owner, load_json(self.sign(vote)['decision']))
        before = {f.name: f.read_bytes() for f in self.ledger.iterdir()}
        def confirm(ask, auth):
            with fake_api(self.api, repository=self.repo):
                return confirmation.confirm(*self.args, self.checkpoint.parent.parent, prompt=ask, authenticate=auth)

        def yes(card):
            self.assertEqual(card['merge_sha'], self.merge)
            self.assertEqual(card['action'], 'Approve')
            self.assertNotIn('credential', card)
            return {'confirm': True, 'feedback': {}}

        def unsigned(key, challenge):
            self.assertEqual(key, owner)
            self.assertEqual(len(challenge), 32)
            return True

        with self.assertRaisesRegex(ValueError, 'cancelled'):
            confirm(lambda card: {'confirm': False, 'feedback': {}}, self.fail)
        with self.assertRaisesRegex(ValueError, 'authentication incomplete'):
            confirm(yes, lambda *_: False)
        with self.assertRaisesRegex(ValueError, 'authentication incomplete'):
            confirm(yes, unsigned)
        path = self.checkpoint.parent.parent/'state.json'
        path.write_bytes(canonical(dict(load_json(path), state='running')))
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            confirm(self.fail, self.fail)
        self.assertEqual(before, {f.name: f.read_bytes() for f in self.ledger.iterdir()})

    def test_old_profile_is_read_only_even_with_valid_signed_approval(self):
        self.setup_project(register=False)
        self.api = {}
        _, _, repo, who, key, fingerprint = self.registration
        profile = dict(schema='prism.personal-owner/v1', approver=who, public_key=' '.join(key.read_text().split()[:2]),
                       repo=repo, repo_id=123, fingerprint=fingerprint)
        with self.assertRaises(ValueError):
            personal.register_owner(self.root, profile)
        self.ledger.mkdir(mode=0o700, parents=True)
        personal.store(self.ledger/'owner.json', profile)
        from prism_core.attestation import challenge
        subject = {'schema': 'prism.personal-hg1-subject/v1', 'ci': {'repository': repo, 'repository_id': 123,
                   'base_sha': self.base}, 'approver': who, 'fingerprint': fingerprint, 'pi_run_id': RUN}
        vote = dict(challenge(subject, 1, 1, None), decision='Approve', checkpoint_run_id=CHECKPOINT)
        signed = self.sign(vote)['decision']
        row = dict(response=load_json(signed), recorded_at=1, checkpoint={'vote': vote, 'journal_sha256': '1'*64})
        personal.store(self.ledger/'event-00000001.json', row)
        self.assertEqual(self.query(latest=True)['decision'], 'Approve')
        for opts in ({}, {'activate': True}, {'status': True}):
            with self.assertRaisesRegex(ValueError, 'read-only'):
                self.query(**opts)
        with self.assertRaisesRegex(ValueError, 'read-only'):
            approval.active_freeze(self.ledger, profile, ENGINE, PIN, self.base, {}, self.base)
        with self.assertRaisesRegex(ValueError, 'dedicated YubiKey'):
            confirmation.confirm(*self.args, self.temp, prompt=self.fail, authenticate=self.fail)
        with self.assertRaisesRegex(ValueError, 'signature'):
            personal.signed_ballot(profile, load_json(self.sign(vote, 'wrong-namespace')['decision']))
        other = self.temp/'different'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', other], check=True)
        with patch.object(self, 'key', other), self.assertRaisesRegex(ValueError, 'signature'):
            personal.signed_ballot(profile, load_json(self.sign(vote)['decision']))
        with self.assertRaisesRegex(ValueError, 'signature'):
            personal.signed_ballot(profile, dict(load_json(signed), signed=dict(vote, issued_at=2)))

    def test_invalid_identity_wrong_attempt_and_signed_rejection(self):
        self.setup_project()
        self.prepare()
        with patch.dict(os.environ, HOME=str(self.temp/'other-user')), self.assertRaises(ValueError):
            approval.decide(*self.args)
        challenge = self.query()
        intent = dict(challenge['intent'], decision='Approve', checkpoint_run_id=CHECKPOINT)
        for mutation in ({'subject_sha256': 'f'*64}, {'approver': 'impostor'}, {'issued_at': 1},
                         {'decision': 'Reject'}, {'can_merge': True}):
            with self.assertRaises(ValueError):
                validate_decision(challenge['subject'], dict(intent, **mutation), intent['issued_at'],
                                  sequence=1, previous=None)
        self.assertEqual(challenge['subject']['measurements']['max_static_na'], 1000)
        with self.assertRaises(ValueError):
            self.confirm()
        self.api['actions/runs/42']['run_attempt'] = 3
        self.cast(challenge)
        with self.assertRaises(ValueError):
            self.confirm()
        self.api['actions/runs/42']['run_attempt'] = 2
        self.assertFalse(list(self.ledger.glob('event-*')))
        self.cast(challenge, 'Reject')
        with self.assertRaisesRegex(ValueError, 'rejection fields'):
            self.confirm()
        feedback = {'Reject理由': '見積超過', '追加制約': '電流', '方針ヒント': '負荷'}
        self.assertEqual(self.confirm(feedback)['status'], 'rejected')
        report = self.query(latest=True)
        self.assertIn('[追加制約] 電流', report['replan'])
        self.assertFalse(report['work_released'])
        self.manual_merge()
        with self.assertRaises(ValueError):
            self.query(activate=True)
        self.assertFalse((self.frozen).exists())

    def test_owner_registration_scope_and_exclusive_publication(self):
        self.setup_project()
        with self.assertRaises(FileExistsError):
            personal.register_owner(self.root, self.owner)
        with self.assertRaisesRegex(ValueError, 'registration'):
            personal.register_owner(self.root, dict(self.owner, fingerprint='0'*64))
        with patch.dict(os.environ, HOME=str(self.root)), self.assertRaisesRegex(ValueError, 'outside all chip'):
            personal.register_owner(self.root, self.owner)
        self.ledger.chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'private'):
            approval.decide(*self.args)
        path = self.ledger/'record.json'
        personal.store(path, {'status': 'rejected'})
        with self.assertRaises(FileExistsError):
            personal.store(path, {'status': 'approved'})
        self.assertEqual(load_json(path), {'status': 'rejected'})

    def test_cli_rejects_legacy_policy_and_malformed_records(self):
        self.setup_project()
        args = ['hg1-decision', '--mode', 'undine', '--json', '--root', str(self.root), '--repo-id', '123',
                '--engine-root', str(self.temp), '--engine-sha', ENGINE, '--ci-sha', PIN]
        for old in (['personal-init'], [*args, '--decision', str(self.sub)], [*args, '--revoke', str(self.sub)],
                    [*args, '--compare', str(self.sub)], [*args, '--recover', str(self.sub)], [*args, '--recover-archive'],
                    ['hg1-trustful', *args[1:], '--register', '--repo', self.repo, '--approver', 'tester',
                     '--archive-host', 'unused']):
            with self.assertRaises(SystemExit) as rc, redirect_stderr(StringIO()):
                main(old)
            self.assertEqual(rc.exception.code, 2)
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(args), 2)
        self.assertIn('"result":"Blocked"', output.getvalue())
        owner = self.ledger/'owner.json'
        owner.write_bytes(canonical(dict(load_json(owner), schema='prism.hg1-policy/v1')))
        with self.assertRaisesRegex(ValueError, 'registration'):
            approval.decide(*self.args)

    def test_personal_revocation_and_local_retention_boundary(self):
        self.setup_project()
        self.lifecycle()
        self.assertEqual(self.cancel_approval()['status'], 'revoked')
        self.assertEqual(self.query(latest=True)['decision'], 'Revoke')
        with self.assertRaises(ValueError):
            self.cancel_approval()
        for opts in ({'status': True}, {'activate': True}):
            with self.assertRaises(ValueError):
                self.query(**opts)
        # An earlier complete local state is indistinguishable from one with no subsequent revocation.
        (self.ledger/'event-00000002.json').unlink()
        self.assertTrue(self.query(status=True)['work_released'])

    def test_partial_record_or_sequence_gap_blocks_history(self):
        self.setup_project()
        self.lifecycle()
        self.cancel_approval()
        event = self.ledger/'event-00000001.json'
        event.write_bytes(b'{')
        with self.assertRaises(ValueError):
            self.query(latest=True)
        event.unlink()
        with self.assertRaises(ValueError):
            self.query(latest=True)

    def test_exact_lifetime_legacy_schema_sequence_and_journal(self):
        self.setup_project()
        self.prepare()
        prompt = self.query()
        vote = self.cast(prompt)
        issued = vote['issued_at']
        def validate(data, now):
            return validate_decision(prompt['subject'], data, now, sequence=1, previous=None)
        self.assertIsNone(validate(vote, issued+86400))
        for now in (issued-1, issued+86401):
            with self.assertRaises(ValueError):
                validate(vote, now)
        for diff in ({'schema': 'prism.hg1-decision/v1'}, {'sequence': True}, {'sequence': 2},
                     {'previous': '1'*64}, {'checkpoint_run_id': RUN}, {'issued_at': True},
                     {'subject': dict(vote['subject'], work=['other'])}):
            with self.assertRaises(ValueError):
                validate(dict(vote, **diff), issued)
        journal = self.checkpoint.parent.parent/'journal.json'
        data = load_json(journal)
        data['completed']['checkpoint/hg1-'+vote['subject_sha256']]['value'] = False
        journal.write_bytes(canonical(data))
        with self.assertRaisesRegex(ValueError, 'checkpoint'):
            self.confirm()
        self.assertFalse(list(self.ledger.glob('event-*')))

    def merged_links(self, current):
        """GitHub may stop listing closed PRs on an otherwise unchanged workflow run."""
        pr = self.api['pulls/7']
        pr['id'] = 701
        run = self.api['actions/runs/42']
        run.update(pull_requests=[], head_branch=pr['head']['ref'])
        self.api[f'actions/workflows/prism-ci.yml/runs?event=pull_request&head_sha={self.head}&per_page=100'][
            'workflow_runs'][-1].update(pull_requests=[], head_branch=pr['head']['ref'])
        for sha in (self.head, current):
            self.api[f'commits/{sha}/pulls?per_page=2'] = [deepcopy(pr)]
        for job in self.api[JOBS]['jobs']:
            job['completed_at'] = '2025-01-01T00:00:00Z'

    def test_merged_pr_without_run_links_requires_signed_ci_and_both_commits(self):
        self.setup_project()
        self.prepare()
        run = self.api['actions/runs/42']
        links = run['pull_requests']
        run['pull_requests'] = []
        with self.assertRaisesRegex(ValueError, 'uniquely bound'):
            self.query()
        run['pull_requests'] = links
        ready = self.query()
        self.cast(ready)
        self.confirm()
        current = self.manual_merge()
        self.merged_links(current)
        active = self.query(activate=True)
        self.assertEqual(active['subject'], ready['subject'])
        self.assertEqual(active['anchor']['merged_sha'], current)
        self.assertTrue(active['signature_verified'] and active['work_released'])
        self.assertEqual(self.query(status=True), active)
        with self.assertRaisesRegex(ValueError, 'already activated'):
            self.query(activate=True)

    def test_missing_links_never_replace_a_conflict_or_a_different_signed_run(self):
        self.setup_project()
        self.prepare()
        challenge = self.query()
        self.cast(challenge)
        self.confirm()
        current = self.manual_merge()
        self.merged_links(current)
        ci = challenge['subject']['ci']
        args = dict(repo=self.repo, repo_id=123, number=7, engine_sha=ENGINE, ci_sha=PIN,
                    merged=current, approved_at=challenge['intent']['issued_at'], approved_ci=ci)
        with fake_api(self.api, repository=self.repo):
            self.assertEqual(observe(self.root, self.result, **args), ci)
            for wrong in (None, dict(ci, attempt=1), dict(ci, run_id=43),
                          dict(ci, execution_manifest_sha256='c'*64), dict(ci, merge_sha=current)):
                with self.subTest(signed=wrong), self.assertRaisesRegex(ValueError, 'signed'):
                    observe(self.root, self.result, **dict(args, approved_ci=wrong))

        run = 'actions/runs/42'
        page = next(k for k in self.api if '/runs?' in k)
        bad = [
            (run, lambda r: r.update(pull_requests=[deepcopy(self.api['pulls/7'])])),
            (run, lambda r: r.pop('pull_requests')),
            (run, lambda r: r.update(pull_requests=None)),
            (run, lambda r: r.update(pull_requests=[{'number': 8}])),
            (run, lambda r: r.update(pull_requests=[self.api['pulls/7']]*2)),
            (run, lambda r: r.update(head_branch='not-the-PR')),
            (page, lambda p: p['workflow_runs'][-1].pop('pull_requests')),
            (page, lambda p: p['workflow_runs'][-1].update(pull_requests=None)),
            (page, lambda p: p['workflow_runs'][-1].update(pull_requests=[{'number': 8}])),
            (page, lambda p: p['workflow_runs'][-1].update(head_branch='other')),
            (JOBS, lambda j: j['jobs'][0].pop('completed_at')),
            (JOBS, lambda j: j['jobs'][1].update(completed_at='2999-12-31T00:00:00Z')),
            (JOBS, lambda j: j['jobs'][1].update(name='governance / PRISM receipt invalid')),
        ]
        for sha in (current, self.head):
            key = f'commits/{sha}/pulls?per_page=2'
            for change in (lambda a: a.clear(), lambda a: a.append(deepcopy(a[0])),
                           lambda a: a[0].update(number=8), lambda a: a[0].update(id=700),
                           lambda a: a[0].update(state='open'), lambda a: a[0].update(merged_at=None),
                           lambda a: a[0].update(merge_commit_sha=self.merge),
                           lambda a: a[0]['base'].update(sha=PIN),
                           lambda a: a[0]['head'].update(sha=PIN),
                           lambda a: a[0]['head'].update(ref='wrong'),
                           lambda a: a[0]['base']['repo'].update(id=456),
                           lambda a: a[0]['head']['repo'].update(full_name='other/repo')):
                bad.append((key, change))
        for i, (endpoint, change) in enumerate(bad):
            table = deepcopy(self.api)
            change(table[endpoint])
            with self.subTest(case=i, endpoint=endpoint), fake_api(table, repository=self.repo), self.assertRaises(ValueError):
                observe(self.root, self.result, **args)

        def drift(key, data, reads):
            if key == f'commits/{current}/pulls?per_page=2' and reads == 2:
                data.clear()

        with fake_api(self.api, drift, repository=self.repo), self.assertRaisesRegex(ValueError, 'uniquely bound'):
            approval.decide(*self.args, activate=True)
        self.assertFalse(self.frozen.exists())

        def new_pr(key, data, reads):
            if key == 'pulls/7' and reads == 2:
                data['id'] += 1

        with fake_api(self.api, new_pr, repository=self.repo), self.assertRaisesRegex(ValueError, 'merged PR changed'):
            observe(self.root, self.result, **args)

    def test_separate_verifier_is_bound_to_one_strict_record_and_never_grants_on_check(self):
        self.setup_project()
        self.prepare()
        ready = self.query()
        self.cast(ready)
        self.confirm()
        current = self.manual_merge()
        self.merged_links(current)
        before = {f.name: f.read_bytes() for f in self.ledger.iterdir()}
        record = load_json(self.ledger/'event-00000001.json')
        target = dict(repo=self.repo, repo_id=123, pr=7, run_id=42, attempt=2, sequence=1,
                      subject_sha256=ready['subject_sha256'], decision_sha256=digest(record),
                      merged_sha=current, engine_sha=ENGINE, ci_sha=PIN)

        def scoped(*, scope=target, **opts):
            with personal.locked(self.root, 123) as (folder, owner), fake_api(self.api, repository=self.repo):
                return approval.decide_locked(folder, owner, *self.args, target=scope, **opts)

        with self.assertRaisesRegex(ValueError, 'symbolic-ref'):
            scoped(activate=True)
        git(self.root, 'switch', '-q', '-c', 'main')
        for k, v in target.items():
            with self.subTest(field=k), self.assertRaisesRegex(ValueError, 'wrong scoped'):
                scoped(scope=dict(target, **{k: v+1 if isinstance(v, int) else 'different'}), activate=True)
        with self.assertRaisesRegex(ValueError, 'wrong scoped'):
            scoped(scope=dict(target, sequence=True), activate=True)
        for selection in ({}, {'latest': True}, {'preflight': True, 'activate': True},
                          {'status': True, 'export_response': self.temp/'leak'}):
            with self.assertRaisesRegex(ValueError, 'scoped Strict'):
                scoped(**selection)
        with self.assertRaisesRegex(ValueError, 'scoped Strict'):
            scoped(scope=None, preflight=True)
        with patch('prism_runtime.approval.commit_parents', return_value=[self.head, self.base]):
            with self.assertRaisesRegex(ValueError, 'different signed test merge'):
                scoped(activate=True)
        with patch.dict(self.owner, schema=personal.TRUSTFUL), self.assertRaisesRegex(ValueError, 'scoped Strict'):
            approval.decide_locked(self.ledger, self.owner, *self.args, activate=True, target=target)
        with patch('prism_core.hg1.transition', return_value=None), self.assertRaises(ValueError):
            scoped(preflight=True)
        checked = scoped(preflight=True)
        self.assertEqual(checked['status'], 'verified_pending_activation')
        self.assertFalse(checked['g1_frozen'] or checked['work_released'] or checked['can_checkpoint'])
        self.assertEqual({f.name: f.read_bytes() for f in self.ledger.iterdir()}, before)
        with patch('prism_runtime.release.verify_local', side_effect=[None, ValueError('release drift')]):
            with self.assertRaisesRegex(ValueError, 'release drift'):
                scoped(activate=True)
        self.assertFalse(self.frozen.exists())
        activated = scoped(activate=True)
        self.assertEqual(scoped(status=True), activated)
        self.assertEqual(activated['anchor']['decision_sha256'], target['decision_sha256'])
        self.assertFalse(activated['can_promote'] or activated['can_merge'] or activated['can_tapeout'])
        self.assertEqual({f.name: f.read_bytes() for f in self.ledger.iterdir() if f != self.frozen}, before)
        with self.assertRaisesRegex(ValueError, 'already activated'):
            scoped(preflight=True)
        self.cancel_approval()
        with self.assertRaisesRegex(ValueError, 'no active'):
            scoped(status=True)

    def test_merge_time_and_main_must_follow_verified_ruling(self):
        self.setup_project()
        self.prepare()
        self.cast(self.query())
        self.confirm()
        current = self.manual_merge()
        self.api['git/ref/heads/main']['object']['sha'] = self.base
        with self.assertRaises(ValueError):
            self.query(activate=True)
        self.api['git/ref/heads/main']['object']['sha'] = current
        self.api['pulls/7']['merged_at'] = '2001-01-01T00:00:00Z'
        with self.assertRaisesRegex(ValueError, 'after approval'):
            self.query(activate=True)
        self.assertFalse((self.frozen).exists())

    def test_wrong_runner_receipt_manifest_or_replay_blocks_checkpoint(self):
        self.setup_project()
        self.prepare()
        for change in ('label', 'proof', 'runner', 'attempt'):
            table = deepcopy(self.api)
            gate, receipt = table[JOBS]['jobs']
            if change == 'proof':
                receipt['name'] = receipt['name'].partition('.')[0]+'.'+'e'*64
            elif change == 'label':
                gate['labels'] = ['ubuntu-24.04']
            elif change == 'runner':
                gate['runner_id'] = None
            else:
                gate['run_attempt'] = 1
            with fake_api(table, repository=REPO), self.assertRaises(ValueError):
                observe(self.root, self.result, repo=REPO, repo_id=123, number=7, engine_sha=ENGINE, ci_sha=PIN)
        with self.assertRaises(ValueError):
            gate_ci(*self.refs, mode='mock')
        retry = self.temp/'retry'
        with self.assertRaises(ValueError):
            gate_ci(*self.refs, mode='undine', engine_sha='f'*40, output=retry)
        self.assertFalse(retry.exists())
        self.assertEqual(gate_ci(*self.refs, mode='undine', engine_sha=ENGINE, output=retry), self.result)
        with self.assertRaises(FileExistsError):
            gate_ci(*self.refs, mode='undine', engine_sha=ENGINE, output=retry)
        def changed(folder, root, build):
            fixture_adapter(folder, root, build)
            p = folder/'EvidenceRecord.json'
            p.write_bytes(canonical(dict(load_json(p), path_abs_peak_na=99)))
        with patch.object(dac, 'execute', side_effect=changed), self.assertRaisesRegex(ValueError, 'disagrees'):
            self.query()
        policy = load_json(self.record)
        self.record.write_bytes(canonical(dict(policy, pi_run_id=CHECKPOINT)))
        with self.assertRaisesRegex(ValueError, 'different Pi review'):
            self.query()
        self.record.write_bytes(canonical(policy))
        self.pi.write_bytes(self.pi.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError, 'manifest'):
            self.query()
        self.assertFalse(list(self.ledger.glob('event-*')))

    def test_veto_changed_raw_and_forged_request_never_unlock(self):
        self.setup_project()
        veto = load_json(self.sub)
        veto['audit']['verdict'] = 'VETO'
        saved = self.sub.read_bytes()
        self.sub.write_bytes(canonical(veto))
        with self.assertRaisesRegex(ValueError, 'non-vetoed'):
            native.request_branch(*self.request_args[:7], digest(veto), self.work, self.pin, branch=True)
        self.sub.write_bytes(saved)
        req = native.request_branch(*self.request_args, branch=False)['request']
        raw = self.work/'evidence/simulation.raw'
        raw.write_bytes(raw.read_bytes()+b'_')
        with self.assertRaises(ValueError):
            native.request_branch(*self.request_args, branch=True)
        for key, value in (('contract_sha256', 'a'*64), ('l1_trace_sha256', 'a'*64), ('decision', 'Approve')):
            git(self.root, 'switch', '--detach', '-q', self.base)
            (self.root/native.REQUEST).write_bytes(canonical({**req, key: value}))
            head = commit(self.root, 'invalid HG1')
            with self.assertRaisesRegex(ValueError, 'request merge'):
                phase.diagnose(self.root, load_json(self.root/'governance/project.json'))
            git(self.root, 'switch', '--detach', '-q', self.base)
            output = self.temp/key/'runner'
            with self.assertRaises(ValueError):
                gate_ci(self.root, self.base, head, merge(self.root, head), mode='undine',
                        engine_sha=ENGINE, output=output)
            if key == 'l1_trace_sha256':
                # A validly shaped trace can only be disproved by actually measuring it.
                self.assertTrue((output/'evidence/ReviewManifest.json').is_file())
            else:
                self.assertFalse(output.parent.exists())
