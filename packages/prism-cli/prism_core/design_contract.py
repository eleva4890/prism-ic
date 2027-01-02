"""Design Contract Freeze Review. Pure comparisons on explicitly selected engineering claims."""
from math import prod
from typing import Any

from .analysis import text
from .canonical import digest, fields, hex_digest
from .obligations import (
    NON_NUMERIC_OBLIGATION_KINDS,
    archive_matches,
    canonical_observation_window,
    document_matches,
    measured_file,
    measurement_window_consistent,
    normalize_evidence_ref,
    observation_window_matches,
    requirement_margin,
    requirement_mc_margin,
    sibling_check_counts,
    validate_observation_window,
)
from .review_facts import gates


def accounting_signers(plan):
    """Shared mode is opt-in and frozen. Neither UID ever reads the other UID's key."""
    dist = plan['design_contract']['distribution']
    if 'accounting_signers' not in dist:
        return ()
    names = dist['accounting_signers']
    if not isinstance(names, list) or not names or dist.get('signer_sha256') in names:
        raise ValueError('use dedicated Epoch accounting public keys')
    return tuple(hex_digest(s, 'accounting signer') for s in names)


def distribution_anchor(plan, repository=None):
    config = plan['design_contract'].get('distribution', {})
    if not isinstance(config, dict):
        raise ValueError('invalid design_contract.distribution')
    repo = config.get('repository_id')
    if type(repo) is not int or repo <= 0 or (repository is not None and repo != repository):
        raise ValueError('missing or mismatched verification distribution repository_id')
    accounting_signers(plan)
    hex_digest(config.get('ledger_path_sha256'), 'Epoch ledger path')
    return repo, hex_digest(config.get('signer_sha256'), 'verification signer')


def _require(ok, label):
    if not ok:
        raise ValueError('design_contract: ' + label)


def _texts(row, names):
    _require(isinstance(row, dict), 'expected a record')
    for key in names.split():
        text(row.get(key), key)


def _coordinate(point, axes):
    fields(point, set(axes), 'condition coordinates')
    values = tuple(point[k] for k in axes)
    for value, axis in zip(values, axes.values()):
        if isinstance(axis, list):
            _require(type(value) in (str, int) and value in axis, 'unknown discrete condition')
        else:
            _require(type(value) is int and axis['min'] <= value <= axis['max'], 'condition outside range')
    return values


DESIGN_CONTRACT_SCHEMAS = ('prism.design-contract/v1', 'prism.design-contract/v2')


def _scope_covers(scope, point, axes):
    _require(isinstance(scope, dict) and set(scope) == set(axes), 'exclusion scope must cover all domain axes')
    for ax_name, ax_def in axes.items():
        s_val = scope[ax_name]
        p_val = point[ax_name]
        if isinstance(ax_def, list):
            _require(
                isinstance(s_val, list) and s_val and all(type(v) in (int, str) and v in ax_def for v in s_val)
                and p_val in s_val,
                f'exclusion scope does not cover {ax_name}',
            )
        else:
            fields(s_val, {'min', 'max'}, 'exclusion scope range')
            _require(
                type(s_val['min']) is int and type(s_val['max']) is int
                and ax_def['min'] <= s_val['min'] <= p_val <= s_val['max'] <= ax_def['max'],
                f'exclusion scope out of range for {ax_name}',
            )


def _validate_discrete_worst_order(worst_order, axis_levels, ax):
    _require(isinstance(worst_order, list), f'discrete exclusion on {ax} requires worst_order list')
    _require(
        all(type(v) in (int, str) for v in worst_order),
        f'discrete worst_order on {ax} must contain only int or str values',
    )
    order_typed = [(type(v).__name__, v) for v in worst_order]
    axis_typed = {(type(v).__name__, v) for v in axis_levels}
    _require(
        len(order_typed) == len(axis_levels) and set(order_typed) == axis_typed,
        f'discrete exclusion on {ax} requires worst_order permutation (best-to-worst)',
    )
    return tuple(order_typed)


def _check_monotonic_pair(ex_point, by_point, ax, axes, mdir, direction, worst_order, scope):
    _scope_covers(scope, by_point, axes)
    for other in axes:
        if other != ax:
            _require(
                ex_point[other] == by_point[other],
                f'exclusion cannot jump across unproved axis {other}',
            )
    _require(by_point[ax] != ex_point[ax], 'covering point must differ along monotonic_axis')
    if isinstance(axes[ax], dict):
        lower_is_worse = (direction == 'min' and mdir == 'increasing') or (
            direction == 'max' and mdir == 'decreasing'
        )
        if lower_is_worse:
            _require(
                by_point[ax] <= ex_point[ax],
                f'covering point is easier than excluded corner on {ax} (need covering <= excluded)',
            )
        else:
            _require(
                by_point[ax] >= ex_point[ax],
                f'covering point is easier than excluded corner on {ax} (need covering >= excluded)',
            )
    else:
        _require(
            worst_order.index(by_point[ax]) >= worst_order.index(ex_point[ax]),
            f'covering point is easier discrete level on {ax}',
        )


def _validate_v2_exclusion(row, requirement, axes, selected, *, axis_directions=None, axis_orders=None):
    _scope_covers(row.get('scope'), row['point'], axes)
    just = row['justification']
    direction = requirement.get('direction')
    if just == 'inapplicable':
        text(row.get('backing_evidence'), 'backing_evidence')
        return
    if just in ('covered_by', 'monotonicity'):
        ax = row.get('monotonic_axis')
        _require(isinstance(ax, str) and ax in axes, 'v2 exclusion requires valid monotonic_axis')
        text(row.get('backing_evidence'), 'backing_evidence')
        _require(
            direction in ('min', 'max'),
            f'single-sided {just} unsupported for direction={direction} (range requires two-sided proof)',
        )
        mdir = None
        worst_order = None
        if isinstance(axes[ax], list):
            # Discrete axes must use worst_order, never monotonic_direction (PR20-10).
            _require(
                'monotonic_direction' not in row,
                f'discrete exclusion on {ax} must use worst_order, not monotonic_direction',
            )
            worst_order = row.get('worst_order')
            order_key = _validate_discrete_worst_order(worst_order, axes[ax], ax)
            if axis_orders is not None:
                _require(
                    axis_orders.setdefault(ax, order_key) == order_key,
                    f'contradictory worst_order on {ax}',
                )
        else:
            mdir = row.get('monotonic_direction')
            _require(mdir in ('increasing', 'decreasing'), 'v2 exclusion requires monotonic_direction (increasing/decreasing)')
            if axis_directions is not None:
                _require(
                    axis_directions.setdefault(ax, mdir) == mdir,
                    f'contradictory monotonic_direction on {ax}',
                )
        ex_point = row['point']
        if just == 'covered_by' or 'by' in row:
            by_id = row.get('by')
            _require(isinstance(by_id, str) and by_id in selected, 'missing covering condition')
            _check_monotonic_pair(ex_point, selected[by_id], ax, axes, mdir, direction, worst_order, row.get('scope'))
        else:
            matched = False
            for cand_pt in selected.values():
                try:
                    _check_monotonic_pair(ex_point, cand_pt, ax, axes, mdir, direction, worst_order, row.get('scope'))
                except ValueError:
                    continue
                matched = True
                break
            _require(matched, f'v2 monotonicity on {ax} requires a measured covering condition on the worse side within scope')
    elif just == 'analytic_bound':
        b_scale = row.get('scale')
        _require(type(b_scale) is int and b_scale > 0, 'v2 analytic_bound requires positive integer scale')
        _require(isinstance(row.get('unit'), str) and row.get('unit') == requirement.get('unit'),
                 'v2 analytic_bound unit must match requirement unit')
        text(row.get('formula_ref'), 'formula_ref')
        req_scale = requirement.get('scale')
        _require(type(req_scale) is int and req_scale > 0, 'requirement scale')
        if direction == 'max':
            b_val = row.get('analytic_bound_scaled')
            _require(type(b_val) is int, 'v2 analytic_bound requires integer analytic_bound_scaled')
            _require(b_val * req_scale <= requirement['limit_scaled'] * b_scale,
                     'analytic_bound exceeds max requirement limit')
        elif direction == 'min':
            b_val = row.get('analytic_bound_scaled')
            _require(type(b_val) is int, 'v2 analytic_bound requires integer analytic_bound_scaled')
            _require(b_val * req_scale >= requirement['limit_scaled'] * b_scale,
                     'analytic_bound falls below min requirement limit')
        elif direction == 'range':
            b_min = row.get('analytic_min_scaled')
            b_max = row.get('analytic_max_scaled')
            _require(
                type(b_min) is int and type(b_max) is int and b_min <= b_max,
                'v2 range analytic_bound requires integer analytic_min_scaled <= analytic_max_scaled',
            )
            low = requirement.get('min_scaled', requirement['limit_scaled'])
            high = requirement['max_scaled']
            _require(low * b_scale <= b_min * req_scale and b_max * req_scale <= high * b_scale,
                     'analytic_bound outside range requirement limits')
        else:
            _require(False, f'analytic_bound unsupported for direction={direction}')


