"""Project one observation for display. Never merge reports or issue permissions."""
from pathlib import Path

from prism_core.canonical import commit_sha, digest, hex_digest
from prism_core.dag import G1
from prism_core.hg1 import MODES
from prism_core.l1 import DAC, SENSOR
from prism_core.review import DISTILL, HG1, HG2

from .documents import load_json, parse_quantities, read_file
from .xschem_svg import validate_xschem_doc

AXES = {
    'mock': ('area_um2', 'i_tx_ua', 'power_uw', 'noise_uv'),
    DAC: ('area_um2', 'static_na', 'static_nw'),
    SENSOR: ('area_um2', 'idd_ua', 'power_nw_at_1320mv'),
}
NODES = {'mock': ('W_frontend', 'W_qualifier'), DAC: ('W_dac',), SENSOR: ('W_analog', 'W_digital')}
GATES = {HG1: 'hg1', DISTILL: 'edv', HG2: 'hg2'}
INVALID = (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OSError)


def _require(test):
    if not test:
        raise ValueError('invalid dashboard observation')


def _number(value):
    _require(type(value) is int and 0 <= value < 2**53)
    return value


def _signed_int(value):
    _require(type(value) is int and abs(value) < 2**53)
    return value


def _float_num(value):
    _require(type(value) in (int, float) and -1e12 <= value <= 1e12)
    return float(value)


def _rows(profile, values, limits):
    return [{'metric': k, 'value': None if values.get(k) is None else _number(values[k]),
             'limit': None if limits.get(k) is None else _number(limits[k])} for k in AXES[profile]]


def _allocations(profile, plan):
    for key in AXES[profile]:
        _number(plan['total'][key])
        for node in NODES[profile]:
            _number(plan['allocations'][node][key])
    return [{'label': node, 'rows': _rows(profile, plan['allocations'][node], plan['total'])}
            for node in NODES[profile]]


def empty(mode, source='waiting', *, project=None, work_nodes=None, work_waves=None):
    """An explicit empty or reference state, never the alleged state of another chip."""
    if mode == 'chip' or source == 'empty':
        out = {
            'mode': mode,
            'source': 'empty' if source in ('waiting', 'empty') else source,
            'states': {},
            'commit': None,
            'profile': 'prism.chip-dag-status/v1' if mode == 'chip' else ('mock' if mode == 'mock' else DAC),
            'basis': 'empty',
            'charts': [],
            'can_tapeout': False,
        }
        if isinstance(project, str) and project:
            out['project'] = project[:120]
        if isinstance(work_nodes, list) and work_nodes:
            out['work_nodes'] = [str(w)[:40] for w in work_nodes[:12]]
        if isinstance(work_waves, list) and work_waves:
            out['work_waves'] = [[str(w)[:40] for w in wv[:12]] for wv in work_waves[:8]]
        return out
    profile = 'mock' if mode == 'mock' else DAC
    folder = Path(__file__).with_name('templates')
    path = (folder if mode == 'mock' else folder / 'dac') / 'budget.yaml'
    return {'mode': mode, 'source': source, 'states': {}, 'commit': None, 'profile': profile,
            'basis': 'reference', 'charts': _allocations(profile, parse_quantities(read_file(path)))
            if source == 'waiting' else [], 'can_tapeout': False}


def _forecast(view, audit, limits):
    used = {k: _number(audit['forecast'][k]['used_ceil']) for k in AXES['mock']}
    caps = {k: _number(limits[k]) for k in AXES['mock']}
    view.update(basis='measured' if audit.get('all_measured') is True else 'forecast',
                charts=[{'label': 'Chip', 'rows': _rows('mock', used, caps)}])


def _review(view, report, *, live):
    facts = report['facts']
    gate, status = report['gate_type'], report['status']
    _require(facts['domain'] == view['mode'] and facts['gate_type'] == gate and report['can_tapeout'] is False)
    if not live:
        _require(digest(facts) == report['facts_sha256'])
    _require(status in ('ready_for_review', 'blocked') or
             (gate == DISTILL and status == 'mock_draft') or
             (gate != DISTILL and status in ('pending_external_ci', 'vetoed')))
    view['commit'] = commit_sha(facts['commit_sha'])
    states = view['states']
    if gate == HG1:
        states['skeleton'] = 'observed'
    if view['mode'] == 'undine':
        _require(gate == HG1 and facts['recipe'] in (DAC, SENSOR))
        profile = view['profile'] = facts['recipe']
        view['charts'] = _allocations(profile, facts['budget'])
        view['basis'] = 'allocation'
    else:
        nodes = facts['states']
        for node in (G1, *NODES['mock'], 'A_budget_check'):
            _require(nodes[node]['status'] in ('Valid', 'Unverified', 'Stale'))
        states['skeleton'] = nodes[G1]['status']
        states['freeze'] = 'frozen' if nodes[G1]['frozen'] else 'unfrozen'
        view['work'] = {node: nodes[node]['status'] for node in NODES['mock']}
        states['work'] = f"{list(view['work'].values()).count('Valid')} / {len(view['work'])} Valid"
        states['budget'] = nodes['A_budget_check']['status']
        _forecast(view, facts['budget'], facts['limits'])
    states[GATES[gate]] = status


