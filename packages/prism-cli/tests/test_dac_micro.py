"""Physical loop policy, frozen inputs, and the opt-in real SKY130A failure fixture."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import dac_micro as demo, dac_top as top
from prism_core import dac_micro as micro
from prism_core.canonical import digest
from prism_core.dac import electrical
from prism_runtime.documents import load_json

DIRECT = {'driver_n_um': 4, 'msb_route': 'direct'}
DETOUR = {**DIRECT, 'msb_route': 'detour'}
RC = {'wire_resistors': 23, 'capacitors': 3, 'ua0_max_segment_mohm': 500, 'capacitance_zf': 80000,
      'signal_coupling_zf': 235, 'ua0_coupling_zf': 200}


def trial(design, margin):
    return {'design': design, 'design_sha256': digest(design), 'gds_sha256': digest([design]),
            'feedback': {'worst': {'ppm': margin}, 'budget_deficits': {},
                         'failures': ['min_step_uv'] if margin < 0 else []}}


class MicroTests(unittest.TestCase):
    def test_frozen_tb_and_closed_proposals(self):
        self.assertEqual(top.testbench(4), top.testbench(2))
        for bad in ({**DIRECT, 'limits': {}}, {**DIRECT, 'tb': 'new'}, {**DIRECT, 'msb_route': 'unknown'},
                    {**DIRECT, 'driver_n_um': 2.0}, {**DIRECT, 'driver_n_um': True}):
            with self.assertRaises(ValueError):
                micro.validate_proposal(bad)
        with patch.object(top, 'testbench', side_effect=['original', 'changed']), self.assertRaises(ValueError):
            demo.pin_inputs()
        for bad_limit in (0, True, 2.0, micro.MAX_TRIALS+1):
            with patch.object(top, 'measure_core') as measure, self.assertRaises(ValueError):
                demo.run(limit=bad_limit)
            measure.assert_not_called()

    def test_termination_precedence_and_repetition(self):
        first = trial(DETOUR, -430)
        self.assertEqual(micro.advance([first], 2), ('retry', DIRECT))
        self.assertEqual(micro.advance([first], 1), ('attempt_limit', None))
        self.assertEqual(micro.advance([first, trial(DIRECT, 0)], 2), ('converged', None))
        for score in (-430, -431):
            self.assertEqual(micro.advance([first, trial(DIRECT, score)], 3), ('no_improvement', None))
        self.assertEqual(micro.advance([first, trial(DIRECT, -1)], 3), ('repeated_design', None))
        with patch.object(micro, 'propose', return_value={**DIRECT, 'tb': 'changed'}), self.assertRaises(ValueError):
            micro.advance([first], 2)

    def test_measured_footprint_budget_and_non_actionable_handoff(self):
        build = demo.plan()[0]
        rows = [{'code': c, 'us': i*50+t, 'out_uv': 112500*c, 'idd_na': 1}
                for i, c in enumerate([*range(16), 0, 15]) for t in (40, 48)]
        metrics = electrical(build, {'samples': rows, 'meas_uv': [r['out_uv'] for r in rows[1::2]],
                                     'path_abs_peak_na': 1, 'supply_abs_peak_na': 1})
        self.assertEqual(micro.feedback(build, metrics, [150000, 160000], RC)['failures'], [])
        facts = micro.feedback(build, metrics, [150001, 160000], RC)
        self.assertEqual(facts['core_reservation_um2'], 24001)
        self.assertEqual(facts['worst']['margin'], -1)
        self.assertEqual(facts['budget_deficits'], {'allocation.area_um2': 1})
        t = {**trial(DIRECT, -1), 'feedback': facts}
        self.assertEqual(micro.advance([t], 3), ('retry', {**DIRECT, 'driver_n_um': 2}))
        message = micro.handoff([t], 'attempt_limit')
        self.assertEqual(message['electrical_shortfalls'], {})
        self.assertEqual(message['budget_deficits'], facts['budget_deficits'])
        self.assertFalse(message['can_apply_eco'] or message['can_promote'])
        for invalid in ([1, True], [0, 1], [-1, 2], [2.1, 5]):
            with self.assertRaises(ValueError):
                micro.feedback(build, metrics, invalid, RC)
        with self.assertRaises(ValueError):
            micro.feedback(build, metrics, [1, 1], {**RC, 'signal_coupling_zf': 199})

    def test_failed_or_changed_trial_publishes_nothing(self):
        pin, tb = demo.pin_inputs()
        gds = b'test-only'
        first = {**trial(DETOUR, -1), 'input_sha256': pin, 'tb_sha256': tb, 'gds_sha256': sha256(gds).hexdigest(),
                 'geometry_sha256': sha256(top.geometry(4, 'detour').encode()).hexdigest()}
        with TemporaryDirectory() as folder:
            out = Path(folder)/'diagnostic'
            for key in ('input_sha256', 'tb_sha256', 'design_sha256', 'geometry_sha256', 'gds_sha256'):
                bad = {**first, key: 'f'*64}
                with patch.object(top, 'measure_core', return_value=(bad, gds)), self.assertRaisesRegex(ValueError, 'unbound'):
                    demo.run(route='detour', output=out)
                self.assertFalse(out.exists())
            with (patch.object(top, 'measure_core', side_effect=[(deepcopy(first), gds), RuntimeError('EDA stopped')]),
                  self.assertRaisesRegex(RuntimeError, 'EDA stopped')):
                demo.run(route='detour', output=out)
            self.assertFalse(out.exists())
            with (patch.object(top, 'measure_core', return_value=(first, gds)),
                  patch.object(demo, 'pin_inputs', side_effect=[(pin, tb), (digest('changed'), tb)]),
                  self.assertRaisesRegex(ValueError, 'unbound')):
                demo.run(route='detour', output=out)
            self.assertFalse(out.exists())

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires pinned SKY130A and physical tools')
    def test_real_post_layout_failure_then_reroute_and_remeasure(self):
        with TemporaryDirectory() as folder:
            out = Path(folder)/'trials'
            result = demo.run(route='detour', limit=2, output=out)
            self.assertEqual(result, load_json(out/'micro.json'))
            self.assertEqual(result['stop'], 'converged')
            self.assertIsNone(result['m6'])
            self.assertFalse(any(result[k] for k in ('work_released', 'can_promote', 'can_tapeout', 'can_apply_eco')))
            before, after = result['trials']
            self.assertEqual([before['design'], after['design']], [DETOUR, DIRECT])
            self.assertEqual(before['schematic'], after['schematic'])
            self.assertEqual(before['schematic']['blockers'], [])
            self.assertEqual(before['feedback']['failures'], ['min_step_uv'])
            self.assertLess(before['nominal']['min_step_uv'], 0)
            self.assertEqual(after['feedback']['failures'], [])
            self.assertLess(after['rc']['ua0_max_segment_mohm'], before['rc']['ua0_max_segment_mohm'])
            self.assertNotEqual(before['gds_sha256'], after['gds_sha256'])
            for i, row in enumerate((before, after), 1):
                self.assertEqual(sha256((out/f'trial-{i}.gds').read_bytes()).hexdigest(), row['gds_sha256'])
                self.assertEqual((row['drc_errors'], row['lvs'], row['rc']['lvs']), (0, 'matched', 'matched'))
                self.assertEqual(row['tb_sha256'], result['tb_sha256'])
            with self.assertRaises(FileExistsError):
                demo.run(output=out)
