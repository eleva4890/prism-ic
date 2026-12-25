"""M9-B local observations only. Never consumes a previous report or grants authority."""
import argparse
from hashlib import sha256
import os
import unittest
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from time import monotonic_ns

from adapters.undine.sky130 import environment
from examples import dac_pvt, dac_tile, dac_top
from prism_core import dac_work
from prism_core.canonical import canonical, digest
from prism_runtime import dac_lvs
from prism_runtime.dac_tile import benches, tile_inputs
from prism_runtime.documents import load_json, read_file
from prism_runtime.scaffold import outside_git


CONTROLS = (
    'test_dac_diagnostics.TopTests.test_top_mutated_gds_is_rejected',
    'test_dac_diagnostics.TileTests.test_final_gds_geometry_netgen_and_rejected_open_via_or_extra_analog_route',
    'test_dac_lvs.IndependentLVSTests.test_real_hierarchical_lvs_and_negative_property_control',
)


def negative_controls(template):
    if (os.environ.get('PRISM_TEST_DAC') != '1' or not os.environ.get('PRISM_TEST_DEF')
            or Path(os.environ['PRISM_TEST_DEF']).resolve(strict=True) != template):
        raise ValueError('enable DAC measurements with the same reference DEF')
    suite = unittest.TestLoader().loadTestsFromNames(CONTROLS)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if (not result.wasSuccessful() or result.skipped or result.expectedFailures
            or result.testsRun != len(CONTROLS)):
        raise ValueError('incomplete physical negative controls')
    return dict.fromkeys(CONTROLS, 'pass')


def compare(width):
    serial = dac_pvt.characterize(1, width=width)
    parallel = dac_pvt.characterize(4, width=width)
    meta = dac_pvt.plan(width)[2]
    if (any(any(r[key] != value for key, value in meta.items()) for r in (serial, parallel))
            or len(serial['cases']) != 27 or len(parallel['cases']) != 27
            or serial['comparison_sha256'] != parallel['comparison_sha256']
            or serial['worst'] != parallel['worst'] or serial['electrical_screen'] != parallel['electrical_screen']
            or any(r[k] is not False for r in (serial, parallel)
                   for k in ('can_tapeout', 'can_promote', 'work_released'))):
        raise ValueError('serial and Pi measurements disagree or exceed diagnostic scope')
    keys = ('design_sha256', 'contract_sha256', 'undine_lock_hash', 'comparison_sha256',
            'nominal', 'electrical_screen', 'failed_cases', 'worst', 'device_stress')
    return dict(conditions=len(serial['cases']), lanes=[1, 4], **{k: serial[k] for k in keys})


def pair(report):
    # Fix the stress metric before measuring RC. No claim that this is the worst post-layout condition.
    nominal = report['nominal']
    choices = [case for case in report['worst']['max_static_na']['cases'] if case != nominal]
    if not choices:
        raise ValueError('no distinct worst static current case')
    return [nominal, choices[0]]


