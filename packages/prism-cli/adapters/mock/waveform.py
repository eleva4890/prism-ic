"""Offline mock trace viewer. No chip-provided markup, scripts or external resources."""
from html import escape

from prism_core.canonical import digest


def skeleton(trace, floorplan, head):
    """Offline projection of the exact L1 samples and placement used in HG1."""
    lines = ['<!doctype html><html lang="ja"><meta charset="utf-8"><title>PRISM | WalkingSkeleton</title>',
             '<style>body{max-width:850px;margin:28px auto;font:16px/1.6 system-ui;color:#193652}',
             'svg{width:100%;max-height:320px}code{overflow-wrap:anywhere}</style>',
             '<h1>WalkingSkeleton · Mock L1 / tt</h1><p>合成波形・配置案。実測や物理検証ではありません。</p>',
             '<p>縦：電圧 [mV] ／ 横：サンプル番号。各点にカーソルを合わせると値を確認できます。</p>',
             '<svg viewBox="0 0 800 310" role="img" aria-label="合成ステップ応答">']
    for mv in range(0, 1001, 200):
        y = 265 - mv // 4
        lines.append(f'<path d="M70 {y}H770" stroke="#dae1e9"/><text x="10" y="{y+5}">{mv}</text>')
    for i, bit in enumerate(trace['enable']):
        lines.append(f'<text x="{60+i*140}" y="295">{i} · EN={bit}</text>')
    for key, color in [('frontend_mv', '#1759b0'), ('output_mv', '#a94608')]:
        points = []
        for i, value in enumerate(trace[key]):
            x, y = 70 + i*140, 265 - value/4
            points.append(f'{x},{y}')
            lines.append(f'<circle fill="{color}" cx="{x}" cy="{y}" r="5"><title>{key} #{i}: {value} mV</title></circle>')
        lines.append(f'<polyline stroke="{color}" fill="none" stroke-width="2" points="{" ".join(points)}"/>')
    w, h = floorplan['die_um']
    lines.extend(['</svg><p>青：frontend　橙：出力　EN：enable</p>', f'<h2>外形 {w} × {h} µm</h2>',
                  f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="領域配分">'])
    for key, (x, y, dx, dy) in sorted(floorplan['regions_um'].items()):
        color = '#1759b0' if key == 'W_frontend' else '#a94608'
        lines.append(f'<rect x="{x}" y="{h-y-dy}" width="{dx}" height="{dy}" fill="{color}">'
                     f'<title>{escape(key)}: [{x},{y}] {dx} × {dy} µm</title></rect>')
    lines.append(f'</svg><p><code>HEAD: {escape(head)}<br>trace SHA-256: {digest(trace)}</code></p></html>')
    return '\n'.join(lines)


def render(build, record, traces):
    node = build['node']
    limits = build['contracts']['C_if.spec']
    allocation = build['contracts'][f'C_budget.{node}']
    header = f'''<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PRISM | Mock 波形</title>
<style>body{{max-width:900px;margin:32px auto;padding:0 16px;font:16px/1.6 system-ui;color:#172f44}}
svg,table{{width:100%}}th,td{{padding:6px 10px;text-align:right;border-bottom:1px solid #ddd}}
summary{{cursor:pointer}}code{{overflow-wrap:anywhere}}small{{color:#496078}}</style>
<small>PRISM / MOCK ・ {escape(build['run'])} ・ 合成データ（実測・正式承認ではありません）</small>
<h1>{escape(node)} ・ ステップ応答</h1>
<p>面積 {record['area_um2']} / {allocation['area_um2']} µm²　DRC 模擬違反 {record['drc_errors']} 件</p>
<svg viewBox="0 0 800 300" role="img" aria-label="コーナー別の合成ステップ応答、単位ミリボルト">'''
    lines, rows = [header], []
    for mv in range(0, 1001, 200):
        y = 265 - mv // 4
        lines.append(f'<path d="M70 {y}H770" stroke="#dae1e9"/><text x="10" y="{y+5}">{mv}</text>')
    for i in range(6):
        lines.append(f'<text x="{65+i*140}" y="290">{i}</text>')
    for corner, sample in traces.items():
        color = {'tt': '#1759b0', 'ff': '#a94608', 'ss': '#007860'}[corner]
        values = sample['samples_mv']
        points = [(70 + i * 140, 265 - mv / 4) for i, mv in enumerate(values)]
        coords = ' '.join(f'{x},{y}' for x, y in points)
        lines.append(f'<polyline stroke="{color}" stroke-width="2" fill="none" points="{coords}"/>')
        for i, (x, y) in enumerate(points):
            lines.append(f'<circle fill="{color}" cx="{x}" cy="{y}" r="4"><title>{corner} #{i}: '
                         f'{values[i]} mV</title></circle>')
        m = record['corners'][corner]
        rows.append(f'<tr><th style="color:{color}">{corner}</th><td>{m["final_mv"]}</td><td>{m["pex_permille"]}</td>'
                    f'<td>{m["i_tx_ua"]}</td><td>{m["power_uw"]}</td><td>{m["noise_uv"]}</td></tr>')
    lines.append('</svg><small>縦：出力 [mV] ／ 横：サンプル番号。各点にカーソルを合わせると値を確認できます。</small>')
    lines.append('<table><tr><th>条件</th><th>最終値 [mV]</th><th>PEX [‰]</th><th>電流 [µA]</th><th>電力 [µW]</th><th>雑音 [µV]</th></tr>')
    lines.extend(rows)
    lines.append(f'<tr><th>制約</th><td>≥ {limits["min_final_mv"]}</td><td>≤ {limits["max_pex_permille"]}</td>'
                 f'<td>≤ {allocation["i_tx_ua"]}</td><td>≤ {allocation["power_uw"]}</td>'
                 f'<td>≤ {allocation["noise_uv"]}</td></tr></table>')
    lines.append('<details><summary>全サンプルと出典</summary>')
    for corner, sample in traces.items():
        lines.append(f'<p>{corner}: {sample["samples_mv"]}</p>')
    lines.append(f'<code>HEAD: {build["commit_sha"]}<br>trace SHA-256: {record["raw_sha256"]}</code></details></html>')
    return '\n'.join(lines).encode('utf-8')
