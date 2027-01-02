**English** · [日本語](hg2.ja.md)

# CanTapeout and HG2

[M7 Completion Criteria](roadmap.md#completion-criteria) · [Applying to a Real Chip](roadmap.md#applying-to-a-real-chip) · [Boundary With M8](roadmap.md#boundary-with-m8)

## Currently Usable Scope

[tt-stage / tt-origin](../packages/prism-cli/adapters/undine/README.md#reference-shuttle-staging-and-origin-verification) and [tt-inspect](../packages/prism-cli/adapters/undine/README.md#reference-shuttle-re-inspection) inspect reference-only artifacts and emit `hg2_inventory` plus [clear area metrics](../packages/prism-cli/adapters/undine/README.md#clear-area-and-density-scope). Shuttle 26e is closed and reference-only; chip-wide fill density remains `Incomplete`, and neither 26e nor 27a preview results can enter production HG2.

## Shared Decision Rules

When a generic chip audit marks an integrity check false, add its name to `integrity_finding_ids` with the IDs of the supporting findings. Each finding needs an `evidence_ref`. A finding may support more than one check if listed for each. All-positive audits need no map. A Layer 0 hard failure still blocks shipment even if the audit is incomplete.

[gates.py](../packages/prism-cli/prism_core/gates.py) recomputes node validity (`Valid`, `Fail`, `Unverified`, `Stale`, `Blocked`) from protected measurements and the frozen DAG, requiring all measurement nodes to descend from Frozen G1 and reach final Integration (separate from search-time [merkle.py](../packages/prism-cli/prism_core/merkle.py)). [decision.py](../packages/prism-cli/prism_core/decision.py) enforces latest-CI agreement, `CanTapeout`, human decision authority, and exact role/SHA-256 agreement across all reviewed artifacts (3 ZIPs for DAC: submission, test, independent LVS). Multi-Work DAG branching/merging is verified in [test_gates.py](../packages/prism-cli/tests/test_gates.py).

## Isolated Evaluation and Signing

[hg2.py](../packages/prism-cli/prism_core/hg2.py) evaluates single-Work DAC by pinning repo/Epoch/commit/Engine/CI/Freeze/inputs/tile/submission, recomputing [electrical & budget checks](../packages/prism-cli/prism_core/dac_work.py) from full-tile 27-corner data, verifying [independent LVS](../packages/prism-cli/adapters/undine/README.md#reference-shuttle-re-inspection) and [final mask DRC/antenna](../packages/prism-cli/adapters/undine/README.md#final-mask-inspection), checking latest CI + open shuttle window, and setting `can_tapeout=true` only when blockers are empty.

[hg2_review.py](../packages/prism-cli/prism_runtime/hg2_review.py) locks Strict registration and signs `prism.webauthn-hg2/v2` via [webauthn.py](../packages/prism-cli/prism_runtime/webauthn.py) (re-fetching and comparing all state before and after signing; no trustful path):

| Choice | Extra Requirements | Effect in Isolated Check |
|---|---|---|
| `Ship` | `CanTapeout` | Records latest decision; enables pre-ship check |
| `NextEpoch` | `CanTapeout` | Selects next Epoch |
| `EarlyPivot` | Not `CanTapeout`, recomputed over-limit counterexample, exact missing list, reason | Selects next Epoch |
| `Reject` | Reason | Rejects candidate |
| `Hold` | None | Holds without advancing |

## Human Confirmation Boundary

[hg2_dialog.py](../tools/yubikey/hg2_dialog.py), [hg2_link.py](../tools/yubikey/hg2_link.py), and [hg2_session.py](../tools/yubikey/hg2_session.py) connect Windows to `prism-gate` (`/opt/prism-hg2/run`) over stdio with mutual repo/Engine/CI/subject/code digest checks, reading only owner-private [hg2_originals.py](../packages/prism-cli/prism_runtime/hg2_originals.py) (`submission.zip`, `test.zip`, `independent-lvs.zip`, `rationale.json`, `authorization.json`). Windows independently recomputes the WebAuthn challenge before prompting Windows Security (`RP = prism-hg1.invalid`; 10-min review timeout). Verified via [test_hg2_display.py](../tools/yubikey/test_hg2_display.py).

## Early Pivot Counterexamples

`counterexample(brief, key)` selects a strict numeric overrun (area, static current/power, or frozen risk limits) verified independently by Gatekeeper and dialog—never bare VETO or unbacked failures.

## Design History and Protected Inputs

[undine_work.py](../packages/prism-cli/prism_runtime/undine_work.py) and [dac_source.py](../packages/prism-cli/prism_core/dac_source.py) verify every post-HG1 commit touches only `workspace/cells/W_dac/design.json` and that resetting the design reproduces the HG1 contract hash. [hg2_review.py](../packages/prism-cli/prism_runtime/hg2_review.py) recomputes this across all 5 verification points.

### New HG1 Pinning Manufacturing Conditions

Tested with disposable keys in [test_hg2_ceremony.py](../tools/yubikey/test_hg2_ceremony.py) ([dac_release.py](../packages/prism-cli/prism_core/dac_release.py), [undine_phase0.py](../packages/prism-cli/prism_runtime/undine_phase0.py), [dac_tile.py](../packages/prism-cli/prism_runtime/dac_tile.py)): production `governance/contract.json` (`reference_only=false`, excluding 26e/27a) pins shuttle, window, submission repo/caller, LICENSE, full-tile test list, and risk limits under a fresh HG1 Freeze.

## Audit and Watchlist Verification

[assurance.py](../packages/prism-cli/prism_core/assurance.py) computes `review_facts_sha256` and requires a full 5-axis [AuditReport](../packages/prism-cli/prism_core/analysis.py): `VETO` fails the Work; stale measurements trigger `review_stale`. [dac.py](../packages/prism-cli/prism_core/dac.py) derives Watchlist status strictly from observations (never self-reported `watch.*`).

### Obtaining Foreground Audit

[hg2_audit.py](../packages/prism-cli/prism_runtime/hg2_audit.py) generates a ≤ 256 KiB request; [Pi foreground audit](../packages/pi-extension/README.md#independent-work-audit) invokes a cross-vendor `prism-reviewer` once; Controller hands off only the 5 run files via `prism_runtime.handoff --work-review`; Gatekeeper verifies UID, session, vendor separation, and prompt facts across all 5 checks.

## DAC Dependency Evaluation

[dac_gates.py](../packages/prism-cli/prism_core/dac_gates.py) compiles [dag.yaml](../packages/prism-cli/prism_runtime/templates/dac/dag.yaml) and [dac_tile.py](../packages/prism-cli/prism_runtime/dac_tile.py) regenerates all 27 corner decks via [dac_rc.py](../packages/prism-cli/adapters/undine/dac_rc.py), evaluating `W_dac` → `A_budget_check` → `I_dac` (issuing ports and `verification_key` only for `Valid` nodes).

## Submission Re-measurement

`recheck_submission` in [tt_inspect.py](../packages/prism-cli/prism_runtime/tt_inspect.py) regenerates OASIS and test ZIP directly from submission bytes and checks [dac_submission.py](../packages/prism-cli/prism_core/dac_submission.py) (18 checks on both formats, 6-layer clear area, and exact 1 nm² met4 parity with Work area).

## Submission Origin and Design Binding

[tt_origin.py (runtime)](../packages/prism-cli/prism_runtime/tt_origin.py) and [tt_origin.py (core)](../packages/prism-cli/prism_core/tt_origin.py) recompute Git object IDs for all 7 submission-repo files and verify the private repo's `main`, latest manual first-attempt run, jobs, and artifact SHA-256 across double-reads.

## Independent Re-measurement Verification

[hg2_ci.py (runtime)](../packages/prism-cli/prism_runtime/hg2_ci.py) and [hg2_ci.py (core)](../packages/prism-cli/prism_core/hg2_ci.py) double-read GitHub ([run attempt](https://docs.github.com/en/rest/actions/workflow-runs#get-a-workflow-run-attempt), [attempt jobs](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt)) on every check point, matching protected `authorization.json` (`request_sha256`, `run`, `attempt`, `runner_id`), pinned labels (`self-hosted` + `prism-undine-ephemeral-v1` and `ubuntu-24.04`), and recomputed receipt job name.

## Reference Rehearsal

[hg2_measure.py](../packages/prism-cli/prism_runtime/hg2_measure.py) and [hg2_rehearsal.py](../packages/prism-cli/prism_runtime/hg2_rehearsal.py) (with [prism-hg2.yml.in](../packages/prism-cli/prism_runtime/templates/prism-hg2.yml.in) and [dac_rehearsal.py](../packages/prism-cli/prism_core/dac_rehearsal.py)) run the 26e rehearsal on maintainer-only private repos (`eleva4890/prism-dac4-tt-rehearsal` and `eleva4890/prism-dac4-hg2-rehearsal`) via [HG2 reference supply](runner-qualification.md#hg2-reference-supply), returning only the 6 measured checks (`can_tapeout=false`).

## Submission and Test ZIP Checks

[tt_archive.py](../packages/prism-cli/prism_runtime/tt_archive.py) verifies all 9 files of `custom_gds` ZIPs across all 5 check points (requiring a distinct run from independent CI), while [dac_test.py](../packages/prism-cli/prism_core/dac_test.py) verifies [test.zip](../packages/prism-cli/adapters/undine/README.md#test-zip) regeneration and Yosys port SAT observations.

## Latest Decision and Pre-Ship Check

Verified in [test_hg2_ceremony.py](../tools/yubikey/test_hg2_ceremony.py): `ceremony` stores one latest decision in `hg2/current.json` (`can_ship=false` immediately after signing); `preflight` re-verifies signature, target, shuttle window, and all 3 ZIP byte streams twice, returning `can_ship=true` only at that exact instant.

## Production Prerequisites and Formal Proof Scope

Production requires a live `refresh` fetcher verifying independent CI and real shuttle status. [HG2.lean](../formal/hg2/HG2.lean) and [check.py](../formal/hg2/check.py) prove upstream validity, artifact role/hash agreement, 5-point target identity (32,768 combinations), EarlyPivot counterexample soundness, audit freshness, distinct generation/CI runs, and exclusion of reference/26e/27a shuttles; [test_hg2.py](../packages/prism-cli/tests_legacy/test_hg2.py) covers Python regression cases.

## Chip-Mode Strict YubiKey Two-Phase HG2 Ceremony

In `chip/v1` Strict mode (`hg2-decision --mode chip`), signing uses a single-use two-phase ceremony so `issued_at` never drifts between challenge generation and WebAuthn verification:

1. **Prepare challenge**: run `prism hg2-decision --mode chip --prepare-challenge <DECISION> --confirm-subject <subject_sha256> [--ttl-sec 300] ... --json` to persist a time-bounded, single-use ballot challenge in the Personal ledger and obtain `challenge_sha256`.
2. **Sign externally**: obtain the YubiKey WebAuthn assertion over `challenge_sha256`.
3. **Record decision**: run `prism hg2-decision --mode chip --decision <DECISION> --confirm-subject <subject_sha256> --challenge-sha256 <challenge_sha256> --webauthn-assertion <assertion.json> ... --json`. Replayed, expired, or modified-subject challenges are rejected fail-closed.

A BLOCK audit may document P1 findings without waivers for rework. These findings prevent tapeout even with a reviewer override. Every P1 still requires a matching waiver to proceed.

## Deterministic Obligation Reacquisition and Verification Boundary

For `design_contract` reviews, `prism hg2-layer0` accepts optional `--prior-holds <file>` and `--reacquire-out <file>` alongside `--artifacts-dir` (all external regular files; `--reacquire-out` cannot alias or overwrite any input file, hardlink, symlink, or path inside `--artifacts-dir` / `--amendments-folder`, and `--prior-holds` rejects FIFOs non-blockingly). The output (`prism.obligation-reacquisition/v1`, written atomically with mode `0600`) records `freeze_verified`, `results`, and—when `--prior-holds` is supplied—`transitions`, `next_results`, `unresolved_finding_ids`, and `released_hold_ids`:

- Chaining a prior `prism.obligation-reacquisition/v1` document verifies matching `frozen_commit`, `plan_sha256`, and `set(next_results) == set(results)`.
- Finding-backed `hold` states carry forward via `unresolved_finding_ids` and never clear when re-run against the same `archive_manifest_sha256`; clearing requires either a newly measured archive or explicit `resolved_finding_ids` in a `prism.obligation-hold-input/v1` envelope.
- Unfrozen dry runs (`freeze_verified: false`) never emit `released_hold_ids`.

Both `hg2-dossier` / `hg1-dossier` sheets and `chip_audit` review requests include a digest-bound `verification_boundary` (`prism.verification-boundary/v1`) separating completed deterministic numeric verdicts (`status` in `closed` / `failed`, verified against bound archive headers) from `unassessed_or_excluded` (pending/unverified numeric obligations, per-corner interior gaps, excluded boundaries, endpoint-justified axes, active idealizations, structural-only obligations, and unlinked obligations). In `chip_audit` packets, `compact_facts` projects the boundary by referencing `layer0.review_evidence.design_contract` while preserving `original_verification_boundary_sha256`.
