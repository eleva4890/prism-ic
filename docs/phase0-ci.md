**English** · [日本語](phase0-ci.ja.md)

# Mock HG1 Mechanical Verification and GitHub Actions Check

[Overview](../README.md) · [Pi Review Briefs](../packages/pi-extension/README.md) · [Work PR](work-pr.md) · [Level 1 ECO](../packages/prism-cli/examples/atomic/BUDGET.md)

For real EDA procedures, see [Undine HG1](undine-hg1.md).

**For private Mock mode only. Verification agreement is never human approval, Freeze, or merge permission.** `gate-ci` never talks to GitHub; only `ci-verify` explicitly reads GitHub via `gh api`. Neither calls `checkpoint()`.

## Creating an HG1 Verification Request

Run [phase0-skeleton](../packages/pi-extension/README.md) after the initial commit. Export `SUBMISSION` and `SUBMISSION_SHA256` from `archive["HG1Submission.json"]` outside the chip (never recompute the hash from the file; never commit AI narratives), using pinned values from [Bootstrap](../BOOTSTRAP.md). Run dry-run first:

```bash
hg1=(--mode mock --root "${CHIP:?}" --base "${BASE_SHA:?}" --epoch "${EPOCH:?}"
     --ci-sha "${PRISM_CI_SHA:?}" --submission "${SUBMISSION:?}" --sha256 "${SUBMISSION_SHA256:?}" --json)
"${PRISM_CLI:?}" hg1-request "${hg1[@]}"
```

Create local branch `prism/hg1-<epoch>-<base>` only when needed (adds only `governance/hg1-001.json` with digests; no AI text or approvals; never use `work-pr --publish`):

```bash
"$PRISM_CLI" hg1-request "${hg1[@]}" --branch
```

The [external workflow](../.github/workflows/prism-gate.yml) requires PR head to be a single child of base with identical head/test-merge trees and matching L1 facts. **Merging the request does not freeze G1 or unlock Work.**

## Verifying the Latest External Run

Targets a dedicated private, non-fork, non-archived repo (`eleva4890/prism-mock-…`) with read-only `gh` auth and a clean checkout of `refs/pull/<PR>/merge` (`MERGE_ROOT`):

```bash
check=(--mode mock --root "${MERGE_ROOT:?}" --repo "${REPO:?}" --repo-id "${REPO_ID:?}" --pr "${PR:?}"
       --base "${BASE_SHA:?}" --head "${HEAD_SHA:?}" --merge "${MERGE_SHA:?}"
       --engine-root "${ENGINE:?}" --engine-sha "${PRISM_ENGINE_SHA:?}" --ci-sha "${PRISM_CI_SHA:?}" --json)
```

For **HG1**, pass the external submission (`hg1.subject_sha256` identifies the review target):

```bash
"${PRISM_CLI:?}" ci-verify "${check[@]}" --submission "${SUBMISSION:?}" --sha256 "${SUBMISSION_SHA256:?}"
```

For **Work / receipt update / ECO** (isolated tests only; no external declaration issuer exists in Mock releases; see [Work PR](work-pr.md)):

```bash
"${PRISM_CLI:?}" ci-verify "${check[@]}"
```

[observe.py](../packages/prism-cli/prism_runtime/observe.py) replays the test merge locally and cross-checks PR, `main`, merge ref, active caller, latest run/attempt, reusable workflow path/SHA, and `governance / PRISM receipt <digest>` via GitHub API, stopping on any stale/partial/failed run. `status: matched` holds only at check time.

## HG1 Rejection Feedback Draft

During re-verification only, attach an out-of-chip JSON via `--feedback "$DRAFT"` matching the exact `hg1.subject_sha256`:

```json
{"decision":"Reject","subject_sha256":"<hg1.subject_sha256>","Reject理由":"過渡応答の余裕不足","追加制約":"低電源時の遅延を確認","方針ヒント":"負荷の仮定を再確認"}
```

Produces `hg1.feedback.replan` while keeping `human_decision: null` (rejects `Approve`, missing tags, or extra fields).
