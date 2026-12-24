"""The second LVS path must fail on real device or pin changes before it can be packaged."""
from hashlib import sha256
from io import BytesIO
import os
import struct
from pathlib import Path
import unittest
from zipfile import ZipFile

from adapters.undine import dac
from examples import dac_top as top, dac_tile as tile
from prism_runtime import dac_lvs as lvs
from examples.dac_candidates import plan
from adapters.undine.sky130 import environment, fixed_dates, run_tool
from prism_core.canonical import canonical
from prism_core.dac_lvs import NFET, PFET, SETUP, TOP, UNIT, interface, verify_flat, verify_reduction
from prism_runtime.dac_lvs import bench_files, drawings, inspection, verify
from prism_runtime.tt_archive import pack
from test_dac_diagnostics import sample
from prism_runtime.documents import load_json, parse_json


def fixture(width):
    rows = ['** DAC4 flat netlist', '*.PININFO VSS:B D0:I VDD:B D1:I D2:I D3:I UA0:O']
    rows.extend(['*.PININFO D:I Y:O VDD:B VSS:B']*4)
    rows.extend(s+' nf=1 m=1' if s.startswith('XM') else s
                for s in top.reference(width).splitlines() if s.startswith('X'))
    return '\n'.join([*rows, '.end', ''])


def simulated_views(width, cell):
    """Small deterministic unit-test netlists. No EDA run, physical mask or measurement."""
    active, unused = interface(cell != 'dac4')
    pins = [*active, *sorted(unused)]
    ports = ' '.join(pins)
    text = fixture(width).lower()
    dev = [line.split() for line in text.splitlines() if line.startswith('x')]
    header = [p+(':b' if p.startswith('ua[') or p in ('vdpwr', 'vgnd') else ':i') for p in pins]
    flat = [f'** {cell} flat netlist', text.splitlines()[1] if cell == 'dac4' else '*.pininfo '+' '.join(header)]
    ref = []
    if cell != 'dac4':
        flat += [text.splitlines()[1]]
        ref += [f'.subckt {cell} {ports}', 'xcore '+' '.join(active)+' dac4', '.ends']
    ref += ['.subckt dac4 d0 d1 d2 d3 ua0 vdd vss', *(' '.join(r) for r in dev if r[0].startswith('xr')),
            *(f'xbit{i} d{i} drv{i} vdd vss drv' for i in range(4)), '.ends', '.subckt drv d y vdd vss']
    ref.extend(' '.join({'d0': 'd', 'drv0': 'y'}.get(v, v) for v in row)
               for row in dev if row[0].startswith('xm') and row[0].endswith('0'))
    ref += ['.ends', '.end']
    mapping = dict(zip(interface(False)[0], active, strict=True))
    flat += ['*.pininfo d:i y:o vdd:b vss:b']*4
    magic = [f'.subckt {cell} {ports}']
    for card in dev:
        row = [mapping.get(v, v) for v in card]
        flat.append(' '.join(row))
        magic.append(' '.join(row[:-2]) + (' ad=1 as=1 pd=1 ps=1' if row[0].startswith('xm') else ''))
    log = []
    for k in (PFET, NFET, UNIT):
        log += [f'Circuit 1 cell {k} and Circuit 2 cell {k} are black boxes.']
        log += [f'Warning: Equate pins:  cell {k} is a placeholder, treated as a black box.']*2
    header = f'Circuit 1: {cell}|Circuit 2: {cell}'
    counts = [f'{UNIT} (13->8)', f'{PFET} (8)', f'{NFET} (8)', 'Number of devices: 24', 'Number of nets: 18']
    log += ['Subcircuit summary:', header, *(k+'|'+k for k in counts), 'Netlists match uniquely.',
            'Subcircuit pins:', header, *(p+'|'+p for p in pins), 'Cell pin lists are equivalent.',
            f'Device classes {cell} and {cell} are equivalent.', 'Final result: Circuits match uniquely.', '.']
    return {cell+'/'+name: '\n'.join(lines).encode() for name, lines in
            [('ref.spice', ref), ('flat.spice', flat+['.end']), ('extract.spice', magic+['.ends']), ('netgen.lvs', log)]}


