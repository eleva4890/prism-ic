"""Development CLI. The local mock gate has no official promotion authority."""
from __future__ import annotations

import argparse
from subprocess import TimeoutExpired
import sys

import yaml

from prism_core.canonical import canonical
from .cli_handlers import (
    legacy_cmds,
    oracle_hg2_cmds,
    pre_hg1_cmds,
    setup_cmds,
    tt_cmds,
)
from .gate import gate_check
from .receipts import work_receipt

# Backward-compatible handler aliases for callers importing private helpers from prism_runtime.cli.
_json_command = legacy_cmds.json_command
_setup = setup_cmds._setup
_dashboard = setup_cmds._dashboard
_launch = setup_cmds._launch
_toolchain_cmd = setup_cmds._toolchain_cmd
_oracle_l1 = oracle_hg2_cmds._oracle_l1
_oracle_work = oracle_hg2_cmds._oracle_work
_oracle_dag = oracle_hg2_cmds._oracle_dag
_hg2_layer0 = oracle_hg2_cmds._hg2_layer0
_hg2_decision = oracle_hg2_cmds._hg2_decision
_hg2_dossier = oracle_hg2_cmds._hg2_dossier
_interview_check = pre_hg1_cmds._interview_check
_interview_cmd = pre_hg1_cmds._interview_cmd
_ralplan_evidence = pre_hg1_cmds._ralplan_evidence
_ralplan_check = pre_hg1_cmds._ralplan_check
_hg1_dossier = pre_hg1_cmds._hg1_dossier
_pre_hg1_diff = pre_hg1_cmds._pre_hg1_diff
_spice_check = pre_hg1_cmds._spice_check
_compile_graph = pre_hg1_cmds._compile_graph
_schema_cmd = pre_hg1_cmds._schema_cmd


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='prism', description='PRISM v0.3.1 CLI')
    commands = parser.add_subparsers(required=True, dest='command')
    parsers: dict[str, argparse.ArgumentParser] = {
        'dashboard': commands.add_parser('dashboard', help='open a local development monitor without gate authority'),
        'init': commands.add_parser('init', help='initialize a local chip, Mock, or pinned Undine Phase 0 repository'),
        'sync': commands.add_parser('sync', help='regenerate managed files or compare their exact bytes'),
        'doctor': commands.add_parser('doctor', help='inspect the project, Pi runtime and external release pins'),
        'launch': commands.add_parser('launch', help='start Pi using the exact extensions tested by strict diagnosis'),
        'dag-status': commands.add_parser('dag-status', help='inspect mock Merkle validity; never an official gate'),
        'gate-check': commands.add_parser('gate-check', help='run a scoped local mock check; never an official gate'),
        'work-receipt': commands.add_parser('work-receipt', help='reverify unchanged Mock Work; dry-run or receipt-only ref'),
        'gate-ci': commands.add_parser('gate-ci', help='independently replay an Undine HG1, DAC Work or Mock PR gate'),
        'hg1-request': commands.add_parser('hg1-request', help='prepare a local Phase 0 verification request, never a Freeze'),
        'ci-verify': commands.add_parser('ci-verify', help='read GitHub API and match the current test merge to pinned CI'),
        'hg1-intake': commands.add_parser('hg1-intake', help='import a completed Personal Pi review on the original base'),
        'hg1-decision': commands.add_parser('hg1-decision', help='Personal HG1: checkpoint, signed ruling or manual merge'),
        'hg1-trustful': commands.add_parser(
            'hg1-trustful',
            allow_abbrev=False,
            help='trustful mode: register or sign with a local key (interactive TTY or chat flags)',
        ),
        'tt-stage': commands.add_parser('tt-stage', allow_abbrev=False, help='prepare a reference custom_gds caller offline'),
        'tt-origin': commands.add_parser('tt-origin', allow_abbrev=False, help='verify reference custom_gds origin via GitHub GET'),
        'tt-inspect': commands.add_parser('tt-inspect', help='recheck DAC reference streams without gate authority'),
        'tt-rebuild': commands.add_parser('tt-rebuild', help='regenerate and measure the DAC reference from frozen inputs'),
        'undine-work': commands.add_parser('undine-work', help='Personal DAC Work status, measurement or independent receipt check'),
        'budget-audit': commands.add_parser('budget-audit', help='inspect mock chip allocations, forecasts and ECO signals'),
        'eco': commands.add_parser('eco', help='replay an exhausted search and verify a Level 1 Mock budget transfer'),
        'prepare': commands.add_parser('prepare', help='read one Mock Work and its locked TB; optionally validate a charter'),
        'try-design': commands.add_parser('try-design', help='test bounded proposals from stdin in a linked Mock Worktree'),
        'select-winner': commands.add_parser('select-winner', help='replay all trial commits before Pareto ranking and audit'),
        'work-pr': commands.add_parser('work-pr', help='replay external evidence; dry-run unless --branch or --publish'),
        'review': commands.add_parser('review', help='inspect HG1 or HG2 without authorizing a checkpoint'),
        'distill': commands.add_parser('distill', help='extract measured Epoch knowledge; never advance the Epoch'),
        'epoch-init': commands.add_parser('epoch-init', help='compile the previous packet into an HG1 preview, no transition'),
        'epoch-transition': commands.add_parser(
            'epoch-transition',
            help='retire Epoch 1 Freeze via signed Epoch 1 HG2 NextEpoch/EarlyPivot ballot and export Epoch 2 handoff',
        ),
        'ci-verifier': commands.add_parser(
            'ci-verifier',
            help='resolve protected verification branch and classify PR (Work / Oracle Amendment / signed Epoch transition)',
        ),
        'oracle-l1': commands.add_parser('oracle-l1', help='run chip verify/ L1 oracle in an isolated read-only sandbox'),
        'oracle-work': commands.add_parser('oracle-work', help='run HG1-frozen verify/ Work oracle with write_scope guard'),
        'oracle-dag': commands.add_parser(
            'oracle-dag',
            help='evaluate generic chip Merkle DAG, run parallel Work waves with Early Cutoff, and propose Meso transfers',
        ),
        'oracle-amend': commands.add_parser(
            'oracle-amend',
            help='approve or list owner-signed post-HG1 Oracle Amendments (H-3)',
        ),
        'hg2-layer0': commands.add_parser(
            'hg2-layer0',
            help='deterministically convert verified oracle-dag output (+ archived artifacts) into HG2 Layer-0 signoff JSON',
        ),
        'hg2-decision': commands.add_parser(
            'hg2-decision',
            allow_abbrev=False,
            help='chip/v1 Personal HG2 preflight (--inspect), signing ceremony (--decision), and pre-ship check (--verify-preship)',
        ),
        'hg2-dossier': commands.add_parser('hg2-dossier', help='build 3-layer HG2 manifest, Reviewer Audit, and Dossier'),
        'interview-check': commands.add_parser(
            'interview-check',
            help='score Stage-1 Mixed-Signal IC specification ambiguity (optional before ralplan)',
        ),
        'interview': commands.add_parser(
            'interview',
            help='run a Stage-1 specification interview lifecycle action (start/status/answer/diff/resume/export) with external ledgers',
        ),
        'hg1-precheck': commands.add_parser('hg1-precheck', help='inspect HG1 preparation without executing a verifier'),
        'work-controls': commands.add_parser('work-controls', help='run one isolated control pair for diagnosis only'),
        'ralplan-evidence': commands.add_parser(
            'ralplan-evidence',
            help='run Feasibility Study, Walking Skeleton, and write_scope tamper probe in read-only sandbox',
        ),
        'ralplan-check': commands.add_parser(
            'ralplan-check',
            help='verify completed Stage-2 RALPLAN review records, Pre-Mortem bindings, cross-vendor Critic, and Macro guards',
        ),
        'ralplan': commands.add_parser(
            'ralplan',
            help='run, inspect, or collect headless Pre-HG1 ralplan sessions with strict exit codes (G-1)',
        ),
        'hg1-dossier': commands.add_parser(
            'hg1-dossier',
            help='compile SSOT-verified HG1 PDR Review HTML, Evidence Graph, and Manifest for freeze sign-off',
        ),
        'compile-graph': commands.add_parser(
            'compile-graph',
            help='statically compile chip DAG + plan into transitive write_scope overlays, blast radius, and critical path',
        ),
        'pre-hg1-diff': commands.add_parser(
            'pre-hg1-diff',
            help='mechanically diff Pre-HG1 governance/verify limits, corners, and constants between commits (V-15/V-21)',
        ),
        'spice-check': commands.add_parser(
            'spice-check',
            help='validate a SPICE subcircuit file against injection, negative values, and PDK allowlists (V-16)',
        ),
        'schema': commands.add_parser(
            'schema',
            help='export canonical JSON Schemas or run two-stage structured output validation for subagents',
        ),
        'toolchain': commands.add_parser(
            'toolchain',
            help='plan or verify chip-declared PDK and EDA tool versions via external trusted recipes',
        ),
        'tt-repo-check': commands.add_parser(
            'tt-repo-check',
            help='role-based repository identity & origin check (offline or read-only --online)',
        ),
        'tt-rename-check': commands.add_parser(
            'tt-rename-check',
            help='verify repository rename and optionally record append-only alias without touching old signatures',
        ),
        'tt-chip-import': commands.add_parser(
            'tt-chip-import',
            help='read-only intake validation of an existing Tiny Tapeout repository without renaming',
        ),
        'tt-chip-stage': commands.add_parser(
            'tt-chip-stage',
            help='stage shuttle-pinned Tiny Tapeout preview ZIP and canonical workflow outside chip repo (no push)',
        ),
        'tt-chip-verify': commands.add_parser(
            'tt-chip-verify',
            help='verify Tiny Tapeout tt_submission ZIP, official precheck XML, and optional shuttle record',
        ),
    }
    setup_cmds.register(parsers)
    pre_hg1_cmds.register(parsers)
    oracle_hg2_cmds.register(parsers)
    tt_cmds.register(parsers)
    legacy_cmds.register(
        parsers,
        gate_check_fn=lambda *a, **kw: gate_check(*a, **kw),
        work_receipt_fn=lambda *a, **kw: work_receipt(*a, **kw),
    )
    setup_cmds.register_language(parsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    budget_status = None
    try:
        with setup_cmds.output_language(args):
            return int(args.handler(args))
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        # A programming error and malformed evidence can look alike. Never echo keys or values.
        error = f'command could not process data ({type(exc).__name__})'
    except (OSError, ValueError, yaml.YAMLError, RecursionError, TimeoutExpired) as exc:
        error = str(exc)
        budget_status = getattr(exc, 'compute_budget_status', None)
        if budget_status is None and error.startswith('compute_budget_unverified:'):
            budget_status = {'status': 'UNVERIFIED', 'hard_stop': True, 'usage_verified': False, 'violations': [error]}
    if args.json:
        failure: dict[str, object] = {'command': args.command, 'result': 'Blocked', 'can_promote': False, 'error': error}
        if budget_status is not None:
            failure['compute_budget_status'] = budget_status
        if args.handler != _setup and getattr(args, 'mode', None):
            failure['domain'] = args.mode
        print(canonical(failure).decode('utf-8'))
    else:
        print(f'prism: {error}', file=sys.stderr)
    return 2
