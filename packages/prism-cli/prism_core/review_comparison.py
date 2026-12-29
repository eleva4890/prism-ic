"""Separate immutable per-run evidence from cross-run numerical repeatability."""
from .canonical import canonical, digest
from .design_contract import _margin, condition_values


def _tree(value):
    if isinstance(value, dict):
        return {k: _tree(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_tree(v) for v in value]
    return value


def _reading(rule, old, new, tol):
    if 'mc' in rule or rule['direction'] in ('enum', 'eq') or not tol:
        return
    a, b = old['value'], new['value']
    if (type(a) is not int or type(b) is not int or type(tol) is not int
            or abs(b-a) > tol or (_margin(rule, a) < 0) != (_margin(rule, b) < 0)):
        raise ValueError('measurement tolerance exceeded or pass/fail changed')
    new['value'] = a


def _compare_vector(a, b, rule, old, new):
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
    left, right = first['files'][name], second['files'][name]
    # Compare bindings only after checking the original digest in its own run.
    for closure in b['documents'][node].get('closures', []):
        if closure.get('evidence') == name:
            if closure.get('sha256') != right['sha256']:
                raise ValueError('obligation evidence hash mismatch')
            closure['sha256'] = left['sha256']
    for row in new.values():
        secondary = row.get('independent', {})
        if secondary.get('file') == name:
            if secondary.get('sha256') != right['sha256']:
                raise ValueError('independent evidence hash mismatch')
            secondary['sha256'] = left['sha256']
    second['total_bytes'] += left['bytes'] - right['bytes']
    right.update(bytes=left['bytes'], sha256=left['sha256'])
    for row in new.values():
        row['sha256'] = left['sha256']


def compare_review(left, right, tolerances):
    """Only known numeric fields may move. Compare every other field including raw hashes."""
    a, b = (_tree(x['review_evidence']) for x in (left, right))
    for doc, layer in ((a, left), (b, right)):
        if not doc.get('archive') or digest(doc['archive']) != layer.get('artifact_manifest_sha256'):
            raise ValueError('review evidence archive does not match its manifest')
    for rid, rule in a['design_contract']['requirements'].items():
        node = rule['node']
        tol = tolerances.get(node + '.' + rule['metric'], 0)
        if not tol:
            continue
        old, new = (x['documents'][node]['requirements'][rid] for x in (a, b))
        if rule.get('evidence_format') == 'condition-values/v1':
            _compare_vector(a, b, rule, old, new)
        for cid in rule['conditions']:
            _reading(rule, old[cid], new[cid], tol)
            if 'independent' in old[cid]:
                _reading(rule, old[cid]['independent'], new[cid]['independent'], tol)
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
