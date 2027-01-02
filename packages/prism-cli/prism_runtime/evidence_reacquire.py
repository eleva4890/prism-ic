"""Deterministic out-of-repo evidence re-acquisition bound to frozen plan.json."""
from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Any

from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from prism_core.obligations import (
    VALID_OBLIGATION_STATUSES,
    apply_audit_finding_to_hold,
    closure_status,
    contract_items,
)
from prism_core.plan import PLAN_PATH

from .documents import load_json, parse_json
from .git_snapshot import Revision, require_external
from .hg2_chip import verify_archived_artifacts
from .oracle_amendment_runner import load_verified_amendments
from .oracle_tree import oracle_tree_digest

OBLIGATION_REACQUISITION_SCHEMA = 'prism.obligation-reacquisition/v1'
PRIOR_HOLDS_ENVELOPE_SCHEMA = 'prism.obligation-hold-input/v1'
_REACQ_TRANSITION_KEYS = frozenset({
    'prior_statuses', 'new_finding_ids', 'transitions',
    'remaining_open_ids', 'released_hold_ids', 'all_next_closed',
})


def _validate_status_map(raw: Any, label: str, *, allow_empty: bool = False) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f'{label} must be a mapping')
    if not allow_empty and not raw:
        raise ValueError(f'{label} must be non-empty')
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError(f'{label} contains invalid obligation_id key: {k!r}')
        if not isinstance(v, str) or v not in VALID_OBLIGATION_STATUSES:
            raise ValueError(f'{label}[{k!r}] has invalid status: {v!r}')
        out[k] = v
    return out


def parse_prior_hold_input(doc: Any) -> tuple[dict[str, str], set[str]]:
    """Parse prior obligation/hold statuses (and optional new_finding_ids) fail-closed."""
    if not isinstance(doc, dict):
        raise ValueError('prior holds input must be a JSON object')
    if doc.get('schema') == OBLIGATION_REACQUISITION_SCHEMA:
        if _REACQ_TRANSITION_KEYS.intersection(doc) and 'next_results' not in doc:
            raise ValueError(
                f'{OBLIGATION_REACQUISITION_SCHEMA} carries hold transition fields without next_results'
            )
        source_key = 'next_results' if 'next_results' in doc else 'results'
        if source_key not in doc:
            raise ValueError(f'{OBLIGATION_REACQUISITION_SCHEMA} missing {source_key}')
        return _validate_status_map(doc[source_key], source_key, allow_empty=False), set()
    if 'prior_statuses' in doc or 'new_finding_ids' in doc:
        extra = set(doc) - {'schema', 'prior_statuses', 'new_finding_ids'}
        if extra:
            raise ValueError(f'unexpected keys in prior holds envelope: {sorted(extra)}')
        if 'schema' in doc and doc['schema'] != PRIOR_HOLDS_ENVELOPE_SCHEMA:
            raise ValueError(f'unsupported prior holds envelope schema: {doc["schema"]!r}')
        if 'prior_statuses' not in doc:
            raise ValueError('prior holds envelope requires prior_statuses')
        prior_map = _validate_status_map(doc['prior_statuses'], 'prior_statuses', allow_empty=True)
        findings: set[str] = set()
        if 'new_finding_ids' in doc:
            raw_findings = doc['new_finding_ids']
            if not isinstance(raw_findings, list):
                raise ValueError('new_finding_ids must be a list of non-empty strings')
            for fid in raw_findings:
                if not isinstance(fid, str) or not fid.strip():
                    raise ValueError(f'invalid entry in new_finding_ids: {fid!r}')
                if fid in findings:
                    raise ValueError(f'duplicate obligation_id in new_finding_ids: {fid!r}')
                findings.add(fid)
        return prior_map, findings
    return _validate_status_map(doc, 'prior_holds', allow_empty=True), set()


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


def _extract_plan_bindings(
    plan: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, int] | None, list[dict[str, Any]]]:
    contract = plan.get('design_contract') if isinstance(plan.get('design_contract'), dict) else None
    tolerances = plan.get('measurement_tolerances') if isinstance(plan.get('measurement_tolerances'), dict) else None
    req_items = contract_items(contract) if isinstance(contract, dict) else []
    return contract, tolerances, req_items


