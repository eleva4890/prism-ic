"""Whitelist projection of the live progress sections in `prism.chip-progress/v1`.

One function per section. Each receives the raw JSON value and returns the display value, or None to omit the
section. Nothing here grants authority: `dashboard_view` owns identity, phase guards and report dispatch.
"""
from .xschem_svg import validate_xschem_doc

INVALID = (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OSError)
_FRONTIER = {  # resolution -> (trajectory role, outcome)
    'early_cutoff': ('EarlyCutoff', '0ms CUTOFF'),
    'executed_pass': ('Frontier', 'PASS'),
    'executed_fail': ('Frontier', 'FAIL'),
    'budget_stopped': ('Budget', 'BUDGET_STOPPED'),
    'quarantined': ('Quarantine', 'QUARANTINED'),
}


def require(test):
    if not test:
        raise ValueError('invalid dashboard observation')


def number(value):
    require(type(value) is int and 0 <= value < 2**53)
    return value


def signed_int(value):
    require(type(value) is int and abs(value) < 2**53)
    return value


def float_num(value):
    require(type(value) in (int, float) and -1e12 <= value <= 1e12)
    return float(value)


def _items(raw, count, *keys):
    """Keep the dicts among the first `count` entries whose required `keys` are strings."""
    return [item for item in (raw or [])[:count]
            if isinstance(item, dict) and all(isinstance(item.get(key), str) for key in keys)]


def _text(raw, key, size, default=''):
    return str(raw.get(key) or default)[:size]


def _texts(values, size, count):
    return [str(v)[:size] for v in (values or [])[:count] if isinstance(v, str)]


def _optional(convert, value):
    return None if value is None else convert(value)


def _copy_text(out, raw, key, size):
    if isinstance(raw.get(key), str) and raw[key]:
        out[key] = raw[key][:size]


def _copy_int(out, raw, key, low=0, high=2**53):
    if type(raw.get(key)) is int and low <= raw[key] < high:
        out[key] = raw[key]


def _copy_elapsed(out, raw):
    if type(raw.get('elapsed_s')) in (int, float) and 0 <= raw['elapsed_s'] < 1e7:
        out['elapsed_s'] = round(float(raw['elapsed_s']), 1)


def project_frontier_trace(raw_trace, work_nodes):
    if not isinstance(raw_trace, list):
        return [], []
    trace_out = []
    traj_out = []
    for item in _items(raw_trace, 24, 'work'):
        wid = item['work']
        res = _text(item, 'resolution', 24)
        if wid not in work_nodes or res not in _FRONTIER:
            continue
        adm_ms = number(item.get('admitted_ms', 0))
        cmp_ms = number(item.get('completed_ms', adm_ms))
        dur_ms = number(item.get('duration_ms', max(0, cmp_ms - adm_ms)))
        crit = item.get('on_critical_path') is True
        q_by = _texts(item.get('quarantined_by'), 40, 8)
        trace_out.append({
            'work': wid,
            'resolution': res,
            'admitted_ms': adm_ms,
            'completed_ms': cmp_ms,
            'duration_ms': dur_ms,
            'on_critical_path': crit,
            'quarantined_by': q_by,
        })
        role, outcome = _FRONTIER[res]
        if res == 'early_cutoff':
            summary = f'{wid}: Merkle Early Cutoff (0ms Valid reuse)'
        elif res == 'budget_stopped':
            summary = f'{wid}: compute budget stopped'
        elif res == 'quarantined':
            summary = f'{wid}: Quarantined due to upstream fail ({", ".join(q_by) or "upstream"})'
        else:
            summary = f'{wid}: Frontier execution ({dur_ms} ms) -> {outcome}'
        summary += ' [Critical Path]' if crit else ''
        traj_out.append({
            'ts': f'+{adm_ms}ms',
            'role': role,
            'model': 'prism.frontier/v1',
            'action': f'{wid}{" ★CP" if crit else ""}',
            'outcome': outcome,
            'summary': summary[:240],
            'start_s': round(adm_ms / 1000.0, 3),
            'duration_s': round(max(0.05, dur_ms / 1000.0), 3),
            'node': f'work:{wid}',
        })
    return trace_out, traj_out


def _agents(raw):
    if not isinstance(raw, list):
        return None
    agents = []
    for a in _items(raw, 16):
        row = {'number': number(a['number']), 'run': number(a['run']), 'role': str(a['role'])[:24],
               'state': str(a['state'])[:24], 'attempt': number(a['attempt'])}
        _copy_text(row, a, 'node', 40)
        agents.append(row)
    return agents


