"""Render verified facts separately from untrusted model text. No HTML, links or approvals from AI."""
from html import escape
import re

from prism_core.analysis import vendor
from prism_core.assurance import independent_reviewer
from prism_core.canonical import digest
from prism_core.review import HG1

MANIFEST_SCHEMA = 'prism.hg1-manifest/v1'


def _quote(value):
    return re.sub(r'([\\`*_{}\[\]()#!|~])', r'\\\1', escape(value))


def work_brief(context, report, lanes):
    """Only machine-owned values and validated enums may leave the local audit archive."""
    best = report['winner']
    key = best['topology_class']
    job = lanes[key]['attempts'][-1]['full']
    node = context['build']['node']
    limits = job['build']['contracts'][f'C_budget.{node}']
    rows = [f'# {node} · Mock / Atomic Gate（外部 CI 未確認）', '', '## 1. 機械検証・制約サマリ',
            '- tt / ss / ff、両ビュー一致、合成 DRC・PEX、単体予算: Pass',
            '- 最小余裕順: ' + ', '.join(f'{r["constraint"]} {r["margin"]:+d}' for r in best['margins']),
            '- 使用量 / 上限: ' + ', '.join(f'{m} {v}/{limits[m]}' for m, v in sorted(best['budget'].items())),
            '', '## 2. 設計判断と却下案', f'- 推薦: {key}（パレート集合、最悪相対余裕 {best["min_margin_ppm"]} ppm）']
    for name, lane in sorted(lanes.items()):
        if name != key:
            reason = '相対余裕・コストの順位で次点以下' if lane['status'] == 'passed' else lane['status']
            rows.append(f'- {name}: {reason}')
    audit = report['audit']
    rows.extend(['', '## 3. リスクと申し送り',
                 f'- 全体収支: {job["budget_audit"]["check"]}。未測定レーンは見積。実 PEX・実チップ検証なし。',
                 '- 仮定・妥協点と下流への申し送りはローカルの選抜レーンを参照。',
                 '', '## 4. 独立監査（参考）',
                 f'- {audit["verdict"]} / 5 軸、反証 {len(audit["falsification_scenarios"])} 件、'
                 f'未検証の死角 {len(audit["unverified_blind_spots"])} 件。監査本文はローカル限定。',
                 '', '## 5. Human Review Guide',
                 '- DUT だけの差分、ss の到達電圧・寄生と ff の電流・電力、最新テストマージの外部 CI を確認。',
                 f'- 選抜 SHA-256: `{report["selection_sha256"]}`',
                 f'- 合成 trace SHA-256: `{job["measurement"]["raw_sha256"]}`',
                 '- この資料は承認・昇格・マージの許可ではありません。', ''])
    return '\n'.join(rows)