def _work(view, report):
    _require(report['node'] == 'W_dac' and report['work_released'] is True and report['can_tapeout'] is False)
    hex_digest(report['freeze_sha256'], 'freeze')
    status = report['status']
    _require(status in ('work_released', 'measured', 'receipt_matched', 'external_matched'))
    states = view['states']
    states.update(freeze='frozen', work=status)
    if status == 'work_released':
        return
    screen = report['screen']
    _require(screen['schema'] == 'prism.dac-screen/v1' and screen['node'] == 'W_dac'
             and screen['domain'] == 'undine' and screen['work_result'] == 'Unverified'
             and screen['result'] in ('Pass', 'Fail') and screen['can_tapeout'] is False)
    view['screen'] = screen['result']
    pvt = screen['pvt']
    _require(isinstance(pvt['measured'], list) and isinstance(pvt['missing'], list))
    view['pvt'] = [len(pvt['measured']), len(pvt['missing'])]
    audit = screen['budget_audit']
    _require(audit['status'] in ('Fail', 'Incomplete') and screen['physical']['status'] == 'Unverified')
    states.update(budget=audit['status'], physical='Unverified')
    rows = audit['allocation']
    measured, limits = {}, {}
    for key in ('static_na', 'static_nw'):
        measured[key] = _number(rows[key]['used_ceil'])
        rest = rows[key]['remaining_floor']
        _require(type(rest) is int)
        limits[key] = measured[key] + rest
    view.update(basis='nominal', charts=[{'label': 'W_dac', 'rows': _rows(DAC, measured, limits)}])


def _project_frontier_trace(raw_trace, work_nodes):
    if not isinstance(raw_trace, list):
        return [], []
    trace_out = []
    traj_out = []
    for item in raw_trace[:24]:
        if not isinstance(item, dict):
            continue
        wid = item.get('work')
        res = str(item.get('resolution') or '')[:24]
        if not isinstance(wid, str) or wid not in work_nodes:
            continue
        if res not in ('early_cutoff', 'executed_pass', 'executed_fail', 'quarantined'):
            continue
        adm_ms = _number(item.get('admitted_ms', 0))
        cmp_ms = _number(item.get('completed_ms', adm_ms))
        dur_ms = _number(item.get('duration_ms', max(0, cmp_ms - adm_ms)))
        crit = item.get('on_critical_path') is True
        q_by = [str(x)[:40] for x in (item.get('quarantined_by') or [])[:8] if isinstance(x, str)]
        trace_out.append({
            'work': wid,
            'resolution': res,
            'admitted_ms': adm_ms,
            'completed_ms': cmp_ms,
            'duration_ms': dur_ms,
            'on_critical_path': crit,
            'quarantined_by': q_by,
        })
        role = 'EarlyCutoff' if res == 'early_cutoff' else ('Quarantine' if res == 'quarantined' else 'Frontier')
        outcome = {
            'early_cutoff': '0ms CUTOFF',
            'executed_pass': 'PASS',
            'executed_fail': 'FAIL',
            'quarantined': 'QUARANTINED',
        }[res]
        cp_note = ' [Critical Path]' if crit else ''
        summary = (
            f'{wid}: Merkle Early Cutoff (0ms Valid reuse){cp_note}'
            if res == 'early_cutoff'
            else (
                f'{wid}: Quarantined due to upstream fail ({", ".join(q_by) or "upstream"}){cp_note}'
                if res == 'quarantined'
                else f'{wid}: Frontier execution ({dur_ms} ms) -> {outcome}{cp_note}'
            )
        )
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


