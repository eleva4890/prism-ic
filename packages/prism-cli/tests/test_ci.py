from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from adapters.mock import design
from prism_fixtures import FRONT, OTHER, bind_fixture, commit, create_chip, git
from prism_core.canonical import canonical
from prism_core.merkle import atomic_pass
from prism_runtime.git_snapshot import Revision, Source, commit_parents
from prism_runtime.gate import HISTORY, gate_check, replay_history
from prism_runtime.cli import main
from prism_runtime.ci import gate_ci
from prism_runtime.documents import load_json, parse_quantities, parse_dag
from prism_runtime.release import render_workflow
from prism_runtime.scaffold import CALLER, MODELS, PROJECT, TEMPLATES, WORKFLOW, initialize, sync

PIN = 'ef' * 20


class MergeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='prism-merge-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'chip'

    def merge(self, base, size=20):
        (self.root / FRONT).write_bytes(canonical(design(size)))
        head = commit(self.root, 'candidate')
        git(self.root, 'switch', '--detach', '-q', base)
        git(self.root, 'merge', '--no-ff', '--no-edit', '-q', head)
        return base, head, git(self.root, 'rev-parse', 'HEAD')

    def cli(self, base, head, merge):
        output = StringIO()
        with redirect_stdout(output):
            code = main(['gate-ci', '--mode', 'mock', '--root', str(self.root), '--json',
                         '--base', base, '--head', head, '--merge', merge])
        return code, json.loads(output.getvalue())

    def test_merge_remeasures_one_work_at_exact_revision_no_checkpoint(self):
        refs = self.merge(create_chip(self.root, ci_sha=PIN))
        code, result = self.cli(*refs)
        self.assertEqual((code, result['result'], result['node']), (0, 'Pass', 'W_frontend'))
        self.assertEqual([result[k] for k in ('base_sha', 'head_sha', 'merge_sha')], list(refs))
        self.assertEqual(result['base_ci_sha'], PIN)
        self.assertEqual(result['corners'], ['tt', 'ss', 'ff'])
        self.assertEqual(result['budget_audit']['check'], 'Pending')
        self.assertFalse(result['can_promote'] or result['can_checkpoint'])
        self.assertEqual(result, gate_ci(self.root, *refs, mode='mock'))
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')
        shallow = self.root.parent / 'runner'
        git(self.root.parent, '-c', 'advice.detachedHead=false', 'clone', '-q', '--depth=2', self.root.as_uri(), str(shallow))
        with self.assertRaisesRegex(ValueError, 'external HG1'):
            gate_ci(shallow, *refs, mode='mock')  # Copying a chip is not copying its authority.
        bind_fixture(shallow, refs[0])
        self.assertEqual(result, gate_ci(shallow, *refs, mode='mock'))

    def test_even_a_self_consistent_inherited_measurement_must_match_its_git_job(self):
        base = create_chip(self.root)
        out = self.root.parent / 'sibling'
        gate_check(self.root, base, 'W_qualifier', output=out)
        history = load_json(out / 'passes.json')
        (self.root / HISTORY).write_bytes(canonical(history))
        valid = commit(self.root, 'record authentic fixture measurement')
        result = gate_ci(self.root, *self.merge(valid), mode='mock')
        self.assertEqual(result['budget_audit']['check'], 'Pass')
        self.assertFalse(result['review_authenticated'])
        git(self.root, 'switch', '-q', '--detach', valid)
        record = history['records']['W_qualifier']['evidence']
        record['measurement']['raw_sha256'] = 'f' * 64
        history['records']['W_qualifier'] = atomic_pass(record['build'], record['measurement'])
        (self.root / HISTORY).write_bytes(canonical(history))
        bad = commit(self.root, 'rehashed claim in simulated base')
        with self.assertRaisesRegex(ValueError, 'independent Mock replay'):
            gate_ci(self.root, *self.merge(bad), mode='mock')

    def test_grafts_cannot_create_or_hide_snapshot_or_receipt_ancestry(self):
        base = create_chip(self.root)
        out = self.root.parent / 'measurement'
        gate_check(self.root, base, 'W_qualifier', output=out)
        history = load_json(out / 'passes.json')
        graft = self.root / '.git/info/grafts'
        graft.parent.mkdir(exist_ok=True)
        for related in (False, True):
            parents = ['-p', base] if related else []
            revision = git(self.root, 'commit-tree', f'{base}^{{tree}}', *parents, '-m', 'same files')
            git(self.root, 'switch', '-q', '--detach', revision)
            self.assertEqual(commit_parents(self.root, revision), [base] if related else [])
            fake = revision + ('' if related else ' ' + base) + '\n'
            for forged in (False, True):
                if forged:
                    graft.write_text(fake)
                for check, args, kwargs in ((Source.open, (self.root, base), {}),
                                            (Revision.at, (self.root, revision), {'base': base}),
                                            (replay_history, (self.root, revision, history), {})):
                    with self.subTest(related=related, forged=forged, check=check.__qualname__):
                        if related:
                            check(*args, **kwargs)
                        else:
                            with self.assertRaisesRegex(ValueError, 'merge-base'):
                                check(*args, **kwargs)
                graft.unlink(missing_ok=True)

    def test_missing_shallow_ancestry_blocks_snapshot(self):
        base, _, _ = self.merge(create_chip(self.root))
        shallow = self.root.parent / 'runner'
        git(self.root.parent, '-c', 'advice.detachedHead=false', 'clone', '-q', '--depth=1', self.root.as_uri(), str(shallow))
        with self.assertRaises(ValueError):
            Source.open(shallow, base)

    def test_graft_cannot_substitute_test_merge_parents(self):
        base, head, merge = self.merge(create_chip(self.root))
        (self.root/'.git/info').mkdir(exist_ok=True)
        (self.root/'.git/info/grafts').write_text(f'{merge} {head} {base}\n')
        self.assertEqual(commit_parents(self.root, merge), [base, head])
        with self.assertRaisesRegex(ValueError, 'parents'):
            gate_ci(self.root, head, base, merge, mode='mock')

    def test_annotated_tag_cannot_replace_a_measurement_commit(self):
        base = create_chip(self.root)
        git(self.root, 'tag', '-a', 'prior', base, '-m', 'fixture tag')
        tag = git(self.root, 'rev-parse', 'refs/tags/prior')
        with self.assertRaisesRegex(ValueError, 'immutable commit'):
            Revision.at(self.root, tag)

    def test_branch_creation_compares_launch_head_atomically(self):
        base = create_chip(self.root)
        source = Source.current(self.root)
        _, head, _ = self.merge(base)
        with self.assertRaisesRegex(ValueError, 'update-ref'):
            source.create_branch('prism/stale', head)
        self.assertEqual(git(self.root, 'branch', '--list', 'prism/stale'), '')

    def test_cli_reports_exception_kind_without_disclosing_evidence(self):
        for command, operation, options in (('work-receipt', 'work_receipt', ['--ci-sha', PIN]),
                                            ('gate-check', 'gate_check', [])):
            for error in (KeyError, TypeError, IndexError, AttributeError):
                with self.subTest(command=command, error=error.__name__), \
                        patch('prism_runtime.cli.' + operation, side_effect=error('private-marker')), \
                        redirect_stdout(StringIO()) as buf:
                    rc = main([command, '--root', str(self.root), '--mode', 'mock', '--node', 'W_frontend',
                               '--base', PIN, '--json', *options])
                    self.assertEqual(rc, 2)
                    report = json.loads(buf.getvalue())
                    self.assertEqual((report['result'], report['can_promote']), ('Blocked', False))
                    self.assertIn(error.__name__, report['error'])
                    self.assertNotIn('private-marker', buf.getvalue())

        with patch('prism_runtime.cli.gate_check', side_effect=IndexError('private-marker')), \
                redirect_stderr(StringIO()) as buf:
            self.assertEqual(main(['gate-check', '--mode', 'mock', '--node', 'W_frontend', '--base', PIN]), 2)
        self.assertIn('IndexError', buf.getvalue())
        self.assertNotIn('private-marker', buf.getvalue())

    def test_wrong_event_or_non_merge_is_blocked_without_simulation(self):
        base, head, merge = self.merge(create_chip(self.root))
        with patch('adapters.mock.run') as run:
            for refs in ((head, base, merge), (base, head, head), (base, 'main', merge),
                         (base, 'a' * 40, merge), (base, merge, head)):
                self.assertEqual(self.cli(*refs)[0], 2)
            run.assert_not_called()

    def test_initial_commit_has_no_g1_freeze(self):
        initialize(self.root, 'mock', PIN, MODELS)
        refs = self.merge(commit(self.root, 'fresh bootstrap'))
        with patch('adapters.mock.run') as run, self.assertRaisesRegex(ValueError, 'blocked'):
            gate_ci(self.root, *refs, mode='mock')
        run.assert_not_called()

    def test_second_work_or_harness_change_is_out_of_scope(self):
        base = create_chip(self.root)
        for path in (OTHER, 'AGENTS.md', 'workflows/refine-block.js', 'workspace/testbenches/step.json',
                     'AGENTS.local.md', 'governance/dag.yaml', 'governance/override.json', 'workspace/extra.cir'):
            with self.subTest(path=path):
                git(self.root, 'switch', '-q', '--detach', base)
                (self.root / path).write_text('modified')
                refs = self.merge(base)
                with self.assertRaisesRegex(ValueError, 'write_scope'):
                    gate_ci(self.root, *refs, mode='mock')

    def test_even_consistently_rewritten_caller_and_config_cannot_repin_a_work_pr(self):
        base = create_chip(self.root)
        path = self.root / PROJECT
        config = load_json(path)
        config['ci_sha'] = PIN
        path.write_bytes(canonical(config))
        self.assertTrue(sync(self.root, check=False)['ok'])
        self.assertTrue(sync(self.root, check=True)['ok'])
        refs = self.merge(base)
        with self.assertRaisesRegex(ValueError, 'write_scope'):
            gate_ci(self.root, *refs, mode='mock')

    def test_full_corner_failure_is_not_an_infrastructure_error(self):
        code, result = self.cli(*self.merge(create_chip(self.root), size=25))
        self.assertEqual((code, result['result']), (1, 'Fail'))
        self.assertIn('budget:power_uw', result['failures'])
        self.assertFalse(result['can_promote'])

    def test_chip_flags_fail_ci_without_changing_a_work_pass(self):
        create_chip(self.root)
        path = self.root / 'governance/budget.yaml'
        plan = parse_quantities(path.read_bytes())
        plan['estimates']['W_qualifier']['power_uw'] = 90
        path.write_bytes(canonical(plan))
        code, result = self.cli(*self.merge(bind_fixture(self.root, commit(self.root, 'over-budget estimate'))))
        self.assertEqual((code, result['result'], result['work_result']), (1, 'Fail', 'Pass'))
        self.assertIn('block_over:W_qualifier:power_uw', result['failures'])

    def test_locked_ci_inputs_and_read_only_permissions(self):
        initialize(self.root, 'mock', PIN, MODELS)
        caller = parse_dag((self.root / CALLER).read_bytes())
        self.assertEqual(caller['jobs']['governance']['uses'], f'eleva4890/prism-ic/{WORKFLOW}@{PIN}')
        workflow = parse_dag(render_workflow(PIN))
        for doc in (caller, workflow):
            self.assertEqual(doc['permissions'], {'contents': 'read'})
        runner = workflow['jobs']['prism-gate']['runs-on']
        for guard in ("inputs.mode == 'undine'", 'github.event.repository.private', "github.base_ref == 'main'",
                      'github.event.pull_request.head.repo.full_name == github.repository',
                      'prism-undine-ephemeral-v1', 'prism-stage0-dac4', 'prism-stage1-temperature'):
            self.assertIn(guard, runner)
        steps = workflow['jobs']['prism-gate']['steps']
        self.assertIn('test "${{ runner.environment }}" = self-hosted', steps[0]['run'])
        self.assertIn('--no-index --find-links /opt/prism/wheels', steps[2]['run'])
        self.assertIn('--mode "$REQUESTED_MODE"', steps[-1]['run'])
        self.assertIn('--engine-sha "$PRISM_ENGINE_SHA"', steps[-1]['run'])
        self.assertEqual(steps[1]['with']['ref'], PIN)
        self.assertEqual(steps[3]['with']['ref'], '${{ github.sha }}')
        self.assertEqual(steps[3]['with']['fetch-depth'], '0')
        for step in (steps[1], steps[3]):
            self.assertRegex(step['uses'], r'^actions/checkout@[0-9a-f]{40}$')
            self.assertEqual(step['with']['persist-credentials'], 'false')
        lock = tomllib.loads((Path(__file__).parents[1] / 'uv.lock').read_text())
        yaml = next(p for p in lock['package'] if p['name'] == 'pyyaml')
        wheel = next(w for w in yaml['wheels'] if 'cp312-cp312-manylinux' in w['url'] and 'x86_64' in w['url'])
        self.assertIn(f'PyYAML=={yaml["version"]} --hash={wheel["hash"]}', steps[2]['run'])
        self.assertIn('--require-hashes', steps[2]['run'])
        self.assertFalse((TEMPLATES / 'ci-requirements.txt').exists())
        with self.assertRaisesRegex(ValueError, 'CI wheel'):
            render_workflow(PIN, lock=b'package=[]')
