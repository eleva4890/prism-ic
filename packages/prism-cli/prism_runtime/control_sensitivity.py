"""Causal stimulus-to-failure verification and hash-bound sensitivity summaries for oracle controls (PRISM v6 PR 1)."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

from prism_core.canonical import digest
from prism_core.obligations import observation_window_matches

from .documents import parse_json

Files = dict[str, bytes]
FIXTURES_PREFIX = 'verify/fixtures/'


def is_v2_contract(plan: dict[str, Any]) -> bool:
    dc = plan.get('design_contract')
    return isinstance(dc, dict) and dc.get('schema') == 'prism.design-contract/v2'


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f'non-standard JSON constant: {token}')


def _escape_json_key(key: str) -> str:
    return key.replace('\\', '\\\\').replace('.', '\\.').replace('[', '\\[').replace(']', '\\]')


def _load_json_strict(raw: bytes) -> Any | None:
    """Parse JSON rejecting duplicate object keys and NaN/Infinity; return None if invalid."""
    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f'duplicate JSON key: {k}')
            obj[k] = v
        return obj

    try:
        return json.loads(
            raw.decode('utf-8'),
            object_pairs_hook=_no_dups,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None


def _all_json_leaf_keys(raw: bytes) -> list[str] | None:
    """Return sorted escaped leaf key paths for a JSON object/array (strict parse)."""
    obj = _load_json_strict(raw)
    if obj is None or not isinstance(obj, (dict, list)):
        return None
    keys: set[str] = set()

    def _walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                ek = _escape_json_key(str(k))
                sub = f'{prefix}.{ek}' if prefix else ek
                if isinstance(v, (dict, list)) and v:
                    _walk(v, sub)
                else:
                    keys.add(sub)
        elif isinstance(node, list):
            for idx, v in enumerate(node):
                sub = f'{prefix}[{idx}]' if prefix else f'[{idx}]'
                if isinstance(v, (dict, list)) and v:
                    _walk(v, sub)
                else:
                    keys.add(sub)
        elif prefix:
            keys.add(prefix)

    _walk(obj, '')
    return sorted(keys)


def _changed_json_keys(good_raw: bytes, bad_raw: bytes) -> list[str] | None:
    """Return sorted escaped leaf key paths differing between two JSON objects/arrays."""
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
                ek = _escape_json_key(str(k))
                sub = f'{prefix}.{ek}' if prefix else ek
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
    eff_has_good = (good_overlay is not None) if has_good_baseline is None else has_good_baseline
    all_paths = sorted(set(good_map) | set(bad_overlay))
    changed_files: list[str] = []
    changed_json: dict[str, list[str]] = {}
    json_parse_failed: list[str] = []
    added_or_deleted_json: list[str] = []
    preview_lines: list[str] = []
    for rel in all_paths:
        g_raw = good_map.get(rel)
        b_raw = bad_overlay.get(rel)
        if g_raw == b_raw:
            continue
        is_json = rel.lower().endswith('.json')
        if g_raw is None:
            if is_json and not eff_has_good:
                jkeys = _all_json_leaf_keys(b_raw or b'')
                if jkeys is None:
                    changed_files.append(rel)
                    json_parse_failed.append(rel)
                    preview_lines.append(f'+{rel} (invalid JSON)')
                elif jkeys:
                    changed_files.append(rel)
                    changed_json[rel] = jkeys
                    preview_lines.append(f'+{rel}: keys={",".join(jkeys[:16])}')
                continue
            changed_files.append(rel)
            if is_json:
                added_or_deleted_json.append(rel)
            preview_lines.append(f'+{rel} ({len(b_raw or b"")} B)')
        elif b_raw is None:
            changed_files.append(rel)
            if is_json:
                added_or_deleted_json.append(rel)
            preview_lines.append(f'-{rel} ({len(g_raw)} B)')
        else:
            jkeys = _changed_json_keys(g_raw, b_raw) if is_json else None
            if jkeys is not None:
                if not jkeys:
                    # Formatting/whitespace-only JSON change is NOT a real fault stimulus.
                    continue
                changed_files.append(rel)
                changed_json[rel] = jkeys
                preview_lines.append(f'~{rel}: keys={",".join(jkeys[:16])}')
            else:
                changed_files.append(rel)
                if is_json:
                    json_parse_failed.append(rel)
                preview_lines.append(f'~{rel} ({len(g_raw)}->{len(b_raw)} B)')
    return {
        'has_good_baseline': eff_has_good,
        'changed_files': changed_files,
        'changed_json_keys': changed_json,
        'json_parse_failed': json_parse_failed,
        'added_or_deleted_json': added_or_deleted_json,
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


def _read_allow_additional_failures(files: Files, wid: str, check_id: str | None) -> bool:
    path = f'{FIXTURES_PREFIX}{wid}/' + (f'checks/{check_id}/' if check_id is not None else '') + 'expected-fail.json'
    if path not in files:
        return False
    doc = parse_json(files[path])
    if not isinstance(doc, dict):
        raise ValueError(f'{path} must be a JSON object')
    return bool(doc.get('allow_additional_failures', False))


def _check_v2_target_inversion_and_windows(
    plan: dict[str, Any],
    node: str,
    *,
    check_id: str | None,
    expected_set: set[str] | None,
    allow_extra: bool,
    good_meas: dict[str, Any] | None,
    bad_meas: dict[str, Any] | None,
    label: str,
    is_integration: bool = False,
    negative_only: bool = False,
) -> tuple[str | None, list[str]]:
    """Enforce exact target-check inversion, no allow_additional_failures, and observed_windows on v2."""
    if not is_v2_contract(plan):
        return None, []
    if allow_extra:
        return f'{label}: v2 control forbids allow_additional_failures=true; declare exact expected_fail_checks', []
    if bad_meas is None:
        return f'{label}: v2 control requires bad measurement for target-check inversion and window checks', []
    if good_meas is None and not negative_only:
        return f'{label}: v2 control requires good measurement for target-check inversion and window checks', []
    gate = (plan.get('integration_gate') or {}) if is_integration else (plan.get('atomic_gates', {}).get(node) or {})
    req_checks = set(gate.get('required_checks') or [])
    if check_id is not None:
        target_checks = set(expected_set) if expected_set is not None else {check_id}
        if check_id not in target_checks or not (target_checks <= req_checks):
            return f'{label}: v2 per_check target_checks {sorted(target_checks)} must include {check_id!r} within required_checks', []
    else:
        target_checks = set(expected_set or ())
    if good_meas is not None:
        good_checks = good_meas.get('checks') or {}
        good_failed_req = sorted(c for c in req_checks if str(good_checks.get(c)) != 'Pass')
        if good_failed_req:
            return (
                f'{label}: v2 good control fixture failed required check(s) {good_failed_req}; '
                'good must pass all required checks for clean inversion',
                [],
            )
    bad_checks = bad_meas.get('checks') or {}
    bad_failed_req = {c for c in req_checks if str(bad_checks.get(c)) != 'Pass'}
    if bad_failed_req != target_checks:
        missing = sorted(target_checks - bad_failed_req)
        unexpected = sorted(bad_failed_req - target_checks)
        return f'{label}: v2 target-check inversion mismatch (missing={missing}, unexpected={unexpected})', []
    reqs = (plan.get('design_contract') or {}).get('requirements')
    verified_rids: list[str] = []
    if isinstance(reqs, dict):
        by_check: dict[str, int] = {}
        for r_obj in reqs.values():
            if not isinstance(r_obj, dict) or r_obj.get('node') != node:
                continue
            ck_name = str(r_obj.get('check') or '')
            if ck_name:
                by_check[ck_name] = by_check.get(ck_name, 0) + 1
        variants_to_check: list[tuple[str, dict[str, Any]]] = (
            [('bad', bad_meas)] if good_meas is None else [('good', good_meas), ('bad', bad_meas)]
        )
        for rid, rule in sorted(reqs.items()):
            if not isinstance(rule, dict) or rule.get('node') != node or rule.get('check') not in target_checks:
                continue
            decl_win = rule.get('observation_window')
            if not isinstance(decl_win, dict):
                continue
            w_kind = decl_win.get('window_kind')
            if w_kind not in ('interval', 'instant', 'static'):
                continue
            ck_name = str(rule['check'])
            ambiguous_check = by_check.get(ck_name, 0) > 1
            for v_name, m_doc in variants_to_check:
                raw_obs_map = m_doc.get('observed_windows')
                obs_map: dict[str, Any] = raw_obs_map if isinstance(raw_obs_map, dict) else {}
                if rid in obs_map:
                    obs_win = obs_map[rid]
                elif ambiguous_check:
                    obs_win = None
                elif ck_name in obs_map:
                    obs_win = obs_map[ck_name]
                else:
                    obs_win = None
                if w_kind == 'static':
                    if obs_win is not None and not observation_window_matches(decl_win, obs_win):
                        return (
                            f"{label}: v2 {v_name} control measurement reported non-static "
                            f"observed_windows for static requirement {rid} ({ck_name})",
                            [],
                        )
                    continue
                if not observation_window_matches(decl_win, obs_win):
                    return (
                        f"{label}: v2 {v_name} control measurement missing or mismatched "
                        f"observed_windows for {rid} ({ck_name})",
                        [],
                    )
            if w_kind in ('interval', 'instant'):
                verified_rids.append(rid)
    return None, verified_rids


def _check_fault_scoping(
    label: str,
    diff: dict[str, Any],
    *,
    has_baseline: bool,
    fault_files: list[str] | None,
    fault_keys: dict[str, list[str]] | None,
    strict_v2: bool = False,
) -> str | None:
    if has_baseline and not diff['changed_files']:
        return f'{label}: bad fixture is identical to baseline/good fixture (no fault stimulus)'
    if strict_v2:
        if fault_files is None and fault_keys is None:
            return f'{label}: v2 control requires declared fault_keys or fault_files in expected-fail.json'
        bad_json = diff.get('json_parse_failed') or []
        if bad_json:
            return f'{label}: v2 control JSON file {bad_json[0]!r} failed strict JSON parsing (duplicate key or non-object/array JSON)'
        add_del_json = diff.get('added_or_deleted_json') or []
        if add_del_json:
            return f'{label}: v2 control cannot add or delete JSON file {add_del_json[0]!r} without strict key diff'
        for rel in diff['changed_files']:
            if rel in diff['changed_json_keys'] and (not fault_keys or rel not in fault_keys):
                return f'{label}: v2 control modifying JSON file {rel!r} requires explicit fault_keys[{rel!r}]'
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
    *,
    meas_by_sig: dict[str, tuple[dict[str, Any] | None, str | None]] | None = None,
    job_sigs: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Enforce causal fault-stimulus scoping and return canonical sensitivity summary rows."""
    sensitivity: list[dict[str, Any]] = []
    jobs_by_key = {(j.wid, j.check_id, j.variant): j for j in jobs}
    meas_by_key: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    if meas_by_sig is not None and job_sigs is not None:
        for job, sig in zip(jobs, job_sigs):
            m_doc, e_txt = meas_by_sig.get(sig, (None, None))
            if e_txt is None and isinstance(m_doc, dict):
                meas_by_key[job.wid, job.check_id, job.variant] = m_doc
    strict_v2 = is_v2_contract(run.plan)
    for (wid, check_id, _variant), bad_job in sorted(
        (k, j) for k, j in jobs_by_key.items() if k[2] == 'bad'
    ):
        good_job = jobs_by_key.get((wid, check_id, 'good'))
        if good_job is not None:
            diff = fixture_stimulus_diff(good_job.fixture, bad_job.fixture, has_good_baseline=True)
        else:
            # For negative_only works, diff bad fixture against committed workspace baseline.
            baseline = {rel: run.files[rel] for rel in bad_job.fixture if rel in run.files}
            diff = fixture_stimulus_diff(baseline, bad_job.fixture, has_good_baseline=False)
        try:
            expected_set, allow_extra = expected_fn(run, wid, check_id)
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
        has_baseline = (good_job is not None) or strict_v2 or fault_files is not None or fault_keys is not None
        verified_rids: list[str] = []
        if wid not in run.failures:
            scoping_err = _check_fault_scoping(
                label, diff,
                has_baseline=has_baseline,
                fault_files=fault_files,
                fault_keys=fault_keys,
                strict_v2=strict_v2,
            )
            if scoping_err:
                run.results[wid]['bad'] = 'Mismatch'
                run.add_failure(wid, scoping_err)
            else:
                inv_err, verified_rids = _check_v2_target_inversion_and_windows(
                    run.plan,
                    wid,
                    check_id=check_id,
                    expected_set=expected_set,
                    allow_extra=bool(allow_extra),
                    good_meas=meas_by_key.get((wid, check_id, 'good')),
                    bad_meas=meas_by_key.get((wid, check_id, 'bad')),
                    label=label,
                    negative_only=(good_job is None),
                )
                if inv_err:
                    run.results[wid]['bad'] = 'Mismatch'
                    run.add_failure(wid, inv_err)
        row_out: dict[str, Any] = {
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
        }
        if verified_rids:
            key_name = 'verified_window_requirements_negative_only' if good_job is None else 'verified_window_requirements'
            row_out[key_name] = verified_rids
        sensitivity.append(row_out)
    return sensitivity


