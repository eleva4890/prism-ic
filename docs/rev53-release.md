**English** · [日本語](rev53-release.ja.md)

# PRISM Rev.5.3 · 0.3.1 release candidate

This candidate targets generic chips (`chip`) in Epoch 1. Operational acceptance requires independent deliberation, personal approval, Work PR checks, an HG2 review and pre-ship verification on a derived project. A fixed reference design (`undine`) or the official template's distribution checks alone cannot exercise these paths.

## Changes since Rev.5.2

- HG1 separates mechanical prerequisites, completed deliberation, technical objections and human decisions. Reviewers reassess their own findings. Serious dissent and unresolved assumptions require explicit acceptance. At HG2, check each adopted obligation against evidence from the final candidate.
- Review dossiers highlight the decision and major risks, with links to audit proposals and original records. `hg1-precheck` and `work-controls --diagnostic` help prepare the contract. The full checks and independent review remain required.
- CPU time is advisory. CPU caps and the HG2 reservation are gone. Physical budgets, authenticated attempts, amendment limits, timeouts, isolation and signature checks remain enforced.

## Migration and limits

Keep frozen projects on their original release with their existing signatures, ledgers and evidence. For an unfrozen project, preserve the original and remove `compute_budget` from `governance/plan.json` in a copy. Reconfirm Work attempt limits and exit conditions. Follow [onboarding](agent-onboarding.md) and the [design contract guide](rev51-design-contract.md) to synchronize and rerun diagnostics. `sync` does not migrate project plans or verifiers.

Trustful HG2 pre-ship verification is a rehearsal with `can_ship=false`. Strict hardware acceptance, manufacturing submission and formal Epoch 2 transitions for generic chips remain outside this guarantee. For recovery, inspect the original pinned release with its matching inputs and preserve the full history.
