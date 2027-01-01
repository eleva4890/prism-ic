**English** · [日本語](rev53-release.ja.md)

# PRISM Rev.5.4.1 alpha scope and migration

Rev.5.4.1 (package version 0.3.1, tag `v5.4.1`) is an alpha release for evaluating the design and verification workflow for generic chips (`chip`) across Epoch 1 and signed Epoch 1 → 2 transitions. The full workflow through fabrication submission has yet to be demonstrated on a real chip.

Operational acceptance requires independent deliberation, personal approval, Work PR checks, an HG2 review and pre-ship verification on a derived project. A fixed reference design (`undine`) or the official template's distribution checks alone cannot exercise these paths.

## Rev.5.4 evidence boundary

Rev.5.4 preserves the Rev.5.3.3 margin, coverage, and resume boundary rules: known violations appear alongside incomplete coverage, a pass with zero margin remains distinct from a violation, Evidence Graph claims and contract requirements use different denominators, and paired limits for the same unit, measurement window, and calculation use scale-aware comparison.

For repeat SPICE PEX extraction from an identical GDS (`final_gds_sha256` byte-identical with passing independent LVS), reconciliation requires strict zero-drift electrical equivalence under `design_contract.pex_policy` (synthetic and unit verification do not replace live Gatekeeper re-extraction on a physical chip).

Resume checks checkpoints in both `cache_dir` and `resume_dir`. A surviving baseline still requires ancestry and condition checks. If only a marker or checkpoint survives, restore the original baseline. Older caches missing the baseline, marker and checkpoint cannot be distinguished from a first run. Verify the original baseline commit and recheck the diff.

The HG2 dossier reads condition measurements reconciled by Layer 0. A zero physical margin denotes a pass exactly at the limit. Check execution, measurement validity, mandatory requirements and HG1 traceability have distinct denominators. Unmatched rates are unavailable. Display changes leave the signed decision unchanged.

The generic synthetic DAC4 exercise covers local diagnostics with a real PDK. Repeat extraction from identical GDS has produced different resistor networks and waveforms. Replaying a fixed extracted model does not demonstrate re-extraction. This exercise does not establish independent deliberation, a new owner-approved HG1, a formal DAG, HG2 audit, Gatekeeper remeasurement or hardware-backed Strict signing.

## Changes in Rev.5.4.1

- **Pinned Pi 1.10.0 → 1.12.0 upgrade**: Updates `ci/pi` and `packages/pi-extension` peer pins to Pi `1.12.0` (`semver 7.8.6` ReDoS fix), excludes non-chat `classifier` / `image` model entries in `prism doctor` RPC model discovery, and rejects reused isolated `HOME` directories containing prior `.pi/workflows` or `.pi/agent/sessions` history before foreground HG2 audit launch.

## Changes in Rev.5.4

- **Order-invariant SPICE PEX equivalence (`BF-1`)**: Reconciles re-extracted SPICE netlists from an identical GDS with passing independent LVS under strict zero-drift electrical equivalence (`pex_policy`), rejecting severed ports, dangling active stubs, unported substrate islands, unsafe directives, and missing `C` extraction.
- **Generic chip Epoch 1 → 2 transition (`BF-2`)**: Unlocks signed `prism epoch-transition` bound to an Epoch 1 HG2 `NextEpoch` / `EarlyPivot` ballot with `epoch_lineage`, `prism/verification/epoch-2`, Lean 4 cross-epoch guards, and `classify_ci_pr()`. Epoch 3 and later remain held.
- **Generic toolchain lock to JIT EDA runner (`BF-3`)**: Connects frozen `governance/toolchain.json` locks to disposable self-hosted JIT runners and `prism-chip-gate.yml` provenance verification via `prism toolchain ci-check`, `tools/worker/build-eda-runner.sh`, and `ci/chip_runner.py`.
- **Review display and deduplication (`BF-4`)**: Normalizes multi-axis / 2D sweep deduplication keys in `display_scorecard()` and displays assigned `Waiver` IDs in HG2 Chapter 7.
- **HG2 audit pipeline hardening (`Wave 1`)**: Adds `findings[].basis` (`counterexample` / `insufficient_evidence`), subset integrity-finding links, Gatekeeper-recomputed bounded structural/reference repair (`chip` mode), `prism launch --work-review --dry-run` and `handoff --dry-run` preflight checks, fail-closed 256 KiB audit context excerpts (`governance/`, `:Lstart-Lend`, `#symbol`), and canonical fail-closed `--review-notes` verification.

## Changes since Rev.5.2

- HG1 separates mechanical prerequisites, completed deliberation, technical objections and human decisions. Reviewers reassess their own findings. Serious dissent and unresolved assumptions require explicit acceptance. At HG2, check each adopted obligation against evidence from the final candidate.
- Review dossiers highlight the decision and major risks, with links to audit proposals and original records. `hg1-precheck` and `work-controls --diagnostic` help prepare the contract. The full checks and independent review remain required.
- CPU time is advisory. CPU caps and the HG2 reservation are gone. Physical budgets, authenticated attempts, amendment limits, timeouts, isolation and signature checks remain enforced.

## Migration and limits

Keep frozen projects on their original release with their existing signatures, ledgers and evidence. For an unfrozen project, preserve the original and remove `compute_budget` from `governance/plan.json` in a copy. Reconfirm Work attempt limits and exit conditions. Follow [onboarding](agent-onboarding.md) and the [design contract guide](rev51-design-contract.md) to synchronize and rerun diagnostics. `sync` does not migrate project plans or verifiers.

Trustful HG2 pre-ship verification is a rehearsal with `can_ship=false`. Strict hardware acceptance, manufacturing submission and Epoch 3 and later transitions for generic chips remain outside this guarantee. For recovery, inspect the original pinned release with its matching inputs and preserve the full history.