def _workers(raw):
    if not isinstance(raw, list):
        return None
    workers = []
    for w in _items(raw, 16):
        row = {'id': str(w['id'])[:16], 'role': str(w['role'])[:24], 'state': str(w['state'])[:24]}
        _copy_text(row, w, 'node', 40)
        _copy_text(row, w, 'model', 64)
        _copy_text(row, w, 'vendor', 32)
        workers.append(row)
    return workers


def _dossiers(raw):
    if not isinstance(raw, dict):
        return None
    dossiers: dict[str, str] = {}
    for key in ('hg1', 'reviewer_audit', 'hg2'):
        _copy_text(dossiers, raw, key, 48000)
    return dossiers or None


def _signing(raw):
    if not isinstance(raw, dict):
        return None
    sign: dict[str, object] = {}
    for key in ('gate', 'mode', 'repo', 'subject_sha256', 'note',
                'owner_status', 'owner_fingerprint'):
        _copy_text(sign, raw, key, 400)
    for key in ('approve_cmd', 'reject_cmd'):
        cmd = raw.get(key)
        if isinstance(cmd, str) and cmd:
            if len(cmd) <= 16384 and not any(ord(c) < 32 for c in cmd) and not raw.get('truncated') and not raw.get('incomplete'):
                sign[key] = cmd
            else:
                sign['incomplete'] = True
    if type(raw.get('repo_id')) is int and raw['repo_id'] > 0:
        sign['repo_id'] = raw['repo_id']
    return sign or None


def _undine_ui(raw):
    if not isinstance(raw, dict) or raw.get('readonly') is not True:
        return None
    url = raw.get('url')
    if not (isinstance(url, str) and len(url) <= 200
            and (url.startswith('http://127.0.0.1:') or url.startswith('http://localhost:'))):
        return None
    return {'url': url, 'readonly': True, 'embed': raw.get('embed') is True,
            'label': _text(raw, 'label', 80, 'Undine 読み取り専用 UI')}


def _schematic(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get('blocks'), list):
        return None
    blocks = []
    for b in _items(raw['blocks'], 20, 'id', 'label'):
        blocks.append({
            'id': b['id'][:32],
            'label': b['label'][:48],
            'sub': _text(b, 'sub', 48),
            'kind': _text(b, 'kind', 16, 'analog'),
            'x': float_num(b.get('x', 0)),
            'y': float_num(b.get('y', 0)),
            'w': float_num(b.get('w', 100)),
            'h': float_num(b.get('h', 46)),
        })
    wires = []
    for w in _items(raw.get('wires'), 32, 'from', 'to'):
        wires.append({
            'from': w['from'][:32],
            'to': w['to'][:32],
            'label': _text(w, 'label', 32),
            'style': _text(w, 'style', 16, 'signal'),
        })
    if not blocks:
        return None
    return {'title': _text(raw, 'title', 80, '回路構成プレビュー'), 'blocks': blocks, 'wires': wires}


def _xschem(raw):
    if not isinstance(raw, dict):
        return None
    try:
        return validate_xschem_doc(raw)
    except INVALID:
        return None


def _trajectory(raw):
    if not isinstance(raw, list):
        return None
    traj = []
    for item in _items(raw, 24):
        entry: dict[str, object] = {
            'ts': _text(item, 'ts', 32),
            'role': _text(item, 'role', 24, 'System'),
            'model': _text(item, 'model', 64),
            'action': _text(item, 'action', 80),
            'outcome': _text(item, 'outcome', 24),
            'summary': _text(item, 'summary', 240),
        }
        if type(item.get('start_s')) in (int, float) and 0 <= item['start_s'] < 1e7:
            entry['start_s'] = round(float(item['start_s']), 2)
        timed = type(item.get('duration_s')) in (int, float) and 0 < item['duration_s'] < 1e7
        entry['duration_s'] = round(float(item['duration_s']), 2) if timed else None
        _copy_text(entry, item, 'node', 40)
        if entry['action'] or entry['summary']:
            traj.append(entry)
    return traj or None


def _margin_value(value):
    # Standalone progress files must keep decimals as strings for the canonical reader.
    if type(value) is str and len(value) <= 256:
        return float_num(float(value))
    return float_num(value)


