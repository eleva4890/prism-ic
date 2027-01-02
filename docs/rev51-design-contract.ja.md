[English](rev51-design-contract.md) · **日本語**

# 設計契約とテープアウト審査（汎用 chip、試験導入）

**HG1 で先送りした検証には、担当と解消条件を付ける。HG2 では最終候補の証拠で一件ずつ確認する。** 関連する検査に合格しても、別の懸念まで解消したことにはならない。

新規の正式な HG1 凍結には `governance/plan.json` の `design_contract` が必要。初期設定、Interview、診断は準備中でも実施できる。既存の凍結済み案件は当時の固定 Engine で扱う。既存のチップに追記して移行させない。現段階では正式な凍結と Work の解放は Epoch 1 に限る。後発検証器の無署名採用はできない。

## HG1 で決めること

**HG1 前に再現性を確かめる。** 小さな正常対照を同じ入力で 2 回実行し、原本の SHA を比較する。時刻・乱数・並列出力順の違いに注意する。HG1 時点に最終 GDS や製品の PEX 測定を求めるものではない。

HG2 で最終 GDS と抽出ネットリストはバイト単位の一致が必要。固定した抽出モデルを再解析できても、同じ GDS から再抽出できたとは限らない。通常の測定原本も各実行の記録と SHA を照合し、実行間の一致を求める。Core が照合するのは同一性と検証器が出力した値で、任意の波形から指標を再計算する機能はない。指標の正しさは既知入力と独立監査で確認する。

決定論的な数値ベクトルと原本の内容を直接照合する場合、HG1 で `condition-values/v1` を指定する。各回の正規化 JSON と全条件の値が一致することを確認した上で、実行間の差にだけ `measurement_tolerances` を適用する。指定なしは差ゼロで、合否の逆転は許さない。原本の後処理や別ファイルへの差し替えで一致させない。

設計契約凍結審査（Design Contract Freeze Review）で設計責任者は、要求、動作範囲、インターフェース、仮定と理想化、検証方法、残す義務、予算、撤退条件を確認する。承認すると、この条件で設計探索を始められる。製造提出には HG2 の承認が要る。

1. Interview で必須要求と目標を分ける。数式で導ける性質は必要に応じて Lean 4 で証明し、仮定と適用範囲を残す。PDK のモデル解釈は別途確認する。
2. Walking Skeleton は、主要機能と信号の意味、端子間のつながりを確かめられる最小の実行可能な統合モデルとする。標準は SystemVerilog。純アナログでは適した振る舞いモデルを選ぶ。置換前後で要求 ID、刺激、測定時刻、単位、判定基準を揃え、各段階の結果と未確認事項を別々に残す。
3. 最も不確かな物理仮定を部分回路や手計算で検討する。動作範囲の端で余裕がなくなる条件と、設計を見直す条件を具体化する。
4. PDK・EDA の動作、既知入力に対する指標計算、検証器が良品と不良品を区別できることを別々に確認する。機能モデルの合格だけでは G1 を通過できない。物理予算、試行上限、証拠、権限、独立監査、G1 を経由する DAG の制約も適用する。DAG の到達性に関する証明は個々の回路の正しさを保証しない。
5. HG1 資料で未確認事項、想定する不良、測定を省く条件、独立検証が必要な指標、Work ごとの試行上限と撤退条件を確認する。AI の提案を採用する場合は、計画に明記してから再測定・再審議する。

`prism hg1-precheck` は準備状況を調べる診断です。`required_checks` に登録した DRC・LVS・PEX などは、HG1 前に対照例を使って検証器の識別能力を確認します。実装中は候補を検査し、HG2 では最終候補を凍結条件で測定します。HG1 前に製品の最終 GDS や PEX 後の性能を実証する必要はありません。

### 条件と合否基準

[動作する合成例](../packages/prism-cli/tests/test_rev51_contract.py) の `make_plan` と `test_g1_real_control_path_and_submission` を参照。整数は指定した単位・倍率に揃える。契約には次を記録する。

