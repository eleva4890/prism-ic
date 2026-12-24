"""Stage 0 L1: a complete, ordered staircase is necessary but never a Work pass."""
from . import dac_release
from .l1 import DAC, build_l1, measurement

WATCH_RULES = {
    'driver_and_resistor_mismatch': ('mismatch', 'PEX'),
    'PVT': ('tile_pvt', 'PEX'),
    'switch_pad_load_and_glitches': ('switch_pad_glitches', 'power_and_load', 'device_stress', 'PEX'),
    'power_and_tieoffs': ('power_and_load', 'device_stress', 'test', 'DRC'),
    'placement_DRC_LVS_PEX': ('tile_area', 'DRC', 'LVS', 'independent_lvs', 'PEX', 'antenna', 'density'),
    'shuttle_requalification': ('qualified_shuttle', 'archive_replay', 'documentation', 'license', 'custom_gds', 'precheck'),
}
WATCHLIST = tuple(WATCH_RULES)


def build_spec(head, engine, ci, hashes, lock_hash, spec, plan, floor, nodes, *, dev_plan=None):
    cfg = spec['l1']
    build = build_l1(head, engine, ci, hashes, lock_hash, spec, plan, floor, nodes, recipe=DAC,
                     views={'drivers_and_ladder': 'schematic', 'shuttle_path': 'lumped_RC', 'stimuli': 'ideal_PWL'},
                     corners=[cfg['corner']], dev_plan=dev_plan)
    dac_release.frozen(spec)
    validate_envelope(spec, plan, floor)
    return build


def validate_envelope(spec, plan, floor):
    cfg = spec['l1']
    w, h = floor['die_um']
    alloc, total = plan['allocations']['W_dac'], plan['total']
    # The budget uses whole micrometres inside the DEF, including its fractional height.
    if ([v//1000 for v in spec['die_nm']] != [w, h]
            or alloc['area_um2'] + plan['reserve_um2'] != w*h
            or not 0 < alloc['static_na'] <= total['static_na'] <= spec['limits']['max_static_na']
            or any(row['static_nw']*1000 != cfg['vdd_mv']*row['static_na'] for row in (alloc, total))):
        raise ValueError('invalid DAC envelope')


def dac_facts(build, record):
    facts = measurement(build, record, DAC)
    metrics = electrical(build, record)
    release = dac_release.frozen(build['contracts'])
    if release is None:
        facts['official_blockers'].append('ttsky26e_already_taped_out')
    else:
        facts['release'] = release
    return {**facts, **metrics, 'watchlist': [{'id': key, 'status': 'open'} for key in WATCHLIST]}


def transfer_metrics(cfg, record):
    """Use the simulated rail as the reference. No authority or off-nominal grading."""
    rows, measured = record['samples'], record['meas_uv']
    expected = [(code, i*cfg['hold_us']+us) for i, code in enumerate([*range(16), 0, 15]) for us in cfg['sample_us']]
    if (len(rows) != 36 or len(measured) != 18 or any(type(m) is not int for m in measured)
            or any(set(r) != {'code', 'us', 'out_uv', 'idd_na'} or any(type(v) is not int for v in r.values())
                   for r in rows) or [(r['code'], r['us']) for r in rows] != expected
            # .meas is printed with six significant digits. Native checks exact formatting before rounding.
            or any(abs(r['out_uv']-m) > (5 if abs(m) >= 1000000 else 1) or (abs(m) >= 1000000 and m % 10)
                   for r, m in zip(rows[1::2], measured, strict=True))):
        raise ValueError('incomplete or inconsistent DAC projection')
    static = max(abs(r['idd_na']) for r in rows)
    path, supply = record['path_abs_peak_na'], record['supply_abs_peak_na']
    if type(path) is not int or path < 0 or type(supply) is not int or supply < static:
        raise ValueError('invalid DAC current extrema')
    steps = [b['out_uv']-a['out_uv'] for a, b in zip(rows[:30], rows[2:32], strict=True)]
    lsb, remainder = divmod(cfg['vdd_mv']*1000, 16)
    if remainder:
        raise ValueError('DAC reference LSB is not integral in microvolts')
    error = max(abs(r['out_uv']-r['code']*lsb) for r in rows)
    drift = max(abs(a['out_uv']-b['out_uv']) for a, b in zip(rows[::2], rows[1::2], strict=True))
    return {'ideal_lsb_uv': lsb, 'min_step_uv': min(steps), 'carry_7_to_8_uv': steps[14:16],
            'max_error_uv': error, 'max_drift_uv': drift, 'max_static_na': static, 'path_abs_peak_na': path,
            'supply_abs_peak_na': supply}


def nominal_margins(build, metrics):
    spec = build['contracts']
    limits = spec['limits']
    return {'min_step_uv': metrics['min_step_uv']-limits['min_step_uv'],
            'max_error_uv': limits['max_error_uv']-metrics['max_error_uv'],
            'max_drift_uv': limits['max_drift_uv']-metrics['max_drift_uv'],
            'max_path_na': limits['max_path_na']-metrics['path_abs_peak_na'],
            'max_static_na': build['budget']['allocations']['W_dac']['static_na']-metrics['max_static_na']}


def electrical(build, record):
    """Same nominal observation points and integer limits for HG1 and schematic Work."""
    spec = build['contracts']
    metrics = transfer_metrics(spec['l1'], record)
    margins = nominal_margins(build, metrics)
    return {'samples': record['samples'], **metrics, 'margins': margins,
            'blockers': [k for k, v in margins.items() if v < 0]}
