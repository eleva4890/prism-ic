[English](toolchain.md) · **日本語**

# PDK と回路設計ツール（EDA）の標準導入ガイド

[概要](../README.ja.md) · [エージェント導入ガイド](agent-onboarding.ja.md) · [Worker 隔離](worker-isolation.ja.md) · [CLI リファレンス](../packages/prism-cli/README.ja.md)

PRISM 本体は特定の PDK・層構成・ツール版を固定しません。各チップリポジトリが `governance/toolchain.json`（`prism.toolchain/v1`）に必要な PDK とツール版を宣言し、HG1 で凍結します。

## 1. チップ側での宣言（`governance/toolchain.json`）

宣言に書けるのは安全な識別子・版条件（`*`, `==`, `>=`, `<=`, `>`, `<`）・40 桁コミット SHA・ダイジェスト固定コンテナ（`sha256:...`）・`python_module`・`needed_by` のみです。コマンド・URL・パスは拒否されるため、チップ側の記述が管理者権限で実行されることはありません。

```json
{
  "schema": "prism.toolchain/v1",
  "pdk": {"id": "ihp-sg13cmos5l", "recipe": "ihp-open-pdk", "revision": "<40 桁のコミット>"},
  "tools": [
    {"id": "ngspice", "version": "==42"},
    {"id": "magic", "version": ">=8.3.657"},
    {"id": "klayout", "version": ">=0.29.11", "python_module": true},
    {"id": "yosys", "version": ">=0.33"}
  ],
  "optional": [{"id": "opensta", "version": "*", "needed_by": ["W_dig_lay"]}],
  "containers": [{"id": "librelane", "recipe": "librelane", "digest": "sha256:<64 桁>", "needed_by": ["W_dig_lay"]}]
}
```

- 使うツールだけを宣言します（デジタル専用のチップに ngspice や Magic は不要）。
- `pdk.id` は `governance/contract.json`（`pdk`）と `intent_spec.json`（`process_pdk`）と照合され、食い違えば停止します。

## 2. 標準 3 ステップ導入手順

IHP・SKY130・GF180MCU など、どの PDK でも同じ 3 コマンドで導入・検証します：

```bash
# 1. 版・取得元・大きさ・ライセンスを確認し、固定 lock を出力（一般ユーザー、変更なし）
prism toolchain plan --root "$CHIP"

# 2. 検証済み lock から版別・読取専用ディレクトリへ導入（管理者。不足ビルド依存の導入は --install-deps）
sudo bash tools/worker/provision-toolchain.sh --lock <toolchain.lock.json> --install-deps --install-boot-mount

# 3. 実行ユーザー（prism-worker）から版と最小機能スモーク（1 トランジスタ DC・Magic tech・Yosys・KLayout pymod）を検証
prism toolchain check --root "$CHIP"
```

