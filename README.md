<p align="center">
  <strong>PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal</strong><br>
  Deterministic governance, independent CI verification, and human-gated sign-off for AI-assisted mixed-signal IC design.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-22c55e"></a>
  <img alt="Status: Release candidate (Non-Production)" src="https://img.shields.io/badge/status-release%20candidate%20%C2%B7%20non--production-e6c88f">
  <img alt="Isolation: Rootless Docker" src="https://img.shields.io/badge/isolation-rootless%20docker-0ea5e9">
  <img alt="Formal Proofs: Lean 4" src="https://img.shields.io/badge/formal%20proofs-Lean%204%20(HG1%20%C2%B7%20HG2%20%C2%B7%20Budget%20%C2%B7%20DAG)-2dd4bf">
  <img alt="Signing: YubiKey WebAuthn" src="https://img.shields.io/badge/signing-YubiKey%20WebAuthn-f59e0b">
  <img alt="PDKs: SKY130A · IHP SG13G2 · GF180MCU" src="https://img.shields.io/badge/PDK-SKY130A%20%C2%B7%20SG13G2%20%C2%B7%20GF180MCU-38bdf8">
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

[![PRISM dashboard showing W_frontend passing, the physical budget check on hold and submission blocked](docs/images/dashboard-en.png)](docs/images/dashboard-en.png)

**Dashboard · Mock demo.** The front-end block passed its checks. The physical budget check is still on hold, and submission remains blocked. [Watch the workflow](docs/images/prism-dag-hero.gif) · [Run the dashboard](docs/dashboard.md)

## Overview

**PRISM** helps engineers review mixed-signal IC designs explored by AI. Verifiers measure the design and PRISM checks the results against the frozen criteria. The design authority decides whether to proceed after reviewing the evidence and remaining uncertainties.

At **HG1**, reviewers identify unmeasured properties, record dissent and assign responsibility for later checks before freezing the design contract. At **HG2**, each obligation is checked against evidence from the final candidate. Accepting a risk at HG1 does not waive a required check.

- **Four strict package boundaries**:
  - `prism_core`: Pure policy, Physical-Merkle Graph Compiler, Dependency-Frontier state machine, budget conservation, Evidence Graph, Bayesian regret stopping, canonical integer JSON Schemas, and gate decision kernels (zero I/O, zero floats, formally cross-checked against Lean 4).
  - `prism_runtime`: Isolated read-only oracle execution, Git snapshots, external hash-chained Trial Ledger, CLI, cognitive PDR/TRR review sheets, and read-only loopback dashboard.
  - `adapters`: Real EDA / PDK measurements (`Undine` + SKY130A / IHP SG13G2 / GF180MCU) and deterministic mock fixtures.
  - `packages/pi-extension`: Narrowing-only guard hooks, disposable rootless worker isolation, dynamic frontier scheduling, proof-bound structured subagents, and cross-vendor review orchestration.

> [!IMPORTANT]
> This release candidate **does not authorize tapeout or manufacturing submission**. The node flag `can_tapeout` and Layer 0 aggregate `all_can_tapeout` report technical readiness. Trustful pre-ship verification is a rehearsal with `can_ship=false`. Local personal ledgers cannot detect full-disk rollback.

## Seven Pillars and Trust Foundations

### The 7 Architectural Pillars

1. **Two Hard Gates Only (`HG1` & `HG2`) — Eliminating Stage-Gate Stagnation**:
   The two routine approvals are **HG1** (design contract freeze) and **HG2** (tapeout readiness). Changes to requirements and exceptions follow their own approval procedures.
2. **Parallel Execution via Acyclic Merkle DAG & Dependency-Frontier Scheduling**:
   Chip development is statically compiled into an acyclic graph separating execution prerequisites (`unlock`) from data-validity dependencies (`bind`), proving pairwise `write_scope` disjointness and multi-hop transitive overlays. Independent `Work` blocks run dynamically on a **Dependency-Frontier scheduler** (no global wave barriers), cascading `0ms` Merkle **early cutoff** when bound port digests remain unchanged and selectively quarantining only transitive dependents on failure.
3. **Self-Contained Atomic Gates**:
   To preserve quality without intermediate human stage-gates, each `Work` node is governed by a self-contained **Atomic Gate**. Promotion requires passing all frozen contracts, the frozen PVT conditions, required physical checks (DRC/LVS/PEX), `write_scope` boundaries, budget caps, and mechanical DUT hash equivalence (`dut_sha256`) as a single indivisible unit.
