"""Read-only joins for human review. No row here is an approval input."""

from __future__ import annotations

from .i18n import tr
from .review_measurements import contract_results, execution_status as execution_status, manifest_layer, traced_results
from collections import Counter
import os
from pathlib import Path
import re

from prism_core.canonical import digest

from .documents import parse_json


def _object(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError('invalid supplemental document')
    doc = parse_json(path.read_bytes())
    if not isinstance(doc, dict):
        raise ValueError('expected object')
    # Use the same JSON subset as the existing progress publisher.
    digest(doc)
    return doc


def _epoch(doc):
    return doc.get('epoch', doc.get('parent_hg1', {}).get('epoch'))


def _read_bundle(folder, gate, current, parent=False):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError('invalid folder')
    doc = _object(folder / (gate.lower() + '_manifest.json'))
    if (
        ('parent_hg1' in doc) != (gate == 'HG2')
        or doc.get('project') != current['project']
        or type(_epoch(doc)) is not int
        or _epoch(doc) != _epoch(current)
        or doc.get('gate', gate) != gate
    ):
        raise ValueError('unrelated review')
    if gate == 'HG2':
        # Historical HG2 graphs are not bound by the manifest. Compare only
        # the embedded, original Layer-0 results, never an adjacent graph.
        if not doc.get('candidate_id') or not isinstance(doc['layer0_ci']['must_checks'], list):
            raise ValueError('missing candidate')
        return doc, {}
    graph = _object(folder / 'evidence_graph.json')
    if (
        digest(graph) != doc['evidence_graph_sha256']
        or graph['project'] != doc['project']
        or graph['epoch'] != doc['epoch']
        or graph['meta']['gate_stage'] != 'HG1'
    ):
        raise ValueError('wrong graph')
    if parent:
        ref = current['parent_hg1']
        if digest(doc) != ref['manifest_sha256'] or doc['plan_sha256'] != ref['plan_sha256']:
            raise ValueError('unrelated freeze')
        evidence = current['layer0_ci'].get('review_evidence') or {}
        if evidence and (
            evidence.get('frozen_commit') != doc['commit_sha']
            or evidence.get('signoff_plot_plan_sha256') != doc.get('signoff_plot_plan_sha256')
        ):
            raise ValueError('measurement freeze mismatch')
        for node, recorded in evidence.get('documents', {}).items():
            if recorded['node'] != node or recorded['candidate_commit'] != current['worktree_ref']:
                raise ValueError('measurement candidate mismatch')
    return doc, graph


def _unique(rows, key):
    keys = [key(r) for r in rows]
    counts = Counter(keys)
    return {k: row for k, row in zip(keys, rows) if counts[k] == 1 and k}


def trace(graph, layer=None, coverage_rows=()):
    """Only explicit, fully qualified work/check bindings can join two gates."""
    tables = graph['tables']
    measurements = contract_results(layer, coverage_rows)
    coverage = _unique(tables['spec_coverage'], lambda r: r['spec_id'])
    specs = tables['target_specs']
    ids = Counter(s['id'] for s in specs)
    checks = (layer or {}).get('must_checks', [])
    check_map = _unique(checks, lambda c: c['contract_id'] + '.' + c['metric'])
    plots = (layer or {}).get('review_evidence', {}).get('plots', [])
    out = []
    for spec in specs:
        sid = spec['id']
        cov = coverage.get(sid, {}) if ids[sid] == 1 else {}
        bindings = cov.get('bindings', [])
        if not all(
            isinstance(spec.get(k), str) for k in ('id', 'parameter', 'limit_text', 'direction', 'tier', 'unit')
        ):
            raise ValueError('missing specification')
        if not isinstance(bindings, list) or not all(isinstance(b, str) for b in bindings):
            raise ValueError('invalid binding')
        row = dict(spec=spec, bindings=bindings, registered=cov.get('bound') is True, results=[])
        for ref in bindings:
            if layer is None or not ref.startswith('plan:') or cov.get('binding_mode') != 'explicit':
                continue
            key = ref[5:]
            full_name, _, corner = key.partition('@')
            chk = check_map.get(full_name)
            if not chk or not cov.get('bound'):
                row['results'].append(dict(key=key, status='検査記録なし・対応未確認'))
                continue
            state = execution_status(layer, chk, coverage_rows)
            if state not in ('検査合格', '検査未達'):
                row['results'].append(dict(key=key, status=state))
                continue
            links = []
            for i, plot in enumerate(plots, 1):
                cfg = plot['spec']
                if (cfg['node'], cfg['check']) == (chk['contract_id'], chk['metric']):
                    if corner and corner not in plot.get('traces', {}):
                        continue
                    links.append(
                        dict(
                            id=cfg['id'],
                            index=i,
                            status=plot['status'],
                            metric=cfg['metric'],
                            unit=cfg['unit'],
                            worst=plot.get('worst'),
                            margin=plot.get('margin'),
                            condition=plot.get('condition'),
                        )
                    )
            if measurements and spec['tier'] == 'hard':
                matches = list(traced_results(measurements, sid, chk, corner, links, key, state))
                row['results'].extend(matches or [dict(key=key, status='検証範囲の対応未確認')])
                continue
            if corner:
                # worst_corner is sometimes the planned list. A matching raw
                # series is a navigation link, not a per-corner verdict.
                row['results'].append(
                    dict(
                        key=key,
                        status='指定条件の系列あり・個別合否未確認' if links else '指定条件の実行は未確認',
                        plots=links,
                    )
                )
                continue
            row['results'].append(
                dict(
                    key=key,
                    status=state,
                    value=chk['worst_measured'],
                    condition=chk['worst_corner'],
                    ci=chk.get('ci_ref'),
                    plots=links,
                    margin=chk.get('margin'),
                    limit=chk.get('must_limit'),
                )
            )
        out.append(row)
    return out


def _facts(m, graph):
    """Select stable identities from the recorded contract, not REQ:nn or display order."""
    facts = {}
    if graph:
        facts['評価対象', '審査候補'] = m['commit_sha']
        for field, name in [
            ('freeze_allowed', '着工審査可否'),
            ('overall_status', '審査状態'),
            ('review_acceptance_sha256', '一括受容対象'),
            ('review_dissent_sha256', '監査異議'),
            ('reviewer_verdict', '独立監査の意見'),
        ]:
            facts['審査', name] = m.get(field)
        for r in graph['meta']['review'].get('owner_assumptions', []):
            facts.setdefault(('未確定前提', r['id']), []).append(r)
        for r in graph['tables'].get('specs', []):
            facts['成立性', r['id']] = r
        for r in graph['tables'].get('alternatives', []):
            facts['方式', r['option_id']] = r
        for key, label in [
            ('process_pdk', 'PDK'),
            ('oracle_tree_sha256', '検証器'),
            ('plan_sha256', '検証計画'),
            ('compute_budget', '計算上限'),
        ]:
            facts['環境・計画', label] = m.get(key)
        for s in trace(graph):
            spec = s['spec']
            facts['仕様', spec['id']] = spec
            facts['検証先', spec['id']] = sorted(s['bindings'])
        for i in graph['meta']['review'].get('review_dissent', []):
            facts['異議', i['issue_id']] = {k: i.get(k) for k in ('scope', 'summary', 'state')}
        for r in graph['tables'].get('axis_reserves', []):
            facts['物理予算', r['axis']] = r
        return facts
    facts['評価対象', '候補'] = [m['candidate_id'], m.get('worktree_ref')]
    facts['凍結元', 'HG1'] = m['parent_hg1']
    l0 = m['layer0_ci']
    facts['審査', '必須検査'] = l0.get('all_can_tapeout')
    facts['審査', '停止理由'] = l0.get('hard_blockers')
    facts['審査', '裁定段階'] = m.get('escalation_state')
    facts['予算', '計算実績'] = l0.get('budget_accounting')
    facts['検証環境', '公式CI実行'] = l0.get('official_ci_run_id')
    facts['監査記録', '独立監査票'] = m.get('layer1_reviewer', {}).get('audit_sha256')
    for wid in m.get('required_waiver_ids', []):
        facts['例外受容', wid] = '受容が必要'
    for item in l0.get('nodes', []):
        for c in item.get('check_bindings', []):
            facts['検証範囲', item['id'] + '.' + c['check']] = {
                k: c.get(k) for k in ('planned', 'executed', 'failed')
            }
            facts['対象・テストベンチ', item['id'] + '.' + c['check']] = [c.get('dut_sha256'), c.get('tb_sha256')]
    for c in l0['must_checks']:
        key = c['contract_id'] + '.' + c['metric']
        facts['必須条件', key] = c['must_limit']
        facts['検査記録', key] = [c['worst_corner'], c['worst_measured'], c['margin'], c['passed']]
    for plot in l0.get('review_evidence', {}).get('plots', []):
        q = plot['spec']
        key = q['node'] + '.' + q['check'] + '/' + q['id']
        facts['測定条件', key] = q
        facts['特性', key] = {k: plot.get(k) for k in ('worst', 'margin', 'condition', 'status')}
    for issue_id in m.get('layer1_reviewer', {}).get('p0_ids', []):
        facts['監査指摘', issue_id] = 'P0'
    for f in m.get('layer1_reviewer', {}).get('findings', []):
        if f.get('id'):
            facts['監査指摘', f['id']] = f
    return facts


def changes(previous, current):
    old, new = _facts(*previous), _facts(*current)
    rows = []
    for k in sorted(old.keys() | new.keys()):
        if k in old and k in new and old[k] == new[k]:
            continue
        status = '今回記録なし' if k not in new else '今回初出' if k not in old else '変更'
        if k[0] == '異議' and status == '変更':
            if old[k]['summary'] != new[k]['summary'] or old[k]['scope'] != new[k]['scope']:
                status = '同じ番号で内容変更'
            elif new[k]['state'] == 'resolved':
                status = '今回の監査記録で解消'
        rows.append(dict(group=k[0], name=k[1], before=old.get(k), after=new.get(k), status=status))
    return rows


def _relaxations(file, m):
    d = _object(file)
    rows = d['relaxations']
    if (
        d.get('truncated_counts', {}).get('relaxations', 0) != 0
        or d['head_revision'] != m['commit_sha']
        or not re.fullmatch('[0-9a-f]{40}', d['base_revision'])
        or not isinstance(rows, list)
        or type(d['relaxation_count']) is not int
        or d['relaxation_count'] != len(rows)
        or len({r['id'] for r in rows}) != len(rows)
        or any(
            not {'before', 'after'} <= r.keys()
            or not all(isinstance(r.get(k), str) for k in ('id', 'file', 'target', 'kind'))
            for r in rows
        )
    ):
        raise ValueError('incomplete condition diff')
    return dict(base=d['base_revision'], head=d['head_revision'], rows=rows)


def read_canonical_review_notes_file(path: Path) -> dict:
    """Single-FD O_NOFOLLOW reader enforcing canonical JSON object bytes <= 4 MiB."""
    import stat
    from prism_core.canonical import canonical
    abs_p = Path(os.path.abspath(path))
    if any(p.is_symlink() for p in (abs_p, *abs_p.parents)):
        raise ValueError(f'review-notes file not found or symlink: {path}')
    if not abs_p.exists():
        raise ValueError(f'review-notes file not found or symlink: {path}')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        fd = os.open(abs_p, flags)
    except OSError as exc:
        raise ValueError(f'review-notes file cannot be opened safely: {path} ({exc})') from exc
    with os.fdopen(fd, 'rb') as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f'review-notes path is not a regular file: {path}')
        if st.st_size > 4 * 1024**2:
            raise ValueError(f'oversized editorial notes ({st.st_size} bytes > 4 MiB): {path}')
        raw = fh.read(4 * 1024**2 + 1)
    if len(raw) > 4 * 1024**2:
        raise ValueError(f'oversized editorial notes ({len(raw)} bytes > 4 MiB): {path}')
    try:
        n = parse_json(raw)
    except ValueError as exc:
        raise ValueError(f'review-notes invalid JSON ({exc}): {path}') from exc
    if not isinstance(n, dict):
        raise ValueError(f'review-notes must be a JSON object: {path}')
    if raw != canonical(n):
        raise ValueError(f'review-notes must be canonical JSON: {path}')
    digest(n)
    return n


