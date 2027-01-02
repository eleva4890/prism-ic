"""Derived HG1 review facts. No free-text inference or I/O."""
from typing import Any

from .canonical import digest, fields
from .review_references import display_reference

CRITIC_TEXT_LIMIT = 1024


def review_line(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.replace('　', ' ').isprintable():
        raise ValueError(f'{label} must be a nonempty single line of at most {limit} characters')
    return value


def review_strings(values, label, *, max_items=16):
    if not isinstance(values, list) or len(values) > max_items:
        raise ValueError(f'invalid {label}')
    return [review_line(v, label, 480) for v in values]


Row = dict[str, Any]


def kickoff_comparison(plan: Row | None, graph: Row | None, contract: Row | None, intent: Row | None) -> Row:
    """Declared obligations and expected Work receipt keys, never a receipt or a verdict."""
    works = (graph or {}).get('works') or {}
    upstream = []
    for work in sorted((plan or {}).get('atomic_gates') or {}):
        binds = works.get(work, {}).get('bind_upstream_works')
        # Only bind ancestry propagates design hashes. Unlock edges just constrain scheduling.
        if not isinstance(binds, list) or not all(isinstance(w, str) and w for w in binds):
            binds = None
        upstream.append({
            'work': work, 'state': 'unavailable' if binds is None else ('declared' if binds else 'none'),
            'declared_dependencies': binds,
            'receipt_inputs': None if binds is None else [f'{w}.@design' for w in binds],
        })
    interviewed = intent if intent and not intent.get('interview_skipped') else None
    return {
        'contract': {k: contract[k] for k in ('must', 'C_if', 'interfaces', 'ports', 'kickoff_requirement')
                     if k in contract} if isinstance(contract, dict) else None,
        'hard_specs': [s for s in interviewed['specifications'] if s['tier'] == 'hard'] if interviewed else None,
        'non_negotiable': interviewed['tradeoff_hierarchy']['non_negotiable'] if interviewed else None,
        'upstream': upstream,
    }


def gates(plan: Row | None) -> dict[str, Row]:
    plan = plan or {}
    result = dict(plan.get('atomic_gates') or {})
    cfg = plan.get('integration_gate') or {}
    nodes = (plan.get('dag') or {}).get('integration_nodes') or []
    if cfg:
        for node in nodes or [cfg.get('node')]:
            if node and (not cfg.get('node') or cfg['node'] == node):
                result[node] = cfg
    return result


def negative_coverage(plan: Row | None, controls: Row | None) -> list[Row]:
    """Report only observed Fail checks. Missing diagnostics never imply a pass."""
    rows = []
    results = (controls or {}).get('results', {})
    for work, spec in sorted(((plan or {}).get('atomic_gates') or {}).items()):
        required = set(spec.get('required_checks') or [])
        seen, observed = set(), set()
        row = results.get(work, {})
        for sample, key, scope in [(row, 'bad_failed_checks', required), *[
            (sub, 'failed_checks', {name}) for name, sub in (row.get('checks') or {}).items()
        ]]:
            if sample.get('bad') not in ('Pass', 'Fail') or not isinstance(sample.get(key), list):
                continue
            observed.update(scope & required)
            if sample['bad'] == 'Fail':
                seen.update(sample[key])
        observed.update(required & seen)
        rows.append(dict(work=work, required=sorted(required), failed=sorted(required & seen),
                         not_observed=sorted(observed - seen), unknown=sorted(required - observed)))
    return rows


def resolve_reference(current: Row, ref: str) -> bool:
    if not isinstance(ref, str) or not ref or ref != ref.strip() or len(ref) > 256:
        return False
    parts = ([token.replace('~1', '/').replace('~0', '~') for token in ref[1:].split('/')]
             if ref.startswith('/') else ref.split('.'))
    direct = ('walking_skeleton_evidence', 'feasibility_evidence', 'planner_blueprint',
              'oracle_audit_review')
    if not ((len(parts) >= 2 and parts[0] in direct) or
            (len(parts) >= 3 and parts[:2] == ['measured', 'oracle_controls'])):
        return False
    node: Any = current
    for part in parts:
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isascii() and part.isdigit() and str(int(part)) == part and int(part) < len(node):
            node = node[int(part)]
        else:
            return False
    if parts[0] == 'measured':
        # Only the Work control report and its recorded outcomes are measurement evidence.
        if parts[2] in ('present', 'passed'):
            return len(parts) == 3 and isinstance(node, bool)
        if parts[2] == 'checks' and len(parts) >= 4:
            tail = parts[2:]
        elif parts[2] == 'results' and len(parts) >= 4:
            tail = parts[4:]
        else:
            return False
        per_check = tail[:1] == ['checks'] and len(tail) >= 2
        if per_check:
            tail = tail[2:]
        if not tail:
            return isinstance(node, dict) and any(node.get(k) in ('Pass', 'Fail') for k in ('good', 'bad'))
        if tail in (['bad'], ['good']):
            return isinstance(node, str) and bool(node.strip())
        if tail[0] != ('failed_checks' if per_check else 'bad_failed_checks'):
            return False
        if len(tail) == 1:
            return isinstance(node, list) and all(isinstance(k, str) and k.strip() for k in node)
        return len(tail) == 2 and isinstance(node, str) and bool(node.strip())
    if not node and isinstance(node, (dict, list)):
        return False
    return node is not None and not (isinstance(node, str) and not node.strip())


def closure_items(rounds: list[Row], plan: Row | None, incomplete: Row) -> tuple[list[Row], list[Row]]:
    allowed = gates(plan)
    has_dc = isinstance(plan, dict) and isinstance(plan.get('design_contract'), dict)
    required, notes = [], []
    for it in rounds + ([incomplete] if incomplete else []):
        for role in ('critic_review', 'challenger_review'):
            review = it.get(role, {})
            for position, item in enumerate(review.get('hg2_closure_items', []), 1):
                node, check = item['node'].strip(), item['check'].strip()
                if it is incomplete or check not in allowed.get(node, {}).get('required_checks', []):
                    notes.append({**item, 'iteration': it['iteration'], 'role': role})
                else:
                    # A check is a routing address. Distinct concerns can share it.
                    clean_item = item if has_dc else {k: v for k, v in item.items() if k != 'requirement_id'}
                    key = f"{role}:{it['iteration']}:{position}:{clean_item['id']}"
                    required.append(dict(clean_item, node=node, check=check, obligation_id=key,
                                         iteration=it['iteration'], role=role))
            for note in review.get('unconfirmed_items', []):
                notes.append(dict(iteration=it['iteration'], role=role, summary=note))
    return required, notes


def validate_challenger_replies(ch: Row, ids: set[str], it: Row) -> None:
    """Only the author can reassess an objection. Never infer resolution from silence."""
    answered = set()
    for reply in ch.get('prior_issue_reviews', []):
        fields(reply, {'issue_id', 'reason', 'disposition', 'evidence_ref'}, 'Challenger answer')
        key = reply['issue_id']
        if key not in ids or key in answered or reply['disposition'] not in ('resolved', 'unresolved', 'needs_human'):
            raise ValueError('unknown or duplicate challenger issue or invalid disposition')
        review_line(reply['reason'], 'reason', 600)
        review_line(reply['evidence_ref'], 'reference', 256)
        if reply['disposition'] == 'resolved' and not resolve_reference(it, reply['evidence_ref']):
            raise ValueError('unbound Challenger resolution')
        answered.add(key)


def review_dissent(record: Row, macro: bool, coverage: list[Row] | None = None) -> list[Row]:
    """Keep every origin. Only the corresponding completed reviewer can close an issue."""
    rounds = record['iterations']
    partial = record.get('interruption', {})
    issues: list[Row] = []

    def add(role: str, it: Row, ident: str, scope: str, text: str, *, ref: str = '', severity: str = 'P0',
            edit: bool = False, fixture: str = '') -> None:
        number = it['iteration']
        key = f'{role}:{number}:{ident}'
        if any(old['issue_id'] == key for old in issues):
            raise ValueError('duplicate review issue ID')
        status = 'interrupted' if it is partial else 'unresolved'
        # Recommendations and boolean objections have no citation field in their ballot.
        reference = (display_reference(it, ref, coverage) if role in ('critic', 'oracle')
                     else {'reference_status': 'missing'})
        issues.append(dict(issue_id=key, source_id=ident, iteration=number, role=role, scope=scope,
                           summary=text, severity=severity, evidence_ref=ref, required_bad_fixture=fixture,
                           **reference,
                           requires_repo_edit=edit, state=status))

    prior = record.get('prior_issues', [])
    if not isinstance(prior, list) or [p['id'] for p in prior] != record.get('prior_issue_ids', []):
        raise ValueError('handoff must include the original P0 issues')
    for p in prior:
        fields(p, {'id', 'scope', 'summary'} | ({'evidence_ref'} if 'evidence_ref' in p else set()), 'prior P0')
        ref = review_line(p['evidence_ref'], 'prior reference', 256) if 'evidence_ref' in p else ''
        add('critic', {'iteration': 0}, p['id'], review_line(p['scope'], 'scope', 64),
            review_line(p['summary'], 'summary', CRITIC_TEXT_LIMIT), ref=ref)
    for it in rounds + ([partial] if partial else []):
        num = it['iteration']
        ch = it.get('challenger_review', {})
        cr = it.get('critic_review', {})
        oa = it.get('oracle_audit_review', {})
        ids = {x['issue_id'] for x in issues if x['role'] == 'challenger'}
        # The interruption stores only the revision and partial ballots. Its
        # references still address the measured inputs retained on round one.
        context = it
        if it is partial and rounds:
            context = {**it, **{k: rounds[0][k] for k in (
                'walking_skeleton_evidence', 'feasibility_evidence', 'measured', 'oracle_audit_review'
            ) if k in rounds[0]}}
        validate_challenger_replies(ch, ids, context)
        if it is not partial:
            for item in issues:
                if item['iteration'] != num - 1:
                    continue
                role = item['role']
                if role not in ('critic', 'challenger'):
                    continue
                identity = item['source_id'] if role == 'critic' else item['issue_id']
                ballot = cr if role == 'critic' else ch
                reply = next((r for r in ballot.get('prior_issue_reviews', []) if r['issue_id'] == identity), None)
                if reply:
                    item['review_reply'] = reply
                    if reply['disposition'] == 'resolved':
                        item['state'] = 'resolved'
                elif ballot['verdict'] in ('PASS', 'APPROVE'):
                    item['state'] = 'disappeared'
        if ch and (ch['verdict'] == 'REVISE' or not ch['work_convergence_ok']):
            for i, text in enumerate(ch.get('kickoff_blockers') or ch['concerns'] or [ch['steelman_summary']], 1):
                add('challenger', it, str(i), 'architecture', text, edit=ch.get('requires_repo_edit', False))
        if cr:
            for p in cr['p0_loopholes']:
                add('critic', it, p['id'], p['scope'], p['summary'], ref=p.get('evidence_ref', ''),
                    edit=cr.get('requires_repo_edit', False))
            if cr['verdict'] == 'REJECT' and not cr['p0_loopholes'] and not any(
                    r['disposition'] != 'resolved' for r in cr.get('prior_issue_reviews', [])):
                add('opinion', it, 'reject', 'critic', cr['rationale'], edit=cr.get('requires_repo_edit', False))
            if macro and not cr['macro_guards_verified']:
                add('macro', it, 'guards', 'prior epoch', cr['rationale'])
        for finding in (oa.get('findings', []) if num == 1 else []):
            if finding['severity'] in ('P0', 'P1'):
                add('oracle', it, finding['id'], finding['target_file'], finding['loophole'],
                    severity=finding['severity'], edit=True, fixture=finding['required_bad_fixture'])
    lookup = {item['issue_id']: item for item in issues
              if item['iteration'] == 1 or (item['iteration'] == 0 and item['state'] != 'resolved')}
    for response in record.get('planner_responses', []):
        fields(response, {'issue_id', 'response', 'evidence_ref', 'explanation'}, 'planner response')
        target = lookup.pop(response['issue_id'], None)
        if not target or response['response'] not in ('revised', 'rebutted', 'deferred', 'unresolved'):
            raise ValueError('invalid or duplicate planner response')
        review_line(response['explanation'], 'explanation', 600)
        if not isinstance(response['evidence_ref'], str) or len(response['evidence_ref']) > 256:
            raise ValueError('invalid response reference')
        target['planner_response'] = response
    if lookup and record['reconsideration'] in ('completed', 'response_only'):
        raise ValueError('planner must answer every first-round objection')
    return issues


def owner_assumptions(record: Row) -> list[Row]:
    """A validated request survives revision, removal and interrupted deliberation."""
    grouped: dict[tuple[str, str, str], Row] = {}
    selected = record['selected_iteration']
    selected_ids = set()
    partial = record.get('interruption', {})
    for it in record['iterations'] + ([partial] if partial else []):
        for asm in it.get('planner_blueprint', {}).get('assumptions_and_exclusions', []):
            key = asm['id'], asm['scope'], asm['summary']
            group = grouped.setdefault(key, dict(id=key[0], scope=key[1], summary=key[2], occurrences=[]))
            accepted, verify = asm['accepted_at_hg1'], asm['must_verify_in_work']
            group['occurrences'].append(dict(iteration=it['iteration'], interrupted=it is partial,
                                             accepted_at_hg1=accepted, must_verify_in_work=verify))
            if it is not partial and it['iteration'] == selected:
                selected_ids.add(key[0])
                group['selected_state'] = ('accepted_and_verify' if accepted and verify else 'accepted' if accepted
                                           else 'verify_in_work' if verify else 'pending')
    requests = []
    for group in grouped.values():
        if any(not o['accepted_at_hg1'] and not o['must_verify_in_work'] for o in group['occurrences']):
            group.setdefault('selected_state', 'changed' if group['id'] in selected_ids else 'removed')
            requests.append(group)
    return requests


def acceptance_digest(card: Row) -> str | None:
    if card['action'] == 'Approve':
        if card.get('owner_assumption_count'):
            return card['review_acceptance_sha256']
        if card.get('review_dissent_count'):
            return card['review_dissent_sha256']
    return None


def manifest_review(gate: Row) -> Row:
    items = gate['review_dissent']
    owners = gate.get('owner_assumptions', [])
    extra = {}
    if owners:
        extra = dict(owner_assumption_count=len(owners),
                     review_acceptance_sha256=digest(dict(review_dissent=items, owner_assumptions=owners)))
    return {**extra, 'review_dissent_sha256': digest(items),
            'review_dissent_count': sum(i['state'] != 'resolved' for i in items),
            'selected_iteration': gate['selected_iteration'],
            'reconsideration': gate['reconsideration'],
            'oracle_audit_requested': gate['oracle_audit_requested']}
