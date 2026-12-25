"""Deterministic Undine xschem.render() -> canonical integer JSON & native SVG renderer.

Chip- and PDK-agnostic pure-stdlib projection of Undine's ``xschem.render()``
primitive dictionary (lines, boxes, polygons, arcs, wires, texts, colors, bbox).
All coordinates are stored as bounded integers scaled by ``scale`` (default 10)
so the payload complies strictly with PRISM canonical JSON (no floats).
"""
from __future__ import annotations

from collections import defaultdict
from html import escape
import math
import re
from typing import Any

SCHEMA = 'prism.xschem-svg/v1'

# Exact Undine DARK_COLORS palette (22 Xschem layers, Midnight Cyan & Teal harmony).
DEFAULT_COLORS: tuple[str, ...] = (
    '#000000', '#6fcfd9', '#4f6f78', '#cfe3e7', '#8fd6b5', '#e9929a',
    '#8ec9ee', '#f08a97', '#f2d58a', '#f5fbfc', '#d5a6e6', '#8fd6b5',
    '#6aa7ee', '#cdbb6e', '#b5d1c0', '#f0a7a0', '#c3e8a0', '#7fe0cf',
    '#c77bb5', '#d8d58a', '#ee8f86', '#f0c36a',
)

_HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
_LINE_H = 1.16

_MAX_LINES = 1500
_MAX_BOXES = 600
_MAX_POLYS = 400
_MAX_ARCS = 400
_MAX_WIRES = 600
_MAX_TEXTS = 500
_MAX_POLY_COORDS = 64
_COORD_LIMIT = 10_000_000


def _esc(text: object) -> str:
    return escape(str(text), quote=True)


def _scale_int(val: object, scale: int) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError('expected numeric coordinate')
    if not math.isfinite(val):
        raise ValueError('non-finite coordinate')
    out = int(round(float(val) * scale))
    if abs(out) > _COORD_LIMIT:
        raise ValueError('coordinate out of bounds')
    return out


def _bounded_int(val: object, lo: int = -_COORD_LIMIT, hi: int = _COORD_LIMIT) -> int:
    if type(val) is not int or not (lo <= val <= hi):
        raise ValueError('expected bounded integer')
    return val


def _sanitize_colors(raw_colors: object) -> list[str]:
    if not isinstance(raw_colors, list) or not raw_colors:
        return list(DEFAULT_COLORS)
    out: list[str] = []
    for idx, c in enumerate(raw_colors[:24]):
        if isinstance(c, str) and _HEX_COLOR_RE.fullmatch(c):
            out.append(c.lower())
        else:
            out.append(DEFAULT_COLORS[idx] if idx < len(DEFAULT_COLORS) else '#cccccc')
    return out


