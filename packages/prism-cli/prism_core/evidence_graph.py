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
"""
from collections import defaultdict
import re
from typing import Any

from .analysis import text
from .bayesian_loop import evaluate_loop_regret
from .canonical import canonical, digest, fields, hex_digest
from .pre_hg1 import evaluate_pre_hg1_gate, scaled_margin_ppm

GRAPH_SCHEMA = 'prism.evidence-graph/v1'
VIEW_SCHEMA = 'prism.cognitive-view/v1'

NODE_KINDS = (
    'Requirement',
    'Assumption',
    'Decision',
    'Claim',
    'Evidence',
    'Verification',
    'Risk',
    'Artifact',
)
EDGE_KINDS = (
    'requires',
    'assumes',
    'decides',
    'supports',
    'verifies',
    'falsifies',
    'exposes_risk',
    'supersedes',
    'produces',
)
ORIGINS = ('mechanical', 'ai_unverified', 'human_signed')
RISK_CLASSES = ('HARD_BLOCKER', 'PENDING_CHECK', 'WAIVABLE_RISK', 'ADVISORY')
QUERIES = ('hg1_pdr', 'work_gate', 'hg2_trr', 'macro_edv')


def _clean_str(val: object, label: str, max_len: int = 240) -> str:
    s = str(val or '').strip()
    if not s:
        raise ValueError(f'expected non-empty string for {label}')
    return text(s[:max_len], label)


def _opt_str(val: object, max_len: int = 240) -> str:
    s = str(val or '').strip()
    if not s:
        return ''
    return s.replace('\x00', '')[:max_len]


def _int_val(val: object, label: str) -> int:
    if type(val) is not int or abs(val) >= 2**53:
        raise ValueError(f'expected safe integer for {label}')
    return val


def _margin_ppm(measured: float, limit: float, direction: str, unit: str) -> int:
    """Convert any physical metric margin into an integer parts-per-million ranking score."""
    u = unit.strip().lower()
    if u in ('err', 'error', 'errors', 'violation', 'violations') and limit == 0:
        return 1_000_000 if measured <= 0 else -1_000_000 * int(round(max(1.0, measured)))
    delta = (measured - limit) if direction == 'min' else (limit - measured)
    denom = abs(limit) if abs(limit) > 1e-9 else 1.0
    raw = int(round((delta / denom) * 1_000_000))
    return max(-(2**50), min(2**50, raw))


def compile_evidence_graph(
    *,
    project: str,
    epoch: int,
    candidate_id: str = 'cand_current',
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
    proj = _clean_str(project, 'project', 120)
    ep = _int_val(epoch, 'epoch')
    if ep < 1:
        raise ValueError('epoch must be >= 1')
    cand = _clean_str(candidate_id, 'candidate_id', 64)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def add_node(nid: str, kind: str, origin: str, scope: str, status: str, summary: str,
                 attrs: dict[str, Any] | None = None) -> str:
        if kind not in NODE_KINDS or origin not in ORIGINS:
            raise ValueError(f'invalid node kind/origin: {kind}/{origin}')
        if nid in seen_ids:
            raise ValueError(f'duplicate evidence graph node id: {nid}')
        seen_ids.add(nid)
        nodes.append({
            'id': nid,
            'kind': kind,
            'origin': origin,
            'scope': _opt_str(scope, 64) or 'Top',
            'status': _opt_str(status, 32) or 'Recorded',
            'summary': _opt_str(summary, 240) or nid,
            'attrs': attrs or {},
        })
        return nid

    def add_edge(src: str, dst: str, kind: str) -> None:
        if kind not in EDGE_KINDS:
            raise ValueError(f'invalid edge kind: {kind}')
        edges.append({'from': src, 'to': dst, 'kind': kind})

    # 1. Current candidate Artifact & Superseded Trial Lineage (Micro / Meso Loops)
    cur_art_id = add_node(
        f'ART:{cand}', 'Artifact', 'mechanical', 'Top', 'Active',
        f'Current candidate {cand} (Epoch {ep})',
        {'candidate_id': cand, 'epoch': ep},
    )

    trial_rows: list[dict[str, Any]] = []
    for idx, tr in enumerate(trials or [], 1):
        tid = _opt_str(tr.get('trial_id') or f'trial_{idx:03d}', 48)
        t_work = _opt_str(tr.get('work') or 'Top', 48)
        t_res = 'Pass' if tr.get('result') == 'Pass' else 'Fail'
        t_dut = _opt_str(tr.get('dut_sha256'), 64)
        if t_dut:
            hex_digest(t_dut, 'trial.dut_sha256')
        t_commit = _opt_str(tr.get('candidate_commit'), 40)
        reasons = [_opt_str(r, 120) for r in (tr.get('reasons') or []) if _opt_str(r, 120)]
        summary = _opt_str(tr.get('summary') or (', '.join(reasons) if reasons else f'{t_work} {t_res}'), 220)
        is_current = (tid == cand) or (bool(tr.get('is_current')))
        art_status = 'Active' if is_current else 'Superseded'
        t_art_id = cur_art_id if is_current else add_node(
            f'ART:{tid}', 'Artifact', 'mechanical', t_work, art_status,
            f'Trial {tid} ({t_work}): {t_res}',
            {'trial_id': tid, 'candidate_commit': t_commit, 'dut_sha256': t_dut, 'result': t_res},
        )
        ver_id = add_node(
            f'VER:trial:{idx:03d}', 'Verification', 'mechanical', t_work, t_res,
            f'{tid}: {summary}',
            {'reasons': reasons, 'dut_sha256': t_dut},
        )
        add_edge(t_art_id, ver_id, 'produces')
        if not is_current:
            if t_res == 'Fail':
                add_edge(ver_id, t_art_id, 'falsifies')
            dec_id = add_node(
                f'DEC:supersede:{idx:03d}', 'Decision', 'mechanical', t_work, 'Applied',
                _opt_str(tr.get('resolution') or f'Superseded {tid} ({summary}) -> {cand}', 220),
                {'from_trial': tid, 'to_candidate': cand},
            )
            add_edge(dec_id, t_art_id, 'supersedes')
            add_edge(dec_id, cur_art_id, 'decides')
        if tr.get('unverified_hypothesis'):
            hyp_id = add_node(
                f'DEC:ai_hyp:{idx:03d}', 'Decision', 'ai_unverified', t_work, 'Advisory',
                _opt_str(tr['unverified_hypothesis'], 220),
                {'trial_id': tid},
            )
            add_edge(hyp_id, t_art_id, 'supports')
        trial_rows.append({
            'trial_id': tid,
            'work': t_work,
            'result': t_res,
            'dut_sha256': t_dut,
            'candidate_commit': t_commit,
            'summary': summary,
            'resolution': _opt_str(tr.get('resolution') or ('現行候補' if is_current else f'{cand} で修正'), 160),
            'is_current': is_current,
        })

    # 2. Explicit Assumptions & Mechanical DUT Equivalence Extraction
    for idx, asm in enumerate(assumptions or [], 1):
        aid = _opt_str(asm.get('id') or f'ASM-{idx:02d}', 48)
        scope = _opt_str(asm.get('scope') or 'Top', 48)
        verified = bool(asm.get('verified', False))
        origin = str(asm.get('origin') or 'mechanical')
        if origin not in ORIGINS:
            origin = 'mechanical'
        if origin == 'ai_unverified':
            verified = False
        st = 'Verified' if verified else 'Unverified'
        asm_node = add_node(
            f'ASM:{aid}', 'Assumption', origin, scope, st,
            _opt_str(asm.get('summary') or aid, 220),
            {'verified': verified, 'exclusion': bool(asm.get('exclusion', False))},
        )
        add_edge(cur_art_id, asm_node, 'assumes')
        if not verified and bool(asm.get('must_verify_before_tapeout', False)):
            r_id = add_node(
                f'RSK:asm:{aid}', 'Risk', 'mechanical', scope, 'Open',
                f'未検証の必須前提 ({aid}): {_opt_str(asm.get("summary"), 180)}',
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': f'PND-ASM-{aid}',
                    'category': 'Unverified Assumption',
                    'resolution': 'テープアウト前に検証または明示的な境界契約へ昇格が必要（Waiver 代替不可）',
                },
            )
            add_edge(asm_node, r_id, 'exposes_risk')

    dut_by_scope: dict[str, set[str]] = defaultdict(set)
    missing_dut_checks: list[tuple[str, str]] = []
    binding_rows: list[dict[str, Any]] = []
    for idx, cb in enumerate(check_bindings or [], 1):
        scope = _opt_str(cb.get('scope') or cb.get('work') or 'Top', 48)
        chk = _opt_str(cb.get('check') or f'check_{idx}', 64)
        dut_sha = _opt_str(cb.get('dut_sha256'), 64)
        tb_sha = _opt_str(cb.get('tb_sha256'), 64)
        if dut_sha:
            hex_digest(dut_sha, f'check_bindings[{chk}].dut_sha256')
            dut_by_scope[scope].add(dut_sha)
        elif require_dut_sha256:
            missing_dut_checks.append((scope, chk))
        if tb_sha:
            hex_digest(tb_sha, f'check_bindings[{chk}].tb_sha256')
        evi_id = add_node(
            f'EVI:bind:{idx:02d}', 'Evidence', 'mechanical', scope, 'Recorded',
            f'{scope} · {chk} binding',
            {'check': chk, 'dut_sha256': dut_sha, 'tb_sha256': tb_sha},
        )
        add_edge(cur_art_id, evi_id, 'produces')
        binding_rows.append({'scope': scope, 'check': chk, 'dut_sha256': dut_sha, 'tb_sha256': tb_sha})

    for scope, shas in sorted(dut_by_scope.items()):
        if len(shas) > 1:
            asm_m = add_node(
                f'ASM:dut_eq:{scope}', 'Assumption', 'mechanical', scope, 'Violated',
                f'{scope} の複数テストベンチ間で DUT ネットリスト SHA-256 が不一致（{len(shas)} 種の異なる回路を別々に測定）',
                {'verified': False, 'dut_hashes': sorted(shas)},
            )
            rsk_m = add_node(
                f'RSK:dut_eq:{scope}', 'Risk', 'mechanical', scope, 'Open',
                f'{scope}: テストベンチ間 DUT 不一致（暗黙の回路差分を検出 — 同一 DUT で全検証を再実行必須）',
                {
                    'risk_class': 'HARD_BLOCKER',
                    'code': f'BLK-DUT-{scope}',
                    'category': 'DUT Equivalence Mismatch',
                    'resolution': '全テストベンチ（AC/過渡/PSRR/LVS/PEX）で完全に同一の DUT ハッシュを検証すること（Waiver 不可）',
                },
            )
            add_edge(asm_m, rsk_m, 'exposes_risk')

    for scope, chk in missing_dut_checks:
        add_node(
            f'RSK:dut_missing:{scope}:{chk}', 'Risk', 'mechanical', scope, 'Open',
            f'{scope} · {chk}: DUT ネットリスト SHA-256 が未報告のため同一回路検証を証明できません',
            {
                'risk_class': 'PENDING_CHECK',
                'code': f'PND-DUT-{chk[:12]}',
                'category': 'Unbound DUT Hash',
                'resolution': '測定オラクルから dut_sha256 を出力して同一性を証明すること（Waiver 代替不可）',
            },
        )

    # 3. Merkle DAG Stale / Unlock State Integration
    stale_scopes: set[str] = set()
    for node_id, st_info in sorted((dag_states or {}).items()):
        st = str(st_info.get('status') or 'Unverified')
        if st in ('Stale', 'Unverified'):
            stale_scopes.add(node_id)
            reason_str = ', '.join(str(r) for r in (st_info.get('reasons') or [st]))
            add_node(
                f'RSK:dag:{node_id}', 'Risk', 'mechanical', node_id, 'Open',
                f'DAG ノード {node_id} が {st}（理由: {reason_str}）のため下流の主張は未確定',
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': f'PND-DAG-{node_id}',
                    'category': f'DAG {st}',
                    'resolution': f'{node_id} を現在の凍結入力に対して再検証し Valid にすること（Waiver 不可）',
                },
            )

    # 4. Layer-0 CI Structural Gates
    l0 = layer0_ci or {}
    if l0:
        if not l0.get('hg1_freeze_intact', True):
            add_node(
                'RSK:l0:freeze', 'Risk', 'mechanical', 'Top', 'Open',
                'HG1 凍結契約またはテストベンチの改ざん・ハッシュ不一致を検出',
                {
                    'risk_class': 'HARD_BLOCKER',
                    'code': 'BLK-FREEZE',
                    'category': 'HG1 Freeze Integrity',
                    'resolution': 'HG1 凍結ハッシュと一致する環境で全 CI を再実行すること（Waiver 不可）',
                },
            )
        raw_nodes = l0.get('nodes') or l0.get('node_results') or []
        any_node_risk = False
        for n in raw_nodes:
            nid = str(n.get('id') or n.get('node') or 'Node')
            stage_keys = [k for k in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim') if k in n]
            failed_stages = []
            pending_stages = []
            for k in stage_keys:
                sv = str(n[k] or '').strip().upper()
                if not sv:
                    pending_stages.append(f'{k}=EMPTY')
                elif sv.startswith(('FAIL', 'BLOCK', 'ERROR')) or 'FAILED' in sv or 'VIOLATION' in sv:
                    failed_stages.append(f'{k}={n[k]}')
                elif not (sv in ('N/A', 'NA', '0') or sv.startswith(('PASS', 'CLEAN', 'MATCH', 'OK'))):
                    pending_stages.append(f'{k}={n[k]}')
            if failed_stages:
                any_node_risk = True
                add_node(
                    f'RSK:l0:node_fail:{nid}', 'Risk', 'mechanical', nid, 'Open',
                    f'ノード {nid} の自動サインオフで FAIL を検出 ({", ".join(failed_stages)})',
                    {
                        'risk_class': 'HARD_BLOCKER',
                        'code': f'BLK-NODE-{nid}',
                        'category': 'Automated Signoff',
                        'resolution': f'{nid} の物理・電気違反を解消すること（Waiver 不可）',
                    },
                )
            elif pending_stages or (n.get('can_tapeout') is False):
                any_node_risk = True
                detail = f' ({", ".join(pending_stages)})' if pending_stages else ''
                add_node(
                    f'RSK:l0:node_pnd:{nid}', 'Risk', 'mechanical', nid, 'Open',
                    f'ノード {nid} の必須サインオフ工程が未完了{detail}',
                    {
                        'risk_class': 'PENDING_CHECK',
                        'code': f'PND-NODE-{nid}',
                        'category': 'Automated Signoff Pending',
                        'resolution': f'{nid} の全必須サインオフ工程を完了させること（Waiver 代替不可）',
                    },
                )
        if l0.get('all_can_tapeout') is False and not any_node_risk:
            unready = [str(n.get('id') or n.get('node') or '?') for n in raw_nodes if not n.get('can_tapeout')]
            add_node(
                'RSK:l0:unready', 'Risk', 'mechanical', 'Top', 'Open',
                f'Layer-0 自動サインオフ未通過 ({", ".join(unready) or "all_can_tapeout=false"})',
                {
                    'risk_class': 'HARD_BLOCKER',
                    'code': 'BLK-L0',
                    'category': 'Automated Signoff',
                    'resolution': '全必須ノードの Automated Signoff を通過させること（Waiver 不可）',
                },
            )
        for idx, chk in enumerate(l0.get('must_checks') or [], 1):
            if not chk.get('passed', False):
                cid = _opt_str(chk.get('contract_id') or f'C{idx:02d}', 32)
                add_node(
                    f'RSK:l0:must:{idx:02d}', 'Risk', 'mechanical', cid, 'Open',
                    f'{chk["metric"]}: {chk["worst_measured"]} ({chk["worst_corner"]}) が Must {chk["must_limit"]} 未達',
                    {
                        'risk_class': 'HARD_BLOCKER',
                        'code': f'BLK-{cid}',
                        'category': 'Hard Spec Violation',
                        'resolution': 'Local Fix で Hard Spec を満たすよう修正し再検証すること（Waiver 不可）',
                    },
                )

    # 5. Requirements, Mechanical Measurements, Claims & Near-Cliff Calculation
    spec_rows: list[dict[str, Any]] = []
    for idx, req in enumerate(requirements or [], 1):
        scope = _opt_str(req.get('block') or req.get('scope') or 'Top', 48)
        name = _opt_str(req.get('name') or req.get('parameter') or f'Spec-{idx}', 80)
        tier = 'target' if str(req.get('spec_tier', 'hard')).lower() == 'target' else 'hard'
        direction = 'min' if req.get('direction') == 'min' else 'max'
        unit = _opt_str(req.get('unit'), 24)
        lim_f = float(req['limit'])
        meas_f = float(req['measured'])
        ppm = _margin_ppm(meas_f, lim_f, direction, unit)
        margin_display = _opt_str(req.get('margin_text'), 64)
        tone = _opt_str(req.get('tone'), 16)
        if not tone:
            tone = 'fail' if ppm < 0 else ('warn' if ppm < 150_000 else 'pass')
        passed = (tone != 'fail')

        req_id = add_node(
            f'REQ:{idx:02d}', 'Requirement', 'mechanical', scope, 'Frozen',
            f'{scope} · {name} ({">=" if direction == "min" else "<="} {req["limit"]} {unit})'.strip(),
            {'tier': tier, 'direction': direction, 'unit': unit, 'limit_str': str(req['limit'])},
        )
        evi_id = add_node(
            f'EVI:spec:{idx:02d}', 'Evidence', 'mechanical', scope, 'Measured',
            f'Worst={req["measured"]} {unit} @ {_opt_str(req.get("corner"), 64)}'.strip(),
            {
                'measured_str': str(req['measured']),
                'typ_str': '' if req.get('typ') is None else str(req['typ']),
                'corner': _opt_str(req.get('corner') or 'All PVT', 64),
                'margin_ppm': ppm,
                'margin_text': margin_display,
            },
        )
        ver_id = add_node(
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
        clm_id = add_node(
            f'CLM:spec:{idx:02d}', 'Claim', 'mechanical', scope, clm_status,
            f'{scope} · {name} meets {tier.upper()} specification',
            {'tier': tier, 'tone': tone, 'margin_ppm': ppm},
        )
        add_edge(clm_id, req_id, 'requires')
        add_edge(evi_id, ver_id, 'supports')
        if passed and scope not in stale_scopes:
            add_edge(ver_id, clm_id, 'verifies')
        elif not passed:
            add_edge(ver_id, clm_id, 'falsifies')
            if tier == 'hard':
                rsk_id = add_node(
                    f'RSK:spec:{idx:02d}', 'Risk', 'mechanical', scope, 'Open',
                    f'{name}: {req["measured"]} {unit} ({_opt_str(req.get("corner"), 48)}) が Hard Spec 未達 ({margin_display})'.strip(),
                    {
                        'risk_class': 'HARD_BLOCKER',
                        'code': f'BLK-SPEC-{idx:02d}',
                        'category': f'Hard Spec · {scope}',
                        'resolution': 'Local Fix で Hard Spec を満たすよう修正し再検証すること（Waiver 不可）',
                    },
                )
                add_edge(ver_id, rsk_id, 'exposes_risk')
            else:
                rsk_id = add_node(
                    f'RSK:target:{idx:02d}', 'Risk', 'mechanical', scope, 'Open',
                    f'{name}: 設計 Target ({req["limit"]} {unit}) に対し {req["measured"]} {unit} ({margin_display})',
                    {
                        'risk_class': 'ADVISORY',
                        'code': f'ADV-TGT-{idx:02d}',
                        'category': f'Design Target · {scope}',
                        'resolution': 'Hard Spec は適合済。残予算に余裕がある場合のみ改善検討',
                    },
                )
                add_edge(ver_id, rsk_id, 'exposes_risk')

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
            'corner': _opt_str(req.get('corner') or 'All PVT', 64),
            'margin_ppm': ppm,
            'margin_text': margin_display,
            'tone': tone,
            'claim_status': clm_status,
        })

    # 6. Verification Coverage Matrix
    cov_rows: list[dict[str, Any]] = []
    for idx, c in enumerate(coverage or [], 1):
        t_name = _clean_str(c.get('test') or f'Test-{idx}', 'coverage.test', 80)
        planned = max(0, _int_val(int(c.get('planned', 0)), 'coverage.planned'))
        executed = max(0, _int_val(int(c.get('executed', 0)), 'coverage.executed'))
        failed = max(0, _int_val(int(c.get('failed', 0)), 'coverage.failed'))
        required = bool(c.get('required', True))
        pct = int(round(executed * 100 / planned)) if planned > 0 else 100
        if failed > 0:
            st = 'FAIL'
            add_node(
                f'RSK:cov_fail:{idx:02d}', 'Risk', 'mechanical', 'Verification', 'Open',
                f'{t_name}: {failed} 件の失敗または収束不良を検出',
                {
                    'risk_class': 'HARD_BLOCKER',
                    'code': f'BLK-COV-{idx:02d}',
                    'category': 'Verification Failure',
                    'resolution': '失敗・非収束条件を解消して全件再実行すること（Waiver 不可）',
                },
            )
        elif required and executed < planned:
            st = 'PENDING'
            add_node(
                f'RSK:cov_pnd:{idx:02d}', 'Risk', 'mechanical', 'Verification', 'Open',
                f'{t_name}: 計画 {planned} 条件中 {executed} 条件のみ実行（網羅率 {pct}%）',
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': f'PND-COV-{idx:02d}',
                    'category': 'Incomplete Coverage',
                    'resolution': '未実行の必須条件を全件完走させること（Waiver 代替不可）',
                },
            )
        else:
            st = 'COMPLETE'
        add_node(
            f'VER:cov:{idx:02d}', 'Verification', 'mechanical', 'Verification', st,
            f'{t_name}: {executed}/{planned} executed ({pct}%), failed={failed}',
            {'planned': planned, 'executed': executed, 'failed': failed, 'coverage_pct': pct},
        )
        cov_rows.append({
            'test': t_name,
            'planned': planned,
            'executed': executed,
            'failed': failed,
            'coverage_pct': pct,
            'required': required,
            'status': st,
            'note': _opt_str(c.get('note'), 160),
        })

    # 7. Explicit Pending Checks, Waivable Risks & Advisories
    for idx, p in enumerate(pending_checks or [], 1):
        pid = _opt_str(p.get('id') or f'PND-{idx:02d}', 32)
        add_node(
            f'RSK:pnd:{idx:02d}', 'Risk', 'mechanical', _opt_str(p.get('category') or 'Signoff', 48), 'Open',
            _opt_str(p.get('summary') or p.get('rule') or pid, 220),
            {
                'risk_class': 'PENDING_CHECK',
                'code': pid,
                'category': _opt_str(p.get('category') or 'Pending Verification', 48),
                'resolution': _opt_str(p.get('resolution') or '製造リリース前に完了・証跡照合必須（Waiver 不可）', 200),
            },
        )

    l0 = layer0_ci or {}
    l1 = layer1_reviewer or {}
    aud = audit or {}

    # P0-06: Mandatory final top-level integration check driven by frozen DAG/contract/multi-block topology,
    # NOT fragile node-name substrings! Partial integrations (e.g. I_sub), Stale top nodes, missing measurement
    # evidence, and Waiver attempts are ALL blocked as non-waivable Pending Checks (PND-TOP-MIXED-SIGNAL).
    l0_nodes = [n for n in (l0.get('nodes') or []) if isinstance(n, dict)]
    if l0_nodes:
        raw_ipol = l0.get('integration_policy')
        ipol: dict[str, Any] = raw_ipol if isinstance(raw_ipol, dict) else {}
        design_kind = str(ipol.get('design_kind') or l0.get('design_kind') or '').strip().lower()
        explicit_top_id = str(ipol.get('top_integration_node') or l0.get('top_integration_node') or '').strip()
        required_work_ids = [str(w) for w in (ipol.get('required_work_ids') or []) if str(w)]
        top_covered_policy = [str(w) for w in (ipol.get('top_integration_covered_works') or []) if str(w)]

        _analog_hints = ('analog', 'vco', 'afe', 'ldo', 'pll', 'adc', 'dac', 'bias', 'comp', 'ota', 'bandgap', 'rx', 'tx', 'rf', 'pa', 'lna')
        _digital_hints = ('digital', 'rtl', 'counter', 'fsm', 'ctrl', 'decim', 'spi', 'i2c', 'mac', 'dsp', 'cpu', 'alu')
        _partial_re = re.compile(r'(?:^|_)sub(?:_|$)|partial', re.IGNORECASE)

        has_analog = False
        has_digital = False
        work_node_ids: list[str] = []
        integration_nodes: list[dict[str, Any]] = []
        for nd in l0_nodes:
            nid = str(nd.get('id') or '').strip()
            nid_low = nid.lower()
            ntype_low = str(nd.get('node_type') or '').strip().lower()
            dom_low = str(nd.get('domain') or '').strip().lower()
            is_integ = (
                (explicit_top_id and nid == explicit_top_id)
                or ntype_low == 'integration'
                or nid_low.startswith('i_')
                or nid_low in ('w_top', 'top', 'w_top_mixed', 'top_mixed')
            )
            if is_integ:
                integration_nodes.append(nd)
                continue
            work_node_ids.append(nid)
            if dom_low in ('analog', 'mixed') or 'analog' in ntype_low or any(h in nid_low for h in _analog_hints):
                has_analog = True
            if dom_low in ('digital', 'mixed') or 'digital' in ntype_low or any(h in nid_low for h in _digital_hints):
                has_digital = True

        eff_req_works = sorted(set(required_work_ids or work_node_ids))
        multi_block = len(eff_req_works) >= 2
        require_top_integration = (
            design_kind == 'mixed_signal'
            or l0.get('require_top_integration') is True
            or bool(explicit_top_id)
            or (has_analog and has_digital)
            or (multi_block and design_kind not in ('single_domain', 'single_block', 'analog_only', 'digital_only'))
        )

        if require_top_integration:
            def _is_final_top_candidate(tn: dict[str, Any]) -> tuple[bool, str]:
                tid = str(tn.get('id') or '').strip()
                if explicit_top_id and tid != explicit_top_id:
                    return False, f'{tid} は宣言された最終トップ統合ノード {explicit_top_id} ではありません'
                if not explicit_top_id and _partial_re.search(tid):
                    return False, f'{tid} は部分統合ノードであり最終トップ統合を代替できません'
                # An empty coverage list is a known result (zero Works covered), not absent information.
                # The declared top must prove coverage: with no record at all it covers nothing.
                known_coverage: list[list[str]] = []
                covered_raw = tn.get('covered_works')
                if isinstance(covered_raw, list):
                    known_coverage.append([str(x) for x in covered_raw if str(x)])
                if explicit_top_id and (not known_coverage or 'top_integration_covered_works' in ipol):
                    known_coverage.append(top_covered_policy)
                for covered in known_coverage:
                    missing_cov = sorted(set(eff_req_works) - set(covered))
                    if missing_cov:
                        return False, f'{tid} の依存範囲に必須ブロック {missing_cov} が含まれていません（部分統合）'
                if tn.get('can_tapeout') is not True:
                    return False, f'{tid} の can_tapeout が True ではありません'
                if isinstance(dag_states, dict) and tid in dag_states:
                    dst = str((dag_states[tid] or {}).get('status') or '')
                    if dst not in ('Pass', 'Valid'):
                        return False, f'{tid} の DAG 状態が {dst or "Unverified"} です'
                has_concrete_pass = False
                for fld in ('formal', 'sim', 'pre_sim', 'pex_post_sim', 'drc', 'lvs', 'status'):
                    val = str(tn.get(fld) or '').strip().upper()
                    if not val:
                        continue
                    if any(bad in val for bad in ('UNVERIFIED', 'PENDING', 'FAIL', 'STALE', 'SKIPPED', 'MISSING')):
                        return False, f'{tid}.{fld}={tn.get(fld)} が未完了または不合格です'
                    if val.startswith(('PASS', 'CLEAN', 'MATCH', 'OK')):
                        has_concrete_pass = True
                if not has_concrete_pass:
                    return False, f'{tid} に有効な検証合格証跡（drc/lvs/sim 等）がありません'
                return True, ''

            final_ok = False
            fail_reasons: list[str] = []
            for tn in integration_nodes:
                ok_tn, rsn = _is_final_top_candidate(tn)
                if ok_tn:
                    final_ok = True
                    break
                if rsn:
                    fail_reasons.append(rsn)

            if not final_ok:
                detail_msg = '; '.join(fail_reasons[:3]) if fail_reasons else '最終トップ統合ノードが未定義'
                add_node(
                    'RSK:mixed:top',
                    'Risk',
                    'mechanical',
                    'Top',
                    'Open',
                    f'多ブロック／混載構成の最終トップ統合検証が未成立です（{detail_msg}；Waiver 不可）。',
                    {
                        'risk_class': 'PENDING_CHECK',
                        'code': 'PND-TOP-MIXED-SIGNAL',
                        'category': 'Mixed-Signal Top Integration Unverified',
                        'resolution': '全必須ブロックを依存に含む最終トップ統合ゲート（I_top / integration_gate）を実行して Valid/Pass 証跡を取得してください（Waiver 解除不可）。',
                    },
                )

    if l1.get('verdict') == 'BLOCK' and int(l1.get('p0_count', 0)) > 0:
        add_node(
            'RSK:l1:p0', 'Risk', 'mechanical', 'PeerReview', 'Open',
            f'独立レビュアーが P0 指摘 {int(l1["p0_count"])} 件により BLOCK 判定',
            {
                'risk_class': 'HARD_BLOCKER',
                'code': 'BLK-REV-P0',
                'category': 'Independent Peer Review',
                'resolution': 'P0 指摘箇所を修正し独立再監査を通過させること',
            },
        )

    raw_waivers = waivable_risks if waivable_risks is not None else (aud.get('waivers') or [])
    for idx, w in enumerate(raw_waivers, 1):
        wid = _opt_str(w.get('id') or f'W-{idx:02d}', 32)
        cls = str(w.get('classification') or 'WAIVABLE_RISK').upper()
        if cls == 'PENDING_CHECK':
            add_node(
                f'RSK:wpnd:{idx:02d}', 'Risk', 'mechanical', _opt_str(w.get('source') or 'Pending', 48), 'Open',
                _opt_str(w.get('rule') or w.get('summary') or wid, 220),
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': wid,
                    'category': _opt_str(w.get('source') or 'Pending Check', 48),
                    'resolution': _opt_str(w.get('impact') or '完了必須（Waiver 不可）', 200),
                },
            )
        elif cls == 'ADVISORY':
            add_node(
                f'RSK:wadv:{idx:02d}', 'Risk', 'ai_unverified', _opt_str(w.get('source') or 'Advisory', 48), 'Open',
                _opt_str(w.get('rule') or wid, 220),
                {
                    'risk_class': 'ADVISORY',
                    'code': wid,
                    'category': 'Advisory',
                    'resolution': _opt_str(w.get('impact'), 200),
                },
            )
        else:
            add_node(
                f'RSK:waiv:{idx:02d}', 'Risk', 'mechanical', _opt_str(w.get('category') or w.get('source') or 'Risk', 48), 'Open',
                _opt_str(w.get('rule') or w.get('summary') or wid, 220),
                {
                    'risk_class': 'WAIVABLE_RISK',
                    'code': wid,
                    'category': _opt_str(w.get('category') or w.get('source') or 'Residual Risk', 48),
                    'impact': _opt_str(w.get('impact'), 200),
                    'reviewer_assessment': _opt_str(w.get('reviewer_assessment') or 'ACCEPTABLE_WITH_CAUTION', 48),
                    'resolution': 'Design Authority による明示的 ACCEPT または REJECT 裁定が必要',
                },
            )

    for idx, adv in enumerate(advisories or [], 1):
        aid = _opt_str(adv.get('id') or f'ADV-{idx:02d}', 32)
        add_node(
            f'RSK:adv:{idx:02d}', 'Risk', 'ai_unverified', 'Advisory', 'Open',
            _opt_str(adv.get('summary') or aid, 220),
            {'risk_class': 'ADVISORY', 'code': aid, 'category': _opt_str(adv.get('note') or 'Advisory', 48), 'resolution': ''},
        )
    for idx, f in enumerate(aud.get('findings') or [], 1):
        if str(f.get('severity', '')).upper() in ('P2', 'P3'):
            fid = _opt_str(f.get('id') or f'F-{idx:02d}', 32)
            add_node(
                f'RSK:fadv:{idx:02d}', 'Risk', 'ai_unverified', _opt_str(f.get('node') or 'Advisory', 48), 'Open',
                f'{_opt_str(f.get("node"), 32)}: {_opt_str(f.get("summary"), 190)}'.strip(': '),
                {'risk_class': 'ADVISORY', 'code': fid, 'category': _opt_str(f.get('category') or 'Advisory', 48), 'resolution': ''},
            )

    # 8. AI Unverified Commentary Nodes (strictly isolated from `verifies` edges!)
    if aud.get('rationale'):
        rev_node = add_node(
            'DEC:ai_reviewer', 'Decision', 'ai_unverified', 'PeerReview', 'Recorded',
            _opt_str(aud['rationale'], 240),
            {'role': 'Independent Peer Reviewer', 'model': _opt_str(l1.get('model_id') or aud.get('reviewer_model'), 80)},
        )
        add_edge(rev_node, cur_art_id, 'supports')

    ba = (l0.get('budget_accounting') if isinstance(l0, dict) else None) or {}
    hard_cap_cents = int(ba.get('hard_cap_usd_cents', 0))
    spent_cents = int(ba.get('spent_usd_cents', 0))
    max_cpu_min = int(ba.get('max_cpu_minutes', 0))
    spent_cpu_min = int(ba.get('spent_cpu_minutes', 0))
    att_used = int((attempt_budget or {}).get('used', ba.get('attempts_used', 0)))
    att_max = int((attempt_budget or {}).get('max', ba.get('max_attempts', 0)))
    deadline = _opt_str((attempt_budget or {}).get('deadline'), 64)

    bud_dict = {
        'hard_cap_usd_cents': hard_cap_cents,
        'spent_usd_cents': spent_cents,
        'remaining_usd_cents': max(0, hard_cap_cents - spent_cents),
        'remaining_pct': int(round(max(0, hard_cap_cents - spent_cents) * 100 / max(1, hard_cap_cents))) if hard_cap_cents else 0,
        'remaining_cpu_minutes': max(0, max_cpu_min - spent_cpu_min),
        'attempts_used': att_used,
        'attempts_max': att_max,
        'attempts_exhausted': att_max > 0 and att_used >= att_max,
        'deadline': deadline,
    }
    hard_blk_cnt = sum(1 for n in nodes if n['kind'] == 'Risk' and n['attrs'].get('risk_class') == 'HARD_BLOCKER')
    pnd_chk_cnt = sum(1 for n in nodes if n['kind'] == 'Risk' and n['attrs'].get('risk_class') == 'PENDING_CHECK')
    rev_verdict = _opt_str(l1.get('verdict') or aud.get('verdict') or 'PASS_TO_HUMAN', 32)
    all_can_tp = bool(l0.get('all_can_tapeout', True)) if l0 else True
    frz_intact = bool(l0.get('hg1_freeze_intact', True)) if l0 else True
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
        'nodes': nodes,
        'edges': edges,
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


def compile_hg1_evidence_graph(
    *,
    intent_spec: dict[str, Any],
    ralplan: dict[str, Any],
    plan: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict[str, Any] | None = None,
    spec_traceability: dict[str, Any] | None = None,
    bayesian_priors: dict[str, Any] | None = None,
    max_ambiguity_permille: int | None = None,
    min_dimension_clarity_permille: int | None = None,
    min_reserve_permille: int | None = None,
    interview_skipped: bool = False,
) -> dict[str, Any]:
    """Compile Pre-HG1 Evidence Graph G_HG1 from Stage-1 IntentSpec + Stage-2 Ralplan consensus."""
    gate = evaluate_pre_hg1_gate(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        contract=contract,
        models=models,
        expected_snapshot_sha256=expected_snapshot_sha256,
        prior_guards=prior_guards,
        spec_traceability=spec_traceability,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        min_reserve_permille=min_reserve_permille,
        interview_skipped=interview_skipped,
    )
    proj = _clean_str(intent_spec['project'], 'project', 120)
    ep = _int_val(intent_spec['epoch'], 'epoch')
    last_iter = ralplan['iterations'][-1]
    bp = last_iter['planner_blueprint']
    fe_rep = last_iter['feasibility_evidence']['report']
    ws_ev = last_iter['walking_skeleton_evidence']
    ch_rev = last_iter['challenger_review']
    cr_rev = last_iter['critic_review']
    snap_sha = last_iter['snapshot_sha256']
    cand = f'hg1_rev_{ep:02d}'

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def add_node(nid: str, kind: str, origin: str, scope: str, status: str, summary: str,
                 attrs: dict[str, Any] | None = None) -> str:
        if kind not in NODE_KINDS or origin not in ORIGINS:
            raise ValueError(f'invalid node kind/origin: {kind}/{origin}')
        if nid in seen_ids:
            raise ValueError(f'duplicate evidence graph node id: {nid}')
        seen_ids.add(nid)
        nodes.append({
            'id': nid,
            'kind': kind,
            'origin': origin,
            'scope': _opt_str(scope, 64) or 'Top',
            'status': _opt_str(status, 32) or 'Recorded',
            'summary': _opt_str(summary, 240) or nid,
            'attrs': attrs or {},
        })
        return nid

    def add_edge(src: str, dst: str, kind: str) -> None:
        if kind not in EDGE_KINDS:
            raise ValueError(f'invalid edge kind: {kind}')
        edges.append({'from': src, 'to': dst, 'kind': kind})

    cur_art_id = add_node(
        f'ART:{cand}',
        'Artifact',
        'mechanical',
        'Top',
        'Active',
        f'HG1 Freeze Baseline Rev. {ep} ({proj})',
        {'candidate_id': cand, 'epoch': ep, 'snapshot_sha256': snap_sha},
    )

    # 1. Evaluated Architecture Options (Selected vs Ruled-Out via Feasibility Probe)
    bp_opts_by_id = {o['option_id']: o for o in bp['options']}
    trial_rows: list[dict[str, Any]] = []
    alt_rows: list[dict[str, Any]] = []
    for idx, f_opt in enumerate(fe_rep['options_evaluated'], 1):
        oid = f_opt['option_id']
        is_sel = (f_opt['status'] == 'SELECTED') and (fe_rep['verdict'] != 'INFEASIBLE')
        bp_o = bp_opts_by_id.get(oid) or {}
        t_res = 'Pass' if is_sel else 'Fail'
        art_id = cur_art_id if is_sel else add_node(
            f'ART:opt:{idx:02d}',
            'Artifact',
            'mechanical',
            'Architecture',
            'Superseded',
            f'{f_opt["title"]} ({f_opt["status"]})',
            {'option_id': oid, 'status': f_opt['status']},
        )
        ver_id = add_node(
            f'VER:opt:{idx:02d}',
            'Verification',
            'mechanical',
            'Architecture',
            t_res,
            f'{oid}: {f_opt["key_metrics"]} — {f_opt["verdict_reason"]}',
            {'option_id': oid, 'dag_wave_summary': f_opt['dag_wave_summary']},
        )
        add_edge(art_id, ver_id, 'produces')
        if not is_sel:
            add_edge(ver_id, art_id, 'falsifies')
            dec_id = add_node(
                f'DEC:opt:{idx:02d}',
                'Decision',
                'mechanical',
                'Architecture',
                'Applied',
                f'棄却: {f_opt["title"]} ({f_opt["verdict_reason"]})',
                {'ruled_out_option': oid},
            )
            add_edge(dec_id, art_id, 'supersedes')
            add_edge(dec_id, cur_art_id, 'decides')
        trial_rows.append({
            'trial_id': oid,
            'work': 'Architecture',
            'result': t_res,
            'dut_sha256': '',
            'candidate_commit': '',
            'summary': f'{f_opt["title"]} · {f_opt["key_metrics"]}',
            'resolution': '採用アーキテクチャ' if is_sel else f_opt['verdict_reason'],
            'is_current': is_sel,
        })
        alt_rows.append({
            'option_id': oid,
            'title': f_opt['title'],
            'status': 'SELECTED' if is_sel else 'RULED_OUT',
            'dag_wave_summary': f_opt['dag_wave_summary'],
            'key_metrics': f_opt['key_metrics'],
            'pros': list(bp_o.get('pros') or []),
            'cons': list(bp_o.get('cons') or []),
            'verdict_reason': f_opt['verdict_reason'],
        })

    # 2. Feasibility Bounds -> Requirements, Mechanical Evidence, Claims & Near-Cliff Top 3
    spec_rows: list[dict[str, Any]] = []
    for idx, b in enumerate(fe_rep['analytical_bounds'], 1):
        scope = _opt_str(b['block'], 48) or 'Top'
        name = _opt_str(b['parameter'], 80)
        direction = b['direction']
        unit = _opt_str(b['unit'], 24)
        ppm = scaled_margin_ppm(b['predicted_worst_scaled'], b['hard_limit_scaled'], direction, unit)
        passed = bool(b['passed'])
        tone = 'fail' if not passed else ('warn' if ppm < 150_000 else 'pass')

        req_id = add_node(
            f'REQ:{idx:02d}',
            'Requirement',
            'mechanical',
            scope,
            'CandidateFreeze',
            f'{scope} · {name} ({">=" if direction == "min" else "<="} {b["hard_limit_text"]} {unit})'.strip(),
            {'tier': 'hard', 'direction': direction, 'unit': unit, 'limit_str': b['hard_limit_text']},
        )
        evi_id = add_node(
            f'EVI:feas:{idx:02d}',
            'Evidence',
            'mechanical',
            scope,
            'Probed',
            f'Feasibility Worst={b["predicted_worst_text"]} {unit} @ {b["worst_condition"]}'.strip(),
            {'margin_ppm': ppm, 'margin_text': b['margin_text'], 'raw_sha256': fe_rep['raw_sha256']},
        )
        ver_id = add_node(
            f'VER:feas:{idx:02d}',
            'Verification',
            'mechanical',
            scope,
            'Pass' if passed else 'Fail',
            f'{name}: {"PASS" if passed else "FAIL"} ({b["margin_text"]})',
            {'margin_ppm': ppm, 'tone': tone},
        )
        clm_status = 'Verified' if passed else 'Falsified'
        clm_id = add_node(
            f'CLM:feas:{idx:02d}',
            'Claim',
            'mechanical',
            scope,
            clm_status,
            f'{scope} · {name} physically feasible under worst corner',
            {'tier': 'hard', 'tone': tone, 'margin_ppm': ppm},
        )
        add_edge(clm_id, req_id, 'requires')
        add_edge(evi_id, ver_id, 'supports')
        if passed:
            add_edge(ver_id, clm_id, 'verifies')
        else:
            add_edge(ver_id, clm_id, 'falsifies')

        spec_rows.append({
            'id': b['id'],
            'block': scope,
            'name': name,
            'tier': 'hard',
            'direction': direction,
            'unit': unit,
            'limit_str': b['hard_limit_text'],
            'typ_str': '—',
            'measured_str': b['predicted_worst_text'],
            'corner': b['worst_condition'],
            'margin_ppm': ppm,
            'margin_text': b['margin_text'],
            'tone': tone,
            'claim_status': clm_status,
        })

    target_spec_rows: list[dict[str, Any]] = []
    for sp in intent_spec['specifications']:
        target_spec_rows.append({
            'id': sp['id'],
            'block': sp['block'],
            'parameter': sp['parameter'],
            'tier': sp['tier'],
            'direction': sp['direction'],
            'limit_text': sp['limit_text'],
            'target_text': _opt_str(sp.get('target_text') or ('—' if sp['tier'] == 'hard' else sp['limit_text']), 48),
            'unit': sp['unit'],
            'conditions': sp['conditions'],
        })

    # 3. Walking Skeleton & Integrity Lock Bindings
    rp_policy = gate['ralplan']['reserve_policy']
    axis_reserves = list(gate['ralplan']['feasibility'].get('axis_reserves') or [])
    req_res_permille = int(rp_policy['min_reserve_permille'])
    unimpl_works = list(ws_ev.get('unimplemented_works') or [])
    neg_only_works = dict(ws_ev.get('negative_only_works') or {})
    if ws_ev.get('oracle_controls_passed') is True:
        plumbing_detail = (
            f'正負フィクスチャ検証 PASS（{len(ws_ev["executed_works"])} Work）'
            + (f' ／ 未実装 Work: {", ".join(unimpl_works)}' if unimpl_works else '')
            + (
                f' ／ ⚠️ 良品未確認 (negative_only): {", ".join(sorted(neg_only_works))}'
                if neg_only_works
                else ''
            )
        )
    else:
        plumbing_detail = f'疎通確認済 Work: {", ".join(ws_ev["executed_works"]) or "未実行"}'
    b_reasons = list(ws_ev.get('budget_check_reasons') or [])
    if b_reasons:
        plumbing_detail += f' ／ A_budget_check: {", ".join(b_reasons)}'
    min_raw_pm = int(gate['ralplan']['feasibility'].get('min_raw_reserve_permille', gate['ralplan']['feasibility']['min_axis_reserve_permille']))
    min_ax_pm = int(gate['ralplan']['feasibility']['min_axis_reserve_permille'])

    def _pm_txt(val: int) -> str:
        s = '-' if val < 0 else ''
        av = abs(val)
        return f'{s}{av // 10}.{av % 10}%'

    axis_brief = ' / '.join(
        f'{r["axis"]}: 実余白 {_pm_txt(r["raw_reserve_permille"])}'
        + (f' (補正後 {_pm_txt(r["effective_reserve_permille"])})' if r['fixed_committed_amount'] > 0 else '')
        + f' vs 基準 {_pm_txt(r["required_permille"])}'
        for r in axis_reserves
    )
    res_detail = axis_brief or f'実余白最小: {_pm_txt(min_raw_pm)}（補正後最小: {_pm_txt(min_ax_pm)}）'
    if rp_policy.get('customized'):
        res_detail += f' ／ 凍結 policy 理由: {rp_policy["rationale"]}'
    res_check_label = (
        'Physical Budget Reserve (Per-Axis Frozen Policy)'
        if rp_policy.get('customized')
        else f'Physical Budget Reserve (>= {_pm_txt(req_res_permille)})'
    )
    if ws_ev['l1_passed'] and not ws_ev['l1_blockers']:
        l1_detail = (
            '全ツールチェーン貫通＋L1 正負対照フィクスチャ検証 PASS (blockers: 0)'
            if ws_ev.get('l1_controls_passed') is True
            else '全ツールチェーン貫通 (blockers: 0) ※L1 負対照フィクスチャ未設定（run_l1.py の検出能力は未実証）'
        )
    else:
        l1_detail = ', '.join(ws_ev['l1_blockers']) or 'Failed'
    skeleton_rows = [
        {
            'check': 'EDA Flow & Minimal Cell (L1)',
            'status': 'PASS' if (ws_ev['l1_passed'] and not ws_ev['l1_blockers']) else 'FAIL',
            'detail': l1_detail,
        },
        {
            'check': 'Multi-Wave Work Verification Plumbing',
            'status': 'PASS' if (ws_ev['dag_dry_run_passed'] and ws_ev['executed_works'] and not ws_ev['failed_works']) else 'FAIL',
            'detail': plumbing_detail,
        },
        {
            'check': 'Testbench Write-Scope Tamper Lock',
            'status': 'PASS' if ws_ev['write_scope_tamper_rejected'] else 'FAIL',
            'detail': ws_ev['tamper_probe_detail'],
        },
        {
            'check': res_check_label,
            'status': 'PASS' if gate['ralplan']['feasibility']['reserve_ok'] else 'FAIL',
            'detail': res_detail,
        },
    ]
    binding_rows: list[dict[str, Any]] = []
    for idx, s_row in enumerate(skeleton_rows, 1):
        ver_s = add_node(
            f'VER:skel:{idx:02d}',
            'Verification',
            'mechanical',
            'Readiness',
            'Pass' if s_row['status'] == 'PASS' else 'Fail',
            f'{s_row["check"]}: {s_row["status"]} ({s_row["detail"]})',
            {'status': s_row['status']},
        )
        add_edge(cur_art_id, ver_s, 'produces')
    if ws_ev['oracle_tree_sha256']:
        binding_rows.append({
            'scope': 'Top',
            'check': 'frozen_verification_tree',
            'dut_sha256': '',
            'tb_sha256': ws_ev['oracle_tree_sha256'],
        })

    # 4. Planned Coverage, Signoff Plot Plan & Pre-Mortem Bindings
    cov_rows: list[dict[str, Any]] = []
    for idx, cv in enumerate(bp['planned_coverage'], 1):
        cov_rows.append({
            'test_id': cv['test_id'],
            'test': cv['test'],
            'work': cv['work'],
            'planned': cv['planned'],
            'executed': cv['planned'] if ws_ev['dag_dry_run_passed'] else 0,
            'failed': 0,
            'coverage_pct': 100,
            'required': True,
            'require_dut_sha256': cv['require_dut_sha256'],
            'status': 'FROZEN_PLAN',
            'note': cv['note'],
        })

    # 5. Assumptions & 4-Tier Risks (Lossless Projection Invariant)
    seen_asm: set[str] = set()
    for asm in bp['assumptions_and_exclusions']:
        aid = asm['id']
        seen_asm.add(aid)
        st = 'Verified' if (not asm['accepted_at_hg1'] and asm['must_verify_in_work']) else 'Unverified'
        asm_node = add_node(
            f'ASM:{aid}',
            'Assumption',
            'mechanical',
            asm['scope'],
            st,
            asm['summary'],
            {'accepted_at_hg1': asm['accepted_at_hg1'], 'must_verify_in_work': asm['must_verify_in_work']},
        )
        add_edge(cur_art_id, asm_node, 'assumes')
    for ex in intent_spec.get('exclusions') or []:
        if ex['id'] not in seen_asm:
            asm_node = add_node(
                f'ASM:{ex["id"]}',
                'Assumption',
                'mechanical',
                ex['scope'],
                'Unverified',
                ex['summary'],
                {'accepted_at_hg1': True, 'must_verify_in_work': False},
            )
            add_edge(cur_art_id, asm_node, 'assumes')

    seen_risk_codes: set[str] = set()

    def _emit_risk(idx_num: int, r_cls: str, item: dict[str, Any], origin: str = 'mechanical') -> None:
        code = str(item.get('code') or f'{r_cls[:3]}-{idx_num:02d}')
        if code in seen_risk_codes:
            return
        seen_risk_codes.add(code)
        add_node(
            f'RSK:{r_cls.lower()}:{idx_num:02d}',
            'Risk',
            origin,
            _opt_str(item.get('scope') or 'Top', 48),
            'Open',
            _opt_str(item.get('summary') or code, 230),
            {
                'risk_class': r_cls,
                'code': code,
                'category': _opt_str(item.get('category') or r_cls, 48),
                'impact': _opt_str(item.get('impact') or item.get('resolution') or '', 200),
                'resolution': _opt_str(item.get('resolution') or '', 200),
                'reviewer_assessment': 'ACCEPTABLE_WITH_CAUTION',
            },
        )

    for i_b, r_b in enumerate(gate['hard_blockers'], 1):
        _emit_risk(i_b, 'HARD_BLOCKER', r_b, 'mechanical')
    for i_p, r_p in enumerate(gate['pending_checks'], 1):
        _emit_risk(i_p, 'PENDING_CHECK', r_p, 'mechanical')
    for i_w, r_w in enumerate(gate['waivable_risks'], 1):
        _emit_risk(i_w, 'WAIVABLE_RISK', r_w, 'mechanical')
    for i_a, r_a in enumerate(gate['advisories'], 1):
        _emit_risk(i_a, 'ADVISORY', r_a, 'ai_unverified')

    # 6. Isolated AI Unverified Commentary Nodes (Planner ADR, Challenger Steelman, Cross-Vendor Critic)
    adr_node = add_node(
        'DEC:ai_planner_adr',
        'Decision',
        'ai_unverified',
        'Architecture',
        'Recorded',
        f'{bp["adr"]["decision"]} — {bp["adr"]["why_chosen"]}',
        {'role': 'System Architect (ADR)', 'model': _opt_str((models or {}).get('prism-architect'), 80)},
    )
    add_edge(adr_node, cur_art_id, 'supports')

    chal_node = add_node(
        'DEC:ai_challenger',
        'Decision',
        'ai_unverified',
        'Architecture',
        'Recorded',
        ch_rev['steelman_summary'],
        {'role': 'Architecture Challenger (Steelman Check)', 'model': ch_rev['model']},
    )
    add_edge(chal_node, cur_art_id, 'supports')

    crit_node = add_node(
        'DEC:ai_critic',
        'Decision',
        'ai_unverified',
        'PeerReview',
        'Recorded',
        cr_rev['rationale'],
        {'role': 'Independent Cross-Vendor Reviewer', 'model': cr_rev['model']},
    )
    add_edge(crit_node, cur_art_id, 'supports')

    cb = (plan.get('compute_budget') if isinstance(plan, dict) else None) or {}
    ap = (plan.get('abort_policy') if isinstance(plan, dict) else None) or {}
    sc = intent_spec['spend_cap']
    hard_cap_cents = int(cb.get('hard_cap_usd_cents') or sc['hard_cap_usd_cents'])
    max_cpu_min = int(cb.get('max_cpu_minutes') or sc['max_cpu_minutes'])
    bud_dict = {
        'hard_cap_usd_cents': hard_cap_cents,
        'spent_usd_cents': 0,
        'remaining_usd_cents': hard_cap_cents,
        'remaining_pct': 100 if hard_cap_cents > 0 else 0,
        'remaining_cpu_minutes': max_cpu_min,
        'attempts_used': 0,
        'attempts_max': max(
            (int(t.get('max_attempts', 0)) for t in ((plan or {}).get('subagent_tasks') or {}).values()),
            default=4,
        ),
        'attempts_exhausted': False,
        'deadline': '',
        'warn_pct': int(cb.get('warn_pct', 80)),
        'stop_pct': int(cb.get('stop_pct', 100)),
        'reserve_pct': int(cb.get('reserve_pct', 15)),
        'stagnation_limit': int(ap.get('stagnation_limit', 3)),
        'physical_impossibility_pct': int(ap.get('physical_impossibility_pct', 30)),
    }

    loop_posterior = evaluate_loop_regret(
        specs=spec_rows,
        coverage=cov_rows,
        trials=trial_rows,
        hard_blocker_count=len(gate['hard_blockers']),
        pending_check_count=len(gate['pending_checks']),
        budget_state=bud_dict,
        fallback_shippable=False,
        regret_policy=(plan or {}).get('regret_policy') if isinstance(plan, dict) else None,
        priors=bayesian_priors,
    )

    graph = {
        'schema': GRAPH_SCHEMA,
        'project': proj,
        'epoch': ep,
        'candidate_id': cand,
        'nodes': nodes,
        'edges': edges,
        'tables': {
            'specs': spec_rows,
            'target_specs': target_spec_rows,
            'spec_coverage': list((gate.get('spec_coverage') or {}).get('coverage_entries') or []),
            'coverage': cov_rows,
            'trials': trial_rows,
            'alternatives': alt_rows,
            'bindings': binding_rows,
            'plot_plan': list(bp['plot_plan']),
            'pre_mortem': gate['ralplan']['pre_mortem_bindings'],
            'skeleton_checks': skeleton_rows,
            'budget_envelope': fe_rep['budget_envelope'],
            'axis_reserves': axis_reserves,
            'bottlenecks': list(fe_rep['bottlenecks']),
            'meso_slack_plan': list(bp['meso_slack_plan']),
        },
        'meta': {
            'gate_stage': 'HG1',
            'process_pdk': intent_spec['process_pdk'],
            'project_summary': intent_spec['summary'],
            'tradeoff_hierarchy': intent_spec['tradeoff_hierarchy'],
            'eco_context': intent_spec.get('eco_context'),
            'pre_hg1_clear': gate['freeze_allowed'],
            'infeasible': not gate['ralplan']['feasibility']['feasible'],
            'min_raw_reserve_permille': min_raw_pm,
            'min_axis_reserve_permille': gate['ralplan']['feasibility']['min_axis_reserve_permille'],
            'required_min_reserve_permille': req_res_permille,
            'reserve_policy': rp_policy,
            'axis_reserves': axis_reserves,
            'interview_clarity_permille': gate['interview']['weighted_clarity_permille'],
            'interview_skipped': bool(gate.get('interview_skipped')),
            'interview_scored_by': gate.get('interview_scored_by') or {'role': 'unspecified', 'agent': 'unspecified', 'independent': False},
            'interview_policy': gate.get('interview_policy') or {},
            'interview_policy_sha256': gate.get('interview_policy_sha256') or '',
            'spec_coverage': gate.get('spec_coverage') or {},
            'spend_cap': intent_spec.get('spend_cap') or {},
            'decision_provenance': list(intent_spec.get('decision_provenance') or []),
            'ralplan_iterations': gate['ralplan']['iterations_run'],
            'snapshot_sha256': snap_sha,
            'intent_sha256': gate['interview']['intent_sha256'],
            'ralplan_sha256': gate['ralplan']['ralplan_sha256'],
            'all_can_tapeout': False,
            'hg1_freeze_intact': gate['freeze_allowed'],
            'reviewer_verdict': 'PASS_TO_HUMAN' if cr_rev['verdict'] == 'APPROVE' else 'BLOCK',
            'reviewer_model': cr_rev['model'],
            'reviewer_p0_count': len(cr_rev['p0_loopholes']),
            'stale_scopes': [],
            'budget': bud_dict,
            'loop_posterior': loop_posterior,
        },
    }
    verify_graph(graph)
    return graph


def verify_graph(graph: dict[str, Any]) -> str:
    """Enforce structural, provenance, DUT equivalence, and Merkle stale invariants on G."""
    if not isinstance(graph, dict) or graph.get('schema') != GRAPH_SCHEMA:
        raise ValueError('unsupported evidence graph schema')
    canonical(graph)  # Strictly reject floats, NaNs, or non-canonical types.

    by_id: dict[str, dict[str, Any]] = {}
    for n in graph.get('nodes') or []:
        fields(n, {'id', 'kind', 'origin', 'scope', 'status', 'summary', 'attrs'}, 'graph.node')
        if n['kind'] not in NODE_KINDS or n['origin'] not in ORIGINS:
            raise ValueError(f'invalid node kind or origin: {n["id"]}')
        if n['id'] in by_id:
            raise ValueError(f'duplicate node id: {n["id"]}')
        if n['kind'] == 'Risk':
            rc = n['attrs'].get('risk_class')
            if rc not in RISK_CLASSES:
                raise ValueError(f'invalid risk_class on {n["id"]}: {rc!r}')
        by_id[n['id']] = n

    verified_claims: set[str] = set()
    for e in graph.get('edges') or []:
        fields(e, {'from', 'to', 'kind'}, 'graph.edge')
        if e['kind'] not in EDGE_KINDS:
            raise ValueError(f'invalid edge kind: {e["kind"]}')
        if e['from'] not in by_id or e['to'] not in by_id:
            raise ValueError(f'dangling edge: {e["from"]} -> {e["to"]}')
        src = by_id[e['from']]
        dst = by_id[e['to']]
        # Invariant 1: No AI self-certification!
        if e['kind'] == 'verifies':
            if src['origin'] == 'ai_unverified':
                raise ValueError(f'ai_unverified node cannot emit verifies edge: {src["id"]}')
            if dst['kind'] == 'Claim':
                verified_claims.add(dst['id'])

    stale_scopes = set((graph.get('meta') or {}).get('stale_scopes') or [])
    for nid, n in by_id.items():
        if n['kind'] == 'Claim' and n['status'] == 'Verified':
            if nid not in verified_claims:
                raise ValueError(f'Verified Claim lacks mechanical verifies edge: {nid}')
            # Invariant 3: Merkle Stale Propagation!
            if n['scope'] in stale_scopes:
                raise ValueError(f'Claim in stale DAG scope cannot be Verified: {nid}')

    # Invariant 2: Mechanical DUT Equivalence Check!
    duts_per_scope: dict[str, set[str]] = defaultdict(set)
    for b in ((graph.get('tables') or {}).get('bindings') or []):
        if b.get('dut_sha256'):
            duts_per_scope[b['scope']].add(b['dut_sha256'])
    blocker_scopes = {
        n['scope'] for n in by_id.values()
        if n['kind'] == 'Risk' and n['attrs'].get('risk_class') == 'HARD_BLOCKER'
        and n['attrs'].get('category') == 'DUT Equivalence Mismatch'
    }
    for scope, shas in duts_per_scope.items():
        if len(shas) > 1 and scope not in blocker_scopes:
            raise ValueError(f'unrecorded DUT equivalence mismatch for scope {scope}')

    return digest(graph)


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

    meta = graph['meta']
    bud = meta['budget']
    specs = list(graph['tables']['specs'])
    hard_specs = sorted([s for s in specs if s['tier'] == 'hard'], key=lambda r: r['margin_ppm'])
    near_cliff_top3 = hard_specs[:3]

    worst_metric = None
    if hard_specs:
        w = hard_specs[0]
        unit = (' ' + w['unit']) if w['unit'] else ''
        lim_op = '>=' if w['direction'] == 'min' else '<='
        worst_metric = {
            'label': w['name'],
            'value': f'{w["measured_str"]}{unit}',
            'sub': f'Hard Spec {lim_op} {w["limit_str"]}{unit} ({w["margin_text"]})',
            'tone': 'bad' if w['tone'] == 'fail' else ('warn' if w['tone'] == 'warn' else 'ok'),
        }

    if query == 'hg1_pdr':
        freeze_allowed = (
            len(hard_blockers) == 0
            and len(pending_checks) == 0
            and bool(meta.get('pre_hg1_clear', False))
            and meta.get('reviewer_verdict') != 'BLOCK'
        )
        tapeout_allowed = False
        if not freeze_allowed:
            overall_status = 'EXPLORATION_BLOCKED'
            reasons_hg1 = []
            if hard_blockers:
                reasons_hg1.append(f'Hard Blocker {len(hard_blockers)} 件')
            if pending_checks:
                reasons_hg1.append(f'未完了準備（Pending Check）{len(pending_checks)} 件')
            headline_reason = ' / '.join(reasons_hg1) or '着工前プリチェックまたは独立監査未通過'
        elif waivable_risks:
            overall_status = 'READY_WITH_ASSUMPTIONS'
            headline_reason = f'全物理成立性・EDA貫通・テスト保護ロック確認済 ／ 明示受容する境界前提 {len(waivable_risks)} 件'
        else:
            overall_status = 'READY_TO_FREEZE'
            headline_reason = '全物理成立性・EDA貫通・テスト保護ロック・独立監査通過（着工・仕様凍結可能）'

        infeasible_flag = bool(meta.get('infeasible', False))
        allowed_actions = {
            'APPROVE_SPEC_FREEZE': {
                'available': freeze_allowed,
                'recommended': freeze_allowed,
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
        }
    else:
        freeze_allowed = False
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
                reasons.append(f'Hard Blocker {len(hard_blockers)} 件')
            if pending_checks:
                reasons.append(f'未完了必須検証（Pending Check）{len(pending_checks)} 件')
            headline_reason = ' / '.join(reasons) or 'Layer-0 または Layer-1 ゲート未通過'
        elif waivable_risks:
            overall_status = 'READY_WITH_WAIVERS'
            headline_reason = f'全 Hard Spec・必須検証通過 ／ 要裁定 Waiver {len(waivable_risks)} 件'
        else:
            overall_status = 'READY_FOR_SIGNOFF'
            headline_reason = '全 Hard Spec・必須検証・独立ピアレビュー通過（Waiver 不要）'

        att_exhausted = bool(bud['attempts_exhausted'])
        allowed_actions = {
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
        }

    bindings = list(graph['tables']['bindings'])
    dut_by_scope: dict[str, set[str]] = defaultdict(set)
    for b in bindings:
        if b['dut_sha256']:
            dut_by_scope[b['scope']].add(b['dut_sha256'])
    dut_eq_ok = all(len(v) <= 1 for v in dut_by_scope.values())
    claims_total = sum(1 for n in graph['nodes'] if n['kind'] == 'Claim')
    claims_verified = sum(1 for n in graph['nodes'] if n['kind'] == 'Claim' and n['status'] == 'Verified')
    unverified_assumptions = [a for a in assumptions_out if a['status'] != 'Verified']

    tables = graph['tables']
    view = {
        'schema': VIEW_SCHEMA,
        'query': query,
        'graph_sha256': graph_sha,
        'project': graph['project'],
        'epoch': graph['epoch'],
        'candidate_id': graph['candidate_id'],
        'overall_status': overall_status,
        'tapeout_allowed': tapeout_allowed,
        'freeze_allowed': freeze_allowed,
        'headline_reason': headline_reason,
        # 5 Cognitive Operations + Trailing Isolated AI Commentary
        'boundary_cliffs': {
            'worst_metric': worst_metric,
            'near_cliff_top3': near_cliff_top3,
            'bottlenecks': list(tables.get('bottlenecks') or []),
            'budget_envelope': dict(tables.get('budget_envelope') or {}),
        },
        'match': {
            'specs': specs,
            'target_specs': list(tables.get('target_specs') or []),
            'coverage': list(tables['coverage']),
            'plot_plan': list(tables.get('plot_plan') or []),
            'claims_verified': claims_verified,
            'claims_total': claims_total,
        },
        'trace': {
            'dut_equivalence_ok': dut_eq_ok,
            'bindings': bindings,
            'skeleton_checks': list(tables.get('skeleton_checks') or []),
            'meso_slack_plan': list(tables.get('meso_slack_plan') or []),
        },
        'compare': {
            'trials': list(tables['trials']),
            'alternatives': list(tables.get('alternatives') or []),
        },
        'falsify': {
            'hard_blockers': hard_blockers,
            'pending_checks': pending_checks,
            'waivable_risks': waivable_risks,
            'advisories': advisories,
            'assumptions': assumptions_out,
            'unverified_assumption_count': len(unverified_assumptions),
            'pre_mortem': list(tables.get('pre_mortem') or []),
        },
        'ai_commentary': {
            'origin': 'ai_unverified',
            'placed_after_evidence': True,
            'collapse_by_default': bool(collapse_ai_first),
            'items': ai_items,
        },
        'budget': bud,
        'loop_posterior': meta.get('loop_posterior'),
        'allowed_actions': allowed_actions,
    }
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
