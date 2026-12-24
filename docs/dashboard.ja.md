[English](dashboard.md) · **日本語**

# PRISM 開発ダッシュボード

[本体](../README.ja.md) · [CLI](../packages/prism-cli/README.ja.md) · [Pi](../packages/pi-extension/README.ja.md)

チップの再初期化や信頼設定の変更は不要。ダッシュボードは承認、CI 照合、再測定、マージ、提出を実行しない。表示は指定した観測時点の情報で、現在の HEAD や署名の有効性を保証しない。

## 単独で見る

本体の `packages/prism-cli` から次を実行する。端末の URL 全体を同じ PC のブラウザで開く。終了は Ctrl+C。資料を指定しない場合は同梱の DAC 予算を参考配分として示す。実チップや Undine プロジェクトの探索は行わない。

```bash
uv run --locked prism dashboard --mode undine
```

次は使い捨ての Mock を作り、予算超過を確認する例。合格例は最後のパスの `over` を `pass` に替える。チップと出力は一時ディレクトリに置く。

```bash
demo_dir=$(mktemp -d)
uv run --locked python -m examples.atomic.demo --output "$demo_dir/demo"
uv run --locked prism dashboard --mode mock --report "$demo_dir/demo/over/GateResult.json"
```

## 観測対象

Walking Skeleton から HG1、G1 凍結、Work、予算監査、統合・物理検証、出荷審査 HG2、`can_tapeout` までをプロファイル別の **Atomic Gate DAG**（SVG エッジ＋カード構成、デスクトップ横展開／モバイル縦展開のレスポンシブ表示、Smoked Optical Prism Glass テーマ）で俯瞰する。EDV はエポック更新用の知見抽出として `G1 Freeze`／`Work` から分岐する。各ノードを選ぶと必要条件・依存元・依存先が読める。公称 Pass でも全 PVT や物理検証は未完了。現行版の `can_tapeout` は常に false。

`--report` にはチップ外に保存した次の JSON を一つ指定する。[表示対象の検査](../packages/prism-cli/prism_runtime/dashboard_view.py) は `domain` とモード、スキーマ、結果ごとの必須項目を照合する。表示中は約 2.5 秒ごとに読み直す。前の資料から状態を補完しない。入力が消えた場合や形式・モードが合わない場合は観測値を消す。

| 入力 | 表示 |
|---|---|
| `review --json`、`distill --json` の workflow レポート | 審査状態とコミット。Undine は予算配分、Mock は G1・Work・予算監査の状態と集計値 |
| `hg1-decision --json` の `prism.personal-hg1-state/v1`（`--latest` などの履歴応答は対象外） | HG1 の状態と対象の CI マージ。凍結済みの記録なら Work 解放も表示 |
| `undine-work --json` | `--status` は着手状態。測定・受領証照合では公称結果、静的予算、PVT の測定・未測定件数も表示。未測定の面積は空欄 |
| Mock の `gate-check --json` | 単体の測定値。`GateResult.json` と同じ場所に対象が一致する `BuildSpec.json` がある場合に配分と比較 |
| Mock の `budget-audit --json` | 監査が集計したチップ全体の予測または測定値と上限。雑音は監査側で RSS 合成済み |

グラフの縦線は上限を示す。赤は超過。資料に上限がなければ比率は表示しない。署名、承認応答、秘密、raw、対話、Trajectory 本体は指定しない。

## Pi と接続する

CLI と同じ固定版の [Pi 拡張](../packages/pi-extension/README.ja.md) で `/prism-dashboard` を実行し、表示された URL を開く。再実行で同じ URL を確認できる。接続中の審査・Work 再検証から状態を受け取り、同じセッションの workflow が発行するエージェントの状態、試行回数、役割を表示する。個別の実行履歴は Pi の `/workflow trajectory` から確認する。過去ログを読み込む機能はない。

[隔離 Worker](worker-isolation.ja.md) は識別子の先頭 8 桁を表示し、最大 32 件を保持する。上限を超えたら実行中以外から先に除く。起動拒否、実行中、候補受領、中断は実行状況を示す。台帳や承認状態は [Personal](personal.ja.md) で確認する。

Run の番号は画面の起動中だけ有効。Pi の予算イベントが届くと、最後の通知に含まれるトークン数、費用、時間、起動数を設定済みの soft / hard 上限と比較する。連続計測ではないため、通知がない間はグラフを更新しない。HG1 の前景確認からは対象マージ、承認モード（Strict / trustful）、確認待ち・署名待ちの区別だけを受け取る。回答内容や署名要求は表示しない。

追加指示は同じセッションのメインエージェントの次のターンに渡す。送信自体では推論を開始しない。1 件 1,000 文字まで、待機は 8 件まで。5 分で失効し、停止時も未送信分を破棄する。引き渡し済みは Pi のターンへの挿入を示し、モデルの実行や対応完了を保証しない。渡した指示は通常の Pi 会話や推論先に含まれ得る。署名、秘密、承認には使わない。Reviewer や裁定処理への直接注入は行わない。

`/prism-dashboard stop` または Pi セッションの終了で停止する。単独の CLI ではチャットは無効。ブラウザを閉じただけではサーバーは終了しない。

## アクセス境界

- 待受は IPv4 ループバックの一時ポートのみ。起動ごとに発行する URL はアクセス権を含むため共有や転送をしない。外部 CDN やテレメトリーは使わない。
- Undine はサーバー全体の読み取り専用モードを確認できるまで UI を開かない。LLM を停止するだけでは編集機能が残る。上流対応では保存、編集、実行を含む変更系 API をサーバー側で拒否し、読み取り専用であることを接続前に識別できる必要がある。
