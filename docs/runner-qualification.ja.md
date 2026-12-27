[English](runner-qualification.md) · **日本語**

# SKY130A 専用 runner の資格試験と供給

> [!NOTE]
> 公開の PRISM 本体 `eleva4890/prism-ic` を除き、本ドキュメント中の `eleva4890/prism-*` リポジトリ名は保守者（メンテナー）の非公開リハーサル環境における参照例です。独自に運用する場合はご自身の非公開リポジトリ名・数値 ID に置き換えてください。

まず専用の非公開試験 repo で資格を確認し、合格後に限り[Stage 0 の供給](#stage-0-の供給)へ進む。両者のイメージ、登録先、profile は区別する。

## 資格試験の範囲

対象は **使い捨て VM と実 GitHub Actions の接続・実測・証跡照合**。チップの [外部 PR 検証と HG1](undine-hg1.ja.md) は別工程。この試験で `prism-undine-ephemeral-v1` を登録しない。SG13G2、非公開 engine の checkout、PR のテストマージ ref、正式 receipt、`ci-verify`、人間承認の試験ではない。

### 何が実行されるか

- [専用 Workflow](../ci/undine/qualify.yml) は `eleva4890/prism-eda-qualification` の固定した単一のファイル。所有者の `workflow_dispatch`、main、初回 attempt、`permissions: {}`、外部 Action・checkout・入力・Secret なし。runner のラベルは `prism-dac-qa-<run ID>`。**ラベルは認可ではない**。管理者は他の書込主体（連携アプリを含む）がいないこと、供給中に構成を変更しないことを独立に確認する。
- [供給スクリプト](../ci/undine/jit.py) は repo ID・所有者・private・協力者・鍵・タグ・PR・branch・commit・tree・Workflow・最新 run・job を確認する。管理端末の `gh` が一回限りの JIT 構成をパイプで渡す。管理者の GitHub 認証、Pi、裁定台帳、署名鍵は渡さない。チップ用の PAT は不要。URL・ID・コード・通信許可先を変更したら管理者による再審査が必要。
- Docker は [QEMU](../ci/undine/offline.py) と [通信制限用の Squid](../ci/undine/network.py) を分離する。非 root の QEMU だけに Docker 経由で `/dev/kvm` を割り当てる。ゲストに KVM、ホストのディレクトリ、Docker socket を共有しない。ホストのグループ変更、常駐サービス、ポート公開なし。[ゲスト](../ci/undine/guest-init) は Ubuntu 24.04 x86_64、読取専用 SquashFS、UID 1100・capabilities なし、作業領域は tmpfs。JIT データのディスクは tmpfs 上の一時ファイル。VM 終了後に書込可能なディスクは残さない。管理端末・Docker daemon・KVM・イメージ・時刻は信頼の前提。
- ネットワークありの VM はデフォルトルートなし。nftables で loopback と proxy の TCP 3128 だけを許可し、[CONNECT 先](../ci/undine/egress.conf) は GitHub の限定ドメインと公式 `GET /meta` の Actions ログ保存先の一部に限定する。任意の Azure ストレージ、ローカル IP、HTTP、443 以外は拒否。プロキシは TLS の中身を検証しない。従って任意コードの実行を認めない。
- [検証スクリプト](../ci/undine/guest-check) は読取専用の試験用 Git bundle と固定 engine を展開し、`sync --check` と `gate-ci --mode undine` を実行。実 Actions 経路では PR を偽装せず `--actions-receipt` を付けない。ジョブログへ出す測定情報は試験結果・独立測定 manifest の SHA-256・作業領域の空きだけ。CLI 出力、raw、AI 回答、listener 履歴をアップロードしない。

### 管理者による準備

以下は本体の信頼済み checkout から実行する。Linux のチップ外に新規の `QA` ディレクトリ、Python 3.12 と PyYAML、Git、`mksquashfs`（zstd・tar 対応）、KVM 利用を許可された Docker 環境が必要。ネットワーク操作は許可された範囲でだけ行う。ビルドは Ubuntu のパッケージを取得する。ベースイメージと主要依存は固定するが、apt 依存や SquashFS 作成時刻まで含む再ビルドのバイト一致は保証しない。毎回イメージと供給元を検証し、**同じディスクセット**でオフライン試験からやり直す。

```bash
set -euo pipefail
umask 077
mkdir -m 700 "$QA" "$QA/disks"
for target in qemu proxy guest; do
  docker build --target "$target" --iidfile "$QA/$target.id" - < ci/undine/Dockerfile
done
QEMU=$(<"$QA/qemu.id")
PROXY=$(<"$QA/proxy.id")
GUEST=$(<"$QA/guest.id")
```

[ディスク作成](../ci/undine/assemble.py) に必要な入力は以下のとおり。

- `DOWNLOADS` は公式 [Actions runner v2.339.1](https://github.com/actions/runner/releases/tag/v2.339.1) の Linux x64 版を `runner.tar.gz` として、[uv.lock](../packages/prism-cli/uv.lock) の PyYAML 6.0.5 Linux x86_64 cp312 wheel を元の名前で保管したディレクトリ。どちらも SHA-256 を検証する。runner 更新時は配布元・対応期間・動作を再確認する。
- `UNDINE` は [DAC lock](../packages/prism-cli/adapters/undine/fixtures/dac/undine.lock) の clean checkout と検証済み pixi 環境。絶対 prefix のため `/home/<user>/undine-dev/undine-eda` で構築したものに限定。`PDK` は固定の SKY130A の `ciel` を含む親。自分のプロジェクト・鍵・キャッシュを含めない。`/usr/share/xschem/xschem_library/devices` の必要な標準シンボルも照合する。
- `FIXTURE` は **正式チップではない**。レビュー済み [Runbook](../BOOTSTRAP.ja.md) と同じ固定版で作った DAC の隔離資格試験用 Git。HG1 は初回、検証依頼だけの子、両親を持つテストマージの 3 commit。Work はその履歴に設計だけの子とテストマージを加えた 5 commit。2 種類を別々に検査する。`MERGE` は元の試験記録から取得した 40 桁 SHA。`hg1-request` に結合した元測定は実測、AI 回答は試験用。Git に推論履歴や raw を含めない。実測の独立一致を得られない場合は停止する。

```bash
python3 -B ci/undine/assemble.py "$QA/disks" --system-image "$GUEST" --undine "$UNDINE" \
  --downloads "$DOWNLOADS" --pdk "$PDK" --chip "$FIXTURE" --merge "$MERGE"
python3 -B ci/undine/offline.py "$QA/disks" --image "$QEMU" --merge "$MERGE" \
  --output "$QA/offline.log" > "$QA/offline.json"
python3 -B ci/undine/netcheck.py "$QA/disks" --image "$QEMU" --proxy "$PROXY" --output "$QA/net.log"
```

オフラインでは NIC なしで [固定 Workflow](../.github/workflows/prism-gate.yml) の install・verify・receipt を試験イベントで再生する。**ここだけの模擬 PR の出力に外部権威はない**。`netcheck.py` は GitHub TLS・許可先・拒否先を確認するが runner を登録しない。`offline.json` は署名ではない。管理者が全ディスク、イメージ ID、元の試験対象、実行結果を突き合わせ、記録を他者が改変できないようにする。

### 管理者による一回の実行

専用 repo の Actions → **PRISM isolated SKY130A runner qualification** → Run workflow → `main`。新しい `RUN_ID` を確認し、同一試験の二重 dispatch や Re-run はしない。以下の `--supply` は GitHub への **登録操作**。専用 repo の管理・Actions 読取権限を持つ正規の GitHub CLI を使う。`--gh` は必要な場合のみ CLI のパスを明示する。トークンは指定しない。

```bash
args=("$QA/disks" --image "$QEMU" --proxy "$PROXY" --offline "$QA/offline.json" \
  --run "$RUN_ID" --output "$QA/guest-$RUN_ID.log")
python3 -B ci/undine/jit.py "${args[@]}" --supply > "$QA/result-$RUN_ID.json"
```

`--verify JOB_ID RUNNER_ID` は同じ `args` と既存 VM ログを使う **GET のみ**の再照合。成功した登録 job、run / attempt / SHA、VM 停止、同一測定 manifest、保存済み Actions ログ、artifact と残存 runner が 0 件であることを確認する。ログは attempt ZIP から固定名のエントリだけをメモリ内で読み、端末に出さない。ログ未保存・期限切れは照合不可。双方の SHA 一致は実行結果の照合であり、第三者による署名ではない。

runner 2.339.1 の `CheckDiskSpaceAsync` は Linux の `/` を見るため、読取専用ルートの空き 0 MB 警告があり得る。警告は抑制しない。`RUNNER_TEMP` が tmpfs で測定後も 512 MiB 以上空いていることを別途確認する。異常中断時は対象の run・登録 ID・VM・proxy・一時ネットワークの残存を管理者が確認し、原因を調べてから再開する。別の runner や他者のジョブは削除しない。

## Stage 0 の供給

- [Workflow](../.github/workflows/prism-gate.yml) の `prism-undine-ephemeral-v1` は **専用の使い捨て自己ホスト VM** にだけ割り当てる。Linux x86_64、Ubuntu 24.04、Git、`/usr/bin/python3.12` と venv、`/opt/prism/wheels` に lock の CPython 3.12 PyYAML wheel。`/opt/prism/undine` に固定 Undine と pixi 環境、`/opt/prism/pdk` に固定 Ciel、センサーでは `/opt/prism/store` に OSDI と固定 RTL ツールを別途用意する。各ロックは [DAC](../packages/prism-cli/adapters/undine/fixtures/dac/undine.lock) / [センサー](../packages/prism-cli/adapters/undine/fixtures/sensor/undine.lock)。イメージと依存を管理者が検証し、読取専用にする。
- **ラベルや YAML だけでは隔離を保証できない**。他の利用者・他の Workflow が汎用 runner として使える構成は禁止。信頼した担当者だけが書き込める専用 repo で、PR 差分・caller・SHA を確認した対象にだけ VM を供給する。非特権・ホストマウントや Docker socket なし、通信先は必要な GitHub endpoints に制限、ジョブ後は VM とディスクを廃棄。Pi 資格情報、人間の鍵、裁定台帳は置かない。確認不能なら runner を登録しない。GitHub のルールが無効なら直接 push 等の防止は管理者責任。

[stage0.py](../ci/undine/stage0.py) は HG1 と [DAC Work](undine-work.ja.md) 用の運用ツール。repo ID と Workflow ID は固定。レビュー済み Runbook の checkout で使用し、外部 profile で各 base と caller を固定する。HG2 は受け付けない。PR を作成せず、自動再試行や代替経路もない。コードはチップや PR から取得しない。`PRISM_ENGINE_TOKEN` は本体 `eleva4890/prism-ic` のみを選んだ Contents: Read-only の Fine-grained PAT を、チップ側 Actions Secret に人間が登録する。スクリプトは Secret の名前しか確認できない。ユーザーの `gh` 認証を渡さない。

1. 上記の資格試験と同じ kernel、root.sqfs、eda.sqfs を外部の別ディレクトリ `VM` に読取専用で用意する。**qualification.sqfs を置かない**。専用イメージは [開始・終了 hook](../ci/undine/guest-hook) を収録した版で再構築・検査する。管理者が検証した `profile.json`（`qemu` と `proxy` は Docker image ID、`images` は上記 3 ファイル名→SHA-256）と、別経路で確認した `PROFILE_SHA256` を用意。profile の `admission` に `gate`（`hg1` または `work`）、`base`（新しい main SHA）、`caller_blob`（その base の生成済み caller の Git blob SHA）、`engine_sha`、`ci_sha` を固定。PR 側から値を取得しない。`netcheck.py --stage0` は QA ディスクを接続せず checkout 用 `codeload.github.com` も確認する。登録はしない。
2. PR 作成前は `stage0.py` を引数 `--supply` なしで実行。`preflight_only` は読取専用であり、`secret_present: false` のまま PR を送らない。管理者が repo の書込主体・連携アプリ・Actions 設定と Secret の権限を独立に確認し、他の更新を止めてから供給する。

```bash
python3 -B ci/undine/netcheck.py "$VM" --stage0 --image "$QEMU" --proxy "$PROXY" --output "$VM/net.log"
vm=(--profile "$VM/profile.json" --profile-sha256 "$PROFILE_SHA256")
python3 -B ci/undine/stage0.py "${vm[@]}"
```

3. 正式 Pi 審査と `hg1-request --branch` の後、`HEAD_SHA` と `REQUEST_SHA256` は**送信前に保存した出力**の `head_sha` と `request_sha256` から取得する。Work では照合済み測定の対象 commit と `screen.design_sha256` をそれぞれ使用する。PR 番号、最新テストマージ SHA、run ID を確認する。最初の attempt の専用ジョブが待機中の場合だけ以下の登録操作を行う。

```bash
python3 -B ci/undine/stage0.py "${vm[@]}" --supply --pr "$PR" --run "$RUN_ID" \
  --head "$HEAD_SHA" --merge "$MERGE_SHA" --request-sha256 "$REQUEST_SHA256" \
  --output "$VM/guest-$RUN_ID.log"
```

4. main と依頼ブランチ以外、別 PR・別 Workflow、差分・両親・tree・依頼 digest・対象 run の不一致があれば供給しない。登録前後の API 照合に加え、ゲスト内でも run・PR・merge・actor を hook で照合する。終了時は tmpfs 上の独立測定 manifest と hosted receipt を対応付け、残存 runner・artifact がないことを要求する。`runner_observed` は **HG1 の `ci-verify`、Work の `undine-work --receipt` による外部照合を省略できない**。途中で停止した場合は PR・Actions・登録 ID・VM の状態を確認し、自動でやり直さない。

## HG2 参照用の供給

対象は `eleva4890/prism-dac4-tt-rehearsal`（生成）と `eleva4890/prism-dac4-hg2-rehearsal`（独立再測定）のみ。両方とも非公開で、本人以外の書込みと試験中の別更新がないことを管理者が確認する。連携アプリの権限は collaborator 一覧から推定しない。生成側は [tt-stage](../packages/prism-cli/adapters/undine/README.ja.md#参照便の提出準備と生成元照合) の 7 ファイルを使う。本人が指定した LICENSE と外部実行許可が必要。試験用の擬似ライセンスは送信しない。

### 隔離と固定値

- [組立](../ci/undine/hg2_image.py)は検証済みのベース OS を別のディスクに展開する。元の OS、EDA、HG1 の VM は変更しない。非特権の Linux、ロック済みの Python と uv、対象 Engine から作った wheel、当該 Runbook と同じ固定版をインストールした管理用 Python を使う。追加 wheel は [照合値](../ci/undine/hg2-wheels.sha256) で固定する。ビルド元はチップの外の信頼済み checkout とする。
- `VM` は専用の Linux ディレクトリ。管理者が `kernel` と `eda.sqfs` を資格試験と同じ照合値で用意する。`ASSETS` は `tt/`、`pdk26e/extracted/`、`wheels/`、`klayout_0.30.12-1_ubuntu24.04_amd64.deb` を含む。[固定ファイル表](../packages/prism-cli/prism_runtime/tt_precheck.sha256) と密度デッキ、変換器を検査する。配布物を検証後、4 ディスクを改変できないよう保管する。
- `profile.json` のキーは `engine_sha`、`ci_sha`、`qemu`、`proxy`、`images`。最後の値は `kernel`、`root.sqfs`、`eda.sqfs`、`hg2.sqfs` からそれぞれの SHA-256 への対応表。プロファイル自体の SHA-256 を別経路で固定する。QEMU と proxy はローカルの固定イメージ ID。JIT 構成は短命のパイプでのみ渡す。VM は Actions の認証以外に鍵、ローカル台帳、Pi、実チップへのアクセスを持たない。

```bash
python3 -B ci/undine/hg2_image.py "$VM" "$ASSETS" "$PYYAML_WHEEL" "$PRISM_WHEEL" "$BASE_OS" \
  --system-sha256 "$BASE_OS_SHA256"
```

### 生成から照合まで

1. 生成側の `gds.yaml` を main で一度起動し、初回の両ジョブの成功を確認する。独立側は [固定 caller](../packages/prism-cli/prism_runtime/hg2_ci.py) の `caller(CI, rehearsal=True)` だけを main に置く。両 main の完全な SHA を独立に確認する。
2. 管理側の `PRISM_UNDINE_ROOT`、`PRISM_PDK_ROOT` は [Undine](../packages/prism-cli/adapters/undine/README.ja.md) と同じ。検証済みの独立した Python 環境に検査用依存を入れ、[依頼作成](../ci/undine/hg2_request.py)を実行する。GitHub から取得した ZIP 自体の長さ・指紋を比較し、出所、設計、固定 DEF、原本と LICENSE、実測を照合する。処理は GET のみ。出力先は新しい私有ディレクトリにする。

```bash
tools=(--python "$PRECHECK_PYTHON" --magic "$MAGIC" --tools "$ASSETS/tt"
       --pdk-root "$ASSETS/pdk26e/extracted" --klayout-deb "$ASSETS/klayout_0.30.12-1_ubuntu24.04_amd64.deb")
python3 -B ci/undine/hg2_request.py "${tools[@]}" --head "$REVIEW_HEAD" \
  --artifact-head "$ARTIFACT_HEAD" --artifact-run "$ARTIFACT_RUN" \
  --design "$DESIGN" --design-sha256 "$DESIGN_SHA256" --reference-sha256 "$REFERENCE_SHA256" \
  --license "$LICENSE" --license-sha256 "$LICENSE_SHA256" --output "$INPUT"
```

3. 出力の `request_sha256` を `REQUEST` に使う。[管理コマンド](../ci/undine/hg2_runner.py) の `--qualify` はホスト、NIC なしの VM での実測一致と別の VM での通信制限を確認する。各起動で検証した入力だけを読取専用ディスクにする。オフライン用の実行番号と出力は GitHub や本番の受領証に使用できない。
4. 権限と対象を再確認し、独立側の手動起動に `REQUEST` だけを渡す。`--supply` は該当する初回の待機中ジョブを検査し、同一依頼で資格確認をやり直してから一度だけ登録する。JIT のラベルは自動付与を想定せず、固定ジョブの `self-hosted` と `prism-undine-ephemeral-v1` を両方指定する。登録結果に過不足があれば VM に構成を渡さず停止する。ゲストの [起動・完了フック](../ci/undine/hg2_guest.py) は実行環境と依頼を検査する。起動・測定・受領証ジョブがそろい、runner 残存ゼロ、生成側と独立側の最新状態とホストでの再測定が一致した場合だけ参照結果を保存する。中断時には実際の run、登録、残存 VM を確認し、別実行や再試行へ流用しない。

```bash
args=("${tools[@]}" --profile "$VM/profile.json" --profile-sha256 "$PROFILE_SHA256"
      --input "$INPUT" --request-sha256 "$REQUEST")
python3 -B ci/undine/hg2_runner.py "${args[@]}" --qualify --output "$QA"
# 独立側でのみ登録を伴う
python3 -B ci/undine/hg2_runner.py "${args[@]}" --supply "$RUN" --output "$EXECUTION"
# 終了後に、当該の登録 ID とジョブ ID で再実測・GET のみの照合
python3 -B ci/undine/hg2_runner.py "${args[@]}" --verify "$RUN" "$RUNNER" "$JOB" --output "$RECHECK"
```

[参照結果](hg2.ja.md#参照リハーサル) の `can_tapeout` と `can_promote` は常に偽。参照 CI の成功は製造用 CI の成立、Freeze の更新、HG2 の署名を意味しない。
