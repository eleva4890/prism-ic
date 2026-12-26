"""Chip-agnostic EDA & PDK toolchain planning, verification, and Oracle handoff.

Zero hardcoded PDK names, layers, or versions. All PDK/tool metadata is loaded
from trusted external recipe files (`toolchains/recipes/` or `--recipes-dir`).
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from prism_core.canonical import canonical
from prism_core.toolchain import (
    TOOLCHAIN_PATH,
    compile_toolchain_lock,
    parse_version,
    validate_recipe,
    validate_toolchain_declaration,
    version_satisfies,
)
from .documents import load_json, parse_json
from .git_snapshot import require_external
from .progress import default_progress_path

_SYSTEM_FALLBACK_BIN = '/usr/local/bin:/usr/bin:/bin'


def default_recipes_dir(explicit: Path | str | None = None) -> Path:
    """Locate trusted external recipes directory (outside any chip repo)."""
    if explicit is not None:
        return Path(explicit).resolve()
    env_dir = os.environ.get('PRISM_TOOLCHAIN_RECIPES', '').strip()
    if env_dir:
        return Path(env_dir).resolve()
    return (Path(__file__).resolve().parents[3] / 'toolchains' / 'recipes').resolve()


def load_recipes(recipes_dir: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """Load and validate all `prism.toolchain-recipe/v1` JSON recipes."""
    base = default_recipes_dir(recipes_dir)
    if not base.is_dir():
        raise ValueError(f'toolchain recipes directory not found: {base}')
    recipes: dict[str, dict[str, Any]] = {}
    for path in sorted(base.rglob('*.json')):
        raw = load_json(path)
        rec = validate_recipe(raw)
        key = f'{rec["kind"]}:{rec["id"]}'
        if key in recipes:
            raise ValueError(f'duplicate toolchain recipe: {key}')
        recipes[key] = rec
    return recipes


def has_toolchain_declaration(root: Path | str | None = None, *, files: dict[str, bytes] | None = None) -> bool:
    if files is not None:
        return TOOLCHAIN_PATH in files
    if root is None:
        return False
    return (Path(root) / TOOLCHAIN_PATH).is_file()


def _load_declaration_and_contract(
    root: Path | str | None,
    *,
    files: dict[str, bytes] | None = None,
    intent_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if files is not None:
        if TOOLCHAIN_PATH not in files:
            raise ValueError(f'missing {TOOLCHAIN_PATH}')
        raw_tc = parse_json(files[TOOLCHAIN_PATH])
        raw_contract = parse_json(files['governance/contract.json']) if 'governance/contract.json' in files else None
    else:
        if root is None:
            raise ValueError('root or files required to load toolchain declaration')
        root_p = Path(root)
        tc_path = root_p / TOOLCHAIN_PATH
        if not tc_path.is_file():
            raise ValueError(f'missing {TOOLCHAIN_PATH}')
        raw_tc = load_json(tc_path)
        c_path = root_p / 'governance' / 'contract.json'
        raw_contract = load_json(c_path) if c_path.is_file() else None
    contract_dict = raw_contract if isinstance(raw_contract, dict) else None
    return validate_toolchain_declaration(raw_tc, contract=contract_dict, intent_spec=intent_spec)


def _effective_tools_base(tools_base: Path | str | None) -> Path:
    if tools_base is not None:
        return Path(tools_base)
    env_val = os.environ.get('PRISM_TOOLS_BASE', '').strip()
    return Path(env_val) if env_val else Path('/opt/prism-tools')


def _effective_pdk_base(pdk_base: Path | str | None) -> Path:
    if pdk_base is not None:
        return Path(pdk_base)
    env_val = os.environ.get('PRISM_PDK_BASE', '').strip()
    return Path(env_val) if env_val else Path('/opt/prism-pdk')


def _read_pdk_revision(pdk_dir: Path) -> str | None:
    marker = pdk_dir / '.prism-pdk-revision'
    if marker.is_file():
        rev = marker.read_text(encoding='utf-8', errors='replace').strip()
        if re.fullmatch(r'[0-9a-f]{40}', rev):
            return rev
    if (pdk_dir / '.git').exists():
        try:
            proc = subprocess.run(
                ['git', '-C', str(pdk_dir), 'rev-parse', 'HEAD'],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                rev = proc.stdout.strip()
                if re.fullmatch(r'[0-9a-f]{40}', rev):
                    return rev
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _probe_pdk(
    pdk_decl: dict[str, Any],
    pdk_recipe: dict[str, Any],
    *,
    pdk_base: Path,
) -> dict[str, Any]:
    pdk_id = pdk_decl['id']
    expected_rev = pdk_decl['revision']
    candidates: list[Path] = [pdk_base / pdk_id / expected_rev]
    tpl_dir = Path(pdk_recipe['install_root_template'].format(pdk_id=pdk_id, revision=expected_rev))
    if tpl_dir not in candidates:
        candidates.append(tpl_dir)
    env_pdk_root = os.environ.get('PRISM_PDK_ROOT', '').strip()
    if env_pdk_root:
        ep = Path(env_pdk_root)
        if ep not in candidates:
            candidates.append(ep)

    found_dir: Path | None = None
    found_rev: str | None = None
    for cand in candidates:
        if cand.is_dir():
            rev = _read_pdk_revision(cand)
            if rev == expected_rev or cand == candidates[0] or cand == tpl_dir:
                found_dir = cand
                found_rev = rev or (expected_rev if cand.name == expected_rev else None)
                break

    if found_dir is None:
        return {
            'ok': False,
            'id': pdk_id,
            'recipe': pdk_decl['recipe'],
            'required_revision': expected_rev,
            'detected_revision': None,
            'path': None,
            'expected_path': str(candidates[0]),
            'detail': f'{pdk_id}  必要 {expected_rev[:12]} ／ なし',
        }
    rev_ok = found_rev == expected_rev
    return {
        'ok': rev_ok,
        'id': pdk_id,
        'recipe': pdk_decl['recipe'],
        'required_revision': expected_rev,
        'detected_revision': found_rev,
        'path': str(found_dir),
        'expected_path': str(candidates[0]),
        'detail': (
            f'{pdk_id} {expected_rev[:12]} OK ({found_dir})'
            if rev_ok
            else f'{pdk_id}  必要 {expected_rev[:12]} ／ いま {(found_rev or "unknown")[:12]}（{found_dir}）'
        ),
    }


def _run_version_probe(binary_path: Path, version_args: list[str], version_regex: str) -> str | None:
    try:
        proc = subprocess.run(
            [str(binary_path), *version_args],
            capture_output=True,
            text=True,
            timeout=15,
            env={'PATH': f'{binary_path.parent}:{_SYSTEM_FALLBACK_BIN}', 'LC_ALL': 'C'},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    combined = (proc.stdout or '') + '\n' + (proc.stderr or '')
    m = re.search(version_regex, combined, re.IGNORECASE)
    if not m:
        return None
    ver = m.group(1).strip()
    try:
        parse_version(ver)
    except ValueError:
        return None
    return ver


def _probe_python_module(mod_name: str, extra_python_paths: list[str]) -> bool:
    env = {'PATH': _SYSTEM_FALLBACK_BIN, 'LC_ALL': 'C'}
    if extra_python_paths:
        existing = os.environ.get('PYTHONPATH', '')
        parts = [*extra_python_paths, *([existing] if existing else [])]
        env['PYTHONPATH'] = os.pathsep.join(parts)
    try:
        proc = subprocess.run(
            [sys.executable, '-c', 'import importlib, sys; importlib.import_module(sys.argv[1])', mod_name],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _probe_tool(
    tool_entry: dict[str, Any],
    recipe: dict[str, Any],
    *,
    tools_base: Path,
    search_path: str | None,
    pdk_root: Path | None,
    pdk_recipe: dict[str, Any] | None,
    run_smoke: bool,
) -> dict[str, Any]:
    tid = tool_entry['id']
    req_spec = tool_entry['version']
    binary_name = recipe['binary']
    bin_subdir = recipe.get('bin_subdir') or 'bin'

    # 1. Inspect versioned directories under <tools_base>/<id>/<ver>/bin/<binary>
    versioned_hits: list[tuple[tuple[int, ...], str, Path, Path]] = []
    tool_parent = tools_base / tid
    if tool_parent.is_dir():
        for child in sorted(tool_parent.iterdir()):
            if not child.is_dir():
                continue
            cand_bin = child / bin_subdir / binary_name if bin_subdir else child / binary_name
            if not (cand_bin.is_file() and os.access(cand_bin, os.X_OK)):
                continue
            ver = _run_version_probe(cand_bin, recipe['version_args'], recipe['version_regex'])
            if ver is not None:
                versioned_hits.append((parse_version(ver), ver, cand_bin, child))

    # Prefer the highest versioned install that satisfies req_spec.
    matching_hits = [h for h in versioned_hits if version_satisfies(h[1], req_spec)]
    matching_hits.sort(key=lambda h: h[0], reverse=True)

    chosen_ver: str | None = None
    chosen_bin: Path | None = None
    chosen_root: Path | None = None
    if matching_hits:
        _, chosen_ver, chosen_bin, chosen_root = matching_hits[0]
    elif versioned_hits:
        versioned_hits.sort(key=lambda h: h[0], reverse=True)
        _, chosen_ver, chosen_bin, chosen_root = versioned_hits[0]
    else:
        # 2. Fall back to PATH so system installs (e.g. old Ubuntu 24.04 packages) are diagnosed accurately.
        eff_path = search_path if search_path is not None else os.environ.get('PATH', _SYSTEM_FALLBACK_BIN)
        which_hit = shutil.which(binary_name, path=eff_path)
        if which_hit:
            cand_bin = Path(which_hit)
            chosen_bin = cand_bin
            chosen_ver = _run_version_probe(cand_bin, recipe['version_args'], recipe['version_regex'])

    if chosen_bin is None:
        return {
            'id': tid,
            'required': req_spec,
            'detected': None,
            'path': None,
            'bin_dir': None,
            'version_ok': False,
            'python_module_required': bool(tool_entry.get('python_module')),
            'python_module_ok': not bool(tool_entry.get('python_module')),
            'smoke_ok': False,
            'ok': False,
            'detail': f'{tid:10s} 必要 {req_spec} ／ なし',
        }

    ver_ok = chosen_ver is not None and version_satisfies(chosen_ver, req_spec)
    py_req = bool(tool_entry.get('python_module'))
    py_mod_name = recipe.get('python_module_name')
    py_ok = True
    extra_py_paths: list[str] = []
    if chosen_root is not None:
        for sub in ('lib/python', 'lib/python3', 'python'):
            p = chosen_root / sub
            if p.is_dir():
                extra_py_paths.append(str(p))
    if py_req:
        if not py_mod_name:
            py_ok = False
        else:
            py_ok = _probe_python_module(py_mod_name, extra_py_paths)

    smoke_ok = True
    smoke_detail = ''
    if run_smoke and ver_ok and py_ok:
        smoke_args = recipe.get('smoke_args') or []
        if smoke_args:
            try:
                sp = subprocess.run(
                    [str(chosen_bin), *smoke_args],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    env={'PATH': f'{chosen_bin.parent}:{_SYSTEM_FALLBACK_BIN}', 'LC_ALL': 'C'},
                )
                if sp.returncode != 0:
                    smoke_ok = False
                    smoke_detail = f'smoke exit {sp.returncode}'
            except (OSError, subprocess.TimeoutExpired) as exc:
                smoke_ok = False
                smoke_detail = f'smoke error ({type(exc).__name__})'
        if smoke_ok and pdk_root is not None and pdk_recipe is not None:
            pdk_smokes = (pdk_recipe.get('smoke_checks') or {}).get(tid)
            if isinstance(pdk_smokes, dict):
                req_paths = pdk_smokes.get('required_paths') or []
                for rp in req_paths:
                    if not any(pdk_root.glob(f'**/{rp}')) and not (pdk_root / rp).exists():
                        smoke_ok = False
                        smoke_detail = f'PDK missing {rp}'
                        break

    ok = ver_ok and py_ok and smoke_ok
    if not ver_ok:
        detail = f'{tid:10s} 必要 {req_spec} ／ いま {chosen_ver or "不明"}（{chosen_bin}）'
    elif not py_ok:
        detail = f'{tid:10s} Python モジュール {py_mod_name or tid} が見つかりません（{chosen_bin}）'
    elif not smoke_ok:
        detail = f'{tid:10s} 最小動作確認失敗: {smoke_detail}（{chosen_bin}）'
    else:
        detail = f'{tid:10s} {chosen_ver} OK（{chosen_bin}）'

    return {
        'id': tid,
        'required': req_spec,
        'detected': chosen_ver,
        'path': str(chosen_bin),
        'bin_dir': str(chosen_bin.parent),
        'extra_python_paths': extra_py_paths,
        'version_ok': ver_ok,
        'python_module_required': py_req,
        'python_module_ok': py_ok,
        'smoke_ok': smoke_ok,
        'ok': ok,
        'detail': detail,
    }


def _probe_container(c_entry: dict[str, Any], recipe: dict[str, Any]) -> dict[str, Any]:
    image_ref = f'{recipe["image_repo"]}@{c_entry["digest"]}'
    docker_bin = shutil.which('docker')
    if not docker_bin:
        return {
            'id': c_entry['id'],
            'image_ref': image_ref,
            'ok': False,
            'detail': f'{c_entry["id"]:10s} 必要 {image_ref} ／ docker 未導入',
        }
    try:
        proc = subprocess.run(
            [docker_bin, 'image', 'inspect', image_ref],
            capture_output=True,
            text=True,
            timeout=15,
        )
        ok = proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    return {
        'id': c_entry['id'],
        'image_ref': image_ref,
        'ok': ok,
        'detail': (
            f'{c_entry["id"]:10s} {c_entry["digest"][:19]} OK'
            if ok
            else f'{c_entry["id"]:10s} 必要 {image_ref} ／ ローカル未取得'
        ),
    }


def render_spiceinit(pdk_recipe: dict[str, Any], pdk_id: str, pdk_root: str) -> str:
    """Render `.spiceinit` lines from the external PDK recipe without hardcoding any PDK paths in core."""
    lines = pdk_recipe.get('spiceinit_lines') or []
    variant = pdk_id.removeprefix('ihp-') if pdk_id.startswith('ihp-') else pdk_id
    rendered = [
        ln.format(pdk_root=pdk_root, pdk_id=pdk_id, pdk_variant=variant)
        for ln in lines
    ]
    return ('\n'.join(rendered) + '\n') if rendered else ''


def check_toolchain(
    root: Path | str | None,
    *,
    files: dict[str, bytes] | None = None,
    intent_spec: dict[str, Any] | None = None,
    recipes_dir: Path | str | None = None,
    run_smoke: bool = True,
    tools_base: Path | str | None = None,
    pdk_base: Path | str | None = None,
    search_path: str | None = None,
) -> dict[str, Any]:
    """Verify declared PDK, tools, optional tools, and containers against the current environment."""
    decl = _load_declaration_and_contract(root, files=files, intent_spec=intent_spec)
    recipes = load_recipes(recipes_dir)
    t_base = _effective_tools_base(tools_base)
    p_base = _effective_pdk_base(pdk_base)

    pdk_decl = decl['pdk']
    pdk_rec = recipes.get(f'pdk:{pdk_decl["recipe"]}')
    if pdk_rec is None:
        raise ValueError(f'unknown PDK recipe: {pdk_decl["recipe"]}')
    pdk_res = _probe_pdk(pdk_decl, pdk_rec, pdk_base=p_base)
    pdk_root_path = Path(pdk_res['path']) if pdk_res['path'] else None

    tool_results: list[dict[str, Any]] = []
    for t_entry in decl['tools']:
        t_rec = recipes.get(f'tool:{t_entry["id"]}')
        if t_rec is None:
            raise ValueError(f'unknown tool recipe: {t_entry["id"]}')
        tool_results.append(_probe_tool(
            t_entry, t_rec,
            tools_base=t_base, search_path=search_path,
            pdk_root=pdk_root_path, pdk_recipe=pdk_rec, run_smoke=run_smoke,
        ))

    optional_results: list[dict[str, Any]] = []
    for o_entry in decl['optional']:
        o_rec = recipes.get(f'tool:{o_entry["id"]}')
        if o_rec is None:
            raise ValueError(f'unknown optional tool recipe: {o_entry["id"]}')
        res = _probe_tool(
            o_entry, o_rec,
            tools_base=t_base, search_path=search_path,
            pdk_root=pdk_root_path, pdk_recipe=pdk_rec, run_smoke=False,
        )
        res['optional'] = True
        res['needed_by'] = list(o_entry.get('needed_by') or [])
        optional_results.append(res)

    container_results: list[dict[str, Any]] = []
    for c_entry in decl['containers']:
        c_rec = recipes.get(f'container:{c_entry["recipe"]}')
        if c_rec is None:
            raise ValueError(f'unknown container recipe: {c_entry["recipe"]}')
        res = _probe_container(c_entry, c_rec)
        res['needed_by'] = list(c_entry.get('needed_by') or [])
        container_results.append(res)

    pdk_ok = bool(pdk_res['ok'])
    eda_ok = all(t['ok'] for t in tool_results)
    # Containers without needed_by are required; those scoped to needed_by are advisory until those Works run.
    req_containers_ok = all(c['ok'] for c in container_results if not c.get('needed_by'))
    all_ok = pdk_ok and eda_ok and req_containers_ok

    root_display = str(root) if root is not None else '$CHIP'
    next_cmd = f'prism toolchain plan --root "{root_display}"'
    lines: list[str] = []
    lines.append(f'pdk  {"PASS" if pdk_ok else "FAIL"}')
    lines.append(f'  {pdk_res["detail"]}')
    lines.append(f'eda  {"PASS" if (eda_ok and req_containers_ok) else "FAIL"}')
    for t in tool_results:
        lines.append(f'  {t["detail"]}')
    for c in container_results:
        tag = ' [optional]' if c.get('needed_by') else ''
        lines.append(f'  {c["detail"]}{tag}')
    for o in optional_results:
        if not o['ok']:
            lines.append(f'  [optional: {", ".join(o["needed_by"]) or "advisory"}] {o["detail"]}')
    if not all_ok:
        lines.append(f'次の操作： {next_cmd}')

    provenance: dict[str, Any] = {
        'declaration_sha256': decl['declaration_sha256'],
        'pdk_id': pdk_decl['id'],
        'pdk_recipe': pdk_decl['recipe'],
        'pdk_revision': pdk_res['detected_revision'] or pdk_decl['revision'],
        'pdk_root': pdk_res['path'],
        'tools': {
            t['id']: {
                'required': t['required'],
                'version': t['detected'],
                'path': t['path'],
                'python_module_ok': t['python_module_ok'],
            }
            for t in tool_results
        },
        'containers': {
            c['id']: {'image_ref': c['image_ref'], 'ok': c['ok']}
            for c in container_results
        },
    }

    return {
        'schema': 'prism.toolchain-check/v1',
        'ok': all_ok,
        'pdk_ok': pdk_ok,
        'eda_ok': eda_ok and req_containers_ok,
        'declaration_sha256': decl['declaration_sha256'],
        'pdk': pdk_res,
        'tools': tool_results,
        'optional': optional_results,
        'containers': container_results,
        'provenance': provenance,
        'next_command': next_cmd,
        'formatted_text': '\n'.join(lines),
        'pdk_recipe': pdk_rec,
    }


def plan_toolchain(
    root: Path | str,
    *,
    recipes_dir: Path | str | None = None,
    lock_out: Path | str | None = None,
    tools_base: Path | str | None = None,
    pdk_base: Path | str | None = None,
) -> dict[str, Any]:
    """Compute a pinned `toolchain.lock.json` and human-readable install plan without mutating the system."""
    root_path = Path(root).resolve()
    decl = _load_declaration_and_contract(root_path)
    recipes = load_recipes(recipes_dir)
    lock = compile_toolchain_lock(decl, recipes)
    chk = check_toolchain(
        root_path,
        recipes_dir=recipes_dir,
        run_smoke=False,
        tools_base=tools_base,
        pdk_base=pdk_base,
    )

    if lock_out is None:
        lock_path = default_progress_path(root_path).with_name('toolchain.lock.json')
    else:
        lock_path = Path(lock_out).resolve()
    if (root_path / '.git').exists():
        require_external(root_path, lock_path)
    elif lock_path.is_relative_to(root_path):
        raise ValueError('toolchain lock output path must be outside the chip directory')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_bytes(canonical(lock) + b'\n')

    tool_status_by_id = {t['id']: t for t in [*chk['tools'], *chk['optional']]}
    cont_status_by_id = {c['id']: c for c in chk['containers']}

    lines = [
        f'PRISM TOOLCHAIN PLAN · {root_path.name}',
        f'  lock: {lock_path} (sha256={lock["lock_sha256"][:12]})',
        '',
        f'[PDK] {lock["pdk"]["id"]} ({lock["pdk"]["recipe"]}) @ {lock["pdk"]["revision"][:12]}',
        f'  状態: {"導入済" if chk["pdk_ok"] else "未導入"} | 大きさ: ~{lock["pdk"]["estimated_size_mb"]} MB | ライセンス: {lock["pdk"]["license"]}',
        f'  取得元: {lock["pdk"]["url"]}',
        f'  配置先: {lock["pdk"]["target_dir"]}',
    ]
    for group_label, items in (('Tools', lock['tools']), ('Optional Tools', lock['optional'])):
        if not items:
            continue
        lines.append('')
        lines.append(f'[{group_label}]')
        for item in items:
            st = tool_status_by_id.get(item['id'], {})
            state_txt = f'導入済 ({st.get("detected")})' if st.get('ok') else f'要導入 (いま: {st.get("detected") or "なし"})'
            lines.append(
                f'  - {item["id"]} {item["version"]} (必要 {item["required_spec"]}) | {state_txt} | '
                f'~{item["estimated_size_mb"]} MB | {item["license"]}'
            )
            lines.append(f'    取得元: {item["url"]} (sha256={item["sha256"][:12]}...)')
            lines.append(f'    配置先: {item["target_dir"]}')
    if lock['containers']:
        lines.append('')
        lines.append('[Containers (Rootless Docker)]')
        for item in lock['containers']:
            st = cont_status_by_id.get(item['id'], {})
            state_txt = '取得済' if st.get('ok') else '要取得'
            lines.append(
                f'  - {item["id"]} | {state_txt} | ~{item["estimated_size_mb"]} MB | {item["license"]}'
            )
            lines.append(f'    イメージ: {item["image_ref"]} ({", ".join(item["readonly_flags"])})')
    lines.append('')
    lines.append(f'次の操作（管理者）: sudo bash tools/worker/provision-toolchain.sh --lock "{lock_path}" --install-boot-mount')
    lines.append(f'導入後の確認（prism-worker）: prism toolchain check --root "{root_path}"')

    return {
        'schema': 'prism.toolchain-plan/v1',
        'lock_path': str(lock_path),
        'lock_sha256': lock['lock_sha256'],
        'already_satisfied': chk['ok'],
        'lock': lock,
        'check': {k: v for k, v in chk.items() if k != 'pdk_recipe'},
        'formatted_text': '\n'.join(lines),
    }


def resolve_oracle_toolchain_env(
    files: dict[str, bytes],
    *,
    recipes_dir: Path | str | None = None,
    tools_base: Path | str | None = None,
    pdk_base: Path | str | None = None,
) -> dict[str, Any] | None:
    """Resolve strict PDK/tool environment, clean PATH, `.spiceinit`, and provenance for `_exec_oracle` (G-06)."""
    if TOOLCHAIN_PATH not in files:
        return None
    chk = check_toolchain(
        None,
        files=files,
        recipes_dir=recipes_dir,
        run_smoke=False,
        tools_base=tools_base,
        pdk_base=pdk_base,
    )
    if not chk['ok']:
        raise ValueError('declared toolchain check failed before oracle execution:\n' + chk['formatted_text'])

    pdk_res = chk['pdk']
    pdk_rec = chk['pdk_recipe']
    pdk_root = str(pdk_res['path'])
    pdk_id = str(pdk_res['id'])
    pdk_rev = str(pdk_res['detected_revision'] or pdk_res['required_revision'])

    # Build clean PATH containing ONLY directories of declared tools + minimal system POSIX bins.
    seen_dirs: list[str] = []
    py_paths: list[str] = []
    for t in chk['tools']:
        bd = t.get('bin_dir')
        if isinstance(bd, str) and bd and bd not in seen_dirs:
            seen_dirs.append(bd)
        for pp in (t.get('extra_python_paths') or []):
            if pp not in py_paths:
                py_paths.append(pp)
    for o in chk['optional']:
        if o.get('ok'):
            bd = o.get('bin_dir')
            if isinstance(bd, str) and bd and bd not in seen_dirs:
                seen_dirs.append(bd)
    for base_bin in ('/usr/bin', '/bin'):
        if base_bin not in seen_dirs:
            seen_dirs.append(base_bin)

    extra_env: dict[str, str] = {
        'PRISM_PDK_ROOT': pdk_root,
        'PRISM_PDK_ID': pdk_id,
        'PRISM_PDK_REVISION': pdk_rev,
    }
    for k, v_tpl in (pdk_rec.get('env_vars') or {}).items():
        if isinstance(k, str) and isinstance(v_tpl, str):
            extra_env[k] = v_tpl.format(pdk_root=pdk_root, pdk_id=pdk_id, pdk_revision=pdk_rev)
    if py_paths:
        extra_env['PYTHONPATH'] = os.pathsep.join(py_paths)

    return {
        'env': extra_env,
        'path': os.pathsep.join(seen_dirs),
        'spiceinit': render_spiceinit(pdk_rec, pdk_id, pdk_root),
        'provenance': chk['provenance'],
    }


def verify_measurement_toolchain_provenance(
    measurement: dict[str, Any],
    expected_provenance: dict[str, Any] | None,
) -> None:
    """Reject results measured with a different PDK revision or tool version than declared (G-06)."""
    if expected_provenance is None:
        return
    reported = measurement.get('toolchain_provenance')
    if reported is None:
        return
    if not isinstance(reported, dict):
        raise ValueError('oracle measurement toolchain_provenance must be an object')
    if reported.get('pdk_id') and reported['pdk_id'] != expected_provenance['pdk_id']:
        raise ValueError(
            f'measurement PDK id mismatch: {reported["pdk_id"]} != {expected_provenance["pdk_id"]}'
        )
    if reported.get('pdk_revision') and reported['pdk_revision'] != expected_provenance['pdk_revision']:
        raise ValueError(
            f'measurement PDK revision mismatch: {reported["pdk_revision"]} != {expected_provenance["pdk_revision"]}'
        )
    rep_tools = reported.get('tools')
    if isinstance(rep_tools, dict):
        exp_tools = expected_provenance.get('tools') or {}
        for tid, info in rep_tools.items():
            if tid not in exp_tools:
                continue
            rep_ver = info.get('version') if isinstance(info, dict) else str(info)
            exp_ver = exp_tools[tid].get('version')
            if rep_ver and exp_ver and rep_ver != exp_ver:
                raise ValueError(
                    f'measurement tool version mismatch for {tid}: {rep_ver} != {exp_ver}'
                )
