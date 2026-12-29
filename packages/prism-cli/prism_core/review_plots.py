"""Frozen review exhibits. Decisions use the same measured samples as the figures."""
import re

from .canonical import canonical, digest
from .pre_hg1_interview import format_scaled_decimal

# The largest supported fractional part is 48 characters plus exponent 100.
_SCALE = 10**148


def number(value):
    """Use the same exact fixed-point representation for frozen and measured values."""
    if type(value) not in (str, int) or len(str(value)) > 48:
        raise ValueError('use an integer or a decimal string')
    match = re.fullmatch(r'([+-]?)([0-9]+)(?:[.]([0-9]+))?(?:[eE]([+-]?[0-9]+))?', str(value))
    if not match or abs(int(match[4] or 0)) > 100:
        raise ValueError('invalid plot number')
    frac = match[3] or ''
    return int(match[1] + match[2] + frac) * 10**(148 + int(match[4] or 0) - len(frac))


def _text(value):
    return format_scaled_decimal(value, _SCALE)


def plot_fields(plan):
    """Absence is different from an inferred requirement based on Planner prose."""
    if 'signoff_plot_plan' not in plan:
        return {}
    doc = plan['signoff_plot_plan']
    if not isinstance(doc, dict) or doc.get('schema') != 'prism.plot-plan/v1' or not isinstance(doc.get('plots'), list):
        raise ValueError('expected prism.plot-plan/v1')
    gates = dict(plan['atomic_gates'])
    if top := plan.get('integration_gate'):
        gates[top['node']] = top
    ids = set()
    for item in doc['plots']:
        keys = ('id', 'block', 'title', 'plot_type', 'x_axis', 'y_axis', 'sweep_conditions', 'spec_overlay',
                'metric', 'unit', 'node', 'check')
        if not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k].strip() for k in keys):
            raise ValueError('incomplete signoff plot description')
        if item['id'] in ids or type(item.get('required')) is not bool:
            raise ValueError('duplicate plot ID or missing explicit required flag')
        ids.add(item['id'])
        if item['check'] not in gates.get(item['node'], {}).get('required_checks', []):
            raise ValueError('signoff plot must reference a real node/check')
        cond = item.get('conditions')
        if (not isinstance(cond, list) or not cond or any(not isinstance(x, str) or not x.strip() for x in cond)
                or len(cond) != len(set(cond))):
            raise ValueError('expected unique sweep condition IDs')
        if item.get('direction') not in ('min', 'max'):
            raise ValueError('spec direction must be min or max')
        limit = number(item.get('limit'))
        for axis in ('x', 'y'):
            bounds = item.get(axis + '_range')
            scale = item.get(axis + '_scale')
            if not isinstance(bounds, list) or len(bounds) != 2 or scale not in ('linear', 'log'):
                raise ValueError('specify both axis ranges and scales')
            lo, hi = map(number, bounds)
            if float(_text(lo)) >= float(_text(hi)) or (scale == 'log' and lo <= 0):
                raise ValueError('invalid plot axis bounds')
            if axis == 'y' and not lo <= limit <= hi:
                raise ValueError('spec boundary must be visible')
        if item['required'] or 'x_points' in item:
            grid = item.get('x_points')
            if not isinstance(grid, list) or not grid:
                raise ValueError('required plot needs a frozen x_points grid')
            points = [number(x) for x in grid]
            lo, hi = map(number, item['x_range'])
            if len(set(points)) != len(points) or min(points) < lo or max(points) > hi:
                raise ValueError('plot grid must be unique and within the frozen axis')
        if 'fft' in item['plot_type'].lower():
            fft = item.get('fft')
            if (not isinstance(fft, dict) or type(fft.get('n')) is not int or fft['n'] < 2
                    or not fft.get('window') or not fft.get('amplitude')):
                raise ValueError('FFT requires n, window and amplitude')
    return {'signoff_plot_plan': doc, 'signoff_plot_plan_sha256': digest(doc)}