def _chip_progress(view, report):
    """Project chip-agnostic live progress JSON (prism.chip-progress/v1). Never grants authority."""
    _require(isinstance(report.get('project'), str) and 0 < len(report['project']) <= 120)
    _require(isinstance(report.get('profile'), str) and 0 < len(report['profile']) <= 80)
    work_nodes = report.get('work_nodes')
    _require(isinstance(work_nodes, list) and 1 <= len(work_nodes) <= 12
             and all(isinstance(w, str) and w.startswith('W_') for w in work_nodes))
    view['commit'] = commit_sha(report['commit_sha'])
    view['project'] = report['project']
    view['profile'] = report['profile']
    view['work_nodes'] = list(work_nodes)
    raw_waves = report.get('work_waves')
    if isinstance(raw_waves, list) and raw_waves:
        valid_waves = [
            [w for w in wave if isinstance(w, str) and w in work_nodes]
            for wave in raw_waves[:8]
            if isinstance(wave, list)
        ]
        valid_waves = [wv for wv in valid_waves if wv]
        if valid_waves and sorted(w for wv in valid_waves for w in wv) == sorted(work_nodes):
            view['work_waves'] = valid_waves
    raw_cp = report.get('critical_path_works')
    if isinstance(raw_cp, list):
        cp_works = [w for w in raw_cp[:12] if isinstance(w, str) and w in work_nodes]
        if cp_works:
            view['critical_path_works'] = cp_works
    if isinstance(report.get('integration_label'), str) and report['integration_label']:
        view['integration_label'] = report['integration_label'][:80]
    if isinstance(report.get('dag_label'), str) and report['dag_label']:
        view['dag_label'] = report['dag_label'][:160]
    raw_states = report.get('states')
    _require(isinstance(raw_states, dict))
    for key, val in raw_states.items():
        if key in ('interview', 'ralplan', 'skeleton', 'hg1', 'freeze', 'work', 'budget', 'physical', 'hg2', 'edv') and isinstance(val, str):
            view['states'][key] = val[:40]
    raw_work = report.get('work')
    if isinstance(raw_work, dict):
        view['work'] = {k: str(v)[:40] for k, v in raw_work.items() if k in work_nodes}
    # Fail closed on impossible HG1 -> Freeze -> Work/HG2 phase combinations.
    unapproved_hg1 = {'pre_hg1', 'plan_incomplete', 'ready_for_review', 'ready_for_checkpoint', 'awaiting_human_signature',
                      'approved_pending_merge', 'rejected', 'blocked', 'vetoed', 'EXPLORATION_BLOCKED'}
    hg1_state = view['states'].get('hg1')
    frozen = view['states'].get('freeze') == 'frozen'
    if frozen:
        _require(hg1_state not in unapproved_hg1)
    else:
        _require(not any(v in ('Pass', 'Valid', 'measured', 'receipt_matched', 'external_matched')
                         for v in view.get('work', {}).values()))
        _require(view['states'].get('budget') not in ('Pass', 'Valid'))
        _require(view['states'].get('hg2') not in ('READY_FOR_HUMAN', 'READY_WITH_WAIVERS'))
    basis = report.get('basis', 'measured')
    _require(basis in ('empty', 'reference', 'allocation', 'nominal', 'trial', 'forecast', 'measured'))
    view['basis'] = basis
    if isinstance(report.get('updated_utc'), str) and report['updated_utc']:
        view['updated_utc'] = report['updated_utc'][:32]
    charts = []
    for item in report.get('charts', []):
        _require(isinstance(item, dict) and isinstance(item.get('label'), str) and isinstance(item.get('rows'), list))
        rows = []
        for row in item['rows']:
            _require(isinstance(row, dict) and isinstance(row.get('metric'), str))
            rows.append({
                'metric': row['metric'][:40],
                'value': None if row.get('value') is None else _number(row['value']),
                'limit': None if row.get('limit') is None else _number(row['limit']),
            })
        charts.append({'label': item['label'][:60], 'rows': rows})
    view['charts'] = charts
    if isinstance(report.get('agents'), list):
        agents = []
        for a in report['agents'][:16]:
            if not isinstance(a, dict):
                continue
            row = {'number': _number(a['number']), 'run': _number(a['run']), 'role': str(a['role'])[:24],
                   'state': str(a['state'])[:24], 'attempt': _number(a['attempt'])}
            if isinstance(a.get('node'), str) and a['node']:
                row['node'] = a['node'][:40]
            agents.append(row)
        view['agents'] = agents
    if isinstance(report.get('workers'), list):
        workers = []
        for w in report['workers'][:16]:
            if not isinstance(w, dict):
                continue
            row = {'id': str(w['id'])[:16], 'role': str(w['role'])[:24], 'state': str(w['state'])[:24]}
            if isinstance(w.get('node'), str) and w['node']:
                row['node'] = w['node'][:40]
            if isinstance(w.get('model'), str) and w['model']:
                row['model'] = w['model'][:64]
            if isinstance(w.get('vendor'), str) and w['vendor']:
                row['vendor'] = w['vendor'][:32]
            workers.append(row)
        view['workers'] = workers
    raw_dossiers = report.get('dossiers')
    if isinstance(raw_dossiers, dict):
        dossiers = {}
        for key in ('hg1', 'reviewer_audit', 'hg2'):
            val = raw_dossiers.get(key)
            if isinstance(val, str) and val:
                dossiers[key] = val[:48000]
        if dossiers:
            view['dossiers'] = dossiers
    raw_sign = report.get('signing')
    if isinstance(raw_sign, dict):
        sign = {}
        for key in ('gate', 'mode', 'repo', 'subject_sha256', 'approve_cmd', 'reject_cmd', 'note',
                    'owner_status', 'owner_fingerprint'):
            val = raw_sign.get(key)
            if isinstance(val, str) and val:
                sign[key] = val[:400]
        if type(raw_sign.get('repo_id')) is int and raw_sign['repo_id'] > 0:
            sign['repo_id'] = raw_sign['repo_id']
        if sign:
            view['signing'] = sign
    raw_undine = report.get('undine_ui')
    if isinstance(raw_undine, dict) and raw_undine.get('readonly') is True:
        url = raw_undine.get('url')
        if (isinstance(url, str) and len(url) <= 200
                and (url.startswith('http://127.0.0.1:') or url.startswith('http://localhost:'))):
            view['undine_ui'] = {
                'url': url,
                'readonly': True,
                'embed': raw_undine.get('embed') is True,
                'label': str(raw_undine.get('label') or 'Undine 読み取り専用 UI')[:80],
            }
    raw_sch = report.get('schematic')
    if isinstance(raw_sch, dict) and isinstance(raw_sch.get('blocks'), list):
        blocks = []
        for b in raw_sch['blocks'][:20]:
            if not isinstance(b, dict) or not isinstance(b.get('id'), str) or not isinstance(b.get('label'), str):
                continue
            blocks.append({
                'id': b['id'][:32],
                'label': b['label'][:48],
                'sub': str(b.get('sub') or '')[:48],
                'kind': str(b.get('kind') or 'analog')[:16],
                'x': _float_num(b.get('x', 0)),
                'y': _float_num(b.get('y', 0)),
                'w': _float_num(b.get('w', 100)),
                'h': _float_num(b.get('h', 46)),
            })
        wires = []
        for w in (raw_sch.get('wires') or [])[:32]:
            if not isinstance(w, dict) or not isinstance(w.get('from'), str) or not isinstance(w.get('to'), str):
                continue
            wires.append({
                'from': w['from'][:32],
                'to': w['to'][:32],
                'label': str(w.get('label') or '')[:32],
                'style': str(w.get('style') or 'signal')[:16],
            })
        if blocks:
            view['schematic'] = {
                'title': str(raw_sch.get('title') or '回路構成プレビュー')[:80],
                'blocks': blocks,
                'wires': wires,
            }
    raw_xschem = report.get('xschem')
    if isinstance(raw_xschem, dict):
        try:
            view['xschem'] = validate_xschem_doc(raw_xschem)
        except INVALID:
            pass
    raw_traj = report.get('trajectory')
    if isinstance(raw_traj, list):
        traj = []
        for item in raw_traj[:24]:
            if not isinstance(item, dict):
                continue
            entry: dict[str, object] = {
                'ts': str(item.get('ts') or '')[:32],
                'role': str(item.get('role') or 'System')[:24],
                'model': str(item.get('model') or '')[:64],
                'action': str(item.get('action') or '')[:80],
                'outcome': str(item.get('outcome') or '')[:24],
                'summary': str(item.get('summary') or '')[:240],
            }
            if type(item.get('start_s')) in (int, float) and 0 <= item['start_s'] < 1e7:
                entry['start_s'] = round(float(item['start_s']), 2)
            if type(item.get('duration_s')) in (int, float) and 0 < item['duration_s'] < 1e7:
                entry['duration_s'] = round(float(item['duration_s']), 2)
            else:
                entry['duration_s'] = None
            if isinstance(item.get('node'), str) and item['node']:
                entry['node'] = item['node'][:40]
            if entry['action'] or entry['summary']:
                traj.append(entry)
        if traj:
            view['trajectory'] = traj
    f_trace, f_traj = _project_frontier_trace(report.get('frontier_trace'), work_nodes)
    if f_trace:
        view['frontier_trace'] = f_trace
        if 'trajectory' not in view and f_traj:
            view['trajectory'] = f_traj
    raw_margins = report.get('spec_margins')
    if isinstance(raw_margins, list):
        margins = []
        for m in raw_margins[:16]:
            if not isinstance(m, dict) or not isinstance(m.get('name'), str):
                continue
            direction = m.get('direction', 'max')
            if direction not in ('max', 'min'):
                continue
            margin: dict[str, object] = {
                'name': m['name'][:60],
                'unit': str(m.get('unit') or '')[:20],
                'measured': _float_num(m['measured']),
                'limit': _float_num(m['limit']),
                'direction': direction,
                'corner': str(m.get('corner') or '')[:32],
                'status': str(m.get('status') or 'PASS')[:16],
            }
            if m.get('target') is not None:
                margin['target'] = _float_num(m['target'])
            margins.append(margin)
        if margins:
            view['spec_margins'] = margins
    raw_waves = report.get('waveforms')
    if isinstance(raw_waves, list):
        waves = []
        for w in raw_waves[:4]:
            if not isinstance(w, dict) or not isinstance(w.get('title'), str) or not isinstance(w.get('points'), list):
                continue
            pts = []
            for pt in w['points'][:64]:
                if isinstance(pt, list) and len(pt) == 2:
                    pts.append([_float_num(pt[0]), _float_num(pt[1])])
            if len(pts) < 2:
                continue
            wave = {
                'title': w['title'][:80],
                'subtitle': str(w.get('subtitle') or '')[:120],
                'x_label': str(w.get('x_label') or '')[:32],
                'y_label': str(w.get('y_label') or '')[:32],
                'points': pts,
            }
            for opt in ('limit_low', 'limit_high', 'nominal'):
                if w.get(opt) is not None:
                    wave[opt] = _float_num(w[opt])
            waves.append(wave)
        if waves:
            view['waveforms'] = waves
    raw_ev = report.get('evidence_summary')
    if isinstance(raw_ev, dict):
        cliffs = []
        for cl in (raw_ev.get('near_cliffs') or [])[:3]:
            if not isinstance(cl, dict) or not isinstance(cl.get('name'), str):
                continue
            tone = str(cl.get('tone') or 'pass')
            if tone not in ('pass', 'warn', 'fail'):
                tone = 'pass'
            cliffs.append({
                'name': cl['name'][:60],
                'measured': str(cl.get('measured') or '')[:32],
                'limit': str(cl.get('limit') or '')[:32],
                'margin': str(cl.get('margin') or '')[:32],
                'corner': str(cl.get('corner') or '')[:40],
                'tone': tone,
            })
        trials = []
        for tr in (raw_ev.get('trials') or [])[:8]:
            if not isinstance(tr, dict) or not isinstance(tr.get('trial_id'), str):
                continue
            res = str(tr.get('result') or 'Fail')
            if res not in ('Pass', 'Fail'):
                continue
            trials.append({
                'trial_id': tr['trial_id'][:40],
                'work': str(tr.get('work') or 'Top')[:40],
                'result': res,
                'dut_short': str(tr.get('dut_short') or '')[:16],
                'summary': str(tr.get('summary') or '')[:140],
                'resolution': str(tr.get('resolution') or '')[:140],
                'is_current': tr.get('is_current') is True,
            })
        ev_out: dict[str, object] = {
            'claims_verified': _number(raw_ev.get('claims_verified', 0)),
            'claims_total': _number(raw_ev.get('claims_total', 0)),
            'unverified_assumptions': _number(raw_ev.get('unverified_assumptions', 0)),
            'dut_equivalence_ok': raw_ev.get('dut_equivalence_ok') is not False,
            'hard_blockers': _number(raw_ev.get('hard_blockers', 0)),
            'pending_checks': _number(raw_ev.get('pending_checks', 0)),
            'near_cliffs': cliffs,
            'trials': trials,
        }
        raw_reg = raw_ev.get('regret_summary')
        if isinstance(raw_reg, dict):
            ev_out['regret_summary'] = {
                'recommended_transition': str(raw_reg.get('recommended_transition') or '')[:48],
                'dominant_uncertainty': str(raw_reg.get('dominant_uncertainty') or '')[:40],
                'joint_defect_risk_ppm': _number(raw_reg.get('joint_defect_risk_ppm', 0)),
                'stop_loss_cents': _number(raw_reg.get('stop_loss_cents', 0)),
                'verify_net_cents': _signed_int(raw_reg.get('verify_net_cents', 0)),
                'micro_net_cents': _signed_int(raw_reg.get('micro_net_cents', 0)),
                'meso_net_cents': _signed_int(raw_reg.get('meso_net_cents', 0)),
                'macro_net_cents': _signed_int(raw_reg.get('macro_net_cents', 0)),
                'rationale': str(raw_reg.get('rationale') or '')[:200],
            }
        view['evidence_summary'] = ev_out
    raw_blocked = report.get('blocked_reasons')
    if isinstance(raw_blocked, list):
        blocked_out = []
        for item in raw_blocked[:16]:
            if not isinstance(item, dict) or not isinstance(item.get('code'), str):
                continue
            owner = str(item.get('owner') or 'ai')
            if owner not in ('ai', 'human'):
                owner = 'ai'
            blocked_out.append({
                'code': item['code'][:48],
                'target': str(item.get('target') or 'Top')[:64],
                'node': str(item.get('node') or '')[:48],
                'actual': str(item.get('actual') or '')[:120],
                'threshold': str(item.get('threshold') or '')[:120],
                'next_action': str(item.get('next_action') or '')[:220],
                'owner': owner,
            })
        if blocked_out:
            view['blocked_reasons'] = blocked_out
    raw_pre = report.get('pre_hg1_summary')
    if isinstance(raw_pre, dict):
        iv_pct_raw = raw_pre.get('interview_clarity_pct')
        iv_pm_raw = raw_pre.get('interview_clarity_permille')
        res_pct_raw = raw_pre.get('min_reserve_pct')
        res_pm_raw = raw_pre.get('min_reserve_permille')
        req_pm_raw = raw_pre.get('required_reserve_permille')
        view['pre_hg1_summary'] = {
            'interview_clarity_pct': None if iv_pct_raw is None else _number(iv_pct_raw),
            'interview_clarity_permille': None if iv_pm_raw is None else _number(iv_pm_raw),
            'interview_skipped': raw_pre.get('interview_skipped') is True,
            'interview_scored_by': str(raw_pre.get('interview_scored_by') or '')[:80],
            'feasibility_verdict': str(raw_pre.get('feasibility_verdict') or 'PENDING')[:32],
            'ralplan_status': str(raw_pre.get('ralplan_status') or 'PENDING')[:32],
            'ralplan_iteration': _number(raw_pre.get('ralplan_iteration', 0)),
            'ralplan_max_iterations': _number(raw_pre.get('ralplan_max_iterations', 5)),
            'skeleton_status': str(raw_pre.get('skeleton_status') or 'PENDING')[:24],
            'options_compared': _number(raw_pre.get('options_compared', 0)),
            'pre_mortem_bound': _number(raw_pre.get('pre_mortem_bound', 0)),
            'pre_mortem_total': _number(raw_pre.get('pre_mortem_total', 0)),
            'min_reserve_pct': None if res_pct_raw is None else _signed_int(res_pct_raw),
            'min_reserve_permille': None if res_pm_raw is None else _signed_int(res_pm_raw),
            'required_reserve_permille': 150 if req_pm_raw is None else _number(req_pm_raw),
            'freeze_allowed': raw_pre.get('freeze_allowed') is True,
        }
    # E-01 / E-02: Top-of-page Pre-HG1 Pipeline Bar & active running role telemetry.
    raw_pipe = report.get('pre_hg1_pipeline')
    if isinstance(raw_pipe, dict) and isinstance(raw_pipe.get('stages'), list):
        valid_statuses = {'not_run', 'running', 'revised', 'stopped', 'done', 'skipped'}
        stages_out = []
        for st in raw_pipe['stages'][:10]:
            if not isinstance(st, dict) or not isinstance(st.get('id'), str):
                continue
            status_val = str(st.get('status') or 'not_run')
            if status_val not in valid_statuses:
                status_val = 'not_run'
            s_row: dict[str, object] = {
                'id': st['id'][:32],
                'label': str(st.get('label') or st['id'])[:48],
                'status': status_val,
                'optional': st.get('optional') is True,
                'required': st.get('required') is True,
            }
            if isinstance(st.get('detail'), str) and st['detail']:
                s_row['detail'] = st['detail'][:120]
            if type(st.get('elapsed_s')) in (int, float) and 0 <= st['elapsed_s'] < 1e7:
                s_row['elapsed_s'] = round(float(st['elapsed_s']), 1)
            if type(st.get('started_at_ms')) is int and 0 <= st['started_at_ms'] < 2**53:
                s_row['started_at_ms'] = st['started_at_ms']
            if type(st.get('timeout_ms')) is int and 0 < st['timeout_ms'] < 2**53:
                s_row['timeout_ms'] = st['timeout_ms']
            if type(st.get('repair_retries')) is int and 0 <= st['repair_retries'] < 100:
                s_row['repair_retries'] = st['repair_retries']
            stages_out.append(s_row)
        pipe_out: dict[str, object] = {'stages': stages_out}
        raw_ar = raw_pipe.get('active_role')
        if isinstance(raw_ar, dict) and isinstance(raw_ar.get('role'), str):
            ar_out: dict[str, object] = {
                'role': raw_ar['role'][:32],
                'role_label': str(raw_ar.get('role_label') or raw_ar['role'])[:48],
                'model': str(raw_ar.get('model') or '')[:64],
                'vendor': str(raw_ar.get('vendor') or '')[:32],
                'iteration': _number(raw_ar.get('iteration', 0)),
                'repair_retries': _number(raw_ar.get('repair_retries', 0)),
            }
            if type(raw_ar.get('started_at_ms')) is int and 0 <= raw_ar['started_at_ms'] < 2**53:
                ar_out['started_at_ms'] = raw_ar['started_at_ms']
            if type(raw_ar.get('timeout_ms')) is int and 0 < raw_ar['timeout_ms'] < 2**53:
                ar_out['timeout_ms'] = raw_ar['timeout_ms']
            pipe_out['active_role'] = ar_out
        if stages_out:
            view['pre_hg1_pipeline'] = pipe_out
    # V-22: Timebox, finding queue, and step handoff telemetry
    raw_tb = report.get('ralplan_timebox')
    if isinstance(raw_tb, dict):
        tb_hits = [str(x)[:48] for x in (raw_tb.get('cache_hits') or []) if isinstance(x, str)][:16]
        view['ralplan_timebox'] = {
            'current_finding': str(raw_tb.get('current_finding') or '')[:160],
            'step_index': _number(raw_tb.get('step_index', 0)),
            'max_steps': _number(raw_tb.get('max_steps', 5)),
            'step_sec': _number(raw_tb.get('step_sec', 600)),
            'step_remaining_s': _number(raw_tb.get('step_remaining_s', 0)),
            'total_sec': _number(raw_tb.get('total_sec', 14400)),
            'total_remaining_s': _number(raw_tb.get('total_remaining_s', 0)),
            'remaining_findings_count': _number(raw_tb.get('remaining_findings_count', 0)),
            'timeout_handoffs': _number(raw_tb.get('timeout_handoffs', 0)),
            'cache_hits': tb_hits,
            'check_mode': 'fast' if raw_tb.get('check_mode') == 'fast' else 'full',
        }
    # E-03: Per-iteration ralplan history (never erases prior revised/rejected iterations).
    raw_iters = report.get('ralplan_iterations')
    if isinstance(raw_iters, list):
        iters_out = []
        for it in raw_iters[:10]:
            if not isinstance(it, dict) or type(it.get('iteration')) is not int:
                continue
            it_status = str(it.get('status') or 'RUNNING')[:24]
            it_row: dict[str, object] = {
                'iteration': _number(it['iteration']),
                'status': it_status,
            }
            raw_pl = it.get('planner')
            if isinstance(raw_pl, dict):
                ruled_out = []
                for ro in (raw_pl.get('ruled_out') or [])[:8]:
                    if isinstance(ro, dict) and isinstance(ro.get('id'), str):
                        ruled_out.append({
                            'id': ro['id'][:48],
                            'reason': str(ro.get('reason') or '')[:200],
                        })
                pms = []
                for pm in (raw_pl.get('pre_mortem') or [])[:8]:
                    if isinstance(pm, dict):
                        pms.append({
                            'id': str(pm.get('id') or '')[:32],
                            'scenario': str(pm.get('scenario') or '')[:200],
                            'mitigation_ref': str(pm.get('mitigation_ref') or '')[:80],
                        })
                pl_out: dict[str, object] = {
                    'model': str(raw_pl.get('model') or '')[:64],
                    'vendor': str(raw_pl.get('vendor') or '')[:32],
                    'adopted_option': str(raw_pl.get('adopted_option') or '')[:48],
                    'adopted_reason': str(raw_pl.get('adopted_reason') or '')[:220],
                    'ruled_out': ruled_out,
                    'assumptions': [str(a)[:220] for a in (raw_pl.get('assumptions') or [])[:12] if isinstance(a, str)],
                    'pre_mortem': pms,
                    'repair_retries': _number(raw_pl.get('repair_retries', 0)),
                }
                if type(raw_pl.get('elapsed_s')) in (int, float) and 0 <= raw_pl['elapsed_s'] < 1e7:
                    pl_out['elapsed_s'] = round(float(raw_pl['elapsed_s']), 1)
                it_row['planner'] = pl_out
            raw_ch = it.get('challenger')
            if isinstance(raw_ch, dict):
                ch_out: dict[str, object] = {
                    'model': str(raw_ch.get('model') or '')[:64],
                    'vendor': str(raw_ch.get('vendor') or '')[:32],
                    'verdict': str(raw_ch.get('verdict') or '')[:32],
                    'requires_repo_edit': raw_ch.get('requires_repo_edit') is True,
                    'concerns': [str(c)[:220] for c in (raw_ch.get('concerns') or [])[:12] if isinstance(c, str)],
                    'rationale': str(raw_ch.get('rationale') or '')[:240],
                    'repair_retries': _number(raw_ch.get('repair_retries', 0)),
                }
                if type(raw_ch.get('elapsed_s')) in (int, float) and 0 <= raw_ch['elapsed_s'] < 1e7:
                    ch_out['elapsed_s'] = round(float(raw_ch['elapsed_s']), 1)
                it_row['challenger'] = ch_out
            raw_cr = it.get('critic')
            if isinstance(raw_cr, dict):
                cr_out: dict[str, object] = {
                    'model': str(raw_cr.get('model') or '')[:64],
                    'vendor': str(raw_cr.get('vendor') or '')[:32],
                    'verdict': str(raw_cr.get('verdict') or '')[:32],
                    'requires_repo_edit': raw_cr.get('requires_repo_edit') is True,
                    'p0_loopholes': [str(p)[:220] for p in (raw_cr.get('p0_loopholes') or [])[:12] if isinstance(p, str)],
                    'p1_findings': [str(p)[:220] for p in (raw_cr.get('p1_findings') or [])[:12] if isinstance(p, str)],
                    'rationale': str(raw_cr.get('rationale') or '')[:240],
                    'repair_retries': _number(raw_cr.get('repair_retries', 0)),
                }
                if type(raw_cr.get('elapsed_s')) in (int, float) and 0 <= raw_cr['elapsed_s'] < 1e7:
                    cr_out['elapsed_s'] = round(float(raw_cr['elapsed_s']), 1)
                it_row['critic'] = cr_out
            iters_out.append(it_row)
        if iters_out:
            view['ralplan_iterations'] = iters_out
    # E-04: Per-role models, vendors, same-model notice, and unassigned/auth warnings.
    raw_rm = report.get('role_models')
    if isinstance(raw_rm, dict) and isinstance(raw_rm.get('roles'), list):
        roles_out = []
        for r in raw_rm['roles'][:8]:
            if not isinstance(r, dict) or not isinstance(r.get('id'), str):
                continue
            r_row: dict[str, object] = {
                'id': r['id'][:32],
                'label': str(r.get('label') or r['id'])[:48],
                'model': str(r.get('model') or '')[:64],
                'vendor': str(r.get('vendor') or '')[:32],
                'configured': r.get('configured') is not False,
            }
            if isinstance(r.get('warning'), str) and r['warning']:
                r_row['warning'] = r['warning'][:160]
            roles_out.append(r_row)
        if roles_out:
            view['role_models'] = {
                'roles': roles_out,
                'same_planner_challenger_model': raw_rm.get('same_planner_challenger_model') is True,
                'warnings': [str(w)[:180] for w in (raw_rm.get('warnings') or [])[:8] if isinstance(w, str)],
            }
    # E-05: Detailed prism-interview breakdown (6 dimensions or skipped + 4 essentials).
    raw_iv = report.get('interview_detail')
    if isinstance(raw_iv, dict):
        dims_out = []
        for d in (raw_iv.get('dimensions') or [])[:8]:
            if not isinstance(d, dict) or not isinstance(d.get('id'), str):
                continue
            dims_out.append({
                'id': d['id'][:40],
                'label': str(d.get('label') or d['id'])[:48],
                'clarity_permille': _number(d.get('clarity_permille', 0)),
                'open_questions': _number(d.get('open_questions', 0)),
            })
        ess_out = []
        for e in (raw_iv.get('essentials') or [])[:8]:
            if not isinstance(e, dict) or not isinstance(e.get('field'), str):
                continue
            ess_out.append({
                'field': e['field'][:40],
                'label': str(e.get('label') or e['field'])[:48],
                'ok': e.get('ok') is True,
                'detail': str(e.get('detail') or '')[:120],
            })
        raw_sb = raw_iv.get('scored_by')
        sb_out = None
        if isinstance(raw_sb, dict):
            sb_out = {
                'role': str(raw_sb.get('role') or 'unspecified')[:40],
                'agent': str(raw_sb.get('agent') or 'unspecified')[:64],
                'independent': raw_sb.get('independent') is True,
            }
        raw_nq = raw_iv.get('next_question')
        nq_out = None
        if isinstance(raw_nq, dict) and isinstance(raw_nq.get('question'), str):
            nq_out = {
                'dimension': str(raw_nq.get('dimension') or '')[:48],
                'question': raw_nq['question'][:240],
            }
        iv_pm_d = raw_iv.get('clarity_permille')
        view['interview_detail'] = {
            'skipped': raw_iv.get('skipped') is True,
            'ready_for_ralplan': raw_iv.get('ready_for_ralplan') is True,
            'clarity_permille': None if iv_pm_d is None else _number(iv_pm_d),
            'self_scored_warning': raw_iv.get('self_scored_warning') is True,
            'self_scored_notice': str(raw_iv.get('self_scored_notice') or '')[:220],
            'scored_by': sb_out,
            'dimensions': dims_out,
            'next_question': nq_out,
            'essentials': ess_out,
        }
    # E-06: Out-of-workflow planning authoring activity (branch / commits / dirty files / elapsed).
    raw_pa = report.get('planning_activity')
    if isinstance(raw_pa, dict):
        pa_out: dict[str, object] = {
            'active': raw_pa.get('active') is True,
            'label': str(raw_pa.get('label') or '検査と見本を作成中')[:80],
            'branch': str(raw_pa.get('branch') or '')[:64],
            'commits': _number(raw_pa.get('commits', 0)),
            'changed_files': _number(raw_pa.get('changed_files', 0)),
        }
        if type(raw_pa.get('started_at_ms')) is int and 0 <= raw_pa['started_at_ms'] < 2**53:
            pa_out['started_at_ms'] = raw_pa['started_at_ms']
        if isinstance(raw_pa.get('last_tool'), str) and raw_pa['last_tool']:
            pa_out['last_tool'] = raw_pa['last_tool'][:48]
        view['planning_activity'] = pa_out


