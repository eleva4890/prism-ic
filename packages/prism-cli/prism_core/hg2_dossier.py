"""General-purpose 3-layer HG2 kernel (Layer 0 Fact -> Layer 1 Reviewer Audit -> Layer 2 Human Decision).

Pure validation and decision logic only. Never stores approval state inside the chip repository
and delegates final effect evaluation to the Lean-verified `prism_core.decision.effect` kernel.
"""
import re

from . import assurance, decision
from .analysis import text, vendor
from .canonical import digest, fields, hex_digest

MANIFEST_SCHEMA = 'prism.hg2-manifest/v1'
AUDIT_SCHEMA = 'prism.hg2-reviewer-audit/v1'
APPROVAL_AUTHORITY = 'external_hg2_webauthn_ledger'

VERDICTS = ('PASS_TO_HUMAN', 'ESCALATE_WITH_WAIVERS', 'BLOCK')
SEVERITIES = ('P0', 'P1', 'P2', 'P3')
WAIVER_ASSESSMENTS = ('ACCEPTABLE', 'ACCEPTABLE_WITH_CAUTION', 'REJECT_RECOMMENDED')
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
    if s in ('N/A', 'NA', '0') or s.startswith(('PASS', 'CLEAN', 'MATCH', 'OK')):
        return 'PASS'
    return 'PENDING'


def validate_layer0(layer0):
    """Verify Layer-0 deterministic CI facts and recompute fail-closed all_can_tapeout."""
    fields(
        layer0,
        {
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
        },
        'hg2 layer0',
    )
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
    for key, val in arts.items():
        hex_digest(val, f'tapeout_artifacts.{key}')

    nodes = layer0['nodes']
    if not isinstance(nodes, list) or not nodes:
        raise ValueError('layer0.nodes must be a non-empty list')
    seen_nodes = set()
    for row in nodes:
        fields(row, {'id', 'node_type', 'formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim', 'can_tapeout'}, 'layer0.node')
        nid = _check_id(row['id'], 'layer0.node.id')
        if nid in seen_nodes:
            raise ValueError(f'duplicate node in layer0: {nid}')
        seen_nodes.add(nid)
        for key in ('node_type', 'formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim'):
            text(row[key], f'layer0.node.{key}')
        if type(row['can_tapeout']) is not bool:
            raise ValueError('layer0.node.can_tapeout must be bool')
        if row['can_tapeout']:
            bad = [
                f'{k}={row[k]}'
                for k in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim')
                if stage_status(row[k]) != 'PASS'
            ]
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

    budget = layer0['budget_accounting']
    fields(
        budget,
        {'hard_cap_usd_cents', 'spent_usd_cents', 'max_cpu_minutes', 'spent_cpu_minutes', 'attempts_used', 'max_attempts'},
        'layer0.budget_accounting',
    )
    _nonneg_int(budget['hard_cap_usd_cents'], 'budget.hard_cap_usd_cents')
    _nonneg_int(budget['spent_usd_cents'], 'budget.spent_usd_cents')
    _pos_int(budget['max_cpu_minutes'], 'budget.max_cpu_minutes')
    _nonneg_int(budget['spent_cpu_minutes'], 'budget.spent_cpu_minutes')
    _nonneg_int(budget['attempts_used'], 'budget.attempts_used')
    _pos_int(budget['max_attempts'], 'budget.max_attempts')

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
        and not blockers
        and all(n['can_tapeout'] for n in nodes)
        and all(c['passed'] for c in checks)
    )
    if layer0['all_can_tapeout'] != computed:
        raise ValueError('layer0.all_can_tapeout disagrees with node/must/blocker facts')
    return computed


