**English** · [日本語](dashboard.ja.md)

# PRISM Development Dashboard

[Overview](../README.md) · [CLI](../packages/prism-cli/README.md) · [Pi Extension](../packages/pi-extension/README.md)


## Display language

Use `prism dashboard --lang en` to start in English. The language selector changes the controls in this tab only. Clear the draft, wait for Pi delivery status and select the main recipient before switching. The dossier retains its generation language, shown separately from the interface.

## Open in 3 Lines

- **Inside Pi**: `/prism-dashboard`
- **Standalone (for any chip)**: `prism dashboard --root "$CHIP"` (`--mode` is auto-detected from `prism.json`)
- **Browser**: Open the printed `http://127.0.0.1:<port>/#<token>` URL (pass `--open` to try launching the default browser)

Requires no chip re-initialization or trust changes. The dashboard never approves, checks CI, re-measures, merges, or submits—it displays a read-only snapshot at the observed point in time and does not certify current HEAD or signatures.

## Standalone Mode

`interview-check`, `ralplan-evidence`, `hg1-dossier`, and `oracle-dag` automatically persist the latest snapshot outside the chip repository (`${PRISM_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/prism}/chips/<slug>/progress.json`). Launch with one command (Ctrl+C to stop):

```bash
prism dashboard --root "$CHIP"
```

When no progress exists yet for your chip, the monitor renders an explicit empty state with next steps—never another chip's reference allocations. Pass `--demo` explicitly to inspect bundled sample allocations:

```bash
uv run --locked prism dashboard --mode undine --demo
```

To inspect a budget overrun on a disposable Mock demo (replace `over` with `pass` for the passing run):

```bash
demo_dir=$(mktemp -d)
uv run --locked python -m examples.atomic.demo --output "$demo_dir/demo"
uv run --locked prism dashboard --mode mock --report "$demo_dir/demo/over/GateResult.json"
```

## Reading a dossier

Open a review from the dashboard in the same tab at `/dossier`. Search and select objections for comparison. A resolved reference confirms the location exists. Check the original for evidential relevance. Signing instructions are informational only. Keep adjacent `progress.json.*.json` documents protected and together with the report when moving it.

Old previews are labeled partial. With the original HG1 bundle and an independently verified SHA-256 of its Markdown, run the following from the engine root to create a new external viewing copy. Signing information is discarded.

```bash
PYTHONPATH=packages/prism-cli python3 tools/dashboard_archive.py --progress "$OLD_PROGRESS" --gate "$GATE" --bundle "$HG1_BUNDLE" --review-sha256 "$REVIEW_SHA256" --output "$NEW_EXTERNAL_DIR"
prism dashboard --mode chip --report "$NEW_EXTERNAL_DIR/progress.json"
```

## Observed Targets

A top-of-page **"Why Stopped"** banner surfaces structured `blocked_reasons` with `AI` vs `Human` ownership badges and click-to-jump links to the relevant **Atomic Gate DAG** node. `can_tapeout` is always `false` in the current release.

Pass one out-of-chip JSON file via `--report` (or omit it with `--root` to track the chip's latest state file). [dashboard_view.py](../packages/prism-cli/prism_runtime/dashboard_view.py) validates `domain`, mode, schema, and required fields, reloading every ~2.5 s:

| Input | Displayed View |
|---|---|
| `prism.chip-progress/v1` (auto-written by `interview-check` / `ralplan-evidence` / `hg1-dossier` / `oracle-dag` / `hg2-dossier`) | Chip name, mode, structured `blocked_reasons`, Pre-HG1 summary, multi-wave DAG, budgets, trajectory, and dossiers |
| `prism.chip-dag-status/v1` (`oracle-dag --json` output) | Multi-wave Work DAG, critical path, Merkle Early Cutoff trace, and budget forecast/measured totals |
| `review --json`, `distill --json` workflow reports | Review state & commit; Undine allocations or Mock G1/Work/budget totals |
| `hg1-decision --json` (`prism.personal-hg1-state/v1`; excludes `--latest`) | HG1 state, CI merge target, and Work unlock when frozen |
| `undine-work --json` | Unlock status (`--status`), nominal results, static budget, and PVT counts |
| Mock `gate-check --json` | Single-Work metrics compared against allocation when matching `BuildSpec.json` is co-located |
| Mock `budget-audit --json` | Chip-wide forecast/measured totals vs limits (RSS noise pre-combined) |

Vertical markers indicate limits; red indicates overrun. Unmeasured metrics render as "unmeasured" instead of `0%`. Never pass signatures, approval responses, secrets, raw waveforms, transcripts, or trajectories.

## Connecting with Pi

Run `/prism-dashboard` inside the matching [Pi extension](../packages/pi-extension/README.md) release and open the printed URL. Stage-by-stage `workflows/pre-hg1.js` progress and structured blockers stream automatically—and opening `/prism-dashboard` *after* a workflow finishes still renders the latest run.

Follow-up instructions enqueue for the main agent's next turn (≤ 1,000 chars, max 8 queued, 5-min expiry; never injected into Reviewer or decision logic; never use for secrets/approvals). Stop with `/prism-dashboard stop` or by ending the Pi session. Check ledger authority separately in [Personal](personal.md).

## Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| Browser cannot connect | Paste the full printed URL including `#<token>`. On WSL, Windows browsers can connect directly to `127.0.0.1` unless restricted by local network policy. |
| Empty or stale data | Verify `PRISM_STATE_DIR` matches between Pi and standalone CLI (`start.sh` preserves `PRISM_STATE_DIR` automatically across temporary HOME). |
| Fails to start in `chip` mode | Run `prism doctor --strict` to verify CLI and Pi extension pins match. |
| Shows "Pi disconnected" | Standalone CLI is view-only; launch `/prism-dashboard` inside Pi to send follow-up instructions. |

## Access Boundaries

- Binds strictly to an ephemeral IPv4 loopback port; each launch URL embeds a bearer token (never share or forward; zero external CDN or telemetry).
- Never open Undine's own UI until server-wide read-only mode is verified before connecting.
