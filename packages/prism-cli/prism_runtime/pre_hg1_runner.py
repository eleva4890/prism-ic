"""Deterministic Pre-HG1 execution harness for `prism-ralplan` and HG1 PDR Dossier compilation.

Executes inside read-only `/tmp` sandboxes against pinned Git commits:
1. `run_feasibility_oracle`: Runs `verify/run_feasibility.py` (`prism.feasibility-study/v1`) and validates
   physics bounds, PDK probe digests, and >= 15% physical budget reserve.
2. `run_ralplan_evidence_pass`: Executes Feasibility Study (short-circuiting on INFEASIBLE before spending
   any Reviewer tokens), validates `governance/*`, runs L1 Walking Skeleton + Multi-Wave Work DAG dry-run,
   and proves 1-byte `verify/` tamper rejection via `verify_write_scope`.
3. `compile_hg1_pdr_bundle`: Evaluates `G_HG1 -> P_HG1 = T(G_HG1, 'hg1_pdr', H)` SSOT, auto-renders
   deterministic architecture/budget/DAG SVGs, and publishes `hg1_manifest.json`, `evidence_graph.json`,
   `HG1_REVIEW.md`, and standalone `hg1_review.html`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from typing import Any

from prism_core.canonical import canonical, commit_sha, digest
from prism_core.chip_dag import parallel_work_waves
from prism_core.dag import compile_dag
from prism_core.graph_compiler import compile_execution_graph
from prism_core.plan import PLAN_PATH
from prism_core.pre_hg1 import (
    DIMENSION_LABELS,
    DIMENSION_WEIGHTS,
    INTENT_SCHEMA,
    evaluate_interview_ambiguity,
    resolve_reserve_policy,
    synthesize_skipped_intent,
    validate_feasibility_study,
)
from prism_core.work_contract import evaluate_work_gate, validate_l1_measurement, validate_oracle_path

from .documents import file_hashes, parse_dag, parse_json, parse_quantities, publish
from .git_snapshot import Revision, git, require_external
from .progress import ProgressEmitter, emit_hg1_dossier_progress, resolve_default_progress_path
from .toolchain_runner import check_toolchain, has_toolchain_declaration, resolve_oracle_toolchain_env
from .oracle_runner import (
    FIXTURES_PREFIX,
    GOVERNANCE_PREFIX,
    ORACLE_PREFIX,
    _exec_oracle,
    _execute_work_in_isolated_scratch,
    _oracle_runtime_files,
    _write_tree,
    oracle_tree_digest,
    run_chip_dag,
    run_l1_oracle,
    verify_write_scope,
)
from .review_sheet import (
    compile_review_html,
    evaluate_hg1_ssot,
    hg1_pdr_review_md,
    render_budget_breakdown_svg,
    render_dag_topology_svg,
    render_schematic_svg,
)

RALPLAN_EVIDENCE_SCHEMA = 'prism.ralplan-evidence/v1'
HG1_MANIFEST_SCHEMA = 'prism.hg1-manifest/v1'


def compute_pre_hg1_snapshot_sha256(files: dict[str, bytes]) -> str:
    """Compute canonical SHA-256 over all files mounted into the Pre-HG1 feasibility sandbox."""
    has_gov_or_oracle = any(k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)) for k in files)
    if not has_gov_or_oracle:
        raise ValueError('repository has no governance/ or verify/ files')
    return digest(file_hashes(files))


def probe_write_scope_tamper_lock(
    files: dict[str, bytes],
    union_write_scope: list[str],
) -> tuple[bool, str]:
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


def _resolve_oracle_timeout(files: dict[str, bytes], explicit_timeout: int | None) -> int:
    if explicit_timeout is not None:
        return int(explicit_timeout)
    if PLAN_PATH in files:
        plan_doc = parse_json(files[PLAN_PATH])
        if isinstance(plan_doc, dict) and isinstance(plan_doc.get('timeouts'), dict):
            val = plan_doc['timeouts'].get('oracle_sec')
            if type(val) is int and 30 <= val <= 3600:
                return val
    return 120


def probe_l1_oracle_controls(
    files: dict[str, bytes],
    l1_cmd: str,
    commit: str,
    *,
    timeout: int = 120,
) -> dict[str, Any]:
    """Optional frozen positive/negative fixture controls for `verify/run_l1.py` under `verify/fixtures/L1/{good,bad}/`."""
    l1_prefix = f'{FIXTURES_PREFIX}L1/'
    if not any(k.startswith(l1_prefix) for k in files):
        return {'present': False, 'passed': False, 'detail': 'unconfigured'}

    validate_oracle_path(l1_cmd)
    if l1_cmd not in files:
        return {'present': True, 'passed': False, 'detail': f'missing {l1_cmd}'}

    base_gov = {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}
    base_ora = _oracle_runtime_files(files)
    base_ws = {k: v for k, v in files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}

    overlays: dict[str, dict[str, bytes]] = {}
    for variant in ('good', 'bad'):
        vp = f'{l1_prefix}{variant}/'
        ov = {
            rel[len(vp):]: content
            for rel, content in sorted(files.items())
            if rel.startswith(vp) and rel[len(vp):] and not rel.endswith('/')
        }
        if not ov:
            return {'present': True, 'passed': False, 'detail': f'missing frozen {vp} files'}
        for dst in ov:
            if dst.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX)):
                return {'present': True, 'passed': False, 'detail': f'L1 fixture cannot target protected path: {dst}'}
        overlays[variant] = ov

    tc_env = resolve_oracle_toolchain_env(files)
    for variant, expect_clean in (('good', True), ('bad', False)):
        try:
            with TemporaryDirectory(prefix='prism-l1-oracle-', dir='/tmp') as td:
                scratch = Path(td)
                _write_tree(scratch, base_gov, readonly=True)
                _write_tree(scratch, base_ora, readonly=True)
                _write_tree(scratch, {**base_ws, **overlays[variant]}, readonly=True)
                meas = _exec_oracle(
                    scratch,
                    l1_cmd,
                    {'PRISM_STAGE': 'L1', 'PRISM_COMMIT': commit},
                    timeout=timeout,
                    toolchain_env=tc_env,
                )
            validate_l1_measurement(meas)
            clean = len(meas['blockers']) == 0
            if clean != expect_clean:
                return {
                    'present': True,
                    'passed': False,
                    'detail': f'L1 {variant} fixture expected {"no blockers" if expect_clean else "non-empty blockers"}',
                }
        except (ValueError, TimeoutExpired) as exc:
            return {'present': True, 'passed': False, 'detail': f'L1 {variant} fixture error: {exc}'}
    return {'present': True, 'passed': True, 'detail': 'L1 good/bad controls verified'}


def _map_fixture_overlay(
    files: dict[str, bytes],
    work_id: str,
    variant: str,
    write_scope: list[str],
    *,
    prefix: str | None = None,
) -> dict[str, bytes]:
    """Map frozen `verify/fixtures/<WorkID>/{good,bad}/*` (or per-check) strictly onto `write_scope`."""
    eff_prefix = prefix if prefix is not None else f'{FIXTURES_PREFIX}{work_id}/{variant}/'
    scope_set = set(write_scope)
    parents = {str(Path(p).parent).replace('\\', '/') for p in write_scope}
    cell_root = f'workspace/cells/{work_id}'
    single_parent = next(iter(parents)) if len(parents) == 1 else None
    overlay: dict[str, bytes] = {}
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


def _compute_work_control_cache_key(
    wid: str,
    files: dict[str, bytes],
    plan: dict[str, Any],
    compiled_graph: dict[str, Any],
    *,
    check_mode: str,
) -> str:
    """Content hash for per-Work Pre-HG1 control/probe caching (V-20)."""
    up_works = list((compiled_graph['works'][wid].get('bind_upstream_works') or []))
    prefixes = [
        GOVERNANCE_PREFIX,
        f'{FIXTURES_PREFIX}{wid}/',
        f'workspace/cells/{wid}/',
    ] + [f'{FIXTURES_PREFIX}{up}/' for up in up_works]
    oracle_runtime = _oracle_runtime_files(files)
    relevant: dict[str, str] = {}
    for k, v in sorted(oracle_runtime.items()):
        relevant[k] = sha256(v).hexdigest()
    for k, v in sorted(files.items()):
        if any(k.startswith(pref) for pref in prefixes):
            relevant[k] = sha256(v).hexdigest()
    return digest({
        'schema': 'prism.pre-hg1-work-cache-key/v1',
        'work': wid,
        'check_mode': check_mode,
        'gate': plan['atomic_gates'][wid],
        'files': relevant,
    })


def _read_work_cache(cache_dir: Path | None, wid: str, cache_key: str) -> dict[str, Any] | None:
    if cache_dir is None:
        return None
    p = cache_dir / f'{wid}-{cache_key[:24]}.json'
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding='utf-8'))
        if isinstance(doc, dict) and doc.get('cache_key') == cache_key and doc.get('work') == wid:
            return doc
    except (OSError, ValueError):
        return None
    return None


def _write_work_cache(cache_dir: Path | None, wid: str, cache_key: str, entry: dict[str, Any]) -> None:
    if cache_dir is None:
        return
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        p = cache_dir / f'{wid}-{cache_key[:24]}.json'
        tmp = cache_dir / f'.{wid}-{cache_key[:24]}.tmp'
        tmp.write_text(json.dumps({'work': wid, 'cache_key': cache_key, **entry}, sort_keys=True), encoding='utf-8')
        tmp.replace(p)
    except OSError:
        return


def probe_work_oracle_controls(
    files: dict[str, bytes],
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
) -> dict[str, Any]:
    """Verify every Work oracle discriminates frozen positive (`good/`) vs negative (`bad/`) fixtures.

    Supports:
    - Whole-Work controls (`verify/fixtures/<WorkID>/{good,bad}/`)
    - Per-check controls (`verify/fixtures/<WorkID>/checks/<check_id>/{good,bad}/`)
    - Formal downstream `negative_only` controls (V-14): when `pre_hg1_control_mode == "negative_only"`
      on a Work bound to an upstream Work, only `bad/` fixtures are required before HG1 while `good/`
      is explicitly recorded as deferred until post-HG1 implementation.
    - Per-Work content-hash caching (V-20) when `use_cache=True` and `cache_dir` is provided.
    """
    has_work_fixtures = any(
        k.startswith(FIXTURES_PREFIX) and not k.startswith(f'{FIXTURES_PREFIX}L1/')
        for k in files
    )
    if not has_work_fixtures:
        return {'present': False, 'passed': False, 'results': {}, 'failures': [], 'negative_only_works': {}, 'cache_hits': []}

    base_gov = {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}
    base_ora = _oracle_runtime_files(files)
    base_ws = {k: v for k, v in files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))}

    good_overlays: dict[str, dict[str, bytes]] = {}
    bad_overlays: dict[str, dict[str, bytes]] = {}
    check_overlays: dict[str, dict[str, tuple[dict[str, bytes] | None, dict[str, bytes]]]] = {}
    results: dict[str, dict[str, Any]] = {}
    failures: set[str] = set()
    negative_only_works: dict[str, str] = {}
    cache_keys: dict[str, str] = {}
    cache_hits: list[str] = []

    for wid in work_ids:
        gate = plan['atomic_gates'][wid]
        ctrl_mode = str(gate.get('pre_hg1_control_mode') or 'full')
        neg_reason = str(gate.get('pre_hg1_negative_only_reason') or '').strip()
        up_bound = list((compiled_graph['works'][wid].get('bind_upstream_works') or []))
        is_neg_only = ctrl_mode == 'negative_only'
        if is_neg_only:
            if not up_bound or not neg_reason:
                results[wid] = {
                    'mode': 'negative_only',
                    'good': 'Error',
                    'bad': 'Error',
                    'detail': f'{wid}: negative_only requires upstream bind edge and non-empty pre_hg1_negative_only_reason',
                }
                failures.add(wid)
                continue

        ck = _compute_work_control_cache_key(wid, files, plan, compiled_graph, check_mode=check_mode)
        cache_keys[wid] = ck
        if use_cache and cache_dir is not None:
            cached = _read_work_cache(cache_dir, wid, ck)
            if cached and cached.get('control_passed') is True and isinstance(cached.get('control_result'), dict):
                results[wid] = dict(cached['control_result'])
                if is_neg_only:
                    negative_only_works[wid] = neg_reason
                # Still need good_overlays[wid] in case a downstream Work runs uncached!
                scope_c = list(plan['subagent_tasks'][wid]['write_scope'])
                try:
                    g_c = _map_fixture_overlay(files, wid, 'good', scope_c)
                    if g_c:
                        good_overlays[wid] = g_c
                except ValueError:
                    pass
                cache_hits.append(wid)
                continue

        scope = list(plan['subagent_tasks'][wid]['write_scope'])
        whole_prefix_g = f'{FIXTURES_PREFIX}{wid}/good/'
        whole_prefix_b = f'{FIXTURES_PREFIX}{wid}/bad/'
        checks_prefix = f'{FIXTURES_PREFIX}{wid}/checks/'
        has_whole = any(k.startswith((whole_prefix_g, whole_prefix_b)) for k in files)
        has_checks = any(k.startswith(checks_prefix) for k in files)

        if has_whole:
            try:
                good_overlays[wid] = _map_fixture_overlay(files, wid, 'good', scope)
                bad_overlays[wid] = _map_fixture_overlay(files, wid, 'bad', scope)
            except ValueError as exc:
                results[wid] = {'mode': 'whole_work', 'good': 'Error', 'bad': 'Error', 'detail': str(exc)}
                failures.add(wid)
                continue
            if not bad_overlays[wid] or (not is_neg_only and not good_overlays[wid]):
                results[wid] = {
                    'mode': 'negative_only' if is_neg_only else 'whole_work',
                    'good': 'Deferred (negative_only)' if (is_neg_only and not good_overlays[wid]) else ('Missing' if not good_overlays[wid] else 'Present'),
                    'bad': 'Missing' if not bad_overlays[wid] else 'Present',
                    'detail': f'missing frozen verify/fixtures/{wid}/{"bad" if is_neg_only else "good or bad"} files',
                }
                failures.add(wid)
            elif is_neg_only and not good_overlays[wid]:
                negative_only_works[wid] = neg_reason
        elif has_checks:
            req_checks = list(gate.get('required_checks') or [])
            if not req_checks:
                results[wid] = {
                    'mode': 'per_check',
                    'good': 'Error',
                    'bad': 'Error',
                    'detail': f'{wid} has no required_checks declared for per-check fixtures',
                }
                failures.add(wid)
                continue
            per_chk: dict[str, tuple[dict[str, bytes] | None, dict[str, bytes]]] = {}
            missing_chks: list[str] = []
            merged_good: dict[str, bytes] = {}
            any_deferred_good = False
            err_detail = ''
            for chk in req_checks:
                try:
                    g_ov = _map_fixture_overlay(
                        files, wid, 'good', scope, prefix=f'{checks_prefix}{chk}/good/',
                    )
                    b_ov = _map_fixture_overlay(
                        files, wid, 'bad', scope, prefix=f'{checks_prefix}{chk}/bad/',
                    )
                except ValueError as exc:
                    err_detail = str(exc)
                    break
                if not b_ov or (not is_neg_only and not g_ov):
                    missing_chks.append(chk)
                else:
                    if not g_ov:
                        any_deferred_good = True
                        per_chk[chk] = (None, b_ov)
                    else:
                        per_chk[chk] = (g_ov, b_ov)
                        merged_good.update(g_ov)
            if err_detail:
                results[wid] = {'mode': 'per_check', 'good': 'Error', 'bad': 'Error', 'detail': err_detail}
                failures.add(wid)
                continue
            if missing_chks:
                results[wid] = {
                    'mode': 'per_check',
                    'good': 'Missing',
                    'bad': 'Missing',
                    'checks': {c: {'good': 'Missing', 'bad': 'Missing'} for c in missing_chks},
                    'detail': f'missing frozen verify/fixtures/{wid}/checks/<check>/{{{"bad" if is_neg_only else "good,bad"}}} for: {", ".join(missing_chks)}',
                }
                failures.add(wid)
                continue
            check_overlays[wid] = per_chk
            if merged_good:
                good_overlays[wid] = merged_good
            if is_neg_only and any_deferred_good:
                negative_only_works[wid] = neg_reason
        else:
            results[wid] = {
                'mode': 'negative_only' if is_neg_only else 'whole_work',
                'good': 'Deferred (negative_only)' if is_neg_only else 'Missing',
                'bad': 'Missing',
                'detail': f'missing frozen verify/fixtures/{wid}/{{{"bad" if is_neg_only else "good,bad"}}} or checks/<check>/{{{"bad" if is_neg_only else "good,bad"}}} files',
            }
            failures.add(wid)

    # Job tuple: (wid, check_id_or_None, variant, oracle_cmd, up_good, own_ov, expected_res)
    jobs: list[tuple[str, str | None, str, str, dict[str, bytes], dict[str, bytes], str]] = []
    for wid in work_ids:
        if wid in failures or wid in cache_hits:
            continue
        oracle_cmd = plan['atomic_gates'][wid].get('oracle_cmd')
        if not oracle_cmd or oracle_cmd not in files:
            results[wid] = {'good': 'Error', 'bad': 'Error', 'detail': f'missing oracle_cmd for {wid}'}
            failures.add(wid)
            continue
        validate_oracle_path(oracle_cmd)
        up_works = list((compiled_graph['works'][wid].get('bind_upstream_works') or []))
        up_good: dict[str, bytes] = {}
        for up in up_works:
            up_good.update(good_overlays.get(up, {}))
        neg_deferred = wid in negative_only_works
        if wid in check_overlays:
            results[wid] = {
                'mode': 'per_check_negative_only' if neg_deferred else 'per_check',
                'good': 'Deferred (negative_only)' if neg_deferred else 'Pass',
                'bad': 'Fail',
                'checks': {
                    chk: {'good': 'Deferred' if g_ov is None else 'Unrun', 'bad': 'Unrun'}
                    for chk, (g_ov, _) in check_overlays[wid].items()
                },
                'detail': '',
                **({'negative_only': True, 'reason': negative_only_works[wid]} if neg_deferred else {}),
            }
            for chk, (g_chk_ov, b_chk_ov) in check_overlays[wid].items():
                if g_chk_ov is not None:
                    jobs.append((wid, chk, 'good', oracle_cmd, up_good, g_chk_ov, 'Pass'))
                jobs.append((wid, chk, 'bad', oracle_cmd, up_good, b_chk_ov, 'Fail'))
        else:
            results[wid] = {
                'mode': 'negative_only' if neg_deferred else 'whole_work',
                'good': 'Deferred (negative_only)' if neg_deferred else 'Unrun',
                'bad': 'Unrun',
                'detail': '',
                **({'negative_only': True, 'reason': negative_only_works[wid]} if neg_deferred else {}),
            }
            good_ov = good_overlays.get(wid)
            if not neg_deferred and good_ov:
                jobs.append((wid, None, 'good', oracle_cmd, up_good, good_ov, 'Pass'))
            jobs.append((wid, None, 'bad', oracle_cmd, up_good, bad_overlays[wid], 'Fail'))

    tc_env = resolve_oracle_toolchain_env(files)

    def _run_one(
        job: tuple[str, str | None, str, str, dict[str, bytes], dict[str, bytes], str],
    ) -> tuple[str, str | None, str, str, bool, str]:
        wid, check_id, variant, oracle_cmd, up_good, own_ov, expected_res = job
        try:
            # Identical directory prefix, env vars, and fixture-free scratch tree as production!
            with TemporaryDirectory(prefix=f'prism-work-{wid}-', dir='/tmp') as td:
                scratch = Path(td)
                _write_tree(scratch, base_gov, readonly=True)
                _write_tree(scratch, base_ora, readonly=True)
                _write_tree(scratch, {**base_ws, **up_good, **own_ov}, readonly=True)
                meas = _exec_oracle(
                    scratch,
                    oracle_cmd,
                    {
                        'PRISM_STAGE': 'WORK',
                        'PRISM_WORK_ID': wid,
                        'PRISM_FROZEN_COMMIT': commit,
                        'PRISM_CANDIDATE_COMMIT': commit,
                        'PRISM_CHECK_MODE': check_mode,
                    },
                    timeout=timeout,
                    toolchain_env=tc_env,
                )
            gate = evaluate_work_gate(plan, budget, meas)
            if gate['work'] != wid:
                raise ValueError(f'oracle returned measurement for wrong work_id: {gate["work"]}')
            if check_id is not None:
                chk_val = str((meas.get('checks') or {}).get(check_id, 'Missing'))
                ok_chk = (chk_val == 'Pass') if expected_res == 'Pass' else (chk_val != 'Pass')
                if not ok_chk:
                    return (
                        wid,
                        check_id,
                        variant,
                        chk_val,
                        False,
                        f'check {check_id} {variant} fixture expected {expected_res}, got {chk_val}',
                    )
                return wid, check_id, variant, chk_val, True, ''
            if gate['result'] != expected_res:
                msg = f'{variant} fixture expected {expected_res}, got {gate["result"]} ({", ".join(gate["reasons"])})'
                if variant == 'good':
                    missing_ws = [p for p in plan['subagent_tasks'][wid]['write_scope'] if p not in own_ov]
                    if missing_ws:
                        msg += (
                            f' [unoverlaid write_scope files: {", ".join(missing_ws)} — '
                            f'stale workspace files remained in scratch]'
                        )
                return wid, None, variant, gate['result'], False, msg
            return wid, None, variant, gate['result'], True, ''
        except (ValueError, TimeoutExpired) as exc:
            lbl = f'check {check_id} {variant}' if check_id else variant
            return wid, check_id, variant, 'Error', False, f'{lbl} fixture error: {exc}'

    if jobs:
        with ThreadPoolExecutor(max_workers=max(1, min(8, int(max_workers)))) as pool:
            for wid, check_id, variant, outcome, ok_var, detail in pool.map(_run_one, jobs):
                if check_id is not None:
                    results[wid]['checks'][check_id][variant] = outcome
                    if not ok_var:
                        results[wid][variant] = 'Error' if outcome == 'Error' else ('Fail' if variant == 'good' else 'Pass')
                        failures.add(wid)
                        prev = results[wid]['detail']
                        results[wid]['detail'] = f'{prev}; {detail}'.lstrip('; ')
                else:
                    results[wid][variant] = outcome
                    if not ok_var:
                        failures.add(wid)
                        prev = results[wid]['detail']
                        results[wid]['detail'] = f'{prev}; {detail}'.lstrip('; ')

    if cache_dir is not None:
        for wid in work_ids:
            if wid not in failures and wid not in cache_hits and wid in cache_keys and wid in results:
                _write_work_cache(cache_dir, wid, cache_keys[wid], {
                    'control_passed': True,
                    'control_result': results[wid],
                })

    return {
        'present': True,
        'passed': len(failures) == 0,
        'results': results,
        'failures': sorted(failures),
        'negative_only_works': negative_only_works,
        'cache_hits': sorted(cache_hits),
        'cache_keys': cache_keys,
    }


def run_feasibility_oracle(
    root: Path | str,
    revision: str | None = None,
    *,
    oracle_cmd: str = 'verify/run_feasibility.py',
    min_reserve_permille: int | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """Execute `verify/run_feasibility.py` inside a read-only `/tmp` sandbox and validate its physics bounds."""
    root_path = Path(root)
    rev_str = revision or git(root_path, 'rev-parse', 'HEAD').decode().strip()
    commit = commit_sha(rev_str)
    validate_oracle_path(oracle_cmd)
    files = Revision.at(root_path, commit).read_head()
    if oracle_cmd not in files:
        raise ValueError(f'missing feasibility oracle in commit: {oracle_cmd}')
    snap_sha = compute_pre_hg1_snapshot_sha256(files)
    budget = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
    policy = resolve_reserve_policy(budget, min_reserve_permille)
    eff_timeout = _resolve_oracle_timeout(files, timeout)
    tc_env = resolve_oracle_toolchain_env(files)

    with TemporaryDirectory(prefix='prism-feasibility-', dir='/tmp') as td:
        scratch = Path(td)
        _write_tree(scratch, {k: v for k, v in files.items() if k.startswith(GOVERNANCE_PREFIX)}, readonly=True)
        _write_tree(scratch, _oracle_runtime_files(files), readonly=True)
        _write_tree(
            scratch,
            {k: v for k, v in files.items() if not k.startswith((GOVERNANCE_PREFIX, ORACLE_PREFIX))},
            readonly=True,
        )
        report = _exec_oracle(
            scratch,
            oracle_cmd,
            {'PRISM_STAGE': 'FEASIBILITY', 'PRISM_COMMIT': commit},
            timeout=eff_timeout,
            toolchain_env=tc_env,
        )
    ev = validate_feasibility_study(
        report,
        min_reserve_permille=policy['min_reserve_permille'],
        reserve_policy=policy,
    )
    out = {
        'commit_sha': commit,
        'snapshot_sha256': snap_sha,
        'oracle_cmd': oracle_cmd,
        'report_sha256': ev['report_sha256'],
        'min_reserve_permille': policy['min_reserve_permille'],
        'reserve_policy': policy,
        'evaluation': ev,
        'report': report,
    }
    canonical(out)
    return out


def _fmt_pm(permille: int) -> str:
    sign = '-' if permille < 0 else ''
    av = abs(permille)
    return f'{sign}{av // 10}.{av % 10}%'


def build_pre_hg1_blocked_reasons(
    *,
    feas_eval: dict[str, Any],
    feas_report: dict[str, Any],
    l1_blockers: list[str] | None = None,
    controls: dict[str, Any] | None = None,
    failed_works: list[str] | None = None,
    budget_verdict: str = 'Pending',
    budget_reasons: list[str] | None = None,
    budget_node: dict[str, Any] | None = None,
    budget_doc: dict[str, Any] | None = None,
    tamper_ok: bool = True,
) -> list[dict[str, str]]:
    """Build canonical structured `blocked_reasons` shared identically by Pi CLI and Dashboard."""
    reasons: list[dict[str, str]] = []
    if not feas_eval.get('feasible'):
        cx = feas_report.get('counterexample') or {}
        reasons.append({
            'code': 'FEASIBILITY_INFEASIBLE',
            'target': 'Feasibility',
            'node': 'skeleton',
            'actual': str(cx.get('measured_vs_limit') or cx.get('summary') or 'INFEASIBLE')[:120],
            'threshold': '物理成立（FEASIBLE）',
            'next_action': '要求仕様・面積枠・電力枠を再交渉してください',
            'owner': 'human',
        })
    res_viol = list(feas_eval.get('reserve_violations') or [])
    if res_viol:
        parts = [f'{rv["axis"]} {_fmt_pm(int(rv["reserve_permille"]))}' for rv in res_viol]
        req_txt = ', '.join(sorted({_fmt_pm(int(rv['required_permille'])) for rv in res_viol}))
        reasons.append({
            'code': 'RESERVE_BELOW_THRESHOLD',
            'target': ', '.join(rv['axis'] for rv in res_viol)[:64],
            'node': 'budget',
            'actual': '、'.join(parts)[:120],
            'threshold': f'基準 {req_txt}',
            'next_action': '配分を直すか、governance/budget.yaml の reserve_policy に理由と固定構造物を書く',
            'owner': 'human',
        })
    if budget_verdict == 'Fail':
        totals = (budget_doc.get('total') if isinstance(budget_doc, dict) else {}) or {}
        allocs = ((budget_node or {}).get('allocated') if isinstance(budget_node, dict) else {}) or {}
        over_parts: list[str] = []
        for br in (budget_reasons or []):
            if br.startswith('allocation_over:'):
                ax = br.split(':', 1)[1]
                used = (allocs.get(ax) or {}).get('used_ceil')
                cap = totals.get(ax)
                if used is not None and cap is not None:
                    over_parts.append(f'{ax}: {used:,} / {cap:,}')
                else:
                    over_parts.append(ax)
        reasons.append({
            'code': 'BUDGET_ALLOCATION_OVER',
            'target': 'A_budget_check',
            'node': 'budget',
            'actual': (', '.join(over_parts) or ', '.join(budget_reasons or ['Fail']))[:120],
            'threshold': '配分合計 <= 全体上限',
            'next_action': 'governance/budget.yaml の allocations 合計と reserve を上限以内に収める',
            'owner': 'human',
        })
    if l1_blockers:
        l1_head = ', '.join(l1_blockers[:3])
        if len(l1_blockers) > 3:
            l1_head = f'{l1_head} (+{len(l1_blockers) - 3} more)'
        reasons.append({
            'code': 'L1_SKELETON_FAILED',
            'target': 'G1_walking_skeleton',
            'node': 'skeleton',
            'actual': l1_head[:120],
            'threshold': 'blockers = 0',
            'next_action': 'verify/run_l1.py（および任意の verify/fixtures/L1/{good,bad}）を修正して L1 を通過させる',
            'owner': 'ai',
        })
    fw = list(failed_works or [])
    if fw:
        ctrl_present = bool(controls and controls.get('present'))
        head_w = fw[0]
        extra_cnt = len(fw) - 1
        target_lbl = f'{head_w} ほか {extra_cnt} 件' if extra_cnt > 0 else head_w
        if not ctrl_present:
            reasons.append({
                'code': 'WORK_UNIMPLEMENTED_OR_FAILED',
                'target': target_lbl[:64],
                'node': f'work:{head_w}',
                'actual': f'不合格 Work {len(fw)} 件（対照見本なし）',
                'threshold': '全 Work 合格、または good/bad 見本合格',
                'next_action': 'verify/fixtures/<Work>/{good,bad}（または checks/<check>/{good,bad}）に見本を置く',
                'owner': 'ai',
            })
        else:
            reasons.append({
                'code': 'WORK_CONTROLS_FAILED',
                'target': target_lbl[:64],
                'node': f'work:{head_w}',
                'actual': f'対照見本失敗 {len(fw)} 件',
                'threshold': '全 Work の good=Pass / bad=Fail',
                'next_action': 'verify/fixtures/<Work>/{good,bad}（または checks/<check>/{good,bad}）と verify/run_work.py を修正する',
                'owner': 'ai',
            })
    if not tamper_ok:
        reasons.append({
            'code': 'WRITE_SCOPE_LOCK_FAILED',
            'target': 'verify/',
            'node': 'freeze',
            'actual': '改ざん検知失敗',
            'threshold': '1 バイト改変を拒否',
            'next_action': 'governance/plan.json の write_scope が verify/ を含まないことを確認する',
            'owner': 'ai',
        })
    return reasons


def run_ralplan_evidence_pass(
    root: Path | str,
    revision: str | None = None,
    *,
    feasibility_cmd: str = 'verify/run_feasibility.py',
    l1_cmd: str = 'verify/run_l1.py',
    min_reserve_permille: int | None = None,
    max_workers: int = 4,
    timeout: int | None = None,
    output_path: Path | None = None,
    progress_out: Path | None = None,
    check_mode: str = 'full',
    cache_dir: Path | None = None,
    use_cache: bool = False,
) -> dict[str, Any]:
    """Run deterministic Feasibility Study + Walking Skeleton + Write-Scope Tamper Probe for one ralplan iteration."""
    if check_mode not in ('full', 'fast'):
        raise ValueError('check_mode must be full or fast')
    root_path = Path(root)
    rev_str = revision or git(root_path, 'rev-parse', 'HEAD').decode().strip()
    commit = commit_sha(rev_str)
    files = Revision.at(root_path, commit).read_head()
    snap_sha = compute_pre_hg1_snapshot_sha256(files)
    oracle_sha = oracle_tree_digest(files)

    eff_progress = progress_out if progress_out is not None else resolve_default_progress_path(root_path)
    emitter: ProgressEmitter | None = None
    if eff_progress is not None:
        contract_doc = None
        if 'governance/contract.json' in files:
            try:
                contract_doc = parse_json(files['governance/contract.json'])
            except ValueError:
                contract_doc = None
        p_name = (
            str(contract_doc.get('chip_name') or contract_doc.get('project') or '')[:120]
            if isinstance(contract_doc, dict) else ''
        ) or root_path.name or 'prism-chip'
        plan_tmp: dict[str, Any] = {}
        if PLAN_PATH in files:
            try:
                parsed_p = parse_json(files[PLAN_PATH])
                if isinstance(parsed_p, dict):
                    plan_tmp = parsed_p
            except ValueError:
                plan_tmp = {}
        bud_tmp = None
        if 'governance/budget.yaml' in files:
            try:
                bud_tmp = parse_quantities(files['governance/budget.yaml'])
            except ValueError:
                bud_tmp = None
        w_tmp = list(((plan_tmp.get('dag') or {}).get('work_nodes') or ['W_core']))
        emitter = ProgressEmitter(
            eff_progress,
            chip_root=root_path,
            project_name=p_name,
            profile='prism.chip-dag-status/v1',
            commit_sha=commit,
            work_nodes=w_tmp,
            epoch=plan_tmp.get('epoch') if isinstance(plan_tmp.get('epoch'), int) else None,
            freeze_verified=False,
            budget_doc=bud_tmp,
        )
        emitter.update_pre_hg1_stage(
            stage_action='Feasibility Study',
            outcome='RUNNING',
            summary=f'Running {feasibility_cmd} in read-only /tmp sandbox',
            skeleton_status='Pending',
            hg1_state='pre_hg1',
        )

    # Validate governance/contract.json canonical JSON (exact integers, no floats) BEFORE toolchain checks
    # so contract formatting errors are never misclassified as PDK/EDA toolchain anomalies.
    if 'governance/contract.json' in files:
        try:
            parse_json(files['governance/contract.json'])
        except ValueError as exc:
            err_msg = str(exc)
            is_float = 'float' in err_msg.lower()
            next_act = (
                'governance/contract.json の小数値を整数単位（ms/us/ns/uV/uA 等）へ換算してコミットしてください'
                if is_float
                else 'governance/contract.json の JSON 構文とキー制約を修正してコミットしてください'
            )
            contract_reasons = [{
                'code': 'CONTRACT_JSON_INVALID',
                'target': 'governance/contract.json',
                'node': 'skeleton',
                'actual': err_msg[:120],
                'threshold': '正規 JSON（浮動小数不可・整数単位）' if is_float else '正規 JSON オブジェクト',
                'next_action': next_act,
                'owner': 'human',
            }]
            if emitter is not None:
                emitter.update_pre_hg1_stage(
                    stage_action='Contract Validation',
                    outcome='BLOCKED',
                    summary=f'governance/contract.json validation failed: {err_msg[:120]}',
                    skeleton_status='Fail',
                    hg1_state='pre_hg1',
                    blocked_reasons=contract_reasons,
                )
            contract_payload = {
                'schema': RALPLAN_EVIDENCE_SCHEMA,
                'commit_sha': commit,
                'snapshot_sha256': snap_sha,
                'min_reserve_permille': min_reserve_permille or 150,
                'axis_reserves': [],
                'status': 'MECHANICAL_BLOCKED',
                'blocked_reasons': contract_reasons,
                'feasibility_evidence': {},
                'walking_skeleton_evidence': {
                    'snapshot_sha256': snap_sha,
                    'l1_passed': False,
                    'l1_measurement_sha256': '',
                    'l1_blockers': ['contract_json_invalid'],
                    'dag_dry_run_passed': False,
                    'executed_works': [],
                    'failed_works': [],
                    'write_scope_tamper_rejected': False,
                    'tamper_probe_detail': 'governance/contract.json の構文または整数規約エラーのため停止',
                    'oracle_tree_sha256': oracle_sha,
                    'plan_sha256': '',
                },
                'waves': [],
            }
            canonical(contract_payload)
            if output_path is not None:
                require_external(root_path, output_path)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(canonical(contract_payload) + b'\n')
            return contract_payload

    # G-07 / H-09: Verify declared PDK & EDA toolchain BEFORE running Feasibility Study or spending any LLM tokens.
    prism_cfg = parse_json(files['prism.json']) if 'prism.json' in files else None
    is_chip_mode = isinstance(prism_cfg, dict) and prism_cfg.get('mode') == 'chip'
    toolchain_provenance: dict[str, Any] | None = None
    if is_chip_mode and not has_toolchain_declaration(files=files):
        missing_tc_reasons = [{
            'code': 'TOOLCHAIN_DECLARATION_MISSING',
            'target': 'governance/toolchain.json',
            'node': 'skeleton',
            'actual': '未作成',
            'threshold': 'chip モード必須の PDK・EDA ツール宣言',
            'next_action': 'governance/toolchain.json を作成してコミットし、prism toolchain check --root . を通してください',
            'owner': 'human',
        }]
        if emitter is not None:
            emitter.update_pre_hg1_stage(
                stage_action='Toolchain Pre-Check',
                outcome='BLOCKED',
                summary='governance/toolchain.json is required in chip mode before Feasibility Study',
                skeleton_status='Fail',
                hg1_state='pre_hg1',
                blocked_reasons=missing_tc_reasons,
            )
        missing_tc_payload = {
            'schema': RALPLAN_EVIDENCE_SCHEMA,
            'commit_sha': commit,
            'snapshot_sha256': snap_sha,
            'min_reserve_permille': min_reserve_permille or 150,
            'axis_reserves': [],
            'status': 'MECHANICAL_BLOCKED',
            'blocked_reasons': missing_tc_reasons,
            'toolchain_check': {'error': 'missing governance/toolchain.json in chip mode'},
            'feasibility_evidence': {},
            'walking_skeleton_evidence': {
                'snapshot_sha256': snap_sha,
                'l1_passed': False,
                'l1_measurement_sha256': '',
                'l1_blockers': ['toolchain_declaration_missing'],
                'dag_dry_run_passed': False,
                'executed_works': [],
                'failed_works': [],
                'write_scope_tamper_rejected': False,
                'tamper_probe_detail': 'governance/toolchain.json が未作成のため停止',
                'oracle_tree_sha256': oracle_sha,
                'plan_sha256': '',
            },
            'waves': [],
        }
        canonical(missing_tc_payload)
        if output_path is not None:
            require_external(root_path, output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(canonical(missing_tc_payload) + b'\n')
        return missing_tc_payload

    if has_toolchain_declaration(files=files):
        tc_err = ''
        tc_res: dict[str, Any] | None = None
        try:
            tc_res = check_toolchain(root_path, files=files, run_smoke=True)
            if tc_res['ok']:
                toolchain_provenance = tc_res['provenance']
            else:
                tc_err = tc_res['formatted_text']
        except ValueError as exc:
            tc_err = str(exc)
        if tc_res is None or not tc_res['ok']:
            tc_reasons: list[dict[str, str]] = []
            if tc_res is not None:
                if not tc_res['pdk_ok']:
                    tc_reasons.append({
                        'code': 'TOOLCHAIN_MISSING_OR_MISMATCH',
                        'target': f'PDK ({tc_res["pdk"]["id"]})',
                        'node': 'skeleton',
                        'actual': tc_res['pdk']['detail'][:120],
                        'threshold': tc_res['pdk']['required_revision'][:12],
                        'next_action': tc_res['next_command'],
                        'owner': 'human',
                    })
                for t_row in tc_res['tools']:
                    if not t_row['ok']:
                        tc_reasons.append({
                            'code': 'TOOLCHAIN_MISSING_OR_MISMATCH',
                            'target': f'EDA ({t_row["id"]})',
                            'node': 'skeleton',
                            'actual': t_row['detail'][:120],
                            'threshold': str(t_row['required'])[:64],
                            'next_action': tc_res['next_command'],
                            'owner': 'human',
                        })
            if not tc_reasons:
                tc_reasons.append({
                    'code': 'TOOLCHAIN_MISSING_OR_MISMATCH',
                    'target': 'governance/toolchain.json',
                    'node': 'skeleton',
                    'actual': tc_err[:120],
                    'threshold': 'PDK・EDA 宣言と実環境の一致',
                    'next_action': f'prism toolchain plan --root "{root_path}"',
                    'owner': 'human',
                })
            if emitter is not None:
                emitter.update_pre_hg1_stage(
                    stage_action='Toolchain Pre-Check',
                    outcome='BLOCKED',
                    summary='Declared PDK/EDA toolchain check failed before Feasibility Study',
                    skeleton_status='Fail',
                    hg1_state='pre_hg1',
                    blocked_reasons=tc_reasons,
                )
            tc_payload = {
                'schema': RALPLAN_EVIDENCE_SCHEMA,
                'commit_sha': commit,
                'snapshot_sha256': snap_sha,
                'min_reserve_permille': min_reserve_permille or 150,
                'axis_reserves': [],
                'status': 'MECHANICAL_BLOCKED',
                'blocked_reasons': tc_reasons,
                'toolchain_check': {k: v for k, v in tc_res.items() if k != 'pdk_recipe'} if tc_res else {'error': tc_err},
                'feasibility_evidence': {},
                'walking_skeleton_evidence': {
                    'snapshot_sha256': snap_sha,
                    'l1_passed': False,
                    'l1_measurement_sha256': '',
                    'l1_blockers': ['toolchain_check_failed'],
                    'dag_dry_run_passed': False,
                    'executed_works': [],
                    'failed_works': [],
                    'write_scope_tamper_rejected': False,
                    'tamper_probe_detail': 'PDK/EDA ツール未導入または版不一致のため停止',
                    'oracle_tree_sha256': oracle_sha,
                    'plan_sha256': '',
                },
                'waves': [],
            }
            canonical(tc_payload)
            if output_path is not None:
                require_external(root_path, output_path)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(canonical(tc_payload) + b'\n')
            return tc_payload

    try:
        feas = run_feasibility_oracle(
            root_path,
            commit,
            oracle_cmd=feasibility_cmd,
            min_reserve_permille=min_reserve_permille,
            timeout=timeout,
        )
    except Exception as exc:
        if emitter is not None:
            emitter.update_pre_hg1_stage(
                stage_action='Feasibility Study',
                outcome='ERROR',
                summary=f'Feasibility Study error: {exc}',
                skeleton_status='Fail',
                hg1_state='pre_hg1',
                blocked_reasons=[{
                    'code': 'FEASIBILITY_ERROR',
                    'target': feasibility_cmd,
                    'node': 'skeleton',
                    'actual': str(exc)[:120],
                    'threshold': '正常終了',
                    'next_action': 'verify/run_feasibility.py とツール環境を確認してください',
                    'owner': 'ai',
                }],
            )
        raise
    feas_ev = {
        'snapshot_sha256': snap_sha,
        'report_sha256': feas['report_sha256'],
        'report': feas['report'],
    }
    iv_ctx = emitter.interview_context() if emitter is not None else {}
    iv_pm = iv_ctx.get('clarity_permille') if isinstance(iv_ctx.get('clarity_permille'), int) else None
    iv_skip = bool(iv_ctx.get('interview_skipped'))
    iv_sb = str(iv_ctx.get('scored_by') or '')
    min_raw_pm = feas['evaluation'].get('min_raw_reserve_permille', feas['evaluation'].get('min_axis_reserve_permille'))
    req_pm = int(feas.get('min_reserve_permille', 150))

    if not feas['evaluation']['feasible']:
        infeas_reasons = build_pre_hg1_blocked_reasons(
            feas_eval=feas['evaluation'],
            feas_report=feas['report'],
        )
        if emitter is not None:
            emitter.update_pre_hg1_stage(
                stage_action='Feasibility Study',
                outcome='INFEASIBLE',
                summary='Physical feasibility failed; halted before Walking Skeleton',
                skeleton_status='Fail',
                hg1_state='EXPLORATION_BLOCKED',
                blocked_reasons=infeas_reasons,
                pre_hg1_summary={
                    'interview_clarity_pct': (iv_pm // 10) if iv_pm is not None else None,
                    'interview_clarity_permille': iv_pm,
                    'interview_skipped': iv_skip,
                    'interview_scored_by': iv_sb,
                    'feasibility_verdict': 'INFEASIBLE',
                    'ralplan_status': 'ESCALATED_INFEASIBLE',
                    'ralplan_iteration': 0,
                    'ralplan_max_iterations': 5,
                    'skeleton_status': 'SKIPPED',
                    'options_compared': len(feas['report'].get('options_evaluated') or []),
                    'pre_mortem_bound': 0,
                    'pre_mortem_total': 0,
                    'min_reserve_pct': (int(min_raw_pm) // 10) if type(min_raw_pm) is int else None,
                    'min_reserve_permille': int(min_raw_pm) if type(min_raw_pm) is int else None,
                    'required_reserve_permille': req_pm,
                    'freeze_allowed': False,
                },
            )
        skel_skipped = {
            'snapshot_sha256': snap_sha,
            'l1_passed': False,
            'l1_measurement_sha256': '',
            'l1_blockers': ['skipped_due_to_physical_infeasibility'],
            'dag_dry_run_passed': False,
            'executed_works': [],
            'failed_works': [],
            'write_scope_tamper_rejected': False,
            'tamper_probe_detail': '物理成立性未達のため Walking Skeleton 実行前にエスカレーション停止',
            'oracle_tree_sha256': oracle_sha,
            'plan_sha256': '',
        }
        payload = {
            'schema': RALPLAN_EVIDENCE_SCHEMA,
            'commit_sha': commit,
            'snapshot_sha256': snap_sha,
            'min_reserve_permille': feas['min_reserve_permille'],
            'reserve_policy': feas['reserve_policy'],
            'axis_reserves': feas['evaluation']['axis_reserves'],
            'status': 'ESCALATED_INFEASIBLE',
            'blocked_reasons': infeas_reasons,
            'feasibility_evidence': feas_ev,
            'walking_skeleton_evidence': skel_skipped,
            'waves': [],
            'counterexample': feas['report'].get('counterexample'),
        }
        canonical(payload)
        if output_path is not None:
            require_external(root_path, output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(canonical(payload) + b'\n')
        return payload

    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan = parse_json(files[PLAN_PATH])
    models_cfg = None
    if 'prism.json' in files:
        p_doc = parse_json(files['prism.json'])
        if isinstance(p_doc, dict) and isinstance(p_doc.get('models'), dict):
            models_cfg = p_doc['models']
    compiled_graph = compile_execution_graph(nodes, plan, budget, models=models_cfg)
    plan_sha = compiled_graph['plan_sha256']
    waves = compiled_graph['parallel_waves']

    if emitter is not None:
        emitter.update_pre_hg1_stage(
            stage_action='L1 Walking Skeleton',
            outcome='RUNNING',
            summary=f'Feasibility PASS; running {l1_cmd}',
            skeleton_status='Running',
        )

    eff_timeout = _resolve_oracle_timeout(files, timeout)
    l1_res = run_l1_oracle(root_path, commit, oracle_cmd=l1_cmd, timeout=eff_timeout)
    l1_blockers = list(l1_res['measurement']['blockers'])
    l1_ctrl = probe_l1_oracle_controls(files, l1_cmd, commit, timeout=eff_timeout)
    if l1_ctrl['present'] and not l1_ctrl['passed']:
        l1_blockers.append(f'l1_controls_failed:{l1_ctrl["detail"]}')
    l1_ok = len(l1_blockers) == 0

    work_ids = [n.id for n in nodes if n.kind == 'Work']
    controls = probe_work_oracle_controls(
        files,
        plan,
        budget,
        compiled_graph,
        commit,
        work_ids,
        max_workers=max_workers,
        timeout=eff_timeout,
        check_mode=check_mode,
        cache_dir=cache_dir,
        use_cache=use_cache,
    )

    unimplemented_works: list[str] = []
    unimplemented_work_details: dict[str, str] = {}
    if controls['present'] and controls['passed']:
        # Evaluate A_budget_check conservation cleanly without crashing on unimplemented real Works.
        status_res = run_chip_dag(
            root_path,
            commit,
            commit,
            allow_unfrozen_dry_run=True,
            status_only=True,
            timeout=eff_timeout,
        )
        b_node = status_res['dag_status']['nodes'].get('A_budget_check') or {}
        b_verdict = str(b_node.get('verdict') or 'Unverified')
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]

        def _probe_real_work(wid: str) -> tuple[str, bool, str]:
            ck_map = controls.get('cache_keys') or {}
            ck = ck_map.get(wid)
            if use_cache and cache_dir is not None and ck:
                cached = _read_work_cache(cache_dir, wid, ck)
                if cached and 'real_probe_passed' in cached and isinstance(cached.get('real_probe_detail'), str):
                    return wid, bool(cached['real_probe_passed']), str(cached['real_probe_detail'])
            overlay = list(compiled_graph['works'][wid]['overlay_write_scope'])
            try:
                res = _execute_work_in_isolated_scratch(
                    work_id=wid,
                    plan=plan,
                    budget=budget,
                    frozen_commit=commit,
                    candidate_commit=commit,
                    frozen_files=files,
                    candidate_files=files,
                    overlay_scopes=overlay,
                    timeout=eff_timeout,
                )
                if res['gate']['result'] == 'Pass':
                    passed_flag, det = True, 'Pass'
                else:
                    passed_flag, det = False, 'gate_fail: ' + ', '.join(res['gate']['reasons'])
            except TimeoutExpired:
                passed_flag, det = False, f'oracle_timeout ({eff_timeout}s)'
            except ValueError as exc:
                err_line = ' '.join(str(exc).split())
                passed_flag, det = False, f'oracle_error: {err_line[:512]}'
            if cache_dir is not None and ck and wid in (controls.get('results') or {}):
                _write_work_cache(cache_dir, wid, ck, {
                    'control_passed': wid not in (controls.get('failures') or []),
                    'control_result': controls['results'][wid],
                    'real_probe_passed': passed_flag,
                    'real_probe_detail': det,
                })
            return wid, passed_flag, det

        with ThreadPoolExecutor(max_workers=max(1, min(8, int(max_workers)))) as pool:
            for wid, passed_real, detail in pool.map(_probe_real_work, work_ids):
                if not passed_real:
                    unimplemented_works.append(wid)
                    unimplemented_work_details[wid] = detail
        unimplemented_works.sort()
        dag_ok = b_verdict != 'Fail'
        executed_works_ev = list(work_ids)
        failed_works_ev: list[str] = []
    elif controls['present']:
        status_res = run_chip_dag(
            root_path,
            commit,
            commit,
            allow_unfrozen_dry_run=True,
            status_only=True,
            timeout=eff_timeout,
        )
        b_node = status_res['dag_status']['nodes'].get('A_budget_check') or {}
        b_verdict = str(b_node.get('verdict') or 'Unverified')
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]
        dag_ok = False
        executed_works_ev = list(work_ids)
        failed_works_ev = list(controls['failures'])
    else:
        dag_res = run_chip_dag(
            root_path,
            commit,
            commit,
            allow_unfrozen_dry_run=True,
            max_workers=max_workers,
            timeout=eff_timeout,
            progress_emitter=emitter,
        )
        b_node = dag_res['dag_status']['nodes'].get('A_budget_check') or {}
        b_verdict = str(b_node.get('verdict') or 'Unverified')
        b_reasons = [str(r) for r in (b_node.get('reasons') or [])]
        real_failed_works = sorted(dag_res['failed_works'].keys())
        dag_ok = (len(real_failed_works) == 0) and (b_verdict != 'Fail') and bool(dag_res['executed_works'])
        executed_works_ev = list(dag_res['executed_works'])
        failed_works_ev = real_failed_works

    union_scope = sorted({p for wid in work_ids for p in plan['subagent_tasks'][wid]['write_scope']})
    tamper_ok, tamper_detail = probe_write_scope_tamper_lock(files, union_scope)

    skel_ev: dict[str, Any] = {
        'snapshot_sha256': snap_sha,
        'l1_passed': l1_ok,
        'l1_controls_passed': bool(l1_ctrl['present'] and l1_ctrl['passed']),
        'l1_measurement_sha256': l1_res['measurement_sha256'],
        'l1_blockers': l1_blockers,
        'dag_dry_run_passed': dag_ok,
        'executed_works': executed_works_ev,
        'failed_works': failed_works_ev,
        'budget_check_verdict': b_verdict,
        'budget_check_reasons': b_reasons,
        'write_scope_tamper_rejected': tamper_ok,
        'tamper_probe_detail': tamper_detail,
        'oracle_tree_sha256': oracle_sha,
        'plan_sha256': plan_sha,
    }
    if controls['present']:
        skel_ev['oracle_controls_passed'] = bool(controls['passed'])
        skel_ev['unimplemented_works'] = unimplemented_works
        if unimplemented_work_details:
            skel_ev['unimplemented_work_details'] = unimplemented_work_details
        if controls.get('negative_only_works'):
            skel_ev['negative_only_works'] = dict(controls['negative_only_works'])
    if check_mode != 'full':
        skel_ev['check_mode'] = check_mode
        skel_ev['consensus_eligible'] = False
    if controls.get('cache_hits'):
        skel_ev['cache_hits'] = list(controls['cache_hits'])

    all_ready = feas['evaluation']['reserve_ok'] and l1_ok and dag_ok and tamper_ok
    blocked_reasons = build_pre_hg1_blocked_reasons(
        feas_eval=feas['evaluation'],
        feas_report=feas['report'],
        l1_blockers=l1_blockers,
        controls=controls,
        failed_works=failed_works_ev,
        budget_verdict=b_verdict,
        budget_reasons=b_reasons,
        budget_node=b_node,
        budget_doc=budget,
        tamper_ok=tamper_ok,
    )
    payload = {
        'schema': RALPLAN_EVIDENCE_SCHEMA,
        'commit_sha': commit,
        'snapshot_sha256': snap_sha,
        'min_reserve_permille': feas['min_reserve_permille'],
        'reserve_policy': feas['reserve_policy'],
        'axis_reserves': feas['evaluation']['axis_reserves'],
        'budget_check_verdict': b_verdict,
        'budget_check_reasons': b_reasons,
        'status': 'EVIDENCE_READY' if all_ready else 'MECHANICAL_BLOCKED',
        'blocked_reasons': blocked_reasons,
        'feasibility_evidence': feas_ev,
        'walking_skeleton_evidence': skel_ev,
        'waves': waves,
        'compiled_graph_sha256': compiled_graph['compiled_graph_sha256'],
        'critical_path_works': compiled_graph['critical_path_works'],
        'max_parallelism': compiled_graph['max_parallelism'],
    }
    if controls['present']:
        payload['oracle_controls'] = controls
    if l1_ctrl['present']:
        payload['l1_controls'] = l1_ctrl
    if toolchain_provenance is not None:
        payload['toolchain_provenance'] = toolchain_provenance
    canonical(payload)
    if emitter is not None:
        work_states_map: dict[str, str] = {}
        for wid in work_ids:
            if wid in failed_works_ev:
                work_states_map[wid] = 'ControlsFail' if controls['present'] else 'Fail'
            elif controls['present'] and controls['passed']:
                work_states_map[wid] = 'Unimplemented' if wid in unimplemented_works else 'ControlsPass'
            elif wid in executed_works_ev:
                work_states_map[wid] = 'DryRunPass'
            else:
                work_states_map[wid] = 'Unverified'
        emitter.update_pre_hg1_stage(
            stage_action='Ralplan Evidence Complete',
            outcome='PASS' if all_ready else 'BLOCKED',
            summary=f'status={payload["status"]}, l1_ok={l1_ok}, dag_ok={dag_ok}, budget={b_verdict}, tamper_rejected={tamper_ok}',
            skeleton_status='DryRunPass' if (l1_ok and dag_ok and tamper_ok) else 'Fail',
            hg1_state='pre_hg1',
            budget_status=b_verdict,
            budget_node=b_node,
            work_states=work_states_map,
            blocked_reasons=blocked_reasons,
            pre_hg1_summary={
                'interview_clarity_pct': (iv_pm // 10) if iv_pm is not None else None,
                'interview_clarity_permille': iv_pm,
                'interview_skipped': iv_skip,
                'interview_scored_by': iv_sb,
                'feasibility_verdict': str(feas['report'].get('verdict') or 'FEASIBLE'),
                'ralplan_status': payload['status'],
                'ralplan_iteration': 0,
                'ralplan_max_iterations': 5,
                'skeleton_status': 'PASS' if (l1_ok and dag_ok and tamper_ok) else 'FAIL',
                'options_compared': len(feas['report'].get('options_evaluated') or []),
                'pre_mortem_bound': 0,
                'pre_mortem_total': 0,
                'min_reserve_pct': (int(min_raw_pm) // 10) if type(min_raw_pm) is int else None,
                'min_reserve_permille': int(min_raw_pm) if type(min_raw_pm) is int else None,
                'required_reserve_permille': req_pm,
                'freeze_allowed': False,
            },
        )
    if output_path is not None:
        require_external(root_path, output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(canonical(payload) + b'\n')
    return payload


def _auto_block_diagram_spec(
    project: str,
    process_pdk: str,
    waves: list[list[str]],
    integration_nodes: list[str],
) -> dict[str, Any]:
    """Synthesize a clean architectural boundary & domain block diagram when custom SVG is not provided."""
    blocks: list[dict[str, Any]] = [
        {'id': 'io_in', 'label': 'External Pins & Power', 'sub': process_pdk[:24], 'kind': 'power', 'x': 18, 'y': 42, 'w': 142, 'h': 58},
    ]
    wires: list[dict[str, Any]] = []
    eff_waves = waves or [['W_core']]
    prev_ids = ['io_in']
    for w_idx, wave in enumerate(eff_waves):
        bx = 198 + w_idx * 172
        cur_ids: list[str] = []
        for idx, wid in enumerate(wave):
            by = 18 + idx * 66
            low = wid.lower()
            kind = 'digital' if ('dig' in low or 'rtl' in low or 'ctrl_d' in low) else ('power' if ('pwr' in low or 'pass' in low) else 'analog')
            blocks.append({
                'id': wid,
                'label': wid,
                'sub': f'Design Stage {w_idx + 1}',
                'kind': kind,
                'x': bx,
                'y': by,
                'w': 138,
                'h': 50,
            })
            for pid in prev_ids:
                wires.append({'from': pid, 'to': wid, 'style': 'power' if pid == 'io_in' else 'signal'})
            cur_ids.append(wid)
        prev_ids = cur_ids

    integ_x = 198 + len(eff_waves) * 172
    integ_lbl = integration_nodes[0] if integration_nodes else 'Top Signoff'
    blocks.append({
        'id': 'top_out',
        'label': integ_lbl,
        'sub': 'Full-Chip Post-PEX',
        'kind': 'io',
        'x': integ_x,
        'y': 42,
        'w': 144,
        'h': 58,
    })
    for pid in prev_ids:
        wires.append({'from': pid, 'to': 'top_out', 'style': 'feedback'})
    return {
        'title': f'{project} — システム構成・電源／ブロック境界図',
        'blocks': blocks,
        'wires': wires,
    }


def compile_hg1_pdr_bundle(
    *,
    root: Path | str,
    intent_spec: dict[str, Any] | None = None,
    ralplan: dict[str, Any],
    output_dir: Path | None = None,
    revision: str | None = None,
    models: dict[str, str] | None = None,
    prior_guards: dict[str, Any] | None = None,
    bayesian_priors: dict[str, Any] | None = None,
    extra_visuals: dict[str, str] | None = None,
    max_ambiguity_permille: int = 150,
    min_reserve_permille: int | None = None,
    skip_interview: bool = False,
    progress_out: Path | None = None,
) -> dict[str, Any]:
    """Compile SSOT-verified HG1 PDR Manifest, Evidence Graph, Markdown, SVGs, and standalone HTML."""
    root_path = Path(root)
    rev_str = revision or git(root_path, 'rev-parse', 'HEAD').decode().strip()
    commit = commit_sha(rev_str)
    files = Revision.at(root_path, commit).read_head()
    snap_sha = compute_pre_hg1_snapshot_sha256(files)

    plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
    budget = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
    contract = parse_json(files['governance/contract.json']) if 'governance/contract.json' in files else None
    fp_text = files['governance/floorplan.yaml'].decode('utf-8', errors='replace') if 'governance/floorplan.yaml' in files else ''
    if intent_spec is not None and skip_interview:
        raise ValueError('intent_spec and skip_interview=True are mutually exclusive')
    if intent_spec is None:
        if not skip_interview:
            raise ValueError('intent_spec is required unless skip_interview=True is explicitly passed')
        intent_spec = synthesize_skipped_intent(
            project_name=root_path.name or 'prism-chip',
            contract=contract,
            budget=budget,
            floorplan_text=fp_text,
            plan=plan,
        )
    waves: list[list[str]] = []
    nodes_compiled = None
    if 'governance/dag.yaml' in files:
        nodes_compiled = compile_dag(parse_dag(files['governance/dag.yaml']))
        waves = parallel_work_waves(nodes_compiled)

    eff_models = models
    if eff_models is None and 'prism.json' in files:
        prism_cfg = parse_json(files['prism.json'])
        if isinstance(prism_cfg, dict) and isinstance(prism_cfg.get('models'), dict):
            eff_models = prism_cfg['models']

    compiled_graph = None
    if nodes_compiled is not None and plan is not None:
        compiled_graph = compile_execution_graph(nodes_compiled, plan, budget, models=eff_models)

    ssot = evaluate_hg1_ssot(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        models=eff_models,
        expected_snapshot_sha256=snap_sha,
        prior_guards=prior_guards,
        bayesian_priors=bayesian_priors,
        compiled_graph=compiled_graph,
        max_ambiguity_permille=max_ambiguity_permille,
        min_reserve_permille=min_reserve_permille,
        interview_skipped=bool(skip_interview),
    )

    svg_map: dict[str, str] = dict(extra_visuals or {})
    if 'hg1_budget_breakdown.svg' not in svg_map:
        bud_rows = [
            {
                'label': f'{ax}',
                'value': row['estimated_used'],
                'limit': row['total_cap'],
                'unit': row['unit'],
            }
            for ax, row in sorted((ssot.get('budget_envelope') or {}).items())
        ]
        if bud_rows:
            svg_map['hg1_budget_breakdown.svg'] = render_budget_breakdown_svg(
                bud_rows,
                title='物理バジェット配分と予備余白（点線 80% 警戒ライン ／ 最低 15% 余白基準）',
            )
    work_nodes = list(((plan or {}).get('dag') or {}).get('work_nodes') or [])
    integ_nodes = list(((plan or {}).get('dag') or {}).get('integration_nodes') or [])
    if 'hg1_dag_topology.svg' not in svg_map and (waves or work_nodes):
        svg_map['hg1_dag_topology.svg'] = render_dag_topology_svg(
            work_nodes,
            integration_label=integ_nodes[0] if integ_nodes else 'Top Integration',
            work_waves=waves or None,
            title='ブロック別並列設計フローと独立レビュー配置',
        )
    if 'hg1_block_diagram.svg' not in svg_map:
        svg_map['hg1_block_diagram.svg'] = render_schematic_svg(
            _auto_block_diagram_spec(
                intent_spec['project'],
                intent_spec['process_pdk'],
                waves,
                integ_nodes,
            )
        )

    last_iter = ralplan['iterations'][-1]
    manifest = {
        'schema': HG1_MANIFEST_SCHEMA,
        'project': intent_spec['project'],
        'epoch': intent_spec['epoch'],
        'process_pdk': intent_spec['process_pdk'],
        'commit_sha': commit,
        'snapshot_sha256': snap_sha,
        'intent_sha256': ssot['intent_sha256'],
        'ralplan_sha256': ssot['ralplan_sha256'],
        'feasibility_report_sha256': last_iter['feasibility_evidence']['report_sha256'],
        'oracle_tree_sha256': last_iter['walking_skeleton_evidence']['oracle_tree_sha256'],
        'plan_sha256': last_iter['walking_skeleton_evidence']['plan_sha256'],
        'compiled_graph_sha256': compiled_graph['compiled_graph_sha256'] if compiled_graph else '',
        'critical_path_works': compiled_graph['critical_path_works'] if compiled_graph else [],
        'evidence_graph_sha256': ssot['cognitive_view']['graph_sha256'],
        'overall_status': ssot['overall_status'],
        'freeze_allowed': ssot['freeze_allowed'],
        'min_raw_reserve_permille': ssot['min_raw_reserve_permille'],
        'min_axis_reserve_permille': ssot['min_axis_reserve_permille'],
        'min_reserve_permille': ssot['required_min_reserve_permille'],
        'reserve_policy_customized': bool(ssot['reserve_policy'].get('customized')),
        'reserve_policy': ssot['reserve_policy'],
        'axis_reserves': ssot['axis_reserves'],
        'reviewer_model': last_iter['critic_review']['model'],
        'reviewer_verdict': last_iter['critic_review']['verdict'],
        'ralplan_iterations': len(ralplan['iterations']),
        'interview_skipped': bool(ssot.get('interview_skipped')),
        'interview_scored_by': ssot.get('interview_scored_by') or {'role': 'unspecified', 'agent': 'unspecified', 'independent': False},
        'approval_authority': 'external_hg1_hardware_or_trustful_ledger',
        'can_promote': False,
        'can_approve_from_file': False,
    }
    canonical(manifest)

    review_md = hg1_pdr_review_md(ssot, manifest_link='./hg1_manifest.json')
    review_html = compile_review_html(
        f'[HG1] Architecture & Spec Freeze Review · {intent_spec["project"]}',
        review_md,
        svg_map,
        manifest,
        ssot=ssot,
    )

    if output_dir is not None:
        out_path = Path(output_dir)
        require_external(root_path, out_path)
        publish(
            out_path,
            {
                'hg1_manifest.json': canonical(manifest),
                'evidence_graph.json': canonical(ssot['evidence_graph']),
                'HG1_REVIEW.md': review_md.encode('utf-8'),
                'hg1_review.html': review_html.encode('utf-8'),
            },
        )
        vis_files = {k: v.encode('utf-8') for k, v in sorted(svg_map.items()) if v}
        if vis_files:
            publish(out_path / 'visuals', vis_files)

    eff_progress = progress_out if progress_out is not None else resolve_default_progress_path(root_path)
    if eff_progress is not None:
        emit_hg1_dossier_progress(
            eff_progress,
            chip_root=root_path,
            manifest=manifest,
            ssot=ssot,
            review_md=review_md,
            work_nodes=work_nodes,
            work_waves=waves,
            critical_path_works=compiled_graph['critical_path_works'] if compiled_graph else [],
            budget_doc=budget,
            integration_label=f'{integ_nodes[0]} · 統合' if integ_nodes else 'I_top · 統合',
        )

    return {
        'manifest': manifest,
        'manifest_sha256': digest(manifest),
        'ssot': ssot,
        'review_md': review_md,
        'review_html': review_html,
        'visuals': svg_map,
    }


def resolve_default_interview_log_path(chip_root: Path | str) -> Path:
    """Resolve an external `interview_log.jsonl` path outside the chip worktree."""
    prog = resolve_default_progress_path(chip_root)
    if prog is not None:
        return prog.parent / 'interview_log.jsonl'
    slug = Path(chip_root).resolve().name or 'prism-chip'
    return Path('/tmp/prism-interview') / slug / 'interview_log.jsonl'


def build_starter_intent_spec(
    *,
    project: str,
    process_pdk: str,
    summary: str = '',
    epoch: int = 1,
) -> dict[str, Any]:
    """Build an initial starter `prism.intent-spec/v1` ready for turn-by-turn `prism interview`."""
    starter_qs = {
        'process_shuttle_boundary': ['対象シャトル・ダイ/タイル面積枠・パッケージ境界は何ですか？'],
        'power_clock_interface': ['電源ドメイン・入力電圧・クロック・外部ピン／ケルビン接続の条件は？'],
        'hard_must_vs_target_specs': ['絶対に割ってはいけない Hard Spec と最適化目標（Target）の境界は？'],
        'pvt_mc_verification_scope': ['PVT コーナー・温度範囲・Monte Carlo 試行数・Post-PEX 検証範囲は？'],
        'tradeoff_hierarchy': ['面積・電力・性能・マージンの優先順位と AI へ委任する範囲は？'],
        'resource_abort_policy': ['探索予算上限（金額または定額契約＋CPU 時間）と自動停止条件は？'],
    }
    doc: dict[str, Any] = {
        'schema': INTENT_SCHEMA,
        'project': project.strip() or 'prism-chip',
        'epoch': epoch,
        'process_pdk': process_pdk.strip() or 'generic-pdk',
        'summary': summary.strip() or f'{project.strip() or "prism-chip"} mixed-signal IC specification interview',
        'dimensions': {
            k: {
                'clarity_permille': 0,
                'summary': '',
                'open_questions': list(starter_qs[k]),
            }
            for k in DIMENSION_WEIGHTS
        },
        'specifications': [],
        'tradeoff_hierarchy': {
            'non_negotiable': [],
            'acceptable_compromises': [],
            'delegated_to_ai': [],
            'frozen_at_hg1': [],
        },
        'exclusions': [],
        'spend_cap': {'hard_cap_usd_cents': 0, 'max_cpu_minutes': 60, 'billing_mode': 'metered'},
        'decision_provenance': [],
    }
    canonical(doc)
    return doc


def run_interview_turn(
    intent_path: Path,
    *,
    chip_root: Path,
    answer: str | None = None,
    dimension: str | None = None,
    decision_source: str = 'human',
    who: str = 'human',
    clarity_permille: int | None = None,
    evidence_basis: str | None = None,
    keep_question: bool = False,
    log_path: Path | None = None,
    max_ambiguity_permille: int = 150,
    min_dimension_clarity_permille: int = 700,
) -> dict[str, Any]:
    """Execute one deterministic `prism interview` inspection or Q&A update turn with external JSONL logging."""
    if decision_source not in ('human', 'ai_recommended', 'delegated'):
        raise ValueError('decision_source must be human, ai_recommended, or delegated')
    intent = json.loads(intent_path.read_text(encoding='utf-8'))
    before_report = evaluate_interview_ambiguity(
        intent,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        allow_skipped=False,
    )
    eff_log = log_path if log_path is not None else resolve_default_interview_log_path(chip_root)
    if answer is None:
        return {
            **before_report,
            'turn_logged': False,
            'log_path': str(eff_log),
            'decision_provenance_count': len(intent.get('decision_provenance') or []),
        }

    ans_clean = ' '.join(answer.split()).strip()[:300]
    if not ans_clean:
        raise ValueError('interview --answer must be non-empty')

    target_dim = dimension
    if not target_dim:
        nq = before_report.get('next_question')
        target_dim = str(nq['dimension']) if isinstance(nq, dict) and nq.get('dimension') else 'hard_must_vs_target_specs'
    if target_dim not in DIMENSION_WEIGHTS:
        raise ValueError(f'unknown interview dimension: {target_dim!r}')

    dim_entry = intent['dimensions'][target_dim]
    prev_qs = list(dim_entry.get('open_questions') or [])
    answered_q = prev_qs[0] if prev_qs else (
        str((before_report.get('next_question') or {}).get('question') or DIMENSION_LABELS[target_dim])
    )
    prev_summary = str(dim_entry.get('summary') or '').strip()
    merged_summary = f'{prev_summary} / {ans_clean}'.strip(' /') if prev_summary else ans_clean
    dim_entry['summary'] = merged_summary[:300]
    if evidence_basis is not None and evidence_basis.strip():
        dim_entry['evidence_basis'] = ' '.join(evidence_basis.split()).strip()[:240]
    if not keep_question and prev_qs:
        dim_entry['open_questions'] = prev_qs[1:]

    if clarity_permille is not None:
        if type(clarity_permille) is not int or not (0 <= clarity_permille <= 1000):
            raise ValueError('clarity_permille must be an integer in [0, 1000]')
        dim_entry['clarity_permille'] = clarity_permille
    elif not dim_entry['open_questions']:
        dim_entry['clarity_permille'] = max(int(dim_entry.get('clarity_permille') or 0), 850)

    prov_list = list(intent.get('decision_provenance') or [])
    ts_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    prov_list.append({
        'id': f'DEC-{len(prov_list) + 1:02d}',
        'dimension': target_dim,
        'source': decision_source,
        'question': answered_q[:240],
        'answer': ans_clean,
        'ts': ts_utc,
    })
    intent['decision_provenance'] = prov_list

    after_report = evaluate_interview_ambiguity(
        intent,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        allow_skipped=False,
    )
    tmp_intent = intent_path.with_suffix(intent_path.suffix + '.tmp')
    tmp_intent.write_text(json.dumps(intent, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp_intent.replace(intent_path)

    require_external(chip_root, eff_log)
    eff_log.parent.mkdir(parents=True, exist_ok=True)
    log_row = {
        'schema': 'prism.interview-turn/v1',
        'ts': ts_utc,
        'project': after_report['project'],
        'dimension': target_dim,
        'question': answered_q[:240],
        'answer': ans_clean,
        'who': ' '.join(who.split()).strip()[:64] or decision_source,
        'decision_source': decision_source,
        'clarity_before': before_report['dimension_scores'][target_dim]['effective_clarity_permille'],
        'clarity_after': after_report['dimension_scores'][target_dim]['effective_clarity_permille'],
        'ambiguity_before': before_report['ambiguity_permille'],
        'ambiguity_after': after_report['ambiguity_permille'],
        'ready_after': after_report['ready_for_ralplan'],
        'intent_sha256_after': after_report['intent_sha256'],
    }
    with eff_log.open('a', encoding='utf-8') as fh:
        fh.write(canonical(log_row).decode('utf-8') + '\n')

    return {
        **after_report,
        'turn_logged': True,
        'log_path': str(eff_log),
        'decision_provenance_count': len(prov_list),
    }


def format_interview_report_text(report: dict[str, Any]) -> str:
    """Format a human-readable multi-line interview table with self-scored warnings and remaining open questions."""
    if report.get('interview_skipped'):
        return f'INTERVIEW SKIPPED · {report["project"]} · READY_FOR_RALPLAN (essentials verified)'
    clar_pct = report['weighted_clarity_permille'] / 10.0
    amb_pct = report['ambiguity_permille'] / 10.0
    max_amb_pct = report['max_ambiguity_permille'] / 10.0
    st = 'READY_FOR_RALPLAN' if report['ready_for_ralplan'] else 'NEEDS_CLARIFICATION'
    lines = [
        f'INTERVIEW CHECK · {report["project"]} · {st} · ambiguity={amb_pct:.1f}% (limit <= {max_amb_pct:.1f}%, clarity={clar_pct:.1f}%)',
    ]
    if report.get('self_scored_warning'):
        lines.append(
            report.get('self_scored_notice')
            or 'WARNING [SELF-SCORED]: clarity_permille is self-scored (scored_by.independent=false); verify each dimension.'
        )
    dim_scores = report.get('dimension_scores') or {}
    if isinstance(dim_scores, dict) and dim_scores:
        lines.append('  Dimension                    | Wt  | Raw   | Eff   | OpenQ | Status')
        lines.append('  -----------------------------+-----+-------+-------+-------+------------------')
        for dk, row in dim_scores.items():
            raw_p = f'{row["raw_clarity_permille"] / 10.0:5.1f}%'
            eff_p = f'{row["effective_clarity_permille"] / 10.0:5.1f}%'
            wt_p = f'{row["weight_permille"] // 10:2d}%'
            oq_cnt = int(row.get('open_question_count', 0))
            st_d = 'PASS' if row.get('passing') else ('BLOCK:' + ','.join(row.get('clamp_reasons') or ['low_clarity']))
            lines.append(f'  {dk:<28} | {wt_p} | {raw_p} | {eff_p} | {oq_cnt:5d} | {st_d}')
    remaining_qs: list[tuple[str, str]] = []
    for dk, row in (dim_scores.items() if isinstance(dim_scores, dict) else ()):
        for q in (row.get('open_questions') or []):
            remaining_qs.append((dk, str(q)))
    if remaining_qs:
        lines.append(f'REMAINING OPEN QUESTIONS ({len(remaining_qs)}):')
        for dk, q in remaining_qs[:12]:
            lines.append(f'  - [{dk}] {q}')
    nq = report.get('next_question')
    if isinstance(nq, dict):
        lines.append(f'NEXT QUESTION [{nq["dimension"]}]: {nq["question"]}')
        if nq.get('agent_question') and nq.get('structural_reason'):
            lines.append(f'  - Agent question    : {nq["agent_question"]}')
            lines.append(f'  - Structural reason : {nq["structural_reason"]}')
    return '\n'.join(lines)
