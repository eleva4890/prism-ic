"""User-launched Windows HG1 registration and confirmation. No browser, listener or ballot files."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread, Timer
import tkinter as tk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import windows
from fido2.webauthn import PublicKeyCredentialRequestOptions

RP = 'prism-hg1.invalid'
TAGS = ('Reject理由', '追加制約', '方針ヒント')
TITLES = {'Register': 'YubiKey を登録', 'Approve': '承認の回答を確認', 'Reject': '差し戻しの回答を確認',
          'Revoke': '記録済みの承認を取り消す'}
BUTTONS = {'Register': '登録を開始', 'Approve': '承認を記録', 'Reject': '差し戻しを記録', 'Revoke': '承認を取り消す'}
OUTCOMES = {'Approve': ('approved_pending_merge', '承認を記録しました。手動マージ待ちです。'),
            'Reject': ('rejected', '差し戻しと 3 項目を記録しました。'),
            'Revoke': ('revoked', '承認の取消を記録しました。作業許可は失効しました。')}
ERRORS = {**windows.ERRORS, 'cancelled': '中止しました。',
          'expected_cancel': '署名を受け取ったため中断試験を停止しました。署名は記録していません。',
          'save': '受入結果を保存できませんでした。保存先の空き容量と権限を確認してください。',
          'verification':
          '登録、Pi 原本、固定版、CI または署名・記録を確認できませんでした。'}


def device_assertion(proc, handle, card, progress, *, key_id=None):
    client = windows.WindowsClient(windows.DefaultClientDataCollector('https://' + RP), handle=handle)
    if card['action'] == 'Register':
        options = windows.creation(windows.receive(proc, 'register')['options'], rp=RP)
        if options.user.name != card['approver']:
            raise windows.Stopped('message')
        progress('Windows セキュリティで外付けキーを登録してください。')
        registration = client.make_credential(options)
        windows.send(proc, registration)
        key_id = registration.raw_id
    get = windows.receive(proc, 'authenticate')['options']
    if key_id is None:
        credential, = PublicKeyCredentialRequestOptions.from_dict(get).allow_credentials or []
        key_id = credential.id
    options = windows.assertion(get, key_id, rp=RP)
    progress('登録した YubiKey で本人確認してください。PIN は Windows セキュリティにだけ入力します。')
    return key_id, client.get_assertion(options).get_response(0)


def interact(proc, handle, ask, progress, *, registering, revoking=False):
    card = windows.receive(proc, 'confirm')['card']
    action = card['action']
    if action not in TITLES or registering != (action == 'Register') or revoking != (action == 'Revoke'):
        raise windows.Stopped('message')
    answer = ask(card)
    if answer is None:
        raise windows.Stopped('cancelled')
    acceptance = answer.pop('accept_review_dissent', None)
    windows.send(proc, {'confirm': True, 'feedback': answer,
                        **({'accept_review_dissent': acceptance} if acceptance else {})})
    _, assertion = device_assertion(proc, handle, card, progress)
    windows.send(proc, assertion)
    progress('WSL で署名と対象を照合しています…')
    result = windows.receive(proc, 'done')['result']
    if proc.wait(timeout=10) != 0:
        raise windows.Stopped('bridge')
    if registering:
        if (result.get('approval_mode') != 'strict' or result['status'] != 'registered' or result['repo'] != card['repository']
                or result['repo_id'] != card['repository_id']):
            raise windows.Stopped('message')
        return '登録完了　' + result['fingerprint']
    status, message = OUTCOMES[action]
    if result != {'status': status, 'subject_sha256': card['subject_sha256'], 'sequence': card['sequence'],
                  'approval_mode': 'strict', 'decision_recorded': True, 'work_released': False, 'can_merge': False, 'can_tapeout': False}:
        raise windows.Stopped('message')
    return f"記録番号 {card['sequence']}　{message}"


@contextmanager
def wsl_process(python, script, args, timeout):
    if not PurePosixPath(python).is_absolute() or not windows.WindowsClient.is_available():
        raise windows.Stopped('windows')
    wsl = Path(os.environ['SystemRoot']) / 'System32' / 'wsl.exe'
    if script in ('tools/yubikey/acceptance.py', 'tools/yubikey/test_acceptance.py'):
        # The acceptance checkout is local to the distro. Never retry on the developer's distro.
        target = windows.wsl_target('/opt/prism-acceptance')
    elif script == 'tools/yubikey/bridge.py' and python == windows.GATE_PYTHON:
        target = windows.wsl_target(windows.GATE_ENGINE)
    else:
        raise windows.Stopped('bridge')
    cmd = [str(wsl), *target, python, '-I', '-B', script, *args]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=windows.NO_WINDOW) as proc:
        if proc.stdin is None or proc.stdout is None:
            raise windows.Stopped('bridge')
        timer = Timer(timeout, proc.kill)
        timer.start()
        try:
            yield proc
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


def session(python, args, handle=None, ask=None, progress=None):
    check = args == ['--check']
    with wsl_process(python, 'tools/yubikey/bridge.py', args, 30 if check else 1200) as proc:
        if check:
            status = windows.receive(proc, 'ready')
            if status != {'step': 'ready', 'rp': RP, 'hardware_tested': False} or proc.wait(timeout=10):
                raise windows.Stopped('bridge')
            return status
        return interact(proc, handle, ask, progress, registering='--register' in args, revoking='--revoke' in args)


def describe(card):
    parts = [f"{card['repository']}   ·   ID {card['repository_id']}   ·   {card['approver']}"]
    if card['action'] == 'Register':
        parts.append('裁定は Gatekeeper のローカル台帳に記録します。古い状態を復元すると取消が失われる場合があります。')
        parts.append('このリポジトリ用の資格情報を新規登録します。既存の登録は上書きできません。'
                     '\nWindows で外付けのセキュリティ キーを選び、登録と本人確認の 2 回の操作を行います。')
    else:
        issued = datetime.fromtimestamp(card['issued_at'], timezone.utc).astimezone()
        parts.extend([f"PR #{card['pr']}   ·   CI {card['run_id']} / 試行 {card['attempt']}   ·   監査 {card['review']}",
                      f"操作   {card['action']}   ·   記録番号 {card['sequence']}   ·   Pi 原本 {issued:%Y-%m-%d %H:%M %Z}",
                      '凍結後の作業範囲   ' + ', '.join(card['work']), card['context'],
                      '未解決の確認項目   ' + ', '.join(card['watchlist'])])
        if card['action'] == 'Revoke':
            parts.append('取り消す承認の SHA-256   ' + card['previous'])
        for label, key in (('Base', 'base_sha'), ('Head', 'head_sha'), ('Test merge', 'merge_sha'),
                           ('Engine', 'engine_sha'), ('CI', 'ci_sha'), ('Pi run', 'checkpoint'),
                           ('対象 SHA-256', 'subject_sha256'), ('資格情報の指紋', 'fingerprint')):
            parts.append(label + '   ' + card[key])
    if card.get('review_dissent'):
        parts.append('重大異議と再評価（未受容対象 ' + str(card['review_dissent_count']) + '件）')
        parts.extend(json.dumps(row, ensure_ascii=False, indent=2) for row in card['review_dissent'])
        parts.append('異議一覧 SHA-256   ' + card['review_dissent_sha256'])
    if card.get('owner_assumptions'):
        parts.append('持ち主の判断が必要な前提 ' + str(card['owner_assumption_count']) + '件（予算変更を含みません）')
        parts.extend(json.dumps(row, ensure_ascii=False, indent=2) for row in card['owner_assumptions'])
        parts.append('一括裁定 SHA-256   ' + card['review_acceptance_sha256'])
    return '\n\n'.join(parts)


def window(python, args, *, check=False):
    def run(handle, ask, progress):
        return session(python, args, handle, ask, progress)
    card_window(run, check=check)


def card_window(run, *, check=False, test_view=None):
    root = windows.application()
    if check:
        root.withdraw()
    root.title('PRISM  /  HG1 実機受入テスト  /  WSL PRISM' if test_view else 'PRISM  /  HG1  /  Strict')
    root.configure(bg='#eff4f5')
    root.geometry('740x680')
    root.minsize(580, 540)
    events: Queue[tuple] = Queue()
    answers: Queue = Queue()
    frame = tk.Frame(root, bg='white', padx=22, pady=16)
    frame.pack(padx=14, pady=14, fill='both', expand=True)

    def label(text, size, color):
        item = tk.Label(frame, text=text, font=('Yu Gothic UI', size, 'bold'), bg='white', fg=color,
                        justify='left', anchor='w', wraplength=625)
        item.pack(fill='x', pady=(0, 6))
        return item

    label(('PRISM    /    HG1  実機受入テスト    •    ' if test_view else 'PRISM    /    HG1 STRICT    •    ') + RP,
          10, '#006c59')
    title = label('確認対象を照合しています…', 17, '#182f43')
    label('隔離試験専用　実チップと運用台帳は変更しません。データは PC 内に留まります。' if test_view else
          '署名と再照合が成功すると記録します。マージ、凍結、提出は行いません。', 10, '#944619')
    buttons = tk.Frame(frame, bg='white')
    buttons.pack(side='bottom', fill='x')
    status = label('', 10, '#006c59')
    feedback = tk.Frame(frame, bg='white')
    inputs = {}
    for index, tag in enumerate(TAGS):
        tk.Label(feedback, text=tag, font=('Yu Gothic UI', 10), bg='white').grid(row=index, column=0, sticky='w')
        entry = tk.Entry(feedback, font=('Yu Gothic UI', 11))
        entry.grid(row=index, column=1, sticky='ew', pady=3)
        inputs[tag] = entry
    feedback.columnconfigure(1, weight=1)
    body = tk.Frame(frame, bg='white')
    body.pack(fill='both', expand=True, pady=10)
    scroll = tk.Scrollbar(body)
    scroll.pack(side='right', fill='y')
    details = tk.Text(body, font=('Yu Gothic UI', 10), fg='#193443', bg='#f2f6f7', relief='flat',
                      wrap='char', padx=12, pady=8, state='disabled', yscrollcommand=scroll.set)
    details.pack(fill='both', expand=True)
    scroll.config(command=details.yview)
    root.update_idletasks()
    handle = int(str(root.wm_frame()), 0)

    def show(card):
        action = card['action']
        if test_view:
            heading, button, tip, text = test_view(card)
        else:
            heading, button = TITLES[action], BUTTONS[action]
            tip, text = '内容と対象を確認してから、下のボタンを押してください。', describe(card)
        title.config(text=heading)
        details.config(state='normal')
        details.delete('1.0', 'end')
        details.insert('1.0', text)
        details.yview_moveto(0)
        details.config(state='disabled')
        feedback.pack_forget()
        if action == 'Reject':
            for entry in inputs.values():
                entry.config(state='normal')
            feedback.pack(side='bottom', fill='x', before=body)
        status.config(text=tip)
        close.config(state='normal')
        root.protocol('WM_DELETE_WINDOW', cancel)
        accept = None
        if action == 'Approve':
            if card.get('owner_assumption_count'):
                accept = card['review_acceptance_sha256']
            elif card.get('review_dissent_count'):
                accept = card['review_dissent_sha256']
        label = '異議・前提を一括受容して承認' if card.get('owner_assumption_count') else '重大異議を一括受容して承認'
        start.config(state='normal', text=label if accept else button,
                     command=lambda: submit(action, accept))

    def submit(action, accept=None):
        data = {key: entry.get().strip() for key, entry in inputs.items()} if action == 'Reject' else {}
        if any(not value or len(value) > 320 or not value.isprintable() or '[' in value or ']' in value
               for value in data.values()):
            status.config(text='差し戻しの 3 項目を各 1～320 文字で入力してください。角括弧は使えません。')
            return
        for entry in inputs.values():
            entry.config(state='disabled')
        start.config(state='disabled')
        close.config(state='disabled')
        root.protocol('WM_DELETE_WINDOW', lambda: None)
        if accept:
            data['accept_review_dissent'] = accept
        answers.put(data)

    def cancel():
        start.config(state='disabled')
        close.config(state='disabled')
        status.config(text='中止しています…')
        answers.put(None)

    def ask(card):
        events.put(('card', card))
        return answers.get(timeout=300)

    def work():
        try:
            message = run(handle, ask, lambda msg: events.put(('progress', msg)))
            events.put(('done', message))
        except windows.Stopped as exc:
            events.put(('error', ERRORS.get(str(exc), ERRORS['verification'])))
        except windows.ClientError:
            events.put(('error', ERRORS['windows']))
        except Exception:
            events.put(('error', ERRORS['bridge']))

    def poll():
        try:
            kind, value = events.get_nowait()
        except Empty:
            root.after(80, poll)
            return
        if kind == 'card':
            show(value)
            if not answers.empty():
                start.config(state='disabled')
        elif kind == 'progress':
            status.config(text=value)
        else:
            start.pack_forget()
            if test_view:
                feedback.pack_forget()
                title.config(text='実機受入 合格' if kind == 'done' else '実機受入 未完了')
                details.config(state='normal')
                details.delete('1.0', 'end')
                details.insert('1.0', '一時 Git 専用の試験です。運用登録、正式な HG1 や提出には使用できません。')
                details.config(state='disabled')
            if kind == 'error' and test_view:
                value += ' 閉じてから再実行してください。'
            elif kind == 'error' and value != ERRORS['cancelled']:
                value += ' 署名後に中断した場合は再試行前に hg1-decision --latest で台帳を確認してください。'
            status.config(text=value, fg='#006c59' if kind == 'done' else '#9a3824')
            close.config(text='閉じる', state='normal', command=root.destroy)
            root.protocol('WM_DELETE_WINDOW', root.destroy)
            return
        root.after(80, poll)

    close = tk.Button(buttons, text='中止', command=cancel, font=('Yu Gothic UI', 10), relief='flat', padx=16, pady=6)
    close.pack(side='left')
    start = tk.Button(buttons, text='YubiKey で本人確認', font=('Yu Gothic UI', 11, 'bold'),
                      bg='#006c59', fg='white', relief='flat', state='disabled', padx=18, pady=6)
    start.pack(side='right')
    root.protocol('WM_DELETE_WINDOW', cancel)
    if check:
        root.update_idletasks()
        root.destroy()
        return
    Thread(target=work, daemon=True).start()
    root.after(80, poll)
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--python', default=windows.GATE_PYTHON, choices=[windows.GATE_PYTHON])
    parser.add_argument('--check', action='store_true', help='Check UI and WSL only, no key or project access')
    opts, args = parser.parse_known_args()
    if opts.check:
        if args:
            parser.error('--check takes no project options')
        window(opts.python, args, check=True)
        print(json.dumps(session(opts.python, ['--check'])))
    else:
        if sum(args.count(flag) for flag in ('--register', '--checkpoint-run', '--revoke', '--v1-hg1')) != 1:
            parser.error('select --register, --checkpoint-run PATH, --v1-hg1 DECISION or --revoke')
        window(opts.python, args)


if __name__ == '__main__':
    main()
