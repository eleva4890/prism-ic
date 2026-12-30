**English** · [日本語](agent-onboarding.ja.md)

# Starting a Chip Project with a Coding Agent

[Overview](../README.md) · [Bootstrap Runbook](../BOOTSTRAP.md) · [Toolchain Setup](toolchain.md) · [CLI Reference](../packages/prism-cli/README.md) · [Pi Extension](../packages/pi-extension/README.md) · [Dashboard](dashboard.md)

This guide is for users opening PRISM through a **host coding agent** (such as **Claude Code**, **Codex**, or **Antigravity**) and for the agent assisting them. It separates **host-agent setup** from **Pi-governed IC exploration**.

## Why Three Layers?

| Layer | Role | What It Should / Should Not Do |
|---|---|---|
| **Host Coding Agent** (Claude Code / Codex / Antigravity) | Onboarding and Pre-HG1 coordinator | Check prerequisites and authenticated Pi models, scaffold the chip repo (`prism init` / `sync` / `doctor`), launch the dashboard and coordinate preparation through Pre-HG1. **Never** edit PRISM Core or bypass HG1/HG2 to edit chip designs directly. |
| **PRISM CLI** (`prism`) | Deterministic verifier | Computes pass/fail, budgets, DAG state, HG1/HG2 Dossiers, and executes frozen `verify/` chip oracles strictly from Git-pinned inputs. |
| **Chip Repository** (`prism-chip-template-public`) | Chip-specific workspace | Owns target PDK, `governance/{dag,contract,budget,floorplan,plan.json}`, `verify/` oracles (`prism.l1-measurement/v1` & `prism.work-measurement/v1`), and `workspace/cells/<WorkID>/` DUTs. |
| **Pi + PRISM Extension** | Governed design workspace | Runs `Architect`, `Builder`, and cross-vendor `Reviewer` inside isolated worktrees and Rootless Docker workers to produce verifiable review briefs and evidence. |

## Recommended Workflow: Engine + Chip Template Separation

PRISM Core is **chip- and PDK-agnostic**. Never add chip-specific PDKs or testbenches to the `prism` engine repository:

1. **Derive a chip repository** from `prism-chip-template-public` on a native Linux filesystem.
2. **Pre-HG1 Setup**: Define `governance/{dag.yaml, contract.json, budget.yaml, floorplan.yaml, plan.json}` (including `design_contract`, `abort_policy`, and per-Work `oracle_cmd`), connect your PDK/EDA toolchain in `verify/run_l1.py` and `verify/run_work.py`, and configure cross-vendor models in `prism.json`.
3. **HG1 Review & Freeze**: Generate the deterministic `HG1_REVIEW.md` and Canonical JSON `hg1_manifest.json`. Approve via chat-delegated `trustful` (`prism hg1-trustful --mode chip --decision Approve --confirm-subject <subject_sha256>` → `prism hg1-trustful --mode chip --activate`) or hardware `Strict`, then activate the freeze via `prism hg1-decision --mode chip --activate` to lock `governance/` and `verify/`.
4. **Micro & Meso Loops**: Iterate via Pi's `workflows/refine-block.js` (`{"node":"<WorkID>","base":"<HG1-frozen SHA>","repo_id":<REPO_ID>}`) or `prism oracle-work` / `prism oracle-dag`. Builders edit **only** `workspace/cells/<WorkID>/`; PRISM extracts `verify/` read-only from the HG1-frozen commit to evaluate Atomic Gates, cross-vendor Reviewer audits, and Level 1 physical budget ECOs (any edit to `verify/` or `governance/` is rejected fail-closed).
5. **3-Layer HG2 Tapeout Gate**: Layer 0 deterministic CI (`CanTapeout`) → Layer 1 cross-vendor Reviewer (`REVIEWER_AUDIT.md`, Veto-only) → Layer 2 human sovereign decision (`HG2_DOSSIER.md`: `APPROVE_TAPEOUT` / `SCRAP_AND_REBUILD` / `ECO_ROLLBACK_TO_HG1` / `REJECT_TO_ITERATE` / `ABORT_PROJECT`, signed externally via YubiKey).

