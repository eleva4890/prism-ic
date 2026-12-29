"""External owner-signed Post-HG1 Oracle Amendment Ledger (H-3).

Stores owner-approved oracle bugfixes outside the chip repository (inside the Gatekeeper
Personal folder) signed with Ed25519 so an unapproved edit to `verify/` never takes effect,
and HG2 Dossier surfaces the complete amendment history.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
from .ledger_signing import _sign_bytes, _verify_bytes, AMENDMENT_PRINCIPAL, AMENDMENT_NAMESPACE as AMENDMENT_NAMESPACE
from time import time
from typing import Any

from prism_core.canonical import canonical, digest
from prism_core.oracle_amendment import (
    DEFAULT_MAX_AMENDMENTS_PER_EPOCH,
    validate_oracle_amendment,
)

AMENDMENT_LEDGER_SCHEMA = 'prism.oracle-amendment-ledger/v1'
GENESIS_CHAIN_SHA = '0' * 64
CANCEL_SCHEMA = 'prism.unpublished-amendment-cancellation/v1'


def _effective_history(records):
    active: list[dict[str, Any]] = []
    for record in records:
        if record.get('schema') == CANCEL_SCHEMA:
            if (not active or digest(active[-1]) != record['cancelled_sha256']
                    or any(active[-1][key] != record[key] for key in ('epoch', 'frozen_commit'))):
                raise ValueError('invalid cancellation target')
            active.pop()
        else:
            active.append(record)
    return active


def _pub_fingerprint(pub_key: str) -> str:
    return hashlib.sha256(pub_key.strip().encode('utf-8')).hexdigest()


def amendment_signer_fingerprint(folder: Path) -> str:
    """Return the SHA-256 fingerprint of the amendment signer public key for external pinning (RA1-05)."""
    _, pub_key = _ensure_amendment_signer(folder)
    return _pub_fingerprint(pub_key)


def _write_genesis_ledger_if_missing(folder: Path, key_path: Path) -> None:
    """RA2-04: Create a signed genesis ledger immediately when provisioning the signer key."""
    lpath = _ledger_path(folder)
    if lpath.is_file():
        return
    entries: list[dict[str, Any]] = []
    ledger_sha = digest(entries)
    ledger_head = {
        'entry_count': 0,
        'tail_sha256': GENESIS_CHAIN_SHA,
        'ledger_sha256': ledger_sha,
    }
    head_sig = _sign_bytes(key_path, canonical(ledger_head))
    ledger_doc = {
        'schema': AMENDMENT_LEDGER_SCHEMA,
        'entries': entries,
        'ledger_sha256': ledger_sha,
        'ledger_head': ledger_head,
        'head_signature': head_sig,
    }
    tmp = lpath.with_suffix('.tmp')
    tmp.write_bytes(canonical(ledger_doc) + b'\n')
    tmp.replace(lpath)


def _ensure_amendment_signer(folder: Path) -> tuple[Path, str]:
    folder.mkdir(parents=True, exist_ok=True)
    key_path = folder / 'oracle-amendment-signer'
    pub_path = folder / 'oracle-amendment-signer.pub'
    newly_provisioned = False
    if not key_path.is_file() or not pub_path.is_file():
        subprocess.run(
            ['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', AMENDMENT_PRINCIPAL, '-f', str(key_path)],
            check=True,
            capture_output=True,
        )
        newly_provisioned = True
        try:
            os.chmod(key_path, 0o600)
            os.chmod(pub_path, 0o644)
        except OSError:
            pass
    if newly_provisioned:
        _write_genesis_ledger_if_missing(folder, key_path)
    parts = pub_path.read_text(encoding='utf-8').strip().split()
    return key_path, f'{parts[0]} {parts[1]}'


def _ledger_path(folder: Path) -> Path:
    return folder / 'oracle_amendments.json'


def load_verified_amendments(
    folder: Path,
    *,
    frozen_commit: str | None = None,
    epoch: int | None = None,
    expected_signer_fingerprint: str | None = None,
    history: bool = False,
) -> list[dict[str, Any]]:
    """Load and cryptographically verify all owner-approved oracle amendments in `folder`.

    Enforces:
    - RA1-04: Hash-chained `prev_entry_sha256`, strictly monotonic `ledger_seq`, `ledger_sha256`,
      and owner-signed `ledger_head` (`head_signature`) so deletion/reordering/truncation fails closed.
    - RA1-05: Optional external `expected_signer_fingerprint` binding to reject swapped `.pub` keys.
    """
    lpath = _ledger_path(folder)
    pub_path = folder / 'oracle-amendment-signer.pub'
    key_path = folder / 'oracle-amendment-signer'
    if not lpath.is_file():
        # RA2-04: If the signer key was already provisioned, a missing ledger means deletion/reset -> fail closed!
        if pub_path.is_file() or key_path.is_file():
            raise ValueError('oracle amendment ledger missing for provisioned signer (possible ledger deletion)')
        return []
    if not pub_path.is_file():
        raise ValueError('missing oracle-amendment-signer.pub for existing amendment ledger')
    parts = pub_path.read_text(encoding='utf-8').strip().split()
    expected_pub = f'{parts[0]} {parts[1]}'
    if expected_signer_fingerprint is not None:
        actual_fp = _pub_fingerprint(expected_pub)
        if actual_fp != expected_signer_fingerprint.strip().lower():
            raise ValueError('oracle amendment signer public key fingerprint mismatch')
    doc = json.loads(lpath.read_text(encoding='utf-8'))
    if not isinstance(doc, dict) or doc.get('schema') != AMENDMENT_LEDGER_SCHEMA:
        raise ValueError('corrupted oracle amendment ledger schema')
    entries = doc.get('entries')
    if not isinstance(entries, list):
        raise ValueError('corrupted oracle amendment ledger entries')
    if doc.get('ledger_sha256') != digest(entries):
        raise ValueError('oracle amendment ledger_sha256 mismatch (entries tampered)')

    prev_sha = GENESIS_CHAIN_SHA
    verified: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get('record'), dict):
            raise ValueError('malformed oracle amendment ledger entry')
        rec = entry['record']
        if rec.get('ledger_seq') != idx:
            raise ValueError(f'oracle amendment ledger sequence gap at index {idx}')
        if rec.get('prev_entry_sha256') != prev_sha:
            raise ValueError(f'oracle amendment ledger hash chain broken at index {idx}')
        _verify_bytes(expected_pub, canonical(rec), str(entry.get('signature') or ''))
        prev_sha = digest(rec)
        if frozen_commit and rec.get('frozen_commit') != frozen_commit:
            continue
        if epoch is not None and rec.get('epoch') != epoch:
            continue
        verified.append(rec)

    # Verify owner-signed ledger head (binds total entry count + tail hash + ledger_sha256)
    head = doc.get('ledger_head')
    head_sig = doc.get('head_signature')
    if not isinstance(head, dict) or not isinstance(head_sig, str) or not head_sig:
        raise ValueError('missing signed ledger_head in oracle amendment ledger')
    expected_head = {
        'entry_count': len(entries),
        'tail_sha256': prev_sha,
        'ledger_sha256': doc['ledger_sha256'],
    }
    if head != expected_head:
        raise ValueError('oracle amendment ledger_head does not match ledger entries')
    _verify_bytes(expected_pub, canonical(head), head_sig)
    effective = _effective_history(verified)
    return verified if history else effective


def _assert_human_owner_operator() -> None:
    """K-51: Reject root, OS `prism-worker` user, or AI worker sandbox from approving oracle amendments."""
    if os.environ.get('PRISM_WORKER_SANDBOX') or os.environ.get('PRISM_ROLE'):
        raise ValueError('AI worker sandbox cannot approve post-HG1 oracle amendments (owner only)')
    if hasattr(os, 'geteuid'):
        uid = os.geteuid()
        if uid == 0:
            raise ValueError('oracle amendment approval cannot run as root')
        try:
            import pwd
            if pwd.getpwuid(uid).pw_name == 'prism-worker':
                raise ValueError('prism-worker account cannot approve post-HG1 oracle amendments (Gate owner only)')
        except (ImportError, KeyError):
            pass


def approve_oracle_amendment(
    folder: Path,
    amendment: dict[str, Any],
    *,
    dag_nodes: Any = None,
    plan: dict[str, Any] | None = None,
    base_plan: dict[str, Any] | None = None,
    new_plan: dict[str, Any] | None = None,
    max_amendments: int | None = None,
    expected_signer_fingerprint: str | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Validate, sign with owner key, hash-chain, and atomically append an Oracle Amendment record.

    - RA1-03: Enforces per-Epoch cap across ALL commits in that Epoch (never resets on commit change),
      and reads `max_oracle_amendments` from frozen `plan` when supplied.
    """
    _assert_human_owner_operator()
    eff_epoch = amendment.get('epoch') if type(amendment.get('epoch')) is int else None
    all_verified = load_verified_amendments(
        folder,
        expected_signer_fingerprint=expected_signer_fingerprint, history=True,
    )
    epoch_existing = [r for r in all_verified if eff_epoch is not None and r.get('epoch') == eff_epoch
                      and r['schema'] != CANCEL_SCHEMA]
    if isinstance(plan, dict) and 'max_oracle_amendments' in plan:
        eff_max = int(plan['max_oracle_amendments'])
    elif max_amendments is not None:
        eff_max = int(max_amendments)
    else:
        eff_max = DEFAULT_MAX_AMENDMENTS_PER_EPOCH

    record = validate_oracle_amendment(
        amendment,
        existing_count=len(epoch_existing),
        max_amendments=eff_max,
        dag_nodes=dag_nodes,
        plan=plan or base_plan,
        base_plan=base_plan,
        new_plan=new_plan,
    )
    prev_sha = digest(all_verified[-1]) if all_verified else GENESIS_CHAIN_SHA
    record['approved_at'] = int(time()) if now is None else int(now)
    record['sequence'] = len(epoch_existing) + 1
    record['ledger_seq'] = len(all_verified) + 1
    record['prev_entry_sha256'] = prev_sha

    return _append_signed(folder, record, expected_signer_fingerprint)


