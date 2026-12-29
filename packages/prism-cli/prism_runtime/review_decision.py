"""Presentation of existing gate results. No action or requirement is inferred from notes."""

from .review_prose import table, text

ACTIONS = {
    'APPROVE_SPEC_FREEZE': ('着工を承認する', '仕様、検証計画、予算を確定し、設計を始めます。'),
    'REJECT_TO_RALPLAN': ('計画を差し戻す', '要求は変えず、回路構成、検証方法、予算配分を見直します。'),
    'REOPEN_INTERVIEW': ('仕様を見直す', '設計目標や優先順位から検討し直します。'),
    'ABORT_PROJECT': ('開発を中止する', 'このプロジェクトを終了します。'),
    'APPROVE_TAPEOUT': ('テープアウトを承認する', '提出する候補と検証結果を照合し、承認者が署名します。'),
    'REJECT_TO_ITERATE': ('局所修正して再検証する', '修正した箇所と、その影響が及ぶ範囲を再検証します。'),
    'SCRAP_AND_REBUILD': ('候補を保存して再探索する', '保存した候補をそのまま製造に使うことはできません。'),
    'ECO_ROLLBACK_TO_HG1': ('着工審査に戻る', '現在の仕様が成立しない根拠を示し、変更案を再審査します。'),
}


def actions(s, m, *, brief=False):
    rows = []
    for key, action in s['allowed_actions'].items():
        label, effect = ACTIONS.get(key, (action['label'], action.get('reason')))
        if key == 'ABORT_PROJECT' and 'layer0_ci' in m:
            label, effect = (
                '開発を保留する',
                '原票の「中止」に対応します。次の工程には進みません。再開の可否はこの操作では決まりません。',
            )
        if not action.get('available'):
            state = '選択不可'
            effect = (
                '必須条件を満たすまで承認できません。'
                if key == 'APPROVE_SPEC_FREEZE'
                or (key == 'APPROVE_TAPEOUT' and (s.get('mechanical_blocker_count') or s['pending_checks']))
                else '独立監査の反対意見について、通常の承認とは別の判断が必要です。'
                if key == 'APPROVE_TAPEOUT' and m.get('escalation_state') == 'BLOCKED_REVIEWER'
                else '仕様の見直しに必要な条件が揃っていません。'
                if key == 'ECO_ROLLBACK_TO_HG1'
                else action.get('reason') or '現在の条件では選べません。'
            )
        elif action.get('requires_attempt_override'):
            state = '追加試行の承認が必要'
        elif key == 'APPROVE_SPEC_FREEZE' and s.get('waivable_risks'):
            state = '対象範囲と前提を明示的に確認して署名'
        elif key == 'APPROVE_TAPEOUT' and m.get('required_waiver_ids'):
            state = '例外の個別承認と署名が必要'
        elif key == 'ECO_ROLLBACK_TO_HG1':
            state = '反例を示し、着工審査で再検討'
        elif key in ('APPROVE_TAPEOUT', 'APPROVE_SPEC_FREEZE') and not (
            m.get('review_dissent_count') or m.get('owner_assumption_count')
        ):
            state = '承認者の署名が必要'
        elif key == 'APPROVE_SPEC_FREEZE' and (m.get('review_dissent_count') or m.get('owner_assumption_count')):
            state = '異議・前提の明示的な受容と署名が必要'
        else:
            state = '選択可能'
        if brief and key == 'ABORT_PROJECT' and 'layer0_ci' in m:
            label += '（原票では「中止」）'
            if action.get('available'):
                state += '。再開の可否は未定'
        rows.append((label, state, effect))
    if brief:
        return table(['選択肢', '今できること・必要な承認'], [r[:2] for r in rows])
    return table(['選択肢', '現在の条件', '判断の意味・制約'], rows)


def metric(name):
    return {
        'phase margin': '位相余裕',
        'maximum load': '最大負荷',
        'average idd': '平均電源電流',
        'average current': '平均電流',
        '1pt error (3sigma)': '1点誤差（3σ）',
    }.get(str(name).lower(), name)


def amount(value, unit):
    if value is None:
        return '未確認'
    if unit in ('deg', '°'):
        return f'{value}°'
    return f'{value} {unit or ""}'.strip()


