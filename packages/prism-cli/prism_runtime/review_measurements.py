"""Read-only projection of the Layer 0 archive. Never feeds the approval graph."""
from decimal import Decimal

from prism_core.canonical import digest, hex_digest
from prism_core.design_contract import _margin, condition_values, statistics
from prism_core.obligations import document_matches, observation_window_matches
from prism_core.review_plots import number as plot_number
from .i18n import tr


def manifest_layer(manifest):
    # Build a temporary view. These two identifiers live outside layer0_ci in a signed dossier.
    return dict(manifest['layer0_ci'], worktree_ref=manifest.get('worktree_ref'),
                parent_hg1=manifest.get('parent_hg1'), tapeout_artifacts=manifest.get('tapeout_artifacts') or {})


def _amount(rule, number):
    value = Decimal(number) / rule['scale']
    shown = format(value, '.6g')
    numerator, denominator = Decimal(shown).as_integer_ratio()
    if numerator * rule['scale'] != number * denominator:
        shown = '≈' + shown
    return (shown + ' ' + rule['unit']).strip()


def _limit(rule):
    if 'mc' in rule:
        return tr('measure.mc_limit', n=rule['mc']['max_violations'])
    direction = rule['direction']
    if direction == 'enum':
        return ' / '.join(map(str, rule['allowed_values']))
    if direction == 'range':
        return (_amount(rule, rule.get('min_scaled', rule['limit_scaled'])) + ' – '
                + _amount(rule, rule['max_scaled']))
    return {'max': '≤ ', 'min': '≥ ', 'eq': '= '}[direction] + _amount(rule, rule['limit_scaled'])


def _point(rule, point, record, files, vector):
    if (not isinstance(record, dict) or record.get('contract_sha256') != digest(rule)
            or digest(record.get('point')) != digest(point) or record.get('file') != rule['evidence']
            or not observation_window_matches(rule.get('observation_window'), record.get('observed_window'))):
        return 'unmatched', None, '—', '—'
    if record.get('valid') is not True:
        return ('invalid' if record.get('valid') is False else 'unmatched'), None, '—', '—'
    meta = files.get(rule['evidence'], {})
    used = record.get('idealizations')
    if (meta.get('relpath') != rule['node'] + '/' + rule['evidence'] or not meta.get('bytes', 0) > 0
            or hex_digest(record.get('sha256'), 'source') != meta.get('sha256')
            or not isinstance(used, list) or any(i not in rule['idealizations'] for i in used)
            or (vector is not None and vector != meta['sha256'])):
        return 'unmatched', None, '—', '—'
    if 'mc' in rule:
        margin = statistics(rule, record['samples'])
        value = tr('contract.violations', n=rule['mc']['max_violations'] - margin, total=rule['mc']['samples'])
        return 'valid', margin, value, str(margin)
    value = record['value']
    margin = _margin(rule, value)
    if rule['direction'] in ('enum', 'eq'):
        return 'valid', margin, str(value) if rule['direction'] == 'enum' else _amount(rule, value), '—'
    return 'valid', margin, _amount(rule, value), _amount(rule, margin)


def _bound_files(layer, ev, contract, doc, node):
    archive = ev['archive']
    parent = layer['parent_hg1']
    plan = parent['plan_sha256']
    tree = archive['oracle_tree_sha256']
    for change in layer.get('oracle_amendments', []):
        plan = change.get('new_plan_sha256') or plan
        tree = change['new_oracle_tree_sha256']
    if (digest(archive) != layer['artifact_manifest_sha256']
            or digest(contract) != ev['design_contract_sha256']
            or archive['candidate_commit'] != layer['worktree_ref']
            or archive['frozen_commit'] != ev['frozen_commit']
            or archive['plan_sha256'] != parent['plan_sha256']
            or archive['oracle_tree_sha256'] != tree
            or not document_matches(doc, node, dict(archive, effective_plan_sha256=plan))):
        return None
    files = archive['nodes'][node]['files']
    # Runtime decoded this document from the actual rehashed bytes. JSON spacing need not be canonical.
    meta = files['prism_review.json']
    hex_digest(meta['sha256'], 'document')
    return files if meta['relpath'] == node + '/prism_review.json' and meta['bytes'] > 0 else None


