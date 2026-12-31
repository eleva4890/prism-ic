"""Check the source guides against public interfaces without running their examples."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest

from prism_runtime.cli import main
from prism_runtime.release import render_workflow
from prism_runtime.scaffold import MODELS, WORKFLOW, WRAPPERS, initialize

CLI = Path(__file__).resolve().parents[1]
ROOT = CLI.parents[1]
PI = CLI.parent / 'pi-extension'


def guides():
    # Only first-party guides. Role Markdown is executable prompt content, not documentation.
    for pattern in ('*.md', 'docs/**/*.md', 'packages/*/README*.md',
                    'packages/prism-cli/adapters/**/*.md', 'packages/prism-cli/examples/**/*.md'):
        yield from ROOT.glob(pattern)


class DocumentationTests(unittest.TestCase):
    def test_documented_reference_commands_discover_tests(self):
        """Discover in isolated interpreters. Never execute shell text or EDA from the guides."""
        command = re.compile(
            r'\bunittest\s+discover\s+-s\s+(tests(?:_legacy)?)\s+-p\s+([\w.*-]+\.py)'
            r'(?:\s+-k\s+([\w.*-]+))?'
        )
        selections = set()
        for guide in ('docs/buffer-bank', 'packages/prism-cli/adapters/undine/README'):
            variants = []
            for suffix in ('.md', '.ja.md'):
                text = (ROOT / (guide + suffix)).read_text(encoding='utf-8')
                examples = set(command.findall(text))
                self.assertTrue(examples, guide + suffix)
                variants.append(examples)
            self.assertEqual(*variants, msg=guide)
            selections.update(variants[0])
        self.assertIn(('tests_legacy', 'test_dac.py', ''), selections)
        probe = """
import sys
import unittest

folder, pattern, keyword = sys.argv[1:]
loader = unittest.TestLoader()
if keyword:
    loader.testNamePatterns = [keyword if '*' in keyword else '*' + keyword + '*']
suite = loader.discover(folder, pattern=pattern)
if loader.errors:
    raise SystemExit('\\n'.join(loader.errors))
if not suite.countTestCases():
    raise SystemExit('No matching tests')
