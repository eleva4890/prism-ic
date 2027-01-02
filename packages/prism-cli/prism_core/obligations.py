"""Deferred checks are individual commitments, not aliases of their parent gate."""

from math import gcd
from .canonical import digest, fields

OBSERVATION_WINDOW_KINDS = ('interval', 'instant', 'static')
NON_NUMERIC_OBLIGATION_KINDS = (
    'structural_drc',
    'structural_lvs',
    'connectivity',
    'protocol_assertion',
    'artifact_presence',
)


def _unit_text(value):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value == value.strip()
        and len(value) <= 32
        and value.isprintable()
        and '\n' not in value
        and '\r' not in value
    )


def validate_observation_window(window, *, allow_static=True, require_static_reason=False):
    """Validate integer-only observation_window / observed_window specification."""
    if not isinstance(window, dict):
        raise ValueError('observation_window must be an object')
    kind = window.get('window_kind')
    if kind not in OBSERVATION_WINDOW_KINDS:
        raise ValueError(f'observation_window.window_kind must be one of {OBSERVATION_WINDOW_KINDS}')
    if not allow_static and kind == 'static':
        raise ValueError('observation_window.window_kind static is not allowed here')
    if kind == 'static':
        allowed_static = {'window_kind', 'reason'} if 'reason' in window else {'window_kind'}
        fields(window, allowed_static, 'observation_window')
        if 'reason' in window:
            reason = window['reason']
            if (
                not isinstance(reason, str)
                or reason != reason.strip()
                or not (4 <= len(reason) <= 240)
                or not reason.isprintable()
                or '\n' in reason
                or '\r' in reason
            ):
                raise ValueError('static observation_window.reason must be a printable string (4..240 chars)')
        elif require_static_reason:
            raise ValueError('v2 static observation_window requires explicit reason')
        return window
    if kind == 'interval':
        fields(window, {'window_kind', 'start_scaled', 'end_scaled', 'scale', 'unit'}, 'observation_window')
        start, end, scale = window['start_scaled'], window['end_scaled'], window['scale']
        if type(start) is not int or type(end) is not int or type(scale) is not int:
            raise ValueError('interval observation_window requires integer start_scaled, end_scaled, and scale')
        if scale <= 0 or start >= end:
            raise ValueError('interval observation_window requires scale > 0 and start_scaled < end_scaled')
        if not _unit_text(window['unit']):
            raise ValueError('interval observation_window requires a valid unit string')
        return window
    fields(window, {'window_kind', 'at_scaled', 'scale', 'unit'}, 'observation_window')
    at, scale = window['at_scaled'], window['scale']
    if type(at) is not int or type(scale) is not int:
        raise ValueError('instant observation_window requires integer at_scaled and scale')
    if scale <= 0:
        raise ValueError('instant observation_window requires scale > 0')
    if not _unit_text(window['unit']):
        raise ValueError('instant observation_window requires a valid unit string')
    return window


def normalize_evidence_ref(name) -> str:
    """Canonicalize an evidence identifier for collision checks (no stdlib path I/O)."""
    if not isinstance(name, str):
        return ''
    parts = [p for p in name.strip().replace('\\', '/').split('/') if p and p != '.']
    return '/'.join(parts).casefold()


def canonical_observation_window(window):
    """Return a gcd-reduced canonical observation_window dict for scale-invariant hashing."""
    validated = validate_observation_window(window, allow_static=True)
    kind = validated['window_kind']
    if kind == 'static':
        return {'window_kind': 'static'}
    if kind == 'interval':
        g = gcd(gcd(abs(validated['start_scaled']), abs(validated['end_scaled'])), validated['scale'])
        return {
            'window_kind': 'interval',
            'start_scaled': validated['start_scaled'] // g,
            'end_scaled': validated['end_scaled'] // g,
            'scale': validated['scale'] // g,
            'unit': validated['unit'],
        }
    g = gcd(abs(validated['at_scaled']), validated['scale'])
    return {
        'window_kind': 'instant',
        'at_scaled': validated['at_scaled'] // g,
        'scale': validated['scale'] // g,
        'unit': validated['unit'],
    }