def decision_brief(report, *, plan=None, models=None):
    facts = report['facts']
    phase0 = facts['gate_type'] == HG1
    audit, story = report.get('audit'), report.get('narrative')
    if facts['domain'] == 'undine':
        result = _dac_brief(report) if facts.get('recipe') == 'dac4-tran/v1' else _sensor_brief(report)
        if phase0:
            result['manifest'] = hg1_manifest(report, plan=plan, models=models)
            result['dossier'] = hg1_dossier(report, plan=plan, models=models, manifest=result['manifest'])
        return result
    label = 'HG1 · WalkingSkeleton' if phase0 else 'HG2 · Tapeout'
    budget = facts['budget']
    limits = facts['limits']
    used = ', '.join(f'{m} {budget["forecast"][m]["used_ceil"]}/{limits[m]} (残 {budget["forecast"][m]["remaining_floor"]})'
                     for m in sorted(limits))
    nearest = ', '.join(f'{r["constraint"]}: {r["margin"]:+d}' for r in facts['margins'])
    blockers = ', '.join(facts['blockers']) or 'なし（ローカル条件のみ）'
    risk = facts['blockers'][0] if facts['blockers'] else _quote(audit['unverified_blind_spots'][0]) if audit else '未監査'
    waveforms = ', '.join(sorted(report['visuals'])) or '合成波形なし'
    card = {'prompt': f'{label} / Mock · {report["status"]} · 承認不可',
            'context': f'{used}\nリスク: {risk}\n参照: review_manifest.md / {waveforms}'}
    if len(card['prompt'].encode()) > 1024 or len(card['context'].encode()) > 4096:
        raise ValueError('triage card too large')
    lines = [f'# {label} — Mock / 判断権限なし', '', '## 1. 機械検証・制約サマリ',
             f'- Epoch {facts["epoch"]} / `{facts["commit_sha"]}`',
             f'- 制約に近い順: {nearest or "L3 測定なし"}', f'- 停止条件: {blockers}',
             f'- 配分上限に対する使用量: {used}',
             '- 以下は合成値。実 PEX・認証済み外部 CI・人間承認は未取得。']
    if phase0:
        trace = facts['l1_trace']
        lines.append(f'- L1 tt: frontend {trace["frontend_mv"]} → enable {trace["enable"]} → out {trace["output_mv"]} mV')
        lines.append(f'- 外形 (µm): {facts["floorplan"]["die_um"]} / 継承候補: {facts["environment"]["carry_over_candidates"]}')
        if facts['epoch'] > 1:
            env = facts['environment']
            lines.append(f'- 有効な Delta: {len(env["active_deltas"])} 件')
            for key, ratios in sorted(env['applied_calibration'].items()):
                values = [f'{metric} {r["numerator"]}/{r["denominator"]}' if r else f'{metric} 算出不可'
                          for metric, r in sorted(ratios.items())]
                lines.append(f'- {key} L3 較正係数: ' + ', '.join(values))
        for key, values in sorted(facts['allocations'].items()):
            lines.append(f'- {key} 配分: ' + ', '.join(f'{m}={v}' for m, v in sorted(values.items())))
    else:
        lines.append('- L1 見積 → 全コーナー実効値（未測定は見積）: ' + ', '.join(
            f'{m} {facts["initial_forecast"][m]["used_ceil"]} → {budget["forecast"][m]["used_ceil"]}' for m in sorted(limits)))
        delta = facts['ratchet']['mock_delta']
        lines.append('- Ratchet: 正式 Champion なし。前世代 Mock 比: ' + (facts['ratchet']['mock_relation'] or '比較対象なし'))
        if delta:
            lines.extend(['', '| 指標 | 前世代 | 今回 | 増減（小さいほど良い） |', '|---|---:|---:|---:|'])
            for metric, change in sorted(delta.items()):
                now = budget['forecast'][metric]['used_ceil']
                lines.append(f'| {metric} | {now-change} | {now} | {change:+d} |')
    _analysis(lines, facts, story, audit, report)
    lines.extend(['', '## 5. Human Review Guide',
                  f'- 合成波形（保存名）: {waveforms}。HTML と MachineFacts.json の trace SHA-256 を照合する。',
                  '- tt の enable 立上りと最終出力を見る。' if phase0 else '- ss の到達電圧・PEX と ff の電流・電力を確認する。',
                  '- Mock に Undine 回路図・実波形はない。実環境では同一 raw と固定 TB を別途確認する。',
                  '- 差し戻し形式: [Reject理由] [追加制約] [方針ヒント]',
                  f'- MachineFacts SHA-256: `{report["facts_sha256"]}`', ''])
    result = {'card': card, 'markdown': '\n'.join(lines)}
    if phase0:
        result['manifest'] = hg1_manifest(report, plan=plan, models=models)
        result['dossier'] = hg1_dossier(report, plan=plan, models=models, manifest=result['manifest'])
    return result


def _analysis(lines, facts, story, audit, report):
    lines.extend(['', '## 2. 設計判断と却下案（Architect）',
                  '- 根拠: ' + (_quote(story['decision']) if story else '未実施'),
                  '- 却下案: ' + (_quote(story['rejected_alternative']) if story else '未実施'),
                  '', '## 3. 前提・リスク・申し送り',
                  '- AI: ' + (_quote(story['handoff_risk']) if story else '未実施'),
                  '- Watchlist: ' + ', '.join(f'{x["id"]}={x["status"]}' for x in facts['watchlist']),
                  '- Waiver: 承認済み免除なし'])
    if report.get('knowledge'):
        deltas = report['knowledge']['packet']['deltas']
        lines.append(f'- EDV: {len(deltas)} 件の Mock 候補、Veto {len(report["vetoed"])} 件')
        lines.extend(f'  - {d["op"]} {d["scope"]}: {_quote(d["action"])}' for d in deltas)
    lines.extend(['', '## 4. Independent Reviewer 監査（AI・参考）'])
    if audit:
        lines.append('- ' + audit['verdict'])
        lines.extend(f'- {k}: {_quote(v)}' for k, v in sorted(audit['axes'].items()))
        lines.extend('- 反証: ' + _quote(v) for v in audit['falsification_scenarios'])
        lines.extend('- 死角: ' + _quote(v) for v in audit['unverified_blind_spots'])
        lines.append('- アサーション候補: ' + _quote(audit['assertion_candidate']))
    else:
        lines.append('未実施')


