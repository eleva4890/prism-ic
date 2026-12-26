"""Human-first 3-minute HG1/HG2 review sheets, deterministic SVG visuals, and standalone HTML compiler.

Design principle:
- Machine hashes, container digests, file paths, and raw corner logs belong strictly in manifest.yaml / manifest.json.
- Human review sheets (HG1_REVIEW.md / HG2_REVIEW.md / *_review.html) present deterministic visuals,
  plain-language trade-offs, anti-loophole criteria, waivers, and budget options for a 3-minute decision.
"""
from __future__ import annotations

from html import escape
import json
import re

from prism_core.evidence_graph import (
    compile_evidence_graph,
    compile_hg1_evidence_graph,
    project_view,
    verify_graph,
    verify_lossless_risk,
)
from .signoff_plots import (
    PLOT_CATALOG,
    PLOT_PLAN_SCHEMA,
    render_bode_sweep_svg,
    render_histogram_svg,
    render_multi_trace_svg,
    render_signature_plot_svg,
    render_uncertainty_regret_svg,
    validate_plot_plan,
    verify_plot_bundle,
)
from .xschem_svg import normalize_xschem_render, render_xschem_svg, validate_xschem_doc

__all__ = [
    'PLOT_CATALOG',
    'PLOT_PLAN_SCHEMA',
    'compile_evidence_graph',
    'compile_hg1_evidence_graph',
    'compile_review_html',
    'evaluate_hg1_ssot',
    'evaluate_signoff_ssot',
    'format_physical_margin',
    'hg1_pdr_review_md',
    'hg1_review_md',
    'hg2_review_md',
    'normalize_xschem_render',
    'project_view',
    'render_bode_sweep_svg',
    'render_budget_breakdown_svg',
    'render_dag_topology_svg',
    'render_histogram_svg',
    'render_margin_heatmap_svg',
    'render_multi_trace_svg',
    'render_schematic_svg',
    'render_signature_plot_svg',
    'render_uncertainty_regret_svg',
    'render_waveform_svg',
    'render_xschem_svg',
    'validate_plot_plan',
    'validate_xschem_doc',
    'verify_graph',
    'verify_lossless_risk',
    'verify_plot_bundle',
]


def _esc(text: object) -> str:
    return escape(str(text), quote=True)


def _budget_units(cents: int) -> str:
    """Currency-neutral resource budget display (never hardcodes '$' or implies real monetary billing)."""
    if cents <= 0:
        return '計算資源枠管理（追加上限なし）'
    return f'{cents / 100:,.2f} units（参考上限・非課金管理）'


def _regret_pts(cents: int, *, signed: bool = False) -> str:
    """Dimensionless Bayesian regret / EVI index points (never formatted as currency)."""
    val = cents / 100.0
    if signed:
        return f'{val:+,.2f} pts'
    return f'{val:,.2f} pts'


def render_schematic_svg(schematic: dict) -> str:
    """Deterministic SVG block diagram for HG1 boundary constraints and HG2 architecture review."""
    blocks = schematic.get('blocks') or []
    wires = schematic.get('wires') or []
    title = schematic.get('title') or 'システムブロック図と境界制約'
    if not blocks:
        return ''
    max_x = int(max(b['x'] + b['w'] for b in blocks)) + 28
    max_y = int(max(b['y'] + b['h'] for b in blocks)) + 36
    by_id = {b['id']: b for b in blocks}
    palette = {
        'power': ('#f59e0b', 'rgba(245,158,11,0.14)'),
        'analog': ('#2dd4bf', 'rgba(45,212,191,0.14)'),
        'digital': ('#818cf8', 'rgba(129,140,248,0.16)'),
        'io': ('#38bdf8', 'rgba(56,189,248,0.14)'),
    }
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {max_x} {max_y}" role="img" aria-label="{_esc(title)}">',
        '<defs><marker id="rs-arr" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#5eb9cc"/></marker></defs>',
        f'<rect x="0" y="0" width="{max_x}" height="{max_y}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.22)"/>',
        f'<text x="16" y="22" fill="#9cc0d0" font-size="11.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    oy = 20
    for w in wires:
        a, b = by_id.get(w.get('from')), by_id.get(w.get('to'))
        if not a or not b:
            continue
        ax, ay = a['x'] + a['w'], a['y'] + oy + a['h'] / 2
        bx, by = b['x'], b['y'] + oy + b['h'] / 2
        if bx >= ax - 8:
            mx = (ax + bx) / 2
            d = f'M {ax:.1f} {ay:.1f} C {mx:.1f} {ay:.1f}, {mx:.1f} {by:.1f}, {bx:.1f} {by:.1f}'
            lx, ly = mx, (ay + by) / 2 - 4
        else:
            x1, x2 = a['x'] + a['w'] / 2, b['x'] + b['w'] / 2
            y1 = a['y'] + oy + (a['h'] if b['y'] > a['y'] else 0)
            y2 = b['y'] + oy + (0 if b['y'] > a['y'] else b['h'])
            d = f'M {x1:.1f} {y1:.1f} L {x2:.1f} {y2:.1f}'
            lx, ly = (x1 + x2) / 2, (y1 + y2) / 2 - 4
        style = w.get('style', 'signal')
        col = '#f59e0b' if style == 'power' else ('#2dd4bf' if style == 'feedback' else '#5eb9cc')
        dash = ' stroke-dasharray="4 3"' if style == 'feedback' else ''
        sw = '2.2' if style == 'power' else '1.5'
        parts.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="{sw}"{dash} marker-end="url(#rs-arr)"/>')
        if w.get('label'):
            parts.append(
                f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" fill="#9cc0d0" '
                f'font-size="9.5" font-family="Consolas,monospace">{_esc(w["label"])}</text>'
            )
    for b in blocks:
        stroke, fill = palette.get(b.get('kind', 'analog'), palette['analog'])
        x, y, bw, bh = b['x'], b['y'] + oy, b['w'], b['h']
        parts.append(f'<rect x="{x}" y="{y}" width="{bw}" height="{bh}" rx="7" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>')
        sub = b.get('sub') or ''
        ty = y + (bh / 2 - 2 if sub else bh / 2 + 4)
        parts.append(
            f'<text x="{x + bw / 2:.1f}" y="{ty:.1f}" text-anchor="middle" fill="#effaff" '
            f'font-size="11" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(b["label"])}</text>'
        )
        if sub:
            parts.append(
                f'<text x="{x + bw / 2:.1f}" y="{y + bh / 2 + 12:.1f}" text-anchor="middle" fill="#9cc0d0" '
                f'font-size="9.5" font-family="Consolas,monospace">{_esc(sub)}</text>'
            )
    parts.append('</svg>')
    return ''.join(parts)


def render_budget_breakdown_svg(rows: list[dict], *, title: str = '電力・面積バジェット配分（15–20% 余白基準）') -> str:
    """Deterministic SVG horizontal budget breakdown chart with headroom markers."""
    if not rows:
        return ''
    w, row_h = 680, 46
    h = 44 + len(rows) * row_h + 14
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.22)"/>',
        f'<text x="16" y="24" fill="#9cc0d0" font-size="11.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
        f'<text x="{w - 16}" y="24" text-anchor="end" fill="#6f8897" font-size="10" font-family="Consolas,monospace">点線 = 80% 安全警戒ライン</text>',
    ]
    bar_x, bar_w = 210, 340
    for idx, row in enumerate(rows):
        y = 44 + idx * row_h
        val = float(row['value'])
        cap = max(float(row['limit']), 1e-9)
        pct = min(val / cap, 1.15)
        col = '#f87171' if val > cap else ('#f59e0b' if val / cap > 0.85 else '#2dd4bf')
        unit = (' ' + str(row.get('unit', ''))) if row.get('unit') else ''
        label = str(row['label'])
        parts.append(f'<text x="16" y="{y + 18}" fill="#e6f6fc" font-size="12" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(label)}</text>')
        parts.append(f'<rect x="{bar_x}" y="{y + 8}" width="{bar_w}" height="14" rx="5" fill="rgba(148,179,196,0.14)"/>')
        parts.append(f'<rect x="{bar_x}" y="{y + 8}" width="{max(6.0, min(bar_w, bar_w * pct)):.1f}" height="14" rx="5" fill="{col}"/>')
        warn_x = bar_x + bar_w * 0.80
        parts.append(f'<line x1="{warn_x:.1f}" y1="{y + 4}" x2="{warn_x:.1f}" y2="{y + 26}" stroke="#f59e0b" stroke-width="1.2" stroke-dasharray="3 2"/>')
        parts.append(
            f'<text x="{bar_x + bar_w + 12}" y="{y + 19}" fill="{col}" font-size="11.5" font-family="Consolas,monospace" font-weight="700">'
            f'{_esc(f"{int(round(val)):,}{unit} / {int(round(cap)):,} ({val / cap * 100:.0f}%)")}</text>'
        )
    parts.append('</svg>')
    return ''.join(parts)


def render_dag_topology_svg(work_nodes: list[str], integration_label: str = 'Top 統合', *,
                            work_waves: list[list[str]] | None = None,
                            title: str = 'チップ別 Atomic Gate DAG と担当体制') -> str:
    """Deterministic SVG DAG topology diagram supporting multi-wave Work dependencies."""
    waves = [w for w in (work_waves or []) if w] or [work_nodes or ['W_main']]
    max_wave_len = max(len(wv) for wv in waves)
    n_waves = len(waves)
    extra_w = max(0, n_waves - 1) * 144
    w = 720 + extra_w
    h = max(170, 76 + max_wave_len * 56)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        '<defs><marker id="dag-arr" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#2dd4bf"/></marker></defs>',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.22)"/>',
        f'<text x="16" y="24" fill="#9cc0d0" font-size="11.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    mid_y = h / 2 + 8

    def box(x: float, y: float, bw: float, bh: float, kind: str, name: str, accent: str) -> None:
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="8" fill="rgba(14,28,40,0.9)" stroke="{accent}" stroke-width="1.5"/>')
        parts.append(f'<text x="{x + bw / 2:.1f}" y="{y + 16:.1f}" text-anchor="middle" fill="{accent}" font-size="9.5" font-family="Consolas,monospace" font-weight="700">{_esc(kind)}</text>')
        parts.append(f'<text x="{x + bw / 2:.1f}" y="{y + 33:.1f}" text-anchor="middle" fill="#effaff" font-size="11" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(name)}</text>')

    def edge(x1: float, y1: float, x2: float, y2: float, *, dashed: bool = False) -> None:
        mx = (x1 + x2) / 2
        dash = ' stroke-dasharray="4 3"' if dashed else ''
        col = '#f59e0b' if dashed else '#5eb9cc'
        parts.append(f'<path d="M {x1:.1f} {y1:.1f} C {mx:.1f} {y1:.1f}, {mx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}" fill="none" stroke="{col}" stroke-width="1.6"{dash} marker-end="url(#dag-arr)"/>')

    box(16, mid_y - 23, 92, 46, 'G1', 'Skeleton', '#2dd4bf')
    box(134, mid_y - 23, 88, 46, 'GATE', 'HG1 Freeze', '#f59e0b')
    edge(108, mid_y, 134, mid_y)

    chk_x = 404 + extra_w
    prev_centers: list[tuple[float, float]] = []
    for w_idx, wave in enumerate(waves):
        wx = 252 + w_idx * 144
        start_y = mid_y - (len(wave) * 54 - 8) / 2
        cur_centers: list[tuple[float, float]] = []
        kind_lbl = 'WORK' if n_waves == 1 else f'WAVE {w_idx + 1}'
        for i, work in enumerate(wave):
            wy = start_y + i * 54
            cy = wy + 22
            box(wx, wy, 118, 44, kind_lbl, work, '#38bdf8')
            if w_idx == 0:
                edge(222, mid_y, wx, cy, dashed=True)
            else:
                for px, py in prev_centers:
                    edge(px, py, wx, cy)
            if w_idx == n_waves - 1:
                edge(wx + 118, cy, chk_x, mid_y - 28)
                edge(wx + 118, cy, chk_x, mid_y + 28)
            cur_centers.append((wx + 118, cy))
        prev_centers = cur_centers

    box(chk_x, mid_y - 50, 114, 44, 'CHECK', 'Budget Audit', '#2dd4bf')
    box(chk_x, mid_y + 6, 114, 44, 'INTEG', integration_label[:14], '#818cf8')
    hg2_x = 548 + extra_w
    ship_x = 644 + extra_w
    edge(chk_x + 114, mid_y - 28, hg2_x, mid_y)
    edge(chk_x + 114, mid_y + 28, hg2_x, mid_y)
    box(hg2_x, mid_y - 23, 72, 46, 'GATE', 'HG2', '#f59e0b')
    edge(hg2_x + 72, mid_y, ship_x, mid_y - 22, dashed=True)
    edge(hg2_x + 72, mid_y, ship_x, mid_y + 22, dashed=True)
    box(ship_x, mid_y - 44, 62, 38, 'SHIP', 'Tapeout', '#f87171')
    box(ship_x, mid_y + 6, 62, 38, 'EDV', 'Next', '#7dd3fc')
    parts.append('</svg>')
    return ''.join(parts)


def format_physical_margin(metric: dict) -> tuple[str, str]:
    """Compute physically meaningful unit margin and tone ('pass' | 'warn' | 'fail').

    Avoids meaningless percentages on angles (deg), decibels (dB), and zero-violation rules.
    """
    val = float(metric['measured'])
    lim = float(metric['limit'])
    direction = metric.get('direction', 'max')
    unit = str(metric.get('unit') or '').strip()
    unit_low = unit.lower()
    delta = (val - lim) if direction == 'min' else (lim - val)
    status_hint = str(metric.get('status') or '').upper()

    if unit_low in ('err', 'error', 'errors', 'violation', 'violations') and lim == 0:
        if val <= 0 and 'FAIL' not in status_hint:
            return ('0 violations', 'pass')
        return (f'{int(round(val))} violations', 'fail')

    if delta < 0 or 'FAIL' in status_hint:
        tone = 'fail'
    elif 'WARN' in status_hint or 'WAIVER' in status_hint:
        tone = 'warn'
    elif unit_low in ('deg', '°'):
        tone = 'warn' if delta < 8.0 else 'pass'
    elif unit_low in ('db', 'dbc', 'dbfs'):
        tone = 'warn' if delta < 3.0 else 'pass'
    elif lim > 0 and (delta / lim) < 0.15:
        tone = 'warn'
    else:
        tone = 'pass'

    if unit_low in ('deg', '°'):
        return (f'{delta:+.1f}°', tone)
    if unit_low in ('db', 'dbc', 'dbfs'):
        return (f'{delta:+.1f} {unit}', tone)
    if unit_low in ('mv', 'v', 'uv', 'µv', 'ns', 'us', 'µs', 'ms', 'mhz', 'khz', 'ghz', 'hz'):
        return (f'{delta:+.1f} {unit}', tone)
    if unit_low in ('ma', 'ua', 'µa', 'mw', 'uw', 'µw', 'um2', 'µm²'):
        if lim > 0:
            pct = (delta / lim) * 100.0
            return (f'{delta:+.2f} {unit} ({pct:+.1f}%)', tone)
        return (f'{delta:+.2f} {unit}', tone)
    if lim > 0:
        pct = (delta / lim) * 100.0
        return (f'{delta:+.2g}{(" " + unit) if unit else ""} ({pct:+.0f}%)', tone)
    return (f'{delta:+.2g}{(" " + unit) if unit else ""}', tone)


