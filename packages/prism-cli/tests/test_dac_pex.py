"""No gate claims: distinguish fresh extraction drift from a frozen-deck replay."""
from copy import deepcopy
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import dac_tile as tile, dac_top as top
from prism_core.dac_pex import compare_networks, compare_replay, flat_gds_content


def stream(date, body=b''):
    return b''.join(pack('>HH', len(value)+4, tag)+value for tag, value in (
        (2, bytes(2)), (0x102, date), (0x206, b'dac4'), (0x305, bytes(16)),
        (0x502, date), (0x606, b'dac4'), (0x1906, body), (0x700, b''), (0x400, b'')))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.build, _, _ = top.plan()
        self.gds = stream(bytes(24))
        self.deck = (b'.subckt dac4 A B VSS\nX0 A B VSS device l=40\nR0 A n 1\nR1 n B 2\n'
                     b'C0 A VSS 1f\nC1 n VSS 2f\n.ends\n')
        codes = [*range(16), 0, 15]
        self.record = {'samples': [{'code': c, 'us': 50*i+t, 'out_uv': c*112500, 'idd_na': 100}
                                   for i, c in enumerate(codes) for t in (40, 48)],
                       'meas_uv': [c*112500 for c in codes], 'path_abs_peak_na': 10, 'supply_abs_peak_na': 101}

    def compare(self, deck=None, record=None, frozen=None, rebuilt=None):
        first = self.deck, self.record
        second = (deck if deck is not None else self.deck, record if record is not None else self.record)
        return compare_replay(self.build, ['A', 'B', 'VSS'], [first, second], frozen or first,
                              original_gds=self.gds, rebuilt_gds=self.gds if rebuilt is None else rebuilt)

    def test_gds_regeneration_masks_only_two_fixed_size_date_records(self):
        other = stream(b'\x01'*24)
        report = self.compare(rebuilt=other)
        self.assertTrue(report['consistent'])
        self.assertFalse(report['regeneration']['byte_identical'])
        for changed in (other.replace(b'dac4', b'dac5'), stream(bytes(24), b'\x00\x1c\x01\x02'+bytes(24))):
            drift = self.compare(rebuilt=changed)
            self.assertFalse(drift['matches']['gds_records'])
            self.assertFalse(drift['consistent'])
        for malformed in (b'', self.gds[:5], stream(bytes(22)), stream(bytes(26)), self.gds[6:]):
            with self.assertRaises(ValueError):
                flat_gds_content(malformed)

    def test_order_identifiers_and_passive_direction_are_only_presentation(self):
        result = self.compare()
        self.assertTrue(result['consistent'])
        self.assertTrue(all(result['matches'].values()))
        changed = self.deck.replace(b'R0 A n 1\nR1 n B 2', b'R7 B n 2\nR2 n A 1').replace(b'X0', b'X9')
        result = self.compare(changed)
        self.assertFalse(result['consistent'])
        self.assertEqual([k for k, same in result['matches'].items() if not same], ['rc_bytes'])

    def test_preserve_internal_wiring_device_order_values_and_multiplicity(self):
        for deck in (self.deck.replace(b'X0 A B', b'X0 B A'), self.deck.replace(b'l=40', b'l=39.9'),
                     self.deck.replace(b'C1 n', b'C1 B'), self.deck.replace(b' n ', b' m '),
                     self.deck.replace(b'A VSS 1f\nC1 n VSS 2f', b'A VSS 2f\nC1 n VSS 1f')):
            result = self.compare(deck)
            self.assertFalse(result['matches']['rc_cards'])
            self.assertEqual(result['extractions'][1]['values_added'], {})
        changed = self.deck.replace(b'.ends', b'R2 A n 1\n.ends').replace(b'C1 n VSS 2f', b'C1 n VSS 2.00001f')
        added = self.compare(changed)['extractions'][1]
        self.assertEqual(added['values_added'], {'R': 1, 'C': 1})
        self.assertEqual(added['values_removed'], {'C': 1})

    def test_each_observation_and_frozen_deck_are_independently_checked(self):
        for change in ('meas_uv', 'out_uv', 'idd_na', 'supply_abs_peak_na', 'path_abs_peak_na'):
            record = deepcopy(self.record)
            if change == 'meas_uv':
                record[change][1] += 1
            elif change in ('out_uv', 'idd_na'):
                record['samples'][0][change] += 1
            else:
                record[change] += 1
            for frozen in (False, True):
                report = self.compare(frozen=(self.deck, record)) if frozen else self.compare(record=record)
                self.assertFalse(report['consistent'])
                self.assertEqual(report['matches']['frozen_observations'], not frozen)
                self.assertEqual(report['matches']['reextracted_observations'], frozen)
                self.assertTrue(report['matches']['rc_cards'])
        with self.assertRaisesRegex(ValueError, 'frozen'):
            self.compare(frozen=(self.deck+b'\n', self.record))

    def test_reject_partial_unknown_or_malformed_inputs(self):
        for deck in (self.deck.replace(b'R1 ', b'R0 '), self.deck.replace(b'R1 ', b'V1 '),
                     self.deck.replace(b'X0 A B VSS device l=40\n', b''), self.deck.replace(b'C1 n VSS', b'C1 n'),
                     self.deck.replace(b'1f', b'1p'), self.deck.replace(b'A B VSS', b'B A VSS'), b''):
            with self.assertRaises(ValueError):
                self.compare(deck)
        for record in ({**self.record, 'extra': 1}, {**self.record, 'samples': self.record['samples'][:-1]}):
            with self.assertRaises(ValueError):
                self.compare(record=record)
        with self.assertRaises(ValueError):
            compare_replay(self.build, [], [], (self.deck, self.record), original_gds=self.gds, rebuilt_gds=self.gds)
        with patch.object(top, 'environment') as run:
            for count in (True, 2.0, 0, 1, 9):
                with self.assertRaises(ValueError):
                    top.measure_core(4, 'direct', extractions=count)
            run.assert_not_called()

    def test_full_tile_replay_preserves_literals_and_ordered_ports(self):
        ports = ['A', 'B', 'VSS']
        deck = self.deck.replace(b'dac4 A B VSS', b'tile A\n+ B VSS')

        def compare(other):
            return compare_networks(ports, [deck, other], cell='tile')

        self.assertTrue(compare(deck)['consistent'])
        wrapped = compare(deck.replace(b'\n+ ', b' '))
        self.assertEqual(wrapped['matches'], {'rc_bytes': False, 'rc_cards': True})
        self.assertFalse(wrapped['consistent'])
        changed = compare(deck.replace(b'n B 2', b'n B 2.000001'))
        self.assertEqual(changed['extractions'][1]['values_added'], {'R': 1})
        self.assertFalse(changed['matches']['rc_cards'])
        for wrong in (self.deck, deck.replace(b'B VSS', b'VSS B'), deck.replace(b'2f', b'2p')):
            with self.assertRaises(ValueError):
                compare(wrong)
        with self.assertRaises(ValueError):
            compare_networks(ports, [deck], cell='tile')

    def test_tile_replay_requires_clean_distinct_jobs_and_unchanged_masks(self):
        with patch.object(tile, 'environment') as start:
            for count in (True, 2.0, 1, 9):
                with self.assertRaises(ValueError):
                    tile.generate(2, None, None, extractions=count)
            for mode in ('rc', 'nominal', 'pvt'):
                with self.assertRaises(ValueError):
                    tile.generate(2, None, None, extractions=2, **{mode: True})
            start.assert_not_called()
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            layout = dict(name='tile', pins={'B': None, 'A': None})
            deck = self.deck.replace(b'dac4 A B VSS', b'tile A B '+' '.join(top.OBSERVED).encode())

            def extract(work, _pdk, _env, _layout, data, _width):
                work.mkdir()
                (work/'probe.gds').write_bytes(data)
                (work/'rc.spice').write_bytes(deck)
                return deck, {}

            extract(folder/'rc', None, None, layout, self.gds, 2)
            with patch.object(tile, 'extract_tile', side_effect=extract) as run:
                result = tile.repeat_extraction(folder, None, None, layout, self.gds, 2, deck, 3)
                self.assertTrue(result['consistent'])
                self.assertEqual([a.args[0].name for a in run.call_args_list], ['rc-2', 'rc-3'])
            (folder/'rc/probe.gds').write_bytes(b'changed')
            with patch.object(tile, 'extract_tile', return_value=(deck, {})), self.assertRaisesRegex(ValueError, 'changed'):
                tile.repeat_extraction(folder, None, None, layout, self.gds, 2, deck, 2)

    def test_changed_files_stop_before_comparison(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rc = folder/'rc.spice'
            rc.write_bytes(self.deck)
            with patch.object(top, 'transient') as run:
                with self.assertRaisesRegex(ValueError, 'before transient'):
                    top.simulate_rc(folder, None, {}, '', b'other')
                run.assert_not_called()
                run.side_effect = lambda *_: rc.write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, 'during transient'):
                    top.simulate_rc(folder, None, {}, '', self.deck)
            with (patch.object(top, 'run_magic', return_value='Nets extracted: 23 nets\nNets output: 22 nets'),
                  self.assertRaisesRegex(ValueError, 'partial DAC')):
                top.extract_rc(folder/'check', None, {}, b'gds', 'ref', '')