def _dac_brief(report):
    f = report['facts']
    codes = [r['out_uv'] for r in f['samples'][1:32:2]]
    alloc = f['budget']['allocations']['W_dac']
    release = f.get('release')
    shuttle = release['target']['shuttle'] if release else '26e は終了'
    card = {'prompt': f'HG1 / SKY130A DAC · L1 {report["status"]} · 承認不可',
            'context': f'最小段差 {f["min_step_uv"]} µV、最大誤差 {f["max_error_uv"]} µV。{shuttle}。WalkingSkeleton.html'}
    lines = ['# HG1 · Stage 0 / SKY130A 4 bit DAC（未承認）', '', '## 1. 機械検証・制約サマリ',
             f'- Epoch 1 / `{f["commit_sha"]}` · {report["status"]} · 停止条件: {f["blockers"]}',
             '- TT、27 °C、1.8 V。理想入力 → CMOS 2段 → R–2R → 経路近似 → 1 MΩ ∥ 50 pF。',
             f'- コード 0〜15 の 48 µs 値（µV）: {codes}',
             f'- 最小段差 {f["min_step_uv"]} µV、7→8（40/48 µs）{f["carry_7_to_8_uv"]} µV。',
             f'- 最大絶対誤差 {f["max_error_uv"]} µV、2 時点の最大差 {f["max_drift_uv"]} µV。',
             f'- 静止電流最大 {f["max_static_na"]} nA、電源ピーク {f["supply_abs_peak_na"]} nA、'
             f'経路ピーク {f["path_abs_peak_na"]} nA（raw 観測点）。',
             '- 余裕: ' + ', '.join(f'{k} {v:+d}' for k, v in sorted(f['margins'].items())),
             f'- W_dac 初期配分 {alloc["area_um2"]:,} µm² / 静止 {alloc["static_na"]:,} nA。'
             '面積は未測定。外部 CI・Freeze・Work 解放なし。']
    if release:
        target = release['target']
        project = target['submission']
        lines.extend(['', '### HG1 で固定する製造条件',
                      f'- {shuttle} · 受付期間（Unix 秒） {target["opens_at"]} 〜 {target["deadline"]}',
                      f'- チップ `{release["repo"]}`（{release["repo_id"]}）→ 提出先 `{project["repo"]}`（{project["repo_id"]}）',
                      f'- LICENSE `{release["license_sha256"]}` · タイル試験 `{release["tile_benches_sha256"]}`',
                      f'- 提出ワークフロー `{project["caller_sha256"]}`'])
        lines.extend(f'- {key} `{target[key]}`' for key in ('template_sha', 'action_sha', 'tools_sha', 'pdk_sha',
                                                         'terms_sha256', 'slot_sha256'))
        for key, rule in sorted(release['risk_limits'].items()):
            lines.append(f'- {key} · {rule["metric"]} ≤ {rule["maximum"]} {rule["unit"]}（試験 {len(rule["benches"])} 件）')
    _analysis(lines, f, report.get('narrative'), report.get('audit'), report)
    lines.extend(['', '## 5. Human Review Guide',
                  '- tb_dac4.sch と WalkingSkeleton.html（1 µs 間隔表示）を参照。グリッチ調査には raw を使う。',
                  '- 15→0→15、負荷、物理端子、PVT と PEX を確認。'
                  + ('提出には別途 HG2 が必要。' if release else '26e はテープアウト済みで新規提出不可。'),
                  f'- Raw SHA-256: `{f["raw_sha256"]}`', f'- MachineFacts SHA-256: `{report["facts_sha256"]}`', ''])
    return {'card': card, 'markdown': '\n'.join(lines)}


def _sensor_brief(report):
    facts = report['facts']
    area = facts['gate1_area_margin_estimate_um2']
    cold = facts['cold_margin_uv']
    status = report['status']
    card = {'prompt': f'HG1 / SG13G2 · L1 {status} · 承認不可',
            'context': f'デジタル面積余裕（推定）{area:+d} µm²、低温余裕 {cold:+d} µV。仮配置未実施。WalkingSkeleton.html'}
    lines = ['# HG1 · SG13G2 温度センサー / Phase 0（未承認）', '', '## 1. 機械検証・制約サマリ',
             f'- 70% 利用率換算の面積余裕 {area:+d} µm²（L1 部分 RTL のみ、配置結果ではない）。',
             f'- −40 °C / 1.08 V の VBE 余裕 {cold:+d} µV。理想バイアス 0.5/4 µA、hbt_typ のみ。',
             f'- I²C 読出し Q0.16（−40/27/125 °C）: {facts["rtl"]["read_q16"]}。有効分解能は未検証。',
             f'- {status} / {facts["blockers"]}。Stage 1 Gate 1 未完、外部 CI・Freeze・Work 解放なし。',
             f'- Epoch 1 / `{facts["commit_sha"]}`']
    for key, values in facts['budget']['allocations'].items():
        lines.append(f'- {key} 初期配分: {values["area_um2"]} µm²、{values["idd_ua"]} µA（実測ではない）。')
    _analysis(lines, facts, report.get('narrative'), report.get('audit'), report)
    lines.extend(['', '## 5. Human Review Guide',
                  '- tb_sensor_dc.sch と WalkingSkeleton.html の ph/nh、pl/nl を比較。UI 再実行は scratch のみ。',
                  '- 実電流源、温度端のモデル有効域、全レジスタと配置の面積、シャトル規約を再確認。',
                  f'- Raw SHA-256: `{facts["raw_sha256"]}`', f'- MachineFacts SHA-256: `{report["facts_sha256"]}`', ''])
    return {'card': card, 'markdown': '\n'.join(lines)}


def _cross_vendor_ok(models):
    if not isinstance(models, dict):
        return False
    try:
        independent_reviewer(models)
    except ValueError:
        return False
    return True


