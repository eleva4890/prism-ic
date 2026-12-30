"""Standalone read-only HTML compiler for HG1 PDR and HG2 TRR Human Decision Interfaces."""
from __future__ import annotations

from .i18n import language, tr
from html import escape
import json
import re

from .signoff_plots import render_uncertainty_regret_svg


def _esc(text: object) -> str:
    return escape(str(text), quote=True)


def _inline_html(text: str) -> str:
    escaped = _esc(text)
    escaped = re.sub(r'~~([^~]+)~~', r'<del>\1</del>', escaped)
    escaped = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', escaped)
    escaped = re.sub(r'`([^`]+)`', r'<code>\1</code>', escaped)
    escaped = re.sub(r'\[([^\]]+)\]\((\./[a-zA-Z0-9_.-]+)\)', r'<a href="\2">\1</a>', escaped)
    escaped = re.sub(r'&amp;#(124|60|62|91|93|96|42|92|38|126);', r'&#\1;', escaped)
    return re.sub(r'\[([^\]]+)\]\((#(?:sec-(?:[0-9]+|summary|architecture|contract|feasibility|requirements|budgets|search|plots|candidates|risks|dissent|decision)|measurements|records|conditions))\)',r'<a href="\2">\1</a>',escaped)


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
        if line.startswith(('    {', '    [', '    # ')):
            start = i
            while i < len(lines) and lines[i].startswith('    '):
                i += 1
            raw = '\n'.join(item[4:] for item in lines[start:i])
            out.append('<pre style="white-space:pre-wrap;overflow-wrap:anywhere">' + _esc(raw) + '</pre>')
            continue
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        marker = re.fullmatch(r'<!-- review:(records|measurements|conditions) -->', stripped)
        if marker:
            out.append(f'<div id="{marker[1]}"></div>')
            i+=1
            continue
        if stripped in ('<!-- ORIGINAL_ROWS_START -->','<!-- ORIGINAL_ROWS_END -->'):
            out.append(f'<details class="original-opinions"><summary>{_esc(tr("ui.original"))}</summary>'
                       if stripped.endswith('START -->') else '</details>')
            i += 1
            continue
        if stripped.startswith('<!-- AI_COMMENTARY_START:'):
            open_attr = '' if 'COLLAPSED' in stripped else ' open'
            out.append(
                f'<details class="ai-commentary"{open_attr}>'
                f'<summary>{_esc(tr("ui.commentary"))}</summary>'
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
                out.append(f'<figure class="visual">{svg}<figcaption><button type="button" data-small="{_esc(tr("ui.shrink"))}" data-large="{_esc(tr("ui.expand"))}">{_esc(tr("ui.expand"))}</button>　{_esc(alt)}</figcaption></figure>')
            else:
                out.append(f'<p class="muted">[{_esc(tr("ui.figure"))}: {_esc(alt)}]</p>')
            i += 1
            continue
        hdr = re.match(r'^(#{1,4})\s+(.*)$', line)
        if hdr:
            lvl = len(hdr.group(1))
            text = hdr.group(2).strip()
            if lvl == 2:
                sec_id = f'sec-{len(toc)}'
                marker = re.fullmatch(r'<a id="(sec-(?:summary|architecture|contract|feasibility|requirements|budgets|search|plots|candidates|risks|dissent|decision))"></a>', lines[i+1] if i+1 < len(lines) else '')
                alias = ''
                if marker:
                    i += 1
                    alias = f'<a id="{marker[1]}"></a>'
                jp = re.fullmatch(r'(\d+\. )?.+?（([^）]+)）', text)
                toc.append((marker[1] if marker else sec_id, (jp[1] or '') + jp[2] if jp else text))
                out.append(f'<h2 id="{sec_id}">{alias}{_inline_html(text)}</h2>')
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


_ACTION_LABELS = {
    'APPROVE_SPEC_FREEZE': '着工を承認', 'REJECT_TO_RALPLAN': '計画を差し戻す',
    'REOPEN_INTERVIEW': '仕様を再検討', 'ABORT_PROJECT': '開発を中止',
    'APPROVE_TAPEOUT': 'テープアウトを承認', 'REJECT_TO_ITERATE': '局所修正して再検証',
    'SCRAP_AND_REBUILD': '候補を保存して再探索', 'ECO_ROLLBACK_TO_HG1': '着工審査に戻る',
}


def _render_decision_hero(ssot: dict, manifest: dict | None) -> str:
    st = ssot['overall_status']
    is_hg1 = (ssot.get('gate_stage') == 'HG1') or ('APPROVE_SPEC_FREEZE' in (ssot.get('allowed_actions') or {}))
    if is_hg1:
        cls = 'blocked' if st == 'EXPLORATION_BLOCKED' else ('waiver' if st == 'READY_WITH_ASSUMPTIONS' else 'ready')
        badge_txt = '人間の判断待ち' if ssot['freeze_allowed'] else '承認保留'
        proj = (manifest or {}).get('project') or ssot.get('project') or 'PRISM Spec Freeze Review'
        ep = (manifest or {}).get('epoch') or ssot.get('epoch', 1)
        pdk = (manifest or {}).get('process_pdk') or ssot.get('process_pdk') or ''
        dissent = (manifest or {}).get('review_dissent_count')
        owners = (manifest or {}).get('owner_assumption_count', 0)
        if dissent is None:
            wm = {'label': '審査状況', 'value': badge_txt, 'sub': '詳しくは審査概要を参照',
                  'tone': 'bad' if cls == 'blocked' else 'ok'}
        else:
            wm = {'label': '正式な一括受容対象', 'value': f'{dissent + owners}件',
                  'sub': f'重大異議 {dissent}件 ・ 未確定前提 {owners}件',
                  'tone': 'warn' if dissent or owners else 'ok'}
        pnd_cnt = len(ssot['pending_checks'])
        blk_cnt = len(ssot['hard_blockers'])
        scope_val = '合格' if ssot['freeze_allowed'] else '保留'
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
                f'固定部分を考慮した余裕 {eff_pct:.1f}%'
                if has_fixed_hero
                else '項目ごとの基準を適用'
            )
        else:
            res_sub = f'必要な余裕は {req_res_pct:.1f}% 以上'

        chips = []
        for key in ('APPROVE_SPEC_FREEZE', 'REJECT_TO_RALPLAN', 'REOPEN_INTERVIEW', 'ABORT_PROJECT'):
            act = ssot['allowed_actions'][key]
            if not act['available']:
                chips.append(f'<span class="act-chip unavailable">{_esc(_ACTION_LABELS.get(key, act["label"]))} · 選択不可</span>')

            else:
                chips.append(f'<span class="act-chip available">{_esc(_ACTION_LABELS.get(key, act["label"]))}</span>')

        return (
            f'<section class="decision-hero {cls}" aria-label="Deterministic Spec Freeze Authorization Banner">'
            '<div class="hero-top">'
            f'<div><div class="hero-kicker">HG1 · ARCHITECTURE &amp; SPEC FREEZE REVIEW · Rev. {ep} · {_esc(pdk)}</div>'
            f'<div class="hero-title">{_esc(proj)}</div></div>'
            f'<div class="hero-verdict {cls}"><strong>{_esc(badge_txt)}</strong><span>{_esc(ssot["headline_reason"].replace("持ち主の判断", "設計責任者の判断"))}</span></div>'
            '</div>'
            '<div class="kpi-grid">'
            f'<div class="kpi {wm["tone"]}"><small>{_esc(wm["label"])}</small><b>{_esc(wm["value"])}</b><span>{_esc(wm["sub"])}</span></div>'
            f'<div class="kpi {scope_tone}"><small>着工前の機械検査</small><b>{_esc(scope_val)}</b><span>違反 {blk_cnt}件 ・ 未完了 {pnd_cnt}件</span></div>'
            f'<div class="kpi {res_tone}"><small>物理予算の予備枠</small><b>{raw_pct:.1f}%</b><span>{_esc(res_sub)}</span></div>'
            '</div>'
            f'<div class="hero-actions"><span class="act-lbl">裁定の選択肢</span>{"".join(chips)}</div>'
            '</section>'
        )

    cls = 'blocked' if st == 'TAPEOUT_BLOCKED' else ('waiver' if st == 'READY_WITH_WAIVERS' else 'ready')
    badge_txt = '署名・裁定待ち' if ssot['tapeout_allowed'] else '製造提出不可'
    proj = (manifest or {}).get('project') or 'PRISM Signoff Review'
    cand = (manifest or {}).get('candidate_id') or ''
    ep = ((manifest or {}).get('parent_hg1') or {}).get('epoch', 1)
    wm = ssot.get('worst_metric') or {'label': 'Automated Signoff', 'value': badge_txt, 'sub': ssot['headline_reason'], 'tone': 'bad' if cls == 'blocked' else 'ok'}
    bud = ssot['budget']
    pnd_cnt = len(ssot['pending_checks'])
    scope_val = '未完了記録 0 件' if pnd_cnt == 0 else f'未完了 {pnd_cnt}件'
    scope_tone = 'ok' if pnd_cnt == 0 else 'warn'
    att_val = f'{bud["attempts_used"]} / {bud["attempts_max"]}' if bud['attempts_max'] > 0 else '—'
    att_sub = '追加試行には承認が必要' if bud['attempts_exhausted'] else '試行枠内'
    att_tone = 'warn' if bud['attempts_exhausted'] else 'ok'

    chips = []
    for key in ssot['allowed_actions']:
        act = ssot['allowed_actions'][key]
        if not act['available']:
            chips.append(f'<span class="act-chip unavailable">{_esc(_ACTION_LABELS.get(key, act["label"]))} · 選択不可</span>')
        elif act.get('requires_attempt_override'):
            chips.append(f'<span class="act-chip">{_esc(_ACTION_LABELS.get(key, act["label"]))} · 追加試行に承認が必要</span>')

        else:
            chips.append(f'<span class="act-chip available">{_esc(_ACTION_LABELS.get(key, act["label"]))}</span>')

    return (
        f'<section class="decision-hero {cls}" aria-label="Deterministic Signoff Decision Banner">'
        '<div class="hero-top">'
        f'<div><div class="hero-kicker">HG2 · PRE-TAPEOUT REVIEW · {_esc(cand)} / HG1 Rev. {ep}</div>'
        f'<div class="hero-title">{_esc(proj)}</div></div>'
        f'<div class="hero-verdict {cls}"><strong>{_esc(badge_txt)}</strong><span>{_esc(ssot["headline_reason"].replace("持ち主の判断", "設計責任者の判断"))}</span></div>'
        '</div>'
        '<div class="kpi-grid">'
        f'<div class="kpi {wm["tone"]}"><small>{_esc(wm["label"])}</small><b>{_esc(wm["value"])}</b><span>{_esc(wm["sub"])}</span></div>'
        f'<div class="kpi {scope_tone}"><small>必須検証</small><b>{_esc(scope_val)}</b><span>違反 {ssot.get("mechanical_blocker_count", len(ssot["hard_blockers"]))}件 ・ 未完了 {pnd_cnt}件</span></div>'
        f'<div class="kpi {att_tone}"><small>試行枠</small><b>{_esc(att_val)}</b><span>{_esc(att_sub)}</span></div>'
        '</div>'
        f'<div class="hero-actions"><span class="act-lbl">裁定の選択肢</span>{"".join(chips)}</div>'
        '</section>'
    )


