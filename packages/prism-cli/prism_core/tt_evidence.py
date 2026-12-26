"""Tiny Tapeout artifact, official precheck XML, and shuttle provenance verification (P1-C).

Pure deterministic policy (`prism_core`):
- Separates `preview_zip`, `official_actions_artifact`, and `shuttle_recorded` states.
- Validates both `custom_gds` and `digital` `tt_submission` archive layouts.
- Strictly validates parsed precheck testcases (no errors/failures/skips/duplicates/missing/empty)
  against shuttle-pinned `tools_sha` check lists; rejects unknown revisions and cross-shuttle reuse.
- Separates `custom_gds` `commit_id.json` from shuttle-recorded `project_id` records.
- Never substitutes PR merge SHA for design SHA and never treats official precheck alone as tapeout signoff.
"""
import re
from typing import Any

from .attestation import positive_id
from .canonical import commit_sha, digest, hex_digest
from .evidence_types import ParsedPrecheckXml
from .tt_shuttle import get_shuttle_profile, resolve_precheck_revision

ARTIFACT_STATES = frozenset({
    'preview_zip',
    'unverified_local_archive',
    'official_actions_artifact',
    'shuttle_recorded',
})
INDEPENDENT_SIGNOFF_REQUIRED = ('lvs', 'pex', 'analog_perf', 'em_ir', 'timing')

_REPO_URL_RE = re.compile(r'^https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100})$')
_WORKFLOW_URL_RE = re.compile(
    r'^https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100})/actions/runs/(\d+)$'
)


def expected_submission_layout(top_module: str, *, flow: str) -> dict[str, Any]:
    """Return required exact paths and allowed prefixes for a `tt_submission` archive by flow."""
    if flow == 'custom_gds':
        prefix = f'tt_submission/{top_module}'
        required = {
            'info.yaml',
            'LICENSE',
            'docs/info.md',
            f'{prefix}.gds',
            f'{prefix}.oas',
            f'{prefix}.lef',
            f'{prefix}.v',
            'tt_submission/commit_id.json',
            'tt_submission/pdk.json',
        }
        return {
            'flow': 'custom_gds',
            'required': required,
            'allowed_prefixes': ('docs/',),
            'strict_exact_outside_docs': True,
        }
    if flow == 'digital':
        prefix = f'tt_submission/{top_module}'
        required = {
            'info.yaml',
            'LICENSE',
            'docs/info.md',
            f'{prefix}.gds',
            f'{prefix}.oas',
            f'{prefix}.lef',
            f'{prefix}.v',
            'tt_submission/commit_id.json',
            'tt_submission/pdk.json',
        }
        return {
            'flow': 'digital',
            'required': required,
            'allowed_prefixes': ('docs/', 'src/', 'tt_submission/'),
            'optional_digital_markers': ('resolved.json', 'stats.json', '.spef', '.pnl.v', '.nl.v'),
            'strict_exact_outside_docs': False,
        }
    raise ValueError(f'unsupported Tiny Tapeout submission flow: {flow!r}')