def verify_review_notes_target(n: dict, manifest: dict) -> dict:
    """Validate that a canonical review-notes object targets this exact manifest."""
    gate = 'HG2' if 'parent_hg1' in manifest else 'HG1'
    focus = 'commit_sha' if gate == 'HG1' else 'candidate_id'
    if n.get('gate') != gate:
        raise ValueError(f'review-notes target mismatch: expected gate={gate!r}, actual {n.get("gate")!r}')
    if n.get('project') != manifest.get('project'):
        raise ValueError(
            f'review-notes target mismatch: expected project={manifest.get("project")!r}, actual {n.get("project")!r}'
        )
    if type(n.get('epoch')) is not int or n.get('epoch') != _epoch(manifest):
        raise ValueError(
            f'review-notes target mismatch: expected epoch={_epoch(manifest)!r}, actual {n.get("epoch")!r}'
        )
    if n.get(focus) != manifest.get(focus):
        raise ValueError(
            f'review-notes target mismatch: expected {focus}={manifest.get(focus)!r}, actual {n.get(focus)!r}'
        )
    if gate == 'HG2' and n.get('worktree_ref') != manifest.get('worktree_ref'):
        raise ValueError(
            f'review-notes target mismatch: expected worktree_ref={manifest.get("worktree_ref")!r}, '
            f'actual {n.get("worktree_ref")!r}'
        )
    return n


