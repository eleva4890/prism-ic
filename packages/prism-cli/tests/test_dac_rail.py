"""Non-nominal supply and external loading must never produce L1 or Work authority."""
from array import array
from copy import deepcopy
import os
import unittest
from unittest.mock import patch

from adapters.undine import dac, dac_rail as bench
from examples import dac_rail as study
from prism_core import dac_rail
from prism_core.canonical import digest


def ideal():
    rows = [{'code': code, 'us': 50*i+delay, 'rail_uv': mv*1000, 'out_uv': mv*1000*code//16, 'idd_na': -105001}
            for i, code in enumerate(dac.CODES) for delay, mv in dac_rail.SAMPLES]
    return {'samples': rows, 'points': 18511,
            'input_vgs': {f'XMpa{i}': {'min_nv': -1890000000, 'max_nv': 90000000, 'max_at_ps': 898000000}
                          for i in range(4)},
            'supply_na': {'absolute': 800000, 'at_ps': 800000000},
            'path_na': {'absolute': 4000000, 'at_ps': 43010}, 'supply_nw': {'absolute': 1300000, 'at_ps': 800000001}}


def ideal_jobs(width):
    jobs = []
    for i, (probe, _) in enumerate(study.plan(width, 'fixed')[2]):
        jobs.append((i, {'probe_sha256': digest(probe), 'run_id': 'per-project-id',
                         'netlist_sha256': digest([i, 0]), 'body_sha256': digest([i, 1]), 'raw_sha256': digest([i, 2]),
                         'metrics': ideal()}))
    return jobs


class RailTests(unittest.TestCase):
    def setUp(self):
        self.build, _, self.plan = study.plan(4, 'fixed')
        self.case = ['tt', 27, 50, 'fixed']

    def inspect(self, metrics):
        return dac_rail.inspect(self.build, self.case, metrics)

    def test_phases_use_observed_voltage_and_simultaneous_power(self):
        facts = self.inspect(ideal())
        phases = facts['phases']
        self.assertEqual(facts['concerns'], [])
        self.assertEqual([p['min_step_uv'] for p in phases], [112500, 118125, 106875])
        self.assertEqual([p['max_error_uv'] for p in phases], [0, 0, 0])
        self.assertEqual([p['static_nw'] for p in phases], [189002, 198452, 179552])
        self.assertEqual(facts['max_change_uv'], 168750)
        self.assertEqual(facts['max_tracking_error_uv'], 0)
        self.assertFalse(facts['overload'])
        self.assertTrue(dac_rail.inspect(self.build, ['tt', 27, 100, 'fixed'], ideal())['overload'])
        altered = ideal()
        altered['samples'][-1]['out_uv'] += 500
        self.assertEqual(self.inspect(altered)['max_tracking_error_uv'], 500)
        self.assertEqual(self.inspect(altered)['phases'][2]['error_at_us'], 898)

    def test_reversal_and_existing_limits_only(self):
        metrics = ideal()
        metrics['samples'][8*3+1]['out_uv'] = metrics['samples'][7*3+1]['out_uv']
        self.assertEqual(self.inspect(metrics)['concerns'], [])
        metrics['samples'][8*3+1]['out_uv'] -= 1
        metrics['path_na']['absolute'] += 1
        metrics['samples'][1]['idd_na'] = 500000
        facts = self.inspect(metrics)
        self.assertEqual(facts['phases'][1]['carry_uv'], -1)
        self.assertEqual(facts['phases'][1]['static_nw'], 945000)
        self.assertCountEqual(facts['concerns'], ['max_path_na', 'reversal', 'allocation.static_nw', 'total.static_nw'])
        metrics['samples'][0]['idd_na'] = -500001
        self.assertIn('allocation.static_na', self.inspect(metrics)['concerns'])

    def test_tracking_and_fixed_logic_are_distinct(self):
        fixed = ideal()
        self.assertEqual(self.inspect(fixed)['input_vgs_outside'], [f'XMpa{i}' for i in range(4)])
        shared = ['tt', 27, 50, 'tracking']
        with self.assertRaises(ValueError):
            dac_rail.inspect(self.build, shared, fixed)
        for row in fixed['input_vgs'].values():
            row['max_nv'] = 0
        self.assertEqual(dac_rail.inspect(self.build, shared, fixed)['input_vgs_outside'], [])
        fixed['input_vgs']['XMpa0']['max_nv'] = 1
        self.assertEqual(dac_rail.inspect(self.build, shared, fixed)['input_vgs_outside'], ['XMpa0'])
        with self.assertRaises(ValueError):
            study.assemble(2, ideal_jobs(2), 'tracking')
        a = bench.inputs(self.case, 4)[1]
        b = bench.inputs(shared, 4)[1]
        self.assertNotEqual(a, b)
        self.assertEqual([r for r in a.splitlines() if not r.startswith(b'Vin')],
                         [r for r in b.splitlines() if not r.startswith(b'Vin')])
        self.assertIn(b'75000n 1.8 75010n 1.89 91000n 1.89 91020n 1.71', b)

    def test_wrong_supply_clock_load_current_or_peak_is_refused(self):
        for case in (['tt', 27, 100.0, 'fixed'], ['tt', False, 10, 'fixed'], ['tt', 27, 51, 'tracking'],
                     ['tt', 1800, 27, 'fixed'], ['tt', 27, 50, 'other']):
            with self.assertRaises(ValueError):
                dac_rail.inspect(self.build, case, ideal())
            with self.assertRaises(ValueError):
                bench.inputs(case, 4)
        for key, value in [('code', False), ('rail_uv', 1800000), ('us', 41), ('idd_na', True), ('out_uv', 1.5)]:
            metrics = ideal()
            metrics['samples'][1][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.inspect(metrics)
        for key, field, value in [('supply_na', 'absolute', 105000), ('supply_nw', 'absolute', 198450),
                                  ('path_na', 'at_ps', 900000001), ('path_na', 'absolute', -1)]:
            metrics = ideal()
            metrics[key][field] = value
            with self.assertRaises(ValueError):
                self.inspect(metrics)
        for count in (0, 18000, True):
            with self.assertRaises(ValueError):
                self.inspect(dict(ideal(), points=count))

    def test_independent_fixed_views_and_transition_boundaries(self):
        self.assertEqual(len(self.plan), 27)
        original = dac.work_inputs(4)
        for probe, _ in self.plan:
            c, temp, load, _ = probe['case']
            views, deck = bench.inputs(probe['case'], 4)
            text = deck.decode()
            self.assertIn(f'.lib @SKY@ {c}\n.temp {temp}\n', text)
            self.assertIn(f'Cload out 0 {load}p m=1', text)
            self.assertIn('Vrail vdd 0 PWL(0n 1.8 25000n 1.8 25010n 1.89 41000n 1.89 41020n 1.71', text)
            for view in (deck, views[f'libs/analog/{dac.TB}/{dac.TB}.sch']):
                self.assertEqual(view.count(b'.meas tran '), 162)
                self.assertIn(b'.tran 0.5u 900u 0 50n', view)
            _, fixed = dac.pvt_inputs([c, 1800, temp], 4)
            self.assertEqual([r for r in text.splitlines() if r.startswith(('X', '+', 'Vin', 'Rload'))],
                             [r for r in fixed.decode().splitlines() if r.startswith(('X', '+', 'Vin', 'Rload'))])
        self.assertEqual(original, dac.work_inputs(4))
        self.assertEqual([bench.expected_uv(t) for t in [0, 25005, 41010, 41020, 49010, 891020, 900000]],
                         [1800000, 1845000, 1800000, 1710000, 1800000, 1710000, 1800000])

    def test_sampling_checks_ramps_inputs_and_all_printed_values(self):
        grid = sorted(set(range(0, 900001, 50)) | set(bench.TIMES) | {i*50000+10 for i in range(18)})
        data = {'time': array('d', (t/1e9 for t in grid)),
                'v(vdd)': array('d', (bench.expected_uv(t)/1e6 for t in grid)),
                'v(out)': array('d', [0.0]*len(grid)), 'v(ua0)': array('d', [0.0]*len(grid)),
                'i(vrail)': array('d', [-0.0001]*len(grid))}
        for bit in range(4):
            data[f'v(d{bit})'] = array('d', (1.8 if dac.CODES[min(max(0,(t-1)//50000), 17)] & (1 << bit) else 0 for t in grid))
        log = ''.join(f'{name} = {data[signal][grid.index(us*1000)]:.5e}\n' for _, us, channels in bench._readings()
                      for signal, name in channels.items()).encode()
        raw = {'plot': 'Transient Analysis', 'data': data}
        result = bench.observe(raw, log, 'fixed')
        self.assertEqual(len(result['samples']), 54)
        self.assertEqual(result['samples'][-1]['idd_na'], 100000)
        for line in (b'pad0', b'out24', b'rail48', b'current40'):
            with self.assertRaises(ValueError):
                bench.observe(raw, log.replace(line+b' = ', line+b' = 99 '), 'fixed')
        for key, t in [('v(d2)', 40000), ('v(vdd)', 41020)]:
            i = grid.index(t)
            data[key][i] += 1e-5
            with self.assertRaises(ValueError):
                bench.observe(raw, log, 'fixed')
            data[key][i] -= 1e-5
        # Missing endpoints cannot be reconstructed from a coarse segment through the slope.
        i = grid.index(25010)
        for trace in data.values():
            del trace[i]
        with self.assertRaises(ValueError):
            bench.observe(raw, log, 'fixed')

    def test_only_complete_unmixed_measurements_compare_across_lanes(self):
        jobs = ideal_jobs(2)
        result = study.assemble(2, jobs, 'fixed')
        self.assertFalse(any(result[k] for k in ('can_tapeout', 'work_released', 'can_promote')))
        self.assertEqual(result['device_stress'], 'Unverified')
        altered = deepcopy(jobs)
        altered[-1][1]['run_id'] = 'different'
        altered[-1][1]['raw_sha256'] = digest('other header')
        with patch.object(study.dac_pvt, 'parallel', return_value=iter(altered[::-1])):
            self.assertEqual(study.characterize(2, 'fixed', 4)['comparison_sha256'], result['comparison_sha256'])
        altered[0][1]['metrics']['samples'][0]['out_uv'] += 1
        self.assertNotEqual(study.assemble(2, altered, 'fixed')['comparison_sha256'], result['comparison_sha256'])
        for bad in [jobs[:-1], [*jobs[:-1], jobs[0]], [(False, jobs[0][1]), *jobs[1:]]]:
            with self.assertRaises(ValueError):
                study.assemble(2, bad, 'fixed')
        with self.assertRaises(ValueError):
            study.assemble(4, jobs, 'fixed')
        for k in ('body_sha256', 'raw_sha256', 'probe_sha256'):
            with patch.dict(jobs[0][1], {k: jobs[1][1][k]}), self.assertRaises(ValueError):
                study.assemble(2, jobs, 'fixed')
        for lanes in (True, -1, 0, 9):
            with self.assertRaises(ValueError):
                study.characterize(2, 'fixed', lanes)

    @unittest.skipUnless(os.environ.get('PRISM_TEST_DAC'), 'requires real SKY130A and Undine')
    def test_native_supply(self):
        probe = next(p for p, _ in self.plan if p['case'] == self.case)
        metrics = study.dac_pvt.measure(probe)['metrics']
        facts = self.inspect(metrics)
        self.assertEqual(len(facts['phases']), 3)
        self.assertGreater(facts['max_tracking_error_uv'], 0)
        self.assertGreater(facts['max_change_uv'], 100000)