def execution_status(layer, check, coverage=()):
    """A CI location can exist even if its planned measurement never ran."""
    value = check.get('worst_measured')
    if value is None or str(value).casefold() in {'', 'missing', 'pending', 'unverified', 'notrun', 'unknown', 'n/a'}:
        return '測定記録なし'
    counts = [
        b
        for n in layer.get('nodes', [])
        if n['id'] == check['contract_id']
        for b in n.get('check_bindings', [])
        if b['check'] == check['metric']
    ]
    if counts:
        b = counts[0]
        if (
            len(counts) != 1
            or not 0 <= b['failed'] <= b['executed'] <= b['planned']
            or (b['failed'] and check['passed'])
        ):
            return '検査記録が不整合'
        if not b['executed']:
            return '未実行'
        if b['executed'] != b['planned']:
            return '一部実行'
    name = check['contract_id'] + '.' + check['metric']
    scope = [c for c in coverage if c['test'] == name]
    if len(scope) > 1:
        return '検証範囲の対応未確認'
    if scope:
        fact = scope[0]
        if fact.get('note') == '根拠不整合' or fact.get('invalid') or fact.get('status') == 'PENDING':
            return '検証未完了・有効な測定を要確認'
        if fact.get('status') == 'FAIL':
            return '検査未達'
    return '検査合格' if check['passed'] else '検査未達'


def _scope(layer, blockers):
    # These are the existing Layer 0 facts. An unrelated blocker (e.g. an absent
    # layout) must not invalidate a verified electrical measurement.
    stale = {n['id'] for n in layer.get('nodes', []) if str(n.get('pre_sim', '')).startswith('STALE')}
    stale.update(b.split(':', 2)[1] for b in blockers if b.startswith('assumption_violated_stale_work:'))
    frozen = (layer.get('hg1_freeze_intact') is True and not any(
        b.startswith(('design_contract: ', 'frozen design contract or obligations changed')) for b in blockers))
    qualified = not any(b.startswith('unverified oracle qualification:') for b in blockers)
    return stale, frozen, qualified


def _result_status(status, reasons, points, extra, worst):
    # Only recognize a technical failure when the bound records support it.
    missing = any(p['state'] == 'missing' for p in points)
    invalid = any(p['state'] == 'invalid' for p in points)
    if extra or any(p['state'] == 'unmatched' for p in points):
        return '検査記録が不整合'
    for reason in reasons:
        if reason.endswith(': limit violated') and worst and worst['delta'] < 0:
            continue
        if reason.endswith('incomplete or unexpected condition set') and missing:
            continue
        if reason.endswith(': stale/invalid condition') and invalid:
            continue
        if 'independent' in reason:
            return '独立検証未確認'
        return '検査記録が不整合'
    if worst and worst['delta'] < 0:
        return '検査未達'
    if missing or invalid:
        return '一部実行' if worst else '検証未完了・有効な測定を要確認'
    return status