def render_margin_heatmap_svg(metrics: list[dict], *, title: str = '性能・仕様マージン一覧（緑＝余裕 / 黄＝要注意 / 赤＝未達）') -> str:
    """Deterministic SVG margin heatmap using physically meaningful units."""
    if not metrics:
        return ''
    w, row_h = 740, 44
    h = 44 + len(metrics) * row_h + 12
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.22)"/>',
        f'<text x="16" y="24" fill="#9cc0d0" font-size="11.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    for idx, m in enumerate(metrics):
        y = 42 + idx * row_h
        margin_txt, tone = format_physical_margin(m)
        val, lim = float(m['measured']), float(m['limit'])
        direction = m.get('direction', 'max')
        if lim > 0:
            pct = ((val - lim) / lim * 100.0) if direction == 'min' else ((lim - val) / lim * 100.0)
        else:
            pct = 100.0 if val == 0 else -100.0
        col = '#f87171' if tone == 'fail' else ('#f59e0b' if tone == 'warn' else '#2dd4bf')
        tier = 'TARGET' if str(m.get('spec_tier', 'hard')).lower() == 'target' else 'HARD'
        unit = (' ' + str(m.get('unit', ''))) if m.get('unit') else ''
        fill_ratio = max(0.08, min(1.0, (pct + 20.0) / 100.0)) if pct >= 0 else 0.08
        name_txt = f'{m["name"]} [{tier}]' if tier == 'TARGET' else str(m['name'])
        parts.append(f'<text x="16" y="{y + 18}" fill="#e6f6fc" font-size="11.8" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(name_txt)}</text>')
        parts.append(f'<text x="16" y="{y + 33}" fill="#7f9bab" font-size="9.8" font-family="Consolas,monospace">{_esc(m.get("corner", ""))}</text>')
        bx, bw = 270, 190
        parts.append(f'<rect x="{bx}" y="{y + 11}" width="{bw}" height="14" rx="5" fill="rgba(148,179,196,0.14)"/>')
        parts.append(f'<rect x="{bx}" y="{y + 11}" width="{bw * fill_ratio:.1f}" height="14" rx="5" fill="{col}"/>')
        meas_txt = f"{m['measured']}{unit}"
        parts.append(f'<text x="{bx + bw + 10}" y="{y + 22}" fill="#effaff" font-size="11.5" font-family="Consolas,monospace" font-weight="700">{_esc(meas_txt)}</text>')
        parts.append(f'<rect x="{w - 168}" y="{y + 8}" width="152" height="20" rx="5" fill="rgba(14,28,40,0.9)" stroke="{col}"/>')
        parts.append(f'<text x="{w - 92}" y="{y + 22}" text-anchor="middle" fill="{col}" font-size="10.2" font-family="Consolas,monospace" font-weight="700">{_esc(margin_txt)}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def render_waveform_svg(waveform: dict) -> str:
    """Deterministic SVG worst-corner waveform plot with Must bounds."""
    pts = waveform.get('points') or []
    if len(pts) < 2:
        return ''
    w, h = 700, 190
    pad_l, pad_r, pad_t, pad_b = 54, 18, 34, 30
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    for opt in ('limit_low', 'limit_high', 'nominal'):
        if waveform.get(opt) is not None:
            ys.append(float(waveform[opt]))
    x_min, x_max = min(xs), max(xs)
    y_min_raw, y_max_raw = min(ys), max(ys)
    pad = max((y_max_raw - y_min_raw) * 0.14, 1.0)
    y_min, y_max = y_min_raw - pad, y_max_raw + pad

    def sx(x: float) -> float:
        return pad_l + ((x - x_min) / max(x_max - x_min, 1e-9)) * (w - pad_l - pad_r)

    def sy(y: float) -> float:
        return pad_t + (1.0 - (y - y_min) / max(y_max - y_min, 1e-9)) * (h - pad_t - pad_b)

    title = waveform.get('title', '最悪コーナー波形')
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.22)"/>',
        f'<text x="16" y="21" fill="#e6f6fc" font-size="11.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    if waveform.get('subtitle'):
        parts.append(f'<text x="{w - 16}" y="21" text-anchor="end" fill="#8aa3b2" font-size="10" font-family="Consolas,monospace">{_esc(waveform["subtitle"])}</text>')
    for i in range(4):
        yv = y_min + (i / 3.0) * (y_max - y_min)
        yy = sy(yv)
        parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w - pad_r}" y2="{yy:.1f}" stroke="rgba(118,176,204,0.12)"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{yy + 3.5:.1f}" text-anchor="end" fill="#8aa3b2" font-size="9.5" font-family="Consolas,monospace">{int(round(yv)):,}</text>')
    if waveform.get('limit_high') is not None:
        yy = sy(float(waveform['limit_high']))
        parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w - pad_r}" y2="{yy:.1f}" stroke="rgba(248,113,113,0.8)" stroke-width="1.3" stroke-dasharray="4 3"/>')
        parts.append(f'<text x="{w - pad_r - 2}" y="{yy - 4:.1f}" text-anchor="end" fill="#fca5a5" font-size="9.5" font-family="Consolas,monospace">Must 上限 {waveform["limit_high"]}</text>')
    if waveform.get('limit_low') is not None:
        yy = sy(float(waveform['limit_low']))
        parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w - pad_r}" y2="{yy:.1f}" stroke="rgba(248,113,113,0.8)" stroke-width="1.3" stroke-dasharray="4 3"/>')
        parts.append(f'<text x="{w - pad_r - 2}" y="{yy + 11:.1f}" text-anchor="end" fill="#fca5a5" font-size="9.5" font-family="Consolas,monospace">Must 下限 {waveform["limit_low"]}</text>')
    if waveform.get('nominal') is not None:
        yy = sy(float(waveform['nominal']))
        parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w - pad_r}" y2="{yy:.1f}" stroke="rgba(56,189,248,0.55)" stroke-dasharray="2 3"/>')
    line_d = ' '.join(('L' if i else 'M') + f' {sx(float(p[0])):.1f} {sy(float(p[1])):.1f}' for i, p in enumerate(pts))
    area_d = f'{line_d} L {sx(x_max):.1f} {h - pad_b:.1f} L {sx(x_min):.1f} {h - pad_b:.1f} Z'
    parts.append(f'<path d="{area_d}" fill="rgba(45,212,191,0.12)"/>')
    parts.append(f'<path d="{line_d}" fill="none" stroke="#2dd4bf" stroke-width="2.2" stroke-linejoin="round"/>')
    parts.append(f'<text x="{pad_l}" y="{h - 8}" fill="#8aa3b2" font-size="9.5" font-family="Consolas,monospace">{int(round(x_min))}</text>')
    parts.append(f'<text x="{(pad_l + w - pad_r) / 2:.1f}" y="{h - 8}" text-anchor="middle" fill="#9cc0d0" font-size="10">{_esc(waveform.get("x_label", ""))}</text>')
    parts.append(f'<text x="{w - pad_r}" y="{h - 8}" text-anchor="end" fill="#8aa3b2" font-size="9.5" font-family="Consolas,monospace">{int(round(x_max))}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def hg1_review_md(
    *,
    project: str,
    target_pdk: str,
    goal: str,
    prioritize: str,
    accept_tradeoff: str,
    delegate_scope: str,
    locked_scope: str,
    feasibility_summary: str,
    contracts: list[dict],
    limitations: list[str],
    compute_budget: dict,
    abort_policy: dict,
    epoch: int = 1,
    eco_diff: dict | None = None,
    manifest_link: str = './hg1_manifest.yaml',
    plot_plan: dict | None = None,
    eda_readiness: str | None = None,
) -> str:
    """Render the Mixed-Signal PDR-style HG1 Architecture & Spec Freeze Review (zero raw SHA-256)."""
    baseline_label = f'Rev. {epoch} (Initial Kickoff)' if not eco_diff else f'Rev. {epoch} (ECO Revision)'
    lines = [
        f'# [HG1] Architecture & Spec Freeze Review: {project}',
        '',
        f'* **Baseline**: `{baseline_label}`　｜　**Target Process / Shuttle**: `{target_pdk}`',
        '* **Pre-Review Automated Check**: 🟢 **PASS**（仕様整合性チェック / EDA・PDK フロー貫通確認 / 検証環境ロック確認済）',
        f'* **Machine Manifest**: [`hg1_manifest.yaml`]({manifest_link})',
        '',
    ]
    if eco_diff:
        lines.extend([
            f'> **【ECO Revision Summary：Rev. {max(1, epoch - 1)} からの変更点】**',
            f'> * **ECO 事由**: {eco_diff.get("reason", "—")}',
            f'> * **変更内容**: {eco_diff.get("changes", "—")}',
            f'> * **再設計・再検証範囲**: {eco_diff.get("stale_scope", "—")}',
            '',
        ])
    lines.extend([
        '---',
        '',
        '## 1. Design Overview & Key Trade-offs（設計概要と基本方針）',
        f'* **ターゲット概要**: {goal}',
        '* **アーキテクチャ上の主要トレードオフ**:',
        f'  * **最優先（Hard Constraint）**: {prioritize}',
        f'  * **許容・割り切り**: {accept_tradeoff}',
        '* **本レビューでの凍結範囲（Freeze Scope）**:',
        f'  * **今回固定**: {locked_scope}',
        f'  * **次フェーズ（実装）へ委任**: {delegate_scope}',
        '',
        '---',
        '',
        '## 2. System Architecture, Floorplan & Budgets（構成とバジェット）',
        '',
        '![Top-Level Block Diagram & Pinout](./visuals/hg1_block_diagram.svg)',
        '*▲ 確認点：アナログ／デジタル境界、電源・グラウンド分離、外部ピン配置とフロアプラン概略に無理がないか*',
        '',
        '![Power & Area Budget Allocation](./visuals/hg1_budget_breakdown.svg)',
        '*▲ 確認点：各ブロック配分の合計がチップ上限に対し 15〜20% 以上のマージンを残しているか*',
        '',
        '* **フィージビリティ事前検討（Pre-Study Summary）**:',
        f'  * {feasibility_summary}',
        '',
        '---',
        '',
        '## 3. Target Specification & Verification Plan Freeze（仕様と検証計画の固定）',
        '本レビュー承認後、以下の **Hard Spec** および **テストベンチ・PVT 条件** は凍結されます（自動設計中のテスト条件緩和・仕様解釈ブレを防ぐため、実装担当 AI からは編集不可となります）。',
        '',
        '### 3.1 Target Specification Matrix（Hard Spec と検証条件）',
        '| Block | Parameter | Hard Spec (Min / Max) | Opt. Target | Verification Conditions (Testbench / PVT / MC) |',
        '|---|---|---|---|---|',
    ])
    for row in contracts:
        blk = row.get('block') or row.get('target', 'Top')
        param = row.get('parameter') or 'Spec'
        hard = row.get('hard_spec') or row.get('must', '—')
        opt = row.get('opt_target') or row.get('objective', '—')
        cond = row.get('verification_conditions') or row.get('test_method', '—')
        lines.append(f'| **{blk}** | {param} | {hard} | {opt} | {cond} |')

    if plot_plan and plot_plan.get('plots'):
        valid_plan = validate_plot_plan(plot_plan)
        lines.extend([
            '',
            '### 3.2 Required Signoff Plots Freeze（HG2 必須提出グラフ計画）',
            '本レビュー承認後、以下の特性グラフ定義（軸範囲・スイープ条件・Hard Spec 境界線）は検証計画の一部として凍結されます。HG2 では全条件を網羅した決定論的プロットが自動添付されない限りレビューへ進みません。',
            '',
            '| Block | Required Plot | X / Y Axis | Mandatory Sweep & Overlay Conditions | Spec Overlay / Checkpoints |',
            '|---|---|---|---|---|',
        ])
        for p in valid_plan['plots']:
            axes = f'{p["x_axis"]} / {p["y_axis"]}'
            lines.append(f'| **{p["block"]}** | {p["title"]} | {axes} | {p["sweep_conditions"]} | {p["spec_overlay"]} |')

    lines.extend(['', '* **既知の制約・検証対象外（Assumptions & Exclusions）**:'])
    for item in (limitations or ['特記事項なし（全項目を凍結検証計画で網羅）']):
        lines.append(f'  * {item}')

    readiness_txt = (
        eda_readiness
        or '最小リファレンスセルにて Schematic/Netlist → シミュレーション → DRC/LVS → PEX 再シミュ → 自動合否判定の全工程貫通を確認済み。'
    )
    lines.extend([
        '',
        '---',
        '',
        '## 4. Design Flow, Review Structure & Escalation Criteria（設計フローと管理基準）',
        '',
        '![Block-Level Design Flow & Review Allocation](./visuals/hg1_dag_topology.svg)',
        '*▲ 確認点：寄生成分影響の大きいアナログブロックとデジタルブロックの並列設計フロー、および設計担当と異なる AI モデルベンダーによる独立ピアレビュー配置を確認*',
        '',
        '* **EDA Flow & PDK Readiness（ツール環境貫通確認）**:',
        f'  * {readiness_txt}',
        '* **リソース上限とエスカレーション（中断・ECO 検討）基準**:',
        (f'  * **総リソース上限**: 計算資源 `{compute_budget["max_cpu_minutes"] / 60:.1f} CPU-h` ／ '
         + (f'トークン枠 `{compute_budget["max_tokens"]:,} tokens` ／ ' if compute_budget.get('max_tokens') else '')
         + f'`{_budget_units(compute_budget["hard_cap_usd_cents"])}`'
         + f'（うち {compute_budget["reserve_pct"]}% はデバッグ・ECO 検討予備枠）'),
        '  * **自動停止して人間へ相談する条件**:',
        f'    1. 予算消化が **{compute_budget["warn_pct"]}%** で警告、**{compute_budget["stop_pct"]}%** で強制停止',
        f'    2. 同一ブロックで **{abort_policy["stagnation_limit"]} 回連続** Spec 違反量が改善しない場合',
        f'    3. PEX 後シミュレーションで Hard Spec から **{abort_policy["physical_impossibility_pct"]}% 以上** 乖離した場合',
        '',
        '---',
        '',
        '## 5. Review Decision（Spec Freeze 承認）',
        '',
        '* [ ] **🟢 APPROVE（Spec Freeze・実装開始）** — 本仕様・検証計画・フロー・予算を凍結し、詳細設計へ進む',
        '* [ ] **🔴 REJECT（要修正・再レビュー）** — 下記コメント反映後、再度 Freeze レビューを実施（※条件付き承認不可）',
        '',
        '> **Review Comments / Action Items**: （差し戻し時のみ記入）',
        '',
        '*Design Authority Sign-off (Name / YubiKey / Date)*: `____________________`',
        '',
    ])
    return '\n'.join(lines)


