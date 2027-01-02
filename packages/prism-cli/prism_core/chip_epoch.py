"""Pure generic-chip Epoch 1 -> 2 transition, EarlyPivot witness, and lineage policy kernel.

Zero I/O, zero floats in canonical outputs, zero hardcoded PDK identifiers.
"""
import json
import re
from typing import Any

from .canonical import canonical, commit_sha, digest, fields, hex_digest
from .contract_changes import classify as classify_contract_changes
from .dag import Node, compile_dag
from .design_contract import _margin, condition_values, statistics
from .obligations import (
    archive_matches,
    document_matches,
    measurement_window_consistent,
    observation_window_matches,
    sibling_check_counts,
)
from .plan import (
    EPOCH_LINEAGE_SCHEMA as EPOCH_LINEAGE_SCHEMA,
    VALID_OBLIGATION_DISPOSITIONS as VALID_OBLIGATION_DISPOSITIONS,
    validate_epoch_lineage_shape as validate_epoch_lineage_shape,
)
from .pre_hg1_diff import compute_pre_hg1_condition_diff

MAX_RELEASED_CHIP_EPOCH = 2
EPOCH_HANDOFF_SCHEMA = 'prism.chip-epoch-handoff/v1'
EPOCH_TRANSITION_CERT_SCHEMA = 'prism.epoch-transition-cert/v1'
EPOCH_PIVOT_SET_SCHEMA = 'prism.chip-counterexample-set/v1'

# Blockers indicating broken verification infrastructure, missing archive, or altered oracle —
# never valid evidence that a circuit topology is physically infeasible.
_INFRA_BLOCKER_PREFIXES = (
    'unverified oracle qualification',
    'frozen design contract or obligations changed',
    'unverified_reused_receipts',
    'artifact_hash_mismatch',
    'artifact_manifest_sha256 mismatch',
    'missing or mismatched measurement archive',
    'compute_budget_unverified',
    'invalid_dag_report',
    'HG1 Freeze was not cryptographically verified',
    'check_binding',
)
_TOOL_ERROR_RE = re.compile(
    r'(\berror\b|\btimeout\b|\btimed\s+out\b|\bcrash(?:ed)?\b|\baborted\b|did\s+not\s+converge|'
    r'nonconverged|non-converged|non-convergence|nonconvergence|unconverged|'
    r'singular\s+matrix|timestep\s+too\s+small|parse_error|\bexception\b|\bsegfault\b|\boom\b)',
    re.IGNORECASE,
)
_FAIL_STAGE_RE = re.compile(r'^FAIL\s*\(([^)]+)\)$')
_UNMEASURED_MARKERS = ('missing', 'pending', 'n/a', 'unverified', 'unknown', 'skipped', 'not_run')
_INT_RE = re.compile(r'^[+-]?\d+$')
_LIMIT_RE = re.compile(r'^(<=|>=|<|>|==)\s*([+-]?\d+)$')


def chip_epoch_transition_admissible(
    from_epoch: int,
    to_epoch: int,
    parent_next_epoch: bool,
    prior_retired: bool,
    obligations_accounted: bool,
    duplicate_transition: bool,
) -> bool:
    """Exact mirror of `HG2.chipEpochTransitionAdmissible` in Lean 4."""
    return (
        type(from_epoch) is int
        and type(to_epoch) is int
        and from_epoch == 1
        and to_epoch == 2
        and parent_next_epoch is True
        and prior_retired is True
        and obligations_accounted is True
        and duplicate_transition is False
    )


def chip_epoch_work_admissible(
    active_epoch: int,
    receipt_epoch: int,
    verifier_epoch: int,
    prior_retired: bool,
    new_hg1_approved: bool,
    new_freeze_active: bool,
    verifier_synced: bool,
) -> bool:
    """Exact mirror of `HG2.chipEpochWorkAdmissible` in Lean 4."""
    return (
        type(active_epoch) is int
        and type(receipt_epoch) is int
        and type(verifier_epoch) is int
        and (active_epoch == 1 or (active_epoch == 2 and prior_retired is True))
        and receipt_epoch == active_epoch
        and verifier_epoch == active_epoch
        and new_hg1_approved is True
        and new_freeze_active is True
        and verifier_synced is True
    )


def _is_int_limit_violated(limit_str: str, measured_str: str) -> bool:
    lim_m = _LIMIT_RE.fullmatch(limit_str.strip())
    if not lim_m or not _INT_RE.fullmatch(measured_str.strip()):
        return False
    op, bound, val = lim_m.group(1), int(lim_m.group(2)), int(measured_str.strip())
    if op == '<=':
        return val > bound
    if op == '>=':
        return val < bound
    if op == '<':
        return val >= bound
    if op == '>':
        return val <= bound
    return val != bound


def _is_tool_error_text(val: str) -> bool:
    return bool(_TOOL_ERROR_RE.search(val))


def _blocker_node_id(btxt: str) -> str | None:
    if ' failed Atomic Gate:' in btxt:
        return btxt.split(' failed Atomic Gate:', 1)[0].strip() or None
    if ' integration gate failed:' in btxt:
        return btxt.split(' integration gate failed:', 1)[0].strip() or None
    if ':' in btxt:
        head = btxt.split(':', 1)[0].strip()
        if ' ' not in head:
            return head or None
    return None


def _strip_structured_gate_reasons(tail: str) -> list[str]:
    """Return non-structured reason tokens after excluding declared check_failed:/budget_exceeded: IDs (RR-04)."""
    out: list[str] = []
    for part in tail.split(','):
        tok = part.strip()
        if not tok:
            continue
        if tok.startswith('check_failed:') or tok.startswith('budget_exceeded:'):
            continue
        out.append(tok)
    return out


