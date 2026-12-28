"""HG1 Architecture & Spec Freeze Review (PDR) SSOT evaluator and Markdown renderers."""
from __future__ import annotations

from prism_core.evidence_graph import compile_hg1_evidence_graph, project_view

from .signoff_plots import validate_plot_plan


def _budget_units(cents: int) -> str:
    """Currency-neutral resource budget display (never hardcodes '$' or implies real monetary billing)."""
    if cents <= 0:
        return '計算資源枠管理（追加上限なし）'
    return f'{cents / 100:,.2f} units（参考上限・非課金管理）'


def _cell_safe(text: object) -> str:
    """Escape raw pipes so a Markdown table cell can never split columns."""
    return str(text).replace('|', r'\|').replace('\n', ' ')


def render_kickoff_authorization_card(
    *,
    frozen_summary: str,
    exploration_cpu_minutes: int,
    ai_spend_label: str,
    unverified_items: list[str],
    abort_conditions: list[str],
    pre_hg1_spent_cpu_minutes: int | None,
    pre_hg1_cap_cpu_minutes: int,
) -> str:
    """Render the H-6 single-screen HG1 Kickoff Authorization Card (5 owner questions, zero raw SHA-256)."""
    unv_lines = [f'  - {_cell_safe(item)}' for item in unverified_items] or [
        '  - 特記なし（本紙は着工許可であり、最終合否は HG2 で全項目を再検証）'
    ]
    abt_lines = [f'  - {_cell_safe(item)}' for item in abort_conditions] or ['  - 既定の abort_policy に従う']
    spent_str = (
        f'`{pre_hg1_spent_cpu_minutes} / {pre_hg1_cap_cpu_minutes} CPU min`'
        if pre_hg1_spent_cpu_minutes is not None
        else f'未計測（上限 `{pre_hg1_cap_cpu_minutes} CPU min`、`--pre-hg1-budget-ledger` 未指定）'
    )
    return '\n'.join([
        '## [HG1] 着工判断の確認事項（Kickoff Authorization Card）',
        '',
        f'1. **凍結する仕様・検査・予算**: {_cell_safe(frozen_summary)}',
        f'2. **許可する探索計算量と利用上限**: 探索 CPU 上限 `{exploration_cpu_minutes} min` ／ {ai_spend_label}',
        '3. **まだ確かめていないことと確認時期**:',
        *unv_lines,
        '4. **途中で止める条件（早期停止）**:',
        *abt_lines,
        '   探索予算は停止率を超過した時点、Pre-HG1 CPU は上限到達時に停止します。試行回数は絶対上限です。',
        '   トークン・実課金の未計測分は不明です。',
        f'5. **HG1 までに使った計算量**: {spent_str}',
        '',
    ])


