[English](dashboard.md) · **日本語**

# PRISM 開発ダッシュボード

[本体](../README.ja.md) · [CLI](../packages/prism-cli/README.ja.md) · [Pi](../packages/pi-extension/README.ja.md)


## 表示言語

`prism dashboard --lang en` で英語表示を開始できます。画面の言語選択はそのタブだけに適用されます。指示の入力中や Pi の受信待ち、宛先を変更している間は、誤送信を避けるため切り替えできません。保存済みの審査資料は生成時の言語を表示し、画面の切り替えでは翻訳しません。

## 最短で開く（3 行）

- **Pi の中**: `/prism-dashboard`
- **単独（チップから直接）**: `prism dashboard --root "$CHIP"`（`--mode` は `prism.json` から自動判別）
- **ブラウザ**: 表示された `http://127.0.0.1:<port>/#<token>` を開く（`--open` で自動起動を試行）

チップの再初期化や信頼設定の変更は不要。ダッシュボードは承認、CI 照合、再測定、マージ、提出を実行しない。表示は指定した観測時点の情報で、現在の HEAD や署名の有効性を保証しない。

## 単独で見る

`interview-check`、`ralplan-evidence`、`hg1-dossier`、`oracle-dag` はチップ外の既定状態パス（`${PRISM_STATE_HOME:-${XDG_STATE_HOME:-~/.local/state}/prism}/chips/<slug>/progress.json`、環境変数 `PRISM_STATE_DIR` で上書き可）へ最新状態を自動保存します。チップリポジトリに対して次を実行するだけで直近の状態を開けます（終了は `Ctrl+C`）：

```bash
prism dashboard --root "$CHIP"
```

記録がまだ存在しない場合、他チップ（DAC 等）の参考配分は表示せず、空の状態と次の行動を表示します。参考配分（デモ）を見たいときだけ `--demo` を明示します：

```bash
uv run --locked prism dashboard --mode undine --demo
```

次は使い捨ての Mock を作り、予算超過を確認する例。合格例は最後のパスの `over` を `pass` に替える。チップと出力は一時ディレクトリに置く。

```bash
demo_dir=$(mktemp -d)
uv run --locked python -m examples.atomic.demo --output "$demo_dir/demo"
uv run --locked prism dashboard --mode mock --report "$demo_dir/demo/over/GateResult.json"
```

## 審査資料の閲覧

ダッシュボードの「審査資料を開く」から同じタブで `/dossier` に移ります。重大異議を検索し、比較したい指摘を選んで並べられます。参照の照合は参照先の存在だけを示します。根拠の妥当性は原文で確認してください。署名手順は案内専用です。進捗を移すときは、隣接する `progress.json.*.json` も一緒に保護して移してください。

旧進捗の抜粋は一部表示と明記されます。HG1 原本と別途確認した原文の SHA-256 がある場合は、エンジンのルートから次の手順で新しいチップ外の閲覧用コピーを作成できます。署名情報は引き継ぎません。

```bash
PYTHONPATH=packages/prism-cli python3 tools/dashboard_archive.py --progress "$OLD_PROGRESS" --gate "$GATE" --bundle "$HG1_BUNDLE" --review-sha256 "$REVIEW_SHA256" --output "$NEW_EXTERNAL_DIR"
prism dashboard --mode chip --report "$NEW_EXTERNAL_DIR/progress.json"
```

## 観測対象

画面最上部の **「いま止まっている理由」** パネルに構造化ブロッカー（`AI 対応`／`人間判断` バッジ付き）を表示し、項目クリックで該当 DAG ノードへ移動します。その下に Walking Skeleton から HG1、G1 凍結、Work、予算監査、統合・物理検証、出荷審査 HG2、`can_tapeout` までをプロファイル別の **Atomic Gate DAG** で俯瞰します。現行版の `can_tapeout` は常に `false`。