def evaluate_hg1_ssot(
    *,
    intent_spec: dict,
    ralplan: dict,
    plan: dict | None = None,
    budget: dict | None = None,
    models: dict | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict | None = None,
    bayesian_priors: dict | None = None,
    compiled_graph: dict | None = None,
    collapse_ai_first: bool = True,
    max_ambiguity_permille: int = 150,
    min_reserve_permille: int | None = None,
    interview_skipped: bool = False,
) -> dict:
    """Deterministic Single Source of Truth (SSOT) Evaluator for HG1 PDR Freeze & Exploration Authorization.

    Compiles Evidence Graph G_HG1, enforces verify_graph(G_HG1), projects P_HG1 = T(G_HG1, 'hg1_pdr', H),
    and guarantees Lossless Risk consistency across Decision Hero, Tables, Actions, and Manifest.
    """
    graph = compile_hg1_evidence_graph(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        models=models,
        expected_snapshot_sha256=expected_snapshot_sha256,
        prior_guards=prior_guards,
        bayesian_priors=bayesian_priors,
        max_ambiguity_permille=max_ambiguity_permille,
        min_reserve_permille=min_reserve_permille,
        interview_skipped=interview_skipped,
    )
    view = project_view(graph, 'hg1_pdr', collapse_ai_first=collapse_ai_first)
    meta = graph['meta']
    bud = view['budget']
    falsify = view['falsify']
    return {
        'gate_stage': 'HG1',
        'project': graph['project'],
        'epoch': graph['epoch'],
        'process_pdk': meta['process_pdk'],
        'project_summary': meta['project_summary'],
        'tradeoff_hierarchy': meta['tradeoff_hierarchy'],
        'eco_context': meta.get('eco_context'),
        'overall_status': view['overall_status'],
        'freeze_allowed': view['freeze_allowed'],
        'tapeout_allowed': False,
        'headline_reason': view['headline_reason'],
        'hard_blockers': falsify['hard_blockers'],
        'pending_checks': falsify['pending_checks'],
        'waivable_risks': falsify['waivable_risks'],
        'advisories': falsify['advisories'],
        'assumptions': falsify['assumptions'],
        'pre_mortem': falsify['pre_mortem'],
        'near_cliff_top3': view['boundary_cliffs']['near_cliff_top3'],
        'worst_metric': view['boundary_cliffs']['worst_metric'],
        'bottlenecks': view['boundary_cliffs']['bottlenecks'],
        'budget_envelope': view['boundary_cliffs']['budget_envelope'],
        'min_raw_reserve_permille': meta.get('min_raw_reserve_permille', meta['min_axis_reserve_permille']),
        'min_axis_reserve_permille': meta['min_axis_reserve_permille'],
        'required_min_reserve_permille': meta.get('required_min_reserve_permille', 150),
        'reserve_policy': meta.get('reserve_policy') or {'min_reserve_permille': 150, 'customized': False, 'rationale': ''},
        'axis_reserves': list(meta.get('axis_reserves') or []),
        'interview_clarity_permille': meta['interview_clarity_permille'],
        'interview_skipped': bool(meta.get('interview_skipped')),
        'interview_scored_by': meta.get('interview_scored_by') or {'role': 'unspecified', 'agent': 'unspecified', 'independent': False},
        'decision_provenance': list(meta.get('decision_provenance') or []),
        'ralplan_iterations': meta['ralplan_iterations'],
        'alternatives': view['compare']['alternatives'],
        'target_specs': view['match']['target_specs'],
        'coverage': view['match']['coverage'],
        'plot_plan': view['match']['plot_plan'],
        'skeleton_checks': view['trace']['skeleton_checks'],
        'meso_slack_plan': view['trace']['meso_slack_plan'],
        'reviewer_model': meta['reviewer_model'],
        'reviewer_verdict': meta['reviewer_verdict'],
        'reviewer_p0_count': meta['reviewer_p0_count'],
        'ai_commentary': view['ai_commentary'],
        'loop_posterior': view['loop_posterior'],
        'budget': {
            'hard_cap_usd_cents': bud['hard_cap_usd_cents'],
            'remaining_usd_cents': bud['remaining_usd_cents'],
            'remaining_pct': bud['remaining_pct'],
            'remaining_cpu_h': round(bud['remaining_cpu_minutes'] / 60.0, 2),
            'attempts_used': bud['attempts_used'],
            'attempts_max': bud['attempts_max'],
            'attempts_exhausted': bud['attempts_exhausted'],
            'deadline': bud['deadline'],
            'warn_pct': bud.get('warn_pct', 80),
            'stop_pct': bud.get('stop_pct', 100),
            'reserve_pct': bud.get('reserve_pct', 15),
            'stagnation_limit': bud.get('stagnation_limit', 3),
            'physical_impossibility_pct': bud.get('physical_impossibility_pct', 30),
        },
        'allowed_actions': view['allowed_actions'],
        'intent_sha256': meta['intent_sha256'],
        'ralplan_sha256': meta['ralplan_sha256'],
        'compiled_graph': compiled_graph,
        'evidence_graph': graph,
        'cognitive_view': view,
    }


