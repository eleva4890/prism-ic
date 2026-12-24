[English](phase0-ci.md) · **日本語**

# Mock HG1 の機械検証と GitHub Actions の照合

[使い方](../README.ja.md) · [Pi の審査資料](../packages/pi-extension/README.ja.md) · [Work PR](work-pr.ja.md) · [Level 1 ECO](../packages/prism-cli/examples/atomic/BUDGET.ja.md)

実 EDA の手順は [Undine HG1](undine-hg1.ja.md) を参照。

**このページは非公開 Mock 専用。照合結果は人間の裁定・Freeze・マージ許可ではない。** ローカル検査、外部実行の照合、人間の判断を分ける。`gate-ci` は GitHub に接続しない。`ci-verify` のみ、明示的に `gh api` で GitHub を読み取る。両方とも `checkpoint()` を呼ばない。

## HG1 の検査依頼

新規チップは Work が未解放なので、設計変更 PR で最初の機械検証を代用できない。初回コミット後、未凍結・合格履歴なし・ECO 履歴なしの骨格で [phase0-skeleton](../packages/pi-extension/README.ja.md) を実行する。初回コミット自体は承認ではない。`pending_external_ci` は Actions 起動済みという意味ではない。

1. 同一実行の `archive["HG1Submission.json"]` の `path` と `sha256` を、チップ外で `SUBMISSION` と `SUBMISSION_SHA256` に設定する。設計判断と監査を含むので Git に入れない。入力ファイルから期待ハッシュを計算し直さない。`BASE_SHA` は審査したクリーンな HEAD、`EPOCH` は対象世代、`CHIP` はチップルート。CLI と各 pin は [固定導入](../BOOTSTRAP.ja.md) 時のものを使う。
2. まず dry-run。外部に接続しない。CLI が骨格、初期予算、配置、過去世代の入力、構造化された回答、Veto の有無を再確認する。対象変更時は再審査する。

```bash
hg1=(--mode mock --root "${CHIP:?}" --base "${BASE_SHA:?}" --epoch "${EPOCH:?}"
     --ci-sha "${PRISM_CI_SHA:?}" --submission "${SUBMISSION:?}" --sha256 "${SUBMISSION_SHA256:?}" --json)
"${PRISM_CLI:?}" hg1-request "${hg1[@]}"
```

3. ローカル分岐が必要な場合だけ、同じ Bash で次を実行する。既存 Git 名義が必要。`prism/hg1-<epoch>-<base>` を新規作成し、作業中の HEAD・index・ファイルを変更しない。既存 ref の更新や自動送信はしない。

```bash
"$PRISM_CLI" hg1-request "${hg1[@]}" --branch
```

4. 変更は `governance/hg1-001.json`（世代別、3桁）1件の追加だけ。内容は版、対象、SHA、契約・機械事実・提出物のハッシュ。AI 本文、承認、測定履歴を入れない。ファイル作成だけでは合格しない。PR 送信は別工程で、`work-pr --publish` はこの分岐に使用しない。
5. [外部 Workflow](../.github/workflows/prism-gate.yml) は PR head が現 base の単一子であることと、head / テストマージの同一 tree を要求する。両親の順序、管理ファイル、追加範囲を確認し、base とマージで L1 の疎通・予算・配置を再計算する。`commit_sha` 以外の機械事実が異なる場合は拒否。CI は審査本文や審査者の本人性を検証しない。**検証依頼をマージしても G1 は未凍結のまま**で、Work は解放されない。

## 最新の外部実行を照合する

対象は `eleva4890/prism-mock-…` の個人所有・非公開・非 fork・非アーカイブの専用 repo。配信されたエンジンと Reusable Workflow の固定 SHA、チップからの実行権限、`PRISM_ENGINE_TOKEN`、ローカルで信頼できる `gh` と読取認証（対象 repo の Actions・Contents・Pull requests）が必要。秘密や一時トークンを引数に入れない。コマンドは必要な識別子を GitHub に送信するが、設計・審査本文のアップロードやリモート書込みは行わない。

