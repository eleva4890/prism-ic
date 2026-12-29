"""Verify the two ledgers together under their respective locks."""
from contextlib import contextmanager
from prism_core.canonical import digest
from prism_core.compute_budget import require_hg2_cpu
from .oracle_cpu import final_usage
from .epoch_usage import inspect


@contextmanager
def locked_snapshot(root, path, repo, frozen, plan, totals=None):
    from .personal import directory
    from .work_ledger import exclusive_work_ledgers
    from .pre_hg1_ledger import exclusive_cpu_ledger
    from .oracle_cpu import final_meter
    cpu = plan['compute_budget']
    with exclusive_work_ledgers(root, path, None, read_only=True):
        search = inspect(path, frozen, repo, plan)
        hpath = directory(root, repo) / f'hg2-cpu-{frozen}.json'
        with exclusive_cpu_ledger(None if final_meter.get() else hpath):
            final = final_usage(hpath)
            if hpath.exists() and final.get('timings') != dict(phase='hg2', frozen_commit=frozen, repo_id=repo, pending=0):
                raise ValueError('compute_budget_unverified: interrupted final measurement')
            used = final['spent_cpu_ms']
            require_hg2_cpu(cpu['hg2_cpu_minutes'], used, completed=True)
            if search['spent_cpu_ms'] > (cpu['max_cpu_minutes'] - cpu['hg2_cpu_minutes']) * 60000:
                raise ValueError('compute_budget_exceeded:hg2_cpu_reserve')
            if used + search['spent_cpu_ms'] > cpu['max_cpu_minutes'] * 60000:
                raise ValueError('compute_budget_exceeded: combined Epoch CPU')
            if totals is not None:
                totals.update(search_and_qualification_ms=search['spent_cpu_ms'], hg2_ms=used,
                              total_ms=used+search['spent_cpu_ms'])
            yield digest([search, final])


def snapshot(root, path, repo, frozen, plan, totals=None):
    with locked_snapshot(root, path, repo, frozen, plan, totals) as value:
        return value


@contextmanager
def decision_window(root, bound):
    """The signing decision cannot race a new search or another fresh run."""
    if not bound.get('publication'):
        yield
        return
    from .verification_release import check_current
    current = bound['publication']
    row = current['record']
    path, expected = bound['accounting']
    with locked_snapshot(root, path, row['repository_id'], row['frozen_commit'],
                         bound['layer0']['review_evidence'] | {'compute_budget': bound['cpu_limits']}) as actual:
        if actual != expected:
            raise ValueError('compute_budget_unverified: usage changed during HG2 review')
        check_current(current)
        yield
