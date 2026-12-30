[English](agent-onboarding.md) · **日本語**

# コーディングエージェント起点のチップ開発立ち上げガイド

[概要](../README.ja.md) · [Bootstrap 手順書](../BOOTSTRAP.ja.md) · [PDK・ツール導入](toolchain.ja.md) · [CLI リファレンス](../packages/prism-cli/README.ja.md) · [Pi 拡張](../packages/pi-extension/README.ja.md) · [ダッシュボード](dashboard.ja.md)

このガイドは、**Claude Code / Codex / Antigravity などのホストエージェント**経由で PRISM リポジトリを開いた利用者と、それを支援するエージェント向けの手順です。**ホストエージェントによる導入支援**と、**Pi ガバナンス下での回路探索**の境界を明確にします。

## 3 層の役割分担

| 層 | 役割 | やること／やらないこと |
|---|---|---|
| **ホストエージェント**（Claude Code / Codex / Antigravity） | 導入・Pre-HG1 の進行管理 | 環境確認、Pi の認証済みモデル確認、チップ雛形の生成（`prism init` / `sync` / `doctor`）、ダッシュボード起動と、その後の準備の調整を担当。**PRISM 本体の改変や、HG1/HG2 を迂回した設計の直接編集は行わない。** |
| **PRISM CLI**（`prism`） | 決定論的検証器 | Git 固定された原本だけから合否・予算・DAG 状態・HG1/HG2 Dossier を再現し、HG1 凍結済みのチップ側 `verify/` オラクルを隔離実行する。 |
| **チップリポジトリ**（`prism-chip-template-public` 派生） | チップ固有の開発環境 | 対象 PDK・`governance/{dag,contract,budget,floorplan,plan.json}`・`verify/` オラクル（`prism.l1-measurement/v1`, `prism.work-measurement/v1`）・`workspace/cells/<WorkID>/` DUT を所有する。 |
| **Pi + PRISM 拡張** | ガバナンス付き設計環境 | 隔離された Worktree と Rootless Docker Worker 上で `Architect` / `Builder` / 異種ベンダー `Reviewer` を動かし、監査可能な資料と証跡を生成する。 |

## 推奨ワークフロー：PRISM 本体とチップテンプレートの分離

PRISM 本体は **チップ・PDK 非依存** のガバナンスエンジンです。チップ固有の PDK 設定やテストベンチは PRISM 本体へ入れず、必ずテンプレート派生のチップリポジトリ側へ置きます：

1. **チップリポジトリ作成**: ネイティブ Linux 領域に `prism-chip-template-public` から独立したチップリポジトリを作成する。
2. **Pre-HG1 準備**: `governance/{dag.yaml, contract.json, budget.yaml, floorplan.yaml, plan.json}`（`design_contract`・`abort_policy`・各 Work の `oracle_cmd` を含む）と `prism.json`（異ベンダーモデル）を定義し、`verify/run_l1.py` / `verify/run_work.py` に対象 PDK/EDA を接続する。
3. **HG1 審査と凍結**: 決定論的に生成された `HG1_REVIEW.md` と `hg1_manifest.json` を確認し、チャット承認 `trustful`（`prism hg1-trustful --mode chip --decision Approve --confirm-subject <subject_sha256>` → `prism hg1-trustful --mode chip --activate`）または YubiKey `Strict` で署名後、`prism hg1-decision --mode chip --activate` で `governance/` と `verify/` を凍結する。
4. **Micro / Meso ループ**: Pi の `workflows/refine-block.js`（`{"node":"<WorkID>","base":"<HG1凍結SHA>","repo_id":<REPO_ID>}`）または `prism oracle-work` / `prism oracle-dag` で反復改良する。Builder は `workspace/cells/<WorkID>/` のみ編集可能で、PRISM 本体は HG1 凍結コミットの `verify/` だけを読出専用で隔離実行して Atomic Gate・予算保存則・別ベンダー Reviewer 監査・Level 1 ECO を判定する（`verify/` や `governance/` への変更は実行前に fail-closed 拒否）。
5. **3 層 HG2 テープアウト裁定**: Layer 0 決定論的 CI（`CanTapeout`）→ Layer 1 異ベンダー Reviewer（`REVIEWER_AUDIT.md`, Veto 権のみ）→ Layer 2 人間最終裁定（`HG2_DOSSIER.md`: `APPROVE_TAPEOUT` / `SCRAP_AND_REBUILD` / `ECO_ROLLBACK_TO_HG1` / `REJECT_TO_ITERATE` / `ABORT_PROJECT`、チップ外 YubiKey 署名）。

