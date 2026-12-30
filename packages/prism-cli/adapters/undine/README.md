**English** · [日本語](README.ja.md)

# Undine / SKY130A and SG13G2 Phase 0

[Overview](../../../../README.md) · [Contributing](../../../../CONTRIBUTING.md) · [Measurement Adapter](native.py)

## Selecting a New Chip

With `PRISM_MODE=undine` in [Bootstrap](../../../../BOOTSTRAP.md), set `PRISM_SPEC` to the absolute path of one of the specifications below (use a separate empty directory per chip). Generation refuses any spec whose SHA-256 differs; specs are never executed or copied into Git, and arbitrary SPICE/RTL is never run. Use the pinned Undine models from Bootstrap.

Export trusted external paths: `PRISM_UNDINE_ROOT` (Undine Git root containing `.pixi/envs/default/bin/python`) and `PRISM_PDK_ROOT` (**parent** of `ciel/`). Diagnostics check the real PDK tree, tools, pinned inputs, and schematic export in an isolated HOME and fresh project without running measurements or inference (isolation is not an OS sandbox).

- **Stage 0**: [4-bit DAC spec](../../../../docs/Stage0.md) · [contract](../../prism_runtime/templates/dac/contract.json) · [SKY130A lock](fixtures/dac/undine.lock). Example: `export PRISM_SPEC="$ENGINE/docs/Stage0.md"`. No OSDI needed. Shuttle 26e is a closed reference shuttle; `info.yaml`, `src/project.v`, and `docs/info.md` are interface templates—output voltage comes from the pinned transistor/resistor bench, not Verilog.
- **Stage 1**: User-supplied `Stage1.md` · [contract](../../prism_runtime/templates/sensor/contract.json) · [SG13G2 lock](fixtures/sensor/undine.lock). Also export `PRISM_OSDI_STORE` pointing to an external store containing `build/<commit>/ihp-sg13g2/osdi/`, and ensure Icarus, Yosys, and ABC exist under `/usr/bin` on Ubuntu 24.04.

## Local Review

Run **only after the initial commit as a separate step**. `RUN` must be a new absolute path outside all chip worktrees and shared Git metadata (alphanumeric and `/_.-`). Initial measurement shares strict native verification as its preflight; submission binding re-checks Python, deps, workflow, extension source/lock, SHAs, pinned inputs, model config, PDK/tools/export, external manifest, and evidence without launching Pi or re-measuring.

[Shared L1 contracts](../../prism_core/l1.py) distinguish `prism.l1-build/v1`, `prism.l1-evidence/v1`, and `prism.l1-facts/v1` via `domain=undine`, `level=L1`, and `recipe=dac4-tran/v1` or `sensor-dc/v1`. Quantities use key-encoded integer units (area µm², DAC static nA/nW, sensor µA / nW at 1320 mV, error m°C). L1 allocations are not measured consumption (`chip_budget` is `null`).

```bash
"${PRISM_CLI:?}" review --mode undine --gate hg1_skeleton --epoch 1 --root "${CHIP:?}" \
  --engine-root "${ENGINE:?}" --engine-sha "${PRISM_ENGINE_SHA:?}" --ci-sha "${PRISM_CI_SHA:?}" \
  --output "${RUN:?}" --json
```

- `RUN/evidence/` holds `EnvDigest.json`, `BuildSpec.json`, `EvidenceRecord.json`, and `ReviewManifest.json`, binding the pinned TB/SPICE and executed deck to the same job's raw file, `.meas` logs, and `WalkingSkeleton.html`. `RUN/projects/{dac4-l1,sensor-l1}` are UI scratch dirs (never promote edits). Outputs are local-only and contain PDK-derived files.
- `MachineFacts.json` and 5-section `review_manifest.md` are machine-generated (not approval). Omitting `--output` creates a fresh `/tmp` dir. Only [Pi](../../../pi-extension/README.md) passes `--submission --evidence <measurement.path> --sha256 <measurement.manifest_sha256>` to bind responses to the original measurement.

### DAC

- Runs a 900 µs transient only when `tb_dac4.sch` export matches [the pinned circuit](fixtures/dac/dac4.spice), checking codes 0–15→0→15 at 40/48 µs (`.meas` and raw both verified at 48 µs, path current across all raw points, HTML sampled every 1 µs). Continuous-time peaks, real pads, PVT, PEX, and physical area are unverified.
- `ready_for_review` covers local HG1 briefs only. After non-VETO review, proceed to [Undine HG1](../../../../docs/undine-hg1.md). Post-Freeze [DAC Work](../../../../docs/undine-work.md) runs independent nominal measurements; L1 results never carry over. Core test: `PRISM_TEST_DAC=1 python3 -m unittest discover -s tests_legacy -p test_dac.py -v` in `packages/prism-cli`.

