"""Hash-chained external Trial Ledger for Micro/Meso-loop falsification history.

Security & Integrity Invariants:
1. External-only storage: when ``chip_root`` is supplied, ``require_external`` forbids
   writing inside the chip Git checkout so HG1 freeze and ``write_scope`` remain untouched.
2. Append-only SHA-256 chain: every record binds ``prev_record_sha256`` and ``trial_index``.
   Deleting, reordering, or altering a failed trial breaks ``load_trial_ledger()`` fail-closed.
3. Provenance isolation: ``unverified_hypothesis`` is stored strictly as advisory text and
   projected into Evidence Graph G with ``origin='ai_unverified'``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from prism_core.analysis import text
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest
from .documents import parse_json, read_file
from .git_snapshot import require_external

SCHEMA = 'prism.trial-record/v1'
GENESIS_PREV: str | None = None


def _validate_body(body: dict[str, Any], expected_index: int, expected_prev: str | None) -> None:
    fields(
        body,
        {
            'schema',
            'trial_index',
            'prev_record_sha256',
            'trial_id',
            'epoch',
            'work',
            'frozen_commit',
            'candidate_commit',
            'dut_sha256',
            'oracle_tree_sha256',
            'changed_files',
            'result',
            'reasons',
            'margins',
            'metrics',
            'summary',
            'resolution',
            'unverified_hypothesis',
        },
        'trial record',
    )
    if body['schema'] != SCHEMA:
        raise ValueError('unsupported trial record schema')
    if body['trial_index'] != expected_index:
        raise ValueError(f'trial ledger index mismatch: expected {expected_index}, got {body["trial_index"]}')
    if expected_index == 1:
        if body['prev_record_sha256'] is not None:
            raise ValueError('trial ledger genesis record must have prev_record_sha256=None')
    elif hex_digest(body['prev_record_sha256'], 'prev_record_sha256') != expected_prev:
        raise ValueError('trial ledger hash chain broken (prev_record_sha256 mismatch)')
    text(body['trial_id'], 'trial.trial_id')
    if type(body['epoch']) is not int or body['epoch'] < 1:
        raise ValueError('trial.epoch must be >= 1')
    text(body['work'], 'trial.work')
    commit_sha(body['frozen_commit'])
    commit_sha(body['candidate_commit'])
    hex_digest(body['dut_sha256'], 'trial.dut_sha256')
    hex_digest(body['oracle_tree_sha256'], 'trial.oracle_tree_sha256')
    if body['result'] not in ('Pass', 'Fail'):
        raise ValueError('trial.result must be Pass or Fail')
    if not isinstance(body['changed_files'], list) or not all(isinstance(p, str) for p in body['changed_files']):
        raise ValueError('trial.changed_files must be a string list')
    if not isinstance(body['reasons'], list) or not all(isinstance(r, str) for r in body['reasons']):
        raise ValueError('trial.reasons must be a string list')
    for map_key in ('margins', 'metrics'):
        mp = body[map_key]
        if not isinstance(mp, dict) or not all(isinstance(k, str) and type(v) is int for k, v in mp.items()):
            raise ValueError(f'trial.{map_key} must be an int map')
    for str_key in ('summary', 'resolution', 'unverified_hypothesis'):
        if not isinstance(body[str_key], str):
            raise ValueError(f'trial.{str_key} must be a string')


def load_trial_ledger(ledger_path: Path, *, chip_root: Path | None = None) -> list[dict[str, Any]]:
    """Read and cryptographically verify every hash-chained record in a JSONL Trial Ledger."""
    if chip_root is not None:
        require_external(chip_root, ledger_path)
    if ledger_path.is_symlink():
        raise ValueError('trial ledger must not be a symlink')
    if not ledger_path.exists():
        return []
    raw_lines = [ln for ln in read_file(ledger_path).splitlines() if ln.strip()]
    records: list[dict[str, Any]] = []
    expected_prev = GENESIS_PREV
    for idx, raw in enumerate(raw_lines, 1):
        rec = parse_json(raw)
        if 'record_sha256' not in rec:
            raise ValueError('trial record missing record_sha256')
        rec_sha = hex_digest(rec['record_sha256'], 'record_sha256')
        body = {k: v for k, v in rec.items() if k != 'record_sha256'}
        _validate_body(body, idx, expected_prev)
        if digest(body) != rec_sha:
            raise ValueError(f'trial ledger tampered at index {idx}')
        records.append(rec)
        expected_prev = rec_sha
    return records


def append_trial_record(
    ledger_path: Path,
    *,
    epoch: int,
    work: str,
    frozen_commit: str,
    candidate_commit: str,
    dut_sha256: str,
    oracle_tree_sha256: str,
    changed_files: list[str],
    result: str,
    reasons: list[str],
    margins: dict[str, int],
    metrics: dict[str, int],
    trial_id: str = '',
    summary: str = '',
    resolution: str = '',
    unverified_hypothesis: str = '',
    chip_root: Path | None = None,
) -> dict[str, Any]:
    """Verify existing chain and append one canonical TrialRecord outside the chip repository."""
    existing = load_trial_ledger(ledger_path, chip_root=chip_root)
    idx = len(existing) + 1
    prev_sha = existing[-1]['record_sha256'] if existing else GENESIS_PREV
    tid = (trial_id or f'trial_{idx:03d}')[:48]
    auto_summary = summary or (', '.join(reasons) if reasons else f'{work} {result}')
    body: dict[str, Any] = {
        'schema': SCHEMA,
        'trial_index': idx,
        'prev_record_sha256': prev_sha,
        'trial_id': tid,
        'epoch': epoch,
        'work': work,
        'frozen_commit': frozen_commit,
        'candidate_commit': candidate_commit,
        'dut_sha256': dut_sha256,
        'oracle_tree_sha256': oracle_tree_sha256,
        'changed_files': list(changed_files),
        'result': result,
        'reasons': list(reasons),
        'margins': dict(margins),
        'metrics': dict(metrics),
        'summary': auto_summary[:220],
        'resolution': resolution[:160],
        'unverified_hypothesis': unverified_hypothesis[:220],
    }
    _validate_body(body, idx, prev_sha)
    rec_sha = digest(body)
    full_record = {**body, 'record_sha256': rec_sha}
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open('ab') as stream:
        stream.write(canonical(full_record) + b'\n')
    return full_record


def project_trials_for_graph(
    records: list[dict[str, Any]],
    *,
    current_candidate_id: str = '',
    current_candidate_commit: str = '',
    epoch: int | None = None,
) -> list[dict[str, Any]]:
    """Convert verified TrialRecords into Evidence Graph ``trials`` input entries, enforcing epoch & commit binding (RC-07)."""
    out: list[dict[str, Any]] = []
    for rec in records:
        if epoch is not None and int(rec['epoch']) != int(epoch):
            continue
        is_cur = bool(current_candidate_commit) and rec['candidate_commit'] == current_candidate_commit
        out.append({
            'trial_id': rec['trial_id'],
            'epoch': int(rec['epoch']),
            'work': rec['work'],
            'result': rec['result'],
            'dut_sha256': rec['dut_sha256'],
            'candidate_commit': rec['candidate_commit'],
            'reasons': list(rec['reasons']),
            'summary': rec['summary'],
            'resolution': rec['resolution'],
            'unverified_hypothesis': rec['unverified_hypothesis'],
            'is_current': is_cur,
        })
    return out