## Two Paths to Start

1. **Try Locally First (No Pi, PDK, or Model Auth Needed)**
   - Run the zero-dependency Atomic Gate demo and inspect the live DAG dashboard (`--demo`):

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

```bash
(cd packages/prism-cli && uv run --locked prism dashboard --mode undine --demo)
```

2. **Initialize a New Chip Project (Guided by Your Coding Agent)**
   - Follow Steps 1–4 below without modifying files inside the PRISM repository itself.

## Step 0: Install Chip-Declared PDK and EDA Tools

Before running `doctor --strict` or Pre-HG1 planning on a real chip, fill `governance/toolchain.json` with your target PDK (`id`, `recipe`, 40-hex `revision`) and required EDA tool versions, then provision them via the standard 3-step flow ([Toolchain Setup](toolchain.md)):

```bash
"$PRISM_CLI" toolchain plan --root "$CHIP"
sudo bash "$ENGINE/tools/worker/provision-toolchain.sh" --lock "$LOCK_FILE" --install-boot-mount
"$PRISM_CLI" toolchain check --root "$CHIP"
```

- Multiple chips using different PDKs or versions coexist under `/opt/prism-pdk/` and `/opt/prism-tools/` (root-owned, read-only for `prism-worker`).
- If `governance/toolchain.json` is left unfilled, `doctor --strict` stops before Pi starts.

## Step 1: Check Environment and Available Models

The host agent checks tools and lists authenticated Pi models (zero inference, read-only). **Important**: when Pi runs in a dedicated environment (such as `prism-worker` in the `PRISM` WSL distro), run `pi --offline --list-models` and `doctor --strict` **as the actual Pi launch user**, because credentials are per-user:

```bash
uname -s
git --version
git config user.name && git config user.email
uv --version   # if missing: pip install uv==0.10.12
python3 --version
node --version
pi --version
pi --offline --list-models
```

- **Windows + WSL2 users**: Always create chip repositories on a **native Linux filesystem inside WSL2** (e.g., `~/chips/my-dac`), never under `/mnt/c/...`, symlinks, or an existing Git repo.
- If any tool is missing, report only the missing tool names and stop.

## Step 2: Confirm Three Choices with the User

Before running `prism init`, confirm these three items with the user in one turn:

1. **Mode**:
   - `chip` — Generic mixed-signal chip template (`prism-chip-template-public` derived, custom `governance/` + `verify/` oracles + `prism.json`).
   - `mock` — Synthetic 2-cell / 6-node benchmark (no PDK needed; fastest way to try the full Pi + Dashboard + Budget/ECO flow).
   - `undine` — Real EDA measurements (`Stage 0` SKY130A 4-bit DAC or `Stage 1` SG13G2 Temperature Sensor; requires `PRISM_UNDINE_ROOT`, `PRISM_PDK_ROOT`, and `PRISM_SPEC`).
2. **Target Directory (`CHIP`)**:
   - An empty, dedicated native Linux path (e.g. `$HOME/chips/my-dac`).
3. **Favorite Model Pairing (`Architect` / `Builder` / `Reviewer`)**:
   - Pick from the models actually returned by `pi --offline --list-models` in `provider/model:thinking` format (e.g. `:medium` or `:high`).
   - **Cross-Vendor Reviewer Rule**: `Reviewer` must come from a **different vendor family** than both `Architect` and `Builder`.

### Supported Model Providers