def validate_archive_paths(member_names: list[str], *, top_module: str, flow: str) -> dict[str, Any]:
    """Reject path traversal, duplicates, missing required entries, and unexpected paths."""
    layout = expected_submission_layout(top_module, flow=flow)
    errors: list[dict[str, str]] = []
    seen: set[str] = set()
    for name in member_names:
        if not isinstance(name, str) or not name or '\x00' in name or name.startswith('/') or name.startswith('\\'):
            errors.append({'code': 'unsafe_archive_path', 'detail': f'unsafe archive entry: {name!r}'})
            continue
        parts = name.replace('\\', '/').split('/')
        if '..' in parts or '.' in parts or '' in parts:
            errors.append({'code': 'path_traversal', 'detail': f'path traversal or empty segment in archive: {name!r}'})
            continue
        if name in seen:
            errors.append({'code': 'duplicate_archive_entry', 'detail': f'duplicate archive entry: {name}'})
            continue
        seen.add(name)

    missing = sorted(layout['required'] - seen)
    for m in missing:
        errors.append({'code': 'missing_archive_entry', 'detail': f'missing required archive entry: {m}'})

    extra = sorted(seen - layout['required'])
    unexpected: list[str] = []
    for item in extra:
        if not any(item.startswith(pref) for pref in layout['allowed_prefixes']):
            unexpected.append(item)
        elif layout['strict_exact_outside_docs'] and not item.startswith('docs/'):
            unexpected.append(item)
    if unexpected:
        errors.append({
            'code': 'unexpected_archive_entries',
            'detail': f'unexpected entries for {flow} submission: {unexpected[:8]}',
        })

    # Digital archives may carry gate netlist, resolved.json, stats, SPEF under tt_submission/
    digital_artifacts: list[str] = []
    if flow == 'digital':
        for item in sorted(seen):
            if item.startswith('tt_submission/') and item not in layout['required']:
                digital_artifacts.append(item)

    return {
        'ok': len(errors) == 0,
        'flow': flow,
        'member_count': len(seen),
        'missing': missing,
        'unexpected': unexpected,
        'digital_extra_artifacts': digital_artifacts,
        'errors': errors,
    }


def validate_custom_gds_commit_id(
    doc: dict[str, Any],
    *,
    expected_repo: str,
    expected_submission_sha: str,
    expected_run_id: int,
    design_sha: str | None = None,
    pr_merge_sha: str | None = None,
) -> dict[str, Any]:
    """Validate `tt_submission/commit_id.json` emitted by `custom_gds` / `tt-gds-action` (no project_id)."""
    errors: list[dict[str, str]] = []
    if not isinstance(doc, dict):
        return {'ok': False, 'errors': [{'code': 'invalid_commit_id', 'detail': 'commit_id.json must be a JSON object'}]}
    if 'project_id' in doc:
        errors.append({
            'code': 'shuttle_schema_in_action_artifact',
            'detail': 'custom_gds commit_id.json must not contain shuttle-assigned project_id (use shuttle_recorded validator)',
        })
    want_url = f'https://github.com/{expected_repo}'
    want_sha = commit_sha(expected_submission_sha)
    want_run = positive_id(expected_run_id)
    want_wf = f'{want_url}/actions/runs/{want_run}'

    if doc.get('repo') != want_url:
        errors.append({'code': 'commit_id_repo_mismatch', 'detail': f'commit_id.repo {doc.get("repo")!r} != {want_url!r}'})
    if doc.get('commit') != want_sha:
        errors.append({'code': 'commit_id_sha_mismatch', 'detail': f'commit_id.commit {doc.get("commit")!r} != {want_sha!r}'})
    if doc.get('workflow_url') != want_wf:
        errors.append({'code': 'commit_id_run_mismatch', 'detail': f'commit_id.workflow_url {doc.get("workflow_url")!r} != {want_wf!r}'})
    if not isinstance(doc.get('app'), str) or not doc['app'].strip():
        errors.append({'code': 'missing_commit_id_app', 'detail': 'commit_id.json missing app string'})
    if pr_merge_sha is not None and design_sha is not None and commit_sha(design_sha) == commit_sha(pr_merge_sha):
        errors.append({
            'code': 'pr_merge_sha_substituted',
            'detail': 'design_sha must not be substituted with a PR merge SHA',
        })
    return {'ok': len(errors) == 0, 'schema_kind': 'action_commit_id', 'errors': errors}