def validate_domain(requirement, *, strict_v2=False):
    """Account for boundaries without constructing or scheduling a full sweep."""
    axes = requirement.get('domain')
    _require(isinstance(axes, dict) and axes, 'empty domain')
    edges = []
    for name, axis in axes.items():
        text(name, 'axis')
        if isinstance(axis, list):
            _require(axis and all(type(v) in (int, str) and str(v).strip() for v in axis)
                     and len(set(axis)) == len(axis), f'invalid levels: {name}')
            edges.append(set(axis))
        else:
            fields(axis, {'min', 'max', 'unit'}, 'range')
            text(axis['unit'], 'unit')
            _require(type(axis['min']) is int and type(axis['max']) is int
                     and axis['min'] <= axis['max'], f'invalid range: {name}')
            edges.append({axis['min'], axis['max']})
    selected = requirement.get('conditions')
    _require(isinstance(selected, dict) and selected, 'empty verification condition set')
    seen = set()
    for cid, point in selected.items():
        text(cid, 'condition ID')
        coords = _coordinate(point, axes)
        _require(coords not in seen, f'duplicate condition: {cid}')
        seen.add(coords)
    covered = {p for p in seen if all(v in ends for v, ends in zip(p, edges))}
    measured_boundaries = len(covered)
    exceptions = requirement.get('exclusions', [])
    _require(isinstance(exceptions, list), 'invalid boundary exclusions')
    if strict_v2 and exceptions:
        _require(
            measured_boundaries >= 1,
            'v2 domain requires at least one measured boundary condition; cannot exclude all boundaries',
        )
    axis_directions: dict[str, str] = {}
    axis_orders: dict[str, tuple] = {}
    for row in exceptions:
        _texts(row, 'reason justification')
        _require(row['justification'] in ('inapplicable', 'analytic_bound', 'monotonicity', 'covered_by'),
                 'unsupported boundary rationale')
        if row['justification'] == 'covered_by':
            by_id = row.get('by')
            _require(isinstance(by_id, str) and by_id in selected, 'missing covering condition')
        coords = _coordinate(row.get('point'), axes)
        _require(coords not in covered and all(v in ends for v, ends in zip(coords, edges)),
                 'duplicate or non-boundary exclusion')
        if strict_v2:
            _validate_v2_exclusion(
                row, requirement, axes, selected,
                axis_directions=axis_directions, axis_orders=axis_orders,
            )
        covered.add(coords)
    count = prod(map(len, edges)) - len(covered)
    if count:
        levels = [sorted(edge, key=str) for edge in edges]
        for index in range(len(covered) + 1):
            point = []
            for axis in levels:
                index, pos = divmod(index, len(axis))
                point.append(axis[pos])
            if tuple(point) not in covered:
                raise ValueError(f'missing {count} boundary conditions, e.g. {dict(zip(axes, point))}')


def epoch_handoff(records, subject, guards):
    """A read-only export after ledger authentication. Carries no decision or release capability."""
    if not records:
        return None
    previous = None
    for number, record in enumerate(records, 1):
        ballot = record['ballot']
        _require(ballot.get('sequence') == number and ballot.get('previous') == previous
                 and ballot.get('subject_sha256') == digest(ballot['subject']), 'broken HG2 decision chain')
        previous = digest(ballot)
    if (ballot.get('effect') != 'NextEpoch' or ballot.get('subject_sha256') != digest(subject)
            or ballot.get('decision') not in ('SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1')):
        return None
    return dict(source_ballot_sha256=previous, source_manifest_sha256=subject['hg2_manifest_sha256'],
                prior_guards=guards, can_release=False, can_tapeout=False)


def confirm_assumptions(plan, doc):
    if 'design_contract' not in plan:
        return
    contract = plan['design_contract']
    registered = {r['id']: r for r in (doc or {}).get('assumptions', [])}
    for requirement in contract['requirements'].values():
        for aid in requirement.get('assumption_ids', []):
            _require(aid in registered, f'unregistered physical assumption {aid}')
            _texts(registered[aid], 'unit conditions margin retreat rationale verified_metric verified_by_node')
    interpretations = contract.get('model_interpretations', [])
    _require(isinstance(interpretations, list), 'model interpretations must be a list')
    for item in interpretations:
        _texts(item, 'model interpretation comparison scope')
        _require(item.get('obligation_id') in [o['id'] for o in contract.get('obligations', [])],
                 'model comparison needs a frozen obligation')


def inspection_suffix(kind, name):
    allowed = ('.gds', '.gdsii') if kind == 'gds' else ('.sch',)
    if kind == 'dependency':
        allowed = (*allowed, '.sym')
    suffix = '.' + name.rsplit('.', 1)[-1].lower()
    _require('.' in name and suffix in allowed and '/' not in name and chr(92) not in name,
             f'unsupported inspection file type: {kind}')
    return suffix


def inspection_targets(view):
    """A self-contained schematic or a flat set of named cells, never an external include path."""
    cells = view.get('dependencies', [])
    _require(isinstance(cells, list), 'inspection dependencies must be a list')
    targets = [('schematic', view['schematic']), ('gds', view['gds'])]
    targets.extend(('dependency', name) for name in cells)
    used = {'identity.json'}
    for kind, name in targets:
        text(name, kind)
        inspection_suffix(kind, name)
        _require(name.casefold() not in used and ':' not in name and not name.startswith('.')
                 and all(ord(c) >= 32 for c in name), 'unsafe or duplicate inspection artifact')
        used.add(name.casefold())
    return targets


