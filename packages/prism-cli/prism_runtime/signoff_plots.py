"""Deterministic Mixed-Signal Signature Plot engine & HG1 Plot Plan freeze validator.

Anti-visual-hacking invariants:
1. Declarative HG1 freeze: plot types, sweep conditions, FFT configs, and fixed axis ranges
   are frozen in ``plot_plan`` (``prism.plot-plan/v1``) before implementation starts.
2. Fixed deterministic renderer (zero LLM code generation): converts measured numeric traces
   directly to standalone XML-escaped SVG with locked axes.
3. Three mandatory visual overlays on every signature plot:
   - Hard Spec forbidden zone / red dashed boundary line(s)
   - All-corner faint background overlay + bold worst-case highlight trace (never Typ-only)
   - Machine-stamped annotation box with worst-case value, corner, and conditions
   - Optional previous-archive dotted comparison trace for Scrap & Rebuild / Loop 3 reviews
"""
from __future__ import annotations

from .i18n import tr as caption

from html import escape
import math
from typing import Any

PLOT_PLAN_SCHEMA = 'prism.plot-plan/v1'

# Standard Mixed-Signal Signature Plot Catalog (reference templates for HG1 Plot Plan selection).
PLOT_CATALOG: dict[str, tuple[dict[str, str], ...]] = {
    'capless_ldo': (
        {'plot_type': 'open_loop_bode', 'title': 'Open-Loop Bode Plot',
         'axes': 'Freq (Hz, log) / Gain (dB), Phase (deg)',
         'sweep': 'I_load (min..max log) × C_L (min..max), all PVT corners'},
        {'plot_type': 'load_transient', 'title': 'Load Transient Response',
         'axes': 'Time (us) / V_out (mV)',
         'sweep': 'I_min <-> I_max step, C_L min & max, ss/tt/ff corners'},
        {'plot_type': 'psrr_freq', 'title': 'PSRR Frequency Response',
         'axes': 'Freq (Hz, log) / PSRR (dB)',
         'sweep': 'Mid/heavy load across PVT corners'},
    ),
    'bgr': (
        {'plot_type': 'temp_curve', 'title': 'Temperature Curve (V_ref vs T)',
         'axes': 'Temp (-40..125°C) / V_ref (mV)',
         'sweep': 'All PVT corners + MC N=200 (Typ & 3σ envelope)'},
        {'plot_type': 'line_reg_startup', 'title': 'Line Regulation / VDD Ramp Startup',
         'axes': 'VDD or Time / V_ref (mV)',
         'sweep': 'Monotonicity & zero-current deadlock check across PVT'},
        {'plot_type': 'mc_histogram', 'title': 'Monte Carlo Distribution (V_ref / TC)',
         'axes': 'Metric / Count',
         'sweep': 'Mismatch + Process MC N=200'},
    ),
    'dsm_adc': (
        {'plot_type': 'fft_spectrum', 'title': 'Output FFT Spectrum (PSD)',
         'axes': 'Freq (Hz, log) / PSD (dBFS/Hz)',
         'sweep': 'Coherent sine -1 dBFS, N_fft>=16384, tt/ss/ff, BW shaded'},
        {'plot_type': 'dynamic_range', 'title': 'SNDR / SNR / SFDR vs Input Amplitude',
         'axes': 'Input (dBFS) / dB',
         'sweep': '-80..0 dBFS sweep'},
        {'plot_type': 'integrator_hist', 'title': 'Integrator Swing Histogram',
         'axes': 'Output Swing / Count',
         'sweep': 'Full-scale sine saturation margin check'},
    ),
    'sar_adc_dac': (
        {'plot_type': 'dnl_inl', 'title': 'Static Linearity (DNL / INL)',
         'axes': 'Code / LSB',
         'sweep': 'Full code sweep + mismatch MC'},
        {'plot_type': 'fft_spectrum', 'title': 'Dynamic FFT Spectrum (ENOB / SFDR)',
         'axes': 'Freq (Hz) / dBFS',
         'sweep': 'Near-Nyquist coherent sine'},
    ),
    'opamp_afe': (
        {'plot_type': 'open_loop_bode', 'title': 'Open-Loop Bode Plot',
         'axes': 'Freq (Hz, log) / Gain (dB), Phase (deg)',
         'sweep': 'C_L & V_cm sweep, all PVT corners'},
        {'plot_type': 'noise_psd', 'title': 'Input-Referred Noise PSD',
         'axes': 'Freq (Hz, log) / nV/√Hz',
         'sweep': '1/f corner and thermal floor across PVT'},
        {'plot_type': 'step_response', 'title': 'Large-Signal Step Response / Slew Rate',
         'axes': 'Time (us) / V_out (V)',
         'sweep': 'Rising & falling steps across PVT'},
    ),
    'pll_vco': (
        {'plot_type': 'phase_noise', 'title': 'Phase Noise PSD',
         'axes': 'Offset Freq (Hz, log) / dBc/Hz',
         'sweep': 'In-band & out-of-band across PVT'},
        {'plot_type': 'lock_transient', 'title': 'Lock Transient (V_ctrl / Freq vs Time)',
         'axes': 'Time (us) / V_ctrl (V)',
         'sweep': 'Min/max frequency step across PVT'},
        {'plot_type': 'tuning_curve', 'title': 'VCO Tuning Curve (f_osc vs V_ctrl)',
         'axes': 'V_ctrl (V) / f_osc (MHz)',
         'sweep': 'All PVT corners overlaid with target band'},
    ),
    'serdes_phy': (
        {'plot_type': 'eye_diagram', 'title': 'Post-Layout Eye Diagram',
         'axes': 'UI / Amplitude (mV)',
         'sweep': 'PRBS worst-channel & worst PVT'},
        {'plot_type': 'channel_s21', 'title': 'Channel + EQ Frequency Response',
         'axes': 'Freq (GHz, log) / Gain (dB)',
         'sweep': 'Worst loss channel + CTLE boost'},
        {'plot_type': 'bathtub_ber', 'title': 'Bathtub Curve (BER vs Phase)',
         'axes': 'Phase (UI) / log10(BER)',
         'sweep': 'Worst corner extrapolated to target BER'},
    ),
}


