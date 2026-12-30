[English](README.md) · **日本語**

# Undine / SKY130A・SG13G2 Phase 0

[本体](../../../../README.ja.md) · [開発とテスト](../../../../CONTRIBUTING.ja.md) · [測定実装](native.py)

## 新規チップの選択

[Bootstrap](../../../../BOOTSTRAP.ja.md) の `PRISM_MODE=undine` は `PRISM_SPEC` に次のいずれかの原文の絶対パスを指定する。チップごとに別の空ディレクトリを使う。原文の SHA-256 が違えば生成しない。原文をコードとして解釈せず、Git に複製しない。一般のチップ入力や任意の SPICE・RTL は実行しない。モデルは同じ Bootstrap の Undine 固定値を使う。

チップ外の信頼済み絶対パスを環境に設定する。`PRISM_UNDINE_ROOT` は Undine Git ルート（`.pixi/envs/default/bin/python`）、`PRISM_PDK_ROOT` は Ciel の **親**（`ciel/` を含む）。診断は隔離 HOME と新規プロジェクトで実 PDK tree、ツール、固定入力、回路図エクスポートを照合し、測定・推論はしない。隔離は OS サンドボックスではない。

- **Stage 0**：[4 bit DAC 原文](../../../../docs/Stage0.md)・[契約](../../prism_runtime/templates/dac/contract.json)・[SKY130A lock](fixtures/dac/undine.lock)。配信版の例は `export PRISM_SPEC="$ENGINE/docs/Stage0.md"`。OSDI 不要。26e は終了済みの参照便。`info.yaml`、`src/project.v`、`docs/info.md` はインターフェース案。出力電圧は Verilog でなく固定ベンチのトランジスタと抵抗で生成する。公称 Work 測定や GDS・LEF の代用はできない。
- **Stage 1**：利用者の `Stage1.md`・[契約](../../prism_runtime/templates/sensor/contract.json)・[SG13G2 lock](fixtures/sensor/undine.lock)。追加で `PRISM_OSDI_STORE` に `build/<commit>/ihp-sg13g2/osdi/` のある外部 store を設定。Ubuntu 24.04 の `/usr/bin` に Icarus、Yosys、ABC も必要。

## ローカル審査

**初回コミット後、別工程でのみ**次を実行する。`RUN` は全チップ Worktree と共有 Git 領域の外の新しい絶対パス（英数字・`/_.-`）。初回測定時は strict のネイティブ照合を本測定の開始前検査と共用する。回答結合時は Pi を起動・再インストールせず、Python 本体、依存、Workflow、拡張ソース・lock、エンジンとチップの SHA、固定入力とモデル設定、PDK・ツール・回路図 export、外部 manifest と各証跡を再照合する。回答結合時のプローブは再測定しない。

[共通 L1 契約](../../prism_core/l1.py) は `prism.l1-build/v1`・`prism.l1-evidence/v1`・`prism.l1-facts/v1` を `domain=undine`、`level=L1`、`recipe=dac4-tran/v1` または `sensor-dc/v1` で区別する。旧形式への読み替えはしない。Runtime が固定宣言・入力のバイト列を検証し、Adapter は測定を返す。Core が共通の入力・証跡結合、配置、Work ロックと整数 Sum / RSS を検査し、各レシピは固有の投影・許容値・未検証項目を扱う。数量はキーの単位（面積 µm²、DAC 静止 nA / nW、センサー µA / 1320 mV 時 nW、誤差 m°C）で扱う。L1 の配分は実測消費ではなく、`chip_budget` は null。Mock L3 用の全条件 Work 証跡ではない。

```bash
"${PRISM_CLI:?}" review --mode undine --gate hg1_skeleton --epoch 1 --root "${CHIP:?}" \
  --engine-root "${ENGINE:?}" --engine-sha "${PRISM_ENGINE_SHA:?}" --ci-sha "${PRISM_CI_SHA:?}" \
  --output "${RUN:?}" --json
```

- `RUN/evidence/` の `EnvDigest.json`、`BuildSpec.json`、`EvidenceRecord.json`、`ReviewManifest.json` が 4 契約。固定 TB / SPICE と実行デッキを比較し、同じ 1 ジョブの raw、ログ中の `.meas`、`WalkingSkeleton.html` を結び付ける。`RUN/projects/` 内の `dac4-l1` または `sensor-l1` は UI 用 scratch。再実行や編集結果を証跡に昇格させない。出力はローカル専用で PDK 由来のファイルも含む。
- `MachineFacts.json` と 5 章の `review_manifest.md` は機械生成。承認ではない。`--output` 省略時は `/tmp` に新規作成。別の実行は別ジョブ。[Pi](../../../pi-extension/README.ja.md) の回答時のみ `--submission --evidence <measurement.path> --sha256 <measurement.manifest_sha256>` を使用し、元の固定測定を再照合する。ハッシュは署名ではない。

### DAC

- [固定回路](fixtures/dac/dac4.spice) と `tb_dac4.sch` の export が一致した場合だけ 900 µs 過渡解析を実行。0〜15→0→15 の各 40/48 µs で入力値・負荷端電圧・電源電流を照合。48 µs 値は `.meas` と raw の双方を検査。経路電流は全 raw 点、HTML は 1 µs 間隔の表示用。ピークの連続時間保証、実パッド、PVT、PEX、物理面積は未検証。
- `ready_for_review` はローカル HG1 資料のみ。非 VETO の審査後に [実 EDA CI と HG1](../../../../docs/undine-hg1.ja.md) へ進む。Personal Freeze 後の [DAC Work](../../../../docs/undine-work.ja.md) は独立した公称測定を使う。L1 からの繰越や製造提出は不可。本体試験は `packages/prism-cli` で `PRISM_TEST_DAC=1 python3 -m unittest discover -s tests_legacy -p test_dac.py -v`。

#### 参照 DAC の PVT 診断

