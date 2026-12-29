"""Two-tier Merkle Evidence Graph G and formal cognitive transformation P = T(G, Q, H).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic):
1. Nodes: Requirement, Assumption, Decision, Claim, Evidence, Verification, Risk, Artifact.
2. Edges: requires, assumes, decides, supports, verifies, falsifies, exposes_risk, supersedes, produces.
3. Provenance origins: mechanical | ai_unverified | human_signed.
   - Structural invariant: ai_unverified nodes can NEVER emit a `verifies` edge or certify a Claim.
4. Mechanical DUT equivalence check: conflicting dut_sha256 across checks of the same scope
   automatically materializes a violated Assumption and a HARD_BLOCKER Risk.
5. Lossless Risk Projection P = T(G, Q, H): compresses G into 5 human cognitive operations
   (boundary_cliffs, match, compare, trace, falsify) + trailing ai_commentary while guaranteeing
   zero omission of HARD_BLOCKER, PENDING_CHECK, WAIVABLE_RISK, or unverified Assumptions.

This module compiles G from lifecycle facts and re-exports the public API. The HG2 signoff sections live in
`evidence_graph_hg2`, the Pre-HG1 compiler in `evidence_graph_hg1`, and the projection P in `evidence_projection`.
"""
from collections import defaultdict
from typing import Any

from .bayesian_loop import evaluate_loop_regret
from .canonical import hex_digest
from .evidence_graph_hg1 import compile_hg1_evidence_graph
from .evidence_graph_hg2 import (
    GraphBuilder,
    add_advisories,
    add_layer0_risks,
    add_pending_checks,
    add_review_risks,
    add_reviewer_commentary,
    add_top_integration_risk,
    clean_str,
    opt_str,
    safe_int,
    signoff_budget_state,
)
from .evidence_projection import QUERIES, VIEW_SCHEMA, project_view, verify_lossless_risk
from .evidence_types import EDGE_KINDS, GRAPH_SCHEMA, NODE_KINDS, ORIGINS, RISK_CLASSES, verify_graph

__all__ = [
    'EDGE_KINDS',
    'GRAPH_SCHEMA',
    'NODE_KINDS',
    'ORIGINS',
    'QUERIES',
    'RISK_CLASSES',
    'VIEW_SCHEMA',
    'compile_evidence_graph',
    'compile_hg1_evidence_graph',
    'project_view',
    'verify_graph',
    'verify_lossless_risk',
]


def _margin_ppm(measured: float, limit: float, direction: str, unit: str) -> int:
    """Convert any physical metric margin into an integer parts-per-million ranking score."""
    u = unit.strip().lower()
    if u in ('err', 'error', 'errors', 'violation', 'violations') and limit == 0:
        return 1_000_000 if measured <= 0 else -1_000_000 * int(round(max(1.0, measured)))
    delta = (measured - limit) if direction == 'min' else (limit - measured)
    denom = abs(limit) if abs(limit) > 1e-9 else 1.0
    raw = int(round((delta / denom) * 1_000_000))
    return max(-(2**50), min(2**50, raw))


def _extract_commit_sha(ref: Any) -> str:
    raw = str(ref or '').strip()
    if '@' in raw:
        raw = raw.rsplit('@', 1)[-1].strip()
    return raw if len(raw) == 40 and all(c in '0123456789abcdef' for c in raw) else ''


