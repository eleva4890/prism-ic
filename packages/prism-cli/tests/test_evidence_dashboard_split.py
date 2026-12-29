"""Behavior-preserving split of the Evidence Graph compiler and the dashboard progress projection (W3-F2).

The frozen SHA-256 values below were computed from the unsplit modules at commit 171fcb96.
"""
from __future__ import annotations

import ast
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core import evidence_graph, evidence_graph_hg1, evidence_projection, evidence_types
from prism_core.canonical import digest
from prism_runtime import dashboard_progress, dashboard_view
from prism_runtime.pre_hg1_runner import run_ralplan_evidence_pass
from tests import test_contracts_golden as golden
from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent

PACKAGE = Path(__file__).parents[1]
GRAPH_SHA256 = 'f973c54573098d2ced3b36fe8e24dfe31d0366470e951f75993a0de3c8f3a5a9'
VIEW_SHA256 = {'hg2_trr': 'f1bbdd77792bbab238f5ecd6245ed936a63ca2b0a1b492b8fd657763ca457fcd', 'work_gate': '939b4808261261a49989816a238f27c09c8394a65bbc9ecb1f7d0e3ee6525c34', 'hg1_pdr': 'f0d186581b488efeb28e29597af9e87d9f5e51804831d4c2ea469012add04d5d'}
DASHBOARD_SHA256 = '77b0b433f85b2385b033b9b216048ab3a9ca84755d62f75ec582c1d7b4e31ece'


def _signoff_inputs() -> dict:
    """Lifecycle facts that reach every section of the HG2 graph."""
    dut_a, dut_b = 'a' * 64, 'b' * 64
    return {
        'project': 'split-check', 'epoch': 2, 'candidate_id': 'cand_7',
        'trials': [
            {'trial_id': 't1', 'work': 'W_rx', 'result': 'Fail', 'reasons': ['gain low'], 'dut_sha256': dut_a, 'unverified_hypothesis': 'bias'},
            {'trial_id': 'cand_7', 'work': 'W_rx', 'result': 'Pass', 'summary': 'fixed'},
        ],
        'assumptions': [
            {'id': 'A1', 'summary': 'supply is stable', 'must_verify_before_tapeout': True},
            {'id': 'A2', 'summary': 'model guess', 'origin': 'ai_unverified', 'verified': True},
        ],
        'check_bindings': [
            {'scope': 'W_rx', 'check': 'ac', 'dut_sha256': dut_a, 'tb_sha256': dut_b},
            {'scope': 'W_rx', 'check': 'psrr', 'dut_sha256': dut_b},
            {'scope': 'W_mac', 'check': 'func'},
        ],
        'require_dut_sha256': True,
        'dag_states': {'W_mac': {'status': 'Stale', 'reasons': ['upstream_changed']}, 'I_top': {'status': 'Valid'}},
        'requirements': [
            {'block': 'W_rx', 'name': 'Gain', 'limit': 10, 'measured': 12, 'direction': 'min', 'unit': 'dB', 'corner': 'tt'},
            {'block': 'W_mac', 'name': 'Errors', 'limit': 0, 'measured': 2, 'unit': 'errors', 'corner': 'ss'},
            {'block': 'Top', 'name': 'Area', 'limit': 5, 'measured': 9, 'spec_tier': 'target', 'typ': 4, 'margin_text': '-4'},
        ],
        'coverage': [
            {'test': 'corners', 'planned': 5, 'executed': 3}, {'test': 'mc', 'planned': 2, 'executed': 2, 'failed': 1},
            {'test': 'smoke', 'planned': 1, 'executed': 1, 'note': 'ok'},
        ],
        'pending_checks': [{'id': 'PND-EMIR', 'summary': 'EM/IR not run', 'category': 'Power'}],
        'waivable_risks': [
            {'id': 'W1', 'rule': 'density', 'impact': 'yield'}, {'id': 'W2', 'classification': 'PENDING_CHECK', 'source': 'Reviewer'},
            {'id': 'W3', 'classification': 'ADVISORY', 'rule': 'naming'},
        ],
        'advisories': [{'id': 'ADV', 'summary': 'reuse the bias cell', 'note': 'Layout'}],
        'layer0_ci': {
            'all_can_tapeout': False, 'hg1_freeze_intact': False,
            'integration_policy': {
                'design_kind': 'mixed_signal', 'top_integration_node': 'I_top',
                'required_work_ids': ['W_rx', 'W_mac'], 'top_integration_covered_works': ['W_rx'],
            },
            'nodes': [
                {'id': 'W_rx', 'node_type': 'work', 'drc': 'PASS', 'lvs': 'FAIL (2)', 'can_tapeout': False},
                {'id': 'W_mac', 'node_type': 'work', 'drc': 'PENDING', 'lvs': '', 'can_tapeout': False},
                {'id': 'I_top', 'node_type': 'integration', 'drc': 'CLEAN', 'can_tapeout': True, 'covered_works': ['W_rx']},
            ],
            'must_checks': [
                {'contract_id': 'C1', 'metric': 'psrr', 'worst_measured': '40', 'worst_corner': 'ff', 'must_limit': '60', 'passed': False},
            ],
            'budget_accounting': {
                'hard_cap_usd_cents': 1000, 'spent_usd_cents': 250, 'max_cpu_minutes': 120, 'spent_cpu_minutes': 30,
                'attempts_used': 4, 'max_attempts': 4,
            },
        },
        'layer1_reviewer': {'verdict': 'BLOCK', 'p0_count': 1, 'model_id': 'reviewer/model'},
        'audit': {'rationale': 'gain margin is thin', 'findings': [{'id': 'F1', 'severity': 'P2', 'node': 'W_rx', 'summary': 'noise'}]},
        'attempt_budget': {'used': 4, 'max': 4, 'deadline': '2026-12-31'},
    }