def threshold(spec):
    return amount(spec['limit'], spec['unit']) + {'min': '以上', 'max': '以下', 'eq': 'と一致'}.get(
        spec['direction'], ''
    )


def observed(p):
    spec = p['spec']
    corner = p['condition']
    if str(corner).lower() in ('ss', 'tt', 'ff', 'fs', 'sf'):
        corner = str(corner).upper()
    axis = {'Load (mA)': '負荷電流'}.get(spec['x_axis'], spec['x_axis'])
    x = str(p['x']) + (' mA' if spec['x_axis'] == 'Load (mA)' else '')
    return f'{amount(p["worst"], spec["unit"])}（{corner}、{axis} {x}）'


def trial_budget(s):
    b = s['budget']
    used, cap = b.get('attempts_used'), b.get('attempts_max')
    parts = []
    if type(used) is int and type(cap) is int and cap > 0:
        parts.append(f'試行枠は{cap}回中{used}回を使用済みです。')
    if b.get('attempts_exhausted'):
        parts.append('追加試行には承認が必要です。')
    minutes = b.get('remaining_cpu_minutes')
    if minutes is not None:
        parts.append(f'残りは{minutes} CPU分です。')
    elif b.get('remaining_cpu_h') is not None:
        parts.append(f'残りは約{b["remaining_cpu_h"]} CPU時間です。')
    return ''.join(parts)


def results(s, m):
    rows = []
    for p in m['layer0_ci'].get('review_evidence', {}).get('plots', []):
        spec = p['spec']
        if p['status'] != 'fail':
            continue
        margin = str(p['margin'])
        delta = amount(margin.removeprefix('-'), spec['unit'])
        gap = {'max': '超過', 'min': '不足'}.get(spec['direction'], 'の差')
        rows.append(
            (
                ('必須条件' if spec['required'] else '参考図・目標') + '　' + str(metric(spec['metric'])),
                threshold(spec),
                observed(p),
                delta + gap if margin.startswith('-') else '基準外',
            )
        )
    for r in s['evidence_graph']['tables']['specs']:
        if (
            r.get('claim_status') == 'Verified'
            and r.get('tier') == 'hard'
            and r.get('measured_str') is not None
            and r['measured_str'] == r.get('limit_str')
        ):
            rows.append(
                (
                    metric(r['name']),
                    amount(r['limit_str'], r['unit']) + {'max': '以下', 'min': '以上'}.get(r.get('direction'), ''),
                    amount(r['measured_str'], r['unit']) + '（' + text(r.get('corner')) + '）',
                    '基準値と同じ',
                )
            )
    for c in s.get('coverage', []):
        n, r = c.get('planned'), c.get('executed')
        unit = '回' if c.get('test') in ('Monte Carlo', 'MC') else '条件'
        known = type(n) is int and type(r) is int and n > 0 and 0 <= r <= n
        ran = f'{r:,}{unit}を実行' if type(r) is int else '実行数不明'
        missing = f'未実行 {n - r:,}{unit}' if known else '未実行数不明'
        valid, ok = c.get('valid'), c.get('passed')
        if known and r == 0:
            ran, missing = '0' + unit, f'全{n:,}{unit}が未実行'
        if type(valid) is int and type(ok) is int and r:
            ran += f'（有効 {valid:,}、合格 {ok:,}）'
        for key, name in [('failed', '不合格'), ('invalid', '無効')]:
            if c.get(key):
                missing += f'、{name} {c[key]}'
        rows.append((c['test'], f'{n:,}{unit}' if type(n) is int else '計画数不明', ran, missing))
    if rows:
        yield table(['項目', '基準・計画', '測定値・実行状況', '基準との差・未確認の範囲'], rows)
        if s.get('coverage') and m['layer0_ci'].get('review_evidence', {}).get('plots'):
            yield '試験の合格数とグラフの測定値は別に集計しています。実行済みの条件で合格しても、ほかの検査の違反は残ります。'
        yield '[特性グラフと試験結果](#sec-3)　[測定記録](#measurements)'
    if not rows and s['tapeout_allowed'] and m['layer0_ci'].get('must_checks'):
        yield table(
            ['対象', '必須項目', '基準', '記録上の最悪値', '記録上の条件'],
            [
                (c['contract_id'], metric(c['metric']), c['must_limit'], c['worst_measured'], c.get('worst_corner'))
                for c in m['layer0_ci']['must_checks']
            ],
        )
        yield '条件欄には計画値や既定値も含まれます。各条件で実行したかは、個別の検査記録で確認してください。'
        yield '[検査ごとの判定](#sec-2)　[測定記録](#measurements)'
    for r in m['layer0_ci'].get('must_checks', []):
        if not r.get('passed'):
            yield (
                '* '
                + text(r.get('metric'))
                + '　基準 '
                + text(r.get('must_limit'))
                + '、記録値 '
                + text(r.get('worst_measured'))
                + '。'
                + text(r.get('worst_corner'))
            )
    if s.get('dut_equivalence_ok') is not True:
        yield (
            '試験間で回路が一致することを確認できません。別の試験の結果は流用できません。'
            if s.get('dut_equivalence_ok') is False
            else '各試験で同じ回路を使ったかは、資料から確認できません。'
        )