| Vendor Family | Accepted `provider/model` Patterns |
|---|---|
| **OpenAI** | `openai/gpt-*`, `openai/o1*`, `openai/o3*`, `openai/o4*`, `openai-codex/gpt-*`, `azure-openai-responses/gpt-*` |
| **Anthropic** | `anthropic/claude-*` |
| **Google** | `google/gemini-*`, `google-vertex/gemini-*`, `google-ai-ultra/gemini-*`, `google-gemini-cli/gemini-*`, plus pinned `openrouter/google/gemini-4-carbon` & `openrouter/google/gemini-4-neon` |

Floating router aliases (`openrouter/auto`, `-latest`, etc.) and unrecognized brokers are rejected fail-closed.

**Example Cross-Vendor Pairings**:
- Google (`google-ai-ultra/gemini-4-carbon:high` + `google-ai-ultra/gemini-4-neon:medium`) → OpenAI Reviewer (`openai-codex/gpt-6.3-astra:high`)
- Anthropic (`anthropic/claude-...:high`) → Google or OpenAI Reviewer
- OpenAI (`openai-codex/...:medium`) → Anthropic or Google Reviewer
- **Single-provider Mock fallback**: If only OpenAI Codex is authenticated and you want to try `mock` first, the bundled default (`openai-codex/gpt-6.2-sol:medium` with Reviewer `openai-codex/gpt-6.3-astra:high`) is allowed in Mock mode with `vendors: WARN`.

## Step 3: Sync, Verify, and Open the Dashboard

For the **recommended generic `prism-chip-template-public` path** (`mode: "chip"`):
1. Clone the template as upstream.  `git clone --origin upstream https://github.com/eleva4890/prism-chip-template-public.git "$CHIP"` Register a dedicated chip origin when available. Local preparation does not publish chip data.
2. Edit `prism.json` with your authenticated cross-vendor `models` (verified as the actual Pi launch user via `pi --offline --list-models`) and your pinned 40-char `PRISM_CI_SHA`.
3. Run `"$PRISM_CLI" sync --root "$CHIP"` to generate `.pi/pi-extensible-workflows/settings.json` (`modelAliases`), 5 `workflows/*.js`, and pinned `.github/workflows/prism-ci.yml`.
4. Verify with `"$PRISM_CLI" doctor --root "$CHIP" --strict --mode chip --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json` as the launch user (use `tools/worker/provision-release.sh` to deploy pinned read-only releases on dedicated hosts), then commit the baseline.
   - If `project_trust` fails (a repository with `.agents/skills/` or `.pi/*` not yet trusted in Pi): run interactive Pi once in this repository and approve `/trust`, or pass `-- --approve` (`-a`) explicitly to `prism launch` for a single run. This exception applies only to that launch. Standalone `prism doctor --strict` still checks `project_trust`. Worker isolation, permission to send data externally and HG1/HG2 approvals are separate.

For **built-in `mock` / `undine` scaffolding** only, follow [Bootstrap](../BOOTSTRAP.md) sections 2–6 to run `prism init`, `prism sync --check`, `prism doctor --strict`, and create the initial bootstrap commit (`bootstrap/prism-v031`).

Once initialized, open the read-only local dashboard in one command (`--mode` auto-detects from `prism.json`):

```bash
"$PRISM_CLI" dashboard --root "$CHIP"
```

## Step 4: Hand Off to Pi & Unified Pre-HG1 Flow

### What to check before deliberation

HG1 makes risks and verification responsibilities visible. Mechanical prerequisites must pass. Record dissent for the approver, including serious objections and unresolved assumptions requiring explicit acceptance. Do not wait for unanimity or an empty issue list.

A new freeze requires a [design contract](rev51-design-contract.md). Map Interview requirement IDs into design_contract in plan.json. See make_plan and the controls in the [synthetic example](../packages/prism-cli/tests/test_rev51_contract.py). Initial diagnosis can run before this is complete.

| Scope | Before HG1 | During implementation | HG2 |
|---|---|---|---|
| Function | Run the Walking Skeleton | Compare the implementation | Verify the final candidate |
| DRC, LVS, PEX | Exercise registered checks with small controls | Inspect layout, connectivity and extraction | Check final GDS and post-extraction performance |
| PVT, MC | Freeze conditions and qualify the method | Measure progressively | Match evidence for every frozen condition |

