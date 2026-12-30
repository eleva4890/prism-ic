"""Keyed runtime HMAC authentication for Pre-HG1 caches and authenticated attempt records.

Leaf module inside `prism_runtime`: imported by `pre_hg1_controls`, `pre_hg1_runner`, and `pre_hg1_bundle`
without introducing any dependency cycles.
"""
from __future__ import annotations

from hashlib import sha256
import hmac
import os
from pathlib import Path
import secrets
import stat
from typing import Any

from prism_core.canonical import canonical

from .documents import parse_json

ATTEMPT_CHECKPOINT_SCHEMA = 'prism.attempt-checkpoint/v1'


def accounting_home() -> Path:
    """Pi uses a disposable HOME. Resolve that case against the OS user, never the chip."""
    home = Path.home()
    if home.parent == Path('/var/tmp') and home.name.startswith('prism-pi.'):
        import pwd
        home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
        if not home.is_absolute() or home.stat().st_uid != os.geteuid():
            raise ValueError('persistent accounting home unavailable')
    return home


def resolve_runtime_hmac_key() -> bytes:
    """RA2-03 / RA3-05 / RA4-01: Keyed HMAC secret stored outside any chip repo (~/.prism/runtime-hmac.key, exact 0600, owner UID, non-symlink)."""
    env_key = os.environ.get('PRISM_CACHE_HMAC_KEY', '').strip()
    if env_key:
        if len(env_key) < 32:
            raise ValueError('PRISM_CACHE_HMAC_KEY must be at least 32 characters')
        return env_key.encode('utf-8')
    key_path = accounting_home() / '.prism' / 'runtime-hmac.key'
    if key_path.is_symlink():
        raise ValueError('refusing symlinked HMAC key file')
    if key_path.exists():
        if not key_path.is_file():
            raise ValueError('HMAC key path must be a regular file')
        st = key_path.stat()
        if hasattr(os, 'geteuid') and (st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o600):
            raise ValueError('HMAC key file must be owned by current user with exact mode 0600')
        raw = key_path.read_bytes().strip()
        if len(raw) < 32:
            raise ValueError('HMAC key file is shorter than 32 bytes (refusing to overwrite)')
        return raw
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        new_key = secrets.token_hex(32).encode('ascii')
        tmp = key_path.with_suffix(f'.tmp.{os.getpid()}')
        tmp.write_bytes(new_key + b'\n')
        os.chmod(tmp, 0o600)
        tmp.replace(key_path)
        return new_key
    except OSError as exc:
        raise ValueError(f'unable to persist HMAC key file {key_path}: {exc}') from exc


def compute_runtime_hmac(domain: bytes, body: dict[str, Any]) -> str:
    return hmac.new(resolve_runtime_hmac_key(), domain + canonical(body), sha256).hexdigest()


def read_attempt_checkpoint(ledger: Path) -> dict[str, Any]:
    """RA3-01 / K-50: Read and HMAC-verify authenticated attempt counter (fail-closed on tamper/symlink)."""
    if ledger.is_symlink():
        raise ValueError(f'refusing symlinked attempt checkpoint: {ledger}')
    if not ledger.exists():
        return {'attempts_used': 0}
    if not ledger.is_file():
        raise ValueError('invalid attempt checkpoint path')
    doc = parse_json(ledger.read_bytes())
    if not isinstance(doc, dict) or doc.get('schema') != ATTEMPT_CHECKPOINT_SCHEMA:
        raise ValueError('corrupted attempt checkpoint schema')
    spent = doc.get('attempts_used')
    if type(spent) is not int or spent < 0:
        raise ValueError('invalid attempts_used in attempt checkpoint')
    mac = doc.get('entry_hmac_sha256')
    body = {k: v for k, v in doc.items() if k != 'entry_hmac_sha256'}
    expected = compute_runtime_hmac(b'prism-attempt-checkpoint-v1:', body)
    if not isinstance(mac, str) or not hmac.compare_digest(mac, expected):
        raise ValueError('attempt checkpoint HMAC verification failed (possible tampering)')
    return body


def write_attempt_checkpoint(
    ledger: Path, total_attempts: int, *, timings: dict[str, Any] | None = None,
) -> None:
    if ledger.is_symlink():
        raise ValueError(f'refusing symlinked attempt checkpoint: {ledger}')
    body: dict[str, Any] = {'schema': ATTEMPT_CHECKPOINT_SCHEMA, 'attempts_used': int(total_attempts)}
    if timings:
        body['timings'] = timings
    doc = {**body, 'entry_hmac_sha256': compute_runtime_hmac(b'prism-attempt-checkpoint-v1:', body)}
    ledger.parent.mkdir(parents=True, exist_ok=True)
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile(dir=ledger.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(canonical(doc) + b'\n')
    try:
        tmp.replace(ledger)
    finally:
        tmp.unlink(missing_ok=True)