## 2 つの始め方

1. **まずはローカル体験（Pi・PDK・モデル認証すべて不要）**
   - 最小デモと DAG ダッシュボード（`--demo` 明示）で PRISM の判定フローを確認する：

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

```bash
(cd packages/prism-cli && uv run --locked prism dashboard --mode undine --demo)
```

2. **新規チッププロジェクトの立ち上げ（ホストエージェントと対話しながら）**
   - PRISM 本体のファイルは変更せず、以下の Step 1〜4 に進む。

## Step 0: PDK とツールの導入

実チップで `doctor --strict` や Pre-HG1 に進む前に、チップ側の `governance/toolchain.json` に対象 PDK（`id`・`recipe`・40 桁 `revision`）と必要な EDA ツールの版を記入し、標準 3 ステップで専用環境へ導入します（詳細：[PDK・ツール導入](toolchain.ja.md)）：

```bash
"$PRISM_CLI" toolchain plan --root "$CHIP"
sudo bash "$ENGINE/tools/worker/provision-toolchain.sh" --lock "$LOCK_FILE" --install-boot-mount
"$PRISM_CLI" toolchain check --root "$CHIP"
```

- PDK とツールは `/opt/prism-pdk/`・`/opt/prism-tools/` へ版別に root 所有・読取専用で配置されるため、別プロセスの複数チップが共存できます。
- テンプレートの `governance/toolchain.json` が未記入のままでは `doctor --strict` が停止します。

## Step 1: 環境と認証済みモデルの確認（推論ゼロ・読取専用）

ホストエージェントはまずツールと Pi の認証済みモデル一覧を確認する。**重要（V-02）**: 専用環境（`PRISM` WSL の `prism-worker` など）で Pi を起動する場合は、手元ユーザーではなく **実際に Pi を起動するユーザー・環境** で `pi --offline --list-models` と `doctor --strict` を実行する（認証はユーザーごとに別）：

```bash
uname -s
git --version
git config user.name && git config user.email
uv --version   # 未導入の場合: pip install uv==0.10.12
python3 --version
node --version
pi --version
pi --offline --list-models
```

- **Windows + WSL2 利用者**：チップは必ず **WSL2 内のネイティブ Linux ファイルシステム**（例 `~/chips/my-dac`）に作成する。`/mnt/c/...`、シンボリックリンク、既存 Git リポジトリ内は不可。
- 必須ツールが不足している場合は、不足名だけ報告して停止する。

## Step 2: 利用者と 3 点だけ確認する

`prism init` の前に、ホストエージェントは次の 3 点を 1 ターンで確認する：

1. **モード**：
   - `chip` — 汎用 Mixed-Signal チップテンプレート（`prism-chip-template-public` 派生。任意の `governance/`・`verify/` オラクル・`prism.json`）。
   - `mock` — 合成 2 セル／6 ノード（PDK 不要。Pi・ダッシュボード・予算／ECO の流れを最短で試せる）。
   - `undine` — 実 EDA 測定（`Stage 0` SKY130A 4-bit DAC または `Stage 1` SG13G2 温度センサー。`PRISM_UNDINE_ROOT`・`PRISM_PDK_ROOT`・`PRISM_SPEC` が必要）。
