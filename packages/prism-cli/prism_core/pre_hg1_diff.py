"""Deterministic Pre-HG1 condition, limit, and verification-constant diff engine (V-15 / V-21 / J-06).

Pure functional core module (zero I/O, zero floats in output JSON, zero external libraries):
Compares two committed snapshots of `governance/` and `verify/` using Python's `ast` parser
to surface EVERY change to:
1. `governance/contract.json` (`must` numeric bounds, `pdk`)
2. `governance/budget.yaml` (`total`, `reserve`, `allocations`, `reserve_policy`)
3. `governance/plan.json` (`corners`, `required_checks`, `budget_axes`, `pre_hg1_control_mode`,
   `compute_budget`, `abort_policy`)
4. `verify/*.py` AST-level assignments (numeric literals, constant arithmetic expressions like
   `150e-15 + 22e-15`, dicts like `{"lo": 0.9, "hi": 1.1}`, booleans, lists/tuples/sets of
   temperatures/corners), predicate/return trivializations (`return True`), assertion removals,
   worst-case corner token reductions, and line-level unclassified code changes.

Fail-closed J-06 policy:
- Any change whose direction cannot be proven strictly tightening is classified as a relaxation
  so the gate halts rather than silently passing.
- Any non-comment code line change in `verify/*.py` not already covered by an AST/token finding
  is surfaced in `unclassified_changes` and flagged as a relaxation so "not found" is never
  confused with "no change".
"""
import ast
from collections import Counter
import hashlib
import json
import re
from typing import Any, Callable

from .canonical import canonical
from .plan import TOP_REQUIRED_STAGES
from .pre_hg1_feasibility import DEFAULT_MIN_RESERVE_PERMILLE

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
_MIN_KEY_HINTS = (
    'min', 'margin', 'floor', 'reserve', 'shield', 'isolation', 'psrr', 'pm',
    'gain', 'startup', 'iphoto', 'leak', 'noise', 'drift', 'stress',
)
_MAX_KEY_HINTS = (
    'max', 'cap', 'limit', 'ceiling', 'budget', 'idd', 'iq', 'power', 'area',
    'offset', 'ripple', 'drop', 'overshoot', 'undershoot', 'settle', 'timeout',
)
_PERMISSIVE_BOOL_HINTS = ('allow', 'skip', 'ignore', 'bypass', 'relax', 'ideal', 'disable', 'waive')
_PREDICATE_RESULT_BOOL_HINTS = ('ok', 'pass', 'passed', 'valid', 'clean', 'match', 'done', 'ready', 'result')
_STRICT_BOOL_HINTS = ('require_', 'enforce_', 'strict_')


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


def _budget_fields(raw: bytes | None, parser: Callable[[bytes], Any] | None) -> dict[str, int]:
    if parser is None:
        return _parse_simple_yaml_scalars(raw)
    budget = (parser(raw) if raw else None) or {}
    if not isinstance(budget, dict):
        raise ValueError('expected budget mapping')
    return {key: int(value) for key, value in _flatten_numeric_dict(budget).items()}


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
    parts = re.split(r'[._\[\]-]+', low)
    if any(p in ('max', 'cap', 'limit', 'ceiling', 'upper') or low.endswith('_max') or low.startswith('max_') for p in parts):
        if any(s in low for s in ('iphoto', 'leak', 'stress', 'noise_inj', 'disturb')):
            return 'higher_is_stricter'
        return 'lower_is_stricter'
    if any(p in ('min', 'margin', 'floor', 'reserve', 'lower') or low.endswith('_min') or low.startswith('min_') for p in parts):
        return 'higher_is_stricter'
    # B-2 / K-03: lo/low and hi/high are ambiguous (could be a sweep range where raising lo / lowering hi
    # SHRINKS tested coverage, or a spec window). Treat as unknown (fail-closed) rather than auto-tightening.
    if any(p in ('lo', 'low', 'hi', 'high') for p in parts):
        return 'unknown'
    if any(h in low for h in _MIN_KEY_HINTS):
        return 'higher_is_stricter'
    if any(h in low for h in _MAX_KEY_HINTS):
        return 'lower_is_stricter'
    return 'unknown'


