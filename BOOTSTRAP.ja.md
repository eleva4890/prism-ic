[English](BOOTSTRAP.md) · **日本語**

# PRISM v0.3.1 — 配布手順（新規環境用）

この手順書は `mock` と固定参照設計 `undine` の初期導入用です。新規の汎用 `chip` 案件は[エージェント導入ガイド](docs/agent-onboarding.ja.md)と[チップテンプレートの README](https://github.com/eleva4890/prism-chip-template-public/blob/main/README.ja.md)から始めてください。本体の信頼済み checkout で、外部から受け取った `RUNBOOK_SHA` の本文を使う。[配布手順](CONTRIBUTING.ja.md#release)に従って検証されたコミットを取得できない場合は停止する。
**新規の空ディレクトリ専用。** 既存チップの更新は[運用前提](docs/undine-hg1.ja.md#準備と信頼境界)を確認する。ここでは模擬 Freeze、HG1 の承認、設計変更、推論、リモート登録、push、PR、マージを行わない。

チップ外の Bash で、対象パスと固定した手順書を確認する。エージェントに委ねる場合も同じ範囲で停止する。
```bash
set -euo pipefail
[[ ${RUNBOOK_SHA:?} =~ ^[0-9a-f]{40}$ && ${CHIP:?} = /* ]]
git --no-replace-objects show "$RUNBOOK_SHA:BOOTSTRAP.md"
```

## 0 信頼元を固定する
- チップ外で受け取る値はレビュー済み `RUNBOOK_SHA`（小文字16進40桁）と対象の絶対パス `CHIP`。
- ブランチ・タグ・チップ内の値は禁止。CLI と Pi 拡張は同じ engine、CI は別の固定 SHA を使う。
- `PRISM_ENGINE_TOKEN` は Actions 専用。ローカルで要求・表示・保存しない。
- トークン付き URL、`curl | sh`、認証ファイルの読み出し、対話履歴の転送は禁止。
```bash
export PRISM_ENGINE_SHA=ed43165cb20b82975904a097d4dc9d8df16625e9
export PRISM_CI_SHA=63c3aba3ce26560ba7580d8d5000ee9a4e3a02fd
```

## 1 環境を確認する
1. `uname -s` と git、uv、python3、node、npm、pi の `--version` を確認。不足なら不足名だけ報告し停止。
2. Linux / WSL2、Python 3.11+、uv 0.10.12 以上 0.11 未満、Node 22.19.0+、Pi 1.10.0 固定（1.11.0 互換、検証環境 Ubuntu 24.04）。[Worker 構築時の Node 固定値](docs/worker-isolation.ja.md#個人環境の準備)も確認する。
3. `CHIP` は通常の Linux ファイルシステム上の空の専用ディレクトリ。`/mnt/c`、リンク、既存 Git 内は禁止。
4. 空でない、`.git` がある、用途不明なら停止。削除・退避・リセットで空にしない。
5. 以降はチップ外の Bash で実行。シェルをまたぐ場合は `set -euo pipefail` と確定値・パスを再設定する。失敗時は停止。

## 2 信頼済みエンジンを隔離導入する
Git の既存認証を使う。浅い clone、既存 checkout やグローバル Pi 設定の変更は禁止。
```bash
set -euo pipefail
[[ $RUNBOOK_SHA =~ ^[0-9a-f]{40}$ && $CHIP = /* ]]
TOOLS=$(mktemp -d "$HOME/prism-tools.XXXXXXXX")
ENGINE="$TOOLS/engine"
git clone --no-checkout https://github.com/eleva4890/prism-ic.git "$ENGINE"
GIT_GRAFT_FILE=/dev/null git -C "$ENGINE" --no-replace-objects merge-base --is-ancestor "$PRISM_ENGINE_SHA" "$PRISM_CI_SHA"
GIT_GRAFT_FILE=/dev/null git -C "$ENGINE" --no-replace-objects merge-base --is-ancestor "$PRISM_CI_SHA" "$RUNBOOK_SHA"
git -C "$ENGINE" --no-replace-objects checkout --detach "$PRISM_ENGINE_SHA"
test "$(git -C "$ENGINE" rev-parse HEAD)" = "$PRISM_ENGINE_SHA"
export UV_PROJECT_ENVIRONMENT="$TOOLS/venv" UV_PYTHON_DOWNLOADS=never
cd "$ENGINE/packages/prism-cli"
uv sync --locked --no-editable --python python3
export PRISM_CLI="$TOOLS/venv/bin/prism"
test -x "$PRISM_CLI"
npm ci --prefix "$ENGINE/packages/pi-extension" --omit=dev --ignore-scripts --legacy-peer-deps --no-audit --no-fund
```
上の npm ci はキャッシュ準備用。診断・起動はその node_modules を実行せず、検証済み lock から一時領域へオフライン再構築する。チップ内で npm・uv を使わず `.env` も作らない。

## 3 モードとモデルを選ぶ
汎用 `chip` は[導入ガイド](docs/agent-onboarding.ja.md)に従い、`prism.json` と `prism-chip-gate.yml` の固定先を確認する。以下の §3〜6 は同梱の `mock` と `undine` が対象。 `pi --offline --list-models` で候補を確認し、Architect / Builder / Reviewer（`provider/model:thinking`）とアダプタをまとめて提案。
Reviewer は [識別可能な異種ベンダー](packages/prism-cli/README.ja.md#設定と失効の読み方) を優先。中継元不明は停止。同一ベンダーは以下の既定構成だけが Mock 開発例外。
Architect / Builder は `openai-codex/gpt-6.2-sol:medium`、Reviewer は `openai-codex/gpt-6.3-astra:high`。
Undine の固定値は Architect `openrouter/google/gemini-4-carbon:high`、Builder `openrouter/google/gemini-4-neon:medium`、Reviewer は上記 Astra。未認証・モデル不足なら停止する。
`mock` は合成入力のみ。`undine` は初期化時に環境と回路図の出力を照合するため、[仕様原文 `PRISM_SPEC` と EDA 環境変数](packages/prism-cli/adapters/undine/README.ja.md#新規チップの選択) が必須。
利用者の確認後に限り `PRISM_MODE`、`ARCHITECT`、`BUILDER`、`REVIEWER` を export。不足・不一致なら代替せず停止。

## 4 空のチップを生成する
```bash
spec=(); if [[ ${PRISM_MODE:?} == undine ]]; then spec=(--spec "${PRISM_SPEC:?}"); fi
"$PRISM_CLI" init --root "$CHIP" --mode "$PRISM_MODE" "${spec[@]}" --ci-sha "$PRISM_CI_SHA" \
  --architect "$ARCHITECT" --builder "$BUILDER" --reviewer "$REVIEWER" --json
"$PRISM_CLI" sync --check --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```
`governance/passes.json` の `records` は空、`.github/workflows/prism-ci.yml` は外部 `prism-gate.yml` と上記 CI SHA を参照。
差分があれば停止。自動上書き、手作業での合格入力は禁止。

## 5 厳格診断と停止条件
```bash
"$PRISM_CLI" doctor --root "$CHIP" --strict --mode "$PRISM_MODE" --engine-root "$ENGINE" \
  --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json
```
1. 非ゼロ・欠落・タイムアウトは失敗項目と対象パスだけ報告して停止。自動修正しない。
2. `ok: true`、`strict: true`、`can_promote: false`、`checks` 内の `entrypoints` が `PASS` であることを確認。
3. Mock 既定構成だけ `vendors` の WARN を許容。それ以外は全項目 PASS を要求し、Undine では `undine` の成功も確認する。
4. 他の警告、想定外のファイル、履歴・リモート、Git 作成者未設定は停止条件。設定を自動変更しない。

## 6 初回コミットのみ
生成物以外がないことを確認してステージし、§5 と同じ条件で再検査する。再検査結果を確認してから commit する。
```bash
test "$(git -C "$CHIP" branch --show-current)" = bootstrap/prism-v031
history=$(git -C "$CHIP" rev-list --all --max-count=1)
remotes=$(git -C "$CHIP" remote)
test -z "$history$remotes"
git -C "$CHIP" var GIT_AUTHOR_IDENT >/dev/null
git -C "$CHIP" var GIT_COMMITTER_IDENT >/dev/null
git -C "$CHIP" add --all
if [[ $PRISM_MODE == undine ]]; then test "$(git -C "$CHIP" ls-files | wc -l)" -eq 27; else test "$(git -C "$CHIP" ls-files | wc -l)" -eq 24; fi
git -C "$CHIP" diff --cached --check
git -C "$CHIP" diff --exit-code --quiet
"$PRISM_CLI" sync --check --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
"$PRISM_CLI" doctor --root "$CHIP" --strict --mode "$PRISM_MODE" --engine-root "$ENGINE" \
  --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json
git -C "$CHIP" commit -m 'chore: bootstrap prism v0.3.1'
remaining=$(git -C "$CHIP" status --porcelain)
test -z "$remaining"
```
`CHIP`、`TOOLS`、初回コミット SHA、診断結果、HG1 未承認を利用者に報告して終了する。
次の工程は別依頼で [Pi 起動](packages/pi-extension/README.ja.md) → [Mock 機械検証](docs/phase0-ci.ja.md) または [Undine HG1](docs/undine-hg1.ja.md) を参照する。
