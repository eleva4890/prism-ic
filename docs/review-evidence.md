# Human review evidence

At HG1 the Architect proposes figures with the verification plan. The host checks the intended scope with the owner. The signed plan in `governance/plan.json` may include `signoff_plot_plan`. Only explicitly required entries are binding. A Planner suggestion alone does not add a requirement. Decimal values use strings in canonical PRISM JSON.

```json
{"schema":"prism.plot-plan/v1","plots":[
  {"id":"PM","block":"LDO","title":"Phase margin","node":"W_analog","check":"pm",
   "required":true,"plot_type":"xy","metric":"Phase margin","unit":"deg",
   "x_axis":"Load (mA)","y_axis":"Phase (deg)","x_range":[0,1],"y_range":[0,120],
   "x_scale":"linear","y_scale":"linear","x_points":[0,1],
   "conditions":["ss","tt"],"sweep_conditions":"load across SS and TT",
   "direction":"min","limit":50,"spec_overlay":"minimum phase margin"}
]}
```

Use an existing required check on the named node. Give every required plot its exact ordered sample grid and the complete condition IDs. Use unique IDs for MC draws. Use linear or log axes. The minimum or maximum applies to the entire measured ordinate, in the declared unit. Use separate figures for quantities with different limits. For FFT spectra include `fft` with `n`, `window` and `amplitude`. The verification recipe must compute the spectrum and numerical samples. This renderer never executes a submitted script or infers a pass from an image.

The node oracle writes `prism_review.json` to its external PRISM_ARTIFACTS_DIR and reports its exact file SHA-256 as `artifacts.prism_review`. Use the supplied PRISM_FROZEN_COMMIT and PRISM_CANDIDATE_COMMIT values. Replace the placeholder digest with prism_core.canonical.digest of the complete frozen plot entry.

```json
{"schema":"prism.review-measurements/v1","node":"W_analog",
 "candidate_commit":"<candidate>","frozen_commit":"<freeze>",
 "plots":{"PM":{"spec_sha256":"<entry digest>","traces":{"ss":[[0,58],[1,"52.5"]],"tt":[[0,70],[1,65]]}}}}
```

Optional node material includes normalized `schematic` (xschem document), `layout` (floorplan blocks with id, label, x, y, w, h and explicit wires), `soa` rows (metric, value, unit, condition), rationale, change, constraints and comparison. Preserve the original trial and audit records. For each check binding, optional coverage maps check names to condition records with id and status (pass, fail, aborted, nonconvergent or invalid). Repeated IDs identify the same condition. Aggregate counts without condition records cannot establish a valid sample count.

At HG2 pass the verified artifact directory to `prism hg2-layer0`. Use `prism hg2-dossier` with --output and --progress-out outside the chip. Inspect the review, detail and audit together. Confirm the subject through the existing external decision procedure. A missing required figure cannot be waived. Older approvals remain with their pinned engine.
