"""Tests for generic chip Merkle DAG evaluation, parallel waves, Meso Level-1 transfers, and PR CI."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prism_core.canonical import canonical
from prism_core.chip_dag import parallel_work_waves, propose_chip_meso_transfer
from prism_core.dag import compile_dag
from prism_runtime.cli import main
from prism_runtime.documents import parse_dag
from prism_runtime.oracle_runner import run_chip_dag, run_chip_pr_ci


L1_SCRIPT = """import json
print(json.dumps({
    "schema": "prism.l1-measurement/v1",
    "recipe": "generic-l1/v1",
    "corners": ["tt"],
    "metrics": {"headroom_mv": 150},
    "blockers": [],
    "raw_sha256": "a" * 64,
    "visuals": [],
}))
"""

WORK_SCRIPT = """import json, os
from pathlib import Path
work = os.environ["PRISM_WORK_ID"]
design = json.loads(Path(f"workspace/cells/{work}/design.json").read_text())
out = {
    "schema": "prism.work-measurement/v1",
    "work": work,
    "recipe": "generic-l3/v1",
    "corners": ["tt", "ss", "ff"],
    "checks": {"drc": design.get("drc", "Pass"), "lvs": "Pass"},
    "metrics": {"gain_db": int(design.get("gain_db", 45))},
    "budget_usage": {"area_um2": int(design["area_um2"]), "idd_ua": int(design["idd_ua"])},
    "artifacts": {"raw_sha256": "b" * 64},
}
if "published_ports" in design:
    out["published_ports"] = design["published_ports"]
print(json.dumps(out))
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def _commit(root: Path, msg: str) -> str:
    _git(root, 'add', '-A')
    _git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)
    return _git(root, 'rev-parse', 'HEAD')


