"""Post-Freeze DAC screening. Nominal electrical evidence cannot certify an L3 Work."""
from .budget import combine
from .canonical import canonical, commit_sha, digest, fields, hex_digest, port_digest
from .dac import electrical, transfer_metrics
from .dag import G1
from .l1 import DAC, validate_record, validate_tags

WORK = 'W_dac'
DESIGN = 'workspace/cells/W_dac/design.json'
GATE = 'prism.undine-work-ci/v2'
WIDTHS = (2, 4)


def validate_design(value):
    fields(value, {'schema', 'work', 'driver_n_um'}, 'DAC design')
    if (value['schema'] != 'prism.dac-design/v1' or value['work'] != WORK
            or type(value['driver_n_um']) is not int or value['driver_n_um'] not in WIDTHS):
        raise ValueError('expected a measured DAC variant with a 2 or 4 um output NMOS')


def work_build(base, design, merged, request):
    validate_tags(base, 'build')
    validate_design(design)
    if (base['recipe'] != DAC or base['node'] != G1 or base['sources'][DESIGN] != digest(design)
            or request['engine_sha'] != base['engine_sha'] or request['ci_sha'] != base['ci_sha']
            or request['recipe'] != DAC or type(request['epoch']) is not int or request['epoch'] != base['epoch']):
        raise ValueError('wrong Work source, epoch or release')
    return {**base, 'schema': 'prism.dac-work-build/v1', 'level': 'schematic', 'node': WORK, 'design': design,
            'hg1_merged_sha': commit_sha(merged), 'request_sha256': digest(request),
            'contract_sha256': hex_digest(request['contract_sha256'], 'frozen contract')}


def dependencies(nodes, build):
    """Immutable contracts and G1 survive a DUT edit. Invalidate consumers along bind edges only."""
    sources = build['sources']
    values = {'C_if': build['contracts'], 'C_floorplan': build['floorplan'], 'C_budget': build['budget'],
              G1: build['request_sha256'], WORK: sources[DESIGN]}
    keys: dict[str, str] = {}
    for node in nodes:
        inputs = {k+'.'+p: port_digest(k, p, keys[k]) for k, p in node.binds}
        keys[node.id] = digest({'node': node.id, 'inputs': inputs, 'value': values.get(node.id),
                                'lock': build['undine_lock_hash'], 'engine': build['engine_sha'],
                                'ci': build['ci_sha'], 'epoch': build['epoch'], 'hg1': build['hg1_merged_sha']})
    return keys


def invalidated(previous, current):
    """Report changed verification inputs, never transfer a Pass between commits."""
    fields(previous, current.keys(), 'previous DAC dependencies')
    return sorted(k for k in current if previous[k] != current[k])


def _static_rows(plan, used):
    rows = {}
    for key, limits in (('allocation', plan['allocations'][WORK]), ('total', plan['total'])):
        rows[key] = {axis: combine('Sum', [quantity], limits[axis]) for axis, quantity in used.items()}
    excess = [key+'.'+axis for key, row in rows.items() for axis, item in row.items() if item['over']]
    return rows, excess


