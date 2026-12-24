[English](yubikey-probe.md) · **日本語**

# YubiKey 実機テスト

[本体](../README.ja.md) · [現行の Personal](personal.ja.md)

**本人が使う Windows PC で、Yubico 発行の FIDO2 キーによる一時登録と署名を試す。** 対象は `prism-probe.invalid`。本番鍵の登録、HG1 の裁定、チップや Git の操作、外部への結果送信は行わない。現行の正式手順は変更しない。

## 準備済みの PC での操作

1. USB に YubiKey を挿し、本体の `.artifacts\yubikey\PRISM-YubiKey.cmd` を開く。画面で「テストを開始」を押すまで認証は始まらない。
2. Windows セキュリティで「セキュリティ キー」を選ぶ。表示された対象が `prism-probe.invalid` であることを確認する。発行元の確認に必要な認証器情報の提供を求められた場合は、このローカルテスト用に限り許可する。
3. Windows の案内に従い、同じキーで登録と本人確認を行う。PIN は Windows セキュリティだけに入力する。PIN が不明な場合や新規設定・リセットを求められた場合はキャンセルする。PIN の推測やキーの初期化は不要。
4. 「検証成功」が出れば、一時登録と新しい認証要求への署名を WSL 側で確認できた。中止・エラーのときは合格にしない。再試行は新しい登録要求から始まる。

直近の終了結果は `.artifacts/yubikey/last-run.json` に保存する。時刻、試験範囲、結果、検証項目または失敗した段階と理由だけを残す。画面を開いただけの場合や強制終了時は前回の結果が残ることがある。更新時刻を確認する。これは診断用の要約で、承認や復旧には使用できない。PIN、秘密鍵、認証応答、証明書、資格情報 ID の共有は不要。

## 検証の範囲

- Windows の [WebAuthn API](https://learn.microsoft.com/en-us/windows/win32/webauthn/-webauthn-portal) を [Yubico のライブラリ](https://pypi.org/project/fido2/2.3.0/) から呼び出す。WSL で一回限りの検証器を起動し、標準入出力でやり取りする。待受ポート、USB 転送、常駐プロセスは不要。
- 一時的な非発見型資格情報を要求する。登録は ES256、外付けキー、直接の機器証明を指定する。WSL は packed 形式の証明と [Yubico の公開 CA](https://developers.yubico.com/U2F/Attestation_and_Metadata/) に固定した発行元、証明書の期間を確認する。機器から渡されたルートは信頼しない。失効リストのオンライン照会、機種・ファームウェア・所有者の特定は行わない。
- 登録と認証で別の乱数を使い、各要求の制限時間は 120 秒。種別、固定した origin、RP ID、本人の操作と本人確認、登録した資格情報、署名を検査する。バックアップ可能な資格情報は受理しない。検証器終了時に資格情報の控えを破棄する。キー側の設定やカウンターを元に戻す処理は行わない。
- `attestation_missing` は機器証明を受け取れなかったことを示す。`issuer` は固定した発行元に一致しない場合、`bridge` は WSL 起動や通信に問題がある場合に表示する。中止や失敗から別方式へ自動で切り替えない。

## 開発用の再構築

Windows の Python 3.12（Tk と cryptography 40 以上 54 未満）と、専用 WSL の PRISM（システム Python 3 と同じ範囲の cryptography）が必要。初回準備だけ PyPI と Yubico に接続する。以下は本体ルートから PowerShell で行う。`$Python` は使用する Windows Python の実行ファイルに合わせる。

```powershell
$Python = (Get-Command python.exe).Source
& $Python -I -B tools/yubikey/prepare.py
```

管理者が [専用 WSL](worker-isolation.ja.md#専用-wsl-での再検査) の `/opt/prism-acceptance` に検査対象の本体と `.artifacts/yubikey/ca` の公開 CA、`.artifacts/yubikey/wheels` の FIDO2 wheel を配置する。準備後、同じ PowerShell で次を実行する。

```powershell
& $Python -I -B tools/yubikey/windows.py --check
& $Python -I -B tools/yubikey/test_probe.py
wsl.exe -d PRISM -u prism-gate --cd /opt/prism-acceptance --exec /usr/bin/python3 -I -B tools/yubikey/test_probe.py
```

[準備処理](../tools/yubikey/prepare.py) は wheel と公開証明書の SHA-256 を照合し、Git 管理外の作業領域に展開する。Windows Python のパスが変わった場合は準備を再実行する。配布用 CLI の依存は変更しない。

[Windows 画面](../tools/yubikey/windows.py) の `--check` は画面の初期化と [WSL 側の登録要求](../tools/yubikey/probe.py) までを確認し、実機を操作しない。[自動試験](../tools/yubikey/test_probe.py) は使い捨ての試験用認証局と鍵を使う。実機の合格には本人による上記の 2 操作が必要。HG1 の裁定と取消には [専用の登録と確認画面](yubikey-hg1.ja.md)を使う。
