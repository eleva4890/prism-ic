**English** · [日本語](undine-work.ja.md)

# Post-Freeze DAC Work

Targets SKY130A Epoch 1 nominal `W_dac`. A `Pass` here covers **nominal (TT, 1.8 V, 27 °C) electrical checks and static budget only**—remaining 26 PVT corners, area, final GDS, DRC/LVS/PEX, integration, and HG2 remain unverified. 26e is reference-only.

## Unlock Check and Measurement

Requires manual merge and `--activate` from [Undine HG1](undine-hg1.md) with [common pinned vars](undine-hg1.md#prerequisites-and-trust-boundaries). [undine_work.py](../packages/prism-cli/prism_runtime/undine_work.py) verifies pinned release, HG1 contract/parents, post-HG1 [design history and protected inputs](hg2.md#design-history-and-protected-inputs), and the [Personal](personal.md) ledger before and after measuring (no re-signing required):

```bash
work=(undine-work --mode undine --repo-id "$REPO_ID" --engine-root "$ENGINE"
      --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json)
"$PRISM_CLI" "${work[@]}" --root "$CHIP" --status
```

The [pinned DAG](../packages/prism-cli/prism_runtime/templates/dac/dag.yaml) permits editing only `workspace/cells/W_dac/design.json` (canonical UTF-8 JSON without trailing newline; `driver_n_um` is `2` or `4`):

```json
{"driver_n_um":2,"schema":"prism.dac-design/v1","work":"W_dac"}
```

Measure in the pinned [Undine environment](../packages/prism-cli/adapters/undine/README.md) into a fresh external `WORK_OUTPUT` path:

```bash
"$PRISM_CLI" "${work[@]}" --root "$CHIP" --output "$WORK_OUTPUT"
```

Store `receipt_sha256` externally on exit 0 (exit 1 = electrical/budget fail; exit 2 = evidence/input/env error).

## Re-verification and Independent CI

Re-verify locally on the same HEAD (or compare against an ancestor via `--status --previous "$OLD_HEAD"`):

```bash
receipt=(--receipt "$WORK_OUTPUT" --receipt-sha256 "$RECEIPT_SHA256")
"$PRISM_CLI" "${work[@]}" --root "$CHIP" "${receipt[@]}"
```

After [runner qualification](runner-qualification.md) and [Stage 0 supply](runner-qualification.md#stage-0-supply) with a `work` profile on `prism/work-1-<base>`, cross-check external CI on `MERGE_ROOT`:

```bash
"$PRISM_CLI" "${work[@]}" --root "$MERGE_ROOT" "${receipt[@]}" \
  --base "$BASE_SHA" --head "$HEAD_SHA" --merge "$MERGE_SHA" --pr "$PR"
```

`external_matched` requires agreement across receipt, signed Freeze, fresh local re-measurement, and latest Actions run/jobs (comparing full raw waveforms after the 3 header lines). Both `receipt_matched` and `external_matched` leave `work_result=Unverified`.
