"""Read-only projection of the Layer 0 archive. Never feeds the approval graph."""
from decimal import Decimal

from prism_core.canonical import digest, hex_digest
from prism_core.design_contract import _margin, condition_values, statistics
from prism_core.obligations import document_matches
from .i18n import tr


def manifest_layer(manifest):
    # Build a temporary view. These two identifiers live outside layer0_ci in a signed dossier.
    return dict(manifest['layer0_ci'], worktree_ref=manifest.get('worktree_ref'),
                parent_hg1=manifest.get('parent_hg1'))


def _amount(rule, number):
    return (str(Decimal(number) / Decimal(rule['scale'])) + ' ' + rule['unit']).strip()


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
            or digest(record.get('point')) != digest(point) or record.get('file') != rule['evidence']):
        return 'unmatched', None, '—', '—'
    if record.get('valid') is not True:
        return 'invalid', None, '—', '—'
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


def contract_results(layer, coverage=()):
    """Keep partial measurements visible. A missing case cannot make a specification pass."""
    ev = (layer or {}).get('review_evidence') or {}
    contract = ev.get('design_contract') or {}
    results, bound = {}, {}
    blockers = (layer or {}).get('hard_blockers', [])
    unavailable = any(b.startswith(('design_contract: ', 'frozen design contract or obligations changed'))
                      for b in blockers)
    conflicted = {r['node'] for name, r in contract.get('requirements', {}).items()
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
                               margin=margin, source=source))
        valid = [p for p in points if p['state'] == 'valid']
        worst = min(valid, key=lambda p: (p['delta'], p['id']), default=None)
        checks = [c for c in layer.get('must_checks', [])
                  if (c['contract_id'], c['metric']) == (node, rule['check'])]
        ck = checks[0] if len(checks) == 1 else {}
        complete = bool(points and len(valid) == len(points) and set(cases) == set(rule['conditions']))
        status = execution_status(layer, ck, coverage) if ck else '検査記録なし・対応未確認'
        if unavailable or node in conflicted or any(b.startswith(rid + ': ') for b in blockers):
            status = '検査記録が不整合'
        passed = complete and worst is not None and worst['delta'] >= 0 and status == '検査合格'
        results[rid] = dict(rule=rule, limit=_limit(rule), points=points, worst=worst, complete=complete,
                            bound=bool(files), valid=len(valid), passed=passed, ci=ck.get('ci_ref'), status=status)
    return results


def margin_label(row, p):
    if p['delta'] == 0 and row['rule']['direction'] in ('min', 'max', 'range') and 'mc' not in row['rule']:
        return p['margin'] + ' · ' + tr('measure.no_margin')
    return p['margin']


def display_scorecard(layer, specs, coverage=()):
    """Add verified electrical rows after the official graph and decisions are finalized."""
    rows = []
    series = set()
    for rid, row in contract_results(layer, coverage).items():
        rule = row['rule']
        p = row['worst']
        if (not row['complete'] or 'mc' in rule
                or (row['status'] not in ('検査合格', '検査未達') and p['delta'] >= 0)
                or rule['direction'] not in ('min', 'max', 'range')):
            continue
        value = p['value'].removesuffix(' ' + rule['unit'])
        bound = rule['limit_scaled']
        direction = rule['direction']
        if direction == 'range':
            low = rule.get('min_scaled', bound)
            direction = 'min' if Decimal(value) * rule['scale'] - low == p['delta'] else 'max'
            bound = low if direction == 'min' else rule['max_scaled']
        limit = str(Decimal(bound) / Decimal(rule['scale']))
        axis = rule.get('corner_axis', 'corner')
        corners = tuple(sorted(str(q['point'].get(axis, q['id'])) for q in row['points']))
        corner = str(p['point'].get(axis, p['id']))
        series.add((corners, corner, rule['node'], rule['check'], rule['metric'], rule['unit'], direction,
                    Decimal(limit), Decimal(value)))
        tone = 'fail' if not row['passed'] else 'warn' if not p['delta'] else 'pass'
        rows.append(dict(name=rid + ' · ' + rule['metric'], block=rule['node'], unit=rule['unit'],
                         limit=limit, measured=value, direction=direction,
                         corner=p['id'] if corner == p['id'] else p['id'] + ' · ' + corner,
                         spec_tier='hard', status='FAIL' if tone == 'fail' else 'PASS',
                         margin_text=margin_label(row, p), tone=tone,
                         display_limit=row['limit'], display_value=p['value']))
    if not rows:
        return specs
    plots = [p for p in layer['review_evidence'].get('plots', []) if p['status'] != 'missing']
    base = len(specs) - len(plots)
    for spec, plot in zip(specs[base:], plots):
        cfg = plot['spec']
        key = (tuple(sorted(cfg['conditions'])), plot['condition'], cfg['node'], cfg['check'], cfg['metric'], cfg['unit'], cfg['direction'],
               Decimal(str(cfg['limit'])), Decimal(str(plot['worst'])))
        if not cfg['required'] or key not in series:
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
        if row['status'] not in ('検査合格', '検査未達'):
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


def coverage_counts(results):
    """Count each frozen check/point and each metric/point once, even with paired limits."""
    checks: dict[tuple, list[bool]] = {}
    metrics: dict[tuple, list[bool]] = {}
    requirements: dict[str, list[bool]] = {}
    for rid, row in results.items():
        rule = row['rule']
        requirements.setdefault(rule.get('requirement_id', rid), []).append(row['passed'])
        for p in row['points']:
            key = (rule['node'], rule['check'], p['id'], digest(p['point']))
            checks.setdefault(key, []).append(p['state'] in ('valid', 'invalid'))
            measure = (*key, digest({k: rule.get(k) for k in
                                     ('metric', 'unit', 'scale', 'calculation', 'window', 'stimulus', 'mode')}))
            metrics.setdefault(measure, []).append(p['state'] == 'valid')
    return [(sum(all(v) for v in group.values()), len(group)) for group in (checks, metrics, requirements)]
