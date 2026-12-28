"""Single human-readable projection. Inputs here cannot modify either formal gate."""

from __future__ import annotations

import json

from prism_core.canonical import digest

from .review_editorial import CATEGORIES, diagram, limits, mapped, table, tasks, text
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
    yield '検査結果は対応する検査の範囲に限ります。要求全体の適合や全条件の測定を保証しません。'


def _differences(view):
    lines = []
    changes = view['changes']
    if changes is None:
        lines.append('対応する前回資料がありません。指摘の解消や再発は判定できません。')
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
    lines.append('個別の記録がないPDK、シミュレータ、モデル、テストベンチの変更有無は未確認です。')
    return lines


def _diff_table(view):
    d = view['diff']
    rows = d['rows'] if d else []
    comments = mapped(view, 'conditions', [r['id'] for r in rows])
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
        yield table(['原記録', '次の担当案', '異議・前提の原文', '設計側の回答', '根拠参照', '原票の状態'], rows)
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
                a.get('status'),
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
        table(['案', '方式', '選択', '性能', '電流', '面積', '拡張性', '検証費用', '理由・制約', '見直す条件'], rows),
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
        lines.append(f'### 図{i}　{label}　{text(spec["id"])}　{text(spec["title"])}')
        if p['status'] == 'missing':
            lines.append('必須図が未提出です。' if spec['required'] else '参考図は未提出です。')
            continue
        fixed = f'hg2_plot_{i:03}.svg'
        lines += [
            _figures(images, [(fixed, '計画の固定軸'), (fixed[:-4] + '_expanded.svg', '全測定点を含む拡張軸')]),
            '軸外の点も判定に含みます。点をつなぐ線は補助線で、途中を測定したことは示しません。',
            table(
                ['確認できた最悪点', '基準', '余裕', '条件', '軸外', '検査'],
                [
                    (
                        str(p['worst']) + ' ' + spec['unit'],
                        str(spec['direction']) + ' ' + str(spec['limit']),
                        str(p['margin']) + ' ' + spec['unit'],
                        f'{p["condition"]} / {spec["x_axis"]} = {p["x"]}',
                        p['outside'],
                        spec['node'] + '.' + spec['check'],
                    )
                ],
            ),
            table(
                ['観測事実', '解釈（補足）', '原因仮説（未検証）', '次の実験案'],
                [
                    (
                        p['status'] + ' · ' + str(p['worst']) + ' ' + spec['unit'],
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
                c.get('status'),
                c.get('note') or '—',
            )
        )
    required = [r for r in view['trace'] if r['spec']['tier'] == 'hard']

    def linked(row):
        return bool(row['results']) and all(x.get('ci') for x in row['results'])

    matched = sum(linked(r) for r in required)
    passed = sum(linked(r) and all(x['status'] == '検査合格' for x in r['results']) for r in required)
    return [
        '### 検証網羅性',
        table(['試験', '実行 / 計画', '有効 / 計画', '合格 / 有効', '不合格', '無効', '判定','照合'], rows),
        '必須仕様ごとの検査記録',
        table(
            ['全登録検査の合格 / 必須仕様', '全登録検査の実行参照あり / 必須仕様'],
            [
                (
                    _ratio(passed, len(required)) if matched == len(required) else '算出不能',
                    _ratio(matched, len(required))
                    if required and any(r['results'] for r in required)
                    else '算出不能',
                )
            ],
        ),
        '要求そのものの合格率・一次証跡の充足率は、対象と測定範囲を照合できない場合は算出不能です。',
        '実行条件と同一回路の確認がない集計を、別の試験の合格根拠に使用しません。',
    ]


def _chapters(view, s, m, items, images):
    graph = s['evidence_graph']
    if view['gate'] == 'HG1':
        yield '構成と選定理由', [*_architecture(view, s, images), *_differences(view)]
        yield (
            '成立性と技術的限界',
            ['設計前の概算・理想条件・対照試験と、実装後の測定を区別してください。', limits(view, graph, images)],
        )
        yield (
            '仕様と検証契約',
            [
                _figures(images, [('hg1_coverage.svg', '検証先の登録。実装後の評価は別途必要です')]),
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
                '面接で除外した事項　' + _list(s.get('owner_exclusions', [])),
            ],
        )
        yield (
            '物理・計算予算',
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
                f'探索の停止率 {s["budget"].get("stop_pct", "未確認")}%。正式な上限、適用範囲、再検証の条件は付録の計画を参照してください。',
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
                '抽出後の乖離や検証器の連続失敗による自動停止は保証されません。',
                '### 対照試験の範囲',
                table(
                    ['対象', '負例で失敗を確認', '確認できず', '記録不足'],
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
            '仕様適合とマージン',
            [
                table(
                    ['対象', '項目', '必須・目標', '基準', '最悪値', '条件', '余裕', '状態'],
                    [
                        (
                            r.get('block'),
                            r.get('name'),
                            {'hard': '必須', 'target': '目標'}.get(r.get('tier'), r.get('tier')),
                            {'min': '≥', 'max': '≤', 'eq': '='}.get(r.get('direction'), str(r.get('direction')))
                            + ' '
                            + str(r.get('limit_str'))
                            + ' '
                            + str(r.get('unit')),
                            r.get('measured_str'),
                            r.get('corner'),
                            r.get('margin_text'),
                            {'Verified': '確認済み', 'Falsified': '不合格'}.get(
                                r.get('claim_status'), r.get('claim_status')
                            ),
                        )
                        for r in graph['tables']['specs']
                    ],
                ),
                _figures(
                    images,
                    [('hg2_margin_dashboard.svg', '仕様と余裕'), ('hg2_uncertainty_regret.svg', '探索中の不確実性')],
                ),
                '### 必須検査の記録',
                table(
                    ['対象', '検査', '規格', '記録値', '判定・確認範囲', 'CI参照'],
                    [
                        (
                            r['contract_id'],
                            r['metric'],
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
        yield '特性グラフと検証網羅性', [*_plots(view, m, images), *_coverage(s, view)]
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
                '抽出段階や測定条件が異なる候補の数値から改善量は算出しません。比較できない条件は再評価が必要です。',
            ],
        )
        bud = s['budget']
        yield (
            '未解決リスクと残予算',
            [
                table(
                    ['残りCPU時間', '試行済み / 上限', '残額（米セント）'],
                    [
                        (
                            bud['remaining_cpu_h'],
                            f'{bud["attempts_used"]} / {bud["attempts_max"]}',
                            bud.get('remaining_usd_cents'),
                        )
                    ],
                ),
                '追加試行には裁定が必要です。'
                if bud['attempts_exhausted']
                else '完遂見込みは実測時間と残りの検証範囲で確認してください。',
                '必要な例外受容　' + (_list(m.get('required_waiver_ids')) or 'なし'),
            ],
        )
    yield (
        '独立レビュー',
        [
            '同じ証拠を参照する複数の意見は、独立した測定を増やしません。回答・解消条件は原票と区別した編集補足です。',
            *(list(_issues(items)) or ['記録された異議はありません。']),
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
        '人間による裁定',
        [
            table(
                ['選択肢', '現在の扱い', '条件・影響'],
                [
                    (
                        a['label'],
                        '選択不可'
                        if not a.get('available')
                        else '追加試行の裁定が必要'
                        if a.get('requires_attempt_override')
                        else '選択可能',
                        a.get('reason'),
                    )
                    for a in s['allowed_actions'].values()
                ],
            ),
            '正式な裁定・署名は外部の承認手順で行います。表示用の担当分類、解釈、未解決事項の受容では必須条件は免除されません。',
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
    status = '審査可能・承認者の判断待ち' if allowed else ('着工保留' if hg1 else '製造提出不可')
    attention = [r.get('summary') or r.get('reason') or r.get('id') for r in s['hard_blockers'] + s['pending_checks']]
    concerns = list(
        dict.fromkeys(
            text(i['note'].get('topic') or i['record'].get('summary') or i['record'].get('description') or i['ref'])
            for i in items
            if i['active']
        )
    )
    reason = text(s['headline_reason']).replace('持ち主の判断', '設計責任者の判断')
    head = [
        f'**{status}**　{reason}',
        '合成例。実チップの測定記録ではありません。' if notes.get('synthetic') is True else '',
        *['* ' + text(r) for r in attention],
        *['* ' + text(w) for w in view['warnings']],
    ]
    if hg1:
        review = s.get('review_status', {})
        hard = [r for r in view['trace'] if r['spec']['tier'] == 'hard']
        targets = [r for r in view['trace'] if r['spec']['tier'] == 'target']
        head.extend(
            [
                '着工前の検査は、実装後の電気特性や規格適合性を保証しません。',
                '検証先の登録　必須 '
                + _ratio(sum(r['registered'] for r in hard), len(hard))
                + '　目標 '
                + _ratio(sum(r['registered'] for r in targets), len(targets)),
                '独立監査　'
                + ('反対意見あり' if review.get('recommendation') == 'dissent' else text(review.get('independent')))
                + '　／　検証器の監査　'
                + ('未要求' if review.get('oracle') == 'not_requested' else text(review.get('oracle'))),
                f'**正式な一括受容対象　{m["review_dissent_count"] + m.get("owner_assumption_count", 0)}件**　'
                f'未解決の重大異議 {m["review_dissent_count"]}件・未確定前提 {m.get("owner_assumption_count", 0)}件。',
            ]
        )
    else:
        for p in m['layer0_ci'].get('review_evidence', {}).get('plots', []):
            if p['status'] == 'fail':
                q = p['spec']
                category = '必須条件' if q['required'] else '参考図・目標'
                head.append(
                    f'**{category}　{text(q["metric"])}**　{text(p["worst"])} {text(q["unit"])}（{text(p["condition"])}）・基準 {text(q["limit"])}・余裕 {text(p["margin"])} {text(q["unit"])}'
                )
        head += [
            f'必須違反 {s["mechanical_blocker_count"]}件・未完了 {len(s["pending_checks"])}件・必要な例外受容 {len(m.get("required_waiver_ids", []))}件。',
            '各試験の実行数　'
            + '　／　'.join(
                text(c.get('test')) + ' ' + _ratio(c.get('executed'), c.get('planned')) for c in s.get('coverage', [])
            )
            if s.get('coverage')
            else '試験の集計なし',
        ]
    head += [
        '### 設計責任者への問い',
        '着工に必要な根拠が揃ったか。どの条件を調べ直すか。'
        if hg1
        else (
            '追加試行を認めるか、開発を中止するか。'
            if s['budget']['attempts_exhausted'] and not allowed
            else '製造提出の条件と残っているリスクを確認してください。'
        ),
    ]
    for item in items:
        note = item['note']
        if item['active'] and item['kind'] == 'decide':
            timing = {'now': '今回', 'later': '追加確認後'}.get(str(note.get('timing')), '時期未確認')
            head.append(
                '* '
                + timing
                + '（編集案）　'
                + text(note.get('question') or item['record'].get('summary') or item['ref'])
            )
    if items:
        head += [
            '### 次の作業を担当する区分（編集案）',
            table(list(CATEGORIES.values()), [[str(v) + '件' for v in counts.values()]]),
            '担当の割当は正式な受容範囲を変更しません。',
        ]
    if concerns:
        head += ['### 確認が必要な論点']
        by_topic: dict = {}
        source_rows = []
        for i in items:
            if not i['active']:
                continue
            note, record = i['note'], i['record']
            topic = text(note.get('topic') or i['ref'])
            concern = text(record.get('summary') or record.get('description'))
            if note.get('concern'):
                source_rows.append([i['ref'], i['role'], concern])
                concern = '編集補足　' + text(note['concern'])
            by_topic.setdefault(topic, []).append(concern)
        head.append(
            table(
                ['論点', '残る懸念（回答は独立レビューを参照）'],
                [(topic, ' ／ '.join(dict.fromkeys(reasons))) for topic, reasons in by_topic.items()],
            )
        )
        if source_rows:
            head += [
                '<!-- ORIGINAL_ROWS_START -->',
                table(['識別子', '担当', '原票に記録された懸念'], source_rows),
                '<!-- ORIGINAL_ROWS_END -->',
            ]
    head += ['### 前回の審査からの変更', changes[0]]
    if view['changes']:
        head.append(table(['前回と異なる対象', '主な変更'], [(c['name'], c['status']) for c in view['changes'][:5]]))
        if len(view['changes']) > 5:
            head.append('残り' + str(len(view['changes']) - 5) + '件は監査用の付録に掲載しています。')
        head.append('再確認候補　' + '、'.join(dict.fromkeys(c['group'] for c in view['changes'])))
    if diff:
        head.append(
            f'別途、基準コミットからの条件緩和が{len(view["diff"]["rows"])}件あります。全件は監査用の付録にあります。'
        )
    body = [_joined(f'# {gate}　{text(m["project"])}\n\n## 0. 判断事項と前回差分', head)]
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
            diff,
            '### 独立した原記録と検証詳細',
            '補足は審査専用です。参照の一致は主張の妥当性や証拠の独立性を保証しません。',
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