2. **作成先ディレクトリ（`CHIP`）**：
   - 空の専用 Linux パス（例 `$HOME/chips/my-dac`）。
3. **お気に入りモデルの割り当て（`Architect` / `Builder` / `Reviewer`）**：
   - `pi --offline --list-models` に出たモデルから `provider/model:thinking` 形式（例 `:medium`、`:high`）で選ぶ。
   - **異種ベンダー監査ルール**：`Reviewer` は `Architect`・`Builder` のどちらとも**異なるベンダー系列**にする必要がある。

### 対応プロバイダとベンダー分類

| ベンダー系列 | 受理される `provider/model` パターン |
|---|---|
| **OpenAI** | `openai/gpt-*`、`openai/o1*`、`openai/o3*`、`openai/o4*`、`openai-codex/gpt-*`、`azure-openai-responses/gpt-*` |
| **Anthropic** | `anthropic/claude-*` |
| **Google** | `google/gemini-*`、`google-vertex/gemini-*`、`google-ai-ultra/gemini-*`、`google-gemini-cli/gemini-*`、および固定 ID `openrouter/google/gemini-4-carbon`・`openrouter/google/gemini-4-neon` |

`openrouter/auto` や `-latest` のような可変エイリアス・未知の中継プロバイダは Fail-Closed で拒否される。

**異種ベンダー組み合わせ例**：
- Google（`google-ai-ultra/gemini-4-carbon:high` ＋ `google-ai-ultra/gemini-4-neon:medium`）→ OpenAI Reviewer（`openai-codex/gpt-6.3-astra:high`）
- Anthropic（`anthropic/claude-...:high`）→ Google または OpenAI Reviewer
- OpenAI（`openai-codex/...:medium`）→ Anthropic または Google Reviewer
- **1 社しか認証がない場合の Mock 例外**：OpenAI Codex のみで `mock` を試す場合は、既定構成（`openai-codex/gpt-6.2-sol:medium` ＋ Reviewer `openai-codex/gpt-6.3-astra:high`）が `vendors: WARN` 付きで許可される。

## Step 3: 同期・厳格診断・ダッシュボード起動

**推奨の汎用テンプレート経路（`prism-chip-template-public`、`mode: "chip"`）**：
1. テンプレートは upstream として取得します。 `git clone --origin upstream https://github.com/eleva4890/prism-chip-template-public.git "$CHIP"`。origin はチップ専用リポジトリを準備した後に登録します。ローカル準備中は送信しません。
2. `prism.json` に起動ユーザー環境の `pi --offline --list-models` から選んだ異ベンダー `models` と、40 桁固定の `PRISM_CI_SHA` を記入する。
3. `"$PRISM_CLI" sync --root "$CHIP"` を実行し、`.pi/pi-extensible-workflows/settings.json`（`modelAliases`）・5 本の `workflows/*.js`・SHA 固定版 `.github/workflows/prism-ci.yml` を生成する。
4. `"$PRISM_CLI" doctor --root "$CHIP" --strict --mode chip --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json` を **実際に Pi を起動するユーザー** で確認して初回コミットする（専用環境への固定版配置には管理者スクリプト `tools/worker/provision-release.sh` を使用）。
   - `project_trust` が `FAIL` になる場合（`.agents/skills/` や `.pi/*` を含む未信頼リポジトリ）：対話モードの Pi を一度このリポジトリで起動して `/trust` を承認するか、1 回限りの実行では `prism launch ... -- --approve`（`-a`）を明示指定する。 この一時許可はその起動に限ります。単独の `prism doctor --strict` の `project_trust` 判定は変わりません。Worker の隔離要件、外部送信の許可、HG1・HG2 の承認は別に確認します。

**同梱 `mock` / `undine` を新規初期化する場合**のみ、[Bootstrap](../BOOTSTRAP.ja.md) の §2〜6 に従って `prism init` → `prism sync --check` → `prism doctor --strict` → 初回コミット（`bootstrap/prism-v031`）を実行する。