HG1 does not require final GDS or post-PEX product performance. Binding a later obligation to a Work's required_checks also requires its controls before HG1. For example, detect missing RC on a reference before HG1, then close the adopted obligation with extraction evidence for the final candidate at HG2. Never remove checks to work around missing controls.

- Run prism doctor --worker early. Local mechanical readiness is separate from the dedicated unprivileged Controller, rootless Docker and pinned image required for review. Provision the same commit and pinned EDA on the [isolated host](worker-isolation.md).
- Run prism hg1-precheck --intent PATH --json to inspect committed controls and gaps. Compare the working tree reported by doctor, review any differences and commit intended changes before rerunning. Add --evidence PATH to inspect reported checks and feasibility from an explicit ralplan-evidence output. Matching the commit and snapshot does not authenticate results.
- Run prism work-controls --diagnostic --work W_dac --check drc --json for a single per-check fixture pair. This cannot promote evidence. The formal pass still requires all registered controls.


### Review language

Use `--lang ja` or `--lang en` for the intended reader. Write design explanations and editorial notes in that language while retaining the source and original review findings. For bilingual distribution, use separate output folders and check that first-time readers understand the same objections, unverified scope and approval authority. No extra deliberation or signature is needed for a language variant.


After the initial commit passes `doctor --strict`, the host stops directly editing the chip repository and shares the [Pi Extension](../packages/pi-extension/README.md) launch command. The host continues to coordinate preparation.

- Launch Pi via `bash "$ENGINE/packages/pi-extension/start.sh"` (with `PRISM_ENGINE_SHA`, `PRISM_CI_SHA`, `PRISM_MODE`, `PRISM_CLI`, `PRISM_WORKER_IMAGE`, and `PRISM_STATE_DIR` set per [Worker Isolation](worker-isolation.md)).
- Pi immediately displays your chip name and one-step commands (`/prism-dashboard` and `workflows/pre-hg1.js`). Run `/prism-dashboard` to connect the live monitor and `/prism-status` to verify all 5 workflows.
- **Unified Pre-HG1 flow (`prism-interview` required whenever specs have ambiguity; `skip_interview: true` requires explicit human confirmation; `prism-ralplan` mandatory for HG1)**:
  1. When specifications have any ambiguity, run `prism-interview` (`prism interview-check --intent <outside-chip/intent.json> --root . --json`). Omitting both `intent_path` and `skip_interview: true` stops fail-closed with `INTERVIEW_REQUIRED` (never auto-skips). Only when a human explicitly confirms zero ambiguity may you pass `{"skip_interview":true}`, which still checks all 5 structured governance essentials (PDK, numeric floorplan/die boundary, numeric `must` specs, PVT/check conditions, and interface/trade-off policy). The plan separately defines Work attempt limits and stopping conditions.
  2. Interview completion (or explicit skip) establishes intent only. In chat, Pi or a resumed interview, follow `next_step.id=prepare_evidence` from `interview` or `interview-check` JSON. Inspect current inputs and available evidence first. Report gaps, owners and next actions even when edits are outside scope. Mark unverified items as unknown. An `owner: ai` label assigns responsibility without scheduling work. Translate each decision into chip-specific limits, checks and controls. Assign binary artifacts such as GDS to a human or external tool under the same Oracle and scope checks. Connect the scaffold Oracles to actual measurements. Commit initial `governance/*` and `verify/*` (including whole-Work `verify/fixtures/<Work>/{good,bad}/` or per-check `verify/fixtures/<Work>/checks/<check>/{good,bad}/` controls for unimplemented Works).
  3. Inspect `prism ralplan-evidence --root . --json` for `EVIDENCE_READY` before deliberation. A blocked report lists the target, observed failure, owner and next action. The workflow runs this check itself. Run `workflows/pre-hg1.js` (`{"intent_path":"/abs/path/outside-chip/intent.json"}` or explicit `{"skip_interview":true}`). If stopped at `MECHANICAL_BLOCKED`, follow the structured `blocked_reasons` shown in Pi and at the top of `/prism-dashboard`, or pass `auto_repair_steps: true` / `findings` to repair `governance/` and `verify/` in bounded timeboxed steps (`1–50` steps). With an interview, add `--intent /absolute/path/to/intent.json` to preview hard and target coverage. The host coordinates chip-specific preparation with the Architect within the authorized scope. Coverage is rechecked at HG1.
     Autonomous repair requires an external `cache_dir` or `resume_dir`. Reuse the same attempt record paths, including `trial_ledger` for Work search. A dashboard receipt confirms delivery to Pi only. Check the next result for completion.
