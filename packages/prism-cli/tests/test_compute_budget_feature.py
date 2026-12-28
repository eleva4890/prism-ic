"""W2-F1B feature tests: pure integer compute budget policy, parallel enforcement, resume monotonicity, and hash invariance."""
from __future__ import annotations

import ast
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from prism_core import compute_budget, hg2_dossier
from prism_core.canonical import canonical, digest
from prism_core.chip_dag import build_work_receipt
from prism_runtime import cli, oracle_runner

PACKAGE = Path(__file__).resolve().parents[1]


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def _commit(root: Path, msg: str) -> str:
    _git(root, 'add', '-A')
    _git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)
    return _git(root, 'rev-parse', 'HEAD')


def _make_multi_work_budget_repo(
    root: Path,
    *,
    works: tuple[str, ...] = ('W_a', 'W_b', 'W_c', 'W_d'),
    max_cpu_minutes: int = 1,
    stop_pct: int = 85,
    warn_pct: int = 70,
    max_attempts: int = 4,
    billing_mode: str = 'subscription',
    hard_cap_usd_cents: int = 0,
    sleep_ms: int = 0,
    epoch: int = 1,
    with_integration_gate: bool = False,
) -> tuple[str, dict, dict]:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-q', '-b', 'main')
    (root / 'governance').mkdir()
    (root / 'verify').mkdir()
    for wid in works:
        (root / f'workspace/cells/{wid}').mkdir(parents=True)

    node_lines = [
        '  - {id: C_if, kind: Contract, ports: [spec]}',
        f'  - {{id: C_budget, kind: Contract, ports: [{", ".join(works)}, total]}}',
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}',
    ]
    edge_lines = [
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}',
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}',
    ]
    for wid in works:
        node_lines.append(
            f'  - {{id: {wid}, kind: Work, level: L3, ports: [budget, out],'
            f' write_scope: [workspace/cells/{wid}/design.json]}}'
        )
        edge_lines.extend([
            f'  - {{kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: {wid}}}',
            f'  - {{kind: bind, from: C_if, port: spec, to: {wid}}}',
            f'  - {{kind: bind, from: C_budget, port: {wid}, to: {wid}}}',
            f'  - {{kind: bind, from: {wid}, port: budget, to: A_budget_check}}',
            f'  - {{kind: bind, from: {wid}, port: out, to: I_top}}',
        ])
    node_lines.extend([
        '  - {id: A_budget_check, kind: Check, ports: []}',
        '  - {id: I_top, kind: Integration, ports: [status]}',
    ])
    edge_lines.extend([
        '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}',
        '  - {kind: unlock, from: A_budget_check, requires: Pass, to: I_top}',
    ])
    (root / 'governance/dag.yaml').write_text(
        'schema: prism.dag/v1\nnodes:\n' + '\n'.join(node_lines) + '\nedges:\n' + '\n'.join(edge_lines) + '\n',
        encoding='utf-8',
    )

    alloc_lines = '\n'.join(f'  {w}: {{area_um2: 10000, idd_ua: 10}}' for w in works)
    est_lines = '\n'.join(f'  {w}: {{area_um2: 5000, idd_ua: 5}}' for w in works)
    budget_yaml = (
        f'epoch: {epoch}\n'
        f'total: {{area_um2: {10000 * len(works) + 5000}, idd_ua: {10 * len(works) + 5}}}\n'
        'reserve: {area_um2: 5000, idd_ua: 5}\n'
        f'allocations:\n{alloc_lines}\n'
        f'estimates:\n{est_lines}\n'
    )
    (root / 'governance/budget.yaml').write_text(budget_yaml, encoding='utf-8')
    budget_doc = {
        'epoch': epoch,
        'total': {'area_um2': 10000 * len(works) + 5000, 'idd_ua': 10 * len(works) + 5},
        'reserve': {'area_um2': 5000, 'idd_ua': 5},
        'allocations': {w: {'area_um2': 10000, 'idd_ua': 10} for w in works},
        'estimates': {w: {'area_um2': 5000, 'idd_ua': 5} for w in works},
        'rules': {'area_um2': 'Sum', 'idd_ua': 'Sum'},
    }

    plan = {
        'schema': 'prism.development-plan/v1',
        'epoch': epoch,
        'dag': {'work_nodes': list(works), 'integration_nodes': ['I_top']},
        'atomic_gates': {
            w: {
                'recipe': 'generic-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt'],
                'required_checks': ['drc'],
                'budget_axes': ['area_um2', 'idd_ua'],
            }
            for w in works
        },
        'subagent_tasks': {
            w: {
                'write_scope': [f'workspace/cells/{w}/design.json'],
                'architect': 'Plan',
                'builder': f'Edit {w}',
                'reviewer': 'Audit',
                'max_attempts': max_attempts,
                'escalation': 'human_review',
            }
            for w in works
        },
        'compute_budget': {
            'billing_mode': billing_mode,
            'hard_cap_usd_cents': hard_cap_usd_cents,
            'max_tokens': 500000,
            'max_cpu_minutes': max_cpu_minutes,
            'reserve_pct': 15,
            'warn_pct': warn_pct,
            'stop_pct': stop_pct,
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }
    if with_integration_gate:
        plan['integration_gate'] = {
            'node': 'I_top',
            'recipe': 'generic-top/v1',
            'oracle_cmd': 'verify/run_integration.py',
            'corners': ['tt'],
            'required_checks': ['top_lvs'],
        }
        (root / 'verify/run_integration.py').write_text(
            'import json\n'
            'print(json.dumps({\n'
            '    "schema": "prism.integration-measurement/v1",\n'
            '    "node": "I_top",\n'
            '    "recipe": "generic-top/v1",\n'
            '    "corners": ["tt"],\n'
            '    "checks": {"top_lvs": "Pass"},\n'
            '    "metrics": {"top_area_um2": 10000},\n'
            '    "artifacts": {"final_gds": "c" * 64, "extracted_netlist": "d" * 64},\n'
            '}))\n',
            encoding='utf-8',
        )
    (root / 'governance/plan.json').write_bytes(canonical(plan))
    (root / 'governance/contract.json').write_bytes(
        canonical({'schema': 'prism.contract/v1', 'chip_name': 'budget-feature-chip'})
    )
    work_script = (
        'import json, os, time\n'
        'from pathlib import Path\n'
        f'if {int(sleep_ms)} > 0:\n'
        f'    time.sleep({int(sleep_ms)} / 1000.0)\n'
        'work = os.environ["PRISM_WORK_ID"]\n'
        'design = json.loads(Path(f"workspace/cells/{work}/design.json").read_text())\n'
        'art_dir = os.environ.get("PRISM_ARTIFACTS_DIR")\n'
        'artifacts = {"raw_sha256": "b" * 64}\n'
        'if art_dir:\n'
        '    p = Path(art_dir) / f"{work}.txt"\n'
        '    p.write_text(f"artifact-{work}\\n", encoding="utf-8")\n'
        'print(json.dumps({\n'
        '    "schema": "prism.work-measurement/v1",\n'
        '    "work": work,\n'
        '    "recipe": "generic-l3/v1",\n'
        '    "corners": ["tt"],\n'
        '    "checks": {"drc": "Pass"},\n'
        '    "metrics": {"gain_db": int(design.get("gain_db", 40))},\n'
        '    "budget_usage": {"area_um2": int(design["area_um2"]), "idd_ua": int(design["idd_ua"])},\n'
        '    "artifacts": artifacts,\n'
        '}))\n'
    )
    (root / 'verify/run_work.py').write_text(work_script, encoding='utf-8')
    for wid in works:
        (root / f'workspace/cells/{wid}/design.json').write_text(
            json.dumps({'area_um2': 6000, 'idd_ua': 6, 'gain_db': 42}) + '\n',
            encoding='utf-8',
        )
    head = _commit(root, 'init budget feature chip')
    return head, plan, budget_doc