def validate_contract(plan, intent=None):
    if 'design_contract' not in plan:
        return
    contract = plan['design_contract']
    _require(isinstance(contract, dict) and contract.get('schema') in DESIGN_CONTRACT_SCHEMAS, 'schema')
    strict_v2 = contract.get('schema') == 'prism.design-contract/v2'
    _require(set(contract) <= {'schema', 'requirements', 'qualification', 'qualification_cmd', 'inspection',
                              'obligations', 'model_interpretations', 'probes', 'distribution',
                              'pex_policy'}, 'unknown contract section')
    if 'pex_policy' in contract:
        validate_pex_policy(contract['pex_policy'])
    requirements = contract.get('requirements')
    _require(isinstance(requirements, dict) and requirements, 'missing requirements')
    allowed = gates(plan)
    for rid, rule in requirements.items():
        text(rid, 'requirement ID')
        _texts(rule, 'node check metric owner stimulus window calculation rounding invalid_policy evidence')
        _require(rule['evidence'] != 'prism_review.json', f'{rid}: prism_review.json cannot be measurement evidence')
        _require(rule['check'] in allowed.get(rule['node'], {}).get('required_checks', []),
                 f'{rid}: undeclared required check')
        _require(rule.get('direction') in ('min', 'max', 'eq', 'range', 'enum') and type(rule.get('limit_scaled')) is int
                 and type(rule.get('scale')) is int and rule['scale'] > 0, f'{rid}: limits')
        _require(isinstance(rule.get('unit'), str), f'{rid}: unit')
        if rule['direction'] == 'range':
            low, high = rule.get('min_scaled', rule['limit_scaled']), rule.get('max_scaled')
            _require(type(low) is int and type(high) is int and low <= high, f'{rid}: invalid range limits')
        if rule['direction'] == 'enum':
            allowed_values = rule.get('allowed_values')
            _require(isinstance(allowed_values, list) and allowed_values
                     and all(type(v) in (int, str) for v in allowed_values), f'{rid}: invalid enumeration')
        allowed_fields = set('requirement_id node check metric owner stimulus window observation_window calculation rounding invalid_policy '
                             'evidence direction limit_scaled scale unit min_scaled max_scaled allowed_values domain '
                             'conditions exclusions axis_justifications idealizations assumption_ids mode mc corner_axis qualification_id '
                             'independent_method independent_cmd independent_input description evidence_format'.split())
        _require(set(rule) <= allowed_fields, f'{rid}: unknown measurement setting {set(rule)-allowed_fields}')
        if 'observation_window' in rule:
            try:
                validate_observation_window(rule['observation_window'], require_static_reason=strict_v2)
            except ValueError as exc:
                raise ValueError(f'design_contract: {rid}: {exc}') from exc
        if strict_v2:
            _require('observation_window' in rule, f'{rid}: v2 requirement requires explicit observation_window')
        mode = rule.get('mode')
        _require(mode in ('deterministic', 'mc') and ('mc' in rule) == (mode == 'mc'),
                 f'{rid}: choose deterministic or fixed-seed mc')
        if 'evidence_format' in rule:
            _require(rule['evidence_format'] == 'condition-values/v1' and mode == 'deterministic'
                     and rule['evidence'].endswith('.values.json')
                     and sum(r.get('node') == rule['node'] and r.get('evidence') == rule['evidence']
                             for r in requirements.values()) == 1, f'{rid}: ambiguous measurement file format')
        validate_domain(rule, strict_v2=strict_v2)
        if 'axis_justifications' in rule:
            aj_map = rule['axis_justifications']
            _require(isinstance(aj_map, dict), f'{rid}: axis_justifications must be an object')
            for ax_name, aj_entry in sorted(aj_map.items()):
                _validate_axis_justification(ax_name, aj_entry, rule, rule['domain'])
        if 'mc' in rule:
            mc = rule['mc']
            fields(mc, set('model variation outliers statistic invalid first_seed samples max_violations'.split()), 'mc')
            _texts(mc, 'model variation outliers')
            _require(mc.get('statistic') == 'violations' and mc.get('invalid') == 'reject'
                     and type(mc.get('first_seed')) is int and type(mc.get('samples')) is int
                     and type(mc.get('max_violations')) is int
                     and 0 <= mc['max_violations'] < mc['samples'], f'{rid}: invalid statistical contract')
        _require(('independent_method' in rule) == ('independent_cmd' in rule), 'incomplete independent verification')
        if 'independent_method' in rule:
            from .work_contract import validate_oracle_path
            validate_oracle_path(rule.get('independent_cmd'))
            _require(rule['independent_cmd'] != allowed[rule['node']].get('oracle_cmd'), 'same verifier')
            text(rule['independent_method'], 'independent method')
            if rule.get('evidence_format') == 'condition-values/v1' or 'independent_input' in rule:
                name = rule.get('independent_input')
                _require(isinstance(name, str) and name and name not in ('.', '..', 'prism_review.json', rule['evidence'])
                         and '/' not in name and '\\' not in name, 'independent verification requires primary input')
            _require(rule['independent_method'] != rule['calculation'], 'replay is not independent')
        ideal = rule.get('idealizations')
        _require(isinstance(ideal, list) and all(isinstance(i, str) and i.strip() for i in ideal),
                 'expected explicit idealizations')
        if 'assumption_ids' in rule:
            _require(isinstance(rule['assumption_ids'], list) and all(isinstance(i, str) and i.strip()
                     for i in rule['assumption_ids']), 'invalid assumptions')
    if intent is not None:
        for spec in intent.get('specifications', []):
            if spec['tier'] != 'hard':
                continue
            rid = spec['id']
            matches = [r for name, r in requirements.items() if r.get('requirement_id', name) == rid]
            _require(matches, f'{rid}: missing hard requirement')
            for rule in matches:
                keys = ['direction', 'unit', 'limit_scaled', 'scale']
                if rule['direction'] == 'range':
                    keys.append('max_scaled')
                    _require(rule.get('min_scaled', rule['limit_scaled']) == spec.get('min_scaled', spec['limit_scaled']),
                             f'{rid}: different range')
                if rule['direction'] == 'enum':
                    keys.append('allowed_values')
                _require(all(digest(rule[k]) == digest(spec.get(k)) for k in keys),
                         f'{rid}: inconsistent hard requirement')
            for vb in spec.get('verification_bindings', []):
                node = vb.get('work', vb.get('integration'))
                if node is None and 'corner' not in vb and 'check' not in vb:
                    continue
                _require(any((not node or node == rule['node']) and vb.get('check', rule['check']) == rule['check']
                             and ('corner' not in vb or any(
                                 point.get(rule.get('corner_axis', 'corner')) == vb['corner']
                                 for point in rule['conditions'].values())) for rule in matches),
                         f'{rid}: missing explicit check or corner {vb}')
    obligations = contract.get('obligations', [])
    _require(isinstance(obligations, list), 'invalid obligations')
    base_obl_keys = {'id', 'node', 'check', 'summary', 'source', 'owner', 'evidence', 'criterion', 'scope'}
    allowed_obl_keys = base_obl_keys | {'requirement_id', 'non_numeric_kind', 'non_numeric_reason'}
    seen = set()
    for item in obligations:
        _texts(item, 'id node check summary source owner evidence criterion scope')
        if strict_v2:
            extra_obl = sorted(set(item) - allowed_obl_keys)
            _require(not extra_obl, f'unknown obligation fields: {extra_obl}')
        _require(normalize_evidence_ref(item['evidence']) != 'prism_review.json',
                 'prism_review.json cannot be obligation evidence')
        _require(item['check'] in allowed.get(item['node'], {}).get('required_checks', [])
                 and item['id'] not in seen, 'duplicate or unbound obligation')
        has_rid = 'requirement_id' in item
        has_nn = 'non_numeric_kind' in item or 'non_numeric_reason' in item
        _require(not (has_rid and has_nn),
                 'obligation cannot declare both requirement_id and non_numeric_kind')
        if has_rid:
            rid = item['requirement_id']
            _require(isinstance(rid, str) and rid in requirements
                     and requirements[rid]['node'] == item['node']
                     and requirements[rid]['check'] == item['check'],
                     'obligation requirement_id must reference a matching requirement')
        if has_nn:
            _require(item.get('non_numeric_kind') in NON_NUMERIC_OBLIGATION_KINDS,
                     f"{item['id']}: invalid obligation non_numeric_kind")
            text(item.get('non_numeric_reason'), 'non_numeric_reason')
            item_ev = normalize_evidence_ref(item['evidence'])
            _require(
                not any(
                    r['node'] == item['node'] and normalize_evidence_ref(r['evidence']) == item_ev
                    for r in requirements.values()
                ),
                f"{item['id']}: non_numeric_kind obligation cannot share measurement evidence with a registered requirement; bind requirement_id instead",
            )
        if strict_v2:
            _require(
                has_rid or 'non_numeric_kind' in item,
                f"{item['id']}: v2 obligation requires requirement_id or explicit non_numeric_kind + non_numeric_reason",
            )
        seen.add(item['id'])
    view = contract.get('inspection')
    _texts(view, 'node schematic gds')
    _require(view['node'] in allowed and view['schematic'] != view['gds'], 'invalid inspection targets')
    inspection_targets(view)
    from .work_contract import validate_oracle_path
    validate_oracle_path(contract.get('qualification_cmd', 'verify/run_l1.py'))
    validate_qualification_plan(contract)


def qualification_cases(contract):
    """Each case is an explicit input and an independent expected observation."""
    controls = contract.get('qualification')
    _require(isinstance(controls, dict), 'missing reference controls')
    groups = {rule.get('qualification_id', rule.get('requirement_id', sid))
              for sid, rule in contract['requirements'].items()}
    _require(set(controls) == groups, 'qualification scope mismatch')
    for group, control in controls.items():
        _texts(control, 'source kind')
        kind = control['kind']
        needed = {'numeric': {'boundary', 'missing'}, 'waveform': {'reference', 'boundary', 'missing'},
                  'pdk': {'pdk'}, 'digital': set(), 'integration': set()}
        _require(kind in needed, 'unknown verifier method')
        cases = control.get('cases')
        _require(isinstance(cases, dict) and {'good', 'bad', *needed[kind]} <= cases.keys(),
                 f'{group}: incomplete qualification cases')
        _require(cases['good'].get('expected') != cases['bad'].get('expected'), 'indistinguishable controls')
        for name, case in cases.items():
            _texts(case, 'input')
            _require(type(case.get('expected_valid', True)) is bool and
                     (name != 'good' or case.get('expected_valid', True)), 'invalid reference expectation')
            _require(case['input'].startswith('verify/fixtures/') and
                     all(part not in ('', '.', '..') for part in case['input'].split('/')), 'invalid reference input')
            _require(isinstance(case.get('expected'), dict) and case['expected']
                     and all(type(v) is int for v in case['expected'].values()), 'expected observations required')
            yield group, name, case


def validate_qualification_plan(contract):
    list(qualification_cases(contract))
    probes = contract.get('probes')
    _require(isinstance(probes, dict) and set(probes) == {'functional', 'environment', 'feasibility'},
             'missing G1 probe inputs')
    for probe in probes.values():
        _texts(probe, 'input')
        _require(probe['input'].startswith('verify/fixtures/') and isinstance(probe.get('expected'), dict)
                 and probe['expected'] and all(type(v) is int for v in probe['expected'].values()), 'invalid G1 probe')