def _load_frozen_and_effective_plan(
    chip_root: Path,
    frozen: str,
    plan_sha: str,
    oracle_sha: str,
    effective_plan_sha: str | None,
    *,
    report: dict[str, Any],
    hg1_manifest: dict[str, Any] | None = None,
    amendments_folder: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Derive active plan strictly from frozen_commit and cryptographically verified amendments."""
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
    if hg1_manifest is not None:
        if not isinstance(hg1_manifest, dict):
            raise ValueError('hg1_manifest must be a mapping')
        if commit_sha(hg1_manifest.get('commit_sha')) != frozen:
            raise ValueError('hg1_manifest commit_sha disagrees with report frozen_commit')
        if hg1_manifest.get('plan_sha256') != plan_sha:
            raise ValueError('hg1_manifest plan_sha256 disagrees with report plan_sha256')

    if 'freeze_verified' in report and type(report['freeze_verified']) is not bool:
        raise ValueError('report.freeze_verified must be a bool')
    if report.get('verification_release') and report.get('freeze_verified') is not True:
        raise ValueError('report verification_release requires freeze_verified=True')
    dc_frozen = frozen_plan.get('design_contract')
    if (
        isinstance(dc_frozen, dict)
        and isinstance(dc_frozen.get('distribution'), dict)
        and 'freeze_verified' not in report
    ):
        raise ValueError('distributed design_contract report requires explicit freeze_verified boolean')

    verified_amendments: list[dict[str, Any]] = []
    effective_plan: dict[str, Any] | None = None
    if 'design_contract' in frozen_plan and report.get('freeze_verified') is True:
        if not report.get('verification_release'):
            raise ValueError('verified design_contract report requires verification_release')
        from .verification_release import resolve
        release = resolve(
            chip_root,
            frozen_files,
            frozen,
            report.get('repository_id'),
            folder=amendments_folder,
            fingerprint=expected_signer_fingerprint,
        )
        if release['head'] != report.get('verification_release'):
            raise ValueError('report verification_release disagrees with protected branch head')
        if hg1_manifest is not None:
            if (
                release['record']['hg1_manifest_sha256'] != digest(hg1_manifest)
                or release['initial_cert'] != digest(hg1_manifest.get('g1_measurement'))
            ):
                raise ValueError('published initial qualification differs from HG1')
        verified_amendments = list(release['record']['amendments'])
        rel_plan = parse_json(release['files'][PLAN_PATH])
        if not isinstance(rel_plan, dict):
            raise ValueError(f'verification release {PLAN_PATH} must be a JSON object')
        effective_plan = rel_plan
        if verified_amendments and release['record']['qualification_sha256'] != digest(report.get('requalification')):
            raise ValueError('unbound amended qualification')
    elif amendments_folder is not None:
        if not expected_signer_fingerprint or not expected_signer_fingerprint.strip():
            raise ValueError('amendments_folder requires expected_signer_fingerprint')
        require_external(chip_root, amendments_folder)
        verified_amendments = load_verified_amendments(
            amendments_folder,
            frozen_commit=frozen,
            epoch=int(frozen_plan['epoch']),
            expected_signer_fingerprint=expected_signer_fingerprint,
        )
        if verified_amendments:
            want_plan_sha = next(
                (a['new_plan_sha256'] for a in reversed(verified_amendments) if 'new_plan_sha256' in a),
                plan_sha,
            )
            if want_plan_sha != plan_sha or amended_oracle_revision is not None:
                rev = amended_oracle_revision or report.get('verification_release')
                if not rev:
                    raise ValueError('amended plan requires amended_oracle_revision or verification_release')
                amd_files = Revision.at(chip_root, commit_sha(str(rev))).read_head()
                if oracle_tree_digest(amd_files) != verified_amendments[-1]['new_oracle_tree_sha256']:
                    raise ValueError('amended oracle revision tree differs from latest approved amendment')
                if PLAN_PATH not in amd_files:
                    raise ValueError(f'amended oracle revision missing {PLAN_PATH}')
                amd_plan = parse_json(amd_files[PLAN_PATH])
                if not isinstance(amd_plan, dict):
                    raise ValueError(f'amended {PLAN_PATH} must be a JSON object')
                if digest(amd_plan) != want_plan_sha:
                    raise ValueError('amended oracle revision plan_sha256 differs from approved amendment')
                effective_plan = amd_plan

    if verified_amendments:
        expected_plan_sha = next(
            (a['new_plan_sha256'] for a in reversed(verified_amendments) if 'new_plan_sha256' in a),
            plan_sha,
        )
        if effective_plan_sha is not None and effective_plan_sha != expected_plan_sha:
            raise ValueError('report effective_plan_sha256 disagrees with verified amendment history')
        if effective_plan_sha is None and expected_plan_sha != plan_sha:
            raise ValueError('amended report missing effective_plan_sha256')
        if report.get('applied_amendments') != verified_amendments:
            raise ValueError('report applied_amendments disagrees with verified amendment ledger')
        if oracle_sha != verified_amendments[-1]['new_oracle_tree_sha256']:
            raise ValueError('report oracle_tree_sha256 disagrees with latest approved amendment')
    else:
        if report.get('applied_amendments'):
            raise ValueError('report applied_amendments requires a verified amendment ledger')
        if effective_plan_sha is not None and effective_plan_sha != plan_sha:
            raise ValueError('report effective_plan_sha256 differs from frozen plan without verified amendments')
        if any(p.startswith('verify/') for p in frozen_files):
            frozen_oracle_sha = oracle_tree_digest(frozen_files)
            if oracle_sha != frozen_oracle_sha:
                raise ValueError('report oracle_tree_sha256 disagrees with frozen commit verify/ tree')
        elif (
            isinstance(hg1_manifest, dict)
            and isinstance(hg1_manifest.get('oracle_tree_sha256'), str)
            and oracle_sha != hg1_manifest['oracle_tree_sha256']
        ):
            raise ValueError('report oracle_tree_sha256 disagrees with hg1_manifest')

    active_plan = effective_plan if isinstance(effective_plan, dict) else frozen_plan
    return active_plan, verified_amendments


def _resolve_eval_items(
    items: list[dict[str, Any]] | None,
    required_contract_items: list[dict[str, Any]],
    hg1_manifest: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if items is None:
        manifest_items = (
            hg1_manifest.get('hg2_closure_items')
            if isinstance(hg1_manifest, dict) and isinstance(hg1_manifest.get('hg2_closure_items'), list)
            else None
        )
        if manifest_items:
            req_by_id = {req['obligation_id']: req for req in required_contract_items}
            eval_items = list(required_contract_items)
            seen_ids = set(req_by_id)
            for entry in manifest_items:
                if not isinstance(entry, dict) or not isinstance(entry.get('obligation_id'), str):
                    raise ValueError('each hg1_manifest hg2_closure_items entry must have string obligation_id')
                oid = entry['obligation_id']
                if oid in req_by_id:
                    if digest(entry) != digest(req_by_id[oid]):
                        raise ValueError(f'hg1_manifest obligation {oid} differs from active contract definition')
                    continue
                if oid in seen_ids:
                    raise ValueError(f'duplicate obligation_id in hg1_manifest: {oid}')
                seen_ids.add(oid)
                eval_items.append(entry)
            return eval_items
        if not required_contract_items:
            raise ValueError('frozen plan has no contract obligations to evaluate')
        return required_contract_items

    if not isinstance(items, list) or not items:
        raise ValueError('items must be a non-empty list of obligation dictionaries')
    supplied_by_id: dict[str, str] = {}
    for entry in items:
        if not isinstance(entry, dict) or not isinstance(entry.get('obligation_id'), str):
            raise ValueError('each obligation item must be a mapping with string obligation_id')
        oid = entry['obligation_id']
        if oid in supplied_by_id:
            raise ValueError(f'duplicate obligation_id: {oid}')
        supplied_by_id[oid] = digest(entry)
    for req_item in required_contract_items:
        rid = req_item['obligation_id']
        if rid not in supplied_by_id:
            raise ValueError(f'items missing frozen contract obligation: {rid}')
        if supplied_by_id[rid] != digest(req_item):
            raise ValueError(f'obligation {rid} differs from frozen contract definition')
    return items


def reacquire_and_evaluate_obligations(
    artifacts_dir: Path,
    *,
    report: dict[str, Any],
    chip_root: Path,
    items: list[dict[str, Any]] | None = None,
    hg1_manifest: dict[str, Any] | None = None,
    amendments_folder: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
    prior_statuses: dict[str, str] | None = None,
    new_finding_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Re-hash external archive bytes and evaluate obligations against the frozen/amended plan.

    PR21-2: `contract`, `measurement_tolerances`, and required contract obligations are derived
    exclusively from `chip_root`'s `frozen_commit` and verified signed amendments (never caller-supplied).
    """
    if not isinstance(report, dict):
        raise ValueError('report must be a mapping')
    if new_finding_ids is not None and prior_statuses is None:
        raise ValueError('new_finding_ids requires prior_statuses')
    if new_finding_ids is not None and not isinstance(new_finding_ids, (set, list, tuple)):
        raise ValueError('new_finding_ids must be a set, list, or tuple of obligation_id strings')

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
    active_plan, verified_amendments = _load_frozen_and_effective_plan(
        chip_root,
        frozen,
        plan_sha,
        oracle_sha,
        effective_plan_sha,
        report=report,
        hg1_manifest=hg1_manifest,
        amendments_folder=amendments_folder,
        expected_signer_fingerprint=expected_signer_fingerprint,
        amended_oracle_revision=amended_oracle_revision,
    )
    contract, tolerances, required_contract_items = _extract_plan_bindings(active_plan)
    eval_items = _resolve_eval_items(items, required_contract_items, hg1_manifest)

    pex_pol = (contract or {}).get('pex_policy') if isinstance(contract, dict) else None
    exp_pex_top = pex_pol.get('top_subckt') if isinstance(pex_pol, dict) else None
    art_info = verify_archived_artifacts(
        artifacts_dir,
        chip_root=chip_root,
        expected_frozen_commit=frozen,
        expected_candidate_commit=candidate,
        expected_plan_sha256=plan_sha,
        expected_manifest_sha256=manifest_sha,
        expected_oracle_tree_sha256=oracle_sha,
        expected_node_artifacts=_expected_node_artifacts(report),
        expected_pex_top=exp_pex_top if isinstance(exp_pex_top, str) and exp_pex_top else None,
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
    if verified_amendments:
        out['applied_amendment_count'] = len(verified_amendments)

    if prior_statuses is not None:
        checked_prior = _validate_status_map(prior_statuses, 'prior_statuses', allow_empty=True)
        for oid in sorted(checked_prior):
            if oid not in results:
                raise ValueError(f'unknown obligation_id in prior_statuses: {oid!r}')
        finding_set: set[str] = set()
        if new_finding_ids is not None:
            for fid in new_finding_ids:
                if not isinstance(fid, str) or not fid.strip():
                    raise ValueError(f'invalid entry in new_finding_ids: {fid!r}')
                if fid in finding_set:
                    raise ValueError(f'duplicate obligation_id in new_finding_ids: {fid!r}')
                if fid not in results:
                    raise ValueError(f'unknown obligation_id in new_finding_ids: {fid!r}')
                finding_set.add(fid)
        transitions: dict[str, dict[str, Any]] = {}
        next_results: dict[str, str] = {}
        released_hold_ids: list[str] = []
        remaining_open_ids: list[str] = []
        for item in eval_items:
            oid = item['obligation_id']
            measured_st = results[oid]
            has_finding = oid in finding_set
            prior_st = checked_prior.get(oid)
            base_prior = prior_st if prior_st is not None else measured_st
            next_st = apply_audit_finding_to_hold(
                base_prior,
                new_finding_present=has_finding,
                closure_result=measured_st,
            )
            transitions[oid] = {
                'prior_status': prior_st,
                'measured_status': measured_st,
                'new_finding_present': has_finding,
                'next_status': next_st,
            }
            next_results[oid] = next_st
            if prior_st == 'hold' and next_st == 'closed':
                released_hold_ids.append(oid)
            if next_st != 'closed':
                remaining_open_ids.append(oid)
        out['prior_statuses'] = checked_prior
        out['new_finding_ids'] = sorted(finding_set)
        out['transitions'] = transitions
        out['next_results'] = next_results
        out['released_hold_ids'] = released_hold_ids
        out['remaining_open_ids'] = remaining_open_ids
        out['all_next_closed'] = len(remaining_open_ids) == 0

    return out


_ARCHIVE_BLOCKER_PREFIXES = (
    'unverified_archived_artifacts',
    'unverified_inspection',
    'design_contract: missing or mismatched measurement archive',
)


def _read_regular_external_json(root_path: Path, path: Path) -> Any:
    require_external(root_path, path)
    o_flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, o_flags)
    except OSError as exc:
        raise ValueError(f'prior holds file missing or symlink: {path}') from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f'prior holds file must be a regular file: {path}')
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read()
    return parse_json(raw)


