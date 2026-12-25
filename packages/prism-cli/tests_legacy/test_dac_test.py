"""Isolated test collateral. Synthetic ports are used only for unit tests."""
import csv
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from adapters import tt_ports
from adapters.undine import dac
from prism_core import dac_test
from prism_core.canonical import canonical, digest
from prism_runtime import tt_inspect, tt_test
from prism_runtime.dac_tile import benches
from prism_runtime.documents import file_hashes, load_json, parse_json
from prism_runtime.tt_archive import pack
from prism_runtime.undine_phase0 import inputs

TOP = 'tt_um_eleva4890_dac4'
SUCCESS = 'SAT proof finished - no model found: SUCCESS!'


def proof(files):
    ports = {}
    first = 2
    for name in ('VGND', 'VDPWR', 'ena', 'clk', 'rst_n', 'ui_in', 'uio_in', 'ua'):
        width = 8 if name in ('ui_in', 'uio_in', 'ua') else 1
        ports[name] = {'direction': 'inout' if name == 'ua' else 'input', 'bits': list(range(first, first+width))}
        first += width
    for key in ('uo_out', 'uio_out', 'uio_oe'):
        ports[key] = {'direction': 'output', 'bits': ['0']*8}
    return {'test_sha256': files['test'], 'verilog_sha256': files['verilog'], 'top': TOP, 'creator': 'Yosys 0.63',
            'cells': {}, 'proofs': [SUCCESS], 'ports': ports}