def _has_infra_disqualifier(layer0_ci: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if layer0_ci.get('hg1_freeze_intact') is not True:
        reasons.append('hg1_freeze_not_intact')
    if layer0_ci.get('diagnostic_reused_receipts'):
        reasons.append('diagnostic_reused_receipts')
    known_checks: dict[str, set[str]] = {}
    for chk in layer0_ci.get('must_checks') or []:
        if isinstance(chk, dict) and chk.get('contract_id') and chk.get('metric'):
            known_checks.setdefault(str(chk['contract_id']), set()).add(str(chk['metric']))
    for blk in layer0_ci.get('hard_blockers') or []:
        btxt = str(blk)
        blow = btxt.lower()
        if any(btxt.startswith(pref) or pref in btxt for pref in _INFRA_BLOCKER_PREFIXES):
            reasons.append(btxt[:160])
        elif ':binding_' in blow or 'binding mismatch' in blow or 'oracle_bug' in blow:
            reasons.append(btxt[:160])
        elif 'pex_policy: parse_error' in blow or 'pex_policy: duplicate .subckt' in blow:
            reasons.append(btxt[:160])
        elif ' failed Atomic Gate:' in btxt or ' integration gate failed:' in btxt:
            tail = btxt.split(':', 1)[1]
            unstruct = _strip_structured_gate_reasons(tail)
            if any(_is_tool_error_text(t) or t.startswith('recipe_mismatch:') for t in unstruct):
                reasons.append(btxt[:160])
    re_ev = layer0_ci.get('review_evidence') or {}
    pex_diag = re_ev.get('pex_diagnostics') or {}
    if isinstance(pex_diag, dict) and pex_diag.get('parse_errors'):
        reasons.append('pex_parse_errors')
    for node in layer0_ci.get('nodes') or []:
        if not isinstance(node, dict):
            continue
        nid = str(node.get('id') or '')
        exec_out = node.get('execution_outcomes')
        if isinstance(exec_out, dict):
            if exec_out.get('oracle_status') == 'infra_error':
                reasons.append(f'infra_error:{nid}')
            for ck, cv in sorted((exec_out.get('checks') or {}).items()):
                if cv == 'infra_error':
                    reasons.append(f'infra_error:{nid}.{ck}')
        for stage in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim'):
            raw_val = str(node.get(stage) or '').strip()
            fm = _FAIL_STAGE_RE.fullmatch(raw_val)
            if fm:
                items = [x.strip() for x in fm.group(1).split(',') if x.strip()]
                if items and all(x in known_checks.get(nid, set()) for x in items):
                    # Structured `FAIL (check_name)` referencing declared checks (e.g. `gain_error`, `room_temp`) is a design failure (RR-04/P1-11).
                    continue
                if any(_is_tool_error_text(x) for x in items):
                    reasons.append(f'tool_error:{nid}.{stage}')
                continue
            if _is_tool_error_text(raw_val):
                reasons.append(f'tool_error:{nid}.{stage}')
    return reasons


def _effective_amendment_pins(layer0_ci: dict[str, Any], base_plan_sha: str) -> tuple[str, str]:
    eff_plan_sha = base_plan_sha
    eff_oracle_sha = ''
    for ch in layer0_ci.get('oracle_amendments') or []:
        if isinstance(ch, dict):
            if isinstance(ch.get('new_plan_sha256'), str) and ch['new_plan_sha256']:
                eff_plan_sha = ch['new_plan_sha256']
            if isinstance(ch.get('new_oracle_tree_sha256'), str) and ch['new_oracle_tree_sha256']:
                eff_oracle_sha = ch['new_oracle_tree_sha256']
    return eff_plan_sha, eff_oracle_sha


def _extract_contract_requirement_witnesses(
    layer0_ci: dict[str, Any],
    *,
    manifest: dict[str, Any] | None = None,
    witnesses: list[dict[str, Any]],
    unassessed: list[str],
    disqualifiers: list[str],
) -> None:
    re_ev = layer0_ci.get('review_evidence')
    if not isinstance(re_ev, dict):
        return
    contract = re_ev.get('design_contract')
    docs = re_ev.get('documents')
    archive = re_ev.get('archive')
    archive_sha = layer0_ci.get('artifact_manifest_sha256')
    if not isinstance(contract, dict) or not isinstance(docs, dict):
        return
    reqs = contract.get('requirements')
    if not isinstance(reqs, dict):
        return
    if 'design_contract_sha256' in re_ev and digest(contract) != re_ev.get('design_contract_sha256'):
        disqualifiers.append('design_contract_sha256_mismatch')
        return
    parent_hg1 = layer0_ci.get('parent_hg1') or (manifest or {}).get('parent_hg1') or {}
    base_plan_sha = str(parent_hg1.get('plan_sha256') or '')
    expected_cand = str(layer0_ci.get('worktree_ref') or (manifest or {}).get('worktree_ref') or '')
    expected_frozen = str(re_ev.get('frozen_commit') or '')
    eff_plan_sha, eff_oracle_sha = _effective_amendment_pins(layer0_ci, base_plan_sha)
    if not isinstance(archive, dict):
        unassessed.append('measurement_archive_missing')
        return
    if (
        not archive_sha
        or digest(archive) != archive_sha
        or (expected_cand and archive.get('candidate_commit') != expected_cand)
        or (expected_frozen and archive.get('frozen_commit') != expected_frozen)
        or (base_plan_sha and archive.get('plan_sha256') != base_plan_sha)
        or (eff_oracle_sha and archive.get('oracle_tree_sha256') != eff_oracle_sha)
    ):
        disqualifiers.append('unbound_measurement_archive')
        return
    pseudo_report = {
        'frozen_commit': archive.get('frozen_commit'),
        'candidate_commit': archive.get('candidate_commit'),
        'plan_sha256': archive.get('plan_sha256'),
        'effective_plan_sha256': eff_plan_sha or archive.get('plan_sha256'),
        'oracle_tree_sha256': archive.get('oracle_tree_sha256'),
        'artifact_manifest_sha256': archive_sha,
    }
    if not archive_matches(archive, pseudo_report, archive_sha):
        disqualifiers.append('invalid_measurement_archive')
        return
    tols_raw = re_ev.get('measurement_tolerances')
    tols: dict[str, Any] = tols_raw if isinstance(tols_raw, dict) else {}
    is_v2 = contract.get('schema') == 'prism.design-contract/v2'
    counts_by_nc = sibling_check_counts(reqs)
    node_measurements_raw = re_ev.get('node_measurements')
    node_measurements: dict[str, Any] = node_measurements_raw if isinstance(node_measurements_raw, dict) else {}
    for rid, rule in sorted(reqs.items()):
        if not isinstance(rule, dict):
            continue
        node = str(rule.get('node') or '')
        if is_v2 and 'observation_window' not in rule:
            disqualifiers.append(f'missing_v2_observation_window:{rid}')
            continue
        sib_cnt = counts_by_nc.get((node, str(rule.get('check') or '')), 1)
        node_meas = node_measurements.get(node) if isinstance(node_measurements.get(node), dict) else None
        if not measurement_window_consistent(rule, rid, node_meas, sibling_count=sib_cnt):
            disqualifiers.append(f'wrong_observation_window:{rid}')
            continue
        doc = docs.get(node)
        if not isinstance(doc, dict):
            unassessed.append(f'requirement:{rid}')
            continue
        if not document_matches(doc, node, pseudo_report):
            disqualifiers.append(f'unbound_review_document:{node}')
            continue
        rows = (doc.get('requirements') or {}).get(rid)
        if not isinstance(rows, dict):
            unassessed.append(f'requirement:{rid}')
            continue
        rule_conds = rule.get('conditions') or {}
        if set(rows) - set(rule_conds):
            disqualifiers.append(f'requirement_unexpected_conditions:{rid}')
            continue
        vec_sha = None
        if rule.get('evidence_format') == 'condition-values/v1':
            if set(rows) != set(rule_conds):
                unassessed.append(f'requirement:{rid}:incomplete_vector')
                continue
            try:
                vec_sha = digest(condition_values(rule, rows))
            except (ValueError, KeyError, TypeError):
                disqualifiers.append(f'requirement_vector_invalid:{rid}')
                continue
        rule_sha = digest(rule)
        arch_files = ((archive.get('nodes') or {}).get(node) or {}).get('files') or {}
        for cid, point in sorted(rule_conds.items()):
            row = rows.get(cid)
            if not isinstance(row, dict):
                unassessed.append(f'requirement:{rid}.{cid}')
                continue
            if row.get('valid') is not True:
                # Non-converged / crashed simulation sample is NOT a valid design counterexample (E2-21).
                unassessed.append(f'requirement:{rid}.{cid}:invalid')
                continue
            if row.get('contract_sha256') != rule_sha or digest(row.get('point')) != digest(point):
                disqualifiers.append(f'requirement_stale:{rid}.{cid}')
                continue
            used_id = row.get('idealizations')
            if not isinstance(used_id, list) or any(i not in (rule.get('idealizations') or []) for i in used_id):
                disqualifiers.append(f'requirement_idealization:{rid}.{cid}')
                continue
            req_ev_name = rule.get('evidence')
            fname = str(row.get('file') or '')
            if not isinstance(req_ev_name, str) or not req_ev_name or fname != req_ev_name:
                disqualifiers.append(f'wrong_evidence_file:{rid}.{cid}')
                continue
            fsha = str(row.get('sha256') or '')
            meta = arch_files.get(fname) if isinstance(arch_files, dict) else None
            if (not isinstance(meta, dict) or meta.get('relpath') != f'{node}/{fname}'
                    or meta.get('sha256') != fsha or meta.get('bytes', 0) <= 0):
                disqualifiers.append(f'unarchived_or_mismatched_evidence:{rid}.{cid}')
                continue
            if vec_sha is not None and fsha != vec_sha:
                disqualifiers.append(f'vector_sha_mismatch:{rid}.{cid}')
                continue
            if (not observation_window_matches(rule.get('observation_window'), row.get('observed_window'))
                    or not measurement_window_consistent(
                        rule, rid, node_meas,
                        sibling_count=sib_cnt,
                        row_observed_window=row.get('observed_window'),
                        check_row=True,
                    )):
                disqualifiers.append(f'wrong_observation_window:{rid}.{cid}')
                continue
            try:
                margin = statistics(rule, row.get('samples')) if 'mc' in rule else _margin(rule, row.get('value'))
            except (ValueError, KeyError, TypeError):
                unassessed.append(f'requirement:{rid}.{cid}:invalid_sample')
                continue
            if margin < 0:
                if 'independent_method' in rule:
                    second = row.get('independent')
                    in_name = rule.get('independent_input', req_ev_name)
                    in_meta = arch_files.get(in_name) if isinstance(arch_files, dict) else None
                    if (not isinstance(second, dict) or second.get('valid') is not True
                            or second.get('method') != rule.get('independent_method')
                            or second.get('command') != rule.get('independent_cmd')
                            or second.get('contract_sha256') != rule_sha
                            or digest(second.get('point')) != digest(point)
                            or not isinstance(second.get('idealizations'), list)
                            or any(i not in (rule.get('idealizations') or []) for i in second['idealizations'])
                            or not isinstance(in_meta, dict)
                            or second.get('input_sha256') != in_meta.get('sha256')
                            or not observation_window_matches(rule.get('observation_window'), second.get('observed_window'))
                            or ('independent_input' in rule and (
                                not in_meta.get('sha256')
                                or in_meta.get('sha256') == meta.get('sha256')
                                or in_meta.get('sha256') == fsha
                                or (vec_sha is not None and in_meta.get('sha256') == vec_sha)
                            ))):
                        disqualifiers.append(f'invalid_independent_counterexample:{rid}.{cid}')
                        continue
                    sec_file = str(second.get('file') or '')
                    sec_meta = arch_files.get(sec_file) if isinstance(arch_files, dict) else None
                    if (not isinstance(sec_meta, dict) or sec_meta.get('relpath') != f'{node}/{sec_file}'
                            or sec_meta.get('sha256') != second.get('sha256') or sec_meta.get('bytes', 0) <= 0):
                        disqualifiers.append(f'unarchived_independent_counterexample:{rid}.{cid}')
                        continue
                    other_m: int | None = None
                    try:
                        other_m = statistics(rule, second.get('samples')) if 'mc' in rule else _margin(rule, second.get('value'))
                    except (ValueError, KeyError, TypeError):
                        disqualifiers.append(f'invalid_independent_counterexample:{rid}.{cid}')
                        continue
                    if 'mc' in rule:
                        diff_ok = abs(other_m - margin) == 0
                    elif rule.get('direction') == 'enum':
                        diff_ok = second.get('value') == row.get('value')
                    else:
                        v1, v2 = row.get('value'), second.get('value')
                        if type(v1) is not int or type(v2) is not int:
                            disqualifiers.append(f'invalid_independent_counterexample:{rid}.{cid}')
                            continue
                        tol = tols.get(f'{node}.{rule.get("metric")}', 0)
                        diff_ok = type(tol) is int and tol >= 0 and abs(v2 - v1) <= tol
                    if other_m >= 0 or not diff_ok:
                        disqualifiers.append(f'independent_disagrees:{rid}.{cid}')
                        continue
                witnesses.append({
                    'kind': 'contract_requirement_violation',
                    'node': node,
                    'requirement_id': rid,
                    'condition_id': cid,
                    'metric': str(rule.get('metric') or ''),
                    'limit': str(rule.get('max_scaled' if rule.get('direction') == 'range' else rule.get('limit_scaled'))),
                    'measured': str(row.get('value') if 'value' in row else 'mc_violations'),
                    'margin_scaled': int(margin) if abs(int(margin)) < 2**53 else str(margin),
                    'evidence_sha256': fsha,
                    'contract_sha256': rule_sha,
                })


def extract_chip_pivot_witnesses(manifest: dict[str, Any]) -> dict[str, Any]:
    """Verify concrete measured counterexamples for generic-chip EarlyPivot (Fix 3.1).

    Machine checks authenticity, validity, and unassessed coverage only.
    Whether the counterexample warrants abandoning an architecture stays a human judgment.
    """
    layer0_ci = manifest.get('layer0_ci') if isinstance(manifest, dict) else None
    if not isinstance(layer0_ci, dict):
        return {
            'schema': EPOCH_PIVOT_SET_SCHEMA,
            'eligible': False,
            'witnesses': [],
            'unassessed_checks': [],
            'disqualifiers': ['missing_layer0_ci'],
            'evidence_sha256': digest({'eligible': False, 'reason': 'missing_layer0_ci'}),
        }

    disqualifiers = _has_infra_disqualifier(layer0_ci)
    witnesses: list[dict[str, Any]] = []
    unassessed: list[str] = []

    if layer0_ci.get('all_can_tapeout') is True:
        disqualifiers.append('candidate_already_tapeout_ready')

    # 1. Validated design_contract requirement violations (strict valid=True + archive SHA + independent check)
    _extract_contract_requirement_witnesses(
        layer0_ci, manifest=manifest, witnesses=witnesses, unassessed=unassessed, disqualifiers=disqualifiers,
    )

    # 2. Must checks (structured execution_outcomes preferred; exact 'Fail' or budget violation; excludes errors/timeouts/missing)
    node_error_set: set[str] = set()
    node_outcomes: dict[str, dict[str, Any]] = {}
    for nd in layer0_ci.get('nodes') or []:
        if isinstance(nd, dict) and nd.get('id') and isinstance(nd.get('execution_outcomes'), dict):
            node_outcomes[str(nd['id'])] = nd['execution_outcomes']
    for blk in layer0_ci.get('hard_blockers') or []:
        btxt = str(blk)
        if ' failed Atomic Gate:' in btxt or ' integration gate failed:' in btxt:
            unstruct = _strip_structured_gate_reasons(btxt.split(':', 1)[1])
            if not any(_is_tool_error_text(t) or t.startswith('recipe_mismatch:') for t in unstruct):
                continue
        if _is_tool_error_text(btxt):
            bnid = _blocker_node_id(btxt)
            if bnid:
                node_error_set.add(bnid)

    for chk in layer0_ci.get('must_checks') or []:
        if not isinstance(chk, dict):
            continue
        cid = str(chk.get('contract_id') or '')
        metric = str(chk.get('metric') or '')
        limit_s = str(chk.get('must_limit') or '')
        meas_s = str(chk.get('worst_measured') or '')
        meas_low = meas_s.strip().lower()
        if chk.get('passed') is True:
            continue
        exec_out = node_outcomes.get(cid)
        if exec_out is not None and not metric.startswith('budget.') and metric != 'chip_budget_conservation':
            o_status = exec_out.get('oracle_status')
            c_status = (exec_out.get('checks') or {}).get(metric)
            if o_status == 'infra_error' or c_status == 'infra_error':
                disqualifiers.append(f'infra_error_in_check:{cid}.{metric}')
                continue
            if o_status == 'completed' and c_status == 'design_fail':
                witnesses.append({
                    'kind': 'measured_check_fail',
                    'node': cid,
                    'check': metric,
                    'limit': limit_s,
                    'measured': meas_s,
                    'corner': str(chk.get('worst_corner') or ''),
                    'ci_ref': str(chk.get('ci_ref') or ''),
                })
                continue
            unassessed.append(f'{cid}.{metric}')
            continue
        if meas_low in _UNMEASURED_MARKERS or any(tok in meas_low for tok in _UNMEASURED_MARKERS):
            unassessed.append(f'{cid}.{metric}')
            continue
        if _is_tool_error_text(meas_s):
            disqualifiers.append(f'tool_error_in_check:{cid}.{metric}:{meas_s}')
            continue
        if cid in node_error_set:
            disqualifiers.append(f'node_tool_error:{cid}.{metric}')
            continue
        if metric.startswith('budget.'):
            if _is_int_limit_violated(limit_s, meas_s):
                witnesses.append({
                    'kind': 'measured_budget_violation',
                    'node': cid,
                    'check': metric,
                    'limit': limit_s,
                    'measured': meas_s,
                    'ci_ref': str(chk.get('ci_ref') or ''),
                })
            else:
                unassessed.append(f'{cid}.{metric}')
        elif metric == 'chip_budget_conservation':
            if meas_s == 'Fail':
                witnesses.append({
                    'kind': 'measured_budget_conservation_violation',
                    'node': cid,
                    'check': metric,
                    'limit': limit_s,
                    'measured': meas_s,
                    'ci_ref': str(chk.get('ci_ref') or ''),
                })
            else:
                unassessed.append(f'{cid}.{metric}')
        elif meas_s == 'Fail':
            witnesses.append({
                'kind': 'measured_check_fail',
                'node': cid,
                'check': metric,
                'limit': limit_s,
                'measured': meas_s,
                'corner': str(chk.get('worst_corner') or ''),
                'ci_ref': str(chk.get('ci_ref') or ''),
            })
        else:
            unassessed.append(f'{cid}.{metric}')

    # 3. Measured physical assumption deviations (unverified assumptions never count — E2-22)
    for blk in layer0_ci.get('hard_blockers') or []:
        btxt = str(blk)
        if btxt.startswith('assumption_violated_stale_work:'):
            witnesses.append({
                'kind': 'measured_assumption_violation',
                'detail': btxt[:200],
            })
        elif btxt.startswith('assumption_unverified:'):
            unassessed.append(btxt.split('(', 1)[0].strip())

    # Deduplicate while preserving deterministic ordering
    unassessed_sorted = sorted(set(unassessed))
    disq_sorted = sorted(set(disqualifiers))
    witnesses_sorted = sorted(witnesses, key=lambda w: digest(w))
    eligible = bool(witnesses_sorted) and not disq_sorted

    payload = {
        'schema': EPOCH_PIVOT_SET_SCHEMA,
        'eligible': eligible,
        'witnesses': witnesses_sorted,
        'unassessed_checks': unassessed_sorted,
        'disqualifiers': disq_sorted,
    }
    return {**payload, 'evidence_sha256': digest(payload)}


def _reject_float(tok: str) -> Any:
    raise ValueError(f'floating-point numbers are forbidden in strict JSON: {tok}')


def _reject_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f'duplicate JSON key: {k}')
        out[k] = v
    return out