def verify_review_notes_cli(path: Path | dict, manifest: dict) -> dict:
    """Fail-closed single-FD canonical-JSON CLI validator for explicit --review-notes (Proposal 7 / K-110)."""
    n = path if isinstance(path, dict) else read_canonical_review_notes_file(path)
    return verify_review_notes_target(n, manifest)


def _read_notes(file, m, gate):
    if file.stat().st_size > 4 * 1024**2:
        raise ValueError('oversized editorial notes')
    n = _object(file)
    focus = 'commit_sha' if gate == 'HG1' else 'candidate_id'
    if (
        n['gate'] != gate
        or n['project'] != m['project']
        or n[focus] != m[focus]
        or type(n['epoch']) is not int
        or n['epoch'] != _epoch(m)
    ):
        raise ValueError('notes for another review')
    if gate == 'HG2' and n.get('worktree_ref') != m.get('worktree_ref'):
        raise ValueError('wrong worktree')
    return n


def context(
    manifest,
    graph,
    *,
    review_notes=None,
    verified_review_notes=None,
    previous_dossier=None,
    hg1_dossier=None,
    condition_diff=None,
):
    """Bad optional references affect only their own display panel; pre-verified notes never re-read disk."""
    m = manifest
    gate = 'HG2' if 'parent_hg1' in m else 'HG1'
    view: dict = dict(gate=gate, notes={}, warnings=[], changes=None, trace=[], diff=None)
    if verified_review_notes is not None:
        view['notes'] = verified_review_notes
        review_notes = None
    if gate == 'HG1':
        view['trace'] = trace(graph)
    else:
        view['measurements'] = contract_results(manifest_layer(m), graph.get('tables', {}).get('coverage', []))
    for title, path in [
        ('編集補足', review_notes),
        ('前回資料', previous_dossier),
        ('凍結元資料', hg1_dossier),
        ('条件変更', condition_diff),
    ]:
        if path is None:
            continue
        try:
            if title == '編集補足' and isinstance(path, dict):
                view['notes'] = path
                continue
            file = Path(path)
            if title == '編集補足':
                view['notes'] = _read_notes(file, m, gate)
            elif title == '前回資料':
                pair = _read_bundle(file, gate, m)
                view['changes'] = changes(pair, (m, graph if gate == 'HG1' else {}))
                view['previous'] = digest(pair[0])
            elif title == '凍結元資料':
                _, parent = _read_bundle(file, 'HG1', m, True)
                view['trace'] = trace(parent, manifest_layer(m), graph.get('tables', {}).get('coverage', []))
            else:
                view['diff'] = _relaxations(file, m)
        except (ValueError, OSError, KeyError, IndexError, TypeError, AttributeError, RecursionError, OverflowError):
            view['warnings'].append(difference_label(title) + tr('evidence.could_not_be_matched_check_the'))
    return view