4. **Deterministic CI/CD, Guard Hooks, Structured Output & Evidence Graph**:
   Subjective AI judgment is excluded from pass/fail decisions. Runtime Pi Guard Hooks strip arbitrary shell and filesystem tools from subagents; terminating results are quarantined through **canonical integer JSON Schemas** with bounded schema-only repair (`prism schema`); frozen `verify/` testbenches execute read-only (`0o400`/`0o500`) in isolated sandboxes and CI; and the 2-tier **Evidence Graph $G$** (`P = T(G, Q, H)`) structurally forbids `origin: ai_unverified` prose from emitting `verifies` edges or hiding risks.
5. **Walking Skeleton (`G1`) and exploration limits**
   Before any `Work` starts, G1 checks the minimal functional model and its connections, the PDK/EDA execution path, verifiers and physical feasibility. Physical budgets (`Sum` / `RSS`) reserve 15% by default. Document any alternative in `reserve_policy`. Per-Work attempt limits and exit criteria govern exploration. CPU time is recorded for reference.
6. **Explicit 3-Tier Loops on the DAG (Bayesian Uncertainty Reduction & Regret Minimization)**:
   Three nested loops improve quality iteratively without introducing cycles into the outer DAG: **Micro Loop** (intra-Work sizing & layout↔PEX convergence recorded in an external hash-chained Trial Ledger), **Meso Loop** (bounded Level-1 inter-Work budget slack transfer accounting for downstream `Stale` rework cost), and **Macro Loop** (cross-Epoch architecture pivot, EDV guard distillation, and killer-corner prior calibration). Loop termination and escalation are governed by conjugate Bayesian uncertainty reduction and **Expected Regret Minimization** ($\Delta \mathfrak{R} = \text{EVI} - c$).
7. **Strict Subagent Privilege Separation**:
   Zero-trust boundaries separate every role: **Architect** (read-only strategy, `SearchCharter`, and donor proposals — no code edits or self-approval), **Builder** (unprivileged disposable worker strictly confined to its assigned `workspace/cells/<WorkID>/` `write_scope`), **Reviewer** (read-only **cross-vendor** auditor with `BLOCK` / `ESCALATE` authority only — never Approve authority), and **Verifier / CI** (deterministic non-LLM execution).

### The 3 Supporting Trust Foundations

The seven pillars rest on three concrete, tamper-resistant security and verification foundations so neither an AI agent, a prompt injection, nor a policy bug can silently subvert governance:

- **Rootless Isolated Execution Environment ([Worker Isolation](docs/worker-isolation.md))**:
  Untrusted AI reasoning runs inside disposable **Rootless Docker** worker containers (`prism-worker`) with strict resource/network isolation and cross-UID kernel peer-credential handoff separating the privileged Gatekeeper/Controller from workers. Frozen `governance/` and `verify/` oracle trees are materialized read-only (`0o400`/`0o500`) inside ephemeral `/tmp` sandboxes, ensuring builders cannot access host credentials, external ledgers, or modify testbenches.
- **Hardware Cryptographic Signing ([YubiKey WebAuthn](docs/yubikey-hg1.md) & Out-of-Repo Ledger)**:
  Sovereign human rulings at `HG1` and `HG2` are bound to exact canonical manifest SHA-256 digests and signed in an external ledger — using FIDO2/WebAuthn ES256 physical touch on a **YubiKey** in `Strict` mode (or an out-of-repo Gatekeeper device key in [`trustful`](docs/trustful-hg1.md) mode). Approval state never lives in repository files or chat transcripts where an agent could edit or spoof it.
- **Machine-Checked Formal Proofs ([Lean 4](docs/hg1-proof.md))**:
  Four core governance kernels are formally proved in Lean 4 and cross-checked against `prism_core` on every CI run:
  - **[HG1 Proof](docs/hg1-proof.md)** (`formal/hg1`): Enrollment, mode immutability, revocation, and work-release authority.
  - **[HG2 Proof](docs/hg2.md)** (`formal/hg2`): 3-layer release gating, non-waivable Layer-0 blockers, and zero authority inheritance across `NextEpoch` / `EarlyPivot`.
  - **[DAG Proof](docs/dag-proof.md)** (`formal/dag`): `G1` Walking Skeleton dominance, `unlock` vs `bind` safety, and Merkle `Stale` invalidation / early cutoff.
  - **[Budget Proof](docs/budget-proof.md)** (`formal/budget`): Exact integer `Sum` / `RSS` conservation, block-to-chip composition, and bounded Level-1 slack transfers.

## Architecture

