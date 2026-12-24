**English** · [日本語](BUDGET.ja.md)

# Budget Audit — Chip-Wide Conservation and Level 1 ECO

[CLI](../../README.md) · [Atomic Gate](README.md)

`budget-audit` requires a clean Git HEAD and a valid `C_budget`. Initial estimates are reviewed at HG1; measurements here are synthetic Mock values. **Auditing never modifies budgets.** Reallocation proposals and branching are covered in the [isolated ECO demo](#isolated-level-1-demo).

## From Estimates to Full Measurements

Run the [isolated demo](budget_demo.py) from `packages/prism-cli`. It creates a separate disposable Git repo with simulated contracts, Freeze, and history—never reuse on real chips.

```bash
run=$(mktemp -d)/budget
uv run --locked python -m examples.atomic.budget_demo --output "$run"
python3 -m json.tool "$run/measured.json"
```

| File | Values Used | Area µm² | Current µA | Power µW | Noise µV | `check` |
|---|---|---:|---:|---:|---:|---|
| `estimates.json` | Both estimated | 1400 | 130 | 157 | 52 | Pending |
| `mixed.json` | Qualifier measured only | 1380 | 128 | 155 | 50 | Pending |
| `exhausted.json` | Frontend failure tracked separately | 1380 | 128 | 155 | 50 | Pending + flag |
| `measured.json` | Both measured after fix | 1360 | 130 | 157 | 49 | Pass |
| Limit | `C_budget.total` | 1800 | 150 | 180 | 60 | — |

The demo records only `qualifier`'s pass in history; `frontend`'s pass stays external unless supplied via `--gate` (which temporarily includes a HEAD-matching full Pass). [Audit replay](../../prism_runtime/audit.py) re-projects waveforms, results, evidence, and manifests from `trace.json` and compares every byte against `--evidence-sha256` stored from a trusted `gate-check` run (never recompute from the bundle itself). Re-projection is neither re-measurement nor signature verification.

## Reading Audit Decisions

1. In [budget.yaml](../../prism_runtime/templates/budget.yaml), `allocations` and `total` are published ports of `C_budget`; `estimates` are L1 estimates. `rules` and `max_eco_per_pair: 2` are fixed policy declarations, not tunable knobs. Each Work binds its allocation; `A_budget_check` binds all Work `budget` ports and `C_budget.total`.
2. `effective` takes per-axis worst values from `Valid` full receipts, falling back to estimates (flagging `Stale`). `slack = allocation − effective`. Estimate slack is never transferable.
3. [Budget policy](../../prism_core/budget.py) checks `allocated` and `forecast` totals separately: Sum for area/current/power, exact integer sum-of-squares RSS for independent RMS noise (30² + 38² = 2344 ≤ 60²). `sum_squares` and `remaining_squared` are decimal strings; display uses `used_ceil` (ceiling) and `remaining_floor` (floor). Conservation and transfer properties are [proven in Lean 4](../../../../docs/budget-proof.md).
4. Any overrun in allocated total, forecast total, per-Work allocation, or transfer history yields `Fail`; clean unmeasured items yield `Pending`; all measured yields `Pass`. **Always inspect `flags` separately.** Budget-check receipts issue only on all-measured, Pass, zero-flag states.

## Diagnosing Search Exhaustion

The demo saves an audit on failure (valid only in-process). `--exhausted` is mutually exclusive with `--gate` and applies only to trials on the current HEAD that violate budget alone with no valid pass receipt.

```bash
python3 -m json.tool "$run/exhausted.json"
```

`exhausted.forecast` is hypothetical and never replaces `forecast`. Here `frontend` is short by 5 µA / 8 µW while `qualifier` has 7 µA / 10 µW slack (`slack_transfer_candidate`), though the demo resolves it by redesign rather than reallocation.

| `eco[].route` | Meaning |
|---|---|
| `unallocated_capacity` | Covered by unallocated headroom |
| `slack_transfer_candidate` | Single measured, unlocked donor covers all axes (variance comparison for noise) |
| `pair_limit_review` | Candidate pair reached the per-epoch bidirectional limit (`eco_history` ignores direction) |
| `rebudget_review` | No single donor can cover the deficit |
| `system_review` | Request alone exceeds chip total |

Even `human_review_required: false` does not authorize application; `budget-audit --exhausted` diagnoses a single failure and does not prove full search exhaustion. `can_apply_eco` is always `false` in Mock mode.

## Isolated Level 1 Demo

Run from `packages/prism-cli`. Builds inputs in a disposable Git repo with a fixed proposer response while running real full-corner measurements and Git replay (no inference, network, or installed chip):

```bash
uv run --locked python -m examples.atomic.eco_demo
```

Unlike the previous example, [eco_demo.py](eco_demo.py) keeps the 25-finger design. After 3 lanes exhaust, it reduces `W_qualifier` from 65 µA / 80 µW to 60 µA / 72 µW and raises `W_frontend` from 85 µA / 100 µW to 90 µA / 108 µW while preserving the 150 µA / 180 µW chip total (leaving 2 µA / 2 µW margin over `qualifier`'s measured 58 µA / 70 µW).

[Reallocation](../../prism_core/budget.py) raises only deficit axes, consuming unallocated headroom first; for RSS it subtracts other squared allocations from `total²` and takes the floored integer square root as the donor's maximum retained allocation. Unmeasured, stale, or locked donors, multi-donor sums, and chip-total edits are forbidden. `eco_history` appends `[donor, receiver]`; a 3rd transfer for the same pair in an epoch stops regardless of direction, and ≥ 3 existing entries fail the audit with `pair_limit_exceeded` and block other transfers for human review. Deleting history alone invalidates `C_budget`.

## From Pi Proposal to Local Branch

1. Obtain `archive.eco.path` and `.sha256` separately from a trusted [Pi run](../../../pi-extension/README.md#mock-budget-exceptions-and-eco). Applies only when the **launch HEAD itself** violates budget alone across all corners, all lanes stop, and at least one full-corner trial failed on budget only.
2. Set `CHIP` (clean launch repo), `LAUNCH` (its HEAD), external `PRISM_CLI`, `PRISM_CI_SHA`, `ECO_REQUEST`, and `ECO_SHA256` (never recompute the expected digest from the request). Run dry-run first (`--request -` is dry-run only, ≤ 64 KiB):

```bash
opts=(--mode mock --root "${CHIP:?}" --base "${LAUNCH:?}" --ci-sha "${PRISM_CI_SHA:?}"
      --request "${ECO_REQUEST:?}" --sha256 "${ECO_SHA256:?}" --json)
"${PRISM_CLI:?}" eco "${opts[@]}"
```

3. [ECO verification](../../prism_runtime/eco.py) replays all trials, budgets, and pass history, checking new plan → contract re-check → donor Stage 1 → receiver Stage 1 in unreferenced Git objects without altering estimates, limits, totals, DUTs, G1, TB, or unrelated receipts. Any failure, remaining flag, or input change stops.
4. Only when a local branch is needed, run in the same shell to create `prism/eco-<LAUNCH>` after all checks pass (HEAD, index, and working tree stay untouched; duplicate creation is rejected):

```bash
"$PRISM_CLI" eco "${opts[@]}" --branch
```

5. Only `governance/budget.yaml` and `governance/passes.json` are regenerated. Intermediate commits preserve measured-SHA reproducibility; the final commit embeds structured charter, proposals, rationale, and hashes (never include secrets). **No push, formal approval, or auto-merge exists**—do not publish via `work-pr`.
6. [PR test-merge CI](../../../../docs/work-pr.md) applies only when PR base equals `LAUNCH` and no DUT edits are mixed in. `gate-ci` independently reconstructs the plan, intermediate commits, history, and final tree, re-measuring both Works on the merge SHA. Local pass never implies GitHub Actions completion.
