"""Isolated regression tests. Only this test peer accepts a disposable issuer."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance as trial
import probe
import test_probe

if TYPE_CHECKING or sys.platform == 'win32':
    import acceptance_windows as ui
    import confirm
    import windows


def peer():
    from cryptography import x509
    cert = x509.load_der_x509_certificate(bytes.fromhex(sys.stdin.buffer.readline(4096).decode().strip()))
    with patch.object(probe, 'issuers', return_value={cert.subject: cert}):
        source, _ = trial.exercise(False)
    print(json.dumps({'step': 'simulated', 'hardware_tested': False, 'source_sha256': source}), flush=True)


@unittest.skipUnless(sys.platform == 'win32', 'Windows and WSL pipes')
class WindowsTests(unittest.TestCase):
    def error(self, code):
        cause = OSError()
        setattr(cause, 'winerror', code)
        return windows.ClientError.ERR.OTHER_ERROR(cause)

    def test_only_explicit_windows_cancellation_counts(self):
        for code in (1223, 0x800704C7, 0x80090036, 0x800704C7 - 2**32, 0x80090036 - 2**32):
            self.assertTrue(ui.cancelled(self.error(code)))
        for other in (None, 0, 1460, 0x800705B4, 0x80090027, 0x80090030):
            self.assertFalse(ui.cancelled(self.error(other)))
        self.assertFalse(ui.cancelled(windows.ClientError.ERR.TIMEOUT(self.error(1223).cause)))

    def test_abort_accidental_signature_timeout_and_wrong_scope_never_advance(self):
        registration = dict(test_stage='Register', action='Register', repository='fixture', repository_id=123,
                            approver=trial.USER)
        cancel = dict(registration, test_stage='Cancel', action='Approve', subject_sha256='f'*64,
                      sequence=1, fingerprint='a'*64)
        for change in ({'test_stage': 'Reject'}, {'approver': 'elsewhere'}, {'repository_id': 1}):
            with patch.object(windows, 'receive', return_value={'card': dict(registration, **change)}), \
                    self.assertRaisesRegex(probe.Stopped, 'message'):
                ui.steps(None, 1, self.fail, self.fail)
        with patch.object(windows, 'receive', return_value={'card': registration}), \
                patch.object(windows, 'send', self.fail), self.assertRaisesRegex(probe.Stopped, 'cancelled'):
            ui.steps(None, 1, lambda _: None, self.fail)
        for outcome, error in [((b'id', 'accidental'), probe.Stopped), (self.error(1460), windows.ClientError),
                               (self.error(1223), windows.ClientError)]:
            with patch.object(windows, 'receive', side_effect=[{'card': registration}, {'card': cancel}]), \
                    patch.object(windows, 'send') as sent, patch.object(ui, 'monotonic', side_effect=[0, 121]), \
                    patch.object(confirm, 'device_assertion', side_effect=[(b'id', 'possession'), outcome]), \
                    self.assertRaises(error):
                ui.steps(None, 1, lambda _: {}, lambda _: None)
            self.assertEqual([call.args[1] for call in sent.call_args_list],
                             [{'confirm': True, 'feedback': {}}, 'possession', {'confirm': True, 'feedback': {}}])

    def test_aborted_run_replaces_previous_summary_and_omits_private_data(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder/'hg1-acceptance-prism.json'
        path.write_text('old run')
        def abort(source, *, handle, ask, progress):
            ask({'test_stage': 'Reject'})
            raise windows.Stopped('cancelled')
        with patch.object(windows, 'HOME', folder), patch.object(ui, 'session', abort), \
                self.assertRaisesRegex(probe.Stopped, 'cancelled'):
            ui.run(None, lambda _: {'Reject理由': 'private'}, self.fail)
        report = json.loads(path.read_text())
        self.assertEqual(report['scope'], trial.SCOPE)
        self.assertEqual((report['status'], report['stage'], report['stages']), ('stopped', 'Reject', []))
        self.assertFalse(report['hardware_tested'])
        self.assertNotIn('private', path.read_text())

    def test_actual_entry_point_aborts_before_authenticator(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(windows, 'HOME', folder), patch.object(confirm, 'device_assertion', self.fail), \
                self.assertRaisesRegex(probe.Stopped, 'cancelled'):
            ui.run(1, lambda _: None, self.fail)
        report = json.loads((folder/'hg1-acceptance-prism.json').read_text())
        self.assertEqual((report['stage'], report['status']), ('Register', 'stopped'))
        self.assertFalse(report['hardware_tested'])

    def test_stale_snapshot_stops_before_any_prompt(self):
        with patch.object(confirm, 'device_assertion', self.fail), self.assertRaisesRegex(probe.Stopped, 'acceptance_source'):
            ui.session('0'*64, ask=self.fail)

    def test_incomplete_or_changed_trial_never_completes(self):
        source = trial.source_digest()
        result = {'step': 'complete', 'scope': trial.SCOPE, 'source_sha256': source, 'rp': confirm.RP,
                  'stages': list(trial.STAGES), 'hardware_tested': True}
        for invalid in ({'hardware_tested': False}, {'hardware_tested': 1}, {'source_sha256': '0'*64},
                        {'scope': 'probe-only'}, {'stages': list(trial.STAGES[:-1])}):
            with patch.object(confirm, 'wsl_process') as process, patch.object(ui, 'steps'), \
                    patch.object(windows, 'receive', return_value=dict(result, **invalid)), \
                    self.assertRaisesRegex(probe.Stopped, 'message'):
                process.return_value.__enter__.return_value.wait.return_value = 0
                ui.session(source)

    def test_hidden_form_and_real_pipes_with_simulated_key(self):
        import tkinter as tk
        from cryptography.hazmat.primitives.serialization import Encoding
        from fido2.webauthn import AuthenticationResponse, RegistrationResponse
        fixture = test_probe.ProbeTests()
        fixture.setUp()
        cancelled = self.error(0x800704C7)
        calls: list[str] = []
        clicks: list[str] = []
        finished: list[bool] = []

        def response(kind, options):
            wire = fixture.exchange(kind, SimpleNamespace(public_key=options), rp=confirm.RP)
            cls = RegistrationResponse if kind == 'register' else AuthenticationResponse
            return cls.from_dict(wire)

        class Device:
            def make_credential(self, options):
                calls.append('create')
                return response('register', options)

            def get_assertion(self, options):
                calls.append('get')
                if len(calls) == 3:
                    raise cancelled
                return SimpleNamespace(get_response=lambda _: response('authenticate', options))

        def simulation(handle, ask, progress):
            with confirm.wsl_process('/usr/bin/python3', 'tools/yubikey/test_acceptance.py', ['--peer'], 90) as proc:
                ca, = fixture.trust.values()
                proc.stdin.write(ca.public_bytes(Encoding.DER).hex().encode() + b'\n')
                proc.stdin.flush()
                ui.steps(proc, handle, ask, progress)
                result = windows.receive(proc, 'simulated')
                self.assertEqual(result, {'step': 'simulated', 'hardware_tested': False,
                                          'source_sha256': trial.source_digest()})
                self.assertEqual(proc.wait(timeout=10), 0)
                finished.append(True)
            # This test must never display a real acceptance result.
            raise windows.Stopped('cancelled')

        root = windows.application()
        root.withdraw()
        def widgets(parent):
            for child in parent.winfo_children():
                yield child
                yield from widgets(child)
        def click():
            for button in (w for w in widgets(root) if isinstance(w, tk.Button) and w['state'] == 'normal'):
                if button['text'] == '閉じる':
                    button.invoke()
                    return
                if len(clicks) >= len(trial.STAGES):
                    continue
                stage = trial.STAGES[len(clicks)]
                if button['text'] != ui.LABELS[stage][1]:
                    continue
                if stage == 'Reject':
                    button.invoke()
                    if button['state'] != 'normal':
                        root.destroy()
                        return
                    for field in (w for w in widgets(root) if isinstance(w, tk.Entry)):
                        field.insert(0, '試験入力')
                clicks.append(stage)
                button.invoke()
            root.after(35, click)
        root.after(35, click)
        root.after(100000, root.destroy)
        with patch.object(windows, 'application', return_value=root), \
                patch.object(windows, 'WindowsClient', return_value=Device()), patch.object(ui, 'save', self.fail):
            confirm.card_window(simulation, test_view=ui.view)
        self.assertEqual(tuple(clicks), trial.STAGES)
        self.assertEqual(calls, ['create'] + ['get']*5)
        self.assertEqual(finished, [True])


@unittest.skipUnless(sys.platform == 'linux', 'WSL verifier')
class BackendTests(unittest.TestCase):
    def test_preflight_never_prompts_or_signs_and_cleans_up(self):
        from os import environ
        home = environ.get('HOME')
        with patch.object(probe, 'exchange', self.fail):
            source, rp = trial.exercise(True)
        self.assertEqual(source, trial.source_digest())
        self.assertEqual(rp, 'prism-hg1.invalid')
        self.assertEqual(environ.get('HOME'), home)

    def test_unpinned_issuer_cannot_run_acceptance(self):
        fixture = test_probe.ProbeTests()
        fixture.setUp()
        bridge, _, _ = trial.dependencies()
        def send(kind, options):
            return fixture.exchange(kind, options, rp=bridge.personal.RP)
        with patch.object(probe, 'exchange', send), \
                patch.object(bridge, 'prompt', return_value={'confirm': True, 'feedback': {}}), \
                self.assertRaisesRegex(probe.Stopped, 'issuer'):
            trial.exercise(False)
        self.assertEqual(list(fixture.options), ['register'])

    def test_signature_cannot_substitute_for_device_cancel(self):
        fixture = test_probe.ProbeTests()
        fixture.setUp()
        bridge, _, _ = trial.dependencies()
        def send(kind, options):
            return fixture.exchange(kind, options, rp=bridge.personal.RP)
        with patch.object(probe, 'issuers', return_value=fixture.trust), patch.object(probe, 'exchange', send), \
                patch.object(bridge, 'prompt', return_value={'confirm': True, 'feedback': {}}) as prompt, \
                self.assertRaisesRegex(ValueError, 'expected Windows cancellation'):
            trial.exercise(False)
        self.assertEqual([call.args[0]['test_stage'] for call in prompt.call_args_list], ['Register', 'Cancel'])

    def test_merge_requires_separate_consent(self):
        fixture = test_probe.ProbeTests()
        fixture.setUp()
        bridge, ci, _ = trial.dependencies()
        stages = []
        def prompt(card):
            stages.append(card['test_stage'])
            return {'confirm': stages[-1] != 'Merge', 'feedback': {}}
        def send(kind, options):
            if stages[-1] == 'Cancel':
                return {'event': 'device_cancelled'}
            return fixture.exchange(kind, options, rp=bridge.personal.RP)
        with patch.object(probe, 'issuers', return_value=fixture.trust), patch.object(probe, 'exchange', send), \
                patch.object(bridge, 'prompt', prompt), patch.object(ci.UndineCITests, 'manual_merge', self.fail), \
                self.assertRaisesRegex(ValueError, 'incomplete isolated HG1 acceptance'):
            trial.exercise(False)
        self.assertEqual(stages, ['Register', 'Cancel', 'Approve', 'Merge'])


if __name__ == '__main__':
    if sys.platform == 'linux' and sys.argv[1:] == ['--peer']:
        peer()
    else:
        unittest.main()
