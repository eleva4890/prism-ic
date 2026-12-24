"""Exercise both ceremonies using disposable test keys, never a production registration."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fido2.attestation import InvalidSignature
from fido2.cose import ES256
from fido2.webauthn import (
    AttestationObject, AttestedCredentialData, AuthenticationResponse, AuthenticatorAssertionResponse,
    AuthenticatorAttestationResponse, AuthenticatorData, CollectedClientData, RegistrationResponse,
)

FLAGS = AuthenticatorData.FLAG


def disposable_keys():
    key = ec.generate_private_key(ec.SECP256R1())
    issuer = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'Disposable fixture CA')])
    name = x509.Name([
        x509.NameAttribute(x509.NameOID.COUNTRY_NAME, 'JP'),
        x509.NameAttribute(x509.NameOID.ORGANIZATION_NAME, 'Fixture'),
        x509.NameAttribute(x509.NameOID.ORGANIZATIONAL_UNIT_NAME, 'Authenticator Attestation'),
        x509.NameAttribute(x509.NameOID.COMMON_NAME, 'Test only'),
    ])

    def certificate(subject, public, is_ca):
        now = datetime.now(timezone.utc)
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(ca_name)
                .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(minutes=5))
                .serial_number(x509.random_serial_number()).public_key(public)
                .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), True)
                .sign(issuer, hashes.SHA256()))

    ca = certificate(ca_name, issuer.public_key(), True)
    leaf = certificate(name, key.public_key(), False).public_bytes(serialization.Encoding.DER)
    return key, leaf, {ca_name: ca}


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.attester, self.leaf, self.trust = disposable_keys()
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.key_id = b'temporary-key'
        self.options = {}

    def exchange(self, kind, request, *, fault=None, target='authenticate', rp=probe.RP):
        options = request.public_key
        wire = json.loads(json.dumps(dict(options)))
        self.options[kind] = wire
        create = kind == 'register'
        if sys.platform == 'win32':
            import windows
            options = windows.creation(wire, rp=rp) if create else windows.assertion(wire, self.key_id, rp=rp)
        if kind != target:
            fault = None
        client = CollectedClientData.create(
            'webauthn.create' if create else 'webauthn.get',
            b'stale' if fault == 'challenge' else options.challenge,
            'https://other.invalid' if fault == 'origin' else 'https://' + rp,
            cross_origin=fault == 'cross',
        )
        flags = FLAGS.UP | FLAGS.UV
        if fault == 'uv':
            flags &= ~FLAGS.UV
        if fault == 'up':
            flags &= ~FLAGS.UP
        if fault == 'backup':
            flags |= FLAGS.BE
        rp_hash = bytes(32) if fault == 'rp' else sha256(rp.encode()).digest()
        raw_id = b'other' if fault == 'id' else self.key_id
        if create:
            key = AttestedCredentialData.create(bytes(16), self.key_id, ES256.from_cryptography_key(self.key.public_key()))
            data = AuthenticatorData.create(rp_hash, flags | FLAGS.AT, 1, key)
            sig = self.attester.sign(data + client.hash, ec.ECDSA(hashes.SHA256()))
            obj = AttestationObject.create('packed', data, {
                'alg': -7, 'sig': b'bad' if fault == 'signature' else sig, 'x5c': [self.leaf]})
            if fault == 'none':
                obj = AttestationObject.create('none', data, {})
            response = RegistrationResponse(raw_id=raw_id, response=AuthenticatorAttestationResponse(
                client_data=client, attestation_object=obj))
        else:
            data = AuthenticatorData.create(rp_hash, flags, 2)
            signer = self.attester if fault == 'key' else self.key
            sig = signer.sign(data + client.hash, ec.ECDSA(hashes.SHA256()))
            response = AuthenticationResponse(raw_id=raw_id, response=AuthenticatorAssertionResponse(
                client_data=client, authenticator_data=data, signature=b'bad' if fault == 'signature' else sig,
                user_handle=b'wrong-user' if fault == 'user' else None))
        return json.loads(json.dumps(dict(response)))

    def test_two_distinct_challenges_and_minimal_result(self):
        result = probe.run(self.exchange, self.trust)
        self.assertEqual(set(result), {'step', 'scope', 'issuer', 'algorithm', 'user_present', 'user_verified'})
        self.assertEqual((result['step'], result['scope']), ('verified', 'probe-only'))
        create, get = self.options.values()
        self.assertNotEqual(create['challenge'], get['challenge'])
        self.assertEqual(create['attestation'], 'direct')
        self.assertEqual(create['authenticatorSelection'], {
            'authenticatorAttachment': 'cross-platform', 'userVerification': 'required',
            'residentKey': 'discouraged', 'requireResidentKey': False})
        self.assertEqual(get['userVerification'], 'required')
        self.assertEqual(len(get['allowCredentials']), 1)

    def test_mismatch_or_missing_user_confirmation(self):
        for stage in ('register', 'authenticate'):
            for fault in ('origin', 'challenge', 'cross', 'rp', 'up', 'uv', 'id', 'backup', 'signature'):
                with self.subTest(stage=stage, fault=fault), self.assertRaises((ValueError, InvalidSignature)):
                    probe.run(lambda k, o: self.exchange(k, o, fault=fault, target=stage), self.trust)

    def test_wrong_signer_or_user(self):
        for fault in ('key', 'user'):
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                probe.run(lambda k, o: self.exchange(k, o, fault=fault), self.trust)

    def test_pinned_issuers_exclude_test_attester(self):
        self.assertEqual(len(probe.issuers()), 5)
        with self.assertRaisesRegex(probe.Stopped, 'issuer'):
            probe.run(self.exchange, probe.issuers())

    def test_certificate_name_alone_is_not_trusted(self):
        from cryptography.exceptions import InvalidSignature as InvalidCertificate
        _, _, same_name_different_key = disposable_keys()
        with self.assertRaises(InvalidCertificate):
            probe.run(self.exchange, same_name_different_key)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows native API marshalling')
    def test_windows_builds_both_native_requests_and_propagates_cancel(self):
        import windows
        from fido2.client import windows as api
        probe.run(self.exchange, self.trust)
        client = api.WindowsClient(windows.DefaultClientDataCollector(probe.ORIGIN), handle=1)
        create = windows.creation(self.options['register'])
        get = windows.assertion(self.options['authenticate'], self.key_id)
        # Stop at the Win32 boundary. No WebAuthn dialog or device operation.
        with patch.object(api, 'WEBAUTHN') as native:
            native.WebAuthNAuthenticatorMakeCredential.side_effect = OSError('cancel')
            native.WebAuthNAuthenticatorGetAssertion.side_effect = OSError('cancel')
            with self.assertRaises(windows.ClientError):
                client.make_credential(create)
            with self.assertRaises(windows.ClientError):
                client.get_assertion(get)
            native.WebAuthNAuthenticatorMakeCredential.assert_called_once()
            native.WebAuthNAuthenticatorGetAssertion.assert_called_once()

    def test_no_attestation_is_not_accepted(self):
        with self.assertRaisesRegex(probe.Stopped, 'attestation_missing'):
            probe.run(lambda k, o: self.exchange(k, o, fault='none', target='register'), self.trust)

    def test_cancel_expiry_and_invalid_messages(self):
        def cancel(*_):
            raise EOFError

        with self.assertRaises(EOFError):
            probe.run(cancel, self.trust)
        with patch.object(probe, 'monotonic', side_effect=[0, 1, 2, 3 + probe.TIMEOUT]):
            with self.assertRaisesRegex(probe.Stopped, 'expired'):
                probe.run(self.exchange, self.trust)
        invalid: tuple[object, ...] = (None, [], {}, {'type': 'not-a-credential'})
        for data in invalid:
            with self.assertRaisesRegex(probe.Stopped, 'message'):
                probe.run(lambda *_: data, self.trust)

    def test_replay_between_sessions(self):
        capture = {}

        def retain(kind, options):
            capture[kind] = self.exchange(kind, options)
            return capture[kind]

        probe.run(retain, self.trust)
        for stage in capture:
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, 'challenge'):
                probe.run(lambda k, o: capture[k] if k == stage else self.exchange(k, o), self.trust)


if __name__ == '__main__':
    unittest.main()
