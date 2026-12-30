"""Headless Pre-HG1 ralplan lifecycle helpers (`prism ralplan run / status / collect`, G-1 / K-25, K-41).

Provides:
- Direct file-based argument loading (`--args <file>`) so large payloads (e.g. 64 approved relaxations)
  never pass through an LLM prompt.
- Strict process exit code classification:
    0 = READY_FOR_HG1_DOSSIER (review complete, dissent may remain)
    1 = REVISE / REJECT / BLOCKED / INFEASIBLE / RELAXATION_APPROVAL_REQUIRED
    2 = TIMEOUT / STALL / MAX_STEPS_REACHED
    3 = INTERNAL_ERROR / unexpected or malformed result
- Canonical artifact collection (`blueprint.json`, `challenger.json`, `critic.json`, `evidence.json`, `report.json`).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from prism_core.canonical import canonical
from .git_snapshot import require_external

EXIT_CONSENSUS = 0
EXIT_BLOCKED_OR_REJECTED = 1
EXIT_TIMEOUT_OR_STALL = 2
EXIT_INTERNAL_ERROR = 3
EXIT_IN_PROGRESS = 4
_MAX_COLLECT_BYTES = 16 * 1024**2

_CONSENSUS_STATUSES = frozenset({'READY_FOR_HG1_DOSSIER'})
_BLOCKED_OR_REJECTED_STATUSES = frozenset({
    'REVISE_REQUIRED',
    'CRITIC_REJECTED',
    'COMMIT_REVISION_REQUIRED',
    'MECHANICAL_BLOCKED',
    'ESCALATED_INFEASIBLE',
    'RELAXATION_APPROVAL_REQUIRED',
    'INTERVIEW_INCOMPLETE',
    'DIRTY_WORKTREE',
})
_TIMEOUT_OR_STALL_STATUSES = frozenset({
    'STEP_TIMEOUT_ESCALATION',
    'TOTAL_TIME_EXCEEDED',
    'STALLED_ON_FINDING',
    'MAX_STEPS_REACHED',
})

CANONICAL_ARTIFACT_MAP: dict[str, tuple[str, ...]] = {
    'report.json': ('report.json', 'PreHg1Report.json'),
    'blueprint.json': ('blueprint.json', 'PreHg1Blueprint.json', 'PreHg1BlueprintPartial.json'),
    'challenger.json': ('challenger.json', 'PreHg1Challenge.json'),
    'critic.json': ('critic.json', 'PreHg1Critic.json'),
    'evidence.json': ('evidence.json', 'PreHg1Evidence.json', 'ralplan_evidence.json'),
}


def classify_ralplan_exit_code(report: dict[str, Any] | None) -> int:
    """Map a Pre-HG1 workflow report to a strict non-ambiguous exit code (G-1 / K-41)."""
    if not isinstance(report, dict):
        return EXIT_INTERNAL_ERROR
    status = str(report.get('status') or '').strip()
    if status in _CONSENSUS_STATUSES:
        return EXIT_CONSENSUS
    if status in _BLOCKED_OR_REJECTED_STATUSES:
        return EXIT_BLOCKED_OR_REJECTED
    if status in _TIMEOUT_OR_STALL_STATUSES:
        return EXIT_TIMEOUT_OR_STALL
    return EXIT_INTERNAL_ERROR


def load_ralplan_args_file(args_path: Path) -> dict[str, Any]:
    """Read and validate a JSON arguments file directly without any LLM mediation (K-25)."""
    if not args_path.is_file():
        raise ValueError(f'ralplan args file not found: {args_path}')
    raw = args_path.read_text(encoding='utf-8')
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f'invalid JSON in ralplan args file {args_path}: {exc}') from exc
    if not isinstance(parsed, dict):
        raise ValueError(f'ralplan args file must contain a JSON object: {args_path}')
    return parsed


def _classify_json_payload(doc: Any) -> str | None:
    """Identify canonical artifact role from a hashed JSON file's content when filename is a digest."""
    if not isinstance(doc, dict):
        return None
    schema = str(doc.get('schema') or '')
    if schema == 'prism.ralplan-evidence/v1':
        return 'evidence.json'
    if schema in ('prism.pre-hg1-ralplan-report/v1', 'prism.ralplan-report/v1') or 'short_circuited_at' in doc:
        return 'report.json'
    if 'options' in doc and 'adr' in doc and 'pre_mortem' in doc:
        return 'blueprint.json'
    if 'steelman_summary' in doc and 'work_convergence_ok' in doc:
        return 'challenger.json'
    if 'p0_loopholes' in doc and 'macro_guards_verified' in doc:
        return 'critic.json'
    return None


