# PRISM GitHub Actions Failure Postmortems

Reference catalog of real CI incidents that motivated `prism-ci-preflight`.

| # | Release / Run | Symptom on GitHub Actions | Root Cause | Permanent Guard |
|---|---|---|---|---|
| 1 | `v5.4.0` (`release/rev54`) | `test_p1_24`: `gh api ... meta` exited with status `4` | `ci/chip_runner.py:main()` called `operator_api()` before validating local CLI flags. Developer WSL had authenticated `gh`, while CI used `persist-credentials: false` with no `gh` auth. | Validate local CLI args before calling `gh`/network; run core suite with empty `HOME`, empty `GH_CONFIG_DIR`, and stripped `GH_TOKEN`/`GITHUB_TOKEN`. |
| 2 | `v5.4.0` (`main @ 4af8796`) | `ci/uid_handoff.py:423`: `PermissionError` on `..prism-freeze-revocations.json.lock` (+ fixture schema drift) | `os.open(..., 0o644)` under `prism-gate`'s `umask(0o077)` created `0o600` lock files, blocking `prism-worker` `O_RDONLY` + `LOCK_SH`. Single-UID tests never hit it. Tightening `hg2_audit.py` also broke dummy `b'{}'` fixtures in `ci/uid_handoff.py`. | Explicit `os.fchmod(fd, mode)` / `os.chmod(path, mode)` + AST check in `ci_preflight.py` + in-process `umask(0o077)` probe + `ci/uid_handoff.py` `py_compile`. |
| 3 | `v5.4.1` (tag run `53078150293`) | `test_p1_22` (`probe='empty'`): `capture` file missing before `docker run -i` | `tools/worker/build-eda-runner.sh` used `echo ... \| sha256sum -c -` under `set -euo pipefail`. Under 2-vCPU / 4-worker load, non-draining fake `sha256sum` exited before `echo` wrote, triggering `SIGPIPE` (`rc=141`). `assertNotEqual(rc, 0)` masked `141`. | Replace `echo`/`printf \| sha256sum -c -` with heredocs (`<<EOF`), scan tracked `.sh`/`.yml` in `ci_preflight.py`, assert exact exit codes (`rc == 1`), and stress-replay modified tests under `taskset -c 0,1`. |
| 4 | `v5.4.0` / `v5.4.1` tagging | Tag pushed onto unmerged `main` or triggered `legacy-reference` unexpectedly | Tag pushes have `EVENT_BEFORE=0000...`, forcing `detect-legacy` to output `run_legacy=true`. Pushing tags before PR merge + `main` CI green caused rework and broken tags. | Two-stage release commands: Stage 1 (PR + `gh pr checks --watch`); Stage 2 (`gh pr merge --merge`, `merge-base --is-ancestor`, `main` CI green check, then `git tag -a` + `git push`). `--release` always runs `tests_legacy`. |

## Environment Differences: Developer WSL vs GitHub Actions

1. **Auth**: Developer WSL has logged-in `gh`, git author/committer config, and `~/.pi` state; CI has `persist-credentials: false`, no `gh` login, and no user `HOME` credentials.
2. **PATH**: Developer `env.sh` may expose `packages/prism-cli/.venv/bin`; CI runs Python via `.venv/bin/python` with only system/toolchain bins on `PATH`.
3. **CPU Contention**: Developer WSL often has 8–16+ logical CPUs; standard `ubuntu-24.04` runners have 2 vCPUs while `run_tests_parallel.py` runs `--workers 4`, amplifying pipe/timing races.
4. **Multi-UID**: CI runs `sudo ... ci/uid_handoff.py` as separate `prism-worker` and `prism-gate` users (`umask(0o077)`).
5. **Tag Events**: `git push origin vX.Y.Z` runs `regression.yml` with `EVENT_BEFORE=0000000000000000000000000000000000000000`, so `legacy-reference` always runs on tags.
