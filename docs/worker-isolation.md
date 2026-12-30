**English** · [日本語](worker-isolation.ja.md)

# Pi Worker and Gatekeeper Isolation

[Overview](../README.md) · [Undine HG1](undine-hg1.md) · [HG1 Proof](hg1-proof.md) · [Dashboard](dashboard.md)

Administrators prepare the dedicated WSL environment and pinned Worker image before normal launch; operators handle [original artifact handoff](#original-artifact-handoff) and [foreground confirmation](#hg1-foreground-confirmation).

## Trust Boundaries

| Role | Responsibilities & Restrictions |
|---|---|
| Gatekeeper | Dedicated `prism-gate` CLI + [Strict Windows dialog](yubikey-hg1.md) or [trustful terminal](trustful-hg1.md); owns signing keys, registration, and local ledger; never executes AI-edited code |
| Pi Controller | Dedicated `prism-worker` Linux user; manages credentials, model calls, parallel scheduling, budgets, trials, and evidence; no access to ledger or signing |
| Worker | Disposable unprivileged container per role/lane ([docker.ts](../packages/pi-extension/functions/docker.ts): 1 CPU, 256 MiB RAM, 32 pids, 16 MiB tmpfs, no network, no host mounts, no Git/creds/tools) |
| Independent Verification | Core/Runtime validate candidates as untrusted data; real EDA uses pinned recipes and disposable CI VMs |

[worker.mjs](../packages/pi-extension/worker.mjs) speaks JSON lines over stdio only; [worker.ts](../packages/pi-extension/functions/worker.ts) validates job IDs, turns, prompts, and cumulative digests (1 MiB cap; ≤ 3 Builder turns, 1 for others).

## Personal Environment Setup

Use a dedicated WSL 2 distro (`PRISM`) with Windows interop and drive automount disabled. Create unprivileged `prism-worker` (`0700` home, no sudo/docker/HG access), configure [Rootless Docker](https://docs.docker.com/engine/security/rootless/) with cgroup v2 [resource delegation](https://docs.docker.com/engine/security/rootless/tips/), install standalone Node 22.23.3 at `/usr/bin/node` per [build.sh](../tools/worker/build.sh) and [Dockerfile](../tools/worker/Dockerfile), and build/verify the pinned Worker image:

```bash
set -eu
PRISM_WORKER_IMAGE=$(bash tools/worker/build.sh)
export PRISM_WORKER_IMAGE
/usr/bin/node packages/pi-extension/worker-check.mjs
```

`prism launch` verifies Rootless Docker and the exact Worker image on Mock, Undine, and Chip modes with no fallback to host execution.

### Automated Release Provisioning, Boot Remount & Read-Only EDA/PDK

Dedicated WSL distros (`PRISM`) automatically stop shortly after all terminals close, which drops manual bind mounts. Placing the engine as plain `root`-owned Git files also triggers Git `dubious ownership` under `prism-worker`. Run [provision-release.sh](../tools/worker/provision-release.sh) as root to place a `prism-worker`-owned checkout at `/opt/prism-<tag>/src`, bind-mount it read-only at `/opt/prism-<tag>/release`, populate pinned Python/npm caches, and install boot-time remounting (`--install-boot-mount`):

```bash
sudo bash tools/worker/provision-release.sh \
  --tag r6 \
  --engine-sha "$PRISM_ENGINE_SHA" \
  --ci-sha "$PRISM_CI_SHA" \
  --worker-image "$PRISM_WORKER_IMAGE" \
  --install-boot-mount
```

- **Real EDA / PDK for `mode: chip`**: Place pinned ngspice/Magic/KLayout/Yosys/PDK trees under administrator control and expose them read-only via `--eda-ro /opt/eda-src:/opt/eda` and `--pdk-ro /opt/pdk-src:/opt/pdk`.
- **Model check user**: Always run `pi --offline --list-models` and `doctor --strict` as `prism-worker` in the dedicated environment, since Pi credentials are per-user.

## Re-verification in Dedicated WSL

Install [check-wsl.sh](../tools/worker/check-wsl.sh) (`/usr/local/bin/prism-worker-check`), [check-pi.sh](../tools/worker/check-pi.sh) (`/usr/local/bin/prism-pi-check`), and `/opt/prism-acceptance` ([Pi test deps](../CONTRIBUTING.md#pi)). Run offline acceptance ([accept.mjs](../tools/worker/accept.mjs)):

```powershell
wsl.exe -d PRISM -u prism-worker --cd / --exec /usr/local/bin/prism-worker-check --host
```

[YubiKey Acceptance](yubikey-acceptance.md) uses `/opt/prism-acceptance`, and [Strict HG1](yubikey-hg1.md) uses `/opt/prism-gate/engine` under `prism-gate` (see [Personal assumptions](personal.md#scope-and-assumptions)).

## Live Parallel Model Acceptance

[live.mjs](../packages/pi-extension/tests/live.mjs) tests 2-lane parallel Rootless Docker execution with `openai-codex/gpt-6.2-sol:medium` (`workflow_result` tool only). Check readiness without inference, log in if needed, and run only when explicitly authorized:

```powershell
wsl.exe -d PRISM -u prism-worker --cd / --exec /usr/local/bin/prism-pi-check --check
```

```powershell
wsl.exe -d PRISM -u prism-worker --cd /home/prism-worker --exec /opt/prism-acceptance/ci/pi/node_modules/.bin/pi auth login openai-codex --no-browser
```

```powershell
wsl.exe -d PRISM -u prism-worker --cd / --exec /usr/local/bin/prism-pi-check --run
```

## Original Artifact Handoff

With Linux `acl`, `/var/lib/prism-hg1` (`root` 0755), and `cards` (`prism-gate` 0711), Controller prepares an isolated per-session HOME before launching [Pi](../packages/pi-extension/README.md):

```bash
set -eu
umask 077
export PI_CODING_AGENT_DIR="$HOME/.pi/agent" npm_config_cache="$HOME/.npm"
export PRISM_STATE_DIR="${PRISM_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/prism}"
HOME=$(mktemp -d /var/tmp/prism-pi.XXXXXXXX)
export HOME
export PRISM_WORKER_IMAGE="${PRISM_WORKER_IMAGE:?}"
/usr/bin/node "$ENGINE/packages/pi-extension/worker-check.mjs"
```

Share only the selected run/measurement files via [handoff.py](../packages/prism-cli/prism_runtime/handoff.py) (minimal read/traverse ACLs; never shares transcripts, trajectories, or credentials; verified by [uid_handoff.py](../ci/uid_handoff.py)):

```bash
"$(dirname "$PRISM_CLI")/python" -I -B -m prism_runtime.handoff --pi-run "$PI_RUN" --evidence "$MEASUREMENT"
```

```bash
"$(dirname "$PRISM_CLI")/python" -I -B -m prism_runtime.handoff --pi-run "$CHECKPOINT_RUN"
```

## HG1 Foreground Confirmation

Gatekeeper serves one verified unapproved card over a peer-UID-checked UNIX socket (180 s window, [gate_card.py](../packages/prism-cli/prism_runtime/gate_card.py)):

```bash
"$PRISM_CLI" hg1-decision --mode undine --root "$MERGE_ROOT" --repo-id "$REPO_ID" \
  --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" --serve-card --json
```

Controller exports `PRISM_GATE_UID` and `PRISM_HG1_REPO_ID` before running foreground `checkpoint()` in Pi.

## Post-HG1 Freeze Attestation for Isolated `chip` Workers

When `prism-gate` and `prism-worker` run under separate OS accounts, `prism-worker` never receives access to `prism-gate`'s `~/.prism/personal-v1` ledger or private signing keys. Instead, `prism-gate` exports a signed, read-only (`0644`, owned by `prism-gate`) HG1 Freeze Attestation (`prism.hg1-freeze-attestation/v1`) bound to `repository_id`, `merged_sha`, `contract_sha256`, `plan_sha256`, `oracle_tree_sha256`, `hg1_manifest_sha256`, `ralplan_sha256`, `work_scopes`, and TTL:

```bash
# As prism-gate (during --activate or afterwards):
"$PRISM_CLI" hg1-decision --mode chip --root "$GATE_CHIP" --repo-id "$REPO_ID" \
  --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA" \
  --export-freeze-attestation /var/lib/prism-hg1/attestations/chip-hg1.json --json

# As prism-worker (Pi / prismRefineBlock / oracle-work / oracle-dag):
export PRISM_FREEZE_ATTESTATION=/var/lib/prism-hg1/attestations/chip-hg1.json
"$PRISM_CLI" oracle-work --root "$WORKER_CHIP" --frozen "$FROZEN_SHA" --work W_core --repo-id "$REPO_ID" --json
```

`prism-worker`-owned files, group/world-writable files, tampered digests, expired attestations, and Gate-revoked attestations are rejected fail-closed (verified with real OS UIDs in [ci/uid_handoff.py](../ci/uid_handoff.py)).

## Local Docker Integration Tests

```bash
set -eu
PRISM_TEST_DOCKER_IMAGE=$(bash tools/worker/build.sh --local-test)
export PRISM_TEST_DOCKER_IMAGE
(cd packages/pi-extension && npm test && PI_OFFLINE=1 node tests/host.mjs)
```

## Check trial ledger writers before HG1

In `single_uid` mode, run `doctor --strict` as the designated attempt ledger writer. Keep other UIDs outside its write boundary.

For `hg2-layer0 --trial-ledger /secure/trials.jsonl`, prior trials in the same Epoch also require the adjacent `/secure/trials.jsonl.budget.json`. It tracks attempts. CPU time is advisory. Have the writer verify the records with the original authentication and rollback protection intact. Never copy keys, move a bare ledger between UIDs or create an empty replacement.

The distribution administrator checks the signer, destination and public key. The designated ledger writer verifies the authenticated trial history and its sidecar. Run `hg1-precheck` under the relevant UIDs. A reader must never fabricate a missing record.

Use the same UID throughout for a single writer. For a shared ledger, complete these steps before freezing the candidate.

1. Enroll Gate and Worker in a dedicated prism-accounting group. Provision the external ledger directory and its sibling named after that directory with .prism-checkpoints appended. Both use root:prism-accounting and mode 02770. Keep personal homes private.
2. Each UID creates a dedicated Ed25519 key at ~/.prism/epoch-accounting (private key owned by that user, 0600). List SHA-256 digests of the first two public key fields joined by one space without a newline in distribution.accounting_signers. Keep the release signing key separate.
3. Set a common PRISM_EPOCH_LEDGER. For PRISM_AMENDMENTS_FOLDER, retain the private key on Gate and give Worker only the public key and signed ledger for reading. Optionally provide GITHUB_REPOSITORY_ID for an identity check.
4. Run prism doctor --strict --mode chip and prism hg1-precheck --json on the same commit as each UID. Each check covers only its caller. An unconfigured starter may continue preparation. Signing requires the distribution configuration.
5. Protect /var/lib/prism/epoch-usage and its parents with root ownership and no group or other write access. After freeze and before initial distribution, an administrator creates a new empty file named REPOSITORY_ID-FULL_FROZEN_SHA.jsonl under this directory, sets root:prism-accounting and 0660, then applies chattr +a. Never reset existing files. Shared operation requires append-only rollback protection for trial counts.

Local checks do not verify remote protection. For private repositories use a separate fine-grained PAT for Worker scoped to that repository with Contents: read only. Keep Gate write credentials private. Only gh authentication exit 4 permits one anonymous read of the fixed GitHub API for public branches. Protection and signatures remain mandatory.
