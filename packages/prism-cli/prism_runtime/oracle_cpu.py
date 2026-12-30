"""Reference CPU timing and verifier lifecycle tracking."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import errno
import os
import sys
import subprocess
from typing import Any, Callable

_samples: ContextVar[list[int | None] | None] = ContextVar('oracle_cpu_ms', default=None)
_snapshot: ContextVar[Callable[[], int] | None] = ContextVar('oracle_cpu_snapshot', default=None)


@dataclass
class Charge:
    pid: int | None = None
    ms: int | None = None
    unknown: bool = False
    timing_missing: bool = False
    started: bool = False
    launch_failed: bool = False
    before_next: Callable[[], None] | None = None
    isolated: bool = False

    @property
    def attempted(self) -> bool:
        # A missing time sample cannot erase a started attempt.
        return (self.started or self.unknown or self.ms is not None) and not self.launch_failed

    def completed(self) -> int | None:
        if self.unknown or self.pid is not None:
            raise ValueError('oracle process cleanup not confirmed')
        return self.measured()

    def measured(self) -> int | None:
        return None if self.unknown or self.timing_missing else self.ms


_charge: ContextVar[Charge | None] = ContextVar('oracle_charge', default=None)


@contextmanager
def charging(charge: Charge):
    token = _charge.set(charge)
    try:
        yield charge
    finally:
        _charge.reset(token)


def active_charge() -> Charge:
    return _charge.get() or Charge()


class Observations:
    """Best-effort timing for one execution. Never persisted as attempt authority."""
    def __init__(self):
        self.nodes = {}

    def add(self, name, ms):
        self.nodes.setdefault(name, []).append(ms)

    def summary(self):
        def summarize(values):
            known = [ms for ms in values if type(ms) is int and ms >= 0]
            return {'cpu_ms': sum(known) if known else None,
                    'status': 'unknown' if not known else 'complete' if len(known) == len(values) else 'partial'}
        return {**summarize([v for values in self.nodes.values() for v in values]),
                'by_node': {name: summarize(values) for name, values in sorted(self.nodes.items()) if values}}


final_meter: ContextVar[Observations | None] = ContextVar('final_meter', default=None)


@contextmanager
def hg2_verification(root, repo_id, frozen):
    """Fresh HG2 verification is read-only with respect to Work attempts."""
    token = final_meter.set(Observations())
    try:
        yield final_meter.get()
    finally:
        final_meter.reset(token)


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
        try:
            pid, status, usage = os.wait4(self.pid, wait_flags)
        except (AttributeError, NotImplementedError, OSError) as exc:
            if isinstance(exc, OSError) and exc.errno != errno.ENOSYS:
                raise
            pid, status = os.waitpid(self.pid, wait_flags)
            usage = None
        sink = _samples.get()
        charge = _charge.get()
        if pid and charge is not None:
            charge.pid = None
            if usage is not None:
                charge.ms = (charge.ms or 0) + round((usage.ru_utime + usage.ru_stime) * 1000)
            else:
                charge.timing_missing = True
            charge.started = True
        if pid and sink is not None:
            sink.append(round((usage.ru_utime + usage.ru_stime) * 1000) if usage is not None and status == 0 else None)
        return pid, status


class OracleExecutionError(ValueError):
    """The verifier could not be safely launched or reaped."""


def run_oracle_process(cmd: list[str], *, timeout: int, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
    if not sys.platform.startswith('linux'):
        raise OracleExecutionError('compute_budget_unverified: Linux subreaper required')
    if _charge.get() is not None and active_charge().unknown:
        raise OracleExecutionError('compute_budget_unverified: previous measurement incomplete')
    charge = _charge.get()
    if charge is not None and charge.attempted and charge.before_next:
        charge.before_next()
    first = charge is not None and not charge.started
    read_fd, write_fd = os.pipe()
    runner = [sys.executable, '-I', '-S', str(Path(__file__).with_name('oracle_supervisor.py')), str(write_fd), *cmd]
    try:
        with _MeteredProcess(runner, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                             pass_fds=(write_fd,), **kwargs) as child:
            os.close(write_fd)
            write_fd = -1
            charge = _charge.get()
            if charge is not None:
                charge.pid = child.pid
                charge.started = True
            try:
                import time
                deadline = time.monotonic() + timeout if timeout is not None else None
                while True:
                    left = deadline - time.monotonic() if deadline is not None else None
                    try:
                        stdout, stderr = child.communicate(timeout=min(left if left is not None else 0.2, 0.2) if charge and charge.before_next else left)
                        break
                    except subprocess.TimeoutExpired:
                        if deadline is not None and time.monotonic() >= deadline:
                            raise
                        if charge and charge.before_next:
                            charge.before_next()
            except BaseException:
                child.terminate()
                try:
                    child.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                raise
            finally:
                marker = os.read(read_fd, 1)
                if charge is not None and marker in (b'0', b'1') and child.returncode is not None:
                    if charge.pid is not None:
                        charge.timing_missing = True
                    charge.pid = None
                if marker == b'0':
                    if charge is not None and first:
                        charge.launch_failed = True
                    raise OracleExecutionError('oracle executable did not start')
                if marker != b'1':
                    if charge is not None:
                        charge.unknown = True
                    raise OracleExecutionError('compute_budget_unverified: incomplete descendant accounting')
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)
    if child.returncode is None:
        raise OracleExecutionError('compute_budget_unverified: missing exit code')
    return subprocess.CompletedProcess(cmd, child.returncode, stdout, stderr)


def monitored_charge(accountant, *, standalone=False):
    def check():
        with accountant.lock:
            if standalone:
                accountant.charges['single'] = charge
            try:
                status = accountant.evaluate_locked(completing=True)
                if status['hard_stop'] or accountant.budget_stopped:
                    accountant.budget_stopped = True
                    accountant.stop_statuses.append(status)
                    raise ValueError('compute budget reached before next verifier execution')
            finally:
                if standalone:
                    accountant.charges.pop('single', None)
    charge = Charge(before_next=check, isolated=hasattr(accountant, 'epoch_binding'))
    return charge