def _chip_dag_report(view, report):
    """Project `prism oracle-dag --json` output or `prism.chip-dag-status/v1` directly for live monitoring."""
    dag_doc = report.get('dag_status') if isinstance(report.get('dag_status'), dict) else report
    _require(dag_doc.get('schema') == 'prism.chip-dag-status/v1' and dag_doc.get('can_tapeout') is False)
    nodes = dag_doc.get('nodes')
    _require(isinstance(nodes, dict) and nodes)
    waves = dag_doc.get('parallel_waves')
    _require(isinstance(waves, list) and 1 <= len(waves) <= 8)
    work_nodes = [w for wave in waves if isinstance(wave, list) for w in wave if isinstance(w, str) and w.startswith('W_')]
    _require(1 <= len(work_nodes) <= 12)
    commit_raw = report.get('candidate_commit') or report.get('frozen_commit')
    if isinstance(commit_raw, str):
        view['commit'] = commit_sha(commit_raw)
    view['profile'] = 'prism.chip-dag-status/v1'
    view['work_nodes'] = work_nodes
    view['work_waves'] = [[str(w) for w in wave] for wave in waves]
    raw_cg = report.get('compiled_graph')
    if isinstance(raw_cg, dict) and isinstance(raw_cg.get('critical_path_works'), list):
        cp_works = [w for w in raw_cg['critical_path_works'][:12] if isinstance(w, str) and w in work_nodes]
        if cp_works:
            view['critical_path_works'] = cp_works
    f_trace, f_traj = _project_frontier_trace(report.get('frontier_trace'), work_nodes)
    if f_trace:
        view['frontier_trace'] = f_trace
        if f_traj:
            view['trajectory'] = f_traj
    g1_node = nodes.get(G1) or {}
    b_node = nodes.get('A_budget_check') or {}
    integ_ids = [nid for nid, info in nodes.items() if nid != G1 and isinstance(info, dict) and info.get('kind') == 'Integration']
    if integ_ids:
        view['integration_label'] = f'{integ_ids[0]} · 統合'
    frozen_flag = bool(dag_doc.get('skeleton_frozen'))
    view['states']['skeleton'] = str(g1_node.get('status') or 'Unverified')[:40]
    view['states']['freeze'] = 'frozen' if frozen_flag else 'unfrozen'
    if frozen_flag:
        view['states']['hg1'] = 'frozen'
    view['work'] = {w: str((nodes.get(w) or {}).get('status') or 'Unverified')[:40] for w in work_nodes}
    valid_cnt = sum(1 for v in view['work'].values() if v == 'Valid')
    view['states']['work'] = f'{valid_cnt} / {len(work_nodes)} Valid'
    view['states']['budget'] = str(b_node.get('verdict') or b_node.get('status') or 'Pending')[:40]
    if integ_ids:
        view['states']['physical'] = str((nodes.get(integ_ids[0]) or {}).get('status') or 'Unverified')[:40]
    raw_fc = b_node.get('forecast')
    raw_al = b_node.get('allocated')
    forecast: dict = raw_fc if isinstance(raw_fc, dict) else {}
    allocated: dict = raw_al if isinstance(raw_al, dict) else {}
    rows = []
    for metric, f_row in sorted(forecast.items()):
        if isinstance(f_row, dict) and type(f_row.get('used_ceil')) is int:
            a_row = allocated.get(metric) if isinstance(allocated.get(metric), dict) else {}
            rem = f_row.get('remaining_floor')
            cap_val = _number(f_row['used_ceil'] + rem) if (type(rem) is int and (f_row['used_ceil'] + rem) > 0) else None
            if cap_val is None and isinstance(a_row, dict) and type(a_row.get('used_ceil')) is int and type(a_row.get('remaining_floor')) is int:
                cand_cap = a_row['used_ceil'] + a_row['remaining_floor']
                if cand_cap > 0:
                    cap_val = _number(cand_cap)
            rows.append({'metric': str(metric)[:40], 'value': _number(f_row['used_ceil']), 'limit': cap_val})
    if rows:
        view['basis'] = 'measured' if valid_cnt == len(work_nodes) else 'forecast'
        view['charts'] = [{'label': 'Chip Budget', 'rows': rows}]


