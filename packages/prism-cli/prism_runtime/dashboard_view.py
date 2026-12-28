"""Project one observation for display. Never merge reports or issue permissions."""
from pathlib import Path

from prism_core.canonical import commit_sha, digest, hex_digest
from prism_core.dag import G1
from prism_core.hg1 import MODES
from prism_core.l1 import DAC, SENSOR
from prism_core.review import DISTILL, HG1, HG2

from .dashboard_progress import (
    INVALID,
    add_progress_sections, compute_stop_label,
    number as _number,
    project_frontier_trace,
    require as _require,
)
from .documents import load_json, parse_quantities, read_file

AXES = {
    'mock': ('area_um2', 'i_tx_ua', 'power_uw', 'noise_uv'),
    DAC: ('area_um2', 'static_na', 'static_nw'),
    SENSOR: ('area_um2', 'idd_ua', 'power_nw_at_1320mv'),
}
NODES = {'mock': ('W_frontend', 'W_qualifier'), DAC: ('W_dac',), SENSOR: ('W_analog', 'W_digital')}
GATES = {HG1: 'hg1', DISTILL: 'edv', HG2: 'hg2'}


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


def _progress_identity(view, report):
    """Copy the project, commit, Work topology and phase states; returns the declared Work ids."""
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
    return work_nodes


def _require_consistent_phases(view):
    """Fail closed on impossible HG1 -> Freeze -> Work/HG2 phase combinations."""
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


def _progress_charts(items):
    charts = []
    for item in items:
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
    return charts


def _chip_progress(view, report):
    """Project chip-agnostic live progress JSON (prism.chip-progress/v1). Never grants authority."""
    work_nodes = _progress_identity(view, report)
    _require_consistent_phases(view)
    basis = report.get('basis', 'measured')
    _require(basis in ('empty', 'reference', 'allocation', 'nominal', 'trial', 'forecast', 'measured'))
    view['basis'] = basis
    if isinstance(report.get('updated_utc'), str) and report['updated_utc']:
        view['updated_utc'] = report['updated_utc'][:32]
    view['charts'] = _progress_charts(report.get('charts', []))
    add_progress_sections(view, report, work_nodes)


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
    f_trace, f_traj = project_frontier_trace(report.get('frontier_trace'), work_nodes)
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
    stopped_works = report.get('budget_stopped_works')
    stopped = compute_stop_label(report.get('compute_budget_status'), stopped_works)
    if stopped:
        view['states']['budget'] = stopped
        for wid in work_nodes:
            if isinstance(stopped_works, list) and wid in stopped_works:
                view['work'][wid] = stopped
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