def _progress_report() -> dict:
    """One valid `prism.chip-progress/v1` document that fills every optional dashboard section."""
    return {
        'schema': 'prism.chip-progress/v1', 'domain': 'chip', 'can_promote': False, 'can_tapeout': False,
        'project': 'split-check', 'profile': 'generic', 'commit_sha': 'c' * 40, 'work_nodes': ['W_a', 'W_b'],
        'work_waves': [['W_a'], ['W_b']], 'critical_path_works': ['W_a'], 'integration_label': 'I_top', 'dag_label': 'dag',
        'states': {'hg1': 'frozen', 'freeze': 'frozen', 'work': '1 / 2 Valid', 'unknown': 'dropped'}, 'work': {'W_a': 'Valid'},
        'updated_utc': '2026-12-26T00:00:00Z', 'charts': [{'label': 'Chip', 'rows': [{'metric': 'area_um2', 'value': 5, 'limit': None}]}],
        'agents': [{'number': 1, 'run': 2, 'role': 'Builder', 'state': 'running', 'attempt': 1, 'node': 'W_a'}],
        'workers': [{'id': 'w1', 'role': 'Builder', 'state': 'idle', 'node': 'W_b', 'model': 'm', 'vendor': 'v'}],
        'dossiers': {'hg1': '# HG1', 'hg2': ''}, 'signing': {'gate': 'HG1', 'note': 'local', 'repo_id': 5},
        'undine_ui': {'readonly': True, 'url': 'http://127.0.0.1:8000/', 'embed': True},
        'schematic': {'blocks': [{'id': 'a', 'label': 'A', 'x': 1, 'y': 2.5}], 'wires': [{'from': 'a', 'to': 'a'}]},
        'frontier_trace': [
            {'work': 'W_a', 'resolution': 'early_cutoff', 'on_critical_path': True}, {'work': 'W_b', 'resolution': 'executed_fail', 'completed_ms': 40},
            {'work': 'W_b', 'resolution': 'quarantined', 'quarantined_by': ['W_a']},
        ],
        'spec_margins': [{'name': 'Gain', 'measured': 12, 'limit': 10, 'target': 14, 'direction': 'min', 'unit': 'dB'}],
        'waveforms': [{'title': 'step', 'points': [[0, 0], [1, 1.5]], 'limit_high': 2}],
        'evidence_summary': {
            'near_cliffs': [{'name': 'Gain', 'tone': 'odd'}], 'trials': [{'trial_id': 't1', 'result': 'Fail'}], 'claims_total': 2,
            'regret_summary': {'recommended_transition': 'VERIFY', 'verify_net_cents': -5},
        },
        'blocked_reasons': [{'code': 'BLK', 'owner': 'nobody', 'next_action': 'fix'}],
        'pre_hg1_summary': {'interview_clarity_permille': 900, 'min_reserve_permille': -20},
        'pre_hg1_pipeline': {
            'stages': [{'id': 'interview', 'status': 'done', 'elapsed_s': 1.26, 'started_at_ms': 3, 'timeout_ms': 9, 'repair_retries': 1}],
            'active_role': {'role': 'planner', 'iteration': 1, 'started_at_ms': 4},
        },
        'ralplan_timebox': {'current_finding': 'F-1', 'cache_hits': ['x', 4], 'check_mode': 'fast'},
        'ralplan_iterations': [{
            'iteration': 1, 'status': 'REVISED', 'planner': {'ruled_out': [{'id': 'B', 'reason': 'area'}], 'assumptions': ['a'], 'elapsed_s': 2},
            'challenger': {'verdict': 'REVISE', 'concerns': ['c']}, 'critic': {'verdict': 'REJECT', 'p0_loopholes': ['p'], 'p1_findings': ['q']},
        }],
        'role_models': {'roles': [{'id': 'planner', 'model': 'm', 'warning': 'same vendor'}], 'warnings': ['w']},
        'interview_detail': {
            'dimensions': [{'id': 'spec', 'clarity_permille': 800}], 'essentials': [{'field': 'pdk', 'ok': True}],
            'scored_by': {'role': 'critic', 'independent': True}, 'next_question': {'question': 'Which corners?'},
        },
        'planning_activity': {'active': True, 'commits': 2, 'started_at_ms': 1, 'last_tool': 'edit'},
    }