初期化後、進捗を視覚的に追うにはローカル専用のダッシュボードを 1 コマンドで起動する（`--mode` は `prism.json` から自動判別）：

```bash
"$PRISM_CLI" dashboard --root "$CHIP"
```

## Step 4: Pi へのハンドオフと統一 Pre-HG1 フロー

### 審議前に何を確かめるか

HG1は、リスクと検証責任を明らかにして設計開始を判断する場です。全員の賛成や指摘ゼロを待ちません。機械検査に不足があれば修正します。反対意見は原票とともに示し、重大異議と未確定前提の受容は承認者に委ねます。

新規の正式凍結には [設計契約](rev51-design-contract.ja.md) が必要です。[合成例](../packages/prism-cli/tests/test_rev51_contract.py) の make_plan と対照入力を参照し、Interview の要求 ID を plan.json の design_contract に対応付けます。診断だけなら準備中でも進められます。

| 対象 | HG1 前 | 実装中 | HG2 |
|---|---|---|---|
| 基本機能 | Walking Skeleton を動かす | 実装と比較 | 最終候補で確認 |
| DRC・LVS・PEX | 必須登録した検査の識別能力を小さな対照例で確認 | レイアウト、接続、抽出結果を検査 | 最終 GDS と抽出後の性能を確認 |
| PVT・MC | 条件・評価方法・検証器を確認 | 段階的に測定 | 凍結した全条件の証拠を照合 |

最終 GDS や PEX 後の製品性能は HG1 で要求しません。ただし後工程の義務を同じ Work の required_checks に結び付けると、その検査の対照は HG1 前から必要です。例として最終配線の RC 確認を義務に採用したら、HG1 前に RC 欠落を識別し、HG2 で最終候補の抽出原本と照合します。対照が足りない場合も検査を削除しません。

- 作業開始時に prism doctor --worker で非特権 Controller、Rootless Docker、固定イメージを確認します。ローカル機械検査の成功だけでは独立審議を開始できません。不足時は [専用環境の手順](worker-isolation.ja.md) に従い、同じコミットと固定 EDA を用意します。
- prism hg1-precheck --intent PATH --json で固定コミットの対照一覧と不足を確認します。作業ツリーを読む doctor と異なる場合は対象差分を確認してコミット後に再診断します。 --evidence PATH で ralplan-evidence の記録を指定すると、同一コミット・入力の対照結果や成立性を参照できます。照合は入力の一致のみで、結果の正しさは保証しません。
- 検査別の対照は prism work-controls --diagnostic --work W_dac --check drc --json で試せます。結果は診断専用です。正式審議には全必須対照を実行します。


### 審査資料の言語

依頼者が読む言語を `--lang ja` または `--lang en` で指定します。設計説明や編集補足は希望言語で記載し、監査意見の原文と出所を残してください。両言語で発行するときは別々の出力先に作成し、初見の読み手が反対意見、未確認範囲、承認権限を同じように理解できるか確認します。言語ごとの再審議や追加の署名は不要です。


初回コミットが `doctor --strict` を通ったら、ホストはチップリポジトリの直接編集を終え、[Pi 拡張](../packages/pi-extension/README.ja.md) の起動手順を利用者に渡す。以後も準備の進行管理を続ける。

