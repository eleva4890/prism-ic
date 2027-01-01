"""Deterministic out-of-repo evidence re-acquisition and mechanical obligation closure."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from prism_core.obligations import closure_status

from .hg2_chip import verify_archived_artifacts

OBLIGATION_REACQUISITION_SCHEMA = 'prism.obligation-reacquisition/v1'
_REQUIRED_REPORT_KEYS = (
    'frozen_commit',
    'candidate_commit',
    'plan_sha256',
    'artifact_manifest_sha256',
    'oracle_tree_sha256',
)


def _expected_node_artifacts(report: dict[str, Any]) -> dict[str, dict[str, str]]:
    expected: dict[str, dict[str, str]] = {}
    for bucket in ('work_results', 'integration_results'):
        section = report.get(bucket)
        if not isinstance(section, dict):
            continue
        for nid, node_res in sorted(section.items()):
            arts = (node_res.get('measurement') or {}).get('artifacts') if isinstance(node_res, dict) else None
            if isinstance(arts, dict):
                expected[str(nid)] = {str(k): str(v) for k, v in arts.items()}
    return expected


def reacquire_and_evaluate_obligations(
    artifacts_dir: Path,
    *,
    report: dict[str, Any],
    items: list[dict[str, Any]],
    contract: dict[str, Any] | None = None,
    chip_root: Path | None = None,
) -> dict[str, Any]:
    """Re-hash registered external archive bytes and run contract-derived closure_status.

    Never reads from or mutates frozen `governance/`. Raises ValueError if the archive
    is inside `chip_root`, lacks required report bindings, or fails SHA-256 verification.
    """
    if not isinstance(report, dict):
        raise ValueError('report must be a mapping')
    missing = [k for k in _REQUIRED_REPORT_KEYS if not isinstance(report.get(k), str) or not report[k]]
    if missing:
        raise ValueError(f'report missing required binding key(s): {", ".join(missing)}')
    if not isinstance(items, list):
        raise ValueError('items must be a list of obligation dictionaries')

    art_info = verify_archived_artifacts(
        artifacts_dir,
        chip_root=chip_root,
        expected_frozen_commit=report['frozen_commit'],
        expected_candidate_commit=report['candidate_commit'],
        expected_plan_sha256=report['plan_sha256'],
        expected_manifest_sha256=report['artifact_manifest_sha256'],
        expected_oracle_tree_sha256=report['oracle_tree_sha256'],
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

    return {
        'schema': OBLIGATION_REACQUISITION_SCHEMA,
        'frozen_commit': report['frozen_commit'],
        'candidate_commit': report['candidate_commit'],
        'plan_sha256': report['plan_sha256'],
        'oracle_tree_sha256': report['oracle_tree_sha256'],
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
