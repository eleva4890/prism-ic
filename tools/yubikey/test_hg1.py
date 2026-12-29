"""Test-only WebAuthn credentials, temporary Git, simulated GitHub GETs and no physical device."""
from functools import partial
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe
import test_probe


@unittest.skipUnless(sys.platform == 'win32', 'Windows native UI')
class WindowsTests(unittest.TestCase):
    def test_hidden_rejection_form_requires_three_human_fields(self):
        import confirm
        import windows
        import tkinter as tk
        root = windows.application()
        root.withdraw()
        card = dict(action='Reject', repository='test/repo', repository_id=123, pr=7, run_id=42, attempt=2,
                    review='WARN', approver='test', sequence=1, issued_at=1700000000, context='未確認項目',
                    work=['W_dac'], watchlist=['PVT'], base_sha='a'*40, head_sha='b'*40, merge_sha='c'*40,
                    engine_sha='d'*40, ci_sha='e'*40, checkpoint='test', subject_sha256='f'*64, fingerprint='1'*64)
        received = []
        def session(python, args, handle, ask, progress):
            received.append(ask(card))
            return 'finished'
        def widgets(parent):
            for child in parent.winfo_children():
                yield child
                yield from widgets(child)
        def fill():
            buttons = [w for w in widgets(root) if isinstance(w, tk.Button) and w['text'] == confirm.BUTTONS['Reject']]
            if not buttons or buttons[0]['state'] != 'normal':
                root.after(20, fill)
                return
            button, = buttons
            button.invoke()
            if button['state'] != 'normal':
                root.destroy()
                return
            for entry, tag in zip((w for w in widgets(root) if isinstance(w, tk.Entry)), confirm.TAGS, strict=True):
                entry.insert(0, tag + '入力')
            button.invoke()
            root.after(300, root.destroy)
        root.after(30, fill)
        root.after(5000, root.destroy)
        with patch.object(windows, 'application', return_value=root), patch.object(confirm, 'session', session):
            confirm.window('unused', [])
        self.assertEqual(received, [{tag: tag + '入力' for tag in confirm.TAGS}])

    def test_native_confirmation_and_cancel_before_device(self):
        import confirm
        import windows
        from fido2.client import windows as api
        fixture = test_probe.ProbeTests()
        fixture.setUp()
        server = probe.verifier(confirm.RP, 'test', fixture.trust)
        user = probe.PublicKeyCredentialUserEntity(id=b'x'*32, name='test', display_name='test')
        send = partial(fixture.exchange, rp=confirm.RP)
        key = probe.register(server, send, user)
        probe.authenticate(server, send, key, user.id)
        self.assertNotEqual(probe.RP, confirm.RP)
        with self.assertRaises(probe.Stopped):
            windows.assertion(fixture.options['authenticate'], key.credential_id)
        for choice in confirm.TITLES:
            with self.subTest(choice=choice), patch.object(api, 'WEBAUTHN') as native:
                register = choice == 'Register'
                card = {'action': choice, 'approver': 'test'}
                with patch.object(windows, 'receive', return_value={'card': card}), self.assertRaisesRegex(
                        probe.Stopped, 'cancelled'):
                    confirm.interact(None, 1, lambda _: None, self.fail, registering=register, revoking=choice == 'Revoke')
                native.WebAuthNAuthenticatorMakeCredential.assert_not_called()
                native.WebAuthNAuthenticatorGetAssertion.assert_not_called()
                native.WebAuthNAuthenticatorMakeCredential.side_effect = OSError('cancel')
                native.WebAuthNAuthenticatorGetAssertion.side_effect = OSError('cancel')
                options = fixture.options['register' if register else 'authenticate']
                with patch.object(windows, 'receive', side_effect=[{'card': card}, {'options': options}]), \
                        patch.object(windows, 'send'), self.assertRaises(windows.ClientError):
                    confirm.interact(None, 1, lambda _: {}, lambda _: None, registering=register, revoking=choice == 'Revoke')
                self.assertEqual(native.WebAuthNAuthenticatorMakeCredential.call_count, int(register))
                self.assertEqual(native.WebAuthNAuthenticatorGetAssertion.call_count, int(not register))


