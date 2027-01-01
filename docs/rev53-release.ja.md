[English](rev53-release.md) · **日本語**

# PRISM Rev.5.4.1 アルファ版の適用範囲と移行

Rev.5.4.1（パッケージ版 0.3.1、タグ `v5.4.1`）は、汎用チップ（`chip`）の Epoch 1 および署名済み Epoch 1 → 2 移行で設計・検証フローを評価するためのアルファ版です。実チップの製造提出までの一連の運用は未実証です。

正式運用の受入には、派生チップでの独立審議、本人承認、Work PR の検査、HG2 の独立監査と提出直前照合が必要です。固定参照設計（`undine`）や公式テンプレートの CI だけでは、これらの経路を確認できません。

## Rev.5.4 の確認範囲

Rev.5.4 では Rev.5.3.3 の余裕・網羅性・再開時の境界規則を維持します。照合できた条件の違反と未測定の条件を併記し、余裕ゼロの合格と余裕不足を区別します。Evidence Graph の主張数と契約上の要求数は集計対象が異なり、単位、測定区間、算出方法が同じ上下限の値は倍率をそろえて照合します。

同一 GDS（`final_gds_sha256` バイト完全一致かつ独立 LVS 合格）からの SPICE PEX 再抽出は、`design_contract.pex_policy` の厳格なゼロドリフト電気的等価性を満たす場合にのみ調停します（合成・単体試験は実チップ上の Gatekeeper 再抽出を代替しません）。

再開時は `cache_dir` と `resume_dir` の両方でチェックポイントを確認します。基準だけが残れば、祖先と条件差分を照合できます。印やチェックポイントだけが残った場合は元の基準を復元してください。旧版で基準と印が両方消え、チェックポイントもない場合、初回との区別はできません。元の基準コミットを確認し、差分を再検査してください。

HG2ではLayer 0の照合済み条件別記録から規格・最悪値・物理量の余裕を表示します。余裕ゼロは限界値での合格です。検査条件、測定条件、必須要求、HG1対応の分母を分け、対応が不明な比率は算出しません。表示は署名対象や正式判定を変更しません。

汎用フローの合成DAC4は、実PDKでの診断までが確認範囲です。同じGDSから再抽出した抵抗網と波形の一致は未確認です。固定済み抽出モデルの再解析と再抽出は別の試験です。独立審議、本人による新規HG1承認、正式なDAG、HG2独立監査、Gatekeeper再測定、Strict実機署名はこの診断で代替できません。

## Rev.5.4.1 での主な変更点

- **固定 Pi の 1.10.0 → 1.12.0 更新**: `ci/pi` および `packages/pi-extension` の peer 固定値を Pi `1.12.0`（`semver 7.8.6` の ReDoS 修正を含む）へ更新し、`prism doctor` の RPC モデル検出から非チャット型（`classifier` / `image`）モデルを除外するとともに、前景 HG2 監査起動前に `.pi/workflows` または `.pi/agent/sessions` の履歴が残っている再利用済み隔離 `HOME` を拒否します。

## Rev.5.4 での主な変更点

- **順序不変 SPICE PEX 等価性照合（`BF-1`）**: 同一 GDS・独立 LVS 合格下の再抽出 SPICE ネットリストを `pex_policy` の厳格なゼロドリフト電気的等価性で調停し、切断ポート・浮き素子スタブ・未端子化基板・危険ディレクティブ・容量欠落を拒否します。
- **汎用チップ Epoch 1 → 2 移行（`BF-2`）**: Epoch 1 HG2 の署名済み `NextEpoch` / `EarlyPivot` 決定に束縛された `prism epoch-transition`、`epoch_lineage`、`prism/verification/epoch-2`、Lean 4 世代分離証明、`classify_ci_pr()` を導入しました。Epoch 3 以降は保留を維持します。
- **汎用ツールチェーンロックと JIT EDA ランナー接続（`BF-3`）**: `prism toolchain ci-check`、`tools/worker/build-eda-runner.sh`、`ci/chip_runner.py` により凍結 `governance/toolchain.json` ロックを使い捨て Self-hosted JIT ランナーと `prism-chip-gate.yml` provenance 照合へ接続しました。
- **審査表示と重複排除（`BF-4`）**: `display_scorecard()` の多軸／2D スイープ重複排除キーを正規化し、HG2 第 7 章に割当済み `Waiver` ID 列を追加しました。
- **HG2 監査パイプライン強化（`Wave 1`）**: `findings[].basis`（`counterexample` / `insufficient_evidence`）、包含整合リンク、Gatekeeper 独立診断再計算を伴う最大 2 回の書式／参照修復（`chip` モード）、`prism launch --work-review --dry-run` と `handoff --dry-run` の事前検査、256 KiB 上限 fail-closed 抜粋（`governance/`、`:Lstart-Lend`、`#symbol`）、および正規 fail-closed `--review-notes` 検証を追加しました。

## Rev.5.2 からの変更点

- HG1 では着工前の機械検査、独立審議の完了、技術的な異議、本人の判断を区別します。前回の指摘は担当別に再評価し、重大異議と未確定の前提は明示受容の対象として残します。採用した検証義務の履行は HG2 で最終候補の証拠から確認します。
- 審査資料では着工の選択肢と重大リスクを先に提示し、監査提案の詳細と原票へ移動できます。`hg1-precheck` と `work-controls --diagnostic` は準備用です。正式な全件検査や独立監査は引き続き必要です。
- CPU 時間は参考値です。CPU の上限と HG2 予約枠を廃止しました。物理予算、認証付きの試行回数、修正回数、タイムアウト、隔離、署名の検査は継続します。

## 移行と運用上の制限

既に凍結した案件は元の固定版で継続し、署名・台帳・証拠を移し替えないでください。未凍結案件では原本を保存し、コピーの `governance/plan.json` から `compute_budget` を削除します。Work の試行上限と撤退条件を再確認し、[導入手順](agent-onboarding.ja.md)と[設計契約](rev51-design-contract.ja.md)に従って同期と再診断を行います。`sync` は案件の計画や検証器を移行しません。

Trustful の HG2 提出直前照合はリハーサルです。`can_ship=false` を維持します。Strict の実機受入、実チップの製造提出、汎用チップの Epoch 3 以降への移行は保証範囲外です。故障時は元の固定版と対応する原本の組を使い、履歴を巻き戻さずに原因を確認してください。
