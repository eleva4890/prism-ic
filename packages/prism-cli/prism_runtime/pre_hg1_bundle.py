"""HG1 PDR bundle: committed snapshot digest, structured blocked reasons, and the SSOT-verified HG1 dossier.

`compile_hg1_pdr_bundle` evaluates `G_HG1 -> P_HG1 = T(G_HG1, 'hg1_pdr', H)`, auto-renders deterministic
architecture/budget/DAG SVGs, and publishes `hg1_manifest.json`, `evidence_graph.json`, `HG1_REVIEW.md` and a
standalone `hg1_review.html`. A bundle never approves: `can_promote` and `can_approve_from_file` stay false.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from prism_core.canonical import canonical, commit_sha, digest
from prism_core.chip_dag import parallel_work_waves
from prism_core.dag import compile_dag
from prism_core.graph_compiler import compile_execution_graph
from prism_core.plan import PLAN_PATH
from prism_core.pre_hg1 import synthesize_skipped_intent
from prism_core.review_facts import kickoff_comparison, manifest_review

from .documents import file_hashes, parse_dag, parse_json, parse_quantities, publish
from .git_snapshot import Revision, git, require_external
from .oracle_runner import GOVERNANCE_PREFIX, ORACLE_PREFIX
from .progress import emit_hg1_dossier_progress, resolve_default_progress_path
from .review_sheet import (
    compile_review_html,
    evaluate_hg1_ssot,
    hg1_pdr_review_md,
    render_budget_breakdown_svg,
    render_dag_topology_svg,
    render_schematic_svg,
)

HG1_MANIFEST_SCHEMA = 'prism.hg1-manifest/v1'


def _preparation(plan, intent):
    """Report bindings only. An Interview or a registered check is not evidence."""
    contract = plan.get('design_contract') or {}
    rules = contract.get('requirements', {})
    targets: dict[str, list[str]] = {}
    for key, rule in rules.items():
        targets.setdefault(rule.get('requirement_id', key), []).append(key)
    specs = [{'id': s['id'], 'tier': s['tier'], 'verification_targets': sorted(targets.get(s['id'], []))}
             for s in (intent or {}).get('specifications', [])]
    return {'design_contract_present': bool(contract), 'requirements': specs,
            'contract_bytes': len(canonical(contract)) if contract else 0,
            'review_context_limit_bytes': 256 * 1024,
            'missing_required_ids': [s['id'] for s in specs if s['tier'] == 'hard' and not s['verification_targets']]}


def _toolchain_reasons(root: Path, result: dict[str, Any] | None, error: str) -> list[dict[str, str]]:
    def reason(target: str, actual: str, threshold: str, next_action: str) -> dict[str, str]:
        return {
            'code': 'TOOLCHAIN_MISSING_OR_MISMATCH', 'target': target, 'node': 'skeleton', 'actual': actual[:120],
            'threshold': threshold, 'next_action': next_action, 'owner': 'human',
        }

    reasons: list[dict[str, str]] = []
    if result is not None:
        pdk, next_command = result['pdk'], result['next_command']
        if not result['pdk_ok']:
            reasons.append(reason(f'PDK ({pdk["id"]})', pdk['detail'], pdk['required_revision'][:12], next_command))
        reasons.extend(
            reason(f'EDA ({row["id"]})', row['detail'], str(row['required'])[:64], next_command)
            for row in result['tools'] if not row['ok']
        )
    return reasons or [reason(
        'governance/toolchain.json', error, 'PDK・EDA 宣言と実環境の一致', f'prism toolchain plan --root "{root}"',
    )]


def compute_pre_hg1_snapshot_sha256(files: dict[str, bytes]) -> str:
    """Compute canonical SHA-256 over all files mounted into the Pre-HG1 feasibility sandbox."""
    has_gov_or_oracle = any(k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)) for k in files)
    if not has_gov_or_oracle:
        raise ValueError('repository has no governance/ or verify/ files')
    return digest(file_hashes(files))


def _fmt_pm(permille: int) -> str:
    sign = '-' if permille < 0 else ''
    av = abs(permille)
    return f'{sign}{av // 10}.{av % 10}%'


def build_pre_hg1_blocked_reasons(
    *,
    feas_eval: dict[str, Any],
    feas_report: dict[str, Any],
    l1_blockers: list[str] | None = None,
    controls: dict[str, Any] | None = None,
    integration_controls: dict[str, Any] | None = None,
    control_gap: str | None = None,
    failed_works: list[str] | None = None,
    budget_verdict: str = 'Pending',
    budget_reasons: list[str] | None = None,
    budget_node: dict[str, Any] | None = None,
    budget_doc: dict[str, Any] | None = None,
    tamper_ok: bool = True,
) -> list[dict[str, str]]:
    """Build canonical structured `blocked_reasons` shared identically by Pi CLI and Dashboard."""
    reasons: list[dict[str, str]] = []
    if not feas_eval.get('feasible'):
        cx = feas_report.get('counterexample') or {}
        reasons.append({
            'code': 'FEASIBILITY_INFEASIBLE',
            'target': 'Feasibility',
            'node': 'skeleton',
            'actual': str(cx.get('measured_vs_limit') or cx.get('summary') or 'INFEASIBLE')[:120],
            'threshold': '物理成立（FEASIBLE）',
            'next_action': '要求仕様・面積枠・電力枠を再交渉してください',
            'owner': 'human',
        })
    res_viol = list(feas_eval.get('reserve_violations') or [])
    if res_viol:
        parts = [f'{rv["axis"]} {_fmt_pm(int(rv["reserve_permille"]))}' for rv in res_viol]
        req_txt = ', '.join(sorted({_fmt_pm(int(rv['required_permille'])) for rv in res_viol}))
        reasons.append({
            'code': 'RESERVE_BELOW_THRESHOLD',
            'target': ', '.join(rv['axis'] for rv in res_viol)[:64],
            'node': 'budget',
            'actual': '、'.join(parts)[:120],
            'threshold': f'基準 {req_txt}',
            'next_action': '配分を直すか、governance/budget.yaml の reserve_policy に理由と固定構造物を書く',
            'owner': 'human',
        })
    if budget_verdict == 'Fail':
        totals = (budget_doc.get('total') if isinstance(budget_doc, dict) else {}) or {}
        allocs = ((budget_node or {}).get('allocated') if isinstance(budget_node, dict) else {}) or {}
        over_parts: list[str] = []
        for br in (budget_reasons or []):
            if br.startswith('allocation_over:'):
                ax = br.split(':', 1)[1]
                used = (allocs.get(ax) or {}).get('used_ceil')
                cap = totals.get(ax)
                if used is not None and cap is not None:
                    over_parts.append(f'{ax}: {used:,} / {cap:,}')
                else:
                    over_parts.append(ax)
        reasons.append({
            'code': 'BUDGET_ALLOCATION_OVER',
            'target': 'A_budget_check',
            'node': 'budget',
            'actual': (', '.join(over_parts) or ', '.join(budget_reasons or ['Fail']))[:120],
            'threshold': '配分合計 <= 全体上限',
            'next_action': 'governance/budget.yaml の allocations 合計と reserve を上限以内に収める',
            'owner': 'human',
        })
    if l1_blockers:
        disconnected = any(str(b).startswith('unconnected_eda_oracle') for b in l1_blockers)
        l1_head = ', '.join(l1_blockers[:3])
        if len(l1_blockers) > 3:
            l1_head = f'{l1_head} (+{len(l1_blockers) - 3} more)'
        reasons.append({
            'code': 'L1_SKELETON_FAILED',
            'target': 'verify/run_l1.py' if disconnected else 'G1_walking_skeleton',
            'node': 'skeleton',
            'actual': l1_head[:120],
            'threshold': 'blockers = 0',
            'next_action': ('雛形の Oracle は未接続です。固有の実測処理と良品・不良品の対照例を接続し再検証してください'
                            if disconnected else 'verify/run_l1.py と対照例を確認し、L1 の失敗原因を解消してください'),
            'owner': 'ai',
        })
    fw = list(failed_works or [])
    if not fw and isinstance(controls, dict) and controls.get('failures'):
        fw = [str(x) for x in controls['failures']]
    if fw:
        ctrl_present = bool(controls and controls.get('present'))
        head_w = fw[0]
        extra_cnt = len(fw) - 1
        target_lbl = f'{head_w} ほか {extra_cnt} 件' if extra_cnt > 0 else head_w
        if not ctrl_present:
            reasons.append({
                'code': 'WORK_UNIMPLEMENTED_OR_FAILED',
                'target': target_lbl[:64],
                'node': f'work:{head_w}',
                'actual': f'不合格 Work {len(fw)} 件（対照見本なし）',
                'threshold': '全 Work 合格、または good/bad 見本合格',
                'next_action': 'verify/fixtures/<Work>/{good,bad}（または checks/<check>/{good,bad}）に見本を置く',
                'owner': 'ai',
            })
        else:
            # J-11: Surface the first concrete oracle control failure detail directly in blocked_reasons & dashboard.
            ctrl_results = (controls.get('results') or {}) if isinstance(controls, dict) else {}
            first_detail = ''
            for w_fail in fw:
                det_txt = str((ctrl_results.get(w_fail) or {}).get('detail') or '').strip()
                if det_txt:
                    first_detail = f'{w_fail}: {det_txt}'
                    break
            actual_txt = (
                f'対照見本失敗 {len(fw)} 件（{first_detail}）'
                if first_detail
                else f'対照見本失敗 {len(fw)} 件'
            )
            reasons.append({
                'code': 'WORK_CONTROLS_FAILED',
                'target': target_lbl[:64],
                'node': f'work:{head_w}',
                'actual': actual_txt[:180],
                'threshold': '全 Work の good=Pass / bad=Fail',
                'next_action': 'verify/fixtures/<Work>/{good,bad}（または checks/<check>/{good,bad}）と verify/run_work.py を修正する',
                'owner': 'ai',
            })
    if isinstance(integration_controls, dict) and integration_controls.get('present') and not integration_controls.get('passed'):
        iid = str(integration_controls.get('node') or 'integration_gate')
        det = str(integration_controls.get('detail') or 'integration controls failed')
        reasons.append({
            'code': 'INTEGRATION_CONTROLS_FAILED',
            'target': iid[:64],
            'node': f'integration:{iid}',
            'actual': det[:180],
            'threshold': 'integration_gate の good=Pass / bad=Fail（negative_only 時は bad=Fail）',
            'next_action': f'verify/fixtures/{iid}/{{good,bad}} と integration_gate.oracle_cmd を修正する',
            'owner': 'ai',
        })
    if control_gap:
        sample = controls if control_gap == 'Work' else integration_controls
        if not (sample or {}).get('present'):
            reasons.append(dict(code='WORK_CONTROLS_FAILED', node='skeleton', target=control_gap, owner='ai',
                                actual='対照試験が未実施', threshold='凍結対象の検証器で対照試験に合格',
                                next_action=f'{control_gap} の良品と不良品の対照例を用意してください'))
    if not tamper_ok:
        reasons.append({
            'code': 'WRITE_SCOPE_LOCK_FAILED',
            'target': 'verify/',
            'node': 'freeze',
            'actual': '改ざん検知失敗',
            'threshold': '1 バイト改変を拒否',
            'next_action': 'governance/plan.json の write_scope が verify/ を含まないことを確認する',
            'owner': 'ai',
        })
    return reasons


def _coverage_diagram(coverage):
    """Only render declared bindings, never derive signal connections from scheduling."""
    from .i18n import tr
    blocks = []
    for n, (key, title) in enumerate([('hard_specs', tr('figure.hard')), ('target_specs', tr('figure.target'))]):
        if key in coverage:
            blocks.append({'id': key, 'x': 16 + 260 * n, 'y': 42, 'w': 244, 'h': 60, 'kind': 'io',
                           'label': title, 'sub': f"{coverage.get('bound_' + key, '—')} / {coverage[key]} mapped"})
    return render_schematic_svg({'title': tr('figure.mapping'), 'blocks': blocks, 'wires': []})


def _build_kickoff_card(
    intent_spec: dict[str, Any],
    plan: dict[str, Any] | None,
    last_iter: dict[str, Any],
    hg2_closure_items: list[Any],
) -> str:
    """Render the H-6 5-item Kickoff Authorization Card (extracted to keep bundle complexity <= 60)."""
    from .hg1_review_sheet import render_kickoff_authorization_card
    ap_plan = (plan or {}).get('abort_policy') if isinstance(plan, dict) else {}
    unv_items: list[str] = [
        f'{c.get("id")}: {c.get("node")}.{c.get("check")} ({c.get("summary")})'
        for c in hg2_closure_items
        if isinstance(c, dict)
    ]
    ws_ev = last_iter.get('walking_skeleton_evidence') if isinstance(last_iter, dict) else {}
    if isinstance(ws_ev, dict) and isinstance(ws_ev.get('negative_only_works'), dict):
        for n_wid, n_reason in sorted(ws_ev['negative_only_works'].items()):
            unv_items.append(f'negative_only ({n_wid}): {str(n_reason)[:120]}（HG2 までに実設計で検証）')
    if isinstance(plan, dict) and isinstance(plan.get('atomic_gates'), dict):
        for g_wid, g_cfg in sorted(plan['atomic_gates'].items()):
            if isinstance(g_cfg, dict) and isinstance(g_cfg.get('check_tiers'), dict):
                t2_chks = [k for k, v in sorted(g_cfg['check_tiers'].items()) if v == 'T2']
                if t2_chks:
                    unv_items.append(f'T2 signoff ({g_wid}): {", ".join(t2_chks)}（HG2 で全コーナー実測）')
    abort_conds = (
        [
            f'停滞上限: {ap_plan.get("stagnation_limit")} 回',
            f'物理到達不能閾値: {ap_plan.get("physical_impossibility_pct")}%',
            f'Oracle 連続失敗: {ap_plan.get("max_oracle_failures")} 回（PEX 乖離とともに判断目安。自動停止は保証しません）',
        ]
        if isinstance(ap_plan, dict) and ap_plan
        else []
    )
    assignments = []
    for work, task in sorted(((plan or {}).get('subagent_tasks') or {}).items()):
        paths = task.get('write_scope', []) if isinstance(task, dict) else []
        external = [p for p in paths if str(p).lower().endswith(('.gds', '.gdsii', '.gds.gz', '.oas', '.oasis', '.bin', '.zip'))]
        owner = '人間・外部ツール（バイナリ成果物）' if external else 'Builder 候補（完全な UTF-8 テキストのみ）'
        assignments.append(f'- {work}: {owner}')
    card = render_kickoff_authorization_card(
        frozen_summary=f'{intent_spec["project"]} (Epoch {intent_spec["epoch"]}, {intent_spec["process_pdk"]})',
        unverified_items=unv_items,
        abort_conditions=abort_conds,
    )
    return card + '\n'.join([
        '', '### Work の作成担当', *assignments,
        'Builder は 1 ファイル 131,072 文字、入力合計 262,144 バイトまで。範囲外は人間・外部ツールが担当します。',
        '外部作成でも凍結済み write_scope、Oracle、証拠検査を適用します。', '',
    ])


def _binding_summary(comparison):
    """The same declarations as in the two audit prompts, independent of the votes."""
    import json

    lines = ['', '## 着工条件と上流設計ハッシュの照合', '',
             '着工時に必要な依存関係が下表の bind に含まれるか確認してください。'
             '入力キーはコンパイル済みの宣言から導いた期待値です。実測済みの証跡を示すものではありません。', '']
    for key, label in [('contract', '契約の必須条件・接続・着工要件'), ('hard_specs', '面接の必須仕様'),
                       ('non_negotiable', '面接で確定した譲れない条件')]:
        value = comparison[key]
        # Keep untrusted content literal in both Markdown and the standalone renderer.
        text = json.dumps(value, ensure_ascii=False).replace('](', r']\u0028') if value is not None else '資料なし'
        lines.extend([label, '', '    ' + text, ''])
    lines.extend(['| Work | 上流 Work（bind） | 期待する設計ハッシュ入力 |', '| --- | --- | --- |'])
    for row in comparison['upstream']:
        empty = '取得不能' if row['state'] == 'unavailable' else 'なし'
        deps = ', '.join(row['declared_dependencies'] or []) or empty
        inputs = ', '.join(row['receipt_inputs'] or []) or empty
        lines.append(f"| {row['work']} | {deps} | {inputs} |")
    if not comparison['upstream']:
        lines.append('| 対象情報なし | — | — |')
    return lines


def _review_summary(ssot, record, comparison):
    """Render trusted counters separately from untrusted, fully preserved review text."""
    import json
    from collections import Counter

    from prism_core.review_references import LABELS
    items = ssot['review_dissent']
    owners = ssot.get('owner_assumptions', [])
    review = manifest_review(ssot)
    states = Counter(row['state'] for row in items)
    last = record['iterations'][ssot['selected_iteration'] - 1]
    reason = record.get('interruption', {}).get('reason', '')
    ora = '実施済み' if 'oracle_audit_review' in last else ('欠落' if ssot['oracle_audit_requested'] else '未要求')
    status = ssot['review_status']
    audit = '実施済み' if status['independent'] == 'complete' else '未完了'
    cov = ssot.get('spec_coverage') or {}
    lines = ['**審査可能・人間の判断待ち**' if ssot['freeze_allowed'] else '**承認保留**', '',
             f"- 審査対象　Epoch {ssot['epoch']} ・ {(ssot.get('commit_sha') or '未提示')[:12]}",
             f"- 検証先の登録　必須 {cov.get('bound_hard_specs', '—')} / {cov.get('hard_specs', '—')}　目標 {cov.get('bound_target_specs', '—')} / {cov.get('target_specs', '—')}",
             '- 実DUTの電気特性・規格適合はこの事前検査では未確認です。',
             '- 機械的必須条件　' + ('合格' if ssot['freeze_allowed'] else '保留'),
             f'- 独立監査　{audit}　Oracle監査　{ora}',
             f"- 採用計画　第{ssot['selected_iteration']}巡　再審議　{ssot['reconsideration']} {reason}",
             f"- 重大異議　{len(items)}件　解消 {states['resolved']}　未解決 {states['unresolved']}　"
             f"説明なしに消失 {states['disappeared']}　中断 {states['interrupted']}",
             '- 監査勧告　' + ('反対意見あり' if review['review_dissent_count'] else '賛成'),
             f"- 設計責任者が確認する前提　{len(owners)}件",
             f"- 一括裁定対象　{review['review_dissent_count'] + len(owners)}件",
             '- 状態　' + ('人間の判断待ち' if ssot['freeze_allowed'] else '承認保留'),
             f"- {'HG2への提案（未凍結）' if ssot.get('preparation_only') else 'HG2で確認する義務'}　{len(ssot['hg2_closure_items'])}件　検証先未確認・参考　{len(ssot['unconfirmed_items'])}件"]
    if owners:
        lines.append('- 前提を受け入れても、予算は増えず、必須検証も免除されません。')
    if not last['planner_blueprint']['pre_mortem']:
        lines.append('- Pre-Mortem リスク分析の提示なし')
    from .hg1_review_sheet import _cell_safe as cell
    ssot['decision_summary'] = [*lines, '']
    detail = ['### 重大異議と回答', '']
    outcomes = {'resolved': '解消済み', 'unresolved': '未解決', 'disappeared': '再掲なし・解消根拠なし',
                'interrupted': '再審議中断', 'deferred': '延期', 'rebutted': '反証', 'revised': '修正',
                'pending': '人間の判断待ち'}
    for item in items:
        reply = item.get('planner_response') or {}
        if not isinstance(reply, dict):
            reply = {'explanation': reply}
        decision = reply.get('response', '未提出')
        detail.extend([f"#### {cell(item['issue_id'])} ・ {cell(item['role'])} ・ 第{item['iteration']}巡 ・ {cell(outcomes.get(item['state'], item['state']))}",
                       f"* **対象**　{cell(item.get('scope') or '記載なし')}",
                       f"* **監査側の懸念**　{cell(item['summary'])}",
                       f"* **根拠**　{cell(item.get('evidence_ref') or '記載なし')}（{LABELS[item.get('reference_status', 'unspecified')]}）",
                       f"* **Architect の回答**　{cell(outcomes.get(decision, decision))}　{cell(reply.get('explanation', ''))}",
                       f"* **再評価**　{cell((item.get('review_reply') or {}).get('reason') or item.get('review_reason') or item.get('reason') or '理由の記載なし')}　{cell((item.get('review_reply') or {}).get('evidence_ref', ''))}",
                       f"* **解消に必要な確認**　{cell(item.get('required_bad_fixture') or '個別の解消条件は未提示')}", ''])
    if not items:
        detail.append('重大異議なし')
    detail.extend(['', '### 持ち主が判断する前提', ''])
    for item in owners:
        detail.append(f"* **{cell(item['id'])}**　{cell(item['scope'])}　{cell(item['summary'])}（{cell(outcomes.get(item['selected_state'], item['selected_state']))}）")
    if not owners:
        detail.append('該当なし')
    ssot['review_rows'] = [*detail, '']
    lines = ['## Appendix. Evidence Manifest（一次証拠と再現資料）', '',
             '正式な対象と検証器のハッシュは [HG1 manifest](./hg1_manifest.json) と [Evidence Graph](./evidence_graph.json) を参照。',
             '署名前に同じ候補・凍結計画・測定記録で `prism ralplan-check` を実行し、受容対象を再照合してください。',
             '受容対象の照合値　' + str(review.get('review_acceptance_sha256') or review['review_dissent_sha256']), '']
    if comparison:
        lines.extend(_binding_summary(comparison))
    displayed = []
    for item in items:
        status = item['reference_status'] if item['evidence_ref'] else 'unspecified'
        checks = [{**c, '照合': LABELS[c['status']]} for c in item.get('reference_checks', [])]
        displayed.append({**item, 'reference_status': status, '参照照合': LABELS[status], 'reference_checks': checks})
    for title, rows in [('設計責任者が確認する前提（全巡）', owners),
                        ('全巡の重大異議と回答（参照先の確認は指摘の妥当性を保証しません）', displayed),
                        ('検証先未確認・中断巡の提案', ssot['unconfirmed_items']),
                        ('負例の失敗確認・未確認・記録不足（参考）', ssot['negative_coverage'])]:
        lines.extend(['', '### ' + title, ''])
        for row in rows:
            lines.extend('    ' + line for line in json.dumps(row, ensure_ascii=False, indent=2).split('\n'))
            lines.append('')
        if not rows:
            lines.append('該当記録なし')
    lines.extend(['### 採用計画と全巡の監査記録', ''])
    for it in record['iterations']:
        for key in ('planner_blueprint', 'challenger_review', 'critic_review', 'oracle_audit_review', 'planner_responses'):
            if key in it:
                lines.extend([key, '', '    ' + json.dumps(it[key], ensure_ascii=False), ''])
    return '\n'.join(lines) + '\n\n'


def assemble_hg1_review(ssot, record, comparison, card, visuals):
    coverage = _coverage_diagram(ssot.get('spec_coverage') or {})
    if coverage:
        visuals['hg1_coverage.svg'] = coverage
    ssot['visual_names'] = list(visuals)
    appendix = _review_summary(ssot, record, comparison)
    body = hg1_pdr_review_md(ssot, manifest_link='./hg1_manifest.json')
    from .review_prose import review_with_appendix
    return review_with_appendix(body + '\n\n' + card.replace('## [HG1]', '### [HG1]'), appendix)


def compile_hg1_pdr_bundle(
    *,
    root: Path | str,
    intent_spec: dict[str, Any] | None = None,
    ralplan: dict[str, Any],
    output_dir: Path | None = None,
    revision: str | None = None,
    models: dict[str, str] | None = None,
    prior_guards: dict[str, Any] | None = None,
    epoch_handoff: dict[str, Any] | None = None,
    bayesian_priors: dict[str, Any] | None = None,
    extra_visuals: dict[str, str] | None = None,
    max_ambiguity_permille: int | None = None,
    min_dimension_clarity_permille: int | None = None,
    min_reserve_permille: int | None = None,
    skip_interview: bool = False,
    progress_out: Path | None = None,
    review_notes: Path | None = None,
    pre_verified_notes: dict[str, Any] | None = None,
    strict_review_notes: bool = False,
    previous_dossier: Path | None = None,
    condition_diff: Path | None = None,
) -> dict[str, Any]:
    """Compile SSOT-verified HG1 PDR Manifest, Evidence Graph, Markdown, SVGs, and standalone HTML."""
    root_path = Path(root)
    rev_str = revision or git(root_path, 'rev-parse', 'HEAD').decode().strip()
    commit = commit_sha(rev_str)
    if not isinstance(ralplan, dict) or ralplan.get('commit_sha') != commit:
        raise ValueError('ralplan commit differs from dossier target')
    files = Revision.at(root_path, commit).read_head()
    snap_sha = compute_pre_hg1_snapshot_sha256(files)

    plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
    budget = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
    contract = parse_json(files['governance/contract.json']) if 'governance/contract.json' in files else None
    fp_text = files['governance/floorplan.yaml'].decode('utf-8', errors='replace') if 'governance/floorplan.yaml' in files else ''
    if intent_spec is not None and skip_interview:
        raise ValueError('intent_spec and skip_interview=True are mutually exclusive')
    if intent_spec is None:
        if not skip_interview:
            raise ValueError('intent_spec is required unless skip_interview=True is explicitly passed')
        intent_spec = synthesize_skipped_intent(
            project_name=root_path.name or 'prism-chip',
            contract=contract,
            budget=budget,
            floorplan_text=fp_text,
            plan=plan,
        )
    waves: list[list[str]] = []
    nodes_compiled = None
    if 'governance/dag.yaml' in files:
        nodes_compiled = compile_dag(parse_dag(files['governance/dag.yaml']))
        waves = parallel_work_waves(nodes_compiled)

    eff_models = models
    if eff_models is None and 'prism.json' in files:
        prism_cfg = parse_json(files['prism.json'])
        if isinstance(prism_cfg, dict) and isinstance(prism_cfg.get('models'), dict):
            eff_models = prism_cfg['models']

    compiled_graph = None
    if nodes_compiled is not None and plan is not None:
        compiled_graph = compile_execution_graph(nodes_compiled, plan, budget, models=eff_models)

    spec_traceability = (
        parse_json(files['governance/spec_traceability.json'])
        if 'governance/spec_traceability.json' in files
        else None
    )

    prior_files = None
    if isinstance(plan, dict) and plan.get('epoch') == 2 and isinstance(plan.get('epoch_lineage'), dict):
        p_commit = plan['epoch_lineage'].get('prior_frozen_commit')
        if isinstance(p_commit, str) and len(p_commit) == 40:
            prior_frozen_files = Revision.at(root_path, p_commit).read_head()
            from .epoch_transition import resolve_prior_closure_files
            prior_files = resolve_prior_closure_files(root_path, epoch_handoff, prior_frozen_files)

    prior_dag_nodes = (
        compile_dag(parse_dag(prior_files['governance/dag.yaml']))
        if prior_files is not None and 'governance/dag.yaml' in prior_files else None
    )
    current_dag_nodes = (
        compile_dag(parse_dag(files['governance/dag.yaml']))
        if prior_files is not None and 'governance/dag.yaml' in files else None
    )
    ssot = evaluate_hg1_ssot(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        contract=contract,
        models=eff_models,
        expected_snapshot_sha256=snap_sha,
        prior_guards=prior_guards,
        epoch_handoff=epoch_handoff,
        prior_files=prior_files,
        current_files=files if prior_files is not None else None,
        prior_dag_nodes=prior_dag_nodes,
        current_dag_nodes=current_dag_nodes,
        spec_traceability=spec_traceability,
        bayesian_priors=bayesian_priors,
        compiled_graph=compiled_graph,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        min_reserve_permille=min_reserve_permille,
        interview_skipped=bool(skip_interview),
    )

    from .review_figures import safe_svg
    svg_map: dict[str, str] = {}
    for name in ('hg1_block_diagram.svg', 'hg1_power.svg', 'hg1_floorplan.svg'):
        if svg := safe_svg((extra_visuals or {}).get(name)):
            svg_map[name] = svg
    if 'hg1_budget_breakdown.svg' not in svg_map:
        bud_rows = [
            {
                'label': f'{ax}',
                'value': row['estimated_used'],
                'limit': row['total_cap'],
                'unit': row['unit'],
            }
            for ax, row in sorted((ssot.get('budget_envelope') or {}).items())
        ]
        if bud_rows:
            svg_map['hg1_budget_breakdown.svg'] = render_budget_breakdown_svg(
                bud_rows,
                title='面積・電流の配分見込み（判定基準は軸別表を参照）',
            )
    work_nodes = list(((plan or {}).get('dag') or {}).get('work_nodes') or [])
    integ_nodes = list(((plan or {}).get('dag') or {}).get('integration_nodes') or [])
    if 'hg1_dag_topology.svg' not in svg_map and (waves or work_nodes):
        svg_map['hg1_dag_topology.svg'] = render_dag_topology_svg(
            work_nodes,
            integration_label=integ_nodes[0] if integ_nodes else 'Top Integration',
            work_waves=waves or None,
            title='ブロック別並列設計フローと独立レビュー配置',
        )
    last_iter = ralplan['iterations'][ssot['selected_iteration'] - 1]
    spec_cov = ssot.get('spec_coverage') or {}
    hg2_closure_items = ssot['hg2_closure_items']
    from prism_core.review_plots import plot_fields
    ssot.update(plot_fields(plan or {}))
    manifest = {
        **plot_fields(plan or {}),
        **({'design_contract_sha256': digest(plan['design_contract']), 'design_contract': plan['design_contract'],
            'g1_measurement': last_iter['walking_skeleton_evidence']['g1_measurement'],
            } if plan and 'design_contract' in plan else {}),
        **manifest_review(ssot),
        'schema': HG1_MANIFEST_SCHEMA,
        'project': intent_spec['project'],
        'epoch': intent_spec['epoch'],
        'process_pdk': intent_spec['process_pdk'],
        'commit_sha': commit,
        'snapshot_sha256': snap_sha,
        'intent_sha256': ssot['intent_sha256'],
        'ralplan_sha256': ssot['ralplan_sha256'],
        'feasibility_report_sha256': last_iter['feasibility_evidence']['report_sha256'],
        'oracle_tree_sha256': last_iter['walking_skeleton_evidence']['oracle_tree_sha256'],
        'plan_sha256': last_iter['walking_skeleton_evidence']['plan_sha256'],
        'compiled_graph_sha256': compiled_graph['compiled_graph_sha256'] if compiled_graph else '',
        'critical_path_works': compiled_graph['critical_path_works'] if compiled_graph else [],
        'evidence_graph_sha256': ssot['cognitive_view']['graph_sha256'],
        'interview_policy_sha256': ssot.get('interview_policy_sha256') or '',
        'interview_policy': ssot.get('interview_policy') or {},
        'spec_coverage_sha256': spec_cov.get('coverage_sha256') or '',
        'spec_coverage': {
            'hard_specs': int(spec_cov.get('hard_specs') or 0),
            'bound_hard_specs': int(spec_cov.get('bound_hard_specs') or 0),
            'unbound_hard_spec_ids': list(spec_cov.get('unbound_hard_spec_ids') or []),
            'all_hard_bound': bool(spec_cov.get('all_hard_bound', True)),
        },
        'overall_status': ssot['overall_status'],
        'freeze_allowed': ssot['freeze_allowed'],
        'min_raw_reserve_permille': ssot['min_raw_reserve_permille'],
        'min_axis_reserve_permille': ssot['min_axis_reserve_permille'],
        'min_reserve_permille': ssot['required_min_reserve_permille'],
        'reserve_policy_customized': bool(ssot['reserve_policy'].get('customized')),
        'reserve_policy': ssot['reserve_policy'],
        'axis_reserves': ssot['axis_reserves'],
        'reviewer_model': last_iter['critic_review']['model'],
        'reviewer_verdict': last_iter['critic_review']['verdict'],
        'ralplan_iterations': len(ralplan['iterations']),
        'interview_skipped': bool(ssot.get('interview_skipped')),
        'interview_scored_by': ssot.get('interview_scored_by') or {'role': 'unspecified', 'agent': 'unspecified', 'independent': False},
        **({'hg2_closure_items': hg2_closure_items} if hg2_closure_items else {}),
        **({'epoch_comparison': ssot['epoch_comparison']} if ssot.get('epoch_comparison') is not None else {}),
        **({'epoch_lineage_result': ssot['epoch_lineage_result']} if ssot.get('epoch_lineage_result') is not None else {}),
        'approval_authority': 'external_hg1_hardware_or_trustful_ledger',
        'can_promote': False,
        'can_approve_from_file': False,
    }
    canonical(manifest)
    verified_notes = None
    if pre_verified_notes is not None:
        from .review_links import verify_review_notes_cli
        verified_notes = verify_review_notes_cli(pre_verified_notes, manifest)
    elif strict_review_notes and review_notes is not None:
        from .review_links import verify_review_notes_cli
        verified_notes = verify_review_notes_cli(Path(review_notes), manifest)

    kickoff_card_md = _build_kickoff_card(intent_spec, plan, last_iter, hg2_closure_items)
    comparison = kickoff_comparison(plan, compiled_graph, contract, intent_spec)
    from .interview_display import confirmation_rows
    ssot['interview_confirmation'] = confirmation_rows(intent_spec, plan)
    ssot['owner_exclusions'] = intent_spec.get('exclusions') or []
    ssot['commit_sha'] = commit
    if ralplan.get('interruption'):
        ssot['interruption'] = {'iteration': ralplan['interruption']['iteration']}
    ssot['adr'] = last_iter['planner_blueprint'].get('adr') or {}
    ssot['test_gates'] = dict((plan or {}).get('atomic_gates', {}))
    if integration := (plan or {}).get('integration_gate'):
        ssot['test_gates'][integration['node']] = integration
    from .review_decision import preparation_view
    draft = preparation_view(ssot, manifest)
    review_md = assemble_hg1_review(draft, ralplan, comparison, kickoff_card_md, svg_map)
    ssot['visual_names'] = draft['visual_names']
    from .review_layout import compose
    review_md = compose(ssot, manifest, review_md, svg_map,
                        review_notes=None if verified_notes is not None else review_notes,
                        verified_review_notes=verified_notes,
                        previous_dossier=previous_dossier, condition_diff=condition_diff)
    ssot['visuals'] = svg_map
    review_html = compile_review_html(
        f'[HG1] Architecture & Spec Freeze Review · {intent_spec["project"]}',
        review_md,
        svg_map,
        manifest,
        ssot=ssot,
    )

    if output_dir is not None:
        out_path = Path(output_dir)
        require_external(root_path, out_path)
        publish(
            out_path,
            {
                'hg1_manifest.json': canonical(manifest),
                'evidence_graph.json': canonical(ssot['evidence_graph']),
                'HG1_REVIEW.md': review_md.encode('utf-8'),
                'hg1_review.html': review_html.encode('utf-8'),
            },
        )
        vis_files = {k: v.encode('utf-8') for k, v in sorted(svg_map.items()) if v}
        if vis_files:
            publish(out_path / 'visuals', vis_files)

    eff_progress = progress_out if progress_out is not None else resolve_default_progress_path(root_path)
    if eff_progress is not None:
        emit_hg1_dossier_progress(
            eff_progress,
            chip_root=root_path,
            manifest=manifest,
            ssot=ssot,
            review_md=review_md,
            work_nodes=work_nodes,
            work_waves=waves,
            critical_path_works=compiled_graph['critical_path_works'] if compiled_graph else [],
            budget_doc=budget,
            integration_label=f'{integ_nodes[0]} · 統合' if integ_nodes else 'I_top · 統合',
        )

    return {
        'manifest': manifest,
        'manifest_sha256': digest(manifest),
        'ssot': ssot,
        'review_md': review_md,
        'review_html': review_html,
        'visuals': svg_map,
    }