def validate_reviewer_audit(audit, models, layer0):
    """Verify Layer-1 independent cross-vendor Reviewer audit and enforce asymmetric Veto rules."""
    expected_reviewer = assurance.independent_reviewer(models)
    fields(
        audit,
        {
            'schema',
            'candidate_id',
            'reviewer_model',
            'verdict',
            'integrity_checks',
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
        if row['reviewer_assessment'] not in WAIVER_ASSESSMENTS:
            raise ValueError(f'invalid reviewer_assessment for {wid}')

    findings = audit['findings']
    if not isinstance(findings, list):
        raise ValueError('audit.findings must be a list')
    finding_ids = set()
    p0_ids, p1_ids = [], []
    for row in findings:
        fields(row, {'id', 'severity', 'node', 'category', 'evidence_ref', 'summary', 'waiver_id'}, 'audit.finding')
        fid = _check_id(row['id'], 'audit.finding.id')
        if fid in finding_ids:
            raise ValueError(f'duplicate finding id: {fid}')
        finding_ids.add(fid)
        if row['severity'] not in SEVERITIES:
            raise ValueError(f'invalid severity for {fid}')
        for key in ('node', 'category', 'evidence_ref', 'summary'):
            text(row[key], f'audit.finding.{key}')
        wid = row['waiver_id']
        if wid is not None and wid not in waiver_ids:
            raise ValueError(f'finding {fid} references unknown waiver {wid}')
        if row['severity'] == 'P0':
            p0_ids.append(fid)
        elif row['severity'] == 'P1':
            if wid is None:
                raise ValueError(f'P1 finding {fid} must reference a waiver_id')
            p1_ids.append(fid)

    layer0_ok = layer0['all_can_tapeout']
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
        'waiver_ids': sorted(waiver_ids),
        'audit_sha256': digest(audit),
    }


def build_manifest(layer0, audit, models):
    """Build Canonical JSON hg2_manifest (prism.hg2-manifest/v1) with zero in-repo approval state."""
    layer0_ok = validate_layer0(layer0)
    summary = validate_reviewer_audit(audit, models, layer0)
    excluded = sorted({v for v in (vendor(models['prism-architect']), vendor(models['prism-builder'])) if v})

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
    elif audit['verdict'] == 'BLOCK':
        escalation_state = 'BLOCKED_REVIEWER'
    elif audit['verdict'] == 'ESCALATE_WITH_WAIVERS':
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
        },
        'layer1_reviewer': {
            'model_id': audit['reviewer_model'],
            'reviewer_vendor': vendor(audit['reviewer_model']),
            'builder_vendors_excluded': excluded,
            'verdict': audit['verdict'],
            'p0_count': len(summary['p0_ids']),
            'p1_count': len(summary['p1_ids']),
            'p0_ids': summary['p0_ids'],
            'audit_sha256': summary['audit_sha256'],
        },
        'required_waiver_ids': summary['waiver_ids'],
        'escalation_state': escalation_state,
    }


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

    if lean_choice == 'Ship':
        # Layer-0 Hard Fail is never waivable or overridable (enforces HG2.lean `blocked`).
        if not layer0_ok:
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
            ready = accepted == required_waivers
    else:
        # NextEpoch (SCRAP_AND_REBUILD) requires Layer-0 ready; EarlyPivot (ECO_ROLLBACK_TO_HG1) requires !ready && pivot.
        ready = layer0_ok

    resolved = decision.effect(lean_choice, ready, bool(pivot_counterexample), verified_hardware_signature)
    return {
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


def _classify_check_stage(check_name):
    """Deterministically bucket a check ID into one of the 5 Layer-0 node signoff stages."""
    low = str(check_name).lower()
    if 'drc' in low:
        return 'drc'
    if 'lvs' in low:
        return 'lvs'
    if any(tok in low for tok in ('pex', 'post', 'sta', 'timing', 'em', 'ir', 'signoff')):
        return 'pex_post_sim'
    if any(tok in low for tok in ('formal', 'lint', 'erc', 'lec')):
        return 'formal'
    return 'pre_sim'


def _summarize_stage_buckets(required_checks, measured_checks):
    buckets: dict[str, list[str]] = {'formal': [], 'pre_sim': [], 'drc': [], 'lvs': [], 'pex_post_sim': []}
    for chk in required_checks:
        buckets[_classify_check_stage(chk)].append(chk)
    out = {}
    for stage, names in buckets.items():
        if not names:
            out[stage] = 'N/A'
            continue
        failed = [n for n in names if measured_checks.get(n) == 'Fail']
        missing = [n for n in names if n not in measured_checks]
        if failed:
            out[stage] = f'FAIL ({", ".join(failed)})'
        elif missing:
            out[stage] = f'PENDING ({", ".join(missing)})'
        else:
            out[stage] = 'PASS'
    return out


def _resolve_artifact_sha(preferred_keys, sources, fallback_payload):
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
    return digest(fallback_payload)


def build_chip_layer0_signoff(
    *,
    dag_report,
    hg1_manifest,
    plan,
    budget,
    candidate_id,
    official_ci_run_id,
    artifact_manifest=None,
    spent_usd_cents=0,
    spent_cpu_minutes=0,
    attempts_used=None,
    fallback_archive_refs=(),
    visuals=(),
):
    """Deterministically convert verified `oracle-dag` output into a Layer-0 HG2 signoff JSON (F-19)."""
    if not isinstance(dag_report, dict) or not isinstance(hg1_manifest, dict):
        raise ValueError('expected dag_report and hg1_manifest objects')
    if hg1_manifest.get('schema') != 'prism.hg1-manifest/v1':
        raise ValueError('expected prism.hg1-manifest/v1 for hg1_manifest')
    _check_id(candidate_id, 'candidate_id')
    text(official_ci_run_id, 'official_ci_run_id')
    _nonneg_int(spent_usd_cents, 'spent_usd_cents')
    _nonneg_int(spent_cpu_minutes, 'spent_cpu_minutes')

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

        stages = _summarize_stage_buckets(gate_cfg['required_checks'], measured_checks)
        node_valid = d_node.get('status') == 'Valid' and wid not in failed_works
        can_to = bool(node_valid and all(stage_status(stages[k]) == 'PASS' for k in stages))
        layer0_nodes.append({
            'id': wid,
            'node_type': 'work',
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

    b_node = dag_nodes.get('A_budget_check')
    if isinstance(b_node, dict):
        b_ok = b_node.get('status') == 'Valid' and b_node.get('verdict') == 'Pass'
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]
        must_checks.append({
            'contract_id': 'A_budget_check',
            'metric': 'chip_budget_conservation',
            'must_limit': 'Pass',
            'worst_measured': str(b_node.get('verdict') or b_node.get('status') or 'Pending'),
            'worst_corner': 'chip_total',
            'margin': 'PASS' if b_ok else (', '.join(b_reasons) or 'PENDING'),
            'passed': b_ok,
            'ci_ref': f'{official_ci_run_id}#A_budget_check',
        })
        if b_node.get('verdict') == 'Fail':
            hard_blockers.append(f'A_budget_check failed: {", ".join(b_reasons) or "budget_over"}')

    ig_cfg = plan.get('integration_gate') if isinstance(plan.get('integration_gate'), dict) else None
    for iid in list((plan.get('dag') or {}).get('integration_nodes') or []):
        d_node = dag_nodes.get(iid) or {}
        i_res = integ_results.get(iid) or {}
        if ig_cfg is not None and i_res:
            i_meas = i_res.get('measurement') or {}
            raw_i_checks = i_meas.get('checks')
            i_checks: dict = raw_i_checks if isinstance(raw_i_checks, dict) else {}
            i_corners = ','.join(str(c) for c in (i_meas.get('corners') or ig_cfg['corners']))
            stages = _summarize_stage_buckets(ig_cfg['required_checks'], i_checks)
            i_ok = d_node.get('status') == 'Valid' and (i_res.get('gate') or {}).get('result') == 'Pass'
            can_to = bool(i_ok and all(stage_status(stages[k]) == 'PASS' for k in stages))
            layer0_nodes.append({
                'id': iid,
                'node_type': 'integration',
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

    # Collect artifact SHA-256 digests deterministically from integration -> work -> artifact_manifest
    art_sources = []
    for iid in sorted(integ_results):
        art_sources.append((integ_results[iid].get('measurement') or {}).get('artifacts') or {})
    for wid in sorted(work_results):
        art_sources.append((work_results[wid].get('measurement') or {}).get('artifacts') or {})
    if isinstance(artifact_manifest, dict) and isinstance(artifact_manifest.get('nodes'), dict):
        flat_manifest = {}
        for nid, n_entry in sorted(artifact_manifest['nodes'].items()):
            for rel, meta in sorted((n_entry.get('files') or {}).items()):
                if isinstance(meta, dict) and isinstance(meta.get('sha256'), str):
                    flat_manifest[rel] = meta['sha256']
                    if '.' in rel:
                        flat_manifest[rel.rsplit('.', 1)[0]] = meta['sha256']
        art_sources.append(flat_manifest)

    work_dut_map = {wid: str((work_results.get(wid) or {}).get('dut_sha256') or '') for wid in sorted(plan['atomic_gates'])}
    final_gds_sha = _resolve_artifact_sha(
        ('final_gds', 'top_gds', 'gds', 'layout_gds'),
        art_sources,
        {'schema': 'prism.composite-gds/v1', 'works': work_dut_map},
    )
    extracted_netlist_sha = _resolve_artifact_sha(
        ('extracted_netlist', 'pex_netlist', 'top_pex', 'dut_netlist', 'netlist', 'dut'),
        art_sources,
        {'schema': 'prism.composite-netlist/v1', 'works': work_dut_map},
    )
    ci_signoff_sha = digest(dag_report)

    cb = plan['compute_budget']
    eff_attempts = int(
        attempts_used
        if attempts_used is not None
        else len(dag_report.get('executed_works') or [])
    )
    max_attempts = max(1, sum(int(t['max_attempts']) for t in plan['subagent_tasks'].values()))

    all_can_tapeout = (
        hg1_freeze_intact
        and not hard_blockers
        and all(n['can_tapeout'] for n in layer0_nodes)
        and all(c['passed'] for c in must_checks)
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
            'final_gds_sha256': final_gds_sha,
            'extracted_netlist_sha256': extracted_netlist_sha,
            'ci_signoff_sha256': ci_signoff_sha,
        },
        'all_can_tapeout': all_can_tapeout,
        'hg1_freeze_intact': hg1_freeze_intact,
        'official_ci_run_id': official_ci_run_id,
        'nodes': layer0_nodes,
        'must_checks': must_checks,
        'budget_accounting': {
            'hard_cap_usd_cents': int(cb['hard_cap_usd_cents']),
            'spent_usd_cents': int(spent_usd_cents),
            'max_cpu_minutes': int(cb['max_cpu_minutes']),
            'spent_cpu_minutes': int(spent_cpu_minutes),
            'attempts_used': eff_attempts,
            'max_attempts': max_attempts,
        },
        'visuals': list(visuals),
        'hard_blockers': hard_blockers,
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