EXECUTION_LABELS = {
    '失効': 'review.invalidated',
    '検証器認定未確認': 'measure.qualification',
    '独立検証未確認': 'measure.independent',
    '測定記録なし': 'evidence.no_measurement_record',
    '検査記録が不整合': 'evidence.conflicting_check_records',
    '未実行': 'evidence.not_run',
    '一部実行': 'evidence.partially_run',
    '検証範囲の対応未確認': 'evidence.verification_scope_unmatched',
    '検証未完了・有効な測定を要確認': 'evidence.incomplete_verify_measurement_validity',
    '検査未達': 'evidence.check_failed',
    '検査記録なし・対応未確認': 'evidence.no_check_record_or_matching_evidence',
    '指定条件の系列あり・個別合否未確認': 'evidence.series_available_individual_results_unconfirmed',
    '指定条件の実行は未確認': 'evidence.execution_under_these_conditions_unconfirmed',
    '検査合格': 'review.check_passed',
}

def execution_label(record: str) -> str:
    key = EXECUTION_LABELS.get(record)
    return tr(key) if key else record


DIFFERENCE_LABELS = {
    '評価対象': 'evidence.evaluation_target',
    '審査候補': 'evidence.review_candidate',
    '着工審査可否': 'evidence.eligibility_for_design_review',
    '審査状態': 'evidence.review_status',
    '一括受容対象': 'evidence.combined_acceptance_items',
    '監査異議': 'evidence.review_objections',
    '独立監査の意見': 'evidence.independent_review_outcome',
    '審査': 'evidence.review',
    '未確定前提': 'evidence.open_assumptions',
    '成立性': 'evidence.feasibility',
    '検証器': 'evidence.verifier',
    '検証計画': 'evidence.verification_plan',
    '計算上限': 'evidence.compute_limit',
    '環境・計画': 'evidence.environment_and_plan',
    '仕様': 'evidence.specification',
    '検証先': 'evidence.check_mapping',
    '異議': 'evidence.objection',
    '物理予算': 'evidence.physical_budget',
    '候補': 'evidence.candidate',
    '凍結元': 'evidence.frozen_baseline',
    '必須検査': 'evidence.mandatory_checks',
    '停止理由': 'evidence.blocker',
    '裁定段階': 'evidence.decision_stage',
    '予算': 'evidence.budget',
    '計算実績': 'evidence.compute_usage',
    '検証環境': 'evidence.verification_environment',
    '公式CI実行': 'evidence.official_ci_run',
    '監査記録': 'evidence.review_record',
    '独立監査票': 'evidence.independent_audit',
    '例外受容': 'evidence.waivers',
    '受容が必要': 'evidence.acceptance_required',
    '検証範囲': 'evidence.verification_scope',
    '対象・テストベンチ': 'evidence.target_and_testbench',
    '検査記録': 'evidence.test_record',
    '測定条件': 'evidence.measurement_conditions',
    '特性': 'evidence.characteristic',
    '監査指摘': 'evidence.review_finding',
    '今回記録なし': 'evidence.no_record_this_time',
    '今回初出': 'evidence.new_this_time',
    '変更': 'evidence.changed',
    '同じ番号で内容変更': 'evidence.content_changed_under_the_same_id',
    '今回の監査記録で解消': 'evidence.resolved_in_the_current_review_record',
    '方式': 'review.approach',
    '必須': 'review.required',
    '状況': 'review.status',
    '編集補足': 'evidence.editorial_notes',
    '前回資料': 'evidence.previous_review',
    '凍結元資料': 'evidence.frozen_review',
    '条件変更': 'evidence.changed_conditions',
}

def difference_label(record: str) -> str:
    key = DIFFERENCE_LABELS.get(record)
    return tr(key) if key else record