def _spec_margins(raw):
    if not isinstance(raw, list):
        return None
    margins = []
    for m in _items(raw, 16, 'name'):
        direction = m.get('direction', 'max')
        if direction not in ('max', 'min'):
            continue
        margin: dict[str, object] = {
            'name': m['name'][:60],
            'unit': _text(m, 'unit', 20),
            'measured': _margin_value(m['measured']),
            'limit': _margin_value(m['limit']),
            'direction': direction,
            'corner': _text(m, 'corner', 32),
            'status': _text(m, 'status', 16, 'PASS'),
        }
        if m.get('at_limit') is True:
            margin['at_limit'] = True
        for field in ('physical_margin', 'display_limit', 'display_value'):
            _copy_text(margin, m, field, 120)
        if m.get('target') is not None:
            margin['target'] = float_num(m['target'])
        margins.append(margin)
    return margins or None


def _waveforms(raw):
    if not isinstance(raw, list):
        return None
    waves = []
    for w in _items(raw, 4, 'title'):
        if not isinstance(w.get('points'), list):
            continue
        pts = [[float_num(pt[0]), float_num(pt[1])]
               for pt in w['points'][:64] if isinstance(pt, list) and len(pt) == 2]
        if len(pts) < 2:
            continue
        wave = {
            'title': w['title'][:80],
            'subtitle': _text(w, 'subtitle', 120),
            'x_label': _text(w, 'x_label', 32),
            'y_label': _text(w, 'y_label', 32),
            'points': pts,
        }
        for opt in ('limit_low', 'limit_high', 'nominal'):
            if w.get(opt) is not None:
                wave[opt] = float_num(w[opt])
        waves.append(wave)
    return waves or None


def _near_cliffs(raw):
    cliffs = []
    for cl in _items(raw, 3, 'name'):
        tone = str(cl.get('tone') or 'pass')
        cliffs.append({
            'name': cl['name'][:60],
            'measured': _text(cl, 'measured', 32),
            'limit': _text(cl, 'limit', 32),
            'margin': _text(cl, 'margin', 32),
            'corner': _text(cl, 'corner', 40),
            'tone': tone if tone in ('pass', 'warn', 'fail') else 'pass',
        })
    return cliffs


def _evidence_trials(raw):
    trials = []
    for tr in _items(raw, 8, 'trial_id'):
        res = str(tr.get('result') or 'Fail')
        if res not in ('Pass', 'Fail'):
            continue
        trials.append({
            'trial_id': tr['trial_id'][:40],
            'work': _text(tr, 'work', 40, 'Top'),
            'result': res,
            'dut_short': _text(tr, 'dut_short', 16),
            'summary': _text(tr, 'summary', 140),
            'resolution': _text(tr, 'resolution', 140),
            'is_current': tr.get('is_current') is True,
        })
    return trials


def _evidence_summary(raw):
    if not isinstance(raw, dict):
        return None
    cliffs = _near_cliffs(raw.get('near_cliffs'))
    trials = _evidence_trials(raw.get('trials'))
    out: dict[str, object] = {
        'claims_verified': number(raw.get('claims_verified', 0)),
        'claims_total': number(raw.get('claims_total', 0)),
        'unverified_assumptions': number(raw.get('unverified_assumptions', 0)),
        'dut_equivalence_ok': raw.get('dut_equivalence_ok') if type(raw.get('dut_equivalence_ok')) is bool else None,
        'hard_blockers': number(raw.get('hard_blockers', 0)),
        'pending_checks': number(raw.get('pending_checks', 0)),
        'near_cliffs': cliffs,
        **({'requirements_unverified': True} if raw.get('requirements_unverified') is True else {}),
        **{k: number(raw[k]) for k in ('remaining_cliffs', 'requirements_total', 'requirements_passed')
           if k in raw},
        'trials': trials,
    }
    reg = raw.get('regret_summary')
    if isinstance(reg, dict):
        out['regret_summary'] = {
            'recommended_transition': _text(reg, 'recommended_transition', 48),
            'dominant_uncertainty': _text(reg, 'dominant_uncertainty', 40),
            'joint_defect_risk_ppm': number(reg.get('joint_defect_risk_ppm', 0)),
            'stop_loss_points': number(reg.get('stop_loss_points', 0)),
            'verify_net_points': signed_int(reg.get('verify_net_points', 0)),
            'micro_net_points': signed_int(reg.get('micro_net_points', 0)),
            'meso_net_points': signed_int(reg.get('meso_net_points', 0)),
            'macro_net_points': signed_int(reg.get('macro_net_points', 0)),
            'rationale': _text(reg, 'rationale', 200),
        }
    return out