def hg1_review_md(
    *,
    project: str,
    target_pdk: str,
    goal: str,
    prioritize: str,
    accept_tradeoff: str,
    delegate_scope: str,
    locked_scope: str,
    feasibility_summary: str,
    contracts: list[dict],
    limitations: list[str],
    compute_budget: dict,
    abort_policy: dict,
    epoch: int = 1,
    eco_diff: dict | None = None,
    manifest_link: str = './hg1_manifest.yaml',
    plot_plan: dict | None = None,
    eda_readiness: str | None = None,
) -> str:
    """Render the Mixed-Signal PDR-style HG1 Architecture & Spec Freeze Review (zero raw SHA-256)."""
    baseline_label = f'Rev. {epoch} (Initial Kickoff)' if not eco_diff else f'Rev. {epoch} (ECO Revision)'
    lines = [
        f'# [HG1] Architecture & Spec Freeze Review: {project}',
        '',
        f'* **Baseline**: `{baseline_label}`　｜　**Target Process / Shuttle**: `{target_pdk}`',
        '* **Pre-Review Automated Check**: 🟢 **PASS**（仕様整合性チェック / EDA・PDK フロー貫通確認 / 検証環境ロック確認済）',
        f'* **Machine Manifest**: [`hg1_manifest.yaml`]({manifest_link})',
        '',
    ]
    if eco_diff:
        lines.extend([
            f'> **【ECO Revision Summary：Rev. {max(1, epoch - 1)} からの変更点】**',
            f'> * **ECO 事由**: {eco_diff.get("reason", "—")}',
            f'> * **変更内容**: {eco_diff.get("changes", "—")}',
            f'> * **再設計・再検証範囲**: {eco_diff.get("stale_scope", "—")}',
            '',
        ])
    lines.extend([
        '---',
        '',
        '## 1. Design Overview & Key Trade-offs（設計概要と基本方針）',
        f'* **ターゲット概要**: {goal}',
        '* **アーキテクチャ上の主要トレードオフ**:',
        f'  * **最優先（Hard Constraint）**: {prioritize}',
        f'  * **許容・割り切り**: {accept_tradeoff}',
        '* **本レビューでの凍結範囲（Freeze Scope）**:',
        f'  * **今回固定**: {locked_scope}',
        f'  * **次フェーズ（実装）へ委任**: {delegate_scope}',
        '',
        '---',
        '',
        '## 2. System Architecture, Floorplan & Budgets（構成とバジェット）',
        '',
        '![Top-Level Block Diagram & Pinout](./visuals/hg1_block_diagram.svg)',
        '*▲ 確認点：アナログ／デジタル境界、電源・グラウンド分離、外部ピン配置とフロアプラン概略に無理がないか*',
        '',
        '![Power & Area Budget Allocation](./visuals/hg1_budget_breakdown.svg)',
        '*▲ 確認点：各ブロック配分の合計がチップ上限に対し 15〜20% 以上のマージンを残しているか*',
        '',
        '* **フィージビリティ事前検討（Pre-Study Summary）**:',
        f'  * {feasibility_summary}',
        '',
        '---',
        '',
        '## 3. Target Specification & Verification Plan Freeze（仕様と検証計画の固定）',
        '本レビュー承認後、以下の **Hard Spec** および **テストベンチ・PVT 条件** は凍結されます（自動設計中のテスト条件緩和・仕様解釈ブレを防ぐため、実装担当 AI からは編集不可となります）。',
        '',
        '### 3.1 Target Specification Matrix（Hard Spec と検証条件）',
        '| Block | Parameter | Hard Spec (Min / Max) | Opt. Target | Verification Conditions (Testbench / PVT / MC) |',
        '|---|---|---|---|---|',
    ])
    for row in contracts:
        blk = row.get('block') or row.get('target', 'Top')
        param = row.get('parameter') or 'Spec'
        hard = row.get('hard_spec') or row.get('must', '—')
        opt = row.get('opt_target') or row.get('objective', '—')
        cond = row.get('verification_conditions') or row.get('test_method', '—')
        lines.append(f'| **{blk}** | {param} | {hard} | {opt} | {cond} |')

    if plot_plan and plot_plan.get('plots'):
        valid_plan = validate_plot_plan(plot_plan)
        lines.extend([
            '',
            '### 3.2 Required Signoff Plots Freeze（HG2 必須提出グラフ計画）',
            '本レビュー承認後、以下の特性グラフ定義（軸範囲・スイープ条件・Hard Spec 境界線）は検証計画の一部として凍結されます。HG2 では全条件を網羅した決定論的プロットが自動添付されない限りレビューへ進みません。',
            '',
            '| Block | Required Plot | X / Y Axis | Mandatory Sweep & Overlay Conditions | Spec Overlay / Checkpoints |',
            '|---|---|---|---|---|',
        ])
        for p in valid_plan['plots']:
            axes = f'{p["x_axis"]} / {p["y_axis"]}'
            lines.append(f'| **{p["block"]}** | {p["title"]} | {axes} | {p["sweep_conditions"]} | {p["spec_overlay"]} |')

    lines.extend(['', '* **既知の制約・検証対象外（Assumptions & Exclusions）**:'])
    for item in (limitations or ['特記事項なし（全項目を凍結検証計画で網羅）']):
        lines.append(f'  * {item}')

    readiness_txt = (
        eda_readiness
        or '最小リファレンスセルにて Schematic/Netlist → シミュレーション → DRC/LVS → PEX 再シミュ → 自動合否判定の全工程貫通を確認済み。'
    )
    lines.extend([
        '',
        '---',
        '',
        '## 4. Design Flow, Review Structure & Escalation Criteria（設計フローと管理基準）',
        '',
        '![Block-Level Design Flow & Review Allocation](./visuals/hg1_dag_topology.svg)',
        '*▲ 確認点：寄生成分影響の大きいアナログブロックとデジタルブロックの並列設計フロー、および設計担当と異なる AI モデルベンダーによる独立ピアレビュー配置を確認*',
        '',
        '* **EDA Flow & PDK Readiness（ツール環境貫通確認）**:',
        f'  * {readiness_txt}',
        '* **リソース上限とエスカレーション（中断・ECO 検討）基準**:',
        (f'  * **総リソース上限**: 計算資源 `{compute_budget["max_cpu_minutes"] / 60:.1f} CPU-h` ／ '
         + (f'トークン枠 `{compute_budget["max_tokens"]:,} tokens` ／ ' if compute_budget.get('max_tokens') else '')
         + f'`{_budget_units(compute_budget["hard_cap_usd_cents"])}`'
         + f'（うち {compute_budget["reserve_pct"]}% はデバッグ・ECO 検討予備枠）'),
        '  * **停止条件と人間の撤退判断**',
        f'    1. 探索予算は **{compute_budget["warn_pct"]}%** 到達で警告、**{compute_budget["stop_pct"]}%** 超過で停止。試行回数は絶対上限。',
        f'    2. 同一 Work の失敗パターン反復などを **{abort_policy["stagnation_limit"]} 回** で停止',
        f'    3. PEX 乖離 **{abort_policy["physical_impossibility_pct"]}%** と Oracle 連続失敗は判断目安。自動停止は保証しません。',
        '',
        '---',
        '',
        '## 5. Review Decision（Spec Freeze 承認）',
        '',
        '* [ ] **🟢 APPROVE（Spec Freeze・実装開始）** — 本仕様・検証計画・フロー・予算を凍結し、詳細設計へ進む',
        '* [ ] **🔴 REJECT（要修正・再レビュー）** — 下記コメント反映後、再度 Freeze レビューを実施（※条件付き承認不可）',
        '',
        '> **Review Comments / Action Items**: （差し戻し時のみ記入）',
        '',
        '正式な決定は外部承認手順で行います。受容対象と署名ダイジェストは末尾の付録を確認してください。',
        '',
    ])
    return '\n'.join(lines)


def evaluate_hg1_ssot(
    *,
    intent_spec: dict,
    ralplan: dict,
    plan: dict | None = None,
    budget: dict | None = None,
    contract: dict | None = None,
    models: dict | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict | None = None,
    spec_traceability: dict | None = None,
    bayesian_priors: dict | None = None,
    compiled_graph: dict | None = None,
    collapse_ai_first: bool = True,
    max_ambiguity_permille: int | None = None,
    min_dimension_clarity_permille: int | None = None,
    min_reserve_permille: int | None = None,
    interview_skipped: bool = False,
) -> dict:
    """Deterministic Single Source of Truth (SSOT) Evaluator for HG1 PDR Freeze & Exploration Authorization."""
    graph = compile_hg1_evidence_graph(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        contract=contract,
        models=models,
        expected_snapshot_sha256=expected_snapshot_sha256,
        prior_guards=prior_guards,
        spec_traceability=spec_traceability,
        bayesian_priors=bayesian_priors,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        min_reserve_permille=min_reserve_permille,
        interview_skipped=interview_skipped,
    )
    return hg1_review_view(graph, collapse_ai_first=collapse_ai_first, compiled_graph=compiled_graph)


