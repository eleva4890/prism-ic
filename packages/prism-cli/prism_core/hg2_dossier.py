"""General-purpose 3-layer HG2 kernel (Layer 0 Fact -> Layer 1 Reviewer Audit -> Layer 2 Human Decision).

Pure validation and decision logic only. Never stores approval state inside the chip repository
and delegates final effect evaluation to the Lean-verified `prism_core.decision.effect` kernel.
"""
import re
from typing import Any

from . import assurance, assumptions as assumptions_mod, compute_budget, decision
from .analysis import text, vendor
from .canonical import digest, fields, hex_digest
from .chip_dag import evaluate_dag_check_nodes
from .work_contract import binding_failures, resolve_top_integration_node

_FAIL_TEXT_RE = re.compile(r'\b(?:FAIL|FAILED|UNVERIFIED|PENDING|STALE|MISSING|ERROR|SKIPPED)\b', re.IGNORECASE)

MANIFEST_SCHEMA = 'prism.hg2-manifest/v1'
AUDIT_SCHEMA = 'prism.hg2-reviewer-audit/v1'
APPROVAL_AUTHORITY = 'external_hg2_webauthn_ledger'

VERDICTS = ('PASS_TO_HUMAN', 'ESCALATE_WITH_WAIVERS', 'BLOCK')
SEVERITIES = ('P0', 'P1', 'P2', 'P3')
FINDING_BASES = ('counterexample', 'insufficient_evidence')
WAIVER_ASSESSMENTS = ('ACCEPTABLE', 'ACCEPTABLE_WITH_CAUTION', 'REJECT_RECOMMENDED')
INTEGRITY_KEYS = ('hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff')
REPAIRABLE_HG2_ERROR_CODES = frozenset({
    'enum_mismatch',
    'const_mismatch',
    'any_of_mismatch',
    'type_error',
    'min_length',
    'max_length',
    'pattern_mismatch',
    'missing_required',
    'unexpected_property',
    'duplicate_item',
    'max_items',
    'min_items',
    'invalid_hg2_audit',
})
_PLACEHOLDER_RE = re.compile(
    r'^(?:placeholder|tbd|todo|n/?a|none|unused|fill[ _-]*in|dummy|\.+|-+)$',
    re.IGNORECASE,
)
RECOMMENDATIONS = (
    'APPROVE_TAPEOUT',
    'APPROVE_WITH_WAIVER',
    'ITERATE',
    'SCRAP_AND_REBUILD',
    'ECO_ROLLBACK_TO_HG1',
)
HUMAN_TO_LEAN_CHOICE = {
    'APPROVE_TAPEOUT': 'Ship',
    'SCRAP_AND_REBUILD': 'NextEpoch',
    'ECO_ROLLBACK_TO_HG1': 'EarlyPivot',
    'REJECT_TO_ITERATE': 'Reject',
    'ABORT_PROJECT': 'Hold',
}

_CANDIDATE_ID = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')


def _nonneg_int(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f'expected nonnegative int for {label}')
    return value


def _pos_int(value, label):
    if type(value) is not int or value <= 0:
        raise ValueError(f'expected positive int for {label}')
    return value


def _check_id(value, label):
    if not isinstance(value, str) or not _CANDIDATE_ID.fullmatch(value):
        raise ValueError(f'invalid identifier for {label}')
    return value


def stage_status(value):
    """Classify a Layer-0 node stage label into 'PASS', 'FAIL', or 'PENDING'."""
    s = str(value or '').strip().upper()
    if not s:
        return 'PENDING'
    if s.startswith(('FAIL', 'BLOCK', 'ERROR')) or 'FAILED' in s or 'VIOLATION' in s:
        return 'FAIL'
    if s in ('N/A', 'NA', '0') or s.startswith(('PASS', 'CLEAN', 'MATCH', 'OK', 'WAIVED')):
        return 'PASS'
    return 'PENDING'


def evaluate_compute_budget_compliance(budget_accounting):
    """Enforce frozen compute budget hard caps deterministically via prism_core.compute_budget (P1-05)."""
    return compute_budget.evaluate_compute_budget_compliance(budget_accounting)


def validate_layer0(layer0):
    """Verify Layer-0 deterministic CI facts and recompute fail-closed all_can_tapeout."""
    allowed_top = {
        'project',
        'parent_hg1',
        'candidate_id',
        'worktree_ref',
        'fallback_archive_refs',
        'tapeout_artifacts',
        'all_can_tapeout',
        'hg1_freeze_intact',
        'official_ci_run_id',
        'nodes',
        'must_checks',
        'budget_accounting',
        'visuals',
        'hard_blockers',
    }
    for opt_key in (
        'missing_artifacts',
        'review_evidence',
        'artifact_manifest_sha256',
        'integration_policy',
        'diagnostic_reused_receipts',
        'stage_waiver_ids',
        'oracle_amendments',
    ):
        if isinstance(layer0, dict) and opt_key in layer0:
            allowed_top.add(opt_key)
    fields(layer0, allowed_top, 'hg2 layer0')
    if 'review_evidence' in layer0:
        from .review_plots import verify_evidence
        verify_evidence(layer0)
    text(layer0['project'], 'layer0.project')
    _check_id(layer0['candidate_id'], 'layer0.candidate_id')
    text(layer0['worktree_ref'], 'layer0.worktree_ref')
    text(layer0['official_ci_run_id'], 'layer0.official_ci_run_id')

    parent = layer0['parent_hg1']
    fields(parent, {'epoch', 'manifest_sha256', 'plan_sha256'}, 'layer0.parent_hg1')
    _pos_int(parent['epoch'], 'parent_hg1.epoch')
    hex_digest(parent['manifest_sha256'], 'parent_hg1.manifest_sha256')
    hex_digest(parent['plan_sha256'], 'parent_hg1.plan_sha256')

    fallbacks = layer0['fallback_archive_refs']
    if not isinstance(fallbacks, list) or not all(isinstance(x, str) and text(x, 'fallback') == x for x in fallbacks):
        raise ValueError('invalid fallback_archive_refs')

    arts = layer0['tapeout_artifacts']
    fields(arts, {'final_gds_sha256', 'extracted_netlist_sha256', 'ci_signoff_sha256'}, 'layer0.tapeout_artifacts')
    artifacts_complete = True
    for key, val in arts.items():
        if val == 'MISSING' and key in ('final_gds_sha256', 'extracted_netlist_sha256'):
            artifacts_complete = False
        else:
            hex_digest(val, f'tapeout_artifacts.{key}')
    if 'artifact_manifest_sha256' in layer0 and layer0['artifact_manifest_sha256'] is not None:
        hex_digest(layer0['artifact_manifest_sha256'], 'layer0.artifact_manifest_sha256')
    if 'missing_artifacts' in layer0:
        ma = layer0['missing_artifacts']
        if not isinstance(ma, list) or not all(isinstance(x, str) and text(x, 'missing_artifact') == x for x in ma):
            raise ValueError('invalid layer0.missing_artifacts')
        if ma:
            artifacts_complete = False
    if 'diagnostic_reused_receipts' in layer0:
        drr = layer0['diagnostic_reused_receipts']
        if not isinstance(drr, list) or not drr or not all(isinstance(x, str) and text(x, 'diagnostic_reused_receipt') == x for x in drr):
            raise ValueError('invalid layer0.diagnostic_reused_receipts')

    stage_waiver_ids = layer0.get('stage_waiver_ids')
    if stage_waiver_ids is not None:
        if not isinstance(stage_waiver_ids, list) or not all(
            isinstance(x, str) and text(x, 'stage_waiver_id') == x for x in stage_waiver_ids
        ):
            raise ValueError('invalid layer0.stage_waiver_ids')
    stage_waiver_set = set(stage_waiver_ids or ())
    if 'oracle_amendments' in layer0:
        if not isinstance(layer0['oracle_amendments'], list):
            raise ValueError('invalid layer0.oracle_amendments')

    nodes = layer0['nodes']
    if not isinstance(nodes, list) or not nodes:
        raise ValueError('layer0.nodes must be a non-empty list')
    seen_nodes = set()
    for row in nodes:
        allowed_node = {'id', 'node_type', 'formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim', 'can_tapeout'}
        for opt_n in ('domain', 'covered_works', 'check_bindings', 'execution_outcomes'):
            if isinstance(row, dict) and opt_n in row:
                allowed_node.add(opt_n)
        fields(row, allowed_node, 'layer0.node')
        if 'execution_outcomes' in row:
            eo = row['execution_outcomes']
            allowed_eo = {'oracle_status', 'checks'}
            if isinstance(eo, dict) and 'reason_codes' in eo:
                allowed_eo.add('reason_codes')
            fields(eo, allowed_eo, 'layer0.node.execution_outcomes')
            if eo['oracle_status'] not in ('completed', 'infra_error', 'unmeasured', 'incomplete_measurement', 'budget_stopped'):
                raise ValueError('invalid layer0.node.execution_outcomes.oracle_status')
            if not isinstance(eo['checks'], dict) or any(
                not isinstance(ck, str) or cv not in ('pass', 'design_fail', 'infra_error', 'unmeasured')
                for ck, cv in eo['checks'].items()
            ):
                raise ValueError('invalid layer0.node.execution_outcomes.checks')
            if 'reason_codes' in eo and (
                not isinstance(eo['reason_codes'], list)
                or any(not isinstance(x, str) or not x for x in eo['reason_codes'])
            ):
                raise ValueError('invalid layer0.node.execution_outcomes.reason_codes')
        nid = _check_id(row['id'], 'layer0.node.id')
        if nid in seen_nodes:
            raise ValueError(f'duplicate node in layer0: {nid}')
        seen_nodes.add(nid)
        for key in ('node_type', 'formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim'):
            text(row[key], f'layer0.node.{key}')
        if type(row['can_tapeout']) is not bool:
            raise ValueError('layer0.node.can_tapeout must be bool')
        binding_errors = binding_failures(row.get('check_bindings', []))
        if row['can_tapeout'] and binding_errors:
            raise ValueError(f'layer0.node {nid} has inconsistent evidence: {binding_errors}')
        if row['can_tapeout']:
            bad = [
                f'{k}={row[k]}'
                for k in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim')
                if stage_status(row[k]) != 'PASS'
            ]
            # RB1-01: A WAIVED stage requires HG1 Freeze + explicit stage_waiver_ids entry
            # so it is always surfaced to Layer-2 human waiver acceptance.
            for k in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim'):
                if str(row[k]).strip().upper().startswith('WAIVED'):
                    expected_wid = f'WAIVER-STAGE-{nid}-{k}'
                    if not layer0.get('hg1_freeze_intact') or expected_wid not in stage_waiver_set:
                        bad.append(f'{k}=UNTRACKED_WAIVER({expected_wid})')
            if bad:
                raise ValueError(
                    f'layer0.node {nid} cannot claim can_tapeout=True with incomplete/failed stages: {", ".join(bad)}'
                )

    checks = layer0['must_checks']
    if not isinstance(checks, list) or not checks:
        raise ValueError('layer0.must_checks must be a non-empty list')
    for row in checks:
        fields(
            row,
            {'contract_id', 'metric', 'must_limit', 'worst_measured', 'worst_corner', 'margin', 'passed', 'ci_ref'},
            'layer0.must_check',
        )
        for key in ('contract_id', 'metric', 'must_limit', 'worst_measured', 'worst_corner', 'margin', 'ci_ref'):
            text(row[key], f'layer0.must_check.{key}')
        if type(row['passed']) is not bool:
            raise ValueError('layer0.must_check.passed must be bool')
        # RC-02: Reject contradictory self-reported passed=True when measurement or margin declares Fail/Missing/Unverified.
        if row['passed'] and (
            _FAIL_TEXT_RE.search(row['worst_measured']) or _FAIL_TEXT_RE.search(row['margin'])
        ):
            raise ValueError(
                f'layer0.must_check {row["contract_id"]}.{row["metric"]} claims passed=True '
                f'with failing/unverified measurement or margin '
                f'(worst_measured={row["worst_measured"]!r}, margin={row["margin"]!r})'
            )

    budget = layer0['budget_accounting']
    allowed_bud = {'attempts_used', 'max_attempts'}
    for opt_b in ('usage_verified',):
        if isinstance(budget, dict) and opt_b in budget:
            allowed_bud.add(opt_b)
    fields(budget, allowed_bud, 'layer0.budget_accounting')
    budget_violations = evaluate_compute_budget_compliance(budget)

    visuals = layer0['visuals']
    if not isinstance(visuals, list) or not all(isinstance(v, str) and text(v, 'visual') == v for v in visuals):
        raise ValueError('invalid layer0.visuals')

    blockers = layer0['hard_blockers']
    if not isinstance(blockers, list) or not all(isinstance(b, str) and text(b, 'blocker') == b for b in blockers):
        raise ValueError('invalid layer0.hard_blockers')

    if type(layer0['all_can_tapeout']) is not bool or type(layer0['hg1_freeze_intact']) is not bool:
        raise ValueError('all_can_tapeout and hg1_freeze_intact must be bool')

    computed = (
        layer0['hg1_freeze_intact']
        and artifacts_complete
        and not budget_violations
        and not blockers
        and all(n['can_tapeout'] for n in nodes)
        and all(c['passed'] for c in checks)
    )
    if layer0['all_can_tapeout'] != computed:
        raise ValueError('layer0.all_can_tapeout disagrees with node/must/artifact/budget/blocker facts')
    return computed


