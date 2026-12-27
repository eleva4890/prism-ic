"""Offline WebAuthn verification for Personal challenges with distinct gate bindings."""
from importlib.metadata import version

from prism_core import hg2
from prism_core.attestation import webauthn_challenge
from prism_core.canonical import canonical, fields


def require_sdk():
    try:
        if version('fido2') != '2.3.0':
            raise ValueError('expected fido2 2.3.0')
    except ImportError:
        raise ValueError('Personal WebAuthn verifier unavailable') from None


def verify(owner, bundle):
    fields(bundle, {'signed', 'binding', 'assertion'}, 'WebAuthn signed response')
    vote, assertion = bundle['signed'], bundle['assertion']
    challenge = webauthn_challenge(owner, vote, bundle['binding'])
    _verify_assertion(owner, assertion, challenge)
    return vote


def verify_hg2(owner, brief, request, answer, assertion):
    _verify_assertion(owner, assertion, hg2.challenge(owner, brief, request, answer))
    return True


def verify_chip_hg2(owner, challenge_bytes, assertion):
    """Verify a Strict YubiKey WebAuthn assertion for a chip/v1 HG2 decision challenge (F-24)."""
    if not isinstance(challenge_bytes, (bytes, bytearray)) or len(challenge_bytes) != 32:
        raise ValueError('expected 32-byte chip HG2 challenge')
    _verify_assertion(owner, assertion, bytes(challenge_bytes))
    return True


def verify_freeze_attestation(owner, challenge_bytes, assertion):
    """Verify a Strict YubiKey WebAuthn assertion bound to an HG1 Freeze Attestation payload_sha256 (RC-01)."""
    if not isinstance(challenge_bytes, (bytes, bytearray)) or len(challenge_bytes) != 32:
        raise ValueError('expected 32-byte HG1 freeze attestation challenge')
    _verify_assertion(owner, assertion, bytes(challenge_bytes))
    return True


def _verify_assertion(owner, assertion, challenge):
    fields(assertion, {'id', 'rawId', 'type', 'response'}, 'WebAuthn assertion')
    fields(assertion['response'], {'clientDataJSON', 'authenticatorData', 'signature', 'userHandle'},
           'WebAuthn assertion data')
    if (assertion['type'] != 'public-key' or assertion['id'] != assertion['rawId']
            or len(canonical(assertion)) > 65536):
        raise ValueError('invalid WebAuthn response')
    # The SDK is installed separately in the Personal environment. The chip CI
    # and read-only CLI installations need neither enrollment nor a device.
    require_sdk()
    try:
        from fido2.server import Fido2Server, reject_cross_origin
        from fido2.webauthn import (AttestedCredentialData, AuthenticationResponse,
                                    PublicKeyCredentialRpEntity, UserVerificationRequirement)
    except ImportError:
        raise ValueError('Personal WebAuthn verifier unavailable') from None
    try:
        rp = owner['rp']
        key = AttestedCredentialData(bytes.fromhex(owner['credential']))
        if not key.credential_id or key.public_key[3] != -7:
            raise ValueError
        server = Fido2Server(PublicKeyCredentialRpEntity(id=rp, name='PRISM Personal HG1'),
                             verify_origin=lambda origin: origin == 'https://' + rp,
                             verify_top_origin=reject_cross_origin, allowed_algorithms=[-7])
        _, state = server.authenticate_begin([key], challenge=challenge,
                                             user_verification=UserVerificationRequirement.REQUIRED)
        signed = AuthenticationResponse.from_dict(assertion)
        server.authenticate_complete(state, [key], signed)
        data = signed.response.authenticator_data
        if (data.is_backup_eligible() or data.is_backed_up()
                or signed.response.user_handle not in (None, bytes.fromhex(owner['user_id']))):
            raise ValueError
    except Exception:
        # Never log device data or a raw response, including SDK exception text.
        raise ValueError('invalid Personal WebAuthn assertion') from None
