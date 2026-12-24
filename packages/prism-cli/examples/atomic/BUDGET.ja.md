[English](BUDGET.md) · **日本語**

# Budget Audit — チップ全体の収支と Level 1 ECO

[CLI](../../README.ja.md) · [Atomic Gate](README.ja.md)

`budget-audit` はクリーンな Git HEAD と有効な `C_budget` を必要とする。新規チップの初期見積は HG1 で確認する。ここでの測定は Mock 合成値。**監査は予算を変更しない。** 再配分の提案と分岐は[隔離した ECO 試験](#level-1-の隔離デモ)で扱う。

## 見積から全測定まで

`packages/prism-cli` で [隔離デモ](budget_demo.py) を実行する。前のデモとは別の新規 Git で、模擬の契約・凍結・履歴を使う。実チップには転用しない。

```bash
run=$(mktemp -d)/budget
uv run --locked python -m examples.atomic.budget_demo --output "$run"
python3 -m json.tool "$run/measured.json"
```

| 保存ファイル | 採用値 | 面積 µm² | 電流 µA | 電力 µW | 雑音 µV | `check` |
|---|---|---:|---:|---:|---:|---|
| `estimates.json` | 両方見積 | 1400 | 130 | 157 | 52 | Pending |
| `mixed.json` | qualifier のみ測定 | 1380 | 128 | 155 | 50 | Pending |
| `exhausted.json` | frontend の失敗は別枠 | 1380 | 128 | 155 | 50 | Pending ＋警告 |
| `measured.json` | 修正後に両方測定 | 1360 | 130 | 157 | 49 | Pass |
| 上限 | `C_budget.total` | 1800 | 150 | 180 | 60 | — |

デモは qualifier の合格だけを履歴に入れる。最後の frontend の証跡は外部に残すため、`--gate` なしでは一部見積のまま。`--gate` は HEAD に一致する full 合格だけを一時的に加える。[再生処理](../../prism_runtime/audit.py) は保存済み `trace.json` から波形・結果・証跡・マニフェストを再生成し、ファイル集合と全バイトを比較する。保存 bundle は `--evidence-sha256` が必須。信頼できる `gate-check` 実行で返された `evidence_sha256` を別途保管し、bundle 自身から計算し直さない。デモの `.pin` は隔離試験用。再投影は再測定でも署名検証でもない。

## 判定の読み方

1. [budget.yaml](../../prism_runtime/templates/budget.yaml) の `allocations` と `total` が `C_budget` の公開ポート、`estimates` が L1 見積。`rules` と `max_eco_per_pair: 2` は固定ポリシーの宣言で、変更可能な調整値ではない。各 Work は自分の配分に、`A_budget_check` は全 Work の `budget` と `C_budget.total` に bind する。
2. `effective` は `Valid` な full 証跡の軸別最悪値。なければ見積に戻し、`Stale` なら警告する。`slack = allocation − effective`。見積の余剰を譲渡に使わない。
3. [収支判定](../../prism_core/budget.py) は配分合計 `allocated` と採用値合計 `forecast` を別々に検査する。面積・電流・電力は Sum。独立 RMS 雑音は RSS で、二乗和を厳密に比較する（30² + 38² = 2344 ≤ 60²）。`sum_squares` と `remaining_squared` は十進文字列。表示は `used_ceil` が切上げ、`remaining_floor` が切捨て。集計と移譲の性質は [Lean 4 で証明](../../../../docs/budget-proof.ja.md)している。
4. 配分合計・採用値合計・個別配分または移譲履歴の上限超過で `Fail`、超過なしで未測定があれば `Pending`、全測定済みなら `Pass`。**`flags` は別に確認**する。全測定・収支 Pass・警告なしのときだけ予算 Check の証跡を発行または再利用する。他レーンの異常で単体合格は取り消さない。

## 探索打切りの診断

デモは失敗時点で監査を保存する。模擬宣言の有効範囲はこのデモのプロセス内だけ。`--exhausted` は `--gate` と排他で、現在の HEAD の全条件で予算だけに違反し、有効な合格証跡がない試行に限る。

```bash
python3 -m json.tool "$run/exhausted.json"
```

`exhausted.forecast` は仮の予測で、通常の `forecast` は置き換えない。例では frontend の不足 5 µA・8 µW に対して qualifier の余剰は 7 µA・10 µW。`slack_transfer_candidate` だが、デモは配分を変えず設計修正で解決する。

| `eco[].route` | 意味 |
|---|---|
| `unallocated_capacity` | 未配分枠で収まる |
| `slack_transfer_candidate` | 測定済み・解放済みの単一の譲与側で全軸が成立。雑音は分散で比較 |
| `pair_limit_review` | 成立するペアが同一 Epoch 内の往復上限に到達。`eco_history` は方向を区別せず数える |
| `rebudget_review` | 単一譲与での成立を確認できない |
| `system_review` | 要求単体でも総上限を超える |

`human_review_required: false` も適用許可ではない。`budget-audit --exhausted` は単体の失敗診断であり、全探索の打切りを証明しない。`can_apply_eco` は Mock では常に false。

## Level 1 の隔離デモ

本体の `packages/prism-cli` から実行する。専用の一時 Git だけで入力を作り、提案者の回答を固定し、全条件測定と Git の再生は実行する。推論・ネットワーク・インストール済みチップは使わない。

```bash
uv run --locked python -m examples.atomic.eco_demo
```

[デモ](eco_demo.py) は上の例とは異なり、25 fingers の設計を変えない。3 戦略を打ち切った後、`W_qualifier` の 65 µA・80 µW を 60 µA・72 µW に減らし、`W_frontend` の 85 µA・100 µW を 90 µA・108 µW に増やす。総上限は 150 µA・180 µW のまま。譲与側実測 58 µA・70 µW に対して 2 µA・2 µW が残る。

[再配分計算](../../prism_core/budget.py) は不足軸だけを増やし、未配分枠を先に使う。RSS は他の配分の二乗和を上限の二乗から引き、整数平方根を切り捨てて譲与側に残せる最大値を求める。未測定・失効・未解放の譲与側、複数譲与側の合算、総上限変更は不可。`eco_history` には `[譲与側, 受領側]` を 1 件追加し、同一 Epoch の 3 回目は方向を問わず停止。既に 3 回以上の履歴があれば `pair_limit_exceeded` で予算判定は Fail となる。別ペアの移譲も止めて人間の審査に戻す。履歴の削除だけでも `C_budget` は失効する。

## Pi の提案からローカル分岐まで

1. [Pi](../../../pi-extension/README.ja.md#mock-の予算異常と-eco) の信頼できる実行結果から `archive.eco.path` と `.sha256` を別々に取得する。対象は **起動時 HEAD 自身** が全条件で予算だけに違反し、全レーンが停止し、予算だけで打ち切られた全条件試行もある場合。失敗した別 DUT を採用する操作ではない。
2. `CHIP` はクリーンな起動元、`LAUNCH` はその HEAD（探索の比較元 `--base` とは異なり得る）。外部の `PRISM_CLI` と `PRISM_CI_SHA`、`ECO_REQUEST` と `ECO_SHA256` を設定する。期待値をリクエストから計算し直さない。まず下記の dry-run まで。`--request -` は dry-run 専用、最大 64 KiB。

```bash
opts=(--mode mock --root "${CHIP:?}" --base "${LAUNCH:?}" --ci-sha "${PRISM_CI_SHA:?}"
      --request "${ECO_REQUEST:?}" --sha256 "${ECO_SHA256:?}" --json)
"${PRISM_CLI:?}" eco "${opts[@]}"
```

3. [検証処理](../../prism_runtime/eco.py) は全探索、予算、測定履歴を再生し、未参照 Git オブジェクトで新計画 → 契約再検証 → 譲与側 Stage 1 → 受領側 Stage 1 を順に検査する。見積と制約、総上限、DUT、G1、固定 TB、無関係な Work の証跡は変更しない。どちらかが Fail、全体の警告残存、入力変更なら停止する。`Pending` は未測定部分が残ることを示す。
4. ローカル分岐が必要な場合だけ、同じシェルで次を実行する。既存 Git 名義を使い、全検査後に `prism/eco-<LAUNCH>` を新規作成する。HEAD・index・作業ファイルは不変。同じ起点の二重作成は拒否する。未参照オブジェクトは失敗時にも残り得る。

```bash
"$PRISM_CLI" eco "${opts[@]}" --branch
```

5. この分岐に限り `governance/budget.yaml` と `governance/passes.json` の 2 ファイルを再生成する。中間コミットは測定対象 SHA の再現に必要。最終コミットには再検証用の構造化された戦略・提案列・理由・ハッシュが含まれる。機密情報を入力しない。**送信機能・正式承認・自動マージはない**。`work-pr` で送信しない。
6. [PR テストマージ検査](../../../../docs/work-pr.ja.md) は PR の base が `LAUNCH` と一致する場合だけ可。DUT 変更を同時に持ち込めない。`gate-ci` が計画・中間コミット・全履歴・最終 tree を独立に再構成し、マージ SHA で両方を再測定する。ローカル成功は GitHub Actions の完了を意味しない。
