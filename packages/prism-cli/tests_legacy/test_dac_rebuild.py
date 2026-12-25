"""Synthetic boundary checks and opt-in fresh, installed-tool DAC regeneration."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from prism_core.canonical import canonical, digest
from prism_core.dac_submission import source_paths
from prism_runtime import dac_rebuild, hg2_measure, tt_inspect
from prism_runtime.documents import file_hashes
from prism_runtime.tt_archive import pack
from prism_runtime.tt_test import kit
from test_dac_lvs import simulated_evidence
from test_hg2 import TOP, artifact, fixture


def design(width=4):
    return {'schema': 'prism.dac-design/v1', 'work': 'W_dac', 'driver_n_um': width}


def rebuild_facts(f, reference):
    c, build = f['candidate'], f['build']
    lvs = f['receipts']['independent_lvs']['lvs']
    files = artifact(c)
    return {'design_sha256': c['design_sha256'], 'build_sha256': digest(build),
            'def_sha256': build['contracts']['def_sha256'], 'sources': file_hashes({k: files[k] for k in source_paths(TOP).values()}),
            'reference_sha256': reference, 'lvs_sha256': lvs['archive_sha256'], 'core_sha256': lvs['core_sha256'],
            'nominal': {'result': 'Pass'}, 'metal_nm2': {f'met{i}': 1_000_000 for i in range(1, 5)}}


class RebuildTests(unittest.TestCase):
    def test_reject_noncanonical_or_unpinned_inputs_before_launch(self):
        raw = canonical(design())
        with patch.object(dac_rebuild.sky130, 'environment') as start:
            for data, pin in ((raw+b'\n', digest(design())), (raw, digest(design(2))),
                              (canonical(design(True)), digest(design(True))), (raw, digest(design())),
                              (canonical(dict(design(), receipts={})), digest(dict(design(), receipts={})))):
                with self.subTest(data=data, pin=pin), self.assertRaises(ValueError):
                    dac_rebuild.rebuild(data, pin, b'forged DEF')
            start.assert_not_called()

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1' and os.getenv('PRISM_TEST_DEF'),
                         'requires real locked Undine and reference DEF')
    def test_regenerate_both_widths(self):
        template = Path(os.environ['PRISM_TEST_DEF']).read_bytes()
        runs = [dac_rebuild.rebuild(canonical(design(w)), digest(design(w)), template) for w in (2, 4)]
        for run in runs:
            self.assertEqual(run['facts']['nominal']['result'], 'Pass')
            self.assertEqual(run['facts']['area']['status'], 'Incomplete')
            self.assertEqual(run['facts']['lvs_sha256'], sha256(run['lvs']).hexdigest())
        self.assertNotEqual(runs[0]['reference'], runs[1]['reference'])
        self.assertNotEqual(runs[0]['lvs'], runs[1]['lvs'])
        if 'PRISM_TEST_TT_ZIP' in os.environ:
            self.assertEqual(runs[1]['reference'], Path(os.environ['PRISM_TEST_TT_ZIP']).read_bytes())


class MeasurementBoundary(unittest.TestCase):
    def setUp(self):
        f = fixture(reference=True)
        self.c, self.build = f['candidate'], f['build']
        self.files = artifact(self.c)
        self.lvs = simulated_evidence(self.build)
        self.kit = kit(self.build['contracts'], self.c['files'])
        self.paths = SimpleNamespace(tools=Path(self.enterContext(TemporaryDirectory())))
        self.template = self.paths.tools/dac_rebuild.DEF
        self.template.parent.mkdir(parents=True)
        self.template.write_bytes(b'fixture')
        self.fresh = {'build': deepcopy(self.build), 'lvs': self.lvs,
                      'sources': {k: self.files[k] for k in source_paths(TOP).values()},
                      'facts': rebuild_facts(f, digest('reference'))}
        self.rows = f['receipts']
        obs = {key: self.rows[name][key] for name, key in
               [('DRC', 'mask'), ('precheck', 'inspection'), ('test', 'interface')]}
        self.generate = self.enterContext(patch.object(dac_rebuild, 'rebuild', return_value=self.fresh))
        self.inspect = self.enterContext(patch.object(tt_inspect, 'recheck_submission', return_value=obs))

    def run_check(self):
        return hg2_measure.measure(self.c, self.build, canonical(design()), pack(self.files), self.kit,
                                   self.lvs, self.paths)

    def test_cannot_claim_unmeasured_or_production_checks(self):
        result = self.run_check()
        self.assertEqual(set(result['receipts']),
                         {'DRC', 'antenna', 'independent_lvs', 'test', 'precheck', 'archive_replay'})
        self.assertTrue({'LVS', 'density', 'PEX', 'W_dac', 'I_dac', 'custom_gds'} <= set(result['missing']))
        self.assertTrue({'review', 'mismatch', 'switch_pad_glitches'} <= set(result['missing']))
        self.assertEqual(result['risk_measurements'], {})
        self.assertIsNone(result['integration'])
        self.generate.assert_called_once_with(canonical(design()), self.c['design_sha256'], b'fixture')
        self.inspect.assert_called_once()
        self.generate.side_effect = ValueError('EDA unavailable')
        with self.assertRaisesRegex(ValueError, 'EDA unavailable'):
            self.run_check()
        self.inspect.assert_called_once()

    def test_wrong_inputs_never_enter_toolchain(self):
        with patch.dict(self.c, lock_sha256=digest('wrong')), self.assertRaises(ValueError):
            self.run_check()
        with patch.dict(self.c['target'], shuttle='ttsky99z'), self.assertRaises(ValueError):
            self.run_check()
        with patch.dict(self.files, extra=b'bad'), self.assertRaises(ValueError):
            self.run_check()
        self.kit += b'x'
        with self.assertRaises(ValueError):
            self.run_check()
        self.generate.assert_not_called()

    def test_replay_requires_exact_zip_layout_and_extraction(self):
        with patch.dict(self.fresh, lvs=self.lvs+b'x'), self.assertRaises(ValueError):
            self.run_check()
        for key in self.fresh['sources']:
            with patch.dict(self.fresh['sources'], {key: b'wrong'}), self.assertRaises(ValueError):
                self.run_check()
        self.inspect.assert_not_called()
        with patch.dict(self.rows['DRC']['mask'], extract_sha256=digest('bad')), self.assertRaises(ValueError):
            self.run_check()
        with patch.dict(self.fresh['facts']['metal_nm2'], met1=999_999), self.assertRaises(ValueError):
            self.run_check()
        self.inspect.side_effect = lambda *a: self.template.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'changed during'):
            self.run_check()
