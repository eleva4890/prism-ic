---
name: prism-ci-preflight
description: >-
  Run PRISM's GitHub Actions parity preflight before pushing, opening a PR,
  pinning release SHAs (`PRISM_ENGINE_SHA`, `PRISM_CI_SHA`, `RUNBOOK_SHA`),
  or tagging a release. Also use whenever modifying `ci/`, `tools/`,
  `.github/workflows/`, shell/subprocess tests, or cross-UID handoff/ledger
  files (`approval.py`, `handoff.py`, `intake.py`, `epoch_transition.py`), or
  when investigating GitHub Actions failures.
---

# PRISM CI Preflight (`prism-ci-preflight`)

This skill prevents recurring GitHub Actions failures that slip past normal
single-user, authenticated WSL test runs. Always read
[ci-failure-postmortems.md](./references/ci-failure-postmortems.md) if a check
flags a hazard or when debugging a new CI failure.

## 1. Choose the Right Preflight Mode

Run [ci_preflight.py](./scripts/ci_preflight.py) from the repository root:

```bash
# Routine branch commits (static + hazard scan + unauth 2-vCPU core suite + stress replay)
python3 .agents/skills/prism-ci-preflight/scripts/ci_preflight.py --fast

# Before `git push` / `gh pr create` (adds Lean 4, offline Pi extension, and conditional legacy suites)
python3 .agents/skills/prism-ci-preflight/scripts/ci_preflight.py --full

# Before release pinning or tagging (forces legacy-reference, YubiKey check if staged, and 3-commit pin chain + strict doctor)
python3 .agents/skills/prism-ci-preflight/scripts/ci_preflight.py --release
```

Useful flags:
- `--base <ref>` (default: `main`): Git ref used for `detect-legacy` and modified test stress replay.
- `--stress-runs <N>` (default: `12`): Parallel replay count under `taskset -c 0,1` for changed `packages/prism-cli/tests/test_*.py` files.

Clearly separate **PASS**, **FAIL**, and **SKIPPED** entries in your report. Never
claim a skipped check (such as unstaged `.artifacts/yubikey` or root-only
`ci/uid_handoff.py` multi-UID execution) passed.

## 2. Mandatory Implementation Invariants

Apply these rules proactively when editing code or tests:

- **Rule A — Unauthenticated CI, Unconfigured Git Identity & Minimal `PATH`**:
  GitHub Actions runs with `persist-credentials: false`, no `~/.config/gh`, no
  `GH_TOKEN`, no `~/.gitconfig`, no `GIT_AUTHOR_*`/`GIT_COMMITTER_*` env vars,
  an empty `/etc/passwd` GECOS full name for `runner`, and **without**
  `packages/prism-cli/.venv/bin` on `PATH`. Validate local CLI flags before
  invoking `gh` or network APIs, keep tests independent of developer `HOME` and
  GitHub auth, and make every test helper invoking `git commit`, `git merge`,
  `git cherry-pick`, or `git tag -a` on a disposable repo (especially repos
  created by helpers like `_make_chip_repo` that only pass env identity without
  writing `.git/config`) pass `-c user.name=... -c user.email=...`, set
  repo-local `git config user.name`/`user.email`, or pass explicit
  `GIT_AUTHOR_*`/`GIT_COMMITTER_*` env vars.
- **Rule B — Cross-UID (`umask(0o077)` → `prism-worker`) File Permissions**:
  `os.open(path, flags, 0o644)` under `prism-gate`'s `umask(0o077)` creates a
  **`0o600`** file! Any file or lock read across UIDs (`0o644` / `0o755`) MUST
  explicitly call `os.fchmod(fd, mode)` or `os.chmod(path, mode)` and have a
  `umask(0o077)` unit test asserting `(st_mode & 0o777) == expected_mode`.
  Whenever tightening validation in `hg2_audit.py`, `handoff.py`, or `intake.py`,
  update the fixtures in `ci/uid_handoff.py` in the same commit.
- **Rule C — `set -euo pipefail`, `SIGPIPE` (`rc=141`), and Exact Exit Codes**:
  Under `set -o pipefail`, never pipe `echo`/`printf` into commands (`sha256sum -c -`,
  `grep -q`, `head -n`) or test stubs (`#!/usr/bin/env bash\nexit 0`) that may
  exit before draining stdin. Use heredocs (`<<EOF`) or here-strings (`<<<`),
  make stream-consumer stubs drain stdin when appropriate, and assert **exact**
  expected exit codes (`assertEqual(proc.returncode, 1, proc.stderr)`) instead of
  `assertNotEqual(proc.returncode, 0)`, which masks `141` (`SIGPIPE`), `127`, or
  `139`.