def _append_signed(folder, record, expected_signer_fingerprint):
    key_path, pub_key = _ensure_amendment_signer(folder)
    if expected_signer_fingerprint is not None:
        if _pub_fingerprint(pub_key) != expected_signer_fingerprint.strip().lower():
            raise ValueError('oracle amendment signer public key fingerprint mismatch')
    sig = _sign_bytes(key_path, canonical(record))

    lpath = _ledger_path(folder)
    all_entries: list[dict[str, Any]] = []
    if lpath.is_file():
        prev_doc = json.loads(lpath.read_text(encoding='utf-8'))
        if isinstance(prev_doc, dict) and isinstance(prev_doc.get('entries'), list):
            all_entries = list(prev_doc['entries'])
    if (record['ledger_seq'] != len(all_entries) + 1 or
            record['prev_entry_sha256'] != (digest(all_entries[-1]['record']) if all_entries else GENESIS_CHAIN_SHA)):
        raise ValueError('amendment ledger changed during signing')
    all_entries.append({'record': record, 'signature': sig, 'signer_public_key': pub_key})
    ledger_sha = digest(all_entries)
    ledger_head = {
        'entry_count': len(all_entries),
        'tail_sha256': digest(record),
        'ledger_sha256': ledger_sha,
    }
    head_sig = _sign_bytes(key_path, canonical(ledger_head))
    ledger_doc = {
        'schema': AMENDMENT_LEDGER_SCHEMA,
        'entries': all_entries,
        'ledger_sha256': ledger_sha,
        'ledger_head': ledger_head,
        'head_signature': head_sig,
    }
    tmp = lpath.with_suffix('.tmp')
    tmp.write_bytes(canonical(ledger_doc) + b'\n')
    tmp.replace(lpath)
    return record