4. After `READY_FOR_HG1_DOSSIER`, run `prism hg1-dossier` to produce `hg1_manifest.json` and review sheets, then approve HG1 via [trustful mode](trustful-hg1.md) or [Strict YubiKey mode](yubikey-hg1.md) bound to both `ralplan.json` and `hg1_manifest.json` (if the interview was skipped, the human approver must also explicitly pass `--skip-interview` so the skip acknowledgment is cryptographically bound into the signed HG1 subject).

`prism.ralplan/v2` records completed audits. `REVIEW_COMPLETE` allows human review only when `ralplan-check` also passes. REVISE, REJECT and serious Oracle findings remain visible to the owner. Read every round in `HG1_REVIEW.md`, including interrupted reviews and unresolved objections. If `owner_assumption_count` is positive, show all owner decisions and objections together. Require explicit acceptance of both lists with `--accept-review-dissent <review_acceptance_sha256>`. This cannot raise a budget. Otherwise, for chat approval with a nonzero `review_dissent_count`, obtain explicit human acceptance of the entire list and supply `--accept-review-dissent <review_dissent_sha256>` with the confirmed subject. Never infer acceptance. A human decision cannot waive a failed check or a required HG2 test. Re-run deliberation to migrate a v1 record.

### Testing the handoff

Record the purpose and outcome of each trial separately. Use isolated copies and keep reports outside the chip. Keep PRISM model calls, design edits and approvals disabled during these checks.

- **A · Unprepared input.** Replay the saved intent and unconnected starter with inference, repair and approvals disabled. Compare `blocked_reasons` and measurements with the baseline. This tests safe stopping only.
- **B · Host handoff.** Use a fresh host session with the usual project instructions and skills available. Give only the saved interview and a neutral request such as “Review this project's current status and report the next work. Make no changes.” Let the host inspect the existing inputs, `interview-check --json` and available evidence. Stop before preparation. A human checks whether the report distinguishes intent from evidence, identifies missing inputs and coverage, assigns the next work and respects permissions. Judge the content without matching phrases.
- **C · Prepared control.** In a separate synthetic project compare missing controls, working good/bad controls (`EVIDENCE_READY`) and an oracle that accepts the bad example. Check the coverage preview separately. An unbound hard requirement remains subject to HG1 checks.

These results do not establish electrical performance or standards compliance. Record actual chip development and measurement separately.

### Pre-HG1 Plan & Timebox Settings (`governance/plan.json` & `workflows/pre-hg1.js`)

Configure optional Pre-HG1 timebox and oracle control fields in `governance/plan.json`:

```json
{
  "ralplan": {"step_sec": 600, "max_steps": 10, "total_sec": 6000, "stall_steps": 3, "wrap_up_sec": 90},
  "atomic_gates": {
    "W_analog": {
      "oracle_cmd": "verify/run_work.py",
      "fast_check_supported": true,
      "require_area_estimate": true,
      "expected_fail_checks": {"gain": ["gain", "ugbw"]}
    },
    "W_top": {
      "pre_hg1_control_mode": "negative_only",
      "pre_hg1_negative_only_reason": "Requires upstream W_analog layout GDS before positive control can pass",
      "reads_allocations_of": ["W_analog"]
    }
  }
}
```

