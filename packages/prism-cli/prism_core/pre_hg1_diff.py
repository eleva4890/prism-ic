"""Deterministic Pre-HG1 condition, limit, and verification-constant diff engine (V-15 / V-21).

Pure functional core module (zero I/O, zero floats in output JSON, zero external libraries):
Compares two committed snapshots of `governance/` and `verify/` to surface EVERY change to:
1. `governance/contract.json` (`must` numeric bounds, `pdk`)
2. `governance/budget.yaml` (`total`, `reserve`, `allocations`, `reserve_policy`)
3. `governance/plan.json` (`corners`, `required_checks`, `budget_axes`, `pre_hg1_control_mode`,
   `compute_budget`, `abort_policy`)
4. `verify/*.py` AST-level module/function constants (e.g. `SH_IPHOTO_MAX_A = 1.0e-12`,
   `SHIELD_MIN_UM = 20`) and worst-case PVT/process corner tokens (e.g. `res_bcs` -> `res_typ`!)

Automatically classifies each change as `relaxation`, `tightening`, or `other_change` so:
- Challenger & Critic ALWAYS see exact mechanical diffs (catching silent relaxations like I2-01,
  I2-08, and I2-10 that prose reports omit).
- Workflows can halt fail-closed (`RELAXATION_APPROVAL_REQUIRED`) when any limit/corner/check/
  stress-constant is relaxed or deleted without explicit owner acknowledgment (V-21).
"""
import json
import re
from typing import Any

from .canonical import canonical

PRE_HG1_DIFF_SCHEMA = 'prism.pre-hg1-diff/v1'

_TRACKED_PREFIXES = ('governance/', 'verify/')
_CORNER_TOKENS_WORST = frozenset({
    'res_bcs',
    'res_wcs',
    'cap_bcs',
    'cap_wcs',
    'mos_ss',
    'mos_ff',
    'mos_sf',
    'mos_fs',
    'bcs',
    'wcs',
    'worst',
    'ss',
    'ff',
    'sf',
    'fs',
    'ss_125',
    'ss_125c',
    'ff_m40',
    'ff_m40c',
})
_CORNER_TOKENS_TYP = frozenset({'res_typ', 'cap_typ', 'mos_tt', 'tt', 'typ', 'typical', 'nominal'})
_TOKEN_RE = re.compile(r'\b[A-Za-z][A-Za-z0-9_]{1,40}\b')
_MIN_KEY_HINTS = ('min', 'margin', 'floor', 'reserve', 'shield', 'isolation', 'psrr', 'pm', 'gain', 'startup', 'iphoto', 'leak', 'noise', 'drift', 'stress')
_MAX_KEY_HINTS = ('max', 'cap', 'limit', 'ceiling', 'budget', 'idd', 'iq', 'power', 'area', 'offset', 'ripple', 'drop', 'overshoot', 'undershoot', 'settle', 'timeout')


