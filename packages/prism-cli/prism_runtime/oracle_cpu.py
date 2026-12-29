"""Per-child CPU accounting. Probe estimates and actual charges use separate sinks."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from .pre_hg1_ledger import accounting_home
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
    launch_failed: bool = False
    before_next: Callable[[], None] | None = None
    isolated: bool = False

    def current(self) -> int:
        pid = self.pid
        if pid is None:
            return self.ms or 0
        # Provisional admission estimate only. Reaped children already
        # contribute to cutime/cstime. Never debit this snapshot.
        ticks = 0
        pending, seen = {str(pid)}, set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            proc = Path('/proc', current)
            try:
                fields = (proc / 'stat').read_bytes().rsplit(b') ', 1)[1].split()
                ticks += sum(map(int, fields[11:15]))
                for task in (proc / 'task').glob('*/children'):
                    pending.update(task.read_text().split())
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
        return (self.ms or 0) + (ticks * 1000 // os.sysconf('SC_CLK_TCK') if self.pid == pid else 0)

    def completed(self) -> int:
        # Setup failure before spawning any process consumes no child CPU.
        return 0 if self.pid is None and self.ms is None and not self.unknown else self.measured()

    def measured(self) -> int:
        if self.ms is None or self.unknown:
            raise ValueError('compute_budget_unverified: oracle CPU usage unavailable')
        return self.ms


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


@dataclass
class FinalMeter:
    limit: int
    prior: int
    binding: dict
    path: Path
    running: int = 0
    search: int = 0
    total: int | None = None

    def check(self, in_flight: int = 0, *, completed=False):
        from prism_core.compute_budget import require_hg2_cpu
        require_hg2_cpu(self.limit, self.prior + in_flight, completed=completed)
        if self.total is not None and self.search + self.prior + in_flight > self.total - int(not completed):
            raise ValueError('compute_budget_exceeded: Epoch CPU')

    def status(self, status, in_flight, *, completed=False):
        try:
            self.check(in_flight, completed=completed)
        except ValueError as exc:
            return dict(status, hard_stop=True, status='STOP', violations=[*status['violations'], str(exc)])
        return status

    def begin(self):
        self.running += 1
        self.save()

    def end(self, ms):
        self.prior += ms
        self.running -= 1
        self.save()

    def save(self):
        from .pre_hg1_ledger import write_pre_hg1_cpu_ledger
        timings = dict(self.binding, pending=self.running)
        for target in (_hg2_checkpoint(self.path), self.path):
            write_pre_hg1_cpu_ledger(target, self.prior, timings=timings)


def _hg2_checkpoint(path):
    from prism_core.canonical import digest
    return accounting_home()/'.prism'/'epoch-floors'/('hg2-' + digest(str(path.resolve())) + '.json')


def final_usage(path):
    from .pre_hg1_ledger import read_cpu_state
    state = read_cpu_state(path)
    if read_cpu_state(_hg2_checkpoint(path)) != state:
        raise ValueError('compute_budget_unverified: rolled back or incomplete HG2 accounting')
    return state


final_meter: ContextVar[FinalMeter | None] = ContextVar('final_meter', default=None)


@contextmanager
def hg2_verification(root, repo_id, frozen):
    """Only the Gate's fresh measurement can spend this authenticated CPU allocation."""
    from . import personal
    from .git_snapshot import Revision
    from .documents import parse_json
    from .pre_hg1_ledger import exclusive_cpu_ledger
    plan = parse_json(Revision.at(root, frozen).read_head()['governance/plan.json'])
    limit = plan['compute_budget'].get('hg2_cpu_minutes')
    if limit is None:
        yield
        return
    path = personal.directory(root, repo_id) / f'hg2-cpu-{frozen}.json'
    binding = dict(phase='hg2', frozen_commit=frozen, repo_id=repo_id)
    with exclusive_cpu_ledger(path):
        state = final_usage(path)
        if path.exists() and state.get('timings') != dict(binding, pending=0):
            raise ValueError('compute_budget_unverified: interrupted or foreign HG2 measurement')
        meter = FinalMeter(limit, state['spent_cpu_ms'], binding, path)
        if 'design_contract' in plan:
            from .epoch_usage import inspect, ledger
            meter.search = inspect(ledger(root, None, plan), frozen, repo_id, plan)['spent_cpu_ms']
            meter.total = plan['compute_budget']['max_cpu_minutes'] * 60000
            if meter.search > meter.total - limit * 60000:
                raise ValueError('compute_budget_exceeded:hg2_cpu_reserve')
        meter.check()
        token = final_meter.set(meter)
        try:
            yield
            if meter.running:
                raise ValueError('compute_budget_unverified: incomplete HG2 accounting')
            meter.check(completed=True)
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
        pid, status, usage = os.wait4(self.pid, wait_flags)
        sink = _samples.get()
        charge = _charge.get()
        if pid and charge is not None:
            charge.pid = None
            charge.ms = (charge.ms or 0) + round((usage.ru_utime + usage.ru_stime) * 1000)
        if pid and sink is not None:
            sink.append(round((usage.ru_utime + usage.ru_stime) * 1000) if status == 0 else None)
        return pid, status


def run_oracle_process(cmd: list[str], *, timeout: int, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
    if not hasattr(os, 'wait4'):
        raise ValueError('compute_budget_unverified: wait4 required for per-oracle CPU accounting')
    if not sys.platform.startswith('linux'):
        raise ValueError('compute_budget_unverified: Linux subreaper required')
    if _charge.get() is not None and active_charge().unknown:
        raise ValueError('compute_budget_unverified: previous measurement incomplete')
    charge = _charge.get()
    if charge is not None and charge.ms is not None and charge.before_next:
        charge.before_next()
    first = charge is not None and charge.ms is None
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
                if marker == b'0':
                    if charge is not None and first:
                        charge.launch_failed = True
                    raise ValueError('oracle executable did not start')
                if marker != b'1':
                    if charge is not None:
                        charge.unknown = True
                    raise ValueError('compute_budget_unverified: incomplete descendant accounting')
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)
    if child.returncode is None:
        raise ValueError('compute_budget_unverified: missing exit code')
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