def kickoff(view, s, m):
    review = s.get('review_status', {})
    if review.get('mechanical') == 'passed':
        yield '着工前の機械検査は合格です。実回路の性能と規格への適合は、設計後に検証します。'
    elif review.get('mechanical') == 'failed':
        yield '着工前の機械検査で必須条件を満たしませんでした。'
    else:
        yield '着工前の機械検査の完了を確認できません。'
    independent = (
        '独立監査は完了しました。' if review.get('independent') == 'complete' else '独立監査の完了を確認できません。'
    )
    if review.get('recommendation') == 'dissent':
        independent += '**着工に反対する意見があります。** [異議と設計担当の回答](#sec-6)'
    yield independent
    oracle = {'not_requested': '依頼していません。', 'performed': '実施済みです。'}.get(
        review.get('oracle'), '完了を確認できません。'
    )
    yield '検証器の独立監査は' + oracle
    counts = []
    for tier, name in [('hard', '必須仕様'), ('target', '目標仕様')]:
        specs = [r for r in view['trace'] if r['spec']['tier'] == tier]
        if specs:
            counts.append(f'{name}{len(specs)}件中{sum(bool(r["registered"]) for r in specs)}件')
    if counts:
        yield '[検証先を登録した仕様](#sec-3)　' + '、'.join(counts) + '。'
    a, b = m['review_dissent_count'], m.get('owner_assumption_count', 0)
    if a + b:
        yield f'**承認の範囲**　着工には、未解決の重大異議{a}件と未確定の前提{b}件、計{a + b}件への明示的な同意が必要です。'
    unresolved = [r for r in s.get('review_dissent', []) if r.get('state') != 'resolved']
    if unresolved and all((r.get('planner_response') or {}).get('response') == 'unresolved' for r in unresolved):
        yield f'設計担当の回答では、異議{len(unresolved)}件すべてが未解決です。'
    if s.get('waivable_risks'):
        yield '### 着工時に別途確認する前提と対象外の範囲'
        yield '次の項目は異議・未確定の前提の一括受容件数には含めません。[原票](#records)'
        yield table(
            ['項目', '確認する内容', '承認時の扱い'],
            [(r.get('code') or r.get('id'), r.get('summary'), r.get('impact')) for r in s['waivable_risks']],
        )
    if view['diff'] and view['diff']['rows']:
        rows = view['diff']['rows']
        scope = f'[条件の緩和{len(rows)}件](#conditions)の許可は、着工時のリスク受容とは別です。'
        notes = view.get('condition_notes', {})
        perms = {text(notes.get(r['id'], {}).get('permission')) for r in rows}
        if len(perms) == 1 and '未確認' not in perms:
            yield scope + '許可の範囲（編集者の説明）　' + perms.pop()
        else:
            yield scope + '変更の許可と、開発条件の採用や予算の増額は別の判断です。'


def editorial_fields(note, ref=''):
    labels = {
        'decision_context': '誰が何を決めるか',
        'applicability': '適用範囲',
        'counterevidence': '反証・未確認事項',
        'reconsider_if': '判断を見直す条件',
    }
    entries = [(v, note[k]) for k, v in labels.items() if isinstance(note.get(k), str) and note[k].strip()]
    return table(['編集者の補足 ' + ref, '内容'], entries) if entries else ''