def _safe_json(raw: bytes | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        obj = json.loads(raw.decode('utf-8'))
        return obj if isinstance(obj, dict) else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _parse_simple_yaml_scalars(raw: bytes | None) -> dict[str, int]:
    """Extract numeric scalar paths (e.g. `total.area_um2`, `allocations.W_a.idd_ua`) without PyYAML."""
    if not raw:
        return {}
    out: dict[str, int] = {}
    stack: list[tuple[int, str]] = []
    for line in raw.decode('utf-8', errors='replace').splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        stripped = line.split('#', 1)[0].strip()
        if ':' not in stripped or stripped.startswith('-'):
            continue
        key, val = stripped.split(':', 1)
        key = key.strip().strip('"\'')
        val = val.strip().strip('"\'')
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if not val:
            stack.append((indent, key))
            continue
        m = re.match(r'^(-?\d+)(?:\s*[A-Za-z%/_]+)?$', val)
        if m:
            full_key = '.'.join([k for _, k in stack] + [key])
            out[full_key] = int(m.group(1))
    return out


def _flatten_numeric_dict(obj: Any, prefix: str = '') -> dict[str, str]:
    """Flatten nested JSON numeric values as exact string representations (zero float in output)."""
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in sorted(obj.items()):
            path = f'{prefix}.{k}' if prefix else str(k)
            if isinstance(v, dict):
                out.update(_flatten_numeric_dict(v, path))
            elif type(v) in (int, float):
                out[path] = repr(v)
    return out


def _compare_numeric_str(old_s: str, new_s: str) -> int:
    """Return -1 if new < old, 0 if equal, +1 if new > old."""
    old_v = float(old_s)
    new_v = float(new_s)
    if new_v > old_v:
        return 1
    if new_v < old_v:
        return -1
    return 0


def _classify_bound_direction(key: str) -> str:
    low = key.lower()
    parts = re.split(r'[._-]+', low)
    if any(p in ('max', 'cap', 'limit', 'ceiling', 'upper') or low.endswith('_max') or low.startswith('max_') for p in parts):
        # Note: leakage/stress maxima like SH_IPHOTO_MAX_A are injected stress bounds where lowering relaxes the test!
        if any(s in low for s in ('iphoto', 'leak', 'stress', 'noise_inj', 'disturb')):
            return 'higher_is_stricter'
        return 'lower_is_stricter'
    if any(p in ('min', 'margin', 'floor', 'reserve', 'lower') or low.endswith('_min') or low.startswith('min_') for p in parts):
        return 'higher_is_stricter'
    if any(h in low for h in _MIN_KEY_HINTS):
        return 'higher_is_stricter'
    if any(h in low for h in _MAX_KEY_HINTS):
        return 'lower_is_stricter'
    return 'unknown'


_CONST_ASSIGN_RE = re.compile(
    r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*[A-Za-z0-9_\[\]| ]+\s*)?=\s*'
    r'(?:([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)|[\'"]([A-Za-z0-9_.-]+)[\'"])\s*(?:#.*)?$'
)
_STRING_LIT_RE = re.compile(r'[\'"]([^\'"]{1,160})[\'"]')


def _extract_verify_py_facts(raw: bytes | None) -> tuple[dict[str, str], dict[str, int]]:
    """Extract uppercase/threshold numeric constants and corner-token counts from a verify/*.py file."""
    if not raw:
        return {}, {}
    text = raw.decode('utf-8', errors='replace')
    consts: dict[str, str] = {}
    corner_counts: dict[str, int] = {}

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        m = _CONST_ASSIGN_RE.match(line)
        if m:
            ident, num_s, str_s = m.group(1), m.group(2), m.group(3)
            interesting = ident.isupper() or any(
                h in ident.lower()
                for h in ('min', 'max', 'limit', 'thresh', 'corner', 'margin', 'iphoto', 'leak', 'shield')
            )
            if interesting:
                if num_s is not None:
                    consts[ident] = repr(float(num_s)) if ('.' in num_s or 'e' in num_s.lower()) else str(int(num_s))
                elif str_s is not None and (str_s.lower() in _CORNER_TOKENS_WORST or str_s.lower() in _CORNER_TOKENS_TYP):
                    consts[ident] = f'str:{str_s}'
        # Strip inline comment before scanning string literals for corner tokens
        code_part = line.split('#', 1)[0]
        for lit in _STRING_LIT_RE.findall(code_part):
            for tok in _TOKEN_RE.findall(lit):
                tl = tok.lower()
                if tl in _CORNER_TOKENS_WORST or tl in _CORNER_TOKENS_TYP:
                    corner_counts[tl] = corner_counts.get(tl, 0) + 1
    return consts, corner_counts