| 項目 | 記録する内容 |
|---|---|
| `schema` | `prism.design-contract/v1` |
| `requirements` | 要求 ID ごとの検証契約。Interview の必須 ID をすべて含める |
| `qualification` | 検証方法ごとの校正用入力、独立した期待値、検出すべき不良 |
| `qualification_cmd` | 凍結する L1 の実行ファイル。省略時は `verify/run_l1.py` |
| `obligations` | 承認対象にする後工程の検証義務 |
| `model_interpretations` | モデルの解釈、比較方法、適用範囲、対応する検証義務 |
| `inspection` | `node` が出力する `schematic` と `gds` のファイル名。階層セルやシンボルは同じフォルダーに置き、`dependencies` に各ファイル名を列挙する |

各検証先に `mode`（`deterministic` または `mc`）を指定し、`mc` 設定は後者だけに付ける。一つの要求を複数の検査で確かめるときは、項目ごとに別のキーを使い、`requirement_id` で同じ要求を指す。`qualification_id` は同じノード・コマンド・計算方法の認定を共有するときに使う。Interview で指定した Corner は `corner_axis` に対応する軸で実測する。除外理由だけでは代用できない。

各要求に `node, check, metric, owner, stimulus, window, calculation, rounding, invalid_policy, evidence` を指定する。検査は対象ノードの必須検査に含める。`direction, unit, scale, limit_scaled` と範囲・列挙の値は Interview に合わせる。`idealizations` は許す理想化のリストで、許さなければ空にする。

以下は一つの要求の条件部分だけを抜き出した例。電圧と温度の上限が重なる点を含む。

```json
{
  "domain": {"mV": [1080, 1320], "temperature": {"min": -40, "max": 85, "unit": "°C"}},
  "conditions": {
    "cold_low":  {"mV": 1080, "temperature": -40},
    "hot_low":   {"mV": 1080, "temperature": 85},
    "cold_high": {"mV": 1320, "temperature": -40},
    "hot_high":  {"mV": 1320, "temperature": 85}
  }
}
```

離散軸は各水準、連続軸は両端を境界とする。`conditions` は空にできない。直接測らない境界の組合せは `exclusions` に `point, reason, justification` を書く。対象外、解析的上界、単調性、別条件による包含の順に `inapplicable, analytic_bound, monotonicity, covered_by` を使う。包含の場合は `by` に実際の測定条件 ID が必要。軸自体の漏れ、内部での極値、除外理由の妥当性は設計者と監査役が確認する。

#### 設計契約 v2（`prism.design-contract/v2`）

v2 契約では、義務の紐付け・観測窓・対照入力の因果範囲を厳密に検査します。

- **義務の紐付け**: `obligations` の各要素には、同一 `node` / `check` の要求を指す `requirement_id`、または非数値の `non_numeric_kind`（`structural_drc`、`structural_lvs`、`connectivity`、`protocol_assertion`、`artifact_presence`）と `non_numeric_reason` の組のいずれか一方のみを必須とします。併用や未知キーは拒否され、非数値義務は数値要求と測定原本を共有できません。
- **観測窓**: v2 の全要求に `observation_window` が必須です。
  - `{"window_kind": "interval", "start_scaled": <int>, "end_scaled": <int>, "scale": <int> > 0, "unit": "<単位>"}`
  - `{"window_kind": "instant", "at_scaled": <int>, "scale": <int> > 0, "unit": "<単位>"}`
  - `{"window_kind": "static", "reason": "<4〜240 文字の印字可能理由>"}`
  実行時の `prism_review.json` 各行（一次・`independent` の双方）は一致する `observed_window` を返す必要があります（スケール差は整数クロス乗算で厳密照合）。測定本体が `observed_windows` を持つ場合（同一 `(node, check)` を複数要求で共有するときは要求 ID キーが必須）、契約および `prism_review.json` と一致しなければなりません。