def _ordered_sha256(document: dict) -> str:
    """Hash insertion order as well: node order and JSON key order are both part of the frozen behavior."""
    return sha256(json.dumps(document, ensure_ascii=False).encode('utf-8')).hexdigest()


class EvidenceGraphSplitTests(unittest.TestCase):
    def test_facade_reexports_every_public_name_from_its_single_definition(self):
        owners = {
            evidence_types: ('EDGE_KINDS', 'GRAPH_SCHEMA', 'NODE_KINDS', 'ORIGINS', 'RISK_CLASSES', 'verify_graph'),
            evidence_projection: ('QUERIES', 'VIEW_SCHEMA', 'project_view', 'verify_lossless_risk'),
            evidence_graph_hg1: ('compile_hg1_evidence_graph',),
            evidence_graph: ('compile_evidence_graph',),
        }
        self.assertEqual(sorted(evidence_graph.__all__), sorted(name for names in owners.values() for name in names))
        for module, names in owners.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertIs(getattr(evidence_graph, name), getattr(module, name))

    def test_signoff_graph_and_projections_keep_their_frozen_digests(self):
        graph = evidence_graph.compile_evidence_graph(**_signoff_inputs())
        self.assertEqual(_ordered_sha256(graph), GRAPH_SHA256)
        for query, expected in VIEW_SHA256.items():
            with self.subTest(query=query):
                view = evidence_graph.project_view(graph, query)
                self.assertEqual(view['graph_sha256'], digest(graph))
                if query in ('hg2_trr', 'work_gate'):
                    self.assertIn('Hard Blocker 6 件 / Reviewer', view['headline_reason'])
                self.assertEqual(_ordered_sha256(view), expected)
                self.assertFalse(view['tapeout_allowed'] or view['freeze_allowed'])

    def test_every_risk_and_assumption_is_projected_exactly_once(self):
        graph = evidence_graph.compile_evidence_graph(**_signoff_inputs())
        falsify = evidence_graph.project_view(graph)['falsify']
        groups = ('hard_blockers', 'pending_checks', 'waivable_risks', 'advisories')
        projected = [entry['node_id'] for group in groups for entry in falsify[group]]
        self.assertCountEqual(projected, [n['id'] for n in graph['nodes'] if n['kind'] == 'Risk'])
        self.assertCountEqual([a['node_id'] for a in falsify['assumptions']], [n['id'] for n in graph['nodes'] if n['kind'] == 'Assumption'])
        self.assertTrue(all(falsify[group] for group in groups))
        dropped = {'falsify': {**falsify, 'pending_checks': falsify['pending_checks'][1:]}}
        with self.assertRaisesRegex(ValueError, 'lossy risk projection'):
            evidence_projection.verify_lossless_risk(graph, dropped)

    def test_hg1_graph_keeps_its_section_order(self):
        with TemporaryDirectory(prefix='prism-split-hg1-') as td:
            chip = Path(td) / 'chip'
            _init_chip_repo(chip, headroom_uv=30000)
            evidence = run_ralplan_evidence_pass(chip)
        intent = _sample_intent()
        ralplan = _build_ralplan_from_evidence(intent, evidence)
        ralplan['status'] = 'ESCALATED_INFEASIBLE'
        graph = evidence_graph.compile_hg1_evidence_graph(intent_spec=intent, ralplan=ralplan)
        sections: list[str] = []
        for node in graph['nodes']:
            kind, _, rest = node['id'].partition(':')
            section = 'DEC:ai' if rest.startswith('ai_') else ('OPTIONS' if ':opt:' in node['id'] else
                      'BOUNDS' if ':feas:' in node['id'] or kind == 'REQ' else 'SKELETON' if ':skel:' in node['id'] else kind)
            if not sections or sections[-1] != section:
                sections.append(section)
        self.assertEqual(sections, ['ART', 'OPTIONS', 'BOUNDS', 'SKELETON', 'ASM', 'RSK', 'DEC:ai'])
        self.assertEqual(list(graph['tables']), [
            'specs', 'target_specs', 'spec_coverage', 'coverage', 'trials', 'alternatives', 'bindings', 'plot_plan', 'pre_mortem',
            'skeleton_checks', 'budget_envelope', 'axis_reserves', 'bottlenecks', 'meso_slack_plan',
        ])
        view = evidence_graph.project_view(graph, 'hg1_pdr')
        self.assertEqual((view['overall_status'], view['freeze_allowed'], view['tapeout_allowed']), ('EXPLORATION_BLOCKED', False, False))
        self.assertIs(graph['meta']['all_can_tapeout'], False)