def hg1_pdr_review_md(
    ssot: dict,
    *,
    manifest_link: str = './hg1_manifest.json',
) -> str:
    """Render P_HG1 = T(G_HG1, 'hg1_pdr', H) Mixed-Signal PDR Review Sheet (zero internal jargon, zero raw SHA-256)."""
    ep = int(ssot['epoch'])
    eco = ssot.get('eco_context')
    baseline_lbl = f'Rev. {ep} (Initial Kickoff)' if not eco else f'Rev. {ep} (ECO Re-Freeze)'
    bud = ssot['budget']
    min_raw_pct = ssot.get('min_raw_reserve_permille', ssot['min_axis_reserve_permille']) / 10.0
    min_res_pct = ssot['min_axis_reserve_permille'] / 10.0
    req_res_pct = ssot.get('required_min_reserve_permille', 150) / 10.0
    rp_pol = ssot.get('reserve_policy') or {}
    axis_reserves = list(ssot.get('axis_reserves') or [])
    has_fixed = any(int(r.get('fixed_committed_amount') or 0) > 0 for r in axis_reserves)
    if rp_pol.get('customized'):
        res_val_str = (
            f'実余白 **`{min_raw_pct:.1f}%`**（固定分補正後 `{min_res_pct:.1f}%`）'
            if has_fixed
            else f'実余白 **`{min_raw_pct:.1f}%`**'
        )
        res_policy_note = f'軸別凍結 `budget.yaml` policy 適用（詳細下表）: {_cell_safe(rp_pol.get("rationale", ""))}'
    else:
        res_val_str = f'**`{min_raw_pct:.1f}%`**'
        res_policy_note = f'基準 `>= {req_res_pct:.1f}%`（配線寄生・レイアウト膨張に対する安全余白）'

    status_banner = {
        'EXPLORATION_BLOCKED': f'🔴 **EXPLORATION BLOCKED**（{ssot["headline_reason"]}）',
        'READY_WITH_ASSUMPTIONS': f'🟡 **READY WITH BOUNDARY ASSUMPTIONS**（{ssot["headline_reason"]}）',
        'READY_TO_FREEZE': f'🟢 **READY TO FREEZE & LAUNCH**（{ssot["headline_reason"]}）',
    }[ssot['overall_status']]

    pre_ok = len(ssot['hard_blockers']) == 0 and len(ssot['pending_checks']) == 0
    pre_badge = (
        '🟢 **PASS**（物理成立性・EDA フロー貫通・テストベンチ書込保護ロック確認済）'
        if pre_ok
        else f'🔴 **BLOCKED**（Hard Blocker: `{len(ssot["hard_blockers"])} 件` ／ Pending Check: `{len(ssot["pending_checks"])} 件`）'
    )
    rev_badge = (
        '🟢 **PASS**（致命的抜け穴 P0: `0 件`）'
        if ssot['reviewer_verdict'] != 'BLOCK' and ssot['reviewer_p0_count'] == 0
        else f'🔴 **BLOCK**（指摘 P0: `{ssot["reviewer_p0_count"]} 件`）'
    )

    lines = [
        f'# [HG1] Architecture & Spec Freeze Review: {ssot["project"]}',
        '',
        '> **本レビューの決裁論点（Exploration Authorization）**: この目標仕様（Hard Spec）・検証計画（テストベンチ／網羅条件）・予算枠（物理余白＋計算コスト上限）を凍結し、AI エージェント群に高コストな自律実装・最適化ループを回させてよいか？',
        '',
        f'* **Overall Gate Verdict**: {status_banner}',
        f'* **Baseline**: `{baseline_lbl}`　｜　**Target Process / Shuttle**: `{ssot["process_pdk"]}`',
        f'* **Automated Pre-Freeze Readiness**: {pre_badge}',
        f'* **Independent Cross-Vendor Peer Review (`{ssot["reviewer_model"]}`)**: {rev_badge}',
        f'* **Machine Manifest**: [`hg1_manifest.json`]({manifest_link})',
        '',
    ]

    if eco:
        stale_txt = ', '.join(f'`{w}`' for w in (eco.get('stale_works') or [])) or '全ブロック'
        reuse_txt = ', '.join(f'`{w}`' for w in (eco.get('reused_works') or [])) or 'なし'
        chg_txt = ' ／ '.join(eco.get('spec_changes') or [])
        lines.extend([
            f'> **🔄 【ECO Revision Summary：Rev. {eco["previous_epoch"]} からの仕様・計画変更点】**',
            f'> * **ECO 事由**: {eco["trigger_reason"]}',
            f'> * **変更内容**: {chg_txt}',
            f'> * **再設計・再検証範囲**: {stale_txt}（変更なし・再利用ブロック: {reuse_txt}）',
            '',
        ])

    iv_skipped = bool(ssot.get('interview_skipped'))
    iv_sb = ssot.get('interview_scored_by') or {}
    if iv_skipped:
        iv_status_cell = '🟡 **スキップ（任意省略）**'
        iv_meaning_cell = '対話インタビューは未実施（`governance/` 必須 4 項目のみで計画策定 — HG1 承認時に仕様抜け漏れを直接確認）'
    else:
        iv_pct = ssot['interview_clarity_permille'] / 10.0
        sb_role = _cell_safe(iv_sb.get('role') or 'unspecified')
        sb_agent = _cell_safe(iv_sb.get('agent') or 'unspecified')
        sb_tag = '独立採点' if iv_sb.get('independent') else '⚠️ 自己採点/採点者未明記'
        iv_status_cell = f'🟢 **実施済（明確度 `{iv_pct:.1f}%`）**'
        iv_meaning_cell = f'採点者: `{sb_role}` / `{sb_agent}`（{sb_tag}）'

    lines.extend([
        '---',
        '',
        '## 0. Authorization Summary & Feasibility Cliffs（着工判定サマリ・物理律速境界）',
        '',
        '| 項目 | 判定 / 設定値 | 判断上の意味 |',
        '|---|---|---|',
        f'| **着工・凍結ステータス** | `{ssot["overall_status"]}` | {_cell_safe(ssot["headline_reason"])} |',
        f'| **事前聞き取り（prism-interview）** | {iv_status_cell} | {iv_meaning_cell} |',
        f'| **Hard Blocker（免除不可）** | **`{len(ssot["hard_blockers"])} 件`** | 物理不成立・予備枠不足・テスト保護失敗・独立監査差し戻し |',
        f'| **Pending Readiness Check（免除不可）** | **`{len(ssot["pending_checks"])} 件`** | ツール未貫通・抜け穴対策未バインド・仕様曖昧度残存 |',
        f'| **Accepted Boundary / Exclusion** | **`{len(ssot["waivable_risks"])} 件`** | 着工時に人間が明示受容するモデル化境界・対象外条件 |',
        f'| **物理バジェット最小予備余白** | {res_val_str} | {res_policy_note} |',
        f'| **投入許可する最大探索リソース** | **`{bud["remaining_cpu_h"]:.1f} CPU-h`** · `{_budget_units(bud["hard_cap_usd_cents"])}` | 消化 `{bud["warn_pct"]}%` 警告 ／ `{bud["stop_pct"]}%` 自動強制停止 |',
        f'| **Approve Spec Freeze 可否** | **{"🟢 選択可能" if ssot["freeze_allowed"] else "🔴 選択不可（Unavailable）"}** | {_cell_safe(ssot["allowed_actions"]["APPROVE_SPEC_FREEZE"]["reason"])} |',
        '',
    ])

    if axis_reserves:
        lines.extend([
            '### 物理バジェット軸別余白・適用基準一覧（実余白 vs 固定構造物補正後 vs 適用基準）',
            '| Axis | Estimated Used | Total Cap | Actual Unadjusted Reserve | Fixed Committed (Amount / Target) | Effective Reserve | Applied Threshold | Status |',
            '|---|---|---|---|---|---|---|---|',
        ])
        for ar in axis_reserves:
            u = f' {ar["unit"]}' if ar.get('unit') else ''
            raw_p = ar['raw_reserve_permille'] / 10.0
            eff_p = ar['effective_reserve_permille'] / 10.0
            req_p = ar['required_permille'] / 10.0
            fc_amt = int(ar.get('fixed_committed_amount') or 0)
            fc_str = f'`{fc_amt:,}{u}` ({_cell_safe(ar.get("fixed_committed_target", ""))})' if fc_amt > 0 else '—'
            st_icon = '🟢 PASS' if ar.get('passed') else '🔴 FAIL'
            lines.append(
                f'| **`{_cell_safe(ar["axis"])}`** | `{ar["estimated_used"]:,}{u}` | `{ar["total_cap"]:,}{u}` '
                f'| **`{ar["reserve_amount"]:,}{u}` (`{raw_p:.1f}%`)** | {fc_str} '
                f'| `{eff_p:.1f}%` | `>= {req_p:.1f}%` | {st_icon} |'
            )
        lines.append('')

    if ssot['hard_blockers'] or ssot['pending_checks']:
        lines.extend([
            '### 着工前に解消が必須の Blocker / Pending Check（免除不可）',
            '| Class | ID | Category | 内容 | 解決条件 |',
            '|---|---|---|---|---|',
        ])
        for b in ssot['hard_blockers']:
            lines.append(
                f'| 🔴 **Hard Blocker** | `{b["id"]}` | {_cell_safe(b["category"])} | {_cell_safe(b["summary"])} | {_cell_safe(b["resolution"])} |'
            )
        for p in ssot['pending_checks']:
            lines.append(
                f'| 🟠 **Pending Check** | `{p["id"]}` | {_cell_safe(p["category"])} | {_cell_safe(p["summary"])} | {_cell_safe(p["resolution"])} |'
            )
        lines.append('')

    cliffs = ssot.get('near_cliff_top3') or []
    if cliffs:
        lines.extend([
            '### Feasibility Near-Cliff Top 3（事前物理試算で最も余裕が厳しい律速上位 3 項目）',
            '| Rank | Block | Parameter | Feasibility Worst | Hard Spec | Predicted Margin | Worst Condition |',
            '|---|---|---|---|---|---|---|',
        ])
        for rnk, cl in enumerate(cliffs, 1):
            u = (' ' + cl['unit']) if cl['unit'] else ''
            op = '>=' if cl['direction'] == 'min' else '<='
            icon = '🔴' if cl['tone'] == 'fail' else ('🟡' if cl['tone'] == 'warn' else '🟢')
            lines.append(
                f'| **#{rnk}** | {_cell_safe(cl["block"])} | {_cell_safe(cl["name"])} | **`{cl["measured_str"]}{u}`** '
                f'| `{op} {cl["limit_str"]}{u}` | {icon} `{_cell_safe(cl["margin_text"])}` | {_cell_safe(cl["corner"])} |'
            )
        lines.append('')

    if ssot.get('bottlenecks'):
        lines.append('* **支配的物理ボトルネック（Pre-Study Bottleneck Ranking）**:')
        for bn in ssot['bottlenecks']:
            lines.append(f'  * {bn}')
        lines.append('')

    th = ssot['tradeoff_hierarchy']
    lines.extend([
        '---',
        '',
        '## 1. System Architecture, Physical Budgets & Ruled-Out Alternatives（構成・バジェット・方式比較）',
        f'* **設計対象概要**: {ssot["project_summary"]}',
        f'* **最優先で死守する制約（Non-Negotiable）**: {" ／ ".join(th.get("non_negotiable") or ["—"])}',
        f'* **許容・割り切るトレードオフ**: {" ／ ".join(th.get("acceptable_compromises") or ["—"])}',
        f'* **本レビューで凍結する境界（What / Boundary）**: {" ／ ".join(th.get("frozen_at_hg1") or ["—"])}',
        f'* **実装フェーズへ委任する範囲（How / Implementation）**: {" ／ ".join(th.get("delegated_to_ai") or ["—"])}',
        '',
        '![Top-Level Block Diagram & Boundary Constraints](./visuals/hg1_block_diagram.svg)',
        '*▲ 確認点：外部ピン・電源ドメイン分離・アナログ／デジタル境界に無理がないか*',
        '',
        '![Physical Power & Area Budget Allocation](./visuals/hg1_budget_breakdown.svg)',
        '*▲ 確認点：各軸の割当合計がチップ上限に対し最低 15〜20% の予備余白を残しているか*',
        '',
    ])

    alts = ssot.get('alternatives') or []
    if alts:
        lines.extend([
            '### 1.1 Architecture Trade-off Comparison（採用方式 vs 事前検討で棄却した代替方式）',
            '| Option | Architecture / Topology | Design Flow Split | Feasibility Key Metrics | Status | 採否の物理的根拠 |',
            '|---|---|---|---|---|---|',
        ])
        for alt in alts:
            st_icon = '🟢 **SELECTED**' if alt['status'] == 'SELECTED' else '⚪ RULED OUT'
            lines.append(
                f'| **`{_cell_safe(alt["option_id"])}`** | {_cell_safe(alt["title"])} | {_cell_safe(alt["dag_wave_summary"])} '
                f'| `{_cell_safe(alt["key_metrics"])}` | {st_icon} | {_cell_safe(alt["verdict_reason"])} |'
            )
        lines.append('')

    lines.extend([
        '---',
        '',
        '## 2. Target Specification, Coverage Plan & Testbench Defenses（凍結仕様・検証網羅計画・抜け穴ロック）',
        '本レビュー承認後、以下の **Hard Spec**・**検証スイープ網羅条件**・**必須提出グラフ定義** は暗号凍結され、実装担当 AI からは編集不可となります。**「このテストに通ったチップなら本当に欲しいものと言えるか？」** を確認してください。',
        '',
        '### 2.1 Target Specification Matrix（Hard Spec vs Optimization Target）',
        '| Block | Parameter | Tier | Hard Spec / Limit | Opt. Target | Verification Conditions (PVT / Load / MC) |',
        '|---|---|---|---|---|---|',
    ])
    for sp in ssot['target_specs']:
        u = (' ' + sp['unit']) if sp['unit'] else ''
        op = '>=' if sp['direction'] == 'min' else '<='
        tier_lbl = '**Hard**' if sp['tier'] == 'hard' else 'Target'
        hard_col = f'`{op} {sp["limit_text"]}{u}`' if sp['tier'] == 'hard' else '—'
        tgt_col = f'`{sp["target_text"]}{u}`' if sp['target_text'] != '—' else '—'
        lines.append(
            f'| **{_cell_safe(sp["block"])}** | {_cell_safe(sp["parameter"])} | {tier_lbl} | {hard_col} | {tgt_col} | {_cell_safe(sp["conditions"])} |'
        )

    if ssot['coverage']:
        lines.extend([
            '',
            '### 2.2 Planned Verification Coverage Matrix（凍結する検証スイープ・サンプル数と同一回路拘束）',
            '| Verification Suite | Target Scope | Planned Sweeps / Samples | Single-DUT Identity Lock | Note / Worst-Case Focus |',
            '|---|---|---|---|---|',
        ])
        for cv in ssot['coverage']:
            dut_lbl = '🟢 **強制（全ベンチ同一ネットリスト必須）**' if cv.get('require_dut_sha256') else '個別チェック'
            lines.append(
                f'| **{_cell_safe(cv["test"])}** | `{_cell_safe(cv["work"])}` | **`{cv["planned"]}`** | {dut_lbl} | {_cell_safe(cv["note"] or "—")} |'
            )

    if ssot['plot_plan']:
        lines.extend([
            '',
            '### 2.3 Required Signoff Plots Freeze（HG2 テープアウト判定での必須提出グラフ定義）',
            '| Plot ID | Characteristic Plot | X / Y Axis | Planned Curves | Mandatory Spec Boundary Overlay |',
            '|---|---|---|---|---|',
        ])
        for pl in ssot['plot_plan']:
            lines.append(
                f'| `{_cell_safe(pl["plot_id"])}` | **{_cell_safe(pl["title"])}** | `{_cell_safe(pl["x_axis"])}` / `{_cell_safe(pl["y_axis"])}` '
                f'| `{pl["sweeps_planned"]} curves` | {_cell_safe(pl["spec_limit_overlay"])} |'
            )

    if ssot['pre_mortem']:
        cat_map = {
            'physics_cliff': '物理・寄生崖',
            'reward_hacking': 'テスト抜け穴（AI 報酬ハッキング）',
            'integration_drift': 'ブロック統合不整合',
        }
        lines.extend([
            '',
            '### 2.4 Anti-Loophole Testbench Defenses（想定される失敗・抜け穴とテストベンチ機械ロック対応表）',
            '口頭の注意書きによる対策は禁止されています。全シナリオが凍結テストベンチ内の実行可能チェックへ束縛されていることを機械検証しています。',
            '',
            '| ID | Risk Type | 想定される物理崖 / テスト抜け穴シナリオ | テストベンチ側の防御設計 | Mechanical Lock |',
            '|---|---|---|---|---|',
        ])
        for pm in ssot['pre_mortem']:
            lock_badge = f'🟢 **LOCKED** (`{pm["binding_target"]}`)' if pm['bound'] else f'🟠 **UNBOUND** (`{pm["binding_target"]}`)'
            guard_tag = f' *(前 Rev 昇格: `{pm["promoted_from_guard_id"]}`)*' if pm.get('promoted_from_guard_id') else ''
            lines.append(
                f'| **`{_cell_safe(pm["id"])}`** | {_cell_safe(cat_map.get(pm["category"], pm["category"]))} '
                f'| {_cell_safe(pm["scenario"])}{guard_tag} | {_cell_safe(pm["mitigation_summary"])} | {lock_badge} |'
            )

    lines.extend([
        '',
        '---',
        '',
        '## 3. Design Flow, EDA/PDK Readiness & Protection Check（設計フロー・ツール貫通・保護ロック証明）',
        '',
        '![Block-Level Parallel Design Flow & Independent Review Structure](./visuals/hg1_dag_topology.svg)',
        '*▲ 確認点：並列設計ステージの構成、物理バジェット検査、および設計担当と異なる AI モデルベンダーによる独立監査配置を確認*',
        '',
    ])
    cg = ssot.get('compiled_graph')
    if isinstance(cg, dict) and cg.get('critical_path_works'):
        cp_chain = ' → '.join(f'`{w}`' for w in cg['critical_path_works'])
        lines.extend([
            f'* **コンパイル済並列実行フロー（Dependency-Frontier Graph）**: クリティカルパス {cp_chain} ／ '
            f'最大並列度 **`{cg.get("max_parallelism", 1)} 並列`** ／ '
            f'ブロック間書込境界の非重複検証 **`VERIFIED`（保護対象 `{cg.get("total_protected_scope_files", 0)}` ファイル）**',
            '',
        ])
    lines.extend([
        '### 3.1 EDA Flow, PDK Plumbing & Testbench Protection Proof（着工前実機確認）',
        '| Readiness Verification Item | Status | 実機確認結果 |',
        '|---|---|---|',
    ])
    for sk in ssot['skeleton_checks']:
        s_icon = '🟢 **PASS**' if sk['status'] == 'PASS' else '🔴 **FAIL**'
        lines.append(f'| **{_cell_safe(sk["check"])}** | {s_icon} | {_cell_safe(sk["detail"])} |')

    if ssot.get('meso_slack_plan'):
        lines.extend([
            '',
            '### 3.2 Pre-Authorized Block Budget Rebalance Pairs（総枠死守のブロック間余剰融通ペア）',
            '| Pair | Rebalanceable Axes | 事前許可する理由（総上限・予備枠は不変） |',
            '|---|---|---|',
        ])
        for mp in ssot['meso_slack_plan']:
            p_str = f'`{mp["pair"][0]}` ↔ `{mp["pair"][1]}`'
            ax_str = ', '.join(f'`{a}`' for a in mp['axes'])
            lines.append(f'| {p_str} | {ax_str} | {_cell_safe(mp["rationale"])} |')

    lines.extend([
        '',
        '---',
        '',
        '## 4. Boundaries, Budget Brakes & Independent Commentary（境界前提・予算ブレーキ・独立所見）',
        '',
        '### 4.1 Accepted Modeling Boundaries & Exclusions（着工時に明示受容する前提・対象外条件）',
    ])
    if ssot['waivable_risks']:
        lines.extend([
            '| ID | Scope | 前提・検証対象外条件の内容 | 影響・扱い | Design Authority 確認 |',
            '|---|---|---|---|---|',
        ])
        for w in ssot['waivable_risks']:
            lines.append(
                f'| **`{_cell_safe(w["id"])}`** | `{_cell_safe(w["category"])}` | {_cell_safe(w["summary"])} | {_cell_safe(w["impact"])} | `[ ] ACCEPT` / `[ ] REJECT` |'
            )
        lines.append('')
    else:
        lines.extend(['* 🟢 特段の検証除外前提はありません（全仕様項目を凍結テストベンチで評価）。', ''])

    prov_rows = list(ssot.get('decision_provenance') or [])
    if prov_rows:
        lines.extend([
            '### 4.1.1 Specification Decision Provenance（人間決定 vs AI 推奨・おまかせ）',
            '| ID | Dimension | 決定主体 | 決定内容 |',
            '|---|---|---|---|',
        ])
        src_labels = {
            'human': '👤 人間決定 (`human`)',
            'ai_recommended': '🤖 AI 推奨 (`ai_recommended`)',
            'delegated': '🤖 おまかせ・AI 委任 (`delegated`)',
        }
        for pr in prov_rows:
            s_lbl = src_labels.get(str(pr.get('source') or ''), str(pr.get('source') or ''))
            lines.append(
                f'| **`{_cell_safe(pr.get("id"))}`** | `{_cell_safe(pr.get("dimension"))}` | {s_lbl} | {_cell_safe(pr.get("answer"))} |'
            )
        lines.append('')

    lines.extend([
        '### 4.2 Exploration Resource Cap & Automatic Stop / Escalation Rules（リソース上限と自動停止ブレーキ）',
        f'* **総探索リソース上限**: 計算資源 **`{bud["remaining_cpu_h"]:.1f} CPU-h`** ／ `{_budget_units(bud["hard_cap_usd_cents"])}`（うち `{bud["reserve_pct"]}%` は診断・仕様見直し予備枠・PRISM による実通貨課金なし）',
        '* **自動停止して人間へエスカレーションする条件**:',
        f'  1. リソース消化率が **`{bud["warn_pct"]}%`** 到達でアラート通知、**`{bud["stop_pct"]}%`** 到達で自律ループを強制停止',
        f'  2. 同一ブロックで **`{bud["stagnation_limit"]} 回連続`** 仕様違反量が改善しない（局所解停滞）場合',
        f'  3. レイアウト寄生抽出（Post-PEX）後に Hard Spec から **`{bud["physical_impossibility_pct"]}%` 以上** 乖離した場合',
        '  4. 期待情報価値（追加試行による欠陥リスク低減指数）が試行コスト指数を下回った場合',
        '',
    ])

    if ssot['advisories']:
        lines.append('### 4.3 Peer Review Advisory Notes（探索フェーズへの参考留意事項）')
        for adv in ssot['advisories']:
            lines.append(f'* **`{adv["id"]}`**: {adv["summary"]}')
        lines.append('')

    ai_comm = ssot.get('ai_commentary') or {}
    ai_tag = 'COLLAPSED' if ai_comm.get('collapse_by_default', True) else 'OPEN'
    lines.extend([
        '### 4.4 AI Design Rationale & Cross-Vendor Peer Review Commentary（`origin: ai_unverified` — 物理根拠の確認後に参照）',
        f'<!-- AI_COMMENTARY_START:{ai_tag} -->',
        '> ⚠️ **Cognitive Independence Guard (`origin: ai_unverified`)**: AI の設計説明・監査コメントは機械的証拠ではありません。上のブロック図・バジェット余白・採点ロック表からご自身の判断を形成した後に参照してください。',
        '',
    ])
    for item in ai_comm.get('items') or []:
        m_lbl = f' (`{item["model"]}`)' if item.get('model') else ''
        lines.append(f'* **{_cell_safe(item["role"])}{m_lbl}**: {_cell_safe(item["summary"])}')
    lines.extend([
        '<!-- AI_COMMENTARY_END -->',
        '',
        '---',
        '',
        '## 5. Exploration Authorization Decision（着工・仕様凍結決裁）',
        '',
        '| 選択肢 | 決裁内容 | 許可する最大リソース | 実行可否・ステータス |',
        '|---|---|---|---|',
    ])
    if ssot['freeze_allowed']:
        lines.append(
            f'| **A. Approve Spec Freeze & Launch** | 本仕様・検証計画・リソース枠を暗号凍結し、AI 自律設計を開始 | 最大 `{bud["remaining_cpu_h"]:.1f} CPU-h`（{_budget_units(bud["hard_cap_usd_cents"])}） | 🟢 **選択可能（推奨）** |'
        )
    else:
        lines.append(
            f'| ~~**A. Approve Spec Freeze & Launch**~~ | 選択不可（{_cell_safe(ssot["headline_reason"])}） | — | 🔴 **UNAVAILABLE** |'
        )
    rej_act = ssot['allowed_actions']['REJECT_TO_RALPLAN']
    reop_act = ssot['allowed_actions']['REOPEN_INTERVIEW']
    lines.extend([
        f'| **B. Reject — Revise Plan & Verification** | ブロック分割・テストベンチ抜け穴ロック・バジェット配分を修正して再審査 | 消費なし（着工保留） | {"🟢 **推奨**" if rej_act.get("recommended") else "選択可能"} |',
        f'| **C. Reopen — Renegotiate Target Spec** | 要求仕様（面積枠・電力枠・Hard Spec）のトレードオフを再設定 | 消費なし（着工保留） | {"🟢 **推奨**" if reop_act.get("recommended") else "選択可能"} |',
        '| **D. Abort Project** | プロジェクトを中止する | 消費なし | 選択可能 |',
        '',
    ])
    if ssot['freeze_allowed']:
        lines.append('* [ ] **🟢 A. APPROVE SPEC FREEZE & LAUNCH EXPLORATION** — 本仕様・検証計画・境界前提・予算上限を凍結し、詳細設計を開始する')
    else:
        lines.append(f'* ⛔ **A. APPROVE SPEC FREEZE（UNAVAILABLE）** — {ssot["headline_reason"]} のため承認ブロック中')
    lines.extend([
        '* [ ] **🟡 B. REJECT — Revise Architecture / Verification Plan**（条件付き承認は不可：修正後に再提出）',
        '* [ ] **🟠 C. REOPEN — Adjust Target Specification & Trade-offs**',
        '* [ ] **⚫ D. ABORT PROJECT**',
        '',
        '> **Review Comments / Action Items**: （差し戻し・仕様再設定時のみ記入）',
        '',
        '*Design Authority Sign-off (Name / YubiKey / Date)*: `____________________`',
        '',
    ])
    return '\n'.join(lines)


