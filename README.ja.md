<p align="center">
  <strong>PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal</strong><br>
  不確実性を隠さず設計契約として凍結し、AI の高速自律探索と人間の技術判断を両立させる Mixed-Signal IC 設計ガバナンス基盤
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-22c55e"></a>
  <a href="https://github.com/eleva4890/prism-ic/releases/tag/v5.3.3"><img alt="PRISM Rev.5.3.3 Alpha" src="https://img.shields.io/badge/release-Rev.5.3.3%20Alpha-b45309"></a>
  <img alt="Generic chip flow: Epoch 1" src="https://img.shields.io/badge/chip-Epoch%201-306895">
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

**Rev.5.3.3 はアルファ版（評価用）です。** 合成例で設計探索と HG1・HG2 の審査手順を試せます。実チップの設計開始から製造提出までの一連の運用は未実証です。[確認済みの範囲](#現行版の到達点)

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

1. **人間による二つの審査**　HG1 で設計探索を許可し、HG2 で最終候補を審査します。機械検査の合格、独立 CI の一致、本人の署名、作業の開始許可を別々に記録します。
2. **依存関係に沿った並列実行**　DAG 上で、着手条件（`unlock`）と結果の有効性に関わる依存関係（`bind`）を区別します。独立した Work は並列に進め、上流から受け取る値のハッシュが変わらなければ、不要な再検証を省きます。
3. **Work ごとの一括判定（Atomic Gate）**　編集範囲、検証対象（DUT）の同一性、凍結した PVT 条件、物理予算と、契約で必須とした DRC・LVS・PEX などを照合します。必須検査が一部しか済んでいない候補は昇格できません。
4. **根拠の追跡（Evidence Graph）**　要求と判断を測定記録に結び付けます。AI の未検証の説明だけでは合格を証明できません。失敗時の Mock への切り替えや自動マージは行いません。
5. **着手条件（G1）**　最小の実行可能な機能モデル（Walking Skeleton）と接続、PDK・EDA の動作、検証器の識別能力、物理的な成立性を確認します。実装後に測る製品の性能とは区別します。
6. **探索と見直し**　Work 内での修正（Micro）と Work 間の物理予算の移譲（Meso）には試行・変更の上限があります。物理予算（`Sum` / `RSS`）の予備枠は既定で 15% です。CPU 時間は参考値です。次の世代での方式変更（Macro）は参照試験の範囲で、汎用 `chip` の正式な凍結は Epoch 1 に限ります。
7. **権限の分離**　Builder の編集は担当する `write_scope` 内に限ります。Architect と Reviewer は読取専用です。Reviewer は反対意見を残せますが、承認権限はありません。

### 7 つの柱を支える 3 つの信頼基盤

- **[実行環境の隔離](docs/worker-isolation.ja.md)**　使い捨ての Rootless Docker Worker と承認を扱う Gatekeeper を分離します。承認済みの検証器を読取専用で実行し、Builder に署名鍵や台帳を渡しません。
- **[署名と台帳](docs/personal.ja.md)**　承認対象をマニフェストのダイジェストに結び付け、リポジトリ外に記録します。[Strict](docs/yubikey-hg1.ja.md) では YubiKey、[Trustful](docs/trustful-hg1.ja.md) では端末鍵を使います。個人用のローカル台帳だけでは、ディスク全体を過去の状態に戻す操作を検出できません。
- **Lean 4 による形式証明**　[HG1 の権限](docs/hg1-proof.ja.md)、[HG2 の提出条件](docs/hg2.ja.md)、[DAG の着手と失効](docs/dag-proof.ja.md)、[物理予算の保存と移譲](docs/budget-proof.ja.md)について、形式化した規則を証明し、対応する Python 実装と照合します。測定値や物理モデルの正しさは証明範囲外です。

## 全体アーキテクチャ

```mermaid
flowchart TD
    A["要求・動作範囲・検証計画"] --> B["機能モデル・検証環境・対照試験・成立性"]
    B --> C["機械検査と独立審議<br/>反対意見・未確認事項を記録"]
    C --> H1{"HG1<br/>設計を始めるか"}
    H1 -->|承認後に有効化| W["担当範囲で設計を変更"]
    W --> V["承認済みの検証器で測定"]
    V -->|修正して再検証| W
    V --> F["最終候補の証拠・検証義務の照合と独立監査"]
    F --> H2{"HG2<br/>製造提出を許可するか"}
    H2 -->|提出を承認| S["提出直前に署名と成果物を再照合"]
```

| パッケージ | 役割 |
|---|---|
| `prism_core` | 契約、依存関係、物理予算、証拠の有効性を判定します。 |
| `prism_runtime` | Git の対象版を取り出し、検証器を隔離実行して試行履歴と審査資料を作成します。CLI とダッシュボードも提供します。 |
| `adapters` | EDA・PDK を使う参照測定と、テスト用の Mock 入力を提供します。 |
| `packages/pi-extension` | エージェントの権限を制限し、並列探索と独立審議を進めます。 |

## 基本的な使い方

1. **まず試す**　[ローカルデモ](#最初に試す)で、電流と電力の予算超過を検出し、修正後に再測定する流れを確認します。
2. **汎用チップを始める**　[導入ガイド](docs/agent-onboarding.ja.md)に沿って[チップテンプレート](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.3.3)から専用リポジトリを作ります。PDK・EDA、検証器、設計契約はチップ側で準備します。[Bootstrap](BOOTSTRAP.ja.md) は Mock と固定参照設計専用です。
3. **HG1 を準備する**　`prism interview-check` で要求を整理し、`prism hg1-precheck` で不足を確認します。`prism ralplan-evidence` による機械検査と独立審議を終え、`prism hg1-dossier` で審査資料を作ります。
4. **設計を進めて HG2 に備える**　承認・有効化後に[署名済みの検証器](docs/rev51-design-contract.ja.md)を配布し、設計探索と正式な DAG 検証を行います。[HG2](docs/hg2.ja.md) では、最終候補と検証義務の照合結果を独立監査と本人の判断に用います。

## 最初に試す

Linux または WSL2 で Git、Python 3.11 以上、`uv` を用意し、本体のルートで実行します。初回は依存パッケージを取得します。チップリポジトリ、Pi、EDA、モデル認証は不要です。[実行環境](BOOTSTRAP.ja.md#1-環境を確認する)

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

**`fast: Pass` → `over: Fail` → `pass: Pass` なら正常です。** 公称条件で合格した回路が FF コーナーで電流・電力の予算を超えることを確認し、修正後に再測定します。終了時にデモ用の一時 Git リポジトリを破棄します。

[Walking Skeleton のデモ](packages/prism-cli/examples/atomic/README.ja.md#walking-skeleton)では、合成信号、予算、未検証項目と停止理由を確認できます。

### コーディングエージェント（Claude Code / Codex / Antigravity）から始める

> **外部サービスの利用**　外部送信には事前の許可が必要です。PRISM は料金・トークン数・CPU 時間の上限を管理しません。各サービスの利用上限を確認し、使用量を監視してください。

このリポジトリを開いたエージェントには、次のように依頼できます。

> 「`docs/agent-onboarding.ja.md` に沿って新しい PRISM チップ開発プロジェクトを立ち上げたい。環境と Pi の認証済みモデル（`pi --offline --list-models`）を確認し、使えるモデルから異種ベンダー構成を提案した上で、ネイティブ Linux 領域に新規チップを初期化してダッシュボードを開いて。」

対応プロバイダと Pi への引き継ぎは[エージェント導入ガイド](docs/agent-onboarding.ja.md)で確認できます。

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

### 汎用チップの適用範囲（Epoch 1）

`chip` で正式に設計契約を凍結し、Work を開始できるのは **Epoch 1** です。Epoch 2 以降は調査、計画、参考資料の作成までです。Interview と事前診断は契約の準備中でも利用できます。新規凍結には[設計契約と署名済み検証器の配布設定](docs/rev51-design-contract.ja.md)が必要です。凍結済みの案件は元の固定 Engine で継続してください。

| 審査 | 進める条件 | 未確認事項の扱い |
|---|---|---|
| HG1 設計契約凍結審査 | 必須の機械検査に合格し、独立審議を終えると、反対意見が残っていても人間が審査できます。 | 着工には重大な異議と未確定の前提を承認者が明示的に受け入れる必要があります。監査役の提案は、契約に採用したものだけが検証義務になります。 |
| HG2 テープアウト審査 | 最終候補について、凍結した条件ごとの測定結果と、各義務の解消条件を満たす証拠を照合します。 | 必須の証拠が不足していれば製造提出できません。関連する検査の合格だけでは個別の義務は解消しません。 |

### Rev.5.3.3 の保証範囲

**HG2 の再測定では、最終 GDS・抽出ネットリスト・通常の測定原本をバイト単位で照合します。** ファイル内の時刻だけが変わっても不一致です。数値許容差を適用できるのは凍結した測定量に限ります。許容差内でも合否が逆転すれば不一致です。

- **合否と余裕**　判断画面では確認済みの違反と「合格・余裕なし」を優先して示します。測定値が規格の限界値と一致すれば余裕はゼロです。同じ単位・測定区間・算出方法の上下限は、倍率をそろえて比較します。
- **未測定の条件**　一部の条件で違反を確認した場合も、残る未測定範囲を併記します。失効した結果や検証器の認定を確認できない結果は参考値です。
- **網羅性**　検査実行率、有効測定率、必須仕様合格率、HG1 への追跡率は、それぞれ検査条件、測定条件、必須要求、照合対象の HG1 要求を分母にします。原票との対応が不明な比率は算出不能と表示します。Evidence Graph の主張数と契約の要求数も区別します。

新規導入と更新は隔離した WSL 環境で同期と Pi のオフライン起動を確認しました。一時的な承認は永続的な信頼設定を変更しません。本体の回帰試験とテンプレートの配布整合性検査は、派生チップでの実測や実機署名とは別の確認です。

[Rev.5.3.3 の配布 SHA](https://github.com/eleva4890/prism-ic/releases/tag/v5.3.3) · [チップテンプレート](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.3.3) · [再開時の比較基準と移行手順](docs/rev53-release.ja.md)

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
