"""Unit and integration tests for Physical-Merkle Graph Compiler and Dependency-Frontier Scheduler."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical
from prism_core.dag import compile_dag
from prism_core.graph_compiler import (
    admit_frontier_ready,
    compile_execution_graph,
    complete_frontier_work,
    frontier_is_settled,
    init_frontier_state,
)
from prism_runtime.cli import main
from prism_runtime.documents import parse_dag
from prism_runtime.oracle_runner import run_chip_dag


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def _commit(root: Path, msg: str) -> str:
    _git(root, 'add', '-A')
    _git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)
    return _git(root, 'rev-parse', 'HEAD')


THREE_TIER_WORK_SCRIPT = """import json, os, time
from pathlib import Path

work = os.environ["PRISM_WORK_ID"]
design = json.loads(Path(f"workspace/cells/{work}/design.json").read_text())
sleep_ms = int(design.get("sleep_ms", 0))
if sleep_ms > 0:
    time.sleep(sleep_ms / 1000.0)

metrics = {"gain_db": int(design.get("gain_db", 45))}
for req_path in design.get("require_upstream_files", []):
    up_doc = json.loads(Path(req_path).read_text())
    metrics[Path(req_path).parent.name + "_marker"] = int(up_doc.get("marker", 0))

out = {
    "schema": "prism.work-measurement/v1",
    "work": work,
    "recipe": "generic-l3/v1",
    "corners": ["tt", "ss", "ff"],
    "checks": {"drc": design.get("drc", "Pass"), "lvs": "Pass"},
    "metrics": metrics,
    "budget_usage": {"area_um2": int(design["area_um2"]), "idd_ua": int(design["idd_ua"])},
    "artifacts": {"raw_sha256": "b" * 64},
}
if "published_ports" in design:
    out["published_ports"] = design["published_ports"]
