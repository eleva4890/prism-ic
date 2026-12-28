"""Single-use WSL WebAuthn verifier. No HG1 inputs, persistent credentials or authority."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from secrets import token_bytes
import sys
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare import CA_FILES, HOME, sdk_path

sys.path.insert(0, sdk_path())
from cryptography import x509
from fido2.attestation import PackedAttestation
from fido2.server import Fido2Server, reject_cross_origin
from fido2.webauthn import (
    AttestationConveyancePreference, AuthenticationResponse, AuthenticatorAttachment,
    PublicKeyCredentialHint, PublicKeyCredentialRpEntity, PublicKeyCredentialUserEntity,
    RegistrationResponse, ResidentKeyRequirement, UserVerificationRequirement,
)

RP = 'prism-probe.invalid'
ORIGIN = 'https://' + RP
TIMEOUT = 120
HINTS = [PublicKeyCredentialHint.SECURITY_KEY]
UV = UserVerificationRequirement.REQUIRED
LIMIT = 65536
REVIEW_LIMIT = 2 * 1024 * 1024  # outward-only full HG1 review cards


class Stopped(ValueError):
    """A fixed public reason code, never a raw response or library exception."""


def check_date(cert):
    now = datetime.now(timezone.utc)
    if hasattr(cert, 'not_valid_before_utc'):
        start, end = cert.not_valid_before_utc, cert.not_valid_after_utc
    else:  # Ubuntu 24.04 system cryptography
        start = cert.not_valid_before.replace(tzinfo=timezone.utc)
        end = cert.not_valid_after.replace(tzinfo=timezone.utc)
    if not start <= now <= end:
        raise Stopped('certificate_time')


def issuers():
    """Trust only pinned FIDO issuers. Never use a root supplied by the device."""
    certs = {}
    for name, pin in CA_FILES.items():
        data = (HOME / 'ca' / name).read_bytes()
        if sha256(data).hexdigest() != pin:
            raise Stopped('ca_files')
        for cert in x509.load_pem_x509_certificates(data):
            certs[cert.subject] = cert
    selected = {}
    for subject, cert in certs.items():
        cn, = subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
        if not cn.value.startswith(('Yubico FIDO ', 'Yubico U2F ')):
            continue
        current = cert
        for _ in range(3):
            check_date(current)
            if not current.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
                raise Stopped('ca_files')
            parent = certs[current.issuer]
            current.verify_directly_issued_by(parent)
            if parent == current:
                break
            current = parent
        else:
            raise Stopped('ca_files')
        selected[subject] = cert
    if len(selected) != 5:
        raise Stopped('ca_files')
    return selected


def verify_yubico(obj, client_hash, trusted):
    if obj.fmt != 'packed' or not obj.att_stmt.get('x5c'):
        raise Stopped('attestation_missing')
    verified = PackedAttestation().verify(obj.att_stmt, obj.auth_data, client_hash)
    leaf = x509.load_der_x509_certificate(verified.trust_path[0])
    issuer = trusted.get(leaf.issuer)
    if issuer is None:
        raise Stopped('issuer')
    check_date(leaf)
    leaf.verify_directly_issued_by(issuer)


def exchange(kind, options):
    print(json.dumps({'step': kind, 'options': dict(options.public_key)}), flush=True)
    line = sys.stdin.buffer.readline(LIMIT + 1)
    if not line:
        raise EOFError
    if len(line) > LIMIT or not line.endswith(b'\n'):
        raise Stopped('message')
    return json.loads(line)


def request(send, kind, options):
    start = monotonic()
    reply = send(kind, options)
    if monotonic() - start > TIMEOUT:
        raise Stopped('expired')
    if not isinstance(reply, dict) or reply.get('type') != 'public-key':
        raise Stopped('message')
    return reply


def device_bound(data):
    if data.is_backup_eligible() or data.is_backed_up():
        raise Stopped('backup')


def verifier(rp, name, trusted):
    return Fido2Server(
        PublicKeyCredentialRpEntity(id=rp, name=name),
        attestation=AttestationConveyancePreference.DIRECT,
        verify_origin=lambda origin: origin == 'https://' + rp,
        verify_top_origin=reject_cross_origin,
        verify_attestation=lambda obj, digest: verify_yubico(obj, digest, trusted),
        allowed_algorithms=[-7], timeout=TIMEOUT * 1000,
    )


def register(server, send, user):
    create, registration = server.register_begin(
        user, user_verification=UV, resident_key_requirement=ResidentKeyRequirement.DISCOURAGED,
        authenticator_attachment=AuthenticatorAttachment.CROSS_PLATFORM, hints=HINTS,
    )
    reply = RegistrationResponse.from_dict(request(send, 'register', create))
    data = server.register_complete(registration, reply)
    device_bound(data)
    key = data.credential_data
    if not key or not key.credential_id or key.credential_id != reply.raw_id:
        raise Stopped('credential')
    return key


def authenticate(server, send, key, user_id):
    get, assertion = server.authenticate_begin([key], user_verification=UV, hints=HINTS)
    signed = AuthenticationResponse.from_dict(request(send, 'authenticate', get))
    server.authenticate_complete(assertion, [key], signed)
    device_bound(signed.response.authenticator_data)
    if signed.response.user_handle not in (None, user_id):
        raise Stopped('credential')


def run(send, trusted):
    server = verifier(RP, 'PRISM TEST ONLY', trusted)
    user = PublicKeyCredentialUserEntity(id=token_bytes(32), name='Temporary test', display_name='PRISM test')
    key = register(server, send, user)
    authenticate(server, send, key, user.id)
    return {'step': 'verified', 'scope': 'probe-only', 'issuer': 'Yubico',
            'algorithm': 'ES256', 'user_present': True, 'user_verified': True}


def main():
    try:
        result = run(exchange, issuers())
    except EOFError:
        return 2
    except Stopped as exc:
        result = {'step': 'stopped', 'reason': str(exc)}
    except Exception:
        result = {'step': 'stopped', 'reason': 'verification'}
    print(json.dumps(result), flush=True)
    return 0 if result['step'] == 'verified' else 2


if __name__ == '__main__':
    sys.exit(main())
