"""Read-only, digest-bound dashboard documents. No file paths supplied by the client."""
from hashlib import sha256
from pathlib import Path
import re

from prism_core.canonical import digest

from .documents import parse_json

KINDS = ('hg1', 'reviewer_audit', 'hg2', 'hg2_detail')
SHA = re.compile(r'[0-9a-f]{64}')


def _file(report, kind, key):
    if kind not in KINDS or not SHA.fullmatch(key):
        raise ValueError('unknown dossier')
    path = Path(report)
    return path.with_name(path.name + '.' + kind + '.' + key + '.json')


def _identity(doc, kind):
    return dict(kind=kind, project=doc['project'], epoch=doc.get('epoch'),
                commit=doc['commit_sha'])


def publish_documents(target, doc, texts, manifest, ssot, write):
    """The progress file carries only the index. Publish it after the document files."""
    doc.pop('signing', None)
    index = dict(doc.get('dossier_index') or {})
    if 'hg2' in texts and ssot.get('dossier_detail'):
        texts = {**texts, 'hg2_detail': ssot['dossier_detail']}
    for kind, markdown in texts.items():
        identity = _identity(doc, kind)
        entry = {**identity, 'length': len(markdown), 'sha256': sha256(markdown.encode()).hexdigest()}
        payload = {**identity, 'markdown': markdown}
        if kind in ('hg1', 'hg2'):
            from .review_figures import safe_svg
            figures = {name: clean for name, svg in ssot.get('visuals', {}).items()
                       if re.fullmatch(r'[a-zA-Z0-9_-]+\.svg', name) and (clean := safe_svg(svg))}
            if figures:
                payload['visuals'] = figures
            if ssot.get('reader'):
                reader = ssot['reader']
                payload['reader'] = reader
                entry['tasks'] = reader['counts']
                entry['verdict'] = reader['status']
                entry['attention'] = reader['alerts'][0][:180] if reader['alerts'] else ''
            payload['review'] = {
                'status': ssot.get('overall_status'), 'reason': ssot.get('headline_reason'),
                'allowed': ssot.get('freeze_allowed' if kind == 'hg1' else 'tapeout_allowed'),
                'blockers': ssot.get('mechanical_blocker_count', len(ssot.get('hard_blockers', []))), 'pending': len(ssot.get('pending_checks', [])),
                'waivers': manifest.get('required_waiver_ids', []), 'oracle': (ssot.get('review_status') or {}).get('oracle'),
                'manifest_sha256': digest(manifest),
            }
        if kind == 'hg1':
            issues = ssot.get('review_dissent', [])
            owners = ssot.get('owner_assumptions', [])
            payload.update(issues=issues, owners=owners)
            status = ssot.get('review_status') or {}
            entry.update(issues=len(issues), owners=len(owners), selected=manifest.get('selected_iteration'),
                         acceptance=manifest.get('review_acceptance_sha256') or manifest.get('review_dissent_sha256'),
                         mechanical=status.get('mechanical'), independent=status.get('independent'),
                         recommendation=status.get('recommendation'))
            if type(manifest.get('review_dissent_count')) is int:
                entry['accept_count'] = manifest['review_dissent_count'] + len(owners)
        entry = {k: v for k, v in entry.items() if v is not None}
        payload['summary'] = entry.copy()
        entry['digest'] = digest(payload)
        write(_file(target, kind, entry['digest']), payload)
        index[kind] = entry
        if 'dossiers' in doc:
            doc['dossiers'].pop(kind, None)
    doc['dossier_index'] = index


def project_index(report):
    raw = report.get('dossier_index')
    result: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return result
    for kind in KINDS:
        entry = raw.get(kind)
        if not isinstance(entry, dict):
            continue
        identity = _identity(report, kind)
        if not all(entry.get(k) == v for k, v in identity.items()) or type(identity['epoch']) is not int:
            continue
        if not all(isinstance(entry.get(k), str) and SHA.fullmatch(entry[k]) for k in ('digest', 'sha256')):
            continue
        clean = {**identity, 'digest': entry['digest'], 'sha256': entry['sha256']}
        for key in ('issues', 'owners', 'accept_count', 'length', 'selected'):
            if type(entry.get(key)) is int and 0 <= entry[key] < 2**53:
                clean[key] = entry[key]
        for key in ('mechanical', 'independent', 'recommendation', 'acceptance'):
            if isinstance(entry.get(key), str) and len(entry[key]) <= 64:
                clean[key] = entry[key]
        tasks = entry.get('tasks')
        if (isinstance(tasks, dict) and set(tasks) == {'research','verify','decide','unknown'}
                and all(type(x) is int and 0 <= x < 2**53 for x in tasks.values())):
            clean['tasks'] = tasks
            for key in ('verdict', 'attention'):
                if isinstance(entry.get(key), str) and len(entry[key]) <= 180:
                    clean[key] = entry[key]
        result[kind] = clean
    return result


def document(report, view, kind):
    """Only read adjacent fixed-name records that match the active observation."""
    entry = view.get('dossier_index', {}).get(kind)
    if entry is None:
        legacy = view.get('dossiers', {}).get(kind)
        if legacy and kind in KINDS:
            return dict(kind=kind, markdown=legacy, partial=True, project=view.get('project'), commit=view.get('commit'))
        return None
    if not report:
        return None
    # The document includes figures and the full evidence appendix. Leave the
    # smaller general JSON limit intact for the progress index and formal inputs.
    file = _file(report, kind, entry['digest'])
    if file.is_symlink() or not file.is_file() or file.stat().st_size > 64 * 1024**2:
        return None
    payload = parse_json(file.read_bytes())
    if not isinstance(payload, dict) or digest(payload) != entry['digest']:
        return None
    if payload.get('summary') != {k: v for k, v in entry.items() if k != 'digest'}:
        return None
    if any(payload.get(k) != entry.get(k) for k in ('kind', 'project', 'epoch', 'commit')):
        return None
    text = payload.get('markdown')
    if not isinstance(text, str) or len(text) != entry.get('length') or sha256(text.encode()).hexdigest() != entry['sha256']:
        return None
    return {**{k: payload[k] for k in ('kind', 'project', 'epoch', 'commit', 'markdown', 'issues', 'owners', 'review', 'visuals', 'reader')
               if k in payload}, 'summary': entry, 'partial': False}
