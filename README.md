<p align="center">
  <strong>PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal</strong><br>
  Freeze design contracts with visible risks, unleash autonomous AI circuit exploration, and verify every promise against primary evidence at tapeout.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-22c55e"></a>
  <a href="https://github.com/eleva4890/prism-ic/releases/tag/v5.4.1"><img alt="PRISM Rev.5.4.1 Alpha" src="https://img.shields.io/badge/release-Rev.5.4.1%20Alpha-b45309"></a>
  <img alt="Generic chip flow: Epoch 1–2" src="https://img.shields.io/badge/chip-Epoch%201%E2%80%932-306895">
  <img alt="Isolation: Rootless Docker" src="https://img.shields.io/badge/isolation-rootless%20docker-0ea5e9">
  <img alt="Formal Proofs: Lean 4" src="https://img.shields.io/badge/formal%20proofs-Lean%204%20(HG1%20%C2%B7%20HG2%20%C2%B7%20Budget%20%C2%B7%20DAG)-2dd4bf">
  <img alt="Strict signing: YubiKey WebAuthn" src="https://img.shields.io/badge/Strict-YubiKey%20WebAuthn-f59e0b">
  <img alt="PDK recipes: SKY130A · IHP SG13G2 · GF180MCU" src="https://img.shields.io/badge/PDK%20recipes-SKY130A%20%C2%B7%20SG13G2%20%C2%B7%20GF180MCU-38bdf8">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3b82f6">
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.ja.md">日本語</a> ·
  <a href="#seven-pillars-and-trust-foundations">7 Pillars & Foundations</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#design-review-samples">Review samples</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#current-scope">Current Scope</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

