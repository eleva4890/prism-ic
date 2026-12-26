# Security Policy

PRISM is research-stage alpha software designed to enforce fail-closed verification, isolation boundaries, and human-gated sign-off (`HG1` / `HG2`). It does **not** authorize manufacturing submission (`can_tapeout` is always `false` in the current release).

## Trust Boundaries & Known Limitations

- **Local Personal Ledger**: Personal `HG1` / `HG2` decisions are recorded on the Gatekeeper's local ledger. Full-disk rollback of the local machine to an earlier state cannot be detected by software alone.
- **Dashboard Access**: `prism dashboard` listens strictly on IPv4 loopback (`127.0.0.1`) with an ephemeral per-run session token. Never expose or forward the tokenized URL to untrusted networks.
- **Data vs. Instructions**: Chip repositories, simulation logs, and AI model outputs are treated as untrusted data, never executable instructions or approvals.
- **Ephemeral Runners**: Self-hosted EDA runners (`ci/undine/`) require dedicated single-use isolated VMs and must never be attached to general-purpose or multi-tenant repositories.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Report vulnerabilities privately through GitHub Security Advisories:
**Security → Report a vulnerability** on <https://github.com/eleva4890/prism-ic/security/advisories/new>.

Please include:
1. The exact component and commit SHA affected (`prism_core`, `prism_runtime`, `adapters`, `packages/pi-extension`, `ci/undine`, `tools/yubikey`, or `formal`).
2. The attacker's position (untrusted chip repo, compromised worker container, tampered receipt/archive, local peer process, etc.).
3. Concrete reproduction steps or a minimal failing test case.

In-scope security issues include bypasses of `HG1`/`HG2` gates, Lean/Python policy divergence, `write_scope` or path-traversal escapes, symlink/TOCTOU flaws in cross-UID handoff or receipt verification, silent fail-open behavior, or unauthorized command/argument injection.