`packages/prism-cli` から実行する。前述の固定 Undine と SKY130A を設定し、チップ外の一時領域を使う。実チップの checkout、Pi、署名は不要。

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_pvt > "$run/pvt.json"
```

同梱の参照回路の出力 NMOS 幅を `--width 2` または `--width 4`（既定、単位 µm）で指定し、TT/SS/FF × 1.71/1.80/1.89 V × 0/27/70 °C の 27 条件で実行する。既定は直列。電源と入力 High を同時に変更し、各条件の VDD/16 を基準に誤差を算出する。回路図からの出力を独立の参照 SPICE と照合し、各ジョブで電源、入力コード、波形と測定値の一致を検査する。

**Pi で並列測定する場合**は [Pi の開発依存](../../../../CONTRIBUTING.ja.md#pi)と `ci/pi` の固定 peer を準備する。Linux の本体ソースツリー上で、上の `run` を引き続き使う。

```bash
export PI_NODE_MODULES="$(cd ../../ci/pi/node_modules && pwd)"
uv run --locked python -m examples.dac_pvt --parallel 4 --cache "$run/jobs" > "$run/parallel.json"
```

[診断ホスト](../../../pi-extension/tests/dac-pvt.mjs)が固定版 Pi の `parallel` を実行し、2〜8 件ずつ独立した一時プロジェクトで測定する。ホストが受け取る測定対象は許可した幅と条件番号に限る。モデルの呼出し、チップの初期化、承認は不要。途中で停止した場合は同じ入力で次を実行する。

```bash
uv run --locked python -m examples.dac_pvt --parallel 4 --resume "$run/jobs" > "$run/resumed.json"
```

- `--cache` は Git 外の新規ディレクトリに観測値と指紋を条件ごとに保存する。`--resume` は同一ユーザーの非公開ディレクトリを排他利用し、入力・診断ソース・状態の指紋を照合して未完了分を再測定する。不一致や重複は停止。完全な状態からの再開は測定を行わない。保存ファイルはローカルの再開用で、署名や現環境での再測定の証明には使えない。
- 進捗と再利用数は標準エラー出力へ送る。全件揃った場合だけ `diagnostic_only` の JSON を返す。`cases` は契約順。`worst` は同値の条件を全て含む。直列と並列で `comparison_sha256` を比較する。実行デッキ本文、物理値、最悪条件、権限フラグを含み、各一時プロジェクトのジョブ ID、先頭行を含むデッキ全体の指紋、raw のファイル指紋は除く。ジョブ ID はプロジェクトをまたいで重複し得る。
- `electrical_screen` は公称の必須仕様に加え、非公称の出力逆転、全点の経路電流、各電圧での静止電流・電力予算を検査する。非公称の誤差・ドリフトと電源過渡ピークは特性値として記録する。端子間電圧は下記の独立した観測項目。幅を変えた再開は不可。HG1、正式 Work、L3 昇格には使えない。

#### MOS の端子間電圧

同じ PVT コマンドで回路図の MOS 16 個を測定する。各条件の診断用コピーの `.save` に `bar0..3` と `drv0..3` の 8 観測点を追加し、回路、負荷、刺激、解析設定を維持する。[観測処理](dac_bias.py)は独立 SPICE の全 MOS の D/G/S/B を検査し、同一時刻の端子電位を引いてから極値を取る。ソースとバルクは回路図上で同じ電源に直結しているため VBS は 0。配線ドロップやウェル抵抗は含まない。

- `cases[].bias.devices` は VDS、VGS、VBS、VGD の符号付き最小・最大と最初の発生時刻。最小値は nV 単位で切り下げ、最大値は切り上げ、時刻は ps に丸める。理想入力・相補対の整合確認だけは浮動小数点の演算と丸めの 1 nV 差を許容する。[判定](../../prism_core/dac_bias.py)はモデル範囲を広げない。
- [SKY130 の標準 1.8 V MOS のモデル有効範囲](https://skywater-pdk.readthedocs.io/en/main/rules/device-details.html)は NMOS の VDS・VGS が 0〜1.95 V、VBS が −1.95〜0.30 V。PMOS は順に −1.95〜0 V、−0.10〜1.95 V。境界を含む。VGD は観測専用。逆極性と順方向の上限超過を識別できるよう `bias.outside` に対象端子対、上下限の別、超過量と時刻を保存する。
- `model_domain.peak_abs` は各端子対の絶対値が最大の測定点を符号付きで示す。`status` は範囲内の `Within` または逸脱ありの `Outside`。`outside_cases` は範囲外の条件で、`above_forward_limit_cases` は順方向の上限超過、`reverse_polarity_cases` は逆極性を示す。同じ条件が両方に入る場合がある。`outside_count` は条件・素子・端子対・上下限ごとの件数。超過時間や切替回数は表さない。解析器が保存した点間のピークは保証しない。
- 出力が単調でも切替中に内部ノードが電源範囲を越える場合がある。モデル範囲からの逸脱は要調査。破壊電圧や信頼性の評価には実レイアウト、過渡の収束性と対象工程の許容条件を別途確認する。回路図の結果で `device_stress` や Watchlist を消し込まない。

特定の条件を[独立 SPICE で再検査](../../examples/dac_bias.py)するには、幅と契約上の条件（コーナー、mV、°C）を指定する。次は SS・1.89 V・0 °C の例。

```bash
uv run --locked python -m examples.dac_bias --width 4 --case ss 1890 0 > "$run/bias-4-ss.json"
```

毎回新しい Undine 測定を行い、独立デッキを ngspice で実行して標準設定の端子極値・時刻・測定値が一致することを要求する。既定の積分法と 2 次 Gear でそれぞれ最大刻み 500 ns、50 ns を比較する。さらに各積分法で最大刻み 500 ns、`trtol=1` とし、`reltol` を 1e−5 と 1e−6 にした結果を合わせて全 8 件を出す。通常の PVT 記録は置換しない。数値設定で判定が変わった場合は、標準設定の逸脱と条件依存性を両方報告する。

#### 過渡応答と単一要因の感度

上記と同じ環境で [追加の過渡試験](../../examples/dac_stress.py) を実行する。対象は同梱の回路図と独立 SPICE から生成した一時コピー。試験ごとに Undine の出力ネットリスト、実行デッキ、電源波形、入力の相対時刻、静定後の観測点を照合する。固定 TB と公称判定は変更しない。

```bash
uv run --locked python -m examples.dac_stress --width 4 --lanes 1
uv run --locked python -m examples.dac_stress --width 4 --lanes 4
```

幅は 2 または 4 µm。並列時は PVT と同じ Pi ホストで 2〜8 件ずつ配る。13 件の全測定が揃わなければ停止する。条件は [固定した実験](dac_stress.py) を参照する。

- TT、1.8 V、27 °C、1 MΩ・50 pF、標準積分・最大 50 ns を比較基準にする。標準積分と Gear 2 次の 50 / 500 ns を比較する。
- 負荷は 10 pF または 10 MΩ に変更する。100 pF は指定外の負荷。入力は MSB または下位 3 ビットだけを 20 ns 遅らせ、MSB 遅延を Gear でも測る。電源降下は各切替から 10 ns で 1.71 V、2 µs 後から 10 ns で回復させる。外部入力の High は 1.8 V のまま。
- 寸法感度は MSB の抵抗 1 本の長さを 40.4 µm、または MSB 出力 NMOS の長さを 155 nm に変えた場合。決定論的な仮定で、PDK の統計分布や製造歩留まりの根拠には使えない。
- 7→8、15→0、0→15 について、切替開始時と 40 µs 後の実測電圧で区間を定める。全保存点から上側・下側の最大逸脱を µV で、区間外の絶対偏差を線形補間し交点で区切った積分を µV·ns で記録する。丸め前に積分するので最大値が 0 µV 表示でも積分が残り得る。理想ステップとの差、静定後ドリフト、実パッドの保証値とは区別する。これらの値から新しい合否閾値は作らない。

#### 電源変動と入力 High の追従

[電源・負荷の比較](../../examples/dac_rail.py)は上記の一時環境で同梱回路を測定する。外部駆動と共通電源の仮定を分け、入力 High 以外を揃える。次は 4 µm の例。幅を 2 に変更して比較できる。直列は `--lanes 1`、Pi 並列は 2〜8 を指定する。

```bash
for logic in fixed tracking; do
  uv run --locked python -m examples.dac_rail --width 4 --logic "$logic" --lanes 4 > "$run/rail-4-$logic.json"
