**English** · [日本語](README.ja.md)

# PRISM CLI Reference

[Overview](../../README.md) · [Bootstrap](../../BOOTSTRAP.md) · [Pi Extension](../pi-extension/README.md) · [Contributing](../../CONTRIBUTING.md)

The [CLI entry point](prism_runtime/cli.py) is `prism_runtime.cli:main`; command registration and dispatch are split by domain in [cli_handlers/](prism_runtime/cli_handlers). Run `--help` or `<subcommand> --help` for full flags. During development run `uv run --locked prism` inside `packages/prism-cli`; in pinned operations use `"$PRISM_CLI"` outside the chip repo. `python3 -m prism_runtime` shares the same entry point, but provenance checks require an installed package.


## Display language and interview records

`interview`, `interview-check`, `ralplan-evidence`, `ralplan-check`, `hg1-dossier`, `hg2-dossier`, `doctor`, `launch` and `dashboard` accept `--lang ja` (default) or `--lang en`. For example, run `prism interview-check --intent intent.json --lang en`. With `launch`, put the option before the `--` separator for Pi arguments.

Generate each dossier language in a separate output directory. Headings, decision guidance and fixed table and plot captions use the selected language. Review records, design notes, logs, detailed diagnostics and appendices can retain their original language. The selection does not change model instructions, gate results, machine JSON or authorization.

The external `answer_ledger.jsonl` preserves a human `--answer` verbatim in `raw_human_text`, including whitespace and line breaks. Never submit secrets or a conversation transcript. Use `--answer-lang ja` or `--answer-lang en` only to declare the language of that answer. Display language does not imply answer language. The intent still uses the normalized answer. Older records cannot reconstruct missing originals. Check limits, units, test conditions, exclusions, delegation and budget in the readback.

## Command Reference

`--mode` lists accepted values; parenthesized values are optional and `—` means none. `sync` reads the project manifest; `dag-status` and `budget-audit` are Mock-only. **Exit code 0 means only that the operation succeeded.** Exit 1 indicates a policy/check stop; exit 2 indicates invalid input or execution failure. Argument parse errors go to stderr rather than JSON. Agents and CI must verify both result kind and target SHA, not just exit code.

