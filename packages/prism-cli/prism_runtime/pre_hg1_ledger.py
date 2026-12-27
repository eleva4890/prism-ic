"""Keyed runtime HMAC authentication for Pre-HG1 caches and cumulative CPU budget ledgers.

Leaf module inside `prism_runtime`: imported by `pre_hg1_controls`, `pre_hg1_runner`, and `pre_hg1_bundle`
without introducing any dependency cycles.
"""
from __future__ import annotations

from hashlib import sha256
import hmac
import os
from pathlib import Path
import secrets
from typing import Any

from prism_core.canonical import canonical

from .documents import parse_json

PRE_HG1_CPU_LEDGER_SCHEMA = 'prism.pre-hg1-cpu-ledger/v1'


def resolve_runtime_hmac_key() -> bytes:
    """RA2-03 / RA3-05 / RA4-01: Keyed HMAC secret stored outside any chip repo (~/.prism/runtime-hmac.key, exact 0600, owner UID, non-symlink)."""
    env_key = os.environ.get('PRISM_CACHE_HMAC_KEY', '').strip()
    if env_key:
        if len(env_key) < 32:
            raise ValueError('PRISM_CACHE_HMAC_KEY must be at least 32 characters')
        return env_key.encode('utf-8')
    key_path = Path.home() / '.prism' / 'runtime-hmac.key'
    if key_path.is_symlink():
        raise ValueError('refusing symlinked HMAC key file')
    if key_path.exists():
        if not key_path.is_file():
            raise ValueError('HMAC key path must be a regular file')
        st = key_path.stat()
        if hasattr(os, 'geteuid') and (st.st_uid != os.geteuid() or (st.st_mode & 0o777) != 0o600):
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
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(key_path)
        return new_key
    except OSError:
        return f'prism-ephemeral-pid-{os.getpid()}'.encode('utf-8')


def compute_runtime_hmac(domain: bytes, body: dict[str, Any]) -> str:
    return hmac.new(resolve_runtime_hmac_key(), domain + canonical(body), sha256).hexdigest()


def read_pre_hg1_cpu_ledger(ledger: Path) -> int:
    """RA3-01 / K-50: Read and HMAC-verify cumulative Pre-HG1 CPU ledger (fail-closed on tamper/symlink)."""
    if ledger.is_symlink():
        raise ValueError(f'refusing symlinked Pre-HG1 budget ledger: {ledger}')
    if not ledger.is_file():
        return 0
    doc = parse_json(ledger.read_bytes())
    if not isinstance(doc, dict) or doc.get('schema') != PRE_HG1_CPU_LEDGER_SCHEMA:
        raise ValueError('corrupted Pre-HG1 budget ledger schema')
    spent = doc.get('spent_cpu_ms')
    if type(spent) is not int or spent < 0:
        raise ValueError('invalid spent_cpu_ms in Pre-HG1 budget ledger')
    mac = doc.get('entry_hmac_sha256')
    body = {k: v for k, v in doc.items() if k != 'entry_hmac_sha256'}
    expected = compute_runtime_hmac(b'prism-pre-hg1-cpu-ledger-v1:', body)
    if not isinstance(mac, str) or not hmac.compare_digest(mac, expected):
        raise ValueError('Pre-HG1 budget ledger HMAC verification failed (possible tampering)')
    return int(spent)


def write_pre_hg1_cpu_ledger(ledger: Path, total_ms: int) -> None:
    if ledger.is_symlink():
        raise ValueError(f'refusing symlinked Pre-HG1 budget ledger: {ledger}')
    body = {'schema': PRE_HG1_CPU_LEDGER_SCHEMA, 'spent_cpu_ms': int(total_ms)}
    doc = {**body, 'entry_hmac_sha256': compute_runtime_hmac(b'prism-pre-hg1-cpu-ledger-v1:', body)}
    ledger.parent.mkdir(parents=True, exist_ok=True)
    tmp = ledger.with_name(f'.{ledger.name}.tmp.{os.getpid()}')
    tmp.write_bytes(canonical(doc) + b'\n')
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(ledger)
