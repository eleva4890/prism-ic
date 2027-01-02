[English](README.md) · **日本語**

# PRISM CLI リファレンス

[本体](../../README.ja.md) · [新規導入](../../BOOTSTRAP.ja.md) · [Pi](../pi-extension/README.ja.md) · [変更とテスト](../../CONTRIBUTING.ja.md)

[コマンド定義](prism_runtime/cli.py) は `prism_runtime.cli:main`。引数の詳細は `--help` と各サブコマンドの `--help` で確認する。開発時は `packages/prism-cli` で `uv run --locked prism`、固定版の運用時はチップ外の `"$PRISM_CLI"` を使う。`python3 -m prism_runtime` は同じ入口だが、導入元の診断にはインストール済みの環境が必要。


## 表示言語と面接記録

`interview`、`interview-check`、`ralplan-evidence`、`ralplan-check`、`hg1-dossier`、`hg2-dossier`、`doctor`、`launch`、`dashboard` は `--lang ja`（既定）または `--lang en` を指定できます。例として `prism interview-check --intent intent.json --lang en` は英語で確認結果を表示します。起動時は `--lang` を Pi 引数の区切り `--` より前に置きます。

審査資料は言語ごとに別の出力先へ生成してください。切り替わるのは見出し、判断の案内、表や図の固定文言です。監査原票、設計者の説明、ログ、詳細な診断や付録は元の言語で残ります。言語指定でモデルへの指示、判定、機械向け JSON、承認条件は変わりません。

面接で人間の回答として渡した `--answer` は、空白や改行を含め、チップ外の `answer_ledger.jsonl` に `raw_human_text` として残ります。秘密情報や会話全体を渡さないでください。回答の言語を明示するときだけ `--answer-lang ja` または `--answer-lang en` を指定します。表示言語からは推定しません。既存の正規化した回答は引き続き仕様に使われます。過去の記録から原文を復元することはできません。確認表で必須値、単位、試験条件、除外、委任範囲と予算を照合してください。

## コマンド早見表

`--mode` 欄は指定できる値。括弧付きは省略可、`—` はオプションなし。`sync` は宣言に従い、`dag-status` と `budget-audit` は Mock 用。**終了値 0 はその操作の成功だけ**。1 は検査結果に応じた停止、2 は不正入力・実行不能など。引数解析エラーは JSON ではなく標準エラーに出る。AI や CI は終了値だけでなく結果の種類と対象 SHA を照合する。

