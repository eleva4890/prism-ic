"""Mask readback, report and actual Magic negative controls. No production state."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from adapters import sky130_physical
from prism_core import dac_physical as policy
from prism_core.dac_lvs import PDK, TOP
from prism_core.dac_submission import ACTION_PDK
from prism_runtime.dac_physical import measure
from prism_runtime.tt_archive import reference


def example_mask(gds, extract):
    return {'top': TOP, 'magic': '8.3.678', 'pdk': ACTION_PDK, 'technology': '1.0.547-2-g0536d02',
            'driver_n_um': 4, 'gds_sha256': gds, 'extract_sha256': extract, 'drc_style': 'drc(full)',
            'drc_errors': 0, 'antenna_errors': 0, 'grounded_outputs': 24,
            'devices': 29, 'active_nets': 23, 'terminals': 29}


def outputs(width):
    # Only the source-tree simulator needs the uninstalled reference generator.
    from test_dac_lvs import simulated_views

    log = f"""Magic 8.3 revision 678 - Compiled on test host.
Using technology "sky130A", version 1.0.547-2-g0536d02
TECH=sky130A
Warning: Calma reading is not undoable!  I hope that's OK.
Library written using GDS-II Release 6.0
Library name: LIB
Reading "{TOP}".
TOP={TOP}
DRC style is now "drc(full)"
Loading DRC CIF style.
No errors found.
DRC=
Extracting {TOP} into {TOP}.ext:
Processing {TOP}
exttospice finished.
Reading extract file.
Building flattened netlist.
Running antenna checks.
antennacheck finished.
ANTENNA=0
"""
    ties = ''.join(f'Warning:  Ports "VGND" and "{bus}[{i}]" are electrically shorted.\n'
                   for bus in ('uo_out', 'uio_out', 'uio_oe') for i in range(8))
    return log, ties*2, simulated_views(width, TOP)[TOP+'/extract.spice']


def observed(log, ties, extraction, feedback=b''):
    return policy.observe(log, ties, feedback, ACTION_PDK, 'a'*64, extraction)


class MaskTests(unittest.TestCase):
    def test_invalid_or_incomplete_measurements_never_reach_magic(self):
        for bad in ('', 'dac4;exit', 'dac4\nquit', 'x[exec]'):
            with self.assertRaisesRegex(ValueError, 'cell name'):
                sky130_physical.run(None, None, None, None, bad)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, 'immutable GDS'):
                measure(root/'probe', Path('magic'), root, PDK, bytearray(b'input'))
            self.assertFalse((root/'probe').exists())

    def test_exact_device_count_width_ground_aliases_and_deck(self):
        for width in (2, 4):
            log, ties, data = outputs(width)
            facts = observed(log, ties, data)
            expected = example_mask('a'*64, sha256(data).hexdigest())
            expected['driver_n_um'] = width
            self.assertEqual(facts, expected)
            self.assertEqual(policy.bind(facts, 'a'*64, ACTION_PDK), expected)
            for pdk in (PDK, '1'*40):
                with self.assertRaises(ValueError):
                    policy.bind(facts, 'a'*64, pdk)
            with self.assertRaises(ValueError):
                policy.bind(facts, 'b'*64, ACTION_PDK)
            with self.assertRaises(ValueError):
                policy.observe(log, ties, b'', PDK, 'a'*64, data)
            interleaved = ''.join(row*2 for row in ties.splitlines(keepends=True)[:24])
            for bad in ('', ties*2, interleaved, ties.replace('VGND', 'VDPWR', 1), ties.replace('uio_out[2]', 'ui_in[2]'),
                        ties+ties.splitlines()[0], ties.replace('uio_oe[1]', 'uio_oe[2]'), ties+'other warning'):
                with self.assertRaisesRegex(ValueError, 'short'):
                    observed(log, bad, data)

    def test_incomplete_or_ambiguous_transcripts_and_empty_extraction_stop(self):
        log, ties, data = outputs(4)
        for row in log.splitlines():
            with self.subTest(row=row):
                for replacement in ('', row+'\n'+row+'\n'):
                    with self.assertRaises(ValueError):
                        observed(log.replace(row+'\n', replacement, 1), ties, data)
        for old, new in [('678', '679'), ('DRC=', 'DRC=violation'), ('(full)', '(fast)'),
                         ('ANTENNA=0', 'ANTENNA=1'), ('Running antenna checks.', 'antennacheck finished.'),
                         ('TECH=sky130A', 'TECH=other'), (TOP, 'another'), ('No errors found.', 'Fatal error')]:
            with self.assertRaises(ValueError):
                observed(log.replace(old, new, 1), ties, data)
        for prefix in ('DRC=\n', 'ANTENNA=0\n', 'Unknown command\n', 'Error: failed to read layout\n'):
            with self.assertRaises(ValueError):
                observed(prefix+log, ties, data)
        with self.assertRaisesRegex(ValueError, 'antenna'):
            observed(log, ties, data, b'antenna error')
        for bad in (b'', data.replace(b'nfet', b'pfet', 1), data.replace(b'w=4', b'w=3', 1)):
            with self.assertRaisesRegex(ValueError, 'extraction'):
                observed(log, ties, bad)

    def test_only_literal_zero_on_the_same_verified_extraction(self):
        facts = observed(*outputs(4))
        self.assertNotEqual(policy.evidence('DRC', facts), policy.evidence('antenna', facts))
        for key, value in (('drc_errors', False), ('antenna_errors', 1), ('devices', 28), ('driver_n_um', True),
                           ('terminals', 53), ('grounded_outputs', 23), ('active_nets', 24), ('magic', '8.3.677'),
                           ('pdk', PDK), ('extract_sha256', '0'*64), ('drc_style', 'fast')):
            with self.assertRaises(ValueError):
                policy.bind(facts | {key: value}, 'a'*64, ACTION_PDK)
        with self.assertRaisesRegex(ValueError, 'LVS'):
            policy.bind(facts, 'a'*64, ACTION_PDK, lvs=dict(facts, extract_sha256='b'*64))

    @unittest.skipUnless(all(os.getenv('PRISM_TEST_TT_'+v) for v in ('ZIP', 'MAGIC', 'SHA256', 'PDK')),
                         'requires the final 4 um DAC, KLayout, Magic and pinned SKY130A')
    def test_real_drc_antenna_and_unexpected_ground_short(self):
        import klayout.db as db
        root = Path(self.enterContext(TemporaryDirectory()))
        magic = Path(os.environ['PRISM_TEST_TT_MAGIC'])
        pdk = Path(os.environ['PRISM_TEST_TT_PDK'])
        _, files = reference(Path(os.environ['PRISM_TEST_TT_ZIP']), os.environ['PRISM_TEST_TT_SHA256'])
        original = files['tt_submission/'+TOP+'.gds']
        self.assertEqual(sha256(original).hexdigest(), 'a09953c5aa1d34c783386739718fd551506e4a46a808707be54d14a32826086d')
        (root/'input.gds').write_bytes(original)
        good = measure(root/'baseline', magic, pdk, ACTION_PDK, original)
        self.assertEqual(good['driver_n_um'], 4)
        for case in ('antenna', 'DRC', 'short'):
            dbi = db.Layout()
            dbi.read(str(root/'input.gds'))
            tile = dbi.top_cell()
            if case == 'short':
                # Bridge uio_in[7] to the otherwise valid ground alias uo_out[0].
                tile.shapes(dbi.layer(71, 20)).insert(db.Box(94150, 225070, 97210, 225450))
            elif case == 'DRC':
                tile.shapes(dbi.layer(68, 20)).insert(db.Box(120000, 215000, 120010, 215010))
            else:
                # Add a long single-ended metal2 path to D0 without changing the device graph.
                wire = tile.shapes(dbi.layer(69, 20))
                wire.insert(db.Box(124975, 204000, 125225, 205250))
                for i in range(24):
                    y = 205000+i*750
                    wire.insert(db.Box(124975, y, 152500, y+250))
                    if i < 23:
                        x = 124975 if i % 2 else 152250
                        wire.insert(db.Box(x, y, x+250, y+1000))
            target = root/(case+'.gds')
            dbi.write(str(target))
            folder = root/case
            with self.assertRaisesRegex(ValueError, case):
                measure(folder, magic, pdk, ACTION_PDK, target.read_bytes())
            same = (folder/'extract.spice').read_bytes() == (root/'baseline/extract.spice').read_bytes()
            self.assertEqual(same, case != 'short')
            feedback = (folder/'antenna.txt').read_bytes()
            if case == 'antenna':
                self.assertIn(b'Antenna error at plane metal2', feedback)
            else:
                self.assertFalse(feedback)
        self.assertEqual((root/'input.gds').read_bytes(), original)
