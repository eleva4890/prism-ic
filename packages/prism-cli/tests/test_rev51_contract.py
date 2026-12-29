"""Generic synthetic inputs. No production ledgers, PDK, network or model invocation."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import digest
from prism_core import design_contract as dc
from prism_core.obligations import closure_status
from prism_core.review_facts import closure_items
from prism_core.compute_budget import evaluate_compute_budget, extract_plan_budget_policy
from prism_core.hg2_dossier import compare_must_checks_with_tolerance
from prism_runtime.oracle_cpu import Charge, charging, run_oracle_process


def rule():
    return dict(mode='deterministic', node='W_osc', check='step', metric='step', owner='architect', stimulus='nominal',
                window='steady', calculation='zero crossings', rounding='exact', invalid_policy='reject',
                evidence='trace', direction='max', limit_scaled=60000, scale=1, unit='Hz', idealizations=[],
                domain={'temp': {'min': -40, 'max': 85, 'unit': 'C'}, 'mv': [1080, 1320]},
                conditions={str(i): {'temp': t, 'mv': v}
                            for i, (t, v) in enumerate(((-40, 1080), (85, 1080), (-40, 1320), (85, 1320)))})


def _case(n):
    from hashlib import sha256
    return dict(input=f'verify/fixtures/g1/{n}', sha256=sha256(str(n).encode()).hexdigest(), expected={'value': n*2})


CONTROL = """import os, json
if os.environ.get('PRISM_STAGE') == 'QUALIFICATION':
    x = int(open(os.environ['PRISM_CONTROL_INPUT']).read())
    print(json.dumps(dict(valid=True, observations=dict(value=x*2))))
    raise SystemExit
"""


def _controls(root, plan):
    cmd = next(iter(plan['atomic_gates'].values()))['oracle_cmd']
    for i in range(1, 9):
        q = root/_case(i)['input']
        q.parent.mkdir(exist_ok=True, parents=True)
        q.write_text(str(i))
    for rel in {cmd, 'verify/run_l1.py', plan.get('integration_gate', {}).get('oracle_cmd', cmd)}:
        dest = root/rel
        if dest.exists():
            dest.write_text(CONTROL + dest.read_text())


def make_plan():
    return dict(epoch=1, atomic_gates={'W_osc': {'required_checks': ['step'], 'oracle_cmd': 'verify/run_work.py'}},
                compute_budget={'max_cpu_minutes': 100, 'hg2_cpu_minutes': 20,
                                'warn_pct': 70, 'stop_pct': 85},
                design_contract=dict(schema='prism.design-contract/v1', requirements={'R1': rule()},
                                     inspection=dict(node='W_osc', schematic='a.sch', gds='top.gds'),
                                     probes=dict(functional=_case(1), environment=_case(2), feasibility=_case(3)),
                                     qualification={'R1': dict(kind='waveform', source='independent', cases={
                                         name: _case(i) for i, name in enumerate(
                                             ('good', 'bad', 'reference', 'boundary', 'missing'), 4)})}))


def measured_g1():
    metrics = dict(functional=1, environment=1, feasibility=1)
    metrics.update({'R1:correct:' + k: 1 for k in ('good', 'boundary', 'missing', 'pdk', 'short')})
    metrics['R1:reference:wave'] = 1000
    return dict(schema='prism.l1-measurement/v1', recipe='l1/v1', corners=['tt'], metrics=metrics,
                blockers=[], raw_sha256=digest(metrics), visuals=[])


def install_contract(root):
    from tests.test_pre_hg1 import _git
    target = root / 'governance/plan.json'
    plan = json.loads(target.read_bytes())
    plan['compute_budget']['hg2_cpu_minutes'] = 5
    c = plan['design_contract'] = make_plan()['design_contract']
    c['inspection']['node'] = 'W_analog'
    c['requirements']['R1'].update(node='W_analog', check='headroom')
    target.write_text(json.dumps(plan))
    (root/'verify/run_l1.py').write_text('print(' + repr(json.dumps(measured_g1())) + ')')
    _controls(root, plan)
    # A normal control must exercise the same artifact and identity checks as a candidate.
    script = root/'verify/run_work.py'
    source = script.read_text().replace('print(json.dumps({', 'out = {').replace('}, sort_keys=True))', '}')
    script.write_text(source + """
