**English** · [日本語](rev53-release.ja.md)

# PRISM Rev.5.3.3 alpha scope and migration

Rev.5.3.3 (package version 0.3.1) is an alpha release for evaluating the design and verification workflow for generic chips (`chip`) in Epoch 1. The full workflow through fabrication submission has yet to be demonstrated on a real chip.

Operational acceptance requires independent deliberation, personal approval, Work PR checks, an HG2 review and pre-ship verification on a derived project. A fixed reference design (`undine`) or the official template's distribution checks alone cannot exercise these paths.

## Rev.5.3.3 evidence boundary

Rev.5.3.3 shows known violations alongside incomplete coverage. A pass with zero margin remains distinct from a violation. Evidence Graph claims and contract requirements use different denominators. Paired limits for the same unit, measurement window and calculation use scale-aware comparison.

Resume checks checkpoints in both `cache_dir` and `resume_dir`. A surviving baseline still requires ancestry and condition checks. If only a marker or checkpoint survives, restore the original baseline. Older caches missing the baseline, marker and checkpoint cannot be distinguished from a first run. Verify the original baseline commit and recheck the diff.

The HG2 dossier reads condition measurements reconciled by Layer 0. A zero physical margin denotes a pass exactly at the limit. Check execution, measurement validity, mandatory requirements and HG1 traceability have distinct denominators. Unmatched rates are unavailable. Display changes leave the signed decision unchanged.

The generic synthetic DAC4 exercise covers local diagnostics with a real PDK. Repeat extraction from identical GDS has produced different resistor networks and waveforms. Replaying a fixed extracted model does not demonstrate re-extraction. This exercise does not establish independent deliberation, a new owner-approved HG1, a formal DAG, HG2 audit, Gatekeeper remeasurement or hardware-backed Strict signing.

## Changes since Rev.5.2

- HG1 separates mechanical prerequisites, completed deliberation, technical objections and human decisions. Reviewers reassess their own findings. Serious dissent and unresolved assumptions require explicit acceptance. At HG2, check each adopted obligation against evidence from the final candidate.
- Review dossiers highlight the decision and major risks, with links to audit proposals and original records. `hg1-precheck` and `work-controls --diagnostic` help prepare the contract. The full checks and independent review remain required.
- CPU time is advisory. CPU caps and the HG2 reservation are gone. Physical budgets, authenticated attempts, amendment limits, timeouts, isolation and signature checks remain enforced.

## Migration and limits

Keep frozen projects on their original release with their existing signatures, ledgers and evidence. For an unfrozen project, preserve the original and remove `compute_budget` from `governance/plan.json` in a copy. Reconfirm Work attempt limits and exit conditions. Follow [onboarding](agent-onboarding.md) and the [design contract guide](rev51-design-contract.md) to synchronize and rerun diagnostics. `sync` does not migrate project plans or verifiers.

Trustful HG2 pre-ship verification is a rehearsal with `can_ship=false`. Strict hardware acceptance, manufacturing submission and formal Epoch 2 transitions for generic chips remain outside this guarantee. For recovery, inspect the original pinned release with its matching inputs and preserve the full history.