#### Reference DAC PVT Diagnostics

Run from `packages/prism-cli` with pinned Undine/SKY130A and a temp dir outside any chip (no chip checkout, Pi, or signing required):

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_pvt > "$run/pvt.json"
```

Sweeps 27 corners (TT/SS/FF × 1.71/1.80/1.89 V × 0/27/70 °C) for output NMOS `--width 2` or `4` µm (default 4, serial), scaling VDD and input High together against VDD/16.

For **Pi parallel sweeps**, prepare [Pi dev dependencies](../../../../CONTRIBUTING.md#pi) and pinned `ci/pi` peers:

```bash
export PI_NODE_MODULES="$(cd ../../ci/pi/node_modules && pwd)"
uv run --locked python -m examples.dac_pvt --parallel 4 --cache "$run/jobs" > "$run/parallel.json"
```

The [diagnostic host](../../../pi-extension/tests/dac-pvt.mjs) dispatches 2–8 isolated projects at a time via Pi `parallel` (no model calls, chip init, or approvals). Resume interrupted runs with:

```bash
uv run --locked python -m examples.dac_pvt --parallel 4 --resume "$run/jobs" > "$run/resumed.json"
```

- `--cache` stores per-corner observations and fingerprints outside Git; `--resume` locks the private dir, verifies fingerprints, and runs only missing corners (never changes width; not a signature or proof of re-measurement).
- Returns `diagnostic_only` JSON only when all 27 corners complete. Compare serial vs parallel via `comparison_sha256` (includes deck body, physical values, worst cases, authority flags; excludes ephemeral job IDs and raw file digests). `electrical_screen` checks nominal specs plus non-nominal monotonicity, path current, and static power budgets—never usable for HG1, formal Work, or L3 promotion.

#### MOS Terminal Voltages

The same PVT command observes all 16 schematic MOS devices by adding `bar0..3` and `drv0..3` to `.save` without altering circuit, load, stimulus, or solver. [Observation](dac_bias.py) checks D/G/S/B across all MOS devices (`VBS=0` on schematic; no interconnect drop or well resistance).

- `cases[].bias.devices` records signed min/max and first timestamp for VDS, VGS, VBS, VGD (floor/ceil in nV, ps timestamps; 1 nV rounding tolerance for ideal inputs). [Policy](../../prism_core/dac_bias.py) checks [SKY130 1.8 V MOS model domains](https://skywater-pdk.readthedocs.io/en/main/rules/device-details.html) (NMOS VDS/VGS 0–1.95 V, VBS −1.95–0.30 V; PMOS −1.95–0 V, −0.10–1.95 V; VGD observed only).
- `model_domain.status` is `Within` or `Outside`, distinguishing forward over-limit vs reverse polarity. Even monotonic outputs can exceed model bounds during switching; schematic checks never clear `device_stress` or Watchlist items.

Re-check a single corner with [independent ngspice solver sweeps](../../examples/dac_bias.py) (default vs 2nd-order Gear, 500/50 ns max step, plus `trtol=1` and `reltol=1e-5/1e-6` — 8 runs total):

```bash
uv run --locked python -m examples.dac_bias --width 4 --case ss 1890 0 > "$run/bias-4-ss.json"
```

#### Transient Response and Single-Factor Sensitivity

Run [stress sweeps](../../examples/dac_stress.py) (13 fixed experiments covering solver/step, 10 pF / 10 MΩ / 100 pF loads, 20 ns MSB/LSB skew, 1.71 V supply droop, and deterministic MSB resistor/NMOS geometry perturbations):

```bash
uv run --locked python -m examples.dac_stress --width 4 --lanes 1
uv run --locked python -m examples.dac_stress --width 4 --lanes 4
```

Records max overshoot/undershoot (µV) and out-of-band area integral (µV·ns) on 7→8, 15→0, and 0→15 transitions without inventing new pass/fail thresholds or claiming manufacturing yield.

#### Supply Variation and Input-High Tracking

[Rail comparison](../../examples/dac_rail.py) compares `fixed` (1.80 V input High) vs `tracking` (input High tracks DAC VDD) across 27 corners (TT/SS/FF × 0/27/70 °C × 10/50/100 pF) with a dynamic 1.80 → 1.89 → 1.71 → 1.80 V supply waveform:

```bash
for logic in fixed tracking; do
  uv run --locked python -m examples.dac_rail --width 4 --logic "$logic" --lanes 4 > "$run/rail-4-$logic.json"
