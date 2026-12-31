"""Pure generic-chip Epoch 1 -> 2 transition, EarlyPivot witness, and lineage policy kernel.

Zero I/O, zero floats in canonical outputs, zero hardcoded PDK identifiers.
"""
import json
import re
from typing import Any

from .canonical import commit_sha, digest, fields, hex_digest
from .contract_changes import classify as classify_contract_changes
from .design_contract import _margin, statistics
from .obligations import archive_matches, document_matches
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
_TOOL_ERROR_MARKERS = ('error', 'timeout', 'crash', 'aborted', 'nonconverged', 'non-converged', 'unconverged', 'parse_error', 'exception')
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


def _has_infra_disqualifier(layer0_ci: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if layer0_ci.get('hg1_freeze_intact') is not True:
        reasons.append('hg1_freeze_not_intact')
    if layer0_ci.get('diagnostic_reused_receipts'):
        reasons.append('diagnostic_reused_receipts')
    for blk in layer0_ci.get('hard_blockers') or []:
        btxt = str(blk)
        blow = btxt.lower()
        if any(btxt.startswith(pref) or pref in btxt for pref in _INFRA_BLOCKER_PREFIXES):
            reasons.append(btxt[:160])
        elif ':binding_' in blow or 'binding mismatch' in blow or 'oracle_bug' in blow:
            reasons.append(btxt[:160])
        elif 'pex_policy: parse_error' in blow or 'pex_policy: duplicate .subckt' in blow:
            reasons.append(btxt[:160])
    re_ev = layer0_ci.get('review_evidence') or {}
    pex_diag = re_ev.get('pex_diagnostics') or {}
    if isinstance(pex_diag, dict) and pex_diag.get('parse_errors'):
        reasons.append('pex_parse_errors')
    for node in layer0_ci.get('nodes') or []:
        if not isinstance(node, dict):
            continue
        for stage in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim'):
            val = str(node.get(stage) or '').lower()
            if any(tok in val for tok in _TOOL_ERROR_MARKERS):
                reasons.append(f'tool_error:{node.get("id")}.{stage}')
    return reasons


def _extract_contract_requirement_witnesses(
    layer0_ci: dict[str, Any],
    *,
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
    pseudo_report = {
        'frozen_commit': re_ev.get('frozen_commit'),
        'candidate_commit': '',
        'plan_sha256': '',
        'oracle_tree_sha256': '',
        'artifact_manifest_sha256': archive_sha,
    }
    if isinstance(archive, dict):
        for k in ('frozen_commit', 'candidate_commit', 'plan_sha256', 'oracle_tree_sha256'):
            if isinstance(archive.get(k), str):
                pseudo_report[k] = archive[k]
    archive_ok = isinstance(archive, dict) and archive_matches(archive, pseudo_report, archive_sha)
    for rid, rule in sorted(reqs.items()):
        if not isinstance(rule, dict):
            continue
        node = str(rule.get('node') or '')
        doc = docs.get(node)
        if not isinstance(doc, dict) or not document_matches(doc, node, pseudo_report):
            unassessed.append(f'requirement:{rid}')
            continue
        rows = (doc.get('requirements') or {}).get(rid)
        if not isinstance(rows, dict):
            unassessed.append(f'requirement:{rid}')
            continue
        rule_sha = digest(rule)
        for cid, point in sorted((rule.get('conditions') or {}).items()):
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
            if not archive_ok:
                unassessed.append(f'requirement:{rid}.{cid}:archive_unverified')
                continue
            # Verify raw evidence file exists and matches the archived SHA.
            arch_files = ((archive.get('nodes') or {}).get(node) or {}).get('files') or {} if isinstance(archive, dict) else {}
            fname = str(row.get('file') or '')
            fsha = str(row.get('sha256') or '')
            meta = arch_files.get(fname) if isinstance(arch_files, dict) else None
            if not (isinstance(meta, dict) and meta.get('sha256') == fsha and meta.get('bytes', 0) > 0):
                # Fallback check via measured_file shape if present in review_doc
                unassessed.append(f'requirement:{rid}.{cid}:unarchived')
                continue
            try:
                margin = statistics(rule, row.get('samples')) if 'mc' in rule else _margin(rule, row.get('value'))
            except (ValueError, KeyError, TypeError):
                unassessed.append(f'requirement:{rid}.{cid}:invalid_sample')
                continue
            if margin < 0:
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

    # 1. Validated design_contract requirement violations (strict valid=True + archive SHA check)
    _extract_contract_requirement_witnesses(
        layer0_ci, witnesses=witnesses, unassessed=unassessed, disqualifiers=disqualifiers,
    )

    # 2. Must checks (exact measured 'Fail' or integer physical-budget violation; excludes errors/timeouts/missing)
    node_error_set: set[str] = set()
    for blk in layer0_ci.get('hard_blockers') or []:
        btxt = str(blk)
        blow = btxt.lower()
        if any(tok in blow for tok in _TOOL_ERROR_MARKERS) and ':' in btxt:
            node_error_set.add(btxt.split(':', 1)[0].strip())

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
        if meas_low in _UNMEASURED_MARKERS or any(tok in meas_low for tok in _UNMEASURED_MARKERS):
            unassessed.append(f'{cid}.{metric}')
            continue
        if any(tok in meas_low for tok in _TOOL_ERROR_MARKERS):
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


def _json_from_bytes(raw: bytes | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        doc = json.loads(raw.decode('utf-8'))
        return doc if isinstance(doc, dict) else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _obligation_context_changed(
    ob: dict[str, Any],
    prior_files: dict[str, bytes] | None,
    current_files: dict[str, bytes] | None,
) -> tuple[bool, list[str]]:
    """Return (changed, reasons) checking whether an Epoch 1 closed obligation's target changed in Epoch 2 (E2-24)."""
    if not prior_files or not current_files:
        return True, ['files_unavailable_for_unchanged_proof']
    reasons: list[str] = []
    node = str(ob.get('node') or '').strip()
    check = str(ob.get('check') or '').strip()
    if not node:
        return True, ['missing_obligation_node']

    prior_contract = _json_from_bytes(prior_files.get('governance/contract.json'))
    cur_contract = _json_from_bytes(current_files.get('governance/contract.json'))
    if digest(prior_contract.get('pdk')) != digest(cur_contract.get('pdk')):
        reasons.append('pdk_changed')
    if prior_files.get('governance/toolchain.json') != current_files.get('governance/toolchain.json'):
        reasons.append('toolchain_changed')
    if prior_files.get('governance/dag.yaml') != current_files.get('governance/dag.yaml'):
        reasons.append('dag_changed')

    prior_plan = _json_from_bytes(prior_files.get('governance/plan.json'))
    cur_plan = _json_from_bytes(current_files.get('governance/plan.json'))
    if digest(prior_plan.get('measurement_tolerances')) != digest(cur_plan.get('measurement_tolerances')):
        reasons.append('measurement_tolerances_changed')

    prior_verify = {
        k: prior_files.get(k) for k in sorted(set(prior_files) | set(current_files))
        if k.startswith('verify/') and not k.startswith('verify/fixtures/')
    }
    cur_verify = {
        k: current_files.get(k) for k in sorted(set(prior_files) | set(current_files))
        if k.startswith('verify/') and not k.startswith('verify/fixtures/')
    }
    if prior_verify != cur_verify:
        reasons.append('verify_runtime_changed')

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
    watched_files = set(p_scope) | set(c_scope)
    if node in prior_integ_nodes or node in cur_integ_nodes:
        for task_map in (p_tasks, c_tasks):
            for t in task_map.values():
                if isinstance(t, dict):
                    watched_files.update(t.get('write_scope') or [])
    else:
        dag_text = (prior_files.get('governance/dag.yaml') or b'').decode('utf-8', errors='replace')
        for other_id in sorted((set(p_tasks) | set(c_tasks)) - {node}):
            if other_id in dag_text and f'to: {node}' in dag_text:
                for line in dag_text.splitlines():
                    if f'from: {other_id}' in line and f'to: {node}' in line:
                        watched_files.update((p_tasks.get(other_id) or {}).get('write_scope') or [])
                        watched_files.update((c_tasks.get(other_id) or {}).get('write_scope') or [])
    for rel in sorted(watched_files):
        if prior_files.get(rel) != current_files.get(rel):
            reasons.append(f'design_file_changed:{rel}')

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
                changed, reasons = _obligation_context_changed(ob, prior_files, current_files)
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

    # 6. AI advisories are informational ONLY — NEVER promoted to obligations or pending_checks (E2-23).
    ai_advisories = [dict(x) for x in (handoff.get('ai_advisories') or []) if isinstance(x, dict)]

    return {
        'ok': not pending_checks,
        'pending_checks': pending_checks,
        'advisories': advisories,
        'not_applicable_obligations': not_applicable_items,
        'major_objections': major_objections,
        'prior_waivers_not_inherited': prior_waivers,
        'ai_advisories_not_promoted': ai_advisories,
    }


def summarize_cross_epoch_contract_diff(
    prior_files: dict[str, bytes],
    current_files: dict[str, bytes],
) -> dict[str, Any]:
    """Compare Epoch 1 frozen files vs Epoch 2 candidate files (EP-05, E2-08, E2-16)."""
    prior_contract = _json_from_bytes(prior_files.get('governance/contract.json'))
    cur_contract = _json_from_bytes(current_files.get('governance/contract.json'))
    prior_plan = _json_from_bytes(prior_files.get('governance/plan.json'))
    cur_plan = _json_from_bytes(current_files.get('governance/plan.json'))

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


def validate_epoch_transition_cert(
    cert: dict[str, Any],
    *,
    expected_repo_id: int,
    expected_from_epoch: int,
    expected_to_epoch: int,
    expected_frozen_commit: str,
    expected_plan_sha256: str,
) -> None:
    """Validate public owner-signed Epoch transition certificate used by CI PR classification."""
    if not isinstance(cert, dict):
        raise ValueError('epoch transition certificate must be an object')
    fields(
        cert,
        {
            'schema',
            'repository_id',
            'from_epoch',
            'to_epoch',
            'retired_frozen_commit',
            'retired_plan_sha256',
            'parent_hg2_ballot_sha256',
            'parent_hg2_manifest_sha256',
            'issued_at',
        },
        'epoch transition certificate',
    )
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
    hex_digest(cert['parent_hg2_ballot_sha256'], 'parent_hg2_ballot_sha256')
    hex_digest(cert['parent_hg2_manifest_sha256'], 'parent_hg2_manifest_sha256')
    if type(cert['issued_at']) is not int or cert['issued_at'] <= 0:
        raise ValueError('invalid epoch transition certificate issued_at')
