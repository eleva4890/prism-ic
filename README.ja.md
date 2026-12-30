<p align="center">
  <strong>PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal</strong><br>
  AI による高速な Mixed-Signal IC 設計と、決定論的検証・人間レビュー可能な高品質を両立するガバナンス基盤
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-22c55e"></a>
  <img alt="Status: Alpha (Non-Production)" src="https://img.shields.io/badge/status-alpha%20%C2%B7%20non--production-e6c88f">
  <img alt="Isolation: Rootless Docker" src="https://img.shields.io/badge/isolation-rootless%20docker-0ea5e9">
  <img alt="Formal Proofs: Lean 4" src="https://img.shields.io/badge/formal%20proofs-Lean%204%20(HG1%20%C2%B7%20HG2%20%C2%B7%20Budget%20%C2%B7%20DAG)-2dd4bf">
  <img alt="Signing: YubiKey WebAuthn" src="https://img.shields.io/badge/signing-YubiKey%20WebAuthn-f59e0b">
  <img alt="PDKs: SKY130A · IHP SG13G2 · GF180MCU" src="https://img.shields.io/badge/PDK-SKY130A%20%C2%B7%20SG13G2%20%C2%B7%20GF180MCU-38bdf8">
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <strong>日本語</strong> ·
  <a href="#審査資料の例">審査資料の例</a> ·
  <a href="#7-つの設計柱と-3-つの信頼基盤">7 つの柱と信頼基盤</a> ·
  <a href="#全体アーキテクチャ">アーキテクチャ</a> ·
  <a href="#最初に試す">最初に試す</a> ·
  <a href="#目的から探す">ドキュメント</a> ·
  <a href="#現行版の到達点">到達点</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="CONTRIBUTING.ja.md">Contributing</a>
</p>

[![PRISMのダッシュボード。W_frontendは合格、全体の予算チェックは保留、製造提出は不可](docs/images/dashboard-ja.png)](docs/images/dashboard-ja.png)

**ダッシュボードのデモ画面**　フロントエンド単体の検査は合格しました。全体の予算チェックは保留中で、製造には進めません。[工程のアニメーション](docs/images/prism-dag-hero.gif) · [ダッシュボードの起動方法](docs/dashboard.ja.md)

## 概要

**PRISM** は、従来の半導体ステージゲート法が抱える「承認待ちによる開発停滞」を解消し、**AI による高速・自律的な回路探索** と **人間が短時間で本質をレビューできる高品質な Mixed-Signal IC 開発** を両立させるガバナンス・フレームワークである。

従来のステージゲート法のように各工程に人間の承認ゲートを置くと AI の反復速度が人間待機で律速され、逆にゲートを単純撤廃すると AI の主観的な自己採点・報酬ハッキング・ブロック間結合破綻・終盤での面積/電力超過による致命的な手戻りが発生する。PRISM はこれを **7 つの設計柱** と、それを下支えする **3 つの信頼基盤（Rootless 隔離実行環境・YubiKey ハードウェア署名・Lean 4 形式証明）** によって解決する。

- **4 つのパッケージ責任境界**:
  - `prism_core`: 純粋な合否判定・Physical-Merkle Graph Compiler・Dependency-Frontier 状態機械・予算保存・Evidence Graph・ベイズ後悔最小化・正規整数 JSON Schema（I/O ゼロ・浮動小数点ゼロ・Lean 4 照合済）。
  - `prism_runtime`: 隔離読取専用オラクル実行・Git スナップショット・外部ハッシュ連鎖 Trial Ledger・CLI・認知 PDR/TRR レビュー資料・loopback 読取専用ダッシュボード。
  - `adapters`: 実 EDA / PDK 測定（`Undine` + SKY130A / IHP SG13G2 / GF180MCU）と決定論的 Mock 入力。
  - `packages/pi-extension`: ツール剥奪 Guard Hooks・使い捨て Rootless Worker 隔離・動的 Frontier スケジューリング・構造化サブエージェント・異種ベンダー監査連携。
