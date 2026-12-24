"""Reference-only PVT scheduling and GDS extraction. No authority, chip checkout or votes."""
from contextlib import redirect_stderr
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.undine import dac, dac_bias, dac_rc, dac_stress as stress
from examples import dac_stress as study
from examples import dac_candidates as candidates, dac_layout as layout, dac_pvt as pvt, dac_top as top
from examples import dac_bundle as bundle, dac_tile as tile
from adapters.undine.sky130 import environment
from adapters.undine.sky130 import devices, extract_cell, inspect_cell
from prism_core.canonical import canonical, digest
from prism_core.dac_work import area_audit, compare_drivers, pvt_point, pvt_summary, tile_integration
from prism_runtime.dac_tile import benches
from prism_runtime.documents import load_json


def sample(probe):
    # All lanes deliberately share a project-local ID. The input and trace identities differ.
    key = digest(probe)
    rows = [{'code': c, 'us': i*50+t, 'out_uv': c*100000, 'idd_na': 200}
            for i, c in enumerate(dac.CODES) for t in (40, 48)]
    values = {}
    if probe['schema'] == dac_bias.SCHEMA:
        rail = probe['case'][1]*1000000

        def pair(low, high):
            return dict(min_nv=low, min_at_ps=0, max_nv=high, max_at_ps=50000000)

        devices = {}
        for name, _ in dac_bias.devices():
            low = -rail if name[2] == 'p' else 0
            devices[name] = dict(vds=pair(low, low+rail), vgs=pair(low, low+rail),
                                 vbs=pair(0, 0), vgd=pair(-rail, rail))
        values['bias'] = dict(probe_sha256=key, points=2124, devices=devices)
    return {**values, 'probe_sha256': key, 'run_id': 'local', 'netlist_sha256': digest(['deck', key]),
            'raw_sha256': digest(['trace', key]), 'body_sha256': digest(['body', key]),
            'metrics': {'samples': rows, 'meas_uv': [c*100000 for c in dac.CODES],
                        'path_abs_peak_na': 80, 'supply_abs_peak_na': 201}}


def tile_fixture(build, probes, meta, samples):
    scope = {'design': meta['design'], 'plan_sha256': digest('plan'), 'areas': {
        'core_nm2': 2000000, 'work_nm2': 3000000, 'overhead_nm2': 1000000, 'union_nm2': 4000000,
        'metal_nm2': {f'met{i}': 1000000 for i in range(1, 5)}},
        'source': 'full_tile_extraction', 'gds_sha256': digest('tile'), 'rc_sha256': digest('rc'),
        'contract_sha256': digest(build['contracts']), 'budget_sha256': digest(build['budget']),
        'undine_lock_hash': meta['undine_lock_hash']}
    points = []
    for probe, sample_row, bench in zip(probes, samples, build['tile_benches'], strict=True):
        case = probe['case']
        measurement = deepcopy(sample_row['metrics'])
        for observation in measurement['samples']:
            observation['out_uv'] = observation['code']*112500
        measurement['meas_uv'] = [v['out_uv'] for v in measurement['samples'][1::2]]
        measurement['samples'][0]['idd_na'] = {1710: 500000, 1800: 400000, 1890: 476190}[case[1]]
        measurement['supply_abs_peak_na'] = 650000
        points.append({'source_sha256': digest(scope), 'case': case, 'tb_sha256': bench['tb_sha256'],
                       'measurement': measurement})
    return scope, points


