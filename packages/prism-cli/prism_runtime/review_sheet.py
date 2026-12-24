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

from .xschem_svg import normalize_xschem_render, render_xschem_svg, validate_xschem_doc

__all__ = [
    'compile_review_html',
    'hg1_review_md',
    'hg2_review_md',
    'normalize_xschem_render',
    'render_budget_breakdown_svg',
    'render_dag_topology_svg',
    'render_margin_heatmap_svg',
    'render_schematic_svg',
    'render_waveform_svg',
    'render_xschem_svg',
    'validate_xschem_doc',
]


def _esc(text: object) -> str:
    return escape(str(text), quote=True)


def _usd(cents: int) -> str:
    return f'${cents / 100:.2f}'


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
                            title: str = 'チップ別 Atomic Gate DAG と担当体制') -> str:
    """Deterministic SVG DAG topology diagram."""
    works = work_nodes or ['W_main']
    w = 720
    h = max(170, 76 + len(works) * 56)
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
    start_y = mid_y - (len(works) * 54 - 8) / 2
    for i, work in enumerate(works):
        wy = start_y + i * 54
        box(252, wy, 118, 44, 'WORK', work, '#38bdf8')
        edge(222, mid_y, 252, wy + 22, dashed=True)
        edge(370, wy + 22, 404, mid_y - 28)
        edge(370, wy + 22, 404, mid_y + 28)
    box(404, mid_y - 50, 114, 44, 'CHECK', 'Budget Audit', '#2dd4bf')
    box(404, mid_y + 6, 114, 44, 'INTEG', integration_label[:14], '#818cf8')
    edge(518, mid_y - 28, 548, mid_y)
    edge(518, mid_y + 28, 548, mid_y)
    box(548, mid_y - 23, 72, 46, 'GATE', 'HG2', '#f59e0b')
    edge(620, mid_y, 644, mid_y - 22, dashed=True)
    edge(620, mid_y, 644, mid_y + 22, dashed=True)
    box(644, mid_y - 44, 62, 38, 'SHIP', 'Tapeout', '#f87171')
    box(644, mid_y + 6, 62, 38, 'EDV', 'Next', '#7dd3fc')
    parts.append('</svg>')
    return ''.join(parts)