def _budget_units(cents):
    """Currency-neutral budget unit display (no hardcoded '$' or implied monetary billing)."""
    if cents <= 0:
        return '計算資源枠管理（追加枠 0）'
    return f'{cents // 100}.{cents % 100:02d} units'


def hg1_manifest(report, *, plan=None, models=None):
    """Canonical JSON HG1 submission manifest. Never stores approval state or authority."""
    facts = report['facts']
    epoch = facts['epoch']
    blockers = list(facts.get('blockers', []))
    plan_sha = facts.get('plan_sha256') or (digest(plan) if isinstance(plan, dict) else None)
    frozen_artifacts = {'facts_sha256': report['facts_sha256']}
    if plan_sha:
        frozen_artifacts['plan_sha256'] = plan_sha
    for key in ('raw_sha256', 'contract_sha256', 'env_sha256'):
        if facts.get(key):
            frozen_artifacts[key] = facts[key]
    oracles = []
    if isinstance(plan, dict):
        for work_id, gate in sorted(plan.get('atomic_gates', {}).items()):
            oracles.append({'work': work_id, 'recipe': gate['recipe'], 'testbench': gate['testbench'],
                            'corners': list(gate['corners']), 'required_checks': list(gate['required_checks']),
                            'budget_axes': list(gate['budget_axes'])})
    cross_vendor = _cross_vendor_ok(models)
    walking_ok = not any(b for b in blockers if b != 'no_authenticated_external_ci')
    prechecks = {
        'manifest_integrity': bool(frozen_artifacts.get('facts_sha256') and plan_sha),
        'development_plan_bound': bool(plan_sha),
        'walking_skeleton_pass': walking_ok,
        'cross_vendor_review_enforced': cross_vendor,
        'oracle_write_protection_enforced': isinstance(plan, dict) and all(
            not any(p.startswith(('governance/', 'workspace/testbenches/')) for p in t['write_scope'])
            for t in plan.get('subagent_tasks', {}).values()),
        'compute_budget_defined': isinstance(plan, dict) and 'compute_budget' in plan and 'abort_policy' in plan,
    }
    return {
        'schema': MANIFEST_SCHEMA,
        'gate': 'HG1',
        'epoch': epoch,
        'submission_type': 'INITIAL' if epoch == 1 else 'ECO_REAPPROVAL',
        'domain': facts['domain'],
        'recipe': facts.get('recipe', 'mock-l1/v1'),
        'commit_sha': facts['commit_sha'],
        'status': report['status'],
        'blockers': blockers,
        'approval_authority': 'external_personal_ledger',
        'frozen_artifacts': frozen_artifacts,
        'dag': plan['dag'] if isinstance(plan, dict) and 'dag' in plan else None,
        'oracles': oracles,
        'compute_budget': plan.get('compute_budget') if isinstance(plan, dict) else None,
        'abort_policy': plan.get('abort_policy') if isinstance(plan, dict) else None,
        'required_prechecks': prechecks,
    }


def _check_box(passed):
    return '[x]' if passed else '[ ]'


