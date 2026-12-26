"""Reusable SPICE subcircuit inclusion sanitizer and allowlist validator (V-16).

Pure functional core module (zero I/O, zero external dependencies, zero floats in output JSON):
Prevents SPICE testbench injection / reward-hacking (I2-02, I2-05) when a chip's oracle
includes a Builder-edited `.spice`/`.cdl` subcircuit file into a frozen testbench:
1. Rejects any non-comment statement outside `.subckt ... .ends` (blocks `.temp 27` or extra
   elements attached to testbench nets after `.ends`).
2. Rejects forbidden SPICE control/simulation/override directives anywhere (`.temp`, `.param`,
   `.option`/`.options`, `.model`, `.ic`, `.nodeset`, `.include`, `.lib`, `.alter`, `.meas`,
   `.control`, `.end`, `.tran`, `.ac`, `.dc`, `.op`, `.save`, `.print`, `.plot`, `.func`,
   `.global`, `.step`, etc.).
3. Rejects negative component values or negative numeric parameters (blocks negative resistance
   oscillator hacks like `Rneg a b -100` or `w=-1u`).
4. Enforces strict element/model allowlisting: by default only `X` subcircuit instances are
   allowed (blocking ideal `R`/`C`/`L`/`V`/`I`/controlled sources unless explicitly listed in
   `allowed_ideal_elements`), and optional `allowed_subckt_prefixes` / `allowed_models` restrict
   instantiated subcircuit/device models to verified PDK primitives.
"""
import re
from typing import Any

from .canonical import canonical

SPICE_GUARD_SCHEMA = 'prism.spice-guard/v1'

FORBIDDEN_DIRECTIVES = frozenset({
    '.temp',
    '.param',
    '.option',
    '.options',
    '.model',
    '.ic',
    '.nodeset',
    '.include',
    '.inc',
    '.lib',
    '.alter',
    '.meas',
    '.measure',
    '.control',
    '.endc',
    '.end',
    '.tran',
    '.ac',
    '.dc',
    '.op',
    '.save',
    '.print',
    '.plot',
    '.func',
    '.global',
    '.step',
    '.four',
    '.noise',
    '.pz',
    '.sens',
    '.tf',
    '.csparam',
    '.savebias',
    '.loadbias',
    '.title',
    '.probe',
    '.width',
    '.if',
    '.elseif',
    '.else',
    '.endif',
    '.shell',
    '.system',
})

_NEG_VALUE_RE = re.compile(
    r'^(?:-\s*(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?[A-Za-z]*|\{\s*-\s*[^}]+\})$'
)
_NEG_EXPR_RE = re.compile(r'^\{\s*-\s*(?:\d+(?:\.\d*)?|\.\d+)')
_NUM_TOKEN_RE = re.compile(r'^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?:meg|mil|[a-zA-Z])?$')
_SPICE_SCALAR_RE = re.compile(
    r'^\+?(\d+(?:\.\d*)?|\.\d+)(?:[eE]([+-]?\d+))?(meg|mil|[a-zA-Z]*)$',
    re.IGNORECASE,
)
_VALID_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_$.-]*$')
_FORBIDDEN_TEMP_PARAMS = frozenset({'dtemp', 'temp', 'trise'})
_RAIL_NET_RE = re.compile(r'^(?:0|gnd\w*|vss\w*|vdd\w*|agnd\w*|dgnd\w*|avss\w*|dvss\w*|avdd\w*|dvdd\w*|vcc\w*|vee\w*|sub\w*)$', re.IGNORECASE)

_SPICE_UNIT_EXP = {
    'a': -18,
    'f': -15,
    'p': -12,
    'n': -9,
    'u': -6,
    'm': -3,
    'k': 3,
    'meg': 6,
    'g': 9,
    't': 12,
}