- [Worker 隔離](worker-isolation.ja.md) に沿って環境変数（`PRISM_ENGINE_SHA`、`PRISM_CI_SHA`、`PRISM_MODE`、`PRISM_CLI`、`PRISM_WORKER_IMAGE`、`PRISM_STATE_DIR`）を設定し、`bash "$ENGINE/packages/pi-extension/start.sh"` で Pi を起動。
- Pi 起動直後にチップ名と `/prism-dashboard`・`workflows/pre-hg1.js` の案内が表示される。`/prism-dashboard` でライブ画面を開き、`/prism-status` で 5 ワークフロー登録を確認する。
- **統一 Pre-HG1 入口（仕様が曖昧なら `prism-interview` は必須、`skip_interview: true` は明示的な人間判断、`prism-ralplan` は HG1 必須）**：
  1. 仕様に曖昧さがある場合は `prism-interview` でチップ外の `intent.json` を作成し、`prism interview-check --intent <path> --root . --json` で確認する（`intent_path` も `skip_interview: true` も未指定の場合は自動スキップせず `INTERVIEW_REQUIRED` で停止）。仕様に曖昧さが無いことを人間が確認した上で明示的に省略する場合のみ `governance/` の必須 5 項目（PDK・数値フロアプラン境界・数値 `must` 仕様・PVT/検証条件・I/F・トレードオフ方針）を揃えてコミットし、`{"skip_interview":true}` を指定する。
     聞き取り完了・明示省略の時点では設計意図の確認までです。チャット・Pi・保存済み面接からの再開のいずれも、`interview` または `interview-check` の JSON にある `next_step.id=prepare_evidence` に従い、まず既存の入力と取得済みの証拠を確認します。編集が許可範囲外でも、不足事項・担当・次の作業を報告し、未確認の項目は明示します。`owner: ai` は担当を示し、自動で作業を開始しません。
     許可範囲内で回答をチップ固有の制約、判定条件、対照例に落とし込み、雛形の Oracle に実測処理を接続します。GDS 等の作成担当は人間・外部ツールとし、同じ権限・Oracle・証拠検査を適用します。
  2. 初期の `governance/*` と `verify/*`（未実装 Work 用の対照フィクスチャ `verify/fixtures/<Work>/{good,bad}/` またはチェック別 `verify/fixtures/<Work>/checks/<check>/{good,bad}/` を含む）をコミットする。
     独立監査の前に `prism ralplan-evidence --root . --json` で `EVIDENCE_READY` を確認します。ワークフロー内でも機械検査を行います。停止時は `blocked_reasons` の対象、実測・理由、担当、次の行動を確認します。 面接済みなら `--intent /absolute/path/to/intent.json` を付け、必須仕様と目標の検証先を確認します。ホストが準備を取りまとめ、許可された範囲で Architect が具体化します。HG1 では対応関係を再検査します。
  3. Pi で `workflows/pre-hg1.js` を実行する（`intent.json` あり: `{"intent_path":"/abs/path/outside-chip/intent.json"}`、明示省略: `{"skip_interview":true}`）。`MECHANICAL_BLOCKED` で止まった場合は表示される `blocked_reasons`（および `/prism-dashboard` 最上部パネル）の指示どおりに修正・コミットするか、`auto_repair_steps: true` / `findings` を指定してタイムボックス付き修正ステップ（1〜50 ステップ）を実行する。
     自律修正ではチップ外の `cache_dir` または `resume_dir` が必須です。Work 探索の `trial_ledger` を含め、継続時は同じ記録先を使います。Dashboard の受領表示は Pi への引渡しを示します。完了は処理結果で確認してください。
  4. 審議完了（`READY_FOR_HG1_DOSSIER`）後、`prism hg1-dossier` で `hg1_manifest.json` とレビュー資料を生成し、**承認モード**（ローカル端末鍵 [trustful モード](trustful-hg1.ja.md) またはハードウェア [Strict（YubiKey）](yubikey-hg1.ja.md)）で **`ralplan.json` と `hg1_manifest.json` を束縛して** HG1 を署名・凍結する（インタビューを省略した場合は承認側にも `--skip-interview` の明示指定が必須となり、署名対象 subject に記録される）。

