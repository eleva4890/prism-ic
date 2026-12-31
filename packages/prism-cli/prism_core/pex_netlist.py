"""Pure SPICE PEX netlist inspection, topology bug detection, and order-invariant equivalence.

Contains zero I/O, zero floating-point arithmetic, and zero process-specific identifiers.
All parasitic values are parsed as exact reduced integer rationals (numerator, denominator)
and aggregated into exact integers (micro-ohms for resistance, zepto-farads for capacitance).
"""
from collections import Counter, defaultdict
from math import gcd
import re
from typing import Any

from .canonical import canonical, digest

PEX_DIAGNOSTICS_SCHEMA = 'prism.pex-diagnostics/v1'
SPICE_PEX_SUFFIXES = ('.spice', '.sp', '.pex', '.cdl', '.cir')
_NON_SPICE_NETLIST_SUFFIXES = ('.nl.v', '.pnl.v', '.v', '.sv')

_MAX_DIAG_LIST = 32
_MAX_EXPONENT = 100
_MAX_HIERARCHY_DEPTH = 64
_MAX_HIERARCHY_INSTANCES = 10**9
_DEFAULT_ISO_BUDGET = 4096
_MAX_SAFE_INT = 2**53
_UOHM_SCALE = 10**6
_ZF_SCALE = 10**21

_NUM_RE = re.compile(
    r'^([+-]?)(?:([0-9]+)(?:\.([0-9]*))?|\.([0-9]+))(?:[eE]([+-]?[0-9]+))?([a-zA-Z]*)$',
)
_SCALE_PREFIXES = (
    ('meg', 6),
    ('t', 12),
    ('g', 9),
    ('k', 3),
    ('u', -6),
    ('n', -9),
    ('p', -12),
    ('f', -15),
    ('a', -18),
    ('m', -3),
)
_UNIT_WORDS = {'', 'f', 'farad', 'farads', 'ohm', 'ohms', 'm', 'h', 'v', 'a', 's', 'w', 'hz'}
_R_UNITS = {'', 'ohm', 'ohms'}
_C_UNITS = {'', 'f', 'farad', 'farads'}
_SUBSTRATE_NAMES = {'vsubs', 'sub', '$sub', 'sub!', 'vsub', 'gnd', 'gnd!'}
_FORBIDDEN_DOT_CMDS = {
    '.include', '.inc', '.lib', '.endl', '.if', '.elseif', '.else', '.endif',
    '.alter', '.control', '.endc',
}
_ELECTRICAL_DOT_CMDS = {
    '.option', '.options', '.param', '.params', '.model', '.temp',
    '.ic', '.nodeset', '.global_opt', '.scale',
}
_NUMERIC_START_RE = re.compile(r'^[+-]?[0-9.]')
_DEVICE_LETTERS = {'x', 'm', 'q', 'd', 'j', 'n', 'l'}


def is_spice_pex_filename(name: str) -> bool:
    """Return True only for SPICE PEX netlist extensions, never Verilog netlists."""
    if not isinstance(name, str):
        return False
    low = name.rsplit('/', 1)[-1].lower()
    if any(low.endswith(sfx) for sfx in _NON_SPICE_NETLIST_SUFFIXES):
        return False
    return any(low.endswith(sfx) for sfx in SPICE_PEX_SUFFIXES)