print(json.dumps(out))
"""


def _build_three_tier_chip(root: Path) -> str:
    """Build 3-tier asymmetric DAG:
      Wave 1: W_bandgap (tier 1 analog), W_dig_fast (fast digital)
      Wave 2: W_afe (binds W_bandgap.vbg_out), W_dig_integ (binds W_dig_fast.dig_out ONLY)
      Wave 3: W_top (binds W_afe.afe_out -> 2-hop transitive dependency on W_bandgap!)
    """
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-q', '-b', 'main')
    (root / 'governance').mkdir()
    (root / 'verify').mkdir()
    works = ('W_bandgap', 'W_dig_fast', 'W_afe', 'W_dig_integ', 'W_top')
    for wid in works:
        (root / f'workspace/cells/{wid}').mkdir(parents=True)

    (root / 'prism.json').write_text(
        json.dumps({
            'schema': 'prism.project/v1',
            'mode': 'undine',
            'ci_sha': '1' * 40,
            'models': {
                'prism-architect': 'google-ai-ultra/gemini-3.1-pro:high',
                'prism-builder': 'google-ai-ultra/gemini-3.1-pro:medium',
                'prism-reviewer': 'anthropic/claude-opus-4-6:high',
            },
        }),
        encoding='utf-8',
    )
    (root / 'governance/dag.yaml').write_text(
        'schema: prism.dag/v1\nnodes:\n'
        '  - {id: C_if, kind: Contract, ports: [spec]}\n'
        '  - {id: C_budget, kind: Contract, ports: [W_bandgap, W_dig_fast, W_afe, W_dig_integ, W_top, total]}\n'
        '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
        '  - {id: W_bandgap, kind: Work, level: L3, ports: [budget, vbg_out],'
        ' write_scope: [workspace/cells/W_bandgap/design.json]}\n'
        '  - {id: W_dig_fast, kind: Work, level: L3, ports: [budget, dig_out],'
        ' write_scope: [workspace/cells/W_dig_fast/design.json]}\n'
        '  - {id: W_afe, kind: Work, level: L3, ports: [budget, afe_out],'
        ' write_scope: [workspace/cells/W_afe/design.json]}\n'
        '  - {id: W_dig_integ, kind: Work, level: L3, ports: [budget, dig_top_out],'
        ' write_scope: [workspace/cells/W_dig_integ/design.json]}\n'
        '  - {id: W_top, kind: Work, level: L3, ports: [budget, top_out],'
        ' write_scope: [workspace/cells/W_top/design.json]}\n'
        '  - {id: A_budget_check, kind: Check, ports: []}\n'
        '  - {id: I_top, kind: Integration, ports: [status]}\n'
        'edges:\n'
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_bandgap}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_dig_fast}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_afe}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_dig_integ}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_top}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_bandgap}\n'
        '  - {kind: bind, from: C_budget, port: W_bandgap, to: W_bandgap}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_dig_fast}\n'
        '  - {kind: bind, from: C_budget, port: W_dig_fast, to: W_dig_fast}\n'
        '  - {kind: bind, from: C_budget, port: W_afe, to: W_afe}\n'
        '  - {kind: bind, from: W_bandgap, port: vbg_out, to: W_afe}\n'
        '  - {kind: bind, from: C_budget, port: W_dig_integ, to: W_dig_integ}\n'
        '  - {kind: bind, from: W_dig_fast, port: dig_out, to: W_dig_integ}\n'
        '  - {kind: bind, from: C_budget, port: W_top, to: W_top}\n'
        '  - {kind: bind, from: W_afe, port: afe_out, to: W_top}\n'
        '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
        '  - {kind: bind, from: W_bandgap, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_dig_fast, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_afe, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_dig_integ, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_top, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_top, port: top_out, to: I_top}\n'
        '  - {kind: bind, from: W_dig_integ, port: dig_top_out, to: I_top}\n'
        '  - {kind: unlock, from: A_budget_check, requires: Pass, to: I_top}\n',
        encoding='utf-8',
    )
    (root / 'governance/budget.yaml').write_text(
        'epoch: 1\n'
        'total: {area_um2: 100000, idd_ua: 100}\n'
        'reserve: {area_um2: 15000, idd_ua: 15}\n'
        'allocations:\n'
        '  W_bandgap: {area_um2: 15000, idd_ua: 15}\n'
        '  W_dig_fast: {area_um2: 25000, idd_ua: 20}\n'
        '  W_afe: {area_um2: 20000, idd_ua: 20}\n'
        '  W_dig_integ: {area_um2: 15000, idd_ua: 15}\n'
        '  W_top: {area_um2: 10000, idd_ua: 15}\n'
        'eco:\n'
        '  allowed_pairs:\n'
        '    - [W_afe, W_dig_fast]\n'
        '  max_transfers_per_pair: 2\n'
        'eco_history: []\n',
        encoding='utf-8',
    )
    plan = {
        'schema': 'prism.development-plan/v1',
        'epoch': 1,
        'dag': {'work_nodes': list(works), 'integration_nodes': ['I_top']},
        'atomic_gates': {
            w: {
                'recipe': 'generic-l3/v1',
                'testbench': 'verify/run_work.py',
                'oracle_cmd': 'verify/run_work.py',
                'corners': ['tt', 'ss', 'ff'],
                'required_checks': ['drc', 'lvs'],
                'budget_axes': ['area_um2', 'idd_ua'],
            }
            for w in works
        },
        'subagent_tasks': {
            w: {
                'write_scope': [f'workspace/cells/{w}/design.json'],
                'architect': 'Plan',
                'builder': f'Edit {w} only',
                'reviewer': 'Audit',
                'max_attempts': 3,
                'escalation': 'level1_eco_or_human_review',
            }
            for w in works
        },
        'compute_budget': {
            'hard_cap_usd_cents': 2500,
            'max_tokens': 2500000,
            'max_cpu_minutes': 120,
            'reserve_pct': 15,
            'warn_pct': 80,
            'stop_pct': 100,
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }
    (root / 'governance/plan.json').write_bytes(canonical(plan))
    (root / 'verify/run_work.py').write_text(THREE_TIER_WORK_SCRIPT, encoding='utf-8')

    (root / 'workspace/cells/W_bandgap/design.json').write_text(
        json.dumps({
            'area_um2': 12000, 'idd_ua': 10, 'marker': 101,
            'published_ports': {'vbg_out': {'vbg_mv': 600}},
        }),
        encoding='utf-8',
    )
    (root / 'workspace/cells/W_dig_fast/design.json').write_text(
        json.dumps({
            'area_um2': 10000, 'idd_ua': 8, 'marker': 202,
            'published_ports': {'dig_out': {'bus_width': 7}},
        }),
        encoding='utf-8',
    )
    (root / 'workspace/cells/W_afe/design.json').write_text(
        json.dumps({
            'area_um2': 16000, 'idd_ua': 14, 'marker': 303,
            'require_upstream_files': ['workspace/cells/W_bandgap/design.json'],
            'published_ports': {'afe_out': {'gain_db': 52}},
        }),
        encoding='utf-8',
    )
    (root / 'workspace/cells/W_dig_integ/design.json').write_text(
        json.dumps({
            'area_um2': 9000, 'idd_ua': 7, 'marker': 404,
            'require_upstream_files': ['workspace/cells/W_dig_fast/design.json'],
            'published_ports': {'dig_top_out': {'states': 8}},
        }),
        encoding='utf-8',
    )
    # W_top requires BOTH 1-hop W_afe AND 2-hop ancestor W_bandgap in its isolated sandbox!
    (root / 'workspace/cells/W_top/design.json').write_text(
        json.dumps({
            'area_um2': 8000, 'idd_ua': 10, 'marker': 505,
            'require_upstream_files': [
                'workspace/cells/W_bandgap/design.json',
                'workspace/cells/W_afe/design.json',
            ],
            'published_ports': {'top_out': {'vout_mv': 1200}},
        }),
        encoding='utf-8',
    )
    return _commit(root, 'hg1-three-tier-freeze')


class GraphCompilerAndFrontierTests(unittest.TestCase):
    def test_compile_execution_graph_closures_critical_path_and_disjoint_scope(self):
        with TemporaryDirectory() as td:
            chip = Path(td) / 'chip'
            _build_three_tier_chip(chip)
            nodes = compile_dag(parse_dag((chip / 'governance/dag.yaml').read_bytes()))
            plan = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))

            cg = compile_execution_graph(
                nodes,
                plan,
                duration_hints_ms={
                    'W_bandgap': 4000,
                    'W_afe': 5000,
                    'W_top': 3000,
                    'W_dig_fast': 500,
                    'W_dig_integ': 600,
                },
            )
            from prism_core.review_facts import kickoff_comparison
            rows = kickoff_comparison(plan, cg, None, None)['upstream']
            self.assertEqual(next(r['receipt_inputs'] for r in rows if r['work'] == 'W_top'),
                             ['W_bandgap.@design', 'W_afe.@design'])
            self.assertTrue(cg['write_scope_disjoint'])
            self.assertEqual(cg['critical_path_works'], ['W_bandgap', 'W_afe', 'W_top'])
            self.assertEqual(cg['critical_path_ms'], 12000)
            self.assertEqual(cg['works']['W_bandgap']['blast_radius'], 2)
            self.assertEqual(cg['works']['W_bandgap']['transitive_dependents'], ['W_afe', 'W_top'])
            self.assertEqual(
                cg['works']['W_top']['overlay_write_scope'],
                [
                    'workspace/cells/W_afe/design.json',
                    'workspace/cells/W_bandgap/design.json',
                    'workspace/cells/W_top/design.json',
                ],
            )
            self.assertEqual(cg['works']['W_bandgap']['published_interface_ports'], ['vbg_out'])

            # Pure state machine sanity check
            st = init_frontier_state(cg)
            self.assertFalse(frontier_is_settled(st))
            fake_dag = {'nodes': {w: {'status': 'Unverified', 'next': 'verify'} for w in cg['work_order']}}
            adm1 = admit_frontier_ready(cg, st, fake_dag, max_workers=1)
            # With 1 worker slot, critical-path W_bandgap (bottom_level 12000) beats W_dig_fast (1100)!
            self.assertEqual(adm1['dispatch'], ['W_bandgap'])
            complete_frontier_work(cg, st, 'W_bandgap', passed=True)

            # CLI `prism compile-graph --root <chip> --json`
            buf = StringIO()
            with redirect_stdout(buf):
                rc = main(['compile-graph', '--root', str(chip), '--json'])
            self.assertEqual(rc, 0)
            cli_cg = json.loads(buf.getvalue())
            self.assertIs(cli_cg['can_promote'], False)
            self.assertEqual(len(cli_cg['compiled_graph_sha256']), 64)

    def test_three_tier_2hop_transitive_overlay_and_asymmetric_frontier_concurrency(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            frozen = _build_three_tier_chip(chip)

            # Edit 2-hop ancestor W_bandgap (marker 101 -> 999, slow 320ms) while W_dig_fast & W_dig_integ are 10ms each.
            (chip / 'workspace/cells/W_bandgap/design.json').write_text(
                json.dumps({
                    'area_um2': 12500, 'idd_ua': 11, 'marker': 999, 'sleep_ms': 320,
                    'published_ports': {'vbg_out': {'vbg_mv': 600}},
                }),
                encoding='utf-8',
            )
            (chip / 'workspace/cells/W_dig_fast/design.json').write_text(
                json.dumps({
                    'area_um2': 10000, 'idd_ua': 8, 'marker': 202, 'sleep_ms': 10,
                    'published_ports': {'dig_out': {'bus_width': 7}},
                }),
                encoding='utf-8',
            )
            (chip / 'workspace/cells/W_dig_integ/design.json').write_text(
                json.dumps({
                    'area_um2': 9000, 'idd_ua': 7, 'marker': 404, 'sleep_ms': 10,
                    'require_upstream_files': ['workspace/cells/W_dig_fast/design.json'],
                    'published_ports': {'dig_top_out': {'states': 8}},
                }),
                encoding='utf-8',
            )
            cand = _commit(chip, 'asymmetric-2hop-candidate')
            rec_out = base / 'receipts.json'

            rep = run_chip_dag(
                chip,
                frozen,
                cand,
                allow_unfrozen_dry_run=True,
                receipts_out=rec_out,
                max_workers=2,
                scheduler='frontier',
            )
            # Canonical topological executed_works order is preserved regardless of completion order!
            self.assertEqual(
                rep['executed_works'],
                ['W_bandgap', 'W_afe', 'W_dig_fast', 'W_dig_integ', 'W_top'],
            )
            # 2-hop ancestor W_bandgap marker=999 reached W_top's isolated /tmp sandbox!
            self.assertEqual(
                rep['work_results']['W_top']['measurement']['metrics']['W_bandgap_marker'],
                999,
            )
            # Frontier concurrency proof: Wave-2 W_dig_integ completed BEFORE Wave-1 W_bandgap finished!
            by_work = {t['work']: t for t in rep['frontier_trace']}
            self.assertLess(by_work['W_dig_integ']['completed_ms'], by_work['W_bandgap']['completed_ms'])

            # D2 Option A soundness: tuning W_bandgap (marker 999 -> 777) while keeping vbg_out
            # identical MUST re-execute bind-downstream W_afe and W_top because W_bandgap/design.json
            # is mounted into their sandboxes via overlay_write_scope (so W_top observes marker=777,
            # matching a fresh run!), while unrelated sibling branch W_dig_fast & W_dig_integ still
            # reuse their valid receipts in 0ms!
            (chip / 'workspace/cells/W_bandgap/design.json').write_text(
                json.dumps({
                    'area_um2': 11800, 'idd_ua': 10, 'marker': 777, 'sleep_ms': 5,
                    'published_ports': {'vbg_out': {'vbg_mv': 600}},
                }),
                encoding='utf-8',
            )
            cand_ec = _commit(chip, 'bandgap-internal-tune')
            rep_ec = run_chip_dag(
                chip,
                frozen,
                cand_ec,
                allow_unfrozen_dry_run=True,
                receipts_in=rec_out,
                receipts_out=rec_out,
                scheduler='frontier',
            )
            self.assertEqual(rep_ec['executed_works'], ['W_bandgap', 'W_afe', 'W_top'])
            self.assertEqual(
                rep_ec['reused_works'],
                ['W_dig_fast', 'W_dig_integ'],
            )
            self.assertEqual(
                rep_ec['work_results']['W_top']['measurement']['metrics']['W_bandgap_marker'],
                777,
            )
            ec_trace = {t['work']: t for t in rep_ec['frontier_trace']}
            self.assertEqual(ec_trace['W_dig_fast']['resolution'], 'early_cutoff')
            self.assertEqual(ec_trace['W_dig_integ']['resolution'], 'early_cutoff')
            self.assertEqual(ec_trace['W_dig_integ']['duration_ms'], 0)

    def test_selective_quarantine_collects_sibling_meso_slack_in_single_pass(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            frozen = _build_three_tier_chip(chip)

            # W_afe exceeds its 20,000 um^2 allocation (26,000 um^2) with NO prior receipts!
            # Frontier scheduler quarantines W_top (downstream of W_afe) while still completing
            # W_dig_fast (measured 10,000 / 25,000 -> 15,000 um^2 slack!) and generating a Level-1 Meso proposal!
            (chip / 'workspace/cells/W_afe/design.json').write_text(
                json.dumps({
                    'area_um2': 26000, 'idd_ua': 15, 'marker': 303,
                    'require_upstream_files': ['workspace/cells/W_bandgap/design.json'],
                    'published_ports': {'afe_out': {'gain_db': 52}},
                }),
                encoding='utf-8',
            )
            cand_fail = _commit(chip, 'afe-budget-exceeded')
            rep = run_chip_dag(
                chip,
                frozen,
                cand_fail,
                allow_unfrozen_dry_run=True,
                max_workers=2,
                scheduler='frontier',
            )
            self.assertIn('W_afe', rep['failed_works'])
            self.assertEqual(rep['quarantined_works'], {'W_top': ['W_afe']})
            self.assertNotIn('W_top', rep['executed_works'])
            self.assertIn('W_dig_fast', rep['executed_works'])
            self.assertIn('W_dig_integ', rep['executed_works'])
            self.assertEqual(len(rep['meso_proposals']), 1)
            prop = rep['meso_proposals'][0]
            self.assertEqual(prop['level'], 1)
            self.assertEqual(prop['pair'], ['W_dig_fast', 'W_afe'])


if __name__ == '__main__':
    unittest.main()
