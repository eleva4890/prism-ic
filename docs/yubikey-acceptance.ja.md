[English](yubikey-acceptance.md) · **日本語**

# YubiKey で HG1 の実機受入を行う

[本体](../README.ja.md) · [機器単体テスト](yubikey-probe.ja.md) · [HG1 の裁定と台帳確認](yubikey-hg1.ja.md)

**本人が Windows で同じ YubiKey を使い、6 画面を順に進める。** 準備済みの PC ではコマンド入力不要。実チップ、運用登録、既存の Personal 台帳は使用しない。テスト中は本体のソースを編集せず、画面は 1 つだけ開く。

## 操作手順

YubiKey を USB に挿し、本体フォルダーの `.artifacts\yubikey\PRISM-HG1-Acceptance.cmd` をダブルクリックする。タイトルに「HG1 実機受入テスト」と「WSL PRISM」、画面上部に `prism-hg1.invalid` が表示されることを確認する。機器単体テストの `PRISM-YubiKey.cmd` はこの手順では使わない。

| 画面 | 本人が行う操作 | 次へ進む条件 |
|---|---|---|
| 1　登録 | 「登録を開始」。Windows セキュリティで外付けの「セキュリティ キー」を選ぶ。登録と本人確認の 2 回を進める。機器証明の提供はこの試験に限って許可する | 発行元が Yubico で、同じ資格情報による本人確認が成功 |
| 2　中断 | **「キャンセル試験を開始」を押し、続いて Windows セキュリティ側で「キャンセル」を押す。** ここではタッチしない。PRISM の「中止」は試験全体を終了する | Windows の明示的な中断を認識し、裁定履歴は空、Freeze と作業許可はなし |
| 3　承認 | 同じ案件について「承認して署名」。今度はキーで本人確認する | Approve が 1 件目。マージ前の有効化は失敗 |
| 4　手動マージ | 「一時 Git にマージして確認」を本人が押す。この段階でキー操作は不要 | 試験用 Git だけでマージ後に Freeze が成立し、`W_dac` の開始許可を確認。実ジョブは起動しない |
| 5　取消 | 「取消に署名」を押し、同じキーで本人確認する | Revoke が 2 件目。既存の Freeze から作業を再開できない |
| 6　差し戻し | 別の審査に下記の入力例を入れ、「差し戻しに署名」を押す | Reject が 3 件目。入力した 3 項目が履歴から復元でき、作業許可は失効したまま |

入力例は「Reject理由」に「測定点不足」、「追加制約」に「全コードを測定」、「方針ヒント」に「端点から再確認」。各欄は 1～320 文字で角括弧を使わない。機密情報は入れない。

PIN は Windows セキュリティだけに入力する。キーの選択や対象に迷ったとき、PIN が不明なとき、新規設定やリセットを求められたときは中止する。PIN を推測したり、キーを初期化したりしない。

## 合格と中断の見分け方

- 最後に **「実機受入 合格」** が表示されること。本人の確認と、今回の `.artifacts/yubikey/hg1-acceptance-prism.json` の時刻・対象版・結果を合わせて記録する。成功時は `status` が `verified`、`hardware_tested` が `true`、`stages` が `Register, Cancel, Approve, Merge, Revoke, Reject` の順になる。本人からの連絡は合格表示の有無だけでよい。旧環境の結果は上書きしない。
- 「実機受入 未完了」や強制終了は合格に数えない。認証の制限は各 120 秒、各画面の入力待ちは 5 分。2 画面目で誤って署名した場合、その応答は検証側に渡さない。時間切れ、その他の Windows エラー、通信断も中断試験の成功には数えない。再試行は閉じてから最初の登録に戻る。
- 失敗時は画面の段階とメッセージを確認する。診断用の要約は直近の 1 回分。`running` と `stopped` は未完了。起動前に失敗すると古い要約が残る場合がある。PIN、認証応答、資格情報 ID、証明書、入力した内容の共有は不要。
- [`source_sha256` の計算](../tools/yubikey/acceptance.py)は本体の判定・実行・測定コード、テンプレート、`tests/test_docs.py` を含む CLI 試験、`tools/yubikey` の Python、Stage 0 仕様、依存固定などの照合用。Windows と WSL で開始時と終了時の一致を確認する。要約自体に承認の効力はない。

## 試験の範囲

[Windows 画面](../tools/yubikey/acceptance_windows.py)と [WSL 側の試験](../tools/yubikey/acceptance.py)が、HG1 と共通の登録・署名検証・裁定・履歴再検証・作業許可判定を使う。外付けキー、本人操作、本人確認、直接の機器証明を要求する。毎回新しい非発見型の資格情報を要求し、終了時に一時 Git と試験台帳を破棄する。キー側の設定やカウンターを元に戻す処理は行わない。

試験対象は ID 123。表示するリポジトリ名や PR はテストデータ。Pi の前景記録、GitHub 応答、測定、リリース照合には試験用の入力や処理を使う。署名された裁定は一時 HOME のローカル台帳に記録する。承認・取消の後に別の一時 Git を用意し、同じ台帳で旧 Android 用の Ed25519 署名を拒否することも検査する。Windows の中断や署名検証の失敗時に別方式へ切り替えない。

実運用の登録、実際の Pi・GitHub Actions・Undine、Lean 4 の証明と正式 HG1 は別途確認する。

## 開発用の準備と自動検査

[機器テストの準備](yubikey-probe.ja.md#開発用の再構築)と同じ Windows Python、[専用 WSL](worker-isolation.ja.md#専用-wsl-での再検査) の x86_64 版システム Python 3.12、cryptography、Git、ssh-keygen を使う。初回準備で検証用 SDK と公開 CA、`uv.lock` で固定した Linux 用 PyYAML の wheel を取得し、SHA-256 を照合する。Windows Python のパスが変わったときも準備を再実行する。本体ルートから PowerShell で実行する。

```powershell
$Python = (Get-Command python.exe).Source
& $Python -I -B tools/yubikey/prepare.py --hg1
```

管理者が機器単体試験と同じ配置先に検査対象の本体と公開 CA、FIDO2 wheel に加え、上で用意した Linux 用 PyYAML wheel を配置する。Windows ドライブのマウントや開発用 Ubuntu は不要。Windows と専用 WSL のファイルが食い違う場合は認証要求の前に停止する。

```powershell
& .\.artifacts\yubikey\PRISM-HG1-Acceptance.cmd --check
& $Python -I -B tools/yubikey/test_acceptance.py -v WindowsTests
wsl.exe -d PRISM -u prism-gate --cd /opt/prism-acceptance --exec /usr/bin/python3 -I -B tools/yubikey/test_acceptance.py -v BackendTests
```

`--check` は非表示の画面と WSL の一時 Git の準備を確認する。成功時は `ready` と `hardware_tested: false` を返す。[自動検査](../tools/yubikey/test_acceptance.py)は使い捨ての認証局・認証器と一時 Git を使う。どちらも実機に触れず、本人用の受入結果を更新しない。