class TransientTests(unittest.TestCase):
    def test_single_factor_views_and_fixed_solver_inputs(self):
        self.assertEqual(len(stress.CASES), 13)
        for width in (2, 4):
            original = dac.work_inputs(width)
            self.assertEqual(stress.inputs('default-500ns', width), original)
            for case in dac.NUMERICS:
                self.assertEqual(stress.inputs(case, width), dac.numeric_inputs(case, width))
            for case, text, count in (
                    ('load-10pf', b'10p', 1), ('load-10meg', b'10meg', 1), ('overload-100pf', b'100p', 1),
                    ('late-msb', b'400.02u', 1), ('late-low-bits', b'400.02u', 3), ('rail-dip', b' 1.71 ', 6),
                    ('long-msb-unit', b'L=40.4 ', 1), ('long-msb-nfet', b'L=0.155 ', 1)):
                views, deck = stress.inputs(case, width)
                for data in (views[f'libs/analog/{dac.TB}/{dac.TB}.sch'], deck):
                    self.assertEqual(data.count(text), count, case)
                    self.assertIn(b'.tran 0.5u 900u 0 50n', data)
            self.assertEqual(dac.work_inputs(width), original)
        with self.assertRaises(ValueError):
            stress.inputs('other', 4)
        with self.assertRaises(ValueError):
            study.characterize(2, True)

    def test_clip_at_each_crossing_without_sampling_bias(self):
        self.assertEqual(stress.positive_area(-2, 6, 8), 18)
        self.assertEqual(stress.positive_area(6, -2, 8), 18)
        self.assertEqual(stress.positive_area(-2, 0, 8), 0)
        # Starts at 2, ends at 4. Below from 0 to 6 ns, above from 8 to 14 ns.
        expected = {'from_uv': 2, 'to_uv': 4, 'above_uv': 2, 'below_uv': 2, 'outside_uv_ns': 12}
        self.assertEqual(stress.excursion([0, 4, 10, 14], [2, 0, 6, 4]), expected)
        self.assertEqual(stress.excursion([0, 4, 6, 7, 8, 10, 14], [2, 0, 2, 3, 4, 6, 4]), expected)
        self.assertEqual([stress.expected_rail('rail-dip', 400000+t) for t in (-1, 5, 10, 2000, 2010)],
                         [1800000, 1755000, 1710000, 1710000, 1800000])
        with self.assertRaisesRegex(ValueError, 'unexpected rail'):
            dac.project_run(None, None, None, None, {'data': {'v(vdd)': [1.8, 1.71]}}, None)

    def test_waveform_edge_and_rail_guards(self):
        from array import array
        ns = sorted(set(range(0, 900001, 500)) | {i*50000+10 for i in stress.EVENTS})
        data = {'time': array('d', (t/1e9 for t in ns)), 'v(vdd)': array('d', [1.8]*len(ns)),
                'v(out)': array('d', [0.0]*len(ns))}
        for bit in range(4):
            data[f'v(d{bit})'] = array('d', (1.8 if dac.CODES[max(0, (t-1)//50000)] & (1 << bit) else 0
                                               for t in ns))
        raw = {'data': data}
        self.assertEqual(len(stress.observe(raw, 'default-500ns')['edges']), 3)
        with self.assertRaisesRegex(ValueError, 'step or supply'):
            stress.observe(raw, 'default-50ns')
        data['v(d3)'][ns.index(400010)] = 0
        with self.assertRaisesRegex(ValueError, 'relative input edge'):
            stress.observe(raw, 'default-500ns')
        data['v(vdd)'][1] = 1.799
        with self.assertRaisesRegex(ValueError, 'step or supply'):
            stress.observe(raw, 'default-500ns')

    def test_batch_binding_order_and_physical_quantities(self):
        _, _, probes = study.plan(4)
        jobs = []
        for case, (probe, _) in probes.items():
            row = sample(probe)
            row['metrics'].update(max_step_ps=50000, edges=[
                {'codes': [a, b], 'from_uv': a*100000, 'to_uv': b*100000, 'above_uv': 0,
                 'below_uv': 0, 'outside_uv_ns': 0} for a, b in [(7, 8), (15, 0), (0, 15)]])
            jobs.append((case, row))
        result = study.assemble(4, jobs)
        self.assertEqual(result, study.assemble(4, jobs[::-1]))
        self.assertFalse(result['can_promote'] or result['can_tapeout'] or result['work_released'])
        for bad in (jobs[:-1], jobs[:-1]+jobs[:1], [(jobs[0][0], jobs[1][1]), *jobs[1:]]):
            with self.assertRaises(ValueError):
                study.assemble(4, bad)
        with self.assertRaises(ValueError):
            study.assemble(2, jobs)
        for field, value in (('to_uv', 0), ('codes', [8, 7]), ('above_uv', -1), ('outside_uv_ns', 40001)):
            bad = deepcopy(jobs)
            bad[0][1]['metrics']['edges'][0][field] = value
            with self.assertRaises(ValueError):
                study.assemble(4, bad)
        jobs[1][1]['raw_sha256'] = jobs[0][1]['raw_sha256']
        with self.assertRaisesRegex(ValueError, 'repeated'):
            study.assemble(4, jobs)

    def test_fixed_seed_views_and_log_for_both_widths(self):
        self.assertEqual(len(stress.PANEL), 18)
        self.assertEqual(stress.SEEDS, tuple(range(17011, 17342, 22)))
        for width in (2, 4):
            baseline = dac.numeric_inputs('default-50ns', width)
            key = f'libs/analog/{dac.TB}/{dac.TB}.sch'
            for case, seed in stress.MISMATCH.items():
                views, deck = stress.inputs(case, width)
                option = f'.option seed={seed} seedinfo\n'.encode()
                for data, original in ((views[key], baseline[0][key]), (deck, baseline[1])):
                    self.assertEqual(data.count(option), 1)
                    self.assertIn(option+b'.lib ', data)
                    self.assertEqual(data.count(b' tt_mm\n'), int(case != 'seed-control'))
                    self.assertEqual(data.replace(option, b'').replace(b' tt_mm\n', b' tt\n'), original)
            self.assertEqual(stress.inputs('default-50ns', width), baseline)
        for case in ('tt_mm-0', 'tt_mm-17012', 'tt_mm-17011\n.control', 'ss_mm-17011'):
            with self.assertRaises(ValueError):
                stress.inputs(case, 4)
        msg = b'Seed value for random number generator is set to 17011\n'
        stress.check_seed(msg, 'tt_mm-17011')
        stress.check_seed(b'', 'default-50ns')
        for log, case in ((msg, 'default-50ns'), (msg, 'tt_mm-17033'), (msg*2, 'tt_mm-17011'),
                          (b'', 'seed-control'), (b'', 'tt_mm-17011'), (msg[:-1]+b'0\n', 'tt_mm-17011')):
            with self.assertRaisesRegex(ValueError, 'seed'):
                stress.check_seed(log, case)

    def mismatch_panel(self):
        jobs = []
        for i, (name, (probe, _)) in enumerate(study.plan(4, mismatch=True)[2].items()):
            row = sample(probe)
            error = max(0, i-1)
            data = row['metrics']
            for point in data['samples']:
                point['out_uv'] = point['code']*112500+error
            data['meas_uv'] = [round(float(format(r['out_uv']/1e6, '.5e'))*1e6)
                               for r in data['samples'][1::2]]
            data.update(max_step_ps=50000, edges=[
                {'codes': [a, b], 'from_uv': a*112500+error, 'to_uv': b*112500+error, 'above_uv': 0,
                 'below_uv': 0, 'outside_uv_ns': 0} for a, b in [(7, 8), (15, 0), (0, 15)]])
            jobs.append((name, row))
        return jobs

    def test_mismatch_extrema_keep_repeated_codes_and_exact_violations(self):
        jobs = self.mismatch_panel()
        jobs[1][1]['raw_sha256'] = jobs[0][1]['raw_sha256']
        data = jobs[-1][1]['metrics']
        data['path_abs_peak_na'] = 4000000
        exact = study.assemble(4, jobs, mismatch=True)
        stats = exact['mismatch']
        self.assertEqual(stats['violations'], {})
        self.assertEqual(stats['min_carry_uv'], 112500)
        self.assertEqual((stats['draws'], stats['max_span_uv'], stats['max_shift_uv']), (16, 15, 16))
        self.assertEqual(len(stats['envelope']), 36)
        self.assertEqual([r['us'] for r in stats['envelope'] if r['code'] == 0], [40, 48, 840, 848])
        self.assertEqual(stats['envelope'][0]['min_cases'], ['tt_mm-17011'])
        self.assertEqual(stats['envelope'][0]['max_cases'], [jobs[-1][0]])
        self.assertEqual(study.assemble(4, jobs[::-1], mismatch=True), exact)
        self.assertFalse(exact['work_released'] or exact['can_tapeout'] or exact['can_promote'])
        jobs[-1][1].update(netlist_sha256='e'*64, run_id='again', raw_sha256='f'*64)
        pin = exact['comparison_sha256']
        self.assertEqual(study.assemble(4, jobs, mismatch=True)['comparison_sha256'], pin)
        data['path_abs_peak_na'] += 1
        failed = study.assemble(4, jobs, mismatch=True)
        self.assertEqual(failed['mismatch']['violations'], {jobs[-1][0]: ['max_path_na']})
        self.assertNotEqual(failed['comparison_sha256'], pin)
        data['samples'][2]['out_uv'] = 24000
        failed = study.assemble(4, jobs, mismatch=True)
        self.assertIn('min_step_uv', failed['mismatch']['violations'][jobs[-1][0]])

    def test_mismatch_rejects_seed_reuse_and_missing_or_mixed_controls(self):
        jobs = self.mismatch_panel()
        with self.assertRaises(ValueError):
            study.assemble(2, jobs, mismatch=True)
        with self.assertRaises(ValueError):
            study.assemble(4, jobs)
        for bad in (jobs[:-1], jobs[1:], jobs[:-1]+jobs[:1], [(jobs[2][0], jobs[3][1]), *jobs[:2], *jobs[3:]]):
            with self.assertRaises(ValueError):
                study.assemble(4, bad, mismatch=True)
        for i, j, key in ((1, 2, 'raw_sha256'), (1, 0, 'body_sha256'), (4, 3, 'metrics'), (1, 3, 'metrics')):
            bad = deepcopy(jobs)
            bad[i][1][key] = bad[j][1][key]
            with self.assertRaises(ValueError):
                study.assemble(4, bad, mismatch=True)
        for i, (_, row) in enumerate(jobs[2:]):
            row['metrics'] = dict(jobs[0][1]['metrics'], path_abs_peak_na=i+1)
        with self.assertRaisesRegex(ValueError, 'spread'):
            study.assemble(4, jobs, mismatch=True)

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires pinned native Undine and SKY130A')
    def test_real_seeded_trace_repeats_and_control_agrees(self):
        probes = study.plan(4, mismatch=True)[2]
        a, b, c, d, repeat = (pvt.measure(probes[key][0]) for key in (*stress.PANEL[:4], stress.PANEL[2]))
        self.assertEqual(a['metrics'], b['metrics'])
        self.assertEqual(c['metrics'], repeat['metrics'])
        self.assertEqual(c['body_sha256'], repeat['body_sha256'])
        self.assertNotEqual(a['metrics']['samples'], c['metrics']['samples'])
        self.assertNotEqual(c['metrics']['samples'], d['metrics']['samples'])


class PvtTests(unittest.TestCase):
    def setUp(self):
        self.cfg, self.probes, self.meta = pvt.plan()
        self.samples = list(map(sample, self.probes))
        self.cache = Path(self.enterContext(TemporaryDirectory()))/'run'
        self.enterContext(redirect_stderr(StringIO()))

    def assemble(self, samples):
        return pvt.assemble(self.cfg, self.probes, self.meta, samples)

    def test_completion_order_extrema_and_stable_comparison(self):
        serial = self.assemble(self.samples)
        self.assertEqual(serial, self.assemble(self.samples[::-1]))
        self.assertEqual(serial['status'], 'diagnostic_only')
        self.assertEqual(len(serial['worst']['min_step_uv']['cases']), 27)
        self.assertEqual(len(serial['worst']['max_error_uv']['cases']), 9)
        self.assertFalse(any(serial[k] for k in ('work_released', 'can_promote', 'can_tapeout')))
        changed = deepcopy(self.samples)
        changed[0].update(run_id='new', raw_sha256='e'*64, netlist_sha256='f'*64)
        self.assertEqual(serial['comparison_sha256'], self.assemble(changed)['comparison_sha256'])
        for key in ('body_sha256', 'metrics'):
            altered = deepcopy(changed)
            if key == 'metrics':
                altered[0]['metrics']['path_abs_peak_na'] += 1
            else:
                altered[0][key] = 'd'*64
            self.assertNotEqual(serial['comparison_sha256'], self.assemble(altered)['comparison_sha256'])

    def test_missing_duplicate_foreign_and_extra_samples_fail_closed(self):
        for rows in (self.samples[:-1], self.samples + self.samples[:1], [self.samples[1], *self.samples[1:]]):
            with self.assertRaises(ValueError):
                self.assemble(rows)
        for key in ('probe_sha256', 'raw_sha256', 'body_sha256'):
            for value in (self.samples[1][key], '0'*64):
                with self.assertRaises(ValueError):
                    self.assemble([{**self.samples[0], key: value}, *self.samples[1:]])
        for n in (True, -1, 0, 9):
            with self.assertRaises(ValueError):
                pvt.characterize(n)

    def test_interrupted_pi_restarts_only_missing_cases(self):
        def interrupted(indices, lanes, *, width):
            self.assertEqual(width, 4)
            yield 3, self.samples[3]
            yield 0, self.samples[0]
            raise KeyboardInterrupt

        with patch.object(pvt, 'parallel', interrupted), self.assertRaises(KeyboardInterrupt):
            pvt.characterize(4, self.cache)
        state = load_json(self.cache/'state.json')
        self.assertEqual(len(state['samples']), 2)
        with patch.object(pvt, 'measure', side_effect=sample) as measure:
            actual = pvt.characterize(1, self.cache, True)
            self.assertEqual(measure.call_count, 25)
            self.assertEqual(actual, self.assemble(self.samples))
            self.assertEqual(pvt.characterize(4, self.cache, True), actual)
            self.assertEqual(measure.call_count, 25)
        with self.assertRaises(FileExistsError):
            pvt.characterize(1, self.cache)

    def test_cache_binding_corruption_lock_and_symlink(self):
        pin = pvt.fingerprint(self.probes, self.meta)
        with pvt.checkpoint(self.cache, False, pin) as (_, save):
            save(self.samples)
            with self.assertRaises(BlockingIOError):
                pvt.characterize(1, self.cache, True)
        with patch.object(pvt, 'fingerprint', return_value='d'*64), self.assertRaises(ValueError):
            pvt.characterize(1, self.cache, True)
        path = self.cache/'state.json'
        snapshot = load_json(path)
        snapshot['samples'][0]['run_id'] = 'changed'
        path.write_bytes(canonical(snapshot))
        with self.assertRaises(ValueError):
            pvt.characterize(1, self.cache, True)
        alias = self.cache.parent/'alias'
        alias.symlink_to(self.cache, target_is_directory=True)
        with self.assertRaises(ValueError):
            pvt.characterize(1, alias, True)

    def test_width_is_bound_to_each_job_and_checkpoint(self):
        build, probes, meta = pvt.plan(2)
        self.assertNotEqual(self.meta['design_sha256'], meta['design_sha256'])
        self.assertEqual(dac.pvt_inputs(['tt', 1800, 27], 2), dac.work_inputs(2))
        for a, b in zip(probes, self.probes, strict=True):
            self.assertNotEqual(digest(a), digest(b))
            self.assertNotEqual(dac.pvt_inputs(a['case'], 2)[1], dac.pvt_inputs(b['case'], 4)[1])
            self.assertEqual(top.testbench(2, a['case']), top.testbench(4, b['case']))
        with self.assertRaises(ValueError):
            pvt.assemble(build, probes, meta, self.samples)
        with patch.object(pvt, 'measure', side_effect=sample):
            run = pvt.characterize(1, self.cache, width=2)
            self.assertEqual(run['design'], meta['design'])
            with self.assertRaisesRegex(ValueError, 'changed PVT inputs'):
                pvt.characterize(1, self.cache, True, width=4)
        for bad in (True, 0, 3, 2.0):
            with self.assertRaises(ValueError):
                pvt.plan(bad)

    def test_only_nominal_grades_accuracy_and_all_rails_check_current_and_reversal(self):
        record = self.samples[0]['metrics']
        case = ['ff', 1890, 70]
        self.assertIn('max_error_uv', pvt_point(self.cfg, ['tt', 1800, 27], record)['failures'])
        self.assertEqual(pvt_point(self.cfg, case, record)['failures'], [])
        record['supply_abs_peak_na'] = 500001
        record['path_abs_peak_na'] = 4000000
        record['samples'][0]['idd_na'] = -476190
        point = pvt_point(self.cfg, case, record)
        self.assertEqual((point['static_nw'], point['failures']), (900000, []))
        record['samples'][0]['idd_na'] -= 1
        self.assertEqual(pvt_point(self.cfg, case, record)['failures'], ['allocation.static_nw', 'total.static_nw'])
        record['samples'][0]['idd_na'] = 500001
        record['samples'][0]['out_uv'] = 100001
        record['path_abs_peak_na'] += 1
        self.assertEqual(pvt_point(self.cfg, ['ss', 1710, 0], record)['failures'],
                         ['reversal', 'max_path_na', 'allocation.static_na', 'total.static_na'])
        for bad in (['tt', 1800, False], ['ff', 1800.0, 27], ['tt', 1890, 90]):
            with self.assertRaises(ValueError):
                pvt_point(self.cfg, bad, record)

    def test_common_matrix_never_uses_completion_order_or_duplicate_points(self):
        rows = [(probe['case'], s['metrics']) for probe, s in zip(self.probes, self.samples, strict=True)]
        expected = pvt_summary(self.cfg, rows)
        self.assertEqual(expected, pvt_summary(self.cfg, rows[::-1]))
        self.assertEqual(expected['failed_cases'], [['tt', 1800, 27]])
        self.assertEqual(expected['electrical_screen'], 'Fail')
        self.assertEqual(expected['device_stress'], 'Unverified')
        for bad in (rows[:-1], rows+[rows[0]], [rows[1], *rows[1:]]):
            with self.assertRaises(ValueError):
                pvt_summary(self.cfg, bad)

    def test_rc_matrix_pins_one_source_and_reuses_nominal_only(self):
        root = self.cache
        (root/'rc-1').mkdir(parents=True)
        (root/'probe.gds').write_bytes(b'gds')
        source = root/'rc-1'/'rc.spice'
        source.write_bytes(b'rc')
        record = self.samples[0]['metrics']
        args = (root, None, {}, 4, self.cfg, b'gds', b'rc', record)
        with patch.object(top, 'transient', return_value=record) as run:
            result = top.characterize_rc(*args)
            self.assertEqual(run.call_count, 26)
            self.assertEqual(len({b['tb_sha256'] for b in result['bindings']}), 27)
            self.assertEqual([c.args[-1] for c in run.call_args_list],
                             [p['case'][1] for p in self.probes if p['case'] != result['nominal']])
        source.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'changed GDS or RC'):
            top.characterize_rc(*args)

    def test_tile_closed_matrix_binds_inputs_and_does_not_mix_power_extrema(self):
        build = {**self.cfg, 'tile_benches': benches(self.cfg['contracts'])}
        scope, points = tile_fixture(build, self.probes, self.meta, self.samples)
        result = tile_integration(build, scope, points)
        self.assertEqual(result, tile_integration(build, scope, points[::-1]))
        self.assertEqual(result['status'], 'Measured')
        self.assertEqual(result['budget']['total']['static_na']['used_ceil'], 500000)
        self.assertEqual(result['budget']['total']['static_nw']['used_ceil'], 900000)
        self.assertEqual(result['budget']['area_um2']['total']['used_ceil'], 4)
        self.assertEqual(result['budget']['status'], 'Pass')
        self.assertFalse(result['can_promote'] or result['can_tapeout'] or result['budget']['can_apply_eco'])
        self.assertEqual(result['pvt']['worst']['supply_abs_peak_na']['value'], 650000)
        for key in ('plan_sha256', 'rc_sha256', 'gds_sha256', 'undine_lock_hash', 'budget_sha256'):
            with self.assertRaises(ValueError):
                tile_integration(build, {**scope, key: digest('other')}, points)
        for bad in (points[:-1], points[1:]+points[1:2],
                    [{**points[0], 'tb_sha256': points[1]['tb_sha256']}, *points[1:]],
                    [{**points[0], 'source_sha256': digest('core')}, *points[1:]]):
            with self.assertRaises(ValueError):
                tile_integration(build, scope, bad)
        with self.assertRaises(ValueError):
            tile_integration(build, {**scope, 'source': 'single_core_extraction'}, points)
        points[-1]['measurement']['samples'][0]['idd_na'] += 1
        failed = tile_integration(build, scope, points)
        self.assertEqual(failed['status'], 'Fail')
        self.assertEqual(failed['budget']['excess'], ['allocation.static_nw', 'total.static_nw'])
        self.assertEqual(failed['budget']['total']['static_nw']['used_ceil'], 900001)
        points[-1]['measurement']['samples'][0]['idd_na'] -= 1
        points[-1]['measurement']['samples'][0]['out_uv'] = 112501
        failed = tile_integration(build, scope, points)
        self.assertEqual(failed['budget']['status'], 'Pass')
        self.assertEqual(failed['status'], 'Fail')

    def test_tile_bench_digest_is_geometry_independent_and_checks_all_pin_directions(self):
        cfg = self.cfg['contracts']
        pins = {k: [v] for k, v in dac_rc.DIRECTIONS.items()}
        tile_map = {'name': cfg['interface']['top'], 'pins': pins}
        self.assertEqual(len(pins), 53)
        for case in benches(cfg):
            for width in (2, 4):
                data = top.testbench(width, case['case'], tile=tile_map)
                self.assertEqual(sha256(data.encode()).hexdigest(), case['tb_sha256'])
                xd_tokens = data.splitlines()[2].split()
                for idx in range(6, 13):
                    self.assertEqual(xd_tokens[idx + 1], '0')
                for idx in range(29, 53):
                    self.assertEqual(xd_tokens[idx + 1], f'stub{idx}')
        for key in pins:
            mutated = dict(pins, **{key: ['OUTPUT' if pins[key] != ['OUTPUT'] else 'INPUT']})
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'terminal map'):
                top.testbench(4, tile=dict(tile_map, pins=mutated))

    def test_tile_sweep_never_reuses_a_core_measurement(self):
        root = self.cache
        root.mkdir()
        (root/'probe.gds').write_bytes(b'gds')
        (root/'rc.spice').write_bytes(b'rc')
        pins = {k: [v] for k, v in dac_rc.DIRECTIONS.items()}
        spec = self.cfg['contracts']
        layout = {'name': spec['interface']['top'], 'pins': pins, 'def_sha256': spec['def_sha256']}
        areas = {'core_nm2': 2000000, 'work_nm2': 3000000, 'overhead_nm2': 1000000, 'union_nm2': 4000000,
                 'metal_nm2': {f'met{i}': 1000000 for i in range(1, 5)}}
        measured = {'areas': areas, 'pins': 53, 'grounded_outputs': 24, 'lvs': 'matched', 'active_nets': 23,
                    'boundary_nm': spec['die_nm'], 'gds_sha256': sha256(b'gds').hexdigest(),
                    'metal_connectivity': 'matched'}
        summary = {'sha256': sha256(b'rc').hexdigest(), 'gds_sha256': measured['gds_sha256'],
                   'lvs': 'matched', 'active_nets': 23}
        args = (root, None, {}, 4, self.cfg, self.meta['undine_lock_hash'], layout, measured, b'gds', b'rc')
        with patch.object(top, 'transient', return_value=self.samples[0]['metrics']) as run:
            with self.assertRaises(ValueError):
                tile.integrate(*args, {**summary, 'sha256': digest('other')})
            with self.assertRaises(ValueError):
                list(top.sweep_rc(root, None, {}, 4, self.cfg, b'gds', b'rc', {}, tile=layout))
            run.assert_not_called()
            result = tile.integrate(*args, summary)
            self.assertEqual(run.call_count, 27)
            self.assertEqual(len(result['bindings']), 27)
            self.assertEqual(result['scope']['gds_sha256'], measured['gds_sha256'])
            for call, probe in zip(run.call_args_list, self.probes, strict=True):
                self.assertEqual(call.args[3], top.testbench(4, probe['case'], tile=layout))
                self.assertEqual(len(call.args[3].splitlines()[2].split()), 63)
        changed = root/'other'
        changed.mkdir()
        (changed/'probe.gds').write_bytes(b'gds')
        (changed/'rc.spice').write_bytes(b'rc')
        with patch.object(top, 'transient', side_effect=lambda *args: (changed/'probe.gds').write_bytes(b'x')):
            with self.assertRaisesRegex(ValueError, 'changed GDS or RC'):
                tile.integrate(changed, *args[1:], summary)

    def test_bad_lane_identity_and_missing_pi_outputs_do_not_publish(self):
        for indices in ([1], [0, 0], [True], [-1], [27]):
            jobs = ((i, self.samples[0]) for i in indices)
            with patch.object(pvt, 'parallel', return_value=jobs), self.assertRaises(ValueError):
                pvt.characterize(2)