if os.environ.get('PRISM_ARTIFACTS_DIR') and wid == 'W_analog':
    def emit(name, data):
        (Path(os.environ['PRISM_ARTIFACTS_DIR'])/name).write_bytes(data)
        out['artifacts'][name] = sha256(data).hexdigest()
    specs = json.loads(Path('governance/plan.json').read_bytes())['design_contract']['requirements']
    emit('trace', json.dumps(d, sort_keys=True).encode())
    rows = {}
    for sid, spec in specs.items():
        key = sha256(json.dumps(spec, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        val = d['headroom_uv'] if spec['unit'] == 'uV' else d['area_um2']
        rows[sid] = {cid: dict(point=p, valid=True, value=val, contract_sha256=key,
                        idealizations=[], file='trace', sha256=out['artifacts']['trace'])
                     for cid, p in spec['conditions'].items()}
    emit('prism_review.json', json.dumps(dict(schema='prism.review-measurements/v1', node=wid,
         requirements=rows, frozen_commit=os.environ['PRISM_FROZEN_COMMIT'],
         candidate_commit=os.environ['PRISM_CANDIDATE_COMMIT'], plan_sha256=os.environ['PRISM_EFFECTIVE_PLAN_SHA256'],
         oracle_tree_sha256=os.environ['PRISM_ORACLE_TREE_SHA256'])).encode())
print(json.dumps(out))
""")
    _git(root, 'add', '.')
    _git(root, 'commit', '-qam', 'synthetic G1 and signed contract inputs')
    return _git(root, 'rev-parse', 'HEAD')


class ContractTests(unittest.TestCase):
    def test_boundary_hole_and_justified_omission(self):
        plan = make_plan()
        dc.validate_contract(plan)
        item = plan['design_contract']['requirements']['R1']
        bad = item['conditions'].pop('3')
        with self.assertRaisesRegex(ValueError, '85.*1320'):
            dc.validate_contract(plan)
        item['exclusions'] = [dict(point=bad, reason='non-applicable supply bin', justification='inapplicable')]
        dc.validate_contract(plan)
        item['conditions'].clear()
        with self.assertRaisesRegex(ValueError, 'empty verification'):
            dc.validate_contract(plan)

    def test_missing_and_weakened_requirement(self):
        for sid, limit in [('R2', 60000), ('R1', 59000)]:
            with self.assertRaisesRegex(ValueError, 'hard requirement'):
                dc.validate_contract(make_plan(), {'specifications': [dict(id=sid, tier='hard', unit='Hz',
                                     direction='max', limit_scaled=limit, scale=1)]})

    def test_range_enum_and_closed_epoch_transition(self):
        from prism_core.plan import require_chip_release_epoch
        for direction, fields, good, bad in [('range', dict(min_scaled=2, max_scaled=9), 9, 10),
                                             ('enum', dict(allowed_values=['locked']), 'locked', 'off')]:
            p = make_plan()
            req = p['design_contract']['requirements']['R1']
            req.update(fields, direction=direction)
            dc.validate_contract(p)
            self.assertGreaterEqual(dc._margin(req, good), 0)
            self.assertLess(dc._margin(req, bad), 0)
        subject = dict(hg2_manifest_sha256='b'*64)
        ballot = dict(subject=subject, subject_sha256=digest(subject), previous=None, sequence=1,
                      effect='NextEpoch', decision='ECO_ROLLBACK_TO_HG1')
        ref = dc.epoch_handoff([dict(ballot=ballot)], subject, {'promoted_assertions': []})
        self.assertFalse(ref['can_release'] or ref['can_tapeout'])
        self.assertIsNone(dc.epoch_handoff([dict(ballot=ballot)], dict(subject, other=1), {}))
        with self.assertRaises(ValueError):
            dc.epoch_handoff([dict(ballot=dict(ballot, previous='c'*64))], subject, {})
        with self.assertRaisesRegex(ValueError, 'PND-MACRO-EPOCH'):
            require_chip_release_epoch(2)

    def test_mc_exact_cohort(self):
        r = rule()
        r['mc'] = dict(samples=2, first_seed=9, max_violations=0)
        samples = [dict(seed=i, valid=True, value=60000) for i in (9, 10)]
        self.assertEqual(dc.statistics(r, samples), 0)
        for bad in [samples[:1], [samples[0]] * 2, [samples[0], dict(samples[1], seed=11)],
                    [samples[0], dict(samples[1], valid=False)]]:
            with self.assertRaises(ValueError):
                dc.statistics(r, bad)
        samples[0]['value'] += 1
        self.assertEqual(dc.statistics(r, samples), -1)

    def test_g1_does_not_substitute_tools_for_function_or_reference_calibration(self):
        plan = make_plan()
        m = dict(functional=1, environment=1, feasibility=1)
        m.update({'R1:correct:' + k: 1 for k in ('good', 'boundary', 'missing', 'pdk', 'short')})
        m['R1:reference:wave'] = 1000
        with self.assertRaisesRegex(ValueError, 'Runtime'):
            dc.verify_g1(plan, {'metrics': m})
        for key in m:
            with self.subTest(key=key), self.assertRaises(ValueError):
                dc.verify_g1(plan, {'metrics': {**m, key: 1008 if key.endswith('wave') else 0}})

    def test_g1_calibration_does_not_replace_actual_oracle_probes(self):
        plan = make_plan()
        plan['integration_gate'] = {'node': 'I_top'}
        controls = dict(oracle_controls_passed=True, integration_controls_present=True,
                        integration_controls_passed=True)
        dc.require_control_runs(plan, controls)
        for key in controls:
            with self.assertRaises(ValueError):
                dc.require_control_runs(plan, {k: v for k, v in controls.items() if k != key})
        dc.require_control_runs({}, {})
        with self.assertRaises(ValueError):
            dc.inspection_suffix('gds', 'other.gds.txt')
        for name in ('../cell.sch', 'identity.json', 'CHIP.SCH', 'http:secret.inc'):
            with self.assertRaises(ValueError):
                dc.inspection_targets(dict(schematic='chip.sch', gds='top.gds', dependencies=[name]))

    def test_hg2_reserve_does_not_change_pre_hg1_or_absolute_cap(self):
        policy = extract_plan_budget_policy(make_plan(), max_attempts=5)
        args = dict(spent_cpu_ms=80 * 60000, attempts_used=1)
        self.assertTrue(evaluate_compute_budget(policy, **args)['hard_stop'])
        self.assertFalse(evaluate_compute_budget(policy, enforce_stop_pct=False, **args)['hard_stop'])
        self.assertFalse(evaluate_compute_budget(policy, final_verification=True, **args)['hard_stop'])
        self.assertTrue(evaluate_compute_budget(policy, final_verification=True, spent_cpu_ms=101 * 60000)['hard_stop'])

    def test_no_pass_flip_inside_tolerance(self):
        row = dict(contract_id='W_osc', metric='step', passed=True, must_limit='<=60000', worst_measured='59999')
        self.assertTrue(compare_must_checks_with_tolerance([row], [dict(row, passed=False, worst_measured='60001')],
                                                           tolerances={'W_osc.step': 5}))

    def test_distinct_issues_same_check_and_archived_evidence(self):
        items = [dict(id=f'Q{i}', node='W_osc', check='step', summary=f'issue {i}') for i in range(14)]
        kept, _ = closure_items([dict(iteration=1, critic_review={'hg2_closure_items': items})], make_plan(), {})
        self.assertEqual(len({r['obligation_id'] for r in kept}), 14)
        item = kept[0]
        keys = dict(frozen_commit='a'*40, candidate_commit='b'*40, plan_sha256='c'*64, oracle_tree_sha256='d'*64)
        meas = dict(checks={'step': 'Pass'}, artifacts={'trace': 'e'*64})
        archive = dict(keys, nodes={'W_osc': {'files': {'trace': dict(bytes=12, sha256='e'*64, relpath='W_osc/trace')}}})
        report = dict(keys, artifact_manifest_sha256=digest(archive), work_results={'W_osc': {'measurement': meas}})
        doc = dict(keys, node='W_osc', schema='prism.review-measurements/v1', closures=[])
        args = dict(report=report, archive=archive, archive_sha=digest(archive), documents={'W_osc': doc})
        self.assertEqual([closure_status(x, **args) for x in kept], ['unverified'] * 14)
        entry = dict(keys, check='step', obligation_id=item['obligation_id'], obligation_sha256=digest(item),
                     evidence='trace', sha256='e'*64, result='Pass')
        doc['closures'].append(entry)
        self.assertNotEqual(closure_status(item, **args), 'closed')
        meas['checks']['closure:' + digest(item)] = 'Pass'
        self.assertEqual(closure_status(item, **args), 'closed')
        doc['plan_sha256'] = 'a'*64
        self.assertEqual(closure_status(item, **args), 'stale')
        doc.update(keys)
        self.assertNotEqual(closure_status(kept[1], **args), 'closed')
        entry['oracle_tree_sha256'] = '0'*64
        self.assertEqual(closure_status(item, **args), 'stale')

    def test_matched_candidate_and_worst_condition(self):
        p = make_plan()
        d = p['design_contract']
        r = d['requirements']['R1']
        r.update(independent_method='counter', independent_cmd='verify/count.py')
        keys = dict(frozen_commit='a'*40, candidate_commit='b'*40, plan_sha256=digest(p), oracle_tree_sha256='d'*64)
        files = {k: digest(k) for k in ('a.sch', 'top.gds', 'trace', 'second')}
        arch = dict(keys, nodes={'W_osc': {'files': {k: dict(sha256=v, bytes=3, relpath='W_osc/'+k)
                                                   for k, v in files.items()}}})
        meas = dict(checks={'step': 'Pass'}, artifacts=files)
        report = dict(keys, work_results={'W_osc': {'measurement': meas}}, artifact_manifest_sha256=digest(arch))
        rows = {c: dict(point=x, contract_sha256=digest(r), value=59000+int(c), valid=True,
                         file='trace', sha256=files['trace'], idealizations=[]) for c, x in r['conditions'].items()}
        docs = {'W_osc': dict(keys, node='W_osc', schema='prism.review-measurements/v1', requirements={'R1': rows})}
        def check(gds=files['top.gds']):
            return dc.signoff_blockers(p, report, docs, arch, digest(arch), gds)
        self.assertTrue(check())
        rows['3']['independent'] = dict(point=rows['3']['point'], value=59003, valid=True,
                                        file='trace', sha256=files['trace'], method='counter',
                                        command='verify/count.py', input_sha256=files['trace'],
                                        contract_sha256=digest(r), idealizations=[])
        self.assertEqual(check(), [])
        self.assertTrue(check('f'*64))
        baseline = deepcopy(rows['3'])
        for delta in [dict(value=62700), dict(idealizations=['ideal supply']), dict(valid=False),
                      dict(independent=dict(baseline['independent'], contract_sha256='a'*64)),
                      dict(independent=dict(baseline['independent'], idealizations=['ideal supply'])),
                      dict(independent=dict(baseline['independent'], method=r['calculation']))]:
            rows['3'] = dict(baseline, **delta)
            self.assertTrue(check())


class AccountingTests(unittest.TestCase):
    def test_parallel_idle_busy_and_failed_jobs_are_charged_individually(self):
        def run(code):
            with charging(Charge()) as counter:
                result = run_oracle_process([sys.executable, '-c', code], timeout=5)
                return counter.measured(), result.returncode
        with ThreadPoolExecutor(2) as pool:
            idle, busy = pool.map(run, ['import time; time.sleep(.4)',
                                        'import time\nwhile time.process_time()<.16: pass\nraise SystemExit(3)'])
        self.assertLess(idle[0], 140)
        self.assertGreaterEqual(busy[0], 159)
        self.assertEqual(busy[1], 3)

    def test_final_allocation_charges_and_detects_interruption(self):
        from unittest.mock import patch
        from prism_runtime.oracle_cpu import final_meter, hg2_verification
        from tests.test_adversarial_p0_budget import _make_chip_repo, _git
        with TemporaryDirectory(dir='/tmp') as td:
            base = Path(td)
            root = base / 'repo'
            root.mkdir()
            _make_chip_repo(root)
            p = root / 'governance/plan.json'
            plan = json.loads(p.read_bytes())
            plan['compute_budget']['hg2_cpu_minutes'] = 1
            p.write_text(json.dumps(plan))
            _git(root, 'commit', '-am', 'freeze synthetic CPU allocation')
            frozen = _git(root, 'rev-parse', 'HEAD')
            with patch('prism_runtime.personal.directory', return_value=base), patch.dict(
                    'os.environ', PRISM_CACHE_HMAC_KEY='tmp-test-' * 5):
                with hg2_verification(root, 7, frozen):
                    meter = final_meter.get()
                    meter.begin()
                    meter.end(59999)
                with self.assertRaisesRegex(ValueError, 'hg2_cpu_minutes'):
                    with hg2_verification(root, 7, frozen):
                        final_meter.get().check(1)
                with self.assertRaisesRegex(ValueError, 'incomplete'):
                    with hg2_verification(root, 7, frozen):
                        final_meter.get().begin()
                with self.assertRaisesRegex(ValueError, 'interrupted'):
                    with hg2_verification(root, 7, frozen):
                        self.fail('unverified consumption was lost')

    def test_layer0_preserves_all_missing_obligations_and_unapproved_freeze(self):
        from tests.test_adversarial_p0_budget import _make_chip_repo
        from prism_runtime import hg2_chip
        from prism_runtime.oracle_runner import run_chip_dag
        from prism_runtime.chip_audit import audit_request
        from prism_core.canonical import canonical
        with TemporaryDirectory(dir='/tmp') as td:
            base = Path(td)
            root = base / 'chip'
            root.mkdir()
            head = _make_chip_repo(root)['head']
            report = run_chip_dag(root, head, head, allow_unfrozen_dry_run=True, artifacts_out=base/'art')
            self.assertFalse(report['freeze_verified'])
            items = [dict(id=f'Q{i}', obligation_id=f'contract:Q{i}', node='I_top', check='top_pex_sim',
                          summary=f'Test condition {i}') for i in range(14)]
            manifest = dict(schema='prism.hg1-manifest/v1', project='adversarial-demo', epoch=1,
                            commit_sha=head, plan_sha256=report['plan_sha256'], hg2_closure_items=items)
            (base/'dag').write_bytes(canonical(report))
            (base/'hg1').write_bytes(canonical(manifest))
            out = hg2_chip.build_layer0_from_dag(root, base/'dag', base/'hg1', artifacts_dir=base/'art',
                                                 spent_cpu_minutes=1)
            self.assertFalse(out['all_can_tapeout'])
            self.assertEqual(sum('unclosed_hg2_closure_item:' in b for b in out['hard_blockers']), 14)
            models = json.loads((root/'prism.json').read_bytes())['models']
            files = {'verify/a.py': b'# test', 'verify/other.py': b'private', 'design/x.py': b'private'}
            packet = audit_request(dict(layer0=out['layer0']), files, ['verify/a.py'], models, 'b'*40, 'a'*40)
            self.assertEqual(packet['facts']['omitted_sources'], ['verify/other.py'])
            self.assertEqual(packet['facts']['sources'], {'verify/a.py': '# test'})
            with self.assertRaises(ValueError):
                audit_request({}, files, ['design/x.py'], models, 'b'*40, 'a'*40)

    def test_measured_archive_and_readonly_review_with_no_release(self):
        from tests.test_adversarial_p0_budget import _make_chip_repo, _git
        from prism_runtime import hg2_chip, chip_inspection
        from prism_runtime.oracle_runner import run_chip_dag
        from prism_core.canonical import canonical
        from prism_runtime.review_layout import _contract_tables
        from prism_runtime.i18n import display_language
        from types import SimpleNamespace
        with TemporaryDirectory(dir='/tmp') as td:
            base = Path(td)
            root = base / 'chip'
            root.mkdir()
            _make_chip_repo(root)
            target = root/'governance/plan.json'
            plan = json.loads(target.read_bytes())
            plan['compute_budget']['hg2_cpu_minutes'] = 5
            c = make_plan()['design_contract']
            c['inspection'] = dict(node='I_top', schematic='candidate.sch', gds='final_gds.gds',
                                   dependencies=['block.sch', 'block.sym'])
            req = c['requirements']['R1']
            req.update(node='I_top', check='top_pex_sim', evidence='sweep.csv')
            items = [dict(id=f'Q{i}', node='I_top', check='top_pex_sim', summary=f'case {i}',
                          owner='test', source='design', evidence='sweep.csv', criterion='below limit', scope='tt')
                     for i in range(3)]
            c['obligations'] = items
            frozen_items = [dict(o, obligation_id='contract:'+o['id']) for o in items]
            plan['design_contract'] = c
            target.write_bytes(canonical(plan))
            program = root/'verify/run_integration.py'
            insert = """
extra = {}
if art_dir:
    out = Path(art_dir)
    arts['final_gds.gds'] = gds_sha
    def save(name, payload):
        (out/name).write_bytes(payload)
        arts[name] = hashlib.sha256(payload).hexdigest()
    save('candidate.sch', b'v {xschem version=3.4.5 file_version=1.2}\\nC {block.sym} 0 0 0 0 {name=x1}')
    save('block.sym', b'v {xschem version=3.4.5 file_version=1.2}\\nK {type=subcircuit}\\nL 4 0 0 10 10 {}')
    save('block.sch', b'v {xschem version=3.4.5 file_version=1.2}\\nN 0 0 10 0 {}')
    save('sweep.csv', b'59000,59001,59002,59003')
    bindings = dict(plan_sha256=os.environ['PRISM_EFFECTIVE_PLAN_SHA256'],
                    oracle_tree_sha256=os.environ['PRISM_ORACLE_TREE_SHA256'])
    closures = []
    for key, sha in obligations:
        closures.append(dict(bindings, obligation_id=key, obligation_sha256=sha, check='top_pex_sim',
                             evidence='sweep.csv', sha256=arts['sweep.csv'], result='Pass'))
        extra['closure:'+sha] = 'Pass'
    rows = {i: dict(valid=True, point=p, value=59000+int(i), file='sweep.csv', sha256=arts['sweep.csv'],
                    contract_sha256=rule_sha, idealizations=[]) for i,p in conditions.items()}
    doc = dict(bindings, node='I_top', schema='prism.review-measurements/v1', closures=closures,
               candidate_commit=os.environ['PRISM_CANDIDATE_COMMIT'], frozen_commit=os.environ['PRISM_FROZEN_COMMIT'],
               requirements={'R1': rows})
    save('prism_review.json', json.dumps(doc, sort_keys=True).encode())
"""
            config = ('conditions = ' + repr(req['conditions']) + '\nrule_sha = ' + repr(digest(req))
                      + '\nobligations = ' + repr([(it['obligation_id'], digest(it)) for it in frozen_items]))
            from tests.test_adversarial_p0_budget import _minimal_gds
            program.write_text(program.read_text().replace('b"TOP-GDS-" + rtl.encode("utf-8")',
                                                           repr(_minimal_gds('top', subcells=('block',)))))
            program.write_text(program.read_text().replace('print(json.dumps(', config + insert + '\nprint(json.dumps(')
                               .replace('"checks": {', '"checks": {**extra, '))
            (root/'verify/run_l1.py').write_text('print(' + repr(json.dumps(measured_g1())) + ')')
            _controls(root, plan)
            _git(root, 'add', '.')
            _git(root, 'commit', '-am', 'test: prepare review artifact generator')
            head = _git(root, 'rev-parse', 'HEAD')
            report = run_chip_dag(root, head, head, allow_unfrozen_dry_run=True, artifacts_out=base/'art')
            from prism_runtime.oracle_sandbox import run_l1_oracle
            observed = run_l1_oracle(root, head)
            manifest = dict(schema='prism.hg1-manifest/v1', project='adversarial-demo', epoch=1,
                            commit_sha=head, plan_sha256=digest(plan), hg2_closure_items=frozen_items,
                            design_contract=c, design_contract_sha256=digest(c), hg2_cpu_minutes=5,
                            g1_measurement=observed['measurement'])
            (base/'dag').write_bytes(canonical(report))
            (base/'hg1').write_bytes(canonical(manifest))
            def build():
                return hg2_chip.build_layer0_from_dag(root, base/'dag', base/'hg1', artifacts_dir=base/'art',
                                                       spent_cpu_minutes=1)
            out = build()
            self.assertFalse(out['all_can_tapeout'])  # unapproved dry run stays diagnostic
            self.assertFalse([b for b in out['hard_blockers'] if any(
                k in b for k in ('closure_item', 'R1:', 'inspection:', 'qualification'))])
            (base/'hg1').write_bytes(canonical(dict(manifest, g1_measurement=None)))
            self.assertTrue(any('qualification' in b for b in build()['hard_blockers']))
            (base/'hg1').write_bytes(canonical(manifest))
            review = out['layer0']['review_evidence']
            self.assertEqual(review['obligation_results'], {f'contract:Q{i}': 'closed' for i in range(3)})
            for lang in ('en', 'ja'):
                with display_language(lang):
                    self.assertIn('Q2', '\n'.join(_contract_tables(review, False)))
            args = SimpleNamespace(root=root, dag_report=base/'dag', hg1_manifest=base/'hg1',
                                   inspection_out=base/'inspect', artifacts_dir=base/'art')
            chip_inspection.package_review(args, out)
            for name in ('candidate.sch', 'final_gds.gds', 'block.sch', 'block.sym'):
                self.assertEqual((base/'inspect'/name).stat().st_mode & 0o777, 0o400)
                self.assertEqual((base/'inspect'/name).read_bytes(), (base/'art/I_top'/name).read_bytes())
            self.assertEqual(json.loads((base/'inspect/identity.json').read_bytes())['view'], c['inspection'])
            (base/'art/I_top/sweep.csv').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                build()

    def test_g1_real_control_path_and_submission(self):
        from tests.test_pre_hg1 import (_init_chip_repo, _sample_intent, _build_ralplan_from_evidence,
                                       _git, run_ralplan_evidence_pass, compile_hg1_pdr_bundle)
        with TemporaryDirectory(dir='/tmp') as td:
            root = Path(td) / 'chip'
            _init_chip_repo(root)
            install_contract(root)
            self.assertEqual(run_ralplan_evidence_pass(root)['status'], 'MECHANICAL_BLOCKED')
            script = root/'verify/run_work.py'
            script.write_text(script.read_text().replace(
                'recipe = ', 'if d.get("broken"): checks["drc"] = "Fail"\nrecipe = '))
            for work in ('W_analog', 'W_digital'):
                original = json.loads((root/f'workspace/cells/{work}/design.json').read_bytes())
                for variant in ('good', 'bad'):
                    path = root/f'verify/fixtures/{work}/{variant}/design.json'
                    path.parent.mkdir(parents=True)
                    path.write_text(json.dumps(dict(original, broken=variant == 'bad')))
            intent = _sample_intent()
            target = root/'governance/plan.json'
            plan = json.loads(target.read_bytes())
            c = plan['design_contract']
            m = measured_g1()
            for spec in intent['specifications']:
                if spec['tier'] != 'hard':
                    continue
                sid = spec['id']
                c['requirements'][sid] = dict(c['requirements']['R1'], **{
                    k: spec[k] for k in ('unit', 'limit_scaled', 'direction', 'scale')})
                c['qualification'][sid] = c['qualification']['R1']
                m['metrics'].update({key.replace('R1:', sid+':'): value for key, value in m['metrics'].items()
                                     if key.startswith('R1:')})
            target.write_text(json.dumps(plan))
            (root/'verify/run_l1.py').write_text(CONTROL + 'print(' + repr(json.dumps(m)) + ')')
            _git(root, 'add', '.')
            _git(root, 'commit', '-qm', 'test: independent fixture outcomes')
            ev = run_ralplan_evidence_pass(root, intent_spec=intent)
            self.assertEqual(ev['status'], 'EVIDENCE_READY', str(ev.get('blocked_reasons'))[:500])
            review = _build_ralplan_from_evidence(intent, ev)
            bundle = compile_hg1_pdr_bundle(root=root, intent_spec=intent, ralplan=review, output_dir=Path(td)/'out')
            self.assertTrue(bundle['manifest']['g1_measurement']['observed_controls'])
            self.assertEqual(bundle['manifest']['g1_measurement']['metrics'], m['metrics'])
            self.assertTrue(bundle['ssot']['freeze_allowed'])
            self.assertIn('W_analog/headroom', (Path(td)/'out/HG1_REVIEW.md').read_text())

    def test_amended_command_and_receipt_generation(self):
        from tests.test_pre_hg1 import _init_chip_repo
        from prism_runtime.oracle_runner import run_chip_dag, oracle_tree_digest
        from prism_runtime.git_snapshot import Revision
        from prism_runtime.oracle_amendment_runner import approve_oracle_amendment, amendment_signer_fingerprint
        from prism_core.oracle_amendment import AMENDMENT_SCHEMA
        from prism_core.dag import compile_dag
        from prism_runtime.documents import parse_dag
        with TemporaryDirectory(dir='/tmp') as td:
            root = Path(td) / 'chip'
            _init_chip_repo(root)
            script = root/'verify/run_work.py'
            script.write_text(script.read_text().replace(
                'recipe = ', 'if d.get("broken"): checks["drc"] = "Fail"\nrecipe = '))
            for work in ('W_analog', 'W_digital'):
                original = json.loads((root/f'workspace/cells/{work}/design.json').read_bytes())
                for variant in ('good', 'bad'):
                    path = root/f'verify/fixtures/{work}/{variant}/design.json'
                    path.parent.mkdir(parents=True)
                    path.write_text(json.dumps(dict(original, broken=variant == 'bad')))
            frozen = install_contract(root)
            files = Revision.at(root, frozen).read_head()
            plan = json.loads(files['governance/plan.json'])
            revised = deepcopy(plan)
            cmd = 'verify/repaired.py'
            target = revised['atomic_gates']['W_analog']
            old = target['oracle_cmd']
            target['oracle_cmd'] = cmd
            (root / cmd).write_bytes(files[old])
            (root / old).write_text("raise SystemExit('old command executed')\n")
            for gate in revised['atomic_gates'].values():
                if gate['oracle_cmd'] == old:
                    gate['oracle_cmd'] = cmd
            (root / 'governance/plan.json').write_text(json.dumps(revised))
            def git(*args):
                return subprocess.check_output(['git', '-c', 'user.name=T', '-c', 'user.email=t@example.invalid',
                                                *args], cwd=root, text=True).strip()
            git('add', '.')
            git('commit', '-qm', 'synthetic verification change')
            revision = git('rev-parse', 'HEAD')
            folder = Path(td) / 'signed'
            fp = amendment_signer_fingerprint(folder)
            record = dict(schema=AMENDMENT_SCHEMA, epoch=1, amendment_id='repair', frozen_commit=frozen,
                          changed_files=[cmd, old, 'governance/plan.json'], affected_works=['W_analog'],
                          base_oracle_tree_sha256=oracle_tree_digest(files),
                          new_oracle_tree_sha256=oracle_tree_digest(Revision.at(root, revision).read_head()),
                          estimated_reverify_cpu_minutes=1, direction='bugfix', reason='temporary fixture')
            approve_oracle_amendment(folder, record, dag_nodes=compile_dag(parse_dag(files['governance/dag.yaml'])),
                                     plan=plan, base_plan=plan, new_plan=revised, expected_signer_fingerprint=fp)
            cache = Path(td) / 'receipts.json'
            run_chip_dag(root, frozen, frozen, allow_unfrozen_dry_run=True, receipts_out=cache)
            opts = dict(allow_unfrozen_dry_run=True, amendments_folder=folder, expected_signer_fingerprint=fp,
                        amended_oracle_revision=revision, receipts_in=cache)
            first = run_chip_dag(root, frozen, frozen, receipts_out=cache, **opts)
            self.assertIn('W_analog', first['executed_works'])
            self.assertEqual(first['effective_plan_sha256'], digest(revised))
            self.assertTrue(first['requalification']['observed_controls'])
            second = run_chip_dag(root, frozen, frozen, **opts)
            self.assertIn('W_analog', second['reused_works'])
            (root / 'governance/plan.json').write_text(json.dumps(plan))
            git('commit', '-qam', 'wrong plan, same oracle tree')
            opts['amended_oracle_revision'] = git('rev-parse', 'HEAD')
            with self.assertRaisesRegex(ValueError, 'signed plan'):
                run_chip_dag(root, frozen, frozen, **opts)
