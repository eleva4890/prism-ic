"""Isolated read-only sandbox execution and integer compute-budget accounting for Oracle runs."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
import threading
from threading import Lock
import time
from typing import Any, Callable

from prism_core.canonical import canonical, commit_sha, digest
from prism_core.compute_budget import (
    build_accounting_document, evaluate_compute_budget, extract_plan_budget_policy,
    require_nonneg_int, validate_accounting_document,
)
from prism_core.schemas import validate_structured_output
from prism_core.work_contract import (
    evaluate_integration_gate, evaluate_work_gate, validate_l1_measurement, validate_oracle_path,
)
from .documents import file_hashes, load_json, parse_json
from .git_snapshot import Revision, require_external
from .oracle_artifacts import _collect_and_archive_artifacts
from .oracle_tree import ORACLE_PREFIX, oracle_tree_digest
from .toolchain_runner import resolve_oracle_toolchain_env, verify_measurement_toolchain_provenance
from .trial_ledger import load_trial_ledger
from .trials import materialize_patch_commit

FIXTURES_PREFIX = 'verify/fixtures/'
GOVERNANCE_PREFIX = 'governance/'


def _external_sidecar(root_path: Path, raw: Path | str) -> Path:
    base = Path(raw)
    require_external(root_path, base)
    sidecar = base.with_name(f'{base.name}.budget.json')
    require_external(root_path, sidecar)
    return sidecar


def _fallback_receipts_budget_path(receipts_in_path: Path) -> Path:
    key = digest({'schema': 'prism.readonly-receipts-budget/v1', 'receipts_in': str(receipts_in_path.resolve(strict=False))})[:24]
    return Path(tempfile.gettempdir()) / 'prism-budget-accounting' / f'{key}.budget.json'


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
    for cand in (budget_p, trial_sc, ri_sc, ri_fb, ro_sc):
        if cand is not None:
            _checked_accounting_path(root_path, cand, seen_r, read_paths)
    for cand in (ri_sc, budget_p, trial_sc, ro_sc):
        if cand is not None:
            _checked_accounting_path(root_path, cand, seen_w, write_paths)
    fallbacks = {ri_sc: ri_fb} if ri_sc is not None and ri_fb is not None else {}
    return read_paths, write_paths, fallbacks


def _merge_epoch_monotonic(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key in ('spent_cpu_ms', 'attempts_used', 'spent_usd_cents', 'spent_tokens'):
        target[key] = max(int(target.get(key, 0)), int(source.get(key, 0)))
    t_bw = target.setdefault('attempts_by_work', {})
    for wid, cnt in (source.get('attempts_by_work') or {}).items():
        t_bw[str(wid)] = max(int(t_bw.get(str(wid), 0)), int(cnt))


def _load_budget_accounting(
    root_path: Path, read_paths: list[Path] | Path | None, *, epoch: int, trial_ledger: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Restore monotonic cumulative compute usage for ``epoch`` across all budget and trial ledgers."""
    state: dict[str, Any] = {
        'spent_cpu_ms': 0, 'attempts_used': 0, 'attempts_by_work': {}, 'spent_usd_cents': 0, 'spent_tokens': 0,
    }
    epochs_map: dict[str, dict[str, Any]] = {}
    paths = [] if read_paths is None else ([read_paths] if isinstance(read_paths, Path) else list(read_paths))
    for read_path in paths:
        require_external(root_path, read_path)
        if read_path.is_symlink():
            raise ValueError('compute budget accounting file must not be a symlink')
        if read_path.exists():
            loaded_state, loaded_epochs = validate_accounting_document(load_json(read_path), epoch=epoch)
            _merge_epoch_monotonic(state, loaded_state)
            for ek, ev in loaded_epochs.items():
                if ek not in epochs_map:
                    epochs_map[ek] = {**ev, 'attempts_by_work': dict(ev['attempts_by_work'])}
                else:
                    _merge_epoch_monotonic(epochs_map[ek], ev)
    if trial_ledger is not None:
        prior_trials = [r for r in load_trial_ledger(Path(trial_ledger), chip_root=root_path) if r['epoch'] == epoch]
        if prior_trials and not _external_sidecar(root_path, trial_ledger).is_file():
            raise ValueError('compute_budget_unverified:missing trial budget accounting')
        work_counts: dict[str, int] = {}
        for rec in prior_trials:
            wid = str(rec['work'])
            work_counts[wid] = work_counts.get(wid, 0) + 1
        if len(prior_trials) > state['attempts_used'] or any(state['attempts_by_work'].get(w, 0) < n for w, n in work_counts.items()):
            raise ValueError('compute_budget_unverified:trial history exceeds budget accounting')
    return state, epochs_map


