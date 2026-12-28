"""Build figures only from archived measurements, without executing chip logic."""
import math
from xml.etree import ElementTree as ET

from .signoff_plots import render_multi_trace_svg
from .xschem_svg import render_xschem_svg


def safe_svg(svg):
    """Allow the passive subset emitted by the PRISM renderers, including local markers."""
    import re
    if not isinstance(svg, str) or '<!' in svg or '<?' in svg:
        return ''
    try:
        root = ET.fromstring(svg)
    except (ValueError, ET.ParseError):
        return ''
    prefix = '{http://www.w3.org/2000/svg}'
    tags = {'svg', 'g', 'defs', 'marker', 'path', 'rect', 'circle', 'line', 'text', 'tspan', 'title', 'desc',
            'polyline', 'polygon', 'ellipse', 'clipPath', 'linearGradient', 'pattern', 'stop'}
    attrs = set(('xmlns viewBox width height role aria-label id class x y x1 y1 x2 y2 cx cy r rx ry d points '
                 'refX refY markerWidth markerHeight markerUnits orient marker-end marker-start transform '
                 'fill fill-opacity stroke stroke-opacity stroke-width stroke-linejoin stroke-linecap stroke-dasharray '
                 'font-size font-family font-weight font-style text-anchor dominant-baseline opacity dx dy '
                 'patternUnits offset stop-color stop-opacity clip-path vector-effect preserveAspectRatio').split())
    if root.tag != prefix + 'svg':
        return ''
    for element in root.iter():
        if element.tag not in {prefix + name for name in tags}:
            return ''
        for key, value in element.attrib.items():
            if key not in attrs or '\\' in value or '/*' in value:
                return ''
            if 'url' in value.lower() and not re.fullmatch(r'url\(#[A-Za-z0-9_-]+\)', value):
                return ''
    # Serialize parsed markup, so comments, namespaces, and encoded text cannot become HTML.
    ET.indent(root, space='')
    return ET.tostring(root, encoding='unicode').replace('<ns0:', '<').replace('</ns0:', '</').replace(' xmlns:ns0=', ' xmlns=')


def plot_svg(row, *, expanded=False):
    spec = row['spec']
    def y(value):
        return math.log10(float(value)) if spec['y_scale'] == 'log' else float(value)
    traces = [{'points': [[float(x), y(v)] for x, v in row['traces'][name]], 'worst': name == row['condition']}
              for name in spec['conditions']]
    limits = list(map(y, spec['y_range']))
    x_limits = list(map(float, spec['x_range']))
    if expanded:
        xs = [point[0] for trace in traces for point in trace['points']]
        x_limits = [min(*xs, *x_limits), max(*xs, *x_limits)]
        values = [point[1] for trace in traces for point in trace['points']]
        lo, hi = min(*limits, *values), max(*limits, *values)
        pad = (hi - lo) * 0.06
        limits = [lo - pad, hi + pad]
    return render_multi_trace_svg({
        'focus_x': float(row['x']), 'subtitle': '拡張軸' if expanded else '凍結軸',
        'title': spec['title'], 'x_label': spec['x_axis'],
        'y_label': ('log10 ' if spec['y_scale'] == 'log' else '') + spec['y_axis'],
        'x_range': x_limits, 'log_x': spec['x_scale'] == 'log',
        'y_range': limits, 'traces': traces,
        'spec_lines': [{'y': y(spec['limit']), 'label': str(spec['limit']) + ' ' + spec['unit'],
                        'forbid': 'below' if spec['direction'] == 'min' else 'above'}],
        'annotations': [f"WORST {row['worst']} {spec['unit']} @ {row['condition']}",
                        f"x = {row['x']}  /  {row['status'].upper()}",
                        f"OUTSIDE AXES: {row['outside']}" if not expanded else f"凍結軸外 {row['outside']}点" if row['outside'] else ''],
    })


def figures(manifest, ssot, images, render_schematic_svg):
    from .hg1_review_sheet import _cell_safe as safe
    ev = manifest['layer0_ci'].get('review_evidence', {})
    plots, inspection, notes, soa, rationale = [], [], [], [], []
    for index, row in enumerate(ev.get('plots', [])):
        if row['status'] == 'missing':
            continue
        spec = row['spec']
        name = f'hg2_plot_{index + 1:03}.svg'
        images[name] = plot_svg(row)
        if row['outside']:
            images[name[:-4] + '_expanded.svg'] = plot_svg(row, expanded=True)
        plots.append({'filename': name, 'title': safe(spec['id'] + ' ・ ' + spec['title']).replace(']', '］'),
                      'block': safe(spec['block']),
                      'sweep': safe(f"{spec['sweep_conditions']}　{len(row['traces'])} 条件　{spec['node']}.{spec['check']}"),
                      'worst_summary': safe(f"{row['condition']}　{row['worst']} {spec['unit']}　規格 {spec['direction']} {spec['limit']}　余裕 {row['margin']} {spec['unit']}"),
                      'checkpoint': safe(f"{spec['spec_overlay']}　軸範囲外 {row['outside']} 点　{spec['node']}/prism_review.json　{row['status'].upper()}")})
    for i, (node, doc) in enumerate(sorted(ev.get('documents', {}).items())):
        for key, label in [('schematic', '回路図'), ('layout', 'レイアウト概略')]:
            if key not in doc:
                continue
            name = f'hg2_{key}_{i + 1}.svg'
            try:
                drawing = doc[key]
                raw = (render_xschem_svg(drawing) if key == 'schematic'
                       else render_schematic_svg(drawing))
                if safe_svg(raw):
                    images[name] = raw
                    inspection.append((node + ' ・ ' + label, name))
                else:
                    notes.append(f'{node} ・ {label}の安全な描画を確認できません')
            except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, IndexError):
                notes.append(f'{node} ・ {label}の形式を確認できません')
        for k, label in [('change', '変更理由'), ('constraints', '実装制約'), ('comparison', '前候補との比較')]:
            if isinstance(doc.get(k), str):
                notes.append(f"{node} ・ Builder 所見（未検証） ・ {label}　{doc[k]}")
        if isinstance(doc.get('rationale'), str):
            rationale.append(safe(node + ' ・ ' + doc['rationale']))
        for value in doc.get('soa', []) if isinstance(doc.get('soa'), list) else []:
            if isinstance(value, dict) and all(value.get(k) is not None for k in ('metric', 'value', 'unit', 'condition')):
                soa.append(safe(f"{node} ・ {value['metric']} {value['value']} {value['unit']} @ {value['condition']}"))
    ssot.update(inspection_figures=inspection, inspection_notes=notes)
    return dict(signature_plots=plots, soa_summary=' ／ '.join(soa), architect_rationale=' ／ '.join(rationale))
