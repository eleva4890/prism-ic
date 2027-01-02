**English** · [日本語](rev51-design-contract.ja.md)

# Design contract and tapeout review for generic chips

At HG1, record who will resolve each open question, what evidence is needed and what would close it. At HG2, verify each obligation against the final candidate. A passing check alone cannot resolve every concern associated with that check.

A new formal freeze in `chip` mode requires `design_contract` in `governance/plan.json`. The experimental flow supports Epoch 1. You can set up the project, run the Interview and diagnose missing inputs before completing the contract. Keep existing freezes on their original pinned engine.

## HG1 decisions

**Check reproducibility before HG1.** Run a small positive control twice with the same inputs. Compare source file hashes and check for timestamps, randomized content and parallel output order. The final GDS and product PEX measurements can come later.

HG2 requires byte-identical final GDS and extracted netlist. Replaying a fixed extraction cannot demonstrate reproducible extraction from the GDS. Ordinary measurement sources must match their recorded hashes on each run and across runs. Core checks identity and the reported values. It does not recalculate arbitrary metrics from waveforms. Use known inputs and independent review to check the calculation.

To bind deterministic values directly to a numeric source, freeze `condition-values/v1` at HG1. Each run must match its own canonical JSON for every condition. Only comparisons across runs use `measurement_tolerances`. The default is zero and any verdict reversal fails. Preserve the originals without post-processing or substitution.

The design authority reviews the requirements, operating envelope, interfaces, assumptions, permitted idealizations, verification methods, outstanding obligations, physical budgets, attempt limits and exit criteria. HG1 authorizes design exploration. Tapeout needs a separate review.

1. Separate mandatory requirements from targets in the Interview. Lean 4 is optional for mathematical properties. State the assumptions behind any proof and check PDK interpretations separately.
2. Run a Walking Skeleton that exercises the main functions, signal meanings and connections. SystemVerilog is the usual choice. A behavioral model may suit an analog design. Keep requirement IDs, stimuli, sampling times and units consistent as the implementation changes.
3. Use calculations or small circuits to test the most uncertain assumptions. Identify the operating points where margin could vanish and when to reconsider the architecture.
4. Demonstrate the PDK/EDA path, measurement calculations and verifier response to good and bad inputs. The functional model alone cannot clear G1. The existing DAG, evidence, permission, physical budget and independent review rules still apply.
5. Review unresolved objections, omitted points and independent checks. Adopting a suggestion requires changing the plan and repeating the relevant measurements and review. An AI proposal alone creates no new obligation.

Use `prism hg1-precheck` to identify gaps. For DRC, LVS or PEX in `required_checks`, demonstrate verifier discrimination on controls before HG1. Check candidate designs during implementation and verify the final design at HG2. The finished product GDS and post-PEX performance are not due at HG1.

### Conditions and acceptance criteria

Start with `make_plan` and `test_g1_real_control_path_and_submission` in the [synthetic example](../packages/prism-cli/tests/test_rev51_contract.py).

| Field | Contents |
|---|---|
| `schema` | `prism.design-contract/v1` |
| `requirements` | Verification targets covering every mandatory Interview ID |
| `qualification` | Method-specific inputs, independently derived expectations and faults to detect |
| `qualification_cmd` | Frozen L1 executable, default `verify/run_l1.py` |
| `obligations` | Work deferred for explicit verification on the final candidate |
| `model_interpretations` | Interpretation, comparison, scope and associated obligation |
| `inspection` | `node`, `schematic` and `gds` filenames, plus same-directory cells and symbols in `dependencies` |

Declare `mode` as `deterministic` or `mc`. Include an `mc` configuration only in the latter case. Give multiple targets for one requirement distinct keys with a shared `requirement_id`. Use `qualification_id` to share qualification for the same node, command and calculation. Measure the Interview corners on the axis identified by `corner_axis`. An exclusion cannot replace an explicitly required measurement.

Record `node, check, metric, owner, stimulus, window, calculation, rounding, invalid_policy, evidence`. The node must require the check. Match `direction, unit, scale, limit_scaled` and ranges or enumerations to the Interview. List allowed `idealizations`, using an empty list if none are permitted.

This fragment includes the simultaneous high-voltage and high-temperature endpoint.

```json
{
  "domain": {"mV": [1080, 1320], "temperature": {"min": -40, "max": 85, "unit": "°C"}},
  "conditions": {
    "cold_low":  {"mV": 1080, "temperature": -40},
    "hot_low":   {"mV": 1080, "temperature": 85},
    "cold_high": {"mV": 1320, "temperature": -40},
    "hot_high":  {"mV": 1320, "temperature": 85}
  }
}
```