def simulated_evidence(build, width=4, gds=b'isolated gds'):
    files = drawings(width) | bench_files(width)
    for cell in ('dac4', TOP):
        files.update(simulated_views(width, cell))
        files[cell+'/probe.gds'] = b'isolated core' if cell == 'dac4' else gds
    values = sample({'schema': 'test'})['metrics']
    report = inspection(files, build, width, 1900, values, load_json(dac.VIEWS/'undine.lock'), SETUP)
    return pack({**files, 'inspection.json': canonical(report)})


def inspect_archive(archive, build, gds=b'isolated gds'):
    return verify(archive, sha256(archive).hexdigest(), build, sha256(gds).hexdigest())


class IndependentLVSTests(unittest.TestCase):
    def test_offline_replay_binds_two_masks_width_lock_and_every_member(self):
        build, probes, _ = plan()
        for width in (2, 4):
            archive = simulated_evidence(build, width)
            audit = inspect_archive(archive, build)
            self.assertEqual(audit['driver_n_um'], width)
            self.assertEqual(audit['lock_sha256'], probes[width]['undine_lock_hash'])
            self.assertEqual(audit['archive_sha256'], sha256(archive).hexdigest())
            with self.assertRaisesRegex(ValueError, 'unbound'):
                inspect_archive(archive, build, b'another tile')
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                verify(archive, sha256(b'foreign').hexdigest(), build, audit['gds_sha256'])
            for bad in (None, bytearray(archive), b'', archive+b' ', b'not a ZIP'):
                with self.assertRaises(ValueError):
                    verify(bad, audit['archive_sha256'], build, audit['gds_sha256'])

    def test_repacked_lvs_cannot_substitute_a_view_or_hide_a_netgen_failure(self):
        build = plan()[0]
        with ZipFile(BytesIO(simulated_evidence(build))) as z:
            original = {k: z.read(k) for k in z.namelist()}
        for name, old, new in (
                ('drv.sch', b'nfet', b'pfet'), ('bench.rc', b'\n', b' \n'),
                ('tb_dac4.sch', b'Vin1', b'Vin0'),
                (TOP+'/ref.spice', b'xcore ui_in[0]', b'xcore ui_in[1]'),
                ('dac4/ref.spice', b'xbit0 d0', b'xbit0 d3'),
                ('dac4/ref.spice', b'w=8', b'w=9'),
                (TOP+'/flat.spice', b'ui_in[0]:i', b'ui_in[0]:o'),
                ('dac4/flat.spice', b'ua0:o', b'ua0:i'),
                ('dac4/ref.spice', b'.ends\n.end', b'.ends\n.end\nXextra'),
                ('dac4/extract.spice', b'w=4', b'w=2'),
                (TOP+'/flat.spice', b'w=8', b'w=7'),
                ('dac4/netgen.lvs', b'24', b'25'),
                ('dac4/netgen.lvs', b'd1|d1', b'd1|d2'),
                (TOP+'/netgen.lvs', b'ua[0]|ua[0]', b'ua[1]|ua[1]'),
                (TOP+'/netgen.lvs', b'Final result:', b'Property errors were found.\nFinal result:'),
                (TOP+'/netgen.lvs', b'Final result:', b'Final result:\nFinal result:'),
                (TOP+'/netgen.lvs', b'Circuits match uniquely.', b'Circuits differ.')):
            with self.subTest(name=name, change=new):
                files = dict(original)
                files[name] = files[name].replace(old, new, 1)
                self.assertNotEqual(files[name], original[name])
                report = parse_json(files['inspection.json'])
                report['files'][name] = sha256(files[name]).hexdigest()
                files['inspection.json'] = canonical(report)
                with self.assertRaises(ValueError):
                    inspect_archive(pack(files), build)
        for bad in ({**original, 'evil.rc': b'x'}, {k: v for k, v in original.items() if k != 'drv.sym'}):
            with self.assertRaises(ValueError):
                inspect_archive(pack(bad), build)

    def test_recomputed_inspection_cannot_report_invented_facts(self):
        build = plan()[0]
        with ZipFile(BytesIO(simulated_evidence(build))) as z:
            files = {k: z.read(k) for k in z.namelist()}
        for field, value in (('can_tapeout', True), ('can_promote', True), ('driver_n_um', True),
                             ('tools', {}), ('pins', 52), ('pdk', '1'*40), ('netgen_setup_sha256', '1'*64),
                             ('nominal_test.waveform_points', 1800), ('nominal_test.screen.metrics.max_error_uv', -1),
                             ('cells.dac4.property_errors', False), ('cells.dac4.unreduced.devices', 28)):
            with self.subTest(field=field):
                report = cursor = parse_json(files['inspection.json'])
                *parts, name = field.split('.')
                for key in parts:
                    cursor = cursor[key]
                cursor[name] = value
                with self.assertRaises(ValueError):
                    inspect_archive(pack({**files, 'inspection.json': canonical(report)}), build)

    def test_only_gds_date_fields_are_normalized_before_checks(self):
        def stream(t):
            library = struct.pack('>HH12H', 28, 0x0102, *([t]*12))
            structure = struct.pack('>HH12H', 28, 0x0502, *([t]*12))
            return library+b'\x00\x06\x02\x06AA'+structure+b'\x00\x04\x07\x00\x00\x04\x04\x00'
        normal = fixed_dates(stream(1))
        self.assertEqual(normal, fixed_dates(stream(59)))
        self.assertEqual(normal, fixed_dates(normal))
        self.assertNotEqual(normal, fixed_dates(stream(1).replace(b'AA', b'BB')))
        for invalid in (b'', normal[:-1], normal+normal, normal[28:], b'\x00\x00\x05\x02', normal[:-4]):
            with self.assertRaises(ValueError):
                fixed_dates(invalid)

    def test_hierarchy_and_two_widths(self):
        full, small = lvs.drawings(4), lvs.drawings(2)
        self.assertEqual([k for k in full if full[k] != small[k]], ['drv.sch'])
        self.assertEqual(full['dac4.sch'].count(b'res_high_po_1p41.sym'), 13)
        self.assertEqual(full['dac4.sch'].count(b'{drv.sym}'), 4)
        self.assertEqual(full[lvs.TOP+'.sch'].count(b'{dac4.sym}'), 1)
        for name, data in full.items():
            if name.endswith('.sch'):
                self.assertNotIn(b'code_shown', data)
                self.assertNotIn(b'spice_ignore', data)
        for width in (2, 4):
            result = verify_flat(fixture(width), 'dac4', width, 'xschem')
            self.assertEqual(result, {'devices': 29, 'active_nets': 23, 'terminals': 7, 'unused': []})
            with self.assertRaises(ValueError):
                verify_flat(fixture(width), 'dac4', 6-width, 'xschem')
        for bad in (None, True, 2.0, 0, 3, 6):
            with self.assertRaises(ValueError):
                lvs.drawings(bad)

    def test_unreduced_ladder_body_multiplicity_and_bit_order(self):
        original = fixture(4)
        for old, new in (
            ('L=40', 'L=40.01'), ('nf=1', 'nf=2'), ('mult=1', 'mult=2'), ('L=40', 'L=40 L=40'),
            ('W=8', 'W=7.999'), ('VDD VDD', 'VDD VSS'), ('D0 VDD', 'D1 VDD'),
            ('tap1 tap0', 'tap1 tap2'), ('term VSS', 'term D0'), ('d0:i', 'd0:i d0:i'),
            ('sky130_fd_pr__pfet_01v8', 'drv'), ('XRa0', 'XRa1'), ('.end', 'Rextra D0 D1 100\n.end'),
            ('*.PININFO D:I', '*.PININFO D:O'),
        ):
            with self.subTest(change=new):
                changed = original.lower().replace(old.lower(), new.lower(), 1)
                self.assertNotEqual(original.lower(), changed)
                with self.assertRaises(ValueError):
                    verify_flat(changed, 'dac4', 4, 'xschem')
        # A permutation preserves model counts, dimensions and the number of distinct nets.
        swapped = original.replace(' D0 ', ' tmp ').replace(' D1 ', ' D0 ').replace(' tmp ', ' D1 ')
        with self.assertRaisesRegex(ValueError, 'ladder'):
            verify_flat(swapped, 'dac4', 4, 'xschem')
        self.assertEqual(verify_flat(original.replace('bar0', 'n_119'), 'dac4', 4, 'xschem')['devices'], 29)

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1' and os.getenv('PRISM_TEST_DEF'),
                         'requires the locked SKY130A tools and reference DEF')
    def test_real_hierarchical_lvs_and_negative_property_control(self):
        template = Path(os.environ['PRISM_TEST_DEF']).read_bytes()
        build, probes, _ = plan()
        for width in (2, 4):
            with environment(probes[width]) as (root, pdk, env, lock):
                nominal = load_json(root/'DacSample.json')['metrics']
                folder = root/str(width)
                folder.mkdir()
                layout = tile.tile_inputs(width, template)
                core, _, _ = top.build_gds(folder, pdk, env, width, top.geometry(width), top.reference(width))
                (folder/'tile').mkdir()
                mask, readback = tile.render(folder/'tile', env, layout, core)
                base = folder/'check'
                report, data = lvs.check_masks(base, pdk, env, width, core, mask, readback, lock, build, nominal)
                self.assertEqual(report['nominal_test']['measurement'], nominal)
                self.assertEqual(report['nominal_test']['screen']['result'], 'Pass')
                with ZipFile(BytesIO(data)) as archive:
                    brief = parse_json(archive.read('inspection.json'))
                    self.assertEqual(brief, {k: v for k, v in report.items() if k != 'archive_sha256'})
                    self.assertEqual(archive.read(lvs.TOP+'/probe.gds'), mask)
                    self.assertEqual(archive.read('dac4/probe.gds'), core)
                    for name, pin in brief['files'].items():
                        self.assertEqual(sha256(archive.read(name)).hexdigest(), pin)
                for cell in ('dac4', lvs.TOP):
                    item = report['cells'][cell]
                    self.assertEqual(item['property_errors'], 0)
                    self.assertEqual(item['unreduced']['terminals'], 7 if cell == 'dac4' else 29)
                    self.assertEqual(item['unreduced']['devices'], 29)
                    self.assertEqual(item['reduced']['devices'], 24)
                    result = (base/cell/'extract.spice.lvs').read_text()
                    for bad in ('Unexpected black box.\n'+result, result.replace('(13->8)', '(12->8)', 1)):
                        with self.assertRaises(ValueError):
                            verify_reduction(bad, cell)
                with self.assertRaises(ValueError):
                    lvs.check_masks(folder/'bad', pdk, env, width, core, mask+b'changed', readback, lock, build, nominal)
                # Deliberately change just the copied NMOS symbol. Also require Netgen itself
                # to reject it even if the pre-reduction check were absent.
                target = base/lvs.TOP
                driver = target/'drv.sch'
                line, = [row for row in driver.read_bytes().splitlines() if b'name=Mn1 ' in row]
                changed = line.replace(f'W={width} nf'.encode(), b'W=3 nf')
                self.assertNotEqual(line, changed)
                driver.write_bytes(driver.read_bytes().replace(line, changed))
                _, flat = lvs.netlist(target, env, lvs.TOP)
                with self.assertRaisesRegex(ValueError, 'channel width'):
                    verify_flat(flat.decode(), lvs.TOP, width, 'xschem')
                run_tool(target, env, ['netgen', '-batch', 'lvs', 'ref.spice '+lvs.TOP, 'extract.spice '+lvs.TOP,
                                       str(pdk/'libs.tech/netgen/sky130A_setup.tcl'), 'changed.lvs'])
                self.assertIn('Property errors were found.', (target/'changed.lvs').read_text())