def observation_window_matches(declared, observed) -> bool:
    """Compare declared and observed windows by exact integer cross-multiplication."""
    if declared is None:
        return True
    try:
        validate_observation_window(declared, allow_static=True)
    except ValueError:
        return False
    kind = declared['window_kind']
    if kind == 'static':
        if observed is None:
            return True
        try:
            validate_observation_window(observed, allow_static=True)
        except ValueError:
            return False
        return observed['window_kind'] == 'static'
    if observed is None:
        return False
    try:
        validate_observation_window(observed, allow_static=False)
    except ValueError:
        return False
    if observed['window_kind'] != kind or observed['unit'] != declared['unit']:
        return False
    if kind == 'interval':
        return bool(
            observed['start_scaled'] * declared['scale'] == declared['start_scaled'] * observed['scale']
            and observed['end_scaled'] * declared['scale'] == declared['end_scaled'] * observed['scale']
        )
    return bool(observed['at_scaled'] * declared['scale'] == declared['at_scaled'] * observed['scale'])


def sibling_check_counts(requirements):
    """Count requirements sharing each (node, check) pair for disambiguating observed_windows."""
    counts: dict[tuple[str, str], int] = {}
    if not isinstance(requirements, dict):
        return counts
    for r_obj in requirements.values():
        if not isinstance(r_obj, dict):
            continue
        key = (str(r_obj.get('node') or ''), str(r_obj.get('check') or ''))
        counts[key] = counts.get(key, 0) + 1
    return counts


def measurement_window_consistent(
    rule,
    rid,
    measurement,
    *,
    sibling_count=1,
    row_observed_window=None,
    check_row=False,
) -> bool:
    """Verify measurement['observed_windows'] agrees with rule declaration and review row window."""
    if not isinstance(measurement, dict) or 'observed_windows' not in measurement:
        return True
    obs_map = measurement['observed_windows']
    if obs_map is None:
        return True
    if not isinstance(obs_map, dict):
        return False
    decl_win = rule.get('observation_window') if isinstance(rule, dict) else None
    ck = rule.get('check') if isinstance(rule, dict) else None
    m_win = None
    has_m_win = False
    if isinstance(rid, str) and rid in obs_map:
        m_win = obs_map[rid]
        has_m_win = True
        try:
            m_canon = canonical_observation_window(m_win)
        except ValueError:
            return False
        if decl_win is not None and not observation_window_matches(decl_win, m_win):
            return False
        if sibling_count == 1 and isinstance(ck, str) and ck in obs_map:
            try:
                ck_canon = canonical_observation_window(obs_map[ck])
            except ValueError:
                return False
            if ck_canon != m_canon:
                return False
    elif isinstance(ck, str) and ck in obs_map:
        if sibling_count > 1 and isinstance(decl_win, dict) and decl_win.get('window_kind') != 'static':
            return False
        m_win = obs_map[ck]
        has_m_win = True
        try:
            m_canon = canonical_observation_window(m_win)
        except ValueError:
            return False
        if decl_win is not None and not observation_window_matches(decl_win, m_win):
            return False
    else:
        return True
    if check_row and has_m_win:
        if row_observed_window is not None:
            try:
                r_canon = canonical_observation_window(row_observed_window)
            except ValueError:
                return False
            if m_canon != r_canon:
                return False
        elif isinstance(decl_win, dict) and decl_win.get('window_kind') == 'static' and m_canon != {'window_kind': 'static'}:
            return False
    return True


def archive_matches(archive, report, archive_sha):
    keys = ('frozen_commit', 'candidate_commit', 'plan_sha256', 'oracle_tree_sha256')
    return bool(isinstance(archive, dict) and archive_sha and digest(archive) == archive_sha
                and archive_sha == report.get('artifact_manifest_sha256')
                and all(report.get(k) and archive.get(k) == report[k] for k in keys))