class ComputeBudgetCorePolicyTests(unittest.TestCase):
    def test_module_has_zero_floats_and_zero_hardcoded_currency_strings(self):
        src = (PACKAGE / 'prism_core' / 'compute_budget.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, float):
                self.fail(f'float literal forbidden in compute_budget.py: {node.value!r}')
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'float':
                self.fail('float() call forbidden in compute_budget.py')
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                self.fail('true-division (/) forbidden in compute_budget.py; use exact integer arithmetic')
        self.assertNotIn('$', src)

    def test_cpu_ms_to_minutes_ceil_integer_boundaries(self):
        self.assertEqual(compute_budget.cpu_ms_to_minutes_ceil(0), 0)
        self.assertEqual(compute_budget.cpu_ms_to_minutes_ceil(1), 1)
        self.assertEqual(compute_budget.cpu_ms_to_minutes_ceil(59_999), 1)
        self.assertEqual(compute_budget.cpu_ms_to_minutes_ceil(60_000), 1)
        self.assertEqual(compute_budget.cpu_ms_to_minutes_ceil(60_001), 2)
        for bad in (-1, 0.5, True, False, None, '60'):
            with self.assertRaises(ValueError):
                compute_budget.cpu_ms_to_minutes_ceil(bad)  # type: ignore[arg-type]

    def test_all_four_axes_five_boundary_points_at_100_pct(self):
        base_policy = {
            'billing_mode': 'metered',
            'hard_cap_usd_cents': 1000,
            'max_cpu_minutes': 120,
            'max_tokens': 500_000,
            'max_attempts': 4,
            'warn_pct': 80,
            'stop_pct': 100,
        }
        cases = [
            ('cpu_minutes', 'spent_cpu_ms', 120 * 60_000),
            ('usd_cents', 'spent_usd_cents', 1000),
            ('tokens', 'spent_tokens', 500_000),
            ('attempts', 'attempts_used', 4),
        ]
        for axis_tag, kw, cap in cases:
            with self.subTest(axis=axis_tag):
                base_kw = {
                    'spent_cpu_ms': 0,
                    'spent_usd_cents': 0,
                    'spent_tokens': 0,
                    'attempts_used': 0,
                }
                # 1. Just below (cap - 1): allowed (WARN because >= 80% for cap >= 4)
                st_below = compute_budget.evaluate_compute_budget(base_policy, **{**base_kw, kw: cap - 1})
                self.assertFalse(st_below['hard_stop'])
                self.assertEqual(st_below['violations'], [])
                self.assertIn(st_below['status'], ('OK', 'WARN'))

                # 2. Exact match (cap): allowed (consistent with HG2 spent > cap)
                st_eq = compute_budget.evaluate_compute_budget(base_policy, **{**base_kw, kw: cap})
                self.assertFalse(st_eq['hard_stop'])
                self.assertEqual(st_eq['violations'], [])
                self.assertEqual(st_eq['status'], 'WARN')

                # 3. Exceeded (cap + 1 and 999_999_999): STOP / hard_stop=True
                for over in (cap + 1, max(cap + 1, 999_999)):
                    st_over = compute_budget.evaluate_compute_budget(base_policy, **{**base_kw, kw: over})
                    self.assertTrue(st_over['hard_stop'])
                    self.assertEqual(st_over['status'], 'STOP')
                    self.assertTrue(any(f'compute_budget_exceeded:{axis_tag}' in v for v in st_over['violations']))

                # 4. Missing accounting (usage_verified=False): UNVERIFIED / hard_stop=True
                st_unv = compute_budget.evaluate_compute_budget(
                    base_policy, **{**base_kw, kw: 0}, usage_verified=False,
                )
                self.assertTrue(st_unv['hard_stop'])
                self.assertEqual(st_unv['status'], 'UNVERIFIED')
                self.assertIn('compute_budget_unverified: required usage accounting missing', st_unv['violations'])

                # 5. Negative / float / bool -> fail-closed ValueError
                for bad in (-1, 1.5, True, False):
                    with self.assertRaises(ValueError):
                        compute_budget.evaluate_compute_budget(base_policy, **{**base_kw, kw: bad})  # type: ignore[arg-type]

        # Zero mandatory caps rejected fail-closed
        for cap_key in ('max_cpu_minutes', 'max_tokens', 'max_attempts', 'hard_cap_usd_cents'):
            bad_pol = dict(base_policy, **{cap_key: 0})
            with self.assertRaises(ValueError):
                compute_budget.evaluate_compute_budget(bad_pol, spent_cpu_ms=0)

        # Missing policy rejected fail-closed
        with self.assertRaises(ValueError):
            compute_budget.extract_plan_budget_policy({})

    def test_billing_mode_subscription_and_included_zero_usd_cap(self):
        for mode in ('subscription', 'included'):
            with self.subTest(billing_mode=mode):
                pol = {
                    'billing_mode': mode,
                    'hard_cap_usd_cents': 0,
                    'max_cpu_minutes': 60,
                    'max_tokens': 100_000,
                    'max_attempts': 4,
                    'warn_pct': 70,
                    'stop_pct': 85,
                }
                ok = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=0, spent_usd_cents=0, spent_tokens=0)
                self.assertEqual(ok['status'], 'OK')
                self.assertFalse(ok['hard_stop'])
                self.assertEqual(ok['warnings'], [])
                self.assertEqual(ok['violations'], [])

                over = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=0, spent_usd_cents=1, spent_tokens=0)
                self.assertEqual(over['status'], 'STOP')
                self.assertTrue(over['hard_stop'])
                self.assertEqual(over['violations'], ['compute_budget_exceeded:usd_cents (1 > 0)'])

    def test_stop_pct_85_exact_integer_boundaries(self):
        pol = {
            'billing_mode': 'metered',
            'hard_cap_usd_cents': 1000,
            'max_cpu_minutes': 120,  # 85% = 102 min = 6_120_000 ms
            'max_tokens': 1003,      # 1003 * 85 = 85_255 -> 852 * 100 = 85_200 <= 85_255; 853 * 100 = 85_300 > 85_255
            'max_attempts': 4,
            'warn_pct': 70,
            'stop_pct': 85,
        }
        # CPU ms: 6_120_000 allowed (WARN), 6_120_001 stopped (STOP)
        st_cpu_ok = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=6_120_000, spent_usd_cents=0, spent_tokens=0)
        self.assertFalse(st_cpu_ok['hard_stop'])
        self.assertEqual(st_cpu_ok['status'], 'WARN')
        st_cpu_stop = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=6_120_001, spent_usd_cents=0, spent_tokens=0)
        self.assertTrue(st_cpu_stop['hard_stop'])
        self.assertEqual(st_cpu_stop['status'], 'STOP')
        self.assertTrue(any('compute_budget_exceeded:cpu_minutes' in v for v in st_cpu_stop['violations']))

        # Non-divisible tokens: 852 allowed, 853 stopped (exact integer cross-multiplication)
        st_tok_ok = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=0, spent_usd_cents=0, spent_tokens=852)
        self.assertFalse(st_tok_ok['hard_stop'])
        st_tok_stop = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=0, spent_usd_cents=0, spent_tokens=853)
        self.assertTrue(st_tok_stop['hard_stop'])
        self.assertTrue(any('compute_budget_exceeded:tokens' in v for v in st_tok_stop['violations']))

        # USD cents: 850 allowed, 851 stopped
        st_usd_ok = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=0, spent_usd_cents=850, spent_tokens=0)
        self.assertFalse(st_usd_ok['hard_stop'])
        st_usd_stop = compute_budget.evaluate_compute_budget(pol, spent_cpu_ms=0, spent_usd_cents=851, spent_tokens=0)
        self.assertTrue(st_usd_stop['hard_stop'])
        self.assertTrue(any('compute_budget_exceeded:usd_cents' in v for v in st_usd_stop['violations']))

        # HG2 Layer-0 compliance keeps 100% hard-cap compatibility when stop_pct is not enforced there
        self.assertEqual(
            hg2_dossier.evaluate_compute_budget_compliance({
                'hard_cap_usd_cents': 1000,
                'spent_usd_cents': 900,
                'max_cpu_minutes': 120,
                'spent_cpu_minutes': 110,
                'attempts_used': 4,
                'max_attempts': 4,
                'max_tokens': 1003,
                'spent_tokens': 950,
                'usage_verified': True,
            }),
            [],
        )


