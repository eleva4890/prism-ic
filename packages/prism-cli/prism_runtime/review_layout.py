"""Single human-readable projection. Inputs here cannot modify either formal gate."""

from __future__ import annotations

import json

from prism_core.canonical import digest

from .review_editorial import CATEGORIES, diagram, limits, mapped, table, tasks, text
from .review_decision import (
    ACTIONS,
    actions,
    amount,
    editorial_fields,
    kickoff,
    metric,
    observed,
    results,
    threshold,
    trial_budget,
)
from .review_links import context, execution_status
from .review_prose import review_with_appendix


def _joined(title, parts):
    return '\n\n'.join(x for x in [title, *parts] if x)


def _list(values):
    return '、'.join(text(r) for r in values) if isinstance(values, list) else text(values)


def _figures(images, names):
    return '\n\n'.join(f'![{text(t)}](./visuals/{fn})' for fn, t in names if fn in images)


def _ratio(n, total):
    if type(n) is not int or type(total) is not int or total <= 0 or not 0 <= n <= total:
        return '算出不能'
    return f'{n:,} / {total:,}（{100 * n / total:.1f}%）'


def _trace_rows(view):
    hg1 = view['gate'] == 'HG1'
    yield '### 要求ごとの検証先' if hg1 else '### 凍結した要求から検査結果をたどる'
    if not view['trace']:
        yield '凍結元の要求一覧を照合できません。今回の記録だけで評価できる範囲を示しています。'
        return
    rows = []
    for r in view['trace']:
        q = r['spec']
        results = []
        for res in r['results']:
            info = [res['key'], res['status']]
            if 'value' in res:
                info.extend(
                    [
                        res['value'],
                        res['condition'],
                        '検査基準 ' + text(res['limit']),
                        '余裕 ' + text(res['margin']),
                        res['ci'] or '実行参照なし',
                    ]
                )
            for p in res.get('plots', []):
                info.append(f'図{p["index"]} {p["id"]}・{p["metric"]} {p["status"]}')
                if p['worst'] is not None:
                    info.append(
                        f'図全体の最悪値 {p["worst"]} {p["unit"]}（{p["condition"]}）余裕 {p["margin"]} {p["unit"]}'
                    )
            results.append(' · '.join(map(str, info)))
        rule = {'max': '≤', 'min': '≥', 'eq': '='}.get(q['direction'], q['direction'])
        label = ('必須' if q['tier'] == 'hard' else '目標') + '　' + q['id']
        missing = (
            ('登録済み・実装後の結果は未確認' if r['registered'] else '検証先未確認') if hg1 else '実行との対応未確認'
        )
        rows.append(
            (
                label,
                q['parameter'] + ' ' + rule + ' ' + q['limit_text'] + ' ' + q['unit'],
                q.get('conditions'),
                ' ／ '.join(r['bindings']) or '未登録',
                ' ／ '.join(results) or missing,
            )
        )
    yield table(['区分・仕様ID', '条件', '評価範囲', '契約・検証先', '記録と残課題'], rows)
    yield (
        '検証先の登録は、実回路が仕様を満たしたことを意味しません。'
        if hg1
        else '測定した範囲の結果です。未測定の条件には適用できません。'
    )


def _differences(view):
    lines = []
    changes = view['changes']
    if changes is None:
        lines.append('前回の資料がないため比較できません。')
    elif not changes:
        lines.append('比較できた記録に変更はありません。未収録の環境や試験の一致は未確認です。')
    else:
        lines.append(f'比較できた記録の変更は{len(changes)}件です。検証条件の変更箇所は再確認候補です。')
        if view['gate'] == 'HG2':
            lines.append('凍結元・試験条件・抽出段階が揃わない場合、測定値の大小から性能の改善は判断できません。')
        lines.append(
            table(
                ['分類', '対象', '状況', '前回', '今回'],
                [(c['group'], c['name'], c['status'], c['before'], c['after']) for c in changes],
            )
        )
    lines.append('PDK、モデル、シミュレータ、テストベンチは記録のある項目だけを比較します。')
    return lines