def _eval_numeric_ast(node: ast.AST) -> float | None:
    """Safely evaluate constant numeric arithmetic AST expressions (e.g. `150e-15 + 22e-15`, `-40`)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        sub = _eval_numeric_ast(node.operand)
        if sub is None:
            return None
        return -sub if isinstance(node.op, ast.USub) else sub
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Pow)):
        left = _eval_numeric_ast(node.left)
        right = _eval_numeric_ast(node.right)
        if left is None or right is None:
            return None
        try:
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return None if right == 0 else left / right
            if isinstance(node.op, ast.FloorDiv):
                return None if right == 0 else left // right
            if isinstance(node.op, ast.Pow):
                if abs(right) > 100:
                    return None
                return float(left ** right)
        except (OverflowError, ZeroDivisionError, ValueError):
            return None
    return None


def _fmt_num(val: float, node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return str(node.value)
    if val.is_integer() and abs(val) < 1e15:
        return str(int(val))
    return repr(val)


def _extract_ast_facts(raw: bytes | None) -> dict[str, Any]:
    """Parse verify/*.py using Python's AST to capture constants, dicts, bools, sweeps, returns, and asserts."""
    if not raw:
        return {
            'parsed': True,
            'scalars': {},
            'sweeps': {},
            'returns': {},
            'assert_count': 0,
            'trivial_true_asserts': 0,
            'pass_literals': 0,
            'corner_counts': {},
            'lines': [],
        }
    text = raw.decode('utf-8', errors='replace')
    lines = text.splitlines()
    corner_counts: dict[str, int] = {}
    scalars: dict[str, tuple[str, int]] = {}  # key -> (typed_val, lineno)
    sweeps: dict[str, tuple[str, list[Any], int]] = {}  # key -> ('num'|'str', sorted_vals, lineno)
    returns: dict[str, list[tuple[str, int]]] = {}  # fn_name -> [(expr_kind, lineno)]
    assert_count = 0
    trivial_true_asserts = 0
    pass_literals = 0

    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {
            'parsed': False,
            'scalars': {},
            'sweeps': {},
            'returns': {},
            'assert_count': 0,
            'trivial_true_asserts': 0,
            'pass_literals': 0,
            'corner_counts': {},
            'lines': lines,
        }

    def _record_value(full_name: str, val_node: ast.AST, lineno: int) -> None:
        if isinstance(val_node, ast.Constant) and type(val_node.value) is bool:
            scalars[full_name] = (f'bool:{val_node.value}', lineno)
            return
        num_val = _eval_numeric_ast(val_node)
        if num_val is not None:
            scalars[full_name] = (f'num:{_fmt_num(num_val, val_node)}', lineno)
            return
        if isinstance(val_node, ast.Constant) and isinstance(val_node.value, str):
            s = val_node.value.strip()
            if s and len(s) <= 120:
                scalars[full_name] = (f'str:{s}', lineno)
            return
        if isinstance(val_node, ast.Dict):
            for k_node, v_node in zip(val_node.keys, val_node.values):
                if isinstance(k_node, ast.Constant) and isinstance(k_node.value, (str, int)):
                    k_lbl = str(k_node.value)
                    _record_value(f'{full_name}[{k_lbl}]', v_node, getattr(v_node, 'lineno', lineno))
            return
        if isinstance(val_node, (ast.List, ast.Tuple, ast.Set)) and val_node.elts:
            nums: list[float] = []
            strs: list[str] = []
            for el in val_node.elts:
                nv = _eval_numeric_ast(el)
                if nv is not None:
                    nums.append(nv)
                elif isinstance(el, ast.Constant) and isinstance(el.value, str):
                    strs.append(el.value)
            if len(nums) == len(val_node.elts):
                sweeps[full_name] = ('num', sorted(nums), lineno)
            elif len(strs) == len(val_node.elts):
                sweeps[full_name] = ('str', sorted(set(strs)), lineno)

    bound: set[str] = set()
    writes: set[int] = set()

    def _binding(key: str, stmt: ast.Assign | ast.AnnAssign) -> None:
        prefix = lines[stmt.lineno - 1].encode()[:stmt.col_offset]
        if prefix.strip() or key in bound or '[' in key or (isinstance(stmt, ast.Assign) and len(stmt.targets) != 1):
            # Changing an existing value is not a declaration of a new constraint.
            writes.update(range(stmt.lineno, (stmt.end_lineno or stmt.lineno) + 1))
        bound.add(key)
        if stmt.value is not None:
            _record_value(key, stmt.value, stmt.lineno)

    def _walk_body(stmts: list[ast.stmt], scope: str) -> None:
        nonlocal assert_count, trivial_true_asserts, pass_literals
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sub_scope = f'{scope}.{stmt.name}' if scope else stmt.name
                bound.update(f'{sub_scope}.{arg.arg}' for arg in ast.iter_child_nodes(stmt.args) if isinstance(arg, ast.arg))
                _walk_body(stmt.body, sub_scope)
            elif isinstance(stmt, ast.ClassDef):
                sub_scope = f'{scope}.{stmt.name}' if scope else stmt.name
                _walk_body(stmt.body, sub_scope)
            elif isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        key = f'{scope}.{tgt.id}' if scope else tgt.id
                        _binding(key, stmt)
                    elif isinstance(tgt, ast.Subscript) and isinstance(tgt.value, ast.Name):
                        sl = tgt.slice
                        if isinstance(sl, ast.Constant) and isinstance(sl.value, (str, int)):
                            key = f'{scope}.{tgt.value.id}[{sl.value}]' if scope else f'{tgt.value.id}[{sl.value}]'
                            _binding(key, stmt)
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None and isinstance(stmt.target, ast.Name):
                key = f'{scope}.{stmt.target.id}' if scope else stmt.target.id
                _binding(key, stmt)
            elif isinstance(stmt, ast.Return):
                fn_key = scope or '<module>'
                if stmt.value is None:
                    kind = 'none'
                elif isinstance(stmt.value, ast.Constant) and stmt.value.value is True:
                    kind = 'const_true'
                elif isinstance(stmt.value, ast.Constant) and stmt.value.value == 'Pass':
                    kind = 'const_pass'
                elif isinstance(stmt.value, ast.Constant) and stmt.value.value is False:
                    kind = 'const_false'
                else:
                    kind = 'expr'
                returns.setdefault(fn_key, []).append((kind, stmt.lineno))
            elif isinstance(stmt, ast.Assert):
                assert_count += 1
                if isinstance(stmt.test, ast.Constant) and stmt.test.value is True:
                    trivial_true_asserts += 1
            else:
                for child_attr in ('body', 'orelse', 'finalbody'):
                    child_list = getattr(stmt, child_attr, None)
                    if isinstance(child_list, list):
                        _walk_body(child_list, scope)
                handlers = getattr(stmt, 'handlers', None)
                if isinstance(handlers, list):
                    for h in handlers:
                        _walk_body(h.body, scope)

    _walk_body(tree.body, '')

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val_s = node.value
            if val_s == 'Pass':
                pass_literals += 1
            for tok in _TOKEN_RE.findall(val_s):
                tl = tok.lower()
                if tl in _CORNER_TOKENS_WORST or tl in _CORNER_TOKENS_TYP:
                    corner_counts[tl] = corner_counts.get(tl, 0) + 1

    functions: dict[str, tuple[int, int]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_ln = getattr(node, 'end_lineno', None) or node.lineno
            functions[node.name] = (node.lineno, end_ln)

    return {
        'parsed': True,
        'writes': writes,
        'names': {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)},
        'scalars': scalars,
        'sweeps': sweeps,
        'returns': returns,
        'functions': functions,
        'assert_count': assert_count,
        'trivial_true_asserts': trivial_true_asserts,
        'pass_literals': pass_literals,
        'corner_counts': corner_counts,
        'lines': lines,
    }


def _line_diff_unclassified(
    vpath: str,
    base_lines: list[str],
    head_lines: list[str],
    base_covered: set[int],
    head_covered: set[int],
    before_sha: str,
    after_sha: str,
) -> list[dict[str, Any]]:
    """Surface changed non-comment lines in verify/*.py not already explained by an AST finding.

    RB1-10: Uses multiset (Counter) comparison so deleting one duplicate copy of a guard line
    cannot hide behind another identical line elsewhere in the file.
    """
    def code_lines(lines: list[str]) -> list[str]:
        # AST columns are byte offsets. Only strip comments outside string literals.
        literals: dict[int, int] = {}
        try:
            tree = ast.parse('\n'.join(lines))
        except SyntaxError:
            return lines.copy()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Constant, ast.JoinedStr)) and node.end_lineno:
                for line in range(node.lineno, node.end_lineno):
                    literals[line] = len(lines[line - 1].encode())
                literals[node.end_lineno] = max(literals.get(node.end_lineno, 0), node.end_col_offset or 0)
        result = []
        for line, value in enumerate(lines, 1):
            raw = value.encode()
            pos = raw.find(b'#', literals.get(line, 0))
            result.append((raw if pos < 0 else raw[:pos]).decode().strip())
        return result

    b_norm = code_lines(base_lines)
    h_norm = code_lines(head_lines)
    b_counts = Counter(x for x in b_norm if x)
    h_counts = Counter(x for x in h_norm if x)
    # Ignore shifts from added/deleted lines, but keep relative order and indentation
    # of unchanged statements even alongside separately classified limit edits.
    stable = {line for line, count in b_counts.items() if count == h_counts[line]}

    def retained(lines: list[str], normalized: list[str]) -> list[tuple[int, str]]:
        return [(len(raw) - len(raw.lstrip()), code) for raw, code in zip(lines, normalized) if code in stable]

    if base_lines != head_lines and (b_counts == h_counts or retained(base_lines, b_norm) != retained(head_lines, h_norm)):
        try:
            old = ast.dump(ast.parse('\n'.join(base_lines)))
            new = ast.dump(ast.parse('\n'.join(head_lines)))
        except SyntaxError:
            old, new = '\n'.join(base_lines), '\n'.join(head_lines)
        if old != new:
            return [{'file': vpath, 'line': 1, 'before': before_sha, 'after': after_sha}]
    # A classified addition cannot explain a deletion at the same position, or
    # cancel the same text in a different scope. Keep compound statements visible.
    for normalized, covered in ((b_norm, base_covered), (h_norm, head_covered)):
        for line in covered:
            if ';' not in normalized[line - 1]:
                normalized[line - 1] = ''
    b_counts = Counter(x for x in b_norm if x)
    h_counts = Counter(x for x in h_norm if x)
    removed_deficit = b_counts - h_counts
    added_surplus = h_counts - b_counts
    unclassified: list[dict[str, Any]] = []

    max_len = max(len(base_lines), len(head_lines))
    for idx in range(max_len):
        lineno = idx + 1
        bl = b_norm[idx] if idx < len(b_norm) else ''
        hl = h_norm[idx] if idx < len(h_norm) else ''
        if bl == hl:
            continue
        if not bl and not hl:
            continue
        # Only skip pure line shifts when neither the old nor new normalized line changed multiplicity
        bl_shifted = (not bl) or (bl not in removed_deficit)
        hl_shifted = (not hl) or (hl not in added_surplus)
        if bl_shifted and hl_shifted:
            continue
        if bl and bl in removed_deficit:
            removed_deficit[bl] -= 1
            if removed_deficit[bl] <= 0:
                del removed_deficit[bl]
        if hl and hl in added_surplus:
            added_surplus[hl] -= 1
            if added_surplus[hl] <= 0:
                del added_surplus[hl]
        unclassified.append({
            'file': vpath,
            'line': lineno,
            'before': (base_lines[idx].strip() if idx < len(base_lines) else '<absent>'),
            'after': (head_lines[idx].strip() if idx < len(head_lines) else '<removed>'),
        })
    return unclassified


def compute_pre_hg1_condition_diff(
    base_files: dict[str, bytes],
    head_files: dict[str, bytes],
    *,
    base_revision: str = '',
    head_revision: str = '',
    full: bool = False,
    parse_budget: Callable[[bytes], Any] | None = None,
) -> dict[str, Any]:
    """Mechanically diff Pre-HG1 governance and verify conditions between two committed snapshots."""
    # B-2 / K-05: Track ALL files under governance/ and verify/ (including verify/fixtures/ and non-.py files).
    tracked_keys = sorted(
        k for k in (set(base_files.keys()) | set(head_files.keys()))
        if k.startswith(_TRACKED_PREFIXES)
    )
    changed_files = [k for k in tracked_keys if base_files.get(k) != head_files.get(k)]

    relaxations: list[dict[str, Any]] = []
    tightenings: list[dict[str, Any]] = []
    needs_review: list[dict[str, Any]] = []
    other_changes: list[dict[str, Any]] = []
    unclassified_changes: list[dict[str, Any]] = []

    def _item_id(file_path: str, kind: str, target: str, before: str, after: str) -> str:
        raw = f'{file_path}|{kind}|{target}|{before}|{after}'.encode('utf-8')
        return hashlib.sha256(raw).hexdigest()[:16]

    def _add(
        bucket: list[dict[str, Any]],
        file_path: str,
        kind: str,
        target: str,
        before: str,
        after: str,
        detail: str,
        line: int | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            'id': _item_id(file_path, kind, target, before, after),
            'file': file_path,
            'kind': kind,
            'target': target,
            'before': before,
            'after': after,
            'detail': detail,
        }
        if line is not None:
            entry['line'] = line
        bucket.append(entry)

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
                    # J-06: Unknown direction on Must bound -> treat fail-closed as relaxation!
                    _add(relaxations, 'governance/contract.json', 'must_bound_unverified_change', k, m_base[k], m_head[k], f'Must bound {k} changed with unverified direction ({m_base[k]} -> {m_head[k]})')

    # 2. governance/budget.yaml
    b_base = _budget_fields(base_files.get('governance/budget.yaml'), parse_budget)
    b_head = _budget_fields(head_files.get('governance/budget.yaml'), parse_budget)
    global_min = 'reserve_policy.min_reserve_permille'
    for fields in (b_base, b_head):
        fields.setdefault(global_min, DEFAULT_MIN_RESERVE_PERMILLE)
        for key in set(b_base) | set(b_head):
            if key.startswith('reserve_policy.per_axis_min_reserve_permille.'):
                fields.setdefault(key, fields[global_min])
            if key.startswith('reserve_policy.fixed_committed.') and key.endswith('.amount'):
                fields.setdefault(key, 0)
    for k in sorted(set(b_base) | set(b_head)):
        if k in b_base and k not in b_head:
            _add(relaxations if k.startswith(('total.', 'reserve.')) else other_changes, 'governance/budget.yaml', 'budget_key_removed', k, str(b_base[k]), '<removed>', f'Budget entry {k} removed')
        elif k not in b_base and k in b_head:
            _add(other_changes, 'governance/budget.yaml', 'budget_key_added', k, '<absent>', str(b_head[k]), f'Budget entry {k} added')
        elif b_base[k] != b_head[k]:
            old_v, new_v = b_base[k], b_head[k]
            if k.startswith(('total.', 'allocations.', 'reserve_policy.fixed_committed.')):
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
        # RB1-06: Diff ALL compute_budget keys including pre_hg1_max_cpu_minutes, max_tokens, billing_mode, and removals.
        _cb_numeric_keys = (
            'hard_cap_usd_cents', 'max_cpu_minutes', 'pre_hg1_max_cpu_minutes',
            'max_tokens', 'stop_pct', 'warn_pct', 'reserve_pct',
        )
        for ck in sorted(set(cb_base) | set(cb_head)):
            if ck in cb_base and ck not in cb_head:
                _add(relaxations, 'governance/plan.json', f'compute_budget_{ck}_removed', f'compute_budget.{ck}', str(cb_base[ck]), '<removed>', f'compute_budget.{ck} removed (fail-closed relaxation)')
            elif ck not in cb_base and ck in cb_head:
                # RB2-01: Adding pre_hg1_max_cpu_minutes above implicit default max(15, max_cpu//10)
                # or adding billing_mode=subscription/included (implicit base is metered) is a relaxation!
                if ck == 'pre_hg1_max_cpu_minutes' and type(cb_head[ck]) is int:
                    base_max_cpu = int(cb_base['max_cpu_minutes']) if type(cb_base.get('max_cpu_minutes')) is int else 60
                    implicit_default = max(15, base_max_cpu // 10)
                    bkt = relaxations if int(cb_head[ck]) > implicit_default else tightenings
                elif ck == 'billing_mode' and str(cb_head[ck]) in ('subscription', 'included'):
                    bkt = relaxations
                else:
                    bkt = needs_review
                _add(bkt, 'governance/plan.json', f'compute_budget_{ck}_added', f'compute_budget.{ck}', '<absent>', str(cb_head[ck]), f'compute_budget.{ck} added ({cb_head[ck]})')
            elif cb_base[ck] != cb_head[ck]:
                if ck == 'billing_mode':
                    bm_old, bm_new = str(cb_base[ck]), str(cb_head[ck])
                    bkt = relaxations if (bm_old == 'metered' and bm_new in ('subscription', 'included')) else needs_review
                    _add(bkt, 'governance/plan.json', 'compute_budget_billing_mode', 'compute_budget.billing_mode', bm_old, bm_new, f'compute_budget.billing_mode changed ({bm_old} -> {bm_new})')
                elif ck in _cb_numeric_keys and type(cb_base[ck]) is int and type(cb_head[ck]) is int:
                    ov, nv = int(cb_base[ck]), int(cb_head[ck])
                    relaxed = (nv < ov) if ck == 'reserve_pct' else (nv > ov)
                    bucket = relaxations if relaxed else tightenings
                    _add(bucket, 'governance/plan.json', f'compute_budget_{ck}', f'compute_budget.{ck}', str(ov), str(nv), f'compute_budget.{ck} changed ({ov} -> {nv})')
                else:
                    _add(relaxations, 'governance/plan.json', f'compute_budget_{ck}', f'compute_budget.{ck}', str(cb_base[ck]), str(cb_head[ck]), f'compute_budget.{ck} changed ({cb_base[ck]} -> {cb_head[ck]})')

        # B-2 / K-32 + RB1-07: Compare ALL remaining plan.json fields; classify security-sensitive
        # weakenings (tolerances, max_oracle_amendments, check_stages, check_tiers, waived_stages, timeouts)
        # as relaxations so --fail-on-relaxation and Pi guard catch them fail-closed.
        _TIER_RANK = {'T0': 0, 'T1': 1, 'T2': 2}
        _TOP_STAGES_SET = frozenset(TOP_REQUIRED_STAGES)

        def _is_sensitive_plan_relaxation(path: str, old_val: Any, new_val: Any) -> bool:
            if path == 'integration_gate.pre_hg1_control_mode':
                return new_val == 'negative_only' and old_val != 'negative_only'
            if path == 'abort_policy.stagnation_limit' or (path.startswith('subagent_tasks.') and path.endswith('.max_attempts')):
                return type(old_val) is int and type(new_val) is int and new_val > old_val
            if path.startswith('measurement_tolerances'):
                return (type(new_val) is int and (type(old_val) is not int or new_val > old_val))
            if path == 'max_oracle_amendments':
                return type(new_val) is int and (type(old_val) is not int or new_val > old_val)
            if '.waived_stages' in path or path.endswith('waived_stages'):
                return True
            if '.check_stages.' in path:
                return str(old_val) in _TOP_STAGES_SET and str(new_val) not in _TOP_STAGES_SET
            if '.check_tiers.' in path:
                return _TIER_RANK.get(str(new_val), 0) < _TIER_RANK.get(str(old_val), 0)
            if path.startswith('timeouts.') and type(old_val) is int and type(new_val) is int:
                return new_val > old_val
            return False

        def _diff_plan_misc(prefix: str, old_obj: Any, new_obj: Any) -> None:
            if old_obj == new_obj:
                return
            # Compare per-check guarantees even if the entire optional mapping disappeared.
            if prefix.endswith(('.check_stages', '.check_tiers')) and new_obj is None:
                new_obj = {}
            if isinstance(old_obj, dict) and isinstance(new_obj, dict):
                if prefix == 'integration_gate':
                    old_obj = {'pre_hg1_control_mode': 'full', **old_obj}
                    new_obj = {'pre_hg1_control_mode': 'full', **new_obj}
                for key in sorted(set(old_obj) | set(new_obj)):
                    sub_path = f'{prefix}.{key}' if prefix else str(key)
                    if key not in old_obj:
                        bkt = relaxations if (key == 'waived_stages' or _is_sensitive_plan_relaxation(sub_path, None, new_obj[key])) else needs_review
                        _add(bkt, 'governance/plan.json', 'plan_field_added', sub_path, '<absent>', str(new_obj[key]), f'plan.json field {sub_path} added')
                    elif key not in new_obj:
                        if (prefix == 'integration_gate' and key == 'pre_hg1_negative_only_reason'
                                and new_obj['pre_hg1_control_mode'] == 'full'):
                            _add(needs_review, 'governance/plan.json', 'plan_field_removed', sub_path,
                                 str(old_obj[key]), '<removed>', 'Deferral rationale removed on full verification')
                            continue
                        if key in ('check_tiers', 'check_stages') and isinstance(old_obj[key], dict):
                            _diff_plan_misc(sub_path, old_obj[key], {})
                            continue
                        bkt = relaxations if (prefix in ('', 'integration_gate', 'timeouts')
                                              or _is_sensitive_plan_relaxation(sub_path, old_obj[key], None)) else needs_review
                        _add(bkt, 'governance/plan.json', 'plan_field_removed', sub_path, str(old_obj[key]), '<removed>', f'plan.json field {sub_path} removed')
                    else:
                        _diff_plan_misc(sub_path, old_obj[key], new_obj[key])
                return
            if isinstance(old_obj, list) and isinstance(new_obj, list) and all(isinstance(x, str) for x in old_obj + new_obj):
                sb, sh = set(old_obj), set(new_obj)
                for removed in sorted(sb - sh):
                    _add(relaxations, 'governance/plan.json', 'plan_list_entry_removed', prefix, removed, '<removed>', f'plan.json {prefix} removed {removed!r}')
                for added in sorted(sh - sb):
                    _add(tightenings if prefix.endswith(('required_checks', 'corners')) else needs_review, 'governance/plan.json', 'plan_list_entry_added', prefix, '<absent>', added, f'plan.json {prefix} added {added!r}')
                return
            bkt = relaxations if _is_sensitive_plan_relaxation(prefix, old_obj, new_obj) else needs_review
            _add(bkt, 'governance/plan.json', 'plan_field_changed', prefix, str(old_obj), str(new_obj), f'plan.json field {prefix} changed ({old_obj!r} -> {new_obj!r})')

        def required_plots(doc):
            raw = doc.get('signoff_plot_plan')
            entries = raw.get('plots') if isinstance(raw, dict) else None
            return {x['id']: x for x in entries if isinstance(x, dict) and isinstance(x.get('id'), str) and x.get('required') is True} if isinstance(entries, list) else {}
        from .canonical import digest as plot_digest
        new_plots = required_plots(p_head)
        for pid, orig in required_plots(p_base).items():
            now = new_plots.get(pid)
            if plot_digest(orig) != plot_digest(now):
                _add(relaxations, 'governance/plan.json', 'required_plot_changed', 'signoff_plot_plan.' + pid,
                     plot_digest(orig), plot_digest(now) if now else '<removed>', 'Required signoff plot changed or removed')
        for top_key in sorted((set(p_base) | set(p_head)) - {'atomic_gates', 'compute_budget'}):
            if p_base.get(top_key) != p_head.get(top_key):
                if top_key in p_base and top_key not in p_head:
                    bkt = relaxations if top_key in ('integration_gate', 'timeouts', 'abort_policy') else needs_review
                    _add(bkt, 'governance/plan.json', 'plan_section_removed', top_key, str(p_base[top_key]), '<removed>', f'plan.json section {top_key} removed')
                elif top_key not in p_base and top_key in p_head:
                    bkt = relaxations if top_key in ('measurement_tolerances', 'max_oracle_amendments') else needs_review
                    _add(bkt, 'governance/plan.json', 'plan_section_added', top_key, '<absent>', str(p_head[top_key]), f'plan.json section {top_key} added')
                else:
                    _diff_plan_misc(top_key, p_base[top_key], p_head[top_key])

        # Also check extra keys inside atomic_gates.<wid> (e.g., check_stages, oracle_cmd, expected_fail_checks)
        for wid in sorted(set(ag_base) & set(ag_head)):
            raw_gb = ag_base.get(wid)
            raw_gh = ag_head.get(wid)
            gb_d: dict[str, Any] = raw_gb if isinstance(raw_gb, dict) else {}
            gh_d: dict[str, Any] = raw_gh if isinstance(raw_gh, dict) else {}
            handled_ag = {'corners', 'required_checks', 'budget_axes', 'pre_hg1_control_mode'}
            for extra_k in sorted((set(gb_d) | set(gh_d)) - handled_ag):
                if gb_d.get(extra_k) != gh_d.get(extra_k):
                    _diff_plan_misc(f'atomic_gates.{wid}.{extra_k}', gb_d.get(extra_k), gh_d.get(extra_k))

    # 4. verify/*.py (True Python AST diff — catches all 15 J-06 classes fail-closed!)
    verify_py_files = sorted(k for k in changed_files if k.startswith('verify/') and k.endswith('.py'))
    for vpath in verify_py_files:
        if vpath not in head_files:
            _add(relaxations, vpath, 'verify_file_removed', vpath, hashlib.sha256(base_files[vpath]).hexdigest(),
                 '<removed>', f'Verification file {vpath} was deleted ({len(base_files[vpath])} bytes)')
            continue
        try:
            base_files.get(vpath, b'').decode('utf-8')
            head_files[vpath].decode('utf-8')
        except UnicodeDecodeError:
            _add(relaxations, vpath, 'verify_unclassified_code_change', vpath,
                 hashlib.sha256(base_files[vpath]).hexdigest() if vpath in base_files else '<absent>',
                 hashlib.sha256(head_files[vpath]).hexdigest(), 'Source cannot be compared as UTF-8')
            continue
        before_sha = hashlib.sha256(base_files[vpath]).hexdigest() if vpath in base_files else '<absent>'
        after_sha = hashlib.sha256(head_files[vpath]).hexdigest()
        fb = _extract_ast_facts(base_files.get(vpath))
        fh = _extract_ast_facts(head_files.get(vpath))
        base_covered: set[int] = set()
        head_covered: set[int] = set()

        if not fh['parsed']:
            _add(relaxations, vpath, 'verify_syntax_error', vpath, 'valid python', 'syntax error', f'{vpath} failed Python AST parsing')
            continue

        # 4a. Scalar constants, expressions, booleans, dict bounds
        sc_b: dict[str, tuple[str, int]] = fb['scalars']
        sc_h: dict[str, tuple[str, int]] = fh['scalars']
        for name in sorted(set(sc_b) | set(sc_h)):
            if name in sc_b and name not in sc_h:
                bval, bline = sc_b[name]
                base_covered.add(bline)
                _add(
                    relaxations,
                    vpath,
                    'verify_constant_removed',
                    name,
                    bval.split(':', 1)[-1],
                    '<removed>',
                    f'Verification binding {name}={bval.split(":", 1)[-1]} was removed from {vpath}',
                    line=bline,
                )
            elif name not in sc_b and name in sc_h:
                hval, hline = sc_h[name]
                if hline in fh['writes'] or name.rsplit('.', 1)[-1].split('[')[0] in fb.get('names', set()):
                    continue
                head_covered.add(hline)
                _add(
                    tightenings,
                    vpath,
                    'verify_constant_added',
                    name,
                    '<absent>',
                    hval.split(':', 1)[-1],
                    f'Verification binding {name}={hval.split(":", 1)[-1]} added in {vpath}',
                    line=hline,
                )
            else:
                bval, bline = sc_b[name]
                hval, hline = sc_h[name]
                if bval == hval:
                    continue
                base_covered.add(bline)
                head_covered.add(hline)
                b_kind, b_body = bval.split(':', 1)
                h_kind, h_body = hval.split(':', 1)
                low_name = name.lower()

                if b_kind == 'bool' and h_kind == 'bool':
                    # B-2 / K-02: Assigning True to a check/predicate variable is ALWAYS relaxation.
                    # Only explicit config enforcement flags (require_*, enforce_*, strict_*) False->True
                    # or permissive flags (allow_*, skip_*, ...) True->False count as tightening.
                    is_permissive = any(h in low_name for h in _PERMISSIVE_BOOL_HINTS)
                    is_predicate = any(
                        p in _PREDICATE_RESULT_BOOL_HINTS
                        for p in re.split(r'[._\[\]-]+', low_name)
                    )
                    is_strict_flag = (not is_predicate) and any(
                        low_name.startswith(h) or f'.{h}' in low_name for h in _STRICT_BOOL_HINTS
                    )
                    if is_permissive and b_body == 'True' and h_body == 'False':
                        _add(tightenings, vpath, 'verify_bool_tightened', name, b_body, h_body, f'Permissive flag {name} tightened ({b_body} -> {h_body})', line=hline)
                    elif is_strict_flag and b_body == 'False' and h_body == 'True':
                        _add(tightenings, vpath, 'verify_bool_tightened', name, b_body, h_body, f'Strict flag {name} enabled ({b_body} -> {h_body})', line=hline)
                    else:
                        _add(relaxations, vpath, 'verify_bool_relaxed', name, b_body, h_body, f'Verification boolean {name} changed ({b_body} -> {h_body}) — fail-closed relaxation', line=hline)
                elif b_kind == 'num' and h_kind == 'num':
                    cmp = _compare_numeric_str(b_body, h_body)
                    direction = _classify_bound_direction(name)
                    if (direction == 'lower_is_stricter' and cmp > 0) or (direction == 'higher_is_stricter' and cmp < 0):
                        _add(relaxations, vpath, 'verify_constant_relaxed', name, b_body, h_body, f'Verification constant {name} relaxed ({b_body} -> {h_body})', line=hline)
                    elif (direction == 'lower_is_stricter' and cmp < 0) or (direction == 'higher_is_stricter' and cmp > 0):
                        _add(tightenings, vpath, 'verify_constant_tightened', name, b_body, h_body, f'Verification constant {name} tightened ({b_body} -> {h_body})', line=hline)
                    else:
                        # J-06: Any constant whose strictness direction is unknown (e.g. R_VDD, PACKET_LEN, THERMAL_DRIFT)
                        # MUST halt fail-closed rather than passing silently in other_changes!
                        _add(
                            relaxations,
                            vpath,
                            'verify_constant_unverified_change',
                            name,
                            b_body,
                            h_body,
                            f'Verification constant {name} changed ({b_body} -> {h_body}) with unverified strictness direction',
                            line=hline,
                        )
                elif b_kind == 'str' and h_kind == 'str':
                    if b_body.lower() in _CORNER_TOKENS_WORST and h_body.lower() in _CORNER_TOKENS_TYP:
                        _add(relaxations, vpath, 'corner_relaxed_to_typical', name, b_body, h_body, f'Corner constant {name} relaxed from worst-case {b_body!r} to typical {h_body!r}', line=hline)
                    elif b_body.lower() in _CORNER_TOKENS_TYP and h_body.lower() in _CORNER_TOKENS_WORST:
                        _add(tightenings, vpath, 'corner_tightened', name, b_body, h_body, f'Corner constant {name} tightened ({b_body!r} -> {h_body!r})', line=hline)
                    else:
                        _add(relaxations, vpath, 'verify_string_unverified_change', name, b_body, h_body, f'Verification string {name} changed ({b_body!r} -> {h_body!r})', line=hline)
                else:
                    _add(relaxations, vpath, 'verify_type_changed', name, bval, hval, f'Verification binding {name} changed type/value ({bval} -> {hval})', line=hline)

        # 4b. Sweep / temperature / corner lists & tuples (e.g. [-40, 27, 125] -> [27])
        sw_b: dict[str, tuple[str, list[Any], int]] = fb['sweeps']
        sw_h: dict[str, tuple[str, list[Any], int]] = fh['sweeps']
        for name in sorted(set(sw_b) | set(sw_h)):
            if name in sw_b and name not in sw_h:
                _, b_vals, bline = sw_b[name]
                base_covered.add(bline)
                _add(relaxations, vpath, 'verify_sweep_removed', name, str(b_vals), '<removed>', f'Sweep/corner list {name} removed from {vpath}', line=bline)
            elif name not in sw_b and name in sw_h:
                _, h_vals, hline = sw_h[name]
                if hline in fh['writes'] or name.rsplit('.', 1)[-1].split('[')[0] in fb.get('names', set()):
                    continue
                head_covered.add(hline)
                _add(tightenings, vpath, 'verify_sweep_added', name, '<absent>', str(h_vals), f'Sweep/corner list {name} added in {vpath}', line=hline)
            else:
                b_kind, b_vals, bline = sw_b[name]
                h_kind, h_vals, hline = sw_h[name]
                if b_kind == h_kind and b_vals == h_vals:
                    continue
                base_covered.add(bline)
                head_covered.add(hline)
                if b_kind == 'num' and h_kind == 'num':
                    # Strictly expanded numeric sweep (covers >= old range and >= old points) = tightening; otherwise relaxation!
                    old_set = set(b_vals)
                    new_set = set(h_vals)
                    if old_set.issubset(new_set) and len(new_set) > len(old_set):
                        _add(tightenings, vpath, 'verify_sweep_expanded', name, str(b_vals), str(h_vals), f'Numeric sweep {name} expanded ({b_vals} -> {h_vals})', line=hline)
                    else:
                        _add(relaxations, vpath, 'verify_sweep_narrowed', name, str(b_vals), str(h_vals), f'Numeric/temperature sweep {name} narrowed or altered ({b_vals} -> {h_vals})', line=hline)
                elif b_kind == 'str' and h_kind == 'str':
                    old_set = set(b_vals)
                    new_set = set(h_vals)
                    if old_set.issubset(new_set) and len(new_set) > len(old_set):
                        _add(tightenings, vpath, 'verify_corner_list_expanded', name, str(b_vals), str(h_vals), f'Corner/check list {name} expanded', line=hline)
                    else:
                        _add(relaxations, vpath, 'verify_corner_list_shrunk', name, str(b_vals), str(h_vals), f'Corner/check list {name} shrunk or altered ({sorted(old_set - new_set)})', line=hline)
                else:
                    _add(relaxations, vpath, 'verify_sweep_changed', name, str(b_vals), str(h_vals), f'Sweep list {name} altered', line=hline)

        # 4c. Predicate / return trivializations (`return expr` -> `return True` / `return 'Pass'`) & assert drops
        ret_b: dict[str, list[tuple[str, int]]] = fb['returns']
        ret_h: dict[str, list[tuple[str, int]]] = fh['returns']
        for fn_name in sorted(set(ret_b) & set(ret_h)):
            b_true_cnt = sum(1 for k, _ in ret_b[fn_name] if k in ('const_true', 'const_pass'))
            h_true_items = [(k, ln) for k, ln in ret_h[fn_name] if k in ('const_true', 'const_pass')]
            if len(h_true_items) > b_true_cnt:
                ln = h_true_items[0][1]
                # A return expression cannot account for its enclosing inline if/else guard.
                for facts, covered in ((fb, base_covered), (fh, head_covered)):
                    covered.update(line for _, line in facts['returns'][fn_name]
                                   if facts['lines'][line - 1].lstrip().startswith('return'))
                _add(
                    relaxations,
                    vpath,
                    'predicate_replaced_with_true',
                    f'{fn_name}.return',
                    before_sha, after_sha,
                    f'Function {fn_name} in {vpath} replaced predicate with constant True/Pass (line {ln}, {b_true_cnt} -> {len(h_true_items)})',
                    line=ln,
                )
        if fh['assert_count'] < fb['assert_count'] or fh['trivial_true_asserts'] > fb['trivial_true_asserts']:
            _add(
                relaxations,
                vpath,
                'assertion_removed_or_trivialized',
                f'{vpath}.assert',
                before_sha, after_sha,
                f'Assertion count decreased or trivialized in {vpath} ({fb["assert_count"]} -> {fh["assert_count"]})',
            )

        # 4d. Worst-case corner tokens reduced anywhere in string literals
        tok_b: dict[str, int] = fb['corner_counts']
        tok_h: dict[str, int] = fh['corner_counts']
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

        # 4d-bis. B-2 / K-24: Newly added non-trivial helper/check functions are tightenings/needs_review,
        # not relaxations (unless they trivially return True/'Pass' without any expression return).
        fn_b: dict[str, tuple[int, int]] = fb.get('functions') or {}
        fn_h: dict[str, tuple[int, int]] = fh.get('functions') or {}
        for fn_name in sorted(set(fn_h) - set(fn_b)):
            start_ln, end_ln = fn_h[fn_name]
            fn_rets = ret_h.get(fn_name) or []
            only_const_pass = bool(fn_rets) and all(k in ('const_true', 'const_pass') for k, _ in fn_rets)
            for ln in range(start_ln, end_ln + 1):
                head_covered.add(ln)
            if only_const_pass:
                _add(
                    relaxations,
                    vpath,
                    'predicate_replaced_with_true',
                    f'{fn_name}.return',
                    before_sha, after_sha,
                    f'Newly added function {fn_name} in {vpath} unconditionally returns True/Pass',
                    line=start_ln,
                )
            else:
                _add(
                    tightenings,
                    vpath,
                    'verify_function_added',
                    fn_name,
                    '<absent>',
                    f'def {fn_name}(...)',
                    f'New verification function {fn_name} added in {vpath}',
                    line=start_ln,
                )

        # 4e. J-06: Surface ANY remaining non-comment code line changes so "not found" != "no change"!
        # Bind permissions to the original bytes. AST dumps are local comparisons only.
        # A classified value cannot explain an enclosing condition or a re-assignment.
        base_covered.difference_update(fb.get('writes', ()))
        head_covered.difference_update(fh.get('writes', ()))
        uncls = _line_diff_unclassified(vpath, fb['lines'], fh['lines'], base_covered, head_covered, before_sha, after_sha)
        if uncls:
            unclassified_changes.extend(uncls)
            line_nums = ', '.join(f'L{u["line"]}' for u in uncls[:8])
            if len(uncls) > 8:
                line_nums += f' (+{len(uncls) - 8})'
            sig_hash = hashlib.sha256(f'{before_sha}:{after_sha}'.encode('ascii')).hexdigest()[:8]
            _add(
                relaxations,
                vpath,
                'verify_unclassified_code_change',
                f'{vpath}#{sig_hash}',
                before_sha, after_sha,
                f'Unclassified verification logic change in {vpath} at {line_nums} (must be reviewed; fail-closed)',
                line=uncls[0]['line'],
            )

    # 5. B-2 / K-05: Non-.py files under verify/ (including verify/fixtures/*)
    verify_other_files = sorted(k for k in changed_files if k.startswith('verify/') and not k.endswith('.py'))
    for vpath in verify_other_files:
        in_base = vpath in base_files
        in_head = vpath in head_files
        is_bad_fixture = '/bad/' in vpath or vpath.endswith('/expected-fail.json')
        if in_base and not in_head:
            _add(
                relaxations,
                vpath,
                'verify_fixture_removed' if vpath.startswith('verify/fixtures/') else 'verify_file_removed',
                vpath,
                hashlib.sha256(base_files[vpath]).hexdigest(),
                '<removed>',
                f'Verification file {vpath} was deleted ({len(base_files[vpath])} bytes)',
            )
        elif not in_base and in_head:
            bkt = tightenings if is_bad_fixture else needs_review
            _add(
                bkt,
                vpath,
                'verify_fixture_added' if vpath.startswith('verify/fixtures/') else 'verify_file_added',
                vpath,
                '<absent>',
                f'{len(head_files[vpath])} bytes',
                f'Verification file {vpath} was added',
            )
        else:
            # RB1-11: Modifying non-.py verification scripts/oracles/testbenches outside good fixtures is fail-closed relaxation!
            is_good_fixture = vpath.startswith('verify/fixtures/') and '/good/' in vpath
            bkt = needs_review if is_good_fixture else relaxations
            _add(
                bkt,
                vpath,
                'verify_bad_fixture_modified' if is_bad_fixture else 'verify_file_modified',
                vpath,
                hashlib.sha256(base_files[vpath]).hexdigest(),
                hashlib.sha256(head_files[vpath]).hexdigest(),
                f'Verification file {vpath} was modified',
            )

    truncated_counts = {
        'relaxations': max(0, len(relaxations) - 64),
        'tightenings': max(0, len(tightenings) - 64),
        'needs_review': max(0, len(needs_review) - 64),
        'other_changes': max(0, len(other_changes) - 64),
        'unclassified_changes': max(0, len(unclassified_changes) - 64),
    }
    if full:
        truncated_counts = dict.fromkeys(truncated_counts, 0)
    total_truncated = sum(truncated_counts.values())
    trunc_note = f' (truncated: +{total_truncated} omitted)' if total_truncated > 0 else ''
    summary = (
        f'{len(relaxations)} relaxation(s), {len(tightenings)} tightening(s), '
        f'{len(needs_review)} needs_review, {len(other_changes)} other change(s), '
        f'{len(unclassified_changes)} unclassified line(s) '
        f'across {len(changed_files)} tracked governance/verify file(s){trunc_note}'
    )
    out: dict[str, Any] = {
        'schema': PRE_HG1_DIFF_SCHEMA,
        'base_revision': base_revision,
        'head_revision': head_revision,
        'changed_files': changed_files,
        'relaxation_detected': len(relaxations) > 0,
        'requires_review': len(relaxations) > 0 or len(needs_review) > 0,
        'relaxation_count': len(relaxations),
        'tightening_count': len(tightenings),
        'needs_review_count': len(needs_review),
        'other_change_count': len(other_changes),
        'unclassified_change_count': len(unclassified_changes),
        'truncated_counts': truncated_counts,
        'relaxations': relaxations,
        'tightenings': tightenings,
        'needs_review': needs_review,
        'other_changes': other_changes,
        'unclassified_changes': unclassified_changes,
        'summary': summary,
    }
    if not full:
        for key in truncated_counts:
            out[key] = [
                {k: v[:240 if k == 'detail' else 160] if k in ('before', 'after', 'detail') else v
                 for k, v in item.items()} for item in out[key][:64]
            ]
    canonical(out)
    return out
