"""CPU usage for one Pre-HG1 pass. Only the external ledger carries usage across passes."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import sys
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, Protocol

from prism_core.compute_budget import cpu_ms_to_minutes_ceil, estimate_pre_hg1_budget, evaluate_pre_hg1_budget
from .oracle_cpu import Samples
from .pre_hg1_ledger import write_pre_hg1_cpu_ledger


def _running_children_ms() -> int:
    """Linux admission snapshot for concurrent children not yet reaped by os.times()."""
    try:
        ticks = os.sysconf('SC_CLK_TCK')
        pending = {pid for path in Path('/proc/self/task').glob('*/children') for pid in path.read_text().split()}
    except (AttributeError, OSError, ValueError):
        return 0
    total = 0
    seen: set[str] = set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        try:
            # After the closing ')' field 3 is state, 14..17 are utime/stime/cutime/cstime.
            fields = Path('/proc', pid, 'stat').read_bytes().rsplit(b')', 1)[1].split()
            total += sum(map(int, fields[11:15]))
            for path in Path('/proc', pid, 'task').glob('*/children'):
                pending.update(path.read_text().split())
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

    mode: str = ''
    history: dict[str, dict[str, int]] = field(default_factory=dict)
    samples: Samples = field(init=False)
    _peak: int = 0
    _lock: Lock = field(default_factory=Lock)
    estimate: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self.samples = Samples(self.elapsed_ms)

    def check_cpu(self) -> None:
        if self.policy and evaluate_pre_hg1_budget(self.policy, spent_pre_hg1_cpu_ms=self.spent_ms())['budget_reached']:
            raise _CapReached

    def elapsed_ms(self) -> int:
        with self._lock:
            cpu_ms = _process_cpu_ms() - self.cpu + _running_children_ms()
            self._peak = max(self._peak, 1, int((monotonic() - self.started) * 1000), cpu_ms)
            return self._peak

    def spent_ms(self) -> int:
        return self.prior + self.elapsed_ms()

    def finish_usage(self) -> dict[str, Any] | None:
        total = self.charge() if self.active else self.spent_ms()
        if not self.policy:
            return None
        usage = evaluate_pre_hg1_budget(self.policy, spent_pre_hg1_cpu_ms=total)
        return usage if self.ledger is not None or usage['budget_reached'] else None

    def charge(self) -> int:
        if self.active and self.ledger is not None:
            self.total = self.spent_ms()
            # A failed pass still debits its actual usage. Preserve previous durations
            # for interrupted checks; sampled costs never feed back into this debit.
            if self.mode:
                saved = self.history.setdefault(self.mode, {})
                for key, values in self.samples.items():
                    if values and None not in values:
                        saved[key] = sum(v for v in values if v is not None)
            write_pre_hg1_cpu_ledger(self.ledger, self.total, timings=self.history)
            self.active = False
        return self.total


class _EvidencePass(Protocol):
    def emit(self, **stage: Any) -> None: ...
    def halt(self, action: str, summary: str, reasons: list[dict[str, str]], blocker: str,
             detail: str, **extra: Any) -> dict[str, Any]: ...


def _forecast(
    ctx: _EvidencePass, meter: _PassMeter, usage: dict[str, Any], work_ids: list[str],
    spot: str, costs: dict[str, int | None],
) -> dict[str, Any] | None:
    estimate = meter.estimate = estimate_pre_hg1_budget(usage, costs, spot)
    minutes = estimate['estimated_cpu_minutes']
    duration = f'{minutes} CPU分' if minutes is not None else f'不明（既知分 {cpu_ms_to_minutes_ceil(estimate["known_cpu_ms"])} CPU分）'
    summary = (f'Pre-HG1 上限 {usage["pre_hg1_max_cpu_minutes"]}・累積 {usage["spent_cpu_minutes"]}・'
               f'残り {usage["remaining_cpu_minutes"]} CPU分・抜き取り {spot or "なし"}・見込み {duration}')
    if spot:
        spot_ms = [v for k, v in costs.items() if k in ('controls:' + spot, 'probes:' + spot)]
        subtotal = sum(v for v in spot_ms if v is not None)
        summary += f'（抜き取り既知分 {cpu_ms_to_minutes_ceil(subtotal)}・その他既知分 {cpu_ms_to_minutes_ceil(estimate["known_cpu_ms"] - subtotal)} CPU分）'
    if estimate['unknown']:
        summary += '・未確認 ' + ', '.join(estimate['unknown'])
    if estimate['insufficient']:
        summary += '・検査開始前に停止（未実施）・次の担当は持ち主'
    print(summary, file=sys.stderr, flush=True)
    if not estimate['insufficient']:
        ctx.emit(stage_action='Pre-HG1 CPU estimate', outcome='RUNNING', summary=summary, skeleton_status='Pending')
        return None
    meter.active = False
    return ctx.halt(
        'Pre-HG1 CPU Budget Check', summary, [{
            'code': 'PRE_HG1_BUDGET_INSUFFICIENT', 'node': 'budget', 'owner': 'human',
            'target': 'compute_budget.pre_hg1_max_cpu_minutes', 'actual': summary,
            'threshold': '見込み < 残りCPU時間',
            'next_action': '検査は未実行です。見込みと残量を確認し、必要なら持ち主が上限変更を承認してください',
        }], 'pre_hg1_budget_insufficient', summary, pre_hg1_budget=usage, unverified_works=work_ids,
    )