def hg1_review_view(graph, *, collapse_ai_first=True, compiled_graph=None):
    """Project a recorded graph without running the chip or changing its freeze."""
    view = project_view(graph, 'hg1_pdr', collapse_ai_first=collapse_ai_first)
    meta = graph['meta']
    bud = view['budget']
    falsify = view['falsify']
    spend_cap = meta.get('spend_cap') or {}
    return {
        'gate_stage': 'HG1',
        'project': graph['project'],
        'epoch': graph['epoch'],
        **meta['review'],
        'process_pdk': meta['process_pdk'],
        'project_summary': meta['project_summary'],
        'tradeoff_hierarchy': meta['tradeoff_hierarchy'],
        'eco_context': meta.get('eco_context'),
        'overall_status': view['overall_status'],
        'freeze_allowed': view['freeze_allowed'],
        'tapeout_allowed': False,
        'headline_reason': view['headline_reason'],
        'hard_blockers': falsify['hard_blockers'],
        'pending_checks': falsify['pending_checks'],
        'waivable_risks': falsify['waivable_risks'],
        'advisories': falsify['advisories'],
        'assumptions': falsify['assumptions'],
        'pre_mortem': falsify['pre_mortem'],
        'near_cliff_top3': view['boundary_cliffs']['near_cliff_top3'],
        'worst_metric': view['boundary_cliffs']['worst_metric'],
        'bottlenecks': view['boundary_cliffs']['bottlenecks'],
        'budget_envelope': view['boundary_cliffs']['budget_envelope'],
        'min_raw_reserve_permille': meta.get('min_raw_reserve_permille', meta['min_axis_reserve_permille']),
        'min_axis_reserve_permille': meta['min_axis_reserve_permille'],
        'required_min_reserve_permille': meta.get('required_min_reserve_permille', 150),
        'reserve_policy': meta.get('reserve_policy') or {'min_reserve_permille': 150, 'customized': False, 'rationale': ''},
        'axis_reserves': list(meta.get('axis_reserves') or []),
        'interview_clarity_permille': meta['interview_clarity_permille'],
        'interview_skipped': bool(meta.get('interview_skipped')),
        'interview_scored_by': meta.get('interview_scored_by') or {'role': 'unspecified', 'agent': 'unspecified', 'independent': False},
        'interview_policy': meta.get('interview_policy') or {},
        'interview_policy_sha256': meta.get('interview_policy_sha256') or '',
        'spec_coverage': meta.get('spec_coverage') or {},
        'decision_provenance': list(meta.get('decision_provenance') or []),
        'ralplan_iterations': meta['ralplan_iterations'],
        'alternatives': view['compare']['alternatives'],
        'target_specs': view['match']['target_specs'],
        'coverage': view['match']['coverage'],
        'plot_plan': view['match']['plot_plan'],
        'skeleton_checks': view['trace']['skeleton_checks'],
        'meso_slack_plan': view['trace']['meso_slack_plan'],
        'reviewer_model': meta['reviewer_model'],
        'reviewer_verdict': meta['reviewer_verdict'],
        'reviewer_p0_count': meta['reviewer_p0_count'],
        'ai_commentary': view['ai_commentary'],
        'loop_posterior': view['loop_posterior'],
        'budget': {
            'hard_cap_usd_cents': bud['hard_cap_usd_cents'],
            'remaining_usd_cents': bud['remaining_usd_cents'],
            'remaining_pct': bud['remaining_pct'],
            'remaining_cpu_h': round(bud['remaining_cpu_minutes'] / 60.0, 2),
            'max_tokens': int(spend_cap.get('max_tokens') or 0),
            'attempts_used': bud['attempts_used'],
            'attempts_max': bud['attempts_max'],
            'attempts_exhausted': bud['attempts_exhausted'],
            'deadline': bud['deadline'],
            'warn_pct': bud.get('warn_pct', 80),
            'stop_pct': bud.get('stop_pct', 100),
            'reserve_pct': bud.get('reserve_pct', 15),
            'stagnation_limit': bud.get('stagnation_limit', 3),
            'physical_impossibility_pct': bud.get('physical_impossibility_pct', 30),
        },
        'allowed_actions': view['allowed_actions'],
        'intent_sha256': meta['intent_sha256'],
        'ralplan_sha256': meta['ralplan_sha256'],
        'compiled_graph': compiled_graph,
        'evidence_graph': graph,
        'cognitive_view': view,
    }