def _diff_table(view):
    d = view['diff']
    rows = d['rows'] if d else []
    comments = mapped(view, 'conditions', [r['id'] for r in rows])
    view['condition_notes'] = comments
    if not d:
        return ''
    items = []
    for r in rows:
        n = comments.get(r['id'], {})
        items.append(
            (
                r['id'],
                r['file'] + ' / ' + r['target'],
                r['kind'],
                r['before'],
                r['after'],
                n.get('reason'),
                n.get('impact'),
                n.get('permission'),
            )
        )
    return _joined(
        '### 基準コミットからの条件緩和',
        [
            f'比較元 {d["base"]} → 対象 {d["head"]}。{len(items)}件。許可範囲は編集者の説明で、正式な受容を意味しません。',
            table(['ID', '対象', '種別', '変更前', '変更後', '理由', '影響', '許可範囲（補足）'], items),
        ],
    )


def _issues(items):
    groups: dict = {}
    for i in items:
        n = i['note']
        groups.setdefault(text(n.get('topic') or i['ref']), []).append(i)
    for title, entries in groups.items():
        yield '### ' + title
        rows = []
        for i in entries:
            n, r = i['note'], i['record']
            answer = r.get('planner_response') or {}
            rows.append(
                (
                    i['role'] + ' · ' + i['ref'],
                    CATEGORIES[i['kind']] if i['active'] else '解消済み',
                    r.get('summary') or r.get('description'),
                    answer.get('explanation'),
                    r.get('evidence_ref'),
                    r.get('state') or r.get('severity') or r.get('selected_state'),
                )
            )
        if comments_present := all(i['note'].get('concern') for i in entries):
            yield '<!-- ORIGINAL_ROWS_START -->'
        yield table(['原記録', '次の担当案', '異議・前提の原文', '設計側の回答', '根拠参照', '原票の状態'], rows)
        if comments_present:
            yield '<!-- ORIGINAL_ROWS_END -->'
        comments = [
            (
                i['ref'],
                i['note'].get('concern'),
                i['note'].get('response'),
                i['note'].get('evidence'),
                i['note'].get('resolve'),
                i['note'].get('question'),
            )
            for i in entries
            if i['note']
        ]
        for entry in entries:
            yield editorial_fields(entry['note'], entry['ref'])
        if comments:
            yield '編集補足（未検証）'
            yield table(['対象', '論点', '回答の説明', '根拠・次の調査', '解消条件', '人間への問い'], comments)


def _architecture(view, s, images):
    concept = diagram(view, images)
    lines = [
        concept,
        _figures(
            images,
            [
                ('hg1_block_diagram.svg', '設計担当提出図'),
                ('hg1_power.svg', '電源・安全境界'),
                ('hg1_floorplan.svg', '配置案'),
            ],
        ),
    ]
    if not any(lines):
        lines.append('回路構成図は未提出です。作業の依存関係から信号線や電源の接続は推定できません。')
    lines.append('図は接続の説明用です。外部依存、未確定の境界、編集権限は元の契約で確認してください。')
    options = s.get('alternatives', [])
    notes = mapped(view, 'alternatives', [a['option_id'] for a in options])
    rows = []
    for a in options:
        n = notes.get(a['option_id'], {})
        rows.append(
            (
                a['option_id'],
                n.get('title') or a.get('title'),
                {'RULED_OUT': '不採用', 'SELECTED': '採用', 'CHOSEN': '採用', 'PROPOSED': '提案'}.get(
                    a.get('status'), a.get('status')
                ),
                n.get('performance') or a.get('key_metrics'),
                n.get('current'),
                n.get('area'),
                n.get('expansion'),
                n.get('cost'),
                n.get('reason') or _list(a.get('cons')),
                n.get('revisit'),
            )
        )
    lines += [
        '### 設計案の比較（設計側の説明）',
        table(
            ['案', '方式', '選択', '性能', '電流', '面積', '拡張性', '検証費用', '理由・制約', '選択を見直す条件'], rows
        ),
        '選定理由（設計側の説明）　'
        + text(view['notes'].get('rationale') or s.get('adr', {}).get('why_chosen') or '未提出'),
    ]
    return lines


