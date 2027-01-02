[English](hg2.md) · **日本語**

# CanTapeout と HG2

[M7 本体の完了条件](roadmap.ja.md#完了の判定) · [実チップへの適用](roadmap.ja.md#実チップへの適用) · [次 Epoch との境界](roadmap.ja.md#m8-との境界)

## 現在使える範囲

[tt-stage と tt-origin](../packages/prism-cli/adapters/undine/README.ja.md#参照便の提出準備と生成元照合) は参照専用の生成元を検査する。準備、GitHub 側の確認、手元での物理検査を分けて行う。`origin.json` と `pins.json` に出荷や昇格の効力はなく、HG2 の入力には使わない。

[tt-inspect](../packages/prism-cli/adapters/undine/README.ja.md#参照便の再検査) は参照タイルを再検査し、`inspection.json` に `hg2_inventory` を出力する。GDS、OASIS、LEF、Verilog、メタデータ、説明書をバイト単位で識別し、外部 ZIP の照合時はライセンスと ZIP 自体のハッシュも示す。未確認のファイル、未検証のノード、6 件の Watchlist、出荷を止めている理由を別々に表示する。この一覧はこの検査が立証できる範囲に限る。説明書の測定手順は独立したテスト証跡に数えない。

`hg2_inventory.clear_area_audit` は [タイル内のクリア領域](../packages/prism-cli/adapters/undine/README.ja.md#クリア領域と密度の範囲) の数値を示す。両形式が一致しても、周囲を含むフィル後のチップ全体の検査は未実施で、`density` は提出阻害要因に残る。この一覧から物理検査の受領証を発行しない。

26e は締切済みの参照便。27a の検査手順を試しても契約は 26e のまま。どちらの結果も HG2 へ取り込めない。製造用の選定便がない段階で、本番接続用の起動手順、出荷コマンド、許可ファイル、提出操作は提供しない。隔離試験の記録からチップの状態を更新する入口もない。

## 共通の判定規則

汎用 chip の監査で健全性確認を否定する場合は、`integrity_finding_ids` に項目ごとの指摘 ID の配列を記載してください。各指摘には `evidence_ref` が必要です。同じ指摘が複数の項目を裏付ける場合はそれぞれに記載します。全項目が肯定なら省略できます。監査票が不完全でも Layer 0 の重大な失敗による出荷停止は維持されます。

[最終ゲート](../packages/prism-cli/prism_core/gates.py)は、保護側で検証した同一の測定結果と凍結 DAG から状態を毎回計算する。設計ごとの検証器が契約、必須検査の一覧、各検査の事実、公開ポートの値、最終 Integration を与える。検査の自己申告を受け付ける CLI は設けない。

- すべての測定ノードが G1 に依存し、最終 Integration に到達することを要求する。契約は根、Frozen の供給元は G1 に限る。設計固有の必須エッジは各検証器で別途固定する。
- この最終判定では bind の生産元と unlock の前提がともに有効な場合だけ次へ進む。上流が無効なら `Blocked`、自身の検査が失敗なら `Fail`、不足なら `Unverified`。照合対象が変われば `Stale`。独立した枝の失敗は他の枝へ伝播しない。探索中の再実行可否は [Merkle 評価](../packages/prism-cli/prism_core/merkle.py) が別に扱う。
- `Valid` のときだけ公開値のハッシュと検証キーを計算する。検証キーは独立 CI を含む測定対象に結び付け、公開ポートは同じ値なら再実行でも変えない。

[裁定規則](../packages/prism-cli/prism_core/decision.py)は最新 CI の照合、CanTapeout、本人判断の効力、提出直前の一致条件を扱う。審査した成果物が 1 件以上あり、役割の集合と各 SHA-256 がすべて一致することを要求する。対象の役割は検証器が固定する。DAC では従来どおり提出・テスト・独立 LVS の 3 ZIP が必須。

[複数 Work のテスト](../packages/prism-cli/tests/test_gates.py)は配布するセンサーの DAG と試験用の検査値で分岐と合流を確認する。実センサーの L3 測定、本人承認、製造対象の追加には使えない。

## 隔離した判定と署名

現在の [HG2 検証器](../packages/prism-cli/prism_core/hg2.py)は単一 Work の DAC に限定する。最初に次の項目を機械判定する。

1. 対象のリポジトリと ID、Epoch、設計コミット、Engine、CI、環境、Freeze、設計入力、タイル、提出ファイルの識別子を固定する。凍結範囲には契約、予算、フロアプラン、DAG、条件別の試験回路と便の選定条件を含める。現在の HG1 用の署名や Freeze だけでこの範囲を認定しない。
2. 同じ全タイル抽出と 27 条件の測定から [電気特性と収支](../packages/prism-cli/prism_core/dac_work.py)を再計算する。必須の物理検査、保護入力、独立 LVS、素子ストレス、負荷、監査、提出物を検査名と対象ハッシュで結ぶ。[Watchlist の状態](#監査と-watchlist-の照合)を検査結果から導く。失敗と未評価を分ける。公称値、コア単体の抽出、見積で補完しない。
3. 独立 CI の最新 run と attempt、対象、成功、結果ハッシュを照合する。選定した便、テンプレート、Action、ツール、PDK、公開条件、枠が現在も一致し、受付開始時刻以上かつ締切時刻未満であることを要求する。時刻は Unix 秒。阻害要因がゼロの時だけ `can_tapeout` が成立する。

`independent_lvs` の合格には、[独立 LVS の再検査](../packages/prism-cli/adapters/undine/README.ja.md#参照便の再検査)と同じ検証器を使う。検査用 ZIP、コア・タイルのマスク、設計幅、計測環境と Netgen 設定を審査対象に結び、各回の照会で ZIP 原本から再計算する。画面表示前、署名要求前、署名後、提出直前の 2 回のいずれも照合する。検査用 ZIP は内部証跡であり、提出用 ZIP やテスト ZIP に追加しない。独立 CI は同じ対象から抽出と比較をやり直す必要がある。参照用の検査結果の読込だけで合格記録を作る経路はない。

`DRC` と `antenna` の合格には、選定した PDK による[最終 GDS の検査](../packages/prism-cli/adapters/undine/README.ja.md#最終マスクの検査)が必要。検査名ごとに結果を区別し、両方で同じマスクと接続抽出を要求する。抽出結果の指紋は独立 LVS の ZIP 原本とも照合する。確認画面には再抽出時の違反数と接地出力数、技術ファイルの版と指紋を表示する。正式な検証器は対象の GDS から再測定し、同じ条件で独立 CI と比較する必要がある。

[署名処理](../packages/prism-cli/prism_runtime/hg2_review.py) は保護した登録情報をロックし、本人に判断材料と選択肢を渡す。隔離試験では Strict の登録方式を共用し、`prism.webauthn-hg2/v2` で署名の用途を分離する。登録情報、全判断材料、署名要求時刻、毎回新しい乱数、選択、理由を束ね、[WebAuthn](../packages/prism-cli/prism_runtime/webauthn.py) で本人確認を検証する。回答後の署名要求前と署名直後に現在の条件を再取得して全体を比較する。確認開始から各検査までに時刻が逆行したら中止する。再検査後も合格する別候補への交換も拒否する。trustful 用の署名経路は設けない。

| 選択 | 追加条件 | 隔離判定での効力 |
|---|---|---|
| Ship | CanTapeout | 最新の判断として記録。提出直前の再検査を許す |
| NextEpoch | CanTapeout | 次の Epoch を選択 |
| EarlyPivot | 不成立、同じ候補で再計算した上限超過の反例、未評価一覧の完全一致、理由 | 次の Epoch を選択 |
| Reject | 理由 | 差し戻し |
| Hold | なし | 保留 |

どの選択も有効な対象と HG2 専用の本人確認を要求する。HG1 のイベント、Freeze、Git、次 Epoch、提出先には書き込まない。

## 本人確認画面の境界

[Windows 画面](../tools/yubikey/hg2_dialog.py) と [双方向通信](../tools/yubikey/hg2_link.py) を隔離環境で試験できる。[起動処理](../tools/yubikey/hg2_session.py)は Windows の固定した WSL 呼出しと Gatekeeper の単発処理を接続する。任意の審査ファイルや URL を入力する機能、常駐サービス、製造先への送信機能はない。現在は隔離試験のみ。製造便の設定や本番の起動ファイルは未配備。

Windows と Gatekeeper はそれぞれ保護された起動元からリポジトリ名と数値 ID、Engine と CI の SHA、審査対象の SHA-256、共通の Python コードの SHA-256 を取得する。同じ操作を指すことを起動時に双方向で照合する。直前検査では本人判断の識別子も含める。表示前には画面と対象、原本の再確認時には検証器が取得した候補と対象を比較する。不一致や子プロセスの異常終了時は完了を通知しない。

Windows の呼出し先は専用 WSL の `prism-gate`、`/opt/prism-hg2/run` に限定する。引数は審査用の `--review` または直前検査用の `--preflight` と判断の SHA-256。直前検査の応答は画面確認用で、署名や提出許可として受け取る入口はない。照合するコード指紋は補助検査であり、読み込み前の配備版の検証、信頼した OS、保護された実行ファイルと依存関係が必要。

`Gatekeeper.record` と `hg2_link.preflight` は [保護された入力](../packages/prism-cli/prism_runtime/hg2_originals.py) を受け取る。Gatekeeper 所有の非公開ディレクトリに `submission.zip`、`test.zip`、`independent-lvs.zip`、`rationale.json`、`authorization.json` だけを置く。チップ内、シンボリックリンク、ハードリンク、他者が変更可能なファイルは拒否する。署名操作中と直前検査では、各照合の前後で原本を読み直す。

`authorization.json` は、保護側で runner を割り当てた時点の記録。審査対象のハッシュ `request_sha256`、測定の `run`、`attempt`、`runner_id` の 4 項目だけを正規 JSON に保存する。審査経路では `request_sha256` に `hg2.subject` の値を使う。測定結果や完了ジョブから後付けで作らない。独立 CI がない場合は正規の `null` に限って割当なしを表せる。割当がない状態で CI の成功を採用することはできない。割当は本人の裁定や提出許可を兼ねない。

説明は `subject_sha256`、採用理由 `selected`、却下案と理由 `alternatives`（1〜4 件）を持つ正規 JSON。各説明は改行や制御文字を含まない UTF-8 の 1,024 バイト以内とする。機械判定とは別タブに表示し、画面と署名に結び付ける。署名後の説明の変更も再審査が必要。Windows から提出原本、説明や合否を渡せる機能は設けない。

1. **対象を照合する**　Gatekeeper が登録情報をロックし、検証済みの審査材料、選択肢、本人の登録名と指紋、開始時刻、今回だけの乱数をまとめる。Windows はリポジトリ名と数値 ID を照合する。登録原本・ユーザーハンドルは確認画面に送らない。
2. **根拠を確認する**　最初のタブの冒頭で、全条件を通じた W_dac の静止電流・電力の最小残量と各発生条件、実効面積の残量、公称限定の余裕を分けて確認する。全タイルが未測定ならその旨を表示する。続けて便、Epoch、締切、生成と独立 CI の run、未解決項目、3 ノードの状態を確認する。時刻は UTC。電気特性のタブには全条件の最悪値と発生条件、配分・予備・全体の収支を表示する。Watchlist と検査のタブで失敗と未評価を区別し、提出物のタブで設計 SHA、最終 GDS、提出・テスト・独立 LVS の各 ZIP、便・枠・公開条件、審査対象などの識別子を全文で比較する。
3. **回答を確認する**　初期選択は空。差し戻しと早期再設計は理由が必須。理由は改行を含め 2,048 文字以内。「回答を確認」で選択の効力、対象、理由を固定し、「戻る」で修正できる。確認中は「中止」または Esc で終了する。確認に 10 分を超えた場合も署名を要求しない。
4. **署名対象を再計算する**　「YubiKey で記録」後、Gatekeeper は現在の審査材料を再検証する。Windows は表示に使ったデータの正規化 SHA-256、選択、理由、署名要求時刻、HG2 専用の用途から WebAuthn チャレンジを独立に計算する。外付けキーの要求と一致した場合だけ Windows セキュリティへ進む。Strict の登録を共用するため RP は `prism-hg1.invalid`。PIN は Windows セキュリティにのみ入力する。
5. **記録を確認する**　署名を検証し、審査対象が変わっていないことを確認してから最新の判断を保存する。Windows は回答・画面・審査資料と記録通知の一致、プロセスの正常終了を確認して記録ハッシュを表示する。署名後に通信が途切れたときは保存済みの可能性があるため、再試行前に記録の確認が必要。画面の成功表示だけで出荷は許可されない。

画面のハッシュは表示に用いた構造化データの識別子。画素や本人の閲覧を証明しない。Windows と Gatekeeper が同じ固定版を使い、本人が信頼する OS と保護された起動元を使用する前提が残る。確認時刻と署名要求時刻を含む記録は HG2 専用。HG1 の既存署名と登録形式は変えない。

[表示試験](../tools/yubikey/test_hg2_display.py) の Linux 部分は隔離した入力で表示内容、未評価、通信形式を検証する。Windows 部分は非表示の Tk ウィンドウと試験用の認証器を使用する。`hidden_windows_trial` に同じ試験の Linux 側 `--peer` を起動済みのパイプ付きプロセスを渡す。前提は使い捨て環境、専用 WSL、検証済みの SDK、試験用 Git。運用ブリッジに接続しない。GitHub Actions の Linux テストは Windows 画面や実機の受入を含まない。

## 早期再設計の反例

保護側が評価済みの候補について `counterexample(brief, key)` で反例を選ぶ。現在は凍結したリスク測定の上限、面積の配分・予備・全体、静止電流と静止電力の配分・全体が対象。上限と同値は合格で、単位をそろえた最悪値が上限を超える場合だけ反例になる。面積は収支と同じ切上げ値、静止電力は各条件で電流と電圧を組にして求めた値を使う。

Gatekeeper と確認画面は独立に、検査名、今回の結果、測定または収支の識別子、単位、上限、最悪値、該当条件、未評価一覧を照合する。数値の裏付けがない Fail、VETO 単独、外部資料のハッシュだけでは選べない。本人が理由を記入し署名すると次の Epoch への移行を選べる。反例の射程は検査した候補に限り、他の設計や探索領域の不成立までは示さない。

## 設計履歴と保護入力

[Git の再検査](../packages/prism-cli/prism_runtime/undine_work.py) では、HG1 申請のベースから取込までの親子関係、申請書の正確なバイト列、取込後の全変更を検査する。各変更で許すのは `workspace/cells/W_dac/design.json` だけ。マージでは提案が直前のベースの子 1 件で、取込後も提案と同じツリーであることを確かめる。後で差し戻された範囲外の変更も拒否する。

[照合規則](../packages/prism-cli/prism_core/dac_source.py) は、申請書を除いて設計を初期の未実装状態に戻したファイル一覧のハッシュを、HG1 の契約ハッシュと照合する。この復元はメモリ上で行う。`write_scope` と `protected_inputs` の合格には、同じ履歴・契約・設計・固定版・環境・測定条件を含む `source` と、それぞれの検査名を含めた証跡ハッシュが必要。提出物の Verilog、`info.yaml`、`docs/info.md` も保護入力と照合する。片方の合格だけでは Work は有効にならない。

[審査処理](../packages/prism-cli/prism_runtime/hg2_review.py) は、Pi 監査原本の選択時、表示前、署名の前後、提出直前の検査の前後に、登録をロックして配布版、現在のクリーンな Git、承認履歴と有効な Freeze から照合結果を再計算する。合格記録がゼロでも同じ検査を通す。GitHub への認証付き照会はこの検査後に限る。各回で候補の `freeze_sha256` と既存の Freeze が一致し、各合格記録が再計算結果と完全に一致する必要がある。確認画面には変更数、マージ数、保護入力数と識別子を表示する。記録単独での受理や、既存の HG1 に製造便・全タイル試験の承認を追加する処理はない。

### 製造条件を固定する新しい HG1

現在配布中の 26e 契約は参照専用。既存の承認と管理ファイルは変わらない。以下は一時 Git、架空の製造便、模擬した EDA・GitHub と試験鍵で検証した経路で、製造用の契約自体は未配布。[結合試験](../tools/yubikey/test_hg2_ceremony.py)では同じ試験鍵で HG1 と HG2 の署名を検証し、提出直前検査に合格した後でも HG1 を取り消すと旧判断を使用できないことを確認する。

1. 次の固定版で [契約の検査](../packages/prism-cli/prism_core/dac_release.py) に適合する `governance/contract.json` を配布する。製造用は `reference_only=false` とし、参照用の `tapeout_commit` を含めない。`release`（`prism.hg2-release/v1`）にはチップのリポジトリ名・ID、対象便、受付期間、規約と枠のハッシュ、テンプレート・Action・ツール・PDK の固定版、別の提出先と呼出しファイルのハッシュ、LICENSE と全タイル試験一覧のハッシュ、リスク別の単位・上限・試験一覧を含める。対象便は契約と一致させ、26e と 27a は除外する。
2. [初期化と照合](../packages/prism-cli/prism_runtime/undine_phase0.py) は配布した契約と完全一致するときだけ製造用の独立 CI 呼出しファイルを管理対象に加える。CI の SHA はプロジェクトの固定値を使う。試験一覧と提出先のワークフローは配布コードから再生成して比較する。これらを HG1 の契約ハッシュと審査資料で固定する。設計後に決まる提出物のコミットと実行番号は HG2 で検証する。
3. Gatekeeper は HG1 の承認済みベースから [測定条件](../packages/prism-cli/prism_runtime/dac_tile.py) を復元する。候補の提出先、条件、LICENSE を照合し、リポジトリ・版・環境・測定条件を含む `freeze_scope` を再計算する。候補側で値とハッシュを一緒に更新しても承認範囲は変わらない。受付の継続や枠の確保、実際の測定合格は別途確認が必要。

## 監査と Watchlist の照合

[共通の照合処理](../packages/prism-cli/prism_core/assurance.py) が、候補、再計算した統合測定、監査以外の Work 検査から `review_facts_sha256` を求める。監査を含めずに同じ入力を渡せば、審査前にもこの値を得られる。監査にはこの値と、5 軸、反証シナリオ、未確認の盲点、検査提案を含む [AuditReport](../packages/prism-cli/prism_core/analysis.py) の全文が必要。判定は次のように扱う。

- `VETO` は Work を失敗させる。拒否だけを設計不能の反例には使えない。`WARN` は警告を表示し、他の必須検査を継続する。監査本文の不足、判定と結果の矛盾、証跡の不一致は受理しない。
- Work の測定や根拠が変わると `review_stale` で停止する。外部 CI が更新されても旧監査は使えない。提出専用の検査が欠けた場合、有効な物理測定は残る。
- 審査画面には監査時と現在の測定の識別子、監査本文、各リスクに必要な検査、失敗・未評価の内訳を表示する。再測定の結果と署名対象には監査本文も含む。モデルと実行の対応は[前景監査の取得](#前景監査の取得)で確認する。

[設計別の対応表](../packages/prism-cli/prism_core/dac.py) が HG1 のリスク一覧と HG2 の必要条件を定める。各項目は必要な観測がすべて合格なら `Pass`、違反があれば `Fail`、それ以外は `Unverified`。失敗と欠落は同時に表示できる。`watch.*` の自己申告は受け付けない。全タイルの PVT と面積は測定から、対象便の適格性は有効な候補、契約、現況、受付期間から再計算する。これらの検査に合格していても CI の失効や未承認の候補は出荷できない。

ミスマッチとグリッチには別の測定が要る。凍結範囲の `risk_limits` に両検査の指標、単位、上限、条件ごとの試験回路ハッシュを指定する。全条件の非負整数の測定値を同じタイルと試験回路に照合し、最大値が上限以下の場合に合格する。最悪値と同率の条件をすべて表示する。参照用の契約にはこれらの上限や試験回路を設定していない。試験値はテスト内の仮想候補に限定し、製造用の値や測定器は未確定。

### 前景監査の取得

[取得処理](../packages/prism-cli/prism_runtime/hg2_audit.py) と [Gatekeeper](../packages/prism-cli/prism_runtime/hg2_review.py) の間のインターフェース。現在は隔離検証用で、本番の起動元は未配備。

1. 保護した取得側で `request(candidate, build, tile, receipts)` を実行する。前回の監査を除外し、Work の検査と測定を再計算する。依頼には対象のハッシュ、統合測定、検査、固定プロンプト、回答形式、Engine・CI の固定値を含める。依頼の正規 JSON は 256 KiB 以内。依頼の SHA-256 を独立に固定する。
2. [Pi の前景審査](../packages/pi-extension/README.ja.md#work-の独立監査)で Reviewer を 1 回だけ起動する。親 run を持つ実行と再試行は取込対象外。Controller のみがモデルと通信する。完了後、Controller の `prism_runtime.handoff --work-review --pi-run` に対象の絶対パスを指定し、Gatekeeper に `workflow.js`、`snapshot.json`、`state.json`、`journal.json`、`result.json` の読取権だけを渡す。別の記録、対話、Trajectory は渡さない。
3. 保護側は該当する run と 5 ファイルのハッシュ一覧のダイジェストを選び、`select_review` に固定する。Gatekeeper は Controller の UID、プロジェクト、前景完了、スクリプト、モデル設定と実際の試行、権限、依頼、プロンプト中の測定、回答と最終結果を照合する。実行に記録された唯一のエージェントセッションと、審査の試行に記録されたセッションの一致も確認する。Reviewer のベンダーは設定した Architect、Builder のいずれとも異なる必要がある。未知のベンダー、ツール使用、追加試行、追加の実行記録があれば停止する。
4. 照合に成功した場合だけ、本人の保護領域で選択したパスとハッシュの組を置き換える。返った検査結果を同じ候補の独立 CI の比較対象に含める。署名と提出直前の計 5 回の再検査では、毎回、選択と原本を読み直す。監査のモデル・セッション・run・依頼・原本の識別子は独立 CI の比較と署名の対象。実行記録の差替え、読取不能、選択更新の中断でも停止する。

この照合は、信頼済み Controller が記録した実行と、選択した監査の一致を確認する。Controller や OS の侵害、モデル提供者の内部での振替は検出できない。別の run が存在しないことや、選択された run が全履歴中で最新であることも保証しない。審査票から署名や出荷権限を発行する処理はない。

## DAC の依存判定

[DAC の判定](../packages/prism-cli/prism_core/dac_gates.py)は、HG2 のたびに凍結対象の [DAG](../packages/prism-cli/prism_runtime/templates/dac/dag.yaml) をコンパイルする。契約ポート、L3 の書込先、HG1 の Frozen 条件、予算の入力、統合の解除条件がすべて揃っていることを要求する。HG1 と同じ収支・配置検査を適用し、候補の Epoch、割当、領域、ダイ寸法、電流と電力の換算を照合する。

[固定入力の検査](../packages/prism-cli/prism_runtime/dac_tile.py)は、配布された電気仕様と [測定アダプタ](../packages/prism-cli/adapters/undine/dac_rc.py) から 27 条件の試験回路を再生成する。53 端子の名前と向き、負荷と刺激を固定し、ドライバ幅に依存する DUT を外部の抽出回路として接続する。個々の試験回路本文の SHA-256 を条件と対にして凍結範囲に含める。測定の完了順は任意。別条件のデッキや単体コアのデッキの転用は拒否する。

| ノード | 有効になる条件 | 下流で照合するもの |
|---|---|---|
| `W_dac` | 同一候補・有効な Freeze・最新の独立 CI が一致し、保護入力、回路、負荷・電源、素子ストレス、監査、物理検査、全タイル測定、予算に欠落と違反がない | 面積・最悪収支の `budget` と条件別の電圧特性の `voltage` |
| `A_budget_check` | 有効な Work から得た実測と凍結した全体予算が一致し、超過なし | `W_dac.budget` と `C_budget.total` を照合し、統合を解除 |
| `I_dac` | 有効な Work、成立した予算検査、同じタイルの測定結果が揃う | `W_dac.voltage` に結び付いた統合状態 |

`nodes` の状態は有効な `Valid`、直接の失敗 `Fail`、未検証 `Unverified`、失効 `Stale`、上流待ち `Blocked` のいずれか。数値上の予算内外は原因調査のため常に測定結果から報告する。たとえば DRC 違反では `budget.status=Pass` でも、Work は失敗し、予算ゲートと統合は停止する。有効なノードだけに入出力ポートのハッシュと `verification_key` を表示する。公開値が同じならポートは変わらず、再実行した CI には新しい検証キーが必要になる。状態の保存や正式な昇格の発行は行わない。

便の期限切れだけで物理検査を取り消さない。便の条件変更や CI の失効はノードを無効にする。提出物、ライセンス、公式検査、Watchlist の未完了は `CanTapeout` を止める。参照便は有効なポートを出さない。

## 提出データの再測定

[再測定処理](../packages/prism-cli/prism_runtime/tt_inspect.py) の `recheck_submission` は信頼済みの呼出し元から提出 ZIP のバイト列、候補、凍結契約、ツールの場所を受け取る。参照 ZIP、保存済みのレポート、ZIP 内のプログラムは実行に使わない。生成元の記録と全ファイルの照合後、候補の GDS から OASIS とテスト ZIP を再生成し、両形式の検査、Magic の再抽出、Yosys の端子検査を新しい作業場所で行う。戻り値は観測結果だけ。対応するのは固定した 26e 互換の Action、ツール、Action 用 PDK の組合せ。参照用の実行例と必要な環境は[再検査の手順](../packages/prism-cli/adapters/undine/README.ja.md#参照便の再検査)を参照。

[HG2 の判定](../packages/prism-cli/prism_core/dac_submission.py) で `precheck` の合格を認めるには、同じ GDS と OASIS について全検査の名称と順番、形状・ラベル・境界の一致、6 層のクリア領域が必要。LEF、Verilog、`info.yaml`、DEF、変換器、検査環境の識別子も照合する。全タイル測定があるときは、両形式の金属 4 層の占有面積が Work の収支で使った同じ層の値と 1 nm² でも違えば停止する。これは未充填の DAC タイルの照合で、フィル後の全体密度を代替しない。

検査の成否は毎回新しい XML から読み取る。参照検査の `tt-inspect` では所要時間を含む XML 原本とその指紋も診断用に保存する。独立再測定との比較には、検査名、入力、測定結果を正規化した指紋を使う。参照検査の JSON から合格記録を発行する経路はない。正式運用では保護された取得処理と独立 CI が別々に再測定し、結果を照合する必要がある。署名画面はこの検証済みの入力を前提とする。26e と 27a プレビューは契約の参照フラグだけを変更しても出荷できない。

## 提出元と設計の対応

チップの Git では HG1 後に設計ファイル 1 個だけを書き換えられる。提出用の GDS、LEF、LICENSE、生成ワークフローを置くため、同じ所有者の別の非公開リポジトリを使用する。チップの作業範囲に提出用のファイルを追加しない。

| 対象 | 固定するもの | 再検査の基準 |
|---|---|---|
| 設計 | チップの `repo`、`repo_id`、`head` | 承認台帳、設計履歴、Work、独立 CI |
| 提出先の設定 | `target.submission` の `repo`、`repo_id`、`caller_sha256` | 製造便を含む HG1 の適用範囲と固定版の呼出しファイル |
| 提出物の生成 | `artifact_head`、`artifact_run`、ZIP の識別子 | 提出元の main、生成ジョブ、成果物、ZIP 内の生成記録 |

[生成元の確認](../packages/prism-cli/prism_runtime/tt_origin.py) は、`custom_gds` に合格記録がある場合に行う。候補に結び付いた ZIP から GDS、LEF、Verilog、`info.yaml`、`docs/info.md`、LICENSE の 6 ファイルを取り出し、配布版から手動起動専用の `.github/workflows/gds.yaml` を再生成する。提出用の呼出しファイルと [参照用](../packages/prism-cli/adapters/undine/README.ja.md#参照便の提出準備と生成元照合) は名称とハッシュが異なる。参照用の成果物や保存した照合レポートをそのまま合格扱いにできない。

[GitHub の照合規則](../packages/prism-cli/prism_core/tt_origin.py) は、7 ファイルから全 blob とディレクトリの Git オブジェクト ID を再計算する。非公開の main、コミット、全ツリーとモード、同じ提出 SHA で最新の手動 run の初回試行、生成と事前検査のジョブ、未失効の成果物 1 件のサイズ・SHA-256・所属を確認する。各回で読み取りを 2 周し、最後にリポジトリと main を再確認する。結果は `origin_audit` として独立検査と比較され、署名する確認画面にも表示される。欠落、不一致、失効、再実行、照会失敗は停止理由になる。

この処理が照合するのは提出物を作った run。チップ側での独立再測定は別途必要。[参照リハーサル](#参照リハーサル)で GitHub Actions を使用する。製造用の HG2 受入と公開操作は未実施。提出元の登録、機器の認証、実運用向けの識別情報の選定は自動で行わない。

## 独立再測定の照合

[必須検査の定義](../packages/prism-cli/prism_core/hg2.py) は、順序を含む必須検査、測定から導くノード、Watchlist の消込条件を一つの一覧にする。Gatekeeper は一覧の SHA-256 を凍結範囲と検査結果に含める。検査名や消込条件が変わると、旧対象の承認範囲・監査・CI 結果は新対象に一致しない。既存の HG1 台帳には書き込まない。

[照合器](../packages/prism-cli/prism_runtime/hg2_ci.py) はチップ側の GitHub を読み取る。独立 CI の記録が提示された場合、表示前、本人の回答後、署名後、提出直前の 2 回に毎回実行する。認証は GitHub CLI に任せる。照会失敗や差異があればその操作を中止し、古い成功には戻らない。記録がない審査は `ci_missing` で出荷を止めたまま保留できる。

1. 登録者、凍結範囲、ローカル origin、非公開の設計リポジトリの ID と main を検査する。設計 SHA の `.github/workflows/prism-hg2.yml` の内容と blob ID を、CI の完全な SHA から生成した呼出しファイルと照合する。
2. 同じ設計 SHA の全状態の run から最大の実行番号を選ぶ。取得が 100 件を超える場合、件数が合わない場合、番号が重複する場合は停止する。最新が待機中、失敗、取消でも、過去の成功を採らない。[run と試行](https://docs.github.com/en/rest/actions/workflow-runs#get-a-workflow-run-attempt) の双方で手動起動、同じリポジトリと main、成功、固定した再利用ワークフロー 1 件を確認する。生成 run の再試行は独立測定に使えない。
3. [試行別ジョブ](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt) は指定 runner 上の再測定と受領証の照合の 2 件だけを許す。[照合規則](../packages/prism-cli/prism_core/hg2_ci.py) が保護した割当と照会した run・試行・runner ID を突き合わせる。測定ジョブには `self-hosted` と `prism-undine-ephemeral-v1`、受領証ジョブには `ubuntu-24.04` の固定ラベルを要求する。審査対象・検査結果・run・試行・runner ID から実行記録の指紋を作り、受領証のジョブ名全体を再計算する。両ジョブと必須ステップの成功が必要。参照試験と審査用で実行記録と受領証の用途を分ける。実行番号・ワークフロー・ジョブ・runner の ID と実行記録の指紋は `live.ci.audit` として表示、署名、ノードの検証キーに含める。
4. 以上を各回で 2 周し、最後にリポジトリと main を再確認する。Gatekeeper は提示された CI 記録を GitHub の受領証と照合する。受領証の不一致は操作を停止する。受領証を確認できても、手元の測定と証跡から再計算した指紋と異なれば `ci_mismatch` とし、Ship を許可しない。この場合も Hold には署名が必要。

各回の二重照会中に限り、完全な SHA に固定した Git の commit・tree と呼出しファイルを 1 回ずつ取得する。ブランチ、run、attempt、ジョブ、成果物、有効期限はキャッシュしない。次の署名段階や直前検査には一切持ち越さない。GitHub API の真正性と VM の使い捨ては外部の信頼条件として残る。

## 参照リハーサル

[独立再測定](../packages/prism-cli/prism_runtime/hg2_measure.py) は設計と原本から再生成し、実測した `archive_replay`、`independent_lvs`、`precheck`、`test`、`DRC`、`antenna` の 6 件だけを返す。参照用の発行側も同じ判定処理を使う。参照依頼は必須一覧と再測定する検査の組を固定する。検査結果の `projection.receipts` に実測結果、`projection.missing` に未検証の検査と未成立のノードを記録する。たとえば独立 LVS が成功しても `LVS`、`PEX`、`density` や統合の合格は導かない。保存済み証跡だけから発行する入口はない。正式な L3、製造便と本人判断は別条件。

[26e 試験経路](../packages/prism-cli/prism_runtime/hg2_rehearsal.py) は本番とは別の依頼形式で、HG1 台帳にアクセスしない。[専用 VM の供給手順](runner-qualification.ja.md#hg2-参照用の供給)で、生成した提出物と独立測定を別々の実行に結合する。資格確認、本人による LICENSE 指定と外部実行許可の前に登録・送信しない。

1. `eleva4890/prism-dac4-tt-rehearsal` で [参照提出物](../packages/prism-cli/adapters/undine/README.ja.md#参照便の提出準備と生成元照合)を生成する。`eleva4890/prism-dac4-hg2-rehearsal` の main に `hg2_ci.caller(ci_sha, rehearsal=True)` で生成した手動ワークフローを固定する。CI は Engine の子孫で、[テンプレート](../packages/prism-cli/prism_runtime/templates/prism-hg2.yml.in)に Engine の完全な SHA を埋めた再利用ワークフローを含む。
2. 保護側で [依頼](../packages/prism-cli/prism_core/dac_rehearsal.py)を作る。検査一覧の指紋を持つ `prism.dac-reference-request/v2` を使う。両リポジトリの ID と HEAD、版、生成 run、LICENSE と ZIP の固定値、設計原本と 3 ZIP の SHA-256 を検証し、`request_files` で原本と正規 `request.json` を用意する。手動入力は依頼の SHA-256 だけ。別 run の初回だけを認め、`authorization.json` に `request_sha256`、`run`、`attempt`、`runner_id` を保護側で記録する。
3. 使い捨て VM の `/opt/prism/hg2/` に読取専用の `input/`、固定版 `engine/`、インストール済み `venv/`、`tt/`、`pdk/`、`klayout.deb` を配備する。runner 名は `prism-hg2-<run>`。チップ側コードの実行や鍵の引渡しは不要。結果の指紋に測定値、両ストリームの検査、未達、使用ツールを含め、実行時間を含む XML は含めない。依頼、結果、run、試行、runner ID に結び付けた受領証を別ジョブで確認する。
4. Gatekeeper の `verify` は保護した原本から独立に再実行し、生成側の全 7 ファイルと最新の成果物、測定側の呼出し元、最新 run・試行、ジョブ、実行記録を照合する。参照便は一致しても `can_tapeout=false`。実運用の HG1 用 PR ワークフロー、チップの管理ファイル、既存承認は変更しない。

## 提出 ZIP の照合

[ZIP 検査](../packages/prism-cli/prism_runtime/tt_archive.py) は参照検査と HG2 で同じ `custom_gds` 形式を使う。審査表示前、本人の回答後から鍵の呼び出しまでの間、署名直後、提出直前の再検査で、渡された変更不能なバイト列の SHA-256 と ZIP 内の全 9 ファイルを照合する。GDS、OASIS、LEF、Verilog、`info.yaml`、説明書、ライセンスの各ハッシュ、生成元情報の提出用リポジトリ・`artifact_head`・`artifact_run`、PDK 名を確認する。独立再測定には生成元と異なる run を要求する。生成元の再試行も独立再測定には使えず、同じ run なら `ci_mismatch` でポートを失効させる。テストの実行証跡は ZIP 外の独立した確認項目。生成元情報だけで GitHub 上の真正性は立証できない。Verilog、説明書、`info.yaml` は配布版の保護入力とも比較する。`custom_gds`、`precheck`、`archive_replay` のいずれかの合格を含む審査には ZIP 原本が必要。

[テスト ZIP](../packages/prism-cli/adapters/undine/README.ja.md#テスト-zip) も同じ各時点で照合する。受け取った不変のバイト列に対し、`files.test` との一致と、配布版・凍結契約・候補の 6 ファイルからの再生成結果との完全一致を要求する。テスト用のプログラムを外部 ZIP から実行しない。

`test` 合格には、候補のテスト ZIP と Verilog に対応する Yosys の端子・セル・SAT の観測値と、その正規化ハッシュが必要。[端子検査](../packages/prism-cli/prism_core/dac_test.py) の結果と、全タイルの既存の 27 条件の測定から再計算した電気検査結果を `test_audit` で区別する。片方の成功で他方を補えない。実行元の真正性は信頼済み取得処理の責務で、参照検査の JSON を証跡として取り込めない。

各 ZIP の検査が合格済みなら、対応するバイト列なしでの審査は拒否する。再検査が未完了なら出荷は選べず、保留や差し戻しができる。参照資料を書き換えて本番審査へ持ち込む経路はない。

## 最新の判断と提出直前の検査

[隔離試験](../tools/yubikey/test_hg2_ceremony.py) は一時 Git、試験用の本人登録、仮想の受付便を使い、次の 2 段階を試す。

1. `ceremony` は本人登録のロック中に確認と再検証を完了し、登録ディレクトリ直下の専用領域 `hg2/current.json` に最新の判断を 1 件だけ保管する。内容は判断材料のハッシュ、署名対象の要求、回答、WebAuthn 応答。権限はディレクトリ 0700、ファイル 0600。画面側に返すのは選択、効力、識別用のハッシュなど。署名直後の `can_ship` は常に偽。別の判断が成立すると前の判断は使えなくなる。書込みが中断して `pending.json` が残れば停止する。新しい署名と再検証の成功で置換をやり直せる。
2. `preflight` は本人登録をロックして、指定した判断の SHA-256 と最新記録の一致を確認する。現在の審査材料を信頼済みの取得処理で作り直し、署名と本人登録を再検証する。提出 ZIP、テスト ZIP、独立 LVS の検査用 ZIP についてバイト列そのものから SHA-256 を計算する。その後もう一度、全審査材料・受付期間・最新記録を照合する。署名要求より前の時刻、検査中の時刻逆行、別の成功済み CI への差替え、本人登録や枠の変更、提出物の 1 バイトの差でも停止する。

`can_ship` が真になるのは、有効な最新の Ship、再計算した CanTapeout、本人署名、変化のない対象、提出物の一致がすべて成立した検査時点だけ。結果 JSON を許可証として再利用する経路はない。検査と外部送信を一体で扱う実装は未接続。署名応答はローカルの私有領域の外へ持ち出さない。ホストとその所有者を信頼し、旧バックアップ復元の検出や外部台帳は導入しない。

## 本番化の前提と検証範囲

`refresh` は信頼済み検証器からの入力境界。[双方向通信](../tools/yubikey/hg2_link.py) の保護側から呼び出す。現在、全入力を組み合わせる取得処理は[裁定試験](../tools/yubikey/test_hg2_ceremony.py)と[表示試験](../tools/yubikey/test_hg2_display.py)だけ。実運用には、製造用契約を含む固定版での新しい HG1 と、物理検査・Work・統合の受領証、GitHub の独立再測定の発行元、公式の受付・枠・公開条件を個別に検証する取得処理が必要。検査結果の自己申告やチップ内の JSON はこの境界を満たさない。さらに審査対象と両側の実行ファイルの固定・保護配備、検査したバイト列と送信対象の同一性を維持する連携、実機受入が必要となる。

[Lean](../formal/hg2/HG2.lean) は任意の長さの上流一覧について全件有効であること、任意の長さの成果物一覧について役割一致・空集合の拒否・全件一致が必要であることを証明する。Python とは長さ 0〜5 の 252 通りを照合する。配線の正しさ、検査項目の選定、役割からハッシュへの対応は証明の入力であり、実装試験で確認する。

承認対象は設計 HEAD、HG1 の Freeze、承認範囲の 3 つの識別子で表す。表示前、署名の前後、提出直前検査の前後の 5 回すべてで同じ対象に一致することを出荷の必要条件として証明する。3 項目それぞれの一致・不一致を 5 時点で独立に変えた 32,768 通りについて、Python の `hg2.active` と `decision.release` を組み合わせた結果と照合する。照会回数と途中停止は[結合試験](../tools/yubikey/test_hg2_ceremony.py)で別に検証する。5 回の観測の間に起きて元に戻った変化までは保証しない。

個別の証明では候補の有効性、Work・予算・統合の個別判定、ほかの阻害要因の有無、本人確認、反例の有効性、判断の有効性、提出 ZIP、テスト ZIP、独立 LVS の検査用 ZIP それぞれの一致を入力として、上流無効時の停止、Ship と提出直前合格の必要十分条件、未署名時の拒否、Early Pivot の条件と効力、阻害要因・失効・差替えがあるときの出荷拒否を証明する。[照合処理](../formal/hg2/check.py) は未知の操作を含む 6 選択 × 8 通りの裁定、判断の有効性と 3 つの ZIP の一致を独立に変えた 768 通りの最終検査、監査の鮮度・判定・0〜6 件のリスクの状態を組み合わせた 2,032 通り、32 通りの DAC ゲートの組合せ、32 通りの参照指定と対象便、生成・再測定の run ID の上下限、最新性、成功、対象の一致、結果と実行記録の一致、保護した割当との一致を組み合わせた 128 通り、反例の上限・最悪値・失敗状態の 50 通りを Python と照合する。確認済みの候補と未評価範囲が一致するという入力の下で、EarlyPivot による移行には未達、数値の厳密な上限超過、JSON 整数範囲内の最悪値、本人確認が必要なことも証明する。Lean は任意の長さのリスク一覧について、出荷には最新の PASS または WARN と、空でなく全件合格した一覧が必要であることを証明する。任意の自然数の ID に対し、同じ run を両方に使った場合、または割当が一致しない場合に、このゲート列から出荷できないことも証明する。参照専用、契約と対象便の不一致、26e と 27a の除外に該当するときも出荷できない。暗号・実機、時刻、API、測定値、各入力の検証器や証跡の真正性は証明範囲外。[Core の回帰試験](../packages/prism-cli/tests_legacy/test_hg2.py)は仮想の受付便をメモリ内に用意する。実在の便の適格性を示す材料には使えない。

## 汎用チップ（`chip/v1`）の Strict YubiKey 二段階 HG2 署名手順

`hg2-decision --mode chip` の Strict YubiKey モードでは、チャレンジ発行と署名検証の間で `issued_at` がずれないよう、単回消費・有効期限付きの二段階手順を使います。

1. **チャレンジ発行**: `prism hg2-decision --mode chip --prepare-challenge <DECISION> --confirm-subject <subject_sha256> [--ttl-sec 300] ... --json` を実行し、Personal 台帳に固定票を保存して `challenge_sha256` を取得する。
2. **YubiKey 署名**: 取得した `challenge_sha256` に対してハードウェア YubiKey で WebAuthn アサーションを生成する。
3. **裁定記録**: `prism hg2-decision --mode chip --decision <DECISION> --confirm-subject <subject_sha256> --challenge-sha256 <challenge_sha256> --webauthn-assertion <assertion.json> ... --json` を実行する。期限切れ・再利用（リプレイ）・対象改変はすべて fail-closed で拒否される。

独立監査が BLOCK の場合、Waiver 未設定の P1 を含めて差戻し資料を作成できます。未設定の P1 が残る限り、監査への異議申立てでもテープアウトできません。提出に進む場合は引き続き各 P1 に有効な Waiver が必要です。

## 決定論的義務再取得と検証境界（`verification_boundary`）

`design_contract` 案件では、`prism hg2-layer0` に `--artifacts-dir` と併せて任意の `--prior-holds <file>` および `--reacquire-out <file>` を指定できます（いずれもチップ外の通常ファイル限定。`--reacquire-out` は入力ファイル・ハードリンク・シンボリックリンク・`--artifacts-dir` / `--amendments-folder` 配下への上書きを拒否し、`--prior-holds` は FIFO を非ブロッキングで拒否します）。出力（`prism.obligation-reacquisition/v1`、一時ファイル経由で権限 `0600` の原子的置換）には `freeze_verified`、`results`、および `--prior-holds` 指定時の `transitions`、`next_results`、`unresolved_finding_ids`、`released_hold_ids` が記録されます。

- 過去の `prism.obligation-reacquisition/v1` を連鎖入力する場合、`frozen_commit`・`plan_sha256` の一致と `set(next_results) == set(results)` を必須照合します。
- 所見に起因する `hold` は `unresolved_finding_ids` として引き継がれ、同一 `archive_manifest_sha256` のまま再実行しても自動解除されません。解除には新しいアーカイブの再測定、または `prism.obligation-hold-input/v1` 封筒での明示的な `resolved_finding_ids` が必要です。
- 未凍結の dry-run（`freeze_verified: false`）では `released_hold_ids` は常に空です。

また、`hg1-dossier` / `hg2-dossier` の審査書および `chip_audit` 依頼には、ハッシュ束縛付きの `verification_boundary`（`prism.verification-boundary/v1`）が含まれます。これにより、アーカイブおよびヘッダ照合を伴う完了済みの決定論的数値判定（`closed` / `failed`）と、`unassessed_or_excluded`（未完了／未検証の数値義務、コーナー別内点欠落、除外境界、端点正当化軸、有効な理想化、構造限定義務、未紐付け義務）が分離されます。`chip_audit` の `compact_facts` では `layer0.review_evidence.design_contract` を参照する軽量表現に圧縮し、`original_verification_boundary_sha256` を保持します。
