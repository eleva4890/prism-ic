"""Regression and adversarial tests for BLE Field Proposal Phase 1 & Phase 2 (D-1, C-1, B-1, B-2)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from prism_core.dag import compile_dag
from prism_core.hg2_dossier import _classify_check_stage, build_chip_layer0_signoff
from prism_core.plan import validate_plan
from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
from prism_runtime.git_snapshot import (
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_TOTAL_BYTES,
    check_snapshot_capacity,
    read_tree,
    read_tree_stats,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(['git', *args], cwd=cwd, text=True).strip()


class Phase1ProvisionAndSnapshotTests(unittest.TestCase):
    def test_d1_provision_toolchain_has_no_tar_pipe_grep_q_sigpipe(self) -> None:
        script = (REPO_ROOT / 'tools/worker/provision-toolchain.sh').read_text(encoding='utf-8')
        self.assertNotIn('tar -tzf "$HFILE" | grep -q', script)
        self.assertIn('TAR_LIST="$(tar -tzf "$HFILE")"', script)

        check = r'''grep -qE '^(\./)?(bin|lib)/' <<<"$TAR_LIST"'''
        self.assertIn(check, script)

        # Exercise the production here-string under pipefail with a large archive.
        with tempfile.TemporaryDirectory() as td:
            archive = Path(td) / 'helper.tar.gz'
            with tarfile.open(archive, 'w:gz') as tf:
                for idx in range(1500):
                    info = tarfile.TarInfo(name=f'bin/tool_{idx:04d}')
                    info.size = 0
                    tf.addfile(info)
            res = subprocess.run(
                [
                    'bash', '-c',
                    'set -euo pipefail; TAR_LIST="$(tar -tzf "$1")"; ' + check,
                    '--', str(archive),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_c1_snapshot_accepts_over_256_files_and_reports_capacity_warnings(self) -> None:
        self.assertGreaterEqual(DEFAULT_MAX_FILES, 4096)
        self.assertGreaterEqual(DEFAULT_MAX_FILE_BYTES, 64 * 1024**2)
        self.assertGreaterEqual(DEFAULT_MAX_TOTAL_BYTES, 512 * 1024**2)

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, 'init', '-b', 'main')
            _git(repo, 'config', 'user.name', 'PRISM Test')
            _git(repo, 'config', 'user.email', 'test@prism.invalid')
            for idx in range(270):
                p = repo / f'files/f_{idx:03d}.txt'
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f'line {idx}\n', encoding='utf-8')
            _git(repo, 'add', '.')
            _git(repo, 'commit', '-m', 'init 270 files')
            head = _git(repo, 'rev-parse', 'HEAD')

            tree = read_tree(repo, head)
            self.assertEqual(len(tree), 270)
            stats = read_tree_stats(repo, head)
            self.assertEqual(stats['file_count'], 270)

            cap_warn = check_snapshot_capacity(repo, head, planned_write_scope_count=10, max_files=350)
            self.assertTrue(cap_warn['ok'])
            self.assertTrue(cap_warn['warning'])

            cap_block = check_snapshot_capacity(repo, head, planned_write_scope_count=100, max_files=350)
            self.assertFalse(cap_block['ok'])
            self.assertTrue(any('exceeds limit' in b for b in cap_block['blockers']))


class Phase2B1CheckStagesTests(unittest.TestCase):
    def test_measured_binding_failures_survive_gate_and_layer0_rebuild(self):
        from prism_core.work_contract import evaluate_work_gate, evaluate_integration_gate
        from prism_core.hg2_dossier import build_manifest
        from prism_runtime.review_sheet import evaluate_signoff_ssot, hg2_review_md
        from test_hg2_dossier import MODELS, _audit
        plan, budget, dag, man, nodes = self._base_signoff_inputs(
            ['top_connect'], {'top_connect': 'Pass'}, check_stages={'top_connect': 'connectivity'},
            waived_stages={'drc': 'external drc', 'lvs': 'external lvs', 'pex_post_sim': 'external pex'})
        def layer0():
            return build_chip_layer0_signoff(dag_report=dag, hg1_manifest=man, plan=plan, budget=budget,
                candidate_id='cand_003', official_ci_run_id='ci-1', spent_usd_cents=0, spent_cpu_minutes=0,
                dag_nodes_def=nodes)
        audit = _audit(verdict='PASS_TO_HUMAN', findings=[], waivers=[])
        self.assertIn('UNVERIFIED', hg2_review_md(build_manifest(layer0(), audit, MODELS), audit))
        for key, node, check, fn in [('work_results', 'W_a', 'startup', evaluate_work_gate),
                                      ('integration_results', 'I_top', 'top_connect', evaluate_integration_gate)]:
            meas = dag[key][node]['measurement']
            meas.update(metrics={}, corners=['tt'])
            if key == 'work_results':
                meas.update(schema='prism.work-measurement/v1', work=node, recipe='analog/v1', artifacts={})
            else:
                meas.update(schema='prism.integration-measurement/v1', node=node, recipe='top/v1')
            binding = dict(check=check, planned=1, executed=1, failed=0, dut_sha256=('a' if node == 'W_a' else 'b') * 64)
            for change in [{}, {'executed': 0}, {'failed': 1}, {'dut_sha256': 'c'*64}]:
                meas['check_bindings'] = [binding, dict(binding, **change)]
                gate = fn(plan, budget, meas) if key == 'work_results' else fn(plan, meas)
                self.assertEqual(gate['result'], 'Fail' if change else 'Pass')
                layer = layer0()
                self.assertEqual(layer['all_can_tapeout'], not change)
                self.assertEqual(next(r for r in layer['nodes'] if r['id'] == node)['check_bindings'], meas['check_bindings'])
            meas['check_bindings'] = [binding]
        view = evaluate_signoff_ssot(build_manifest(layer0(), audit, MODELS), audit)
        self.assertTrue(view['dut_equivalence_ok'])
        self.assertEqual({b['scope'] for b in view['bindings']}, {'W_a', 'I_top'})
        self.assertEqual(len(view['coverage']), 2)

    def _base_signoff_inputs(self, ig_checks: list[str], measured_ig: dict[str, str], *, check_stages=None, waived_stages=None):
        frozen = 'a' * 40
        dag_doc = {
            'schema': 'prism.dag/v1',
            'nodes': [
                {'id': 'G1_walking_skeleton', 'kind': 'Integration', 'ports': ['ok']},
                {'id': 'W_a', 'kind': 'Work', 'level': 'L2', 'write_scope': ['workspace/cells/W_a/dut.sp'], 'ports': ['out']},
                {'id': 'I_top', 'kind': 'Integration', 'ports': ['assembled']},
            ],
            'edges': [
                {'from': 'G1_walking_skeleton', 'to': 'W_a', 'kind': 'unlock', 'requires': 'Frozen'},
                {'from': 'W_a', 'to': 'I_top', 'kind': 'bind', 'port': 'out'},
            ],
        }
        nodes = compile_dag(dag_doc)
        ig_cfg: dict[str, object] = {
            'node': 'I_top',
            'oracle_cmd': 'verify/run_top.py',
            'recipe': 'top/v1',
            'corners': ['tt'],
            'required_checks': ig_checks,
        }
        if check_stages is not None:
            ig_cfg['check_stages'] = check_stages
        if waived_stages is not None:
            ig_cfg['waived_stages'] = waived_stages
        plan = {
            'schema': 'prism.development-plan/v1',
            'epoch': 1,
            'dag': {'work_nodes': ['W_a'], 'integration_nodes': ['I_top']},
            'atomic_gates': {
                'W_a': {
                    'recipe': 'analog/v1',
                    'testbench': 'verify/tb.sp',
                    'corners': ['tt'],
                    'required_checks': ['startup', 'drc_clean'],
                    'check_stages': {'startup': 'pre_sim', 'drc_clean': 'drc'},
                    'budget_axes': ['area_um2'],
                },
            },
            'subagent_tasks': {
                'W_a': {
                    'write_scope': ['workspace/cells/W_a/dut.sp'],
                    'architect': 'a', 'builder': 'b', 'reviewer': 'r', 'max_attempts': 4, 'escalation': 'human',
                },
            },
            'integration_gate': ig_cfg,
            'compute_budget': {
                'hard_cap_usd_cents': 1000, 'max_tokens': 100_000, 'max_cpu_minutes': 120,
                'reserve_pct': 15, 'warn_pct': 70, 'stop_pct': 95,
            },
            'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 20, 'max_oracle_failures': 3},
        }
        budget = {'allocations': {'W_a': {'area_um2': 500}}}
        plan_sha = validate_plan(plan, nodes, budget, epoch=1)
        dag_report = {
            'frozen_commit': frozen,
            'candidate_commit': frozen,
            'plan_sha256': plan_sha,
            'freeze_verified': True,
            'dag_status': {'nodes': {'W_a': {'status': 'Valid'}, 'I_top': {'status': 'Valid'}}},
            'executed_works': ['W_a'],
            'work_results': {
                'W_a': {
                    'measurement': {
                        'checks': {'startup': 'Pass', 'drc_clean': 'Pass'},
                        'budget_usage': {'area_um2': 100},
                    },
                },
            },
            'integration_results': {
                'I_top': {
                    'gate': {'result': 'Pass'},
                    'measurement': {
                        'checks': measured_ig,
                        'artifacts': {'final_gds': '1' * 64, 'extracted_netlist': '2' * 64},
                    },
                },
            },
        }
        manifest = {'schema': 'prism.hg1-manifest/v1', 'project': 'ble-b1', 'epoch': 1, 'commit_sha': frozen}
        return plan, budget, dag_report, manifest, nodes

    def test_k09_startup_is_not_misclassified_as_pex_post_sim(self) -> None:
        self.assertEqual(_classify_check_stage('startup'), 'pre_sim')
        self.assertEqual(_classify_check_stage('vco_startup_time'), 'pre_sim')
        self.assertEqual(_classify_check_stage('sta_setup'), 'pex_post_sim')
        self.assertEqual(_classify_check_stage('custom_name', {'custom_name': 'lvs'}), 'lvs')

    def test_k10_top_integration_blocks_missing_drc_lvs_pex_unless_waived(self) -> None:
        plan, budget, dag_report, manifest, nodes = self._base_signoff_inputs(
            ['top_connect'], {'top_connect': 'Pass'},
            check_stages={'top_connect': 'connectivity'},
        )
        layer0 = build_chip_layer0_signoff(
            dag_report=dag_report, hg1_manifest=manifest, plan=plan, budget=budget,
            candidate_id='cand_1', official_ci_run_id='ci-1',
            spent_usd_cents=0, spent_cpu_minutes=0, dag_nodes_def=nodes,
        )
        self.assertFalse(layer0['all_can_tapeout'])
        top_row = [n for n in layer0['nodes'] if n['id'] == 'I_top'][0]
        self.assertFalse(top_row['can_tapeout'])
        self.assertTrue(top_row['drc'].startswith('MISSING'))
        self.assertTrue(top_row['lvs'].startswith('MISSING'))
        self.assertTrue(top_row['pex_post_sim'].startswith('MISSING'))
        self.assertTrue(any('missing_top_integration_stage:I_top.drc' in b for b in layer0['hard_blockers']))

        # Explicit owner waivers allow pass while clearly marking WAIVED
        plan_w, budget_w, dag_w, man_w, nodes_w = self._base_signoff_inputs(
            ['top_connect'], {'top_connect': 'Pass'},
            check_stages={'top_connect': 'connectivity'},
            waived_stages={'drc': 'external foundry drc', 'lvs': 'external lvs', 'pex_post_sim': 'behavioral shuttle'},
        )
        layer0_w = build_chip_layer0_signoff(
            dag_report=dag_w, hg1_manifest=man_w, plan=plan_w, budget=budget_w,
            candidate_id='cand_1', official_ci_run_id='ci-1',
            spent_usd_cents=0, spent_cpu_minutes=0, dag_nodes_def=nodes_w,
        )
        self.assertTrue(layer0_w['all_can_tapeout'], layer0_w['hard_blockers'])
        top_w = [n for n in layer0_w['nodes'] if n['id'] == 'I_top'][0]
        self.assertTrue(top_w['drc'].startswith('WAIVED'))


class Phase2B2PreHg1DiffTests(unittest.TestCase):
    def test_full_output_matches_counts_and_keeps_long_values(self):
        for n in (0, 1, 64, 65, 86):
            def limits(value):
                return {'verify/run_work.py': '\n'.join(f'LIM_{i}_MAX = {value}' for i in range(n)).encode()}
            small = compute_pre_hg1_condition_diff(limits(10), limits(20))
            full = compute_pre_hg1_condition_diff(limits(10), limits(20), full=True)
            self.assertEqual((len(small['relaxations']), len(full['relaxations'])), (min(n, 64), n))
            self.assertEqual(sum(full['truncated_counts'].values()), 0)
        prefix = b'print("' + b'x' * 320
        diff = compute_pre_hg1_condition_diff(
            {'verify/run.py': prefix + b'a")'}, {'verify/run.py': prefix + b'b")'}, full=True)
        change = diff['relaxations'][0]
        # The unabridged line remains visible, while permission values bind all file bytes.
        line = diff['unclassified_changes'][0]
        self.assertGreater(len(line['before']), 320)
        for side, suffix in [('before', b'a")'), ('after', b'b")')]:
            raw = prefix + suffix
            self.assertEqual(line[side], raw.decode())
            self.assertEqual(change[side], hashlib.sha256(raw).hexdigest())
        self.assertNotEqual(change['before'], change['after'])

    def test_k02_predicate_assigned_true_is_relaxation(self) -> None:
        base = {'verify/run_work.py': b'check_ok = False\n'}
        head = {'verify/run_work.py': b'check_ok = True\n'}
        diff = compute_pre_hg1_condition_diff(base, head)
        self.assertTrue(diff['relaxation_detected'])
        self.assertEqual(diff['tightening_count'], 0)

    def test_k03_lo_hi_range_narrowing_is_not_tightening(self) -> None:
        base = {'verify/run_work.py': b'TEMP_LO = -40\nTEMP_HI = 125\n'}
        head = {'verify/run_work.py': b'TEMP_LO = 0\nTEMP_HI = 85\n'}
        diff = compute_pre_hg1_condition_diff(base, head)
        self.assertTrue(diff['relaxation_detected'])
        self.assertEqual(diff['tightening_count'], 0)

    def test_k05_deleting_bad_fixture_is_relaxation(self) -> None:
        base = {'verify/fixtures/W_a/bad/design.json': b'{"broken": true}\n'}
        head: dict[str, bytes] = {}
        diff = compute_pre_hg1_condition_diff(base, head)
        self.assertIn('verify/fixtures/W_a/bad/design.json', diff['changed_files'])
        self.assertTrue(diff['relaxation_detected'])
        self.assertEqual(diff['relaxations'][0]['kind'], 'verify_fixture_removed')

    def test_k24_adding_new_check_function_is_not_relaxation(self) -> None:
        base = {'verify/run_work.py': b'def check_a(v):\n    return v > 1\n'}
        head = {
            'verify/run_work.py': (
                b'def check_a(v):\n    return v > 1\n\n'
                b'def check_b(v):\n    return v < 10\n'
            ),
        }
        diff = compute_pre_hg1_condition_diff(base, head)
        self.assertFalse(diff['relaxation_detected'], diff['relaxations'])
        self.assertGreaterEqual(diff['tightening_count'], 1)

    def test_k32_plan_timeouts_change_and_truncation_count_and_stable_id(self) -> None:
        p1 = {'schema': 'prism.development-plan/v1', 'epoch': 1, 'timeouts': {'oracle_sec': 100, 'evidence_sec': 200}}
        p2 = {'schema': 'prism.development-plan/v1', 'epoch': 1, 'timeouts': {'oracle_sec': 9999, 'evidence_sec': 200}}
        diff = compute_pre_hg1_condition_diff(
            {'governance/plan.json': json.dumps(p1).encode()},
            {'governance/plan.json': json.dumps(p2).encode()},
        )
        self.assertTrue(diff['requires_review'])
        self.assertTrue(diff['relaxation_detected'])
        self.assertTrue(any('timeouts.oracle_sec' in item['target'] for item in diff['relaxations']))
        # Stable content-hash ID exists on every item
        self.assertEqual(len(diff['relaxations'][0]['id']), 16)

        # Truncation count reported when >64 relaxations
        many_base = {'verify/run_work.py': '\n'.join(f'LIM_{i}_MAX = 10' for i in range(70)).encode()}
        many_head = {'verify/run_work.py': '\n'.join(f'LIM_{i}_MAX = 20' for i in range(70)).encode()}
        diff_many = compute_pre_hg1_condition_diff(many_base, many_head)
        self.assertEqual(diff_many['relaxation_count'], 70)
        self.assertEqual(len(diff_many['relaxations']), 64)
        self.assertEqual(diff_many['truncated_counts']['relaxations'], 6)
        self.assertIn('truncated: +6 omitted', diff_many['summary'])


if __name__ == '__main__':
    unittest.main()
