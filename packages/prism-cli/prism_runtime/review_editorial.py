"""Editorial material is untrusted, optional and never written into the graph."""
from .i18n import tr
from collections import Counter
from html import escape
from math import isfinite

from prism_core.canonical import digest

from .review_figures import safe_svg
from .review_prose import table, text
from .review_decision import editorial_fields


def categories():
    return {'research': tr('note.research'), 'verify': tr('note.verify'), 'decide': tr('note.decide'), 'unknown': tr('note.unassigned')}
def origins():
    return {'SILICON': tr('note.silicon_measurement'), 'POST-PEX': tr('note.post_pex_simulation'), 'SCHEMATIC': tr('note.schematic_simulation'),
          'ANALYTICAL': tr('note.analytical_calculation'), 'DOCUMENTED': tr('note.specification_or_reference'), 'HYPOTHESIS': tr('note.ai_hypothesis'),
          'UNKNOWN': tr('gate.unconfirmed'), 'CONTROL': tr('note.control_test'), 'SYNTHETIC': tr('note.synthetic_data'), 'PROPOSAL': tr('note.proposed_design')}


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
        view['warnings'].append(key + tr('note.could_not_be_matched_to_its'))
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
        msg = key + tr('note.has_duplicate_or_unmatched_notes_those')
        if msg not in view['warnings']:
            view['warnings'].append(msg)
    return result


def tasks(view, ssot, manifest, audit):
    src = list(records(manifest, ssot, audit))
    notes = mapped(view, 'items', [r[0] for r in src])
    waivers = (audit or {}).get('waivers') or []
    clean_waivers = [
        (w['source'].strip(), w['id'].strip())
        for w in waivers
        if isinstance(w, dict)
        and isinstance(w.get('source'), str) and w['source'].strip()
        and isinstance(w.get('id'), str) and w['id'].strip()
    ]
    source_counts = Counter(src_id for src_id, _wid in clean_waivers)
    waiver_by_source = {
        src_id: wid for src_id, wid in clean_waivers
        if source_counts[src_id] == 1
    }
    counts = dict.fromkeys(categories(), 0)
    items = []
    for ref, role, r, active in src:
        n = notes.get(ref, {})
        if n.get('record_sha256', digest(r)) != digest(r):
            view['warnings'].append(tr('note.record_changed_under_the_same_id'))
            n = {}
        kind = n.get('category')
        if not isinstance(kind, str) or kind not in categories():
            if kind is not None:
                view['warnings'].append(tr('note.unknown_assignment_shown_as_unassigned'))
            kind = 'unknown'
        if active:
            counts[kind] += 1
        raw_wid = r.get('waiver_id') if isinstance(r, dict) else None
        wid = raw_wid.strip() if isinstance(raw_wid, str) and raw_wid.strip() else waiver_by_source.get(ref)
        items.append(dict(ref=ref, role=role, active=active, kind=kind, record=r, note=n, waiver_id=wid))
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
        svg = safe_svg(render_schematic_svg({**data, 'title': tr('note.concept_only_design_team_and_host')}))
        if not svg:
            raise ValueError
        images['hg1_concept.svg'] = svg
        labels = {b['id']: b['label'] for b in blocks}
        paths = table([tr('note.proposed_signal_and_power_paths'),tr('note.from'),tr('note.to')],
                      [(w.get('label') or tr('note.path_unnamed'),labels[w['from']],labels[w['to']]) for w in wires])
        return tr('note.concept_only_does_not_establish_editing') + table(
            [tr('note.block'), tr('note.power_and_clock'), tr('note.boundary_or_external_dependency'), tr('note.status_and_concerns')],
            [(b['label'], b.get('domain'), b.get('boundary'), b.get('state')) for b in blocks]) + '\n\n' + paths + tr('note.arrows_show_proposed_connections_check_power')
    except (KeyError, TypeError, ArithmeticError, AttributeError, ValueError, IndexError):
        view['warnings'].append(tr('note.could_not_match_the_blocks_and'))
        return ''


def limits(view, graph, images):
    entries = graph['tables'].get('specs', [])
    notes = mapped(view, 'limits', [r['id'] for r in entries])
    lines, rows = [], []
    for ix, r in enumerate(entries):
        n = notes.get(r['id'], {})
        unit = r.get('unit', '')
        direction = {'min':'≥', 'max':'≤', 'eq':'='}.get(r.get('direction'), r.get('direction', ''))
        label = text(n.get('title') or r['name']) + '（' + text(r['id']) + '）'
        row = (label, str(r.get('measured_str')) + ' ' + unit,
               direction + ' ' + str(r.get('limit_str')) + ' ' + unit, r.get('margin_text'), r.get('corner'))
        if not n or not any(k in n for k in ('basis','formula','ideal_reserve','losses','unknown','experiment','origin')):
            rows.append(row)
            if n:
                lines.append(editorial_fields(n, r['id']))
            continue
        lines.append('### ' + label)
        lines.append(table([tr('gate.item'), tr('note.preliminary_estimate'), tr('gate.requirement'), tr('review.margin'), tr('note.calculation_conditions')], [row]))
        origin = origins().get(str(n.get('origin')), tr('gate.unconfirmed'))
        lines.append(tr('note.design_team_note') + origin + '　' + text(n.get('basis')))
        lines.append(table([tr('note.assumptions_and_equation'), tr('note.non_ideal_effects'), tr('note.largest_uncertainty'), tr('note.next_experiment')],
                           [(n.get('formula'), n.get('losses'), n.get('unknown'), n.get('experiment'))]))
        lines.append(editorial_fields(n))
        if 'ideal_reserve' not in n:
            continue
        try:
            a, b = float(r['measured_str']), float(n['ideal_reserve'])
            if not isfinite(a+b) or a <= 0 or b < 0:
                raise ValueError
            split = 610 * (a / (a+b))
            label = escape(tr('note.estimate_ideal_headroom', value=a, unit=unit, headroom=b))
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 650 114" role="img" aria-label="{label}">'
                   '<rect width="650" height="114" fill="#122f40" rx="8"/>'
                   f'<text x="20" y="26" fill="#fff" font-size="15">{label}</text>'
                   '<rect x="20" y="42" width="610" height="23" fill="#f8bf60"/>'
                   f'<rect x="20" y="42" width="{split:.2f}" height="23" fill="#43bcac"/>'
                   f'<text x="20" y="94" fill="#f8bf60" font-size="14">{escape(tr("note.ideal_warning"))}</text></svg>')
            images[f'hg1_limit_{ix}.svg'] = svg
            lines.append(tr('note.ideal_headroom_editorial_estimate', headroom=b, unit=text(unit), index=ix))
        except (ValueError, TypeError, OverflowError):
            view['warnings'].append(tr('note.could_not_plot_the_headroom_estimate'))
    if rows:
        lines.append(tr('note.other_estimates') if any(lines) else tr('note.preliminary_estimates'))
        if any(n.get('title') for n in notes.values()):
            lines.append(tr('note.some_labels_are_editorial_use_the'))
        lines.append(table([tr('gate.item'), tr('note.preliminary_estimate'), tr('gate.requirement'), tr('review.margin'), tr('note.calculation_conditions')], rows))
    return '\n\n'.join(filter(None, lines)) or tr('note.no_preliminary_values_supplied')
