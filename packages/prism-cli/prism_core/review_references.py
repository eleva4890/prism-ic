"""Display-only lookup of locations in Critic input. Never decides issue resolution."""
import re
from typing import Any

LABELS = {
    'present': '参照確認済み', 'partial': '一部確認済み', 'malformed': '参照書式が不明',
    'missing': '参照先が存在しない', 'unspecified': '根拠参照の記載なし', 'unavailable': '資料照合不能',
}

# The original v2 record did not retain these parts of the Critic input.
_CONTEXT = {'kickoff_comparison', 'checks', '00_kickoff', '01_negative_controls', 'assumptions',
            'human_intent', 'constraints', 'prior_critic_review', 'issues', 'planner_responses',
            'owner_baselines', 'prior_objections', 'prior_guards', 'condition_diff', 'assigned_model',
            'open_p0_ids', 'permission_count', 'decision_context'}
_WORD = r'[\w@-]+'
_PATH = re.compile(rf'{_WORD}(?:\.{_WORD}|\[{_WORD}\])*')


def _lookup(data: dict[str, Any], path: str, archived: bool) -> str:
    if path.startswith('/'):
        if re.search(r'~(?![01])', path):
            return 'malformed'
        parts = [p.replace('~1', '/').replace('~0', '~') for p in path[1:].split('/')]
    elif _PATH.fullmatch(path):
        parts = re.findall(_WORD, path)
    else:
        return 'malformed'
    if parts[:1] == ['facts'] and len(parts) > 1:
        parts = parts[1:]
    node: Any = data
    for i, part in enumerate(parts):
        if node is None:
            return 'unavailable'
        if isinstance(node, dict):
            if part not in node:
                if not archived and ((i == 0 and part in _CONTEXT) or (i == 1 and parts[0] == 'measured')):
                    return 'unavailable'
                return 'missing'
            node = node[part]
        elif isinstance(node, list):
            if re.fullmatch(r'0|[1-9][0-9]*', part):
                if int(part) >= len(node):
                    return 'missing'
                node = node[int(part)]
            else:
                matches = [x for x in node if isinstance(x, dict) and x.get('id') == part]
                if len(matches) != 1:
                    return 'malformed' if matches else 'missing'
                node = matches[0]
        else:
            return 'missing'
    return 'unavailable' if node is None else 'present'


def _locations(ref: str):
    for segment in ref.split(';'):
        # A trailing parenthesis may describe the file. Never search prose for plausible paths.
        value = segment.strip()
        if not value.startswith('/'):
            value = re.sub(r'\s+\([^()]*\)$', '', value)
            parts = re.split(r'\s+(?:/|vs)\s+', value)
            if len(parts) > 1 and all(_PATH.fullmatch(p) for p in parts):
                yield from parts
                continue
            group = re.fullmatch(r'([^\s,]+)\[([0-9]+(?:,[0-9]+)+)\](\.[\w.-]+)?', value)
            if group:
                start, indices, end = group.groups()
                for index in indices.split(','):
                    yield f'{start}[{index}]{end or ""}'
                continue
        yield value


def display_reference(it: dict[str, Any], ref: str, coverage: list | None) -> dict[str, Any]:
    """Consult the source round only, never the final ballot or the finding itself."""
    if it.get('iteration') == 0 and ref:
        return dict(reference_status='unavailable', reference_checks=[dict(path=ref, status='unavailable')])
    saved = it.get('review_material')
    data = {k: v for k, v in (saved or {}).items() if k in _CONTEXT or k == 'measured'}
    for key, alias in [('planner_blueprint', 'blueprint'), ('challenger_review', 'challenge'),
                       ('feasibility_evidence', 'feasibility'), ('walking_skeleton_evidence', ''),
                       ('oracle_audit_review', ''), ('snapshot_sha256', ''), ('iteration', '')]:
        if key in it:
            data[key] = it[key]
            if alias:
                data[alias] = it[key]
    measured = {**data.get('measured', {}), **it.get('measured', {})}
    if 'walking_skeleton_evidence' in it:
        measured['walking_skeleton_evidence'] = it['walking_skeleton_evidence']
    if saved is None and coverage is not None:
        measured['negative_coverage'] = coverage
    data['measured'] = measured
    checks = [{'path': path, 'status': _lookup(data, path, saved is not None)}
              for path in _locations(ref)] if ref else []
    statuses = {c['status'] for c in checks}
    if len(statuses) > 1 and 'present' in statuses:
        status = 'partial'
    else:
        status = next((s for s in ('present', 'malformed', 'unavailable', 'missing') if s in statuses), 'unspecified')
    return dict(reference_status=status, reference_checks=checks)
