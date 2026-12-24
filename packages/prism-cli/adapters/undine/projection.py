"""Vendor-neutral evidence helpers and an offline waveform view."""
from bisect import bisect_right
from html import escape
import json
import math
import re


def sampler(times, traces):
    """Validate the complete dataset once before interpolating any of its channels."""
    times = tuple(times)
    channels = {key: tuple(values) for key, values in traces.items()}
    summarize(times, channels)

    def at(name, ns):
        values = channels[name]
        t = ns / 1_000_000_000
        if not times[0] <= t <= times[-1]:
            raise ValueError('sample outside simulation window')
        if t == times[-1]:
            return values[-1]
        i = bisect_right(times, t)
        a, b = values[i-1:i+1]
        return a + (b-a) * (t-times[i-1]) / (times[i]-times[i-1])

    return at


def measurements(log, names):
    result = {}
    for name in names:
        matches = re.findall(rf"(?im)^\s*{re.escape(name)}\s*=\s*(\S+)", log)
        if len(matches) != 1:
            raise ValueError(f"expected one ngspice .meas result for {name}")
        number = float(matches[0])
        if not math.isfinite(number):
            raise ValueError(f"non-finite .meas result: {name}")
        result[name] = number
    return result


def summarize(time, traces):
    if (len(time) < 2 or not all(map(math.isfinite, time))
            or any(b <= a for a, b in zip(time, time[1:]))):
        raise ValueError("expected finite, strictly increasing transient time samples")
    if not traces:
        raise ValueError('expected at least one waveform probe')
    summary = {}
    for name, series in traces.items():
        if len(series) != len(time) or not all(map(math.isfinite, series)):
            raise ValueError(f"invalid waveform samples: {name}")
        summary[name] = {"min": min(series), "max": max(series), "initial": series[0], "final": series[-1]}
    return summary


def render_waveform(job, raw_sha, time, traces, *, dc=False):
    summarize(time, traces)
    axis, unit = ('Temperature sweep', '°C') if dc else ('Transient', 's')
    values = [value for series in traces.values() for value in series]
    low, high = min(values), max(values)
    if low == high:
        low, high = low - 1, high + 1
    x = [60 + 730 * (t - time[0]) / (time[-1] - time[0]) for t in time]
    colors = ("#0073aa", "#be420e", "#167341", "#8544a9")
    lines, legend = [], []
    for i, (name, series) in enumerate(traces.items()):
        points = " ".join(f"{px:.3f},{240 - 210 * (value - low) / (high - low):.3f}" for px, value in zip(x, series))
        color = colors[i] if i < len(colors) else f'hsl({i*137%360},75%,33%)'
        lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{points}"/>')
        legend.append(f'<span style="color:{color}">{escape(name)}</span>')
    data = json.dumps({"time": time, "x": x, "probes": traces}, allow_nan=False).replace("<", "\\u003c")
    return f'''<!doctype html>
<html lang="en"><meta charset="utf-8"><title>PRISM waveform: {escape(job)}</title>
<style>body{{font:16px system-ui;max-width:900px;margin:2rem auto;padding:0 1rem}}svg,input{{width:100%}}code{{overflow-wrap:anywhere}}</style>
<h1>PRISM waveform</h1><p>Job: <code>{escape(job)}</code><br>Raw SHA-256: <code>{escape(raw_sha)}</code></p>
<p>{' &middot; '.join(legend)}</p>
<svg viewBox="0 0 820 280" role="img" aria-label="{axis} voltages ({unit})">
<path d="M 60 30 V 240 H 790" stroke="#333" fill="none"/>
<text x="4" y="34">{high:.3g} V</text><text x="4" y="240">{low:.3g} V</text>
<text x="60" y="265">{time[0]:.3g} {unit}</text><text x="790" y="265" text-anchor="end">{time[-1]:.3g} {unit}</text>
{''.join(lines)}<line id="cursor" y1="30" y2="240" stroke="#333" stroke-dasharray="4 4"/>
</svg>
<label for="sample">Sample inspector</label><input id="sample" type="range" min="0" max="{len(time) - 1}" value="0">
<output id="readout" for="sample"></output>
<script type="application/json" id="wave">{data}</script>
<script>
const d = JSON.parse(document.getElementById('wave').textContent);
const slider = document.getElementById('sample'), cursor = document.getElementById('cursor');
function update() {{
  const i = Number(slider.value);
  cursor.setAttribute('x1', d.x[i]); cursor.setAttribute('x2', d.x[i]);
  document.getElementById('readout').textContent = [d.time[i].toExponential(5) + ' {unit}',
    ...Object.entries(d.probes).map(([name, values]) => name + ': ' + values[i].toPrecision(6) + ' V')].join(' | ');
}}
slider.addEventListener('input', update); update();
</script></html>
'''