| コマンド | `--mode` | `--json` | 用途・対象 | 書き込み・注意点 |
|---|---|---|---|---|
| `dashboard` | mock / undine / chip | — | [開発ダッシュボード](../../docs/dashboard.ja.md)を起動 | 任意の `--report` で観測対象を指定。単独起動時は閲覧のみ |
| `init` | mock / undine / chip | 任意 | 空の専用ディレクトリに Mock・SKY130A / SG13G2・汎用 Mixed-Signal チップを生成 | Git 初期化まで。合格・コミット・remote なし。[Bootstrap](../../BOOTSTRAP.ja.md) 専用 |
| `sync` | — | 任意 | 外部生成物との照合 | `--check` は読み取りのみ、差分は 1。指定なしは既知の管理ファイルを修復 |
| `doctor` | (mock / undine / chip) | 任意 | Git・依存・導入元・Pi 登録の診断 | 一時環境で試験。運用は `--strict`。独立審議の隔離環境は `--worker` で別に確認。`--mode` 省略時は宣言を読み、JSON の `mode_source` は `project`、明示時は `explicit`。診断失敗は 1、推論なし |
| `launch` | mock / undine / chip | — | [Pi 起動スクリプト](../pi-extension/start.sh) 用 | strict 診断と同じ一時環境で [Worker の隔離](../../docs/worker-isolation.ja.md)を検査後、Pi を起動し、子プロセスの終了値を返す |
| `dag-status` | — | 任意 | `--dag`、`--snapshot`、任意の `--passes` で有効性を計算 | 読み取りのみ。履歴省略は合格なし。`Stale` でも解析成功は 0 |
| `gate-check` | mock | 任意 | [単一 Work の測定](examples/atomic/README.ja.md) | `--output` は外部の新規ディレクトリ。測定 Fail は 1。`--fast` は合格証跡なし |
| `budget-audit` | — | 任意 | [収支と ECO 候補](examples/atomic/BUDGET.ja.md) | 読み取りのみ。`flags` ありは 1、警告のない `Pending` は 0 |
| `eco` | mock | 必須 | [Level 1 再配分の検証](examples/atomic/BUDGET.ja.md#level-1-の隔離デモ) | 既定は未参照 Git オブジェクトで再検証。`--branch` のみローカル提案 ref 作成。送信・取込なし |
| `prepare` | mock | 必須 | 探索入力の取得、`--charter` で戦略を検査 | 読み取りのみ。変更前の測定 Fail を含む入力の取得自体は 0 |
| `try-design` | mock | 必須 | リンク済み Worktree で候補を試行 | 未参照 Git オブジェクトを作成。終了値でなく `lane.status` を確認 |
| `select-winner` | mock | 必須 | Git 試行オブジェクトを再構成し、全候補の再測定・選抜・監査を結合 | `ready_for_audit` は推薦前。`exhausted` / `vetoed` は 1 |
| `work-pr` | mock | 必須 | [推薦の再検証と反映](../../docs/work-pr.ja.md) | 既定は dry-run。`--branch` はローカル分岐、`--publish` のみ外部送信 |
| `hg1-intake` | undine | 必須 | 元の base 上で前景 Pi 審査の完了記録・測定・審査資料を検査 | PR のテストマージごとに取込記録を作成。裁定なし |
| `tt-stage` | — | 必須 | [参照便の提出準備](adapters/undine/README.ja.md#参照便の提出準備と生成元照合) | Git 外に呼出し YAML と一覧を出力。ライセンス指定時だけソース ZIP を作成。通信なし |
| `tt-origin` | — | 必須 | [参照便の生成元照合](adapters/undine/README.ja.md#参照便の提出準備と生成元照合) | GitHub の GET と手元の ZIP を照合。Git 外に再検査用の値を保存。起動・送信・承認なし |
| `tt-rebuild` | — | 必須 | [設計原本からの再生成](adapters/undine/README.ja.md#設計原本からの再生成) | 設計幅と固定 DEF から参照 ZIP・独立 LVS・両ストリームの検査・テスト ZIP を再生成。昇格・出荷権限なし |
| `tt-inspect` | — | 必須 | [参照便の再検査](adapters/undine/README.ja.md#参照便の再検査) | 参照 ZIP に対し、任意の提出 ZIP・独立 LVS 証跡を照合。チップ外に XML・比較結果・[テスト ZIP](adapters/undine/README.ja.md#テスト-zip) を保存。昇格・出荷権限なし |
| `tt-repo-check` | chip / undine / mock | 必須 | 役割別のリポジトリ識別・origin 診断（既定オフライン、`--online` で読取専用照合） | `chip`/TT では `prism-` 接頭辞を強制せず大小文字・記号を許容。PRISM 本体・テンプレート・Mock・トークン入り URL は拒否 |
| `tt-rename-check` | chip / undine | 必須 | リポジトリ改名後の同一 ID・所有者・SHA 照合と確認付き追記エイリアス記録 | `owner.json` と既存署名は一切改変せず保持。開発元改名と TT 提出元改名の影響（再提出要否）を区別 |
| `tt-chip-import` | — | 必須 | 既存 Tiny Tapeout リポジトリを改名せず読取専用で取込検証 | シャトル固定プロファイルに対し `info.yaml` v6・`uses_vapwr`/`uses_3v3`・デジタル端子・アナログ 3.3 V / `ua[0..5]` と実 GDSII バイナリのトップセル一致を照合（`--allow-missing-gds` は `gds_verified: false` / `ready_for_submission: false`） |
| `tt-chip-stage` | — | 必須 | シャトル固定の Tiny Tapeout プレビュー ZIP（`preview_zip`）と固定ワークフローをチップ外へ生成 | `digital` / `custom_gds` 両対応（実 GDSII トップセル一致必須）。`uses_vapwr` 正規化・push 起因 Actions/Pages 警告を表示。push・公開なし |
| `tt-chip-verify` | — | 必須 | `tt_submission` ZIP（`digital` / `custom_gds`）・厳密 JUnit `results.xml`（`--precheck-gds-sha256` 必須）・任意シャトル収録記録をオフライン検証 | 破損 XML・precheck GDS ハッシュ欠落／不一致・未知版・異シャトル流用・PR merge SHA 代用を拒否。Actions `--artifact-id`＋`--artifact-sha256` 欠如時は `unverified_local_archive` と表示。`can_tapeout: false` |
| `undine-work` | undine | 必須 | [Personal DAC Work](../../docs/undine-work.ja.md) の着手確認、測定、受領証・最新 CI の照合 | 設計は読取のみ。チップ外に保存。公称結果のみ、L3 合格なし |
| `hg1-decision` | undine / chip | 必須 | [Personal の状態と効力](../../docs/personal.ja.md) | `undine` は既定でカード準備、`chip` は `--activate`・`--status`・`--latest` および隔離 Worker 向け Gate 署名済み `--export-freeze-attestation` / `--freeze-attestation-out` を提供 |
| `hg1-trustful` | undine / chip | 必須 | [trustful の端末操作](../../docs/trustful-hg1.ja.md) | 登録・`--inspect`・`--decision`・`--activate`（任意の `--freeze-attestation-out`）・`--latest`・`--revoke`（出力済み Freeze 証明書も即時失効）。既存 Strict 登録には使えない |
| `hg1-request` | mock / undine | 必須 | HG1 検査依頼（[Mock](../../docs/phase0-ci.ja.md)・[Undine](../../docs/undine-hg1.ja.md)） | 提出物と外部 pin 必須。既定 dry-run、`--branch` はローカル ref 新規作成のみ。承認・解放なし |
| `work-receipt` | mock | 必須 | [変更前の全条件測定](../../docs/work-pr.ja.md) | Mock の受領証だけを再生成。既定 dry-run、`--branch` はローカル専用。正規の宣言発行元がない間は隔離試験限定 |
| `gate-ci` | mock / undine | 任意 | PR テストマージの再測定（[Mock](../../docs/work-pr.ja.md)・[Undine](../../docs/undine-hg1.ja.md)） | Mock の HG1・Work・受領証・Level 1 と Undine の HG1・DAC Work を差分で識別。Work 不合格または局所阻害は 1、不正入力は 2。`--actions-receipt` は固定 runner 専用 |
| `ci-verify` | mock / undine | 必須 | 外部照合（[Mock](../../docs/phase0-ci.ja.md#最新の外部実行を照合する)・[Undine HG1](../../docs/undine-hg1.ja.md)） | GitHub 読取あり。固定版・ローカル再生・最新 attempt の一致を要求。不一致や不明は 2。一致は承認ではない |
| `review` | mock / undine | 任意 | HG1 / HG2 の機械検査・審査資料 | チップは読取のみ。[Undine HG1](adapters/undine/README.ja.md) はチップ外に測定を保存。DAC の `--dac-numerics` は審査外の固定 4 条件比較のみ。`blocked` / `vetoed` は 1 |
| `distill` | mock | 任意 | `--extract` で有効な測定を抽出 | 読み取りのみ。測定ゼロは `blocked`、終了値 1 |
| `epoch-init` | mock | 任意 | 既に宣言された次世代の HG1 をプレビュー | 読み取りのみ。状態や履歴を書き換えない。終了値は `review` と同じ |
| `epoch-transition` | — | 任意 | 署名済み Epoch 1 HG2 `NextEpoch` / `EarlyPivot` 決定に基づき汎用チップ Epoch 1 → 2 移行を確定・再開 | 通常の `Revoke` と区別される `EpochTransition` で Epoch 1 Freeze を引退（原本保存）・Worker 証明書失効・`epoch_handoff.json` / 任意の公開移行証書を出力 |
| `ci-verifier` | — | 必須 | 保護ブランチ `prism/verification/epoch-{N}` を解決し PR を 3 種別（Work / Oracle Amendment / 署名付き Epoch 移行）へ分類 | `gh api` で保護状態を確認。PR 側の自己申告による Epoch や署名鍵選択を拒否 |
| `oracle-l1` | — | 任意 | チップ側 `verify/` の L1 オラクル（`prism.l1-measurement/v1`）を隔離実行 | チップは読取のみ。`blockers: []` は 0、阻害ありは 1、異常は 2。承認権限なし |
| `oracle-work` | — | 任意 | HG1 凍結済みの `verify/` Work オラクル（`prism.work-measurement/v1`）を実行 | `write_scope`・凍結 `verify/` ハッシュ・HG1 Freeze（Personal 台帳または Gate 署名済み `--freeze-attestation` / `PRISM_FREEZE_ATTESTATION`）を強制。Pass は 0、Fail は 1、違反・異常は 2 |
| `oracle-dag` | — | 任意 | 汎用チップ Merkle DAG 評価・Dependency-Frontier（既定）または Wave 並列実行・0ms Early Cutoff・任意の `integration_gate`（`I_top`）実行・Meso 移譲提案 | `--freeze-attestation`、`--receipts-in`/`--receipts-out`（`integration_results` 保持）、`--artifacts-out`（`artifact_manifest.json`）および `--pr-merge` CI 対応。全通過は 0、Fail は 1、違反は 2 |
| `hg2-layer0` | — | 任意 | `oracle-dag` 出力（＋アーカイブ成果物）を `hg2-dossier` 用の Layer-0 署名入力 JSON へ決定論的に変換 | 実測／アーカイブ GDS・PEX ハッシュを必須化（代替ハッシュ禁止）、`--artifacts-dir` を `dag_report.artifact_manifest_sha256` と照合、試行上限と記録を照合。任意の `--reacquire-out` / `--prior-holds` で決定論的義務再取得（`prism.obligation-reacquisition/v1`、未解決所見の引継ぎと `freeze_verified: true` 必須の Hold 解除）を出力。`all_can_tapeout: true` で 0、未達で 1 |
| `hg2-decision` | chip | 必須 | 汎用チップ（`chip/v1`）の Personal HG2 事前検証（`--inspect`）・Strict チャレンジ発行（`--prepare-challenge`）・署名記録（`--decision`）・出荷前検証（`--verify-preship`） | `hg2_manifest.json` 再構成・HG1 Freeze・成果物ハッシュを検証。Strict モードは二段階（`--prepare-challenge` → `--challenge-sha256`＋`--webauthn-assertion`、TTL＋単回消費）必須。`can_ship: true` は検証済み Strict YubiKey 署名のみ |
| `hg2-dossier` | — | 任意 | 3 層 HG2 マニフェスト・`REVIEWER_AUDIT.md`・`HG2_DOSSIER.md` を生成 | 承認状態を持たない純粋投影。上程可能は 0、BLOCK は 1 |
| `interview` | — | 任意 | Stage 1 仕様ヒアリングを 1 ターン実行（`--init` / `--answer` / `--decision-source human\|ai_recommended\|delegated`）し、`intent_spec.json` 更新と外部 `interview_log.jsonl` 追記を行う | チップ外へ対話ログを保存。6 次元内訳・自己採点警告・残質問を表示。準備完了で 0、継続中で 1 |
| `interview-check` | — | 任意 | Stage 1 要求仕様書（`prism.intent-spec/v3`）の 6 次元曖昧度を整数採点 | 読み取りのみ。未回答の `open_questions` がある次元は必ずブロック。6 次元表と自己採点警告を表示。曖昧度 `<= 15%` かつ全次元通過で 0、不足時は最優先質問を返して 1 |
| `hg1-precheck` | — | 任意 | 固定コミットの準備状況と対照一覧 | `can_promote: false` |
| `work-controls` | — | 任意 | --diagnostic で検査別の対照を実行 | `can_promote: false` |
| `ralplan-evidence` | — | 任意 | `verify/run_feasibility.py`・L1 Walking Skeleton・Work DAG 疎通・1 バイト改ざん拒否テストを隔離実行 | 任意の `--output` はチップ外限定。物理不成立時は即停止。全通過は 0、阻害ありは 1 任意の `--intent <外部ファイル>` で検証先の対応件数と未対応の必須仕様 ID を表示。対応件数は終了判定に影響しません。 |
| `ralplan-check` | — | 任意 | Stage 2 `prism.ralplan/v2` の審議記録・Pre-Mortem 機械束縛・異ベンダー Critic・前世代ガード引継ぎを検証 | コミットスナップショットと照合。`freeze_allowed: true` は 0、阻害ありは 1 |
| `ralplan` | — | 任意 | 端末なしで Pre-HG1 着工審査を起動・状態確認・結果回収（`run` / `status` / `collect`）。`--args <file>` をモデルを経由せず直接読み込み | チップ外フォルダへ `blueprint.json`/`challenger.json`/`critic.json`/`evidence.json`/`report.json` を出力。終了コード 0=HG1資料を作成可能（反対意見が残る場合もあります）, 1=審議未完了または機械検査による停止, 2=時間切れ/停滞, 3=内部エラー |
| `hg1-dossier` | — | 任意 | Evidence Graph SSOT（`hg1_pdr`）から `[HG1]` PDR 着工決裁 HTML・`HG1_REVIEW.md`・`hg1_manifest.json` を生成 | 承認権限を持たない純粋投影。`freeze_allowed: true` は 0、着工不可は 1 |
| `compile-graph` | — | 任意 | `dag.yaml`・`plan.json`・`budget.yaml` を静的コンパイルし、推移的 `write_scope`・爆発半径・クリティカルパス（`prism.compiled-graph/v1`）を出力 | 読み取りのみ（`--revision` または作業ツリー）。`write_scope` 重複や不整合で即停止 |
| `pre-hg1-diff` | — | 任意 | 2 コミット間の `governance/`・`verify/` の上限・コーナー・検証定数の差分を機械抽出し緩和を検知（`prism.pre-hg1-diff/v1`） | 読取専用。`--fail-on-relaxation` 指定時は緩和検知で終了コード 2 |
| `spice-check` | — | 任意 | 回路ファイル（`.spice`/`.cdl`）のドット命令注入・負値・非許可素子を検査（`prism.spice-guard/v1`） | 読取専用。適合で 0、違反で 1 |
| `schema` | — | 任意 | 全 12 種 AI 出力の構造化 JSON Schema 一覧（`--list`）・出力（`--name`）・二段階検疫（`--validate`） | `--root`/`--work` 指定時は `plan.json` の `write_scope` や割当モデルを動的 `enum` 束縛。`--validate` は合格 0、違反時は修復指示付きで 1 |
| `toolchain` | — | 任意 | チップ宣言の PDK・EDA 版に対する導入計画（`plan`、`--revision` 指定可）、実環境・最小動作検証（`check`）、CI 事前検証・provenance 束縛（`ci-check`）（[ツール導入ガイド](../../docs/toolchain.ja.md)） | チップ内は読取専用。`plan` はチップ外へ lock を出力。`check` / `ci-check` は全一致で 0、不足・版不一致・provenance 相違で 1/2 |
| `oracle-amend` | — | 任意 | HG1 凍結後のオーナー署名付き Oracle 修正（`approve` / `list`、Epoch あたり上限内での `verify/*` バグ修正、H-3） | チップ外の署名・ハッシュ連鎖台帳に記録。仕様・予算・契約の変更は拒否 |

Undine の `review` は Epoch 1 の `hg1_skeleton` のみ。`--dac-numerics` は DAC 限定で `--json` が必要。`hg1-request` と `ci-verify` の追加引数は各モードの手順に従う。DAC Work の外部照合は `undine-work --receipt` を使う。

## 試行上限と審査資料

- `cpu_observations` は工程・Work ごとの参考値です。CPU 時間と経過時間を分け、未計測の値はゼロに換算しません。試行上限、タイムアウト、隔離条件は引き続き有効です。
- 正式な設計契約では、HG1 で指定したチップ外の試行台帳を `PRISM_EPOCH_LEDGER` に設定します。`--budget-ledger` を併用する場合も同じパスを指定します。`compute_budget_status` で試行回数を確認できます。
- 再開時は試行履歴、対応する `.budget.json`、ロックと照合記録を一緒に保全してください。試行回数を確認できない場合は検証済み記録を復元します。ロックを削除して再開しないでください。読み取り専用の `--receipts-in` には同一ユーザーの `~/.local/state/prism/receipt-budgets` を使用します。
- 試行上限の超過や認証済み記録の不足では終了値 2 で停止します。`oracle-dag --status-only` は照会成功時に 0 を返します。
- キャッシュは対象コミットと隔離環境への入力が一致する場合に再利用できます。抜き取り対象と必要な統合検査は再実行します。外部ツール環境が変わった場合は `--no-cache` を指定します。
- Pi は Critic、Challenger それぞれの `schema --validate` に `--review-context <file>` で前回の指摘 ID と今回の証拠を渡します。Layer 0 失敗時は `schema --validate hg2_reviewer_audit --input <audit> --layer0 <layer0>` で同じ候補の停止状態を照合します。
- 同じキャッシュまたは再開ディレクトリを維持してください。`prism pre-hg1-diff --root . --base <commit> --full-out <新規の外部ファイル> --json` で全件を取得できます。許可する変更の `file`、`target`、`before`、`after` を省略せず JSON 配列にし、その外部ファイルを Pi の `approved_relaxations_path` に指定します。未分類の検証コード変更、述語の無条件合格化、assert の撤去・無効化には変更前後のファイル全体の SHA-256 を使用します。旧許可が一致しない場合は全件を再取得し、変更内容を確認してから許可し直してください。

## 設定と失効の読み方

- **管理境界**：[scaffold.py](prism_runtime/scaffold.py) の `generated()` が `prism.json`（互換フォールバックとして `governance/project.json`、両方あり内容相違時は停止）から `AGENTS.md`、`SKILL.md`、`.gitattributes`、`.worktreeinclude`、Pi 設定（`modelAliases`）、5 ラッパー、CI caller を生成する。`.pi/`、`workflows/`、`.github/workflows/` の未知ファイル、管理パスのリンクは停止条件。`sync` は設計・予算・`AGENTS.local.md` を修復しない。
- **信頼元**　`sync --check --ci-sha` はチップの宣言も外部の期待値と比較する。SHA 省略時は内部整合だけ。[doctor](prism_runtime/doctor.py) は固定版の Git blob・依存・Workflow 全文を照合し、検証済み npm lock から一時環境をオフライン再構築する。初回コミット前は初期入力とファイル集合、以降は Git 履歴と審査入力を検査する。`Stale` や信号・見積の未達だけなら起動できるが、審査自体は通らない。作業用ファイルは ignore 設定にかかわらずチップ外に置く。モデル一覧の確認は API 疎通試験ではない。
- **着手と有効性**：[dag.yaml](prism_runtime/templates/dag.yaml) の `unlock` は着手順序、`bind(port)` は有効性の依存。両者を合わせた閉路は禁止。密結合部分はあらかじめ 1 Work とする。L2 / L3 Work への全 unlock 経路は `G1_walking_skeleton` を経由し、G1 からは `Frozen` が必要。[矩形配置](prism_runtime/templates/floorplan.yaml) と知見ファイルも G1 の判定に影響する。
- **再検証**：[Merkle 判定](prism_core/merkle.py) は設計・公開値・種別・レベル・レシピ・環境・直接参照するポート集合と値・上流の有効性を照合する。履歴なしは `Unverified → verify`、失効は `Stale → reverify`、一致は `Valid → keep`。ただしロック中や上流未検証では `next: wait`。`locked_by` と `waiting_on` を分けて確認する。Git SHA だけの変更では一律に失効せず、上流再合格後に公開値が同じなら下流を再利用できる。
- **対応範囲**：DAG の構文と実行可能な回路モデルは別。Mock の測定は L3、所定の `design.json` 1 個、`C_if.spec` と自 Work の割当、公開 `budget` のみ。Work 間の `bind(budget)` も許可し、上流が合格するまで待つ。これは予算値の依存であり負荷の連成解析ではない。Mock の初期化・起動と HG1 / HG2 は 2 セル・6 ノードの信号モデル用。任意回路・実 EDA の合格判定には使えない。
- **記録**：`prism.snapshot/v1` と `prism.passes/v1` の合格記録は Mock 専用。Undine では空履歴以外を拒否。`records` はノードごとに最新の合格を最大 1 件保持する。Work は入力と測定、予算 Check は保存則を再検証する。宣言証跡で Work 合格を代用できない。
- **データ形式**：[読取](prism_runtime/documents.py) と [正規化](prism_core/canonical.py) は UTF-8、JSON キー順ソート、配列順保持、整数は ±(2⁵³−1) 以内。浮動小数、重複キー、明示 YAML タグ・別名は禁止。DAG のスカラーは文字列。予算・配置のみ未引用の非負 10 進整数を数値にする。

既定の Sol → Astra は Mock 限定の警告付き例外。それ以外は OpenAI 系（`openai` / `openai-codex` / `azure-openai-responses`）、Anthropic（`anthropic`）、Google 系（`google` / `google-vertex` / `google-ai-ultra` / `google-gemini-cli`）の既知のモデル名と照合し、不明な中継経路や Reviewer との同一系列を拒否する。名称検査はモデル実行主体の認証ではない。

[Bootstrap](../../BOOTSTRAP.ja.md) の OpenRouter 2 モデルは Google 系として扱う。中継サービス名だけで別ベンダーと判断しない。`auto` や可変別名は使えない。利用する Pi で本人が認証し、`pi --offline --list-models` で確認する。API キーをチップや Actions に渡さない。

`doctor --strict` で止まったら、`checks` の先頭の失敗から調べる。`engine` / `workflow` は外部 checkout・インストール済みの版と両 SHA、`workflow_host` / `entrypoints` は npm オフラインキャッシュ・登録順・ラッパー、`models` / `vendors` は Pi の利用可能モデルと役割の組合せを確認する。`sync` の差分は自動修復せず、先に信頼元と変更理由を確認する。

## Mock の初回コミット後の機械検査

`CHIP` はクリーンなチップの Git ルート。`PRISM_CLI` と `PRISM_CI_SHA` は [導入時](../../BOOTSTRAP.ja.md) の固定値。次は Epoch 1 の読み取り専用検査で、モデルを呼ばない。HG 審査には配布テンプレートの信号経路が必要。

```bash
"$PRISM_CLI" review --gate hg1_skeleton --mode mock --epoch 1 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```

初期状態では `ready_for_review`。G1 が凍結済み、または Work の履歴があれば HG1 のやり直しは `phase0_already_closed` で止まる。**新規チップでは次の 2 コマンドはそれぞれ終了値 1 が正常**。`set -e` のシェルで続けて実行しない。

```bash
"$PRISM_CLI" distill --extract --mode mock --epoch 1 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```

```bash
"$PRISM_CLI" review --gate hg2_tapeout --mode mock --epoch 1 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```

[審査 Runtime](prism_runtime/reviews.py) は測定時の Git、着手条件、変更範囲、BuildSpec を復元し、独立した Mock 再測定を照合する。`--submission` は `facts_sha256` と構造化回答を標準入力で受ける（64 KiB まで、返却 JSON は 256 KiB まで）。審査中の HEAD 変更は拒否する。AI を含む手順、EDV と成果物は [Pi](../pi-extension/README.ja.md) を参照。

Epoch は 1〜32。例として `epoch-init --mode mock --epoch 2 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --from governance/knowledge/epoch_001.json` は、Epoch 2 の宣言と直前の `KnowledgePacket.json` 相当の封筒（`packet`・`votes`・`sha256`）が指定パスにコミット済みの場合のみ使う。`--root` が相対パスの基準。全過去世代の Git 履歴・投票を再検査する。自動遷移ではない。

## 探索の入出力

[Pi の Type A 探索](../pi-extension/README.ja.md) が呼ぶ 3 コマンド。共通で `--mode mock --node <Work> --base <変更前SHA> --ci-sha <外部WorkflowのSHA> --json` が必須。入力 JSON は 100 KiB 以下。`--base` と `--ci-sha` は別のリポジトリの SHA。

| 操作 | 入力 | 判定・出力 |
|---|---|---|
| `prepare` | なし | 変更前の全条件測定（探索の Stage 1）、契約、DUT、固定 TB、環境、適用可能な知見を `context` と `context_sha256` で返す |
| `prepare --charter` | 標準入力 `{context_sha256, charter}` | 同一の全条件 Fail と戦略を検査。以降もこの 2 項目が必要 |
| `try-design` | 標準入力に `topology_class, proposals` を追加 | `retry` のみ再提案可。`passed` / `early_abort` / `infeasible` / `exhausted` は終端 |
| `select-winner --candidates -` | 標準入力に `lanes` を追加。監査時はさらに `audit: {selection_sha256, report}` | ファイル指定も可。試行の親・戦略・提案履歴・設計・測定を再検証する。監査前の `winner` は null |

`prepare` は `prism.search-context/v2` と戦略・監査用 `schemas`、`prepare --charter` は戦略別の提案スキーマを返す。`review` / `distill` も分析可能時に `schemas` を返す。スキーマは生成の補助で、最終検査は CLI が行う。

再提案時は直前の `retry` オブジェクトを標準入力に加え、同じ応答でホストが保持した `retry_sha256` を別引数 `--retry-sha256` で渡す。前の失敗だけを保存 trace から再投影する。Stage 1 と履歴の再確認は各呼出しで行い、選抜・Work PR はこのキャッシュを受け取らず全試行を再測定する。

[選抜規則](prism_core/search.py) は全条件に合格した終端レーンだけを比較する。4 軸コストと最悪相対余裕でパレート集合を作り、最悪相対余裕が最大の案を選ぶ。同点なら面積・電流・電力・雑音・構造名の昇順。最終回の全条件 Fail が予算違反だけなら同じ測定から ECO 候補を算出する。合格の代用にはしない。

## 汎用チップのHG1審議

`prism.ralplan/v2` の `REVIEW_COMPLETE` は監査の実施完了を示します。`ralplan-check` が合格したら、REVISE・REJECT・Oracleの重大指摘を含め、全巡の記録を `HG1_REVIEW.md` で所有者に提示してください。両フラグが false の前提は全巡分を確認し、異議とまとめて本人が明示受容した場合のみ `--accept-review-dissent <review_acceptance_sha256>` を指定します。予算の増額は含みません。該当前提がなく `review_dissent_count` が正の場合、チャット承認には本人の明示的な一括受容と、対象に一致する `--accept-review-dissent <review_dissent_sha256>` が必要です。必須検査とHG2の合否条件は免除されません。v1記録を移行するには再審議してください。