def measured_file(node, name, sha, measurement, archive):
    files = archive.get('nodes', {}).get(node, {}).get('files', {})
    meta = files.get(name, {})
    return bool(isinstance(sha, str) and len(sha) == 64 and meta.get('sha256') == sha
                and meta.get('relpath') == f'{node}/{name}' and meta.get('bytes', 0) > 0
                and measurement.get('artifacts', {}).get(name) == sha)


def contract_items(contract):
    """The qualified ID is part of the exact object hashed by the closure check."""
    return [dict(item, obligation_id='contract:' + item['id']) for item in contract.get('obligations', [])]


VALID_OBLIGATION_STATUSES = ('closed', 'failed', 'hold', 'stale', 'unverified')


def _expected_plan_sha(report):
    if not isinstance(report, dict):
        return None
    val = report.get('effective_plan_sha256') if 'effective_plan_sha256' in report else report.get('plan_sha256')
    return val if isinstance(val, str) and len(val) == 64 else None


def _safe_digest(value):
    try:
        return digest(value)
    except (ValueError, TypeError):
        return None


def document_matches(doc, node, report):
    expected_plan = _expected_plan_sha(report)
    return (isinstance(doc, dict) and doc.get('schema') == 'prism.review-measurements/v1'
            and doc.get('node') == node
            and expected_plan is not None
            and all(report.get(k) and doc.get(k) == report[k]
                    for k in ('candidate_commit', 'frozen_commit', 'oracle_tree_sha256'))
            and doc.get('plan_sha256') == expected_plan)


def _require_limit(ok, label):
    if not ok:
        raise ValueError('design_contract: ' + label)


def requirement_margin(rule, value):
    """Exact integer margin against a frozen design_contract requirement rule (no floats)."""
    if rule['direction'] == 'enum':
        _require_limit(type(value) in (int, str), 'unverified measurement')
        return 0 if value in rule['allowed_values'] else -1
    _require_limit(type(value) is int, 'unverified measurement')
    if rule['direction'] == 'range':
        return min(value - rule.get('min_scaled', rule['limit_scaled']), rule['max_scaled'] - value)
    delta = value - rule['limit_scaled']
    return {'max': -delta, 'min': delta, 'eq': -abs(delta)}[rule['direction']]


def requirement_mc_margin(rule, samples):
    """Fixed seed cohort, including failed trials. No post-selection or implicit yield claim."""
    mc = rule['mc']
    _require_limit(isinstance(samples, list) and len(samples) == mc['samples'], 'incomplete sample count')
    seen = set()
    violations = 0
    for sample in samples:
        _require_limit(isinstance(sample, dict) and sample.get('valid') is True, 'invalid or unconverged MC sample')
        seed = sample.get('seed')
        _require_limit(type(seed) is int and 0 <= seed - mc['first_seed'] < mc['samples']
                       and seed not in seen, 'replaced or duplicate MC seed')
        seen.add(seed)
        violations += requirement_margin(rule, sample.get('value')) < 0
    return mc['max_violations'] - violations


