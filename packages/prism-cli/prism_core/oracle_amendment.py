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
import re
from typing import Any

from .canonical import canonical, commit_sha, digest, fields, hex_digest
from .work_contract import validate_oracle_path

AMENDMENT_SCHEMA = 'prism.oracle-amendment/v1'
AMENDMENT_RECORD_SCHEMA = 'prism.oracle-amendment-record/v1'
DEFAULT_MAX_AMENDMENTS_PER_EPOCH = 3
_SAFE_POSIX_PATH_RE = re.compile(r'^[A-Za-z0-9._/-]+$')
# RA1-01 / RB3-01: When governance/plan.json is touched by an oracle amendment, ONLY these
# verification-wiring path keys (`oracle_cmd`, `testbench`) may change; budgets, scopes,
# corners, required_checks, check_stages, check_tiers, tolerances, waivers, and amendment
# caps are strictly immutable post-HG1 (stage/tier changes require a new HG1 / Epoch).
ALLOWED_PLAN_AMENDMENT_GATE_KEYS = frozenset({'oracle_cmd', 'testbench'})
ALLOWED_PLAN_AMENDMENT_IG_KEYS = frozenset({'oracle_cmd', 'testbench'})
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
    """Ensure an oracle amendment modifies ONLY `verify/` and/or `governance/plan.json` (POSIX-safe)."""
    if not isinstance(changed_files, list) or not changed_files:
        raise ValueError('oracle amendment changed_files must be a non-empty list')
    cleaned: list[str] = []
    for raw in changed_files:
        p = _clean_text(raw, 'changed_files', 220)
        # RA1-02: Reject backslashes, control chars, traversal segments, leading/trailing/double slashes.
        if (
            '\\' in p
            or not _SAFE_POSIX_PATH_RE.fullmatch(p)
            or p.startswith('/')
            or p.endswith('/')
            or '//' in p
            or any(seg in ('', '.', '..') for seg in p.split('/'))
        ):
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


_TESTBENCH_SUFFIXES = ('.sp', '.spice', '.cir', '.scs', '.cdl', '.py', '.sh', '.tcl', '.v', '.sv')


def _validate_testbench_path(path: str) -> None:
    """RA4-04: Validate testbench paths under verify/ (allows Spice/Verilog/Python/TCL, forbids traversal)."""
    if (
        not isinstance(path, str)
        or not path.startswith('verify/')
        or '\\' in path
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
        or any(seg in ('', '.', '..') for seg in path.split('/'))
        or not path.lower().endswith(_TESTBENCH_SUFFIXES)
    ):
        raise ValueError(f'invalid testbench path under verify/: {path!r}')


def validate_amendment_plan_diff(base_plan: dict[str, Any], new_plan: dict[str, Any]) -> None:
    """RA1-01: Reject any governance/plan.json edit outside verification-wiring keys."""
    if not isinstance(base_plan, dict) or not isinstance(new_plan, dict):
        raise ValueError('oracle amendment touching governance/plan.json requires base_plan and new_plan objects')
    top_keys = set(base_plan.keys()) | set(new_plan.keys())
    for k in sorted(top_keys):
        if k in ('atomic_gates', 'integration_gate'):
            continue
        if base_plan.get(k) != new_plan.get(k):
            raise ValueError(
                f'oracle amendment cannot modify governance/plan.json top-level key {k!r} '
                '(requires a new HG1 / Epoch)'
            )
    bg = base_plan.get('atomic_gates')
    ng = new_plan.get('atomic_gates')
    if not isinstance(bg, dict) or not isinstance(ng, dict) or set(bg.keys()) != set(ng.keys()):
        raise ValueError('oracle amendment cannot add or remove atomic_gates Work entries')
    for wid in sorted(bg.keys()):
        b_gate = bg[wid]
        n_gate = ng[wid]
        if not isinstance(b_gate, dict) or not isinstance(n_gate, dict):
            raise ValueError(f'invalid atomic_gates.{wid} in plan diff')
        for gk in sorted(set(b_gate.keys()) | set(n_gate.keys())):
            if gk in ALLOWED_PLAN_AMENDMENT_GATE_KEYS:
                if b_gate.get(gk) != n_gate.get(gk):
                    # RA3-04 / RA4-04: Reject None/removal; validate oracle_cmd strictly and testbench safely under verify/
                    n_val = n_gate.get(gk)
                    if not isinstance(n_val, str) or not n_val.strip():
                        raise ValueError(f'oracle amendment cannot unset or empty atomic_gates.{wid}.{gk}')
                    if gk == 'testbench':
                        _validate_testbench_path(n_val)
                    else:
                        validate_oracle_path(n_val)
                continue
            if b_gate.get(gk) != n_gate.get(gk):
                raise ValueError(
                    f'oracle amendment cannot modify atomic_gates.{wid}.{gk} '
                    '(requires a new HG1 / Epoch)'
                )
    bi = base_plan.get('integration_gate')
    ni = new_plan.get('integration_gate')
    if bi != ni:
        if not isinstance(bi, dict) or not isinstance(ni, dict):
            raise ValueError('oracle amendment cannot add or remove integration_gate')
        for ik in sorted(set(bi.keys()) | set(ni.keys())):
            if ik in ALLOWED_PLAN_AMENDMENT_IG_KEYS:
                if bi.get(ik) != ni.get(ik):
                    n_val = ni.get(ik)
                    if not isinstance(n_val, str) or not n_val.strip():
                        raise ValueError(f'oracle amendment cannot unset or empty integration_gate.{ik}')
                    if ik == 'testbench':
                        _validate_testbench_path(n_val)
                    else:
                        validate_oracle_path(n_val)
                continue
            if bi.get(ik) != ni.get(ik):
                raise ValueError(
                    f'oracle amendment cannot modify integration_gate.{ik} '
                    '(requires a new HG1 / Epoch)'
                )