def _strict_json_object(raw: bytes | None, label: str) -> tuple[dict[str, Any] | None, str | None]:
    """Decode strict float-free canonical JSON object without silent `{}` fallback (P2-05)."""
    if raw is None:
        return None, f'missing_json:{label}'
    try:
        text = raw.decode('utf-8')
        doc = json.loads(
            text,
            parse_float=_reject_float,
            parse_constant=_reject_float,
            object_pairs_hook=_reject_dup_keys,
        )
        if not isinstance(doc, dict):
            return None, f'non_object_json:{label}'
        canonical(doc)
        return doc, None
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        return None, f'invalid_json:{label}:{exc}'


def _parse_yaml_scalar(val: str) -> Any:
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    if s.startswith('[') and s.endswith(']'):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(',')]
    if s.startswith('{') and s.endswith('}'):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        # Split top-level commas outside brackets/quotes.
        parts: list[str] = []
        buf: list[str] = []
        depth = 0
        quote: str | None = None
        for ch in inner:
            if quote:
                buf.append(ch)
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == '[':
                depth += 1
                buf.append(ch)
            elif ch == ']' and depth > 0:
                depth -= 1
                buf.append(ch)
            elif ch == ',' and depth == 0:
                parts.append(''.join(buf))
                buf = []
            else:
                buf.append(ch)
        if buf:
            parts.append(''.join(buf))
        for item in parts:
            if ':' not in item:
                raise ValueError(f'malformed flow mapping item: {item!r}')
            k, v = item.split(':', 1)
            out[k.strip()] = _parse_yaml_scalar(v)
        return out
    return s