def normalize_xschem_render(raw: dict, *, title: str = '', scale: int = 10) -> dict:
    """Convert raw ``undine.schematics.xschem.render()`` dict into canonical integer JSON."""
    if not isinstance(raw, dict):
        raise ValueError('expected dict from xschem.render()')
    if type(scale) is not int or not (1 <= scale <= 100):
        raise ValueError('scale must be an integer in 1..100')

    raw_bbox = raw.get('bbox')
    if not isinstance(raw_bbox, list) or len(raw_bbox) != 4:
        raise ValueError('missing valid bbox')
    bbox = [_scale_int(v, scale) for v in raw_bbox]
    if bbox[2] < bbox[0]:
        bbox[0], bbox[2] = bbox[2], bbox[0]
    if bbox[3] < bbox[1]:
        bbox[1], bbox[3] = bbox[3], bbox[1]

    lines: list[list[int]] = []
    for item in (raw.get('lines') or [])[:_MAX_LINES]:
        if isinstance(item, (list, tuple)) and len(item) >= 5:
            layer = max(0, min(23, int(item[0])))
            lines.append([layer, _scale_int(item[1], scale), _scale_int(item[2], scale),
                          _scale_int(item[3], scale), _scale_int(item[4], scale)])

    boxes: list[list[int]] = []
    for item in (raw.get('boxes') or [])[:_MAX_BOXES]:
        if isinstance(item, (list, tuple)) and len(item) >= 5:
            layer = max(0, min(23, int(item[0])))
            fill = max(0, min(2, int(item[5]))) if len(item) >= 6 else 0
            boxes.append([layer, _scale_int(item[1], scale), _scale_int(item[2], scale),
                          _scale_int(item[3], scale), _scale_int(item[4], scale), fill])

    polys: list[list[object]] = []
    for item in (raw.get('polys') or [])[:_MAX_POLYS]:
        if isinstance(item, (list, tuple)) and len(item) >= 3 and isinstance(item[2], (list, tuple)):
            pts = item[2][:_MAX_POLY_COORDS]
            if len(pts) >= 4 and len(pts) % 2 == 0:
                layer = max(0, min(23, int(item[0])))
                fill = 1 if item[1] else 0
                polys.append([layer, fill, [_scale_int(v, scale) for v in pts]])

    arcs: list[list[int]] = []
    for item in (raw.get('arcs') or [])[:_MAX_ARCS]:
        if isinstance(item, (list, tuple)) and len(item) >= 6:
            layer = max(0, min(23, int(item[0])))
            fill = 1 if (len(item) >= 7 and item[6]) else 0
            arcs.append([
                layer,
                _scale_int(item[1], scale),
                _scale_int(item[2], scale),
                max(0, _scale_int(item[3], scale)),
                _scale_int(item[4], scale),
                _scale_int(item[5], scale),
                fill,
            ])

    wires: list[list[object]] = []
    for item in (raw.get('wires') or [])[:_MAX_WIRES]:
        if isinstance(item, (list, tuple)) and len(item) >= 4:
            bus = 1 if (len(item) >= 5 and bool(item[4])) else 0
            lab = str(item[5])[:64] if (len(item) >= 6 and item[5]) else ''
            wires.append([
                _scale_int(item[0], scale),
                _scale_int(item[1], scale),
                _scale_int(item[2], scale),
                _scale_int(item[3], scale),
                bus,
                lab,
            ])

    texts: list[dict[str, object]] = []
    for t in (raw.get('texts') or [])[:_MAX_TEXTS]:
        if not isinstance(t, dict) or not isinstance(t.get('s'), str):
            continue
        text_str = t['s'][:160]
        if not text_str.strip():
            continue
        texts.append({
            's': text_str,
            'x': _scale_int(t.get('x', 0), scale),
            'y': _scale_int(t.get('y', 0), scale),
            'rot': int(t.get('rot', 0)) & 3,
            'flip': 1 if t.get('flip') else 0,
            'size': max(1, _scale_int(t.get('size', 10), scale)),
            'layer': max(0, min(23, int(t.get('layer', 3)))),
            'hc': 1 if t.get('hc') else 0,
            'vc': 1 if t.get('vc') else 0,
            'bold': 1 if t.get('bold') else 0,
            'italic': 1 if t.get('italic') else 0,
        })

    insts = raw.get('insts')
    missing = raw.get('missing')
    return {
        'schema': SCHEMA,
        'title': (title or str(raw.get('title') or 'Undine Schematic'))[:120],
        'scale': scale,
        'bbox': bbox,
        'colors': _sanitize_colors(raw.get('colors')),
        'lines': lines,
        'boxes': boxes,
        'polys': polys,
        'arcs': arcs,
        'wires': wires,
        'texts': texts,
        'inst_count': len(insts) if isinstance(insts, list) else int(raw.get('inst_count', 0) or 0),
        'missing_count': len(missing) if isinstance(missing, (list, set)) else int(raw.get('missing_count', 0) or 0),
    }


