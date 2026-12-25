**English** · [日本語](budget-proof.ja.md)

# Lean 4 Proof of Budget Conservation and Composition

[Overview](../README.md) · [Budget Audit](../packages/prism-cli/examples/atomic/BUDGET.md) · [HG1 Proof](hg1-proof.md)

**Scope: aggregation, rounding, and Level 1 transfer arithmetic in [Core budget policy](../packages/prism-cli/prism_core/budget.py).** Does not prove measurement accuracy, independent-noise physics, or receipt authenticity. Level 1 transfer is Mock-only and grants no apply or approval authority.

## What Is Proven

[Budget.lean](../formal/budget/Budget.lean) proves the following for arbitrary block counts and magnitudes:

- `blocks_compose`: if each block's measurement fits its allocation and allocations fit the chip total, then measured totals also fit—for both Sum and RSS.
- `used_verdict`, `root_spec`, `le_root`: ceiling-rounded usage agrees with unrounded verdicts (comparing exact sums of squares for RSS).
- `ceil_verdict`, `ppm_sign`: coarse-unit ceiling (e.g. pW → nW) neither hides nor fabricates overruns; floored ppm margin is negative iff a constraint is violated.
- `leave_best`, `leave_none`: donor retention after transfer is the largest integer preserving the total and meeting donor measurement; rejection proves no valid retention exists.
- `prior_counts_safe`: an accepted transfer guarantees every pair in prior history was within the bidirectional limit.
- `transfer_safe`, `transfer_closes`: accepted transfers preserve all chip limits, satisfy receiver demand and donor measurement, leave other blocks untouched, and close chip-wide measured totals when other blocks fit.
- `step_bounded`, `chain_bounded`, `pairs_length`: arbitrary transfer sequences preserve limits; with ≤ 2 transfers per unordered pair, at most n(n−1) transfers can ever be accepted across n blocks.

## Boundary With Production Code

Production code does not execute Lean output; [check.py](../formal/budget/check.py) compiles the proven definitions and compares them directly against Python:

| Lean | Production | Cross-Checked Inputs |
|---|---|---|
| `used`, `Fits`, `total` | `budget.combine` | All small combinations, perfect-square boundaries, near 2^53 safe-integer limit |
| Ceiling & ppm | `dac_work.audit`, `atomic._ppm` | Unit boundaries, positive/negative margins, fixed-seed random cases |
| `transfer` | `budget.transfer` | Sequential 2–4 block transfers (accept/reject) plus 128 cases swapping history to another pair's limit overrun |

Production rejects sums ≥ 2^53 (checked on boundary inputs). Pre-transfer receipt, epoch, and Git replay checks live in [test_eco.py](../packages/prism-cli/tests_legacy/test_eco.py). For the [reference buffer bank](buffer-bank.md#budget-and-integration), `applicable_iff` and `veto_stops` cross-check all 64 truth-table combinations against `meso.apply_allowed`.

## Reproducing the Proof

Uses the same environment and allowed axioms as [HG1 Proof](hg1-proof.md#reproducing-the-proof). Run from the repository root:

```bash
python3 -I -B formal/budget/check.py
```

Update Lean definitions and proofs whenever changing axes, aggregation rules, pair limits, or transfer arithmetic.
