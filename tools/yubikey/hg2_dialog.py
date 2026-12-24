"""Native HG2 review for one verified pipe session. No file input and no independent launch mode."""
from datetime import datetime, timezone
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from prism_core import hg2
from prism_core.canonical import digest
from prism_core.dac import WATCHLIST

LABELS = {'Ship': '出荷を承認', 'NextEpoch': '次の Epoch へ', 'Hold': '保留', 'Reject': '差し戻し',
          'EarlyPivot': '早期に再設計'}
EFFECTS = {'Ship': '出荷の意思を記録します。送信は行いません。提出直前の再検査が必要です。',
           'NextEpoch': '次の Epoch への移行を選びます。出荷できません。',
           'EarlyPivot': '反例と未評価範囲を確認し、次の Epoch への移行を選びます。出荷できません。',
           'Reject': '差し戻しを記録します。出荷できません。', 'Hold': '保留を記録します。出荷できません。'}
METRICS = {'min_step_uv': '最小ステップ (µV)', 'max_error_uv': '最大誤差 (µV)',
           'max_drift_uv': '最大ドリフト (µV)', 'max_static_na': '静止電流 (nA)',
           'max_path_na': '経路ピーク (nA)', 'path_abs_peak_na': '経路ピーク (nA)',
           'supply_abs_peak_na': '電源ピーク (nA)', 'static_nw': '静止電力 (nW)'}


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def point(case):
    return f'{case[0]} / {case[1]} mV / {case[2]} °C'


def join(items):
    return '、'.join(items) if items else 'なし'


def highlights(brief):
    """Show the signed worst-case budget margins first, without applying nominal-only limits to PVT."""
    if brief['electrical'] is None:
        return ['全タイルの測定がありません。電気特性と予算は未評価です。']
    budget, worst = brief['budget'], brief['worst']
    lines = ['全条件での最小予算残量    W_dac']
    for key, name in (('static_na', 'max_static_na'), ('static_nw', 'static_nw')):
        item = budget['allocation'][key]
        case, *ties = worst[name]['cases']
        extra = f'  ほか {len(ties)} 条件' if ties else ''
        lines.append(f"  {METRICS[name]}    {item['remaining_floor']:+,}    {point(case)}{extra}")
    area = budget['area_um2']['allocation']['remaining_floor']
    lines.append(f'  実効面積 (µm²)    {area:+,}')
    lines.append('公称条件の余裕    ' + point(brief['electrical']['nominal']))
    for key, value in brief['electrical']['margins'].items():
        lines.append(f'  {METRICS[key]}    {value:+,}')
    return lines


def electrical(brief):
    data = brief['electrical']
    if data is None:
        return highlights(brief)
    rows = [f"出力 NMOS 幅    {data['driver_n_um']} µm"]
    budget = brief['budget']
    rows.extend(['', '予算    ' + budget['status'] + '    使用量 / 残量'])
    for key, label in (('allocation', 'W_dac'), ('reserve', '予備'), ('total', '全体')):
        for axis, item in {'面積 (µm²)': budget['area_um2'][key],
                           **{METRICS['max_static_na' if k == 'static_na' else k]: v
                              for k, v in budget.get(key, {}).items()}}.items():
            rows.append(f"  {label}    {axis}    {item['used_ceil']:,} / {item['remaining_floor']:+,}")
    rows.append('予算超過    ' + join(budget['excess']))
    rows.extend(['', '全条件の失敗'])
    rows.extend(point(f['case']) + '    ' + join(f['reasons']) for f in data['failures'])
    if not data['failures']:
        rows.append('なし')
    rows.extend(['', '全条件の最悪値    公称限定の閾値は公称条件にのみ適用'])
    for name, item in brief['worst'].items():
        rows.append(f"{METRICS[name]}    {item['value']:,}")
        rows.append('  ' + join([point(c) for c in item['cases']]))
    return rows