@unittest.skipUnless(sys.platform == 'linux', 'WSL verifier')
class BridgeTests(unittest.TestCase):
    def setUp(self):
        package = Path(__file__).resolve().parents[2]/'packages/prism-cli'
        sys.path.extend([str(package/'tests'), str(package/'tests_legacy'), str(package)])
        import bridge
        import test_undine_ci as ci
        self.bridge, self.ci = bridge, ci
        self.chip = ci.UndineCITests()
        self.addCleanup(self.chip.doCleanups)
        self.chip.setup_project(register=False)
        self.key = test_probe.ProbeTests()
        self.key.setUp()
        self.server = probe.verifier(bridge.personal.RP, 'test', self.key.trust)
        self.send = partial(self.key.exchange, rp=bridge.personal.RP)

    def enroll(self, *, send=None, accept=True):
        return self.bridge.enroll(self.chip.root, 123, self.chip.repo, 'tester', self.server,
                                  lambda _: {'confirm': accept, 'feedback': {}}, send or self.send)

    def test_registration_uses_the_runtime_declaration_and_rejects_conflicts(self):
        root = self.chip.root
        self.assertEqual(self.bridge.project_mode(root), 'undine')
        doc = json.loads((root/'governance/project.json').read_text())
        doc['mode'] = 'chip'
        (root/'prism.json').write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            self.bridge.project_mode(root)
        other = self.chip.temp/'generic'
        other.mkdir()
        (other/'prism.json').write_text(json.dumps(doc))
        self.assertEqual(self.bridge.project_mode(other), 'chip')
        doc['mode'] = 'mock'
        (other/'prism.json').write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, 'Strict requires'):
            self.bridge.project_mode(other)

    def test_enrollment_cancel_bad_signature_and_no_overwrite(self):
        with self.assertRaises(probe.Stopped):
            self.enroll(accept=False, send=self.fail)
        with self.assertRaises(ValueError):
            self.enroll(send=partial(self.send, fault='key'))
        self.assertFalse(self.chip.ledger.exists())
        self.assertEqual(self.enroll()['status'], 'registered')
        with self.assertRaises(ValueError):
            self.enroll(send=self.fail)

    def prepare(self, choice='Approve'):
        self.enroll()
        self.chip.prepare()
        self.vote = self.chip.cast(self.chip.query(), choice)
        self.feedback = {'Reject理由': '電力超過', '追加制約': '配分内', '方針ヒント': '再測定'} if choice == 'Reject' else {}
        self.event = self.chip.ledger/'event-00000001.json'

    def ask(self, card):
        self.assertEqual(card['action'], self.vote['decision'])
        self.assertEqual(card['subject_sha256'], self.vote['subject_sha256'])
        self.assertEqual(card['work'], ['W_dac'])
        return {'confirm': True, 'feedback': self.feedback}

    def sign(self, owner, challenge):
        return self.bridge.authenticate(self.server, owner, challenge, self.send)

    def confirm(self, prompt=None, auth=None):
        chip = self.chip
        with self.ci.fake_api(chip.api, repository=chip.repo):
            return self.bridge.confirmation.confirm(*chip.args, chip.checkpoint.parent.parent,
                                               prompt=prompt or self.ask, authenticate=auth or self.sign)

    def revoke(self, auth=None):
        def ask(card):
            self.assertEqual(card['action'], 'Revoke')
            self.assertEqual(card['previous'], self.bridge.digest(self.vote))
            return {'confirm': True, 'feedback': {}}
        return self.bridge.confirmation.revoke(self.chip.root, 123, prompt=ask, authenticate=auth or self.sign)

    def recorded(self, status):
        self.assertEqual(self.chip.query(latest=True)['status'], 'empty_history')
        self.assertEqual(self.confirm(), {'status': status, 'subject_sha256': self.vote['subject_sha256'],
                                          'sequence': 1, 'approval_mode': 'strict', 'decision_recorded': True, 'can_merge': False,
                                          'work_released': False, 'can_tapeout': False})
        self.assertFalse(self.chip.frozen.exists())
        row = self.ci.load_json(self.event)
        self.assertEqual(row['response']['signed'], {**self.vote, **self.feedback})
        self.assertEqual(row['checkpoint']['vote'], self.vote)
        with self.assertRaisesRegex(ValueError, 'already'):
            self.confirm(prompt=self.fail, auth=self.fail)
        with self.assertRaises(ValueError):
            self.chip.query(activate=True)
        self.assertFalse(self.chip.frozen.exists())
        return row

    def work_status(self, code):
        chip = self.chip
        with redirect_stdout(StringIO()) as out:
            result = self.ci.main(['undine-work', '--root', str(chip.root), '--mode', 'undine', '--repo-id', '123',
                                   '--engine-root', str(chip.temp), '--engine-sha', self.ci.ENGINE,
                                   '--ci-sha', self.ci.PIN, '--json', '--status'])
        self.assertEqual(result, code)
        return json.loads(out.getvalue())

    def test_approval_manual_merge_freeze_and_revocation(self):
        self.prepare()
        chip = self.chip
        row = self.recorded('approved_pending_merge')
        merged = chip.manual_merge()
        active = chip.query(activate=True)
        self.assertTrue(active['g1_frozen'] and active['work_released'])
        self.assertEqual(active['anchor']['work'], ['W_dac'])
        self.assertEqual(active['anchor']['merged_sha'], merged)
        self.assertFalse(active['can_merge'] or active['can_tapeout'])
        self.assertEqual(chip.query(status=True), active)
        self.assertEqual(self.work_status(0)['node'], 'W_dac')
        with patch('prism_runtime.webauthn.version', side_effect=ImportError):
            self.assertEqual(self.work_status(2)['result'], 'Blocked')
        with self.assertRaisesRegex(ValueError, 'already'):
            chip.query(activate=True)
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            self.bridge.confirmation.revoke(chip.root, 123, prompt=lambda _: {}, authenticate=self.fail)
        with self.assertRaisesRegex(ValueError, 'assertion'):
            self.revoke(auth=lambda *_: row['response']['assertion'])
        self.assertEqual(chip.query(status=True), active)
        with patch.object(self.bridge.confirmation, 'token_bytes', return_value=bytes.fromhex(row['response']['binding']['nonce'])):
            with self.assertRaisesRegex(ValueError, 'policy denied revoke'):
                self.revoke()
        self.assertEqual(self.revoke(), {'status': 'revoked', 'sequence': 2, 'approval_mode': 'strict', 'decision_recorded': True,
                                         'subject_sha256': self.vote['subject_sha256'], 'can_merge': False,
                                         'work_released': False, 'can_tapeout': False})
        for op in (partial(chip.query, activate=True), partial(chip.query, status=True), self.revoke):
            with self.assertRaises(ValueError):
                op()
        self.assertEqual(self.work_status(2)['result'], 'Blocked')
        self.assertEqual(chip.query(latest=True)['decision'], 'Revoke')
        copy = chip.temp/'revocation.json'
        self.assertEqual(chip.query(export_response=copy)['decision'], 'Revoke')
        self.assertEqual(self.ci.load_json(copy)['signed']['decision'], 'Revoke')

    def test_reject_feedback_and_reverified_history(self):
        self.prepare('Reject')
        with self.assertRaisesRegex(ValueError, 'rejection fields'):
            self.confirm(prompt=lambda _: {'confirm': True, 'feedback': {'Reject理由': '不足'}}, auth=self.fail)
        self.recorded('rejected')
        summary = self.chip.query(latest=True)
        self.assertEqual(summary['replan'], '[Reject理由] 電力超過\n[追加制約] 配分内\n[方針ヒント] 再測定')
        self.assertFalse(summary['work_released'])
        with self.assertRaisesRegex(ValueError, 'no approval'):
            self.revoke()
        for path, value in [
                (('signed', '追加制約'), '変更'), (('signed', 'decision'), 'Approve'),
                (('binding', 'nonce'), 'e'*64), (('binding', 'brief_sha256'), 'f'*64),
                (('binding', 'display_sha256'), 'd'*64), (('assertion', 'response', 'signature'), 'AAAA')]:
            with self.subTest(path=path):
                row = self.ci.load_json(self.event)
                target = row['response']
                for field in path[:-1]:
                    target = target[field]
                original = target[path[-1]]
                target[path[-1]] = value
                self.write_row(row)
                with self.assertRaisesRegex(ValueError, 'assertion'):
                    self.chip.query()
                target[path[-1]] = original
                self.write_row(row)
        row = self.ci.load_json(self.event)
        row['checkpoint']['journal_sha256'] = 'f'*64
        self.write_row(row)
        with self.assertRaisesRegex(ValueError, 'policy denied reject'):
            self.chip.query()

    def write_row(self, row):
        self.event.write_bytes(self.bridge.canonical(row))

    def test_export_is_read_only(self):
        self.prepare()
        chip = self.chip
        original = self.recorded('approved_pending_merge')
        backup = chip.temp/'backup.json'
        for path in (chip.root/'copy.json', chip.ledger/'copy.json'):
            with self.assertRaises(ValueError):
                chip.query(export_response=path)
        self.assertEqual(chip.query(export_response=backup)['status'], 'response_exported')
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.ci.load_json(backup), original['response'])
        with self.assertRaises(FileExistsError):
            chip.query(export_response=backup)
        for opts in ({'revoke': backup}, {'decision': backup, 'checkpoint': chip.checkpoint}):
            with self.assertRaises(TypeError):
                chip.query(**opts)
        self.assertEqual(self.ci.load_json(self.event), original)

    def test_missing_or_modified_local_freeze_blocks_work(self):
        self.prepare()
        self.recorded('approved_pending_merge')
        self.chip.manual_merge()
        self.chip.query(activate=True)
        self.chip.frozen.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'policy denied work'):
            self.chip.query(status=True)
        self.assertEqual(self.work_status(2)['result'], 'Blocked')
        self.chip.frozen.unlink()
        self.assertEqual(self.work_status(2)['result'], 'Blocked')

    def test_partial_local_commit_cannot_authorize(self):
        self.prepare()
        def interrupted(path, value):
            self.assertEqual(path, self.event)
            path.write_bytes(b'{')
            raise OSError('interrupted')
        with patch.object(self.bridge.personal, 'store', interrupted), self.assertRaises(OSError):
            self.confirm()
        with self.assertRaises(ValueError):
            self.chip.query(latest=True)
        self.assertFalse(self.chip.frozen.exists())

    def test_authenticated_then_ci_change_stale_assertion_and_concurrent_commit(self):
        self.prepare()
        job = self.chip.api[self.ci.JOBS]['jobs'][0]
        saved = {}
        def changed(owner, challenge):
            saved['response'] = self.sign(owner, challenge)
            job['run_attempt'] = 1
            return saved['response']
        with self.assertRaisesRegex(ValueError, 'machine receipt'):
            self.confirm(auth=changed)
        job['run_attempt'] = 2
        with self.assertRaisesRegex(ValueError, 'assertion'):
            self.confirm(auth=lambda *_: saved['response'])
        self.assertFalse(self.event.exists())
        journal = self.chip.checkpoint.parent.parent/'journal.json'
        original = journal.read_bytes()
        def change_foreground(owner, challenge):
            assertion = self.sign(owner, challenge)
            data = self.ci.load_json(journal)
            data['completed']['checkpoint/hg1-'+self.vote['subject_sha256']]['value'] = False
            journal.write_bytes(self.bridge.canonical(data))
            return assertion
        with self.assertRaisesRegex(ValueError, 'different checkpoint vote'):
            self.confirm(auth=change_foreground)
        journal.write_bytes(original)
        self.assertFalse(self.event.exists())
        def raced(owner, challenge):
            answer = self.sign(owner, challenge)
            self.assertEqual(self.confirm()['status'], 'approved_pending_merge')
            return answer
        with self.assertRaisesRegex(ValueError, 'already'):
            self.confirm(auth=raced)
        self.assertEqual(list(self.chip.ledger.glob('event-*')), [self.event])
        self.assertFalse(self.chip.frozen.exists())

    def test_ledger_checks_authenticator_flags_origin_and_credential(self):
        from prism_core.attestation import webauthn_challenge
        self.prepare()
        row = self.recorded('approved_pending_merge')
        owner = self.ci.load_json(self.chip.ledger/'owner.json')
        bundle = row['response']
        challenge = webauthn_challenge(owner, bundle['signed'], bundle['binding'])
        for fault in ('challenge', 'origin', 'cross', 'rp', 'up', 'uv', 'id', 'backup', 'signature', 'key', 'user'):
            with self.subTest(fault=fault):
                bundle['assertion'] = self.bridge.authenticate(self.server, owner, challenge, partial(self.send, fault=fault))
                self.write_row(row)
                with self.assertRaisesRegex(ValueError, 'assertion'):
                    self.chip.query(latest=True)
        self.assertFalse(self.chip.frozen.exists())

    def test_rejection_content_and_deadline_remain_bound(self):
        self.prepare('Reject')
        bridge = self.bridge
        issued = self.vote['issued_at']
        challenges = []
        def capture(owner, challenge):
            challenges.append(challenge)
            return False
        with patch.object(bridge.confirmation, 'token_bytes', return_value=b'x'*32):
            with self.assertRaisesRegex(ValueError, 'authentication incomplete'):
                self.confirm(auth=capture)
            self.feedback['追加制約'] = '静止電流を再確認'
            with self.assertRaisesRegex(ValueError, 'authentication incomplete'):
                self.confirm(auth=capture)
        self.assertNotEqual(challenges[0], challenges[1])
        with patch.object(bridge.confirmation, 'monotonic', side_effect=[0, 121]):
            with self.assertRaisesRegex(ValueError, 'expired'):
                self.confirm()
        with patch.object(bridge.confirmation, 'time', return_value=issued - 1):
            with self.assertRaisesRegex(ValueError, 'future'):
                self.confirm(auth=self.fail)
        with (patch.object(bridge.confirmation, 'time', side_effect=[issued, issued + 86400, issued + 86400, issued + 86401]),
              patch.object(bridge.personal, 'time', return_value=issued + 86401)):
            with self.assertRaisesRegex(ValueError, 'stale'):
                self.confirm()
        self.assertFalse(self.event.exists())
        self.assertFalse(self.chip.frozen.exists())


if __name__ == '__main__':
    unittest.main()
