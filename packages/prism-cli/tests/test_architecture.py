"""Static invariants that also apply when no Pi or EDA runtime is installed."""
import ast
from pathlib import Path
import tomllib
import unittest

PACKAGE = Path(__file__).parents[1]
ENGINE = PACKAGE.parents[1]


def _core_import_graph():
    """Map each prism_core module to the prism_core modules it imports, including function-local imports."""
    modules = {path.stem: path for path in (PACKAGE / 'prism_core').glob('*.py')}
    graph = {}
    for name, path in modules.items():
        targets = set()
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ImportFrom):
                parts = (node.module or '').split('.')
                if node.level:
                    parts = ['prism_core', *filter(None, parts)]
                if parts[0] == 'prism_core':
                    targets.update([parts[1]] if len(parts) > 1 else [alias.name for alias in node.names])
            elif isinstance(node, ast.Import):
                targets.update(a.name.split('.')[1] for a in node.names if a.name.startswith('prism_core.'))
        graph[name] = targets & set(modules)
    return graph


def _modules_in_cycles(graph):
    """Return every module that can reach itself."""
    cyclic = set()
    for start in graph:
        seen, stack = set(), list(graph[start])
        while stack:
            name = stack.pop()
            if name not in seen:
                seen.add(name)
                stack.extend(graph.get(name, ()))
        if start in seen:
            cyclic.add(start)
    return cyclic