def _contract_requirement_status(rule, doc, node, measurement, archive, tolerances=None, *, sibling_count=1):
    """Evaluate a bound requirement strictly from frozen design_contract limits (order-independent)."""
    reqs = doc.get('requirements')
    rid = rule.get('__rid__')
    if not isinstance(reqs, dict) or rid not in reqs:
        return 'unverified'
    rule_clean = {k: v for k, v in rule.items() if k != '__rid__'}
    conditions = rule_clean.get('conditions')
    if not isinstance(conditions, dict) or not conditions:
        return 'unverified'
    rows = reqs[rid]
    if not isinstance(rows, dict) or set(rows) != set(conditions):
        return 'unverified'
    rule_digest = _safe_digest(rule_clean)
    if rule_digest is None:
        return 'unverified'
    vector_sha = None
    if rule_clean.get('evidence_format') == 'condition-values/v1':
        if not all(isinstance(rows.get(k), dict) and 'value' in rows[k] for k in conditions):
            return 'unverified'
        vector_sha = _safe_digest({
            'schema': 'prism.condition-values/v1',
            'contract_sha256': rule_digest,
            'values': {k: rows[k]['value'] for k in conditions},
        })
        if vector_sha is None:
            return 'unverified'

    has_stale = False
    has_unverified = False
    has_failed = False
    if not measurement_window_consistent(rule_clean, rid, measurement, sibling_count=sibling_count):
        has_unverified = True
    margins: dict[str, int] = {}
    for cid, point in sorted(conditions.items()):
        row = rows[cid]
        if not isinstance(row, dict):
            has_unverified = True
            continue
        if row.get('contract_sha256') != rule_digest:
            has_stale = True
            continue
        point_sha = _safe_digest(point)
        row_point_sha = _safe_digest(row.get('point'))
        if row.get('valid') is not True or point_sha is None or row_point_sha != point_sha:
            has_unverified = True
            continue
        used = row.get('idealizations')
        if not isinstance(used, list) or not all(i in rule_clean.get('idealizations', ()) for i in used):
            has_unverified = True
            continue
        ev_file = row.get('file')
        if (ev_file != rule_clean.get('evidence') or not isinstance(ev_file, str)
                or ev_file == 'prism_review.json'
                or not measured_file(node, ev_file, row.get('sha256'), measurement, archive)):
            has_unverified = True
            continue
        if vector_sha is not None and row.get('sha256') != vector_sha:
            has_unverified = True
            continue
        if (not observation_window_matches(rule_clean.get('observation_window'), row.get('observed_window'))
                or not measurement_window_consistent(
                    rule_clean, rid, measurement,
                    sibling_count=sibling_count,
                    row_observed_window=row.get('observed_window'),
                    check_row=True,
                )):
            has_unverified = True
            continue
        try:
            margin = (requirement_mc_margin(rule_clean, row.get('samples'))
                      if 'mc' in rule_clean else requirement_margin(rule_clean, row.get('value')))
        except (ValueError, KeyError, TypeError):
            has_unverified = True
            continue
        margins[cid] = margin
        if margin < 0:
            has_failed = True

    # Enforce independent verification on the worst condition when declared by the contract.
    if 'independent_method' in rule_clean and not has_stale and not has_unverified and len(margins) == len(conditions):
        worst_cid = min(margins, key=lambda k: (margins[k], k))
        worst_row = rows[worst_cid]
        node_files = archive.get('nodes', {}).get(node, {}).get('files', {})
        input_name = rule_clean.get('independent_input', worst_row.get('file'))
        if 'independent_input' in rule_clean:
            in_meta = node_files.get(rule_clean['independent_input'], {})
            prim_meta = node_files.get(rule_clean['evidence'], {})
            if (not isinstance(in_meta, dict) or not in_meta.get('sha256')
                    or not isinstance(prim_meta, dict)
                    or in_meta['sha256'] == prim_meta.get('sha256')
                    or in_meta['sha256'] == worst_row.get('sha256')
                    or (vector_sha is not None and in_meta['sha256'] == vector_sha)):
                has_unverified = True
        second = worst_row.get('independent')
        if not isinstance(second, dict):
            has_unverified = True
        elif second.get('contract_sha256') != rule_digest:
            has_stale = True
        else:
            sec_pt_sha = _safe_digest(second.get('point'))
            row_pt_sha = _safe_digest(worst_row.get('point'))
            sec_ideal = second.get('idealizations')
            sec_file = second.get('file')
            expected_in_sha = node_files.get(input_name, {}).get('sha256') if isinstance(node_files.get(input_name), dict) else None
            if (second.get('method') != rule_clean['independent_method']
                    or second.get('valid') is not True
                    or sec_pt_sha is None or sec_pt_sha != row_pt_sha
                    or not isinstance(sec_ideal, list)
                    or not all(i in rule_clean.get('idealizations', ()) for i in sec_ideal)
                    or second.get('command') != rule_clean.get('independent_cmd')
                    or not expected_in_sha or second.get('input_sha256') != expected_in_sha
                    or not isinstance(sec_file, str) or sec_file == 'prism_review.json'
                    or not measured_file(node, sec_file, second.get('sha256'), measurement, archive)
                    or not observation_window_matches(rule_clean.get('observation_window'), second.get('observed_window'))):
                has_unverified = True
            else:
                try:
                    other = (requirement_mc_margin(rule_clean, second.get('samples'))
                             if 'mc' in rule_clean else requirement_margin(rule_clean, second.get('value')))
                    tol = (tolerances or {}).get(f"{node}.{rule_clean['metric']}", 0)
                    if type(tol) is not int or tol < 0:
                        has_unverified = True
                    elif 'mc' in rule_clean:
                        if other < 0 or abs(other - margins[worst_cid]) > 0:
                            has_failed = True
                    elif rule_clean['direction'] == 'enum':
                        if other < 0 or second.get('value') != worst_row.get('value'):
                            has_failed = True
                    else:
                        if other < 0 or abs(second['value'] - worst_row['value']) > tol:
                            has_failed = True
                except (ValueError, KeyError, TypeError):
                    has_unverified = True

    # Fixed precedence independent of condition ID ordering.
    if has_stale:
        return 'stale'
    if has_failed:
        return 'failed'
    if has_unverified:
        return 'unverified'
    return 'closed'


