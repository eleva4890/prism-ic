"""W2-F1B feature tests: pure integer compute budget policy, parallel enforcement, resume monotonicity, and hash invariance."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core import compute_budget, hg2_dossier
from prism_core.canonical import canonical, digest
from prism_core.chip_dag import build_work_receipt
from prism_runtime import oracle_runner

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
                if scheduler == 'frontier':
                    # Frontier dispatches at most max_workers=2 initially, then halts W_c/W_d!
                    self.assertLessEqual(len(rep['executed_works']), 2)
                    self.assertTrue(rep.get('budget_stopped_works'), rep)
                    self.assertTrue(
                        any(t['resolution'] == 'budget_stopped' for t in rep['frontier_trace']),
                        rep['frontier_trace'],
                    )
                else:
                    # Wave checks before each submit; once in-flight/committed crosses 51_000ms, later nodes stop.
                    self.assertTrue(rep['executed_works'])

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


if __name__ == '__main__':
    unittest.main()