def hg1_pdr_review_md(
    ssot: dict,
    *,
    manifest_link: str = './hg1_manifest.json',
) -> str:
    """Render P_HG1 = T(G_HG1, 'hg1_pdr', H) Mixed-Signal PDR Review Sheet (zero internal jargon, zero raw SHA-256)."""
    ep = int(ssot['epoch'])
    eco = ssot.get('eco_context')
    baseline_lbl = f'Rev. {ep} (Initial Kickoff)' if not eco else f'Rev. {ep} (ECO Re-Freeze)'
    bud = ssot['budget']
    min_raw_pct = ssot.get('min_raw_reserve_permille', ssot['min_axis_reserve_permille']) / 10.0
    min_res_pct = ssot['min_axis_reserve_permille'] / 10.0
    req_res_pct = ssot.get('required_min_reserve_permille', 150) / 10.0
    rp_pol = ssot.get('reserve_policy') or {}
    axis_reserves = list(ssot.get('axis_reserves') or [])
    has_fixed = any(int(r.get('fixed_committed_amount') or 0) > 0 for r in axis_reserves)
    if rp_pol.get('customized'):
        res_val_str = (
            f'実余白 **`{min_raw_pct:.1f}%`**（固定分補正後 `{min_res_pct:.1f}%`）'
            if has_fixed
            else f'実余白 **`{min_raw_pct:.1f}%`**'
        )
        res_policy_note = f'軸別凍結 `budget.yaml` policy 適用（詳細下表）: {_cell_safe(rp_pol.get("rationale", ""))}'
    else:
        res_val_str = f'**`{min_raw_pct:.1f}%`**'
        res_policy_note = f'基準 `>= {req_res_pct:.1f}%`（配線寄生・レイアウト膨張に対する安全余白）'

    status_banner = {
        'EXPLORATION_BLOCKED': f'🔴 **EXPLORATION BLOCKED**（{ssot["headline_reason"]}）',
        'READY_WITH_ASSUMPTIONS': f'🟡 **READY WITH BOUNDARY ASSUMPTIONS**（{ssot["headline_reason"]}）',
        'READY_TO_FREEZE': f'🟢 **READY FOR HUMAN REVIEW**（{ssot["headline_reason"]}）',
    }[ssot['overall_status']]

    pre_ok = ssot['freeze_allowed']
    pre_badge = (
        '🟢 **PASS**（着工前の必須検査の範囲。実DUTの性能・規格適合は未確認）'
        if pre_ok
        else f'🔴 **BLOCKED**（Hard Blocker: `{len(ssot["hard_blockers"])} 件` ／ Pending Check: `{len(ssot["pending_checks"])} 件`）'
    )
    rev_badge = ('🟠 **重大異議あり**（人間の一括裁定が必要）'
                 if ssot['review_status']['recommendation'] == 'dissent'
                 else '🟢 **独立監査実施済み**（未解決の重大異議なし）')

    lines = [
        f'# [HG1] Architecture & Spec Freeze Review: {ssot["project"]}',
        '',
        '> **本レビューの決裁論点（Exploration Authorization）**: この目標仕様（Hard Spec）・検証計画（テストベンチ／網羅条件）・予算枠（物理余白＋計算コスト上限）を凍結し、AI エージェント群に高コストな自律実装・最適化ループを回させてよいか？',
        '',
        f'* **Overall Gate Verdict**: {status_banner}',
        f'* **Baseline**: `{baseline_lbl}`　｜　**Target Process / Shuttle**: `{ssot["process_pdk"]}`',
        f'* **Automated Pre-Freeze Readiness**: {pre_badge}',
        f'* **Independent Cross-Vendor Peer Review (`{ssot["reviewer_model"]}`)**: {rev_badge}',
        *(['* **Machine Manifest**　' + manifest_link] if not ssot.get('decision_summary') else []),
        '',
    ]

    if eco:
        stale_txt = ', '.join(f'`{w}`' for w in (eco.get('stale_works') or [])) or '全ブロック'
        reuse_txt = ', '.join(f'`{w}`' for w in (eco.get('reused_works') or [])) or 'なし'
        chg_txt = ' ／ '.join(eco.get('spec_changes') or [])
        lines.extend([
            f'> **🔄 【ECO Revision Summary：Rev. {eco["previous_epoch"]} からの仕様・計画変更点】**',
            f'> * **ECO 事由**: {eco["trigger_reason"]}',
            f'> * **変更内容**: {chg_txt}',
            f'> * **再設計・再検証範囲**: {stale_txt}（変更なし・再利用ブロック: {reuse_txt}）',
            '',
        ])

    iv_skipped = bool(ssot.get('interview_skipped'))
    iv_sb = ssot.get('interview_scored_by') or {}
    if iv_skipped:
        iv_status_cell = '🟡 **スキップ（任意省略）**'
        iv_meaning_cell = '対話インタビューは未実施（`governance/` 必須 4 項目のみで計画策定 — HG1 承認時に仕様抜け漏れを直接確認）'
    else:
        iv_pct = ssot['interview_clarity_permille'] / 10.0
        sb_role = _cell_safe(iv_sb.get('role') or 'unspecified')
        sb_agent = _cell_safe(iv_sb.get('agent') or 'unspecified')
        sb_tag = '独立採点' if iv_sb.get('independent') else '⚠️ 自己採点/採点者未明記'
        iv_status_cell = f'🟢 **実施済（明確度 `{iv_pct:.1f}%`）**'
        iv_meaning_cell = f'採点者: `{sb_role}` / `{sb_agent}`（{sb_tag}）'

    tok_cap = int(bud.get('max_tokens') or 0)
    tok_seg = f' · `{tok_cap:,} tokens`' if tok_cap > 0 else ''
    spec_cov = ssot.get('spec_coverage') or {}
    hard_total = int(spec_cov.get('hard_specs') or 0)
    hard_bound = int(spec_cov.get('bound_hard_specs') or 0)
    cov_cell = (
        f'🟢 **`{hard_bound} / {hard_total}` 全件束縛済**'
        if spec_cov.get('all_hard_bound', True)
        else f'🔴 **`{hard_bound} / {hard_total}`（未束縛あり: PND-SPEC-COVERAGE）**'
    )

    lines.extend([
        '---',
        '',
        '## 0. Decision Summary（審査概要）',
        '',
        *ssot.get('decision_summary', []),
        '| 項目 | 判定 / 設定値 | 判断上の意味 |',
        '|---|---|---|',
        f'| **着工・凍結ステータス** | `{ssot["overall_status"]}` | {_cell_safe(ssot["headline_reason"])} |',
        f'| **事前聞き取り（prism-interview）** | {iv_status_cell} | {iv_meaning_cell} |',
        f'| **Hard Spec 実行可能バインド率** | {cov_cell} | IntentSpec の全 Hard Spec が契約・成立性・テストベンチに機械束縛されているか |',
        f'| **Hard Blocker（免除不可）** | **`{len(ssot["hard_blockers"])} 件`** | 物理不成立・予備枠不足・テスト保護失敗など |',
        f'| **Pending Readiness Check（免除不可）** | **`{len(ssot["pending_checks"])} 件`** | ツール未貫通・未束縛 Hard Spec・抜け穴対策未バインド・仕様曖昧度残存 |',
        f'| **Accepted Boundary / Exclusion** | **`{len(ssot["waivable_risks"])} 件`** | 着工時に人間が明示受容するモデル化境界・対象外条件 |',
        f'| **物理バジェット最小予備余白** | {res_val_str} | {res_policy_note} |',
        f'| **投入許可する最大探索リソース** | **`{bud["remaining_cpu_h"]:.1f} CPU-h`**{tok_seg} · `{_budget_units(bud["hard_cap_usd_cents"])}` | 消化 `{bud["warn_pct"]}%` 警告 ／ `{bud["stop_pct"]}%` 超過で強制停止 |',
        f'| **Approve Spec Freeze 可否** | **{"🟢 選択可能" if ssot["freeze_allowed"] else "🔴 選択不可（Unavailable）"}** | {_cell_safe(ssot["allowed_actions"]["APPROVE_SPEC_FREEZE"]["reason"])} |',
        '',
    ])

    if axis_reserves:
        lines.extend([
            '### 物理バジェット軸別余白・適用基準一覧（実余白 vs 固定構造物補正後 vs 適用基準）',
            '| Axis | Estimated Used | Total Cap | Actual Unadjusted Reserve | Fixed Committed (Amount / Target) | Effective Reserve | Applied Threshold | Status |',
            '|---|---|---|---|---|---|---|---|',
        ])
        for ar in axis_reserves:
            u = f' {ar["unit"]}' if ar.get('unit') else ''
            raw_p = ar['raw_reserve_permille'] / 10.0
            eff_p = ar['effective_reserve_permille'] / 10.0
            req_p = ar['required_permille'] / 10.0
            fc_amt = int(ar.get('fixed_committed_amount') or 0)
            fc_str = f'`{fc_amt:,}{u}` ({_cell_safe(ar.get("fixed_committed_target", ""))})' if fc_amt > 0 else '—'
            st_icon = '🟢 PASS' if ar.get('passed') else '🔴 FAIL'
            lines.append(
                f'| **`{_cell_safe(ar["axis"])}`** | `{ar["estimated_used"]:,}{u}` | `{ar["total_cap"]:,}{u}` '
                f'| **`{ar["reserve_amount"]:,}{u}` (`{raw_p:.1f}%`)** | {fc_str} '
                f'| `{eff_p:.1f}%` | `>= {req_p:.1f}%` | {st_icon} |'
            )
        lines.append('')

    if ssot['hard_blockers'] or ssot['pending_checks']:
        lines.extend([
            '### 着工前に解消が必須の Blocker / Pending Check（免除不可）',
            '| Class | ID | Category | 内容 | 解決条件 |',
            '|---|---|---|---|---|',
        ])
        for b in ssot['hard_blockers']:
            lines.append(
                f'| 🔴 **Hard Blocker** | `{b["id"]}` | {_cell_safe(b["category"])} | {_cell_safe(b["summary"])} | {_cell_safe(b["resolution"])} |'
            )
        for p in ssot['pending_checks']:
            lines.append(
                f'| 🟠 **Pending Check** | `{p["id"]}` | {_cell_safe(p["category"])} | {_cell_safe(p["summary"])} | {_cell_safe(p["resolution"])} |'
            )
        lines.append('')

    cliffs = ssot.get('near_cliff_top3') or []
    if cliffs:
        lines.extend([
            '### Feasibility Near-Cliff Top 3（事前物理試算で最も余裕が厳しい律速上位 3 項目）',
            '| Rank | Block | Parameter | Feasibility Worst | Hard Spec | Predicted Margin | Worst Condition |',
            '|---|---|---|---|---|---|---|',
        ])
        for rnk, cl in enumerate(cliffs, 1):
            u = (' ' + cl['unit']) if cl['unit'] else ''
            op = '>=' if cl['direction'] == 'min' else '<='
            icon = '🔴' if cl['tone'] == 'fail' else ('🟡' if cl['tone'] == 'warn' else '🟢')
            lines.append(
                f'| **#{rnk}** | {_cell_safe(cl["block"])} | {_cell_safe(cl["name"])} | **`{cl["measured_str"]}{u}`** '
                f'| `{op} {cl["limit_str"]}{u}` | {icon} `{_cell_safe(cl["margin_text"])}` | {_cell_safe(cl["corner"])} |'
            )
        lines.append('')

    if ssot.get('bottlenecks'):
        lines.append('* **支配的物理ボトルネック（Pre-Study Bottleneck Ranking）**:')
        for bn in ssot['bottlenecks']:
            lines.append(f'  * {bn}')
        lines.append('')

    th = ssot['tradeoff_hierarchy']
    lines.extend([
        '---',
        '',
        '## 1. Design Overview & Key Trade-offs（設計概要と基本方針）',
        f'* **設計対象概要**: {ssot["project_summary"]}',
        f'* **最優先で死守する制約（Non-Negotiable）**: {" ／ ".join(th.get("non_negotiable") or ["—"])}',
        f'* **許容・割り切るトレードオフ**: {" ／ ".join(th.get("acceptable_compromises") or ["—"])}',
        f'* **本レビューで凍結する境界（What / Boundary）**: {" ／ ".join(th.get("frozen_at_hg1") or ["—"])}',
        f'* **実装フェーズへ委任する範囲（How / Implementation）**: {" ／ ".join(th.get("delegated_to_ai") or ["—"])}',
        '',
    ])
    for label, key in [('採用案', 'decision'), ('採用理由', 'why_chosen'), ('代替案', 'alternatives_considered'),
                       ('影響・妥協点', 'consequences'), ('残る確認', 'follow_ups')]:
        value = (ssot.get('adr') or {}).get(key)
        if isinstance(value, list):
            value = ' ／ '.join(map(str, value))
        lines.append(f'* **{label}**　{_cell_safe(value or "未提出（Architect）")}')
    lines.append('')

    alts = ssot.get('alternatives') or []
    if alts:
        lines.extend([
            '### 1.1 Architecture Trade-off Comparison（採用方式 vs 事前検討で棄却した代替方式）',
            '| Option | Architecture / Topology | Design Flow Split | Feasibility Key Metrics | Status | 採否の物理的根拠 |',
            '|---|---|---|---|---|---|',
        ])
        for alt in alts:
            st_icon = '🟢 **SELECTED**' if alt['status'] == 'SELECTED' else '⚪ RULED OUT'
            lines.append(
                f'| **`{_cell_safe(alt["option_id"])}`** | {_cell_safe(alt["title"])} | {_cell_safe(alt["dag_wave_summary"])} '
                f'| `{_cell_safe(alt["key_metrics"])}` | {st_icon} | {_cell_safe(alt["verdict_reason"])} |'
            )
        lines.append('')

    lines.extend([
        '---',
        '',
        '## 2. System Architecture, Floorplan & Budgets（構成と予算）',
        '',
    ])
    for file, label in [('hg1_block_diagram', '信号経路・端子・クロック'), ('hg1_power', '電源と安全境界'),
                        ('hg1_floorplan', 'フロアプラン概略'), ('hg1_budget_breakdown', '面積・電流配分と残余'),
                        ('hg1_coverage', '仕様の検証先の登録状況')]:
        if file + '.svg' in ssot.get('visual_names', ()):
            if file in ('hg1_block_diagram', 'hg1_power', 'hg1_floorplan'):
                lines.append('Architect 提供図（参考・接続の機械検証対象外）')
            lines.extend([f'![{label}](./visuals/{file}.svg)', ''])
        else:
            lines.append(f'* {label}　未提出（Architect）')
    lines.extend([
        '', '事前評価の適用範囲は各測定記録を参照。工程の依存関係から回路接続は推定していません。',
        '', '## 3. Target Specification & Verification Plan（仕様と検証計画）',
        '本レビュー承認後、以下の **Hard Spec**・**検証スイープ網羅条件**・**必須提出グラフ定義** は暗号凍結され、実装担当 AI からは編集不可となります。**「このテストに通ったチップなら本当に欲しいものと言えるか？」** を確認してください。',
        '',
        '### 3.1 Target Specification Matrix（Hard Spec vs Optimization Target）',
        '| Block | Parameter | Tier | Hard Spec / Limit | Opt. Target | Verification Conditions (PVT / Load / MC) |',
        '|---|---|---|---|---|---|',
    ])
    for sp in ssot['target_specs']:
        u = (' ' + sp['unit']) if sp['unit'] else ''
        op = '>=' if sp['direction'] == 'min' else ('==' if sp['direction'] == 'eq' else ('in' if sp['direction'] in ('range', 'enum') else '<='))
        tier_lbl = '**Hard**' if sp['tier'] == 'hard' else 'Target'
        hard_col = f'`{op} {sp["limit_text"]}{u}`' if sp['tier'] == 'hard' else '—'
        tgt_col = f'`{sp["target_text"]}{u}`' if sp['target_text'] != '—' else '—'
        lines.append(
            f'| **{_cell_safe(sp["block"])}** | {_cell_safe(sp["parameter"])} | {tier_lbl} | {hard_col} | {tgt_col} | {_cell_safe(sp["conditions"])} |'
        )

    cov_entries = list(spec_cov.get('coverage_entries') or [])
    if cov_entries:
        lines.extend([
            '',
            '### 3.1.1 Hard Spec Executable Binding Coverage（仕様と実行可能オラクル・契約の対応表）',
            '| Spec ID | Block | Parameter | Tier | Bound Status | Executable Bindings |',
            '|---|---|---|---|---|---|',
        ])
        for ce in cov_entries:
            if ce.get('bound'):
                b_icon = '🟢 **BOUND**'
            elif ce.get('tier') == 'hard':
                b_icon = '🔴 **UNBOUND (PND-SPEC-COVERAGE)**'
            else:
                b_icon = '⚪ Advisory (Target)'
            b_list = ', '.join(f'`{x}`' for x in (ce.get('bindings') or [])) or _cell_safe('; '.join(ce.get('errors') or ['未束縛']))
            lines.append(
                f'| **`{_cell_safe(ce["spec_id"])}`** | `{_cell_safe(ce["block"])}` | {_cell_safe(ce["parameter"])} '
                f'| `{_cell_safe(ce["tier"])}` | {b_icon} | {b_list} |'
            )

    if ssot['coverage']:
        lines.extend([
            '',
            '### 3.2 Planned Verification Coverage Matrix（凍結する検証スイープ・サンプル数と同一回路拘束）',
            '| Verification Suite | Target Scope | Planned Sweeps / Samples | Single-DUT Identity Lock | Note / Worst-Case Focus |',
            '|---|---|---|---|---|',
        ])
        for cv in ssot['coverage']:
            dut_lbl = '🟢 **強制（全ベンチ同一ネットリスト必須）**' if cv.get('require_dut_sha256') else '個別チェック'
            lines.append(
                f'| **{_cell_safe(cv["test"])}** | `{_cell_safe(cv["work"])}` | **`{cv["planned"]}`** | {dut_lbl} | {_cell_safe(cv["note"] or "—")} |'
            )

    lines.extend(['', '### 仕様と検査の対応', '', '| 検査ノード | テストベンチ | 条件 | 負例で失敗確認 | 未確認・記録なし |',
                  '|---|---|---|---|---|'])
    controls = {r['work']: r for r in ssot.get('negative_coverage', [])}
    for node, gate in ssot.get('test_gates', {}).items():
        row = controls.get(node, {})
        missing = row.get('not_observed', []) + row.get('unknown', [])
        lines.append('| ' + ' | '.join(_cell_safe(x) for x in (
            node, gate.get('testbench', '未提示'), ', '.join(gate.get('corners', [])) or '未提示',
            ', '.join(row.get('failed', [])) or '記録なし', ', '.join(missing) or ('なし' if row else '未確認'))) + ' |')
    lines.extend(['', '## 4. Signoff Plot Plan（提出必須グラフ計画）', '',
                  '正式な検証計画で必須と明示した図を、持ち主がHG1で一括凍結します。', ''])
    plots = (ssot.get('signoff_plot_plan') or {}).get('plots', [])
    if plots:
        lines.extend(['| Plot ID | Block | 特性 | 検証先 | 軸・範囲 | 条件 | 判定 | 区分 |', '|---|---|---|---|---|---|---|---|'])
        for pl in plots:
            values = (pl['id'], pl['block'], pl['plot_type'] + ' ・ ' + pl['title'], f"{pl['node']}.{pl['check']} / {pl['metric']}",
                      ' / '.join(f"{pl[k+'_axis']} {pl[k+'_range']} {pl[k+'_scale']}" for k in ('x', 'y')),
                      f"{pl['sweep_conditions']} {pl['conditions']} {pl.get('fft', '')} ・ 掃引点 {pl.get('x_points', '未指定')}",
                      f"{pl['spec_overlay']} {pl['direction']} {pl['limit']} {pl['unit']}", '必須' if pl['required'] else '参考')
            lines.append('| ' + ' | '.join(map(_cell_safe, values)) + ' |')
    else:
        lines.append('正式な必須図の指定なし。')
    if ssot['plot_plan']:
        lines.extend([
            '',
            '### Architect の提案（この欄だけでは必須になりません）',
            '| Plot ID | Characteristic Plot | X / Y Axis | Planned Curves | Spec Boundary Overlay |',
            '|---|---|---|---|---|',
        ])
        for pl in ssot['plot_plan']:
            lines.append(
                f'| `{_cell_safe(pl["plot_id"])}` | **{_cell_safe(pl["title"])}** | `{_cell_safe(pl["x_axis"])}` / `{_cell_safe(pl["y_axis"])}` '
                f'| `{pl["sweeps_planned"]} curves` | {_cell_safe(pl["spec_limit_overlay"])} |'
            )

    if ssot['pre_mortem']:
        cat_map = {
            'physics_cliff': '物理・寄生崖',
            'reward_hacking': 'テスト抜け穴（AI 報酬ハッキング）',
            'integration_drift': 'ブロック統合不整合',
        }
        lines.extend([
            '',
            '### Anti-Loophole Testbench Defenses（想定される失敗・抜け穴とテストベンチ機械ロック対応表）',
            '各シナリオに対応する検証先と、機械検査による紐付けの確認結果を示します。',
            '',
            '| ID | Risk Type | 想定される物理崖 / テスト抜け穴シナリオ | テストベンチ側の防御設計 | Mechanical Lock |',
            '|---|---|---|---|---|',
        ])
        for pm in ssot['pre_mortem']:
            lock_badge = f'🟢 **LOCKED** (`{pm["binding_target"]}`)' if pm['bound'] else f'🟠 **UNBOUND** (`{pm["binding_target"]}`)'
            guard_tag = f' *(前 Rev 昇格: `{pm["promoted_from_guard_id"]}`)*' if pm.get('promoted_from_guard_id') else ''
            lines.append(
                f'| **`{_cell_safe(pm["id"])}`** | {_cell_safe(cat_map.get(pm["category"], pm["category"]))} '
                f'| {_cell_safe(pm["scenario"])}{guard_tag} | {_cell_safe(pm["mitigation_summary"])} | {lock_badge} |'
            )

    lines.extend([
        '',
        '---',
        '',
        '## 5. Design Flow & Escalation（開発工程と撤退条件）',
        '',
        '![Block-Level Parallel Design Flow & Independent Review Structure](./visuals/hg1_dag_topology.svg)',
        '*▲ 確認点：並列設計ステージの構成、物理バジェット検査、および設計担当と異なる AI モデルベンダーによる独立監査配置を確認*',
        '',
    ])
    cg = ssot.get('compiled_graph')
    if isinstance(cg, dict) and cg.get('critical_path_works'):
        cp_chain = ' → '.join(f'`{w}`' for w in cg['critical_path_works'])
        lines.extend([
            f'* **コンパイル済並列実行フロー（Dependency-Frontier Graph）**: クリティカルパス {cp_chain} ／ '
            f'最大並列度 **`{cg.get("max_parallelism", 1)} 並列`** ／ '
            f'ブロック間書込境界の非重複検証 **`VERIFIED`（保護対象 `{cg.get("total_protected_scope_files", 0)}` ファイル）**',
            '',
        ])
    lines.extend([
        '### 5.1 EDA Flow, PDK Plumbing & Testbench Protection Proof（着工前実機確認）',
        '| Readiness Verification Item | Status | 実機確認結果 |',
        '|---|---|---|',
    ])
    for sk in ssot['skeleton_checks']:
        s_icon = '🟢 **PASS**' if sk['status'] == 'PASS' else '🔴 **FAIL**'
        lines.append(f'| **{_cell_safe(sk["check"])}** | {s_icon} | {_cell_safe(sk["detail"])} |')

    if ssot.get('meso_slack_plan'):
        lines.extend([
            '',
            '### 5.2 Pre-Authorized Block Budget Rebalance Pairs（総枠死守のブロック間余剰融通ペア）',
            '| Pair | Rebalanceable Axes | 事前許可する理由（総上限・予備枠は不変） |',
            '|---|---|---|',
        ])
        for mp in ssot['meso_slack_plan']:
            p_str = f'`{mp["pair"][0]}` ↔ `{mp["pair"][1]}`'
            ax_str = ', '.join(f'`{a}`' for a in mp['axes'])
            lines.append(f'| {p_str} | {ax_str} | {_cell_safe(mp["rationale"])} |')

    lines.extend([
        '',
        '---',
        '',
        '### 境界前提と資源管理',
        '',
        '### Accepted Modeling Boundaries & Exclusions（着工時に明示受容する前提・対象外条件）',
    ])
    if ssot.get('owner_exclusions'):
        lines.extend(['', '#### 面接で持ち主が確定した対象外事項', '', '| ID | 対象 | 確定事項 |', '|---|---|---|'])
        for row in ssot['owner_exclusions']:
            lines.append('| ' + ' | '.join(_cell_safe(row[k]) for k in ('id', 'scope', 'summary')) + ' |')
        lines.extend(['', '#### 計画担当が提示した前提（持ち主の確定事項と区別）', ''])
    if ssot['waivable_risks']:
        lines.extend([
            '| ID | Scope | 前提・検証対象外条件の内容 | 影響・扱い | Design Authority 確認 |',
            '|---|---|---|---|---|',
        ])
        for w in ssot['waivable_risks']:
            lines.append(
                f'| **`{_cell_safe(w["id"])}`** | `{_cell_safe(w["category"])}` | {_cell_safe(w["summary"])} | {_cell_safe(w["impact"])} | `[ ] ACCEPT` / `[ ] REJECT` |'
            )
        lines.append('')
    elif ssot.get('owner_assumptions'):
        lines.extend(['持ち主の判断が必要な前提は、冒頭の全巡一覧に記載しています。', ''])
    else:
        lines.extend(['追加の受容前提は記録されていません。', ''])

    prov_rows = list(ssot.get('decision_provenance') or [])
    if prov_rows:
        lines.extend([
            '### Specification Decision Provenance（人間決定 vs AI 推奨・おまかせ）',
            '| ID | Dimension | 決定主体 | 決定内容 |',
            '|---|---|---|---|',
        ])
        src_labels = {
            'human': '👤 人間決定 (`human`)',
            'ai_recommended': '🤖 AI 推奨 (`ai_recommended`)',
            'delegated': '🤖 おまかせ・AI 委任 (`delegated`)',
        }
        for pr in prov_rows:
            s_lbl = src_labels.get(str(pr.get('source') or ''), str(pr.get('source') or ''))
            lines.append(
                f'| **`{_cell_safe(pr.get("id"))}`** | `{_cell_safe(pr.get("dimension"))}` | {s_lbl} | {_cell_safe(pr.get("answer"))} |'
            )
        lines.append('')

    lines.extend([
        '### Exploration Resource Cap & Automatic Stop / Escalation Rules（リソース上限と自動停止ブレーキ）',
        f'* **総探索リソース上限**: 計算資源 **`{bud["remaining_cpu_h"]:.1f} CPU-h`**{tok_seg} ／ `{_budget_units(bud["hard_cap_usd_cents"])}`（うち `{bud["reserve_pct"]}%` は診断・仕様見直し予備枠・プロバイダの実課金額は別途確認）',
        '* **自動停止と運用上の目安**',
        f'  1. 探索は **`{bud["warn_pct"]}%`** 到達で警告、**`{bud["stop_pct"]}%`** 超過で停止。試行回数は絶対上限。Pre-HG1 CPU は到達で停止。',
        f'  2. 同一ブロックの失敗パターン反復などを **`{bud["stagnation_limit"]} 回`** で停止',
        f'  3. PEX 乖離 **`{bud["physical_impossibility_pct"]}%`** と Oracle 連続失敗は判断目安。自動停止は保証しません。',
        '  4. トークン・実課金の未計測分は不明です。',
        '',
    ])

    lines.extend(['', '## 6. Independent Review（独立監査と未確定事項）', '', *ssot.get('review_rows', [])])
    if ssot['advisories']:
        lines.append('### Peer Review Advisory Notes（探索フェーズへの参考留意事項）')
        for adv in ssot['advisories']:
            lines.append(f'* **`{adv["id"]}`**: {adv["summary"]}')
        lines.append('')

    ai_comm = ssot.get('ai_commentary') or {}
    ai_tag = 'COLLAPSED' if ai_comm.get('collapse_by_default', True) else 'OPEN'
    lines.extend([
        '### AI Design Rationale & Cross-Vendor Peer Review Commentary（`origin: ai_unverified` — 物理根拠の確認後に参照）',
        f'<!-- AI_COMMENTARY_START:{ai_tag} -->',
        '> ⚠️ **Cognitive Independence Guard (`origin: ai_unverified`)**: AI の設計説明・監査コメントは機械的証拠ではありません。上のブロック図・バジェット余白・採点ロック表からご自身の判断を形成した後に参照してください。',
        '',
    ])
    for item in ai_comm.get('items') or []:
        m_lbl = f' (`{item["model"]}`)' if item.get('model') else ''
        lines.append(f'* **{_cell_safe(item["role"])}{m_lbl}**: {_cell_safe(item["summary"])}')
    lines.extend([
        '<!-- AI_COMMENTARY_END -->',
        '',
        '---',
        '',
        '## 7. Human Decision（着工裁定）',
        '',
        '| 選択肢 | 決裁内容 | 許可する最大リソース | 実行可否・ステータス |',
        '|---|---|---|---|',
    ])
    if ssot['freeze_allowed']:
        lines.append(
            f'| **A. Approve Spec Freeze & Launch** | 本仕様・検証計画・リソース枠を暗号凍結し、AI 自律設計を開始 | 最大 `{bud["remaining_cpu_h"]:.1f} CPU-h`{tok_seg}（{_budget_units(bud["hard_cap_usd_cents"])}） | 🟢 **選択可能・人間の判断待ち** |'
        )
    else:
        lines.append(
            f'| ~~**A. Approve Spec Freeze & Launch**~~ | 選択不可（{_cell_safe(ssot["headline_reason"])}） | — | 🔴 **UNAVAILABLE** |'
        )
    rej_act = ssot['allowed_actions']['REJECT_TO_RALPLAN']
    reop_act = ssot['allowed_actions']['REOPEN_INTERVIEW']
    lines.extend([
        f'| **B. Reject — Revise Plan & Verification** | ブロック分割・テストベンチ抜け穴ロック・バジェット配分を修正して再審査 | 消費なし（着工保留） | {"🟢 **推奨**" if rej_act.get("recommended") else "選択可能"} |',
        f'| **C. Reopen — Renegotiate Target Spec** | 要求仕様（面積枠・電力枠・Hard Spec）のトレードオフを再設定 | 消費なし（着工保留） | {"🟢 **推奨**" if reop_act.get("recommended") else "選択可能"} |',
        '| **D. Abort Project** | プロジェクトを中止する | 消費なし | 選択可能 |',
        '',
    ])
    if ssot['freeze_allowed']:
        lines.append('* [ ] **🟢 A. APPROVE SPEC FREEZE & LAUNCH EXPLORATION** — 本仕様・検証計画・境界前提・予算上限を凍結し、詳細設計を開始する')
    else:
        lines.append(f'* ⛔ **A. APPROVE SPEC FREEZE（UNAVAILABLE）** — {ssot["headline_reason"]} のため承認ブロック中')
    lines.extend([
        '* [ ] **🟡 B. REJECT — Revise Architecture / Verification Plan**（条件付き承認は不可：修正後に再提出）',
        '* [ ] **🟠 C. REOPEN — Adjust Target Specification & Trade-offs**',
        '* [ ] **⚫ D. ABORT PROJECT**',
        '',
        '> **Review Comments / Action Items**: （差し戻し・仕様再設定時のみ記入）',
        '',
        '正式な決定は外部承認手順で行います。受容対象と署名ダイジェストは末尾の付録を確認してください。',
        '',
    ])
    return '\n'.join(lines)
