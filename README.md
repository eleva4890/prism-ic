<p align="center">
  <strong>PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal</strong><br>
  Freeze design contracts with visible risks, unleash autonomous AI circuit exploration, and verify every promise against primary evidence at tapeout.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-22c55e"></a>
  <a href="https://github.com/eleva4890/prism-ic/releases/tag/v5.3.3"><img alt="PRISM Rev.5.3.3 Alpha" src="https://img.shields.io/badge/release-Rev.5.3.3%20Alpha-b45309"></a>
  <img alt="Generic chip flow: Epoch 1" src="https://img.shields.io/badge/chip-Epoch%201-306895">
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

**Rev.5.3.3 is an alpha release for evaluation.** Use the synthetic examples to explore designs and try the HG1 and HG2 reviews. The full workflow from design kickoff to fabrication submission has yet to be demonstrated on a real chip. [What has been tested](#current-scope)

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

1. **Two human reviews.** HG1 authorizes exploration. HG2 reviews the final candidate. Passing measurements, independent CI agreement, a signed decision and permission to start work are separate facts.
2. **Parallel work based on dependencies.** The DAG separates execution prerequisites (`unlock`) from dependencies that determine result validity (`bind`). Independent Work nodes can run in parallel. Unchanged upstream port digests can spare downstream nodes a repeat check.
3. **One decision per Work node (Atomic Gate).** PRISM checks edit scope, design-under-test (DUT) identity, frozen PVT conditions, physical budgets and any required DRC, LVS or PEX checks. A candidate with incomplete mandatory checks cannot advance.
4. **Traceable evidence (Evidence Graph).** Requirements and decisions link back to measurement records. Unverified AI text cannot establish a pass. PRISM never substitutes Mock results after failure or merges changes automatically.
5. **Prerequisites for work (G1).** G1 checks a minimal executable model (the Walking Skeleton), its connections, the PDK and EDA execution path, verifier controls and physical feasibility. Final product performance still requires measurements on the implementation.
6. **Bounded exploration.** Per-Work iterations (Micro) and transfers of physical budget between blocks (Meso) have attempt and change limits. Physical budgets (`Sum` / `RSS`) reserve 15% by default. CPU time is advisory. Changes of architecture across Epochs (Macro) are covered by reference exercises. Formal freezes for generic `chip` projects cover Epoch 1 only.
7. **Separate privileges.** Builders edit only within their assigned `write_scope`. Architects and Reviewers have read-only access. Reviewers can raise objections but cannot grant approval.

### The 3 Supporting Trust Foundations

- **[Isolated execution](docs/worker-isolation.md).** Disposable rootless Docker Workers run separately from the Gatekeeper. Approved verifiers run read-only. Builders have no access to signing keys or ledgers.
- **[Signatures and ledgers](docs/personal.md).** Decisions bind to the manifest digest and are recorded outside the repository. [Strict](docs/yubikey-hg1.md) uses a YubiKey. [Trustful](docs/trustful-hg1.md) uses a device key. A local personal ledger alone cannot detect a full-disk rollback.
- **Lean 4 proofs.** PRISM proves selected rules for [HG1 authority](docs/hg1-proof.md), [HG2 submission](docs/hg2.md), [DAG execution and invalidation](docs/dag-proof.md) and [physical budget conservation and transfers](docs/budget-proof.md), then checks the corresponding Python behavior against those models. Measurement accuracy and physical model fidelity are outside the proofs.

## Architecture

```mermaid
flowchart TD
    A["Requirements, operating range and verification plan"] --> B["Functional model, environment, verifier controls and feasibility"]
    B --> C["Automated checks and independent review<br/>Record dissent and open questions"]
    C --> H1{"HG1<br/>Start design?"}
    H1 -->|Approved and activated| W["Edit within the assigned scope"]
    W --> V["Measure with approved verifiers"]
    V -->|Revise and retest| W
    V --> F["Check final evidence and obligations, then audit independently"]
    F --> H2{"HG2<br/>Authorize submission?"}
    H2 -->|Approved| S["Recheck signatures and artifacts before submission"]
```

| Package | Responsibility |
|---|---|
| `prism_core` | Evaluates contracts, dependencies, physical budgets and evidence validity. |
| `prism_runtime` | Materializes Git snapshots, runs isolated verifiers, records trials and produces review dossiers. Provides the CLI and dashboard. |
| `adapters` | Provides reference measurements using EDA tools and PDKs, plus Mock inputs for tests. |
| `packages/pi-extension` | Restricts agent permissions and coordinates parallel exploration and independent review. |

## Basic Workflow

1. **Try the [local demo](#quick-start).** See how the verifier detects current and power overruns and remeasures a corrected design.
2. **Start a generic chip.** Follow [Agent Onboarding](docs/agent-onboarding.md) to create a dedicated repository from the [chip template](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.3.3). Prepare the PDK, EDA tools, verifiers and design contract on the chip side. [Bootstrap](BOOTSTRAP.md) is for Mock and fixed reference designs only.
3. **Prepare for HG1.** Check requirements with `prism interview-check` and identify gaps with `prism hg1-precheck`. After `prism ralplan-evidence` and independent deliberation, generate the review with `prism hg1-dossier`.
4. **Explore and prepare for HG2.** After approval and activation, [distribute the signed verifiers](docs/rev51-design-contract.md), explore the design and run the formal DAG checks. At [HG2](docs/hg2.md), the evidence for the final candidate and each obligation informs the independent audit and the human decision.

## Quick Start

Run this command from the repository root on Linux or WSL2 with Git, Python 3.11+ and `uv`. The first run downloads dependencies. You can run it without a chip repository, Pi, EDA tools or model credentials. [Environment prerequisites](BOOTSTRAP.md#1-check-environment)

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

**`fast: Pass` → `over: Fail` → `pass: Pass` is the expected sequence.** A circuit that passes at the nominal corner exceeds its current and power budgets at the FF corner. The demo remeasures the corrected design and discards its temporary Git repository on exit.

The [Walking Skeleton demo](packages/prism-cli/examples/atomic/README.md#walking-skeleton) shows synthetic signals, budgets, outstanding checks and reasons for stopping.

### Start with Your Coding Agent (Claude Code / Codex / Antigravity)

> **External services.** Get permission before sending data externally. PRISM does not enforce spending, token or CPU time limits. Check provider limits and monitor usage.

With the repository open, you can give your coding agent this request.

> *"Help me start a new PRISM chip project using `docs/agent-onboarding.md`. Check my environment and authenticated Pi models (`pi --offline --list-models`), propose a cross-vendor model pairing from my available models, initialize a new chip in a native Linux directory, and launch the local dashboard."*

See [Agent Onboarding](docs/agent-onboarding.md) for supported providers and the handoff to Pi.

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

### Generic chip projects (Epoch 1)

Formal HG1 freeze and Work release in `chip` mode cover **Epoch 1** only. Later Epochs support investigation, planning and reference dossiers. You can start the interview and diagnostics while preparing the contract. New freezes require a [design contract and signed verifier distribution settings](docs/rev51-design-contract.md). Keep frozen projects on their original pinned engine.

| Review | When to proceed | Open issues |
|---|---|---|
| HG1 · Design Contract Freeze | Once mandatory automated checks pass and independent deliberation is complete, the design authority can review the plan even if reviewers dissent. | Approval requires explicit acceptance of serious objections and unresolved assumptions. Only proposals adopted into the contract become verification obligations. |
| HG2 · Tapeout Readiness | Check measurements for each frozen condition and evidence satisfying each obligation’s closure criteria on the final candidate. | Missing mandatory evidence blocks submission. Passing a related check alone cannot close an obligation. |

### Rev.5.3.3 assurance scope

**HG2 remeasurement requires byte-identical final GDS, extracted netlist and ordinary measurement source files.** Even a changed timestamp inside a file breaks the match. Numeric tolerances apply only to measurements specified at freeze. A change in pass/fail outcome still counts as a mismatch within tolerance.

- **Verdicts and margins.** The decision view highlights measured violations and zero-margin passes. A passing value exactly at the limit has zero margin. Paired limits with the same unit, measurement window and calculation are compared on a common scale.
- **Incomplete coverage.** A violation in a partial sweep appears alongside the remaining untested conditions. Stale results and measurements without confirmed verifier qualification are for reference only.
- **Coverage and traceability.** Check execution, measurement validity, mandatory passes and HG1 traceability use separate denominators. They count planned checks by condition, planned measurements by condition, mandatory requirements and the HG1 requirements to trace, respectively. A rate is unavailable when the source records cannot be matched. Evidence Graph claims and contract requirements are counted separately.

Fresh installation and upgrade checks in isolated WSL environments covered synchronization and offline Pi startup with one-time approval. Persistent trust settings stayed unchanged. Framework regression tests and template integrity checks do not establish physical measurements or hardware signing on a derived chip.

[Rev.5.3.3 distribution pins](https://github.com/eleva4890/prism-ic/releases/tag/v5.3.3) · [Chip template](https://github.com/eleva4890/prism-chip-template-public/releases/tag/v5.3.3) · [Resume baselines and migration](docs/rev53-release.md)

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
