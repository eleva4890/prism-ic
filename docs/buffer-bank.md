**English** · [日本語](buffer-bank.ja.md)

# M4–M6 Reference Buffer Bank Acceptance

Validates [Roadmap](roadmap.md#m4) search, physical re-verification, and multi-Work budget transfer without touching production chip repos. `Valid` here applies only to this test harness—never issues HG1 Freeze, formal receipts, or tapeout authority.

## Measurement Targets

Uses [buffer_bank.py](../packages/prism-cli/prism_core/buffer_bank.py) with 3 independent SKY130A buffers: `W_clock` (80 fF), `W_reset` (40 fF), and `W_enable` (20 fF). [buffer.py](../packages/prism-cli/adapters/undine/buffer.py) generates schematic netlists and Magic GDS independently, running full DRC, Netgen LVS, antenna, cell area, LI1 density, and cell-level capacitive PEX across all 27 corners (both schematic and extracted). Wire resistance, chip-wide density, and cross-Work layout coupling are out of scope; noise adds linearly without assuming independence.

## Running Measurements

From a clean Linux copy with `PRISM_PDK_ROOT`, `PRISM_UNDINE_ROOT`, and `PI_NODE_MODULES` configured:

```bash
cd packages/prism-cli
bridge=../pi-extension/functions/buffer-batch.mjs
python3 -B -m prism_runtime.buffer_bank --work W_clock --width 4 --stages 4 --lanes 4 --bridge "$bridge"
python3 -B -m prism_runtime.bank_acceptance --lanes 4 --bridge "$bridge"
PRISM_TEST_BANK=1 python3 -B -m unittest discover -s tests_legacy -p test_bank.py
```

Per-corner resume is limited to [DAC diagnostics](../packages/prism-cli/examples/dac_pvt.py); CI always measures every corner fresh.

## Search

[bank-live.mjs](../packages/pi-extension/tests/bank-live.mjs) runs on dedicated WSL `prism-worker` with pinned `PRISM_WORKER_IMAGE` ([bank.mjs](../packages/pi-extension/functions/bank.mjs), [bank_trial.py](../packages/prism-cli/prism_runtime/bank_trial.py)):

```bash
export PI_CODING_AGENT_DIR=/home/prism-worker/.pi/agent
node --experimental-strip-types packages/pi-extension/tests/bank-live.mjs --check
```

Replace `--check` with `--run` only when live external model inference is explicitly authorized.

## Budget and Integration

[bank_acceptance.py](../packages/prism-cli/prism_runtime/bank_acceptance.py) and [meso.py](../packages/prism-cli/prism_core/meso.py) verify Level 1 bounded transfers (pre-approved pairs only, ≤ 2 transfers bidirectionally, atomic SQL update after full re-measurement match, immediate `Stale` on affected Works and `Blocked` on integration until re-verified via [gates.py](../packages/prism-cli/prism_core/gates.py)) and Level 2/3 escalation briefs. See [Budget Proof](budget-proof.md).

## Independent CI

[prism-bank.yml](../.github/workflows/prism-bank.yml), [bank_image.py](../ci/undine/bank_image.py), and [bank_runner.py](../ci/undine/bank_runner.py) run `prism.bank-request/v2` inside a disposable VM matching [runner isolation](runner-qualification.md), replaying every transfer step from initial allocations.

### Offline Preparation

```bash
"$PY" -B ci/undine/bank_image.py "$BASE" "$DISKS" "$WHEEL" "$PYYAML"
"$PY" -B ci/undine/bank_runner.py --stage --output "$STAGE"
```

```bash
"$PY" -B ci/undine/bank_runner.py --plan --head "$HEAD_SHA" --output "$PLAN"
"$PY" -B ci/undine/bank_runner.py --offline --head "$HEAD_SHA" \
  --profile "$DISKS/profile.json" --profile-sha256 "$PROFILE_SHA" \
  --request-sha256 "$REQUEST_SHA" --output "$OFFLINE"
```

Request digests come from [bank_ci.py (core)](../packages/prism-cli/prism_core/bank_ci.py).

### Authorized External Rehearsal

Maintainer-only private rehearsal (e.g. `eleva4890/prism-dac4-hg2-rehearsal`, never concurrent with HG2 rehearsal): runs `--supply RUN` after offline + netcheck pass, verified by [bank_guest.py](../ci/undine/bank_guest.py) and double-checked by [bank_ci.py (runtime)](../packages/prism-cli/prism_runtime/bank_ci.py). Leaves uncollected Reviewer votes `Unverified`.
