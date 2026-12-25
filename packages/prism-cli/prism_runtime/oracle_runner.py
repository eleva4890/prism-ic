"""Isolated chip-agnostic Oracle executor bound strictly to HG1-frozen verify/ trees."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from prism_core.bayesian_loop import evaluate_loop_regret
from prism_core.canonical import commit_sha, digest, hex_digest
from prism_core.dag import compile_dag
from prism_core.plan import PLAN_PATH, validate_plan
from prism_core.work_contract import (
    evaluate_work_gate,
    validate_l1_measurement,
    validate_oracle_path,
)
from . import approval
from .documents import file_hashes, parse_dag, parse_json, parse_quantities
from .git_snapshot import Revision
from .trial_ledger import append_trial_record, load_trial_ledger

ORACLE_PREFIX = 'verify/'
GOVERNANCE_PREFIX = 'governance/'


def oracle_tree_digest(files):
    """Deterministic SHA-256 over all verify/* files in a Git commit."""
    selected = {k: v for k, v in files.items() if k.startswith(ORACLE_PREFIX)}
    if not selected:
        raise ValueError('repository has no verify/ oracle files')
    return digest(file_hashes(selected))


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


def _exec_oracle(scratch, oracle_rel, extra_env, *, timeout):
    oracle_path = scratch / oracle_rel
    cmd = [sys.executable, str(oracle_path)] if oracle_rel.endswith('.py') else ['/bin/bash', str(oracle_path)]
    fake_home = scratch / '.oracle_home'
    fake_home.mkdir(mode=0o700, exist_ok=True)
    env = {
        'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
        'LC_ALL': 'C',
        'HOME': str(fake_home),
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
        detail = proc.stderr.decode('utf-8', errors='replace').strip()[:200]
        raise ValueError(f'oracle exited non-zero ({proc.returncode}): {detail}')
    if not proc.stdout:
        raise ValueError('oracle produced empty output')
    return parse_json(proc.stdout)


def run_l1_oracle(root, revision, *, oracle_cmd='verify/run_l1.py', timeout=120):
    """Execute a chip repo's verify/ L1 Walking Skeleton oracle in an isolated scratch directory."""
    commit = commit_sha(revision)
    validate_oracle_path(oracle_cmd)
    files = Revision.at(root, commit).read_head()
    if oracle_cmd not in files:
        raise ValueError(f'missing L1 oracle in commit: {oracle_cmd}')
    oracle_sha = oracle_tree_digest(files)

    with TemporaryDirectory(prefix='prism-l1-oracle-', dir='/tmp') as td:
        scratch = Path(td)
        _write_tree(scratch, {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, {k: v for k, v in files.items() if k.startswith(ORACLE_PREFIX)}, readonly=True)
        _write_tree(scratch, {k: v for k, v in files.items()
                              if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}, readonly=True)
        measurement = _exec_oracle(
            scratch,
            oracle_cmd,
            {'PRISM_STAGE': 'L1', 'PRISM_COMMIT': commit},
            timeout=timeout,
        )
    meas_sha = validate_l1_measurement(measurement)
    return {
        'commit_sha': commit,
        'oracle_cmd': oracle_cmd,
        'oracle_tree_sha256': oracle_sha,
        'measurement_sha256': meas_sha,
        'measurement': measurement,
    }


def run_work_oracle(
    root,
    frozen_revision,
    candidate_revision,
    work_id,
    *,
    repo_id=None,
    allow_unfrozen_dry_run=False,
    expected_oracle_sha256=None,
    trial_ledger=None,
    timeout=120,
):
    """Execute HG1-frozen verify/ oracle against a write_scope-checked Work candidate."""
    frozen_commit = commit_sha(frozen_revision)
    candidate_commit = commit_sha(candidate_revision)

    freeze_verified = False
    if repo_id is not None:
        if allow_unfrozen_dry_run:
            raise ValueError('cannot combine --repo-id with --dry-run-unfrozen')
        approval.verify_oracle_freeze(root, repo_id, frozen_commit, work_id)
        freeze_verified = True
    elif not allow_unfrozen_dry_run:
        raise ValueError(
            'HG1 Freeze required before Work execution: pass --repo-id for verified Personal HG1 Freeze '
            '(or --dry-run-unfrozen for non-authoritative local diagnostics)'
        )

    frozen_files = Revision.at(root, frozen_commit).read_head()
    candidate_files = Revision.at(root, candidate_commit).read_head()

    nodes = compile_dag(parse_dag(frozen_files['governance/dag.yaml']))
    budget = parse_quantities(frozen_files['governance/budget.yaml'])
    plan = parse_json(frozen_files[PLAN_PATH])
    plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])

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

    scope = plan['subagent_tasks'][work_id]['write_scope']
    changed = verify_write_scope(frozen_files, candidate_files, scope)

    with TemporaryDirectory(prefix='prism-work-oracle-', dir='/tmp') as td:
        scratch = Path(td)
        # Always populate governance/ and verify/ strictly from the HG1-frozen commit!
        _write_tree(scratch, {k: v for k, v in frozen_files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, {k: v for k, v in frozen_files.items() if k.startswith(ORACLE_PREFIX)}, readonly=True)
        # Populate workspace files from frozen base, then overlay ONLY the allowed write_scope from candidate.
        base_ws = {k: v for k, v in frozen_files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}
        cand_scope = {k: candidate_files[k] for k in scope if k in candidate_files}
        _write_tree(scratch, {**base_ws, **cand_scope}, readonly=True)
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
        )

    gate = evaluate_work_gate(plan, budget, measurement)
    if gate['work'] != work_id:
        raise ValueError('oracle returned measurement for a different work_id')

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
        'freeze_verified': freeze_verified,
        'work_released': freeze_verified,
        'plan_sha256': plan_sha,
        'oracle_cmd': oracle_cmd,
        'oracle_tree_sha256': oracle_sha,
        'dut_sha256': dut_sha,
        'changed_files': changed,
        'gate': gate,
        'measurement': measurement,
    }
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
        history = [
            r for r in load_trial_ledger(Path(trial_ledger), chip_root=Path(root))
            if r['work'] == work_id and r['epoch'] == plan['epoch']
        ]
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
            for sib_id, sib_alloc in sorted(budget['allocations'].items()):
                if sib_id == work_id or worst_ax not in sib_alloc:
                    continue
                sib_est = int((est_map.get(sib_id) or {}).get(worst_ax, sib_alloc[worst_ax] // 2))
                siblings.append({
                    'work': sib_id,
                    'allocation': int(sib_alloc[worst_ax]),
                    'estimate': sib_est,
                    'measured_complete': False,
                    'pair_allowed': True,
                    'stale_nodes': 1,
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
                'remaining_usd_cents': max(0, int(cb['hard_cap_usd_cents']) - len(history) * 80),
                'spent_usd_cents': len(history) * 80,
                'attempts_used': len(history),
                'attempts_max': max_att,
            },
            meso_siblings=siblings,
            deficit_amount=deficit_amt,
            fidelity_override='full_pex',
            regret_policy=plan.get('regret_policy'),
        )
    return out
