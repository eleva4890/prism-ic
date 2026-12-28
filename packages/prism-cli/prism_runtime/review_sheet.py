"""Human-first 3-minute HG1/HG2 review sheets, deterministic SVG visuals, and standalone HTML compiler.

Design principle:
- Machine hashes, container digests, file paths, and raw corner logs belong strictly in manifest.yaml / manifest.json.
- Human review sheets (HG1_REVIEW.md / HG2_REVIEW.md / *_review.html) present deterministic visuals,
  plain-language trade-offs, anti-loophole criteria, waivers, and budget options for a 3-minute decision.
"""
from __future__ import annotations

from html import escape
import re

from prism_core.hg2_dossier import unsupported_integrity_objection
from prism_core.evidence_graph import (
    compile_evidence_graph,
    compile_hg1_evidence_graph,
    project_view,
    verify_graph,
    verify_lossless_risk,
)
from .hg1_review_sheet import (
    _budget_units,
    _cell_safe,
    evaluate_hg1_ssot,
    hg1_pdr_review_md,
    hg1_review_md,
)
from .review_html import compile_review_html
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
    if unit_low in ('mv', 'v', 'uv', 'µv', 'ps', 'ns', 'us', 'µs', 'ms', 'mhz', 'khz', 'ghz', 'hz'):
        return (f'{delta:+.1f} {unit}', tone)
    if unit_low in ('ma', 'ua', 'µa', 'mw', 'uw', 'µw', 'um2', 'µm²'):
        if lim > 0:
            pct = (delta / lim) * 100.0
            return (f'{delta:+.2f} {unit} ({pct:+.1f}%)', tone)
        return (f'{delta:+.2f} {unit}', tone)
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



