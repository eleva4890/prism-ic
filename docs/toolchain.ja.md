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
- 対応ツールレシピ：`ngspice`、`magic`、`klayout`、`yosys`、`opensta`、`iverilog`、`openvaf`。対応 PDK レシピ：`ihp-open-pdk`（OSDI 自動コンパイル含む）、`sky130a`（Volare 事前ビルド `.tar.zst`）。
- **オフライン環境**：取得済みアーカイブまたは PDK バンドルを置いたディレクトリを `--offline-cache <dir>` で渡します。
- **大型配置配線ツール（LibreLane 等）**：`containers` に `sha256:` ダイジェスト固定で宣言し、専用環境の Rootless Docker（`--network=none --read-only`）で検証します。

## 3. 診断・検査（Oracle）への自動受け渡し

`chip` モードでは `governance/toolchain.json` の宣言と検証が必須です：
- `prism doctor --strict` が `pdk` と `eda` を検査し、不足・版不一致・空 PDK・最小動作失敗時は必要な版・現在の版・次のコマンドを表示します。
- `prism ralplan-evidence` は Feasibility Study の前にツール検査を実行し、不足があれば LLM トークン 0 で停止します。
- `governance/contract.json` の `pdk` は `<pdk_id>` と `<pdk_id>@<revision>` の両表記に対応し、`toolchain.json` と照合されます。
- `_exec_oracle` は `PRISM_PDK_ROOT`・`PRISM_PDK_ID`・`PRISM_PDK_REVISION`・宣言版のみの `PATH` を渡し、レシピ由来の `.spiceinit` を一時 `HOME` に自動配置します。測定結果には `toolchain_provenance` が記録され、異なる版で測った結果は拒否されます。

## 4. 新しい PDK・ツールレシピの追加方法（1 ページ手順）

レシピは PRISM 本体の判定コード外（`toolchains/recipes/` または管理者指定の `--recipes-dir` / `PRISM_TOOLCHAIN_RECIPES`）に JSON データとして置きます：

1. **PDK レシピ**（`toolchains/recipes/pdk/<recipe-id>.json`）：
   - `schema: "prism.toolchain-recipe/v1"`、`kind: "pdk"`、`id`、`license`、`supported_ids`、`source`（HTTPS Git URL と概算サイズ）、`install_root_template: "/opt/prism-pdk/{pdk_id}/{revision}"`、`env_vars`、`spiceinit_lines`、`smoke_checks` を記述します。
2. **ツールレシピ**（`toolchains/recipes/tools/<tool-id>.json`）：
   - `kind: "tool"`、`binary`、`version_args`、`version_regex`、`install_root_template: "/opt/prism-tools/{id}/{version}"`、`smoke_args`、および HTTPS `url` と 64 桁 `sha256` を固定した `releases` を記述します。
3. **確認**：新しいレシピを宣言したチップで `prism toolchain plan --root "$CHIP"` を実行します。PRISM 本体のコード変更は不要です。
