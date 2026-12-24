"""Epoch-one temperature sensor L1 contracts. No Work receipt or approval authority."""
from .budget import combine
from .canonical import fields
from .l1 import SENSOR, build_l1, measurement


def build_spec(head, engine, ci, hashes, lock_hash, spec, plan, floor, nodes, *, dev_plan=None):
    build = build_l1(head, engine, ci, hashes, lock_hash, spec, plan, floor, nodes, recipe=SENSOR,
                     views={'sensor': 'schematic', 'bias': 'ideal', 'modulator': 'behavioral', 'decimator_and_read': 'rtl'},
                     corners=['hbt_typ'], dev_plan=dev_plan)
    allocations = plan['allocations']
    fields(plan['error_3sigma_mc'], {'bjt', 'offset', 'curvature', 'coupling'}, 'sensor errors')
    fields(plan['analog_um2'], {'bjt', 'bias_dem', 'sc', 'ota_comparator', 'decap'}, 'analog areas')
    area = combine('Sum', plan['analog_um2'].values(), allocations['W_analog']['area_um2'])
    die = floor['die_um']
    total = plan['total']
    if (any(w*1000 > v for w, v in zip(die, spec['provisional_def_nm'], strict=True))
            or total['idd_ua'] > spec['limits']['idd_ua'][1] or area['remaining_floor'] != 0
            or any(a['power_nw_at_1320mv'] != 1320*a['idd_ua'] for a in [total, *allocations.values()])):
        raise ValueError('initial allocation exceeds sensor envelope')
    if type(plan['noise_rms_mc']) is not int:
        raise ValueError('invalid RMS noise')
    errors = [*plan['error_3sigma_mc'].values(), 3*plan['noise_rms_mc']]
    rss = combine('RSS', errors, spec['limits']['one_point_3sigma_mc'][1])
    if rss['over']:
        raise ValueError('independent error allocation exceeds 3 sigma target')
    return {**build, 'independent_rss_3sigma_mc_ceil': rss['used_ceil']}


def sensor_facts(build, record):
    facts = measurement(build, record, SENSOR)
    spec, rows = build['contracts'], record['dc']
    path = spec['l1']
    probes = {'pl', 'ph', 'nl', 'nh'}
    fields(record['meas_uv'], probes, 'DC measurements')
    fields(record['anomalies'], {'vbe_non_decreasing'}, 'anomalies')
    fields(record['behavioral'], {'pnpMPA', 'npn13G2'}, 'behavioral models')
    fields(record['rtl'], {'read_q16', 'mapped_proxy_area_nm2', 'liberty'}, 'RTL measurements')
    for row in rows:
        fields(row, {'temp_c', 'bench_na', 'vbe_uv', 'beta_eff_milli'}, 'DC row')
        for key in ('vbe_uv', 'beta_eff_milli'):
            fields(row[key], probes, 'DC projections')
            if any(type(v) is not int or v <= 0 for v in row[key].values()):
                raise ValueError('invalid DC measurement')
    if (any(type(row['temp_c']) is not int for row in rows)
            or any(type(v) is not int for v in record['meas_uv'].values())
            or record['bench_budget'] != {'peak_na': 9000, 'peak_nw': 9720}
            or [r['temp_c'] for r in rows] != list(range(-40, 126)) or any(r['bench_na'] != 9000 for r in rows)
            or any(abs(rows[0]['vbe_uv'][n]-record['meas_uv'][n]) > 1 for n in ('pl', 'ph', 'nl', 'nh'))):
        raise ValueError('incomplete DC projection')
    blockers = []
    behavior = record['behavioral']
    for model in ('pnpMPA', 'npn13G2'):
        fields(behavior[model], {'codes', 'vbg_uv', 'max_residual_uv_cs', 'max_ideal_error_codes',
                                 'max_stress_delta_codes', 'mean_code_step_uc', 'endpoint_inl_mc', 'vbg_bow_uv'},
               'behavioral projection')
        if len(behavior[model]['vbg_uv']) != len(rows):
            raise ValueError('missing bandgap samples')
        codes = behavior[model]['codes']
        if (len(codes) != len(rows) or any(type(c) is not int or not 0 < c < 65536 for c in codes)
                or any(a >= b for a, b in zip(codes, codes[1:]))):
            blockers.append('non_monotone_or_incomplete:'+model)
    primary = behavior[path['primary']]['codes']
    if len(primary) != 166 or record['rtl']['read_q16'] != [primary[i] for i in (0, 67, 165)]:
        blockers.append('i2c_readback')
    anomalies = record['anomalies']['vbe_non_decreasing']
    if type(anomalies) is not int or anomalies != sum(a['vbe_uv'][n] <= b['vbe_uv'][n]
                                                     for a, b in zip(rows, rows[1:]) for n in probes):
        raise ValueError('inconsistent DC anomaly count')
    if anomalies:
        blockers.append('dc_anomaly')
    cold = max(rows[0]['vbe_uv'].values())
    margin = min(path['cold_vbe_max_uv'], path['vdd_mv']*1000-path['headroom_min_uv'])-cold
    if margin < 0:
        blockers.append('cold_headroom')
    area = record['rtl']['mapped_proxy_area_nm2']
    if type(area) is not int or area <= 0:
        raise ValueError('invalid mapped cell area')
    util = max(spec['gate1']['utilization_percent'])
    estimate = (area + util*10000-1)//(util*10000)
    delta = spec['gate1']['placed_digital_max_um2'] - estimate
    risks = ['official_def_and_mixed_slot', 'device_validity_and_beta', 'self_bias_startup', 'SC_OTA_DEM_chop',
             'noise_mismatch_calibration', 'complete_bus_and_control', 'placement_PEX']
    if delta < 0:
        risks.insert(0, 'digital_area_forecast_exceeds_limit')
        facts['official_blockers'].append(risks[0])
    return {**facts,
            'dc_samples': [rows[i] for i in (0, 40, 67, 125, 165)], 'bench_only': record['bench_budget'],
            'behavioral': {k: {m: v for m, v in b.items() if m not in ('codes', 'vbg_uv')} for k, b in behavior.items()},
            'readback_temperatures_c': [-40, 27, 125], 'rtl': record['rtl'], 'cold_margin_uv': margin,
            'proxy_at_max_util_um2': estimate, 'gate1_area_margin_estimate_um2': delta,
            'stage1_gates': ['incomplete', 'not_run', 'not_run'], 'resolution_verified': False,
            'watchlist': [{'id': key, 'status': 'open'} for key in risks], 'blockers': blockers}
