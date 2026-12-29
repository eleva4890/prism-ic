"""Serialize independent work runs, retaining a crash marker across the Oracle and both writes."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import errno
import hashlib
import os
from pathlib import Path
import stat
from typing import BinaryIO

from prism_core.canonical import canonical
from prism_core.compute_budget import validate_accounting_document
from .documents import load_json, parse_json
from .git_snapshot import require_external
from .oracle_sandbox import BudgetAccountant, _resolve_budget_paths


def _fingerprint(path: Path) -> bytes:
    try:
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
            raise ValueError('compute_budget_unverified:expected a regular ledger file')
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest().encode()
    except FileNotFoundError:
        return b'-'


def _stamp(stream: BinaryIO, state: bytes) -> None:
    stream.seek(0)
    stream.write(state)
    stream.truncate()
    stream.flush()
    os.fsync(stream.fileno())


def _lock(path: Path, stack: ExitStack, read_only: bool) -> BinaryIO | None:
    import fcntl
    marker = path.with_name(path.name + '.lock')
    if not read_only:
        marker.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDONLY if read_only else os.O_RDWR | os.O_CREAT
    try:
        fd = os.open(marker, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except FileNotFoundError:
        if read_only:
            return None  # Pre-lock ledger. The history/accounting checks still apply.
        raise
    stream = stack.enter_context(os.fdopen(fd, 'rb' if read_only else 'r+b'))
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('compute_budget_unverified:invalid Work lock')
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if read_only else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ValueError('Work budget ledger already in use') from exc
    return stream


class WorkLedgerSession:
    def __init__(self, streams: dict[Path, BinaryIO], trial: Path | None, sidecar: Path | None):
        self.streams = streams
        self.pairs: dict[Path, Path] = {}
        if trial is not None and sidecar is not None:
            self.pairs[sidecar] = trial
        self.active = False
        self.dag: BudgetAccountant | None = None

    def fingerprint(self, path: Path) -> bytes:
        if path in self.pairs:
            return _fingerprint(path) + b':' + _fingerprint(self.pairs[path])
        # Explicit budget and receipt sources may legitimately advance independently.
        if not path.is_file():
            return b'-'
        doc = load_json(path)
        _, epochs = validate_accounting_document(doc, epoch=doc['epoch'])
        return b'usage=' + canonical(epochs)

    def matches(self, path: Path, prior: bytes) -> bool:
        if prior == b'present':
            return path.is_file()  # migrate old presence-only stamps after a successful run
        current = self.fingerprint(path)
        if not (prior.startswith(b'usage=') and current.startswith(b'usage=')):
            return prior == current
        from .oracle_sandbox import _merge_epoch_monotonic
        new = parse_json(current[6:])
        # A named trial pair may supply an axis omitted by a newer explicit
        # ledger. Both are locked and independently validated before execution.
        for sidecar in self.pairs:
            if sidecar.is_file():
                _, paired = validate_accounting_document(load_json(sidecar), epoch=1)
                for epoch, usage in paired.items():
                    if epoch in new:
                        _merge_epoch_monotonic(new[epoch], usage)
        restored = canonical(new)
        for epoch, old in parse_json(prior[6:]).items():
            if epoch not in new:
                return False
            _merge_epoch_monotonic(new[epoch], old)
        return canonical(new) == restored

    def begin(self, dag: BudgetAccountant | None = None) -> None:
        self.dag = dag
        for stream in self.streams.values():
            _stamp(stream, b'in-progress')
        self.active = True

    def finish(self) -> None:
        if self.active:
            for path, stream in self.streams.items():
                _stamp(stream, self.fingerprint(path))
                binding = getattr(self.dag, 'epoch_binding', None)
                if (binding and binding[3] and path == binding[0].resolve()
                        and os.fstat(stream.fileno()).st_uid == os.geteuid()):
                    os.fchmod(stream.fileno(), 0o660)
            self.active = False


@contextmanager
def exclusive_work_ledgers(
    root: Path, budget: Path | str | None, trials: Path | str | None,
    receipts_in: Path | str | None = None, receipts_out: Path | str | None = None, *, read_only: bool = False,
):
    paths, _, fallbacks = _resolve_budget_paths(
        root, budget_ledger=budget, trial_ledger=trials, receipts_in=receipts_in, receipts_out=receipts_out,
    )
    trial = Path(trials).resolve() if trials is not None else None
    if trials is not None and Path(trials).is_symlink():
        raise ValueError('trial ledger must not be a symlink')
    sidecar = trial.with_name(trial.name + '.budget.json') if trial else None
    targets = {p.resolve() for p in paths}
    records = targets | ({trial} if trial else set())
    if trial in targets or any(p.with_name(p.name + '.lock') in records for p in targets):
        raise ValueError('compute_budget_unverified:overlapping ledger and lock paths')
    with ExitStack() as stack:
        streams: dict[Path, BinaryIO] = {}
        session = WorkLedgerSession(streams, trial, sidecar)
        for path in sorted(targets):
            require_external(root, path)
            try:
                stream = _lock(path, stack, read_only)
            except OSError as exc:
                # A read-only receipt source uses the existing writable fallback.
                if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS) or path not in {p.resolve() for p in fallbacks} or path == sidecar:
                    raise
                continue
            if stream is not None:
                streams[path] = stream
            prior = stream.read(65537) if stream is not None else b''
            # An explicit --budget-ledger can be the very same Work sidecar.
            if len(prior) == 129 and prior[64:65] == b':' and path.name.endswith('.budget.json'):
                paired = path.with_name(path.name.removesuffix('.budget.json'))
                require_external(root, paired)
                session.pairs[path] = paired
            try:
                valid = not prior or session.matches(path, prior)
            except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
                raise ValueError(f'compute_budget_unverified:invalid Work ledger or marker: {exc}') from exc
            if not valid:
                raise ValueError('compute_budget_unverified:interrupted run or changed Work ledger. Restore verified records.')
            if path == sidecar and not prior and path.exists() and trial is not None and (not trial.exists() or not trial.stat().st_size):
                try:
                    doc = load_json(path)
                    state, _ = validate_accounting_document(doc, epoch=doc.get('epoch', 1) if isinstance(doc, dict) else 1)
                except (ValueError, OSError) as exc:
                    raise ValueError(f'compute_budget_unverified: {exc}') from exc
                if state['attempts_used']:
                    raise ValueError('compute_budget_unverified:missing trial history')
        try:
            yield session
        except Exception as exc:
            # The executor has joined all workers. Only a known Oracle error
            # with all charges and any successful trial writes settled is recoverable.
            dag = session.dag
            from .oracle_tree import GenerationChanged
            if (dag and (isinstance(exc, GenerationChanged) or any(exc is error for error in dag.failed_oracles))
                    and not dag.in_flight_start_ns and not dag.pending_trials):
                session.finish()
            raise
        else:
            session.finish()
