"""HG2 signoff sections of the Evidence Graph, plus the ordered graph builder shared with the HG1 compiler.

Each `add_*` section appends its Risk and Decision nodes in a fixed order, because node order is part of the
graph digest. `evidence_graph.compile_evidence_graph` decides which section runs when.
"""
import re
from typing import Any

from .analysis import text
from .evidence_types import EDGE_KINDS, NODE_KINDS, ORIGINS

_ANALOG_HINTS = ('analog', 'vco', 'afe', 'ldo', 'pll', 'adc', 'dac', 'bias', 'comp', 'ota', 'bandgap', 'rx', 'tx', 'rf', 'pa', 'lna')
_DIGITAL_HINTS = ('digital', 'rtl', 'counter', 'fsm', 'ctrl', 'decim', 'spi', 'i2c', 'mac', 'dsp', 'cpu', 'alu')
_PARTIAL_RE = re.compile(r'(?:^|_)sub(?:_|$)|partial', re.IGNORECASE)


def clean_str(val: object, label: str, max_len: int = 240) -> str:
    s = str(val or '').strip()
    if not s:
        raise ValueError(f'expected non-empty string for {label}')
    return text(s[:max_len], label)


def opt_str(val: object, max_len: int = 240) -> str:
    s = str(val or '').strip()
    if not s:
        return ''
    return s.replace('\x00', '')[:max_len]


def safe_int(val: object, label: str) -> int:
    if type(val) is not int or abs(val) >= 2**53:
        raise ValueError(f'expected safe integer for {label}')
    return val


class GraphBuilder:
    """Ordered nodes and edges of one Evidence Graph under construction."""

    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self._seen_ids: set[str] = set()

    def add_node(self, nid: str, kind: str, origin: str, scope: str, status: str, summary: str,
                 attrs: dict[str, Any] | None = None) -> str:
        if kind not in NODE_KINDS or origin not in ORIGINS:
            raise ValueError(f'invalid node kind/origin: {kind}/{origin}')
        if nid in self._seen_ids:
            raise ValueError(f'duplicate evidence graph node id: {nid}')
        self._seen_ids.add(nid)
        self.nodes.append({
            'id': nid,
            'kind': kind,
            'origin': origin,
            'scope': opt_str(scope, 64) or 'Top',
            'status': opt_str(status, 32) or 'Recorded',
            'summary': opt_str(summary, 240) or nid,
            'attrs': attrs or {},
        })
        return nid

    def add_edge(self, src: str, dst: str, kind: str) -> None:
        if kind not in EDGE_KINDS:
            raise ValueError(f'invalid edge kind: {kind}')
        self.edges.append({'from': src, 'to': dst, 'kind': kind})

    def count_risks(self, risk_class: str) -> int:
        return sum(1 for n in self.nodes if n['kind'] == 'Risk' and n['attrs'].get('risk_class') == risk_class)


def _signoff_stage_gaps(n: dict[str, Any], waived: set[str]) -> tuple[list[str], list[str]]:
    """Return the failed and the incomplete signoff stages of one Layer-0 node."""
    stage_keys = [k for k in ('formal', 'pre_sim', 'drc', 'lvs', 'pex_post_sim') if k in n]
    failed_stages = []
    pending_stages = []
    for k in stage_keys:
        sv = str(n[k] or '').strip().upper()
        if sv.startswith('WAIVED') and f"WAIVER-STAGE-{n['id']}-{k}" in waived:
            continue
        if not sv:
            pending_stages.append(f'{k}=EMPTY')
        elif sv.startswith(('FAIL', 'BLOCK', 'ERROR')) or 'FAILED' in sv or 'VIOLATION' in sv:
            failed_stages.append(f'{k}={n[k]}')
        elif not (sv in ('N/A', 'NA', '0') or sv.startswith(('PASS', 'CLEAN', 'MATCH', 'OK'))):
            pending_stages.append(f'{k}={n[k]}')
    return failed_stages, pending_stages