def qualification_jobs(plan):
    contract = plan['design_contract']
    cmd = contract.get('qualification_cmd', 'verify/run_l1.py')
    for name, case in contract['probes'].items():
        yield ('G1', name, cmd, case)
    for group, name, case in qualification_cases(contract):
        methods = {(rule['node'], gates(plan)[rule['node']]['oracle_cmd'], rule['calculation'])
                   for sid, rule in contract['requirements'].items()
                   if rule.get('qualification_id', rule.get('requirement_id', sid)) == group}
        _require(len(methods) == 1, f'{group}: different methods require separate qualification')
        node, cmd, _ = methods.pop()
        yield (node, f'{group}:{name}', cmd, case)


def control_run_gap(plan, evidence):
    """Calibration alone cannot replace actual verifier discrimination tests."""
    if 'design_contract' not in plan:
        return None
    if evidence.get('oracle_controls_passed') is not True:
        return 'Work'
    if plan.get('integration_gate') and not (
            evidence.get('integration_controls_present') is True and evidence.get('integration_controls_passed') is True):
        return 'Integration'
    return None


def require_control_runs(plan, evidence):
    missing = control_run_gap(plan, evidence)
    _require(not missing, f'{missing} controls not demonstrated')


def verify_g1(plan, measurement):
    """A measured functional result and working tools are separate prerequisites."""
    observed = measurement.get('observed_controls')
    _require(isinstance(observed, list), 'missing Runtime qualification executions')
    for flag in ('functional', 'environment', 'feasibility'):
        _require(measurement.get('metrics', {}).get(flag) == 1, f'G1 {flag} unverified')
    jobs = sorted(qualification_jobs(plan), key=lambda j: j[:3])
    observed = sorted(observed, key=lambda row: (row['node'], row['case'], row['command']))
    _require(len(observed) == len(jobs), 'incomplete qualification executions')
    for row, (node, name, cmd, case) in zip(observed, jobs):
        _require(row.get('node') == node and row.get('case') == name and row.get('command') == cmd
                 and row.get('input') == case['input'] and row.get('input_sha256') == case.get('sha256')
                 and isinstance(row.get('input_sha256'), str) and len(row['input_sha256']) == 64
                 and isinstance(row.get('command_sha256'), str) and len(row['command_sha256']) == 64
                 and row.get('valid', True) is case.get('expected_valid', True)
                 and row.get('result_sha256') == digest(case['expected'])
                 and digest(row.get('result')) == row['result_sha256'], f'{name}: reference mismatch')


def verified_calibration(plan, measurement):
    from .work_contract import validate_l1_measurement
    _require(isinstance(measurement, dict), 'missing qualification measurement')
    sha = validate_l1_measurement(measurement)
    _require(not measurement['blockers'], 'qualification measurement blocked')
    verify_g1(plan, measurement)
    return sha


def _scope_covers_full_domain(scope, axes):
    """Return True iff scope explicitly covers every level/bound of every axis in axes."""
    if not isinstance(scope, dict) or set(scope) != set(axes):
        return False
    for ax_name, ax_def in axes.items():
        s_val = scope.get(ax_name)
        if isinstance(ax_def, list):
            if not isinstance(s_val, list) or not all(type(v) in (int, str) for v in s_val):
                return False
            ax_typed = {(type(v).__name__, v) for v in ax_def}
            s_typed = {(type(v).__name__, v) for v in s_val}
            if not ax_typed <= s_typed:
                return False
        elif isinstance(ax_def, dict):
            if not isinstance(s_val, dict):
                return False
            s_lo, s_hi = s_val.get('min'), s_val.get('max')
            a_lo, a_hi = ax_def.get('min'), ax_def.get('max')
            if not (type(s_lo) is int and type(s_hi) is int and type(a_lo) is int and type(a_hi) is int):
                return False
            if s_lo > a_lo or s_hi < a_hi:
                return False
        else:
            return False
    return True


def _validate_axis_justification(ax, entry, rule, axes):
    """Validate an axis-level justification independent of boundary exclusions (PR21-3 / PR21-6)."""
    _require(isinstance(ax, str) and ax in axes and isinstance(axes[ax], dict),
             f'axis_justifications[{ax!r}] must target a continuous range axis')
    ax_def = axes[ax]
    _require(type(ax_def.get('min')) is int and type(ax_def.get('max')) is int and ax_def['min'] < ax_def['max'],
             f'axis_justifications[{ax!r}] must target a non-degenerate continuous axis')
    _require(isinstance(entry, dict), f'axis_justifications[{ax!r}] must be an object')
    _texts(entry, 'reason justification')
    just = entry['justification']
    _require(just in ('monotonicity', 'analytic_bound'),
             f'axis_justifications[{ax!r}]: unsupported justification {just!r}')
    _require(_scope_covers_full_domain(entry.get('scope'), axes),
             f'axis_justifications[{ax!r}]: scope must cover the full domain across all axes')
    direction = rule.get('direction')
    if just == 'monotonicity':
        _require(direction in ('min', 'max'),
                 f'axis_justifications[{ax!r}]: monotonicity unsupported for direction={direction}')
        _require(entry.get('monotonic_direction') in ('increasing', 'decreasing'),
                 f'axis_justifications[{ax!r}]: requires monotonic_direction (increasing/decreasing)')
        text(entry.get('backing_evidence'), 'backing_evidence')
    else:
        text(entry.get('formula_ref'), 'formula_ref')
        b_scale = entry.get('scale')
        req_scale = rule.get('scale')
        _require(type(b_scale) is int and b_scale > 0,
                 f'axis_justifications[{ax!r}]: analytic_bound requires positive integer scale')
        _require(type(req_scale) is int and req_scale > 0, 'requirement scale')
        _require(isinstance(entry.get('unit'), str) and entry.get('unit') == rule.get('unit'),
                 f'axis_justifications[{ax!r}]: analytic_bound unit must match requirement unit')
        if direction == 'max':
            b_val = entry.get('analytic_bound_scaled')
            _require(type(b_val) is int and b_val * req_scale <= rule['limit_scaled'] * b_scale,
                     f'axis_justifications[{ax!r}]: analytic_bound exceeds max requirement limit')
        elif direction == 'min':
            b_val = entry.get('analytic_bound_scaled')
            _require(type(b_val) is int and b_val * req_scale >= rule['limit_scaled'] * b_scale,
                     f'axis_justifications[{ax!r}]: analytic_bound falls below min requirement limit')
        elif direction == 'range':
            b_min = entry.get('analytic_min_scaled')
            b_max = entry.get('analytic_max_scaled')
            _require(type(b_min) is int and type(b_max) is int and b_min <= b_max,
                     f'axis_justifications[{ax!r}]: range analytic_bound requires analytic_min_scaled <= analytic_max_scaled')
            low = rule.get('min_scaled', rule['limit_scaled'])
            high = rule['max_scaled']
            _require(low * b_scale <= b_min * req_scale and b_max * req_scale <= high * b_scale,
                     f'axis_justifications[{ax!r}]: analytic_bound outside range requirement limits')
        else:
            _require(False, f'axis_justifications[{ax!r}]: analytic_bound unsupported for direction={direction}')


