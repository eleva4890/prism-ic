**English** · [日本語](yubikey-probe.ja.md)

# YubiKey Hardware Probe

[Overview](../README.md) · [Personal Authority](personal.md)

**Tests temporary FIDO2 registration and signing with a Yubico hardware key on Windows** against `prism-probe.invalid`. Performs no production registration, HG1 decisions, chip/Git edits, or external uploads.

## Running on a Prepared PC

1. Insert the YubiKey and open `.artifacts\yubikey\PRISM-YubiKey.cmd`. Authentication starts only when you click Start Test.
2. In Windows Security choose Security Key, confirm target `prism-probe.invalid`, and allow authenticator attestation for this local probe.
3. Complete registration and user verification with the same key (enter PIN only into Windows Security; cancel if unknown or asked to reset).
4. Success confirms temporary registration and fresh-challenge signature verification on WSL. Results summarize to `.artifacts/yubikey/last-run.json` (diagnostic only; never share PINs, keys, or attestation data).

## Verification Scope

- Calls Windows [WebAuthn API](https://learn.microsoft.com/en-us/windows/win32/webauthn/-webauthn-portal) via [fido2 2.3.0](https://pypi.org/project/fido2/2.3.0/) and communicates with a one-shot WSL verifier over stdio (no listening ports, USB passthrough, or daemons).
- Requires ES256, cross-platform non-discoverable credentials, direct packed attestation pinned to [Yubico public CA](https://developers.yubico.com/U2F/Attestation_and_Metadata/), distinct nonces (120 s timeout each), UP+UV flags, and non-backup-eligible credentials. Discards credential copy on exit; never falls back on failure.

## Developer Rebuild

Requires Windows Python 3.12 (Tk + cryptography >=40 <54) and dedicated WSL `PRISM` (system Python 3 + cryptography). First-time preparation fetches and SHA-256-verifies the wheel and CA into `.artifacts/yubikey/`:

```powershell
$Python = (Get-Command python.exe).Source
& $Python -I -B tools/yubikey/prepare.py
```

After deploying the repo, CA, and FIDO2 wheel to `/opt/prism-acceptance` in [dedicated WSL](worker-isolation.md#re-verification-in-dedicated-wsl), run:

```powershell
& $Python -I -B tools/yubikey/windows.py --check
& $Python -I -B tools/yubikey/test_probe.py
wsl.exe -d PRISM -u prism-gate --cd /opt/prism-acceptance --exec /usr/bin/python3 -I -B tools/yubikey/test_probe.py
```

[prepare.py](../tools/yubikey/prepare.py), [windows.py](../tools/yubikey/windows.py), [probe.py](../tools/yubikey/probe.py), and [test_probe.py](../tools/yubikey/test_probe.py) never touch hardware during `--check` / unit tests. For HG1 decisions and revocation, see [Strict YubiKey HG1](yubikey-hg1.md).