def _esc(text: object) -> str:
    return escape(str(text), quote=True)


def _num(val: object) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValueError(f'expected finite number, got {val!r}')
    return float(val)


def validate_plot_plan(plan: dict) -> dict:
    """Validate a declarative HG1 Signoff Plot Plan (``prism.plot-plan/v1``) fail-closed."""
    if not isinstance(plan, dict) or plan.get('schema') != PLOT_PLAN_SCHEMA:
        raise ValueError(f'plot_plan schema must be {PLOT_PLAN_SCHEMA}')
    raw_plots = plan.get('plots')
    if not isinstance(raw_plots, list) or not raw_plots:
        raise ValueError('plot_plan must declare at least one required signoff plot')
    seen_ids: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for item in raw_plots:
        if not isinstance(item, dict):
            raise ValueError('plot_plan entry must be a dict')
        pid = str(item.get('id') or '').strip()
        if not pid or pid in seen_ids:
            raise ValueError(f'duplicate or empty plot id: {pid!r}')
        seen_ids.add(pid)
        for req in ('block', 'title', 'plot_type', 'x_axis', 'y_axis', 'sweep_conditions', 'spec_overlay'):
            val = item.get(req)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f'plot {pid!r} missing required field {req!r}')
        entry: dict[str, Any] = {
            'id': pid[:64],
            'block': item['block'].strip()[:64],
            'title': item['title'].strip()[:96],
            'plot_type': item['plot_type'].strip()[:48],
            'x_axis': item['x_axis'].strip()[:64],
            'y_axis': item['y_axis'].strip()[:64],
            'sweep_conditions': item['sweep_conditions'].strip()[:200],
            'spec_overlay': item['spec_overlay'].strip()[:200],
            'required': bool(item.get('required', True)),
        }
        for axis_key in ('x_range', 'y_range', 'y2_range'):
            if axis_key in item and item[axis_key] is not None:
                rng = item[axis_key]
                if not isinstance(rng, list) or len(rng) != 2:
                    raise ValueError(f'plot {pid!r} {axis_key} must be [min, max]')
                lo, hi = _num(rng[0]), _num(rng[1])
                if hi <= lo:
                    raise ValueError(f'plot {pid!r} {axis_key} must have max > min')
                entry[axis_key] = [lo, hi]
        cleaned.append(entry)
    return {'schema': PLOT_PLAN_SCHEMA, 'plots': cleaned}


def verify_plot_bundle(plan: dict, rendered_plots: dict[str, dict]) -> list[str]:
    """Return a list of missing or invalid required plot IDs (empty list == complete)."""
    valid_plan = validate_plot_plan(plan)
    issues: list[str] = []
    for spec in valid_plan['plots']:
        if not spec['required']:
            continue
        pid = spec['id']
        data = rendered_plots.get(pid)
        if not isinstance(data, dict):
            issues.append(f'{pid}: missing')
            continue
        kind = data.get('kind', 'xy')
        if kind == 'histogram':
            bins = data.get('bins')
            if not isinstance(bins, list) or len(bins) < 3:
                issues.append(f'{pid}: insufficient histogram bins')
        else:
            traces = data.get('traces')
            if not isinstance(traces, list) or not traces:
                issues.append(f'{pid}: no traces')
                continue
            if not any(isinstance(t, dict) and t.get('worst') is True for t in traces):
                issues.append(f'{pid}: missing highlighted worst-case trace')
    return issues


def _fmt_eng(val: float, log_axis: bool) -> str:
    if log_axis:
        v = 10.0 ** val
        if v >= 1e9:
            return f'{v / 1e9:g}G'
        if v >= 1e6:
            return f'{v / 1e6:g}M'
        if v >= 1e3:
            return f'{v / 1e3:g}k'
        return f'{v:g}'
    return f'{val:.6g}'