def derive_affected_works_from_files(
    changed_files: list[str],
    *,
    dag_nodes: Any = None,
    plan: dict[str, Any] | None = None,
) -> list[str]:
    """RA1-12: Deterministically derive affected Works from changed_files (shared verify/* -> ALL Works)."""
    all_works: set[str] = set()
    for node in (dag_nodes or ()):
        kind = getattr(node, 'kind', None) or (node.get('kind') if isinstance(node, dict) else '')
        nid = str(getattr(node, 'id', None) or (node.get('id') if isinstance(node, dict) else ''))
        if kind == 'Work' and nid:
            all_works.add(nid)
    gates = (plan.get('atomic_gates') or {}) if isinstance(plan, dict) else {}
    if isinstance(gates, dict):
        all_works.update(str(w) for w in gates.keys())
    if not all_works:
        return []

    derived: set[str] = set()
    for fpath in changed_files:
        if fpath == 'governance/plan.json':
            return sorted(all_works)
        matched_works: set[str] = set()
        # Match against declared atomic_gates.<wid>.oracle_cmd / testbench or verify/fixtures/<wid>/
        for wid in sorted(all_works):
            gate = gates.get(wid) if isinstance(gates, dict) else None
            if isinstance(gate, dict):
                ocmd = str(gate.get('oracle_cmd') or '').strip()
                tb = str(gate.get('testbench') or '').strip()
                if ocmd and (fpath == ocmd or fpath.endswith('/' + ocmd)):
                    matched_works.add(wid)
                if tb and (fpath == tb or fpath.endswith('/' + tb)):
                    matched_works.add(wid)
            if fpath.startswith(f'verify/fixtures/{wid}/'):
                matched_works.add(wid)
            # Also match explicit Work ID token in filename (e.g. verify/run_osc.py for W_osc)
            wid_short = wid[2:].lower() if wid.startswith('W_') else wid.lower()
            base_name = fpath.rsplit('/', 1)[-1].lower()
            tokens = [t for t in re.split(r'[^a-z0-9]+', base_name) if t]
            if wid.lower() in tokens or (len(wid_short) >= 2 and wid_short in tokens):
                matched_works.add(wid)
        if matched_works:
            derived.update(matched_works)
        else:
            # Shared verify/ utility (e.g. verify/common.py) -> conservatively mark ALL Works stale!
            return sorted(all_works)
    return sorted(derived)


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
    plan: dict[str, Any] | None = None,
    base_plan: dict[str, Any] | None = None,
    new_plan: dict[str, Any] | None = None,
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
    # RA1-01 / RA2-01: Any edit touching governance/plan.json MUST pass strict verification-only JSON diff
    # and bind new_plan_sha256 into the signed amendment record!
    new_plan_sha: str | None = None
    if 'governance/plan.json' in changed:
        validate_amendment_plan_diff(base_plan or {}, new_plan or {})
        new_plan_sha = digest(new_plan)
    # RA1-12: Union caller-reported affected_works with works mechanically derived from changed_files
    # (shared verify/ utilities conservatively invalidate ALL Works).
    derived_works = derive_affected_works_from_files(changed, dag_nodes=dag_nodes, plan=plan or base_plan)
    combined_affected = sorted({str(w).strip() for w in amendment['affected_works'] if str(w).strip()} | set(derived_works))
    stale_nodes = compute_amended_stale_works(dag_nodes, combined_affected)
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
        'affected_works': combined_affected,
        'stale_nodes': stale_nodes,
        'estimated_reverify_cpu_minutes': est_cpu,
        'direction': direction,
        'reason': reason,
        **({'new_plan_sha256': new_plan_sha} if new_plan_sha is not None else {}),
        'amendment_sha256': digest(amendment),
    }
    canonical(out)
    return out