- **対照入力の範囲限定**: v2 の `verify/fixtures/<node>/[checks/<check>/]expected-fail.json` では、空でない `expected_fail_checks`（厳密な反転一致。`allow_additional_failures: true` は禁止）と、変更した全 JSON 葉キーを限定する `fault_files` / `fault_keys`（キー名中の `\`・`.`・`[`・`]` は `\` でエスケープ）が必須です。良・不良双方の測定が正しい `observed_windows` を返す必要があり、どの対照でも検査されなかった観測窓付き要求は `unverified_window_requirements` に報告されます。
- **HG1 前の審査項目**: Challenger / Critic の `hg2_closure_items[].requirement_id` は、`governance/plan.json` に `design_contract` がある場合のみスキーマおよび記録で許可されます。

統計検証は現段階では固定シード群の違反数判定を扱う。`mc` に `model, variation, outliers, first_seed, samples, max_violations` と `statistic="violations", invalid="reject"` を記録する。各条件で先頭シードから連続する全標本を照合する。未収束、欠落、重複、差替えを認めない。違反がゼロでも製品の不良率は確定しない。ほかの統計量や信頼区間の自動判定は対象外。

### 仮定、校正、変更管理

- 数値仮定は `governance/assumptions.yaml` に登録し、要求の `assumption_ids` から参照する。従来の値、上下限、依存 Work、確認ノード、指標、根拠に加え、単位、`conditions, margin, retreat` を記載する。実測で逸脱した場合は依存 Work を再検証する。
- 寄生容量の二重計上など解釈に依存する項目は `model_interpretations` に `model, interpretation, comparison, scope, obligation_id` を記載する。版の一致だけで解決しない。
- `probes` に `functional, environment, feasibility` を分けて登録する。`qualification` は検査方法ごとに `kind, source, cases` を持つ。各 `case` とプローブには `input`（凍結する入力パス）、`sha256`、独立に決めた期待値の辞書 `expected` を指定する。
- `digital, integration` では `good, bad` を用意する。`numeric` はさらに `boundary, missing`、`waveform` は `boundary, missing, reference`、`pdk` は `pdk` が必要。検査担当は不良の選び方も監査に示す。
- Runtime は `PRISM_STAGE=QUALIFICATION` で各検証器に `PRISM_CONTROL_INPUT` のファイルを渡す。例は `{"valid":true,"observations":{"value":1000}}`。入力に対する実際の計算結果を返す。申告だけの校正や、この処理による通常の対照試験の省略は認めない。
- 検証器のバグ修正には従来の署名済み Oracle Amendment を使う。変更した実行ファイルと計画は一組で照合する。修正後の DAG は候補を測る前に校正を再実行する。合格済みの結果は修正世代、入力、検証器を照合して再利用する。正式な HG2 には新しい測定が要る。判定基準や理想化の変更は HG1 で再審査する。
- CPU時間は工程とWorkごとの参考値。実測値と経過時間を分け、計測できない場合は未計測と表示する。Workの試行回数、変更回数、タイムアウト、隔離、プロセス回収は引き続き確認する。

### 凍結前の配布と試行台帳の設定

Linux または WSL で `gh`、OpenSSH、ユーザー名前空間を使える `bwrap` を準備する。実行環境と PATH は管理側で用意し、検証器から承認鍵や台帳を読めないようにする。

1. 管理者が `prism oracle-amend prepare --root CHIP --folder PRIVATE` で公開鍵の識別子を確認する。秘密鍵を共有しない。チップ外の `PRISM_AMENDMENTS_FOLDER` には署名済み台帳と公開鍵を読み取れる場所を指定する。
2. `design_contract.distribution` に GitHub の数値 `repository_id`、上の `signer_sha256`、`ledger_path_sha256` を指定する。最後は `PRISM_EPOCH_LEDGER` に指定したチップ外の台帳の絶対パスを解決し、`os.fsencode` で得たバイト列に対して計算した SHA-256。改行は付けない。
3. 同一ユーザーでは既定の認証付き台帳を使う。別ユーザーが書く場合は専用の共有ディレクトリ（2770）を用意し、各自の専用 Ed25519 鍵 `~/.prism/epoch-accounting`（0600）の公開鍵を登録する。`accounting_signers` は各 `.pub` の先頭 2 フィールドを半角空白 1 つで結んだ文字列の SHA-256 一覧。配布用鍵とは分ける。各自の `~/.prism/epoch-floors` と、台帳ディレクトリの隣に置く `<ディレクトリ名>.prism-checkpoints`（同じグループ、2770）を別に保全する。共有の確認用記録は初期化時に作成できるようにするか、先に管理者がディレクトリを用意する。台帳と確認用記録を一緒に過去の版へ戻さない。初期化は初版配布時だけ。欠落や中断をゼロに戻さない。
4. 認証付き台帳は Work の試行回数を記録し、履歴の巻き戻しを検出する。CPU 時間は参考値で、探索停止率や HG2 の予約枠は設けない。未計測だけを理由に実行や承認を止めない。

共有台帳を使う場合は初版配布前に、管理者が Linux 上で `/var/lib/prism/epoch-usage/<repository_id>-<凍結コミット40桁>.jsonl` を空の通常ファイルとして用意する。親ディレクトリは root 所有でグループ・その他から書込み不可とする。ファイルは root 所有、試行記録専用グループ、0660 とし、ファイルシステムの追記専用属性（`chattr +a`）を付ける。WSL ではこの属性を利用できる Linux 側の領域で確認する。既存ファイルの再作成や切り詰めをしない。試行回数を確認できないときは、原記録と署名を保全し、確認が取れるまで正式実行を再開しない。

未凍結案件で旧予算を使っている場合は原本を保存したうえで、未凍結のコピーから旧 compute_budget と金額・トークン設定を削除し、試行回数と撤退条件をプロジェクト責任者と再確認する。探索の相対重みは `failure_weight`、`target_gap_weight`、`stale_reverify_weight`、`min_net_evi` を使う。サービス利用や外部送信の許可は別途確認する。

検証器が欠測を検出する対照例は `expected_valid: false` とし、拒否理由に対応する観測値を指定する。正常例は正式測定と同じ形式で証拠を出力する。集計形式 `condition-values/v1` に独立検証を指定するときは、計算済みの結果と分けて一次入力のファイル名を `independent_input` に設定する。

### 有効な検証器の同期

管理者は同じ案件の `prism/verification/epoch-1` に更新権限を限定し、強制更新・削除を禁止する。初回公開や変更承認の前に Work PR のマージを停止する。保護設定の有無だけでは権限の範囲や旧 PR の成功の無効化を保証できない。

- HG1 の有効化後、管理者が `prism oracle-amend stage --root CHIP --folder PRIVATE --frozen-commit SHA --hg1-manifest MANIFEST --release-out NEW` を実行する。`NEW` はチップ外の新しいディレクトリ。初回は出力の公開用ファイルだけで親のないコミットを作る。私用フォルダー、鍵、私用の試行記録、測定原本は入れない。
- 修正は従来の `oracle-amend approve` を使う。計画の実行先も変更する場合は `--new-plan` を指定する。再度 `stage` に `--previous-release TIP --amended-oracle-revision REVISION` を加え、直前の公開コミットだけを親にする。`qualified=false` は失敗記録（終了値 1）。失敗世代を配布して測定を止めたまま次の署名済み修正へ進む。失敗記録と変更履歴を消さない。
- 配布後、管理側で確定コミットを取得し、ローカルでも同じ Git オブジェクトを取得する。最新版を確認できないときは正式測定に使えない。台帳や版の明示引数で上書きできない。
- 管理者が `python3 tools/recheck_work_prs.py REPOSITORY_ID TIP --rerun` で旧世代の検査を再依頼する。`TIP` は完全なコミット SHA。`--rerun` なしで再確認し、対象 PR がすべて現行世代で成功した後にマージを再開する。対象を確認できない PR はベースを更新して再検査する。

未配布の修正は、資源を確認して同じ署名済み変更を再度ステージできる。取り消すときは配布を止め、管理者が `oracle-amend list --json` の対象レコードの `record_sha256` を照合する。既存の `oracle-amend approve --amendment FILE` に `schema` が `prism.cancel-pending-amendment/v1` で、`frozen_commit`、`cancelled_sha256`、`reason` を含む JSON を渡す。公開済み世代直後の未配布の 1 件だけを対象にする。署名付きの取消履歴を追記し、修正回数は戻さない。古いステージ済みファイルは配布しない。

## HG2 で確認すること

### 検証器の出力例

`design_contract.inspection` の対象ノードで回路図、依存セル、閲覧GDSを登録します。チップ全体の正式成果物には、例えば `final_gds.gds` と `extracted_netlist.spice` を使用し、実際のファイル名と原本SHA-256を `artifacts` に記録します。閲覧GDSは正式GDSと同一である必要があります。正式ファイルが特定できない場合、形式が読み込めない場合、SHA不一致を分けて確認します。拡張子だけで提出対象を選びません。

次は、凍結済み義務と実測結果から検証器が作る出力の抜粋です。`document` は下記の識別情報を含む `prism_review.json` の内容、`checks` は同じ測定の判定です。`digest` はCoreと同じ正準形式を使います。チップの隔離環境で本体コードのインポートは不要です。

```python
item = dict(obligation, obligation_id="contract:" + obligation["id"])
key = digest(item)
source = item["evidence"]
result = evaluate_criterion(item, measured)
checks["closure:" + key] = result
document["closures"].append(dict(
    obligation_id=item["obligation_id"], obligation_sha256=key,
    check=item["check"], result=result, evidence=source, sha256=artifacts[source],
    plan_sha256=document["plan_sha256"], oracle_tree_sha256=document["oracle_tree_sha256"],
))
document["requirements"][rid][cid] = dict(
    point=rule["conditions"][cid], valid=valid, value=scaled_integer,
    contract_sha256=digest(rule), idealizations=used, file=rule["evidence"],
    sha256=artifacts[rule["evidence"]],
)
```

[実行できる合成例](../packages/prism-cli/tests/test_rev51_contract.py) の `test_measured_archive_and_readonly_review_with_no_release` は原本の保存、条件別測定、3件の独立した解消判定までを検査します。資料はLayer 0で照合した記録を表示します。署名前の原本再照合は別途実施します。

テープアウト審査（Tapeout Readiness Review）で承認者が最終候補、証拠、独立監査、残るリスクを確認する。以下は既存の DRC、LVS、PEX、物理予算、例外受容、署名、提出直前の照合と併せて確認する。

### 最終候補の証拠

検証器は `PRISM_ARTIFACTS_DIR` に測定原本と `prism_review.json` を出力し、測定結果の `artifacts` に各ファイルのバイト列の SHA-256 を含める。オブジェクトのダイジェストには [Core の正規化](../packages/prism-cli/prism_core/canonical.py) を用いる。

- `prism.review-measurements/v1` の `node, frozen_commit, candidate_commit, plan_sha256, oracle_tree_sha256` を対象に合わせる。コミットと実行版の識別には `PRISM_FROZEN_COMMIT, PRISM_CANDIDATE_COMMIT, PRISM_EFFECTIVE_PLAN_SHA256, PRISM_ORACLE_TREE_SHA256` を使う。
- `requirements[要求ID][条件ID]` に `point, valid, contract_sha256, idealizations, file, sha256` と `value` または `samples` を記録する。`contract_sha256` は当該要求の定義全体のダイジェスト。標本は `seed, valid, value` を保持する。使用した理想化は必ず記録する。申告にない理想化の有無は検証コードの監査で調べる。
- `independent_method` を指定した要求では、最小余裕の条件の `independent` に別の方法名 `method`、同じ条件・要求、使用した理想化、結果、有効性、証拠ファイルとハッシュを記録する。`independent_cmd` は別の計算実装を指定し、`input_sha256` で同じ測定原本を参照できる。物理量の許容差には `measurement_tolerances` の `ノード.指標` を使う。差が小さくても合否が逆転すれば不一致。別名の手法が本当に独立しているかは人間と Reviewer が確認する。
- 各義務には `id, source, summary, owner, evidence, criterion, node, check, scope` が必要。HG1 の `hg2_closure_items` に保存した一件全体のダイジェストを使う。`closures` の各行で `obligation_id`（`contract:元ID`）、`obligation_sha256, check, plan_sha256, oracle_tree_sha256, evidence, sha256, result` を照合する。原本と親検査の合格に加えて、検証器が当該条件を評価した `checks["closure:" + ダイジェスト]` の合格が要る。共通の測定原本を使う場合も、この対応は一件ずつ記録する。

条件別の数値を許容差付きで比較する場合は、決定論的な要求に `evidence_format="condition-values/v1"` と `*.values.json` の原本名を指定する。原本は `schema="prism.condition-values/v1"`、`contract_sha256`、条件 ID から整数値への辞書 `values` を含む正規化 JSON とする。各実行で原本と記録の SHA を照合する。形式が未指定の原本は実行間でも完全一致が必要。

### 閲覧と独立監査

形式の読込み確認は自己完結した Xschem の `.sch` と同一ディレクトリの `.sym` 等、最終 GDS が対象。閲覧用変換には元データとの対応確認が必要。

1. 通常の `hg2-layer0` で照合済みの `--artifacts-dir` と、チップ外の新しい `--inspection-out` を指定する。閲覧用コピーと `identity.json` で候補、回路、最終 GDS を確認する。Undine を標準とし、形式に合う Xschem や KLayout も使える。主要階層や重要な接続が読めるか、変換時に省いた部分がないかは実際に開いて確認する。ファイル一致だけでは閲覧性を保証できない。
2. 再実行は同じ入力と検証器、再抽出は同じ GDS からの抽出やり直し、独立検証は別の方法で同じ量を確認する作業。別環境での同一コードの実行は再実行に当たる。
3. キャッシュを使わず測った DAG と凍結済み HG1 を基に、`hg2-layer0` の `--audit-request-out` と `--audit-engine-sha` で専用ファイルを作る。修正済み検証器は署名済み配布記録と照合する。`--audit-source` は提示を許可した `verify/` または `governance/` ファイル単位で繰り返す。256 KiB に収まらない場合は関数・行範囲抜粋（`verify/run_work.py#func_name` や `verify/run_work.py:L10-L80`。元ファイル全体の SHA-256 束縛付き）を使う。入らない指定や不正 UTF-8 は非ゼロ終了する。省略したファイルは `omitted_sources` で確認する。出力だけで外部送信は始まらない。
4. 契約、仮定、検査結果、ソース、未提示範囲を点検し、送信の許可範囲を確認する。Controller は `~/prism-chips/<同名>` で `HOME="$(mktemp -d /var/tmp/prism-pi.XXXXXXXX)"` とし、まず `prism launch --mode chip --engine-root "$ENGINE_ROOT" --engine-sha "$ENGINE_SHA" --ci-sha "$CI_SHA" --work-review "$REQUEST" --dry-run -- --tools workflow` で前提を確認してから `--tools workflow` 付きで Pi を起動する。`tapeout-gate` は `foreground=true`、`budget={"agentLaunches":{"hard":3}}`、`args={"work_review_sha256":"<sha256>"}` で実行する（判定・確認項目真偽・指摘コア不変の範囲で最大 2 回まで構造修復可能。`dry_run:true` は推論 0 回で確認のみ）。Reviewer にツールを渡さない。初回で全 Work が合格しても省略しない。
5. 共有前に `handoff.py --pi-run <run> --work-review --dry-run` で取込前提を確認し、`--audit` に Controller の元の実行ディレクトリを渡す。正式な処理では依頼内容を再構成し、実行記録、全修復試行の判定不変性、モデル、候補、監査票を照合する。監査票の単独ファイルだけではこの契約の正式承認に使えない。

### 設計が行き詰まった場合

同一 Epoch での修正は既存の試行枠に従う。署名済み HG2 の結果が `NextEpoch` の場合、同じ候補に対する照合後に `next_epoch_reference` から前回の失敗と検討事項を参照できる。旧署名、合格、例外受容を移さない。Epoch 2 の再凍結と予告した後発検証器の保護 CI による採用は未対応で、現行の凍結保護を維持する。

## ローカルでの確認

[合成試験](../packages/prism-cli/tests/test_rev51_contract.py) は使い捨ての Git リポジトリで検査する。`packages/prism-cli` で `python3 -m unittest tests.test_rev51_contract` を実行する。[結合共振器の例](../tools/rev51_coupled_rf.py) はリポジトリ直下で `python3 tools/rev51_coupled_rf.py` を実行する。後者は ngspice を使う。寄生量とモデル解釈の違いに対する感度を比較する合成例で、製品の測定結果には使わない。
