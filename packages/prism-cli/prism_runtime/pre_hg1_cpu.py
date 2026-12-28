"""CPU usage for one Pre-HG1 pass. Only the external ledger carries usage across passes."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from time import monotonic
from typing import Any

from prism_core.compute_budget import evaluate_pre_hg1_budget
from .pre_hg1_ledger import write_pre_hg1_cpu_ledger


def _running_children_ms() -> int:
    """Linux admission snapshot for concurrent children not yet reaped by os.times()."""
    try:
        ticks = os.sysconf('SC_CLK_TCK')
        pending = {pid for path in Path('/proc/self/task').glob('*/children') for pid in path.read_text().split()}
    except (AttributeError, OSError, ValueError):
        return 0
    total = 0
    for pid in pending:
        try:
            # After the closing ')' field 3 is state, 14..17 are utime/stime/cutime/cstime.
            fields = Path('/proc', pid, 'stat').read_bytes().rsplit(b')', 1)[1].split()
            total += sum(map(int, fields[11:15]))
        except (IndexError, ValueError, OSError):
            continue  # Reaped concurrently. The next cumulative sample includes its usage.
    return total * 1000 // ticks


def _process_cpu_ms() -> int:
    """K-50: Return cumulative process + children CPU time in milliseconds."""
    t = os.times()
    return int((t.user + t.system + t.children_user + t.children_system) * 1000)


class _CapReached(Exception):
    pass


@dataclass
class _PassMeter:
    ledger: Path | None
    started: float = field(default_factory=monotonic)
    cpu: int = field(default_factory=_process_cpu_ms)
    prior: int = 0
    active: bool = False
    total: int = 0

    policy: dict[str, Any] = field(default_factory=dict)

    def check_cpu(self) -> None:
        if self.policy and evaluate_pre_hg1_budget(self.policy, spent_pre_hg1_cpu_ms=self.spent_ms())['budget_reached']:
            raise _CapReached

    def elapsed_ms(self) -> int:
        cpu_ms = _process_cpu_ms() - self.cpu + _running_children_ms()
        return max(1, int((monotonic() - self.started) * 1000), cpu_ms)

    def spent_ms(self) -> int:
        return self.prior + self.elapsed_ms()

    def charge(self) -> int:
        if self.active and self.ledger is not None:
            self.total = self.spent_ms()
            write_pre_hg1_cpu_ledger(self.ledger, self.total)
            self.active = False
        return self.total
