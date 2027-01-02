"""Causal stimulus-to-failure verification and hash-bound sensitivity summaries for oracle controls (PRISM v6 PR 1)."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

from prism_core.canonical import digest

from .documents import parse_json

Files = dict[str, bytes]
FIXTURES_PREFIX = 'verify/fixtures/'


def is_v2_contract(plan: dict[str, Any]) -> bool:
    dc = plan.get('design_contract')
    return isinstance(dc, dict) and dc.get('schema') == 'prism.design-contract/v2'


def _load_json_strict(raw: bytes) -> Any | None:
    """Parse JSON rejecting duplicate object keys; return None if invalid."""
    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f'duplicate JSON key: {k}')
            obj[k] = v
        return obj

    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=_no_dups)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None


def _changed_json_keys(good_raw: bytes, bad_raw: bytes) -> list[str] | None:
    """Return sorted leaf key paths differing between two JSON objects/arrays (strict types, no dup keys)."""
    g_obj = _load_json_strict(good_raw)
    b_obj = _load_json_strict(bad_raw)
    if g_obj is None or b_obj is None:
        return None
    if not isinstance(g_obj, (dict, list)) or not isinstance(b_obj, (dict, list)):
        return None
    keys: set[str] = set()

    def _walk(a: Any, b: Any, prefix: str) -> None:
        if type(a) is not type(b):
            keys.add(prefix or '<root>')
            return
        if isinstance(a, dict):
            for k in set(a) | set(b):
                sub = f'{prefix}.{k}' if prefix else str(k)
                if k not in a or k not in b:
                    keys.add(sub)
                else:
                    _walk(a[k], b[k], sub)
        elif isinstance(a, list):
            if len(a) != len(b):
                keys.add(prefix or '<root>')
                return
            for idx, (av, bv) in enumerate(zip(a, b)):
                sub = f'{prefix}[{idx}]' if prefix else f'[{idx}]'
                _walk(av, bv, sub)
        elif a != b:
            keys.add(prefix or '<root>')

    _walk(g_obj, b_obj, '')
    return sorted(keys)


def fixture_stimulus_diff(
    good_overlay: Files | None,
    bad_overlay: Files,
    *,
    has_good_baseline: bool | None = None,
) -> dict[str, Any]:
    """Build deterministic semantic stimulus diff between good/baseline and bad control overlays."""
    good_map = good_overlay or {}
    all_paths = sorted(set(good_map) | set(bad_overlay))
    changed_files: list[str] = []
    changed_json: dict[str, list[str]] = {}
    preview_lines: list[str] = []
    for rel in all_paths:
        g_raw = good_map.get(rel)
        b_raw = bad_overlay.get(rel)
        if g_raw == b_raw:
            continue
        if g_raw is None:
            changed_files.append(rel)
            preview_lines.append(f'+{rel} ({len(b_raw or b"")} B)')
        elif b_raw is None:
            changed_files.append(rel)
            preview_lines.append(f'-{rel} ({len(g_raw)} B)')
        else:
            jkeys = _changed_json_keys(g_raw, b_raw) if rel.endswith('.json') else None
            if jkeys is not None:
                if not jkeys:
                    # Formatting/whitespace-only JSON change is NOT a real fault stimulus.
                    continue
                changed_files.append(rel)
                changed_json[rel] = jkeys
                preview_lines.append(f'~{rel}: keys={",".join(jkeys[:16])}')
            else:
                changed_files.append(rel)
                preview_lines.append(f'~{rel} ({len(g_raw)}->{len(b_raw)} B)')
    return {
        'has_good_baseline': (good_overlay is not None) if has_good_baseline is None else has_good_baseline,
        'changed_files': changed_files,
        'changed_json_keys': changed_json,
        'diff_preview': '\n'.join(preview_lines)[:1024],
        'good_sha256': digest({k: sha256(v).hexdigest() for k, v in sorted(good_map.items())}) if good_overlay is not None else '',
        'bad_sha256': digest({k: sha256(v).hexdigest() for k, v in sorted(bad_overlay.items())}),
    }


def read_fault_spec(files: Files, wid: str, check_id: str | None) -> tuple[list[str] | None, dict[str, list[str]] | None]:
    """Read optional declared fault_files and fault_keys from expected-fail.json."""
    path = f'{FIXTURES_PREFIX}{wid}/' + (f'checks/{check_id}/' if check_id is not None else '') + 'expected-fail.json'
    if path not in files:
        return None, None
    doc = parse_json(files[path])
    if not isinstance(doc, dict):
        raise ValueError(f'{path} must be a JSON object')
    raw_files = doc.get('fault_files')
    fault_files: list[str] | None = None
    if raw_files is not None:
        if not isinstance(raw_files, list) or not raw_files or not all(isinstance(x, str) and x.strip() for x in raw_files):
            raise ValueError(f'{path} fault_files must be a non-empty list of paths')
        fault_files = sorted(set(raw_files))
    raw_keys = doc.get('fault_keys')
    fault_keys: dict[str, list[str]] | None = None
    if raw_keys is not None:
        if not isinstance(raw_keys, dict) or not raw_keys:
            raise ValueError(f'{path} fault_keys must be a non-empty object mapping path -> list of dotted keys')
        fault_keys = {}
        for k_path, k_list in raw_keys.items():
            if not isinstance(k_path, str) or not isinstance(k_list, list) or not k_list or not all(isinstance(x, str) and x.strip() for x in k_list):
                raise ValueError(f'{path} fault_keys[{k_path!r}] must be a non-empty list of key paths')
            fault_keys[k_path] = sorted(set(k_list))
    return fault_files, fault_keys


def check_v2_whole_work_expected(plan: dict[str, Any], wid: str, expected: set[str] | None) -> str | None:
    """Return error message if v2 whole_work bad fixture lacks valid expected_fail_checks, else None."""
    if not is_v2_contract(plan):
        return None
    req_checks = set(plan['atomic_gates'][wid].get('required_checks') or [])
    if not expected:
        return f'v2 whole_work bad fixture requires non-empty expected_fail_checks for {wid}'
    unknown = sorted(expected - req_checks)
    if unknown:
        return f'v2 expected_fail_checks references undeclared checks {unknown} for {wid}'
    return None


def _read_expected_fail_checks(files: Files, iid: str) -> set[str] | None:
    path = f'{FIXTURES_PREFIX}{iid}/expected-fail.json'
    if path not in files:
        return None
    doc = parse_json(files[path])
    if not isinstance(doc, dict):
        raise ValueError(f'{path} must be a JSON object')
    raw = doc.get('expected_fail_checks')
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw or not all(isinstance(x, str) and x.strip() for x in raw):
        raise ValueError(f'{path} expected_fail_checks must be a non-empty list of check IDs')
    return {str(x) for x in raw}


def _check_fault_scoping(
    label: str,
    diff: dict[str, Any],
    *,
    has_baseline: bool,
    fault_files: list[str] | None,
    fault_keys: dict[str, list[str]] | None,
) -> str | None:
    if has_baseline and not diff['changed_files']:
        return f'{label}: bad fixture is identical to baseline/good fixture (no fault stimulus)'
    effective_fault_files = fault_files
    if effective_fault_files is None and fault_keys is not None:
        # PR20-6(a): When fault_keys alone is declared, reject modifications to any other file.
        effective_fault_files = sorted(fault_keys.keys())
    if effective_fault_files is not None:
        if not diff['changed_files']:
            return f'{label}: bad fixture is identical to baseline/good fixture (no fault stimulus)'
        extra_files = sorted(set(diff['changed_files']) - set(effective_fault_files))
        if extra_files:
            return f'{label}: bad fixture modified undeclared file(s) {extra_files} (declared fault_files={effective_fault_files})'
    if fault_keys is not None:
        for rel_p, allowed_ks in sorted(fault_keys.items()):
            observed_ks = diff['changed_json_keys'].get(rel_p)
            if not observed_ks:
                return f'{label}: declared fault_keys[{rel_p!r}] not reflected in JSON diff'
            extra_ks = sorted(set(observed_ks) - set(allowed_ks))
            if extra_ks:
                return f'{label}: bad fixture modified undeclared JSON key(s) {extra_ks} in {rel_p} (declared fault_keys={allowed_ks})'
    return None


def verify_and_collect_sensitivity(
    run: Any,
    jobs: list[Any],
    failed: dict[tuple[str, str, str], set[str]],
    expected_fn: Any,
) -> list[dict[str, Any]]:
    """Enforce causal fault-stimulus scoping and return canonical sensitivity summary rows."""
    sensitivity: list[dict[str, Any]] = []
    jobs_by_key = {(j.wid, j.check_id, j.variant): j for j in jobs}
    for (wid, check_id, _variant), bad_job in sorted(
        (k, j) for k, j in jobs_by_key.items() if k[2] == 'bad'
    ):
        good_job = jobs_by_key.get((wid, check_id, 'good'))
        if good_job is not None:
            diff = fixture_stimulus_diff(good_job.fixture, bad_job.fixture, has_good_baseline=True)
            baseline_nonempty = True
        else:
            # For negative_only works, diff bad fixture against committed workspace baseline.
            baseline = {rel: run.files[rel] for rel in bad_job.fixture if rel in run.files}
            diff = fixture_stimulus_diff(baseline, bad_job.fixture, has_good_baseline=False)
            baseline_nonempty = bool(baseline)
        try:
            expected_set, _ = expected_fn(run, wid, check_id)
            fault_files, fault_keys = read_fault_spec(run.files, wid, check_id)
        except ValueError as exc:
            run.results[wid]['bad'] = 'Error'
            run.add_failure(wid, str(exc))
            continue
        obs_failed = (
            sorted(failed.get((wid, check_id, 'bad'), set()))
            if check_id is not None
            else list(run.results[wid].get('bad_failed_checks') or [])
        )
        label = f'{wid}/{check_id or "whole_work"}'
        has_baseline = (good_job is not None) or (
            baseline_nonempty and (is_v2_contract(run.plan) or fault_files is not None or fault_keys is not None)
        )
        if wid not in run.failures:
            scoping_err = _check_fault_scoping(
                label, diff,
                has_baseline=has_baseline,
                fault_files=fault_files,
                fault_keys=fault_keys,
            )
            if scoping_err:
                run.results[wid]['bad'] = 'Mismatch'
                run.add_failure(wid, scoping_err)
        sensitivity.append({
            'work': wid,
            'check_id': check_id or '',
            'changed_files': diff['changed_files'],
            'changed_json_keys': diff['changed_json_keys'],
            'declared_fault_files': fault_files or [],
            'declared_fault_keys': fault_keys or {},
            'declared_expected_fails': sorted(expected_set) if expected_set is not None else [],
            'observed_failed_checks': obs_failed,
            'good_sha256': diff['good_sha256'],
            'bad_sha256': diff['bad_sha256'],
            'diff_preview': diff['diff_preview'],
        })
    return sensitivity


def verify_integration_sensitivity(
    files: Files,
    plan: dict[str, Any],
    iid: str,
    good_overlay: Files | None,
    bad_overlay: Files,
    observed_failed: list[str],
) -> str | None:
    """Enforce causal stimulus diff and expected_fail_checks for integration controls."""
    if good_overlay is not None:
        diff = fixture_stimulus_diff(good_overlay, bad_overlay, has_good_baseline=True)
        baseline_nonempty = True
    else:
        baseline = {rel: files[rel] for rel in bad_overlay if rel in files}
        diff = fixture_stimulus_diff(baseline, bad_overlay, has_good_baseline=False)
        baseline_nonempty = bool(baseline)
    try:
        fault_files, fault_keys = read_fault_spec(files, iid, None)
        expected = _read_expected_fail_checks(files, iid)
    except ValueError as exc:
        return str(exc)
    ig = plan.get('integration_gate') or {}
    req_checks = set(ig.get('required_checks') or [])
    if is_v2_contract(plan):
        if not expected:
            return f'v2 integration bad fixture requires non-empty expected_fail_checks for {iid}'
        unknown = sorted(expected - req_checks)
        if unknown:
            return f'v2 integration expected_fail_checks references undeclared checks {unknown} for {iid}'
    if expected is not None:
        obs_set = set(observed_failed)
        missing = sorted(expected - obs_set)
        unexpected = sorted(obs_set - expected)
        if missing or unexpected:
            return f'integration {iid} bad fixture failed checks mismatch (missing={missing}, unexpected={unexpected})'
    has_baseline = (good_overlay is not None) or (
        baseline_nonempty and (is_v2_contract(plan) or fault_files is not None or fault_keys is not None)
    )
    return _check_fault_scoping(
        f'{iid}/whole_integration', diff,
        has_baseline=has_baseline,
        fault_files=fault_files,
        fault_keys=fault_keys,
    )


def merge_cached_sensitivity(
    sensitivity: list[dict[str, Any]],
    run: Any,
    cache_dir: Any,
    read_cache_fn: Any,
) -> list[dict[str, Any]]:
    """Append sensitivity rows from cache hits and sort deterministically."""
    if cache_dir is not None:
        epoch = int(run.plan.get('epoch', 1))
        for wid in run.cache_hits:
            ck = run.cache_keys.get(wid)
            cached = read_cache_fn(cache_dir, wid, ck, expected_epoch=epoch) if ck else None
            if cached and isinstance(cached.get('sensitivity_summary'), list):
                sensitivity.extend(cached['sensitivity_summary'])
    sensitivity.sort(key=lambda r: (str(r.get('work') or ''), str(r.get('check_id') or '')))
    return sensitivity


def attach_sensitivity_output(
    out: dict[str, Any],
    sensitivity: list[dict[str, Any]],
    *,
    include_sensitivity: bool,
) -> dict[str, Any]:
    if include_sensitivity:
        out['sensitivity_summary'] = sensitivity
        out['sensitivity_sha256'] = digest(sensitivity)
    return out


def store_work_caches(
    cache_dir: Any,
    work_ids: list[str],
    run: Any,
    sensitivity: list[dict[str, Any]],
    write_cache_fn: Any,
    *,
    include_sensitivity: bool,
) -> None:
    if cache_dir is None:
        return
    epoch = int(run.plan.get('epoch', 1))
    for wid in work_ids:
        if wid not in run.failures and wid not in run.cache_hits and wid in run.cache_keys and wid in run.results:
            entry: dict[str, Any] = {
                'epoch': epoch,
                'input_digest': run.input_digest,
                'control_passed': True,
                'control_result': run.results[wid],
                # Always persist sensitivity_summary so include_sensitivity=True cache hits never return empty.
                'sensitivity_summary': [r for r in sensitivity if r.get('work') == wid],
            }
            write_cache_fn(cache_dir, wid, run.cache_keys[wid], entry)
