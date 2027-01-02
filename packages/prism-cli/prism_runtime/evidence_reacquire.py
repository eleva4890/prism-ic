"""Deterministic out-of-repo evidence re-acquisition bound to frozen plan.json."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from prism_core.canonical import commit_sha, digest, hex_digest
from prism_core.obligations import closure_status, contract_items
from prism_core.plan import PLAN_PATH

from .documents import parse_json
from .git_snapshot import Revision, require_external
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


def _load_frozen_plan_bindings(
    chip_root: Path,
    frozen: str,
    plan_sha: str,
) -> tuple[dict[str, Any] | None, dict[str, int] | None, list[dict[str, Any]]]:
    """Derive contract, measurement_tolerances, and frozen obligations strictly from frozen_commit."""
    frozen_files = Revision.at(chip_root, frozen).read_head()
    if PLAN_PATH not in frozen_files:
        raise ValueError(f'frozen commit {frozen[:12]} missing {PLAN_PATH}')
    frozen_plan = parse_json(frozen_files[PLAN_PATH])
    if not isinstance(frozen_plan, dict):
        raise ValueError(f'frozen {PLAN_PATH} must be a JSON object')
    actual_plan_sha = digest(frozen_plan)
    if actual_plan_sha != plan_sha:
        raise ValueError(
            f'report plan_sha256 disagrees with frozen commit {PLAN_PATH} '
            f'(frozen {actual_plan_sha[:12]}, report {plan_sha[:12]})'
        )
    contract = frozen_plan.get('design_contract') if isinstance(frozen_plan.get('design_contract'), dict) else None
    tolerances = frozen_plan.get('measurement_tolerances') if isinstance(frozen_plan.get('measurement_tolerances'), dict) else None
    frozen_items = contract_items(contract) if isinstance(contract, dict) else []
    return contract, tolerances, frozen_items


def reacquire_and_evaluate_obligations(
    artifacts_dir: Path,
    *,
    report: dict[str, Any],
    chip_root: Path,
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Re-hash external archive bytes and evaluate obligations against the frozen commit plan.

    PR21-2: `contract`, `measurement_tolerances`, and required frozen contract obligations
    are derived exclusively from `chip_root`'s `frozen_commit` (never caller-supplied).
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

    # Check unresolved path against chip_root BEFORE verify_archived_artifacts resolves symlinks.
    require_external(chip_root, artifacts_dir)
    contract, tolerances, frozen_items = _load_frozen_plan_bindings(chip_root, frozen, plan_sha)

    if items is None:
        eval_items = frozen_items
        if not eval_items:
            raise ValueError('frozen plan has no contract obligations to evaluate')
    else:
        if not isinstance(items, list) or not items:
            raise ValueError('items must be a non-empty list of obligation dictionaries')
        eval_items = items
        supplied_by_id: dict[str, str] = {}
        for entry in eval_items:
            if not isinstance(entry, dict) or not isinstance(entry.get('obligation_id'), str):
                raise ValueError('each obligation item must be a mapping with string obligation_id')
            oid = entry['obligation_id']
            if oid in supplied_by_id:
                raise ValueError(f'duplicate obligation_id: {oid}')
            supplied_by_id[oid] = digest(entry)
        for req_item in frozen_items:
            rid = req_item['obligation_id']
            if rid not in supplied_by_id:
                raise ValueError(f'items missing frozen contract obligation: {rid}')
            if supplied_by_id[rid] != digest(req_item):
                raise ValueError(f'obligation {rid} differs from frozen contract definition')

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
    for item in eval_items:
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
        'all_closed': len(closed_ids) == len(eval_items),
    }
    if effective_plan_sha is not None:
        out['effective_plan_sha256'] = effective_plan_sha
    return out
