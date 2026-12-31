**English** · [日本語](toolchain.ja.md)

# PDK and EDA Toolchain Management

[Overview](../README.md) · [Agent Onboarding](agent-onboarding.md) · [Worker Isolation](worker-isolation.md) · [CLI Reference](../packages/prism-cli/README.md)

PRISM Core never hardcodes a PDK, layer stack, or EDA tool version. Each chip repository declares its exact PDK and tool requirements in `governance/toolchain.json` (`prism.toolchain/v1`), which is frozen at HG1.

## 1. Chip Declaration (`governance/toolchain.json`)

Declarations may contain only safe identifiers, version constraints (`*`, `==`, `>=`, `<=`, `>`, `<`), 40-hex Git commit SHAs, digest-pinned container refs (`sha256:...`), `python_module` booleans, and `needed_by` Work IDs. Commands, URLs, and paths are rejected fail-closed so a chip repository can never execute arbitrary code under `sudo`.

```json
{
  "schema": "prism.toolchain/v1",
  "pdk": {"id": "ihp-sg13cmos5l", "recipe": "ihp-open-pdk", "revision": "<40-hex-commit>"},
  "tools": [
    {"id": "ngspice", "version": "==42"},
    {"id": "magic", "version": ">=8.3.657"},
    {"id": "klayout", "version": ">=0.29.11", "python_module": true},
    {"id": "yosys", "version": ">=0.33"}
  ],
  "optional": [{"id": "opensta", "version": "*", "needed_by": ["W_dig_lay"]}],
  "containers": [{"id": "librelane", "recipe": "librelane", "digest": "sha256:<64-hex>", "needed_by": ["W_dig_lay"]}]
}
```

- Declare only the tools your chip actually uses.
- `pdk.id` is cross-checked against `governance/contract.json` (`pdk`) and `intent_spec.json` (`process_pdk`). Any mismatch stops `doctor`, `plan`, and `ralplan-evidence`.

## 2. Standard 3-Step Installation Flow

Run the exact same 3 steps for any PDK (IHP, SKY130, GF180MCU, etc.):

```bash
# 1. Inspect versions, licenses, sizes, and emit pinned toolchain.lock.json (non-root, read-only)
prism toolchain plan --root "$CHIP"

# 2. Provision verified archives/PDK into versioned root-owned directories (admin; pass --install-deps for build deps)
sudo bash tools/worker/provision-toolchain.sh --lock <toolchain.lock.json> --install-deps --install-boot-mount

# 3. Verify versions, Python modules, and minimal functional smoke checks as prism-worker
prism toolchain check --root "$CHIP"
```

- Tools are installed under `/opt/prism-tools/<id>/<version>/` and PDKs under `/opt/prism-pdk/<id>/<revision>/`, so multiple chips using different PDKs or versions coexist without interfering.
- Recipes are also bundled in `prism_runtime/toolchain_recipes/` so non-editable installs (`uv sync --no-editable`) resolve recipes automatically (or pass `--engine-root` to pin an external checkout).
- `provision-toolchain.sh` verifies `lock_sha256` and every archive SHA-256 before extraction (never uses `curl | sh`), builds with final `--prefix` + `DESTDIR` staging for atomic swaps, verifies read-only permissions + functional smoke as `prism-worker`, and registers `/etc/prism-mounts.conf` remount entries for WSL restarts.
- Bundled tool recipes: `ngspice`, `magic`, `klayout`, `yosys`, `opensta`, `iverilog`, `netgen`, `openvaf` (includes both OSDI v0.3 `23.5.0` for ngspice 42/43 and OSDI v0.5 `24.0.3`). Bundled PDK recipes: `ihp-open-pdk` (with pinned OpenVAF `23.5.0` OSDI v0.3 compilation, `.drc` rules, and `required_tool_python_modules: {"klayout": "klayout.db"}`), `sky130a` (pinned Volare prebuilt `.tar.zst`), and `gf180mcu` (pinned Ciel prebuilt `.tar.zst`, including TT GF26g `1689ac3f2dc763876eaf967227c7dfe831b031ae`).
- **`PRISM_PDK_ROOT` vs `PDK_ROOT` migration note**: `PDK_ROOT` is normalized to the **parent directory** containing `<pdk_id>/libs.tech/` (so `$PDK_ROOT/$PDK/libs.tech` resolves cleanly across Magic, ngspice, and LibreLane), whereas `PRISM_PDK_ROOT` points to the installed PDK root itself. Existing chip oracles that previously concatenated `$PRISM_PDK_ROOT/ihp-sg13g2/...` should read `$PDK_ROOT/$PDK/...` (or use `PRISM_PDK_ROOT` directly when pointing at the PDK leaf).
- **Non-root / `sudo`-less hosts**: In addition to `/opt/prism-tools` and `/opt/prism-pdk`, PRISM automatically discovers `~/.local/bin`, standard Ciel/Volare layouts (`~/.ciel/ciel/<family>/versions/<rev>`, `~/.volare/`), `PRISM_PDK_BASE`, `PRISM_TOOLS_BASE`, and `PRISM_PDK_ROOT`.
- **PDK-required tool Python modules**: When a PDK recipe declares `required_tool_python_modules` (e.g. `klayout.db` for `ihp-open-pdk`), `prism toolchain check` verifies that module even if `"python_module": true` was omitted from `governance/toolchain.json`, and prints an actionable remediation hint if missing.
- **GF180MCU notes**:
  - ngspice typical corner section is `typical` (not `tt`).
  - Batch Magic runs receive `PRISM_MAGIC_PRELUDE` from the recipe to alias `::gf180mcu::ruleset` in batch device generation.
  - Offline non-root LibreLane 3.0.14 container runs should pass `--network=none --read-only --user $(id -u):$(id -g) -e HOME=/tmp` plus `--manual-pdk --pdk-root /pdk --pdk gf180mcuD`, and explicitly set `LIB`, `STA_CORNERS`, and `DEFAULT_CORNER` in the design `config.yaml` when PDK `config.tcl` only sets legacy `CELL_LIBS`.
