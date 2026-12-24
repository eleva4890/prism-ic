**English** · [日本語](personal.ja.md)

# Personal Authority Modes and Invalidation Rules

[Overview](../README.md) · [Undine HG1](undine-hg1.md) · [Stage 0](Stage0.md)

**Current target: Epoch 1 HG1 across chip profiles (`W_dac`, `W_analog`/`W_digital`, or any validated DAG Work set with `governance/plan.json`).** Personal is a local human-approval ledger whose signing mode is pinned per repository at enrollment. `--mode undine` selects the measurement environment independently of approval mode.

| Approval Mode | Enroll / Decide / Revoke | Trust Assumptions |
|---|---|---|
| [Strict](yubikey-hg1.md) | Enroll personal YubiKey (`approval_mode=strict`) | Windows confirmation dialog, enrolled YubiKey, WebAuthn user verification |
| [trustful](trustful-hg1.md) | Explicitly chosen on unregistered target (`approval_mode=trustful`) | Operator's local non-root account, chat/terminal session, and per-repo Ed25519 key (never usable for Strict or HG2) |

Mode changes, overwrites, and automatic fallback on hardware failure are forbidden. Registration fingerprints and signature modes are checked on every call. Legacy `prism.personal-owner/v1` Ed25519 registrations are read-only (`--latest` / `--export-response` only) and never converted to trustful.

## Scope and Assumptions

Both modes trust the human operator, Gatekeeper OS/clock/pinned release, and local ledger at `~/.local/state/prism/personal-v1/<repo ID>/` (owner-only `0700`, outside Git). Enrollment, decisions, and Freeze share the same HOME; private keys and signing agents are never exposed to Pi, CI, or chip repos.

**Full-disk rollback or tail truncation is not detected.** Restoring a pre-revocation ledger and Freeze can re-enable Work; YubiKey cannot attest ledger freshness. Stop whenever ledger integrity cannot be confirmed.

New registrations use `prism.personal-yubikey-owner/v3` (Strict) or `prism.personal-trustful-owner/v2` (trustful).

## Decisions and States

Approve / Reject expires [86,400 s](../packages/prism-cli/prism_core/_hg1_table.py) (inclusive) from [card issuance](../packages/prism-cli/prism_runtime/approval.py) `issued_at`, checked on receipt and immediately before append (waiting up to ~1.1 s on a 1 s clock step-back; no future rounding or extension). Appends hold an exclusive lock, create a new file per record, and fsync file + parent directory.

Revoke requires timestamp ≥ prior approval's `issued_at` and ≤ now, and remains allowed even after Approve/Reject expiry.

| Operation | Preconditions | Outcome / Stop |
|---|---|---|
| Enroll & intake | Register origin + key; verify Pi review originals and measurement on base | `review_imported` (record integrity only) |
| Card preparation | Pinned release, PR, latest CI, independent measurement, and originals match; no VETO/blockers | `ready_for_checkpoint` (permits asking human only) |
| Pi foreground reply | Human answers verified card and run finishes | `awaiting_human_signature` (unsigned draft) |
| Approve / Reject | Reconstruct target & signature; verify TTL, sequence, unused base & nonce; append | `approved_pending_merge` or `rejected` (same base cannot be re-decided) |
| Manual merge & activate | Post-approval merge parents, tree, timestamp, main, latest CI, and ruling match | `frozen` (unlocks target Work only) |
| Revoke | Human signs prior approval + next sequence (before or after merge) | `revoked` (blocks future Freeze and Work; Git history preserved) |

Approve/Reject signs canonical `prism.personal-hg1/v1` JSON binding repo ID, Epoch, PR, base/head/test-merge SHAs, engine/CI, run/attempt, contract, measurement, submission, review record, public-key fingerprint, Work scope, Watchlist, answer, timestamps, confirmation run, sequence, and previous digest (`null` for first). Strict uses `prism.webauthn-hg1/v1`; trustful uses `prism.trustful-hg1/v1` with OpenSSH namespace `prism-trustful-hg1-v1`.

## Checking Boundaries

- See [Undine HG1](undine-hg1.md) for step order and [Checking the Ledger](yubikey-hg1.md#checking-the-ledger) for inspection. Aborting before signing records nothing.
- [DAC Work](undine-work.md) re-verifies post-merge history and active Freeze on every run.
- See [hg1.py](../packages/prism-cli/prism_core/hg1.py) and [HG1 Proof](hg1-proof.md): abstract `pending` corresponds to display `approved_pending_merge`; ledger replay alone never restores Freeze.
