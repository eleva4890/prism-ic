"""Content identities for pre-HG1 Work controls."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

import yaml

from prism_core.canonical import digest
from .documents import parse_json, parse_quantities
from .oracle_sandbox import FIXTURES_PREFIX, GOVERNANCE_PREFIX, _oracle_runtime_files

Files = dict[str, bytes]


_PROSE_ONLY_KEYS = frozenset({'description', 'note', 'notes', 'comment', 'comments', 'rationale', 'summary', 'title'})


def _strip_top_prose_keys(obj: Any) -> Any:
    """RA1-11: Strip prose-only keys ONLY at the top level of an object (never inside must/checks/fixtures)."""
    if isinstance(obj, dict):
        return {k: v for k, v in obj.items() if k not in _PROSE_ONLY_KEYS}
    return obj


def _hash_governance_file(path: str, raw: bytes) -> str:
    """K-46 / RA3-03: Parse YAML governance files via yaml.safe_load so comments are stripped while quoted `#` stays."""
    if path.endswith(('.yaml', '.yml')):
        try:
            parsed_y = yaml.safe_load(raw.decode('utf-8'))
            return sha256(json.dumps(parsed_y, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        except (UnicodeDecodeError, yaml.YAMLError, TypeError, ValueError):
            return sha256(raw).hexdigest()
    return sha256(raw).hexdigest()


def _compute_work_control_cache_key(
    wid: str,
    files: Files,
    plan: dict[str, Any],
    compiled_graph: dict[str, Any],
    *,
    check_mode: str,
) -> str:
    """Semantic content hash for per-Work Pre-HG1 control/probe caching (V-20 / H-5).

    Excludes top-level prose/comments in `governance/budget.yaml`, `governance/plan.json`, and
    `governance/contract.json` for the public semantic key. Runtime cache admission also checks the exact snapshot,
    binding full semantic governance (must, reserve, reserve_policy, write_scope, timeouts,
    upstream workspace/fixtures) so any functional edit always invalidates the cache (RA1-10/RA1-11).
    """
    up_works = list((compiled_graph['works'][wid].get('bind_upstream_works') or []))
    gate_cfg = plan['atomic_gates'][wid]
    sub_task = (plan.get('subagent_tasks') or {}).get(wid) or {}
    prefixes = [
        f'{FIXTURES_PREFIX}{wid}/',
        f'workspace/cells/{wid}/',
    ] + [f'{FIXTURES_PREFIX}{up}/' for up in up_works] + [f'workspace/cells/{up}/' for up in up_works]
    oracle_runtime = _oracle_runtime_files(files)
    relevant: dict[str, str] = {}
    for k, v in sorted(oracle_runtime.items()):
        relevant[k] = sha256(v).hexdigest()
    for k, v in sorted(files.items()):
        if any(k.startswith(pref) for pref in prefixes) or (
            k.startswith('workspace/') and not k.startswith('workspace/cells/')
        ):
            relevant[k] = sha256(v).hexdigest()

    # Semantic governance slice (top-level prose/comments excluded; other Works' allocations excluded)
    # Isolate cache entries by repository, Epoch, and design_contract hash (Addition 4.1 / E2-29).
    plan_dc = plan.get('design_contract') if isinstance(plan.get('design_contract'), dict) else None
    sem_gov: dict[str, Any] = {
        'epoch': int(plan.get('epoch', 1)),
        'repository_id': ((plan_dc or {}).get('distribution') or {}).get('repository_id'),
        'design_contract_sha256': digest(plan_dc) if plan_dc is not None else None,
        'write_scope': list(sub_task.get('write_scope') or []),
        'timeouts': plan.get('timeouts'),
    }
    # K-46 / RA3-03: Hash ALL remaining governance/* files (connections.json, rf_wiring.json, floorplan.yaml,
    # dag.yaml, connectivity.yaml, assumptions.yaml, toolchain.json, etc.). For YAML files, parse with
    # yaml.safe_load so YAML comments are stripped accurately while `#` inside quoted scalars is preserved!
    _handled_gov = {'governance/contract.json', 'governance/budget.yaml', 'governance/plan.json'}
    for k, v in sorted(files.items()):
        if not k.startswith(GOVERNANCE_PREFIX) or k in _handled_gov:
            continue
        relevant[k] = _hash_governance_file(k, v)
    if 'governance/contract.json' in files:
        try:
            c_doc = parse_json(files['governance/contract.json'])
            # RA2-05: Hash full parsed contract (top-level prose only stripped), not just pdk/must
            sem_gov['contract'] = _strip_top_prose_keys(c_doc)
        except ValueError:
            relevant['governance/contract.json'] = sha256(files['governance/contract.json']).hexdigest()
    if 'governance/budget.yaml' in files:
        try:
            b_doc = parse_quantities(files['governance/budget.yaml'])
            allocs = b_doc.get('allocations') if isinstance(b_doc.get('allocations'), dict) else {}
            watched_works = [wid, *(str(r) for r in (gate_cfg.get('reads_allocations_of') or []))]
            sem_gov['budget'] = {
                'total': b_doc.get('total'),
                'reserve': b_doc.get('reserve'),
                'reserve_policy': b_doc.get('reserve_policy'),
                'allocations': {w: allocs.get(w) for w in sorted(set(watched_works)) if w in allocs},
            }
        except ValueError:
            relevant['governance/budget.yaml'] = sha256(files['governance/budget.yaml']).hexdigest()

    cache_schema = (
        'prism.pre-hg1-work-cache-key/v3'
        if (plan_dc is not None and plan_dc.get('schema') == 'prism.design-contract/v2')
        else 'prism.pre-hg1-work-cache-key/v2'
    )
    return digest({
        'schema': cache_schema,
        'work': wid,
        'check_mode': check_mode,
        'gate': _strip_top_prose_keys(gate_cfg),
        'governance_semantic': sem_gov,
        'files': relevant,
    })