def audit(plan, static_na, mv):
    # 1 nA * 1 mV = 1 pW. Round up once to avoid hiding a fractional nW overrun.
    used = {'static_na': static_na, 'static_nw': (static_na * mv + 999) // 1000}
    rows, excess = _static_rows(plan, used)
    return {**rows, 'area_um2': None, 'excess': excess, 'status': 'Fail' if excess else 'Incomplete',
            'missing': ['area_um2'], 'can_apply_eco': False}


def area_audit(plan, areas):
    """One geometric union, split on the protected Work boundary. No estimates or ECO."""
    fields(areas, {'core_nm2', 'work_nm2', 'overhead_nm2', 'union_nm2', 'metal_nm2'}, 'tile areas')
    fields(areas['metal_nm2'], {'met1', 'met2', 'met3', 'met4'}, 'routing layers')
    metals = list(areas['metal_nm2'].values())
    core, work, extra, union = [areas[k+'_nm2'] for k in ('core', 'work', 'overhead', 'union')]
    allocated = plan['allocations'][WORK]['area_um2']
    reserve, total = plan['reserve_um2'], plan['total']['area_um2']
    if (any(type(n) is not int or not 0 < n < 2**53 for n in (core, work, extra, union, *metals, allocated, reserve, total))
            or work + extra != union or core > work or max(metals) > union or union > core + sum(metals)
            or allocated + reserve != total):
        raise ValueError('inconsistent geometric union or area allocation')
    rows = {key: combine('Sum', [(value+999999)//1000000], cap) for key, value, cap in (
        ('allocation', work, allocated), ('reserve', extra, reserve), ('total', union, total))}
    return {'area_um2': rows, 'excess': [key for key, row in rows.items() if row['over']],
            'status': 'Fail' if any(row['over'] for row in rows.values()) else 'Incomplete',
            'missing': ['tile_pex_currents', 'tile_pex_power'], 'can_apply_eco': False}


def pvt_cases(spec):
    """The same ordered matrix drives diagnostic runs and missing-evidence reporting."""
    post, cfg = spec['post_hg1'], spec['l1']
    nominal = [cfg[k] for k in ('corner', 'vdd_mv', 'temp_c')]
    if (any(type(post[k]) is not list or len(post[k]) != 3 for k in ('corners', 'vdd_mv', 'temp_c'))
            or any(type(n) is not int for n in post['vdd_mv']+post['temp_c'])
            or any(type(c) is not str for c in post['corners'])):
        raise ValueError('unexpected DAC PVT matrix axes')
    cases = [[corner, mv, temp] for corner in post['corners'] for mv in post['vdd_mv'] for temp in post['temp_c']]
    if cases.count(nominal) != 1 or len({tuple(c) for c in cases}) != 27:
        raise ValueError('unexpected DAC PVT matrix')
    return nominal, cases


def pvt_point(build, case, record):
    """Keep nominal accuracy limits distinct from the post-HG1 reversal and current checks."""
    fields(record, {'samples', 'meas_uv', 'path_abs_peak_na', 'supply_abs_peak_na'}, 'DAC projection')
    spec = build['contracts']
    nominal, cases = pvt_cases(spec)
    if not isinstance(case, list) or case not in cases or any(type(v) is not int for v in case[1:]):
        raise ValueError('unrecognized DAC case')
    corner, mv, temp = case
    if case == nominal:
        values = electrical(build, record)
        metrics = {k: v for k, v in values.items() if k not in ('samples', 'margins', 'blockers')}
        failures = list(values['blockers'])
    else:
        metrics = transfer_metrics(dict(spec['l1'], corner=corner, vdd_mv=mv, temp_c=temp), record)
        failures = []
        if metrics['min_step_uv'] < 0:
            failures.append('reversal')
        if metrics['path_abs_peak_na'] > spec['limits']['max_path_na']:
            failures.append('max_path_na')
    budget = audit(build['budget'], metrics['max_static_na'], mv)
    return {'case': case, **metrics, 'static_nw': budget['allocation']['static_nw']['used_ceil'],
            'failures': failures + budget['excess']}


def pvt_summary(build, observations):
    """Recompute from a complete measurement matrix. Never grants Work or physical signoff."""
    nominal, cases = pvt_cases(build['contracts'])
    if len(observations) != len(cases):
        raise ValueError('incomplete DAC PVT observations')
    index = {digest(case): pvt_point(build, case, record) for case, record in observations}
    if len(index) != len(cases):
        raise ValueError('duplicate DAC PVT observation')
    rows = [index[digest(case)] for case in cases]
    worst = {}
    for key in ('min_step_uv', 'max_error_uv', 'max_drift_uv', 'max_static_na', 'static_nw',
                'path_abs_peak_na', 'supply_abs_peak_na'):
        limit = (min if key == 'min_step_uv' else max)(r[key] for r in rows)
        worst[key] = {'value': limit, 'cases': [r['case'] for r in rows if r[key] == limit]}
    failed = [r['case'] for r in rows if r['failures']]
    return {'cases': rows, 'worst': worst, 'failed_cases': failed, 'nominal': nominal,
            'electrical_screen': 'Fail' if failed else 'Pass', 'device_stress': 'Unverified'}


def tile_integration(build, scope, observations):
    """One tile, one extraction, one set of measurements. No receipt or release authority."""
    fields(scope, {'source', 'design', 'plan_sha256', 'gds_sha256', 'rc_sha256', 'contract_sha256',
                   'budget_sha256', 'undine_lock_hash', 'areas'}, 'full DAC tile inputs')
    validate_design(scope['design'])
    for key in ('plan_sha256', 'gds_sha256', 'rc_sha256', 'undine_lock_hash'):
        hex_digest(scope[key], key)
    plan = build['budget']
    fields(plan['allocations'], {WORK}, 'single DAC Work')
    if (scope['source'] != 'full_tile_extraction' or scope['contract_sha256'] != digest(build['contracts'])
            or scope['budget_sha256'] != digest(plan)):
        raise ValueError('expected a full tile under the same contract and budget')
    areas = area_audit(plan, scope['areas'])
    pin = digest(scope)
    points, bindings = [], []
    for item in observations:
        fields(item, {'source_sha256', 'tb_sha256', 'case', 'measurement'}, 'tile observation')
        if item['source_sha256'] != pin:
            raise ValueError('mixed DAC tile measurement')
        points.append((item['case'], item['measurement']))
        bindings.append({'case': item['case'], 'tb_sha256': hex_digest(item['tb_sha256'], 'tile testbench'),
                         'measurement_sha256': digest(item['measurement'])})
    pvt = pvt_summary(build, points)
    if len({b['tb_sha256'] for b in bindings}) != len(points):
        raise ValueError('repeated tile testbench')
    by_case = {digest(b['case']): b for b in bindings}
    ordered = [by_case[digest(row['case'])] for row in pvt['cases']]
    expected = [{'case': b['case'], 'tb_sha256': b['tb_sha256']} for b in ordered]
    if digest(expected) != digest(build['tile_benches']):
        raise ValueError('tile testbench differs from the frozen case')
    # Find the worst power *after* multiplying the paired I and V at each condition.
    worst = pvt['worst']
    quantities = {'static_na': worst['max_static_na'], 'static_nw': worst['static_nw']}
    rows, over = _static_rows(plan, {axis: item['value'] for axis, item in quantities.items()})
    excess = ['area_um2.'+key for key in areas['excess']] + over
    budget = {'status': 'Fail' if excess else 'Pass', 'excess': excess, 'missing': [],
              'area_um2': areas['area_um2'], **rows, 'worst': quantities, 'can_apply_eco': False}
    # Neither the supply peak nor the path peak is a static current allocation.
    return {'scope': scope, 'source_sha256': pin, 'budget': budget,
            'bindings': ordered, 'pvt': pvt,
            'status': 'Fail' if excess or pvt['failed_cases'] else 'Measured',
            'can_promote': False, 'can_tapeout': False}


def readiness(spec):
    """Only the nominal schematic is measured. Enumerate every missing corner and physical input."""
    post = spec['post_hg1']
    nominal, cases = pvt_cases(spec)
    return {'pvt': {'measured': [nominal], 'missing': [c for c in cases if c != nominal]},
            'physical': {'gds_sha256': None, 'missing': post['physical'], 'status': 'Unverified'},
            'submission': {'shuttle': spec['reference_shuttle'], 'status': 'Blocked',
                           'blockers': [*(('reference_only',) if spec['reference_only'] else ()),
                                        'incomplete_pvt', 'physical_signoff_missing',
                                        'budget_incomplete', 'integration_missing', 'hg2_missing']}}


def screen(build, record):
    metrics = electrical(build, record)
    budget = audit(build['budget'], metrics['max_static_na'], build['contracts']['l1']['vdd_mv'])
    failures = metrics['blockers'] + budget['excess']
    return {'metrics': metrics, 'budget_audit': budget,
            'result': 'Fail' if failures else 'Pass', 'failures': failures}


def compare_drivers(build, records, *, veto=False, remaining=2):
    """Nominal only. A Pareto suggestion has no review or promotion authority."""
    if (type(veto) is not bool or type(remaining) is not int or remaining < 0
            or set(records) != set(WIDTHS) or any(type(w) is not int for w in records)):
        raise ValueError('expected a complete two-driver comparison')
    rows = [{'driver_n_um': w, **screen(build, records[w])} for w in sorted(records)]

    def cost(row):
        m = row['metrics']
        return m['max_error_uv'], m['max_static_na'], -m['min_step_uv']

    def dominates(a, b):
        return cost(a) != cost(b) and all(x <= y for x, y in zip(cost(a), cost(b), strict=True))

    passed = [row for row in rows if not row['failures']]
    front = [row for row in passed if not any(dominates(other, row) for other in passed)]
    front.sort(key=lambda row: (*cost(row), row['driver_n_um']))
    stop = None
    if veto:
        stop = 'vetoed'
    elif remaining < len(WIDTHS):
        stop = 'budget_exhausted'
    elif not front:
        stop = 'no_feasible_design'
    return {'candidates': rows, 'pareto_um': [r['driver_n_um'] for r in front],
            'reason': stop or 'min_error_then_current_then_max_step_then_width',
            'suggested_um': None if stop else front[0]['driver_n_um']}


def assess(nodes, build, record, vectors):
    """Validate the native record and produce the reproducible part of the measurement receipt."""
    validate_design(build['design'])
    if (build['schema'] != 'prism.dac-work-build/v1' or build['level'] != 'schematic' or build['node'] != WORK
            or build['recipe'] != DAC or build['domain'] != 'undine' or build['sources'][DESIGN] != digest(build['design'])):
        raise ValueError('wrong DAC Work build')
    validate_record(build, record, 'prism.dac-work-evidence/v1')
    return {'schema': 'prism.dac-screen/v1', 'domain': 'undine', 'node': WORK, 'level': 'schematic',
            'recipe': DAC, 'epoch': build['epoch'], 'hg1_merged_sha': build['hg1_merged_sha'],
            'request_sha256': build['request_sha256'], 'contract_sha256': build['contract_sha256'],
            'design_sha256': digest(build['design']), 'vectors_sha256': hex_digest(vectors, 'raw vectors'),
            'dependencies': dependencies(nodes, build), **screen(build, record), 'work_result': 'Unverified',
            'can_promote': False, 'can_merge': False, 'can_checkpoint': False, 'can_tapeout': False,
            **readiness(build['contracts'])}


def transient_point(build, metrics):
    """Apply no new gate limits. Quantify excursions above/below the two measured endpoints."""
    fields(metrics, {'samples', 'meas_uv', 'path_abs_peak_na', 'supply_abs_peak_na',
                     'edges', 'max_step_ps'}, 'DAC transient')
    projected = transfer_metrics(build['contracts']['l1'], metrics)
    edges = metrics['edges']
    if (not isinstance(edges, list) or len(edges) != 3 or type(metrics['max_step_ps']) is not int
            or not 0 < metrics['max_step_ps'] <= 500000):
        raise ValueError('missing DAC transitions or invalid time step')
    for index, row in zip((8, 16, 17), edges, strict=True):
        fields(row, {'codes', 'from_uv', 'to_uv', 'above_uv', 'below_uv', 'outside_uv_ns'}, 'DAC edge')
        samples = metrics['samples']
        if (row['codes'] != [samples[index*2-1]['code'], samples[index*2]['code']]
                or any(type(v) is not int for k, v in row.items() if k != 'codes')
                or row['to_uv'] != samples[index*2]['out_uv']
                or min(row[k] for k in ('above_uv', 'below_uv', 'outside_uv_ns')) < 0
                or row['outside_uv_ns'] > 40000*(max(row['above_uv'], row['below_uv'])+1)):
            raise ValueError('inconsistent DAC edge or excursion area')
    return {**projected, 'max_step_ps': metrics['max_step_ps'], 'edges': edges}


def mismatch_summary(build, reference, controls, draws):
    """Re-evaluate nominal limits on the fixed mismatch panel. The extrema are not yield estimates."""
    if canonical(controls) != canonical(reference):
        raise ValueError('seed changed the mismatch-disabled TT control')
    if (len(draws) < 2 or len({digest(m) for m in [reference, *draws.values()]}) != len(draws)+1):
        raise ValueError('repeated or invariant mismatch measurements')
    points = {key: electrical(build, data) for key, data in draws.items()}
    for key, point in points.items():
        budget = audit(build['budget'], point['max_static_na'], build['contracts']['l1']['vdd_mv'])
        point['blockers'].extend(budget['excess'])
    envelope = []
    for i, baseline in enumerate(reference['samples']):
        out = {k: point['samples'][i]['out_uv'] for k, point in points.items()}
        lo, hi = min(out.values()), max(out.values())
        ref = baseline['out_uv']
        envelope.append({'code': baseline['code'], 'us': baseline['us'], 'reference_uv': ref,
                         'min_uv': lo, 'max_uv': hi, 'span_uv': hi-lo, 'max_shift_uv': max(abs(hi-ref), abs(lo-ref)),
                         'min_cases': [k for k, v in out.items() if v == lo],
                         'max_cases': [k for k, v in out.items() if v == hi]})
    if not any(row['span_uv'] for row in envelope):
        raise ValueError('no observable output spread in mismatch panel')
    return {'draws': len(points), 'envelope': envelope,
            'violations': {k: v['blockers'] for k, v in points.items() if v['blockers']},
            'min_carry_uv': min(min(v['carry_7_to_8_uv']) for v in points.values()),
            'min_step_uv': min(v['min_step_uv'] for v in points.values()),
            'max_error_uv': max(v['max_error_uv'] for v in points.values()),
            'max_shift_uv': max(row['max_shift_uv'] for row in envelope),
            'max_span_uv': max(row['span_uv'] for row in envelope)}
