"""Linux, one foreground request, zero user-supplied paths or commands on the operator side."""
import os
import pwd
from pathlib import Path
import socket
import struct
from time import monotonic

from prism_core.canonical import canonical, digest
from prism_core.hg1 import MODES
from . import approval
from .documents import parse_json
from .git_snapshot import head_sha

LIMIT = 32768
CONTROLLER = 'prism-worker'
SOCKET_DIR = Path('/var/lib/prism-hg1/cards')
WAIT = 180


def controller_uid():
    return pwd.getpwnam(CONTROLLER).pw_uid


def _address(args):
    owner = args.request_card if args.request_card is not None else os.geteuid()
    info = SOCKET_DIR.lstat()
    if (SOCKET_DIR.resolve(strict=True) != SOCKET_DIR or not SOCKET_DIR.is_dir() or
            SOCKET_DIR.parent.stat().st_uid != 0 or SOCKET_DIR.parent.stat().st_mode & 0o022 or
            info.st_uid != owner or info.st_mode & 0o022):
        raise ValueError('untrusted Gatekeeper socket directory')
    return str(SOCKET_DIR / digest([args.repo_id, args.engine_sha, args.ci_sha, head_sha(args.root)]))


def _peer(conn, expected):
    cred = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    _, uid, _ = struct.unpack('3i', cred)
    if expected <= 0 or expected == os.geteuid() or uid != expected:
        raise ValueError('wrong Gatekeeper peer')


def _card(value, args):
    ci = value['subject']['ci']
    if (value['schema'] != 'prism.personal-hg1-state/v1' or value['status'] != 'ready_for_checkpoint'
            or value.get('approval_mode') not in MODES.values()
            or value['can_checkpoint'] is not True or value['human_decision'] is not None
            or any(value[k] is not False for k in ('can_tapeout', 'work_released', 'can_merge', 'can_promote',
                                                   'can_transition', 'g1_frozen'))
            or value['subject_sha256'] != digest(value['subject']) or value['intent']['subject'] != value['subject']
            or ci['repository_id'] != args.repo_id or ci['engine_sha'] != args.engine_sha
            or ci['ci_sha'] != args.ci_sha or ci['merge_sha'] != head_sha(args.root)
            or len(canonical(value)) >= LIMIT):
        raise ValueError('wrong foreground card')
    return value


def serve(args):
    controller = controller_uid()
    if controller <= 0 or controller == os.geteuid() or os.geteuid() == 0:
        raise ValueError('separate unprivileged controller required')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        address = _address(args)
        server.bind(address)
        try:
            server.listen(4)
            os.chmod(address, 0o622)
            deadline = monotonic() + WAIT
            while (remaining := deadline - monotonic()) > 0:
                server.settimeout(remaining)
                conn, _ = server.accept()
                with conn:
                    try:
                        _peer(conn, controller)
                    except ValueError:
                        continue
                    conn.settimeout(max(0.001, min(5, deadline - monotonic())))
                    if conn.recv(1):
                        raise ValueError('unexpected Gatekeeper input')
                    # Only the operator fixes the target. Never forward arguments or votes.
                    card = approval.decide(args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha)
                    conn.sendall(canonical(_card(card, args)))
                    break
            else:
                raise TimeoutError('Gatekeeper peer deadline exceeded')
        finally:
            os.unlink(address)
    return {'status': 'card_delivered', 'can_tapeout': False, 'work_released': False}


def request(args):
    if os.geteuid() != controller_uid():
        raise ValueError('expected dedicated Pi controller')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(225)
        conn.connect(_address(args))
        _peer(conn, args.request_card)
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile('rb') as stream:
            raw = stream.read(LIMIT)
    if not raw or len(raw) >= LIMIT:
        raise ValueError('invalid Gatekeeper response')
    return _card(parse_json(raw), args)