def _strip_yaml_comment(line: str) -> str:
    quote: str | None = None
    for idx, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == '#' and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx]
    return line


def _parse_dag_subset_pure(raw: bytes | None) -> tuple[Node, ...] | None:
    """Pure-stdlib parser for `prism.dag/v1` YAML (inline flow and multiline block mappings) compiled via `compile_dag` (P1-15)."""
    if not raw:
        return None
    try:
        lines = raw.decode('utf-8').splitlines()
        doc: dict[str, Any] = {}
        cur_section: str | None = None
        cur_item: dict[str, Any] | None = None
        for raw_line in lines:
            cleaned = _strip_yaml_comment(raw_line).rstrip()
            if not cleaned.strip():
                continue
            indent = len(cleaned) - len(cleaned.lstrip(' '))
            s = cleaned.strip()
            if indent == 0:
                if ':' not in s:
                    return None
                k, v = s.split(':', 1)
                key = k.strip()
                val = v.strip()
                if key == 'schema':
                    doc['schema'] = _parse_yaml_scalar(val)
                    cur_section = None
                    cur_item = None
                elif key in ('nodes', 'edges'):
                    cur_section = key
                    cur_item = None
                    doc[key] = _parse_yaml_scalar(val) if val else []
                else:
                    return None
            elif cur_section in ('nodes', 'edges') and s.startswith('- '):
                body = s[2:].strip()
                if body.startswith('{') and body.endswith('}'):
                    item = _parse_yaml_scalar(body)
                    if not isinstance(item, dict):
                        return None
                    doc[cur_section].append(item)
                    cur_item = None
                elif ':' in body:
                    k, v = body.split(':', 1)
                    cur_item = {k.strip(): _parse_yaml_scalar(v)}
                    doc[cur_section].append(cur_item)
                else:
                    return None
            elif cur_section in ('nodes', 'edges') and cur_item is not None and ':' in s:
                k, v = s.split(':', 1)
                cur_item[k.strip()] = _parse_yaml_scalar(v)
            else:
                return None
        return compile_dag(doc)
    except (UnicodeDecodeError, ValueError, TypeError, KeyError):
        return None


