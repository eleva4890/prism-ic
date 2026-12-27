"""Gate-signed short-TTL Fresh Verification Receipt for HG2 ceremonies (C-2 / K-35).

Eliminates redundant 35-minute full `oracle-dag` re-runs across `inspect` / `prepare-challenge` /
`decision` / `verify-preship` while preserving fail-closed security:
- Signed by a dedicated Gatekeeper Ed25519 key inside the Personal state folder (`fresh-receipt-signer`).
- Bound cryptographically to frozen commit, candidate commit, plan SHA-256, oracle tree SHA-256,
  toolchain provenance SHA-256, budget ledger SHA-256, Layer-0 SHA-256, owner fingerprint, and engine SHA.
- Short TTL (default 2 hours, max 24 hours): any expired, tampered, or 1-byte drifted receipt is rejected.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import time
from typing import Any

from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest

FRESH_RECEIPT_SCHEMA = 'prism.hg2-fresh-receipt/v1'
FRESH_RECEIPT_NAMESPACE = 'prism-hg2-fresh-receipt-v1'
FRESH_RECEIPT_PRINCIPAL = 'prism-gate-fresh-receipt'
FRESH_RECEIPT_DEFAULT_TTL_SEC = 7200
FRESH_RECEIPT_MAX_TTL_SEC = 86400
FRESH_RECEIPT_MIN_TTL_SEC = 60


def _ensure_gate_signer(folder: Path) -> tuple[Path, str]:
    """Return `(private_key_path, public_key_line)` for the Gate fresh-receipt Ed25519 signer."""
    folder.mkdir(parents=True, exist_ok=True)
    key_path = folder / 'fresh-receipt-signer'
    pub_path = folder / 'fresh-receipt-signer.pub'
    if not key_path.is_file() or not pub_path.is_file():
        subprocess.run(
            ['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', FRESH_RECEIPT_PRINCIPAL, '-f', str(key_path)],
            check=True,
            capture_output=True,
        )
        try:
            os.chmod(key_path, 0o600)
            os.chmod(pub_path, 0o644)
        except OSError:
            pass
    pub_parts = pub_path.read_text(encoding='utf-8').strip().split()
    if len(pub_parts) < 2 or pub_parts[0] != 'ssh-ed25519':
        raise ValueError('corrupted fresh-receipt-signer public key')
    return key_path, f'{pub_parts[0]} {pub_parts[1]}'


def _ssh_sign(key_path: Path, payload_bytes: bytes) -> str:
    with TemporaryDirectory(prefix='prism-fresh-sign-') as td:
        msg = Path(td) / 'payload.json'
        msg.write_bytes(payload_bytes)
        subprocess.run(
            ['ssh-keygen', '-q', '-Y', 'sign', '-f', str(key_path), '-n', FRESH_RECEIPT_NAMESPACE, str(msg)],
            check=True,
            capture_output=True,
        )
        return Path(f'{msg}.sig').read_text(encoding='utf-8')


def _ssh_verify(pub_key: str, payload_bytes: bytes, signature: str) -> None:
    with TemporaryDirectory(prefix='prism-fresh-verify-') as td:
        allowed = Path(td) / 'allowed_signers'
        sig_file = Path(td) / 'payload.sig'
        allowed.write_text(f'{FRESH_RECEIPT_PRINCIPAL} {pub_key}\n', encoding='utf-8')
        sig_file.write_text(signature, encoding='utf-8')
        proc = subprocess.run(
            [
                'ssh-keygen', '-Y', 'verify',
                '-f', str(allowed),
                '-I', FRESH_RECEIPT_PRINCIPAL,
                '-n', FRESH_RECEIPT_NAMESPACE,
                '-s', str(sig_file),
            ],
            input=payload_bytes,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise ValueError('fresh verification receipt signature invalid')


def issue_fresh_verification_receipt(
    folder: Path,
    *,
    frozen_commit: str,
    candidate_commit: str,
    plan_sha256: str,
    oracle_tree_sha256: str,
    toolchain_provenance_sha256: str,
    budget_ledger_sha256: str,
    layer0_sha256: str,
    owner_fingerprint: str,
    fresh_l0: dict[str, Any],
    engine_sha: str = '',
    ttl_sec: int = FRESH_RECEIPT_DEFAULT_TTL_SEC,
    now: int | None = None,
) -> dict[str, Any]:
    """Issue a Gate Ed25519-signed short-TTL fresh verification receipt for reuse across HG2 steps."""
    if type(ttl_sec) is not int or not (FRESH_RECEIPT_MIN_TTL_SEC <= ttl_sec <= FRESH_RECEIPT_MAX_TTL_SEC):
        raise ValueError(f'ttl_sec must be an integer in [{FRESH_RECEIPT_MIN_TTL_SEC}, {FRESH_RECEIPT_MAX_TTL_SEC}]')
    ts = int(time()) if now is None else int(now)
    key_path, pub_key = _ensure_gate_signer(folder)
    payload: dict[str, Any] = {
        'schema': FRESH_RECEIPT_SCHEMA,
        'frozen_commit': commit_sha(frozen_commit),
        'candidate_commit': commit_sha(candidate_commit),
        'plan_sha256': hex_digest(plan_sha256, 'plan_sha256'),
        'oracle_tree_sha256': hex_digest(oracle_tree_sha256, 'oracle_tree_sha256'),
        'toolchain_provenance_sha256': hex_digest(toolchain_provenance_sha256, 'toolchain_provenance_sha256'),
        'budget_ledger_sha256': hex_digest(budget_ledger_sha256, 'budget_ledger_sha256'),
        'layer0_sha256': hex_digest(layer0_sha256, 'layer0_sha256'),
        'fresh_l0_sha256': digest(fresh_l0),
        'owner_fingerprint': str(owner_fingerprint).strip(),
        'engine_sha': str(engine_sha).strip(),
        'issued_at': ts,
        'expires_at': ts + ttl_sec,
    }
    sig = _ssh_sign(key_path, canonical(payload))
    return {
        'schema': FRESH_RECEIPT_SCHEMA,
        'payload': payload,
        'signature': sig,
        'signer_public_key': pub_key,
        'fresh_l0': fresh_l0,
    }


def verify_fresh_verification_receipt(
    folder: Path,
    receipt: dict[str, Any],
    *,
    expected_frozen_commit: str,
    expected_candidate_commit: str,
    expected_plan_sha256: str,
    expected_oracle_tree_sha256: str,
    expected_toolchain_provenance_sha256: str,
    expected_budget_ledger_sha256: str,
    expected_layer0_sha256: str,
    expected_owner_fingerprint: str,
    expected_engine_sha: str = '',
    now: int | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of a Gate-signed fresh verification receipt. Returns `fresh_l0` if valid."""
    if not isinstance(receipt, dict):
        raise ValueError('fresh verification receipt must be a JSON object')
    fields(receipt, {'schema', 'payload', 'signature', 'signer_public_key', 'fresh_l0'}, 'fresh_receipt')
    if receipt['schema'] != FRESH_RECEIPT_SCHEMA:
        raise ValueError('unsupported fresh verification receipt schema')
    payload = receipt['payload']
    fresh_l0 = receipt['fresh_l0']
    if not isinstance(payload, dict) or not isinstance(fresh_l0, dict):
        raise ValueError('malformed fresh verification receipt payload')

    pub_path = folder / 'fresh-receipt-signer.pub'
    if not pub_path.is_file():
        raise ValueError('Gate fresh-receipt-signer.pub not provisioned in Personal folder')
    pub_parts = pub_path.read_text(encoding='utf-8').strip().split()
    if len(pub_parts) < 2 or pub_parts[0] != 'ssh-ed25519':
        raise ValueError('corrupted Gate fresh-receipt-signer.pub')
    expected_pub = f'{pub_parts[0]} {pub_parts[1]}'
    if receipt['signer_public_key'] != expected_pub:
        raise ValueError('fresh verification receipt signed by untrusted key')

    _ssh_verify(expected_pub, canonical(payload), str(receipt['signature']))

    if digest(fresh_l0) != payload.get('fresh_l0_sha256'):
        raise ValueError('fresh verification receipt fresh_l0_sha256 mismatch (tampered fresh_l0)')

    ts = int(time()) if now is None else int(now)
    issued_at = payload.get('issued_at')
    expires_at = payload.get('expires_at')
    if type(issued_at) is not int or type(expires_at) is not int:
        raise ValueError('invalid timestamps in fresh verification receipt')
    if expires_at - issued_at <= 0 or expires_at - issued_at > FRESH_RECEIPT_MAX_TTL_SEC:
        raise ValueError('fresh verification receipt TTL exceeds maximum allowed bound')
    if ts < issued_at or ts > expires_at:
        raise ValueError(f'fresh verification receipt expired or not yet valid (now={ts}, expires_at={expires_at})')

    checks = (
        ('frozen_commit', expected_frozen_commit),
        ('candidate_commit', expected_candidate_commit),
        ('plan_sha256', expected_plan_sha256),
        ('oracle_tree_sha256', expected_oracle_tree_sha256),
        ('toolchain_provenance_sha256', expected_toolchain_provenance_sha256),
        ('budget_ledger_sha256', expected_budget_ledger_sha256),
        ('layer0_sha256', expected_layer0_sha256),
        ('owner_fingerprint', expected_owner_fingerprint),
        ('engine_sha', expected_engine_sha),
    )
    for key, exp in checks:
        if payload.get(key) != exp:
            raise ValueError(f'fresh verification receipt binding mismatch on {key}')
    return fresh_l0