`--report` にはチップ外に保存した次の JSON を一つ指定する（省略時は `--root` の最新状態ファイルを自動読込）。[表示対象の検査](../packages/prism-cli/prism_runtime/dashboard_view.py) は `domain` とモード、スキーマ、結果ごとの必須項目を照合する。表示中は約 2.5 秒ごとに読み直す。入力が消えた場合は空状態へ戻し、形式・モードが合わない場合はエラー表示に切り替える。

| 入力 | 表示 |
|---|---|
| `prism.chip-progress/v1`（`interview-check` / `ralplan-evidence` / `hg1-dossier` / `oracle-dag` / `hg2-dossier` が自動出力） | チップ名・モード・構造化ブロッカー（`blocked_reasons`）・Pre-HG1 サマリ・DAG 並列波・バジェット・Trajectory・Dossier |
| `prism.chip-dag-status/v1`（`oracle-dag --json` の出力） | マルチウェーブ並列 Work DAG・クリティカルパス・Merkle Early Cutoff・予算予測／実測 |
| `review --json`、`distill --json` の workflow レポート | 審査状態とコミット。Undine は予算配分、Mock は G1・Work・予算監査の状態と集計値 |
| `hg1-decision --json` の `prism.personal-hg1-state/v1`（`--latest` などの履歴応答は対象外） | HG1 の状態と対象の CI マージ。凍結済みの記録なら Work 解放も表示 |
| `undine-work --json` | `--status` は着手状態。測定・受領証照合では公称結果、静的予算、PVT の測定・未測定件数も表示 |
| Mock の `gate-check --json` | 単体の測定値。`GateResult.json` と同じ場所に対象が一致する `BuildSpec.json` がある場合に配分と比較 |
| Mock の `budget-audit --json` | 監査が集計したチップ全体の予測または測定値と上限。雑音は監査側で RSS 合成済み |

グラフの縦線は上限を示す。赤は超過。未取得の指標は `0%` ではなく「未取得」と表示する。署名、承認応答、秘密、raw、対話、Trajectory 本体は指定しない。

## Pi と接続する

CLI と同じ固定版の [Pi 拡張](../packages/pi-extension/README.ja.md) で `/prism-dashboard` を実行し、表示された URL を開く。`workflows/pre-hg1.js` の段階別進捗や構造化ブロッカーは自動送信され、実行完了後に `/prism-dashboard` を開いても直前の結果が表示されます。

[隔離 Worker](worker-isolation.ja.md) は識別子の先頭 8 桁を表示し、最大 32 件を保持する。台帳や承認状態は [Personal](personal.ja.md) で確認する。追加指示は同じセッションのメインエージェントの次のターンに渡す（1 件 1,000 文字まで、待機 8 件まで、5 分失効、署名・承認・Reviewer 注入には使えない）。`/prism-dashboard stop` または Pi セッション終了で停止する。

## 困ったとき

| 症状 | 原因と対処 |
|---|---|
| ブラウザで開けない | 起動時に表示された `#<token>` 付き URL 全文を貼り付けてください。WSL の場合は Windows 側ブラウザから `127.0.0.1` で開けます（ネットワーク設定で制限される環境ではポート転送または同一側ブラウザを使用）。 |
| 表示が古い／空のまま | `PRISM_STATE_DIR` が Pi と単独 CLI で一致しているか確認してください。`start.sh` は既定の `PRISM_STATE_DIR` を自動引き継ぎします。 |
| `chip` モードで起動しない | CLI と Pi 拡張の版が揃っているか `prism doctor --strict` で確認してください。 |
| 「Pi 未接続」のまま | 単独 CLI 起動時は観測専用です。追加指示を送るには Pi 内で `/prism-dashboard` を実行してください。 |

## アクセス境界

- 待受は IPv4 ループバックの一時ポートのみ。起動ごとに発行する URL はアクセス権を含むため共有や転送をしない。外部 CDN やテレメトリーは使わない。
- Undine はサーバー全体の読み取り専用モードを確認できるまで UI を開かない。
