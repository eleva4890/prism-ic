"""Test the one-shot Linux handoff without a real account, device or credential."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
import socket
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from prism_core.canonical import digest
from prism_runtime import gate_card as card, personal


class CardTests(TestCase):
    def setUp(self):
        self.args = SimpleNamespace(repo_id=123, engine_sha=token_hex(20), ci_sha='b'*40,
                                    engine_root=Path('/engine'), root=Path('/chip'), request_card=4101)
        self.enterContext(patch.object(card, 'head_sha', return_value='c'*40))
        subject = {'ci': dict(repository_id=123, engine_sha=self.args.engine_sha, ci_sha='b'*40, merge_sha='c'*40)}
        self.ready = dict(subject=subject, subject_sha256=digest(subject), intent={'subject': subject},
                          schema='prism.personal-hg1-state/v1', approval_mode='strict', status='ready_for_checkpoint',
                          can_checkpoint=True, human_decision=None, can_tapeout=False, work_released=False,
                          can_merge=False, can_promote=False, can_transition=False, g1_frozen=False)

    def test_only_explicit_approval_modes_are_accepted(self):
        for mode in ('strict', 'trustful'):
            self.assertEqual(card._card(dict(self.ready, approval_mode=mode), self.args)['approval_mode'], mode)
        for mode in ('', None, 'legacy', 'auto'):
            with self.assertRaises(ValueError):
                card._card(dict(self.ready, approval_mode=mode), self.args)

    def test_handoff_is_fresh_and_read_only(self):
        # Real AF_UNIX transfer. Only the OS identities and upstream CI observation are fixtures.
        import threading
        controller = threading.get_ident()
        address = str(Path(self.enterContext(TemporaryDirectory()))/'card')
        self.enterContext(patch.object(card, '_address', return_value=address))
        def uid():
            return 4102 if threading.get_ident() == controller else 4101
        def peer(conn, expected):
            self.assertEqual(expected, 4101 if uid() == 4102 else 4102)
        with patch.object(card, 'controller_uid', return_value=4102), patch.object(os, 'geteuid', uid), \
                patch.object(card, '_peer', peer), patch.object(card.approval, 'decide', return_value=self.ready) as decide, \
                ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(card.serve, self.args)
            for _ in range(100):
                try:
                    received = card.request(self.args)
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if future.done():
                        future.result()
                    time.sleep(0.01)
            self.assertEqual(received, self.ready)
            self.assertFalse(future.result(timeout=2)['work_released'])
            decide.assert_called_once_with(self.args.root, 123, self.args.engine_root, self.args.engine_sha, self.args.ci_sha)
            with self.assertRaises(FileNotFoundError):
                card.request(self.args)

    def test_same_user_and_other_user_rejected(self):
        left, right = socket.socketpair()
        with left, right:
            for uid in (0, os.geteuid(), os.geteuid()+1):
                with self.assertRaises(ValueError):
                    card._peer(left, uid)
        with patch.object(personal.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='prism-worker')), \
                self.assertRaisesRegex(ValueError, 'controller'):
            personal.directory(self.args.root, 123)

    def test_wrong_connect_does_not_extend_global_deadline(self):
        address = str(Path(self.enterContext(TemporaryDirectory()))/'card')
        self.enterContext(patch.object(card, '_address', return_value=address))
        self.enterContext(patch.object(card, 'controller_uid', return_value=os.geteuid()+1))
        self.enterContext(patch.object(card, 'WAIT', 0.25))
        self.enterContext(patch.object(os, 'geteuid', return_value=4101))
        with ThreadPoolExecutor(max_workers=1) as pool:
            start = time.monotonic()
            future = pool.submit(card.serve, self.args)
            with socket.socket(socket.AF_UNIX) as peer:
                while not future.done():
                    try:
                        peer.connect(address)
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        time.sleep(0.005)
                self.assertEqual(peer.recv(1), b'')
            with self.assertRaises(TimeoutError):
                future.result(timeout=2)
            self.assertLess(time.monotonic()-start, 1.5)
            self.assertFalse(Path(address).exists())

    def test_wrong_target_or_positive_authority_rejected(self):
        for change in ({'status': 'frozen'}, {'subject_sha256': 'a'*64}, {'work_released': True},
                       {'can_merge': True}, {'can_tapeout': True}, {'human_decision': {}}, {'padding': 'x'*32768}):
            with self.assertRaises(ValueError):
                card._card(dict(self.ready, **change), self.args)
        self.args.repo_id = 124
        with self.assertRaises(ValueError):
            card._card(self.ready, self.args)
