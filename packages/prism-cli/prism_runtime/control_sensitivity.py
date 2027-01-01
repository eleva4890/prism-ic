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


def _changed_json_keys(good_raw: bytes, bad_raw: bytes) -> list[str] | None:
    """Return sorted dotted leaf key paths that differ between two JSON objects, or None if non-object/invalid."""
    try:
        g_obj = json.loads(good_raw.decode('utf-8'))
        b_obj = json.loads(bad_raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(g_obj, dict) or not isinstance(b_obj, dict):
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
        elif a != b:
            keys.add(prefix or '<root>')

    _walk(g_obj, b_obj, '')
    return sorted(keys)


def fixture_stimulus_diff(good_overlay: Files | None, bad_overlay: Files) -> dict[str, Any]:
    """Build deterministic stimulus diff between good and bad control overlays."""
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
        changed_files.append(rel)
        if g_raw is None:
            preview_lines.append(f'+{rel} ({len(b_raw or b"")} B)')
        elif b_raw is None:
            preview_lines.append(f'-{rel} ({len(g_raw)} B)')
        else:
            jkeys = _changed_json_keys(g_raw, b_raw) if rel.endswith('.json') else None
            if jkeys is not None:
                changed_json[rel] = jkeys
                preview_lines.append(f'~{rel}: keys={",".join(jkeys[:16])}')
            else:
                preview_lines.append(f'~{rel} ({len(g_raw)}->{len(b_raw)} B)')
    return {
        'has_good_baseline': good_overlay is not None,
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
        diff = fixture_stimulus_diff(good_job.fixture if good_job else None, bad_job.fixture)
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
        if good_job is not None and not diff['changed_files'] and wid not in run.failures:
            run.results[wid]['bad'] = 'Mismatch'
            run.add_failure(wid, f'{label}: bad fixture is identical to good fixture (no fault stimulus)')
        if fault_files is not None and wid not in run.failures:
            extra_files = sorted(set(diff['changed_files']) - set(fault_files))
            if extra_files:
                run.results[wid]['bad'] = 'Mismatch'
                run.add_failure(wid, f'{label}: bad fixture modified undeclared file(s) {extra_files} (declared fault_files={fault_files})')
        if fault_keys is not None and wid not in run.failures:
            for rel_p, allowed_ks in sorted(fault_keys.items()):
                if rel_p not in diff['changed_json_keys']:
                    run.results[wid]['bad'] = 'Mismatch'
                    run.add_failure(wid, f'{label}: declared fault_keys[{rel_p!r}] not reflected in JSON diff')
                    break
                extra_ks = sorted(set(diff['changed_json_keys'][rel_p]) - set(allowed_ks))
                if extra_ks:
                    run.results[wid]['bad'] = 'Mismatch'
                    run.add_failure(wid, f'{label}: bad fixture modified undeclared JSON key(s) {extra_ks} in {rel_p} (declared fault_keys={allowed_ks})')
                    break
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
            }
            if include_sensitivity:
                entry['sensitivity_summary'] = [r for r in sensitivity if r.get('work') == wid]
            write_cache_fn(cache_dir, wid, run.cache_keys[wid], entry)
