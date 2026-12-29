"""Isolated read-only sandbox execution and integer compute-budget accounting for Oracle runs."""
from __future__ import annotations

import errno
import os
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from threading import Lock
import time
from typing import Any, Callable

from prism_core.canonical import canonical, commit_sha, digest
from prism_core.compute_budget import (
    build_accounting_document, evaluate_compute_budget, extract_plan_budget_policy,
    validate_accounting_document,
)
from prism_core.work_contract import (
    evaluate_integration_gate, evaluate_work_gate, validate_l1_measurement, validate_oracle_path,
)
from .budget_paths import _external_sidecar, _resolve_budget_paths, _merge_budget_statuses as _merge_budget_statuses
from .documents import file_hashes, load_json, parse_json
from .git_snapshot import Revision, require_external
from .oracle_cpu import Charge, active_charge, charging, final_meter, run_oracle_process
from .oracle_artifacts import _collect_and_archive_artifacts
from .oracle_tree import ORACLE_PREFIX, oracle_tree_digest
from .toolchain_runner import resolve_oracle_toolchain_env, verify_measurement_toolchain_provenance
from .trial_ledger import load_trial_ledger
from .trials import materialize_optional_patch as materialize_optional_patch

FIXTURES_PREFIX = 'verify/fixtures/'
GOVERNANCE_PREFIX = 'governance/'


