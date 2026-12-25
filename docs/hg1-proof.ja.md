[English](hg1-proof.md) · **日本語**

# HG1 の権限判定と Lean 4 の証明

[本体](../README.ja.md) · [Personal](personal.ja.md) · [YubiKey 連携](yubikey-hg1.ja.md) · [実機受入](yubikey-acceptance.ja.md)

**対象は Stage 0、Epoch 1 の HG1 と `W_dac`。** [Personal の状態と効力](personal.ja.md#判定と状態)を権限の遷移としてモデル化する。署名・取消には [Strict の Windows 確認画面](yubikey-hg1.ja.md)または [trustful の Gatekeeper 端末](trustful-hg1.ja.md)を使う。

## 何を証明するか

[Lean の定義と証明](../formal/hg1/HG1.lean)は、空の履歴から始まる任意の有限操作列について次を示す。署名や照合の成否を表す入力には失敗や矛盾を含む値も許す。

- `initial_safe`、`preserve`、`reachable` が初期状態と各遷移の不変条件を示す。`Approved` は履歴の先頭の実際の裁定を調べる。許可フラグを承認の証拠には使わない。
- `approval_record` は、承認の追加に、登録鍵の署名、対象と前景回答の一致、未使用の base と nonce、連番と直前の裁定、発行から記録まで 0〜86,400 秒が必要であることを示す。`append_order`、`nonce_spent`、`race` が、任意の後続操作後の再送と同じ連番への二重記録を排除する。
- `wrong_signer_denied` は未検証または登録モードと異なる署名方式での台帳の追記を拒否する。`approval_matches_mode` は、Freeze と Work が参照する承認に、Strict なら検証済みの YubiKey 署名、trustful なら検証済みのソフトウェア署名が必要であることを示す。`trustful_path` は端末鍵での到達例と、その承認を Strict として使えない例を検査する。
- `freeze_requires_approval` と `work_requires_approval` は、承認した対象・鍵・連番と一致し、手動取込を確認した Freeze の範囲内でのみ Work を許可する。`normal_path` は、期限上限で承認してもマージ前は作業不可で、取込後に許可される具体例を評価する。
- `revoke_clears`、`stale_work`、`revoked_never_resumes` は、取消を保持したまま追加する任意の有限操作列に新たな正当な承認が含まれても、古い連番に対する Work を拒否する。`non_authority` は差し戻し、観測、登録変更による権限の新設を排除する。拒否された操作は状態を変えない。
- `table_refines` は遷移表の評価と独立した遷移条件の一致を全状態・操作・任意の証拠評価関数について示す。`product_step`、`product_traces` は一歩と任意長の操作列に拡張する。

- `worker_inert`、`parallel_workers_inert` は、[Worker](worker-isolation.ja.md) の出力をすべて観測に射影する前提で、任意順・任意長の列が権限を変更しないことを示す。`revoked_job_blocked` は取消後に Worker の出力が到着しても古い連番に作業許可を出さない。OS 分離、通信フレームの検証、実際の確定処理は証明対象外。権限を発行する入口の検査、プロトコルの否定試験、測定中の取消試験で補う。

- `ledger_rebuilds` は、状態を保存しない製品の方式を対象とする。登録変更を除く任意の有限操作列の後に台帳を再生すると、元の状態と対応する。`frozen` は `pending` として再構成され、Freeze はローカルの記録と手動取込の照合で判定する。`ledger_decides` は、次の裁定・取消の可否が再生後の状態と元の状態で一致することを示す。`unrecorded_reset_revives` は登録変更を除く理由となる反例である。変更を台帳に残さずに再生すると、過去の承認が復活する。現行版に登録変更の機能はない。追加する場合は、新しい台帳を使うか、変更を台帳に記録する。

## 製品との境界

[Lean の出力処理](../formal/hg1/Main.lean)が証明に使った `program` と `ttl` を[配布用の表](../packages/prism-cli/prism_core/_hg1_table.py)に出力する。[Core](../packages/prism-cli/prism_core/hg1.py) はこの表を直接参照する。状態と操作の組が存在し、指定された全項目が真偽値の true のときだけ遷移先を返す。既定は拒否。別の許可規則や実行時の Lean 環境は不要。

`clear` は新規裁定可能、`pending` は承認後の手動取込待ち、`frozen` は取込照合済みを表す。これらのラベルは保存しない。署名付き裁定を受領時刻で再生し、Work の前にはローカルの Freeze と取込内容を照合する。取消は `pending` と `frozen` の両方から `clear` に遷移する。

照合は三段階で行う。3 状態 × 7 操作 × 11 個の真偽値の全 43,008 組合せについて、Lean の `lookup` と配布表を読む Core の `transition` を比較する。共通の操作列では、Lean の履歴から計算した判定・次状態・記録数と、Python の試験用イベントから Core を呼んだ結果を各操作後に比較する。最後に、署名検証後の形の台帳とローカルの Freezeを合成し、製品の `replay`、`ruling`、`authority` を直接呼んで、判定・状態・記録数を Lean と比較する。各操作の条件を一つずつ崩した入力と、固定した乱数による操作列を使う。両モードで同じ入力群を検査し、異なる署名方式の混入も試す。この段階は登録変更を含まない。署名検証、書式検査、ファイルの排他制御は、次の結合試験で別に検査する。

### 操作と入口の対応

| 入口 | 実装・証拠と遷移 | 検査 |
|---|---|---|
| Strict の登録、既存鍵の再登録要求 | [bridge.enroll](../tools/yubikey/bridge.py) と [personal.register_owner](../packages/prism-cli/prism_runtime/personal.py) が発行元と所持を確認して排他登録。新規履歴は `clear`。上書きは停止。モデルの `reset` は将来の鍵変更を保守的に表す。自動再登録機能なし | [実 SDK の登録・取消試験](../tools/yubikey/test_hg1.py)、[実機用の隔離試験](../tools/yubikey/test_acceptance.py) |
| `hg1-request`、`gate-ci`、`ci-verify`、`hg1-intake`、Pi 前景回答 | [観測](../packages/prism-cli/prism_runtime/observe.py)・[原本照合](../packages/prism-cli/prism_runtime/intake.py)・[Pi](../packages/pi-extension/functions/prismSkeletonGate.ts) は資料と草案を作成。`observe` は権限不変 | [入口制約](../packages/prism-cli/tests/test_architecture.py)、[前景照合](../packages/prism-cli/tests_legacy/test_hg1_intake.py)、[Pi](../packages/pi-extension/tests/workflows.test.mjs) |
| trustful の初回登録 | [hg1-trustful](../packages/prism-cli/prism_runtime/trustful.py) と `personal.register_owner` が Gatekeeper に専用鍵を生成し、同じ排他登録を使用 | [モード分離・端末試験](../packages/prism-cli/tests/test_trustful.py) |
| 両モードの確認と取消 | [confirmation.confirm / revoke](../packages/prism-cli/prism_runtime/confirmation.py) が表示前と署名後に照合。署名検証後に `personal.append → personal.history → hg1.replay → ruling` で `approve / reject / revoke`。排他ロック中に検証し、新規ファイルだけに記録 | [SDK 結合試験](../tools/yubikey/test_hg1.py)、[CLI 結合試験](../packages/prism-cli/tests_legacy/test_undine_ci.py) |
| `hg1-decision` のカード、履歴、書出し | [approval](../packages/prism-cli/prism_runtime/approval.py) と [personal.history](../packages/prism-cli/prism_runtime/personal.py) がローカルの署名連鎖を照合。読取りは `observe` | [履歴と旧署名の制限](../packages/prism-cli/tests_legacy/test_undine_ci.py) |
| `--activate`、`--status` | `approval.decide_locked → hg1.authority`。手動取込と再測定後に `freeze`、署名済みの裁定とローカルの Freezeを照合して `work`。状態確認は既存 Freeze のみ | [手動取込・競合・記録破損](../tools/yubikey/test_hg1.py) |
| [別 SHA の照合器](undine-hg1.ja.md#署名済みの固定版と別に照合器を配備する場合) | Strict の固定対象に限定し `entry.run → approval.decide_locked → hg1.authority`。事前確認は状態を保存しない。書込みには既存の Freeze 遷移が必要 | [別プロセスでの照合・取消](../tools/hg1_postmerge/integration.py) |
| `undine-work` の状態、測定、再生、外部比較 | [undine_work.run](../packages/prism-cli/prism_runtime/undine_work.py) が全中間コミットと変更範囲を確認。開始時と結果返却前に `active_freeze → hg1.authority` で `freeze / work` を再構成 | [Work 試験](../packages/prism-cli/tests_legacy/test_undine_work.py) |
| その他の CLI、ダッシュボード、Mock、探索、並列・投機、通信断と中断 | 直接の許可なし。結果だけでは `observe` または拒否。部分書込みや不正な記録は再検証で拒否 | [CLI と発行箇所の一覧検査](../packages/prism-cli/tests/test_hg1_policy.py)、[ダッシュボード](../packages/prism-cli/tests/test_dashboard.py)、[SDK 結合試験](../tools/yubikey/test_hg1.py) |

### 信頼する前提と限界

Lean の自然数は、登録情報、裁定・署名対象全体の指紋、base、連番、nonce を抽象化する。同じ識別子は同じ検証対象を表すと仮定する。対象にはリポジトリ、ゲート、Epoch、PR、各 SHA、CI 試行、契約、測定、審査、Watchlist、許可範囲、前景の回答が含まれる。

`strict` は登録モード、`yubikey` は照合した署名方式、`verified` は検証結果を表す。未知の登録・署名形式は Runtime で拒否する。モードの固定とソフトウェア鍵を管理する UID の保護は前提。trustful では鍵の所持から本人の物理的な操作は証明できない。

本人の初回登録、画面、OS と時計、OpenSSH の Ed25519 検証、[WebAuthn 検証器](../packages/prism-cli/prism_runtime/webauthn.py)、Git・Pi 原本・CI の照合、ローカル台帳の保持、排他処理と新規作成、Python での事実の組立て、Lean のコンパイラ・出力処理と Python の表読取りを信頼する。別 SHA の照合器を使う場合は、管理者が固定する対象と Git コミット、配布ビルド、起動ファイル、アーカイブの完全性、GitHub の関連 PR 照合も前提に加わる。これらの実装は結合試験や差分検査の対象。Lean の証明範囲は抽象化した証拠からの権限判定と履歴遷移までである。

同じ台帳への操作をロックで直列化した履歴を扱う。**証明の前提は、記録済みの履歴を保持し、末尾に追記すること。** 古い状態への復元や末尾の削除は遷移に含まれない。取消が失われると以前の承認が再び有効になり得ることを[一時 Git で確認する](../packages/prism-cli/tests_legacy/test_undine_ci.py)。既に開始した外部ジョブの強制終了、管理者侵害、HG2、製造・提出は範囲外。旧版の実機記録を変更後の版に流用しない。

## 再現方法

Linux x86_64 で [Lean 4.14.0](https://github.com/leanprover/lean4/releases/tag/v4.14.0) と同梱の Lake、Python 3.12 を使う。追加の Lean パッケージはない。本体ルートで実行する。

```bash
python3 -I -B formal/hg1/check.py
```

[検査処理](../formal/hg1/check.py)は[共通のビルド処理](../formal/prover.py)で、空の一時領域に写して `lake build` し、[主要定理の公理一覧](../formal/hg1/Audit.lean)を[Lean の公理検査](https://lean-lang.org/doc/reference/latest/Axioms/index.html)に従って照合する。許可する公理は `propext`、`Classical.choice`、`Quot.sound`。証明の省略、定理欠落、他の公理、生成表のバイト不一致、全入力・共通操作列の不一致は失敗する。[回帰 CI](../.github/workflows/regression.yml) が push と PR で実行し、定理別の依存公理と指紋をジョブ要約に残す。

表を更新するときは `formal/hg1` で `lake build` 後に `.lake/build/bin/hg1 policy` の出力を確認して反映し、検査を再実行する。入口や署名・記録・作業条件を変える場合は一覧と結合試験も更新する。