def _plots(view, m, images):
    plots = m['layer0_ci'].get('review_evidence', {}).get('plots', [])
    notes = mapped(view, 'plots', [p['spec']['id'] for p in plots])
    lines = []
    for i, p in enumerate(plots, 1):
        spec = p['spec']
        n = notes.get(spec['id'], {})
        label = '必須' if spec['required'] else '参考'
        lines.append(f'### 図{i}　{label}　{text(spec["id"])}　{text(metric(spec["title"]))}')
        if p['status'] == 'missing':
            lines.append('必須図が未提出です。' if spec['required'] else '参考図は未提出です。')
            continue
        lines.append(editorial_fields(n))
        fixed = f'hg2_plot_{i:03}.svg'
        lines += [
            '固定した軸の外に測定点があります。拡張図で数値を確認してください。' if p['outside'] else '',
            '[測定原票](#measurements)　両図の点は同じ測定結果です。'
            if fixed[:-4] + '_expanded.svg' in images
            else '[測定原票](#measurements)',
            _figures(images, [(fixed[:-4] + '_expanded.svg', '全測定点を含む拡張軸'), (fixed, '計画の固定軸')]),
            '軸の外にある点も判定に含めます。点と点を結ぶ線は補助線です。',
            table(
                ['確認できた最悪点', '基準', '余裕', '条件', '軸外', '検査'],
                [
                    (
                        amount(p['worst'], spec['unit']),
                        threshold(spec),
                        amount(p['margin'], spec['unit']),
                        f'{p["condition"]} / {spec["x_axis"]} = {p["x"]}',
                        'あり' if p['outside'] else 'なし',
                        spec['node'] + '.' + spec['check'],
                    )
                ],
            ),
            table(
                ['観測事実', '解釈（補足）', '原因仮説（未検証）', '次の実験案'],
                [
                    (
                        observed(p),
                        n.get('interpretation'),
                        n.get('hypothesis'),
                        n.get('experiment'),
                    )
                ],
            ),
        ]
    return lines or ['照合できた特性グラフはありません。']


def _coverage(s, view):
    rows = []
    for c in s.get('coverage', []):
        rows.append(
            (
                c.get('test'),
                _ratio(c.get('executed'), c.get('planned')),
                _ratio(c.get('valid'), c.get('planned')),
                _ratio(c.get('passed'), c.get('valid')),
                c.get('failed'),
                c.get('invalid'),
                {'PENDING': '未完了', 'PASS': '合格', 'FAIL': '不合格'}.get(c.get('status'), c.get('status')),
                c.get('note') or '—',
            )
        )
    required = [r for r in view['trace'] if r['spec']['tier'] == 'hard']

    def linked(row):
        return bool(row['results']) and all(x.get('ci') for x in row['results'])

    matched = sum(linked(r) for r in required)
    passed = sum(linked(r) and all(x['status'] == '検査合格' for x in r['results']) for r in required)
    return [
        '### どこまで検証したか',
        table(['試験', '実行 / 計画', '有効 / 計画', '合格 / 有効', '不合格', '無効', '判定', '照合'], rows),
        '必須仕様ごとの検査記録',
        table(
            ['全検査に合格した仕様 / 必須仕様', '全検査の記録がある仕様 / 必須仕様'],
            [
                (
                    _ratio(passed, len(required)) if matched == len(required) else '算出不能',
                    _ratio(matched, len(required)) if required and any(r['results'] for r in required) else '算出不能',
                )
            ],
        ),
        '要求そのものの合格率・一次証跡の充足率は、対象と測定範囲を照合できない場合は算出不能です。',
        '試験結果を流用する前に、実行条件と対象回路が一致するか確認してください。',
    ]