def _build_multi_work_chip(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, 'init', '-q', '-b', 'main')
    (root / 'governance').mkdir()
    (root / 'verify').mkdir()
    for wid in ('W_analog', 'W_digital', 'W_io', 'W_top_analog'):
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
        '  - {id: C_budget, kind: Contract, ports: [W_analog, W_digital, W_io, W_top_analog, total]}\n'
        '  - {id: C_floorplan, kind: Contract, ports: [regions]}\n'
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}\n'
        '  - {id: W_analog, kind: Work, level: L3, ports: [budget, analog_out],'
        ' write_scope: [workspace/cells/W_analog/design.json]}\n'
        '  - {id: W_digital, kind: Work, level: L3, ports: [budget, dig_out],'
        ' write_scope: [workspace/cells/W_digital/design.json]}\n'
        '  - {id: W_io, kind: Work, level: L3, ports: [budget, io_out],'
        ' write_scope: [workspace/cells/W_io/design.json]}\n'
        '  - {id: W_top_analog, kind: Work, level: L3, ports: [budget, top_a_out],'
        ' write_scope: [workspace/cells/W_top_analog/design.json]}\n'
        '  - {id: A_budget_check, kind: Check, ports: []}\n'
        '  - {id: I_top, kind: Integration, ports: [status]}\n'
        'edges:\n'
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}\n'
        '  - {kind: bind, from: C_floorplan, port: regions, to: G1_walking_skeleton}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_digital}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_io}\n'
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_top_analog}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_analog}\n'
        '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_digital}\n'
        '  - {kind: bind, from: C_budget, port: W_digital, to: W_digital}\n'
        '  - {kind: bind, from: C_if, port: spec, to: W_io}\n'
        '  - {kind: bind, from: C_budget, port: W_io, to: W_io}\n'
        '  - {kind: bind, from: C_budget, port: W_top_analog, to: W_top_analog}\n'
        '  - {kind: bind, from: W_analog, port: analog_out, to: W_top_analog}\n'
        '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}\n'
        '  - {kind: bind, from: W_analog, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_digital, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_io, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_top_analog, port: budget, to: A_budget_check}\n'
        '  - {kind: bind, from: W_top_analog, port: top_a_out, to: I_top}\n'
        '  - {kind: bind, from: W_digital, port: dig_out, to: I_top}\n'
        '  - {kind: bind, from: W_io, port: io_out, to: I_top}\n'
        '  - {kind: unlock, from: A_budget_check, requires: Pass, to: I_top}\n',
        encoding='utf-8',
    )
    (root / 'governance/budget.yaml').write_text(
        'epoch: 1\n'
        'total: {area_um2: 75000, idd_ua: 75}\n'
        'reserve: {area_um2: 5000, idd_ua: 5}\n'
        'allocations:\n'
        '  W_analog: {area_um2: 20000, idd_ua: 25}\n'
        '  W_digital: {area_um2: 25000, idd_ua: 20}\n'
        '  W_io: {area_um2: 15000, idd_ua: 15}\n'
        '  W_top_analog: {area_um2: 10000, idd_ua: 10}\n'
        'estimates:\n'
        '  W_analog: {area_um2: 18000, idd_ua: 20}\n'
        '  W_digital: {area_um2: 12000, idd_ua: 10}\n'
        '  W_io: {area_um2: 10000, idd_ua: 8}\n'
        '  W_top_analog: {area_um2: 8000, idd_ua: 6}\n'
        'eco:\n'
        '  allowed_pairs:\n'
        '    - [W_analog, W_digital]\n'
        '  max_transfers_per_pair: 2\n'
        'eco_history: []\n',
        encoding='utf-8',
    )
    works = ('W_analog', 'W_digital', 'W_io', 'W_top_analog')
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
            'hard_cap_usd_cents': 2000,
            'max_tokens': 2000000,
            'max_cpu_minutes': 120,
            'reserve_pct': 15,
            'warn_pct': 80,
            'stop_pct': 100,
        },
        'abort_policy': {'stagnation_limit': 3, 'physical_impossibility_pct': 30, 'max_oracle_failures': 2},
    }
    (root / 'governance/plan.json').write_bytes(canonical(plan))
    (root / 'verify/run_l1.py').write_text(L1_SCRIPT, encoding='utf-8')
    (root / 'verify/run_work.py').write_text(WORK_SCRIPT, encoding='utf-8')

    (root / 'workspace/cells/W_analog/design.json').write_text(
        json.dumps({'area_um2': 18000, 'idd_ua': 20, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
        encoding='utf-8',
    )
    (root / 'workspace/cells/W_digital/design.json').write_text(
        json.dumps({'area_um2': 11000, 'idd_ua': 9}), encoding='utf-8',
    )
    (root / 'workspace/cells/W_io/design.json').write_text(
        json.dumps({'area_um2': 10000, 'idd_ua': 8}), encoding='utf-8',
    )
    (root / 'workspace/cells/W_top_analog/design.json').write_text(
        json.dumps({'area_um2': 8000, 'idd_ua': 6}), encoding='utf-8',
    )
    return _commit(root, 'hg1-freeze')


class GenericChipDagAndMesoTests(unittest.TestCase):
    def test_parallel_waves_merkle_early_cutoff_and_selective_stale(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            frozen = _build_multi_work_chip(chip)
            nodes = compile_dag(parse_dag((chip / 'governance/dag.yaml').read_bytes()))
            self.assertEqual(
                parallel_work_waves(nodes),
                [['W_analog', 'W_digital', 'W_io'], ['W_top_analog']],
            )

            # Unfrozen status-only check keeps all Works locked behind G1_walking_skeleton
            locked_rep = run_chip_dag(chip, frozen, frozen, status_only=True)
            self.assertFalse(locked_rep['dag_status']['nodes']['W_analog']['unlocked'])
            self.assertIn('G1_walking_skeleton', locked_rep['dag_status']['nodes']['W_analog']['locked_by'])

            # Wave execution runs all 4 Works across 2 parallel waves and unlocks I_top via A_budget_check
            rec_file = base / 'receipts.json'
            ledger_file = base / 'trials.jsonl'
            r1 = run_chip_dag(
                chip, frozen, frozen, allow_unfrozen_dry_run=True,
                receipts_out=rec_file, trial_ledger=ledger_file, max_workers=3,
            )
            self.assertEqual(r1['executed_works'], ['W_analog', 'W_digital', 'W_io', 'W_top_analog'])
            self.assertEqual(r1['reused_works'], [])
            self.assertEqual(r1['dag_status']['nodes']['A_budget_check']['verdict'], 'Pass')
            self.assertTrue(r1['dag_status']['nodes']['I_top']['unlocked'])

            # Re-run on identical snapshot reuses 100% of Valid receipts (0 oracle executions)
            r2 = run_chip_dag(
                chip, frozen, frozen, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=rec_file,
            )
            self.assertEqual(r2['executed_works'], [])
            self.assertEqual(r2['reused_works'], ['W_analog', 'W_digital', 'W_io', 'W_top_analog'])

            # Internal tuning of W_analog keeping published_ports.analog_out identical -> Early Cutoff on W_top_analog!
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 17500, 'idd_ua': 19, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                encoding='utf-8',
            )
            c_internal = _commit(chip, 'analog-internal-tune')
            r3 = run_chip_dag(
                chip, frozen, c_internal, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=rec_file,
            )
            self.assertEqual(r3['executed_works'], ['W_analog'])
            self.assertIn('W_top_analog', r3['reused_works'])
            self.assertIn('W_digital', r3['reused_works'])

            # Changing published_ports.analog_out invalidates W_top_analog while preserving W_digital and W_io!
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 17500, 'idd_ua': 19, 'published_ports': {'analog_out': {'vref_mv': 1210}}}),
                encoding='utf-8',
            )
            c_port_change = _commit(chip, 'analog-port-change')
            r4 = run_chip_dag(
                chip, frozen, c_port_change, allow_unfrozen_dry_run=True,
                receipts_in=rec_file, receipts_out=rec_file,
            )
            self.assertEqual(r4['executed_works'], ['W_analog', 'W_top_analog'])
            self.assertEqual(sorted(r4['reused_works']), ['W_digital', 'W_io'])

    def test_generic_meso_level1_transfer_reserve_protection_and_level_escalation(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            frozen = _build_multi_work_chip(chip)
            rec_file = base / 'receipts.json'
            run_chip_dag(chip, frozen, frozen, allow_unfrozen_dry_run=True, receipts_out=rec_file)

            # W_analog exceeds its 20,000 um^2 allocation (24,000 um^2); W_digital has 14,000 um^2 measured slack!
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 24000, 'idd_ua': 22, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                encoding='utf-8',
            )
            c_over = _commit(chip, 'analog-over-budget')
            rep = run_chip_dag(chip, frozen, c_over, allow_unfrozen_dry_run=True, receipts_in=rec_file)
            self.assertIn('W_analog', rep['failed_works'])
            self.assertEqual(len(rep['meso_proposals']), 1)
            prop = rep['meso_proposals'][0]
            self.assertEqual(prop['level'], 1)
            self.assertEqual(prop['route'], 'within_frozen_limits')
            self.assertFalse(prop['requires_hg1'])
            self.assertEqual(prop['pair'], ['W_digital', 'W_analog'])
            self.assertEqual(prop['invalidated_works'], ['W_analog', 'W_digital'])
            self.assertIn('W_io', prop['preserved_valid_works'])
            self.assertGreater(prop['net_regret_reduction_cents'], 0)

            # Unauthorized donor W_io -> Level 2 escalation (requires_hg1=True)
            nodes = compile_dag(parse_dag((chip / 'governance/dag.yaml').read_bytes()))
            budget_doc = json.loads(json.dumps(prop['candidate_budget']))
            plan = json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8'))
            l2_prop = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=budget_doc,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_io',
                demand_usage={'area_um2': 26000, 'idd_ua': 22, '__donor_measured_area_um2__': 10000,
                              '__donor_measured_idd_ua__': 8},
            )
            self.assertEqual(l2_prop['level'], 2)
            self.assertTrue(l2_prop['requires_hg1'])

            # Demand exceeding total chip cap after reserve (71,000 + 5,000 reserve > 75,000 total) -> Level 3
            l3_prop = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=budget_doc,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_digital',
                demand_usage={'area_um2': 71000, 'idd_ua': 22},
            )
            self.assertEqual(l3_prop['level'], 3)
            self.assertEqual(l3_prop['route'], 'system_review')

            # BUG-02 regression: Unallocated die/padring area (e.g. 640,000 total vs 325,000 allocated, 0 explicit reserve)
            # must NEVER be cannibalized by Meso Level-1 or mask an insufficient donor!
            loose_budget = {
                'epoch': 1,
                'total': {'area_um2': 640000, 'idd_ua': 80},
                'allocations': {
                    'W_analog': {'area_um2': 250000, 'idd_ua': 25},
                    'W_digital': {'area_um2': 50000, 'idd_ua': 20},
                    'W_io': {'area_um2': 15000, 'idd_ua': 15},
                    'W_top_analog': {'area_um2': 10000, 'idd_ua': 10},
                },
                'eco': {'allowed_pairs': [['W_analog', 'W_digital']], 'max_transfers_per_pair': 2},
                'eco_history': [],
            }
            conserved = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=loose_budget,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_digital',
                demand_usage={
                    'area_um2': 270000,
                    'idd_ua': 22,
                    '__donor_measured_area_um2__': 15000,
                    '__donor_measured_idd_ua__': 9,
                },
            )
            self.assertEqual(conserved['level'], 1)
            self.assertEqual(
                sum(v['area_um2'] for v in conserved['candidate_budget']['allocations'].values()),
                325000,
            )
            self.assertEqual(conserved['candidate_budget']['allocations']['W_digital']['area_um2'], 30000)
            self.assertEqual(conserved['invalidated_works'], ['W_analog', 'W_digital'])

            fake_donor = propose_chip_meso_transfer(
                nodes=nodes,
                plan=plan,
                budget_doc=loose_budget,
                dag_status=rep['dag_status'],
                receiver='W_analog',
                donor='W_digital',
                demand_usage={
                    'area_um2': 270000,
                    'idd_ua': 22,
                    '__donor_measured_area_um2__': 44000,  # Only 6,000 slack < 20,000 deficit!
                    '__donor_measured_idd_ua__': 9,
                },
            )
            self.assertEqual(fake_donor['level'], 2)
            self.assertEqual(fake_donor['route'], 'insufficient_slack')
            self.assertTrue(fake_donor['requires_hg1'])

    def test_generic_pr_merge_ci_verifier_and_cli_oracle_dag(self):
        with TemporaryDirectory() as td:
            base = Path(td)
            chip = base / 'chip'
            base_sha = _build_multi_work_chip(chip)

            # 1. Post-HG1 multi-Work PR branch modifying W_analog and W_digital simultaneously
            _git(chip, 'checkout', '-q', '-b', 'pr-work')
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 19000, 'idd_ua': 21, 'published_ports': {'analog_out': {'vref_mv': 1200}}}),
                encoding='utf-8',
            )
            (chip / 'workspace/cells/W_digital/design.json').write_text(
                json.dumps({'area_um2': 12500, 'idd_ua': 10}), encoding='utf-8',
            )
            head_work = _commit(chip, 'parallel-work-edits')
            _git(chip, 'checkout', '-q', 'main')
            _git(chip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-q', 'pr-work', '-m', 'merge-work')
            merge_work = _git(chip, 'rev-parse', 'HEAD')

            buf = StringIO()
            with redirect_stdout(buf):
                rc = main([
                    'oracle-dag', '--root', str(chip), '--frozen', base_sha,
                    '--candidate', head_work, '--pr-merge', merge_work, '--json',
                ])
            self.assertEqual(rc, 0)
            ci_out = json.loads(buf.getvalue())
            self.assertEqual(ci_out['phase'], 'post_hg1_work_dag')
            self.assertEqual(ci_out['result'], 'Pass')
            self.assertEqual(sorted(ci_out['executed_works']), ['W_analog', 'W_digital', 'W_io', 'W_top_analog'])

            # 2. Pre-HG1 Governance PR modifying governance/contract.json -> runs L1 Walking Skeleton
            _git(chip, 'checkout', '-q', '-b', 'pr-gov', base_sha)
            (chip / 'governance/contract.json').write_text('{"vout_mv": 1200}\n', encoding='utf-8')
            head_gov = _commit(chip, 'gov-edit')
            _git(chip, 'checkout', '-q', '-B', 'merge-gov-test', base_sha)
            _git(chip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-q', 'pr-gov', '-m', 'merge-gov')
            merge_gov = _git(chip, 'rev-parse', 'HEAD')
            gov_rep = run_chip_pr_ci(chip, base_sha, head_gov, merge_gov)
            self.assertEqual(gov_rep['phase'], 'pre_hg1_l1')
            self.assertEqual(gov_rep['result'], 'Pass')

            # 3. Adversarial PR mixing workspace/cells edit with verify/ tampering -> rejected fail-closed!
            _git(chip, 'checkout', '-q', '-b', 'pr-evil', base_sha)
            (chip / 'workspace/cells/W_analog/design.json').write_text(
                json.dumps({'area_um2': 999999, 'idd_ua': 999}), encoding='utf-8',
            )
            (chip / 'verify/run_work.py').write_text('# tampered\n' + WORK_SCRIPT, encoding='utf-8')
            head_evil = _commit(chip, 'evil-edit')
            _git(chip, 'checkout', '-q', '-B', 'merge-evil-test', base_sha)
            _git(chip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-q', 'pr-evil', '-m', 'merge-evil')
            merge_evil = _git(chip, 'rev-parse', 'HEAD')
            with self.assertRaisesRegex(ValueError, 'cannot mix governance/verify edits'):
                run_chip_pr_ci(chip, base_sha, head_evil, merge_evil)


if __name__ == '__main__':
    unittest.main()
