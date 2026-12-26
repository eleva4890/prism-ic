"""Disposable Git repositories and signers. API responses are offline even with real EDA enabled."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import os
import fcntl
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Timer
from unittest import TestCase, skipUnless
from unittest.mock import patch

_CORE_TESTS = str(Path(__file__).resolve().parents[1] / 'tests')
if _CORE_TESTS not in sys.path:
    sys.path.append(_CORE_TESTS)

from adapters.undine import dac  # noqa: E402
from prism_core import dac_source, dac_work as work, hg2  # noqa: E402
from prism_core.canonical import canonical, digest  # noqa: E402
from prism_fixtures import commit, git  # noqa: E402
from prism_runtime.ci import gate_ci, write_runner_digest  # noqa: E402
from prism_runtime.cli import main  # noqa: E402
from prism_runtime import hg2_review, personal, undine_work  # noqa: E402
from prism_runtime.dac_tile import benches  # noqa: E402
from prism_runtime.documents import load_json, parse_dag, parse_quantities  # noqa: E402
from test_binding import ENGINE, PIN, fake_api, merge, responses  # noqa: E402
import test_undine_ci as hg1  # noqa: E402


def fixture(folder, chip, build):
    hg1.fixture_adapter(folder, chip, build)
    record = load_json(folder/'EvidenceRecord.json')
    record.update(level='schematic', schema='prism.dac-work-evidence/v1')
    (folder/'EvidenceRecord.json').write_bytes(canonical(record))


def install_release(test):
    from pathlib import Path
    from shutil import copytree
    from tempfile import TemporaryDirectory
    import test_hg2 as cases
    phase = hg1.phase
    case = cases.fixture(dict(cases.OWNER, repo=hg1.REPO))
    candidate, build = case['candidate'], case['build']
    spec = build['contracts']
    del spec['tapeout_commit']
    spec['release'] = {'schema': 'prism.hg2-release/v1', 'repo': hg1.REPO, 'repo_id': 123,
                       'target': deepcopy(candidate['target']), 'license_sha256': candidate['files']['license'],
                       'tile_benches_sha256': digest(build['tile_benches']), 'risk_limits': deepcopy(build['risk_limits'])}
    folder = Path(test.enterContext(TemporaryDirectory()))/'installed'
    copytree(phase.PROFILES[dac], folder)
    test.enterContext(patch.dict(phase.PROFILES, {dac: folder}))
    path = folder/'contract.json'
    path.write_bytes(canonical(spec))
    return case, path

_DEFAULT_DAC_PROFILE = hg1.phase.PROFILES[dac]
_DEFAULT_APPROVAL_TIME = hg1.approval.time


class WorkTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tpl = hg1.UndineCITests()
        tpl.setup_project(real=False)
        tpl.lifecycle()
        cls._tpl_case = tpl

    @classmethod
    def tearDownClass(cls):
        cls._tpl_case.doCleanups()
        super().tearDownClass()

    def start(self, real=False):
        if (not real and hg1.phase.PROFILES[dac] == _DEFAULT_DAC_PROFILE
                and hg1.approval.time is _DEFAULT_APPROVAL_TIME):
            mask = os.umask(0o077)
            self.addCleanup(os.umask, mask)
            temp_dir = TemporaryDirectory(prefix='prism-work-test-')
            self.addCleanup(temp_dir.cleanup)
            t = Path(temp_dir.name)
            shutil.copytree(self._tpl_case.temp/'chip', t/'chip')
            shutil.copytree(self._tpl_case.temp/'.local', t/'.local')
            self.enterContext(patch.dict(os.environ, HOME=str(t)))
            self.enterContext(patch.object(hg1.intake, 'controller', return_value=os.geteuid()))
            self.enterContext(patch('prism_runtime.doctor.review_preflight'))
            self.enterContext(patch('prism_runtime.release.verify_local'))
            case = hg1.UndineCITests()
            case.temp = t
            case.root = t/'chip'
            case.repo = self._tpl_case.repo
            case.merge = self._tpl_case.merge
            case.first = deepcopy(self._tpl_case.first)
            case.owner = deepcopy(self._tpl_case.owner)
            case.issued = set(self._tpl_case.issued)
            case.ledger = personal.directory(case.root, 123)
            case.frozen = case.ledger/'freeze-00000001.json'
            self.enterContext(patch('prism_runtime.webauthn.verify', case.verify_fixture))
            self.case = case
            self.attach(case, real=False)
            return
        case = self.case = hg1.UndineCITests()
        self.addCleanup(case.doCleanups)
        case.setup_project(real=real)
        case.lifecycle()
        self.attach(case, real=real)

    def attach(self, case, *, real=False):
        self.root, self.temp = case.root, case.temp
        self.base = git(self.root, 'rev-parse', 'HEAD')
        self.path = self.root/work.DESIGN
        if not real:
            self.enterContext(patch.object(dac, 'execute', side_effect=fixture))

    def cli(self, *args, code=0):
        buf = StringIO()
        with redirect_stdout(buf):
            rc = main(['undine-work', '--root', str(self.root), '--mode', 'undine', '--repo-id', '123',
                       '--engine-root', str(self.temp), '--engine-sha', ENGINE, '--ci-sha', PIN, '--json',
                       *map(str, args)])
        self.assertEqual(rc, code, buf.getvalue()[:450])
        from prism_runtime.documents import parse_json
        return parse_json(buf.getvalue().encode())

    def design(self, width):
        self.path.write_bytes(canonical({'schema': 'prism.dac-design/v1', 'work': work.WORK, 'driver_n_um': width}))
        return commit(self.root, 'scoped driver size')

    def replay(self, width):
        initial = self.cli('--status')
        self.assertTrue(initial['work_released'])
        self.assertNotIn('source_audit', initial)
        self.cli('--output', self.temp/'empty', code=2)
        head = self.design(width)
        local = self.temp/'local'
        result = self.cli('--output', local)
        screen = result['screen']
        self.assertEqual((screen['result'], screen['work_result']), ('Pass', 'Unverified'))
        self.assertEqual(screen['budget_audit']['status'], 'Incomplete')
        self.assertEqual(len(screen['pvt']['missing']), 26)
        spec = deepcopy(load_json(local/'evidence/BuildSpec.json')['contracts'])
        corners = spec['post_hg1']['corners']
        corners.append(next(c for c in corners if c != spec['l1']['corner']))
        with self.assertRaisesRegex(ValueError, 'PVT matrix'):
            work.readiness(spec)
        self.assertEqual(screen['submission']['status'], 'Blocked')
        self.assertIn('PEX', screen['physical']['missing'])
        self.assertFalse(screen['can_merge'] or screen['can_promote'] or screen['can_tapeout'])
        receipt = ['--receipt', local, '--receipt-sha256', result['receipt_sha256']]
        self.assertEqual(self.cli(*receipt)['status'], 'receipt_matched')
        git(self.root, 'switch', '--detach', '-q', self.base)
        test = merge(self.root, head)
        runner = self.temp/'replay'/'independent'
        with self.assertRaisesRegex(ValueError, 'HG1 request or release'):
            gate_ci(self.root, self.base, head, test, mode='undine', engine_sha='f'*40, output=runner)
        self.assertFalse(runner.parent.exists())
        gate = gate_ci(self.root, self.base, head, test, mode='undine', engine_sha=ENGINE, output=runner)
        self.assertEqual(gate['screen_sha256'], digest(screen))
        self.assertNotIn('source_audit', gate)
        audit = self.cli('--status')['source_audit']
        self.assertEqual((audit['head'], audit['changes'], audit['merges']), (test, 1, 1))
        self.assertEqual(gate['source_sha256'], digest(audit))
        self.assertNotEqual(gate['source_sha256'], result['source_sha256'])
        self.assertEqual(audit['contract_sha256'], result['source_audit']['contract_sha256'])
        self.assertNotIn('metrics', gate)
        self.assertNotIn('watchlist', gate)
        pin = digest(load_json(runner/'evidence/ReviewManifest.json'))
        for value in (None, '0'*64, 'bad'):
            with self.assertRaisesRegex(ValueError, 'Work Git observation'):
                responses(dict(gate, source_sha256=value), repository=hg1.REPO, execution=pin)
        api = responses(gate, repository=hg1.REPO, execution=pin)
        output = self.temp/'output'
        output.touch()
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_REF': 'refs/pull/7/merge',
                        'GITHUB_SHA': test, 'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '2',
                        'GITHUB_REPOSITORY': hg1.REPO, 'GITHUB_REPOSITORY_ID': '123', 'GITHUB_OUTPUT': str(output),
                        'PRISM_ENGINE_SHA': ENGINE}):
            with self.assertRaisesRegex(ValueError, 'runner Work'):
                write_runner_digest(self.root, dict(gate, source_sha256=result['source_sha256']), runner)
            self.assertEqual(output.read_bytes(), b'')
            write_runner_digest(self.root, gate, runner)
        self.assertEqual(output.read_text(), 'subject='+api[hg1.JOBS]['jobs'][1]['name'].split()[-1]+'\n')
        refs = ['--base', self.base, '--head', head, '--merge', test, '--pr', 7]
        with patch('prism_runtime.ci.gate_ci', return_value=dict(gate, source_sha256=result['source_sha256'])):
            self.assertIn('different independent', self.cli(*receipt, *refs, code=2)['error'])
        with fake_api(api, repository=hg1.REPO):
            checked = self.cli(*receipt, *refs)
        self.assertEqual(checked['status'], 'external_matched')
        self.assertEqual(checked['subject']['execution_manifest_sha256'], pin)
        self.assertFalse(checked['can_promote'] or checked['can_merge'])
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')
        self.assertEqual(load_json(self.root/'governance/passes.json')['records'], {})
        return receipt, refs, api, screen

    @skipUnless(os.getenv('PRISM_TEST_DAC') == '1', 'requires SKY130A and Undine')
    def test_real_work(self):
        self.start(real=True)
        _, _, _, screen = self.replay(2)
        self.assertNotEqual(screen['metrics']['max_static_na'], self.case.first['facts']['max_static_na'])
        self.design(4)
        other = self.cli('--output', self.temp/'baseline')['screen']
        self.assertNotEqual(other['vectors_sha256'], screen['vectors_sha256'])
        self.assertEqual(other['metrics']['min_step_uv'], self.case.first['facts']['min_step_uv'])

    def test_work_cannot_ignore_a_denied_transition(self):
        from prism_core import hg1
        self.start()
        transition = hg1.transition
        def blocked(phase, op, facts):
            return None if op == 'work' else transition(phase, op, facts)
        with patch.object(hg1, 'transition', blocked), patch.object(dac, 'execute') as measure:
            self.assertIn('policy denied work', self.cli('--status', code=2)['error'])
            self.design(2)
            self.cli('--output', self.temp/'blocked', code=2)
            measure.assert_not_called()
        self.assertFalse((self.temp/'blocked').exists())

    def test_final_lock_contention_retries_and_times_out_without_publication(self):
        self.start()
        self.design(4)
        fd = os.open(self.case.ledger, os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        def hold(path, chip, build):
            fixture(path, chip, build)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def brief(path, chip, build):
            hold(path, chip, build)
            Timer(0.25, fcntl.flock, (fd, fcntl.LOCK_UN)).start()
        with patch.object(dac, 'execute', side_effect=brief):
            self.assertIn('receipt_sha256', self.cli('--output', self.temp/'retry'))
        output = self.temp/'busy'
        with patch.object(dac, 'execute', side_effect=hold), patch.object(personal, 'LOCK_WAIT', 0.1):
            self.assertIn('timed out waiting', self.cli('--output', output, code=2)['error'])
        self.assertFalse((output/'evidence').exists())
        self.assertFalse((output/'MeasurementReceipt.json').exists())

    def start_timed_measurement(self):
        # Drive the three independent wall-clock readers together. Real lock deadlines stay monotonic.
        self.wall = 1_800_000_000
        for module in (hg1.approval, hg1.confirmation, personal):
            self.enterContext(patch.object(module, 'time', new=lambda: self.wall))
        self.start()
        self.design(4)

    def test_revocation_during_measurement_prevents_publication(self):
        self.start_timed_measurement()
        output = self.temp/'interrupted'
        revoked = []

        def interrupt(path, chip, build):
            fixture(path, chip, build)
            self.wall += 1
            self.case.cancel_approval()
            revoked.append(True)

        with patch.object(dac, 'execute', side_effect=interrupt):
            result = self.cli('--output', output, code=2)
        self.assertEqual(revoked, [True])
        self.assertIn('no active', result['error'])
        self.assertFalse((output/'MeasurementReceipt.json').exists())
        self.assertFalse((output/'evidence').exists())
        self.assertIn('no active', self.cli('--status', code=2)['error'])

    def test_backwards_clock_during_measurement_prevents_publication(self):
        self.start_timed_measurement()
        output = self.temp/'clock-step'

        def interrupt(path, chip, build):
            fixture(path, chip, build)
            self.wall -= 2

        with patch.object(dac, 'execute', side_effect=interrupt):
            result = self.cli('--output', output, code=2)
        self.assertIn('invalid receipt time', result['error'])
        self.assertFalse((output/'MeasurementReceipt.json').exists())
        self.assertFalse((output/'evidence').exists())
        self.wall += 2
        self.assertTrue(self.cli('--status')['work_released'])
        self.assertFalse((output/'MeasurementReceipt.json').exists())

    def test_drift_after_measurement_cannot_publish_evidence(self):
        self.start()
        self.design(4)
        owner_path = self.case.ledger/'owner.json'
        owner = owner_path.read_bytes()
        for change in ('head', 'owner', 'receipt'):
            output = self.temp/('changed-'+change)
            def interrupt(path, chip, build):
                fixture(path, chip, build)
                if change == 'head':
                    self.design(2)
                elif change == 'owner':
                    owner_path.write_bytes(b'{}')
                else:
                    (self.case.ledger/'event-00000001.json').write_bytes(b'{}')
            with self.subTest(change=change), patch.object(dac, 'execute', side_effect=interrupt):
                self.cli('--output', output, code=2)
                self.assertFalse((output/'evidence').exists())
                self.assertFalse((output/'MeasurementReceipt.json').exists())
            owner_path.write_bytes(owner)

    def test_replay_stale_and_revoke(self):
        self.start()
        receipt, refs, api, screen = self.replay(4)
        with patch.object(dac, 'execute', side_effect=hg1.fixture_adapter):
            self.cli(*receipt, *refs, code=2)  # L1 evidence cannot issue a Work measurement.
        api['actions/runs/42']['run_attempt'] = 3
        with fake_api(api, repository=hg1.REPO):
            self.cli(*receipt, *refs, code=2)
        self.cli(*receipt, code=2)  # Same tree, different commit.
        current = self.design(2)
        sibling = git(self.root, 'commit-tree', f'{current}^{{tree}}', '-p', self.base, '-m', 'different branch')
        graft = self.root/'.git/info/grafts'
        graft.parent.mkdir(exist_ok=True)
        graft.write_text(f'{current} {sibling}\n')
        self.assertIn('merge-base', self.cli('--status', '--previous', sibling, code=2)['error'])
        state = self.cli('--status', '--previous', refs[3])
        graft.unlink()
        self.assertEqual(state['invalidated'], ['A_budget_check', 'I_dac', 'W_dac'])
        self.assertEqual({k for k, v in state['dependencies'].items() if screen['dependencies'][k] != v},
                         {'W_dac', 'A_budget_check', 'I_dac'})
        self.cli(*receipt, code=2)
        self.case.cancel_approval()
        self.assertIn('no active', self.cli('--status', code=2)['error'])

    def test_hg2_replays_the_approved_git_source_and_not_the_status_report(self):
        from hashlib import sha256
        self.start()
        first = self.design(2)
        second = self.design(4)
        head = self.design(2)
        state = self.cli('--status')
        audit = state['source_audit']
        folder = self.root/'governance'
        build = {'contracts': load_json(folder/'contract.json'),
                 'floorplan': parse_quantities((folder/'floorplan.yaml').read_bytes()),
                 'dag': parse_dag((folder/'dag.yaml').read_bytes()),
                 'budget': parse_quantities((folder/'budget.yaml').read_bytes())}
        build['tile_benches'] = benches(build['contracts'])
        files = {k: sha256((self.root/v).read_bytes()).hexdigest() for k, v in dac_source.SUBMISSION.items()}
        candidate = {'head': head, 'repo': self.case.repo, 'repo_id': 123, 'epoch': 1, 'files': files,
                     'freeze_sha256': digest(load_json(self.case.frozen)), 'engine_sha': ENGINE, 'ci_sha': PIN,
                     'lock_sha256': digest(load_json(self.root/'workspace/undine.lock')),
                     'design_sha256': digest(load_json(self.path))}
        self.assertEqual((audit['changes'], audit['merges'], audit['hg1_merged_sha']), (3, 0, self.base))
        versions = [(first, self.base, 2), (second, first, 4), (head, second, 2)]
        self.assertEqual(audit['history_sha256'], digest([
            {'commit': revision, 'parents': [parent], 'design_sha256': digest(
                {'schema': 'prism.dac-design/v1', 'work': work.WORK, 'driver_n_um': width})}
            for revision, parent, width in versions]))
        self.assertEqual(audit['contract_sha256'], load_json(self.case.frozen)['contract_sha256'])
        self.assertEqual(state['source_sha256'], digest(audit))

        candidate['target'] = {'shuttle': build['contracts']['reference_shuttle']}

        def read(**changes):
            with personal.locked(self.root, 123) as (ledger, owner):
                return undine_work.review_source(self.root, self.temp, ledger, owner, candidate | changes,
                                                 expected_scope=hg2.freeze_scope(candidate, build))

        self.assertEqual(dac_source.bind(read(), candidate, build), audit)
        for change in ({'head': first}, {'repo_id': 124}, {'repo': 'test/other'}, {'engine_sha': 'f'*40},
                       {'ci_sha': 'c'*40}, {'freeze_sha256': digest('different')}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                read(**change)
        original = self.path.read_bytes()
        self.path.write_bytes(original+b' ')
        with self.assertRaises(ValueError):
            read()
        self.path.write_bytes(original)
        self.case.cancel_approval()
        with self.assertRaisesRegex(ValueError, 'no active'):
            read()

    def test_hg1_release_requires_complete_installed_qualification(self):
        from prism_runtime import scaffold
        phase = hg1.phase
        installed = phase.inputs(dac)[phase.SPEC]
        self.assertFalse(phase.release_workflow(installed, PIN))
        case, path = install_release(self)
        spec = case['build']['contracts']
        self.assertFalse(phase.release_workflow(installed, PIN))
        profile = spec['release']
        target = profile['target']
        wrong = digest('changed')
        invalid = [dict(spec, reference_only=True), dict(spec, reference_only=0), dict(spec, tapeout_commit='a'*40),
                   {k: v for k, v in spec.items() if k != 'release'}]
        invalid += [dict(spec, release=dict(profile, **delta)) for delta in (
            {'repo_id': True}, {'repo': 'other/chip'}, {'schema': 'old'}, {'license_sha256': 'invalid'},
            {'tile_benches_sha256': wrong}, {'risk_limits': {}},
            {'target': dict(target, deadline=target['opens_at'])}, {'target': dict(target, action_sha='2'*40)},
            {'target': dict(target, submission=dict(target['submission'], caller_sha256=wrong))})]
        for name in ('ttsky26e', 'ttsky27a'):
            invalid.append(dict(spec, reference_shuttle=name, release=dict(profile, target=dict(target, shuttle=name))))
        for index, value in enumerate(invalid):
            path.write_bytes(canonical(value))
            with self.subTest(index=index), self.assertRaises(ValueError):
                phase.inputs(dac)
        path.write_bytes(canonical(spec))
        cfg = dict(schema='prism.project/v1', mode='undine', ci_sha=PIN, models=phase.MODELS)
        managed = scaffold.generated(cfg, contract=canonical(spec))
        self.assertNotIn(phase.hg2_ci.CALLER, scaffold.generated(cfg, contract=canonical(spec)+b' '))
        self.assertIn(phase.hg2_ci.CALLER, managed)
        files = {**phase.inputs(dac), **managed, scaffold.PROJECT: canonical(cfg)+b'\n', 'AGENTS.local.md': b''}
        phase.validate_inputs(files, cfg)
        for value in (None, managed[phase.hg2_ci.CALLER]+b' '):
            changed = dict(files)
            if value is None:
                del changed[phase.hg2_ci.CALLER]
            else:
                changed[phase.hg2_ci.CALLER] = value
            with self.assertRaises(ValueError):
                phase.validate_inputs(changed, cfg)

    def test_hg1_cannot_sign_a_release_for_a_different_repository_id(self):
        case, path = install_release(self)
        contract = case['build']['contracts']
        contract['release']['repo_id'] = 124
        path.write_bytes(canonical(contract))
        project = hg1.UndineCITests()
        self.addCleanup(project.doCleanups)
        project.setup_project()
        project.prepare()
        with self.assertRaisesRegex(ValueError, 'different HG1 release repository'):
            project.query()
        self.assertFalse(project.frozen.exists())

    def test_hg2_derives_scope_from_the_approved_base_before_authenticated_requests(self):
        import test_hg2 as cases
        from prism_runtime import hg2_ci, scaffold
        case, _ = install_release(self)
        self.start()
        self.assertTrue(scaffold.sync(self.root, check=True)['ok'])
        workflow = self.root/hg1.phase.hg2_ci.CALLER
        self.assertEqual(workflow.read_bytes(), hg2_ci.caller(PIN))
        self.assertIn('ttsky99z', self.case.first['brief']['markdown'])
        self.assertIn(case['candidate']['files']['license'], self.case.first['brief']['markdown'])
        self.design(4)
        status = self.cli('--status')
        source = status['source_audit']
        candidate = case['candidate']
        candidate.update(head=status['commit_sha'], engine_sha=ENGINE, ci_sha=PIN, freeze_sha256=status['freeze_sha256'])
        case.update(tile=None, receipts={})
        case['live'].update(head=candidate['head'], freeze_sha256=candidate['freeze_sha256'], ci=None, latest=None,
                            owner_sha256=digest(self.case.owner))

        def review(row, *, scope=None):
            current = row['candidate']
            row['live'].update(target=deepcopy(current['target']), freeze_scope=scope or hg2.freeze_scope(current, row['build']))
            pin = hg2.subject(current, row['build'])
            for name in dac_source.CHECKS:
                row['receipts'][name] = dict(check=name, subject_sha256=pin, result='Pass', source=source,
                                             evidence_sha256=dac_source.evidence(name, source))
            with personal.locked(self.root, 123) as (ledger, owner):
                return hg2_review._review(self.root, self.temp, ledger, owner, lambda: row, lambda: cases.NOW,
                                          archive=None, test_zip=None, lvs_zip=None, grant=None,
                                          rationale=None, check_originals=None)[0]

        brief = review(case)
        self.assertEqual(brief['source_audit'], source)
        self.assertNotIn('reference_only', brief['blockers'])
        self.assertIn('ci_missing', brief['blockers'])
        self.assertFalse(brief['can_tapeout'])
        with self.assertRaisesRegex(ValueError, 'inactive HG2 candidate'):
            review(case, scope=digest('self-issued'))
        with patch.object(hg2_ci, 'observe') as get:
            for key, value in [('terms_sha256', digest('new terms')), ('slot_sha256', digest('other slot')),
                               ('deadline', cases.NOW+101), ('license', digest('different license')),
                               ('submission', dict(candidate['target']['submission'], repo_id=999)),
                               ('repo_id', 999), ('risk_limits', None)]:
                row = deepcopy(case)
                row['live']['ci'] = {'result_sha256': digest('claimed')}
                if key == 'license':
                    row['candidate']['files'][key] = value
                elif key == 'repo_id':
                    row['candidate'][key] = value
                elif key == 'risk_limits':
                    row['build'][key]['mismatch']['maximum'] += 1
                else:
                    row['candidate']['target'][key] = value
                reason = {'repo_id': 'different Strict registration', 'risk_limits': 'different scope'}.get(
                    key, 'outside HG1 release')
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, reason):
                    review(row)
            get.assert_not_called()
        self.case.cancel_approval()
        with self.assertRaisesRegex(ValueError, 'no active'):
            review(case)

    def test_hg2_reads_real_temporary_git_and_blocks_reference_and_restored_input(self):
        import test_hg2 as cases
        self.start()
        self.design(4)
        status = self.cli('--status')
        source = status['source_audit']
        case = cases.fixture(self.case.owner, reference=True)
        candidate = case['candidate']
        candidate.update(head=status['commit_sha'], engine_sha=ENGINE, ci_sha=PIN, freeze_sha256=status['freeze_sha256'])
        case.update(tile=None, receipts={})
        case['live'].update(head=candidate['head'], freeze_sha256=candidate['freeze_sha256'], ci=None, latest=None,
                            freeze_scope=hg2.freeze_scope(candidate, case['build']))

        def review():
            pin = hg2.subject(candidate, case['build'])
            for name in dac_source.CHECKS:
                case['receipts'][name] = dict(check=name, subject_sha256=pin, result='Pass', source=source,
                                              evidence_sha256=dac_source.evidence(name, source))
            with personal.locked(self.root, 123) as (ledger, owner):
                brief, _ = hg2_review._review(self.root, self.temp, ledger, owner, lambda: case, lambda: cases.NOW,
                                              archive=None, test_zip=None, lvs_zip=None, grant=None,
                                              rationale=None, check_originals=None)
            return brief

        brief = review()
        self.assertEqual(brief['source_audit'], source)
        self.assertIn('reference_only', brief['blockers'])
        self.assertIn('ci_missing', brief['blockers'])
        self.assertFalse(brief['can_tapeout'])
        protected = self.root/'governance/budget.yaml'
        before = protected.read_bytes()
        protected.write_bytes(before+b' ')
        commit(self.root, 'changed protected budget')
        protected.write_bytes(before)
        candidate['head'] = commit(self.root, 'restored budget')
        case['live']['head'] = source['head'] = candidate['head']
        with self.assertRaisesRegex(ValueError, 'outside write_scope'):
            review()

    def test_scope_contract_ancestry_and_evidence(self):
        self.start()
        head = self.design(2)
        local = self.temp/'local'
        result = self.cli('--output', local)
        self.cli('--receipt', local, '--receipt-sha256', 'a'*64, code=2)
        (local/'evidence/simulation.raw').write_bytes(b'invalid')
        self.cli('--receipt', local, '--receipt-sha256', result['receipt_sha256'], code=2)
        for path in ('workspace/testbenches/dac4.spice', 'governance/contract.json', 'governance/budget.yaml',
                     'governance/passes.json', '.github/workflows/prism-ci.yml'):
            file = self.root/path
            original = file.read_bytes()
            file.write_bytes(original+b' ')
            commit(self.root, 'forbidden')
            self.cli('--status', code=2)
            file.write_bytes(original)
            commit(self.root, 'restored')
            self.cli('--status', code=2)
            git(self.root, 'switch', '-q', '--detach', head)
        git(self.root, 'switch', '-q', '--detach', self.case.merge)
        self.design(4)
        self.assertIn('Freeze', self.cli('--status', code=2)['error'])
        git(self.root, 'switch', '-q', '--detach', head)
        self.case.frozen.write_bytes(b'{}')
        self.cli('--status', code=2)

    def test_scope_rejected_at_runner_and_missing_measurement(self):
        self.start()
        self.design(4)
        self.design(2)
        head = git(self.root, 'rev-parse', 'HEAD')
        git(self.root, 'switch', '-q', '--detach', self.base)
        test = merge(self.root, head)
        with self.assertRaises(ValueError):
            gate_ci(self.root, self.base, head, test, mode='undine', engine_sha=ENGINE)
        git(self.root, 'switch', '-q', '--detach', head)
        with patch.object(dac, 'execute'):
            self.cli('--output', self.temp/'missing', code=2)
        self.assertFalse((self.temp/'missing/MeasurementReceipt.json').exists())
        for width in (True, 3, '2', -2):
            self.design(width)
            self.cli('--status', code=2)
            git(self.root, 'switch', '-q', '--detach', head)

    def test_limits_and_no_automatic_relaxation(self):
        self.start()
        self.design(4)
        folder = self.temp/'measurement-check'
        self.cli('--output', folder)
        build = load_json(folder/'evidence/BuildSpec.json')
        plan = build['budget']
        before = deepcopy(plan)
        self.assertFalse(work.audit(plan, 500000, 1800)['excess'])
        over = work.audit(plan, 500001, 1800)
        self.assertEqual(over['total']['static_nw']['used_ceil'], 900002)
        self.assertEqual(len(over['excess']), 4)
        self.assertFalse(over['can_apply_eco'])
        self.assertEqual(plan, before)

        def overloaded(path, chip, build):
            fixture(path, chip, build)
            record = load_json(path/'EvidenceRecord.json')
            record['samples'][0]['idd_na'] = record['supply_abs_peak_na'] = 500001
            (path/'EvidenceRecord.json').write_bytes(canonical(record))

        with patch.object(dac, 'execute', side_effect=overloaded):
            result = self.cli('--output', self.temp/'failed', code=1)
        self.assertEqual(result['screen']['budget_audit']['status'], 'Fail')
        self.assertNotIn('receipt_sha256', result)
        self.assertFalse((self.temp/'failed/MeasurementReceipt.json').exists())