def _blocked_reasons(raw):
    if not isinstance(raw, list):
        return None
    blocked = []
    for item in _items(raw, 16, 'code'):
        owner = str(item.get('owner') or 'ai')
        blocked.append({
            'code': item['code'][:48],
            'target': _text(item, 'target', 64, 'Top'),
            'node': _text(item, 'node', 48),
            'actual': _text(item, 'actual', 120),
            'threshold': _text(item, 'threshold', 120),
            'next_action': _text(item, 'next_action', 220),
            'owner': owner if owner in ('ai', 'human') else 'ai',
        })
    return blocked or None


def _review_status(raw):
    if not isinstance(raw, dict) or not raw:
        return {}
    result = {key: _text(raw, key, 32, 'pending') for key in (
        'mechanical', 'independent', 'oracle', 'recommendation', 'reconsideration', 'hg1')}
    return {**result, **{key: number(raw.get(key, 0))
                         for key in ('resolved', 'unresolved', 'disappeared', 'interrupted')}}


def _pre_hg1_summary(raw):
    if not isinstance(raw, dict):
        return None
    req_pm = raw.get('required_reserve_permille')
    return {
        'interview_clarity_pct': _optional(number, raw.get('interview_clarity_pct')),
        'interview_clarity_permille': _optional(number, raw.get('interview_clarity_permille')),
        'interview_skipped': raw.get('interview_skipped') is True,
        'interview_scored_by': _text(raw, 'interview_scored_by', 80),
        'feasibility_verdict': _text(raw, 'feasibility_verdict', 32, 'PENDING'),
        **({'review_status': _review_status(raw['review_status'])} if 'review_status' in raw else {}),
        'ralplan_status': _text(raw, 'ralplan_status', 32, 'PENDING'),
        'ralplan_iteration': number(raw.get('ralplan_iteration', 0)),
        'ralplan_max_iterations': number(raw.get('ralplan_max_iterations', 5)),
        'skeleton_status': _text(raw, 'skeleton_status', 24, 'PENDING'),
        'options_compared': number(raw.get('options_compared', 0)),
        'pre_mortem_bound': number(raw.get('pre_mortem_bound', 0)),
        'pre_mortem_total': number(raw.get('pre_mortem_total', 0)),
        'min_reserve_pct': _optional(signed_int, raw.get('min_reserve_pct')),
        'min_reserve_permille': _optional(signed_int, raw.get('min_reserve_permille')),
        'required_reserve_permille': 150 if req_pm is None else number(req_pm),
        'freeze_allowed': raw.get('freeze_allowed') is True,
    }


def _pre_hg1_pipeline(raw):
    """E-01 / E-02: top-of-page Pre-HG1 pipeline bar and active running role telemetry."""
    if not isinstance(raw, dict) or not isinstance(raw.get('stages'), list):
        return None
    stages = []
    for st in _items(raw['stages'], 10, 'id'):
        status = str(st.get('status') or 'not_run')
        row: dict[str, object] = {
            'id': st['id'][:32],
            'label': _text(st, 'label', 48, st['id']),
            'status': status if status in ('not_run', 'running', 'revised', 'stopped', 'done', 'skipped') else 'not_run',
            'optional': st.get('optional') is True,
            'required': st.get('required') is True,
        }
        _copy_text(row, st, 'detail', 120)
        _copy_elapsed(row, st)
        _copy_int(row, st, 'started_at_ms')
        _copy_int(row, st, 'timeout_ms', low=1)
        _copy_int(row, st, 'repair_retries', high=100)
        stages.append(row)
    out: dict[str, object] = {'stages': stages}
    ar = raw.get('active_role')
    if isinstance(ar, dict) and isinstance(ar.get('role'), str):
        role: dict[str, object] = {
            'role': ar['role'][:32],
            'role_label': _text(ar, 'role_label', 48, ar['role']),
            'model': _text(ar, 'model', 64),
            'vendor': _text(ar, 'vendor', 32),
            'iteration': number(ar.get('iteration', 0)),
            'repair_retries': number(ar.get('repair_retries', 0)),
        }
        _copy_int(role, ar, 'started_at_ms')
        _copy_int(role, ar, 'timeout_ms', low=1)
        out['active_role'] = role
    return out if stages else None


