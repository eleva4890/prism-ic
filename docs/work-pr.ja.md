[English](work-pr.md) · **日本語**

# Mock の Work PR と外部 CI

[Pi の探索結果](../packages/pi-extension/README.ja.md) → [CLI](../packages/prism-cli/README.ja.md) で再検証 → 新規ローカルブランチ → 必要な場合のみ非公開 Draft PR。**Bootstrap には含まれない。** 初期チップには Work の着手条件がない。模擬 Freeze や試験用の履歴を実チップへ転送しない。

実回路の手順は [Personal Freeze 後の DAC Work](undine-work.ja.md) を参照する。

[宣言の検査](../packages/prism-cli/prism_runtime/authority.py) は同一リポジトリ・Epoch の外部起点、祖先、審査対象、CI pin、契約・見積・配置・環境・TB・宣言受領証を照合する。予算が変わった場合は Level 1 の正確なマージを元の起点まで再生する。総上限の緩和・履歴の巻き戻しは不可。Mock には認証済み宣言の発行元がなく、配布版は宣言付きの Work・探索・予算・履歴審査を拒否する。以下の Work 操作は隔離試験での契約であり、実リポジトリを解放する手順ではない。`dag-status` は入力データの検査だけで、宣言の認証や着手許可はしない。

## 変更前の全条件測定と受領証更新

初回測定または DUT 取込後のクリーンな現 HEAD を `BASE` とする。`work-receipt --mode mock --root "$CHIP" --base "$BASE" --node "$NODE" --ci-sha "$PRISM_CI_SHA" --json` は既定 dry-run。`--branch` は `prism/receipt-<node>-<base>` を新規作成するだけ。Fast・失敗・既に Valid な Work・依存先の失効・予算超過では発行しない。候補や外部の `passes.json` をインポートしない。

[受領証の CI](../packages/prism-cli/prism_runtime/receipts.py) は同じ base の唯一の子、`governance/passes.json` だけの差分、head とテストマージの同一 tree を要求する。base で全条件再測定し、対象 Work 1 件と成立時の派生予算 Check だけを含む履歴全文を再生成する。マージ側の有効性と再測定も照合する。実 GitHub 送信・自動取込・本人裁定は行わない。

## 1. 推薦を読み取り専用で再検証する

探索を開始したクリーンなチップの Git ルートを `CHIP` に指定する。以下は本体側の Bash で実行する。`PRISM_CLI` と `PRISM_CI_SHA` は [固定版の導入時](../BOOTSTRAP.ja.md) と同じものを使う。

| 変数 | 信頼する入力 |
|---|---|
| `NODE` / `BASE` | 探索と同じ Work 名 / 変更前のフル SHA。探索開始時の HEAD や候補の SHA で代用しない |
| `BUNDLE` | `report.status == mock_recommendation` の実行結果にある `archive.candidates.path`（チップ外） |
| `BUNDLE_SHA256` | 同じ実行結果の `archive.candidates.sha256`。ファイルから期待値を計算し直さない |

```bash
opts=(--mode mock --root "${CHIP:?}" --base "${BASE:?}" --node "${NODE:?}"
      --ci-sha "${PRISM_CI_SHA:?}" --candidates "${BUNDLE:?}" --sha256 "${BUNDLE_SHA256:?}" --json)
"${PRISM_CLI:?}" work-pr "${opts[@]}"
```

期待値は `status: dry_run`、`head_sha: null`。CLI は起動時の失敗、戦略、全候補、選抜、監査を再検査する。未監査・VETO・全滅、対象や証跡の変化、試行 SHA の再構成不一致、base と差分なし、収支 `flags` があれば停止する。ハッシュの一致は監査主体の認証ではない。

## 2. 勝者だけをローカルに反映する

分岐が依頼範囲に含まれる場合のみ、同じシェルで実行する。Git の `user.name` と `user.email` が必要。

```bash
"$PRISM_CLI" work-pr "${opts[@]}" --branch
```

`branch_created` の `branch` と `head_sha` を控える。新コミットの唯一の親は `BASE`。変更は既存 DUT 1 ファイルのみ。全条件再測定、trace の一致、予算再検査を経て新規 ref を作る。既存ブランチ、起動元の HEAD・index・作業ファイルは変更しない。**送信まで起動元を切り替えず、候補一式と外部 pin を保管する。** Git GC で削除された試行は決定論的に再構成する。dry-run でも未参照オブジェクトを生成する。