`conditions` must be nonempty. Account for every boundary combination of discrete levels and continuous endpoints. For each unmeasured boundary, record `point, reason, justification` in `exclusions`. Choose `inapplicable`, `analytic_bound`, `monotonicity` or `covered_by`. The last requires `by` referencing a measured condition ID. Engineers and reviewers assess missing axes, interior extrema and the justification for exclusions.

#### Design contract v2 (`prism.design-contract/v2`)

New v2 contracts tighten obligation linkage, observation windows, and fault-control scoping:

- **Obligation linkage**: Each entry in `obligations` must declare either `requirement_id` (matching a requirement on the same `node` and `check`) or both `non_numeric_kind` (`structural_drc`, `structural_lvs`, `connectivity`, `protocol_assertion`, or `artifact_presence`) and `non_numeric_reason`. Combining both or adding unknown fields is rejected. Non-numeric obligations cannot share measurement evidence with a registered requirement.
- **Observation windows**: Every v2 requirement must declare `observation_window`:
  - `{"window_kind": "interval", "start_scaled": <int>, "end_scaled": <int>, "scale": <int> > 0, "unit": "<unit>"}`
  - `{"window_kind": "instant", "at_scaled": <int>, "scale": <int> > 0, "unit": "<unit>"}`
  - `{"window_kind": "static", "reason": "<4..240 printable chars>"}`
  Runtime `prism_review.json` rows (both primary and `independent`) must emit matching `observed_window` (checked by exact integer cross-multiplication across scales). When a measurement emits `observed_windows` (keyed by requirement ID when multiple requirements share `(node, check)`), it must agree with both the contract and `prism_review.json`.