"""
        for selection in sorted(selections):
            with self.subTest(selection=selection):
                result = subprocess.run([sys.executable, '-B', '-c', probe, *selection], cwd=CLI,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_review_samples_follow_quick_start(self):
        for filename, lang, start, samples, docs in [
            ('README.md', 'en', 'Quick Start', 'Design review samples', 'Documentation'),
            ('README.ja.md', 'ja', '最初に試す', '審査資料の例', '目的から探す'),
        ]:
            text = (ROOT / filename).read_text(encoding='utf-8')
            titles = re.findall(r'^## (.+)$', text, re.M)
            index = titles.index(start)
            self.assertEqual(titles[index:index + 3], [start, samples, docs])
            anchors = [title.lower().replace(' ', '-') for title in titles]
            nav = re.findall(r'<a href="#([^"]+)">', text)
            self.assertEqual(nav, [anchor for anchor in anchors if anchor in nav])
            self.assertIn(samples.lower().replace(' ', '-'), nav)
            section = text.split('## ' + samples + '\n')[1].split('## ' + docs + '\n')[0]
            for name in ('hg1', 'hg2', 'plot'):
                self.assertIn(f'docs/images/{name}-{lang}.png', section)

    def test_guide_links_and_bash_syntax(self):
        pages = {p: p.read_text(encoding='utf-8') for p in guides()}
        visited = set()
        pending = [ROOT / 'README.md']
        scripts: list[tuple[Path, str]] = []
        while pending:
            page = pending.pop()
            if page in visited:
                continue
            visited.add(page)
            text = pages[page]
            with self.subTest(page=page.relative_to(ROOT)):
                self.assertEqual(text.count('```') % 2, 0, 'unclosed fence')
                for script in re.findall(r'^```bash\n(.*?)^```$', text, re.M | re.S):
                    scripts.append((page, script))
                for link in re.findall(r'\]\(([^)\s]+)\)', text):
                    if '://' in link:
                        continue
                    path, _, anchor = link.partition('#')
                    target = (page.parent / path).resolve() if path else page
                    self.assertTrue(target.is_relative_to(ROOT) and target.exists(), link)
                    if target in pages:
                        pending.append(target)
                    if anchor:
                        titles = re.findall(r'^#+ (.+)$', pages[target], re.M)
                        self.assertIn(anchor, [t.lower().replace(' ', '-') for t in titles], link)

        def check_bash(item: tuple[Path, str]) -> tuple[Path, int, str]:
            page, script = item
            proc = subprocess.run(['bash', '--noprofile', '--norc', '-n'], input=script,
                                  capture_output=True, text=True, env={'PATH': '/usr/bin:/bin'})
            return page, proc.returncode, proc.stderr

        with ThreadPoolExecutor(max_workers=8) as pool:
            for page, returncode, stderr in pool.map(check_bash, scripts):
                with self.subTest(page=page.relative_to(ROOT)):
                    self.assertEqual(returncode, 0, stderr)
        self.assertEqual(visited, set(pages), 'unreachable guide')

    def test_maintenance_map_covers_test_files(self):
        guide = (ROOT / 'CONTRIBUTING.md').read_text(encoding='utf-8')
        table = '\n'.join(line for line in guide.splitlines() if line.startswith('| '))
        listed = set(re.findall(r'`(test_\w+\.py|[\w.-]+\.mjs)`', table))
        tests = {p.name for p in (CLI / 'tests').glob('test_*.py')}
        if (CLI / 'tests_legacy').is_dir():
            tests.update(p.name for p in (CLI / 'tests_legacy').glob('test_*.py'))
        tests.update(p.name for p in (PI / 'tests').glob('*.mjs'))
        self.assertEqual(listed, tests)

    def test_cli_index_covers_actual_commands_once(self):
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as stop:
            main(['--help'])
        self.assertEqual(stop.exception.code, 0)
        choices = re.search(r'\{([a-z0-9,-]+)\}', output.getvalue())
        self.assertIsNotNone(choices, 'expected subcommand choices in prism --help')
        commands = choices[1].split(',')
        for filename, heading in (('README.md', '## Command Reference'),
                                  ('README.ja.md', '## コマンド早見表')):
            guide = (CLI / filename).read_text(encoding='utf-8')
            index = guide.split(heading, 1)[1].split('\n## ', 1)[0]
            self.assertCountEqual(re.findall(r'^\| `([a-z0-9-]+)` \|', index, re.M), commands)

    def test_pi_table_maps_generated_wrappers_to_registered_names(self):
        guide = (PI / 'README.md').read_text(encoding='utf-8')
        rows = re.findall(r'^\| `workflows/([\w-]+)\.js` \| `(\w+)` \|', guide, re.M)
        self.assertCountEqual(rows, WRAPPERS.items())

    def test_runbook_tracks_release_and_scaffold(self):
        book = (ROOT / 'BOOTSTRAP.md').read_text(encoding='utf-8')
        self.assertIn(len(book.splitlines()), range(80, 101))
        project = tomllib.loads((CLI / 'pyproject.toml').read_text())['project']
        self.assertIn(project['version'], book.splitlines()[0])
        pins = re.findall(r'^export PRISM_(ENGINE|CI)_SHA=([a-f0-9]{40})$', book, re.M)
        self.assertCountEqual([key for key, _ in pins], ['ENGINE', 'CI'])
        engine, ci = dict(pins)['ENGINE'], dict(pins)['CI']
        self.assertNotEqual(engine, ci)
        self.assertEqual((ROOT / WORKFLOW).read_bytes(), render_workflow(engine))
        from prism_core.hg2_ci import CALLER
        from prism_runtime.hg2_rehearsal import workflow
        self.assertEqual((ROOT / CALLER).read_bytes(), workflow(engine))
        package = json.loads((PI / 'package.json').read_bytes())
        self.assertIn('Python ' + project['requires-python'].removeprefix('>=') + '+', book)
        self.assertIn('Node ' + package['engines']['node'].removeprefix('>=') + '+', book)
        self.assertIn('Pi ' + package['peerDependencies']['@earendil-works/pi-coding-agent'], book)
        for model in set(MODELS.values()):
            self.assertIn(f'`{model}`', book)
        with TemporaryDirectory() as folder:
            initial = initialize(Path(folder) / 'chip', 'mock', ci, MODELS)
        self.assertRegex(book, rf'ls-files .* -eq {initial["files"]}\b')
        from prism_runtime.undine_phase0 import inputs, PROFILES, MODELS as native_models
        from prism_runtime.scaffold import generated
        for bench in PROFILES:
            count = len(inputs(bench)) + 2 + len(generated({'schema': 'prism.project/v1', 'mode': 'undine',
                                                           'ci_sha': ci, 'models': native_models}))
            self.assertRegex(book, rf'ls-files .* -eq {count}\b')
        self.assertIn('--spec', book)
        for model in native_models.values():
            self.assertIn(f'`{model}`', book)

    def test_onboarding_and_dashboard_cli_commands_parse_and_provision_script_valid(self):
        import shlex
        # Verify admin provisioning script passes bash syntax check.
        prov = ROOT / 'tools/worker/provision-release.sh'
        self.assertTrue(prov.is_file())
        proc = subprocess.run(['bash', '--noprofile', '--norc', '-n', str(prov)],
                              capture_output=True, text=True, env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(proc.returncode, 0, proc.stderr)

        # D-10: Extract documented `prism <subcommand> ...` examples from onboarding & dashboard docs
        # and verify `prism` CLI argument parsing accepts their flags (without executing side effects).
        doc_paths = [
            ROOT / 'docs/dashboard.md',
            ROOT / 'docs/dashboard.ja.md',
            ROOT / 'docs/agent-onboarding.md',
            ROOT / 'docs/agent-onboarding.ja.md',
        ]
        substitutions = {
            '$CHIP': '/tmp/doc-chip',
            '$PRISM_MODE': 'chip',
            '$ENGINE': '/tmp/doc-engine',
            '$PRISM_ENGINE_SHA': 'a' * 40,
            '$PRISM_CI_SHA': 'b' * 40,
            '$demo_dir/demo/over/GateResult.json': '/tmp/doc-demo/GateResult.json',
        }
        checked_cmds = 0
        for doc_path in doc_paths:
            text = doc_path.read_text(encoding='utf-8')
            for script in re.findall(r'^```bash\n(.*?)^```$', text, re.M | re.S):
                for line in script.splitlines():
                    line = line.strip()
                    m = re.search(r'(?:"\$PRISM_CLI"|\bprism)\s+([a-z0-9-]+(?:\s+[^|&;)]+)?)', line)
                    if not m:
                        continue
                    raw_args = m.group(1).strip()
                    for k, v in substitutions.items():
                        raw_args = raw_args.replace(k, v)
                    tokens = shlex.split(raw_args)
                    # Pass --help after subcommand, and verify every flag token is accepted by parser.
                    sub = tokens[0]
                    help_out = StringIO()
                    with redirect_stdout(help_out), self.assertRaises(SystemExit) as stop:
                        main([sub, '--help'])
                    self.assertEqual(stop.exception.code, 0, f'{doc_path.name}: {line}')
                    help_txt = help_out.getvalue()
                    for tok in tokens[1:]:
                        if tok.startswith('--'):
                            self.assertIn(tok, help_txt, f'{doc_path.name}: undocumented/invalid flag {tok} in `{line}`')
                    # For dashboard specifically, validate `--mode` choice values as well.
                    if sub == 'dashboard' and '--mode' in tokens:
                        idx = tokens.index('--mode')
                        self.assertIn(tokens[idx + 1], ('mock', 'undine', 'chip'), line)
                    checked_cmds += 1
        self.assertGreaterEqual(checked_cmds, 4)

    def test_p3_01_prism_frozen_lifecycle_consistent_across_en_and_ja_docs(self):
        tc_en = (ROOT / 'docs/toolchain.md').read_text(encoding='utf-8')
        tc_ja = (ROOT / 'docs/toolchain.ja.md').read_text(encoding='utf-8')
        ep_en = (ROOT / 'docs/epoch.md').read_text(encoding='utf-8')
        ep_ja = (ROOT / 'docs/epoch.ja.md').read_text(encoding='utf-8')
        for label, txt in (('toolchain.md', tc_en), ('toolchain.ja.md', tc_ja),
                           ('epoch.md', ep_en), ('epoch.ja.md', ep_ja)):
            with self.subTest(doc=label):
                self.assertIn('PRISM_FROZEN=false', txt)
                self.assertIn('PRISM_FROZEN=true', txt)
                self.assertIn('prism epoch-transition', txt)
                self.assertIn('epoch-2', txt)
        self.assertIn('prism/verification/epoch-1', tc_en)
        self.assertIn('prism/verification/epoch-1', tc_ja)
        self.assertIn('prism/verification/epoch-2', tc_en)
        self.assertIn('prism/verification/epoch-2', tc_ja)
        self.assertIn('only in two states', tc_en)
        self.assertIn('2 期間に限られる', tc_ja)
        self.assertIn('never revokes or grants authority', tc_en)
        self.assertIn('権限解除・付与の効果はない', tc_ja)
