"""Bind receipts to authenticated attempts. Timing is independent of this identity."""
from contextlib import contextmanager
from prism_core.canonical import digest
from .epoch_usage import inspect


@contextmanager
def locked_snapshot(root, path, repo, frozen, plan, totals=None):
    from .work_ledger import exclusive_work_ledgers
    with exclusive_work_ledgers(root, path, None, read_only=True):
        search = inspect(path, frozen, repo, plan)
        yield digest(search)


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
    usage_plan = {
        **bound['layer0']['review_evidence'],
        'epoch': int(bound['layer0']['parent_hg1']['epoch']),
    }
    with locked_snapshot(root, path, row['repository_id'], row['frozen_commit'],
                         usage_plan) as actual:
        if actual != expected:
            raise ValueError('compute_budget_unverified: usage changed during HG2 review')
        check_current(current)
        yield
