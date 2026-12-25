<p align="center">
  <a href="README.md">English</a> · <strong>日本語</strong> · <a href="LICENSE">Apache-2.0 License</a>
</p>

# PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal

## 概要

**PRISM** は、従来の半導体ステージゲート法が抱える「承認待ちによる開発停滞」を解消し、**AI による高速・自律的な回路探索** と **人間が短時間で本質をレビューできる高品質な Mixed-Signal IC 開発** を両立させるガバナンス・フレームワークである。

従来のステージゲート法のように各工程に人間の承認ゲートを置くと AI の反復速度が人間待機で律速され、逆にゲートを単純撤廃すると AI の主観的な自己採点・報酬ハッキング・ブロック間結合破綻・終盤での面積/電力超過による致命的な手戻りが発生する。PRISM はこれを **7 つの設計柱** と、それを下支えする **2 つの信頼基盤（YubiKey ハードウェア署名・Lean 4 形式証明）** によって解決する。

- **4 つのパッケージ責任境界**: 純粋な合否・DAG・予算・Evidence Graph・ベイズ後悔最小化規則は `prism_core`、隔離オラクル・Git・外部試行台帳・CLI・認知レビュー資料・ダッシュボードは `prism_runtime`、実 EDA 測定は `adapters`、フック強制・隔離 Worker・並列制御は `packages/pi-extension` が担う。
- **Fail-Closed 原則**: **測定の Pass、独立 CI の一致、本人の署名承認、作業の解放はそれぞれ独立した事実**であり、自動マージや失敗時の Mock 代替は一切行わない。現行版は製造提出権限を発行しない（`can_tapeout = false`）。

## 7 つの設計柱と 2 つの信頼基盤

### 7 つの設計柱

1. **ハードゲートを HG1・HG2 の 2 つに集約（待機停滞の最小化）**:
   人間の承認待機が生じるハードゲートを、本格的な計算・EDA 資源を投入する前の **HG1（仕様・契約・検証オラクル・開発計画・予算の凍結）** と、最終出荷を裁定する **HG2（テープアウト判断）** の 2 箇所だけに集約し、中間工程の人間待ち停滞を排除する。
2. **並列開発と局所失効のための Merkle DAG**:
   開発工程を実行解放条件（`unlock`）とデータ有効性依存（`bind`）を分離した非巡回 DAG として定義する。独立した `Work` ブロックを隔離 Git Worktree 上で並列開発しつつ、公開ポート値のハッシュが変化した下流ノードだけを選択的に `Stale` 化（Early Cutoff）して不要な再検証を防ぐ。
3. **品質を担保する自己完結型 Atomic Gate**:
   中間ハードゲートを撤廃しても品質を落とさないため、各 `Work` ノードに自己完結した **Atomic Gate** を課す。「HG1 凍結オラクル一致・`write_scope` 厳守・全 PVT コーナー・物理検証（DRC/LVS/PEX）・割当バジェット・テストベンチ間 DUT ハッシュ同一性」を不可分に一括判定し、部分合格での昇格を許さない。
4. **決定論的 CI/CD・Hooks・Evidence Graph による AI 主観リスクの排除**:
   Pi の Guard Hooks がサブエージェントから任意のシェル・ファイル操作ツールを剥奪し、HG1 凍結コミットから読取専用（`0o400`/`0o500`）で展開した `verify/` オラクルと独立 CI だけが合否を判定する。さらに 2 階層 **Evidence Graph $G$** と形式認知射影 $P = T(G, Q, H)$ により、AI の未検証テキスト（`origin: ai_unverified`）が主張（`Claim`）を自己証明したりリスクを隠蔽することを構造的に禁止する。
5. **Walking Skeleton（`G1`）と二層 Budget 管理による手戻り低減**:
   全 `Work` の解放経路を `G1_walking_skeleton`（最小構成による PDK/EDA フロー貫通確認）の支配下に置くことで環境・境界起因の序盤手戻りを防ぎ、厳密整数保存則（線形 `Sum` / 二乗和平方根 `RSS`・予備枠保護）に基づく **物理リソース予算** と **計算・時間予算**（トークン・CPU・USD 上限と撤退閾値）で終盤の破綻を防ぐ。
6. **DAG 上の明示的な 3 ループ（ベイズ不確実性低減と期待後悔最小化）**:
   外側 DAG の非巡回性を保ったまま、**Micro ループ**（単一 Work 内のサイジング・回路↔PEX 反復と外部ハッシュ連鎖台帳への失敗蓄積）、**Meso ループ**（下流 `Stale` 再検証コストを考慮した Work 間 Level-1 余剰バジェット移譲）、**Macro ループ**（世代間トポロジ転換・EDV 反証ガード昇格・キラーコーナー事前分布較正）を定義する。各ループの継続・終了・上位昇格は、共役ベイズ学習による不確実性低減と **期待後悔最小化（$\Delta \mathfrak{R} = \text{EVI} - c$）** で統一制御する。