def validate_xschem_doc(doc: object) -> dict:
    """Strictly validate an integer-only ``prism.xschem-svg/v1`` payload (fail-closed)."""
    if not isinstance(doc, dict) or doc.get('schema') != SCHEMA:
        raise ValueError('unsupported xschem schema')
    scale = _bounded_int(doc.get('scale'), 1, 100)
    raw_bbox = doc.get('bbox')
    if not isinstance(raw_bbox, list) or len(raw_bbox) != 4:
        raise ValueError('invalid bbox')
    bbox = [_bounded_int(v) for v in raw_bbox]
    if bbox[2] < bbox[0] or bbox[3] < bbox[1]:
        raise ValueError('inverted bbox')

    raw_colors = doc.get('colors')
    if not isinstance(raw_colors, list) or not (1 <= len(raw_colors) <= 24):
        raise ValueError('invalid colors')
    colors: list[str] = []
    for c in raw_colors:
        if not isinstance(c, str) or not _HEX_COLOR_RE.fullmatch(c):
            raise ValueError('invalid hex color')
        colors.append(c.lower())

    lines: list[list[int]] = []
    for row in (doc.get('lines') or [])[:_MAX_LINES]:
        if not isinstance(row, list) or len(row) != 5:
            raise ValueError('invalid line')
        lines.append([_bounded_int(row[0], 0, 23), *(_bounded_int(v) for v in row[1:5])])

    boxes: list[list[int]] = []
    for row in (doc.get('boxes') or [])[:_MAX_BOXES]:
        if not isinstance(row, list) or len(row) != 6:
            raise ValueError('invalid box')
        boxes.append([_bounded_int(row[0], 0, 23), *(_bounded_int(v) for v in row[1:5]), _bounded_int(row[5], 0, 2)])

    polys: list[list[object]] = []
    for row in (doc.get('polys') or [])[:_MAX_POLYS]:
        if not isinstance(row, list) or len(row) != 3 or not isinstance(row[2], list):
            raise ValueError('invalid poly')
        pts = row[2]
        if len(pts) < 4 or len(pts) > _MAX_POLY_COORDS or len(pts) % 2 != 0:
            raise ValueError('invalid poly points')
        polys.append([_bounded_int(row[0], 0, 23), _bounded_int(row[1], 0, 1), [_bounded_int(v) for v in pts]])

    arcs: list[list[int]] = []
    for row in (doc.get('arcs') or [])[:_MAX_ARCS]:
        if not isinstance(row, list) or len(row) != 7:
            raise ValueError('invalid arc')
        arcs.append([
            _bounded_int(row[0], 0, 23),
            _bounded_int(row[1]),
            _bounded_int(row[2]),
            _bounded_int(row[3], 0, _COORD_LIMIT),
            _bounded_int(row[4]),
            _bounded_int(row[5]),
            _bounded_int(row[6], 0, 1),
        ])

    wires: list[list[object]] = []
    for row in (doc.get('wires') or [])[:_MAX_WIRES]:
        if not isinstance(row, list) or len(row) != 6 or not isinstance(row[5], str):
            raise ValueError('invalid wire')
        wires.append([
            _bounded_int(row[0]), _bounded_int(row[1]), _bounded_int(row[2]), _bounded_int(row[3]),
            _bounded_int(row[4], 0, 1), row[5][:64],
        ])

    texts: list[dict[str, object]] = []
    for t in (doc.get('texts') or [])[:_MAX_TEXTS]:
        if not isinstance(t, dict) or not isinstance(t.get('s'), str):
            raise ValueError('invalid text')
        texts.append({
            's': t['s'][:160],
            'x': _bounded_int(t.get('x')),
            'y': _bounded_int(t.get('y')),
            'rot': _bounded_int(t.get('rot', 0), 0, 3),
            'flip': _bounded_int(t.get('flip', 0), 0, 1),
            'size': _bounded_int(t.get('size'), 1, _COORD_LIMIT),
            'layer': _bounded_int(t.get('layer', 3), 0, 23),
            'hc': _bounded_int(t.get('hc', 0), 0, 1),
            'vc': _bounded_int(t.get('vc', 0), 0, 1),
            'bold': _bounded_int(t.get('bold', 0), 0, 1),
            'italic': _bounded_int(t.get('italic', 0), 0, 1),
        })

    title = doc.get('title', 'Undine Schematic')
    if not isinstance(title, str):
        raise ValueError('invalid title')
    inst_count = _bounded_int(doc.get('inst_count', 0), 0, 10000)
    missing_count = _bounded_int(doc.get('missing_count', 0), 0, 10000)

    return {
        'schema': SCHEMA,
        'title': title[:120],
        'scale': scale,
        'bbox': bbox,
        'colors': colors,
        'lines': lines,
        'boxes': boxes,
        'polys': polys,
        'arcs': arcs,
        'wires': wires,
        'texts': texts,
        'inst_count': inst_count,
        'missing_count': missing_count,
    }


def _wire_junctions(wires: list[list[Any]]) -> list[tuple[int, int]]:
    """Detect T-junctions and 3+ way wire intersections matching schdraw.ts connectivity."""
    degree: dict[tuple[int, int], int] = defaultdict(int)
    endpoints: set[tuple[int, int]] = set()
    segs: list[tuple[int, int, int, int]] = []
    for w in wires:
        x1, y1, x2, y2 = int(w[0]), int(w[1]), int(w[2]), int(w[3])
        p1, p2 = (x1, y1), (x2, y2)
        degree[p1] += 1
        degree[p2] += 1
        endpoints.add(p1)
        endpoints.add(p2)
        segs.append((x1, y1, x2, y2))

    junctions: set[tuple[int, int]] = {pt for pt, cnt in degree.items() if cnt >= 3}
    for px, py in endpoints:
        if (px, py) in junctions:
            continue
        for x1, y1, x2, y2 in segs:
            if (px, py) == (x1, y1) or (px, py) == (x2, y2):
                continue
            if x1 == x2 == px and min(y1, y2) < py < max(y1, y2):
                junctions.add((px, py))
                break
            if y1 == y2 == py and min(x1, x2) < px < max(x1, x2):
                junctions.add((px, py))
                break
    return sorted(junctions)