def _write_budget_accounting(
    root_path: Path, write_path: Path, *, epoch: int, state: dict[str, Any], prior_epochs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Atomically persist monotonic integer compute usage outside the chip repository."""
    require_external(root_path, write_path)
    if write_path.is_symlink():
        raise ValueError('compute budget accounting file must not be a symlink')
    doc = build_accounting_document(
        epoch=epoch, spent_cpu_ms=state['spent_cpu_ms'], attempts_used=state['attempts_used'],
        attempts_by_work=state['attempts_by_work'], spent_usd_cents=state['spent_usd_cents'],
        spent_tokens=state['spent_tokens'], prior_epochs=prior_epochs,
    )
    write_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = write_path.with_name(f'.{write_path.name}.tmp.{os.getpid()}.{threading.get_ident()}')
    raw = canonical(doc) + b'\n'
    fd = os.open(tmp_path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, write_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return doc


def _persist_budget_accounting(
    root_path: Path, write_paths: list[Path], fallbacks: dict[Path, Path],
    *, epoch: int, state: dict[str, Any], prior_epochs: dict[str, dict[str, Any]],
) -> None:
    for wp in write_paths:
        try:
            _write_budget_accounting(root_path, wp, epoch=epoch, state=state, prior_epochs=prior_epochs)
        except OSError as exc:
            if wp in fallbacks and exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                _write_budget_accounting(root_path, fallbacks[wp], epoch=epoch, state=state, prior_epochs=prior_epochs)
            else:
                raise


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
    return {**primary, 'status': status, 'hard_stop': hard_stop, 'warnings': warnings, 'violations': violations}


class BudgetAccountant:
    """Thread-safe integer compute-budget enforcer shared across single-Work and DAG executions."""

    def __init__(
        self, *, root_path: Path, plan: dict[str, Any], work_ids: list[str],
        budget_ledger: Path | str | None = None, trial_ledger: Path | str | None = None,
        receipts_in: Path | str | None = None, receipts_out: Path | str | None = None,
        spent_usd_cents: int = 0, spent_tokens: int | None = None,
        usage_verified: bool = True, status_only: bool = False, lock: Lock | None = None,
    ) -> None:
        self.root_path = root_path
        self.epoch = int(plan['epoch'])
        self.status_only = status_only
        self.lock = lock if lock is not None else Lock()
        self.total_policy = extract_plan_budget_policy(plan)
        self.work_policies = {wid: extract_plan_budget_policy(plan, work_id=wid) for wid in work_ids}
        caller_usd = require_nonneg_int(spent_usd_cents, 'budget.spent_usd_cents')
        self.caller_tok = require_nonneg_int(spent_tokens, 'budget.spent_tokens') if spent_tokens is not None else None
        if type(usage_verified) is not bool:
            raise ValueError('expected bool for budget.usage_verified')
        self.usage_verified = usage_verified
        read_paths, self.write_paths, self.fallbacks = _resolve_budget_paths(
            root_path, budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            receipts_in=receipts_in, receipts_out=receipts_out,
        )
        try:
            self.state, self.prior_epochs = _load_budget_accounting(root_path, read_paths, epoch=self.epoch, trial_ledger=trial_ledger)
        except (ValueError, OSError) as exc:
            raise ValueError(f'compute_budget_unverified: {exc}') from exc
        self.state['spent_usd_cents'] = max(self.state['spent_usd_cents'], caller_usd)
        if self.caller_tok is not None:
            self.state['spent_tokens'] = max(self.state['spent_tokens'], self.caller_tok)
        self.in_flight_start_ns: dict[str, int] = {}
        self.budget_stopped = False
        self.stop_statuses: list[dict[str, Any]] = []

    @property
    def eff_usd(self) -> int:
        return int(self.state['spent_usd_cents'])

    def _persist_locked(self) -> None:
        if self.write_paths and not self.status_only:
            _persist_budget_accounting(
                self.root_path, self.write_paths, self.fallbacks,
                epoch=self.epoch, state=self.state, prior_epochs=self.prior_epochs,
            )

    def evaluate_locked(
        self, *, pending_work: str | None = None, extra_attempts: int = 0, primary: str = 'total',
    ) -> dict[str, Any]:
        """Evaluate chip-wide (and optionally work-specific) budget compliance under ``self.lock``."""
        now_ns = time.monotonic_ns()
        in_flight_ms = sum(max(0, (now_ns - s_ns) // 1_000_000) for s_ns in self.in_flight_start_ns.values())
        eff_cpu_ms = self.state['spent_cpu_ms'] + in_flight_ms
        eff_attempts = self.state['attempts_used'] + len(self.in_flight_start_ns) + extra_attempts
        eff_tok = int(self.state['spent_tokens']) if (self.caller_tok is not None or self.state['spent_tokens'] > 0) else None
        total_st = evaluate_compute_budget(
            self.total_policy, spent_cpu_ms=eff_cpu_ms, spent_usd_cents=self.state['spent_usd_cents'],
            attempts_used=eff_attempts, spent_tokens=eff_tok, usage_verified=self.usage_verified, enforce_stop_pct=True,
        )
        if pending_work is not None and pending_work in self.work_policies:
            work_att = self.state['attempts_by_work'].get(pending_work, 0) + (1 if pending_work in self.in_flight_start_ns else 0) + extra_attempts
            work_st = evaluate_compute_budget(
                self.work_policies[pending_work], spent_cpu_ms=eff_cpu_ms, spent_usd_cents=self.state['spent_usd_cents'],
                attempts_used=work_att, spent_tokens=eff_tok, usage_verified=self.usage_verified, enforce_stop_pct=True,
            )
            return _merge_budget_statuses(work_st, total_st) if primary == 'work' else _merge_budget_statuses(total_st, work_st)
        return total_st

    def require_single_work_admissible(self, work_id: str) -> None:
        with self.lock:
            pre_budget = self.evaluate_locked(pending_work=work_id, extra_attempts=1, primary='work')
        if pre_budget['hard_stop']:
            error = ValueError('; '.join(pre_budget['violations']))
            setattr(error, 'compute_budget_status', pre_budget)
            raise error

    def record_single_work_completion(self, work_id: str, exec_cpu_ms: int) -> dict[str, Any]:
        with self.lock:
            self.record_completion_locked(work_id, exec_cpu_ms, is_work=True)
            return self.evaluate_locked(pending_work=work_id, extra_attempts=0, primary='work')

    def try_admit(self, node_id: str, *, is_work: bool) -> bool:
        """Atomically check budget and reserve an in-flight slot for a DAG Work or Integration Gate."""
        with self.lock:
            pre_st = self.evaluate_locked(
                pending_work=node_id if is_work else None, extra_attempts=1 if is_work else 0, primary='total',
            )
            if self.budget_stopped or pre_st['hard_stop']:
                self.budget_stopped = True
                if pre_st['hard_stop']:
                    self.stop_statuses.append(pre_st)
                return False
            self.in_flight_start_ns[node_id] = time.monotonic_ns()
            return True

    def recheck_before_exec(self, work_id: str) -> bool:
        """Re-verify budget inside worker immediately before launching the oracle subprocess."""
        with self.lock:
            if self.budget_stopped:
                self.in_flight_start_ns.pop(work_id, None)
                return False
            recheck_st = self.evaluate_locked(pending_work=work_id, extra_attempts=0, primary='total')
            if recheck_st['hard_stop']:
                self.budget_stopped = True
                self.stop_statuses.append(recheck_st)
                self.in_flight_start_ns.pop(work_id, None)
                return False
            self.in_flight_start_ns[work_id] = time.monotonic_ns()
            return True

    def record_completion_locked(self, node_label: str, exec_ms: int, *, is_work: bool) -> None:
        self.in_flight_start_ns.pop(node_label, None)
        self.state['spent_cpu_ms'] += max(0, exec_ms)
        if is_work:
            self.state['attempts_used'] += 1
            self.state['attempts_by_work'][node_label] = self.state['attempts_by_work'].get(node_label, 0) + 1
        self._persist_locked()

    def finalize_dag(self, *, has_stopped_works: bool = False) -> dict[str, Any]:
        with self.lock:
            self._persist_locked()
            final_st = self.evaluate_locked(extra_attempts=0, primary='total')
            if self.budget_stopped or has_stopped_works:
                for stop_st in self.stop_statuses:
                    final_st = _merge_budget_statuses(final_st, stop_st)
                if not final_st['hard_stop']:
                    viols = list(dict.fromkeys([*final_st['violations'], 'compute_budget_exceeded:budget_stopped']))
                    final_st = {
                        **final_st, 'hard_stop': True, 'violations': viols,
                        'status': 'UNVERIFIED' if not final_st['usage_verified'] else 'STOP',
                    }
            return final_st


def _oracle_runtime_files(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return frozen verify/* scripts/testbenches excluding verify/fixtures/ control data."""
    return {k: v for k, v in files.items() if k.startswith(ORACLE_PREFIX) and not k.startswith(FIXTURES_PREFIX)}


def verify_write_scope(
    frozen_files: dict[str, bytes], candidate_files: dict[str, bytes], write_scope: list[str] | tuple[str, ...] | set[str],
) -> list[str]:
    """Fail closed if candidate modifies, adds, or deletes any path outside write_scope."""
    allowed = set(write_scope)
    changed = sorted(k for k in (set(frozen_files) | set(candidate_files)) if frozen_files.get(k) != candidate_files.get(k))
    violations = [k for k in changed if k not in allowed]
    if violations:
        raise ValueError('change outside write_scope: ' + ', '.join(violations))
    return changed


def _write_tree(scratch: Path, entries: dict[str, bytes], *, readonly: bool = False) -> None:
    for rel, content in entries.items():
        if rel.startswith('/') or '..' in Path(rel).parts:
            raise ValueError(f'unsafe relative path: {rel}')
        target = scratch / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        if readonly:
            os.chmod(target, 0o500 if rel.endswith(('.py', '.sh')) else 0o400)


def populate_readonly_sandbox(
    scratch: Path, frozen_files: dict[str, bytes], overlay_files: dict[str, bytes] | None = None,
    *, overlay_scope: set[str] | None = None,
) -> None:
    """Populate a read-only ``/tmp`` sandbox from HG1-frozen governance/verify plus allowed overlays (RA-03)."""
    _write_tree(scratch, {k: v for k, v in frozen_files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
    _write_tree(scratch, _oracle_runtime_files(frozen_files), readonly=True)
    base_ws = {
        k: v for k, v in frozen_files.items()
        if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)) and (overlay_scope is None or k not in overlay_scope)
    }
    _write_tree(scratch, {**base_ws, **overlay_files} if overlay_files else base_ws, readonly=True)


def _exec_oracle(
    scratch: Path, oracle_rel: str, extra_env: dict[str, str], *, timeout: int,
    toolchain_env: dict[str, Any] | None = None, artifacts_dir: Path | None = None,
) -> Any:
    oracle_path = scratch / oracle_rel
    cmd = [sys.executable, str(oracle_path)] if oracle_rel.endswith('.py') else ['/bin/bash', str(oracle_path)]
    fake_home = scratch / '.oracle_home'
    fake_home.mkdir(mode=0o700, exist_ok=True)
    tc_env = dict(toolchain_env.get('env') or {}) if isinstance(toolchain_env, dict) else {}
    tc_path = toolchain_env.get('path') if isinstance(toolchain_env, dict) and toolchain_env.get('path') else None
    spiceinit = toolchain_env.get('spiceinit') if isinstance(toolchain_env, dict) else ''
    if isinstance(spiceinit, str) and spiceinit.strip():
        (fake_home / '.spiceinit').write_text(spiceinit, encoding='utf-8')
        ws_spiceinit = scratch / '.spiceinit'
        if not ws_spiceinit.exists():
            ws_spiceinit.write_text(spiceinit, encoding='utf-8')
    art_env: dict[str, str] = {}
    if artifacts_dir is not None:
        artifacts_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        art_env['PRISM_ARTIFACTS_DIR'] = str(artifacts_dir)
    env = {
        'PATH': tc_path or os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
        'LC_ALL': 'C', 'HOME': str(fake_home), **tc_env, **art_env, **extra_env,
    }
    proc = subprocess.run(cmd, cwd=scratch, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raw_err = proc.stderr.decode('utf-8', errors='replace').strip()
        detail = ('...' + raw_err[-300:]) if len(raw_err) > 300 else raw_err
        raise ValueError(f'oracle exited non-zero ({proc.returncode}): {detail}')
    if not proc.stdout:
        raise ValueError('oracle produced empty output')
    parsed = parse_json(proc.stdout)
    if isinstance(toolchain_env, dict) and isinstance(parsed, dict):
        verify_measurement_toolchain_provenance(parsed, toolchain_env.get('provenance'))
    return parsed


def _run_sandbox_exec(
    *, prefix: str, owner_label: str, oracle_cmd: str, frozen_files: dict[str, bytes],
    overlay_files: dict[str, bytes] | None, extra_env: dict[str, str], timeout: int,
    toolchain_env: dict[str, Any] | None, art_out_path: Path | None,
    exec_fn: Callable[..., Any] | None = None, launched_t0: list[int] | None = None,
    overlay_scope: set[str] | None = None,
) -> tuple[Any, int, dict[str, Any] | None]:
    """Run an oracle inside an isolated read-only ``/tmp`` sandbox, measuring CPU time and archiving artifacts."""
    archived_info: dict[str, Any] | None = None
    runner = _exec_oracle if exec_fn is None else exec_fn
    with TemporaryDirectory(prefix=prefix, dir='/tmp') as td:
        scratch = Path(td)
        populate_readonly_sandbox(scratch, frozen_files, overlay_files, overlay_scope=overlay_scope)
        art_scratch = (scratch / '.prism_artifacts') if art_out_path is not None else None
        exec_t0_ns = time.monotonic_ns()
        if launched_t0 is not None:
            launched_t0.append(exec_t0_ns)
        measurement = runner(
            scratch, oracle_cmd, extra_env, timeout=timeout, toolchain_env=toolchain_env, artifacts_dir=art_scratch,
        )
        exec_cpu_ms = max(0, (time.monotonic_ns() - exec_t0_ns) // 1_000_000)
        if art_out_path is not None and art_scratch is not None:
            archived_info = _collect_and_archive_artifacts(
                art_scratch, art_out_path / owner_label, measurement, owner_label=owner_label,
            )
    return measurement, exec_cpu_ms, archived_info


def materialize_optional_patch(
    root: Path | str, parent_commit: str, patch: dict[str, Any] | None, *, plan: dict[str, Any], work_id: str,
) -> tuple[str, str | None]:
    """Validate an optional structured ``work_design_patch`` and materialize an unreferenced Git commit."""
    if patch is None:
        return parent_commit, None
    val = validate_structured_output('work_design_patch', patch, plan=plan, work_id=work_id)
    if not val['valid']:
        first_err = val['errors'][0]['message'] if val['errors'] else 'invalid work_design_patch'
        raise ValueError(f'invalid work_design_patch: {first_err}')
    patch_sha = str(val['payload_sha256'])
    file_updates = {str(entry['path']): str(entry['content']).encode('utf-8') for entry in patch['files']}
    return materialize_patch_commit(root, parent_commit, file_updates, work_id, patch_sha), patch_sha


def run_l1_oracle(root: Path | str, revision: str, *, oracle_cmd: str = 'verify/run_l1.py', timeout: int = 120) -> dict[str, Any]:
    """Execute a chip repo's verify/ L1 Walking Skeleton oracle in an isolated scratch directory."""
    commit = commit_sha(revision)
    validate_oracle_path(oracle_cmd)
    files = Revision.at(root, commit).read_head()
    if oracle_cmd not in files:
        raise ValueError(f'missing L1 oracle in commit: {oracle_cmd}')
    oracle_sha = oracle_tree_digest(files)
    tc_env = resolve_oracle_toolchain_env(files)
    measurement, _ms, _art = _run_sandbox_exec(
        prefix='prism-l1-oracle-', owner_label='L1', oracle_cmd=oracle_cmd, frozen_files=files, overlay_files=None,
        extra_env={'PRISM_STAGE': 'L1', 'PRISM_COMMIT': commit}, timeout=timeout, toolchain_env=tc_env, art_out_path=None,
    )
    out: dict[str, Any] = {
        'commit_sha': commit, 'oracle_cmd': oracle_cmd, 'oracle_tree_sha256': oracle_sha,
        'measurement_sha256': validate_l1_measurement(measurement), 'measurement': measurement,
    }
    if tc_env is not None:
        out['toolchain_provenance'] = tc_env['provenance']
    return out


def run_work_sandbox_once(
    *, work_id: str, oracle_cmd: str, frozen_commit: str, candidate_commit: str,
    frozen_files: dict[str, bytes], candidate_files: dict[str, bytes], scope: list[str],
    timeout: int, toolchain_env: dict[str, Any] | None, art_out_path: Path | None,
    exec_fn: Callable[..., Any] | None = None, launched_t0: list[int] | None = None,
) -> tuple[dict[str, Any], int, dict[str, Any] | None]:
    """Run one isolated Work oracle invocation and return ``(measurement, exec_cpu_ms, archived_info)``."""
    cand_overlay = {k: candidate_files[k] for k in scope if k in candidate_files}
    return _run_sandbox_exec(
        prefix=f'prism-work-{work_id}-', owner_label=work_id, oracle_cmd=oracle_cmd,
        frozen_files=frozen_files, overlay_files=cand_overlay, overlay_scope=set(scope),
        extra_env={
            'PRISM_STAGE': 'WORK', 'PRISM_WORK_ID': work_id,
            'PRISM_FROZEN_COMMIT': frozen_commit, 'PRISM_CANDIDATE_COMMIT': candidate_commit,
        },
        timeout=timeout, toolchain_env=toolchain_env, art_out_path=art_out_path,
        exec_fn=exec_fn, launched_t0=launched_t0,
    )


def _execute_work_in_isolated_scratch(
    *, work_id: str, plan: dict[str, Any], budget: dict[str, Any], frozen_commit: str, candidate_commit: str,
    frozen_files: dict[str, bytes], candidate_files: dict[str, bytes], overlay_scopes: list[str],
    timeout: int, toolchain_env: dict[str, Any] | None = None, artifacts_out: Path | str | None = None,
) -> dict[str, Any]:
    oracle_cmd = plan['atomic_gates'][work_id].get('oracle_cmd')
    if not oracle_cmd:
        raise ValueError(f'frozen plan missing atomic_gates.{work_id}.oracle_cmd')
    validate_oracle_path(oracle_cmd)
    if oracle_cmd not in frozen_files:
        raise ValueError(f'frozen commit missing oracle: {oracle_cmd}')
    eff_tc = toolchain_env if toolchain_env is not None else resolve_oracle_toolchain_env(frozen_files)
    art_out = Path(artifacts_out) if artifacts_out is not None else None
    measurement, _ms, archived_info = run_work_sandbox_once(
        work_id=work_id, oracle_cmd=oracle_cmd, frozen_commit=frozen_commit, candidate_commit=candidate_commit,
        frozen_files=frozen_files, candidate_files=candidate_files, scope=overlay_scopes,
        timeout=timeout, toolchain_env=eff_tc, art_out_path=art_out,
    )
    gate = evaluate_work_gate(plan, budget, measurement)
    if gate['work'] != work_id:
        raise ValueError('oracle returned measurement for a different work_id')
    own_scope = plan['subagent_tasks'][work_id]['write_scope']
    own_blobs = {k: candidate_files[k] for k in own_scope if k in candidate_files}
    dut_sha = measurement['artifacts'].get('dut_netlist') or measurement['artifacts'].get('dut') or digest(file_hashes(own_blobs))
    res_out: dict[str, Any] = {'work': work_id, 'dut_sha256': dut_sha, 'gate': gate, 'measurement': measurement}
    if eff_tc is not None:
        res_out['toolchain_provenance'] = eff_tc['provenance']
    if archived_info is not None:
        res_out['archived_artifacts'] = archived_info
    return res_out


def _execute_integration_in_isolated_scratch(
    *, node_id: str, plan: dict[str, Any], frozen_commit: str, candidate_commit: str,
    frozen_files: dict[str, bytes], candidate_files: dict[str, bytes], union_scope: list[str],
    timeout: int, toolchain_env: dict[str, Any] | None = None, artifacts_out: Path | str | None = None,
) -> dict[str, Any]:
    oracle_cmd = plan['integration_gate']['oracle_cmd']
    validate_oracle_path(oracle_cmd)
    if oracle_cmd not in frozen_files:
        raise ValueError(f'frozen commit missing integration oracle: {oracle_cmd}')
    eff_tc = toolchain_env if toolchain_env is not None else resolve_oracle_toolchain_env(frozen_files)
    art_out = Path(artifacts_out) if artifacts_out is not None else None
    cand_overlay = {k: candidate_files[k] for k in union_scope if k in candidate_files}
    measurement, _ms, archived_info = _run_sandbox_exec(
        prefix=f'prism-integ-{node_id}-', owner_label=node_id, oracle_cmd=oracle_cmd,
        frozen_files=frozen_files, overlay_files=cand_overlay, overlay_scope=set(union_scope),
        extra_env={
            'PRISM_STAGE': 'INTEGRATION', 'PRISM_NODE_ID': node_id,
            'PRISM_FROZEN_COMMIT': frozen_commit, 'PRISM_CANDIDATE_COMMIT': candidate_commit,
        },
        timeout=timeout, toolchain_env=eff_tc, art_out_path=art_out,
    )
    gate = evaluate_integration_gate(plan, measurement)
    res_out: dict[str, Any] = {'node': node_id, 'gate': gate, 'measurement': measurement}
    if eff_tc is not None:
        res_out['toolchain_provenance'] = eff_tc['provenance']
    if archived_info is not None:
        res_out['archived_artifacts'] = archived_info
    return res_out