- 配置先は `/opt/prism-tools/<id>/<version>/` と `/opt/prism-pdk/<id>/<revision>/` に版別分離されるため、別々の PDK や版を使う複数チップが同時共存できます。
- ツールレシピはパッケージ同梱の `prism_runtime/toolchain_recipes/` からも自動解決されるため、非編集インストール（`uv sync --no-editable`）後も追加指定なしで動作します（外部固定エンジンを明示する場合は `--engine-root`）。
- `provision-toolchain.sh` は展開前に `lock_sha256` と全アーカイブの SHA-256 を検証し（`curl | sh` 不使用）、最終配置先 `--prefix` と `DESTDIR` でビルドして原子的に入替え、導入後に `prism-worker` 権限でスモークと読取専用検証を実行します。`--install-boot-mount` により WSL 再起動後も `/etc/prism-mounts.conf` から自動再マウントされます。
- 対応ツールレシピ：`ngspice`、`magic`、`klayout`、`yosys`、`opensta`、`iverilog`、`netgen`、`openvaf`（ngspice 42/43 互換の OSDI v0.3 版 `23.5.0` と OSDI v0.5 版 `24.0.3` の両方を同梱）。対応 PDK レシピ：`ihp-open-pdk`（OpenVAF `23.5.0` による OSDI v0.3 コンパイル・`.drc` 検査・`required_tool_python_modules: {"klayout": "klayout.db"}` 含む）、`sky130a`（Volare 事前ビルド `.tar.zst`）、`gf180mcu`（Ciel 事前ビルド `.tar.zst`、TT GF26g 固定版 `1689ac3f2dc763876eaf967227c7dfe831b031ae` 含む）。
- **`PRISM_PDK_ROOT` と `PDK_ROOT` の移行メモ**：`PDK_ROOT` には Magic / ngspice / LibreLane が期待する `$PDK_ROOT/<pdk_id>/libs.tech` 構成の**親ディレクトリ**が自動設定され、`PRISM_PDK_ROOT` には導入済み PDK 自身のディレクトリが渡されます。旧オラクルで `$PRISM_PDK_ROOT/<pdk_id>/...` を結合していた場合は `$PDK_ROOT/$PDK/...`（または `PRISM_PDK_ROOT` 直下）へ移行してください。
- **非 root / `sudo` 不可環境**：`/opt/prism-tools`・`/opt/prism-pdk` に加え、`~/.local/bin`・`~/.ciel/ciel/<family>/versions/<rev>`（`ciel enable --pdk-family gf180mcu 1689ac3f2dc763876eaf967227c7dfe831b031ae` 等）・`~/.volare/`・`PRISM_PDK_BASE`・`PRISM_TOOLS_BASE`・`PRISM_PDK_ROOT` も自動検出します。
- **PDK が要求する Python モジュール**：PDK レシピが `required_tool_python_modules`（例：`ihp-open-pdk` の `klayout.db`）を宣言している場合、`governance/toolchain.json` に `"python_module": true` が未記載でも `prism toolchain check` がインポート可否を自動検査し、不足時は修正手順を案内します。
- **GF180MCU の実運用メモ**：
  - ngspice の典型コーナー名は `tt` ではなく `typical`（`sm141064.ngspice typical`）です。
  - Magic バッチ実行時の `gf180mcu::ruleset` 名前空間問題はレシピの `magic_batch_prelude`（環境変数 `PRISM_MAGIC_PRELUDE`）で補完できます。
  - LibreLane 3.0.14 のオフライン・非 root 実行時は `--network=none --read-only --user $(id -u):$(id -g) -e HOME=/tmp` と `--manual-pdk --pdk-root /pdk --pdk gf180mcuD` を併用し、PDK の旧 `CELL_LIBS` との非互換を避けるためデザイン `config.yaml` で `LIB` / `STA_CORNERS` / `DEFAULT_CORNER` を明示上書きしてください。
- **オフライン環境**：取得済みアーカイブまたは PDK バンドルを置いたディレクトリを `--offline-cache <dir>` で渡します。
- **大型配置配線ツール（LibreLane 等）**：`containers` に `sha256:` ダイジェスト固定で宣言し、専用環境の Rootless Docker（`--network=none --read-only`）で検証します。

## 3. 診断・検査（Oracle）への自動受け渡し

`chip` モードでは `governance/toolchain.json` の宣言と検証が必須です：
- `prism doctor --strict` が `pdk` と `eda` を検査し、不足・版不一致・空 PDK・最小動作失敗時は必要な版・現在の版・次のコマンドを表示します。
- `prism ralplan-evidence` は Feasibility Study の前にツール検査を実行し、不足があれば LLM トークン 0 で停止します。
- `governance/contract.json` の `pdk` は `<pdk_id>` と `<pdk_id>@<revision>` の両表記に対応し、`intent_spec.json` の `process_pdk` は `<pdk_id>` を独立トークンとして含めば（例：`GF180MCU gf180mcuD / wafer.space Run 3`）照合されます。
- `_exec_oracle` は `PRISM_PDK_ROOT`・`PDK_ROOT`（`$PDK_ROOT/$PDK/libs.tech` 互換）・`PRISM_PDK_ID`・`PRISM_PDK_REVISION`・`PRISM_MAGIC_PRELUDE`・宣言版のみの `PATH`（および `PYTHONPATH` / `LD_LIBRARY_PATH`）を渡し、レシピ由来の `.spiceinit` を一時 `HOME` に自動配置します。オラクル出力の `toolchain_provenance` は L1・Work 契約スキーマで受理され、異なる版で測った結果は拒否されます。

