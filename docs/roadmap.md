**English** · [日本語](roadmap.ja.md)

# PRISM Implementation Roadmap and Milestones

**Goal: AI explores mixed-signal IC designs, an independent third party reproduces verdicts from the same Git-pinned inputs, a human decides HG1 and HG2, and measured facts improve the next epoch.** [Stage 0 DAC](Stage0.md) is the initial physical circuit; multi-block budget contention is validated separately on a 3-Work reference buffer bank.

For implemented scope, see [Current Scope](../README.md#current-scope) ([detailed Japanese matrix](../README.ja.md#現行版の到達点)) and [DAC contract](../packages/prism-cli/prism_runtime/templates/dac/contract.json).

## Milestone Sequence

| Milestone | Target Capability | Completion Evidence |
|---|---|---|
| [M3](#m3) | Freeze Walking Skeleton with formal HG1 | G1 matching signature, manual merge, and local ledger; unlocks `W_dac` only |
| [M4](#m4) | Iterative search & re-measurement on real circuits | 27-corner serial/parallel parity, pre/post search measurements, rationale |
| [M5](#m5) | Micro Loop and L3 Atomic Gate | Same-GDS independent LVS, post-PEX full corners, physical checks, budget, external CI |
| [M6](#m6) | Meso Loop chip budget and integration | DAC integration plus multi-Work transfers, re-verification, and invalidation |
| [M7](#m7) | Single-epoch final gate, Strict HG2, pre-ship checks | Reproducibility on same target, zero false ship approvals, human hardware acceptance |
| [M8](#m8) | Close Macro Loop and measure Epoch 2 learning | 4-layer knowledge rebuild, redesign, with/without knowledge comparison |
| [M9](#m9) | End-to-End integrated acceptance | Layers A (logic), B (physical), and C (operational) passing on the same candidate release |
| [D1–D3](#mock) | Zero-PDK full-workflow demo in minutes | Replay through Epoch 2 in disposable Git with production transfer rejected |

## Where YubiKey Is Required

In Strict mode, human hardware-key ceremonies are grouped into **release hardware acceptance** ([6-stage isolated Git test](yubikey-acceptance.md#procedure)) and **formal HG1** ([Strict signing](yubikey-hg1.md#human-operations-after-pinning))—plus revocation if needed ([revocation](yubikey-hg1.md#decisions-and-revocation)). [trustful](trustful-hg1.md) requires no key for HG1. Routine search, parallel sweeps, re-measurement, Atomic Gate, and permitted Level 1 ECO never ask for hardware signing. [HG2](hg2.md) is Strict-only; HG1 signatures never carry over to HG2.

## M3

Complete formal HG1 on a fresh base under [Personal authority](personal.md) (Strict or trustful, pinned at first enrollment): M3-0 boundary tests, M3-1 [pinned release](../CONTRIBUTING.md#release), M3-2 Gatekeeper check, M3-3 [dedicated environment](worker-isolation.md), M3-4 [Stage 0 VM](runner-qualification.md#stage-0-supply), M3-5 [formal review](undine-hg1.md), M3-6 human sign-off, M3-7 manual merge & activation unlocking [`W_dac`](undine-work.md). [DAC DAG](../packages/prism-cli/prism_runtime/templates/dac/dag.yaml) restricts writes to `design.json`.

## M4

Turn real circuit failures into reproducible improvements via [dac_work.py](../packages/prism-cli/prism_core/dac_work.py), [Undine](../packages/prism-cli/adapters/undine/README.md), and [Pi parallel execution](../packages/pi-extension/README.md#parallel-execution-of-corners-and-candidates) (validated on [buffer bank search](buffer-bank.md#search)): M4-1 27-corner serial baseline, M4-2 P1 corner parallelism, M4-3 P2/Type A candidate parallelism ([prismRefineBlock.ts](../packages/pi-extension/functions/prismRefineBlock.ts)). Schematic Pass never promotes to L3.

## M5

Close the L2↔L3 Micro Loop inside one Work while keeping the outer DAG acyclic (validated on [buffer bank](buffer-bank.md#measurement-targets) and [independent CI](buffer-bank.md#independent-ci)): M5-1 physical generation & independent LVS, M5-2 Micro Loop repair, M5-3 pinned external CI Atomic Gate passing valid ports to [merkle.py](../packages/prism-cli/prism_core/merkle.py).

## M6

Manage chip-wide budgets outside the DAG via [budget.py](../packages/prism-cli/prism_core/budget.py) and [eco.py](../packages/prism-cli/prism_runtime/eco.py): M6-A DAC integration, M6-B multi-Work conservation on [3 independent buffers](buffer-bank.md#budget-and-integration), M6-C Level 1 bounded transfers vs Level 2/3 HG1 re-review.

## M7

Re-judge one epoch from canonical originals through Strict HG2 and pre-ship verification ([hg2.md](hg2.md)).

### Completion Criteria

- **Automated Core Complete**: All M7-1 through M7-9 core tests and regression checks pass; only human YubiKey acceptance remains.
- **M7 Core Complete**: Human passes isolated hardware acceptance on the same candidate release (still grants no real-chip approval).
- **Real-Chip Ready**: All [real-chip application criteria](#applying-to-a-real-chip) pass.

Core test sequence: M7-1 [rebuild](../packages/prism-cli/adapters/undine/README.md#rebuilding-from-design-source), M7-2 [independent CI](hg2.md#independent-re-measurement-verification), M7-3 [brief & display](hg2.md#human-confirmation-boundary), M7-4 [rehearsal](hg2.md#reference-rehearsal), M7-5 measurement intake, M7-6 [new HG1 release scope](hg2.md#new-hg1-pinning-manufacturing-conditions), M7-7 [integration & audit](hg2.md#audit-and-watchlist-verification) ([foreground audit](hg2.md#obtaining-foreground-audit)), M7-8 [CanTapeout](hg2.md#shared-decision-rules), M7-9 [Strict HG2 & preflight](hg2.md#latest-decision-and-pre-ship-check). Common regressions follow [Contributing](../CONTRIBUTING.md#change-map-and-tests).

### Applying to a Real Chip

Requires full-tile PEX repeatability & 27 corners (M7-5), human selection of an open shuttle & new HG1 Freeze (M7-6), resolving all 6 Watchlist items with valid `W_dac → A_budget_check → I_dac` (M7-7/8), and production Strict HG2 Ship signing over the 3 verified ZIPs (M7-9).

### Boundary With M8

M7 finalizes [decision.py](../packages/prism-cli/prism_core/decision.py) choices (`Ship`, `NextEpoch`, `EarlyPivot`, `Reject`, `Hold`); M8 handles knowledge extraction and Epoch 2 transitions.

## M8

Convert measured facts into next-epoch inputs via [epoch.md](epoch.md) and [epoch-protocol.json](epoch-protocol.json) across 4 layers (Calibration, Physical Constraints, Design Assets, EDV), comparing knowledge-off vs knowledge-on under fixed conditions.

## M9

End-to-End integrated acceptance per [e2e.md](e2e.md): Layer A (12-stage logical integration in CI), Layer B ([local physical measurements](e2e.md#running-layer-b) + qualified VM rehearsal), and Layer C (operational WSL isolation, real models, and hardware-key ceremonies).

## Subsequent Work

### P3 Speculative Execution

Deferred behind M7 and M4–M6: isolated speculative downstream runs that reuse local measurements only after upstream confirmation matches all contracts, ports, and environments.

## Mock

Experience identical policy rules safely without PDKs, networks, live models, or hardware keys: D1 ([Quick Start](../README.md#quick-start) + Walking Skeleton), D2 (Type A search + Level 1 ECO + invalidation), D3 (deferred simulated HG2/EDV/Epoch 2). Mock never calls human `checkpoint()` or production signing.

## Cross-Cutting Invariants

- **Separation**: [Core](../packages/prism-cli/prism_core) decides policy; Runtime handles Git/evidence/authority; Adapters measure; [Pi](../packages/pi-extension/README.md) isolates and schedules.
- **Visibility**: [Dashboard](dashboard.md) tracks Walking Skeleton through CanTapeout; Undine UI opens only when read-only is verified.
- **Proofs**: Maintain [HG1](hg1-proof.md), [Budget](budget-proof.md), and [DAG](dag-proof.md) Lean 4 proofs alongside HG2 proofs on every release.