done
```

- 各実行は TT・SS・FF × 0・27・70 °C × 10・50・100 pF の 27 条件。容量以外の経路は 500 Ω、UA 側 5 pF、負荷抵抗 1 MΩ に固定する。50 pF が契約条件、10 pF は軽負荷、100 pF は仕様外の比較用。固定電源の PVT 27 条件とは別に扱う。
- [試験波形](dac_rail.py)は 0〜15、0、15 の各 50 µs 区間で電源を 1.80 V から 25 µs 後に 10 ns で 1.89 V へ、41 µs 後に 20 ns で 1.71 V へ、49 µs 後に 10 ns で 1.80 V へ戻す。`fixed` は High 1.80 V、`tracking` は High が DAC 電源に同期する理想入力。Low はどちらも 0 V。実際の電源配線や入力バッファの追従性は未検証。
- 標準積分、最大刻み 50 ns。電源・入力を全保存点で確認し、各 24・40・48 µs で電源、出力、電源電流を raw と計 162 個の `.meas` で照合する。24 µs は追加の観測時刻。電源の異なる 40・48 µs の変化量に公称の静定後ドリフト上限を適用しない。
- [集計](../../prism_core/dac_rail.py)は各時刻の実測電源 × コード / 16 を基準にし、同じ電源での 15 ステップ、絶対誤差、静止観測点の電流と電力を算出する。`max_change_uv` は 40〜48 µs の出力変化の絶対値の最大、`max_tracking_error_uv` は同一コードの理想出力変化を差し引いてから絶対値をとった最大。静止電力は電流と電圧の同じ観測点から求め、nW に切り上げる。
- `path_na`、`supply_na`、`supply_nw` は全保存点から求めた過渡を含む絶対ピークと発生時刻。単位は nA、nW、ps。瞬時電力は各点の電圧・電流の積。逆転、経路電流上限、静止収支は `concerns` に示す。電源の過渡ピークを静止予算で裁かない。
- `input_vgs` は初段 PMOS 4 個のゲート電位から同時刻のソース電位を引いた極値。nV に外向きに丸め、[モデル範囲](#mos-の端子間電圧)を外れた素子を `input_vgs_outside` に列挙する。範囲外ではシミュレーション値の適用に留保が必要。内部素子の耐圧、実負荷、PEX 後の動作、歩留まりや安全性を保証しない。
- 同じ幅と入力方式で直列・並列の `comparison_sha256` を比較する。実行 ID、raw 全体と一時パスを含むネットリストの指紋は除き、条件、デッキ本文、測定値を含める。正式な Work、Watchlist の消込、HG2 の証跡には使用できない。

#### 固定乱数種でのミスマッチ測定

[同じ測定環境](#参照-dac-の-pvt-診断)とチップ外の `run` を使う。以下の 2 回は独立した実行で、直列との比較には同じ幅を使う。幅 2 µm は両方を `--width 2` に変える。

```bash
uv run --locked python -m examples.dac_stress --mismatch --width 4 --lanes 1 > "$run/mm4-serial.json"
uv run --locked python -m examples.dac_stress --mismatch --width 4 --lanes 4 > "$run/mm4-pi.json"
```

[固定した条件](dac_stress.py)は TT、1.8 V、27 °C、1 MΩ・50 pF、最大刻み 50 ns。SKY130A の `tt_mm` を選び、抵抗・MOS のローカルミスマッチを同時に有効にする。プロセス全体のばらつきは無効。全 16 種を測定し、乱数種の選別は行わない。通常の `tt` で乱数種の指定あり・なしの 2 件も実行し、両者の測定値が完全に一致することを要求する。回路図からのネットリストと独立 SPICE を照合し、ngspice が出力した乱数種をジョブごとに検査する。

- `mismatch.envelope` はコードと観測時刻ごとの最小・最大出力、差、対照からの最大絶対変化と該当条件を示す。電圧は µV。後半に再訪するコード 0、15 も別の行で残す。`mismatch.violations` は公称の電気仕様または静止予算に抵触した条件を示す。実行の終了値と分けて確認する。
- `comparison_sha256` は非決定的なジョブ ID、一時パスを含むネットリスト全体と raw ファイルの指紋を除き、実行デッキ本文、全測定値の指紋、条件、集計を照合するための値。別の幅や異なる PDK とは比較しない。
- この測定だけでは製造歩留まり、素子間の空間相関、抽出後の動作、耐圧、実パッド負荷は判定できない。診断結果を Watchlist の解消、Work の受領証、HG2 の承認に使わない。

#### 出力ドライバの公称比較

上記と同じ環境で [固定候補の診断](../../examples/dac_candidates.py)を実行する。出力段 NMOS 幅 2 / 4 µm、PMOS 幅はその 2 倍。トポロジーは共通。回路図からの出力を各幅の参照 SPICE と照合してから実測する。

```bash
uv run --locked python -m examples.dac_candidates --current 4
uv run --locked python -m examples.dac_candidates --compare --parallel 1
uv run --locked python -m examples.dac_candidates --compare --parallel 2
```

- 通常は現行案を再測定する。公称判定が合格なら `baseline_passed` で終了。測定済みの設計不合格だけが 2 案の比較に進む。現行案の再現不一致、測定失敗、重複、欠落、入力変更は異常終了。比較対象は同梱回路に限る。
- `--compare` は両案を常に測るベンチマーク。直列は Pi 不要、既定の 2 並列は Pi の `parallel` を使用。幅ごとの `metrics`、`budget_audit`、実行デッキ本文の指紋、`pareto_um` と `suggested_um` を比較する。
- [公称 Work と共通の判定](../../prism_core/dac_work.py)を満たす案で、最大誤差と最大静止電流を小さく、最小ステップを大きくする Pareto 集合を求める。表示順はこの優先順位で、同値なら幅の小さい案を先にする。面積は未確定。推論、実 Reviewer の監査、候補の自動採用、Work 昇格は行わない。

#### ドライバと単位抵抗の GDS 生成

同じ固定版 Undine と SKY130A を使い、[セル生成器](../../examples/dac_layout.py)を実行する。Pi は不要。

```bash
cells=$(mktemp -d)/cells
uv run --locked python -m examples.dac_layout --output "$cells"
```

Git 外の新規ディレクトリに `driver_2.gds`、`driver_4.gds`、`unit_r.gds` と `cells.json` をまとめて出力する。出力先を省略すると結果を標準出力に返し、一時ファイルを破棄する。GDS は PDK 由来の設計データを含むためローカルで扱う。

- 各ドライバは 2 段の CMOS インバータ。初段の NMOS/PMOS は 1/2 µm、出力段は 2/4 µm または 4/8 µm、ゲート長は 0.15 µm。端子順は `A Y VDD VSS`。高抵抗ポリ抵抗は幅 1.41 µm、長さ 40 µm、基板端子を含む `B R1 R2`。
- Magic の full DRC と抽出が別々に同じ GDS を読み込む。固定 SPICE の先頭ビットから取り出した基準回路と Netgen で比較し、端子順、素子・ネット数、モデル、寸法、容量を除く抽出回路の一致も検査する。
- 別々に抽出したドライバと単位抵抗を試験ベンチ上で直列接続し、TT・1.8 V・27 °C、50 pF と 1 MΩ の並列負荷で過渡解析する。抵抗ラダー全体、セル間の実配線、配線抵抗、パッド、全条件の PEX は含まない。判定はセルの動作診断に限る。

#### 4 ビット DAC コアの配置配線と抽出

[コア生成器](../../examples/dac_top.py)は幅ごとに同梱の回路図を再測定し、ドライバ 4 組と R-2R ラダーの抵抗 13 本を配置配線する。Git 外の新規ディレクトリに `dac4.gds` と `core.json` を出力する。GDS はローカルで扱う。Pi は不要。

```bash
cores=$(mktemp -d)
for w in 2 4; do
  uv run --locked python -m examples.dac_top --width "$w" --output "$cores/w$w" || break