def render_margin_heatmap_svg(metrics: list[dict], *, title: str = '性能・マージン一覧ヒートマップ（緑＝余裕 / 黄＝崖際 / 赤＝未達）') -> str:
    """Deterministic SVG margin heatmap for HG2 1-minute report card."""
    if not metrics:
        return ''
    w, row_h = 700, 44
    h = 44 + len(metrics) * row_h + 12
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.22)"/>',
        f'<text x="16" y="24" fill="#9cc0d0" font-size="11.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    for idx, m in enumerate(metrics):
        y = 42 + idx * row_h
        status = str(m.get('status', 'PASS')).upper()
        val = float(m['measured'])
        lim = float(m['limit'])
        direction = m.get('direction', 'max')
        if lim > 0:
            pct = ((val - lim) / lim * 100.0) if direction == 'min' else ((lim - val) / lim * 100.0)
        else:
            pct = 100.0 if val == 0 else -100.0
        if 'FAIL' in status or pct < 0:
            col, badge = '#f87171', f'未達 {pct:+.0f}%'
        elif 'WARN' in status or pct < 15:
            col, badge = '#f59e0b', f'崖際 +{pct:.0f}%'
        else:
            col, badge = '#2dd4bf', f'余裕 +{pct:.0f}%'
        unit = (' ' + str(m.get('unit', ''))) if m.get('unit') else ''
        fill_ratio = max(0.08, min(1.0, (pct + 20.0) / 100.0)) if pct >= 0 else 0.08
        parts.append(f'<text x="16" y="{y + 18}" fill="#e6f6fc" font-size="12" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(m["name"])}</text>')
        parts.append(f'<text x="16" y="{y + 33}" fill="#7f9bab" font-size="10" font-family="Consolas,monospace">{_esc(m.get("corner", ""))}</text>')
        bx, bw = 250, 230
        parts.append(f'<rect x="{bx}" y="{y + 11}" width="{bw}" height="14" rx="5" fill="rgba(148,179,196,0.14)"/>')
        parts.append(f'<rect x="{bx}" y="{y + 11}" width="{bw * fill_ratio:.1f}" height="14" rx="5" fill="{col}"/>')
        meas_txt = f"{m['measured']}{unit}"
        parts.append(f'<text x="{bx + bw + 12}" y="{y + 22}" fill="#effaff" font-size="12" font-family="Consolas,monospace" font-weight="700">{_esc(meas_txt)}</text>')
        parts.append(f'<rect x="{w - 110}" y="{y + 8}" width="94" height="20" rx="5" fill="rgba(14,28,40,0.9)" stroke="{col}"/>')
        parts.append(f'<text x="{w - 63}" y="{y + 22}" text-anchor="middle" fill="{col}" font-size="10.5" font-family="Consolas,monospace" font-weight="700">{_esc(badge)}</text>')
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
) -> str:
    """Render the zero-hash, visual-first 3-minute HG1 human approval sheet (HG1_REVIEW.md)."""
    kind_label = f'初回着工（Epoch {epoch}）' if not eco_diff else f'ECO 再承認（Epoch {epoch}）'
    lines = [
        f'# 【HG1 着工承認】 {project}',
        '> **ステータス**: 🟢 機械プリチェック全通過（Contract 整合・Walking Skeleton 貫通・保護ルール確認済）',
        f'> **区分**: {kind_label} ｜ **対象**: `{target_pdk}` ｜ **詳細ログ**: [`hg1_manifest.yaml`]({manifest_link})',
        '',
    ]
    if eco_diff:
        lines.extend([
            f'> 🔄 **【ECO 再承認：前回 Epoch {max(1, epoch - 1)} からの変更点】**',
            f'> * **なぜ巻き戻したか**: {eco_diff.get("reason", "—")}',
            f'> * **変えること**: {eco_diff.get("changes", "—")}',
            f'> * **やり直しになる範囲**: {eco_diff.get("stale_scope", "—")}',
            '',
        ])
    lines.extend([
        '---',
        '',
        '## 1. まず結論：今回ロックする「約束事」とトレードオフ',
        '',
        '**つくるもの（1〜2行）**',
        f'> {goal}',
        '',
        '**今回、人間が引き受ける最重要トレードオフ**',
        f'* **優先すること**: {prioritize}',
        f'* **割り切ること**: {accept_tradeoff}',
        f'* **AI に任せる範囲**: {delegate_scope}',
        f'* **AI に変えさせない範囲**: {locked_scope}',
        '',
        '---',
        '',
        '## 2. チップの全体像とバジェット（目で見て確認）',
        '',
        '![システムブロック図と境界制約](./visuals/hg1_block_diagram.svg)',
        '*▲ 確認ポイント：外部ピン数、電源ドメイン分離、面積枠の割り当てに無理がないか*',
        '',
        '![電力・面積バジェット配分図](./visuals/hg1_budget_breakdown.svg)',
        '*▲ 確認ポイント：合計が上限に対し最低 15〜20% の予備（余白）を残しているか*',
        '',
        '**実現できる根拠（Pre-HG1 事前検証の要点）**',
        f'* {feasibility_summary}',
        '',
        '---',
        '',
        '## 3. AI が「ズルできない」採点基準になっているか？（Contract & Oracle）',
        '',
        'HG1 承認後、以下のテスト基準はロックされ、Builder AI は編集できません。',
        '**「このテストに通ったチップなら、本当に欲しいものと言えるか？」**を確認してください。',
        '',
        '| 対象 | 絶対に割ってはいけないライン（Must） | 良いほど加点される指標（Objective） | テスト方法の要点（抜け穴チェック用） |',
        '|---|---|---|---|',
    ])
    for row in contracts:
        lines.append(f'| **{row["target"]}** | {row["must"]} | {row["objective"]} | {row["test_method"]} |')
    lines.extend(['', '> ⚠️ **人間の目で見るべき懸念・テストの限界**'])
    for item in (limitations or ['特記事項なし（全項目を標準オラクルで検証）']):
        lines.append(f'> * {item}')
    lines.extend([
        '',
        '---',
        '',
        '## 4. 進め方（DAG・エージェント体制）と撤退ライン',
        '',
        '![チップ別DAGと担当エージェント構成図](./visuals/hg1_dag_topology.svg)',
        '*▲ 確認ポイント：各 Work の並列構成と、Builder と別ベンダーの Reviewer 配置を確認*',
        '',
        '**お金・時間のブレーキ（予算と自動停止ルール）**',
        (f'* **総予算上限**: LLM `{_usd(compute_budget["hard_cap_usd_cents"])}` ／ '
         f'計算時間 `{compute_budget["max_cpu_minutes"] / 60:.1f} CPU-h`（うち {compute_budget["reserve_pct"]}% は診断・ECO 予備枠）'),
        '* **自動で止めて人間に聞く条件**:',
        f'  1. 予算を **{compute_budget["warn_pct"]}%** 使った時点でアラート、**{compute_budget["stop_pct"]}%** で強制停止',
        f'  2. 同じブロックで **{abort_policy["stagnation_limit"]} 回連続** 改善しない（停滞）場合',
        f'  3. レイアウト後の性能が目標から **{abort_policy["physical_impossibility_pct"]}% 以上** 乖離した場合',
        '',
        '---',
        '',
        '## 5. 決裁（着工判断）',
        '',
        '* [ ] **🟢 承認して着工する（Approve）** — この仕様・採点基準・体制・予算でロックし、自律設計を開始する',
        '* [ ] **🔴 差し戻す（Reject）** — 以下の点を修正させて再提出させる（条件付き承認は不可）',
        '',
        '> **修正指示 / メモ**: （差し戻し時のみ記入）',
        '',
        '*署名（外部台帳・YubiKey / Handle / 日時）*: `____________________`',
        '',
    ])
    return '\n'.join(lines)


