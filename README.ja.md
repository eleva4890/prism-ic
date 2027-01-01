<p align="center">
  <strong>PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal</strong><br>
  不確実性を隠さず設計契約として凍結し、AI の高速自律探索と人間の技術判断を両立させる Mixed-Signal IC 設計ガバナンス基盤
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-22c55e"></a>
  <a href="https://github.com/eleva4890/prism-ic/releases/tag/v5.4.1"><img alt="PRISM Rev.5.4.1 Alpha" src="https://img.shields.io/badge/release-Rev.5.4.1%20Alpha-b45309"></a>
  <img alt="Generic chip flow: Epoch 1–2" src="https://img.shields.io/badge/chip-Epoch%201%E2%80%932-306895">
  <img alt="Isolation: Rootless Docker" src="https://img.shields.io/badge/isolation-rootless%20docker-0ea5e9">
  <img alt="Formal Proofs: Lean 4" src="https://img.shields.io/badge/formal%20proofs-Lean%204%20(HG1%20%C2%B7%20HG2%20%C2%B7%20Budget%20%C2%B7%20DAG)-2dd4bf">
  <img alt="Strict signing: YubiKey WebAuthn" src="https://img.shields.io/badge/Strict-YubiKey%20WebAuthn-f59e0b">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3b82f6">
  <img alt="PDK recipes: SKY130A · IHP SG13G2 · GF180MCU" src="https://img.shields.io/badge/PDK%20recipes-SKY130A%20%C2%B7%20SG13G2%20%C2%B7%20GF180MCU-38bdf8">
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <strong>日本語</strong> ·
  <a href="#7-つの設計柱と-3-つの信頼基盤">7 つの柱と信頼基盤</a> ·
  <a href="#全体アーキテクチャ">アーキテクチャ</a> ·
  <a href="#最初に試す">最初に試す</a> ·
  <a href="#審査資料の例">審査資料の例</a> ·
  <a href="#目的から探す">ドキュメント</a> ·
  <a href="#現行版の到達点">到達点</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="CONTRIBUTING.ja.md">Contributing</a>
</p>