class LayoutTests(unittest.TestCase):
    def test_dac_reference_and_geometry_are_bounded(self):
        for bad in (True, 2.0, 0, 3, 5, '2'):
            with self.assertRaises(ValueError):
                layout.driver(bad)
        for w in (2, 4):
            ref = layout.reference(w)
            self.assertIn(f'XMnb0 Y internal VSS VSS sky130_fd_pr__nfet_01v8 L=0.15 W={w}', ref)
            self.assertIn(f'XMpb0 Y internal VDD VDD sky130_fd_pr__pfet_01v8 L=0.15 W={2*w}', ref)
            self.assertEqual(layout.driver(w).count('port make'), 4)
        self.assertIn('sky130_fd_pr__res_high_po_1p41 L=40', layout.reference(None))
        self.assertEqual(layout.resistor().count('port make'), 3)

    def test_independent_dimension_pin_and_capacitance_checks(self):
        ref = layout.reference(None)
        circuit = ref.replace('XRa0', 'X0')
        pex = circuit.replace('.ends', 'C0 R1 B 0.8f\n.ends')
        self.assertEqual(inspect_cell(layout.UNIT, ref, circuit, pex)['nets'], 3)
        for changed in (ref.replace('L=40', 'L=39.99'), ref.replace('B R1 R2', 'B R2 R1')):
            with self.assertRaises(ValueError):
                inspect_cell(layout.UNIT, changed, circuit, pex)
        for wrong in (circuit, pex.replace('L=40', 'L=4')):
            with self.assertRaises(ValueError):
                inspect_cell(layout.UNIT, ref, circuit, wrong)

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires SKY130A and physical tools')
    def test_real_driver_gds_mutations_are_rejected_by_lvs(self):
        good = layout.driver(2)
        variants = {'width': layout.driver(4).replace('driver_4', 'driver_2'),
                    'open': good.replace('box 1170 50 1270 350\npaint ndc', 'box 1170 50 1270 350\npaint li'),
                    'swap': good.replace('label Y ', 'label TEMP ').replace('label A ', 'label Y ')
                                .replace('label TEMP ', 'label A ')}
        with environment() as (root, pdk, env, _):
            for key, geometry in variants.items():
                with self.subTest(key=key):
                    self.assertNotEqual(good, geometry)
                    folder = root/key
                    folder.mkdir()
                    with self.assertRaisesRegex(ValueError, 'unexpected Netgen result'):
                        extract_cell(folder, pdk, env, 'driver_2', geometry, layout.reference(2))

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires SKY130A and physical tools')
    def test_real_dac_cells_have_no_promotion_or_submission_authority(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp)/'cells'
            result = layout.generate(out)
            self.assertEqual(load_json(out/'cells.json'), result)
            self.assertEqual({p.name for p in out.iterdir()}, {'driver_2.gds', 'driver_4.gds', 'unit_r.gds', 'cells.json'})
            self.assertEqual([c['driver_n_um'] for c in result['transients']], [2, 4])
            self.assertFalse(any(result[k] for k in ('work_released', 'can_promote', 'can_tapeout')))
            self.assertTrue(all(c['lvs'] == 'matched' and c['drc_errors'] == 0 for c in result['cells'].values()))


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.build, self.probes, _ = candidates.plan()
        self.failed = sample(self.probes[4])
        self.good = sample(self.probes[2])
        m = self.good['metrics']
        for row in m['samples']:
            row['out_uv'] = row['code']*112500
        m['meas_uv'] = [c*112500 for c in dac.CODES]

    def test_pass_veto_and_budget_never_launch_search(self):
        for width, options, reason in [(2, {}, 'baseline_passed'), (4, {'veto': True}, 'vetoed'),
                                       (4, {'remaining': 1}, 'budget_exhausted')]:
            with (patch.object(pvt, 'measure', return_value=self.good if width == 2 else self.failed),
                  patch.object(pvt, 'parallel') as parallel):
                result = candidates.run(width, **options)
                self.assertEqual(result['reason'], reason)
                self.assertIsNone(result['suggested_um'])
                parallel.assert_not_called()
                self.assertEqual(result['redesign_inferences'], 0)
        for exc in (RuntimeError('tool failure'), ValueError('invalid projection')):
            with (patch.object(pvt, 'measure', side_effect=exc), patch.object(pvt, 'parallel') as parallel,
                  self.assertRaises(type(exc))):
                candidates.run()
            parallel.assert_not_called()

    def test_only_measured_failure_runs_two_lanes_and_repeat_must_agree(self):
        def launch(first):
            yield 4, first
            yield 2, self.good

        with (patch.object(pvt, 'measure', return_value=self.failed),
              patch.object(pvt, 'parallel', return_value=launch(self.failed)) as parallel):
            result = candidates.run()
            parallel.assert_called_once_with((2, 4), 2, suite='drivers')
            self.assertEqual(result['baseline']['result'], 'Fail')
            self.assertEqual(result['suggested_um'], 2)
            self.assertFalse(any(result[k] for k in ('work_released', 'can_promote', 'can_tapeout')))
        altered = deepcopy(self.failed)
        altered['metrics']['path_abs_peak_na'] += 1
        with (patch.object(pvt, 'measure', return_value=self.failed),
              patch.object(pvt, 'parallel', return_value=launch(altered)), self.assertRaisesRegex(ValueError, 'repeat|reproducible')):
            candidates.run()

    def test_order_ties_dominance_and_fail_closed(self):
        pair = [(4, self.failed), (2, self.good)]
        result = candidates.compare(self.build, self.probes, pair)
        self.assertEqual(result, candidates.compare(self.build, self.probes, pair[::-1]))
        self.assertEqual(result['pareto_um'], [2])
        for bad in (pair[:1], pair+pair, [(2, self.failed)], [(2.0, self.good)], [(True, self.good)]):
            with self.assertRaises(ValueError):
                candidates.compare(self.build, self.probes, bad)
        for key in ('raw_sha256', 'netlist_sha256', 'body_sha256'):
            with self.assertRaises(ValueError):
                candidates.compare(self.build, self.probes, [pair[0], (2, {**self.good, key: self.failed[key]})])
        good, failed = self.good['metrics'], self.failed['metrics']
        records = {2: good, 4: deepcopy(good)}
        for controls in ({'veto': True}, {'remaining': 1}):
            self.assertIsNone(compare_drivers(self.build, records, **controls)['suggested_um'])
        self.assertIsNone(compare_drivers(self.build, {2: failed, 4: failed})['suggested_um'])
        self.assertEqual(compare_drivers(self.build, records)['pareto_um'], [2, 4])
        self.assertEqual(compare_drivers(self.build, records)['suggested_um'], 2)
        records[4]['samples'][0]['idd_na'] = 201
        self.assertEqual(compare_drivers(self.build, records)['pareto_um'], [2])
        records[2]['samples'][0]['out_uv'] += 1
        self.assertEqual(compare_drivers(self.build, records)['pareto_um'], [4, 2])