```mermaid
flowchart LR
    subgraph PRE["Pre-HG1: Disambiguation & Independent Review"]
        IV["prism-interview (Ambiguity <= 15%)"]
        RP["prism-ralplan (physical reserve + G1 + Graph Compiler)"]
        IV --> RP
    end

    RP --> HG1["HG1: Spec & Execution Graph Freeze (YubiKey / External Ledger)"]

    subgraph EXEC["Post-HG1: Rootless Isolated Frontier Execution"]
        direction TB
        FR["Dependency-Frontier Scheduler (0ms Early Cutoff)"]
        AG["Atomic Gates (Frozen verify/ + DUT Hash + Write-Scope Lock)"]
        LP["3 Loops: Micro / Meso / Macro (Bayesian Regret Minimization)"]
        FR --> AG --> LP
    end

    HG1 --> EXEC
    EXEC --> HG2["HG2: 3-Layer Sign-Off (CI -> Cross-Vendor Veto -> YubiKey)"]

    subgraph TRUST["3 Supporting Trust Foundations"]
        T1["Rootless Docker & Read-Only Sandboxes"]
        T2["YubiKey WebAuthn & Out-of-Repo Ledger"]
        T3["Lean 4 Formal Proofs (HG1 / HG2 / DAG / Budget)"]
    end

    TRUST -.-> PRE
    TRUST -.-> EXEC
    TRUST -.-> HG2
```

## Basic Workflow

