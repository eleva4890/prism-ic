"""Separate immutable per-run evidence from cross-run numerical repeatability."""
from .canonical import canonical, digest, hex_digest
from .design_contract import _margin, condition_values
from .pex_netlist import PEX_DIAGNOSTICS_SCHEMA, compare_pex_inspections, is_spice_pex_filename
from .review_plots import _SCALE, _evaluate, assess_plots, number


def _strict_lvs_passed(value) -> bool:
    """Require the exact canonical passing LVS verdict `PASS` (P2-03)."""
    return isinstance(value, str) and value.strip() == 'PASS'


def _is_safe_rel_spice(pex_rel: str) -> bool:
    if not isinstance(pex_rel, str) or not pex_rel or pex_rel.startswith('/') or '\\' in pex_rel:
        return False
    parts = pex_rel.split('/')
    if any(not p or p in ('.', '..') for p in parts):
        return False
    return is_spice_pex_filename(pex_rel)


def _tree(value):
    if isinstance(value, dict):
        return {k: _tree(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_tree(v) for v in value]
    return value


def _is_hex64(value):
    if not isinstance(value, str) or value == 'MISSING':
        return False
    try:
        hex_digest(value, 'digest')
    except ValueError:
        return False
    return True


def _reading(rule, old, new, tol):
    if 'mc' in rule or rule['direction'] in ('enum', 'eq') or not tol:
        return
    a, b = old['value'], new['value']
    if (type(a) is not int or type(b) is not int or type(tol) is not int
            or abs(b - a) > tol or (_margin(rule, a) < 0) != (_margin(rule, b) < 0)):
        raise ValueError('measurement tolerance exceeded or pass/fail changed')
    new['value'] = a


def _reconcile_archive_file(a, b, node, name, orig_shas):
    first = a['archive']['nodes'][node]['files'][name]
    second = b['archive']['nodes'][node]['files'][name]
    if first.get('relpath') != f'{node}/{name}' or second.get('relpath') != f'{node}/{name}':
        raise ValueError('invalid comparison file path')
    key = (node, name)
    if key in orig_shas:
        return orig_shas[key]
    orig_right_sha = second['sha256']
    for closure in b['documents'][node].get('closures', []):
        if closure.get('evidence') == name:
            if closure.get('sha256') != orig_right_sha:
                raise ValueError('obligation evidence hash mismatch')
            closure['sha256'] = first['sha256']
    b['archive']['nodes'][node]['total_bytes'] += first['bytes'] - second['bytes']
    second.update(bytes=first['bytes'], sha256=first['sha256'])
    orig_shas[key] = orig_right_sha
    return orig_right_sha


def _compare_vector(a, b, rule, old, new, orig_shas):
    # Bytes may differ only if both file digests can be reconstructed in full.
    node, name = rule['node'], rule['evidence']
    if not name.endswith('.values.json') or rule.get('mode') != 'deterministic':
        raise ValueError('invalid comparison file type')
    first, second = (z['archive']['nodes'][node] for z in (a, b))
    for entry, rows in ((first, old), (second, new)):
        meta = entry['files'][name]
        data = condition_values(rule, rows)
        sha = digest(data)
        if (meta['relpath'] != f'{node}/{name}' or meta['sha256'] != sha or meta['bytes'] != len(canonical(data))
                or any(row['sha256'] != sha or row['file'] != name for row in rows.values())):
            raise ValueError('raw value mismatch')
    left_meta = first['files'][name]
    orig_right_sha = _reconcile_archive_file(a, b, node, name, orig_shas)
    for row in new.values():
        secondary = row.get('independent', {})
        if secondary.get('file') == name:
            if secondary.get('sha256') != orig_right_sha:
                raise ValueError('independent evidence hash mismatch')
            secondary['sha256'] = left_meta['sha256']
    for row in new.values():
        row['sha256'] = left_meta['sha256']


def _compare_independent_files(a, b, rule, old, new, tol, orig_shas):
    if 'mc' in rule or rule['direction'] in ('enum', 'eq') or 'independent_method' not in rule:
        return
    old_cids = {cid for cid in rule['conditions'] if 'independent' in old[cid]}
    new_cids = {cid for cid in rule['conditions'] if 'independent' in new[cid]}
    if old_cids != new_cids:
        raise ValueError('independent verification condition set mismatch')
    node = rule['node']
    first_files = a['archive']['nodes'][node]['files']
    second_files = b['archive']['nodes'][node]['files']
    in_name = rule.get('independent_input')
    vec_sha = digest(condition_values(rule, new)) if rule.get('evidence_format') == 'condition-values/v1' else None
    for cid in sorted(old_cids):
        old_ind = old[cid]['independent']
        new_ind = new[cid]['independent']
        if (old_ind.get('valid') is not True or new_ind.get('valid') is not True
                or old_ind.get('method') != new_ind.get('method')
                or old_ind.get('command') != new_ind.get('command')
                or old_ind.get('contract_sha256') != new_ind.get('contract_sha256')
                or canonical(old_ind.get('point')) != canonical(new_ind.get('point'))
                or old_ind.get('file') != new_ind.get('file')
                or old_ind.get('file') == 'prism_review.json'):
            raise ValueError('independent verification metadata mismatch')
        # Check internal primary-vs-independent agreement on right BEFORE value normalization.
        if (type(new_ind.get('value')) is not int or type(new[cid].get('value')) is not int
                or abs(new_ind['value'] - new[cid]['value']) > tol):
            raise ValueError('fresh independent result disagrees with fresh primary reading')
        if in_name:
            if in_name == 'prism_review.json' or in_name not in first_files or in_name not in second_files:
                raise ValueError('missing independent_input archive entry')
            orig_in_sha = orig_shas.get((node, in_name), second_files[in_name]['sha256'])
            if first_files[in_name]['sha256'] != old_ind.get('input_sha256'):
                raise ValueError('initial independent_input hash mismatch')
            if orig_in_sha != new_ind.get('input_sha256'):
                raise ValueError('fresh independent_input hash mismatch')
            if vec_sha is not None and orig_in_sha == vec_sha:
                raise ValueError('independent_input cannot be a copy of computed values')
            prim_file = rule['evidence']
            if prim_file in second_files:
                orig_prim_sha = orig_shas.get((node, prim_file), second_files[prim_file]['sha256'])
                if orig_in_sha == orig_prim_sha:
                    raise ValueError('independent_input cannot be a copy of primary evidence')
            _reconcile_archive_file(a, b, node, in_name, orig_shas)
            new_ind['input_sha256'] = first_files[in_name]['sha256']
        ind_file = new_ind['file']
        if ind_file != rule['evidence']:
            if ind_file not in first_files or ind_file not in second_files:
                raise ValueError('missing independent evidence archive entry')
            orig_ind_sha = orig_shas.get((node, ind_file), second_files[ind_file]['sha256'])
            if first_files[ind_file]['sha256'] != old_ind.get('sha256'):
                raise ValueError('initial independent evidence hash mismatch')
            if orig_ind_sha != new_ind.get('sha256'):
                raise ValueError('fresh independent evidence hash mismatch')
            _reconcile_archive_file(a, b, node, ind_file, orig_shas)
            new_ind['sha256'] = first_files[ind_file]['sha256']


def _compare_plots(a, b, tolerances):
    if not any(k in d for d in (a, b) for k in ('signoff_plot_plan', 'plots')):
        return
    if canonical(a.get('signoff_plot_plan')) != canonical(b.get('signoff_plot_plan')):
        raise ValueError('signoff_plot_plan mismatch')
    for doc in (a, b):
        plan = doc.get('signoff_plot_plan')
        if plan:
            if digest(plan) != doc.get('signoff_plot_plan_sha256'):
                raise ValueError('plot plan digest mismatch')
        if canonical(assess_plots(plan or {}, doc['documents'])) != canonical(doc.get('plots', [])):
            raise ValueError('review plot and measurement mismatch')
    plan = a.get('signoff_plot_plan') or {}
    reqs = (a.get('design_contract') or {}).get('requirements') or {}
    for spec in plan.get('plots', []):
        tol = tolerances.get(f"{spec['node']}.{spec['metric']}", 0)
        if type(tol) is not int or tol <= 0:
            continue
        node, pid = spec['node'], spec['id']
        rec_a = ((a['documents'].get(node) or {}).get('plots') or {}).get(pid)
        rec_b = ((b['documents'].get(node) or {}).get('plots') or {}).get(pid)
        if not spec.get('required', True) and rec_a is None and rec_b is None:
            continue
        if (rec_a is None) != (rec_b is None):
            raise ValueError(f'plot {pid} missing on one run')
        eval_a = _evaluate(spec, rec_a)
        eval_b = _evaluate(spec, rec_b)
        assert isinstance(rec_a, dict) and isinstance(rec_b, dict)
        if eval_a['status'] != eval_b['status']:
            raise ValueError(f'plot {pid} pass/fail status changed')
        scales = {
            r['scale'] for r in reqs.values()
            if (r.get('node') == node and r.get('metric') == spec['metric']
                and r.get('unit') == spec['unit'] and r.get('mode') == 'deterministic'
                and r.get('direction') not in ('enum', 'eq'))
        }
        if not scales:
            raise ValueError(f'plot {pid} has nonzero tolerance without a unit-matched deterministic requirement')
        low = spec['direction'] == 'min'
        limit = number(spec['limit'])
        xs, ys = (list(map(number, spec[ax + '_range'])) for ax in ('x', 'y'))
        for cond in spec['conditions']:
            pts_a = rec_a['traces'][cond]
            pts_b = rec_b['traces'][cond]
            if len(pts_a) != len(pts_b):
                raise ValueError(f'plot {pid} trace length mismatch on {cond}')
            for pt_a, pt_b in zip(pts_a, pts_b):
                x_a, y_a = map(number, pt_a)
                x_b, y_b = map(number, pt_b)
                if x_a != x_b:
                    raise ValueError(f'plot {pid} x grid mismatch on {cond}')
                if ((y_a < limit) != (y_b < limit)) if low else ((y_a > limit) != (y_b > limit)):
                    raise ValueError(f'plot {pid} point flipped across limit on {cond}')
                out_a = not (xs[0] <= x_a <= xs[1] and ys[0] <= y_a <= ys[1])
                out_b = not (xs[0] <= x_b <= xs[1] and ys[0] <= y_b <= ys[1])
                if out_a != out_b:
                    raise ValueError(f'plot {pid} viewport outside status changed on {cond}')
                if any(abs(y_b - y_a) * scale > tol * _SCALE for scale in scales):
                    raise ValueError(f'plot {pid} measurement tolerance exceeded on {cond}')
        rec_b['traces'] = _tree(rec_a['traces'])
    b['plots'] = assess_plots(b.get('signoff_plot_plan') or {}, b['documents'])


def _pex_target(left, right):
    left_arts = left.get('tapeout_artifacts') or {}
    right_arts = right.get('tapeout_artifacts') or {}
    gds_l, gds_r = left_arts.get('final_gds_sha256'), right_arts.get('final_gds_sha256')
    net_l, net_r = left_arts.get('extracted_netlist_sha256'), right_arts.get('extracted_netlist_sha256')
    if not (_is_hex64(gds_l) and _is_hex64(gds_r) and gds_l == gds_r):
        return None
    if not (_is_hex64(net_l) and _is_hex64(net_r)):
        return None
    if net_l == gds_l or net_r == gds_r:
        return None
    left_ev = left.get('review_evidence') or {}
    right_ev = right.get('review_evidence') or {}
    left_diag = left_ev.get('pex_diagnostics')
    right_diag = right_ev.get('pex_diagnostics')
    if not isinstance(left_diag, dict) or not isinstance(right_diag, dict):
        return None
    pex_node = left_diag.get('node')
    relpath = left_diag.get('relpath')
    if (not pex_node or not relpath or right_diag.get('node') != pex_node
            or right_diag.get('relpath') != relpath):
        return None
    prefix = f'{pex_node}/'
    if not relpath.startswith(prefix):
        return None
    pex_rel = relpath[len(prefix):]
    if not _is_safe_rel_spice(pex_rel):
        return None
    for layer in (left, right):
        rows = [r for r in (layer.get('nodes') or []) if isinstance(r, dict) and r.get('id') == pex_node]
        if len(rows) != 1 or not _strict_lvs_passed(rows[0].get('lvs')):
            return None
    if not compare_pex_inspections(left_diag, right_diag)['ok']:
        return None
    left_meta = (((left_ev.get('archive') or {}).get('nodes') or {}).get(pex_node) or {}).get('files', {}).get(pex_rel)
    right_meta = (((right_ev.get('archive') or {}).get('nodes') or {}).get(pex_node) or {}).get('files', {}).get(pex_rel)
    if (not isinstance(left_meta, dict) or not isinstance(right_meta, dict)
            or left_meta.get('relpath') != relpath or right_meta.get('relpath') != relpath
            or left_meta.get('sha256') != net_l or right_meta.get('sha256') != net_r):
        return None
    return pex_node, pex_rel


def is_equivalent_layer0_pex(left, right):
    """Return True only when two Layer-0 records prove exact SPICE PEX equivalence on the same GDS with passing LVS."""
    return _pex_target(left, right) is not None


def _assert_independent_input_distinct(a, b, rule, old, new, orig_shas):
    """Reject independent_input aliasing primary evidence regardless of measurement_tolerances (P1-09)."""
    if 'independent_method' not in rule or 'independent_input' not in rule:
        return
    node = rule['node']
    in_name = rule['independent_input']
    prim_name = rule['evidence']
    if in_name == 'prism_review.json' or in_name == prim_name:
        raise ValueError('independent_input cannot alias primary evidence or prism_review.json')
    for label, doc, rows, use_orig in (('left', a, old, False), ('right', b, new, True)):
        files = ((doc.get('archive') or {}).get('nodes') or {}).get(node, {}).get('files') or {}
        if in_name not in files or prim_name not in files:
            raise ValueError(f'{label}: missing independent_input or primary evidence archive entry')
        in_sha = orig_shas.get((node, in_name), files[in_name]['sha256']) if use_orig else files[in_name]['sha256']
        prim_sha = orig_shas.get((node, prim_name), files[prim_name]['sha256']) if use_orig else files[prim_name]['sha256']
        if in_sha == prim_sha:
            raise ValueError(f'{label}: independent_input cannot be a copy of primary evidence')
        if rule.get('evidence_format') == 'condition-values/v1':
            vec_sha = digest(condition_values(rule, rows))
            if in_sha == vec_sha:
                raise ValueError(f'{label}: independent_input cannot be a copy of computed values')
        for cid, row in rows.items():
            if not isinstance(row, dict) or 'independent' not in row:
                continue
            ind = row['independent']
            if not isinstance(ind, dict) or ind.get('input_sha256') != in_sha:
                raise ValueError(f'{label}: {cid} independent_input hash mismatch')


def _assert_pex_diag_safe(diag, label: str) -> None:
    if (not isinstance(diag, dict) or diag.get('schema') != PEX_DIAGNOSTICS_SCHEMA
            or diag.get('ok') is not True or diag.get('parse_errors')
            or diag.get('isomorphism_certified', True) is not True):
        raise ValueError(f'PEX syntax/safety check failed for {label}')


def _reconcile_equivalent_pex(left, right, a, b, orig_shas):
    left_arts = left.get('tapeout_artifacts') or {}
    right_arts = right.get('tapeout_artifacts') or {}
    left_diag = a.get('pex_diagnostics')
    right_diag = b.get('pex_diagnostics')
    # P1-08: Adopted SPICE syntax safety is mandatory regardless of SHA equality or optional pex_policy.
    for label, layer, doc, diag in (('left', left, a, left_diag), ('right', right, b, right_diag)):
        net_sha = (layer.get('tapeout_artifacts') or {}).get('extracted_netlist_sha256')
        has_spice = False
        if _is_hex64(net_sha):
            for _nid, nentry in ((doc.get('archive') or {}).get('nodes') or {}).items():
                for rel, meta in ((nentry or {}).get('files') or {}).items():
                    if isinstance(meta, dict) and meta.get('sha256') == net_sha and is_spice_pex_filename(rel):
                        has_spice = True
                        break
                if has_spice:
                    break
        if has_spice or diag is not None:
            _assert_pex_diag_safe(diag, f'{label} adopted SPICE netlist')

    if left_arts.get('extracted_netlist_sha256') != right_arts.get('extracted_netlist_sha256'):
        target = _pex_target(left, right)
        if target is None:
            raise ValueError('extracted netlist differs electrically or lacks verified GDS/LVS provenance')
        pex_node, pex_rel = target
        _reconcile_archive_file(a, b, pex_node, pex_rel, orig_shas)
    # If pex_policy specifies a SPICE reference_netlist, validate syntax unconditionally and reconcile only on exact equivalence.
    ref_name = ((a.get('design_contract') or {}).get('pex_policy') or {}).get('reference_netlist')
    if ref_name and isinstance(left_diag, dict) and isinstance(right_diag, dict):
        pex_node = left_diag.get('node')
        if pex_node and right_diag.get('node') == pex_node:
            l_ref = left_diag.get('reference_diagnostics')
            r_ref = right_diag.get('reference_diagnostics')
            _assert_pex_diag_safe(l_ref, f'left reference_netlist {ref_name}')
            _assert_pex_diag_safe(r_ref, f'right reference_netlist {ref_name}')
            l_files = ((a.get('archive') or {}).get('nodes') or {}).get(pex_node, {}).get('files', {})
            r_files = ((b.get('archive') or {}).get('nodes') or {}).get(pex_node, {}).get('files', {})
            orig_ref_sha_r = orig_shas.get((pex_node, ref_name), r_files[ref_name]['sha256']) if ref_name in r_files else None
            if ref_name in l_files and ref_name in r_files and l_files[ref_name]['sha256'] != orig_ref_sha_r:
                gds_l, gds_r = left_arts.get('final_gds_sha256'), right_arts.get('final_gds_sha256')
                lvs_ok = all(
                    len(rows) == 1 and _strict_lvs_passed(rows[0].get('lvs'))
                    for rows in (
                        [r for r in (layer.get('nodes') or []) if isinstance(r, dict) and r.get('id') == pex_node]
                        for layer in (left, right)
                    )
                )
                if (not _is_safe_rel_spice(ref_name)
                        or not (_is_hex64(gds_l) and _is_hex64(gds_r) and gds_l == gds_r)
                        or not lvs_ok
                        or l_files[ref_name].get('sha256') == gds_l
                        or orig_ref_sha_r == gds_r
                        or l_files[ref_name].get('relpath') != f'{pex_node}/{ref_name}'
                        or r_files[ref_name].get('relpath') != f'{pex_node}/{ref_name}'
                        or not isinstance(l_ref, dict) or not isinstance(r_ref, dict)
                        or l_ref.get('relpath') != f'{pex_node}/{ref_name}'
                        or r_ref.get('relpath') != f'{pex_node}/{ref_name}'
                        or not compare_pex_inspections(l_ref, r_ref)['ok']):
                    raise ValueError('reference_netlist differs electrically or lacks verified GDS/LVS provenance')
                if r_files[ref_name]['sha256'] != l_files[ref_name]['sha256']:
                    _reconcile_archive_file(a, b, pex_node, ref_name, orig_shas)


def compare_review(left, right, tolerances):
    """Only known numeric fields may move. Compare every other field including raw hashes."""
    a, b = (_tree(x['review_evidence']) for x in (left, right))
    for doc, layer in ((a, left), (b, right)):
        if not doc.get('archive') or digest(doc['archive']) != layer.get('artifact_manifest_sha256'):
            raise ValueError('review evidence archive does not match its manifest')
    if 'design_contract_sha256' in a or 'design_contract_sha256' in b:
        for doc in (a, b):
            if digest(doc['design_contract']) != doc.get('design_contract_sha256'):
                raise ValueError('review design contract digest mismatch')
    orig_shas: dict[tuple[str, str], str] = {}
    for rid, rule in a['design_contract']['requirements'].items():
        node = rule['node']
        old, new = (x['documents'][node]['requirements'][rid] for x in (a, b))
        # P1-09: Independent input separation applies even when measurement_tolerances is absent or 0.
        _assert_independent_input_distinct(a, b, rule, old, new, orig_shas)
        tol = tolerances.get(node + '.' + rule['metric'], 0)
        if not tol:
            continue
        if rule.get('evidence_format') == 'condition-values/v1':
            _compare_vector(a, b, rule, old, new, orig_shas)
        _compare_independent_files(a, b, rule, old, new, tol, orig_shas)
        for cid in rule['conditions']:
            _reading(rule, old[cid], new[cid], tol)
            if 'independent' in old[cid]:
                _reading(rule, old[cid]['independent'], new[cid]['independent'], tol)
    _compare_plots(a, b, tolerances)
    _reconcile_equivalent_pex(left, right, a, b, orig_shas)
    for node, doc in a['documents'].items():
        if digest(doc) != digest(b['documents'].get(node)):
            raise ValueError('measurement context or discrete result changed')
        x, y = (z['archive']['nodes'][node] for z in (a, b))
        first, second = (z['files']['prism_review.json'] for z in (x, y))
        if first['relpath'] != f'{node}/prism_review.json':
            raise ValueError('invalid review path')
        # Both originals were rehashed by Runtime. Do not ignore any other file.
        y['total_bytes'] += first['bytes'] - second['bytes']
        second.update(sha256=first['sha256'], bytes=first['bytes'])
    if digest(a) != digest(b):
        raise ValueError('fresh review evidence differs outside declared measurements')