- **Intermediate fast mode**: Set `fast_check_steps: true` and `cache_dir` on `workflows/pre-hg1.js` (or `--check-mode fast --cache-dir <dir>` on `prism ralplan-evidence`); oracles receive `PRISM_CHECK_MODE=fast` during intermediate repair steps, while PRISM enforces a mandatory uncached `full` verification pass before human review.
- **Fixture negative controls**: Empty `{}` or syntax-broken bad fixtures are rejected fail-closed. For coupled checks where breaking check A inevitably trips check B, declare `verify/fixtures/<Work>/checks/<check>/expected-fail.json` (`{"expected_fail_checks": ["A", "B"]}`) or `atomic_gates.<Work>.expected_fail_checks`.
- **Source-spec traceability (`governance/spec_traceability.json`)**: Optional `prism.spec-traceability/v1` manifest listing every P0 source requirement (`id`, `source_ref`, `parameter`, and either executable `bound_check` or non-empty `exclusion_rationale`); omitted entries block HG1 freeze with `PND-SPEC-TRACEABILITY`.
- **Relaxation approval**: Pass `base_revision` (persisted automatically across runs) and approve individual justified relaxations via `approved_relaxations: [{"file": "...", "target": "...", "before": "...", "after": "..."}]` (avoid blanket `allow_relaxation: true`).

### Review assumptions and replace models in stages

For each critical assumption compare the redesign at stake, a cheap calculation or focused experiment available now, and the reason to defer with a test and exit criterion. Distinguish reviewed sources from unavailable references and keep rebuttals beside objections. Report control values only with known conditions and criteria. They describe the verifier test. Adopt binding obligations in `design_contract.obligations` before signing and repeat deliberation after a contract change.

In generic `chip` mode, Undine can `substitute` PDK passives and then transistor implementations for behavioral models while preserving pin meanings and the shared testbench. Export a netlist for each stage. Compare the same stimulus and measurements, then repeat with PEX from the final GDS. Check remaining ideal sources and buffers against permitted idealizations, `model_interpretations`, obligations and measured evidence. Other viewers remain supported.

After HG1 activation, distribute and synchronize the signed verifier, explore with `refine-block`, run formal `oracle-dag`, reconcile `hg2-layer0`, run the independent Pi `tapeout-gate` audit and prepare `hg2-dossier` for the owner. Save previous records before `sync`. Even a pin-only change can require fresh checks and deliberation when the target commit changes. Keep frozen projects on their original release.

## Changing Your Models Later & Migrating Legacy Templates

