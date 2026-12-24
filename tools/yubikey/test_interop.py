"""Opt-in Windows ↔ Ubuntu pipe test. No real device or production inputs."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe


def linux(action):
    import test_hg1
    from cryptography import x509
    fixture = test_hg1.BridgeTests()
    try:
        fixture.setUp()
        bridge, chip = fixture.bridge, fixture.chip
        # Only this isolated fixture accepts the disposable issuer sent by the test process.
        cert = x509.load_der_x509_certificate(bytes.fromhex(sys.stdin.buffer.readline(4096).decode().strip()))
        server = probe.verifier(bridge.personal.RP, 'In-memory test', {cert.subject: cert})
        def register_prompt(card):
            if action == 'Register':
                return bridge.prompt(card)
            return {'confirm': True, 'feedback': {}}
        result = bridge.enroll(chip.root, 123, chip.repo, 'tester', server, register_prompt, probe.exchange)
        if action != 'Register':
            chip.prepare()
            chip.cast(chip.query(), 'Approve' if action == 'Revoke' else action)
            def sign(owner, nonce):
                return bridge.authenticate(server, owner, nonce, probe.exchange)
            with fixture.ci.fake_api(chip.api, repository=chip.repo):
                result = bridge.confirmation.confirm(*chip.args, chip.checkpoint.parent.parent,
                                               prompt=register_prompt if action == 'Revoke' else bridge.prompt,
                                               authenticate=sign)
            if action == 'Revoke':
                result = bridge.confirmation.revoke(chip.root, 123, prompt=bridge.prompt, authenticate=sign)
        expected = {'Register': 0, 'Approve': 1, 'Reject': 1, 'Revoke': 2}[action]
        fixture.assertEqual(len(list(chip.ledger.glob('event-*'))), expected)
        fixture.assertFalse(chip.frozen.exists())
        bridge.emit({'step': 'done', 'result': result})
    finally:
        fixture.doCleanups()


def windows_test(python):
    import os
    import subprocess
    from threading import Timer
    from types import SimpleNamespace
    from unittest.mock import patch
    import confirm
    import test_probe
    import windows
    from cryptography.hazmat.primitives.serialization import Encoding
    from fido2.webauthn import RegistrationResponse, AuthenticationResponse, PublicKeyCredentialRequestOptions

    if not python.startswith('/'):
        raise ValueError('expected an absolute path to WSL Python')
    for action in confirm.TITLES:
        fixture = test_probe.ProbeTests()
        fixture.setUp()
        def response(kind, options):
            wire = fixture.exchange(kind, SimpleNamespace(public_key=options), rp=confirm.RP)
            cls = RegistrationResponse if kind == 'register' else AuthenticationResponse
            return cls.from_dict(wire)

        class Device:
            def make_credential(self, options):
                return response('register', options)

            def get_assertion(self, options):
                return SimpleNamespace(get_response=lambda _: response('authenticate', options))

        def ask(card):
            fixture.assertEqual(card['action'], action)
            fixture.assertIn('tester', confirm.describe(card))
            return {key: '入力試験' for key in confirm.TAGS} if action == 'Reject' else {}

        cmd = [str(Path(os.environ['SystemRoot'])/'System32/wsl.exe'), *windows.wsl_target(windows.GATE_ENGINE),
               python, '-I', '-B', 'tools/yubikey/test_interop.py', '--fixture', action]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=windows.NO_WINDOW) as proc:
            timer = Timer(60, proc.kill)
            timer.start()
            try:
                assert proc.stdin is not None
                ca, = fixture.trust.values()
                proc.stdin.write(ca.public_bytes(Encoding.DER).hex().encode() + b'\n')
                proc.stdin.flush()
                if action != 'Register':
                    options = windows.creation(windows.receive(proc, 'register')['options'], rp=confirm.RP)
                    windows.send(proc, response('register', options))
                    for _ in range(2 if action == 'Revoke' else 1):
                        request = windows.receive(proc, 'authenticate')['options']
                        windows.send(proc, response('authenticate', PublicKeyCredentialRequestOptions.from_dict(request)))
                with patch.object(windows, 'WindowsClient', return_value=Device()):
                    result = confirm.interact(proc, 1, ask, lambda _: None, registering=action == 'Register',
                                              revoking=action == 'Revoke')
                fixture.assertIn('登録完了' if action == 'Register' else confirm.OUTCOMES[action][1], result)
                print(action, 'OK')
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()


if __name__ == '__main__':
    if sys.platform == 'win32' and len(sys.argv) == 2:
        windows_test(sys.argv[1])
    elif (sys.platform == 'linux' and len(sys.argv) == 3 and sys.argv[1] == '--fixture'
          and sys.argv[2] in ('Register', 'Approve', 'Reject', 'Revoke')):
        linux(sys.argv[2])
    else:
        sys.exit(2)
