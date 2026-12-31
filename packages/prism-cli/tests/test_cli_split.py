"""W4-F1a verification tests for behavior-invariant cli.py -> cli_handlers/ decomposition."""
from __future__ import annotations

import argparse
import ast
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from prism_runtime import cli
from prism_runtime.cli_handlers import (
    json_command,
    legacy_cmds,
    oracle_hg2_cmds,
    pre_hg1_cmds,
    setup_cmds,
    tt_cmds,
)

PACKAGE = Path(__file__).resolve().parents[1]
ENGINE = PACKAGE.parents[1]
RUNTIME_DIR = PACKAGE / 'prism_runtime'
HANDLERS_DIR = RUNTIME_DIR / 'cli_handlers'
GOLDEN_DIR = PACKAGE / 'tests' / 'fixtures' / 'golden'
HANDLER_MODULES = ('setup_cmds', 'pre_hg1_cmds', 'oracle_hg2_cmds', 'tt_cmds', 'legacy_cmds')


def _cli_fanout(path: Path) -> tuple[set[str], set[str]]:
    """Return (internal_modules, all_modules) imported anywhere in ``path``."""
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    internal: set[str] = set()
    all_mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for al in node.names:
                all_mods.add(al.name)
                if al.name.startswith(('prism_core', 'prism_runtime')):
                    internal.add(al.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = node.module or ''
                if base == 'cli_handlers':
                    for al in node.names:
                        if al.name in HANDLER_MODULES:
                            mod = f'prism_runtime.cli_handlers.{al.name}'
                            internal.add(mod)
                            all_mods.add(mod)
                        else:
                            internal.add('prism_runtime.cli_handlers')
                            all_mods.add('prism_runtime.cli_handlers')
                elif base:
                    mod = f'prism_runtime.{base}'
                    internal.add(mod)
                    all_mods.add(mod)
                else:
                    for al in node.names:
                        mod = f'prism_runtime.{al.name}'
                        internal.add(mod)
                        all_mods.add(mod)
            elif node.module:
                if node.module == '__future__':
                    continue
                all_mods.add(node.module)
                if node.module.startswith(('prism_core', 'prism_runtime')):
                    internal.add(node.module)
    return internal, all_mods


def _tarjan_scc(nodes: list[str], edges: list[tuple[str, str]]) -> list[list[str]]:
    adj: dict[str, set[str]] = {n: set() for n in nodes}
    for src, dst in edges:
        if src in adj and dst in adj and src != dst:
            adj[src].add(dst)
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: dict[str, bool] = {}
    stack: list[str] = []
    clusters: list[list[str]] = []
    counter = [0]

    def strong(node: str) -> None:
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack[node] = True
        for nxt in sorted(adj[node]):
            if nxt not in index:
                strong(nxt)
                low[node] = min(low[node], low[nxt])
            elif on_stack.get(nxt):
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            comp: list[str] = []
            while True:
                m = stack.pop()
                on_stack[m] = False
                comp.append(m)
                if m == node:
                    break
            if len(comp) > 1:
                clusters.append(sorted(comp))

    for n in sorted(nodes):
        if n not in index:
            strong(n)
    return sorted(clusters)


def _extract_runtime_edges(modules: dict[str, Path]) -> list[tuple[str, str]]:
    edges: list[tuple[str, str]] = []
    for name, path in sorted(modules.items()):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        is_handler = name.startswith('cli_handlers.')
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                targets: list[str] = []
                if node.level:
                    if is_handler:
                        if node.level == 1:
                            if node.module:
                                targets.append(f'cli_handlers.{node.module.split(".")[0]}')
                            else:
                                targets.extend(f'cli_handlers.{al.name}' for al in node.names if f'cli_handlers.{al.name}' in modules)
                        elif node.level == 2:
                            if node.module:
                                targets.append(node.module.split('.')[0])
                            else:
                                targets.extend(al.name.split('.')[0] for al in node.names)
                    else:
                        if node.module == 'cli_handlers':
                            for al in node.names:
                                sub = f'cli_handlers.{al.name}'
                                targets.append(sub if sub in modules else 'cli_handlers.__init__')
                        elif node.module:
                            targets.append(node.module.split('.')[0])
                        else:
                            targets.extend(al.name.split('.')[0] for al in node.names)
                elif node.module and node.module.startswith('prism_runtime'):
                    parts = node.module.split('.')
                    if len(parts) == 1:
                        targets.extend(al.name.split('.')[0] for al in node.names)
                    elif parts[1] == 'cli_handlers' and len(parts) >= 3:
                        targets.append(f'cli_handlers.{parts[2]}')
                    else:
                        targets.append(parts[1])
                for target in targets:
                    if target in modules and target != name:
                        edges.append((name, target))
            elif isinstance(node, ast.Import):
                for al in node.names:
                    parts = al.name.split('.')
                    if parts[0] == 'prism_runtime' and len(parts) > 1:
                        target = f'cli_handlers.{parts[2]}' if parts[1] == 'cli_handlers' and len(parts) >= 3 else parts[1]
                        if target in modules and target != name:
                            edges.append((name, target))
    return edges


class CliSplitArchitectureTests(unittest.TestCase):
    def test_cli_loc_fanout_and_handler_module_sizes(self):
        cli_path = RUNTIME_DIR / 'cli.py'
        cli_loc = len(cli_path.read_text(encoding='utf-8').splitlines())
        self.assertLessEqual(cli_loc, 350, f'cli.py must stay <= 350 LOC, got {cli_loc}')

        internal_fanout, all_fanout = _cli_fanout(cli_path)
        self.assertLessEqual(len(internal_fanout), 12, f'cli.py internal fan-out > 12: {sorted(internal_fanout)}')
        self.assertLessEqual(len(all_fanout), 12, f'cli.py total fan-out > 12: {sorted(all_fanout)}')

        for mod_name in HANDLER_MODULES:
            mod_path = HANDLERS_DIR / f'{mod_name}.py'
            self.assertTrue(mod_path.is_file(), f'missing handler module {mod_path}')
            mod_loc = len(mod_path.read_text(encoding='utf-8').splitlines())
            self.assertGreaterEqual(mod_loc, 100, f'{mod_name}.py must not be a micro-file (< 100 LOC): {mod_loc}')

    def test_all_53_subcommands_registered_and_match_golden_surface(self):
        parser = cli._build_parser()
        subparsers_action = next(
            act for act in parser._actions if isinstance(act, argparse._SubParsersAction)
        )
        registered = list(subparsers_action.choices.keys())
        golden = json.loads((GOLDEN_DIR / 'cli_surface.json').read_text(encoding='utf-8'))
        golden_cmds = list(golden['commands'].keys())
        self.assertEqual(len(registered), 55)
        self.assertCountEqual(registered, golden_cmds)

        # Every subcommand must bind a callable handler default.
        for name, subparser in subparsers_action.choices.items():
            handler = subparser.get_default('handler')
            self.assertTrue(callable(handler), f'subcommand {name!r} missing callable handler')

        # Verify the 5 handler modules partition all 55 commands with 0 overlap.
        expected_partitions = {
            setup_cmds: {'dashboard', 'init', 'sync', 'doctor', 'launch', 'toolchain'},
            pre_hg1_cmds: {
                'interview-check', 'interview', 'ralplan', 'ralplan-evidence', 'ralplan-check',
                'hg1-dossier', 'hg1-precheck', 'work-controls', 'compile-graph', 'pre-hg1-diff', 'spice-check', 'schema',
                'epoch-transition', 'ci-verifier',
            },
            oracle_hg2_cmds: {
                'oracle-l1', 'oracle-work', 'oracle-dag', 'oracle-amend',
                'hg1-decision', 'hg1-trustful',
                'hg2-layer0', 'hg2-decision', 'hg2-dossier',
            },
            tt_cmds: {
                'tt-stage', 'tt-origin', 'tt-inspect', 'tt-rebuild',
                'tt-repo-check', 'tt-rename-check', 'tt-chip-import', 'tt-chip-stage', 'tt-chip-verify',
            },
            legacy_cmds: {
                'dag-status', 'gate-check', 'work-receipt', 'gate-ci',
                'hg1-request', 'ci-verify', 'hg1-intake', 'undine-work',
                'budget-audit', 'eco', 'prepare', 'try-design', 'select-winner',
                'work-pr', 'review', 'distill', 'epoch-init',
            },
        }
        union: set[str] = set()
        for mod, cmds in expected_partitions.items():
            self.assertEqual(union & cmds, set(), f'overlapping subcommands in {mod.__name__}')
            union |= cmds
        self.assertEqual(union, set(registered))

    def test_unidirectional_handler_dag_and_zero_active_chip_runtime_scc(self):
        modules: dict[str, Path] = {p.stem: p for p in sorted(RUNTIME_DIR.glob('*.py'))}
        for p in sorted(HANDLERS_DIR.glob('*.py')):
            modules[f'cli_handlers.{p.stem}'] = p
        edges = _extract_runtime_edges(modules)

        # No cli_handlers module may import cli or form cycles with sibling handlers.
        handler_keys = [k for k in modules if k.startswith('cli_handlers.')]
        for src, dst in edges:
            if src in handler_keys:
                self.assertNotEqual(dst, 'cli', f'reverse dependency {src} -> cli forbidden')
        self.assertEqual(_tarjan_scc(handler_keys, edges), [])

        # Active Chip Runtime SCC (including active cli_handlers) stays 0.
        baseline = json.loads((GOLDEN_DIR / 'scc_baseline.json').read_text(encoding='utf-8'))
        locked = baseline['enforcement']['locked_classifications']['prism_runtime']
        inactive = set(locked['legacy_mock_runtime']) | set(locked['legacy_undine_dac_runtime']) | {'cli_handlers.legacy_cmds'}
        active_mods = sorted(set(modules) - inactive)
        self.assertEqual(_tarjan_scc(active_mods, edges), [], 'Active Chip Runtime SCC must remain 0')

    def test_no_hardcoded_pdk_names_in_cli_or_handlers(self):
        pdk_tokens: set[str] = {'sky130', 'sg13g2', 'sg13cmos5l', 'gf180mcu', 'ihp-', 'ihp_'}
        for rec_path in sorted((ENGINE / 'toolchains/recipes/pdk').glob('*.json')):
            rec = json.loads(rec_path.read_text(encoding='utf-8'))
            rid = str(rec.get('id') or '').lower()
            if rid:
                pdk_tokens.add(rid)
                pdk_tokens.add(rid.replace('-', '_'))
                if '-' in rid:
                    pdk_tokens.add(rid.split('-', 1)[0] + '-')
            for sid in (rec.get('supported_ids') or []):
                s = str(sid).lower()
                if s:
                    pdk_tokens.add(s)
                    if '-' in s:
                        pdk_tokens.add(s.split('-', 1)[0] + '-')

        checked = [RUNTIME_DIR / 'cli.py', *(HANDLERS_DIR / f'{m}.py' for m in HANDLER_MODULES), HANDLERS_DIR / '__init__.py']
        for path in checked:
            text = path.read_text(encoding='utf-8').lower()
            for tok in sorted(pdk_tokens):
                self.assertNotIn(tok, text, f'{path.name} must not hardcode PDK token {tok!r}')


class CliSplitCompatAndDispatchTests(unittest.TestCase):
    def test_compat_aliases_and_patchable_gate_check_work_receipt(self):
        self.assertTrue(callable(cli.main))
        self.assertIs(cli._json_command, json_command)
        self.assertIs(cli._setup, setup_cmds._setup)
        self.assertIs(cli._oracle_l1, oracle_hg2_cmds._oracle_l1)
        self.assertIs(cli._oracle_work, oracle_hg2_cmds._oracle_work)
        self.assertIs(cli._oracle_dag, oracle_hg2_cmds._oracle_dag)
        self.assertIs(cli._schema_cmd, pre_hg1_cmds._schema_cmd)
        self.assertTrue(callable(cli.gate_check))
        self.assertTrue(callable(cli.work_receipt))

        # Patching prism_runtime.cli.gate_check / work_receipt must still intercept CLI dispatch.
        pin = 'a' * 40
        for cmd, target, extra in (
            ('gate-check', 'prism_runtime.cli.gate_check', []),
            ('work-receipt', 'prism_runtime.cli.work_receipt', ['--ci-sha', pin]),
        ):
            with self.subTest(cmd=cmd), patch(target, side_effect=KeyError('secret-detail')), redirect_stdout(StringIO()) as buf:
                rc = cli.main([cmd, '--mode', 'mock', '--root', str(PACKAGE), '--base', pin, '--node', 'W_a', '--json', *extra])
                self.assertEqual(rc, 2)
                rep = json.loads(buf.getvalue())
                self.assertEqual(rep['result'], 'Blocked')
                self.assertIs(rep['can_promote'], False)
                self.assertIn('KeyError', rep['error'])
                self.assertNotIn('secret-detail', buf.getvalue())

    def test_schema_list_dispatches_end_to_end(self):
        buf = StringIO()
        with redirect_stdout(buf):
            rc = cli.main(['schema', '--list', '--json'])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertIs(payload['can_promote'], False)
        self.assertEqual(len(payload['schemas']), 12)


if __name__ == '__main__':
    unittest.main()
