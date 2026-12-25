"""M9 A. Test-only coordinator. No chip, registration, API or measurement input accepted."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli/tests'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli/tests_legacy'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_bank
import test_dac_diagnostics as diagnostics
import test_epoch
import test_hg2 as release
import test_hg2_ceremony as signatures
import test_undine_work as works
from e2e_record import Run
from examples import dac_pvt as pvt
from prism_core import bank_gates, dac_gates, dac_work, epoch, hg2
from prism_core.canonical import canonical, digest
from prism_fixtures import commit, git
from prism_runtime import bank_acceptance, epoch as lab, hg2_review
from prism_runtime.documents import load_json

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = ROOT/'docs/epoch-protocol.json'
CHECKS = {
    'hg1': [
        'test_trustful.TrustfulTests.test_local_signature_manual_freeze_work_and_revocation',
        'test_undine_ci.UndineCITests.test_old_profile_is_read_only_even_with_valid_signed_approval',
        'test_undine_ci.UndineCITests.test_partial_record_or_sequence_gap_blocks_history',
        'test_undine_ci.UndineCITests.test_wrong_runner_receipt_manifest_or_replay_blocks_checkpoint',
    ],
    'work': [
        'test_undine_work.WorkTests.test_scope_contract_ancestry_and_evidence',
        'test_undine_work.WorkTests.test_replay_stale_and_revoke',
        'test_undine_work.WorkTests.test_drift_after_measurement_cannot_publish_evidence',
    ],
    'pvt': ['test_dac_diagnostics.PvtTests.test_missing_duplicate_foreign_and_extra_samples_fail_closed'],
    'search': ['test_dac_diagnostics.DriverTests.test_order_ties_dominance_and_fail_closed'],
    'atomic': [
        'test_hg2.HG2Tests.test_lvs_requires_bound_design_environment_and_both_masks',
        'test_hg2.HG2Tests.test_every_atomic_check_stops_the_chain_even_with_a_matching_ci_digest',
        'test_hg2.HG2Tests.test_changed_measurements_invalidate_ci_and_update_only_the_affected_port',
    ],
    'integration': [
        'test_hg2.HG2Tests.test_tile_and_budget_are_recomputed',
        'test_dac_diagnostics.TileTests.test_areas_count_union_once_and_round_only_at_the_budget_boundary',
        'test_budget.AuditTests.test_stale_falls_back_to_estimate_never_a_donor',
    ],
    'eco': [
        'test_bank.BudgetTests.test_mode_overlap_even_when_individual_works_pass',
        'test_bank.BudgetTests.test_refusal_partial_failure_and_conflict',
    ],
    'can_tapeout': [
        'test_hg2.HG2Tests.test_missing_ci_changed_subject_and_reference_do_not_export_ports',
        'test_hg2.HG2Tests.test_bind_all_files_scope_and_live_pins',
        'test_hg2.HG2Tests.test_shipment_only_conditions_cannot_authorize_or_erase_physical_checks',
        'test_hg2.HG2Tests.test_neither_reference_nor_preview_can_be_relabelled_for_production',
    ],
    'hg2': [
        'test_hg2_ceremony.CeremonyTests.test_local_history_rechecked_at_each_signature_and_shipping_boundary',
        'test_hg2_ceremony.CeremonyTests.test_independent_job_switch_stops_at_all_five_review_boundaries',
        'test_hg2_ceremony.CeremonyTests.test_disconnect_or_refusal_never_replaces_a_verified_hold',
        'test_hg2_ceremony.CeremonyTests.test_last_check_uses_current_verified_decision_and_the_actual_bytes',
    ],
    'packet': [
        'test_epoch.EpochTests.test_no_imputation_or_rounding_down',
        'test_epoch.EpochTests.test_retired_lesson_cannot_be_relabelled',
    ],
    'epoch': [
        'test_epoch.EpochTests.test_duplicate_or_dependent_ballot_and_veto',
        'test_epoch.EpochTests.test_no_carry_over_or_modified_draft',
    ],
    'comparison': ['test_epoch.EpochTests.test_protocol_and_fail_closed_comparison'],
}


def check(name):
    # Never let a second test's HOME, services or patched adapter touch the live scenario.
    code = subprocess.run([sys.executable, '-IB', __file__, '--check', name], cwd=ROOT).returncode
    if code == 77:
        raise unittest.SkipTest(name)
    if code:
        raise RuntimeError(name)


def revision():
    if git(ROOT, 'status', '--porcelain'):
        raise ValueError('expected clean engine checkout')
    book = (ROOT/'BOOTSTRAP.md').read_bytes()
    pins = dict(re.findall(r'^export PRISM_(ENGINE|CI)_SHA=([a-f0-9]{40})$', book.decode(), re.M))
    return dict(engine_sha=git(ROOT, 'rev-parse', 'HEAD'), bootstrap_sha256=sha256(book).hexdigest(),
                installed_engine_pin=pins['ENGINE'], installed_ci_pin=pins['CI'],
                workflow_sha256=sha256((ROOT/'.github/workflows/regression.yml').read_bytes()).hexdigest(),
                protocol_sha256=sha256(PROTOCOL.read_bytes()).hexdigest())


def fixed(probe):
    row = diagnostics.sample(probe)
    values = row['metrics']
    # Make a swapped corner visible even when all electrical screens pass.
    corner, mv, temp = probe['case']
    current = 200 + {'tt': 0, 'ss': 1000, 'ff': 2000}[corner] + mv-1710 + temp + (4-probe['driver_n_um'])
    values['supply_abs_peak_na'] = current+1
    for sample in values['samples']:
        sample.update(out_uv=sample['code']*112500, idd_na=current)
    values['meas_uv'] = [s['out_uv'] for s in values['samples'][1::2]]
    return row


def parallel(indices, lanes, *, width):
    probes = pvt.plan(width)[1]
    with ThreadPoolExecutor(max_workers=lanes) as pool:
        futures = {i: pool.submit(fixed, probes[i]) for i in reversed(indices)}
        for index, future in futures.items():
            yield index, future.result()


class Scenario(unittest.TestCase):
    """Keep one real temporary Git, owner and ledger through both HG2 decisions."""

    def hg1(self, inputs):
        self.assertEqual(inputs, {})
        self.release = signatures.FrozenReleaseTests()
        self.addCleanup(self.release.doCleanups)
        self.case, self.bridge, self.owner, self.anchor = self.release.freeze()
        self.chip = self.bridge.chip
        self.assertEqual(self.owner['repo_id'], 123)
        state = self.bridge.work_status(0)
        self.assertTrue(state['work_released'])
        self.assertEqual(state['freeze_sha256'], digest(load_json(self.chip.frozen)))
        return dict(base=git(self.chip.root, 'rev-parse', 'HEAD'), freeze_sha256=state['freeze_sha256'],
                    owner_sha256=digest(self.owner), mode='strict', work='W_dac')

    def work(self, inputs):
        worker = works.WorkTests()
        self.addCleanup(worker.doCleanups)
        worker.attach(self.chip)
        self.assertEqual(worker.base, inputs['hg1']['base'])
        self.assertEqual(digest(load_json(self.chip.frozen)), inputs['hg1']['freeze_sha256'])
        receipt, refs, _, screen = worker.replay(2)
        self.assertEqual(screen['work_result'], 'Unverified')
        audit = worker.cli('--status')['source_audit']
        self.assertEqual(audit['head'], refs[5])
        self.assertEqual(audit['design_sha256'], digest(load_json(worker.path)))
        return dict(receipt_sha256=receipt[-1], head=refs[3], test_merge=refs[5], result=screen['work_result'],
                    design_sha256=audit['design_sha256'], source_sha256=digest(audit))

    def pvt(self, inputs):
        work = inputs['work']
        receipt = load_json(self.chip.temp/'local/MeasurementReceipt.json')
        self.assertEqual(digest(receipt), work['receipt_sha256'])
        self.assertEqual(receipt['head_sha'], work['head'])
        self.assertEqual(receipt['freeze_sha256'], inputs['hg1']['freeze_sha256'])
        self.assertEqual(receipt['screen']['design_sha256'], work['design_sha256'])
        self.assertEqual(git(self.chip.root, 'rev-parse', 'HEAD'), work['test_merge'])
        self.assertEqual(digest(self.bridge.work_status(0)['source_audit']), work['source_sha256'])
        reports = {}
        self.samples = {}
        for width in (2, 4):
            build, probes, meta = pvt.plan(width)
            if width == 2:
                self.assertEqual(meta['design_sha256'], work['design_sha256'])
            self.assertEqual(meta['contract_sha256'], sha256((self.chip.root/pvt.SPEC).read_bytes()).hexdigest())
            self.assertEqual(self.bridge.work_status(0)['source_audit']['contract_sha256'],
                             load_json(self.chip.frozen)['contract_sha256'])
            samples = self.samples[width] = list(map(fixed, probes))
            with redirect_stderr(StringIO()), patch.object(pvt, 'measure', side_effect=fixed):
                serial = pvt.characterize(width=width)
                self.assertEqual(len(serial['cases']), 27)
                self.assertEqual(serial['worst']['max_static_na']['cases'], [['ff', 1890, 70]])
                self.assertFalse(serial['can_promote'] or serial['can_tapeout'])
                with patch.object(pvt, 'parallel', parallel):
                    self.assertEqual(pvt.characterize(4, width=width), serial)

                def stop(indices, lanes, *, width):
                    yield 1, samples[1]
                    yield 0, samples[0]
                    raise KeyboardInterrupt

                cache = self.chip.temp/f'pvt-{width}'
                with patch.object(pvt, 'parallel', stop), self.assertRaises(KeyboardInterrupt):
                    pvt.characterize(4, cache, width=width)
                with patch.object(pvt, 'measure', side_effect=fixed) as measure:
                    self.assertEqual(pvt.characterize(1, cache, True, width=width), serial)
                    self.assertEqual(measure.call_count, 25)
            self.assertEqual(pvt.assemble(build, probes, meta, samples), serial)
            for bad in (samples[:-1], samples[:-1]+samples[:1]):
                with self.assertRaises(ValueError):
                    pvt.assemble(build, probes, meta, bad)
            reports[str(width)] = dict(cases=27, resumed=25, samples_sha256=digest(samples),
                                       screen=serial['electrical_screen'], max_static_na=serial['worst']['max_static_na'],
                                       comparison_sha256=serial['comparison_sha256'], worst_sha256=digest(serial['worst']))
        return reports

    def search(self, inputs):
        records = {}
        for width, samples in self.samples.items():
            build, probes, meta = pvt.plan(width)
            report = pvt.assemble(build, probes, meta, samples)
            self.assertEqual(report['comparison_sha256'], inputs['pvt'][str(width)]['comparison_sha256'])
            self.assertEqual(digest(samples), inputs['pvt'][str(width)]['samples_sha256'])
            index = [p['case'] for p in probes].index(report['nominal'])
            records[width] = samples[index]['metrics']
        ranking = dac_work.compare_drivers(build, records)
        self.assertEqual(ranking, dac_work.compare_drivers(build, dict(reversed(records.items()))))
        self.assertEqual(ranking['pareto_um'], [4])
        for guard in ({'veto': True}, {'remaining': 1}):
            self.assertIsNone(dac_work.compare_drivers(build, records, **guard)['suggested_um'])
        width = ranking['suggested_um']
        design = pvt.plan(width)[2]['design']
        self.assertEqual(design, self.case['tile']['scope']['design'])
        # Bind the separate buffer archive through the commit that HG2 will actually sign.
        self.env = load_json(PROTOCOL)['environment']
        with patch.object(test_bank, 'ENV', self.env):
            proposal = bank_acceptance.stage(bank_gates.initial(), test_bank.collection())
            self.history = test_epoch.fixture(allocation=proposal['candidate']['allocations'][epoch.WORK])
        pin = digest(self.history)
        git(self.chip.root, 'switch', '-q', '--detach', inputs['work']['head'])
        (self.chip.root/dac_work.DESIGN).write_bytes(canonical(design))
        head = commit(self.chip.root, f'prism.bank-next-epoch/v1 {pin}')
        return dict(head=head, design_sha256=digest(design), history_sha256=pin, width_um=width,
                    pareto_um=ranking['pareto_um'], reason=ranking['reason'], ranking_sha256=digest(ranking))

    def assess(self):
        return hg2.assess(**self.case, now=release.NOW, grant=self.args['grant'])

    def atomic(self, inputs):
        selected = inputs['search']
        head = selected['head']
        self.assertEqual(git(self.chip.root, 'rev-parse', 'HEAD'), head)
        self.assertEqual(git(self.chip.root, 'rev-parse', 'HEAD^'), inputs['work']['head'])
        self.args, source, self.dispatch = self.release.bind_release(self.case, self.bridge, self.owner, head)
        self.assertEqual(source['design_sha256'], selected['design_sha256'])
        self.assertEqual(self.case['candidate']['freeze_sha256'], inputs['hg1']['freeze_sha256'])
        tile = self.case['tile']
        scope = tile['scope']
        self.assertEqual(scope['gds_sha256'], self.case['candidate']['files']['gds'])
        self.assertEqual(digest(scope['design']), selected['design_sha256'])
        self.assertEqual(len(tile['observations']), 27)
        with self.assertRaises(ValueError):
            dac_work.tile_integration(self.case['build'], scope, tile['observations'][:2])
        with self.assertRaises(ValueError):
            dac_work.tile_integration(self.case['build'], dict(scope, gds_sha256=digest('different')),
                                      tile['observations'])
        brief = self.assess()
        work = brief['nodes']['W_dac']
        self.assertEqual(work['status'], 'Valid')
        return dict(head=head, gds_sha256=scope['gds_sha256'], observations=27, partial_rejected=True,
                    tile_sha256=digest(tile), projection_sha256=brief['result_sha256'],
                    work_key=work['verification_key'], ports=work['ports'])

    def integration(self, inputs):
        atomic = inputs['atomic']
        self.assertEqual(atomic['tile_sha256'], digest(self.case['tile']))
        brief = self.assess()
        self.assertEqual(atomic['projection_sha256'], brief['result_sha256'])
        nodes = brief['nodes']
        self.assertEqual(atomic['work_key'], nodes['W_dac']['verification_key'])
        self.assertEqual(atomic['ports']['budget'], nodes['A_budget_check']['inputs']['W_dac.budget'])
        self.assertEqual(atomic['ports']['voltage'], nodes['I_dac']['inputs']['W_dac.voltage'])
        self.assertEqual(brief['budget']['status'], 'Pass')
        states = {node: nodes[node]['status'] for node in dac_gates.CHAIN}
        self.assertEqual(states, dict.fromkeys(('W_dac', 'A_budget_check', 'I_dac'), 'Valid'))
        return dict(nodes_sha256=digest(nodes), states=states, budget_sha256=digest(brief['budget']))

    def eco(self, inputs):
        # A separate bank, never a decomposition of the DAC. Link only its W_clock observation.
        self.assertEqual(digest(self.history), inputs['search']['history_sha256'])
        with TemporaryDirectory() as folder, patch.object(test_bank, 'ENV', self.env):
            root = Path(folder)
            git(root, 'init', '-q')
            records = test_bank.collection()
            designs = {k: r['source'] for k, r in records.items()}
            (root/'bank.json').write_bytes(canonical(designs))
            head = commit(root, 'isolated three-work bank')
            replayed = []

            def replay(source):
                self.assertEqual(source, designs[source['work']])
                replayed.append(source['work'])
                return test_bank.sample(source)

            report = bank_acceptance.exercise(test_bank.sample, replay, head)
            self.assertEqual(git(root, 'status', '--porcelain'), '')
        proposal = report['proposal']
        self.assertEqual(proposal['level'], 1)
        self.assertEqual(self.history['budget'], proposal['candidate']['allocations'][epoch.WORK])
        self.assertEqual(proposal['candidate']['total'], bank_gates.initial()['total'])
        self.assertEqual(proposal['candidate']['reserve'], bank_gates.initial()['reserve'])
        self.assertCountEqual(replayed[-2:], bank_acceptance.PAIR)
        states = {k: report['expired']['nodes'][k]['status'] for k in records}
        self.assertEqual(states, dict(W_clock='Stale', W_reset='Stale', W_enable='Valid'))
        self.assertFalse(report['can_promote'] or report['can_tapeout'])
        self.assertEqual(report['after']['nodes'][bank_gates.FINAL]['status'], 'Valid')
        pin = report['measurements'][epoch.WORK]['key']
        self.assertEqual(pin, digest(self.history['observations'][2]['original']))
        return dict(head=head, transfer=proposal['level'], expired=states, remeasured=replayed[-2:],
                    clock_sha256=pin, report_sha256=digest(report))

    def can_tapeout(self, inputs):
        brief = self.assess()
        self.assertEqual(inputs['integration']['nodes_sha256'], digest(brief['nodes']))
        self.assertEqual(inputs['integration']['budget_sha256'], digest(brief['budget']))
        self.assertEqual(inputs['atomic']['head'], brief['candidate']['head'])
        self.assertTrue(brief['can_tapeout'])
        for key in hg2.REQUIRED:
            broken = deepcopy(self.case)
            del broken['receipts'][key]
            self.assertFalse(hg2.assess(**broken, now=release.NOW, grant=self.args['grant'])['can_tapeout'])
        self.assertEqual(brief, self.assess())
        with self.assertRaisesRegex(ValueError, 'different Strict registration'):
            hg2.require_registration(self.owner, dict(brief['candidate'], repo_id=124), brief['live'])
        return dict(subject_sha256=brief['subject_sha256'], brief_sha256=digest(brief),
                    can_tapeout=True, missing_receipts_denied=len(hg2.REQUIRED))

    def hg2(self, inputs):
        eligible = inputs['can_tapeout']
        self.assertEqual(digest(self.owner), inputs['hg1']['owner_sha256'])
        reads = []

        def refresh():
            reads.append(digest(self.case))
            return self.case

        self.args['refresh'] = refresh

        def sign(choice):
            def ask(card):
                self.assertIn(choice, card['choices'])
                self.assertEqual(digest(card['brief']), eligible['brief_sha256'])
                return dict(decision=choice, reason='disposable integration test', card_sha256=digest(card))

            result = hg2_review.ceremony(self.chip.root, 123, ask=ask, **self.args,
                                         authenticate=lambda owner, challenge, issued: self.bridge.sign(owner, challenge))
            self.assertFalse(result['can_ship'])
            self.assertEqual(result['decision'], choice)
            return result['decision_sha256']

        def inspect(pin, **changes):
            return hg2_review.preflight(self.chip.root, 123, decision_sha256=pin, **{**self.args, **changes})

        ship = sign('Ship')
        self.assertEqual(len(reads), 3)
        approved = inspect(ship)
        self.assertEqual(reads, [digest(self.case)]*5)
        self.assertEqual(self.dispatch.calls.count(''), 15)
        self.assertTrue(approved['can_ship'])
        self.assertEqual(approved['subject_sha256'], eligible['subject_sha256'])
        zips = {}
        for name, key in [('archive', 'archive'), ('test', 'test_zip'), ('lvs', 'lvs_zip')]:
            data = self.args[key]
            zips[name] = sha256(data).hexdigest()
            self.assertEqual(approved[name+'_sha256'], zips[name])
            with self.assertRaises(ValueError):
                inspect(ship, **{key: data+b'changed'})
        decision = sign('NextEpoch')
        with self.assertRaisesRegex(ValueError, 'different or malformed'):
            inspect(ship)
        with self.assertRaisesRegex(ValueError, 'Ship decision'):
            inspect(decision)
        self.assertEqual(self.chip.frozen.read_bytes(), self.anchor)
        return dict(ship_sha256=ship, signed_can_ship=False, test_preflight=True, reads=5,
                    zip_sha256=zips, next_sha256=decision, latest_can_ship=False)

    def transition(self, inputs, history=None, environment=None):
        return hg2_review.next_epoch(self.chip.root, 123, history=self.history if history is None else history,
                                     environment=environment or (lambda: self.env),
                                     decision_sha256=inputs['hg2']['next_sha256'], **self.args)

    def packet(self, inputs):
        pin = inputs['search']['history_sha256']
        plan = self.transition(inputs)
        packet = epoch.rebuild(self.history, self.env, pin)
        self.assertEqual(packet, epoch.rebuild(deepcopy(self.history), self.env, pin))
        self.assertEqual(plan['packet_sha256'], digest(packet))
        refs = {digest(pair['original']) for pair in self.history['observations']}
        self.assertIn(inputs['eco']['clock_sha256'], refs)
        archive = packet['archive']
        for layer in (packet['calibration'], packet['compiled_guards'], [archive['champion'], *archive['stepping_stones']]):
            self.assertTrue(layer)
            for item in layer:
                self.assertIn(item['receipt_sha256'], refs)
        edv = packet['edv']
        self.assertEqual(edv['expired'], ['D1', 'D2', 'D3'])
        self.assertEqual([row['id'] for row in edv['active']], ['D4'])
        self.assertEqual(edv['active'][0]['evidence_refs'], [inputs['eco']['clock_sha256']])
        return dict(history_sha256=pin, packet_sha256=digest(packet), layers=4, active=['D4'])

    def epoch(self, inputs):
        decision = inputs['hg2']['next_sha256']
        pin = inputs['packet']['history_sha256']
        plan = self.transition(inputs)
        self.assertEqual(plan['packet_sha256'], inputs['packet']['packet_sha256'])
        self.assertEqual(plan['decision_sha256'], decision)
        self.assertTrue(plan['estimates'] and plan['exclude'] and plan['contract'])
        with self.assertRaisesRegex(ValueError, 'environment'):
            self.transition(inputs, environment=lambda: digest('different'))
        for fault in ('history', 'vote', 'expired'):
            altered = deepcopy(self.history)
            if fault == 'history':
                altered['rounds'].pop()
            elif fault == 'vote':
                altered['rounds'][-1]['edv']['review']['votes'][0]['id'] = 'D4'
            else:
                test_epoch.add_round(altered, [('D5', 'ADD', None, 'Check nominal edge delay first')])
            with self.assertRaisesRegex(ValueError, 'signed Git object'):
                self.transition(inputs, history=altered)

        def approve(card):
            self.assertEqual(card['subject']['epoch'], 2)
            return dict(decision='Approve', card_sha256=digest(card))

        with self.assertRaisesRegex(ValueError, 'reference repository only'):
            hg2_review.next_epoch(self.chip.root, 124, history=self.history, environment=self.fail,
                                  decision_sha256=decision, **self.args)
        prior = load_json(self.chip.ledger/'event-00000001.json')
        stale = dict(approval=prior, freeze=load_json(self.chip.frozen),
                     receipts=[self.history['observations'][2]['original']])
        nominal = epoch.nominal(self.history['observations'][2]['original'])
        with (patch.object(lab.buffer_bank, 'environment', return_value=self.env),
              patch.object(lab.buffer, 'sample', return_value=nominal)):
            for key, value in stale.items():
                with self.assertRaisesRegex(ValueError, 'different Epoch'):
                    lab.walking_skeleton({**plan, key: value}, self.history, pin, decision)
            outcome, receipt = lab.reference_hg1(self.owner, lambda: self.transition(inputs), approve, self.bridge.sign,
                                                  history=self.history, history_sha256=pin, decision_sha256=decision)
        self.assertEqual(outcome['phase'], 'pending')
        self.assertFalse(outcome['can_promote'])
        self.assertEqual(outcome['subject'], epoch.review_subject(plan, receipt))
        self.assertEqual(self.chip.frozen.read_bytes(), self.anchor)
        return dict(epoch=2, draft_sha256=digest(plan), skeleton_sha256=digest(receipt), hg1=outcome['phase'],
                    inherited=False, rejected=['environment', 'history', 'vote', 'expired', *stale])

    def comparison(self, inputs):
        plan = self.transition(inputs)
        self.assertEqual(digest(plan), inputs['epoch']['draft_sha256'])
        with (TemporaryDirectory() as folder, patch.object(test_bank, 'ENV', self.env),
              patch.object(lab.buffer_bank, 'environment', return_value=self.env),
              patch.object(lab.buffer_bank, 'measure', side_effect=lambda source, lanes, bridge: test_bank.sample(source))):
            out = Path(folder)/'pair'
            result = lab.compare(self.history, inputs['packet']['history_sha256'], plan, inputs['hg2']['next_sha256'],
                                 PROTOCOL, out, None)
            self.assertEqual(result, load_json(out/'pair.json'))
            self.assertEqual(set(result['arms']), {'baseline', 'knowledge'})
            for arm, summary in result['arms'].items():
                self.assertEqual(summary['points'], 108)
                for i, row in enumerate(summary['results']):
                    self.assertEqual(row['measurement_sha256'], digest(load_json(out/f'{arm}-{i}.json')))
        self.assertEqual(self.chip.frozen.read_bytes(), self.anchor)
        return result


def main(folder):
    if sys.platform != 'linux' or os.geteuid() == 0:
        raise ValueError('requires an unprivileged Linux test user')
    with ExitStack() as stack:
        scenario = Scenario()
        stack.callback(scenario.doCleanups)
        record = Run(folder, revision(), CHECKS).execute(scenario, check)
        print(f"M9 A {record['status']} stages={len(record['stages'])} elapsed={record['elapsed_ns']/1e9:.2f}s")


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--check':
        case = sys.argv[2]
        if case not in [item for checks in CHECKS.values() for item in checks]:
            raise ValueError('unknown M9 check')
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromName(case).run(result)
        if result.skipped:
            sys.exit(77)
        if not result.wasSuccessful() or result.expectedFailures or result.testsRun != 1:
            sys.exit(f'failed: {case}')
    elif len(sys.argv) == 2:
        main(Path(sys.argv[1]))
    else:
        sys.exit('usage: e2e.py NEW_EXTERNAL_DIRECTORY')
