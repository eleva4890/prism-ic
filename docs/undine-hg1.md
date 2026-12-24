**English** · [日本語](undine-hg1.ja.md)

# Undine Independent Re-measurement and Personal HG1 Decision

Reviews Epoch 1 on [pinned Undine inputs](../packages/prism-cli/adapters/undine/README.md). Formal [Personal decisions](personal.md) and Work unlock target Stage 0 DAC (distinct from sensor L1 evaluation and [Mock Phase 0 CI](phase0-ci.md)). Complete [runner qualification](runner-qualification.md) before proceeding to human decisions.

## Prerequisites and Trust Boundaries

- Use the same pinned engine, reusable workflow, and caller from [Bootstrap](../BOOTSTRAP.md); never re-init an existing chip.
- Requires a dedicated private non-fork GitHub repo (default branch `main`), externally verified numeric `REPO_ID`, read-only `PRISM_ENGINE_TOKEN`, read-only `gh` auth, separate [Worker and Gatekeeper](worker-isolation.md) UIDs, and qualified [Stage 0 supply](runner-qualification.md#stage-0-supply).

## 1. Verification Request

Controller runs foreground `workflows/phase0-skeleton.js` (`args={"epoch":1}`, `budget={"agentLaunches":{"hard":2}}`) in [Pi](../packages/pi-extension/README.md) from the [handoff shell](worker-isolation.md#original-artifact-handoff), preserves `PI_RUN`, `SUBMISSION`/`SUBMISSION_SHA256`, `MEASUREMENT`/`MEASUREMENT_SHA256`, and `PI_MANIFEST_SHA256`, and hands off the originals. Gatekeeper runs dry-run then `--branch` (`prism/hg1-1-<base>`, committing only digest-bearing `governance/hg1-001.json`):

```bash
pins=(--mode undine --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json)
review=(--submission "$SUBMISSION" --sha256 "$SUBMISSION_SHA256" --evidence "$MEASUREMENT" --manifest-sha256 "$MEASUREMENT_SHA256")
request=(hg1-request --root "$CHIP" --base "$BASE_SHA" --epoch 1 "${pins[@]}" "${review[@]}")
"$PRISM_CLI" "${request[@]}"
```

## 2. Independent Run and Verification

Admin supplies the disposable VM per [Stage 0 supply](runner-qualification.md#stage-0-supply). Gatekeeper runs [observe.py](../packages/prism-cli/prism_runtime/observe.py) via `ci-verify` on a clean `MERGE_ROOT` checkout of `refs/pull/<PR>/merge`:

```bash
"$PRISM_CLI" ci-verify "${pins[@]}" "${review[@]}" --root "$MERGE_ROOT" \
  --repo "$REPO" --repo-id "$REPO_ID" --pr "$PR" --base "$BASE_SHA" --head "$HEAD_SHA" --merge "$MERGE_SHA"
```

`matched` checks agreement at that instant only and unlocks nothing.

## 3. Initial Registration and Review Intake

On base `CHIP`, complete first-time [Strict YubiKey](yubikey-hg1.md#human-operations-after-pinning) or [trustful](trustful-hg1.md#preparation-and-enrollment) enrollment, then import the Pi originals:

```bash
"$PRISM_CLI" hg1-intake "${pins[@]}" --root "$CHIP" --repo-id "$REPO_ID" --pr "$PR" \
  --base "$BASE_SHA" --head "$HEAD_SHA" --merge "$MERGE_SHA" --pi-run "$PI_RUN" \
  --pi-manifest-sha256 "$PI_MANIFEST_SHA256" --evidence "$MEASUREMENT"
```

## 4. Human Confirmation, Signing, and Activation

1. Align both UIDs on the latest test merge; Gatekeeper starts [one-shot card serving](worker-isolation.md#hg1-foreground-confirmation).
2. Run a separate foreground Pi run with `{"epoch":1,"checkpoint":true}` to produce unsigned `HG1Intent.json`, share `CHECKPOINT_RUN`, and sign via [Strict Windows dialog](yubikey-hg1.md#human-operations-after-pinning) or [trustful terminal](trustful-hg1.md#finalizing-decisions-and-revocation) ([Personal states](personal.md#decisions-and-states)).
3. On `approved_pending_merge` only, manually merge via **Create a merge commit** (never auto/squash/rebase; post-merge empty `pull_requests` arrays are resolved via [commit-associated PRs](https://docs.github.com/en/rest/commits/commits#list-pull-requests-associated-with-a-commit)), then activate on clean `MERGED_MAIN_ROOT`:

```bash
decision=(hg1-decision "${pins[@]}" --repo-id "$REPO_ID")
"$PRISM_CLI" "${decision[@]}" --root "$MERGED_MAIN_ROOT" --activate
"$PRISM_CLI" "${decision[@]}" --root "$MERGED_MAIN_ROOT" --status
```

Proceed to [DAC Work](undine-work.md) only after confirming `frozen`.

### Deploying a Separate Verifier from the Signed Engine

For Strict Stage 0 DAC4 only when post-merge empty `pull_requests` blocks the originally signed engine: build a pinned standalone verifier zipapp via [build.py](../tools/hg1_postmerge/build.py) ([entry.py](../tools/hg1_postmerge/entry.py), [approval.py](../packages/prism-cli/prism_runtime/approval.py), [observe.py](../packages/prism-cli/prism_runtime/observe.py)), deploy read-only (`0550`/`0440`), and run `run --check`, `run --activate`, and `run --status`:

```bash
python3 -IB "$SOURCE/tools/hg1_postmerge/build.py" --repo "$SOURCE" \
  --revision "$VERIFIER_SHA" --scope "$SCOPE" --out "$STAGING"
```

## 5. Revocation and Preservation

See [Strict revocation](yubikey-hg1.md#decisions-and-revocation) or [trustful revocation](trustful-hg1.md#finalizing-decisions-and-revocation) and [Checking the Ledger](yubikey-hg1.md#checking-the-ledger). Stop and preserve records on any key loss or mismatch.
