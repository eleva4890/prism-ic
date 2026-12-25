"""Ephemeral HG2 tests. Only this isolated peer accepts the disposable Windows test issuer."""
from contextlib import nullcontext
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli/tests'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'packages/prism-cli/tests_legacy'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hg2_dialog
import hg2_link
import hg2_session
from prism_core import hg2
from prism_core.canonical import canonical, digest
from prism_core.dac import WATCHLIST
from prism_core.hg1 import RP


def trial_pin():
    # Independent test-only pin for the 99z fixture. Never take it from the peer.
    import test_hg2 as cases
    from prism_core.hg1 import YUBIKEY
    owner = {'schema': YUBIKEY, 'repo': 'eleva4890/prism-stage0-dac4', 'repo_id': 123,
             'approver': 'tester', 'fingerprint': digest('pin')}
    case = cases.fixture(owner)
    return dict(repo=owner['repo'], repo_id=owner['repo_id'], engine_sha='6'*40, ci_sha='7'*40,
                subject_sha256=hg2.subject(case['candidate'], case['build']),
                software_sha256=hg2_session.software())


def sample_card(mode):
    import test_hg2 as cases
    case = cases.fixture(reference=mode == 'reference')
    if mode == 'pivot':
        cases.pivot(case)
    if mode == 'missing':
        case.update(tile=None, receipts={})
        case['live']['ci'] = None
    brief = hg2.assess(**case, now=cases.NOW, grant=cases.assignment(case))
    return hg2.presentation(cases.OWNER, brief, digest('isolated display'), cases.NOW)