- **Fail-Closed 原則**: **測定の Pass、独立 CI の一致、本人の署名承認、作業の解放はそれぞれ独立した事実**であり、自動マージや失敗時の Mock 代替は一切行わない。現行版は製造提出権限を発行しない（`can_tapeout = false`）。

## 審査資料の例

HG1 と HG2 には、それぞれ別の LDO の合成例を使っています。ダッシュボードの表示は日本語と英語で切り替えられます。審査資料は作成時に選んだ言語で表示されます。[英語の画面例を見る](README.md#design-review-samples)

### HG1 · この計画で設計を始めるか

必須仕様 2 件には検証先があり、目標仕様 1 件は未登録です。設計責任者はこの段階で着工の可否を判断します。実回路の性能は設計後に検証します。

[![HG1 の着工審査。設計責任者の判断待ちで、検証先の登録は必須仕様 2 件中 2 件、目標仕様 1 件中 0 件](docs/images/hg1-ja.png)](docs/images/hg1-ja.png)

### HG2 · なぜテープアウトできないか

SS コーナー、負荷電流 1 mA での位相余裕は **38.5°**。下限の 50° に **11.5° 足りません**。PVT は実行した 9 条件すべてで合格しましたが、残りの 36 条件は未検証です。Monte Carlo は予定の 1,000 回すべてが未実行です。

[![HG2 の審査概要。位相余裕の不足と、PVT・Monte Carlo の未検証範囲を表示](docs/images/hg2-ja.png)](docs/images/hg2-ja.png)

<details>
<summary>位相余裕のグラフを見る</summary>

技術画面では、元の縦軸の下限 40° を下回った最悪点も、軸を広げたグラフで確認できます。赤い帯は、必須条件の 50° を下回る範囲です。

[![負荷電流と位相余裕の関係。最悪値 38.5° と下限 50° を同じグラフに表示](docs/images/plot-ja.png)](docs/images/plot-ja.png)

</details>

## 7 つの設計柱と 3 つの信頼基盤

### 7 つの設計柱

1. **ハードゲートを HG1・HG2 の 2 つに集約（待機停滞の最小化）**:
   人間の承認待機が生じるハードゲートを、本格的な計算・EDA 資源を投入する前の **HG1（仕様・契約・検証オラクル・コンパイル済 DAG 計画・予算の凍結）** と、最終出荷を裁定する **HG2（テープアウト判断）** の 2 箇所だけに集約し、中間工程の人間待ち停滞を排除する。
2. **並列開発と局所失効のための Merkle DAG & Dependency-Frontier 実行**:
   開発工程を実行解放条件（`unlock`）とデータ有効性依存（`bind`）を分離した非巡回 DAG として静的コンパイルし、`write_scope` の非重複性と多段推移オーバーレイを証明する。独立した `Work` ブロックをグローバル Wave バリアのない **Dependency-Frontier スケジューラ** で動的並列実行しつつ、公開ポート値のハッシュが不変の下流ノードを `0ms` で連鎖再利用（Early Cutoff）する。
3. **品質を担保する自己完結型 Atomic Gate**:
   中間ハードゲートを撤廃しても品質を落とさないため、各 `Work` ノードに自己完結した **Atomic Gate** を課す。「HG1 凍結オラクル一致・`write_scope` 厳守・全 PVT コーナー・物理検証（DRC/LVS/PEX）・割当バジェット・テストベンチ間 DUT ハッシュ同一性」を不可分に一括判定し、部分合格での昇格を許さない。
4. **決定論的 CI/CD・Hooks・構造化出力・Evidence Graph による AI 主観リスクの排除**:
   Pi の Guard Hooks がサブエージェントから任意のシェル・ファイル操作ツールを剥奪し、終端結果（`prism schema`）は整数限定 JSON Schema と意味論不変条件で二段階検疫（構造エラーのみ最大 2 回有界修復、`VETO`/`BLOCK` の緩和禁止）する。さらに HG1 凍結コミットから読取専用（`0o400`/`0o500`）で展開した `verify/` オラクルと独立 CI だけが合否を判定し、2 階層 **Evidence Graph $G$**（`P = T(G, Q, H)`）が AI 未検証テキスト（`origin: ai_unverified`）による自己証明やリスク隠蔽を構造的に禁止する。
5. **Walking Skeleton（`G1`）と二層 Budget 管理による手戻り低減**:
   全 `Work` の解放経路を `G1_walking_skeleton`（最小構成による PDK/EDA フロー貫通確認＋物理予備余白 `>= 15%` の Feasibility Study）の支配下に置くことで環境・境界起因の序盤手戻りを防ぎ、厳密整数保存則（線形 `Sum` / 二乗和平方根 `RSS`・予備枠保護）に基づく **物理リソース予算** と **Workごとの試行上限と撤退条件**で探索を管理する。CPU時間は参考値として記録する。
6. **DAG 上の明示的な 3 ループ（ベイズ不確実性低減と期待後悔最小化）**:
   外側 DAG の非巡回性を保ったまま、**Micro ループ**（単一 Work 内のサイジング・回路↔PEX 反復と外部ハッシュ連鎖台帳への失敗蓄積）、**Meso ループ**（下流 `Stale` 再検証コストを考慮した Work 間 Level-1 余剰バジェット移譲）、**Macro ループ**（世代間トポロジ転換・EDV 反証ガード昇格・キラーコーナー事前分布較正）を定義する。各ループの継続・終了・上位昇格は、共役ベイズ学習による不確実性低減と **期待後悔最小化（$\Delta \mathfrak{R} = \text{EVI} - c$）** で統一制御する。
7. **サブエージェントの明確な権限分離**:
   **Architect**（読取専用の戦略・計画・ドナー候補提案のみ、編集・承認不可）、**Builder**（無権限の使い捨て Worker 上で担当 `workspace/cells/<WorkID>/` の `write_scope` のみ編集可）、**Reviewer**（Builder/Architect と **異種モデルベンダー必須**・読取専用・`BLOCK` / `ESCALATE` 権のみで Approve 権なし）、**Verifier / CI**（非 LLM の決定論的計測）の権限を厳格に分離する。

### 7 つの柱を支える 3 つの信頼基盤

AI エージェントの暴走、プロンプトインジェクション、またはポリシー実装のバグによってガバナンスが密かに無効化されないよう、以下の 3 つの信頼基盤を土台に据えている：

- **Rootless 隔離実行環境（[Worker 隔離](docs/worker-isolation.ja.md)）**:
  信頼できない AI 推論・試行処理は、権限・ネットワークを絞った使い捨ての **Rootless Docker** コンテナ（`prism-worker`）内で実行し、UID 分離とカーネルのピア資格情報照合によって Gatekeeper / Controller と厳密に隔てる。さらに HG1 凍結済みの `governance/` および `verify/` オラクルは一時領域 `/tmp` に読取専用（`0o400`/`0o500`）で展開し、Builder が認証情報や外部台帳に触れたりテストベンチを改ざんすることを物理的に阻止する。
- **暗号学的ハードウェア署名（[YubiKey WebAuthn](docs/yubikey-hg1.ja.md) とリポジトリ外台帳）**:
  `HG1` と `HG2` における人間の最終決裁は、正規化マニフェストの SHA-256 ダイジェストに束縛され、Strict モードでは **YubiKey 実機の物理タッチによる FIDO2/WebAuthn（ES256）署名**（[`trustful`](docs/trustful-hg1.ja.md) モードでは Gatekeeper の専用端末鍵）によってリポジトリ外の台帳にのみ記録される。AI がリポジトリ内のファイルやチャット出力を書き換えて承認を偽装することはできない。
- **機械検証された形式証明（[Lean 4](docs/hg1-proof.ja.md)）**:
  ガバナンスの根幹となる 4 つの判定カーネルを Lean 4 で形式証明し、CI ごとに `prism_core` の Python 実装と全状態照合している：
  - **[HG1 権限証明](docs/hg1-proof.ja.md)**（`formal/hg1`）：登録・承認方式の不変性・取消（Revoke）・Work 解放条件。
  - **[HG2 出荷・世代分離証明](docs/hg2.ja.md)**（`formal/hg2`）：3 層出荷条件、Layer-0 違反の免除不能性、`NextEpoch` / `EarlyPivot` 時の旧承認・旧受領証の持ち越し禁止。
  - **[DAG 支配・失効証明](docs/dag-proof.ja.md)**（`formal/dag`）：`G1` Walking Skeleton 迂回不能性、`unlock` と `bind` の分離、Merkle `Stale` 伝播と Early Cutoff。
  - **[Budget 保存・移譲証明](docs/budget-proof.ja.md)**（`formal/budget`）：整数 `Sum` / `RSS` 保存則、ブロック合格からの全体収支合成、回数制限付き Level-1 余剰移譲の安全性。

## 全体アーキテクチャ

```mermaid
flowchart LR
    subgraph PRE["Pre-HG1: 仕様明確化・独立監査"]
        IV["prism-interview (曖昧度 <= 15%)"]
        RP["prism-ralplan (Feasibility 余白 >= 15% + G1 + Graph Compiler)"]
        IV --> RP
    end

    RP --> HG1["HG1: 仕様・実行グラフ凍結 (YubiKey / 外部台帳)"]

    subgraph EXEC["Post-HG1: Rootless 隔離・動的並列実行"]
        direction TB
        FR["Dependency-Frontier 実行 (0ms Early Cutoff)"]
        AG["Atomic Gates (凍結 verify/ + DUT 同一性 + write_scope)"]
        LP["3 ループ: Micro / Meso / Macro (ベイズ期待後悔最小化)"]
        FR --> AG --> LP
    end

    HG1 --> EXEC
    EXEC --> HG2["HG2: 3 層最終判定 (CI -> 異ベンダー Veto -> YubiKey)"]

    subgraph TRUST["3 つの信頼基盤"]
        T1["Rootless Docker & 読取専用サンドボックス"]
        T2["YubiKey WebAuthn & リポジトリ外台帳"]
        T3["Lean 4 形式証明 (HG1 / HG2 / DAG / Budget)"]
    end

    TRUST -.-> PRE
    TRUST -.-> EXEC
    TRUST -.-> HG2
```

## 基本的な使い方

1. **ローカルで最小デモを動かす**: 下記「[最初に試す](#最初に試す)」のコマンドで、チップ・Pi・EDA・モデル認証なしに Atomic Gate の検出〜再測定を体験する。
2. **`prism-chip-template-public` から新規チップリポジトリを作る**: チップ固有の PDK・検証オラクル（`verify/`）・契約（`governance/`）・設計対象（`workspace/cells/<WorkID>/`）はすべてチップ側リポジトリへ置き、PRISM 本体はチップ非依存に保つ（[エージェント起点ガイド](docs/agent-onboarding.ja.md)・[Bootstrap](BOOTSTRAP.ja.md)）。
3. **Pre-HG1（`prism-interview` → `prism-ralplan`）と HG1 着工・凍結決裁**: 6 次元の IC 仕様明確度検査（`prism interview-check`、曖昧度 `<= 15%`）を通過後、**Feasibility Study**（物理余白 `>= 15%`）・**Walking Skeleton**（1 バイト改ざん拒否テスト含む `prism ralplan-evidence`）・Pre-Mortem 抜け穴対策のテストベンチ機械束縛・異ベンダー Critic 監査を一体化した審議を回し、PDR 形式の着工決裁シート（`prism hg1-dossier`）を確認して [trustful](docs/trustful-hg1.ja.md) または [Strict](docs/yubikey-hg1.ja.md)（YubiKey）で凍結・着工権限を付与する。
4. **Micro / Meso ループと 3 層 HG2**: Builder は `write_scope` 内のみを編集し、PRISM が HG1 凍結コミットの `verify/` オラクルを隔離実行して Atomic Gate・[Budget / Level 1 ECO](packages/prism-cli/examples/atomic/BUDGET.ja.md) を判定する。最終段階では 3 層 [HG2](docs/hg2.ja.md)（決定論的 CI → 異ベンダー Reviewer Veto → 人間ハードウェア署名）で最終裁定を行う。

## 最初に試す

Linux / WSL2 の本体ルートで Git、Python、uv を使う。版の条件は [導入環境](BOOTSTRAP.ja.md#1-環境を確認する) へ。初回は依存取得が必要。チップ・Pi・EDA・モデル認証は不要。

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

`fast: Pass` → `over: Fail` → `pass: Pass` なら正常。典型条件で見逃した電流・電力の超過を全条件で検出し、修正後に再測定する。模擬履歴を含む一時 Git は終了時に破棄する。

承認前の判断資料を見るには、同じデモの [Walking Skeleton](packages/prism-cli/examples/atomic/README.ja.md#walking-skeleton) を使う。合成信号、予算、未検証項目と停止理由を表示する。

### コーディングエージェント（Claude Code / Codex / Antigravity）から始める

> **計算資源と費用に関する注意**　PRISM で予算を設定しても、AI による設計探索や検証の繰り返しで計算資源を浪費し、想定外の API 料金が発生するおそれがあるため、各サービスの利用上限を事前に確認し、実行中も使用量を監視してください。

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

**HG1では、設計を始めるためにどのリスクを引き受けるかを決めます。** 機械検査が完了すれば、重大な反対意見を残したまま人間が審査できます。必須条件の不備は修正し、重大異議と未確定前提は承認者が明示的に受容します。実装後に確かめる項目は対象、担当、証拠、解消条件を契約に残します。HG2では最終候補の証拠で一件ずつ照合します。監査役の提案だけで義務は増えません。

汎用チップの新規凍結には [設計契約と署名済み検証器の配布設定](docs/rev51-design-contract.ja.md) が必要です。試験導入の対象は Epoch 1 です。既存の凍結案件は当時の固定 Engine で継続してください。診断と面接は契約の完成前にも始められます。

汎用 chip の HG1 凍結と正式な Work 解放は Epoch 1 が対象です。Epoch 2 以降は調査、計画、参考審査資料の作成まで利用できます。Mock と Undine の参照試験は従来の世代交代を維持します。

Stage 0 と Stage 1 は設計題材、Phase 0 は初期の骨格審査を指す。HG1 は本人による裁定で、G1 は骨格の依存関係を表す DAG 上のゲート。承認後に手動取込と有効化が完了すると G1 が凍結され、対象の作業単位（Work）に着手できる。

開発版の Personal HG1 では、登録時に **Strict**（YubiKey）または **trustful**（Gatekeeper の対話確認と専用ソフトウェア鍵）を選ぶ。裁定は Gatekeeper の[ローカル台帳](docs/personal.ja.md#対象と前提)だけに記録する。古い状態への復元は検出できず、取り消した承認が再び有効になり得る。配布済みの固定版で使えるコマンドは、その版の `prism --help` で確認する。

**[M7 本体の完了判定](docs/roadmap.ja.md#完了の判定)は本人の実機受入待ち。** 配布時の Engine・CI の固定値と手順書の取得方法は [BOOTSTRAP.md](BOOTSTRAP.md#0-pin-trust-roots) を参照。判定の対象は 1 Epoch の審査から提出直前検査まで。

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

この表はソフトウェアの対応範囲を示す。特定のチップの状態は対象 SHA、測定原本、最新の CI と本人の台帳で確認する。汎用 Mixed-Signal チップの新規開始は [`eleva4890/prism-chip-template-public`](https://github.com/eleva4890/prism-chip-template-public) を複製し、[エージェント起点の立ち上げガイド](docs/agent-onboarding.ja.md)（`clone → モデル選択 → sync → doctor → launch → Pre-HG1`）に従う。旧 Mock/Undine 固定版 Bootstrap は [BOOTSTRAP.ja.md](BOOTSTRAP.ja.md) を参照。