- `REPO` は owner/repo、`REPO_ID` は信頼元で確認した GitHub の数値リポジトリ ID、`PR` は PR 番号。リポジトリ名だけで同一性を判断しない。
- `MERGE_ROOT` は最新の `refs/pull/<PR>/merge` を checkout したクリーンな専用 Git ルート。`origin` が `REPO` と一致し、祖先の測定履歴を参照できること。`BASE_SHA`、`HEAD_SHA`、`MERGE_SHA` は信頼できる PR イベントに対応する値。`HEAD_SHA` は PR head、`MERGE_SHA` はテストマージ。ローカルの手作りマージでは一致しない。
- `ENGINE` はチップ外の固定本体 checkout。`PRISM_ENGINE_SHA` と `PRISM_CI_SHA` はチップの自己申告から取得しない。

```bash
check=(--mode mock --root "${MERGE_ROOT:?}" --repo "${REPO:?}" --repo-id "${REPO_ID:?}" --pr "${PR:?}"
       --base "${BASE_SHA:?}" --head "${HEAD_SHA:?}" --merge "${MERGE_SHA:?}"
       --engine-root "${ENGINE:?}" --engine-sha "${PRISM_ENGINE_SHA:?}" --ci-sha "${PRISM_CI_SHA:?}" --json)
```

**HG1** の場合は外部提出物を再検証する。`hg1.subject_sha256` が審査対象の識別子であり、外側の CI 識別子とは異なる。

```bash
"${PRISM_CLI:?}" ci-verify "${check[@]}" --submission "${SUBMISSION:?}" --sha256 "${SUBMISSION_SHA256:?}"
```

**Work / 受領証更新 / ECO** の場合は HG1 提出物を渡さない。これらは現時点で隔離試験限定。[外部の宣言照合先](work-pr.ja.md) がない配布版では実際の Work は解放されない。

```bash
"${PRISM_CLI:?}" ci-verify "${check[@]}"
```

[照合処理](../packages/prism-cli/prism_runtime/observe.py) は固定版とテストマージをローカルで再検証し、PR、main、テストマージ ref、有効な caller、最新の run と attempt、実際の Reusable Workflow のパスと SHA、両ジョブの成功を GitHub API で照合する。成功 run だけを検索しない。`governance / PRISM receipt <digest>` は、固定ジョブが出した判定から次のジョブ名に反映したハッシュ。repo ID・PR・3 SHA・2つの配布 pin・run・attempt・判定全体を結合する。名前の一致だけやログの文字列は使わない。ジョブ取得後に最新 run と PR を再確認する。

`status: matched` は **照合時点での一致** のみ。欠落・曖昧な関連・100件を超える同一 head の実行一覧・再実行中・一部ジョブのみの再実行・失敗・古い結果は停止。実 API の項目・名前が想定と異なる場合も停止する。後続の書込みや取込時は再確認が必要。直接 push の防止、署名、承認者の認証、真正な実 EDA 検証はこの機能に含まれない。

## HG1 差し戻し草案

再照合時に限り、チップ外の JSON を `--feedback` で追加できる。上記 HG1 用 `ci-verify` に `--feedback "$DRAFT"` を付ける。同一 `hg1.subject_sha256` のみ有効で、別 attempt にも流用できない。

```json
{"decision":"Reject","subject_sha256":"<hg1.subject_sha256>","Reject理由":"過渡応答の余裕不足","追加制約":"低電源時の遅延を確認","方針ヒント":"負荷の仮定を再確認"}
```

`hg1.feedback.replan` は3タグの再計画入力案。自動送信・裁定の保存はせず `human_decision: null` を維持する。`Approve`、タグ欠落、別対象への転用、承認を装う追加フィールドは拒否する。