def _ralplan_timebox(raw):
    """V-22: timebox, finding queue, and step handoff telemetry."""
    if not isinstance(raw, dict):
        return None
    hits = [str(x)[:48] for x in (raw.get('cache_hits') or []) if isinstance(x, str)][:16]
    return {
        'current_finding': _text(raw, 'current_finding', 160),
        'step_index': number(raw.get('step_index', 0)),
        'max_steps': number(raw.get('max_steps', 5)),
        'step_sec': number(raw.get('step_sec', 600)),
        'step_remaining_s': number(raw.get('step_remaining_s', 0)),
        'total_sec': number(raw.get('total_sec', 14400)),
        'total_remaining_s': number(raw.get('total_remaining_s', 0)),
        'remaining_findings_count': number(raw.get('remaining_findings_count', 0)),
        'timeout_handoffs': number(raw.get('timeout_handoffs', 0)),
        'cache_hits': hits,
        'check_mode': 'fast' if raw.get('check_mode') == 'fast' else 'full',
    }


def _iteration_planner(raw):
    ruled_out = [{'id': ro['id'][:48], 'reason': _text(ro, 'reason', 200)}
                 for ro in _items(raw.get('ruled_out'), 8, 'id')]
    pre_mortem = [{'id': _text(pm, 'id', 32), 'scenario': _text(pm, 'scenario', 200), 'mitigation_ref': _text(pm, 'mitigation_ref', 80)}
                  for pm in _items(raw.get('pre_mortem'), 8)]
    out: dict[str, object] = {
        'model': _text(raw, 'model', 64),
        'vendor': _text(raw, 'vendor', 32),
        'adopted_option': _text(raw, 'adopted_option', 48),
        'adopted_reason': _text(raw, 'adopted_reason', 220),
        'ruled_out': ruled_out,
        'assumptions': _texts(raw.get('assumptions'), 220, 12),
        'pre_mortem': pre_mortem,
        'repair_retries': number(raw.get('repair_retries', 0)),
    }
    _copy_elapsed(out, raw)
    return out


def _iteration_review(raw, finding_keys):
    out: dict[str, object] = {
        'model': _text(raw, 'model', 64),
        'vendor': _text(raw, 'vendor', 32),
        'verdict': _text(raw, 'verdict', 32),
        'requires_repo_edit': raw.get('requires_repo_edit') is True,
        **{key: _texts(raw.get(key), 220, 12) for key in finding_keys},
        'rationale': _text(raw, 'rationale', 240),
        'repair_retries': number(raw.get('repair_retries', 0)),
    }
    _copy_elapsed(out, raw)
    return out


def _ralplan_iterations(raw):
    """E-03: per-iteration ralplan history (never erases prior revised/rejected iterations)."""
    if not isinstance(raw, list):
        return None
    iterations = []
    for it in _items(raw, 10):
        if type(it.get('iteration')) is not int:
            continue
        row: dict[str, object] = {'iteration': number(it['iteration']), 'status': _text(it, 'status', 24, 'RUNNING')}
        if isinstance(it.get('planner'), dict):
            row['planner'] = _iteration_planner(it['planner'])
        if isinstance(it.get('challenger'), dict):
            row['challenger'] = _iteration_review(it['challenger'], ('concerns',))
        if isinstance(it.get('critic'), dict):
            row['critic'] = _iteration_review(it['critic'], ('p0_loopholes', 'p1_findings'))
        iterations.append(row)
    return iterations or None


def _role_models(raw):
    """E-04: per-role models, vendors, same-model notice, and unassigned/auth warnings."""
    if not isinstance(raw, dict) or not isinstance(raw.get('roles'), list):
        return None
    roles = []
    for r in _items(raw['roles'], 8, 'id'):
        row: dict[str, object] = {
            'id': r['id'][:32],
            'label': _text(r, 'label', 48, r['id']),
            'model': _text(r, 'model', 64),
            'vendor': _text(r, 'vendor', 32),
            'configured': r.get('configured') is not False,
        }
        _copy_text(row, r, 'warning', 160)
        roles.append(row)
    if not roles:
        return None
    return {
        'roles': roles,
        'same_planner_challenger_model': raw.get('same_planner_challenger_model') is True,
        'warnings': _texts(raw.get('warnings'), 180, 8),
    }


