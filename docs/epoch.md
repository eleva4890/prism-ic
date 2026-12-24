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