def continuous_endpoint_warnings(plan):
    """Warn per discrete-axis slice when a continuous axis samples <= 2 points without axis_justifications."""
    contract = (plan or {}).get('design_contract')
    if not isinstance(contract, dict):
        return []
    requirements = contract.get('requirements')
    if not isinstance(requirements, dict):
        return []
    warnings = []
    for rid in sorted(requirements):
        rule = requirements[rid]
        if not isinstance(rule, dict):
            continue
        axes = rule.get('domain')
        conditions = rule.get('conditions')
        if not isinstance(axes, dict) or not isinstance(conditions, dict):
            continue
        raw_aj = rule.get('axis_justifications')
        aj_map = raw_aj if isinstance(raw_aj, dict) else {}
        discrete_axes = sorted(k for k, v in axes.items() if isinstance(v, list))
        continuous_axes = sorted(
            k for k, v in axes.items()
            if isinstance(v, dict) and type(v.get('min')) is int and type(v.get('max')) is int and v['min'] < v['max']
        )
        # Group conditions by discrete-axis slices so TT interior points cannot mask SS endpoint-only slices.
        slices: dict[tuple, list[dict]] = {}
        for pt in conditions.values():
            if not isinstance(pt, dict):
                continue
            key = tuple(pt.get(d) for d in discrete_axes)
            slices.setdefault(key, []).append(pt)
        if not slices:
            slices[()] = []
        slice_items = sorted(
            slices.items(),
            key=lambda kv: tuple((type(v).__name__, str(v)) for v in kv[0]),
        )
        for ax in continuous_axes:
            axis = axes[ax]
            lo, hi = axis['min'], axis['max']
            justified = False
            if ax in aj_map:
                try:
                    _validate_axis_justification(ax, aj_map[ax], rule, axes)
                    justified = True
                except (KeyError, TypeError, ValueError):
                    justified = False
            if justified:
                continue
            unit = axis.get('unit', '')
            for slice_key, slice_pts in slice_items:
                sampled = sorted({
                    pt[ax] for pt in slice_pts
                    if type(pt.get(ax)) is int and lo <= pt[ax] <= hi
                })
                if len(sampled) > 2:
                    continue
                slice_dict = dict(zip(discrete_axes, slice_key)) if discrete_axes else {}
                slice_desc = f' on {slice_dict}' if slice_dict else ''
                warn = {
                    'code': 'continuous_axis_endpoint_only',
                    'severity': 'warning',
                    'requires_hg1_disposition': True,
                    'requirement_id': rid,
                    'node': rule.get('node', ''),
                    'axis': ax,
                    'unit': unit,
                    'domain_min': lo,
                    'domain_max': hi,
                    'sampled_values': sampled,
                    'message': (
                        f"{rid}: continuous axis '{ax}' ({lo}..{hi} {unit}){slice_desc} samples only "
                        f"{len(sampled)} point(s) {sampled} without valid axis_justifications; "
                        "record an HG1 disposition."
                    ),
                }
                if slice_dict:
                    warn['slice'] = slice_dict
                warnings.append(warn)
    return warnings


def unlinked_obligation_warnings(plan):
    """Report obligations missing requirement_id or non_numeric_kind+reason (error on v2, warning on v1)."""
    contract = (plan or {}).get('design_contract')
    if not isinstance(contract, dict):
        return []
    obligations = contract.get('obligations')
    if not isinstance(obligations, list):
        return []
    strict_v2 = contract.get('schema') == 'prism.design-contract/v2'
    raw_reqs = contract.get('requirements')
    requirements = raw_reqs if isinstance(raw_reqs, dict) else {}
    warnings = []
    for item in obligations:
        if not isinstance(item, dict):
            continue
        oid = str(item.get('id') or '')
        node = str(item.get('node') or '')
        check = str(item.get('check') or '')
        candidates = sorted(
            rid for rid, r in requirements.items()
            if isinstance(r, dict) and r.get('node') == node and r.get('check') == check
        )
        has_rid_key = 'requirement_id' in item
        has_nn_key = 'non_numeric_kind' in item or 'non_numeric_reason' in item
        if has_rid_key and has_nn_key:
            warnings.append({
                'code': 'obligation_conflicting_linkage',
                'severity': 'error',
                'requires_hg1_disposition': True,
                'obligation_id': oid,
                'node': node,
                'check': check,
                'candidate_requirement_ids': candidates,
                'message': (
                    f"{oid} ({node}.{check}): obligation cannot declare both requirement_id "
                    "and non_numeric_kind/non_numeric_reason."
                ),
            })
            continue
        rid = item.get('requirement_id')
        has_valid_rid = (
            isinstance(rid, str)
            and rid in requirements
            and isinstance(requirements[rid], dict)
            and requirements[rid].get('node') == node
            and requirements[rid].get('check') == check
        )
        nn_kind = item.get('non_numeric_kind')
        nn_reason = item.get('non_numeric_reason')
        item_ev = normalize_evidence_ref(item.get('evidence'))
        shares_req_evidence = any(
            isinstance(r, dict)
            and r.get('node') == node
            and normalize_evidence_ref(r.get('evidence')) == item_ev
            for r in requirements.values()
        )
        has_valid_nn = (
            nn_kind in NON_NUMERIC_OBLIGATION_KINDS
            and isinstance(nn_reason, str)
            and bool(nn_reason.strip())
            and not shares_req_evidence
        )
        if not has_valid_rid and not has_valid_nn:
            if has_rid_key:
                msg = (
                    f"{oid} ({node}.{check}): obligation requirement_id {rid!r} does not "
                    "reference a matching registered requirement."
                )
            else:
                msg = (
                    f"{oid} ({node}.{check}): obligation lacks requirement_id or valid "
                    "non_numeric_kind + non_numeric_reason."
                )
            warn_entry: dict[str, Any] = {
                'code': 'obligation_missing_requirement_id',
                'severity': 'error' if strict_v2 else 'warning',
                'requires_hg1_disposition': True,
                'obligation_id': oid,
                'node': node,
                'check': check,
                'candidate_requirement_ids': candidates,
                'message': msg,
            }
            if has_rid_key:
                warn_entry['requirement_id'] = rid
            warnings.append(warn_entry)
        elif has_valid_nn and candidates:
            warnings.append({
                'code': 'obligation_non_numeric_on_numeric_check',
                'severity': 'advisory',
                'requires_hg1_disposition': False,
                'obligation_id': oid,
                'node': node,
                'check': check,
                'non_numeric_kind': nn_kind,
                'candidate_requirement_ids': candidates,
                'message': (
                    f"{oid} ({node}.{check}): structural obligation ({nn_kind}) shares check with "
                    f"registered requirement(s) {candidates}; confirm no numeric check is bypassed."
                ),
            })
    return warnings


def _margin(rule, value):
    return requirement_margin(rule, value)


def statistics(rule, samples):
    """Fixed seed cohort, including failed trials. No post-selection or implicit yield claim."""
    return requirement_mc_margin(rule, samples)


def _raw(entry, node, measurement, archive):
    name = entry.get('file')
    _require(isinstance(name, str) and name != 'prism_review.json'
             and measured_file(node, name, entry.get('sha256'), measurement, archive), 'missing measured artifact')


def condition_values(rule, rows):
    # A single typed artifact holds the complete condition vector for one frozen rule.
    return dict(schema='prism.condition-values/v1', contract_sha256=digest(rule),
                values={k: rows[k]['value'] for k in rule['conditions']})


def check_aggregates(rules, records, metrics):
    """A scalar is unambiguous only for a single worst value or a named requirement."""
    by_metric: dict[str, list[tuple[str, int]]] = {}
    encoded: dict[tuple, int | str] = {}
    seen: dict[tuple, tuple[int, int]] = {}

    def compare(key, rule, value, rid):
        # Scale describes the encoding. Keep the existing exact check for equal
        # encodings, including categories. Never convert physical values to floats.
        scale = rule['scale']
        _require(encoded.setdefault((*key, scale), value) == value, f'{rid}: contradictory readings')
        if rule['direction'] != 'enum':
            prior, factor = seen.setdefault(key, (value, scale))
            _require(prior * scale == value * factor, f'{rid}: contradictory readings')

    for rid, rule in rules.items():
        metric = rule['metric']
        rows = records[rid]
        sig_fields: dict[str, Any] = {
            k: rule.get(k) for k in
            ('node', 'check', 'metric', 'unit', 'calculation', 'window', 'stimulus', 'mode')
        }
        if 'observation_window' in rule:
            sig_fields['observation_window'] = canonical_observation_window(rule['observation_window'])
        signature = digest(sig_fields)
        scores = {}
        for cid, row in rows.items():
            key = (signature, digest(row['point']))
            if 'mc' in rule:
                scores[cid] = statistics(rule, row['samples'])
                mc = rule['mc']
                cohort = (mc['model'], mc['variation'], mc['first_seed'], mc['samples'])
                for sample in row['samples']:
                    compare((*key, cohort, sample['seed']), rule, sample['value'], rid)
            else:
                value = row['value']
                scores[cid] = _margin(rule, value)
                compare(key, rule, value, rid)
        worst = min(scores, key=lambda c: (scores[c], c))
        expected = rule['mc']['max_violations'] - scores[worst] if 'mc' in rule else rows[worst]['value']
        by_metric.setdefault(metric, []).append((rid, expected))
        named = f'{rid}:{metric}'
        if named in metrics:
            _require(digest(metrics[named]) == digest(expected), f'{named}: aggregate mismatch')
    for metric, values in by_metric.items():
        if metric in metrics:
            _require(any(digest(metrics[metric]) == digest(v) for _, v in values),
                     f'{metric}: aggregate mismatch')