- **Offline hosts**: pass `--offline-cache <dir>` containing pre-fetched archives or PDK Git bundles.
- **Large PnR containers (LibreLane)**: declared via `containers` with an immutable `sha256:` digest and verified in Rootless Docker with `--network=none --read-only`.

## 3. Oracle Handoff and Provenance

In `chip` mode, `governance/toolchain.json` is mandatory:
- `prism doctor --strict` checks `pdk` and `eda` (failing closed on missing declaration, empty PDK directory, version mismatch, or failed functional smoke).
- `prism ralplan-evidence` runs `toolchain check` before Feasibility Study and halts with 0 LLM tokens if anything is missing or mismatched.
- `governance/contract.json` `pdk` accepts `<pdk_id>` or `<pdk_id>@<revision>`, and `intent_spec.json` `process_pdk` matches when it equals or includes `<pdk_id>` as a whole token (e.g. `GF180MCU gf180mcuD / wafer.space Run 3`).
- `_exec_oracle` injects `PRISM_PDK_ROOT`, normalized `PDK_ROOT` (`$PDK_ROOT/$PDK/libs.tech`), `PRISM_PDK_ID`, `PRISM_PDK_REVISION`, `PRISM_MAGIC_PRELUDE`, a clean `PATH` containing only declared tool versions (plus `PYTHONPATH` / `LD_LIBRARY_PATH`), and auto-generates `.spiceinit` from the PDK recipe inside the oracle's temporary `HOME`. Both L1 and Work measurement schemas accept `toolchain_provenance` and reject mismatched tool versions.

## 4. Adding a New PDK or Tool Recipe (1-Page Guide)

Recipes live outside PRISM Core under `toolchains/recipes/` (or any administrator-managed directory passed via `--recipes-dir` / `PRISM_TOOLCHAIN_RECIPES`):

1. **PDK recipe** (`toolchains/recipes/pdk/<recipe-id>.json`):
   - Set `"schema": "prism.toolchain-recipe/v1"`, `"kind": "pdk"`, `"id"`, `"license"`, `"supported_ids"`, `"source": {"type": "git", "url": "https://...", "estimated_size_mb": ...}`, `"install_root_template": "/opt/prism-pdk/{pdk_id}/{revision}"`, `"env_vars"`, `"spiceinit_lines"`, and `"smoke_checks"`.
2. **Tool recipe** (`toolchains/recipes/tools/<tool-id>.json`):
   - Set `"kind": "tool"`, `"binary"`, `"version_args"`, `"version_regex"`, `"install_root_template": "/opt/prism-tools/{id}/{version}"`, `"smoke_args"`, and `"releases"` with pinned HTTPS `url` and 64-hex `sha256`.
3. **Validate**: run `prism toolchain plan --root "$CHIP"` against a test chip declaring the new recipe. No PRISM Core Python/TypeScript code changes are needed.

## Derived chip CI

Set the protected administrator variables `PRISM_CI_SHA` (trusted reusable workflow commit), `PRISM_EDA_RUNNER` (an ephemeral chip runner) and `PRISM_CI_TIMEOUT_MINUTES`. Administrators may set `PRISM_FROZEN=false` only in two states: (1) before the initial freeze while `prism/verification/epoch-1` does not yet exist, or (2) during an authorized Epoch 1 → 2 transition window after `prism epoch-transition` completes (retiring Epoch 1 and verifying revocation of all exported Worker attestations) while `prism/verification/epoch-1` remains protected and `prism/verification/epoch-2` does not yet exist. Setting `PRISM_FROZEN=false` alone never revokes or grants authority. Restore `PRISM_FROZEN=true` (or remove the override) immediately upon Epoch 1 freeze or Epoch 2 freeze/branch publication; if transition is interrupted before completion, stop and resume `prism epoch-transition` rather than toggling the variable. Protect the caller workflow and require the trusted check so a PR cannot substitute a different workflow.

