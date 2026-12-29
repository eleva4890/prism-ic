"""External storage shared by the Work accountant and ledger locks."""
from __future__ import annotations

from pathlib import Path
from typing import Any
import tempfile

from prism_core.canonical import digest
from .git_snapshot import require_external


def _external_sidecar(root_path: Path, raw: Path | str) -> Path:
    base = Path(raw)
    require_external(root_path, base)
    sidecar = base.with_name(f'{base.name}.budget.json')
    require_external(root_path, sidecar)
    return sidecar


def _fallback_receipts_budget_path(receipts_in_path: Path) -> Path:
    key = digest({'schema': 'prism.readonly-receipts-budget/v1', 'receipts_in': str(receipts_in_path.resolve(strict=False))})[:24]
    return Path.home() / '.local' / 'state' / 'prism' / 'receipt-budgets' / f'{key}.budget.json'


def _checked_accounting_path(root_path: Path, path: Path, seen: set[str], dest: list[Path]) -> None:
    if path.is_symlink():
        raise ValueError('compute budget accounting file must not be a symlink')
    require_external(root_path, path)
    key = str(path.resolve(strict=False))
    if key not in seen:
        seen.add(key)
        dest.append(path)


def _resolve_budget_paths(
    root_path: Path, *, budget_ledger: Path | str | None = None, trial_ledger: Path | str | None = None,
    receipts_in: Path | str | None = None, receipts_out: Path | str | None = None,
) -> tuple[list[Path], list[Path], dict[Path, Path]]:
    """Resolve external read sources, write targets and read-only fallbacks for monotonic compute budget accounting.

    Every source named by the caller is also a write target. A later run may name only one of them, for example
    the same ``receipts_in`` without the trial ledger, and must still find the latest cumulative usage there.
    """
    read_paths: list[Path] = []
    write_paths: list[Path] = []
    seen_r: set[str] = set()
    seen_w: set[str] = set()
    budget_p = Path(budget_ledger) if budget_ledger is not None else None
    trial_sc = _external_sidecar(root_path, trial_ledger) if trial_ledger is not None else None
    ri_sc = _external_sidecar(root_path, receipts_in) if receipts_in is not None else None
    ri_fb = _fallback_receipts_budget_path(Path(receipts_in)) if receipts_in is not None else None
    ro_sc = _external_sidecar(root_path, receipts_out) if receipts_out is not None else None
    # Import any recoverable usage from the pre-migration temporary fallback.
    if ri_fb is not None:
        legacy = Path(tempfile.gettempdir()) / 'prism-budget-accounting' / ri_fb.name
        if legacy.exists() or legacy.is_symlink():
            _checked_accounting_path(root_path, legacy, seen_r, read_paths)
    for cand in (budget_p, trial_sc, ri_sc, ri_fb, ro_sc):
        if cand is not None:
            _checked_accounting_path(root_path, cand, seen_r, read_paths)
    for cand in (ri_sc, budget_p, trial_sc, ro_sc):
        if cand is not None:
            _checked_accounting_path(root_path, cand, seen_w, write_paths)
    fallbacks = {ri_sc: ri_fb} if ri_sc is not None and ri_fb is not None else {}
    return read_paths, write_paths, fallbacks


def _merge_budget_statuses(primary: dict[str, Any], secondary: dict[str, Any]) -> dict[str, Any]:
    """Combine work-level and chip-wide budget statuses conservatively (fail-closed)."""
    violations = list(dict.fromkeys([*primary['violations'], *secondary['violations']]))
    warnings = list(dict.fromkeys([*primary['warnings'], *secondary['warnings']]))
    hard_stop = bool(primary['hard_stop'] or secondary['hard_stop'])
    if not primary['usage_verified'] or not secondary['usage_verified']:
        status = 'UNVERIFIED'
    elif hard_stop:
        status = 'STOP'
    elif warnings:
        status = 'WARN'
    else:
        status = 'OK'
    return {**primary, 'status': status, 'usage_verified': primary['usage_verified'] and secondary['usage_verified'],
            'hard_stop': hard_stop or status == 'UNVERIFIED', 'warnings': warnings, 'violations': violations}
