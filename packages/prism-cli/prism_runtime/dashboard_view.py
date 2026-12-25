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


def empty(mode, source='waiting'):
    """An explicit reference plan, never the alleged state of an existing chip."""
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
    if isinstance(report.get('integration_label'), str) and report['integration_label']:
        view['integration_label'] = report['integration_label'][:80]
    if isinstance(report.get('dag_label'), str) and report['dag_label']:
        view['dag_label'] = report['dag_label'][:160]
    raw_states = report.get('states')
    _require(isinstance(raw_states, dict))
    for key, val in raw_states.items():
        if key in ('skeleton', 'hg1', 'freeze', 'work', 'budget', 'physical', 'hg2', 'edv') and isinstance(val, str):
            view['states'][key] = val[:40]
    raw_work = report.get('work')
    if isinstance(raw_work, dict):
        view['work'] = {k: str(v)[:40] for k, v in raw_work.items() if k in work_nodes}
    # Fail closed on impossible HG1 -> Freeze -> Work/HG2 phase combinations.
    unapproved_hg1 = {'ready_for_review', 'ready_for_checkpoint', 'awaiting_human_signature',
                      'approved_pending_merge', 'rejected', 'blocked', 'vetoed'}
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
    _require(basis in ('reference', 'allocation', 'nominal', 'trial', 'forecast', 'measured'))
    view['basis'] = basis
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
            if isinstance(item.get('node'), str) and item['node']:
                entry['node'] = item['node'][:40]
            if entry['action'] or entry['summary']:
                traj.append(entry)
        if traj:
            view['trajectory'] = traj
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


def project(mode, report, *, build=None, live=False):
    """Only whitelisted labels and numeric fields may reach the browser."""
    _require(report['domain'] == mode and report['can_promote'] is False
             and report.get('can_tapeout', False) is False)
    view = empty(mode, 'pi' if live else 'file')
    schema = report.get('schema')
    states = view['states']
    if mode == 'undine' and 'approval_mode' in report:
        _require(report['approval_mode'] in MODES.values())
        view['approval_mode'] = report['approval_mode']
    if schema == 'prism.chip-progress/v1':
        _chip_progress(view, report)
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


def snapshot(mode, path):
    try:
        report = load_json(path)
        build = None
        if report.get('schema') == 'prism.gate-result/v1' and path.name == 'GateResult.json':
            sidecar = path.with_name('BuildSpec.json')
            if sidecar.exists():
                build = load_json(sidecar)
        return project(mode, report, build=build)
    except INVALID:
        return empty(mode, 'invalid')