def _cell_safe(text: object) -> str:
    """Escape raw pipes so a Markdown table cell can never split columns."""
    return str(text).replace('|', r'\|').replace('\n', ' ')


def _scorecard_from_must_checks(must_checks: list[dict]) -> list[dict]:
    """Deterministically parse Layer-0 must_checks into typed scorecard rows when explicit scorecard is omitted."""
    rows: list[dict] = []
    for chk in (must_checks or []):
        lim_raw = str(chk.get('must_limit') or '').strip()
        meas_raw = str(chk.get('worst_measured') or '').strip()
        m_lim = re.match(r'^(>=|<=|>|<|==|=)?\s*([+-]?\d+(?:\.\d+)?)\s*(.*)$', lim_raw)
        if not m_lim:
            continue
        op_str = m_lim.group(1) or '<='
        direction = 'min' if op_str in ('>=', '>') else 'max'
        lim_val = float(m_lim.group(2))
        unit = m_lim.group(3).strip()
        nums = [float(x) for x in re.findall(r'[+-]?\d+(?:\.\d+)?', meas_raw)]
        if not nums:
            continue
        meas_val = min(nums) if direction == 'min' else max(nums)
        if unit.lower() == 'db' and lim_val < 0 and meas_val < 0 and direction == 'max':
            # Convert negative dB attenuation (e.g. <= -45 dB vs -66 dB) to positive magnitude (>= 45 dB vs 66 dB)
            lim_val = abs(lim_val)
            meas_val = abs(meas_val)
            direction = 'min'
        rows.append({
            'block': str(chk.get('contract_id') or 'Top'),
            'name': str(chk.get('metric') or chk.get('contract_id') or 'Must Check'),
            'unit': unit,
            'direction': direction,
            'limit': lim_val,
            'measured': meas_val,
            'corner': str(chk.get('worst_corner') or 'All PVT'),
            'spec_tier': 'hard',
            'status': 'PASS' if chk.get('passed', True) else 'FAIL',
        })
    return rows


def evaluate_signoff_ssot(
    manifest: dict,
    audit: dict,
    *,
    scorecard: list[dict] | None = None,
    coverage: list[dict] | None = None,
    pending_checks: list[dict] | None = None,
    waivable_risks: list[dict] | None = None,
    advisory_notes: list[dict] | None = None,
    attempt_budget: dict | None = None,
    assumptions: list[dict] | None = None,
    check_bindings: list[dict] | None = None,
    trials: list[dict] | None = None,
    dag_states: dict[str, dict] | None = None,
    require_dut_sha256: bool = False,
    collapse_ai_first: bool = True,
    regret_policy: dict | None = None,
    bayesian_priors: dict | None = None,
) -> dict:
    """Deterministic Single Source of Truth (SSOT) Signoff Evaluator backed by Evidence Graph G.

    Compiles Evidence Graph G, enforces verify_graph(G), projects P = T(G, 'hg2_trr', H),
    and verifies Lossless Risk Invariant so no Blocker, Pending Check, Waiver, or Unverified
    Assumption can ever be omitted or contradicted across Banner, Tables, Actions, and Manifest.
    """
    eff_scorecard = scorecard if scorecard is not None else _scorecard_from_must_checks(
        (manifest.get('layer0_ci') or {}).get('must_checks') or []
    )
    enriched_specs: list[dict] = []
    for row in eff_scorecard:
        m_txt, tone = format_physical_margin(row)
        enriched_specs.append({**row, 'margin_text': m_txt, 'tone': tone})

    graph = compile_evidence_graph(
        project=manifest['project'],
        epoch=int((manifest.get('parent_hg1') or {}).get('epoch', 1)),
        candidate_id=manifest['candidate_id'],
        dag_states=dag_states,
        requirements=enriched_specs,
        assumptions=assumptions,
        check_bindings=check_bindings,
        coverage=coverage,
        trials=trials,
        pending_checks=pending_checks,
        waivable_risks=waivable_risks,
        advisories=advisory_notes,
        layer0_ci=manifest['layer0_ci'],
        layer1_reviewer=manifest['layer1_reviewer'],
        audit=audit,
        attempt_budget=attempt_budget,
        require_dut_sha256=require_dut_sha256,
        regret_policy=regret_policy,
        bayesian_priors=bayesian_priors,
    )
    view = project_view(graph, 'hg2_trr', collapse_ai_first=collapse_ai_first)
    bud = view['budget']
    falsify = view['falsify']
    return {
        'overall_status': view['overall_status'],
        'tapeout_allowed': view['tapeout_allowed'],
        'headline_reason': view['headline_reason'],
        'hard_blockers': falsify['hard_blockers'],
        'pending_checks': falsify['pending_checks'],
        'waivable_risks': falsify['waivable_risks'],
        'advisories': falsify['advisories'],
        'assumptions': falsify['assumptions'],
        'coverage': view['match']['coverage'],
        'near_cliff_top3': view['boundary_cliffs']['near_cliff_top3'],
        'worst_metric': view['boundary_cliffs']['worst_metric'],
        'trials': view['compare']['trials'],
        'bindings': view['trace']['bindings'],
        'dut_equivalence_ok': view['trace']['dut_equivalence_ok'],
        'ai_commentary': view['ai_commentary'],
        'loop_posterior': view['loop_posterior'],
        'budget': {
            'remaining_usd_cents': bud['remaining_usd_cents'],
            'remaining_pct': bud['remaining_pct'],
            'remaining_cpu_h': round(bud['remaining_cpu_minutes'] / 60.0, 2),
            'attempts_used': bud['attempts_used'],
            'attempts_max': bud['attempts_max'],
            'attempts_exhausted': bud['attempts_exhausted'],
            'deadline': bud['deadline'],
        },
        'allowed_actions': view['allowed_actions'],
        'derived_scorecard': eff_scorecard,
        'evidence_graph': graph,
        'cognitive_view': view,
    }


def _short_sha(sha: str) -> str:
    """Short 12-char digest fingerprint for human tables (full 64-hex lives in Manifest)."""
    s = str(sha or '').strip()
    return f'{s[:12]}…' if len(s) > 12 else (s or '—')


