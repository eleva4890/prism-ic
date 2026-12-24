[English](undine-work.md) · **日本語**

# Personal Freeze 後の DAC Work

対象は SKY130A の Epoch 1、`W_dac` の公称回路。ここでの `Pass` は **TT、1.8 V、27 °C での電気判定と静的収支の検査**に限る。面積を割当値で代用しない。未測定の 26 PVT、面積、最終 GDS、DRC・LVS・PEX などの物理検査、統合、HG2 と提出は未完了。26e は参照専用。自動マージ、予算緩和、チップへの合格記録の書込みは行わない。

## 着手と測定

[HG1](undine-hg1.ja.md) の手動取込と `--activate` を完了したチップが対象。Gatekeeper が `CHIP` に clean な対象 checkout を指定し、[共通の固定値](undine-hg1.ja.md#準備と信頼境界)を設定する。取込直後の main で使う `hg1-decision --status` と、その後の子孫でも使う `undine-work --status` を区別する。

[実行処理](../packages/prism-cli/prism_runtime/undine_work.py)は固定版、HG1 の契約・両親、その後の変更範囲と Git の HEAD・index・作業ツリーの一致を検査する。開始時と確定前に [Personal](personal.ja.md) の登録・署名履歴・checkpoint・Freeze を Gatekeeper のローカル台帳で検証する。不一致、破損、記録済みの取消があれば停止する。通常の測定で再署名は不要。`approval_mode` は承認を記録した登録モードを示す。

設計コミットがある場合だけ、`source_audit` に [HG1 以降の履歴と保護入力](hg2.ja.md#設計履歴と保護入力) の照合結果、`source_sha256` にそのハッシュを返す。Work CI の `prism.undine-work-ci/v2` には後者だけを追加する。提案とテストマージで公称回路の `screen_sha256` が同じでも履歴は異なる。runner は測定マニフェストと判定の両ハッシュが一致するときだけ照合用の識別子を出力する。外部照合ではローカルのテストマージと runner のテストマージの履歴を照合する。これらの値は HG2 受領証や製造便の承認として使えない。

Work の長時間測定中は台帳のロックを解放する。競合時は最長 20 秒を目安に再取得を待ち、登録・対象・最新 Freeze を再照合してから `evidence/` と合格時の `MeasurementReceipt.json` を発行する。取消時に外部の作業ディレクトリに残るシミュレーター出力は診断専用。実行中のジョブは強制停止しない。別クライアントを含む結果の一度限りの確定は保証外。

```bash
work=(undine-work --mode undine --repo-id "$REPO_ID" --engine-root "$ENGINE"
      --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json)
"$PRISM_CLI" "${work[@]}" --root "$CHIP" --status
```

[固定 DAG](../packages/prism-cli/prism_runtime/templates/dac/dag.yaml) が許す変更先は `workspace/cells/W_dac/design.json` だけ。内容例は次の UTF-8 正規 JSON で、末尾の改行も入れない。

```json
{"driver_n_um":2,"schema":"prism.dac-design/v1","work":"W_dac"}
```

出力インバータの NMOS 幅を 2 または 4 µm、PMOS 幅をその倍に固定する。ラダー、入力段、負荷、刺激、観測点は変えない。外部エンジンが回路図と独立な参照 SPICE を組み立て、実際のネットリストと照合する。Pi から設計を編集せず、担当者が許可範囲を確認して設計ファイルだけをコミットする。その後、固定 [Undine 環境](../packages/prism-cli/adapters/undine/README.ja.md) で実行する。`WORK_OUTPUT` は審査原本と分け、チップ外の新規絶対パスを選ぶ。

```bash
"$PRISM_CLI" "${work[@]}" --root "$CHIP" --output "$WORK_OUTPUT"
```

終了 0 のとき返る `receipt_sha256` を `RECEIPT_SHA256` として外部に保存する。1 は電気または収支の不成立、2 は証跡・入力・実行環境の不備。失敗時は測定受領証を発行しない。`static_nw` は静止電流 nA と電源 mV の積を 1000 で割って切り上げ、割当と全体の双方に照合する。供給ピークは静止電流と別に報告する。

## 再確認と独立 CI

```bash
receipt=(--receipt "$WORK_OUTPUT" --receipt-sha256 "$RECEIPT_SHA256")
"$PRISM_CLI" "${work[@]}" --root "$CHIP" "${receipt[@]}"
```

測定時の HEAD と異なる commit への流用は不可。次の設計に変更したら、`--status --previous "$OLD_HEAD"` で同じ Freeze に属する祖先の設計と入力を比較できる。設計変更で `W_dac`、`A_budget_check`、`I_dac` の再検証が必要になり、契約と G1 は維持する。

外部送信の許可と [runner の資格](runner-qualification.ja.md) を別途確認する。Work PR は最新 main の子 1 件、`prism/work-1-<base>` とし、変更は設計だけ。[供給時の照合](runner-qualification.ja.md#stage-0-の供給) では `work` 専用の profile を使う。runner は Personal の記録を持たず、テストマージを独立測定する。HG1 の承認権限は持たない。`BASE_SHA`、`HEAD_SHA`、`MERGE_SHA`、`PR` は Work PR の値に設定し直す。次は最新テストマージのクリーンな checkout と元の設計の測定受領証を使う。

```bash
"$PRISM_CLI" "${work[@]}" --root "$MERGE_ROOT" "${receipt[@]}" \
  --base "$BASE_SHA" --head "$HEAD_SHA" --merge "$MERGE_SHA" --pr "$PR"
```

`external_matched` には、元の受領証・署名付き裁定に結び付いた Freeze・新たなローカル再測定・最新 Actions の対象とジョブの一致が必要。生波形は日時等の先頭 3 行を除く全データを比較する。ローカルだけの `receipt_matched` は外部 CI 成功を示さない。どちらの結果も `work_result=Unverified` のままである。