def collect_ralplan_artifacts(run_dir: Path, out_dir: Path) -> dict[str, Any]:
    """Copy or normalize named/hashed run artifacts into canonical filenames in `out_dir`."""
    if not run_dir.is_dir():
        raise ValueError(f'ralplan run directory does not exist: {run_dir}')
    out_dir.mkdir(parents=True, exist_ok=True)
    collected: dict[str, str] = {}

    # 1. Exact/known filenames first (preferring direct non-symlink files in run_dir)
    for target_name, candidates in CANONICAL_ARTIFACT_MAP.items():
        for cand in candidates:
            src = run_dir / cand
            if src.is_symlink() or not src.is_file():
                continue
            try:
                if src.stat().st_size > _MAX_COLLECT_BYTES:
                    continue
            except OSError:
                continue
            dst = out_dir / target_name
            if src.resolve() != dst.resolve():
                shutil.copy2(src, dst)
            collected[target_name] = str(dst)
            break

    # 2. Fallback: scan hashed/arbitrary .json files in run_dir (and run_dir/evidence)
    if len(collected) < len(CANONICAL_ARTIFACT_MAP):
        scan_roots = [run_dir]
        ev_dir = run_dir / 'evidence'
        if ev_dir.is_dir() and not ev_dir.is_symlink():
            scan_roots.append(ev_dir)
        for sroot in scan_roots:
            entries = [p for p in sroot.iterdir() if not p.is_symlink() and p.is_file()]
            for item in sorted(entries, key=lambda p: p.stat().st_mtime, reverse=True):
                if item.suffix.lower() not in ('.json', ''):
                    continue
                if item.stat().st_size > _MAX_COLLECT_BYTES:
                    continue
                try:
                    doc = json.loads(item.read_text(encoding='utf-8'))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                role = _classify_json_payload(doc)
                if role and role not in collected:
                    dst = out_dir / role
                    if item.resolve() != dst.resolve():
                        shutil.copy2(item, dst)
                    collected[role] = str(dst)

    return {
        'schema': 'prism.ralplan-collect/v1',
        'run_dir': str(run_dir),
        'out_dir': str(out_dir),
        'collected': collected,
        'missing': sorted(set(CANONICAL_ARTIFACT_MAP) - set(collected)),
    }


def inspect_ralplan_status(run_dir: Path) -> dict[str, Any]:
    """Inspect status, exit code, and available artifacts of a headless ralplan run directory."""
    if not run_dir.is_dir():
        raise ValueError(f'ralplan run directory does not exist: {run_dir}')
    report_doc: dict[str, Any] | None = None
    for name in ('report.json', 'PreHg1Report.json'):
        p = run_dir / name
        if p.is_file():
            try:
                parsed = json.loads(p.read_text(encoding='utf-8'))
                if isinstance(parsed, dict):
                    report_doc = parsed
                    break
            except (OSError, json.JSONDecodeError):
                pass
    checkpoint_present = (run_dir / 'checkpoint.json').is_file()
    status = str(report_doc.get('status')) if isinstance(report_doc, dict) and report_doc.get('status') else (
        'IN_PROGRESS' if checkpoint_present else 'UNKNOWN'
    )
    exit_code = (
        classify_ralplan_exit_code(report_doc)
        if report_doc is not None
        else (EXIT_IN_PROGRESS if checkpoint_present else EXIT_INTERNAL_ERROR)
    )
    present = sorted(
        k for k, cands in CANONICAL_ARTIFACT_MAP.items() if any((run_dir / c).is_file() for c in cands)
    )
    return {
        'schema': 'prism.ralplan-status/v1',
        'run_dir': str(run_dir),
        'status': status,
        'exit_code': exit_code,
        'checkpoint_present': checkpoint_present,
        'artifacts_present': present,
    }