def _transitive_ancestors(dag_nodes: tuple[Node, ...], target: str) -> set[str]:
    by_id = {n.id: n for n in dag_nodes}
    if target not in by_id:
        return set()
    seen: set[str] = set()
    stack = [target]
    while stack:
        cur = stack.pop()
        nd = by_id.get(cur)
        if nd is None:
            continue
        for src, _port in nd.binds:
            if src not in seen and src != target:
                seen.add(src)
                stack.append(src)
        for src, _req in nd.unlocks:
            if src == 'G1_walking_skeleton':
                continue
            if src not in seen and src != target:
                seen.add(src)
                stack.append(src)
    return seen


def _obligation_context_changed(
    ob: dict[str, Any],
    prior_files: dict[str, bytes] | None,
    current_files: dict[str, bytes] | None,
    *,
    prior_dag_nodes: tuple[Node, ...] | None = None,
    current_dag_nodes: tuple[Node, ...] | None = None,
) -> tuple[bool, list[str]]:
    """Return (changed, reasons) checking whether an Epoch 1 closed obligation's target changed in Epoch 2 (E2-24/P1-15/P2-05)."""
    if not prior_files or not current_files:
        return True, ['files_unavailable_for_unchanged_proof']
    reasons: list[str] = []
    node = str(ob.get('node') or '').strip()
    check = str(ob.get('check') or '').strip()
    if not node:
        return True, ['missing_obligation_node']

    prior_contract, pc_err = _strict_json_object(prior_files.get('governance/contract.json'), 'prior.contract')
    cur_contract, cc_err = _strict_json_object(current_files.get('governance/contract.json'), 'current.contract')
    prior_plan, pp_err = _strict_json_object(prior_files.get('governance/plan.json'), 'prior.plan')
    cur_plan, cp_err = _strict_json_object(current_files.get('governance/plan.json'), 'current.plan')
    for err in (pc_err, cc_err, pp_err, cp_err):
        if err is not None:
            reasons.append(err)
    if prior_contract is None or cur_contract is None or prior_plan is None or cur_plan is None:
        return True, reasons

    if digest(prior_contract.get('pdk')) != digest(cur_contract.get('pdk')):
        reasons.append('pdk_changed')
    if prior_files.get('governance/toolchain.json') != current_files.get('governance/toolchain.json'):
        reasons.append('toolchain_changed')

    p_dag = prior_dag_nodes if prior_dag_nodes is not None else _parse_dag_subset_pure(prior_files.get('governance/dag.yaml'))
    c_dag = current_dag_nodes if current_dag_nodes is not None else _parse_dag_subset_pure(current_files.get('governance/dag.yaml'))
    if p_dag is None or c_dag is None:
        reasons.append('dag_unparseable_or_missing')
    elif prior_files.get('governance/dag.yaml') != current_files.get('governance/dag.yaml'):
        reasons.append('dag_changed')

    if digest(prior_plan.get('measurement_tolerances')) != digest(cur_plan.get('measurement_tolerances')):
        reasons.append('measurement_tolerances_changed')

    prior_integ_nodes = set(((prior_plan.get('dag') or {}).get('integration_nodes') or []))
    cur_integ_nodes = set(((cur_plan.get('dag') or {}).get('integration_nodes') or []))
    prior_known_nodes = set((prior_plan.get('atomic_gates') or {}).keys()) | prior_integ_nodes
    cur_known_nodes = set((cur_plan.get('atomic_gates') or {}).keys()) | cur_integ_nodes
    if node not in prior_known_nodes or node not in cur_known_nodes:
        reasons.append(f'unscoped_obligation_node:{node}')

    p_tasks = prior_plan.get('subagent_tasks') or {}
    c_tasks = cur_plan.get('subagent_tasks') or {}
    p_task = p_tasks.get(node) or {}
    c_task = c_tasks.get(node) or {}
    p_scope = list(p_task.get('write_scope') or [])
    c_scope = list(c_task.get('write_scope') or [])
    if p_scope != c_scope:
        reasons.append(f'write_scope_changed:{node}')

    # Full transitive upstream dependency closure from compiled DAGs (P1-15).
    relevant_nodes: set[str] = {node}
    if p_dag is not None:
        relevant_nodes |= _transitive_ancestors(p_dag, node)
    if c_dag is not None:
        relevant_nodes |= _transitive_ancestors(c_dag, node)
    if node in prior_integ_nodes or node in cur_integ_nodes:
        relevant_nodes |= set(p_tasks) | set(c_tasks)

    watched_files: set[str] = set()
    for rel_nid in sorted(relevant_nodes):
        ps_list = list((p_tasks.get(rel_nid) or {}).get('write_scope') or [])
        cs_list = list((c_tasks.get(rel_nid) or {}).get('write_scope') or [])
        if ps_list != cs_list:
            reasons.append(f'upstream_write_scope_changed:{rel_nid}')
        watched_files.update(ps_list)
        watched_files.update(cs_list)
    for rel in sorted(watched_files):
        if prior_files.get(rel) != current_files.get(rel):
            reasons.append(f'design_file_changed:{rel}')

    # Monitor ALL verify/** files unconditionally (RR-06/P1-15): oracle sandbox mounts verify/** without proving
    # that verify/controls/<other_work>/** is unreferenced.
    for k in sorted(set(prior_files) | set(current_files)):
        if not k.startswith('verify/'):
            continue
        if prior_files.get(k) != current_files.get(k):
            reasons.append(f'verify_input_changed:{k}')

    p_gate = (prior_plan.get('atomic_gates') or {}).get(node) or (
        prior_plan.get('integration_gate') if node in prior_integ_nodes else {}
    ) or {}
    c_gate = (cur_plan.get('atomic_gates') or {}).get(node) or (
        cur_plan.get('integration_gate') if node in cur_integ_nodes else {}
    ) or {}
    if digest(p_gate) != digest(c_gate):
        reasons.append(f'gate_changed:{node}')
    if check and check not in (c_gate.get('required_checks') or []):
        reasons.append(f'check_removed:{node}.{check}')
    oracle_cmd = str(p_gate.get('oracle_cmd') or '')
    if oracle_cmd and prior_files.get(oracle_cmd) != current_files.get(oracle_cmd):
        reasons.append(f'oracle_changed:{oracle_cmd}')
    # Compare any design_contract requirements targeting this node/check
    p_reqs = {
        k: v for k, v in ((prior_plan.get('design_contract') or {}).get('requirements') or {}).items()
        if isinstance(v, dict) and v.get('node') == node and (not check or v.get('check') == check)
    }
    c_reqs = {
        k: v for k, v in ((cur_plan.get('design_contract') or {}).get('requirements') or {}).items()
        if isinstance(v, dict) and v.get('node') == node and (not check or v.get('check') == check)
    }
    if digest(p_reqs) != digest(c_reqs):
        reasons.append(f'requirements_changed:{node}')
    return bool(reasons), reasons


