**English** · [日本語](e2e.ja.md)

# M9 End-to-End Integrated Acceptance

Verifies artifact, signature, invalidation, and epoch-handoff integrity across M3–M8 boundaries. Layers A, B, and C in [Roadmap](roadmap.md#m9) share the stage IDs below. Layer A certifies logical integration only—not formal Freeze, tapeout authority, or physical performance.

## Running Layer A

Requires a non-root Linux user, clean repo checkout, Git, OpenSSH, Python 3.12 venv, and system cryptography (no chip, hardware key, model credentials, or PDK; first run fetches pinned wheels via [prepare.py](../tools/yubikey/prepare.py)):

```bash
set -euo pipefail
tmp=$(mktemp -d)
/usr/bin/python3.12 -IB tools/yubikey/prepare.py --hg1
/usr/bin/python3.12 -I -m venv --system-site-packages "$tmp/verifier"
py="$tmp/verifier/bin/python"
"$py" -I -m pip --isolated install --no-index --no-deps .artifacts/yubikey/wheels/*.whl
"$py" -IB tools/yubikey/e2e.py "$tmp/m9"
printf '%s\n' "$tmp/m9/run.json"
```

[e2e.py](../tools/yubikey/e2e.py) runs real Git, ledger, disposable-key WebAuthn verification, Core, and Runtime with stubbed measurements/models/GitHub against test repo ID 123. [Regression CI](../.github/workflows/regression.yml) runs `e2e-a` after all 4 Lean 4 proof packages pass; [workflows.test.mjs](../packages/pi-extension/tests/workflows.test.mjs) separately confirms Mock never calls `checkpoint()`.

## Stage Matrix

| ID | Handoff and Pass Criteria |
|---|---|
| M9-01 | Strict test enroll, foreground reply, sign, merge replay, Freeze, Work unlock; separate trustful Work/revoke & HG2 rejection; stops on legacy/gaps |
| M9-02 | 2 µm design + receipt from same Freeze; independent PR test-merge replay; `Unverified` maintained; stops on protected edits or revocation |
| M9-03 | 2/4 µm 27-corner serial, 4-parallel, and 2-cached + 25-resumed parity; rejects missing/duplicate corners |
| M9-04 | Nominal Pareto selection invariant to completion order; rejects VETO/budget/exhausted; chains 4 µm child onto 2 µm commit |
| M9-05 | Full-tile 27-corner check bound to same design/GDS; rejects 2-corner partial, mismatched GDS, or missing checks |
| M9-06 | `W_dac → A_budget_check → I_dac` Valid with matching keys/ports; rejects unmeasured, double-counted area, or overruns |
| M9-07 | Level 1 ECO on [3-Work buffer bank](buffer-bank.md): preserves total/reserve, stales clock/reset only, re-integrates; no partial writes on failure |
| M9-08 | CanTapeout holds only with all required receipts; removing any single receipt fails; reference shuttle cannot promote |
| M9-09 | Ship stays unshippable right after signing; 5-point re-checks + 3 ZIPs match; NextEpoch on same ledger invalidates prior Ship |
| M9-10 | Rebuilds [4-layer knowledge](epoch.md) from signed history & W_clock measurements; rejects zero denominators and expired EDV revival |
| M9-11 | Generates Epoch 2 contract/estimates/constraints back to Walking Skeleton & HG1 (`pending`); rejects old Freeze/approvals/receipts |
| M9-12 | Compares knowledge-off vs knowledge-on (2 candidates each) per [epoch-protocol.json](epoch-protocol.json); improvement is not a pass gate |

[e2e_record.py](../packages/prism-cli/tests_legacy/e2e_record.py) re-reads `run.json` before and after every stage; any failure or skip exits non-zero.

## Running Layer B

### Local Physical Measurements

Uses [Undine SKY130A + pinned DEF](../packages/prism-cli/adapters/undine/README.md#sky130a-reference-tile) and [Pi test env](../CONTRIBUTING.md) (no model credentials, real chip, or ledger):

```bash
set -euo pipefail
cd packages/prism-cli
out=$(mktemp -d)
export PRISM_TEST_DAC=1 PI_OFFLINE=1
PYTHONPATH=tests python -B -m e2e_measured "${PRISM_TEST_DEF:?}" "$out/local"
printf '%s\n' "$out/local/measurements.json"
```

[e2e_measured.py](../packages/prism-cli/tests_legacy/e2e_measured.py) verifies M9-03 (2/4 µm 27-corner serial vs Pi 4-parallel parity), M9-05 negative controls (mutated GDS, open via/extra wire, device property edits) plus 4 µm full-tile DRC/antenna/independent LVS/LEF, and 2-point full-tile RC transient while confirming 2-point integration is still rejected (`Unverified`, `density=Incomplete`).

### External Re-measurement Cross-Check

Run the [dedicated private rehearsal](runner-qualification.md#from-generation-to-verification) on the same Engine SHA, matching 4 µm design, GDS, LEF, and independent LVS ZIP SHA-256 digests across protected request, host re-check, and local measurements. Even on full agreement, `can_promote` and `can_tapeout` remain `false`.

## Layer C Operational Scope

Verifies isolated WSL Worker, live models, separate UIDs, disposable trustful launch, and human-operated Strict HG2 YubiKey acceptance without reusing production registrations or authorizing manufacturing submission.