def run_ralplan_headless(
    root: Path,
    args_path: Path,
    out_dir: Path,
    *,
    runner_cmd: list[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run Pre-HG1 ralplan headlessly from a JSON args file and return `(exit_code, summary)`."""
    require_external(root, out_dir)
    args_doc = load_ralplan_args_file(args_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    # RC1-12 / RC2-05: Remove ALL stale canonical artifact files before spawning runner so an
    # aborted/silent runner can NEVER inherit a previous READY_FOR_HG1_DOSSIER report or stale artifacts.
    for cands in CANONICAL_ARTIFACT_MAP.values():
        for stale_name in cands:
            stale_p = out_dir / stale_name
            if stale_p.is_file() or stale_p.is_symlink():
                try:
                    stale_p.unlink()
                except OSError:
                    pass
    resolved_args = out_dir / 'args_resolved.json'
    resolved_args.write_bytes(canonical(args_doc) + b'\n')
    try:
        os.chmod(resolved_args, 0o600)
    except OSError:
        pass

    env = dict(os.environ)
    env['PRISM_RALPLAN_ARGS_FILE'] = str(resolved_args)
    env['PRISM_RALPLAN_OUT_DIR'] = str(out_dir)

    # K-49: Use real Pi 1.10.0 CLI flags (`-p --no-session`) and pass args/out_dir via env vars
    # read directly by prismPreHg1.ts (instead of unsupported --no-tty/--workflow/--args-file).
    cmd = list(runner_cmd) if runner_cmd else [
        'pi', '-p', '--no-session',
        'Execute the registered workflow prism_pre_hg1_ralplan (workflows/pre-hg1.js) using PRISM_RALPLAN_ARGS_FILE and PRISM_RALPLAN_OUT_DIR.',
    ]
    proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)

    report_doc: dict[str, Any] | None = None
    report_path = out_dir / 'report.json'
    if report_path.is_file():
        try:
            parsed = json.loads(report_path.read_text(encoding='utf-8'))
            if isinstance(parsed, dict):
                report_doc = parsed
        except (OSError, json.JSONDecodeError):
            report_doc = None
    elif proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout.strip().splitlines()[-1])
            if isinstance(parsed, dict):
                report_doc = parsed.get('report') if isinstance(parsed.get('report'), dict) else parsed
                report_path.write_bytes(canonical(report_doc) + b'\n')
        except (ValueError, json.JSONDecodeError):
            report_doc = None

    collected = collect_ralplan_artifacts(out_dir, out_dir)
    if report_doc is None:
        exit_code = EXIT_INTERNAL_ERROR
        status = 'INTERNAL_ERROR'
    else:
        exit_code = classify_ralplan_exit_code(report_doc)
        status = str(report_doc.get('status') or 'INTERNAL_ERROR')
        if proc.returncode != 0 and exit_code == EXIT_CONSENSUS:
            exit_code = EXIT_INTERNAL_ERROR
            status = 'INTERNAL_ERROR'

    summary: dict[str, Any] = {
        'schema': 'prism.ralplan-headless-run/v1',
        'status': status,
        'exit_code': exit_code,
        'runner_exit_code': proc.returncode,
        'args_file': str(resolved_args),
        'out_dir': str(out_dir),
        'collected': collected['collected'],
        'can_promote': False,
        'can_approve_from_file': False,
    }
    return exit_code, summary
