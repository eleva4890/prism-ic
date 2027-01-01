from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from adapters.mock import design
from prism_fixtures import FRONT, commit, create_chip, git
from prism_core.canonical import canonical
from prism_runtime.cli import main
from prism_core.analysis import vendor
from prism_runtime.doctor import _mock, _pi_rpc, _toolchain, doctor, launch
from prism_runtime.release import EXT, _verify_files, identity, render_workflow, workflow as verify_workflow
from prism_runtime.documents import load_json
from prism_runtime.gate import HISTORY, gate_check
from prism_runtime.scaffold import (CALLER, MODELS, PROJECT, SETTINGS, WORKFLOW, WRAPPERS,
                                    initialize, project_config, sync)

PIN = 'a3' * 20
AVAILABLE = ({v.rsplit(':', 1)[0] for v in MODELS.values()}, {'prismRefineBlock'})


class ScaffoldTests(unittest.TestCase):
    def test_execution_mode_must_be_explicit(self):
        for args in (['launch', '--engine-root', '/tmp/engine', '--engine-sha', 'b'*40, '--ci-sha', PIN],
                     ['review', '--gate', 'hg1_skeleton', '--epoch', '1'],
                     ['gate-ci', '--root', str(self.root), '--base', 'a'*40, '--head', 'b'*40, '--merge', 'c'*40],
                     ['hg1-decision', '--root', str(self.root), '--repo-id', '123', '--json',
                      '--engine-root', str(self.folder), '--engine-sha', 'b'*40, '--ci-sha', PIN],
                     ['distill', '--extract', '--epoch', '1'],
                     ['epoch-init', '--from', 'packet.json', '--epoch', '2']):
            with self.subTest(command=args[0]), redirect_stderr(StringIO()) as err:
                with self.assertRaises(SystemExit) as stop:
                    main(args)
                self.assertEqual(stop.exception.code, 2)
                self.assertIn('--mode', err.getvalue())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='prism-setup-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'

    def init(self):
        return initialize(self.root, 'mock', PIN, MODELS)

    def cli(self, command, *args):
        output = StringIO()
        with redirect_stdout(output):
            code = main([command, '--root', str(self.root), '--json', *args])
        return code, json.loads(output.getvalue())

    def test_init_creates_no_commits_or_approvals_and_sync_is_idempotent(self):
        self.root.mkdir()
        code, result = self.cli('init', '--mode', 'mock', '--ci-sha', PIN)
        self.assertEqual(code, 0)
        self.assertFalse(result['committed'] or result['can_promote'])
        self.assertEqual(result['hg1'], 'pending')
        self.assertEqual(git(self.root, 'rev-list', '--all'), '')
        self.assertEqual(git(self.root, 'branch', '--show-current'), 'bootstrap/prism-v031')
        self.assertEqual(git(self.root, 'remote'), '')
        self.assertEqual(load_json(self.root / HISTORY)['records'], {})
        self.assertIn(f'eleva4890/prism-ic/{WORKFLOW}@{PIN}', (self.root / CALLER).read_text())
        self.assertEqual(load_json(self.root / SETTINGS), {'modelAliases': MODELS, 'concurrency': 2, 'worktreeSetup': []})
        for key, fn in WRAPPERS.items():
            self.assertEqual((self.root / f'workflows/{key}.js').read_text(), f'return await {fn}(args);\n')
        self.assertEqual(self.cli('sync', '--check', '--ci-sha', PIN)[0], 0)
        self.assertEqual(self.cli('sync')[1]['changed'], [])
        base = commit(self.root, 'test-only initial commit')
        with self.assertRaisesRegex(ValueError, 'blocked'):
            gate_check(self.root, base, 'W_frontend')
        with patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            checks = doctor(self.root, expected_ci=PIN)['checks']
            self.assertEqual(next(c['status'] for c in checks if c['name'] == 'mock'), 'PASS')

    def test_reject_bad_pins_aliases_and_undine_without_writing(self):
        for value in ('main', 'v0.3.1', 'a' * 39, 'a' * 41, 'F' * 40, '0' * 40, PIN + '\n'):
            with self.subTest(pin=value):
                self.assertEqual(self.cli('init', '--mode', 'mock', '--ci-sha', value)[0], 2)
        self.assertEqual(self.cli('init', '--mode', 'undine', '--ci-sha', PIN)[0], 2)
        self.assertEqual(self.cli('init', '--mode', 'mock', '--ci-sha', PIN, '--reviewer', 'alias')[0], 2)
        self.assertFalse(self.root.exists())

    def test_refuse_nonempty_nested_and_linked_project_roots(self):
        self.init()
        (self.root / 'AGENTS.local.md').write_text('preserve me')
        for target in (self.root, self.root / 'other'):
            with self.assertRaises(ValueError):
                initialize(target, 'mock', PIN, MODELS)
        self.assertEqual((self.root / 'AGENTS.local.md').read_text(), 'preserve me')
        alias = self.folder / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            sync(alias, check=False)

    def test_sync_detects_exact_bytes_and_repairs_only_managed_files(self):
        self.init()
        note = self.root / 'AGENTS.local.md'
        note.write_text('local notes')
        modified = ['AGENTS.md', 'SKILL.md', 'workflows/distill-epoch.js', SETTINGS, CALLER, '.worktreeinclude']
        expected = {key: (self.root / key).read_bytes() for key in modified}
        for key in modified:
            (self.root / key).write_bytes(expected[key] + b' ')
        code, check = self.cli('sync', '--check')
        self.assertEqual((code, check['changed']), (1, sorted(modified)))
        for key in modified:
            self.assertEqual((self.root / key).read_bytes(), expected[key] + b' ')
        (self.root / 'AGENTS.md').unlink()
        self.assertEqual(self.cli('sync')[0], 0)
        for key in modified:
            self.assertEqual((self.root / key).read_bytes(), expected[key])
        self.assertEqual(note.read_text(), 'local notes')
        self.assertTrue(sync(self.root, check=True)['ok'])

    def test_unexpected_files_and_hard_or_symbolic_links_are_not_overwritten(self):
        self.init()
        wrapper = self.root / 'workflows/refine-block.js'
        wrapper.write_text('tampered')
        for path in ('.pi/rogue.js', '.github/workflows/rogue.yml', 'workflows/another.js'):
            extra = self.root / path
            extra.write_text('unexpected')
            self.assertEqual(sync(self.root, check=True)['unexpected'], [path])
            self.assertFalse(sync(self.root, check=False)['ok'])
            self.assertEqual(wrapper.read_text(), 'tampered')
            extra.unlink()
        outside = self.folder / 'outside'
        outside.write_text('unrelated')
        wrapper.unlink()
        os.link(outside, wrapper)
        with self.assertRaisesRegex(ValueError, 'regular'):
            sync(self.root, check=False)
        wrapper.unlink()
        wrapper.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'link'):
            sync(self.root, check=False)
        wrapper.unlink()
        (self.root / '.pi').rename(self.folder / 'saved-pi')
        (self.root / '.pi').symlink_to(self.folder / 'saved-pi', target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'link'):
            sync(self.root, check=True)
        self.assertEqual(outside.read_text(), 'unrelated')

    def test_independent_pin_rejects_coordinated_change_and_unknown_project_keys(self):
        self.init()
        path = self.root / PROJECT
        config = load_json(path)
        config['ci_sha'] = 'b' * 40
        path.write_bytes(canonical(config))
        self.assertTrue(sync(self.root, check=False)['ok'])
        with self.assertRaisesRegex(ValueError, 'external expectation'):
            sync(self.root, check=True, expected_ci=PIN)
        config['worktreeSetup'] = ['unsafe']
        path.write_bytes(canonical(config))
        with self.assertRaises(ValueError):
            project_config(self.root)

    def test_gate_does_not_trust_modified_wrappers_even_in_a_new_base(self):
        create_chip(self.root)
        (self.root / 'workflows/refine-block.js').write_text('throw new Error()')
        bad_base = commit(self.root, 'bad wrapper')
        with patch('adapters.mock.run') as run, self.assertRaisesRegex(ValueError, 'sync --check'):
            gate_check(self.root, bad_base, 'W_frontend')
        run.assert_not_called()

    def test_mode_is_required_at_execution_boundaries(self):
        from inspect import Parameter, signature

        from prism_runtime.ci import gate_ci
        from prism_runtime.github import require_origin
        from prism_runtime.observe import verify_external
        from prism_runtime.scaffold import check_snapshot, validate_project
        for operation in (gate_ci, require_origin, verify_external, check_snapshot, validate_project, launch):
            with self.subTest(operation=operation.__name__):
                param = signature(operation).parameters['mode']
                self.assertEqual(param.kind, Parameter.KEYWORD_ONLY)
                self.assertIs(param.default, Parameter.empty)
        with self.assertRaisesRegex(ValueError, 'mode'):
            launch(self.root, self.folder, 'a'*40, PIN, [], mode=None)
        with self.assertRaisesRegex(ValueError, 'mode'):
            validate_project({'schema': 'prism.project/v1', 'mode': 'mock', 'ci_sha': PIN, 'models': MODELS},
                             mode=None)

    def test_doctor_precommit_probes_are_non_mutating_and_strict_is_fail_closed(self):
        self.init()
        before = git(self.root, 'status', '--porcelain', '-uall')
        with patch.dict(os.environ, {}, clear=False), patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            os.environ.pop('PRISM_ENGINE_SHA', None)
            os.environ.pop('PRISM_CI_SHA', None)
            normal, preview = self.cli('doctor', '--mode', 'mock', '--ci-sha', PIN)
            strict, blocked = self.cli('doctor', '--mode', 'mock', '--ci-sha', PIN, '--strict')
            _, inferred = self.cli('doctor', '--ci-sha', PIN, '--strict')
        self.assertEqual((preview['mode'], preview['mode_source']), ('mock', 'explicit'))
        self.assertEqual((inferred['mode'], inferred['mode_source']), ('mock', 'project'))
        self.assertEqual((normal, strict), (0, 1))
        self.assertFalse(blocked['can_promote'])
        checks = {c['name']: c['status'] for c in blocked['checks']}
        self.assertEqual(checks['pi'], 'PASS')
        self.assertEqual(checks['models'], 'PASS')
        self.assertEqual(checks['vendors'], 'WARN')
        self.assertEqual(checks['worktree'], 'PASS')
        self.assertEqual(checks['mock'], 'PASS')
        for key in ('workflow', 'engine', 'prism_extension'):
            self.assertEqual(checks[key], 'FAIL')
        self.assertEqual(git(self.root, 'status', '--porcelain', '-uall'), before)
        self.assertTrue(preview['ok'])

    def test_doctor_blocks_missing_models_wrong_pair_unsealed_settings_and_mock_fallback(self):
        self.init()
        with patch('prism_runtime.doctor._pi_rpc', return_value=(set(), set())):
            self.assertFalse(doctor(self.root, strict=True)['ok'])
            self.assertFalse(doctor(self.root, mode='undine')['ok'])
            path = self.root / PROJECT
            config = load_json(path)
            models = config['models']
            models['prism-builder'], models['prism-reviewer'] = models['prism-reviewer'], models['prism-builder']
            path.write_bytes(canonical(config))
            with self.assertRaisesRegex(ValueError, 'independent reviewer vendor'):
                sync(self.root, check=False)
            (self.root / SETTINGS).write_text('{"backgroundWidget":true}')
            (self.root / 'workspace/undine.lock').write_text('{"mode":"undine"}')
            report = doctor(self.root, strict=True, expected_ci='f' * 40)
            failed = {c['name'] for c in report['checks'] if c['status'] == 'FAIL'}
            self.assertTrue({'ci_pin', 'sync', 'mock', 'models', 'vendors'} <= failed)

    def test_engine_identity_checks_real_pinned_bytes_and_workflow_link(self):
        engine = self.folder / 'trusted'
        engine.mkdir()
        git(engine, 'init', '-q')
        git(engine, 'remote', 'add', 'origin', 'https://github.com/eleva4890/prism-ic.git')
        for package in ('prism_core', 'prism_runtime', 'adapters'):
            shutil.copytree(Path(__file__).parents[1] / package, engine / 'packages/prism-cli' / package,
                            ignore=shutil.ignore_patterns('__pycache__'))
        for key in ('pyproject.toml', 'uv.lock'):
            shutil.copy(Path(__file__).parents[1] / key, engine / 'packages/prism-cli' / key)
        # DrvFS exposes source files with +x even for plain Git blobs.
        for file in engine.joinpath('packages').rglob('*'):
            if file.is_file():
                file.chmod(0o644)
        gate = engine / '.github/workflows/prism-chip-gate.yml'
        gate.parent.mkdir(parents=True, exist_ok=True)
        gate.write_text('name: fixture\n')
        revision = commit(engine, 'trusted CLI')
        identity(self.root, engine, revision)
        lock = engine / 'packages/prism-cli/uv.lock'
        original = lock.read_bytes()
        lock.write_bytes(original + b'\n')
        with self.assertRaisesRegex(ValueError, 'dependency declaration'):
            identity(self.root, engine, revision)
        lock.write_bytes(original)
        workflow = engine / WORKFLOW
        workflow.parent.mkdir(parents=True, exist_ok=True)
        workflow.write_text('on: {workflow_call: {}}\njobs:\n  prism-gate:\n    steps:\n'
                            f'      - with: {{repository: eleva4890/prism-ic, ref: {revision}}}\n'
                            '      - run: node engine/prism_core/cli.js gate-ci\n')
        old = commit(engine, 'legacy CI')
        with self.assertRaises(ValueError):
            verify_workflow(engine, revision, old)
        workflow.write_bytes(render_workflow(revision))
        pinned = commit(engine, 'mock CI')
        verify_workflow(engine, revision, pinned)
        workflow.write_bytes(render_workflow(revision) + b'\n# modified\n')
        modified = commit(engine, 'drift')
        with self.assertRaisesRegex(ValueError, 'mismatched'):
            verify_workflow(engine, revision, modified)
        (engine / 'packages/prism-cli/prism_runtime/cli.py').write_text('unrelated CLI')
        other = commit(engine, 'different engine')
        with self.assertRaisesRegex(ValueError, 'differs'):
            identity(self.root, engine, other)
        git(engine, 'remote', 'set-url', 'origin', 'https://example.invalid/prism.git')
        with self.assertRaisesRegex(ValueError, 'origin'):
            identity(self.root, engine, revision)

    def test_extension_pin_includes_roles_and_launcher_but_ignores_installed_modules(self):
        engine = self.folder / 'trusted'
        package = engine / EXT
        shutil.copytree(Path(__file__).parents[2] / 'pi-extension', package, ignore=shutil.ignore_patterns('node_modules'))
        git(engine, 'init', '-q')
        for path in package.rglob('*'):
            if path.is_file():
                path.chmod(0o755 if path.name == 'start.sh' else 0o644)
        revision = commit(engine, 'trusted extension')
        (package / 'node_modules').mkdir()
        (package / 'node_modules/ignored').symlink_to('/not-loaded')
        files = _verify_files(engine, revision, EXT, package)
        self.assertTrue({'start.sh', 'index.ts', 'roles/prism-reviewer.md'} <= files.keys())
        for guide in ['README.md', 'tests/host.mjs']:
            (package / guide).write_text('non-runtime edit')
            self.assertNotIn(guide, _verify_files(engine, revision, EXT, package))
        unexpected = package / 'functions/unlisted.ts'
        unexpected.write_text('export {}')
        with self.assertRaisesRegex(ValueError, 'file set'):
            _verify_files(engine, revision, EXT, package)
        unexpected.unlink()
        path = package / 'roles/prism-reviewer.md'
        path.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'differs from pin'):
            _verify_files(engine, revision, EXT, package)
        path.unlink()
        with self.assertRaisesRegex(ValueError, 'file set'):
            _verify_files(engine, revision, EXT, package)

    def test_precommit_history_and_design_edits_are_not_bootstrap_inputs(self):
        self.init()
        history = self.root / HISTORY
        original = history.read_bytes()
        with patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            history.write_bytes(b'{"schema":"prism.passes/v1","records":{"G1_walking_skeleton":{}}}')
            self.assertFalse(doctor(self.root)['ok'])
            history.write_bytes(original)
            extra = self.root / 'hidden.scratch'
            extra.write_text('ignored but present')
            self.assertFalse(doctor(self.root)['ok'])
            extra.unlink()
            (self.root / 'workspace/cells/W_frontend/design.json').write_text('{}')
            self.assertFalse(doctor(self.root)['ok'])

    def test_diagnosis_allows_design_blockers_without_granting_passes(self):
        from prism_runtime.reviews import review_project
        from prism_core.review import DISTILL, HG1
        initialize(self.root, 'mock', PIN, MODELS)
        self.assertNotIn('*.scratch', (self.root / '.gitignore').read_text())
        (self.root / FRONT).write_bytes(canonical(design(1)))
        commit(self.root, 'broken signal')
        _mock(self.root, project_config(self.root))
        self.assertIn('l1_signal_path', review_project(self.root, HG1, 1)['facts']['blockers'])
        measured = self.folder / 'measured'
        base = create_chip(measured)
        gate_check(measured, base, 'W_frontend', output=self.folder / 'pass')
        (measured / HISTORY).write_bytes((self.folder / 'pass/passes.json').read_bytes())
        commit(measured, 'pass')
        (measured / FRONT).write_bytes(canonical(design(26)))
        commit(measured, 'stale')
        _mock(measured, project_config(measured))
        facts = review_project(measured, DISTILL, 1)['facts']
        self.assertIn('stale:W_frontend', facts['budget']['flags'])
        self.assertFalse(facts['evidence'])

    def test_uv_patch_range_does_not_accept_other_lines_or_prereleases(self):
        with (patch('prism_runtime.doctor.metadata.version', return_value='installed'),
              patch('prism_runtime.doctor.subprocess.run') as call):
            call.return_value.returncode = 0
            for version in ['0.10.12', '0.10.13']:
                call.return_value.stdout = f'uv {version} (fixture)'.encode()
                _toolchain()
            for version in ['0.10.11', '0.11.0', '0.10.13rc1', '0x10x12']:
                call.return_value.stdout = f'uv {version}'.encode()
                with self.assertRaisesRegex(ValueError, 'uv'):
                    _toolchain()

    def test_vendor_classification_does_not_credit_brokers_or_aliases(self):
        for provider in ('openai', 'openai-codex', 'azure-openai-responses'):
            self.assertEqual(vendor(f'{provider}/gpt-test:high'), 'openai')
        self.assertEqual(vendor('anthropic/claude-test:high'), 'anthropic')
        for provider in ('google', 'google-vertex', 'google-ai-ultra', 'google-gemini-cli'):
            self.assertEqual(vendor(f'{provider}/gemini-4-carbon:high'), 'google')
            self.assertIsNone(vendor(f'{provider}/gpt-test:high'))
            self.assertIsNone(vendor(f'{provider}/claude-test:high'))
        self.assertIsNone(vendor('amazon-bedrock/anthropic.claude-test:high'))
        self.assertEqual(vendor('openrouter/openai/gpt-test:high'), 'openai')
        self.assertEqual(vendor('openrouter/deepseek/deepseek-v4.1-flash:high'), 'deepseek')
        self.assertEqual(vendor('openrouter/minimax/minimax-m4:high'), 'minimax')
        for name in ('auto', 'google/gemini-4-carbon-latest', 'google/gemini-4-neon/other',
                     'google/gemini-4-neon:batch', 'other/gemini-4-neon',
                     'deepseek/~deepseek-latest', 'minimax/minimax-m4-latest'):
            self.assertIsNone(vendor(f'openrouter/{name}:high'))
        self.assertIsNone(vendor('broker/google/gemini-4-carbon:high'))

    def test_model_policy_is_enforced_without_doctor(self):
        from prism_runtime.scaffold import validate_project
        for model in ('openrouter/auto:high', 'openai/gpt-test:high'):
            config = {'schema': 'prism.project/v1', 'mode': 'mock', 'ci_sha': PIN,
                      'models': {**MODELS, 'prism-reviewer': model}}
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, 'independent reviewer vendor'):
                validate_project(config, mode='mock')
            with self.assertRaises(ValueError):
                initialize(self.root, 'mock', PIN, config['models'])
            self.assertFalse(self.root.exists())
        self.init()
        config = load_json(self.root/PROJECT)
        config['models']['prism-reviewer'] = 'openrouter/auto:high'
        (self.root/PROJECT).write_bytes(canonical(config))
        for call in (lambda: project_config(self.root), lambda: sync(self.root, check=True),
                     lambda: sync(self.root, check=False)):
            with self.assertRaisesRegex(ValueError, 'independent reviewer vendor'):
                call()

    def test_openrouter_gemini_project_preserves_ids_and_requires_both_models(self):
        architect = 'openrouter/google/gemini-4-carbon:high'
        builder = 'openrouter/google/gemini-4-neon:medium'
        reviewer = 'openai-codex/gpt-6.3-astra:high'
        models = {'prism-architect': architect, 'prism-builder': builder, 'prism-reviewer': reviewer}
        self.assertEqual(self.cli('init', '--mode', 'mock', '--ci-sha', PIN, '--architect', architect,
                                  '--builder', builder, '--reviewer', reviewer)[0], 0)
        self.assertEqual(load_json(self.root / PROJECT)['models'], models)
        self.assertEqual(load_json(self.root / SETTINGS)['modelAliases'], models)
        self.assertTrue(sync(self.root, check=True, expected_ci=PIN)['ok'])
        self.assertEqual([vendor(m) for m in models.values()], ['google', 'google', 'openai'])
        available = {m.rsplit(':', 1)[0] for m in models.values()}
        with (patch('prism_runtime.doctor._pi_rpc', return_value=(available, set(WRAPPERS.values()))),
              patch('prism_runtime.doctor.release.identity'), patch('prism_runtime.doctor.release.locked'),
              patch('prism_runtime.doctor.release.workflow'), patch('prism_runtime.doctor._toolchain'),
              patch('prism_runtime.doctor.release.extensions', return_value=[Path('/trusted')])):
            def diagnose():
                return doctor(self.root, strict=True, engine_sha='b' * 40, expected_ci=PIN)
            result = diagnose()
            self.assertTrue(result['ok'] and all(c['status'] == 'PASS' for c in result['checks']))
            available.remove(builder.rsplit(':', 1)[0])
            available.add('google/gemini-4-neon')
            missing = diagnose()
            self.assertFalse(missing['ok'])
            self.assertEqual([c['name'] for c in missing['checks'] if c['status'] == 'FAIL'], ['models'])
            config = load_json(self.root / PROJECT)
            config['models']['prism-reviewer'] = 'google/gemini-4-neon:high'
            (self.root / PROJECT).write_bytes(canonical(config))
            with self.assertRaisesRegex(ValueError, 'independent reviewer vendor'):
                sync(self.root, check=False)
            available.add(builder.rsplit(':', 1)[0])
            conflict = diagnose()
            self.assertFalse(conflict['ok'])
            self.assertTrue({'sync', 'vendors'} <= {c['name'] for c in conflict['checks'] if c['status'] == 'FAIL'})

    def test_diagnostics_separate_cascades_and_hide_untrusted_messages(self):
        self.init()
        secret = 'https://user:SECRET@example.invalid/ TOKEN=SECRET subprocess stderr'
        for reason in ('unexpected engine origin', 'installed file differs from pin',
                       'Git snapshot check failed: cat-file (exit 128)', secret):
            with (patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE),
                  patch('prism_runtime.doctor._toolchain', side_effect=ValueError(secret)),
                  patch('prism_runtime.doctor.release.identity', side_effect=ValueError(reason))):
                code, report = self.cli('doctor', '--strict', '--ci-sha', PIN, '--engine-sha', 'a' * 40)
                self.assertEqual(code, 1)
                detail = next(r['detail'] for r in report['checks'] if r['name'] == 'engine')
                with self.assertRaises(ValueError) as exc:
                    launch(self.root, self.folder, 'a' * 40, PIN, [], mode='mock')
                message = str(exc.exception)
                self.assertNotIn('SECRET', str(report) + message)
                if reason != secret:
                    self.assertIn(reason, detail)
                    self.assertIn(reason, message)
                causes, effects = message.split('確認できなかった項目')
                self.assertIn('toolchain', causes)
                self.assertNotIn('workflow_host', causes)
                self.assertIn('workflow_host', effects)
                self.assertIn('entrypoints', effects)

        with (patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE),
              patch('prism_runtime.doctor.release.identity'),
              patch('prism_runtime.doctor.release.locked', side_effect=ValueError('installed versions differ from pin')),
              patch('prism_runtime.doctor.release.workflow', side_effect=ValueError(secret)),
              patch('prism_runtime.doctor.release.extensions', side_effect=ValueError(secret))):
            with self.assertRaises(ValueError) as exc:
                launch(self.root, self.folder, 'a' * 40, PIN, [], mode='mock')
            self.assertIn('installed versions differ from pin', str(exc.exception))
            self.assertIn('workflow', str(exc.exception))
            self.assertNotIn('SECRET', str(exc.exception))

        with (patch('prism_runtime.doctor._pi_rpc', side_effect=ValueError(secret)),
              patch('prism_runtime.doctor.release.identity'), patch('prism_runtime.doctor.release.locked'),
              patch('prism_runtime.doctor.release.workflow'),
              patch('prism_runtime.doctor.release.extensions', side_effect=ValueError(secret))):
            with self.assertRaises(ValueError) as exc:
                launch(self.root, self.folder, 'a' * 40, PIN, [], mode='mock')
            causes, effects = str(exc.exception).split('確認できなかった項目')
            self.assertIn('workflow_host', causes)
            self.assertIn('  pi', causes)
            self.assertIn('prism_extension', effects)
            self.assertNotIn('SECRET', str(exc.exception))

    def test_no_interactive_launch_without_worker_preflight(self):
        with (patch('prism_runtime.doctor.sys.argv', ['/bin/true']),
              patch('prism_runtime.doctor._diagnose', return_value=({'ok': True}, [self.folder])),
              patch('prism_runtime.doctor.subprocess.run') as child):
            child.return_value.returncode = 2
            with self.assertRaisesRegex(ValueError, 'Worker isolation'):
                launch(self.root, self.folder, 'a'*40, PIN, [], mode='mock')
            child.assert_called_once()
            self.assertEqual(child.call_args.args[0][0], '/usr/bin/node')

    def test_launch_keeps_the_exact_probe_tree_until_pi_exits(self):
        paths = []

        def probe(root, scratch, **options):
            self.assertTrue(options['strict'])
            paths.extend([scratch / 'tested.js', scratch])
            paths[0].touch()
            return {'ok': True}, paths

        def execute(args, cwd, env, **kwargs):
            if args[0] == '/usr/bin/node':
                self.assertEqual(args[1], str(paths[1]/'worker-check.mjs'))
                self.assertEqual(set(env), {'PRISM_WORKER_IMAGE', 'PATH'})
                return type('Process', (), {'returncode': 0})
            self.assertEqual(env['PRISM_CLI'], str(Path('/bin/true').resolve()))
            self.assertEqual(env['PRISM_CI_SHA'], PIN)
            self.assertTrue(paths[0].is_file())
            self.assertEqual(args, ['pi', '--no-extensions', '-e', str(paths[0]), '-e', str(paths[1]), '--offline'])
            return type('Process', (), {'returncode': 7})

        with (patch('prism_runtime.doctor.sys.argv', ['/bin/true']),
              patch('prism_runtime.doctor._diagnose', side_effect=probe),
              patch('prism_runtime.doctor.subprocess.run', side_effect=execute)):
            self.assertEqual(launch(self.root, self.folder, 'a'*40, PIN, ['--offline'], mode='mock'), 7)
            self.assertFalse(paths[1].exists())
            with self.assertRaisesRegex(ValueError, 'additional Pi extensions'):
                launch(self.root, self.folder, 'a'*40, PIN, ['--extension=unverified'], mode='mock')

    def test_doctor_after_commit_replays_valid_mock_history_only(self):
        create_chip(self.root)
        with patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE):
            def statuses():
                return {x['name']: x['status'] for x in doctor(self.root)['checks']}
            self.assertEqual(statuses()['mock'], 'PASS')
            path = self.root / HISTORY
            modified = load_json(path)
            modified['records']['G1_walking_skeleton']['evidence']['frozen'] = False
            path.write_bytes(canonical(modified))
            self.assertEqual(statuses()['mock'], 'FAIL')

    def test_partial_workflow_registration_blocks_strict_even_when_package_loads(self):
        self.init()
        with (patch('prism_runtime.doctor._pi_rpc', return_value=AVAILABLE),
              patch('prism_runtime.doctor.release.identity'), patch('prism_runtime.doctor.release.locked'),
              patch('prism_runtime.doctor.release.workflow'), patch('prism_runtime.doctor._toolchain'),
              patch('prism_runtime.doctor.release.extensions', return_value=[Path('/trusted')])):
            report = doctor(self.root, strict=True, engine_sha='b' * 40, expected_ci=PIN)
        failures = [c for c in report['checks'] if c['status'] == 'FAIL']
        self.assertEqual([c['name'] for c in failures], ['entrypoints'])
        self.assertIn('prismTapeoutGate', failures[0]['detail'])
        self.assertNotIn('prismRefineBlock', failures[0]['detail'])

    def test_pi_rpc_is_offline_with_no_chip_path_or_prompt(self):
        with patch('prism_runtime.doctor.subprocess.run') as call:
            call.return_value.returncode = 0
            call.return_value.stderr = ''
            call.return_value.stdout = '\n'.join(json.dumps({'type': 'response', 'id': key, 'success': True, 'data': data})
                for key, data in [('get_commands', {'commands': [{'name': 'workflow'}, {'name': 'agents'}]}),
                                  ('get_available_models', {'models': [{'provider': 'p', 'id': 'm'}]})])
            self.assertEqual(_pi_rpc([]), ({'p/m'}, set()))
            args, kwargs = call.call_args
            self.assertIn('--offline', args[0])
            self.assertIn('--no-extensions', args[0])
            self.assertNotEqual(kwargs['cwd'], str(self.root))
            self.assertEqual([json.loads(line)['type'] for line in kwargs['input'].splitlines()],
                             ['get_commands', 'get_available_models'])
            call.return_value.stderr = 'sensitive details'
            with self.assertRaisesRegex(ValueError, '^Pi startup reported errors$'):
                _pi_rpc([])

    def test_read_blobs_handles_empty_duplicates_binary_and_rejects_malformed_framing(self):
        from prism_runtime.git_snapshot import Source, read_blobs, read_tree
        repo = self.folder / 'blobs'
        repo.mkdir()
        git(repo, 'init', '-q')
        (repo / 'empty.bin').write_bytes(b'')
        (repo / 'dup1.bin').write_bytes(b'line1\n\x00line2\n')
        (repo / 'dup2.bin').write_bytes(b'line1\n\x00line2\n')
        head = commit(repo, 'blob fixtures')
        tree = read_tree(repo, head)
        self.assertEqual(read_blobs(repo, []), {})
        fetched = read_blobs(repo, [tree['empty.bin'], tree['dup1.bin'], tree['dup2.bin'], tree['empty.bin']])
        self.assertEqual(fetched[tree['empty.bin']], b'')
        self.assertEqual(fetched[tree['dup1.bin']], b'line1\n\x00line2\n')
        self.assertEqual(Source.open(repo, head).read_head(), {
            'empty.bin': b'',
            'dup1.bin': b'line1\n\x00line2\n',
            'dup2.bin': b'line1\n\x00line2\n',
        })
        (repo / 'dup1.bin').write_bytes(b'line1\n\x00line3\n')
        with self.assertRaisesRegex(ValueError, 'uncommitted change'):
            Source.open(repo, head).read_head()
        for bad_oid in (b'not-a-sha', b'a' * 39, b'A' * 40, tree['empty.bin'] + b'\nextra'):
            with self.assertRaisesRegex(ValueError, 'invalid git blob object id'):
                read_blobs(repo, [bad_oid])
        with self.assertRaisesRegex(ValueError, 'blob header'):
            read_blobs(repo, [b'0' * 40])
        with self.assertRaisesRegex(ValueError, 'blob header'):
            read_blobs(repo, [head.encode()])
        oid = tree['empty.bin']
        with patch('prism_runtime.git_snapshot.git', return_value=oid + b' blob 67108865\n\n'):
            with self.assertRaisesRegex(ValueError, 'oversized'):
                read_blobs(repo, [oid])
        with patch('prism_runtime.git_snapshot.git', return_value=oid + b' blob 5\nabc\n'):
            with self.assertRaisesRegex(ValueError, 'truncated'):
                read_blobs(repo, [oid])
        with patch('prism_runtime.git_snapshot.git', return_value=oid + b' blob 0\n\nextra'):
            with self.assertRaisesRegex(ValueError, 'trailing'):
                read_blobs(repo, [oid])

    def test_pi_rpc_excludes_classifier_and_image_model_types(self):
        replies = [
            ('get_commands', {'commands': [{'name': 'workflow'}, {'name': 'agents'}]}),
            ('get_available_models', {'models': [
                {'provider': 'openai-codex', 'id': 'gpt-6.2-sol'},
                {'provider': 'anthropic', 'id': 'claude-opus-5-6', 'type': 'chat'},
                {'provider': 'google', 'id': 'mod-filter', 'type': 'classifier'},
                {'provider': 'openai', 'id': 'img-gen', 'type': 'image'},
            ]}),
        ]
        with patch('prism_runtime.doctor.subprocess.run') as call:
            call.return_value.returncode = 0
            call.return_value.stderr = ''
            call.return_value.stdout = ''.join(
                json.dumps({'type': 'response', 'id': key, 'success': True, 'data': data}) + '\n'
                for key, data in replies
            )
            result = _pi_rpc([])
            self.assertIsInstance(result, tuple)
            self.assertEqual(len(result), 2)
            models, registered = result
            self.assertEqual(models, {'openai-codex/gpt-6.2-sol', 'anthropic/claude-opus-5-6'})
            self.assertEqual(registered, set())