1. **Try the zero-dependency local demo**: Run the command in [Quick Start](#quick-start) below to experience Atomic Gate budget overflow detection and re-measurement without a chip repo, Pi, EDA tools, or model credentials.
2. **Create a chip repository from `prism-chip-template-public`**: Keep chip-specific PDKs, testbenches (`verify/`), contracts (`governance/`), and DUTs (`workspace/cells/<WorkID>/`) in your own chip repo — PRISM Core stays chip-agnostic (see [Agent Onboarding](docs/agent-onboarding.md) and [Bootstrap](BOOTSTRAP.md)).
3. **Review the design contract (HG1).** Check requirements with `prism interview-check` and identify gaps with `prism hg1-precheck`. After `prism ralplan-evidence` and independent deliberation, generate the review with `prism hg1-dossier`. Dissent can remain open for human review. Starting work requires explicit acceptance of applicable risks and approval under [Trustful](docs/trustful-hg1.md) or [Strict](docs/yubikey-hg1.md).
4. **Explore and review the final candidate (HG2).** The Builder edits only within `write_scope`. PRISM runs approved verifiers in isolation, checks [physical budgets and Level 1 ECO](packages/prism-cli/examples/atomic/BUDGET.md), and brings the evidence to [HG2](docs/hg2.md) for automated checks, independent review and human sign-off.

## Quick Start

Requires Linux / WSL2 with Git, Python 3.11+, and `uv` (see [Environment Prerequisites](BOOTSTRAP.md#1-check-environment)). No chip repository, Pi, EDA toolchain, or LLM credentials are needed.

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

Expected sequence: `fast: Pass` → `over: Fail` → `pass: Pass`. The demo catches current/power overruns missed at nominal corners across full conditions, verifies a fix, and discards its temporary Git repository on exit.

To inspect the pre-approval decision brief, see the [Walking Skeleton demo](packages/prism-cli/examples/atomic/README.md#walking-skeleton).

### Start with Your Coding Agent (Claude Code / Codex / Antigravity)

> **External services.** Get permission before sending data externally. PRISM does not enforce spending, token or CPU time limits. Check provider limits and monitor usage.

If you opened PRISM through a coding agent, paste a prompt like:

> *"Help me start a new PRISM chip project using `docs/agent-onboarding.md`. Check my environment and authenticated Pi models (`pi --offline --list-models`), propose a cross-vendor model pairing from my available models, initialize a new chip in a native Linux directory, and launch the local dashboard."*

See [Agent Onboarding](docs/agent-onboarding.md) for the full 4-step handoff from your host agent into Pi, including supported model providers (`openai` / `openai-codex`, `anthropic`, `google` / `google-vertex` / `google-ai-ultra` / `google-gemini-cli`, and pinned OpenRouter Gemini IDs).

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
Most guides are available in both languages. The [Stage 0 specification](docs/Stage0.md) and [review evidence reference](docs/review-evidence.md) are in English. See [README.ja.md](README.ja.md) for the Japanese index.

| Goal | Reference |
|---|---|
| Read the Japanese overview | [README.ja.md](README.ja.md) |
| Roadmap & milestone criteria | [Roadmap (M3–M9)](docs/roadmap.md) · [M7 completion criteria](docs/roadmap.md#completion-criteria) · [M9 E2E acceptance](docs/e2e.md) |
| Start with Claude Code / Codex / Antigravity | [Agent Onboarding](docs/agent-onboarding.md) (environment check, favorite cross-vendor models, Pi handoff) |
| Bootstrap a new chip (pinned release) | [Bootstrap Runbook](BOOTSTRAP.md) (empty directory only; never run on existing chips) |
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

HG2 reports physical margins, check execution, valid measurements, mandatory requirements passed and HG1 traceability separately. A pass at the limit has no margin. Missing HG1 evidence makes traceability unavailable.

### Rev.5.3.3 assurance scope

**HG2 remeasurement requires byte-identical final GDS, extracted netlist and ordinary source files.** Even a timestamp change in these files breaks the match. Numeric tolerances apply only to the measurements specified at freeze. See [design contract and source identity](docs/rev51-design-contract.md).

The decision view prioritizes measured violations and zero margins. A violation observed in a partial sweep leaves the other conditions open. Stale or unqualified results are for reference only.

#### Checks performed on Rev.5.3.2

**The synthetic DAC4 in generic `chip` mode has reached local diagnostics with a real PDK.** Repeated extraction from the same GDS produced different PEX files. The evidence is insufficient for a tapeout decision.

| Area | Verified | Limits |
|---|---|---|
| Framework and review dossiers | Synthetic cases exercised successful and blocked HG1 and HG2 paths. English and Japanese dossiers identify a passing value exactly at the limit as having zero margin. | Synthetic results cannot establish a physical chip’s performance or readiness for fabrication. |
| Fresh install and upgrade | In isolated WSL environments, sync preserved the contents of `governance/`, `verify/` and `workspace/`. The rootless Docker Worker passed its checks and Pi started offline with one-time approval. | Persistent trust settings were unchanged. Only `project_trust` failed in standalone `doctor --strict`. |
| GitHub Actions | Framework regression tests and template distribution checks ran successfully. | The derived DAC4 project stopped before measurement because the default runner lacked the required EDA tools and PDK. |
| Synthetic DAC4 verifier | All six pre-HG1 controls passed locally with SKY130A. | These controls exercise the verifier. The final candidate requires its own measurement evidence. |
| Synthetic DAC4 re-extraction | GDS and LVS results matched for an isolated candidate. Repeated extraction produced different resistor networks and waveforms. | Replaying a fixed extracted model cannot establish byte-for-byte reproducibility of fresh extractions. |

This DAC4 has yet to undergo live-model deliberation, fresh HG1 approval, formal DAG execution, independent HG2 audit, Gatekeeper remeasurement or hardware-backed Strict signing. Results from fixed reference designs (`undine`) and test keys below confer no approval on this project. See [scope and migration](docs/rev53-release.md).

### HG1 and HG2 scope

**HG1 lets the design authority decide which risks to accept before exploration.** Mechanical prerequisites must pass and independent review must finish. Reviewers may dissent. Approval requires explicit acceptance of serious objections and unresolved assumptions. Freeze the scope, owner, evidence and closure criteria for later checks. HG2 checks each adopted obligation against the final candidate. Audit suggestions alone create no obligation.

New generic-chip freezes require a [design contract and signed verifier distribution](docs/rev51-design-contract.md). This candidate targets Epoch 1 only. Keep existing freezes on their pinned engine. Diagnosis and interview can start before the contract is complete.

Generic chip HG1 freeze and formal Work release cover Epoch 1. Later Epochs support investigation, planning and reference dossiers only. Mock and Undine reference transitions are unchanged.

PRISM distinguishes **verified framework capabilities** from **production tapeout authority**:

- **Formal Verification (Lean 4 v4.14.0)**: 4 proof packages (`hg1`, `hg2`, `budget`, `dag`) built and cross-checked against `prism_core` on every CI run.
- **M9 End-to-End Acceptance**:
  - **Layer A (Logical Integration)**: All 12 stages (`M9-01`–`M9-12`) automated and passing with disposable test keys and deterministic fixtures.
  - **Layer B (Local Physical Measurements)**: Real SKY130A / Undine 2 µm & 4 µm 27-corner serial/Pi-parallel parity, physical negative controls, and 4 µm full-tile DRC / antenna / independent LVS / 2-point RC transient measurements verified locally; external GitHub Actions re-measurement stays reference-only (`can_promote=false`, `can_tapeout=false`).
  - **Layer C (Operational & Hardware Key Acceptance)**: Dedicated WSL rootless-Docker isolation, cross-UID kernel peer-credential handoff, and cross-vendor real model checks verified; human-operated Strict HG2 YubiKey ceremony remains a manual acceptance step.

For the detailed component-by-component status matrix, see [現行版の到達点（README.ja.md）](README.ja.md#現行版の到達点).