def _text_box(t: dict[str, Any], w: float, h: float, scale: float) -> tuple[float, float, float, float]:
    """Exact port of Undine schdraw.ts textBox() / Xschem text_bbox()."""
    tx, ty = float(t['x']) / scale, float(t['y']) / scale
    x1, y1 = tx, ty
    r, f = int(t['rot']), int(t['flip'])
    if int(t['hc']):
        d = w / 2.0
        if r == 0:
            x1 += d if f else -d
        elif r == 1:
            y1 += d if f else -d
        elif r == 2:
            x1 += -d if f else d
        else:
            y1 += -d if f else d
    if int(t['vc']):
        d = h / 2.0
        if r == 0:
            y1 -= d
        elif r == 1:
            x1 += d
        elif r == 2:
            y1 += d
        else:
            x1 -= d
    px, py = x1 + w, y1 + h
    xx = 2.0 * tx - px if f else px
    if r == 0:
        rx, ry = xx, py
    elif r == 1:
        rx, ry = tx - py + ty, ty + xx - tx
    elif r == 2:
        rx, ry = 2.0 * tx - xx, 2.0 * ty - py
    else:
        rx, ry = tx + py - ty, ty - xx + tx
    return (min(x1, rx), min(y1, ry), max(x1, rx), max(y1, ry))


