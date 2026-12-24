**English** · [日本語](yubikey-acceptance.ja.md)

# HG1 Isolated Hardware Acceptance with YubiKey

[Overview](../README.md) · [YubiKey Probe](yubikey-probe.md) · [Strict YubiKey HG1](yubikey-hg1.md)

**Guides a human operator through 6 sequential Windows dialogs using one YubiKey** against disposable Git and ledger state (no real chip, production registration, or existing Personal ledger is touched).

## Procedure

Insert the YubiKey and double-click `.artifacts\yubikey\PRISM-HG1-Acceptance.cmd`, confirming title `HG1 実機受入テスト` / `WSL PRISM` and RP `prism-hg1.invalid`:

| Stage | Operator Action | Pass Condition |
|---|---|---|
| 1 Register | Start registration; choose external Security Key in Windows Security; complete register + UV | Yubico attestation and same-credential UV succeed |
| 2 Cancel | Click start cancel test, then click **Cancel** in Windows Security (do not touch the key) | Explicit Windows cancel recorded; ledger empty; no Freeze/Work |
| 3 Approve | Click approve & sign; verify with YubiKey | Approve is record #1; pre-merge activation fails |
| 4 Manual Merge | Click merge into temp Git (no key touch) | Post-merge Freeze succeeds and `W_dac` unlocks (no real job launched) |
| 5 Revoke | Click sign revocation; verify with same key | Revoke is record #2; existing Freeze no longer permits Work |
| 6 Reject | Enter sample 3 fields (1–320 chars, no brackets/secrets) and sign rejection | Reject is record #3; all 3 fields round-trip; Work remains revoked |

Enter PIN only into Windows Security; cancel if unsure or asked to reset.

## Pass and Abort Criteria

- Passing requires the final pass banner plus `.artifacts/yubikey/hg1-acceptance-prism.json` showing `status=verified`, `hardware_tested=true`, and `stages=[Register, Cancel, Approve, Merge, Revoke, Reject]`.
- Timeouts (120 s per auth, 5 min per dialog), accidental signing in Stage 2, or bridge disconnects never count as pass. [`source_sha256`](../tools/yubikey/acceptance.py) verifies Windows and WSL run identical sources before and after.

## Scope

[acceptance_windows.py](../tools/yubikey/acceptance_windows.py) and [acceptance.py](../tools/yubikey/acceptance.py) exercise the real HG1 registration, WebAuthn verification, decision, replay, and Work-unlock code paths using test repo ID 123, stubbed Pi/GitHub/EDA inputs, and a negative check rejecting legacy Ed25519 signatures. Production registration, live Pi/Actions/Undine, and Lean proofs are verified separately.

## Developer Setup and Automated Tests

Uses the same Windows Python as [YubiKey Probe](yubikey-probe.md#developer-rebuild) and [dedicated WSL](worker-isolation.md#re-verification-in-dedicated-wsl). Prepare wheels and CA via:

```powershell
$Python = (Get-Command python.exe).Source
& $Python -I -B tools/yubikey/prepare.py --hg1
```

After deploying the repo, CA, FIDO2 wheel, and Linux PyYAML wheel to `/opt/prism-acceptance`, run non-hardware checks ([test_acceptance.py](../tools/yubikey/test_acceptance.py)):

```powershell
& .\.artifacts\yubikey\PRISM-HG1-Acceptance.cmd --check
& $Python -I -B tools/yubikey/test_acceptance.py -v WindowsTests
wsl.exe -d PRISM -u prism-gate --cd /opt/prism-acceptance --exec /usr/bin/python3 -I -B tools/yubikey/test_acceptance.py -v BackendTests
```