def verify_results(rule, rows, node, measurement, archive, tolerances, *, grouped=False, rid=None, sibling_count=1):
    _require(isinstance(rows, dict) and set(rows) == set(rule['conditions']), 'incomplete or unexpected condition set')
    _require(measurement_window_consistent(rule, rid, measurement, sibling_count=sibling_count),
             'inconsistent measurement observed_windows')
    vector_sha = digest(condition_values(rule, rows)) if 'evidence_format' in rule else None
    margins = {}
    for cid, point in rule['conditions'].items():
        row = rows[cid]
        _require(isinstance(row, dict) and row.get('valid') is True and digest(row.get('point')) == digest(point)
                 and row.get('contract_sha256') == digest(rule), f'{cid}: stale/invalid condition')
        used = row.get('idealizations')
        _require(isinstance(used, list) and all(i in rule['idealizations'] for i in used),
                 f'{cid}: unapproved idealization')
        _require(row.get('file') == rule['evidence'], f'{cid}: wrong evidence file')
        _raw(row, node, measurement, archive)
        if rule.get('evidence_format') == 'condition-values/v1':
            _require(row['sha256'] == vector_sha, f'{cid}: raw value mismatch')
        _require(observation_window_matches(rule.get('observation_window'), row.get('observed_window')),
                 f'{cid}: missing or mismatched observed_window')
        _require(measurement_window_consistent(
            rule, rid, measurement,
            sibling_count=sibling_count,
            row_observed_window=row.get('observed_window'),
            check_row=True,
        ), f'{cid}: inconsistent measurement observed_windows')
        margins[cid] = statistics(rule, row.get('samples')) if 'mc' in rule else _margin(rule, row.get('value'))
        _require(margins[cid] >= 0, f'{cid}: limit violated')
    worst = min(margins, key=lambda k: (margins[k], k))
    metric = rule['metric']
    if not grouped and metric in measurement.get('metrics', {}):
        expected = (rule['mc']['max_violations'] - margins[worst] if 'mc' in rule else rows[worst]['value'])
        _require(digest(measurement['metrics'][metric]) == digest(expected), f'{metric}: aggregate mismatch')
    if 'independent_method' in rule:
        cid = min(margins, key=lambda k: (margins[k], k))
        row = rows[cid]
        if 'independent_input' in rule:
            in_meta = archive['nodes'][node]['files'].get(rule['independent_input'], {})
            prim_meta = archive['nodes'][node]['files'].get(rule['evidence'], {})
            _require(bool(in_meta.get('sha256')) and in_meta['sha256'] != prim_meta.get('sha256')
                     and in_meta['sha256'] != row.get('sha256')
                     and (vector_sha is None or in_meta['sha256'] != vector_sha),
                     f'{cid}: independent input is missing or a copy of the computed result')
        second = row.get('independent')
        _require(isinstance(second, dict) and second.get('method') == rule['independent_method']
                 and second.get('valid') is True and digest(second.get('point')) == digest(row['point'])
                 and second.get('contract_sha256') == digest(rule)
                 and isinstance(second.get('idealizations'), list)
                 and all(i in rule['idealizations'] for i in second['idealizations'])
                 and second.get('command') == rule['independent_cmd']
                 and second.get('input_sha256') == archive['nodes'][node]['files'][
                     rule.get('independent_input', row['file'])]['sha256']
                 and observation_window_matches(rule.get('observation_window'), second.get('observed_window')),
                 f'{cid}: independent verification missing')
        _raw(second, node, measurement, archive)
        other = statistics(rule, second.get('samples')) if 'mc' in rule else _margin(rule, second.get('value'))
        tolerance = tolerances.get(f"{node}.{rule['metric']}", 0)
        if 'mc' in rule:
            difference = abs(other - margins[cid])
            tolerance = 0  # Count agreement is separate from tolerance in physical units.
        elif rule['direction'] == 'enum':
            _require(second['value'] == row['value'], f'{cid}: independent category differs')
            difference = 0
        else:
            difference = abs(second['value'] - row['value'])
        _require(other >= 0 and difference <= tolerance, f'{cid}: independent result disagrees')
    return margins


def validate_pex_policy(policy):
    """Validate optional design_contract.pex_policy controlling SPICE PEX structural checks."""
    from .pex_netlist import is_spice_pex_filename
    _require(isinstance(policy, dict), 'pex_policy must be an object')
    allowed = {
        'mode', 'require_devices', 'forbid_dangling_stubs', 'forbid_unported_substrate',
        'forbid_severed_ports', 'allowed_disconnected_ports', 'min_parasitic_r_count',
        'min_inter_net_c_zf', 'reference_netlist', 'max_c_drop_ppm', 'top_subckt',
    }
    _require(set(policy) <= allowed, f'unknown pex_policy keys: {sorted(set(policy) - allowed)}')
    _require(policy.get('mode') in ('rc', 'c_only'), 'pex_policy.mode must be rc or c_only')
    for bkey in ('require_devices', 'forbid_dangling_stubs', 'forbid_unported_substrate', 'forbid_severed_ports'):
        if bkey in policy:
            _require(type(policy[bkey]) is bool, f'pex_policy.{bkey} must be bool')
    for ikey in ('min_parasitic_r_count', 'min_inter_net_c_zf'):
        if ikey in policy:
            _require(type(policy[ikey]) is int and policy[ikey] >= 0, f'pex_policy.{ikey} must be nonnegative int')
    if 'max_c_drop_ppm' in policy:
        ppm = policy['max_c_drop_ppm']
        _require(type(ppm) is int and 0 <= ppm <= 1_000_000, 'pex_policy.max_c_drop_ppm must be in [0, 1000000]')
    if 'allowed_disconnected_ports' in policy:
        ports = policy['allowed_disconnected_ports']
        _require(isinstance(ports, list) and all(isinstance(p, str) and p.strip() for p in ports),
                 'pex_policy.allowed_disconnected_ports must be a list of strings')
    if 'top_subckt' in policy:
        text(policy['top_subckt'], 'pex_policy.top_subckt')
    if 'reference_netlist' in policy:
        ref = policy['reference_netlist']
        _require(isinstance(ref, str) and ref and ref not in ('.', '..', 'prism_review.json')
                 and '/' not in ref and '\\' not in ref and is_spice_pex_filename(ref),
                 'pex_policy.reference_netlist must be a safe SPICE filename')


def signoff_blockers(plan, report, documents, archive, archive_sha, gds, *, pex_inspections=None, adopted_pex=None):
    contract = plan.get('design_contract')
    if not contract:
        return []
    if not archive_matches(archive, report, archive_sha):
        return ['design_contract: missing or mismatched measurement archive']
    blockers = []
    checked = set()
    counts_by_nc = sibling_check_counts(contract['requirements'])
    for sid, rule in contract['requirements'].items():
        node = rule['node']
        doc = (documents or {}).get(node, {})
        source = 'work_results' if node in plan['atomic_gates'] else 'integration_results'
        meas = report.get(source, {}).get(node, {}).get('measurement', {})
        try:
            if contract.get('schema') == 'prism.design-contract/v2' and 'observation_window' not in rule:
                raise ValueError('v2 requirement requires explicit observation_window')
            _require(document_matches(doc, node, report) and meas.get('checks', {}).get(rule['check']) == 'Pass',
                     'unbound or missing measurement')
            verify_results(
                rule, doc['requirements'][sid], node, meas, archive, plan.get('measurement_tolerances', {}),
                grouped=True, rid=sid, sibling_count=counts_by_nc.get((node, rule['check']), 1),
            )
            if node not in checked:
                siblings = {k: r for k, r in contract['requirements'].items() if r['node'] == node}
                check_aggregates(siblings, doc['requirements'], meas.get('metrics', {}))
                checked.add(node)
        except (ValueError, KeyError, TypeError) as exc:
            blockers.append(f'{sid}: {exc}')
    try:
        view = contract['inspection']
        node = view['node']
        source = 'work_results' if node in plan['atomic_gates'] else 'integration_results'
        meas = report[source][node]['measurement']
        for key, name in inspection_targets(view):
            sha = meas['artifacts'][name]
            _require(measured_file(node, name, sha, meas, archive), f'unverified {key}')
            if key == 'gds':
                _require(sha == gds, 'wrong tapeout GDS')
    except (KeyError, TypeError, ValueError) as exc:
        blockers.append(f'inspection: {exc}')
    if adopted_pex is not None:
        adopted_diag = adopted_pex[2] if len(adopted_pex) >= 3 else None
        if (not isinstance(adopted_diag, dict) or adopted_diag.get('ok') is not True
                or adopted_diag.get('parse_errors')
                or adopted_diag.get('isomorphism_certified', True) is not True):
            detail = ', '.join(str(x) for x in ((adopted_diag or {}).get('parse_errors') or [])[:3]) or 'invalid netlist'
            blockers.append(f'pex_netlist: adopted SPICE netlist failed syntax or safety inspection: {detail}')
    if 'pex_policy' in contract:
        from .pex_netlist import evaluate_pex_policy
        policy = contract['pex_policy']
        target_node = adopted_pex[0] if (adopted_pex and adopted_pex[0]) else contract['inspection']['node']
        adopted_diag = adopted_pex[2] if (adopted_pex and len(adopted_pex) >= 3) else None
        ref_insp = None
        if ref_name := policy.get('reference_netlist'):
            source = 'work_results' if target_node in plan['atomic_gates'] else 'integration_results'
            meas = report.get(source, {}).get(target_node, {}).get('measurement', {})
            ref_meta = (archive.get('nodes') or {}).get(target_node, {}).get('files', {}).get(ref_name)
            ref_sha = ref_meta.get('sha256') if isinstance(ref_meta, dict) else None
            if not (ref_sha and measured_file(target_node, ref_name, ref_sha, meas, archive)):
                blockers.append(f'pex_policy: missing or unverified reference_netlist {ref_name}')
            else:
                ref_insp = (pex_inspections or {}).get(target_node, {}).get(ref_name)
        for err in evaluate_pex_policy(adopted_diag, policy, reference_inspection=ref_insp):
            blockers.append(f'pex_policy: {err}')
    return blockers


