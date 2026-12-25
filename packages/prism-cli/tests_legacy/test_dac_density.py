"""Reference density evidence has a tile scope, even for two agreeing streams."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from prism_core import dac_density as density
from prism_runtime import tt_density


def sample(mask):
    layers = ('li1', 'm1', 'm2', 'm3', 'm4', 'm5')
    return {'top': 'test', 'die_nm': [1000, 1000], 'stream_sha256': mask, 'deck_sha256': density.DECK_SHA256,
            'occupied_nm2': dict.fromkeys(layers, 0), 'clear_fraction': dict.fromkeys(layers, '1.0')}


class DensityTests(unittest.TestCase):
    def setUp(self):
        self.mask = 'a'*64
        self.facts = sample(self.mask)

    def check(self):
        return density.assess(self.facts, 'test', [1000, 1000], self.mask)

    def test_thresholds_include_equality_but_refuse_one_square_nanometre_more(self):
        for k in self.facts['occupied_nm2']:
            with self.subTest(layer=k):
                self.facts = sample(self.mask)
                self.facts['occupied_nm2'][k] = 760000 if k == 'm5' else 600000
                self.facts['clear_fraction'][k] = '0.24' if k == 'm5' else '0.4'
                result = self.check()
                self.assertEqual(result['density'], 'Incomplete')
                self.assertEqual(result['limiting_layer'], k)
                self.assertEqual(result['layers'][k]['remaining_nm2'], 0)
                self.facts['occupied_nm2'][k] += 1
                self.facts['clear_fraction'][k] = '0.239999' if k == 'm5' else '0.399999'
                with self.assertRaisesRegex(ValueError, 'violated'):
                    self.check()

    def test_exact_union_and_decimal_must_agree_even_with_no_violations(self):
        self.facts['occupied_nm2']['m4'] = 1
        for text in ('1.0', '0.9999995', '0.9999985', '0.99', '0.999999e0', 'NaN', '-0', 0.999999, True):
            self.facts['clear_fraction']['m4'] = text
            with self.subTest(fraction=text), self.assertRaises(ValueError):
                self.check()
        self.facts['clear_fraction']['m4'] = '0.9999990000000001'
        self.assertEqual(self.check()['layers']['m4']['clear_nm2'], 999999)
        for value in (-1, 1000001, 1.0, True):
            self.facts['occupied_nm2']['m4'] = value
            with self.assertRaises(ValueError):
                self.check()
        self.facts = sample(self.mask)
        self.facts['die_nm'] = [101, 101]
        self.assertEqual(density.assess(self.facts, 'test', [101, 101], self.mask)['layers']['m1']['required_clear_nm2'], 4081)

    def test_logged_precision_at_half_a_square_nanometre_and_at_the_limit(self):
        self.facts['occupied_nm2']['li1'] = 600000
        fractions = self.facts['clear_fraction']
        for text in ('0.399999999999999999999999', '0.4000005', '0.400000500000000000000001'):
            fractions['li1'] = text
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.check()
        fractions['li1'] = '0.400000499999999999999999'
        fractions['m1'] = '1'
        self.assertEqual(self.check()['layers']['li1']['remaining_nm2'], 0)

    def test_no_foreign_partial_or_self_graded_inputs(self):
        for key, value in [('die_nm', [1000, 1001]), ('top', 'other'), ('stream_sha256', 'b'*64),
                           ('deck_sha256', 'c'*64), ('density', 'Pass'), ('die_nm', [1000.0, 1000])]:
            self.facts = {**sample(self.mask), key: value}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check()
        for key in ('occupied_nm2', 'clear_fraction'):
            self.facts = sample(self.mask)
            del self.facts[key]['li1']
            with self.assertRaises(ValueError):
                self.check()
            self.facts[key]['m6'] = 0
            with self.assertRaises(ValueError):
                self.check()

    def test_streams_must_match_by_mask_and_margin(self):
        streams = {k: {'sha256': v*64, 'clear_area': sample(v*64)} for k, v in [('gds', 'a'), ('oas', 'b')]}
        self.assertEqual(density.compare(streams, 'test', [1000, 1000]), self.check())
        other = streams['oas']['clear_area']
        other['occupied_nm2']['m1'] = 1
        other['clear_fraction']['m1'] = '0.999999'
        with self.assertRaisesRegex(ValueError, 'density differ'):
            density.compare(streams, 'test', [1000, 1000])
        streams['oas'] = deepcopy(streams['gds'])
        with self.assertRaisesRegex(ValueError, 'duplicated'):
            density.compare(streams, 'test', [1000, 1000])
        streams['oas']['sha256'] = 'b'*64
        with self.assertRaisesRegex(ValueError, 'density inputs'):
            density.compare(streams, 'test', [1000, 1000])

        del streams['oas']['clear_area']
        with self.assertRaisesRegex(ValueError, 'missing'):
            density.compare(streams, 'test', [1000, 1000])

    def test_xml_and_log_are_required_with_exact_coverage(self):
        xml = ('<report-database><description>Density Checks</description><top-cell>test</top-cell>'
               '<items/></report-database>')
        log = '\n'.join(f'{k}_ca_density is 1.0' for k in self.facts['occupied_nm2'])
        self.assertEqual(tt_density.clear_fractions(log, xml, 'test'), self.facts['clear_fraction'])
        for mutated in ('', xml.replace('test', 'other'), xml.replace('<items/>', '<items><item/></items>'),
                        xml.replace('<items/>', ''), xml.replace('<items/>', '<items/><items/>')):
            with self.assertRaises(ValueError):
                tt_density.clear_fractions(log, mutated, 'test')
        for extra in ('li1_ca_density is 1.0', 'm6_ca_density is 0.9', 'm3_ca_density is 0.8 ignore'):
            with self.assertRaises(ValueError):
                tt_density.clear_fractions(log+'\n'+extra, xml, 'test')
        self.facts['clear_fraction'] = tt_density.clear_fractions(log.split('\n', 1)[1], xml, 'test')
        with self.assertRaises(ValueError):
            self.check()

    def test_unknown_deck_is_rejected_before_klayout(self):
        with TemporaryDirectory() as temp, patch.object(tt_density.subprocess, 'run') as run:
            root = Path(temp)
            path = root/tt_density.DECK
            path.parent.mkdir(parents=True)
            path.write_bytes(b'wrong')
            with self.assertRaisesRegex(ValueError, 'density deck'):
                tt_density.measure(root/'out', root, {}, 'test', 'gds', b'tile')
            run.assert_not_called()
            self.assertFalse((root/'out').exists())

    @unittest.skipUnless(os.getenv('PRISM_TEST_TT_DENSITY'), 'requires SKY130A and KLayout CLI and Python bindings')
    def test_actual_deck_overlap_fill_nonmetal_boundaries_and_both_formats(self):
        import klayout.db as db
        pdk = Path(os.environ['PRISM_TEST_TT_DENSITY'])
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            layout = db.Layout()
            layout.dbu = 0.001
            cell = layout.create_cell('test')
            die = db.Box(0, 0, 10000, 10000)

            def insert(layer, purpose, box):
                cell.shapes(layout.layer(layer, purpose)).insert(box)

            def observe(name, kind):
                path = folder/(name+'.'+kind)
                layout.write(str(path))
                facts = tt_density.measure(folder/name, pdk, os.environ, 'test', kind, path.read_bytes())
                return density.assess(facts, 'test', [10000, 10000], sha256(path.read_bytes()).hexdigest())

            insert(235, 4, die)
            for i, fill in enumerate((56, 36, 41, 34, 51, 59)):
                insert(67+i, 20, db.Box(0, 0, 3000, 10000))
                insert(67+i, 16, db.Box(2000, 0, 4000, 10000))
                insert(fill, 28, db.Box(3000, 0, 6000, 10000))
                for purpose in (5, 10, 44):
                    insert(67+i, purpose, die)
            result = observe('layout', 'gds')
            self.assertEqual(observe('copy', 'oas'), result)
            for layer in result['layers'].values():
                self.assertEqual(layer['occupied_nm2'], 60000000)
            for i, unit in enumerate((0.0009999, 0.0010001, 0.002)):
                layout.dbu = unit
                with self.assertRaisesRegex(ValueError, 'OASIS unit'):
                    observe(f'unit{i}', 'oas')
                with self.assertRaisesRegex(ValueError, 'KLayout density'):
                    observe(f'wrong{i}', 'gds')
            layout.dbu = 0.001
            insert(68, 20, db.Box(6000, 0, 6001, 1))
            with self.assertRaisesRegex(ValueError, 'clear-area check'):
                observe('over', 'gds')
            with self.assertRaisesRegex(ValueError, 'clear-area check'):
                observe('overcopy', 'oas')
            cell.shapes(layout.layer(235, 4)).clear()
            insert(235, 4, db.Box(0, 0, 9999, 10000))
            with self.assertRaisesRegex(ValueError, 'KLayout density'):
                observe('footprint', 'oas')
