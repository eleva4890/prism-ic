"""Isolated chip-agnostic Oracle executor bound strictly to HG1-frozen verify/ trees."""
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from threading import Lock
import time

from prism_core.assurance import independent_reviewer
from prism_core.bayesian_loop import evaluate_loop_regret
from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from prism_core.chip_dag import (
    RECEIPT_BUNDLE_SCHEMA,
    build_integration_receipt,
    build_work_receipt,
    evaluate_chip_dag,
    parallel_work_waves,
    propose_chip_meso_transfer,
)
from prism_core.compute_budget import (
    build_accounting_document,
    evaluate_compute_budget,
    extract_plan_budget_policy,
    require_nonneg_int,
    validate_accounting_document,
)
from prism_core.dag import compile_dag
from prism_core.graph_compiler import (
    admit_frontier_ready,
    compile_execution_graph,
    complete_frontier_work,
    frontier_is_settled,
    init_frontier_state,
)
from prism_core.plan import PLAN_PATH, validate_plan
from prism_core.schemas import validate_structured_output
from prism_core.work_contract import (
    evaluate_integration_gate,
    evaluate_work_gate,
    validate_l1_measurement,
    validate_oracle_path,
)
from . import approval
from .documents import file_hashes, load_json, parse_dag, parse_json, parse_quantities
from .git_snapshot import Revision, commit_parents, require_external
from .oracle_tree import ORACLE_PREFIX, oracle_tree_digest
from .progress import ProgressEmitter
from .toolchain_runner import resolve_oracle_toolchain_env, verify_measurement_toolchain_provenance
from .trial_ledger import append_trial_record, load_trial_ledger
from .trials import materialize_patch_commit

FIXTURES_PREFIX = 'verify/fixtures/'
GOVERNANCE_PREFIX = 'governance/'
ARTIFACT_MANIFEST_SCHEMA = 'prism.artifact-manifest/v1'
_MAX_ARTIFACT_FILES = 64
_MAX_ARTIFACT_FILE_BYTES = 64 * 1024 * 1024
_MAX_ARTIFACT_TOTAL_BYTES = 256 * 1024 * 1024


def _resolve_budget_paths(
    root_path: Path,
    *,
    budget_ledger=None,
    trial_ledger=None,
    receipts_in=None,
    receipts_out=None,
) -> tuple[Path | None, Path | None]:
    """Resolve external read/write paths for persistent integer compute budget accounting."""
    if budget_ledger is not None:
        p = Path(budget_ledger)
        if p.is_symlink():
            raise ValueError('compute budget accounting file must not be a symlink')
        require_external(root_path, p)
        return p, p
    if trial_ledger is not None:
        tl = Path(trial_ledger)
        require_external(root_path, tl)
        sidecar = tl.with_name(f'{tl.name}.budget.json')
        require_external(root_path, sidecar)
        return sidecar, sidecar
    read_p: Path | None = None
    write_p: Path | None = None
    if receipts_in is not None:
        ri = Path(receipts_in)
        require_external(root_path, ri)
        read_p = ri.with_name(f'{ri.name}.budget.json')
        require_external(root_path, read_p)
    if receipts_out is not None:
        ro = Path(receipts_out)
        require_external(root_path, ro)
        write_p = ro.with_name(f'{ro.name}.budget.json')
        require_external(root_path, write_p)
    return read_p, write_p


def _load_budget_accounting(
    root_path: Path,
    read_path: Path | None,
    *,
    epoch: int,
    trial_ledger=None,
) -> tuple[dict, dict[str, dict]]:
    """Restore monotonic cumulative compute usage for ``epoch`` from budget ledger and trial ledger."""
    state: dict = {
        'spent_cpu_ms': 0,
        'attempts_used': 0,
        'attempts_by_work': {},
        'spent_usd_cents': 0,
        'spent_tokens': 0,
    }
    epochs_map: dict[str, dict] = {}
    if read_path is not None:
        require_external(root_path, read_path)
        if read_path.is_symlink():
            raise ValueError('compute budget accounting file must not be a symlink')
        if read_path.exists():
            doc = load_json(read_path)
            state, epochs_map = validate_accounting_document(doc, epoch=epoch)
    if trial_ledger is not None:
        tl_path = Path(trial_ledger)
        prior_trials = [
            r for r in load_trial_ledger(tl_path, chip_root=root_path)
            if r['epoch'] == epoch
        ]
        state['attempts_used'] = max(state['attempts_used'], len(prior_trials))
        work_counts: dict[str, int] = {}
        for rec in prior_trials:
            wid = str(rec['work'])
            work_counts[wid] = work_counts.get(wid, 0) + 1
        for wid, cnt in work_counts.items():
            state['attempts_by_work'][wid] = max(state['attempts_by_work'].get(wid, 0), cnt)
    return state, epochs_map