done
```

Checks 162 `.meas` points at 24/40/48 µs, computing tracking error, static power, transient peaks, and input PMOS `input_vgs` against [model domains](#mos-terminal-voltages). Diagnostic only—never clears Watchlist or HG2 evidence.

#### Fixed-Seed Mismatch Measurements

Run 16 fixed seeds under SKY130A `tt_mm` (local R/MOS mismatch only, no global variation) plus 2 `tt` controls:

```bash
uv run --locked python -m examples.dac_stress --mismatch --width 4 --lanes 1 > "$run/mm4-serial.json"
uv run --locked python -m examples.dac_stress --mismatch --width 4 --lanes 4 > "$run/mm4-pi.json"
```

Outputs `mismatch.envelope`, `mismatch.violations`, and `comparison_sha256`. Does not establish manufacturing yield, spatial correlation, post-PEX behavior, or HG2 approval.

#### Nominal Driver Width Comparison

Compare bundled 2 µm vs 4 µm output NMOS widths via [dac_candidates.py](../../examples/dac_candidates.py):

```bash
uv run --locked python -m examples.dac_candidates --current 4
uv run --locked python -m examples.dac_candidates --compare --parallel 1
uv run --locked python -m examples.dac_candidates --compare --parallel 2
```

Normal mode stops with `baseline_passed` if current width passes nominal; `--compare` benchmarks both widths and computes the Pareto ranking via [dac_work.py](../../prism_core/dac_work.py) without inference, audit, or promotion.

#### Driver and Unit-Resistor GDS Generation

Generate `driver_2.gds`, `driver_4.gds`, `unit_r.gds`, and `cells.json` with Magic full DRC, Netgen LVS, and nominal RC transient via [dac_layout.py](../../examples/dac_layout.py):

```bash
cells=$(mktemp -d)/cells
uv run --locked python -m examples.dac_layout --output "$cells"
```

GDS files contain PDK-derived layout data and stay local.

#### 4-Bit DAC Core Place, Route, and Extraction

Generate flat `dac4.gds` and `core.json` (4 drivers + 13 R-2R resistors, 29 devices, 23 nets, ports `D0 D1 D2 D3 UA0 VDD VSS`), running Magic full DRC, Netgen LVS, 23-net `extresist` extraction, re-LVS, and 900 µs nominal RC transient via [dac_top.py](../../examples/dac_top.py):

```bash
cores=$(mktemp -d)
for w in 2 4; do
  uv run --locked python -m examples.dac_top --width "$w" --output "$cores/w$w" || break
done
```

Adding `--pvt` runs all 27 corners on the LVS-verified core RC. Regression: `PRISM_TEST_DAC=1 python3 -m unittest discover -s tests_legacy -p test_dac_diagnostics.py -v`.

### SKY130A Reference Tile

[Tile generator](../../examples/dac_tile.py) verifies the [Stage 0 official 1×2 DEF](../../../../docs/Stage0.md#対象) against its contract SHA-256 (`PRISM_TEST_DEF` saved outside Git):

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_tile --width 4 --template "${PRISM_TEST_DEF:?}" --output "$run/tile"
PRISM_TEST_DAC=1 uv run --locked python -m unittest discover -s tests_legacy -p test_dac_diagnostics.py -k TileTests
```