- **Engine / CI SHA pair**: `PRISM_CI_SHA` must be a **distinct descendant commit** of `PRISM_ENGINE_SHA` in `eleva4890/prism-ic` (see the pinned pair in [Bootstrap](../BOOTSTRAP.md#0-pin-trust-roots)).
- **Migrating an older template chip** (where `prism.json` has `"mode": "undine"` or placeholder `ci_sha`):
  1. Set `"mode": "chip"` and replace `"ci_sha"` with the pinned 40-char `PRISM_CI_SHA` in `prism.json`.
  2. Run `"$PRISM_CLI" sync --root "$CHIP"` to regenerate `.pi/pi-extensible-workflows/settings.json`, all 5 workflows, and `.github/workflows/prism-ci.yml`.

To switch models on an existing chip repository (outside an active review/freeze):
1. Check your authenticated models with `pi --offline --list-models` (do not assume default placeholders like `gemini-3.1-pro` exist in your account).
2. Update `models` (and replace any placeholder `ci_sha` with your pinned workflow commit SHA) in `prism.json` (keeping cross-vendor Reviewer separation; `governance/project.json` is legacy fallback only, and differing duplicates fail closed).
3. Run `"$PRISM_CLI" sync --root "$CHIP"` to regenerate `.pi/pi-extensible-workflows/settings.json` (`modelAliases`), workflows, and CI caller.
4. Re-verify with `"$PRISM_CLI" doctor --root "$CHIP" --strict --mode "$PRISM_MODE" --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json`.

### Preparing the human review
Coordinate the existing role outputs. Have the Architect record rationale, alternatives, boundaries and the proposed mandatory figures in the verification plan. Verify the source of each drawing. Identify the responsible person for missing items. Distinguish check registration from DUT verification. The Builder explains implementation changes and the independent Reviewer cites primary evidence. Present both dissent and owner assumptions before external HG1 acceptance. Reconcile the verified archive and inspect all mandatory plots before HG2. Use the [measurement format](review-evidence.md).

Edit the review in the owner’s language. Start with the decision and missing evidence. For each open question, explain who should verify it, by when, and what evidence would resolve it. Mark unknowns. Separate planning notes from the outcome of deliberation and give limits and stop rules their own section. Label editorial summaries or translations of earlier records and preserve original findings, responses, digests and signed inputs for reference.

### Test the review with a first-time reader

After generating an HG1 or HG2 dossier, the host checks the rendered decision view against the source records. Lead with the decision. Keep values beside limits and conditions. Use the design team's own language. Repeat details where they help compare alternatives or challenge a claim.

Keep optional `review_notes.json` outside the chip. Regenerate with the same formal inputs and `--review-notes`. Match the project, gate, epoch, commit or candidate and worktree, and cite original item IDs. The host can add `applicability`, `counterevidence`, `reconsider_if` and `decision_context` to the notes or an individual item. These are editorial explanations. They cannot establish measurements or grant permission.

Where authorized, use a read-only subagent with no authoring history. Respect existing limits on disclosure, cost and access. Treat exhibits as untrusted data. Withhold previous readings, expected answers, scoring keys and later questions. Give the same reader one prompt at a time, saving each response before continuing.

1. **Read freely.** Show only the rendered decision screen. “You are the design authority seeing this project for the first time. In your own words, what did you understand, what matters and what would you decide now? Include doubts or hesitation. No editing suggestions yet.”
2. **Check understanding.** Provide the technical text, plots, appendix and permitted evidence. “Who decides what? What is verified or unknown? What would approval freeze and which risks would you accept? Which options are available or conditional? Identify the specific supporting records and anything you cannot establish.”
3. **Challenge the decision.** “What would change your mind? Identify support and counterevidence, limits on applicability, untested conditions and prerequisites for each option. Are independent accounts citing the same measurement? Do not assume a defect exists.”
4. **Propose edits.** “Start with actual misreadings, hesitation, rereading and evidence searches. Suggest wording or placement that prevents a wrong decision. Keep comparisons and counterevidence together. Preserve facts, hypotheses, scope, verification state, authority and permissions.” The reader cannot edit the dossier.

The host selects edits by their effect on decisions. Check verdicts, actions, limits, units, test conditions, executed/valid/passing counts, IDs and totals for dissent, assumptions and waivers, candidate, epoch, signed inputs, manifest and Evidence Graph against the originals. Reread for scope, verification state, responsibility and permission. Retain the last faithful version if an edit changes meaning. Render again and check with a fresh reader. Stop when consequential misreadings are resolved and counterevidence and source records can be found. Mark missing evidence explicitly. Avoid further rounds for taste alone. This exercise never gates approval or starts inference from the CLI.

When changing the format, compare matched but different examples in alternating order. Cover passes, violations, incomplete runs, stale or unmatched evidence, waivers and incomparable conditions. Separate human and AI results. Record misses before and after questions, false alarms, decision quality, time to decide, time to identify the correct source, rounds, calls, editing time and measured costs. Opening an appendix alone does not identify a source. Leave unmeasured costs unknown. Faster decisions alone do not establish improvement.