def obligation_predicate_closed(
    oracle_obligation_pass: bool,
    check_pass: bool,
    archive_bound: bool,
    scope_bound: bool,
    contract_intact: bool,
    all_conditions_measured: bool,
    all_conditions_within_limit: bool,
) -> bool:
    """Pure strict-bool closure kernel mirrored in formal/hg2/HG2.lean."""
    return all(
        arg is True
        for arg in (
            oracle_obligation_pass,
            check_pass,
            archive_bound,
            scope_bound,
            contract_intact,
            all_conditions_measured,
            all_conditions_within_limit,
        )
    )


def no_new_finding_preserves_pending(
    prior_pending: bool,
    new_finding: bool,
    mechanical_closure: bool,
) -> bool:
    """NO_NEW_FINDING alone never clears an existing pending/hold state (mirrored in HG2.lean)."""
    if not all(type(x) is bool for x in (prior_pending, new_finding, mechanical_closure)):
        raise ValueError('no_new_finding_preserves_pending requires strict bool arguments')
    return bool(new_finding or (prior_pending and not mechanical_closure))


def obligation_next_open(
    new_finding: bool,
    mechanical_closure: bool,
) -> bool:
    """An obligation remains open unless there is no new finding AND mechanical closure holds (HG2.lean)."""
    if not all(type(x) is bool for x in (new_finding, mechanical_closure)):
        raise ValueError('obligation_next_open requires strict bool arguments')
    return bool(new_finding or not mechanical_closure)


def apply_audit_finding_to_hold(
    prior_status: str,
    *,
    new_finding_present: bool,
    closure_result: str,
) -> str:
    """Transition an obligation/hold status without allowing NO_NEW_FINDING or loss of closure to yield closed."""
    if prior_status not in VALID_OBLIGATION_STATUSES:
        raise ValueError(f'invalid prior_status: {prior_status!r}')
    if closure_result not in VALID_OBLIGATION_STATUSES:
        raise ValueError(f'invalid closure_result: {closure_result!r}')
    if type(new_finding_present) is not bool:
        raise ValueError('new_finding_present must be a strict bool')
    if closure_result == 'failed':
        return 'failed'
    remains_open = obligation_next_open(new_finding_present, closure_result == 'closed')
    if not remains_open:
        return 'closed'
    return 'hold' if (new_finding_present or prior_status == 'hold') else closure_result