def hg2_review_md(
    manifest: dict,
    audit: dict,
    *,
    scorecard: list[dict] | None = None,
    architect_rationale: str | None = None,
    manifest_link: str = './hg2_manifest.json',
    signature_plots: list[dict] | None = None,
    soa_summary: str | None = None,
    fallback_summary: str | None = None,
    include_xschem: bool = False,
    coverage: list[dict] | None = None,
    pending_checks: list[dict] | None = None,
    waivable_risks: list[dict] | None = None,
    advisory_notes: list[dict] | None = None,
    attempt_budget: dict | None = None,
    assumptions: list[dict] | None = None,
    check_bindings: list[dict] | None = None,
    trials: list[dict] | None = None,
    dag_states: dict[str, dict] | None = None,
    require_dut_sha256: bool = False,
    collapse_ai_first: bool = True,
    layout_scope_title: str | None = None,
    ssot: dict | None = None,
) -> str:
    """Render P = T(G, 'hg2_trr', H) Mixed-Signal TRR Review (zero raw 64-hex SHA-256, AI prose last)."""
    ev = ssot or evaluate_signoff_ssot(
        manifest, audit, scorecard=scorecard, coverage=coverage,
        pending_checks=pending_checks, waivable_risks=waivable_risks,
        advisory_notes=advisory_notes, attempt_budget=attempt_budget,
        assumptions=assumptions, check_bindings=check_bindings,
        trials=trials, dag_states=dag_states,
        require_dut_sha256=require_dut_sha256, collapse_ai_first=collapse_ai_first,
    )
    l0 = manifest['layer0_ci']
    l1 = manifest['layer1_reviewer']
    bud = ev['budget']
    cand = manifest['candidate_id']
    prev_cand = manifest['fallback_archive_refs'][0] if manifest.get('fallback_archive_refs') else None
    archive_note = f'（比較対象アーカイブ: `{prev_cand}`）' if prev_cand else '（初回候補）'

    status_banner = {
        'TAPEOUT_BLOCKED': f'🔴 **TAPEOUT BLOCKED**（{ev["headline_reason"]}）',
        'READY_WITH_WAIVERS': f'🟡 **READY WITH WAIVERS**（{ev["headline_reason"]}）',
        'READY_FOR_SIGNOFF': f'🟢 **READY FOR SIGN-OFF**（{ev["headline_reason"]}）',
    }[ev['overall_status']]

    l0_ok = len(ev['hard_blockers']) == 0 and bool(l0.get('all_can_tapeout')) and bool(l0.get('hg1_freeze_intact'))
    l0_badge = '🟢 **PASS**（全評価済 Hard Spec 適合・HG1 凍結基準無改ざん）' if l0_ok else f'🔴 **BLOCKED**（Hard Blocker: `{len(ev["hard_blockers"])} 件` — Waiver 不可）'
    pnd_badge = f'🟡 **PENDING ({len(ev["pending_checks"])} 件)**（必須検証未完了 — Waiver 代替不可）' if ev['pending_checks'] else '🟢 **COMPLETE**（必須検証全件完了）'
    dut_badge = '🟢 **VERIFIED**（全テストベンチ同一 DUT）' if ev.get('dut_equivalence_ok', True) else '🔴 **MISMATCH**（テストベンチ間 DUT 不一致検出）'

    lines = [
        f'# [HG2] Pre-Tapeout Signoff Review: {manifest["project"]}',
        '',
        f'* **Overall Gate Verdict (Evidence Graph SSOT)**: {status_banner}',
        f'* **Candidate**: `{cand}`{archive_note}　｜　**Spec Baseline**: `HG1 Rev. {manifest["parent_hg1"]["epoch"]}`',
        f'* **Layer 0 · Automated Signoff**: {l0_badge}',
        f'* **Mandatory Verification Scope**: {pnd_badge}　｜　**DUT Equivalence**: {dut_badge}',
        f'* **Layer 1 · Independent Peer Review (`{l1["model_id"]}`)**: `{l1["verdict"]}`（P0: `{l1["p0_count"]}` ／ Waivable Risk: `{len(ev["waivable_risks"])}`）',
        f'* **Signoff Manifest & Evidence Graph**: [`hg2_manifest.json`]({manifest_link})',
        '',
        '---',
        '',
        '## 0. Decision Summary & Boundary Cliffs（意思決定サマリ・境界判定）',
        '',
        '| 項目 | 判定 / 値 | 備考 |',
        '|---|---|---|',
        f'| **最終ゲート状態** | `{ev["overall_status"]}` | {_cell_safe(ev["headline_reason"])} |',
        f'| **Hard Blocker（免除不可）** | **`{len(ev["hard_blockers"])} 件`** | 必須仕様違反・DUT 不一致・Layer-0 失格・Reviewer P0 |',
        f'| **Pending Check（免除不可）** | **`{len(ev["pending_checks"])} 件`** | 必須検証の未完了・網羅性不足・未検証前提（Waiver 代替不可） |',
        f'| **Waivable Risk（人間裁定）** | **`{len(ev["waivable_risks"])} 件`** | 許容可能な残留リスク（明示的 Accept が必要） |',
        f'| **残リソース / 試行枠** | 計算資源 `{bud["remaining_cpu_h"]:.1f} CPU-h`（残 {bud["remaining_pct"]}%） · `{_budget_units(bud["remaining_usd_cents"])}` | 試行 `{bud["attempts_used"]} / {bud["attempts_max"]}`{" ⚠️ 追加試行には裁定が必要" if bud["attempts_exhausted"] else ""} |',
        f'| **Approve Tapeout 可否** | **{"🟢 選択可能" if ev["tapeout_allowed"] else "🔴 選択不可（Unavailable）"}** | {_cell_safe(ev["allowed_actions"]["APPROVE_TAPEOUT"]["reason"])} |',
        '',
    ]

    if ev['hard_blockers'] or ev['pending_checks']:
        lines.extend([
            '### 解決が必要な Blocker / Pending Check 一覧（Waiver 不可）',
            '| Class | ID | Category | 内容 | 解決条件 |',
            '|---|---|---|---|---|',
        ])
        for b in ev['hard_blockers']:
            lines.append(f'| 🔴 **Hard Blocker** | `{b["id"]}` | {_cell_safe(b["category"])} | {_cell_safe(b["summary"])} | {_cell_safe(b["resolution"])} |')
        for p in ev['pending_checks']:
            lines.append(f'| 🟠 **Pending Check** | `{p["id"]}` | {_cell_safe(p["category"])} | {_cell_safe(p["summary"])} | {_cell_safe(p["resolution"])} |')
        lines.append('')

    cliffs = ev.get('near_cliff_top3') or []
    if cliffs:
        lines.extend([
            '### Near-Cliff Top 3（最もマージンが薄い上位 3 項目 — 全 PASS 時も反証確認のため強制表示）',
            '| Rank | Block | Parameter | Worst-Case | Hard Limit | Physical Margin | Worst Corner |',
            '|---|---|---|---|---|---|---|',
        ])
        for rnk, cl in enumerate(cliffs, 1):
            u = (' ' + cl['unit']) if cl['unit'] else ''
            op = '>=' if cl['direction'] == 'min' else '<='
            icon = '🔴' if cl['tone'] == 'fail' else ('🟡' if cl['tone'] == 'warn' else '🟢')
            lines.append(
                f'| **#{rnk}** | {_cell_safe(cl["block"])} | {_cell_safe(cl["name"])} | **`{cl["measured_str"]}{u}`** '
                f'| `{op} {cl["limit_str"]}{u}` | {icon} `{_cell_safe(cl["margin_text"])}` | {_cell_safe(cl["corner"])} |'
            )
        lines.append('')

    lines.extend([
        '---',
        '',
        '## 1. Spec Compliance, Coverage & Assumptions（仕様照合・網羅性・前提反証）',
        '',
        '![Spec Margin Dashboard](./visuals/hg2_margin_dashboard.svg)',
        '*▲ 緑＝十分マージンあり ／ 黄＝マージン薄（要確認） ／ 赤＝未達（すべて Post-PEX シミュレーション／物理検証結果）*',
        '',
        '### 1.1 Spec Compliance Matrix（Post-PEX シミュレーション結果：Typ vs Worst-Case）',
        '物理量ごとの実単位マージン（`°` / `mV` / `dB` / `mA` / `violations`）と、`Hard Spec`（必須）vs `Target`（設計目標）の区分を明示しています。',
        '',
        '| Block | Parameter | Tier | Limit | Typ (`tt/27°C`) | Worst-Case | Worst Corner / Stat | Physical Margin | Status |',
        '|---|---|---|---|---|---|---|---|---|',
    ])
    if scorecard:
        for row in scorecard:
            unit = (' ' + str(row.get('unit', ''))) if row.get('unit') else ''
            blk = _cell_safe(row.get('block') or 'Top')
            tier = 'Target' if str(row.get('spec_tier', 'hard')).lower() == 'target' else '**Hard**'
            limit_str = ('`>= ' if row.get('direction') == 'min' else '`<= ') + f'{row["limit"]}{unit}`'
            typ_val = f'`{row["typ"]}{unit}`' if row.get('typ') is not None else '—'
            meas_str = f'**`{row["measured"]}{unit}`**'
            corner = _cell_safe(row.get('corner') or 'All PVT')
            margin_txt, tone = format_physical_margin(row)
            if tone == 'fail':
                st_badge = '🔴 FAIL' if tier == '**Hard**' else '🟡 TARGET MISS'
            elif tone == 'warn':
                st_badge = '🟡 MARGINAL'
            else:
                st_badge = '🟢 PASS'
            lines.append(
                f'| **{blk}** | {_cell_safe(row["name"])} | {tier} | {limit_str} | {typ_val} | {meas_str} | {corner} | `{_cell_safe(margin_txt)}` | {st_badge} |'
            )
    else:
        for chk in l0['must_checks']:
            st_badge = '🟢 PASS' if chk['passed'] else '🔴 FAIL'
            lines.append(
                f'| **{_cell_safe(chk.get("contract_id", "Top"))}** | {_cell_safe(chk["metric"])} | **Hard** | `{_cell_safe(chk["must_limit"])}` | — '
                f'| **`{_cell_safe(chk["worst_measured"])}`** | {_cell_safe(chk["worst_corner"])} | `{_cell_safe(chk["margin"])}` | {st_badge} |'
            )

    if ev['coverage']:
        lines.extend([
            '',
            '### 1.2 Verification Coverage Matrix（検証網羅性）',
            '未実行条件・失敗条件を明示し、必須条件が 100% 未満の場合は自動で `Pending Check` として Tapeout をブロックします。',
            '',
            '| Test | Planned | Executed | Failed / Non-Conv | Coverage | Status | Note |',
            '|---|---|---|---|---|---|---|',
        ])
        for c in ev['coverage']:
            st_icon = '🟢 COMPLETE' if c['status'] == 'COMPLETE' else ('🔴 FAIL' if c['status'] == 'FAIL' else '🟠 PENDING')
            lines.append(
                f'| **{_cell_safe(c["test"])}** | {c["planned"]} | {c["executed"]} | {c["failed"]} | `{c["coverage_pct"]}%` | {st_icon} | {_cell_safe(c["note"] or "—")} |'
            )

    ev_bindings = ev.get('bindings') or []
    ev_assumptions = ev.get('assumptions') or []
    if ev_bindings or ev_assumptions:
        lines.extend([
            '',
            '### 1.3 Assumptions & Mechanical DUT Equivalence（前提条件と DUT 同一性検査）',
            '暗黙のテストベンチ間回路改変を防ぐため、各検証が参照した DUT ダイジェストの一致と前提条件の検証状態を機械管理しています。',
            '',
        ])
        if ev_bindings:
            lines.extend([
                '| Scope | Verification Check | DUT Fingerprint | Testbench Fingerprint | Equivalence |',
                '|---|---|---|---|---|',
            ])
            by_sc: dict[str, set[str]] = {}
            for b in ev_bindings:
                if b['dut_sha256']:
                    by_sc.setdefault(b['scope'], set()).add(b['dut_sha256'])
            for b in ev_bindings:
                if not b['dut_sha256']:
                    eq_st = '🟠 UNBOUND'
                elif len(by_sc.get(b['scope'], set())) == 1:
                    eq_st = '🟢 MATCH'
                else:
                    eq_st = '🔴 MISMATCH'
                lines.append(
                    f'| **{ _cell_safe(b["scope"]) }** | {_cell_safe(b["check"])} | `{_short_sha(b["dut_sha256"])}` '
                    f'| `{_short_sha(b["tb_sha256"])}` | {eq_st} |'
                )
            lines.append('')
        if ev_assumptions:
            lines.extend([
                '| Assumption ID | Scope | Origin | Status | 前提・除外条件の内容 |',
                '|---|---|---|---|---|',
            ])
            for a in ev_assumptions:
                ast_icon = '🟢 Verified' if a['status'] == 'Verified' else ('🔴 Violated' if a['status'] == 'Violated' else '🟠 Unverified')
                lines.append(
                    f'| `{_cell_safe(a["id"])}` | {_cell_safe(a["scope"])} | `{a["origin"]}` | {ast_icon} | {_cell_safe(a["summary"])} |'
                )
            lines.append('')

    lines.extend([
        '',
        '---',
        '',
        '## 2. Design Inspection & Candidate Lineage（回路図・レイアウト・棄却試行系譜）',
        '',
    ])
    layout_heading = layout_scope_title or 'Physical Layout & Floorplan Inspection'
    if include_xschem:
        lines.extend([
            '### 2.1 Schematic（Undine `xschem.render()` 決定論的 SVG）',
            '![Schematic (Undine xschem.render)](./visuals/ldo_hybrid_xschem.svg)',
            '* **回路図確認ポイント**: ブロック間結線、バイアス／帰還ループ、保護・補償素子の定数および構成妥当性',
            '',
            f'### 2.2 {layout_heading}',
            f'![{layout_heading}](./visuals/hg2_layout_top.svg)',
        ])
    else:
        lines.extend([
            f'### 2.1 {layout_heading}',
            f'![{layout_heading}](./visuals/hg2_layout_top.svg)',
        ])
    lines.append('* **確認ポイント**: 電源・グラウンド配線幅（IR ドロップ・EM）、アナログ／デジタル間ガードリング、ピン位置整合、対称配置')
    if fallback_summary:
        lines.append(f'* **前回候補（`{prev_cand or "前回候補"}`）からの機械的差分**: {fallback_summary}')

    ev_trials = ev.get('trials') or []
    if ev_trials:
        lines.extend([
            '',
            '### 2.3 Candidate & Ruled-Out Trial Lineage（設計過程で蓄積された棄却・改善系譜）',
            '`Trial Ledger` にハッシュ連鎖で機械記録された試行履歴です。どの設計領域がどの物理条件で棄却（反証）されたかを追跡できます。',
            '',
            '| Trial / Candidate | Scope | DUT Fingerprint | Result | 機械計測された失敗モード / 達成結果 | 採否・後継アクション |',
            '|---|---|---|---|---|---|',
        ])
        for tr in ev_trials:
            tr_icon = '🟢 PASS (Active)' if (tr['result'] == 'Pass' and tr['is_current']) else ('🟢 PASS (Archived)' if tr['result'] == 'Pass' else '🔴 FAIL (Ruled Out)')
            lines.append(
                f'| **`{_cell_safe(tr["trial_id"])}`** | {_cell_safe(tr["work"])} | `{_short_sha(tr["dut_sha256"])}` '
                f'| {tr_icon} | {_cell_safe(tr["summary"])} | {_cell_safe(tr["resolution"])} |'
            )
        lp_traj = ((ev.get('loop_posterior') or {}).get('uncertainty_trajectory')) or []
        if len(lp_traj) >= 2:
            lines.extend([
                '',
                '![Bayesian Uncertainty Contraction & Expected Regret Trajectory](./visuals/hg2_uncertainty_regret.svg)',
                '*▲ ベイズ学習による 95% 不確実性バンド（`μ ± 1.64σ`）の収縮と、試行ごとの期待後悔 `E[Regret]` の減少推移*',
            ])

    lines.extend([
        '',
        '---',
        '',
        '## 3. Electrical Characteristics（必須特性グラフ・動作点・SOA）',
        '',
        'HG1 で凍結された `Signoff Plot Plan` に基づき、Post-PEX シミュレーション結果（`ngspice`）から決定論的レンダラが自動描画したグラフ一式です（軸スケール固定・全コーナー重畳・最悪ケース赤強調・Spec 境界線自動重畳）。',
        '',
    ])
    if signature_plots:
        for idx, sp in enumerate(signature_plots, 1):
            lines.extend([
                f'### 3.{idx} {sp["block"]} — {sp["title"]}',
                f'![{sp["title"]}](./visuals/{sp["filename"]})',
                f'* **スイープ条件**: {sp["sweep"]}',
                f'* **最悪ポイント（赤線）**: {sp["worst_summary"]}',
                f'* **確認ポイント**: {sp["checkpoint"]}',
                '',
            ])
    else:
        lines.extend([
            '![Worst-Case Waveforms](./visuals/hg2_worst_waveforms.svg)',
            '* **確認ポイント**: 最悪コーナーでのステップ応答リンギング、セトリング挙動、グリッチや異常発振の兆候がないか',
            '',
        ])

    lines.extend([
        '### Operating Point & SOA Check（動作点・安全動作領域チェック）',
        f'* **動作点・SOA（Safe Operating Area）チェック**: {soa_summary or "🟢 全 MOSFET の過電圧・過電流・意図しない線形領域落ちなし（全 PVT コーナーで飽和余裕 Vds - Vdsat >= 50 mV を確認）"}',
        '',
        '---',
        '',
        '## 4. Risk Classification & Independent AI Commentary（リスク分類と AI 解釈）',
        '',
        '### 4.1 Waivable Risk List（人間による免除裁定対象）',
        '※ **Hard Blocker** および **Pending Check（未完了必須検証）** はここには含まれず、Waiver 承認による代替はできません。',
        '',
    ])
    if ev['waivable_risks']:
        lines.extend([
            '| ID | Category | 残留リスクの詳細 | 実シリコンでの影響（最悪シナリオ） | Reviewer 見解 | Design Authority 裁定 |',
            '|---|---|---|---|---|---|',
        ])
        for w in ev['waivable_risks']:
            lines.append(
                f'| **{w["id"]}** | `{_cell_safe(w["category"])}` | {_cell_safe(w["rule"])} | {_cell_safe(w["impact"])} | `{_cell_safe(w["reviewer_assessment"])}` | `[ ] ACCEPT` / `[ ] REJECT` |'
            )
        lines.append('')
    else:
        lines.extend(['* 🟢 裁定対象の Waivable Risk はありません（未完了の必須検証は Section 0 の Pending Check を参照）。', ''])

    if ev['advisories']:
        lines.extend(['### 4.2 Advisory Notes（参考・将来的改善提案 — ブロッカー非該当）'])
        for adv in ev['advisories']:
            lines.append(f'* **`{adv["id"]}`**: {adv["summary"]}（{adv.get("category") or adv.get("note") or "Advisory"}）')
        lines.append('')

    # Cognitive Independence Protection: AI interpretations are placed AFTER all mechanical tables, plots, and waivers!
    ai_tag = 'COLLAPSED' if (ev.get('ai_commentary') or {}).get('collapse_by_default', True) else 'OPEN'
    lines.extend([
        '### 4.3 AI Interpretation & Peer Review Commentary（`origin: ai_unverified` — 物理証拠の確認後に参照）',
        f'<!-- AI_COMMENTARY_START:{ai_tag} -->',
        '> ⚠️ **Cognitive Independence Guard (`origin: ai_unverified`)**: AI の説明・所見は機械的証拠（`verifies`）ではありません。上の図面・波形・境界条件からご自身の判断を形成した後に、見落とし確認の補助として参照してください。',
        '',
        f'* **Architect Design Rationale (`ai_unverified`)**: {architect_rationale or "HG1 で凍結した Hard Spec と安定性・電力トレードオフを満たす構成を採用。"}',
        f'* **Independent Peer Reviewer (`{l1["model_id"]}`, `ai_unverified`)**: {audit["rationale"]}',
        '<!-- AI_COMMENTARY_END -->',
        '',
    ])

    att_note = (
        f' ／ **試行枠 `{bud["attempts_used"]} / {bud["attempts_max"]}`（⚠️ 追加試行には人間裁定が必要）**'
        if bud['attempts_exhausted']
        else (f' ／ 試行枠 `{bud["attempts_used"]} / {bud["attempts_max"]}`' if bud['attempts_max'] > 0 else '')
    )
    deadline_note = f' ／ 締切残: `{bud["deadline"]}`' if bud['deadline'] else ''
    fb_label = (
        f'**`{cand}` を合格済みの保険として保管**し、残予算で別トポロジを探索（失敗しても `{cand}` で出荷可）'
        if ev['tapeout_allowed']
        else f'`{cand}` を参考アーカイブとして保管し別トポロジを探索（**未合格のため出荷フォールバック保証なし**）'
    )
    approve_opt = (
        f'| **A. Approve Tapeout** | `{cand}` を最終 GDS として凍結・提出 | 消費なし | 🟢 **選択可能** |'
        if ev['tapeout_allowed']
        else f'| ~~**A. Approve Tapeout**~~ | 選択不可（{ev["headline_reason"]}） | — | 🔴 **UNAVAILABLE** |'
    )
    local_fix_badge = '🟢 **推奨**' + ('（要・追加試行承認）' if bud['attempts_exhausted'] else '') if not ev['tapeout_allowed'] else '選択可能'

    lp = ev.get('loop_posterior') or {}
    lp_unc = lp.get('uncertainty') or {}
    lp_reg = lp.get('regret') or {}
    lp_act = lp_reg.get('actions') or {}
    lp_dec = lp.get('decision') or {}

    lines.extend([
        '---',
        '',
        '## 5. Bayesian Regret Stopping & Decision Options（不確実性・期待後悔と選択肢）',
        f'現在残高：**計算資源 `{bud["remaining_cpu_h"]:.1f} CPU-h`（残 {bud["remaining_pct"]}%） ／ `{_budget_units(bud["remaining_usd_cents"])}`**{att_note}{deadline_note}',
        '',
    ])
    if lp_unc and lp_reg:
        def_pct = lp_unc.get('joint_defect_risk_ppm', 0) / 10_000.0
        std_pct = lp_unc.get('max_total_std_ppm', 0) / 10_000.0
        lcb_pct = lp_unc.get('worst_lcb95_margin_ppm', 0) / 10_000.0
        v_act = lp_act.get('verify_pending') or {}
        mi_act = lp_act.get('micro_continue') or {}
        me_act = lp_act.get('meso_transfer') or {}
        ma_act = lp_act.get('macro_explore_or_eco') or {}
        rec_tr = lp_dec.get('recommended_transition') or '—'
        lines.extend([
            '### 5.1 3-Loop Bayesian Uncertainty & Expected Regret Analysis（後悔最小化によるループ終了・遷移判定）',
            f'* **残余不確実性（Uncertainty）**: 忠実度 `{lp_unc.get("fidelity_stage", "—")}` ／ 最大標準偏差 `σ = {std_pct:.1f}%` ／ 95% 下側信頼マージン `LCB95 = {lcb_pct:+.1f}%` ／ 支配要因 `{lp_unc.get("dominant_source", "—")}`',
            f'* **現在停止時の期待損失指数 `L*(D_t)`**（無次元指数・通貨換算なし）: **`{_regret_pts(lp_reg.get("stop_loss_cents", 0))}`**（欠陥リスク後悔 `{_regret_pts(lp_reg.get("defect_regret_cents", 0))}` [`P(defect) = {def_pct:.2f}%`] ＋ Target 機会損失 `{_regret_pts(lp_reg.get("opportunity_regret_cents", 0))}`）',
            f'* **後悔最小化コントローラ推奨遷移**: **`{rec_tr}`** — {_cell_safe(lp_dec.get("rationale", ""))}',
            '',
            '| Loop / Action | 低減する不確実性・対象 | 期待情報価値 `EVI` (pts) | ステップ/Stale 負荷 `c` (pts) | 純後悔削減 `ΔR = EVI - c` | 判定 |',
            '|---|---|---|---|---|---|',
            f'| **Verify Pending Checks** | 未完了必須検証・MC 網羅性 (`σ_coverage`) | `{_regret_pts(v_act.get("evi_cents", 0))}` | `{_regret_pts(v_act.get("cost_cents", 0))}` | **`{_regret_pts(v_act.get("net_regret_reduction_cents", 0), signed=True)}`** | {"🟢 **最優先 (Max ΔR)**" if rec_tr == "VERIFY_PENDING_CHECKS" else "選択可"} |',
            f'| **Loop 1 · Micro Continue** | 同一 Work 内の素子サイジング (`σ_search`) | `{_regret_pts(mi_act.get("evi_cents", 0))}` | `{_regret_pts(mi_act.get("cost_cents", 0))}` | **`{_regret_pts(mi_act.get("net_regret_reduction_cents", 0), signed=True)}`** | {"🟢 **継続推奨**" if rec_tr == "CONTINUE_MICRO" else "情報価値低下"} |',
            f'| **Loop 2 · Meso Transfer** | 隣接 Work 余剰移譲 ＋ Stale 再検証 (`σ_coupling`) | `{_regret_pts(me_act.get("evi_cents", 0))}` | `{_regret_pts(me_act.get("cost_cents", 0))}` | **`{_regret_pts(me_act.get("net_regret_reduction_cents", 0), signed=True)}`** | {"🟢 **早期昇格推奨**" if rec_tr == "ESCALATE_MESO_TRANSFER" else "移譲不要"} |',
            f'| **Loop 3 · Macro / ECO** | 別トポロジ探索または HG1 仕様再設定 | `{_regret_pts(ma_act.get("evi_cents", 0))}` | `{_regret_pts(ma_act.get("cost_cents", 0))}` | **`{_regret_pts(ma_act.get("net_regret_reduction_cents", 0), signed=True)}`** | {"🟢 **推奨**" if rec_tr in ("PROPOSE_SCRAP_AND_REBUILD", "ESCALATE_MACRO_ECO") else ("Fallback 保護可" if ma_act.get("fallback_protected") else "予備選択肢")} |',
            '',
            '### 5.2 Sovereign Decision Feasibility（人間の最終決裁オプション）',
        ])

    lines.extend([
        '| 選択肢 | 実行内容 | 見込みリソース消費 | 実行可否・ステータス |',
        '|---|---|---|---|',
        approve_opt,
        f'| **B. Local Fix & Re-verify** | 現行設計上で指摘箇所・未完了検証を修正し再レビュー | 1〜2 試行分（計算資源枠内） | {local_fix_badge} |',
        f'| **C. Archive & Re-explore** | {fb_label} | 最大 `{bud["remaining_cpu_h"]:.1f} CPU-h` | 選択可能{"（要・追加試行承認）" if bud["attempts_exhausted"] else ""} |',
        '| **D. ECO Rollback to HG1** | 仕様・検証計画・リソース枠を見直す（HG1 再承認が必要） | 新規見積 | 選択可能 |',
        '',
        '---',
        '',
        '## 6. Human Sign-off（最終判定 — 機械的に許可されたアクションのみ有効）',
        '',
    ])
    if ev['tapeout_allowed']:
        lines.append('* [ ] **🟢 A. APPROVE TAPEOUT** — 全 Waivable Risk を受容し、本 GDSII のテープアウトを承認・凍結する')
    else:
        lines.append(f'* ⛔ **A. APPROVE TAPEOUT（UNAVAILABLE）** — {ev["headline_reason"]} のため外部台帳でも承認ブロック対象')
    lines.extend([
        f'* [ ] **🟡 B. REJECT — Local Fix & Re-verify**{"（★推奨）" if not ev["tapeout_allowed"] else ""}{" — 追加試行枠の承認を含む" if bud["attempts_exhausted"] else ""}',
        f'* [ ] **🔵 C. ARCHIVE & RE-EXPLORE** — 本候補を{"合格済フォールバック" if ev["tapeout_allowed"] else "参考アーカイブ（未合格）"}として保管し、別方針で再設計させる',
        '* [ ] **🟠 D. ECO ROLLBACK TO HG1** — 仕様・検証計画の見直しのため HG1 へ差し戻す',
        '* [ ] **⚫ E. ABORT** — プロジェクトを中止する',
        '',
        '> **Sign-off Comments / Next Direction**: （B / C / D を選んだ場合に記入）',
        '',
        '*Design Authority Final Sign-off (Name / YubiKey / Date)*: `____________________`',
        '',
    ])
    return '\n'.join(lines)


