"""Deterministic out-of-repo evidence re-acquisition and mechanical obligation closure."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from prism_core.canonical import commit_sha, hex_digest
from prism_core.obligations import closure_status

from .git_snapshot import require_external
from .hg2_chip import verify_archived_artifacts

OBLIGATION_REACQUISITION_SCHEMA = 'prism.obligation-reacquisition/v1'


def _expected_node_artifacts(report: dict[str, Any]) -> dict[str, dict[str, str]]:
    expected: dict[str, dict[str, str]] = {}
    for bucket in ('work_results', 'integration_results'):
        section = report.get(bucket)
        if not isinstance(section, dict):
            continue
        for nid, node_res in sorted(section.items()):
            meas = node_res.get('measurement') if isinstance(node_res, dict) else None
            arts = meas.get('artifacts') if isinstance(meas, dict) else None
            if isinstance(arts, dict):
                expected[str(nid)] = {str(k): str(v) for k, v in arts.items()}
    return expected


def reacquire_and_evaluate_obligations(
    artifacts_dir: Path,
    *,
    report: dict[str, Any],
    items: list[dict[str, Any]],
    chip_root: Path,
    contract: dict[str, Any] | None = None,
    tolerances: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Re-hash registered external archive bytes and run contract-derived closure_status.

    Never reads from or mutates frozen `governance/`. Requires `chip_root` and rejects
    symlinks/paths inside any chip worktree before resolving `artifacts_dir`.
    """
    if not isinstance(report, dict):
        raise ValueError('report must be a mapping')
    frozen = commit_sha(report.get('frozen_commit'))
    candidate = commit_sha(report.get('candidate_commit'))
    plan_sha = hex_digest(report.get('plan_sha256'), 'report.plan_sha256')
    manifest_sha = hex_digest(report.get('artifact_manifest_sha256'), 'report.artifact_manifest_sha256')
    oracle_sha = hex_digest(report.get('oracle_tree_sha256'), 'report.oracle_tree_sha256')
    effective_plan_sha: str | None = None
    if 'effective_plan_sha256' in report:
        effective_plan_sha = hex_digest(report['effective_plan_sha256'], 'report.effective_plan_sha256')
    if not isinstance(items, list) or not items:
        raise ValueError('items must be a non-empty list of obligation dictionaries')

    # Check unresolved path against chip_root BEFORE verify_archived_artifacts resolves symlinks.
    require_external(chip_root, artifacts_dir)
    art_info = verify_archived_artifacts(
        artifacts_dir,
        chip_root=chip_root,
        expected_frozen_commit=frozen,
        expected_candidate_commit=candidate,
        expected_plan_sha256=plan_sha,
        expected_manifest_sha256=manifest_sha,
        expected_oracle_tree_sha256=oracle_sha,
        expected_node_artifacts=_expected_node_artifacts(report),
    )

    results: dict[str, str] = {}
    closed_ids: list[str] = []
    failed_ids: list[str] = []
    stale_ids: list[str] = []
    unverified_ids: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('each obligation item must be a mapping')
        oid = item.get('obligation_id')
        if not isinstance(oid, str) or not oid.strip():
            raise ValueError('obligation item missing non-empty obligation_id')
        for req_key in ('node', 'check'):
            val = item.get(req_key)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f'obligation item {oid!r} missing non-empty {req_key}')
        if oid in seen:
            raise ValueError(f'duplicate obligation_id: {oid}')
        seen.add(oid)
        status = closure_status(
            item,
            report=report,
            documents=art_info['review_documents'],
            archive=art_info['manifest'],
            archive_sha=art_info['manifest_sha256'],
            contract=contract,
            tolerances=tolerances,
        )
        results[oid] = status
        if status == 'closed':
            closed_ids.append(oid)
        elif status == 'failed':
            failed_ids.append(oid)
        elif status == 'stale':
            stale_ids.append(oid)
        else:
            unverified_ids.append(oid)

    out: dict[str, Any] = {
        'schema': OBLIGATION_REACQUISITION_SCHEMA,
        'frozen_commit': frozen,
        'candidate_commit': candidate,
        'plan_sha256': plan_sha,
        'oracle_tree_sha256': oracle_sha,
        'archive_manifest_sha256': art_info['manifest_sha256'],
        'verified_files': art_info['verified_files'],
        'results': results,
        'closed_ids': closed_ids,
        'failed_ids': failed_ids,
        'stale_ids': stale_ids,
        'unverified_ids': unverified_ids,
        'all_closed': len(closed_ids) == len(items),
        'governance_mutated': False,
    }
    if effective_plan_sha is not None:
        out['effective_plan_sha256'] = effective_plan_sha
    return out