def _interview_detail(raw):
    """E-05: detailed prism-interview breakdown (6 dimensions or skipped + 4 essentials)."""
    if not isinstance(raw, dict):
        return None
    dimensions = [
        {'id': d['id'][:40], 'label': _text(d, 'label', 48, d['id']),
         'clarity_permille': number(d.get('clarity_permille', 0)), 'open_questions': number(d.get('open_questions', 0))}
        for d in _items(raw.get('dimensions'), 8, 'id')
    ]
    essentials = [
        {'field': e['field'][:40], 'label': _text(e, 'label', 48, e['field']), 'ok': e.get('ok') is True, 'detail': _text(e, 'detail', 120)}
        for e in _items(raw.get('essentials'), 8, 'field')
    ]
    sb, nq = raw.get('scored_by'), raw.get('next_question')
    return {
        'skipped': raw.get('skipped') is True,
        'ready_for_ralplan': raw.get('ready_for_ralplan') is True,
        'clarity_permille': _optional(number, raw.get('clarity_permille')),
        'self_scored_warning': raw.get('self_scored_warning') is True,
        'self_scored_notice': _text(raw, 'self_scored_notice', 220),
        'scored_by': {
            'role': _text(sb, 'role', 40, 'unspecified'),
            'agent': _text(sb, 'agent', 64, 'unspecified'),
            'independent': sb.get('independent') is True,
        } if isinstance(sb, dict) else None,
        'dimensions': dimensions,
        'next_question': {
            'dimension': _text(nq, 'dimension', 48),
            'question': nq['question'][:240],
        } if isinstance(nq, dict) and isinstance(nq.get('question'), str) else None,
        'essentials': essentials,
    }


def _planning_activity(raw):
    """E-06: out-of-workflow planning authoring activity (branch / commits / dirty files / elapsed)."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, object] = {
        'active': raw.get('active') is True,
        'label': _text(raw, 'label', 80, '検査と見本を作成中'),
        'branch': _text(raw, 'branch', 64),
        'commits': number(raw.get('commits', 0)),
        'changed_files': number(raw.get('changed_files', 0)),
    }
    _copy_int(out, raw, 'started_at_ms')
    _copy_text(out, raw, 'last_tool', 48)
    return out


# Report key, which is also the view key, and its projection. The order is the display order.
_ACTIVITY_SECTIONS = (
    ('agents', _agents), ('workers', _workers), ('dossiers', _dossiers), ('signing', _signing),
    ('undine_ui', _undine_ui), ('schematic', _schematic), ('xschem', _xschem), ('trajectory', _trajectory),
)
_REVIEW_SECTIONS = (
    ('spec_margins', _spec_margins), ('waveforms', _waveforms), ('evidence_summary', _evidence_summary),
    ('blocked_reasons', _blocked_reasons), ('pre_hg1_summary', _pre_hg1_summary),
    ('pre_hg1_pipeline', _pre_hg1_pipeline), ('ralplan_timebox', _ralplan_timebox),
    ('ralplan_iterations', _ralplan_iterations), ('role_models', _role_models),
    ('interview_detail', _interview_detail), ('planning_activity', _planning_activity),
)


def _apply(view, report, sections):
    for key, section in sections:
        value = section(report.get(key))
        if value is not None:
            view[key] = value


def add_progress_sections(view, report, work_nodes):
    """Copy every valid optional section into the view. A reported trajectory wins over the frontier trace."""
    from .dashboard_documents import project_index
    if type(report.get('epoch')) is int:
        view['epoch'] = report['epoch']
    index = project_index(report)
    if index:
        view['dossier_index'] = index
    _apply(view, report, _ACTIVITY_SECTIONS)
    trace, trajectory = project_frontier_trace(report.get('frontier_trace'), work_nodes)
    if trace:
        view['frontier_trace'] = trace
        if 'trajectory' not in view and trajectory:
            view['trajectory'] = trajectory
    _apply(view, report, _REVIEW_SECTIONS)
    reasons = report.get('blocked_reasons')
    if isinstance(reasons, list) and reasons:
        total = report.get('blocked_reason_count')
        count = max(len(reasons), total) if type(total) is int else len(reasons)
        if count > 16 and view.get('blocked_reasons'):
            view['blocked_reason_count'] = count


def compute_stop_label(status, stopped_works):
    """Translate Core's declared stop state for live and saved reports."""
    if isinstance(status, dict):
        if status.get('status') == 'UNVERIFIED' or status.get('usage_verified') is False:
            return 'BUDGET_UNVERIFIED'
        if status.get('hard_stop') is True or status.get('status') == 'STOP':
            return 'BUDGET_STOPPED'
    return 'BUDGET_STOPPED' if stopped_works else None