class ArchitectureTests(unittest.TestCase):
    def test_kernel_is_pure_and_the_cli_belongs_to_runtime(self):
        scripts = tomllib.loads((PACKAGE / 'pyproject.toml').read_text())['project']['scripts']
        self.assertEqual(scripts, {'prism': 'prism_runtime.cli:main'})
        for path in (PACKAGE / 'prism_core').rglob('*.py'):
            with self.subTest(module=path.name):
                for node in ast.walk(ast.parse(path.read_text())):
                    if isinstance(node, ast.ImportFrom) and not node.level:
                        self.assertIn(node.module, {'collections', 'dataclasses', 'math', 'typing'})
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertIn(alias.name, {'ast', 'hashlib', 'json', 'heapq', 're'})
                    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        self.assertNotIn(node.func.id, {'open', 'exec', 'eval', '__import__'})

    def test_active_core_has_no_import_cycle(self):
        graph = _core_import_graph()
        self.assertIn('canonical', graph['evidence_types'])
        # Frozen legacy cycle (attestation -> dac_work). It may shrink, but no other module may join it.
        legacy = {'attestation', 'dac', 'dac_release', 'dac_work', 'tt_origin'}
        self.assertLessEqual(_modules_in_cycles(graph), legacy | {'assurance'})
        active = {name: targets - legacy for name, targets in graph.items() if name not in legacy}
        self.assertEqual(_modules_in_cycles(active), set())

    def test_adapters_cannot_import_decision_policy_or_the_runtime(self):
        for path in (PACKAGE / 'adapters').rglob('*.py'):
            for node in ast.walk(ast.parse(path.read_text())):
                modules = []
                if isinstance(node, ast.ImportFrom) and not node.level:
                    modules = [node.module]
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                for module in modules:
                    if module.split('.')[0] in {'prism_core', 'prism_runtime'}:
                        self.assertEqual(module, 'prism_core.canonical', path)

    def test_reference_benches_are_outside_the_installed_packages(self):
        adapter = PACKAGE / 'adapters/undine'
        for retired in ('measure.py', 'netlist.py', 'skeleton.py', 'fixtures/rc', 'fixtures/skeleton'):
            self.assertFalse((adapter / retired).exists(), retired)
        for package in ('prism_runtime', 'adapters'):
            for path in (PACKAGE / package).rglob('*.py'):
                for node in ast.walk(ast.parse(path.read_text())):
                    if isinstance(node, ast.ImportFrom):
                        self.assertNotEqual((node.module or '').split('.')[0], 'examples', path)
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertNotEqual(alias.name.split('.')[0], 'examples', path)

    def test_exactly_one_distribution_and_no_parallel_javascript_policy(self):
        for key in ['package.json', 'package-lock.json', 'prism_core/cli.js', 'release/promote.js',
                    'pi-extension/index.js', '.github/workflows/prism-v031-gate.yml']:
            self.assertFalse((ENGINE / key).exists(), key)
        self.assertFalse((PACKAGE / 'prism_core/cli.py').exists())
        extension = ENGINE / 'packages/pi-extension'
        start_sh = extension / 'start.sh'
        self.assertTrue(start_sh.is_file())
        if (ENGINE / '.git').exists():
            import subprocess
            proc = subprocess.run(
                ['git', '-C', str(ENGINE), 'ls-files', '-s', '--', 'packages/pi-extension/start.sh'],
                capture_output=True, text=True,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                self.assertTrue(
                    proc.stdout.startswith('100755 '),
                    f'packages/pi-extension/start.sh must keep executable git mode 100755, got: {proc.stdout.strip()}',
                )
        for folder in ('functions', 'hooks', 'actions'):
            for source in (extension / folder).rglob('*.ts'):
                code = source.read_text()
                if source == extension / 'functions/prismSkeletonGate.ts':
                    self.assertEqual(code.count('checkpoint('), 1)
                    self.assertLess(code.index('hg1-decision --mode undine'), code.index('ctx.checkpoint('))
                    self.assertLess(code.index('ready_for_checkpoint'), code.index('ctx.checkpoint('))
                    for option in ('--activate', '--signature', '--decision', 'ssh-keygen'):
                        self.assertNotIn(option, code)
                else:
                    self.assertNotIn('checkpoint(', code, 'only the enrolled Undine HG1 path may ask a human')

    def test_generic_core_and_oracle_runner_are_chip_and_pdk_agnostic(self):
        generic_core = {
            '__init__', '_hg1_table', 'analysis', 'assumptions', 'assurance', 'atomic', 'bayesian_loop',
            'budget', 'canonical', 'chip_dag', 'compute_budget', 'connectivity', 'dag', 'decision', 'evidence_graph',
            'evidence_graph_hg1', 'evidence_graph_hg2', 'evidence_projection', 'evidence_types',
            'floorplan', 'gates', 'design_contract', 'obligations', 'contract_changes', 'chip_epoch', 'pex_netlist', 'review_comparison',
            'graph_compiler', 'hg1', 'hg2_dossier', 'knowledge', 'merkle', 'meso', 'oracle_amendment', 'plan', 'plan_lint', 'pre_hg1',
            'pre_hg1_coverage', 'pre_hg1_diff', 'pre_hg1_feasibility', 'pre_hg1_interview', 'pre_hg1_ralplan', 'review_facts',
            'repo_identity', 'review', 'review_plots', 'review_references', 'schemas',
            'search', 'spice_guard', 'toolchain', 'work_contract',
        }
        # Shuttle-specific pure verification modules (Tiny Tapeout SKY profiles & precheck evidence).
        shuttle_core = {'tt_shuttle', 'tt_evidence'}
        # Two bridge modules still reference legacy DAC/buffer_bank helpers until external extraction.
        legacy_bridge_core = {'attestation', 'epoch'}
        # Frozen legacy reference modules kept only until extracted to an external reference-chips repo.
        # New chips/PDKs must live in prism-chip-template-derived repositories, never in prism_core.
        legacy_reference_core = {
            'bank_ci', 'bank_gates', 'buffer_bank', 'dac', 'dac_bias', 'dac_density',
            'dac_gates', 'dac_layout', 'dac_lvs', 'dac_micro', 'dac_pex', 'dac_physical',
            'dac_rail', 'dac_rehearsal', 'dac_release', 'dac_source', 'dac_submission',
            'dac_test', 'dac_work', 'hg2', 'hg2_ci', 'l1', 'sensor', 'tt_origin',
        }
        actual_core = {p.stem for p in (PACKAGE / 'prism_core').glob('*.py')}
        self.assertEqual(actual_core, generic_core | shuttle_core | legacy_bridge_core | legacy_reference_core)

        forbidden = ('dac', 'sensor', 'bank', 'buffer_bank', 'sky130', 'sg13g2', 'tt_', 'adapters')
        checked = [PACKAGE / 'prism_core' / f'{name}.py' for name in sorted(generic_core)]
        checked.append(PACKAGE / 'prism_runtime/oracle_runner.py')
        for path in checked:
            with self.subTest(module=path.name):
                for node in ast.walk(ast.parse(path.read_text())):
                    targets = []
                    if isinstance(node, ast.ImportFrom):
                        if node.module:
                            targets.append(node.module)
                        targets.extend(alias.name for alias in node.names)
                    elif isinstance(node, ast.Import):
                        targets.extend(alias.name for alias in node.names)
                    for target in targets:
                        parts = target.split('.')
                        for part in parts:
                            self.assertFalse(
                                part.startswith(forbidden),
                                f'{path.name} must stay chip/PDK-agnostic; forbidden import {target!r}',
                            )

    def test_chip_mode_code_contains_zero_hardcoded_pdk_names(self):
        """G-02 / H-07: PRISM core & chip-mode code must never hardcode PDK names, IDs, or prefixes."""
        import json
        pdk_tokens: set[str] = {'sky130', 'sg13g2', 'sg13cmos5l', 'gf180mcu', 'ihp-', 'ihp_'}
        pdk_recipes_dir = ENGINE / 'toolchains/recipes/pdk'
        for rec_path in sorted(pdk_recipes_dir.glob('*.json')):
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
        chip_mode_files = [
            PACKAGE / 'prism_core/toolchain.py',
            PACKAGE / 'prism_core/chip_epoch.py',
            PACKAGE / 'prism_core/pex_netlist.py',
            PACKAGE / 'prism_core/pre_hg1.py',
            PACKAGE / 'prism_core/pre_hg1_interview.py',
            PACKAGE / 'prism_core/pre_hg1_coverage.py',
            PACKAGE / 'prism_core/pre_hg1_feasibility.py',
            PACKAGE / 'prism_core/pre_hg1_ralplan.py',
            PACKAGE / 'prism_core/chip_dag.py',
            PACKAGE / 'prism_core/graph_compiler.py',
            PACKAGE / 'prism_core/work_contract.py',
            PACKAGE / 'prism_runtime/toolchain_runner.py',
            PACKAGE / 'prism_runtime/chip_eda_runner.py',
            PACKAGE / 'prism_runtime/oracle_runner.py',
            PACKAGE / 'prism_runtime/pre_hg1_runner.py',
            PACKAGE / 'prism_runtime/pre_hg1_controls.py',
            PACKAGE / 'prism_runtime/pre_hg1_bundle.py',
            PACKAGE / 'prism_runtime/epoch_transition.py',
            PACKAGE / 'prism_runtime/interview_session.py',
            ENGINE / 'packages/pi-extension/functions/prismPreHg1.ts',
            ENGINE / 'packages/pi-extension/functions/preHg1Repair.ts',
            ENGINE / 'packages/pi-extension/functions/preHg1Consensus.ts',
            ENGINE / 'packages/pi-extension/functions/prismRefineBlock.ts',
            ENGINE / 'packages/pi-extension/functions/chipRefineBlock.ts',
            ENGINE / 'packages/pi-extension/functions/mockRefineBlock.ts',
            ENGINE / 'packages/pi-extension/functions/preHg1Dashboard.ts',
            ENGINE / 'packages/pi-extension/functions/preHg1Cli.ts',
        ]
        for path in chip_mode_files:
            with self.subTest(file=path.relative_to(ENGINE)):
                text = path.read_text(encoding='utf-8').lower()
                for tok in sorted(pdk_tokens):
                    self.assertNotIn(
                        tok,
                        text,
                        f'{path.relative_to(ENGINE)} must not hardcode PDK token {tok!r}; use external recipes',
                    )