def validate_epoch_lineage(
    plan: dict[str, Any] | None,
    *,
    handoff: dict[str, Any] | None = None,
    current_files: dict[str, bytes] | None = None,
    prior_files: dict[str, bytes] | None = None,
    prior_dag_nodes: tuple[Node, ...] | None = None,
    current_dag_nodes: tuple[Node, ...] | None = None,
) -> dict[str, Any]:
    """Validate Epoch 2 lineage, 1-to-1 formal obligation dispositions, and non-promotion rules (Fix 3.3)."""
    pending_checks: list[dict[str, str]] = []
    advisories: list[dict[str, str]] = []
    not_applicable_items: list[dict[str, str]] = []
    major_objections: list[dict[str, Any]] = []
    prior_waivers: list[str] = []
    ai_advisories: list[dict[str, Any]] = []

    if not isinstance(plan, dict) or 'epoch_lineage' not in plan:
        pending_checks.append({
            'code': 'PND-MACRO-EPOCH',
            'scope': 'Governance',
            'category': 'Missing Epoch Lineage',
            'summary': 'Epoch 2 計画に governance/plan.json の epoch_lineage がありません。',
            'resolution': '署名済み Epoch 1 HG2 移行判断に束縛された epoch_lineage を設定してください。',
        })
        return {
            'ok': False,
            'pending_checks': pending_checks,
            'advisories': advisories,
            'not_applicable_obligations': [],
            'major_objections': [],
            'prior_waivers_not_inherited': [],
            'ai_advisories_not_promoted': [],
        }

    try:
        lineage = validate_epoch_lineage_shape(plan['epoch_lineage'])
    except ValueError as exc:
        pending_checks.append({
            'code': 'PND-MACRO-EPOCH',
            'scope': 'Governance',
            'category': 'Invalid Epoch Lineage',
            'summary': f'epoch_lineage が不正です: {exc}',
            'resolution': '正しい prism.epoch-lineage/v1 構造を設定してください。',
        })
        return {
            'ok': False,
            'pending_checks': pending_checks,
            'advisories': advisories,
            'not_applicable_obligations': [],
            'major_objections': [],
            'prior_owner_assumptions': [],
            'prior_waivers_not_inherited': [],
            'ai_advisories_not_promoted': [],
        }

    if not isinstance(handoff, dict) or handoff.get('schema') != EPOCH_HANDOFF_SCHEMA:
        pending_checks.append({
            'code': 'PND-EPOCH-HANDOFF',
            'scope': 'Governance',
            'category': 'Missing Prior-Epoch Handoff',
            'summary': '認証済み前世代引継ぎ証書（epoch_handoff.json）が未提供です。',
            'resolution': 'prism epoch-transition で出力した epoch_handoff.json を --epoch-handoff に指定してください。',
        })
        return {
            'ok': False,
            'pending_checks': pending_checks,
            'advisories': advisories,
            'not_applicable_obligations': [],
            'major_objections': [],
            'prior_owner_assumptions': [],
            'prior_waivers_not_inherited': [],
            'ai_advisories_not_promoted': [],
        }

    # Verify cryptographic binding between plan.epoch_lineage and authenticated handoff
    for lkey, hkey in (
        ('parent_hg2_ballot_sha256', 'source_ballot_sha256'),
        ('parent_hg2_manifest_sha256', 'source_manifest_sha256'),
        ('prior_frozen_commit', 'prior_frozen_commit'),
        ('prior_plan_sha256', 'prior_plan_sha256'),
        ('prior_contract_sha256', 'prior_contract_sha256'),
    ):
        if lineage[lkey] != handoff.get(hkey):
            pending_checks.append({
                'code': 'PND-EPOCH-HANDOFF-BINDING',
                'scope': 'Governance',
                'category': 'Epoch Lineage Binding Mismatch',
                'summary': f'epoch_lineage.{lkey} が認証済み epoch_handoff.{hkey} と一致しません。',
                'resolution': '同一の署名済み Epoch 1 HG2 移行判断から生成された引継ぎ情報を使用してください。',
            })

    if handoff.get('can_release') is not False or handoff.get('can_tapeout') is not False:
        pending_checks.append({
            'code': 'PND-EPOCH-HANDOFF-BINDING',
            'scope': 'Governance',
            'category': 'Invalid Handoff Authority',
            'summary': '前世代引継ぎ証書にリリース権限またはテープアウト権限が混入しています。',
            'resolution': 'prism epoch-transition で再生成してください。',
        })

    # 1. Formal obligations: mandatory 1-to-1 disposition (E2-07 & E2-24).
    formal_obs = handoff.get('formal_obligations') or []
    formal_by_id = {str(ob['obligation_id']): ob for ob in formal_obs if isinstance(ob, dict) and ob.get('obligation_id')}
    disp_by_id = {row['obligation_id']: row for row in lineage['obligation_dispositions']}
    new_obligations = {
        str(o.get('id')) for o in ((plan.get('design_contract') or {}).get('obligations') or [])
        if isinstance(o, dict) and o.get('id')
    }

    missing_obs = sorted(set(formal_by_id) - set(disp_by_id))
    extra_obs = sorted(set(disp_by_id) - set(formal_by_id))
    if missing_obs:
        pending_checks.append({
            'code': 'PND-EPOCH-OBLIGATION',
            'scope': 'Verification',
            'category': 'Unaccounted Prior-Epoch Obligations',
            'summary': f'前世代の正式検証義務が未整理です: {", ".join(missing_obs)}',
            'resolution': '全正式義務に carried / redefined / verified_unchanged / not_applicable を明記してください。',
        })
    if extra_obs:
        pending_checks.append({
            'code': 'PND-EPOCH-OBLIGATION',
            'scope': 'Verification',
            'category': 'Unknown Prior-Epoch Obligation IDs',
            'summary': f'前世代に存在しない検証義務 ID が指定されています: {", ".join(extra_obs)}',
            'resolution': 'epoch_handoff.json の formal_obligations と一致させてください。',
        })

    for oid in sorted(set(formal_by_id) & set(disp_by_id)):
        ob = formal_by_id[oid]
        row = disp_by_id[oid]
        actual_prior = 'closed' if ob.get('prior_status') == 'closed' else 'unclosed'
        if row['prior_status'] != actual_prior:
            pending_checks.append({
                'code': 'PND-EPOCH-OBLIGATION',
                'scope': 'Verification',
                'category': 'Mismatched Prior Obligation Status',
                'summary': f'検証義務 {oid} の prior_status ({row["prior_status"]}) が前世代実績 ({actual_prior}) と不一致です。',
                'resolution': 'epoch_handoff.json の実績に一致させてください。',
            })
        disp = row['disposition']
        if disp in ('carried', 'redefined'):
            tid = str(row.get('target_obligation_id') or '')
            if tid not in new_obligations and f'contract:{tid}' not in new_obligations:
                pending_checks.append({
                    'code': 'PND-EPOCH-OBLIGATION',
                    'scope': 'Verification',
                    'category': 'Missing Target Obligation',
                    'summary': f'検証義務 {oid} ({disp}) の移行先 {tid!r} が Epoch 2 design_contract.obligations に存在しません。',
                    'resolution': 'Epoch 2 の design_contract.obligations に対象義務を登録してください。',
                })
        elif disp == 'verified_unchanged':
            if actual_prior != 'closed':
                pending_checks.append({
                    'code': 'PND-EPOCH-OBLIGATION-STALE',
                    'scope': 'Verification',
                    'category': 'Unclosed Obligation Marked Unchanged',
                    'summary': f'前世代で未解消の検証義務 {oid} は verified_unchanged にできません。',
                    'resolution': 'carried または redefined として再検証するか、設計変更により対象外であれば理由付きで not_applicable にしてください。',
                })
            else:
                changed, reasons = _obligation_context_changed(
                    ob, prior_files, current_files,
                    prior_dag_nodes=prior_dag_nodes, current_dag_nodes=current_dag_nodes,
                )
                if changed:
                    pending_checks.append({
                        'code': 'PND-EPOCH-OBLIGATION-STALE',
                        'scope': 'Verification',
                        'category': 'Closed Obligation Target Changed (E2-24)',
                        'summary': f'検証義務 {oid} は前世代で解消済みですが、対象回路・条件・PDKが変更されています ({", ".join(reasons[:4])})。',
                        'resolution': 'verified_unchanged を取り下げ、carried / redefined で新世代の再検証に登録してください。',
                    })
        elif disp == 'not_applicable':
            not_applicable_items.append({
                'obligation_id': oid,
                'rationale': str(row.get('rationale') or ''),
                'prior_status': actual_prior,
            })

    # 3. Prior waivers are NEVER auto-inherited (E2-06); surface as advisory reference only.
    prior_waivers = [str(w) for w in (handoff.get('accepted_waivers') or []) if str(w)]
    if prior_waivers:
        advisories.append({
            'code': 'ADV-EPOCH-WAIVERS-RESET',
            'scope': 'Governance',
            'category': 'Prior-Epoch Waivers Not Inherited',
            'summary': f'前世代の Waiver ({", ".join(prior_waivers)}) は自動継承されません。',
        })

    # 4. Major objections stay visible verbatim for human review, NEVER auto-promoted to hard_blockers.
    major_objections = [dict(x) for x in (handoff.get('major_objections') or []) if isinstance(x, dict)]
    if major_objections:
        advisories.append({
            'code': 'ADV-EPOCH-PRIOR-OBJECTIONS',
            'scope': 'PeerReview',
            'category': 'Prior-Epoch Major Objections Re-presented',
            'summary': f'前世代の重大技術的異議 {len(major_objections)} 件を HG1 審査書で再提示します（自動停止には昇格しません）。',
        })

    # 5. Prior owner-accepted assumptions stay visible as reference ONLY — NEVER auto-approved in Epoch 2 (RR-07/P1-16).
    raw_oa = handoff.get('prior_owner_assumptions')
    prior_owner_assumptions: list[dict[str, Any]] = []
    if raw_oa is not None:
        if not isinstance(raw_oa, list) or any(not isinstance(x, dict) for x in raw_oa):
            pending_checks.append({
                'code': 'PND-EPOCH-HANDOFF-BINDING',
                'scope': 'Governance',
                'category': 'Invalid Prior Owner Assumptions',
                'summary': 'epoch_handoff.prior_owner_assumptions の形式が不正です。',
                'resolution': 'prism epoch-transition で再生成してください。',
            })
        else:
            prior_owner_assumptions = [dict(x) for x in raw_oa]
    if prior_owner_assumptions:
        advisories.append({
            'code': 'ADV-EPOCH-PRIOR-ASSUMPTIONS',
            'scope': 'Governance',
            'category': 'Prior-Epoch Owner Assumptions Re-presented',
            'summary': f'前世代の本人受容前提 {len(prior_owner_assumptions)} 件を HG1 審査書で参考再提示します（新世代では自動承認されません）。',
        })

    # 6. AI advisories are informational ONLY — NEVER promoted to obligations or pending_checks (E2-23).
    ai_advisories = [dict(x) for x in (handoff.get('ai_advisories') or []) if isinstance(x, dict)]

    return {
        'ok': not pending_checks,
        'pending_checks': pending_checks,
        'advisories': advisories,
        'not_applicable_obligations': not_applicable_items,
        'major_objections': major_objections,
        'prior_owner_assumptions': prior_owner_assumptions,
        'prior_waivers_not_inherited': prior_waivers,
        'ai_advisories_not_promoted': ai_advisories,
    }