def requalify(plan, files, frozen, accountant, env, timeout, budget, graph):
    """Run the frozen calibration entry point against the signed effective tree before measuring a DUT."""
    from prism_core.design_contract import verified_calibration
    from .oracle_cpu import charging
    from .oracle_sandbox import _run_sandbox_exec
    cmd = plan['design_contract'].get('qualification_cmd', 'verify/run_l1.py')
    if cmd not in files:
        raise ValueError('missing amended qualification entry point')
    label = 'G1'
    if not accountant.try_admit(label, is_work=False):
        error = ValueError('compute budget prevents amended oracle qualification')
        accountant.failed_oracles.append(error)
        raise error
    charge = accountant.charges[label]
    try:
        with charging(charge):
            measurement, _, _ = _run_sandbox_exec(
                prefix='prism-requalify-', owner_label=label, oracle_cmd=cmd, frozen_files=files,
                overlay_files=None, extra_env={'PRISM_STAGE': 'L1', 'PRISM_COMMIT': frozen},
                timeout=timeout, toolchain_env=env, art_out_path=None,
            )
            from .qualification import qualify
            qualify(plan, files, measurement, env, timeout, _run_sandbox_exec)
            from .pre_hg1_controls import probe_work_oracle_controls, probe_integration_oracle_controls
            from .pre_hg1_controls import probe_l1_oracle_controls
            l1_controls = probe_l1_oracle_controls(files, cmd, frozen, timeout=timeout)
            if l1_controls['present'] and not l1_controls['passed']:
                raise ValueError('amended L1 controls failed')
            controls = probe_work_oracle_controls(files, plan, budget, graph, frozen, list(plan['atomic_gates']),
                                                  max_workers=1, timeout=timeout)
            if not controls['present'] or not controls['passed']:
                raise ValueError('amended Work controls failed')
            if plan.get('integration_gate'):
                integration = probe_integration_oracle_controls(files, plan, frozen, timeout=timeout)
                if not integration['present'] or not integration['passed']:
                    raise ValueError('amended Integration controls failed')
        verified_calibration(plan, measurement)
        return measurement
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        if charge.pid is None and not charge.unknown:
            accountant.failed_oracles.append(exc)
        raise
    finally:
        with accountant.lock:
            accountant.record_completion_locked(label, charge.completed(), is_work=False)