def unsupported_integrity_objection(audit):
    """Require explicit evidence links for every False integrity check; allow valid links on True checks."""
    checks = audit['integrity_checks']
    required = {key for key, value in checks.items() if value is False}
    links = audit.get('integrity_finding_ids', {})
    if not isinstance(links, dict) or not (set(links) <= set(checks)) or not (required <= set(links)):
        return True
    known = {item['id'] for item in audit['findings'] if str(item.get('evidence_ref') or '').strip()}
    for key, ids in links.items():
        if not isinstance(ids, list) or len(ids) > 32:
            return True
        if any(not isinstance(fid, str) or fid not in known for fid in ids):
            return True
        if len(set(ids)) != len(ids):
            return True
        if key in required and not ids:
            return True
    return False


def _valid_non_placeholder_str(value: Any, max_len: int) -> bool:
    if not isinstance(value, str) or len(value) > max_len:
        return False
    stripped = value.strip()
    return bool(stripped) and not bool(_PLACEHOLDER_RE.fullmatch(stripped))


_HG2_KNOWN_SCHEMA_PATH_RE = re.compile(
    r'^\$(?:'
    r'\.(?:schema|candidate_id|reviewer_model|verdict|recommendation|rationale)'
    r'|\.integrity_checks(?:\.(?:hg1_oracle_intact|test_conditions_valid|physical_sanity_ok|no_margin_cliff))?'
    r'|\.integrity_finding_ids(?:\.(?:hg1_oracle_intact|test_conditions_valid|physical_sanity_ok|no_margin_cliff)(?:\[\d+\])?)?'
    r'|\.findings(?:\[\d+\](?:\.(?:id|severity|basis|node|category|evidence_ref|summary|waiver_id))?)?'
    r'|\.waivers(?:\[\d+\](?:\.(?:id|source|rule|impact|reviewer_assessment))?)?'
    r')?$'
)


def _project_trusted_hg2_path(raw_path: str) -> str:
    """Project any path string strictly onto the longest known HG2 schema path prefix."""
    if _HG2_KNOWN_SCHEMA_PATH_RE.fullmatch(raw_path):
        return raw_path
    cut_positions = sorted({i for i, ch in enumerate(raw_path) if ch in '.['}, reverse=True)
    for pos in cut_positions:
        prefix = raw_path[:pos]
        if _HG2_KNOWN_SCHEMA_PATH_RE.fullmatch(prefix):
            return prefix
    return '$'