def add_layer0_risks(g: GraphBuilder, l0: dict[str, Any]) -> None:
    """Layer-0 CI structural gates: freeze integrity, per-node signoff stages and Must limits."""
    if not l0:
        return
    if l0.get('hg1_freeze_intact') is not True:
        g.add_node(
            'RSK:l0:freeze', 'Risk', 'mechanical', 'Top', 'Open',
            'HG1 凍結契約またはテストベンチの改ざん・ハッシュ不一致を検出',
            {
                'risk_class': 'HARD_BLOCKER',
                'code': 'BLK-FREEZE',
                'category': 'HG1 Freeze Integrity',
                'resolution': 'HG1 凍結ハッシュと一致する環境で全 CI を再実行すること（Waiver 不可）',
            },
        )
    if l0.get('diagnostic_reused_receipts'):
        reused_str = ', '.join(str(x) for x in l0['diagnostic_reused_receipts'])
        g.add_node(
            'RSK:l0:diagnostic_reused', 'Risk', 'mechanical', 'Top', 'Open',
            f'未署名再利用受領証による診断用 Layer-0（reused={reused_str}）は正式 HG2 承認に使用できません',
            {
                'risk_class': 'HARD_BLOCKER',
                'code': 'BLK-DIAG-REUSED',
                'category': 'Diagnostic Reused Receipts',
                'resolution': '--receipts-in なしで oracle-dag を全件新規実行し、Layer-0 を再生成すること（Waiver 不可）',
            },
        )
    raw_nodes = l0.get('nodes') or l0.get('node_results') or []
    any_node_risk = False
    waived = set(l0.get('stage_waiver_ids') or []) if l0.get('hg1_freeze_intact') is True else set()
    for idx, wid in enumerate(sorted(waived), 1):
        g.add_node(f'RSK:l0:waiver:{idx}', 'Risk', 'mechanical', 'Top', 'Open', wid, {
            'risk_class': 'WAIVABLE_RISK', 'code': wid, 'category': 'Frozen stage waiver',
            'impact': 'Declared in the frozen integration gate', 'reviewer_assessment': 'Requires human acceptance',
        })
    for n in raw_nodes:
        nid = str(n.get('id') or n.get('node') or 'Node')
        failed_stages, pending_stages = _signoff_stage_gaps(n, waived)
        if failed_stages:
            any_node_risk = True
            g.add_node(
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
            g.add_node(
                f'RSK:l0:node_pnd:{nid}', 'Risk', 'mechanical', nid, 'Open',
                f'ノード {nid} の必須サインオフ工程が未完了{detail}',
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': f'PND-NODE-{nid}',
                    'category': 'Automated Signoff Pending',
                    'resolution': f'{nid} の全必須サインオフ工程を完了させること（Waiver 代替不可）',
                },
            )
    for index, reason in enumerate(l0.get('hard_blockers') or [], 1):
        any_node_risk = True
        g.add_node(f'RSK:l0:stop:{index}', 'Risk', 'mechanical', 'Top', 'Open', str(reason),
                   dict(risk_class='HARD_BLOCKER', category='Layer 0', code=f'BLK-STOP-{index}',
                        resolution='Resolve the recorded condition and repeat verification.'))
    if l0.get('all_can_tapeout') is False and not any_node_risk:
        unready = [str(n.get('id') or n.get('node') or '?') for n in raw_nodes if not n.get('can_tapeout')]
        g.add_node(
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
            cid = opt_str(chk.get('contract_id') or f'C{idx:02d}', 32)
            g.add_node(
                f'RSK:l0:must:{idx:02d}', 'Risk', 'mechanical', cid, 'Open',
                f'{chk["metric"]}: {chk["worst_measured"]} ({chk["worst_corner"]}) が Must {chk["must_limit"]} 未達',
                {
                    'risk_class': 'HARD_BLOCKER',
                    'code': f'BLK-{cid}',
                    'category': 'Hard Spec Violation',
                    'resolution': 'Local Fix で Hard Spec を満たすよう修正し再検証すること（Waiver 不可）',
                },
            )


def add_pending_checks(g: GraphBuilder, pending_checks: list[dict[str, Any]] | None) -> None:
    for idx, p in enumerate(pending_checks or [], 1):
        pid = opt_str(p.get('id') or f'PND-{idx:02d}', 32)
        g.add_node(
            f'RSK:pnd:{idx:02d}', 'Risk', 'mechanical', opt_str(p.get('category') or 'Signoff', 48), 'Open',
            opt_str(p.get('summary') or p.get('rule') or pid, 220),
            {
                'risk_class': 'PENDING_CHECK',
                'code': pid,
                'category': opt_str(p.get('category') or 'Pending Verification', 48),
                'resolution': opt_str(p.get('resolution') or '製造リリース前に完了・証跡照合必須（Waiver 不可）', 200),
            },
        )


def _split_layer0_nodes(l0_nodes: list[dict[str, Any]], explicit_top_id: str) -> tuple[list[str], list[dict[str, Any]], bool]:
    """Return Work ids, integration nodes, and whether both analog and digital Works are present."""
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
        if dom_low in ('analog', 'mixed') or 'analog' in ntype_low or any(h in nid_low for h in _ANALOG_HINTS):
            has_analog = True
        if dom_low in ('digital', 'mixed') or 'digital' in ntype_low or any(h in nid_low for h in _DIGITAL_HINTS):
            has_digital = True
    return work_node_ids, integration_nodes, has_analog and has_digital


def _final_top_rejection(
    tn: dict[str, Any],
    *,
    explicit_top_id: str,
    eff_req_works: list[str],
    policy_coverage: list[str] | None,
    dag_states: dict[str, dict[str, Any]] | None,
) -> str:
    """Explain why an integration node cannot serve as the final top, or return an empty string."""
    tid = str(tn.get('id') or '').strip()
    if explicit_top_id and tid != explicit_top_id:
        return f'{tid} は宣言された最終トップ統合ノード {explicit_top_id} ではありません'
    if not explicit_top_id and _PARTIAL_RE.search(tid):
        return f'{tid} は部分統合ノードであり最終トップ統合を代替できません'
    # RB-01: Never treat absent coverage metadata as full coverage when top integration is required.
    known_coverage: list[list[str]] = []
    covered_raw = tn.get('covered_works')
    if isinstance(covered_raw, list):
        known_coverage.append([str(x) for x in covered_raw if str(x)])
    if policy_coverage is not None:
        known_coverage.append(policy_coverage)
    if not known_coverage:
        return f'{tid} に依存被覆証跡（covered_works / integration_policy）がありません'
    for covered in known_coverage:
        missing_cov = sorted(set(eff_req_works) - set(covered))
        if missing_cov:
            return f'{tid} の依存範囲に必須ブロック {missing_cov} が含まれていません（部分統合）'
    if tn.get('can_tapeout') is not True:
        return f'{tid} の can_tapeout が True ではありません'
    if isinstance(dag_states, dict) and tid in dag_states:
        dst = str((dag_states[tid] or {}).get('status') or '')
        if dst not in ('Pass', 'Valid'):
            return f'{tid} の DAG 状態が {dst or "Unverified"} です'
    has_concrete_pass = False
    for fld in ('formal', 'sim', 'pre_sim', 'pex_post_sim', 'drc', 'lvs', 'status'):
        val = str(tn.get(fld) or '').strip().upper()
        if not val:
            continue
        if val.startswith('WAIVED'):
            continue  # The exact frozen stage ID is checked by add_layer0_risks above.
        if any(bad in val for bad in ('UNVERIFIED', 'PENDING', 'FAIL', 'STALE', 'SKIPPED', 'MISSING')):
            return f'{tid}.{fld}={tn.get(fld)} が未完了または不合格です'
        if val.startswith(('PASS', 'CLEAN', 'MATCH', 'OK')):
            has_concrete_pass = True
    if not has_concrete_pass:
        return f'{tid} に有効な検証合格証跡（drc/lvs/sim 等）がありません'
    return ''


def add_top_integration_risk(
    g: GraphBuilder, l0: dict[str, Any], dag_states: dict[str, dict[str, Any]] | None,
) -> None:
    # P0-06: Mandatory final top-level integration check driven by frozen DAG/contract/multi-block topology,
    # NOT fragile node-name substrings! Partial integrations (e.g. I_sub), Stale top nodes, missing measurement
    # evidence, and Waiver attempts are ALL blocked as non-waivable Pending Checks (PND-TOP-MIXED-SIGNAL).
    l0_nodes = [n for n in (l0.get('nodes') or []) if isinstance(n, dict)]
    if not l0_nodes:
        return
    raw_ipol = l0.get('integration_policy')
    ipol: dict[str, Any] = raw_ipol if isinstance(raw_ipol, dict) else {}
    design_kind = str(ipol.get('design_kind') or l0.get('design_kind') or '').strip().lower()
    explicit_top_id = str(ipol.get('top_integration_node') or l0.get('top_integration_node') or '').strip()
    required_work_ids = [str(w) for w in (ipol.get('required_work_ids') or []) if str(w)]
    policy_coverage = (
        [str(w) for w in (ipol.get('top_integration_covered_works') or []) if str(w)]
        if 'top_integration_covered_works' in ipol else None
    )

    work_node_ids, integration_nodes, mixed_domains = _split_layer0_nodes(l0_nodes, explicit_top_id)
    eff_req_works = sorted(set(required_work_ids or work_node_ids))
    multi_block = len(eff_req_works) >= 2
    require_top_integration = (
        design_kind == 'mixed_signal'
        or l0.get('require_top_integration') is True
        or bool(explicit_top_id)
        or mixed_domains
        or (multi_block and design_kind not in ('single_domain', 'single_block', 'analog_only', 'digital_only'))
    )
    if not require_top_integration:
        return

    fail_reasons: list[str] = []
    for tn in integration_nodes:
        reason = _final_top_rejection(
            tn,
            explicit_top_id=explicit_top_id,
            eff_req_works=eff_req_works,
            policy_coverage=policy_coverage,
            dag_states=dag_states,
        )
        if not reason:
            return
        fail_reasons.append(reason)
    detail_msg = '; '.join(fail_reasons[:3]) if fail_reasons else '最終トップ統合ノードが未定義'
    g.add_node(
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


def add_review_risks(
    g: GraphBuilder,
    l1: dict[str, Any],
    aud: dict[str, Any],
    waivable_risks: list[dict[str, Any]] | None,
) -> None:
    """Independent reviewer P0 verdict and the classified waiver requests."""
    if l1.get('verdict') == 'BLOCK' and int(l1.get('p0_count', 0)) > 0:
        g.add_node(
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
        wid = opt_str(w.get('id') or f'W-{idx:02d}', 32)
        cls = str(w.get('classification') or 'WAIVABLE_RISK').upper()
        if cls == 'PENDING_CHECK':
            g.add_node(
                f'RSK:wpnd:{idx:02d}', 'Risk', 'mechanical', opt_str(w.get('source') or 'Pending', 48), 'Open',
                opt_str(w.get('rule') or w.get('summary') or wid, 220),
                {
                    'risk_class': 'PENDING_CHECK',
                    'code': wid,
                    'category': opt_str(w.get('source') or 'Pending Check', 48),
                    'resolution': opt_str(w.get('impact') or '完了必須（Waiver 不可）', 200),
                },
            )
        elif cls == 'ADVISORY':
            g.add_node(
                f'RSK:wadv:{idx:02d}', 'Risk', 'ai_unverified', opt_str(w.get('source') or 'Advisory', 48), 'Open',
                opt_str(w.get('rule') or wid, 220),
                {
                    'risk_class': 'ADVISORY',
                    'code': wid,
                    'category': 'Advisory',
                    'resolution': opt_str(w.get('impact'), 200),
                },
            )
        else:
            g.add_node(
                f'RSK:waiv:{idx:02d}', 'Risk', 'mechanical', opt_str(w.get('category') or w.get('source') or 'Risk', 48), 'Open',
                opt_str(w.get('rule') or w.get('summary') or wid, 220),
                {
                    'risk_class': 'WAIVABLE_RISK',
                    'code': wid,
                    'category': opt_str(w.get('category') or w.get('source') or 'Residual Risk', 48),
                    'impact': opt_str(w.get('impact'), 200),
                    'reviewer_assessment': opt_str(w.get('reviewer_assessment') or 'ACCEPTABLE_WITH_CAUTION', 48),
                    'resolution': 'Design Authority による明示的 ACCEPT または REJECT 裁定が必要',
                },
            )


def add_advisories(g: GraphBuilder, advisories: list[dict[str, Any]] | None, aud: dict[str, Any]) -> None:
    for idx, adv in enumerate(advisories or [], 1):
        aid = opt_str(adv.get('id') or f'ADV-{idx:02d}', 32)
        g.add_node(
            f'RSK:adv:{idx:02d}', 'Risk', 'ai_unverified', 'Advisory', 'Open',
            opt_str(adv.get('summary') or aid, 220),
            {'risk_class': 'ADVISORY', 'code': aid, 'category': opt_str(adv.get('note') or 'Advisory', 48), 'resolution': ''},
        )
    for idx, f in enumerate(aud.get('findings') or [], 1):
        if str(f.get('severity', '')).upper() in ('P2', 'P3'):
            fid = opt_str(f.get('id') or f'F-{idx:02d}', 32)
            g.add_node(
                f'RSK:fadv:{idx:02d}', 'Risk', 'ai_unverified', opt_str(f.get('node') or 'Advisory', 48), 'Open',
                f'{opt_str(f.get("node"), 32)}: {opt_str(f.get("summary"), 190)}'.strip(': '),
                {'risk_class': 'ADVISORY', 'code': fid, 'category': opt_str(f.get('category') or 'Advisory', 48), 'resolution': ''},
            )


def add_reviewer_commentary(g: GraphBuilder, l1: dict[str, Any], aud: dict[str, Any], cur_art_id: str) -> None:
    """AI unverified commentary (strictly isolated from `verifies` edges!)."""
    if aud.get('rationale'):
        rev_node = g.add_node(
            'DEC:ai_reviewer', 'Decision', 'ai_unverified', 'PeerReview', 'Recorded',
            opt_str(aud['rationale'], 240),
            {'role': 'Independent Peer Reviewer', 'model': opt_str(l1.get('model_id') or aud.get('reviewer_model'), 80)},
        )
        g.add_edge(rev_node, cur_art_id, 'supports')


def signoff_budget_state(l0: dict[str, Any], attempt_budget: dict[str, Any] | None) -> dict[str, Any]:
    ba = (l0.get('budget_accounting') if isinstance(l0, dict) else None) or {}
    max_cpu_min = int(ba.get('max_cpu_minutes', 0))
    spent_cpu_min = int(ba.get('spent_cpu_minutes', 0))
    att_used = int((attempt_budget or {}).get('used', ba.get('attempts_used', 0)))
    att_max = int((attempt_budget or {}).get('max', ba.get('max_attempts', 0)))
    deadline = opt_str((attempt_budget or {}).get('deadline'), 64)

    return {
        'remaining_pct': max(0, max_cpu_min - spent_cpu_min) * 100 // max(1, max_cpu_min),
        'remaining_cpu_minutes': max(0, max_cpu_min - spent_cpu_min),
        'attempts_used': att_used,
        'attempts_max': att_max,
        'attempts_exhausted': att_max > 0 and att_used >= att_max,
        'deadline': deadline,
    }