class ExplorationBudgetEnforcementTests(unittest.TestCase):
    def test_work_oracle_resume_inherits_cpu_and_attempts_and_rejects_tamper(self):
        with TemporaryDirectory(prefix='prism-w2b-work-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, _plan, _bud = _make_multi_work_budget_repo(
                repo, works=('W_a',), max_cpu_minutes=1, stop_pct=85, max_attempts=3,
            )
            ledger = base / 'trials.jsonl'
            budget_p = base / 'budget_acct.json'

            # Seed accounting near 85% of 1 minute (= 51_000 ms) with 1 prior attempt in epoch 1
            seed_doc = compute_budget.build_accounting_document(
                epoch=1,
                spent_cpu_ms=50_900,
                attempts_used=1,
                attempts_by_work={'W_a': 1},
                spent_usd_cents=0,
                spent_tokens=100,
            )
            budget_p.write_bytes(canonical(seed_doc) + b'\n')

            # Run succeeds (attempt 2 <= 3, pre-dispatch 50_900 <= 51_000) and monotonically adds CPU ms
            res1 = oracle_runner.run_work_oracle(
                repo, head, head, 'W_a',
                allow_unfrozen_dry_run=True, trial_ledger=ledger, budget_ledger=budget_p,
            )
            self.assertEqual(res1['gate']['result'], 'Pass')
            st1 = res1['compute_budget_status']
            self.assertGreaterEqual(st1['usage']['spent_cpu_ms'], 50_900)
            self.assertEqual(st1['usage']['attempts_used'], 2)

            # Now seed past 85% CPU stop threshold (51_001 ms > 51_000 ms) -> blocked before execution!
            over_doc = compute_budget.build_accounting_document(
                epoch=1,
                spent_cpu_ms=51_001,
                attempts_used=2,
                attempts_by_work={'W_a': 2},
            )
            budget_p.write_bytes(canonical(over_doc) + b'\n')
            with self.assertRaisesRegex(ValueError, 'compute_budget_exceeded:cpu_minutes'):
                oracle_runner.run_work_oracle(
                    repo, head, head, 'W_a',
                    allow_unfrozen_dry_run=True, trial_ledger=ledger, budget_ledger=budget_p,
                )

            # Tampering with persisted accounting file fails closed
            tampered = dict(over_doc, spent_cpu_ms=0)
            budget_p.write_bytes(canonical(tampered) + b'\n')
            with self.assertRaisesRegex(ValueError, 'tampered compute budget accounting ledger'):
                oracle_runner.run_work_oracle(
                    repo, head, head, 'W_a',
                    allow_unfrozen_dry_run=True, trial_ledger=ledger, budget_ledger=budget_p,
                )

            # Epoch isolation: epoch 2 accounting starts at 0 without discarding epoch 1
            ep2_entry, ep_map = compute_budget.validate_accounting_document(over_doc, epoch=2)
            self.assertEqual(ep2_entry['spent_cpu_ms'], 0)
            self.assertEqual(ep2_entry['attempts_used'], 0)
            self.assertEqual(ep_map['1']['spent_cpu_ms'], 51_001)

            # Symlink accounting file fails closed
            link_p = base / 'budget_link.json'
            os.symlink(budget_p, link_p)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                oracle_runner.run_work_oracle(
                    repo, head, head, 'W_a',
                    allow_unfrozen_dry_run=True, budget_ledger=link_p,
                )

    def test_parallel_dag_stops_dispatch_when_cumulative_cpu_exceeds_stop_pct(self):
        for scheduler in ('frontier', 'wave'):
            with self.subTest(scheduler=scheduler), TemporaryDirectory(prefix=f'prism-w2b-par-{scheduler}-') as td:
                base = Path(td)
                repo = base / 'chip'
                # 4 works, max_workers=2, each oracle sleeps 120ms, cap=1m @ 85% (= 51_000ms).
                # Pre-seed 50_950ms so after the first 2 concurrent workers run (~120ms+ each),
                # cumulative CPU exceeds 51_000ms and remaining works must be budget_stopped!
                head, _plan, _bud = _make_multi_work_budget_repo(
                    repo,
                    works=('W_a', 'W_b', 'W_c', 'W_d'),
                    max_cpu_minutes=1,
                    stop_pct=85,
                    max_attempts=4,
                    sleep_ms=120,
                )
                budget_p = base / 'dag_budget.json'
                seed_doc = compute_budget.build_accounting_document(
                    epoch=1,
                    spent_cpu_ms=50_950,
                    attempts_used=0,
                    attempts_by_work={},
                )
                budget_p.write_bytes(canonical(seed_doc) + b'\n')

                rep = oracle_runner.run_chip_dag(
                    repo, head, head,
                    allow_unfrozen_dry_run=True,
                    budget_ledger=budget_p,
                    max_workers=2,
                    scheduler=scheduler,
                )
                cbs = rep['compute_budget_status']
                self.assertTrue(cbs['hard_stop'], cbs)
                self.assertEqual(cbs['status'], 'STOP')
                self.assertGreater(cbs['usage']['spent_cpu_ms'], 51_000)
                # Both frontier and wave must halt pending/queued works once cumulative CPU crosses 51_000ms.
                self.assertLessEqual(len(rep['executed_works']), 2)
                self.assertTrue(rep.get('budget_stopped_works'), rep)
                self.assertTrue(
                    any(t['resolution'] == 'budget_stopped' for t in rep['frontier_trace']),
                    rep['frontier_trace'],
                )

                # Verify persisted accounting file is monotonically updated and valid
                persisted = json.loads(budget_p.read_text(encoding='utf-8'))
                entry, _ = compute_budget.validate_accounting_document(persisted, epoch=1)
                self.assertEqual(entry['spent_cpu_ms'], cbs['usage']['spent_cpu_ms'])
                self.assertEqual(entry['attempts_used'], len(rep['executed_works']))

    def test_resume_early_cutoff_preserves_monotonic_usage_and_existing_hashes_unchanged(self):
        with TemporaryDirectory(prefix='prism-w2b-resume-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, plan, budget_doc = _make_multi_work_budget_repo(
                repo, works=('W_a', 'W_b'), max_cpu_minutes=120, stop_pct=85, max_attempts=4, sleep_ms=30,
            )
            rec_p = base / 'receipts.json'
            art1 = base / 'arts1'
            art2 = base / 'arts2'
            budget_p = base / 'budget.json'

            rep1 = oracle_runner.run_chip_dag(
                repo, head, head,
                allow_unfrozen_dry_run=True,
                receipts_out=rec_p,
                artifacts_out=art1,
                budget_ledger=budget_p,
                max_workers=2,
            )
            self.assertEqual(sorted(rep1['executed_works']), ['W_a', 'W_b'])
            cpu_after_1 = rep1['compute_budget_status']['usage']['spent_cpu_ms']
            att_after_1 = rep1['compute_budget_status']['usage']['attempts_used']
            self.assertGreater(cpu_after_1, 0)
            self.assertEqual(att_after_1, 2)

            # Resume from valid receipts: 0 re-executions, 0 new CPU ms, monotonic (never reset to 0!)
            rep2 = oracle_runner.run_chip_dag(
                repo, head, head,
                allow_unfrozen_dry_run=True,
                receipts_in=rec_p,
                receipts_out=rec_p,
                artifacts_out=art2,
                budget_ledger=budget_p,
                max_workers=2,
            )
            self.assertEqual(rep2['executed_works'], [])
            self.assertEqual(sorted(rep2['reused_works']), ['W_a', 'W_b'])
            self.assertEqual(rep2['compute_budget_status']['usage']['spent_cpu_ms'], cpu_after_1)
            self.assertEqual(rep2['compute_budget_status']['usage']['attempts_used'], att_after_1)

            # Existing Artifact Manifest and Work Receipt hashes are 100% invariant (no budget fields leaked into hashed payloads)
            self.assertEqual(rep1['artifact_manifest_sha256'], rep2['artifact_manifest_sha256'])
            bundle = json.loads(rec_p.read_text(encoding='utf-8'))
            for wid in ('W_a', 'W_b'):
                env = bundle['receipts'][wid]
                self.assertNotIn('compute_budget_status', env['receipt'])
                rebuilt = build_work_receipt(
                    epoch=1,
                    work_id=wid,
                    oracle_tree_sha256=rep1['oracle_tree_sha256'],
                    design_sha256=env['receipt']['design_sha256'],
                    recorded_inputs=env['receipt']['recorded_inputs'],
                    measurement=env['receipt']['measurement'],
                    plan=plan,
                    budget_doc=budget_doc,
                )
                self.assertEqual(env['receipt_sha256'], rebuilt['receipt_sha256'])
                self.assertEqual(digest(env['receipt']), env['receipt_sha256'])


