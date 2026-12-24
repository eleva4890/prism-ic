[English](README.md) · **日本語**

# Atomic Gate — 単一 Work の検証

[CLI](../../README.ja.md) · [予算監査へ](BUDGET.ja.md)

`packages/prism-cli` で実行する。以下は **隔離した Mock デモ専用**。実チップの履歴には使わない。`--output` を省略すると終了時に一時領域を削除する。出力にはチップ外の新規ディレクトリを指定する。

## Walking Skeleton

HG1 の判断前に何を確認できるかを試す。依存導入済みの Linux で Git と Python を使う。モデル、PDK、YubiKey、GitHub は不要。

```bash
preview=$(mktemp -d)/preview
uv run --locked python -m examples.atomic.demo --walking-skeleton --output "$preview"
```

端末に Decision Brief と停止理由を表示する。保存先の `WalkingSkeleton.html` で信号と配置を確認し、`review_manifest.md` の予算と Watchlist を読む。波形の指紋は `MachineFacts.json` の `l1_trace_sha256` に対応する。標準例の最終出力は 902 mV。

`ready_for_review` はローカルの資料が揃った状態。AI 審査と本人の判断は未実施で、承認済み宣言、Work の解放、提出権限は生じない。プレビューでは一時 Git を破棄し、資料 3 件だけを保存する。

## Atomic Gate

以下は独立した Work の試験。配布用 SHA、契約合格、G1 凍結はテスト入力。

```bash
run=$(mktemp -d)/demo
uv run --locked python -m examples.atomic.demo --output "$run"
```

| 出力先 | `W_frontend` の設計 | 条件 | 最大電流 | 最大電力 | 結果 | 合格証跡 |
|---|---|---|---:|---:|---|---|
| `fast` | 25 fingers、未コミット | tt | 75 µA | 90 µW | Pass | なし |
| `over` | 同じ設計をコミット | tt / ss / ff | 90 µA | 108 µW | Fail | なし |
| `pass` | 20 fingers に修正しコミット | tt / ss / ff | 72 µA | 87 µW | Pass | あり |

[予算配分](../../prism_runtime/templates/budget.yaml) の 85 µA、100 µW を ff で超過するため、tt の Pass だけでは採用できない。

## 保存した DAG を確認する

[このデモ](demo.py) の模擬宣言はデモのプロセス内でだけ有効。別プロセスに引き継いで `gate-check` や `budget-audit` を通すことはできない。再測定は新規ディレクトリでデモを再実行する。

```bash
uv run --locked prism dag-status --dag "$run/chip/governance/dag.yaml" \
  --snapshot "$run/pass/snapshot.json" --passes "$run/pass/passes.json" --json
```

`dag-status` は保存した状態の検査だけで、認証・着手許可ではない。この例で `W_frontend` は `Valid`、`W_qualifier` と `A_budget_check` は `Unverified`。`Pending` は[収支監査](BUDGET.ja.md)の判定で、DAG の有効性とは別に読む。

## 入力と成果物

- [Git 境界](../../prism_runtime/git_snapshot.py)：`--base` の DAG から既存 `workspace/cells/<id>/design.json` 1 ファイルだけを許可する。HEAD・index・実ファイルを検証前後に照合する。範囲外変更、削除・改名、未追跡（ignore 対象も含む）、リンク、実行属性、サブモジュールは不可。通常ファイル最大 256 個、各 4 MiB、合計 16 MiB。チップは `/mnt/c` ではなく WSL の `/tmp` 等に置く。
- [測定条件](../../prism_runtime/gate.py)：解放済みで凍結されていない L3 Work が対象。`--fast` だけは対象 DUT の未コミット編集を許す。このとき `BuildSpec.json` の `commit_sha` は HEAD、`design_sha256` は作業ファイルを表す。full は Git blob と一致する入力が必要。
- [合否](../../prism_core/atomic.py)：`C_if.spec` と `C_budget.<Work>`、固定 TB、環境、同じ入力の全条件を照合する。両ビューの一致、簡易 DRC、到達電圧、PEX 乖離、各軸の最悪値を検査する。実回路の物理検証ではない。
- **保存**：`--output` は全登録 Worktree と Git 共有管理領域の外にある未作成ディレクトリ。外部の読込も同じ境界で、リンクや `..` を経由できない。`BuildSpec.json`、`EnvDigest.json`、`EvidenceRecord.json`、`trace.json`、`waveform.html`、`GateResult.json`、`ReviewManifest.json` を出力する。数値と HTML は同じ trace 由来。full 合格時だけ `snapshot.json`、`passes.json`、`BudgetAudit.json` を追加する。チップの合格履歴は更新しない。
- **確認**：`evidence_sha256` は測定レコード、`receipt_sha256` は入力も含む合格証跡のハッシュ。Fast や Fail では後者は null。ハッシュは署名ではない。
