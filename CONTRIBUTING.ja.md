[English](CONTRIBUTING.md) · **日本語**

# PRISM 本体の保守

[利用者向け入口](README.ja.md) · [AI 作業規約](AGENTS.md) · [配布](#release)

## 正本の分担

| 判断したいこと | 変更・確認する場所 |
|---|---|
| 目標と実装の境界 | 今後の実装順と受入条件は [ロードマップ](docs/roadmap.ja.md)、現在使える範囲は [README の到達点](README.ja.md#現行版の到達点) に集約。個別の受入結果・引継ぎ・レビュー依頼は対象 SHA とともに PR またはチップ外の記録へ。過去の手順は Git 履歴を参照 |
| 契約と判定 | 仕様原文 → [宣言テンプレート](packages/prism-cli/prism_runtime/templates)・[測定入力](packages/prism-cli/adapters/undine/fixtures) → [Core](packages/prism-cli/prism_core)。[Stage 0 原文](docs/Stage0.md)のバイト列は契約の `source_sha256` に結合。Stage 1 原文は外部入力 |
| 操作と出力 | [CLI 定義](packages/prism-cli/prism_runtime/cli.py)と[コマンドハンドラー](packages/prism-cli/prism_runtime/cli_handlers) → [早見表](packages/prism-cli/README.ja.md#コマンド早見表)。[生成器](packages/prism-cli/prism_runtime/scaffold.py)と[拡張](packages/pi-extension/index.ts) → [Pi 入口](packages/pi-extension/README.ja.md#workflow-の選択)。生成されたチップ側の規約・caller を手直ししない |
| 権限と証明 | [Lean](formal/hg1/HG1.lean) → [配布表](packages/prism-cli/prism_core/_hg1_table.py) → [判定](packages/prism-cli/prism_core/hg1.py)。表の手編集は禁止。[Personal](docs/personal.ja.md) はモードと効力、[HG1](docs/undine-hg1.ja.md) は実行順、[YubiKey](docs/yubikey-hg1.ja.md) は Strict と台帳の確認、[trustful](docs/trustful-hg1.ja.md) は端末鍵の操作を担当 |
| 配布・検証 | [Bootstrap](BOOTSTRAP.ja.md) に engine と CI の固定値を一度だけ記載。検査の条件と実行順は [本体回帰](.github/workflows/regression.yml)、チップ側の固定対象は [Release](#release) を参照 |

仕様と動作の食い違いは、対象 SHA・再現入力・実測結果・未確認の範囲を記録する。判定を通すために契約や履歴を書き換えない。

## 変更箇所とテスト

`tools/`、`ci/`、`formal/` は本体ルート基準。その他の Python のパスは [packages/prism-cli](packages/prism-cli)、TypeScript は [packages/pi-extension](packages/pi-extension) 基準。テスト名は各パッケージの `tests/` 内。まず対象行を確認し、境界をまたぐ変更では両側を試験する。

| 変更 | 実装・設定の参照元 | 主なテスト | 利用者向け文書 |
|---|---|---|---|
| DAG・失効・配置・開発計画 | `prism_core/{dag,merkle,chip_dag,graph_compiler,floorplan,plan,work_contract,canonical}.py`、`prism_runtime/{oracle_runner,oracle_sandbox,oracle_receipts,oracle_artifacts,oracle_tree}.py`、[宣言テンプレート](packages/prism-cli/prism_runtime/templates) | `test_dag.py`、`test_merkle.py`、`test_chip_dag.py`、`test_graph_compiler.py`、`test_plan.py`、`test_work_contract.py`、`test_oracle_runner.py`、`test_oracle_tree_scc.py`、`test_oracle_split.py`、`test_atomic.py` | [CLI](packages/prism-cli/README.ja.md) |
| 測定・単体判定 | [Mock](packages/prism-cli/adapters/mock)、`prism_core/atomic.py`、`prism_runtime/{gate,git_snapshot}.py` | `test_atomic.py`、`test_architecture.py` | [Atomic Gate](packages/prism-cli/examples/atomic/README.ja.md) |
| M9 統合受入 | [A 層の実行](tools/yubikey/e2e.py)・[実行記録](packages/prism-cli/tests_legacy/e2e_record.py)・[B 層の実測](packages/prism-cli/tests_legacy/e2e_measured.py) | `test_e2e_minimal.py`、[本体回帰](.github/workflows/regression.yml) | [M9 手順](docs/e2e.ja.md) |
| M8 世代分離・汎用 Epoch 2 | `prism_core/{epoch,chip_epoch,knowledge}.py`、`prism_runtime/{epoch,epoch_transition,hg2_review,verification_release}.py` | `test_epoch.py`、`test_chip_epoch2.py`、[試験鍵](tools/yubikey/test_hg2_ceremony.py) | [Macro Loop](docs/epoch.ja.md) |
| M4〜M6 参照回路 | `prism_core/{buffer_bank,bank_gates,bank_ci,meso}.py`、`prism_runtime/{buffer_bank,bank_trial,bank_acceptance,bank_ci}.py`、`adapters/undine/buffer.py`、`functions/{bank,buffer-batch,batch-host}.mjs` | `test_bank.py`、`bank-live.mjs` | [参照回路](docs/buffer-bank.ja.md) |
| 収支・Level 1 ECO | `prism_core/{budget,compute_budget,merkle}.py`、`prism_runtime/{audit,eco,search,ci}.py`、[budget.yaml](packages/prism-cli/prism_runtime/templates/budget.yaml) | `test_budget.py`、`test_compute_budget_feature.py`、`test_eco.py`、`host.mjs` | [Budget Audit](packages/prism-cli/examples/atomic/BUDGET.ja.md) |
| 初期化・診断・配布 | `prism_runtime/{scaffold,documents,doctor,release,toolchain_runner,chip_eda_runner}.py`、`prism_core/toolchain.py`、`toolchains/recipes/`、`tools/worker/{provision-toolchain.sh,build-eda-runner.sh,eda-runner.Dockerfile}`、`ci/chip_runner.py`、[CLI 定義](packages/prism-cli/prism_runtime/cli.py) | `test_setup.py`、`test_cli_split.py`、`test_chip_mode.py`、`test_toolchain.py`、`test_chip_eda_runner.py`、`test_docs.py` | [Bootstrap](BOOTSTRAP.ja.md)・[ツールチェーン](docs/toolchain.ja.md)・CLI |
| 探索・試行 | `prism_core/search.py`、`prism_runtime/{search,trials}.py`、`functions/{parallel,structuredSubagent,prismRefineBlock,chipRefineBlock,mockRefineBlock}.ts` | `test_search.py`、`parallel.test.mjs`、`frontier.test.mjs`、`batch-host.mjs`、`host.mjs` | CLI・[Pi](packages/pi-extension/README.ja.md) |
| 審査・知見・表示 | `prism_core/{analysis,review,knowledge}.py`、`prism_runtime/{reviews,brief}.py` | `test_reviews.py`、`workflows.test.mjs` | CLI・Pi |
| ロール・権限・入口 | [index.ts](packages/pi-extension/index.ts)、`roles/`、`hooks/`、`functions/`（`preHg1{Repair,Consensus}.ts` など）、`start.sh` | `roles.test.mjs`、`workflows.test.mjs`、`preHg1.test.mjs`、`prehg1_split.test.mjs`、`chipRefineBlock.test.mjs`、`workflow_split.test.mjs`、`e2e_resume_chip.test.mjs`、`host.mjs` | Pi |
| 反映・GitHub・CI | `prism_runtime/{authority,receipts,work_pr,github,ci,tt_chip,tt_xml}.py`、`prism_core/{repo_identity,tt_shuttle,tt_evidence,evidence_types}.py`、`adapters/gds_reader.py`、[Workflow 原本](packages/prism-cli/prism_runtime/templates/prism-gate.yml.in) | `test_work_pr.py`、`test_ci.py`、`test_recovery.py`、`test_tt_chip.py`、`test_tt_boundary_and_types.py` | [Work PR](docs/work-pr.ja.md) |
| EDA runner の資格試験と供給 | [使い捨て VM](ci/undine)、[Stage 0 の供給判定](ci/undine/stage0.py) | [登録・通信・照合の単体試験](ci/undine/test_runner.py) | [運用手順](docs/runner-qualification.ja.md) |
| 参照バッファの独立 VM | [固定ディスク](ci/undine/bank_image.py)・[依頼と供給](ci/undine/bank_runner.py)・[フック](ci/undine/bank_guest.py)・`ci/undine/{offline,netcheck,hg2_runner,hg2_image}.py` | [割当・役割・検査結果の分離](ci/undine/test_bank_runner.py)・[共通経路](ci/undine/test_hg2_runner.py) | [独立 CI](docs/buffer-bank.ja.md#独立-ci) |
| 参照 DAC の独立 VM | [組立](ci/undine/hg2_image.py)・[依頼](ci/undine/hg2_request.py)・[供給](ci/undine/hg2_runner.py)・[フック](ci/undine/hg2_guest.py) | [登録前検査と停止条件](ci/undine/test_hg2_runner.py) | [専用 VM](docs/runner-qualification.ja.md#hg2-参照用の供給) |
| Personal Freeze 後の DAC Work | `prism_core/{dac_work,dac_source,attestation}.py`、`prism_runtime/{undine_work,native_evidence,ci}.py`、`adapters/undine/{dac,native}.py` | `test_undine_work.py`、`test_undine_ci.py` | [Work と再測定](docs/undine-work.ja.md) |
| Undine HG1・人間裁定 | `prism_runtime/{undine_ci,approval,intake,handoff,personal}.py`、`prism_core/attestation.py`、`functions/prismSkeletonGate.ts`、[UID 試験](ci/uid_handoff.py) | `test_undine_ci.py`、`workflows.test.mjs`、`test_hg1_intake.py` | [専用 runner と署名](docs/undine-hg1.ja.md) |
| 署名後の別 SHA 照合器 | `tools/hg1_postmerge/{build.py,entry.py,run.sh.in}`、`prism_runtime/{approval,observe}.py` | `test_undine_ci.py`、`test_hg1_policy.py`、隔離専用 [integration.py](tools/hg1_postmerge/integration.py) | [信頼範囲と配備手順](docs/undine-hg1.ja.md#署名済みの固定版と別に照合器を配備する場合) |
| 非本番の YubiKey 実機テスト | `tools/yubikey/{prepare,windows,probe}.py`（配布用 CLI の外） | `tools/yubikey/test_probe.py`、Windows の `--check` | [機器と検証環境の確認](docs/yubikey-probe.ja.md) |
| HG1 の Windows 確認、裁定、失効 | `tools/yubikey/{confirm,bridge}.py`、`prism_runtime/{confirmation,webauthn,intake,personal,approval,cli}.py`、`prism_core/attestation.py` | `tools/yubikey/test_hg1.py`、`tools/yubikey/test_interop.py`、`test_undine_ci.py`、`test_undine_work.py` | [YubiKey 連携](docs/yubikey-hg1.ja.md) |
| trustful の登録・端末署名・取消 | `prism_runtime/{trustful,confirmation,personal,cli}.py`、`prism_core/{hg1,attestation}.py` | `test_trustful.py`、`test_hg1_policy.py` | [trustful の端末操作](docs/trustful-hg1.ja.md) |
| Worker 隔離と Gatekeeper | [Worker](packages/pi-extension/worker.mjs)、[隔離検査](packages/pi-extension/isolation.mjs)、[起動診断](packages/pi-extension/worker-check.mjs)、`functions/{worker,docker}.ts`、`tools/worker`、`prism_runtime/gate_card.py` | `worker.test.mjs`、`worker-fixture.mjs`、`test_gate_card.py`、`test_undine_work.py`、`test_dashboard.py`、`host.mjs`、`live.mjs`（実推論は明示依頼時のみ） | [Worker 導入・試験](docs/worker-isolation.ja.md) |
| HG1 の隔離 Git での実機受入 | `tools/yubikey/{prepare,acceptance,acceptance_windows,confirm}.py`、`tests_legacy/test_undine_ci.py` | `tools/yubikey/test_acceptance.py`、受入ランチャーの `--check` | [実機受入手順](docs/yubikey-acceptance.ja.md) |
| HG1 権限の証明と実装照合 | [Lean](formal/hg1/HG1.lean)、`prism_core/{hg1,_hg1_table}.py`、`prism_runtime/{personal,approval,confirmation,trustful,undine_work}.py` | [証明検査](formal/hg1/check.py)、`test_hg1_policy.py`、`test_undine_ci.py`、`test_undine_work.py` | [証明範囲と入口](docs/hg1-proof.ja.md) |
| 予算の証明と実装照合 | [Lean](formal/budget/Budget.lean)、`prism_core/{budget,dac_work,atomic}.py` | [証明検査](formal/budget/check.py)、`test_budget.py`、`test_eco.py` | [証明範囲](docs/budget-proof.ja.md) |
| DAG の証明と実装照合 | [Lean](formal/dag/Dag.lean)、`prism_core/{dag,merkle}.py` | [証明検査](formal/dag/check.py)、`test_dag.py`、`test_merkle.py` | [証明範囲](docs/dag-proof.ja.md) |
| 開発ダッシュボード | `prism_runtime/{dashboard,dashboard_view,dashboard_progress,dashboard_documents}.py`, `tools/dashboard_archive.py`、`prism_runtime/dashboard_assets/`、`functions/dashboard.ts` | `test_dashboard.py`、`dashboard.test.mjs`（実 CLI 連携には `PRISM_CLI` が必要） | [開発ダッシュボード](docs/dashboard.ja.md) |
| HG1 検査依頼・外部結果照合 | `prism_core/attestation.py`、`prism_runtime/{phase0,ci,observe,github}.py`、`functions/review.ts` | `test_binding.py`、`test_ci.py`、`host.mjs` | [Phase 0 と Actions 照合](docs/phase0-ci.ja.md) |
| SKY130A / SG13G2 Phase 0 | `prism_core/{l1,dac,sensor}.py`、`prism_runtime/{undine_phase0,native_evidence}.py` と `prism_runtime/templates/{dac,sensor}/`、`adapters/undine/{native,dac,sensor,converter}.py` と `adapters/undine/fixtures/{dac,sensor}/` | `test_dac.py`、`test_sensor.py`、`workflows.test.mjs` | [Undine](packages/prism-cli/adapters/undine/README.ja.md) |
| 実 EDA 参照測定 | `examples/reference/` と `adapters/undine/projection.py` | `test_undine.py` | [Undine](packages/prism-cli/adapters/undine/README.ja.md) |
| DAC の電源・入力追従・負荷 | `adapters/undine/{dac_rail,native}.py`、`prism_core/dac_rail.py`、`examples/{dac_rail,dac_pvt}.py`、Pi 診断ホスト | `test_dac_rail.py`、`dac-pvt.test.mjs` | [電源変動と入力 High の追従](packages/prism-cli/adapters/undine/README.ja.md#電源変動と入力-high-の追従) |
| 同一 GDS の PEX 再現性 | `prism_core/dac_pex.py`、`examples/{dac_top,dac_tile}.py` | `test_dac_pex.py` | [コアとタイルの反復抽出](packages/prism-cli/adapters/undine/README.ja.md#pex-replay) |
| DAC の回路図端子電圧 | `adapters/undine/{dac_bias,native}.py`、`prism_core/dac_bias.py`、`examples/{dac_pvt,dac_bias,dac_top}.py` | `test_dac_bias.py`、`test_dac_diagnostics.py` | [モデル有効範囲の確認](packages/prism-cli/adapters/undine/README.ja.md#mos-の端子間電圧) |
| 参照 DAC の並列 PVT・候補比較・物理生成 | `examples/{dac_pvt,dac_stress,dac_candidates,dac_layout,dac_top,dac_tile,dac_tile_gds,dac_bundle,sky130_probe}.py`、`prism_core/dac_work.py`、`adapters/undine/{native,dac,dac_stress}.py`、Pi の診断ホスト | `test_dac_diagnostics.py`、`test_dac.py`、`dac-pvt.mjs`、`dac-pvt.test.mjs` | [PVT・候補・GDS の診断](packages/prism-cli/adapters/undine/README.ja.md#参照-dac-の-pvt-診断)・[過渡応答](packages/prism-cli/adapters/undine/README.ja.md#過渡応答と単一要因の感度)・[固定乱数種](packages/prism-cli/adapters/undine/README.ja.md#固定乱数種でのミスマッチ測定) |
| 共通の最終ゲート・監査・裁定規則 | `prism_core/{gates,assurance,decision,hg2_dossier,pex_netlist,review_comparison,review_plots,evidence_graph,evidence_graph_hg1,evidence_graph_hg2,evidence_projection,bayesian_loop,pre_hg1,pre_hg1_feasibility,pre_hg1_ralplan,pre_hg1_interview,pre_hg1_coverage,pre_hg1_diff,spice_guard,schemas}.py`、`prism_runtime/{review_sheet,review_editorial,review_figures,review_html,review_layout,review_links,i18n,interview_display,hg1_review_sheet,signoff_plots,xschem_svg,trial_ledger,work_ledger,pre_hg1_runner,pre_hg1_controls,pre_hg1_bundle,interview_session,hg2_chip,evidence_reacquire}.py`、`formal/hg2/` | `test_gates.py`、`test_hg2.py`、`test_hg2_dossier.py`、`test_pex_netlist.py`、`test_human_review.py`, `test_rev532_preparation.py`, `test_rev532_measurements.py`, `test_rev533.py`, `test_rev6_wave1_hg2_audit.py`, `test_v6_pr1_sensitivity.py`、`test_v6_pr2_obligations_closure.py`、`test_v6_pr3_linkage_and_windows.py`、`test_v6_pr4_reacquire_and_boundary.py`、 `test_review_reader.py`、`test_review_editing.py`, `test_i18n.py`、`test_chip_v1_e2e_r16.py`、`test_evidence_graph.py`、`test_evidence_dashboard_split.py`、`test_bayesian_loop.py`、`test_pre_hg1.py`, `test_review_v2.py`, `reviewFixture.mjs`、`test_pre_hg1_split.py`, `test_pre_hg1_cpu.py`、`test_pre_hg1_r2.py`、`test_pre_hg1_v14_v22.py`、`test_r22_feedback.py`、`test_r23_audit.py`、`test_r23_acceptance_independent.py`、`test_round1_pre_release_security.py`、`test_adversarial_p0_budget.py`, `test_revision_ledgers.py`, `test_revision_permissions.py`、`test_contracts_golden.py`、`test_p1_runtime_e2e.py`、`test_schemas.py`、`test_hg1_policy.py`、[Lean 照合](formal/hg2/check.py) | [共通の判定規則](docs/hg2.ja.md#共通の判定規則) |
| Work の独立監査 | `prism_core/{analysis,assurance}.py`、`prism_runtime/{hg2_audit,handoff,intake}.py`、`prismTapeoutGate.ts` | `test_hg2_audit.py`、`test_hg1_intake.py`、`workflows.test.mjs`、`host.mjs` → `foreground.mjs`、[UID 試験](ci/uid_handoff.py) | [監査原本](docs/hg2.ja.md#監査と-watchlist-の照合) |
| HG2 の設計履歴・保護入力 | `prism_core/{dac_source,dac_release,hg2,attestation}.py`、`prism_runtime/{scaffold,undine_phase0,brief,dac_tile,undine_work,hg2_review}.py` | `test_undine_work.py`、`test_hg2.py`、`tools/yubikey/test_hg2_ceremony.py` | [履歴と保護入力](docs/hg2.ja.md#設計履歴と保護入力) |
| DAC の L3・収支・統合 | `prism_core/{dac_gates,dac_work,dac,l1}.py`、`prism_runtime/dac_tile.py`、`adapters/undine/dac_rc.py` | `test_hg2.py`、`test_dac_diagnostics.py`、`test_dac.py` | [ゲートの再評価](docs/hg2.ja.md#dac-の依存判定) |
| HG2 の本人確認画面・双方向通信 | `tools/yubikey/{hg2_dialog,hg2_link,hg2_session}.py`、`prism_core/{hg2,dac}.py`、`prism_runtime/hg2_review.py` | `tools/yubikey/test_hg2_display.py`、`tools/yubikey/test_hg2_ceremony.py`、`test_hg2.py` | [本人確認画面の境界](docs/hg2.ja.md#本人確認画面の境界) |
| HG2 の隔離判定・署名・提出直前検査 | `prism_core/{hg2,dac_submission}.py`、`prism_runtime/{hg2_originals,hg2_review,tt_archive,webauthn}.py` | `test_hg2.py`、`test_hg1_policy.py`、`tools/yubikey/test_hg2_ceremony.py` | [出荷条件と証明範囲](docs/hg2.ja.md)、[Lean 照合](formal/hg2/check.py) |
| 参照 DAC の階層回路図と独立 LVS | `prism_runtime/dac_schematic/`、`adapters/undine/sky130.py`、`prism_core/dac_layout.py`、`adapters/dac_tile_gds.py`、`prism_runtime/{dac_rebuild,hg2_measure,hg2_rehearsal}.py`、`prism_core/dac_rehearsal.py`、`{prism_core,prism_runtime}/dac_lvs.py`、`prism_runtime/tt_inspect.py`、`examples/{dac_tile,dac_bundle}.py` | `test_dac_lvs.py`、`test_dac_rebuild.py`、`test_dac_rehearsal.py`、`test_dac_diagnostics.py`、`test_dac_submission.py`、`test_hg2.py` | [参照タイル](packages/prism-cli/adapters/undine/README.ja.md#sky130a-参照タイル) |
| 最終 GDS の DRC・アンテナ・接続再抽出 | `prism_core/{dac_physical,dac_lvs,hg2}.py`、`prism_runtime/{dac_physical,tt_assets,tt_inspect}.py`、`adapters/sky130_physical.py`、`examples/dac_tile.py` | `test_dac_physical.py`、`test_dac_submission.py`、`test_hg2.py`、`tools/yubikey/test_hg2_ceremony.py` | [最終マスクの検査](packages/prism-cli/adapters/undine/README.ja.md#最終マスクの検査) |
| 参照タイルと提出データのクリア領域 | `prism_core/dac_density.py`、`prism_runtime/tt_density.py`、`adapters/sky130_density.py`、`examples/dac_tile.py`、`prism_runtime/tt_inspect.py` | `test_dac_density.py`、`test_dac_diagnostics.py`、`test_dac_submission.py` | [クリア領域と密度の範囲](packages/prism-cli/adapters/undine/README.ja.md#クリア領域と密度の範囲) |
| DAC のテスト ZIP・端子検証 | `prism_runtime/{tt_test,tt_inspect,hg2_review}.py`、`prism_core/{dac_test,hg2}.py`、`adapters/tt_ports.py` | `test_dac_test.py`、`test_dac_submission.py`、`test_hg2.py`、`tools/yubikey/test_hg2_ceremony.py` | [テスト ZIP](packages/prism-cli/adapters/undine/README.ja.md#テスト-zip) |
| 提出 ZIP の再測定・両形式と Work 面積の照合 | `prism_core/{dac_submission,dac_density,hg2}.py`、`prism_runtime/{tt_inspect,tt_archive,dac_tile,hg2_review}.py` | `test_dac_origin.py`、`test_dac_submission.py`、`test_hg2.py`、`tools/yubikey/test_hg2_ceremony.py` | [提出データの再測定](docs/hg2.ja.md#提出データの再測定) |
| HG2 の独立 CI 照合 | `prism_core/{hg2_ci,hg2,tt_origin}.py`、`prism_runtime/{hg2_ci,hg2_review}.py` | `test_hg2_ci.py`、`test_hg1_policy.py`、`tools/yubikey/test_hg2_ceremony.py` | [独立再測定の照合](docs/hg2.ja.md#独立再測定の照合) |
| HG2 の提出元・生成ジョブ | `prism_core/{hg2,tt_origin}.py`、`prism_runtime/{tt_archive,tt_origin,hg2_review}.py` | `test_dac_origin.py`、`test_hg2.py`、`tools/yubikey/test_hg2_ceremony.py` | [提出元と設計の対応](docs/hg2.ja.md#提出元と設計の対応) |
| 参照 DAC の提出準備・生成元照合 | `prism_core/{dac_submission,tt_origin}.py`、`prism_runtime/{tt_archive,tt_origin,tt_inspect}.py`、`prism_runtime/tt_precheck.sha256`、`adapters/tt_layout.py` | `test_dac_origin.py`、`test_dac_submission.py`、`test_dac_diagnostics.py` | [参照便の再検査](packages/prism-cli/adapters/undine/README.ja.md#参照便の再検査) |
| 参照 DAC の Micro Loop | `prism_core/dac_micro.py`、`examples/{dac_micro,dac_top}.py` | `test_dac_micro.py`、`test_dac_diagnostics.py` | [配線変更と再測定](packages/prism-cli/adapters/undine/README.ja.md#micro-loop) |
| 参照 DAC の PEX 再現性 | `prism_core/dac_pex.py`、`examples/dac_top.py` | `test_dac_pex.py`、`test_dac_diagnostics.py` | [同一 GDS の再抽出と固定再生](packages/prism-cli/adapters/undine/README.ja.md#pex-replay) |

試験・デモの隔離チップは [prism_fixtures.py](packages/prism-cli/prism_fixtures.py) で作る。配布物には含めない。`prism_core` は純粋な判定のみ。Adapter は測定・波形を返し、Core からは `canonical` だけを参照する。Runtime が入力を組み立てる。Pi は制御と証跡保存を担当し、合否を再実装しない。[境界テスト](packages/prism-cli/tests/test_architecture.py) を弱めずに変更する。

## 開発環境と検査

以下は Linux / WSL2 の **本体ルート** から Bash で実行する。Git と通常の POSIX モードが使える一時領域が必要。チップ内では依存をインストールしない。Python の条件と依存は [pyproject.toml](packages/prism-cli/pyproject.toml) と [uv.lock](packages/prism-cli/uv.lock)、Node と Pi の条件は [package.json](packages/pi-extension/package.json) と [package-lock.json](packages/pi-extension/package-lock.json) を参照。

[本体回帰 CI](.github/workflows/regression.yml) は push / PR ごとに 4 つの高速ジョブを並列実行する（`hg1-proof`・`core-and-static`（`packages/prism-cli/tests/`・静的解析・`uid_handoff`）・`pi-extension`・`yubikey-core`）。凍結済みのレガシー参照チップ試験（`packages/prism-cli/tests_legacy/`・`ci/undine/`・`test_hg2_ceremony.py`・M9 A `e2e.py`）は `legacy-reference` に分離され、レガシー領域の変更時・週次定期実行・手動 `workflow_dispatch` で実行される。チップ用 Reusable とは別。認証情報・実推論・PDK は使わない。CI と同じテスト専用の Pi peer は `npm ci --prefix ci/pi --ignore-scripts --no-audit --no-fund` で [専用 lock](ci/pi/package-lock.json) から導入し、`PI_NODE_MODULES` にその `node_modules` の絶対パスを指定できる。配布版の依存には加えない。

### Python

```bash
(
  set -eu
  cd packages/prism-cli
  uv lock --check
  uv run --locked python ../../tools/run_tests_parallel.py --dir tests --workers 4
  uv build --no-sources
)
```

従来の直列実行（`uv run --locked python -m unittest discover -s tests`）もそのまま使える。レガシー参照チップ領域（`adapters/undine/`・`dac*`・`buffer_bank`・`sensor`）を変更したときは `uv run --locked python ../../tools/run_tests_parallel.py --dir tests_legacy --pythonpath tests_legacy:tests --workers 4` も実行する。絞り込みは `unittest discover -s tests` に `-p test_search.py` などを追加。既定では実 Undine と独立 replay がスキップされる。必要なら [専用環境での手順](packages/prism-cli/adapters/undine/README.ja.md) を追加する。`test_undine_ci.py` は隔離した HOME と使い捨ての鍵で審査取込・裁定・取消と旧履歴の読取制限を検証する。`PRISM_TEST_DAC=1` / `PRISM_TEST_SENSOR=1` では専用環境で独立再測定も行う。`test_undine_ci.py`、`test_work_pr.py` と `test_binding.py` は実 Git と模擬 GitHub API を使い、外部 PR を作らない。通常の試験では `ci-verify` も実 GitHub に接続しない。

### Pi

`PI_NODE_MODULES` に Pi 本体の `node_modules` の絶対パスを設定する。`npm ci` は開発依存も導入し、当該パッケージの `node_modules` を置き換える。配布用 checkout とは分ける。

```bash
(
  set -eu
  export PI_NODE_MODULES="${PI_NODE_MODULES:?Pi peer dependencies required}"
  cd packages/prism-cli
  uv sync --locked
  PRISM_CLI=$(uv run --locked python -c 'import shutil; print(shutil.which("prism"))')
  test -x "$PRISM_CLI"
  export PI_OFFLINE=1
  export PRISM_CLI PATH="${PRISM_CLI%/*}:$PATH"
  cd ../pi-extension
  npm ci --legacy-peer-deps --ignore-scripts --no-audit --no-fund
  npm test
  npm run typecheck -- --baseUrl "$PI_NODE_MODULES"
  bash -n start.sh
  npm_config_offline=true node tests/host.mjs
)
```

`npm test` は実際の Pi 呼出しを Python の取込条件と照合し、`host.mjs` は `python3` で fixture を作るので CLI と同じ仮想環境を PATH の先頭に置く。実ホストの登録・ロール解決・生成ラッパー・Git・シェル・CLI を結合する。Work 監査では固定版の Workflow ツールが一時領域へ保存した 5 原本をそのまま照合し、PASS・WARN・VETO が Core の選択肢まで反映されることを検査する。推論・CI 応答・UI・隔離 Git に対する宣言の信頼起点は試験用。モデル認証や実 API の試験ではない。ロールは公開 export を使う。固定版で公開されていないホスト起動・保存・実行・shell・agent の検査だけは内部 API を用い、更新時はバージョン検査と併せて見直す。

### 文書と静的検査

[本体回帰](.github/workflows/regression.yml) は [開発用 wheel](ci/static-requirements.txt) で静的検査を実行し、[実 UID 検査](ci/uid_handoff.py)と使い捨て認証器による Linux 側の検査も行う。UID 検査は隔離された Linux 上で `prism-gate`、`prism-worker`、`nobody`、ACL を使用する。親だけが試験用の一時領域と UID 切替を管理する。Rootless Docker、Windows の画面、実機操作、実推論は[専用環境での別試験](docs/worker-isolation.ja.md)を参照する。

操作手順は上表の担当文書にだけ書き、他はリンクする。チップ生成物は `scaffold.py` が原本。ロール Markdown は実行時プロンプトであり、ガイドの置き場ではない。実行ログ、個人の絶対パス、変動する試験件数を手順書に貼らない。

```bash
(cd packages/prism-cli && uv run --locked python -m unittest discover -s tests -p test_docs.py)
git diff --check
```

[文書テスト](packages/prism-cli/tests/test_docs.py) はリンクと Bash 構文、テスト対応表、CLI 早見表、Pi 入口、Runbook と生成物の整合性を検査する。コマンド名の検査は引数の必須性や終了値までは扱わない。CLI 変更時は各 `--help` の `--mode` と `--json`、ハンドラーの戻り値も照合する。変更した例は隔離環境で実行し、意図した非ゼロ終了も確認する。静的検査は [検査スクリプト](tools/check-static.sh) で版を確認してから行う。[検査用の固定依存](ci/static-requirements.txt) を用意し、本体回帰の静的解析ステップと同じ actionlint と ShellCheck を PATH に置く。配布用の依存には含めない。Ruff の対象規則は [設定](ruff.toml) で明示する。

```bash
bash tools/check-static.sh
```

## Release

[release.py](packages/prism-cli/prism_runtime/release.py) はインストールした `prism_core/`、`prism_runtime/`、`adapters/` と外部 checkout の `pyproject.toml`、`uv.lock`、Pi 拡張の実行ファイル・ロール・依存宣言を固定 Git blob と照合する。Undine と Pi の `README.md`、Pi の `tests/*.mjs` は対象外。手元の `node_modules` は実行せず、検証済み lock から毎回オフライン再構築する。`start.sh` の Git モードは `100755`、他の検証対象は `100644`。

1. 作業ブランチで検査済みの配布元をコミットする。これが `PRISM_ENGINE_SHA`。通常のガイド・テストだけなら engine と CI の再固定は不要。例外は実行用ロール・テンプレート。署名用の [bridge](tools/yubikey/bridge.py) が照合するスクリプトも engine に含める。Runbook 本文を更新した場合はその新しいコミットを別途指定する。
2. その SHA で [外部 Workflow](.github/workflows/prism-gate.yml) を生成し、差分確認・actionlint 後に単独コミットする。これが `PRISM_CI_SHA`。次の例は **生成先を上書き** するため、未保存の差分がないことを確認してから実行する。

```bash
PRISM_ENGINE_SHA=$(git --no-replace-objects rev-parse HEAD)
export PRISM_ENGINE_SHA
(cd packages/prism-cli && uv run --locked python - <<'PY'
from os import environ
from pathlib import Path
from prism_runtime.release import render_workflow
from prism_runtime.hg2_rehearsal import workflow as render_rehearsal
from prism_core.hg2_ci import CALLER
from prism_runtime.scaffold import WORKFLOW
Path('../..', WORKFLOW).write_bytes(render_workflow(environ['PRISM_ENGINE_SHA']))
Path('../..', CALLER).write_bytes(render_rehearsal(environ['PRISM_ENGINE_SHA']))
PY
)
```

3. 両 SHA を [Bootstrap](BOOTSTRAP.ja.md) に記入する。Workflow と Runbook が一致した時点で文書テストを再実行し、Runbook を別コミットする。これが `RUNBOOK_SHA`。チップ外から配布する値であり、Runbook 自身には埋め込まない。3 コミットを保つため本体 PR は **Create a merge commit** を使い、Squash / Rebase を避ける。
4. `PRISM_ENGINE_SHA`、`PRISM_CI_SHA`、`RUNBOOK_SHA` にそれぞれのフル SHA を export し、祖先関係と Workflow 全文を再検査する。新しい隔離 checkout で Runbook の非 editable 導入、同期、初回コミット前後の厳格診断を確認する。ローカルでの確認だけでは配信済みとも、Actions 成功とも言えない。

```bash
(
  set -eu
  GIT_GRAFT_FILE=/dev/null git --no-replace-objects merge-base --is-ancestor "$PRISM_CI_SHA" "$RUNBOOK_SHA"
  cd packages/prism-cli
  uv run --locked python - <<'PY'
from os import environ
from pathlib import Path
from prism_runtime.release import workflow
workflow(Path('../..').resolve(), environ['PRISM_ENGINE_SHA'], environ['PRISM_CI_SHA'])
PY
)
```
