**English** · [日本語](work-pr.ja.md)

# Mock Work PR and External CI

[Pi Search Result](../packages/pi-extension/README.md) → [CLI Re-verification](../packages/prism-cli/README.md) → local branch → optional private Draft PR. **Not part of Bootstrap.** Fresh chips have no unlocked Works; never copy simulated Freeze or test history into real chips.

For real circuits, see [Post-Freeze DAC Work](undine-work.md).

[authority.py](../packages/prism-cli/prism_runtime/authority.py) verifies external origin, ancestry, review target, CI pins, contracts, estimates, floorplan, env, TB, and receipts (replaying exact Level 1 ECO merges if budgets changed). Because Mock has no authenticated declaration issuer, distributed releases reject declared Work/search/ECO runs—the contract below applies to isolated tests only.

## Pre-Change Full Measurement and Receipt Update

On clean HEAD `BASE`, `work-receipt --mode mock --root "$CHIP" --base "$BASE" --node "$NODE" --ci-sha "$PRISM_CI_SHA" --json` runs dry-run (`--branch` creates `prism/receipt-<node>-<base>`). [receipts.py](../packages/prism-cli/prism_runtime/receipts.py) requires a single-child diff touching only `governance/passes.json` and matching head/test-merge trees.

## 1. Read-Only Re-verification of a Recommendation

With pinned `PRISM_CLI` and `PRISM_CI_SHA` from [Bootstrap](../BOOTSTRAP.md) and `BUNDLE` / `BUNDLE_SHA256` from `report.status == mock_recommendation` (`archive.candidates`):

```bash
opts=(--mode mock --root "${CHIP:?}" --base "${BASE:?}" --node "${NODE:?}"
      --ci-sha "${PRISM_CI_SHA:?}" --candidates "${BUNDLE:?}" --sha256 "${BUNDLE_SHA256:?}" --json)
"${PRISM_CLI:?}" work-pr "${opts[@]}"
```

Expects `status: dry_run`, `head_sha: null`; stops on VETO, mismatch, no diff, or budget flags.

## 2. Create Local Winner Branch

```bash
"$PRISM_CLI" work-pr "${opts[@]}" --branch
```

Creates a new ref touching only the target DUT file (leaving HEAD, index, and working tree untouched).

## 3. Publish Private Draft PR (External Write)

Only when publishing to a dedicated private `eleva4890/prism-mock-…` repo with `PRISM_ENGINE_TOKEN` configured and no colliding remote branch:

```bash
"$PRISM_CLI" work-pr "${opts[@]}" --publish "${REPO:?}" --head "${WORK_HEAD:?}" \
  --engine-root "${ENGINE:?}" --engine-sha "${PRISM_ENGINE_SHA:?}"
```

[github.py](../packages/prism-cli/prism_runtime/github.py) uploads only the DUT, commit metadata, new ref, and 5-section mechanical summary—never local trials, transcripts, audit prose, or waveforms.

## 4. Verify PR and External CI

`pr_created` still has `external_ci: unverified` and `can_merge: false`; verify via [ci-verify](phase0-ci.md#verifying-the-latest-external-run) (and see [Level 1 ECO](../packages/prism-cli/examples/atomic/BUDGET.md#isolated-level-1-demo) for budget-only PRs). Confirm [prism-gate](../.github/workflows/prism-gate.yml) ran on the latest `pull_request` test merge ([HG1](phase0-ci.md) uses a separate request path).

Diagnostic local replay on a clean `MERGE_ROOT` checkout (not a substitute for GitHub Actions):

```bash
"$PRISM_CLI" sync --check --root "${MERGE_ROOT:?}" --ci-sha "$PRISM_CI_SHA" --json &&
"$PRISM_CLI" gate-ci --mode mock --root "$MERGE_ROOT" --base "${BASE_SHA:?}" \
  --head "${HEAD_SHA:?}" --merge "${MERGE_SHA:?}" --json
```
