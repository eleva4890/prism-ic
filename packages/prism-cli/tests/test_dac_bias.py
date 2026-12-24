"""A model-validity observation is separate from transfer grading and device signoff."""
from contextlib import nullcontext
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.undine import dac, dac_bias as capture
from examples import dac_bias as study, dac_pvt
from prism_core import dac_bias
from prism_core.canonical import canonical, digest
from prism_runtime.documents import load_json
from test_dac_diagnostics import sample


def transient():
    # Rail-to-rail gates and ideal inverters, with peaks away from any settled sample.
    data = {key: [0.0]*1801 for key in (capture.SAVE+capture.EXTRA).decode().split()[1:]}
    data['time'] = [i/2000000 for i in range(1801)]
    data['v(vdd)'] = [1.8]*1801
    for bit in range(4):
        values = [1.8 if dac.CODES[min(i//100, 17)] & (1 << bit) else 0.0 for i in range(1801)]
        data[f'v(d{bit})'] = values
        data[f'v(bar{bit})'] = [1.8-v for v in values]
        data[f'v(drv{bit})'] = values.copy()
    return {'plot': 'Transient Analysis', 'data': data}


class BiasTests(unittest.TestCase):
    def setUp(self):
        self.plan = dac_pvt.plan()
        self.probe = self.plan[1][4]
        self.assertEqual(self.probe['case'], ['tt', 1800, 27])

    def test_only_save_changes_and_terminal_reversals_are_rejected(self):
        for width in (2, 4):
            for probe in self.plan[1]:
                case = probe['case']
                views, deck = capture.inputs(case, width)
                baseline, oracle = dac.pvt_inputs(case, width)
                self.assertEqual(deck.replace(capture.EXTRA, b''), oracle)
                self.assertEqual({k: v.replace(capture.EXTRA, b'') for k, v in views.items()}, baseline)
                self.assertEqual(deck.count(capture.EXTRA), 1)
                self.assertEqual(sum(v.count(capture.EXTRA) for v in views.values()), 1)
        for bad in (oracle.replace(b'bar0 d0 vdd vdd', b'vdd d0 bar0 vdd'),
                    oracle.replace(b'bar0 d0 0 0', b'bar0 d0 0 vdd'), oracle.replace(capture.SAVE, b'.save all')):
            self.assertNotEqual(oracle, bad)
            with patch.object(dac, 'pvt_inputs', return_value=(baseline, bad)), self.assertRaises(ValueError):
                capture.inputs(case, width)

    def test_signed_transient_extrema_are_simultaneous_and_include_equality(self):
        raw = transient()
        result = dac_bias.inspect(self.probe, capture.observe(raw, self.probe))
        self.assertEqual(result['outside'], [])
        devices = result['devices']
        self.assertEqual(len(devices), 16)
        self.assertEqual(tuple(dict(capture.devices())), dac_bias.MOS)
        self.assertEqual(devices['XMpa3']['vgs']['min_nv'], -1800000000)
        self.assertEqual(devices['XMna3']['vgs']['max_nv'], 1800000000)
        self.assertEqual(devices['XMna3']['vgs']['max_at_ps'], 400000000)
        self.assertEqual(devices['XMnb1']['vgs'], devices['XMna1']['vds'])
        # If both signals peak at once, subtracting independent extrema would invent a VGD peak.
        raw['data']['v(drv2)'] = raw['data']['v(bar2)'].copy()
        raw['data']['v(drv0)'][255] = 1.95
        row = dac_bias.inspect(self.probe, capture.observe(raw, self.probe))
        self.assertEqual(row['devices']['XMnb2']['vgd']['max_nv'], 0)
        self.assertEqual(row['devices']['XMnb2']['vgd']['min_nv'], 0)
        self.assertEqual(row['devices']['XMnb0']['vds']['max_nv'], 1950000000)
        self.assertEqual([(r['device'], r['side']) for r in row['outside']], [('XMpb0', 'max')])
        raw['data']['v(drv0)'][255] += 0.0000000001
        raw['data']['v(bar3)'][17] = -0.16
        row = dac_bias.inspect(self.probe, capture.observe(raw, self.probe))
        outside = {(r['device'], r['pair']): r for r in row['outside']}
        self.assertEqual(outside['XMnb0', 'vds']['outside_nv'], 1)
        self.assertEqual(outside['XMnb0', 'vds']['at_ps'], 127500000)
        self.assertEqual(outside['XMpa3', 'vds']['side'], 'min')
        self.assertEqual(outside['XMpb3', 'vgs']['side'], 'min')
        self.assertEqual(outside['XMnb3', 'vgs']['at_ps'], 8500000)

    def test_incomplete_traces_wrong_rail_and_nonfinite_data(self):
        for key, value in [('v(bar1)', float('nan')), ('v(drv0)', float('inf')),
                           ('time', 0), ('time', 0.0000009), ('v(vdd)', 1.71)]:
            raw = transient()
            raw['data'][key][1] = value
            with self.assertRaises(ValueError):
                capture.observe(raw, self.probe)
        raw = transient()
        del raw['data']['v(bar1)']
        with self.assertRaises(ValueError):
            capture.observe(raw, self.probe)

    def test_missing_device_mixed_lane_body_and_extrema_are_rejected(self):
        measured = sample(self.probe)
        changes = [
            lambda m: m.pop('bias'),
            lambda m: m['bias'].update(probe_sha256=digest(self.plan[1][5])),
            lambda m: m['bias'].update(points=1800),
            lambda m: m['bias']['devices'].pop('XMpa3'),
            lambda m: m['bias']['devices']['XMna1']['vbs'].update(min_nv=-1),
            lambda m: m['bias']['devices']['XMna0']['vds'].update(max_at_ps=900000001),
            lambda m: m['bias']['devices']['XMnb1']['vgs'].update(max_at_ps=9),
            lambda m: m['bias']['devices']['XMpa0']['vgs'].update(min_nv=-1800000002),
            lambda m: m['bias']['devices']['XMna2']['vds'].update(max_nv=True),
        ]
        for change in changes:
            other = deepcopy(measured)
            change(other)
            with self.assertRaises(ValueError):
                dac_pvt.sample_identity(self.probe, other)

    def test_bias_cannot_grant_signoff_or_hide_an_outside_case(self):
        samples = list(map(sample, self.plan[1]))
        clean = dac_pvt.assemble(*self.plan, samples)
        rows = samples[4]['bias']['devices']
        rows['XMnb3']['vds'].update(max_nv=1970000000)
        rows['XMpb3']['vds'].update(max_nv=170000000)
        report = dac_pvt.assemble(*self.plan, samples[::-1])
        self.assertNotEqual(report['comparison_sha256'], clean['comparison_sha256'])
        self.assertEqual(report['model_domain']['outside_cases'], [self.probe['case']])
        self.assertEqual(report['model_domain']['outside_count'], 2)
        self.assertEqual(clean['model_domain']['status'], 'Within')
        self.assertEqual(report['model_domain']['status'], 'Outside')
        for key in ('above_forward_limit_cases', 'reverse_polarity_cases'):
            self.assertEqual(report['model_domain'][key], [self.probe['case']])
        self.assertEqual(report['model_domain']['peak_abs']['vds']['device'], 'XMnb3')
        self.assertEqual(report['electrical_screen'], clean['electrical_screen'])
        for item in (clean, report):
            self.assertEqual(item['device_stress'], 'Unverified')
            self.assertFalse(item['can_promote'] or item['can_tapeout'])

    def test_replay_changes_only_the_solver_and_keeps_every_measurement(self):
        _, deck = capture.inputs(['ss', 1890, 0], 4)
        self.assertEqual(len(set(study.CONTROLS)), 8)
        rendered = [study.control(deck, key) for key in study.CONTROLS]
        self.assertEqual(len(set(rendered)), 8)
        for body in rendered:
            text = body.split('\n', 1)[1].partition('.control\n')[0]+'.end\n'
            text = ''.join(line for line in text.splitlines(True) if not line.startswith('.options '))
            self.assertEqual(text.replace('900u 0 50n', '900u 0 0.5u').encode(), deck)
        for key in ('untrusted', '', 'gear-50ns\n.end'):
            with self.assertRaises(ValueError):
                study.control(deck, key)
        for invalid in (deck[:-5], deck+deck, b'.control\n'+deck):
            with self.assertRaises(ValueError):
                study.control(invalid, 'finer-500ns')

    def test_replay_rechecks_reference_and_time_resolution(self):
        measured = sample(self.probe)
        values = {key: measured[key] for key in ('bias', 'metrics')}
        case = self.probe['case']
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'DacSample.json').write_bytes(canonical(measured))
            lock = load_json(dac.VIEWS/'undine.lock')
            with patch.object(study, 'environment', return_value=nullcontext((root, None, None, lock))), \
                    patch.object(study.dac_top, 'transient', return_value=dict(values, max_step_ps=50000)):
                result = study.replay(4, case)
            self.assertEqual(tuple(result['results']), study.CONTROLS)
            self.assertEqual(result['device_stress'], 'Unverified')
            self.assertFalse(result['can_tapeout'] or result['can_promote'])
        for error in ('metrics', 'bias', 'step'):
            bad = deepcopy(values)
            bad['max_step_ps'] = 50000
            if error == 'metrics':
                bad['metrics']['path_abs_peak_na'] += 1
            elif error == 'bias':
                bad['bias']['points'] += 1
            else:
                bad['max_step_ps'] = 50001
            with TemporaryDirectory() as folder:
                root = Path(folder)
                (root/'DacSample.json').write_bytes(canonical(measured))
                with patch.object(study, 'environment', return_value=nullcontext((root, None, None, lock))), \
                        patch.object(study.dac_top, 'transient', return_value=bad), self.assertRaises(ValueError):
                    study.replay(4, case)

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires pinned native Undine and SKY130A')
    def test_real_bias_probe_keeps_nominal_measurement_and_high_rail(self):
        for width, index in [(4, 4), (2, 24)]:
            probe = dac_pvt.plan(width)[1][index]
            job = dac_pvt.measure(probe)
            result = dac_pvt.sample_identity(probe, job)
            self.assertEqual(len(result['bias']['devices']), 16)
            self.assertGreater(result['bias']['points'], 1800)
            if index == 4:
                baseline = dac_pvt.measure({'schema': 'prism.dac-driver-probe/v1', 'driver_n_um': width,
                                            'undine_lock_hash': probe['undine_lock_hash']})
                self.assertEqual(job['metrics'], baseline['metrics'])
                self.assertNotEqual(job['body_sha256'], baseline['body_sha256'])
