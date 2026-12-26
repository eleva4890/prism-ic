"""M9 test journal. A digest protects handoffs within a process, never grants authority."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from time import monotonic_ns
from unittest import SkipTest
from uuid import uuid4

from prism_core.canonical import canonical, digest
from prism_runtime.documents import load_json
from prism_runtime.scaffold import outside_git

STAGES = ('hg1', 'work', 'pvt', 'search', 'atomic', 'integration', 'eco',
          'can_tapeout', 'hg2', 'packet', 'epoch', 'comparison')


class Run:
    def __init__(self, folder: Path, revision, checks):
        if set(checks) != set(STAGES) or any(not items or len(set(items)) != len(items) for items in checks.values()):
            raise ValueError('incomplete M9 matrix')
        root, _ = outside_git(folder)
        root.mkdir(mode=0o700, exist_ok=False)
        self.path = root/'run.json'
        self.started = monotonic_ns()
        self.record = dict(schema='prism.e2e/v1', id=uuid4().hex, layer='A', authority=False,
                           simulated=['EDA', 'Pi agents', 'GitHub', 'device'], revision=revision,
                           status='not_run', stages=[
                               dict(id=f'M9-{i:02}', name=name, status='not_run',
                                    checks=dict.fromkeys(checks[name], 'not_run'))
                               for i, name in enumerate(STAGES, 1)])
        self.save()

    def save(self):
        self.record['elapsed_ns'] = monotonic_ns()-self.started
        raw = canonical(self.record)
        temporary = self.path.with_suffix('.tmp')
        with temporary.open('xb') as stream:
            stream.write(raw)
        temporary.replace(self.path)
        self.pin = sha256(raw).digest()

    def read(self):
        data = load_json(self.path)
        if sha256(canonical(data)).digest() != self.pin:
            raise ValueError('changed M9 journal')
        return data

    def execute(self, scenario, verify):
        for index, name in enumerate(STAGES):
            row = self.record['stages'][index]
            started = monotonic_ns()
            try:
                saved = self.read()
                prior = saved['stages'][:index]
                inputs = {s['name']: s['output'] for s in prior}
                row['input_sha256'] = digest([saved['revision'], inputs])
                checks = list(row['checks'])
                if len(checks) <= 1:
                    for check in checks:
                        try:
                            verify(check)
                        except BaseException as exc:
                            row['checks'][check] = 'skipped' if isinstance(exc, SkipTest) else 'fail'
                            raise
                        row['checks'][check] = 'pass'
                else:
                    def _run_check(check_name):
                        try:
                            verify(check_name)
                            return None
                        except BaseException as exc:
                            return exc

                    with ThreadPoolExecutor(max_workers=min(4, len(checks))) as pool:
                        results = list(pool.map(_run_check, checks))
                    first_exc: BaseException | None = None
                    for check, exc in zip(checks, results, strict=True):
                        if exc is None:
                            row['checks'][check] = 'pass'
                        else:
                            row['checks'][check] = 'skipped' if isinstance(exc, SkipTest) else 'fail'
                            if first_exc is None:
                                first_exc = exc
                    if first_exc is not None:
                        raise first_exc
                output = getattr(scenario, name)(inputs)
                if not isinstance(output, dict) or not output:
                    raise ValueError('missing stage output')
                self.read()
                row.update(output_sha256=digest(output), output=deepcopy(output), status='pass')
            except BaseException as exc:
                row.update(status='skipped' if isinstance(exc, SkipTest) else 'fail', error=type(exc).__name__)
                self.record['status'] = 'fail'
                raise
            finally:
                row['elapsed_ns'] = monotonic_ns()-started
                self.save()
        self.read()
        self.record['status'] = 'pass'
        self.save()
        return self.read()