def bind_amended_designs(designs, amendments):
    """A tree may recur after a rollback. Reuse only the latest affected generation."""
    for work in designs:
        latest = next((r for r in reversed(amendments) if work in r['stale_nodes']), None)
        if latest:
            designs[work] = digest([designs[work], digest(latest)])


def apply_oracle_amendments_for_dag(
    root_path: Path,
    *,
    amendments_folder: Path,
    expected_signer_fingerprint: str | None,
    amended_oracle_revision: str | None,
    frozen_commit: str,
    epoch: int,
    frozen_files: dict[str, bytes],
    oracle_sha: str,
    active_receipts: dict[str, dict[str, Any]],
    active_integration_receipts: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str], set[str], dict[str, bytes], str]:
    """K-51: Verify owner-signed amendments, invalidate ONLY stale_nodes, and optionally switch verify/ tree."""
    from prism_core.canonical import commit_sha
    from .git_snapshot import Revision, require_external
    from .oracle_tree import ORACLE_PREFIX, oracle_tree_digest

    if not expected_signer_fingerprint or not expected_signer_fingerprint.strip():
        raise ValueError('amendments_folder requires expected_signer_fingerprint')
    amend_path = Path(amendments_folder)
    require_external(root_path, amend_path)
    applied = load_verified_amendments(
        amend_path,
        frozen_commit=frozen_commit,
        epoch=epoch,
        expected_signer_fingerprint=expected_signer_fingerprint,
    )
    stale_nodes = sorted({nid for rec in applied for nid in (rec.get('stale_nodes') or ())})
    prior_oracles: set[str] = set()
    eff_files = frozen_files
    eff_oracle_sha = oracle_sha
    # RA4-05: Fail closed on mismatch between approved amendments and --amended-oracle-revision
    if applied and amended_oracle_revision is None:
        raise ValueError(
            'approved oracle amendments exist for this frozen_commit/epoch; '
            'pass --amended-oracle-revision matching latest new_oracle_tree_sha256'
        )
    if not applied and amended_oracle_revision is not None:
        raise ValueError(
            '--amended-oracle-revision cannot be used when no approved oracle amendments match this frozen_commit/epoch'
        )
    if applied and amended_oracle_revision is not None:
        amend_commit = commit_sha(amended_oracle_revision)
        amend_files = Revision.at(root_path, amend_commit).read_head()
        amend_oracle_sha = oracle_tree_digest(amend_files)
        expected_new_sha = str(applied[-1].get('new_oracle_tree_sha256') or '')
        if amend_oracle_sha != expected_new_sha:
            raise ValueError(
                f'amended_oracle_revision verify/ tree SHA-256 ({amend_oracle_sha[:12]}) does not match '
                f'latest approved amendment new_oracle_tree_sha256 ({expected_new_sha[:12]})'
            )
        from prism_core.oracle_amendment import validate_amendment_plan_diff
        from prism_core.plan import PLAN_PATH
        from .documents import parse_json

        # Verify both halves of the signed change. A later verify-only fix
        # must retain the last signed plan, never revert to the HG1 wiring.
        base_plan = parse_json(frozen_files[PLAN_PATH])
        amended_plan = parse_json(amend_files[PLAN_PATH])
        expected_plan = digest(base_plan)
        previous = oracle_sha
        for record in applied:
            if record['base_oracle_tree_sha256'] != previous:
                raise ValueError('discontinuous oracle amendment tree history')
            previous = record['new_oracle_tree_sha256']
            if 'new_plan_sha256' in record:
                expected_plan = record['new_plan_sha256']
        if digest(amended_plan) != expected_plan:
            raise ValueError('amended revision does not match signed plan SHA-256')
        validate_amendment_plan_diff(base_plan, amended_plan)
        # The affected Work's design key includes its last signed generation.
        # An unrelated later change can only reuse a receipt since that generation.
        for nid in stale_nodes:
            last = max(i for i, a in enumerate(applied) if nid in a['stale_nodes'])
            eligible = {r['new_oracle_tree_sha256'] for r in applied[last:]}
            for cache in (active_receipts, active_integration_receipts):
                rec = cache.get(nid, {}).get('receipt', {})
                if rec.get('oracle_tree_sha256') not in eligible:
                    cache.pop(nid, None)
        prior_oracles.add(oracle_sha)
        for rec in applied:
            b_sha = str(rec.get('base_oracle_tree_sha256') or '')
            if b_sha:
                prior_oracles.add(b_sha)
        for rec in applied[:-1]:
            n_sha = str(rec.get('new_oracle_tree_sha256') or '')
            if n_sha:
                prior_oracles.add(n_sha)
        eff_files = {
            **{k: v for k, v in frozen_files.items() if not k.startswith(ORACLE_PREFIX)},
            **{k: v for k, v in amend_files.items() if k.startswith(ORACLE_PREFIX)},
        }
        if expected_plan != digest(base_plan):
            eff_files[PLAN_PATH] = amend_files[PLAN_PATH]
        eff_oracle_sha = amend_oracle_sha
    return applied, stale_nodes, prior_oracles, eff_files, eff_oracle_sha