**Rev.5.4.1 はアルファ版（評価用）です。** 合成例で設計探索と HG1・HG2 の審査手順を試せます。実チップの設計開始から製造提出までの一連の運用は未実証です。[確認済みの範囲](#現行版の到達点)

[![PRISMのダッシュボード。W_frontendは合格、チップ全体の物理予算チェックは保留、製造提出は不可](docs/images/dashboard-ja.png)](docs/images/dashboard-ja.png)

**ダッシュボードのデモ画面（Mock）**　フロントエンド単体の検査は合格しました。チップ全体の物理予算チェックは保留中で、製造には進めません。[工程のアニメーション](docs/images/prism-dag-hero.gif) · [ダッシュボードの起動方法](docs/dashboard.ja.md)

## 概要

Mixed-Signal IC 設計に AI エージェントを導入すると、開発現場は二つの破綻のあいだに立たされます。従来のステージゲート法のように各工程に人間の承認会議を置けば、AI の反復速度は「承認待ち」によって人間時間に律速されます。かといってゲートを外して AI に自律探索を委ねれば、都合の良い公称条件だけでの自己採点（報酬ハッキング）、検証条件の緩和、レイアウト・寄生抽出（PEX）やブロック間結合での終盤破綻、そして未確認の物理特性をもっともらしい文章で合格に見せかける自己証明が起きます。

**PRISM** は、この二律背反を解くための **設計契約・検証ガバナンス基盤** です。根底にある理念は一貫しています——**「AI に合否を自己採点させず、人間に中間工程の待機を強いない。着工前の不確実性はゼロを装うのではなく可視化して凍結し、検証する責任を最後まで失わせない」**。

1. **HG1（設計契約凍結審査）—「懸念ゼロ」ではなく「リスクと検証責任」を可視化して凍結する**
   レイアウトや寄生抽出を経る前の Mixed-Signal 回路で、不確実性をすべて解消することは不可能です。全員一致や指摘ゼロを着工条件にすれば、不毛な議論か根拠のない楽観に陥ります。**HG1** は懸念を消す場ではなく、**未確認の物理仮定、異種ベンダー監査からの重大な反対意見、検証器の不良識別能力（対照試験）、後工程で誰が何をどの証拠で確認するか（検証義務）** を明るみに出し、設計責任者が引き受けるリスクを明示して **設計契約** を凍結するゲートです。
2. **設計探索 — 凍結された物理検証条件の下で AI が高速に反復する**
   HG1 の凍結から最終審査までの通常探索では、中間承認による待機はありません。隔離環境上の AI（Builder）は許可された担当範囲（`write_scope`）だけを編集し、読取専用で展開された独立検証器が測定して、PRISM が凍結済みの仕様・物理予算（`Sum` / `RSS`）・証拠との整合性を機械照合します。AI の未検証の説明が合格証拠に昇格することは構造的に禁止されます。
3. **HG2（テープアウト審査）— 最終候補の一次証拠から約束の履行を確認する**
   最終実装の測定結果、物理検証、仕様限界に対する余裕（「合格・余裕なし」の明示を含む）、回路図・最終 GDS の同一性、そして HG1 から引き継いだ検証義務を一件ずつ照合します。設計責任者が残留リスクを評価し、製造提出（テープアウト）の可否を最終判断します。

> **HG1 で不確実性を受け入れても、最終製品の必須検証は免除されません。検証を後工程に移しても、検証する責任は残ります。**

### 担当と責任

| 担当 | 役割と権限境界 |
|---|---|
| **人間（設計責任者）** | 要求と許容するリスクを決め、**HG1** での着工（設計契約の凍結）と **HG2** での製造提出の可否を最終決裁します（リポジトリ外台帳・ハードウェア／端末鍵署名）。 |
| **検証器・PRISM・独立 CI** | 凍結した検証器が測定し、PRISM が仕様・物理予算・証拠・検証義務・権限を機械照合します。独立 CI は対象の変更を別環境で検査します。 |
| **AI（Architect / Builder / 異種ベンダー Reviewer）** | Architect が計画を立て、Builder が `write_scope` 内で回路を探索し、別ベンダーの Reviewer が根拠を吟味して異議を示します。**AI は合否判定権・検証器編集権・自己承認権を一切持ちません。** |

> [!IMPORTANT]
> **Fail-Closed と製造提出の境界**: 測定の合格、独立 CI の一致、本人の署名、作業の開始許可はそれぞれ独立した事実であり、失敗時の Mock 代替や自動マージは行いません。技術判定（`can_tapeout` / `all_can_tapeout`）は技術要件の充足状況を示すのみで製造提出を許可せず、Trustful の提出直前照合はリハーサルとして出荷許可を発行しません（`can_ship = false`）。

## 7 つの設計柱と 3 つの信頼基盤

### 7 つの設計柱

1. **ハードゲートを HG1・HG2 の 2 つに集約（待機停滞の最小化）**:
   人間の承認待機が生じる通常のハードゲートを、探索資源を本格投入する前の **HG1（設計契約凍結審査：要求・検証契約・物理予算・検証義務の凍結）** と、最終候補を審査する **HG2（テープアウト審査）** の 2 箇所だけに集約し、中間工程の承認待ち停滞を排除します。設計中の検証器修正（Oracle Amendment）や例外受容には、それぞれ独立した署名・承認手続きを用います。
2. **並列開発と局所失効のための Merkle DAG & Dependency-Frontier 実行**:
   開発工程を実行解放条件（`unlock`）とデータ有効性依存（`bind`）を分離した非巡回 DAG として静的コンパイルし、`write_scope` の非重複性と多段推移オーバーレイを検証します。独立した `Work` ブロックをグローバル Wave バリアのない **Dependency-Frontier スケジューラ** で動的並列実行しつつ、公開ポート値のハッシュが不変の下流ノードを `0ms` で連鎖再利用（Early Cutoff）し、失敗時は推移的依存先のみを局所検疫します。
3. **品質を担保する自己完結型 Atomic Gate**:
   中間ハードゲートを撤廃しても品質を落とさないため、各 `Work` ノードに自己完結した **Atomic Gate** を課します。「HG1 凍結オラクル一致・`write_scope` 厳守・凍結した PVT 条件・契約で必須とした物理検証（DRC/LVS/PEX 等）・割当物理バジェット・テストベンチ間 DUT ハッシュ同一性（`dut_sha256`）」を不可分に一括判定し、部分合格での昇格を許しません。
4. **決定論的 CI/CD・Guard Hooks・構造化出力・Evidence Graph による AI 主観リスクの排除**:
   Pi の Guard Hooks がサブエージェントから任意のシェル・ファイル操作ツールを剥奪し、終端結果（`prism schema`）は正規整数 JSON Schema と意味論不変条件で二段階検疫（構造エラーのみ最大 2 回有界修復、`VETO`/`BLOCK` の緩和禁止）します。さらに HG1 凍結コミットから読取専用（`0o400`/`0o500`）で隔離展開した `verify/` オラクルと独立 CI だけが合否を判定し、2 階層 **Evidence Graph $G$**（`P = T(G, Q, H)`）が AI 未検証テキスト（`origin: ai_unverified`）による自己証明やリスク隠蔽を構造的に禁止します。
5. **Walking Skeleton（`G1`）と物理予算・試行上限による手戻り抑止**:
   全 `Work` の解放経路を `G1_walking_skeleton`（最小の実行可能な機能モデルと接続、PDK/EDA 実行経路、検証器の良品・不良品対照、物理成立性の確認）の支配下に置き、環境や境界不整合による序盤の手戻りを防ぎます。物理予算（厳密整数の線形 `Sum` / 二乗和平方根 `RSS`）は既定で 15% の予備枠を保護し（別設定は `reserve_policy` に根拠を凍結）、探索は認証付き台帳による Work ごとの試行上限と撤退条件で管理します（CPU 時間は参考値として記録）。
6. **DAG 上の明示的な 3 ループ（ベイズ不確実性低減と期待後悔最小化）**:
   外側 DAG の非巡回性を保ったまま、**Micro ループ**（単一 Work 内のサイジング・回路↔PEX 反復と外部ハッシュ連鎖台帳への失敗蓄積）、**Meso ループ**（下流 `Stale` 再検証コストを考慮した Work 間 Level-1 余剰バジェット移譲）、**Macro ループ**（世代間トポロジ転換・EDV 反証ガード昇格・キラーコーナー事前分布較正）を定義します。各ループの継続・終了・上位昇格は、共役ベイズ学習による不確実性低減と **期待後悔最小化（$\Delta \mathfrak{R} = \text{EVI} - c$）** で統一制御します（現行アルファ版では、汎用 `chip` の正式凍結は Epoch 1 および署名済み Epoch 1 → 2 移行を対象とし、Epoch 3 以降は保留です）。
7. **サブエージェントの明確な権限分離**:
   **Architect**（読取専用の戦略・計画・ドナー候補提案のみ、編集・承認不可）、**Builder**（無権限の使い捨て Worker 上で担当 `workspace/cells/<WorkID>/` の `write_scope` のみ編集可）、**Reviewer**（Builder/Architect と **異種モデルベンダー必須**・読取専用・`BLOCK` / `ESCALATE` および異議記録のみで承認権なし）、**Verifier / CI**（非 LLM の決定論的計測と照合）の権限を厳格に分離します。

### 7 つの柱を支える 3 つの信頼基盤

AI エージェントの暴走、プロンプトインジェクション、またはポリシー実装のバグによってガバナンスが密かに無効化されないよう、以下の 3 つの信頼基盤を土台に据えています。

- **Rootless 隔離実行環境（[Worker 隔離](docs/worker-isolation.ja.md)）**:
  信頼できない AI 推論・試行処理は、権限とネットワークを絞った使い捨ての **Rootless Docker** コンテナ（`prism-worker`）内で実行し、UID 分離とカーネルのピア資格情報照合によって Gatekeeper / Controller と厳密に隔てます。さらに承認済みの `governance/` および `verify/` オラクルは一時領域 `/tmp` に読取専用（`0o400`/`0o500`）で展開し、Builder が署名鍵や外部台帳に触れたりテストベンチを改ざんすることを物理的に阻止します。
- **暗号学的署名とリポジトリ外台帳（[署名と台帳](docs/personal.ja.md) · [Strict: YubiKey WebAuthn](docs/yubikey-hg1.ja.md) · [Trustful: 端末鍵](docs/trustful-hg1.ja.md)）**:
  `HG1` と `HG2` における人間の最終決裁は、正規化マニフェストの SHA-256 ダイジェストに束縛され、Strict モードでは **YubiKey 実機の物理タッチによる FIDO2/WebAuthn（ES256）署名**（Trustful モードでは Gatekeeper の専用端末鍵）によってリポジトリ外の台帳にのみ記録されます。AI がリポジトリ内のファイルやチャット出力を書き換えて承認を偽装することはできません（なお個人用のローカル台帳単独では、ディスク全体を過去の状態へ戻す操作は検出できません）。
- **機械検証された形式証明（Lean 4）**:
  ガバナンスの根幹となる 4 つの判定カーネルを Lean 4 で形式証明し、CI ごとに `prism_core` の Python 実装と照合しています（測定値の精度や物理モデルの妥当性自体は形式証明の対象外であり、検証器の対照試験と実測証拠で確認します）：
  - **[HG1 権限証明](docs/hg1-proof.ja.md)**（`formal/hg1`）：登録・承認方式の不変性・取消（Revoke）・Work 解放条件。
  - **[HG2 出荷・世代分離証明](docs/hg2.ja.md)**（`formal/hg2`）：3 層出荷条件、Layer-0 違反の免除不能性、`NextEpoch` / `EarlyPivot` 時の旧承認・旧受領証の持ち越し禁止。
  - **[DAG 支配・失効証明](docs/dag-proof.ja.md)**（`formal/dag`）：`G1` Walking Skeleton 迂回不能性、`unlock` と `bind` の分離、Merkle `Stale` 伝播と Early Cutoff。
  - **[Budget 保存・移譲証明](docs/budget-proof.ja.md)**（`formal/budget`）：整数 `Sum` / `RSS` 保存則、ブロック合格からの全体収支合成、回数制限付き Level-1 余剰移譲の安全性。

## 全体アーキテクチャ

```mermaid
flowchart LR
    subgraph PRE["Pre-HG1: 仕様明確化・独立審議"]
        IV["prism-interview (曖昧度 <= 15%)"]
        RP["prism-ralplan (G1 + 対照試験 + 物理予備枠 + 反対意見の記録)"]
        IV --> RP
    end

    RP --> HG1["HG1: 設計契約・実行グラフ凍結 (リスク受容 + 外部台帳署名)"]

    subgraph EXEC["Post-HG1: Rootless 隔離・動的並列探索"]
        direction TB
        FR["Dependency-Frontier 実行 (0ms Early Cutoff)"]
        AG["Atomic Gates (凍結 verify/ + DUT 同一性 + write_scope)"]
        LP["3 ループ: Micro / Meso / Macro (ベイズ期待後悔最小化)"]
        FR --> AG --> LP
    end

    HG1 --> EXEC
    EXEC --> HG2["HG2: 3 層最終審査 (証拠・義務照合 -> 異種ベンダー監査 -> 本人署名)"]

    subgraph TRUST["3 つの信頼基盤"]
        T1["Rootless Docker & 読取専用サンドボックス"]
        T2["YubiKey WebAuthn & リポジトリ外台帳"]
        T3["Lean 4 形式証明 (HG1 / HG2 / DAG / Budget)"]
    end

    TRUST -.-> PRE
    TRUST -.-> EXEC
    TRUST -.-> HG2
```

| パッケージ | 責任境界 |
|---|---|
| `prism_core` | 純粋な合否判定・Physical-Merkle Graph Compiler・Dependency-Frontier 状態機械・物理予算保存則・Evidence Graph・ベイズ後悔最小化・正規整数 JSON Schema（I/O ゼロ・浮動小数点ゼロ・Lean 4 照合済）。 |
| `prism_runtime` | 隔離読取専用オラクル実行・Git スナップショット・外部ハッシュ連鎖 Trial Ledger・CLI・認知 PDR/TRR 審査資料・loopback 読取専用ダッシュボード。 |
| `adapters` | 実 EDA / PDK 測定（`Undine` + SKY130A / IHP SG13G2 / GF180MCU）と決定論的 Mock 入力。 |
| `packages/pi-extension` | ツール剥奪 Guard Hooks・使い捨て Rootless Worker 隔離・動的 Frontier スケジューリング・構造化サブエージェント・異種ベンダー審議／監査連携。 |

## 基本的な使い方

1. **ローカルで最小デモを動かす**: 下記「[最初に試す](#最初に試す)」のコマンドで、チップ・Pi・EDA・モデル認証なしに Atomic Gate の予算超過検出〜修正後の再測定を体験します。
2. **チップリポジトリを作成する**: [エージェント導入ガイド](docs/agent-onboarding.ja.md)に沿って[チップテンプレート](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.4.0)から専用リポジトリを作成し、チップ固有の PDK・検証オラクル（`verify/`）・設計契約（`governance/`）・設計対象（`workspace/cells/<WorkID>/`）をチップ側へ配置して PRISM 本体をチップ非依存に保ちます（[Bootstrap](BOOTSTRAP.ja.md) は Mock と固定参照設計 `undine` 専用です）。
3. **設計契約を審査して凍結する（HG1）**: `prism interview-check` で要求を明確化し、`prism hg1-precheck` で対照試験や契約の不足を診断します。`prism ralplan-evidence` による機械検査と異種ベンダー独立審議を終えたら、`prism hg1-dossier` で審査資料を生成します。反対意見が残っていても審査へ進めますが、着工には重大異議と未確定前提の明示受容および外部台帳での署名承認が必要です。
4. **自律探索し、最終候補を審査する（HG2）**: 有効化と[署名済み検証器の配布](docs/rev51-design-contract.ja.md)後、Builder は `write_scope` 内のみを探索し、隔離実行される凍結オラクルで Atomic Gate と[物理予算・Level 1 ECO](packages/prism-cli/examples/atomic/BUDGET.ja.md) を判定します。[HG2](docs/hg2.ja.md) では最終候補の一次証拠と検証義務の履行を照合し、独立監査と人間の最終判断を行います。

## 最初に試す

Linux または WSL2 で Git、Python 3.11 以上、`uv` を用意し、本体のルートで実行します（版の条件は [導入環境](BOOTSTRAP.ja.md#1-環境を確認する) を参照）。初回は依存パッケージを取得します。チップリポジトリ、Pi、EDA、モデル認証は不要です。

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

**`fast: Pass` → `over: Fail` → `pass: Pass` なら正常です。** 公称条件では見逃された電流・電力の予算超過を FF コーナーを含む全条件で検出し、修正後に再測定します。終了時にデモ用の一時 Git リポジトリは破棄されます。

承認前の判断資料を確認するには、同じデモの [Walking Skeleton](packages/prism-cli/examples/atomic/README.ja.md#walking-skeleton) を参照してください。合成信号、物理予算、未検証項目と停止理由を表示します。

### コーディングエージェント（Claude Code / Codex / Antigravity）から始める

> **外部サービスの利用**　外部送信には事前の許可が必要です。PRISM は料金・トークン数・CPU 時間の上限を管理しません。各サービスの利用上限を確認し、使用量を監視してください。

エージェント経由でこのリポジトリを開いている場合は、次のような指示をそのまま渡せます：

> 「`docs/agent-onboarding.ja.md` に沿って新しい PRISM チップ開発プロジェクトを立ち上げたい。環境と Pi の認証済みモデル（`pi --offline --list-models`）を確認し、使えるモデルから異種ベンダー構成を提案した上で、ネイティブ Linux 領域に新規チップを初期化してダッシュボードを開いて。」

対応プロバイダ（OpenAI / Anthropic / Google・Google AI Ultra・Gemini CLI / 固定 OpenRouter）や Pi への引き継ぎ手順の詳細は [エージェント導入ガイド](docs/agent-onboarding.ja.md) を参照してください。

## 審査資料の例

HG1 と HG2 には、それぞれ別の LDO の合成例を使っています。ダッシュボードの表示は日本語と英語で切り替えられます。審査資料は作成時に選んだ言語で表示されます。[英語の画面例を見る](README.md#design-review-samples)

### HG1 · この計画で設計を始めるか

着工前の機械検査には合格しましたが、最低電源電圧での起動は未確認です。独立監査からの重大な異議が 1 件残っています。設計責任者は、リスクを明示的に受け入れて着工するか、計画を見直すかを判断します。

[![HG1。機械検査は合格。最低電源電圧での起動に異議があり、着工は設計責任者の判断待ち](docs/images/hg1-ja.png)](docs/images/hg1-ja.png)

### HG2 · なぜテープアウトできないか

SS コーナー、負荷電流 1 mA での位相余裕は **38.5°**。下限の 50° に **11.5° 足りません**。PVT は実行した 9 条件すべてで合格しましたが、残りの 36 条件は未検証です。Monte Carlo は予定の 1,000 回すべてが未実行です。

[![HG2 の審査概要。位相余裕の不足と、PVT・Monte Carlo の未検証範囲を表示](docs/images/hg2-ja.png)](docs/images/hg2-ja.png)

<details>
<summary>位相余裕のグラフを見る</summary>

技術画面では、元の縦軸の下限 40° を下回った最悪点も、軸を広げたグラフで確認できます。赤い帯は、必須条件の 50° を下回る範囲です。

[![負荷電流と位相余裕の関係。最悪値 38.5° と下限 50° を同じグラフに表示](docs/images/plot-ja.png)](docs/images/plot-ja.png)

</details>

## 目的から探す

| 作業 | 参照先 |
|---|---|
| 完成像と実装順を確認する | [M3 以降の実装計画](docs/roadmap.ja.md) · [M7 の完了条件](docs/roadmap.ja.md#完了の判定) · [現行版の到達点](#現行版の到達点) |
| 汎用チップ（`chip`）を始める | [エージェント導入ガイド](docs/agent-onboarding.ja.md) · [設計契約と検証義務](docs/rev51-design-contract.ja.md) · [ツールチェーン](docs/toolchain.ja.md) |
| Mock または固定参照設計（`undine`）を新規導入する | [Bootstrap](BOOTSTRAP.ja.md) は空のディレクトリ専用です。既存案件の更新には使えません。 |
| 引数・終了値・診断を調べる | [CLI 早見表](packages/prism-cli/README.ja.md#コマンド早見表) と [設定・失効](packages/prism-cli/README.ja.md#設定と失効の読み方) |
| Pi で審査する | [実行環境と原本共有](docs/worker-isolation.ja.md) → [起動・ワークフロー・証跡](packages/pi-extension/README.ja.md) |
| 進捗・物理予算・エージェントを見る | [ダッシュボード](docs/dashboard.ja.md)。追加指示は Pi 接続時のみ |
| 実回路を測る | [Stage 0 設計仕様](docs/Stage0.md) · [Undine の固定入力、Stage 0／1 と参照測定](packages/prism-cli/adapters/undine/README.ja.md) |
| 固定参照設計（`undine`）の HG1 を進める | [審査・独立 CI・本人裁定・Freeze の順序](docs/undine-hg1.ja.md) · [runner 資格試験](docs/runner-qualification.ja.md) → [DAC Work](docs/undine-work.ja.md) |
| 承認方式を選ぶ | [Personal の状態・失効条件](docs/personal.ja.md) · [YubiKey を使う工程](docs/roadmap.ja.md#yubikey-を使う工程) · [Strict（YubiKey）](docs/yubikey-hg1.ja.md) · [trustful（端末鍵）](docs/trustful-hg1.ja.md) · [Lean 4 の保証範囲](docs/hg1-proof.ja.md) |
| 予算判定の証明範囲を確認する | [予算の保存と合成の Lean 4 証明](docs/budget-proof.ja.md) — 集計と丸め、ブロック合格からの合成、Level 1 の移譲 |
| DAG の着手条件と失効の証明範囲を確認する | [DAG の Lean 4 証明](docs/dag-proof.ja.md) — G1 の迂回防止、上流変更による失効、再検証の打切り |
| 複数 Work の連携と参照試験を調べる | [参照バッファ](docs/buffer-bank.ja.md) · [HG2](docs/hg2.ja.md) · [世代交代](docs/epoch.ja.md) · [統合受入](docs/e2e.ja.md) |
| 機器を試験する | [YubiKey 単体](docs/yubikey-probe.ja.md) · [隔離 Git での実機受入](docs/yubikey-acceptance.ja.md) |
| Mock で検査を再現する | [Atomic Gate](packages/prism-cli/examples/atomic/README.ja.md) → [Budget Audit・ECO](packages/prism-cli/examples/atomic/BUDGET.ja.md) · [HG1 機械検証](docs/phase0-ci.ja.md) · [Work PR](docs/work-pr.ja.md) |
| ライセンス・セキュリティ・保守 | [Apache-2.0 License](LICENSE) · [Security Policy](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [AI 作業規約](AGENTS.ja.md) → [正本・テスト対応表・配布](CONTRIBUTING.ja.md) |

## 現行版の到達点

### 汎用チップの適用範囲（Epoch 1 → 2）

汎用 `chip` モードで正式に設計契約を凍結し、Work を解放できるのは **Epoch 1**、および署名済み Epoch 1 HG2 `NextEpoch` / `EarlyPivot` 決定に束縛された **Epoch 1 → 2** 移行（`prism epoch-transition`・`epoch_lineage`・`prism/verification/epoch-2`）です。Epoch 3 以降は保留を維持します。新規凍結には[設計契約と署名済み検証器の配布設定](docs/rev51-design-contract.ja.md)が必要です。汎用 CI ランナー供給では、`prism toolchain ci-check`・`tools/worker/build-eda-runner.sh`・`ci/chip_runner.py` が凍結 `governance/toolchain.json` ロックを使い捨て Self-hosted JIT ランナーと `prism-chip-gate.yml` の provenance 照合へ接続します（派生チップ上での実 GitHub Actions 実行には外部でのランナー構築が必要です）。既に凍結済みの案件は当時の固定 Engine で継続してください。

| 審査ゲート | 審査へ進める条件 | 未確認事項・リスクの扱い |
|---|---|---|
| **HG1**（設計契約凍結審査） | 必須の機械検査に合格し独立審議が完了すれば、反対意見が残っていても人間が審査できます。 | 着工には重大異議と未確定前提の明示受容が必要です。監査役の提案は契約に採用したものだけが検証義務になります。 |
| **HG2**（テープアウト審査） | 最終候補に対し、凍結した全条件の測定結果と各検証義務の解消条件を満たす一次証拠を照合します。 | 必須証拠が不足していれば製造提出できません。関連する検査の合格だけでは個別の検証義務は解消しません。 |

### Rev.5.4.1 の保証範囲

**HG2 の再測定では、最終 GDS と通常の測定原本をバイト単位で照合します。同一 GDS から再抽出され独立 LVS に合格した SPICE PEX ネットリストは、`pex_policy` の厳格なゼロドリフト電気的等価性を満たす場合に限り調停します。** 数値許容差を適用できるのは凍結時に指定した測定量に限られ、許容差内でも合否が逆転すれば不一致となります。

- **合否と物理余裕**: 判断画面では確認済みの規格違反と「合格・余裕なし」（測定値が規格限界値と一致した状態）を優先表示します。同一単位・測定区間・算出方法の上下限は共通倍率で比較します。
- **未測定条件の併記**: 一部条件で違反が判明した場合も、残る未測定範囲を隠さず併記します。失効した結果や検証器の認定が未確認の結果は参考値にとどめます。
- **4 種類の網羅性指標の分離**: 検査実行率・有効測定率・必須仕様合格率・HG1 追跡率は、それぞれ「検査条件数・測定条件数・必須要求数・追跡対象の HG1 要求数」を個別の分母とし、原票と照合できない比率は `算出不能` とします。Evidence Graph の主張数と設計契約の要求数も混同せず別々に集計します。
- **監査パイプラインと審査表示の強化**: 多軸／2D スイープ重複排除によりスコアカードの二重表示を防ぎ、HG2 第 7 章で割当済み `Waiver` ID を併記します。推論前に `prism launch --work-review --dry-run` / `handoff --dry-run` で隔離・取込条件を事前検査し、HG2 監査指摘には `basis`（`counterexample` / `insufficient_evidence`）と包含整合リンクを必須化しました。Gatekeeper 独立診断再計算を伴う最大 2 回の書式／参照修復、256 KiB 上限 fail-closed 抜粋（`governance/`、`:Lstart-Lend`、`#symbol`）、および正規 `--review-notes` 検証を備えます。

新規導入および旧版からの更新は、隔離した WSL 環境で `sync` と一時承認（`--approve`）による Pi のオフライン起動を確認済みです（永続的な信頼設定は変更しません）。なお本体の回帰試験やテンプレートの配布整合性検査は、派生チップ上での実測や実機 YubiKey 署名を代替するものではありません。

[Rev.5.4.1 の配布 SHA](https://github.com/eleva4890/prism-ic/releases/tag/v5.4.1) · [チップテンプレート](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.4.0) · [再開時の比較基準と移行手順](docs/rev53-release.ja.md)

### Rev.5.3.2 で確認した範囲

**汎用 `chip` の合成 DAC4 で確認したのは、実 PDK を使ったローカル診断までです。** 同じ GDS から再抽出した PEX 原本が一致せず、テープアウト可否を判断するための証拠はそろっていません。

| 対象 | 確認できたこと | 確認範囲の限界 |
|---|---|---|
| 本体と審査資料 | 合成案件で HG1・HG2 の正常系と停止条件を検査。日英の審査資料で規格値と同じ測定値を「合格・余裕なし」と表示 | 合成案件の判定から実チップの性能や製造可否は判断できません |
| 新規導入と更新 | 隔離した WSL 環境で同期後も `governance/`、`verify/`、`workspace/` の内容を維持。Rootless Docker の Worker を確認し、Pi を一時承認でオフライン起動 | 永続的な信頼設定は変更していません。単独の `doctor --strict` では `project_trust` だけが未通過です |
| GitHub Actions | 本体の回帰試験とテンプレートの配布設定を検査 | 派生 DAC4 の既定 Runner は必要な EDA・PDK がなく、測定前に停止しました |
| 合成 DAC4 の検証器 | ローカルの SKY130A 環境で HG1 前の対照試験 6 件に合格 | 対照試験で確認できるのは検証器の動作です。最終候補の合格には個別の測定証拠が必要です |
| 合成 DAC4 の再抽出 | 隔離した候補で GDS と LVS の結果は一致。再抽出した抵抗網と波形には差を確認 | 固定した抽出モデルの再解析に成功しても、再抽出の完全一致は保証できません |

この版の DAC4 診断では、実モデルによる独立審議、新規 HG1 承認、正式な DAG 実行、HG2 独立監査、Gatekeeper による再測定、Strict の実機署名は未実施です。以下の固定参照設計（`undine`）や試験鍵を使った実績は、この案件の承認には引き継ぎません。

### 固定参照設計とコンポーネント別の実証

固定参照設計（`undine`）と Mock の試験は、汎用チップの製造可否や Epoch 2 の正式な凍結を保証しません。M7 の本人による実機受入は未完了です。

<details>
<summary>参照 DAC・バッファ・温度センサー・Mock の実証範囲と制限を見る</summary>

Stage 0 と Stage 1 は設計題材、Phase 0 は初期の骨格審査を指す。HG1 は本人による裁定で、G1 は骨格の依存関係を表す DAG 上のゲート。承認後に手動取込と有効化が完了すると G1 が凍結され、対象の作業単位（Work）に着手できる。

Personal HG1 では、登録時に **Strict**（YubiKey）または **trustful**（Gatekeeper の対話確認と専用ソフトウェア鍵）を選ぶ。裁定は Gatekeeper の[ローカル台帳](docs/personal.ja.md#対象と前提)だけに記録する。古い状態への復元は検出できず、取り消した承認が再び有効になり得る。配布済みの固定版で使えるコマンドは、その版の `prism --help` で確認する。

**[M7 本体の完了判定](docs/roadmap.ja.md#完了の判定)の対象** は 1 Epoch の審査から提出直前検査までです。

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

</details>

個別のチップの状態は、対象コミット、測定原本、最新の CI と本人の台帳で確認してください。