class F3VerificationRegressionTests(unittest.TestCase):
    """Regression coverage for F3 independent verification findings #1, #2, #3, #4, and #6."""

    def test_f3_finding_1_pr_ci_and_cli_fail_closed_on_budget_stop_and_preserve_status(self):
        # 1A. Paired control for run_chip_pr_ci: 10 ms step -> Pass; 51_001 ms step -> Fail with STOP reasons.
        for step_ms, expect_pass in ((10, True), (51_001, False)):
            with self.subTest(step_ms=step_ms), TemporaryDirectory(prefix=f'prism-f3-1a-{step_ms}-') as td:
                repo = Path(td) / 'chip'
                base_sha, _plan, _bud = _make_multi_work_budget_repo(
                    repo, works=('W_a', 'W_b', 'W_c'), max_cpu_minutes=1, stop_pct=85, max_attempts=3,
                    with_integration_gate=True,
                )
                _git(repo, 'checkout', '-q', '-b', 'cand')
                (repo / 'workspace/cells/W_a/design.json').write_text(
                    json.dumps({'area_um2': 5500, 'idd_ua': 3, 'gain_db': 46}), encoding='utf-8',
                )
                cand_sha = _commit(repo, 'candidate W_a update')
                _git(repo, 'checkout', '-q', 'main')
                _git(repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '-q', '--no-ff', 'cand', '-m', 'merge')
                merge_sha = _git(repo, 'rev-parse', 'HEAD')

                clock = [1_000_000_000]
                real_exec = oracle_runner._execute_work_in_isolated_scratch

                def _stepped_exec(*args, **kwargs):
                    res = real_exec(*args, **kwargs)
                    clock[0] += step_ms * 1_000_000
                    return res

                with (
                    patch.object(oracle_runner.time, 'monotonic_ns', side_effect=lambda: clock[0]),
                    patch.object(oracle_runner, '_execute_work_in_isolated_scratch', side_effect=_stepped_exec),
                ):
                    ci_rep = oracle_runner.run_chip_pr_ci(repo, base_sha, cand_sha, merge_sha, max_workers=1)

                self.assertIs(ci_rep['can_tapeout'], False)
                self.assertIs(ci_rep['can_promote'], False)
                if expect_pass:
                    self.assertEqual(ci_rep['result'], 'Pass')
                    self.assertEqual(ci_rep['executed_works'], ['W_a', 'W_b', 'W_c'])
                    self.assertNotIn('budget_stopped_works', ci_rep)
                else:
                    self.assertEqual(ci_rep['result'], 'Fail')
                    self.assertEqual(ci_rep['executed_works'], ['W_a'])
                    self.assertEqual(ci_rep['budget_stopped_works'], ['W_b', 'W_c'])
                    self.assertEqual(ci_rep['compute_budget_status']['status'], 'STOP')
                    self.assertIs(ci_rep['compute_budget_status']['hard_stop'], True)
                    self.assertIn('budget_stopped', ci_rep['stop_reasons'])

        # 1B. oracle-dag CLI after max_attempts exhausted must return non-zero and preserve STOP + violations.
        with TemporaryDirectory(prefix='prism-f3-1b-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, _plan, _bud = _make_multi_work_budget_repo(
                repo, works=('W_a',), max_cpu_minutes=10, stop_pct=85, max_attempts=2,
            )
            ledger = base / 'trials.jsonl'
            progress_p = base / 'progress.json'
            for _ in range(2):
                r = oracle_runner.run_work_oracle(
                    repo, head, head, 'W_a', allow_unfrozen_dry_run=True, trial_ledger=ledger,
                )
                self.assertEqual(r['gate']['result'], 'Pass')

            buf = StringIO()
            with redirect_stdout(buf):
                rc = cli.main([
                    'oracle-dag', '--dry-run-unfrozen',
                    '--root', str(repo),
                    '--frozen', head,
                    '--trial-ledger', str(ledger),
                    '--progress-out', str(progress_p),
                    '--json',
                ])
            self.assertNotEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload['executed_works'], [])
            self.assertEqual(payload['budget_stopped_works'], ['W_a'])
            cbs = payload['compute_budget_status']
            self.assertEqual(cbs['status'], 'STOP')
            self.assertIs(cbs['hard_stop'], True)
            self.assertTrue(any('compute_budget_exceeded:attempts (3 > 2)' in v for v in cbs['violations']), cbs)

    def test_f3_finding_2_resume_merges_receipts_in_monotonically_and_tracks_readonly_receipts(self):
        # 2A. Resuming from receipts_in=R with a brand-new empty trial_ledger preserves prior CPU/attempts/tokens.
        with TemporaryDirectory(prefix='prism-f3-2a-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, _plan, _bud = _make_multi_work_budget_repo(
                repo, works=('W_a',), max_cpu_minutes=10, stop_pct=85, max_attempts=4, sleep_ms=20,
            )
            rec_p = base / 'receipts.json'
            rep1 = oracle_runner.run_chip_dag(
                repo, head, head,
                allow_unfrozen_dry_run=True, receipts_out=rec_p, spent_tokens=912,
            )
            cpu1 = rep1['compute_budget_status']['usage']['spent_cpu_ms']
            self.assertGreater(cpu1, 0)
            self.assertEqual(rep1['compute_budget_status']['usage']['attempts_used'], 1)
            self.assertEqual(rep1['compute_budget_status']['usage']['spent_tokens'], 912)

            empty_tl = base / 'new_trials.jsonl'
            rep2 = oracle_runner.run_chip_dag(
                repo, head, head,
                allow_unfrozen_dry_run=True, receipts_in=rec_p, trial_ledger=empty_tl,
            )
            self.assertEqual(rep2['executed_works'], [])
            self.assertEqual(rep2['reused_works'], ['W_a'])
            u2 = rep2['compute_budget_status']['usage']
            self.assertEqual(u2['spent_cpu_ms'], cpu1)
            self.assertEqual(u2['attempts_used'], 1)
            self.assertEqual(u2['spent_tokens'], 912)

        # 2B. Repeated runs with only receipts_in=R (no receipts_out/trial_ledger/budget_ledger) enforce max_attempts=2.
        with TemporaryDirectory(prefix='prism-f3-2b-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, _plan, _bud = _make_multi_work_budget_repo(
                repo, works=('W_a',), max_cpu_minutes=10, stop_pct=85, max_attempts=2,
            )
            rec_p = base / 'receipts.json'
            rep1 = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, receipts_out=rec_p)
            self.assertEqual(rep1['executed_works'], ['W_a'])
            rec_bytes_before = rec_p.read_bytes()

            (repo / 'workspace/cells/W_a/design.json').write_text(
                json.dumps({'area_um2': 5200, 'idd_ua': 2, 'gain_db': 70}), encoding='utf-8',
            )
            cand2 = _commit(repo, 'edit W_a')

            # Second overall attempt (with only receipts_in=R) succeeds and records attempts_used=2.
            rep2 = oracle_runner.run_chip_dag(repo, head, cand2, allow_unfrozen_dry_run=True, receipts_in=rec_p)
            self.assertEqual(rep2['executed_works'], ['W_a'])
            self.assertEqual(rep2['compute_budget_status']['usage']['attempts_used'], 2)
            self.assertEqual(rec_p.read_bytes(), rec_bytes_before)

            # Third overall attempt (still only receipts_in=R) must be blocked by max_attempts=2!
            rep3 = oracle_runner.run_chip_dag(repo, head, cand2, allow_unfrozen_dry_run=True, receipts_in=rec_p)
            self.assertEqual(rep3['executed_works'], [])
            self.assertEqual(rep3['budget_stopped_works'], ['W_a'])
            self.assertEqual(rep3['compute_budget_status']['status'], 'STOP')
            self.assertIs(rep3['compute_budget_status']['hard_stop'], True)
            self.assertEqual(rep3['compute_budget_status']['usage']['attempts_used'], 2)
            self.assertEqual(rec_p.read_bytes(), rec_bytes_before)

    def _resume_chain(self, base: Path, *, max_attempts: int) -> SimpleNamespace:
        """First run writes receipts R at H. Later runs resume the edited candidate C from the same unchanged R."""
        repo, rec_dir = base / 'chip', base / 'receipts'
        head, _plan, _bud = _make_multi_work_budget_repo(
            repo, works=('W_a',), max_cpu_minutes=10, stop_pct=85, max_attempts=max_attempts, sleep_ms=20,
        )
        rec_dir.mkdir()
        rec_p = rec_dir / 'receipts.json'
        first = oracle_runner.run_chip_dag(repo, head, head, allow_unfrozen_dry_run=True, receipts_out=rec_p)
        self.assertEqual(first['executed_works'], ['W_a'])
        rec_bytes = rec_p.read_bytes()
        (repo / 'workspace/cells/W_a/design.json').write_text(
            json.dumps({'area_um2': 5200, 'idd_ua': 2, 'gain_db': 70}), encoding='utf-8',
        )
        cand = _commit(repo, 'edit W_a')

        def resume(attempts: int, *, revision: str = cand, executes: bool = True, **sources: Path) -> dict:
            report = oracle_runner.run_chip_dag(
                repo, head, revision, allow_unfrozen_dry_run=True, receipts_in=rec_p, **sources,
            )
            self.assertEqual(report['executed_works'], ['W_a'] if executes else [])
            self.assertEqual(report['compute_budget_status']['usage']['attempts_used'], attempts)
            self.assertEqual(rec_p.read_bytes(), rec_bytes)
            return report

        def assert_stopped(attempts: int, **sources: Path) -> None:
            with patch.object(oracle_runner, '_execute_work_in_isolated_scratch', side_effect=AssertionError('oracle must not run')):
                report = resume(attempts, executes=False, **sources)
            self.assertEqual(report['budget_stopped_works'], ['W_a'])
            self.assertEqual(report['compute_budget_status']['status'], 'STOP')
            self.assertIs(report['compute_budget_status']['hard_stop'], True)

        return SimpleNamespace(
            base=base, repo=repo, head=head, cand=cand, rec_p=rec_p, first=first, resume=resume, assert_stopped=assert_stopped,
        )

    def test_f3_reverify_finding_2_omitting_the_trial_ledger_keeps_the_receipt_accounting(self):
        with TemporaryDirectory(prefix='prism-f3-r2a-') as td:
            chain = self._resume_chain(Path(td), max_attempts=4)
            chain.resume(2)
            chain.resume(3)
            chain.resume(4, trial_ledger=chain.base / 'trials.jsonl')
            chain.assert_stopped(4)

            # The fifth run as its own CLI call exits 2 and names the exhausted axis.
            buf = StringIO()
            with redirect_stdout(buf):
                rc = cli.main([
                    'oracle-dag', '--dry-run-unfrozen', '--root', str(chain.repo), '--frozen', chain.head,
                    '--candidate', chain.cand, '--receipts-in', str(chain.rec_p),
                    '--progress-out', str(chain.base / 'progress.json'), '--json',
                ])
            payload = json.loads(buf.getvalue())
            self.assertEqual(rc, 2, payload)
            self.assertEqual(payload['executed_works'], [])
            self.assertEqual(payload['compute_budget_status']['usage']['attempts_used'], 4)
            self.assertIn('compute_budget_exceeded:attempts (5 > 4)', ' '.join(payload['compute_budget_status']['violations']))

    def test_f3_reverify_finding_2_switching_the_second_source_never_resets_usage(self):
        # Each second run names another source beside R. The third run then names R alone or R with a new one.
        second_sources = {
            'trial_ledger': {'trial_ledger': 'trials.jsonl'},
            'receipts_out': {'receipts_out': 'other_receipts.json'},
            'budget_ledger': {'budget_ledger': 'budget.json'},
            'budget_ledger beside trial_ledger': {'budget_ledger': 'budget.json', 'trial_ledger': 'trials.jsonl'},
        }
        third_sources = {
            'R only': {}, 'new trial_ledger': {'trial_ledger': 'trials2.jsonl'},
            'new receipts_out': {'receipts_out': 'third_receipts.json'}, 'new budget_ledger': {'budget_ledger': 'budget2.json'},
        }
        for label, sources in second_sources.items():
            with self.subTest(second_run=label), TemporaryDirectory(prefix='prism-f3-r2b-') as td:
                chain = self._resume_chain(Path(td), max_attempts=2)
                cpu_first = chain.first['compute_budget_status']['usage']['spent_cpu_ms']
                second = chain.resume(2, **{k: chain.base / v for k, v in sources.items()})
                cpu_second = second['compute_budget_status']['usage']['spent_cpu_ms']
                self.assertGreater(cpu_second, cpu_first)
                # Every source of the second run now holds the same total, so a later run may resume from any of them.
                files = [v if k == 'budget_ledger' else f'{v}.budget.json' for k, v in sources.items()]
                for name in ('receipts/receipts.json.budget.json', *files):
                    usage, _ = compute_budget.validate_accounting_document(json.loads((chain.base / name).read_text()), epoch=1)
                    self.assertEqual((usage['attempts_used'], usage['spent_cpu_ms']), (2, cpu_second), name)

                # Reusing the original H from R costs nothing and forgets nothing.
                reused = chain.resume(2, revision=chain.head, executes=False)
                self.assertEqual(reused['reused_works'], ['W_a'])
                self.assertEqual(reused['compute_budget_status']['usage']['spent_cpu_ms'], cpu_second)
                self.assertIs(reused['compute_budget_status']['hard_stop'], False)

                for third, new_sources in third_sources.items():
                    with self.subTest(third_run=third):
                        chain.assert_stopped(2, **{k: chain.base / v for k, v in new_sources.items()})

    @unittest.skipIf(os.geteuid() == 0, 'root ignores directory permissions')
    def test_f3_reverify_finding_2_readonly_receipts_mirror_to_the_fallback(self):
        for label, sources in (
            ('trial_ledger', {'trial_ledger': 'trials.jsonl'}), ('receipts_out', {'receipts_out': 'other_receipts.json'}),
        ):
            with self.subTest(second_run=label), TemporaryDirectory(prefix='prism-f3-r2c-') as td:
                base = Path(td)
                (base / 'tmp').mkdir()
                with patch.object(Path, 'home', return_value=base), patch.object(tempfile, 'tempdir', str(base / 'tmp')):
                    chain = self._resume_chain(base, max_attempts=2)
                    sidecar = chain.rec_p.with_name('receipts.json.budget.json')
                    before = sidecar.read_bytes()
                    chain.rec_p.parent.chmod(0o555)
                    try:
                        second = chain.resume(2, **{k: base / v for k, v in sources.items()})
                        self.assertEqual(sidecar.read_bytes(), before)
                        fallbacks = list((base / '.local/state/prism/receipt-budgets').glob('*.budget.json'))
                        self.assertEqual(len(fallbacks), 1)
                        mirrored, _ = compute_budget.validate_accounting_document(json.loads(fallbacks[0].read_text()), epoch=1)
                        self.assertEqual(mirrored['attempts_used'], 2)

                        with patch.object(tempfile, 'tempdir', str(base)):
                            reused = chain.resume(2, revision=chain.head, executes=False)
                        self.assertEqual(
                            reused['compute_budget_status']['usage']['spent_cpu_ms'],
                            second['compute_budget_status']['usage']['spent_cpu_ms'],
                        )
                        chain.assert_stopped(2)
                        chain.assert_stopped(2, trial_ledger=base / 'trials2.jsonl')
                    finally:
                        chain.rec_p.parent.chmod(0o755)

    def test_f3_finding_3_accounting_requires_sha256_and_epoch_consistency(self):
        valid_doc = compute_budget.build_accounting_document(
            epoch=1, spent_cpu_ms=51_001, attempts_used=0, attempts_by_work={},
        )
        # Missing accounting_sha256 must be rejected fail-closed.
        no_sha = {k: v for k, v in valid_doc.items() if k != 'accounting_sha256'}
        with self.assertRaisesRegex(ValueError, 'accounting_sha256'):
            compute_budget.validate_accounting_document(no_sha, epoch=1)

        # Explicit null accounting_sha256 must be rejected.
        with self.assertRaisesRegex(ValueError, 'accounting_sha256'):
            compute_budget.validate_accounting_document({**no_sha, 'accounting_sha256': None}, epoch=1)

        # Mutated epochs["1"] with top-level mismatch must be rejected even with a recomputed accounting_sha256!
        mismatched_body = {
            **no_sha,
            'epochs': {
                '1': {
                    'spent_cpu_ms': 0,
                    'attempts_used': 0,
                    'attempts_by_work': {},
                    'spent_usd_cents': 0,
                    'spent_tokens': 0,
                },
            },
        }
        rehashed_mismatch = {**mismatched_body, 'accounting_sha256': digest(mismatched_body)}
        with self.assertRaisesRegex(ValueError, 'inconsistent compute budget accounting'):
            compute_budget.validate_accounting_document(rehashed_mismatch, epoch=1)

        # Removing accounting_sha256 + zeroing epochs["1"] on disk must block run_work_oracle fail-closed.
        with TemporaryDirectory(prefix='prism-f3-3-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, _plan, _bud = _make_multi_work_budget_repo(
                repo, works=('W_a',), max_cpu_minutes=1, stop_pct=85, max_attempts=3,
            )
            tl = base / 'trials.jsonl'
            sidecar = base / 'trials.jsonl.budget.json'
            sidecar.write_bytes(canonical(mismatched_body) + b'\n')
            with self.assertRaisesRegex(ValueError, 'accounting_sha256'):
                oracle_runner.run_work_oracle(repo, head, head, 'W_a', allow_unfrozen_dry_run=True, trial_ledger=tl)

    def test_f3_finding_4_wave_stops_queued_works_and_work_oracle_records_failed_attempts(self):
        # 4A. Wave mode with 4 independent Works, 2 workers, 50_900 ms seed, 140 ms each stops queued Works 3 & 4.
        with TemporaryDirectory(prefix='prism-f3-4a-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, _plan, _bud = _make_multi_work_budget_repo(
                repo,
                works=('W_a', 'W_b', 'W_c', 'W_d'),
                max_cpu_minutes=1,
                stop_pct=85,
                max_attempts=4,
                sleep_ms=140,
            )
            budget_p = base / 'wave_budget.json'
            seed = compute_budget.build_accounting_document(
                epoch=1, spent_cpu_ms=50_900, attempts_used=0, attempts_by_work={},
            )
            budget_p.write_bytes(canonical(seed) + b'\n')
            rep = oracle_runner.run_chip_dag(
                repo, head, head,
                allow_unfrozen_dry_run=True, budget_ledger=budget_p, max_workers=2, scheduler='wave',
            )
            self.assertLessEqual(len(rep['executed_works']), 2, rep)
            self.assertEqual(len(rep['executed_works']) + len(rep.get('budget_stopped_works') or []), 4)
            self.assertEqual(rep['compute_budget_status']['status'], 'STOP')
            self.assertIs(rep['compute_budget_status']['hard_stop'], True)

        # 4B. Failing oracle (exit 1) in run_work_oracle still records attempts & CPU ms so attempt 3 is blocked!
        with TemporaryDirectory(prefix='prism-f3-4b-') as td:
            base = Path(td)
            repo = base / 'chip'
            head, _plan, _bud = _make_multi_work_budget_repo(
                repo, works=('W_a',), max_cpu_minutes=10, stop_pct=85, max_attempts=2,
            )
            (repo / 'workspace/cells/W_a/design.json').write_text('{}', encoding='utf-8')
            bad_cand = _commit(repo, 'broken design causing oracle exit 1')
            tl = base / 'trials.jsonl'
            sidecar = base / 'trials.jsonl.budget.json'

            for expected_att in (1, 2):
                with self.assertRaisesRegex(ValueError, 'oracle exited non-zero'):
                    oracle_runner.run_work_oracle(
                        repo, head, bad_cand, 'W_a', allow_unfrozen_dry_run=True, trial_ledger=tl,
                    )
                self.assertTrue(sidecar.is_file())
                acct, _ = compute_budget.validate_accounting_document(json.loads(sidecar.read_text(encoding='utf-8')), epoch=1)
                self.assertEqual(acct['attempts_used'], expected_att)
                self.assertEqual(acct['attempts_by_work']['W_a'], expected_att)

            with patch.object(oracle_runner, '_exec_oracle', side_effect=AssertionError('third oracle must not run')):
                with self.assertRaisesRegex(ValueError, r'compute_budget_exceeded:attempts \(3 > 2\)'):
                    oracle_runner.run_work_oracle(
                        repo, head, bad_cand, 'W_a', allow_unfrozen_dry_run=True, trial_ledger=tl,
                    )

    def test_f3_finding_6_hg2_budget_accounting_rejects_explicit_null_optional_keys(self):
        base_acct = {
            'hard_cap_usd_cents': 1000,
            'spent_usd_cents': 100,
            'max_cpu_minutes': 60,
            'spent_cpu_minutes': 10,
            'attempts_used': 1,
            'max_attempts': 4,
            'usage_verified': True,
        }
        # Omitted optional keys -> accepted.
        self.assertEqual(hg2_dossier.evaluate_compute_budget_compliance(dict(base_acct)), [])
        # Both present and exceeding -> violation reported.
        self.assertEqual(
            hg2_dossier.evaluate_compute_budget_compliance({**base_acct, 'max_tokens': 1000, 'spent_tokens': 1001}),
            ['compute_budget_exceeded:tokens (1001 > 1000)'],
        )
        # Explicit None (null) in either or both optional keys must raise ValueError!
        for bad_patch in (
            {'max_tokens': None, 'spent_tokens': 1001},
            {'max_tokens': 1000, 'spent_tokens': None},
            {'max_tokens': None, 'spent_tokens': None},
            {'max_tokens': None},
            {'spent_tokens': None},
            {'billing_mode': None},
            {'usage_verified': None},
        ):
            with self.subTest(bad_patch=bad_patch):
                with self.assertRaises(ValueError):
                    hg2_dossier.evaluate_compute_budget_compliance({**base_acct, **bad_patch})

        # Direct evaluate_compute_budget policy with explicit null max_tokens or billing_mode must also fail closed.
        with self.assertRaisesRegex(ValueError, 'max_tokens'):
            compute_budget.evaluate_compute_budget(
                {'hard_cap_usd_cents': 100, 'max_cpu_minutes': 10, 'max_attempts': 2, 'max_tokens': None},
                spent_cpu_ms=0,
            )
        with self.assertRaisesRegex(ValueError, 'billing_mode'):
            compute_budget.evaluate_compute_budget(
                {'hard_cap_usd_cents': 100, 'max_cpu_minutes': 10, 'max_attempts': 2, 'billing_mode': None},
                spent_cpu_ms=0,
            )


if __name__ == '__main__':
    unittest.main()