def verify_freeze(plan, manifest):
    expected = plot_fields(plan)
    for key in ('signoff_plot_plan', 'signoff_plot_plan_sha256'):
        if (key in manifest) != (key in expected) or canonical(expected.get(key)) != canonical(manifest.get(key)):
            raise ValueError('HG1 signoff_plot_plan mismatch')
    return expected


def _evaluate(spec, record):
    if not isinstance(record, dict) or record.get('spec_sha256') != digest(spec):
        raise ValueError('凍結条件の照合不能')
    traces = record.get('traces')
    if not isinstance(traces, dict) or set(traces) != set(spec['conditions']):
        raise ValueError('条件集合の不足・不一致')
    low = spec['direction'] == 'min'
    limit = number(spec['limit'])
    xs, ys = (list(map(number, spec[ax + '_range'])) for ax in ('x', 'y'))
    worst = None
    outside = 0
    for condition in spec['conditions']:
        points = traces[condition]
        if not isinstance(points, list) or not points:
            raise ValueError('測定点なし')
        if 'x_points' in spec and [number(pt[0]) for pt in points if isinstance(pt, list) and pt] != list(map(number, spec['x_points'])):
            raise ValueError('掃引点の不一致')
        for point in points:
            if not isinstance(point, list) or len(point) != 2:
                raise ValueError('測定点の形式不正')
            x, y = map(number, point)
            if (spec['x_scale'] == 'log' and x <= 0) or (spec['y_scale'] == 'log' and y <= 0):
                raise ValueError('対数軸で表現できない測定値')
            outside += int(not (xs[0] <= x <= xs[1] and ys[0] <= y <= ys[1]))
            if worst is None or (y < worst if low else y > worst):
                worst, corner, at = y, condition, x
    margin = (worst - limit) if low else (limit - worst)
    return {'worst': _text(worst), 'condition': corner, 'x': _text(at), 'outside': outside,
            'margin': _text(margin), 'traces': traces, 'status': 'pass' if margin >= 0 else 'fail'}


def assess_plots(plan, documents):
    results = []
    for spec in plan.get('plots', []):
        doc = documents.get(spec['node'], {})
        plots = doc.get('plots')
        try:
            values = _evaluate(spec, plots.get(spec['id']) if isinstance(plots, dict) else None)
        except ValueError as exc:
            values = {'status': 'missing', 'reason': str(exc)}
        results.append({'spec': spec, **values})
    return results


def pending_plots(rows):
    return [{'id': 'PLOT-' + row['spec']['id'], 'category': 'Signoff Plot',
             'summary': row['spec']['id'] + ' ・ ' + row.get('reason', '測定値と合格判定の不一致'),
             'resolution': '凍結済みの検証条件で測定し直し、検査と図の照合を完了してください。'}
            for row in rows if row['spec']['required'] and row['status'] == 'missing']


def verify_evidence(layer0):
    evidence = layer0['review_evidence']
    if 'design_contract' in evidence and digest(evidence['design_contract']) != evidence.get('design_contract_sha256'):
        raise ValueError('review design contract digest mismatch')
    plan = evidence.get('signoff_plot_plan', {})
    if plan and digest(plan) != evidence.get('signoff_plot_plan_sha256'):
        raise ValueError('plot plan digest mismatch')
    if evidence['documents'] and not layer0.get('artifact_manifest_sha256'):
        raise ValueError('review evidence needs a verified archive')
    for node, doc in evidence['documents'].items():
        if (node != doc.get('node') or doc.get('candidate_commit') != layer0['worktree_ref']
                or doc.get('frozen_commit') != evidence['frozen_commit']):
            raise ValueError('review measurement target mismatch')
    if canonical(assess_plots(plan, evidence['documents'])) != canonical(evidence['plots']):
        raise ValueError('review plot and measurement mismatch')
