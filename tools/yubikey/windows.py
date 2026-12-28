"""Windows UI for the one-shot PRISM hardware test. Authentication is user-initiated."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread, Timer
import tkinter as tk

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe import HOME, LIMIT, REVIEW_LIMIT, ORIGIN, RP, TIMEOUT, Stopped
from fido2.client import ClientError, DefaultClientDataCollector
from fido2.client.windows import WEBAUTHN_API_VERSION, WindowsClient
from fido2.webauthn import PublicKeyCredentialCreationOptions, PublicKeyCredentialRequestOptions

GATE_ENGINE = '/opt/prism-gate/engine'
GATE_PYTHON = '/opt/prism-gate/venv/bin/python'


def wsl_target(engine):
    return ['-d', 'PRISM', '-u', 'prism-gate', '--cd', engine, '--exec']


NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW')
ERRORS = {
    'windows': 'Windows セキュリティで操作を完了できませんでした。中止した場合はそのまま閉じてください。',
    'bridge': 'WSL の検証処理に接続できません。接続先と依存関係を確認してください。',
    'acceptance_source': 'WSL PRISM の受入環境と Windows 側の版が一致しません。試験用コピーを確認してください。',
    'sdk': 'WSL の Personal 用 Python に検証済みの fido2 2.3.0 を導入してください。',
    'environment': 'WSL の Undine・PDK・OSDI のディレクトリ指定を確認してください。',
    'ca_files': '検証用の公開証明書が一致しません。準備手順を確認してください。',
    'certificate_time': '証明書の有効期間を確認できません。PC の日時を確認してください。',
    'attestation_missing': '発行元の証明が届きませんでした。外付けセキュリティ キーを選び、証明の送信を許可してください。',
    'issuer': '登録に使った機器の発行元を Yubico と確認できませんでした。',
    'backup': 'バックアップ可能な資格情報は対象外です。外付けの YubiKey を選んでください。',
    'expired': '確認時間を過ぎました。準備ができたら最初からやり直してください。',
    'credential': '登録時と同じキーを確認できませんでした。',
    'verification': '応答を検証できませんでした。本人確認に対応した同じキーを使用してください。',
    'message': '検証処理から想定外の応答を受信しました。',
}


def receive(proc, step):
    limit = REVIEW_LIMIT if step == 'confirm' else LIMIT
    raw = proc.stdout.readline(limit + 1)
    if not raw or len(raw) > limit or not raw.endswith(b'\n'):
        raise Stopped('bridge')
    message = json.loads(raw)
    if message.get('step') == 'stopped' and message.get('reason') in ERRORS:
        raise Stopped(message['reason'])
    if message.get('step') != step:
        raise Stopped('message')
    return message


def send(proc, response):
    proc.stdin.write(json.dumps(dict(response)).encode('ascii') + b'\n')
    proc.stdin.flush()


def creation(options, *, rp=RP):
    parsed = PublicKeyCredentialCreationOptions.from_dict(options)
    selection = parsed.authenticator_selection
    if (parsed.rp.id != rp or parsed.attestation != 'direct' or not selection
            or [p.alg for p in parsed.pub_key_cred_params] != [-7] or parsed.hints != ['security-key']
            or selection.authenticator_attachment != 'cross-platform'
            or selection.user_verification != 'required' or selection.resident_key != 'discouraged'
            or selection.require_resident_key or parsed.extensions or len(parsed.challenge) != 32):
        raise Stopped('message')
    return parsed


def assertion(options, key_id, *, rp=RP):
    parsed = PublicKeyCredentialRequestOptions.from_dict(options)
    if (not key_id or parsed.rp_id != rp or parsed.user_verification != 'required'
            or parsed.hints != ['security-key'] or parsed.extensions or len(parsed.challenge) != 32
            or [k.id for k in parsed.allow_credentials or []] != [key_id]):
        raise Stopped('message')
    return parsed


def session(handle, progress, *, check=False):
    if not WindowsClient.is_available():
        raise Stopped('windows')
    wsl = Path(os.environ['SystemRoot']) / 'System32' / 'wsl.exe'
    cmd = [str(wsl), *wsl_target('/opt/prism-acceptance'), '/usr/bin/python3',
           '-I', '-B', 'tools/yubikey/probe.py']
    collector = DefaultClientDataCollector(ORIGIN)
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=NO_WINDOW) as proc:
        if proc.stdin is None or proc.stdout is None:
            raise Stopped('bridge')
        timer = Timer(30 if check else 2 * TIMEOUT + 40, proc.kill)
        timer.start()
        try:
            create = creation(receive(proc, 'register')['options'])
            if check:
                collector.collect_client_data(create)
                proc.stdin.close()
                if proc.wait(timeout=10) != 2:
                    raise Stopped('bridge')
                return {'step': 'ready', 'hardware_tested': False, 'api': WEBAUTHN_API_VERSION}
            client = WindowsClient(collector, handle=handle)
            progress('register')
            registered = client.make_credential(create)
            send(proc, registered)
            get = assertion(receive(proc, 'authenticate')['options'], registered.raw_id)
            progress('authenticate')
            response = client.get_assertion(get).get_response(0)
            send(proc, response)
            result = receive(proc, 'verified')
            if (proc.wait(timeout=10) != 0 or result != {
                    'step': 'verified', 'scope': 'probe-only', 'issuer': 'Yubico', 'algorithm': 'ES256',
                    'user_present': True, 'user_verified': True}):
                raise Stopped('message')
            return result
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


def save(result):
    report = dict(result, scope='probe-only', api=WEBAUTHN_API_VERSION,
                  time_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    path = HOME / 'last-run.json'
    scratch = HOME / f'.run-{os.getpid()}.tmp'
    with scratch.open('x', encoding='ascii') as stream:
        json.dump(report, stream, indent=2)
    scratch.replace(path)


def run_user_test(handle, updates):
    stage = 'bridge'

    def progress(name):
        nonlocal stage
        stage = name
        updates.put({'step': name})

    try:
        result = session(handle, progress)
    except ClientError as exc:
        result = {'step': 'stopped', 'reason': 'windows', 'stage': stage}
        code = getattr(exc.cause, 'winerror', None)
        if isinstance(code, int):
            result['code'] = f'0x{code & 0xffffffff:08X}'
    except Stopped as exc:
        result = {'step': 'stopped', 'reason': str(exc), 'stage': stage}
    except Exception:
        result = {'step': 'stopped', 'reason': 'bridge', 'stage': stage}
    try:
        save(result)
    except OSError:
        result['unsaved'] = True
    updates.put(result)


def application():
    if 'WindowsApps' in Path(sys.base_prefix).parts:
        os.environ['TCL_LIBRARY'] = (HOME / 'tcl/tcl8.6').as_posix()
        os.environ['TK_LIBRARY'] = (HOME / 'tcl/tk8.6').as_posix()
    return tk.Tk()


def window(*, check=False):
    root = application()
    if check:
        root.withdraw()
    root.title('PRISM  /  YubiKey 実機テスト')
    root.configure(bg='#eef2f6')
    root.resizable(False, False)
    ink, muted, green = '#162e43', '#42596c', '#006c59'
    updates: Queue[dict] = Queue()
    frame = tk.Frame(root, bg='white', padx=30, pady=24)
    frame.pack(padx=18, pady=18, fill='both', expand=True)

    def label(parent, text, size=10, color=ink, *, bold=False, gap=6):
        item = tk.Label(parent, text=text, font=('Yu Gothic UI', size, 'bold' if bold else 'normal'),
                        fg=color, bg=parent['bg'], justify='left', anchor='w')
        item.pack(fill='x', pady=(0, gap))
        return item

    label(frame, 'PRISM     /     非本番テスト', 10, green, bold=True)
    label(frame, 'YubiKey の動作確認', 19, bold=True)
    label(frame, 'USB にキーを挿し、Windows で「セキュリティ キー」を選びます。\n'
                 'PIN は Windows セキュリティにだけ入力してください。', 11, muted, gap=16)
    box = tk.Frame(frame, bg='#f0f5f7', padx=14, pady=12)
    box.pack(fill='x')
    first = label(box, '1    テスト用の一時登録と Yubico 発行元の確認', 11, bold=True)
    second = label(box, '2    同じキーでの本人確認と署名の検証', 11, muted, gap=0)
    label(frame, f'\n{RP}   •   本番登録・HG1 承認なし', 10, muted)
    status = label(frame, '準備ができたら開始してください。確認は 2 回あります。', 10, green, bold=True)
    status.configure(wraplength=470, height=3)
    buttons = tk.Frame(frame, bg='white')
    buttons.pack(fill='x', pady=(8, 0))

    def poll():
        try:
            message = updates.get_nowait()
        except Empty:
            root.after(80, poll)
            return
        step = message['step']
        if step in ('register', 'authenticate'):
            if step == 'authenticate':
                first.configure(text='1    登録と発行元を確認しました', fg=green)
                second.configure(fg=ink)
            status.configure(text='Windows の案内に従ってください。中断は「キャンセル」で行えます。')
            root.after(80, poll)
            return
        if step == 'verified':
            second.configure(text='2    本人確認と署名検証に成功しました', fg=green)
            status.configure(text='検証成功　•　Yubico 発行、本人確認、署名のすべてを確認しました。', fg=green)
            start.pack_forget()
        else:
            reason = message['reason']
            extra = '  ' + message['code'] if 'code' in message else ''
            status.configure(text=ERRORS[reason] + extra, fg='#963b22')
            start.configure(state='normal', text='もう一度試す')
        if message.get('unsaved'):
            status.configure(text=status['text'] + ' 結果の保存に失敗しました。')
        close.configure(state='normal')
        root.protocol('WM_DELETE_WINDOW', root.destroy)

    def begin():
        start.configure(state='disabled')
        close.configure(state='disabled')
        root.protocol('WM_DELETE_WINDOW', lambda: None)
        first.configure(text='1    テスト用の一時登録と Yubico 発行元の確認', fg=ink)
        second.configure(fg=muted)
        status.configure(text='WSL の検証処理を準備しています…', fg=green)
        handle = int(str(root.wm_frame()), 0)
        Thread(target=run_user_test, args=(handle, updates), daemon=True).start()
        root.after(80, poll)

    close = tk.Button(buttons, text='閉じる', command=root.destroy, font=('Yu Gothic UI', 10),
                      relief='flat', bg='#e9eff3', fg=ink, padx=17, pady=6)
    close.pack(side='left')
    start = tk.Button(buttons, text='テストを開始', command=begin, font=('Yu Gothic UI', 11, 'bold'),
                      relief='flat', bg=green, fg='white', padx=22, pady=6)
    start.pack(side='right')
    if check:
        root.update_idletasks()
        if not int(str(root.wm_frame()), 0):
            raise Stopped('windows')
        root.destroy()
        return
    root.mainloop()


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        window(check=True)
        print(json.dumps(session(None, None, check=True)))
    elif len(sys.argv) == 1:
        window()
    else:
        sys.exit(2)
