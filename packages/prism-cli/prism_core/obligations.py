"""Deferred checks are individual commitments, not aliases of their parent gate."""

from .canonical import digest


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


def document_matches(doc, node, report):
    return (isinstance(doc, dict) and doc.get('schema') == 'prism.review-measurements/v1'
            and doc.get('node') == node
            and all(report.get(k) and doc.get(k) == report[k]
                    for k in ('candidate_commit', 'frozen_commit', 'oracle_tree_sha256'))
            and doc.get('plan_sha256') == report.get('effective_plan_sha256', report['plan_sha256']))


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


def _contract_requirement_status(rule, doc, node, measurement, archive):
    """Evaluate a bound requirement strictly from frozen design_contract limits (never AI formulas)."""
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
    rule_digest = digest(rule_clean)
    vector_sha = None
    if rule_clean.get('evidence_format') == 'condition-values/v1':
        if not all(isinstance(rows.get(k), dict) and 'value' in rows[k] for k in conditions):
            return 'unverified'
        vector_sha = digest({
            'schema': 'prism.condition-values/v1',
            'contract_sha256': rule_digest,
            'values': {k: rows[k]['value'] for k in conditions},
        })
    for cid, point in sorted(conditions.items()):
        row = rows[cid]
        if not isinstance(row, dict):
            return 'unverified'
        if row.get('contract_sha256') != rule_digest:
            return 'stale'
        if row.get('valid') is not True or digest(row.get('point')) != digest(point):
            return 'unverified'
        used = row.get('idealizations')
        if not isinstance(used, list) or not all(i in rule_clean.get('idealizations', ()) for i in used):
            return 'unverified'
        if row.get('file') != rule_clean.get('evidence'):
            return 'unverified'
        if not measured_file(node, row['file'], row.get('sha256'), measurement, archive):
            return 'unverified'
        if vector_sha is not None and row.get('sha256') != vector_sha:
            return 'unverified'
        try:
            margin = (requirement_mc_margin(rule_clean, row.get('samples'))
                      if 'mc' in rule_clean else requirement_margin(rule_clean, row.get('value')))
        except (ValueError, KeyError, TypeError):
            return 'unverified'
        if margin < 0:
            return 'failed'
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
    """Pure Boolean closure kernel mirrored in formal/hg2/HG2.lean."""
    return bool(
        oracle_obligation_pass
        and check_pass
        and archive_bound
        and scope_bound
        and contract_intact
        and all_conditions_measured
        and all_conditions_within_limit
    )


def no_new_finding_preserves_pending(
    prior_pending: bool,
    new_finding: bool,
    mechanical_closure: bool,
) -> bool:
    """NO_NEW_FINDING alone never clears an existing pending/hold state (mirrored in HG2.lean)."""
    return bool(new_finding or (prior_pending and not mechanical_closure))


def apply_audit_finding_to_hold(
    prior_status: str,
    *,
    new_finding_present: bool,
    closure_result: str,
) -> str:
    """Transition an obligation/hold status without allowing NO_NEW_FINDING to clear it."""
    if closure_result == 'failed':
        return 'failed'
    if new_finding_present:
        return 'hold'
    if closure_result == 'closed':
        return 'closed'
    return 'hold' if prior_status == 'hold' else closure_result


def closure_status(item, *, report, documents, archive, archive_sha, contract=None):
    """Only consume documents re-hashed from the node's measured archive by Runtime."""
    node, check = item['node'], item['check']
    key = item.get('obligation_id')
    if not key or not archive_matches(archive, report, archive_sha):
        return 'unverified'
    source = 'work_results' if node in report.get('work_results', {}) else 'integration_results'
    measurement = report.get(source, {}).get(node, {}).get('measurement', {})
    doc = (documents or {}).get(node, {})
    if not document_matches(doc, node, report):
        return 'stale' if doc else 'unverified'
    entries = doc.get('closures')
    if not isinstance(entries, list):
        return 'unverified'
    matches = [x for x in entries if isinstance(x, dict) and x.get('obligation_id') == key]
    if len(matches) != 1:
        return 'unverified'
    row = matches[0]
    if (row.get('obligation_sha256') != digest(item) or row.get('check') != check
            or row.get('plan_sha256') != report.get('effective_plan_sha256', report['plan_sha256'])
            or row.get('oracle_tree_sha256') != report['oracle_tree_sha256']):
        return 'stale'
    name = row.get('evidence')
    if (not isinstance(name, str) or name == 'prism_review.json'
            or ('evidence' in item and name != item['evidence'])
            or not measured_file(node, name, row.get('sha256'), measurement, archive)):
        return 'unverified'
    # The frozen oracle has to evaluate the specific criterion, too. A
    # Reviewer or host cannot mark an item complete in a free-text report.
    specific = measurement.get('checks', {}).get('closure:' + digest(item))
    if specific == 'Fail' or row.get('result') == 'Fail':
        return 'failed'
    if not (specific == 'Pass' and row.get('result') == 'Pass' and measurement['checks'].get(check) == 'Pass'):
        return 'unverified'
    # Numeric contract closure runs only AFTER all structural/oracle/binding checks pass.
    if 'requirement_id' in item and item['requirement_id'] is not None:
        rid = item['requirement_id']
        if not isinstance(rid, str) or not rid.strip() or not isinstance(contract, dict):
            return 'unverified'
        rule = (contract.get('requirements') or {}).get(rid)
        if not isinstance(rule, dict) or rule.get('node') != node or rule.get('check') != check:
            return 'unverified'
        return _contract_requirement_status({**rule, '__rid__': rid}, doc, node, measurement, archive)
    return 'closed'