def _write_budget_accounting(
    root_path: Path,
    write_path: Path,
    *,
    epoch: int,
    state: dict,
    prior_epochs: dict[str, dict],
) -> dict:
    """Atomically persist monotonic integer compute usage outside the chip repository."""
    require_external(root_path, write_path)
    if write_path.is_symlink():
        raise ValueError('compute budget accounting file must not be a symlink')
    doc = build_accounting_document(
        epoch=epoch,
        spent_cpu_ms=state['spent_cpu_ms'],
        attempts_used=state['attempts_used'],
        attempts_by_work=state['attempts_by_work'],
        spent_usd_cents=state['spent_usd_cents'],
        spent_tokens=state['spent_tokens'],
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


def _merge_budget_statuses(primary: dict, secondary: dict) -> dict:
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
    return {
        **primary,
        'status': status,
        'hard_stop': hard_stop,
        'warnings': warnings,
        'violations': violations,
    }


def _collect_and_archive_artifacts(
    artifacts_scratch: Path,
    dest_dir: Path,
    measurement: dict,
    *,
    owner_label: str,
) -> dict:
    """Deterministically hash and archive files emitted into $PRISM_ARTIFACTS_DIR (F-23)."""
    declared = measurement.get('artifacts') if isinstance(measurement, dict) else {}
    if not isinstance(declared, dict):
        declared = {}

    emitted: list[tuple[str, Path]] = []
    if artifacts_scratch.is_dir():
        for dirpath, dirnames, filenames in os.walk(artifacts_scratch, followlinks=False):
            dirnames.sort()
            filenames.sort()
            cur = Path(dirpath)
            for dname in list(dirnames):
                if (cur / dname).is_symlink():
                    raise ValueError(f'symlink forbidden in PRISM_ARTIFACTS_DIR: {dname}')
            for fname in filenames:
                fpath = cur / fname
                if fpath.is_symlink() or not fpath.is_file():
                    raise ValueError(f'non-regular file forbidden in PRISM_ARTIFACTS_DIR: {fname}')
                rel = fpath.relative_to(artifacts_scratch).as_posix()
                if rel.startswith('/') or '..' in Path(rel).parts:
                    raise ValueError(f'unsafe artifact relative path: {rel}')
                emitted.append((rel, fpath))

    if len(emitted) > _MAX_ARTIFACT_FILES:
        raise ValueError(f'too many artifacts emitted by {owner_label} (max {_MAX_ARTIFACT_FILES})')

    dest_dir.mkdir(parents=True, exist_ok=True)
    archived_files: dict[str, dict] = {}
    total_bytes = 0
    for rel, src in emitted:
        raw = src.read_bytes()
        size = len(raw)
        if size > _MAX_ARTIFACT_FILE_BYTES:
            raise ValueError(f'artifact {rel} exceeds 64 MiB limit')
        total_bytes += size
        if total_bytes > _MAX_ARTIFACT_TOTAL_BYTES:
            raise ValueError(f'total artifacts for {owner_label} exceed 256 MiB limit')
        digest_hex = sha256(raw).hexdigest()

        # Cross-verify against any matching key declared in measurement.artifacts
        stem = Path(rel).stem
        fname = Path(rel).name
        for cand_key in (rel, fname, stem):
            if cand_key in declared and declared[cand_key] != digest_hex:
                raise ValueError(
                    f'archived artifact {owner_label}/{rel} sha256 ({digest_hex[:12]}) '
                    f'disagrees with measurement.artifacts[{cand_key!r}] ({declared[cand_key][:12]})'
                )

        target = dest_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        archived_files[rel] = {
            'sha256': digest_hex,
            'bytes': size,
            'relpath': f'{owner_label}/{rel}',
        }

    return {
        'owner': owner_label,
        'files': archived_files,
        'file_count': len(archived_files),
        'total_bytes': total_bytes,
    }


def _oracle_runtime_files(files):
    """Return frozen verify/* scripts/testbenches excluding verify/fixtures/ control data."""
    return {
        k: v
        for k, v in files.items()
        if k.startswith(ORACLE_PREFIX) and not k.startswith(FIXTURES_PREFIX)
    }


def verify_write_scope(frozen_files, candidate_files, write_scope):
    """Fail closed if candidate modifies, adds, or deletes any path outside write_scope."""
    allowed = set(write_scope)
    all_keys = set(frozen_files) | set(candidate_files)
    changed = sorted(k for k in all_keys if frozen_files.get(k) != candidate_files.get(k))
    violations = [k for k in changed if k not in allowed]
    if violations:
        raise ValueError('change outside write_scope: ' + ', '.join(violations))
    return changed


def _write_tree(scratch, entries, *, readonly=False):
    for rel, content in entries.items():
        if rel.startswith('/') or '..' in Path(rel).parts:
            raise ValueError(f'unsafe relative path: {rel}')
        target = scratch / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        if readonly:
            mode = 0o500 if rel.endswith(('.py', '.sh')) else 0o400
            os.chmod(target, mode)


def _exec_oracle(scratch, oracle_rel, extra_env, *, timeout, toolchain_env=None, artifacts_dir=None):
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
    art_env = {}
    if artifacts_dir is not None:
        artifacts_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        art_env['PRISM_ARTIFACTS_DIR'] = str(artifacts_dir)
    env = {
        'PATH': tc_path or os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
        'LC_ALL': 'C',
        'HOME': str(fake_home),
        **tc_env,
        **art_env,
        **extra_env,
    }
    proc = subprocess.run(
        cmd,
        cwd=scratch,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )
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


def run_l1_oracle(root, revision, *, oracle_cmd='verify/run_l1.py', timeout=120):
    """Execute a chip repo's verify/ L1 Walking Skeleton oracle in an isolated scratch directory."""
    commit = commit_sha(revision)
    validate_oracle_path(oracle_cmd)
    files = Revision.at(root, commit).read_head()
    if oracle_cmd not in files:
        raise ValueError(f'missing L1 oracle in commit: {oracle_cmd}')
    oracle_sha = oracle_tree_digest(files)
    tc_env = resolve_oracle_toolchain_env(files)

    with TemporaryDirectory(prefix='prism-l1-oracle-', dir='/tmp') as td:
        scratch = Path(td)
        _write_tree(scratch, {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, _oracle_runtime_files(files), readonly=True)
        _write_tree(scratch, {k: v for k, v in files.items()
                              if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}, readonly=True)
        measurement = _exec_oracle(
            scratch,
            oracle_cmd,
            {'PRISM_STAGE': 'L1', 'PRISM_COMMIT': commit},
            timeout=timeout,
            toolchain_env=tc_env,
        )
    meas_sha = validate_l1_measurement(measurement)
    out = {
        'commit_sha': commit,
        'oracle_cmd': oracle_cmd,
        'oracle_tree_sha256': oracle_sha,
        'measurement_sha256': meas_sha,
        'measurement': measurement,
    }
    if tc_env is not None:
        out['toolchain_provenance'] = tc_env['provenance']
    return out


def run_work_oracle(
    root,
    frozen_revision,
    candidate_revision,
    work_id,
    *,
    repo_id=None,
    freeze_attestation=None,
    allow_unfrozen_dry_run=False,
    expected_oracle_sha256=None,
    trial_ledger=None,
    budget_ledger=None,
    spent_usd_cents=0,
    spent_tokens=None,
    usage_verified=True,
    artifacts_out=None,
    timeout=None,
    patch=None,
):
    """Execute HG1-frozen verify/ oracle against a write_scope-checked Work candidate."""
    frozen_commit = commit_sha(frozen_revision)
    parent_commit = commit_sha(candidate_revision)
    candidate_commit = parent_commit
    patch_sha = None

    frozen_files = Revision.at(root, frozen_commit).read_head()

    freeze_verified = False
    eff_attestation = freeze_attestation
    if eff_attestation is None and repo_id is not None:
        env_att = os.environ.get('PRISM_FREEZE_ATTESTATION', '').strip()
        if env_att:
            eff_attestation = env_att
    if repo_id is not None:
        if allow_unfrozen_dry_run:
            raise ValueError('cannot combine --repo-id with --dry-run-unfrozen')
        if eff_attestation is not None:
            approval.verify_freeze_attestation(
                root, eff_attestation, repo_id=repo_id, merged=frozen_commit,
                work_id=work_id, frozen_files=frozen_files,
            )
        else:
            approval.verify_oracle_freeze(root, repo_id, frozen_commit, work_id)
        freeze_verified = True
    elif not allow_unfrozen_dry_run:
        raise ValueError(
            'HG1 Freeze required before Work execution: pass --repo-id (and --freeze-attestation when running as prism-worker) '
            'or --dry-run-unfrozen for non-authoritative local diagnostics'
        )

    nodes = compile_dag(parse_dag(frozen_files['governance/dag.yaml']))
    budget = parse_quantities(frozen_files['governance/budget.yaml'])
    plan = parse_json(frozen_files[PLAN_PATH])
    timeout = int((plan.get('timeouts') or {}).get('oracle_sec', 120)) if timeout is None else int(timeout)
    compiled_graph = compile_execution_graph(nodes, plan, budget)
    plan_sha = compiled_graph['plan_sha256']

    if work_id not in plan['atomic_gates']:
        raise ValueError(f'unknown work_id in frozen plan: {work_id}')
    oracle_cmd = plan['atomic_gates'][work_id].get('oracle_cmd')
    if not oracle_cmd:
        raise ValueError(f'frozen plan missing atomic_gates.{work_id}.oracle_cmd')
    validate_oracle_path(oracle_cmd)
    if oracle_cmd not in frozen_files:
        raise ValueError(f'frozen commit missing oracle: {oracle_cmd}')

    oracle_sha = oracle_tree_digest(frozen_files)
    if expected_oracle_sha256 is not None:
        if hex_digest(expected_oracle_sha256, 'expected_oracle_sha256') != oracle_sha:
            raise ValueError('oracle tree hash mismatch against HG1 freeze')

    root_path = Path(root)
    work_budget_policy = extract_plan_budget_policy(plan, work_id=work_id)
    total_budget_policy = extract_plan_budget_policy(plan)
    caller_usd = require_nonneg_int(spent_usd_cents, 'budget.spent_usd_cents')
    caller_tok = require_nonneg_int(spent_tokens, 'budget.spent_tokens') if spent_tokens is not None else None
    if type(usage_verified) is not bool:
        raise ValueError('expected bool for budget.usage_verified')
    budget_read_p, budget_write_p = _resolve_budget_paths(
        root_path, budget_ledger=budget_ledger, trial_ledger=trial_ledger,
    )
    acct_state, prior_epochs = _load_budget_accounting(
        root_path, budget_read_p, epoch=plan['epoch'], trial_ledger=trial_ledger,
    )
    eff_usd = max(acct_state['spent_usd_cents'], caller_usd)
    eff_tok = (
        max(acct_state['spent_tokens'], caller_tok)
        if caller_tok is not None
        else (acct_state['spent_tokens'] if acct_state['spent_tokens'] > 0 else None)
    )
    prior_work_attempts = acct_state['attempts_by_work'].get(work_id, 0)
    prior_total_attempts = acct_state['attempts_used']
    pre_work_budget = evaluate_compute_budget(
        work_budget_policy,
        spent_cpu_ms=acct_state['spent_cpu_ms'],
        spent_usd_cents=eff_usd,
        attempts_used=prior_work_attempts + 1,
        spent_tokens=eff_tok,
        usage_verified=usage_verified,
        enforce_stop_pct=True,
    )
    pre_total_budget = evaluate_compute_budget(
        total_budget_policy,
        spent_cpu_ms=acct_state['spent_cpu_ms'],
        spent_usd_cents=eff_usd,
        attempts_used=prior_total_attempts + 1,
        spent_tokens=eff_tok,
        usage_verified=usage_verified,
        enforce_stop_pct=True,
    )
    pre_budget = _merge_budget_statuses(pre_work_budget, pre_total_budget)
    if pre_budget['hard_stop']:
        raise ValueError('; '.join(pre_budget['violations']))

    if patch is not None:
        val = validate_structured_output('work_design_patch', patch, plan=plan, work_id=work_id)
        if not val['valid']:
            first_err = val['errors'][0]['message'] if val['errors'] else 'invalid work_design_patch'
            raise ValueError(f'invalid work_design_patch: {first_err}')
        patch_sha = val['payload_sha256']
        file_updates = {
            str(entry['path']): str(entry['content']).encode('utf-8')
            for entry in patch['files']
        }
        candidate_commit = materialize_patch_commit(root, parent_commit, file_updates, work_id, patch_sha)

    candidate_files = Revision.at(root, candidate_commit).read_head()

    scope = plan['subagent_tasks'][work_id]['write_scope']
    changed = verify_write_scope(frozen_files, candidate_files, scope)
    eff_timeout = int((plan.get('timeouts') or {}).get('oracle_sec', 120)) if timeout is None else int(timeout)
    tc_env = resolve_oracle_toolchain_env(frozen_files)
    art_out_path = Path(artifacts_out) if artifacts_out is not None else None
    if art_out_path is not None:
        require_external(Path(root), art_out_path)
    archived_info = None

    with TemporaryDirectory(prefix=f'prism-work-{work_id}-', dir='/tmp') as td:
        scratch = Path(td)
        # Always populate governance/ and verify/ strictly from the HG1-frozen commit (excluding verify/fixtures/)!
        _write_tree(scratch, {k: v for k, v in frozen_files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, _oracle_runtime_files(frozen_files), readonly=True)
        # Populate workspace files from frozen base, then overlay ONLY the allowed write_scope from candidate.
        base_ws = {k: v for k, v in frozen_files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}
        cand_scope = {k: candidate_files[k] for k in scope if k in candidate_files}
        _write_tree(scratch, {**base_ws, **cand_scope}, readonly=True)
        art_scratch = (scratch / '.prism_artifacts') if art_out_path is not None else None
        exec_t0_ns = time.monotonic_ns()
        measurement = _exec_oracle(
            scratch,
            oracle_cmd,
            {
                'PRISM_STAGE': 'WORK',
                'PRISM_WORK_ID': work_id,
                'PRISM_FROZEN_COMMIT': frozen_commit,
                'PRISM_CANDIDATE_COMMIT': candidate_commit,
            },
            timeout=eff_timeout,
            toolchain_env=tc_env,
            artifacts_dir=art_scratch,
        )
        exec_cpu_ms = max(0, (time.monotonic_ns() - exec_t0_ns) // 1_000_000)
        if art_out_path is not None and art_scratch is not None:
            archived_info = _collect_and_archive_artifacts(
                art_scratch, art_out_path / work_id, measurement, owner_label=work_id,
            )

    gate = evaluate_work_gate(plan, budget, measurement)
    if gate['work'] != work_id:
        raise ValueError('oracle returned measurement for a different work_id')

    acct_state['spent_cpu_ms'] += exec_cpu_ms
    acct_state['attempts_used'] = prior_total_attempts + 1
    acct_state['attempts_by_work'][work_id] = prior_work_attempts + 1
    acct_state['spent_usd_cents'] = eff_usd
    if eff_tok is not None:
        acct_state['spent_tokens'] = eff_tok
    if budget_write_p is not None:
        _write_budget_accounting(
            root_path, budget_write_p, epoch=plan['epoch'], state=acct_state, prior_epochs=prior_epochs,
        )
    post_work_budget = evaluate_compute_budget(
        work_budget_policy,
        spent_cpu_ms=acct_state['spent_cpu_ms'],
        spent_usd_cents=eff_usd,
        attempts_used=acct_state['attempts_by_work'][work_id],
        spent_tokens=eff_tok,
        usage_verified=usage_verified,
        enforce_stop_pct=True,
    )
    post_total_budget = evaluate_compute_budget(
        total_budget_policy,
        spent_cpu_ms=acct_state['spent_cpu_ms'],
        spent_usd_cents=eff_usd,
        attempts_used=acct_state['attempts_used'],
        spent_tokens=eff_tok,
        usage_verified=usage_verified,
        enforce_stop_pct=True,
    )
    compute_budget_status = _merge_budget_statuses(post_work_budget, post_total_budget)

    scope_blobs = {k: candidate_files[k] for k in scope if k in candidate_files}
    dut_sha = (
        measurement['artifacts'].get('dut_netlist')
        or measurement['artifacts'].get('dut')
        or digest(file_hashes(scope_blobs))
    )
    out = {
        'work': work_id,
        'frozen_commit': frozen_commit,
        'candidate_commit': candidate_commit,
        **({'parent_commit': parent_commit, 'patch_sha256': patch_sha} if patch_sha is not None else {}),
        'freeze_verified': freeze_verified,
        'work_released': freeze_verified,
        'plan_sha256': plan_sha,
        'oracle_cmd': oracle_cmd,
        'oracle_tree_sha256': oracle_sha,
        'dut_sha256': dut_sha,
        'changed_files': changed,
        'gate': gate,
        'measurement': measurement,
        'compute_budget_status': compute_budget_status,
    }
    if tc_env is not None:
        out['toolchain_provenance'] = tc_env['provenance']
    if archived_info is not None:
        out['archived_artifacts'] = archived_info
    if trial_ledger is not None:
        rec = append_trial_record(
            Path(trial_ledger),
            epoch=plan['epoch'],
            work=work_id,
            frozen_commit=frozen_commit,
            candidate_commit=candidate_commit,
            dut_sha256=dut_sha,
            oracle_tree_sha256=oracle_sha,
            changed_files=changed,
            result=gate['result'],
            reasons=gate['reasons'],
            margins=gate['margins'],
            metrics=measurement['metrics'],
            chip_root=Path(root),
        )
        out['trial_record_sha256'] = rec['record_sha256']
        out['trial_index'] = rec['trial_index']
        all_epoch_trials = [
            r for r in load_trial_ledger(Path(trial_ledger), chip_root=Path(root))
            if r['epoch'] == plan['epoch']
        ]
        history = [r for r in all_epoch_trials if r['work'] == work_id]
        alloc = budget['allocations'][work_id]
        est_map = budget.get('estimates') or {}
        trial_series = []
        for idx_h, h_rec in enumerate(history):
            non_budget_fail = any(not r.startswith('budget_exceeded:') for r in h_rec['reasons'])
            ppms = [
                int(round((int(rem) * 1_000_000) / max(1, int(alloc.get(ax, 1)))))
                for ax, rem in h_rec['margins'].items()
            ]
            w_ppm = -200_000 if non_budget_fail else (min(ppms) if ppms else (150_000 if h_rec['result'] == 'Pass' else -150_000))
            trial_series.append({
                'trial_id': h_rec['trial_id'],
                'result': h_rec['result'],
                'worst_margin_ppm': w_ppm,
                'is_current': idx_h == len(history) - 1,
            })
        cur_w_ppm = trial_series[-1]['worst_margin_ppm']
        deficit_amt = max(0, max((-int(v) for v in gate['margins'].values()), default=0))
        siblings = []
        if deficit_amt > 0:
            worst_ax = min(gate['margins'], key=lambda k: gate['margins'][k])
            eco_cfg = budget.get('eco') or {}
            raw_pairs = (
                eco_cfg.get('allowed_pairs') if isinstance(eco_cfg, dict) and 'allowed_pairs' in eco_cfg else budget.get('pairs')
            ) or []
            allowed_sets = [set(p) for p in raw_pairs if isinstance(p, list) and len(p) == 2]
            max_per_pair = min(
                2,
                int(
                    (eco_cfg.get('max_transfers_per_pair') if isinstance(eco_cfg, dict) else None)
                    or budget.get('max_eco_per_pair')
                    or 2
                ),
            )
            eco_hist = list(budget.get('eco_history') or budget.get('history') or [])
            for sib_id, sib_alloc in sorted(budget['allocations'].items()):
                if sib_id == work_id or worst_ax not in sib_alloc:
                    continue
                pair_uses = sum(1 for h in eco_hist if isinstance(h, list) and set(h) == {sib_id, work_id})
                pair_ok = ({sib_id, work_id} in allowed_sets) and (pair_uses < max_per_pair)
                sib_passes = [r for r in all_epoch_trials if r['work'] == sib_id and r['result'] == 'Pass']
                if sib_passes and worst_ax in sib_passes[-1]['margins']:
                    sib_est = int(sib_alloc[worst_ax]) - int(sib_passes[-1]['margins'][worst_ax])
                    meas_done = True
                elif isinstance(est_map.get(sib_id), dict) and worst_ax in est_map[sib_id]:
                    sib_est = int(est_map[sib_id][worst_ax])
                    meas_done = False
                else:
                    sib_est = int(sib_alloc[worst_ax])
                    meas_done = False
                stale_union = (
                    set(compiled_graph['works'][work_id]['transitive_dependents'])
                    | set(compiled_graph['works'][sib_id]['transitive_dependents'])
                )
                stale_cnt = max(1, len(stale_union))
                siblings.append({
                    'work': sib_id,
                    'allocation': int(sib_alloc[worst_ax]),
                    'estimate': sib_est,
                    'measured_complete': meas_done,
                    'pair_allowed': pair_ok,
                    'stale_nodes': stale_cnt,
                })
        cb = plan['compute_budget']
        max_att = int(plan['subagent_tasks'][work_id]['max_attempts'])
        out['loop_advice'] = evaluate_loop_regret(
            specs=[{'id': work_id, 'name': f'{work_id} worst constraint', 'block': work_id,
                    'tier': 'hard', 'margin_ppm': cur_w_ppm}],
            trials=trial_series,
            hard_blocker_count=0 if gate['result'] == 'Pass' else 1,
            pending_check_count=0,
            budget_state={
                'remaining_usd_cents': max(0, int(cb['hard_cap_usd_cents']) - eff_usd),
                'spent_usd_cents': eff_usd,
                'attempts_used': len(history),
                'attempts_max': max_att,
            },
            meso_siblings=siblings,
            deficit_amount=deficit_amt,
            fidelity_override='full_pex',
            regret_policy=plan.get('regret_policy'),
        )
    return out


def _contract_and_design_digests(nodes, frozen_files, candidate_files, plan):
    contract_digests = {}
    if 'governance/contract.json' in frozen_files:
        contract_digests['C_if'] = digest(file_hashes({'governance/contract.json': frozen_files['governance/contract.json']}))
    if 'governance/floorplan.yaml' in frozen_files:
        contract_digests['C_floorplan'] = digest(
            file_hashes({'governance/floorplan.yaml': frozen_files['governance/floorplan.yaml']})
        )
    design_digests = {}
    for node in nodes:
        if node.kind == 'Work':
            scope = plan['subagent_tasks'][node.id]['write_scope']
            blobs = {k: candidate_files[k] for k in scope if k in candidate_files}
            design_digests[node.id] = digest(file_hashes(blobs))
    return contract_digests, design_digests


def _execute_work_in_isolated_scratch(
    *,
    work_id,
    plan,
    budget,
    frozen_commit,
    candidate_commit,
    frozen_files,
    candidate_files,
    overlay_scopes,
    timeout,
    toolchain_env=None,
    artifacts_out=None,
):
    oracle_cmd = plan['atomic_gates'][work_id].get('oracle_cmd')
    if not oracle_cmd:
        raise ValueError(f'frozen plan missing atomic_gates.{work_id}.oracle_cmd')
    validate_oracle_path(oracle_cmd)
    if oracle_cmd not in frozen_files:
        raise ValueError(f'frozen commit missing oracle: {oracle_cmd}')
    eff_tc = toolchain_env if toolchain_env is not None else resolve_oracle_toolchain_env(frozen_files)
    archived_info = None

    with TemporaryDirectory(prefix=f'prism-work-{work_id}-', dir='/tmp') as td:
        scratch = Path(td)
        _write_tree(scratch, {k: v for k, v in frozen_files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, _oracle_runtime_files(frozen_files), readonly=True)
        base_ws = {k: v for k, v in frozen_files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}
        cand_overlay = {k: candidate_files[k] for k in overlay_scopes if k in candidate_files}
        _write_tree(scratch, {**base_ws, **cand_overlay}, readonly=True)
        art_scratch = (scratch / '.prism_artifacts') if artifacts_out is not None else None
        measurement = _exec_oracle(
            scratch,
            oracle_cmd,
            {
                'PRISM_STAGE': 'WORK',
                'PRISM_WORK_ID': work_id,
                'PRISM_FROZEN_COMMIT': frozen_commit,
                'PRISM_CANDIDATE_COMMIT': candidate_commit,
            },
            timeout=timeout,
            toolchain_env=eff_tc,
            artifacts_dir=art_scratch,
        )
        if artifacts_out is not None and art_scratch is not None:
            archived_info = _collect_and_archive_artifacts(
                art_scratch, Path(artifacts_out) / work_id, measurement, owner_label=work_id,
            )
    gate = evaluate_work_gate(plan, budget, measurement)
    if gate['work'] != work_id:
        raise ValueError('oracle returned measurement for a different work_id')
    own_scope = plan['subagent_tasks'][work_id]['write_scope']
    own_blobs = {k: candidate_files[k] for k in own_scope if k in candidate_files}
    dut_sha = (
        measurement['artifacts'].get('dut_netlist')
        or measurement['artifacts'].get('dut')
        or digest(file_hashes(own_blobs))
    )
    res_out = {'work': work_id, 'dut_sha256': dut_sha, 'gate': gate, 'measurement': measurement}
    if eff_tc is not None:
        res_out['toolchain_provenance'] = eff_tc['provenance']
    if archived_info is not None:
        res_out['archived_artifacts'] = archived_info
    return res_out


def _execute_integration_in_isolated_scratch(
    *,
    node_id,
    plan,
    frozen_commit,
    candidate_commit,
    frozen_files,
    candidate_files,
    union_scope,
    timeout,
    toolchain_env=None,
    artifacts_out=None,
):
    ig = plan['integration_gate']
    oracle_cmd = ig['oracle_cmd']
    validate_oracle_path(oracle_cmd)
    if oracle_cmd not in frozen_files:
        raise ValueError(f'frozen commit missing integration oracle: {oracle_cmd}')
    eff_tc = toolchain_env if toolchain_env is not None else resolve_oracle_toolchain_env(frozen_files)
    archived_info = None

    with TemporaryDirectory(prefix=f'prism-integ-{node_id}-', dir='/tmp') as td:
        scratch = Path(td)
        _write_tree(scratch, {k: v for k, v in frozen_files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, _oracle_runtime_files(frozen_files), readonly=True)
        base_ws = {k: v for k, v in frozen_files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}
        cand_overlay = {k: candidate_files[k] for k in union_scope if k in candidate_files}
        _write_tree(scratch, {**base_ws, **cand_overlay}, readonly=True)
        art_scratch = (scratch / '.prism_artifacts') if artifacts_out is not None else None
        measurement = _exec_oracle(
            scratch,
            oracle_cmd,
            {
                'PRISM_STAGE': 'INTEGRATION',
                'PRISM_NODE_ID': node_id,
                'PRISM_FROZEN_COMMIT': frozen_commit,
                'PRISM_CANDIDATE_COMMIT': candidate_commit,
            },
            timeout=timeout,
            toolchain_env=eff_tc,
            artifacts_dir=art_scratch,
        )
        if artifacts_out is not None and art_scratch is not None:
            archived_info = _collect_and_archive_artifacts(
                art_scratch, Path(artifacts_out) / node_id, measurement, owner_label=node_id,
            )
    gate = evaluate_integration_gate(plan, measurement)
    res_out = {'node': node_id, 'gate': gate, 'measurement': measurement}
    if eff_tc is not None:
        res_out['toolchain_provenance'] = eff_tc['provenance']
    if archived_info is not None:
        res_out['archived_artifacts'] = archived_info
    return res_out


def run_chip_dag(
    root,
    frozen_revision,
    candidate_revision=None,
    *,
    repo_id=None,
    allow_unfrozen_dry_run=False,
    status_only=False,
    receipts_in=None,
    receipts_out=None,
    trial_ledger=None,
    budget_ledger=None,
    spent_usd_cents=0,
    spent_tokens=None,
    usage_verified=True,
    artifacts_out=None,
    meso_propose=True,
    max_workers=4,
    timeout=None,
    scheduler='frontier',
    duration_hints_ms=None,
    progress_out=None,
    progress_emitter=None,
    freeze_attestation=None,
):
    """Evaluate generic chip Merkle DAG, dispatch Works via Dependency-Frontier or Wave scheduler, and propose Meso Level-1 transfers."""
    root_path = Path(root)
    frozen_commit = commit_sha(frozen_revision)
    candidate_commit = commit_sha(candidate_revision or frozen_revision)
    if not 1 <= int(max_workers) <= 8:
        raise ValueError('max_workers must be in [1, 8]')
    if scheduler not in ('frontier', 'wave'):
        raise ValueError("scheduler must be 'frontier' or 'wave'")

    frozen_files = Revision.at(root_path, frozen_commit).read_head()
    candidate_files = Revision.at(root_path, candidate_commit).read_head()

    nodes = compile_dag(parse_dag(frozen_files['governance/dag.yaml']))
    budget = parse_quantities(frozen_files['governance/budget.yaml'])
    plan = parse_json(frozen_files[PLAN_PATH])
    timeout = int((plan.get('timeouts') or {}).get('oracle_sec', 120)) if timeout is None else int(timeout)
    models_cfg = None
    if 'prism.json' in frozen_files:
        p_doc = parse_json(frozen_files['prism.json'])
        if isinstance(p_doc, dict) and isinstance(p_doc.get('models'), dict):
            models_cfg = p_doc['models']
    compiled_graph = compile_execution_graph(
        nodes,
        plan,
        budget,
        models=models_cfg,
        duration_hints_ms=duration_hints_ms,
    )
    plan_sha = compiled_graph['plan_sha256']
    oracle_sha = oracle_tree_digest(frozen_files)

    work_ids = [n.id for n in nodes if n.kind == 'Work']
    freeze_verified = False
    eff_attestation = freeze_attestation
    if eff_attestation is None and repo_id is not None:
        env_att = os.environ.get('PRISM_FREEZE_ATTESTATION', '').strip()
        if env_att:
            eff_attestation = env_att
    if repo_id is not None:
        if allow_unfrozen_dry_run:
            raise ValueError('cannot combine --repo-id with --dry-run-unfrozen')
        for wid in work_ids:
            if eff_attestation is not None:
                approval.verify_freeze_attestation(
                    root_path, eff_attestation, repo_id=repo_id, merged=frozen_commit,
                    work_id=wid, frozen_files=frozen_files,
                )
            else:
                approval.verify_oracle_freeze(root_path, repo_id, frozen_commit, wid)
        freeze_verified = True
    elif not allow_unfrozen_dry_run and not status_only:
        raise ValueError(
            'HG1 Freeze required before DAG Work execution: pass --repo-id (and --freeze-attestation when running as prism-worker) '
            'or --dry-run-unfrozen for non-authoritative local diagnostics'
        )

    union_scope = sorted({p for wid in work_ids for p in plan['subagent_tasks'][wid]['write_scope']})
    changed_files = verify_write_scope(frozen_files, candidate_files, union_scope)
    contract_digests, design_digests = _contract_and_design_digests(nodes, frozen_files, candidate_files, plan)

    art_out_path = Path(artifacts_out) if artifacts_out is not None else None
    if art_out_path is not None:
        require_external(root_path, art_out_path)

    active_receipts: dict[str, dict] = {}
    active_integration_receipts: dict[str, dict] = {}
    receipt_archived_artifacts: dict[str, dict] = {}
    if receipts_in is not None:
        in_path = Path(receipts_in)
        require_external(root_path, in_path)
        if in_path.exists():
            bundle = load_json(in_path)
            if not isinstance(bundle, dict) or bundle.get('schema') != RECEIPT_BUNDLE_SCHEMA:
                raise ValueError('unsupported Work receipts bundle schema')
            active_receipts = dict(bundle.get('receipts') or {})
            active_integration_receipts = dict(bundle.get('integration_receipts') or {})
            if isinstance(bundle.get('archived_artifacts'), dict):
                receipt_archived_artifacts = dict(bundle['archived_artifacts'])

    g1_effective = freeze_verified or allow_unfrozen_dry_run
    initial_dag = evaluate_chip_dag(
        nodes=nodes,
        plan=plan,
        budget_doc=budget,
        contract_digests=contract_digests,
        design_digests=design_digests,
        oracle_tree_sha256=oracle_sha,
        skeleton_frozen=g1_effective,
        l1_passed=g1_effective,
        work_receipts=active_receipts,
        integration_receipts=active_integration_receipts,
    )
    reused_set: set[str] = (
        {w for w in work_ids if initial_dag['nodes'][w]['status'] == 'Valid'} if status_only else set()
    )
    work_results: dict[str, dict] = {}
    failed_works: dict[str, dict] = {}
    quarantined_works: dict[str, list[str]] = {}
    budget_stopped_works: list[str] = []
    frontier_trace: list[dict] = []
    ledger_lock = Lock()
    t0_ns = time.monotonic_ns()

    total_budget_policy = extract_plan_budget_policy(plan)
    work_budget_policies = {wid: extract_plan_budget_policy(plan, work_id=wid) for wid in work_ids}
    caller_usd = require_nonneg_int(spent_usd_cents, 'budget.spent_usd_cents')
    caller_tok = require_nonneg_int(spent_tokens, 'budget.spent_tokens') if spent_tokens is not None else None
    if type(usage_verified) is not bool:
        raise ValueError('expected bool for budget.usage_verified')
    budget_read_p, budget_write_p = _resolve_budget_paths(
        root_path,
        budget_ledger=budget_ledger,
        trial_ledger=trial_ledger,
        receipts_in=receipts_in,
        receipts_out=receipts_out,
    )
    acct_state, prior_epochs = _load_budget_accounting(
        root_path, budget_read_p, epoch=plan['epoch'], trial_ledger=trial_ledger,
    )
    acct_state['spent_usd_cents'] = max(acct_state['spent_usd_cents'], caller_usd)
    if caller_tok is not None:
        acct_state['spent_tokens'] = max(acct_state['spent_tokens'], caller_tok)
    in_flight_start_ns: dict[str, int] = {}
    budget_stopped = False

    def _eval_dag_budget_locked(*, pending_work: str | None = None, extra_attempts: int = 0) -> dict:
        now_ns = time.monotonic_ns()
        in_flight_ms = sum(max(0, (now_ns - s_ns) // 1_000_000) for s_ns in in_flight_start_ns.values())
        eff_cpu_ms = acct_state['spent_cpu_ms'] + in_flight_ms
        eff_attempts = acct_state['attempts_used'] + len(in_flight_start_ns) + extra_attempts
        eff_tok_val = (
            acct_state['spent_tokens']
            if (caller_tok is not None or acct_state['spent_tokens'] > 0)
            else None
        )
        total_st = evaluate_compute_budget(
            total_budget_policy,
            spent_cpu_ms=eff_cpu_ms,
            spent_usd_cents=acct_state['spent_usd_cents'],
            attempts_used=eff_attempts,
            spent_tokens=eff_tok_val,
            usage_verified=usage_verified,
            enforce_stop_pct=True,
        )
        if pending_work is not None and pending_work in work_budget_policies:
            in_flight_same = 1 if pending_work in in_flight_start_ns else 0
            work_att = acct_state['attempts_by_work'].get(pending_work, 0) + in_flight_same + extra_attempts
            work_st = evaluate_compute_budget(
                work_budget_policies[pending_work],
                spent_cpu_ms=eff_cpu_ms,
                spent_usd_cents=acct_state['spent_usd_cents'],
                attempts_used=work_att,
                spent_tokens=eff_tok_val,
                usage_verified=usage_verified,
                enforce_stop_pct=True,
            )
            return _merge_budget_statuses(total_st, work_st)
        return total_st

    def _record_budget_completion_locked(node_label: str, exec_ms: int, *, is_work: bool) -> None:
        in_flight_start_ns.pop(node_label, None)
        acct_state['spent_cpu_ms'] += max(0, exec_ms)
        if is_work:
            acct_state['attempts_used'] += 1
            acct_state['attempts_by_work'][node_label] = acct_state['attempts_by_work'].get(node_label, 0) + 1
        if budget_write_p is not None and not status_only:
            _write_budget_accounting(
                root_path, budget_write_p, epoch=plan['epoch'], state=acct_state, prior_epochs=prior_epochs,
            )

    def _mark_budget_stopped_work(wid: str) -> None:
        if wid in budget_stopped_works:
            return
        budget_stopped_works.append(wid)
        b_ms = _elapsed_ms()
        crit_b = bool(compiled_graph['works'][wid]['on_critical_path']) if wid in compiled_graph['works'] else False
        frontier_trace.append({
            'work': wid,
            'resolution': 'budget_stopped',
            'admitted_ms': b_ms,
            'completed_ms': b_ms,
            'duration_ms': 0,
            'on_critical_path': crit_b,
            'quarantined_by': [],
        })

    def _elapsed_ms() -> int:
        return max(0, (time.monotonic_ns() - t0_ns) // 1_000_000)

    emitter: ProgressEmitter | None = progress_emitter
    if emitter is None and progress_out is not None:
        contract_doc = parse_json(frozen_files['governance/contract.json']) if 'governance/contract.json' in frozen_files else None
        p_name = (
            str(contract_doc.get('chip_name') or contract_doc.get('project') or '')[:120]
            if isinstance(contract_doc, dict) else ''
        ) or root_path.name or 'prism-chip'
        integ_nodes = [n.id for n in nodes if n.kind == 'Integration' and n.id != 'G1_walking_skeleton']
        emitter = ProgressEmitter(
            progress_out,
            chip_root=root_path,
            project_name=p_name,
            profile='prism.chip-dag-status/v1',
            commit_sha=candidate_commit,
            work_nodes=work_ids,
            work_waves=compiled_graph['parallel_waves'],
            critical_path_works=compiled_graph['critical_path_works'],
            epoch=plan['epoch'],
            integration_label=f'{integ_nodes[0]} · 統合' if integ_nodes else 'I_top · 統合',
            freeze_verified=freeze_verified,
            budget_doc=budget,
        )
    if emitter is not None:
        integ_nodes = [n.id for n in nodes if n.kind == 'Integration' and n.id != 'G1_walking_skeleton']
        emitter.start_dag(initial_dag=initial_dag, label_suffix=f'A_budget_check / {integ_nodes[0] if integ_nodes else "I_top"} → HG2')

    def _worker(wid: str) -> dict:
        overlay = list(compiled_graph['works'][wid]['overlay_write_scope'])
        w_t0_ns = time.monotonic_ns()
        try:
            res = _execute_work_in_isolated_scratch(
                work_id=wid,
                plan=plan,
                budget=budget,
                frozen_commit=frozen_commit,
                candidate_commit=candidate_commit,
                frozen_files=frozen_files,
                candidate_files=candidate_files,
                overlay_scopes=overlay,
                timeout=timeout,
                artifacts_out=art_out_path,
            )
        finally:
            w_cpu_ms = max(0, (time.monotonic_ns() - w_t0_ns) // 1_000_000)
            with ledger_lock:
                _record_budget_completion_locked(wid, w_cpu_ms, is_work=True)
        if trial_ledger is not None:
            own_changed = [f for f in changed_files if f in set(plan['subagent_tasks'][wid]['write_scope'])]
            with ledger_lock:
                append_trial_record(
                    Path(trial_ledger),
                    epoch=plan['epoch'],
                    work=wid,
                    frozen_commit=frozen_commit,
                    candidate_commit=candidate_commit,
                    dut_sha256=res['dut_sha256'],
                    oracle_tree_sha256=oracle_sha,
                    changed_files=own_changed,
                    result=res['gate']['result'],
                    reasons=res['gate']['reasons'],
                    margins=res['gate']['margins'],
                    metrics=res['measurement']['metrics'],
                    chip_root=root_path,
                )
        return res

    if not status_only and scheduler == 'frontier':
        evi_by_work: dict[str, int] = {}
        if trial_ledger is not None and Path(trial_ledger).exists():
            prior_trials = [
                r for r in load_trial_ledger(Path(trial_ledger), chip_root=root_path)
                if r['epoch'] == plan['epoch']
            ]
            for wid in work_ids:
                w_hist = [r for r in prior_trials if r['work'] == wid]
                if w_hist and w_hist[-1]['result'] == 'Fail':
                    evi_by_work[wid] = 1000

        f_state = init_frontier_state(compiled_graph)
        admitted_at: dict[str, int] = {}
        recorded_inputs_at_dispatch: dict[str, dict] = {}
        in_flight: dict[Future[dict], str] = {}

        with ThreadPoolExecutor(max_workers=int(max_workers)) as pool:
            while not frontier_is_settled(f_state):
                cur_dag = evaluate_chip_dag(
                    nodes=nodes,
                    plan=plan,
                    budget_doc=budget,
                    contract_digests=contract_digests,
                    design_digests=design_digests,
                    oracle_tree_sha256=oracle_sha,
                    skeleton_frozen=g1_effective,
                    l1_passed=g1_effective,
                    work_receipts=active_receipts,
                )
                step = admit_frontier_ready(
                    compiled_graph,
                    f_state,
                    cur_dag,
                    max_workers=int(max_workers),
                    evi_by_work=evi_by_work,
                )
                now_ms = _elapsed_ms()
                for ec_wid in step['early_cutoff']:
                    reused_set.add(ec_wid)
                    crit = bool(compiled_graph['works'][ec_wid]['on_critical_path'])
                    frontier_trace.append({
                        'work': ec_wid,
                        'resolution': 'early_cutoff',
                        'admitted_ms': now_ms,
                        'completed_ms': now_ms,
                        'duration_ms': 0,
                        'on_critical_path': crit,
                        'quarantined_by': [],
                    })
                    if emitter is not None:
                        emitter.mark_work_resolution(
                            ec_wid, resolution='early_cutoff', admitted_ms=now_ms,
                            completed_ms=now_ms, on_critical_path=crit,
                        )
                for q_wid in step['quarantined']:
                    q_roots = list(f_state['quarantined'].get(q_wid, []))
                    quarantined_works[q_wid] = q_roots
                    crit = bool(compiled_graph['works'][q_wid]['on_critical_path'])
                    frontier_trace.append({
                        'work': q_wid,
                        'resolution': 'quarantined',
                        'admitted_ms': now_ms,
                        'completed_ms': now_ms,
                        'duration_ms': 0,
                        'on_critical_path': crit,
                        'quarantined_by': q_roots,
                    })
                    if emitter is not None:
                        emitter.mark_work_resolution(
                            q_wid, resolution='quarantined', admitted_ms=now_ms,
                            completed_ms=now_ms, on_critical_path=crit, quarantined_by=q_roots,
                        )
                for disp_wid in step['dispatch']:
                    with ledger_lock:
                        pre_st = _eval_dag_budget_locked(pending_work=disp_wid, extra_attempts=1)
                        if budget_stopped or pre_st['hard_stop']:
                            budget_stopped = True
                            can_submit = False
                        else:
                            in_flight_start_ns[disp_wid] = time.monotonic_ns()
                            can_submit = True
                    if not can_submit:
                        f_state['running'].discard(disp_wid)
                        _mark_budget_stopped_work(disp_wid)
                        continue
                    disp_ms = _elapsed_ms()
                    admitted_at[disp_wid] = disp_ms
                    recorded_inputs_at_dispatch[disp_wid] = dict(cur_dag['nodes'][disp_wid]['inputs'])
                    if emitter is not None:
                        emitter.mark_work_running(disp_wid, elapsed_ms=disp_ms)
                    in_flight[pool.submit(_worker, disp_wid)] = disp_wid

                if budget_stopped:
                    for rem_wid in sorted(list(f_state['pending']), key=work_ids.index):
                        f_state['pending'].remove(rem_wid)
                        _mark_budget_stopped_work(rem_wid)

                if not in_flight:
                    for rem_wid in list(f_state['pending']):
                        f_state['pending'].remove(rem_wid)
                    break

                done_futs, _ = wait(set(in_flight.keys()), return_when=FIRST_COMPLETED)
                done_pairs = sorted(
                    ((in_flight.pop(f), f) for f in done_futs),
                    key=lambda pair: work_ids.index(pair[0]),
                )
                for done_wid, fut in done_pairs:
                    res = fut.result()
                    done_ms = _elapsed_ms()
                    start_ms = admitted_at.get(done_wid, done_ms)
                    work_results[done_wid] = res
                    passed = res['gate']['result'] == 'Pass'
                    if passed:
                        active_receipts[done_wid] = build_work_receipt(
                            epoch=plan['epoch'],
                            work_id=done_wid,
                            oracle_tree_sha256=oracle_sha,
                            design_sha256=design_digests[done_wid],
                            recorded_inputs=recorded_inputs_at_dispatch[done_wid],
                            measurement=res['measurement'],
                            plan=plan,
                            budget_doc=budget,
                        )
                    else:
                        active_receipts.pop(done_wid, None)
                        failed_works[done_wid] = res
                    q_now = complete_frontier_work(
                        compiled_graph,
                        f_state,
                        done_wid,
                        passed=passed,
                    )
                    crit_done = bool(compiled_graph['works'][done_wid]['on_critical_path'])
                    res_kind = 'executed_pass' if passed else 'executed_fail'
                    frontier_trace.append({
                        'work': done_wid,
                        'resolution': res_kind,
                        'admitted_ms': start_ms,
                        'completed_ms': done_ms,
                        'duration_ms': max(0, done_ms - start_ms),
                        'on_critical_path': crit_done,
                        'quarantined_by': [],
                    })
                    if emitter is not None:
                        emitter.mark_work_resolution(
                            done_wid, resolution=res_kind, admitted_ms=start_ms,
                            completed_ms=done_ms, on_critical_path=crit_done,
                            reasons=None if passed else list(res['gate']['reasons']),
                        )
                    for q_wid in q_now:
                        q_roots = list(f_state['quarantined'].get(q_wid, [done_wid]))
                        quarantined_works[q_wid] = q_roots
                        crit_q = bool(compiled_graph['works'][q_wid]['on_critical_path'])
                        frontier_trace.append({
                            'work': q_wid,
                            'resolution': 'quarantined',
                            'admitted_ms': done_ms,
                            'completed_ms': done_ms,
                            'duration_ms': 0,
                            'on_critical_path': crit_q,
                            'quarantined_by': q_roots,
                        })
                        if emitter is not None:
                            emitter.mark_work_resolution(
                                q_wid, resolution='quarantined', admitted_ms=done_ms,
                                completed_ms=done_ms, on_critical_path=crit_q, quarantined_by=q_roots,
                            )

    elif not status_only:
        for wave in parallel_work_waves(nodes):
            cur_dag = evaluate_chip_dag(
                nodes=nodes,
                plan=plan,
                budget_doc=budget,
                contract_digests=contract_digests,
                design_digests=design_digests,
                oracle_tree_sha256=oracle_sha,
                skeleton_frozen=g1_effective,
                l1_passed=g1_effective,
                work_receipts=active_receipts,
            )
            to_run: list[str] = []
            now_ms = _elapsed_ms()
            for wid in wave:
                nxt = cur_dag['nodes'][wid]['next']
                if nxt == 'keep':
                    reused_set.add(wid)
                    crit = bool(compiled_graph['works'][wid]['on_critical_path'])
                    frontier_trace.append({
                        'work': wid,
                        'resolution': 'early_cutoff',
                        'admitted_ms': now_ms,
                        'completed_ms': now_ms,
                        'duration_ms': 0,
                        'on_critical_path': crit,
                        'quarantined_by': [],
                    })
                    if emitter is not None:
                        emitter.mark_work_resolution(
                            wid, resolution='early_cutoff', admitted_ms=now_ms,
                            completed_ms=now_ms, on_critical_path=crit,
                        )
                elif nxt in ('verify', 'reverify'):
                    to_run.append(wid)
            if not to_run:
                continue

            wave_start_ms = _elapsed_ms()
            with ThreadPoolExecutor(max_workers=min(int(max_workers), len(to_run))) as pool:
                futures: list[tuple[str, Future[dict]]] = []
                for wid in to_run:
                    with ledger_lock:
                        pre_st = _eval_dag_budget_locked(pending_work=wid, extra_attempts=1)
                        if budget_stopped or pre_st['hard_stop']:
                            budget_stopped = True
                            can_submit = False
                        else:
                            in_flight_start_ns[wid] = time.monotonic_ns()
                            can_submit = True
                    if not can_submit:
                        _mark_budget_stopped_work(wid)
                        continue
                    if emitter is not None:
                        emitter.mark_work_running(wid, elapsed_ms=wave_start_ms)
                    futures.append((wid, pool.submit(_worker, wid)))
                wave_outputs = [(wid, fut.result(), _elapsed_ms()) for wid, fut in futures]

            for wid, res, done_ms in wave_outputs:
                work_results[wid] = res
                passed = res['gate']['result'] == 'Pass'
                if passed:
                    active_receipts[wid] = build_work_receipt(
                        epoch=plan['epoch'],
                        work_id=wid,
                        oracle_tree_sha256=oracle_sha,
                        design_sha256=design_digests[wid],
                        recorded_inputs=cur_dag['nodes'][wid]['inputs'],
                        measurement=res['measurement'],
                        plan=plan,
                        budget_doc=budget,
                    )
                else:
                    active_receipts.pop(wid, None)
                    failed_works[wid] = res
                crit_w = bool(compiled_graph['works'][wid]['on_critical_path'])
                res_kind = 'executed_pass' if passed else 'executed_fail'
                frontier_trace.append({
                    'work': wid,
                    'resolution': res_kind,
                    'admitted_ms': wave_start_ms,
                    'completed_ms': done_ms,
                    'duration_ms': max(0, done_ms - wave_start_ms),
                    'on_critical_path': crit_w,
                    'quarantined_by': [],
                })
                if emitter is not None:
                    emitter.mark_work_resolution(
                        wid, resolution=res_kind, admitted_ms=wave_start_ms,
                        completed_ms=done_ms, on_critical_path=crit_w,
                        reasons=None if passed else list(res['gate']['reasons']),
                    )

    executed_works: list[str] = [w for w in work_ids if w in work_results]
    reused_works: list[str] = [w for w in work_ids if w in reused_set]

    # P1-03: Reconstruct validated work_results from reused receipts so hg2-layer0 always has full measurements!
    if not status_only:
        for wid in list(reused_works):
            if wid in work_results:
                continue
            rec_env = active_receipts.get(wid)
            restored = False
            if isinstance(rec_env, dict) and isinstance(rec_env.get('receipt'), dict):
                rec_body = rec_env['receipt']
                meas = rec_body.get('measurement')
                if isinstance(meas, dict):
                    try:
                        gate_eval = evaluate_work_gate(plan, budget, meas)
                        if gate_eval['result'] == 'Pass':
                            w_entry: dict = {
                                'work': wid,
                                'measurement': meas,
                                'measurement_sha256': gate_eval['measurement_sha256'],
                                'gate': gate_eval,
                                'dut_sha256': str(rec_body.get('design_sha256') or design_digests[wid]),
                                'reused': True,
                                'receipt_sha256': str(rec_env.get('receipt_sha256') or ''),
                            }
                            if wid in receipt_archived_artifacts:
                                w_entry['archived_artifacts'] = receipt_archived_artifacts[wid]
                            work_results[wid] = w_entry
                            restored = True
                    except ValueError:
                        restored = False
            if not restored:
                # Receipt lacked usable measurement -> re-execute this Work cleanly (if within budget)!
                active_receipts.pop(wid, None)
                reused_set.discard(wid)
                with ledger_lock:
                    pre_reexec = _eval_dag_budget_locked(pending_work=wid, extra_attempts=1)
                    if budget_stopped or pre_reexec['hard_stop']:
                        budget_stopped = True
                        can_reexec = False
                    else:
                        in_flight_start_ns[wid] = time.monotonic_ns()
                        can_reexec = True
                if not can_reexec:
                    _mark_budget_stopped_work(wid)
                    executed_works = [w for w in work_ids if w in work_results and w not in reused_set]
                    reused_works = [w for w in work_ids if w in reused_set]
                    continue
                res = _worker(wid)
                work_results[wid] = res
                executed_works = [w for w in work_ids if w in work_results and w not in reused_set]
                reused_works = [w for w in work_ids if w in reused_set]
                if res['gate']['result'] == 'Pass':
                    active_receipts[wid] = build_work_receipt(
                        epoch=plan['epoch'],
                        work_id=wid,
                        oracle_tree_sha256=oracle_sha,
                        design_sha256=design_digests[wid],
                        recorded_inputs=initial_dag['nodes'][wid]['inputs'],
                        measurement=res['measurement'],
                        plan=plan,
                        budget_doc=budget,
                    )
                else:
                    failed_works[wid] = res

    final_dag = initial_dag if status_only else evaluate_chip_dag(
        nodes=nodes,
        plan=plan,
        budget_doc=budget,
        contract_digests=contract_digests,
        design_digests=design_digests,
        oracle_tree_sha256=oracle_sha,
        skeleton_frozen=g1_effective,
        l1_passed=g1_effective,
        work_receipts=active_receipts,
        integration_receipts=active_integration_receipts,
    )

    # F-21 / P1-03: Execute or faithfully restore top-level Integration Gate (e.g. I_top) once all upstream Works pass.
    integration_results: dict[str, dict] = {}
    integration_failures: dict[str, list[str]] = {}
    if not status_only and isinstance(plan.get('integration_gate'), dict):
        ig = plan['integration_gate']
        integ_nodes_list = list((plan.get('dag') or {}).get('integration_nodes') or [])
        ig_node = str(ig.get('node') or (integ_nodes_list[0] if integ_nodes_list else 'I_top'))
        ig_state = (final_dag.get('nodes') or {}).get(ig_node)
        if isinstance(ig_state, dict) and ig_state.get('unlocked'):
            restored_ig = False
            if ig_state.get('status') == 'Valid' and ig_node in active_integration_receipts:
                ig_env = active_integration_receipts.get(ig_node)
                if isinstance(ig_env, dict) and isinstance(ig_env.get('receipt'), dict):
                    ig_meas = ig_env['receipt'].get('measurement')
                    if isinstance(ig_meas, dict):
                        try:
                            ig_gate = evaluate_integration_gate(plan, ig_meas)
                            if ig_gate['result'] == 'Pass':
                                ig_entry: dict = {
                                    'node': ig_node,
                                    'measurement': ig_meas,
                                    'measurement_sha256': ig_gate['measurement_sha256'],
                                    'gate': ig_gate,
                                    'reused': True,
                                    'receipt_sha256': str(ig_env.get('receipt_sha256') or ''),
                                }
                                if ig_node in receipt_archived_artifacts:
                                    ig_entry['archived_artifacts'] = receipt_archived_artifacts[ig_node]
                                integration_results[ig_node] = ig_entry
                                restored_ig = True
                        except ValueError:
                            restored_ig = False
                if not restored_ig:
                    active_integration_receipts.pop(ig_node, None)

            if not restored_ig:
                with ledger_lock:
                    pre_ig = _eval_dag_budget_locked(extra_attempts=0)
                    if budget_stopped or pre_ig['hard_stop']:
                        budget_stopped = True
                        can_run_ig = False
                    else:
                        in_flight_start_ns[ig_node] = time.monotonic_ns()
                        can_run_ig = True
                if not can_run_ig:
                    _mark_budget_stopped_work(ig_node)
                else:
                    ig_t0_ns = time.monotonic_ns()
                    try:
                        ig_res = _execute_integration_in_isolated_scratch(
                            node_id=ig_node,
                            plan=plan,
                            frozen_commit=frozen_commit,
                            candidate_commit=candidate_commit,
                            frozen_files=frozen_files,
                            candidate_files=candidate_files,
                            union_scope=union_scope,
                            timeout=timeout,
                            artifacts_out=art_out_path,
                        )
                    finally:
                        ig_cpu_ms = max(0, (time.monotonic_ns() - ig_t0_ns) // 1_000_000)
                        with ledger_lock:
                            _record_budget_completion_locked(ig_node, ig_cpu_ms, is_work=False)
                    integration_results[ig_node] = ig_res
                    if ig_res['gate']['result'] == 'Pass':
                        active_integration_receipts[ig_node] = build_integration_receipt(
                            epoch=plan['epoch'],
                            node_id=ig_node,
                            oracle_tree_sha256=oracle_sha,
                            recorded_inputs=dict(ig_state['inputs']),
                            measurement=ig_res['measurement'],
                            plan=plan,
                        )
                    else:
                        active_integration_receipts.pop(ig_node, None)
                        integration_failures[ig_node] = list(ig_res['gate']['reasons'])
                    final_dag = evaluate_chip_dag(
                        nodes=nodes,
                        plan=plan,
                        budget_doc=budget,
                        contract_digests=contract_digests,
                        design_digests=design_digests,
                        oracle_tree_sha256=oracle_sha,
                        skeleton_frozen=g1_effective,
                        l1_passed=g1_effective,
                        work_receipts=active_receipts,
                        integration_receipts=active_integration_receipts,
                        integration_failures=integration_failures,
                    )

    artifact_manifest_path: str | None = None
    artifact_manifest_sha256: str | None = None
    if art_out_path is not None and not status_only:
        art_nodes: dict[str, dict] = {}
        for wid, wres in sorted(work_results.items()):
            if 'archived_artifacts' in wres:
                art_nodes[wid] = wres['archived_artifacts']
        for nid, ires in sorted(integration_results.items()):
            if 'archived_artifacts' in ires:
                art_nodes[nid] = ires['archived_artifacts']
        manifest_doc = {
            'schema': ARTIFACT_MANIFEST_SCHEMA,
            'frozen_commit': frozen_commit,
            'candidate_commit': candidate_commit,
            'oracle_tree_sha256': oracle_sha,
            'plan_sha256': plan_sha,
            'nodes': art_nodes,
        }
        art_out_path.mkdir(parents=True, exist_ok=True)
        m_path = art_out_path / 'artifact_manifest.json'
        m_path.write_bytes(canonical(manifest_doc) + b'\n')
        artifact_manifest_path = str(m_path)
        artifact_manifest_sha256 = digest(manifest_doc)

    meso_proposals: list[dict] = []
    if meso_propose and failed_works:
        for wid, f_res in sorted(failed_works.items()):
            f_reasons = f_res['gate']['reasons']
            if not f_reasons or not all(r.startswith('budget_exceeded:') for r in f_reasons):
                continue
            usage = dict(f_res['measurement']['budget_usage'])
            candidates_for_w = []
            for donor_id in work_ids:
                if donor_id == wid or donor_id not in active_receipts:
                    continue
                donor_usage = active_receipts[donor_id]['receipt']['budget_usage']
                demand_payload = {
                    **usage,
                    **{f'__donor_measured_{ax}__': int(val) for ax, val in donor_usage.items()},
                }
                prop = propose_chip_meso_transfer(
                    nodes=nodes,
                    plan=plan,
                    budget_doc=budget,
                    dag_status=final_dag,
                    receiver=wid,
                    donor=donor_id,
                    demand_usage=demand_payload,
                )
                candidates_for_w.append(prop)
            if candidates_for_w:
                candidates_for_w.sort(
                    key=lambda p: (
                        0 if p['level'] == 1 else p['level'],
                        -int(p.get('net_regret_reduction_cents', -10**9)),
                        p['pair'][0],
                    )
                )
                meso_proposals.append(candidates_for_w[0])

    if receipts_out is not None:
        out_path = Path(receipts_out)
        require_external(root_path, out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        archived_by_node: dict[str, dict] = {}
        for wid, wres in sorted(work_results.items()):
            if isinstance(wres.get('archived_artifacts'), dict):
                archived_by_node[wid] = wres['archived_artifacts']
        for nid, ires in sorted(integration_results.items()):
            if isinstance(ires.get('archived_artifacts'), dict):
                archived_by_node[nid] = ires['archived_artifacts']
        bundle_out = {
            'schema': RECEIPT_BUNDLE_SCHEMA,
            'epoch': int(plan['epoch']),
            'oracle_tree_sha256': oracle_sha,
            'receipts': active_receipts,
            **({'integration_receipts': active_integration_receipts} if active_integration_receipts else {}),
            **({'archived_artifacts': archived_by_node} if archived_by_node else {}),
        }
        out_path.write_bytes(canonical(bundle_out) + b'\n')

    with ledger_lock:
        if budget_write_p is not None and not status_only:
            _write_budget_accounting(
                root_path, budget_write_p, epoch=plan['epoch'], state=acct_state, prior_epochs=prior_epochs,
            )
        final_budget_status = _eval_dag_budget_locked(extra_attempts=0)

    if emitter is not None:
        emitter.finish_dag(final_dag=final_dag, meso_count=len(meso_proposals))

    out_report = {
        'frozen_commit': frozen_commit,
        'candidate_commit': candidate_commit,
        'freeze_verified': freeze_verified,
        'work_released': freeze_verified,
        'scheduler': scheduler,
        'plan_sha256': plan_sha,
        'oracle_tree_sha256': oracle_sha,
        'changed_files': changed_files,
        'executed_works': executed_works,
        'reused_works': reused_works,
        'quarantined_works': quarantined_works,
        'work_results': work_results,
        'failed_works': {k: v['gate'] for k, v in failed_works.items()},
        'integration_results': integration_results,
        'meso_proposals': meso_proposals,
        'compiled_graph': {
            'compiled_graph_sha256': compiled_graph['compiled_graph_sha256'],
            'critical_path_works': compiled_graph['critical_path_works'],
            'critical_path_ms': compiled_graph['critical_path_ms'],
            'max_parallelism': compiled_graph['max_parallelism'],
        },
        'frontier_trace': frontier_trace,
        'dag_status': final_dag,
        'compute_budget_status': final_budget_status,
    }
    if budget_stopped_works:
        out_report['budget_stopped_works'] = list(budget_stopped_works)
    if artifact_manifest_path is not None:
        out_report['artifact_manifest_path'] = artifact_manifest_path
        out_report['artifact_manifest_sha256'] = artifact_manifest_sha256
    return out_report


def run_chip_pr_ci(root, base_revision, head_revision, merge_revision, *, max_workers=4, timeout=120, scheduler='frontier'):
    """Chip-agnostic PR test-merge verifier for Reusable GitHub Actions CI (`prism-chip-gate.yml`)."""
    root_path = Path(root)
    base_sha = commit_sha(base_revision)
    head_sha = commit_sha(head_revision)
    merge_sha = commit_sha(merge_revision)
    if len({base_sha, head_sha, merge_sha}) != 3:
        raise ValueError('expected distinct base, head, and merge commit SHAs')
    if commit_parents(root_path, merge_sha) != [base_sha, head_sha]:
        raise ValueError('merge commit parents do not match [base, head]')

    base_files = Revision.at(root_path, base_sha).read_head()
    merge_files = Revision.at(root_path, merge_sha).read_head()

    if 'prism.json' in merge_files:
        prism_cfg = parse_json(merge_files['prism.json'])
        if isinstance(prism_cfg, dict) and isinstance(prism_cfg.get('models'), dict):
            independent_reviewer(prism_cfg['models'])

    all_keys = set(base_files) | set(merge_files)
    changed = sorted(k for k in all_keys if base_files.get(k) != merge_files.get(k))
    if not changed:
        raise ValueError('empty PR diff')

    touches_workspace = any(p.startswith('workspace/cells/') for p in changed)
    touches_protected = any(not p.startswith('workspace/cells/') for p in changed)

    if touches_protected and touches_workspace:
        raise ValueError('PR cannot mix governance/verify edits with post-HG1 workspace/cells edits')

    if touches_protected:
        # Pre-HG1 / ECO Governance & Verification Freeze PR: validate DAG/Plan/Budget and run L1 Walking Skeleton!
        nodes = compile_dag(parse_dag(merge_files['governance/dag.yaml']))
        budget = parse_quantities(merge_files['governance/budget.yaml'])
        plan = parse_json(merge_files[PLAN_PATH])
        plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
        l1 = run_l1_oracle(root_path, merge_sha, timeout=timeout)
        passed = len(l1['measurement']['blockers']) == 0
        out_l1 = {
            'schema': 'prism.chip-ci/v1',
            'phase': 'pre_hg1_l1',
            'base_sha': base_sha,
            'head_sha': head_sha,
            'merge_sha': merge_sha,
            'changed_files': changed,
            'plan_sha256': plan_sha,
            'oracle_tree_sha256': l1['oracle_tree_sha256'],
            'result': 'Pass' if passed else 'Fail',
            'l1': l1,
            'can_promote': False,
            'can_tapeout': False,
        }
        canonical(out_l1)
        return out_l1

    # Post-HG1 Work / Multi-Work PR: enforce base_sha frozen verify/ & governance/ and run parallel Work DAG!
    dag_run = run_chip_dag(
        root_path,
        base_sha,
        merge_sha,
        allow_unfrozen_dry_run=True,
        max_workers=max_workers,
        timeout=timeout,
        scheduler=scheduler,
    )
    b_node = (dag_run['dag_status']['nodes'].get('A_budget_check') or {})
    budget_ok = b_node.get('verdict') in (None, 'Pass', 'Pending') and not any(
        str(r).endswith('_over') or '_over:' in str(r) for r in (b_node.get('reasons') or [])
    )
    passed = (len(dag_run['failed_works']) == 0) and budget_ok
    out_work = {
        'schema': 'prism.chip-ci/v1',
        'phase': 'post_hg1_work_dag',
        'base_sha': base_sha,
        'head_sha': head_sha,
        'merge_sha': merge_sha,
        'changed_files': changed,
        'plan_sha256': dag_run['plan_sha256'],
        'oracle_tree_sha256': dag_run['oracle_tree_sha256'],
        'executed_works': dag_run['executed_works'],
        'failed_works': dag_run['failed_works'],
        'meso_proposals': dag_run['meso_proposals'],
        'result': 'Pass' if passed else 'Fail',
        'can_promote': False,
        'can_tapeout': False,
    }
    canonical(out_work)
    return out_work