def _add_trials(
    g: GraphBuilder,
    trials: list[dict[str, Any]] | None,
    cand: str,
    cur_art_id: str,
    *,
    epoch: int = 1,
    current_commit: str = '',
) -> list[dict[str, Any]]:
    """Superseded trial lineage (Micro / Meso Loops), strictly binding epoch and candidate_commit (RC-07)."""
    trial_rows: list[dict[str, Any]] = []
    for idx, tr in enumerate(trials or [], 1):
        tid = opt_str(tr.get('trial_id') or f'trial_{idx:03d}', 48)
        t_work = opt_str(tr.get('work') or 'Top', 48)
        t_res = 'Pass' if tr.get('result') == 'Pass' else 'Fail'
        t_dut = opt_str(tr.get('dut_sha256'), 64)
        if t_dut:
            hex_digest(t_dut, 'trial.dut_sha256')
        raw_commit = tr.get('candidate_commit')
        commit_present = raw_commit not in (None, '')
        valid_t_commit = (
            raw_commit
            if isinstance(raw_commit, str)
            and len(raw_commit) == 40
            and all(c in '0123456789abcdef' for c in raw_commit)
            else ''
        )
        t_commit = opt_str(raw_commit, 40)
        reasons = [opt_str(r, 120) for r in (tr.get('reasons') or []) if opt_str(r, 120)]
        summary = opt_str(tr.get('summary') or (', '.join(reasons) if reasons else f'{t_work} {t_res}'), 220)
        t_epoch = tr.get('epoch')
        epoch_matches = (
            type(t_epoch) is int and t_epoch >= 1
            and type(epoch) is int and epoch >= 1
            and t_epoch == epoch
        )
        epoch_conflict = (t_epoch is not None) and (not epoch_matches)
        valid_cur_commit = (
            current_commit
            if isinstance(current_commit, str)
            and len(current_commit) == 40
            and all(c in '0123456789abcdef' for c in current_commit)
            else ''
        )
        if epoch_conflict:
            is_current = False
        elif commit_present or current_commit:
            # RC-07 / RB2-04 / F3-02: Never fall back to tid==cand when commit identity is present,
            # and require exact positive-int epoch (no None/bool/float) + exact 40-hex Git SHA (no truncation).
            is_current = bool(
                epoch_matches
                and valid_t_commit
                and valid_cur_commit
                and valid_t_commit == valid_cur_commit
            )
        else:
            is_current = (tid == cand) or (bool(tr.get('is_current')))
        art_status = 'Active' if is_current else 'Superseded'
        hist_art_nid = f'ART:{tid}'
        if hist_art_nid == cur_art_id or hist_art_nid in g._seen_ids:
            hist_art_nid = f'ART:trial:{idx:03d}:{tid}'
        t_art_id = cur_art_id if is_current else g.add_node(
            hist_art_nid, 'Artifact', 'mechanical', t_work, art_status,
            f'Trial {tid} ({t_work}): {t_res}',
            {'trial_id': tid, 'candidate_commit': t_commit, 'dut_sha256': t_dut, 'result': t_res},
        )
        ver_id = g.add_node(
            f'VER:trial:{idx:03d}', 'Verification', 'mechanical', t_work, t_res,
            f'{tid}: {summary}',
            {'reasons': reasons, 'dut_sha256': t_dut},
        )
        g.add_edge(t_art_id, ver_id, 'produces')
        if not is_current:
            if t_res == 'Fail':
                g.add_edge(ver_id, t_art_id, 'falsifies')
            dec_id = g.add_node(
                f'DEC:supersede:{idx:03d}', 'Decision', 'mechanical', t_work, 'Applied',
                opt_str(tr.get('resolution') or f'Superseded {tid} ({summary}) -> {cand}', 220),
                {'from_trial': tid, 'to_candidate': cand},
            )
            g.add_edge(dec_id, t_art_id, 'supersedes')
            g.add_edge(dec_id, cur_art_id, 'decides')
        if tr.get('unverified_hypothesis'):
            hyp_id = g.add_node(
                f'DEC:ai_hyp:{idx:03d}', 'Decision', 'ai_unverified', t_work, 'Advisory',
                opt_str(tr['unverified_hypothesis'], 220),
                {'trial_id': tid},
            )
            g.add_edge(hyp_id, t_art_id, 'supports')
        trial_rows.append({
            'trial_id': tid,
            'work': t_work,
            'result': t_res,
            'dut_sha256': t_dut,
            'candidate_commit': t_commit,
            'summary': summary,
            'resolution': opt_str(tr.get('resolution') or ('現行候補' if is_current else f'{cand} で修正'), 160),
            'is_current': is_current,
        })
    return trial_rows