def validate_shuttle_recorded_commit_id(
    doc: dict[str, Any],
    *,
    expected_repo: str,
    expected_submission_sha: str,
    expected_project_id: int,
    shuttle_commit_sha: str,
    expected_run_id: int | None = None,
) -> dict[str, Any]:
    """Validate shuttle-recorded `projects/<top>/commit_id.json` bound to a pinned shuttle commit SHA."""
    errors: list[dict[str, str]] = []
    shuttle_sha = commit_sha(shuttle_commit_sha)
    want_url = f'https://github.com/{expected_repo}'
    want_sha = commit_sha(expected_submission_sha)
    want_pid = positive_id(expected_project_id)

    if not isinstance(doc, dict):
        return {'ok': False, 'errors': [{'code': 'invalid_shuttle_record', 'detail': 'shuttle commit_id.json must be a JSON object'}]}
    if doc.get('repo') != want_url:
        errors.append({'code': 'shuttle_repo_mismatch', 'detail': f'shuttle record repo {doc.get("repo")!r} != {want_url!r}'})
    if doc.get('commit') != want_sha:
        errors.append({'code': 'shuttle_commit_mismatch', 'detail': f'shuttle record commit {doc.get("commit")!r} != {want_sha!r}'})
    if doc.get('project_id') != want_pid:
        errors.append({'code': 'shuttle_project_id_mismatch', 'detail': f'shuttle record project_id {doc.get("project_id")!r} != {want_pid}'})
    wf_url = doc.get('workflow_url')
    if not isinstance(wf_url, str) or not _WORKFLOW_URL_RE.fullmatch(wf_url):
        errors.append({'code': 'invalid_workflow_url', 'detail': f'invalid workflow_url in shuttle record: {wf_url!r}'})
    elif expected_run_id is not None:
        want_wf = f'{want_url}/actions/runs/{positive_id(expected_run_id)}'
        if wf_url != want_wf:
            errors.append({'code': 'shuttle_run_mismatch', 'detail': f'shuttle workflow_url {wf_url!r} != {want_wf!r}'})

    return {
        'ok': len(errors) == 0,
        'schema_kind': 'shuttle_recorded_commit_id',
        'shuttle_commit_sha': shuttle_sha,
        'project_id': want_pid,
        'errors': errors,
    }