def sample_tile(template, report, tile_report):
    width = 4
    layout = tile_inputs(width, read_file(template))
    build, probes, _ = dac_tile.plan()
    build['tile_benches'] = benches(build['contracts'])
    _, _, meta = dac_pvt.plan(width)
    design = meta['design']
    if (report['contract_sha256'] != meta['contract_sha256'] or digest(design) != report['design_sha256']
            or not build['contracts']['reference_only']
            or sha256(read_file(template)).hexdigest() != layout['def_sha256']):
        raise ValueError('changed reference or design')
    with TemporaryDirectory() as tmp:
        target = Path(tmp)/'tile'
        tile = dac_tile.generate(width, template, target)
        drawing = read_file(target/(layout['name']+'.gds'))
        gds = sha256(drawing).hexdigest()
        if (tile['gds_sha256'] != gds or tile['density'] != 'Incomplete' or tile['lvs'] != 'matched'
                or tile['drc_errors'] != 0 or tile['antenna_errors'] != 0 or tile['can_promote'] or tile['can_tapeout']
                or tile['plan_sha256'] != digest(layout) or tile != load_json(target/'tile.json')):
            raise ValueError('physical verification failed or reference scope lost')
        archive = read_file(target/'independent-lvs.zip')
        lvs = dac_lvs.verify(archive, tile['independent_lvs']['archive_sha256'], build, gds)
        if (lvs['driver_n_um'] != width or lvs['core_sha256'] != tile['core_sha256']
                or sha256(read_file(target/(layout['name']+'.lef'))).hexdigest() != tile['lef_sha256']
                or tile['work_released'] or not tile['reference_only'] or tile['def_sha256'] != layout['def_sha256']):
            raise ValueError('changed tile outputs')
        tile_report.update(design_sha256=digest(design), gds_sha256=gds, core_sha256=tile['core_sha256'],
                           lef_sha256=tile['lef_sha256'], lvs_sha256=sha256(archive).hexdigest(),
                           audit_sha256=digest(lvs), pdk=tile['pdk'], density=tile['density'],
                           drc_errors=tile['drc_errors'], antenna_errors=tile['antenna_errors'])
        with environment(probes[width]) as (root, pdk, env, lock):
            if digest(lock) != report['undine_lock_hash'] or lvs['lock_sha256'] != digest(lock):
                raise ValueError('changed Undine lock')
            folder = root/'pex'
            data, rc = dac_tile.extract_tile(folder, pdk, env, layout, drawing, width)
            scope = dict(source='full_tile_extraction', gds_sha256=gds, rc_sha256=sha256(data).hexdigest(),
                         design=design, areas=tile['areas'], plan_sha256=digest(layout),
                         undine_lock_hash=digest(lock), contract_sha256=digest(build['contracts']),
                         budget_sha256=digest(build['budget']))
            if rc['gds_sha256'] != gds or rc['sha256'] != scope['rc_sha256'] or rc['lvs'] != 'matched':
                raise ValueError('unbound extraction')
            tile_report['rc_sha256'] = scope['rc_sha256']
            points = []
            for i, case in enumerate(pair(report)):
                bench = dac_top.testbench(width, case, tile=layout)
                pin = sha256(bench.encode()).hexdigest()
                if {'case': case, 'tb_sha256': pin} not in build['tile_benches']:
                    raise ValueError('different bench')
                work = root/f'point-{i}'
                work.mkdir()
                (work/'rc.spice').write_bytes(data)
                tile_report['pending_case'] = case
                record = dac_top.simulate_rc(work, pdk, env, bench, data, case[1])
                if (folder/'probe.gds').read_bytes() != drawing or (folder/'rc.spice').read_bytes() != data:
                    raise ValueError('changed mask or extracted network')
                points.append(dict(source_sha256=digest(scope), case=case, tb_sha256=pin, measurement=record))
                tile_report['points'].append(dac_work.pvt_point(build, case, record))
                del tile_report['pending_case']
            try:
                dac_work.tile_integration(build, scope, points)
            except ValueError as exc:
                if str(exc) != 'incomplete DAC PVT observations':
                    raise
            else:
                raise ValueError('incomplete tile observations accepted')
    tile_report.update(observations_sha256=digest(points), partial_rejected=True)


def run(template, output):
    started = monotonic_ns()
    target, _ = outside_git(output)
    target.mkdir(mode=0o700, exist_ok=False)
    template = template.resolve(strict=True)
    tile_inputs(4, read_file(template))
    checks = negative_controls(template)
    reports = {str(w): compare(w) for w in (2, 4)}
    if any(reports['2'][key] != reports['4'][key] for key in ('contract_sha256', 'undine_lock_hash')):
        raise ValueError('different reference inputs')
    tile = dict(work='Unverified', points=[])
    result = dict(schema='prism.e2e-local-measurements/v1', layer='B', authority=False, reference_only=True,
                  can_promote=False, can_tapeout=False, independent_ci='Unverified',
                  controls=checks, stages={'M9-03': reports, 'M9-05': tile})
    try:
        sample_tile(template, reports['4'], tile)
    except TimeoutExpired as exc:
        # Preserve only completed projections. No simulator output, paths, or success file.
        result.update(status='timeout', timeout_s=exc.timeout, elapsed_ns=monotonic_ns()-started)
        with (target/'incomplete.json').open('xb') as stream:
            stream.write(canonical(result))
        raise
    result.update(status='measured', elapsed_ns=monotonic_ns()-started)
    with (target/'measurements.json').open('xb') as stream:
        stream.write(canonical(result))
    print('M9-B local', digest(result), 'external remeasurement still required')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('template', type=Path)
    parser.add_argument('output', type=Path)
    options = parser.parse_args()
    run(options.template, options.output)