class DACTests(unittest.TestCase):
    def setUp(self):
        protected = inputs(dac)
        self.spec = parse_json(protected['governance/contract.json'])
        self.files = {key: digest(key) for key in ('gds', 'oas', 'lef', 'info', 'docs')}
        self.files['verilog'] = sha256(protected['src/project.v']).hexdigest()
        self.data = tt_test.kit(self.spec, self.files)
        self.files['test'] = sha256(self.data).hexdigest()

    def test_all_decks_match_frozen_cases_and_board_worksheet(self):
        with ZipFile(BytesIO(self.data)) as z:
            items = {key: z.read(key) for key in z.namelist()}
        self.assertEqual(pack(items), self.data)
        self.assertEqual(len(items), 32)
        raw = items.pop('manifest.json')
        manifest = parse_json(raw)
        self.assertEqual(canonical(manifest), raw)
        self.assertEqual(manifest['entries'], file_hashes(items))
        self.assertEqual(manifest['contract_sha256'], digest(self.spec))
        self.assertEqual(manifest['inputs'], {k: v for k, v in self.files.items() if k != 'test'})
        expected = benches(self.spec)
        self.assertEqual(len(expected), 27)
        self.assertEqual(len(manifest['cases']), 27)
        for i, (entry, bench) in enumerate(zip(manifest['cases'], expected), 1):
            self.assertEqual(entry, {'case': bench['case'], 'path': f'analog/{i:02d}.spice'})
            deck = items[entry['path']]
            self.assertEqual(sha256(deck).hexdigest(), bench['tb_sha256'])
            self.assertIn(b'.include rc.spice\n', deck)
            self.assertEqual(deck.count(b'@SKY@'), 1)
            self.assertIn(b' '+TOP.encode()+b'\n', deck)
        board = list(csv.DictReader(items['board.csv'].decode('ascii').splitlines()))
        self.assertEqual([int(row['code']) for row in board], [0, 8, 15, *range(16)])
        for index, row in enumerate(board, 1):
            code = int(row['code'])
            self.assertEqual(int(row['step']), index)
            self.assertEqual(row['ui3_ui2_ui1_ui0'], f'{code:04b}')
            self.assertEqual(int(row['ideal_uv']), code*112500)
            self.assertEqual(row['min_wait_us'], '1000')
            self.assertEqual(row['reading_uv'], '')

    def test_exact_regeneration_even_when_rehashed(self):
        tt_test.verify_kit(self.data, self.spec, self.files)
        for name in self.files:
            changed = {**self.files, name: digest('another candidate')}
            with self.subTest(name=name), self.assertRaises(ValueError):
                tt_test.verify_kit(self.data, self.spec, changed)
        with ZipFile(BytesIO(self.data)) as z:
            original = {k: z.read(k) for k in z.namelist()}
        for key in original:
            altered = pack({**original, key: original[key]+b' '})
            with self.subTest(entry=key), self.assertRaises(ValueError):
                tt_test.verify_kit(altered, self.spec, dict(self.files, test=sha256(altered).hexdigest()))
        for data in (None, b'', bytearray(self.data)):
            with self.assertRaises(ValueError):
                tt_test.verify_kit(data, self.spec, self.files)
        with self.assertRaises(ValueError):
            tt_test.verify_kit(self.data, dict(self.spec, reference_only=False), self.files)
        self.spec['interface']['top'] += '\nwrite_json elsewhere'
        with self.assertRaisesRegex(ValueError, 'recipe'):
            tt_test.kit(self.spec, self.files)

    def test_width_direction_aliasing_constants_and_binding(self):
        good = proof(self.files)
        self.assertEqual(dac_test.interface(good, self.spec, self.files)['grounded_bits'], 24)
        for change in (lambda p: p.pop('VGND'), lambda p: p['ua'].update(direction='input'),
                       lambda p: p['ua'].update(bits=['0']*8), lambda p: p['ui_in'].update(offset=1),
                       lambda p: p['uio_out']['bits'].pop(), lambda p: p['uio_oe'].update(upto=1),
                       lambda p: p['uo_out'].update(bits=[0]*8), lambda p: p['rst_n'].update(bits=[True]),
                       lambda p: p['clk'].update(bits=p['ena']['bits']), lambda p: p['ua'].update(bits=[7]*8)):
            row = proof(self.files)
            change(row['ports'])
            with self.assertRaises(ValueError):
                dac_test.interface(row, self.spec, self.files)
        for bad in ({'cells': {'extra': {}}}, {'proofs': []}, {'proofs': [SUCCESS]*2}, {'proofs': ['PASS']},
                    {'creator': ''}, {'top': 'wrong'}, {'test_sha256': digest('different')},
                    {'verilog_sha256': digest('different')}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dac_test.interface({**good, **bad}, self.spec, self.files)

    @unittest.skipUnless(os.environ.get('PRISM_TEST_TT_YOSYS') == '1', 'requires isolated yowasp-yosys')
    def test_real_yosys_and_mutations(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        env = {'HOME': str(root), 'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8'}
        data, row = tt_inspect.port_test(root/'original', env, self.spec, self.files)
        self.assertEqual(data, self.data)
        self.assertEqual(dac_test.interface(row, self.spec, self.files)['grounded_bits'], 24)
        folder = root/'mutations'
        folder.mkdir()
        digital = tt_test.digital_files(self.spec)
        tt_inspect.stage(folder, digital)
        env['YOWASP_MOUNT'] = '/='+str(folder)
        for old, new, sat in ((b"uo_out = 8'b0", b"uo_out = 8'b1", False),
                              (b"uio_oe = 8'b0", b"uio_oe = ui_in", False),
                              (b'inout ', b'input ', True), (b'[7:0] ua', b'[0:7] ua', True),
                              (b'endmodule', b"assign ua = 8'b0;\nendmodule", True)):
            with self.subTest(new=new):
                changed = digital['project.v'].replace(old, new)
                self.assertNotEqual(changed, digital['project.v'])
                (folder/'project.v').write_bytes(changed)
                argv = ['yowasp-yosys', '-Q', '-T', '-s', 'ports.ys']
                if not sat:
                    with self.assertRaisesRegex(ValueError, 'failed'):
                        tt_inspect.command('proof', argv, folder, env)
                    continue
                log = tt_inspect.command('proof', argv, folder, env)
                observed = tt_ports.observe(log, load_json(folder/'ports.json'), TOP)
                self.assertEqual(observed['proofs'], [SUCCESS])
                with self.assertRaises(ValueError):
                    dac_test.interface(row | observed, self.spec, self.files)