_MODE_SCRIPT = """(() => {
const buttons = document.querySelectorAll('.reader-modes button');
const appendix = document.getElementById('appendix-manifest');
if (!buttons.length) return;
function setMode(name) {
  document.body.dataset.mode = name;
  for (const b of buttons) b.setAttribute('aria-pressed', String(b.dataset.mode===name));
  if (appendix) appendix.open = name==='audit';
}
for (const b of buttons) b.onclick = () => {
  if(location.hash)history.replaceState(null,'',location.href.split('#')[0]);
  setMode(b.dataset.mode);
  window.scrollTo({top:0,behavior:'instant'});
};
function openSection(hash) {
  if (['#appendix-manifest','#conditions','#measurements','#records'].includes(hash)) setMode('audit');
  else if (hash==='#sec-0' || hash==='#sec-summary') setMode('decision');
  else if (hash.startsWith('#sec-') && hash!=='#sec-0') setMode('engineering');
}
document.querySelectorAll('a[href^="#"]').forEach(a => a.onclick = () => openSection(a.hash));
for(const button of document.querySelectorAll('figure.visual button')){
  button.onclick = () => {
    const expanded = button.closest('figure').classList.toggle('enlarged');
    button.textContent = expanded ? button.dataset.small : button.dataset.large;
    button.setAttribute('aria-pressed',String(expanded));
  };
}
for (const table of document.querySelectorAll('.intro table')){
  const labels=Array.from(table.querySelectorAll('th'),th=>th.textContent);
  for(const td of table.querySelectorAll('td')){
    td.dataset.label=labels[td.cellIndex]||'';
    const inner=document.createElement('span');
    inner.append(...td.childNodes);td.append(inner);
  }
}
setMode('decision');
openSection(location.hash);
window.addEventListener('hashchange', () => openSection(location.hash));
})();"""