def compute_pre_hg1_condition_diff(
    base_files: dict[str, bytes],
    head_files: dict[str, bytes],
    *,
    base_revision: str = '',
    head_revision: str = '',
) -> dict[str, Any]:
    """Mechanically diff Pre-HG1 governance and verify conditions between two committed snapshots."""
    tracked_keys = sorted(
        k for k in (set(base_files.keys()) | set(head_files.keys()))
        if k.startswith(_TRACKED_PREFIXES) and not k.startswith('verify/fixtures/')
    )
    changed_files = [k for k in tracked_keys if base_files.get(k) != head_files.get(k)]

    relaxations: list[dict[str, Any]] = []
    tightenings: list[dict[str, Any]] = []
    other_changes: list[dict[str, Any]] = []

    def _add(bucket: list[dict[str, Any]], file_path: str, kind: str, target: str, before: str, after: str, detail: str) -> None:
        bucket.append({
            'file': file_path,
            'kind': kind,
            'target': target,
            'before': before[:160],
            'after': after[:160],
            'detail': detail[:240],
        })

    # 1. governance/contract.json
    c_base = _safe_json(base_files.get('governance/contract.json'))
    c_head = _safe_json(head_files.get('governance/contract.json'))
    if c_base != c_head:
        if c_base.get('pdk') != c_head.get('pdk') and (c_base.get('pdk') or c_head.get('pdk')):
            _add(other_changes, 'governance/contract.json', 'pdk_changed', 'pdk', str(c_base.get('pdk', '')), str(c_head.get('pdk', '')), 'PDK declaration changed')
        m_base = _flatten_numeric_dict(c_base.get('must') or {}, 'must')
        m_head = _flatten_numeric_dict(c_head.get('must') or {}, 'must')
        for k in sorted(set(m_base) | set(m_head)):
            if k in m_base and k not in m_head:
                _add(relaxations, 'governance/contract.json', 'must_bound_removed', k, m_base[k], '<removed>', f'Must constraint {k} was removed')
            elif k not in m_base and k in m_head:
                _add(tightenings, 'governance/contract.json', 'must_bound_added', k, '<absent>', m_head[k], f'Must constraint {k} was added')
            elif m_base[k] != m_head[k]:
                cmp = _compare_numeric_str(m_base[k], m_head[k])
                direction = _classify_bound_direction(k)
                if (direction == 'lower_is_stricter' and cmp > 0) or (direction == 'higher_is_stricter' and cmp < 0):
                    _add(relaxations, 'governance/contract.json', 'must_bound_relaxed', k, m_base[k], m_head[k], f'Must bound {k} was loosened ({m_base[k]} -> {m_head[k]})')
                elif (direction == 'lower_is_stricter' and cmp < 0) or (direction == 'higher_is_stricter' and cmp > 0):
                    _add(tightenings, 'governance/contract.json', 'must_bound_tightened', k, m_base[k], m_head[k], f'Must bound {k} was tightened ({m_base[k]} -> {m_head[k]})')
                else:
                    _add(other_changes, 'governance/contract.json', 'must_bound_changed', k, m_base[k], m_head[k], f'Must bound {k} changed ({m_base[k]} -> {m_head[k]})')

    # 2. governance/budget.yaml
    b_base = _parse_simple_yaml_scalars(base_files.get('governance/budget.yaml'))
    b_head = _parse_simple_yaml_scalars(head_files.get('governance/budget.yaml'))
    for k in sorted(set(b_base) | set(b_head)):
        if k in b_base and k not in b_head:
            _add(other_changes, 'governance/budget.yaml', 'budget_key_removed', k, str(b_base[k]), '<removed>', f'Budget entry {k} removed')
        elif k not in b_base and k in b_head:
            _add(other_changes, 'governance/budget.yaml', 'budget_key_added', k, '<absent>', str(b_head[k]), f'Budget entry {k} added')
        elif b_base[k] != b_head[k]:
            old_v, new_v = b_base[k], b_head[k]
            if k.startswith(('total.', 'allocations.')):
                if new_v > old_v:
                    _add(relaxations, 'governance/budget.yaml', 'budget_cap_increased', k, str(old_v), str(new_v), f'Budget ceiling {k} increased ({old_v} -> {new_v})')
                else:
                    _add(tightenings, 'governance/budget.yaml', 'budget_cap_tightened', k, str(old_v), str(new_v), f'Budget ceiling {k} tightened ({old_v} -> {new_v})')
            elif k.startswith('reserve.') or 'reserve_permille' in k:
                if new_v < old_v:
                    _add(relaxations, 'governance/budget.yaml', 'reserve_lowered', k, str(old_v), str(new_v), f'Reserve requirement {k} lowered ({old_v} -> {new_v})')
                else:
                    _add(tightenings, 'governance/budget.yaml', 'reserve_raised', k, str(old_v), str(new_v), f'Reserve requirement {k} raised ({old_v} -> {new_v})')
            else:
                _add(other_changes, 'governance/budget.yaml', 'budget_changed', k, str(old_v), str(new_v), f'Budget field {k} changed ({old_v} -> {new_v})')

    # 3. governance/plan.json
    p_base = _safe_json(base_files.get('governance/plan.json'))
    p_head = _safe_json(head_files.get('governance/plan.json'))
    if p_base != p_head:
        raw_ag_base = p_base.get('atomic_gates')
        raw_ag_head = p_head.get('atomic_gates')
        ag_base: dict[str, Any] = raw_ag_base if isinstance(raw_ag_base, dict) else {}
        ag_head: dict[str, Any] = raw_ag_head if isinstance(raw_ag_head, dict) else {}
        for wid in sorted(set(ag_base) | set(ag_head)):
            gb = ag_base.get(wid) if isinstance(ag_base.get(wid), dict) else None
            gh = ag_head.get(wid) if isinstance(ag_head.get(wid), dict) else None
            if gb and not gh:
                _add(relaxations, 'governance/plan.json', 'work_gate_removed', wid, wid, '<removed>', f'Atomic gate for {wid} was removed')
                continue
            if gh and not gb:
                _add(tightenings, 'governance/plan.json', 'work_gate_added', wid, '<absent>', wid, f'Atomic gate for {wid} was added')
                continue
            assert gb is not None and gh is not None
            for list_key, kind_prefix in (('corners', 'corner'), ('required_checks', 'check'), ('budget_axes', 'budget_axis')):
                sb = set(gb.get(list_key) or [])
                sh = set(gh.get(list_key) or [])
                for removed in sorted(sb - sh):
                    _add(relaxations, 'governance/plan.json', f'{kind_prefix}_removed', f'{wid}.{list_key}', removed, '<removed>', f'{wid}: {list_key} entry {removed!r} removed')
                for added in sorted(sh - sb):
                    _add(tightenings, 'governance/plan.json', f'{kind_prefix}_added', f'{wid}.{list_key}', '<absent>', added, f'{wid}: {list_key} entry {added!r} added')
            mb = str(gb.get('pre_hg1_control_mode') or 'full')
            mh = str(gh.get('pre_hg1_control_mode') or 'full')
            if mb != mh:
                if mh == 'negative_only':
                    _add(relaxations, 'governance/plan.json', 'control_mode_deferred', f'{wid}.pre_hg1_control_mode', mb, mh, f'{wid}: positive fixture deferred to post-HG1 (negative_only)')
                else:
                    _add(tightenings, 'governance/plan.json', 'control_mode_upgraded', f'{wid}.pre_hg1_control_mode', mb, mh, f'{wid}: control mode upgraded to {mh}')

        raw_cb_base = p_base.get('compute_budget')
        raw_cb_head = p_head.get('compute_budget')
        cb_base: dict[str, Any] = raw_cb_base if isinstance(raw_cb_base, dict) else {}
        cb_head: dict[str, Any] = raw_cb_head if isinstance(raw_cb_head, dict) else {}
        for ck in ('hard_cap_usd_cents', 'max_cpu_minutes', 'stop_pct', 'reserve_pct'):
            if ck in cb_base and ck in cb_head and cb_base[ck] != cb_head[ck]:
                ov, nv = int(cb_base[ck]), int(cb_head[ck])
                relaxed = (nv < ov) if ck == 'reserve_pct' else (nv > ov)
                bucket = relaxations if relaxed else tightenings
                _add(bucket, 'governance/plan.json', f'compute_budget_{ck}', f'compute_budget.{ck}', str(ov), str(nv), f'compute_budget.{ck} changed ({ov} -> {nv})')

    # 4. verify/*.py (AST constants + worst-case PVT corner token tracking: catches I2-01, I2-08, I2-10!)
    verify_py_files = sorted(k for k in changed_files if k.startswith('verify/') and k.endswith('.py'))
    for vpath in verify_py_files:
        c_b, tok_b = _extract_verify_py_facts(base_files.get(vpath))
        c_h, tok_h = _extract_verify_py_facts(head_files.get(vpath))

        for name in sorted(set(c_b) | set(c_h)):
            if name in c_b and name not in c_h:
                _add(
                    relaxations,
                    vpath,
                    'verify_constant_removed',
                    name,
                    c_b[name],
                    '<removed>',
                    f'Verification constant {name}={c_b[name]} was removed from {vpath}',
                )
            elif name not in c_b and name in c_h:
                _add(tightenings, vpath, 'verify_constant_added', name, '<absent>', c_h[name], f'Verification constant {name}={c_h[name]} added')
            elif c_b[name] != c_h[name]:
                bv, hv = c_b[name], c_h[name]
                if bv.startswith('str:') or hv.startswith('str:'):
                    b_tok = bv.removeprefix('str:').lower()
                    h_tok = hv.removeprefix('str:').lower()
                    if b_tok in _CORNER_TOKENS_WORST and h_tok in _CORNER_TOKENS_TYP:
                        _add(relaxations, vpath, 'corner_relaxed_to_typical', name, bv.removeprefix('str:'), hv.removeprefix('str:'), f'Corner constant {name} relaxed from worst-case {b_tok!r} to typical {h_tok!r}')
                    else:
                        _add(other_changes, vpath, 'verify_constant_changed', name, bv.removeprefix('str:'), hv.removeprefix('str:'), f'Constant {name} changed ({bv} -> {hv})')
                else:
                    cmp = _compare_numeric_str(bv, hv)
                    direction = _classify_bound_direction(name)
                    if (direction == 'lower_is_stricter' and cmp > 0) or (direction == 'higher_is_stricter' and cmp < 0):
                        _add(relaxations, vpath, 'verify_constant_relaxed', name, bv, hv, f'Verification constant {name} relaxed ({bv} -> {hv})')
                    elif (direction == 'lower_is_stricter' and cmp < 0) or (direction == 'higher_is_stricter' and cmp > 0):
                        _add(tightenings, vpath, 'verify_constant_tightened', name, bv, hv, f'Verification constant {name} tightened ({bv} -> {hv})')
                    else:
                        _add(other_changes, vpath, 'verify_constant_changed', name, bv, hv, f'Verification constant {name} changed ({bv} -> {hv})')

        # Detect dropped worst-case corner tokens (e.g. `res_bcs` -> `res_typ` inside a corner table, I2-01!)
        typ_grew = any(tok_h.get(t, 0) > tok_b.get(t, 0) for t in _CORNER_TOKENS_TYP)
        for wtok in sorted(_CORNER_TOKENS_WORST):
            b_cnt = tok_b.get(wtok, 0)
            h_cnt = tok_h.get(wtok, 0)
            if b_cnt > h_cnt:
                extra = ' (while typical corner count increased)' if typ_grew else ''
                _add(
                    relaxations,
                    vpath,
                    'worst_corner_token_reduced',
                    wtok,
                    f'count={b_cnt}',
                    f'count={h_cnt}',
                    f'Worst-case corner token {wtok!r} reduced in {vpath} ({b_cnt} -> {h_cnt}){extra}',
                )

    summary = (
        f'{len(relaxations)} relaxation(s), {len(tightenings)} tightening(s), {len(other_changes)} other change(s) '
        f'across {len(changed_files)} tracked governance/verify file(s)'
    )
    out = {
        'schema': PRE_HG1_DIFF_SCHEMA,
        'base_revision': base_revision,
        'head_revision': head_revision,
        'changed_files': changed_files,
        'relaxation_detected': len(relaxations) > 0,
        'relaxation_count': len(relaxations),
        'tightening_count': len(tightenings),
        'other_change_count': len(other_changes),
        'relaxations': relaxations[:64],
        'tightenings': tightenings[:64],
        'other_changes': other_changes[:64],
        'summary': summary,
    }
    canonical(out)
    return out
