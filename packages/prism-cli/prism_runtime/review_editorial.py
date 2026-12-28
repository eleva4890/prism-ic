"""Editorial material is untrusted, optional and never written into the graph."""
from collections import Counter
from html import escape
import json
from math import isfinite

from prism_core.canonical import digest

from .review_figures import safe_svg


CATEGORIES = {'research': '要調査', 'verify': '要検証', 'decide': '要裁定', 'unknown': '未分類'}
ORIGIN = {'SILICON': '実シリコン測定', 'POST-PEX': '抽出後シミュレーション', 'SCHEMATIC': '回路シミュレーション',
          'ANALYTICAL': '数式・手計算', 'DOCUMENTED': '規格・仕様資料', 'HYPOTHESIS': 'AIによる仮説',
          'UNKNOWN': '未確認', 'CONTROL': '対照試験', 'SYNTHETIC': '合成データ', 'PROPOSAL': '設計案'}


def text(v):
    """One literal cell, including when exported to a third-party Markdown reader."""
    if v is None or v == '':
        return '未確認'
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, sort_keys=True)
    return ' '.join(str(v).split()).translate(str.maketrans(
        "|<>[]\x60*\\&~", "｜＜＞［］｀＊＼＆～"))


def table(cols, rows):
    lines = ['| ' + ' | '.join(cols) + ' |', '|' + '---|' * len(cols)]
    lines.extend('| ' + ' | '.join(map(text, r)) + ' |' for r in rows)
    return '\n'.join(lines) if len(lines) > 2 else '記録なし'


def records(m, ssot, audit):
    for r in ssot.get('review_dissent', []):
        yield r['issue_id'], r['role'], r, r['state'] != 'resolved'
    for r in ssot.get('owner_assumptions', []):
        yield r['id'], '前提', r, True
    for f in (audit or {}).get('findings', []):
        if not isinstance(f, dict) or not isinstance(f.get('id'), str):
            continue
        yield f.get('id', ''), 'Reviewer', f, True


def mapped(view, key, sources):
    """A reference must identify one source. Reusing an ID cannot consume a second row."""
    inputs = view['notes'].get(key, [])
    if not isinstance(inputs, list):
        view['warnings'].append(key + ' の補足を照合できません。')
        return {}
    ids = Counter(sources)
    by_id = Counter(r['id'] for r in inputs if isinstance(r, dict) and isinstance(r.get('id'), str))
    result = {}
    for r in inputs:
        if isinstance(r, dict):
            sid = r.get('id')
            if isinstance(sid, str) and sid and ids[sid] == by_id[sid] == 1:
                result[sid] = r
                continue
        msg = key + ' に重複・参照先不明の補足があります。該当箇所は採用していません。'
        if msg not in view['warnings']:
            view['warnings'].append(msg)
    return result


def tasks(view, ssot, manifest, audit):
    src = list(records(manifest, ssot, audit))
    notes = mapped(view, 'items', [r[0] for r in src])
    counts = dict.fromkeys(CATEGORIES, 0)
    items = []
    for ref, role, r, active in src:
        n = notes.get(ref, {})
        if n.get('record_sha256', digest(r)) != digest(r):
            view['warnings'].append('同じ番号で記録内容が変化したため補足は未採用です。')
            n = {}
        kind = n.get('category')
        if not isinstance(kind, str) or kind not in CATEGORIES:
            if kind is not None:
                view['warnings'].append('分類が不明なため未分類に戻しました。')
            kind = 'unknown'
        if active:
            counts[kind] += 1
        items.append(dict(ref=ref, role=role, active=active, kind=kind, record=r, note=n))
    return items, counts


def diagram(view, images):
    from .review_sheet import render_schematic_svg
    data = view['notes'].get('architecture')
    if not data:
        return ''
    try:
        blocks, wires = data['blocks'], data['wires']
        ids = {b['id'] for b in blocks}
        if not blocks or len(ids) != len(blocks) or not isinstance(wires, list):
            raise ValueError
        for b in blocks:
            if not isinstance(b['id'], str) or not isinstance(b['label'], str):
                raise ValueError
            for key in ('x', 'y', 'w', 'h'):
                if type(b[key]) is not int or not (0 <= b[key] <= 10000) or (key in ('w', 'h') and not b[key]):
                    raise ValueError
        if any(w['from'] not in ids or w['to'] not in ids for w in wires):
            raise ValueError
        svg = safe_svg(render_schematic_svg({**data, 'title': '構想図　設計担当・ホストの説明（接続未検証）'}))
        if not svg:
            raise ValueError
        images['hg1_concept.svg'] = svg
        return '![構想図。編集権限や実際の接続を確定する図ではありません](./visuals/hg1_concept.svg)\n\n' + table(
            ['ブロック', '電源・クロック', '境界・外部依存', '状態・懸念'],
            [(b['label'], b.get('domain'), b.get('boundary'), b.get('state')) for b in blocks])
    except (KeyError, TypeError, ArithmeticError, AttributeError, ValueError, IndexError):
        view['warnings'].append('構想図のブロックと接続を照合できません。')
        return ''


def limits(view, graph, images):
    entries = graph['tables'].get('specs', [])
    notes = mapped(view, 'limits', [r['id'] for r in entries])
    lines = []
    for ix, r in enumerate(entries):
        n = notes.get(r['id'], {})
        unit = r.get('unit', '')
        lines.append('### ' + text(r['id']) + '　' + text(r['name']))
        lines.append(table(['事前評価', '境界', '余裕', '適用範囲'],
                           [(str(r.get('measured_str')) + ' ' + unit,
                             r.get('direction', '') + ' ' + str(r.get('limit_str')) + ' ' + unit,
                             r.get('margin_text'), r.get('corner'))]))
        if not n:
            continue
        origin = ORIGIN.get(str(n.get('origin')), '未確認')
        lines.append('**設計側の補足**　' + origin + '　' + text(n.get('basis')))
        lines.append(table(['前提・計算式', '非理想要因', '最大の不確実性', '次の確認実験'],
                           [(n.get('formula'), n.get('losses'), n.get('unknown'), n.get('experiment'))]))
        if 'ideal_reserve' not in n:
            continue
        try:
            a, b = float(r['measured_str']), float(n['ideal_reserve'])
            if not isfinite(a+b) or a <= 0 or b < 0:
                raise ValueError
            split = 610 * (a / (a+b))
            label = escape(f'事前評価 {a:g} {unit}　＋　損失を引く前の余裕 {b:g} {unit}')
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 650 114" role="img" aria-label="{label}">'
                   '<rect width="650" height="114" fill="#122f40" rx="8"/>'
                   f'<text x="20" y="26" fill="#fff" font-size="15">{label}</text>'
                   '<rect x="20" y="42" width="610" height="23" fill="#f8bf60"/>'
                   f'<rect x="20" y="42" width="{split:.2f}" height="23" fill="#43bcac"/>'
                   '<text x="20" y="94" fill="#f8bf60" font-size="14">橙は設計側の概算。非理想要因を含む最終余裕は未確認。</text></svg>')
            images[f'hg1_limit_{ix}.svg'] = svg
            lines.append(f'![理想余裕 {b:g} {text(unit)} ・ 補足による概算](./visuals/hg1_limit_{ix}.svg)')
        except (ValueError, TypeError, OverflowError):
            view['warnings'].append('理想余裕の補足は図示できません。')
    return '\n\n'.join(lines) or '事前評価の数値は未提出です。'
