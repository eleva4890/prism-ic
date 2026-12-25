from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters import mock
from adapters.mock import design
from prism_fixtures import FRONT, OTHER, bind_fixture, commit, create_chip, git, simulate_pass
from prism_core.atomic import _ppm, assess
from prism_core.canonical import canonical, digest, port_digest
from prism_runtime.cli import main
from prism_core.dag import G1, compile_dag
from prism_core.merkle import atomic_pass, evaluate
from prism_runtime.documents import load_dag, load_json, parse_quantities
from prism_runtime.git_snapshot import Source
from prism_runtime.gate import DAG, FLOORPLAN, HISTORY, PLAN, TB, gate_check, project


class GateTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix='prism-gate-test-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'
        self.base = create_chip(self.root)
        self.output = self.folder / 'out'

    def check(self, **options):
        return gate_check(self.root, self.base, 'W_frontend', **options)

    def test_fixture_commit_rehashes_same_size_changes_even_with_identical_stat(self):
        root = self.folder / 'same-stat'
        root.mkdir()
        git(root, 'init', '-q', '-b', 'fixture')
        git(root, 'config', '--local', 'core.trustctime', 'false')
        git(root, 'config', '--local', 'core.checkStat', 'minimal')
        dut = root / 'design.json'
        for n in (10, 20):
            dut.write_bytes(canonical({'v': n}))
            os.utime(dut, (1600000000, 1600000000))
            if n == 20:
                # Git can skip the DUT by size and timestamp. The real reader must still stop.
                with self.assertRaisesRegex(ValueError, 'uncommitted change'):
                    Source.current(root).read_head()
                (root / 'history.json').write_bytes(b'[]')
            commit(root, 'fixture revision')
            self.assertEqual(Source.current(root).read_head()['design.json'], dut.read_bytes())

    def change(self, candidate):
        (self.root / FRONT).write_bytes(canonical(candidate))
        return commit(self.root, 'candidate')

    def cli(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            rc = main(['gate-check', '--mode', 'mock', '--node', 'W_frontend', '--root', str(self.root),
                       '--base', self.base, '--json', *args])
        return rc, json.loads(out.getvalue())

    def test_safe_margin_range_and_floor(self):
        self.assertEqual(_ppm(-1, 3), -333334)
        self.assertEqual(_ppm(0, 1), 0)
        self.assertEqual(_ppm(2**53-1, 1000000), 2**53-1)
        for margin, limit in [(10**11, 1), (-10**11, 1), (1, 0), (1, True)]:
            with self.assertRaises(ValueError):
                _ppm(margin, limit)

    def test_full_single_run_receipt_replays_in_dag_and_outputs_are_deterministic(self):
        head = self.change(design(20))
        with patch.object(mock, '_simulate', wraps=mock._simulate) as run:
            rc, report = self.cli('--output', str(self.output))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(rc, 0)
        self.assertEqual(report['commit_sha'], head)
        self.assertEqual(report['budget'], {'area_um2': 730, 'i_tx_ua': 72, 'power_uw': 87, 'noise_uv': 30})
        self.assertFalse(report['can_promote'])
        self.assertEqual(report['corners'], ['tt', 'ss', 'ff'])
        manifest = load_json(self.output / 'ReviewManifest.json')
        for path, expected in manifest['sha256'].items():
            self.assertEqual(sha256((self.output / path).read_bytes()).hexdigest(), expected)
        build = load_json(self.output / 'BuildSpec.json')
        record = load_json(self.output / 'EvidenceRecord.json')
        self.assertEqual(record['build_sha256'], digest(build))
        self.assertEqual(record['raw_sha256'], manifest['sha256']['trace.json'])
        self.assertEqual(report['evidence_sha256'], digest(record))
        self.assertEqual(build['design_sha256'], sha256((self.root / FRONT).read_bytes()).hexdigest())
        self.assertEqual(build['undine_lock_hash'], digest(mock.LOCK))
        for corner, sample in load_json(self.output / 'trace.json')['corners'].items():
            self.assertEqual(record['corners'][corner]['final_mv'], sample['samples_mv'][-1])
            self.assertIn(str(sample['samples_mv']), (self.output / 'waveform.html').read_text(encoding='utf-8'))
        history = load_json(self.output / 'passes.json')
        snapshot = load_json(self.output / 'snapshot.json')
        receipt = history['records']['W_frontend']
        self.assertEqual(receipt['evidence_sha256'], report['receipt_sha256'])
        self.assertEqual(receipt['evidence']['measurement'], record)
        state = evaluate(load_dag(self.root / DAG), snapshot, history)['nodes']
        self.assertEqual(state['W_frontend']['status'], 'Valid')
        self.assertEqual(state['W_qualifier']['status'], 'Unverified')
        again = self.folder / 'again'
        self.assertEqual(self.check(output=again), report)
        self.assertEqual({p.name: p.read_bytes() for p in again.iterdir()},
                         {p.name: p.read_bytes() for p in self.output.iterdir()})
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')

    def test_dirty_fast_pass_then_full_corner_failure_never_issues_receipts(self):
        (self.root / FRONT).write_bytes(canonical(design(25)))
        rc, blocked = self.cli('--output', str(self.output))
        self.assertEqual((rc, blocked['result']), (2, 'Blocked'))
        self.assertFalse(self.output.exists())
        rc, fast = self.cli('--fast', '--output', str(self.output))
        self.assertEqual((rc, fast['budget']['power_uw']), (0, 90))
        self.assertIsNone(fast['receipt_sha256'])
        self.assertFalse((self.output / 'passes.json').exists())
        with self.assertRaisesRegex(ValueError, 'fast'):
            atomic_pass(load_json(self.output / 'BuildSpec.json'), load_json(self.output / 'EvidenceRecord.json'))
        commit(self.root, 'fails only at full coverage')
        failed = self.folder / 'failed'
        rc, full = self.cli('--output', str(failed))
        self.assertEqual((rc, full['budget']['power_uw']), (1, 108))
        self.assertEqual(full['failures'], ['budget:i_tx_ua', 'budget:power_uw'])
        self.assertIsNone(full['receipt_sha256'])
        self.assertFalse((failed / 'passes.json').exists())
        self.assertTrue((failed / 'EvidenceRecord.json').is_file())

    def test_netlist_drc_area_pex_and_response_independently_reject(self):
        mismatch = design(20)
        mismatch['candidate']['fingers'] = 21
        for candidate, failure in [(mismatch, 'netlist_mismatch'), (design(20, spacing=79), 'drc'),
                                   (design(20, spacing=200), 'budget:area_um2'),
                                   (design(20, load=60), 'ss:pex_permille'), (design(5), 'ss:final_mv')]:
            with self.subTest(failure=failure):
                self.change(candidate)
                result = self.check()
                self.assertIn(failure, result['failures'])
                self.assertIsNone(result['receipt_sha256'])

    def test_missing_corners_mixed_identity_or_non_integer_metrics_rejected(self):
        self.check(output=self.output)
        build = load_json(self.output / 'BuildSpec.json')
        record = load_json(self.output / 'EvidenceRecord.json')
        for change in [lambda r: r.update(commit_sha='f' * 40), lambda r: r.update(undine_lock_hash='a' * 64),
                       lambda r: r.update(node='W_qualifier'), lambda r: r.update(build_sha256='e' * 64),
                       lambda r: r['corners'].pop('ss'), lambda r: r.update(drc_errors=False),
                       lambda r: r['corners']['tt'].update(i_tx_ua=-1), lambda r: r.update(run='fast'),
                       lambda r: r.update(result='Pass')]:
            bad = deepcopy(record)
            change(bad)
            with self.assertRaises(ValueError):
                assess(build, bad)
        build['contracts']['C_budget.W_frontend']['power_uw'] += 1
        with self.assertRaisesRegex(ValueError, 'bound contract'):
            assess(build, record)

    def test_three_axis_receipt_rejected_even_if_consistently_rehashed(self):
        self.check(output=self.output)
        build = load_json(self.output / 'BuildSpec.json')
        record = load_json(self.output / 'EvidenceRecord.json')
        allocation = build['contracts']['C_budget.W_frontend']
        del allocation['noise_uv']
        build['recorded_inputs']['C_budget.W_frontend'] = port_digest('C_budget', 'W_frontend', allocation)
        record['build_sha256'] = digest(build)
        for corner in record['corners'].values():
            del corner['noise_uv']
        with self.assertRaisesRegex(ValueError, 'noise_uv'):
            atomic_pass(build, record)

    def test_floorplan_must_fit_and_any_new_envelope_invalidates_the_g1_freeze(self):
        path = self.root / FLOORPLAN
        data = parse_quantities(path.read_bytes())
        for shape, error in [([29, 0, 30, 30], 'overlapping'), ([31, 0, 30, 30], 'bounds'),
                             ([30, 0, 10, 30], 'too small'), ([30, 0, 29, 30], 'blocked')]:
            data['regions_um']['W_qualifier'] = shape
            path.write_bytes(canonical(data))
            self.base = commit(self.root, 'trusted floorplan edit')
            with self.assertRaisesRegex(ValueError, error), patch.object(mock, 'run') as run:
                self.check()
            run.assert_not_called()

    def test_rehashed_receipt_cannot_drop_a_corner_or_relabel_failed_measurement(self):
        self.check(output=self.output)
        snapshot = load_json(self.output / 'snapshot.json')
        history = load_json(self.output / 'passes.json')
        for change in [lambda e: e['measurement']['corners'].pop('ff'),
                       lambda e: e['measurement'].update(drc_errors=1),
                       lambda e: e['measurement']['corners']['tt'].update(i_tx_ua=400),
                       lambda e: e.update(frozen=True), lambda e: e.update(commit_sha='8' * 40),
                       lambda e: e.update(recorded_inputs={})]:
            bad = deepcopy(history)
            receipt = bad['records']['W_frontend']
            change(receipt['evidence'])
            receipt['evidence_sha256'] = digest(receipt['evidence'])
            with self.assertRaises(ValueError):
                evaluate(load_dag(self.root / DAG), snapshot, bad)

    def test_scoped_work_cannot_downgrade_to_a_synthetic_v1_receipt(self):
        self.check(output=self.output)
        dag = load_dag(self.root / DAG)
        current = load_json(self.output / 'snapshot.json')
        history = load_json(self.output / 'passes.json')
        bad = history['records']['W_frontend']['evidence']
        for key in ('build', 'measurement', 'budget'):
            del bad[key]
        bad['schema'] = 'prism.mock-pass/v1'
        history['records']['W_frontend']['evidence_sha256'] = digest(bad)
        with self.assertRaisesRegex(ValueError, 'atomic evidence'):
            evaluate(dag, current, history)

    def test_work_budget_bind_blocks_then_cuts_off_only_on_identical_public_value(self):
        from prism_core.review import HG2
        from prism_runtime.reviews import review_project
        with (self.root / DAG).open('a') as f:
            f.write('\n  - {kind: bind, from: W_frontend, port: budget, to: W_qualifier}\n')
        base = bind_fixture(self.root, commit(self.root, 'explicit Work budget dependency'))
        with self.assertRaisesRegex(ValueError, 'blocked'):
            gate_check(self.root, base, 'W_qualifier')

        def measure(key, label):
            out = self.folder / label
            gate_check(self.root, git(self.root, 'rev-parse', 'HEAD'), key, output=out)
            (self.root / HISTORY).write_bytes((out / 'passes.json').read_bytes())
            commit(self.root, label)

        def downstream():
            return review_project(self.root, HG2, 1)['facts']['states']['W_qualifier']

        measure('W_frontend', 'first')
        measure('W_qualifier', 'second')
        self.assertEqual(downstream()['status'], 'Valid')
        with (self.root / FRONT).open('ab') as f:
            f.write(b'\n')
        commit(self.root, 'different design bytes')
        self.assertEqual(downstream()['status'], 'Stale')
        measure('W_frontend', 'unchanged-budget')
        self.assertEqual(downstream()['status'], 'Valid')
        (self.root / FRONT).write_bytes(canonical(design(20)))
        commit(self.root, 'electrical change')
        measure('W_frontend', 'changed-budget')
        self.assertIn('bind_changed:W_frontend.budget', downstream()['reasons'])

    def test_accepted_contract_change_reverifies_same_dut_and_preserves_other_lane(self):
        # Simulate trusted base updates outside the gate, never a Builder write.
        self.check(output=self.output)
        initial = load_json(self.output / 'passes.json')
        (self.root / HISTORY).write_bytes(canonical(initial))
        intermediate = commit(self.root, 'accept first simulated receipt')
        sibling = self.folder / 'sibling'
        gate_check(self.root, intermediate, 'W_qualifier', output=sibling)
        history = load_json(sibling / 'passes.json')
        path = self.root / PLAN
        inputs = parse_quantities(path.read_bytes())
        inputs['allocations']['W_frontend']['power_uw'] = 95
        path.write_bytes(canonical(inputs))
        revision = commit(self.root, 'change allocation without changing DUT')
        dag = load_dag(self.root / DAG)
        files = {k: (self.root / k).read_bytes() for k in ('workspace/undine.lock', TB, PLAN, FLOORPLAN, FRONT, OTHER, 'governance/inputs.json')}
        snapshot, _, _ = project(compile_dag(dag), files, revision)
        simulate_pass(dag, snapshot, history, 'C_budget')
        (self.root / HISTORY).write_bytes(canonical(history))
        base = bind_fixture(self.root, commit(self.root, 'accept simulated budget contract'))
        updated = self.folder / 'updated'
        report = gate_check(self.root, base, 'W_frontend', output=updated)
        self.assertEqual(report['status_before'], 'Stale')
        self.assertEqual(report['reasons_before'], ['bind_changed:C_budget.W_frontend'])
        receipts = load_json(updated / 'passes.json')
        self.assertEqual(history['records']['W_qualifier'], receipts['records']['W_qualifier'])
        self.assertNotEqual(initial['records']['W_frontend'], receipts['records']['W_frontend'])
        states = evaluate(dag, load_json(updated / 'snapshot.json'), receipts)['nodes']
        self.assertEqual(report['budget_audit']['check'], 'Pass')
        self.assertEqual(receipts['records']['A_budget_check']['evidence']['schema'], 'prism.budget-pass/v1')
        self.assertTrue(all(s['status'] == 'Valid' for s in states.values()))

    def test_locked_mock_gate_or_stale_contract_never_invokes_adapter(self):
        for action in ('unfreeze', 'stale'):
            git(self.root, 'restore', '--source', self.base, '--staged', '--worktree', '.')
            if action == 'unfreeze':
                history = load_json(self.root / HISTORY)
                receipt = history['records'][G1]
                receipt['evidence']['frozen'] = False
                receipt['evidence_sha256'] = digest(receipt['evidence'])
                (self.root / HISTORY).write_bytes(canonical(history))
            else:
                path = self.root / PLAN
                inputs = parse_quantities(path.read_bytes())
                inputs['allocations']['W_frontend']['power_uw'] += 1
                path.write_bytes(canonical(inputs))
            base = commit(self.root, action)
            with patch.object(mock, 'run') as run, self.assertRaisesRegex(ValueError, 'blocked'):
                gate_check(self.root, base, 'W_frontend')
            run.assert_not_called()

    def test_scope_from_original_tree_protects_tb_declarations_and_other_lane(self):
        for path in (DAG, TB, PLAN, FLOORPLAN, 'workspace/undine.lock', 'governance/inputs.json', HISTORY, OTHER):
            git(self.root, 'restore', '--source', self.base, '--staged', '--worktree', '.')
            with (self.root / path).open('ab') as stream:
                stream.write(b' ')
            commit(self.root, 'outside scope')
            with self.subTest(path=path), patch.object(mock, 'run') as run, self.assertRaisesRegex(ValueError, 'write_scope'):
                self.check(fast=True)
            run.assert_not_called()
        dag = load_dag(self.root / DAG)
        for value in ('workspace/cells/W_frontend/../W_qualifier/design.json', TB, '.pi/roles', '**'):
            dag['nodes'][3]['write_scope'] = [value]
            with self.assertRaisesRegex(ValueError, 'write_scope'):
                compile_dag(dag)

    def test_untracked_including_ignored_and_staged_revert_are_blocked(self):
        for key in ('.github/workflows/a.yml', '.pi/hook.js', 'ignored.scratch', 'workspace/cells/W_frontend/extra'):
            extra = self.root / key
            extra.parent.mkdir(exist_ok=True, parents=True)
            extra.write_bytes(b'not input')
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'write_scope'):
                self.check(fast=True)
            extra.unlink()
        original = (self.root / TB).read_bytes()
        (self.root / TB).write_bytes(b'{}')
        git(self.root, 'add', TB)
        (self.root / TB).write_bytes(original)
        with self.assertRaisesRegex(ValueError, 'staged'):
            self.check(fast=True)

    def test_rename_deletion_links_and_executable_bits_are_not_data(self):
        dut = self.root / FRONT
        dut.chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'executable'):
            self.check(fast=True)
        dut.chmod(0o644)
        dut.unlink()
        with self.assertRaisesRegex(ValueError, 'removed'):
            self.check(fast=True)
        dut.symlink_to(self.root / OTHER)
        with self.assertRaisesRegex(ValueError, 'link'):
            self.check(fast=True)
        commit(self.root, 'replace with link')
        with self.assertRaisesRegex(ValueError, 'regular'):
            self.check()
        dut.unlink()
        (self.root / OTHER).rename(dut)
        commit(self.root, 'move sibling over DUT')
        with self.assertRaisesRegex(ValueError, 'write_scope'):
            self.check()

    def test_source_races_and_wrong_raw_digest_issue_no_artifacts(self):
        original = mock.run

        def bad_raw(*args, **kwargs):
            record, raw, html = original(*args, **kwargs)
            return record, raw + b' ', html

        with patch.object(mock, 'run', bad_raw), self.assertRaisesRegex(ValueError, 'raw'):
            self.check(output=self.output)

        def changed(*args, **kwargs):
            self.change(design(20))
            return original(*args, **kwargs)

        with patch.object(mock, 'run', changed), self.assertRaisesRegex(ValueError, 'HEAD changed'):
            self.check(output=self.output)
        self.assertFalse(self.output.exists())

    def test_unrelated_lane_failure_does_not_cancel_other_worktree(self):
        other = self.folder / 'separate'
        git(self.root, 'worktree', 'add', '--quiet', '--detach', str(other), self.base)
        self.change(design(6))
        with ThreadPoolExecutor(max_workers=2) as pool:
            bad = pool.submit(self.check)
            good = pool.submit(gate_check, other, self.base, 'W_qualifier')
            self.assertEqual(bad.result()['result'], 'Fail')
            self.assertEqual(good.result()['result'], 'Pass')
            self.assertIsNotNone(good.result()['receipt_sha256'])

    def test_strict_base_no_fallback_and_no_artifact_overwrite(self):
        for revision in ('HEAD', self.base[:8], '0' * 40):
            with self.assertRaises(ValueError):
                gate_check(self.root, revision, 'W_frontend')
        with self.assertRaises(ValueError):
            gate_check(self.root, self.base, G1)
        with self.assertRaisesRegex(ValueError, 'outside'):
            self.check(output=self.root / 'evidence')
        self.output.mkdir()
        with self.assertRaises(FileExistsError):
            self.check(output=self.output)
        (self.root / 'workspace/undine.lock').write_bytes(canonical({'mode': 'undine'}))
        new_base = commit(self.root, 'undine mode')
        with self.assertRaisesRegex(ValueError, 'fallback'):
            gate_check(self.root, new_base, 'W_frontend')