def closure_status(item, *, report, documents, archive, archive_sha, contract=None, tolerances=None):
    """Only consume documents re-hashed from the node's measured archive by Runtime."""
    node, check = item['node'], item['check']
    key = item.get('obligation_id')
    archive_ok = bool(key and archive_matches(archive, report, archive_sha))
    if not archive_ok:
        return 'unverified'
    source = 'work_results' if node in report.get('work_results', {}) else 'integration_results'
    measurement = report.get(source, {}).get(node, {}).get('measurement', {})
    doc = (documents or {}).get(node, {})
    doc_ok = document_matches(doc, node, report)
    if not doc_ok:
        return 'stale' if doc else 'unverified'
    entries = doc.get('closures')
    if not isinstance(entries, list):
        return 'unverified'
    matches = [x for x in entries if isinstance(x, dict) and x.get('obligation_id') == key]
    if len(matches) != 1:
        return 'unverified'
    row = matches[0]
    expected_plan = _expected_plan_sha(report)
    row_ok = (expected_plan is not None
              and row.get('obligation_sha256') == digest(item) and row.get('check') == check
              and row.get('plan_sha256') == expected_plan
              and row.get('oracle_tree_sha256') == report['oracle_tree_sha256'])
    if not row_ok:
        return 'stale'
    name = row.get('evidence')
    evidence_ok = (isinstance(name, str) and name != 'prism_review.json'
                   and ('evidence' not in item or name == item['evidence'])
                   and measured_file(node, name, row.get('sha256'), measurement, archive))
    if not evidence_ok:
        return 'unverified'
    # The frozen oracle has to evaluate the specific criterion, too. A
    # Reviewer or host cannot mark an item complete in a free-text report.
    specific = measurement.get('checks', {}).get('closure:' + digest(item))
    if specific == 'Fail' or row.get('result') == 'Fail':
        return 'failed'
    oracle_ok = (specific == 'Pass' and row.get('result') == 'Pass')
    check_ok = (measurement['checks'].get(check) == 'Pass')
    if not (oracle_ok and check_ok):
        return 'unverified'
    # Numeric contract closure runs only AFTER all structural/oracle/binding checks pass.
    contract_intact = True
    all_measured = True
    all_within_limit = True
    has_rid = 'requirement_id' in item and item['requirement_id'] is not None
    if isinstance(contract, dict) and contract.get('schema') == 'prism.design-contract/v2':
        has_nn_any = 'non_numeric_kind' in item or 'non_numeric_reason' in item
        has_valid_nn = (
            item.get('non_numeric_kind') in NON_NUMERIC_OBLIGATION_KINDS
            and isinstance(item.get('non_numeric_reason'), str)
            and bool(item['non_numeric_reason'].strip())
        )
        if (has_rid and has_nn_any) or (not has_rid and not has_valid_nn):
            return 'unverified'
    if has_rid:
        rid = item['requirement_id']
        if not isinstance(rid, str) or not rid.strip() or not isinstance(contract, dict):
            return 'unverified'
        rule = (contract.get('requirements') or {}).get(rid)
        if not isinstance(rule, dict) or rule.get('node') != node or rule.get('check') != check:
            return 'unverified'
        if contract.get('schema') == 'prism.design-contract/v2' and 'observation_window' not in rule:
            return 'unverified'
        sib_counts = sibling_check_counts(contract.get('requirements'))
        contract_status = _contract_requirement_status(
            {**rule, '__rid__': rid}, doc, node, measurement, archive,
            tolerances=tolerances,
            sibling_count=sib_counts.get((node, check), 1),
        )
        contract_intact = (contract_status != 'stale')
        all_measured = (contract_status not in ('stale', 'unverified'))
        all_within_limit = (contract_status == 'closed')
        if contract_status != 'closed':
            return contract_status
    closed = obligation_predicate_closed(
        oracle_ok,
        check_ok,
        archive_ok and evidence_ok,
        doc_ok and row_ok,
        contract_intact,
        all_measured,
        all_within_limit,
    )
    return 'closed' if closed else 'unverified'
