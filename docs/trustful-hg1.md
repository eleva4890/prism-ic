**English** · [日本語](trustful-hg1.ja.md)

# Confirming HG1 with trustful Mode

[Authority Modes](personal.md) · [Undine HG1](undine-hg1.md) · [Strict YubiKey](yubikey-hg1.md)

Requires no YubiKey, FIDO2 SDK, or dedicated OS user switch. In `trustful` mode, any non-root local user (including via coding-agent chat such as Claude Code / Codex / Antigravity / Pi) can register, approve, reject, or revoke HG1 using a per-repository passphrase-less Ed25519 key stored under their own `HOME`. **Any process running under the same UID can sign**, so `trustful` is strictly for local/personal HG1 and is **never** accepted for `Strict` registrations or `HG2` tapeout sign-off.

## Preparation and Enrollment

1. Prepare matching `PRISM_CLI`, `pins`, `REPO_ID`, `REPO`, and chip checkout, confirming `"$PRISM_CLI" hg1-trustful --help` and `/usr/bin/ssh-keygen` work.
2. **For unregistered targets only**, run on the original review base (`APPROVER` starts with an alphanumeric identifier). Add `--confirm-register` for non-interactive chat use, or omit it for an interactive TTY prompt:

```bash
trustful=(hg1-trustful "${pins[@]}" --repo-id "$REPO_ID")
"$PRISM_CLI" "${trustful[@]}" --root "$CHIP" --register \
  --repo "$REPO" --approver "$APPROVER" --confirm-register
```

Success returns `registered`, `approval_mode=trustful`, and the key fingerprint. The private key `signer` stays owner-only (`0600`) inside the [registration directory](personal.md#scope-and-assumptions).

## Finalizing Decisions and Revocation

After review intake and independent CI match, inspect the HG1 card (`hg1-decision` → `ready_for_checkpoint`) including `subject_sha256` and `plan_sha256` (`governance/plan.json` Development Plan).

### Chat / Non-Interactive Approval or Rejection

Pass the exact `SUBJECT_SHA256` from the verified HG1 card:

```bash
# Approve directly in chat mode (binds exact subject_sha256 + DevelopmentPlan)
"$PRISM_CLI" "${trustful[@]}" --root "$MERGE_ROOT" \
  --decision Approve --confirm-subject "$SUBJECT_SHA256"

# Reject with mandatory feedback tags
"$PRISM_CLI" "${trustful[@]}" --root "$MERGE_ROOT" \
  --decision Reject --confirm-subject "$SUBJECT_SHA256" \
  --reason "insufficient margin" --constraints "check all corners" --hints "revisit sizing"
```

You can also confirm an existing Pi foreground run with `--checkpoint-run "$CHECKPOINT_RUN"` (interactive TTY, or non-interactive with `--confirm-subject "$SUBJECT_SHA256"`). Manual merge and [activation](undine-hg1.md) are still required after `approved_pending_merge`.

### Revocation

To revoke the latest approval (non-interactive with `--confirm-repo-id "$REPO_ID"`, or interactive TTY without it):

```bash
"$PRISM_CLI" "${trustful[@]}" --root "$CHIP" --revoke --confirm-repo-id "$REPO_ID"
```

[Ledger inspection](yubikey-hg1.md#checking-the-ledger) is shared with Strict mode.

## Generic chip HG1 review

`prism.ralplan/v2` records completed audits. `REVIEW_COMPLETE` allows human review only when `ralplan-check` also passes. REVISE, REJECT and serious Oracle findings remain visible to the owner. Read every round in `HG1_REVIEW.md`, including interrupted reviews and unresolved objections. If both flags are false on any assumption in any round, show all owner decisions and objections together. Require explicit acceptance of both lists with `--accept-review-dissent <review_acceptance_sha256>`. This cannot raise a budget. Otherwise, for chat approval with a nonzero `review_dissent_count`, obtain explicit human acceptance of the entire list and supply `--accept-review-dissent <review_dissent_sha256>` with the confirmed subject. Never infer acceptance. A human decision cannot waive a failed check or a required HG2 test. Re-run deliberation to migrate a v1 record.
