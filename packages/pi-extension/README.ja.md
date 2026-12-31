[English](README.md) · **日本語**

# PRISM Pi 拡張

前回の未解決 P0 には Critic が `prior_issue_reviews` で1件ずつ回答し、争点 ID、判定、今回の根拠参照、判断理由を記録します。反証の妥当性は Critic が判断します。汎用 chip の Epoch 2 以降は参考審査までです。

自律修正では同じ外部ディレクトリの基準と証拠を保持します。Work 探索の `trial_ledger` は `.budget.json`、`.lock` と一緒に保管します。独立実行で同時使用はできません。記録の破損や中断を検出した場合は検証済みの記録を復元してください。

[本体](../../README.ja.md) · [CLI の機械検査](../prism-cli/README.ja.md) · [開発と結合試験](../../CONTRIBUTING.ja.md#pi)

同梱 DAC の [PVT 並列診断](../prism-cli/adapters/undine/README.ja.md#参照-dac-の-pvt-診断)は開発用の独立した入口。`pi-extensible-workflows` の `parallel` で条件を分配する。推論とチップ側 Workflow の登録は行わない。

## 起動

[Bootstrap](../../BOOTSTRAP.ja.md) が完了し、設計・審査の依頼を受けてから起動する。両モードとも [専用ユーザー、Rootless Docker、固定 Worker](../../docs/worker-isolation.ja.md#個人環境の準備) が必要。Controller が認証、推論通信と予算を管理し、Worker はロールの応答と Builder の試行を扱う。

`CHIP` は clean なチップ、`ENGINE` と `PRISM_CLI` はチップ外の同じ固定版を指す絶対パス。両 SHA と Worker イメージ ID は信頼元から取得する。正式な審査・前景確認では、先に [原本共有用のシェル](../../docs/worker-isolation.ja.md#原本の受け渡し)を準備する。

```bash
(
  set -eu
  export PRISM_ENGINE_SHA="${PRISM_ENGINE_SHA:?}" PRISM_CI_SHA="${PRISM_CI_SHA:?}"
  export PRISM_MODE="${PRISM_MODE:?mock, undine, または chip を指定}"
  export PRISM_CLI="${PRISM_CLI:?}" PRISM_WORKER_IMAGE="${PRISM_WORKER_IMAGE:?}"
  cd "${CHIP:?}"
  bash "${ENGINE:?}/packages/pi-extension/start.sh"
)
```

起動前にチップの宣言に合わせて `export PRISM_MODE=mock`、`export PRISM_MODE=undine`、または `export PRISM_MODE=chip` を実行する。未指定では停止する。[start.sh](start.sh) は外部 CLI の `launch` を通じて strict 診断を行い、同じ一時領域の Workflow ホスト → Trajectory → roles → 本拡張を読み込む。起動ごとに固定 lock と npm オフラインキャッシュが必要。手元の `node_modules` は使わず、追加拡張も指定しない。プロジェクトを信頼するかは人間が判断する。Pi の `/prism-status` で 5 関数を確認する。診断は推論しないが、ワークフローは機械条件が揃うとモデルへ入力を送る。

[Undine](../prism-cli/adapters/undine/README.ja.md) では EDA 環境変数も export する。Epoch 1 の `prismSkeletonGate` と、専用の依頼を指定した [Work の独立監査](#work-の独立監査)に対応する。通常の審査では回答を同じ測定に結合し、`pending_external_ci` で停止する。[HG1 の手順](../../docs/undine-hg1.ja.md)で取込を済ませたテストマージだけが前景の `checkpoint()` に進める。本人回答の run ではモデル呼出し、署名、マージを行わない。

進捗と追加指示には任意で[ダッシュボード](../../docs/dashboard.ja.md#pi-と接続する)を使う。

Undine HG1 の Architect と Reviewer は各 600 秒、測定と回答照合の CLI は各 240 秒。Mock のエージェントは各 120 秒。PRISM はモデルの出力トークン上限を上書きしない。既定のまま実行する場合は Pi の `modelOverrides` で `maxTokens` を変更せず、起動時の `budget.tokens` も指定しない。プロバイダ側の制限や残高判定は残る。タイムアウトは設計否決ではない。自動再試行せず、途中の回答を審査資料に採用しない。中断時の利用量表示がゼロでも無課金とは限らない。

## Workflow の選択

`workflow` ツールに下表の `scriptPath` と `args` を渡す。パスはチップルート基準。各ラッパーは [scaffold.py](../prism-cli/prism_runtime/scaffold.py) から生成される。Mock の `epoch` は 1〜32、HG1 / HG2 に限り省略時は 1。Undine の前景審査と本人確認は `epoch` に 1 を明示する。`base` は外部で確認した変更前のチップコミット（小文字 16 進 40 桁）。

| scriptPath | 登録関数 | args 例 | 開始条件と目的 |
|---|---|---|---|
| `workflows/pre-hg1.js` | `prismPreHg1Ralplan` | `{"intent_path":"/tmp/pre-hg1/intent.json","step_sec":600,"max_iterations":10,"total_sec":6000}` | 必須 `interview-check`（または明示 `skip_interview:true`）→ 決定論的 `compile-graph`・`ralplan-evidence` → 1 指摘 1 ステップの有界修正・条件緩和差分ガード（fail-closed）→ 本体スキーマ検証付き Planner/Challenger/Critic（1〜50 ステップ）→ `prism.ralplan/v2` と `ralplan-check` |
| `workflows/phase0-skeleton.js` | `prismSkeletonGate` | `{"epoch":1}` | 初回コミット後の入口。G1 凍結前に L1 疎通・配置・見積収支・Watchlist を審査 |
| `workflows/refine-block.js` | `prismRefineBlock` | Mock: `{"node":"W_frontend","base":"<SHA>"}`<br>Chip: `{"node":"W_digital","base":"<HG1凍結SHA>","repo_id":1}` | 解放済み Work の再検証。Fail のときだけ有界改良（`chip` では `work_design_patch` を `oracle-work --patch -` で隔離コミット評価、`mock` では並列 Type A 探索）と別ベンダー Reviewer 監査（`work_audit`）を実行。自動マージや `HEAD` 移動は行わない |
| `workflows/distill-epoch.js` | `prismDistillEpoch` | `{"epoch":1}` | 有効な全条件測定が 1 Work 以上あれば知見の草案を作成 |
| `workflows/tapeout-gate.js` | `prismTapeoutGate` | `{"epoch":1}` | G1 凍結、全ノード Valid・解放済み、全 Work の L3 測定、収支 Pass・警告なし。EDV 後に HG2 を審査 |

**新規 Mock チップは HG1 資料と検査依頼まで。** HG1 の監査が Veto でなければ `archive["HG1Submission.json"]` に提出物と SHA-256 を保存する。外部 CLI の [機械検証依頼・Actions 照合](../../docs/phase0-ci.ja.md) は別操作。 `blocked` は `report.facts.blockers` を確認する。推論は行われない。`pending_external_ci` は外部検証が必要という表示で、CI 起動や承認ではない。`vetoed` は監査による差し止め、`mock_draft` は知見草案。Mock のどの入口も `checkpoint()`、設計反映、出荷、世代遷移を実行しない。

### Pre-HG1 タイムボックス・自動修正オプション（`workflows/pre-hg1.js`）

`prismPreHg1Ralplan` は `1〜50` ステップ（`max_iterations`）・時間上限（`step_sec` / `total_sec` / `wrap_up_sec` / `stall_steps`）・1 指摘 1 コミットの `governance/`・`verify/` 修正（部分置換 `edits` または `files`）・途中ステップ高速化（`cache_dir` / `fast_check_steps`）・条件緩和差分ガード（`base_revision` / `approved_relaxations` / `allow_relaxation`）に対応する。`auto_repair_steps: true`（または `findings` 指定時）に初期の `ralplan-evidence` が AI 修正可能な `MECHANICAL_BLOCKED` なら、そのまま修正ループへ入る。未承認の緩和コミットは `refs/prism-rejected-relaxation/<sha>` へ退避した上で `HEAD` を直前コミットへ巻き戻して停止する。

10 ステップ × 10 分の実行例：

```json
{
  "intent_path": "/tmp/pre-hg1/intent.json",
  "step_sec": 600,
  "max_iterations": 10,
  "total_sec": 6000,
  "wrap_up_sec": 90,
  "stall_steps": 3,
  "auto_repair_steps": true,
  "fast_check_steps": true,
  "cache_dir": "/tmp/pre-hg1/cache",
  "base_revision": "<40桁のオーナー基準コミットSHA>",
  "findings": [
    {"id": "P0-1", "order": 1, "file": "verify/run_work.py", "line_hint": "L420", "summary": "最悪コーナー判定の抜けを修正"}
  ]
}
```

### Work の独立監査

汎用 chip の独立監査には [設計契約とテープアウト審査](../../docs/rev51-design-contract.ja.md) の手順で、凍結済みの候補に対する依頼を作成する。依頼ファイルを作るだけでは Reviewer は起動しない。

Undine の隔離検証では、Controller は [Gatekeeper が固定した依頼](../../docs/hg2.ja.md#前景監査の取得) の正規 JSON をチップ外の専用ファイルに置く。リンクと第三者の書込み・閲覧を拒否する。起動元から絶対パスを `PRISM_WORK_REVIEW_FILE`、保護側で確認した SHA-256 を `PRISM_WORK_REVIEW_SHA256` に指定する。

Pi の `workflow` は `name=tapeout-gate`、`scriptPath=workflows/tapeout-gate.js`、`foreground=true`、`budget={"agentLaunches":{"hard":1}}`（chip モードで最大 2 回の判定不変構造修復を許可する場合は `{"hard":3}`）。引数は `{"work_review_sha256":"<依頼の SHA-256>"}`（任意で `dry_run:true` を付けると推論 0 回で前提のみ検証。`epoch` との併用不可）。起動時は `--tools workflow`、`HOME="$(mktemp -d /var/tmp/prism-pi.XXXXXXXX)"`、`~/prism-chips/<同名>` を揃え、事前に `prism launch --mode chip --engine-root "$ENGINE_ROOT" --engine-sha "$ENGINE_SHA" --ci-sha "$CI_SHA" --work-review "$REQUEST" --dry-run -- --tools workflow` で確認する。固定モデルの `prism-reviewer` が 1 試行 600 秒以内で監査し、書込み・シェル・本人裁定は行わない。出力は依頼と測定のハッシュ、監査本文。通常の Mock の `tapeout-gate` には流用できない。

## 条件と候補の並列実行

[共通の実行処理](functions/parallel.ts)は、固定幅バッチの `runBatches` に加え、動的 Dependency-Frontier スケジューラの `runFrontier`（同時実行 1〜8 件、開始前の閉路拒否、`0ms` `earlyCutoff` 連鎖解決、選択的下流隔離、完了順に依存しない計画順返却）を提供する。また [構造化サブエージェント実行](functions/structuredSubagent.ts) は、終端結果スキーマに対する整数正規化・`prism schema --validate` 二段階検疫を行い、構造違反時のみ同一 `facts_sha256` 上で最大 2 回の有界修復を行う（任意ツールの付与や有効な `VETO` / `BLOCK` / `REJECT` 判定の再試行・緩和は一切行わない）。

- 条件別の診断では、測定側が契約、条件、保存済み試料を照合し、残った条件だけを渡す。診断結果に昇格の効力はない。
- Mock の候補探索では、検証済みの 3 戦略を別々の Worktree で実行する。中断後に届いた推論や試行の結果は使わない。すでに送信した推論の課金取消は保証しない。

## 汎用チップの試行管理

`chip` の自律探索にはチップ外の `trial_ledger` が必要です。継続時も同じ台帳を使います。`budget_stopped` は試行上限などによる停止を表します。CPU 時間は参考値です。[試行上限と審査資料](../prism-cli/README.ja.md#試行上限と審査資料)も参照してください。

## Mock の Type A 探索

1. [prismRefineBlock](functions/prismRefineBlock.ts) は検証用 Worktree で回路を変えずに全条件測定する。Pass かつ収支警告なしなら起動元との一致を確認し推論ゼロで終了。未解放、不正入力、ツール障害、スナップショット変化は再設計せず停止する。
2. 全条件 Fail の場合だけ Architect が `SearchCharter` を提案する。`direct` / `buffered` / `split` と電流最小・面積最小・余裕最大を各 1 回割り当てる。異なる理由と最低 1 件の逆張り枠が必要。
3. `parallel` と `withWorktree` で 3 レーンを分離する。生成設定の同時実行数は 2。各レーンは同じ Builder に測定を返し、**初回を含め最大 3 回**、戦略の `max_attempts` まで試す。`forbidden_space` は各パラメータの `below` 未満・`above` 超を禁止する。`max_fast_value` は `fast_metric`（現在は tt 電流 µA）の上限。CLI の `schemas` を使い、再試行では前の失敗 trace をホスト内だけで再利用する。`split` の指本数は片側当たり。負荷は固定。仮定・妥協・申し送りを開示し、成立不能なら `infeasible_report` を返す。
4. CLI は tt の Fast Check で電流が打切り閾値を超えたら終了する。閾値内かつ Fast 合格時だけ全条件測定する。[全候補の再生・選抜](../prism-cli/README.ja.md) 後、別の Reviewer が監査する。全滅時は `exhausted`。下記の予算イベントがなければ再計画を 1 回保存して終了し、自動再走しない。
5. PASS / WARN なら `mock_recommendation`、VETO なら `vetoed`。次点への自動切替なし。推薦時だけ `report.winner`、`report.design`、`archive.candidates` と PR 用 `review_manifest.md` が揃う。[Work PR](../../docs/work-pr.ja.md) は別操作。起動時の HEAD と候補一式から試行オブジェクトを復元し SHA を照合する。

## Mock の予算異常と ECO

Work の実行には [外部の宣言照合](../../docs/work-pr.ja.md) が必要で、現在は隔離試験に限る。探索が全滅し、終端の全条件測定で予算だけが不足した候補は `budget_candidates` に選択・候補 SHA・監査・不足額を結合する。旧 DUT に電気違反があれば `trial_advice` は参考提案だけで、譲与元は null、ECO 適用不可。旧 DUT 自体の不足と候補の数値は混ぜない。

全条件 Pass 後の収支警告、または探索打切りによる予算不足は `report.eco_event` で確認する。全体余剰表 `archive.budget` を別の Architect 呼出しに渡し、許可された譲与側 1 件または保留と理由だけを `archive.budgetProposal` に保存する。再配分量は CLI が計算し、AI には決めさせない。

- [Level 1](../prism-cli/examples/atomic/BUDGET.ja.md#level-1-の隔離デモ)：CLI が打切りと再配分後の両 Work を再検証できた場合に限り、`archive.eco`（外部リクエストの path / sha256）と `archive.ecoPreview` を返す。探索の `exhausted` は合格へ変更しない。Pi に分岐・送信権限はない。
- Level 2・3、ペア上限は `archive.escalation` に `pending_human_review` を記録して停止。Mock で `checkpoint()` を実行したり、上限を緩めたりしない。単なる見積不足から譲渡は行わない。

## 審査と証跡

[審査処理](functions/review.ts) は `MachineFacts.json` の保存ハッシュを照合してから分析し、回答を同じ `facts_sha256` に結合する。`archive` の論理名から保存先と SHA-256 を参照する。

- **HG1 / HG2**：`report.brief.card`（prompt 1 KiB、context 4 KiB 以内）→ `review_manifest.md`（機械検証・判断と却下案・リスク・独立監査・確認ガイド）→ 波形の順に確認する。`Narrative.json` と `AuditReport.json` は機械事実とは別の AI 記述。`ReviewManifest.json` は結果と保存先の一覧。
- **波形**：HG1 は `WalkingSkeleton.html` の enable 立上りと最終出力、HG2 は Work 別 HTML の ss / ff と相対余裕が小さい順の 5 件を確認する。HTML 内の trace ハッシュを `MachineFacts.json` の `l1_trace_sha256` または `evidence.<Work>.raw_sha256` と照合する。HTML ファイル自体のハッシュとは異なる。保存された `.txt` はローカルに `.html` としてコピーして閲覧できる。
- **Mock の EDV / HG2**：解放済み・Valid の全条件測定だけを抽出し、新規 Architect が `ADD` / `SUPERSEDE` / `EXPIRE` を提案する。各 Delta に測定参照、scope、TTL、ID が必要。別の Reviewer が根拠不足・過剰一般化・行動不能・重複矛盾のいずれかを認めた項目は除外する。欠票・重複投票・書換えはエラー。`EDV.json` と `KnowledgePacket.json` は草案。前世代との比較値は正式 Champion ではない。

## 権限と停止条件

[登録処理](index.ts) はロールの提供元・本文・モデル非固定を検査する。`modelAliases` の参照元は `prism.json`（互換フォールバックとして `governance/project.json`）から生成した `.pi/pi-extensible-workflows/settings.json`。モデルをロール本文に書かない。

- [Architect](roles/prism-architect.md)：戦略・判断根拠・知見案。`plan_charter` / `edv_distill`。
- [Builder](roles/prism-builder.md)：割当戦略だけを提案。ファイル変更はせず、候補生成は Runtime が担う。
- [Reviewer](roles/prism-reviewer.md)：独立監査・EDV 投票。`hg1_audit` / `hg2_audit` / `edv_verify`。HG / 探索監査は 5 軸、異なる反証 3 件以上、未確認の死角 1 件以上、アサーション候補が必要。

3 ロールと各呼出しは `tools: ['!*']`。[フック](hooks/prismGuardHooks.ts) は信頼・モデル・モード所有者を確認し、組み込み・カスタムツールを除く。ホストの別枠の結果送信だけを使い、`read` / `grep` も付与しない。このフックはツールを絞り、別途 Worker コンテナがプロセスを隔離する。Trajectory はローカル監視専用。外部共有・ポート転送はしない。

## RALPLAN v2

`prism.ralplan/v2` の `REVIEW_COMPLETE` は監査の実施完了を示します。`ralplan-check` が合格したら、REVISE・REJECT・Oracleの重大指摘を含め、全巡の記録を `HG1_REVIEW.md` で所有者に提示してください。両フラグが false の前提は全巡分を確認し、異議とまとめて本人が明示受容した場合のみ `--accept-review-dissent <review_acceptance_sha256>` を指定します。予算の増額は含みません。該当前提がなく `review_dissent_count` が正の場合、チャット承認には本人の明示的な一括受容と、対象に一致する `--accept-review-dissent <review_dissent_sha256>` が必要です。必須検査とHG2の合否条件は免除されません。v1記録を移行するには再審議してください。

Challenger が反対しても Critic が独立監査します。計画の部分修正・再監査は最大1回です。検証器側の異議のみなら Planner が回答します。同一証拠の再審議でモデル障害が起きた場合、保存済みの初回計画と中断理由を提示します。Pre-Mortem は件数任意で、提示した検証先は実在が必要です。負例の検査別一覧は判断材料です。