- Outputs GDS, LEF, `tile.json`, and [independent LVS ZIP](#hierarchical-schematic-and-independent-lvs) only when KLayout geometry/connectivity, 29-port Netgen LVS (24 grounded outputs merged with `VGND`), Magic full DRC, antenna, and `met_min_ca_density.lydrc` all pass.
- `--rc` extracts full-tile R/C and re-checks LVS; `--nominal-rc` additionally runs nominal RC transient (4 µm full-tile 2-point RC transient passes). `--pvt` (mutually exclusive with `--rc`/`--nominal-rc`) targets 27-corner full-tile PEX, which remains incomplete.
- [Integration](../../prism_core/dac_work.py) checks measured area against Work/reserved/total budgets and worst-case static current/power; even `Measured` carries no formal promotion, ECO, or shipping authority.

#### Clear Area and Density Scope

Both [tile generation](../../examples/dac_tile.py) and [submission re-inspection](../../prism_runtime/tt_inspect.py) run [tt_density.py](../../prism_runtime/tt_density.py) with pinned SKY130A `met_min_ca_density.lydrc` (checked on both GDS and converted OASIS; ≥ 40% clear on LI1–M4, ≥ 24% on M5). Because a 700 × 700 µm window does not fit inside a single tile, chip-wide fill density remains `Incomplete` (`PRISM_TEST_TT_DENSITY` enables real-tool tests in `test_dac_density.py`).

#### Reference Source ZIP

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_bundle --width 4 --template "${PRISM_TEST_DEF:?}" --output "$run/source"
```

[dac_bundle.py](../../examples/dac_bundle.py) bundles `gds/`, `lef/`, `src/project.v`, `info.yaml`, and `docs/info.md` into `reference.zip`, re-extracting to verify every SHA-256. Never usable for submission until licensing and [official action](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/custom_gds/action.yml) publication/re-verification are completed.

#### Final Mask Inspection

Tile generation and `tt-inspect` share [dac_physical.py](../../prism_runtime/dac_physical.py) using Magic 8.3.678 and 3 pinned tech/config files from [tt_precheck.sha256](../../prism_runtime/tt_precheck.sha256) to run `drc(full)`, connectivity extraction, and antenna check in a single clean workspace (accepting only the verified 24-output/VGND merge warning). In an isolated environment with KLayout Python, set `PRISM_TEST_TT_ZIP` and `PRISM_TEST_TT_SHA256` to the pinned 4 µm reference archive and its digest, `PRISM_TEST_TT_PDK` to the parent of the 26e Action PDK, and `PRISM_TEST_TT_MAGIC` to the absolute Magic path. From `packages/prism-cli` run `python3 -m unittest discover -s tests_legacy -p test_dac_physical.py -v`. The tests use copies to check a narrow metal1 trace, a DRC-clean metal2 antenna violation and an input shorted to a grounded output.

#### Hierarchical Schematic and Independent LVS

`examples.dac_tile` and `examples.dac_bundle` emit `independent-lvs.zip` after passing:
- 3-level [Xschem schematic](../../prism_runtime/dac_schematic/) (`tile` → `core` → `bit_driver`) netlisted via `xschem -n` and matched against Magic `ext2spice lvs` with stock SKY130A Netgen rules (GDS timestamps pinned to 2000-01-01 before all checks).
- Pre-reduction structural check ([dac_lvs.py](../../prism_core/dac_lvs.py)): 29 devices / 23 nets (24 devices / 18 nets after stock series-R reduction); black boxes rejected.
- Nominal 18-step transient on `dac4.sym` matching Undine's independent nominal run on all 36 samples, 18 `.meas` values, and peaks.

To inspect locally from your own extracted `independent-lvs.zip` (never run untrusted schematics/rc files):

```bash
test -f "${PDKPATH:?}/libs.tech/ngspice/sky130.lib.spice"
xschem -x -q -n -s --rcfile bench.rc -o . -N tb_dac4.spice tb_dac4.sch
ngspice -n -b tb_dac4.spice
xschem --rcfile bench.rc tb_dac4.sch
```

#### Reference Shuttle Staging and Origin Verification

For 26e rehearsal only (never part of chip work scope, signed contracts, or CI). Stage with a verified `reference.zip` and externally recorded `SOURCE_SHA256`:

```bash
uv run --locked prism tt-stage --reference "$run/source/reference.zip" \
  --reference-sha256 "${SOURCE_SHA256:?}" --output "$run/preview" --json
```

Adding `--license` and `--license-sha256` after choosing a license creates `sources.zip` with the 5 inputs, `LICENSE`, and `.github/workflows/gds.yaml`. After manually running the pinned [custom_gds](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/custom_gds/action.yml) / [precheck](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/precheck/action.yml) workflow in a private repo, verify origin via GitHub GETs ([trees](https://docs.github.com/en/rest/git/trees), [runs](https://docs.github.com/en/rest/actions/workflow-runs), [jobs](https://docs.github.com/en/rest/actions/workflow-jobs), [artifacts](https://docs.github.com/en/rest/actions/artifacts)):

```bash
uv run --locked prism tt-origin --reference "$run/source/reference.zip" \
  --reference-sha256 "${SOURCE_SHA256:?}" --submission "${TT_ZIP:?}" \
  --repo "${TT_REPO:?}" --repo-id "${TT_REPO_ID:?}" --head "${TT_HEAD:?}" --run "${TT_RUN:?}" \
  --license-sha256 "${LICENSE_SHA256:?}" --output "$run/origin" --json
```

Pass the resulting `pins.json` and unmodified `tt_submission` ZIP to offline `tt-inspect`. Origin match never substitutes for independent circuit measurement or shipping approval.

#### Rebuilding from Design Source

Run `tt-rebuild` on disposable Linux equipped with both pinned Undine and the 26e Action PDK/tools:

```bash
prism tt-rebuild --design "$DESIGN" --design-sha256 "$DESIGN_SHA256" \
  --tools "$TT_TOOLS" --klayout-deb "$TT_DEB" --python "$TT_PYTHON" \
  --magic "$TT_MAGIC" --pdk-root "$TT_PDK_ROOT" --output "$run/rebuilt" --json
```

Rebuilds `reference.zip`, `independent-lvs.zip`, `test.zip`, OASIS, and precheck XMLs from canonical `W_dac` JSON + pinned DEF, optionally comparing against `--reference` or `--submission` + `--pins`. Does not establish full-tile PEX power, fill density, or tapeout eligibility.

#### Reference Shuttle Re-inspection

`tt-inspect` replays [26e custom_gds](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/custom_gds/action.yml) conversion and [precheck](https://github.com/TinyTapeout/tt-support-tools/tree/f4a413270d9a64242e5bdbd5275d2f736a76a1e6/precheck) offline using pinned [KLayout v0.30.12](https://github.com/TinyTapeout/klayout/releases/tag/v0.30.12), [26e precheck](https://github.com/TinyTapeout/tt-gds-action/blob/df73a1e7b52e940423ff55f9354b2b8140d38cb7/precheck/action.yml) SKY130A `0536d02d…`, and [tt_precheck.sha256](../../prism_runtime/tt_precheck.sha256):

```bash
uv run --locked prism tt-inspect --reference "$run/source/reference.zip" \
  --reference-sha256 "${SOURCE_SHA256:?}" --tools "${TT_TOOLS:?}" --klayout-deb "${TT_DEB:?}" \
  --python "${TT_PYTHON:?}" --magic "${TT_MAGIC:?}" --pdk-root "${TT_PDK_ROOT:?}" \
  --output "$run/inspection" --json
```

Add `--lvs-zip` + `--lvs-sha256` to verify [independent LVS](#hierarchical-schematic-and-independent-lvs), `--submission` + `--pins` for a real `tt_submission` ZIP (checking byte-identical OASIS, KLayout layer/label diffs, and 18/18 GDS+OASIS checks), or `--preview-27a` with the [27a tools commit](https://github.com/TinyTapeout/tt-support-tools/tree/a329b99ef7e38e8c7953c06e2a02fb94bf67dbdd) and [27a recipe](https://github.com/TinyTapeout/tt-gds-action/blob/c3bc88b5690120c76e1dbd802544452cd36fa40c/precheck/action.yml) (19 checks, preview only). Inspect [`hg2_inventory`](../../../../docs/hg2.md) and `precheck_sha256` ([submission re-measurement](../../../../docs/hg2.md#submission-re-measurement)); 26e is reference-only (`can_tapeout=false`).

Offline regression test:

```bash
PRISM_TEST_TT_ZIP="$run/source/reference.zip" PRISM_TEST_TT_SHA256="${SOURCE_SHA256:?}" \
PRISM_TEST_TT_TOOLS="${TT_TOOLS:?}" PRISM_TEST_TT_KLAYOUT_DEB="${TT_DEB:?}" \
PRISM_TEST_TT_PDK="${TT_PDK_ROOT:?}" PRISM_TEST_TT_MAGIC="${TT_MAGIC:?}" \
  "${TT_PYTHON:?}" -B -m unittest discover -s tests_legacy -p test_dac_origin.py -v
```

#### Test ZIP

`tt-inspect` writes a 32-file `test.zip` (never added to official submission ZIPs):
- **Digital**: Yosys SAT check (`ports.ys`) proving `uo_out`, `uio_out`, and `uio_oe` are constantly 0 and verifying all 11 port groups (`PRISM_TEST_TT_YOSYS=1` for `test_dac_test.py`).
- **Analog**: 27-corner decks under `analog/` requiring full-tile `rc.spice` + pinned PDK (`post_layout_test` remains unverified by generation alone).
- **Bench**: `board.csv` with ideal 1.8 V targets and blank measurement columns (not pass/fail thresholds).

### PEX Replay

Check extraction repeatability across 2–8 fresh Magic processes (`--extractions 2..8`) on tiles (`examples.dac_tile`) or cores (`examples.dac_top`):

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_top --width 2 --route direct --extractions 2 --output "$run/direct"
```

[Comparison rules](../../prism_core/dac_pex.py) check `gds_records` (excluding BGNLIB/BGNSTR timestamps), `rc_bytes`, normalized `rc_cards`, `reextracted_observations`, and `frozen_observations`. Any mismatch sets `replay.consistent=false` and exits 1.

#### Micro Loop

Iterative local layout-repair diagnostic ([dac_micro.py](../../examples/dac_micro.py), [policy](../../prism_core/dac_micro.py)) reproducing post-PEX 7→8 monotonicity loss on `detour` routing and repairing via direct routing / width adjustment:

```bash
run=$(mktemp -d)
uv run --locked python -m examples.dac_micro --width 4 --output "$run/current"
uv run --locked python -m examples.dac_micro --width 4 --route detour --output "$run/repair"
```

Cap attempts with `--max-attempts 1` (expects exit 1, `stop=attempt_limit`):

```bash
uv run --locked python -m examples.dac_micro --route detour --max-attempts 1 --output "$run/limited"
```

Regression: `PRISM_TEST_DAC=1 python3 -m unittest discover -s tests_legacy -p test_dac_micro.py -v`.

#### Physical Tool Smoke Probe

Runs a single 2/0.15 µm NMOS through Magic GDS → DRC → extraction → Netgen LVS → ngspice plus 3 negative controls (width change, open drain, swapped G/D) via [sky130_probe.py](../../examples/sky130_probe.py):

```bash
uv run --locked python -m examples.sky130_probe
```

#### Solver Dependence Check (Optional, Non-Review)

Pass `--dac-numerics` to `prism review` (with `--output` and `--json`, outside normal HG1/Pi flows) to compare default vs 2nd-order Gear × 500/50 ns max step (`dac4-numerics/v1`). Output is `diagnostic_only` and never substitutes for nominal HG1/Work evidence.

### Temperature Sensor

- Measures `hbt_typ` at 1.08 V across −40…125 °C with ideal 0.5/4 µA forcing, ideal 3:1×4 charge balance (4096 cycles, Q0.16), deterministic 9-phase/polarity stress, and partial RTL `TEMP_DATA` I2C checks at 100/400 kHz.
- Yosys maps partial RTL to standard-cell area (`proxy_at_max_util_um2` divides by 70%). `ready_for_review` indicates L1 brief readiness only; area overruns in `official_blockers` block HG1 decisions even after independent runner replay.
- Real PDK test: `PRISM_STAGE1_SPEC="$PRISM_SPEC" PRISM_TEST_SENSOR=1 python3 -m unittest discover -s tests_legacy -p test_sensor.py -v`.

## PDK-Free Reference Measurements

[Reference runner](../../examples/reference/measure.py) is source-checkout only (excluded from wheels), running PDK-free nominal `rc` and `skeleton` (ideal Gm-C → 10-bit sampler → Icarus Verilog) benches. Cannot be used for Work passes or approvals.

## Running Reference Examples

From `packages/prism-cli` in an isolated environment matching [the reference lock](../../examples/reference/fixtures/undine.lock):

```bash
PRISM_TEST_UNDINE=1 PRISM_TEST_REPLAY=1 python3 -m unittest discover -s tests_legacy -p test_undine.py -v
```

To keep local outputs for inspection (respecting [dashboard access boundaries](../../../../docs/dashboard.md#access-boundaries), never starting an unverified Undine server or committing artifacts):

```bash
python3 - <<'PY'
from pathlib import Path
from tempfile import mkdtemp
from examples.reference.measure import run
folder = Path(mkdtemp(prefix='prism-local-'))
print(run(folder, 'rc', ohms=1062))
print(run(folder, 'skeleton'))
PY
```
**Fixed reference design flow (undine)** is specific to Stage 0/1. Generic chip projects may also use Undine. ready_for_review means local briefs are available. During migration, sync only updates managed files. Compare fixed inputs including governance/plan.json against the pinned template, review and commit intended changes on a new base, then run doctor --strict in a clean tree and remeasure L1. Do not transfer previous approvals.