def sections(card):
    """Plain text only. All choices, checks and numeric outcomes come from the bound brief."""
    hg2.validate_card(card)
    brief = card['brief']
    candidate, live = brief['candidate'], brief['live']
    target, files, ci = candidate['target'], candidate['files'], live['ci']
    rows = highlights(brief) + ['', '提出を止めている項目    ' + join(brief['blockers']),
            '検査失敗    ' + join(brief['failed']), '未評価    ' + join(brief['missing'])]
    limit = hg2.pivot_limit(brief)
    if limit is not None:
        cases = [item if isinstance(item, str) else point(item) for item in limit['cases']]
        rows += ['この候補で上限を超えた検査    ' + live['infeasible']['check'],
                 f"  {limit['metric']}    {limit['worst']} {limit['unit']} > 上限 {limit['maximum']} {limit['unit']}",
                 '  該当条件    ' + join(cases),
                 '早期再設計の反例    ' + live['infeasible']['evidence_sha256'],
                 '反例で未評価の範囲    ' + join(live['infeasible']['unassessed'])]
    rows += ['', '審査開始    ' + stamp(card['displayed_at']), '受付開始    ' + stamp(target['opens_at']),
             '締切（この時刻を含まない）    ' + stamp(target['deadline']),
             f"提出元    {target['submission']['repo']}    ID {target['submission']['repo_id']}",
             f"提出物の生成 run    {candidate['artifact_run']}"]
    origin = brief['origin_audit']
    if origin is not None:
        rows += [f"生成元照合    試行 {origin['attempt']}    成果物 ID {origin['artifact_id']}    {origin['size']} bytes",
                 f"生成ジョブ {origin['jobs']['gds']}    事前検査ジョブ {origin['jobs']['precheck']}"]
    else:
        rows.append('生成元照合    合格未確認')
    if ci is None:
        rows.append('独立 CI    未取得')
    else:
        audit = ci['audit']
        rows += [f"独立 CI    run {ci['run']}    試行 {ci['attempt']}    {ci['conclusion']}",
                 f"照会した最新の run と試行    {live['latest']}",
                 f"ワークフロー ID {audit['workflow_id']}    実行番号 {audit['run_number']}",
                 f"再測定ジョブ {audit['job_id']}    runner {audit['runner_id']}    照合ジョブ {audit['receipt_job_id']}"]
    if 'target_changed' in brief['blockers']:
        current = live['target']
        changed = [key for key in target if not isinstance(current, dict) or target[key] != current.get(key)]
        rows += ['受付便の再照合で不一致    ' + (join(changed) if changed else '対象の形式が異なります')]
    rows += [''] + [f"{k}    {row['status']}    {join(row['reasons']) if row['reasons'] else ''}"
                    for k, row in brief['nodes'].items()]
    source = brief['source_audit']
    if source is not None:
        rows += [f"HG1 後の設計変更 {source['changes']} 件    うちマージ {source['merges']} 件"
                 f"    保護入力 {source['protected_files']} ファイル"]
    test = brief['test_audit']
    digital, analog = test['digital'], test['full_tile']
    rows += ['', 'Verilog    ' + (f"{digital['verilog']}    接地 {digital['grounded_bits']} bit" if digital else '合格未確認'),
             '全タイル電気検査    ' + (f"{analog['electrical_screen']}    {analog['cases']} 条件" if analog else '未評価')]
    precheck = brief['precheck_audit']
    if precheck is not None:
        geometry = precheck['geometry']
        rows += [f"Tiny Tapeout    GDS・OASIS 各 {precheck['checks_per_stream']} 項目合格",
                 f"形状・ラベル一致    {geometry['labels']} ラベル    {geometry['layers']} 層"
                 f"    KLayout DB {geometry['klayout_db']}",
                 'タイル内のクリア領域を照合済み。チップ全体の密度は別検査。']
    mask = brief['mask']
    if mask is not None:
        rows += [f"最終 GDS    Magic {mask['magic']}    {mask['drc_style']}",
                 f"再抽出時の DRC 違反 {mask['drc_errors']} 件    アンテナ違反 {mask['antenna_errors']} 件"
                 f"    接地出力 {mask['grounded_outputs']} 本"]
    lvs = brief['lvs_audit']
    if lvs is not None:
        rows.append(f"独立 LVS    コア・タイル照合済み    NMOS 幅 {lvs['driver_n_um']} µm")
    review = brief['review']
    rows.append('独立監査    ' + (review['audit']['verdict'] if review else '未評価'))
    checks = []
    for key in WATCHLIST:
        risk = brief['watchlist'][key]
        status = '未評価' if risk['status'] == 'Unverified' else risk['status']
        checks += [f'watch.{key}    {status}', '  必要な検査    ' + join(risk['requires'])]
        if risk['failed']:
            checks.append('  不合格    ' + join(risk['failed']))
        if risk['missing']:
            checks.append('  未評価    ' + join(risk['missing']))
    checks += ['', '各検査の根拠']
    for name in (*hg2.REQUIRED, 'tile_pvt', 'tile_area', 'qualified_shuttle'):
        evidence = brief['checks'].get(name)
        checks += [name + '    ' + (evidence['result'] if evidence else '未評価')]
        if evidence:
            checks.append('  ' + evidence['evidence_sha256'])
        measurement = brief['risk_measurements'].get(name)
        if measurement:
            checks += [f"  {measurement['metric']}    最悪値 / 上限    {measurement['worst']} / {measurement['maximum']} {measurement['unit']}",
                       '  最悪条件    ' + join(measurement['cases'])]
    pins = ['設計コミット    ' + candidate['head'], '提出元コミット    ' + candidate['artifact_head'],
            '提出ワークフロー    ' + target['submission']['caller_sha256']]
    if origin is not None:
        pins += ['提出元ツリー    ' + origin['tree'], '提出元 7 ファイル    ' + origin['sources_sha256'],
                 f"ワークフロー ID {origin['workflow_id']}    実行番号 {origin['run_number']}"]
    pins += ['生成物とテストの SHA-256']
    pins += [f'  {k}    {files[k]}' for k in hg2.FILES]
    if source is not None:
        pins += ['', 'HG1 と設計履歴'] + [f'  {k}    {source[k]}' for k in (
            'base_sha', 'request_head', 'hg1_merged_sha', 'request_sha256', 'contract_sha256',
            'history_sha256', 'recipe_sha256')]
    if precheck is not None:
        pins += ['', '両形式の事前検査'] + [f'  {k}    {precheck[k]}' for k in (
            'def_sha256', 'converter_sha256', 'evidence_sha256')]
    if mask is not None:
        pins += ['', '最終 GDS の再抽出'] + [f'  {k}    {mask[k]}' for k in ('technology', 'pdk', 'extract_sha256')]
    if lvs is not None:
        pins += ['', '独立 LVS の照合対象'] + [f'  {k}    {v}' for k, v in sorted(lvs.items())]
    pins += ['', '便・枠・公開条件'] + [f'  {k}    {target[k]}' for k in (
        'template_sha', 'action_sha', 'tools_sha', 'pdk_sha', 'slot_sha256', 'terms_sha256')]
    pins += ['', '審査の固定値'] + [f'  {k}    {candidate[k]}' for k in (
        'engine_sha', 'ci_sha', 'lock_sha256', 'freeze_sha256', 'design_sha256', 'tile_sha256')]
    if ci is not None:
        pins += ['独立 CI の設計    ' + ci['head'], '独立 CI の結果    ' + ci['result_sha256'],
                 '独立 CI の実行記録    ' + ci['audit']['execution_sha256']]
    pins += ['審査対象    ' + brief['subject_sha256'], '判定結果    ' + brief['result_sha256'],
             '本人登録の指紋    ' + card['fingerprint'], '今回の確認画面    ' + digest(card)]
    tabs = [('判定と未解決事項', rows), ('電気特性と予算', electrical(brief)),
            ('Watchlist と検査証跡', checks), ('提出物と固定値', pins)]
    if review is not None:
        audit = review['audit']
        execution = review['execution']
        comments = ['判定    ' + audit['verdict'], '審査モデル    ' + execution['model'],
                    'Pi セッション    ' + execution['session'], 'Pi 実行    ' + execution['run'],
                    '監査依頼    ' + execution['request_sha256'], '実行記録    ' + execution['records_sha256'],
                    '現在の測定    ' + brief['review_facts_sha256'],
                    '監査時の測定    ' + review['facts_sha256'], '', '以下は Reviewer の記述です。']
        comments.extend(f"{axis}    {value}" for axis, value in sorted(audit['axes'].items()))
        comments += ['', '反証シナリオ', *audit['falsification_scenarios'], '', '未確認の盲点',
                     *audit['unverified_blind_spots'], '', '追加検査の提案', audit['assertion_candidate']]
        tabs.append(('独立監査', comments))
    notes = brief['rationale']
    if notes is not None:
        comments = ['以下は設計者の説明です。機械判定には使用しません。', '', '採用理由', notes['selected'], '', '却下案と理由']
        comments.extend(f'{i}. {text}' for i, text in enumerate(notes['alternatives'], 1))
        tabs.append(('設計者の説明', comments))
    return tabs