def hg1_dossier(report, *, plan=None, models=None, manifest=None):
    """Deterministic Section 0-8 HG1 Dossier rendered from MachineFacts + DevelopmentPlan + escaped AI narrative."""
    facts = report['facts']
    data = manifest or hg1_manifest(report, plan=plan, models=models)
    manifest_sha = digest(data)
    story, audit = report.get('narrative'), report.get('audit')
    epoch = data['epoch']
    lines = [
        f'# HG1 Submission Dossier: {data["recipe"]} ({data["domain"]})', '',
        '## 0. Gate Metadata & ECO Lineage',
        '| Field | Value |', '|---|---|',
        '| **Gate ID** | `HG1` (Atomic Gate / External-Ledger Sign-Off) |',
        f'| **Target Epoch** | `epoch_{epoch:03d}` |',
        f'| **Submission Type** | `{data["submission_type"]}` |',
        f'| **Commit SHA** | `{data["commit_sha"]}` |',
        f'| **Domain / Recipe** | `{data["domain"]}` / `{data["recipe"]}` |',
        f'| **Manifest SHA-256** | `{manifest_sha}` |',
        f'| **Plan SHA-256** | `{data["frozen_artifacts"].get("plan_sha256", "N/A")}` |',
        f'| **MachineFacts SHA-256** | `{report["facts_sha256"]}` |',
    ]
    if epoch > 1:
        env = facts.get('environment') or {}
        lines.extend([
            '', '> **[ECO Re-Approval Diff Only]**',
            f'> * **有効な Delta 件数**: {len(env.get("active_deltas", []))} 件',
            f'> * **継承候補（Carry-over）**: {env.get("carry_over_candidates", [])}',
        ])
        for key, ratios in sorted((env.get('applied_calibration') or {}).items()):
            vals = ', '.join(f'{m}={r["numerator"]}/{r["denominator"]}' if r else f'{m}=N/A'
                             for m, r in sorted(ratios.items()))
            lines.append(f'> * **{key} L3 較正係数**: {vals}')

    lines.extend([
        '', '## 1. Executive Decision Summary（着工判断の要点）',
        f'* **Architect 根拠（AI・参考）**: {_quote(story["decision"]) if story else "未実施"}',
        f'* **却下案（AI・参考）**: {_quote(story["rejected_alternative"]) if story else "未実施"}',
        '* **凍結（What / Boundary）**: Contract、検証オラクル、DAG、Atomic Gate、物理・計算資源予算、権限境界',
        '* **委任（How / Implementation）**: 各 Work の `write_scope` 内に限定した回路・RTL・レイアウト実装',
    ])

    lines.extend(['', '## 2. Frozen Baseline: Contract & Verification Oracle'])
    if facts.get('floorplan') and 'die_um' in facts['floorplan']:
        lines.append(f'- **Die / Tile 外形 (µm)**: `{facts["floorplan"]["die_um"]}`')
    elif facts.get('floorplan') and 'tile_um' in facts['floorplan']:
        lines.append(f'- **Tile 外形 (µm)**: `{facts["floorplan"]["tile_um"]}`')
    margins = facts.get('margins')
    if isinstance(margins, dict):
        lines.append('- **制約余裕**: ' + ', '.join(f'`{k}` {v:+d}' for k, v in sorted(margins.items())))
    elif isinstance(margins, list):
        lines.append('- **制約余裕**: ' + (', '.join(f'`{r["constraint"]}` {r["margin"]:+d}' for r in margins) or 'L3 測定なし'))
    lines.append(f'- **停止条件（Blockers）**: `{data["blockers"]}`')
    lines.extend([
        '', '| Work | Recipe | Testbench / Oracle | Corners | Required Checks |',
        '|---|---|---|---|---|',
    ])
    for row in data['oracles']:
        lines.append(f'| `{row["work"]}` | `{row["recipe"]}` | `{row["testbench"]}` | '
                     f'`{", ".join(row["corners"])}` | `{", ".join(row["required_checks"])}` |')
    if not data['oracles']:
        lines.append('| — | — | 未提出（`governance/plan.json` なし） | — | — |')

    lines.extend(['', '## 3. Chip-Specific DAG & Agent Allocation'])
    if data['dag']:
        lines.append(f'- **Work ノード**: `{data["dag"]["work_nodes"]}`')
        lines.append(f'- **Integration ノード**: `{data["dag"]["integration_nodes"]}`')
    lines.extend([
        '', '| Work | Write Scope | Max Attempts | Escalation | Builder / Reviewer (Cross-Vendor) |',
        '|---|---|---:|---|---|',
    ])
    if isinstance(plan, dict) and 'subagent_tasks' in plan:
        cv = 'OK' if data['required_prechecks']['cross_vendor_review_enforced'] else 'UNVERIFIED'
        if isinstance(models, dict) and 'prism-builder' in models and 'prism-reviewer' in models:
            role_note = f'builder={vendor(models["prism-builder"])} / reviewer={vendor(models["prism-reviewer"])} ({cv})'
        else:
            role_note = f'models 未添付 ({cv})'
        for work_id, task in sorted(plan['subagent_tasks'].items()):
            lines.append(f'| `{work_id}` | `{", ".join(task["write_scope"])}` | {task["max_attempts"]} | '
                         f'`{task["escalation"]}` | {role_note} |')
    else:
        lines.append('| — | — | — | — | — |')

    lines.extend(['', '## 4. Walking Skeleton Proof（L1 貫通証拠）'])
    if data['recipe'] == 'dac4-tran/v1':
        lines.append(f'- **SKY130A 4-bit DAC (TT, 27°C, 1.8V)**: 最小段差 `{facts["min_step_uv"]} µV` / '
                     f'最大誤差 `{facts["max_error_uv"]} µV` / 静止電流最大 `{facts["max_static_na"]} nA`')
    elif data['recipe'] == 'sensor-dc/v1':
        lines.append(f'- **IHP SG13G2 温度センサー L1**: 低温余裕 `{facts["cold_margin_uv"]:+d} µV` / '
                     f'デジタル面積余裕（推定）`{facts["gate1_area_margin_estimate_um2"]:+d} µm²` / '
                     f'I²C Q0.16 `{facts["rtl"]["read_q16"]}`')
    elif 'l1_trace' in facts:
        trace = facts['l1_trace']
        lines.append(f'- **Mock L1**: frontend `{trace["frontend_mv"]}` → enable `{trace["enable"]}` → '
                     f'out `{trace["output_mv"]} mV`')
    lines.append(f'- **Raw SHA-256**: `{data["frozen_artifacts"].get("raw_sha256", "N/A")}` · 波形: `WalkingSkeleton.html`')

    lines.extend(['', '## 5. Feasibility Evidence（物理予算・成立性根拠）'])
    allocs = (facts.get('budget') or {}).get('allocations') or facts.get('allocations') or {}
    for key, values in sorted(allocs.items()):
        summary = ', '.join(f'{m}={v}' for m, v in sorted(values.items()))
        lines.append(f'- **`{key}` 初期配分**: {summary}')
    if not allocs:
        lines.append('- 配分データなし')

    lines.extend(['', '## 6. Budget, Compute & Abort Policy（計算資源上限と撤退条件）'])
    cb, ap = data['compute_budget'], data['abort_policy']
    if cb and ap:
        lines.extend([
            f'- **全体ハードキャップ**: `{cb["max_tokens"]:,} tokens` / `{cb["max_cpu_minutes"]} CPU-min` / '
            f'`{_budget_units(cb["hard_cap_usd_cents"])}`（予備枠 `{cb["reserve_pct"]}%`・非課金管理）',
        f'- **探索予算**: `{cb["warn_pct"]}%` 到達で警告、`{cb["stop_pct"]}%` 超過で停止。試行回数は絶対上限、Pre-HG1 CPU は到達で停止。',
        f'- **停滞検知**: 同一 Work の失敗パターン反復などを `{ap["stagnation_limit"]}` 回で停止',
        f'- **人間の撤退判断の目安**: PEX 乖離 `{ap["physical_impossibility_pct"]}%`、Oracle 連続失敗 `{ap["max_oracle_failures"]}` 回。自動停止は保証しません。',
        '- モデル利用トークン・実課金は未計測の場合があります。未計測の消費量は不明です。',
        ])
    else:
        lines.append('- 未定義（`governance/plan.json` の `compute_budget` / `abort_policy` が必要）')

    lines.extend(['', '## 7. Known Risks & Explicit Exclusions'])
    watch = ', '.join(f'{x["id"]}={x["status"]}' for x in facts.get('watchlist', [])) or 'なし'
    lines.append(f'- **Watchlist**: {watch}')
    lines.append(f'- **申し送りリスク（AI・参考）**: {_quote(story["handoff_risk"]) if story else "未実施"}')
    if audit:
        lines.append(f'- **Independent Reviewer 監査（AI・参考）**: `{audit["verdict"]}` '
                     f'(反証 {len(audit["falsification_scenarios"])} 件 / 死角 {len(audit["unverified_blind_spots"])} 件)')
        for item in audit['unverified_blind_spots']:
            lines.append(f'  - 死角: {_quote(item)}')
    else:
        lines.append('- **Independent Reviewer 監査**: 未実施')

    pc = data['required_prechecks']
    lines.extend([
        '', '## 8. Atomic Gate Pre-Check & External-Ledger Sign-Off',
        '### 8.1 機械検証プリチェック（CI/PRISM 自動算出）',
        f'- {_check_box(pc["manifest_integrity"])} **Manifest Integrity**: MachineFacts・DevelopmentPlan の SHA-256 が確定済み',
        f'- {_check_box(pc["development_plan_bound"])} **Development Plan Bound**: `governance/plan.json` が DAG/権限/予算と整合',
        f'- {_check_box(pc["walking_skeleton_pass"])} **Walking Skeleton**: L1 最小回路検証に設計ブロッカーなし',
        f'- {_check_box(pc["cross_vendor_review_enforced"])} **Cross-Vendor Reviewer**: Builder と異ベンダーの Reviewer を強制',
        f'- {_check_box(pc["oracle_write_protection_enforced"])} **Oracle Write Protection**: Builder の `write_scope` が `governance/`・TB を除外',
        f'- {_check_box(pc["compute_budget_defined"])} **Compute & Abort Policy**: ハードキャップと自動停止条件を数値固定',
        '', '### 8.2 Human Sign-Off（チップ外台帳による署名のみ有効）',
        '- **条件付き承認は禁止**: 修正が必要な場合は `Reject` し、変更を反映した新しいコミットで再提出する。',
        '- **承認の正本はチップ外台帳**: 本ファイルへの追記やチェック変更は一切の承認効力を持たない。',
        '- **実行コマンド**: `prism hg1-trustful --decision Approve --confirm-subject <subject_sha256>` '
        'または `prism hg1-yubikey`（Strict モード）。',
        '',
    ])
    return '\n'.join(lines)