class TopTests(unittest.TestCase):
    def test_flat_core_and_independent_reference(self):
        for width in (2, 4):
            cards, nets = devices(top.reference(width))
            self.assertEqual((len(cards), nets), (29, 23))
            drawing = top.geometry(width)
            self.assertEqual(drawing.count('port make'), 7)
            self.assertEqual(drawing.count('getcell unit_r '), 13)
            self.assertEqual(drawing.count('getcell driver_'), 4)
            self.assertEqual(top.rc_commands().count('port make'), 8)
            self.assertNotIn('gds write', top.rc_commands())
            self.assertNotIn('paint ', top.rc_commands())
            ignored = top.rc_commands(ignore=('VGND', 'uo_out[0]'))
            self.assertIn('extresist ignore {VGND}\nextresist ignore {uo_out[0]}\nextresist all\n', ignored)
        for invalid in (True, 2.0, 6, '4'):
            with self.assertRaises(ValueError):
                top.geometry(invalid)

    def test_rc_connected_components_pins_and_partial_extractions(self):
        pins = top.PORTS+[f'int{i}' for i in range(8)]
        lines = ['.subckt dac4 '+' '.join(top.PORTS)]
        lines.extend(f'R{i} {p} {p}.t0 0.1' for i, p in enumerate(pins))
        lines.extend(f'X{i} {p}.t0 D0.t0 VSS.t0 sky130_fd_pr__res_high_po_1p41 l=40' for i, p in enumerate(pins))
        lines.extend(['C1 D1.t0 VSS 0.1f', '.ends'])
        data = '\n'.join(lines)
        collapsed, counts = top.collapse_rc(data)
        self.assertEqual(counts, {'wire_resistors': 23, 'capacitors': 1, 'ua0_max_segment_mohm': 100,
                                  'capacitance_zf': 100000, 'signal_coupling_zf': 0, 'ua0_coupling_zf': 0})
        extra = data.replace('.ends', 'C2 UA0.t0 D1 1.2f\nC3 D0 D0.t0 0.05f\nC4 D2 VDD 0.1f\n.ends')
        _, counts = top.collapse_rc(extra)
        self.assertEqual(counts['capacitance_zf'], 1450000)
        self.assertEqual(counts['signal_coupling_zf'], 1200000)
        self.assertEqual(counts['ua0_coupling_zf'], 1200000)
        _, zero = top.collapse_rc(data.replace('.ends', 'C2 D3 TAP2 0\n.ends'))
        self.assertEqual(zero['capacitors'], 2)
        self.assertEqual(zero['capacitance_zf'], 100000)
        self.assertEqual(devices(collapsed)[1], 23)
        self.assertNotIn('MID0', collapsed)
        for changed in (data.replace(lines[1], ''), data.replace('D0 D1', 'D1 D0'),
                        data.replace('.ends', 'R23 D0 D1 1\n.ends'), data.replace('0.1f', 'nan'),
                        data.replace('0.1f', '0.1p'), data.replace('0.1f', '0.1'), data.replace('0.1f', '0'),
                        data.replace('0.1f', '1.000000001e9f'), data.replace('0.1f', '1e12f'),
                        data.replace(lines[-2], ''), data.replace('R1 ', 'R0 '), data.replace('R1 ', 'V1 ')):
            with self.assertRaises(ValueError):
                top.collapse_rc(changed)

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires SKY130A and physical tools')
    def test_top_mutated_gds_is_rejected(self):
        drawing = top.geometry(2)
        variants = {'width': top.geometry(4),
                    'open': drawing.replace('box -30 -4230 930 -4170\npaint metal1',
                                            'box -30 -4230 430 -4170\npaint metal1'),
                    'swap': drawing.replace('label D1 ', 'label TMP ').replace('label D0 ', 'label D1 ')
                                   .replace('label TMP ', 'label D0 ')}
        with environment() as (root, pdk, env, _):
            for key, geometry in variants.items():
                with self.subTest(key=key):
                    self.assertNotEqual(drawing, geometry)
                    folder = root/key
                    folder.mkdir()
                    with self.assertRaisesRegex(ValueError, 'unexpected Netgen result'):
                        extract_cell(folder, pdk, env, 'dac4', geometry, top.reference(2))

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires SKY130A and physical tools')
    def test_full_core_nominal_transient_with_rc(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp)/'core'
            result = top.generate(2, out, extractions=2)
            self.assertEqual(load_json(out/'core.json'), result)
            self.assertEqual({p.name for p in out.iterdir()}, {'dac4.gds', 'core.json'})
            replay = result['replay']
            self.assertTrue(replay['matches']['gds_records'])
            self.assertEqual(replay['regeneration']['content_sha256'], replay['regeneration']['rebuilt_content_sha256'])
            first, second = replay['extractions']
            self.assertEqual(first['rc_sha256'], result['rc']['sha256'])
            self.assertEqual(first['observation'], replay['frozen_replay'])
            self.assertTrue(replay['matches']['frozen_observations'])
            self.assertEqual(replay['matches']['rc_bytes'], first['rc_sha256'] == second['rc_sha256'])
            self.assertEqual(replay['matches']['rc_cards'], first['cards_sha256'] == second['cards_sha256'])
            self.assertEqual(replay['consistent'], all(replay['matches'].values()))
            self.assertEqual((result['devices'], result['nets'], result['rc']['nets']), (29, 23, 23))
            self.assertEqual((result['drc_errors'], result['lvs'], result['rc']['lvs']), (0, 'matched', 'matched'))
            self.assertGreater(result['rc']['wire_resistors'], 23)
            self.assertGreater(result['rc']['capacitors'], 0)
            for name in ('nominal', 'schematic'):
                self.assertEqual(len(result[name]['samples']), 36)
                self.assertEqual(result[name]['blockers'], [])
            self.assertFalse(any(result[k] for k in ('work_released', 'can_promote', 'can_tapeout')))


