"""Real disposable local signatures and Git, simulated identity, Pi and hosted CI."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

_LEGACY = str(Path(__file__).resolve().parents[1] / 'tests_legacy')
if _LEGACY not in sys.path:
    sys.path.append(_LEGACY)

from prism_core import hg1  # noqa: E402
from prism_core.canonical import canonical, digest  # noqa: E402
from prism_runtime import confirmation, personal, trustful  # noqa: E402
from prism_runtime.cli import main  # noqa: E402
from prism_runtime.documents import load_json  # noqa: E402
from test_binding import ENGINE, PIN, fake_api  # noqa: E402
import test_undine_ci as fixtures  # noqa: E402


class Terminal(StringIO):
    def isatty(self):
        return True


class TrustfulTests(TestCase):
    def setup_chip(self, *, strict=False):
        c = self.chip = fixtures.UndineCITests()
        self.addCleanup(c.doCleanups)
        c.setup_project(register=strict)
        self.common = ['--root', str(c.root), '--mode', 'undine', '--repo-id', '123',
                       '--engine-root', str(c.temp), '--engine-sha', ENGINE, '--ci-sha', PIN, '--json']
        self.enroll = ['--register', '--repo', c.repo, '--approver', 'operator']
        return c

    def cli(self, *options, answer='', code=0, command='hg1-trustful', tty=True, mode='trustful'):
        out, err = StringIO(), Terminal()
        with (patch.object(trustful, '_operator'), redirect_stdout(out), redirect_stderr(err),
              patch('sys.stdin', (Terminal if tty else StringIO)(answer))):
            rc = main([command, *self.common, *options])
        self.assertEqual(rc, code, out.getvalue()[:250])
        self.assertNotIn('PRIVATE KEY', out.getvalue()+err.getvalue())
        obj = json.loads(out.getvalue())
        if code:
            self.assertEqual(obj['result'], 'Blocked')
        else:
            self.assertEqual(obj['approval_mode'], mode)
        return obj

    def prepare(self):
        c = self.setup_chip()
        self.assertEqual(self.cli(*self.enroll, answer='Register 123\n')['status'], 'registered')
        self.assertEqual((c.ledger/'signer').stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli('--latest', command='hg1-decision')['status'], 'empty_history')
        c.prepare()
        self.ready = c.query()
        self.assertEqual(self.ready['approval_mode'], 'trustful')
        return c

    def confirm(self, answer='Approve 123\n', code=0):
        c = self.chip
        with fake_api(c.api, repository=c.repo):
            return self.cli('--checkpoint-run', str(c.checkpoint.parent.parent), answer=answer, code=code)

    def test_local_signature_manual_freeze_work_and_revocation(self):
        with patch('prism_runtime.webauthn.verify', side_effect=AssertionError('hardware path')):
            c = self.prepare()
            c.cast(self.ready)
            self.confirm('Approve 124\n', 2)
            self.assertEqual(c.query(latest=True)['status'], 'empty_history')
            self.assertEqual(self.confirm()['status'], 'approved_pending_merge')
            self.confirm(code=2)
            with self.assertRaises(ValueError):
                c.query(activate=True)
            c.manual_merge()
            active = c.query(activate=True)
            self.assertTrue(active['signature_verified'] and active['work_released'])
            self.assertEqual(active['approval_mode'], 'trustful')
            work = self.cli('--status', command='undine-work')
            self.assertTrue(work['work_released'])
            self.assertFalse(work['can_tapeout'] or work['can_merge'])
            from prism_runtime import hg2_review
            with self.assertRaisesRegex(ValueError, 'YubiKey'):
                hg2_review.ceremony(c.root, 123, engine_root=c.temp, archive=b'', test_zip=b'', lvs_zip=b'',
                                    grant={}, refresh=self.fail, ask=self.fail, authenticate=self.fail)
            self.assertEqual(self.cli('--revoke', answer='Revoke 123\n')['status'], 'revoked')
            self.cli('--status', command='undine-work', code=2)
            self.cli('--revoke', answer='Revoke 123\n', code=2)
            self.assertEqual(c.query(latest=True)['decision'], 'Revoke')

    def test_reject_binding_tamper_and_wrong_signer(self):
        c = self.prepare()
        c.cast(self.ready, 'Reject')
        self.confirm('why\nlimit\nhint\nApprove 123\n', 2)
        with self.assertRaisesRegex(ValueError, 'YubiKey'):
            confirmation.confirm(*c.args, c.checkpoint.parent.parent, prompt=self.fail, authenticate=self.fail)
        key = c.ledger/'signer'
        key.chmod(0o644)
        self.confirm('why\nlimit\nhint\nReject 123\n', 2)
        key.chmod(0o600)
        self.assertEqual(self.confirm('why\nlimit\nhint\nReject 123\n')['status'], 'rejected')
        self.assertIn('why', c.query(latest=True)['replan'])
        owner = load_json(c.ledger/'owner.json')
        row = load_json(c.ledger/'event-00000001.json')
        response = row['response']
        self.assertEqual(response['binding']['schema'], hg1.BINDINGS[hg1.TRUSTFUL])
        for binding in (dict(response['binding'], schema=hg1.BINDINGS[hg1.YUBIKEY]),
                        dict(response['binding'], nonce='a'*64), dict(response['binding'], display_sha256='e'*64)):
            with self.assertRaises(ValueError):
                personal.signed_ballot(owner, dict(response, binding=binding))
        with self.assertRaises(ValueError):
            personal.signed_ballot(owner, dict(response, signed=dict(response['signed'], decision='Approve')))
        legacy = load_json(c.sign(response['signed'])['decision'])
        with self.assertRaises(ValueError):
            personal.signed_ballot(owner, legacy)
        with self.assertRaises(ValueError):
            personal.signed_ballot(dict(owner, schema=hg1.YUBIKEY), response)
        self.assertFalse(hg1.credential(owner, {**response['binding'], 'schema': hg1.BINDINGS[hg1.YUBIKEY]}))

    def test_strict_never_falls_back_or_reenrolls(self):
        c = self.setup_chip(strict=True)
        original = (c.ledger/'owner.json').read_bytes()
        self.assertEqual(self.cli('--latest', command='hg1-decision', mode='strict')['status'], 'empty_history')
        self.cli(*self.enroll, answer='Register 123\n', code=2)
        self.cli('--revoke', answer='Revoke 123\n', code=2)
        self.cli('--checkpoint-run', str(c.run), answer='Approve 123\n', code=2)
        self.assertFalse((c.ledger/'signer').exists())
        self.assertEqual((c.ledger/'owner.json').read_bytes(), original)
        self.assertFalse(hg1.credential(c.owner, {'schema': hg1.BINDINGS[hg1.TRUSTFUL], 'owner_sha256': digest(c.owner)}))

    def test_registration_requires_interaction_no_import_or_replacement(self):
        c = self.setup_chip()
        self.cli(*self.enroll, answer='Register 123\n', code=2, tty=False)
        self.cli(*self.enroll, answer='\n', code=2)
        self.assertFalse(c.ledger.exists())
        self.cli(*self.enroll, answer='Register 123\n')
        original = load_json(c.ledger/'owner.json')
        self.assertEqual(set(original), {'schema', 'repo', 'repo_id', 'approver', 'public_key', 'fingerprint'})
        self.cli(*self.enroll, answer='Register 123\n', code=2)
        with self.assertRaises(ValueError):
            personal.register_owner(c.root, original)
        self.assertEqual((c.ledger/'owner.json').read_bytes(), canonical(original))
        with patch.dict(os.environ, HOME=str(c.temp)):
            if os.geteuid() != 0:
                trustful._operator()
            with patch.object(trustful.os, 'geteuid', return_value=0), self.assertRaisesRegex(ValueError, 'root'):
                trustful._operator()
            link = c.temp / 'home-link'
            link.symlink_to(c.root)
            with patch.dict(os.environ, HOME=str(link)), self.assertRaisesRegex(ValueError, 'own HOME'):
                trustful._operator()

    def test_chat_delegated_approve_reject_and_revoke_without_tty(self):
        c = self.setup_chip()
        self.assertEqual(
            self.cli(*self.enroll, '--confirm-register', tty=False)['status'],
            'registered',
        )
        c.prepare()
        ready = c.query()
        sha = ready['subject_sha256']
        self.assertEqual(len(ready['subject'].get('plan_sha256', '')), 64)
        with fake_api(c.api, repository=c.repo):
            self.cli('--decision', 'Approve', '--confirm-subject', 'f' * 64, tty=False, code=2)
            approved = self.cli('--decision', 'Approve', '--confirm-subject', sha, tty=False)
            self.assertEqual(approved['status'], 'approved_pending_merge')
        c.manual_merge()
        active = c.query(activate=True)
        self.assertTrue(active['signature_verified'] and active['work_released'])
        self.assertEqual(active['approval_mode'], 'trustful')
        self.cli('--revoke', '--confirm-repo-id', '999', tty=False, code=2)
        self.assertEqual(self.cli('--revoke', '--confirm-repo-id', '123', tty=False)['status'], 'revoked')
        with self.assertRaisesRegex(ValueError, 'trustful-only'):
            confirmation.confirm_direct(*c.args, 'Approve', sha, authenticate=self.fail, method=hg1.YUBIKEY)

    def test_mode_is_pinned_through_review_and_confirmation(self):
        c = self.prepare()
        c.cast(dict(self.ready, approval_mode='strict'))
        self.confirm(code=2)
        self.assertEqual(c.query(latest=True)['status'], 'empty_history')
        c.cast(self.ready)
        owner = load_json(c.ledger/'owner.json')
        with patch.object(trustful, '_sign', side_effect=ValueError('no key')):
            self.confirm(code=2)
        self.assertEqual(c.query(latest=True)['status'], 'empty_history')
        with self.assertRaises(ValueError):
            personal.check_yubikey(dict(owner, schema=personal.YUBIKEY))
        self.assertEqual(self.confirm()['status'], 'approved_pending_merge')

    def test_missing_foreground_proof_is_not_a_decision(self):
        c = self.prepare()
        c.cast(self.ready)
        self.confirm()
        event = c.ledger/'event-00000001.json'
        event.write_bytes(canonical(dict(load_json(event), checkpoint=None)))
        c.manual_merge()
        with self.assertRaisesRegex(ValueError, 'missing foreground'):
            c.query(activate=True)
        self.cli('--status', command='undine-work', code=2)

    def test_owner_only_terminal_requires_combined_digest(self):
        card = dict(action='Approve', repository_id=123, review_dissent_count=0, owner_assumption_count=1,
                    review_dissent_sha256='d' * 64, review_acceptance_sha256='a' * 64)
        for tail in ('', ' ACCEPT ' + 'd' * 64, ' ACCEPT ' + 'a' * 64):
            with patch('sys.stdin', Terminal('Approve 123' + tail + '\n')), patch('sys.stderr', Terminal()):
                if tail.endswith('a' * 64):
                    self.assertEqual(trustful._prompt(card)['accept_review_dissent'], 'a' * 64)
                else:
                    with self.assertRaises(ValueError):
                        trustful._prompt(card)
