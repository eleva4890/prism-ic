"""User-operated M2.5-4 exercise. No project, credential or verifier options."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance as trial
import confirm
import windows

CANCEL = 'Windows セキュリティの「キャンセル」を押してください。キーに触れないでください。'
LABELS = {
    'Register': ('試験用に登録', '登録を開始', '外付けのセキュリティ キーを選択し、登録と本人確認の 2 回を進めます。'),
    'Cancel': ('中断を検証', 'キャンセル試験を開始', CANCEL),
    'Approve': ('承認を記録', '承認して署名', '中断後の履歴は空です。今度は同じ YubiKey で承認してください。'),
    'Merge': ('一時 Git で手動マージ', '一時 Git にマージして確認', '承認の記録だけでは作業できません。この操作に署名は不要です。'),
    'Revoke': ('承認を取り消す', '取消に署名', '一時 Git で W_dac の開始許可を確認しました。次にこの許可を取り消します。'),
    'Reject': ('別の審査を差し戻す', '差し戻しに署名', '取消後の作業停止を確認しました。試験用の内容を 3 欄に入力してください。'),
}


def view(card):
    stage = card['test_stage']
    heading, button, tip = LABELS[stage]
    if stage == 'Register':
        text = ('このテストは、一時 Git のみを使います。試験用の資格情報を新規作成します。'
                '運用登録には使いません。\n\n'
                'この後、Windows でのキャンセル → 承認 → 一時 Git へのマージ → 取消 → 別案件の差し戻しを行います。'
                '\n\nPIN は Windows セキュリティにだけ入力してください。'
                ' PRISM の「中止」は試験全体を終了します。\n\n'
                '試験用 ID 123   ·   ' + trial.USER + '\n試験台帳は終了時に破棄します。')
    elif stage == 'Merge':
        text = ('対象は試験用 ID 123 の一時 Git です。\n\nボタンを押すと、この試験対象だけをマージして'
                ' Freeze と W_dac の許可を確認します。実際のジョブは開始しません。\n\n対象 SHA-256   '
                + card['subject_sha256'])
    else:
        text = confirm.describe(card)
        if stage == 'Cancel':
            text = 'ここでは署名しません。下の開始ボタンを押し、Windows 側でキャンセルします。\n\n' + text
        if stage == 'Reject':
            text = '入力例\nReject理由　測定点不足\n追加制約　全コードを測定\n方針ヒント　端点から再確認\n\n' + text
    return f'{trial.STAGES.index(stage) + 1} / {len(trial.STAGES)}    {heading}', button, tip, text


def cancelled(exc):
    code = getattr(exc.cause, 'winerror', None)
    # ERROR_CANCELLED (Win32 or HRESULT), NTE_USER_CANCELLED. No generic
    # NotAllowedError, timeout, credential mismatch or transport error.
    return (exc.code == windows.ClientError.ERR.OTHER_ERROR and isinstance(code, int)
            and code & 0xffffffff in (1223, 0x800704C7, 0x80090036))


def steps(proc, handle, ask, progress):
    key_id = subject = repository = fingerprint = None
    for stage in trial.STAGES:
        card = windows.receive(proc, 'confirm')['card']
        action = 'Approve' if stage == 'Cancel' else stage
        if (card['test_stage'] != stage or card['action'] != action or card['repository_id'] != 123
                or (stage != 'Merge' and card['approver'] != trial.USER)):
            raise windows.Stopped('message')
        if stage == 'Register':
            repository = card['repository']
        elif stage == 'Merge':
            if card['subject_sha256'] != subject:
                raise windows.Stopped('message')
        else:
            if stage == 'Cancel':
                subject, fingerprint = card['subject_sha256'], card['fingerprint']
            if (card['repository'] != repository or card['fingerprint'] != fingerprint
                    or card['sequence'] != {'Cancel': 1, 'Approve': 1, 'Revoke': 2, 'Reject': 3}[stage]
                    or (card['subject_sha256'] != subject) != (stage == 'Reject')):
                raise windows.Stopped('message')
        answer = ask(card)
        if answer is None:
            raise windows.Stopped('cancelled')
        windows.send(proc, {'confirm': True, 'feedback': answer})
        if stage == 'Merge':
            progress('一時 Git でマージと作業許可を検証しています…')
            continue
        if stage == 'Cancel':
            started = monotonic()
            try:
                confirm.device_assertion(proc, handle, card, lambda _: progress(CANCEL), key_id=key_id)
            except windows.ClientError as exc:
                if not cancelled(exc) or monotonic() - started > windows.TIMEOUT:
                    raise
                windows.send(proc, {'event': 'device_cancelled'})
            else:
                # Never send an accidental assertion in place of the cancellation.
                raise windows.Stopped('expected_cancel')
            progress('中断後の台帳を照合しています…')
            continue
        key_id, assertion = confirm.device_assertion(proc, handle, card, progress, key_id=key_id)
        windows.send(proc, assertion)
        progress('WSL で署名と作業許可を照合しています…')


def session(source, *, check=False, handle=None, ask=None, progress=None):
    step = 'ready' if check else 'complete'
    with confirm.wsl_process('/usr/bin/python3', 'tools/yubikey/acceptance.py',
                             ['--check' if check else '--run', source], 60 if check else 2400) as proc:
        if not check:
            steps(proc, handle, ask, progress)
        result = windows.receive(proc, step)
        if (proc.wait(timeout=10) != 0 or type(result.get('hardware_tested')) is not bool or result != {
                'step': step, 'scope': trial.SCOPE, 'source_sha256': source, 'rp': confirm.RP,
                'stages': [] if check else list(trial.STAGES), 'hardware_tested': not check}
                or source != trial.source_digest()):
            raise windows.Stopped('message')
        return result


def save(source, status, stage):
    report = {'scope': trial.SCOPE, 'source_sha256': source, 'api': windows.WEBAUTHN_API_VERSION,
              'time_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'rp': confirm.RP,
              'status': status, 'stage': stage, 'hardware_tested': status == 'verified',
              'stages': list(trial.STAGES) if status == 'verified' else []}
    path = windows.HOME / 'hg1-acceptance-prism.json'
    scratch = windows.HOME / f'.hg1-{os.getpid()}.tmp'
    try:
        with scratch.open('x', encoding='ascii') as stream:
            json.dump(report, stream, indent=2)
        scratch.replace(path)
    except OSError:
        raise windows.Stopped('save') from None


def run(handle, ask, progress):
    source = trial.source_digest()
    stage = 'Start'
    save(source, 'running', stage)

    def prompt(card):
        nonlocal stage
        stage = card['test_stage']
        return ask(card)

    try:
        session(source, handle=handle, ask=prompt, progress=progress)
    except Exception:
        save(source, 'stopped', stage)
        raise
    save(source, 'verified', 'Complete')
    return '中断・承認・手動マージ・取消・差し戻しを確認しました。結果は hg1-acceptance-prism.json に保存しました。'


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        confirm.card_window(run, check=True, test_view=view)
        print(json.dumps(dict(session(trial.source_digest(), check=True), api=windows.WEBAUTHN_API_VERSION)))
    elif len(sys.argv) == 1:
        confirm.card_window(run, test_view=view)
    else:
        sys.exit(2)
