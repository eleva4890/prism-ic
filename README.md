<p align="center">
  <strong>PRISM — Proof-backed Reviewable IC Synthesis for Mixed-Signal</strong><br>
  Deterministic governance, independent CI verification, and human-gated sign-off for AI-assisted mixed-signal IC design.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-22c55e"></a>
  <img alt="Status: Alpha (Non-Production)" src="https://img.shields.io/badge/status-alpha%20%C2%B7%20non--production-e6c88f">
  <img alt="Formal Proofs: Lean 4" src="https://img.shields.io/badge/formal%20proofs-Lean%204%20(HG1%20%C2%B7%20HG2%20%C2%B7%20Budget%20%C2%B7%20DAG)-2dd4bf">
  <img alt="PDKs: SKY130A · IHP SG13G2" src="https://img.shields.io/badge/PDK-SKY130A%20%C2%B7%20IHP%20SG13G2-38bdf8">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3b82f6">
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.ja.md">日本語</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#current-scope">Current Scope</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<p align="center">
  <img src="docs/images/prism-dag-hero.gif" alt="PRISM Atomic Gate DAG dashboard transitioning from initial reference through HG1, G1 Freeze, budget overflow detection, re-measurement, and HG2 / EDV branching" width="100%">
</p>

<p align="center">
  <sub>PRISM development monitor rendering the Atomic Gate DAG, budget bars, and read-only governance transitions locally over loopback.</sub>
</p>

## Overview

**PRISM** separates AI-driven circuit exploration from deterministic verification, independent CI re-measurement, and human sign-off for mixed-signal integrated circuits.

- **Separation of exploration and authority**: Agents on Pi (`Architect`, `Builder`, `Reviewer`) propose designs and counterexamples; an external CLI (`prism`) deterministically reproduces pass/fail, budget, and DAG state strictly from Git-pinned inputs.
- **Four strict responsibility boundaries**:
  - `prism_core`: Pure policy, DAG, budget, and gate decision rules (backed by 4 Lean 4 proof packages: `hg1`, `hg2`, `budget`, `dag`).
  - `prism_runtime`: Git snapshots, file integrity, CLI, dashboard, and release SHA pinning.
  - `adapters`: Real EDA / PDK measurements (`Undine` + SKY130A / IHP SG13G2) and deterministic mock fixtures.
  - `packages/pi-extension`: Rootless container isolation, parallel trial scheduling, and cross-vendor review orchestration.
- **Fail-Closed & Human Gates (`HG1` / `HG2`)**: **Measurement Pass, independent CI agreement, human approval (`Strict` YubiKey or `trustful` device key), and Work release are separate facts.** PRISM never auto-merges, never falls back to Mock on failure, and never fabricates receipts or approvals.

> [!IMPORTANT]
> PRISM is research-stage alpha software and **does not authorize tapeout or manufacturing submission** (`can_tapeout` is always `false` in the current release). Local personal ledgers cannot detect full-disk rollback.

## Basic Workflow

