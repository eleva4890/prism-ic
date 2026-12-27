"""Post-HG1 bounded owner-approved Oracle Amendment kernel (H-3).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic):
- Allows fixing genuine oracle bugs after HG1 Freeze WITHOUT restarting the entire Epoch.
- Strictly scoped to `verify/` and `governance/plan.json` (verification settings only);
  spec changes (`governance/contract.json`, `governance/budget.yaml`, `governance/dag.yaml`)
  are ALWAYS rejected and still require a new HG1 / new Epoch.
- Enforces an explicit per-Epoch cap (default 3 amendments).
- Computes the exact transitive `Stale` set (`affected_works` + downstream dependents) so
  unrelated Works retain their valid verification receipts.
"""
from typing import Any

from .canonical import canonical, commit_sha, digest, fields, hex_digest

AMENDMENT_SCHEMA = 'prism.oracle-amendment/v1'
AMENDMENT_RECORD_SCHEMA = 'prism.oracle-amendment-record/v1'
DEFAULT_MAX_AMENDMENTS_PER_EPOCH = 3
FORBIDDEN_AMENDMENT_PATHS = frozenset({
    'governance/contract.json',
    'governance/budget.yaml',
    'governance/dag.yaml',
    'governance/floorplan.yaml',
    'governance/connectivity.yaml',
    'governance/assumptions.yaml',
})


def _clean_text(val: Any, label: str, max_len: int = 240) -> str:
    if not isinstance(val, str) or not val.strip() or len(val.strip()) > max_len:
        raise ValueError(f'{label} must be a non-empty string (<= {max_len} chars)')
    return val.strip()


def validate_amendment_paths(changed_files: list[str]) -> list[str]:
    """Ensure an oracle amendment modifies ONLY `verify/` and/or `governance/plan.json`."""
    if not isinstance(changed_files, list) or not changed_files:
        raise ValueError('oracle amendment changed_files must be a non-empty list')
    cleaned: list[str] = []
    for raw in changed_files:
        p = _clean_text(raw, 'changed_files', 220)
        if '..' in p.split('/') or p.startswith('/'):
            raise ValueError(f'unsafe path in oracle amendment: {p!r}')
        if p in FORBIDDEN_AMENDMENT_PATHS:
            raise ValueError(
                f'oracle amendment cannot modify specification/governance contract {p!r} '
                '(requires a new HG1 / Epoch)'
            )
        if not (p.startswith('verify/') or p == 'governance/plan.json'):
            raise ValueError(
                f'oracle amendment path {p!r} out of scope (only verify/* and governance/plan.json allowed)'
            )
        cleaned.append(p)
    return sorted(set(cleaned))


def compute_amended_stale_works(dag_nodes: Any, affected_works: list[str]) -> list[str]:
    """Compute affected Works plus all transitive downstream nodes that bind/unlock from them."""
    if not isinstance(affected_works, list) or not affected_works:
        raise ValueError('affected_works must be a non-empty list of Work IDs')
    seed = {str(w).strip() for w in affected_works if str(w).strip()}
    if not seed:
        raise ValueError('affected_works must contain at least one non-empty Work ID')

    # Build forward adjacency from compiled DAG nodes (supports both Node objects and dicts)
    forward: dict[str, set[str]] = {}
    all_ids: set[str] = set()
    for node in (dag_nodes or ()):
        nid = str(getattr(node, 'id', None) or (node.get('id') if isinstance(node, dict) else ''))
        if not nid:
            continue
        all_ids.add(nid)
        binds = getattr(node, 'binds', None)
        if binds is None and isinstance(node, dict):
            binds = node.get('binds') or ()
        for src, _port in (binds or ()):
            forward.setdefault(str(src), set()).add(nid)
        unlocks = getattr(node, 'unlocks', None)
        if unlocks is None and isinstance(node, dict):
            unlocks = node.get('unlocks') or {}
        for src in (unlocks.keys() if isinstance(unlocks, dict) else ()):
            forward.setdefault(str(src), set()).add(nid)

    if all_ids:
        unknown = sorted(seed - all_ids)
        if unknown:
            raise ValueError(f'affected_works references unknown DAG node(s): {unknown}')

    stale: set[str] = set()
    queue = sorted(seed)
    while queue:
        cur = queue.pop(0)
        if cur in stale:
            continue
        stale.add(cur)
        for nxt in sorted(forward.get(cur, set())):
            if nxt not in stale:
                queue.append(nxt)
    return sorted(stale)