def validate_parsed_precheck(
    parsed: ParsedPrecheckXml,
    *,
    shuttle: str,
    tools_sha: str,
    action_sha: str | None = None,
    exit_code: int = 0,
    input_gds_sha256: str | None = None,
    expected_gds_sha256: str | None = None,
    require_gds_binding: bool = False,
    results_md_text: str | None = None,
) -> dict[str, Any]:
    """Strictly validate parsed Tiny Tapeout official precheck testcases against the shuttle profile (P0-03/P0-04).

    XML parsing belongs to `prism_runtime.tt_xml`; raw text is refused here.
    """
    if not isinstance(parsed, ParsedPrecheckXml):
        raise ValueError('expected a ParsedPrecheckXml')
    rev = resolve_precheck_revision(shuttle, tools_sha, action_sha=action_sha)
    expected_checks: tuple[str, ...] = rev['checks']
    errors: list[dict[str, str]] = []
    unverified_reasons: list[dict[str, str]] = []

    if type(exit_code) is not int or exit_code != 0:
        errors.append({'code': 'precheck_nonzero_exit', 'detail': f'official precheck exited with {exit_code!r} (expected 0)'})

    gds_binding_verified = False
    norm_input_gds: str | None = None
    norm_expected_gds: str | None = None
    if expected_gds_sha256 is not None:
        norm_expected_gds = hex_digest(expected_gds_sha256, 'expected_gds_sha256')
    if input_gds_sha256 is not None:
        norm_input_gds = hex_digest(input_gds_sha256, 'input_gds_sha256')

    if norm_expected_gds is not None or require_gds_binding:
        if norm_input_gds is None:
            unverified_reasons.append({
                'code': 'missing_precheck_gds_sha256',
                'detail': 'independent precheck input GDS SHA-256 is missing; cannot verify XML matches submission GDS',
            })
        elif norm_expected_gds is None:
            unverified_reasons.append({
                'code': 'missing_expected_gds_sha256',
                'detail': 'expected submission GDS SHA-256 is missing',
            })
        elif norm_input_gds != norm_expected_gds:
            errors.append({
                'code': 'precheck_gds_sha_mismatch',
                'detail': 'precheck input GDS SHA-256 differs from verified submission GDS SHA-256 (stale or mismatched XML)',
            })
        else:
            gds_binding_verified = True

    def _result(
        *,
        checks_found: list[str],
        missing: list[str] = [],
        unexpected: list[str] = [],
        failed_checks: list[str] = [],
        errored_checks: list[str] = [],
        skipped_checks: list[str] = [],
        xml_sha: str | None = None,
    ) -> dict[str, Any]:
        all_issues = [*errors, *unverified_reasons]
        if errors:
            status = 'FAIL'
        elif unverified_reasons:
            status = 'UNVERIFIED'
        else:
            status = 'PASS'
        return {
            'schema': 'prism.tt-precheck-verification/v1',
            'status': status,
            'ok': status == 'PASS',
            'shuttle': shuttle,
            'tools_sha': rev['tools_sha'],
            'action_sha': rev['action_sha'],
            'precheck_label': rev['label'],
            'exit_code': exit_code if type(exit_code) is int else -1,
            'gds_binding_verified': gds_binding_verified,
            **({'input_gds_sha256': norm_input_gds} if norm_input_gds else {}),
            **({'expected_gds_sha256': norm_expected_gds} if norm_expected_gds else {}),
            'expected_count': len(expected_checks),
            'found_count': len(checks_found),
            'checks_found': checks_found,
            'missing': list(missing),
            'unexpected': list(unexpected),
            'failed_checks': list(failed_checks),
            'errored_checks': list(errored_checks),
            'skipped_checks': list(skipped_checks),
            **({'xml_sha256': xml_sha} if xml_sha else {}),
            'errors': all_issues,
            'precheck_sufficient_for_tapeout': False,
            'independent_signoff_required': list(INDEPENDENT_SIGNOFF_REQUIRED),
        }

    if parsed.parse_error_code is not None:
        errors.append({'code': parsed.parse_error_code, 'detail': str(parsed.parse_error_detail)})
        return _result(checks_found=[])

    errors.extend(item.as_dict() for item in parsed.suite_errors)
    if not parsed.testcases:
        errors.append({'code': 'empty_testcases', 'detail': 'results.xml contains zero <testcase> entries'})

    names: list[str] = []
    seen_names: set[str] = set()
    failed_checks: list[str] = []
    errored_checks: list[str] = []
    skipped_checks: list[str] = []

    for tc in parsed.testcases:
        cname = tc.name
        if not cname:
            errors.append({'code': 'unnamed_testcase', 'detail': 'testcase missing name attribute'})
            continue
        if cname in seen_names:
            errors.append({'code': 'duplicate_check', 'detail': f'duplicate precheck testcase: {cname}'})
        seen_names.add(cname)
        names.append(cname)
        if tc.failed:
            failed_checks.append(cname)
        if tc.errored:
            errored_checks.append(cname)
        if tc.skipped:
            skipped_checks.append(cname)

    if failed_checks:
        errors.append({'code': 'precheck_failure', 'detail': f'precheck failures: {failed_checks}'})
    if errored_checks:
        errors.append({'code': 'precheck_error', 'detail': f'precheck errors: {errored_checks}'})
    if skipped_checks:
        errors.append({'code': 'precheck_skipped', 'detail': f'skipped precheck items are forbidden: {skipped_checks}'})

    missing = [c for c in expected_checks if c not in seen_names]
    unexpected = [c for c in names if c not in set(expected_checks)]
    if missing:
        errors.append({'code': 'missing_precheck_items', 'detail': f'missing required checks for {rev["label"]}: {missing}'})
    if unexpected:
        errors.append({'code': 'unexpected_precheck_items', 'detail': f'unexpected checks for {rev["label"]}: {unexpected}'})
    if not missing and not unexpected and not any(e['code'] == 'duplicate_check' for e in errors) and tuple(names) != expected_checks:
        errors.append({
            'code': 'precheck_order_mismatch',
            'detail': f'precheck check order differs from pinned {rev["label"]} sequence',
        })

    if results_md_text is not None and not results_md_text.strip():
        errors.append({'code': 'empty_results_md', 'detail': 'precheck reports/results.md is empty'})

    return _result(
        checks_found=names,
        missing=missing,
        unexpected=unexpected,
        failed_checks=failed_checks,
        errored_checks=errored_checks,
        skipped_checks=skipped_checks,
        xml_sha=parsed.xml_sha256,
    )