## 4. 新しい PDK・ツールレシピの追加方法（1 ページ手順）

レシピは PRISM 本体の判定コード外（`toolchains/recipes/` または管理者指定の `--recipes-dir` / `PRISM_TOOLCHAIN_RECIPES`）に JSON データとして置きます：

1. **PDK レシピ**（`toolchains/recipes/pdk/<recipe-id>.json`）：
   - `schema: "prism.toolchain-recipe/v1"`、`kind: "pdk"`、`id`、`license`、`supported_ids`、`source`（HTTPS Git URL と概算サイズ）、`install_root_template: "/opt/prism-pdk/{pdk_id}/{revision}"`、`env_vars`、`spiceinit_lines`、`smoke_checks` を記述します。
2. **ツールレシピ**（`toolchains/recipes/tools/<tool-id>.json`）：
   - `kind: "tool"`、`binary`、`version_args`、`version_regex`、`install_root_template: "/opt/prism-tools/{id}/{version}"`、`smoke_args`、および HTTPS `url` と 64 桁 `sha256` を固定した `releases` を記述します。
3. **確認**：新しいレシピを宣言したチップで `prism toolchain plan --root "$CHIP"` を実行します。PRISM 本体のコード変更は不要です。

## 派生チップの CI

管理者は保護された設定に `PRISM_CI_SHA`（信頼する共通ワークフローのコミット）、`PRISM_EDA_RUNNER`（チップ専用の一時ランナー）、`PRISM_CI_TIMEOUT_MINUTES` を登録する。管理者が `PRISM_FROZEN=false` を設定できるのは次の 2 期間に限られる。(1) 初回凍結前で検証器配布ブランチ `prism/verification/epoch-1` が未作成の期間、(2) `prism epoch-transition` が完了（Epoch 1 の引退と全 Worker 証明書の失効確認済み）した後の Epoch 1 → 2 移行期間（`prism/verification/epoch-1` は保護維持、`prism/verification/epoch-2` は未作成）。`PRISM_FROZEN=false` への変更自体に権限解除・付与の効果はない。Epoch 1 凍結時および Epoch 2 凍結・ブランチ公開時に直ちに `PRISM_FROZEN=true` へ復帰（または上書き削除）する。移行が途中で中断した場合は変数を切り替えず、`prism epoch-transition` の再開で完了を確認する。呼出元ワークフローと必須チェックを管理側で保護し、PR の変更で別のチェックに置き換えられないようにする。

PDK、ツール、共有ライブラリをチップ管理側で用意し、専用の版別ディレクトリに固定する。ホストの資格情報、管理者鍵、台帳を公開しない。使い捨ての Linux 環境で `bwrap` が動くことを確認する。動作確認と実行で異なる版が選ばれる場合は PATH、導入先、依存ライブラリを揃えて再確認する。

### 使い捨て Self-hosted JIT EDA Runner の供給

永続資格情報や EDA/PDK 不在の標準ホストランナーに依存せず汎用チップの `prism-chip-gate.yml` を実行するには、固定コミットから lock を作成し、隔離 `proxy` + `eda-runner` イメージを構築して、PR ジョブごとに単回 JIT ランナーを供給する。