def contract_results(layer, coverage=()):
    """Keep partial measurements visible. A missing case cannot make a specification pass."""
    if not layer:
        return {}
    ev = layer.get('review_evidence') or {}
    contract = ev.get('design_contract') or {}
    results, bound = {}, {}
    blockers = (layer or {}).get('hard_blockers', [])
    stale, frozen, qualified = _scope(layer, blockers)
    mismatched = {b.split(':', 1)[0] for b in blockers if ':dut_mismatch' in b}
    mismatched.update(n['id'] for n in layer.get('nodes', [])
                      if len({b.get('dut_sha256') for b in n.get('check_bindings', []) if b.get('dut_sha256')}) > 1)
    def group(rule):
        return rule['node'], rule['check'], rule['metric']
    conflicted = {group(r) for name, r in contract.get('requirements', {}).items()
                  if any(b.startswith(name + ': ') and b.endswith(('aggregate mismatch', 'contradictory readings'))
                         for b in blockers)}
    for rid, rule in contract.get('requirements', {}).items():
        node = rule['node']
        doc = ev.get('documents', {}).get(node, {})
        readings = doc.get('requirements') if isinstance(doc, dict) else None
        cases = readings.get(rid, {}) if isinstance(readings, dict) else None
        malformed = not isinstance(cases, dict)
        if not isinstance(cases, dict):
            cases = {}
        vector = None
        try:
            if node not in bound:
                bound[node] = _bound_files(layer, ev, contract, doc, node)
            files = bound[node]
            if rule.get('evidence_format') == 'condition-values/v1':
                vector = digest(condition_values(rule, cases))
        except (KeyError, TypeError, ValueError, AttributeError):
            files = None
        points = []
        for cid, point in rule['conditions'].items():
            rec = cases.get(cid)
            state, delta, value, margin = 'missing', None, '—', '—'
            if malformed or files is None:
                state = 'unmatched'
            elif cid in cases:
                try:
                    state, delta, value, margin = _point(rule, point, rec, files, vector)
                except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError):
                    state = 'unmatched'
            source = node + '/' + rule['evidence']
            second = rec.get('independent') if isinstance(rec, dict) else None
            if isinstance(second, dict) and delta is not None:
                source += ' · ' + str(second.get('method')) + ' · ' + str(second.get('file'))
            points.append(dict(id=cid, point=point, state=state, delta=delta, value=value,
                               scaled=rec.get('value') if isinstance(rec, dict) else None,
                               margin=margin, source=source))
        valid = [p for p in points if p['state'] == 'valid']
        worst = min(valid, key=lambda p: (p['delta'], p['id']), default=None)
        checks = [c for c in layer.get('must_checks', [])
                  if (c['contract_id'], c['metric']) == (node, rule['check'])]
        ck = checks[0] if len(checks) == 1 else {}
        complete = bool(points and len(valid) == len(points) and set(cases) == set(rule['conditions']))
        status = execution_status(layer, ck, coverage) if ck else '検査記録なし・対応未確認'
        reasons = [b for b in blockers if b.startswith(rid + ': ')]
        inconsistent_count = complete and status in ('未実行', '一部実行')
        if (not frozen or not files or group(rule) in conflicted or node in mismatched
                or status == '検査記録が不整合'):
            status = '検査記録が不整合'
        elif node in stale:
            status = '失効'
        elif not qualified:
            status = '検証器認定未確認'
        else:
            status = _result_status(status, reasons, points, cases.keys() - rule['conditions'].keys(), worst)
        usable = status not in ('検査記録が不整合', '失効', '検証器認定未確認', '独立検証未確認')
        passed = complete and worst is not None and worst['delta'] >= 0 and status == '検査合格'
        results[rid] = dict(rule=rule, limit=_limit(rule), points=points, worst=worst, complete=complete,
                            count_mismatch=inconsistent_count, bound=bool(files) and frozen, usable=usable, valid=len(valid) if usable else 0,
                            passed=passed, ci=ck.get('ci_ref'), status=status)
    return results


def margin_label(row, p):
    if p['delta'] == 0 and row['rule']['direction'] in ('min', 'max', 'range') and 'mc' not in row['rule']:
        return p['margin'] + ' · ' + tr('measure.no_margin')
    return p['margin']


def _match_1d(keys, labels):
    """Return a label->index bijection for exact or collision-free case-folded matching."""
    if len(keys) != len(labels):
        return None
    if len(set(keys)) == len(keys) and set(keys) == set(labels):
        return {k: idx for idx, k in enumerate(keys)}
    folded_keys = [k.casefold() for k in keys]
    folded_labels = [lbl.casefold() for lbl in labels]
    if (len(set(folded_keys)) == len(keys) and len(set(folded_labels)) == len(labels)
            and set(folded_keys) == set(folded_labels)):
        by_fold = {fk: idx for idx, fk in enumerate(folded_keys)}
        return {lbl: by_fold[lbl.casefold()] for lbl in labels}
    return None


def _typed_key(val):
    return (type(val).__qualname__, val)


def _typed_eq(a, b):
    return type(a) is type(b) and a == b