def _stamp_box(
    parts: list[str],
    x: float,
    y: float,
    lines: list[str],
    *,
    align_right: bool = True,
    min_x: float = 62.0,
    max_x: float = 700.0,
) -> None:
    if not lines:
        return
    clean = [str(ln)[:64] for ln in lines[:5]]
    box_w = max(len(ln) for ln in clean) * 6.3 + 18.0
    box_h = len(clean) * 14.5 + 12.0
    bx = (x - box_w) if align_right else x
    bx = max(min_x, min(bx, max_x - box_w))
    parts.append(
        f'<rect x="{bx:.1f}" y="{y:.1f}" width="{box_w:.1f}" height="{box_h:.1f}" rx="6" '
        f'fill="rgba(7,16,25,0.92)" stroke="rgba(248,113,113,0.62)" stroke-width="1.1"/>'
    )
    for idx, ln in enumerate(clean):
        col = '#fca5a5' if idx == 0 else '#d8ecf4'
        wt = ' font-weight="700"' if idx == 0 else ''
        parts.append(
            f'<text x="{bx + 9:.1f}" y="{y + 15 + idx * 14.5:.1f}" fill="{col}" '
            f'font-size="10.0" font-family="Consolas,monospace"{wt}>{_esc(ln)}</text>'
        )