def _reduce_rat(num: int, den: int) -> tuple[int, int]:
    if num == 0:
        return (0, 1)
    if den < 0:
        num, den = -num, -den
    g = gcd(abs(num), den)
    return (num // g, den // g)


def _add_rat(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    an, ad = a
    bn, bd = b
    if an == 0:
        return b
    if bn == 0:
        return a
    g = gcd(ad, bd)
    num = an * (bd // g) + bn * (ad // g)
    den = (ad // g) * bd
    return _reduce_rat(num, den)


def _rat_to_scaled_int(rat: tuple[int, int], scale: int) -> int | str:
    num, den = rat
    if num == 0:
        return 0
    val = (num * scale) // den
    return val if abs(val) < _MAX_SAFE_INT else str(val)


def _parse_spice_number(
    token: str,
    *,
    allowed_units: set[str] | None = None,
) -> tuple[tuple[int, int], bool] | None:
    """Parse a SPICE scalar into ((num, den), has_si_suffix) or None if non-numeric.

    When an explicit scientific exponent ([eE]) is present, any trailing unit designator
    contributes exponent 0 so e.g. 1.25e-15F is 1.25e-15, never 1.25e-30.
    """
    m = _NUM_RE.fullmatch(token.strip())
    if not m:
        return None
    sign_str, int_part, frac_part, lead_frac, exp_str, raw_suffix = m.groups()
    if int_part is not None:
        digits = int_part + (frac_part or '')
        frac_len = len(frac_part or '')
    else:
        digits = lead_frac or '0'
        frac_len = len(lead_frac or '')
    suffix = (raw_suffix or '').lower()
    has_si_suffix = False
    if exp_str is not None:
        exp_val = int(exp_str)
        if suffix:
            if allowed_units is not None:
                if suffix not in allowed_units:
                    return None
            elif suffix not in _UNIT_WORDS:
                return None
            has_si_suffix = True
        scale_exp = 0
    else:
        exp_val = 0
        scale_exp = 0
        if suffix:
            units = allowed_units if allowed_units is not None else _UNIT_WORDS
            matched = False
            for prefix, p_exp in _SCALE_PREFIXES:
                if suffix.startswith(prefix):
                    rest = suffix[len(prefix):]
                    if rest in units:
                        scale_exp = p_exp
                        has_si_suffix = True
                        matched = True
                        break
            if not matched:
                if suffix in units:
                    scale_exp = 0
                    has_si_suffix = True
                else:
                    return None
    total_exp = exp_val + scale_exp - frac_len
    if abs(total_exp) > _MAX_EXPONENT:
        return None
    mant = int(digits)
    if sign_str == '-':
        mant = -mant
    if total_exp >= 0:
        rat = (mant * (10**total_exp), 1)
    else:
        rat = _reduce_rat(mant, 10**(-total_exp))
    return (rat, has_si_suffix)


def _rat_key(rat: tuple[int, int]) -> list[str]:
    return [str(rat[0]), str(rat[1])]


def _parse_ohm(token: str) -> tuple[int, int] | None:
    parsed = _parse_spice_number(token, allowed_units=_R_UNITS)
    if parsed is None:
        return None
    rat, _ = parsed
    if rat[0] < 0:
        return None
    return rat


def _parse_farad_zf(token: str) -> tuple[int, int] | None:
    parsed = _parse_spice_number(token, allowed_units=_C_UNITS)
    if parsed is None:
        return None
    rat, _ = parsed
    if rat[0] < 0:
        return None
    return rat


def _canon_param_value(raw_val: str) -> list[Any]:
    val = raw_val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return ['str', val[1:-1]]
    parsed = _parse_spice_number(val)
    if parsed is not None:
        (num, den), _has_si = parsed
        # Unify numeric tag regardless of SI vs scientific notation (RR-18/P1-01): 1u == 1000n == 1e-6.
        return ['num', str(num), str(den)]
    return ['str', val.lower()]


def _strip_inline_comment(line: str) -> str:
    quote: str | None = None
    n = len(line)
    for i, ch in enumerate(line):
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == ';':
            return line[:i]
        elif ch == '$' and i > 0 and line[i - 1].isspace():
            if i + 1 == n or line[i + 1].isspace():
                return line[:i]
    return line


def _tokenize_line(line: str) -> list[str]:
    raw_tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    brace_depth = 0
    for ch in line:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"') and brace_depth == 0:
            quote = ch
            buf.append(ch)
        elif ch == '{':
            brace_depth += 1
            buf.append(ch)
        elif ch == '}' and brace_depth > 0:
            brace_depth -= 1
            buf.append(ch)
        elif ch.isspace() and brace_depth == 0:
            if buf:
                raw_tokens.append(''.join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        raw_tokens.append(''.join(buf))

    # Coalesce whitespace around '=' (e.g. `w = 1u`, `w= 1u`, `w =1u` -> `w=1u`).
    tokens: list[str] = []
    i = 0
    n = len(raw_tokens)
    while i < n:
        tok = raw_tokens[i]
        if tok.endswith('=') and len(tok) > 1 and i + 1 < n and not raw_tokens[i + 1].startswith('='):
            tokens.append(tok + raw_tokens[i + 1])
            i += 2
        elif i + 2 < n and raw_tokens[i + 1] == '=':
            tokens.append(tok + '=' + raw_tokens[i + 2])
            i += 3
        elif i + 1 < n and raw_tokens[i + 1].startswith('=') and len(raw_tokens[i + 1]) > 1 and '=' not in tok:
            tokens.append(tok + raw_tokens[i + 1])
            i += 2
        else:
            tokens.append(tok)
            i += 1
    return tokens


def _logical_lines(text: str) -> list[str]:
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    out: list[str] = []
    for raw in normalized.split('\n'):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith('*'):
            continue
        cleaned = _strip_inline_comment(stripped).strip()
        if not cleaned:
            continue
        if cleaned.startswith('+'):
            cont = cleaned[1:].strip()
            if cont:
                # Never fold continuation lines onto `.end` so post-`.end` content stays visible (P1-02).
                if out and out[-1].lower() != '.end' and not out[-1].lower().startswith('.end '):
                    out[-1] = out[-1] + ' ' + cont
                else:
                    out.append(cont)
        else:
            out.append(cleaned)
    return out


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def ensure(self, key: str) -> str:
        if key not in self.parent:
            self.parent[key] = key
        return key

    def find(self, key: str) -> str:
        if key not in self.parent:
            self.parent[key] = key
            return key
        root = key
        while self.parent[root] != root:
            root = self.parent[root]
        cur = key
        while self.parent[cur] != root:
            nxt = self.parent[cur]
            self.parent[cur] = root
            cur = nxt
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if ra < rb:
            self.parent[rb] = ra
        else:
            self.parent[ra] = rb


_R_VALUE_PARAM_KEYS = {'r', 'res', 'resistance'}
_C_VALUE_PARAM_KEYS = {'c', 'cap', 'capacitance'}
_L_VALUE_PARAM_KEYS = {'l', 'ind', 'inductance'}
_NODE_COND_LHS_RE = re.compile(r'^v\(\s*([^\s().]+)\s*\)$', re.IGNORECASE)


def _unwrap_scalar_token(raw_tok: str) -> tuple[str, bool]:
    """Unwrap balanced outer quotes and braces once to inspect scalar R/C literals (RR-11)."""
    tok = raw_tok.strip()
    wrapped = False
    for _ in range(2):
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
            tok = tok[1:-1].strip()
            wrapped = True
            continue
        if len(tok) >= 2 and tok[0] == '{' and tok[-1] == '}':
            tok = tok[1:-1].strip()
            wrapped = True
            continue
        break
    return tok, wrapped


def _validate_rc_value_token(kind: str, raw_tok: str) -> tuple[bool, str | None]:
    """Validate numeric R/C tokens including quoted/braced forms regardless of card length (RR-11/P1-06)."""
    tok, wrapped = _unwrap_scalar_token(raw_tok)
    if not tok:
        return False, raw_tok
    if not _NUMERIC_START_RE.match(tok):
        if wrapped and any(op in tok for op in ('+', '-', '*', '/', '(', ')')):
            return False, raw_tok
        return True, None
    rat = _parse_ohm(tok) if kind == 'r' else _parse_farad_zf(tok)
    if rat is None:
        return False, raw_tok
    return True, None


def _split_device_tokens(
    tokens: list[str],
    *,
    is_subckt_inst: bool = False,
) -> tuple[list[str], list[tuple[str, Any]], str | None, dict[str, str], list[tuple[str, str]], str | None]:
    """Split device card arguments and reject duplicate params/pins/models (RR-13)."""
    positional: list[str] = []
    params: list[tuple[str, Any]] = []
    raw_params: list[tuple[str, str]] = []
    seen_param_keys: set[str] = set()
    seen_pin_keys: set[str] = set()
    bracket_model: str | None = None
    pin_map: dict[str, str] = {}
    in_pins = False
    for tok in tokens:
        low = tok.lower()
        if is_subckt_inst and low == '$pins':
            in_pins = True
            continue
        if is_subckt_inst and low == 'params:':
            in_pins = False
            continue
        if tok == '/' and is_subckt_inst:
            continue
        if tok.startswith('$[') and tok.endswith(']') and len(tok) > 3:
            if bracket_model is not None:
                return positional, params, bracket_model, pin_map, raw_params, f'duplicate bracket model: {tok}'
            bracket_model = tok[2:-1].lower()
            continue
        if '=' in tok and not (tok.startswith("'") or tok.startswith('"')):
            k, v = tok.split('=', 1)
            key = k.strip().lower()
            val = v.strip()
            if not key or not val:
                return positional, params, bracket_model, pin_map, raw_params, f'malformed parameter: {tok}'
            if in_pins:
                if key in seen_pin_keys:
                    return positional, params, bracket_model, pin_map, raw_params, f'duplicate pin mapping: {key}'
                seen_pin_keys.add(key)
                pin_map[key] = val
            else:
                if key in seen_param_keys:
                    return positional, params, bracket_model, pin_map, raw_params, f'duplicate parameter: {key}'
                seen_param_keys.add(key)
                raw_params.append((key, val))
                params.append((key, _canon_param_value(val)))
            continue
        if in_pins:
            in_pins = False
        positional.append(tok)
    return positional, params, bracket_model, pin_map, raw_params, None


def _parse_device_card(
    tokens: list[str],
) -> tuple[dict[str, Any] | None, str | None]:
    """Parse an intentional device card into (device_dict, error)."""
    if len(tokens) < 3:
        return None, f'short device card: {" ".join(tokens[:4])}'
    name = tokens[0]
    kind = name[0].lower()
    args = tokens[1:]
    positional, params, bracket_model, pin_map, raw_params, split_err = _split_device_tokens(
        args, is_subckt_inst=(kind == 'x'),
    )
    if split_err is not None:
        return None, f'{split_err} on {name}'
    if kind == 'm':
        if len(positional) < 5:
            return None, f'malformed M card: {name}'
        pins = positional[:4]
        model = positional[4].lower()
        for idx, extra in enumerate(positional[5:]):
            params.append((f'__pos{idx}', _canon_param_value(extra)))
    elif kind == 'd':
        if len(positional) < 3:
            return None, f'malformed D card: {name}'
        pins = positional[:2]
        model = positional[2].lower()
        for idx, extra in enumerate(positional[3:]):
            params.append((f'__pos{idx}', _canon_param_value(extra)))
    elif kind == 'j':
        if len(positional) < 4:
            return None, f'malformed J card: {name}'
        pins = positional[:3]
        model = positional[3].lower()
        for idx, extra in enumerate(positional[4:]):
            params.append((f'__pos{idx}', _canon_param_value(extra)))
    elif kind == 'q':
        if len(positional) < 4:
            return None, f'malformed Q card: {name}'
        if len(positional) == 4:
            pins = positional[:3]
            model = positional[3].lower()
        elif len(positional) == 5:
            if _parse_spice_number(positional[4]) is not None:
                pins = positional[:3]
                model = positional[3].lower()
                params.append(('__area', _canon_param_value(positional[4])))
            else:
                pins = positional[:4]
                model = positional[4].lower()
        else:
            pins = positional[:4]
            model = positional[4].lower()
            for idx, extra in enumerate(positional[5:]):
                params.append((f'__pos{idx}', _canon_param_value(extra)))
    elif kind in ('x', 'n'):
        if pin_map:
            pins = [pin_map[k] for k in sorted(pin_map)]
            for k in sorted(pin_map):
                params.append((f'__port:{k}', ['str', k]))
            if not positional:
                return None, f'malformed {kind.upper()} card missing model: {name}'
            model = positional[-1].lower()
            if len(positional) > 1:
                pins = [*positional[:-1], *pins]
        else:
            if len(positional) < 2:
                return None, f'malformed {kind.upper()} card: {name}'
            pins = positional[:-1]
            model = positional[-1].lower()
    elif kind in ('r', 'c', 'l'):
        if len(positional) < 2:
            return None, f'malformed {kind.upper()} card: {name}'
        if kind in ('r', 'c'):
            val_keys = _R_VALUE_PARAM_KEYS if kind == 'r' else _C_VALUE_PARAM_KEYS
            for p_idx, p_tok in enumerate(positional[2:], start=2):
                ok_val, bad_tok = _validate_rc_value_token(kind, p_tok)
                if not ok_val:
                    return None, f'invalid {kind.upper()} value on {name} (arg {p_idx}): {bad_tok}'
            for p_key, raw_v in raw_params:
                if p_key in val_keys:
                    ok_val, bad_tok = _validate_rc_value_token(kind, raw_v)
                    if not ok_val:
                        return None, f'invalid {kind.upper()} parameter {p_key}={bad_tok} on {name}'
        if bracket_model is not None:
            pins = positional[:2]
            model = bracket_model
            for idx, extra in enumerate(positional[2:]):
                params.append((f'__pos{idx}', _canon_param_value(extra)))
        elif len(positional) >= 4 and _parse_spice_number(_unwrap_scalar_token(positional[3])[0]) is None:
            pins = positional[:3]
            model = positional[3].lower()
            for idx, extra in enumerate(positional[4:]):
                params.append((f'__pos{idx}', _canon_param_value(extra)))
        elif len(positional) >= 3:
            pins = positional[:2]
            third = positional[2]
            third_inner, _ = _unwrap_scalar_token(third)
            if _parse_spice_number(third_inner) is None:
                model = third.lower()
                for idx, extra in enumerate(positional[3:]):
                    params.append((f'__pos{idx}', _canon_param_value(extra)))
            else:
                model = f'__scalar_{kind}'
                params.append(('__val', _canon_param_value(third_inner)))
                for idx, extra in enumerate(positional[3:]):
                    params.append((f'__pos{idx}', _canon_param_value(extra)))
        else:
            val_keys = (
                _R_VALUE_PARAM_KEYS if kind == 'r'
                else _C_VALUE_PARAM_KEYS if kind == 'c'
                else _L_VALUE_PARAM_KEYS
            )
            if not any(k in val_keys or k == 'model' for k, _ in raw_params):
                return None, f'missing value or model on {kind.upper()} card: {name}'
            pins = positional[:2]
            model = f'__param_{kind}'
    else:
        return None, f'unsupported device card: {name}'

    if not pins or not model:
        return None, f'incomplete device card: {name}'
    canon_params = [[k, v] for k, v in sorted(params, key=lambda kv: (kv[0], str(kv[1])))]
    return (
        {
            'kind': kind,
            'model': model,
            'pins': pins,
            'params': canon_params,
        },
        None,
    )


def _classify_4tok_rc(
    tokens: list[str],
) -> tuple[str, tuple[str, tuple[int, int]] | str | None]:
    """Classify a 4-token R/C card as wire parasitic, parse error (negative/overflow), or device."""
    if len(tokens) != 4:
        return ('device', None)
    name, n1, n2, val_tok = tokens
    kind = name[0].lower()
    if kind not in ('r', 'c'):
        return ('device', None)
    if '=' in n1 or '=' in n2 or '=' in val_tok:
        return ('device', None)
    if n1.startswith('$[') or n2.startswith('$[') or val_tok.startswith('$['):
        return ('device', None)
    val_unwrapped, val_wrapped = _unwrap_scalar_token(val_tok)
    if not val_unwrapped:
        return ('error', f'empty scalar {kind.upper()} value on {name}')
    if kind == 'r':
        rat = _parse_ohm(val_unwrapped)
    else:
        rat = _parse_farad_zf(val_unwrapped)
    if rat is not None and not val_wrapped:
        return ('wire', (kind, rat))
    if _NUMERIC_START_RE.match(val_unwrapped) and rat is None:
        return ('error', f'invalid scalar {kind.upper()} value on {name}: {val_tok}')
    return ('device', None)


def _coalesce_node_cond_tokens(tokens: list[str]) -> list[str]:
    """Coalesce `.ic v(na) = 1` whitespace-separated tokens into `v(na)=1`."""
    merged: list[str] = []
    i = 0
    while i < len(tokens):
        cur = tokens[i]
        if cur == '=' and merged and i + 1 < len(tokens):
            merged[-1] = merged[-1] + '=' + tokens[i + 1]
            i += 2
            continue
        if cur.endswith('=') and i + 1 < len(tokens):
            merged.append(cur + tokens[i + 1])
            i += 2
            continue
        merged.append(cur)
        i += 1
    return merged


def _canonicalize_directives_scope(
    raw_dirs: list[list[str]],
    scope_label: str,
) -> tuple[list[Any], dict[str, list[list[Any]]], list[str]]:
    """Reject ambiguous redefinitions and separate node-bound `.ic`/`.nodeset` conditions (P1-03/RR-12)."""
    out: list[Any] = []
    node_conds: dict[str, list[list[Any]]] = defaultdict(list)
    errors: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    for tokens in raw_dirs:
        if not tokens:
            continue
        head = tokens[0].lower()
        if head in ('.param', '.params'):
            for tok in tokens[1:]:
                if '=' not in tok or tok.startswith(("'", '"')):
                    errors.append(f'malformed {head} token in {scope_label}: {tok}')
                    continue
                k, v = tok.split('=', 1)
                key = k.strip().lower()
                val = v.strip()
                if not key or not val:
                    errors.append(f'malformed {head} assignment in {scope_label}: {tok}')
                    continue
                if ('param', key) in seen_keys:
                    errors.append(f'duplicate .param {key} in {scope_label}')
                    continue
                seen_keys.add(('param', key))
                out.append(['param', key, _canon_param_value(val)])
        elif head in ('.option', '.options', '.global_opt'):
            norm_head = 'option' if head in ('.option', '.options') else 'global_opt'
            for tok in tokens[1:]:
                if '=' in tok and not tok.startswith(("'", '"')):
                    k, v = tok.split('=', 1)
                    key = k.strip().lower()
                    val = v.strip()
                    if not key or not val:
                        errors.append(f'malformed {head} assignment in {scope_label}: {tok}')
                        continue
                    if (norm_head, key) in seen_keys:
                        errors.append(f'duplicate .{norm_head} {key} in {scope_label}')
                        continue
                    seen_keys.add((norm_head, key))
                    out.append([norm_head, key, _canon_param_value(val)])
                else:
                    flag = tok.lower()
                    if (norm_head, flag) in seen_keys:
                        errors.append(f'duplicate .{norm_head} flag {flag} in {scope_label}')
                        continue
                    seen_keys.add((norm_head, flag))
                    out.append([norm_head, flag, True])
        elif head in ('.temp', '.scale'):
            dname = head[1:]
            if len(tokens) != 2:
                errors.append(f'malformed {head} directive in {scope_label}')
                continue
            if (dname, '') in seen_keys:
                errors.append(f'duplicate {head} in {scope_label}')
                continue
            seen_keys.add((dname, ''))
            out.append([dname, _canon_param_value(tokens[1])])
        elif head in ('.ic', '.nodeset'):
            dname = head[1:]
            for tok in _coalesce_node_cond_tokens(tokens[1:]):
                if '=' not in tok or tok.startswith(("'", '"')):
                    errors.append(f'malformed {head} token in {scope_label}: {tok}')
                    continue
                k, v = tok.split('=', 1)
                key = k.strip().lower()
                val = v.strip()
                m_node = _NODE_COND_LHS_RE.fullmatch(key)
                if not m_node or not val:
                    errors.append(f'unsupported or malformed {head} assignment in {scope_label}: {tok}')
                    continue
                node_name = m_node.group(1).lower()
                if (dname, node_name) in seen_keys:
                    errors.append(f'duplicate {head} v({node_name}) in {scope_label}')
                    continue
                seen_keys.add((dname, node_name))
                node_conds[node_name].append([dname, _canon_param_value(val)])
        elif head == '.model':
            if len(tokens) < 3:
                errors.append(f'malformed .model directive in {scope_label}')
                continue
            mname = tokens[1].lower()
            mtype = tokens[2].strip('()').lower()
            if ('model', mname) in seen_keys:
                errors.append(f'duplicate .model {mname} in {scope_label}')
                continue
            seen_keys.add(('model', mname))
            m_seen: set[str] = set()
            m_kvs: list[Any] = []
            for tok in tokens[3:]:
                clean_tok = tok.strip('()')
                if not clean_tok:
                    continue
                if '=' not in clean_tok or clean_tok.startswith(("'", '"')):
                    errors.append(f'malformed .model param {tok} in {scope_label}')
                    continue
                k, v = clean_tok.split('=', 1)
                key = k.strip().lower()
                val = v.strip()
                if not key or not val or key in m_seen:
                    errors.append(f'duplicate or malformed .model param {tok} in {scope_label}')
                    continue
                m_seen.add(key)
                m_kvs.append([key, _canon_param_value(val)])
            m_kvs.sort(key=lambda kv: kv[0])
            out.append(['model', mname, mtype, m_kvs])
        else:
            errors.append(f'unsupported dot directive: {head}')
    out.sort(key=lambda item: canonical(item))
    sorted_node_conds = {n: sorted(vals, key=lambda item: canonical(item)) for n, vals in sorted(node_conds.items())}
    return out, sorted_node_conds, errors


def _wl_refine_budget(
    nodes: list[str],
    colors: dict[str, str],
    adj_fn,
    budget_box: list[int],
    *,
    max_rounds: int,
) -> dict[str, str] | None:
    """Iteratively refine colors via 1-WL until partition convergence, charging `budget_box`."""
    cur = dict(colors)
    prev_classes = len(set(cur.values()))
    n_nodes = len(nodes)
    for _ in range(max_rounds):
        budget_box[0] -= 1
        if budget_box[0] < 0:
            return None
        nxt: dict[str, str] = {}
        for u in nodes:
            nxt[u] = digest({'c': cur[u], 'n': adj_fn(u, cur)})
        n_classes = len(set(nxt.values()))
        cur = nxt
        if n_classes == prev_classes or n_classes == n_nodes:
            break
        prev_classes = n_classes
    return cur


def _canonicalize_bipartite_graph(
    nodes: list[str],
    init_colors: dict[str, str],
    undirected_adj: dict[str, list[str]],
    wl_adj_fn,
    leaf_struct_fn,
    budget_box: list[int],
) -> tuple[str, bool]:
    """Component-factored McKay canonical bijection certificate over a colored circuit graph (P1-04/P1-05).

    Returns (canonical_sha256, True) iff exact isomorphism invariance is certified within `budget_box`.
    Never treats an exhausted search budget or unverified symmetry as equivalent.
    """
    if not nodes:
        return digest({'backbone': [], 'components': []}), True
    max_r = max(2, len(nodes) + 2)
    base_colors = _wl_refine_budget(nodes, init_colors, wl_adj_fn, budget_box, max_rounds=max_r)
    if base_colors is None:
        return '', False

    cls_members: dict[str, list[str]] = defaultdict(list)
    for u in nodes:
        cls_members[base_colors[u]].append(u)
    singleton_set = {u for grp in cls_members.values() if len(grp) == 1 for u in grp}
    unresolved = sorted(u for u in nodes if u not in singleton_set)

    singleton_ordered = sorted(singleton_set, key=lambda u: base_colors[u])
    s_idx = {u: i for i, u in enumerate(singleton_ordered)}
    backbone_cert = leaf_struct_fn(singleton_ordered, s_idx, base_colors, {})

    if not unresolved:
        return digest({'backbone': backbone_cert, 'components': []}), True

    # Factor unresolved vertices into connected components over all edges induced on U.
    u_set = set(unresolved)
    seen: set[str] = set()
    components: list[list[str]] = []
    for start in unresolved:
        if start in seen:
            continue
        comp: list[str] = []
        q = [start]
        seen.add(start)
        while q:
            cur = q.pop()
            comp.append(cur)
            for nb in undirected_adj.get(cur, ()):
                if nb in u_set and nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        components.append(sorted(comp))

    comp_certs: list[str] = []
    for comp in components:
        comp_set = set(comp)
        if len(comp) == 1:
            u = comp[0]
            comp_certs.append(digest(leaf_struct_fn([u], {u: 0}, base_colors, s_idx)))
            continue

        def _comp_wl_adj(v: str, cur_c: dict[str, str], _cset: set[str] = comp_set, _bc: dict[str, str] | None = base_colors):
            merged = {**(_bc or {}), **cur_c}
            return wl_adj_fn(v, merged)

        comp_init = {v: base_colors[v] for v in comp}
        best_trace: tuple[str, ...] | None = None
        best_leaf: str | None = None
        first_order: list[str] | None = None
        first_leaf: str | None = None
        first_trace: tuple[str, ...] | None = None
        orbits = _UnionFind()
        for v in comp:
            orbits.ensure(v)
        exhausted = False

        def _search(colors: dict[str, str], trace: tuple[str, ...], depth: int) -> None:
            nonlocal best_trace, best_leaf, first_order, first_leaf, first_trace, exhausted
            if exhausted:
                return
            groups: dict[str, list[str]] = defaultdict(list)
            for v in comp:
                groups[colors[v]].append(v)
            if len(groups) == len(comp):
                order = sorted(comp, key=lambda v: colors[v])
                idx = {v: i for i, v in enumerate(order)}
                l_cert = digest(leaf_struct_fn(order, idx, base_colors, s_idx))
                if first_order is None:
                    first_order = order
                    first_leaf = l_cert
                    first_trace = trace
                elif l_cert == first_leaf and trace == first_trace:
                    for a_v, b_v in zip(first_order, order):
                        orbits.union(a_v, b_v)
                if best_trace is None or (trace, l_cert) < (best_trace, best_leaf or ''):
                    best_trace = trace
                    best_leaf = l_cert
                elif l_cert == best_leaf and trace == best_trace:
                    # Equal optimal leaf proves an automorphism; orbit pruning already tracks symmetries.
                    pass
                return

            # Pick smallest non-singleton class (deterministic tie-break by color string).
            target_color = min(
                (ck for ck, grp in groups.items() if len(grp) >= 2),
                key=lambda ck: (len(groups[ck]), ck),
            )
            candidates = sorted(groups[target_color])
            tried_roots: set[str] = set()
            for u in candidates:
                if exhausted:
                    return
                if depth == 0:
                    rep = orbits.find(u)
                    if rep in tried_roots:
                        continue
                    tried_roots.add(rep)
                seeded = dict(colors)
                seeded[u] = digest({'ind': colors[u], 'depth': depth})
                refined = _wl_refine_budget(comp, seeded, _comp_wl_adj, budget_box, max_rounds=len(comp) + 2)
                if refined is None:
                    exhausted = True
                    return
                step_inv = digest([[k, v] for k, v in sorted(Counter(refined.values()).items())])
                next_trace = (*trace, step_inv)
                if best_trace is not None and next_trace > best_trace[:len(next_trace)]:
                    continue
                _search(refined, next_trace, depth + 1)

        _search(comp_init, (), 0)
        if exhausted or best_leaf is None:
            return '', False
        comp_certs.append(best_leaf)

    comp_certs.sort()
    return digest({'backbone': backbone_cert, 'components': comp_certs}), True


def _analyze_block(
    name: str,
    ports: list[str],
    cards: list[list[str]],
    globals_set: set[str],
    block_directives: list[list[str]] | None = None,
    default_params: list[list[Any]] | None = None,
    *,
    budget_box: list[int] | None = None,
    extra_node_conds: dict[str, list[list[Any]]] | None = None,
) -> dict[str, Any]:
    uf = _UnionFind()
    display_name: dict[str, str] = {}
    port_index: dict[str, int] = {}
    for idx, p in enumerate(ports):
        pl = p.lower()
        display_name.setdefault(pl, p)
        port_index[pl] = idx
        uf.ensure(pl)
    for g in sorted(globals_set):
        gl = g.lower()
        display_name.setdefault(gl, g)
        uf.ensure(gl)

    devices: list[dict[str, Any]] = []
    parasitic_r: list[tuple[str, str, tuple[int, int]]] = []
    parasitic_c: list[tuple[str, str, tuple[int, int]]] = []
    canon_dirs, block_node_conds, dir_errors = _canonicalize_directives_scope(block_directives or [], f'.subckt {name}')
    parse_errors: list[str] = list(dir_errors)
    node_conds: dict[str, list[list[Any]]] = defaultdict(list)
    for n_k, items in block_node_conds.items():
        node_conds[n_k].extend(items)
    if extra_node_conds:
        for n_k, items in extra_node_conds.items():
            seen_d = {it[0] for it in node_conds[n_k]}
            for it in items:
                if it[0] in seen_d:
                    parse_errors.append(f'duplicate .{it[0]} v({n_k}) in {name}')
                    continue
                seen_d.add(it[0])
                node_conds[n_k].append(it)
    node_conds_sorted = {n_k: sorted(vals, key=lambda item: canonical(item)) for n_k, vals in node_conds.items()}
    for n_k in sorted(node_conds_sorted):
        uf.ensure(n_k)
    eff_budget = budget_box if budget_box is not None else [_DEFAULT_ISO_BUDGET]

    for tokens in cards:
        if not tokens:
            continue
        cls_kind, cls_val = _classify_4tok_rc(tokens)
        if cls_kind == 'error':
            parse_errors.append(str(cls_val))
            continue
        if cls_kind == 'wire' and isinstance(cls_val, tuple):
            wkind, rat = cls_val
            n1_raw, n2_raw = tokens[1], tokens[2]
            n1, n2 = n1_raw.lower(), n2_raw.lower()
            display_name.setdefault(n1, n1_raw)
            display_name.setdefault(n2, n2_raw)
            uf.ensure(n1)
            uf.ensure(n2)
            if wkind == 'r':
                parasitic_r.append((n1, n2, rat))
                uf.union(n1, n2)
            else:
                parasitic_c.append((n1, n2, rat))
            continue

        lead = tokens[0][0].lower()
        if lead in _DEVICE_LETTERS or lead in ('r', 'c'):
            dev, err = _parse_device_card(tokens)
            if err is not None:
                parse_errors.append(err)
                continue
            assert dev is not None
            norm_pins: list[str] = []
            for p_raw in dev['pins']:
                pl = p_raw.lower()
                display_name.setdefault(pl, p_raw)
                uf.ensure(pl)
                norm_pins.append(pl)
            dev['pins'] = norm_pins
            devices.append(dev)
        else:
            parse_errors.append(f'unrecognized card: {tokens[0]}')

    # Collect supernodes.
    members: dict[str, list[str]] = defaultdict(list)
    for node in sorted(uf.parent):
        members[uf.find(node)].append(node)

    def _is_global(n: str) -> bool:
        return n == '0' or n in globals_set

    # Map device pins per raw node and per supernode.
    dev_base_sigs: list[str] = [
        digest({
            'kind': d['kind'],
            'model': d['model'],
            'pin_count': len(d['pins']),
            'params': d['params'],
        })
        for d in devices
    ]
    direct_pins: dict[str, list[tuple[int, int]]] = defaultdict(list)
    sn_pins: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for di, d in enumerate(devices):
        for pi, p in enumerate(d['pins']):
            direct_pins[p].append((di, pi))
            sn_pins[uf.find(p)].append((di, pi))

    # Totals and intra/inter parasitic partitions.
    r_total_rat = (0, 1)
    c_intra_rat = (0, 1)
    c_inter_rat = (0, 1)
    intra_r_sum: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 1))
    intra_r_cnt: dict[str, int] = defaultdict(int)
    intra_c_sum: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 1))
    intra_c_cnt: dict[str, int] = defaultdict(int)
    sn_inc_c_cnt: dict[str, int] = defaultdict(int)
    inter_c_edges: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    raw_r_adj: dict[str, list[tuple[str, tuple[int, int]]]] = defaultdict(list)
    raw_c_adj: dict[str, list[tuple[str, tuple[int, int]]]] = defaultdict(list)

    for n1, n2, rat in parasitic_r:
        r_total_rat = _add_rat(r_total_rat, rat)
        raw_r_adj[n1].append((n2, rat))
        raw_r_adj[n2].append((n1, rat))
        r1 = uf.find(n1)
        intra_r_sum[r1] = _add_rat(intra_r_sum[r1], rat)
        intra_r_cnt[r1] += 1

    for n1, n2, rat in parasitic_c:
        r1, r2 = uf.find(n1), uf.find(n2)
        raw_c_adj[n1].append((n2, rat))
        raw_c_adj[n2].append((n1, rat))
        if rat[0] > 0:
            sn_inc_c_cnt[r1] += 1
            if r2 != r1:
                sn_inc_c_cnt[r2] += 1
        if r1 == r2:
            if rat[0] > 0:
                c_intra_rat = _add_rat(c_intra_rat, rat)
            intra_c_sum[r1] = _add_rat(intra_c_sum[r1], rat)
            intra_c_cnt[r1] += 1
        else:
            if rat[0] > 0:
                c_inter_rat = _add_rat(c_inter_rat, rat)
            inter_c_edges[r1].append((rat[0], rat[1], r2))
            inter_c_edges[r2].append((rat[0], rat[1], r1))

    c_total_rat = _add_rat(c_intra_rat, c_inter_rat)

    # Topological bug detectors.
    dangling_stubs: list[str] = []
    unported_substrate: list[str] = []
    severed_ports: list[str] = []

    def _sn_rep(sn: str) -> str:
        ms = members[sn]
        for m in ms:
            if m in port_index:
                return display_name[m]
        for m in ms:
            if m in _SUBSTRATE_NAMES:
                return display_name[m]
        return display_name[sorted(ms)[0]]

    for sn in sorted(members):
        ms = members[sn]
        has_port = any(m in port_index for m in ms)
        has_global = any(_is_global(m) for m in ms)
        pins = sn_pins.get(sn, [])
        if has_port or has_global:
            continue
        if len(pins) == 1:
            dangling_stubs.append(_sn_rep(sn))
        elif len(pins) >= 1 and all(
            devices[di]['kind'] in ('m', 'j') and pi == 1 for di, pi in pins
        ):
            dangling_stubs.append(_sn_rep(sn))

        inc_c = sn_inc_c_cnt.get(sn, 0)
        if len(pins) == 0 and inc_c > 0:
            unported_substrate.append(_sn_rep(sn))
        elif len(pins) > 0 and all(
            devices[di]['kind'] in ('m', 'q') and len(devices[di]['pins']) == 4 and pi == 3
            for di, pi in pins
        ):
            if inc_c > 0 or any(m in _SUBSTRATE_NAMES for m in ms):
                unported_substrate.append(_sn_rep(sn))

    if devices:
        for p in ports:
            pl = p.lower()
            sn = uf.find(pl)
            if not sn_pins.get(sn):
                severed_ports.append(p)

    # 1. Pure active R-collapsed bipartite graph with disjoint 'N:' / 'D:' namespaces (RR-12/RR-19).
    sn_nodes = sorted(members)
    sn_vnames = {sn: f'N:{sn}' for sn in sn_nodes}
    dev_vnames = [f'D:{di}' for di in range(len(devices))]
    dev_vset = set(dev_vnames)
    sn_ports_map: dict[str, list[list[Any]]] = {}
    sn_conds_map: dict[str, list[list[Any]]] = {}
    for sn in sn_nodes:
        sn_ports: list[list[Any]] = []
        sn_conds: list[list[Any]] = []
        for m in sorted(members[sn]):
            if _is_global(m):
                sn_ports.append(['GLOBAL', m])
            if m in port_index:
                sn_ports.append(['PORT', m, port_index[m]])
            if m in node_conds_sorted:
                sn_conds.extend(node_conds_sorted[m])
        sn_ports_map[sn] = sn_ports
        sn_conds_map[sn] = sorted(sn_conds, key=lambda item: canonical(item))

    act_nodes = [*(sn_vnames[sn] for sn in sn_nodes), *dev_vnames]
    act_init: dict[str, str] = {}
    act_undir: dict[str, list[str]] = defaultdict(list)
    for sn in sn_nodes:
        sv = sn_vnames[sn]
        act_init[sv] = digest({'t': 'sn', 'ports': sn_ports_map[sn], 'conds': sn_conds_map[sn]})
    for di, d in enumerate(devices):
        dv = dev_vnames[di]
        act_init[dv] = digest({'t': 'dev', 'base': dev_base_sigs[di]})
        for p in d['pins']:
            rsv = sn_vnames[uf.find(p)]
            act_undir[dv].append(rsv)
            act_undir[rsv].append(dv)

    def _act_wl_adj(v: str, cur_colors: dict[str, str]) -> Any:
        if v in dev_vset:
            di = int(v[2:])
            return [cur_colors[sn_vnames[uf.find(p)]] for p in devices[di]['pins']]
        sn = v[2:]
        return sorted([cur_colors[dev_vnames[di]], pi] for di, pi in sn_pins.get(sn, []))

    def _act_leaf(order: list[str], idx: dict[str, int], base_c: dict[str, str], s_idx: dict[str, int]) -> Any:
        rows = []
        for v in order:
            if v in dev_vset:
                di = int(v[2:])
                refs = [
                    ['L', idx[sn_vnames[uf.find(p)]]] if sn_vnames[uf.find(p)] in idx
                    else ['S', s_idx.get(sn_vnames[uf.find(p)], -1), base_c[sn_vnames[uf.find(p)]]]
                    for p in devices[di]['pins']
                ]
                rows.append(['dev', dev_base_sigs[di], refs])
            else:
                sn = v[2:]
                refs = sorted(
                    ['L', idx[dev_vnames[di]], pi] if dev_vnames[di] in idx
                    else ['S', s_idx.get(dev_vnames[di], -1), base_c[dev_vnames[di]], pi]
                    for di, pi in sn_pins.get(sn, [])
                )
                rows.append(['sn', sn_ports_map[sn], sn_conds_map[sn], refs])
        return rows

    act_canon_sha, act_cert = _canonicalize_bipartite_graph(
        act_nodes, act_init, act_undir, _act_wl_adj, _act_leaf, eff_budget,
    )

    # 2. Full raw bipartite electrical graph with disjoint 'N:' / 'D:' namespaces and vertex-bound .ic/.nodeset (RR-12/RR-19).
    raw_net_nodes = sorted(uf.parent)
    raw_vnames = {node: f'N:{node}' for node in raw_net_nodes}
    raw_ports_map: dict[str, list[list[Any]]] = {}
    raw_conds_map: dict[str, list[list[Any]]] = {}
    for node in raw_net_nodes:
        dp: list[list[Any]] = []
        if _is_global(node):
            dp.append(['GLOBAL', node])
        if node in port_index:
            dp.append(['PORT', node, port_index[node]])
        raw_ports_map[node] = dp
        raw_conds_map[node] = node_conds_sorted.get(node, [])

    raw_nodes = [*(raw_vnames[n] for n in raw_net_nodes), *dev_vnames]
    raw_init: dict[str, str] = {}
    raw_undir: dict[str, list[str]] = defaultdict(list)
    for node in raw_net_nodes:
        sn = uf.find(node)
        raw_init[raw_vnames[node]] = digest({
            't': 'net',
            'port': raw_ports_map[node],
            'sn_ports': sn_ports_map[sn],
            'conds': raw_conds_map[node],
            'intra_r': [intra_r_cnt[sn], *_rat_key(intra_r_sum[sn])],
            'intra_c': [intra_c_cnt[sn], *_rat_key(intra_c_sum[sn])],
        })
    for n1, n2, _rat in parasitic_r:
        v1, v2 = raw_vnames[n1], raw_vnames[n2]
        raw_undir[v1].append(v2)
        raw_undir[v2].append(v1)
    for n1, n2, _rat in parasitic_c:
        v1, v2 = raw_vnames[n1], raw_vnames[n2]
        raw_undir[v1].append(v2)
        raw_undir[v2].append(v1)
    for di, d in enumerate(devices):
        dv = dev_vnames[di]
        raw_init[dv] = digest({'t': 'dev', 'base': dev_base_sigs[di]})
        for p in d['pins']:
            pv = raw_vnames[p]
            raw_undir[dv].append(pv)
            raw_undir[pv].append(dv)

    def _raw_wl_adj(v: str, cur_colors: dict[str, str]) -> Any:
        if v in dev_vset:
            di = int(v[2:])
            return [cur_colors[raw_vnames[p]] for p in devices[di]['pins']]
        node = v[2:]
        return {
            'pins': sorted([cur_colors[dev_vnames[di]], pi] for di, pi in direct_pins.get(node, [])),
            'r': sorted([cur_colors[raw_vnames[nb]], *_rat_key(rt)] for nb, rt in raw_r_adj.get(node, [])),
            'c': sorted([cur_colors[raw_vnames[nb]], *_rat_key(rt)] for nb, rt in raw_c_adj.get(node, [])),
        }

    def _raw_leaf(order: list[str], idx: dict[str, int], base_c: dict[str, str], s_idx: dict[str, int]) -> Any:
        v_rows = []
        r_edges = []
        c_edges = []
        local_set = set(order)
        for v in order:
            if v in dev_vset:
                di = int(v[2:])
                refs = [
                    ['L', idx[raw_vnames[p]]] if raw_vnames[p] in idx
                    else ['S', s_idx.get(raw_vnames[p], -1), base_c[raw_vnames[p]]]
                    for p in devices[di]['pins']
                ]
                v_rows.append(['dev', dev_base_sigs[di], refs])
            else:
                node = v[2:]
                refs = sorted(
                    ['L', idx[dev_vnames[di]], pi] if dev_vnames[di] in idx
                    else ['S', s_idx.get(dev_vnames[di], -1), base_c[dev_vnames[di]], pi]
                    for di, pi in direct_pins.get(node, [])
                )
                sn = uf.find(node)
                ext_r = sorted(
                    [s_idx.get(raw_vnames[nb], -1), base_c[raw_vnames[nb]], *_rat_key(rt)]
                    for nb, rt in raw_r_adj.get(node, []) if raw_vnames[nb] not in local_set
                )
                ext_c = sorted(
                    [s_idx.get(raw_vnames[nb], -1), base_c[raw_vnames[nb]], *_rat_key(rt)]
                    for nb, rt in raw_c_adj.get(node, []) if raw_vnames[nb] not in local_set
                )
                v_rows.append(['net', raw_ports_map[node], sn_ports_map[sn], raw_conds_map[node], refs, ext_r, ext_c])
        for n1, n2, rt in parasitic_r:
            v1, v2 = raw_vnames[n1], raw_vnames[n2]
            if v1 in local_set and v2 in local_set:
                a, b = idx[v1], idx[v2]
                r_edges.append([min(a, b), max(a, b), *_rat_key(rt)])
        for n1, n2, rt in parasitic_c:
            v1, v2 = raw_vnames[n1], raw_vnames[n2]
            if v1 in local_set and v2 in local_set:
                a, b = idx[v1], idx[v2]
                c_edges.append([min(a, b), max(a, b), *_rat_key(rt)])
        r_edges.sort()
        c_edges.sort()
        return {'v': v_rows, 'r': r_edges, 'c': c_edges}

    elec_canon_sha, elec_cert = _canonicalize_bipartite_graph(
        raw_nodes, raw_init, raw_undir, _raw_wl_adj, _raw_leaf, eff_budget,
    )
    iso_certified = bool(act_cert and elec_cert)

    r_multiset = sorted(_rat_key(rat) for _n1, _n2, rat in parasitic_r)
    c_intra_multiset = sorted(
        _rat_key(rat) for n1, n2, rat in parasitic_c if uf.find(n1) == uf.find(n2)
    )
    c_inter_multiset = sorted(
        _rat_key(rat) for n1, n2, rat in parasitic_c if uf.find(n1) != uf.find(n2)
    )
    dev_multiset = sorted(
        [d['kind'], d['model'], len(d['pins']), d['params']]
        for d in devices
    )

    if parasitic_r:
        observed_mode = 'rc'
    elif parasitic_c:
        observed_mode = 'c_only'
    else:
        observed_mode = 'no_parasitics'

    inst_counts: dict[str, int] = defaultdict(int)
    for d in devices:
        if d['kind'] == 'x':
            inst_counts[d['model']] += 1

    eff_defaults = list(default_params or [])
    return {
        'name': name,
        'ports': list(ports),
        'default_params': eff_defaults,
        'observed_mode': observed_mode,
        'device_count': len(devices),
        'parasitic_r_count': len(parasitic_r),
        'parasitic_c_count': len(parasitic_c),
        'r_total_rat': r_total_rat,
        'c_intra_rat': c_intra_rat,
        'c_inter_rat': c_inter_rat,
        'r_total_uohm': _rat_to_scaled_int(r_total_rat, _UOHM_SCALE),
        'c_total_zf': _rat_to_scaled_int(c_total_rat, _ZF_SCALE),
        'c_intra_net_zf': _rat_to_scaled_int(c_intra_rat, _ZF_SCALE),
        'c_inter_net_zf': _rat_to_scaled_int(c_inter_rat, _ZF_SCALE),
        'dangling_active_stubs': sorted(set(dangling_stubs)),
        'severed_ports': sorted(set(severed_ports)),
        'unported_substrate_islands': sorted(set(unported_substrate)),
        'parse_errors': parse_errors,
        'isomorphism_certified': iso_certified,
        'interface_sha256': digest({
            'name': name.lower(),
            'ports': [p.lower() for p in ports],
            'default_params': eff_defaults,
        }),
        'devices_sha256': digest({
            'devices': dev_multiset,
            'directives': canon_dirs,
            'default_params': eff_defaults,
        }),
        'r_collapsed_topology_sha256': digest({'canon': act_canon_sha, 'certified': act_cert}),
        'r_values_sha256': digest({'values': r_multiset, 'canon': elec_canon_sha, 'certified': elec_cert}),
        'c_values_sha256': digest({
            'intra': c_intra_multiset,
            'inter': c_inter_multiset,
            'canon': elec_canon_sha,
            'certified': elec_cert,
        }),
        'electrical_canon_sha256': elec_canon_sha,
        'instantiated_subckts': sorted(inst_counts.keys()),
        'instantiated_counts': dict(inst_counts),
        'directives': canon_dirs,
    }


def _failed_inspection(reason: str) -> dict[str, Any]:
    empty_sha = digest(None)
    return {
        'schema': PEX_DIAGNOSTICS_SCHEMA,
        'ok': False,
        'top_subckt': '',
        'observed_mode': 'no_parasitics',
        'device_count': 0,
        'parasitic_r_count': 0,
        'parasitic_c_count': 0,
        'r_total_uohm': 0,
        'c_total_zf': 0,
        'c_intra_net_zf': 0,
        'c_inter_net_zf': 0,
        'dangling_active_stubs': [],
        'severed_ports': [],
        'unported_substrate_islands': [],
        'parse_errors': [reason[:200]],
        'isomorphism_certified': False,
        'interface_sha256': empty_sha,
        'devices_sha256': empty_sha,
        'r_collapsed_topology_sha256': empty_sha,
        'r_values_sha256': empty_sha,
        'c_values_sha256': empty_sha,
        'electrical_sha256': empty_sha,
    }


def inspect_pex_netlist(
    text: str,
    *,
    expected_top: str | None = None,
    max_search_steps: int = _DEFAULT_ISO_BUDGET,
) -> dict[str, Any]:
    """Parse a SPICE PEX netlist and return compact, order-invariant diagnostics."""
    if not isinstance(text, str):
        return _failed_inspection('netlist must be text')
    if type(max_search_steps) is not int or max_search_steps < 1:
        return _failed_inspection('invalid max_search_steps')
    lines = _logical_lines(text)
    if not lines:
        return _failed_inspection('empty netlist')

    globals_set: set[str] = set()
    subckts: dict[str, tuple[str, list[str], list[list[Any]], list[list[str]], list[list[str]]]] = {}
    subckt_order: list[str] = []
    flat_cards: list[list[str]] = []
    file_directives: list[list[str]] = []
    stack: list[tuple[str, str, list[str], list[list[Any]], list[list[str]], list[list[str]]]] = []
    parse_errors: list[str] = []
    seen_end = False

    for line in lines:
        tokens = _tokenize_line(line)
        if not tokens:
            continue
        if seen_end:
            parse_errors.append(f'unexpected content after .end: {tokens[0]}')
            continue
        head = tokens[0].lower()
        if head == '.end':
            if len(tokens) > 1:
                parse_errors.append(f'unexpected tokens on .end card: {tokens[1]}')
            seen_end = True
            continue
        if head == '.global':
            for g in tokens[1:]:
                globals_set.add(g.lower())
            continue
        if head == '.subckt':
            if len(tokens) < 2:
                parse_errors.append('malformed .subckt header')
                continue
            sc_name = tokens[1]
            sc_ports: list[str] = []
            seen_port_keys: set[str] = set()
            sc_defaults: list[list[Any]] = []
            seen_param_keys: set[str] = set()
            in_defaults = False
            for tok in tokens[2:]:
                if not in_defaults and tok.lower() == 'params:':
                    in_defaults = True
                    continue
                if not in_defaults and '=' not in tok:
                    pk_low = tok.lower()
                    if pk_low in seen_port_keys:
                        parse_errors.append(f'duplicate .subckt port {tok} on {sc_name}')
                        continue
                    seen_port_keys.add(pk_low)
                    sc_ports.append(tok)
                    continue
                in_defaults = True
                if '=' not in tok or tok.startswith(("'", '"')):
                    parse_errors.append(f'malformed .subckt parameter on {sc_name}: {tok}')
                    continue
                pk, pv = tok.split('=', 1)
                pkey = pk.strip().lower()
                pval = pv.strip()
                if not pkey or not pval:
                    parse_errors.append(f'malformed .subckt parameter on {sc_name}: {tok}')
                    continue
                if pkey in seen_param_keys:
                    parse_errors.append(f'duplicate .subckt default param {pkey} on {sc_name}')
                    continue
                seen_param_keys.add(pkey)
                sc_defaults.append([pkey, _canon_param_value(pval)])
            sc_defaults.sort(key=lambda kv: kv[0])
            stack.append((sc_name.lower(), sc_name, sc_ports, sc_defaults, [], []))
            continue
        if head == '.ends':
            if not stack:
                parse_errors.append('unmatched .ends')
                continue
            if len(tokens) > 2:
                parse_errors.append(f'malformed .ends directive: {" ".join(tokens)}')
            key, sc_name, sc_ports, sc_defaults, sc_cards, sc_dirs = stack.pop()
            if len(tokens) == 2 and tokens[1].lower() != key:
                parse_errors.append(f'mismatched .ends {tokens[1]} for .subckt {sc_name}')
                continue
            if key in subckts:
                parse_errors.append(f'duplicate .subckt: {sc_name}')
                continue
            subckts[key] = (sc_name, sc_ports, sc_defaults, sc_cards, sc_dirs)
            subckt_order.append(key)
            continue
        if head in _FORBIDDEN_DOT_CMDS:
            parse_errors.append(f'forbidden directive in standalone PEX netlist: {head}')
            continue
        if head in _ELECTRICAL_DOT_CMDS:
            if stack:
                stack[-1][5].append(tokens)
            else:
                file_directives.append(tokens)
            continue
        if head.startswith('.'):
            parse_errors.append(f'unsupported dot directive: {head}')
            continue
        if stack:
            stack[-1][4].append(tokens)
        else:
            flat_cards.append(tokens)

    if stack:
        parse_errors.append(f'unclosed .subckt: {stack[-1][1]}')
    if subckt_order and flat_cards:
        parse_errors.append('mixed .subckt hierarchy and top-level cards are not supported')

    budget_box = [max_search_steps]
    file_dirs_sorted, file_node_conds, file_dir_errors = _canonicalize_directives_scope(file_directives, 'top-level')
    parse_errors.extend(file_dir_errors)

    top_key = '$flat'
    if subckt_order:
        if expected_top is not None:
            exp_key = expected_top.lower()
            if exp_key not in subckts:
                return _failed_inspection(f'expected top subckt not found: {expected_top}')
            top_key = exp_key
        else:
            all_inst: set[str] = set()
            for key in subckt_order:
                _sn, _sp, _sd, sc_cards, _sdirs = subckts[key]
                for ct in sc_cards:
                    if ct and ct[0].lower().startswith('x'):
                        pos, _ps, _bm, _pm, _rp, _se = _split_device_tokens(ct[1:], is_subckt_inst=True)
                        if pos:
                            all_inst.add(pos[-1].lower())
            roots = [k for k in subckt_order if k not in all_inst]
            top_key = roots[-1] if roots else subckt_order[-1]

    analyzed: dict[str, dict[str, Any]] = {}
    if subckt_order and file_node_conds:
        top_ports_low = {p.lower() for p in subckts[top_key][1]}
        for n_k in sorted(file_node_conds):
            if n_k not in top_ports_low and n_k not in globals_set:
                parse_errors.append(f'top-level .ic/.nodeset references non-port/non-global node: {n_k}')

    for key in subckt_order:
        sc_name, sc_ports, sc_defaults, sc_cards, sc_dirs = subckts[key]
        extra_nc = file_node_conds if (key == top_key and file_node_conds) else None
        analyzed[key] = _analyze_block(
            sc_name, sc_ports, sc_cards, globals_set, sc_dirs, sc_defaults,
            budget_box=budget_box, extra_node_conds=extra_nc,
        )

    if not subckt_order:
        top_key = '$flat'
        analyzed[top_key] = _analyze_block(
            '$flat', [], flat_cards, globals_set, [], [],
            budget_box=budget_box, extra_node_conds=file_node_conds or None,
        )
    elif expected_top is not None:
        exp_key = expected_top.lower()
        if exp_key not in analyzed:
            return _failed_inspection(f'expected top subckt not found: {expected_top}')
        top_key = exp_key
    else:
        instantiated: set[str] = set()
        for info in analyzed.values():
            instantiated.update(info['instantiated_subckts'])
        roots = [k for k in subckt_order if k not in instantiated]
        if len(roots) > 1:
            root_names = ', '.join(analyzed[k]['name'] for k in roots)
            parse_errors.append(f'ambiguous multiple root subcircuits ({root_names}); specify top_subckt')
        top_key = roots[-1] if roots else subckt_order[-1]

    top = analyzed[top_key]
    child_keys = sorted(k for k in analyzed if k != top_key)

    # Memoized topological DAG hierarchy aggregation (P2-04): O(|V| + |E|), cycle/depth/overflow guarded.
    memo: dict[str, dict[str, Any]] = {}
    color: dict[str, int] = {}  # 0/absent=unvisited, 1=visiting, 2=done
    reachable_children: set[str] = set()

    def _agg_summary(bk: str) -> dict[str, Any]:
        st = color.get(bk, 0)
        if st == 1:
            parse_errors.append(f'recursive .subckt instantiation cycle involving: {bk}')
            return {
                'dev': 0, 'r_cnt': 0, 'c_cnt': 0,
                'r_rat': (0, 1), 'c_intra': (0, 1), 'c_inter': (0, 1), 'inst': 1, 'height': 0,
            }
        if st == 2:
            return memo[bk]
        color[bk] = 1
        info = analyzed[bk]
        internal_refs = sum(cnt for sub_k, cnt in info['instantiated_counts'].items() if sub_k in analyzed)
        t_dev = max(0, info['device_count'] - internal_refs)
        t_r_cnt = info['parasitic_r_count']
        t_c_cnt = info['parasitic_c_count']
        t_r_rat = info['r_total_rat']
        t_c_intra = info['c_intra_rat']
        t_c_inter = info['c_inter_rat']
        t_inst = 1
        t_height = 0
        for sub_k, cnt in sorted(info['instantiated_counts'].items()):
            if sub_k in analyzed:
                reachable_children.add(sub_k)
                sub = _agg_summary(sub_k)
                t_height = max(t_height, sub['height'] + 1)
                t_inst += cnt * sub['inst']
                if t_inst > _MAX_HIERARCHY_INSTANCES:
                    parse_errors.append(f'hierarchy instance count exceeds {_MAX_HIERARCHY_INSTANCES}')
                    t_inst = _MAX_HIERARCHY_INSTANCES
                    break
                t_dev += cnt * sub['dev']
                t_r_cnt += cnt * sub['r_cnt']
                t_c_cnt += cnt * sub['c_cnt']
                if sub['r_rat'][0] > 0:
                    t_r_rat = _add_rat(t_r_rat, _reduce_rat(sub['r_rat'][0] * cnt, sub['r_rat'][1]))
                if sub['c_intra'][0] > 0:
                    t_c_intra = _add_rat(t_c_intra, _reduce_rat(sub['c_intra'][0] * cnt, sub['c_intra'][1]))
                if sub['c_inter'][0] > 0:
                    t_c_inter = _add_rat(t_c_inter, _reduce_rat(sub['c_inter'][0] * cnt, sub['c_inter'][1]))
        res = {
            'dev': t_dev, 'r_cnt': t_r_cnt, 'c_cnt': t_c_cnt,
            'r_rat': t_r_rat, 'c_intra': t_c_intra, 'c_inter': t_c_inter, 'inst': t_inst, 'height': t_height,
        }
        memo[bk] = res
        color[bk] = 2
        return res

    agg = _agg_summary(top_key)
    if agg['height'] > _MAX_HIERARCHY_DEPTH:
        parse_errors.append(f'subcircuit hierarchy depth exceeds {_MAX_HIERARCHY_DEPTH}: {top_key} (height={agg["height"]})')
    agg_dev = agg['dev']
    agg_r_cnt = agg['r_cnt']
    agg_c_cnt = agg['c_cnt']
    agg_r_rat = agg['r_rat']
    agg_c_intra = agg['c_intra']
    agg_c_inter = agg['c_inter']
    agg_c_total = _add_rat(agg_c_intra, agg_c_inter)

    agg_stubs = list(top['dangling_active_stubs'])
    agg_severed = list(top['severed_ports'])
    agg_sub = list(top['unported_substrate_islands'])
    for ck in sorted(reachable_children - {top_key}):
        cinfo = analyzed[ck]
        pfx = f"{cinfo['name']}:"
        agg_stubs.extend(pfx + x for x in cinfo['dangling_active_stubs'])
        agg_severed.extend(pfx + x for x in cinfo['severed_ports'])
        agg_sub.extend(pfx + x for x in cinfo['unported_substrate_islands'])

    if agg_r_cnt > 0:
        agg_mode = 'rc'
    elif agg_c_cnt > 0:
        agg_mode = 'c_only'
    else:
        agg_mode = 'no_parasitics'

    all_errors = list(parse_errors)
    all_certified = True
    for k in [top_key, *child_keys]:
        all_errors.extend(analyzed[k]['parse_errors'])
        if analyzed[k].get('isomorphism_certified') is not True:
            all_certified = False
    if not all_certified:
        all_errors.append('graph isomorphism unproved within search budget')

    # Combine top, child subcircuit digests, and file-level electrical directives.
    globals_sorted = sorted(globals_set)
    interface_sha = digest({
        'globals': globals_sorted,
        'top': top['interface_sha256'],
        'children': [[k, analyzed[k]['interface_sha256']] for k in child_keys],
    })
    devices_sha = digest({
        'file_directives': file_dirs_sorted,
        'top': top['devices_sha256'],
        'children': [[k, analyzed[k]['devices_sha256']] for k in child_keys],
    })
    topo_sha = digest({
        'top': top['r_collapsed_topology_sha256'],
        'children': [[k, analyzed[k]['r_collapsed_topology_sha256']] for k in child_keys],
    })
    r_val_sha = digest({
        'top': top['r_values_sha256'],
        'children': [[k, analyzed[k]['r_values_sha256']] for k in child_keys],
    })
    c_val_sha = digest({
        'top': top['c_values_sha256'],
        'children': [[k, analyzed[k]['c_values_sha256']] for k in child_keys],
    })
    totals = {
        'observed_mode': agg_mode,
        'device_count': agg_dev,
        'parasitic_r_count': agg_r_cnt,
        'parasitic_c_count': agg_c_cnt,
        'r_total_uohm': _rat_to_scaled_int(agg_r_rat, _UOHM_SCALE),
        'c_total_zf': _rat_to_scaled_int(agg_c_total, _ZF_SCALE),
        'c_intra_net_zf': _rat_to_scaled_int(agg_c_intra, _ZF_SCALE),
        'c_inter_net_zf': _rat_to_scaled_int(agg_c_inter, _ZF_SCALE),
    }
    electrical_sha = digest({
        'file_directives': file_dirs_sorted,
        'interface': interface_sha,
        'devices': devices_sha,
        'topology': topo_sha,
        'r_values': r_val_sha,
        'c_values': c_val_sha,
        'totals': totals,
        'children': [
            [
                k,
                analyzed[k]['observed_mode'],
                analyzed[k]['device_count'],
                analyzed[k]['parasitic_r_count'],
                analyzed[k]['parasitic_c_count'],
                analyzed[k]['r_total_uohm'],
                analyzed[k]['c_total_zf'],
                analyzed[k]['c_intra_net_zf'],
                analyzed[k]['c_inter_net_zf'],
            ]
            for k in child_keys
        ],
    })
    return {
        'schema': PEX_DIAGNOSTICS_SCHEMA,
        'ok': len(all_errors) == 0 and all_certified,
        'top_subckt': top['name'],
        **totals,
        # Keep full severed_ports / stubs / substrate lists for policy checks (P1-07); display layers truncate.
        'dangling_active_stubs': sorted(set(agg_stubs)),
        'severed_ports': sorted(set(agg_severed)),
        'unported_substrate_islands': sorted(set(agg_sub)),
        'parse_errors': all_errors[:_MAX_DIAG_LIST],
        'isomorphism_certified': all_certified,
        'interface_sha256': interface_sha,
        'devices_sha256': devices_sha,
        'r_collapsed_topology_sha256': topo_sha,
        'r_values_sha256': r_val_sha,
        'c_values_sha256': c_val_sha,
        'electrical_sha256': electrical_sha,
    }


def evaluate_pex_policy(
    inspection: dict[str, Any] | None,
    policy: dict[str, Any],
    *,
    reference_inspection: dict[str, Any] | None = None,
) -> list[str]:
    """Evaluate a frozen design_contract.pex_policy against parsed PEX diagnostics."""
    errors: list[str] = []
    if not isinstance(inspection, dict):
        return ['missing PEX inspection diagnostics']
    if inspection.get('ok') is not True or inspection.get('parse_errors'):
        detail = ', '.join(str(x) for x in (inspection.get('parse_errors') or [])[:3]) or 'invalid netlist'
        return [f'PEX netlist parse failed: {detail}']

    exp_top = policy.get('top_subckt')
    if exp_top and str(inspection.get('top_subckt') or '').lower() != str(exp_top).lower():
        errors.append(f"top_subckt mismatch: expected {exp_top}, got {inspection.get('top_subckt')}")

    exp_mode = policy.get('mode')
    if exp_mode and inspection.get('observed_mode') != exp_mode:
        errors.append(f"expected PEX mode {exp_mode!r}, observed {inspection.get('observed_mode')!r}")

    if policy.get('require_devices', True) and int(inspection.get('device_count') or 0) <= 0:
        errors.append('PEX netlist contains zero intentional devices')

    if policy.get('forbid_dangling_stubs', True) and inspection.get('dangling_active_stubs'):
        stubs = ', '.join(str(x) for x in inspection['dangling_active_stubs'][:5])
        errors.append(f'dangling_active_stubs detected: {stubs}')

    if policy.get('forbid_severed_ports', True):
        allowed_disc = {str(p).lower() for p in (policy.get('allowed_disconnected_ports') or ())}
        bad_ports = [p for p in (inspection.get('severed_ports') or ()) if str(p).lower() not in allowed_disc]
        if bad_ports:
            errors.append(f"severed_ports detected: {', '.join(bad_ports[:5])}")

    if policy.get('forbid_unported_substrate', True) and inspection.get('unported_substrate_islands'):
        islands = ', '.join(str(x) for x in inspection['unported_substrate_islands'][:5])
        errors.append(f'unported_substrate_islands detected: {islands}')

    if 'min_parasitic_r_count' in policy:
        if int(inspection.get('parasitic_r_count') or 0) < int(policy['min_parasitic_r_count']):
            errors.append(
                f"parasitic_r_count {inspection.get('parasitic_r_count')} below minimum {policy['min_parasitic_r_count']}"
            )

    if 'min_inter_net_c_zf' in policy:
        if int(inspection.get('c_inter_net_zf') or 0) < int(policy['min_inter_net_c_zf']):
            errors.append(
                f"c_inter_net_zf {inspection.get('c_inter_net_zf')} below minimum {policy['min_inter_net_c_zf']}"
            )

    if policy.get('reference_netlist'):
        if not isinstance(reference_inspection, dict) or reference_inspection.get('ok') is not True:
            errors.append('missing or invalid reference_netlist PEX inspection')
        else:
            for key in ('interface_sha256', 'devices_sha256', 'r_collapsed_topology_sha256'):
                if inspection.get(key) != reference_inspection.get(key):
                    errors.append(f'reference_netlist mismatch on {key}')
            ref_c = int(reference_inspection.get('c_total_zf') or 0)
            obs_c = int(inspection.get('c_total_zf') or 0)
            if ref_c > 0:
                max_ppm = int(policy.get('max_c_drop_ppm', 50_000))
                if abs(obs_c - ref_c) * 1_000_000 > ref_c * max_ppm:
                    errors.append(
                        f'capacitance conservation violated vs reference_netlist: obs={obs_c} zF, ref={ref_c} zF, max_ppm={max_ppm}'
                    )
    return errors


_EXACT_COMPARE_FIELDS = (
    'observed_mode',
    'device_count',
    'parasitic_r_count',
    'parasitic_c_count',
    'r_total_uohm',
    'c_total_zf',
    'c_intra_net_zf',
    'c_inter_net_zf',
    'interface_sha256',
    'devices_sha256',
    'r_collapsed_topology_sha256',
    'r_values_sha256',
    'c_values_sha256',
    'electrical_sha256',
)


def compare_pex_inspections(
    left_diag: dict[str, Any] | None,
    right_diag: dict[str, Any] | None,
) -> dict[str, Any]:
    """Require strict zero-drift electrical multiset equivalence between two PEX inspections."""
    reasons: list[str] = []
    if not isinstance(left_diag, dict) or not isinstance(right_diag, dict):
        return {'ok': False, 'reasons': ['missing PEX diagnostics']}
    for label, diag in (('left', left_diag), ('right', right_diag)):
        if diag.get('schema') != PEX_DIAGNOSTICS_SCHEMA:
            reasons.append(f'{label}: unsupported PEX diagnostics schema')
        if diag.get('ok') is not True or diag.get('parse_errors'):
            reasons.append(f'{label}: PEX parse failed')
        if diag.get('isomorphism_certified', True) is not True:
            reasons.append(f'{label}: isomorphism unproved within search budget')
        if int(diag.get('device_count') or 0) <= 0:
            reasons.append(f'{label}: zero intentional devices')
        if diag.get('dangling_active_stubs'):
            reasons.append(f'{label}: dangling_active_stubs present')
        if diag.get('severed_ports'):
            reasons.append(f'{label}: severed_ports present')
        if diag.get('unported_substrate_islands'):
            reasons.append(f'{label}: unported_substrate_islands present')
    if reasons:
        return {'ok': False, 'reasons': reasons}
    for key in _EXACT_COMPARE_FIELDS:
        if left_diag.get(key) != right_diag.get(key):
            reasons.append(f'PEX mismatch on {key}')
    return {'ok': len(reasons) == 0, 'reasons': reasons}


def verify_bound_pex_diagnostics(
    layer0: dict[str, Any],
    pex_inspections: dict[str, dict[str, dict[str, Any]]],
    *,
    effective_plan: dict[str, Any] | None = None,
) -> None:
    """Independently bind archived SPICE files to declared review_evidence.pex_diagnostics (P0-01/P1-08)."""
    re_ev = layer0.get('review_evidence')
    if not isinstance(re_ev, dict):
        return
    archive = re_ev.get('archive') or {}
    nodes_map = archive.get('nodes') or {}
    l0_arts = layer0.get('tapeout_artifacts') or {}
    net_sha = l0_arts.get('extracted_netlist_sha256')
    declared = re_ev.get('pex_diagnostics')

    # Find every archived SPICE file matching extracted_netlist_sha256 (adopted netlist).
    adopted_hits: list[tuple[str, str]] = []
    if isinstance(net_sha, str) and len(net_sha) == 64:
        for nid in sorted(nodes_map):
            fmap = (nodes_map.get(nid) or {}).get('files') or {}
            for rel, meta in sorted(fmap.items()):
                if (isinstance(meta, dict) and meta.get('sha256') == net_sha
                        and is_spice_pex_filename(rel)):
                    adopted_hits.append((nid, rel))

    def _assert_safe(diag: Any, label: str) -> None:
        if (not isinstance(diag, dict) or diag.get('schema') != PEX_DIAGNOSTICS_SCHEMA
                or diag.get('ok') is not True or diag.get('parse_errors')
                or diag.get('isomorphism_certified', True) is not True):
            raise ValueError(f'PEX syntax/safety check failed for {label}')

    if declared is not None:
        if not isinstance(declared, dict):
            raise ValueError('review_evidence.pex_diagnostics must be an object')
        pex_node = str(declared.get('node') or '')
        relpath = str(declared.get('relpath') or '')
        prefix = f'{pex_node}/'
        if not pex_node or not relpath.startswith(prefix):
            raise ValueError('invalid review_evidence.pex_diagnostics node/relpath')
        pex_rel = relpath[len(prefix):]
        meta = ((nodes_map.get(pex_node) or {}).get('files') or {}).get(pex_rel)
        if not isinstance(meta, dict) or meta.get('relpath') != relpath or meta.get('sha256') != net_sha:
            raise ValueError('review_evidence.pex_diagnostics does not match archived extracted_netlist_sha256')
        recomputed = (pex_inspections.get(pex_node) or {}).get(pex_rel)
        _assert_safe(recomputed, relpath)
        assert isinstance(recomputed, dict)
        expected_entry: dict[str, Any] = {'node': pex_node, 'relpath': relpath, **recomputed}
        plan_obj = effective_plan if isinstance(effective_plan, dict) else (
            {'design_contract': re_ev['design_contract']} if isinstance(re_ev.get('design_contract'), dict) else {}
        )
        ref_name = ((plan_obj.get('design_contract') or {}).get('pex_policy') or {}).get('reference_netlist')
        if ref_name or 'reference_diagnostics' in declared:
            if not ref_name or not isinstance(declared.get('reference_diagnostics'), dict):
                raise ValueError('reference_diagnostics does not match configured reference_netlist')
            ref_recomp = (pex_inspections.get(pex_node) or {}).get(ref_name)
            _assert_safe(ref_recomp, f'{pex_node}/{ref_name}')
            assert isinstance(ref_recomp, dict)
            expected_entry['reference_diagnostics'] = {'relpath': f'{pex_node}/{ref_name}', **ref_recomp}
        if canonical(declared) != canonical(expected_entry):
            raise ValueError('review_evidence.pex_diagnostics does not match recomputed archive inspection')
    elif adopted_hits:
        for nid, rel in adopted_hits:
            _assert_safe((pex_inspections.get(nid) or {}).get(rel), f'{nid}/{rel}')
        raise ValueError('adopted SPICE netlist missing bound review_evidence.pex_diagnostics')


def compare_pex_netlists(
    left_text: str,
    right_text: str,
    *,
    expected_top: str | None = None,
    max_search_steps: int = _DEFAULT_ISO_BUDGET,
) -> dict[str, Any]:
    """Parse and strictly compare two SPICE PEX netlist texts for order-invariant equivalence."""
    left_diag = inspect_pex_netlist(left_text, expected_top=expected_top, max_search_steps=max_search_steps)
    right_diag = inspect_pex_netlist(right_text, expected_top=expected_top, max_search_steps=max_search_steps)
    return compare_pex_inspections(left_diag, right_diag)