def _same_sweep(points, worst, axis, plot):
    # Check 2D (trace_axis, x_axis) grids BEFORE 1D ID/alias shortcuts so exact IDs cannot bypass x_axis mismatch (P2-01).
    # Never collapse repeated temperatures, subset sweeps, mismatched x_axis grids, or case-colliding IDs.
    if not points:
        return False
    ids = [p['id'] for p in points]
    spec = plot['spec']
    labels = spec['conditions']

    x_axis = spec.get('x_axis')
    x_points = spec.get('x_points')
    has_2d_spec = isinstance(x_axis, str) and bool(x_axis) and isinstance(x_points, list) and bool(x_points)
    x_in_contract = has_2d_spec and any(isinstance(p.get('point'), dict) and x_axis in p['point'] for p in points)
    if (has_2d_spec
            and 'x' in plot and len(points) == len(labels) * len(x_points)
            and all(isinstance(p.get('point'), dict) and x_axis in p['point'] for p in points)
            and all(set(p['point']) == set(points[0]['point']) for p in points)):
        c_axis = None
        if axis != x_axis and axis in points[0]['point']:
            c_axis = axis
        else:
            rem = set(points[0]['point']) - {x_axis}
            if len(rem) == 1:
                c_axis = next(iter(rem))
            elif rem:
                varying = [k for k in sorted(rem) if len({_typed_key(p['point'][k]) for p in points}) > 1]
                if len(varying) == 1:
                    c_axis = varying[0]
        if c_axis is not None:
            other_axes = set(points[0]['point']) - {c_axis, x_axis}
            if all(_typed_eq(p['point'].get(k), points[0]['point'].get(k)) for p in points for k in other_axes):
                raw_c = {str(p['point'][c_axis]) for p in points}
                if (len({s.casefold() for s in raw_c}) == len(raw_c)
                        and len({lbl.casefold() for lbl in labels}) == len(labels)):
                    try:
                        by_coord = {
                            (str(p['point'][c_axis]).casefold(), plot_number(p['point'][x_axis])): p
                            for p in points
                        }
                        expected_coords = {
                            (lbl.casefold(), plot_number(xp))
                            for lbl in labels
                            for xp in x_points
                        }
                        target_coord = (str(plot['condition']).casefold(), plot_number(plot['x']))
                    except ValueError:
                        return False
                    if len(by_coord) == len(points) and set(by_coord) == expected_coords:
                        matched = by_coord.get(target_coord)
                        return matched is not None and matched['scaled'] == worst['scaled']

    if x_in_contract:
        return False

    mapping = _match_1d(ids, labels)
    if mapping is not None:
        idx = mapping.get(plot['condition'])
        return idx is not None and points[idx]['scaled'] == worst['scaled']

    alias_axis = None
    if all(isinstance(p.get('point'), dict) and axis in p['point'] for p in points):
        alias_axis = axis
    elif (all(isinstance(p.get('point'), dict) and len(p['point']) == 1 for p in points)
          and len({next(iter(p['point'])) for p in points}) == 1):
        alias_axis = next(iter(points[0]['point']))
    if alias_axis is not None:
        names = [str(p['point'][alias_axis]) for p in points]
        mapping = _match_1d(names, labels)
        if mapping is not None:
            idx = mapping.get(plot['condition'])
            return idx is not None and points[idx]['scaled'] == worst['scaled']
    return False


def display_scorecard(layer, specs, coverage=()):
    """Add verified electrical rows after the official graph and decisions are finalized."""
    rows = []
    series = []
    for rid, row in contract_results(layer, coverage).items():
        rule = row['rule']
        p = row['worst']
        if (not p or not row['usable'] or 'mc' in rule
                or rule['direction'] not in ('min', 'max', 'range')):
            continue
        value = str(Decimal(p['scaled']) / rule['scale'])
        bound = rule['limit_scaled']
        direction = rule['direction']
        if direction == 'range':
            low = rule.get('min_scaled', bound)
            direction = 'min' if p['scaled'] - low == p['delta'] else 'max'
            bound = low if direction == 'min' else rule['max_scaled']
        limit = str(Decimal(bound) / Decimal(rule['scale']))
        axis = rule.get('corner_axis', 'corner')
        corner = str(p['point'].get(axis, p['id']))
        if row['complete']:
            series.append(((rule['node'], rule['check'], rule['metric'], rule['unit'], direction,
                            Decimal(limit), Decimal(value)), row['points'], p, axis))
        tone = 'fail' if p['delta'] < 0 else 'warn' if not row['passed'] or not p['delta'] else 'pass'
        note = '' if row['complete'] else ' · ' + tr('measure.partial')
        if row['complete'] and not row['passed'] and p['delta'] >= 0:
            note = ' · ' + tr('review.pending')
        rows.append(dict(name=rid + ' · ' + rule['metric'], block=rule['node'], unit=rule['unit'],
                         limit=limit, measured=value, direction=direction,
                         corner=p['id'] if corner == p['id'] else p['id'] + ' · ' + corner,
                         spec_tier='hard', status='FAIL' if tone == 'fail' else 'PASS' if row['passed'] else 'PENDING',
                         margin_text=margin_label(row, p) + note, tone=tone, at_limit=p['delta'] == 0,
                         display_limit=row['limit'], display_value=p['value']))
    if not rows:
        return specs
    plots = [p for p in layer['review_evidence'].get('plots', []) if p['status'] != 'missing']
    base = len(specs) - len(plots)
    for spec, plot in zip(specs[base:], plots):
        cfg = plot['spec']
        key = (cfg['node'], cfg['check'], cfg['metric'], cfg['unit'], cfg['direction'],
               Decimal(str(cfg['limit'])), Decimal(str(plot['worst'])))
        if not cfg['required'] or sum(_same_sweep(pts, worst, axis, plot)
                                      for k, pts, worst, axis in series if k == key) != 1:
            rows.append(spec)
    return sorted(rows + specs[:base], key=lambda r: {'fail': 0, 'warn': 1}.get(r.get('tone'), 2))


