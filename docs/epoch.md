**English** · [日本語](epoch.ja.md)

# M8 Reference Buffer Epoch Transition

Verifies [M8 acceptance criteria](roadmap.md#m8) on the [M4–M6 SKY130A reference buffer](buffer-bank.md) (`W_clock`, 80 fF, Epoch 1 → 2) without touching real-chip ledgers or branches.

## Rebuilding from Evidence

[prism_core/epoch.py](../packages/prism-cli/prism_core/epoch.py) takes raw history, an independently pinned history SHA-256, and runtime environment digests (never resuming from saved `KnowledgePacket` or estimates alone):

- **Calibration**: ceiling integer ratio of post-extraction 27-corner max delay to nominal schematic delay (rejects zero denominators).
- **Physical Constraints**: excludes only exact design/load/env matches reproduced with over-limit post-extraction delay.
- **Design Assets**: recomputes Pareto selection across candidates; places Champion first without carrying over old Passes.
- **EDV**: [knowledge.py](../packages/prism-cli/prism_core/knowledge.py) checks provenance, independent vendor, per-item votes, TTL, and sequence links, preventing expired-item revival.

## Signing and Generation Isolation

[test_hg2_ceremony.py](../tools/yubikey/test_hg2_ceremony.py) runs on disposable Git (repo ID 123) and ES256 keys: binds history hash into signed HEAD, verifies `NextEpoch` via [hg2_review.py](../packages/prism-cli/prism_runtime/hg2_review.py), rebuilds Epoch 2 inputs via [prism_runtime/epoch.py](../packages/prism-cli/prism_runtime/epoch.py) without importing old Freeze/approvals/receipts, and stops at fresh Epoch 2 HG1 `pending`. [HG2.lean](../formal/hg2/HG2.lean) (`fresh_generation_iff`, `old_receipt_denied`) is cross-checked across 144 cases in [check.py](../formal/hg2/check.py).

## Reproduction

With [WebAuthn test dependencies](yubikey-hg1.md) installed (set `PRISM_TEST_EPOCH` for real [buffer_bank.py](../packages/prism-cli/prism_runtime/buffer_bank.py) 54-point measurements):

```bash
python3 -IB tools/yubikey/test_hg2_ceremony.py FrozenReleaseTests.test_signed_next_epoch_and_fresh_reference_review
```

Replay a saved measurement history against its pinned digest (read-only; grants no approval):

```bash
python3 -IB -m prism_runtime.epoch "$HISTORY" "$PIN"
```

## Comparison Results

Measured under [epoch-protocol.json](epoch-protocol.json) (same PDK, 6-parallel, schematic + cell-cap 27 corners each; direct external billing only):

| Arm | Width µm × Stages | Full-Corner Pass | Worst Post-Ext Delay Margin | Points | External Cost | Elapsed |
|---|---|---:|---:|---:|---:|---:|
| Knowledge Off | 4 × 4, 2 × 2 | 1/2 | −40 ps | 108 | 0 USD | 22.26 s |
| Knowledge On | 4 × 2, 2 × 2 | 2/2 | +41 ps | 108 | 0 USD | 21.12 s |

Confirms exclusion of known violations on one paired trial; does not generalize to unseen circuits.

## Generic Chip Epoch 1 → 2 Transition

> **Design Assurance Principle**: Changing an Epoch never erases previously discovered facts or verification responsibilities. Conversely, prior design judgments or verification methods do not automatically apply to a new design. Machines guarantee evidence provenance, change visibility, and authority boundaries; humans approve the new design contract using prior experience.

Generic `chip` mode supports a single formally bounded transition from Epoch 1 to Epoch 2 (`epoch >= 3` stays held):

1. **EarlyPivot counterexample verification** ([chip_epoch.py](../packages/prism-cli/prism_core/chip_epoch.py)): requires intact Freeze and at least one concrete measured violation (`valid=True` contract failure, exact `'Fail'` check, integer budget exceedance, or measured assumption violation) — never tool crashes, non-convergence, missing measurements, or attempt exhaustion alone.
2. **Consistent, crash-resumable transition** (`prism epoch-transition`): records `epoch-transition-00000002.json` and an explicit `EpochTransition` ledger event (distinct from `Revoke`), revokes exported Worker attestations, preserves all Epoch 1 originals, and exports read-only `epoch_handoff.json` plus optional owner-signed `epoch_transition.json`.
3. **Six-category obligation & objection separation**: formal Epoch 1 obligations require 1-to-1 disposition in `plan.epoch_lineage.obligation_dispositions` (`carried`, `redefined`, `verified_unchanged`, `not_applicable`). Modified targets cannot claim `verified_unchanged`. Prior waivers are not inherited, major objections are re-presented verbatim without becoming automatic blockers, and AI advisories are never promoted to mandatory obligations.
4. **Verifier, cache, receipt, and CI isolation**: `prism/verification/epoch-2` starts from an orphan Gen-0 commit; Pre-HG1 control caches, Work receipts, and attempt ledgers isolate strictly by `epoch`; `.github/workflows/prism-chip-gate.yml` runs `prism_runtime ci-verifier` to distinguish Work PRs, Oracle Amendments, and signed Epoch transition PRs. During the Epoch 1 → 2 transition window (after `prism epoch-transition` completes and all prior Worker attestations are verified revoked, while `prism/verification/epoch-1` remains protected and `epoch-2` does not yet exist), administrators switch `PRISM_FROZEN=false` solely to admit the signed transition PR and restore `PRISM_FROZEN=true` upon `epoch-2` publication (see [toolchain.md](toolchain.md#derived-chip-ci)).