```bash
# 1. 固定コミットから toolchain.lock.json を作成（チップ内は読取専用）
prism toolchain plan --root "$CHIP" --revision "$BASE_SHA" --lock-out "$LOCK_PATH"

# 2. 隔離イメージ構築＋オフライン bwrap/読取専用プローブ＋プロファイル JSON 出力
bash tools/worker/build-eda-runner.sh --lock "$LOCK_PATH" --downloads "$DOWNLOADS" \
  --output-profile "$PROFILE_PATH" --engine-sha "$ENGINE_SHA" --ci-sha "$CI_SHA"

# 3. オフライン資格確認・設定照合・単回 PR 供給
python3 -B ci/chip_runner.py --profile "$PROFILE_PATH" --profile-sha256 "$PROFILE_SHA256" --qualify
python3 -B ci/chip_runner.py --profile "$PROFILE_PATH" --profile-sha256 "$PROFILE_SHA256" \
  --repository "$REPO" --repo-id "$REPO_ID" --runner-label "$RUNNER_LABEL" --preflight
python3 -B ci/chip_runner.py --profile "$PROFILE_PATH" --profile-sha256 "$PROFILE_SHA256" \
  --repository "$REPO" --repo-id "$REPO_ID" --runner-label "$RUNNER_LABEL" \
  --pr "$PR" --run "$RUN_ID" --base-sha "$BASE_SHA" --head-sha "$HEAD_SHA" \
  --merge-sha "$MERGE_SHA" --workflow-sha "$CI_SHA" --pr-kind "$PR_KIND" \
  --target-lock-sha256 "$LOCK_SHA256" --supply
```

- `provision-toolchain.sh` はスモーク合格後に `/opt/prism-tools/.prism-toolchain-locks/<lock_sha256>.json`（root 所有・読取専用）を記録し、`--stage-ci-wheels` / `--stage-ci-pyyaml` でオフライン wheel を `/opt/prism-tools/wheels/` に配置する。
- `prism-chip-gate.yml` は測定前に `prism toolchain ci-check` を実行し、`governance/toolchain.json`（凍結済み `work_pr` / `oracle_amendment_pr` は `base_sha`、`pre_freeze_l1` / `epoch_transition_pr` は信頼レシピのみを使う `merge_sha`）、ランナー lock スタンプ、`bwrap`、HG1 `verification.json` の `toolchain_sha256` を照合して `PRISM_CHIP_TOOLCHAIN_OK` を出力し、`PRISM_EXPECTED_TOOLCHAIN_SHA256` を `oracle-dag --pr-merge` へ引き渡す。

## 物理検証器の校正

Magic の終了値や DRC 違反ゼロだけでは空に近い GDS を見逃します。Tcl エラー、トップセル、対象層の形状、端子とデバイスの数を小規模な既知回路と照合します。Netgen では Circuits match uniquely と Property errors were found が併記される場合があります。属性不一致は独立して検出してください。

PEX の負例には、容量が出ても Nets extracted: 0 で配線抵抗が欠けた結果を含めます。期待する RC の種類、デバイス、ピン集合、接続を照合します。既存ラベルからポート属性を復元する場合も形状を変更したりピンを推測で追加したりしません。GDS の原本と SHA は保存します。BGNLIB / BGNSTR の時刻だけを除いた比較用指紋を署名対象の SHA の代わりには使えません。

SPICE PEX の校正では、`extresist` 前の C のみ抽出（`c_only`）と `flatten` + `extresist` を伴う `rc` 抽出を分離し、`design_contract.pex_policy`（`reference_netlist`）で R 縮約後のアクティブ接続と総容量の保存を照合して、Magic `< 8.3.713` における `ResReadNode` の対地容量欠落や `ResSplitX`・部分的 `extresist` 断線を検出します。`ext2spice lvs` は `cthresh` / `rthresh` を `infinite` に戻すため、しきい値指定は `ext2spice lvs` の後に置き、`ext2spice short resistor` や `scale off` との相互作用に注意してください。マルチフィンガーや HBT の `nx` 倍率整合性も確認し、未端子化の基板アイランド（`unported_substrate_islands`）・断線ポート（`severed_ports`）・1 ピンのアクティブスタブ（`dangling_active_stubs`）を拒否します。