| Command | `--mode` | `--json` | Purpose & Target | Writes & Caveats |
|---|---|---|---|---|
| `dashboard` | mock / undine / chip | — | Launch the [development dashboard](../../docs/dashboard.md) | Optional `--report` selects target; standalone mode is read-only |
| `init` | mock / undine / chip | optional | Scaffold a Mock, SKY130A / SG13G2, or generic Mixed-Signal chip in an empty directory | Git init only; no passes, commits, or remotes. [Bootstrap](../../BOOTSTRAP.md) only |
| `sync` | — | optional | Verify or repair managed generated files | `--check` is read-only (exit 1 on diff); without it, repairs known managed files |
| `doctor` | (mock / undine / chip) | optional | Diagnose Git, dependencies, provenance, and Pi registration | Runs in a temp env; use `--strict` in ops. Omits `--mode` → `mode_source=project`, explicit → `explicit`. Exit 1 on failure; no inference |
| `launch` | mock / undine / chip | — | Used by [Pi start.sh](../pi-extension/start.sh) | Verifies [Worker isolation](../../docs/worker-isolation.md) in the strict temp env, then launches Pi and forwards its exit code |
| `dag-status` | — | optional | Compute validity from `--dag`, `--snapshot`, and optional `--passes` | Read-only; omitting passes means no passes. Exit 0 on successful parse even if `Stale` |
| `gate-check` | mock | optional | [Single-Work measurement](examples/atomic/README.md) | `--output` must be a new external directory. Exit 1 on Fail; `--fast` issues no receipt |
| `budget-audit` | — | optional | [Chip budget and ECO candidates](examples/atomic/BUDGET.md) | Read-only. Exit 1 if `flags` non-empty; exit 0 on clean `Pending` |
| `eco` | mock | required | [Verify Level 1 reallocation](examples/atomic/BUDGET.md#isolated-level-1-demo) | Dry-run uses unreferenced Git objects; `--branch` creates local proposal ref only. No push or merge |
| `prepare` | mock | required | Fetch search inputs; `--charter` validates strategy | Read-only. Exit 0 even when baseline measurement fails |
| `try-design` | mock | required | Run candidate trials in linked worktrees | Creates unreferenced Git objects; inspect `lane.status`, not just exit code |
| `select-winner` | mock | required | Reconstruct Git trials, re-measure all candidates, select, and audit | `ready_for_audit` precedes recommendation; `exhausted` / `vetoed` exit 1 |
| `work-pr` | mock | required | [Re-verify and publish recommendation](../../docs/work-pr.md) | Dry-run by default; `--branch` creates local branch; `--publish` pushes externally |
| `hg1-intake` | undine | required | Verify foreground Pi review record, measurement, and briefs on base | Writes an intake record per PR test merge; does not decide HG1 |
| `tt-stage` | — | required | [Stage reference shuttle submission](adapters/undine/README.md#reference-shuttle-staging-and-origin-verification) | Outputs workflow YAML and manifest outside Git; builds source ZIP only with license. Offline |
| `tt-origin` | — | required | [Verify reference shuttle origin](adapters/undine/README.md#reference-shuttle-staging-and-origin-verification) | Compares GitHub GETs against local ZIP and saves pins outside Git. No launch, push, or approval |
| `tt-rebuild` | — | required | [Rebuild from design source](adapters/undine/README.md#rebuilding-from-design-source) | Rebuilds reference ZIP, independent LVS, GDS/OASIS checks, and test ZIP from width + pinned DEF. No promote/ship authority |
| `tt-inspect` | — | required | [Re-inspect reference shuttle](adapters/undine/README.md#reference-shuttle-re-inspection) | Verifies optional submission ZIP and independent LVS against reference ZIP; writes XML, diff, and [test ZIP](adapters/undine/README.md#test-zip) outside chip |
| `tt-repo-check` | chip / undine / mock | required | Role-based repository identity & origin diagnosis (offline by default; read-only `--online`) | Accepts arbitrary valid GitHub chip/TT names (no `prism-` prefix required), blocks protected PRISM engine/template/mock repos and token-embedded URLs |
| `tt-rename-check` | chip / undine | required | Verify GitHub repository rename by ID/owner/SHA and optionally record an append-only Personal alias | Preserves `owner.json` and historical signatures untouched; distinguishes dev vs TT submission rename impacts |
| `tt-chip-import` | — | required | Read-only intake validation of an existing Tiny Tapeout repository without renaming | Validates `info.yaml` v6, `uses_vapwr`/`uses_3v3`, digital ports, or analog/3.3 V `ua[0..5]` plus real binary GDSII top-cell inspection (`--allow-missing-gds` marks `gds_verified: false` / `ready_for_submission: false`) |
| `tt-chip-stage` | — | required | Stage shuttle-pinned Tiny Tapeout preview ZIP (`preview_zip`) and workflow outside chip repo | Supports `digital` and `custom_gds` flows (requires valid matching GDSII top cell); normalizes to `uses_vapwr`; warns on push-triggered template workflows/Pages; never pushes or publishes |
| `tt-chip-verify` | — | required | Verify `tt_submission` ZIP (`digital` or `custom_gds`), strict JUnit precheck `results.xml` (`--precheck-gds-sha256` required), and optional shuttle record | Rejects malformed XML, missing/mismatched precheck GDS SHA-256, unknown revisions, cross-shuttle reuse, path traversal, and PR merge SHA substitution; emits `unverified_local_archive` without verified Actions `--artifact-id` + `--artifact-sha256`; `can_tapeout: false` |
| `undine-work` | undine | required | Check unlock, measure, and verify receipts/CI for [Personal DAC Work](../../docs/undine-work.md) | Read-only on design; saves outside chip. Nominal results only; no L3 pass |
| `hg1-decision` | undine / chip | required | [Personal HG1 state and authority](../../docs/personal.md) | Prepares unapproved card (`undine`); supports `--activate`, `--status`, `--latest`, and Gate-side `--export-freeze-attestation` / `--freeze-attestation-out` for isolated `prism-worker` verification |
| `hg1-trustful` | undine / chip | required | [trustful device-key operations](../../docs/trustful-hg1.md) | Gatekeeper registration, `--inspect`, `--decision`, `--activate` (optional `--freeze-attestation-out`), `--latest`, and `--revoke` (invalidates exported freeze attestations). Cannot be used on Strict registrations |
| `hg1-request` | mock / undine | required | Create HG1 verification request ([Mock](../../docs/phase0-ci.md) · [Undine](../../docs/undine-hg1.md)) | Requires submission and external pins. Dry-run default; `--branch` creates local ref only. No approval/unlock |
| `work-receipt` | mock | required | [Pre-change full-corner measurement](../../docs/work-pr.md) | Regenerates Mock receipt only. Dry-run default; `--branch` local only. Isolated tests only |
| `gate-ci` | mock / undine | optional | Re-measure PR test merge ([Mock](../../docs/work-pr.md) · [Undine](../../docs/undine-hg1.md)) | Detects Mock HG1/Work/receipt/Level 1 and Undine HG1/DAC Work from diff. Exit 1 on fail/block, 2 on invalid input. `--actions-receipt` for pinned runners only |
| `ci-verify` | mock / undine | required | External CI verification ([Mock](../../docs/phase0-ci.md#verifying-the-latest-external-run) · [Undine HG1](../../docs/undine-hg1.md)) | Reads GitHub; requires pinned engine, local replay, and latest attempt match. Exit 2 on mismatch/unknown. Agreement is not approval |
| `review` | mock / undine | optional | Mechanical HG1 / HG2 check and review brief | Read-only on chip; [Undine HG1](adapters/undine/README.md) saves measurements outside chip. `--dac-numerics` is diagnostic-only. Exit 1 on `blocked`/`vetoed` |
| `distill` | mock | optional | Extract valid measurements with `--extract` | Read-only. Zero measurements → `blocked`, exit 1 |
| `epoch-init` | mock | optional | Preview an already-declared next-epoch HG1 | Read-only; does not mutate state or history. Same exit codes as `review` |
| `oracle-l1` | — | optional | Run chip `verify/` L1 oracle (`prism.l1-measurement/v1`) in read-only sandbox | Read-only on chip. Exit 0 when `blockers: []`, 1 on blockers, 2 on error. No approval authority |
| `oracle-work` | — | optional | Run HG1-frozen `verify/` Work oracle (`prism.work-measurement/v1`) | Enforces `write_scope`, frozen `verify/` hash, and HG1 Freeze (via Personal ledger or Gate-signed `--freeze-attestation` / `PRISM_FREEZE_ATTESTATION`); optional `--artifacts-out`. Exit 0 on `Pass`, 1 on `Fail`, 2 on violation/error |
| `oracle-dag` | — | optional | Evaluate generic chip Merkle DAG, dispatch Works via Dependency-Frontier (`--scheduler frontier`, default) or Wave scheduler with 0ms Early Cutoff, run optional `integration_gate` (`I_top`), and propose Meso Level-1 transfers | Supports Gate-signed `--freeze-attestation`, `--receipts-in`/`--receipts-out` (preserving `integration_results`), `--artifacts-out` (`artifact_manifest.json`), and `--pr-merge` CI mode. Exit 0 on clean pass, 1 on fail, 2 on violation |
| `hg2-layer0` | — | optional | Deterministically convert `oracle-dag` JSON (+ archived artifacts) into a validated Layer-0 HG2 signoff JSON for `hg2-dossier` | Requires real verified GDS/PEX hashes (no synthetic fallback), binds `--artifacts-dir` against `dag_report.artifact_manifest_sha256`, and enforces compute budget hard caps (`--spent-cpu-minutes`, `--spent-usd-cents`, `--spent-tokens`). Exit 0 when `all_can_tapeout: true`, 1 otherwise |
| `hg2-decision` | chip | required | Chip/v1 Personal HG2 preflight (`--inspect`), Strict challenge prep (`--prepare-challenge`), signing (`--decision`), and pre-ship verification (`--verify-preship`) | Rebuilds `hg2_manifest.json`, verifies active HG1 Freeze and archived artifacts; Strict mode requires two-phase `--prepare-challenge` → `--challenge-sha256` + `--webauthn-assertion` (TTL + single-use replay guard); `can_ship: true` requires verified Strict YubiKey signature |
| `hg2-dossier` | — | optional | Build Canonical JSON `hg2_manifest.json`, `REVIEWER_AUDIT.md`, and `HG2_DOSSIER.md` | Pure 3-layer projection; never stores approval state. Exit 0 when ready/waivers, 1 when blocked |
| `interview` | — | optional | Run one Stage-1 specification interview turn (`--init` / `--answer` / `--decision-source human\|ai_recommended\|delegated`), update `intent_spec.json`, and append external `interview_log.jsonl` | Keeps logs outside the chip repo; displays 6-dimension table, self-scored warning, and remaining open questions. Exit 0 when ready, 1 while clarifying |
| `interview-check` | — | optional | Score Stage-1 Mixed-Signal IC specification ambiguity (`prism.intent-spec/v1`) across 6 weighted dimensions | Read-only. Unanswered `open_questions` always block readiness; prints 6-dimension table + self-scored warning. Exit 0 when ambiguity `<= 15%` and all dimensions pass; exit 1 otherwise |
| `ralplan-evidence` | — | optional | Run `verify/run_feasibility.py`, L1 Walking Skeleton, dry-run Work DAG, and 1-byte `write_scope` tamper probe in read-only sandbox | Writes optional `--output` outside chip repo. Short-circuits on `INFEASIBLE`. Exit 0 on `EVIDENCE_READY`, 1 on block Optional `--intent <external.json>` previews coverage and missing hard IDs without changing the exit status for valid input. |
| `ralplan-check` | — | optional | Verify Stage-2 `prism.ralplan/v2` records, executable Pre-Mortem bindings, cross-vendor Critic, and Macro Loop guards | Read-only against pinned commit snapshot. Exit 0 when `freeze_allowed: true`, 1 when blocked |
| `ralplan` | — | optional | Run, inspect, or collect headless Pre-HG1 ralplan sessions (`run`, `status`, `collect`) reading `--args <file>` directly without LLM mediation | Writes canonical `blueprint.json`/`challenger.json`/`critic.json`/`evidence.json`/`report.json` outside chip repo. Exit 0=consensus, 1=blocked/rejected, 2=timeout/stall, 3=internal error |
| `hg1-dossier` | — | optional | Compile SSOT-verified `[HG1]` PDR Review HTML, `HG1_REVIEW.md`, `evidence_graph.json`, and `hg1_manifest.json` | Pure Evidence Graph projection (`hg1_pdr`); never grants Freeze authority. Exit 0 when `freeze_allowed: true`, 1 when blocked |
| `compile-graph` | — | optional | Statically compile `dag.yaml` + `plan.json` + `budget.yaml` into `prism.compiled-graph/v1` (transitive `write_scope` overlays, blast radius, critical path) | Read-only (`--revision` or working tree). Fails closed on overlapping `write_scope` or plan drift |
| `pre-hg1-diff` | — | optional | Mechanically diff `governance/` and `verify/` limits, corners, and verification constants between two commits (`prism.pre-hg1-diff/v1`) | Read-only. With `--fail-on-relaxation`, exits 2 if any bound, corner, or constant was relaxed or removed |
| `spice-check` | — | optional | Validate a Builder-supplied SPICE subcircuit against injection, directives, negative values, and PDK model allowlists (`prism.spice-guard/v1`) | Read-only. Exits 0 when clean, 1 on any violation |
| `schema` | — | optional | List (`--list`), export (`--name`), or two-stage validate (`--validate`) canonical JSON Schemas for all 12 PRISM AI deliverables | Dynamically binds `plan.json` `write_scope` / `Work` / assigned model enums when `--root`/`--work` is given. `--validate` exits 0 if valid, 1 with `repair_instruction` if invalid |
| `toolchain` | — | optional | Plan (`plan`) pinned `toolchain.lock.json` or verify (`check`) chip-declared PDK and EDA tool versions via external recipes ([Toolchain Guide](../../docs/toolchain.md)) | Read-only on chip repo; `plan` writes external `toolchain.lock.json`; `check` exits 0 when PDK/EDA/smoke checks pass, 1 otherwise |
| `oracle-amend` | — | optional | Approve (`approve`) or list (`list`) owner-signed post-HG1 Oracle Amendments (`verify/*` bugfixes within per-Epoch cap, H-3) | External signed hash-chained ledger; spec/budget/contract edits rejected |

Undine `review` supports Epoch 1 `hg1_skeleton` only. `--dac-numerics` is DAC-only and requires `--json`. Follow mode-specific guides for extra flags on `hg1-request` and `ci-verify`. Use `undine-work --receipt` for external DAC Work verification.

## Chip Compute Budget and Layer 0 Migration

- **Before HG1** set `compute_budget.pre_hg1_max_cpu_minutes` independently of the Epoch's `max_cpu_minutes` (each 1–1,000,000). If omitted, the pre-HG1 limit is the greater of 15 minutes and one tenth of the Epoch limit rounded down. Increasing a limit still requires permission.
- Reuse the same external `ralplan-evidence --pre-hg1-budget-ledger PATH` for cumulative usage and check timings. A single manual invocation without a ledger tracks only that pass. The authenticated ledger records usage and durations. It cannot restore a passing result. After raising a limit repeat the checks.
- Inspect `pre_hg1_estimate` for the sampled Work, known costs and unknown checks. When known costs alone reach the remaining time, `PRE_HG1_BUDGET_INSUFFICIENT` stops before measurement. Actual usage reaching the limit gives `PRE_HG1_BUDGET_REACHED`. The comparison uses milliseconds. Unknown durations alone do not stop execution. A forced process kill can interrupt the debit, so verify usage before retrying after an abnormal shutdown.
- Work cache reuse requires matching commit and sandbox inputs. The sampled Work and configured integration checks are measured again. Use `--no-cache` after changes to the external tool environment.

- **Work ledger recovery** — Keep trial history, its `.budget.json` sidecar and lock records together. A second process using the same accounting path stops immediately. After interruption or loss, recover a consistent, verified set of records before resuming. A missing measurement is unknown. Token and currency counters are supplied accounting inputs, without live provider metering. An unknown metered charge is omitted from `usage` and listed in `unmeasured`. Search checks the available counters. Formal HG2 needs verified usage. A fully recorded Oracle failure can be retried within budget. Never remove `.lock` markers to clear an interrupted run. Keep the same OS account and home directory for read-only receipt mirrors under `~/.local/state/prism/receipt-budgets`.
- **Compute accounting:** For consecutive runs in the same exploration, reuse the same external accounting path via `--budget-ledger` (exposed on `oracle-work`, `oracle-dag`, `hg2-layer0`, and `hg2-decision`), `--trial-ledger` (`oracle-work` / `oracle-dag` / `hg2-layer0` / `hg2-decision`), or `--receipts-in` (`oracle-dag`). Exploration commands (`oracle-work`, `oracle-dag`) create or atomically update `--budget-ledger`; read-only verification commands (`hg2-layer0`, `hg2-decision`) fail closed if an explicitly supplied `--budget-ledger` does not exist and enforce frozen `stop_pct` / per-Work attempt limits without mutating the ledger. Keep the accounting sidecar with the trial ledger or receipts. Inspect `oracle-dag` / `oracle-work` JSON's `compute_budget_status` for cumulative usage and stop state; an execution stopped by the compute budget exits 2. A successful `oracle-dag --status-only` query exits 0 even when the reported state blocks execution.
- Pi supplies `--review-context` to `schema --validate critic_review` for prior issue answers. This file contains `prior_issue_ids` and the `current` iteration evidence. RALPLAN checks the references again before human review.
- For an HG2 audit with failed Layer-0, use `prism schema --validate hg2_reviewer_audit --input <audit> --layer0 <layer0>`. The same candidate must remain blocked. Without Layer-0, each negative integrity answer needs an explicit mapping to supported findings.
- For a complete condition report use `prism pre-hg1-diff --root . --base <commit> --full-out <new-external-file> --json`. Standard output remains a bounded preview. The file contains every record and complete before/after values. For Pi, supply `approved_relaxations_path` as the path to an external JSON array of authorized `file`, `target`, `before` and `after` records from that report. Reuse the same cache or resume directory across runs. Unclassified verification edits, predicates replaced with unconditional passes, and removed or trivialized assertions use whole-file SHA-256 values. If an old permission no longer matches, generate a new full report and review the changes before granting permission again.
- The exploration warning applies at the warning percentage, the stop applies above the stop percentage, and the next attempt may never exceed the absolute attempt limit. Pre-HG1 CPU stops at the cap. PEX deviation and repeated Oracle failures are review criteria where enforcement is unavailable. Unmetered tokens or charges are unknown. Reuse the external ledger for continuations.
- **Official HG2 decision & R3 migration:** `hg2-decision` unconditionally enforces Gate-authoritative `--verify-fresh` together with `--hg1-manifest` inside the `Personal` lock (`--dag-report` is an auxiliary deterministic cross-check only; `ci_signoff_sha256` is the audit pointer to that original `dag_report`). Previously saved Layer 0 JSON is not recomputed automatically. Rerun `hg2-layer0` with the matching DAG report, HG1 manifest, and verified artifact archive before using the JSON for `hg2-dossier`. If the old inputs lack verified top-level integration artifacts, regenerate the DAG report and archive first; per-Work artifacts do not substitute for final GDS/PEX.

## Implementation Map

| Area | Module responsibilities |
|---|---|
| Chip oracles and compute accounting | [oracle_runner.py](prism_runtime/oracle_runner.py) orchestrates runs; [oracle_tree.py](prism_runtime/oracle_tree.py) hashes the frozen `verify/` tree; [oracle_sandbox.py](prism_runtime/oracle_sandbox.py) handles isolated execution and accounting persistence; [oracle_receipts.py](prism_runtime/oracle_receipts.py) handles receipt reuse; [oracle_artifacts.py](prism_runtime/oracle_artifacts.py) archives artifacts and emits progress. [compute_budget.py](prism_core/compute_budget.py) owns compute limits and accounting policy. |
| Tiny Tapeout evidence | [tt_xml.py](prism_runtime/tt_xml.py) parses precheck XML into types shared by [evidence_types.py](prism_core/evidence_types.py); [gds_reader.py](adapters/gds_reader.py) inspects binary GDSII. |
| Review and dashboard | [evidence_graph_hg1.py](prism_core/evidence_graph_hg1.py) and [evidence_graph_hg2.py](prism_core/evidence_graph_hg2.py) build the respective graphs; [evidence_projection.py](prism_core/evidence_projection.py) produces review views, and [dashboard_progress.py](prism_runtime/dashboard_progress.py) projects live progress. |
| Pre-HG1 | Core validates feasibility and independent review in [pre_hg1_feasibility.py](prism_core/pre_hg1_feasibility.py) and [pre_hg1_ralplan.py](prism_core/pre_hg1_ralplan.py); Runtime runs oracle controls in [pre_hg1_controls.py](prism_runtime/pre_hg1_controls.py) and assembles the PDR bundle in [pre_hg1_bundle.py](prism_runtime/pre_hg1_bundle.py). |

## Configuration and Invalidation

- **Managed boundary**: `generated()` in [scaffold.py](prism_runtime/scaffold.py) renders `AGENTS.md`, `SKILL.md`, `.gitattributes`, `.worktreeinclude`, Pi config (`modelAliases`), 5 wrappers, and the CI caller from `prism.json` (legacy `governance/project.json` fallback; differing duplicates fail closed). Unknown files under `.pi/`, `workflows/`, or `.github/workflows/`, or symlinks at managed paths, are stop conditions. `sync` never edits designs, budgets, or `AGENTS.local.md`.
- **Trust roots**: `sync --check --ci-sha` compares chip manifests against external expectations; omitting `--ci-sha` checks internal consistency only. [doctor](prism_runtime/doctor.py) checks pinned Git blobs, dependencies, and full workflow text, rebuilding an offline temp env from the verified npm lockfile. Before the initial commit it checks initial inputs and file counts; afterwards it checks Git history and review inputs. Keep scratch files outside the chip regardless of `.gitignore`. Listing models is not an API connectivity test.
- **Unlock and validity**: In [dag.yaml](prism_runtime/templates/dag.yaml), `unlock` defines execution order and `bind(port)` defines validity dependencies; combined cycles are forbidden. Tightly coupled blocks belong in one Work. Every unlock path to L2/L3 Work must pass through `G1_walking_skeleton`, requiring `Frozen` at G1. [Floorplan](prism_runtime/templates/floorplan.yaml) and knowledge files also affect G1.
- **Re-verification**: [Merkle evaluation](prism_core/merkle.py) checks design, published values, kind, level, recipe, environment, directly bound port sets/values, and upstream validity. Missing history → `Unverified → verify`; invalidated → `Stale → reverify`; match → `Valid → keep`; locked or unverified upstream → `next: wait`. Inspect `locked_by` and `waiting_on` separately. A Git SHA change alone does not invalidate everything; if upstream re-passes with identical published values, downstream stays reusable.
- **Supported scope**: DAG syntax and executable circuit models are distinct. Mock measurements cover L3, one designated `design.json`, `C_if.spec`, own Work allocation, and published `budget` only. Inter-Work `bind(budget)` is allowed (budget-value dependency, not coupled electrical loading). Mock init/launch and HG1/HG2 target the 2-cell, 6-node signal model and cannot judge arbitrary circuits or real EDA.
- **Records**: `prism.snapshot/v1` and `prism.passes/v1` are Mock-only; Undine rejects non-empty pass histories. `records` keeps at most one latest pass per node. Work re-verifies inputs and measurements; budget checks re-verify conservation. Declaration receipts never substitute for Work passes.
- **Data format**: [Document loading](prism_runtime/documents.py) and [canonicalization](prism_core/canonical.py) enforce UTF-8, sorted JSON keys, preserved array order, and integers within ±(2⁵³−1). Floats, duplicate keys, explicit YAML tags, and aliases are forbidden. DAG scalars are strings; only budget and floorplan parse unquoted non-negative decimal integers as numbers.

The default Sol → Astra pair is a Mock-only exception with a warning. Otherwise PRISM checks known model families—OpenAI (`openai` / `openai-codex` / `azure-openai-responses`), Anthropic (`anthropic`), and Google (`google` / `google-vertex` / `google-ai-ultra` / `google-gemini-cli`)—rejecting unknown relays or same-family Reviewers. Name checks are not execution-host attestation.

The two OpenRouter models in [Bootstrap](../../BOOTSTRAP.md) map to Google; relay names alone never establish a separate vendor. `auto` and mutable aliases are rejected. Authenticate personally in Pi, verify via `pi --offline --list-models`, and never pass API keys into chips or GitHub Actions.

When `doctor --strict` fails, inspect the first failing check in `checks`: `engine` / `workflow` → external checkout, installed version, and SHAs; `workflow_host` / `entrypoints` → offline npm cache, registration order, and wrappers; `models` / `vendors` → Pi model list and role pairing. Never auto-repair `sync` diffs before checking trust roots and cause.

## Post-Init Mechanical Checks (Mock)

`CHIP` is a clean chip Git root; `PRISM_CLI` and `PRISM_CI_SHA` are pinned from [Bootstrap](../../BOOTSTRAP.md). These Epoch 1 checks are read-only and call no models.

```bash
"$PRISM_CLI" review --gate hg1_skeleton --mode mock --epoch 1 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```

Initial status is `ready_for_review`. Once G1 is frozen or Work history exists, re-running HG1 stops with `phase0_already_closed`. **On a fresh chip, both commands below normally exit 1**—do not chain them under `set -e`:

```bash
"$PRISM_CLI" distill --extract --mode mock --epoch 1 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```

```bash
"$PRISM_CLI" review --gate hg2_tapeout --mode mock --epoch 1 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```

[Review runtime](prism_runtime/reviews.py) reconstructs Git state, unlock conditions, write scope, and BuildSpec, then cross-checks an independent Mock re-measurement. `--submission` reads `facts_sha256` and structured responses from stdin (up to 64 KiB; response JSON up to 256 KiB) and rejects HEAD changes mid-review. See [Pi Extension](../pi-extension/README.md) for AI workflows, EDV, and artifacts.

Epochs range from 1 to 32. `epoch-init --mode mock --epoch 2 --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --from governance/knowledge/epoch_001.json` applies only when Epoch 2 declarations and the prior `KnowledgePacket.json` envelope (`packet`, `votes`, `sha256`) are committed. Relative paths resolve from `--root`; all prior Git history and votes are re-verified.

## Search Inputs and Outputs

These three commands are invoked by [Pi Type A search](../pi-extension/README.md). All require `--mode mock --node <Work> --base <pre-change SHA> --ci-sha <external workflow SHA> --json` (stdin JSON ≤ 100 KiB). `--base` and `--ci-sha` belong to different repositories.

| Operation | Input | Decision & Output |
|---|---|---|
| `prepare` | none | Baseline full-corner measurement (Stage 1), contracts, DUT, pinned TB, env, and applicable knowledge as `context` + `context_sha256` |
| `prepare --charter` | stdin `{context_sha256, charter}` | Validates matching Stage 1 Fail and search strategy; required by later calls |
| `try-design` | adds `topology_class, proposals` | Only `retry` allows another attempt; `passed`, `early_abort`, `infeasible`, `exhausted` are terminal |
| `select-winner --candidates -` | adds `lanes`; audit adds `audit: {selection_sha256, report}` | File path also supported. Re-verifies parents, charter, proposal history, designs, and measurements. `winner` is null before audit |

`prepare` returns `prism.search-context/v2` plus charter/audit `schemas`; `prepare --charter` returns per-strategy proposal schemas (`review`/`distill` also return `schemas` when analyzable). Schemas aid generation; final validation belongs to the CLI.

On retry, include the prior `retry` object on stdin and pass the host-held `retry_sha256` via `--retry-sha256`. Only the prior failure is re-projected from saved traces; Stage 1 and history are re-checked on every call, and `select-winner` / `work-pr` re-measure all trials without trusting the cache.

[Selection policy](prism_core/search.py) compares only terminal lanes passing all corners, builds the Pareto set over 4-axis cost and worst relative margin, and picks the maximum worst relative margin (tie-break: ascending area, current, power, noise, topology name). If the final full-corner failure violates budget only, ECO candidates are derived from the same measurements—never substituting for a pass.

## Generic chip HG1 review

`prism.ralplan/v2` records completed audits. `REVIEW_COMPLETE` allows human review only when `ralplan-check` also passes. REVISE, REJECT and serious Oracle findings remain visible to the owner. Read every round in `HG1_REVIEW.md`, including interrupted reviews and unresolved objections. If both flags are false on any assumption in any round, show all owner decisions and objections together. Require explicit acceptance of both lists with `--accept-review-dissent <review_acceptance_sha256>`. This cannot raise a budget. Otherwise, for chat approval with a nonzero `review_dissent_count`, obtain explicit human acceptance of the entire list and supply `--accept-review-dissent <review_dissent_sha256>` with the confirmed subject. Never infer acceptance. A human decision cannot waive a failed check or a required HG2 test. Re-run deliberation to migrate a v1 record.

## Reading the design reviews

Start with 判断 for the formal status, unresolved questions and changes since the last review.
Use 技術 for circuit boundaries, experiment scope and results, and 監査 for the complete
source records and digests. The same sections appear in Markdown and on the authenticated
Dashboard. An approval still requires the external gate procedure.

Both `hg1-dossier` and `hg2-dossier` accept optional display inputs. Keep these outside the
chip. No comparison file or note is discovered implicitly. Missing or unrelated display
inputs leave a warning in the report, without changing the verdict or signed documents.

| Option | Source |
| --- | --- |
| `--review-notes FILE` | Host annotations in the project owner's language |
| `--previous-dossier DIR` | Previous output directory of the same gate, project and Epoch |
| `--condition-diff FILE` | HG1 only, full output of `pre-hg1-diff --full-out` for the reviewed HEAD |
| `--hg1-dossier DIR` | HG2 only, frozen HG1 manifest and evidence graph named by the parent reference |

The host can maintain an external `review_notes.json` as design work progresses.
Summarize the question and evidence in short sentences, preserve disagreements and state
which experiment would settle them. Reference the original issue or assumption ID,
using its optional canonical `record_sha256` to detect revisions. For HG2 substitute
`candidate_id` and `worktree_ref` from the manifest for `commit_sha` and use the audit finding ID.

```json
{
  "project": "example",
  "gate": "HG1",
  "epoch": 1,
  "commit_sha": "replace with the full candidate commit",
  "items": [
    {"id": "A1", "category": "verify", "topic": "端子の余裕",
     "concern": "最小電源での電圧降下は未確認です。",
     "evidence": "理想負荷で計算。端子の寄生を除外。",
     "resolve": "端子モデルを加え最小電源で掃引する。"}
  ]
}
```

Use `research`, `verify`, or `decide` for a suggested assignment. For decisions include
`question` and `timing` (`now` or `later`). These annotations cannot change the formal
acceptance set. A common `topic` groups entries visually. `response` is editorial,
and the original reply remains in the appendix. Put optional advice in `recommendation`.

Optional diagram data in `architecture` has `blocks` (id, label, x, y, w, h, kind,
domain, boundary, state) and `wires` (from, to). Use integer coordinates. This is a
concept drawing only. Key each of the following lists by an explicit `id`.

| Notes list | Reference | Optional descriptions |
| --- | --- | --- |
| limits | Feasibility result ID | origin, basis, formula, losses, unknown, experiment, ideal_reserve in the recorded unit |
| alternatives | ADR option ID | title, performance, current, area, expansion, cost, reason, revisit |
| conditions | Full difference ID | reason, impact, permission and its scope |
| plots | Frozen plot ID | interpretation, hypothesis, experiment |

Use strings for decimals. Evidence labels SILICON, POST-PEX, SCHEMATIC, ANALYTICAL,
DOCUMENTED, HYPOTHESIS and UNKNOWN describe the cited source. A label does not certify
a result. Comparisons show recorded differences. A missing finding does not prove closure.
