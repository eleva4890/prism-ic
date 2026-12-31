"""Pure SPICE PEX netlist inspection, topology bug detection, and order-invariant equivalence.

Contains zero I/O, zero floating-point arithmetic, and zero process-specific identifiers.
All parasitic values are parsed as exact reduced integer rationals (numerator, denominator)
and aggregated into exact integers (micro-ohms for resistance, zepto-farads for capacitance).
"""
from collections import defaultdict
from math import gcd
import re
from typing import Any

from .canonical import digest

PEX_DIAGNOSTICS_SCHEMA = 'prism.pex-diagnostics/v1'
SPICE_PEX_SUFFIXES = ('.spice', '.sp', '.pex', '.cdl', '.cir')
_NON_SPICE_NETLIST_SUFFIXES = ('.nl.v', '.pnl.v', '.v', '.sv')

_MAX_DIAG_LIST = 32
_MAX_EXPONENT = 100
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
_SKIP_DOT_CMDS = {
    '.option', '.options', '.param', '.params', '.lib', '.include', '.inc',
    '.temp', '.tran', '.dc', '.ac', '.op', '.save', '.print', '.plot',
    '.meas', '.measure', '.end', '.endl', '.model', '.nodeset', '.ic',
    '.four', '.noise', '.tf', '.pz', '.sens', '.alter', '.global_opt',
}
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
        (num, den), has_si = parsed
        return ['si' if has_si else 'raw', str(num), str(den)]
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
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in line:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch.isspace():
            if buf:
                tokens.append(''.join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append(''.join(buf))
    return tokens


def _logical_lines(text: str) -> list[str]:
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    out: list[str] = []
    in_control = False
    for raw in normalized.split('\n'):
        stripped = raw.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if in_control:
            if low == '.endc' or low.startswith('.endc '):
                in_control = False
            continue
        if low == '.control' or low.startswith('.control '):
            in_control = True
            continue
        if stripped.startswith('*'):
            continue
        cleaned = _strip_inline_comment(stripped).strip()
        if not cleaned:
            continue
        if cleaned.startswith('+'):
            cont = cleaned[1:].strip()
            if cont:
                if out:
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


def _split_device_tokens(
    tokens: list[str],
    *,
    is_subckt_inst: bool = False,
) -> tuple[list[str], list[tuple[str, Any]], str | None, dict[str, str]]:
    """Split device card arguments into positional, params, bracket_model, and pin_map."""
    positional: list[str] = []
    params: list[tuple[str, Any]] = []
    bracket_model: str | None = None
    pin_map: dict[str, str] = {}
    in_pins = False
    for tok in tokens:
        low = tok.lower()
        if is_subckt_inst and low == '$pins':
            in_pins = True
            continue
        if tok == '/' and is_subckt_inst:
            continue
        if tok.startswith('$[') and tok.endswith(']') and len(tok) > 3:
            bracket_model = tok[2:-1].lower()
            continue
        if '=' in tok and not (tok.startswith("'") or tok.startswith('"')):
            k, v = tok.split('=', 1)
            key = k.strip().lower()
            if in_pins:
                pin_map[key] = v.strip()
            else:
                if key.startswith('$'):
                    key = key[1:]
                params.append((key, _canon_param_value(v)))
            continue
        if in_pins:
            in_pins = False
        positional.append(tok)
    return positional, params, bracket_model, pin_map


def _parse_device_card(
    tokens: list[str],
) -> tuple[dict[str, Any] | None, str | None]:
    """Parse an intentional device card into (device_dict, error)."""
    if len(tokens) < 3:
        return None, f'short device card: {" ".join(tokens[:4])}'
    name = tokens[0]
    kind = name[0].lower()
    args = tokens[1:]
    positional, params, bracket_model, pin_map = _split_device_tokens(
        args, is_subckt_inst=(kind == 'x'),
    )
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
        if bracket_model is not None:
            pins = positional[:2]
            model = bracket_model
            for idx, extra in enumerate(positional[2:]):
                params.append((f'__pos{idx}', _canon_param_value(extra)))
        elif len(positional) >= 4 and _parse_spice_number(positional[3]) is None:
            pins = positional[:3]
            model = positional[3].lower()
            for idx, extra in enumerate(positional[4:]):
                params.append((f'__pos{idx}', _canon_param_value(extra)))
        elif len(positional) >= 3:
            pins = positional[:2]
            third = positional[2]
            if _parse_spice_number(third) is None:
                model = third.lower()
                for idx, extra in enumerate(positional[3:]):
                    params.append((f'__pos{idx}', _canon_param_value(extra)))
            else:
                model = f'__scalar_{kind}'
                params.append(('__val', _canon_param_value(third)))
                for idx, extra in enumerate(positional[3:]):
                    params.append((f'__pos{idx}', _canon_param_value(extra)))
        else:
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


def _is_wire_parasitic(tokens: list[str]) -> tuple[str, tuple[int, int]] | None:
    """Return (kind, (num, den)) only for exact 4-token scalar wire R or parasitic C."""
    if len(tokens) != 4:
        return None
    name, n1, n2, val_tok = tokens
    kind = name[0].lower()
    if kind not in ('r', 'c'):
        return None
    if '=' in n1 or '=' in n2 or '=' in val_tok:
        return None
    if n1.startswith('$[') or n2.startswith('$[') or val_tok.startswith('$['):
        return None
    if kind == 'r':
        rat = _parse_ohm(val_tok)
        return ('r', rat) if rat is not None else None
    rat = _parse_farad_zf(val_tok)
    return ('c', rat) if rat is not None else None


def _analyze_block(
    name: str,
    ports: list[str],
    cards: list[list[str]],
    globals_set: set[str],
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
    parse_errors: list[str] = []

    for tokens in cards:
        if not tokens:
            continue
        wire = _is_wire_parasitic(tokens)
        if wire is not None:
            wkind, rat = wire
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
    direct_r_vals: dict[str, list[tuple[int, int]]] = defaultdict(list)

    for n1, n2, rat in parasitic_r:
        r_total_rat = _add_rat(r_total_rat, rat)
        direct_r_vals[n1].append(rat)
        direct_r_vals[n2].append(rat)
        r1 = uf.find(n1)
        intra_r_sum[r1] = _add_rat(intra_r_sum[r1], rat)
        intra_r_cnt[r1] += 1

    for n1, n2, rat in parasitic_c:
        r1, r2 = uf.find(n1), uf.find(n2)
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
            devices[di]['kind'] in ('m', 'q', 'x') and len(devices[di]['pins']) == 4 and pi == 3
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

    # Order-invariant Weisfeiler-Lehman supernode signatures.
    color0: dict[str, str] = {}
    for sn in sorted(members):
        ms = members[sn]
        sn_ports: list[list[Any]] = []
        for m in sorted(ms):
            if _is_global(m):
                sn_ports.append(['GLOBAL', m])
            if m in port_index:
                sn_ports.append(['PORT', m, port_index[m]])
        pin_sigs = sorted([dev_base_sigs[di], pi] for di, pi in sn_pins.get(sn, []))
        ir = intra_r_sum[sn]
        ic = intra_c_sum[sn]
        color0[sn] = digest({
            'ports': sn_ports,
            'pins': pin_sigs,
            'intra_r': [intra_r_cnt[sn], *_rat_key(ir)],
            'intra_c': [intra_c_cnt[sn], *_rat_key(ic)],
        })

    color1: dict[str, str] = {}
    for sn in sorted(members):
        nbrs = sorted(
            [color0[other], *_rat_key((num, den))]
            for num, den, other in inter_c_edges.get(sn, [])
        )
        color1[sn] = digest({'c0': color0[sn], 'inter_c': nbrs})

    dev_color1: list[str] = [
        digest({
            'base': dev_base_sigs[di],
            'pins': [color1[uf.find(p)] for p in d['pins']],
        })
        for di, d in enumerate(devices)
    ]

    supernode_sig: dict[str, str] = {}
    for sn in sorted(members):
        pins1 = sorted([dev_color1[di], pi] for di, pi in sn_pins.get(sn, []))
        nbrs1 = sorted(
            [color1[other], *_rat_key((num, den))]
            for num, den, other in inter_c_edges.get(sn, [])
        )
        supernode_sig[sn] = digest({'c1': color1[sn], 'pins1': pins1, 'inter_c1': nbrs1})

    # Name-invariant raw endpoint anchor preserving intra-net RC placement.
    raw_anchor: dict[str, str] = {}
    for node in sorted(uf.parent):
        direct_port: list[Any] = []
        if _is_global(node):
            direct_port.append(['GLOBAL', node])
        if node in port_index:
            direct_port.append(['PORT', node, port_index[node]])
        d_pins = sorted([dev_color1[di], pi] for di, pi in direct_pins.get(node, []))
        d_r = sorted(_rat_key(rat) for rat in direct_r_vals.get(node, []))
        raw_anchor[node] = digest({
            'sn': supernode_sig[uf.find(node)],
            'port': direct_port,
            'pins': d_pins,
            'direct_r': d_r,
        })

    r_multiset = sorted(
        [
            supernode_sig[uf.find(n1)],
            sorted([raw_anchor[n1], raw_anchor[n2]]),
            *_rat_key(rat),
        ]
        for n1, n2, rat in parasitic_r
    )
    c_intra_multiset = []
    c_inter_multiset = []
    for n1, n2, rat in parasitic_c:
        r1, r2 = uf.find(n1), uf.find(n2)
        if r1 == r2:
            c_intra_multiset.append([
                supernode_sig[r1],
                sorted([raw_anchor[n1], raw_anchor[n2]]),
                *_rat_key(rat),
            ])
        else:
            c_inter_multiset.append([
                sorted([supernode_sig[r1], supernode_sig[r2]]),
                sorted([raw_anchor[n1], raw_anchor[n2]]),
                *_rat_key(rat),
            ])
    c_intra_multiset.sort()
    c_inter_multiset.sort()

    dev_multiset = sorted(
        [d['kind'], d['model'], len(d['pins']), d['params']]
        for d in devices
    )
    topo_devs = sorted(
        [dev_base_sigs[di], [supernode_sig[uf.find(p)] for p in d['pins']]]
        for di, d in enumerate(devices)
    )
    topo_ports = sorted(
        [
            supernode_sig[sn],
            sorted(
                (['GLOBAL', m] if _is_global(m) else ['PORT', m, str(port_index[m])])
                for m in members[sn]
                if _is_global(m) or m in port_index
            ),
        ]
        for sn in members
        if any(_is_global(m) or m in port_index for m in members[sn])
    )

    if parasitic_r:
        observed_mode = 'rc'
    elif parasitic_c:
        observed_mode = 'c_only'
    else:
        observed_mode = 'no_parasitics'

    return {
        'name': name,
        'ports': list(ports),
        'observed_mode': observed_mode,
        'device_count': len(devices),
        'parasitic_r_count': len(parasitic_r),
        'parasitic_c_count': len(parasitic_c),
        'r_total_uohm': _rat_to_scaled_int(r_total_rat, _UOHM_SCALE),
        'c_total_zf': _rat_to_scaled_int(c_total_rat, _ZF_SCALE),
        'c_intra_net_zf': _rat_to_scaled_int(c_intra_rat, _ZF_SCALE),
        'c_inter_net_zf': _rat_to_scaled_int(c_inter_rat, _ZF_SCALE),
        'dangling_active_stubs': sorted(set(dangling_stubs))[:_MAX_DIAG_LIST],
        'severed_ports': sorted(set(severed_ports))[:_MAX_DIAG_LIST],
        'unported_substrate_islands': sorted(set(unported_substrate))[:_MAX_DIAG_LIST],
        'parse_errors': parse_errors[:_MAX_DIAG_LIST],
        'interface_sha256': digest({'name': name.lower(), 'ports': [p.lower() for p in ports]}),
        'devices_sha256': digest(dev_multiset),
        'r_collapsed_topology_sha256': digest({'ports': topo_ports, 'devices': topo_devs}),
        'r_values_sha256': digest(r_multiset),
        'c_values_sha256': digest({'intra': c_intra_multiset, 'inter': c_inter_multiset}),
        'instantiated_subckts': sorted({d['model'] for d in devices if d['kind'] == 'x'}),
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
        'interface_sha256': empty_sha,
        'devices_sha256': empty_sha,
        'r_collapsed_topology_sha256': empty_sha,
        'r_values_sha256': empty_sha,
        'c_values_sha256': empty_sha,
        'electrical_sha256': empty_sha,
    }


def inspect_pex_netlist(text: str, *, expected_top: str | None = None) -> dict[str, Any]:
    """Parse a SPICE PEX netlist and return compact, order-invariant diagnostics."""
    if not isinstance(text, str):
        return _failed_inspection('netlist must be text')
    lines = _logical_lines(text)
    if not lines:
        return _failed_inspection('empty netlist')

    globals_set: set[str] = set()
    subckts: dict[str, tuple[str, list[str], list[list[str]]]] = {}
    subckt_order: list[str] = []
    flat_cards: list[list[str]] = []
    stack: list[tuple[str, str, list[str], list[list[str]]]] = []
    parse_errors: list[str] = []

    for line in lines:
        tokens = _tokenize_line(line)
        if not tokens:
            continue
        head = tokens[0].lower()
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
            for tok in tokens[2:]:
                if tok.lower() == 'params:' or '=' in tok:
                    break
                sc_ports.append(tok)
            stack.append((sc_name.lower(), sc_name, sc_ports, []))
            continue
        if head == '.ends':
            if not stack:
                parse_errors.append('unmatched .ends')
                continue
            key, sc_name, sc_ports, sc_cards = stack.pop()
            if key in subckts:
                parse_errors.append(f'duplicate .subckt: {sc_name}')
                continue
            subckts[key] = (sc_name, sc_ports, sc_cards)
            subckt_order.append(key)
            continue
        if head in _SKIP_DOT_CMDS or head.startswith('.'):
            continue
        if stack:
            stack[-1][3].append(tokens)
        else:
            flat_cards.append(tokens)

    if stack:
        parse_errors.append(f'unclosed .subckt: {stack[-1][1]}')

    analyzed: dict[str, dict[str, Any]] = {}
    for key in subckt_order:
        sc_name, sc_ports, sc_cards = subckts[key]
        analyzed[key] = _analyze_block(sc_name, sc_ports, sc_cards, globals_set)

    if not subckt_order:
        top_key = '$flat'
        analyzed[top_key] = _analyze_block('$flat', [], flat_cards, globals_set)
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
        top_key = roots[-1] if roots else subckt_order[-1]

    top = analyzed[top_key]
    child_keys = sorted(k for k in analyzed if k != top_key)

    all_errors = list(parse_errors)
    for k in [top_key, *child_keys]:
        all_errors.extend(analyzed[k]['parse_errors'])

    # Combine top and child subcircuit digests so helper edits cannot bypass equivalence.
    globals_sorted = sorted(globals_set)
    interface_sha = digest({
        'globals': globals_sorted,
        'top': top['interface_sha256'],
        'children': [[k, analyzed[k]['interface_sha256']] for k in child_keys],
    })
    devices_sha = digest({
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
        'observed_mode': top['observed_mode'],
        'device_count': top['device_count'],
        'parasitic_r_count': top['parasitic_r_count'],
        'parasitic_c_count': top['parasitic_c_count'],
        'r_total_uohm': top['r_total_uohm'],
        'c_total_zf': top['c_total_zf'],
        'c_intra_net_zf': top['c_intra_net_zf'],
        'c_inter_net_zf': top['c_inter_net_zf'],
    }
    electrical_sha = digest({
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
        'ok': len(all_errors) == 0,
        'top_subckt': top['name'],
        **totals,
        'dangling_active_stubs': top['dangling_active_stubs'],
        'severed_ports': top['severed_ports'],
        'unported_substrate_islands': top['unported_substrate_islands'],
        'parse_errors': all_errors[:_MAX_DIAG_LIST],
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


def compare_pex_netlists(
    left_text: str,
    right_text: str,
    *,
    expected_top: str | None = None,
) -> dict[str, Any]:
    """Parse and strictly compare two SPICE PEX netlist texts for order-invariant equivalence."""
    left_diag = inspect_pex_netlist(left_text, expected_top=expected_top)
    right_diag = inspect_pex_netlist(right_text, expected_top=expected_top)
    return compare_pex_inspections(left_diag, right_diag)
