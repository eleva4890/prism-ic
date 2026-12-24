[English](undine-hg1.md) · **日本語**

# Undine の独立再測定と Personal HG1 裁定

[固定入力](../packages/prism-cli/adapters/undine/README.ja.md)の Epoch 1 を審査する。正式な [Personal 裁定](personal.ja.md) と Work 解放は Stage 0 の DAC が対象。センサーの L1 評価、[Mock の機械検証](phase0-ci.ja.md)と区別する。

[専用 VM の資格試験](runner-qualification.ja.md)は別の非公開 repo で済ませる。実際の PR で独立測定と照合が完了するまで、本人の判断には進まない。

## 準備と信頼境界

- [Bootstrap](../BOOTSTRAP.ja.md) の同一リリースの engine・Reusable Workflow・生成済み caller を使う。既存チップを再初期化しない。固定版を更新する場合は履歴を保持し、管理ファイルをレビューした新しい base で再測定・再審査する。
- GitHub.com、個人所有、private、非 fork、default branch `main`、`REPO` は `eleva4890/prism-stage0-dac4`（センサーの検証は `eleva4890/prism-stage1-temperature`）。正しい `origin`、外部から確認した数値 `REPO_ID` を使う。Actions の非公開共有と、engine の Contents 読取専用の `PRISM_ENGINE_TOKEN` を管理者が設定。検証端末には GitHub CLI `gh` の Actions / Pull requests / Contents 読取認証が必要。秘密を引数・チップ・Pi 出力に入れない。
- [Worker と Gatekeeper](worker-isolation.ja.md) は別 UID。OS・時計・Git・gh・依存を管理し、秘密鍵・PIN・署名エージェントを Pi、CI に渡さない。[専用 VM の供給条件](runner-qualification.ja.md#stage-0-の供給)を事前確認する。

以下は Bash。各端末で `ENGINE`（固定 checkout）、`PRISM_CLI`（対応する絶対パス）、`PRISM_ENGINE_SHA` と `PRISM_CI_SHA` を信頼元から設定する。チップは両 UID の `~/prism-chips/<同じ名前>` に別々に用意する。以下の変数は各自が確認した作業場所を示す。Pi 用の HOME を変える前に絶対パスを確定する。

| 変数 | Git の状態 |
|---|---|
| `CHIP` | 審査する main の `BASE_SHA`。審査・取込とも同じ base |
| `MERGE_ROOT` | PR の最新テストマージ `MERGE_SHA`。照合と前景回答で使用 |
| `MERGED_MAIN_ROOT` | 本人が手動取込した直後の main。有効化と状態確認で使用 |

各段階で clean な checkout と対象 SHA を再確認する。別シェルでは下記の配列 `pins` と必要に応じて `review` を再定義する。

## 1. 検証依頼

Controller が [専用シェル](worker-isolation.ja.md#原本の受け渡し)で [Pi](../packages/pi-extension/README.ja.md) を起動し、`workflows/phase0-skeleton.js` を前景実行する。`args={"epoch":1}`、`budget={"agentLaunches":{"hard":2}}`、トークン予算は指定しない。`pending_external_ci` になった **同じ run** の出力を次のとおり保全する。

| 変数 | 取得元 |
|---|---|
| `PI_RUN` | 元の `sessions/<session>/runs/<run>` の絶対パス |
| `SUBMISSION`、`SUBMISSION_SHA256` | `archive["HG1Submission.json"]` の `path`、`sha256` |
| `MEASUREMENT`、`MEASUREMENT_SHA256` | `report.measurement` の `path`、`manifest_sha256` |
| `PI_MANIFEST_SHA256` | `archive["ReviewManifest.json"].sha256`。上の測定 manifest と区別する |

Controller は[審査原本を共有](worker-isolation.ja.md#原本の受け渡し)する。以降の CLI 操作は Gatekeeper 側で行う。原本のパスを変更したり、入力から期待ハッシュを再計算して置き換えたりしない。

```bash
pins=(--mode undine --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json)
review=(--submission "$SUBMISSION" --sha256 "$SUBMISSION_SHA256" --evidence "$MEASUREMENT" --manifest-sha256 "$MEASUREMENT_SHA256")
request=(hg1-request --root "$CHIP" --base "$BASE_SHA" --epoch 1 "${pins[@]}" "${review[@]}")
"$PRISM_CLI" "${request[@]}"
```

内容確認後にだけ `"$PRISM_CLI" "${request[@]}" --branch`。ローカル `prism/hg1-1-<base>` を新規作成する。新規 `governance/hg1-001.json` に契約・環境・事実・元 raw・測定 manifest・提出物・比較用投影の digest を結合。審査本文・raw や裁定はコミットしない。[供給前の preflight](runner-qualification.ja.md#stage-0-の供給)と人間による送信範囲の確認後、許可された場合に限り同一 repo の PR を作る。

## 2. 独立実行と照合

管理者は [Stage 0 の供給](runner-qualification.ja.md#stage-0-の供給)に従い、PR 番号 `PR`、送信した `HEAD_SHA`、最新の `MERGE_SHA`、対象 run を照合して専用 VM を供給する。

`pull_request` の base / head / テストマージ SHA はイベントから取得する。`gate-ci --mode undine` は `--engine-sha` 必須。既存 base の子 1 件・順序付き両親・同一 tree・管理ファイル・契約・空履歴・追加 1 件を確認して固定の実測ジョブを新規実行する。チップ内のプログラムは実行しない。`--output` は新規の外部絶対パス、`--actions-receipt` には必須。公称 L1 の同じ Core 判定を使い、job ID・commit・これらに由来するハッシュはジョブ内で検査し、ジョブ間では全物理値と ngspice raw の `Plotname:` 以降の全バイトを比較する。可変の Title / Date / Command も個々の raw SHA には含む。許容差や別レシピへの切替はない。

[照合処理](../packages/prism-cli/prism_runtime/observe.py) は `MERGE_ROOT`（最新の `refs/pull/<PR>/merge` 専用 checkout）でさらに再測定し、元の証跡と照合。Actions の最新 run / attempt、固定 caller・Reusable Workflow、PR 関連、runner と両ジョブを読み直す。`PRISM receipt <subject>.<execution>` の後半は runner 自身の測定 manifest digest、前半はこれを含む対象全体の digest。生データのアップロードはしない。実行主体の保証は GitHub と管理された VM に依存する。API 欠落、古い成功、部分再実行、偽のジョブ名では停止する。

```bash
"$PRISM_CLI" ci-verify "${pins[@]}" "${review[@]}" --root "$MERGE_ROOT" \
  --repo "$REPO" --repo-id "$REPO_ID" --pr "$PR" --base "$BASE_SHA" --head "$HEAD_SHA" --merge "$MERGE_SHA"
```

`matched` は照合した時点の一致のみ。`ci-verify` 自体は人間の判断を求めず、何も解放しない。

## 3. 初回登録と審査取込

Gatekeeper の `CHIP` を元審査の **base** に揃える。初回だけ [Strict の YubiKey](yubikey-hg1.ja.md#固定後に行う本人操作)または [trustful の端末鍵](trustful-hg1.ja.md#準備と登録)を本人が登録する。最初に保存した Pi 原本と測定を指定する。既存登録を上書きしない。

```bash
"$PRISM_CLI" hg1-intake "${pins[@]}" --root "$CHIP" --repo-id "$REPO_ID" --pr "$PR" \
  --base "$BASE_SHA" --head "$HEAD_SHA" --merge "$MERGE_SHA" --pi-run "$PI_RUN" \
  --pi-manifest-sha256 "$PI_MANIFEST_SHA256" --evidence "$MEASUREMENT"
```

`review_imported` は完了 journal・2 ロール・7 保存物・元測定・再導出した資料の整合性のみ。本人がモデル、試行数、実行元を確認する。原本が失われた場合は停止。同一テストマージの取込記録を上書きしない。

## 4. 人間確認と署名

1. 両 UID の対象を最新の **テストマージ** に揃える。Gatekeeper が[一回限りのカード待受](worker-isolation.ja.md#hg1-前景確認)を開始する。Controller は起動例の `CHIP` を自分の `MERGE_ROOT` に設定する。指定の環境変数を export した専用シェルで Pi を起動する。
2. 対話 Pi で同じ Workflow を **別の前景 run** として `{"epoch":1,"checkpoint":true}` で開始する。最新 CI、元審査、独立再測定が一致し、阻害がない場合のみ本人に質問する。資料、波形、警告と許可範囲を確認する。回答後の `HG1Intent.json` は未署名。
3. 完了した前景 run を `CHECKPOINT_RUN` として[原本を共有](worker-isolation.ja.md#原本の受け渡し)し、登録時のモードに応じて [Strict の Windows 署名画面](yubikey-hg1.ja.md#固定後に行う本人操作)か [trustful の対話端末](trustful-hg1.ja.md#回答の確定と取消)にそのディレクトリを指定する。本人が対象と回答を確認して署名する。[期限と効力](personal.ja.md#判定と状態)を確認する。

### マージ後の PR と CI の照合

承認前は GitHub の run 詳細に対象 PR が1件だけ存在し、番号と両 SHA が一致することを必須とする。マージ後も署名済み CI 対象と再計算した対象が完全に一致する必要がある。最終 main の親と tree、手動取込時刻、固定 Workflow、最新 run と attempt、両ジョブ、受領記録、原本、独立再測定を確認する。

マージ済み HG1 に限り、run 詳細と一覧の `pull_requests` がともに空配列なら、[コミットに関連する PR](https://docs.github.com/en/rest/commits/commits#list-pull-requests-associated-with-a-commit) を申請 head と最終マージの両方から取得する。各結果が同じマージ済み PR 1件であること、PR の ID・番号・時刻・マージ先、両 repo・ブランチ・SHA、run のブランチ、両ジョブの承認前の完了を照合する。二度の読取りで関連が変わった場合、リンクが欠落、矛盾、複数の場合は停止する。API エラーや空配列以外の異常をこの経路で補わない。CI が実行された対象は一貫して署名済みのテストマージである。

`rejected` は再計画で停止。`approved_pending_merge` の場合だけ人間が最新 PR・CI を確認し **Create a merge commit** で手動取込。自動・Squash・Rebase は禁止。取込直後の clean な main で次を実行する。

```bash
decision=(hg1-decision "${pins[@]}" --repo-id "$REPO_ID")
"$PRISM_CLI" "${decision[@]}" --root "$MERGED_MAIN_ROOT" --activate
"$PRISM_CLI" "${decision[@]}" --root "$MERGED_MAIN_ROOT" --status
```

`frozen` を確認できた場合だけ [DAC Work](undine-work.ja.md) へ進む。製造判断は対象外。

### 署名済みの固定版と別に照合器を配備する場合

マージ後の PR 関連だけが空配列となり、署名済み Engine では再照合できない場合の **Strict・Stage 0 DAC4 限定** の手順。別の検証コードを信頼するため、適用対象と配布物の指紋を本人が確認してから使う。旧 Engine、固定 CI、Pi 原本、登録、署名、裁定記録を維持する。チップ側や Worker から設定を渡さない。

1. 管理者がチップ外で、検証した照合器の Git コミットと対象を固定する。[ビルダー](../tools/hg1_postmerge/build.py) は指定したコミットの [入口](../tools/hg1_postmerge/entry.py)、[承認処理](../packages/prism-cli/prism_runtime/approval.py)、[GitHub 照合](../packages/prism-cli/prism_runtime/observe.py) を専用モジュール名で格納する。Core、台帳、WebAuthn、測定、GitHub 通信、配布照合は署名時のインストールを使用する。
2. 管理者が確認する JSON の最上位は `user`、`home`、`root`（チップ）、`engine`、`venv`、`undine`、`pdk` と `target`。パスは絶対パス。対象は `repo`、`repo_id`、`pr`、`run_id`、`attempt`、`sequence`、`engine_sha`、`ci_sha`、`merged_sha`、`subject_sha256`、`decision_sha256` を固定する。最後の2つは検証済みの署名対象と台帳の該当行全体の canonical SHA-256。マージ SHA は手動取込後の main。テストマージは署名済み対象に含まれる。
3. 管理者が照合済みの checkout から次のビルドを行い、独立に受け取った Git SHA、対象、起動ファイルとアーカイブの SHA-256 を照合する。作成物をチップ、Worker、通常の Gatekeeper プロセスから置換できない専用ディレクトリに保護して配備する。例として管理者所有、Gatekeeper の専用グループだけが読取可能で、ディレクトリと `run` は 0550、`verifier.pyz` は 0440 とする。配備までの管理、起動ファイル、専用ユーザーと測定環境も信頼範囲に含む。

```bash
python3 -IB "$SOURCE/tools/hg1_postmerge/build.py" --repo "$SOURCE" \
  --revision "$VERIFIER_SHA" --scope "$SCOPE" --out "$STAGING"
```

4. Gatekeeper で保護先の絶対パスから `run --check` を実行する。承認、原本、最終 main と署名済みテストマージの両親と tree、独立再測定、最新 CI、配布物を照合する。`verified_pending_activation` は事前確認のみ。台帳と Work は変わらない。対象の違い、失効、確認中の変更や不明点があれば停止する。
5. 本人の適用許可を得た対象だけ `run --activate` で全検査をやり直し、既存の権限判定と排他制御で一度だけ Freeze を記録する。`run --status` の `frozen` と元の CLI の `undine-work --status` で同一の `freeze_sha256` と作業範囲を確認する。失敗時に再署名や記録の上書きをしない。旧版の `hg1-decision --status` は PR 関連が空の間は停止する。照合器の SHA と実行結果はチップ外に保存する。既存の Freeze 形式には照合器の SHA は含まれない。

## 5. 取消と保全

[Strict の取消](yubikey-hg1.ja.md#裁定と取消)または [trustful の取消](trustful-hg1.ja.md#回答の確定と取消)と、[台帳の確認](yubikey-hg1.ja.md#台帳の確認)を参照する。鍵や原本の紛失、記録の不一致では停止して履歴を保全する。