def _parse_spice_cap_ff(token: str) -> int | None:
    """Parse a positive SPICE capacitance token into exact integer femtofarads (rounding up non-zero)."""
    tok = token.strip()
    if not tok or tok.startswith(('{', "'", '"', '-')):
        return None
    m = _SPICE_SCALAR_RE.match(tok)
    if not m:
        return None
    num_str, exp_str, suffix = m.group(1), m.group(2), (m.group(3) or '').lower()
    if '.' in num_str:
        whole, frac = num_str.split('.', 1)
        digits = (whole + frac).lstrip('0') or '0'
        frac_len = len(frac)
    else:
        digits = num_str.lstrip('0') or '0'
        frac_len = 0
    mantissa = int(digits)
    exp10 = (int(exp_str) if exp_str else 0) - frac_len

    suf_exp = 0
    if suffix:
        if suffix.startswith('meg'):
            suf_exp = 6
        elif suffix == 'mil':
            return None
        elif suffix[0] in _SPICE_UNIT_EXP:
            suf_exp = _SPICE_UNIT_EXP[suffix[0]]
        elif suffix in ('farad', 'farads'):
            suf_exp = 0
        else:
            return None
    exp10 += suf_exp
    if mantissa == 0:
        return 0
    shift = exp10 + 15  # target unit: femtofarads (1e-15 F)
    if shift >= 0:
        if shift > 30:
            return 10**30
        return mantissa * (10 ** shift)
    denom = 10 ** (-shift)
    return (mantissa + denom - 1) // denom