def _scorecard_from_must_checks(must_checks: list[dict]) -> list[dict]:
    """Deterministically parse Layer-0 must_checks into typed scorecard rows when explicit scorecard is omitted."""
    rows: list[dict] = []
    for chk in (must_checks or []):
        lim_raw = str(chk.get('must_limit') or '').strip()
        meas_raw = str(chk.get('worst_measured') or '').strip()
        m_lim = re.match(r'^(>=|<=|>|<|==|=)?\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*(.*)$', lim_raw)
        if not m_lim:
            continue
        op_str = m_lim.group(1)
        direction = 'min' if op_str in ('>=', '>') else 'max'
        lim_val = float(m_lim.group(2))
        unit = m_lim.group(3).strip()
        # A unit exponent, corner number, or second quantity is not the worst value.
        measured = re.fullmatch(r'([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*(.*)', meas_raw)
        if not measured or measured[2].strip() != unit or op_str not in ('>=', '<='):
            continue
        meas_val = float(measured[1])
        rows.append({
            'block': str(chk.get('contract_id') or 'Top'),
            'name': str(chk.get('metric') or chk.get('contract_id') or 'Must Check'),
            'unit': unit,
            'direction': direction,
            'limit': lim_val,
            'measured': meas_val,
            'corner': str(chk.get('worst_corner') or '条件未提示'),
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
    from prism_core.review_plots import pending_plots
    plots = manifest['layer0_ci'].get('review_evidence', {}).get('plots', [])
    pending_checks = [*(pending_checks or []), *pending_plots(plots)]
    eff_scorecard = list(eff_scorecard)
    for plot in plots:
        if plot['status'] == 'missing':
            continue
        spec = plot['spec']
        eff_scorecard.append({'name': spec['metric'], 'block': spec['block'], 'unit': spec['unit'],
                              'limit': spec['limit'], 'measured': plot['worst'], 'direction': spec['direction'],
                              'corner': plot['condition'], 'spec_tier': 'hard' if spec['required'] else 'target',
                              'status': plot['status'].upper()})
    enriched_specs: list[dict] = []
    for row in eff_scorecard:
        m_txt, tone = format_physical_margin(row)
        enriched_specs.append({**row, 'margin_text': m_txt, 'tone': tone})

    measured = [{**row, 'scope': node['id']} for node in manifest['layer0_ci'].get('nodes', [])
                for row in node.get('check_bindings', [])]
    if measured:
        check_bindings = [*measured, *(check_bindings or [])]
        coverage = list(coverage or [])
        docs = manifest['layer0_ci'].get('review_evidence', {}).get('documents', {})
        for b in measured:
            row = {'test': f"{b['scope']}.{b['check']}", 'planned': b['planned'],
                   'executed': b['executed'], 'failed': b['failed']}
            detail = docs.get(b['scope'], {}).get('coverage', {})
            if isinstance(detail, dict) and isinstance(detail.get(b['check']), list):
                row['cases'] = detail[b['check']]
            coverage.append(row)
    graph = compile_evidence_graph(
        project=manifest['project'],
        epoch=int((manifest.get('parent_hg1') or {}).get('epoch', 1)),
        candidate_id=manifest['candidate_id'],
        current_commit=str(manifest.get('worktree_ref') or ''),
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
    from prism_core.hg2_dossier import bind_signoff_state, evaluate_human_decision, mechanical_blockers
    bud = view['budget']
    verdict = bind_signoff_state(manifest, {**view, **view['falsify']}) if 'approval_authority' in manifest else manifest
    for choice, action in view['allowed_actions'].items():
        if 'approval_authority' not in manifest:
            action['available'] = False
            action['reason'] = '資料見本のため正式な操作はできません'
            continue
        legal = evaluate_human_decision(verdict, choice, verified_hardware_signature=True,
                                        pivot_counterexample=choice == 'ECO_ROLLBACK_TO_HG1',
                                        accepted_waiver_ids=verdict['required_waiver_ids'])
        action['available'] = legal['allowed']
        if not legal['allowed']:
            action['recommended'] = False
            action['reason'] = '現状では選択不可 ・ ' + view['headline_reason']
        elif choice == 'ECO_ROLLBACK_TO_HG1':
            action['reason'] = '反例の明示と HG1 再審査が必要'
        elif choice == 'APPROVE_TAPEOUT':
            action['reason'] = '外部署名と全 Waiver の明示受容が必要' if verdict['required_waiver_ids'] else '外部署名が必要'
        elif choice == 'SCRAP_AND_REBUILD':
            action['reason'] = '参考候補として保存。出荷保証なし'
    accounting = manifest['layer0_ci'].get('budget_accounting') or {}
    cpu_max = int(accounting.get('max_cpu_minutes', 0))
    # The percentage beside CPU hours must use CPU usage, independent of billing.
    cpu_pct = round(bud['remaining_cpu_minutes'] * 100 / cpu_max) if cpu_max else 0
    falsify = view['falsify']
    return {
        'mechanical_blocker_count': len(mechanical_blockers(falsify)),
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
        'dut_equivalence_ok': view['trace']['dut_equivalence_ok'] if view['trace']['bindings'] else None,
        'ai_commentary': view['ai_commentary'],
        'loop_posterior': view['loop_posterior'],
        'budget': {
            'remaining_usd_cents': bud['remaining_usd_cents'] if accounting.get('usage_verified') is True else None,
            'remaining_pct': cpu_pct,
            'remaining_cpu_h': round(bud['remaining_cpu_minutes'] / 60.0, 2),
            'attempts_used': bud['attempts_used'],
            'attempts_max': bud['attempts_max'],
            'attempts_exhausted': bud['attempts_exhausted'],
            'deadline': bud['deadline'],
        },
        'allowed_actions': view['allowed_actions'],
        'derived_scorecard': enriched_specs,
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
    scorecard = ev['derived_scorecard']
    l0 = manifest['layer0_ci']
    l1 = manifest['layer1_reviewer']
    # Keep objections visible above the fold, while reserving AI prose for the appendix.
    objections = []
    links = audit.get('integrity_finding_ids', {})
    integrity = audit.get('integrity_checks') or {}
    if integrity and unsupported_integrity_objection(audit):
        objections.append('* ⚠️ **Layer-0 停止** — integrity_finding_ids の対応情報が不完全です。')
    for key, ok in integrity.items():
        if ok:
            continue
        ids = links.get(key) if isinstance(links, dict) else None
        refs = ', '.join(_cell_safe(f'{r["id"]} ({r["evidence_ref"]})') for r in audit['findings']
                         if isinstance(ids, list) and r['id'] in ids)
        action = '人間が物理的影響を裁定'
        if key in ('hg1_oracle_intact', 'test_conditions_valid'):
            action = (f'凍結・測定証拠を再照合 — hg1_freeze_intact={l0["hg1_freeze_intact"]}, '
                      f'CI={_cell_safe(str(l0["official_ci_run_id"]))}, must_checks={len(l0["must_checks"])}')
        objections.append(f'* ⚠️ 要照合 `{key}`（{action}）｜指摘と根拠: {refs or "対応未確認"}')
    bud = ev['budget']
    cand = manifest['candidate_id']
    prev_cand = manifest['fallback_archive_refs'][0] if manifest.get('fallback_archive_refs') else None
    archive_note = f'（比較対象アーカイブ: `{prev_cand}`）' if prev_cand else '（初回候補）'

    status_banner = {
        'TAPEOUT_BLOCKED': f'🔴 **TAPEOUT BLOCKED**（{ev["headline_reason"]}）',
        'READY_WITH_WAIVERS': f'🟡 **READY WITH WAIVERS**（{ev["headline_reason"]}）',
        'READY_FOR_SIGNOFF': f'🟢 **READY FOR SIGN-OFF**（{ev["headline_reason"]}）',
    }[ev['overall_status']]

    from prism_core.hg2_dossier import mechanical_blockers
    l0_ok = not ev['pending_checks'] and not mechanical_blockers(ev) and bool(l0.get('all_can_tapeout')) and bool(l0.get('hg1_freeze_intact'))
    l0_badge = '🟢 **PASS**（全評価済 Hard Spec 適合・HG1 凍結基準無改ざん）' if l0_ok else '🔴 **BLOCKED**（Hard Blocker または Pending Check。Waiver 不可）'
    pnd_badge = f'🟡 **PENDING ({len(ev["pending_checks"])} 件)**（必須検証未完了 — Waiver 代替不可）' if ev['pending_checks'] else '記録された未完了検証 0 件'
    dut_badge = '⚪ **UNVERIFIED**（DUT 照合情報なし）'
    if ev.get('bindings'):
        dut_badge = ('🟢 **VERIFIED**（提示されたノード内の DUT が一致）' if ev['dut_equivalence_ok']
                     else '🔴 **MISMATCH**（テストベンチ間 DUT 不一致検出）')

    lines = [
        f'# [HG2] Pre-Tapeout Signoff Review: {manifest["project"]}',
        '',
        f'* **Overall Gate Verdict (Evidence Graph SSOT)**: {status_banner}',
        f'* **Candidate**: `{cand}`{archive_note}　｜　**Spec Baseline**: `HG1 Rev. {manifest["parent_hg1"]["epoch"]}`',
        f'* **Layer 0 · Automated Signoff**: {l0_badge}',
        f'* **Mandatory Verification Scope**: {pnd_badge}　｜　**DUT Equivalence**: {dut_badge}',
        f'* **Layer 1 · Independent Peer Review (`{l1["model_id"]}`)**: `{l1["verdict"]}`（P0: `{l1["p0_count"]}` ／ Waivable Risk: `{len(ev["waivable_risks"])}`）',
        *objections,
        f'* **署名対象と測定証拠**　[HG2 manifest]({manifest_link})',
        '',
        '---',
        '',
        '## 0. Decision Summary（総合判定）',
        '**製造提出不可**' if not ev['tapeout_allowed'] else '**外部裁定待ち・未承認**',
        '',
        '| 項目 | 判定 / 値 | 備考 |',
        '|---|---|---|',
        f'| **最終ゲート状態** | `{ev["overall_status"]}` | {_cell_safe(ev["headline_reason"])} |',
        f'| **Hard Blocker（機械違反は免除不可）** | **`{len(mechanical_blockers(ev))} 件`** | Reviewerの異議は別途表示 |',
        f'| **Pending Check（免除不可）** | **`{len(ev["pending_checks"])} 件`** | 必須検証の未完了・網羅性不足・未検証前提（Waiver 代替不可） |',
        f'| **Waivable Risk（人間裁定）** | **`{len(ev["waivable_risks"])} 件`** | 許容可能な残留リスク（明示的 Accept が必要） |',
        f'| **残リソース / 試行枠** | 計算資源 `{bud["remaining_cpu_h"]:.1f} CPU-h`（残 {bud["remaining_pct"]}%） · `{_budget_units(bud["remaining_usd_cents"]) if bud["remaining_usd_cents"] is not None else "利用額未確認"}` | 試行 `{bud["attempts_used"]} / {bud["attempts_max"]}`{" ⚠️ 追加試行には裁定が必要" if bud["attempts_exhausted"] else ""} |',
        f'| **Approve Tapeout 可否** | **{"🟢 選択可能" if ev["tapeout_allowed"] else "🔴 選択不可（Unavailable）"}** | {_cell_safe(ev["allowed_actions"]["APPROVE_TAPEOUT"]["reason"])} |',
        '',
    ]

    for row in scorecard:
        margin, tone = format_physical_margin(row)
        if tone == 'fail' and row.get('spec_tier') != 'target':
            lines.append(f"* **FAIL**　{_cell_safe(row['name'])}　{row['measured']} {row.get('unit', '')} ／ 規格 {row['limit']}　余裕 {margin}")
    for row in ev['coverage']:
        if row['status'] != 'COMPLETE':
            lines.append(f"* {_cell_safe(row['test'])}　{row['executed']} / {row['planned']:,} 条件　{row['status']}")
    lines.append('')
    missing_arts = list(l0.get('missing_artifacts') or [])
    if missing_arts:
        lines.extend([
            f'> 🔴 **Missing Required Tapeout Artifacts（必須成果物欠落）**: `{", ".join(missing_arts)}` — 実ファイル／測定証跡から検証済みハッシュが取得できないため Tapeout 承認不可。',
            '',
        ])

    if ev['hard_blockers'] or ev['pending_checks']:
        lines.extend([
            '### 必須検証の停止理由と独立監査の異議（機械違反は免除不可）',
            '| Class | ID | Category | 内容 | 解決条件 |',
            '|---|---|---|---|---|',
        ])
        for b in ev['hard_blockers']:
            category = 'Reviewer P0（正式異議処理）' if b.get('node_id') == 'RSK:l1:p0' else 'Hard Blocker'
            lines.append(f'| 🔴 **{category}** | `{b["id"]}` | {_cell_safe(b["category"])} | {_cell_safe(b["summary"])} | {_cell_safe(b["resolution"])} |')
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
        '*▲ 緑＝十分マージンあり ／ 黄＝マージン薄（要確認） ／ 赤＝未達（測定段階は個別の検証記録を参照）*',
        '',
        '### 1.1 Spec Compliance Matrix（確認できた条件内の代表値と最悪値）',
        '物理量ごとの実単位マージン（`°` / `mV` / `dB` / `mA` / `violations`）と、`Hard Spec`（必須）vs `Target`（設計目標）の区分を明示しています。',
        '',
        '| Block | Parameter | Tier | Limit | Typ（記録時のみ） | Worst-Case | Worst Corner / Stat | Physical Margin | Status |',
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
            corner = _cell_safe(row.get('corner') or '条件未提示')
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
    if l0['must_checks']:
        for chk in l0['must_checks']:
            if any(row.get('block') == chk['contract_id'] and row.get('name') == chk['metric'] for row in scorecard):
                continue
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
            '| Test | 計画 | 実行 | 有効 | 合格 | 不合格 | 未実行 | 無効・未収束 | Coverage | Status | Note |',
            '|---|---|---|---|---|---|---|---|---|---|---|',
        ])
        for c in ev['coverage']:
            st_icon = '🟢 COMPLETE' if c['status'] == 'COMPLETE' else ('🔴 FAIL' if c['status'] == 'FAIL' else '🟠 PENDING')
            lines.append(
                f'| **{_cell_safe(c["test"])}** | {c["planned"]} | {c["executed"]} | {c.get("valid", "未確認")} | {c.get("passed", "未確認")} | {c["failed"]} | {max(0, c["planned"]-c["executed"])} | {c.get("invalid", "未確認")} | `{c["coverage_pct"]}%` | {st_icon} | {_cell_safe(c["note"] or "—")} |'
            )

        for row in ev['coverage']:
            if row.get('invalid'):
                lines.append(f"* {_cell_safe(row['test'])}　未収束 {row['not_converged']} ／ 異常終了 {row['aborted']} ／ その他の無効 {row['invalid'] - row['not_converged'] - row['aborted']}")
    else:
        lines.append('検証網羅性の記録なし。最悪値は提示された測定範囲に限ります。')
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
    for label, name in ev.get('inspection_figures', []):
        lines.extend([f'![{_cell_safe(label)}](./visuals/{name})', ''])
    for detail in ev.get('inspection_notes', []):
        lines.append('* ' + _cell_safe(detail))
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
        for label in ('回路図', 'レイアウト'):
            if not any(label in title for title, _ in ev.get('inspection_figures', [])):
                lines.append(f'* {label}　未提出（Builder）')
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
        '凍結条件と照合できた測定値を表示します。抽出条件とツールは各検査の一次記録を参照してください。',
        '',
    ])
    for plot in l0.get('review_evidence', {}).get('plots', []):
        if plot['status'] == 'missing':
            spec = plot['spec']
            lines.append(f"* {_cell_safe(spec['id'])}　{'必須・未完了' if spec['required'] else '参考・未提出'}　{plot['reason']}")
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
            '描画可能な特性データは未提出です。', '',
        ])

    lines.extend([
        '### Operating Point & SOA Check（動作点・安全動作領域チェック）',
        f'* **動作点・SOA（Safe Operating Area）チェック**: {soa_summary or "未提出（動作点・安全動作領域を裏付ける測定記録なし）"}',
        '',
        '---',
        '',
        '## 4. Independent Review & Waivers（独立監査と例外受容）',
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

    lines.extend(['### 独立監査の指摘と根拠', ''])
    for finding in audit.get('findings', []):
        lines.extend([f"* **{_cell_safe(finding['id'])} ・ {finding['severity']}**　{_cell_safe(finding['node'])}　{_cell_safe(finding['summary'])}",
                      f"* 根拠　{_cell_safe(finding['evidence_ref'])}　対応する例外　{_cell_safe(finding.get('waiver_id') or 'なし')}"])
    if manifest.get('escalation_state') == 'BLOCKED_REVIEWER':
        lines.append('監査側の P0 に対する異議は全対象 ID と理由を指定する正式手順に限ります。機械違反や必須検証不足は免除できません。')
    lines.append('')
    # Cognitive Independence Protection: AI interpretations are placed AFTER all mechanical tables, plots, and waivers!
    ai_tag = 'COLLAPSED' if (ev.get('ai_commentary') or {}).get('collapse_by_default', True) else 'OPEN'
    lines.extend([
        '### 4.3 AI Interpretation & Peer Review Commentary（`origin: ai_unverified` — 物理証拠の確認後に参照）',
        f'<!-- AI_COMMENTARY_START:{ai_tag} -->',
        '> ⚠️ **Cognitive Independence Guard (`origin: ai_unverified`)**: AI の説明・所見は機械的証拠（`verifies`）ではありません。上の図面・波形・境界条件からご自身の判断を形成した後に、見落とし確認の補助として参照してください。',
        '',
        f'* **Architect Design Rationale (`ai_unverified`)**: {architect_rationale or "未提出（Architect の設計記録なし）"}',
        f'* **Independent Peer Reviewer (`{l1["model_id"]}`, `ai_unverified`)**: {_cell_safe(audit["rationale"])}',
        '<!-- AI_COMMENTARY_END -->',
        '',
    ])

    att_note = (
        f' ／ **試行枠 `{bud["attempts_used"]} / {bud["attempts_max"]}`（⚠️ 追加試行には人間裁定が必要）**'
        if bud['attempts_exhausted']
        else (f' ／ 試行枠 `{bud["attempts_used"]} / {bud["attempts_max"]}`' if bud['attempts_max'] > 0 else '')
    )
    deadline_note = f' ／ 締切残: `{bud["deadline"]}`' if bud['deadline'] else ''
    lp = ev.get('loop_posterior') or {}
    lp_unc = lp.get('uncertainty') or {}
    lp_reg = lp.get('regret') or {}
    lp_act = lp_reg.get('actions') or {}
    lp_dec = lp.get('decision') or {}

    lines.extend([
        '---',
        '',
        '## 5. Decision Options（残予算と次の選択肢）',
        '探索予測は資源配分の参考情報です。製品の合否や測定実績と区別してください。',
        f'現在残高：**計算資源 `{bud["remaining_cpu_h"]:.1f} CPU-h`（残 {bud["remaining_pct"]}%） ／ `{_budget_units(bud["remaining_usd_cents"]) if bud["remaining_usd_cents"] is not None else "利用額未確認"}`**{att_note}{deadline_note}',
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
        '| 選択肢 | 条件・影響 | 可否 |',
        '|---|---|---|',
    ])
    for action in ev['allowed_actions'].values():
        state = '署名手続きへ' if action['available'] else '選択不可'
        if action['available'] and action.get('requires_attempt_override'):
            state = '追加試行には人間の裁定が必要'
        lines.append(f"| {action['label']} | {_cell_safe(action['reason'])} | {state} |")
    from prism_core.canonical import digest
    from prism_core.hg2_dossier import bind_signoff_state
    lines.extend(['', '## 6. Human Sign-off（最終裁定）', '',
                  f"* 対象　{_cell_safe(cand)} ・ HG1 Epoch {manifest['parent_hg1']['epoch']}",
                  '* **APPROVE TAPEOUT（UNAVAILABLE）**　' + ev['headline_reason'] if not ev['tapeout_allowed'] else '* 署名・必要な受容を待っています。',
                  '* 必要な Waiver ID　' + ', '.join(manifest.get('required_waiver_ids') or ['なし']),
                  '* 外部台帳で対象を照合し、正式な署名手順で裁定してください。このページでは署名できません。',
                  '', '## Appendix. Evidence Manifest（一次証拠と再現資料）', '',
                  '* [HG2 manifest](./hg2_manifest.json)　' + _short_sha(digest(bind_signoff_state(manifest, ev))) if 'approval_authority' in manifest else '正式な署名対象は未提示',
                  '* HG1　' + _short_sha(manifest['parent_hg1'].get('manifest_sha256', '未提示')),
                  '* [検証詳細](./HG2_DOSSIER.md) ・ [独立監査票](./REVIEWER_AUDIT.md) ・ [Evidence Graph](./evidence_graph.json)',
                  '* 凍結元と候補を指定した再測定・出荷前再照合には prism hg2-decision の検証手順を使用。',
                  ''])
    return '\n'.join(lines)
