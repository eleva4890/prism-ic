"""Cognitive projection P = T(G, Q, H): review tables, decisions and the lossless-risk guarantee."""
from collections import defaultdict
from typing import Any

from .canonical import canonical
from .evidence_types import verify_graph

VIEW_SCHEMA = 'prism.cognitive-view/v1'
QUERIES = ('hg1_pdr', 'work_gate', 'hg2_trr', 'macro_edv')


def _group_graph_nodes(graph: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Sort Risk, Assumption and AI commentary nodes into their display groups."""
    hard_blockers: list[dict[str, Any]] = []
    pending_checks: list[dict[str, Any]] = []
    waivable_risks: list[dict[str, Any]] = []
    advisories: list[dict[str, Any]] = []
    assumptions_out: list[dict[str, Any]] = []
    ai_items: list[dict[str, Any]] = []

    for n in graph['nodes']:
        if n['kind'] == 'Risk':
            rc = n['attrs']['risk_class']
            entry = {
                'node_id': n['id'],
                'id': str(n['attrs'].get('code') or n['id']),
                'category': str(n['attrs'].get('category') or n['scope']),
                'summary': n['summary'],
                'rule': n['summary'],
                'impact': str(n['attrs'].get('impact') or n['attrs'].get('resolution') or ''),
                'resolution': str(n['attrs'].get('resolution') or ''),
                'reviewer_assessment': str(n['attrs'].get('reviewer_assessment') or 'ACCEPTABLE_WITH_CAUTION'),
            }
            if rc == 'HARD_BLOCKER':
                hard_blockers.append(entry)
            elif rc == 'PENDING_CHECK':
                pending_checks.append(entry)
            elif rc == 'WAIVABLE_RISK':
                waivable_risks.append(entry)
            else:
                advisories.append(entry)
        elif n['kind'] == 'Assumption':
            assumptions_out.append({
                'node_id': n['id'],
                'id': n['id'].removeprefix('ASM:'),
                'scope': n['scope'],
                'status': n['status'],
                'origin': n['origin'],
                'summary': n['summary'],
            })
        elif n['origin'] == 'ai_unverified' and n['kind'] == 'Decision':
            ai_items.append({
                'node_id': n['id'],
                'scope': n['scope'],
                'role': str(n['attrs'].get('role') or 'AI Agent'),
                'model': str(n['attrs'].get('model') or ''),
                'summary': n['summary'],
            })
    return {
        'hard_blockers': hard_blockers,
        'pending_checks': pending_checks,
        'waivable_risks': waivable_risks,
        'advisories': advisories,
        'assumptions': assumptions_out,
        'ai_items': ai_items,
    }


def _worst_metric(hard_specs: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not hard_specs:
        return None
    w = hard_specs[0]
    unit = (' ' + w['unit']) if w['unit'] else ''
    lim_op = '>=' if w['direction'] == 'min' else '<='
    return {
        'label': w['name'],
        'value': f'{w["measured_str"]}{unit}',
        'sub': f'Hard Spec {lim_op} {w["limit_str"]}{unit} ({w["margin_text"]})',
        'tone': 'bad' if w['tone'] == 'fail' else ('warn' if w['tone'] == 'warn' else 'ok'),
    }


def _hg1_decision(
    meta: dict[str, Any], hard_blockers: list[Any], pending_checks: list[Any], waivable_risks: list[Any],
) -> dict[str, Any]:
    """Specification-freeze verdict and the actions a human may take at HG1. Never allows a tapeout."""
    freeze_allowed = (
        len(hard_blockers) == 0
        and len(pending_checks) == 0
        and bool(meta.get('pre_hg1_clear', False))
    )
    if not freeze_allowed:
        overall_status = 'EXPLORATION_BLOCKED'
        reasons_hg1 = []
        if hard_blockers:
            reasons_hg1.append(f'Hard Blocker {len(hard_blockers)} 件')
        if pending_checks:
            reasons_hg1.append(f'未完了準備（Pending Check）{len(pending_checks)} 件')
        headline_reason = ' / '.join(reasons_hg1) or '着工前プリチェックまたは独立監査未通過'
    elif waivable_risks or meta.get('review', {}).get('owner_assumptions'):
        overall_status = 'READY_WITH_ASSUMPTIONS'
        headline_reason = f'着工前の必須検査を通過（実DUTの性能は対象外） ／ 明示受容する境界前提 {len(waivable_risks)} 件'
        if owners := meta.get('review', {}).get('owner_assumptions'):
            headline_reason += f' ／ 持ち主の判断が必要な前提 {len(owners)} 件'
    else:
        overall_status = 'READY_TO_FREEZE'
        headline_reason = '着工前の必須検査を通過。人間の着工審査へ'

    infeasible_flag = bool(meta.get('infeasible', False))
    return {
        'overall_status': overall_status,
        'tapeout_allowed': False,
        'freeze_allowed': freeze_allowed,
        'headline_reason': headline_reason,
        'allowed_actions': {
            'APPROVE_SPEC_FREEZE': {
                'available': freeze_allowed,
                'recommended': False,
                'label': 'Approve Spec Freeze & Launch Exploration',
                'reason': '仕様・検証計画・予算枠を凍結し自律設計を開始' if freeze_allowed else f'不可（{headline_reason}）',
            },
            'REJECT_TO_RALPLAN': {
                'available': True,
                'recommended': (not freeze_allowed) and (not infeasible_flag),
                'label': 'Reject — Revise Flow / Verification Plan',
                'reason': 'ブロック分割・テストベンチ抜け穴ロック・バジェット配分を修正して再提出',
            },
            'REOPEN_INTERVIEW': {
                'available': True,
                'recommended': infeasible_flag,
                'label': 'Reopen — Adjust Target Spec & Trade-offs',
                'reason': '物理不成立または仕様優先順位見直しのため要求仕様定義へ戻す',
            },
            'ABORT_PROJECT': {
                'available': True,
                'label': 'Abort Project',
                'reason': 'プロジェクトを中止する',
            },
        },
    }


def _signoff_decision(
    meta: dict[str, Any], hard_blockers: list[Any], pending_checks: list[Any], waivable_risks: list[Any],
) -> dict[str, Any]:
    """Tapeout verdict and the actions a human may take at the final gate. Never allows a freeze."""
    tapeout_allowed = (
        len(hard_blockers) == 0
        and len(pending_checks) == 0
        and bool(meta['all_can_tapeout'])
        and bool(meta['hg1_freeze_intact'])
        and meta['reviewer_verdict'] != 'BLOCK'
    )
    if not tapeout_allowed:
        overall_status = 'TAPEOUT_BLOCKED'
        reasons = []
        if hard_blockers:
            reviewer = sum(r.get('node_id') == 'RSK:l1:p0' for r in hard_blockers)
            if len(hard_blockers) > reviewer:
                reasons.append(f'Hard Blocker {len(hard_blockers) - reviewer} 件')
            if reviewer:
                reasons.append('Reviewer の重大異議あり（機械違反と別に裁定）')
        if pending_checks:
            reasons.append(f'未完了必須検証（Pending Check）{len(pending_checks)} 件')
        headline_reason = ' / '.join(reasons) or 'Layer-0 または Layer-1 ゲート未通過'
    elif waivable_risks:
        overall_status = 'READY_WITH_WAIVERS'
        headline_reason = f'全 Hard Spec・必須検証通過 ／ 要裁定 Waiver {len(waivable_risks)} 件'
    else:
        overall_status = 'READY_FOR_SIGNOFF'
        headline_reason = '全 Hard Spec・必須検証・独立ピアレビュー通過（Waiver 不要）'

    att_exhausted = bool(meta['budget']['attempts_exhausted'])
    return {
        'overall_status': overall_status,
        'tapeout_allowed': tapeout_allowed,
        'freeze_allowed': False,
        'headline_reason': headline_reason,
        'allowed_actions': {
            'APPROVE_TAPEOUT': {
                'available': tapeout_allowed,
                'label': 'Approve Tapeout',
                'reason': '全 Blocker・Pending Check 解消済' if tapeout_allowed else f'不可（{headline_reason}）',
            },
            'REJECT_TO_ITERATE': {
                'available': True,
                'recommended': not tapeout_allowed,
                'requires_attempt_override': att_exhausted,
                'label': 'Local Fix & Re-verify',
                'reason': '追加試行枠の承認が必要' if att_exhausted else '現行設計の局所修正・再検証へ戻す',
            },
            'SCRAP_AND_REBUILD': {
                'available': True,
                'fallback_shippable': tapeout_allowed,
                'requires_attempt_override': att_exhausted,
                'label': 'Archive & Re-explore',
                'reason': '合格済フォールバックとして保管し別方式を探索' if tapeout_allowed else '未合格の参考アーカイブとして保管し別方式を探索（出荷保証なし）',
            },
            'ECO_ROLLBACK_TO_HG1': {
                'available': True,
                'label': 'ECO → HG1',
                'reason': '仕様・検証計画・予算を見直す',
            },
            'ABORT_PROJECT': {
                'available': True,
                'label': 'Abort Project',
                'reason': 'プロジェクトを中止する',
            },
        },
    }


def _dut_equivalence_ok(bindings: list[dict[str, Any]]) -> bool:
    dut_by_scope: dict[str, set[str]] = defaultdict(set)
    for b in bindings:
        if b['dut_sha256']:
            dut_by_scope[b['scope']].add(b['dut_sha256'])
    return all(len(v) <= 1 for v in dut_by_scope.values())


def project_view(
    graph: dict[str, Any],
    query: str = 'hg2_trr',
    *,
    collapse_ai_first: bool = True,
) -> dict[str, Any]:
    """Formal cognitive projection P = T(G, Q, H) with Lossless Risk verification."""
    graph_sha = verify_graph(graph)
    if query not in QUERIES:
        raise ValueError(f'unsupported cognitive query: {query}')

    groups = _group_graph_nodes(graph)
    meta = graph['meta']
    tables = graph['tables']
    specs = list(tables['specs'])
    hard_specs = sorted([s for s in specs if s['tier'] == 'hard'], key=lambda r: r['margin_ppm'])
    decide = _hg1_decision if query == 'hg1_pdr' else _signoff_decision
    decision = decide(meta, groups['hard_blockers'], groups['pending_checks'], groups['waivable_risks'])
    bindings = list(tables['bindings'])
    claims = [n for n in graph['nodes'] if n['kind'] == 'Claim']

    view = {
        'schema': VIEW_SCHEMA,
        'query': query,
        'graph_sha256': graph_sha,
        'project': graph['project'],
        'epoch': graph['epoch'],
        'candidate_id': graph['candidate_id'],
        'overall_status': decision['overall_status'],
        'tapeout_allowed': decision['tapeout_allowed'],
        'freeze_allowed': decision['freeze_allowed'],
        'headline_reason': decision['headline_reason'],
        # 5 Cognitive Operations + Trailing Isolated AI Commentary
        'boundary_cliffs': {
            'worst_metric': _worst_metric(hard_specs),
            'near_cliff_top3': hard_specs[:3],
            'bottlenecks': list(tables.get('bottlenecks') or []),
            'budget_envelope': dict(tables.get('budget_envelope') or {}),
        },
        'match': {
            'specs': specs,
            'target_specs': list(tables.get('target_specs') or []),
            'coverage': list(tables['coverage']),
            'plot_plan': list(tables.get('plot_plan') or []),
            'claims_verified': sum(1 for n in claims if n['status'] == 'Verified'),
            'claims_total': len(claims),
        },
        'trace': {
            'dut_equivalence_ok': _dut_equivalence_ok(bindings),
            'bindings': bindings,
            'skeleton_checks': list(tables.get('skeleton_checks') or []),
            'meso_slack_plan': list(tables.get('meso_slack_plan') or []),
        },
        'compare': {
            'trials': list(tables['trials']),
            'alternatives': list(tables.get('alternatives') or []),
        },
        'falsify': {
            'hard_blockers': groups['hard_blockers'],
            'pending_checks': groups['pending_checks'],
            'waivable_risks': groups['waivable_risks'],
            'advisories': groups['advisories'],
            'assumptions': groups['assumptions'],
            'unverified_assumption_count': sum(1 for a in groups['assumptions'] if a['status'] != 'Verified'),
            'pre_mortem': list(tables.get('pre_mortem') or []),
        },
        'ai_commentary': {
            'origin': 'ai_unverified',
            'placed_after_evidence': True,
            'collapse_by_default': bool(collapse_ai_first),
            'items': groups['ai_items'],
        },
        'budget': meta['budget'],
        'loop_posterior': meta.get('loop_posterior'),
        'allowed_actions': decision['allowed_actions'],
    }
    if 'review' in meta:
        view['review'] = meta['review']
    verify_lossless_risk(graph, view)
    canonical(view)
    return view


def verify_lossless_risk(graph: dict[str, Any], view: dict[str, Any]) -> None:
    """Guarantee that P = T(G, Q, H) never drops any Blocker, Pending Check, Waiver, or Unverified Assumption."""
    falsify = view.get('falsify') or {}
    projected_risk_nodes = {
        r['node_id']
        for group in ('hard_blockers', 'pending_checks', 'waivable_risks')
        for r in (falsify.get(group) or [])
    }
    expected_risk_nodes = {
        n['id'] for n in graph['nodes']
        if n['kind'] == 'Risk' and n['attrs'].get('risk_class') in ('HARD_BLOCKER', 'PENDING_CHECK', 'WAIVABLE_RISK')
    }
    missing_risks = expected_risk_nodes - projected_risk_nodes
    if missing_risks:
        raise ValueError(f'lossy risk projection blocked; omitted risks: {sorted(missing_risks)}')

    projected_asm_nodes = {a['node_id'] for a in (falsify.get('assumptions') or [])}
    expected_asm_nodes = {n['id'] for n in graph['nodes'] if n['kind'] == 'Assumption' and n['status'] != 'Verified'}
    missing_asms = expected_asm_nodes - projected_asm_nodes
    if missing_asms:
        raise ValueError(f'lossy risk projection blocked; omitted unverified assumptions: {sorted(missing_asms)}')