def _add_assumptions(g: GraphBuilder, assumptions: list[dict[str, Any]] | None, cur_art_id: str) -> None:
    for idx, asm in enumerate(assumptions or [], 1):
        aid = opt_str(asm.get('id') or f'ASM-{idx:02d}', 48)
        scope = opt_str(asm.get('scope') or 'Top', 48)
        verified = bool(asm.get('verified', False))
        origin = str(asm.get('origin') or 'mechanical')
        if origin not in ORIGINS:
            origin = 'mechanical'
        if origin == 'ai_unverified':
            verified = False
        st = 'Verified' if verified else 'Unverified'
        asm_node = g.add_node(
            f'ASM:{aid}', 'Assumption', origin, scope, st,
            opt_str(asm.get('summary') or aid, 220),
            {'verified': verified, 'exclusion': bool(asm.get('exclusion', False))},
        )
        g.add_edge(cur_art_id, asm_node, 'assumes')
        if not verified and bool(asm.get('must_verify_before_tapeout', False)):
            r_id = g.add_node(
                f'RSK:asm:{aid}', 'Risk', 'mechanical', scope, 'Open',
                f'未検証の必須前提 ({aid}): {opt_str(asm.get("summary"), 180)}',
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': f'PND-ASM-{aid}',
                    'category': 'Unverified Assumption',
                    'resolution': 'テープアウト前に検証または明示的な境界契約へ昇格が必要（Waiver 代替不可）',
                },
            )
            g.add_edge(asm_node, r_id, 'exposes_risk')


def _add_check_bindings(
    g: GraphBuilder, check_bindings: list[dict[str, Any]] | None, cur_art_id: str, require_dut_sha256: bool,
) -> list[dict[str, Any]]:
    """Bind every check to its DUT / testbench digests and expose mechanical DUT mismatches."""
    dut_by_scope: dict[str, set[str]] = defaultdict(set)
    missing_dut_checks: list[tuple[str, str]] = []
    binding_rows: list[dict[str, Any]] = []
    for idx, cb in enumerate(check_bindings or [], 1):
        scope = opt_str(cb.get('scope') or cb.get('work') or 'Top', 48)
        chk = opt_str(cb.get('check') or f'check_{idx}', 64)
        dut_sha = opt_str(cb.get('dut_sha256'), 64)
        tb_sha = opt_str(cb.get('tb_sha256'), 64)
        if dut_sha:
            hex_digest(dut_sha, f'check_bindings[{chk}].dut_sha256')
            dut_by_scope[scope].add(dut_sha)
        elif require_dut_sha256:
            missing_dut_checks.append((scope, chk))
        if tb_sha:
            hex_digest(tb_sha, f'check_bindings[{chk}].tb_sha256')
        evi_id = g.add_node(
            f'EVI:bind:{idx:02d}', 'Evidence', 'mechanical', scope, 'Recorded',
            f'{scope} · {chk} binding',
            {'check': chk, 'dut_sha256': dut_sha, 'tb_sha256': tb_sha},
        )
        g.add_edge(cur_art_id, evi_id, 'produces')
        binding_rows.append({'scope': scope, 'check': chk, 'dut_sha256': dut_sha, 'tb_sha256': tb_sha})

    for scope, shas in sorted(dut_by_scope.items()):
        if len(shas) > 1:
            asm_m = g.add_node(
                f'ASM:dut_eq:{scope}', 'Assumption', 'mechanical', scope, 'Violated',
                f'{scope} の複数テストベンチ間で DUT ネットリスト SHA-256 が不一致（{len(shas)} 種の異なる回路を別々に測定）',
                {'verified': False, 'dut_hashes': sorted(shas)},
            )
            rsk_m = g.add_node(
                f'RSK:dut_eq:{scope}', 'Risk', 'mechanical', scope, 'Open',
                f'{scope}: テストベンチ間 DUT 不一致（暗黙の回路差分を検出 — 同一 DUT で全検証を再実行必須）',
                {
                    'risk_class': 'HARD_BLOCKER',
                    'code': f'BLK-DUT-{scope}',
                    'category': 'DUT Equivalence Mismatch',
                    'resolution': '全テストベンチ（AC/過渡/PSRR/LVS/PEX）で完全に同一の DUT ハッシュを検証すること（Waiver 不可）',
                },
            )
            g.add_edge(asm_m, rsk_m, 'exposes_risk')

    for scope, chk in missing_dut_checks:
        g.add_node(
            f'RSK:dut_missing:{scope}:{chk}', 'Risk', 'mechanical', scope, 'Open',
            f'{scope} · {chk}: DUT ネットリスト SHA-256 が未報告のため同一回路検証を証明できません',
            {
                'risk_class': 'PENDING_CHECK',
                'code': f'PND-DUT-{chk[:12]}',
                'category': 'Unbound DUT Hash',
                'resolution': '測定オラクルから dut_sha256 を出力して同一性を証明すること（Waiver 代替不可）',
            },
        )
    return binding_rows


