[English](epoch.md) · **日本語**

# M8 参照バッファの世代交代

[受入条件](roadmap.ja.md#m8)を [M4〜M6 の SKY130A 参照バッファ](buffer-bank.ja.md)で検査する。対象は W_clock、80 fF、Epoch 1 → 2 の 1 回。実チップの台帳やブランチを切り替える操作は含まない。

## 証跡から再構築する

[純粋な判定](../packages/prism-cli/prism_core/epoch.py)には履歴、独立に固定した履歴の SHA-256、実行時に取得した環境識別子を渡す。保存済みの KnowledgePacket や見積だけから再開する経路はない。履歴のハッシュは正規化した JSON に対して計算する。

| 層 | 入力と判定 | 次世代での効力 |
|---|---|---|
| 較正 | 合格候補ごとに公称回路図の両エッジの遅い方と、セル容量抽出後 27 条件の最大遅延を ps で記録する。整数比で切り上げ、分母ゼロと未知値は拒否する | 同一設計・負荷・環境に限った見積。未知候補への外挿はしない |
| 物理制約 | 元の測定と別に生成した測定が全点一致し、抽出後遅延が上限を超えた設計と最悪条件を記録する | 同じ適用範囲で完全に一致する設計だけを探索から外す |
| 設計資産 | 3 候補の全点と試験用の候補審査結果から既存の Pareto 選抜を再実行する。遅延、面積、ピーク電流、証跡ハッシュの順で同点を解決する | Champion を先頭に置く。旧 Pass を引き継がない |
| EDV | [共通規則](../packages/prism-cli/prism_core/knowledge.py)で出典・独立ベンダー・項目別の票・拒否理由・TTL を検査する。各回の連番と前のハッシュを検査する | 再生後に有効な指針だけを表示する。大文字・小文字と空白の個数を同じ規則で比較し、失効前の重複と失効後の別 ID での再投入を防ぐ。原文は保持する。自然言語の意味的同一性は判定しない |

過去の M5 受入原本の W_clock と追加の 5 測定を使った。4 µm・2 段の公称 133 ps から最悪 229 ps、2 µm・2 段の 155 ps から 259 ps を再構築した。4 µm・4 段は最悪 340 ps を 2 回再現した。D1 を追加し D2 で更新、D3 で失効させる。別の D4 のみが次世代で有効。候補審査・EDV は明示的な試験票で、モデルによる実審査は含まない。

## 署名と世代の分離

[結合試験](../tools/yubikey/test_hg2_ceremony.py)は一時 Git、リポジトリ ID 123、使い捨て ES256 鍵を使う。HG2 の適格候補と GitHub の応答はテスト用。参照バッファが実際に CanTapeout に到達したと扱わない。

1. 最初の HG1 を試験鍵で署名し、一時 Git のマージ後に Freeze を確認する。次の設計コミットのメッセージに固定書式で参照履歴のハッシュを含める。署名対象の HEAD を介してこのハッシュも固定される。
2. [HG2 の照合](../packages/prism-cli/prism_runtime/hg2_review.py)で最新判断の署名、対象、時刻、Git 原本、環境を再検証する。NextEpoch だけがこの経路を通り、Ship の直前検査は失敗する。履歴の末尾切断も拒否する。
3. [参照用の実行処理](../packages/prism-cli/prism_runtime/epoch.py)で契約案、見積、候補、除外条件、指針を再計算する。旧 Freeze、承認、受領証は元の履歴に残し、新しい状態には取り込まない。公称回路を 2 回再測定し、署名後も同じ処理を繰り返す。
4. 新しい HG1 の試験票に世代、契約案、測定の識別子を結び付けて WebAuthn で確認する。HG1 の判定表で署名後の pending に達した時点で止める。試験票を運用台帳に保存せず、Freeze や Work 解放の権限を発行しない。

[Lean](../formal/hg2/HG2.lean) の fresh_generation_iff と old_receipt_denied は、現在の世代との一致、旧状態の不在、対象一致を扱う。[照合](../formal/hg2/check.py)は 144 通り。署名の実装、Git と測定の真正性、物理的な妥当性はこの証明の範囲外。

## 再現手順

本体ルートの Linux 環境で [WebAuthn 試験の依存](yubikey-hg1.ja.md)を導入して実行する。既定は測定も試験値。実測時は PRISM_TEST_EPOCH に専用の新しい入力ディレクトリを指定する。M5 の host-measurements.json と、幅・段数・回数で命名した 4-4-1.json、4-4-2.json、2-2-1.json、2-2-2.json、4-2-2.json が必要。各ファイルは [測定器](../packages/prism-cli/prism_runtime/buffer_bank.py)の measure が返す 54 点の記録。元の 4-2-1 相当は M5 の記録を使う。実測指定時は不足・不一致で停止し、成功時には result ディレクトリを新規作成する。

```bash
python3 -IB tools/yubikey/test_hg2_ceremony.py FrozenReleaseTests.test_signed_next_epoch_and_fresh_reference_review
```

保存済みの実測履歴は、同じ PDK・EDA とインストール済みの wheel で読み戻せる。HISTORY は history.json のパス、PIN は署名時に固定した正規 JSON のハッシュ。標準出力の再構築結果に承認権限はない。

```bash
python3 -IB -m prism_runtime.epoch "$HISTORY" "$PIN"
```

## 比較結果

[事前固定した条件](epoch-protocol.json)で各群 2 候補を最後まで実測した。両群とも同一 PDK・6 並列・回路図とセル容量抽出後の各 27 条件。時間は候補選択から測定と集計まで。費用は外部サービスの直接課金に限定し、計算機代、電力、事前の知識作成は含めない。

| 群 | 幅 µm × 段数 | 全条件合格 | 抽出後の最悪遅延余裕 | 測定点 | 外部課金 | 経過時間 |
|---|---|---:|---:|---:|---:|---:|
| 知識なし | 4 × 4、2 × 2 | 1/2 | −40 ps | 108 | 0 USD | 22.26 秒 |
| 知識あり | 4 × 2、2 × 2 | 2/2 | +41 ps | 108 | 0 USD | 21.12 秒 |

既知の違反を探索から除外できることを確認した。過去に測定した候補を使う比較 1 組であり、未知の回路に対する改善や時間短縮は未実証。自動回帰ではこの実験を再実行しない。

## 汎用チップの Epoch 1 → 2 移行

> **設計保証原則**: Epoch を変更しても、過去に判明した事実と検証責任は消えない。一方、過去の設計判断や検証方法が新しい設計にも適用できるとは限らない。機械は証拠の出所、変更内容、権限の境界を保証し、人間は過去の経験を踏まえて新しい設計契約を承認する。

汎用 `chip` モードでは、署名済み Epoch 1 HG2（`NextEpoch` / `EarlyPivot`）に束縛された **Epoch 1 → 2** の移行のみ正式解放します（Epoch 3 以降は保留を維持）。

1. **EarlyPivot 反例検証**（[chip_epoch.py](../packages/prism-cli/prism_core/chip_epoch.py)）：凍結整合のもと、有効測定（`valid=True`）に基づく契約違反・検証器正常完了の `'Fail'`・物理予算超過・実測仮定違反を必須とします。ツール異常終了・未収束・未測定・試行上限到達のみは不適格です。
2. **一貫かつ再開可能な世代交代**（`prism epoch-transition`）：通常の `Revoke` と区別される `EpochTransition` イベントを記録し、Worker 用 `freeze-attestation` を失効させ、Epoch 1 の原本・署名を完全保存したうえで `epoch_handoff.json` と任意の本人署名付き公開移行証書 `epoch_transition.json` を出力します。
3. **6 区分の検証義務・指摘の層別**：正式な検証義務は `plan.epoch_lineage.obligation_dispositions` で全件を `carried` / `redefined` / `verified_unchanged` / `not_applicable` に分類します（対象回路・条件・PDK が変わった義務は `verified_unchanged` 不可）。旧 Waiver は自動継承せず、重大異議は原文再提示にとどめ、AI の参考提案は必須義務へ自動昇格させません。
4. **検証器・キャッシュ・受領証・CI の世代分離**：`prism/verification/epoch-2` は orphan Gen-0 から開始し、Pre-HG1 キャッシュ・Work 受領証・試行台帳は `epoch` 単位で厳密隔離します。`.github/workflows/prism-chip-gate.yml` は `prism_runtime ci-verifier` により通常 Work PR・Oracle Amendment・署名付き Epoch 移行 PR を分類します。`prism epoch-transition` 完了（旧 Worker 証明書失効確認済み）後から `epoch-2` 公開までの移行期間に限り、管理者は署名付き移行 PR を通すため `PRISM_FROZEN=false` を設定し、`epoch-2` 公開時に `PRISM_FROZEN=true` へ戻します（詳細は [toolchain.ja.md](toolchain.ja.md#派生チップの-ci)）。
