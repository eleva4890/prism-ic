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
_VALID_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_$.-]*$')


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
    enforce_model_allowlist = bool(allowed_prefixes or allowed_model_set)

    in_subckt = False
    current_subckt = ''
    subckt_names: list[str] = []
    instance_count = 0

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
            continue

        if elem_letter in allowed_ideal:
            instance_count += 1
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
            violations.extend(_check_negative_values(lineno, tokens, elem_letter))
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
        'violation_count': len(violations),
        'violations': violations[:64],
    }
    canonical(out)
    return out
