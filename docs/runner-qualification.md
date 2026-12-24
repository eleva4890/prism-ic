**English** · [日本語](runner-qualification.ja.md)

# SKY130A Ephemeral Runner Qualification and Supply

> [!NOTE]
> Repository names such as `eleva4890/prism-*` in this guide are maintainer-only private rehearsal examples. Replace them with your own private repositories and numeric repo IDs when operating independently.

Qualify the disposable VM against a dedicated private QA repository before moving to [Stage 0 Supply](#stage-0-supply). Keep images, registration targets, and profiles strictly separate.

## Qualification Scope

Verifies disposable VM ↔ GitHub Actions connectivity, real SKY130A measurement, and evidence parity (separate from [chip PR verification and HG1](undine-hg1.md)).

- [qualify.yml](../ci/undine/qualify.yml) runs `workflow_dispatch` with `permissions: {}` and label `prism-dac-qa-<run ID>`; [jit.py](../ci/undine/jit.py) passes a single-use JIT config over a pipe after checking repo, tree, workflow, and run state.
- Docker isolates [QEMU](../ci/undine/offline.py) (KVM, read-only SquashFS, unprivileged UID 1100, tmpfs scratch) from [Squid](../ci/undine/network.py) ([egress.conf](../ci/undine/egress.conf) allowing only pinned GitHub endpoints); [guest-init](../ci/undine/guest-init) and [guest-check](../ci/undine/guest-check) run `sync --check` and `gate-ci --mode undine`.

### Administrator Build and Offline Checks

Build `qemu`, `proxy`, and `guest` images from [ci/undine/Dockerfile](../ci/undine/Dockerfile), assemble SquashFS disks with [assemble.py](../ci/undine/assemble.py) (using pinned [Actions runner v2.339.1](https://github.com/actions/runner/releases/tag/v2.339.1), PyYAML wheel from [uv.lock](../packages/prism-cli/uv.lock), [DAC lock](../packages/prism-cli/adapters/undine/fixtures/dac/undine.lock) Undine checkout, SKY130A PDK, and a disposable [Bootstrap](../BOOTSTRAP.md) fixture), then run offline & egress checks:

```bash
set -euo pipefail
umask 077
mkdir -m 700 "$QA" "$QA/disks"
for target in qemu proxy guest; do
  docker build --target "$target" --iidfile "$QA/$target.id" - < ci/undine/Dockerfile
done
QEMU=$(<"$QA/qemu.id")
PROXY=$(<"$QA/proxy.id")
GUEST=$(<"$QA/guest.id")
```

```bash
python3 -B ci/undine/assemble.py "$QA/disks" --system-image "$GUEST" --undine "$UNDINE" \
  --downloads "$DOWNLOADS" --pdk "$PDK" --chip "$FIXTURE" --merge "$MERGE"
python3 -B ci/undine/offline.py "$QA/disks" --image "$QEMU" --merge "$MERGE" \
  --output "$QA/offline.log" > "$QA/offline.json"
python3 -B ci/undine/netcheck.py "$QA/disks" --image "$QEMU" --proxy "$PROXY" --output "$QA/net.log"
```

### Single Qualification Run

Dispatch **PRISM isolated SKY130A runner qualification** on `main`, then supply once (and optionally re-verify read-only via `--verify JOB_ID RUNNER_ID`):

```bash
args=("$QA/disks" --image "$QEMU" --proxy "$PROXY" --offline "$QA/offline.json" \
  --run "$RUN_ID" --output "$QA/guest-$RUN_ID.log")
python3 -B ci/undine/jit.py "${args[@]}" --supply > "$QA/result-$RUN_ID.json"
```

## Stage 0 Supply

Assign `prism-undine-ephemeral-v1` in [prism-gate.yml](../.github/workflows/prism-gate.yml) exclusively to single-use VMs built from pinned [DAC](../packages/prism-cli/adapters/undine/fixtures/dac/undine.lock) / [sensor](../packages/prism-cli/adapters/undine/fixtures/sensor/undine.lock) locks and [guest-hook](../ci/undine/guest-hook). [stage0.py](../ci/undine/stage0.py) serves HG1 and [DAC Work](undine-work.md) (never HG2):

```bash
python3 -B ci/undine/netcheck.py "$VM" --stage0 --image "$QEMU" --proxy "$PROXY" --output "$VM/net.log"
vm=(--profile "$VM/profile.json" --profile-sha256 "$PROFILE_SHA256")
python3 -B ci/undine/stage0.py "${vm[@]}"
```

```bash
python3 -B ci/undine/stage0.py "${vm[@]}" --supply --pr "$PR" --run "$RUN_ID" \
  --head "$HEAD_SHA" --merge "$MERGE_SHA" --request-sha256 "$REQUEST_SHA256" \
  --output "$VM/guest-$RUN_ID.log"
```

`runner_observed` never replaces external `ci-verify` (HG1) or `undine-work --receipt` (Work).

## HG2 Reference Supply

Builds a separate `hg2.sqfs` image via [hg2_image.py](../ci/undine/hg2_image.py) pinned to [hg2-wheels.sha256](../ci/undine/hg2-wheels.sha256) and [tt_precheck.sha256](../packages/prism-cli/prism_runtime/tt_precheck.sha256) (using [tt-stage](../packages/prism-cli/adapters/undine/README.md#reference-shuttle-staging-and-origin-verification) and [hg2_ci.py](../packages/prism-cli/prism_runtime/hg2_ci.py)):

```bash
python3 -B ci/undine/hg2_image.py "$VM" "$ASSETS" "$PYYAML_WHEEL" "$PRISM_WHEEL" "$BASE_OS" \
  --system-sha256 "$BASE_OS_SHA256"
```

### From Generation to Verification

Create the protected request via [hg2_request.py](../ci/undine/hg2_request.py) (with [Undine](../packages/prism-cli/adapters/undine/README.md) env), qualify offline + egress, supply, and verify via [hg2_runner.py](../ci/undine/hg2_runner.py) and [hg2_guest.py](../ci/undine/hg2_guest.py):

```bash
tools=(--python "$PRECHECK_PYTHON" --magic "$MAGIC" --tools "$ASSETS/tt"
       --pdk-root "$ASSETS/pdk26e/extracted" --klayout-deb "$ASSETS/klayout_0.30.12-1_ubuntu24.04_amd64.deb")
python3 -B ci/undine/hg2_request.py "${tools[@]}" --head "$REVIEW_HEAD" \
  --artifact-head "$ARTIFACT_HEAD" --artifact-run "$ARTIFACT_RUN" \
  --design "$DESIGN" --design-sha256 "$DESIGN_SHA256" --reference-sha256 "$REFERENCE_SHA256" \
  --license "$LICENSE" --license-sha256 "$LICENSE_SHA256" --output "$INPUT"
```

```bash
args=("${tools[@]}" --profile "$VM/profile.json" --profile-sha256 "$PROFILE_SHA256"
      --input "$INPUT" --request-sha256 "$REQUEST")
python3 -B ci/undine/hg2_runner.py "${args[@]}" --qualify --output "$QA"
python3 -B ci/undine/hg2_runner.py "${args[@]}" --supply "$RUN" --output "$EXECUTION"
python3 -B ci/undine/hg2_runner.py "${args[@]}" --verify "$RUN" "$RUNNER" "$JOB" --output "$RECHECK"
```

In [reference rehearsal](hg2.md#reference-rehearsal), `can_tapeout` and `can_promote` are always `false`.
