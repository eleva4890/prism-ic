"""Oracle controls of the Pre-HG1 evidence pass: does every frozen oracle tell a good fixture from a bad one?

Runs `verify/` oracles against frozen `verify/fixtures/` in read-only `/tmp` sandboxes, caches passing Work controls
by content hash, and proves that a 1-byte change below `verify/` is rejected.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any, Callable, NamedTuple

from prism_core.canonical import digest
from prism_core.work_contract import evaluate_integration_gate, evaluate_work_gate, resolve_top_integration_node, validate_l1_measurement, validate_oracle_path

from .documents import parse_json
from .control_sensitivity import attach_sensitivity_output, check_v2_whole_work_expected, merge_cached_sensitivity, store_work_caches, verify_and_collect_sensitivity, verify_integration_sensitivity
from contextlib import nullcontext
from .oracle_cpu import Charge, Samples, charging, observe
from .pre_hg1_cache_keys import _compute_work_control_cache_key
from .pre_hg1_ledger import compute_runtime_hmac, resolve_runtime_hmac_key
from .oracle_sandbox import (
    FIXTURES_PREFIX,
    GOVERNANCE_PREFIX,
    ORACLE_PREFIX,
    _exec_oracle,
    _oracle_runtime_files,
    _write_tree,
    verify_write_scope,
)
from .toolchain_runner import resolve_oracle_toolchain_env

Files = dict[str, bytes]

def probe_write_scope_tamper_lock(files: Files, union_write_scope: list[str]) -> tuple[bool, str]:
    """Deterministically prove that a 1-byte modification to `verify/` is rejected by `verify_write_scope`."""
    verify_targets = sorted(k for k in files if k.startswith(ORACLE_PREFIX))
    if not verify_targets:
        return False, 'verify/ 配下に保護対象テストベンチが存在しません'
    target = 'verify/run_l1.py' if 'verify/run_l1.py' in verify_targets else verify_targets[0]
    tampered = dict(files)
    tampered[target] = files[target] + b'\n'
    try:
        verify_write_scope(files, tampered, union_write_scope)
    except ValueError as exc:
        if target in str(exc):
            return True, '保護領域への 1 バイト書込シミュレーションが境界違反として即座に遮断済'
        return True, '境界外書込が遮断済'
    return False, 'write_scope ロックがテストベンチ改変を遮断できませんでした'

def exec_in_sandbox(
    files: Files,
    overlay: Files,
    oracle_cmd: str,
    env: dict[str, str],
    *,
    prefix: str,
    timeout: int,
    toolchain_env: Any,
) -> dict[str, Any]:
    """Run one frozen oracle on a fixture-free, read-only copy of the commit with `overlay` on its workspace files."""
    if env.get('PRISM_STAGE') in ('WORK', 'INTEGRATION') and 'governance/plan.json' in files:
        plan = parse_json(files['governance/plan.json'])
        if plan.get('design_contract'):
            from .oracle_sandbox import _run_sandbox_exec
            owner = env.get('PRISM_WORK_ID') or env.get('PRISM_NODE_ID') or env['PRISM_INTEGRATION_ID']
            result, _, _ = _run_sandbox_exec(
                prefix=prefix, owner_label=owner, oracle_cmd=oracle_cmd, frozen_files=files,
                overlay_files=overlay, extra_env=env, timeout=timeout, toolchain_env=toolchain_env,
                art_out_path=None, formal=True)
            return result
    with TemporaryDirectory(prefix=prefix, dir='/tmp') as td:
        scratch = Path(td)
        _write_tree(scratch, {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, _oracle_runtime_files(files), readonly=True)
        workspace = {k: v for k, v in files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}
        _write_tree(scratch, {**workspace, **overlay}, readonly=True)
        return _exec_oracle(scratch, oracle_cmd, env, timeout=timeout, toolchain_env=toolchain_env)

def probe_l1_oracle_controls(files: Files, l1_cmd: str, commit: str, *, timeout: int = 120, check_cpu: Callable[[], None] | None = None) -> dict[str, Any]:
    """Optional frozen positive/negative fixture controls for `verify/run_l1.py` under `verify/fixtures/L1/{good,bad}/`."""
    l1_prefix = f'{FIXTURES_PREFIX}L1/'
    if not any(k.startswith(l1_prefix) for k in files):
        return {'present': False, 'passed': False, 'detail': 'unconfigured'}

    def failed(detail: str) -> dict[str, Any]:
        return {'present': True, 'passed': False, 'detail': detail}

    validate_oracle_path(l1_cmd)
    if l1_cmd not in files:
        return failed(f'missing {l1_cmd}')
    overlays: dict[str, Files] = {}
    for variant in ('good', 'bad'):
        vp = f'{l1_prefix}{variant}/'
        overlay = {
            rel[len(vp):]: content
            for rel, content in sorted(files.items())
            if rel.startswith(vp) and rel[len(vp):] and not rel.endswith('/')
        }
        if not overlay:
            return failed(f'missing frozen {vp} files')
        for dst in overlay:
            if dst.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)):
                return failed(f'L1 fixture cannot target protected path: {dst}')
        overlays[variant] = overlay

    tc_env = resolve_oracle_toolchain_env(files)
    for variant, expect_clean in (('good', True), ('bad', False)):
        if check_cpu:
            check_cpu()
        try:
            meas = exec_in_sandbox(
                files, overlays[variant], l1_cmd, {'PRISM_STAGE': 'L1', 'PRISM_COMMIT': commit},
                prefix='prism-l1-oracle-', timeout=timeout, toolchain_env=tc_env,
            )
            validate_l1_measurement(meas)
            if (len(meas['blockers']) == 0) != expect_clean:
                return failed(f'L1 {variant} fixture expected {"no blockers" if expect_clean else "non-empty blockers"}')
        except (ValueError, TimeoutExpired) as exc:
            return failed(f'L1 {variant} fixture error: {exc}')
    return {'present': True, 'passed': True, 'detail': 'L1 good/bad controls verified'}

def _map_fixture_overlay(
    files: Files,
    work_id: str,
    variant: str,
    write_scope: list[str],
    *,
    prefix: str | None = None,
) -> Files:
    """Map frozen `verify/fixtures/<WorkID>/{good,bad}/*` (or per-check) strictly onto `write_scope`."""
    eff_prefix = prefix if prefix is not None else f'{FIXTURES_PREFIX}{work_id}/{variant}/'
    scope_set = set(write_scope)
    parents = {str(Path(p).parent).replace('\\', '/') for p in write_scope}
    cell_root = f'workspace/cells/{work_id}'
    single_parent = next(iter(parents)) if len(parents) == 1 else None
    overlay: Files = {}
    for rel, content in sorted(files.items()):
        if not rel.startswith(eff_prefix):
            continue
        sub = rel[len(eff_prefix):]
        if not sub or sub.endswith('/'):
            continue
        candidates = [sub, f'{cell_root}/{sub}']
        if single_parent and single_parent not in ('.', cell_root):
            candidates.append(f'{single_parent}/{sub}')
        dst = next((c for c in candidates if c in scope_set), None)
        if dst is None:
            raise ValueError(
                f'fixture {rel} does not map into {work_id} write_scope ({sorted(write_scope)})'
            )
        overlay[dst] = content
    return overlay

def select_spot_check_work(work_ids: list[str], *, seed: str) -> str:
    """Deterministically select 1 Work for H-5 pre-Critic spot re-verification."""
    if not work_ids:
        return ''
    ordered = sorted(work_ids)
    idx = int(sha256(seed.encode('utf-8')).hexdigest()[:8], 16) % len(ordered)
    return ordered[idx]

def _resolve_cache_hmac_key() -> bytes:
    return resolve_runtime_hmac_key()

def _compute_cache_hmac(body: dict[str, Any]) -> str:
    return compute_runtime_hmac(b'prism-work-cache-v3:', body)

def _read_work_cache(cache_dir: Path | None, wid: str, cache_key: str, *, expected_epoch: int | None = None) -> dict[str, Any] | None:
    if cache_dir is None:
        return None
    p = cache_dir / f'{wid}-{cache_key[:24]}.json'
    if not p.is_file() or p.is_symlink():
        return None
    try:
        doc = json.loads(p.read_text(encoding='utf-8'))
        # Require cache key, work ID, and epoch match (E2-29).
        if not isinstance(doc, dict) or doc.get('cache_key') != cache_key or doc.get('work') != wid:
            return None
        if expected_epoch is not None and doc.get('epoch') != int(expected_epoch):
            return None
        entry_hmac = doc.get('entry_hmac_sha256')
        body = {k: v for k, v in doc.items() if k != 'entry_hmac_sha256'}
        if not isinstance(entry_hmac, str) or not hmac.compare_digest(entry_hmac, _compute_cache_hmac(body)):
            return None
        return doc
    except (OSError, ValueError):
        return None

def _cached_control(cache_dir: Path | None, wid: str, key: str, inputs: str, *, expected_epoch: int | None = None, require_sensitivity: bool = False) -> dict[str, Any] | None:
    entry = _read_work_cache(cache_dir, wid, key, expected_epoch=expected_epoch)
    if not (entry and entry.get('input_digest') == inputs and entry.get('control_passed') is True and isinstance(entry.get('control_result'), dict)):
        return None
    if require_sensitivity and not isinstance(entry.get('sensitivity_summary'), list):
        return None
    return entry

def has_cached_probe(entry: dict[str, Any] | None) -> bool:
    return bool(entry and 'real_probe_passed' in entry and isinstance(entry.get('real_probe_detail'), str))

def _write_work_cache(cache_dir: Path | None, wid: str, cache_key: str, entry: dict[str, Any]) -> None:
    if cache_dir is None:
        return
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        p, tmp = cache_dir / f'{wid}-{cache_key[:24]}.json', cache_dir / f'.{wid}-{cache_key[:24]}.tmp.{os.getpid()}'
        body = {'work': wid, 'cache_key': cache_key, **entry}
        tmp.write_text(json.dumps({**body, 'entry_hmac_sha256': _compute_cache_hmac(body)}, sort_keys=True), encoding='utf-8')
        tmp.replace(p)
    except OSError:
        return


class _Job(NamedTuple):
    """One oracle run on one fixture. `check_id` is None for whole-Work fixtures."""

    wid: str
    check_id: str | None
    variant: str
    oracle_cmd: str
    upstream_good: Files
    fixture: Files
    expected: str


class _Outcome(NamedTuple):
    observed: str
    ok: bool
    detail: str
    failed_checks: list[str]


@dataclass
class _Controls:
    """Frozen inputs and accumulated state of one control pass."""

    files: Files
    plan: dict[str, Any]
    budget: dict[str, Any]
    compiled_graph: dict[str, Any]
    commit: str
    timeout: int
    check_mode: str
    diagnostic: tuple[str, str] | None = None
    input_digest: str = ''
    toolchain_env: Any = None
    good: dict[str, Files] = field(default_factory=dict)
    bad: dict[str, Files] = field(default_factory=dict)
    per_check: dict[str, dict[str, tuple[Files | None, Files]]] = field(default_factory=dict)
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    failures: set[str] = field(default_factory=set)
    negative_only: dict[str, str] = field(default_factory=dict)
    cache_keys: dict[str, str] = field(default_factory=dict)
    cache_hits: list[str] = field(default_factory=list)

    def upstream(self, wid: str) -> list[str]:
        return list(self.compiled_graph['works'][wid].get('bind_upstream_works') or [])

    def scope(self, wid: str) -> list[str]:
        return list(self.plan['subagent_tasks'][wid]['write_scope'])

    def fail(self, wid: str, result: dict[str, Any]) -> None:
        self.results[wid] = result
        self.failures.add(wid)

    def add_failure(self, wid: str, detail: str) -> None:
        self.failures.add(wid)
        self.results[wid]['detail'] = f'{self.results[wid]["detail"]}; {detail}'.lstrip('; ')


def _load_fixtures(run: _Controls, wid: str, *, cache_dir: Path | None, use_cache: bool, require_sensitivity: bool = False) -> None:
    """Resolve the fixtures of one Work, or its cached result. Incomplete fixtures fail the Work here."""
    gate = run.plan['atomic_gates'][wid]
    neg_reason = str(gate.get('pre_hg1_negative_only_reason') or '').strip()
    is_neg_only = str(gate.get('pre_hg1_control_mode') or 'full') == 'negative_only'
    if is_neg_only and not neg_reason:
        run.fail(wid, {
            'mode': 'negative_only',
            'good': 'Error',
            'bad': 'Error',
            'detail': f'{wid}: negative_only requires non-empty pre_hg1_negative_only_reason',
        })
        return

    ck = _compute_work_control_cache_key(wid, run.files, run.plan, run.compiled_graph, check_mode=run.check_mode)
    run.cache_keys[wid] = ck
    if use_cache and cache_dir is not None:
        cached = _cached_control(cache_dir, wid, ck, run.input_digest, expected_epoch=int(run.plan.get('epoch', 1)), require_sensitivity=require_sensitivity)
        if cached:
            run.results[wid] = dict(cached['control_result'])
            if is_neg_only:
                run.negative_only[wid] = neg_reason
            # A downstream Work that runs uncached still needs the good fixture of this Work.
            scope = run.scope(wid)
            try:
                good = _map_fixture_overlay(run.files, wid, 'good', scope)
                if good:
                    run.good[wid] = good
            except ValueError:
                pass
            run.cache_hits.append(wid)
            return

    scope = run.scope(wid)
    base = f'{FIXTURES_PREFIX}{wid}/'
    needed = 'bad' if is_neg_only else 'good,bad'
    if any(k.startswith((f'{base}good/', f'{base}bad/')) for k in run.files):
        _load_whole_work_fixtures(run, wid, scope, is_neg_only, neg_reason)
    elif any(k.startswith(f'{base}checks/') for k in run.files):
        _load_per_check_fixtures(run, wid, scope, is_neg_only, neg_reason)
    else:
        run.fail(wid, {
            'mode': 'negative_only' if is_neg_only else 'whole_work',
            'good': 'Deferred (negative_only)' if is_neg_only else 'Missing',
            'bad': 'Missing',
            'detail': f'missing frozen verify/fixtures/{wid}/{{{needed}}} or checks/<check>/{{{needed}}} files',
        })


def _load_whole_work_fixtures(run: _Controls, wid: str, scope: list[str], is_neg_only: bool, neg_reason: str) -> None:
    try:
        run.good[wid] = _map_fixture_overlay(run.files, wid, 'good', scope)
        run.bad[wid] = _map_fixture_overlay(run.files, wid, 'bad', scope)
    except ValueError as exc:
        run.fail(wid, {'mode': 'whole_work', 'good': 'Error', 'bad': 'Error', 'detail': str(exc)})
        return
    good, bad = run.good[wid], run.bad[wid]
    if not bad or (not is_neg_only and not good):
        missing_good = 'Deferred (negative_only)' if is_neg_only else 'Missing'
        run.fail(wid, {
            'mode': 'negative_only' if is_neg_only else 'whole_work',
            'good': 'Present' if good else missing_good,
            'bad': 'Present' if bad else 'Missing',
            'detail': f'missing frozen verify/fixtures/{wid}/{"bad" if is_neg_only else "good or bad"} files',
        })
    elif not good:
        run.negative_only[wid] = neg_reason


def _load_per_check_fixtures(run: _Controls, wid: str, scope: list[str], is_neg_only: bool, neg_reason: str) -> None:
    req_checks = list(run.plan['atomic_gates'][wid].get('required_checks') or [])
    error = {'mode': 'per_check', 'good': 'Error', 'bad': 'Error'}
    if not req_checks:
        run.fail(wid, {**error, 'detail': f'{wid} has no required_checks declared for per-check fixtures'})
        return
    pairs: dict[str, tuple[Files | None, Files]] = {}
    missing: list[str] = []
    merged_good: Files = {}
    if run.diagnostic and run.diagnostic[0] == wid:
        req_checks = [run.diagnostic[1]]
    for chk in req_checks:
        base = f'{FIXTURES_PREFIX}{wid}/checks/{chk}'
        try:
            good = _map_fixture_overlay(run.files, wid, 'good', scope, prefix=f'{base}/good/')
            bad = _map_fixture_overlay(run.files, wid, 'bad', scope, prefix=f'{base}/bad/')
        except ValueError as exc:
            run.fail(wid, {**error, 'detail': str(exc)})
            return
        if not bad or (not is_neg_only and not good):
            missing.append(chk)
        else:
            pairs[chk] = (good or None, bad)
            merged_good.update(good)
    if missing:
        run.fail(wid, {
            'mode': 'per_check',
            'good': 'Missing',
            'bad': 'Missing',
            'checks': {c: {'good': 'Missing', 'bad': 'Missing'} for c in missing},
            'detail': f'missing frozen verify/fixtures/{wid}/checks/<check>/{{{"bad" if is_neg_only else "good,bad"}}} for: {", ".join(missing)}',
        })
        return
    run.per_check[wid] = pairs
    if merged_good:
        run.good[wid] = merged_good
    if any(good is None for good, _ in pairs.values()):
        run.negative_only[wid] = neg_reason


def _queue_jobs(run: _Controls, wid: str) -> list[_Job]:
    """List the oracle runs of one Work with complete fixtures and record its pending result."""
    oracle_cmd = run.plan['atomic_gates'][wid].get('oracle_cmd')
    if not oracle_cmd or oracle_cmd not in run.files:
        run.fail(wid, {'good': 'Error', 'bad': 'Error', 'detail': f'missing oracle_cmd for {wid}'})
        return []
    validate_oracle_path(oracle_cmd)
    upstream_good: Files = {}
    for up in run.upstream(wid):
        upstream_good.update(run.good.get(up, {}))
    deferred = wid in run.negative_only
    deferral = {'negative_only': True, 'reason': run.negative_only[wid]} if deferred else {}
    jobs: list[_Job] = []
    if wid not in run.per_check:
        run.results[wid] = {
            'mode': 'negative_only' if deferred else 'whole_work',
            'good': 'Deferred (negative_only)' if deferred else 'Unrun',
            'bad': 'Unrun',
            'detail': '',
            **deferral,
        }
        good = run.good.get(wid)
        if not deferred and good:
            jobs.append(_Job(wid, None, 'good', oracle_cmd, upstream_good, good, 'Pass'))
        jobs.append(_Job(wid, None, 'bad', oracle_cmd, upstream_good, run.bad[wid], 'Fail'))
        return jobs
    pairs = run.per_check[wid]
    run.results[wid] = {
        'mode': 'per_check_negative_only' if deferred else 'per_check',
        'good': 'Deferred (negative_only)' if deferred else 'Pass',
        'bad': 'Fail',
        'checks': {chk: {'good': 'Deferred' if good is None else 'Unrun', 'bad': 'Unrun'} for chk, (good, _) in pairs.items()},
        'detail': '',
        **deferral,
    }
    for chk, (good, bad) in pairs.items():
        if good is not None:
            jobs.append(_Job(wid, chk, 'good', oracle_cmd, upstream_good, good, 'Pass'))
        jobs.append(_Job(wid, chk, 'bad', oracle_cmd, upstream_good, bad, 'Fail'))
    return jobs


def _trivial_fixture_error(overlay: Files) -> str | None:
    """V-24: an empty or `{}` bad fixture fails every oracle and proves nothing."""
    if not overlay:
        return 'empty fixture overlay'
    for rel, raw in sorted(overlay.items()):
        stripped = raw.strip()
        if not stripped:
            return f'0-byte empty file in bad fixture ({rel})'
        if rel.endswith('.json'):
            try:
                parsed = json.loads(stripped.decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return f'malformed JSON in bad fixture ({rel})'
            if parsed == {} or parsed == []:
                return f'trivial empty JSON ({{}}/[]) in bad fixture ({rel}); must represent a realistic fault'
    return None


def _expected_fail_spec(run: _Controls, wid: str, check_id: str | None) -> tuple[set[str] | None, bool]:
    """Return (expected_fail_checks_or_None, allow_additional_failures) from expected-fail.json or plan.json (V-29)."""
    path = f'{FIXTURES_PREFIX}{wid}/' + (f'checks/{check_id}/' if check_id is not None else '') + 'expected-fail.json'
    if path in run.files:
        try:
            doc = parse_json(run.files[path])
        except ValueError as exc:
            raise ValueError(f'invalid {path}: {exc}') from exc
        if not isinstance(doc, dict):
            raise ValueError(f'{path} must be a JSON object')
        checks = doc.get('expected_fail_checks')
        return (
            {str(x) for x in checks} if isinstance(checks, list) else None,
            bool(doc.get('allow_additional_failures', False)),
        )
    gate = run.plan['atomic_gates'].get(wid)
    declared = gate.get('expected_fail_checks') if isinstance(gate, dict) else None
    if isinstance(declared, dict) and check_id is not None and isinstance(declared.get(check_id), list):
        return {str(x) for x in declared[check_id]}, False
    if isinstance(declared, list) and check_id is None:
        return {str(x) for x in declared}, False
    return None, False


def _judge(run: _Controls, job: _Job, meas: dict[str, Any]) -> _Outcome:
    """Compare one measurement with the result that its fixture must produce."""
    wid, check_id, variant = job.wid, job.check_id, job.variant
    gate = evaluate_work_gate(run.plan, run.budget, meas)
    if gate['work'] != wid:
        raise ValueError(f'oracle returned measurement for wrong work_id: {gate["work"]}')
    checks = meas.get('checks') or {}
    failed = sorted(k for k, v in checks.items() if str(v) != 'Pass')
    if check_id is not None:
        value = str(checks.get(check_id, 'Missing'))
        if value == 'Missing':
            return _Outcome('Mismatch', False, f'{check_id}: wrong detected failure: {failed}', failed)
        if (value == 'Pass') == (job.expected == 'Pass'):
            return _Outcome(value, True, '', failed)
        return _Outcome(value, False, f'check {check_id} {variant} fixture expected {job.expected}, got {value}', failed)
    if gate['result'] != job.expected:
        msg = f'{variant} fixture expected {job.expected}, got {gate["result"]} ({", ".join(gate["reasons"])})'
        stale = [p for p in run.plan['subagent_tasks'][wid]['write_scope'] if p not in job.fixture] if variant == 'good' else []
        if stale:
            msg += f' [unoverlaid write_scope files: {", ".join(stale)} — stale workspace files remained in scratch]'
        return _Outcome(gate['result'], False, msg, failed)
    if variant == 'bad':
        expected, allow_extra = _expected_fail_spec(run, wid, None)
        v2_err = check_v2_whole_work_expected(run.plan, wid, expected)
        if v2_err:
            return _Outcome('Mismatch', False, v2_err, failed)
        missing = sorted(expected - set(failed)) if expected is not None else []
        unexpected = sorted(set(failed) - expected) if expected is not None and not allow_extra else []
        parts = [f'missing expected fails: {missing}'] if missing else []
        parts += [f'unexpected coupled fails: {unexpected}'] if unexpected else []
        if parts:
            return _Outcome('Mismatch', False, f'V-24/V-29 expected-fail mismatch ({"; ".join(parts)})', failed)
    return _Outcome(gate['result'], True, '', failed)


def _run_job(run: _Controls, job: _Job) -> _Outcome:
    if job.variant == 'bad':
        trivial = _trivial_fixture_error(job.fixture)
        if trivial:
            return _Outcome('Invalid', False, f'V-24 rejected: {trivial}', [])
    try:
        # Same directory prefix, environment and fixture-free scratch tree as production Work runs.
        meas = exec_in_sandbox(
            run.files,
            {**job.upstream_good, **job.fixture},
            job.oracle_cmd,
            {
                'PRISM_STAGE': 'WORK',
                'PRISM_WORK_ID': job.wid,
                'PRISM_FROZEN_COMMIT': run.commit,
                'PRISM_CANDIDATE_COMMIT': run.commit,
                'PRISM_CHECK_MODE': run.check_mode,
            },
            prefix=f'prism-work-{job.wid}-', timeout=run.timeout, toolchain_env=run.toolchain_env,
        )
        return _judge(run, job, meas)
    except (ValueError, TimeoutExpired) as exc:
        label = f'check {job.check_id} {job.variant}' if job.check_id else job.variant
        return _Outcome('Error', False, f'{label} fixture error: {exc}', [])


def _record_outcome(run: _Controls, job: _Job, outcome: _Outcome) -> None:
    result, variant = run.results[job.wid], job.variant
    if job.check_id is None:
        result[variant] = outcome.observed
        if variant == 'bad':
            result['bad_failed_checks'] = outcome.failed_checks
    else:
        check = result['checks'][job.check_id]
        check[variant] = outcome.observed
        if variant == 'bad':
            check['failed_checks'] = outcome.failed_checks
        if not outcome.ok:
            result[variant] = 'Error' if outcome.observed == 'Error' else ('Fail' if variant == 'good' else 'Pass')
    if not outcome.ok:
        run.add_failure(job.wid, outcome.detail)


def _check_coupled_failures(run: _Controls, failed: dict[tuple[str, str, str], set[str]]) -> None:
    """V-24 / V-29: a per-check bad fixture may break only its own check and the declared coupled ones."""
    for wid, check_id in sorted((w, c) for w, c, variant in failed if variant == 'bad'):
        if wid in run.failures:
            continue
        newly_failed = failed[wid, check_id, 'bad'] - failed.get((wid, check_id, 'good'), set())
        try:
            expected, allow_extra = _expected_fail_spec(run, wid, check_id)
        except ValueError as exc:
            run.results[wid]['bad'] = 'Error'
            run.add_failure(wid, str(exc))
            continue
        required = expected if expected is not None else {check_id}
        missing = sorted(required - newly_failed)
        if missing:
            run.results[wid]['bad'] = 'Mismatch'
            run.add_failure(wid, f'V-24/V-29 check {check_id} missing new failures {missing}')
        unexpected = sorted(newly_failed - required) if not allow_extra else []
        if unexpected:
            run.results[wid]['bad'] = 'Mismatch'
            run.add_failure(wid, (
                f'V-24/V-29 check {check_id} bad fixture also broke unrelated check(s) {unexpected} '
                f'(declare coupled checks in expected-fail.json if physically linked)'
            ))


def _spot_work(files: Files, work_ids: list[str], use_cache: bool) -> str:
    if not use_cache or len(work_ids) <= 1:
        return ''
    seed = digest({k: sha256(v).hexdigest() for k, v in sorted(files.items())})
    return select_spot_check_work(work_ids, seed=seed)


def _input_digest(files: Files, timeout: int, commit: str) -> str:
    # The sandbox exposes the literal plan, not only its semantic slice. Other
    # Works' isolated fixture directories are not mounted in this sandbox.
    env = resolve_oracle_toolchain_env(files) if 'governance/toolchain.json' in files else None
    return digest({'runtime': (env or {}).get('provenance'), 'commit': commit, 'timeout': timeout, 'files': {
        k: sha256(v).hexdigest() for k, v in files.items() if not k.startswith(FIXTURES_PREFIX)
    }})


def scheduled_costs(
    files: Files, plan: dict[str, Any], compiled_graph: dict[str, Any], work_ids: list[str], *,
    check_mode: str, cache_dir: Path | None, use_cache: bool, timeout: int, commit: str, history: dict[str, Any],
) -> tuple[str, str, dict[str, int | None]]:
    """Price planned calls only. A structural integration node does not launch an oracle."""
    prefixes = tuple(f'{FIXTURES_PREFIX}{w}/' for w in work_ids)
    controls = any(k.startswith(prefixes) for k in files)
    mode = check_mode + ('/controls' if controls else '/dag')
    past = history.get(mode, {})
    costs: dict[str, int | None] = {'other': past.get('other')}
    spot = _spot_work(files, work_ids, use_cache and controls)
    inputs = _input_digest(files, timeout, commit)
    for wid in work_ids:
        if not controls:
            costs['dag_work:' + wid] = past.get('dag_work:' + wid)
            continue
        cached = None
        if use_cache and wid != spot:
            key = _compute_work_control_cache_key(wid, files, plan, compiled_graph, check_mode=check_mode)
            cached = _cached_control(cache_dir, wid, key, inputs)
        if not cached:
            costs['controls:' + wid] = past.get('controls:' + wid)
        if not has_cached_probe(cached):
            costs['probes:' + wid] = past.get('probes:' + wid)
    if isinstance(plan.get('integration_gate'), dict):
        iid = resolve_top_integration_node(plan, require_unambiguous=True)
        if iid and any(k.startswith(f'{FIXTURES_PREFIX}{iid}/') for k in files):
            costs['integration:' + iid] = past.get('integration:' + iid)
        if iid and not controls:
            costs['dag_integration:' + iid] = past.get('dag_integration:' + iid)
    return mode, spot, costs


def probe_work_oracle_controls(
    files: Files,
    plan: dict[str, Any],
    budget: dict[str, Any],
    compiled_graph: dict[str, Any],
    commit: str,
    work_ids: list[str],
    *,
    max_workers: int = 4,
    timeout: int = 120,
    check_mode: str = 'full',
    cache_dir: Path | None = None,
    use_cache: bool = False,
    check_cpu: Callable[[], None] | None = None,
    cpu_samples: Samples | None = None,
    progress_emitter: Any = None,
    diagnostic_check: str | None = None,
    include_sensitivity: bool = False,
) -> dict[str, Any]:
    """Check whole-Work/per-check fixtures, including downstream negative_only and sampled cache hits."""
    work_prefixes = tuple(f'{FIXTURES_PREFIX}{wid}/' for wid in work_ids)
    if not any(k.startswith(work_prefixes) for k in files):
        return {'present': False, 'passed': False, 'results': {}, 'failures': [], 'negative_only_works': {}, 'cache_hits': []}

    run = _Controls(files, plan, budget, compiled_graph, commit, timeout, check_mode)
    if diagnostic_check is not None:
        if len(work_ids) != 1 or cache_dir is not None or use_cache:
            raise ValueError('isolated Work diagnostic requires one Work and no cache')
        target = work_ids[0]
        if diagnostic_check not in plan['atomic_gates'][target]['required_checks']:
            raise ValueError('unknown diagnostic check')
        run.diagnostic = target, diagnostic_check
        for upstream in run.upstream(target):
            _load_fixtures(run, upstream, cache_dir=None, use_cache=False)
    run.input_digest = _input_digest(files, timeout, commit)
    spot_wid = _spot_work(files, work_ids, use_cache)
    for wid in work_ids:
        _load_fixtures(run, wid, cache_dir=cache_dir, use_cache=(use_cache and wid != spot_wid), require_sensitivity=include_sensitivity)
    # Invalidate a previous success before a forced or sampled measurement, even on interruption.
    if cache_dir is not None:
        for wid, key in run.cache_keys.items():
            if wid not in run.cache_hits and _read_work_cache(cache_dir, wid, key):
                (cache_dir / f'{wid}-{key[:24]}.json').unlink(missing_ok=True)
    jobs: list[_Job] = []
    for wid in work_ids:
        if wid not in run.failures and wid not in run.cache_hits:
            jobs.extend(_queue_jobs(run, wid))
    run.toolchain_env = resolve_oracle_toolchain_env(files)

    total_jobs = len(jobs)
    unique_runs = 0
    sensitivity: list[dict[str, Any]] = []
    if jobs:
        # C-4 (K-26/K-28): Deduplicate identical (work, oracle_cmd, upstream_good, fixture, check_mode) runs.
        sig_to_rep: dict[str, _Job] = {}
        job_sigs: list[str] = []
        for job in jobs:
            sig = digest({
                'wid': job.wid,
                'oracle_cmd': job.oracle_cmd,
                'check_mode': run.check_mode,
                'upstream_good': {k: sha256(v).hexdigest() for k, v in sorted(job.upstream_good.items())},
                'fixture': {k: sha256(v).hexdigest() for k, v in sorted(job.fixture.items())},
            })
            job_sigs.append(sig)
            if sig not in sig_to_rep:
                sig_to_rep[sig] = job

        def _exec_raw(job: _Job) -> tuple[dict[str, Any] | None, str | None]:
            if check_cpu:
                check_cpu()
            if job.variant == 'bad':
                trivial = _trivial_fixture_error(job.fixture)
                if trivial:
                    return None, f'V-24 rejected: {trivial}'
            try:
                meas = exec_in_sandbox(
                    run.files,
                    {**job.upstream_good, **job.fixture},
                    job.oracle_cmd,
                    {
                        'PRISM_STAGE': 'WORK',
                        'PRISM_WORK_ID': job.wid,
                        'PRISM_FROZEN_COMMIT': run.commit,
                        'PRISM_CANDIDATE_COMMIT': run.commit,
                        'PRISM_CHECK_MODE': run.check_mode,
                    },
                    prefix=f'prism-work-{job.wid}-', timeout=run.timeout, toolchain_env=run.toolchain_env,
                )
                return meas, None
            except (ValueError, TimeoutExpired) as exc:
                return None, str(exc)

        rep_items = list(sig_to_rep.items())
        unique_runs = len(rep_items)
        meas_by_sig: dict[str, tuple[dict[str, Any] | None, str | None]] = {}
        # K-56: Track per-Work completion in real time while keeping final aggregation deterministic.
        work_needed_sigs: dict[str, set[str]] = {}
        for job, sig in zip(jobs, job_sigs):
            work_needed_sigs.setdefault(job.wid, set()).add(sig)
        live_states: dict[str, str] = {}
        for wid in work_ids:
            if wid in run.failures:
                live_states[wid] = 'ControlsFail'
            elif wid in run.cache_hits:
                live_states[wid] = 'ControlsPass'
            elif wid in work_needed_sigs:
                live_states[wid] = 'Running'
            else:
                live_states[wid] = 'Unverified'
        done_works: set[str] = {w for w, s in live_states.items() if s in ('ControlsPass', 'ControlsFail')}
        start_mono = monotonic()
        if progress_emitter is not None:
            progress_emitter.update_pre_hg1_stage(
                stage_action='Work Oracle Controls',
                outcome='RUNNING',
                summary=f'Work controls {len(done_works)}/{len(work_ids)} completed (0s)',
                skeleton_status='Running',
                work_states=dict(live_states),
            )

        def timed_control(job: _Job) -> tuple[dict[str, Any] | None, str | None]:
            key = 'controls:' + job.wid
            with observe(cpu_samples, key):
                isolation = charging(Charge(isolated=True)) if diagnostic_check is not None else nullcontext()
                with isolation:
                    result = _exec_raw(job)
                if result[1] is not None and cpu_samples is not None:
                    cpu_samples[key].append(None)
                return result

        with ThreadPoolExecutor(max_workers=max(1, min(8, int(max_workers)))) as pool:
            from contextvars import copy_context
            fut_to_sig = {pool.submit(copy_context().run, timed_control, rep): sig for sig, rep in rep_items}
            for fut in as_completed(fut_to_sig):
                sig = fut_to_sig[fut]
                meas_by_sig[sig] = fut.result()
                if progress_emitter is not None:
                    newly_done: list[str] = []
                    for wid, needed in work_needed_sigs.items():
                        if wid not in done_works and needed.issubset(meas_by_sig.keys()):
                            done_works.add(wid)
                            # RB-01: Evaluate real _judge() verdicts on each completed job before reporting ControlsPass/Fail.
                            work_ok = True
                            for job, jsig in zip(jobs, job_sigs):
                                if job.wid != wid:
                                    continue
                                m_doc, e_txt = meas_by_sig[jsig]
                                if e_txt is not None or m_doc is None:
                                    work_ok = False
                                    break
                                try:
                                    if not _judge(run, job, m_doc).ok:
                                        work_ok = False
                                        break
                                except ValueError:
                                    work_ok = False
                                    break
                            live_states[wid] = 'ControlsPass' if work_ok else 'ControlsFail'
                            newly_done.append(wid)
                    if newly_done:
                        elapsed = int(monotonic() - start_mono)
                        progress_emitter.update_pre_hg1_stage(
                            stage_action='Work Oracle Controls',
                            outcome='RUNNING',
                            summary=(
                                f'Work controls {len(done_works)}/{len(work_ids)} completed '
                                f'({", ".join(sorted(newly_done))}, {elapsed}s)'
                            ),
                            skeleton_status='Running',
                            work_states=dict(live_states),
                        )

        failed: dict[tuple[str, str, str], set[str]] = {}
        for job, sig in zip(jobs, job_sigs):
            meas, err_txt = meas_by_sig[sig]
            if err_txt is not None:
                if err_txt.startswith('V-24 rejected:'):
                    outcome = _Outcome('Invalid', False, err_txt, [])
                else:
                    label = f'check {job.check_id} {job.variant}' if job.check_id else job.variant
                    outcome = _Outcome('Error', False, f'{label} fixture error: {err_txt}', [])
            else:
                assert meas is not None
                try:
                    outcome = _judge(run, job, meas)
                except ValueError as exc:
                    label = f'check {job.check_id} {job.variant}' if job.check_id else job.variant
                    outcome = _Outcome('Error', False, f'{label} fixture error: {exc}', [])
            if job.check_id is not None:
                failed[job.wid, job.check_id, job.variant] = set(outcome.failed_checks)
            _record_outcome(run, job, outcome)
        _check_coupled_failures(run, failed)
        sensitivity = verify_and_collect_sensitivity(run, jobs, failed, _expected_fail_spec, meas_by_sig=meas_by_sig, job_sigs=job_sigs)
    merge_cached_sensitivity(sensitivity, run, cache_dir, _read_work_cache)
    store_work_caches(cache_dir, work_ids, run, sensitivity, _write_work_cache, include_sensitivity=include_sensitivity)
    out: dict[str, Any] = {
        'present': True, 'passed': len(run.failures) == 0, 'results': run.results,
        'failures': sorted(run.failures), 'negative_only_works': run.negative_only,
        'cache_hits': sorted(run.cache_hits), 'cache_keys': run.cache_keys,
        **({'spot_checked_work': spot_wid} if spot_wid else {}),
        'execution_stats': {
            'total_jobs': total_jobs, 'unique_oracle_runs': unique_runs,
            'deduplicated_runs': max(0, total_jobs - unique_runs),
            'cache_hits': len(run.cache_hits), 'estimated_max_sec': unique_runs * run.timeout,
        },
    }
    return attach_sensitivity_output(out, sensitivity, include_sensitivity=include_sensitivity, plan=plan, tested_nodes=set(work_ids))


def probe_integration_oracle_controls(
    files: Files,
    plan: dict[str, Any],
    commit: str,
    *,
    timeout: int = 120,
    check_mode: str = 'full',
    check_cpu: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Verify frozen `integration_gate` oracle discriminates `verify/fixtures/<TopIntegrationID>/{good,bad}/` (A-1 / K-11)."""
    ig = plan.get('integration_gate')
    if not isinstance(ig, dict):
        return {
            'configured': False,
            'present': False,
            'passed': False,
            'node': '',
            'mode': 'unconfigured',
            'detail': 'integration_gate not configured in governance/plan.json',
        }
    iid = resolve_top_integration_node(plan, require_unambiguous=True) or ''
    if not iid:
        return {
            'configured': True,
            'present': False,
            'passed': False,
            'node': '',
            'mode': 'ambiguous_node',
            'detail': 'integration_gate.node is ambiguous or missing from DAG integration_nodes',
        }
    ctrl_mode = str(ig.get('pre_hg1_control_mode') or 'full')
    is_neg_only = ctrl_mode == 'negative_only'
    neg_reason = str(ig.get('pre_hg1_negative_only_reason') or '').strip()
    base_prefix = f'{FIXTURES_PREFIX}{iid}/'
    has_any = any(k.startswith(base_prefix) for k in files)
    if not has_any:
        return {
            'configured': True,
            'present': False,
            'passed': False,
            'node': iid,
            'mode': 'negative_only' if is_neg_only else 'missing_fixtures',
            'negative_only': is_neg_only,
            'detail': f'missing frozen verify/fixtures/{iid}/{{{("bad" if is_neg_only else "good,bad")}}} files',
            **(
                {'positive_unverified_notice': 'トップ統合の合格実測は未実施（negative_only）', 'reason': neg_reason}
                if is_neg_only else {}
            ),
        }

    def _fail(detail: str, *, good: str = 'Error', bad: str = 'Error') -> dict[str, Any]:
        return {
            'configured': True,
            'present': True,
            'passed': False,
            'node': iid,
            'mode': 'negative_only' if is_neg_only else 'whole_integration',
            'negative_only': is_neg_only,
            'good': good,
            'bad': bad,
            'detail': detail,
            **(
                {'positive_unverified_notice': 'トップ統合の合格実測は未実施（negative_only）', 'reason': neg_reason}
                if is_neg_only else {}
            ),
        }

    oracle_cmd = str(ig.get('oracle_cmd') or '')
    if not oracle_cmd or oracle_cmd not in files:
        return _fail(f'missing integration oracle_cmd: {oracle_cmd!r}')
    validate_oracle_path(oracle_cmd)

    overlays: dict[str, Files] = {}
    variants = ('bad',) if is_neg_only else ('good', 'bad')
    for variant in variants:
        vp = f'{base_prefix}{variant}/'
        overlay = {
            rel[len(vp):]: content
            for rel, content in sorted(files.items())
            if rel.startswith(vp) and rel[len(vp):] and not rel.endswith('/')
        }
        if not overlay:
            return _fail(
                f'missing frozen {vp} files',
                good='Deferred (negative_only)' if is_neg_only else ('Present' if variant == 'bad' else 'Missing'),
                bad='Missing' if variant == 'bad' else 'Unrun',
            )
        for dst in overlay:
            if dst.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)):
                return _fail(f'integration fixture cannot target protected path: {dst}')
        if variant == 'bad':
            trivial = _trivial_fixture_error(overlay)
            if trivial:
                return _fail(f'V-24 rejected integration bad fixture: {trivial}', good='Unrun', bad='Invalid')
        overlays[variant] = overlay

    tc_env = resolve_oracle_toolchain_env(files)
    observed: dict[str, str] = {
        'good': 'Deferred (negative_only)' if is_neg_only else 'Unrun',
        'bad': 'Unrun',
    }
    meas_by_variant: dict[str, dict[str, Any]] = {}
    for variant in variants:
        if check_cpu:
            check_cpu()
        expected = 'Pass' if variant == 'good' else 'Fail'
        try:
            meas = exec_in_sandbox(
                files,
                overlays[variant],
                oracle_cmd,
                {
                    'PRISM_STAGE': 'INTEGRATION',
                    'PRISM_INTEGRATION_ID': iid,
                    'PRISM_FROZEN_COMMIT': commit,
                    'PRISM_CANDIDATE_COMMIT': commit,
                    'PRISM_CHECK_MODE': check_mode,
                },
                prefix=f'prism-integ-{iid}-',
                timeout=timeout,
                toolchain_env=tc_env,
            )
            gate = evaluate_integration_gate(plan, meas)
            observed[variant] = str(gate['result'])
            meas_by_variant[variant] = meas
            if gate['result'] != expected:
                reasons = ', '.join(str(r) for r in (gate.get('reasons') or []))
                return _fail(
                    f'integration {iid} {variant} fixture expected {expected}, got {gate["result"]} ({reasons})',
                    good=observed['good'],
                    bad=observed['bad'],
                )
        except (ValueError, TimeoutExpired) as exc:
            observed[variant] = 'Error'
            return _fail(
                f'integration {iid} {variant} fixture error: {exc}',
                good=observed['good'],
                bad=observed['bad'],
            )
    sens_err = verify_integration_sensitivity(files, plan, iid, overlays.get('good'), overlays['bad'], sorted(k for k, v in (meas_by_variant.get('bad', {}).get('checks') or {}).items() if str(v) != 'Pass'), meas_by_variant=meas_by_variant)
    if sens_err:
        return _fail(sens_err, good=observed['good'], bad='Mismatch')

    return {
        'configured': True,
        'present': True,
        'passed': True,
        'node': iid,
        'mode': 'negative_only' if is_neg_only else 'whole_integration',
        'negative_only': is_neg_only,
        'good': observed['good'],
        'bad': observed['bad'],
        'detail': (
            f'integration {iid} negative_only control verified (positive deferred: {neg_reason})'
            if is_neg_only
            else f'integration {iid} good/bad controls verified'
        ),
        **(
            {'positive_unverified_notice': 'トップ統合の合格実測は未実施（negative_only）', 'reason': neg_reason}
            if is_neg_only else {}
        ),
    }