def validate_oracle_amendment(
    amendment: dict[str, Any],
    *,
    existing_count: int = 0,
    max_amendments: int = DEFAULT_MAX_AMENDMENTS_PER_EPOCH,
    dag_nodes: Any = None,
) -> dict[str, Any]:
    """Validate a proposed or approved post-HG1 Oracle Amendment and return canonical summary."""
    if not isinstance(amendment, dict):
        raise ValueError('oracle amendment must be an object')
    fields(
        amendment,
        {
            'schema', 'amendment_id', 'epoch', 'frozen_commit',
            'base_oracle_tree_sha256', 'new_oracle_tree_sha256',
            'changed_files', 'affected_works', 'estimated_reverify_cpu_minutes',
            'direction', 'reason',
        },
        'oracle_amendment',
    )
    if amendment['schema'] != AMENDMENT_SCHEMA:
        raise ValueError(f'unsupported oracle amendment schema (expected {AMENDMENT_SCHEMA!r})')
    if type(existing_count) is not int or existing_count < 0:
        raise ValueError('existing_count must be a nonnegative integer')
    if type(max_amendments) is not int or not (0 <= max_amendments <= 5):
        raise ValueError('max_amendments must be an integer in [0, 5]')
    if existing_count >= max_amendments:
        raise ValueError(
            f'oracle amendment cap reached ({existing_count}/{max_amendments} for this Epoch); '
            'open a new HG1 / Epoch instead'
        )

    aid = _clean_text(amendment['amendment_id'], 'amendment_id', 64)
    epoch = amendment['epoch']
    if type(epoch) is not int or epoch < 1:
        raise ValueError('oracle amendment epoch must be a positive integer')
    frozen = commit_sha(amendment['frozen_commit'])
    base_sha = hex_digest(amendment['base_oracle_tree_sha256'], 'base_oracle_tree_sha256')
    new_sha = hex_digest(amendment['new_oracle_tree_sha256'], 'new_oracle_tree_sha256')
    if base_sha == new_sha:
        raise ValueError('oracle amendment new_oracle_tree_sha256 must differ from base_oracle_tree_sha256')
    changed = validate_amendment_paths(amendment['changed_files'])
    stale_nodes = compute_amended_stale_works(dag_nodes, amendment['affected_works'])
    est_cpu = amendment['estimated_reverify_cpu_minutes']
    if type(est_cpu) is not int or est_cpu < 0 or est_cpu > 100_000:
        raise ValueError('estimated_reverify_cpu_minutes must be a nonnegative integer')
    direction = str(amendment['direction'])
    if direction not in ('tighten', 'relax', 'bugfix'):
        raise ValueError('oracle amendment direction must be tighten, relax, or bugfix')
    reason = _clean_text(amendment['reason'], 'reason', 240)

    out: dict[str, Any] = {
        'schema': AMENDMENT_RECORD_SCHEMA,
        'amendment_id': aid,
        'epoch': epoch,
        'frozen_commit': frozen,
        'base_oracle_tree_sha256': base_sha,
        'new_oracle_tree_sha256': new_sha,
        'changed_files': changed,
        'affected_works': sorted({str(w).strip() for w in amendment['affected_works']}),
        'stale_nodes': stale_nodes,
        'estimated_reverify_cpu_minutes': est_cpu,
        'direction': direction,
        'reason': reason,
        'amendment_sha256': digest(amendment),
    }
    canonical(out)
    return out
