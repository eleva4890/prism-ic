**English** · [日本語](hg1-proof.ja.md)

# HG1 Authority Policy and Lean 4 Proof

[Overview](../README.md) · [Personal](personal.md) · [Strict YubiKey](yubikey-hg1.md) · [YubiKey Acceptance](yubikey-acceptance.md)

**Scope: Stage 0, Epoch 1 HG1 and `W_dac`.** Models [Personal HG1 states and authority](personal.md#decisions-and-states) as a state-transition system. Signing and revocation use [Strict Windows confirmation](yubikey-hg1.md) or [trustful Gatekeeper terminal](trustful-hg1.md).

## What Is Proven

[HG1.lean](../formal/hg1/HG1.lean) proves the following over arbitrary finite operation sequences starting from an empty ledger (allowing failing or contradictory evidence inputs):

- `initial_safe`, `preserve`, `reachable`: establish initial safety and transition invariants; `Approved` inspects the actual ruling at the ledger head rather than a cached flag.
- `approval_record`, `append_order`, `nonce_spent`, `race`: appending an approval requires a registered-key signature, matching target/foreground answer, unused base and nonce, sequential index and previous digest, and 0–86,400 s elapsed from issue to record—ruling out replay and duplicate-sequence races.
- `wrong_signer_denied`, `approval_matches_mode`, `trustful_path`: reject unverified or wrong-mode signers; Freeze/Work require verified YubiKey signatures in Strict mode or verified software signatures in trustful mode (trustful approvals can never satisfy Strict).
- `freeze_requires_approval`, `work_requires_approval`, `normal_path`: Work is permitted only within a manually-merged Freeze matching the approved target, key, and sequence.
- `revoke_clears`, `stale_work`, `revoked_never_resumes`, `non_authority`: once revoked, older sequence numbers never regain Work permission even after subsequent valid approvals; rejections, observations, and resets never mint authority, and denied operations leave state unchanged.
- `table_refines`, `product_step`, `product_traces`: prove equivalence between the transition table and independent transition predicates across all states, actions, and evidence evaluators.
- `worker_inert`, `parallel_workers_inert`, `revoked_job_blocked`: projecting all [Worker](worker-isolation.md) outputs to `observe` guarantees arbitrary Worker outputs never alter authority or revive revoked work (OS isolation and framing are verified separately by tests).
- `ledger_rebuilds`, `ledger_decides`, `unrecorded_reset_revives`: replaying the append-only ledger (excluding unrecorded resets) reconstructs state and next-decision eligibility (`frozen` rebuilds as `pending` until re-checked against local Freeze/merge). Unrecorded resets can revive past approvals, so key reset is unimplemented unless logged or moved to a fresh ledger.

## Boundary With Production Code

[Main.lean](../formal/hg1/Main.lean) emits the proven `program` and `ttl` into [_hg1_table.py](../packages/prism-cli/prism_core/_hg1_table.py), which [Core](../packages/prism-cli/prism_core/hg1.py) evaluates directly (default deny; no runtime Lean required).

Three-stage cross-check: (1) all 43,008 combinations (3 states × 7 actions × 11 booleans) comparing Lean `lookup` vs Python `transition`; (2) lockstep trace comparison on shared action sequences; (3) direct replay of synthesized post-signature ledgers and local Freeze through `replay`, `ruling`, and `authority` across single-condition faults, fixed-seed random traces, and mixed signer modes.

### Entry Points and Transitions

| Entry Point | Implementation & Transition | Tests |
|---|---|---|
| Strict enroll / re-enroll | [bridge.enroll](../tools/yubikey/bridge.py) + [personal.register_owner](../packages/prism-cli/prism_runtime/personal.py) (exclusive register; no overwrite) | [test_hg1.py](../tools/yubikey/test_hg1.py), [test_acceptance.py](../tools/yubikey/test_acceptance.py) |
| `hg1-request`, `gate-ci`, `ci-verify`, `hg1-intake`, Pi review | [observe](../packages/prism-cli/prism_runtime/observe.py), [intake](../packages/prism-cli/prism_runtime/intake.py), [prismSkeletonGate](../packages/pi-extension/functions/prismSkeletonGate.ts) (`observe` only) | [test_architecture.py](../packages/prism-cli/tests/test_architecture.py), [test_hg1_intake.py](../packages/prism-cli/tests_legacy/test_hg1_intake.py), [workflows.test.mjs](../packages/pi-extension/tests/workflows.test.mjs) |
| trustful enroll | [trustful.py](../packages/prism-cli/prism_runtime/trustful.py) + `personal.register_owner` | [test_trustful.py](../packages/prism-cli/tests/test_trustful.py) |
| Confirm & revoke (both modes) | [confirmation.py](../packages/prism-cli/prism_runtime/confirmation.py) → locked `personal.append` → `hg1.replay` → `ruling` | [test_hg1.py](../tools/yubikey/test_hg1.py), [test_undine_ci.py](../packages/prism-cli/tests_legacy/test_undine_ci.py) |
| `hg1-decision` card / history / export | [approval.py](../packages/prism-cli/prism_runtime/approval.py) + [personal.history](../packages/prism-cli/prism_runtime/personal.py) (`observe`) | [test_undine_ci.py](../packages/prism-cli/tests_legacy/test_undine_ci.py) |
| `--activate`, `--status` | `approval.decide_locked` → `hg1.authority` (`freeze` / `work`) | [test_hg1.py](../tools/yubikey/test_hg1.py) |
| [Separate verifier](undine-hg1.md#deploying-a-separate-verifier-from-the-signed-engine) | Strict pinned target: `entry.run` → `approval.decide_locked` → `hg1.authority` | [integration.py](../tools/hg1_postmerge/integration.py) |
| `undine-work` | [undine_work.run](../packages/prism-cli/prism_runtime/undine_work.py) checks history/scope and recomputes `active_freeze` before/after | [test_undine_work.py](../packages/prism-cli/tests_legacy/test_undine_work.py) |
| Other CLI, dashboard, Mock, search, aborts | No direct authority (`observe` or deny) | [test_hg1_policy.py](../packages/prism-cli/tests/test_hg1_policy.py), [test_dashboard.py](../packages/prism-cli/tests/test_dashboard.py), [test_hg1.py](../tools/yubikey/test_hg1.py) |

### Trust Assumptions and Limits

Lean natural numbers abstract registration IDs, target/payload digests, bases, sequence numbers, and nonces. Trusted computing base includes initial enrollment, display, OS/clock, OpenSSH Ed25519 and [WebAuthn verification](../packages/prism-cli/prism_runtime/webauthn.py), Git/Pi/CI checks, exclusive append-only ledger storage, Python fact assembly, and Lean/Python runtimes. **Proofs assume append-only ledger retention**: full-disk rollback or tail truncation is not detected ([tested in test_undine_ci.py](../packages/prism-cli/tests_legacy/test_undine_ci.py)). Killing in-flight external jobs, root compromise, HG2, and manufacturing submission are out of scope.

## Reproducing the Proof

Requires Linux x86_64 with [Lean 4.14.0](https://github.com/leanprover/lean4/releases/tag/v4.14.0), bundled Lake, and Python 3.12 (no extra Lean packages). Run from the repository root:

```bash
python3 -I -B formal/hg1/check.py
```

[check.py](../formal/hg1/check.py) copies sources to a clean temp dir via [prover.py](../formal/prover.py), runs `lake build`, verifies [Audit.lean](../formal/hg1/Audit.lean) against [Lean's axiom checker](https://lean-lang.org/doc/reference/latest/Axioms/index.html) (allowing only `propext`, `Classical.choice`, `Quot.sound`), and checks exact table bytes and all traces. [Regression CI](../.github/workflows/regression.yml) runs this on every push and PR.
