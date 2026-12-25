"""Phase 0: never use a fake PDK measurement, even when native tools are unavailable."""
import copy
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

_CORE_TESTS = str(Path(__file__).resolve().parents[1] / 'tests')
if _CORE_TESTS not in sys.path:
    sys.path.append(_CORE_TESTS)

from adapters.undine import converter, sensor  # noqa: E402
from prism_core.canonical import canonical, digest  # noqa: E402
from prism_core.review import HG1  # noqa: E402
from prism_core.sensor import build_spec, sensor_facts  # noqa: E402
from prism_fixtures import commit, git  # noqa: E402
from prism_runtime import undine_phase0 as t  # noqa: E402
from prism_runtime.documents import file_hashes, load_json, parse_dag, parse_json, parse_quantities  # noqa: E402
from prism_runtime.release import render_workflow  # noqa: E402
from prism_runtime.reviews import review_project  # noqa: E402
from prism_runtime.scaffold import CALLER, MODELS, PROJECT, generated, initialize, sync, validate_project  # noqa: E402
from test_reviews import analysis  # noqa: E402

CI, ENGINE = 'c'*40, 'e'*40
CONFIG = {'schema': 'prism.project/v1', 'mode': 'undine', 'models': t.MODELS, 'ci_sha': CI}


class SensorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.chip = self.dir / 'chip'
        self.files = {**t.inputs(sensor), **generated(CONFIG), PROJECT: canonical(CONFIG)+b'\n', 'AGENTS.local.md': b''}

    def test_contract_and_budget(self):
        bench, nodes = t.validate_inputs(self.files, CONFIG)
        self.assertIs(bench, sensor)
        plan = parse_quantities(self.files['governance/budget.yaml'])
        floor = parse_quantities(self.files['governance/floorplan.yaml'])
        spec = parse_json(self.files[t.SPEC])

        def build():
            return build_spec('a'*40, ENGINE, CI, file_hashes(self.files), digest(parse_json(self.files[t.LOCK])),
                              spec, plan, floor, nodes)
        self.assertEqual(build()['level'], 'L1')
        self.assertEqual(len(nodes), 8)
        self.assertEqual(build()['independent_rss_3sigma_mc_ceil'], 337)
        plan['reserve_um2'] += 300
        with self.assertRaisesRegex(ValueError, 'envelope'):
            build()
        plan['reserve_um2'] -= 300
        plan['noise_rms_mc'] = 100
        with self.assertRaisesRegex(ValueError, 'sigma'):
            build()
        plan['error_3sigma_mc'] = dict.fromkeys(plan['error_3sigma_mc'], 0)
        plan['noise_rms_mc'] = 0
        self.assertEqual(build()['independent_rss_3sigma_mc_ceil'], 0)
        plan['noise_rms_mc'] = -1
        with self.assertRaises(ValueError):
            build()
        plan['noise_rms_mc'] = 0
        floor['regions_um']['W_digital'][1] = 40
        with self.assertRaisesRegex(ValueError, 'overlap'):
            build()

    def test_no_fallback_or_execution_for_unknown_spec_or_mode(self):
        spec = self.dir / 'input.md'
        spec.write_text('other')
        with patch.object(sensor, 'execute') as run:
            for mode, models in [('mock', MODELS), ('undine', t.MODELS)]:
                with self.assertRaises(ValueError):
                    initialize(self.chip, mode, CI, models, spec=spec)
            run.assert_not_called()
        self.assertFalse(self.chip.exists())
        with self.assertRaisesRegex(ValueError, 'no fallback'):
            validate_project(CONFIG, mode='mock')
        caller = parse_dag(self.files[CALLER])
        self.assertEqual(caller['jobs']['governance']['with']['mode'], 'undine')
        self.assertIn(b'if [[ "$REQUESTED_MODE" != mock ]]', render_workflow(ENGINE))
        with patch.dict(os.environ, {'PRISM_PDK_ROOT': ''}), self.assertRaises(ValueError):
            sensor.execute(self.dir, self.chip)

    def test_protected_inputs_and_empty_history(self):
        for key in self.files:
            if key == 'AGENTS.local.md':
                continue
            with self.subTest(key=key), self.assertRaises(ValueError):
                t.validate_inputs({**self.files, key: self.files[key]+b' '}, CONFIG)
        with self.assertRaises(ValueError):
            t.validate_inputs({**self.files, 'extra': b''}, CONFIG)
        with self.assertRaises(ValueError):
            t.validate_inputs(self.files, dict(CONFIG, models=MODELS))
        custom_models = {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-6:high',
        }
        custom_cfg = dict(CONFIG, models=custom_models)
        custom_files = {**t.inputs(sensor), **generated(custom_cfg),
                        PROJECT: canonical(custom_cfg) + b'\n', 'AGENTS.local.md': b''}
        bench, _ = t.validate_inputs(custom_files, custom_cfg)
        self.assertIs(bench, sensor)
        same_vendor = dict(custom_models, **{'prism-reviewer': 'google/gemini-4-carbon:high'})
        with self.assertRaisesRegex(ValueError, 'independent reviewer vendor'):
            t.validate_inputs(custom_files, dict(CONFIG, models=same_vendor))

    def test_triangular_weights_and_charge_conservation(self):
        self.assertEqual(sum(converter.WEIGHTS), 2**22)
        for lo, hi in [(830000, 873000), (600000, 650000), (500000, 570000)]:
            code, bits, residual = converter.convert(lo, hi)
            ptat = 12*(hi-lo)
            self.assertEqual(residual, ptat*(4096-sum(bits))-lo*sum(bits))
            self.assertTrue(0 <= residual < lo+ptat)
            self.assertLess(abs(code - 65536*ptat/(ptat+lo)), 4)
        with self.assertRaises(ValueError):
            converter.convert(600000, 550000)

    @unittest.skipUnless(os.getenv('PRISM_TEST_SENSOR') == '1', 'requires pinned Undine, SG13G2 and Stage 1')
    def test_real_undine_and_locked_reprojection(self):
        # The release test separately exercises strict with real pins, npm and Pi RPC.
        spec = Path(os.environ['PRISM_STAGE1_SPEC'])
        with self.assertRaises(ValueError):
            initialize(self.chip, 'undine', CI, MODELS, spec=spec)
        result = initialize(self.chip, 'undine', CI, t.MODELS, spec=spec)
        self.assertEqual(result['files'], len(self.files))
        self.assertTrue(sync(self.chip, check=True, expected_ci=CI)['ok'])
        head = commit(self.chip, 'isolated SG13G2 fixture')
        with self.assertRaisesRegex(ValueError, 'no fallback'):
            review_project(self.chip, HG1, 1, ci_sha=CI)
        work = self.dir / 'job'
        args = (self.chip, CI, self.dir / 'engine', ENGINE)
        with patch('prism_runtime.doctor.review_preflight'):
            for folder in [self.chip / 'job', self.dir]:
                with self.assertRaises((ValueError, FileExistsError)):
                    t.review(*args, output=folder)
            report = t.review(*args, output=work)
            facts = report['facts']
            self.assertEqual(report['status'], 'ready_for_review')
            self.assertFalse(facts['work_released'] or facts['g1_frozen'] or facts['resolution_verified'])
            self.assertEqual(facts['commit_sha'], head)
            self.assertEqual(facts['stage1_gates'][0], 'incomplete')
            self.assertEqual(report['brief']['markdown'].count('## '), 5)
            folder = work / 'evidence'
            record = load_json(folder / 'EvidenceRecord.json')
            build = load_json(folder / 'BuildSpec.json')
            manifest = load_json(folder / 'ReviewManifest.json')
            self.assertEqual(load_json(work / 'projects' / sensor.PROJECT / 'undine.lock'), load_json(self.chip / t.LOCK))
            self.assertEqual(len(record['dc']), 166)
            self.assertGreaterEqual(facts['gate1_area_margin_estimate_um2'], 0)
            self.assertNotIn('digital_area_forecast_exceeds_limit', facts['official_blockers'])
            tight = copy.deepcopy(build)
            tight['contracts']['gate1']['placed_digital_max_um2'] = 9500
            tight_facts = sensor_facts(tight, {**record, 'build_sha256': digest(tight)})
            self.assertLess(tight_facts['gate1_area_margin_estimate_um2'], 0)
            self.assertIn('digital_area_forecast_exceeds_limit', tight_facts['official_blockers'])
            self.assertIn(record['raw_sha256'], report['visuals']['WalkingSkeleton.html'])
            for key, value in manifest['sha256'].items():
                self.assertEqual(sha256((folder/key).read_bytes()).hexdigest(), value)
            for bad in ({'schema': 'prism.evidence/v1'}, {'recipe': 'dac4-tran/v1'}, {'level': 'L3'},
                        {'dc': record['dc'][:-1]}, {'anomalies': {}}, {'chip_budget': {}}):
                with self.assertRaises(ValueError):
                    sensor_facts(build, {**record, **bad})
            altered = copy.deepcopy(record)
            altered['rtl']['read_q16'][0] += 1
            self.assertIn('i2c_readback', sensor_facts(build, altered)['blockers'])
            with self.assertRaises(ValueError):
                sensor_facts(build, dict(record, netlist_match=False))
            with self.assertRaisesRegex(ValueError, 'anomaly count'):
                sensor_facts(build, dict(record, anomalies={'vbe_non_decreasing': False}))
            rows = list(record['dc'])
            rows[40] = {**rows[40], 'temp_c': False}
            with self.assertRaisesRegex(ValueError, 'DC projection'):
                sensor_facts(build, dict(record, dc=rows))
            submission = analysis(facts)
            opts = dict(submission=submission, evidence=work, pin=report['measurement']['manifest_sha256'])
            with patch.object(sensor, 'execute') as run:
                final = t.review(*args, **opts)
                self.assertEqual(final['status'], 'pending_external_ci')
                self.assertFalse(final['can_checkpoint'])
                self.assertEqual(final['facts'], facts)
                with self.assertRaises(ValueError):
                    t.review(*args, **dict(opts, pin='f'*64))
                for name in ('simulation.raw', 'simulation.log', 'WalkingSkeleton.html', 'ReviewManifest.json',
                             'BuildSpec.json', 'EnvDigest.json', 'EvidenceRecord.json', 'MachineFacts.json'):
                    path = folder / name
                    before = path.read_bytes()
                    path.write_bytes(before+b' ')
                    with self.subTest(name=name), self.assertRaises(ValueError):
                        t.review(*args, **opts)
                    path.write_bytes(before)
                self.assertEqual(git(self.chip, 'status', '--porcelain'), '')
                (self.chip / 'AGENTS.local.md').write_text('changed snapshot')
                commit(self.chip, 'changed')
                with self.assertRaises(ValueError):
                    t.review(*args, **opts)
                run.assert_not_called()
