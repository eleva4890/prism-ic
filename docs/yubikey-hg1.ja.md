[English](yubikey-hg1.md) · **日本語**

# Strict の YubiKey 署名と両モードの台帳確認

[本体](../README.ja.md) · [YubiKey を使う工程](roadmap.ja.md#yubikey-を使う工程) · [非本番の機器テスト](yubikey-probe.ja.md) · [現行固定版の Personal](personal.ja.md)

Strict の登録・署名・取消を本人が行うためのリファレンス。[trustful](trustful-hg1.ja.md) はこのページの台帳の確認だけを共用する。操作順は [Undine HG1](undine-hg1.ja.md)、結果の効力は [Personal](personal.ja.md#判定と状態) を参照。通常の確認画面は Git への取込や Freeze を実行しない。

**試験だけなら [隔離 Git の実機受入](yubikey-acceptance.ja.md) を使う。** 下の登録コマンドは Gatekeeper に永続記録を作る。実際に対象リポジトリを登録する場合に限り実行する。

## 検証環境

- Windows は [機器テストの準備](yubikey-probe.ja.md#開発用の再構築)を使う。起動ごとに固定した wheel を検証して一時ディレクトリに展開する。PIN は Windows セキュリティにだけ入力する。
- WSL は `PRISM` の `prism-gate` 専用。固定した本体を `/opt/prism-gate/engine` に配置し、`/opt/prism-gate/venv/bin/python` に同じ版の PRISM、固定 PyYAML、cryptography 40 以上 54 未満を導入する。チップは `/home/prism-gate/prism-chips/<プロジェクト名>` に別途用意し、[原本の受け渡し](worker-isolation.ja.md#原本の受け渡し)を確認する。開発用の台帳は移さない。
- [Bootstrap](../BOOTSTRAP.ja.md) で選んだ同一の engine と CI を使う。[bridge](../tools/yubikey/bridge.py) が WSL の Runtime・Pi と連携スクリプト 5 件を照合する。Windows の起動元も同じ信頼済み engine にそろえる。
- チップ、AI 出力、受け取ったファイルから実行パスや固定 SHA を選ばない。Windows の起動元は信頼した本体リポジトリに限定する。

Gatekeeper の単独 CLI でも署名を検証する。管理者が固定した WSL の `/opt/prism-gate/engine` に移り、[検証済み SDK](../tools/yubikey/prepare.py) の wheel と公開 CA を同じ `.artifacts/yubikey/` に配置する。次の例は同じ固定版の `prepare.py` にあるファイル名と期待ハッシュで SDK を確認し、専用 venv に導入する。依存再同期で削除された場合は再照合して導入する。

```bash
(
  set -eu
  WSL_PYTHON=/opt/prism-gate/venv/bin/python
  wheel=$("$WSL_PYTHON" -I -B - <<'PY'
from hashlib import sha256
from runpy import run_path
sdk = run_path("tools/yubikey/prepare.py")
path = sdk["HOME"] / "wheels" / sdk["WHEEL"]
if sha256(path.read_bytes()).hexdigest() != sdk["WHEEL_HASH"]:
    raise SystemExit("unexpected FIDO2 wheel")
print(path)
PY
  )
  uv pip install --offline --no-index --no-deps --reinstall --python "$WSL_PYTHON" "$wheel"
)
```

## 画面と接続だけを確認する

PowerShell で本体ルートから実行する。`$Python` は準備済みの Windows Python。非表示で画面と WSL の検証器を初期化する。成功は `ready` と `hardware_tested: false`。鍵の操作やチップの検査は行わない。

```powershell
$Python = (Get-Command python.exe).Source
$WslPython = '/opt/prism-gate/venv/bin/python'
$Engine = '/opt/prism-gate/engine'
& $Python -I -B tools/yubikey/confirm.py --check
```

## 固定後に行う本人操作

本人が各変数を設定し、登録・署名・取消を別々に実行する。`$Chip` は Gatekeeper の Linux 側チップパス、`$Repo` は owner/repo、`$RepoId` は数値 ID、`$Approver` は本人の識別子。`$EngineSha` と `$CiSha` はレビュー済みの外部固定値を使う。

1. 下の `$common` を同じ PowerShell で設定する。新しいシェルでは [接続確認](#画面と接続だけを確認する) の変数も再設定する。
2. 初回は `--register` で登録先を確認し、Windows で外付けキーを選ぶ。RP は `prism-hg1.invalid`。機器テストの資格情報は使えない。Yubico の機器証明と新しい資格情報への署名を検証してから、公開鍵を含む資格情報、ランダムなユーザー ID、指紋と所有者情報を WSL のチップ外に保存する。
3. 審査取込と本人の前景回答が完了したら、`--checkpoint-run` に該当する Pi の run ディレクトリを指定する。署名ファイルの転送は不要。元の回答、対象 PR、CI の run と試行、監査結果、未解決項目、作業範囲、各 SHA を確認する。差し戻しの場合は理由、追加制約、方針ヒントを入力する。回答の変更には Pi での再確認が必要。
4. 「承認を記録」または「差し戻しを記録」を押すと Windows セキュリティが開く。署名前にやめる場合は画面の「中止」または Windows のキャンセルを使う。署名後に Windows と WSL の通信が切れたら、再試行前に下記の `--latest` で記録番号と対象を確認する。登録中の切断時は所有者の記録を確認し、削除や再登録で上書きしない。

```powershell
$common = @('--python', $WslPython, '--root', $Chip, '--repo-id', $RepoId,
            '--engine-root', $Engine, '--engine-sha', $EngineSha, '--ci-sha', $CiSha)
```

未登録の場合だけ実行する。

```powershell
& $Python -I -B tools/yubikey/confirm.py @common --register --repo $Repo --approver $Approver
```

前景回答後は `$Chip` を検証済みのテストマージに合わせ、`$common` を設定し直す。`$CheckpointRun` は Controller が[共有した確認 run](worker-isolation.ja.md#原本の受け渡し) の絶対パス。Windows から起動する WSL に対話シェルの環境変数は渡らない。`$UndineRoot`、`$PdkRoot` は Gatekeeper が使う [実測環境](../packages/prism-cli/adapters/undine/README.ja.md) の絶対パスを指定する。GitHub CLI に読取認証が必要。

```powershell
& $Python -I -B tools/yubikey/confirm.py @common --checkpoint-run $CheckpointRun --undine-root $UndineRoot --pdk-root $PdkRoot
```

## 裁定と取消

裁定の効力と再審査の条件は [状態表](personal.ja.md#判定と状態) を参照する。

記録済みの承認を取り消す場合だけ、本人が次の操作を行う。承認時の PR や CI が変わっても取り消せる。元の CI と対象を画面で確認して「承認を取り消す」を選ぶ。審査資料や再測定の指定は不要。

```powershell
& $Python -I -B tools/yubikey/confirm.py @common --revoke
```

## 台帳の確認

`prism-gate` の Bash で [共通の固定値](undine-hg1.ja.md#準備と信頼境界) を設定する。`CHIP` は同じリポジトリの Gatekeeper 側 checkout。`COPY` はチップ、Git 管理領域、Personal 台帳の外の非公開の新規ファイルを指定する。

```bash
decision=(hg1-decision --mode undine --root "$CHIP" --repo-id "$REPO_ID" --json
          --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA")
"$PRISM_CLI" "${decision[@]}" --latest
"$PRISM_CLI" "${decision[@]}" --export-response "$COPY"
```

- `--latest` はローカル台帳の署名、連番、直前の裁定との結び付き、前景回答を検証し、`empty_history` または `history_verified` を返す。CI と作業許可は別途 `--status` で確認する。
- `--export-response` は最後の検証済み署名応答を新規ファイルに書き出す。監査用で、取込や権限付与の機能はない。差し戻し内容や資格情報 ID を含むため非公開で扱う。
- 操作を中断したときは再実行前に `--latest` で記録を確認する。取消が記録されていなければ前の承認が残る。欠損や破損に気付いた場合は作業を止め、残った記録を保全する。[ローカル台帳の限界](personal.ja.md#対象と前提)に注意する。

## 検証の境界

[WSL Runtime](../packages/prism-cli/prism_runtime/confirmation.py) は画面での確認前と署名後に対象を再検証する。表示中はロックを保持せず、記録前に競合を検出した場合は停止する。

認証要求には毎回新しい 32 バイトの乱数、所有者、回答全文、対象、記録番号、直前の裁定、Pi journal・審査要約・表示内容の指紋を結び付ける。取消では直前の承認を参照する。[署名検証](../packages/prism-cli/prism_runtime/webauthn.py) では登録済みの鍵、RP、origin、本人操作と本人確認を検査する。中断、不一致、古い応答は失敗とし、別方式に切り替えない。

[連携試験](../tools/yubikey/test_hg1.py) は Windows と WSL でそれぞれ実行する。Windows はネイティブ API の呼出し境界で中止を模擬し、WSL は使い捨ての試験用認証局・鍵、一時 Git、模擬 Pi・GitHub・EDA で照合する。いずれも実機操作は行わない。

[プロセス間の往復試験](../tools/yubikey/test_interop.py) は Windows から起動する。試験用の認証器と Git を使い、実際の WSL 通信で登録、Approve、Reject、Revoke を検査する。運用登録、外部通信、実機操作は行わない。

```powershell
& $Python -I -B tools/yubikey/test_hg1.py -v
wsl.exe -d PRISM -u prism-gate --cd /opt/prism-gate/engine --exec $WslPython -I -B tools/yubikey/test_hg1.py -v
& $Python -I -B tools/yubikey/test_interop.py $WslPython
```