def _add_dag_state_risks(g: GraphBuilder, dag_states: dict[str, dict[str, Any]] | None) -> set[str]:
    """Merkle DAG Stale / Unlock state integration; returns the scopes whose claims are not current."""
    stale_scopes: set[str] = set()
    for node_id, st_info in sorted((dag_states or {}).items()):
        st = str(st_info.get('status') or 'Unverified')
        if st in ('Stale', 'Unverified'):
            stale_scopes.add(node_id)
            reason_str = ', '.join(str(r) for r in (st_info.get('reasons') or [st]))
            g.add_node(
                f'RSK:dag:{node_id}', 'Risk', 'mechanical', node_id, 'Open',
                f'DAG ノード {node_id} が {st}（理由: {reason_str}）のため下流の主張は未確定',
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': f'PND-DAG-{node_id}',
                    'category': f'DAG {st}',
                    'resolution': f'{node_id} を現在の凍結入力に対して再検証し Valid にすること（Waiver 不可）',
                },
            )
    return stale_scopes


def _add_requirements(
    g: GraphBuilder, requirements: list[dict[str, Any]] | None, stale_scopes: set[str],
) -> list[dict[str, Any]]:
    """Requirements, mechanical measurements, claims and near-cliff margins."""
    spec_rows: list[dict[str, Any]] = []
    for idx, req in enumerate(requirements or [], 1):
        scope = opt_str(req.get('block') or req.get('scope') or 'Top', 48)
        name = opt_str(req.get('name') or req.get('parameter') or f'Spec-{idx}', 80)
        tier = 'target' if str(req.get('spec_tier', 'hard')).lower() == 'target' else 'hard'
        direction = 'min' if req.get('direction') == 'min' else 'max'
        unit = opt_str(req.get('unit'), 24)
        lim_f = float(req['limit'])
        meas_f = float(req['measured'])
        ppm = _margin_ppm(meas_f, lim_f, direction, unit)
        margin_display = opt_str(req.get('margin_text'), 64)
        tone = opt_str(req.get('tone'), 16)
        if not tone:
            tone = 'fail' if ppm < 0 else ('warn' if ppm < 150_000 else 'pass')
        passed = (tone != 'fail')

        req_id = g.add_node(
            f'REQ:{idx:02d}', 'Requirement', 'mechanical', scope, 'Frozen',
            f'{scope} · {name} ({">=" if direction == "min" else "<="} {req["limit"]} {unit})'.strip(),
            {'tier': tier, 'direction': direction, 'unit': unit, 'limit_str': str(req['limit'])},
        )
        evi_id = g.add_node(
            f'EVI:spec:{idx:02d}', 'Evidence', 'mechanical', scope, 'Measured',
            f'Worst={req["measured"]} {unit} @ {opt_str(req.get("corner"), 64)}'.strip(),
            {
                'measured_str': str(req['measured']),
                'typ_str': '' if req.get('typ') is None else str(req['typ']),
                'corner': opt_str(req.get('corner') or 'All PVT', 64),
                'margin_ppm': ppm,
                'margin_text': margin_display,
            },
        )
        ver_id = g.add_node(
            f'VER:spec:{idx:02d}', 'Verification', 'mechanical', scope, 'Pass' if passed else 'Fail',
            f'{name}: {"PASS" if passed else "FAIL"} ({margin_display or ppm})',
            {'margin_ppm': ppm, 'tone': tone},
        )
        if scope in stale_scopes:
            clm_status = 'Stale'
        elif passed:
            clm_status = 'Verified'
        else:
            clm_status = 'Falsified'
        clm_id = g.add_node(
            f'CLM:spec:{idx:02d}', 'Claim', 'mechanical', scope, clm_status,
            f'{scope} · {name} meets {tier.upper()} specification',
            {'tier': tier, 'tone': tone, 'margin_ppm': ppm},
        )
        g.add_edge(clm_id, req_id, 'requires')
        g.add_edge(evi_id, ver_id, 'supports')
        if passed and scope not in stale_scopes:
            g.add_edge(ver_id, clm_id, 'verifies')
        elif not passed:
            g.add_edge(ver_id, clm_id, 'falsifies')
            if tier == 'hard':
                rsk_id = g.add_node(
                    f'RSK:spec:{idx:02d}', 'Risk', 'mechanical', scope, 'Open',
                    f'{name}: {req["measured"]} {unit} ({opt_str(req.get("corner"), 48)}) が Hard Spec 未達 ({margin_display})'.strip(),
                    {
                        'risk_class': 'HARD_BLOCKER',
                        'code': f'BLK-SPEC-{idx:02d}',
                        'category': f'Hard Spec · {scope}',
                        'resolution': 'Local Fix で Hard Spec を満たすよう修正し再検証すること（Waiver 不可）',
                    },
                )
                g.add_edge(ver_id, rsk_id, 'exposes_risk')
            else:
                rsk_id = g.add_node(
                    f'RSK:target:{idx:02d}', 'Risk', 'mechanical', scope, 'Open',
                    f'{name}: 設計 Target ({req["limit"]} {unit}) に対し {req["measured"]} {unit} ({margin_display})',
                    {
                        'risk_class': 'ADVISORY',
                        'code': f'ADV-TGT-{idx:02d}',
                        'category': f'Design Target · {scope}',
                        'resolution': 'Hard Spec は適合済。残予算に余裕がある場合のみ改善検討',
                    },
                )
                g.add_edge(ver_id, rsk_id, 'exposes_risk')

        spec_rows.append({
            'id': f'REQ:{idx:02d}',
            'block': scope,
            'name': name,
            'tier': tier,
            'direction': direction,
            'unit': unit,
            'limit_str': str(req['limit']),
            'typ_str': '—' if req.get('typ') is None else str(req['typ']),
            'measured_str': str(req['measured']),
            'corner': opt_str(req.get('corner') or 'All PVT', 64),
            'margin_ppm': ppm,
            'margin_text': margin_display,
            'tone': tone,
            'claim_status': clm_status,
        })
    return spec_rows