VERIFICATION_BOUNDARY_SCHEMA = 'prism.verification-boundary/v1'
VERIFICATION_BOUNDARY_AUTHORITY_RULE = (
    'mechanically_verified_obligations carry only completed deterministic integer/hash verdicts '
    '(status closed or failed) on their planned conditions; AI reviewers must not override closed '
    'or failed numeric verdicts on those measured points and must focus scrutiny on '
    'unassessed_or_excluded (including pending_or_unverified_numeric_obligations), verifier source '
    'blind spots, and unmodeled physical hazards.'
)


def _safe_sort_digest(value: Any) -> str:
    try:
        return digest(value)
    except (TypeError, ValueError):
        return repr(value)


def _is_hex64_lower(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def _is_hex40_lower(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 40 and all(c in '0123456789abcdef' for c in value)


def _build_boundary_pseudo_report(
    plan: dict[str, Any],
    layer0: dict[str, Any] | None,
    rev_ev: dict[str, Any],
    archive: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Validate archive provenance headers against layer0/plan and return pseudo_report for document_matches."""
    if not isinstance(archive, dict):
        return None
    arch_sha = _safe_sort_digest(archive)
    if not _is_hex64_lower(arch_sha):
        return None
    if isinstance(layer0, dict) and layer0.get('artifact_manifest_sha256'):
        if layer0['artifact_manifest_sha256'] != arch_sha:
            return None
    arch_frozen = archive.get('frozen_commit')
    arch_cand = archive.get('candidate_commit')
    arch_plan = archive.get('plan_sha256')
    arch_oracle = archive.get('oracle_tree_sha256')
    if not (_is_hex40_lower(arch_frozen) and _is_hex40_lower(arch_cand)
            and _is_hex64_lower(arch_plan) and _is_hex64_lower(arch_oracle)):
        return None
    if _is_hex40_lower(rev_ev.get('frozen_commit')) and rev_ev['frozen_commit'] != arch_frozen:
        return None
    if isinstance(layer0, dict):
        wt_ref = str(layer0.get('worktree_ref') or '').strip()
        cand_tail = wt_ref.rsplit('@', 1)[-1].strip() if '@' in wt_ref else wt_ref
        if _is_hex40_lower(cand_tail) and cand_tail != arch_cand:
            return None
        parent_hg1 = layer0.get('parent_hg1')
        parent_plan = parent_hg1.get('plan_sha256') if isinstance(parent_hg1, dict) else None
        if _is_hex64_lower(parent_plan) and parent_plan != arch_plan:
            return None
    oracle_amendments = layer0.get('oracle_amendments') if isinstance(layer0, dict) else None
    eff_plan = arch_plan
    if isinstance(oracle_amendments, list) and oracle_amendments:
        for amd in reversed(oracle_amendments):
            if isinstance(amd, dict) and _is_hex64_lower(amd.get('new_plan_sha256')):
                eff_plan = amd['new_plan_sha256']
                break
        last_amd = oracle_amendments[-1]
        if isinstance(last_amd, dict) and _is_hex64_lower(last_amd.get('new_oracle_tree_sha256')):
            if last_amd['new_oracle_tree_sha256'] != arch_oracle:
                return None
    elif 'schema' in plan:
        plan_sha = _safe_sort_digest(plan)
        if _is_hex64_lower(plan_sha) and plan_sha != arch_plan:
            return None
    if _is_hex64_lower(rev_ev.get('effective_plan_sha256')):
        eff_plan = rev_ev['effective_plan_sha256']
    if _is_hex64_lower(rev_ev.get('oracle_tree_sha256')) and rev_ev['oracle_tree_sha256'] != arch_oracle:
        return None
    pseudo_report = {
        'frozen_commit': arch_frozen,
        'candidate_commit': arch_cand,
        'plan_sha256': arch_plan,
        'effective_plan_sha256': eff_plan,
        'oracle_tree_sha256': arch_oracle,
        'artifact_manifest_sha256': arch_sha,
    }
    if not archive_matches(archive, pseudo_report, arch_sha):
        return None
    return pseudo_report


def summarize_verification_boundary(
    plan: Any,
    *,
    layer0: dict[str, Any] | None = None,
    obligation_results: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Purely separate mechanically verified obligations from unassessed/excluded regions."""
    if not isinstance(plan, dict) or not isinstance(plan.get('design_contract'), dict):
        return {}
    contract: dict[str, Any] = plan['design_contract']
    contract_schema = str(contract.get('schema') or 'prism.design-contract/v1')
    raw_reqs = contract.get('requirements')
    requirements: dict[str, Any] = raw_reqs if isinstance(raw_reqs, dict) else {}
    raw_obls = contract.get('obligations')
    obligations: list[Any] = raw_obls if isinstance(raw_obls, list) else []

    raw_rev_ev = layer0.get('review_evidence') if isinstance(layer0, dict) else None
    rev_ev: dict[str, Any] = raw_rev_ev if isinstance(raw_rev_ev, dict) else {}
    if isinstance(obligation_results, dict):
        eff_obl_results = {str(k): str(v) for k, v in obligation_results.items()}
    else:
        raw_obl_res = rev_ev.get('obligation_results')
        eff_obl_results = (
            {str(k): str(v) for k, v in raw_obl_res.items()}
            if isinstance(raw_obl_res, dict)
            else {}
        )
    raw_docs = rev_ev.get('documents')
    docs: dict[str, Any] = raw_docs if isinstance(raw_docs, dict) else {}
    raw_archive = rev_ev.get('archive')
    archive: dict[str, Any] | None = raw_archive if isinstance(raw_archive, dict) else None
    pseudo_report = _build_boundary_pseudo_report(plan, layer0, rev_ev, archive)

    unlinked_warnings = unlinked_obligation_warnings(plan)
    flagged_unlinked_ids = {
        str(w.get('obligation_id') or '')
        for w in unlinked_warnings
        if w.get('severity') in ('error', 'warning')
    }

    mechanically_verified: list[dict[str, Any]] = []
    pending_numeric: list[dict[str, Any]] = []
    structural_only: list[dict[str, Any]] = []
    seen_obligation_ids: set[str] = set()

    sorted_obligations = sorted(
        (item for item in obligations if isinstance(item, dict)),
        key=lambda item: (str(item.get('id') or ''), str(item.get('node') or ''), str(item.get('check') or '')),
    )
    for item in sorted_obligations:
        raw_id = str(item.get('id') or '')
        oid = f'contract:{raw_id}'
        if oid in seen_obligation_ids:
            continue
        seen_obligation_ids.add(oid)
        node = str(item.get('node') or '')
        check = str(item.get('check') or '')
        rid = item.get('requirement_id')
        has_nn_key = 'non_numeric_kind' in item or 'non_numeric_reason' in item
        has_valid_rid = (
            not has_nn_key
            and raw_id not in flagged_unlinked_ids
            and isinstance(rid, str)
            and rid in requirements
            and isinstance(requirements[rid], dict)
            and requirements[rid].get('node') == node
            and requirements[rid].get('check') == check
        )
        if has_valid_rid:
            assert isinstance(rid, str)
            rule: dict[str, Any] = requirements[rid]
            raw_conds = rule.get('conditions')
            conds: dict[str, Any] = raw_conds if isinstance(raw_conds, dict) else {}
            obs_win = rule.get('observation_window')
            win_kind = (
                obs_win['window_kind']
                if isinstance(obs_win, dict) and isinstance(obs_win.get('window_kind'), str)
                else None
            )
            status = eff_obl_results.get(oid, 'pending')
            is_mc = 'mc' in rule
            entry: dict[str, Any] = {
                'obligation_id': oid,
                'id': raw_id,
                'requirement_id': rid,
                'node': str(rule.get('node') or ''),
                'check': str(rule.get('check') or ''),
                'metric': str(rule.get('metric') or ''),
                'direction': str(rule.get('direction') or ''),
                'mode': str(rule.get('mode') or 'deterministic'),
                'unit': str(rule.get('unit') or ''),
                'scale': rule['scale'] if type(rule.get('scale')) is int else 1,
                'planned_condition_count': len(conds),
                'observation_window_kind': win_kind,
                'independent_verification_declared': bool(rule.get('independent_method')),
                'status': status,
            }
            doc = docs.get(node)
            if isinstance(doc, dict):
                if (
                    status in ('stale', 'unverified')
                    or pseudo_report is None
                    or archive is None
                    or rule.get('evidence') == 'prism_review.json'
                    or not document_matches(doc, node, pseudo_report)
                ):
                    entry['valid_measured_condition_count'] = 0
                else:
                    raw_doc_reqs = doc.get('requirements')
                    doc_reqs: dict[str, Any] = raw_doc_reqs if isinstance(raw_doc_reqs, dict) else {}
                    raw_rows = doc_reqs.get(rid)
                    rows: dict[str, Any] = raw_rows if isinstance(raw_rows, dict) else {}
                    try:
                        rule_sha: str | None = digest(rule)
                    except (TypeError, ValueError):
                        rule_sha = None
                    vector_sha: str | None = None
                    if rule.get('evidence_format') == 'condition-values/v1' and set(conds) <= set(rows):
                        try:
                            vector_sha = digest(condition_values(rule, rows))
                        except (KeyError, TypeError, ValueError):
                            vector_sha = None
                    arch_sha: str | None = None
                    if isinstance(rule.get('evidence'), str):
                        raw_an = archive.get('nodes')
                        arch_nodes: dict[str, Any] = raw_an if isinstance(raw_an, dict) else {}
                        raw_anode = arch_nodes.get(node)
                        arch_node: dict[str, Any] = raw_anode if isinstance(raw_anode, dict) else {}
                        raw_af = arch_node.get('files')
                        arch_files: dict[str, Any] = raw_af if isinstance(raw_af, dict) else {}
                        arch_meta = arch_files.get(rule['evidence'])
                        if (
                            isinstance(arch_meta, dict)
                            and arch_meta.get('relpath') == f"{node}/{rule['evidence']}"
                            and type(arch_meta.get('bytes')) is int
                            and arch_meta['bytes'] > 0
                            and _is_hex64_lower(arch_meta.get('sha256'))
                        ):
                            arch_sha = arch_meta['sha256']
                    approved_ideals = (
                        [i for i in rule['idealizations'] if type(i) is str]
                        if isinstance(rule.get('idealizations'), list)
                        else []
                    )
                    valid_count = 0
                    margins: dict[str, int] = {}
                    if rule_sha is not None and arch_sha is not None:
                        for cid in sorted(conds):
                            row = rows.get(cid)
                            if not isinstance(row, dict) or row.get('valid') is not True:
                                continue
                            if row.get('file') != rule.get('evidence'):
                                continue
                            row_sha = row.get('sha256')
                            if not _is_hex64_lower(row_sha):
                                continue
                            if rule.get('evidence_format') == 'condition-values/v1' and row_sha != vector_sha:
                                continue
                            if row_sha != arch_sha:
                                continue
                            used = row.get('idealizations')
                            if not isinstance(used, list) or not all(
                                type(i) is str and i in approved_ideals for i in used
                            ):
                                continue
                            if not observation_window_matches(rule.get('observation_window'), row.get('observed_window')):
                                continue
                            try:
                                if digest(row.get('point')) != digest(conds[cid]):
                                    continue
                                if row.get('contract_sha256') != rule_sha:
                                    continue
                                margin = (
                                    statistics(rule, row.get('samples'))
                                    if is_mc
                                    else _margin(rule, row.get('value'))
                                )
                            except (KeyError, TypeError, ValueError):
                                continue
                            if type(margin) is int:
                                valid_count += 1
                                margins[cid] = margin
                    entry['valid_measured_condition_count'] = valid_count
                    if margins:
                        worst_cid = min(margins, key=lambda k: (margins[k], k))
                        entry['worst_condition'] = worst_cid
                        if is_mc:
                            entry['margin_kind'] = 'mc_violation_count'
                            entry['worst_violation_margin'] = margins[worst_cid]
                        else:
                            entry['margin_kind'] = 'scaled_physical'
                            entry['worst_margin_scaled'] = margins[worst_cid]
            if status in ('closed', 'failed'):
                mechanically_verified.append(entry)
            else:
                pending_numeric.append(entry)
        elif (
            'requirement_id' not in item
            and item.get('non_numeric_kind') in NON_NUMERIC_OBLIGATION_KINDS
            and isinstance(item.get('non_numeric_reason'), str)
            and bool(item['non_numeric_reason'].strip())
            and raw_id not in flagged_unlinked_ids
        ):
            structural_only.append({
                'obligation_id': oid,
                'id': raw_id,
                'node': node,
                'check': check,
                'non_numeric_kind': str(item['non_numeric_kind']),
                'non_numeric_reason': str(item['non_numeric_reason']),
                'status': eff_obl_results.get(oid, 'pending'),
            })

    excluded_boundaries: list[dict[str, Any]] = []
    endpoint_justified_axes: list[dict[str, Any]] = []
    active_idealizations: list[dict[str, Any]] = []
    for rid in sorted(requirements):
        rule_obj = requirements[rid]
        if not isinstance(rule_obj, dict):
            continue
        r_node = str(rule_obj.get('node') or '')
        raw_excl = rule_obj.get('exclusions')
        excl_iter = raw_excl if isinstance(raw_excl, list) else ()
        for excl in excl_iter:
            if not isinstance(excl, dict):
                continue
            excluded_boundaries.append({
                'requirement_id': rid,
                'node': r_node,
                'point': excl.get('point'),
                'justification': str(excl.get('justification') or 'unspecified'),
                'reason': str(excl.get('reason') or ''),
            })
        raw_aj = rule_obj.get('axis_justifications')
        if isinstance(raw_aj, dict):
            for ax in sorted(raw_aj):
                aj_entry = raw_aj[ax]
                if not isinstance(aj_entry, dict):
                    continue
                endpoint_justified_axes.append({
                    'requirement_id': rid,
                    'node': r_node,
                    'axis': str(ax),
                    'justification': str(aj_entry.get('justification') or ''),
                    'reason': str(aj_entry.get('reason') or ''),
                })
        raw_ideals = rule_obj.get('idealizations')
        if isinstance(raw_ideals, list):
            for ideal in sorted({str(i) for i in raw_ideals if isinstance(i, str) and i}):
                active_idealizations.append({
                    'requirement_id': rid,
                    'node': r_node,
                    'idealization': ideal,
                })

    excluded_boundaries.sort(
        key=lambda r: (r['requirement_id'], _safe_sort_digest(r['point']), r['justification'], r['reason'])
    )
    per_corner_gaps = continuous_endpoint_warnings(plan)
    mech_closed = sum(1 for r in mechanically_verified if r['status'] == 'closed')
    mech_failed = sum(1 for r in mechanically_verified if r['status'] == 'failed')
    mech_open = len(pending_numeric)

    return {
        'schema': VERIFICATION_BOUNDARY_SCHEMA,
        'contract_schema': contract_schema,
        'authority_rule': VERIFICATION_BOUNDARY_AUTHORITY_RULE,
        'mechanically_verified_obligations': mechanically_verified,
        'unassessed_or_excluded': {
            'pending_or_unverified_numeric_obligations': pending_numeric,
            'per_corner_interior_gaps': per_corner_gaps,
            'excluded_boundaries': excluded_boundaries,
            'endpoint_only_justified_axes': endpoint_justified_axes,
            'active_idealizations': active_idealizations,
            'structural_only_obligations': structural_only,
            'unlinked_obligations': unlinked_warnings,
        },
        'counts': {
            'contract_bound_numeric_total': len(mechanically_verified) + len(pending_numeric),
            'mechanically_verified_total': len(mechanically_verified),
            'mechanically_closed': mech_closed,
            'mechanically_failed': mech_failed,
            'mechanically_open_or_pending': mech_open,
            'per_corner_interior_gaps': len(per_corner_gaps),
            'excluded_boundaries': len(excluded_boundaries),
            'endpoint_only_justified_axes': len(endpoint_justified_axes),
            'active_idealizations': len(active_idealizations),
            'structural_only_obligations': len(structural_only),
            'unlinked_obligations': len(unlinked_warnings),
        },
    }