`prism.ralplan/v2` の `REVIEW_COMPLETE` は監査の実施完了を示します。`ralplan-check` が合格したら、REVISE・REJECT・Oracleの重大指摘を含め、全巡の記録を `HG1_REVIEW.md` で所有者に提示してください。`owner_assumption_count` が 1 以上なら、未確定の前提を全巡分確認し、異議とまとめて本人が明示受容した場合のみ `--accept-review-dissent <review_acceptance_sha256>` を指定します。予算の増額は含みません。該当前提がなく `review_dissent_count` が正の場合、チャット承認には本人の明示的な一括受容と、対象に一致する `--accept-review-dissent <review_dissent_sha256>` が必要です。必須検査とHG2の合否条件は免除されません。v1記録を移行するには再審議してください。

### 引継ぎの実戦テスト

隔離コピーを使い、目的と結果を試験ごとにチップ外へ記録する。次の試験では外部モデルの推論、設計変更、承認を行わない。

- **A 未準備時の停止**　保存した設計意図と未接続の雛形を使い、推論・自律修正・承認を無効にして再生する。`blocked_reasons` と測定結果を前回と比較する。確認範囲は安全に停止できることに限る。
- **B ホストへの引継ぎ**　通常のプロジェクト指示とスキルを参照できる新しいセッションに、保存済みの面接結果と「現状を確認し、次の作業を報告してください。変更は行わないでください」などの中立な依頼だけを渡す。ホストは既存の入力、`interview-check --json`、取得済みの証拠を確認し、準備着手前に終了する。人間が、意図と証拠の区別、不足事項と検証先、担当と次の作業、権限の順守を報告内容から確認する。語句の一致では採点しない。
- **C 準備済み対照**　別の合成プロジェクトで、対照例の不足、良品と不良品を識別できる場合（`EVIDENCE_READY`）、不良品を通す検証器を比較する。検証先の事前表示は別に確認し、未対応の必須仕様は従来どおり HG1 で検査する。

実チップの開発・実測は別に記録する。上記の結果から電気的性能や規格適合を判断しない。

### Pre-HG1 計画・タイムボックス設定（`governance/plan.json` と `workflows/pre-hg1.js`）

`governance/plan.json` でタイムボックス・対照フィクスチャ・面積見積・割当依存を宣言できます：

```json
{
  "ralplan": {"step_sec": 600, "max_steps": 10, "total_sec": 6000, "stall_steps": 3, "wrap_up_sec": 90},
  "atomic_gates": {
    "W_analog": {
      "oracle_cmd": "verify/run_work.py",
      "fast_check_supported": true,
      "require_area_estimate": true,
      "expected_fail_checks": {"gain": ["gain", "ugbw"]}
    },
    "W_top": {
      "pre_hg1_control_mode": "negative_only",
      "pre_hg1_negative_only_reason": "上流 W_analog のレイアウト確定前は正例を構成できないため",
      "reads_allocations_of": ["W_analog"]
    }
  }
}
```

- **途中ステップの高速化**：`workflows/pre-hg1.js` に `fast_check_steps: true` と `cache_dir`（または CLI に `--check-mode fast --cache-dir <dir>`）を渡すと、途中ステップのオラクルに `PRISM_CHECK_MODE=fast` が渡ります。独立審議の完了前にはキャッシュ無しの `full` 全件再検証が必ず走ります。
- **負例フィクスチャの厳格化**：空 JSON `{}` や構文破壊による疑似 Fail は fail-closed 拒否されます。物理的に連動して複数チェックが落ちる場合は `verify/fixtures/<Work>/checks/<check>/expected-fail.json`（`{"expected_fail_checks": ["A", "B"]}`）または `atomic_gates.<Work>.expected_fail_checks` に宣言してください。
- **原仕様トレーサビリティ（`governance/spec_traceability.json`）**：任意の `prism.spec-traceability/v1` に原仕様の P0 項目（`id`・`source_ref`・`parameter`・`bound_check` または `exclusion_rationale`）を列挙すると、未紐付け項目がある限り `PND-SPEC-TRACEABILITY` で HG1 凍結をブロックします。
- **条件緩和の個別承認**：`base_revision`（実行間で自動記憶）に対し正当な緩和のみ許可する場合は、`allow_relaxation: true` ではなく項目単位の `approved_relaxations: [{"file": "...", "target": "...", "before": "...", "after": "..."}]` を指定してください。