Provision the PDK, tools and libraries in dedicated versioned directories. Verify that the disposable Linux runner supports `bwrap`. Keep credentials, signing keys and ledgers outside the sandbox. If the smoke test and execution resolve different versions, check PATH, installation roots and libraries before retrying.

### Disposable Self-Hosted JIT EDA Runner

To run `prism-chip-gate.yml` on a generic derived chip without exposing persistent credentials or relying on bare hosted runners, compile a lock from the pinned commit, build sealed `proxy` + `eda-runner` container images, and supply a single-use JIT runner per queued PR job:

```bash
# 1. Compile toolchain.lock.json from the pinned base commit (read-only on chip repo)
prism toolchain plan --root "$CHIP" --revision "$BASE_SHA" --lock-out "$LOCK_PATH"

# 2. Build hardened disposable images + offline bwrap/read-only probe + runner profile JSON
bash tools/worker/build-eda-runner.sh --lock "$LOCK_PATH" --downloads "$DOWNLOADS" \
  --output-profile "$PROFILE_PATH" --engine-sha "$ENGINE_SHA" --ci-sha "$CI_SHA"

# 3. Qualify offline, preflight repo variables, supply one queued PR run, or re-verify logs
python3 -B ci/chip_runner.py --profile "$PROFILE_PATH" --profile-sha256 "$PROFILE_SHA256" --qualify
python3 -B ci/chip_runner.py --profile "$PROFILE_PATH" --profile-sha256 "$PROFILE_SHA256" \
  --repository "$REPO" --repo-id "$REPO_ID" --runner-label "$RUNNER_LABEL" --preflight
python3 -B ci/chip_runner.py --profile "$PROFILE_PATH" --profile-sha256 "$PROFILE_SHA256" \
  --repository "$REPO" --repo-id "$REPO_ID" --runner-label "$RUNNER_LABEL" \
  --pr "$PR" --run "$RUN_ID" --base-sha "$BASE_SHA" --head-sha "$HEAD_SHA" \
  --merge-sha "$MERGE_SHA" --workflow-sha "$CI_SHA" --pr-kind "$PR_KIND" \
  --target-lock-sha256 "$LOCK_SHA256" --supply
```

- `provision-toolchain.sh` records a root-owned read-only lock stamp under `/opt/prism-tools/.prism-toolchain-locks/<lock_sha256>.json` and optionally stages offline wheels under `/opt/prism-tools/wheels/` (`--stage-ci-wheels` / `--stage-ci-pyyaml`).
- Before measurement, `prism-chip-gate.yml` runs `prism toolchain ci-check`, binding `governance/toolchain.json` (`base_sha` for frozen `work_pr` / `oracle_amendment_pr`; `merge_sha` with trusted `engine/toolchains/recipes/` for `pre_freeze_l1` / `epoch_transition_pr`), the runner lock stamp, `bwrap` isolation, and HG1 `verification.json` `toolchain_sha256`. It emits `PRISM_CHIP_TOOLCHAIN_OK` and passes `PRISM_EXPECTED_TOOLCHAIN_SHA256` to `oracle-dag --pr-merge` so preflight and execution cannot diverge.

## Qualifying physical checks

Magic may exit successfully and report clean DRC for nearly empty GDS. Check Tcl errors, top cell, expected layer geometry, pins and devices against a known reference. Netgen can report both Circuits match uniquely and Property errors were found. Reject property errors independently.

Include a partial PEX failure with capacitance but no wire resistance and Nets extracted: 0. Check the expected RC types, devices, pin set and connectivity. Restore port attributes only from existing labels without changing geometry or inventing pins. Keep the original GDS and SHA. A comparison fingerprint ignoring only BGNLIB and BGNSTR timestamps cannot replace the signed original.

When qualifying SPICE PEX extraction, separate pre-`extresist` C-only extraction (`c_only`) from full `rc` extraction (`flatten` + `extresist`) and cross-check R-collapsed active topology and total capacitance conservation via `design_contract.pex_policy` (`reference_netlist`) to catch silent `ResReadNode` ground-capacitance drops and `ResSplitX` / partial `extresist` opens in Magic `< 8.3.713`. Because `ext2spice lvs` resets `cthresh` and `rthresh` to `infinite`, apply threshold commands only after `ext2spice lvs`, and account for `ext2spice short resistor` and `scale off` interactions. Check multi-finger and HBT multiplier (`nx`) consistency and reject unported substrate islands (`unported_substrate_islands`), disconnected ports (`severed_ports`), and single-pin active stubs (`dangling_active_stubs`).