def summary(card, answer):
    c = card['brief']['candidate']
    f = c['files']
    d = answer['decision']
    return [f"{LABELS[d]}    /    {d}", EFFECTS[d],
            f"{c['repo']}    ID {c['repo_id']}    Epoch {c['epoch']}    {c['target']['shuttle']}",
            '設計    ' + c['head'], 'GDS    ' + f['gds'], '提出 ZIP    ' + f['archive'],
            'テスト ZIP    ' + f['test'], '確認画面    ' + digest(card), '', '記録する理由', answer['reason'] or '（未記入）']


class Dialog:
    """No default vote. Confirmation freezes the exact text until the user goes back or signs."""

    def __init__(self, root, card):
        import tkinter as tk
        from tkinter import ttk

        pages = sections(card)
        self.card = card
        self.pending = self.result = None
        self.done = tk.BooleanVar(root, False)
        self.choice = tk.StringVar(root, '')
        self.error = tk.StringVar(root, '')
        c = card['brief']['candidate']
        root.title('PRISM   /   HG2   /   Strict')
        width = min(940, max(680, root.winfo_screenwidth()-80))
        height = min(760, max(570, root.winfo_screenheight()-110))
        root.geometry(f'{width}x{height}')
        root.minsize(680, 570)
        root.configure(bg='#f1f5f6')
        root.protocol('WM_DELETE_WINDOW', self.cancel)
        root.bind('<Escape>', lambda _: self.cancel())
        panel = tk.Frame(root, bg='#f1f5f6', padx=20, pady=15)
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(3, weight=1)

        def label(row, text, size, color):
            tk.Label(panel, text=text, bg='#f1f5f6', fg=color, anchor='w', justify='left',
                     font=('Yu Gothic UI', size, 'bold')).grid(row=row, column=0, sticky='ew', pady=2)

        ready = card['brief']['can_tapeout']
        label(0, f"PRISM    /    HG2 STRICT      •      {card['approver']}      •      {c['target']['shuttle']}",
              11, '#116251')
        label(1, '出荷判断が可能です。署名だけでは送信されません。' if ready else '出荷できません。未解決事項を確認してください。',
              16, '#164635' if ready else '#914509')
        label(2, f"{c['repo']}    ID {c['repo_id']}    Epoch {c['epoch']}", 11, '#20374b')
        self.tabs = ttk.Notebook(panel)
        self.tabs.grid(row=3, column=0, sticky='nsew', pady=9)

        def document(parent):
            area = tk.Text(parent, state='disabled', wrap='char', height=8, width=40, padx=12, pady=10,
                           font=('Yu Gothic UI', 10), bg='white', fg='#132d42', relief='flat', spacing3=4)
            scroll = ttk.Scrollbar(parent, command=area.yview)
            area.configure(yscrollcommand=scroll.set)
            scroll.pack(side='right', fill='y')
            area.pack(fill='both', expand=True)
            return area

        self.views = []
        for name, lines in pages:
            frame = ttk.Frame(self.tabs)
            self.tabs.add(frame, text='  '+name+'  ')
            area = document(frame)
            self.populate(area, lines)
            self.views.append(area)
        self.controls = tk.Frame(panel, bg='#f1f5f6')
        self.controls.grid(row=4, column=0, sticky='ew')
        for name in card['choices']:
            ttk.Radiobutton(self.controls, variable=self.choice, value=name, text=LABELS[name]).pack(side='left', padx=7)
        self.reason = tk.Text(panel, height=3, width=40, font=('Yu Gothic UI', 10), undo=False, wrap='char')
        self.reason.grid(row=6, column=0, sticky='ew')
        self.hint = ttk.Label(panel, text='理由    差し戻し・早期再設計は必須    /    2,048 文字以内')
        self.hint.grid(row=5, column=0, sticky='w', pady=(8, 2))
        self.confirm = ttk.Frame(panel)
        self.confirm.grid(row=3, column=0, sticky='nsew', pady=9)
        self.review = document(self.confirm)
        self.confirm.grid_remove()
        footer = ttk.Frame(panel)
        footer.grid(row=7, column=0, sticky='ew', pady=(9, 0))
        self.stop = ttk.Button(footer, text='中止', command=self.cancel)
        self.stop.pack(side='left')
        self.proceed = ttk.Button(footer, text='回答を確認', command=self.advance)
        self.proceed.pack(side='right')
        self.back = ttk.Button(footer, text='戻る', command=self.edit)
        self.sign = ttk.Button(footer, text='YubiKey で記録', command=self.submit)
        ttk.Label(footer, textvariable=self.error, foreground='#9d381c').pack(side='left', padx=8)

    @staticmethod
    def populate(area, lines):
        area.configure(state='normal')
        area.delete('1.0', 'end')
        area.insert('1.0', '\n'.join(lines))
        area.configure(state='disabled')
        area.yview_moveto(0)

    def advance(self):
        if self.pending is not None or self.done.get():
            return
        answer = {'decision': self.choice.get(), 'reason': self.reason.get('1.0', 'end-1c')}
        try:
            hg2.card_challenge(self.card, self.card['displayed_at'], dict(answer, card_sha256=digest(self.card)))
        except ValueError:
            self.error.set('選択と理由を確認してください。制御文字は使えません。')
            return
        self.error.set('')
        self.pending = answer
        self.populate(self.review, summary(self.card, answer))
        for widget in (self.tabs, self.controls, self.hint, self.reason):
            widget.grid_remove()
        self.confirm.grid()
        self.proceed.pack_forget()
        self.back.pack(side='right', padx=6)
        self.sign.pack(side='right', padx=8)
        self.back.focus_set()

    def submit(self):
        if self.pending is not None and not self.done.get():
            self.result = self.pending
            self.done.set(True)

    def edit(self):
        self.pending = None
        self.confirm.grid_remove()
        self.back.pack_forget()
        self.sign.pack_forget()
        self.proceed.pack(side='right')
        for widget in (self.tabs, self.controls, self.hint, self.reason):
            widget.grid()

    def cancel(self):
        self.result = None
        self.done.set(True)

    def ask(self):
        timeout = self.proceed.after(600000, self.cancel)
        self.proceed.wait_variable(self.done)
        self.proceed.after_cancel(timeout)
        self.proceed.configure(state='disabled')
        self.back.configure(state='disabled')
        self.sign.configure(state='disabled')
        self.stop.configure(state='disabled')
        if self.result is not None:
            self.error.set('対象を再照合中です。PIN は Windows セキュリティにだけ入力してください。')
        return self.result

    def finish(self, result):
        import tkinter as tk

        if result is None:
            self.error.set('記録を確認できません。再試行前に Gatekeeper の最新記録を確認してください。')
        else:
            self.error.set('提出物は送信していません。')
            self.populate(self.review, ['判断を記録しました。', LABELS[result[0]] + '    /    ' + result[0],
                                        '記録 SHA-256', result[1], '', EFFECTS[result[0]]])
        closed = tk.BooleanVar(self.stop, False)
        self.stop.configure(state='normal', text='閉じる', command=lambda: closed.set(True))
        root = self.stop.winfo_toplevel()
        root.protocol('WM_DELETE_WINDOW', self.stop.invoke)
        root.bind('<Escape>', lambda _: self.stop.invoke())
        self.stop.wait_variable(closed)


