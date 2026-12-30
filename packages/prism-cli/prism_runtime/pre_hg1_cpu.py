"""Reference timing for a single evidence pass, independent of any gate."""
import os
from time import monotonic
from .oracle_cpu import Samples, Observations


def _process_cpu_ms():
    try:
        t = os.times()
        return round((t.user + t.system + t.children_user + t.children_system) * 1000)
    except (AttributeError, OSError, NotImplementedError):
        return None


class _PassMeter:
    def __init__(self):
        self.started = monotonic()
        self.cpu = _process_cpu_ms()
        self.samples = Samples(self.elapsed_ms)

    def elapsed_ms(self):
        now = _process_cpu_ms()
        return max(0, now - self.cpu) if now is not None and self.cpu is not None else None

    def summary(self):
        timing = Observations()
        timing.nodes = self.samples
        value = self.elapsed_ms()
        return {**timing.summary(), 'cpu_ms': value, 'status': 'complete' if value is not None else 'unknown',
                'wall_ms': round((monotonic() - self.started) * 1000)}