1. **Try the zero-dependency local demo**: Run the command in [Quick Start](#quick-start) below to experience Atomic Gate budget overflow detection and re-measurement without a chip repo, Pi, EDA tools, or model credentials.
2. **Create a chip repository from `prism-chip-template`**: Keep chip-specific PDKs, testbenches (`verify/`), contracts (`governance/`), and DUTs (`workspace/cells/<WorkID>/`) in your own chip repo — PRISM Core stays chip-agnostic (see [Agent Onboarding](docs/agent-onboarding.md) and [Bootstrap](BOOTSTRAP.md)).
3. **Phase 0 / HG1 (DevelopmentPlan, Dossier & Freeze)**: Define `governance/plan.json` (DAG, Atomic Gates, Subagent Tasks, `compute_budget`, `abort_policy`), inspect `HG1_DOSSIER.md`, and approve via [trustful](docs/trustful-hg1.md) (chat-delegated device key) or [Strict](docs/yubikey-hg1.md) (YubiKey) to freeze `G1` and unlock target Work nodes.
4. **Micro / Meso Loops & 3-Layer HG2**: Run Work exploration strictly inside `write_scope` against frozen `verify/` oracles (`prism.work-measurement/v1`), audit physical budgets / [Level 1 ECO](packages/prism-cli/examples/atomic/BUDGET.md), and conclude with the 3-layer [HG2](docs/hg2.md) gate (CI → cross-vendor Reviewer Veto → human hardware sign-off).

## Quick Start

Requires Linux / WSL2 with Git, Python 3.11+, and `uv` (see [Environment Prerequisites](BOOTSTRAP.md#1-check-environment)). No chip repository, Pi, EDA toolchain, or LLM credentials are needed.

```bash
(cd packages/prism-cli && uv run --locked python -m examples.atomic.demo)
```

Expected sequence: `fast: Pass` → `over: Fail` → `pass: Pass`. The demo catches current/power overruns missed at nominal corners across full conditions, verifies a fix, and discards its temporary Git repository on exit.

To inspect the pre-approval decision brief, see the [Walking Skeleton demo](packages/prism-cli/examples/atomic/README.md#walking-skeleton).

### Start with Your Coding Agent (Claude Code / Codex / Antigravity)

If you opened PRISM through a coding agent, paste a prompt like:

> *"Help me start a new PRISM chip project using `docs/agent-onboarding.md`. Check my environment and authenticated Pi models (`pi --offline --list-models`), propose a cross-vendor model pairing from my available models, initialize a new chip in a native Linux directory, and launch the local dashboard."*

See [Agent Onboarding](docs/agent-onboarding.md) for the full 4-step handoff from your host agent into Pi, including supported model providers (`openai` / `openai-codex`, `anthropic`, `google` / `google-vertex` / `google-ai-ultra` / `google-gemini-cli`, and pinned OpenRouter Gemini IDs).

## Documentation

> [!NOTE]
> All operational guides and technical references under `docs/` and `packages/` are maintained in both English (`*.md`) and Japanese (`*.ja.md`). See [README.ja.md](README.ja.md) for the Japanese index.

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
| HG1, isolated CI runners & DAC Work | [Undine HG1](docs/undine-hg1.md) · [Runner Qualification](docs/runner-qualification.md) → [DAC Work](docs/undine-work.md) |
| Approval modes & formal proofs | [Personal HG1](docs/personal.md) · [Strict (YubiKey)](docs/yubikey-hg1.md) · [trustful](docs/trustful-hg1.md) · [HG1 Lean 4 Proof](docs/hg1-proof.md) · [Budget Lean 4 Proof](docs/budget-proof.md) · [DAG Lean 4 Proof](docs/dag-proof.md) |
| Hardware key testing | [YubiKey Probe](docs/yubikey-probe.md) · [Isolated Device Acceptance](docs/yubikey-acceptance.md) |
| Multi-Work ECO, Epoch & HG2 | [Buffer Bank (M4–M6)](docs/buffer-bank.md) · [HG2 Tapeout Gate (M7)](docs/hg2.md) · [Epoch Transition (M8)](docs/epoch.md) |
| Mock verification & Work PR | [Atomic Gate](packages/prism-cli/examples/atomic/README.md) → [Budget & ECO](packages/prism-cli/examples/atomic/BUDGET.md) · [Phase 0 CI](docs/phase0-ci.md) · [Work PR](docs/work-pr.md) |
| License, security & maintenance | [Apache-2.0 License](LICENSE) · [Security Policy](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Agent Rules](AGENTS.md) · [Contributing & Release](CONTRIBUTING.md) |

## Current Scope

PRISM distinguishes **verified framework capabilities** from **production tapeout authority**:

- **Formal Verification (Lean 4 v4.14.0)**: 4 proof packages (`hg1`, `hg2`, `budget`, `dag`) built and cross-checked against `prism_core` on every CI run.
- **M9 End-to-End Acceptance**:
  - **Layer A (Logical Integration)**: All 12 stages (`M9-01`–`M9-12`) automated and passing with disposable test keys and deterministic fixtures.
  - **Layer B (Local Physical Measurements)**: Real SKY130A / Undine 2 µm & 4 µm 27-corner serial/Pi-parallel parity, physical negative controls, and 4 µm full-tile DRC / antenna / independent LVS / 2-point RC transient measurements verified locally; external GitHub Actions re-measurement stays reference-only (`can_promote=false`, `can_tapeout=false`).
  - **Layer C (Operational & Hardware Key Acceptance)**: Dedicated WSL rootless-Docker isolation, cross-UID kernel peer-credential handoff, and cross-vendor real model checks verified; human-operated Strict HG2 YubiKey ceremony remains a manual acceptance step.

For the detailed component-by-component status matrix, see [現行版の到達点（README.ja.md）](README.ja.md#現行版の到達点).