class TileTests(unittest.TestCase):
    def test_reference_zip_detects_member_and_payload_substitution_before_extraction(self):
        files = {'gds/tile.gds': b'checked-gds', 'info.yaml': b'fixed'}
        ordered = bundle.pack(files)
        self.assertEqual(bundle.pack(dict(reversed(list(files.items())))), ordered)
        with TemporaryDirectory() as tmp:
            target = Path(tmp)/'fresh'
            for bad in (bundle.pack({**files, 'gds/tile.gds': b'changed-gds'}),
                        bundle.pack({**files, '../info.yaml': b'extra'}), bundle.pack({'info.yaml': b'fixed'}),
                        ordered+b'extra'):
                with self.assertRaises(ValueError):
                    bundle.unpack(bad, files, target)
                self.assertFalse(target.exists())
            bundle.unpack(ordered, files, target)
            self.assertEqual((target/'gds/tile.gds').read_bytes(), files['gds/tile.gds'])
            with self.assertRaises(FileExistsError):
                bundle.unpack(ordered, files, target)

    def test_areas_count_union_once_and_round_only_at_the_budget_boundary(self):
        plan = candidates.plan()[0]['budget']
        areas = {'core_nm2': 23999000000, 'work_nm2': 24000000000, 'overhead_nm2': 12225000000,
                 'union_nm2': 36225000000, 'metal_nm2': {f'met{i}': 4500000000 for i in range(1, 5)}}
        audit = area_audit(plan, areas)
        self.assertEqual(audit['status'], 'Incomplete')
        self.assertEqual(audit['area_um2']['total']['remaining_floor'], 0)
        self.assertFalse(audit['can_apply_eco'])
        for key, name in [('work_nm2', 'allocation'), ('overhead_nm2', 'reserve')]:
            over = {**areas, key: areas[key]+1, 'union_nm2': areas['union_nm2']+1}
            self.assertEqual(area_audit(plan, over)['excess'], [name, 'total'])
        for bad in (dict(areas, core_nm2=True), dict(areas, union_nm2=0), dict(areas, work_nm2=1),
                    dict(areas, metal_nm2={}), dict(areas, core_nm2=24500000000)):
            with self.assertRaises(ValueError):
                area_audit(plan, bad)

    def test_no_tile_on_unbound_def(self):
        with self.assertRaisesRegex(ValueError, 'DEF'):
            tile.tile_inputs(4, b'not the pinned site')

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1' and os.getenv('PRISM_TEST_DEF'),
                         'requires SKY130A and the pinned official 1x2 template')
    def test_final_gds_geometry_netgen_and_rejected_open_via_or_extra_analog_route(self):
        template = Path(os.environ['PRISM_TEST_DEF'])
        data = template.read_bytes()
        with environment() as (root, pdk, env, _):
            for width in (4, 2):
                folder = root/str(width)
                folder.mkdir()
                layout = tile.tile_inputs(width, data)
                with self.assertRaises(ValueError):
                    tile.tile_inputs(width, data+b' ')
                core, _, _ = top.build_gds(folder, pdk, env, width, top.geometry(width), top.reference(width))
                gds, readback = tile.physical(folder/'tile', pdk, env, layout, core, width)
                self.assertEqual((readback['pins'], readback['grounded_outputs']), (53, 24))
                self.assertEqual((readback['drc_errors'], readback['antenna_errors']), (0, 0))
                self.assertEqual(readback['clear_area']['stream_sha256'], readback['gds_sha256'])
                audit = readback['clear_area_audit']
                self.assertEqual(audit['tile_nm2'], 161000*225760)
                self.assertEqual(audit['limiting_layer'], 'm4')
                self.assertTrue(all(layer['remaining_nm2'] >= 0 for layer in audit['layers'].values()))
                self.assertEqual(readback['lvs'], 'matched')
                self.assertEqual(readback['density'], 'Incomplete')
                self.assertEqual(readback['metal_connectivity'], 'matched')
                self.assertEqual(tile.lef(layout['name'], layout['pins'], layout['die']).count(b'  PIN '), 53)
                data_rc, rc = tile.extract_tile(folder/'audit', pdk, env, layout, gds, width)
                self.assertEqual(rc['gds_sha256'], readback['gds_sha256'])
                self.assertEqual(rc['electrical'], 'Unverified')
                self.assertEqual(rc['lvs'], 'matched')
                self.assertEqual(rc['active_nets'], 23)
                deck = data_rc.decode('ascii')
                for bridge in ('ui_in[0] ui_in[1]', 'VDPWR VGND', 'VGND ua[1]'):
                    with self.assertRaisesRegex(ValueError, 'incomplete or shorted'):
                        top.collapse_rc(deck.replace('.ends', f'R9000000 {bridge} 1\n.ends'), tile=layout)
                nominal = top.testbench(width, tile=layout)
                self.assertEqual(nominal.splitlines()[3:], top.testbench(width).splitlines()[3:])
                self.assertEqual(len(nominal.splitlines()[2].split()), 63)
                repeat = folder/'repeat'
                repeat.mkdir()
                self.assertEqual(tile.render(repeat, env, layout, core)[0], gds)
                opened = deepcopy(layout)
                via = next(row for row in opened['routes'] if row[:2] == [70, 44])
                opened['routes'].remove(via)
                connected = deepcopy(layout)
                connected['routes'].append([71, 20, 132800, 500, 133100, 2000])
                shorted = deepcopy(layout)
                shorted['routes'].append([71, 20, 24000, 20000, 27000, 21000])
                for i, bad in enumerate((opened, connected, shorted)):
                    target = folder/f'bad-{i}'
                    target.mkdir()
                    with self.assertRaisesRegex(ValueError, 'klayout'):
                        tile.render(target, env, bad, core)