def _merge_epoch_monotonic(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key in ('spent_cpu_ms', 'attempts_used'):
        target[key] = max(int(target.get(key, 0)), int(source.get(key, 0)))
    t_bw = target.setdefault('attempts_by_work', {})
    for wid, cnt in (source.get('attempts_by_work') or {}).items():
        t_bw[str(wid)] = max(int(t_bw.get(str(wid), 0)), int(cnt))


def _load_budget_accounting(
    root_path: Path, read_paths: list[Path] | Path | None, *, epoch: int, trial_ledger: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Restore monotonic cumulative compute usage for ``epoch`` across all budget and trial ledgers."""
    state: dict[str, Any] = {
        'spent_cpu_ms': 0, 'attempts_used': 0, 'attempts_by_work': {},
    }
    epochs_map: dict[str, dict[str, Any]] = {}
    paths = [] if read_paths is None else ([read_paths] if isinstance(read_paths, Path) else list(read_paths))
    trial_state = None
    for read_path in paths:
        require_external(root_path, read_path)
        if read_path.is_symlink():
            raise ValueError('compute budget accounting file must not be a symlink')
        if read_path.exists():
            loaded_state, loaded_epochs = validate_accounting_document(load_json(read_path), epoch=epoch)
            if trial_ledger and read_path.resolve() == _external_sidecar(root_path, trial_ledger).resolve():
                trial_state = loaded_state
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
        if prior_trials and (trial_state is None or len(prior_trials) > trial_state['attempts_used'] or
                             any(trial_state['attempts_by_work'].get(w, 0) < n for w, n in work_counts.items())):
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
        attempts_by_work=state['attempts_by_work'],
        prior_epochs=prior_epochs,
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


class BudgetAccountant:
    """Thread-safe integer compute-budget enforcer shared across single-Work and DAG executions."""

    def __init__(
        self, *, root_path: Path, plan: dict[str, Any], work_ids: list[str],
        budget_ledger: Path | str | None = None, trial_ledger: Path | str | None = None,
        receipts_in: Path | str | None = None, receipts_out: Path | str | None = None,
        usage_verified: bool = True, status_only: bool = False, lock: Lock | None = None,
        pre_hg1_cpu_ms: Callable[[], int] | None = None,
    ) -> None:
        self.root_path = root_path
        self.epoch = int(plan['epoch'])
        self.status_only = status_only
        self.pre_hg1_cpu_ms = pre_hg1_cpu_ms
        self.final_meter = final_meter.get()
        self.lock = lock if lock is not None else Lock()
        self.total_policy = extract_plan_budget_policy(plan)
        self.work_policies = {wid: extract_plan_budget_policy(plan, work_id=wid) for wid in work_ids}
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
            if str(exc).startswith('compute_budget_unverified:'):
                raise
            raise ValueError(f'compute_budget_unverified: {exc}') from exc
        self.in_flight_start_ns: dict[str, int] = {}
        self.charges: dict[str, Charge] = {}
        self.failed_oracles: list[Exception] = []
        self.pending_trials: set[str] = set()
        self.budget_stopped = False
        self.stop_statuses: list[dict[str, Any]] = []

    def _persist_locked(self) -> None:
        if self.write_paths and not self.status_only and not self.final_meter:
            _persist_budget_accounting(
                self.root_path, self.write_paths, self.fallbacks,
                epoch=self.epoch, state=self.state, prior_epochs=self.prior_epochs,
            )

            from .epoch_usage import seal
            seal(self)

    def evaluate_locked(
        self, *, pending_work: str | None = None, extra_attempts: int = 0, primary: str = 'total', completing: bool = False,
    ) -> dict[str, Any]:
        """Evaluate chip-wide (and optionally work-specific) budget compliance under ``self.lock``."""
        in_flight_ms = sum(charge.current() for charge in self.charges.values()) if not self.pre_hg1_cpu_ms else 0
        # A Pre-HG1 pass already meters this process and its children, including prior passes.
        pre_hg1 = self.pre_hg1_cpu_ms is not None
        eff_cpu_ms = self.pre_hg1_cpu_ms() if self.pre_hg1_cpu_ms else self.state['spent_cpu_ms'] + in_flight_ms
        if self.final_meter:
            eff_cpu_ms = self.final_meter.search + self.final_meter.prior + in_flight_ms
        eff_attempts = self.state['attempts_used'] + len(self.in_flight_start_ns.keys() & self.work_policies.keys()) + extra_attempts
        if self.final_meter:
            eff_attempts = self.state['attempts_used']
            extra_attempts = 0
        total_st = evaluate_compute_budget(
            self.total_policy, spent_cpu_ms=eff_cpu_ms, pre_hg1=pre_hg1, final_verification=self.final_meter is not None,
            attempts_used=eff_attempts, usage_verified=self.usage_verified, enforce_stop_pct=True, completing=completing,
        )
        if pending_work is not None and pending_work in self.work_policies:
            work_att = self.state['attempts_by_work'].get(pending_work, 0) + (1 if pending_work in self.in_flight_start_ns else 0) + extra_attempts
            if self.final_meter:
                work_att = self.state['attempts_by_work'].get(pending_work, 0)
            work_st = evaluate_compute_budget(
                self.work_policies[pending_work], spent_cpu_ms=eff_cpu_ms, pre_hg1=pre_hg1, final_verification=self.final_meter is not None,
                attempts_used=work_att, usage_verified=self.usage_verified, enforce_stop_pct=True, completing=completing,
            )
            total_st = _merge_budget_statuses(work_st, total_st) if primary == 'work' else _merge_budget_statuses(total_st, work_st)
        if self.final_meter:
            total_st = self.final_meter.status(total_st, in_flight_ms, completed=completing)
            # The signed baseline is the search account. Fresh verification
            # charges are separately enforced and authenticated by FinalMeter.
            total_st['usage']['spent_cpu_minutes'] = (self.final_meter.search + 59999) // 60000
        if extra_attempts and total_st['hard_stop']:
            total_st['usage']['attempts_used'] -= extra_attempts
        return total_st

    def require_single_work_admissible(self, work_id: str) -> None:
        with self.lock:
            pre_budget = self.evaluate_locked(pending_work=work_id, extra_attempts=1, primary='work')
        if pre_budget['hard_stop']:
            error = ValueError('; '.join(pre_budget['violations']))
            setattr(error, 'compute_budget_status', pre_budget)
            raise error

    def record_single_work_completion(self, work_id: str, exec_cpu_ms: int, *, attempted: bool = True) -> dict[str, Any]:
        with self.lock:
            self.record_completion_locked(work_id, exec_cpu_ms, is_work=attempted)
            return self.evaluate_locked(pending_work=work_id, extra_attempts=0, primary='work', completing=True)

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
            if self.final_meter:
                self.final_meter.begin()
            from .oracle_cpu import monitored_charge
            self.charges[node_id] = monitored_charge(self)
            self.in_flight_start_ns[node_id] = time.monotonic_ns()
            return True

    def recheck_before_exec(self, work_id: str) -> bool:
        """Re-verify budget inside worker immediately before launching the oracle subprocess."""
        with self.lock:
            if self.budget_stopped:
                self.in_flight_start_ns.pop(work_id, None)
                if self.final_meter:
                    self.final_meter.end(0)  # cancelled before launch
                return False
            recheck_st = self.evaluate_locked(pending_work=work_id, extra_attempts=0, primary='total')
            if recheck_st['hard_stop']:
                self.budget_stopped = True
                self.stop_statuses.append(recheck_st)
                self.in_flight_start_ns.pop(work_id, None)
                if self.final_meter:
                    self.final_meter.end(0)  # cancelled before launch
                return False
            self.in_flight_start_ns[work_id] = time.monotonic_ns()
            return True

    def record_completion_locked(self, node_label: str, exec_ms: int, *, is_work: bool) -> None:
        if self.final_meter:
            self.final_meter.end(exec_ms)
        self.state['spent_cpu_ms'] += max(0, exec_ms)
        if is_work and not self.final_meter:
            self.state['attempts_used'] += 1
            self.state['attempts_by_work'][node_label] = self.state['attempts_by_work'].get(node_label, 0) + 1
        self._persist_locked()
        self.in_flight_start_ns.pop(node_label, None)
        self.charges.pop(node_label, None)

    def finalize_dag(self, *, has_stopped_works: bool = False) -> dict[str, Any]:
        with self.lock:
            self._persist_locked()
            final_st = self.evaluate_locked(extra_attempts=0, primary='total', completing=True)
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
    extra_env = dict(extra_env)
    if extra_env.get('PRISM_STAGE') == 'INTEGRATION':
        node = extra_env.get('PRISM_NODE_ID') or extra_env['PRISM_INTEGRATION_ID']
        extra_env.update(PRISM_NODE_ID=node, PRISM_INTEGRATION_ID=node)
    env = {
        'PATH': tc_path or os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
        'LC_ALL': 'C', 'HOME': str(fake_home), **tc_env, **art_env, **extra_env,
    }
    if 'PRISM_FROZEN_COMMIT' in extra_env:
        # These are the bytes actually executed, including signed amendments.
        env['PRISM_EFFECTIVE_PLAN_SHA256'] = digest(parse_json((scratch / 'governance/plan.json').read_bytes()))
    # CI and new contracts isolate even pre-freeze controls without a ledger.
    plan_file = scratch / 'governance/plan.json'
    if (active_charge().isolated or os.environ.get('GITHUB_ACTIONS') == 'true'
            or (plan_file.is_file() and 'design_contract' in parse_json(plan_file.read_bytes()))):
        from .oracle_isolation import isolate
        cmd = isolate(cmd, scratch, toolchain_env)
    proc = run_oracle_process(cmd, cwd=scratch, env=env, stdin=subprocess.DEVNULL, timeout=timeout)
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
    overlay_scope: set[str] | None = None, formal: bool = False,
) -> tuple[Any, int, dict[str, Any] | None]:
    """Run an oracle inside an isolated read-only ``/tmp`` sandbox, measuring CPU time and archiving artifacts."""
    archived_info: dict[str, Any] | None = None
    runner = _exec_oracle if exec_fn is None else exec_fn
    with TemporaryDirectory(prefix=prefix, dir='/tmp') as td:
        scratch = Path(td)
        populate_readonly_sandbox(scratch, frozen_files, overlay_files, overlay_scope=overlay_scope)
        plan = parse_json(frozen_files['governance/plan.json']) if formal else {}
        contract = plan.get('design_contract') or {}
        required = {k: r for k, r in contract.get('requirements', {}).items() if r['node'] == owner_label}
        art_scratch = (scratch / '.prism_artifacts') if art_out_path is not None or required else None
        if 'PRISM_FROZEN_COMMIT' in extra_env:
            extra_env = {**extra_env, 'PRISM_ORACLE_TREE_SHA256': oracle_tree_digest(frozen_files)}
        exec_t0_ns = time.monotonic_ns()
        if launched_t0 is not None:
            launched_t0.append(exec_t0_ns)
        with charging(active_charge()) as charge:
            measurement = runner(
                scratch, oracle_cmd, extra_env, timeout=timeout, toolchain_env=toolchain_env, artifacts_dir=art_scratch,
            )
        exec_cpu_ms = charge.measured()
        if required and art_scratch and all(measurement['checks'].get(r['check']) == 'Pass' for r in required.values()):
            from .qualification import validate_observations
            with TemporaryDirectory(dir='/tmp') as tmp:
                validate_observations(plan, owner_label, required, measurement, extra_env, art_scratch,
                                      Path(tmp), frozen_files, toolchain_env, timeout, _run_sandbox_exec,
                                      overlay_files, overlay_scope)
            exec_cpu_ms = charge.measured()
        if art_out_path is not None and art_scratch is not None:
            archived_info = _collect_and_archive_artifacts(
                art_scratch, art_out_path / owner_label, measurement, owner_label=owner_label,
            )
    return measurement, exec_cpu_ms, archived_info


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
    if 'governance/plan.json' in files:
        from .qualification import qualify
        plan = parse_json(files['governance/plan.json'])
        if 'design_contract' in plan:
            if oracle_cmd != plan['design_contract'].get('qualification_cmd', 'verify/run_l1.py'):
                raise ValueError('G1 must use the declared entry point')
            qualify(plan, files, measurement, tc_env, timeout, _run_sandbox_exec)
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
    exec_fn: Callable[..., Any] | None = None, launched_t0: list[int] | None = None, formal: bool = False,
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
        exec_fn=exec_fn, launched_t0=launched_t0, formal=formal,
    )


def _execute_work_in_isolated_scratch(
    *, work_id: str, plan: dict[str, Any], budget: dict[str, Any], frozen_commit: str, candidate_commit: str,
    frozen_files: dict[str, bytes], candidate_files: dict[str, bytes], overlay_scopes: list[str],
    timeout: int, toolchain_env: dict[str, Any] | None = None, artifacts_out: Path | str | None = None, formal: bool = False,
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
        timeout=timeout, toolchain_env=eff_tc, art_out_path=art_out, formal=formal,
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
    timeout: int, toolchain_env: dict[str, Any] | None = None, artifacts_out: Path | str | None = None, formal: bool = False,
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
        timeout=timeout, toolchain_env=eff_tc, art_out_path=art_out, formal=formal,
    )
    gate = evaluate_integration_gate(plan, measurement)
    res_out: dict[str, Any] = {'node': node_id, 'gate': gate, 'measurement': measurement}
    if eff_tc is not None:
        res_out['toolchain_provenance'] = eff_tc['provenance']
    if archived_info is not None:
        res_out['archived_artifacts'] = archived_info
    return res_out