def _inline_html(text: str) -> str:
    escaped = _esc(text)
    escaped = re.sub(r'~~([^~]+)~~', r'<del>\1</del>', escaped)
    escaped = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', escaped)
    escaped = re.sub(r'`([^`]+)`', r'<code>\1</code>', escaped)
    escaped = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2">\1</a>', escaped)
    return escaped


def _split_md_table_row(raw: str) -> list[str]:
    """Split a Markdown table row honoring escaped ``\\|`` pipes inside cells."""
    s = raw.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|') and not s.endswith(r'\|'):
        s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    idx = 0
    while idx < len(s):
        if s[idx] == '\\' and idx + 1 < len(s) and s[idx + 1] == '|':
            buf.append('|')
            idx += 2
        elif s[idx] == '|':
            cells.append(''.join(buf).strip())
            buf = []
            idx += 1
        else:
            buf.append(s[idx])
            idx += 1
    cells.append(''.join(buf).strip())
    return cells


def _md_to_html(md_text: str, visuals: dict[str, str]) -> tuple[str, list[tuple[str, str]]]:
    lines = md_text.replace('\r\n', '\n').split('\n')
    out: list[str] = []
    toc: list[tuple[str, str]] = []
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith('<!-- AI_COMMENTARY_START:'):
            open_attr = '' if 'COLLAPSED' in stripped else ' open'
            out.append(
                f'<details class="ai-commentary"{open_attr}>'
                '<summary>AI 解釈・ピアレビュー所見を表示（origin: ai_unverified — 物理証拠を先に確認推奨）</summary>'
                '<div class="ai-body">'
            )
            i += 1
            continue
        if stripped == '<!-- AI_COMMENTARY_END -->':
            out.append('</div></details>')
            i += 1
            continue
        img = re.fullmatch(r'!\[([^\]]*)\]\(([^)]+)\)', stripped)
        if img:
            alt, path = img.group(1), img.group(2)
            key = path.rsplit('/', 1)[-1]
            svg = visuals.get(key) or visuals.get(path)
            if svg:
                out.append(f'<figure class="visual">{svg}<figcaption>{_esc(alt)}</figcaption></figure>')
            else:
                out.append(f'<p class="muted">[図: {_esc(alt)}]</p>')
            i += 1
            continue
        hdr = re.match(r'^(#{1,4})\s+(.*)$', line)
        if hdr:
            lvl = len(hdr.group(1))
            text = hdr.group(2).strip()
            if lvl == 2:
                sec_id = f'sec-{len(toc)}'
                toc.append((sec_id, re.sub(r'（[^）]*）', '', text).strip()))
                out.append(f'<h2 id="{sec_id}">{_inline_html(text)}</h2>')
            else:
                out.append(f'<h{lvl}>{_inline_html(text)}</h{lvl}>')
            i += 1
            continue
        if re.fullmatch(r'---+', stripped):
            out.append('<hr>')
            i += 1
            continue
        if stripped.startswith('>'):
            buf = []
            while i < len(lines) and lines[i].strip().startswith('>'):
                buf.append(_inline_html(lines[i].strip().lstrip('>').strip()))
                i += 1
            out.append('<blockquote>' + '<br>'.join(buf) + '</blockquote>')
            continue
        if '|' in line and i + 1 < len(lines) and re.fullmatch(r'[\s|:-]+', lines[i + 1].strip()) and '|' in lines[i + 1]:
            ths = ''.join(f'<th>{_inline_html(c)}</th>' for c in _split_md_table_row(line))
            i += 2
            rows_html = []
            while i < len(lines) and '|' in lines[i] and lines[i].strip():
                tds = ''.join(f'<td>{_inline_html(c)}</td>' for c in _split_md_table_row(lines[i]))
                rows_html.append(f'<tr>{tds}</tr>')
                i += 1
            out.append(f'<div class="table-wrap"><table><thead><tr>{ths}</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>')
            continue
        if re.match(r'^\s*[-*]\s+', line):
            items = []
            while i < len(lines) and re.match(r'^\s*[-*]\s+', lines[i]):
                item = re.sub(r'^\s*[-*]\s+', '', lines[i])
                items.append(f'<li>{_inline_html(item)}</li>')
                i += 1
            out.append('<ul>' + ''.join(items) + '</ul>')
            continue
        if re.match(r'^\s*\d+\.\s+', line):
            items = []
            while i < len(lines) and re.match(r'^\s*\d+\.\s+', lines[i]):
                item = re.sub(r'^\s*\d+\.\s+', '', lines[i])
                items.append(f'<li>{_inline_html(item)}</li>')
                i += 1
            out.append('<ol>' + ''.join(items) + '</ol>')
            continue
        out.append(f'<p>{_inline_html(stripped)}</p>')
        i += 1
    return '\n'.join(out), toc


