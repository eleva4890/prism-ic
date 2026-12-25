"""Stage 0: independently check topology, transfer criteria and native evidence binding."""
from array import array
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

_CORE_TESTS = str(Path(__file__).resolve().parents[1] / 'tests')
if _CORE_TESTS not in sys.path:
    sys.path.append(_CORE_TESTS)

from adapters.undine import dac, sensor  # noqa: E402
from examples.dac_pvt import characterize  # noqa: E402
from adapters.undine.sky130 import check_lvs  # noqa: E402
from prism_core.canonical import canonical, digest  # noqa: E402
from prism_core.dac import build_spec, dac_facts, transfer_metrics  # noqa: E402
from prism_core.dac_work import pvt_cases, readiness  # noqa: E402
from prism_core.review import review_result  # noqa: E402
from prism_fixtures import commit, git  # noqa: E402
from prism_runtime import undine_phase0 as phase  # noqa: E402
from prism_runtime.documents import file_hashes, load_json, parse_dag, parse_json, parse_quantities  # noqa: E402
from prism_runtime.scaffold import PROJECT, generated, initialize, sync  # noqa: E402
from test_reviews import analysis  # noqa: E402

SPEC = Path(__file__).resolve().parents[3] / 'docs/Stage0.md'
CI, ENGINE = 'c'*40, 'e'*40
CONFIG = {'schema': 'prism.project/v1', 'mode': 'undine', 'models': phase.MODELS, 'ci_sha': CI}


class DacTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.chip = self.root / 'chip'
        self.files = {**phase.inputs(dac), **generated(CONFIG), PROJECT: canonical(CONFIG)+b'\n', 'AGENTS.local.md': b''}
        self.spec = parse_json(self.files[phase.SPEC])
        self.plan = parse_quantities(self.files['governance/budget.yaml'])
        self.floor = parse_quantities(self.files['governance/floorplan.yaml'])

    def build(self):
        bench, nodes = phase.validate_inputs(self.files, CONFIG)
        self.assertIs(bench, dac)
        return build_spec('a'*40, ENGINE, CI, file_hashes(self.files), digest(parse_json(self.files[phase.LOCK])),
                          self.spec, self.plan, self.floor, nodes)

    def test_netgen_unique_match_does_not_override_property_or_pin_errors(self):
        header = 'Cell pin lists are equivalent.\nFinal result: '
        match = header+'Circuits match uniquely.\n'
        width = match+'Property errors were found.\n\nThe following cells had property errors:\n probe\n'
        pins = 'Final result: Top level cell failed pin matching.\n'
        check_lvs(match+'.\n', 'nominal')
        check_lvs(width, 'width')
        check_lvs(pins, 'pins')
        for report in ('', match, match+'.\n'+width, width, pins, match+'.\nunknown error'):
            with self.assertRaises(ValueError):
                check_lvs(report, 'nominal')
        for case in ('width', 'open', 'pins'):
            with self.assertRaises(ValueError):
                check_lvs(match+'.\n', case)

    def test_pvt_grid_keeps_dut_and_nominal_deck_fixed(self):
        nominal, cases = pvt_cases(self.spec)
        self.assertEqual(nominal, ['tt', 1800, 27])
        self.assertEqual(len(cases), 27)
        self.assertEqual(dac.pvt_inputs(nominal), (dac.views(), (dac.VIEWS / dac.SPICE).read_bytes()))
        ref = (dac.VIEWS / dac.SPICE).read_bytes().splitlines()
        for case in cases:
            corner, mv, temp = case
            views, deck = dac.pvt_inputs(case)
            sch = views[f'libs/analog/{dac.TB}/{dac.TB}.sch']
            rail = {1710: b'1.71', 1800: b'1.8', 1890: b'1.89'}[mv]
            self.assertIn(f'.temp {temp}\n'.encode(), sch)
            self.assertIn(f'.lib @SKY@ {corner}\n.temp {temp}\n'.encode(), deck)
            for old, line in zip(ref, deck.splitlines(), strict=True):
                if old.startswith(b'V'):
                    self.assertEqual(line.replace(rail, b'1.8'), old)
                    self.assertIn(rail, line)
                elif not old.startswith((b'.lib ', b'.temp ')):
                    self.assertEqual(line, old)
        self.assertEqual(len(readiness(self.spec)['pvt']['missing']), 26)
        for bad in (['sf', 1800, 0], ['tt', 1800, False], ['tt', 1.8, 27], ['tt', 1800, 70, 0]):
            with self.assertRaises(ValueError):
                dac.pvt_inputs(bad)
        for key, vals in [('corners', ['tt', 'tt', 'ff']), ('vdd_mv', [1800]), ('temp_c', [False, 27, 70])]:
            with self.assertRaises(ValueError):
                pvt_cases({**self.spec, 'post_hg1': {**self.spec['post_hg1'], key: vals}})

    def test_pvt_metrics_use_actual_rail_and_do_not_grade(self):
        for mv, lsb in [(1710, 106875), (1800, 112500), (1890, 118125)]:
            rows = [{'code': c, 'us': n*50+delay, 'out_uv': c*lsb, 'idd_na': 400}
                    for n, c in enumerate(dac.CODES) for delay in (40, 48)]
            record = {'samples': rows, 'meas_uv': [round(float(format(r['out_uv'], '.5e'))) for r in rows[1::2]],
                      'path_abs_peak_na': 10, 'supply_abs_peak_na': 400}
            metrics = transfer_metrics(dict(self.spec['l1'], vdd_mv=mv), record)
            self.assertEqual((metrics['ideal_lsb_uv'], metrics['max_error_uv']), (lsb, 0))
            self.assertNotIn('blockers', metrics)
            self.assertNotIn('result', metrics)

    def test_pvt_rejects_an_unbound_job_without_continuing(self):
        def stale(root, chip, probe):
            (root / 'DacSample.json').write_bytes(canonical({'run_id': 'stale', 'probe_sha256': 'f'*64}))

        with patch.object(dac, 'execute', side_effect=stale) as execute:
            with self.assertRaisesRegex(ValueError, 'stale'):
                characterize()
            self.assertEqual(execute.call_count, 1)

    def test_review_preflight_measurement_and_resume_have_distinct_jobs(self):
        from prism_runtime import doctor, release
        with patch.object(dac, 'execute'):
            initialize(self.chip, 'undine', CI, phase.MODELS, spec=SPEC)
        alt_models = {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-6:high',
        }
        alt_chip = self.root / 'alt-chip'
        with patch.object(dac, 'execute'):
            initialize(alt_chip, 'undine', CI, alt_models, spec=SPEC)
        self.assertTrue(sync(alt_chip, check=True, expected_ci=CI)['ok'])
        commit(self.chip, 'portable inputs')
        args = self.chip, CONFIG, self.root, ENGINE, CI, dac
        with (patch.object(doctor, '_toolchain'), patch.object(doctor, '_pi_rpc', return_value=(
              {m.rsplit(':', 1)[0] for m in CONFIG['models'].values()}, set(doctor.WRAPPERS.values()))) as rpc,
              patch.object(release, 'identity') as identity, patch.object(release, 'locked') as locked,
              patch.object(release, 'workflow') as workflow, patch.object(release, 'extension_sources') as sources,
              patch.object(release, 'extensions', return_value=[self.root]) as install,
              patch.object(dac, 'execute') as native):
            doctor.review_preflight(*args, resume=False)
            native.assert_not_called()  # The immediately following real job verifies the lock before start_sim.
            doctor.review_preflight(*args, resume=True)
            self.assertEqual([p.call_count for p in (identity, locked, workflow)], [2, 2, 2])
            self.assertEqual([p.call_count for p in (install, rpc, sources, native)], [1, 1, 1, 1])
            self.assertEqual(len(native.call_args.args), 2)  # probe, no BuildSpec / simulation
            for fn in (identity, locked, workflow, sources, native):
                fn.side_effect = ValueError('changed pin')
                with self.assertRaisesRegex(ValueError, 'changed pin'):
                    doctor.review_preflight(*args, resume=True)
                fn.side_effect = None

    def test_topology_and_pin_contract(self):
        self.assertEqual(self.spec['source_sha256'], sha256(SPEC.read_bytes()).hexdigest())
        self.assertEqual(self.build()['recipe'], dac.RECIPE)
        self.assertEqual(len(self.files), 27)
        info = parse_dag(self.files['info.yaml'])
        self.assertEqual([k for k, v in info['pinout'].items() if v], ['ui[0]', 'ui[1]', 'ui[2]', 'ui[3]', 'ua[0]'])
        self.assertEqual(len(info['pinout']), 30)
        for key in ('analog_pins', 'tiles', 'uses_vapwr', 'clock_hz'):
            self.assertEqual(info['project'][key], str(self.spec['interface'][key]).lower())
        self.assertEqual(info['project']['top_module'], self.spec['interface']['top'])
        verilog = self.files['src/project.v'].decode()
        self.assertIn('module '+info['project']['top_module']+' (', verilog)
        ports = verilog.split('(', 1)[1].split(');', 1)[0]
        self.assertEqual(''.join(ports.split()),
                         'inputwireVGND,VDPWR,inputwire[7:0]ui_in,outputwire[7:0]uo_out,inputwire[7:0]uio_in,'
                         'outputwire[7:0]uio_out,outputwire[7:0]uio_oe,inoutwire[7:0]ua,inputwireena,clk,rst_n')
        self.assertCountEqual(re.findall(r"assign (\w+) = 8'b0;", verilog), ['uo_out', 'uio_out', 'uio_oe'])
        self.assertNotIn('assign ua', verilog)
        lines = self.files['workspace/testbenches/dac4.spice'].decode().splitlines()
        units = [s.split() for s in lines if s.startswith('XR')]
        self.assertEqual(len(units), 13)
        self.assertTrue(all(r[3:] == ['0', 'sky130_fd_pr__res_high_po_1p41', 'L=40', 'mult=1', 'm=1'] for r in units))
        pairs = [(r[1], r[2]) for r in units]
        chain = ('ua0', 'tap2', 'tap1', 'tap0', 'term', '0')
        expected = list(zip(chain, chain[1:]))
        devices = [s.split()[1:6] for s in lines if s.startswith('XM')]
        self.assertEqual(len(devices), 16)
        for i, tap in enumerate(reversed(chain[:4])):
            expected.extend([(f'drv{i}', f'mid{i}'), (f'mid{i}', tap)])
            for gate, drain in [(f'd{i}', f'bar{i}'), (f'bar{i}', f'drv{i}')]:
                for kind, rail in [('p', 'vdd'), ('n', '0')]:
                    self.assertIn([drain, gate, rail, rail, f'sky130_fd_pr__{kind}fet_01v8'], devices)
        self.assertCountEqual(pairs, expected)
        self.assertIn('Rload out 0 1meg m=1', lines)
        self.assertIn('Cload out 0 50p m=1', lines)
        self.assertIn('Rpath ua0 out 500 m=1', lines)
        self.assertIn('Cpath ua0 0 5p m=1', lines)

    def test_die_envelope_rounds_inward_to_whole_micrometres(self):
        self.assertEqual(self.build()['floorplan']['die_um'], [161, 225])
        self.spec['die_nm'][0] -= 1
        with self.assertRaisesRegex(ValueError, 'DAC envelope'):
            self.build()

    def test_profile_mixing_history_and_budget_rejected(self):
        for key in self.files.keys() - {'AGENTS.local.md'}:
            with self.subTest(key=key), self.assertRaises(ValueError):
                phase.validate_inputs({**self.files, key: self.files[key]+b' '}, CONFIG)
        with self.assertRaises(ValueError):
            phase.validate_inputs({**self.files, phase.SPEC: phase.inputs(sensor)[phase.SPEC]}, CONFIG)
        with patch.object(sensor, 'execute') as wrong, patch.object(dac, 'execute') as probe:
            bad = self.root / 'other.md'
            bad.write_bytes(SPEC.read_bytes()+b' ')
            with self.assertRaises(ValueError):
                initialize(self.chip, 'undine', CI, phase.MODELS, spec=bad)
            probe.assert_not_called()
            initialize(self.chip, 'undine', CI, phase.MODELS, spec=SPEC)
            probe.assert_called_once()
            wrong.assert_not_called()
        self.plan['reserve_um2'] += 1
        with self.assertRaisesRegex(ValueError, 'envelope'):
            self.build()

    def test_numerical_probe_uses_time_weighted_windows_without_regrading(self):
        # Extra points on one side of the ramp bias an arithmetic mean. Edges require interpolation.
        ns = sorted([n+125 for n in range(0, 900000, 500)] + [840200, 840300])
        raw = {'data': {'time': array('d', (t/1e9 for t in ns)), 'v(out)': array('d', [0.0]*len(ns)),
                        'i(vrail)': array('d', ((843000-t)*1e-12 for t in ns))}}
        report = dac.numeric_windows(raw, 'default-500ns')
        self.assertEqual(report['max_step_ps'], 500000)
        self.assertEqual(report['windows'][16], {'code': 0, 'start_us': 840, 'interior_points': 18,
                         'min_pa': -2875, 'max_pa': 4625, 'time_mean_pa': 1000, 'sign_changes': 1, 'out_span_nv': 0})
        with self.assertRaisesRegex(ValueError, 'time step'):
            dac.numeric_windows(raw, 'gear-50ns')

    def test_diagnostic_variants_only_change_solver_directives(self):
        self.assertEqual(list(dac.NUMERICS), ['default-500ns', 'default-50ns', 'gear-500ns', 'gear-50ns'])
        key = 'libs/analog/tb_dac4/tb_dac4.sch'
        nominal = [dac.schematic(), (dac.VIEWS / dac.SPICE).read_bytes()]
        for case, (method, step) in dac.NUMERICS.items():
            views, spice = dac.numeric_inputs(case)
            for data, base in zip([views[key], spice], nominal, strict=True):
                options = b'.options method=gear maxord=2\n' if method == 'gear' else b''
                tran = b'.tran 0.5u 900u 0 ' + (b'50n' if step == 50 else b'0.5u')
                self.assertEqual(data.count(options+tran), 1)
                self.assertEqual(data.replace(options+tran, b'.tran 0.5u 900u 0 0.5u'), base)
        with self.assertRaises(ValueError):
            dac.numeric_inputs('unknown')
        with patch.object(dac, 'execute'):
            initialize(self.chip, 'undine', CI, phase.MODELS, spec=SPEC)
        alt_models = {
            'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
            'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
            'prism-reviewer': 'anthropic/claude-opus-4-6:high',
        }
        alt_chip = self.root / 'alt-chip'
        with patch.object(dac, 'execute'):
            initialize(alt_chip, 'undine', CI, alt_models, spec=SPEC)
        self.assertTrue(sync(alt_chip, check=True, expected_ci=CI)['ok'])
        commit(self.chip, 'isolated inputs')
        args = self.chip, CI, self.root / 'engine', ENGINE
        with patch('prism_runtime.doctor.review_preflight') as preflight:
            for opts in ({}, {'output': self.chip/'out'}, {'output': self.root/'run', 'submission': {}},
                         {'output': self.root/'run', 'pin': 'a'*64}):
                with self.assertRaises(ValueError):
                    phase.review(*args, dac_numerics=True, **opts)
            preflight.assert_not_called()

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires pinned native Undine and SKY130A')
    def test_numerical_controls_have_independent_jobs_and_no_review_authority(self):
        out = self.root / 'controls'
        initialize(self.chip, 'undine', CI, phase.MODELS, spec=SPEC)
        commit(self.chip, 'isolated numerical controls')
        args = self.chip, CI, self.root / 'engine', ENGINE
        with patch('prism_runtime.doctor.review_preflight'):
            result = phase.review(*args, output=out, dac_numerics=True)
            self.assertEqual(result['status'], 'diagnostic_only')
            self.assertFalse(result['can_promote'] or result['can_checkpoint'] or result['work_released'])
            self.assertNotIn('facts', result)
            summary = load_json(out/'summary/Numerics.json')
            self.assertEqual(result.pop('summary_sha256'), digest(summary))
            self.assertEqual(summary, result)
            self.assertEqual(summary['cases'].keys(), dac.NUMERICS.keys())
            for case, run in result['cases'].items():
                folder = out/case/'evidence'
                for name, pin in run['sha256'].items():
                    self.assertEqual(sha256((folder/name).read_bytes()).hexdigest(), pin)
                build = load_json(folder/'BuildSpec.json')
                record = load_json(folder/'EvidenceRecord.json')
                self.assertEqual(record['build_sha256'], digest(build))
                self.assertEqual(record['raw_sha256'], run['sha256']['simulation.raw'])
                self.assertEqual(record['run_id'], run['run_id'])
                self.assertEqual(build['case'], case)
                self.assertEqual(len(record['samples']), 36)
                self.assertLessEqual(run['max_step_ps'], dac.NUMERICS[case][1]*1000)
                self.assertEqual([w['code'] for w in run['windows']], list(dac.CODES))
                self.assertEqual(run['windows'][16]['start_us'], 840)
                self.assertFalse((folder/'ReviewManifest.json').exists())
                with self.assertRaises(ValueError):
                    dac_facts(build, record)
                with self.assertRaises((OSError, ValueError)):
                    phase.review(*args, evidence=out/case, pin=digest(summary), submission={})
            with self.assertRaises(FileExistsError):
                phase.review(*args, output=out, dac_numerics=True)
            self.assertEqual(git(self.chip, 'status', '--porcelain'), '')

    def test_numeric_boundaries_both_samples_and_crossings(self):
        build = self.build()
        def facts(i=0, delta=0, current=500000, peak=4000000):
            rows = [{'code': c, 'us': n*50+delay, 'out_uv': c*112500, 'idd_na': current}
                    for n, c in enumerate([*range(16), 0, 15]) for delay in [40, 48]]
            for idx in range(i, i+2):
                rows[idx]['out_uv'] += delta
            record = {'schema': 'prism.l1-evidence/v1', 'level': 'L1', 'recipe': dac.RECIPE,
                      'build_sha256': digest(build), 'domain': 'undine',
                      'env_sha256': build['undine_lock_hash'], 'commit_sha': build['commit_sha'], 'run_id': 'unit',
                      'raw_sha256': 'b'*64, 'netlist_match': True, 'can_promote': False, 'chip_budget': None,
                      'meas_uv': [round(float(format(r['out_uv'], '.5e'))) for r in rows[1::2]],
                      'samples': rows, 'path_abs_peak_na': peak,
                      'supply_abs_peak_na': 2000000}
            return dac_facts(build, record)
        for bad in ({'level': 'L3'}, {'recipe': 'unknown'}, {'schema': 'prism.machine-facts/v1'},
                    {'domain': 'mock'}, {'recipe': sensor.RECIPE}):
            with self.assertRaises(ValueError):
                review_result({**facts(), **bad})
        self.assertEqual(facts(16, -87500)['carry_7_to_8_uv'], [25000, 25000])
        self.assertEqual(facts(16, -87500)['blockers'], [])
        self.assertEqual(facts(16, -87501)['blockers'], ['min_step_uv'])
        self.assertEqual(facts(34, -168750)['blockers'], [])
        self.assertEqual(facts(34, -168751)['blockers'], ['max_error_uv'])
        self.assertEqual(facts(current=-500001)['blockers'], ['max_static_na'])
        self.assertEqual(review_result(facts(peak=4000001))['status'], 'blocked')
        self.assertNotIn('schemas', review_result(facts(peak=4000001)))

    @unittest.skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires pinned native Undine and SKY130A')
    def test_sky130a_transient_and_single_job_reprojection(self):
        out = self.root / 'run'
        initialize(self.chip, 'undine', CI, phase.MODELS, spec=SPEC)
        head = commit(self.chip, 'isolated DAC fixture')
        self.assertTrue(sync(self.chip, check=True, expected_ci=CI)['ok'])
        args = self.chip, CI, self.root / 'engine', ENGINE
        # Release qualification additionally exercises the unpatched strict diagnosis and CLI.
        with patch('prism_runtime.doctor.review_preflight'):
            report = phase.review(*args, output=out)
            f = report['facts']
            self.assertEqual(report['status'], 'ready_for_review', f['blockers'])
            self.assertEqual(f['commit_sha'], head)
            self.assertFalse(f['can_checkpoint'] or f['g1_frozen'] or f['work_released'] or f['can_tapeout'])
            self.assertIn('ttsky26e_already_taped_out', f['official_blockers'])
            self.assertEqual(report['brief']['markdown'].count('## '), 5)
            folder = out / 'evidence'
            build, record = [load_json(folder / (k+'.json')) for k in ('BuildSpec', 'EvidenceRecord')]
            self.assertEqual(dac_facts(build, record), f)
            self.assertEqual(len(f['samples']), 36)
            self.assertNotIn(b'copy reduced', (folder/'netlist.cir').read_bytes())
            self.assertIn(b'/libs.tech/ngspice/sky130.lib.spice tt', (folder/'netlist.cir').read_bytes())
            self.assertIn(f['raw_sha256'], report['visuals']['WalkingSkeleton.html'])
            self.assertEqual(f['min_step_uv'], min(b['out_uv']-a['out_uv'] for a, b in
                                                   zip(f['samples'][:30], f['samples'][2:32])))
            self.assertEqual(record['raw_sha256'], sha256((folder/'simulation.raw').read_bytes()).hexdigest())
            manifest = load_json(folder/'ReviewManifest.json')
            for k, v in manifest['sha256'].items():
                self.assertEqual(sha256((folder/k).read_bytes()).hexdigest(), v)
            altered = deepcopy(record)
            altered['samples'][0]['out_uv'] = 30000
            self.assertIn('max_drift_uv', dac_facts(build, altered)['blockers'])
            for key, value in [('samples', record['samples'][:-1]), ('meas_uv', [0]*18), ('netlist_match', False),
                               ('build_sha256', '0'*64), ('path_abs_peak_na', True)]:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    dac_facts(build, {**record, key: value})
            opts = dict(submission=analysis(f), evidence=out, pin=report['measurement']['manifest_sha256'])
            with patch.object(dac, 'execute') as run:
                final = phase.review(*args, **opts)
                self.assertEqual(final['status'], 'pending_external_ci')
                self.assertEqual(final['facts'], f)
                self.assertEqual(final['measurement'], report['measurement'])
                (folder/'simulation.raw').write_bytes(b'changed')
                with self.assertRaises(ValueError):
                    phase.review(*args, **opts)
                run.assert_not_called()
            self.assertEqual(git(self.chip, 'status', '--porcelain'), '')
