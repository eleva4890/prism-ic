**English** · [日本語](README.ja.md)

# Atomic Gate — Single-Work Verification

[CLI](../../README.md) · [Budget Audit](BUDGET.md)

Run from `packages/prism-cli`. Everything below is for **isolated Mock demos only**—never apply to real chip history. Omitting `--output` removes temporary files on exit; when specified, pass a new directory outside any chip repository.

## Walking Skeleton

Preview what is inspectable before an HG1 decision using Git and Python on Linux (no models, PDK, YubiKey, or GitHub required):

```bash
preview=$(mktemp -d)/preview
uv run --locked python -m examples.atomic.demo --walking-skeleton --output "$preview"
```

Prints the Decision Brief and stop reason to the terminal. Open `WalkingSkeleton.html` for waveforms and floorplan, and read `review_manifest.md` for budget estimates and Watchlist items. The waveform fingerprint matches `l1_trace_sha256` in `MachineFacts.json` (final output is 902 mV in the standard fixture).

`ready_for_review` indicates local briefs are ready; AI review and human approval have not run, and no approved declaration, Work unlock, or submission authority is granted. Preview mode discards its temporary Git repo and saves only the 3 brief files.

## Atomic Gate

Runs an isolated single-Work check using test-only release SHA, contract pass, and G1 Freeze inputs:

```bash
run=$(mktemp -d)/demo
uv run --locked python -m examples.atomic.demo --output "$run"
```

| Output | `W_frontend` Design | Corners | Max Current | Max Power | Result | Pass Receipt |
|---|---|---|---:|---:|---|---|
| `fast` | 25 fingers, uncommitted | tt | 75 µA | 90 µW | Pass | None |
| `over` | Same design, committed | tt / ss / ff | 90 µA | 108 µW | Fail | None |
| `pass` | Fixed to 20 fingers, committed | tt / ss / ff | 72 µA | 87 µW | Pass | Issued |

Because `ff` exceeds the [budget allocation](../../prism_runtime/templates/budget.yaml) of 85 µA and 100 µW, a `tt`-only Pass is never accepted.

## Inspecting Saved DAG State

Simulated declarations in [demo.py](demo.py) are valid only inside the demo process and cannot be carried into another `gate-check` or `budget-audit` process. Re-run the demo in a fresh directory to re-measure.

```bash
uv run --locked prism dag-status --dag "$run/chip/governance/dag.yaml" \
  --snapshot "$run/pass/snapshot.json" --passes "$run/pass/passes.json" --json
```

`dag-status` only evaluates saved state (not authentication or unlock permission). Here `W_frontend` is `Valid` while `W_qualifier` and `A_budget_check` are `Unverified`. `Pending` is a [budget audit](BUDGET.md) status separate from DAG validity.

## Inputs and Artifacts

- [Git boundary](../../prism_runtime/git_snapshot.py): Permits only the single existing `workspace/cells/<id>/design.json` derived from `--base` DAG, checking HEAD, index, and working file before and after. Out-of-scope edits, deletes/renames, untracked files (even ignored), symlinks, executable bits, and submodules are forbidden (max 256 regular files, 4 MiB each, 16 MiB total). Place chips on native Linux/WSL filesystems, not `/mnt/c`.
- [Measurement conditions](../../prism_runtime/gate.py): Targets unlocked, unfrozen L3 Work. Only `--fast` permits uncommitted edits to the target DUT (`BuildSpec.json` records `commit_sha=HEAD` and `design_sha256` of the working file); full checks require exact Git blob matches.
- [Pass/fail rules](../../prism_core/atomic.py): Cross-checks `C_if.spec`, `C_budget.<Work>`, pinned TB, env, and all corners on the same input (view agreement, simplified DRC, reached voltage, PEX divergence, per-axis worst values). This is not real physical verification.
- **Outputs**: `--output` must be a non-existent directory outside all registered worktrees and shared Git metadata (external reads obey the same symlink/`..`-free boundary). Writes `BuildSpec.json`, `EnvDigest.json`, `EvidenceRecord.json`, `trace.json`, `waveform.html`, `GateResult.json`, and `ReviewManifest.json` (numbers and HTML derive from the same trace). Full Pass additionally writes `snapshot.json`, `passes.json`, and `BudgetAudit.json` without mutating chip pass history.
- **Digests**: `evidence_sha256` hashes the measurement record; `receipt_sha256` hashes the full pass receipt including inputs (`null` on Fast or Fail). Hashes are not signatures.
