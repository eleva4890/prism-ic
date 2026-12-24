**English** · [日本語](yubikey-hg1.ja.md)

# Strict YubiKey Signing and Shared Ledger Verification

[Overview](../README.md) · [Where YubiKey Is Required](roadmap.md#where-yubikey-is-required) · [YubiKey Probe](yubikey-probe.md) · [Personal Authority](personal.md)

Reference for human Strict enrollment, signing, and revocation. [trustful](trustful-hg1.md) shares only the ledger inspection section below. Follow [Undine HG1](undine-hg1.md) for step order and [Personal](personal.md#decisions-and-states) for authority semantics. Confirmation dialogs never merge or freeze Git.

**For testing only, use [Isolated Git YubiKey Acceptance](yubikey-acceptance.md).** The registration command below writes a persistent Gatekeeper ledger entry.

## Verification Environment

- Windows uses the [probe setup](yubikey-probe.md#developer-rebuild); each launch verifies the pinned wheel and extracts it to a temp dir. Enter PIN only into Windows Security.
- WSL runs under `PRISM` (`prism-gate` only): pinned engine at `/opt/prism-gate/engine`, matching venv at `/opt/prism-gate/venv/bin/python` (PRISM, pinned PyYAML, cryptography >=40 <54), chip checkout under `/home/prism-gate/prism-chips/<project>`, and [original artifact handoff](worker-isolation.md#original-artifact-handoff).
- Engine and CI SHAs match [Bootstrap](../BOOTSTRAP.md); [bridge.py](../tools/yubikey/bridge.py) verifies Runtime, Pi, and all 5 helper scripts. Never derive paths or SHAs from chip data or AI output.

Install the verified FIDO2 wheel into Gatekeeper's venv from `/opt/prism-gate/engine`:

```bash
(
  set -eu
  WSL_PYTHON=/opt/prism-gate/venv/bin/python
  wheel=$("$WSL_PYTHON" -I -B - <<'PY'
from hashlib import sha256
from runpy import run_path
sdk = run_path("tools/yubikey/prepare.py")
path = sdk["HOME"] / "wheels" / sdk["WHEEL"]
if sha256(path.read_bytes()).hexdigest() != sdk["WHEEL_HASH"]:
    raise SystemExit("unexpected FIDO2 wheel")
print(path)
PY
  )
  uv pip install --offline --no-index --no-deps --reinstall --python "$WSL_PYTHON" "$wheel"
)
```

## Checking Dialog and Bridge Connectivity

From the repository root in PowerShell (expects `ready`, `hardware_tested: false`; performs no key or chip operations):

```powershell
$Python = (Get-Command python.exe).Source
$WslPython = '/opt/prism-gate/venv/bin/python'
$Engine = '/opt/prism-gate/engine'
& $Python -I -B tools/yubikey/confirm.py --check
```

## Human Operations After Pinning

Set `$Chip`, `$Repo`, `$RepoId`, `$Approver`, `$EngineSha`, and `$CiSha` from external trust roots, then define `$common`:

```powershell
$common = @('--python', $WslPython, '--root', $Chip, '--repo-id', $RepoId,
            '--engine-root', $Engine, '--engine-sha', $EngineSha, '--ci-sha', $CiSha)
```

Register once on an unregistered target (`RP = prism-hg1.invalid`; verifies Yubico attestation and user verification):

```powershell
& $Python -I -B tools/yubikey/confirm.py @common --register --repo $Repo --approver $Approver
```

After intake and foreground Pi reply, point `$Chip` at the verified test merge and pass the [shared confirmation run](worker-isolation.md#original-artifact-handoff) plus [Undine paths](../packages/prism-cli/adapters/undine/README.md):

```powershell
& $Python -I -B tools/yubikey/confirm.py @common --checkpoint-run $CheckpointRun --undine-root $UndineRoot --pdk-root $PdkRoot
```

## Decisions and Revocation

See [Personal states](personal.md#decisions-and-states). To revoke a recorded approval (works even if PR or CI changed; no briefs or re-measurement needed):

```powershell
& $Python -I -B tools/yubikey/confirm.py @common --revoke
```

## Checking the Ledger

In `prism-gate` Bash with [common pinned vars](undine-hg1.md#prerequisites-and-trust-boundaries) (`COPY` must be a new private file outside chip, Git, and ledger):

```bash
decision=(hg1-decision --mode undine --root "$CHIP" --repo-id "$REPO_ID" --json
          --engine-root "$ENGINE" --engine-sha "$PRISM_ENGINE_SHA" --ci-sha "$PRISM_CI_SHA")
"$PRISM_CLI" "${decision[@]}" --latest
"$PRISM_CLI" "${decision[@]}" --export-response "$COPY"
```

- `--latest` verifies the local signature chain, sequence numbers, prior digest links, and foreground replies (`empty_history` or `history_verified`). Check CI/Work status separately via `--status`.
- `--export-response` exports the latest verified signed response for audit (contains private rejection/credential details; grants no authority).
- After any interrupted operation, always check `--latest` before retrying. Remember [local ledger limitations](personal.md#scope-and-assumptions).

## Verification Boundaries

[confirmation.py](../packages/prism-cli/prism_runtime/confirmation.py) re-verifies targets before display and after signing (aborting on concurrent changes). Each challenge binds a fresh 32-byte nonce, owner, full answer, target, sequence, previous ruling, and Pi journal/summary/display digests, checked by [webauthn.py](../packages/prism-cli/prism_runtime/webauthn.py) with no fallback on failure.

Automated non-hardware tests ([test_hg1.py](../tools/yubikey/test_hg1.py), [test_interop.py](../tools/yubikey/test_interop.py)):

```powershell
& $Python -I -B tools/yubikey/test_hg1.py -v
wsl.exe -d PRISM -u prism-gate --cd /opt/prism-gate/engine --exec $WslPython -I -B tools/yubikey/test_hg1.py -v
& $Python -I -B tools/yubikey/test_interop.py $WslPython
```