7. **サブエージェントの明確な権限分離**:
   **Architect**（読取専用の戦略・計画・ドナー候補提案のみ、編集・承認不可）、**Builder**（無権限の使い捨て Worker 上で担当 `workspace/cells/<WorkID>/` の `write_scope` のみ編集可）、**Reviewer**（Builder/Architect と **異種モデルベンダー必須**・読取専用・`BLOCK` / `ESCALATE` 権のみで Approve 権なし）、**Verifier / CI**（非 LLM の決定論的計測）の権限を厳格に分離する。

### 7 つの柱を支える 2 つの信頼基盤

- **暗号学的ハードウェア署名（[YubiKey WebAuthn](docs/yubikey-hg1.ja.md) とリポジトリ外台帳）**:
  `HG1` と `HG2` における人間の最終決裁は、正規化マニフェストの SHA-256 ダイジェストに束縛され、Strict モードでは **YubiKey 実機の物理タッチによる FIDO2/WebAuthn（ES256）署名**（[`trustful`](docs/trustful-hg1.ja.md) モードでは Gatekeeper の専用端末鍵）によってリポジトリ外の台帳にのみ記録される。AI がリポジトリ内のファイルやチャット出力を書き換えて承認を偽装することはできない。
- **機械検証された形式証明（[Lean 4](docs/hg1-proof.ja.md)）**:
  ガバナンスの根幹となる 4 つの判定カーネルを Lean 4 で形式証明し、CI ごとに `prism_core` の Python 実装と全状態照合している：
  - **[HG1 権限証明](docs/hg1-proof.ja.md)**（`formal/hg1`）：登録・承認方式の不変性・取消（Revoke）・Work 解放条件。
  - **[HG2 出荷・世代分離証明](docs/hg2.ja.md)**（`formal/hg2`）：3 層出荷条件、Layer-0 違反の免除不能性、`NextEpoch` / `EarlyPivot` 時の旧承認・旧受領証の持ち越し禁止。
  - **[DAG 支配・失効証明](docs/dag-proof.ja.md)**（`formal/dag`）：`G1` Walking Skeleton 迂回不能性、`unlock` と `bind` の分離、Merkle `Stale` 伝播と Early Cutoff。
  - **[Budget 保存・移譲証明](docs/budget-proof.ja.md)**（`formal/budget`）：整数 `Sum` / `RSS` 保存則、ブロック合格からの全体収支合成、回数制限付き Level-1 余剰移譲の安全性。

## 基本的な使い方