def build_tt_evidence_bundle(
    *,
    shuttle: str,
    flow: str,
    state: str,
    top_module: str,
    design_sha: str,
    submission_sha: str,
    tools_sha: str,
    action_sha: str | None = None,
    def_sha256: str | None = None,
    run_id: int | None = None,
    run_attempt: int | None = None,
    artifact_id: int | None = None,
    artifact_sha256: str | None = None,
    mask_hashes: dict[str, str] | None = None,
    official_precheck: dict[str, Any] | None = None,
    prism_extra_checks: dict[str, Any] | None = None,
    shuttle_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble canonical Tiny Tapeout traceability bundle separating official precheck and PRISM extras."""
    if state not in ARTIFACT_STATES:
        raise ValueError(f'invalid artifact state {state!r}; expected one of {sorted(ARTIFACT_STATES)}')
    if state == 'official_actions_artifact' and (artifact_id is None or not artifact_sha256 or run_id is None):
        raise ValueError(
            'state=official_actions_artifact requires verified GitHub Actions run_id, artifact_id, and artifact_sha256'
        )
    prof = get_shuttle_profile(shuttle, flow=flow)
    rev = resolve_precheck_revision(shuttle, tools_sha, action_sha=action_sha)

    d_sha = commit_sha(design_sha)
    s_sha = commit_sha(submission_sha)
    actions_verified = bool(
        state in ('official_actions_artifact', 'shuttle_recorded')
        and run_id is not None
        and artifact_id is not None
        and bool(artifact_sha256)
    )

    norm_masks = {k: hex_digest(v, f'mask.{k}') for k, v in sorted((mask_hashes or {}).items())}
    bundle: dict[str, Any] = {
        'schema': 'prism.tt-chip-evidence/v1',
        'state': state,
        'official_actions_verified': actions_verified,
        'shuttle': shuttle,
        'pdk': prof['pdk'],
        'pdk_sha': prof['pdk_sha'],
        'flow': flow,
        'top_module': top_module,
        'design_sha': d_sha,
        'submission_sha': s_sha,
        'action_sha': rev['action_sha'],
        'tools_sha': rev['tools_sha'],
        'template_sha': prof['templates'][flow]['pinned_sha'],
        **({'def_sha256': hex_digest(def_sha256, 'def_sha256')} if def_sha256 else {}),
        **({'run_id': positive_id(run_id)} if run_id is not None else {}),
        **({'run_attempt': positive_id(run_attempt)} if run_attempt is not None else {}),
        **({'artifact_id': positive_id(artifact_id)} if artifact_id is not None else {}),
        **({'artifact_sha256': hex_digest(artifact_sha256, 'artifact_sha256')} if artifact_sha256 else {}),
        'mask_hashes': norm_masks,
        'official_precheck': official_precheck,
        'prism_extra_checks': prism_extra_checks or {'status': 'not_run'},
        'shuttle_record': shuttle_record,
        'precheck_sufficient_for_tapeout': False,
        'independent_signoff_required': list(INDEPENDENT_SIGNOFF_REQUIRED),
        'can_promote': False,
        'can_tapeout': False,
    }
    bundle['evidence_sha256'] = digest(bundle)
    return bundle
