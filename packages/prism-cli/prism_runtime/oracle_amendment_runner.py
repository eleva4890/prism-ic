"""External owner-signed Post-HG1 Oracle Amendment Ledger (H-3).

Stores owner-approved oracle bugfixes outside the chip repository (inside the Gatekeeper
Personal folder) signed with Ed25519 so an unapproved edit to `verify/` never takes effect,
and HG2 Dossier surfaces the complete amendment history.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import time
from typing import Any

from prism_core.canonical import canonical, digest
from prism_core.oracle_amendment import (
    DEFAULT_MAX_AMENDMENTS_PER_EPOCH,
    validate_oracle_amendment,
)

AMENDMENT_LEDGER_SCHEMA = 'prism.oracle-amendment-ledger/v1'
AMENDMENT_NAMESPACE = 'prism-oracle-amendment-v1'
AMENDMENT_PRINCIPAL = 'prism-owner-oracle-amendment'


def _ensure_amendment_signer(folder: Path) -> tuple[Path, str]:
    folder.mkdir(parents=True, exist_ok=True)
    key_path = folder / 'oracle-amendment-signer'
    pub_path = folder / 'oracle-amendment-signer.pub'
    if not key_path.is_file() or not pub_path.is_file():
        subprocess.run(
            ['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', AMENDMENT_PRINCIPAL, '-f', str(key_path)],
            check=True,
            capture_output=True,
        )
        try:
            os.chmod(key_path, 0o600)
            os.chmod(pub_path, 0o644)
        except OSError:
            pass
    parts = pub_path.read_text(encoding='utf-8').strip().split()
    return key_path, f'{parts[0]} {parts[1]}'


def _sign_bytes(key_path: Path, data: bytes) -> str:
    with TemporaryDirectory(prefix='prism-amend-sign-') as td:
        msg = Path(td) / 'amend.json'
        msg.write_bytes(data)
        subprocess.run(
            ['ssh-keygen', '-q', '-Y', 'sign', '-f', str(key_path), '-n', AMENDMENT_NAMESPACE, str(msg)],
            check=True,
            capture_output=True,
        )
        return Path(f'{msg}.sig').read_text(encoding='utf-8')


def _verify_bytes(pub_key: str, data: bytes, sig: str) -> None:
    with TemporaryDirectory(prefix='prism-amend-verify-') as td:
        allowed = Path(td) / 'allowed_signers'
        sig_f = Path(td) / 'amend.sig'
        allowed.write_text(f'{AMENDMENT_PRINCIPAL} {pub_key}\n', encoding='utf-8')
        sig_f.write_text(sig, encoding='utf-8')
        proc = subprocess.run(
            [
                'ssh-keygen', '-Y', 'verify',
                '-f', str(allowed),
                '-I', AMENDMENT_PRINCIPAL,
                '-n', AMENDMENT_NAMESPACE,
                '-s', str(sig_f),
            ],
            input=data,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise ValueError('oracle amendment owner signature verification failed')


def _ledger_path(folder: Path) -> Path:
    return folder / 'oracle_amendments.json'


def load_verified_amendments(
    folder: Path,
    *,
    frozen_commit: str | None = None,
    epoch: int | None = None,
) -> list[dict[str, Any]]:
    """Load and cryptographically verify all owner-approved oracle amendments in `folder`."""
    lpath = _ledger_path(folder)
    if not lpath.is_file():
        return []
    pub_path = folder / 'oracle-amendment-signer.pub'
    if not pub_path.is_file():
        raise ValueError('missing oracle-amendment-signer.pub for existing amendment ledger')
    parts = pub_path.read_text(encoding='utf-8').strip().split()
    expected_pub = f'{parts[0]} {parts[1]}'
    doc = json.loads(lpath.read_text(encoding='utf-8'))
    if not isinstance(doc, dict) or doc.get('schema') != AMENDMENT_LEDGER_SCHEMA:
        raise ValueError('corrupted oracle amendment ledger schema')
    entries = doc.get('entries')
    if not isinstance(entries, list):
        raise ValueError('corrupted oracle amendment ledger entries')

    verified: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('record'), dict):
            raise ValueError('malformed oracle amendment ledger entry')
        rec = entry['record']
        _verify_bytes(expected_pub, canonical(rec), str(entry.get('signature') or ''))
        if frozen_commit and rec.get('frozen_commit') != frozen_commit:
            continue
        if epoch is not None and rec.get('epoch') != epoch:
            continue
        verified.append(rec)
    return verified


def approve_oracle_amendment(
    folder: Path,
    amendment: dict[str, Any],
    *,
    dag_nodes: Any = None,
    max_amendments: int = DEFAULT_MAX_AMENDMENTS_PER_EPOCH,
    now: int | None = None,
) -> dict[str, Any]:
    """Validate, sign with owner key, and atomically append an Oracle Amendment record."""
    existing = load_verified_amendments(
        folder,
        frozen_commit=str(amendment.get('frozen_commit') or ''),
        epoch=amendment.get('epoch') if type(amendment.get('epoch')) is int else None,
    )
    record = validate_oracle_amendment(
        amendment,
        existing_count=len(existing),
        max_amendments=max_amendments,
        dag_nodes=dag_nodes,
    )
    record['approved_at'] = int(time()) if now is None else int(now)
    record['sequence'] = len(existing) + 1
    key_path, pub_key = _ensure_amendment_signer(folder)
    sig = _sign_bytes(key_path, canonical(record))

    lpath = _ledger_path(folder)
    all_entries: list[dict[str, Any]] = []
    if lpath.is_file():
        prev_doc = json.loads(lpath.read_text(encoding='utf-8'))
        if isinstance(prev_doc, dict) and isinstance(prev_doc.get('entries'), list):
            all_entries = list(prev_doc['entries'])
    all_entries.append({'record': record, 'signature': sig, 'signer_public_key': pub_key})
    ledger_doc = {
        'schema': AMENDMENT_LEDGER_SCHEMA,
        'entries': all_entries,
        'ledger_sha256': digest(all_entries),
    }
    tmp = lpath.with_suffix('.tmp')
    tmp.write_bytes(canonical(ledger_doc) + b'\n')
    tmp.replace(lpath)
    return record