def render_xschem_svg(doc: dict, *, title: str = '') -> str:
    """Render a validated ``prism.xschem-svg/v1`` (or raw ``xschem.render()``) dict to standalone SVG."""
    norm = validate_xschem_doc(doc) if doc.get('schema') == SCHEMA else normalize_xschem_render(doc, title=title)
    scale = float(norm['scale'])
    colors: list[str] = norm['colors']

    def col(layer: int) -> str:
        return colors[layer] if 0 <= layer < len(colors) else '#cccccc'

    x0, y0, x1, y1 = (v / scale for v in norm['bbox'])
    bw = max(x1 - x0, 40.0)
    bh = max(y1 - y0, 40.0)
    pad = max(bw, bh) * 0.055 + 10.0
    vx, vy, vw, vh = x0 - pad, y0 - pad, bw + 2.0 * pad, bh + 2.0 * pad
    stroke_unit = max(vw, vh) / 860.0
    sw_sym = max(1.0, stroke_unit * 1.15)
    sw_wire = max(1.3, stroke_unit * 1.55)
    sw_bus = max(2.8, stroke_unit * 3.2)
    j_rad = max(2.2, stroke_unit * 2.4)
    label = title or norm['title']

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vx:.1f} {vy:.1f} {vw:.1f} {vh:.1f}" '
        f'role="img" aria-label="{_esc(label)}">',
        '<defs>',
        f'<pattern id="xsch-grid" width="{max(10.0, round(vw / 42.0)):.1f}" height="{max(10.0, round(vw / 42.0)):.1f}" patternUnits="userSpaceOnUse">',
        f'<circle cx="1" cy="1" r="{max(0.6, stroke_unit * 0.5):.2f}" fill="rgba(125,211,252,0.14)"/>',
        '</pattern></defs>',
        f'<rect x="{vx:.1f}" y="{vy:.1f}" width="{vw:.1f}" height="{vh:.1f}" fill="#071019"/>',
        f'<rect x="{vx:.1f}" y="{vy:.1f}" width="{vw:.1f}" height="{vh:.1f}" fill="url(#xsch-grid)"/>',
        '<g stroke-linecap="round" stroke-linejoin="round">',
    ]

    for layer, lx1, ly1, lx2, ly2 in norm['lines']:
        parts.append(
            f'<line x1="{lx1 / scale:.1f}" y1="{ly1 / scale:.1f}" '
            f'x2="{lx2 / scale:.1f}" y2="{ly2 / scale:.1f}" '
            f'stroke="{col(layer)}" stroke-width="{sw_sym:.2f}"/>'
        )

    for layer, bx1, by1, bx2, by2, fill in norm['boxes']:
        rx, ry = min(bx1, bx2) / scale, min(by1, by2) / scale
        rw, rh = abs(bx2 - bx1) / scale, abs(by2 - by1) / scale
        c = col(layer)
        if fill:
            fill_attr = f'fill="{c}" fill-opacity="{"1" if (layer == 5 or fill == 2) else "0.33"}"'
        else:
            fill_attr = 'fill="none"'
        parts.append(
            f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" '
            f'{fill_attr} stroke="{c}" stroke-width="{sw_sym:.2f}"/>'
        )

    for layer, fill, pts in norm['polys']:
        c = col(layer)
        pt_str = ' '.join(f'{pts[i] / scale:.1f},{pts[i + 1] / scale:.1f}' for i in range(0, len(pts), 2))
        tag = 'polygon' if fill else 'polyline'
        fill_attr = f'fill="{c}"' if fill else 'fill="none"'
        parts.append(f'<{tag} points="{pt_str}" {fill_attr} stroke="{c}" stroke-width="{sw_sym:.2f}"/>')

    for layer, cx_i, cy_i, r_i, a_i, b_i, fill in norm['arcs']:
        cx, cy, r = cx_i / scale, cy_i / scale, r_i / scale
        a, b = a_i / scale, b_i / scale
        c = col(layer)
        fill_attr = f'fill="{c}"' if fill else 'fill="none"'
        if r <= 0:
            continue
        if abs(b) >= 360.0:
            parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" {fill_attr} stroke="{c}" stroke-width="{sw_sym:.2f}"/>')
        else:
            a_rad = math.radians(a)
            e_rad = math.radians(a + b)
            sx, sy = cx + r * math.cos(a_rad), cy - r * math.sin(a_rad)
            ex, ey = cx + r * math.cos(e_rad), cy - r * math.sin(e_rad)
            large = 1 if abs(b) > 180.0 else 0
            sweep = 0 if b >= 0 else 1
            parts.append(
                f'<path d="M {sx:.1f} {sy:.1f} A {r:.1f} {r:.1f} 0 {large} {sweep} {ex:.1f} {ey:.1f}" '
                f'{fill_attr} stroke="{c}" stroke-width="{sw_sym:.2f}"/>'
            )

    wire_color = col(1)
    labeled_nets: set[str] = set()
    for wx1, wy1, wx2, wy2, bus, lab in norm['wires']:
        sw = sw_bus if bus else sw_wire
        x1_f, y1_f, x2_f, y2_f = wx1 / scale, wy1 / scale, wx2 / scale, wy2 / scale
        parts.append(
            f'<line x1="{x1_f:.1f}" y1="{y1_f:.1f}" '
            f'x2="{x2_f:.1f}" y2="{y2_f:.1f}" '
            f'stroke="{wire_color}" stroke-width="{sw:.2f}"/>'
        )
        if lab and lab not in labeled_nets and math.hypot(x2_f - x1_f, y2_f - y1_f) >= 40.0:
            labeled_nets.add(str(lab))
            mx = (x1_f + x2_f) / 2.0
            my = (y1_f + y2_f) / 2.0 - max(2.5, stroke_unit * 2.5)
            parts.append(
                f'<text x="{mx:.1f}" y="{my:.1f}" text-anchor="middle" fill="#8bb7c9" '
                f'font-size="{max(7.5, min(11.0, stroke_unit * 8.0)):.1f}" font-family="Consolas,monospace">{_esc(lab)}</text>'
            )

    for jx, jy in _wire_junctions(norm['wires']):
        parts.append(f'<circle cx="{jx / scale:.1f}" cy="{jy / scale:.1f}" r="{j_rad:.2f}" fill="{wire_color}"/>')

    for t in norm['texts']:
        fs = float(t['size']) / scale
        raw_lines = str(t['s']).split('\n')
        est_w = max((len(ln) for ln in raw_lines), default=1) * fs * 0.60
        est_h = len(raw_lines) * fs * _LINE_H
        bx1, by1, _, by2 = _text_box(t, est_w, est_h, scale)
        c = col(int(t['layer']))
        weight = ' font-weight="600"' if t['bold'] else ''
        style = ' font-style="italic"' if t['italic'] else ''
        rot = int(t['rot'])
        if rot & 1:
            transform = f' transform="translate({bx1:.1f} {by2:.1f}) rotate(-90)"'
        else:
            transform = f' transform="translate({bx1:.1f} {by1:.1f})"'
        parts.append(
            f'<g{transform} fill="{c}" font-family="Consolas,Segoe UI,sans-serif" '
            f'font-size="{fs:.1f}"{weight}{style}>'
        )
        for idx, line_txt in enumerate(raw_lines):
            ly = idx * fs * _LINE_H + fs * 0.92
            parts.append(f'<text x="0" y="{ly:.1f}">{_esc(line_txt)}</text>')
        parts.append('</g>')

    parts.append('</g></svg>')
    return ''.join(parts)
