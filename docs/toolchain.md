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
- Bundled tool recipes: `ngspice`, `magic`, `klayout`, `yosys`, `opensta`, `iverilog`, `openvaf`. Bundled PDK recipes: `ihp-open-pdk` (with pinned OpenVAF OSDI compilation) and `sky130a` (pinned Volare prebuilt `.tar.zst` archives).
- **Offline hosts**: pass `--offline-cache <dir>` containing pre-fetched archives or PDK Git bundles.
- **Large PnR containers (LibreLane)**: declared via `containers` with an immutable `sha256:` digest and verified in Rootless Docker with `--network=none --read-only`.

## 3. Oracle Handoff and Provenance

In `chip` mode, `governance/toolchain.json` is mandatory:
- `prism doctor --strict` checks `pdk` and `eda` (failing closed on missing declaration, empty PDK directory, version mismatch, or failed functional smoke).
- `prism ralplan-evidence` runs `toolchain check` before Feasibility Study and halts with 0 LLM tokens if anything is missing or mismatched.
- `governance/contract.json` `pdk` accepts both `<pdk_id>` and `<pdk_id>@<revision>` and cross-checks against `toolchain.json`.
- `_exec_oracle` injects `PRISM_PDK_ROOT`, `PRISM_PDK_ID`, `PRISM_PDK_REVISION`, a clean `PATH` containing only declared tool versions, and auto-generates `.spiceinit` from the PDK recipe inside the oracle's temporary `HOME`. Measurements record `toolchain_provenance` and reject mismatched tool versions.

## 4. Adding a New PDK or Tool Recipe (1-Page Guide)

Recipes live outside PRISM Core under `toolchains/recipes/` (or any administrator-managed directory passed via `--recipes-dir` / `PRISM_TOOLCHAIN_RECIPES`):

1. **PDK recipe** (`toolchains/recipes/pdk/<recipe-id>.json`):
   - Set `"schema": "prism.toolchain-recipe/v1"`, `"kind": "pdk"`, `"id"`, `"license"`, `"supported_ids"`, `"source": {"type": "git", "url": "https://...", "estimated_size_mb": ...}`, `"install_root_template": "/opt/prism-pdk/{pdk_id}/{revision}"`, `"env_vars"`, `"spiceinit_lines"`, and `"smoke_checks"`.
2. **Tool recipe** (`toolchains/recipes/tools/<tool-id>.json`):
   - Set `"kind": "tool"`, `"binary"`, `"version_args"`, `"version_regex"`, `"install_root_template": "/opt/prism-tools/{id}/{version}"`, `"smoke_args"`, and `"releases"` with pinned HTTPS `url` and 64-hex `sha256`.
3. **Validate**: run `prism toolchain plan --root "$CHIP"` against a test chip declaring the new recipe. No PRISM Core Python/TypeScript code changes are needed.