def _parse_positive_multiplier(val: str) -> int | None:
    """Parse an integer or simple positive scalar multiplier `m=<N>` (rounded up)."""
    tok = val.strip()
    if not tok or tok.startswith(('{', "'", '"', '-')):
        return None
    m = _SPICE_SCALAR_RE.match(tok)
    if not m or (m.group(3) and m.group(3).lower() not in ('k', 'meg')):
        return None
    num_str, exp_str, suffix = m.group(1), m.group(2), (m.group(3) or '').lower()
    if '.' in num_str:
        whole, frac = num_str.split('.', 1)
        digits = (whole + frac).lstrip('0') or '0'
        frac_len = len(frac)
    else:
        digits = num_str.lstrip('0') or '0'
        frac_len = 0
    mantissa = int(digits)
    exp10 = (int(exp_str) if exp_str else 0) - frac_len + (3 if suffix == 'k' else (6 if suffix == 'meg' else 0))
    if mantissa <= 0:
        return None
    if exp10 >= 0:
        if exp10 > 12:
            return 10**12
        return mantissa * (10 ** exp10)
    denom = 10 ** (-exp10)
    return max(1, (mantissa + denom - 1) // denom)


def _is_expr_token(val: str) -> bool:
    v = val.strip()
    return (v.startswith('{') and '}' in v) or (v.startswith("'") and v.endswith("'") and len(v) >= 2)


def _check_element_params(
    lineno: int,
    tokens: list[str],
    *,
    forbid_expr_params: bool,
    allowed_element_params: set[str],
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    for tok in tokens[1:]:
        if '=' in tok:
            key, val = tok.split('=', 1)
            k_low = key.strip().lower()
            v_clean = val.strip()
            if k_low in _FORBIDDEN_TEMP_PARAMS:
                violations.append({
                    'line': lineno,
                    'code': 'temperature_override_param',
                    'message': f'temperature-spoofing parameter {key}={v_clean} is forbidden on {tokens[0]}',
                })
            if allowed_element_params and k_low not in allowed_element_params:
                violations.append({
                    'line': lineno,
                    'code': 'disallowed_element_param',
                    'message': f'parameter {key!r} is not in allowed_element_params on {tokens[0]}',
                })
            if forbid_expr_params and _is_expr_token(v_clean):
                violations.append({
                    'line': lineno,
                    'code': 'forbidden_expression_param',
                    'message': f'expression parameter {key}={v_clean} is forbidden on {tokens[0]}',
                })
        elif forbid_expr_params and _is_expr_token(tok):
            violations.append({
                'line': lineno,
                'code': 'forbidden_expression_param',
                'message': f'expression value {tok} is forbidden on {tokens[0]}',
            })
    return violations


def _strip_inline_comment(line: str) -> str:
    """Strip inline SPICE comments (`$` or `;`) outside single/double quotes."""
    in_quote: str | None = None
    for idx, ch in enumerate(line):
        if in_quote:
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch in ('$', ';'):
            return line[:idx]
    return line


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Join `+` continuation lines while preserving starting 1-indexed line numbers."""
    logical: list[tuple[int, str]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith('*'):
            continue
        cleaned = _strip_inline_comment(raw).strip()
        if not cleaned:
            continue
        if cleaned.startswith('+'):
            cont = cleaned[1:].strip()
            if not logical:
                logical.append((lineno, cleaned))
            elif cont:
                prev_no, prev_text = logical[-1]
                logical[-1] = (prev_no, f'{prev_text} {cont}')
        else:
            logical.append((lineno, cleaned))
    return logical


def _extract_x_model(tokens: list[str]) -> str | None:
    """Return the subcircuit/model name from an `X...` instance token list."""
    # Format: Xname n1 n2 ... subckt_name [param=val ...]
    non_kv = [tok for tok in tokens[1:] if '=' not in tok]
    if len(non_kv) < 2:
        return None
    return non_kv[-1]


def _check_negative_values(lineno: int, tokens: list[str], elem_letter: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    # Check key=value parameters on all elements
    for tok in tokens[1:]:
        if '=' in tok:
            key, val = tok.split('=', 1)
            v_clean = val.strip()
            if _NEG_VALUE_RE.match(v_clean) or _NEG_EXPR_RE.match(v_clean):
                violations.append({
                    'line': lineno,
                    'code': 'negative_parameter',
                    'message': f'negative parameter value forbidden: {key}={v_clean}',
                })
    # For primitive 2-terminal/passive/source elements (R/C/L/V/I/G/E/F/H), check positional value tokens
    if elem_letter in ('R', 'C', 'L', 'V', 'I', 'E', 'G', 'F', 'H', 'B'):
        positional = [tok for tok in tokens[1:] if '=' not in tok]
        # Skip instance nodes (typically first 2 positional tokens) and inspect value tokens
        for val_tok in positional[2:]:
            if _NEG_VALUE_RE.match(val_tok) or _NEG_EXPR_RE.match(val_tok):
                violations.append({
                    'line': lineno,
                    'code': 'negative_value',
                    'message': f'negative component value forbidden on {tokens[0]}: {val_tok}',
                })
    return violations


def validate_spice_subckt(
    text: str,
    *,
    expected_subckt: str | None = None,
    allowed_subckt_prefixes: tuple[str, ...] = (),
    allowed_models: tuple[str, ...] = (),
    allowed_ideal_elements: tuple[str, ...] = (),
    allow_multiple_subckts: bool = False,
    max_ideal_cap_ff: int | None = None,
    max_total_ideal_cap_ff: int | None = None,
    max_ideal_count: int | None = None,
    forbid_signal_ideal_cap: bool = False,
    forbid_expr_params: bool = False,
    allowed_element_params: tuple[str, ...] = (),
    max_bytes: int = 262_144,
) -> dict[str, Any]:
    """Validate a Builder-supplied SPICE subcircuit file against strict zero-injection rules.

    Returns a canonical `prism.spice-guard/v1` dictionary (`ok: bool`, `violations: [...]`).
    """
    if not isinstance(text, str):
        raise ValueError('spice netlist must be str')
    violations: list[dict[str, Any]] = []
    raw_bytes = text.encode('utf-8', errors='replace')
    if len(raw_bytes) > max_bytes:
        violations.append({
            'line': 1,
            'code': 'file_too_large',
            'message': f'netlist exceeds max_bytes ({len(raw_bytes)} > {max_bytes})',
        })
        out = {
            'schema': SPICE_GUARD_SCHEMA,
            'ok': False,
            'subckt_name': '',
            'subckt_names': [],
            'instance_count': 0,
            'ideal_instance_count': 0,
            'total_ideal_cap_ff': 0,
            'violation_count': len(violations),
            'violations': violations,
        }
        canonical(out)
        return out

    if '\x00' in text:
        violations.append({'line': 1, 'code': 'nul_byte', 'message': 'NUL byte forbidden in SPICE netlist'})

    allowed_ideal = {c.strip().upper() for c in allowed_ideal_elements if c and c.strip()}
    allowed_prefixes = tuple(p.strip().lower() for p in allowed_subckt_prefixes if p and p.strip())
    allowed_model_set = {m.strip().lower() for m in allowed_models if m and m.strip()}
    allowed_param_set = {p.strip().lower() for p in allowed_element_params if p and p.strip()}
    enforce_model_allowlist = bool(allowed_prefixes or allowed_model_set)
    exp_low = expected_subckt.strip().lower() if isinstance(expected_subckt, str) and expected_subckt.strip() else ''

    in_subckt = False
    current_subckt = ''
    subckt_names: list[str] = []
    seen_subckt_low: set[str] = set()
    instance_count = 0
    ideal_instance_count = 0
    total_ideal_cap_ff = 0

    for lineno, line in _logical_lines(text):
        tokens = line.split()
        if not tokens:
            continue
        head = tokens[0]
        head_low = head.lower()

        if head_low.startswith('.'):
            if head_low == '.subckt':
                if in_subckt:
                    violations.append({
                        'line': lineno,
                        'code': 'nested_subckt',
                        'message': f'nested .subckt forbidden inside {current_subckt}',
                    })
                    continue
                if len(tokens) < 3 or not _VALID_IDENT_RE.match(tokens[1]):
                    violations.append({
                        'line': lineno,
                        'code': 'malformed_subckt',
                        'message': 'malformed .subckt header (requires name and at least one port)',
                    })
                    continue
                if any('=' in tok for tok in tokens[2:]):
                    violations.append({
                        'line': lineno,
                        'code': 'subckt_params_forbidden',
                        'message': 'parameter defaults on .subckt header are forbidden; use explicit device sizing',
                    })
                in_subckt = True
                current_subckt = tokens[1]
                cur_low = current_subckt.lower()
                if cur_low in seen_subckt_low:
                    violations.append({
                        'line': lineno,
                        'code': 'duplicate_subckt',
                        'message': f'duplicate .subckt definition {current_subckt!r} is forbidden',
                    })
                if enforce_model_allowlist and cur_low != exp_low:
                    if cur_low in allowed_model_set or any(cur_low.startswith(p) for p in allowed_prefixes):
                        violations.append({
                            'line': lineno,
                            'code': 'shadowed_pdk_subckt',
                            'message': (
                                f'DUT .subckt {current_subckt!r} shadows an allowlisted PDK primitive/prefix'
                            ),
                        })
                seen_subckt_low.add(cur_low)
                subckt_names.append(current_subckt)
                if not allow_multiple_subckts and len(subckt_names) > 1:
                    violations.append({
                        'line': lineno,
                        'code': 'multiple_subckts',
                        'message': f'unexpected extra .subckt {current_subckt!r} (only one top .subckt allowed)',
                    })
                continue

            if head_low == '.ends':
                if not in_subckt:
                    violations.append({
                        'line': lineno,
                        'code': 'unmatched_ends',
                        'message': '.ends without matching .subckt',
                    })
                    continue
                if len(tokens) >= 2 and tokens[1].lower() != current_subckt.lower():
                    violations.append({
                        'line': lineno,
                        'code': 'ends_name_mismatch',
                        'message': f'.ends {tokens[1]!r} does not match .subckt {current_subckt!r}',
                    })
                in_subckt = False
                current_subckt = ''
                continue

            code = 'forbidden_directive' if head_low in FORBIDDEN_DIRECTIVES else 'unknown_directive'
            violations.append({
                'line': lineno,
                'code': code,
                'message': f'SPICE dot-directive {head!r} is forbidden in DUT subcircuit files',
            })
            continue

        if not in_subckt:
            violations.append({
                'line': lineno,
                'code': 'statement_outside_subckt',
                'message': f'element/statement {head!r} outside .subckt ... .ends is forbidden',
            })
            continue

        elem_letter = head[0].upper()
        if elem_letter == 'X':
            instance_count += 1
            model_name = _extract_x_model(tokens)
            if not model_name:
                violations.append({
                    'line': lineno,
                    'code': 'malformed_instance',
                    'message': f'malformed subcircuit instance {head!r}',
                })
            else:
                ml = model_name.lower()
                is_internal = any(s.lower() == ml for s in subckt_names)
                if enforce_model_allowlist and not is_internal:
                    ok_model = (ml in allowed_model_set) or any(ml.startswith(p) for p in allowed_prefixes)
                    if not ok_model:
                        violations.append({
                            'line': lineno,
                            'code': 'disallowed_model',
                            'message': f'instance {head!r} uses non-allowlisted model/subckt {model_name!r}',
                        })
            violations.extend(_check_negative_values(lineno, tokens, elem_letter))
            violations.extend(
                _check_element_params(
                    lineno,
                    tokens,
                    forbid_expr_params=forbid_expr_params,
                    allowed_element_params=allowed_param_set,
                )
            )
            continue

        if elem_letter in allowed_ideal:
            instance_count += 1
            if elem_letter not in ('M', 'D', 'Q', 'J'):
                ideal_instance_count += 1
            if enforce_model_allowlist and elem_letter in ('M', 'D', 'Q', 'J'):
                non_kv = [tok for tok in tokens[1:] if '=' not in tok]
                m_idx = 4 if elem_letter == 'M' else (3 if elem_letter in ('Q', 'J') else 2)
                if len(non_kv) <= m_idx:
                    violations.append({
                        'line': lineno,
                        'code': 'malformed_instance',
                        'message': f'malformed {elem_letter} device {head!r}',
                    })
                else:
                    dev_model = non_kv[m_idx].lower()
                    ok_model = (dev_model in allowed_model_set) or any(dev_model.startswith(p) for p in allowed_prefixes)
                    if not ok_model:
                        violations.append({
                            'line': lineno,
                            'code': 'disallowed_model',
                            'message': f'device {head!r} uses non-allowlisted model {non_kv[m_idx]!r}',
                        })
            # V-16: Ideal capacitor value, multiplier m=, total cap, and signal-to-signal guards
            if elem_letter == 'C':
                pos_toks = [tok for tok in tokens[1:] if '=' not in tok]
                kv_map = {
                    tok.split('=', 1)[0].strip().lower(): tok.split('=', 1)[1].strip()
                    for tok in tokens[1:]
                    if '=' in tok
                }
                if forbid_signal_ideal_cap and len(pos_toks) >= 2:
                    n1, n2 = pos_toks[0], pos_toks[1]
                    if not (_RAIL_NET_RE.match(n1) or _RAIL_NET_RE.match(n2)):
                        violations.append({
                            'line': lineno,
                            'code': 'signal_to_signal_ideal_cap',
                            'message': (
                                f'ideal capacitor {head!r} between signal nets ({n1}, {n2}) is forbidden; '
                                'one terminal must tie to a ground/supply rail or use a PDK MIM capacitor'
                            ),
                        })
                cap_tok = pos_toks[2] if len(pos_toks) >= 3 else kv_map.get('c', '')
                base_ff = _parse_spice_cap_ff(cap_tok) if cap_tok else None
                mult_val = 1
                if 'm' in kv_map:
                    parsed_m = _parse_positive_multiplier(kv_map['m'])
                    if parsed_m is None:
                        if max_ideal_cap_ff is not None or max_total_ideal_cap_ff is not None:
                            violations.append({
                                'line': lineno,
                                'code': 'unparseable_ideal_multiplier',
                                'message': f'cannot verify multiplier m={kv_map["m"]} on ideal capacitor {head!r}',
                            })
                    else:
                        mult_val = parsed_m
                if base_ff is None:
                    if max_ideal_cap_ff is not None or max_total_ideal_cap_ff is not None:
                        violations.append({
                            'line': lineno,
                            'code': 'unparseable_ideal_value',
                            'message': f'cannot verify capacitance value {cap_tok!r} on ideal capacitor {head!r}',
                        })
                else:
                    eff_ff = base_ff * mult_val
                    total_ideal_cap_ff += eff_ff
                    if max_ideal_cap_ff is not None and eff_ff > max_ideal_cap_ff:
                        violations.append({
                            'line': lineno,
                            'code': 'ideal_cap_exceeds_limit',
                            'message': (
                                f'ideal capacitor {head!r} effective value {eff_ff} fF (m={mult_val}) '
                                f'exceeds max_ideal_cap_ff={max_ideal_cap_ff} fF'
                            ),
                        })
            violations.extend(_check_negative_values(lineno, tokens, elem_letter))
            violations.extend(
                _check_element_params(
                    lineno,
                    tokens,
                    forbid_expr_params=forbid_expr_params,
                    allowed_element_params=allowed_param_set,
                )
            )
            continue

        violations.append({
            'line': lineno,
            'code': 'disallowed_element',
            'message': (
                f'element {head!r} (type {elem_letter!r}) is not in the allowed device list '
                f'(use PDK X-subcircuit primitives; ideal elements forbidden)'
            ),
        })
        violations.extend(_check_negative_values(lineno, tokens, elem_letter))
        violations.extend(
            _check_element_params(
                lineno,
                tokens,
                forbid_expr_params=forbid_expr_params,
                allowed_element_params=allowed_param_set,
            )
        )

    if max_ideal_count is not None and ideal_instance_count > max_ideal_count:
        violations.append({
            'line': 1,
            'code': 'ideal_count_exceeds_limit',
            'message': f'ideal passive/source count {ideal_instance_count} exceeds max_ideal_count={max_ideal_count}',
        })
    if max_total_ideal_cap_ff is not None and total_ideal_cap_ff > max_total_ideal_cap_ff:
        violations.append({
            'line': 1,
            'code': 'total_ideal_cap_exceeds_limit',
            'message': (
                f'total ideal capacitance {total_ideal_cap_ff} fF exceeds '
                f'max_total_ideal_cap_ff={max_total_ideal_cap_ff} fF'
            ),
        })

    if in_subckt:
        violations.append({
            'line': len(text.splitlines()) or 1,
            'code': 'unterminated_subckt',
            'message': f'.subckt {current_subckt!r} was not closed with .ends',
        })

    if not subckt_names:
        violations.append({
            'line': 1,
            'code': 'missing_subckt',
            'message': 'file contains no .subckt definition',
        })
    elif expected_subckt:
        if not any(s.lower() == expected_subckt.lower() for s in subckt_names):
            violations.append({
                'line': 1,
                'code': 'unexpected_subckt_name',
                'message': f'expected .subckt {expected_subckt!r}, found {subckt_names}',
            })

    out = {
        'schema': SPICE_GUARD_SCHEMA,
        'ok': len(violations) == 0,
        'subckt_name': subckt_names[0] if subckt_names else '',
        'subckt_names': subckt_names,
        'instance_count': instance_count,
        'ideal_instance_count': ideal_instance_count,
        'total_ideal_cap_ff': total_ideal_cap_ff,
        'violation_count': len(violations),
        'violations': violations[:64],
    }
    canonical(out)
    return out