## 3. 非公開 Draft PR を作る（外部書き込み）

送信する場合だけ実行する。`REPO` は専用の `eleva4890/prism-mock-…`、`WORK_HEAD` は手順 2 の `head_sha`。`ENGINE` は外部 checkout。次の前提が欠けたら停止する。

- 所有者として認証された `gh`、一致する `origin`、個人所有・非公開・非 fork・非アーカイブのリポジトリ。既定ブランチ `main` は `BASE` と同じ SHA。Draft PR を利用できること。
- 本体の固定版が配信済みで、チップから非公開 Reusable Workflow を利用可能。チップの Actions シークレット `PRISM_ENGINE_TOKEN` は本体 Contents 読み取り専用。ローカルの `gh` 認証とは別に管理する。
- 同名リモートブランチがないこと。GitHub Desktop 等で先に push しない。既存の `prism-chip-template` は対象外。

```bash
"$PRISM_CLI" work-pr "${opts[@]}" --publish "${REPO:?}" --head "${WORK_HEAD:?}" \
  --engine-root "${ENGINE:?}" --engine-sha "${PRISM_ENGINE_SHA:?}"
```

[GitHub 連携](../packages/prism-cli/prism_runtime/github.py) は `gh api` で DUT、コミット情報（氏名・メールを含む）、新規 ref、5 章の機械要約を送る。ローカルの試行履歴、対話、監査本文、波形は送らない。ツリーとコミットの SHA が不一致なら ref 作成前に停止。ref 作成と PR 作成は別リクエストなので、途中失敗時はリモートの残存状態を確認し、盲目的に再試行・削除しない。

## 4. PR と検証対象を照合する

`pr_created` でも `external_ci: unverified`。最新結果の [GitHub API 照合](phase0-ci.ja.md#最新の外部実行を照合する) は別の `ci-verify` を使う。`can_merge` は常に `false`。現在の運用では保護ルールの強制を前提にできない。人間が以下を確認する。

この文書の `work-pr` は DUT 専用。[Level 1 ECO](../packages/prism-cli/examples/atomic/BUDGET.ja.md#level-1-の隔離デモ) は別のローカル分岐で、CI は予算と履歴の 2 ファイルだけを対象に起点から取引全体を再検証する。PR の base が異なる場合や DUT 変更を混ぜた場合は拒否する。ECO の GitHub 送信は未実装。

1. 最新 Work PR の base / head、変更対象が DUT 1 ファイルのみであること、チップ側 `.github/workflows/prism-ci.yml` の呼出先と外部 SHA を確認する。
2. [prism-gate](../.github/workflows/prism-gate.yml) が同一リポジトリの `pull_request` の **最新テストマージ** に対して実行されたことを確認する。親は順に base、PR head。fork、初期化、任意の契約変更、複数 Work の変更は対象外。[HG1](phase0-ci.ja.md) は検査依頼ファイル 1 件のみを追加する別経路。
3. `sync --check` と `gate-ci` の双方を確認する。`work_result: Pass` でも収支超過・依存関係上の失効は `result: Fail`。収支 `Pending` で無関係な Work の `stale:` だけは局所検査を止めないが、警告を保持し、未測定・失効を譲与元や全体合格には使わない。`base_ci_sha` は宣言値。`review_authenticated: false` で、実行・Reviewer・G1 承認の真正性は証明しない。この Workflow は `main` への直接 push を検査しない。
4. 未実行・保留・スキップ・失敗・対象 SHA の不一致ならマージしない。成功しても自動マージしない。

次は**診断用のローカル再生**。`MERGE_ROOT` は GitHub イベント由来の `MERGE_SHA` を checkout した別のクリーンな Git ルートで、両親と履歴中の Work 測定コミットまでの祖先が必要。イベントの値をチップの自己申告から採らない。Actions 成功の代替ではない。

```bash
"$PRISM_CLI" sync --check --root "${MERGE_ROOT:?}" --ci-sha "$PRISM_CI_SHA" --json &&
"$PRISM_CLI" gate-ci --mode mock --root "$MERGE_ROOT" --base "${BASE_SHA:?}" \
  --head "${HEAD_SHA:?}" --merge "${MERGE_SHA:?}" --json
```
