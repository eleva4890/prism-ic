"""Negative archive and report tests. No network, CI or signing authority."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from adapters.undine import dac
from prism_core import dac_submission as policy
from prism_core.canonical import canonical, digest
from prism_core.dac_density import DECK_SHA256, MIN_CLEAR_PERCENT
from prism_core.hg2 import reference_inventory
from prism_core.dac_submission import ACTION_PDK, CHECKS, PREVIEW_TOOLS, TOOLS, profile, source_paths, validate_comparison
from prism_runtime.documents import parse_json
from prism_runtime.tt_archive import members, pack, reference, submission
from prism_runtime.tt_inspect import checks, recheck_submission
from prism_runtime.tt_assets import pinned_files
from prism_runtime.undine_phase0 import inputs
from test_dac_test import proof
from test_dac_physical import example_mask


def checksum(data):
    return sha256(data).hexdigest()


def geometry(spec):
    return {'same_layout': True, 'same_labels': True, 'same_coverage': True, 'dbu_nm': 1,
            'top': spec['interface']['top'], 'die_nm': list(spec['die_nm']), 'layers': 22, 'labels': 53,
            'klayout_db': '0.30.14', 'shape_counts': [200, 198]}


def stream_sample(spec, files):
    width, height = spec['die_nm']
    total = width*height
    result = {}
    for k in ('gds', 'oas'):
        occupied = {layer: 1_000_000 if layer in ('m1', 'm2', 'm3', 'm4') else 0 for layer in MIN_CLEAR_PERCENT}
        clear = {layer: '0.'+str((total-n)*10**18//total) if n else '1' for layer, n in occupied.items()}
        result[k] = {'checks': list(CHECKS), 'sha256': files[k],
                     'clear_area': {'top': spec['interface']['top'], 'die_nm': list(spec['die_nm']),
                                    'deck_sha256': DECK_SHA256, 'stream_sha256': files[k], 'occupied_nm2': occupied,
                                    'clear_fraction': clear}}
    return {'geometry': geometry(spec), 'inputs': {k: files[k] for k in ('info', 'verilog', 'lef')},
            'streams': result, 'converter_sha256': policy.CONVERTER_SHA256, 'def_sha256': spec['def_sha256'],
            'action_sha': policy.ACTION, 'tools_sha': TOOLS, 'pdk_sha': ACTION_PDK}


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        protected = inputs(dac)
        self.spec = parse_json(protected['governance/contract.json'])
        self.top = profile(self.spec)
        self.reference = self.root/'sources.zip'
        self.files = {k: protected.get(k, k.encode()) for k in source_paths(self.top)}
        self.reference.write_bytes(pack(self.files))
        self.sources = reference(self.reference, checksum(self.reference.read_bytes()))[1]

    def test_reference_inventory_never_closes_the_gate(self):
        sources = {k: checksum(v) for k, v in self.sources.items()}
        prefix = 'tt_submission/' + self.top
        files = {k: sources[path] for k, path in policy.submission_paths(self.top).items() if path in sources}
        files['oas'] = checksum(b'converted')
        example = stream_sample(self.spec, files)
        streams = example['streams']
        report = {'sources': sources, 'precheck': streams, 'tools_commit': TOOLS, 'pdk': ACTION_PDK,
                  'geometry': geometry(self.spec), 'action_recipe': policy.ACTION,
                  'converter_sha256': policy.CONVERTER_SHA256, 'def_sha256': self.spec['def_sha256'],
                  'mask': example_mask(sources[prefix+'.gds'], checksum(b'extraction')),
                  'submission_files': None, 'submission_pins': None, 'lvs_audit': None,
                  'test': proof({'test': checksum(b'kit'), 'verilog': sources[prefix+'.v']})}
        inventory = reference_inventory(self.spec, report)
        self.assertEqual(inventory['precheck_sha256'], digest(example))
        for row in streams.values():
            row.update(xml_sha256=checksum(b'different wall clock'), negative_duration_checks=['Magic DRC'])
        self.assertEqual(reference_inventory(self.spec, report), inventory)
        self.assertEqual(inventory['mask'], report['mask'])
        with self.assertRaisesRegex(ValueError, 'different mask'):
            reference_inventory(self.spec, {**report, 'mask': dict(report['mask'], drc_errors=1)})
        self.assertEqual(inventory['missing_files'], ['license', 'archive'])
        self.assertEqual(len(inventory['open_watchlist']), 6)
        self.assertEqual(inventory['files']['gds'], sources[prefix+'.gds'])
        pins = {'license_sha256': checksum(b'license'), 'artifact_sha256': checksum(b'zip')}
        report.update(submission_files={**sources, prefix+'.oas': streams['oas']['sha256'],
                                        'LICENSE': pins['license_sha256']}, submission_pins=pins)
        bound = reference_inventory(self.spec, report)
        self.assertEqual(bound['missing_files'], [])
        self.assertEqual(bound['test_audit']['digital']['grounded_bits'], 24)
        self.assertIsNone(bound['test_audit']['full_tile'])
        self.assertIn('post_layout_test', bound['blockers'])
        self.assertEqual(inventory['blockers'], bound['blockers'])
        self.assertIn('reference_only', bound['blockers'])
        self.assertIn('independent_ci', bound['blockers'])
        self.assertIn('density', bound['blockers'])
        self.assertEqual(bound['clear_area_audit']['density'], 'Incomplete')
        original = streams['oas']['clear_area']
        streams['oas']['clear_area'] = streams['gds']['clear_area']
        with self.assertRaisesRegex(ValueError, 'density'):
            reference_inventory(self.spec, report)
        streams['oas']['clear_area'] = original
        streams['oas']['sha256'] = checksum(b'swap')
        with self.assertRaises(ValueError):
            reference_inventory(self.spec, report)

    def test_reference_digest_interface_and_shuttle(self):
        for key in ('info.yaml', 'src/project.v', 'docs/info.md'):
            raw = pack({**self.files, key: b'changed'})
            self.reference.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, 'interface'):
                reference(self.reference, checksum(raw))
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            reference(self.reference, 'a'*64)
        with self.assertRaises(ValueError):
            profile({**self.spec, 'reference_only': False})

    def test_bounded_exact_members(self):
        for data in (pack({'../x': b'x'}), pack({'x': b''}), pack({'x': b'x', 'X': b'y'}),
                     pack({'x': b'k'*(2*1024**2+1)}), b'not zip'):
            with self.assertRaises(ValueError):
                members(data, checksum(data), {'x'})
        buf = BytesIO()
        with ZipFile(buf, 'w', ZIP_DEFLATED) as z:
            symlink = ZipInfo('x')
            symlink.external_attr = 0o120777 << 16
            z.writestr(symlink, b'outside')
        with self.assertRaises(ValueError):
            members(buf.getvalue(), checksum(buf.getvalue()), ['x'])
        with ZipFile(buf, 'a') as z, self.assertWarns(UserWarning):
            z.writestr('x', b'second')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            members(buf.getvalue(), checksum(buf.getvalue()), ['x'])

    def test_custom_gds_exact_origin_license_and_source_bytes(self):
        def git(*args):
            return subprocess.check_output(['git', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                                            *args], cwd=self.root).decode().strip()
        git('init', '-q', '--template=')
        git('add', '--', self.reference.name)
        git('commit', '-qm', 'isolated test snapshot')
        head = git('rev-parse', 'HEAD')
        url = 'https://github.com/test/fixture'
        info = {'repo': url, 'app': 'custom_gds action', 'commit': head, 'workflow_url': url+'/actions/runs/42'}
        meta = 'tt_submission/commit_id.json'
        pdk = 'tt_submission/pdk.json'
        files = {**self.sources, meta: canonical(info), pdk: b'{"PDK":"sky130A"}', 'LICENSE': b'fixture only',
                 'tt_submission/'+self.top+'.oas': b'fixture'}
        archive = self.root/'test.zip'

        def check(data, **changes):
            with ZipFile(archive, 'w', ZIP_DEFLATED) as z:
                for name, payload in data.items():
                    z.writestr(name, payload)
            pins = {'repo': 'test/fixture', 'head': head, 'run': 42, 'license_sha256': checksum(files['LICENSE']),
                    'artifact_sha256': checksum(archive.read_bytes()), **changes}
            return submission(archive, pins, self.sources, self.top)

        self.assertEqual(check(files), files)
        for key in self.sources:
            with self.subTest(key=key), self.assertRaises(ValueError):
                check({**files, key: b'changed'})
        for key, value in ((meta, canonical({**info, 'extra': 1})), (meta, b'{"app":"x","app":"y"}'),
                           (pdk, b'{"PDK":"other"}'), ('LICENSE', b'changed'), ('docs/extra.md', b'!')):
            with self.assertRaises(ValueError):
                check({**files, key: value})
        for key, value in (('repo', 'other/fixture'), ('run', True), ('run', 43), ('head', 'a'*40),
                           ('artifact_sha256', 'b'*64), ('license_sha256', 'a'*64)):
            with self.assertRaises(ValueError):
                check(files, **{key: value})

    def test_fresh_success_requires_exact_18(self):
        root = ET.Element('testsuites')
        suite = ET.SubElement(root, 'testsuite', name='Tiny Tapeout Prechecks')
        for name in CHECKS:
            ET.SubElement(suite, 'testcase', name=name, time='0.01')
        data = ET.tostring(root)
        self.assertEqual(checks(data), {'checks': list(CHECKS), 'negative_duration_checks': []})
        for child in ('skipped', 'error', 'failure'):
            node = ET.SubElement(suite[0], child)
            with self.assertRaises(ValueError):
                checks(ET.tostring(root))
            suite[0].remove(node)
        for changed in (data[:-5], data.replace(b'Magic DRC', b'Pin check'), data.replace(b'0.01', b'nan')):
            with self.assertRaises(ValueError):
                checks(changed)
        stepped = data.replace(b'0.01', b'-0.25', 1)
        self.assertEqual(checks(stepped)['negative_duration_checks'], [CHECKS[0]])
        with self.assertRaises(ValueError):
            checks(stepped.replace(b'Magic DRC', b'Pin check'))
        with self.assertRaises(ValueError):
            checks(stepped.replace(b' />', b'><failure/></testcase>', 1))
        malformed = data.replace(b'0.01', b'-inf', 1)
        with self.assertRaisesRegex(ValueError, 'oas precheck XML '+checksum(malformed)+': invalid duration on check 1'):
            checks(malformed, 'oas')
        with self.assertRaises(ValueError):
            checks(data, 'gds', PREVIEW_TOOLS)
        extra = ET.Element('testcase', name='Special CL check', time='1.25')
        suite.insert(-2, extra)
        self.assertEqual(len(checks(ET.tostring(root), 'oas', PREVIEW_TOOLS)['checks']), 19)
        for revision in (TOOLS, 'a'*40):
            with self.assertRaises(ValueError):
                checks(ET.tostring(root), 'oas', revision)
        suite.remove(extra)
        suite.remove(suite[-1])
        with self.assertRaises(ValueError):
            checks(ET.tostring(root))

    def test_geometry_and_measurement_scope(self):
        facts = geometry(self.spec)
        for version in ('0.30.8', '0.30.12', '0.30.14'):
            validate_comparison(dict(facts, klayout_db=version), self.top, self.spec['die_nm'])
        for key in facts:
            with self.assertRaises(ValueError):
                validate_comparison({**facts, key: 0}, self.top, self.spec['die_nm'])
        for key, bad in (('dbu_nm', True), ('layers', True), ('labels', 54), ('same_layout', 1),
                         ('shape_counts', [True, 100]), ('shape_counts', [100]), ('shape_counts', [52, 100]),
                         ('klayout_db', '0.30.7'), ('klayout_db', '0.31.0'), ('die_nm', [161000, 225759])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_comparison(dict(facts, **{key: bad}), self.top, self.spec['die_nm'])
        with self.assertRaisesRegex(ValueError, 'profile'):
            pinned_files(self.root, 'a'*40)

    def test_submitted_bytes_and_protected_inputs_are_required_before_a_recheck(self):
        paths = policy.submission_paths(self.top)
        url = 'https://github.com/test/fixture'
        commit = {'app': 'custom_gds action', 'repo': url, 'commit': '5'*40, 'workflow_url': url+'/actions/runs/42'}
        items = {**self.sources, paths['oas']: b'converted', 'LICENSE': b'test only',
                 'tt_submission/commit_id.json': canonical(commit), 'tt_submission/pdk.json': canonical({'PDK': 'sky130A'})}
        target = {'tools_sha': TOOLS, 'pdk_sha': ACTION_PDK, 'action_sha': policy.ACTION}

        def verify(changes, expected, *, pins=target):
            contents = items | changes
            data = pack(contents)
            files = {k: checksum(contents[path]) for k, path in paths.items()}
            files['archive'] = checksum(data)
            project = {'repo': 'test/fixture', 'repo_id': 12, 'caller_sha256': 'b'*64}
            candidate = {'files': files, 'repo': 'test/chip', 'repo_id': 11, 'head': '4'*40,
                         'artifact_head': commit['commit'], 'artifact_run': 42, 'target': pins | {'submission': project}}
            with self.assertRaisesRegex(ValueError, expected):
                recheck_submission(data, candidate, self.spec, None)
            with self.assertRaisesRegex(ValueError, 'archive SHA-256'):
                recheck_submission(data+b' ', candidate, self.spec, None)

        for key in ('verilog', 'info', 'docs'):
            verify({paths[key]: b'altered'}, 'protected DAC')
        for key in target:
            verify({}, 'recipe', pins=target | {key: 'a'*40})
        verify({}, 'recipe', pins=target | {'tools_sha': PREVIEW_TOOLS, 'action_sha': policy.PREVIEW_ACTION})

    def test_only_pinned_code(self):
        bogus = self.root/'precheck/klayout_tools.py'
        bogus.parent.mkdir()
        bogus.write_bytes(b'altered')
        with self.assertRaisesRegex(ValueError, 'wrong precheck input'):
            pinned_files(self.root, TOOLS)

    @unittest.skipUnless(os.environ.get('PRISM_TEST_TT_ZIP'), 'requires a real reference ZIP and KLayout')
    def test_real_stream_mutations(self):
        import klayout.db as db
        from adapters.tt_layout import measure
        _, sources = reference(Path(os.environ['PRISM_TEST_TT_ZIP']), os.environ['PRISM_TEST_TT_SHA256'])
        gds, oas = self.root/'mask.gds', self.root/'mask.oas'
        gds.write_bytes(sources['tt_submission/'+self.top+'.gds'])

        def check():
            facts = measure(str(gds), str(oas))
            validate_comparison(facts, self.top, self.spec['die_nm'])

        for change in ('none', 'metal', 'new_layer', 'label', 'duplicate_label', 'cell', 'name'):
            with self.subTest(change=change):
                layout = db.Layout()
                layout.read(str(gds))
                top = layout.top_cell()
                layout.write(str(oas))
                if change == 'none':
                    check()
                    continue
                if change == 'metal':
                    top.shapes(layout.layer(69, 20)).insert(db.Box(500, 500, 600, 600))
                elif change == 'new_layer':
                    top.shapes(layout.layer(999, 1)).insert(db.Box(500, 500, 600, 600))
                elif change in ('label', 'duplicate_label'):
                    layer, label = next((i, s) for i in layout.layer_indexes()
                                        for s in top.shapes(i).each() if s.is_text())
                    if change == 'label':
                        label.delete()
                    else:
                        top.shapes(layer).insert(label.text)
                elif change == 'cell':
                    layout.create_cell('extra')
                else:
                    top.name = 'other'
                # The OASIS writer removes coincident duplicates. Change the GDS side
                # for this case so the reader really sees the extra text.
                if change == 'duplicate_label':
                    layout.write(str(gds))
                    again = db.Layout()
                    again.read(str(gds))
                    self.assertEqual(sum(s.is_text() for i in again.layer_indexes()
                                         for s in again.top_cell().shapes(i).each()), 54)
                else:
                    layout.write(str(oas))
                with self.assertRaises(ValueError):
                    check()
                gds.write_bytes(sources['tt_submission/'+self.top+'.gds'])