def _margin_pill(metric: dict) -> str:
    status = str(metric.get('status', 'PASS')).upper()
    val, lim = float(metric['measured']), float(metric['limit'])
    direction = metric.get('direction', 'max')
    if lim > 0:
        pct = ((val - lim) / lim * 100.0) if direction == 'min' else ((lim - val) / lim * 100.0)
    else:
        pct = 100.0 if val == 0 else -100.0
    if 'FAIL' in status or pct < 0:
        return f'🔴 {pct:+.0f}% 未達'
    if 'WARN' in status or pct < 15:
        return f'🟡 +{pct:.0f}%（崖際）'
    return f'🟢 +{pct:.0f}% 余白'


def hg2_review_md(
    manifest: dict,
    audit: dict,
    *,
    scorecard: list[dict] | None = None,
    architect_rationale: str | None = None,
    manifest_link: str = './hg2_manifest.json',
) -> str:
    """Render the zero-hash, visual-first 3-minute HG2 human decision sheet (HG2_REVIEW.md)."""
    l0 = manifest['layer0_ci']
    l1 = manifest['layer1_reviewer']
    ba = l0['budget_accounting']
    rem_usd = max(0, ba['hard_cap_usd_cents'] - ba['spent_usd_cents'])
    rem_pct = int(round(rem_usd * 100 / max(1, ba['hard_cap_usd_cents'])))
    rem_cpu_h = max(0.0, (ba['max_cpu_minutes'] - ba['spent_cpu_minutes']) / 60.0)
    l0_badge = '🟢 全 Must 条件クリア・HG1 基準の改ざん無し' if l0['all_can_tapeout'] and l0['hg1_freeze_intact'] else '🔴 Layer 0 失格（Waiver 不可）'
    if l1['verdict'] == 'PASS_TO_HUMAN':
        l1_badge = '🟢 重大欠陥 0 件 ／ 要確認 Waiver 0 件'
    elif l1['verdict'] == 'ESCALATE_WITH_WAIVERS':
        l1_badge = f'🟡 **要リスク判断（P0 重大欠陥: 0 件 ／ 要確認 Waiver: {len(manifest["required_waiver_ids"])} 件）**'
    else:
        l1_badge = f'🔴 **BLOCK（P0 重大欠陥: {l1["p0_count"]} 件 — 差し戻し必須）**'

    cand = manifest['candidate_id']
    prev_cand = manifest['fallback_archive_refs'][0] if manifest.get('fallback_archive_refs') else '前回候補'
    lines = [
        f'# 【HG2 テープアウト最終決裁】 {manifest["project"]}（候補 `{cand}`）',
        f'> **Layer 0（CI 物理検証）**: {l0_badge}',
        f'> **Layer 1（独立 Reviewer 監査）**: {l1_badge}',
        f'> **親ベースライン**: `HG1 Epoch {manifest["parent_hg1"]["epoch"]}` ｜ **機械正本**: [`hg2_manifest.json`]({manifest_link})',
        '',
        '---',
        '',
        '## 1. 1 分でわかる通信簿（目標との距離 ＆ 過去候補との比較）',
        '',
        '![性能・マージン一覧ヒートマップ](./visuals/hg2_margin_dashboard.svg)',
        '*▲ 緑＝十分余裕あり ／ 黄＝崖際（要注意） ／ 赤＝未達*',
        '',
        f'| 重要指標 | HG1 の約束（上限 / 下限） | 今回の実力（最悪値） | 余裕度 | 過去候補 (`{prev_cand}`) との差 |',
        '|---|---|---|---|---|',
    ]
    if scorecard:
        for row in scorecard:
            unit = (' ' + str(row.get('unit', ''))) if row.get('unit') else ''
            limit_str = ('`>= ' if row.get('direction') == 'min' else '`<= ') + f'{row["limit"]}{unit}`'
            meas_str = f'**`{row["measured"]}{unit}`**' + (f' ({row["corner"]})' if row.get('corner') else '')
            lines.append(f'| **{row["name"]}** | {limit_str} | {meas_str} | {_margin_pill(row)} | {row.get("delta", "—")} |')
    else:
        for chk in l0['must_checks']:
            pill = '🟢 合格' if chk['passed'] else '🔴 未達'
            lines.append(
                f'| **{chk["metric"]}** | `{chk["must_limit"]}` | **`{chk["worst_measured"]}`** ({chk["worst_corner"]}) '
                f'| {pill} ({chk["margin"]}) | — |'
            )

    lines.extend([
        '',
        '---',
        '',
        '## 2. 目で見て確かめる証拠（Visual Inspection Pack）',
        '',
        '数値が通っていても、アナログ設計の異常は絵に出ます。以下を確認してください。',
        '',
        '### 2.1 回路トポロジ / レイアウト構成',
        '![回路・レイアウト構成図](./visuals/hg2_layout_top.svg)',
        '* **見るべき点**: 電源配線の分離、アナログ／デジタル間の隔離、ケルビン帰還・ピン配置の妥当性',
        f'* **設計の意図（Architect / Builder 要約）**: {architect_rationale or "HG1 契約の Must 条件と省電力・安定性トレードオフを満たす構成を採用。"}',
        '',
        '### 2.2 最悪コーナー波形',
        '![最悪コーナー波形](./visuals/hg2_worst_waveforms.svg)',
        '* **見るべき点**: ステップ応答のリンギング、オーバーシュート／アンダーシュートの収束、LCO（発振）の有無',
        '',
        '---',
        '',
        '## 3. 独立 Reviewer（別ベンダー AI）からの直球レポート',
        '',
        f'> **Reviewer（`{l1["model_id"]}`）の総合所見**:',
        f'> 「{audit["rationale"]}」',
        '',
        '### 人間が判断すべきリスク一覧（Waiver 裁定）',
        '**※ すべて「受容」しない限り、テープアウト承認は成立しません。**',
        '',
    ])
    waivers = audit.get('waivers') or []
    if waivers:
        for idx, w in enumerate(waivers, 1):
            lines.extend([
                f'#### 🟡 リスク {idx}（`{w["id"]}`）：{w["rule"]}',
                f'* **発生源**: `{w["source"]}`',
                f'* **最悪のシナリオ**: {w["impact"]}',
                f'* **Reviewer 査定**: `{w["reviewer_assessment"]}`',
                '* **あなたの判断**: `[ ] リスクを受容する（Accept）` ／ `[ ] 却下して直させる（Reject）`',
                '',
            ])
    else:
        lines.extend(['* 🟢 要裁定リスク（Waiver）はありません。', ''])

    lines.extend([
        '---',
        '',
        '## 4. 残りの予算で「何を買えるか？」（次の一手ガイド）',
        '',
        f'今の予算残高は **LLM `{_usd(rem_usd)}`（残り {rem_pct}%）／ 計算時間 `{rem_cpu_h:.1f} CPU-h`** です。',
        '',
        '| 選択肢 | 何が起きるか | コスト見込み | 保険（安全網） |',
        '|---|---|---|---|',
        f'| **A. このままテープアウト** | `{cand}` を最終 GDSII として確定・署名 | 追加 `$0` | — |',
        '| **B. 今の回路を微修正（Loop 2）** | 上記の懸念点だけを絞って再調整・再検証 | 約 `$4〜6` | — |',
        f'| **C. ゼロから別案に挑戦（Loop 3）** | **`{cand}` を合格済みの保険として保管**し、残予算で別トポロジを探索 | 最大 `{_usd(rem_usd)}` | **失敗しても `{cand}` で必ず出せる** |',
        '| **D. 仕様からやり直す（ECO→HG1）** | 目標やテスト基準自体を見直す（HG1 再承認が必要） | 新規見積 | 現行資産は可能な限り維持 |',
        '',
        '---',
        '',
        '## 5. 最終決裁（Sovereign Decision）',
        '',
        '* [ ] **🟢 A. テープアウトを承認する（Approve Tapeout）** — 上記 Waiver をすべて受容し、製造データを凍結',
        '* [ ] **🟡 B. 現行設計を微修正させる（Reject to Iterate / Loop 2）**',
        '* [ ] **🔵 C. これを保険に残し、別方針で再設計させる（Scrap & Rebuild / Loop 3）**',
        '* [ ] **🟠 D. HG1 へ巻き戻して仕様・体制を見直す（ECO Rollback to HG1）**',
        '* [ ] **⚫ E. プロジェクトを中止する（Abort）**',
        '',
        '> **次の一手への指示（B / C / D を選んだ場合）**: （記入欄）',
        '',
        '*最終署名（外部台帳・YubiKey / Handle / 日時）*: `____________________`',
        '',
    ])
    return '\n'.join(lines)