def render_multi_trace_svg(plot: dict) -> str:
    """Render deterministic multi-corner XY / Log-X Signature Plot with anti-hacking overlays."""
    traces = plot.get('traces') or []
    if not traces:
        return ''
    measured = 'focus_x' in plot
    w, h = 720, 292 if measured else 260
    pad_l, pad_r, pad_t, pad_b = 58, 20, 38, 36
    if measured:
        pad_b += 32
    log_x = bool(plot.get('log_x', False))

    def tx(v: float) -> float:
        return math.log10(v) if log_x else v

    all_x: list[float] = []
    all_y: list[float] = []
    for tr in traces:
        for p in tr.get('points') or []:
            all_x.append(tx(_num(p[0])))
            all_y.append(_num(p[1]))
    if not all_x:
        return ''

    if plot.get('x_range') and len(plot['x_range']) == 2:
        x_min, x_max = tx(_num(plot['x_range'][0])), tx(_num(plot['x_range'][1]))
    else:
        x_min, x_max = min(all_x), max(all_x)

    if plot.get('y_range') and len(plot['y_range']) == 2:
        y_min, y_max = _num(plot['y_range'][0]), _num(plot['y_range'][1])
    else:
        for lim in (plot.get('spec_lines') or []):
            if lim.get('y') is not None:
                all_y.append(_num(lim['y']))
        y_lo, y_hi = min(all_y), max(all_y)
        pad = max((y_hi - y_lo) * 0.14, 1.0)
        y_min, y_max = y_lo - pad, y_hi + pad

    def sx(xv: float) -> float:
        if measured:
            xv = max(x_min, min(x_max, xv))
        return pad_l + ((xv - x_min) / (x_max - x_min or 1.0)) * (w - pad_l - pad_r)

    def sy(yv: float) -> float:
        clamped = max(y_min, min(y_max, yv))
        return pad_t + (1.0 - (clamped - y_min) / (y_max - y_min or 1.0)) * (h - pad_t - pad_b)

    title = str(plot.get('title') or 'Signature Plot')
    subtitle = str(plot.get('subtitle') or '')
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.24)"/>',
        f'<text x="16" y="23" fill="#effaff" font-size="12.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    if subtitle:
        parts.append(
            f'<text x="{w - 16}" y="23" text-anchor="end" fill="#8aa3b2" '
            f'font-size="10.2" font-family="Consolas,monospace">{_esc(subtitle)}</text>'
        )

    # Optional shaded signal band (e.g., Delta-Sigma BW)
    bw = plot.get('shaded_x_band')
    if isinstance(bw, list) and len(bw) == 2:
        bx1, bx2 = sx(tx(_num(bw[0]))), sx(tx(_num(bw[1])))
        parts.append(
            f'<rect x="{min(bx1, bx2):.1f}" y="{pad_t}" width="{abs(bx2 - bx1):.1f}" '
            f'height="{h - pad_t - pad_b}" fill="rgba(56,189,248,0.10)"/>'
        )

    # Forbidden regions & Hard Spec dashed lines
    for spec in (plot.get('spec_lines') or []):
        yv = _num(spec['y'])
        yy = sy(yv)
        forbid = spec.get('forbid')  # 'above' | 'below' | None
        if forbid == 'above' and yy > pad_t:
            parts.append(f'<rect x="{pad_l}" y="{pad_t}" width="{w - pad_l - pad_r}" height="{yy - pad_t:.1f}" fill="rgba(248,113,113,0.11)"/>')
        elif forbid == 'below' and yy < h - pad_b:
            parts.append(f'<rect x="{pad_l}" y="{yy:.1f}" width="{w - pad_l - pad_r}" height="{h - pad_b - yy:.1f}" fill="rgba(248,113,113,0.11)"/>')
        parts.append(
            f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w - pad_r}" y2="{yy:.1f}" '
            f'stroke="#f87171" stroke-width="1.35" stroke-dasharray="5 3"/>'
        )
        if spec.get('label'):
            ly = yy - 4 if forbid != 'below' else yy + 11
            parts.append(
                f'<text x="{pad_l + 6}" y="{ly:.1f}" fill="#fca5a5" '
                f'font-size="9.5" font-family="Consolas,monospace" font-weight="600">{_esc(spec["label"])}</text>'
            )

    # Grid lines & axis ticks
    for i in range(5):
        yv = y_min + (i / 4.0) * (y_max - y_min)
        yy = sy(yv)
        parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w - pad_r}" y2="{yy:.1f}" stroke="rgba(118,176,204,0.12)"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{yy + 3.5:.1f}" text-anchor="end" fill="#8aa3b2" font-size="9.8" font-family="Consolas,monospace">{_esc(_fmt_eng(yv, False))}</text>')
    n_xticks = int(round(x_max - x_min)) if (log_x and 1 <= (x_max - x_min) <= 8) else 4
    for i in range(max(1, n_xticks) + 1):
        xv = x_min + (i / max(1, n_xticks)) * (x_max - x_min)
        xx = sx(xv)
        parts.append(f'<line x1="{xx:.1f}" y1="{pad_t}" x2="{xx:.1f}" y2="{h - pad_b}" stroke="rgba(118,176,204,0.10)"/>')
        parts.append(f'<text x="{xx:.1f}" y="{h - pad_b + 14}" text-anchor="middle" fill="#8aa3b2" font-size="9.5" font-family="Consolas,monospace">{_esc(_fmt_eng(xv, log_x))}</text>')

    # Draw traces: 1) background corners, 2) archive dotted, 3) typ teal, 4) worst-case bold red
    ordered = sorted(
        traces,
        key=lambda t: 3 if t.get('worst') else (2 if t.get('typ') else (1 if t.get('archive') else 0)),
    )
    for tr in ordered:
        pts = tr.get('points') or []
        if len(pts) == 1 and not measured:
            parts.append(f'<circle cx="{sx(tx(_num(pts[0][0]))):.1f}" cy="{sy(_num(pts[0][1])):.1f}" r="3" fill="#f87171"/>')
            continue
        if not pts:
            continue
        d = ' '.join(('L' if i else 'M') + f' {sx(tx(_num(p[0]))):.1f} {sy(_num(p[1])):.1f}' for i, p in enumerate(pts))
        if tr.get('worst'):
            stroke, sw, dash, op = '#f87171', '2.5', '', '1'
        elif tr.get('typ'):
            stroke, sw, dash, op = '#2dd4bf', '1.9', '', '0.95'
        elif tr.get('archive'):
            stroke, sw, dash, op = '#cbd5e1', '1.6', ' stroke-dasharray="3 3"', '0.85'
        else:
            stroke, sw, dash, op = '#7dd3fc', '1.15', '', '0.32'
        if measured:
            dash = ' stroke-dasharray="4 4"'
        parts.append(f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{sw}" stroke-opacity="{op}"{dash} stroke-linejoin="round"/>')
        if measured:
            for point in pts:
                x, y = map(_num, point[:2])
                px, py = sx(tx(x)), sy(y)
                if not x_min <= tx(x) <= x_max:
                    tip_x = px + (7 if tx(x) > x_max else -7)
                    parts.append(f'<polygon aria-label="{_esc(caption("figure.outside"))}" points="{px:.1f},{py-6:.1f} {px:.1f},{py+6:.1f} {tip_x:.1f},{py:.1f}" fill="#ffbe70"/>')
                elif y_min <= y <= y_max:
                    parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3" fill="{stroke}"/>')
                else:
                    tip = py + (7 if y < y_min else -7)
                    parts.append(f'<polygon aria-label="{_esc(caption("figure.outside"))}" points="{px-6:.1f},{py:.1f} {px+6:.1f},{py:.1f} {px:.1f},{tip:.1f}" fill="#ffbe70"/>')
                if tr.get('worst') and x == plot['focus_x']:
                    anchor, dx = ('end', -9) if px > w/2 else ('start', 9)
                    label_y = py - 10 if py > pad_t + 25 else py + 18
                    label = _esc(plot['annotations'][0])
                    parts.append(f'<text x="{px+dx:.1f}" y="{label_y:.1f}" text-anchor="{anchor}" font-size="12" font-weight="700" fill="#ffbe70">{label}</text>')

    # Axis labels
    if plot.get('x_label'):
        parts.append(f'<text x="{(pad_l + w - pad_r) / 2:.1f}" y="{h - pad_b + 30}" text-anchor="middle" fill="#9cc0d0" font-size="10.2">{_esc(plot["x_label"])}</text>')
    if plot.get('y_label'):
        parts.append(
            f'<text x="15" y="{(pad_t + h - pad_b) / 2:.1f}" text-anchor="middle" fill="#9cc0d0" '
            f'font-size="10.2" transform="rotate(-90 15 {(pad_t + h - pad_b) / 2:.1f})">{_esc(plot["y_label"])}</text>'
        )

    if measured:
        legend = '　'.join(plot['annotations'][1:] + [caption('figure.legend')])
        parts.append(f'<text x="{pad_l}" y="{h-12}" fill="#b9d7e5" font-size="11">{_esc(legend)}</text></svg>')
        return ''.join(parts)

    # Machine-stamped annotation box (strictly clamped within plot viewport)
    align_right = plot.get('stamp_align', 'right') != 'left'
    stamp_x = (w - pad_r - 6) if align_right else (pad_l + 8)
    stamp_y = (h - pad_b - len(list(plot.get('annotations') or [])) * 14.5 - 18) if plot.get('stamp_valign') == 'bottom' else (pad_t + 6)
    _stamp_box(
        parts,
        stamp_x,
        max(pad_t + 4, stamp_y),
        list(plot.get('annotations') or []),
        align_right=align_right,
        min_x=pad_l + 4,
        max_x=w - pad_r - 4,
    )
    parts.append('</svg>')
    return ''.join(parts)


def render_bode_sweep_svg(plot: dict) -> str:
    """Render deterministic dual-pane Open-Loop Bode Plot (Log Freq: Gain dB + Phase deg)."""
    traces = plot.get('traces') or []
    if not traces:
        return ''
    w, h = 720, 340
    pad_l, pad_r, top_t, gap, bot_b = 58, 20, 38, 22, 34
    pane_h = (h - top_t - gap - bot_b) / 2.0
    g_top, g_bot = top_t, top_t + pane_h
    p_top, p_bot = g_bot + gap, g_bot + gap + pane_h

    freqs = [math.log10(max(_num(p[0]), 1e-18)) for tr in traces for p in (tr.get('points') or [])]
    if not freqs:
        return ''
    if plot.get('x_range') and len(plot['x_range']) == 2:
        x_min, x_max = math.log10(max(_num(plot['x_range'][0]), 1e-18)), math.log10(max(_num(plot['x_range'][1]), 1e-18))
    else:
        x_min, x_max = min(freqs), max(freqs)

    g_min, g_max = (_num(plot['y_range'][0]), _num(plot['y_range'][1])) if plot.get('y_range') else (-40.0, 100.0)
    p_min, p_max = (_num(plot['y2_range'][0]), _num(plot['y2_range'][1])) if plot.get('y2_range') else (-30.0, 180.0)
    pm_limit = _num(plot['pm_limit_deg']) if plot.get('pm_limit_deg') is not None else 50.0

    def sx(lf: float) -> float:
        return pad_l + ((lf - x_min) / max(x_max - x_min, 1e-9)) * (w - pad_l - pad_r)

    def sy_g(db: float) -> float:
        cl = max(g_min, min(g_max, db))
        return g_top + (1.0 - (cl - g_min) / max(g_max - g_min, 1e-9)) * pane_h

    def sy_p(deg: float) -> float:
        cl = max(p_min, min(p_max, deg))
        return p_top + (1.0 - (cl - p_min) / max(p_max - p_min, 1e-9)) * pane_h

    title = str(plot.get('title') or 'Open-Loop Bode Plot (Gain / Phase)')
    subtitle = str(plot.get('subtitle') or '')
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.24)"/>',
        f'<text x="16" y="23" fill="#effaff" font-size="12.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
        f'<text x="{w - 16}" y="23" text-anchor="end" fill="#8aa3b2" font-size="10.2" font-family="Consolas,monospace">{_esc(subtitle)}</text>',
        f'<rect x="{pad_l}" y="{g_top:.1f}" width="{w - pad_l - pad_r}" height="{pane_h:.1f}" fill="rgba(10,20,30,0.55)" stroke="rgba(118,176,204,0.18)"/>',
        f'<rect x="{pad_l}" y="{p_top:.1f}" width="{w - pad_l - pad_r}" height="{pane_h:.1f}" fill="rgba(10,20,30,0.55)" stroke="rgba(118,176,204,0.18)"/>',
    ]

    # Forbidden phase margin region (below pm_limit)
    yy_pm = sy_p(pm_limit)
    if yy_pm < p_bot:
        parts.append(f'<rect x="{pad_l}" y="{yy_pm:.1f}" width="{w - pad_l - pad_r}" height="{p_bot - yy_pm:.1f}" fill="rgba(248,113,113,0.13)"/>')
    parts.append(f'<line x1="{pad_l}" y1="{yy_pm:.1f}" x2="{w - pad_r}" y2="{yy_pm:.1f}" stroke="#f87171" stroke-width="1.35" stroke-dasharray="5 3"/>')
    parts.append(f'<text x="{pad_l + 6}" y="{yy_pm - 4:.1f}" fill="#fca5a5" font-size="9.5" font-family="Consolas,monospace" font-weight="600">Hard Spec PM >= {pm_limit:g}°</text>')

    # 0 dB unity-gain reference line
    yy_0 = sy_g(0.0)
    parts.append(f'<line x1="{pad_l}" y1="{yy_0:.1f}" x2="{w - pad_r}" y2="{yy_0:.1f}" stroke="#f59e0b" stroke-width="1.2" stroke-dasharray="4 3"/>')
    parts.append(f'<text x="{pad_l + 6}" y="{yy_0 - 3:.1f}" fill="#fcd34d" font-size="9.3" font-family="Consolas,monospace">0 dB (UGF)</text>')

    # Grid & ticks
    for i in range(4):
        gv = g_min + (i / 3.0) * (g_max - g_min)
        yg = sy_g(gv)
        parts.append(f'<line x1="{pad_l}" y1="{yg:.1f}" x2="{w - pad_r}" y2="{yg:.1f}" stroke="rgba(118,176,204,0.10)"/>')
        parts.append(f'<text x="{pad_l - 7}" y="{yg + 3.5:.1f}" text-anchor="end" fill="#8aa3b2" font-size="9.3" font-family="Consolas,monospace">{gv:.0f}</text>')
        pv = p_min + (i / 3.0) * (p_max - p_min)
        yp = sy_p(pv)
        parts.append(f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{w - pad_r}" y2="{yp:.1f}" stroke="rgba(118,176,204,0.10)"/>')
        parts.append(f'<text x="{pad_l - 7}" y="{yp + 3.5:.1f}" text-anchor="end" fill="#8aa3b2" font-size="9.3" font-family="Consolas,monospace">{pv:.0f}°</text>')

    decades = max(1, int(round(x_max - x_min)))
    for i in range(decades + 1):
        lf = x_min + (i / decades) * (x_max - x_min)
        xx = sx(lf)
        parts.append(f'<line x1="{xx:.1f}" y1="{g_top:.1f}" x2="{xx:.1f}" y2="{g_bot:.1f}" stroke="rgba(118,176,204,0.09)"/>')
        parts.append(f'<line x1="{xx:.1f}" y1="{p_top:.1f}" x2="{xx:.1f}" y2="{p_bot:.1f}" stroke="rgba(118,176,204,0.09)"/>')
        parts.append(f'<text x="{xx:.1f}" y="{p_bot + 14:.1f}" text-anchor="middle" fill="#8aa3b2" font-size="9.3" font-family="Consolas,monospace">{_esc(_fmt_eng(lf, True))}Hz</text>')

    ordered = sorted(traces, key=lambda t: 3 if t.get('worst') else (2 if t.get('typ') else (1 if t.get('archive') else 0)))
    for tr in ordered:
        pts = tr.get('points') or []
        if len(pts) < 2:
            continue
        dg = ' '.join(('L' if i else 'M') + f' {sx(math.log10(max(_num(p[0]), 1e-18))):.1f} {sy_g(_num(p[1])):.1f}' for i, p in enumerate(pts))
        dp = ' '.join(('L' if i else 'M') + f' {sx(math.log10(max(_num(p[0]), 1e-18))):.1f} {sy_p(_num(p[2])):.1f}' for i, p in enumerate(pts))
        if tr.get('worst'):
            stroke, sw, dash, op = '#f87171', '2.4', '', '1'
        elif tr.get('typ'):
            stroke, sw, dash, op = '#2dd4bf', '1.8', '', '0.95'
        elif tr.get('archive'):
            stroke, sw, dash, op = '#cbd5e1', '1.5', ' stroke-dasharray="3 3"', '0.85'
        else:
            stroke, sw, dash, op = '#7dd3fc', '1.1', '', '0.32'
        parts.append(f'<path d="{dg}" fill="none" stroke="{stroke}" stroke-width="{sw}" stroke-opacity="{op}"{dash} stroke-linejoin="round"/>')
        parts.append(f'<path d="{dp}" fill="none" stroke="{stroke}" stroke-width="{sw}" stroke-opacity="{op}"{dash} stroke-linejoin="round"/>')

    parts.append(f'<text x="15" y="{(g_top + g_bot) / 2:.1f}" text-anchor="middle" fill="#9cc0d0" font-size="10" transform="rotate(-90 15 {(g_top + g_bot) / 2:.1f})">Gain (dB)</text>')
    parts.append(f'<text x="15" y="{(p_top + p_bot) / 2:.1f}" text-anchor="middle" fill="#9cc0d0" font-size="10" transform="rotate(-90 15 {(p_top + p_bot) / 2:.1f})">Phase Margin (°)</text>')
    parts.append(f'<text x="{(pad_l + w - pad_r) / 2:.1f}" y="{h - 6}" text-anchor="middle" fill="#9cc0d0" font-size="10">Frequency (Hz, log scale)</text>')

    _stamp_box(parts, w - pad_r - 6, g_top + 6, list(plot.get('annotations') or []),
               align_right=True, min_x=pad_l + 4, max_x=w - pad_r - 4)
    parts.append('</svg>')
    return ''.join(parts)


def render_histogram_svg(plot: dict) -> str:
    """Render deterministic Monte Carlo / Distribution Histogram with Hard Spec limits."""
    bins = plot.get('bins') or []
    if not bins:
        return ''
    w, h = 720, 230
    pad_l, pad_r, pad_t, pad_b = 54, 20, 38, 34
    xs = [_num(b[0]) for b in bins]
    ys = [_num(b[1]) for b in bins]
    x_min, x_max = (_num(plot['x_range'][0]), _num(plot['x_range'][1])) if plot.get('x_range') else (min(xs), max(xs))
    y_max = max(max(ys, default=1.0) * 1.18, 1.0)

    def sx(v: float) -> float:
        return pad_l + ((v - x_min) / max(x_max - x_min, 1e-9)) * (w - pad_l - pad_r)

    def sy(v: float) -> float:
        return pad_t + (1.0 - v / y_max) * (h - pad_t - pad_b)

    title = str(plot.get('title') or 'Monte Carlo Distribution')
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.24)"/>',
        f'<text x="16" y="23" fill="#effaff" font-size="12.5" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    bar_w = max(4.0, (w - pad_l - pad_r) / max(len(bins), 1) * 0.82)
    for xv, cnt in zip(xs, ys, strict=False):
        bx = sx(xv) - bar_w / 2.0
        by = sy(cnt)
        bh = (h - pad_b) - by
        parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{max(bh, 1.0):.1f}" rx="2" fill="rgba(45,212,191,0.55)" stroke="#2dd4bf" stroke-width="0.8"/>')

    for lim in (plot.get('spec_x_lines') or []):
        lx = sx(_num(lim['x']))
        parts.append(f'<line x1="{lx:.1f}" y1="{pad_t}" x2="{lx:.1f}" y2="{h - pad_b}" stroke="#f87171" stroke-width="1.5" stroke-dasharray="5 3"/>')
        if lim.get('label'):
            parts.append(f'<text x="{lx + 4:.1f}" y="{pad_t + 12}" fill="#fca5a5" font-size="9.5" font-family="Consolas,monospace">{_esc(lim["label"])}</text>')

    parts.append(f'<text x="{(pad_l + w - pad_r) / 2:.1f}" y="{h - 6}" text-anchor="middle" fill="#9cc0d0" font-size="10">{_esc(plot.get("x_label", ""))}</text>')
    _stamp_box(parts, w - pad_r - 6, pad_t + 6, list(plot.get('annotations') or []),
               align_right=True, min_x=pad_l + 4, max_x=w - pad_r - 4)
    parts.append('</svg>')
    return ''.join(parts)