def _add_coverage(g: GraphBuilder, coverage: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Verification coverage matrix."""
    cov_rows: list[dict[str, Any]] = []
    for idx, c in enumerate(coverage or [], 1):
        t_name = clean_str(c.get('test') or f'Test-{idx}', 'coverage.test', 80)
        planned = max(0, safe_int(int(c.get('planned', 0)), 'coverage.planned'))
        executed = max(0, safe_int(int(c.get('executed', 0)), 'coverage.executed'))
        failed = max(0, safe_int(int(c.get('failed', 0)), 'coverage.failed'))
        required = bool(c.get('required', True))
        counts = {}
        cases = c.get('cases')
        inconsistent = executed > planned or failed > executed
        if isinstance(cases, list):
            by_id: dict[str, str] = {}
            for case in cases:
                if not isinstance(case, dict) or not isinstance(case.get('id'), str) or not case['id'].strip():
                    inconsistent = True
                    continue
                state = case.get('status')
                if not isinstance(state, str):
                    inconsistent = True
                    continue
                if by_id.setdefault(case['id'], state) != state:
                    inconsistent = True
            detail_failed = sum(v == 'fail' for v in by_id.values())
            if 'executed' not in c:
                executed = len(by_id)
            if 'failed' not in c:
                failed = detail_failed
            if len(by_id) != executed or detail_failed != failed or executed > planned:
                inconsistent = True
            if not inconsistent:
                passed = sum(v == 'pass' for v in by_id.values())
                counts = {'valid': passed + failed, 'passed': passed, 'invalid': executed - passed - failed,
                          'not_converged': sum(v == 'nonconvergent' for v in by_id.values()),
                          'aborted': sum(v == 'aborted' for v in by_id.values())}
        elif not executed:
            counts = {'valid': 0, 'passed': 0, 'invalid': 0}
        pct = min(100, int(round(executed * 100 / planned))) if planned > 0 else 0
        if failed > 0:
            st = 'FAIL'
            g.add_node(
                f'RSK:cov_fail:{idx:02d}', 'Risk', 'mechanical', 'Verification', 'Open',
                f'{t_name}: {failed} 件の失敗または収束不良を検出',
                {
                    'risk_class': 'HARD_BLOCKER',
                    'code': f'BLK-COV-{idx:02d}',
                    'category': 'Verification Failure',
                    'resolution': '失敗・非収束条件を解消して全件再実行すること（Waiver 不可）',
                },
            )
        elif required and (inconsistent or counts.get('valid', executed) < planned or counts.get('invalid', 0)):
            st = 'PENDING'
            g.add_node(
                f'RSK:cov_pnd:{idx:02d}', 'Risk', 'mechanical', 'Verification', 'Open',
                f'{t_name} ・ 条件IDまたは集計と内訳の不整合' if inconsistent else f'{t_name}: 計画 {planned} 条件中 {executed} 条件のみ実行（網羅率 {pct}%）',
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': f'PND-COV-{idx:02d}',
                    'category': 'Incomplete Coverage',
                    'resolution': '未実行の必須条件を全件完走させること（Waiver 代替不可）',
                },
            )
        else:
            st = 'COMPLETE'
        g.add_node(
            f'VER:cov:{idx:02d}', 'Verification', 'mechanical', 'Verification', st,
            f'{t_name}: {executed}/{planned} executed ({pct}%), failed={failed}',
            {'planned': planned, 'executed': executed, 'failed': failed, 'coverage_pct': pct},
        )
        cov_rows.append({
            **counts,
            'test': t_name,
            'planned': planned,
            'executed': executed,
            'failed': failed,
            'coverage_pct': pct,
            'required': required,
            'status': st,
            'note': '根拠不整合' if inconsistent else opt_str(c.get('note'), 160),
        })
    return cov_rows


def compile_evidence_graph(
    *,
    project: str,
    epoch: int,
    candidate_id: str = 'cand_current',
    current_commit: str = '',
    dag_states: dict[str, dict[str, Any]] | None = None,
    requirements: list[dict[str, Any]] | None = None,
    assumptions: list[dict[str, Any]] | None = None,
    check_bindings: list[dict[str, Any]] | None = None,
    coverage: list[dict[str, Any]] | None = None,
    trials: list[dict[str, Any]] | None = None,
    pending_checks: list[dict[str, Any]] | None = None,
    waivable_risks: list[dict[str, Any]] | None = None,
    advisories: list[dict[str, Any]] | None = None,
    layer0_ci: dict[str, Any] | None = None,
    layer1_reviewer: dict[str, Any] | None = None,
    audit: dict[str, Any] | None = None,
    attempt_budget: dict[str, Any] | None = None,
    require_dut_sha256: bool = False,
    regret_policy: dict[str, Any] | None = None,
    bayesian_priors: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile a canonical, two-tier Merkle Evidence Graph G from PRISM lifecycle facts."""
    proj = clean_str(project, 'project', 120)
    ep = safe_int(epoch, 'epoch')
    if ep < 1:
        raise ValueError('epoch must be >= 1')
    cand = clean_str(candidate_id, 'candidate_id', 64)

    g = GraphBuilder()
    cur_art_id = g.add_node(
        f'ART:{cand}', 'Artifact', 'mechanical', 'Top', 'Active',
        f'Current candidate {cand} (Epoch {ep})',
        {'candidate_id': cand, 'epoch': ep},
    )
    l0 = layer0_ci or {}
    l1 = layer1_reviewer or {}
    aud = audit or {}
    cur_commit = _extract_commit_sha(current_commit) or _extract_commit_sha(l0.get('worktree_ref'))
    # Section order is part of the graph digest.
    trial_rows = _add_trials(g, trials, cand, cur_art_id, epoch=ep, current_commit=cur_commit)
    _add_assumptions(g, assumptions, cur_art_id)
    binding_rows = _add_check_bindings(g, check_bindings, cur_art_id, require_dut_sha256)
    stale_scopes = _add_dag_state_risks(g, dag_states)
    add_layer0_risks(g, l0)
    spec_rows = _add_requirements(g, requirements, stale_scopes)
    cov_rows = _add_coverage(g, coverage)
    add_pending_checks(g, pending_checks)
    add_top_integration_risk(g, l0, dag_states)
    add_review_risks(g, l1, aud, waivable_risks)
    add_advisories(g, advisories, aud)
    add_reviewer_commentary(g, l1, aud, cur_art_id)

    bud_dict = signoff_budget_state(l0, attempt_budget)
    hard_blk_cnt = g.count_risks('HARD_BLOCKER')
    pnd_chk_cnt = g.count_risks('PENDING_CHECK')
    # RA-05: Empty/missing Layer-0 or audit must fail closed (never default to True / PASS_TO_HUMAN).
    rev_verdict = opt_str(l1.get('verdict') or aud.get('verdict') or 'BLOCK', 32)
    all_can_tp = bool(l0.get('all_can_tapeout') is True)
    frz_intact = bool(l0.get('hg1_freeze_intact') is True)
    tapeout_clear = (
        hard_blk_cnt == 0
        and pnd_chk_cnt == 0
        and all_can_tp
        and frz_intact
        and rev_verdict != 'BLOCK'
    )
    loop_posterior = evaluate_loop_regret(
        specs=spec_rows,
        coverage=cov_rows,
        trials=trial_rows,
        hard_blocker_count=hard_blk_cnt,
        pending_check_count=pnd_chk_cnt,
        budget_state=bud_dict,
        fallback_shippable=tapeout_clear,
        regret_policy=regret_policy,
        priors=bayesian_priors,
    )

    graph = {
        'schema': GRAPH_SCHEMA,
        'project': proj,
        'epoch': ep,
        'candidate_id': cand,
        'nodes': g.nodes,
        'edges': g.edges,
        'tables': {
            'specs': spec_rows,
            'coverage': cov_rows,
            'trials': trial_rows,
            'bindings': binding_rows,
        },
        'meta': {
            'all_can_tapeout': all_can_tp,
            'hg1_freeze_intact': frz_intact,
            'reviewer_verdict': rev_verdict,
            'reviewer_p0_count': int(l1.get('p0_count', 0)),
            'stale_scopes': sorted(stale_scopes),
            'budget': bud_dict,
            'loop_posterior': loop_posterior,
        },
    }
    verify_graph(graph)
    return graph
