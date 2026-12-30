[English](worker-isolation.md) · **日本語**

# Pi Worker と Gatekeeper の分離

[PRISM](../README.ja.md) · [HG1](undine-hg1.ja.md) · [証明の範囲](hg1-proof.ja.md) · [モニター](dashboard.ja.md)

通常起動の前に、管理者が専用環境と固定イメージを用意する。運用者は[原本の受け渡し](#原本の受け渡し)と[前景確認](#hg1-前景確認)を担当する。以下の診断・受入試験では実チップの登録や裁定を行わない。

## 信頼境界

| 主体 | 責務と禁止事項 |
|---|---|
| Gatekeeper | `prism-gate` の固定 CLI と、[Strict の Windows 確認画面](yubikey-hg1.ja.md)または [trustful の対話端末](trustful-hg1.ja.md)。署名鍵、登録情報とローカル台帳を管理。専用 checkout と固定版を使い、AI が変更したコードを直接起動しない |
| Pi Controller | Linux 専用アカウント `prism-worker`。Pi と Docker Launcher は信頼する。モデル呼出し、並列制御、予算、試行、証跡保存を担当。承認・取消・Freeze や台帳へのアクセス権を与えない |
| Worker | 非特権コンテナをロールまたは Builder レーンごとに破棄。要求・応答と試行を制御。外部通信、ホストマウント、Git、認証情報、ツール実行権限なし。[起動制限](../packages/pi-extension/functions/docker.ts) は CPU 1、メモリ 256 MiB、プロセス数 32、作業用 tmpfs 16 MiB |
| 独立検証 | 候補はデータとして既存 Core と Runtime で検査する。実 EDA は固定レシピを使い、Actions 側の再測定は専用 VM で行う。Worker による測定の自己認証は禁止 |

[Worker](../packages/pi-extension/worker.mjs) は標準入出力の JSON 行だけを使用。Controller が生成した一意なジョブ ID、ターン、固定の指示と許可済み資料によるプロンプト、累積候補の指紋を [Controller](../packages/pi-extension/functions/worker.ts) が独立に比較する。入力上限 1 MiB、Builder は最大 3 回、他は 1 回。採用する値は既知のモデル応答または Runtime の測定結果に限定する。Worker が送ったパス、コマンド、任意のプロンプトや権限フラグを使わない。異常、予算切れ、余分な応答、終了失敗は停止。認証とモデル通信はホストの Controller が行う。Controller 自体の侵害、Docker や OS の侵害はこの分離だけでは防げない。

## 個人環境の準備

専用 WSL 2 `PRISM` で Windows 連携とドライブの自動マウントを無効にする。既存の開発用 WSL は使わない。Strict の署名 UI は Windows から専用 WSL を呼び出す。trustful は運用者の専用 WSL 端末で操作する。両 UID は同一 Linux 上でファイル ACL と UNIX ソケットを使用する。

1. 管理者が専用の一般ユーザー `prism-worker` を用意する。sudo、docker、disk 等の管理グループ、特権ソケット、SSH Agent、Windows ドライブ、HG ディレクトリ、信頼版の更新権限を与えない。Controller から運用者のホームと台帳を読み書きできないことを確認する。両者のホームは 0700。チップは各 UID が別々に所有し、固定版の更新は管理者が行う。Git の所有者検査を維持し、審査原本だけを[選択共有](#原本の受け渡し)する。
2. [Rootless Docker](https://docs.docker.com/engine/security/rootless/) の前提を満たす。uidmap と subordinate UID/GID、RootlessKit、専用ユーザーの systemd サービス、cgroup v2 の cpu・memory・pids 委譲が必要。[資源制限](https://docs.docker.com/engine/security/rootless/tips/)を確認する。Linux x86_64、Ubuntu 24.04、[ビルドが要求する](../tools/worker/build.sh)自己完結した Node 22.23.3 を `/usr/bin/node` に用意する。コンテナはホストの Node バイナリと固定 Ubuntu ベースを使用する。
3. 信頼した本体の固定版で以下を専用ユーザーとして実行する。ベースイメージは [Dockerfile](../tools/worker/Dockerfile) のダイジェストと一致するものを使用。出力したイメージ ID は信頼領域で保持する。チップの設定やメッセージから読まない。

```bash
set -eu
PRISM_WORKER_IMAGE=$(bash tools/worker/build.sh)
export PRISM_WORKER_IMAGE
/usr/bin/node packages/pi-extension/worker-check.mjs
```

`doctor --strict` はモデル・拡張を診断する。`prism launch` は Mock・Undine・Chip のすべてでコンテナも実検査する。通常の Docker、未登録ユーザー、未設定のイメージ、危険な権限、異なる Worker、資源制限の不足は起動を拒否する。モデルやホスト実行への代替経路はない。ダッシュボードは同じセッションで観測した状態だけを表示し、候補受領は承認を意味しない。

### 固定リリースの自動配置・自動再マウント・実 EDA 配置

専用 WSL (`PRISM`) は操作端末が閉じられると数分で自動停止し、手動の `mount --bind` は解除されます。また本体を単純に `root` 所有で置くと `prism-worker` の Git が `dubious ownership` で停止します。管理者は [provision-release.sh](../tools/worker/provision-release.sh) を 1 回実行し、`prism-worker` 所有の `/opt/prism-<tag>/src` を `/opt/prism-<tag>/release` へ読み取り専用 bind mount し、起動時自動再マウント（`--install-boot-mount`）を有効にしてください：

```bash
sudo bash tools/worker/provision-release.sh \
  --tag r6 \
  --engine-sha "$PRISM_ENGINE_SHA" \
  --ci-sha "$PRISM_CI_SHA" \
  --worker-image "$PRISM_WORKER_IMAGE" \
  --install-boot-mount
```

- **`chip` モードの実 EDA / PDK 配置**: `ralplan-evidence` や `oracle-dag` は Pi と同じ環境で `verify/` を実行するため、ngspice・Magic・KLayout・Yosys・対象 PDK は管理者が固定版を `/opt/eda`・`/opt/pdk` 等へ配置し、`--eda-ro /opt/eda-src:/opt/eda` / `--pdk-ro /opt/pdk-src:/opt/pdk` で読み取り専用マウントして `prism-worker` へ提供します（Controller からの改変を禁止）。
- **モデル確認の原則**: 認証は `prism-worker` ユーザーごとに独立しているため、`pi --offline --list-models` と `doctor --strict` は必ず専用環境の `prism-worker` で実行してください。

## 専用 WSL での再検査

管理者が [check-wsl.sh](../tools/worker/check-wsl.sh) と [check-pi.sh](../tools/worker/check-pi.sh) をそれぞれ `/usr/local/bin/prism-worker-check` と `/usr/local/bin/prism-pi-check` に設置する。`/opt/prism-acceptance` に [検査用の依存](../CONTRIBUTING.ja.md#pi)を含む本体の検証用コピーを、`/etc/prism-acceptance/worker-image` に固定イメージ ID を用意し、Controller からの変更を禁止する。

準備済みの PC では他の Worker が動いていないときに PowerShell で次を実行する。初回は WSL の起動とユーザーサービスの準備を待つ。`--host` を省くと短い検査だけを行う。

```powershell
wsl.exe -d PRISM -u prism-worker --cd / --exec /usr/local/bin/prism-worker-check --host
```

[並列・中断試験](../tools/worker/accept.mjs) は 2 個の実コンテナの同時稼働とダッシュボードの状態、模擬推論の中断、不正入力時の終了コード、後片付けを検査する。`--host` ではさらに Pi ホストの結合試験を実行する。末尾が `PASS PRISM WSL offline acceptance, no remaining Worker containers` で終了コード 0 なら、この範囲は合格。実モデルは呼び出さない。

Windows で編集した内容は自動同期されない。更新時は検査済みの本体と CI の固定依存を管理者が専用環境に配置し、必要な場合は Worker を再ビルドして ID を更新する。Windows のホーム、Git 履歴、Pi 認証、鍵、台帳をコピーしない。検証用コピーを正式なリリースとして扱わない。

[YubiKey の隔離受入](yubikey-acceptance.ja.md)は `/opt/prism-acceptance`、[運用画面](yubikey-hg1.ja.md)は `/opt/prism-gate/engine` を使う。両方とも `prism-gate` で動かす。[台帳を信頼する前提](personal.ja.md#対象と前提)も確認する。

## Pi 実モデルの並列受入

[実モデル試験](../packages/pi-extension/tests/live.mjs) は `openai-codex/gpt-6.2-sol:medium` に異なる計算を割り当てる。実際の `ctx.parallel`、Builder、Pi セッションと Rootless Docker を使用し、許可するツールは `workflow_result` のみ。Controller が割当と結果を検算する。セッション・コンテナの分離、最初の応答までの重複、各 1 件の有効な結果、終了後の後片付けを調べる。結果送信後の出力なしの中断は別に集計する。`overlap_ms` はクライアントでの観測値で、提供者側の処理時間や高速化率は測らない。

### PowerShell で再検査する

準備済みの PC では [専用コマンド](../tools/worker/check-pi.sh) で最初に推論なしの確認を行う。`READY Pi` と指定モデルを確認する。

```powershell
wsl.exe -d PRISM -u prism-worker --cd / --exec /usr/local/bin/prism-pi-check --check
```

ログインが必要なときだけ、次を実行する。本人が表示された公式ページで認証し、上の確認をやり直す。コードや認証ファイルを他の環境に送らない。

```powershell
wsl.exe -d PRISM -u prism-worker --cd /home/prism-worker --exec /opt/prism-acceptance/ci/pi/node_modules/.bin/pi auth login openai-codex --no-browser
```

次のコマンドは外部の実モデルを使い、利用枠を消費する。通常回帰や CI には組み込まない。本人が再検証を希望するときだけ実行する。

```powershell
wsl.exe -d PRISM -u prism-worker --cd / --exec /usr/local/bin/prism-pi-check --run
```

終了コード 0、最後の JSON が `status=passed`、`lanes=2`、`overlap_ms>0`、`remaining_workers=0` で合格。停止時は段階とエラーコードだけを確認する。ワークフローの再試行は 0 回。実チップ、実 EDA、Architect・Reviewer の実推論、実推論中の利用者による中断、正式リリースでの HG1 はこの試験の対象外。

## 原本の受け渡し

管理者は Linux の `acl` パッケージを用意し、`/var/lib/prism-hg1` を root 所有 0755、下の `cards` を `prism-gate` 所有 0711 で作成する。チップは各自の `~/prism-chips/<同じプロジェクト名>` に用意する。両者で origin、対象 SHA、固定 engine と CI を独立に確認する。審査時は base、前景回答時はテストマージを選ぶ。Undine も各 UID で Git の所有者検査を通す。固定版のファイルを Controller が書き換えられないようにする。

Controller は毎回新しい Bash で、`CHIP`、`ENGINE`、`PRISM_CLI` の絶対パスと両 SHA、固定イメージ ID を確定する。Pi の認証と npm キャッシュだけは非共有ホームを使い続ける。下記を実行してから [Pi](../packages/pi-extension/README.ja.md) を起動し、終了後も同じシェルで原本を共有する。

```bash
set -eu
umask 077
export PI_CODING_AGENT_DIR="$HOME/.pi/agent" npm_config_cache="$HOME/.npm"
export PRISM_STATE_DIR="${PRISM_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/prism}"
HOME=$(mktemp -d /var/tmp/prism-pi.XXXXXXXX)
export HOME
export PRISM_WORKER_IMAGE="${PRISM_WORKER_IMAGE:?}"
/usr/bin/node "$ENGINE/packages/pi-extension/worker-check.mjs"
```

前景審査の完了後、[元の run と測定](undine-hg1.ja.md)を選び、固定 CLI と同じ Python から[共有処理](../packages/prism-cli/prism_runtime/handoff.py)を実行する。

```bash
"$(dirname "$PRISM_CLI")/python" -I -B -m prism_runtime.handoff --pi-run "$PI_RUN" --evidence "$MEASUREMENT"
```

本人の前景回答が完了したら、回答した別の run だけを共有する。

```bash
"$(dirname "$PRISM_CLI")/python" -I -B -m prism_runtime.handoff --pi-run "$CHECKPOINT_RUN"
```

ACL は選択したパスの通過権と対象ファイルの読取権だけを追加する。一覧、書込み、既定 ACL は付与しない。対話、Trajectory、認証情報、無関係な run は共有しない。運用者は元の 5 記録、資料、測定 manifest、対象 SHA を再照合する。差替え、欠落、権限不一致は停止する。測定の `/tmp` と Pi の `/var/tmp/prism-pi.*` は一時領域。必要な間は元の絶対パスと権限を保ち、環境停止や自動清掃による消失を防ぐ。[Linux 実 UID 試験](../ci/uid_handoff.py)は一時 Git、ACL、カーネルの相手 UID、第三者の先行接続を検査する。上流の裁定照会には試験値を使う。

## HG1 前景確認

運用者が固定済みのテストマージを確認し、[HG1 の前提](undine-hg1.ja.md)を満たした後、運用者側の端末で次を実行する。

```bash
"$PRISM_CLI" hg1-decision --mode undine --root "$MERGE_ROOT" --repo-id "$REPO_ID" \
  --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --serve-card --json
```

Controller 側は Pi の起動前に `PRISM_GATE_UID` に運用者の Linux UID、`PRISM_HG1_REPO_ID` に対象 ID を設定し、両方を `export` する。[待受開始から 180 秒以内](../packages/prism-cli/prism_runtime/gate_card.py)に対象マージで前景 checkpoint を実行し、Controller がソケットに接続する。`card_delivered` はカードを送信したことだけを示す。運用者専用のディレクトリに UNIX ソケットを作成し、双方の UID をカーネルから照合する。異なる UID の接続を捨てても締切は延長しない。要求は空、応答は検証済みの未承認カード 1 件だけ。署名や更新の RPC は提供しない。票は署名時に運用者側で原本・台帳・CI と再照合する。再実行には新しい待受が必要。異常終了で同名のソケットが残ったら、運用者が待受終了と所有者を確認するまで再起動しない。

## 隔離 `chip` Worker 向け HG1 Freeze 証明書（Gate → Worker）

`prism-gate` と `prism-worker` を別 UID で分離している場合、`prism-worker` には `prism-gate` の `~/.prism/personal-v1` 台帳や秘密鍵の読取権限を与えません。代わりに `prism-gate` が読み取り専用（`0644`、`prism-gate` 所有）の署名付き HG1 Freeze 証明書（`prism.hg1-freeze-attestation/v1`）をチップ外へ出力し、`prism-worker` はその署名と凍結コミット内の `contract` / `plan` / `verify/` ハッシュを独立検証して正式なブロック開発（`prismRefineBlock` / `oracle-work` / `oracle-dag`）を継続します。

```bash
# prism-gate 側（--activate 時の --freeze-attestation-out または単独出力）
"$PRISM_CLI" hg1-decision --mode chip --root "$GATE_CHIP" --repo-id "$REPO_ID" \
  --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" \
  --export-freeze-attestation /var/lib/prism-hg1/attestations/chip-hg1.json --json

# prism-worker 側（Pi 起動前の環境変数または --freeze-attestation）
export PRISM_FREEZE_ATTESTATION=/var/lib/prism-hg1/attestations/chip-hg1.json
"$PRISM_CLI" oracle-work --root "$WORKER_CHIP" --frozen "$FROZEN_SHA" --work W_core --repo-id "$REPO_ID" --json
```

`prism-worker` 所有ファイル・他者書込可能ファイル・改ざん・期限切れ・`hg1-trustful --revoke` 後の失効済み証明書はすべて fail-closed で拒否されます（[ci/uid_handoff.py](../ci/uid_handoff.py) で実 OS UID により回帰試験済み）。

## 検査と実機受入

[通常の Pi 試験](../CONTRIBUTING.ja.md#pi)は試験専用の子プロセスと模擬推論を使用する。Docker を使う開発試験は同じ環境で本体ルートから行う。通常の Docker ソケットはこの試験専用。実運用の検査や受入記録の代替にしない。

```bash
set -eu
PRISM_TEST_DOCKER_IMAGE=$(bash tools/worker/build.sh --local-test)
export PRISM_TEST_DOCKER_IMAGE
(cd packages/pi-extension && npm test && PI_OFFLINE=1 node tests/host.mjs)
```

実機受入では専用ユーザーで隔離診断、Pi の実モデルを用いた隔離試験、2 レーンの並列・取消・異常終了、ダッシュボード、異なる実 UID 間のカード受渡し、登録モードに応じた運用者による署名・取消（Strict は YubiKey 実機）を独立に確認する。外部送信と実推論は個別の許可がある場合だけ行う。どれかが未確認なら正式利用を保留する。

## HG1 前に試行台帳の書き手を確認する

`single_uid` では、試行台帳を管理する本人のUIDで `doctor --strict` を実行します。別のUIDからの書込み失敗を権限緩和で解消しないでください。

`hg2-layer0 --trial-ledger /secure/trials.jsonl` には、同じEpochに試行履歴がある場合、隣接する `/secure/trials.jsonl.budget.json` も必要です。これは試行回数の記録です。CPU時間は参考値です。元の記録・認証・巻き戻し検知を保ったまま指定の書き手が照合してください。別UIDへ渡すために鍵や台帳を単純コピーしたり、空のファイルで補ったりしないでください。

配布管理者が署名者・配布先・公開鍵を確認し、試行台帳の指定書き手が認証付き台帳と付随ファイルを照合します。閲覧側で不足分を新規作成せず、各担当の UID で `hg1-precheck` を実行してください。

単一 UID の場合は、同じ UID で試行回数を記録します。Gate と Worker を分ける場合は、次の準備をしてから凍結候補を決めます。

1. 管理者が専用の prism-accounting グループに両者を登録します。チップ外に台帳の親ディレクトリと、その隣に「親の名前.prism-checkpoints」を作成し、どちらも root:prism-accounting、02770 にします。個人のホームは共有しません。
2. 各 UID が自分の ~/.prism/epoch-accounting に専用の Ed25519 鍵を作成します。秘密鍵は本人所有で 0600 とします。各公開鍵の先頭2フィールドを半角空白1つでつなぎ、末尾改行なしの SHA-256 を distribution.accounting_signers に並べます。配布署名鍵は別に管理します。
3. 両者に同じ PRISM_EPOCH_LEDGER を設定します。PRISM_AMENDMENTS_FOLDER は Gate 側に署名鍵を保持し、Worker には配布署名の公開鍵と署名付き台帳だけを読み取り専用で渡します。GITHUB_REPOSITORY_ID を渡すと登録先も照合できます。
4. 各 UID で同じコミットに対して prism doctor --strict --mode chip と prism hg1-precheck --json を実行します。診断は現在の UID だけを確認します。未設定の雛形でも準備を続けられますが、正式署名の前に配布設定が必要です。
5. 管理者が /var/lib/prism/epoch-usage と上位を root 所有、グループ・他者の書き込み不可にします。凍結後の初期配布前に、同ディレクトリへ「リポジトリ数値ID-凍結コミット40桁.jsonl」を空で新規作成し、root:prism-accounting、0660 として chattr +a を設定します。既存ファイルは初期化しません。追記専用を保証できない環境では共有運用を開始しません。これは試行数の巻き戻し防止に使います。

診断ではリモートの保護を確認しません。非公開案件は Worker 専用の対象リポジトリ限定 Fine-grained PAT（Contents: read）を使用し、Gate の書き込み資格情報は渡しません。公開案件で gh が未認証を示す終了値 4 を返した場合のみ、GitHub の固定 API へ匿名で読み取りを1回試みます。保護状態と署名の照合は常に必要です。