def _chapters(view, s, m, items, images):
    graph = s['evidence_graph']
    hg1 = view['gate'] == 'HG1'
    if hg1:
        yield '構成と選定理由', [*_architecture(view, s, images), *_differences(view)]
        yield (
            '成立条件と限界',
            ['概算や理想条件での計算は、実回路の測定値とは区別してください。', limits(view, graph, images)],
        )
        yield (
            '仕様と検証方法',
            [
                _figures(images, [('hg1_coverage.svg', '検証先の登録状況です。実回路の性能は設計後に確認します。')]),
                *_trace_rows(view),
                '### 特性グラフ計画',
                table(
                    ['図', '対象', '条件', '区分'],
                    [
                        (
                            p['id'],
                            p['node'] + '.' + p['check'],
                            p['sweep_conditions'],
                            '必須' if p['required'] else '参考',
                        )
                        for p in (s.get('signoff_plot_plan') or {}).get('plots', [])
                    ],
                ),
                '設計側の参考提案　' + _list([x.get('plot_id') for x in s.get('plot_plan', [])]),
                '仕様の対象外と決めた項目　' + _list(s.get('owner_exclusions', [])),
            ],
        )
        yield (
            '面積・電流と計算予算',
            [
                _figures(images, [('hg1_budget_breakdown.svg', '面積と電流の配分')]),
                table(
                    ['項目', '総枠', '事前見積もり', '余裕', '単位'],
                    [
                        (
                            a['axis'],
                            a.get('total_cap'),
                            a.get('estimated_used'),
                            a.get('reserve_amount'),
                            a.get('unit'),
                        )
                        for a in s.get('axis_reserves', [])
                    ],
                ),
                '探索のCPU予算　'
                + text(s['budget'].get('remaining_cpu_h'))
                + ' CPU時間。製品の合否基準とは別の設定です。',
            ],
        )
        yield (
            '探索計画と撤退条件',
            [
                _figures(images, [('hg1_dag_topology.svg', '作業の順序。回路接続を示す図ではありません')]),
                f'新しい探索を止める予算使用率は{s["budget"].get("stop_pct", "未確認")}%です。上限と再検証の条件は付録で確認できます。',
                '工程と判断の条件（設計担当の記録）',
                table(
                    ['設計担当', '独立監査', '停滞時の停止回数', '抽出後の乖離率（判断目安・％）'],
                    [
                        (
                            'Architect・Builder',
                            s.get('reviewer_model'),
                            graph['meta']['budget'].get('stagnation_limit'),
                            graph['meta']['budget'].get('physical_impossibility_pct'),
                        )
                    ],
                ),
                'PEX後のずれや検証器の連続失敗だけで、必ず自動停止するとは限りません。',
                '### 不良例で確認した検出範囲',
                table(
                    ['対象', '不良を検出', '検出を確認できず', '記録不足'],
                    [
                        (r['work'], _list(r['failed']), _list(r['not_observed']), _list(r['unknown']))
                        for r in s.get('negative_coverage', [])
                    ],
                ),
            ],
        )
    else:
        yield (
            '回路図・レイアウト・設計変更',
            [
                _figures(images, [(name, title) for title, name in s.get('inspection_figures', [])])
                or '照合できる図面は未提出です。',
                _list(s.get('inspection_notes', [])),
            ],
        )
        yield (
            '仕様とマージン',
            [
                table(
                    ['対象', '項目', '必須・目標', '基準', '最悪値', '条件', '余裕', '状態'],
                    [
                        (
                            r.get('block'),
                            metric(r.get('name')),
                            {'hard': '必須', 'target': '目標'}.get(r.get('tier'), r.get('tier')),
                            {'min': '≥', 'max': '≤', 'eq': '='}.get(r.get('direction'), str(r.get('direction')))
                            + ' '
                            + amount(r.get('limit_str'), r.get('unit')),
                            amount(r.get('measured_str'), r.get('unit')),
                            r.get('corner'),
                            r.get('margin_text'),
                            {
                                'Verified': '確認済み',
                                'Falsified': '不合格',
                                'Stale': '失効',
                                'Unverified': '未確認',
                            }.get(r.get('claim_status'), r.get('claim_status')),
                        )
                        for r in graph['tables']['specs']
                    ],
                ),
                _figures(
                    images, [('hg2_margin_dashboard.svg', '規格値と最悪値。マージンは項目ごとの単位で表示します。')]
                ),
                '### 必須検査の記録',
                table(
                    ['対象', '検査', '規格', '記録値', '判定・確認範囲', 'CI参照'],
                    [
                        (
                            r['contract_id'],
                            metric(r['metric']),
                            r['must_limit'],
                            r['worst_measured'],
                            execution_status(m['layer0_ci'], r, graph['tables']['coverage']),
                            r.get('ci_ref'),
                        )
                        for r in m['layer0_ci']['must_checks']
                    ],
                ),
                *_trace_rows(view),
            ],
        )
        yield '特性グラフと検証範囲', [*_plots(view, m, images), *_coverage(s, view)]
        yield (
            '候補比較とトレードオフ',
            [
                *_differences(view),
                table(
                    ['試行', '対象', '結果', '変更点・棄却理由'],
                    [
                        (
                            r.get('trial_id'),
                            r.get('work'),
                            r.get('result'),
                            r.get('summary') or _list(r.get('reasons')),
                        )
                        for r in s.get('trials', [])
                    ],
                ),
                'PEXの有無や測定条件が異なる場合、数値の差だけでは改善したかどうか分かりません。',
            ],
        )
        bud = s['budget']
        yield (
            '残るリスクと予算',
            [
                trial_budget(s),
                '残りの費用枠は未確認です。'
                if bud.get('remaining_usd_cents') is None
                else f'費用枠の残りは{bud["remaining_usd_cents"]}米セントです。実際の請求額とは異なる場合があります。',
                '残りの試験を終えられるか、実測した所要時間をもとに確認してください。',
                '個別に承認する例外　' + (_list(m.get('required_waiver_ids')) or 'なし'),
            ],
        )
    yield (
        '独立レビュー',
        [
            '複数の担当者が同じ結果を引用しても、測定は1件です。回答と確認案の補足は原票と分けて示します。',
            *(list(_issues(items)) or ['個別の指摘は記録されていません。']),
            '<!-- AI_COMMENTARY_START:COLLAPSED -->',
            *[
                '* ' + text(a['role']) + '　' + text(a['summary'])
                for a in (s.get('ai_commentary') or {}).get('items', [])
            ],
            '編集者の提案　' + text(view['notes'].get('recommendation') or '未提出'),
            '<!-- AI_COMMENTARY_END -->',
        ],
    )
    yield (
        '承認と次の作業',
        [
            actions(s, m),
            (
                '着工を承認する場合は重大異議'
                + str(m['review_dissent_count'])
                + '件と未確定の前提'
                + str(m.get('owner_assumption_count', 0))
                + '件を明示的に受け入れます。'
                if hg1 and (m['review_dissent_count'] or m.get('owner_assumption_count'))
                else ''
            ),
            '例外の承認が必要です。対象は ' + _list(m['required_waiver_ids']) + ' です。'
            if m.get('required_waiver_ids')
            else '',
            '対象外の範囲と前提も明示的に確認してください。' if hg1 and s.get('waivable_risks') else '',
            '正式な承認と署名は外部で行います。承認しても必須の検証は省略できません。',
        ],
    )