def normalize_hg2_validation_errors(errors: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Produce deterministic, idempotent, prompt-safe validation errors without echoing untrusted keys/prose."""
    out: list[dict[str, str]] = []
    for err in errors:
        raw_path = str(err.get('path', '$')) if isinstance(err, dict) else '$'
        code = str(err.get('code', 'invalid_hg2_audit')) if isinstance(err, dict) else 'invalid_hg2_audit'
        raw_msg = err.get('message', '') if isinstance(err, dict) else str(err)
        if code == 'unexpected_property':
            candidate_parent = str(err['parent_path']) if isinstance(err, dict) and 'parent_path' in err else raw_path
            safe_path = _project_trusted_hg2_path(candidate_parent)
            msg = 'unexpected property not allowed by schema'
        else:
            safe_path = raw_path if _HG2_KNOWN_SCHEMA_PATH_RE.fullmatch(raw_path) else _project_trusted_hg2_path(raw_path)
            msg = ' '.join(str(raw_msg).splitlines()).strip()
        out.append({'path': safe_path, 'code': code, 'message': msg})
    return out


def format_hg2_validation_errors(errors: list[dict[str, Any]]) -> list[str]:
    """Deterministic single-line diagnostic strings shared by Pi and Gatekeeper."""
    return [f'{e["path"]} [{e["code"]}]: {e["message"]}' for e in normalize_hg2_validation_errors(errors)]


def build_hg2_repair_banner(attempt_num: int, max_repairs: int, errors: list[dict[str, Any]]) -> str:
    """Trusted instruction banner embedding ONLY schema path and code tokens (never free-form prose)."""
    norm = normalize_hg2_validation_errors(errors)
    return '\n'.join([
        f'SCHEMA REPAIR REQUIRED (attempt {attempt_num}/{max_repairs}):',
        'Fix ONLY the schema/reference errors below. NEVER change verdict, recommendation, rationale, integrity_checks booleans, waivers, valid evidence_ref, valid integrity_finding_ids, or finding id/severity/basis/node/category/summary.',
        'For unwaived findings set waiver_id to null (never "X" or "KEEP"). Every false integrity check needs >= 1 valid finding ID in integrity_finding_ids.',
        *(f'- {e["path"]} [{e["code"]}]' for e in norm[:8]),
    ])


def is_hg2_audit_core_lockable(
    audit: Any,
    *,
    layer0_ok: bool = True,
    expected_candidate_id: str | None = None,
    expected_reviewer: str | None = None,
) -> tuple[bool, str]:
    """Return (True, '') iff audit has a complete lockable target, ruling, waivers, and findings core."""
    if not isinstance(audit, dict):
        return False, 'audit response is not a JSON object'
    if audit.get('schema') != AUDIT_SCHEMA:
        return False, 'missing or unsupported schema'
    cid = audit.get('candidate_id')
    if not isinstance(cid, str) or not _CANDIDATE_ID.fullmatch(cid) or (
        expected_candidate_id is not None and cid != expected_candidate_id
    ):
        return False, 'missing, invalid, or mismatched candidate_id'
    rmod = audit.get('reviewer_model')
    if not _valid_non_placeholder_str(rmod, 120) or (
        expected_reviewer is not None and rmod != expected_reviewer
    ):
        return False, 'missing, invalid, or mismatched reviewer_model'
    verdict = audit.get('verdict')
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        return False, 'missing or invalid verdict'
    rec = audit.get('recommendation')
    if not isinstance(rec, str) or rec not in RECOMMENDATIONS:
        return False, 'missing or invalid recommendation'
    if not _valid_non_placeholder_str(audit.get('rationale'), 300):
        return False, 'missing, overlong, or placeholder rationale'
    ic = audit.get('integrity_checks')
    if (
        not isinstance(ic, dict)
        or set(ic.keys()) != set(INTEGRITY_KEYS)
        or any(type(ic[k]) is not bool for k in INTEGRITY_KEYS)
    ):
        return False, 'missing or invalid integrity_checks booleans'
    waivers = audit.get('waivers')
    if not isinstance(waivers, list) or len(waivers) > 16:
        return False, 'missing or invalid waivers array'
    seen_wids: set[str] = set()
    for idx, w in enumerate(waivers):
        if not isinstance(w, dict):
            return False, f'waivers[{idx}] is not a JSON object'
        wid = w.get('id')
        if not isinstance(wid, str) or not _CANDIDATE_ID.fullmatch(wid) or wid in seen_wids:
            return False, f'waivers[{idx}].id is missing, invalid, or duplicate'
        seen_wids.add(wid)
        if not _valid_non_placeholder_str(w.get('source'), 64):
            return False, f'waivers[{idx}].source is missing or placeholder'
        if not _valid_non_placeholder_str(w.get('rule'), 240):
            return False, f'waivers[{idx}].rule is missing or placeholder'
        if not _valid_non_placeholder_str(w.get('impact'), 240):
            return False, f'waivers[{idx}].impact is missing or placeholder'
        wa = w.get('reviewer_assessment')
        if not isinstance(wa, str) or wa not in WAIVER_ASSESSMENTS:
            return False, f'waivers[{idx}].reviewer_assessment is missing or invalid'
    findings = audit.get('findings')
    if not isinstance(findings, list) or len(findings) > 32:
        return False, 'missing or invalid findings array'
    seen_fids: set[str] = set()
    for idx, f_row in enumerate(findings):
        if not isinstance(f_row, dict):
            return False, f'findings[{idx}] is not a JSON object'
        fid = f_row.get('id')
        if not isinstance(fid, str) or not _CANDIDATE_ID.fullmatch(fid) or fid in seen_fids:
            return False, f'findings[{idx}].id is missing, invalid, or duplicate'
        seen_fids.add(fid)
        sev = f_row.get('severity')
        if not isinstance(sev, str) or sev not in SEVERITIES:
            return False, f'findings[{idx}].severity is missing or invalid'
        basis = f_row.get('basis')
        if not isinstance(basis, str) or basis not in FINDING_BASES:
            return False, f'findings[{idx}].basis is missing or invalid'
        if not _valid_non_placeholder_str(f_row.get('node'), 64):
            return False, f'findings[{idx}].node is missing or placeholder'
        if not _valid_non_placeholder_str(f_row.get('category'), 64):
            return False, f'findings[{idx}].category is missing or placeholder'
        if not _valid_non_placeholder_str(f_row.get('summary'), 240):
            return False, f'findings[{idx}].summary is missing or placeholder'
        if not _valid_non_placeholder_str(f_row.get('evidence_ref'), 120):
            return False, f'findings[{idx}].evidence_ref is missing, overlong, or placeholder'
    if layer0_ok and verdict == 'BLOCK' and len(findings) == 0:
        return False, 'verdict=BLOCK with zero findings on passing Layer-0 is an empty audit failure'
    return True, ''


def validate_reviewer_audit(audit, models, layer0):
    """Verify Layer-1 independent cross-vendor Reviewer audit and enforce asymmetric Veto rules."""
    return validate_audit_body(audit, assurance.independent_reviewer(models), layer0)


def validate_audit_body(audit, expected_reviewer, layer0):
    """Shared semantics for the pinned Pi request, schema diagnostics and final audit."""
    fields(
        audit,
        {
            'schema',
            'candidate_id',
            'reviewer_model',
            'verdict',
            'integrity_checks',
            *({'integrity_finding_ids'} if 'integrity_finding_ids' in audit else set()),
            'findings',
            'waivers',
            'recommendation',
            'rationale',
        },
        'hg2 reviewer audit',
    )
    if audit['schema'] != AUDIT_SCHEMA:
        raise ValueError('unsupported HG2 reviewer audit schema')
    if audit['candidate_id'] != layer0['candidate_id']:
        raise ValueError('reviewer audit candidate_id mismatch')
    if audit['reviewer_model'] != expected_reviewer:
        raise ValueError('reviewer_model must match independent cross-vendor reviewer')
    if audit['verdict'] not in VERDICTS:
        raise ValueError('invalid reviewer verdict')
    if audit['recommendation'] not in RECOMMENDATIONS:
        raise ValueError('invalid reviewer recommendation')
    text(audit['rationale'], 'audit.rationale')
    if _PLACEHOLDER_RE.fullmatch(audit['rationale'].strip()):
        raise ValueError('reviewer audit failure: placeholder rationale is not a valid HG2 audit ruling')

    integrity = audit['integrity_checks']
    fields(integrity, {'hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'},
           'audit.integrity_checks')
    for key, val in integrity.items():
        if type(val) is not bool:
            raise ValueError(f'integrity_checks.{key} must be bool')

    waivers = audit['waivers']
    if not isinstance(waivers, list):
        raise ValueError('audit.waivers must be a list')
    waiver_ids = set()
    for row in waivers:
        fields(row, {'id', 'source', 'rule', 'impact', 'reviewer_assessment'}, 'audit.waiver')
        wid = _check_id(row['id'], 'audit.waiver.id')
        if wid in waiver_ids:
            raise ValueError(f'duplicate waiver id: {wid}')
        waiver_ids.add(wid)
        for key in ('source', 'rule', 'impact'):
            text(row[key], f'audit.waiver.{key}')
        if (
            _PLACEHOLDER_RE.fullmatch(row['source'].strip())
            or _PLACEHOLDER_RE.fullmatch(row['rule'].strip())
            or _PLACEHOLDER_RE.fullmatch(row['impact'].strip())
        ):
            raise ValueError(f'reviewer audit failure: placeholder text in waiver {wid}')
        if row['reviewer_assessment'] not in WAIVER_ASSESSMENTS:
            raise ValueError(f'invalid reviewer_assessment for {wid}')

    findings = audit['findings']
    if not isinstance(findings, list):
        raise ValueError('audit.findings must be a list')
    finding_ids = set()
    p0_ids, p1_ids, uncovered = [], [], []
    for row in findings:
        fields(
            row,
            {'id', 'severity', 'basis', 'node', 'category', 'evidence_ref', 'summary', 'waiver_id'},
            'audit.finding',
        )
        fid = _check_id(row['id'], 'audit.finding.id')
        if fid in finding_ids:
            raise ValueError(f'duplicate finding id: {fid}')
        finding_ids.add(fid)
        if row['severity'] not in SEVERITIES:
            raise ValueError(f'invalid severity for {fid}')
        if row['basis'] not in FINDING_BASES:
            raise ValueError(f'invalid basis for {fid}: expected one of {FINDING_BASES}')
        for key in ('node', 'category', 'evidence_ref', 'summary'):
            text(row[key], f'audit.finding.{key}')
            if _PLACEHOLDER_RE.fullmatch(row[key].strip()):
                raise ValueError(f'reviewer audit failure: placeholder text in finding {fid}.{key}')
        wid = row['waiver_id']
        if wid is not None and wid not in waiver_ids:
            raise ValueError(
                f'finding {fid} references unknown waiver_id '
                '(use null when unwaived, or an exact id declared in waivers)'
            )
        if row['severity'] == 'P0':
            p0_ids.append(fid)
        elif row['severity'] == 'P1':
            if wid is None:
                if audit['verdict'] != 'BLOCK':
                    raise ValueError(f'P1 finding {fid} must reference a waiver_id')
                uncovered.append(fid)
            p1_ids.append(fid)

    layer0_ok = layer0['all_can_tapeout']
    if layer0_ok and audit['verdict'] == 'BLOCK' and not findings:
        raise ValueError(
            'reviewer audit failure: verdict=BLOCK with zero findings on passing Layer-0 is an empty audit failure, '
            'not a valid BLOCK'
        )
    if layer0_ok and unsupported_integrity_objection(audit):
        raise ValueError('negative integrity checks require explicit integrity_finding_ids with evidence_ref')
    verdict = audit['verdict']
    if (p0_ids or not layer0_ok) and verdict != 'BLOCK':
        raise ValueError('P0 findings or Layer-0 hard failures require verdict=BLOCK')
    if not p0_ids and layer0_ok and (p1_ids or waivers) and verdict == 'PASS_TO_HUMAN':
        raise ValueError('P1 findings or waivers cannot use PASS_TO_HUMAN; use ESCALATE_WITH_WAIVERS or BLOCK')
    if verdict == 'PASS_TO_HUMAN' and (p0_ids or p1_ids or waivers or not layer0_ok):
        raise ValueError('PASS_TO_HUMAN requires zero P0/P1 findings, zero waivers, and Layer-0 PASS')

    return {
        'p0_ids': p0_ids,
        'p1_ids': p1_ids,
        'unwaived_p1_ids': uncovered,
        'waiver_ids': sorted(waiver_ids),
        'audit_sha256': digest(audit),
    }


def _assert_pair_repair_invariance(prev: dict[str, Any], nxt: dict[str, Any]) -> None:
    """Enforce that nxt preserves every locked target, ruling, waiver, finding, and valid link from prev."""
    if nxt.get('schema') != prev['schema']:
        raise ValueError('DecisionChanged: HG2 audit schema changed during structural repair')
    if nxt.get('candidate_id') != prev['candidate_id']:
        raise ValueError('DecisionChanged: HG2 audit candidate_id changed during structural repair')
    if nxt.get('reviewer_model') != prev['reviewer_model']:
        raise ValueError('DecisionChanged: HG2 audit reviewer_model changed during structural repair')
    prev_verdict = prev['verdict']
    if nxt.get('verdict') != prev_verdict:
        raise ValueError('DecisionChanged: HG2 audit verdict changed during structural repair')
    if nxt.get('recommendation') != prev['recommendation']:
        raise ValueError('DecisionChanged: HG2 audit recommendation changed during structural repair')
    if nxt.get('rationale') != prev['rationale']:
        raise ValueError('DecisionChanged: HG2 audit rationale changed during structural repair')
    prev_ic = prev['integrity_checks']
    nxt_ic = nxt.get('integrity_checks')
    if not isinstance(nxt_ic, dict):
        raise ValueError('DecisionChanged: integrity_checks missing during structural repair')
    for k in INTEGRITY_KEYS:
        if nxt_ic.get(k) is not prev_ic[k]:
            raise ValueError(f'DecisionChanged: integrity_checks.{k} changed during structural repair')
    prev_waivers = prev['waivers']
    nxt_waivers = nxt.get('waivers')
    if not isinstance(nxt_waivers, list) or len(prev_waivers) != len(nxt_waivers):
        raise ValueError('DecisionChanged: waivers count changed during structural repair')
    prev_waiver_ids: set[str] = set()
    for pw, fw in zip(prev_waivers, nxt_waivers):
        if not isinstance(fw, dict):
            raise ValueError('DecisionChanged: waiver entry invalid during structural repair')
        prev_waiver_ids.add(pw['id'])
        for wk in ('id', 'source', 'rule', 'impact', 'reviewer_assessment'):
            if fw.get(wk) != pw[wk]:
                raise ValueError(f'DecisionChanged: waiver {wk} changed during structural repair')
    prev_f = prev['findings']
    nxt_f = nxt.get('findings')
    if not isinstance(nxt_f, list) or len(prev_f) != len(nxt_f):
        raise ValueError('DecisionChanged: findings count changed during structural repair')
    prev_known_fids: set[str] = set()
    for p_row, f_row in zip(prev_f, nxt_f):
        if not isinstance(f_row, dict):
            raise ValueError('DecisionChanged: finding entry invalid during structural repair')
        for core_key in ('id', 'severity', 'basis', 'node', 'category', 'evidence_ref', 'summary'):
            if f_row.get(core_key) != p_row[core_key]:
                raise ValueError(
                    f'DecisionChanged: finding {core_key} changed during structural repair'
                )
        prev_known_fids.add(p_row['id'])
        if 'waiver_id' in p_row:
            p_wid = p_row['waiver_id']
            p_sev_s = p_row['severity']
            p_wid_was_valid = (
                (isinstance(p_wid, str) and p_wid in prev_waiver_ids)
                or (p_wid is None and not (p_sev_s == 'P1' and prev_verdict != 'BLOCK'))
            )
            if p_wid_was_valid and f_row.get('waiver_id') != p_wid:
                raise ValueError('DecisionChanged: valid finding waiver_id changed during structural repair')
    prev_links = prev.get('integrity_finding_ids')
    nxt_links = nxt.get('integrity_finding_ids')
    if isinstance(prev_links, dict):
        for ikey in INTEGRITY_KEYS:
            if ikey not in prev_links:
                continue
            p_ids = prev_links[ikey]
            if not isinstance(p_ids, list) or len(p_ids) > 32:
                continue
            if any(not isinstance(x, str) or x not in prev_known_fids for x in p_ids):
                continue
            if len(set(p_ids)) != len(p_ids):
                continue
            if prev_ic[ikey] is False and not p_ids:
                continue
            if isinstance(nxt_links, dict) and ikey in nxt_links:
                if nxt_links[ikey] != p_ids:
                    raise ValueError(f'DecisionChanged: valid integrity_finding_ids.{ikey} changed during structural repair')
            elif p_ids:
                raise ValueError(f'DecisionChanged: valid integrity_finding_ids.{ikey} removed during structural repair')


def verify_hg2_audit_repair_invariance(
    raw_attempts: list[Any],
    final_audit: dict[str, Any],
    *,
    expected_reviewer: str,
    layer0: dict[str, Any],
    is_valid_attempt: Any | None = None,
) -> None:
    """Verify bounded (1..3) HG2 audit repair history never altered ruling or finding core across any transition."""
    if not isinstance(raw_attempts, list) or not (1 <= len(raw_attempts) <= 3):
        raise ValueError('HG2 audit attempts must contain 1 to 3 entries')
    if canonical_equal := (digest(raw_attempts[-1]) == digest(final_audit) if isinstance(raw_attempts[-1], dict) else False):
        del canonical_equal
    else:
        raise ValueError('final HG2 audit does not match last attempt record')
    validate_audit_body(final_audit, expected_reviewer, layer0)
    if len(raw_attempts) == 1:
        return

    for idx, prev in enumerate(raw_attempts[:-1]):
        if is_valid_attempt is not None:
            prior_valid = bool(is_valid_attempt(prev))
        else:
            prior_valid = False
            if isinstance(prev, dict):
                try:
                    validate_audit_body(prev, expected_reviewer, layer0)
                    pf_list = prev.get('findings')
                    pw_list = prev.get('waivers')
                    prior_valid = (
                        isinstance(pf_list, list) and len(pf_list) <= 32
                        and isinstance(pw_list, list) and len(pw_list) <= 16
                        and isinstance(prev.get('rationale'), str) and len(prev['rationale']) <= 300
                        and all(
                            isinstance(r, dict)
                            and r.get('basis') in FINDING_BASES
                            and len(str(r.get('id', ''))) <= 32
                            and len(str(r.get('node', ''))) <= 64
                            and len(str(r.get('category', ''))) <= 64
                            and len(str(r.get('evidence_ref', ''))) <= 120
                            and len(str(r.get('summary', ''))) <= 240
                            for r in pf_list
                        )
                        and all(
                            isinstance(w, dict)
                            and len(str(w.get('id', ''))) <= 32
                            and len(str(w.get('source', ''))) <= 64
                            and len(str(w.get('rule', ''))) <= 240
                            and len(str(w.get('impact', ''))) <= 240
                            for w in pw_list
                        )
                    )
                except (ValueError, KeyError, TypeError):
                    prior_valid = False
        if prior_valid:
            raise ValueError(f'unnecessary HG2 audit retry after valid attempt {idx + 1}')
        ok_lock, lock_reason = is_hg2_audit_core_lockable(
            prev,
            layer0_ok=bool(layer0['all_can_tapeout']),
            expected_candidate_id=layer0['candidate_id'],
            expected_reviewer=expected_reviewer,
        )
        if not ok_lock:
            raise ValueError(f'unrepairable initial HG2 audit failure ({lock_reason})')

    # Enforce pairwise invariance across ALL transitions (0->1, 0->2, 1->2), matching Pi's per-step checks.
    for i in range(len(raw_attempts)):
        for j in range(i + 1, len(raw_attempts)):
            _assert_pair_repair_invariance(raw_attempts[i], raw_attempts[j])


def build_manifest(layer0, audit, models):
    """Build Canonical JSON hg2_manifest (prism.hg2-manifest/v1) with zero in-repo approval state."""
    layer0_ok = validate_layer0(layer0)
    summary = validate_reviewer_audit(audit, models, layer0)
    excluded = sorted({v for v in (vendor(models['prism-architect']), vendor(models['prism-builder'])) if v})

    merged_waiver_ids = sorted(set(summary['waiver_ids']) | set(layer0.get('stage_waiver_ids') or ()))

    from .review_plots import pending_plots
    if not layer0_ok:
        has_hard_fail = (
            (not layer0['hg1_freeze_intact'])
            or bool(layer0['hard_blockers'])
            or any(not c['passed'] for c in layer0['must_checks'])
            or any(
                stage_status(n[k]) == 'FAIL'
                for n in layer0['nodes']
                for k in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim')
            )
        )
        escalation_state = 'BLOCKED_LAYER0' if has_hard_fail else 'BLOCKED_PENDING_CHECKS'
    elif any(r['spec']['required'] and r['status'] == 'fail'
             for r in layer0.get('review_evidence', {}).get('plots', [])):
        escalation_state = 'BLOCKED_LAYER0'
    elif pending_plots(layer0.get('review_evidence', {}).get('plots', [])):
        escalation_state = 'BLOCKED_PENDING_CHECKS'
    elif audit['verdict'] == 'BLOCK':
        escalation_state = 'BLOCKED_REVIEWER'
    elif audit['verdict'] == 'ESCALATE_WITH_WAIVERS' or merged_waiver_ids:
        escalation_state = 'READY_WITH_WAIVERS'
    else:
        escalation_state = 'READY_FOR_HUMAN'

    return {
        'schema': MANIFEST_SCHEMA,
        'gate': 'HG2',
        'project': layer0['project'],
        'parent_hg1': dict(layer0['parent_hg1']),
        'candidate_id': layer0['candidate_id'],
        'worktree_ref': layer0['worktree_ref'],
        'fallback_archive_refs': list(layer0['fallback_archive_refs']),
        'approval_authority': APPROVAL_AUTHORITY,
        'can_approve_from_file': False,
        'tapeout_artifacts': dict(layer0['tapeout_artifacts']),
        'layer0_ci': {
            'all_can_tapeout': layer0_ok,
            'hg1_freeze_intact': layer0['hg1_freeze_intact'],
            'official_ci_run_id': layer0['official_ci_run_id'],
            'hard_blockers': list(layer0['hard_blockers']),
            'nodes': [dict(n) for n in layer0['nodes']],
            'must_checks': [dict(c) for c in layer0['must_checks']],
            'budget_accounting': dict(layer0['budget_accounting']),
            'visuals': list(layer0['visuals']),
            **({'review_evidence': layer0['review_evidence']} if 'review_evidence' in layer0 else {}),
            **({'missing_artifacts': list(layer0['missing_artifacts'])} if layer0.get('missing_artifacts') else {}),
            **({'artifact_manifest_sha256': layer0['artifact_manifest_sha256']} if layer0.get('artifact_manifest_sha256') else {}),
            **({'integration_policy': dict(layer0['integration_policy'])} if 'integration_policy' in layer0 else {}),
            **({'diagnostic_reused_receipts': list(layer0['diagnostic_reused_receipts'])} if layer0.get('diagnostic_reused_receipts') else {}),
            **({'stage_waiver_ids': list(layer0['stage_waiver_ids'])} if layer0.get('stage_waiver_ids') else {}),
            **({'oracle_amendments': list(layer0['oracle_amendments'])} if layer0.get('oracle_amendments') else {}),
        },
        'layer1_reviewer': {
            'model_id': audit['reviewer_model'],
            'reviewer_vendor': vendor(audit['reviewer_model']),
            'builder_vendors_excluded': excluded,
            'verdict': audit['verdict'],
            'p0_count': len(summary['p0_ids']),
            'p1_count': len(summary['p1_ids']),
            'p0_ids': summary['p0_ids'],
            **({'unwaived_p1_ids': summary['unwaived_p1_ids']} if summary['unwaived_p1_ids'] else {}),
            'audit_sha256': summary['audit_sha256'],
        },
        'required_waiver_ids': merged_waiver_ids,
        'escalation_state': escalation_state,
    }


def mechanical_blockers(ssot):
    return [row for row in ssot['hard_blockers'] if row['node_id'] != 'RSK:l1:p0']


def bind_signoff_state(manifest, ssot):
    """Mechanical evidence precedes reviewer adjudication, including a requested P0 override."""
    if not manifest['layer0_ci']['all_can_tapeout']:
        return manifest
    if mechanical_blockers(ssot):
        return {**manifest, 'escalation_state': 'BLOCKED_LAYER0'}
    if ssot['pending_checks']:
        return {**manifest, 'escalation_state': 'BLOCKED_PENDING_CHECKS'}
    if not ssot['tapeout_allowed'] and manifest['escalation_state'] != 'BLOCKED_REVIEWER':
        return {**manifest, 'escalation_state': 'BLOCKED_LAYER0'}
    return manifest


def evaluate_human_decision(
    manifest,
    human_decision,
    *,
    accepted_waiver_ids=(),
    override_reviewer_block=False,
    override_reason='',
    pivot_counterexample=False,
    verified_hardware_signature=False,
):
    """Evaluate Layer-2 sovereign human decision via the Lean-verified HG2 decision kernel."""
    if manifest.get('schema') != MANIFEST_SCHEMA or manifest.get('approval_authority') != APPROVAL_AUTHORITY:
        raise ValueError('expected validated HG2 manifest with external hardware authority')
    if human_decision not in HUMAN_TO_LEAN_CHOICE:
        raise ValueError(f'unsupported HG2 human decision: {human_decision}')

    lean_choice = HUMAN_TO_LEAN_CHOICE[human_decision]
    layer0_ok = manifest['layer0_ci']['all_can_tapeout'] is True
    escalation = manifest['escalation_state']
    required_waivers = set(manifest['required_waiver_ids'])
    accepted = set(accepted_waiver_ids)
    override_recorded = False
    override_sha256 = None

    pivot_eval = None
    if lean_choice == 'Ship':
        # Layer-0 Hard Fail is never waivable or overridable (enforces HG2.lean `blocked`).
        if not layer0_ok or manifest.get('layer1_reviewer', {}).get('unwaived_p1_ids'):
            # A refusal is reviewable even without waivers. It cannot authorize shipment.
            ready = False
        elif escalation == 'BLOCKED_REVIEWER':
            # Reviewer false-positive escape hatch: ONLY when Layer-0 passed, with explicit reason + full coverage.
            p0_ids = set(manifest['layer1_reviewer']['p0_ids'])
            needed = required_waivers | p0_ids
            if override_reviewer_block and isinstance(override_reason, str) and override_reason.strip() and accepted == needed:
                ready = True
                override_recorded = True
                override_sha256 = digest({
                    'manifest_sha256': digest(manifest),
                    'overridden_p0_ids': sorted(p0_ids),
                    'accepted_waiver_ids': sorted(accepted),
                    'reason': override_reason.strip(),
                })
            else:
                ready = False
        else:
            ready = escalation in ('READY_FOR_HUMAN', 'READY_WITH_WAIVERS') and accepted == required_waivers
        eff_pivot = bool(pivot_counterexample)
    elif lean_choice == 'EarlyPivot':
        from .chip_epoch import extract_chip_pivot_witnesses
        ready = layer0_ok
        pivot_eval = extract_chip_pivot_witnesses(manifest)
        eff_pivot = bool(pivot_counterexample) and pivot_eval['eligible']
    else:
        # NextEpoch (SCRAP_AND_REBUILD) requires Layer-0 ready.
        ready = layer0_ok
        eff_pivot = bool(pivot_counterexample)

    resolved = decision.effect(lean_choice, ready, eff_pivot, verified_hardware_signature)
    out = {
        'allowed': resolved is not None,
        'human_decision': human_decision,
        'lean_choice': lean_choice,
        'effect': resolved,
        'fallback_archived': resolved == 'NextEpoch' and human_decision == 'SCRAP_AND_REBUILD',
        'accepted_waiver_ids': sorted(accepted),
        'override_recorded': override_recorded,
        'override_sha256': override_sha256,
        'manifest_sha256': digest(manifest),
    }
    if pivot_eval is not None:
        out['pivot_witnesses'] = pivot_eval['witnesses']
        out['unassessed_checks'] = pivot_eval['unassessed_checks']
        out['pivot_disqualifiers'] = pivot_eval['disqualifiers']
        out['pivot_evidence_sha256'] = pivot_eval['evidence_sha256']
    return out


_STAGE_TOKEN_RE = re.compile(r'[^a-z0-9]+')
_STAGE_TO_BUCKET = {
    'formal': 'formal',
    'pre_sim': 'pre_sim',
    'drc': 'drc',
    'lvs': 'lvs',
    'pex_post_sim': 'pex_post_sim',
    'connectivity': 'formal',
    'shuttle_precheck': 'drc',
}
_TOP_REQUIRED_STAGES = ('drc', 'lvs', 'pex_post_sim')


def _parse_int_str(val):
    s = str(val).strip()
    if not s:
        return None
    if s[0] in ('+', '-'):
        return int(s) if s[1:].isdigit() else None
    return int(s) if s.isdigit() else None


def _eval_must_limit(must_limit, measured):
    """RB1-05: Independently verify that `measured` satisfies `must_limit` (e.g. `<= 100`, `>= 50`, `Pass`)."""
    lim = str(must_limit or '').strip()
    m_str = str(measured or '').strip()
    if lim == 'Pass':
        return m_str == 'Pass'
    m = re.fullmatch(r'(<=|>=|<|>|==)\s*([+-]?\d+)', lim)
    if not m:
        return None
    val = _parse_int_str(m_str)
    if val is None:
        return False
    op, bound = m.group(1), int(m.group(2))
    if op == '<=':
        return val <= bound
    if op == '>=':
        return val >= bound
    if op == '<':
        return val < bound
    if op == '>':
        return val > bound
    return val == bound


def compare_must_checks_with_tolerance(l0_checks, fresh_checks, *, tolerances=None):
    """Compare Layer-0 must_checks against fresh Gate verification (C-3 / K-36).

    - Pass/fail (`passed`), ordering, IDs, limits, corners, and CI refs MUST match exactly.
    - RB1-05: Independently re-verifies `fresh` `worst_measured` against `must_limit` and uses
      strictly contract-scoped `f'{cid}.{metric}'` tolerance keys (no bare `metric` fallback).
    - Numeric integer `worst_measured` values may differ by at most `tolerances[cid.metric]`
      (default 0 = strict exact match). Every mismatch reports both values and the tolerance.
    """
    if not isinstance(l0_checks, list) or not isinstance(fresh_checks, list):
        return ['must_checks must be lists']
    if len(l0_checks) != len(fresh_checks):
        return [f'must_checks length mismatch: initial={len(l0_checks)} vs fresh={len(fresh_checks)}']
    tols = tolerances if isinstance(tolerances, dict) else {}
    errors = []
    for idx, (c1, c2) in enumerate(zip(l0_checks, fresh_checks)):
        if not isinstance(c1, dict) or not isinstance(c2, dict):
            errors.append(f'must_checks[{idx}] must be objects')
            continue
        for exact_key in ('contract_id', 'metric', 'must_limit', 'worst_corner', 'ci_ref', 'passed'):
            if c1.get(exact_key) != c2.get(exact_key):
                errors.append(
                    f'must_checks[{idx}].{exact_key} mismatch: initial={c1.get(exact_key)!r} vs fresh={c2.get(exact_key)!r}'
                )
        # RB1-05: Re-verify fresh measurement against must_limit when passed=True
        if c2.get('passed') is True:
            lim_ok = _eval_must_limit(c2.get('must_limit'), c2.get('worst_measured'))
            if lim_ok is False:
                errors.append(
                    f'must_checks[{idx}] ({c2.get("contract_id")}.{c2.get("metric")}) fresh measurement '
                    f'{c2.get("worst_measured")!r} violates must_limit {c2.get("must_limit")!r}'
                )
        if c1.get('worst_measured') == c2.get('worst_measured') and c1.get('margin') == c2.get('margin'):
            continue
        cid = str(c1.get('contract_id') or '')
        metric = str(c1.get('metric') or '')
        raw_tol = tols.get(f'{cid}.{metric}', 0)
        tol = raw_tol if type(raw_tol) is int and raw_tol >= 0 else 0
        v1 = _parse_int_str(c1.get('worst_measured'))
        v2 = _parse_int_str(c2.get('worst_measured'))
        if tol > 0 and v1 is not None and v2 is not None and abs(v1 - v2) <= tol:
            if v1 == v2 and c1.get('margin') != c2.get('margin'):
                errors.append(
                    f'must_checks[{idx}] ({cid}.{metric}) margin mismatch with identical measurements: '
                    f'initial={c1.get("margin")!r} vs fresh={c2.get("margin")!r}'
                )
            elif c2.get('passed') is True and _FAIL_TEXT_RE.search(str(c2.get('margin') or '')):
                errors.append(
                    f'must_checks[{idx}] ({cid}.{metric}) fresh margin indicates failure: {c2.get("margin")!r}'
                )
            continue
        diff_str = str(abs(v1 - v2)) if (v1 is not None and v2 is not None) else 'non-integer'
        errors.append(
            f'{cid}.{metric}: initial={c1.get("worst_measured")!r} vs fresh={c2.get("worst_measured")!r} '
            f'(diff={diff_str}, tolerance={tol})'
        )
    return errors


def _classify_check_stage(check_name, check_stages=None):
    """Map a check ID to one of the 5 Layer-0 signoff stages (B-1 / K-09).

    Prefers explicit `check_stages` from `governance/plan.json` (RB1-13: raises ValueError
    on unknown declared stage). When omitted on legacy plans, uses exact token-boundary
    matching (never substring `'sta' in low` which misclassified `startup` as `pex_post_sim`).
    """
    if isinstance(check_stages, dict) and check_name in check_stages:
        declared = str(check_stages[check_name])
        if declared not in _STAGE_TO_BUCKET:
            raise ValueError(f'unknown check_stage {declared!r} for check {check_name!r}')
        return _STAGE_TO_BUCKET[declared]
    tokens = {tok for tok in _STAGE_TOKEN_RE.split(str(check_name).lower()) if tok}
    if 'drc' in tokens:
        return 'drc'
    if 'lvs' in tokens:
        return 'lvs'
    if tokens & {'pex', 'post', 'sta', 'timing', 'em', 'ir', 'signoff'}:
        return 'pex_post_sim'
    if tokens & {'formal', 'lint', 'erc', 'lec'}:
        return 'formal'
    return 'pre_sim'


def _summarize_stage_buckets(required_checks, measured_checks, *, check_stages=None, require_top_stages=False, waived_stages=None):
    buckets: dict[str, list[str]] = {'formal': [], 'pre_sim': [], 'drc': [], 'lvs': [], 'pex_post_sim': []}
    for chk in required_checks:
        buckets[_classify_check_stage(chk, check_stages=check_stages)].append(chk)
    waived = waived_stages if isinstance(waived_stages, dict) else {}
    out = {}
    missing_top: list[str] = []
    waived_top: list[str] = []
    for stage, names in buckets.items():
        if not names:
            if require_top_stages and stage in _TOP_REQUIRED_STAGES:
                reason = str(waived.get(stage) or '').strip()
                if reason:
                    out[stage] = f'WAIVED ({reason[:60]})'
                    waived_top.append(stage)
                else:
                    out[stage] = f'MISSING ({stage} required for top integration)'
                    missing_top.append(stage)
            else:
                out[stage] = 'N/A'
            continue
        missing = [n for n in names if n not in measured_checks]
        # RB1-14: Any non-'Pass' value (Fail, FAIL, Error, Timeout, etc.) is a failure, never PASS.
        failed = [n for n in names if n in measured_checks and measured_checks.get(n) != 'Pass']
        if failed:
            out[stage] = f'FAIL ({", ".join(failed)})'
        elif missing:
            out[stage] = f'PENDING ({", ".join(missing)})'
        else:
            out[stage] = 'PASS'
    return out, missing_top, waived_top


def _resolve_artifact_sha(preferred_keys, sources):
    """Resolve a verified 64-hex SHA-256 strictly from real measured/archived artifact sources (P0-01).

    Never synthesizes a fallback digest from Work IDs or metadata.
    """
    for mapping in sources:
        if not isinstance(mapping, dict):
            continue
        for key in preferred_keys:
            val = mapping.get(key)
            if isinstance(val, str) and len(val) == 64:
                try:
                    return hex_digest(val, f'artifact.{key}')
                except ValueError:
                    pass
    return None


def _collect_artifact_shas(preferred_keys, sources):
    found = []
    for label, mapping in sources:
        if not isinstance(mapping, dict):
            continue
        for key in preferred_keys:
            val = mapping.get(key)
            if isinstance(val, str) and len(val) == 64:
                try:
                    found.append((label, key, hex_digest(val, f'artifact.{key}')))
                except ValueError:
                    pass
    return found


# P0-01: Artifact class is decided by an explicit key or by the file extension, never by a bare stem like `dut`.
_GDS_KEYS = ('final_gds', 'top_gds', 'gds', 'layout_gds')
_NETLIST_KEYS = ('extracted_netlist', 'pex_netlist', 'top_pex', 'dut_netlist', 'netlist')
# R3: Without a top Integration, several Works may offer only artifacts explicitly named as chip-level.
_CHIP_GDS_KEYS = ('final_gds', 'top_gds')
_CHIP_NETLIST_KEYS = ('extracted_netlist', 'pex_netlist', 'top_pex')
_ARTIFACT_SUFFIXES = {
    'gds': ('.gds', '.gds2', '.oas', '.oasis'),
    'netlist': ('.nl.v', '.pnl.v', '.spice', '.sp', '.pex', '.cdl', '.cir', '.v', '.sv'),
}


def _classify_artifact_file(name):
    """Return (class, stem) from the file extension, or (None, name) for a missing or unlisted extension."""
    for kind, suffixes in _ARTIFACT_SUFFIXES.items():
        for suffix in suffixes:
            if name.lower().endswith(suffix):
                return kind, name[:-len(suffix)]
    return None, name


def _archived_files(artifact_manifest):
    """List every archived file as (node, class, stem, sha256). Files of different nodes never replace each other."""
    nodes = artifact_manifest.get('nodes') if isinstance(artifact_manifest, dict) else None
    return [
        (nid, *_classify_artifact_file(rel), meta['sha256'])
        for nid, entry in sorted((nodes if isinstance(nodes, dict) else {}).items())
        for rel, meta in sorted((entry.get('files') or {}).items())
        if isinstance(meta, dict) and isinstance(meta.get('sha256'), str)
    ]


_RUNTIME_INFRA_RE = re.compile(
    r'(\btimeout\b|\btimed\s+out\b|\bcrash(?:ed)?\b|did\s+not\s+converge|non[-_ ]?converg|'
    r'unconverged|singular\s+matrix|timestep\s+too\s+small|parse[_ ]error|\bexception\b|'
    r'\bsandbox\b|\bschema\b|\boom\b|\bkilled\b|\babort(?:ed)?\b|\bsegfault\b)',
    re.IGNORECASE,
)


def _classify_execution_outcomes(
    required_checks: list[str],
    measured_checks: dict[str, Any],
    *,
    is_failed: bool,
    is_budget_stopped: bool,
    reasons: list[Any],
    binding_errors: list[Any] | tuple[Any, ...] = (),
) -> dict[str, Any]:
    """Emit structured oracle_status and per-check outcome without substring collisions on check names (RR-04/P1-11)."""
    structured_design_reasons: list[str] = []
    incomplete_reasons: list[str] = []
    infra_reasons: list[str] = list(str(e) for e in binding_errors if str(e))
    for raw_r in reasons:
        r_str = str(raw_r).strip()
        if not r_str:
            continue
        # Never run free-text infra regexes against declared check/axis IDs (e.g. `check_failed:room_temp` != `oom`).
        if r_str.startswith('check_failed:') or r_str.startswith('budget_exceeded:'):
            structured_design_reasons.append(r_str)
        elif (r_str.startswith('missing_corner:')
              or r_str.startswith('missing_budget_axis:')
              or r_str == 'missing_area_estimate'):
            incomplete_reasons.append(r_str)
        elif r_str.startswith('recipe_mismatch:'):
            infra_reasons.append(r_str)
        elif _RUNTIME_INFRA_RE.search(r_str):
            infra_reasons.append(r_str)
        else:
            # Unknown non-structured failure reasons fail closed rather than becoming design counterexamples.
            infra_reasons.append(f'unclassified_reason:{r_str}')

    reason_codes: list[str] = []
    if is_budget_stopped:
        oracle_status = 'budget_stopped'
        reason_codes.append('budget_stopped')
    elif infra_reasons or (is_failed and not measured_checks and not incomplete_reasons):
        oracle_status = 'infra_error'
        reason_codes.extend(infra_reasons[:16])
    elif incomplete_reasons:
        oracle_status = 'incomplete_measurement'
        reason_codes.extend(incomplete_reasons[:16])
    elif not measured_checks:
        oracle_status = 'unmeasured'
    else:
        oracle_status = 'completed'

    checks_map: dict[str, str] = {}
    for chk in required_checks:
        if chk not in measured_checks:
            checks_map[chk] = 'unmeasured'
            continue
        raw = str(measured_checks[chk])
        rlow = raw.strip().lower()
        if raw == 'Pass':
            checks_map[chk] = 'pass'
        elif rlow in ('missing', 'pending', 'skipped', 'n/a', 'not_run'):
            checks_map[chk] = 'unmeasured'
        elif raw == 'Fail' and oracle_status == 'completed':
            checks_map[chk] = 'design_fail'
        elif raw == 'Fail' and oracle_status in ('incomplete_measurement', 'unmeasured', 'budget_stopped'):
            checks_map[chk] = 'unmeasured'
        else:
            checks_map[chk] = 'infra_error'
            oracle_status = 'infra_error'
    result: dict[str, Any] = {'oracle_status': oracle_status, 'checks': checks_map}
    if reason_codes:
        result['reason_codes'] = reason_codes
    return result


def build_chip_layer0_signoff(
    *,
    dag_report,
    hg1_manifest,
    plan,
    budget,
    candidate_id,
    official_ci_run_id,
    artifact_manifest=None,
    review_documents=None,
    pex_inspections=None,
    artifact_manifest_sha256=None,
    archive_verification_error=None,
    contract=None,
    dag_nodes_def=None,
    assumptions=None,
    oracle_amendments=None,
    effective_plan=None,
    attempts_used=None,
    allow_reused_receipts=False,
    fallback_archive_refs=(),
    visuals=(),
):
    """Deterministically convert verified `oracle-dag` output into a Layer-0 HG2 signoff JSON (F-19/P0-01/P0-06/P1-05)."""
    if not isinstance(dag_report, dict) or not isinstance(hg1_manifest, dict):
        raise ValueError('expected dag_report and hg1_manifest objects')
    if hg1_manifest.get('schema') != 'prism.hg1-manifest/v1':
        raise ValueError('expected prism.hg1-manifest/v1 for hg1_manifest')
    _check_id(candidate_id, 'candidate_id')
    text(official_ci_run_id, 'official_ci_run_id')

    # RA-01 / RB-05 / RC-03: Never default missing usage to verified zero! Inherit monotonically
    # from dag_report.compute_budget_status when present, else fail closed with usage_verified=False.
    dag_cbs = dag_report.get('compute_budget_status') if isinstance(dag_report.get('compute_budget_status'), dict) else None
    raw_dag_usage = dag_cbs.get('usage') if isinstance(dag_cbs, dict) else None
    dag_usage: dict = raw_dag_usage if isinstance(raw_dag_usage, dict) else {}
    dag_usage_ok = isinstance(dag_cbs, dict) and dag_cbs.get('usage_verified') is not False

    def _opt_nonneg(val, label):
        return None if val is None else _nonneg_int(val, label)

    dag_att = _opt_nonneg(dag_usage.get('attempts_used'), 'dag_report.compute_budget_status.usage.attempts_used') if dag_usage_ok else None

    if attempts_used is not None:
        _nonneg_int(attempts_used, 'attempts_used')
    # A new contract requires the independently authenticated attempt snapshot.
    # Diagnostic DAGs without a frozen contract can report their own measured counts.
    usage_verified = (attempts_used is not None or
                      ('design_contract' not in plan and dag_att is not None and isinstance(dag_cbs, dict) and dag_cbs.get('usage_verified') is True))
    if isinstance(dag_cbs, dict) and dag_cbs.get('usage_verified') is False:
        usage_verified = False

    frozen_commit = str(dag_report.get('frozen_commit') or '')
    cand_commit = str(dag_report.get('candidate_commit') or '')
    if not frozen_commit or not cand_commit:
        raise ValueError('dag_report missing frozen_commit or candidate_commit')
    if hg1_manifest.get('commit_sha') != frozen_commit:
        raise ValueError('hg1_manifest commit_sha does not match dag_report frozen_commit')

    plan_sha = hex_digest(dag_report.get('plan_sha256'), 'dag_report.plan_sha256')
    hg1_manifest_sha = digest(hg1_manifest)
    project = text(str(hg1_manifest.get('project') or 'prism-chip'), 'project')
    hg1_freeze_intact = bool(dag_report.get('freeze_verified') is True)
    dag_nodes = (dag_report.get('dag_status') or {}).get('nodes') or {}
    work_results = dag_report.get('work_results') or {}
    integ_results = dag_report.get('integration_results') or {}
    failed_works = dag_report.get('failed_works') or {}
    allocations = budget.get('allocations') or {}

    layer0_nodes = []
    must_checks = []
    hard_blockers = []

    if not hg1_freeze_intact:
        hard_blockers.append('HG1 Freeze was not cryptographically verified during oracle-dag execution')

    # RC-04 / RB2-01 / RC2-01 (Decision B1/D1): Official HG2 signoff blocks reused unsigned receipts
    # unless explicitly allowed for diagnostics, and cross-checks receipt_sha256 / executed_works consistency.
    all_work_ids = sorted(plan['atomic_gates'].keys())
    exec_works_list = [str(w) for w in (dag_report.get('executed_works') or []) if w]
    invalid_exec = sorted(set(exec_works_list) - set(all_work_ids))
    if invalid_exec:
        hard_blockers.append(
            f'invalid_dag_report: non-work nodes listed in executed_works ({invalid_exec})'
        )
    exec_set = set(exec_works_list)
    reused_nodes = sorted(
        {str(w) for w in (dag_report.get('reused_works') or []) if w}
        | {
            str(w) for w, r in work_results.items()
            if isinstance(r, dict) and (r.get('reused') or bool(r.get('receipt_sha256')))
        }
        | {
            str(i) for i, r in integ_results.items()
            if isinstance(r, dict) and (r.get('reused') or bool(r.get('receipt_sha256')))
        }
        | {w for w in all_work_ids if w in work_results and w not in exec_set}
    )
    if reused_nodes and not allow_reused_receipts:
        hard_blockers.append(
            f'unverified_reused_receipts: official HG2 Layer-0 requires fresh execution without --receipts-in (reused={reused_nodes})'
        )

    # RA-01 / RB-05: Carry forward budget hard-stop / violations recorded on dag_report.
    if (
        (isinstance(dag_cbs, dict) and (dag_cbs.get('hard_stop') or dag_cbs.get('status') in ('STOP', 'UNVERIFIED')))
        or bool(dag_report.get('budget_stopped_works'))
    ):
        cbs_viol = [str(v) for v in ((dag_cbs or {}).get('violations') or []) if str(v)]
        detail = '; '.join(cbs_viol) if cbs_viol else str((dag_cbs or {}).get('status') or 'budget_stopped')
        hard_blockers.append(f'compute_budget_exceeded:budget_stopped ({detail})')

    for wid in sorted(plan['atomic_gates']):
        gate_cfg = plan['atomic_gates'][wid]
        d_node = dag_nodes.get(wid) or {}
        w_res = work_results.get(wid) or {}
        meas = w_res.get('measurement') or {}
        raw_checks = meas.get('checks')
        measured_checks: dict = raw_checks if isinstance(raw_checks, dict) else {}
        raw_usage = meas.get('budget_usage')
        measured_usage: dict = raw_usage if isinstance(raw_usage, dict) else {}
        corners = list(meas.get('corners') or gate_cfg.get('corners') or ['tt'])
        corner_label = ','.join(str(c) for c in corners)

        stages, _, _ = _summarize_stage_buckets(
            gate_cfg['required_checks'],
            measured_checks,
            check_stages=gate_cfg.get('check_stages'),
        )
        # RB1-09: Enforce T2 signoff checks declared in check_tiers at HG2
        check_tiers = gate_cfg.get('check_tiers')
        if isinstance(check_tiers, dict):
            for t_chk, t_lvl in sorted(check_tiers.items()):
                if t_lvl == 'T2' and measured_checks.get(t_chk) != 'Pass':
                    hard_blockers.append(
                        f'missing_t2_signoff_check:{wid}.{t_chk} '
                        f'(declared T2 signoff check measured={measured_checks.get(t_chk, "Missing")!r})'
                    )
        node_valid = d_node.get('status') == 'Valid' and wid not in failed_works
        bindings = meas.get('check_bindings', [])
        errors = binding_failures(bindings)
        hard_blockers.extend(f'{wid}:{reason}' for reason in errors)
        can_to = bool(node_valid and not errors and all(stage_status(stages[k]) == 'PASS' for k in stages))
        w_reasons = (failed_works.get(wid) or {}).get('reasons') or []
        exec_outcomes = _classify_execution_outcomes(
            list(gate_cfg['required_checks']),
            measured_checks,
            is_failed=(wid in failed_works),
            is_budget_stopped=(wid in (dag_report.get('budget_stopped_works') or ())),
            reasons=list(w_reasons),
            binding_errors=errors,
        )
        layer0_nodes.append({
            'id': wid,
            'node_type': 'work',
            **({'check_bindings': bindings} if bindings else {}),
            'execution_outcomes': exec_outcomes,
            'formal': stages['formal'],
            'pre_sim': stages['pre_sim'],
            'drc': stages['drc'],
            'lvs': stages['lvs'],
            'pex_post_sim': stages['pex_post_sim'],
            'can_tapeout': can_to,
        })
        if wid in failed_works:
            reasons = (failed_works[wid] or {}).get('reasons') or []
            hard_blockers.append(f'{wid} failed Atomic Gate: {", ".join(str(r) for r in reasons) or "unknown"}')

        for chk in gate_cfg['required_checks']:
            st_val = str(measured_checks.get(chk, 'Missing'))
            passed = st_val == 'Pass'
            must_checks.append({
                'contract_id': wid,
                'metric': chk,
                'must_limit': 'Pass',
                'worst_measured': st_val,
                'worst_corner': corner_label,
                'margin': 'PASS' if passed else f'FAIL ({st_val})',
                'passed': passed,
                'ci_ref': f'{official_ci_run_id}#{wid}.{chk}',
            })

        w_alloc = allocations.get(wid) or {}
        for ax in gate_cfg['budget_axes']:
            limit = int(w_alloc.get(ax, 0))
            if ax in measured_usage:
                used = int(measured_usage[ax])
                rem = limit - used
                passed = used <= limit
                meas_str = str(used)
                margin_str = f'{rem:+d}'
            else:
                passed = False
                meas_str = 'Missing'
                margin_str = 'MISSING'
            must_checks.append({
                'contract_id': wid,
                'metric': f'budget.{ax}',
                'must_limit': f'<= {limit}',
                'worst_measured': meas_str,
                'worst_corner': corner_label,
                'margin': margin_str,
                'passed': passed,
                'ci_ref': f'{official_ci_run_id}#{wid}.budget.{ax}',
            })

    # RA-06 / RB2-07: Share single Check-node rule with chip_dag.evaluate_dag_completion.
    chk_eval = evaluate_dag_check_nodes(dag_nodes, dag_nodes_def=dag_nodes_def)
    for row in chk_eval['checks']:
        cid = row['id']
        b_ok = row['ok']
        b_reasons = row['reasons']
        must_checks.append({
            'contract_id': cid,
            'metric': 'chip_budget_conservation',
            'must_limit': 'Pass',
            'worst_measured': row['verdict'],
            'worst_corner': 'chip_total',
            'margin': 'PASS' if b_ok else (', '.join(b_reasons) or 'PENDING'),
            'passed': b_ok,
            'ci_ref': f'{official_ci_run_id}#{cid}',
        })
        if not b_ok and (row['verdict'] == 'Fail' or row['has_over']):
            hard_blockers.append(f'{cid} failed: {", ".join(b_reasons) or "budget_over"}')
    for mcid in chk_eval['missing_checks']:
        hard_blockers.append(f'missing_budget_check_node: {mcid} declared in frozen DAG is missing from dag_report')

    top_integ_node = resolve_top_integration_node(plan, require_unambiguous=True) or ''
    ig_cfg = plan.get('integration_gate') if isinstance(plan.get('integration_gate'), dict) else None
    stage_waiver_ids: list[str] = []
    for iid in list((plan.get('dag') or {}).get('integration_nodes') or []):
        d_node = dag_nodes.get(iid) or {}
        i_res = integ_results.get(iid) or {}
        if ig_cfg is not None and i_res:
            i_meas = i_res.get('measurement') or {}
            raw_i_checks = i_meas.get('checks')
            i_checks: dict = raw_i_checks if isinstance(raw_i_checks, dict) else {}
            i_corners = ','.join(str(c) for c in (i_meas.get('corners') or ig_cfg['corners']))
            stages, missing_top_stages, waived_top_stages = _summarize_stage_buckets(
                ig_cfg['required_checks'],
                i_checks,
                check_stages=ig_cfg.get('check_stages'),
                require_top_stages=(iid == top_integ_node or not top_integ_node),
                waived_stages=ig_cfg.get('waived_stages'),
            )
            for wst in waived_top_stages:
                stage_waiver_ids.append(f'WAIVER-STAGE-{iid}-{wst}')
            if waived_top_stages and not hg1_freeze_intact:
                hard_blockers.append(
                    f'unverified_stage_waiver:{iid} '
                    f'(waived_stages={waived_top_stages} requires intact HG1 Freeze)'
                )
            i_ok = d_node.get('status') == 'Valid' and (i_res.get('gate') or {}).get('result') == 'Pass'
            bindings = i_meas.get('check_bindings', [])
            errors = binding_failures(bindings)
            hard_blockers.extend(f'{iid}:{reason}' for reason in errors)
            can_to = bool(
                i_ok and not errors
                and not missing_top_stages
                and (not waived_top_stages or hg1_freeze_intact)
                and all(stage_status(stages[k]) == 'PASS' for k in stages)
            )
            for st in missing_top_stages:
                hard_blockers.append(
                    f'missing_top_integration_stage:{iid}.{st} '
                    f'(declare a check with check_stages[{st!r}] or explicit integration_gate.waived_stages[{st!r}])'
                )
            i_reasons = (i_res.get('gate') or {}).get('reasons') or d_node.get('reasons') or []
            i_exec_outcomes = _classify_execution_outcomes(
                list(ig_cfg['required_checks']),
                i_checks,
                is_failed=(not i_ok),
                is_budget_stopped=(iid in (dag_report.get('budget_stopped_works') or ())),
                reasons=list(i_reasons),
                binding_errors=errors,
            )
            layer0_nodes.append({
                'id': iid,
                'node_type': 'integration',
                **({'check_bindings': bindings} if bindings else {}),
                'execution_outcomes': i_exec_outcomes,
                'formal': stages['formal'],
                'pre_sim': stages['pre_sim'],
                'drc': stages['drc'],
                'lvs': stages['lvs'],
                'pex_post_sim': stages['pex_post_sim'],
                'can_tapeout': can_to,
            })
            if not i_ok:
                i_reasons = (i_res.get('gate') or {}).get('reasons') or d_node.get('reasons') or []
                hard_blockers.append(f'{iid} integration gate failed: {", ".join(str(r) for r in i_reasons) or "fail"}')
            for chk in ig_cfg['required_checks']:
                st_val = str(i_checks.get(chk, 'Missing'))
                passed = st_val == 'Pass'
                must_checks.append({
                    'contract_id': iid,
                    'metric': chk,
                    'must_limit': 'Pass',
                    'worst_measured': st_val,
                    'worst_corner': i_corners,
                    'margin': 'PASS' if passed else f'FAIL ({st_val})',
                    'passed': passed,
                    'ci_ref': f'{official_ci_run_id}#{iid}.{chk}',
                })
        else:
            layer0_nodes.append({
                'id': iid,
                'node_type': 'integration',
                'formal': 'N/A',
                'pre_sim': 'N/A',
                'drc': 'PENDING (integration_gate unconfigured)',
                'lvs': 'PENDING (integration_gate unconfigured)',
                'pex_post_sim': 'PENDING (integration_gate unconfigured)',
                'can_tapeout': False,
            })

    # R3: A declared top Integration is the only source of tapeout artifacts. Block-level files never stand in for it.
    # Without one, a single Work is the chip, and several Works may offer only chip-level keys that agree.
    chip_nodes = [('integration', top_integ_node)] if top_integ_node else [('work', wid) for wid in all_work_ids]
    adopted = {f'{kind}:{nid}' for kind, nid in chip_nodes} | {f'artifact_manifest:{nid}' for _, nid in chip_nodes}
    chip_keys_only = len(chip_nodes) > 1

    # P0-01: Collect artifact SHA-256 digests strictly from verified measurements and archived manifest (no fallback!).
    labeled_sources = []
    for iid in sorted(integ_results):
        labeled_sources.append((f'integration:{iid}', (integ_results[iid].get('measurement') or {}).get('artifacts') or {}))
    for wid in sorted(work_results):
        labeled_sources.append((f'work:{wid}', (work_results[wid].get('measurement') or {}).get('artifacts') or {}))
    archived = _archived_files(artifact_manifest)

    def _class_sources(artifact_class):
        # Without a listed extension only a file named exactly like an explicit key can match.
        by_node: dict[str, dict[str, str]] = {}
        for nid, kind, stem, sha in archived:
            if kind in (None, artifact_class):
                by_node.setdefault(nid, {})[stem] = sha
        return [*labeled_sources, *((f'artifact_manifest:{nid}', files) for nid, files in by_node.items())]

    gds_sources, netlist_sources = _class_sources('gds'), _class_sources('netlist')
    gds_keys = _CHIP_GDS_KEYS if chip_keys_only else _GDS_KEYS
    netlist_keys = _CHIP_NETLIST_KEYS if chip_keys_only else _NETLIST_KEYS
    chip_gds_sources = [source for source in gds_sources if source[0] in adopted]
    chip_netlist_sources = [source for source in netlist_sources if source[0] in adopted]
    final_gds_sha = _resolve_artifact_sha(gds_keys, [m for _, m in chip_gds_sources])
    extracted_netlist_sha = _resolve_artifact_sha(netlist_keys, [m for _, m in chip_netlist_sources])
    ci_signoff_sha = digest(dag_report)

    # P0-01: The same bytes cannot be both GDSII and a netlist, so a shared digest never counts as PEX evidence.
    # The check is independent of the adopted source. It reads every measured and archived entry of every node on its
    # own, so another format of the same name (`extracted_netlist.cdl` beside `.spice`) cannot hide a collision.
    entries = [
        (*_classify_artifact_file(key), val) for _, mapping in labeled_sources if isinstance(mapping, dict)
        for key, val in mapping.items() if isinstance(val, str)
    ] + [(kind, stem, sha) for _, kind, stem, sha in archived]
    gds_class_shas = {sha for kind, _, sha in entries if kind == 'gds'} | {
        h[2] for h in _collect_artifact_shas(_GDS_KEYS, [('', {stem: sha}) for kind, stem, sha in entries if kind is None])
    }
    netlist_candidates = [('', {stem: sha}) for kind, stem, sha in entries if kind in (None, 'netlist')]
    if any(h[2] in gds_class_shas for h in _collect_artifact_shas(_NETLIST_KEYS, netlist_candidates)):
        extracted_netlist_sha = None
        hard_blockers.append(
            'artifact_class_collision:extracted_netlist (netlist evidence reuses a GDS SHA-256)'
        )

    # Cross-check measurement vs archive consistency when both supply a digest for the same artifact class
    for label_kind, artifact_class, keys, class_sources in (
        ('final_gds', 'gds', gds_keys, chip_gds_sources),
        ('extracted_netlist', 'netlist', netlist_keys, chip_netlist_sources),
    ):
        hits = _collect_artifact_shas(keys, class_sources)
        meas_shas = {h[2] for h in hits if not h[0].startswith('artifact_manifest:')}
        arch_shas = {h[2] for h in hits if h[0].startswith('artifact_manifest:')}
        # One file per source, so two formats of the same name in one node cannot hide each other either.
        offered = [
            (nid, {stem: sha}) for nid, kind, stem, sha in archived
            if kind in (None, artifact_class) and f'artifact_manifest:{nid}' in adopted
        ]
        if chip_keys_only and len(meas_shas | {h[2] for h in _collect_artifact_shas(keys, offered)}) > 1:
            hard_blockers.append(
                f'ambiguous_top_artifact:{label_kind} (no top Integration and the Works offer different chip-level files)'
            )
        if meas_shas and arch_shas and not (meas_shas & arch_shas):
            hard_blockers.append(
                f'artifact_hash_mismatch:{label_kind} (oracle measurement disagrees with archived file SHA-256)'
            )

    if archive_verification_error:
        hard_blockers.append(str(archive_verification_error))

    from .obligations import closure_status
    seen_obligations = set()
    obligation_results = {}
    # A passing parent check alone proves nothing about each deferred criterion.
    if isinstance(hg1_manifest, dict) and 'hg2_closure_items' in hg1_manifest:
        closure_items = hg1_manifest['hg2_closure_items']
        if not isinstance(closure_items, list):
            hard_blockers.append('invalid_hg2_closure_items: hg1_manifest.hg2_closure_items must be a list')
        else:
            passed_checks_by_node: dict[str, set[str]] = {}
            declared_checks_by_node: dict[str, set[str]] = {}
            for wid, gate_c in plan['atomic_gates'].items():
                declared_checks_by_node[wid] = set(gate_c.get('required_checks') or ())
            if isinstance(ig_cfg, dict):
                for iid in list((plan.get('dag') or {}).get('integration_nodes') or []):
                    declared_checks_by_node[iid] = set(ig_cfg.get('required_checks') or ())
            for wid, w_res in work_results.items():
                chk_map = ((w_res.get('measurement') or {}).get('checks') or {}) if isinstance(w_res, dict) else {}
                passed_checks_by_node[wid] = {k for k, v in chk_map.items() if str(v) == 'Pass'}
            for iid, i_res in integ_results.items():
                chk_map = ((i_res.get('measurement') or {}).get('checks') or {}) if isinstance(i_res, dict) else {}
                passed_checks_by_node[iid] = {k for k, v in chk_map.items() if str(v) == 'Pass'}
            for idx_c, item in enumerate(closure_items, 1):
                if not isinstance(item, dict):
                    hard_blockers.append(f'invalid_hg2_closure_item:{idx_c} (closure item must be an object)')
                    continue
                cid = str(item.get('id') or '').strip()
                c_node = str(item.get('node') or '').strip()
                c_chk = str(item.get('check') or '').strip()
                if not cid or not c_node or not c_chk:
                    hard_blockers.append(f'invalid_hg2_closure_item:{idx_c} (missing id, node, or check)')
                    continue
                if isinstance(item.get('obligation_id'), str):
                    obligation_results[item['obligation_id']] = 'unverified'
                if c_chk not in declared_checks_by_node.get(c_node, set()):
                    hard_blockers.append(
                        f'unclosed_hg2_closure_item:{cid}:{c_node}.{c_chk} '
                        f'(check {c_chk!r} is not declared in plan required_checks for {c_node})'
                    )
                elif c_chk not in passed_checks_by_node.get(c_node, set()):
                    hard_blockers.append(
                        f'unclosed_hg2_closure_item:{cid}:{c_node}.{c_chk} '
                        f'({str(item.get("summary") or "deferred from HG1")[:120]})'
                    )
                else:
                    key = item.get('obligation_id')
                    if not isinstance(key, str) or not key or key in seen_obligations:
                        status = 'missing_or_duplicate_obligation_id'
                    else:
                        seen_obligations.add(key)
                        status = closure_status(item, report=dag_report, documents=review_documents,
                                                archive=artifact_manifest, archive_sha=artifact_manifest_sha256,
                                                contract=plan.get('design_contract'),
                                                tolerances=plan.get('measurement_tolerances'))
                    if isinstance(key, str):
                        obligation_results[key] = status
                    if status != 'closed':
                        hard_blockers.append(f'unclosed_hg2_closure_item:{cid}:{c_node}.{c_chk} ({key}: {status})')

    assumptions_eval = None
    if isinstance(assumptions, dict):
        all_dag_nodes = set(all_work_ids) | set((plan.get('dag') or {}).get('integration_nodes') or [])
        assumptions_eval = assumptions_mod.evaluate_assumptions_against_measurements(
            assumptions,
            work_results=work_results,
            integration_results=integ_results,
            requirements=(plan.get('design_contract') or {}).get('requirements'),
            review_documents=review_documents,
            contract_schema=(plan.get('design_contract') or {}).get('schema'),
            valid_works=set(all_work_ids),
            valid_nodes=all_dag_nodes,
            epoch=int(plan['epoch']),
        )
        stale_set = set(assumptions_eval['stale_works'])
        if stale_set:
            viol_by_work = {v['work']: v['id'] for v in assumptions_eval['violations']}
            for node_row in layer0_nodes:
                nid = node_row.get('id')
                if nid in stale_set:
                    node_row['can_tapeout'] = False
                    node_row['pre_sim'] = f'STALE (assumption {viol_by_work[nid]} violated)'
            for viol in assumptions_eval['violations']:
                hard_blockers.append(f'assumption_violated_stale_work:{viol["work"]}:{viol["id"]} ({viol["detail"]})')
        # RB1-03: Unverified (unmeasured) physical assumptions MUST block HG2 fail-closed!
        for unv in assumptions_eval['unverified']:
            hard_blockers.append(
                f'assumption_unverified:{unv["work"]}:{unv["id"]} '
                f'({unv["verified_by_node"]}.{unv["verified_metric"]} not measured as integer)'
            )

    design_kind_cfg = str((contract or {}).get('design_kind') or plan.get('design_kind') or '').strip().lower()
    require_gds = design_kind_cfg != 'schematic_only'
    require_netlist = design_kind_cfg != 'rtl_only'
    missing_artifacts = []
    if require_gds and final_gds_sha is None:
        missing_artifacts.append('final_gds')
        hard_blockers.append(
            'missing_required_artifact:final_gds (no verified GDS SHA-256 in oracle measurements or artifact_manifest)'
        )
    if require_netlist and extracted_netlist_sha is None:
        missing_artifacts.append('extracted_netlist')
        hard_blockers.append(
            'missing_required_artifact:extracted_netlist (no verified PEX/netlist SHA-256 in oracle measurements or artifact_manifest)'
        )

    # P0-06: Record structural integration coverage from frozen DAG + plan (not node-name substrings!)
    covered_by_top: list[str] = []
    if dag_nodes_def and top_integ_node:
        # Only Work and Integration predecessors carry physical coverage. A Check such as A_budget_check
        # depends on every Work without integrating any of them, and a Contract integrates nothing.
        physical = {dn.id for dn in dag_nodes_def if dn.kind in ('Work', 'Integration')}
        trans_anc: dict[str, set[str]] = {}
        for dn in dag_nodes_def:
            ps = {src for src, _ in (*dn.binds, *dn.unlocks) if src in physical}
            anc = set(ps)
            for p in ps:
                anc |= trans_anc.get(p, set())
            trans_anc[dn.id] = anc
        covered_by_top = sorted(w for w in all_work_ids if w in trans_anc.get(top_integ_node, set()))
        for ln in layer0_nodes:
            if ln['id'] == top_integ_node:
                ln['covered_works'] = covered_by_top
    integration_policy = {
        'design_kind': design_kind_cfg or ('mixed_signal' if len(all_work_ids) >= 2 else 'single_block'),
        'top_integration_node': top_integ_node,
        'required_work_ids': all_work_ids,
        'top_integration_covered_works': covered_by_top,
    }

    att_vals = [v for v in (attempts_used, dag_att) if v is not None]
    # A repeat measurement incurs no new attempt, but each executed Work
    # requires at least one prior attempt even when no ledger is supplied.
    eff_attempts = max([len(set(dag_report.get('executed_works') or [])), *att_vals])
    max_attempts = max(1, sum(int(t['max_attempts']) for t in plan['subagent_tasks'].values()))

    budget_accounting = {
        'attempts_used': eff_attempts,
        'max_attempts': max_attempts,
        'usage_verified': bool(usage_verified),
    }
    hard_blockers.extend(evaluate_compute_budget_compliance(budget_accounting))

    adopted_pex = None
    adopted_pex_diag = None
    if isinstance(artifact_manifest, dict) and extracted_netlist_sha:
        from .pex_netlist import is_spice_pex_filename
        nodes_map = artifact_manifest.get('nodes') or {}
        candidates = []
        for nid in sorted(nodes_map):
            if f'artifact_manifest:{nid}' not in adopted:
                continue
            files_map = (nodes_map.get(nid) or {}).get('files') or {}
            for rel, meta in sorted(files_map.items()):
                if (isinstance(meta, dict) and meta.get('sha256') == extracted_netlist_sha
                        and is_spice_pex_filename(rel)):
                    preferred = 0 if _classify_artifact_file(rel)[1] in netlist_keys else 1
                    candidates.append((preferred, nid, rel))
        if candidates:
            candidates.sort()
            _, pex_node, pex_rel = candidates[0]
            adopted_pex_diag = (pex_inspections or {}).get(pex_node, {}).get(pex_rel)
            adopted_pex = (pex_node, pex_rel, adopted_pex_diag)

    if 'design_contract' in plan:
        from .design_contract import signoff_blockers, verified_calibration
        frozen = plan['design_contract']
        try:
            verified_calibration(plan, hg1_manifest.get('g1_measurement'))
            if oracle_amendments:
                from .oracle_amendment import validate_amendment_plan_diff
                updated = effective_plan if effective_plan is not None else plan
                validate_amendment_plan_diff(plan, updated)
                expected_sha = next((a['new_plan_sha256'] for a in reversed(oracle_amendments)
                                     if 'new_plan_sha256' in a), digest(plan))
                if digest(updated) != expected_sha or dag_report.get('effective_plan_sha256') != expected_sha:
                    raise ValueError('effective qualification plan differs from signed amendment')
                verified_calibration(updated, dag_report.get('requalification'))
        except (KeyError, TypeError, ValueError) as exc:
            hard_blockers.append(f'unverified oracle qualification: {exc}')
        from .obligations import contract_items
        expected = contract_items(frozen)
        if (digest(hg1_manifest.get('design_contract')) != digest(frozen)
                or hg1_manifest.get('design_contract_sha256') != digest(frozen)
                or hg1_manifest.get('hg2_closure_items', []) != expected):
            hard_blockers.append('frozen design contract or obligations changed')
        hard_blockers.extend(signoff_blockers(plan, dag_report, review_documents, artifact_manifest,
                                              artifact_manifest_sha256, final_gds_sha,
                                              pex_inspections=pex_inspections, adopted_pex=adopted_pex))
    all_can_tapeout = (
        hg1_freeze_intact
        and not missing_artifacts
        and not hard_blockers
        and all(n['can_tapeout'] for n in layer0_nodes)
        and all(c['passed'] for c in must_checks)
    )
    eff_art_manifest_sha = (
        hex_digest(artifact_manifest_sha256, 'artifact_manifest_sha256')
        if artifact_manifest_sha256
        else (hex_digest(dag_report['artifact_manifest_sha256'], 'dag_report.artifact_manifest_sha256')
              if dag_report.get('artifact_manifest_sha256') else None)
    )
    layer0 = {
        'project': project,
        'parent_hg1': {
            'epoch': int(plan['epoch']),
            'manifest_sha256': hg1_manifest_sha,
            'plan_sha256': plan_sha,
        },
        'candidate_id': candidate_id,
        'worktree_ref': cand_commit,
        'fallback_archive_refs': list(fallback_archive_refs),
        'tapeout_artifacts': {
            'final_gds_sha256': final_gds_sha or 'MISSING',
            'extracted_netlist_sha256': extracted_netlist_sha or 'MISSING',
            'ci_signoff_sha256': ci_signoff_sha,
        },
        **({'missing_artifacts': missing_artifacts} if missing_artifacts else {}),
        **({'artifact_manifest_sha256': eff_art_manifest_sha} if eff_art_manifest_sha else {}),
        **({'diagnostic_reused_receipts': reused_nodes} if (reused_nodes and allow_reused_receipts) else {}),
        **({'stage_waiver_ids': sorted(set(stage_waiver_ids))} if stage_waiver_ids else {}),
        **({'oracle_amendments': list(oracle_amendments)} if oracle_amendments else {}),
        'integration_policy': integration_policy,
        'all_can_tapeout': all_can_tapeout,
        'hg1_freeze_intact': hg1_freeze_intact,
        'official_ci_run_id': official_ci_run_id,
        'nodes': layer0_nodes,
        'must_checks': must_checks,
        'budget_accounting': budget_accounting,
        'visuals': list(visuals),
        'hard_blockers': hard_blockers,
    }
    from .review_plots import assess_plots, verify_freeze
    binding = verify_freeze(plan, hg1_manifest)
    if 'design_contract' in plan:
        pex_binding = {}
        if adopted_pex is not None and adopted_pex_diag is not None:
            pex_node, pex_rel, _ = adopted_pex
            pex_diag_entry = {'node': pex_node, 'relpath': f'{pex_node}/{pex_rel}', **adopted_pex_diag}
            ref_name = (plan['design_contract'].get('pex_policy') or {}).get('reference_netlist')
            if ref_name:
                ref_diag = (pex_inspections or {}).get(pex_node, {}).get(ref_name)
                if ref_diag is not None:
                    pex_diag_entry['reference_diagnostics'] = {
                        'relpath': f'{pex_node}/{ref_name}', **ref_diag,
                    }
            pex_binding['pex_diagnostics'] = pex_diag_entry
        binding = dict(binding, design_contract=plan['design_contract'], obligation_results=obligation_results,
                       verification_release=dag_report.get('verification_release'),
                       archive=artifact_manifest,
                       g1_measurement=hg1_manifest.get('g1_measurement'),
                       requalification=dag_report.get('requalification') if oracle_amendments else None,
                       design_contract_sha256=digest(plan['design_contract']),
                       **({'measurement_tolerances': dict(plan['measurement_tolerances'])}
                          if isinstance(plan.get('measurement_tolerances'), dict) else {}),
                       **pex_binding,
                       )
    if binding or review_documents:
        documents = review_documents or {}
        layer0['review_evidence'] = {
            **binding, 'frozen_commit': frozen_commit, 'documents': documents,
            'plots': assess_plots(binding.get('signoff_plot_plan', {}), documents),
        }
    validate_layer0(layer0)
    return layer0


def chip_hg2_challenge_sha256(owner, ballot):
    """Canonical domain-separated challenge digest for chip/v1 HG2 signing (F-24)."""
    return digest({
        'schema': 'prism.chip-hg2-challenge/v1',
        'owner_sha256': digest(owner),
        'ballot_sha256': digest(ballot),
    })