def summarize_cross_epoch_contract_diff(
    prior_files: dict[str, bytes],
    current_files: dict[str, bytes],
) -> dict[str, Any]:
    """Compare Epoch 1 frozen files vs Epoch 2 candidate files (EP-05, E2-08, E2-16, P2-05)."""
    prior_contract, pc_err = _strict_json_object(prior_files.get('governance/contract.json'), 'prior.contract')
    cur_contract, cc_err = _strict_json_object(current_files.get('governance/contract.json'), 'current.contract')
    prior_plan, pp_err = _strict_json_object(prior_files.get('governance/plan.json'), 'prior.plan')
    cur_plan, cp_err = _strict_json_object(current_files.get('governance/plan.json'), 'current.plan')
    for err in (pc_err, cc_err, pp_err, cp_err):
        if err is not None:
            raise ValueError(f'cross-epoch diff requires valid float-free JSON inputs: {err}')
    assert prior_contract is not None and cur_contract is not None
    assert prior_plan is not None and cur_plan is not None

    prior_pdk = prior_contract.get('pdk')
    cur_pdk = cur_contract.get('pdk')
    pdk_changed = digest(prior_pdk) != digest(cur_pdk)
    toolchain_changed = prior_files.get('governance/toolchain.json') != current_files.get('governance/toolchain.json')

    dc_changes: list[dict[str, Any]] = []
    relaxations: list[dict[str, Any]] = []
    raw_pdc = prior_plan.get('design_contract')
    raw_cdc = cur_plan.get('design_contract')
    prior_dc: dict[str, Any] = raw_pdc if isinstance(raw_pdc, dict) else {}
    cur_dc: dict[str, Any] = raw_cdc if isinstance(raw_cdc, dict) else {}
    if prior_dc or cur_dc:
        for path, kind, before, after in classify_contract_changes(prior_dc, cur_dc):
            row = {'path': path, 'kind': kind, 'before': before, 'after': after}
            dc_changes.append(row)
            if kind in ('relaxed', 'review'):
                relaxations.append(row)

    # Tolerance widening check
    raw_ptol = prior_plan.get('measurement_tolerances')
    raw_ctol = cur_plan.get('measurement_tolerances')
    p_tol: dict[str, Any] = raw_ptol if isinstance(raw_ptol, dict) else {}
    c_tol: dict[str, Any] = raw_ctol if isinstance(raw_ctol, dict) else {}
    for key in sorted(set(p_tol) | set(c_tol)):
        pv, cv = p_tol.get(key, 0), c_tol.get(key, 0)
        if type(pv) is int and type(cv) is int and cv > pv:
            row = {'path': f'measurement_tolerances.{key}', 'kind': 'relaxed', 'before': pv, 'after': cv}
            dc_changes.append(row)
            relaxations.append(row)

    pre_diff = compute_pre_hg1_condition_diff(prior_files, current_files)
    comparable = (not pdk_changed) and (not toolchain_changed) and (not any(
        r['kind'] in ('relaxed', 'review') and (
            r['path'].endswith('.calculation') or r['path'].endswith('.window') or r['path'].endswith('.stimulus')
        ) for r in dc_changes
    ))

    return {
        'schema': 'prism.cross-epoch-diff/v1',
        'pdk_changed': pdk_changed,
        'prior_pdk': prior_pdk,
        'current_pdk': cur_pdk,
        'toolchain_changed': toolchain_changed,
        'comparable_metrics': comparable,
        'prior_measurements_status': 'reference_only_incomparable' if not comparable else 'reference_only',
        'design_contract_changes': dc_changes,
        'relaxations': relaxations,
        'has_relaxations': bool(relaxations or pre_diff.get('relaxation_detected')),
        'pre_hg1_diff_summary': {
            'relaxation_count': int(pre_diff.get('relaxation_count') or 0),
            'has_relaxation': bool(pre_diff.get('relaxation_detected')),
        },
    }