- **Rule D — Two-Stage Release & Tagging Protocol**:
  Tag pushes have `EVENT_BEFORE=0000...`, which **always** forces
  `legacy-reference` to run on GitHub Actions. Never bundle `git tag` /
  `git push origin vX.Y.Z` into the same step as PR creation. Always present two
  distinct stages:
  1. **Stage 1 (PR & CI)**: `git push`, `gh pr create`, and `gh pr checks --watch`.
  2. **Stage 2 (Merge, `main` CI green check, then Tag)**:
     `gh pr merge --merge`, `git checkout main && git pull --ff-only origin main`,
     `git merge-base --is-ancestor <RUNBOOK_SHA> HEAD`, confirm the `main` push
     Actions run succeeded (`gh run list --branch main --limit 1`), and **only
     then** run `git tag -a vX.Y.Z ...` and `git push origin vX.Y.Z`.

## 3. What `ci_preflight.py` Checks Automatically

1. **Static, Lock & Recipe Parity**: `tools/check-static.sh` (`ruff`, `mypy`,
   `actionlint`, `shellcheck`, `node --check`), `uv lock --check`,
   `toolchains/recipes` ↔ `packages/prism-cli/prism_runtime/toolchain_recipes`
   byte parity, and `git diff --check` (preserving CRLF tolerance only on
   `ci/pi/*`).
2. **Structural CI Hazard Scanner**:
   - Flags `(echo|printf) ... | ... sha256sum` pipelines in tracked `.sh` files
     and `.github/workflows/*.yml`.
   - AST-scans `packages/prism-cli/prism_runtime/*.py` for `os.open(...)` with
     group/other permission bits (`mode & 0o077 != 0`) lacking `fchmod`/`chmod`
     in the same function.
   - Compiles `ci/uid_handoff.py` (`py_compile`), runs an in-process
     `umask(0o077)` permission probe on `approval._merge_revocation_list` and
     `epoch_transition._write_external_json`, verifies unconfigured `git commit`
     fails with `rc=128` (`hazard:git-identity-hermetic`), and probes
     `bwrap --unshare-all`.
3. **Hermetic Unauthenticated 2-vCPU Core Suite + Stress Replay**:
   - Runs `tools/run_tests_parallel.py --dir tests --workers 4` with empty `HOME`
     (containing only `[user] useConfigOnly = true` in `.gitconfig` and no
     `GIT_AUTHOR_*`/`GIT_COMMITTER_*` env vars), empty `GH_CONFIG_DIR`, stripped
     `GH_TOKEN`/`GITHUB_TOKEN`, minimal CI `PATH`
     (`.toolchain/venv/bin:/usr/bin:/bin`), and `taskset -c 0,1`.
   - Replays any changed `packages/prism-cli/tests/test_*.py` files `--stress-runs`
     times under `taskset -c 0,1` and 4 workers.
4. **Conditional & Full Suites**:
   - Evaluates `.github/workflows/regression.yml`'s `detect-legacy` regex.
   - Runs Lean 4 (`formal/{hg1,hg2,budget,dag}/check.py`), offline Pi extension
     (`bash -n start.sh`, `npm test`, `typecheck`, `host.mjs`), `ci/undine`,
     `tests_legacy`, and YubiKey suites when `.artifacts/yubikey` is staged.
5. **Release 3-Commit Pin Verification (`--release`)**:
   - Verifies `BOOTSTRAP.md` / `BOOTSTRAP.ja.md` pin equality, ancestry
     (`ENGINE → CI → HEAD`), `release.workflow`, `release.verify_local`, offline
     `release.extensions`, and disposable `/tmp` `prism init` + `sync --check` +
     `doctor --strict --mode mock`.

## 4. When to Update This Skill

Whenever a new GitHub Actions failure occurs that `ci_preflight.py` did not catch:
1. Add a short entry to [ci-failure-postmortems.md](./references/ci-failure-postmortems.md).
2. Add a deterministic static check or probe to [ci_preflight.py](./scripts/ci_preflight.py).
3. Re-run `ci_preflight.py --full` (or `--release`) to confirm the new guard passes.