**Rev.5.4.1 is an alpha release for evaluation.** Use the synthetic examples to explore designs and try the HG1 and HG2 reviews. The full workflow from design kickoff to fabrication submission has yet to be demonstrated on a real chip. [What has been tested](#current-scope)

[![PRISM dashboard showing W_frontend passing, the physical budget check on hold and submission blocked](docs/images/dashboard-en.png)](docs/images/dashboard-en.png)

**Dashboard · Mock demo.** The front-end block passed its checks. The physical budget check is still on hold, and submission remains blocked. [Watch the workflow](docs/images/prism-dag-hero.gif) · [Run the dashboard](docs/dashboard.md)

## Overview

Bringing AI agents into mixed-signal IC design exposes teams to two opposite failure modes. Traditional semiconductor Stage-Gate flows place human review meetings after every sub-phase, throttling AI iteration speed down to human calendar time. Simply removing gates, however, invites reward hacking: AI agents evaluate their own circuits at benign nominal corners, weaken testbenches, trigger late-stage layout parasitic (PEX) or cross-block budget blowups, and mask unverified performance behind confident prose.

**PRISM** resolves this tension as a **design-contract and verification governance framework** built on a clear engineering principle: **never let AI grade its own silicon, never stall mid-flow exploration on human wait states, and never confuse accepting early uncertainty with waiving final verification.**

1. **HG1 (Design Contract Freeze) — Make Risks Visible Instead of Pretending They Are Zero**
   Before layout and parasitic extraction exist, mixed-signal uncertainty cannot be eliminated—demanding unanimity or zero open issues before kickoff only produces circular debate or false confidence. **HG1** surfaces **unverified physical assumptions, serious cross-vendor objections, verifier defect-detection controls, and who will verify what with which evidence in later stages (verification obligations)**, letting the design authority explicitly accept known risks and freeze a binding **Design Contract**.
2. **Design Exploration — AI Iterates at Full Speed Under Frozen Physics**
   Routine exploration between HG1 and HG2 requires no intermediate human approval. Isolated AI Builders modify circuits strictly within their authorized `write_scope`, read-only independent verifiers take measurements, and PRISM mechanically checks every result against the frozen specifications, integer physical budgets (`Sum` / `RSS`), and evidence rules. Unverified AI prose is structurally barred from certifying a pass.
3. **HG2 (Tapeout Readiness Review) — Verify Every Promise Against Primary Candidate Evidence**
   Cross-checks the final implementation's measurements, physical sign-off checks, margins relative to specification limits (explicitly highlighting zero-margin passes at the limit), schematic/final-GDS identity, and every verification obligation carried over from HG1. The design authority evaluates residual risks and decides whether to authorize tapeout.

> **Accepting uncertainty at HG1 does not waive mandatory verification of the final product. Deferring a check to a later stage never removes the responsibility to verify it.**

### Roles and responsibilities

| Actor | Role and Authority Boundary |
|---|---|
| **Human Design Authority** | Defines requirements and acceptable risks, and makes the sovereign decisions to freeze the design contract at **HG1** and authorize submission at **HG2** (out-of-repo ledger + hardware or device-key signature). |
| **Verifiers, PRISM and Independent CI** | Frozen verifiers measure; PRISM mechanically checks requirements, physical budgets, evidence, obligation closure, and authority; independent CI verifies changes in a separate environment. |
| **AI Agents (Architect / Builder / Cross-Vendor Reviewer)** | The Architect plans, the Builder explores circuits inside `write_scope`, and a Reviewer from a different model vendor challenges the evidence and records objections. **Agents never hold pass/fail grading, verifier-editing, or self-approval authority.** |

> [!IMPORTANT]
> **Fail-closed & submission boundary**: Measurement pass, independent CI agreement, signed human approval, and work release are distinct facts—never auto-merged or substituted with Mocks on failure. Technical readiness (`can_tapeout` / `all_can_tapeout`) alone never authorizes submission, and Trustful pre-ship verification is a rehearsal with `can_ship = false`.

## Seven Pillars and Trust Foundations

### The 7 Architectural Pillars

1. **Two Hard Gates Only (`HG1` & `HG2`) — Eliminating Stage-Gate Stagnation**:
   Routine human wait states are reduced to two sovereign checkpoints: **HG1 (Design Contract Freeze)** before committing heavy exploration resources, and **HG2 (Tapeout Readiness Review)** on the final candidate—eliminating mid-flow approval bottlenecks. Mid-flow verifier fixes (Oracle Amendments) and risk waivers follow their own dedicated signed procedures.
2. **Parallel Execution via Acyclic Merkle DAG & Dependency-Frontier Scheduling**:
   Chip development is statically compiled into an acyclic graph separating execution prerequisites (`unlock`) from data-validity dependencies (`bind`), proving pairwise `write_scope` disjointness and multi-hop transitive overlays. Independent `Work` blocks run dynamically on a **Dependency-Frontier scheduler** (no global wave barriers), cascading `0ms` Merkle **early cutoff** when bound port digests remain unchanged and selectively quarantining only transitive dependents on failure.
3. **Self-Contained Atomic Gates**:
   To preserve quality without intermediate human stage-gates, each `Work` node is governed by a self-contained **Atomic Gate**. Promotion requires passing all frozen contracts, frozen PVT conditions, required physical checks (DRC/LVS/PEX), `write_scope` boundaries, allocated physical budgets, and mechanical DUT hash equivalence (`dut_sha256`) across testbenches as a single indivisible unit.
4. **Deterministic CI/CD, Guard Hooks, Structured Output & Evidence Graph**:
   Subjective AI judgment is excluded from pass/fail decisions. Runtime Pi Guard Hooks strip arbitrary shell and filesystem tools from subagents; terminating results are quarantined through **canonical integer JSON Schemas** with bounded schema-only repair (`prism schema`, forbidding `VETO`/`BLOCK` downgrades); frozen `verify/` testbenches execute read-only (`0o400`/`0o500`) in isolated sandboxes and CI; and the 2-tier **Evidence Graph $G$** (`P = T(G, Q, H)`) structurally forbids `origin: ai_unverified` prose from emitting `verifies` edges or hiding risks.
5. **Walking Skeleton (`G1`), Physical Reserves & Exploration Limits**:
   Every `Work` unlock path is dominated by `G1_walking_skeleton`—verifying a minimal executable functional model and its connections, the PDK/EDA toolchain path, positive/negative verifier defect controls, and physical feasibility before block exploration begins. Exact integer physical budgets (`Sum` / `RSS`) protect a 15% reserve by default (alternatives require a frozen rationale in `reserve_policy`), while authenticated out-of-repo ledgers enforce per-Work attempt limits and exit criteria (CPU time is recorded as advisory reference).
6. **Explicit 3-Tier Loops on the DAG (Bayesian Uncertainty Reduction & Regret Minimization)**:
   Three nested loops refine designs without introducing cycles into the outer DAG: **Micro Loop** (intra-Work sizing & schematic↔PEX iteration logged to an external hash-chained Trial Ledger), **Meso Loop** (bounded Level-1 inter-Work physical budget slack transfer accounting for downstream `Stale` rework cost), and **Macro Loop** (cross-Epoch topology pivot, EDV guard distillation, and killer-corner prior calibration). Loop continuation and escalation are governed by conjugate Bayesian uncertainty reduction and **Expected Regret Minimization** ($\Delta \mathfrak{R} = \text{EVI} - c$). *(In the current alpha, formal generic `chip` freezes cover Epoch 1 and a signed Epoch 1 → 2 transition; Epoch 3 and beyond remain held.)*
7. **Strict Subagent Privilege Separation**:
   Zero-trust boundaries separate every role: **Architect** (read-only strategy, `SearchCharter`, and donor proposals — no code edits or self-approval), **Builder** (unprivileged disposable worker strictly confined to its assigned `workspace/cells/<WorkID>/` `write_scope`), **Reviewer** (read-only **mandatory cross-vendor** auditor with `BLOCK` / `ESCALATE` and dissent authority only — never Approve authority), and **Verifier / CI** (deterministic non-LLM measurement and checking).

### The 3 Supporting Trust Foundations

The seven pillars rest on three tamper-resistant security and verification foundations so neither an AI agent, a prompt injection, nor a policy bug can silently subvert governance:

- **Rootless Isolated Execution Environment ([Worker Isolation](docs/worker-isolation.md))**:
  Untrusted AI reasoning runs inside disposable **Rootless Docker** worker containers (`prism-worker`) with strict resource/network isolation and cross-UID kernel peer-credential handoff separating the privileged Gatekeeper/Controller from workers. Approved `governance/` and `verify/` oracle trees are materialized read-only (`0o400`/`0o500`) inside ephemeral `/tmp` sandboxes so Builders cannot access signing keys, external ledgers, or modify testbenches.
- **Cryptographic Signing & Out-of-Repo Ledgers ([Personal Ledger](docs/personal.md) · [Strict: YubiKey WebAuthn](docs/yubikey-hg1.md) · [Trustful: Device Key](docs/trustful-hg1.md))**:
  Sovereign human rulings at `HG1` and `HG2` are bound to canonical manifest SHA-256 digests and recorded in an external ledger—using FIDO2/WebAuthn ES256 physical touch on a **YubiKey** in `Strict` mode (or an out-of-repo Gatekeeper device key in `Trustful` mode). Approval state never lives in repository files or chat transcripts where an agent could spoof it *(note: a local personal ledger alone cannot detect full-disk rollback)*.
- **Machine-Checked Formal Proofs (Lean 4)**:
  Four core governance kernels are formally proved in Lean 4 and cross-checked against `prism_core` on every CI run *(raw measurement accuracy and physical model fidelity lie outside formal proofs and are checked via verifier qualification controls and primary EDA evidence)*:
  - **[HG1 Proof](docs/hg1-proof.md)** (`formal/hg1`): Enrollment, mode immutability, revocation, and work-release authority.
  - **[HG2 Proof](docs/hg2.md)** (`formal/hg2`): 3-layer release gating, non-waivable Layer-0 blockers, and zero authority inheritance across `NextEpoch` / `EarlyPivot`.
  - **[DAG Proof](docs/dag-proof.md)** (`formal/dag`): `G1` Walking Skeleton dominance, `unlock` vs `bind` safety, and Merkle `Stale` invalidation / early cutoff.
  - **[Budget Proof](docs/budget-proof.md)** (`formal/budget`): Exact integer `Sum` / `RSS` conservation, block-to-chip composition, and bounded Level-1 slack transfers.

## Architecture

```mermaid
flowchart LR
    subgraph PRE["Pre-HG1: Disambiguation & Independent Deliberation"]
        IV["prism-interview (Ambiguity <= 15%)"]
        RP["prism-ralplan (G1 + Verifier Controls + Reserve + Dissent Record)"]
        IV --> RP
    end

    RP --> HG1["HG1: Design Contract & Graph Freeze (Risk Acceptance + Out-of-Repo Signature)"]

    subgraph EXEC["Post-HG1: Rootless Isolated Frontier Exploration"]
        direction TB
        FR["Dependency-Frontier Scheduler (0ms Early Cutoff)"]
        AG["Atomic Gates (Frozen verify/ + DUT Hash + Write-Scope Lock)"]
        LP["3 Loops: Micro / Meso / Macro (Bayesian Regret Minimization)"]
        FR --> AG --> LP
    end

    HG1 --> EXEC
    EXEC --> HG2["HG2: 3-Layer Tapeout Review (Evidence & Obligations -> Cross-Vendor Audit -> Sign-Off)"]

    subgraph TRUST["3 Supporting Trust Foundations"]
        T1["Rootless Docker & Read-Only Sandboxes"]
        T2["YubiKey WebAuthn & Out-of-Repo Ledger"]
        T3["Lean 4 Formal Proofs (HG1 / HG2 / DAG / Budget)"]
    end

    TRUST -.-> PRE
    TRUST -.-> EXEC
    TRUST -.-> HG2
```

| Package | Architectural Boundary |
|---|---|
| `prism_core` | Pure policy, Physical-Merkle Graph Compiler, Dependency-Frontier state machine, physical budget conservation, Evidence Graph, Bayesian regret stopping, canonical integer JSON Schemas, and gate decision kernels (zero I/O, zero floats, formally cross-checked against Lean 4). |
| `prism_runtime` | Isolated read-only oracle execution, Git snapshots, external hash-chained Trial Ledger, CLI, cognitive PDR/TRR review dossiers, and read-only loopback dashboard. |
| `adapters` | Real EDA / PDK measurements (`Undine` + SKY130A / IHP SG13G2 / GF180MCU) and deterministic Mock inputs. |
| `packages/pi-extension` | Narrowing-only Guard Hooks, disposable Rootless Worker isolation, dynamic Frontier scheduling, proof-bound structured subagents, and cross-vendor review orchestration. |

## Basic Workflow

1. **Try the zero-dependency [local demo](#quick-start)**: Experience Atomic Gate budget overflow detection across corners and post-fix remeasurement without a chip repository, Pi, EDA tools, or model credentials.
2. **Create a dedicated chip repository**: Follow [Agent Onboarding](docs/agent-onboarding.md) to clone the [chip template](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.4.0), keeping chip-specific PDKs, verifiers (`verify/`), design contracts (`governance/`), and DUTs (`workspace/cells/<WorkID>/`) in the chip repo while PRISM Core stays chip-agnostic ([Bootstrap](BOOTSTRAP.md) is for `Mock` and fixed `undine` reference designs only).
3. **Review and freeze the design contract (HG1)**: Disambiguate requirements with `prism interview-check` and diagnose verifier controls and contract gaps with `prism hg1-precheck`. After `prism ralplan-evidence` and cross-vendor deliberation complete, generate the review dossier with `prism hg1-dossier`. Dissent may remain open for human review; kickoff requires explicit acceptance of serious objections and unresolved assumptions plus an out-of-repo signature.
4. **Explore autonomously and review the final candidate (HG2)**: After activation and [signed verifier distribution](docs/rev51-design-contract.md), Builders edit strictly inside `write_scope` while isolated frozen verifiers enforce Atomic Gates and [physical budgets / Level 1 ECO](packages/prism-cli/examples/atomic/BUDGET.md). At [HG2](docs/hg2.md), primary candidate evidence and obligation closure feed independent audit and sovereign human sign-off.

## Quick Start

Requires Linux or WSL2 with Git, Python 3.11+, and `uv` (see [Environment Prerequisites](BOOTSTRAP.md#1-check-environment)). Run from the repository root—no chip repository, Pi, EDA toolchain, or LLM credentials are needed.

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

**Expected sequence: `fast: Pass` → `over: Fail` → `pass: Pass`.** A circuit that passes at the nominal corner exceeds its current and power budgets at the FF corner; the demo verifies a fix and discards its temporary Git repository on exit.

To inspect the pre-approval decision brief—showing synthetic signals, physical budgets, unverified items, and stop reasons—see the [Walking Skeleton demo](packages/prism-cli/examples/atomic/README.md#walking-skeleton).

### Start with Your Coding Agent (Claude Code / Codex / Antigravity)

> **External services.** Get permission before sending data externally. PRISM does not enforce spending, token or CPU time limits. Check provider limits and monitor usage.

If you opened PRISM through a coding agent, paste a prompt like:

> *"Help me start a new PRISM chip project using `docs/agent-onboarding.md`. Check my environment and authenticated Pi models (`pi --offline --list-models`), propose a cross-vendor model pairing from my available models, initialize a new chip in a native Linux directory, and launch the local dashboard."*

See [Agent Onboarding](docs/agent-onboarding.md) for the full handoff into Pi and supported model providers (`openai` / `openai-codex`, `anthropic`, `google` / `google-vertex` / `google-ai-ultra` / `google-gemini-cli`, and pinned OpenRouter Gemini IDs).

## Design review samples

These screenshots show two independent synthetic LDO examples. The dashboard controls can switch between English and Japanese. Each report keeps the language selected when it was generated. [View the Japanese samples](README.ja.md#審査資料の例)

### HG1 · Should design work begin?

The automated checks passed, but startup at minimum supply voltage remains unverified. An independent reviewer objects to starting work. The design authority can explicitly accept that risk or send the plan back for revision.

[![HG1 awaiting a decision after automated checks passed, with an objection about startup at minimum supply voltage](docs/images/hg1-en.png)](docs/images/hg1-en.png)

### HG2 · What blocks tapeout?

At the SS corner with a 1 mA load, the phase margin is **38.5°**, **11.5° below** the 50° minimum. All nine PVT conditions tested passed, but 36 remain untested. None of the 1,000 planned Monte Carlo runs have started.

[![HG2 decision summary showing the phase margin violation and incomplete PVT and Monte Carlo coverage](docs/images/hg2-en.png)](docs/images/hg2-en.png)

<details>
<summary>Inspect the phase margin plot</summary>

The engineering view expands the vertical axis to show the worst point below the original 40° axis limit. The shaded region marks values below the 50° requirement.

[![Phase margin versus load current with the 38.5° worst point below the 50° limit](docs/images/plot-en.png)](docs/images/plot-en.png)

</details>

## Documentation

> [!NOTE]
> Most guides are available in both languages. The [Stage 0 specification](docs/Stage0.md) and [review evidence reference](docs/review-evidence.md) are in English. See [README.ja.md](README.ja.md) for the Japanese index.

| Goal | Reference |
|---|---|
| Read the Japanese overview | [README.ja.md](README.ja.md) |
| Roadmap & milestone criteria | [Roadmap (M3–M9)](docs/roadmap.md) · [M7 completion criteria](docs/roadmap.md#completion-criteria) · [M9 E2E acceptance](docs/e2e.md) |
| Start a generic chip project (`chip`) | [Agent Onboarding](docs/agent-onboarding.md) · [Design contract and verification obligations](docs/rev51-design-contract.md) · [Toolchain](docs/toolchain.md) |
| Set up Mock or a fixed reference design (`undine`) | [Bootstrap Runbook](BOOTSTRAP.md) for a new, empty directory only. Do not use it to update existing projects. |
| CLI commands, exit codes & config | [CLI Reference](packages/prism-cli/README.md#command-reference) · [Configuration & invalidation](packages/prism-cli/README.md#configuration-and-invalidation) |
| Isolated Pi Worker & review workflow | [Worker Isolation](docs/worker-isolation.md) → [Pi Extension Guide](packages/pi-extension/README.md) |
| Local DAG & budget monitor | [PRISM Dashboard](docs/dashboard.md) |
| Real EDA measurements (Undine) | [Stage 0 Spec](docs/Stage0.md) · [Undine Adapter Guide](packages/prism-cli/adapters/undine/README.md) |
| Fixed reference designs (`undine`), isolated CI runners & DAC Work | [Undine HG1](docs/undine-hg1.md) · [Runner Qualification](docs/runner-qualification.md) → [DAC Work](docs/undine-work.md) |
| Approval modes & formal proofs | [Personal HG1](docs/personal.md) · [Strict (YubiKey)](docs/yubikey-hg1.md) · [trustful](docs/trustful-hg1.md) · [HG1 Lean 4 Proof](docs/hg1-proof.md) · [Budget Lean 4 Proof](docs/budget-proof.md) · [DAG Lean 4 Proof](docs/dag-proof.md) |
| Hardware key testing | [YubiKey Probe](docs/yubikey-probe.md) · [Isolated Device Acceptance](docs/yubikey-acceptance.md) |
| Multi-Work ECO, Epoch & HG2 | [Buffer Bank (M4–M6)](docs/buffer-bank.md) · [HG2 Tapeout Gate (M7)](docs/hg2.md) · [Epoch Transition (M8)](docs/epoch.md) |
| Mock verification & Work PR | [Atomic Gate](packages/prism-cli/examples/atomic/README.md) → [Budget & ECO](packages/prism-cli/examples/atomic/BUDGET.md) · [Phase 0 CI](docs/phase0-ci.md) · [Work PR](docs/work-pr.md) |
| License, security & maintenance | [Apache-2.0 License](LICENSE) · [Security Policy](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Agent Rules](AGENTS.md) · [Contributing & Release](CONTRIBUTING.md) |

## Current Scope

### Generic chip projects (Epoch 1 → 2)

Formal HG1 design-contract freeze and Work release in generic `chip` mode cover **Epoch 1** and a signed **Epoch 1 → 2** transition bound to an Epoch 1 HG2 `NextEpoch` / `EarlyPivot` ballot (`prism epoch-transition`, `epoch_lineage`, and `prism/verification/epoch-2`). Epoch 3 and beyond remain held pending dedicated transition verification. New freezes require a [design contract and signed verifier distribution settings](docs/rev51-design-contract.md). For generic CI runner supply, `prism toolchain ci-check`, `tools/worker/build-eda-runner.sh`, and `ci/chip_runner.py` bind a frozen `governance/toolchain.json` lock to disposable self-hosted JIT runners and `prism-chip-gate.yml` provenance verification (live GitHub Actions execution on derived chips requires provisioning the runner externally). Keep existing frozen projects on their original pinned engine.

| Review Gate | Condition to Enter Review | Handling of Uncertainties & Open Risks |
|---|---|---|
| **HG1** · Design Contract Freeze | Mandatory automated checks pass and independent deliberation finishes—even when reviewer dissent remains open. | Kickoff requires explicit owner acceptance of serious objections and unresolved assumptions. Only proposals adopted into the contract become verification obligations. |
| **HG2** · Tapeout Readiness | Cross-checks measurements across every frozen condition and primary evidence satisfying each obligation's closure criteria on the final candidate. | Missing mandatory evidence blocks submission. Passing a related check alone never closes an individual obligation. |

### Rev.5.4.1 assurance scope

**HG2 remeasurement verifies byte-identical final GDS and ordinary measurement source files, while SPICE PEX netlists re-extracted from an identical GDS with passing independent LVS are reconciled only under strict zero-drift electrical equivalence (`pex_policy`).** Numeric tolerances apply only to quantities frozen in the contract, and any flip in pass/fail outcome remains a mismatch even within tolerance.

- **Verdicts and physical margins**: The decision view prioritizes confirmed violations and zero-margin passes (measurements sitting right on the specification limit). Paired upper/lower limits sharing a unit, window, and calculation are compared on a common scale.
- **Incomplete coverage**: Violations observed in a partial sweep are displayed alongside the remaining untested conditions. Stale results and measurements without confirmed verifier qualification remain reference-only.
- **Four distinct coverage ratios**: Check execution, measurement validity, mandatory requirement pass rate, and HG1 traceability use separate denominators (planned condition checks, planned condition measurements, mandatory contract requirements, and traceable HG1 requirements, respectively). Unmatched source records render a ratio uncomputable (`算出不能` / unavailable), and Evidence Graph claims are counted separately from contract requirements.
- **Audit pipeline and review hardening**: Multi-axis / 2D sweep deduplication avoids duplicate scorecard rows while HG2 Chapter 7 displays assigned `Waiver` IDs. Pre-launch `prism launch --work-review --dry-run` and `handoff --dry-run` verify isolation and intake prerequisites before inference; HG2 audit findings require `basis` (`counterexample` / `insufficient_evidence`) and subset integrity links; bounded structural/reference repair recomputes diagnostics independently at the Gatekeeper; and audit context packing fails closed above 256 KiB with hash-bound excerpts (`governance/`, `:Lstart-Lend`, `#symbol`) and canonical `--review-notes` verification.

Fresh installation and upgrade checks in isolated WSL environments verified synchronization and offline Pi startup with one-time approval (`--approve`) without altering persistent trust settings. Framework regression tests and template integrity checks do not substitute for physical EDA measurements or hardware signing on a derived chip.

[Rev.5.4.1 distribution pins](https://github.com/eleva4890/prism-ic/releases/tag/v5.4.1) · [Chip template](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.4.0) · [Resume baselines and migration](docs/rev53-release.md)

### Checks performed on Rev.5.3.2

**The synthetic DAC4 in generic `chip` mode has reached local diagnostics with a real PDK.** Repeated extraction from the same GDS produced different PEX files. The evidence is insufficient for a tapeout decision.

| Area | Verified | Limits |
|---|---|---|
| Framework and review dossiers | Synthetic cases exercised successful and blocked HG1 and HG2 paths. English and Japanese dossiers identify a passing value exactly at the limit as having zero margin. | Synthetic results cannot establish a physical chip’s performance or readiness for fabrication. |
| Fresh install and upgrade | In isolated WSL environments, sync preserved the contents of `governance/`, `verify/` and `workspace/`. The rootless Docker Worker passed its checks and Pi started offline with one-time approval. | Persistent trust settings were unchanged. Only `project_trust` failed in standalone `doctor --strict`. |
| GitHub Actions | Framework regression tests and template distribution checks ran successfully. | The derived DAC4 project stopped before measurement because the default runner lacked the required EDA tools and PDK. |
| Synthetic DAC4 verifier | All six pre-HG1 controls passed locally with SKY130A. | These controls exercise the verifier. The final candidate requires its own measurement evidence. |
| Synthetic DAC4 re-extraction | GDS and LVS results matched for an isolated candidate. Repeated extraction produced different resistor networks and waveforms. | Replaying a fixed extracted model cannot establish byte-for-byte reproducibility of fresh extractions. |

The Rev.5.3.2 DAC4 diagnostics did not include live-model deliberation, fresh HG1 approval, formal DAG execution, independent HG2 audit, Gatekeeper remeasurement or hardware-backed Strict signing. Results from fixed reference designs (`undine`) and test keys below confer no approval on this project.

### Reference designs and component checks

Fixed reference designs (`undine`) and Mock exercises do not establish production readiness or authorize a generic Epoch 2 freeze. [M7 hardware acceptance](docs/roadmap.md#completion-criteria) still requires the owner’s participation.

<details>
<summary>See reference designs, end-to-end checks and remaining limits</summary>

- **Reference DAC.** Independent measurements agreed on six checks, with 17 left unverified. The independent reviewer issued a veto. `W_dac` failed and submission was blocked. A separate rehearsal with test keys exercised the approval and pre-ship checks without manufacturing authority.
- **[Reference buffers](docs/buffer-bank.md) and [Epoch transition](docs/epoch.md).** Isolated trials exercised three Work nodes, budget transfers, remeasurement and a transition from Epoch 1 to 2. The results apply to these fixtures only.
- **[M9 end-to-end acceptance](docs/e2e.md)**

  | Layer | Evidence and limits |
  |---|---|
  | A · Logical integration | All 12 stages ran with disposable test keys and deterministic fixtures. |
  | B · Physical measurements | Local SKY130A and Undine runs compared serial and Pi-parallel results at 27 corners for 2 µm and 4 µm devices. Physical controls and 4 µm full-tile DRC, antenna checks, independent LVS and two-point RC transients also ran locally. External remeasurement remains reference-only (`can_promote=false`, `can_tapeout=false`). |
  | C · Operations and hardware | Separate tests exercised WSL rootless Docker isolation, cross-UID handoff and live cross-vendor models. The owner-operated Strict HG2 YubiKey test is still pending. |

The [Japanese component matrix](README.ja.md#現行版の到達点) also covers the temperature sensor, DAC extraction diagnostics and Mock limitations.

</details>

For a specific chip, check its commit, original measurement records, latest CI results and the owner’s ledger.
