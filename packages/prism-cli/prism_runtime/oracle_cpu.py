"""Per-child CPU observations for concurrent Pre-HG1 probes, separate from the budget debit."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
import signal
import subprocess
from typing import Any, Callable

_samples: ContextVar[list[int | None] | None] = ContextVar('oracle_cpu_ms', default=None)
_snapshot: ContextVar[Callable[[], int] | None] = ContextVar('oracle_cpu_snapshot', default=None)


class Samples(dict[str, list[int | None]]):
    def __init__(self, snapshot: Callable[[], int]):
        super().__init__()
        self.snapshot = snapshot


@contextmanager
def observe(samples: Samples | None, key: str | None):
    if samples is None:
        yield
        return
    # A timeout or an incomplete group must not replace a previously completed sample.
    sink = samples.setdefault(key, []) if key else []
    callback = _snapshot.set(samples.snapshot)
    token = _samples.set(sink)
    try:
        yield
    except BaseException:
        sink.append(None)
        raise
    finally:
        _samples.reset(token)
        _snapshot.reset(callback)


class _MeteredProcess(subprocess.Popen[bytes]):
    # CPython's POSIX wait loop holds its per-child wait lock here. Reading
    # RUSAGE_CHILDREN around each job would count concurrent siblings repeatedly.
    def _try_wait(self, wait_flags: int) -> tuple[int, int]:
        pid, status, usage = os.wait4(self.pid, wait_flags)
        sink = _samples.get()
        if pid and sink is not None:
            sink.append(round((usage.ru_utime + usage.ru_stime) * 1000) if status == 0 else None)
        return pid, status


def run_oracle_process(cmd: list[str], *, timeout: int, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
    if _samples.get() is None or not hasattr(os, 'wait4'):
        return subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)
    with _MeteredProcess(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, **kwargs) as child:
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        except BaseException:
            try:
                snapshot = _snapshot.get()
                if snapshot:
                    snapshot()  # Orphaned descendants may not reach the wrapper's wait4 usage.
            finally:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
            raise
        return subprocess.CompletedProcess(cmd, child.returncode, stdout, stderr)