def _write_regular_external_json(root_path: Path, path: Path, doc: dict[str, Any]) -> None:
    require_external(root_path, path)
    if path.is_symlink():
        raise ValueError(f'reacquire output path cannot be a symlink: {path}')
    path.parent.mkdir(parents=True, exist_ok=True)
    o_flags = (
        os.O_CREAT | os.O_TRUNC | os.O_WRONLY
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_NONBLOCK', 0)
    )
    fd = os.open(path, o_flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f'reacquire output path must be a regular file: {path}')
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, 'wb') as stream:
        stream.write(canonical(doc) + b'\n')


def attach_layer0_reacquisition(
    layer0_report: dict[str, Any],
    *,
    root: Path,
    dag_report_path: Path,
    hg1_manifest_path: Path,
    artifacts_dir: Path | None = None,
    allow_reused_receipts: bool = False,
    amendments_folder: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
    reacquire_out: Path | None = None,
    prior_holds_path: Path | None = None,
) -> dict[str, Any]:
    """Run deterministic archive reacquisition and attach results outside layer0 (keeps hg2_chip DAG acyclic)."""
    if reacquire_out is None and prior_holds_path is None:
        return layer0_report
    if artifacts_dir is None:
        raise ValueError('--reacquire-out / --prior-holds requires --artifacts-dir for independent archive re-hashing')
    if allow_reused_receipts:
        raise ValueError('deterministic obligation reacquisition refuses diagnostic --allow-reused-receipts')
    root_path = root.resolve(strict=True)
    require_external(root_path, dag_report_path)
    require_external(root_path, hg1_manifest_path)

    layer0 = layer0_report.get('layer0')
    if not isinstance(layer0, dict):
        raise ValueError('layer0_report missing layer0 mapping')
    for blocker in layer0.get('hard_blockers') or ():
        if str(blocker).startswith(_ARCHIVE_BLOCKER_PREFIXES):
            raise ValueError(f'cannot emit obligation reacquisition when archive verification failed: {blocker}')

    prior_statuses: dict[str, str] | None = None
    new_finding_ids: set[str] | None = None
    if prior_holds_path is not None:
        prior_statuses, new_finding_ids = parse_prior_hold_input(
            _read_regular_external_json(root_path, prior_holds_path),
        )

    dag_report = load_json(dag_report_path)
    hg1_manifest = load_json(hg1_manifest_path)
    reacq_doc = reacquire_and_evaluate_obligations(
        artifacts_dir,
        report=dag_report,
        chip_root=root_path,
        hg1_manifest=hg1_manifest,
        amendments_folder=amendments_folder,
        expected_signer_fingerprint=expected_signer_fingerprint,
        amended_oracle_revision=amended_oracle_revision,
        prior_statuses=prior_statuses,
        new_finding_ids=new_finding_ids,
    )

    rev_ev = layer0.get('review_evidence')
    if not isinstance(rev_ev, dict) or not isinstance(rev_ev.get('obligation_results'), dict):
        raise ValueError('layer0 review_evidence missing obligation_results mapping for parity check')
    l0_obl = rev_ev['obligation_results']
    if set(l0_obl) != set(reacq_doc['results']):
        raise ValueError(
            'obligation reacquisition key set disagrees with Layer-0: '
            f'missing_in_reacq={sorted(set(l0_obl) - set(reacq_doc["results"]))} '
            f'extra_in_reacq={sorted(set(reacq_doc["results"]) - set(l0_obl))}'
        )
    for oid in sorted(l0_obl):
        if reacq_doc['results'][oid] != l0_obl[oid]:
            raise ValueError(
                f'obligation reacquisition disagrees with Layer-0 for {oid}: '
                f'reacquired={reacq_doc["results"][oid]!r} vs layer0={l0_obl[oid]!r}'
            )

    if reacquire_out is not None:
        _write_regular_external_json(root_path, reacquire_out, reacq_doc)

    layer0_report['obligation_reacquisition'] = reacq_doc
    layer0_report['obligation_reacquisition_sha256'] = digest(reacq_doc)
    if 'released_hold_ids' in reacq_doc:
        layer0_report['released_hold_ids'] = list(reacq_doc['released_hold_ids'])
    return layer0_report
