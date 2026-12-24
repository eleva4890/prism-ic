from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.mock import design
from prism_fixtures import FRONT, OTHER, bind_fixture, commit, create_chip, git, simulate_pass
from prism_core.budget import aggregate, contract_ports, initial_budget
from prism_core.canonical import canonical, digest
from prism_runtime.cli import main
from prism_core.dag import compile_dag
from prism_core.merkle import audit_budget, evaluate
from prism_runtime.audit import audit_project
from prism_runtime.documents import load_dag, load_json, parse_quantities
from prism_runtime.gate import DAG, HISTORY, PLAN, gate_check, load_project
from prism_runtime.git_snapshot import Source


class BudgetMathTests(unittest.TestCase):
    def test_sum_and_rss_conservation_use_exact_comparisons(self):
        self.assertEqual(aggregate('power_uw', [1, 3], 4)['remaining_floor'], 0)
        self.assertEqual(aggregate('power_uw', [2, 3], 4)['remaining_floor'], -1)
        self.assertFalse(aggregate('noise_uv', [36, 48], 60)['over'])
        self.assertEqual(aggregate('noise_uv', [30, 38], 60), {
            'used_ceil': 49, 'remaining_floor': 11, 'over': False,
            'sum_squares': '2344', 'remaining_squared': '1256'})
        # A floating-point sqrt could round the one-unit variance excess away.
        almost = aggregate('noise_uv', [10**9, 1], 10**9)
        self.assertTrue(almost['over'])
        self.assertEqual(almost['remaining_squared'], '-1')
        self.assertEqual(almost['remaining_floor'], -1)
        with self.assertRaises(ValueError):
            aggregate('power_uw', [2**53 - 1, 1], 2**53 - 1)

    def test_strict_yaml_and_plan_coverage(self):
        directory = Path(__file__).parents[1] / 'prism_runtime/templates'
        dag = load_dag(directory / 'dag.yaml')
        nodes = compile_dag(dag)
        raw = (directory / 'budget.yaml').read_bytes()
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            parse_quantities(raw + b'epoch: 1\n')
        for text in [b'01', b'-1', b'1.0', b'false', b'"32"', b'.inf', b'1_000']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                contract_ports(parse_quantities(raw.replace(b'noise_uv: 32', b'noise_uv: ' + text)), nodes, 1)
        for change in [lambda p: p.update(epoch=2), lambda p: p.update(max_eco_per_pair=3),
                       lambda p: p['rules'].update(area_um2='RSS'), lambda p: p['rules'].update(noise_uv='Sum'),
                       lambda p: p['estimates'].pop('W_qualifier'), lambda p: p['allocations'].update(extra={}),
                       lambda p: p['allocations']['W_frontend'].pop('noise_uv'),
                       lambda p: p['total'].update(power_uw=True), lambda p: p['total'].update(area_um2=0),
                       lambda p: p.update(eco_history=[['W_qualifier', 'W_qualifier']]),
                       lambda p: p.update(eco_history=[['W_qualifier', 'unknown']])]:
            plan = parse_quantities(raw)
            change(plan)
            with self.assertRaises(ValueError):
                contract_ports(plan, nodes, 1)

    def test_missing_check_input_or_wrong_allocation_edge_cannot_hide_a_block(self):
        directory = Path(__file__).parents[1] / 'prism_runtime/templates'
        plan = parse_quantities((directory / 'budget.yaml').read_bytes())
        for index in [-1, -2, -3]:
            dag = load_dag(directory / 'dag.yaml')
            dag['edges'].pop(index)
            with self.assertRaisesRegex(ValueError, 'A_budget_check'):
                contract_ports(plan, compile_dag(dag), 1)
        dag = load_dag(directory / 'dag.yaml')
        dag['edges'][-4]['port'] = 'W_frontend'
        with self.assertRaisesRegex(ValueError, 'binding'):
            contract_ports(plan, compile_dag(dag), 1)


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix='prism-audit-test-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'
        self.base = create_chip(self.root)
        self.run = self.folder / 'attempt'
        self.initial_allocations = parse_quantities((self.root / PLAN).read_bytes())['allocations']

    def cli(self, *args):
        out = StringIO()
        pin = ['--evidence-sha256', self.pin] if args and hasattr(self, 'pin') else []
        with redirect_stdout(out):
            rc = main(['budget-audit', '--root', str(self.root), '--json', *pin, *map(str, args)])
        return rc, json.loads(out.getvalue())

    def accept_sibling(self):
        sibling = self.folder / 'sibling'
        gate_check(self.root, self.base, 'W_qualifier', output=sibling)
        (self.root / HISTORY).write_bytes((sibling / 'passes.json').read_bytes())
        self.base = commit(self.root, 'accept mock sibling')

    def run_frontend(self, fingers):
        (self.root / FRONT).write_bytes(canonical(design(fingers)))
        commit(self.root, 'frontend candidate')
        report = gate_check(self.root, self.base, 'W_frontend', output=self.run)
        self.pin = report['evidence_sha256']
        return report

    def plan_change(self, change):
        plan = parse_quantities((self.root / PLAN).read_bytes())
        change(plan)
        (self.root / PLAN).write_bytes(canonical(plan))
        self.base = commit(self.root, 'mock plan update')
        if plan['allocations'] == self.initial_allocations and not plan['eco_history']:
            bind_fixture(self.root, self.base)

    def test_estimates_then_one_receipt_then_all_measured_and_replay(self):
        rc, initial = self.cli()
        self.assertEqual((rc, initial['check'], initial['flags']), (0, 'Pending', []))
        self.assertEqual(initial['forecast']['area_um2']['used_ceil'], 1400)
        self.assertEqual(initial['allocated']['noise_uv']['remaining_squared'], '0')
        self.assertFalse(initial['all_measured'])
        self.accept_sibling()
        rc, mixed = self.cli()
        self.assertEqual(rc, 0)
        self.assertEqual(mixed['blocks']['W_qualifier']['measured']['power_uw'], 70)
        self.assertIsNone(mixed['blocks']['W_frontend']['measured'])
        self.assertEqual(mixed['forecast']['area_um2']['used_ceil'], 1380)
        result = self.run_frontend(20)
        with patch('adapters.mock.run', side_effect=AssertionError('must not rerun EDA')):
            rc, full = self.cli('--gate', self.run)
        self.assertEqual((rc, full['check'], full['all_measured']), (0, 'Pass', True))
        self.assertEqual(full, load_json(self.run / 'BudgetAudit.json'))
        self.assertEqual(digest(full), result['budget_audit']['sha256'])
        self.assertEqual(full['blocks']['W_frontend']['slack']['power_uw'], 13)
        self.assertEqual(full['forecast']['power_uw']['remaining_floor'], 23)
        self.assertEqual(full['forecast']['noise_uv']['remaining_floor'], 11)
        self.assertEqual(full['forecast']['noise_uv']['sum_squares'], '2344')
        self.assertFalse(full['can_promote'] or full['can_apply_eco'])
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')
        self.assertNotIn('W_frontend', load_json(self.root / HISTORY)['records'])

    def test_budget_receipt_replays_conservation_and_cannot_bypass_a_stale_work(self):
        self.accept_sibling()
        self.run_frontend(20)
        dag = load_dag(self.root / DAG)
        history = load_json(self.run / 'passes.json')
        snapshot = load_json(self.run / 'snapshot.json')
        self.assertEqual(evaluate(dag, snapshot, history)['nodes']['A_budget_check']['status'], 'Valid')
        changed = deepcopy(snapshot)
        changed['nodes']['W_frontend']['design_sha256'] = digest('new design bytes')
        self.assertEqual(evaluate(dag, changed, history)['nodes']['A_budget_check']['status'], 'Stale')
        receipt = history['records']['A_budget_check']
        receipt['evidence']['plan']['total']['power_uw'] += 1
        receipt['evidence_sha256'] = digest(receipt['evidence'])
        with self.assertRaisesRegex(ValueError, 'plan mismatch'):
            evaluate(dag, snapshot, history)

    def test_stale_falls_back_to_estimate_never_a_donor(self):
        self.accept_sibling()
        (self.root / OTHER).write_bytes(canonical(design(17, 30)))
        self.base = commit(self.root, 'sibling changed since receipt')
        self.run_frontend(25)
        rc, report = self.cli('--exhausted', self.run)
        self.assertEqual(rc, 1)
        donor = report['blocks']['W_qualifier']
        self.assertIn('stale:W_qualifier', report['flags'])
        self.assertIsNone(donor['measured'])
        self.assertEqual(donor['effective'], donor['estimate'])
        self.assertEqual(report['eco'][0]['possible_donors'], [])
        self.assertEqual(report['eco'][0]['route'], 'rebudget_review')

    def test_exhausted_trial_is_separate_from_accepted_usage(self):
        self.accept_sibling()
        self.run_frontend(25)
        current = audit_project(self.root)
        rc, report = self.cli('--exhausted', self.run)
        self.assertEqual((rc, report['check']), (1, 'Pending'))
        self.assertEqual(report['forecast'], current['forecast'])
        self.assertEqual(report['exhausted']['forecast']['power_uw']['used_ceil'], 178)
        self.assertIsNone(report['blocks']['W_frontend']['measured'])
        signal, = report['eco']
        self.assertEqual(signal['deficit']['i_tx_ua'], 5)
        self.assertEqual(signal['deficit']['power_uw'], 8)
        self.assertEqual(signal['possible_donors'], ['W_qualifier'])
        self.assertEqual(signal['route'], 'slack_transfer_candidate')
        self.assertFalse(report['can_apply_eco'])
        self.assertFalse((self.run / 'passes.json').exists())
        self.assertEqual(self.cli('--gate', self.run)[0], 2)

    def install_pair_history(self, count):
        pair = ['W_qualifier', 'W_frontend']
        self.plan_change(lambda p: p.update(eco_history=[pair if i % 2 == 0 else pair[::-1] for i in range(count)]))
        # Pair history is part of C_budget identity, not a free-standing counter.
        self.assertEqual(self.cli()[0], 2)
        dag = load_dag(self.root / DAG)
        files = Source.open(self.root, self.base).read_head()
        current, _, history, _ = load_project(compile_dag(dag), files, self.base)
        simulate_pass(dag, current, history, 'C_budget')
        (self.root / HISTORY).write_bytes(canonical(history))
        self.base = bind_fixture(self.root, commit(self.root, 'test-only plan with pair history'))

    def test_invalid_pair_history_prevents_pass_even_if_all_work_fits(self):
        self.install_pair_history(3)
        flag = 'pair_limit_exceeded:W_frontend:W_qualifier'
        plan = parse_quantities((self.root / PLAN).read_bytes())
        self.assertEqual(initial_budget(plan, plan['estimates'])['flags'], [flag])
        self.accept_sibling()
        outcome = self.run_frontend(20)
        audit = load_json(self.run / 'BudgetAudit.json')
        self.assertTrue(audit['all_measured'])
        self.assertEqual((audit['check'], audit['flags'], audit['eco']), ('Fail', [flag], []))
        self.assertNotIn('A_budget_check', load_json(self.run / 'passes.json')['records'])
        self.assertEqual(outcome['eco_event']['route'], 'pair_limit_review')
        self.assertTrue(outcome['eco_event']['human_review_required'])

    def test_pair_limit_counts_both_directions(self):
        self.accept_sibling()
        self.install_pair_history(2)
        self.run_frontend(25)
        signal, = audit_project(self.root, exhausted=self.run, evidence_sha=self.pin)['eco']
        self.assertEqual(signal['possible_donors'], [])
        self.assertEqual(signal['pair_limit_reached'], ['W_qualifier'])
        self.assertEqual(signal['route'], 'pair_limit_review')
        self.assertTrue(signal['human_review_required'])

    def test_variance_not_scalar_slack_controls_donor_eligibility(self):
        self.accept_sibling()
        # Donor amplitude slack = 10, but 46² + 38² fits and 47² + 38² does not.
        self.plan_change(lambda p: p['estimates']['W_frontend'].update(noise_uv=46))
        ok = audit_project(self.root)
        self.assertEqual(ok['eco'][0]['possible_donors'], ['W_qualifier'])
        self.plan_change(lambda p: p['estimates']['W_frontend'].update(noise_uv=47))
        bad = audit_project(self.root)
        self.assertEqual(bad['eco'][0]['possible_donors'], [])
        self.assertIn('forecast_over:noise_uv', bad['flags'])
        self.assertEqual(bad['check'], 'Fail')

    def test_estimate_anomaly_is_local_to_budget_not_a_work_failure(self):
        self.plan_change(lambda p: p['estimates']['W_qualifier'].update(area_um2=1900))
        report = self.run_frontend(20)
        self.assertEqual(report['result'], 'Pass')
        self.assertEqual(report['budget_audit']['check'], 'Fail')
        rc, audit = self.cli('--gate', self.run)
        self.assertEqual(rc, 1)
        self.assertIn('forecast_over:area_um2', audit['flags'])
        self.assertEqual(audit['eco'][0]['route'], 'system_review')
        self.assertTrue(audit['eco'][0]['human_review_required'])

    def test_negative_slack_can_fit_unallocated_capacity(self):
        self.plan_change(lambda p: p['estimates']['W_frontend'].update(area_um2=925))
        rc, report = self.cli()
        self.assertEqual((rc, report['blocks']['W_frontend']['slack']['area_um2']), (1, -25))
        self.assertEqual(report['eco'][0]['route'], 'unallocated_capacity')
        self.assertFalse(report['can_apply_eco'])

    def test_tampered_artifacts_wrong_revision_and_dirty_input_block_audit(self):
        self.run_frontend(20)
        for filename in ['passes.json', 'trace.json', 'EvidenceRecord.json', 'BudgetAudit.json']:
            path = self.run / filename
            data = path.read_bytes()
            path.write_bytes(data + b' ')
            rc, report = self.cli('--gate', self.run)
            self.assertEqual((rc, report['result']), (2, 'Blocked'))
            path.write_bytes(data)
        (self.root / FRONT).write_bytes(canonical(design(19)))
        self.assertEqual(self.cli()[0], 2)
        commit(self.root, 'different revision')
        self.assertEqual(self.cli('--gate', self.run)[0], 2)

    def test_even_a_wholly_regenerated_bundle_must_match_the_external_measurement(self):
        from prism_runtime.gate import verify_work
        self.run_frontend(20)
        with self.assertRaisesRegex(ValueError, 'external gate-check'):
            audit_project(self.root, gate=self.run)
        raw = load_json(self.run / 'trace.json')
        raw['corners']['tt']['samples_mv'][1] += 1
        _, files, _ = verify_work(Source.open(self.root, self.base), 'W_frontend', trace=canonical(raw))
        for key, blob in files.items():
            (self.run / key).write_bytes(blob)
        with self.assertRaisesRegex(ValueError, 'external gate-check pin'):
            audit_project(self.root, gate=self.run, evidence_sha=self.pin)

    def test_rehashed_manifest_cannot_hide_a_forged_projection(self):
        self.run_frontend(20)
        manifest = self.run / 'ReviewManifest.json'
        for key in ['waveform.html', 'GateResult.json', 'BudgetAudit.json']:
            path = self.run / key
            original = path.read_bytes()
            path.write_bytes(original + b' ')
            data = load_json(manifest)
            data['sha256'][key] = sha256(path.read_bytes()).hexdigest()
            manifest.write_bytes(canonical(data))
            self.assertEqual(self.cli('--gate', self.run)[0], 2)
            path.write_bytes(original)
            data['sha256'][key] = sha256(original).hexdigest()
            manifest.write_bytes(canonical(data))
        self.assertEqual(self.cli('--gate', self.run)[0], 0)

    def test_non_budget_failure_and_fast_check_cannot_trigger_eco(self):
        gate_check(self.root, self.base, 'W_frontend', fast=True, output=self.folder / 'fast')
        self.assertEqual(self.cli('--exhausted', self.folder / 'fast')[0], 2)
        self.run_frontend(5)  # final voltage and noise fail together
        self.assertEqual(self.cli('--exhausted', self.run)[0], 2)

    def test_inconsistent_budget_is_not_repaired_by_ignoring_an_axis(self):
        self.plan_change(lambda p: p['allocations']['W_frontend'].update(noise_uv=37))
        self.assertEqual(self.cli()[0], 2)  # C_budget itself has not re-passed.
        files = Source.open(self.root, self.base).read_head()
        dag = load_dag(self.root / DAG)
        snapshot, _, history, plan = load_project(compile_dag(dag), files, self.base)
        simulate_pass(dag, snapshot, history, 'C_budget')
        args = dag, snapshot, history, plan
        saved = deepcopy(args)
        report = audit_budget(*args)
        self.assertEqual(args, saved)
        self.assertIn('allocation_over:noise_uv', report['flags'])
        self.assertFalse(report['forecast']['noise_uv']['over'])
        self.assertEqual(report['check'], 'Fail')
        plan['total']['power_uw'] += 1
        with self.assertRaisesRegex(ValueError, 'plan mismatch'):
            audit_budget(*args)