def windows_review(proc, pin):
    """Use only with a protected, already-started Gatekeeper child. No discovery or shell invocation."""
    import windows
    import hg2_link
    import hg2_session

    root = windows.application()
    root.withdraw()
    handle = root.winfo_id()
    events: Queue[tuple] = Queue()
    replies: Queue = Queue()

    def choose(card):
        brief = card['brief']
        hg2_session.check_candidate(pin, brief['candidate'], brief['subject_sha256'])
        events.put(('card', card))
        return replies.get(timeout=610)

    def authenticate(options):
        events.put(('status', 'Windows セキュリティで登録済みの YubiKey を使用してください。'))
        client = windows.WindowsClient(windows.DefaultClientDataCollector('https://' + options.rp_id), handle=handle)
        assertion = client.get_assertion(options).get_response(0)
        events.put(('status', 'Gatekeeper で署名と対象を再照合しています…'))
        return assertion

    def work():
        try:
            result = hg2_link.interact(proc.stdout, proc.stdin, pin['repo'], pin['repo_id'], choose, authenticate)
            if proc.wait(timeout=10) != 0 or proc.stdout.read(1):
                raise ValueError('incomplete HG2 verification')
            events.put(('done', result))
        except Exception:
            # Never expose an assertion or SDK/bridge exception text to the UI.
            events.put(('error', None))

    try:
        worker = Thread(target=work, daemon=True)
        worker.start()
        ui = None
        deadline = monotonic()+300
        while True:
            try:
                kind, data = events.get_nowait()
            except Empty:
                if monotonic() > deadline:
                    if ui is not None:
                        ui.finish(None)
                    raise TimeoutError('HG2 verification timeout')
                root.update()
                root.after(40)
                continue
            if kind == 'card':
                ui = Dialog(root, data)
                root.deiconify()
                answer = ui.ask()
                deadline = monotonic()+300
                replies.put(answer)
                if answer is None:
                    raise ValueError('HG2 cancelled')
                root.protocol('WM_DELETE_WINDOW', lambda: None)
                root.unbind('<Escape>')
            elif kind == 'status' and ui is not None:
                ui.error.set(data)
            else:
                if ui is not None:
                    ui.finish(data)
                if kind != 'done':
                    raise ValueError('HG2 recording not confirmed')
                return data
    finally:
        root.destroy()