def traced_results(results, sid, check, corner, links, key, state):
    """An HG1 requirement may map to several rules or several conditions within a corner."""
    for rid, row in results.items():
        rule = row['rule']
        if rule.get('requirement_id', rid) != sid:
            continue
        if (rule['node'], rule['check']) != (check['contract_id'], check['metric']):
            continue
        relevant = [x for x in links if (x['metric'], x['unit']) == (rule['metric'], rule['unit'])]
        if not row['usable'] or row['status'] not in ('検査合格', '検査未達'):
            yield dict(key=key, status=row['status'], plots=relevant)
            continue
        points = [p for p in row['points'] if not corner
                  or p['point'].get(rule.get('corner_axis', 'corner')) == corner]
        verified = [p for p in points if p['state'] == 'valid']
        if not points or len(verified) != len(points) or not (corner or row['complete']):
            yield dict(key=key, status='一部実行' if verified else '指定条件の実行は未確認', plots=relevant)
            continue
        p = min(verified, key=lambda q: (q['delta'], q['id']))
        yield dict(key=key, status='検査未達' if p['delta'] < 0 else state, plots=relevant,
                   value=p['value'], condition=rid + ' · ' + p['id'], ci=row['ci'],
                   limit=row['limit'], margin=margin_label(row, p))


def requirement_outcomes(results):
    grouped: dict[str, list[dict]] = {}
    for rid, row in results.items():
        grouped.setdefault(row['rule'].get('requirement_id', rid), []).append(row)
    for rows in grouped.values():
        if all(r['passed'] for r in rows):
            yield 'ok'
        elif any(r['usable'] and r['worst'] and r['worst']['delta'] < 0 for r in rows):
            yield 'fail'
        elif any(r['status'] == '失効' for r in rows):
            yield 'stale'
        else:
            yield 'pending'


def coverage_availability(results):
    # A contradictory binding does not say which of the recorded points was run.
    if any(not r['bound'] or r.get('count_mismatch') for r in results.values()):
        return False, False, False
    if any(r['status'] == '検査記録が不整合' for r in results.values()):
        known = all(p['state'] != 'unmatched' for r in results.values() for p in r['points'])
        return known, False, False
    return True, True, True


def coverage_counts(results):
    """Count each frozen check/point and each metric/point once, even with paired limits."""
    checks: dict[tuple, list[bool]] = {}
    metrics: dict[tuple, list[bool]] = {}
    for row in results.values():
        rule = row['rule']
        for p in row['points']:
            key = (rule['node'], rule['check'], p['id'], digest(p['point']))
            checks.setdefault(key, []).append(p['state'] in ('valid', 'invalid'))
            measure = (*key, digest({k: rule.get(k) for k in
                                     ('metric', 'unit', 'calculation', 'window', 'stimulus', 'mode')}))
            metrics.setdefault(measure, []).append(row['usable'] and p['state'] == 'valid')
    outcomes = list(requirement_outcomes(results))
    return [(sum(all(v) for v in group.values()), len(group)) for group in (checks, metrics)] + [
        (outcomes.count('ok'), len(outcomes))]
