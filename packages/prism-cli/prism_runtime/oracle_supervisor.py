"""Isolated Linux child subreaper. Only the parent can consume the completion marker."""
import ctypes
import os
import signal
import subprocess
import sys
import time


def main():
    fd = int(sys.argv[1])
    os.set_inheritable(fd, False)
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'subreaper unavailable')
    stopping = False

    def cancel(*_args):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, cancel)
    try:
        child = subprocess.Popen(sys.argv[2:], close_fds=True)
    except OSError:
        os.write(fd, b'0')
        os.close(fd)
        return 127
    status = None
    while True:
        try:
            pid, rc, _ = os.wait4(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid == child.pid:
            status = child.returncode = os.waitstatus_to_exitcode(rc)
        if not pid:
            if stopping:
                # Direct descendants cannot have their pid reused before this loop reaps them.
                with open(f'/proc/self/task/{os.getpid()}/children', encoding='ascii') as handle:
                    for name in handle.read().split():
                        try:
                            os.kill(int(name), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
            time.sleep(.005)
    if status is None:
        raise RuntimeError('missing verifier status')
    os.write(fd, b'1')
    os.close(fd)
    return status if status >= 0 else 128 - status


if __name__ == '__main__':
    sys.exit(main())