done
```

`--pvt` を追加すると、初回の LVS 照合済み RC を全 27 条件に使用する。公称の実測を 1 回だけ数え、他の 26 条件で電源と入力 High を合わせ、回路図と共通の電気判定を行う。`pvt` には GDS・RC・条件別の試験回路・観測値の指紋を記録する。対象は単体コアで、再抽出の一致、タイル全体の配線、耐圧、提出可否は別途検証する。

1. Magic がフラットな `dac4` を生成し、別プロセスで同一 GDS を再読込して full DRC と抽出を行う。公開端子順は `D0 D1 D2 D3 UA0 VDD VSS`。基準 SPICE と抽出回路を Netgen の固定 PDK 設定で比較する。素子の列挙順、内部ネット名に依存せず、端子、素子数 29、ネット数 23、モデル、W/L、接続を検査する。プロパティ差や一意でない一致は停止する。
2. Magic の `extresist` が抵抗だけの内部ネットも抽出するよう、再読込した検査用セルの既存配線上に無負荷の観測端子 8 点を置く。公開 GDS に書き戻さない。23 ネットの抵抗出力を要求し、配線抵抗を短絡し容量を除いた検査用コピーでも再度 LVS を行う。
3. ngspice は抽出した RC 回路をそのまま使い、同じ TT・1.8 V・27 °C、固定入力と負荷で 900 µs を測る。`schematic` と `nominal`（RC 抽出後）で 36 点の観測値と公称の余裕を比較する。配線抵抗の簡約を有効にした開発用診断で、全条件の寄生検証、パッド・電源網、アンテナ、密度、シャトルの提出検査は含まない。

実ツールでの回帰は `PRISM_TEST_DAC=1 python3 -m unittest discover -s tests_legacy -p test_dac_diagnostics.py -v`。試験用 GDS の幅変更、断線、端子入替がそれぞれ LVS で検出されることも確認する。

### SKY130A 参照タイル

[タイル生成器](../../examples/dac_tile.py) は [Stage 0 の公式 1×2 DEF](../../../../docs/Stage0.md#対象) を契約の SHA-256 で照合する。事前にこのファイルを Git 外に保存し、絶対パスを `PRISM_TEST_DEF` に設定する。チップ、登録、署名は使わない。

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_tile --width 4 --template "${PRISM_TEST_DEF:?}" --output "$run/tile"
PRISM_TEST_DAC=1 uv run --locked python -m unittest discover -s tests_legacy -p test_dac_diagnostics.py -k TileTests
```