def hg2_reviewer_audit(manifest, audit, *, ssot=None):
    """Deterministic Layer-1 REVIEWER_AUDIT.md rendered from validated manifest + escaped audit text."""
    l1 = manifest['layer1_reviewer']
    ci_status = manifest['escalation_state']
    ic = audit['integrity_checks']
    lines = [
        '# HG2 Layer-1 Reviewer Audit Report', '',
        ssot['headline_reason'] if ssot else ci_status, '',
        '## 0. Audit Metadata',
        '| Field | Value |', '|---|---|',
        f'| **Target Candidate** | `epoch_{manifest["parent_hg1"]["epoch"]:03d} / {manifest["candidate_id"]}` '
        f'(`{manifest["worktree_ref"]}`) |',
        f'| **Reviewer Model** | `{l1["model_id"]}` (Excluded Builder Vendors: `{l1["builder_vendors_excluded"]}`) |',
        f'| **Gate Status** | `{ci_status}` |',
        f'| **Reviewer Verdict** | `{l1["verdict"]}` (P0: {l1["p0_count"]} / P1: {l1["p1_count"]}) |',
        f'| **Audit Digest (SHA-256)** | `{l1["audit_sha256"]}` |',
        '', '## 1. Anti-Reward-Hacking & Integrity Audit',
        f'- {_check_box(ic["hg1_oracle_intact"])} **HG1 Oracle / Contract 無改ざん確認**',
        f'- {_check_box(ic["test_conditions_valid"])} **テスト条件の適正性**',
        f'- {_check_box(ic["physical_sanity_ok"])} **物理的妥当性（Sanity Check）**',
        f'- {_check_box(ic["no_margin_cliff"])} **コーナー崖（Cliff）の有無**',
        '', '## 2. Node-by-Node Technical Findings（P0〜P3）',
        '| Finding ID | Severity | Node | Category | Evidence Ref | Summary | Waiver |',
        '|---|---|---|---|---|---|---|',
    ]
    for row in audit['findings']:
        wid = f'`{row["waiver_id"]}`' if row['waiver_id'] else '—'
        lines.append(f'| `{row["id"]}` | `{row["severity"]}` | `{row["node"]}` | `{row["category"]}` | '
                     f'`{row["evidence_ref"]}` | {_quote(row["summary"])} | {wid} |')
    if not audit['findings']:
        lines.append('| — | — | — | — | — | 指摘なし | — |')
    lines.extend([
        '', '## 3. Recommended Action to Human Approver（AI・参考 / Approve 権なし）',
        f'- **Reviewer 推奨**: `{audit["recommendation"]}`',
        f'- **推奨理由（AI・参考）**: {_quote(audit["rationale"])}',
        '',
    ])
    return '\n'.join(lines)