def compose(s, m, original, images, *, audit=None, **inputs):
    """Produce prose once for all readers, after the official manifest has been constructed."""
    view = context(m, s['evidence_graph'], **inputs)
    items, counts = tasks(view, s, m, audit)
    chapters = list(_chapters(view, s, m, items, images))
    changes = _differences(view)
    diff = _diff_table(view)
    notes = view['notes']
    gate = view['gate']
    hg1 = gate == 'HG1'
    allowed = s['freeze_allowed'] if hg1 else s['tapeout_allowed']
    status = (
        ('設計責任者の判断待ち' if allowed else '着工を承認できません')
        if hg1
        else ('テープアウトの承認待ち' if allowed else 'テープアウトできません')
    )
    blockers = s['hard_blockers'] + s['pending_checks']
    attention = [r.get('summary') or r.get('reason') or r.get('id') for r in blockers]
    concerns = list(
        dict.fromkeys(
            text(i['note'].get('topic') or i['record'].get('summary') or i['record'].get('description') or i['ref'])
            for i in items
            if i['active']
        )
    )
    head = [f'**{status}**', '合成例です。実チップの測定値ではありません。' if notes.get('synthetic') is True else '']
    target = str(m.get('commit_sha', ''))[:10] if hg1 else m.get('candidate_id')
    epoch = m.get('epoch') if hg1 else (m.get('parent_hg1') or {}).get('epoch')
    head.append(
        '　'.join(
            part
            for part in [
                f'Epoch {epoch}' if type(epoch) is int else '',
                ('対象 ' if hg1 else '候補 ') + text(target) if target else '',
            ]
            if part
        )
    )
    if hg1:
        head += [
            'この仕様・検証計画・予算で設計を始めますか。' if allowed else '着工前に次の項目を確認してください。',
            *kickoff(view, s, m),
            '選択肢　'
            + '、'.join(
                text(ACTIONS[key][0])
                for key, a in s['allowed_actions'].items()
                if a.get('available') and key in ACTIONS
            )
            + '。[承認と署名の条件](#sec-7)',
        ]
        head += ['* ' + text(reason) for reason in attention]
    else:
        more = any(a.get('available') and a.get('requires_attempt_override') for a in s['allowed_actions'].values())
        if allowed:
            head += ['この候補のテープアウトを承認しますか。']
        elif more:
            head += [
                '追加試行を承認しますか。'
                + (
                    'それとも開発を保留しますか。'
                    if s['allowed_actions'].get('ABORT_PROJECT', {}).get('available')
                    else ''
                ),
                trial_budget(s),
            ]
        head += [
            '### テープアウトできない理由' if not allowed else '### 検証結果',
            f'必須条件の違反 {s["mechanical_blocker_count"]}件、未完了の必須検証 {len(s["pending_checks"])}件。',
        ]
        checks = s['evidence_graph']['tables']['specs']
        for r, reason in zip(blockers, attention):
            code = str(r.get('id', ''))
            if code.startswith(('BLK-SPEC-', 'PND-COV-', 'BLK-COV-')):
                # Core emits these local IDs with the corresponding rows of this same graph.
                key = code.rsplit('-', 1)[-1]
                if code.startswith('BLK-SPEC-'):
                    row = next((v for v in checks if v['id'] == 'REQ:' + key), None)
                    if row and row['tier'] == 'hard' and row['claim_status'] == 'Falsified':
                        head.append(
                            '* '
                            + text(row['block'])
                            + 'の'
                            + text(metric(row['name']))
                            + 'が基準を満たしていません。'
                            + '[仕様とマージン](#sec-2)'
                        )
                        continue
                else:
                    cov = next((v for i, v in enumerate(s.get('coverage', []), 1) if f'{i:02d}' == key), None)
                    if (
                        cov
                        and cov.get('status') in ('FAIL', 'PENDING')
                        and not cov.get('note')
                        and type(cov.get('executed')) is int
                        and type(cov.get('planned')) is int
                        and cov['executed'] < cov['planned']
                        and code.startswith('PND-COV-')
                    ):
                        head.append(
                            '* '
                            + text(cov['test'])
                            + ('は一部の条件が未実行です。' if cov['executed'] else 'は未実行です。')
                        )
                        continue

            if r.get('id') == 'PND-TOP-MIXED-SIGNAL':
                head.append('* チップ全体の統合検証が未完了です。部分統合の合格だけではテープアウトできません。')
            elif str(r.get('id', '')).startswith('PND-NODE-'):
                node = r['id'][9:]
                stages: dict = next((v for v in m['layer0_ci'].get('nodes', []) if v.get('id') == node), {})
                if str(stages.get('pre_sim', '')).startswith('STALE'):
                    head.append(
                        '* '
                        + text(node)
                        + ' の事前検証結果は失効しました。回路の合否は未確定です。前提を見直して再検証してください。'
                    )
                    head.append('工程別の記録　' + text(reason))
                    head.append('[失効した検証と未完了の工程](#measurements)')
                else:
                    head.append('* ' + text(reason))
            else:
                head.append('* ' + text(reason))
        if m.get('layer1_reviewer', {}).get('verdict') == 'BLOCK':
            head.append('独立監査でもテープアウトに反対しています。[監査の内容](#sec-6)')
        if (
            m.get('escalation_state') == 'BLOCKED_REVIEWER'
            and m['layer0_ci'].get('all_can_tapeout')
            and not s['mechanical_blocker_count']
            and not s['pending_checks']
        ):
            head.append(
                '通常の承認はできません。監査の反対を退けるには、承認者が理由を記録し、すべてのP0と例外を明示的に受け入れて、所定の上書き手続きを行う必要があります。必須条件の違反は免除できません。'
            )
        if not allowed and not blockers:
            head.append(text(s['headline_reason']))
        if m.get('required_waiver_ids'):
            head.append(
                '個別に受け入れる必要がある例外　'
                + _list(m['required_waiver_ids'])
                + '。必須違反や未完了の検証は免除できません。'
            )
        measured = list(results(s, m))
        if measured and not allowed:
            head.append('### 測定値と検証範囲')
        head.extend(measured)
        head.append(editorial_fields(notes))
        head += ['### 選択肢', actions(s, m, brief=True), 'どの操作も、承認者が外部で署名して確定します。']
    if hg1:
        head.append(editorial_fields(notes))
    head += ['* ' + text(w) for w in view['warnings']]
    if concerns:
        head += ['### 判断を左右する点']
        by_topic: dict[tuple[str, str, str], None] = {}
        source_rows = []
        for i in items:
            if not i['active']:
                continue
            n, r = i['note'], i['record']
            topic = text(n.get('topic') or i['ref'])
            original_issue = text(r.get('summary') or r.get('description') or i['ref'])
            if n.get('concern'):
                source_rows.append([i['ref'], i['role'], original_issue])
            concern = text(n.get('concern') or original_issue)
            follow = text(n.get('counterevidence') or n.get('reconsider_if') or n.get('resolve') or n.get('evidence'))
            by_topic[topic, concern, follow] = None
        head.append('以下は編集者の整理です。確認案は必須条件に含まれません。' if any(i['note'] for i in items) else '')
        head.append(
            table(
                ['論点', '懸念と適用範囲', '反証・次に確かめること'],
                list(by_topic),
            )
        )
        if source_rows:
            head.extend(
                [
                    '<!-- ORIGINAL_ROWS_START -->',
                    table(['ID', '担当', '原票の指摘'], source_rows),
                    '<!-- ORIGINAL_ROWS_END -->',
                ]
            )
    questions = []
    for item in items:
        note = item['note']
        if item['active'] and item['kind'] == 'decide':
            timing = {'now': '今回', 'later': '追加確認後'}.get(str(note.get('timing')), '時期未確認')
            questions.append(
                '* '
                + timing
                + 'に決めること（担当案）　'
                + text(note.get('question') or item['record'].get('summary') or item['ref'])
            )
    if items:
        questions += [
            '### 次の作業と担当案',
            table(list(CATEGORIES.values()), [[str(v) + '件' for v in counts.values()]]),
            '調査や検証を任せても、承認者が引き受けるリスクは変わりません。',
        ]
    head.extend(questions)
    head.append('[判断の条件](#sec-7)　[技術資料](#sec-1)　[独立レビュー](#sec-6)　[原票](#records)')
    head += ['### 前回からの変更', changes[0]]
    if view['changes']:
        head.append(table(['前回と異なる対象', '主な変更'], [(c['name'], c['status']) for c in view['changes'][:5]]))
        if len(view['changes']) > 5:
            head.append('残り' + str(len(view['changes']) - 5) + '件は監査用の付録に掲載しています。')
        head.append('再確認候補　' + '、'.join(dict.fromkeys(c['group'] for c in view['changes'])))
    body = [_joined(f'# {gate}　{text(m["project"])}\n\n## 0. 今回の判断', head)]
    for i, (label, lines) in enumerate(chapters, 1):
        body.append(_joined(f'## {i}. {label}', lines))
    location = 'hg1_manifest.json' if hg1 else 'hg2_manifest.json'
    extra = _joined(
        '## Appendix. Evidence Manifest（照合と原記録）',
        [
            '[Evidence Graph](./evidence_graph.json)　[審査記録](./' + location + ')',
            '審査記録の照合値　' + digest(m),
            '### 前回審査との比較',
            *changes,
            '比較元の照合値　' + text(view.get('previous')) if view.get('previous') else '',
            '<!-- review:conditions -->' if diff else '',
            diff,
            '<!-- review:measurements -->' if not hg1 else '',
            '### 測定記録' if not hg1 else '',
            *(
                [
                    '    '
                    + json.dumps(
                        {
                            'pending_checks': s['pending_checks'],
                            'nodes': m['layer0_ci'].get('nodes', []),
                            'assumptions': s['assumptions'],
                            'hard_blockers': m['layer0_ci'].get('hard_blockers', []),
                            'plots': m['layer0_ci'].get('review_evidence', {}).get('plots', []),
                            'must_checks': m['layer0_ci'].get('must_checks', []),
                            'coverage': s.get('coverage', []),
                        },
                        ensure_ascii=False,
                    )
                ]
                if not hg1
                else []
            ),
            '<!-- review:records -->',
            '正式な一括受容対象　' + str(m['review_dissent_count'] + m.get('owner_assumption_count', 0)) + '件'
            if hg1
            else ('製造提出不可' if not allowed else '製造提出の審査が可能'),
            '反対意見あり' if hg1 and s.get('review_status', {}).get('recommendation') == 'dissent' else '',
            '    '
            + json.dumps(
                {
                    'blockers': blockers,
                    'waivable_risks': s.get('waivable_risks', []),
                    'actions': s['allowed_actions'],
                    'headline': s['headline_reason'],
                },
                ensure_ascii=False,
            ),
            '原票の「中止」は次の工程に進まない保留操作です。再開の可否はこの操作では決まりません。'
            if not hg1 and 'ABORT_PROJECT' in s['allowed_actions']
            else '',
            '着工を選べる場合も、明示的な受容と署名が必要です。[承認条件](#sec-7)'
            if hg1 and (m['review_dissent_count'] or m.get('owner_assumption_count'))
            else '',
            '### 異議・前提と監査の原票',
            '参照先が存在しても、主張の正しさや証拠の独立性は確認が必要です。',
            '    ' + json.dumps([i['record'] for i in items], ensure_ascii=False),
            '### Evidence Graph　判定の根拠と検証先',
            '    ' + json.dumps(s['evidence_graph'], ensure_ascii=False),
            original.replace('## Appendix. Evidence Manifest', '### 一次記録'),
        ],
    )
    s['reader'] = dict(
        counts=counts,
        status=status,
        alerts=[text(v) for v in attention] + concerns,
        assignments=[{k: r[k] for k in ('ref', 'role', 'active', 'kind')} for r in items],
        warnings=view['warnings'],
    )
    return review_with_appendix('\n\n'.join(body), extra)