@unittest.skipUnless(sys.platform == 'linux', 'isolated verifier inputs')
class DisplayTests(unittest.TestCase):
    def test_session_binding_rejects_mixed_release_target_and_operation(self):
        import test_hg2 as cases
        target = trial_pin()
        case = cases.fixture(target)
        brief = hg2.assess(**case, now=cases.NOW, grant=cases.assignment(case))
        hg2_session.check_candidate(target, brief['candidate'], brief['subject_sha256'])
        expected = hg2_session.binding(target)
        for change in (dict(software_sha256=digest('other')), dict(repo_id=True), dict(engine_sha='7'*40),
                       dict(repo='test/wrong'), dict(command='fake')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                hg2_session.binding({**target, **change})
        for change in (dict(repo_id=124), dict(engine_sha='8'*40), dict(ci_sha='8'*40),
                       dict(subject_sha256=digest('other'))):
            other = {**target, **change}
            with self.assertRaises(ValueError):
                hg2_session.check_candidate(other, brief['candidate'], brief['subject_sha256'])
            self.assertNotEqual(expected, hg2_session.binding(other))
        for wrong in (digest('wrong'), hg2_session.binding(target, digest('record'))):
            proc = SimpleNamespace(stdout=BytesIO(), stdin=BytesIO())
            hg2_link.write(proc.stdout, 'hg2-session', binding=wrong)
            proc.stdout.seek(0)
            with self.assertRaises(ValueError):
                hg2_session.connect(proc, target)
            self.assertFalse(proc.stdin.getvalue())

    def test_explanations_are_separate_and_bound(self):
        card = sample_card('eligible')
        pin = card['brief']['subject_sha256']
        notes = dict(subject_sha256=pin, selected='理由', alternatives=['却下した案'])
        card['brief']['rationale'] = notes
        self.assertIn('1. 却下した案', hg2_dialog.sections(card)[-1][1])
        change: dict
        for change in (dict(selected='a\nb'), dict(selected='hidden\u202e'), dict(selected='長'*1025),
                       dict(alternatives=[]), dict(subject_sha256=digest('other')), dict(extra='Pass')):
            with patch.dict(notes, change), self.assertRaises(ValueError):
                hg2_dialog.sections(card)

    def test_complete_scope_and_nominal_versus_global_budget(self):
        card = sample_card('eligible')
        before = deepcopy(card)
        sections = hg2_dialog.sections(card)
        self.assertEqual(len(sections), 5)
        self.assertIn('独立監査', sections[-1][0])
        self.assertIn('判定    PASS', sections[-1][1])
        first = sections[0][1]
        self.assertEqual(first[0], '全条件での最小予算残量    W_dac')
        self.assertIn('静止電流 (nA)    +0', first[1])
        self.assertIn('1710 mV', first[1])
        self.assertIn('静止電力 (nW)', first[2])
        self.assertIn('実効面積 (µm²)', first[3])
        self.assertIn('公称条件の余裕', first[4])
        shown = '\n'.join(line for _, rows in sections for line in rows)
        self.assertIn('公称条件の余裕', shown)
        self.assertIn('静止電流 (nA)    +100,000', shown)
        self.assertIn('500,000 / +0', shown)
        self.assertIn('1710 mV', shown)
        self.assertIn('run 42', shown)
        self.assertIn('ワークフロー ID 61    実行番号 62', shown)
        self.assertIn('再測定ジョブ 63    runner 64    照合ジョブ 65', shown)
        self.assertIn(card['brief']['live']['ci']['audit']['execution_sha256'], shown)
        self.assertIn('生成 run    41', shown)
        self.assertIn('提出元    test/isolated-publication    ID 456', shown)
        self.assertIn('成果物 ID 53', shown)
        self.assertIn('生成ジョブ 51    事前検査ジョブ 52', shown)
        for key in ('head', 'artifact_head'):
            self.assertIn(card['brief']['candidate'][key], shown)
        self.assertIn(card['brief']['candidate']['target']['submission']['caller_sha256'], shown)
        for key in ('tree', 'sources_sha256'):
            self.assertIn(card['brief']['origin_audit'][key], shown)
        self.assertIn('HG1 後の設計変更 2 件', shown)
        for key in ('base_sha', 'request_head', 'hg1_merged_sha', 'request_sha256', 'contract_sha256',
                    'history_sha256', 'recipe_sha256'):
            self.assertIn(card['brief']['source_audit'][key], shown)
        self.assertIn('コア・タイル照合済み', shown)
        self.assertIn('DRC 違反 0 件    アンテナ違反 0 件', shown)
        self.assertIn(card['brief']['mask']['extract_sha256'], shown)
        self.assertIn('GDS・OASIS 各 18 項目合格', shown)
        self.assertIn(card['brief']['precheck_audit']['converter_sha256'], shown)
        self.assertIn(card['brief']['precheck_audit']['def_sha256'], shown)
        self.assertIn(card['brief']['lvs_audit']['archive_sha256'], shown)
        self.assertIn(card['brief']['lvs_audit']['core_sha256'], shown)
        for value in card['brief']['candidate']['files'].values():
            self.assertIn(value, shown)
        self.assertIn('境界条件を点検', shown)
        for value in card['brief']['review']['execution'].values():
            self.assertIn(value, shown)
        self.assertIn('watch.PVT    Pass', shown)
        self.assertIn('10 / 10 uv', shown)
        self.assertIn(card['brief']['review_facts_sha256'], shown)
        for key in card['brief']['checks']:
            self.assertIn(key, shown)
            self.assertIn(card['brief']['checks'][key]['evidence_sha256'], shown)
        for key in ('terms_sha256', 'slot_sha256', 'pdk_sha', 'action_sha', 'template_sha', 'tools_sha'):
            self.assertIn(card['brief']['candidate']['target'][key], shown)
        self.assertIn(digest(card), shown)
        self.assertEqual(card, before)

    def test_budget_counterexample_shows_exact_quantity_and_condition(self):
        import test_hg2 as cases
        case = cases.fixture()
        case['tile']['observations'][-1]['measurement']['samples'][0]['idd_na'] += 1
        brief = hg2.assess(**case, now=cases.NOW, grant=cases.assignment(case))
        case['live']['infeasible'] = hg2.counterexample(brief, 'total.static_nw')
        card = hg2.presentation(cases.OWNER, brief, digest('budget witness'), cases.NOW)
        shown = '\n'.join(hg2_dialog.sections(card)[0][1])
        self.assertIn('900001 nW > 上限 900000 nW', shown)
        self.assertIn('該当条件    ' + hg2_dialog.point(brief['budget']['worst']['static_nw']['cases'][0]), shown)
        card['brief']['budget']['total']['static_nw']['remaining_floor'] = 0
        with self.assertRaises(ValueError):
            hg2_dialog.sections(card)

    def test_pivot_reason_and_missing_ranges_do_not_disappear(self):
        card = sample_card('pivot')
        self.assertEqual(card['choices'], ['Reject', 'Hold', 'EarlyPivot'])
        shown = '\n'.join(hg2_dialog.sections(card)[0][1])
        self.assertIn('検査失敗    mismatch', shown)
        self.assertIn('11 uv > 上限 10 uv', shown)
        self.assertIn('該当条件    high', shown)
        self.assertIn('反例で未評価の範囲    LVS', shown)
        self.assertIn(card['brief']['live']['infeasible']['evidence_sha256'], shown)
        for mode in ('missing', 'reference'):
            other = sample_card(mode)
            self.assertEqual(other['choices'], ['Reject', 'Hold'])
            view = '\n'.join(line for _, rows in hg2_dialog.sections(other) for line in rows)
            if mode == 'missing':
                self.assertIn('電気特性と予算は未評価', view)
                for k in WATCHLIST:
                    self.assertIn('watch.'+k+'    未評価', view)
            else:
                self.assertIn('reference_only', view)
        answer = {'decision': 'EarlyPivot', 'reason': '配分を再検討'}
        confirm = '\n'.join(hg2_dialog.summary(card, answer))
        self.assertIn('出荷できません', confirm)
        self.assertIn(answer['reason'], confirm)

    def test_malformed_messages_and_untrusted_text(self):
        for message in (b'', b'{}', b'{"step":"a","step":"a"}\n', b'{"step":"b"}\n', b'{"step": "a"}\n',
                        b'x'*65536+b'\n', b'{"extra":true,"step":"a"}\n'):
            with self.assertRaises(ValueError):
                hg2_link.read(BytesIO(message), 'a')
        with self.assertRaises(ValueError):
            hg2_link.write(BytesIO(), 'a', value='X'*65536)
        card = sample_card('reference')
        for text in ('changed\nShip', 'hidden\u202e', 'nul\x00', 'control\x7f'):
            bad = deepcopy(card)
            bad['brief']['candidate']['repo'] = text
            with self.assertRaises(ValueError):
                hg2_dialog.sections(bad)
        card['choices'].append('Ship')
        with self.assertRaises(ValueError):
            hg2_dialog.sections(card)


def peer():
    from cryptography import x509
    import bridge
    import probe
    import test_undine_ci
    import test_hg2 as cases
    from prism_runtime import hg2_review
    from test_hg2_ci import Dispatch
    from prism_runtime.tt_archive import pack
    from prism_runtime.tt_test import kit

    incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
    raw = hg2_link.read(incoming, 'test-issuer', 'certificate')
    cert = x509.load_der_x509_certificate(bytes.fromhex(raw['certificate']))
    server = probe.verifier(RP, 'test', {cert.subject: cert})
    chip = test_undine_ci.UndineCITests()
    try:
        chip.setup_project(register=False)
        bridge.enroll(chip.root, 123, chip.repo, 'tester', server,
                      lambda _: {'confirm': True, 'feedback': {}}, probe.exchange)
        owner = test_undine_ci.load_json(chip.ledger/'owner.json')
        case = cases.fixture(owner)
        handler = hg2_link.Gatekeeper(server, incoming, outgoing)
        from prism_runtime.documents import publish
        folder = chip.temp/'protected'
        notes = dict(subject_sha256=hg2.subject(case['candidate'], case['build']),
                     selected='隔離画面の試験', alternatives=['比較用の別案'])
        publish(folder, {'authorization.json': canonical(cases.assignment(case)), 'rationale.json': canonical(notes),
                         'submission.zip': pack(cases.artifact(owner)),
                         'independent-lvs.zip': cases.simulated_evidence(case['build']),
                         'test.zip': kit(case['build']['contracts'], case['candidate']['files'])})
        refresh = dict(engine_root=chip.temp, originals=folder, refresh=lambda: case)
        with patch.object(hg2_review.hg2_audit, 'observe', return_value=deepcopy(case['receipts']['review'])), patch.object(
                hg2_review.undine_work, 'review_source',
                          return_value=deepcopy(case['receipts']['write_scope']['source'])), patch.object(
                hg2_review.tt_origin, '_stable', return_value=cases.observed(case['candidate'])), patch.object(
                hg2_review.hg2_ci.github, '_api', side_effect=Dispatch(case).get), patch.object(
                hg2_review, 'time', return_value=cases.NOW):
            result = hg2_session.serve(trial_pin(), chip.root, handler=handler, **refresh)
            checked = hg2_link.preflight(chip.root, 123, decision_sha256=result['decision_sha256'], **refresh)
        if not checked['can_ship'] or result['can_ship']:
            raise ValueError('isolated preflight failed')
    finally:
        chip.doCleanups()


def hidden_windows_trial(proc):
    """The harness supplies a local disposable Linux test process, never a production bridge."""
    import test_probe
    import windows
    from cryptography.hazmat.primitives.serialization import Encoding
    from fido2.webauthn import AuthenticationResponse, PublicKeyCredentialCreationOptions, PublicKeyCredentialRequestOptions

    if not __debug__ or sys.platform != 'win32':
        raise ValueError('requires isolated Windows test')
    fixture = test_probe.ProbeTests()
    fixture.setUp()
    cert, = fixture.trust.values()
    hg2_link.write(proc.stdin, 'test-issuer', certificate=cert.public_bytes(Encoding.DER).hex())
    for kind, cls in [('register', PublicKeyCredentialCreationOptions), ('authenticate', PublicKeyCredentialRequestOptions)]:
        options = cls.from_dict(windows.receive(proc, kind)['options'])
        windows.send(proc, fixture.exchange(kind, SimpleNamespace(public_key=options), rp=RP))

    calls = []
    errors = []

    class Device:
        def get_assertion(self, options):
            calls.append('disposable')
            wire = fixture.exchange('authenticate', SimpleNamespace(public_key=options), rp=RP)
            return SimpleNamespace(get_response=lambda _: AuthenticationResponse.from_dict(wire))

    class Trial(hg2_dialog.Dialog):
        def finish(self, result):
            self.stop.after(80, self.stop.invoke)
            self.stop.after(3000, self.stop.invoke)
            super().finish(result)
            assert result is not None and result[1] in self.review.get('1.0', 'end-1c')

        def ask(self):
            def exercise():
                try:
                    assert self.card['brief']['candidate']['repo_id'] == 123
                    assert self.card['brief']['candidate']['target']['shuttle'] == 'ttsky99z'
                    assert self.choice.get() == '' and self.pending is None
                    self.proceed.invoke()
                    assert self.pending is None and self.error.get()
                    self.choice.set('Reject')
                    self.proceed.invoke()
                    assert self.pending is None
                    self.reason.insert('1.0', '再検討')
                    self.proceed.invoke()
                    assert self.pending['decision'] == 'Reject'
                    self.back.invoke()
                    assert self.pending is None and self.choice.get() == 'Reject'
                    self.choice.set('Ship')
                    self.reason.delete('1.0', 'end')
                    self.reason.insert('1.0', '隔離テスト')
                    self.proceed.invoke()
                    self.proceed.invoke()
                    assert not self.done.get() and not calls
                    assert all(str(w['state']) == 'disabled' for w in self.views)
                    text = self.review.get('1.0', 'end-1c')
                    assert '隔離テスト' in text and 'Ship' in text and digest(self.card) in text
                    for key in ('gds', 'archive', 'test'):
                        assert self.card['brief']['candidate']['files'][key] in text
                    self.sign.invoke()
                except Exception as exc:
                    errors.append(exc)
                    self.cancel()

            self.proceed.after_idle(exercise)
            self.proceed.after(10000, self.cancel)
            result = super().ask()
            if errors:
                raise errors[0]
            return result

    root = windows.application()
    root.withdraw()
    with patch.object(windows, 'application', return_value=root), patch.object(root, 'deiconify'), \
            patch.object(windows, 'WindowsClient', return_value=Device()), patch.object(hg2_dialog, 'Dialog', Trial):
        target = trial_pin()
        # Only replace the OS spawn. The process is an already isolated, matched test peer.
        with patch.object(hg2_session.sp, 'Popen', return_value=nullcontext(proc)) as start:
            choice, pin = hg2_session.launch(target)
        command, = start.call_args.args
        assert command[1:] == ['-d', 'PRISM', '-u', 'prism-gate', '--cd', '/opt/prism-hg2',
                               '--exec', '/opt/prism-hg2/run', '--review']
    assert choice == 'Ship' and len(pin) == 64 and calls == ['disposable']
    print('Hidden Windows HG2 review and Linux preflight passed with one disposable assertion. No hardware.')


if __name__ == '__main__':
    if sys.argv[1:] == ['--peer'] and sys.platform == 'linux':
        peer()
    else:
        unittest.main()