- **Control fixture scoping**: In `verify/fixtures/<node>/[checks/<check>/]expected-fail.json`, v2 requires non-empty `expected_fail_checks` (exact inversion; `allow_additional_failures: true` is forbidden) and `fault_files` / `fault_keys` scoping every modified JSON leaf key path (escape literal `\`, `.`, `[`, `]` with `\`). Control measurements must report valid `observed_windows` on both good and bad runs. Non-exercised windowed requirements are surfaced in `unverified_window_requirements`.
- **Pre-HG1 review items**: `hg2_closure_items[].requirement_id` is only permitted in Challenger/Critic schemas and records when `governance/plan.json` defines `design_contract`.

Monte Carlo support is limited to counting violations for fixed seeds. Specify `model, variation, outliers, first_seed, samples, max_violations`, `statistic="violations"` and `invalid="reject"`. Each condition needs the entire consecutive seed sequence. Missing, unconverged, duplicate or substituted samples invalidate the evidence. Zero observed violations do not establish a production defect rate. Other statistics and confidence intervals are outside this flow.

### Assumptions and verifier qualification

- Register numeric assumptions in `governance/assumptions.yaml` and reference them via `assumption_ids`. Record value, bounds, dependent Work, measurement node, metric, rationale, unit, `conditions, margin, retreat`. Reverify affected Work after a violation.
- For model interpretation risks such as double-counted parasitics, record `model, interpretation, comparison, scope, obligation_id` in `model_interpretations`. Matching model versions alone cannot establish the interpretation.
- Separate `functional, environment, feasibility` in `probes`. Each `qualification` entry has `kind, source, cases`. For every probe and case freeze the `input` path, `sha256` and independently calculated `expected` observations.
- Use `good, bad` for digital and integration checks. Numeric checks also need `boundary, missing`. Waveform checks add a known `reference`. PDK-dependent checks need a `pdk` example. Show the reviewer why each fault was chosen.
- Runtime passes `PRISM_CONTROL_INPUT` at `PRISM_STAGE=QUALIFICATION`. Return actual results such as `{"valid":true,"observations":{"value":1000}}`. To test rejection of missing data, use `expected_valid: false` and an observation identifying the fault. A good control must emit the same evidence format as a formal run. These controls complement existing checks.
- Use a signed Oracle Amendment for verifier defects. Requalify the effective executable and plan together before measuring candidates. Reuse requires matching inputs, verifier and applicable generation. HG2 requires fresh measurements. Changes to criteria or idealizations require a new HG1 review.

### Distribution and attempt records before freeze

On Linux or WSL prepare `gh`, OpenSSH and `bwrap` with user namespaces. The administrator provides the tool environment and PATH. Keep keys and ledgers inaccessible to verifiers.

1. Use `prism oracle-amend prepare --root CHIP --folder PRIVATE` to identify the public key. Point `PRISM_AMENDMENTS_FOLDER` outside the chip at the signed records and public key. Never share the private key.
2. Set `design_contract.distribution` with the numeric GitHub `repository_id`, `signer_sha256` and `ledger_path_sha256`. The last is SHA-256 of the resolved absolute path of the external `PRISM_EPOCH_LEDGER` encoded with `os.fsencode`, without a newline.
3. A single user uses the default authenticated ledger. Multiple writers need a dedicated shared directory (2770) and separate private Ed25519 keys at `~/.prism/epoch-accounting` (0600). For `accounting_signers`, hash the first two fields of each public key joined by one space with SHA-256. Keep these keys separate from distribution keys. Protect each user's `~/.prism/epoch-floors` and the sibling `<directory>.prism-checkpoints` (same group, 2770). Initialize only with the first release. Never reset missing history or roll back checkpoints with the ledger.
4. For shared use an administrator must first create an empty regular file at `/var/lib/prism/epoch-usage/<repository_id>-<40-character-frozen-commit>.jsonl`. The parent must be root-owned and writable only by root. The file must be root-owned, group-specific, mode 0660 and append-only (`chattr +a`). Use a Linux filesystem that supports the attribute. Never recreate or truncate an existing file. Preserve the signed records if attempts cannot be verified.

The authenticated history protects Work attempt counts. CPU time is reported separately from elapsed time for each stage and Work. Missing CPU data alone cannot block approval. There is no CPU stop percentage or HG2 CPU reservation. Attempt and amendment limits, timeouts, isolation and process cleanup remain enforced.

For unfrozen projects, preserve the originals. Remove legacy `compute_budget`, monetary and token budget fields only in the unfrozen copy. Reconfirm attempt limits and exit criteria with the project owner. Search weights are `failure_weight`, `target_gap_weight`, `stale_reverify_weight` and `min_net_evi`. Obtain permission separately for services and external transfers.

### Synchronizing the active verifier

Restrict updates to `prism/verification/epoch-1` to administrators and prohibit force updates and deletion. Pause Work PR merges before initial publication or amendment approval. Branch protection alone cannot invalidate earlier successful checks.

1. After HG1 activation, run `prism oracle-amend stage --root CHIP --folder PRIVATE --frozen-commit SHA --hg1-manifest MANIFEST --release-out NEW`. Use a new directory outside the chip. The first commit has no parent. Include only the public release files. Exclude private folders, keys, attempt records and raw measurements.
2. Use `oracle-amend approve` for corrections, with `--new-plan` for allowed changes to the execution target. Stage again with `--previous-release TIP --amended-oracle-revision REVISION`. The previous release is the sole parent. A `qualified=false` result (exit 1) records failure. Distribute the failed generation and keep measurement stopped until the next authorized correction. Preserve the history.
3. Resolve the same published Git commit locally and in CI. An explicit ledger or revision cannot override it. If current identity cannot be verified, stop formal measurement.
4. Request rechecks with `python3 tools/recheck_work_prs.py REPOSITORY_ID TIP --rerun` using the full commit SHA. Check again without `--rerun`. Update the base and retest any unverifiable PR. Resume merges only when all affected PRs pass on the current generation.

For an unpublished amendment, retry staging the same signed change once ready. To cancel, suspend distribution and check `record_sha256` in `oracle-amend list --json`. Give `oracle-amend approve --amendment FILE` a `prism.cancel-pending-amendment/v1` object with `frozen_commit, cancelled_sha256, reason`. Only the single pending change after the published generation can be cancelled. Preserve the signed cancellation and count. Discard the obsolete staged release from publication.

## HG2 evidence

### Example verifier output

Use `design_contract.inspection` to select the node, schematic, dependencies and GDS for reading. For chip-level artifacts use explicit names such as `final_gds.gds` and `extracted_netlist.spice`. Register each original filename and byte SHA-256 in `artifacts`. Match the viewed GDS to the final GDS. Distinguish a missing submission from an unreadable format or a digest mismatch. An extension alone cannot identify the final output.

This excerpt builds verifier output from a frozen obligation and actual results. `document` holds the `prism_review.json` fields described below. `checks` belongs to the same measurement. Use Core canonicalization for `digest` without requiring the engine in the chip sandbox.

```python
item = dict(obligation, obligation_id="contract:" + obligation["id"])
key = digest(item)
source = item["evidence"]
result = evaluate_criterion(item, measured)
checks["closure:" + key] = result
document["closures"].append(dict(
    obligation_id=item["obligation_id"], obligation_sha256=key,
    check=item["check"], result=result, evidence=source, sha256=artifacts[source],
    plan_sha256=document["plan_sha256"], oracle_tree_sha256=document["oracle_tree_sha256"],
))
document["requirements"][rid][cid] = dict(
    point=rule["conditions"][cid], valid=valid, value=scaled_integer,
    contract_sha256=digest(rule), idealizations=used, file=rule["evidence"],
    sha256=artifacts[rule["evidence"]],
)
```

The [executable example](../packages/prism-cli/tests/test_rev51_contract.py) `test_measured_archive_and_readonly_review_with_no_release` archives the originals, records measurements by condition and verifies three separate closures. The dossier displays Layer 0 records. The gate rechecks originals before signing.

Review the final candidate, primary evidence, independent audit and residual risks alongside the existing physical checks, physical budgets, exceptions, signatures and pre-submission checks.

- Emit the originals and `prism_review.json` under `PRISM_ARTIFACTS_DIR`. Include each file's SHA-256 in `artifacts`. Use [Core canonicalization](../packages/prism-cli/prism_core/canonical.py) for object digests.
- Bind `prism.review-measurements/v1` to `node, frozen_commit, candidate_commit, plan_sha256, oracle_tree_sha256`. Use `PRISM_FROZEN_COMMIT, PRISM_CANDIDATE_COMMIT, PRISM_EFFECTIVE_PLAN_SHA256, PRISM_ORACLE_TREE_SHA256` for identity.
- For `requirements[target_id][condition_id]`, include `point, valid, contract_sha256, idealizations, file, sha256` and `value` or `samples`. Hash the complete target definition. Include `seed, valid, value` per sample. Audit the code for undeclared idealizations.
- For a selected `independent_method`, record `independent` at the smallest margin, including method, target, condition, idealizations, result, validity, evidence and hash. Use a different calculation in `independent_cmd`. The same input hash (`input_sha256`) is allowed. The reviewer and engineer judge the method's independence. Use `measurement_tolerances` keyed by `node.metric`. A changed pass/fail result is a mismatch even within tolerance.
- Each obligation specifies `id, source, summary, owner, evidence, criterion, node, check, scope`. For each `closures` row check `obligation_id` (`contract:originalID`), `obligation_sha256, check, plan_sha256, oracle_tree_sha256, evidence, sha256, result`. Use the digest of the complete frozen `hg2_closure_items` entry. The original evidence, parent check and obligation-specific `checks["closure:" + digest]` must all support closure. Map shared evidence separately to each obligation.

For tolerance-aware deterministic comparisons use `evidence_format="condition-values/v1"` and a `*.values.json` original containing canonical `schema="prism.condition-values/v1"`, `contract_sha256` and an integer `values` map by condition ID. Specify a separate primary `independent_input` for independent calculations. Verify each run's hashes against its own originals. Unspecified formats require byte-for-byte agreement across runs.

### Inspection and independent review

1. For `hg2-layer0`, supply verified `--artifacts-dir` and a new external `--inspection-out`. Check the candidate, self-contained Xschem `.sch` with adjacent `.sym` dependencies, and final GDS against `identity.json`. Verify mappings for converted views.
2. A rerun uses the same verifier and input. Re-extraction starts from the same GDS. Independent verification uses a different method. A separate machine alone establishes only a rerun.
3. Use the uncached DAG and frozen HG1 with `hg2-layer0 --audit-request-out` and `--audit-engine-sha`. Check any amended verifier against its signed release. Repeat `--audit-source` for each permitted `verify/` or `governance/` file; to stay under 256 KiB, use excerpts (`verify/run_work.py#func_name` or `verify/run_work.py:L10-L80`, bound to the full-file SHA-256). Any requested source that cannot decode or fit fails non-zero. Inspect `omitted_sources`. Generation does not send anything.
4. Check the contract, assumptions, results, source, omissions and disclosure permissions. Start the Controller with `HOME="$(mktemp -d /var/tmp/prism-pi.XXXXXXXX)"` from `~/prism-chips/<same-name>`, verify preconditions first with `prism launch --mode chip --engine-root "$ENGINE_ROOT" --engine-sha "$ENGINE_SHA" --ci-sha "$CI_SHA" --work-review "$REQUEST" --dry-run -- --tools workflow`, then launch Pi with `--tools workflow` and run `tapeout-gate` in the foreground with `budget={"agentLaunches":{"hard":3}}` and `args={"work_review_sha256":"<sha256>"}` (up to 2 decision-preserving schema/reference repairs are allowed; `dry_run:true` checks with 0 AI calls). The Reviewer gets no tools. Review is required even if every Work passed on the first attempt.
5. Verify handoff preconditions with `handoff.py --pi-run <run> --work-review --dry-run` before sharing, then supply the original Controller run directory to `--audit`. The formal path reconstructs the request and checks the execution record, all repair attempts (ruling invariance), model, candidate and review. An isolated ballot file is insufficient.

If the design stalls, same-Epoch fixes use the existing attempts. After a signed `NextEpoch` decision and candidate matching, use `next_epoch_reference` for lessons only. Never carry forward approvals, passing evidence or exceptions. Generic formal Epoch 2 remains unavailable.

## Local checks

From `packages/prism-cli` run `python3 -m unittest tests.test_rev51_contract` in a development environment. The [tests](../packages/prism-cli/tests/test_rev51_contract.py) use disposable repositories. From the repository root, `python3 tools/rev51_coupled_rf.py` runs the [coupled-resonator example](../tools/rev51_coupled_rf.py) with ngspice. It illustrates sensitivity to parasitics and model interpretation using synthetic data.
