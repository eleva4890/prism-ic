"""Exercise the separate HG2 signature domain using ephemeral Git and disposable credentials."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
import os
import shutil
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from functools import partial
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli/tests'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli/tests_legacy'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_hg1
import hg2_link
import hg2_session
import test_hg2 as cases
import test_epoch
from test_hg2_ci import Dispatch
from prism_core import dac_source, epoch, hg2
from prism_core.canonical import canonical, digest
from prism_runtime import epoch as lab
from prism_runtime.tt_archive import pack
from prism_runtime import hg2_originals, hg2_review, webauthn
from prism_runtime.documents import publish


_DEFAULT = object()


class CeremonyTests(unittest.TestCase):
    _tpl_hg1: Any
    _tpl_temp: Path
    _tpl_owner: Any
    _tpl_archive: Any
    _tpl_inputs: Any
    _tpl_grant: Any
    _tpl_lvs_zip: Any
    _tpl_test_zip: Any

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tpl = test_hg1.BridgeTests()
        tpl.setUp()
        tpl.prepare()
        cls._tpl_hg1 = tpl
        cls._tpl_temp = tpl.chip.temp
        cls._tpl_owner = tpl.ci.load_json(tpl.chip.ledger/'owner.json')
        cls._tpl_archive = pack(cases.artifact(cls._tpl_owner))
        cls._tpl_inputs = cases.fixture(cls._tpl_owner)
        cls._tpl_grant = cases.assignment(cls._tpl_inputs)
        cls._tpl_lvs_zip = cases.simulated_evidence(cls._tpl_inputs['build'])
        cls._tpl_test_zip = cases.kit(cls._tpl_inputs['build']['contracts'], cls._tpl_inputs['candidate']['files'])

    @classmethod
    def tearDownClass(cls):
        cls._tpl_hg1.doCleanups()
        super().tearDownClass()

    def _setup_fresh_hg1(self):
        hg1 = test_hg1.BridgeTests()
        self.addCleanup(hg1.doCleanups)
        hg1.setUp()
        hg1.prepare()
        self.hg1 = hg1
        self.chip = hg1.chip
        self.record = self.chip.ledger/'hg2/current.json'
        self.owner = hg1.ci.load_json(self.chip.ledger/'owner.json')
        self.archive = pack(cases.artifact(self.owner))
        self.inputs = cases.fixture(self.owner)
        self.grant = cases.assignment(self.inputs)
        self.dispatch = Dispatch(self.inputs)
        self.lvs_zip = cases.simulated_evidence(self.inputs['build'])
        self.test_zip = cases.kit(self.inputs['build']['contracts'], self.inputs['candidate']['files'])

    def setUp(self):
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        temp_dir = TemporaryDirectory(prefix='prism-ceremony-test-')
        self.addCleanup(temp_dir.cleanup)
        t = Path(temp_dir.name)
        shutil.copytree(self._tpl_temp/'chip', t/'chip')
        shutil.copytree(self._tpl_temp/'.local', t/'.local')
        self.enterContext(patch.dict(os.environ, HOME=str(t)))
        self.enterContext(patch.object(self._tpl_hg1.ci.intake, 'controller', return_value=os.geteuid()))
        self.enterContext(patch('prism_runtime.doctor.review_preflight'))
        self.enterContext(patch('prism_runtime.release.verify_local'))
        key = test_hg1.test_probe.ProbeTests()
        key.attester = self._tpl_hg1.key.attester
        key.leaf = self._tpl_hg1.key.leaf
        key.trust = self._tpl_hg1.key.trust
        key.key = self._tpl_hg1.key.key
        key.key_id = self._tpl_hg1.key.key_id
        key.options = {}
        hg1 = test_hg1.BridgeTests()
        hg1.bridge = self._tpl_hg1.bridge
        hg1.ci = self._tpl_hg1.ci
        hg1.key = key
        hg1.server = self._tpl_hg1.server
        hg1.send = partial(key.exchange, rp=hg1.bridge.personal.RP)
        ledger = hg1.bridge.personal.directory(t/'chip', 123)
        chip = SimpleNamespace(
            root=t/'chip',
            temp=t,
            repo=self._tpl_hg1.chip.repo,
            ledger=ledger,
            frozen=ledger/'freeze-00000001.json',
        )
        hg1.chip = chip
        self.hg1 = hg1
        self.chip = chip
        self.record = self.chip.ledger/'hg2/current.json'
        self.owner = deepcopy(self._tpl_owner)
        self.archive = self._tpl_archive
        self.inputs = deepcopy(self._tpl_inputs)
        self.grant = deepcopy(self._tpl_grant)
        self.dispatch = Dispatch(self.inputs)
        self.read_controller = hg2_review.hg2_audit.observe
        self.reviewer = self.enterContext(patch.object(hg2_review.hg2_audit, 'observe',
                                                       side_effect=lambda *args: deepcopy(self.inputs['receipts']['review'])))
        self.enterContext(patch.object(hg2_review.hg2_ci.github, '_api', side_effect=lambda path: self.dispatch.get(path)))
        self.source = self.enterContext(patch.object(hg2_review.undine_work, 'review_source',
                                                    return_value=deepcopy(self.inputs['receipts']['write_scope']['source'])))
        self.remote = self.enterContext(patch.object(hg2_review.tt_origin, '_stable',
                                                     return_value=cases.observed(self.inputs['candidate'])))
        self.lvs_zip = self._tpl_lvs_zip
        self.test_zip = self._tpl_test_zip

    def evaluate(self, choice='Ship', *, sign=None, clock=None, prompt=None, refresh=None):
        def ask(card):
            brief = card['brief']
            self.assertEqual(brief['candidate']['repo'], self.chip.repo)
            self.assertEqual('Ship' in card['choices'], brief['can_tapeout'])
            return {'decision': choice, 'reason': 'isolated test', 'card_sha256': digest(card)}

        def authenticate(owner, challenge, issued):
            return (sign or self.hg1.sign)(owner, challenge)
        return hg2_review.ceremony(self.chip.root, 123, engine_root=self.chip.temp, archive=self.archive, test_zip=self.test_zip,
                                    lvs_zip=self.lvs_zip, grant=self.grant, refresh=refresh or (lambda: self.inputs),
                                    ask=prompt or ask,
                                    authenticate=authenticate, clock=clock or (lambda: cases.NOW))

    def check(self, result, *, archive=_DEFAULT, now=cases.NOW, refresh=None, clock=None):
        if archive is _DEFAULT:
            archive = self.archive
        return hg2_review.preflight(self.chip.root, 123, engine_root=self.chip.temp, decision_sha256=result['decision_sha256'],
                                   archive=archive, test_zip=self.test_zip, lvs_zip=self.lvs_zip,
                                   grant=self.grant, refresh=refresh or (lambda: self.inputs),
                                   clock=clock or (lambda: now))

    def test_independent_job_switch_stops_at_all_five_review_boundaries(self):
        def change_at(index):
            self.dispatch = Dispatch(self.inputs)

            def interrupt(a):
                if a.calls.count('') == 3*index + 1:
                    a.measure['id'] += 1

            self.dispatch.interrupt = interrupt

        for index in range(3):
            change_at(index)
            with self.subTest(review=index), self.assertRaisesRegex(ValueError, 'independent HG2 run changed'):
                self.evaluate(prompt=self.fail if index == 0 else None, sign=self.fail if index < 2 else None)
            self.assertFalse(self.record.exists())
        self.dispatch = Dispatch(self.inputs)
        result = self.evaluate()
        self.assertEqual(self.dispatch.calls.count(''), 9)
        saved = self.record.read_bytes()
        for index in range(2):
            change_at(index)
            with self.subTest(preflight=index), self.assertRaisesRegex(ValueError, 'independent HG2 run changed'):
                self.check(result)
            self.assertEqual(self.record.read_bytes(), saved)

    def test_verified_record_selection_through_signature_and_last_check(self):
        from test_hg2_audit import encode, packet, records
        from prism_runtime.documents import file_hashes

        run = self.chip.temp/'sessions'/'11111111-1111-1111-1111-111111111111'/'runs'/'22222222-2222-2222-2222-222222222222'
        audit = self.inputs['receipts']['review']['audit']
        raw = encode(records(self.chip.root, run, packet(self.inputs), audit))
        self.reviewer.side_effect = self.read_controller
        with patch.object(hg2_review.hg2_audit.gate_card, 'controller_uid', return_value=1234), patch.object(
                hg2_review.hg2_audit, '_records', return_value=raw) as reader:
            def select(checksum):
                return hg2_review.select_review(self.chip.root, 123, engine_root=self.chip.temp,
                                                inputs=self.inputs, run=run, records_sha256=checksum)

            with self.assertRaisesRegex(ValueError, 'different selected'):
                select(digest('other run'))
            pointer = self.record.with_name('reviewer.json')
            self.assertFalse(pointer.exists())
            with patch.object(hg2_review.undine_work, 'review_source', side_effect=ValueError('inactive Freeze')):
                with self.assertRaisesRegex(ValueError, 'inactive Freeze'):
                    select(digest(file_hashes(raw)))
            self.assertFalse(pointer.exists())
            row = select(digest(file_hashes(raw)))
            self.assertFalse(self.record.exists())
            self.assertNotIn(b'PASS', pointer.read_bytes())
            self.inputs['receipts']['review'] = row
            projection = hg2.projection(**{k: v for k, v in self.inputs.items() if k != 'live'})
            self.inputs['live']['ci']['result_sha256'] = digest(projection)
            cases.sync_execution(self.inputs)
            self.dispatch = Dispatch(self.inputs)
            reader.reset_mock()
            result = self.evaluate()
            self.assertTrue(self.check(result)['can_ship'])
            self.assertEqual(reader.call_count, 10)
            saved = self.record.read_bytes()
            with self.assertRaisesRegex(ValueError, 'different selected'):
                select(digest('changed'))
            reader.return_value = {**raw, 'journal.json': b'{}'}
            with self.assertRaisesRegex(ValueError, 'different selected'):
                self.check(result)
            reader.return_value = raw
            pointer.with_name('reviewer.pending').write_bytes(b'partial')
            with self.assertRaisesRegex(ValueError, 'incomplete Work review'):
                self.check(result)
            self.assertEqual(self.record.read_bytes(), saved)

    def test_swapped_controller_record_blocks_each_review_and_preflight_read(self):
        actual = self.inputs['receipts']['review']
        changed = deepcopy(actual)
        changed['execution']['run'] = '33333333-3333-3333-3333-333333333333'
        for at in range(3):
            self.reviewer.side_effect = [actual]*at + [changed]
            with self.assertRaisesRegex(ValueError, 'selected Controller run'):
                self.evaluate(prompt=self.fail if at == 0 else None, sign=self.fail if at < 2 else None)
            self.assertFalse(self.record.exists())
        self.reviewer.side_effect = [actual]*3
        decision = self.evaluate()
        saved = self.record.read_bytes()
        for at in range(2):
            self.reviewer.side_effect = [actual]*at + [changed]
            with self.assertRaisesRegex(ValueError, 'selected Controller run'):
                self.check(decision)
            self.assertEqual(self.record.read_bytes(), saved)

    def test_changed_assignment_stops_before_prompt_and_invalidates_preflight(self):
        decision = self.evaluate()
        recorded = self.record.read_bytes()
        # Even a coherent changed API observation cannot appoint a different runner.
        self.inputs['live']['ci']['audit']['runner_id'] += 1
        cases.sync_execution(self.inputs)
        self.dispatch = Dispatch(self.inputs)
        self.dispatch.measure['runner_id'] += 1
        self.assertFalse(hg2.assess(**self.inputs, now=cases.NOW, grant=self.grant)['can_tapeout'])
        self.assertTrue(hg2.assess(**self.inputs, now=cases.NOW, grant=cases.assignment(self.inputs))['can_tapeout'])
        with self.assertRaisesRegex(ValueError, 'different run, attempt or runner'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        with self.assertRaisesRegex(ValueError, 'different run, attempt or runner'):
            self.check(decision)
        self.assertEqual(self.record.read_bytes(), recorded)

    def test_missing_assignment_cannot_attest_ci_or_reuse_a_vote(self):
        decision = self.evaluate()
        self.grant = None
        self.dispatch.calls.clear()
        with self.assertRaisesRegex(ValueError, 'runner assignment'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        with self.assertRaisesRegex(ValueError, 'runner assignment'):
            self.check(decision)
        self.assertFalse(self.dispatch.calls)
        self.inputs['live'].update(ci=None, latest=None)
        self.assertEqual(self.evaluate('Hold')['effect'], 'Hold')

    def test_local_recomputation_cannot_replace_independent_measurement(self):
        # Even locally valid inputs and a freshly recomputed digest cannot change the remote job name.
        checks = self.inputs['receipts']
        checks['archive_replay']['evidence_sha256'] = digest('replaced')
        projection = hg2.projection(**{k: v for k, v in self.inputs.items() if k != 'live'})
        self.inputs['live']['ci']['result_sha256'] = digest(projection)
        cases.sync_execution(self.inputs)
        self.assertTrue(hg2.assess(**self.inputs, now=cases.NOW, grant=cases.assignment(self.inputs))['can_tapeout'])
        with self.assertRaisesRegex(ValueError, 'independent HG2 receipt'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        self.assertFalse(self.record.exists())

    def test_matching_remote_claim_cannot_hide_a_different_local_measurement(self):
        # The original live claim and job still agree with each other, but not with the local evidence.
        self.inputs['receipts']['archive_replay']['evidence_sha256'] = digest('different local replay')
        def hold(card):
            self.assertIn('ci_mismatch', card['brief']['blockers'])
            self.assertNotIn('Ship', card['choices'])
            return {'decision': 'Hold', 'reason': 'stale measurement', 'card_sha256': digest(card)}

        with self.assertRaises(ValueError):
            self.evaluate('Ship', sign=self.fail)
        self.assertFalse(self.record.exists())
        result = self.evaluate(prompt=hold)
        self.assertEqual(result['effect'], 'Hold')
        self.assertFalse(result['can_ship'])
        with self.assertRaises(ValueError):
            self.check(result)

    def test_missing_independent_run_only_allows_nonshipping_review(self):
        self.inputs['live'].update(ci=None, latest=None)
        with self.assertRaises(ValueError):
            self.evaluate(sign=self.fail)
        self.assertEqual(self.evaluate('Hold')['effect'], 'Hold')
        self.assertFalse(self.dispatch.calls)

    def test_matched_ci_cannot_replace_local_history_or_freeze(self):
        for name in dac_source.CHECKS:
            row = self.inputs['receipts'][name]
            row['source']['history_sha256'] = digest('changed history')
            row['evidence_sha256'] = dac_source.evidence(name, row['source'])
        result = hg2.projection(**{k: v for k, v in self.inputs.items() if k != 'live'})
        self.inputs['live']['ci']['result_sha256'] = digest(result)
        with self.assertRaisesRegex(ValueError, 'active checkout'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        self.assertFalse(self.record.exists())

    def test_single_scope_change_at_any_of_five_observations(self):
        # The Lean trace assumes three review and two preflight observations of one identity.
        calls: list[int] = []
        index: int | None
        changed = deepcopy(self.inputs)
        changed['live']['freeze_scope'] = digest('new release')

        def refresh():
            calls.append(len(calls))
            return changed if calls[-1] == index else self.inputs

        for index in range(3):
            calls.clear()
            with self.subTest(review=index), self.assertRaisesRegex(ValueError, 'inactive'):
                self.evaluate(prompt=self.fail if index == 0 else None, sign=self.fail if index < 2 else None,
                              refresh=refresh)
            self.assertEqual(len(calls), index+1)
            self.assertFalse(self.record.exists())
        calls.clear()
        index = None
        result = self.evaluate(refresh=refresh)
        self.assertEqual(len(calls), 3)
        saved = self.record.read_bytes()
        for index in (3, 4):
            del calls[3:]
            with self.subTest(preflight=index), self.assertRaisesRegex(ValueError, 'inactive'):
                self.check(result, refresh=refresh)
            self.assertEqual(len(calls), index+1)
            self.assertEqual(self.record.read_bytes(), saved)
        del calls[3:]
        index = None
        self.assertTrue(self.check(result, refresh=refresh)['can_ship'])
        self.assertEqual(len(calls), 5)

    def test_local_history_rechecked_at_each_signature_and_shipping_boundary(self):
        clean = self.source.return_value
        changed = dict(clean, history_sha256=digest('later'))
        for index in (1, 2):
            self.source.side_effect = [clean]*index + [changed]
            with self.assertRaisesRegex(ValueError, 'active checkout'):
                self.evaluate(sign=self.fail if index == 1 else None)
            self.assertFalse(self.record.exists())
        self.source.side_effect = None
        result = self.evaluate()
        for index in (0, 1):
            self.source.side_effect = [clean]*index + [changed]
            with self.assertRaisesRegex(ValueError, 'active checkout'):
                self.check(result)

    def test_rehashed_zip_with_wrong_members_stops_before_prompt_and_signature(self):
        originals = cases.artifact(self.owner)
        for key in (*originals, 'extra-file', 'missing-file', 'plain-text', 'no-archive'):
            with self.subTest(key=key):
                data = dict(originals)
                if key == 'missing-file':
                    del data['docs/info.md']
                elif key == 'tt_submission/pdk.json':
                    data[key] = canonical({'PDK': 'other'})
                elif key == 'tt_submission/commit_id.json':
                    data[key] = canonical({'repo': 'https://github.com/test/other'})
                else:
                    data[key] = b'unreviewed bytes'
                self.archive = b'not a ZIP' if key == 'plain-text' else pack(data)
                # Even if the outer SHA and synthetic CI match, the member inventory still has to agree.
                candidate = self.inputs['candidate']
                candidate['files']['archive'] = sha256(self.archive).hexdigest()
                if key == 'no-archive':
                    self.archive = None
                cases.refresh_checks(self.inputs['receipts'], candidate, self.inputs['build'])
                cases.bind_audit(self.inputs['receipts'], candidate, self.inputs['build'], self.inputs['tile'])
                projected = hg2.projection(**{k: v for k, v in self.inputs.items() if k != 'live'})
                self.inputs['live']['ci']['result_sha256'] = digest(projected)
                cases.sync_execution(self.inputs)
                self.assertTrue(hg2.assess(**self.inputs, now=cases.NOW, grant=cases.assignment(self.inputs))['can_tapeout'])
                with self.assertRaises(ValueError):
                    self.evaluate(prompt=self.fail, sign=self.fail)
                self.assertFalse(self.record.exists())

    def originals(self):
        originals = self.chip.temp/'trusted-bundle'
        pin = hg2.subject(self.inputs['candidate'], self.inputs['build'])
        notes = {'subject_sha256': pin, 'selected': '隔離試験の採用理由', 'alternatives': ['試験用却下案']}
        publish(originals, {'authorization.json': canonical(self.grant), 'rationale.json': canonical(notes), 'test.zip': self.test_zip,
                            'submission.zip': self.archive, 'independent-lvs.zip': self.lvs_zip})
        return originals

    def test_protected_inputs_remain_identical(self):
        folder = self.originals()
        root = self.chip.root
        for name in hg2_originals.FILES:
            f = folder/name
            original = f.read_bytes()
            active = hg2_originals.bind(root, folder, lambda: self.inputs)
            f.write_bytes(original+b'x')
            with self.assertRaisesRegex(ValueError, 'originals changed'):
                active['refresh']()
            f.write_bytes(original)
            f.chmod(0o666)
            with self.assertRaises(ValueError):
                hg2_originals.bind(root, folder, lambda: self.inputs)
            f.chmod(0o600)
        with self.assertRaises(ValueError):
            hg2_originals.bind(root, root, lambda: self.inputs)
        folder.chmod(0o755)
        with self.assertRaises(ValueError):
            hg2_originals.bind(root, folder, lambda: self.inputs)

    def test_protected_preflight_binds_operation_release_and_exact_decision(self):
        originals = self.originals()
        self.enterContext(patch.object(hg2_review, 'time', return_value=cases.NOW))
        from test_hg2_display import trial_pin
        pin = trial_pin()
        args = dict(engine_root=self.chip.temp, originals=originals, refresh=lambda: self.inputs)
        gate = hg2_link.Gatekeeper(self.hg1.server, BytesIO(), BytesIO())
        with self.assertRaises(ValueError):
            hg2_session.serve(pin, self.chip.root, handler=gate, **args)
        self.assertFalse(self.record.exists())
        with patch.object(gate, 'ask', side_effect=lambda card: dict(
                decision='Ship', reason='', card_sha256=digest(card))), patch.object(
                gate, 'authenticate', side_effect=lambda owner, challenge, when: self.hg1.sign(owner, challenge)):
            gate.incoming = BytesIO()
            hg2_link.write(gate.incoming, 'hg2-open', binding=hg2_session.binding(pin))
            gate.incoming.seek(0)
            result = hg2_session.serve(pin, self.chip.root, handler=gate, **args)
        decision = result['decision_sha256']
        self.assertFalse(result['can_ship'])

        def check(target, selected, status=0):
            peer = SimpleNamespace(stdout=BytesIO(), stdin=BytesIO(), wait=lambda timeout: status)
            handler = hg2_link.Gatekeeper(self.hg1.server, peer.stdin, peer.stdout)
            hg2_link.write(peer.stdin, 'hg2-open', binding=hg2_session.binding(target, selected))
            peer.stdin.seek(0)
            hg2_session.serve(target, self.chip.root, handler=handler, decision=selected, **args)
            peer.stdout.seek(0)
            hg2_session.connect(peer, pin, decision)
            return hg2_session.checked(peer, pin, decision)

        self.assertTrue(check(pin, decision)['can_ship'])
        assignment = originals/'authorization.json'
        initial = assignment.read_bytes()
        stored = self.record.read_bytes()
        for change in (canonical(dict(self.grant, runner_id=175)), initial+b' ', b'null',
                       canonical(dict(self.grant, attempt=True)), canonical(dict(self.grant, extra='Pass'))):
            assignment.write_bytes(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                check(pin, decision)
            self.assertEqual(self.record.read_bytes(), stored)
        assignment.write_bytes(initial)
        self.assertTrue(check(pin, decision)['can_ship'])
        with self.assertRaisesRegex(ValueError, 'unconfirmed'):
            check(pin, decision, 1)
        with self.assertRaisesRegex(ValueError, 'different or malformed'):
            check(pin, digest('other'))
        with self.assertRaisesRegex(ValueError, 'different pinned'):
            check(dict(pin, engine_sha='a'*40), decision)

    def test_real_duplex_review_and_assertion(self):
        folder = self.originals()
        self.enterContext(patch.object(hg2_review, 'time', return_value=cases.NOW))
        args = dict(engine_root=self.chip.temp, originals=folder, refresh=lambda: self.inputs)

        def check(result):
            return hg2_link.preflight(self.chip.root, 123, decision_sha256=result['decision_sha256'], **args)

        # The trusted peer is the only side that sees the credential or writes a decision.
        def trial(choice):
            left, right = socket.socketpair()
            left.settimeout(12)
            right.settimeout(12)
            with left, right, left.makefile('rwb') as gate, right.makefile('rwb') as ui:
                handler = hg2_link.Gatekeeper(self.hg1.server, gate, gate)

                def server():
                    return handler.record(self.chip.root, 123, **args)

                def choose(card):
                    self.assertIn(choice, card['choices'])
                    self.assertEqual(card['brief']['rationale']['selected'], '隔離試験の採用理由')
                    self.assertNotIn(self.owner['credential'].encode(), canonical(card))
                    self.assertNotIn(self.owner['user_id'].encode(), canonical(card))
                    return {'decision': choice, 'reason': '実験用の裁定'}

                def device(options):
                    return self.hg1.send('authenticate', SimpleNamespace(public_key=options))

                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(server)
                    try:
                        selected, pin = hg2_link.interact(ui, ui, self.chip.repo, 123, choose, device)
                    finally:
                        right.shutdown(socket.SHUT_RDWR)
                    result = pending.result()
                self.assertEqual((selected, pin), (choice, result['decision_sha256']))
                self.assertFalse(result['can_ship'])
                return result

        approved = trial('Ship')
        self.assertTrue(check(approved)['can_ship'])
        path = folder/'rationale.json'
        saved = path.read_bytes()
        path.write_bytes(saved.replace('試験用却下案'.encode(), b'different'))
        with self.assertRaisesRegex(ValueError, 'no longer covers'):
            check(approved)
        path.write_bytes(saved)
        for choice in ('Hold', 'NextEpoch', 'Reject'):
            recorded = trial(choice)
            with self.assertRaises(ValueError):
                check(recorded)
        cases.pivot(self.inputs)
        self.assertEqual(trial('EarlyPivot')['effect'], 'NextEpoch')

    def test_review_pipe_stops_before_any_device_on_a_different_request(self):
        card = hg2.presentation(self.owner, hg2.assess(**self.inputs, now=cases.NOW, grant=cases.assignment(self.inputs)), digest('nonce'), cases.NOW)
        answer = {'decision': 'Ship', 'reason': '', 'card_sha256': digest(card)}
        expected = hg2.card_challenge(card, cases.NOW, answer)
        self.hg1.sign(self.owner, expected)
        good = self.hg1.key.options['authenticate']
        self.assertNotIn('extensions', good)

        def invoke(options, choose, *, repo_id=123, issued=cases.NOW):
            wire = BytesIO()
            hg2_link.write(wire, 'hg2-review', card=card)
            hg2_link.write(wire, 'hg2-authenticate', options=options, issued_at=issued)
            wire.seek(0)
            hg2_link.interact(wire, BytesIO(), self.chip.repo, repo_id, choose, self.fail)

        def ship(_):
            return {'decision': 'Ship', 'reason': ''}

        change: dict
        for change in ({'challenge': 'YWJj'}, {'rpId': 'other.invalid'}, {'userVerification': 'preferred'},
                       {'extensions': {'extra': True}}, {'hints': []}, {'allowCredentials': []},
                       {'allowCredentials': good['allowCredentials']*2}, {'unexpected': 1}):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                invoke(good | change, ship)
        with self.assertRaisesRegex(ValueError, 'authentication'):
            invoke(good, lambda _: {'decision': 'Hold', 'reason': ''})
        with self.assertRaisesRegex(ValueError, 'authentication'):
            invoke(good, ship, issued=cases.NOW+1)
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            invoke(good, lambda _: None)
        with self.assertRaisesRegex(ValueError, 'repository'):
            invoke(good, self.fail, repo_id=124)
        self.assertFalse(self.record.exists())

    def test_inconsistent_record_cannot_be_displayed_as_completed(self):
        card = hg2.presentation(self.owner, hg2.assess(**self.inputs, now=cases.NOW, grant=cases.assignment(self.inputs)), digest('card'), cases.NOW)
        choice = {'decision': 'Hold', 'reason': 'review'}
        answer = dict(choice, card_sha256=digest(card))
        expected = hg2.card_challenge(card, cases.NOW, answer)
        self.hg1.sign(self.owner, expected)
        options = self.hg1.key.options['authenticate']
        for bad in ({'decision': 'Ship'}, {'card_sha256': digest('different')}, {'brief_sha256': digest('other')},
                    {'can_ship': True}, {'can_ship': 0}, {'decision_sha256': 'invalid'}, {'schema': 'other'}):
            wire = BytesIO()
            hg2_link.write(wire, 'hg2-review', card=card)
            hg2_link.write(wire, 'hg2-authenticate', options=options, issued_at=cases.NOW)
            result = {'schema': 'prism.hg2-evaluation/v2', 'decision': 'Hold', 'can_ship': False,
                      'brief_sha256': digest(card['brief']), 'card_sha256': digest(card),
                      'decision_sha256': digest('record')}
            hg2_link.write(wire, 'hg2-recorded', result=result | bad)
            wire.seek(0)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hg2_link.interact(wire, BytesIO(), self.chip.repo, 123, lambda _: choice,
                                  lambda opts: self.hg1.send('authenticate', SimpleNamespace(public_key=opts)))
        self.assertFalse(self.record.exists())

    def test_lvs_requires_the_immutable_verified_bytes_at_every_review(self):
        decision = self.evaluate()
        original = self.lvs_zip
        for bad in (None, bytearray(original), original+b' ', cases.simulated_evidence(self.inputs['build'], 2)):
            self.lvs_zip = bad
            with self.assertRaises(ValueError):
                self.evaluate(prompt=self.fail, sign=self.fail)
            with self.assertRaises(ValueError):
                self.check(decision)
        self.lvs_zip = original
        row = self.inputs['receipts']['independent_lvs']
        row['lvs']['core_sha256'] = digest('foreign core')
        row['evidence_sha256'] = digest(row['lvs'])
        projection = hg2.projection(**{k: v for k, v in self.inputs.items() if k != 'live'})
        self.inputs['live']['ci']['result_sha256'] = digest(projection)
        with self.assertRaisesRegex(ValueError, 'LVS ZIP'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        with self.assertRaisesRegex(ValueError, 'LVS ZIP'):
            self.check(decision)

    def test_consistent_replacement_of_extraction_in_both_checks_still_needs_the_real_lvs_bytes(self):
        decision = self.evaluate()
        receipts = self.inputs['receipts']
        for name in ('DRC', 'antenna'):
            row = receipts[name]
            row['mask']['extract_sha256'] = digest('foreign')
            row['evidence_sha256'] = digest({'check': name, 'mask': row['mask']})
        lvs = receipts['independent_lvs']
        lvs['lvs']['extract_sha256'] = digest('foreign')
        lvs['evidence_sha256'] = digest(lvs['lvs'])
        projected = hg2.projection(**{k: v for k, v in self.inputs.items() if k != 'live'})
        self.inputs['live']['ci']['result_sha256'] = digest(projected)
        with self.assertRaisesRegex(ValueError, 'LVS ZIP'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        with self.assertRaisesRegex(ValueError, 'LVS ZIP'):
            self.check(decision)

    def test_no_lvs_proof_can_only_stop(self):
        del self.inputs['receipts']['independent_lvs']
        with self.assertRaisesRegex(ValueError, 'unexpected LVS ZIP'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        self.lvs_zip = None
        self.assertEqual(self.evaluate('Hold')['effect'], 'Hold')
        with self.assertRaises(ValueError):
            self.evaluate(sign=self.fail)

    def test_immutable_test_zip_required_before_display_and_release(self):
        decision = self.evaluate()
        checked = self.check(decision)
        original = self.test_zip
        self.assertEqual(checked['test_sha256'], sha256(original).hexdigest())
        for bad in (None, b'', bytearray(original), original+b' ', self.archive):
            self.test_zip = bad
            with self.assertRaises(ValueError):
                self.evaluate(prompt=self.fail, sign=self.fail)
            with self.assertRaises(ValueError):
                self.check(decision)
        candidate = self.inputs['candidate']
        self.test_zip = original+b' '
        candidate['files']['test'] = sha256(self.test_zip).hexdigest()
        cases.refresh_checks(self.inputs['receipts'], candidate, self.inputs['build'])
        cases.bind_audit(self.inputs['receipts'], candidate, self.inputs['build'], self.inputs['tile'])
        projection = hg2.projection(**{k: v for k, v in self.inputs.items() if k != 'live'})
        self.inputs['live']['ci']['result_sha256'] = digest(projection)
        cases.sync_execution(self.inputs)
        self.assertTrue(hg2.assess(**self.inputs, now=cases.NOW, grant=cases.assignment(self.inputs))['can_tapeout'])
        with self.assertRaisesRegex(ValueError, 'test ZIP'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        with self.assertRaisesRegex(ValueError, 'test ZIP'):
            self.check(decision)
        self.assertEqual(digest(self.hg1.ci.load_json(self.record)), decision['decision_sha256'])

    def test_no_test_receipt_or_kit_can_only_stop(self):
        del self.inputs['receipts']['test']
        self.test_zip = None
        with self.assertRaises(ValueError):
            self.evaluate(sign=self.fail)
        self.assertEqual(self.evaluate('Hold')['effect'], 'Hold')

    def test_incomplete_replay_allows_a_hold_with_no_shipping_option(self):
        del self.inputs['receipts']['archive_replay']
        self.archive = None
        with self.assertRaisesRegex(ValueError, 'archive bytes'):
            self.evaluate('Hold', prompt=self.fail, sign=self.fail)
        del self.inputs['receipts']['precheck']
        with self.assertRaisesRegex(ValueError, 'archive bytes'):
            self.evaluate('Hold', prompt=self.fail, sign=self.fail)
        del self.inputs['receipts']['custom_gds']
        with self.assertRaises(ValueError):
            self.evaluate(sign=self.fail)
        self.assertEqual(self.evaluate('Hold')['effect'], 'Hold')

    def test_rebound_archive_and_manifest_still_require_installed_interface_and_docs(self):
        original = cases.artifact(self.owner)
        for key in ('info', 'docs', 'verilog'):
            with self.subTest(key=key):
                self.inputs = cases.fixture(self.owner)
                self.grant = cases.assignment(self.inputs)
                candidate = self.inputs['candidate']
                path = cases.submission_paths(cases.TOP)[key]
                modified = original[path]+b' '
                self.archive = pack(original | {path: modified})
                candidate['files'][key] = sha256(modified).hexdigest()
                candidate['files']['archive'] = sha256(self.archive).hexdigest()
                with self.assertRaisesRegex(ValueError, 'protected DAC interface'):
                    self.evaluate(prompt=self.fail, sign=self.fail)
                self.remote.assert_not_called()
                self.assertFalse(self.record.exists())

    def test_rehashed_missing_check_on_either_stream_stops_before_display(self):
        row = self.inputs['receipts']['precheck']
        for stream in row['inspection']['streams'].values():
            last = stream['checks'].pop()
            row['evidence_sha256'] = digest(row['inspection'])
            with self.assertRaisesRegex(ValueError, 'Tiny Tapeout check'):
                self.evaluate(prompt=self.fail, sign=self.fail)
            stream['checks'].append(last)

    def test_changed_remote_origin_stops_before_each_sensitive_operation(self):
        stable = self.remote.return_value
        changed = dict(stable, artifact_id=888)
        for index in (0, 1, 2):
            self.remote.side_effect = [stable]*index + [changed]
            with self.assertRaisesRegex(ValueError, 'origin changed'):
                self.evaluate(sign=self.fail if index < 2 else None, prompt=self.fail if not index else None)
            self.assertFalse(self.record.exists())
        self.remote.side_effect = None
        result = self.evaluate()
        for index in (0, 1):
            self.remote.side_effect = [stable]*index + [changed]
            with self.assertRaisesRegex(ValueError, 'origin changed'):
                self.check(result)
        self.assertEqual(digest(self.hg1.ci.load_json(self.record)), result['decision_sha256'])

    def test_unavailable_or_unfrozen_target_cannot_supply_a_verified_origin(self):
        with patch.dict(self.inputs['live'], owner_sha256=digest('unrelated owner')):
            with self.assertRaisesRegex(ValueError, 'Strict registration'):
                self.evaluate(prompt=self.fail, sign=self.fail)
        self.remote.assert_not_called()
        self.inputs['live']['freeze_scope'] = digest('different release')
        with self.assertRaisesRegex(ValueError, 'inactive'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        self.remote.assert_not_called()
        self.inputs['live']['freeze_scope'] = hg2.freeze_scope(self.inputs['candidate'], self.inputs['build'])
        self.remote.side_effect = ValueError('GitHub unavailable')
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        self.assertFalse(self.record.exists())

    def test_verified_archive_origin_is_separate_from_independent_gate_run(self):
        self.assertEqual(self.inputs['candidate']['artifact_run'], 41)
        self.assertEqual(self.inputs['live']['ci']['run'], 42)
        result = self.evaluate()
        self.assertTrue(self.check(result)['can_ship'])
        self.inputs['candidate']['artifact_run'] = 42
        with self.assertRaisesRegex(ValueError, 'origin'):
            self.check(result)
        with self.assertRaisesRegex(ValueError, 'origin'):
            self.evaluate(prompt=self.fail, sign=self.fail)

    def test_reusing_the_generation_run_blocks_signing_and_fresh_release(self):
        result = self.evaluate()
        live = self.inputs['live']
        for attempt in (1, 2):
            live['ci'].update(run=self.inputs['candidate']['artifact_run'], attempt=attempt)
            live['latest'] = [live['ci']['run'], attempt]
            with self.assertRaises(ValueError):
                self.evaluate(sign=self.fail)
            with self.assertRaises(ValueError):
                self.check(result)
            self.assertEqual(digest(self.hg1.ci.load_json(self.record)), result['decision_sha256'])

    def test_last_check_uses_current_verified_decision_and_the_actual_bytes(self):
        with self.assertRaises(ValueError):
            self.check({'decision_sha256': '1'*64})
        first = self.evaluate()
        self.assertFalse(first['can_ship'])
        self.assertNotIn('assertion', first)
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.record.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn('can_ship', self.hg1.ci.load_json(self.record))
        for wrong in (None, b'', bytearray(self.archive), self.archive[:-1], self.archive+b'x'):
            with self.assertRaises(ValueError):
                self.check(first, archive=wrong)
        checked = self.check(first, now=cases.NOW+99)
        self.assertTrue(checked['can_ship'])
        self.assertEqual(checked['archive_sha256'], self.inputs['candidate']['files']['archive'])
        self.assertEqual(checked['lvs_sha256'], sha256(self.lvs_zip).hexdigest())
        self.assertNotIn('assertion', checked)
        with self.assertRaises(ValueError):
            self.check(first, now=cases.NOW+100)
        second = self.evaluate()
        with self.assertRaises(ValueError):
            self.check(first)
        self.assertTrue(self.check(second)['can_ship'])
        for decision in ('Reject', 'NextEpoch', 'Hold'):
            old = self.evaluate()
            latest = self.evaluate(decision)
            for invalid in (old, latest):
                with self.assertRaises(ValueError):
                    self.check(invalid)

    def test_record_hash_cannot_replace_device_verification(self):
        signed = self.evaluate('Hold')
        original = self.hg1.ci.load_json(self.record)
        for key, change in (
            ('answer', {'decision': 'Ship'}), ('answer', {'reason': 'other'}),
            ('request', {'issued_at': cases.NOW+1}),
            ('assertion', {'rawId': 'altered'}),
        ):
            with self.subTest(key=key, change=change):
                forged = deepcopy(original)
                forged[key].update(change)
                self.record.write_bytes(canonical(forged))
                with self.assertRaisesRegex(ValueError, 'WebAuthn'):
                    self.check(dict(signed, decision_sha256=digest(forged)))
        for key, change in (('request', {'nonce': '2'*64}), ('request', {'displayed_at': cases.NOW-1}),
                            ('answer', {'card_sha256': digest('forged')})):
            forged = deepcopy(original)
            forged[key].update(change)
            self.record.write_bytes(canonical(forged))
            with self.assertRaisesRegex(ValueError, 'different review'):
                self.check(dict(signed, decision_sha256=digest(forged)))
        self.record.write_bytes(canonical(dict(original, can_ship=True)))
        with self.assertRaises(ValueError):
            self.check(signed)
        self.record.write_bytes(canonical(original)+b'\n')
        with self.assertRaises(ValueError):
            self.check(signed)

    def test_replacement_interruption_blocks_the_prior_vote_until_a_new_ceremony(self):
        old = self.evaluate()
        with patch.object(hg2_review.os, 'replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.evaluate('Hold')
        self.assertTrue((self.record.parent/'pending.json').exists())
        with self.assertRaisesRegex(ValueError, 'complete private'):
            self.check(old)
        new = self.evaluate()
        self.assertTrue(self.check(new)['can_ship'])
        with self.assertRaises(ValueError):
            self.check(old)
        self.record.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'complete private'):
            self.check(new)
        self.record.chmod(0o600)
        moved = self.record.with_name('copy')
        self.record.rename(moved)
        self.record.symlink_to(moved)
        with self.assertRaisesRegex(ValueError, 'link'):
            self.check(new)
        with self.assertRaisesRegex(ValueError, 'link'):
            self.evaluate()
        self.assertTrue(self.record.is_symlink())

    def test_stale_or_mutated_display_cannot_reach_the_key(self):
        replies = []

        def capture(card):
            self.assertNotIn('credential', card)
            self.assertNotIn('user_id', card)
            self.assertEqual(card['fingerprint'], self.owner['fingerprint'])
            replies.append({'decision': 'Hold', 'reason': 'test', 'card_sha256': digest(card)})
            return replies[-1]

        result = self.evaluate(prompt=capture)
        self.assertEqual(result['card_sha256'], replies[0]['card_sha256'])
        with self.assertRaisesRegex(ValueError, 'different review'):
            self.evaluate(prompt=lambda card: replies[0], sign=self.fail)

        def tamper(card):
            card['brief']['candidate']['files']['gds'] = digest('other')
            return capture(card)

        with self.assertRaisesRegex(ValueError, 'different review'):
            self.evaluate(prompt=tamper, sign=self.fail)
        self.assertEqual(digest(self.hg1.ci.load_json(self.record)), result['decision_sha256'])

    def test_preflight_refreshes_twice_and_cannot_mix_eligible_snapshots(self):
        result = self.evaluate()
        for mutate in ('latest', 'owner', 'target', 'freeze', 'ci', 'receipt'):
            new = deepcopy(self.inputs)
            live = new['live']
            if mutate == 'latest':
                live['latest'] = [43, 1]
                live['ci']['run'] = 43
            elif mutate == 'target':
                live['target']['slot_sha256'] = digest('other')
            elif mutate == 'owner':
                live['owner_sha256'] = digest('other')
            elif mutate == 'freeze':
                live['freeze_sha256'] = None
            elif mutate == 'ci':
                live['ci'] = None
            else:
                del new['receipts']['density']
            for before in (new, self.inputs):
                with self.subTest(mutate=mutate, start_changed=before is new), self.assertRaises(ValueError):
                    values = iter([before, new])
                    self.check(result, refresh=lambda: next(values))
        for offset in ((0, 100), (15, 10)):
            times = iter(cases.NOW+t for t in offset)
            with self.assertRaises(ValueError):
                self.check(result, clock=lambda: next(times))
        later = self.evaluate(clock=lambda: cases.NOW+10)
        with self.assertRaises(ValueError):
            self.check(later, now=cases.NOW+9)
        self.assertTrue(self.check(later, now=cases.NOW+10)['can_ship'])

    def test_preflight_detects_changed_record_during_recheck(self):
        result = self.evaluate()
        count = 0

        def refresh():
            nonlocal count
            count += 1
            if count == 2:
                self.record.write_bytes(b'{}')
            return self.inputs

        with self.assertRaises(ValueError):
            self.check(result, refresh=refresh)
        self.assertEqual(count, 2)

    def test_disconnect_or_refusal_never_replaces_a_verified_hold(self):
        held = self.evaluate('Hold')
        saved = self.record.read_bytes()

        def disconnect(*_):
            raise BrokenPipeError('closed test pipe')

        def refuse(*_):
            raise PermissionError('test authenticator declined')

        for prompt, sign in ((disconnect, self.fail), (None, disconnect), (None, refuse)):
            with self.subTest(prompt=prompt, sign=sign), self.assertRaises((BrokenPipeError, PermissionError)):
                self.evaluate(prompt=prompt, sign=sign)
            self.assertEqual(self.record.read_bytes(), saved)
            self.assertFalse(self.record.with_name('pending.json').exists())
        with self.assertRaises(ValueError):
            self.check(held)

    def test_remote_timeout_at_each_review_boundary_never_grants_release(self):
        def outage(index):
            self.dispatch = Dispatch(self.inputs)

            def interrupt(dispatch):
                if dispatch.calls.count('') == 3*index+1:
                    raise TimeoutError('test API timed out')

            self.dispatch.interrupt = interrupt

        for index in range(3):
            outage(index)
            with self.subTest(review=index), self.assertRaises(TimeoutError):
                self.evaluate(prompt=self.fail if index == 0 else None, sign=self.fail if index < 2 else None)
            self.assertFalse(self.record.exists())
            self.assertFalse(self.record.with_name('pending.json').exists())
        self.dispatch = Dispatch(self.inputs)
        recorded = self.evaluate()
        saved = self.record.read_bytes()
        for index in range(2):
            outage(index)
            with self.subTest(preflight=index), self.assertRaises(TimeoutError):
                self.check(recorded)
            self.assertEqual(self.record.read_bytes(), saved)

    def test_unrelated_pivot_evidence_never_reaches_prompt_or_credential(self):
        cases.pivot(self.inputs)
        self.inputs['live']['infeasible']['evidence_sha256'] = digest('unrelated')
        with self.assertRaisesRegex(ValueError, 'unbound Early Pivot'):
            self.evaluate('EarlyPivot', prompt=self.fail, sign=self.fail)
        self.assertFalse(self.record.exists())

    def test_effects_and_no_hg1_ledger_mutation(self):
        before = {p.name: p.read_bytes() for p in self.chip.ledger.iterdir() if p.is_file()}
        for decision in ('Ship', 'Reject', 'Hold', 'NextEpoch'):
            result = self.evaluate(decision)
            self.assertEqual(result['effect'], decision)
            self.assertFalse(result['can_ship'])
        with self.assertRaises(ValueError):
            self.evaluate('EarlyPivot', sign=self.fail)
        cases.pivot(self.inputs)
        result = self.evaluate('EarlyPivot')
        self.assertEqual(result['effect'], 'NextEpoch')
        self.assertFalse(result['can_ship'])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.chip.ledger.iterdir() if p.is_file()})
        self.assertFalse(self.chip.frozen.exists())

    def test_reference_and_unavailable_never_request_a_shipping_signature(self):
        self.inputs = cases.fixture(self.owner, reference=True)
        self.grant = cases.assignment(self.inputs)
        self.dispatch = Dispatch(self.inputs)
        self.source.return_value = deepcopy(self.inputs['receipts']['write_scope']['source'])
        with self.assertRaisesRegex(ValueError, 'test ZIP'):
            self.evaluate(prompt=self.fail, sign=self.fail)
        self.test_zip = cases.kit(self.inputs['build']['contracts'], self.inputs['candidate']['files'])
        with self.assertRaises(ValueError):
            self.evaluate(sign=self.fail)
        self.assertEqual(self.evaluate('Hold')['effect'], 'Hold')
        self.inputs['live']['freeze_sha256'] = None
        with self.assertRaises(ValueError):
            self.evaluate(prompt=self.fail, sign=self.fail)

    def test_hg1_assertion_and_previous_request_are_not_hg2(self):
        self._setup_fresh_hg1()
        self.hg1.confirm()
        hg1 = self.hg1.ci.load_json(self.hg1.event)['response']
        old = hg1['assertion']
        with self.assertRaisesRegex(ValueError, 'WebAuthn assertion'):
            self.evaluate(sign=lambda *_: old)
        cache = []

        def sign(*args):
            cache.append(self.hg1.sign(*args))
            return cache[0]

        self.assertTrue(self.check(self.evaluate(sign=sign))['can_ship'])
        with self.assertRaisesRegex(ValueError, 'WebAuthn assertion'):
            webauthn.verify(self.owner, dict(hg1, assertion=cache[0]))
        with self.assertRaisesRegex(ValueError, 'WebAuthn assertion'):
            self.evaluate(sign=lambda *_: cache[0])

    def test_changed_inputs_while_reading_do_not_even_reach_the_key(self):
        clean = deepcopy(self.inputs)
        for mode in ('bench', 'both', 'limits', 'ci', 'density', 'rerun'):
            self.inputs = deepcopy(clean)

            def change(card):
                brief, choices = card['brief'], card['choices']
                self.assertIn('Ship', choices)
                self.assertEqual(brief['nodes']['I_dac']['status'], 'Valid')
                if mode in ('bench', 'both'):
                    self.inputs['tile']['observations'][0]['tb_sha256'] = digest('other')
                    if mode == 'both':
                        self.inputs['build']['tile_benches'][0]['tb_sha256'] = digest('other')
                elif mode == 'limits':
                    self.inputs['build']['contracts']['limits']['max_path_na'] += 1
                elif mode == 'density':
                    del self.inputs['receipts']['density']
                elif mode == 'rerun':
                    self.inputs['live']['latest'] = [43, 1]
                    self.inputs['live']['ci']['run'] = 43
                else:
                    self.inputs['live']['ci']['conclusion'] = 'cancelled'
                return {'decision': 'Ship', 'reason': '', 'card_sha256': digest(card)}

            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.evaluate(prompt=change, sign=self.fail)
            self.assertFalse(self.record.exists())

    def test_heading_to_signature_and_return_are_both_time_checked(self):
        for offsets in ((0, 2, 1), (0, 1, 100)):
            dates = iter(cases.NOW+d for d in offsets)
            with self.assertRaises(ValueError):
                self.evaluate(clock=lambda: next(dates))
            self.assertFalse(self.record.exists())
        dates = iter(cases.NOW+d for d in (0, 2, 3))
        result = self.evaluate(clock=lambda: next(dates))
        self.assertEqual(self.hg1.ci.load_json(self.record)['request']['issued_at'], cases.NOW+2)
        with self.assertRaises(ValueError):
            self.check(result, now=cases.NOW+1)
        self.assertTrue(self.check(result, now=cases.NOW+3)['can_ship'])

    def test_revalidation_during_signature(self):
        def switch(*args):
            signature = self.hg1.sign(*args)
            self.inputs['live']['latest'] = [42, 2]
            return signature
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.evaluate(sign=switch)
        self.inputs = cases.fixture(self.owner)
        self.grant = cases.assignment(self.inputs)
        times = iter([cases.NOW, cases.NOW+100])
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.evaluate(clock=lambda: next(times))

    def test_reversed_clock_inside_the_open_window_stops_the_ceremony(self):
        times = iter([cases.NOW+2, cases.NOW+1])
        with self.assertRaisesRegex(ValueError, 'clock moved backwards'):
            self.evaluate(clock=lambda: next(times))

    def test_swap_to_a_second_eligible_candidate(self):
        def switch(*args):
            signature = self.hg1.sign(*args)
            self.inputs['live']['latest'] = [43, 1]
            self.inputs['live']['ci']['run'] = 43
            cases.sync_execution(self.inputs)
            self.dispatch = Dispatch(self.inputs)
            self.grant.update(cases.assignment(self.inputs))
            return signature
        with self.assertRaisesRegex(ValueError, 'authorized run or attempt'):
            self.evaluate(sign=switch)
        self.assertFalse(self.record.exists())
        self.assertTrue(self.check(self.evaluate())['can_ship'])

    def test_invalid_assertions(self):
        for fault in ('challenge', 'origin', 'cross', 'rp', 'up', 'uv', 'id', 'backup', 'signature', 'key', 'user'):
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                sign = partial(self.hg1.bridge.authenticate, self.hg1.server, send=partial(self.hg1.send, fault=fault))
                self.evaluate(sign=sign)


class FrozenReleaseTests(unittest.TestCase):
    def prepare_frozen(self, message='scoped test design'):
        case, bridge, owner, anchor = self.freeze()
        from prism_core.dac_work import DESIGN
        design = bridge.chip.root/DESIGN
        design.write_bytes(canonical(case['tile']['scope']['design']))
        head = bridge.ci.commit(bridge.chip.root, message)
        args, source, dispatch = self.bind_release(case, bridge, owner, head)
        return bridge, owner, args, source, dispatch, anchor

    def freeze(self):
        # Real Git and both signature verifiers. Only the installed profile, device, EDA and services are fixtures.
        from test_undine_work import install_release
        case, _ = install_release(self)
        bridge = test_hg1.BridgeTests()
        self.addCleanup(bridge.doCleanups)
        bridge.setUp()
        bridge.prepare()
        chip = bridge.chip
        self.assertEqual(bridge.confirm()['status'], 'approved_pending_merge')
        chip.manual_merge()
        self.assertTrue(chip.query(activate=True)['g1_frozen'])
        anchor = chip.frozen.read_bytes()
        owner = bridge.ci.load_json(chip.ledger/'owner.json')
        return case, bridge, owner, anchor

    def bind_release(self, case, bridge, owner, head):
        chip = bridge.chip
        candidate, build, tile, rows, live = (case[k] for k in ('candidate', 'build', 'tile', 'receipts', 'live'))
        status = bridge.work_status(0)
        source = status['source_audit']
        tile['scope']['contract_sha256'] = digest(build['contracts'])
        candidate.update(head=head, engine_sha=bridge.ci.ENGINE, ci_sha=bridge.ci.PIN, tile_sha256=digest(tile['scope']),
                         freeze_sha256=status['freeze_sha256'])
        for point in tile['observations']:
            point['source_sha256'] = candidate['tile_sha256']
        kit = cases.kit(build['contracts'], candidate['files'])
        candidate['files']['test'] = sha256(kit).hexdigest()
        cases.refresh_checks(rows, candidate, build)
        for key in dac_source.CHECKS:
            rows[key].update(source=source, evidence_sha256=dac_source.evidence(key, source))
        cases.bind_audit(rows, candidate, build, tile)
        live.update(head=head, owner_sha256=digest(owner), freeze_sha256=status['freeze_sha256'],
                    freeze_scope=hg2.freeze_scope(candidate, build))
        live['ci'].update(head=head, ci_sha=bridge.ci.PIN, result_sha256=digest(hg2.projection(candidate, build, tile, rows)))
        cases.sync_execution(case)
        dispatch = Dispatch(case)
        self.enterContext(patch.object(hg2_review.hg2_ci.github, '_api', side_effect=dispatch.get))
        self.enterContext(patch.object(hg2_review.hg2_audit, 'observe', return_value=rows['review']))
        self.enterContext(patch.object(hg2_review.tt_origin, '_stable', return_value=cases.observed(candidate)))
        args = dict(engine_root=chip.temp, archive=pack(cases.artifact(owner)), test_zip=kit,
                    lvs_zip=cases.simulated_evidence(build), grant=cases.assignment(case), refresh=lambda: case,
                    clock=lambda: cases.NOW)

        return args, source, dispatch

    def test_signed_freeze_through_ship_preflight_and_invalidation(self):
        bridge, _, args, source, dispatch, anchor = self.prepare_frozen()
        chip = bridge.chip

        def choose(card):
            self.assertIn('Ship', card['choices'])
            self.assertEqual(card['brief']['source_audit'], source)
            return dict(decision='Ship', reason='isolated qualification', card_sha256=digest(card))

        result = hg2_review.ceremony(chip.root, 123, ask=choose,
                                     authenticate=lambda user, challenge, issued: bridge.sign(user, challenge), **args)
        self.assertFalse(result['can_ship'])
        args['decision_sha256'] = result['decision_sha256']
        self.assertTrue(hg2_review.preflight(chip.root, 123, **args)['can_ship'])
        with self.assertRaisesRegex(ValueError, 'NextEpoch decision required'):
            hg2_review.next_epoch(chip.root, 123, history={}, environment=lab.buffer_bank.environment, **args)
        self.assertEqual(chip.frozen.read_bytes(), anchor)
        saved = (chip.ledger/'hg2/current.json').read_bytes()
        dispatch.calls.clear()
        bridge.revoke()
        with self.assertRaisesRegex(ValueError, 'no active'):
            hg2_review.preflight(chip.root, 123, **args)
        self.assertFalse(dispatch.calls)
        self.assertEqual((chip.ledger/'hg2/current.json').read_bytes(), saved)

    def test_signed_next_epoch_and_fresh_reference_review(self):
        path = os.environ.get('PRISM_TEST_EPOCH')
        history = test_epoch.fixture(Path(path) if path else None)
        pin = digest(history)
        bridge, owner, args, _, _, anchor = self.prepare_frozen(f'prism.bank-next-epoch/v1 {pin}')
        chip = bridge.chip
        if path is None:
            self.enterContext(patch.object(lab.buffer_bank, 'environment', return_value=history['environment']))
            values = epoch.nominal(history['observations'][2]['original'])
            self.enterContext(patch.object(lab.buffer, 'sample', return_value=values))

        def choose(card):
            self.assertIn('NextEpoch', card['choices'])
            return dict(decision='NextEpoch', reason='isolated reference transition', card_sha256=digest(card))

        result = hg2_review.ceremony(chip.root, 123, ask=choose,
                                     authenticate=lambda user, challenge, issued: bridge.sign(user, challenge), **args)
        self.assertEqual(result['effect'], 'NextEpoch')
        self.assertFalse(result['can_ship'])
        decision = args['decision_sha256'] = result['decision_sha256']
        with self.assertRaisesRegex(ValueError, 'Ship decision'):
            hg2_review.preflight(chip.root, 123, **args)

        def start(data=history, tools=lab.buffer_bank.environment):
            return hg2_review.next_epoch(chip.root, 123, history=data, environment=tools, **args)

        with self.assertRaisesRegex(ValueError, 'environment'):
            start(tools=lambda: digest('different tools'))
        for fault in ('truncate', 'double_vote', 'resurrect'):
            altered = deepcopy(history)
            if fault == 'truncate':
                altered['rounds'].pop()
            elif fault == 'double_vote':
                altered['rounds'][-1]['edv']['review']['votes'][0]['id'] = 'D4'
            else:
                test_epoch.add_round(altered, [('D5', 'ADD', None, 'Check nominal edge delay first')])
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, 'signed Git object'):
                start(data=altered)

        plan = start()
        prior = bridge.ci.load_json(chip.ledger/'event-00000001.json')
        old_receipt = history['observations'][2]['original']
        for key, value in [('approval', prior), ('freeze', bridge.ci.load_json(chip.frozen)),
                           ('receipts', [old_receipt])]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'different Epoch'):
                lab.walking_skeleton(dict(plan, **{key: value}), history, pin, decision)

        review = partial(lab.reference_hg1, owner, history=history, history_sha256=pin, decision_sha256=decision)

        def approve(card):
            self.assertEqual(card['subject']['epoch'], 2)
            return {'decision': 'Approve', 'card_sha256': digest(card)}

        outcome, receipt = review(start, approve, bridge.sign)
        self.assertEqual(outcome['phase'], 'pending')
        self.assertFalse(outcome['can_promote'])
        self.assertEqual(outcome['subject'], epoch.review_subject(plan, receipt))
        self.assertEqual(chip.frozen.read_bytes(), anchor)
        with self.assertRaises(ValueError):
            review(lambda: plan, approve, lambda user, challenge: prior['response']['assertion'])
        with self.assertRaises(ValueError):
            review(lambda: plan, lambda card: None, bridge.sign)
        snapshots = iter([plan, dict(plan, approval=prior)])
        with self.assertRaisesRegex(ValueError, 'different Epoch'):
            review(lambda: next(snapshots), approve, bridge.sign)
        if path is not None:
            packet = epoch.rebuild(history, lab.buffer_bank.environment(), pin)
            publish(Path(path)/'result', {f'{k}.json': canonical(v) for k, v in
                    [('history', history), ('packet', packet), ('draft', plan), ('skeleton', receipt),
                     ('review', outcome), ('transition', result)]})
        bridge.revoke()
        with self.assertRaisesRegex(ValueError, 'no active'):
            start()


if __name__ == '__main__':
    unittest.main()