class DashboardSplitTests(unittest.TestCase):
    def test_dashboard_view_keeps_its_public_names(self):
        self.assertIs(dashboard_view.INVALID, dashboard_progress.INVALID)
        for name in ('empty', 'project', 'snapshot'):
            self.assertTrue(callable(getattr(dashboard_view, name)))

    def test_full_progress_projection_keeps_its_frozen_bytes(self):
        view = dashboard_view.project('chip', _progress_report())
        self.assertIsNone(view['evidence_summary']['dut_equivalence_ok'])
        self.assertEqual(_ordered_sha256(view), DASHBOARD_SHA256)
        self.assertEqual(view['states'], {'hg1': 'frozen', 'freeze': 'frozen', 'work': '1 / 2 Valid'})
        sections = [key for key, _ in (*dashboard_progress._ACTIVITY_SECTIONS, *dashboard_progress._REVIEW_SECTIONS)]
        self.assertEqual({key for key in sections if key not in view}, {'xschem'})

    def test_a_malformed_section_is_omitted_and_leaves_the_others_untouched(self):
        whole = dashboard_view.project('chip', _progress_report())
        for key, _ in (*dashboard_progress._ACTIVITY_SECTIONS, *dashboard_progress._REVIEW_SECTIONS):
            if key in ('xschem', 'trajectory'):
                continue
            with self.subTest(section=key):
                view = dashboard_view.project('chip', {**_progress_report(), key: 'not a section'})
                self.assertEqual(view, {k: v for k, v in whole.items() if k != key})

    def test_reported_trajectory_wins_over_the_frontier_trace(self):
        derived = dashboard_view.project('chip', _progress_report())
        self.assertEqual([row['role'] for row in derived['trajectory']], ['EarlyCutoff', 'Frontier', 'Quarantine'])
        reported = dashboard_view.project('chip', {**_progress_report(), 'trajectory': [{'action': 'measured'}]})
        self.assertEqual([row['action'] for row in reported['trajectory']], ['measured'])
        self.assertEqual(reported['frontier_trace'], derived['frontier_trace'])

    def test_sections_cannot_grant_authority_or_skip_the_freeze_guard(self):
        report = _progress_report()
        report['pre_hg1_summary'] = {'freeze_allowed': True, 'can_tapeout': True}
        report['signing'] = {'gate': 'HG2', 'can_tapeout': True}
        view = dashboard_view.project('chip', report)
        self.assertIs(view['can_tapeout'], False)
        self.assertNotIn('can_tapeout', {**view['pre_hg1_summary'], **view['signing']})
        with self.assertRaises(ValueError):
            dashboard_view.project('chip', {**report, 'states': {'freeze': 'unfrozen'}})
        with self.assertRaises(ValueError):
            dashboard_view.project('chip', {**report, 'can_tapeout': True})


class SplitDependencyTests(unittest.TestCase):
    def test_new_modules_never_import_their_facade(self):
        for path, forbidden in {
            'prism_core/evidence_graph_hg1.py': {'evidence_graph', 'evidence_projection'},
            'prism_core/evidence_graph_hg2.py': {'evidence_graph', 'evidence_graph_hg1', 'evidence_projection'},
            'prism_core/evidence_projection.py': {'evidence_graph', 'evidence_graph_hg1', 'evidence_graph_hg2'},
            'prism_runtime/dashboard_progress.py': {'dashboard_view', 'dashboard', 'progress'},
        }.items():
            with self.subTest(module=path):
                imported: set[str] = set()
                for node in ast.walk(ast.parse((PACKAGE / path).read_text(encoding='utf-8'))):
                    if isinstance(node, ast.ImportFrom):
                        imported |= {(node.module or '').split('.')[-1], *(alias.name for alias in node.names)}
                self.assertFalse(imported & forbidden)

    def test_active_core_and_runtime_stay_free_of_import_cycles(self):
        for package in ('prism_core', 'prism_runtime'):
            with self.subTest(package=package):
                modules = golden._package_modules(package)
                bundle = golden._scc_bundle(
                    package, modules, golden._import_edges(package, modules), golden._module_classification(package, modules))
                self.assertEqual(bundle['active_only'], [])


if __name__ == '__main__':
    unittest.main()
