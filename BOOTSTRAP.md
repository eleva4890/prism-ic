# PRISM v0.3.1 — Bootstrap Runbook (**English** · [日本語](BOOTSTRAP.ja.md))

This runbook covers initial setup for `mock` and the fixed `undine` reference flow. For a new generic `chip` project, start with [agent onboarding](docs/agent-onboarding.md) and the [chip template README](https://github.com/eleva4890/prism-chip-template-public/blob/main/README.md). Use the text at your externally received `RUNBOOK_SHA` from a trusted PRISM checkout. Stop if you cannot obtain a commit verified per [Release](CONTRIBUTING.md#release).
**For new empty directories only.** For existing chips, check [operating prerequisites](docs/undine-hg1.md#prerequisites-and-trust-boundaries). Never perform mock Freeze, HG1 approval, design edits, inference, remote setup, push, PR, or merge here.

Verify the target path and pinned runbook in Bash outside the chip (agents must stop at the same boundary):
```bash
set -euo pipefail
[[ ${RUNBOOK_SHA:?} =~ ^[0-9a-f]{40}$ && ${CHIP:?} = /* ]]
git --no-replace-objects show "$RUNBOOK_SHA:BOOTSTRAP.md"
```

## 0 Pin Trust Roots
- Out-of-band inputs: reviewed `RUNBOOK_SHA` (40 lowercase hex chars) and target absolute path `CHIP`.
- Branches, tags, and in-chip values are forbidden. CLI and Pi share the same engine SHA; CI uses a separate pinned SHA.
- `PRISM_ENGINE_TOKEN` is for GitHub Actions only—never prompt, display, or store it locally.
- Tokenized URLs, `curl | sh`, reading credential files, and exfiltrating transcripts are forbidden.
```bash
export PRISM_ENGINE_SHA=633fff1a62fdd0402979956f2861e975a3880e2c
export PRISM_CI_SHA=e0f389f8a0a5a85b493ca4f7df297fa39d68ef10
```

## 1 Check Environment
1. Check `uname -s` and `--version` for git, uv, python3, node, npm, pi. If any is missing, report only the missing names and stop.
2. Linux / WSL2, Python 3.11+, uv >=0.10.12 <0.11, Node 22.19.0+, Pi 1.10.0 pinned (1.11.0 compatible; verified on Ubuntu 24.04). Also check [pinned Node for Worker builds](docs/worker-isolation.md#personal-environment-setup).
3. `CHIP` must be an empty dedicated directory on a native Linux filesystem (no `/mnt/c`, symlinks, or existing Git repo).
4. Stop if non-empty, `.git` exists, or purpose is unclear. Never clear it by deleting, moving, or resetting.
5. Run all remaining steps in Bash outside the chip. Across shells, re-apply `set -euo pipefail`, pinned SHAs, and paths. Stop on any failure.

## 2 Install Trusted Engine in Isolation
Use existing Git authentication. Shallow clones and edits to existing checkouts or global Pi config are forbidden.
```bash
set -euo pipefail
[[ $RUNBOOK_SHA =~ ^[0-9a-f]{40}$ && $CHIP = /* ]]
TOOLS=$(mktemp -d "$HOME/prism-tools.XXXXXXXX")
ENGINE="$TOOLS/engine"
git clone --no-checkout https://github.com/eleva4890/prism-ic.git "$ENGINE"
GIT_GRAFT_FILE=/dev/null git -C "$ENGINE" --no-replace-objects merge-base --is-ancestor "$PRISM_ENGINE_SHA" "$PRISM_CI_SHA"
GIT_GRAFT_FILE=/dev/null git -C "$ENGINE" --no-replace-objects merge-base --is-ancestor "$PRISM_CI_SHA" "$RUNBOOK_SHA"
git -C "$ENGINE" --no-replace-objects checkout --detach "$PRISM_ENGINE_SHA"
test "$(git -C "$ENGINE" rev-parse HEAD)" = "$PRISM_ENGINE_SHA"
export UV_PROJECT_ENVIRONMENT="$TOOLS/venv" UV_PYTHON_DOWNLOADS=never
cd "$ENGINE/packages/prism-cli"
uv sync --locked --no-editable --python python3
export PRISM_CLI="$TOOLS/venv/bin/prism"
test -x "$PRISM_CLI"
npm ci --prefix "$ENGINE/packages/pi-extension" --omit=dev --ignore-scripts --legacy-peer-deps --no-audit --no-fund
```
The `npm ci` above only warms the cache; doctor/launch never run that `node_modules` and always rebuild offline from the verified lock into a temp dir. Never run npm/uv or create `.env` inside `CHIP`.

## 3 Choose Mode and Models
For generic `chip` projects follow [Agent Onboarding](docs/agent-onboarding.md), which checks `prism.json` and the `prism-chip-gate.yml` pin. Sections 3–6 below cover built-in `mock` and `undine` only. Inspect candidates via `pi --offline --list-models` and propose Architect / Builder / Reviewer (`provider/model:thinking`) plus adapter together.
Prefer an [identifiable cross-vendor Reviewer](packages/prism-cli/README.md#configuration-and-invalidation); stop on unknown relays. Same-vendor is allowed only for the Mock dev default:
Architect / Builder `openai-codex/gpt-6.2-sol:medium`, Reviewer `openai-codex/gpt-6.3-astra:high`.
Undine pinned defaults: Architect `openrouter/google/gemini-4-carbon:high`, Builder `openrouter/google/gemini-4-neon:medium`, Reviewer Astra above. Stop if unauthenticated or missing.
`mock` uses synthetic inputs only. `undine` verifies the environment and schematic export at init, requiring [`PRISM_SPEC` and EDA env vars](packages/prism-cli/adapters/undine/README.md#selecting-a-new-chip).
Export `PRISM_MODE`, `ARCHITECT`, `BUILDER`, and `REVIEWER` only after user confirmation. Stop on mismatch—never substitute.

## 4 Scaffold Empty Chip
```bash
spec=(); if [[ ${PRISM_MODE:?} == undine ]]; then spec=(--spec "${PRISM_SPEC:?}"); fi
"$PRISM_CLI" init --root "$CHIP" --mode "$PRISM_MODE" "${spec[@]}" --ci-sha "$PRISM_CI_SHA" \
  --architect "$ARCHITECT" --builder "$BUILDER" --reviewer "$REVIEWER" --json
"$PRISM_CLI" sync --check --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
```
Verify `governance/passes.json` has empty `records` and `.github/workflows/prism-ci.yml` references external `prism-gate.yml` at `PRISM_CI_SHA`.
Stop on any diff. Never auto-overwrite or hand-write pass records.

## 5 Strict Doctor and Stop Conditions
```bash
"$PRISM_CLI" doctor --root "$CHIP" --strict --mode "$PRISM_MODE" --engine-root "$ENGINE" \
  --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json
```
1. On non-zero exit, missing fields, or timeout, report only failing checks and paths, then stop. Never auto-fix.
2. Confirm `ok: true`, `strict: true`, `can_promote: false`, and `checks.entrypoints == PASS`.
3. Only the Mock default allows `vendors` WARN; all other checks must PASS, including `undine` in Undine mode.
4. Any other warning, unexpected file, existing history/remote, or missing Git author identity is a stop condition.

## 6 Initial Commit Only
Verify only scaffolded files exist, stage them, and re-run strict checks before committing:
```bash
test "$(git -C "$CHIP" branch --show-current)" = bootstrap/prism-v031
history=$(git -C "$CHIP" rev-list --all --max-count=1)
remotes=$(git -C "$CHIP" remote)
test -z "$history$remotes"
git -C "$CHIP" var GIT_AUTHOR_IDENT >/dev/null
git -C "$CHIP" var GIT_COMMITTER_IDENT >/dev/null
git -C "$CHIP" add --all
if [[ $PRISM_MODE == undine ]]; then test "$(git -C "$CHIP" ls-files | wc -l)" -eq 27; else test "$(git -C "$CHIP" ls-files | wc -l)" -eq 24; fi
git -C "$CHIP" diff --cached --check
git -C "$CHIP" diff --exit-code --quiet
"$PRISM_CLI" sync --check --root "$CHIP" --ci-sha "$PRISM_CI_SHA" --json
"$PRISM_CLI" doctor --root "$CHIP" --strict --mode "$PRISM_MODE" --engine-root "$ENGINE" \
  --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --json
git -C "$CHIP" commit -m 'chore: bootstrap prism v0.3.1'
remaining=$(git -C "$CHIP" status --porcelain)
test -z "$remaining"
```
Report `CHIP`, `TOOLS`, initial commit SHA, doctor summary, and unapproved HG1 status, then stop.
For the next phase (separate request), see [Launch Pi](packages/pi-extension/README.md) → [Mock Phase 0 CI](docs/phase0-ci.md) or [Undine HG1](docs/undine-hg1.md).
