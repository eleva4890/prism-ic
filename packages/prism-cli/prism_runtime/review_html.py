"""Standalone read-only HTML compiler for HG1 PDR and HG2 TRR Human Decision Interfaces."""
from __future__ import annotations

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
        if stripped in ('<!-- ORIGINAL_ROWS_START -->','<!-- ORIGINAL_ROWS_END -->'):
            out.append('<details class="original-opinions"><summary>監査意見と未確定前提を原文で確認</summary>'
                       if stripped.endswith('START -->') else '</details>')
            i += 1
            continue
        if stripped.startswith('<!-- AI_COMMENTARY_START:'):
            open_attr = '' if 'COLLAPSED' in stripped else ' open'
            out.append(
                f'<details class="ai-commentary"{open_attr}>'
                '<summary>設計担当と監査担当の説明を読む</summary>'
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
                out.append(f'<figure class="visual">{svg}<figcaption><button type="button">拡大</button>　{_esc(alt)}</figcaption></figure>')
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
                jp = re.fullmatch(r'(\d+\. )?.+?（([^）]+)）', text)
                toc.append((sec_id, (jp[1] or '') + jp[2] if jp else text))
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


_ACTION_LABELS = {
    'APPROVE_SPEC_FREEZE': '着工を承認', 'REJECT_TO_RALPLAN': '計画を差し戻す',
    'REOPEN_INTERVIEW': '仕様を再検討', 'ABORT_PROJECT': '開発を中止',
    'APPROVE_TAPEOUT': '製造提出を承認', 'REJECT_TO_ITERATE': '局所修正して再検証',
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
        bud = ssot['budget']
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
                chips.append(f'<span class="act-chip unavailable">⛔ {_esc(_ACTION_LABELS.get(key, act["label"]))} · 選択不可</span>')

            else:
                chips.append(f'<span class="act-chip available">✓ {_esc(_ACTION_LABELS.get(key, act["label"]))}</span>')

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
            f'<div class="kpi ok"><small>探索上限</small><b>{bud["remaining_cpu_h"]:.1f} CPU-h</b><span>{bud.get("stop_pct", 100)}%超で停止 · 予備 {bud.get("reserve_pct", 15)}%</span></div>'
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
    att_sub = '追加試行には裁定が必要' if bud['attempts_exhausted'] else '試行枠内'
    att_tone = 'warn' if bud['attempts_exhausted'] else 'ok'

    chips = []
    for key in ssot['allowed_actions']:
        act = ssot['allowed_actions'][key]
        if not act['available']:
            chips.append(f'<span class="act-chip unavailable">⛔ {_esc(_ACTION_LABELS.get(key, act["label"]))} · 選択不可</span>')
        elif act.get('requires_attempt_override'):
            chips.append(f'<span class="act-chip">{_esc(_ACTION_LABELS.get(key, act["label"]))} · 追加試行に裁定が必要</span>')

        else:
            chips.append(f'<span class="act-chip available">✓ {_esc(_ACTION_LABELS.get(key, act["label"]))}</span>')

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
        f'<div class="kpi ok"><small>残りの計算時間</small><b>{bud["remaining_cpu_h"]:.1f} CPU-h</b><span>CPU 残 {bud["remaining_pct"]}% · {"利用額未確認" if bud["remaining_usd_cents"] is None else "資源管理"}</span></div>'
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
  setMode(b.dataset.mode);
  window.scrollTo({top:0,behavior:'instant'});
};
function openSection(hash) {
  if (hash==='#appendix-manifest') setMode('audit');
  else if (hash.startsWith('#sec-') && hash!=='#sec-0' && document.body.dataset.mode==='decision') setMode('engineering');
}
document.querySelectorAll('a[href^="#"]').forEach(a => a.onclick = () => openSection(a.hash));
for(const button of document.querySelectorAll('figure.visual button')){
  button.onclick = () => {
    const expanded = button.closest('figure').classList.toggle('enlarged');
    button.textContent = expanded ? '縮小' : '拡大';
    button.setAttribute('aria-pressed',String(expanded));
  };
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
    merged_visuals = {name: safe_svg(svg) for name, svg in (visuals or {}).items()}
    if ssot is not None and 'hg2_uncertainty_regret.svg' not in merged_visuals:
        lp = ssot.get('loop_posterior')
        if isinstance(lp, dict) and len(lp.get('uncertainty_trajectory') or []) >= 2:
            merged_visuals['hg2_uncertainty_regret.svg'] = render_uncertainty_regret_svg(lp)
    body, _, appendix = review_md.partition('\n## Appendix. Evidence Manifest')
    body_html, toc = _md_to_html(body, merged_visuals)
    appendix_html, _ = _md_to_html(appendix, {})
    import base64
    import hashlib
    appendix_html = appendix_html.replace('id="sec-', 'id="audit-sec-')
    modes = script = policy = ''
    if ssot and ssot.get('reader'):
        sha = base64.b64encode(hashlib.sha256(_MODE_SCRIPT.encode()).digest()).decode()
        policy = f"script-src 'sha256-{sha}'; "
        modes = ('<div class="reader-modes" role="group" aria-label="表示の切り替え">'
                 '<button data-mode="decision">判断</button><button data-mode="engineering">技術</button>'
                 '<button data-mode="audit">監査</button></div>')
        script = f'<script>{_MODE_SCRIPT}</script>'
        start = body_html.find('<h2 id="sec-1">')
        if start >= 0:
            body_html = body_html[:start] + '<div class="engineering">' + body_html[start:] + '</div>'
    hero_html = _render_decision_hero(ssot, manifest) if ssot is not None else ''

    toc_links = ''.join(f'<a href="#{sid}">{_esc(lbl)}</a>' for sid, lbl in toc)
    if manifest is not None:
        toc_links += '<a href="#appendix-manifest">付録と照合値</a>'
    toc_nav = f'<nav class="toc" aria-label="Section Navigation">{toc_links}</nav>' if toc_links else ''

    if toc_links:
        toc_nav += f'<details class="mobile-contents"><summary>目次を開く</summary>{toc_links}</details>'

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
            '<summary>付録　原文・検査記録・署名用の照合値</summary>'
            f'{appendix_html}<pre>{pretty}</pre></details>'
        )
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; {policy}style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(title)}</title>
<style>
*{{box-sizing:border-box}}
html{{scroll-behavior:smooth}}
body{{margin:0;padding:18px 20px 52px;background:radial-gradient(1100px 460px at 14% -4%,rgba(45,212,191,.13),transparent 62%),#060b10;color:#dce8ee;font:16px/1.7 "Segoe UI","Yu Gothic UI","Hiragino Sans",sans-serif}}
.toc{{position:sticky;top:0;z-index:20;max-width:1360px;margin:0 auto 14px;padding:9px 16px;border-radius:12px;background:rgba(7,15,23,.90);backdrop-filter:blur(10px);border:1px solid rgba(118,176,204,.22);display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center}}
.toc a{{color:#9cc0d0;text-decoration:none;font-size:14px;line-height:1.6;font-weight:600;padding:3px 8px;border-radius:6px;transition:background .12s,color .12s}}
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
h2{{font-size:22px;color:#2dd4bf;margin:28px 0 10px;scroll-margin-top:64px}}
h3{{font-size:18px;color:#7dd3fc;margin:18px 0 8px}}
h4{{font-size:14px;color:#fcd34d;margin:14px 0 6px}}
p{{margin:10px 0;color:#d2e6f0}}main>p,main>ul,main>ol,main>blockquote{{max-width:49em}}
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
main,td,th,p,li,code{{overflow-wrap:anywhere;min-width:0}}.table-wrap{{max-width:100%}}table{{font-size:16px}}figure.visual{{overflow:auto;margin-inline:0}}figure.visual svg{{min-width:620px}}
body[data-mode] figure.enlarged svg,body:not([data-mode]) figure.visual:focus-within svg,figure.visual:target svg{{width:155%;max-width:none}}
figure.visual>summary{{cursor:zoom-in}}.visual:focus{{outline:1px solid #5eead4}}
@media(min-width:1100px){{body{{max-width:1650px;margin:auto;display:grid;grid-template-columns:222px minmax(0,1fr);gap:22px}}.toc{{display:grid;align-self:start;top:18px;max-height:94vh;overflow:auto;gap:10px}}main{{width:100%}}}}
.mobile-contents{{display:none}}
@media(max-width:760px){{
  body{{padding:8px}}.toc{{display:none}}.mobile-contents{{display:block;padding:8px 12px}}
  .mobile-contents a{{display:block;padding:6px 0}}.mobile-contents summary{{cursor:pointer;color:#9cc0d0}}
  .decision-hero{{padding:12px;margin-bottom:14px}}.hero-top{{gap:8px}}.hero-verdict{{text-align:left}}
  .kpi-grid{{grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}}.kpi{{padding:8px}}
  .kpi b{{font-size:16px}}.hero-actions{{gap:5px}}.act-lbl{{width:100%}}.act-chip{{font-size:12px}}
  main>h1{{font-size:19px}}main>h2{{margin-top:20px;font-size:19px}}
  .table-wrap table:has(th:nth-child(3)){{min-width:38rem}}
}}
.reader-modes{{display:flex;position:sticky;top:8px;z-index:10;gap:5px;align-items:center;margin:0 0 16px;background:#091521;border:1px solid #283e4a;padding:4px;border-radius:10px}}
.reader-modes button{{background:none;color:#b5cedc;border:0;font:inherit;font-weight:600;cursor:pointer;padding:9px 16px;border-radius:7px;flex:1}}
.reader-modes [aria-pressed=true]{{background:#a3ecde;color:#062827;font-weight:700}}
body[data-mode=decision] .engineering,body[data-mode=decision] .manifest-drawer,body[data-mode=engineering] .manifest-drawer{{display:none}}
@media print{{body[data-mode] .engineering,body[data-mode] .manifest-drawer{{display:block}}.reader-modes,.toc{{display:none}}}}
.original-opinions summary{{cursor:pointer;color:#92e1d0}}
figure.visual button{{border:1px solid #357875;border-radius:6px;background:#123438;color:#b3eee1;padding:6px 14px;cursor:zoom-in}}
body[data-mode] main>h1{{display:none}}
body[data-mode] h2{{scroll-margin-top:90px}}
@media(min-width:761px) and (max-width:1099px){{.toc{{position:static}}}}
</style>
</head>
<body>
{toc_nav}
<main>
{modes}
{hero_html}
{body_html}
{manifest_block}
<footer>この資料は閲覧専用です。正式な裁定と署名は外部の承認手順で行ってください。</footer>
</main>
{script}
</body>
</html>
"""
