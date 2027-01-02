**English** · [日本語](CONTRIBUTING.ja.md)

# Contributing and Maintaining PRISM

[User Entry](README.md) · [Agent Rules](AGENTS.md) · [Release](#release)

## Sources of Truth

| Topic | Where to Check or Edit |
|---|---|
| Goals and implementation boundaries | Upcoming implementation order and acceptance criteria live in [Roadmap](docs/roadmap.md); currently usable capabilities live in [Current Scope](README.md#current-scope) ([detailed Japanese matrix](README.ja.md#現行版の到達点)). Individual acceptance logs, handoffs, and review requests belong in PRs or out-of-chip records with their target SHA. Refer to Git history for superseded procedures. |
| Contracts and policy decisions | Specification source → [declaration templates](packages/prism-cli/prism_runtime/templates) & [measurement fixtures](packages/prism-cli/adapters/undine/fixtures) → [Core](packages/prism-cli/prism_core). Raw bytes of [Stage 0 spec](docs/Stage0.md) are bound to `source_sha256` in contracts. Stage 1 spec is an external input. |
| Operations and output | [CLI definition](packages/prism-cli/prism_runtime/cli.py) and [command handlers](packages/prism-cli/prism_runtime/cli_handlers) → [Command Reference](packages/prism-cli/README.md#command-reference). [Scaffolder](packages/prism-cli/prism_runtime/scaffold.py) and [extension](packages/pi-extension/index.ts) → [Pi Workflows](packages/pi-extension/README.md#selecting-a-workflow). Never hand-edit generated chip rules or CI callers. |
| Authority and formal proofs | [Lean](formal/hg1/HG1.lean) → [generated table](packages/prism-cli/prism_core/_hg1_table.py) → [policy evaluator](packages/prism-cli/prism_core/hg1.py). Never hand-edit the generated table. [Personal](docs/personal.md) defines modes and scope; [HG1](docs/undine-hg1.md) defines step order; [YubiKey](docs/yubikey-hg1.md) covers Strict and ledger verification; [trustful](docs/trustful-hg1.md) covers device-key operations. |
| Distribution and verification | Pin engine and CI SHAs once in [Bootstrap](BOOTSTRAP.md). Test conditions and order live in [regression CI](.github/workflows/regression.yml); chip-side pinned targets are listed under [Release](#release). |

When specification and behavior diverge, record the target SHA, reproduction inputs, measured output, and unverified scope. Never alter contracts or history just to make a check pass.

## Change Map and Tests

`tools/`, `ci/`, and `formal/` are relative to the repository root. Other Python paths are relative to [packages/prism-cli](packages/prism-cli), and TypeScript paths are relative to [packages/pi-extension](packages/pi-extension). Test filenames live under each package's `tests/` directory. Check the relevant row first, and test both sides whenever a change crosses a boundary.

| Area | Implementation & Config | Primary Tests | User Guide |
|---|---|---|---|
| DAG, invalidation, floorplan | `prism_core/{dag,merkle,chip_dag,graph_compiler,floorplan,plan,work_contract,canonical}.py`, `prism_runtime/{oracle_runner,oracle_sandbox,oracle_receipts,oracle_artifacts,oracle_tree}.py`, [templates](packages/prism-cli/prism_runtime/templates) | `test_dag.py`, `test_merkle.py`, `test_chip_dag.py`, `test_graph_compiler.py`, `test_plan.py`, `test_work_contract.py`, `test_oracle_runner.py`, `test_oracle_tree_scc.py`, `test_oracle_split.py`, `test_atomic.py` | [CLI](packages/prism-cli/README.md) |
| Measurement and single-Work gate | [Mock](packages/prism-cli/adapters/mock), `prism_core/atomic.py`, `prism_runtime/{gate,git_snapshot}.py` | `test_atomic.py`, `test_architecture.py` | [Atomic Gate](packages/prism-cli/examples/atomic/README.md) |
| M9 end-to-end acceptance | [Layer A runner](tools/yubikey/e2e.py), [recorder](packages/prism-cli/tests_legacy/e2e_record.py), [Layer B measurements](packages/prism-cli/tests_legacy/e2e_measured.py) | `test_e2e_minimal.py`, [regression CI](.github/workflows/regression.yml) | [M9 Acceptance](docs/e2e.md) |
| M8 epoch isolation & generic Epoch 2 | `prism_core/{epoch,chip_epoch,knowledge}.py`, `prism_runtime/{epoch,epoch_transition,hg2_review,verification_release}.py` | `test_epoch.py`, `test_chip_epoch2.py`, [test-key ceremony](tools/yubikey/test_hg2_ceremony.py) | [Macro Loop](docs/epoch.md) |
| M4–M6 reference buffer bank | `prism_core/{buffer_bank,bank_gates,bank_ci,meso}.py`, `prism_runtime/{buffer_bank,bank_trial,bank_acceptance,bank_ci}.py`, `adapters/undine/buffer.py`, `functions/{bank,buffer-batch,batch-host}.mjs` | `test_bank.py`, `bank-live.mjs` | [Buffer Bank](docs/buffer-bank.md) |
| Budget audit and Level 1 ECO | `prism_core/{budget,compute_budget,merkle}.py`, `prism_runtime/{audit,eco,search,ci}.py`, [budget.yaml](packages/prism-cli/prism_runtime/templates/budget.yaml) | `test_budget.py`, `test_compute_budget_feature.py`, `test_eco.py`, `host.mjs` | [Budget Audit](packages/prism-cli/examples/atomic/BUDGET.md) |
| Init, doctor, release | `prism_runtime/{scaffold,documents,doctor,release,toolchain_runner,chip_eda_runner}.py`, `prism_core/toolchain.py`, `toolchains/recipes/`, `tools/worker/{provision-toolchain.sh,build-eda-runner.sh,eda-runner.Dockerfile}`, `ci/chip_runner.py`, [CLI definition](packages/prism-cli/prism_runtime/cli.py) | `test_setup.py`, `test_cli_split.py`, `test_chip_mode.py`, `test_toolchain.py`, `test_chip_eda_runner.py`, `test_docs.py` | [Bootstrap](BOOTSTRAP.md) · [Toolchain](docs/toolchain.md) · CLI |
| Search and trials | `prism_core/search.py`, `prism_runtime/{search,trials}.py`, `functions/{parallel,structuredSubagent,prismRefineBlock,chipRefineBlock,mockRefineBlock}.ts` | `test_search.py`, `parallel.test.mjs`, `frontier.test.mjs`, `batch-host.mjs`, `host.mjs` | CLI · [Pi](packages/pi-extension/README.md) |
| Reviews, knowledge, briefs | `prism_core/{analysis,review,knowledge}.py`, `prism_runtime/{reviews,brief}.py` | `test_reviews.py`, `workflows.test.mjs` | CLI · Pi |
| Roles, permissions, entry | [index.ts](packages/pi-extension/index.ts), `roles/`, `hooks/`, `functions/` (including `preHg1{Repair,Consensus}.ts`), `start.sh` | `roles.test.mjs`, `workflows.test.mjs`, `preHg1.test.mjs`, `prehg1_split.test.mjs`, `chipRefineBlock.test.mjs`, `workflow_split.test.mjs`, `e2e_resume_chip.test.mjs`, `host.mjs` | Pi |
| Promotion, GitHub, CI | `prism_runtime/{authority,receipts,work_pr,github,ci,tt_chip,tt_xml}.py`, `prism_core/{repo_identity,tt_shuttle,tt_evidence,evidence_types}.py`, `adapters/gds_reader.py`, [Workflow template](packages/prism-cli/prism_runtime/templates/prism-gate.yml.in) | `test_work_pr.py`, `test_ci.py`, `test_recovery.py`, `test_tt_chip.py`, `test_tt_boundary_and_types.py` | [Work PR](docs/work-pr.md) |
| EDA runner qualification & supply | [disposable VM](ci/undine), [Stage 0 supply check](ci/undine/stage0.py) | [registration & verification tests](ci/undine/test_runner.py) | [Runner Qualification](docs/runner-qualification.md) |
| Reference buffer independent VM | [pinned image](ci/undine/bank_image.py), [request & supply](ci/undine/bank_runner.py), [hook](ci/undine/bank_guest.py), `ci/undine/{offline,netcheck,hg2_runner,hg2_image}.py` | [isolation tests](ci/undine/test_bank_runner.py), [shared path](ci/undine/test_hg2_runner.py) | [Independent CI](docs/buffer-bank.md#independent-ci) |
| Reference DAC independent VM | [build](ci/undine/hg2_image.py), [request](ci/undine/hg2_request.py), [supply](ci/undine/hg2_runner.py), [hook](ci/undine/hg2_guest.py) | [pre-registration checks](ci/undine/test_hg2_runner.py) | [Dedicated VM](docs/runner-qualification.md#hg2-reference-supply) |
| Post-freeze DAC Work | `prism_core/{dac_work,dac_source,attestation}.py`, `prism_runtime/{undine_work,native_evidence,ci}.py`, `adapters/undine/{dac,native}.py` | `test_undine_work.py`, `test_undine_ci.py` | [DAC Work](docs/undine-work.md) |
| Undine HG1 and human decision | `prism_runtime/{undine_ci,approval,intake,handoff,personal}.py`, `prism_core/attestation.py`, `functions/prismSkeletonGate.ts`, [UID test](ci/uid_handoff.py) | `test_undine_ci.py`, `workflows.test.mjs`, `test_hg1_intake.py` | [Undine HG1](docs/undine-hg1.md) |
| Separate post-merge verifier | `tools/hg1_postmerge/{build.py,entry.py,run.sh.in}`, `prism_runtime/{approval,observe}.py` | `test_undine_ci.py`, `test_hg1_policy.py`, isolated [integration.py](tools/hg1_postmerge/integration.py) | [Separate Verifier](docs/undine-hg1.md#deploying-a-separate-verifier-from-the-signed-engine) |
| Non-production YubiKey probe | `tools/yubikey/{prepare,windows,probe}.py` (outside distributed CLI) | `tools/yubikey/test_probe.py`, Windows `--check` | [YubiKey Probe](docs/yubikey-probe.md) |
| HG1 Windows confirm, decision, revoke | `tools/yubikey/{confirm,bridge}.py`, `prism_runtime/{confirmation,webauthn,intake,personal,approval,cli}.py`, `prism_core/attestation.py` | `tools/yubikey/test_hg1.py`, `tools/yubikey/test_interop.py`, `test_undine_ci.py`, `test_undine_work.py` | [Strict YubiKey HG1](docs/yubikey-hg1.md) |
| trustful enroll, sign, revoke | `prism_runtime/{trustful,confirmation,personal,cli}.py`, `prism_core/{hg1,attestation}.py` | `test_trustful.py`, `test_hg1_policy.py` | [trustful HG1](docs/trustful-hg1.md) |
| Worker isolation and Gatekeeper | [Worker](packages/pi-extension/worker.mjs), [isolation check](packages/pi-extension/isolation.mjs), [launch probe](packages/pi-extension/worker-check.mjs), `functions/{worker,docker}.ts`, `tools/worker`, `prism_runtime/gate_card.py` | `worker.test.mjs`, `worker-fixture.mjs`, `test_gate_card.py`, `test_undine_work.py`, `test_dashboard.py`, `host.mjs`, `live.mjs` (live inference only when explicitly requested) | [Worker Isolation](docs/worker-isolation.md) |
| Isolated Git YubiKey acceptance | `tools/yubikey/{prepare,acceptance,acceptance_windows,confirm}.py`, `tests_legacy/test_undine_ci.py` | `tools/yubikey/test_acceptance.py`, launcher `--check` | [YubiKey Acceptance](docs/yubikey-acceptance.md) |
| HG1 authority proof & cross-check | [Lean](formal/hg1/HG1.lean), `prism_core/{hg1,_hg1_table}.py`, `prism_runtime/{personal,approval,confirmation,trustful,undine_work}.py` | [proof check](formal/hg1/check.py), `test_hg1_policy.py`, `test_undine_ci.py`, `test_undine_work.py` | [HG1 Proof](docs/hg1-proof.md) |
| Budget proof & cross-check | [Lean](formal/budget/Budget.lean), `prism_core/{budget,dac_work,atomic}.py` | [proof check](formal/budget/check.py), `test_budget.py`, `test_eco.py` | [Budget Proof](docs/budget-proof.md) |
| DAG proof & cross-check | [Lean](formal/dag/Dag.lean), `prism_core/{dag,merkle}.py` | [proof check](formal/dag/check.py), `test_dag.py`, `test_merkle.py` | [DAG Proof](docs/dag-proof.md) |
| Development dashboard | `prism_runtime/{dashboard,dashboard_view,dashboard_progress,dashboard_documents}.py`, `tools/dashboard_archive.py`, `prism_runtime/dashboard_assets/`, `functions/dashboard.ts` | `test_dashboard.py`, `dashboard.test.mjs` (`PRISM_CLI` required for live CLI integration) | [Dashboard](docs/dashboard.md) |
| HG1 request & external CI check | `prism_core/attestation.py`, `prism_runtime/{phase0,ci,observe,github}.py`, `functions/review.ts` | `test_binding.py`, `test_ci.py`, `host.mjs` | [Phase 0 CI](docs/phase0-ci.md) |
| SKY130A / SG13G2 Phase 0 | `prism_core/{l1,dac,sensor}.py`, `prism_runtime/{undine_phase0,native_evidence}.py`, `prism_runtime/templates/{dac,sensor}/`, `adapters/undine/{native,dac,sensor,converter}.py`, `adapters/undine/fixtures/{dac,sensor}/` | `test_dac.py`, `test_sensor.py`, `workflows.test.mjs` | [Undine](packages/prism-cli/adapters/undine/README.md) |
| Real EDA reference measurements | `examples/reference/`, `adapters/undine/projection.py` | `test_undine.py` | [Undine](packages/prism-cli/adapters/undine/README.md) |
| DAC rail, tracking, and load | `adapters/undine/{dac_rail,native}.py`, `prism_core/dac_rail.py`, `examples/{dac_rail,dac_pvt}.py`, Pi diagnostic host | `test_dac_rail.py`, `dac-pvt.test.mjs` | [Supply Variation and Input-High Tracking](packages/prism-cli/adapters/undine/README.md#supply-variation-and-input-high-tracking) |
| Same-GDS PEX reproducibility | `prism_core/dac_pex.py`, `examples/{dac_top,dac_tile}.py` | `test_dac_pex.py` | [PEX Replay](packages/prism-cli/adapters/undine/README.md#pex-replay) |
| DAC schematic terminal voltages | `adapters/undine/{dac_bias,native}.py`, `prism_core/dac_bias.py`, `examples/{dac_pvt,dac_bias,dac_top}.py` | `test_dac_bias.py`, `test_dac_diagnostics.py` | [MOS Terminal Voltages](packages/prism-cli/adapters/undine/README.md#mos-terminal-voltages) |
| Reference DAC parallel PVT, candidates, GDS | `examples/{dac_pvt,dac_stress,dac_candidates,dac_layout,dac_top,dac_tile,dac_tile_gds,dac_bundle,sky130_probe}.py`, `prism_core/dac_work.py`, `adapters/undine/{native,dac,dac_stress}.py`, Pi diagnostic host | `test_dac_diagnostics.py`, `test_dac.py`, `dac-pvt.mjs`, `dac-pvt.test.mjs` | [Reference DAC PVT](packages/prism-cli/adapters/undine/README.md#reference-dac-pvt-diagnostics) · [Transient Stress](packages/prism-cli/adapters/undine/README.md#transient-response-and-single-factor-sensitivity) · [Fixed-Seed Mismatch](packages/prism-cli/adapters/undine/README.md#fixed-seed-mismatch-measurements) |
| Shared final gate, audit & decision | `prism_core/{gates,assurance,design_contract,obligations,assumptions,decision,hg2_dossier,pex_netlist,review_comparison,review_plots,evidence_graph,evidence_graph_hg1,evidence_graph_hg2,evidence_projection,bayesian_loop,pre_hg1,pre_hg1_feasibility,pre_hg1_ralplan,pre_hg1_interview,pre_hg1_coverage,pre_hg1_diff,connectivity,oracle_amendment,plan_lint,spice_guard,schemas}.py`, `prism_runtime/{review_sheet,review_editorial,review_figures,review_html,review_layout,review_links,i18n,interview_display,hg1_review_sheet,signoff_plots,xschem_svg,trial_ledger,work_ledger,pre_hg1_runner,pre_hg1_controls,pre_hg1_bundle,interview_session,ralplan_headless,hg2_fresh_receipt,oracle_amendment_runner,hg2_chip,evidence_reacquire}.py`, `formal/hg2/` | `test_gates.py`, `test_hg2.py`, `test_hg2_dossier.py`, `test_pex_netlist.py`, `test_human_review.py`, `test_rev532_preparation.py`, `test_rev532_measurements.py`, `test_rev533.py`, `test_rev6_wave1_hg2_audit.py`, `test_v6_pr1_sensitivity.py`, `test_v6_pr2_obligations_closure.py`, `test_v6_pr3_linkage_and_windows.py`, `test_v6_pr4_reacquire_and_boundary.py`, `test_review_reader.py`, `test_review_editing.py`, `test_i18n.py`, `test_chip_v1_e2e_r16.py`, `test_evidence_graph.py`, `test_evidence_dashboard_split.py`, `test_bayesian_loop.py`, `test_rev51_contract.py`, `test_rev52.py`, `test_rev52_stable.py`, `test_rev53.py`, `test_rev531.py`, `test_pre_hg1.py`, `test_review_v2.py`, `reviewFixture.mjs`, `test_pre_hg1_split.py`, `test_pre_hg1_cpu.py`, `test_pre_hg1_r2.py`, `test_pre_hg1_v14_v22.py`, `test_r22_feedback.py`, `test_r23_audit.py`, `test_r23_acceptance_independent.py`, `test_ble_phase1_phase2.py`, `test_ble_phase3_a1.py`, `test_ble_phase4_a2_a3.py`, `test_ble_phase5a_e1_g1.py`, `test_ble_phase6_c2_c3.py`, `test_hg1_kickoff_h1_h6.py`, `test_ble_phase7_f1_c4_d4.py`, `test_post_w5_r1_fixes.py`, `test_round1_pre_release_security.py`, `test_adversarial_p0_budget.py`, `test_revision_ledgers.py`, `test_revision_permissions.py`, `test_contracts_golden.py`, `test_p1_runtime_e2e.py`, `test_schemas.py`, `test_hg1_policy.py`, [Lean check](formal/hg2/check.py) | [Shared Decision Rules](docs/hg2.md#shared-decision-rules) |
| Independent Work audit | `prism_core/{analysis,assurance}.py`, `prism_runtime/{hg2_audit,handoff,intake}.py`, `prismTapeoutGate.ts` | `test_hg2_audit.py`, `test_hg1_intake.py`, `workflows.test.mjs`, `host.mjs` → `foreground.mjs`, [UID test](ci/uid_handoff.py) | [Audit and Watchlist Verification](docs/hg2.md#audit-and-watchlist-verification) |
| HG2 design history & protected inputs | `prism_core/{dac_source,dac_release,hg2,attestation}.py`, `prism_runtime/{scaffold,undine_phase0,brief,dac_tile,undine_work,hg2_review}.py` | `test_undine_work.py`, `test_hg2.py`, `tools/yubikey/test_hg2_ceremony.py` | [Design History and Protected Inputs](docs/hg2.md#design-history-and-protected-inputs) |
| DAC L3, budget, integration | `prism_core/{dac_gates,dac_work,dac,l1}.py`, `prism_runtime/dac_tile.py`, `adapters/undine/dac_rc.py` | `test_hg2.py`, `test_dac_diagnostics.py`, `test_dac.py` | [DAC Dependency Evaluation](docs/hg2.md#dac-dependency-evaluation) |
| HG2 Windows confirmation & link | `tools/yubikey/{hg2_dialog,hg2_link,hg2_session}.py`, `prism_core/{hg2,dac}.py`, `prism_runtime/hg2_review.py` | `tools/yubikey/test_hg2_display.py`, `tools/yubikey/test_hg2_ceremony.py`, `test_hg2.py` | [Human Confirmation Boundary](docs/hg2.md#human-confirmation-boundary) |
| HG2 isolated decision, sign & pre-ship | `prism_core/{hg2,dac_submission}.py`, `prism_runtime/{hg2_originals,hg2_review,tt_archive,webauthn}.py` | `test_hg2.py`, `test_hg1_policy.py`, `tools/yubikey/test_hg2_ceremony.py` | [HG2 Tapeout Gate](docs/hg2.md), [Lean check](formal/hg2/check.py) |
| Reference DAC hierarchical LVS | `prism_runtime/dac_schematic/`, `adapters/undine/sky130.py`, `prism_core/dac_layout.py`, `adapters/dac_tile_gds.py`, `prism_runtime/{dac_rebuild,hg2_measure,hg2_rehearsal}.py`, `prism_core/dac_rehearsal.py`, `{prism_core,prism_runtime}/dac_lvs.py`, `prism_runtime/tt_inspect.py`, `examples/{dac_tile,dac_bundle}.py` | `test_dac_lvs.py`, `test_dac_rebuild.py`, `test_dac_rehearsal.py`, `test_dac_diagnostics.py`, `test_dac_submission.py`, `test_hg2.py` | [SKY130A Reference Tile](packages/prism-cli/adapters/undine/README.md#sky130a-reference-tile) |
| Final GDS DRC, antenna, extraction | `prism_core/{dac_physical,dac_lvs,hg2}.py`, `prism_runtime/{dac_physical,tt_assets,tt_inspect}.py`, `adapters/sky130_physical.py`, `examples/dac_tile.py` | `test_dac_physical.py`, `test_dac_submission.py`, `test_hg2.py`, `tools/yubikey/test_hg2_ceremony.py` | [Final Mask Inspection](packages/prism-cli/adapters/undine/README.md#final-mask-inspection) |
| Reference tile & submission clear area | `prism_core/dac_density.py`, `prism_runtime/tt_density.py`, `adapters/sky130_density.py`, `examples/dac_tile.py`, `prism_runtime/tt_inspect.py` | `test_dac_density.py`, `test_dac_diagnostics.py`, `test_dac_submission.py` | [Clear Area and Density Scope](packages/prism-cli/adapters/undine/README.md#clear-area-and-density-scope) |
| DAC test ZIP & port verification | `prism_runtime/{tt_test,tt_inspect,hg2_review}.py`, `prism_core/{dac_test,hg2}.py`, `adapters/tt_ports.py` | `test_dac_test.py`, `test_dac_submission.py`, `test_hg2.py`, `tools/yubikey/test_hg2_ceremony.py` | [Test ZIP](packages/prism-cli/adapters/undine/README.md#test-zip) |
| Submission ZIP re-measurement & area | `prism_core/{dac_submission,dac_density,hg2}.py`, `prism_runtime/{tt_inspect,tt_archive,dac_tile,hg2_review}.py` | `test_dac_origin.py`, `test_dac_submission.py`, `test_hg2.py`, `tools/yubikey/test_hg2_ceremony.py` | [Submission Re-measurement](docs/hg2.md#submission-re-measurement) |
| HG2 independent CI verification | `prism_core/{hg2_ci,hg2,tt_origin}.py`, `prism_runtime/{hg2_ci,hg2_review}.py` | `test_hg2_ci.py`, `test_hg1_policy.py`, `tools/yubikey/test_hg2_ceremony.py` | [Independent Re-measurement Verification](docs/hg2.md#independent-re-measurement-verification) |
| HG2 submission origin & build job | `prism_core/{hg2,tt_origin}.py`, `prism_runtime/{tt_archive,tt_origin,hg2_review}.py` | `test_dac_origin.py`, `test_hg2.py`, `tools/yubikey/test_hg2_ceremony.py` | [Submission Origin and Design Binding](docs/hg2.md#submission-origin-and-design-binding) |
| Reference DAC staging & origin check | `prism_core/{dac_submission,tt_origin}.py`, `prism_runtime/{tt_archive,tt_origin,tt_inspect}.py`, `prism_runtime/tt_precheck.sha256`, `adapters/tt_layout.py` | `test_dac_origin.py`, `test_dac_submission.py`, `test_dac_diagnostics.py` | [Reference Shuttle Re-inspection](packages/prism-cli/adapters/undine/README.md#reference-shuttle-re-inspection) |
| Reference DAC Micro Loop | `prism_core/dac_micro.py`, `examples/{dac_micro,dac_top}.py` | `test_dac_micro.py`, `test_dac_diagnostics.py` | [Micro Loop](packages/prism-cli/adapters/undine/README.md#micro-loop) |
| Reference DAC PEX reproducibility | `prism_core/dac_pex.py`, `examples/dac_top.py` | `test_dac_pex.py`, `test_dac_diagnostics.py` | [PEX Replay](packages/prism-cli/adapters/undine/README.md#pex-replay) |

Isolated test/demo chips are created via [prism_fixtures.py](packages/prism-cli/prism_fixtures.py) and are not packaged in distributions. `prism_core` contains pure policy logic only. Adapters return measurements and waveforms and import only `canonical` from Core. Runtime assembles inputs. Pi handles orchestration and evidence persistence without reimplementing pass/fail rules. Never weaken [architecture boundary tests](packages/prism-cli/tests/test_architecture.py).

## Development Environment and Checks

Run the commands below in Bash from the **repository root** on Linux / WSL2 with Git and a POSIX-mode temporary filesystem. Never install dependencies inside a chip repository. See [pyproject.toml](packages/prism-cli/pyproject.toml) / [uv.lock](packages/prism-cli/uv.lock) for Python and [package.json](packages/pi-extension/package.json) / [package-lock.json](packages/pi-extension/package-lock.json) for Node and Pi.

[Regression CI](.github/workflows/regression.yml) runs four parallel fast jobs on every push/PR (`hg1-proof`, `core-and-static` covering `packages/prism-cli/tests/` + static checks + `uid_handoff`, `pi-extension`, and `yubikey-core`). Legacy reference-chip suites (`packages/prism-cli/tests_legacy/`, `ci/undine/`, `test_hg2_ceremony.py`, and M9 A `e2e.py`) run in `legacy-reference` automatically when legacy files change, weekly on schedule, or on manual `workflow_dispatch`. It is separate from the chip-side reusable workflow and uses no credentials, live inference, or PDKs. Install the CI-matched test-only Pi peer dependencies from [the dedicated lockfile](ci/pi/package-lock.json) via `npm ci --prefix ci/pi --ignore-scripts --no-audit --no-fund`, and point `PI_NODE_MODULES` to its absolute `node_modules` path. Do not add them to distributed dependencies.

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

Standard serial discovery (`uv run --locked python -m unittest discover -s tests`) remains fully supported. Run `uv run --locked python ../../tools/run_tests_parallel.py --dir tests_legacy --pythonpath tests_legacy:tests --workers 4` when modifying frozen legacy reference-chip modules (`adapters/undine/`, `dac*`, `buffer_bank`, `sensor`). Pass `-p test_search.py` to `unittest discover` to narrow discovery. Real Undine and independent replay tests skip by default; see [the Undine guide](packages/prism-cli/adapters/undine/README.md) when running in a dedicated EDA environment. `test_undine_ci.py` verifies intake, decisions, revocation, and old-history read restrictions using an isolated HOME and disposable keys; `PRISM_TEST_DAC=1` / `PRISM_TEST_SENSOR=1` enable real independent re-measurement. `test_undine_ci.py`, `test_work_pr.py`, and `test_binding.py` use real Git with mocked GitHub APIs and never open external PRs.

### Pi

Set `PI_NODE_MODULES` to the absolute path of the Pi host `node_modules`. `npm ci` installs devDependencies and replaces the package's `node_modules`; keep it separate from distribution checkouts.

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

`npm test` checks actual Pi invocations against Python intake constraints; `host.mjs` creates fixtures with `python3`, so prepend the CLI venv to `PATH`. It integrates real host registration, role resolution, generated wrappers, Git, shell, and CLI. Work audit verifies the 5 originals persisted by the pinned workflow tool and confirms `PASS`, `WARN`, and `VETO` propagate to Core choices. Inference, CI responses, UI, and isolated Git declarations use test stubs—this does not test live model credentials or external APIs.

### Documentation and Static Checks

[Regression CI](.github/workflows/regression.yml) runs static checks with [pinned dev wheels](ci/static-requirements.txt) plus [real-UID handoff tests](ci/uid_handoff.py) and disposable-authenticator Linux tests. UID tests use `prism-gate`, `prism-worker`, `nobody`, and ACLs on isolated Linux. Rootless Docker, Windows UI, hardware-key ceremonies, and live inference live in [dedicated environment tests](docs/worker-isolation.md).

Document operational procedures only in their owning guide above and link everywhere else. Chip scaffolds originate in `scaffold.py`. Role Markdown files are executable runtime prompts, not user guides. Never paste execution logs, personal absolute paths, or volatile test counts into guides.

```bash
(cd packages/prism-cli && uv run --locked python -m unittest discover -s tests -p test_docs.py)
git diff --check
```

[Documentation tests](packages/prism-cli/tests/test_docs.py) check all relative links, anchors, Bash syntax, the maintenance test map, CLI command index, Pi wrapper table, and Bootstrap runbook parity. Verify `--help`, `--mode`, `--json`, and handler exit codes whenever changing CLI commands. Run [the static check script](tools/check-static.sh) with [pinned static dependencies](ci/static-requirements.txt) plus the CI-matched `actionlint` and `shellcheck` on `PATH`. Ruff rules are declared explicitly in [ruff.toml](ruff.toml).

```bash
bash tools/check-static.sh
```

## Release

[release.py](packages/prism-cli/prism_runtime/release.py) verifies installed `prism_core/`, `prism_runtime/`, and `adapters/` plus external checkout `pyproject.toml`, `uv.lock`, and Pi extension runtime files, roles, and dependency manifests against pinned Git blobs. Undine and Pi `README.md` files and Pi `tests/*.mjs` are excluded. Local `node_modules` are never executed; an offline rebuild from the verified lockfile is performed each time. `start.sh` requires Git mode `100755`; all other verified files require `100644`.

1. Commit the tested distribution source on a working branch. This commit is `PRISM_ENGINE_SHA`. Guide- or test-only edits do not require re-pinning engine/CI, except executable roles, templates, or scripts verified by [bridge.py](tools/yubikey/bridge.py). Runbook edits require a separate `RUNBOOK_SHA` commit.
2. Render [the external workflow](.github/workflows/prism-gate.yml) from that SHA, review the diff, run `actionlint`, and commit it alone as `PRISM_CI_SHA`. The snippet below **overwrites target files**, so ensure a clean working tree first.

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

3. Record both SHAs in [Bootstrap](BOOTSTRAP.md) (and [BOOTSTRAP.ja.md](BOOTSTRAP.ja.md)). Once workflow and runbook match, re-run `test_docs.py` and commit the runbook separately as `RUNBOOK_SHA`. Distribute `RUNBOOK_SHA` out-of-band—never embed it inside the runbook itself. Use **Create a merge commit** (avoid Squash/Rebase) to preserve the 3-commit chain.
4. Export full `PRISM_ENGINE_SHA`, `PRISM_CI_SHA`, and `RUNBOOK_SHA`, then verify ancestry and workflow contents. Test non-editable installation, sync, and strict doctor before and after the initial commit in a fresh isolated checkout. Local checks alone do not prove remote publication or GitHub Actions success.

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