def verify_epoch_lineage_bindings(
    lineage: dict[str, Any],
    *,
    parent_hg2_ballot_sha256: str,
    parent_hg2_manifest_sha256: str,
    prior_frozen_commit: str,
    prior_plan_sha256: str,
    prior_contract_sha256: str,
) -> None:
    """Verify all 5 cryptographic Epoch 1 -> 2 lineage bindings (P1-20)."""
    for lkey, expected in (
        ('parent_hg2_ballot_sha256', parent_hg2_ballot_sha256),
        ('parent_hg2_manifest_sha256', parent_hg2_manifest_sha256),
        ('prior_frozen_commit', prior_frozen_commit),
        ('prior_plan_sha256', prior_plan_sha256),
        ('prior_contract_sha256', prior_contract_sha256),
    ):
        if lineage.get(lkey) != expected:
            raise ValueError(
                f'Epoch lineage disagrees with signed transition certificate and retired Epoch 1 state ({lkey})'
            )


def validate_epoch_transition_cert(
    cert: dict[str, Any],
    *,
    expected_repo_id: int,
    expected_from_epoch: int,
    expected_to_epoch: int,
    expected_frozen_commit: str,
    expected_plan_sha256: str,
    expected_contract_sha256: str | None = None,
) -> None:
    """Validate public owner-signed Epoch transition certificate used by CI PR classification."""
    if not isinstance(cert, dict):
        raise ValueError('epoch transition certificate must be an object')
    allowed = {
        'schema',
        'repository_id',
        'from_epoch',
        'to_epoch',
        'retired_frozen_commit',
        'retired_plan_sha256',
        'parent_hg2_ballot_sha256',
        'parent_hg2_manifest_sha256',
        'issued_at',
    }
    if 'retired_contract_sha256' in cert:
        allowed.add('retired_contract_sha256')
    fields(cert, allowed, 'epoch transition certificate')
    if cert['schema'] != EPOCH_TRANSITION_CERT_SCHEMA:
        raise ValueError('unsupported epoch transition certificate schema')
    if (
        cert['repository_id'] != expected_repo_id
        or cert['from_epoch'] != expected_from_epoch
        or cert['to_epoch'] != expected_to_epoch
        or commit_sha(cert['retired_frozen_commit']) != commit_sha(expected_frozen_commit)
        or hex_digest(cert['retired_plan_sha256'], 'retired_plan_sha256') != expected_plan_sha256
    ):
        raise ValueError('epoch transition certificate does not match retired Epoch state')
    if expected_contract_sha256 is not None and 'retired_contract_sha256' in cert:
        if hex_digest(cert['retired_contract_sha256'], 'retired_contract_sha256') != expected_contract_sha256:
            raise ValueError('epoch transition certificate retired_contract_sha256 mismatch')
    hex_digest(cert['parent_hg2_ballot_sha256'], 'parent_hg2_ballot_sha256')
    hex_digest(cert['parent_hg2_manifest_sha256'], 'parent_hg2_manifest_sha256')
    if type(cert['issued_at']) is not int or cert['issued_at'] <= 0:
        raise ValueError('invalid epoch transition certificate issued_at')