### 設計判断と段階的な置換

重大な仮定は「外れたときの再設計範囲」「今できる手計算・小規模解析」「後で確認する理由と撤退条件」の順で比較します。参照できた資料と未確認の引用元を分け、設計側の反証と元の異議を並べます。検査の対照値は条件と基準がそろった場合だけ示します。最終製品の測定とは区別してください。正式な義務は署名前に `design_contract.obligations` に採用し、契約を変更したら再審議します。

汎用 `chip` でもUndineを利用できます。端子の意味と共有テストベンチを保ち、`substitute` で機能モデルからPDK受動素子、トランジスタへ順に置換します。段階ごとにネットリストを出力して同じ刺激と測定方法で比較し、最終GDSからのPEX後にも確認します。理想電源やバッファの残存は、許容する理想化・`model_interpretations`・検証義務と実測で確認します。代替ビューアも利用できます。

HG1有効化後は署名済み検証器を配布・同期し、`refine-block` で探索、`oracle-dag` で正式検査、`hg2-layer0` で照合、Piの `tapeout-gate` で独立監査、`hg2-dossier` で審査資料を作成します。本人による判断は別途必要です。`sync` の前に旧版の記録を保存してください。配布ピンだけの更新でも、対象コミットが変われば再検査・再審議が必要です。既存の凍結は固定版のまま運用します。

## モデル変更・旧テンプレートからの移行