1. **ローカルで最小デモを動かす**: 下記「[最初に試す](#最初に試す)」のコマンドで、チップ・Pi・EDA・モデル認証なしに Atomic Gate の検出〜再測定を体験する。
2. **`prism-chip-template` から新規チップリポジトリを作る**: チップ固有の PDK・検証オラクル（`verify/`）・契約（`governance/`）・設計対象（`workspace/cells/<WorkID>/`）はすべてチップ側リポジトリへ置き、PRISM 本体はチップ非依存に保つ（[エージェント起点ガイド](docs/agent-onboarding.ja.md)・[Bootstrap](BOOTSTRAP.ja.md)）。
3. **Phase 0 / HG1（開発計画・Dossier・凍結）**: `governance/plan.json`（DAG・Atomic Gate・サブエージェント権限・計算資源予算・撤退条件）を定義して `HG1_DOSSIER.md` を確認し、[trustful](docs/trustful-hg1.ja.md)（チャット委任の端末鍵）または [Strict](docs/yubikey-hg1.ja.md)（YubiKey）で承認・凍結して対象 Work を解放する。
4. **Micro / Meso ループと 3 層 HG2**: Builder は `write_scope` 内のみを編集し、PRISM が HG1 凍結コミットの `verify/` オラクルを隔離実行して Atomic Gate・[Budget / Level 1 ECO](packages/prism-cli/examples/atomic/BUDGET.ja.md) を判定する。最終段階では 3 層 [HG2](docs/hg2.ja.md)（決定論的 CI → 異ベンダー Reviewer Veto → 人間ハードウェア署名）で最終裁定を行う。

## 最初に試す

Linux / WSL2 の本体ルートで Git、Python、uv を使う。版の条件は [導入環境](BOOTSTRAP.ja.md#1-環境を確認する) へ。初回は依存取得が必要。チップ・Pi・EDA・モデル認証は不要。

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

`fast: Pass` → `over: Fail` → `pass: Pass` なら正常。典型条件で見逃した電流・電力の超過を全条件で検出し、修正後に再測定する。模擬履歴を含む一時 Git は終了時に破棄する。

承認前の判断資料を見るには、同じデモの [Walking Skeleton](packages/prism-cli/examples/atomic/README.ja.md#walking-skeleton) を使う。合成信号、予算、未検証項目と停止理由を表示する。

### コーディングエージェント（Claude Code / Codex / Antigravity）から始める

エージェント経由でこのリポジトリを開いている場合は、次のような指示をそのまま渡せます：

> 「`docs/agent-onboarding.ja.md` に沿って新しい PRISM チップ開発プロジェクトを立ち上げたい。環境と Pi の認証済みモデル（`pi --offline --list-models`）を確認し、使えるモデルから異種ベンダー構成を提案した上で、ネイティブ Linux 領域に新規チップを初期化してダッシュボードを開いて。」

対応プロバイダ（OpenAI / Anthropic / Google・Google AI Ultra・Gemini CLI / 固定 OpenRouter）や Pi への引き継ぎ手順の詳細は [エージェント起点の立ち上げガイド](docs/agent-onboarding.ja.md) を参照。

## 目的から探す

| 作業 | 参照先 |
|---|---|
| 完成像と実装順を確認する | [M3 以降の実装計画](docs/roadmap.ja.md) · [M7 の完了条件](docs/roadmap.ja.md#完了の判定) · [現行版の到達点](#現行版の到達点) |
| Claude Code / Codex / Antigravity から始める | [エージェント起点の立ち上げガイド](docs/agent-onboarding.ja.md)（環境・認証済みモデル確認〜Pi 起動まで） |
| 新規チップを作る（固定版 Bootstrap） | [Bootstrap](BOOTSTRAP.ja.md) が固定版の選択から初回コミットまでを扱う。既存チップには使わない |
| 引数・終了値・診断を調べる | [CLI 早見表](packages/prism-cli/README.ja.md#コマンド早見表) と [設定・失効](packages/prism-cli/README.ja.md#設定と失効の読み方) |
| Pi で審査する | [実行環境と原本共有](docs/worker-isolation.ja.md) → [起動・ワークフロー・証跡](packages/pi-extension/README.ja.md) |
| 進捗・予算・エージェントを見る | [ダッシュボード](docs/dashboard.ja.md)。追加指示は Pi 接続時のみ |
| 実回路を測る | [Stage 0 設計仕様](docs/Stage0.md) · [Undine の固定入力、Stage 0／1 と参照測定](packages/prism-cli/adapters/undine/README.ja.md) |
| 実チップの HG1 を進める | [審査・独立 CI・本人裁定・Freeze の順序](docs/undine-hg1.ja.md) · [runner 資格試験](docs/runner-qualification.ja.md) → [DAC Work](docs/undine-work.ja.md) |
| 承認方式を選ぶ | [Personal の状態・失効条件](docs/personal.ja.md) · [YubiKey を使う工程](docs/roadmap.ja.md#yubikey-を使う工程) · [Strict（YubiKey）](docs/yubikey-hg1.ja.md) · [trustful（端末鍵）](docs/trustful-hg1.ja.md) · [Lean 4 の保証範囲](docs/hg1-proof.ja.md) |
| 予算判定の証明範囲を確認する | [予算の保存と合成の Lean 4 証明](docs/budget-proof.ja.md) — 集計と丸め、ブロック合格からの合成、Level 1 の移譲 |
| DAG の着手条件と失効の証明範囲を確認する | [DAG の Lean 4 証明](docs/dag-proof.ja.md) — G1 の迂回防止、上流変更による失効、再検証の打切り |
| 機器を試験する | [YubiKey 単体](docs/yubikey-probe.ja.md) · [隔離 Git での実機受入](docs/yubikey-acceptance.ja.md) |
| Mock で検査を再現する | [Atomic Gate](packages/prism-cli/examples/atomic/README.ja.md) → [Budget Audit・ECO](packages/prism-cli/examples/atomic/BUDGET.ja.md) · [HG1 機械検証](docs/phase0-ci.ja.md) · [Work PR](docs/work-pr.ja.md) |
| ライセンス・セキュリティ・保守 | [Apache-2.0 License](LICENSE) · [Security Policy](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [AI 作業規約](AGENTS.ja.md) → [正本・テスト対応表・配布](CONTRIBUTING.ja.md) |

## 現行版の到達点

Stage 0 と Stage 1 は設計題材、Phase 0 は初期の骨格審査を指す。HG1 は本人による裁定で、G1 は骨格の依存関係を表す DAG 上のゲート。承認後に手動取込と有効化が完了すると G1 が凍結され、対象の作業単位（Work）に着手できる。

開発版の Personal HG1 では、登録時に **Strict**（YubiKey）または **trustful**（Gatekeeper の対話確認と専用ソフトウェア鍵）を選ぶ。裁定は Gatekeeper の[ローカル台帳](docs/personal.ja.md#対象と前提)だけに記録する。古い状態への復元は検出できず、取り消した承認が再び有効になり得る。配布済みの固定版で使えるコマンドは、その版の `prism --help` で確認する。

**[M7 本体の完了判定](docs/roadmap.ja.md#完了の判定)は本人の実機受入待ち。** 採用版は Engine `3b75940`、CI `2249f10`、手順書 `31366e9`（M7-1〜9 の本体試験、共通回帰、M9 A 層・B 層ローカル実測に合格）。判定の対象は 1 Epoch の審査から提出直前検査まで。

- **参照設計での停止**　26e の生成と独立再測定を別々の非公開 Actions で実施。発行側と Gatekeeper は[凍結した検査一覧](docs/hg2.ja.md#独立再測定の照合)のうち実測 6 件で一致し、17 件を未検証とした。実モデルの独立監査は VETO。原本から再確認した結果、`W_dac` は Fail、予算と統合は Blocked、Ship は選択不可。
- **隔離試験での成立**　適格候補と試験鍵で HG1 → Freeze → HG2 Ship → 直前検査を確認。署名だけでは提出できず、5 回の照合と 3 ZIP の検査を要する。合成した適格条件には製造上の効力がない。
- **残る本人操作**　隔離した HG2 で Windows 表示と署名対象の一致、キャンセル後の未保存、実機で署名した試験用 Ship の直前検査を確認する。[実チップの提出準備](docs/roadmap.ja.md#実チップへの適用)と [M8 の次世代設計](docs/roadmap.ja.md#m8-との境界)は別に判定する。

| 対象 | 実装済みの範囲 | 停止点 |
|---|---|---|
| Undine Stage 0 · SKY130A DAC | Epoch 1 の L1 過渡解析、外部再測定、Personal HG1、手動取込後の G1 凍結、`W_dac` の公称測定・静的収支・失効・再照合 | L3、残りの PVT、物理サインオフ、製造判断は未完了。SKY 26e は参照専用 |
| [M4〜M6 の参照バッファ](docs/buffer-bank.ja.md) | Pi の実モデルと実 PDK で候補探索、セルの物理検査と 27 条件、3 Work の移譲・失効・再測定・統合。専用 VM の組立と独立測定の照合 | 外部 Actions は未受入。容量抽出と局所密度に限定。正式な L3、製造判断、Level 2/3 の自動適用なし |
| [M9 統合受入](docs/e2e.ja.md) | A 層で試験鍵の Strict HG1、Work、27 条件、予算移譲、HG2、Epoch 2 の再審査・比較を検査。B 層ローカル実測通過 | B 層外部再測定の最終突合と C 層の実機受入が残る。製造権限なし |
| [M8 の世代交代](docs/epoch.ja.md) | 参照バッファの 4 層の知識を再構築。試験鍵の NextEpoch から公称再測定と新しい HG1 審査へ進み、知識あり・なしの 1 組を比較 | 隔離した Epoch 1 → 2 のみ。審査票・GitHub は模擬。実チップへの適用、次世代の Freeze、改善効果の一般化は対象外 |
| [参照 DAC の開発用診断](packages/prism-cli/adapters/undine/README.ja.md#参照-dac-の-pvt-診断) | 幅 2/4 µm の 27 条件の直列・Pi 並列測定と再開、[MOS 端子間電圧](packages/prism-cli/adapters/undine/README.ja.md#mos-の端子間電圧)、[電源変動・入力追従と負荷の比較](packages/prism-cli/adapters/undine/README.ja.md#電源変動と入力-high-の追従)、[固定乱数種のミスマッチ](packages/prism-cli/adapters/undine/README.ja.md#固定乱数種でのミスマッチ測定)、固定候補比較、コア GDS・DRC・LVS、同じ抽出 RC の 27 条件を再測定 | 同梱入力のみ。実モデルの探索、正式な Work の証跡、全チップの寄生検証は未完了 |
| [SKY130A 参照タイル](packages/prism-cli/adapters/undine/README.ja.md#sky130a-参照タイル) | 26e 公式 DEF 照合、GDS・LEF 生成、配線・端子・面積、[最終 GDS からの DRC・アンテナ・接続再抽出](packages/prism-cli/adapters/undine/README.ja.md#最終マスクの検査)、[6 層のクリア領域の再計算](packages/prism-cli/adapters/undine/README.ja.md#クリア領域と密度の範囲)、タイル RC の抽出と接続照合・4 µm 2 点 RC 過渡、[階層 Xschem と両マスクの独立 LVS・公称比較](packages/prism-cli/adapters/undine/README.ja.md#階層回路図と独立-lvs) | タイルの全条件 PEX、全体密度、製造用の外部 CI、正式 HG2、実提出は未完了 |
| [共通の最終ゲートと HG2 裁定規則](docs/hg2.ja.md#共通の判定規則) | 分岐・合流する複数 Work の依存評価、検査不足の識別、監査と Watchlist の照合、成果物の役割別照合。センサーの DAG と試験値で検証 | 実測の取得と必須検査の固定は設計ごとに必要。センサーの L3 や出荷は未検証 |
| [DAC の CanTapeout・HG2](docs/hg2.ja.md) | [参照便の提出準備・生成元照合](packages/prism-cli/adapters/undine/README.ja.md#参照便の提出準備と生成元照合)、[テスト ZIP と出力 24 ビットの検証](packages/prism-cli/adapters/undine/README.ja.md#テスト-zip)、[提出 ZIP の再測定と両形式の照合](docs/hg2.ja.md#提出データの再測定)、[設計原本からの再生成](packages/prism-cli/adapters/undine/README.ja.md#設計原本からの再生成)、[参照用の実 Actions・使い捨て VM での独立再測定](docs/hg2.ja.md#参照リハーサル)、参照提出物の不足一覧、[HG1 以降の Git 履歴と保護入力の再検査](docs/hg2.ja.md#設計履歴と保護入力)、[製造条件の凍結と再照合の隔離試験](docs/hg2.ja.md#製造条件を固定する新しい-hg1)、[提出専用リポジトリと生成物の照合](docs/hg2.ja.md#提出元と設計の対応)、[独立 CI の受領証と最新試行の照合](docs/hg2.ja.md#独立再測定の照合)、[Pi 監査の原本・モデル・測定対象の照合](docs/hg2.ja.md#前景監査の取得)、隔離した Work・予算・統合の依存判定、[Windows での確認と署名対象の再計算](docs/hg2.ja.md#本人確認画面の境界)、Strict 署名と最新判断の保存、ZIP 全体と各ファイルの再検査、Lean と Python の照合 | HG2 の本人実機受入が残る。実チップへの適用には全項目の発行と入力検証器、対象便の選定、保護した起動元の本番配備・提出連携が必要 |
| [参照 DAC の Micro Loop](packages/prism-cli/adapters/undine/README.ja.md#micro-loop) | 回路図で合格し、寄生抽出後に単調性を失う例を再現。固定規則で配線を修正し、原本から再生成・再測定。未収束時は反例と予算不足を記録 | 公称条件のローカル診断。実 Builder の推論、チップ全体の面積判定、予算移譲、L3 昇格は行わない |
| [参照 DAC の PEX 再現性](packages/prism-cli/adapters/undine/README.ja.md#pex-replay) | 同一 GDS の独立再抽出と初回 RC の固定再生で、原本・回路内容・公称測定値の差を検出 | 固定版 Magic で抽出値の変動を確認。正式な再現性判定と L3 昇格は未実装 |
| Undine Stage 1 · SG13G2 温度センサー | DC 掃引、理想変換、部分 RTL、面積推定と L1 資料 | 面積見積の超過は裁定を阻止する。Personal の Work 解放対象は DAC のみ |
| 新規 Mock | HG1 骨格審査と検査依頼、テストマージの照合 | 外部の宣言発行元が未接続。G1 は未凍結。Work、知見抽出（EDV）、HG2 は進めない |
| 隔離した Mock 試験 | 試験用の宣言を使う Type A 並列探索、再測定、受領証更新、Level 1 ECO、HG2 資料 | 試験履歴を運用に持ち込まない。Type B 投機、本番 ECO、正式 HG2、Epoch 遷移・Champion 更新は未実装 |

この表はソフトウェアの対応範囲を示す。特定のチップの状態は対象 SHA、測定原本、最新の CI と本人の台帳で確認する。新規導入には[非公開 Bootstrap](BOOTSTRAP.ja.md) の固定値を使う。過去の `prism-chip-template` は履歴参照に限る。