def _inline_html(text: str) -> str:
    escaped = _esc(text)
    escaped = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', escaped)
    escaped = re.sub(r'`([^`]+)`', r'<code>\1</code>', escaped)
    escaped = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2">\1</a>', escaped)
    return escaped


def _md_to_html(md_text: str, visuals: dict[str, str]) -> str:
    lines = md_text.replace('\r\n', '\n').split('\n')
    out: list[str] = []
    i = 0

    def split_row(raw: str) -> list[str]:
        return [c.strip() for c in raw.strip().strip('|').split('|')]

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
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
            out.append(f'<h{lvl}>{_inline_html(hdr.group(2))}</h{lvl}>')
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
            ths = ''.join(f'<th>{_inline_html(c)}</th>' for c in split_row(line))
            i += 2
            rows_html = []
            while i < len(lines) and '|' in lines[i] and lines[i].strip():
                tds = ''.join(f'<td>{_inline_html(c)}</td>' for c in split_row(lines[i]))
                rows_html.append(f'<tr>{tds}</tr>')
                i += 1
            out.append(f'<table><thead><tr>{ths}</tr></thead><tbody>{"".join(rows_html)}</tbody></table>')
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
    return '\n'.join(out)


def compile_review_html(
    title: str,
    review_md: str,
    visuals: dict[str, str],
    manifest: dict | None = None,
) -> str:
    """Compile a 3-minute human review sheet + inline deterministic SVGs + collapsed manifest into one HTML file."""
    body_html = _md_to_html(review_md, visuals)
    manifest_block = ''
    if manifest is not None:
        pretty = _esc(json.dumps(manifest, ensure_ascii=False, indent=2))
        manifest_block = (
            '<details class="manifest-drawer"><summary>機械正本・暗号ダイジェスト（manifest 詳細を展開）</summary>'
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
body{{margin:0;padding:28px 18px 48px;background:radial-gradient(900px 420px at 14% -4%,rgba(45,212,191,.13),transparent 62%),#060b10;color:#dce8ee;font:15px/1.7 "Segoe UI","Yu Gothic UI","Hiragino Sans",sans-serif}}
main{{max-width:920px;margin:auto;background:rgba(11,20,28,.82);border:1px solid rgba(118,176,204,.2);border-top-color:rgba(125,224,235,.32);border-radius:16px;padding:30px 36px;box-shadow:0 16px 40px rgba(0,0,0,.45)}}
h1{{font-size:24px;color:#f2fbff;margin:0 0 14px;padding-bottom:10px;border-bottom:1px solid rgba(118,176,204,.22)}}
h2{{font-size:18px;color:#2dd4bf;margin:26px 0 10px}}
h3{{font-size:15px;color:#7dd3fc;margin:18px 0 8px}}
h4{{font-size:14.5px;color:#fcd34d;margin:16px 0 6px}}
p{{margin:8px 0;color:#d2e6f0}}
blockquote{{margin:12px 0;padding:12px 16px;border-left:3px solid #38bdf8;background:rgba(56,189,248,.09);border-radius:0 10px 10px 0;color:#d9f1fc}}
hr{{border:0;border-top:1px solid rgba(118,176,204,.18);margin:22px 0}}
ul,ol{{margin:8px 0 12px;padding-left:22px}}
li{{margin:5px 0}}
code{{font-family:Consolas,ui-monospace,monospace;font-size:12.5px;color:#7dd3fc;background:rgba(56,189,248,.12);padding:1px 6px;border-radius:4px}}
a{{color:#5eead4}}
table{{width:100%;border-collapse:collapse;margin:14px 0;font-size:13.5px}}
th,td{{padding:9px 11px;border:1px solid rgba(118,176,204,.22);text-align:left;vertical-align:top}}
th{{background:rgba(45,212,191,.11);color:#99f6e4;font-weight:600}}
tr:nth-child(even) td{{background:rgba(255,255,255,.02)}}
figure.visual{{margin:16px 0;padding:10px;border-radius:12px;background:rgba(5,10,16,.7);border:1px solid rgba(118,176,204,.18)}}
figure.visual svg{{display:block;width:100%;height:auto}}
figcaption{{margin-top:6px;font-size:12px;color:#8aa3b2;text-align:center}}
.manifest-drawer{{margin-top:28px;border:1px solid rgba(118,176,204,.2);border-radius:10px;padding:10px 14px;background:rgba(4,9,14,.6)}}
.manifest-drawer summary{{cursor:pointer;font-weight:600;color:#9cc0d0;font-size:13px}}
.manifest-drawer pre{{margin:10px 0 0;max-height:360px;overflow:auto;font:11.5px/1.45 Consolas,ui-monospace,monospace;color:#8ab1c4}}
footer{{text-align:center;margin-top:20px;font-size:12px;color:#6f8897}}
</style>
</head>
<body>
<main>
{body_html}
{manifest_block}
<footer>PRISM Human Decision Sheet · この画面単体では承認権限を持ちません（署名は外部台帳・YubiKey CLI で実行）</footer>
</main>
</body>
</html>
"""