- 幅は 2/4 µm。GDS、LEF、`tile.json` と [独立検査用 ZIP](#階層回路図と独立-lvs) を新規出力する。コアを 180 度回転して入力側の長い metal4 を避ける。信号 51 端子と VGND・VDPWR を met4 とし、アナログ出力は `ua[0]` だけに接続する。
- [KLayout の再読込](../dac_tile_gds.py) で端子の形状・位置・ラベルと金属・ビアから得た接続を検査する。24 出力と接地が同一ネットであることを確認し、同電位の別名をまとめた 29 端子で Netgen LVS を行う。未使用の入力とアナログ端子は残す。Magic full DRC、アンテナ、PDK の `met_min_ca_density.lydrc` がすべて成功した場合だけ出力する。
- 面積はコア外接矩形と配線層の和集合を実測し、保護した Work 矩形の内外に分けて nm² で集計する。予算比較時に µm² へ切り上げる。[密度の検査範囲](#クリア領域と密度の範囲) は別途記録する。
- `--rc` はタイル GDS の抵抗・容量を抽出する。内部観測点 8 個、接地した出力 24 本、未使用端子の浮遊と 23 個の回路ネットを検査し、接続照合用コピーでも LVS を行う。`--nominal-rc` はさらに抽出原本で公称過渡解析を実行する（4 µm 全タイルの 2 点 RC 過渡は通過）。タイムアウトや未完了は測定失敗として出力を発行しない。単体コアの結果をタイルに転用しない。
- タイルの `--pvt` は `--rc`、`--nominal-rc` と択一。全タイルの同一 GDS と接続検査済み RC を用い、公称を含む 27 条件を新規測定する。各ジョブの前後に原本を照合する。タイムアウト、部分結果、異なる測定の混在から収支を作らない。全タイルの 27 条件 PEX は未完了。
- [統合計算](../../prism_core/dac_work.py)は実面積を Work・予約部・合計で照合し、静止電流と電力は別々の最悪条件を示す。各条件で nA × mV を 1000 で割って nW に切り上げた後に最大を選ぶ。面積と静止収支が `Pass` でも、逆転など電気特性の違反があれば `integration.status=Fail`。過渡ピークは別記する。両方が揃った `Measured` にも、正式なノード昇格・ECO・出荷の効力はない。
- [参照便の再検査](#参照便の再検査)は検査用 ZIP の生成後に行う。

#### クリア領域と密度の範囲

[タイル生成](../../examples/dac_tile.py) と [提出データの再検査](../../prism_runtime/tt_inspect.py) は[同じ検査](../../prism_runtime/tt_density.py)を用いる。固定 SKY130A の `libs.tech/klayout/drc/met_min_ca_density.lydrc` が必要。26e Action 用、DAC 用のどちらも[固定した SHA-256](../../prism_core/dac_density.py) と照合する。提出データでは変換後の OASIS にも実行する。これは PRISM が追加する検査で、公式 precheck の件数に加えない。

- [図形読取](../../adapters/sky130_density.py) は平坦な 1 nm グリッドと外形全体を覆う 235/4 を確認し、LI1 と M1〜M5 について、ピンやフィルを含む対象図形の和集合を nm² で集計する。GDS はヘッダー、OASIS は固定変換器の START レコードで 1 µm あたり 1,000 単位を確認する。後者に限り、CLI 版 KLayout が単位を浮動小数点で 1 段階小さく読む場合も扱う。別工程の GDS・OASIS 全図形照合も必要。
- `tile.json` の `clear_area` と `inspection.json` の `precheck.{gds,oas}.clear_area` に、マスクとデッキの指紋、層別面積、デッキが出力したクリア比率を記録する。比率から同じ整数面積を一意に復元でき、違反のない XML が必要。LI1〜M4 は 40%、M5 は 24% 以上を空ける。必要な面積を nm² に切り上げ、実測した空き面積から引く。`clear_area_audit.layers` の `remaining_nm2` が最小の層を `limiting_layer` で示す。提出検査では両形式の層別結果を照合し、`hg2_inventory` に集計を置く。
- 単体タイルに 700 × 700 µm の窓は入らない。隣接設計やフィルを含むチップ全体の密度は未検証で、`density` は `Incomplete`。この検査は HG2 の受領証にならない。
- 実ツールで境界値・重複・フィル・単位変更を検査する場合は、KLayout の CLI と Python バインディングを用意し、`PRISM_TEST_TT_DENSITY` に固定した `sky130A` ディレクトリ自体の絶対パスを指定して `test_dac_density.py` を実行する。

#### 参照用ソース ZIP

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_bundle --width 4 --template "${PRISM_TEST_DEF:?}" --output "$run/source"
```

[再生成処理](../../examples/dac_bundle.py) はタイルを新規に生成し、`gds/`、`lef/`、`src/project.v`、`info.yaml`、`docs/info.md` の 5 ファイルを `reference.zip` にまとめる。別ディレクトリに展開し、全ファイルと検査済み GDS の SHA-256 を照合する。余分なファイル、欠落、重複、メタデータ変更、差替えを拒否する。`inspection.json` は ZIP 外に保存する。公式検査は展開したファイルで別途実行する。ローカルの ZIP にライセンス、GitHub の実行記録や承認を補わない。公開条件の決定と [公式アクション](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/custom_gds/action.yml) での発行・再照合を経るまで提出には使えない。

#### 最終マスクの検査

タイル生成と `tt-inspect` は[同じ検査](../../prism_runtime/dac_physical.py)を使う。タイルごとに未使用の作業場所を用意し、[固定一覧](../../prism_runtime/tt_precheck.sha256)で照合した Magic の設定・技術ファイル 3 点だけを複製する。Magic 8.3.678 の 1 回の実行で最終 GDS の読込、`drc(full)`、接続抽出、アンテナ検査を行う。入力と設定を終了後にも照合する。対象は DAC タイルとその PDK で、チップ全体のフィル後検査や寄生抽出後の電気特性は扱わない。

- [判定](../../prism_core/dac_physical.py)は各段階の完了、技術ファイルの版、セル名、違反 0 件、空のアンテナフィードバックを要求する。出力 24 本と VGND が同一ネットであることを示す Magic の警告だけを照合して受け入れる。ほかの短絡や診断の欠落は停止する。
- 抽出した 29 素子・23 ネット・29 端子から 2 µm と 4 µm を識別する。結果は `mask` に記録する。独立 LVS の ZIP があれば同じタイル GDS と抽出ネットリストの SHA-256、設計幅が一致することを要求する。便側の PDK と DAC 側の PDK が異なる場合も照合を省略しない。
- 異常系の実行は `PRISM_TEST_TT_ZIP` と `PRISM_TEST_TT_SHA256` に固定した 4 µm の参照 ZIP とその指紋、`PRISM_TEST_TT_PDK` に 26e Action 用 PDK の親、`PRISM_TEST_TT_MAGIC` に Magic の絶対パスを設定する。KLayout Python を備えた隔離環境の `packages/prism-cli` で `python3 -m unittest discover -s tests_legacy -p test_dac_physical.py -v` を実行する。コピー内で幅不足の metal1、DRC を通る長い metal2 のアンテナ違反、未使用の入力と接地出力との短絡を別々に再現する。

#### 階層回路図と独立 LVS

`examples.dac_tile` と `examples.dac_bundle` は検査用の `independent-lvs.zip` も生成する。提出用ソース ZIP の内容は変えない。次の検証をいずれも通してから出力する。

- [回路図](../../prism_runtime/dac_schematic/)はタイル、コア、ビットドライバの 3 階層。PDK シンボルを使い、Xschem の `-n` で各マスクの参照ネットリストを生成する。GDS はその後で別途読み込み、Magic の `ext2spice lvs` と変更のない SKY130A Netgen 設定で照合する。Magic の新規出力だけは検査を始める前にライブラリ・構造の日付を 2000 年 1 月 1 日に固定する。その後は全検査で同一バイト列を使用する。
- [集約前の検査](../../prism_core/dac_lvs.py)は Xschem の平坦化出力と Magic 抽出の双方で、8 組の相補対、各ビットの二段バッファと 2R 枝、R ラダーの順序、終端、バルク、寸法、端子をたどる。どちらも 29 素子・23 ネット。コアの 7 端子に対し、タイルは接地別名を統合した後で 29 端子。このうち 22 端子は未使用。公式設定で抵抗が 13 個から 8 個へ集約された後は 24 素子・18 ネット。プリミティブの NMOS、PMOS、高抵抗ポリ以外のブラックボックスは拒否する。
- [評価用テストベンチ](../../prism_runtime/dac_lvs.py)は同じ `dac4.sym` を駆動する。固定 SPICE の刺激と解析条件を使用し、TT・1.8 V・27 °C で 18 ステップの過渡解析を実行する。36 個の電圧・電流サンプル、18 個の測定値、ピーク値が Undine の独立した公称実行と完全に一致することを要求する。Xschem で出力波形を再読込する。全タイルの PEX や正式な試験受領証はこの結果に含まれない。

展開した検査用 ZIP の `inspection.json` は両 GDS、回路図、ネットリスト、Netgen レポートの SHA-256 と公称測定値を含む。照合用のネットリストでは Xschem コメント内の一時パスだけを相対化する。比較に使った階層ネットリストは加工せずに Netgen に渡している。保管したハッシュ単独で GitHub 由来や合格を認定しない。

固定ツールを有効化し、`PDKPATH` を固定版の `sky130A` ディレクトリに設定する。自分で生成した検査用 ZIP をチップ外の空ディレクトリに展開し、そこで以下を実行する。外部から受け取った回路図や rc ファイルは実行しない。

```bash
test -f "${PDKPATH:?}/libs.tech/ngspice/sky130.lib.spice"
xschem -x -q -n -s --rcfile bench.rc -o . -N tb_dac4.spice tb_dac4.sch
ngspice -n -b tb_dac4.spice
xschem --rcfile bench.rc tb_dac4.sch
```

`Load transient` から `out.raw` を読み込み、`ua0` と `out` を比較する。階層を開くときは `Xdut` → `Xbit0` ～ `Xbit3` の順でたどる。刺激を変える場合は別コピーの Vin0～Vin3 を編集し、そのコピーでネットリスト生成からやり直す。変更後の測定を元の合格記録に使わない。

#### 参照便の提出準備と生成元照合

26e でのリハーサル専用。チップの作業範囲、署名済みの契約、CI には加えない。すべての出力先に Git 外の新規ディレクトリを使う。検査済みの `reference.zip` と、検査時に別途記録した SHA-256 を用意する。

```bash
uv run --locked prism tt-stage --reference "$run/source/reference.zip" \
  --reference-sha256 "${SOURCE_SHA256:?}" --output "$run/preview" --json
```

`gds.yaml` と `stage.json` ができる。ライセンスを本人が選び、内容と配布範囲を確認した場合に限り、同じコマンドに `--license "$LICENSE_FILE" --license-sha256 "$LICENSE_SHA256"` を加え、出力先を変える。`sources.zip` には入力 5 ファイル、`LICENSE`、`.github/workflows/gds.yaml` だけを格納する。値の一致だけを検査し、ライセンスの適否は判断しない。

GitHub の利用には別途許可が必要。本人の専用非公開リポジトリの `main` を上記 7 ファイルだけの状態にし、改行やモードを変えず、隠しディレクトリも含める。呼出しは手動起動のみで、GitHub トークンの権限は Contents 読取に限定する。checkout、[custom_gds](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/custom_gds/action.yml)、[precheck](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/precheck/action.yml)、tt-support-tools を固定する。公式 Action 内部の参照タグ、OS、外部パッケージには可変部分が残る。起動前に実行先と依存先を確認する。PRISM はリポジトリ作成・push・起動・ダウンロードを行わない。

手元に取得した元の `tt_submission` ZIP を展開・再圧縮せずに渡す。リポジトリ名・数値 ID、設計コミット、実行 ID は GitHub 側で別途確認し、ZIP から転記しない。GitHub CLI は対象の Metadata、Contents、Actions を読める環境で使う。

```bash
uv run --locked prism tt-origin --reference "$run/source/reference.zip" \
  --reference-sha256 "${SOURCE_SHA256:?}" --submission "${TT_ZIP:?}" \
  --repo "${TT_REPO:?}" --repo-id "${TT_REPO_ID:?}" --head "${TT_HEAD:?}" --run "${TT_RUN:?}" \
  --license-sha256 "${LICENSE_SHA256:?}" --output "$run/origin" --json
```

GitHub の GET で次を再照会する。欠落、重複、変化、一覧が 100 件を超える場合は停止する。

- 非公開・本人所有・非 fork、`main` の先端、[Git ツリー](https://docs.github.com/en/rest/git/trees) 全体のパス、モード、サイズ、各ファイルの Git オブジェクト ID。
- 指定 SHA で呼出し元の [run](https://docs.github.com/en/rest/actions/workflow-runs) が最新で初回の手動実行、[ジョブ](https://docs.github.com/en/rest/actions/workflow-jobs) が生成と事前検査の 2 件で、必要なステップも成功していること。新しい実行が待機中でも過去の成功を採らない。
- 有効な [artifact](https://docs.github.com/en/rest/actions/artifacts) の一覧と詳細にある ID、バイト数、SHA-256 とローカル原本の一致。詳細の run とリポジトリも照合する。artifact の run ID だけでは再試行を区別できないため、再検査時は同じ run の再試行を使わず、新しい手動実行を選ぶ。

`origin.json` は取得時点の記録。`pins.json` と同じ ZIP を次の隔離環境へ渡し、`tt-inspect` に `--submission "$TT_ZIP" --pins "$run/origin/pins.json"` を付ける。原本と照合値は信頼できる経路で移す。オフライン側の `github_verified` は常に false。生成元の一致では独立した回路測定や出荷の同意を確認できない。

#### 設計原本からの再生成

`tt-rebuild` は固定 Undine と下記の 26e Action 用 PDK・ツールの両方を用意した使い捨て Linux で実行する。`PRISM_UNDINE_ROOT` と `PRISM_PDK_ROOT` は独立した公称測定とレイアウト生成に使う。`DESIGN` は検証済み Git から取得した `W_dac` の正規 JSON 原本、`DESIGN_SHA256` はその固定値。DEF は `TT_TOOLS` から読み、契約と照合する。

```bash
prism tt-rebuild --design "$DESIGN" --design-sha256 "$DESIGN_SHA256" \
  --tools "$TT_TOOLS" --klayout-deb "$TT_DEB" --python "$TT_PYTHON" \
  --magic "$TT_MAGIC" --pdk-root "$TT_PDK_ROOT" --output "$run/rebuilt" --json
```

既存の参照 ZIP と比較するときは `--reference` と `--reference-sha256` を付ける。提出 ZIP を照合するときは `--submission` と `--pins` を付ける。任意の入力を省いてもレイアウト生成、階層 LVS と公称過渡、両形式の検査は省略しない。`rebuild.json`、`reference.zip`、`independent-lvs.zip`、`test.zip`、OASIS、検査 XML を新しい外部ディレクトリに出力する。異常終了した測定の成果物は発行しない。

`rebuild.area` は面積収支。全タイル PEX 後の電流・電力、フィル後の密度、Watchlist、出荷適格性は判定しない。測定 JSON を独立 CI の入力にする経路はない。

#### 参照便の再検査

`tt-inspect` は [26e custom_gds](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/custom_gds/action.yml) の変換と [precheck](https://github.com/TinyTapeout/tt-support-tools/tree/f4a413270d9a64242e5bdbd5275d2f736a76a1e6/precheck) をローカルで再実行する。実行場所は通信を遮断した非特権の使い捨て Linux。Python 環境、Magic、システムの KLayout と依存ライブラリは運用者が管理し、チップ外に置く。ツールのパスにチップや ZIP の指定を使わない。

- `TT_TOOLS` は上記 tt-support-tools のルート。専用 Python には同版 `precheck/requirements.txt` の依存と yowasp-yosys を準備する。KLayout の Python モジュールは 0.30.8 以上 0.31.0 未満を使い、独立再測定と版をそろえる。`TT_DEB` は [Ubuntu 24.04 amd64 版](https://github.com/TinyTapeout/klayout/releases/tag/v0.30.12) の `klayout_0.30.12-1_ubuntu24.04_amd64.deb`。配布 SHA-256 を照合し、変換器だけ一時展開する。
- `TT_PDK_ROOT` は `sky130A/` を直接含むディレクトリ。[26e Action](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/precheck/action.yml) の `0536d02d…` と DAC の `8afc8346…` は別の検査。許可するスクリプト、DEF、PDK の各ファイルは[固定一覧](../../prism_runtime/tt_precheck.sha256)の該当コミットと照合し、新規ディレクトリに複製する。
- `SOURCE_SHA256` は検査済み ZIP の保存時に別途固定した値。検証対象の自己申告から採らない。出力には Git 外の未使用パスを渡す。

```bash
uv run --locked prism tt-inspect --reference "$run/source/reference.zip" \
  --reference-sha256 "${SOURCE_SHA256:?}" --tools "${TT_TOOLS:?}" --klayout-deb "${TT_DEB:?}" \
  --python "${TT_PYTHON:?}" --magic "${TT_MAGIC:?}" --pdk-root "${TT_PDK_ROOT:?}" \
  --output "$run/inspection" --json
```

同じ GDS の [独立 LVS](#階層回路図と独立-lvs) を照合する場合は `--lvs-zip "$run/source/independent-lvs.zip" --lvs-sha256 "${LVS_SHA256:?}"` を併記する。パスは検査用 ZIP の保存場所に合わせ、SHA-256 は生成側で別途固定する。片方だけの指定はエラー。省略時の `hg2_inventory.lvs_audit` は `null`。指定時はタイル GDS、コア GDS、幅、ZIP、抽出環境の指紋を表示する。抽出側の PDK と便の変換用 PDK は区別する。

[再検査](../../prism_runtime/dac_lvs.py)は 19 ファイルの構成と内容、インストール済みの図面・刺激、Xschem 階層と平坦化後の結線、Magic 抽出の素子、Netgen の集約・端子対応・最終結果を検査し、公称試験の指標を再計算する。ZIP 内のスクリプトを実行しない。[最終マスクの検査](#最終マスクの検査)でタイルの抽出ネットリストを新しく作り直して照合する。ZIP 単体から生成者や波形の由来は認証できない。

次便との差分だけを調べるときは `--preview-27a` を追加し、`--tools` を [事前確認用の別コミット](https://github.com/TinyTapeout/tt-support-tools/tree/a329b99ef7e38e8c7953c06e2a02fb94bf67dbdd) に切り替える。[27a の公開レシピ](https://github.com/TinyTapeout/tt-gds-action/blob/c3bc88b5690120c76e1dbd802544452cd36fa40c/precheck/action.yml) が参照する SKY130A `0536d02d…` と参照 ZIP のみを受け付ける。LEF の外形確認と Special CL を含む 19 件を要求し、26e の結果と相互利用しない。契約は 26e のままで、27a への適格性や受付状態を判断しない。実行基盤は上記ローカル環境で、公式 Ubuntu 26.04 runner や Nix 環境の再現範囲外。

実際の `tt_submission` がある場合だけ `--submission <ZIP> --pins <JSON>` を追加する。JSON は信頼できる取得元で別途確認した `repo`（所有者/名前）、`head`（40 桁のコミット）、`run`（整数）、`artifact_sha256`、`license_sha256` の 5 項目。対象は上の 5 ファイルに対応する内容と `LICENSE`、`tt_submission/` 内の OASIS、`commit_id.json`、`pdk.json` に限定する。Verilog は空でなく検査済み原本と一致させる。

変換後の OASIS を保存する。提出 ZIP があればその OASIS とのバイト一致を要求する。KLayout で全層の図形差分、セル、寸法、ラベルの位置・個数を照合する。重なる同一図形の圧縮だけを許す。GDS と OASIS それぞれに 18 件（27a の事前確認は 19 件）の成功がそろった場合だけ XML と `inspection.json` を新規保存する。失敗時は停止し、過去の XML を受け付けない。実時間時計の補正で負の所要時間が出た場合は XML 原本を維持し、該当名を `negative_duration_checks` に示す。所要時間は物理判定や承認時刻に使わない。実タイルの改変試験は KLayout を導入した環境で `PRISM_TEST_TT_ZIP` と `PRISM_TEST_TT_SHA256` を指定し `test_dac_submission.py` を実行する。

`inspection.json` の [`hg2_inventory`](../../../../docs/hg2.ja.md) で照合したファイルと未確認項目を確認する。GitHub の起動元、本人のライセンス選択、対象便の受付、独立 CI、L3、HG2 は保証しない。26e は参照専用で、すべて成功しても `can_tapeout=false`。

`hg2_inventory.precheck_sha256` は[両形式の再測定](../../../../docs/hg2.ja.md#提出データの再測定)との比較用。入力と検査結果の照合には検査ごとに変わる所要時間を含めない。下記は同じ環境で一時 Git と試験用の API 応答・ライセンスを使い、提出 ZIP だけから変換と検査を繰り返す回帰試験。`packages/prism-cli` で、26e Action 用 PDK と PRISM を導入した専用 Python を使う。ネットワーク接続や本人の署名は不要。

```bash
PRISM_TEST_TT_ZIP="$run/source/reference.zip" PRISM_TEST_TT_SHA256="${SOURCE_SHA256:?}" \
PRISM_TEST_TT_TOOLS="${TT_TOOLS:?}" PRISM_TEST_TT_KLAYOUT_DEB="${TT_DEB:?}" \
PRISM_TEST_TT_PDK="${TT_PDK_ROOT:?}" PRISM_TEST_TT_MAGIC="${TT_MAGIC:?}" \
  "${TT_PYTHON:?}" -B -m unittest discover -s tests_legacy -p test_dac_origin.py -v
```

#### テスト ZIP

`tt-inspect` は出力先の `test.zip` に検査用の 32 ファイルをまとめる。公式の提出 ZIP には追加しない。`manifest.json` は契約、GDS、OASIS、LEF、Verilog、`info.yaml`、説明書のハッシュと、同梱ファイルのハッシュ、条件と試験回路の対応を持つ。同じ契約と入力を使う限り、実行時刻や一時パスによって ZIP は変わらない。

- **デジタル**　配布版から取り出した同じ `project.v` と `ports.ys` だけを新規ディレクトリに置き、Yosys の SAT 検証と端子構造の検査を実行する。`uo_out`、`uio_out`、`uio_oe` の各 8 ビットは常に 0。全 11 群の向き・幅、入力と `ua` の独立性も検査する。自分で生成した ZIP の照合後、展開先で `yowasp-yosys -Q -T -s ports.ys` により SAT と JSON 出力を再現できる。実ツールによる改変試験は専用 Python の bin を PATH の先頭に置き `PRISM_TEST_TT_YOSYS=1` で `test_dac_test.py` を実行する。
- **アナログ**　`analog/` は凍結対象と同じ 27 条件の試験回路。実行には対応する全タイルの抽出回路 `rc.spice` と固定 PDK が必要。生成と端子検証だけでは電圧・物理配線・抽出後の動作は未確認。`hg2_inventory.test_audit.full_tile` は `null` で、`post_layout_test` は残る。
- **実機**　`board.csv` は公称 1.8 V の理想値と空の実測欄。0、8、15 のスポット確認後に 0 から 15 を順に印加し、各 1 ms 以上待つ。接続と負荷は同梱の `README.md` を参照し、記入は別コピーで行う。理想値を合否の閾値には使わない。

### PEX replay

タイルでは `python -m examples.dac_tile --width 4 --template "$PRISM_TEST_DEF" --extractions 4 --output "$run/tile-replay"` のように指定する。`--rc`、`--nominal-rc`、`--pvt` とは択一。最終マスクの DRC、アンテナ、階層 LVS などの確認後、同一 GDS を 2〜8 回、新しいディレクトリと別の Magic プロセスで抽出する。全 69 ネットの抽出、23 個の回路ネットの接続検査と再 LVS を各回で要求する。

`tile.json` の `rc.replay` には下表の `rc_bytes`、`rc_cards` と R/C 値の増減を記録する。カード比較ではタイルの継続行を結合する。いずれかの差で終了値 1。抽出失敗や実行中の差替えなら診断一式を発行しない。過渡解析は行わず、電気判定は `Unverified` のまま。公称値や全条件のシミュレーションが一致しても、抽出結果の不一致は解消しない。

コアでは `--extractions 2` ～ `8` で再現性を調べる。初回の DRC・LVS を確認した GDS を固定し、各回とも新規ディレクトリで 23 ネットの RC 抽出、接続検査、再 LVS、公称過渡解析を行う。これに加え、初回の RC 原本でもう一度同じ TB を実行する。別のディレクトリで同じ設計から GDS を再生成して DRC・LVS・KLayout 読み戻しも繰り返す。省略時は通常の単回診断になる。

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_top --width 2 --route direct --extractions 2 --output "$run/direct"
```

`core.json` の `nominal`・`feedback` は初回の結果。`replay.extractions` は各回の指紋、初回に対して増減した抵抗値・容量値の個数（重複込み）、測定差と阻害項目を保持する。[比較規則](../../prism_core/dac_pex.py) は `replay.matches` に次の 5 項目を出す。

| 項目 | 初回と比較するもの |
| --- | --- |
| `gds_records` | 再生成したフラット GDS。BGNLIB と BGNSTR の日時欄各 24 バイトだけを比較時に除外する。初回原本は `gds_sha256`、再生成原本の指紋とバイト一致は `replay.regeneration` に記録する |
| `rc_bytes` | RC 原本の SHA-256 |
| `rc_cards` | 素子番号、行順、空白・コメント、R/C の両端の向きを除いたカード列。内部ノード名、素子端子順、数値の表記と単位、重複数を保持する。一般的なグラフ同型判定は行わない |
| `reextracted_observations` | 各再抽出の 36 点の出力・電流、18 個の `.meas`、電流ピーク 2 種を既存の整数単位で比較 |
| `frozen_observations` | 初回 RC 原本の固定再生で同じ観測値を比較 |

いずれかが異なると診断を出力し、`replay.consistent=false`、終了値 1 となる。固定版 Magic では同じ GDS から抽出した抵抗値に差が出ることがある。ツール失敗、入力変化、部分抽出、不一致の LVS では新しい診断一式を発行しない。終了値 0 は診断の完了と、再現性検査を指定した場合の全項目一致を示す。電気的な合否は `nominal.blockers` で別に確認する。測定には毎回、未加工の RC 原本を使い、許容差や昇格権限は追加しない。

#### Micro Loop

上と同じ環境で [反復診断](../../examples/dac_micro.py) を実行する。Pi や実モデルは不要。新規出力先には試行ごとの `trial-N.gds` と全試行の `micro.json` が残る。出力先を省略すると JSON だけを標準出力に返す。

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_micro --width 4 --output "$run/current"
uv run --locked python -m examples.dac_micro --width 4 --route detour --output "$run/repair"
```

- 既定の `direct` では、現行案が公称条件を満たせば 1 回で終了する。`detour` は最上位ビットの抵抗から出力までを細い局所配線で迂回する試験用の初期配置。回路、刺激、負荷、契約を維持し、7 → 8 の段差が抽出後に負になる現象を再現する。実チップの設計ファイルには経路指定を追加しない。
- [診断の判定と修正規則](../../prism_core/dac_micro.py) は出力段 NMOS 幅 2 / 4 µm と上記の配線 2 種だけを扱う。迂回を先に解消し、直結でも不合格なら、予算超過時は小さい幅、それ以外は大きい幅を候補にする。毎回、回路図の再測定から GDS、DRC、LVS、RC 抽出、再 LVS、公称過渡解析までを新規に実行する。測定失敗、入力の不一致、試行中の契約・TB 変更は異常終了し、診断一式を発行しない。
- `feedback` は KLayout で測った外接矩形の面積を µm² に切り上げ、コアの予約面積として静止電流・電力とともに配分と総枠に照合する。チップ統合時の余白や電源網は別途確認が必要。出力ネットの最大配線抵抗区間は mΩ、容量は zF。信号間結合は異なるネット間の容量から電源・接地を除き各 1 回加算する。抵抗は経路全体の合成値ではない。
- 合否には単位付き整数値を使う。最悪項目は各余裕を対応する限度で割って ppm に切り下げた値で比較する。`converged` なら終了値 0。試行上限 `attempt_limit`、同一案の再提案 `repeated_design`、最悪余裕の改善停止 `no_improvement` では終了値 1 とし、最善試行の反例、電気仕様の未達量、予算不足を `m6` に分けて記録する。予算の自動変更や昇格は行わない。

上限は初回を含めて 1〜4 回、既定は 4 回。次の例は 1 回で打ち切り、終了値 1 と出力 JSON の `stop=attempt_limit` を期待する。

```bash
uv run --locked python -m examples.dac_micro --route detour --max-attempts 1 --output "$run/limited"
```

回帰は `PRISM_TEST_DAC=1 python3 -m unittest discover -s tests_legacy -p test_dac_micro.py -v` で実行する。

#### 物理検査ツールの動作確認

同じ環境で [単一 NMOS の診断](../../examples/sky130_probe.py)を実行する。入力は内蔵の試験図形だけ。Magic で作成した GDS を DRC と抽出の別プロセスから読み直す。Netgen の終了コードに加え、比較報告の最終節と端子の一致を検査する。

```bash
uv run --locked python -m examples.sky130_probe
```

正常例は W/L = 2/0.15 µm の素子 1 個。抽出した寄生容量を含めて TT・1.8 V・27 °C の抵抗負荷で過渡解析する。別の GDS で幅変更、ドレイン断線、ゲートとドレインの端子入替を検出できた場合のみ、4 件をまとめて `diagnostic_only` として返す。試験用の比較形式と電圧範囲はこの素子専用。DAC のレイアウト、配線抵抗を含む PEX、物理サインオフは対象外。

#### 数値積分への依存を調べる（任意、審査対象外）

初回コミット済みの対応版 DAC に対し、上の `review` コマンドに `--dac-numerics` を追加し、新しいチップ外の `--output` と `--json` を指定する。通常の HG1 審査と Pi の起動経路では実行しない。推論なし。`--submission`、`--evidence`、`--sha256` とは併用できない。

- `dac4-numerics/v1` は同じ TT・27 °C・1.8 V、回路・負荷・刺激・観測時刻のまま、既定積分法 / Gear（最大 2 次）と最大刻み 500 / 50 ns の直積 4 条件を全て測定する。`.tran` の出力刻み引数は固定。実行デッキと回路図 export を条件ごとに照合し、作業ツリーの TB は変更しない。
- `RUN/<条件>/evidence/` は各 1 ジョブ。`RUN/summary/Numerics.json` は全条件完了時のみ生成し、各証跡の SHA-256 と 18 保持区間の観測をまとめる。40〜48 µs の開区間内の raw 点から電源電流の最小・最大 pA と隣接点の符号反転数、出力幅 nV を得る。`time_mean_pa` は両端を線形補間し、時間間隔で重み付けした台形積分の平均。正電流は電源から回路に流れる向き。
- `diagnostic_only` は比較資料。平均や特定の条件を公称測定の代わりに採用しない。物理的漏れ・収束・連続時間の保証ではない。診断専用の build / evidence は HG1 提出、再開、Work の根拠にできない。

### 温度センサー

- 実測は hbt_typ、1.08 V、−40…125 °C、理想 0.5/4 µA 強制。β は Ic/(I強制−Ic) の実効値。`bench_budget` は両候補の試験回路で、実チップの消費ではない。モデル有効域、低温ミラー飽和、実バイアス成立は別検証。
- 理想電荷バランス（3:1 × 4、4096 サイクル）、三角重み、Q0.16。9 相誤差と極性反転を与えた stress は決定論的な追加試算。コード間隔・端点 INL は実効分解能・校正後誤差・統計保証ではない。PNP の 3 温度で部分 RTL の TEMP_DATA を読み、理想バスで 100/400 kHz を試す。全レジスタ、アナログ結合、実チョッパ・DEM は未検証。
- Yosys は部分 RTL の標準セル換算。`proxy_at_max_util_um2` はセル合計を 70% で割った見積で、仮配置結果ではない。`ready_for_review` は L1 疎通資料の準備完了のみ。面積超過など `official_blockers` を確認する。専用 runner で独立再測定しても面積超過見積が残る場合は HG1 の裁定へ進めない。Stage 1 の Gate 1 完了や Work 合格とは別。

本体保守用の実 PDK 試験は上記環境で `packages/prism-cli` から `PRISM_STAGE1_SPEC="$PRISM_SPEC" PRISM_TEST_SENSOR=1 python3 -m unittest discover -s tests_legacy -p test_sensor.py -v`。専用一時 Git 内の試験であり正式なチップの初期化・承認ではない。

## PDK 不要の参照測定

[開発用の参照測定](../../examples/reference/measure.py) は本体のソース checkout 専用で、配布 wheel には含めない。`measure.run()` は毎回専用のプロジェクトを作成する。既存のチップやプロジェクトは開かない。PDK 不要の公称条件のみで、`prism.reference-build/v1` と `prism.reference-measurement/v1` は Work 合格や承認に使用できない。`prism init --mode undine` では起動できない。

- **RC**：固定 TB と抵抗 800〜1400 Ω。探索用 SPICE と回路図のエクスポート、固定再生回路を照合する。比較器は階層なしの受動 R/C、内部ノード 6 個まで。候補 SPICE は解析するだけで実行しない。受動 RC のピークは波形確認用で、オーバーシュート耐性や探索戦略の優劣を証明しない。
- **Skeleton**：理想 Gm-C → 理想 10 bit サンプラ → Icarus Verilog。250 ns から 500 ns 間隔の 10 点を mV に丸め、750 mV 以上が 2 回連続で READY。実 ADC、クロック、配線、双方向負荷、電源変動は対象外。
- **共通**：`undine.lock` と実行デッキを照合し、1 ジョブの `.meas` を同じ raw の値と比較する。`evidence/` に `BuildSpec.json`、`EnvDigest.json`、`EvidenceRecord.json`、`ReviewManifest.json`、`simulation.raw`、ログ、デッキ、`waveform.html` を保存する。UI 再実行は別ジョブ。`replay()` は固定デッキを使う独立した回帰試験で、公式判定ではない。

## 実行例

`packages/prism-cli` から実行する。通常の CLI 依存には Undine は含まれない。実測には `undine` を import でき、生成されるロックが [参照用ロック](../../examples/reference/fixtures/undine.lock) と一致する隔離環境を使う。ロックを手元の環境に合わせて書き換えない。出力先はリポジトリ外にする。

[テスト](../../tests_legacy/test_undine.py) は次の 2 系統を個別に有効化できる。片方しか用意できない場合は該当する変数だけを設定する。未実行の項目は成功ではなく skip として扱う。

- `PRISM_TEST_REPLAY=1`：固定デッキの独立再生。PATH 上の `ngspice`、`iverilog`、`vvp` を使う。ngspice 42 と 47 では行数・表示桁が変わり得る。参照テストは整数 µV で比較し、他版の raw や測定来歴を同一とみなさない。
- `PRISM_TEST_UNDINE=1`：実 Undine ジョブ、UI 再実行の独立性、RTL との照合、候補改変の拒否。上記ツールも必要。

```bash
PRISM_TEST_UNDINE=1 PRISM_TEST_REPLAY=1 python3 -m unittest discover -s tests_legacy -p test_undine.py -v
```

ローカル閲覧用に実測結果を残す場合のみ、以下を別途実行する。

```bash
python3 - <<'PY'
from pathlib import Path
from tempfile import mkdtemp
from examples.reference.measure import run
folder = Path(mkdtemp(prefix='prism-local-'))
print(run(folder, 'rc', ohms=1062))
print(run(folder, 'skeleton'))
PY
```

表示された各ディレクトリの出力をローカルで確認する。[閲覧の制約](../../../../docs/dashboard.ja.md#アクセス境界)に従い、読み取り専用が確認できない Undine サーバーは起動しない。成果物やログを Git に加えず、外部へ転送しない。
**固定参照設計フロー（設定値 undine）** は Stage 0/1 の専用経路です。汎用 chip でも Undine を利用できます。ready_for_review はローカル資料を確認できる状態です。移行時の sync は固定入力を補いません。governance/plan.json を含む入力を固定テンプレートと照合し、意図した変更だけを新しい base にコミットしてください。作業ツリーをきれいにして doctor --strict で参照コミットと不足を確認し、L1 を再実行します。旧承認は移しません。