def compile_review_html(
    title: str,
    review_md: str,
    visuals: dict[str, str],
    manifest: dict | None = None,
    *,
    ssot: dict | None = None,
) -> str:
    """Compile a 1360px read-only executive Human Decision Interface HTML with sticky TOC & SSOT-synced manifest."""
    from .review_figures import safe_svg
    if manifest and ssot and 'freeze_allowed' in ssot:
        from .review_decision import preparation_view
        ssot = preparation_view(ssot, manifest)
    merged_visuals = {name: safe_svg(svg) for name, svg in (visuals or {}).items()}
    if ssot is not None and 'hg2_uncertainty_regret.svg' not in merged_visuals:
        lp = ssot.get('loop_posterior')
        if isinstance(lp, dict) and len(lp.get('uncertainty_trajectory') or []) >= 2:
            merged_visuals['hg2_uncertainty_regret.svg'] = render_uncertainty_regret_svg(lp)
    body, _, appendix = review_md.partition('\n<!-- review:appendix -->\n')
    body_html, toc = _md_to_html(body, merged_visuals)
    appendix_html, _ = _md_to_html(appendix, {})
    import base64
    import hashlib
    if manifest is not None:
        appendix_html = appendix_html.replace('<a href="./evidence_graph.json">Evidence Graph</a>', _esc(tr('ui.included')))
        appendix_html = re.sub(r'<a href="\./hg[12]_manifest\.json">(?:審査記録|Review manifest)</a>', _esc(tr('ui.manifest')), appendix_html)
    appendix_html = appendix_html.replace('id="sec-', 'id="audit-sec-')
    modes = script = policy = ''
    if ssot and ssot.get('reader'):
        sha = base64.b64encode(hashlib.sha256(_MODE_SCRIPT.encode()).digest()).decode()
        policy = f"script-src 'sha256-{sha}'; "
        modes = (f'<div class="reader-modes" role="group" aria-label="{_esc(tr("ui.modes"))}">'
                 f'<button data-mode="decision">{_esc(tr("ui.decision"))}</button><button data-mode="engineering">{_esc(tr("ui.engineering"))}</button>'
                 f'<button data-mode="audit">{_esc(tr("ui.audit"))}</button></div>')
        modes += f'<p class="mode-status">{_esc(ssot["reader"]["status"])}</p>'
        script = f'<script>{_MODE_SCRIPT}</script>'
        start = body_html.find('<h2 id="sec-1">')
        if start >= 0:
            heading = body_html.index('<h2 id="sec-0">')
            blocked = not ssot.get('freeze_allowed', ssot.get('tapeout_allowed', False))
            cls = 'intro blocked' if blocked else 'intro'
            body_html = (body_html[:heading] + f'<div class="{cls}">' + body_html[heading:start] +
                         '</div><div class="engineering">' + body_html[start:] + '</div>')
    hero_html = _render_decision_hero(ssot, manifest) if ssot and not ssot.get('reader') else ''

    toc_links = ''.join(f'<a href="#{sid}">{_esc(lbl)}</a>' for sid, lbl in toc)
    if manifest is not None:
        toc_links += f'<a href="#appendix-manifest">{_esc(tr("ui.source"))}</a>'
    toc_nav = f'<nav class="toc" aria-label="Section Navigation">{toc_links}</nav>' if toc_links else ''

    if toc_links:
        toc_nav += f'<details class="mobile-contents"><summary>{_esc(tr("ui.contents"))}</summary>{toc_links}</details>'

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
            f'<summary>{_esc(tr("ui.appendix"))}</summary>'
            f'{appendix_html}<pre>{pretty}</pre></details>'
        )
    return f"""<!doctype html>
<html lang="{language()}">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; {policy}style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(title)}</title>
<style>
*{{box-sizing:border-box}}
:root{{color-scheme:light;--ink:#152f42;--muted:#405e73;--line:#cddbe0;--accent:#006861;--bad:#a5311d}}
body{{margin:0 auto;width:min(1360px,94vw);color:var(--ink);background:white;font:17px/1.7 "Yu Gothic UI",Meiryo,"Noto Sans JP",sans-serif;overflow-wrap:anywhere;font-variant-numeric:tabular-nums;display:grid;grid-template-columns:minmax(184px,20%) minmax(0,1fr);gap:3.5vw}}
main{{min-width:0;padding:0 0 55px}}body:not(:has(.toc)) main{{grid-column:1/-1}}
a,button,summary{{color:#065980;text-underline-offset:.2em;text-decoration-color:#a3becb;cursor:pointer}}
a:hover,button:hover,summary:hover{{background:#ecf7f7;color:#004d4b}}
button{{font:inherit;background:none;padding:6px 10px;border:0}}
:focus-visible{{outline:3px solid #0d789a;outline-offset:3px}}
.toc{{position:sticky;top:24px;max-height:94vh;overflow:auto;align-self:start;font-size:15px}}
.toc:before{{content:"PRISM";letter-spacing:.14em;font:700 19px/2.1 system-ui;color:var(--accent)}}
.toc a,.mobile-contents a{{display:block;padding:8px 2px;text-decoration:none;border-bottom:1px solid var(--line)}}
.mobile-contents{{display:none}}
.reader-modes{{display:flex;align-items:center;gap:26px;position:sticky;top:0;z-index:3;background:#fff;border-bottom:1px solid var(--line);margin-bottom:21px}}

.mode-status{{font-weight:700}}
body:not([data-mode]) .mode-status,body[data-mode=decision] .mode-status{{display:none}}
.reader-modes button{{padding:15px 6px 10px;border-bottom:3px solid transparent}}
.reader-modes button[aria-pressed=true]{{border-color:var(--accent);color:var(--accent);font-weight:700}}
h1,h2,h3,h4{{line-height:1.45;text-wrap:pretty;scroll-margin-top:85px}}
h1{{font-size:clamp(24px,2.6vw,35px);margin:10px 0 20px}}h2{{font-size:23px;border-top:2px solid #14364a;padding-top:18px;margin:34px 0 14px}}
h3{{font-size:20px;margin:24px 0 10px}}
p,ul,ol{{margin:10px 0}}ul,ol{{padding-left:1.4em}}
table{{font-size:16px;border-collapse:collapse;width:100%;line-height:1.62}}
td,th{{border-bottom:1px solid var(--line);padding:10px 12px;vertical-align:top;text-align:left;min-width:7em}}
td:first-child{{font-weight:600}}th{{color:#294e62;background:#edf3f6;font-weight:650}}td:last-child{{min-width:9em}}
.table-wrap,.visual{{overflow-x:auto;margin:14px 0 20px}}
table:has(th:nth-child(6)) td:nth-child(3){{min-width:14em}}
figure{{padding:0;margin:18px 0}}figure svg{{width:100%;min-width:520px;display:block;height:auto}}figure.enlarged svg{{width:170%;min-width:1180px}}
figcaption,.muted,footer{{color:var(--muted);font-size:15px}}figure button{{font-weight:700;text-decoration:underline}}
footer,details{{border-top:1px solid var(--line);padding:14px 0;margin-top:20px}}pre,code{{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.7 Consolas,monospace}}pre{{background:#f4f7f8;padding:16px}}
.decision-hero{{border-top:2px solid #173b52;padding:15px 0}}.decision-hero.blocked .hero-verdict{{color:var(--bad)}}
.hero-verdict{{font-size:22px;font-weight:bold}}.kpi-grid,.hero-actions{{display:flex;gap:1em;flex-wrap:wrap}}.kpi span,.kpi b,.kpi small{{display:block}}.act-chip{{display:inline-block}}
[data-mode] #sec-0{{font-size:0;line-height:0;padding:0;margin:0 0 15px}}
[data-mode] #sec-0+p{{font-size:23px;font-weight:bold;color:var(--accent)}}
[data-mode] .blocked #sec-0+p{{color:var(--bad)}}
[data-mode] .intro>p:nth-of-type(2){{font-size:18px}}
body[data-mode=decision] .engineering,body[data-mode=decision] .manifest-drawer,body[data-mode=engineering] .manifest-drawer,body[data-mode=engineering] .intro,body[data-mode=audit] .engineering,body[data-mode=audit] .intro{{display:none}}
[id]{{scroll-margin-top:80px}}
@media(max-width:900px){{body{{display:block;width:92vw}}.toc{{display:none}}.mobile-contents{{display:block;margin:0;padding:10px 0}}.reader-modes{{justify-content:space-around;gap:6px}}.reader-modes:before{{content:"PRISM";font:700 14px system-ui;letter-spacing:.09em;color:var(--accent)}}
.reader-modes button{{padding:10px 4px 7px}}td,th{{padding:8px;font-size:16px}}}}
@media(max-width:620px){{
 .intro table,.intro tbody,.intro td,.intro tr{{display:block}}.intro tr{{padding:10px 0;border-top:1px solid var(--line)}}
 .intro thead{{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}}
 .intro td{{display:grid;grid-template-columns:32% 1fr;gap:12px;padding:4px 0;border:0;min-width:0}}
 .intro td:before{{content:attr(data-label);color:var(--muted);font-size:14px}}
 .intro td:first-child{{font-size:17px}}
}}
@media print{{
 @page{{margin:14mm}}body{{width:auto;display:block;font-size:11pt}}.toc,.mobile-contents,button,.reader-modes{{display:none}}
 body[data-mode]:not([data-mode=audit]) .engineering,body[data-mode]:not([data-mode=audit]) .intro{{display:block}}
 .table-wrap,.visual,pre{{overflow:visible;max-height:none}}td,th{{font-size:9pt;min-width:0!important;padding:4px}}table{{table-layout:fixed}}
 tr,figure{{break-inside:avoid}}h2,h3,h4{{break-after:avoid}}figure svg,figure.enlarged svg{{min-width:0;width:100%}}
}}
</style>
</head>
<body>
{toc_nav}
<main>
{modes}
{hero_html}
{body_html}
{manifest_block}
<footer>{_esc(tr("ui.footer"))}</footer>
</main>
{script}
</body>
</html>
"""
