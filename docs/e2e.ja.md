[English](e2e.md) · **日本語**

# M9 End-to-End 統合受入

M3〜M8 の境界で、前段の原本と判断が次段でも有効かを検査する。[ロードマップ](roadmap.ja.md#m9)の A・B・C は下表の ID を共有する。A の合格範囲は論理統合のみ。正式な Freeze、出荷権限、実測性能を証明しない。

## A 層を実行する

Linux の一般ユーザーとクリーンな本体 checkout を使う。Git、OpenSSH、Python 3.12 の venv とシステムの cryptography が必要。初回の [SDK 準備](../tools/yubikey/prepare.py)では固定した依存物を取得する。チップ、実機、モデル認証、PDK は不要。

```bash
set -euo pipefail
tmp=$(mktemp -d)
/usr/bin/python3.12 -IB tools/yubikey/prepare.py --hg1
/usr/bin/python3.12 -I -m venv --system-site-packages "$tmp/verifier"
py="$tmp/verifier/bin/python"
"$py" -I -m pip --isolated install --no-index --no-deps .artifacts/yubikey/wheels/*.whl
"$py" -IB tools/yubikey/e2e.py "$tmp/m9"
printf '%s\n' "$tmp/m9/run.json"
```

[実行器](../tools/yubikey/e2e.py)が受け取るのは Git 外の新規出力先だけ。Git、台帳、試験鍵の署名検証、Core と Runtime を実行する。測定は固定値、モデル出力と GitHub 応答、デバイスは模擬。隔離した架空の製造便と試験 ID 123 を使う。合成した証跡や判断は製品の配布物に含めない。

[本体回帰](../.github/workflows/regression.yml)では push・PR ごとに Lean 4 の 4 パッケージと Python の照合が成功してから `e2e-a` を実行する。ジョブ上限は 10 分。ローカルの上記コマンド単体は Lean を起動しない。Pi ホストの Mock 経路で `checkpoint()` を呼ばないことは[既存の Pi 回帰](../packages/pi-extension/tests/workflows.test.mjs)でも確認する。

## 判定表

| ID | 引き渡しと合格条件 |
|---|---|
| M9-01 | Strict の試験登録、前景回答、署名、マージ操作の再現、Freeze、Work 解放。別 Git で trustful の Work と取消を確認し HG2 を拒否。旧登録、欠番、部分記録で停止 |
| M9-02 | 同じ Freeze から 2 µm の設計と受領証を作成。PR テストマージの独立再生と照合。Work は `Unverified` を維持。保護対象変更・取消・測定中の変更で停止 |
| M9-03 | 2／4 µm の各 27 条件で直列、4 並列、2 件保存後の残り 25 件再開が一致。欠落・重複を拒否 |
| M9-04 | 同じ測定から公称値を取り出し、順序反転でも Pareto 集合と理由が一致。VETO・予算切れ・全滅時は選択なし。試験値で選んだ 4 µm を 2 µm コミットの子にし、別題材の履歴ハッシュを結合 |
| M9-05 | 選択した設計・GDS と同じ原本で全タイル 27 条件を確認。2 条件だけ、別 GDS、必須検査欠落や不一致で昇格させない |
| M9-06 | 同じ検証キーとポートを照合し `W_dac → A_budget_check → I_dac` が Valid。未測定、面積の二重計上、予算超過を拒否 |
| M9-07 | [別の 3 Work](buffer-bank.ja.md)で Level 1 を適用。総枠と予備を保存し clock/reset のみ Stale、再測定後に統合。全体超過は Level 3、競合・中断・拒否は部分反映なし |
| M9-08 | 同じノード・収支・提出候補で CanTapeout。必須受領証を 1 件ずつ除外すると毎回不成立。参照用の便も昇格不可 |
| M9-09 | 試験鍵で Ship 署名直後は出荷不可。審査 3 回と直前 2 回の照合、提出・テスト・独立 LVS の 3 ZIP が一致。差替え・CI 更新・署名中断で停止。同じ台帳に NextEpoch を記録し旧 Ship の使用を拒否 |
| M9-10 | 署名対象の Git から別題材の履歴を照合。M9-07 の W_clock 測定と配分を使い [4 層の知識](epoch.ja.md)を再構築。分母ゼロと失効した EDV の復活を拒否 |
| M9-11 | 同じ NextEpoch から契約案・見積・制約を生成し Walking Skeleton と HG1 に戻る。Epoch 2 は `pending`。旧承認・Freeze・受領証、環境変更、履歴欠落、重複票、失効知識を拒否 |
| M9-12 | 同じ契約案と[固定プロトコル](epoch-protocol.json)から知識なし／ありを各 2 候補、1 組だけ比較。合格率、最悪マージン、面積・電流、件数、時間、外部費用を記録。改善は問わない |

## 記録と判定範囲

[実行記録](../packages/prism-cli/tests_legacy/e2e_record.py)は各段の前後で `run.json` を再読し、実行中の差替えを検出する。入力 SHA-256 は版情報と全先行出力、出力 SHA-256 は各段の公開用要約に対する値。実行版 SHA と Bootstrap の参照先、ワークフローと手順書の内容ハッシュを区別する。Git、測定、署名済み台帳の原本は一時環境に保持し、次段で再照合する。記録から判断を復元する機能はない。

補助試験は各段の別プロセスで実行する。必須項目がすべて `pass` のときだけ A 合格。失敗・スキップで非ゼロ終了、後続は `not_run`。強制終了等で記録がない場合も未合格。Actions は `run.json` のみを 14 日保持する。署名、秘密鍵、対話、raw、実行履歴の原本は保存対象外。ローカル台帳を過去の完全な状態に戻す操作の検知は保証しない。

## B 層を実行する

採用候補ごとに、A の合格した Engine、再利用 CI、手順書の各 SHA を記録する。以下のローカル実測と[専用の非公開リハーサル](runner-qualification.ja.md#生成から照合まで)を同じ Engine で検証する。参照便の設計幅は 4 µm に固定する。A の試験データで選んだ案を実回路の最適解とは扱わない。

### ローカル実測

[Undine の実験環境と固定 DEF](../packages/prism-cli/adapters/undine/README.ja.md#sky130a-参照タイル)と [Pi のテスト環境](../CONTRIBUTING.ja.md)を使う。出力先は Git 外の新規ディレクトリ。モデル認証、実チップ、承認台帳は不要。

```bash
set -euo pipefail
cd packages/prism-cli
out=$(mktemp -d)
export PRISM_TEST_DAC=1 PI_OFFLINE=1
PYTHONPATH=tests python -B -m e2e_measured "${PRISM_TEST_DEF:?}" "$out/local"
printf '%s\n' "$out/local/measurements.json"
```

[実測器](../packages/prism-cli/tests_legacy/e2e_measured.py)は以下のどれかが欠けたら非ゼロ終了する。異常系試験のスキップも未合格。過去の測定結果の読込や Mock への切替は行わない。タイル検査で制限時間に達した場合は完了済みの要約だけを `incomplete.json` に残し、`measurements.json` を発行しない。

- M9-03 では 2／4 µm の各 27 条件を直列と Pi 4 並列で実測する。比較用ハッシュ、最悪条件、電気特性の判定が一致し、同じ契約と Undine lock を使うこと。測定の一致と回路の合否は別に記録する。
- M9-05 では GDS の変異、ビアの断線・余分な配線、素子属性の変更に対する拒否を実環境で確認する。4 µm のタイルを再生成し、DRC、アンテナ、独立 LVS、LEF を検査する。
- 同じタイルの抽出回路を、公称と回路図上の最大静止電流条件の 2 点で計測する。同率の場合は契約順で公称以外の先頭を使う。抽出後の最悪条件は未確定。2 点だけの統合が拒否され、Work は `Unverified`、密度は `Incomplete` のままであること。

### 外部再測定と突合

1. M9-09 の参照試験は上記の[専用手順](runner-qualification.ja.md#生成から照合まで)で実行する。生成と再測定を異なる run に分け、初回 attempt、依頼、実行ジョブ、照合ジョブ、使い捨て runner の対応と破棄を確認する。通信遮断下の資格試験だけでは未合格。
2. 保護した依頼、ホストで再検証した結果、ローカル実測の間で 4 µm の設計、GDS、LEF、独立 LVS ZIP の SHA-256 を照合する。提出・テスト ZIP は生成元と再測定側で照合する。新しい run や対象変更の後は古い結果を使わない。
3. 独立側で確認するのは参照提出物と公称試験。ローカルの全 PVT や抽出後の 2 点を外部 CI の再測定として数えない。外部照合前のローカル記録は常に `independent_ci=Unverified`。すべて一致しても `can_promote` と `can_tapeout` は偽。提出権限は発生しない。

## C 層の残件

専用 WSL の隔離 Worker と実モデル、別 UID、試験用登録での trustful 起動と Strict HG2 の実機操作を確認する。本番登録を流用せず、本人が署名を判断する。いずれの層も購入・公開・製造送信を行わない。