def verify_integration_sensitivity(
    files: Files,
    plan: dict[str, Any],
    iid: str,
    good_overlay: Files | None,
    bad_overlay: Files,
    observed_failed: list[str],
    *,
    meas_by_variant: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    """Enforce causal stimulus diff and expected_fail_checks for integration controls."""
    if good_overlay is not None:
        diff = fixture_stimulus_diff(good_overlay, bad_overlay, has_good_baseline=True)
    else:
        baseline = {rel: files[rel] for rel in bad_overlay if rel in files}
        diff = fixture_stimulus_diff(baseline, bad_overlay, has_good_baseline=False)
    try:
        fault_files, fault_keys = read_fault_spec(files, iid, None)
        expected = _read_expected_fail_checks(files, iid)
        allow_extra = _read_allow_additional_failures(files, iid, None)
    except ValueError as exc:
        return str(exc)
    ig = plan.get('integration_gate') or {}
    req_checks = set(ig.get('required_checks') or [])
    strict_v2 = is_v2_contract(plan)
    if strict_v2:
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
    has_baseline = (good_overlay is not None) or strict_v2 or fault_files is not None or fault_keys is not None
    scoping_err = _check_fault_scoping(
        f'{iid}/whole_integration', diff,
        has_baseline=has_baseline,
        fault_files=fault_files,
        fault_keys=fault_keys,
        strict_v2=strict_v2,
    )
    if scoping_err:
        return scoping_err
    inv_err, _ = _check_v2_target_inversion_and_windows(
        plan,
        iid,
        check_id=None,
        expected_set=expected,
        allow_extra=allow_extra,
        good_meas=(meas_by_variant or {}).get('good'),
        bad_meas=(meas_by_variant or {}).get('bad'),
        label=f'{iid}/whole_integration',
        is_integration=True,
        negative_only=(good_overlay is None),
    )
    return inv_err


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


def find_unverified_window_requirements(
    plan: dict[str, Any],
    sensitivity: list[dict[str, Any]],
    *,
    tested_nodes: set[str] | None = None,
) -> list[str]:
    """Return v2 interval/instant requirements on tested nodes never exercised by any fault control."""
    if not is_v2_contract(plan):
        return []
    reqs = (plan.get('design_contract') or {}).get('requirements')
    if not isinstance(reqs, dict):
        return []
    verified: set[str] = set()
    for row in sensitivity:
        if not isinstance(row, dict):
            continue
        for key in ('verified_window_requirements', 'verified_window_requirements_negative_only'):
            vals = row.get(key)
            if isinstance(vals, list):
                verified.update(str(v) for v in vals if isinstance(v, str))
    unverified: list[str] = []
    for rid, rule in sorted(reqs.items()):
        if not isinstance(rule, dict):
            continue
        if tested_nodes is not None and rule.get('node') not in tested_nodes:
            continue
        obs_win = rule.get('observation_window')
        if isinstance(obs_win, dict) and obs_win.get('window_kind') in ('interval', 'instant'):
            if rid not in verified:
                unverified.append(str(rid))
    return sorted(unverified)


def attach_sensitivity_output(
    out: dict[str, Any],
    sensitivity: list[dict[str, Any]],
    *,
    include_sensitivity: bool,
    plan: dict[str, Any] | None = None,
    tested_nodes: set[str] | None = None,
) -> dict[str, Any]:
    if include_sensitivity:
        out['sensitivity_summary'] = sensitivity
        out['sensitivity_sha256'] = digest(sensitivity)
    if plan is not None:
        unverified_win = find_unverified_window_requirements(plan, sensitivity, tested_nodes=tested_nodes)
        if unverified_win:
            out['unverified_window_requirements'] = unverified_win
            out['window_coverage_warnings'] = [
                f'v2 windowed requirement {rid} was not exercised by any fault control target_checks'
                for rid in unverified_win
            ]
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