def render_signature_plot_svg(plot: dict) -> str:
    """Dispatch deterministic rendering for any Mixed-Signal Signature Plot."""
    kind = plot.get('kind', 'xy')
    if kind == 'bode':
        return render_bode_sweep_svg(plot)
    if kind == 'histogram':
        return render_histogram_svg(plot)
    return render_multi_trace_svg(plot)


def render_uncertainty_regret_svg(
    loop_posterior: dict[str, Any],
    *,
    title: str = 'Bayesian Uncertainty Contraction (μ ± 1.64σ) & Expected Regret Trajectory',
) -> str:
    """Render deterministic two-panel SVG showing Bayesian uncertainty band contraction and regret reduction."""
    traj = list((loop_posterior or {}).get('uncertainty_trajectory') or [])
    if not traj:
        return ''
    w, h = 720, 232
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(title)}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#071019" stroke="rgba(118,176,204,0.24)"/>',
        f'<text x="16" y="22" fill="#effaff" font-size="12" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(title)}</text>',
    ]
    dec = (loop_posterior.get('decision') or {}).get('recommended_transition') or 'EVALUATED'
    parts.append(
        f'<text x="{w - 16}" y="22" text-anchor="end" fill="#5eead4" font-size="10.5" '
        f'font-family="Consolas,monospace" font-weight="700">Optimal Policy: {_esc(dec)}</text>'
    )

    # Panel 1 (Left): Posterior Margin Mean & 95% Uncertainty Band (% of Hard Spec)
    l_x0, l_x1, p_top, p_bot = 52.0, 346.0, 44.0, 194.0
    means_pct = [float(t['posterior_mean_ppm']) / 10_000.0 for t in traj]
    stds_pct = [float(t['uncertainty_std_ppm']) / 10_000.0 for t in traj]
    lows_pct = [m - 1.645 * s for m, s in zip(means_pct, stds_pct, strict=False)]
    highs_pct = [m + 1.645 * s for m, s in zip(means_pct, stds_pct, strict=False)]
    y1_min = min(-25.0, min(lows_pct) - 8.0)
    y1_max = max(40.0, max(highs_pct) + 8.0)
    n_pts = len(traj)

    def lx(idx: int) -> float:
        if n_pts <= 1:
            return (l_x0 + l_x1) / 2.0
        return l_x0 + 18.0 + (idx / float(n_pts - 1)) * (l_x1 - l_x0 - 36.0)

    def ly(v: float) -> float:
        clamped = max(y1_min, min(y1_max, v))
        return p_top + (1.0 - (clamped - y1_min) / max(y1_max - y1_min, 1e-6)) * (p_bot - p_top)

    parts.append(f'<rect x="{l_x0:.1f}" y="{p_top:.1f}" width="{l_x1 - l_x0:.1f}" height="{p_bot - p_top:.1f}" rx="4" fill="rgba(12,24,36,0.65)" stroke="rgba(118,176,204,0.16)"/>')
    parts.append(f'<text x="{l_x0 + 6:.1f}" y="{p_top - 6:.1f}" fill="#9cc0d0" font-size="10" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(caption("figure.posterior"))}</text>')
    zero_y = ly(0.0)
    if zero_y < p_bot:
        parts.append(f'<rect x="{l_x0:.1f}" y="{zero_y:.1f}" width="{l_x1 - l_x0:.1f}" height="{p_bot - zero_y:.1f}" fill="rgba(248,113,113,0.10)"/>')
    parts.append(f'<line x1="{l_x0:.1f}" y1="{zero_y:.1f}" x2="{l_x1:.1f}" y2="{zero_y:.1f}" stroke="#f87171" stroke-width="1.3" stroke-dasharray="4 3"/>')
    parts.append(f'<text x="{l_x0 - 5:.1f}" y="{zero_y + 3:.1f}" text-anchor="end" fill="#fca5a5" font-size="9" font-family="Consolas,monospace">0%</text>')

    if n_pts >= 2:
        upper_pts = [f'{lx(i):.1f},{ly(highs_pct[i]):.1f}' for i in range(n_pts)]
        lower_pts = [f'{lx(i):.1f},{ly(lows_pct[i]):.1f}' for i in reversed(range(n_pts))]
        parts.append(f'<polygon points="{" ".join(upper_pts + lower_pts)}" fill="rgba(56,189,248,0.16)" stroke="rgba(56,189,248,0.38)" stroke-width="1"/>')
        lcb_d = ' '.join(('L' if i else 'M') + f' {lx(i):.1f} {ly(lows_pct[i]):.1f}' for i in range(n_pts))
        mean_d = ' '.join(('L' if i else 'M') + f' {lx(i):.1f} {ly(means_pct[i]):.1f}' for i in range(n_pts))
        parts.append(f'<path d="{lcb_d}" fill="none" stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="3 3"/>')
        parts.append(f'<path d="{mean_d}" fill="none" stroke="#2dd4bf" stroke-width="2.2"/>')

    for i, t in enumerate(traj):
        cx, cy = lx(i), ly(means_pct[i])
        col = '#2dd4bf' if t['result'] == 'Pass' else '#f87171'
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.8" fill="{col}" stroke="#071019" stroke-width="1.2"/>')
        lbl = str(t['trial_id'])[:14]
        parts.append(f'<text x="{cx:.1f}" y="{p_bot + 14:.1f}" text-anchor="middle" fill="#9cc0d0" font-size="8.8" font-family="Consolas,monospace">{_esc(lbl)}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{p_bot + 25:.1f}" text-anchor="middle" fill="#6f8897" font-size="8.2" font-family="Consolas,monospace">σ={stds_pct[i]:.0f}%</text>')

    # Panel 2 (Right): Expected Regret Trajectory (Dimensionless Index Points)
    r_x0, r_x1 = 406.0, 700.0
    regrets_pts = [float(t['expected_regret_cents']) / 100.0 for t in traj]
    y2_max = max(max(regrets_pts) * 1.18, 10.0)

    def rx_pos(idx: int) -> float:
        if n_pts <= 1:
            return (r_x0 + r_x1) / 2.0
        return r_x0 + 18.0 + (idx / float(n_pts - 1)) * (r_x1 - r_x0 - 36.0)

    def ry_pos(v: float) -> float:
        clamped = max(0.0, min(y2_max, v))
        return p_top + (1.0 - clamped / y2_max) * (p_bot - p_top)

    parts.append(f'<rect x="{r_x0:.1f}" y="{p_top:.1f}" width="{r_x1 - r_x0:.1f}" height="{p_bot - p_top:.1f}" rx="4" fill="rgba(12,24,36,0.65)" stroke="rgba(118,176,204,0.16)"/>')
    parts.append(f'<text x="{r_x0 + 6:.1f}" y="{p_top - 6:.1f}" fill="#9cc0d0" font-size="10" font-family="Segoe UI,sans-serif" font-weight="600">{_esc(caption("figure.regret"))}</text>')
    for frac in (0.0, 0.5, 1.0):
        yv = y2_max * frac
        yy = ry_pos(yv)
        parts.append(f'<line x1="{r_x0:.1f}" y1="{yy:.1f}" x2="{r_x1:.1f}" y2="{yy:.1f}" stroke="rgba(118,176,204,0.12)" stroke-width="1"/>')
        parts.append(f'<text x="{r_x0 - 5:.1f}" y="{yy + 3:.1f}" text-anchor="end" fill="#8aa3b2" font-size="8.8" font-family="Consolas,monospace">{yv:,.0f}</text>')

    if n_pts >= 2:
        reg_d = ' '.join(('L' if i else 'M') + f' {rx_pos(i):.1f} {ry_pos(regrets_pts[i]):.1f}' for i in range(n_pts))
        parts.append(f'<path d="{reg_d}" fill="none" stroke="#38bdf8" stroke-width="2.2"/>')

    for i, t in enumerate(traj):
        cx, cy = rx_pos(i), ry_pos(regrets_pts[i])
        col = '#38bdf8' if t['result'] == 'Pass' else '#f87171'
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.8" fill="{col}" stroke="#071019" stroke-width="1.2"/>')
        ty = max(p_top + 12.0, cy - 7.0)
        parts.append(f'<text x="{cx:.1f}" y="{ty:.1f}" text-anchor="middle" fill="#effaff" font-size="8.8" font-family="Consolas,monospace" font-weight="600">{regrets_pts[i]:,.0f} pts</text>')
        lbl = str(t['trial_id'])[:14]
        parts.append(f'<text x="{cx:.1f}" y="{p_bot + 14:.1f}" text-anchor="middle" fill="#9cc0d0" font-size="8.8" font-family="Consolas,monospace">{_esc(lbl)}</text>')

    parts.append('</svg>')
    return ''.join(parts)
