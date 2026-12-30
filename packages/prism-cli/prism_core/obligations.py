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


def closure_status(item, *, report, documents, archive, archive_sha):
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
    if specific == 'Pass' and row.get('result') == 'Pass' and measurement['checks'].get(check) == 'Pass':
        return 'closed'
    return 'unverified'