def project(mode, report, *, build=None, live=False):
    """Only whitelisted labels and numeric fields may reach the browser."""
    is_chip_dag = (
        report.get('schema') == 'prism.chip-dag-status/v1'
        or (isinstance(report.get('dag_status'), dict) and report['dag_status'].get('schema') == 'prism.chip-dag-status/v1')
    )
    is_chip_prog = report.get('schema') == 'prism.chip-progress/v1'
    domain_ok = (
        is_chip_dag
        or report.get('domain') == mode
        or (is_chip_prog and mode in ('chip', 'undine') and report.get('domain') in ('chip', 'undine'))
    )
    _require(domain_ok and report.get('can_promote') is False and report.get('can_tapeout', False) is False)
    view = empty(mode, 'pi' if live else 'file')
    if is_chip_dag:
        _chip_dag_report(view, report)
        return view
    schema = report.get('schema')
    states = view['states']
    if mode == 'undine' and 'approval_mode' in report:
        _require(report['approval_mode'] in MODES.values())
        view['approval_mode'] = report['approval_mode']
    if schema == 'prism.chip-progress/v1':
        _chip_progress(view, report)
        return view
    if report.get('operation') == 'doctor' and isinstance(report.get('checks'), list):
        valid_doctor_states = {'PASS', 'WARN', 'SKIPPED', 'FAIL'}
        norm_checks = []
        counts = {'PASS': 0, 'WARN': 0, 'SKIPPED': 0, 'FAIL': 0}
        for item in report['checks']:
            _require(isinstance(item, dict) and isinstance(item.get('name'), str) and isinstance(item.get('status'), str))
            st = item['status']
            _require(st in valid_doctor_states)
            counts[st] += 1
            norm_checks.append({
                'name': item['name'],
                'status': st,
                'detail': str(item.get('detail') or '')[:320],
            })
        view['doctor'] = {
            'ok': bool(report.get('ok')),
            'strict': bool(report.get('strict')),
            'counts': counts,
            'checks': norm_checks,
        }
        view['blockers'] = [f'{c["name"]}: {c["detail"]}' for c in norm_checks if c['status'] == 'FAIL']
        view['notes'] = [f'{c["name"]} ({c["status"]}): {c["detail"]}' for c in norm_checks if c['status'] in ('SKIPPED', 'WARN')]
        return view
    if schema == 'prism.workflow/v1':
        _review(view, report, live=live)
    elif mode == 'undine' and schema == 'prism.personal-hg1-state/v1':
        status = report['status']
        _require(status in ('ready_for_checkpoint', 'awaiting_human_signature', 'approved_pending_merge',
                            'rejected', 'frozen') and report['can_tapeout'] is False
                 and report['g1_frozen'] is (status == 'frozen') and report['work_released'] is (status == 'frozen'))
        _require(digest(report['subject']) == report['subject_sha256'])
        view['commit'] = commit_sha(report['subject']['ci']['merge_sha'])
        view['profile'] = 'undine'
        states['hg1'] = status
        if status == 'frozen':
            _require(report['signature_verified'] is True)
            states.update(freeze='frozen', work='work_released')
    else:
        view['commit'] = commit_sha(report['commit_sha'])
        if mode == 'undine' and schema is None:
            _work(view, report)
        elif mode == 'mock' and schema == 'prism.gate-result/v1':
            node = report['node']
            _require(node in NODES['mock'] and report['run'] in ('fast', 'full') and report['result'] in ('Pass', 'Fail'))
            states['work'] = report['run'] + ' · ' + report['result']
            limits = {}
            if build is not None:
                _require(build['schema'] == 'prism.build/v1' and all(
                    report[k] == build[k] for k in ('domain', 'node', 'base_sha', 'commit_sha', 'run', 'undine_lock_hash')))
                limits = build['contracts']['C_budget.' + node]
            view.update(basis='trial', charts=[{'label': node, 'rows': _rows('mock', report['budget'], limits)}])
            if 'budget_audit' in report:
                check = report['budget_audit']['check']
                _require(check in ('Pass', 'Fail', 'Pending'))
                states['budget'] = check
        elif mode == 'mock' and schema == 'prism.budget-audit/v1':
            _require(report['check'] in ('Pass', 'Fail', 'Pending') and type(report['all_measured']) is bool)
            states['budget'] = report['check']
            _forecast(view, report, report['limits'])
        else:
            raise ValueError('unsupported report')
    return view


def snapshot(mode, path, *, project_meta=None):
    target = Path(path)
    if not target.exists():
        meta = project_meta or {}
        return empty(
            mode,
            'empty',
            project=meta.get('project'),
            work_nodes=meta.get('work_nodes'),
            work_waves=meta.get('work_waves'),
        )
    try:
        report = load_json(target)
        build = None
        if report.get('schema') == 'prism.gate-result/v1' and target.name == 'GateResult.json':
            sidecar = target.with_name('BuildSpec.json')
            if sidecar.exists():
                build = load_json(sidecar)
        return project(mode, report, build=build)
    except INVALID:
        return empty(mode, 'invalid')