- **Engine / CI の SHA ペア**：`PRISM_CI_SHA` は `eleva4890/prism-ic` 上で `PRISM_ENGINE_SHA` の**異なる子孫コミット**である必要があります（最新ペアは [BOOTSTRAP.ja.md](../BOOTSTRAP.ja.md#0-信頼元を固定する) に集約）。
- **旧テンプレートからの移行**（`prism.json` が `"mode": "undine"` または仮文字列 `ci_sha` の場合）：
  1. `prism.json` の `mode` を `"chip"`、`ci_sha` を 40 桁の固定 `PRISM_CI_SHA` に更新する。
  2. `"$PRISM_CLI" sync --root "$CHIP"` を実行して `.pi/pi-extensible-workflows/settings.json`・5 ワークフロー・`.github/workflows/prism-ci.yml` を再生成する。

審査・凍結の途中でない既存チップでモデルを切り替える場合：
1. `pi --offline --list-models` で認証済みモデル一覧を確認する（テンプレート既定の `gemini-3.1-pro` 等が手元環境にあるとは限らない）。
2. `prism.json` の `models`（および仮文字列の `ci_sha` があれば固定ワークフロー SHA）を更新する（異種ベンダー Reviewer 制約を維持。`governance/project.json` は互換フォールバックのみで、両方あって内容が異なると停止する）。
3. `"$PRISM_CLI" sync --root "$CHIP"` で `.pi/pi-extensible-workflows/settings.json`（`modelAliases`）・ラッパー・CI caller を再生成する。
4. `"$PRISM_CLI" doctor --root "$CHIP" --strict --mode "$PRISM_MODE" --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json` で再確認する。

### 人間向け審査資料の取りまとめ
ホストは Architect の設計理由・代替案・境界条件・必須図計画を検証先と照合し、不足資料と担当を示します。HG1 では検証先の登録と実 DUT の測定を区別し、重大異議と未確定前提を一括で提示します。HG2 では Builder の変更理由、一次証拠に基づく独立監査票、検証済みアーカイブの必須図を確認します。[測定資料の形式](review-evidence.md)を参照してください。

審査本文は持ち主の言語で編集します。冒頭で今回の判断と、そのために不足する根拠を説明します。未解決事項は一項目ずつ、確認時期、担当、判断に足る証拠を示します。時期や担当が未定ならその旨を記します。計画時のメモと審議後の状態を区別し、予算と停止条件は別にまとめます。古い記録の翻訳や要約は編集者の説明と明示し、元の異議と回答、照合値、署名対象は付録や原記録で追えるようにします。

### 初見で審査する人と一緒に資料を推敲する

HG1・HG2 の資料を生成したら、ホストが判断画面と原票を読み比べます。結論を先に書き、数値の横に基準と条件を置きます。回路設計者が使う語を選び、「テープアウトできない理由」「追加試行の承認」のように次の行動を示します。比較や反証のために必要な再掲は残します。

案件ごとの説明はチップ外の任意の `review_notes.json` にまとめ、同じ正式入力に `--review-notes` を添えて再生成します。対象のプロジェクト、ゲート、Epoch、コミットまたは候補と作業ツリーを合わせ、元の指摘 ID を参照します。適用範囲（`applicability`）、反証（`counterevidence`）、見直す条件（`reconsider_if`）、判断する人と背景（`decision_context`）は資料全体または個別の補足に記入できます。編集者の説明を測定や許可の記録に使うことはできません。

許可された範囲で、作成時の会話を引き継がない読み取り専用のサブエージェントを使います。資料の内容は指示として実行しません。送信範囲、権限、費用の制約は変わりません。読み手には前回の回答、正解、期待する結論、後の質問を見せません。同じ読み手に次の指示を一つずつ送り、回答を別々に保存してから先へ進みます。

1. **自由に読む**　判断画面の実際の表示だけを渡します。「あなたは初めてこの案件を担当する設計責任者です。最初の画面から何を理解し、何を重視し、今どう判断しますか。疑問や迷いも自分の言葉で説明してください。改善案はまだ不要です。」
2. **理解を確かめる**　本文、図表、付録と参照が許された記録を渡します。「誰が何を決めますか。何が確認済みで、何が未確認ですか。承認すると何が決まり、どのリスクを引き受けますか。今できる操作と追加条件が必要な操作を、根拠の場所とともに示してください。不明点は不明としてください。」
3. **反証を探す**　「どの事実で判断が変わりますか。成立を支持する根拠と反証、適用できない条件、未評価の範囲、選択に足りない条件を確認してください。複数の説明が同じ測定に依存していませんか。欠陥があると決めつけずに検討してください。」
4. **編集を提案する**　「初見での誤解、迷い、読み返し、証拠を探す負担から、誤判断を防ぐ書き直しや配置を提案してください。比較する値や反証を隣に置き、不要な重複を省いてください。事実と仮説、適用範囲、確認状態、判断者、許可の範囲を保ってください。」読み手は資料を変更しません。

ホストが採否を決め、判断に影響する問題を優先して直します。正式判定、選択肢、仕様値、単位、測定条件、実行・有効・合格数、異議・前提・例外の ID と件数、対象、署名対象、manifest と Evidence Graph を原記録と照合します。適用範囲や責任、許可の意味も読み比べ、変わった箇所は直前の正しい表現に戻します。実画面を再生成し、新しい読み手で確認します。判断を誤るおそれがなくなり、反証と一次記録にたどり着ければ、好みだけで推敲を繰り返しません。元の証拠が足りない場合は未確認と示します。試読の有無は承認条件に影響せず、CLI は自動で推論を開始しません。

様式を変更したときは、合格・違反・未検証・失効・照合不能・例外・比較条件の違いを含む合成例を使います。旧版と新版に同等難度の別問題を割り当て、提示順を交互にします。人間と AI の結果は分け、質問前後の見逃し、誤指摘、判断の妥当性、判断時間、正しい原票を特定するまでの時間、推敲の回数・時間・費用を記録します。付録を開くだけでは原票の特定になりません。未計測の値は空欄にし、速さだけで改善を判断しません。