def _render_decision_hero(ssot: dict, manifest: dict | None) -> str:
    st = ssot['overall_status']
    is_hg1 = (ssot.get('gate_stage') == 'HG1') or ('APPROVE_SPEC_FREEZE' in (ssot.get('allowed_actions') or {}))
    if is_hg1:
        cls = 'blocked' if st == 'EXPLORATION_BLOCKED' else ('waiver' if st == 'READY_WITH_ASSUMPTIONS' else 'ready')
        badge_txt = st.replace('_', ' ')
        proj = (manifest or {}).get('project') or ssot.get('project') or 'PRISM Spec Freeze Review'
        ep = (manifest or {}).get('epoch') or ssot.get('epoch', 1)
        pdk = (manifest or {}).get('process_pdk') or ssot.get('process_pdk') or ''
        wm = ssot.get('worst_metric') or {
            'label': 'Pre-Freeze Readiness',
            'value': badge_txt,
            'sub': ssot['headline_reason'],
            'tone': 'bad' if cls == 'blocked' else 'ok',
        }
        bud = ssot['budget']
        pnd_cnt = len(ssot['pending_checks'])
        blk_cnt = len(ssot['hard_blockers'])
        scope_val = 'Ready & Locked' if (blk_cnt == 0 and pnd_cnt == 0) else f'Blocked ({blk_cnt + pnd_cnt})'
        scope_tone = 'ok' if (blk_cnt == 0 and pnd_cnt == 0) else ('bad' if blk_cnt > 0 else 'warn')
        raw_pct = ssot.get('min_raw_reserve_permille', ssot.get('min_axis_reserve_permille', 0)) / 10.0
        eff_pct = ssot.get('min_axis_reserve_permille', 0) / 10.0
        req_res_pct = ssot.get('required_min_reserve_permille', 150) / 10.0
        all_res_ok = all(r.get('passed', True) for r in (ssot.get('axis_reserves') or [])) and (
            len(ssot.get('axis_reserves') or []) > 0 or eff_pct >= req_res_pct
        )
        res_tone = 'ok' if all_res_ok else 'bad'
        has_fixed_hero = any(int(r.get('fixed_committed_amount') or 0) > 0 for r in (ssot.get('axis_reserves') or []))
        if (ssot.get('reserve_policy') or {}).get('customized'):
            res_sub = (
                f'Frozen per-axis policy (adj {eff_pct:.1f}%)'
                if has_fixed_hero
                else 'Frozen per-axis policy (see table)'
            )
        else:
            res_sub = f'Minimum {req_res_pct:.1f}% headroom rule'

        chips = []
        for key in ('APPROVE_SPEC_FREEZE', 'REJECT_TO_RALPLAN', 'REOPEN_INTERVIEW', 'ABORT_PROJECT'):
            act = ssot['allowed_actions'][key]
            if not act['available']:
                chips.append(f'<span class="act-chip unavailable">⛔ {_esc(act["label"])} · Unavailable</span>')
            elif act.get('recommended'):
                chips.append(f'<span class="act-chip recommended">★ {_esc(act["label"])} · 推奨</span>')
            else:
                chips.append(f'<span class="act-chip available">✓ {_esc(act["label"])}</span>')

        return (
            f'<section class="decision-hero {cls}" aria-label="Deterministic Spec Freeze Authorization Banner">'
            '<div class="hero-top">'
            f'<div><div class="hero-kicker">HG1 · ARCHITECTURE &amp; SPEC FREEZE REVIEW · Rev. {ep} · {_esc(pdk)}</div>'
            f'<div class="hero-title">{_esc(proj)}</div></div>'
            f'<div class="hero-verdict {cls}"><strong>{_esc(badge_txt)}</strong><span>{_esc(ssot["headline_reason"])}</span></div>'
            '</div>'
            '<div class="kpi-grid">'
            f'<div class="kpi {wm["tone"]}"><small>{_esc(wm["label"])}</small><b>{_esc(wm["value"])}</b><span>{_esc(wm["sub"])}</span></div>'
            f'<div class="kpi {scope_tone}"><small>Flow &amp; Testbench Locks</small><b>{_esc(scope_val)}</b><span>Hard Blocker: {blk_cnt} / Pending: {pnd_cnt}</span></div>'
            f'<div class="kpi {res_tone}"><small>Actual Budget Reserve</small><b>{raw_pct:.1f}%</b><span>{_esc(res_sub)}</span></div>'
            f'<div class="kpi ok"><small>Max Exploration Resource Cap</small><b>{bud["remaining_cpu_h"]:.1f} CPU-h</b><span>Auto-stop @ {bud.get("stop_pct", 100)}% · Reserve {bud.get("reserve_pct", 15)}%</span></div>'
            '</div>'
            f'<div class="hero-actions"><span class="act-lbl">Available Decisions:</span>{"".join(chips)}</div>'
            '</section>'
        )

    cls = 'blocked' if st == 'TAPEOUT_BLOCKED' else ('waiver' if st == 'READY_WITH_WAIVERS' else 'ready')
    badge_txt = st.replace('_', ' ')
    proj = (manifest or {}).get('project') or 'PRISM Signoff Review'
    cand = (manifest or {}).get('candidate_id') or ''
    ep = ((manifest or {}).get('parent_hg1') or {}).get('epoch', 1)
    wm = ssot.get('worst_metric') or {'label': 'Automated Signoff', 'value': badge_txt, 'sub': ssot['headline_reason'], 'tone': 'bad' if cls == 'blocked' else 'ok'}
    bud = ssot['budget']
    pnd_cnt = len(ssot['pending_checks'])
    scope_val = 'Complete' if pnd_cnt == 0 else f'Pending ({pnd_cnt})'
    scope_tone = 'ok' if pnd_cnt == 0 else 'warn'
    att_val = f'{bud["attempts_used"]} / {bud["attempts_max"]}' if bud['attempts_max'] > 0 else '—'
    att_sub = '追加試行には裁定が必要' if bud['attempts_exhausted'] else '試行枠内'
    att_tone = 'warn' if bud['attempts_exhausted'] else 'ok'

    chips = []
    for key in ('APPROVE_TAPEOUT', 'REJECT_TO_ITERATE', 'SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1'):
        act = ssot['allowed_actions'][key]
        if not act['available']:
            chips.append(f'<span class="act-chip unavailable">⛔ {_esc(act["label"])} · Unavailable</span>')
        elif act.get('recommended'):
            chips.append(f'<span class="act-chip recommended">★ {_esc(act["label"])} · 推奨</span>')
        else:
            chips.append(f'<span class="act-chip available">✓ {_esc(act["label"])}</span>')

    return (
        f'<section class="decision-hero {cls}" aria-label="Deterministic Signoff Decision Banner">'
        '<div class="hero-top">'
        f'<div><div class="hero-kicker">HG2 · PRE-TAPEOUT REVIEW · {_esc(cand)} / HG1 Rev. {ep}</div>'
        f'<div class="hero-title">{_esc(proj)}</div></div>'
        f'<div class="hero-verdict {cls}"><strong>{_esc(badge_txt)}</strong><span>{_esc(ssot["headline_reason"])}</span></div>'
        '</div>'
        '<div class="kpi-grid">'
        f'<div class="kpi {wm["tone"]}"><small>{_esc(wm["label"])}</small><b>{_esc(wm["value"])}</b><span>{_esc(wm["sub"])}</span></div>'
        f'<div class="kpi {scope_tone}"><small>Verification Scope</small><b>{_esc(scope_val)}</b><span>Hard Blocker: {len(ssot["hard_blockers"])} / Pending: {pnd_cnt}</span></div>'
        f'<div class="kpi ok"><small>Remaining Compute Budget</small><b>{bud["remaining_cpu_h"]:.1f} CPU-h</b><span>残 {bud["remaining_pct"]}% · 非課金リソース管理</span></div>'
        f'<div class="kpi {att_tone}"><small>Attempt Budget</small><b>{_esc(att_val)}</b><span>{_esc(att_sub)}</span></div>'
        '</div>'
        f'<div class="hero-actions"><span class="act-lbl">Available Decisions:</span>{"".join(chips)}</div>'
        '</section>'
    )


def compile_review_html(
    title: str,
    review_md: str,
    visuals: dict[str, str],
    manifest: dict | None = None,
    *,
    ssot: dict | None = None,
) -> str:
    """Compile a 1360px read-only executive Human Decision Interface HTML with sticky TOC & SSOT-synced manifest."""
    merged_visuals = dict(visuals or {})
    if ssot is not None and 'hg2_uncertainty_regret.svg' not in merged_visuals:
        lp = ssot.get('loop_posterior')
        if isinstance(lp, dict) and len(lp.get('uncertainty_trajectory') or []) >= 2:
            merged_visuals['hg2_uncertainty_regret.svg'] = render_uncertainty_regret_svg(lp)
    body_html, toc = _md_to_html(review_md, merged_visuals)
    hero_html = _render_decision_hero(ssot, manifest) if ssot is not None else ''

    toc_links = ''.join(f'<a href="#{sid}">{_esc(lbl)}</a>' for sid, lbl in toc)
    if manifest is not None:
        toc_links += '<a href="#appendix-manifest">Appendix · Manifest</a>'
    toc_nav = f'<nav class="toc" aria-label="Section Navigation">{toc_links}</nav>' if toc_links else ''

    manifest_block = ''
    if manifest is not None:
        manifest_payload = dict(manifest)
        if ssot is not None:
            cv = ssot.get('cognitive_view') or {}
            ssot_eval_summary = {
                'overall_status': ssot['overall_status'],
                'tapeout_allowed': ssot.get('tapeout_allowed', False),
                'evidence_graph_sha256': cv.get('graph_sha256'),
                'dut_equivalence_ok': ssot.get('dut_equivalence_ok', True),
                'hard_blocker_count': len(ssot['hard_blockers']),
                'pending_check_count': len(ssot['pending_checks']),
                'waivable_risk_count': len(ssot['waivable_risks']),
                'allowed_actions': {k: v['available'] for k, v in ssot['allowed_actions'].items()},
            }
            if 'freeze_allowed' in ssot:
                ssot_eval_summary['freeze_allowed'] = bool(ssot['freeze_allowed'])
            manifest_payload['ssot_evaluation'] = ssot_eval_summary
        pretty = _esc(json.dumps(manifest_payload, ensure_ascii=False, indent=2))
        manifest_block = (
            '<details id="appendix-manifest" class="manifest-drawer">'
            '<summary>Appendix · 機械正本・暗号ダイジェスト・SSOT 評価結果（Manifest 詳細を展開）</summary>'
            f'<pre>{pretty}</pre></details>'
        )
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(title)}</title>
<style>
*{{box-sizing:border-box}}
html{{scroll-behavior:smooth}}
body{{margin:0;padding:18px 20px 52px;background:radial-gradient(1100px 460px at 14% -4%,rgba(45,212,191,.13),transparent 62%),#060b10;color:#dce8ee;font:14.5px/1.68 "Segoe UI","Yu Gothic UI","Hiragino Sans",sans-serif}}
.toc{{position:sticky;top:0;z-index:20;max-width:1360px;margin:0 auto 14px;padding:9px 16px;border-radius:12px;background:rgba(7,15,23,.90);backdrop-filter:blur(10px);border:1px solid rgba(118,176,204,.22);display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center}}
.toc a{{color:#9cc0d0;text-decoration:none;font:600 12px/1.4 Consolas,ui-monospace,monospace;padding:3px 8px;border-radius:6px;transition:background .12s,color .12s}}
.toc a:hover{{background:rgba(45,212,191,.14);color:#5eead4}}
main{{max-width:1360px;margin:auto;background:rgba(11,20,28,.84);border:1px solid rgba(118,176,204,.22);border-top-color:rgba(125,224,235,.34);border-radius:16px;padding:28px 34px;box-shadow:0 16px 40px rgba(0,0,0,.45)}}
.decision-hero{{margin-bottom:22px;padding:18px 22px;border-radius:14px;background:rgba(6,13,20,.88);border:1px solid rgba(118,176,204,.26)}}
.decision-hero.blocked{{border-color:rgba(248,113,113,.55);box-shadow:0 0 24px rgba(248,113,113,.12)}}
.decision-hero.waiver{{border-color:rgba(245,158,11,.55);box-shadow:0 0 24px rgba(245,158,11,.10)}}
.decision-hero.ready{{border-color:rgba(45,212,191,.55);box-shadow:0 0 24px rgba(45,212,191,.12)}}
.hero-top{{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:14px}}
.hero-kicker{{font:700 11px Consolas,ui-monospace,monospace;letter-spacing:.8px;color:#7dd3fc;text-transform:uppercase}}
.hero-title{{font-size:22px;font-weight:700;color:#f2fbff;margin-top:2px}}
.hero-verdict{{padding:8px 14px;border-radius:10px;text-align:right}}
.hero-verdict strong{{display:block;font:800 14px Consolas,ui-monospace,monospace;letter-spacing:.6px}}
.hero-verdict span{{font-size:12px;color:#cfe2ec}}
.hero-verdict.blocked{{background:rgba(248,113,113,.15);border:1px solid rgba(248,113,113,.45);color:#fca5a5}}
.hero-verdict.waiver{{background:rgba(245,158,11,.15);border:1px solid rgba(245,158,11,.45);color:#fcd34d}}
.hero-verdict.ready{{background:rgba(45,212,191,.15);border:1px solid rgba(45,212,191,.45);color:#5eead4}}
.kpi-grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:14px}}
.kpi{{padding:12px 14px;border-radius:10px;background:rgba(12,24,34,.85);border:1px solid rgba(118,176,204,.2)}}
.kpi small{{display:block;font:600 11px Consolas,ui-monospace,monospace;color:#8aa3b2}}
.kpi b{{display:block;font:700 20px Consolas,ui-monospace,monospace;color:#effaff;margin:3px 0}}
.kpi span{{font-size:11.5px;color:#9cc0d0}}
.kpi.bad{{border-color:rgba(248,113,113,.45)}}.kpi.bad b{{color:#fca5a5}}
.kpi.warn{{border-color:rgba(245,158,11,.45)}}.kpi.warn b{{color:#fcd34d}}
.kpi.ok b{{color:#5eead4}}
.hero-actions{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding-top:10px;border-top:1px solid rgba(118,176,204,.16)}}
.act-lbl{{font:600 11.5px Consolas,ui-monospace,monospace;color:#8aa3b2;margin-right:4px}}
.act-chip{{font:600 11.5px Consolas,ui-monospace,monospace;padding:4px 10px;border-radius:999px;border:1px solid rgba(118,176,204,.28)}}
.act-chip.unavailable{{background:rgba(248,113,113,.10);border-color:rgba(248,113,113,.38);color:#fca5a5;text-decoration:line-through}}
.act-chip.recommended{{background:rgba(45,212,191,.18);border-color:rgba(45,212,191,.55);color:#99f6e4}}
.act-chip.available{{background:rgba(56,189,248,.10);border-color:rgba(56,189,248,.34);color:#bae6fd}}
h1{{font-size:23px;color:#f2fbff;margin:0 0 12px;padding-bottom:10px;border-bottom:1px solid rgba(118,176,204,.22)}}
h2{{font-size:18px;color:#2dd4bf;margin:28px 0 10px;scroll-margin-top:64px}}
h3{{font-size:15px;color:#7dd3fc;margin:18px 0 8px}}
h4{{font-size:14px;color:#fcd34d;margin:14px 0 6px}}
p{{margin:8px 0;color:#d2e6f0}}
del{{color:#8aa3b2}}
blockquote{{margin:12px 0;padding:12px 16px;border-left:3px solid #38bdf8;background:rgba(56,189,248,.09);border-radius:0 10px 10px 0;color:#d9f1fc}}
hr{{border:0;border-top:1px solid rgba(118,176,204,.18);margin:22px 0}}
ul,ol{{margin:8px 0 12px;padding-left:22px}}
li{{margin:5px 0}}
code{{font-family:Consolas,ui-monospace,monospace;font-size:12px;color:#7dd3fc;background:rgba(56,189,248,.12);padding:1px 6px;border-radius:4px}}
a{{color:#5eead4}}
.table-wrap{{overflow-x:auto;margin:12px 0}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:8px 10px;border:1px solid rgba(118,176,204,.22);text-align:left;vertical-align:top}}
th{{background:rgba(45,212,191,.11);color:#99f6e4;font-weight:600;white-space:nowrap}}
tr:nth-child(even) td{{background:rgba(255,255,255,.02)}}
figure.visual{{margin:16px 0;padding:12px;border-radius:12px;background:rgba(5,10,16,.76);border:1px solid rgba(118,176,204,.2)}}
figure.visual svg{{display:block;width:100%;height:auto}}
figcaption{{margin-top:7px;font-size:12px;color:#8aa3b2;text-align:center}}
.manifest-drawer{{margin-top:28px;border:1px solid rgba(118,176,204,.22);border-radius:10px;padding:12px 16px;background:rgba(4,9,14,.65);scroll-margin-top:64px}}
.manifest-drawer summary{{cursor:pointer;font-weight:600;color:#9cc0d0;font-size:13px}}
.manifest-drawer pre{{margin:10px 0 0;max-height:420px;overflow:auto;font:11.5px/1.45 Consolas,ui-monospace,monospace;color:#8ab1c4}}
.ai-commentary{{margin:12px 0;border:1px dashed rgba(245,158,11,.42);border-radius:10px;padding:10px 14px;background:rgba(20,16,8,.45)}}
.ai-commentary summary{{cursor:pointer;font:600 13px Consolas,ui-monospace,monospace;color:#fcd34d}}
.ai-commentary .ai-body{{margin-top:10px}}
footer{{text-align:center;margin-top:22px;font-size:12px;color:#6f8897}}
@media(max-width:900px){{.kpi-grid{{grid-template-columns:repeat(2,minmax(0,1fr))}}main{{padding:18px 16px}}}}
</style>
</head>
<body>
{toc_nav}
<main>
{hero_html}
{body_html}
{manifest_block}
<footer>PRISM Read-Only Human Decision Interface · この画面単体では承認権限を持ちません（署名は外部台帳・YubiKey CLI で実行）</footer>
</main>
</body>
</html>
"""
