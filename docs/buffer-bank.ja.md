[English](buffer-bank.md) · **日本語**

# M4〜M6 の参照回路による受入

[ロードマップ](roadmap.ja.md#m4)の探索、物理再検証、予算移譲を、製造用のチップに接続せずに確認する。参照回路の `Valid` はこの試験中の依存関係に限る。HG1 の Freeze、正式な Work 受領証、CanTapeout、提出権限は発行しない。

## 測定対象

[固定した試験条件](../packages/prism-cli/prism_core/buffer_bank.py)を使う。3 本の独立した SKY130A バッファを別の Work とし、`W_clock` は 80 fF、`W_reset` は 40 fF、`W_enable` は 20 fF を駆動する。各 Work の DUT は段数、終段幅、配線延長で識別する。DAC の分割や別名への置き換えは行わない。

- [測定アダプタ](../packages/prism-cli/adapters/undine/buffer.py)が回路ネットリストと Magic の GDS を独立に生成し、同一 GDS から全 DRC、Netgen LVS、端子・素子寸法、アンテナ、セル面積、LI1 面積率、寄生容量を取得する。どれか一つを取得できなければ実行を停止する。
- 抽出デッキの比較では、平坦な回路の素子番号・記載順と容量の両端の順だけを正規化する。値、接続、重複数、MOS の端子順は保存する。抵抗を含む DAC の抽出規則には適用しない。
- 回路図と抽出後の双方で TT/SS/FF × 1.71/1.80/1.89 V × 0/27/70 °C を個別に測る。両エッジの最悪遅延、出力レベル、内部節点を含む電位幅、静止電流と同条件の電力、過渡ピーク、低入力時の 1 kHz〜100 MHz の出力雑音を整数で記録する。モデルが用いるソース・ドレインの既定コンダクタンスの診断件数も残す。
- セル単位の容量抽出、局所密度、電位幅の検査が対象。配線抵抗、チップ全体の密度、製造便の信頼性規則や実配線での Work 間干渉は評価しない。雑音の独立性を仮定せず線形加算する。

## 実行

Linux の隔離した本体コピーで、固定済みの SKY130A、Undine、Python 3.12、Node、Pi 依存関係を使用する。環境変数 `PRISM_PDK_ROOT`、`PRISM_UNDINE_ROOT`、`PI_NODE_MODULES` を各インストール先に設定する。次の例は本体ルートから開始する。全件の試験は一時 DB を作成し、終了時に破棄する。

```bash
cd packages/prism-cli
bridge=../pi-extension/functions/buffer-batch.mjs
python3 -B -m prism_runtime.buffer_bank --work W_clock --width 4 --stages 4 --lanes 4 --bridge "$bridge"
python3 -B -m prism_runtime.bank_acceptance --lanes 4 --bridge "$bridge"
PRISM_TEST_BANK=1 python3 -B -m unittest discover -s tests_legacy -p test_bank.py
```

`buffer_bank` は新規に測定した両段階の全点を出力する。並列数 1 なら直列で動く。並列時は Pi の固定ホストで条件を配布する。測定済みファイルを渡すオプションはない。中断後の条件別再開は [DAC 診断](../packages/prism-cli/examples/dac_pvt.py)に限定し、CI は常に全点を新規計測する。

## 探索

[前景ホスト](../packages/pi-extension/tests/bank-live.mjs)は専用 WSL の `prism-worker`、検証済みの `PRISM_WORKER_IMAGE`、Pi の本人認証、上記の固定環境を使用する。既存プロジェクトを開かず、リモートのない一時 Git に固定した初期設計だけを作成する。本人の信頼設定は保存しない。

```bash
export PI_CODING_AGENT_DIR=/home/prism-worker/.pi/agent
node --experimental-strip-types packages/pi-extension/tests/bank-live.mjs --check
```

実モデル受入が許可された場合だけ `--check` を `--run` に変更する。外部推論が発生する。試験終了時に表示される出力のうち、保守記録には決定、測定指紋、回路パラメータだけを使う。

[Pi の制御](../packages/pi-extension/functions/bank.mjs)は初期再測定が設計 Fail の場合だけ Architect に戦略を求める。2 つの一時 Worktree で Builder が候補を作り、[Runtime](../packages/prism-cli/prism_runtime/bank_trial.py) が許可された DUT のみを反映する。4 段案が物理検査で失敗した場合は 2 段への再設計を 1 回認める。Reviewer の VETO は全体を停止させる。全候補を再生成・再測定し、遅延・面積・過渡ピークの Pareto 集合から同じ順で選抜する。全値同一なら測定指紋で決める。幅だけ異なる回路は同一トポロジーと数える。

## 予算と統合

[受入プログラム](../packages/prism-cli/prism_runtime/bank_acceptance.py)は実推論と独立した非 VETO の固定試験。同期して動くモデルは使わない。2 段の全幅を測り、現配分に収まる合格案が残る間は移譲を行わない。3 Work の再測定を照合し、[予算判定](../packages/prism-cli/prism_core/meso.py)が移譲可能量を算出する。予約面積は一度だけ集計する。非動作ブロックの静止電流もモード予算に含める。

- Level 1 は事前指定の組だけを許し、逆方向も合計して 2 回まで。両者の新しい再測定が以前の測定と完全一致し、総量・モード制約が成立する場合に、旧状態との比較と全配分・履歴の更新を 1 回の SQL 更新で行う。失敗・競合・VETO では変更を残さない。
- 配分変更直後は当該 Work を Stale とし、収支と統合を Blocked にする。他の Work の状態は維持する。再検証後に [共通の DAG 判定](../packages/prism-cli/prism_core/gates.py)で再評価する。
- Level 2/3 は不足、要求値、根拠、代替案を含む再審査資料だけを作成する。新 HG1 の本人承認はこの試験の範囲外。[形式証明の範囲](budget-proof.ja.md)も参照。

## 独立 CI

[専用ワークフロー](../.github/workflows/prism-bank.yml)は非公開の参照試験専用。[組立処理](../ci/undine/bank_image.py)が参照用 Engine、CI、ベースディスク、QEMU、プロキシを固定する。[供給処理](../ci/undine/bank_runner.py)は管理用の本体チェックアウトで動かす。チップのツリーや候補側のスクリプトは実行しない。

参照 Bank の依頼 `prism.bank-request/v2` は移譲履歴の各段階の設計入力と測定 SHA-256 を固定する。独立 runner は各段階を再測定して初期配分から移譲を再生し、最終配分は最新設計の測定で収支を検証する。

### 通信なしの準備

1. [専用 runner の隔離条件](runner-qualification.ja.md)を満たす Linux 環境で、組立処理が指定する Engine の wheel とロック済みの PyYAML を用意する。管理用 Python にこの 2 件をインストールし、両方の固定コミットを Git から参照できるようにする。新規出力先は Git 外の Linux 専用領域を使う。
2. `BASE` は検証済みの kernel、root.sqfs、eda.sqfs を持つディレクトリ。下記の組立では root を一時コピーから再構成し、専用の bank.sqfs を作る。元ディスクは変更しない。表示された profile の SHA-256 を保護側に控える。
3. `--stage` で既存 HG2 caller と参照用 caller、3 件の設計原本を出力する。既存の試験用リポジトリへ書き込む機能はない。オフライン試験はこの 5 ファイルのみを持つ試験専用の一時 Git を使う。

```bash
"$PY" -B ci/undine/bank_image.py "$BASE" "$DISKS" "$WHEEL" "$PYYAML"
"$PY" -B ci/undine/bank_runner.py --stage --output "$STAGE"
```

4. `PRISM_UNDINE_ROOT` と `PRISM_PDK_ROOT` を設定する。`HEAD_SHA` は対象の 40 桁のコミット。ホストは探索、全点再測定、予算移譲をやり直し、`--plan` で依頼を出力する。依頼の識別子は [対象と試験条件を結合したハッシュ](../packages/prism-cli/prism_core/bank_ci.py)であり、JSON ファイルそのもののハッシュとは異なる。
5. 依頼の識別子を `REQUEST_SHA` に指定し、固定したローカルイメージで `--offline` を実行する。別の VM が原本から全点を新規測定する。VM はネットワーク、資格情報、過去の測定記録にアクセスしない。ホストとの一致は `external_ci: false` として記録する。

```bash
"$PY" -B ci/undine/bank_runner.py --plan --head "$HEAD_SHA" --output "$PLAN"
"$PY" -B ci/undine/bank_runner.py --offline --head "$HEAD_SHA" \
  --profile "$DISKS/profile.json" --profile-sha256 "$PROFILE_SHA" \
  --request-sha256 "$REQUEST_SHA" --output "$OFFLINE"
```

### 許可後の外部試験

外部送信、試験用 main の変更、Actions 起動、使い捨て runner 登録を別途許可された期間だけ行う。対象は管理者専用の非公開リハーサル repo（例: `eleva4890/prism-dac4-hg2-rehearsal`）。本人以外の書込みと他の更新を止める。HG2 試験とは同時に実行できない。既存 HG2 の供給検査は単独の caller と元の対象 SHA を要求するため、試験用 main の変更後は以前の実行を最新の承認根拠に使えない。

管理者が固定版と 5 ファイルを確認して配信後、その main で `--plan` を再実行する。その依頼の識別子で参照用 caller を手動起動する。`--offline` と同じ固定値で `--supply RUN` を指定し、新しい出力先を使う。初回試行の待機中ジョブに限り、リポジトリ全体のファイル、同時実行、実行者、固定版を照合する。オフライン比較と通信試験の合格後に登録し、割当直前にも再照合する。

[VM のフック](../ci/undine/bank_guest.py)は実行番号、対象、保護された依頼と割当を開始時と終了時に確認する。終了後に runner の破棄を確認し、[読取側](../packages/prism-cli/prism_runtime/bank_ci.py)が最新 run、attempt、全ジョブ、測定と収支を 2 回照合する。実行が成功しても測定の一致だけを記録し、未取得の Reviewer 票は `Unverified` のまま残す。ローカル試験の結果を外部証跡として使用しない。
