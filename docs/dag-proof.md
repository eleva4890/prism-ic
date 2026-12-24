**English** · [日本語](dag-proof.ja.md)

# Lean 4 Proof of DAG Unlock Conditions and Invalidation

[Overview](../README.md) · [HG1 Proof](hg1-proof.md) · [Budget Proof](budget-proof.md)

**Scope: topological ordering, unlock gating, and invalidation propagation in [dag.py](../packages/prism-cli/prism_core/dag.py) and [merkle.py](../packages/prism-cli/prism_core/merkle.py).** Does not prove measurement accuracy, receipt authentication, or SHA-256 collision resistance. `Valid` alone never grants pass or promotion authority.

## What Is Proven

[Dag.lean](../formal/dag/Dag.lean) proves the following for arbitrary node and edge counts (`G1` = `G1_walking_skeleton`, upstream = `bind` provider):

- `compile_sound`: every accepted DAG includes all nodes, places every node after its providers and unlockers, requires `Frozen` on edges leaving G1, and ensures L2/L3 Works have no unlock path bypassing G1.
- `schedule_complete`: any DAG admitting at least one valid topological order is never rejected as cyclic.
- `gate_first`, `start_needs_gate`: unless G1 is valid and frozen, L2/L3 Works stay locked and never enter `verify` or `reverify`.
- `evaluate_fixpoint`: a single topological pass satisfies every node's validity equation simultaneously (idempotent under re-evaluation).
- `valid_iff`: exact validity condition—recorded env, node, and inputs match current values and all direct upstream providers are valid (adding, removing, or mutating any input invalidates).
- `valid_upstream`: validity holds transitively across all upstream ancestors.
- `early_cutoff`: when an upstream node changes and re-verifies with identical published port values, downstream receipts remain reusable.

In [merkle.py](../packages/prism-cli/prism_core/merkle.py), a locked node with a valid prior receipt keeps `status=Valid` with `unlocked=false` and `next=wait` (returning to `next=keep` once unlocked). `wait` vs `keep` is verified in [test_merkle.py](../packages/prism-cli/tests/test_merkle.py).

## Boundary With Production Code

[check.py](../formal/dag/check.py) compiles the proven definitions and compares them against Python:

| Lean | Production | Cross-Checked Inputs |
|---|---|---|
| `compile` | `dag.compile_dag` | Exhaustive enumeration over 3-node graphs (no edge / `bind` / `unlock` Pass/Frozen) plus fixed-seed 2–7 node random graphs |
| `evaluate`, `starts` | `merkle.evaluate_nodes` | Fixed-seed random cases mixing missing receipts, env/node/input mismatches, and unfrozen gates |

Receipt authentication ([test_merkle.py](../packages/prism-cli/tests/test_merkle.py)), YAML schema/`write_scope`/duplicate-edge checks ([test_dag.py](../packages/prism-cli/tests/test_dag.py)), and budget-check recomputation ([Budget Proof](budget-proof.md)) are verified separately.

## Reproducing the Proof

Uses the same environment and allowed axioms as [HG1 Proof](hg1-proof.md#reproducing-the-proof). Run from the repository root:

```bash
python3 -I -B formal/dag/check.py
```

Update Lean definitions and proofs whenever changing edge kinds, unlock conditions, G1 handling, or validity rules.