def hg2_dossier(manifest, audit, *, fallback_comparison=None, rationale=None, ssot=None):
    """Deterministic Layer-2 HG2_DOSSIER.md rendered from Layer-0 CI + Layer-1 Audit + escaped AI rationale."""
    l0 = manifest['layer0_ci']
    l1 = manifest['layer1_reviewer']
    arts = manifest['tapeout_artifacts']
    manifest_sha = digest(manifest)
    fallbacks = ', '.join(f'`{x}`' for x in manifest['fallback_archive_refs']) or 'なし'
    lines = [
        f'# HG2 Tapeout Decision Dossier: {manifest["project"]}', '',
        '## 0. Gate Metadata & Lineage',
        '| Field | Value |', '|---|---|',
        '| **Gate ID** | `HG2` (Atomic Gate / 3-Layer Decision / Hardware Sign-Off) |',
        f'| **Parent HG1 Baseline** | `epoch_{manifest["parent_hg1"]["epoch"]:03d}` '
        f'(`{manifest["parent_hg1"]["manifest_sha256"]}`) |',
        f'| **Candidate ID** | `{manifest["candidate_id"]}` (Archived Fallbacks: {fallbacks}) |',
        f'| **Final GDSII SHA-256** | `{arts["final_gds_sha256"]}` |',
        f'| **Final Netlist SHA-256** | `{arts["extracted_netlist_sha256"]}` |',
        f'| **Layer-1 Reviewer Verdict** | `{l1["verdict"]}` (`REVIEWER_AUDIT.md`, SHA-256 `{l1["audit_sha256"]}`) |',
        f'| **Escalation State** | `{manifest["escalation_state"]}` |',
        f'| **Manifest SHA-256** | `{manifest_sha}` |',
        '', '## 1. Executive Tapeout Readiness（1分で読む結論）',
        ssot['headline_reason'] if ssot else manifest['escalation_state'],
        f'- **CIノード単体の検査**　全ノード通過 `{l0["all_can_tapeout"]}` / '
        f'Hard Blockers: `{l0["hard_blockers"]}`',
        f'- **Layer-1 Audit**: P0 `{l1["p0_count"]}` 件 / P1 `{l1["p1_count"]}` 件 / '
        f'要人間裁定 Waiver `{len(manifest["required_waiver_ids"])}` 件',
    ]
    if fallback_comparison:
        lines.append(f'- **前回アーカイブ候補との比較（参考）**: {_quote(fallback_comparison)}')

    lines.extend([
        '', '## 2. Layer-0 Deterministic Signoff Matrix（CanTapeout 証拠）',
        '### 2.1 Node-Type 別 `CanTapeout` 通過状況',
        '| Node ID | Node Type | Formal / Lint | Pre-Sim | DRC | LVS | PEX Post-Sim | `CanTapeout` |',
        '|---|---|---|---|---|---|---|---|',
    ])
    for n in l0['nodes']:
        lines.append(f'| `{n["id"]}` | `{n["node_type"]}` | `{n["formal"]}` | `{n["pre_sim"]}` | '
                     f'`{n["drc"]}` | `{n["lvs"]}` | `{n["pex_post_sim"]}` | `{str(n["can_tapeout"]).upper()}` |')

    lines.extend([
        '', '### 2.2 Contract Must 制約 vs 実測ワーストケース',
        '| Contract ID | Metric | Must Limit | Worst Measured | Worst Corner | Margin | Pass | CI Ref |',
        '|---|---|---|---|---|---|---|---|',
    ])
    for c in l0['must_checks']:
        lines.append(f'| `{c["contract_id"]}` | `{c["metric"]}` | `{c["must_limit"]}` | `{c["worst_measured"]}` | '
                     f'`{c["worst_corner"]}` | `{c["margin"]}` | `{"PASS" if c["passed"] else "FAIL"}` | '
                     f'`{c["ci_ref"]}` |')

    lines.extend(['', '## 3. Visual & Rationale Inspection Pack（人間認知向けレビュー資料）'])
    for path in l0['visuals']:
        lines.append(f'- **Visual**: `{path}`')
    if not l0['visuals']:
        lines.append('- Visual Pack 未添付')
    lines.append(f'- **設計根拠（AI・参考）**: {_quote(rationale) if rationale else "未添付"}')

    lines.extend([
        '', '## 4. Waiver & Risk Register（人間の明示的裁定が必要な項目）',
        '| Waiver ID | Source | 対象ルール / 懸念内容 | 技術的影響 | Reviewer 一次査定 |',
        '|---|---|---|---|---|',
    ])
    for w in audit['waivers']:
        lines.append(f'| `{w["id"]}` | `{w["source"]}` | {_quote(w["rule"])} | {_quote(w["impact"])} | '
                     f'`{w["reviewer_assessment"]}` |')
    if not audit['waivers']:
        lines.append('| — | — | Waiver 対象項目なし | — | — |')

    b = l0['budget_accounting']
    rem_usd = max(0, b['hard_cap_usd_cents'] - b['spent_usd_cents'])
    rem_cpu = max(0, b['max_cpu_minutes'] - b['spent_cpu_minutes'])
    rem_att = max(0, b['max_attempts'] - b['attempts_used'])
    lines.extend([
        '', '## 5. Budget & Runtime Accounting（探索継続判断の材料）',
        '| 項目 | HG1 承認上限 | 消費済み実績 | 残余 |',
        '|---|---:|---:|---:|',
        f'| 探索予算枠（参考・非課金） | `{_budget_units(b["hard_cap_usd_cents"])}` | '
        + (f'`{_budget_units(b["spent_usd_cents"])}` | `{_budget_units(rem_usd)}` |' if b['spent_usd_cents'] else '未計測または申告なし | 不明 |'),
        f'| 計算時間 | `{b["max_cpu_minutes"]} CPU-min` | `{b["spent_cpu_minutes"]} CPU-min` | `{rem_cpu} CPU-min` |',
        f'| 反復回数 | `{b["max_attempts"]}` | `{b["attempts_used"]}` | `{rem_att}` |',
    ])

    lines.extend([
        '', '## 6. Two-Layer Pre-Check & External Hardware Sign-Off',
        '### 6.1 自動・Layer 1 プリチェック',
        f'- {_check_box(l0["all_can_tapeout"] and l0["hg1_freeze_intact"])} **Layer 0 (CI)**: 全ノード `CanTapeout == TRUE`、HG1 凍結ハッシュ一致',
        f'- {_check_box(all(re.fullmatch("[0-9a-f]{64}", arts.get(key) or "") for key in ("final_gds_sha256", "extracted_netlist_sha256")))} **Layer 0 (Artifact)**: 最終 GDSII・ネットリスト SHA-256 確定済み',
        f'- {_check_box(l1["verdict"] != "BLOCK" and l1["p0_count"] == 0)} **Layer 1 (Reviewer)**: クロスベンダー監査完了、P0 指摘 0 件',
        f'- {_check_box(bool(l0["visuals"]))} **Layer 1 (Evidence)**: Visual Pack 同梱済み',
        '', '### 6.2 Layer 2 Human Final Decision（チップ外ハードウェア署名のみ有効）',
        *([f"- **{key}**　{'外部裁定可' if action['available'] else '選択不可'} ・ {_quote(action['reason'])}"
           for key, action in ssot['allowed_actions'].items()] if ssot else ['裁定の種類（現在の選択可否は審査資料を参照）　APPROVE_TAPEOUT / SCRAP_AND_REBUILD / ECO_ROLLBACK_TO_HG1 / REJECT_TO_ITERATE / ABORT_PROJECT']),
        '- **条件付き承認は禁止**: 微修正でも必ず `REJECT_TO_ITERATE` して新 Candidate として再検証・再署名する。',
        '- **承認の正本はチップ外台帳（YubiKey / WebAuthn）**: 本ファイルやマニフェストへの追記は一切の承認効力を持たない。',
        '',
    ])
    return '\n'.join(lines)
