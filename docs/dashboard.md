**English** · [日本語](dashboard.ja.md)

# PRISM Development Dashboard

[Overview](../README.md) · [CLI](../packages/prism-cli/README.md) · [Pi Extension](../packages/pi-extension/README.md)

Requires no chip re-initialization or trust changes. The dashboard never approves, checks CI, re-measures, merges, or submits—it displays a read-only snapshot at the observed point in time and does not certify current HEAD or signatures.

## Standalone Mode

Run from `packages/prism-cli` and open the full printed URL in a local browser (Ctrl+C to stop). Without `--report`, it displays bundled DAC reference allocations without scanning real chips or Undine projects:

```bash
uv run --locked prism dashboard --mode undine
```

To inspect a budget overrun on a disposable Mock demo (replace `over` with `pass` for the passing run):

```bash
demo_dir=$(mktemp -d)
uv run --locked python -m examples.atomic.demo --output "$demo_dir/demo"
uv run --locked prism dashboard --mode mock --report "$demo_dir/demo/over/GateResult.json"
```

## Observed Targets

Renders a profile-aware **Atomic Gate DAG** (responsive SVG edges + cards in Smoked Optical Prism Glass styling) from Walking Skeleton through HG1, G1 Freeze, Work, Budget Audit, Integration/Physical checks, HG2, and `can_tapeout`, with EDV branching for epoch knowledge extraction. Clicking any node shows prerequisites, upstream providers, and downstream dependents. Nominal Pass still leaves full PVT and physical sign-off unverified; `can_tapeout` is always `false` in the current release.

Pass one out-of-chip JSON file via `--report`. [dashboard_view.py](../packages/prism-cli/prism_runtime/dashboard_view.py) validates `domain`, mode, schema, and required fields, reloading every ~2.5 s without carrying over stale state:

| Input | Displayed View |
|---|---|
| `review --json`, `distill --json` workflow reports | Review state & commit; Undine allocations or Mock G1/Work/budget totals |
| `hg1-decision --json` (`prism.personal-hg1-state/v1`; excludes `--latest`) | HG1 state, CI merge target, and Work unlock when frozen |
| `undine-work --json` | Unlock status (`--status`), nominal results, static budget, and PVT counts |
| Mock `gate-check --json` | Single-Work metrics compared against allocation when matching `BuildSpec.json` is co-located |
| Mock `budget-audit --json` | Chip-wide forecast/measured totals vs limits (RSS noise pre-combined) |

Vertical markers indicate limits; red indicates overrun. Never pass signatures, approval responses, secrets, raw waveforms, transcripts, or trajectories.

## Connecting with Pi

Run `/prism-dashboard` inside the matching [Pi extension](../packages/pi-extension/README.md) release and open the printed URL. Shows live workflow/agent state, attempts, roles, [isolated Workers](worker-isolation.md) (8-char IDs, up to 32), Pi budget events, and HG1 foreground confirmation status (Strict/trustful waiting state only—never answers or signing payloads).

Follow-up instructions enqueue for the main agent's next turn (≤ 1,000 chars, max 8 queued, 5-min expiry; never injected into Reviewer or decision logic; never use for secrets/approvals). Stop with `/prism-dashboard stop` or by ending the Pi session. Check ledger authority separately in [Personal](personal.md).

## Access Boundaries

- Binds strictly to an ephemeral IPv4 loopback port; each launch URL embeds a bearer token (never share or forward; zero external CDN or telemetry).
- Never open Undine's own UI until server-wide read-only mode is verified before connecting (disabling LLM alone still leaves edit/run endpoints exposed).
