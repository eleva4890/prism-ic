"""Chip-agnostic EDA & PDK toolchain planning, verification, and Oracle handoff.

Zero hardcoded PDK names, layers, or versions. All PDK/tool metadata is loaded
from trusted external recipe files (`toolchains/recipes/`, `--engine-root`,
`--recipes-dir`, or bundled `prism_runtime/toolchain_recipes/`).
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any

from prism_core.canonical import canonical, commit_sha
from prism_core.toolchain import (
    TOOLCHAIN_PATH,
    compile_toolchain_lock,
    parse_version,
    validate_recipe,
    validate_toolchain_declaration,
    validate_toolchain_lock_stamp,
    version_satisfies,
)
from .documents import load_json, parse_json
from .git_snapshot import Revision, require_external
from .progress import default_progress_path

_SYSTEM_FALLBACK_BIN = '/usr/local/bin:/usr/bin:/bin'


def default_recipes_dir(
    explicit: Path | str | None = None,
    *,
    engine_root: Path | str | None = None,
) -> Path:
    """Locate trusted external recipes directory (supports editable, non-editable wheel, and pinned engine)."""
    if explicit is not None:
        return Path(explicit).resolve()
    env_dir = os.environ.get('PRISM_TOOLCHAIN_RECIPES', '').strip()
    if env_dir:
        return Path(env_dir).resolve()
    candidates: list[Path] = []
    if engine_root is not None:
        candidates.append(Path(engine_root).resolve() / 'toolchains' / 'recipes')
    env_engine = os.environ.get('PRISM_ENGINE_ROOT', '').strip()
    if env_engine:
        candidates.append(Path(env_engine).resolve() / 'toolchains' / 'recipes')
    # Editable checkout root (<repo>/packages/prism-cli/prism_runtime/toolchain_runner.py -> <repo>/toolchains/recipes)
    repo_cand = Path(__file__).resolve().parents[3] / 'toolchains' / 'recipes'
    candidates.append(repo_cand)
    # Non-editable wheel bundled recipes (<site-packages>/prism_runtime/toolchain_recipes)
    bundled_cand = Path(__file__).resolve().parent / 'toolchain_recipes'
    candidates.append(bundled_cand)
    for cand in candidates:
        if cand.is_dir():
            return cand.resolve()
    return repo_cand.resolve()


def load_recipes(
    recipes_dir: Path | str | None = None,
    *,
    engine_root: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """Load and validate all `prism.toolchain-recipe/v1` JSON recipes."""
    base = default_recipes_dir(recipes_dir, engine_root=engine_root)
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


def _wrap_json_parse_error(rel_path: str, exc: ValueError) -> ValueError:
    msg = str(exc)
    hint = ''
    if 'float' in msg.lower():
        hint = ' (PRISM canonical JSON forbids floats; convert fractional values to scaled integer units e.g. ms/us/ns/uV/uA)'
    return ValueError(f'invalid {rel_path}: {msg}{hint}')


def _load_declaration_and_contract(
    root: Path | str | None,
    *,
    files: dict[str, bytes] | None = None,
    intent_spec: dict[str, Any] | None = None,
    skip_contract_crosscheck: bool = False,
) -> dict[str, Any]:
    if files is not None:
        if TOOLCHAIN_PATH not in files:
            raise ValueError(f'missing {TOOLCHAIN_PATH}')
        try:
            raw_tc = parse_json(files[TOOLCHAIN_PATH])
        except ValueError as exc:
            raise _wrap_json_parse_error(TOOLCHAIN_PATH, exc) from exc
        raw_contract = None
        if not skip_contract_crosscheck and 'governance/contract.json' in files:
            try:
                raw_contract = parse_json(files['governance/contract.json'])
            except ValueError as exc:
                raise _wrap_json_parse_error('governance/contract.json', exc) from exc
    else:
        if root is None:
            raise ValueError('root or files required to load toolchain declaration')
        root_p = Path(root)
        tc_path = root_p / TOOLCHAIN_PATH
        if not tc_path.is_file():
            raise ValueError(f'missing {TOOLCHAIN_PATH}')
        try:
            raw_tc = load_json(tc_path)
        except ValueError as exc:
            raise _wrap_json_parse_error(TOOLCHAIN_PATH, exc) from exc
        c_path = root_p / 'governance' / 'contract.json'
        raw_contract = None
        if not skip_contract_crosscheck and c_path.is_file():
            try:
                raw_contract = load_json(c_path)
            except ValueError as exc:
                raise _wrap_json_parse_error('governance/contract.json', exc) from exc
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


def _pdk_template_vars(pdk_recipe: dict[str, Any], pdk_id: str, pdk_root: str) -> dict[str, str]:
    """Compute format variables purely from the external PDK recipe (zero hardcoded PDK names)."""
    id_vars = (pdk_recipe.get('id_vars') or {}).get(pdk_id) or {}
    pdk_subdir = str(id_vars.get('pdk_subdir') or pdk_id)
    out = {
        'pdk_root': pdk_root,
        'pdk_id': pdk_id,
        'pdk_subdir': pdk_subdir,
        'pdk_variant': pdk_subdir,
    }
    for k, v in id_vars.items():
        if isinstance(k, str) and isinstance(v, str):
            out[k] = v
    return out


def _find_nonempty_files(base_dir: Path, pattern: str) -> list[Path]:
    """Return sorted non-empty regular files matching `pattern` (never accepts empty directories)."""
    direct = base_dir / pattern
    if not any(ch in pattern for ch in '*?['):
        if direct.is_file() and direct.stat().st_size > 0:
            return [direct]
        return []
    hits = [p for p in sorted(base_dir.glob(pattern)) if p.is_file() and p.stat().st_size > 0]
    return hits


def _effective_pdk_root_for_env(pdk_dir: Path, pdk_subdir: str) -> Path:
    """Ensure `PDK_ROOT` points to the parent directory containing `<pdk_subdir>/libs.tech` when applicable (#2)."""
    if (pdk_dir / pdk_subdir / 'libs.tech').is_dir():
        return pdk_dir
    if (pdk_dir / 'libs.tech').is_dir() and pdk_dir.name == pdk_subdir:
        return pdk_dir.parent
    return pdk_dir


def _read_pdk_revision(pdk_dir: Path, pdk_id: str | None = None) -> str | None:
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
    if re.fullmatch(r'[0-9a-f]{40}', pdk_dir.name):
        return pdk_dir.name
    if pdk_id and pdk_dir.name == pdk_id and re.fullmatch(r'[0-9a-f]{40}', pdk_dir.parent.name):
        return pdk_dir.parent.name
    return None


def _probe_pdk(
    pdk_decl: dict[str, Any],
    pdk_recipe: dict[str, Any],
    *,
    pdk_base: Path,
    run_smoke: bool,
) -> dict[str, Any]:
    pdk_id = pdk_decl['id']
    expected_rev = pdk_decl['revision']
    tvars_init = _pdk_template_vars(pdk_recipe, pdk_id, '')
    pdk_subdir = tvars_init['pdk_subdir']

    candidates: list[Path] = [pdk_base / pdk_id / expected_rev]
    tpl_dir = Path(pdk_recipe['install_root_template'].format(pdk_id=pdk_id, revision=expected_rev))
    if tpl_dir not in candidates:
        candidates.append(tpl_dir)
    env_pdk_root = os.environ.get('PRISM_PDK_ROOT', '').strip()
    env_pdk_path = Path(env_pdk_root).expanduser() if env_pdk_root else None
    if env_pdk_path is not None:
        if env_pdk_path not in candidates:
            candidates.append(env_pdk_path)
        if env_pdk_path.name == pdk_subdir and env_pdk_path.parent not in candidates:
            candidates.append(env_pdk_path.parent)
    # Auto-discover standard Ciel / Volare read-only versioned layouts when recipe declares `ciel_family`.
    ciel_family = pdk_recipe.get('ciel_family')
    if isinstance(ciel_family, str) and ciel_family:
        ciel_home = Path(os.environ.get('CIEL_HOME', '').strip() or (Path.home() / '.ciel')).expanduser()
        volare_home = Path(os.environ.get('VOLARE_HOME', '').strip() or (Path.home() / '.volare')).expanduser()
        for std_cand in (
            ciel_home / 'ciel' / ciel_family / 'versions' / expected_rev,
            volare_home / 'volare' / ciel_family / 'versions' / expected_rev,
        ):
            if std_cand not in candidates:
                candidates.append(std_cand)

    found_dir: Path | None = None
    found_rev: str | None = None
    mismatch_hint = ''
    for cand in candidates:
        if not cand.is_dir():
            continue
        rev = _read_pdk_revision(cand, pdk_id)
        if rev == expected_rev or cand == candidates[0] or cand == tpl_dir:
            eff_dir = _effective_pdk_root_for_env(cand, pdk_subdir) if rev == expected_rev else cand
            found_dir = eff_dir
            found_rev = rev or (expected_rev if cand.name == expected_rev else None)
            break
        if env_pdk_path is not None and cand == env_pdk_path:
            mismatch_hint = (
                f'（PRISM_PDK_ROOT={cand} の版不一致: 検出 {(rev or "不明")[:12]}、'
                f'必要 {expected_rev[:12]}。ciel/volare の versions/{expected_rev[:12]}... または '
                f'PRISM_PDK_BASE/{pdk_id}/{expected_rev[:12]}... を指定してください）'
            )

    if found_dir is None:
        return {
            'ok': False,
            'id': pdk_id,
            'recipe': pdk_decl['recipe'],
            'required_revision': expected_rev,
            'detected_revision': None,
            'path': None,
            'expected_path': str(candidates[0]),
            'detail': f'{pdk_id}  必要 {expected_rev[:12]} ／ なし{mismatch_hint}',
        }

    rev_ok = found_rev == expected_rev
    files_ok = True
    missing_file = ''
    if rev_ok and run_smoke:
        tvars = _pdk_template_vars(pdk_recipe, pdk_id, str(found_dir))
        req_patterns = [p.format(**tvars) for p in (pdk_recipe.get('required_files') or [])]
        for pat in req_patterns:
            if not _find_nonempty_files(found_dir, pat):
                # Also accept flat layout without pdk_subdir prefix if PDK_ROOT already points inside variant dir.
                prefix = tvars['pdk_subdir'] + '/'
                alt = pat[len(prefix):] if pat.startswith(prefix) else ''
                if not (alt and _find_nonempty_files(found_dir, alt)):
                    files_ok = False
                    missing_file = pat
                    break
        if files_ok and not req_patterns:
            # At minimum, reject empty directories containing only .prism-pdk-revision.
            has_real_file = any(
                p.is_file() and p.name != '.prism-pdk-revision' and p.stat().st_size > 0
                for p in found_dir.rglob('*')
            )
            if not has_real_file:
                files_ok = False
                missing_file = '(empty PDK directory)'

    ok = rev_ok and files_ok
    if not rev_ok:
        detail = f'{pdk_id}  必要 {expected_rev[:12]} ／ いま {(found_rev or "unknown")[:12]}（{found_dir}）'
    elif not files_ok:
        detail = f'{pdk_id}  実体ファイル欠落: {missing_file}（{found_dir}）'
    else:
        detail = f'{pdk_id} {expected_rev[:12]} OK ({found_dir})'
    return {
        'ok': ok,
        'id': pdk_id,
        'recipe': pdk_decl['recipe'],
        'required_revision': expected_rev,
        'detected_revision': found_rev,
        'path': str(found_dir),
        'expected_path': str(candidates[0]),
        'detail': detail,
    }


def _tool_env(binary_path: Path, lib_dirs: list[str], extra: dict[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {
        'PATH': f'{binary_path.parent}:{_SYSTEM_FALLBACK_BIN}',
        'LC_ALL': 'C',
    }
    if lib_dirs:
        existing_ld = os.environ.get('LD_LIBRARY_PATH', '')
        parts = [*lib_dirs, *([existing_ld] if existing_ld else [])]
        env['LD_LIBRARY_PATH'] = os.pathsep.join(parts)
    if extra:
        env.update(extra)
    return env


def _run_version_probe(
    binary_path: Path,
    version_args: list[str],
    version_regex: str,
    lib_dirs: list[str],
) -> str | None:
    try:
        proc = subprocess.run(
            [str(binary_path), *version_args],
            capture_output=True,
            text=True,
            timeout=15,
            env=_tool_env(binary_path, lib_dirs),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 127:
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


def _collect_python_search_paths(
    chosen_root: Path | None,
    recipe: dict[str, Any],
    tools_base: Path,
) -> list[str]:
    paths: list[str] = []
    subdirs = list(recipe.get('python_module_subdirs') or [])
    for fallback in ('lib/python', 'lib/python3', 'python'):
        if fallback not in subdirs:
            subdirs.append(fallback)
    if chosen_root is not None:
        for sub in subdirs:
            p = chosen_root / sub
            if p.is_dir() and str(p) not in paths:
                paths.append(str(p))
    # Support shared tool pyenv (e.g. /opt/prism-tools/pyenv/lib/python3.*/site-packages)
    pyenv_lib = tools_base / 'pyenv' / 'lib'
    if pyenv_lib.is_dir():
        for sp in sorted(pyenv_lib.glob('python*/site-packages')):
            if sp.is_dir() and str(sp) not in paths:
                paths.append(str(sp))
    for sys_dist in ('/usr/lib/python3/dist-packages', '/usr/local/lib/python3/dist-packages'):
        if Path(sys_dist).is_dir() and sys_dist not in paths:
            paths.append(sys_dist)
    return paths


def _collect_lib_dirs(chosen_root: Path | None, recipe: dict[str, Any]) -> list[str]:
    dirs: list[str] = []
    if chosen_root is not None:
        for sub in (recipe.get('lib_subdirs') or []):
            p = chosen_root / sub
            if p.is_dir() and str(p) not in dirs:
                dirs.append(str(p))
    return dirs


def _probe_python_module(
    mod_name: str,
    extra_python_paths: list[str],
    extra_lib_dirs: list[str],
) -> tuple[bool, str]:
    py_bins: list[str] = [sys.executable]
    for cand in ('/usr/bin/python3', '/usr/local/bin/python3'):
        if Path(cand).is_file() and cand not in py_bins:
            py_bins.append(cand)
    existing_pp = os.environ.get('PYTHONPATH', '')
    pp_parts = [*extra_python_paths, *([existing_pp] if existing_pp else [])]
    env: dict[str, str] = {'PATH': _SYSTEM_FALLBACK_BIN, 'LC_ALL': 'C'}
    if pp_parts:
        env['PYTHONPATH'] = os.pathsep.join(pp_parts)
    if extra_lib_dirs:
        existing_ld = os.environ.get('LD_LIBRARY_PATH', '')
        env['LD_LIBRARY_PATH'] = os.pathsep.join([*extra_lib_dirs, *([existing_ld] if existing_ld else [])])

    last_err = ''
    for py_bin in py_bins:
        try:
            proc = subprocess.run(
                [py_bin, '-c', 'import importlib, sys; importlib.import_module(sys.argv[1])', mod_name],
                capture_output=True,
                text=True,
                timeout=15,
                env=env,
            )
            if proc.returncode == 0:
                return True, ''
            err_lines = [ln.strip() for ln in (proc.stderr or '').splitlines() if ln.strip()]
            last_err = err_lines[-1][:140] if err_lines else f'exit {proc.returncode}'
        except (OSError, subprocess.TimeoutExpired) as exc:
            last_err = type(exc).__name__
    searched = ', '.join(extra_python_paths[:4]) or '(default sys.path)'
    return False, f'{last_err} [searched: {searched}]'


def _run_tool_and_pdk_smoke(
    tid: str,
    chosen_bin: Path,
    recipe: dict[str, Any],
    lib_dirs: list[str],
    *,
    pdk_root: Path | None,
    pdk_id: str | None,
    pdk_recipe: dict[str, Any] | None,
) -> tuple[bool, str]:
    smoke_args = recipe.get('smoke_args') or []
    if smoke_args:
        try:
            sp = subprocess.run(
                [str(chosen_bin), *smoke_args],
                capture_output=True,
                text=True,
                timeout=20,
                env=_tool_env(chosen_bin, lib_dirs),
            )
            if sp.returncode != 0:
                return False, f'smoke exit {sp.returncode}'
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f'smoke error ({type(exc).__name__})'

    if pdk_root is None or pdk_recipe is None or not pdk_id:
        return True, ''

    pdk_smokes = (pdk_recipe.get('smoke_checks') or {}).get(tid)
    if not isinstance(pdk_smokes, dict):
        return True, ''

    tvars = _pdk_template_vars(pdk_recipe, pdk_id, str(pdk_root))
    env_pdk_root = _effective_pdk_root_for_env(pdk_root, tvars['pdk_subdir'])
    tvars = _pdk_template_vars(pdk_recipe, pdk_id, str(env_pdk_root))
    first_match_path: Path | None = None

    req_files = pdk_smokes.get('required_files') or []
    for raw_pat in req_files:
        pat = str(raw_pat).format(**tvars)
        hits = _find_nonempty_files(pdk_root, pat)
        if not hits:
            prefix = tvars['pdk_subdir'] + '/'
            alt = pat[len(prefix):] if pat.startswith(prefix) else ''
            if alt:
                hits = _find_nonempty_files(pdk_root, alt)
        if not hits:
            return False, f'PDK missing non-empty file matching {pat}'
        if first_match_path is None:
            first_match_path = hits[0]

    # Backward compatibility with any custom recipe still specifying `required_paths`.
    for raw_rp in (pdk_smokes.get('required_paths') or []):
        rp = str(raw_rp).format(**tvars)
        target = pdk_root / rp
        if target.is_file() and target.stat().st_size > 0:
            if first_match_path is None:
                first_match_path = target
            continue
        if target.is_dir():
            nonempty = [p for p in target.rglob('*') if p.is_file() and p.stat().st_size > 0]
            if nonempty:
                if first_match_path is None:
                    first_match_path = nonempty[0]
                continue
        matches = [p for p in pdk_root.glob(f'**/{rp}') if (p.is_file() and p.stat().st_size > 0) or (p.is_dir() and any(c.is_file() and c.stat().st_size > 0 for c in p.rglob('*')))]
        if not matches:
            return False, f'PDK missing non-empty {rp}'

    # Functional SPICE deck smoke check (e.g. 1-transistor DC .op confirming non-zero drain current).
    spice_tpl = pdk_smokes.get('spice_deck_template')
    if isinstance(spice_tpl, str) and spice_tpl.strip():
        with TemporaryDirectory(prefix=f'prism-smoke-{tid}-', dir='/tmp') as td:
            scratch = Path(td)
            si_text = render_spiceinit(pdk_recipe, pdk_id, str(pdk_root))
            if si_text:
                (scratch / '.spiceinit').write_text(si_text, encoding='utf-8')
            deck_vars = {**tvars, 'first_match': str(first_match_path or '')}
            deck_path = scratch / 'smoke.cir'
            deck_path.write_text(spice_tpl.format(**deck_vars), encoding='utf-8')
            extra_env = {
                'HOME': str(scratch),
                'PDK_ROOT': str(env_pdk_root),
                'PDK': pdk_id,
                'PRISM_PDK_ROOT': str(env_pdk_root),
                'PRISM_PDK_ID': pdk_id,
            }
            try:
                sp = subprocess.run(
                    [str(chosen_bin), '-b', str(deck_path)],
                    cwd=scratch,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=_tool_env(chosen_bin, lib_dirs, extra_env),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, f'PDK smoke error ({type(exc).__name__})'
            if sp.returncode != 0:
                err_tail = ((sp.stderr or sp.stdout or '').strip().splitlines() or [''])[-1][:120]
                return False, f'PDK spice smoke exit {sp.returncode}: {err_tail}'
            expect_re = pdk_smokes.get('expect_regex')
            if isinstance(expect_re, str) and expect_re:
                combined = (sp.stdout or '') + '\n' + (sp.stderr or '')
                m = re.search(expect_re, combined)
                if not m:
                    return False, 'PDK spice smoke output did not match expected measurement'
                nz_grp = pdk_smokes.get('expect_nonzero_group')
                if isinstance(nz_grp, int) and nz_grp > 0:
                    try:
                        val = float(m.group(nz_grp))
                    except (ValueError, IndexError):
                        return False, 'PDK spice smoke returned non-numeric current'
                    if val == 0.0:
                        return False, 'PDK spice smoke measured zero current'

    # Functional CLI command smoke check (Magic tech load, Yosys read_liberty, KLayout batch).
    cmd_tpl = pdk_smokes.get('command_args_template')
    if isinstance(cmd_tpl, list) and cmd_tpl:
        cmd_vars = {**tvars, 'first_match': str(first_match_path or '')}
        rendered_args = [str(arg).format(**cmd_vars) for arg in cmd_tpl]
        stdin_text = pdk_smokes.get('stdin_text')
        magic_prelude = pdk_recipe.get('magic_batch_prelude')
        if tid == 'magic' and isinstance(magic_prelude, str) and magic_prelude.strip() and isinstance(stdin_text, str):
            stdin_text = f'{magic_prelude.strip()}\n{stdin_text}'
        with TemporaryDirectory(prefix=f'prism-smoke-{tid}-', dir='/tmp') as td:
            scratch = Path(td)
            extra_env = {
                'HOME': str(scratch),
                'PDK_ROOT': str(env_pdk_root),
                'PDK': pdk_id,
                'PRISM_PDK_ROOT': str(env_pdk_root),
                'PRISM_PDK_ID': pdk_id,
            }
            try:
                sp = subprocess.run(
                    [str(chosen_bin), *rendered_args],
                    cwd=scratch,
                    input=stdin_text if isinstance(stdin_text, str) else None,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=_tool_env(chosen_bin, lib_dirs, extra_env),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, f'PDK smoke error ({type(exc).__name__})'
            if sp.returncode != 0:
                err_tail = ((sp.stderr or sp.stdout or '').strip().splitlines() or [''])[-1][:120]
                return False, f'PDK tool smoke exit {sp.returncode}: {err_tail}'
            expect_re = pdk_smokes.get('expect_regex')
            if isinstance(expect_re, str) and expect_re:
                combined = (sp.stdout or '') + '\n' + (sp.stderr or '')
                if not re.search(expect_re, combined):
                    return False, 'PDK tool smoke output did not match expected pattern'

    return True, ''


def _probe_tool(
    tool_entry: dict[str, Any],
    recipe: dict[str, Any],
    *,
    tools_base: Path,
    search_path: str | None,
    pdk_root: Path | None,
    pdk_id: str | None,
    pdk_recipe: dict[str, Any] | None,
    run_smoke: bool,
) -> dict[str, Any]:
    tid = tool_entry['id']
    req_spec = tool_entry['version']
    binary_name = recipe['binary']
    bin_subdir = recipe.get('bin_subdir') or 'bin'
    launcher_rels = list(recipe.get('launcher_candidates') or [])
    default_rel = f'{bin_subdir}/{binary_name}' if bin_subdir else binary_name
    if default_rel not in launcher_rels:
        launcher_rels.insert(0, default_rel)

    # Collect ALL executable candidates (versioned installs first, then every PATH entry) so a working
    # launcher (e.g. Magic wrapper or AppRun) is preferred over a broken internal binary (PHY-002).
    # Tuple: (version_tuple, version_str, is_versioned, -rank, bin_path, tool_root_or_None, lib_dirs)
    all_hits: list[tuple[tuple[int, ...], str, int, int, Path, Path | None, list[str]]] = []
    seen_bins: set[Path] = set()

    tool_parent = tools_base / tid
    if tool_parent.is_dir():
        for child in sorted(tool_parent.iterdir()):
            if not child.is_dir() or child.name.startswith('.'):
                continue
            lib_dirs = _collect_lib_dirs(child, recipe)
            for rank, rel in enumerate(launcher_rels):
                cand_bin = child / rel
                if not (cand_bin.is_file() and os.access(cand_bin, os.X_OK)):
                    continue
                resolved = cand_bin.resolve()
                if resolved in seen_bins:
                    continue
                seen_bins.add(resolved)
                ver = _run_version_probe(cand_bin, recipe['version_args'], recipe['version_regex'], lib_dirs)
                if ver is not None:
                    all_hits.append((parse_version(ver), ver, 1, -rank, cand_bin, child, lib_dirs))

    eff_path = search_path if search_path is not None else os.environ.get('PATH', _SYSTEM_FALLBACK_BIN)
    path_folders = [f for f in eff_path.split(os.pathsep) if f]
    if search_path is None:
        local_bin = str((Path.home() / '.local' / 'bin').expanduser())
        if Path(local_bin).is_dir() and local_bin not in path_folders:
            path_folders.append(local_bin)
    for rank, folder in enumerate(path_folders):
        cand_bin = Path(folder) / binary_name
        if not (cand_bin.is_file() and os.access(cand_bin, os.X_OK)):
            continue
        resolved = cand_bin.resolve()
        if resolved in seen_bins:
            continue
        seen_bins.add(resolved)
        prefix_root = cand_bin.parent.parent if cand_bin.parent.name == 'bin' else None
        path_lib_dirs = _collect_lib_dirs(prefix_root, recipe)
        ver = _run_version_probe(cand_bin, recipe['version_args'], recipe['version_regex'], path_lib_dirs)
        if ver is not None:
            all_hits.append((parse_version(ver), ver, 0, -rank, cand_bin, prefix_root, path_lib_dirs))

    if not all_hits:
        # Check if any executable exists on PATH even if version probe failed.
        fallback_bin: Path | None = None
        for folder in eff_path.split(os.pathsep):
            if not folder:
                continue
            cand = Path(folder) / binary_name
            if cand.is_file() and os.access(cand, os.X_OK):
                fallback_bin = cand
                break
        if fallback_bin is None:
            return {
                'id': tid,
                'required': req_spec,
                'detected': None,
                'path': None,
                'bin_dir': None,
                'extra_python_paths': [],
                'extra_lib_dirs': [],
                'version_ok': False,
                'python_module_required': bool(tool_entry.get('python_module')),
                'python_module_ok': not bool(tool_entry.get('python_module')),
                'smoke_ok': False,
                'ok': False,
                'detail': f'{tid:10s} 必要 {req_spec} ／ なし',
            }
        return {
            'id': tid,
            'required': req_spec,
            'detected': None,
            'path': str(fallback_bin),
            'bin_dir': str(fallback_bin.parent),
            'extra_python_paths': [],
            'extra_lib_dirs': [],
            'version_ok': False,
            'python_module_required': bool(tool_entry.get('python_module')),
            'python_module_ok': not bool(tool_entry.get('python_module')),
            'smoke_ok': False,
            'ok': False,
            'detail': f'{tid:10s} 必要 {req_spec} ／ 版取得失敗（{fallback_bin}）',
        }

    matching = [h for h in all_hits if version_satisfies(h[1], req_spec)]
    matching.sort(key=lambda h: (h[0], h[2], h[3]), reverse=True)
    non_matching = [h for h in all_hits if not version_satisfies(h[1], req_spec)]
    non_matching.sort(key=lambda h: (h[0], h[2], h[3]), reverse=True)

    py_req = bool(tool_entry.get('python_module'))
    py_mod_name = recipe.get('python_module_name')

    def _evaluate_candidate(hit: tuple[tuple[int, ...], str, int, int, Path, Path | None, list[str]]) -> dict[str, Any]:
        _, ver, _, _, cbin, croot, lib_dirs = hit
        ver_ok = version_satisfies(ver, req_spec)
        extra_py_paths = _collect_python_search_paths(croot, recipe, tools_base)
        py_ok = True
        py_err = ''
        if py_req:
            if not py_mod_name:
                py_ok, py_err = False, 'recipe missing python_module_name'
            else:
                py_ok, py_err = _probe_python_module(py_mod_name, extra_py_paths, lib_dirs)
        smoke_ok = True
        smoke_detail = ''
        if run_smoke and ver_ok and py_ok:
            smoke_ok, smoke_detail = _run_tool_and_pdk_smoke(
                tid, cbin, recipe, lib_dirs,
                pdk_root=pdk_root, pdk_id=pdk_id, pdk_recipe=pdk_recipe,
            )
        ok = ver_ok and py_ok and smoke_ok
        if not ver_ok:
            detail = f'{tid:10s} 必要 {req_spec} ／ いま {ver}（{cbin}）'
        elif not py_ok:
            detail = f'{tid:10s} Python モジュール {py_mod_name or tid} が見つかりません: {py_err}（{cbin}）'
        elif not smoke_ok:
            detail = f'{tid:10s} 最小動作確認失敗: {smoke_detail}（{cbin}）'
        else:
            detail = f'{tid:10s} {ver} OK（{cbin}）'
        return {
            'id': tid,
            'required': req_spec,
            'detected': ver,
            'path': str(cbin),
            'bin_dir': str(cbin.parent),
            'extra_python_paths': extra_py_paths,
            'extra_lib_dirs': lib_dirs,
            'version_ok': ver_ok,
            'python_module_required': py_req,
            'python_module_ok': py_ok,
            'smoke_ok': smoke_ok,
            'ok': ok,
            'detail': detail,
        }

    # Try every version-satisfying launcher in priority order and pick the first one that passes all checks.
    best_result: dict[str, Any] | None = None
    for cand in matching:
        res = _evaluate_candidate(cand)
        if res['ok']:
            return res
        if best_result is None:
            best_result = res
    if best_result is not None:
        return best_result
    return _evaluate_candidate(non_matching[0])


def _probe_container(c_entry: dict[str, Any], recipe: dict[str, Any]) -> dict[str, Any]:
    image_ref = f'{recipe["image_repo"]}@{c_entry["digest"]}'
    docker_bin = None
    for d in _SYSTEM_FALLBACK_BIN.split(':'):
        cand = Path(d) / 'docker'
        if cand.is_file() and os.access(cand, os.X_OK):
            docker_bin = str(cand)
            break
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
    tvars = _pdk_template_vars(pdk_recipe, pdk_id, pdk_root)
    rendered = [ln.format(**tvars) for ln in lines]
    return ('\n'.join(rendered) + '\n') if rendered else ''


def compile_snapshot_toolchain_lock(
    root: Path | str | None,
    *,
    revision: str | None = None,
    files: dict[str, bytes] | None = None,
    intent_spec: dict[str, Any] | None = None,
    recipes_dir: Path | str | None = None,
    engine_root: Path | str | None = None,
) -> dict[str, Any]:
    """Compile `prism.toolchain-lock/v1` from a pinned Git snapshot or file map using trusted recipes only."""
    eff_files = files
    if eff_files is None and revision is not None:
        if root is None:
            raise ValueError('root required when compiling toolchain lock from revision')
        eff_files = Revision.at(Path(root), commit_sha(revision)).read_head()
    decl = _load_declaration_and_contract(
        None if eff_files is not None else root,
        files=eff_files,
        intent_spec=intent_spec,
    )
    recipes = load_recipes(recipes_dir, engine_root=engine_root)
    return compile_toolchain_lock(decl, recipes)


def read_runner_lock_stamp(
    lock_sha256: str,
    *,
    tools_base: Path | str | None = None,
) -> dict[str, Any] | None:
    """Read and validate an administrator-installed runner lock stamp pinned via dirfd + O_NOFOLLOW (P2-06)."""
    import errno
    import stat

    t_base = _effective_tools_base(tools_base)
    abs_base = Path(os.path.abspath(str(t_base)))
    parts = [p for p in abs_base.parts if p and p != os.sep] + ['.prism-toolchain-locks']
    dir_fds: list[int] = []
    leaf_fd: int | None = None
    try:
        cur_fd = os.open(os.sep, os.O_RDONLY | os.O_DIRECTORY)
        dir_fds.append(cur_fd)
        for idx, part in enumerate(parts):
            try:
                nxt_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur_fd)
            except FileNotFoundError:
                return None
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise ValueError(f'runner lock stamp path component must be a real directory (no symlink): {part}') from exc
                raise
            dir_fds.append(nxt_fd)
            cur_fd = nxt_fd
            if idx == len(parts) - 1:
                st_dir = os.fstat(cur_fd)
                if st_dir.st_mode & 0o022:
                    raise ValueError('runner lock stamp directory must not be group- or world-writable')
        leaf_name = f'{lock_sha256}.json'
        try:
            leaf_fd = os.open(leaf_name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=cur_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f'runner lock stamp must not be a symlink: {leaf_name}') from exc
            raise
        st_leaf = os.fstat(leaf_fd)
        if not stat.S_ISREG(st_leaf.st_mode) or st_leaf.st_nlink != 1:
            raise ValueError('runner lock stamp must be a regular single-link file')
        if st_leaf.st_mode & 0o022:
            raise ValueError('runner lock stamp must not be group- or world-writable')
        if st_leaf.st_uid not in (0, os.geteuid()):
            raise ValueError(f'untrusted runner lock stamp owner uid: {st_leaf.st_uid}')
        if not (0 < st_leaf.st_size <= 65_536):
            raise ValueError('runner lock stamp missing content or exceeds size limit')
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(leaf_fd, 65_537 - total)
            if not buf:
                break
            total += len(buf)
            if total > 65_536:
                raise ValueError('runner lock stamp exceeds size limit')
            chunks.append(buf)
        raw = b''.join(chunks)
    finally:
        if leaf_fd is not None:
            os.close(leaf_fd)
        for fd in reversed(dir_fds):
            os.close(fd)
    doc = parse_json(raw)
    return validate_toolchain_lock_stamp(doc, expected_lock_sha256=lock_sha256)


def check_toolchain(
    root: Path | str | None,
    *,
    revision: str | None = None,
    files: dict[str, bytes] | None = None,
    intent_spec: dict[str, Any] | None = None,
    recipes_dir: Path | str | None = None,
    engine_root: Path | str | None = None,
    run_smoke: bool = True,
    tools_base: Path | str | None = None,
    pdk_base: Path | str | None = None,
    search_path: str | None = None,
    skip_contract_crosscheck: bool = False,
) -> dict[str, Any]:
    """Verify declared PDK, tools, optional tools, and containers against the current environment."""
    eff_files = files
    if eff_files is None and revision is not None:
        if root is None:
            raise ValueError('root required when checking toolchain at revision')
        eff_files = Revision.at(Path(root), commit_sha(revision)).read_head()
    decl = _load_declaration_and_contract(
        None if eff_files is not None else root,
        files=eff_files,
        intent_spec=intent_spec,
        skip_contract_crosscheck=skip_contract_crosscheck,
    )
    recipes = load_recipes(recipes_dir, engine_root=engine_root)
    t_base = _effective_tools_base(tools_base)
    p_base = _effective_pdk_base(pdk_base)

    pdk_decl = decl['pdk']
    pdk_rec = recipes.get(f'pdk:{pdk_decl["recipe"]}')
    if pdk_rec is None:
        raise ValueError(f'unknown PDK recipe: {pdk_decl["recipe"]}')
    pdk_res = _probe_pdk(pdk_decl, pdk_rec, pdk_base=p_base, run_smoke=run_smoke)
    pdk_root_path = Path(pdk_res['path']) if pdk_res['path'] else None

    pdk_req_py_mods = dict(pdk_rec.get('required_tool_python_modules') or {})
    tool_results: list[dict[str, Any]] = []
    for t_entry in decl['tools']:
        t_rec = recipes.get(f'tool:{t_entry["id"]}')
        if t_rec is None:
            raise ValueError(f'unknown tool recipe: {t_entry["id"]}')
        eff_entry = dict(t_entry)
        pdk_needs_pymod = t_entry['id'] in pdk_req_py_mods and not bool(t_entry.get('python_module'))
        if pdk_needs_pymod and run_smoke:
            eff_entry['python_module'] = True
        t_res = _probe_tool(
            eff_entry, t_rec,
            tools_base=t_base, search_path=search_path,
            pdk_root=pdk_root_path, pdk_id=pdk_decl['id'], pdk_recipe=pdk_rec, run_smoke=run_smoke,
        )
        if pdk_needs_pymod:
            req_mod_name = pdk_req_py_mods[t_entry['id']]
            t_res['pdk_required_python_module'] = req_mod_name
            if not t_res['python_module_ok']:
                t_res['detail'] = (
                    f'{t_res["detail"]} '
                    f'[J-10: PDK {pdk_decl["recipe"]} の DRC/LVS は {req_mod_name} を必要とします — '
                    f'governance/toolchain.json の {t_entry["id"]} に "python_module": true を明記してください]'
                )
        tool_results.append(t_res)

    optional_results: list[dict[str, Any]] = []
    for o_entry in decl['optional']:
        o_rec = recipes.get(f'tool:{o_entry["id"]}')
        if o_rec is None:
            raise ValueError(f'unknown optional tool recipe: {o_entry["id"]}')
        res = _probe_tool(
            o_entry, o_rec,
            tools_base=t_base, search_path=search_path,
            pdk_root=pdk_root_path, pdk_id=pdk_decl['id'], pdk_recipe=pdk_rec, run_smoke=False,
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
        'optional_tools': {t['id']: t['detected'] if t['ok'] else None for t in optional_results},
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
    revision: str | None = None,
    recipes_dir: Path | str | None = None,
    engine_root: Path | str | None = None,
    lock_out: Path | str | None = None,
    tools_base: Path | str | None = None,
    pdk_base: Path | str | None = None,
    search_path: str | None = None,
) -> dict[str, Any]:
    """Compute a pinned `toolchain.lock.json` and human-readable install plan without mutating the system."""
    root_path = Path(root).resolve()
    rev_sha = commit_sha(revision) if revision is not None else None
    snap_files = Revision.at(root_path, rev_sha).read_head() if rev_sha is not None else None
    decl = _load_declaration_and_contract(
        None if snap_files is not None else root_path,
        files=snap_files,
    )
    recipes = load_recipes(recipes_dir, engine_root=engine_root)
    lock = compile_toolchain_lock(decl, recipes)
    chk = check_toolchain(
        None if snap_files is not None else root_path,
        files=snap_files,
        recipes_dir=recipes_dir,
        engine_root=engine_root,
        run_smoke=False,
        tools_base=tools_base,
        pdk_base=pdk_base,
        search_path=search_path,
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
    apt_deps: list[str] = []
    for pkg in (lock['pdk'].get('build_deps_apt') or []):
        if pkg not in apt_deps:
            apt_deps.append(pkg)
    for item in [*lock['tools'], *lock['optional']]:
        for pkg in (item.get('build_deps_apt') or []):
            if pkg not in apt_deps:
                apt_deps.append(pkg)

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
            all_flags = [*(item.get('readonly_flags') or []), *(item.get('docker_user_flags') or []), *(item.get('offline_flags') or [])]
            lines.append(
                f'  - {item["id"]} | {state_txt} | ~{item["estimated_size_mb"]} MB | {item["license"]}'
            )
            lines.append(f'    イメージ: {item["image_ref"]} ({", ".join(all_flags)})')
            for note in (item.get('compat_notes') or []):
                lines.append(f'    注記: {note}')
    if apt_deps:
        lines.append('')
        lines.append('[Required Build / Runtime System Packages (Ubuntu 24.04)]')
        lines.append(f'  sudo apt-get install -y --no-install-recommends {" ".join(apt_deps)}')
    lines.append('')
    lines.append(f'次の操作（管理者）: sudo bash tools/worker/provision-toolchain.sh --lock "{lock_path}" --install-deps --install-boot-mount')
    lines.append('sudo なし環境: ~/.local/bin・~/.ciel（ciel enable）・PRISM_PDK_BASE / PRISM_TOOLS_BASE の既存導入も自動検出します')
    lines.append(f'導入後の確認（prism-worker）: prism toolchain check --root "{root_path}"')

    out: dict[str, Any] = {
        'schema': 'prism.toolchain-plan/v1',
        'lock_path': str(lock_path),
        'lock_sha256': lock['lock_sha256'],
        'already_satisfied': chk['ok'],
        'build_deps_apt': apt_deps,
        'lock': lock,
        'check': {k: v for k, v in chk.items() if k != 'pdk_recipe'},
        'formatted_text': '\n'.join(lines),
    }
    if rev_sha is not None:
        out['revision'] = rev_sha
    return out


def resolve_oracle_toolchain_env(
    files: dict[str, bytes],
    *,
    recipes_dir: Path | str | None = None,
    engine_root: Path | str | None = None,
    tools_base: Path | str | None = None,
    pdk_base: Path | str | None = None,
    search_path: str | None = None,
) -> dict[str, Any] | None:
    """Resolve strict PDK/tool environment, clean PATH, `.spiceinit`, and provenance for `_exec_oracle` (G-06)."""
    if TOOLCHAIN_PATH not in files:
        return None
    chk = check_toolchain(
        None,
        files=files,
        recipes_dir=recipes_dir,
        engine_root=engine_root,
        run_smoke=False,
        tools_base=tools_base,
        pdk_base=pdk_base,
        search_path=search_path,
    )
    if not chk['ok']:
        raise ValueError('declared toolchain check failed before oracle execution:\n' + chk['formatted_text'])

    pdk_res = chk['pdk']
    pdk_rec = chk['pdk_recipe']
    pdk_id = str(pdk_res['id'])
    pdk_rev = str(pdk_res['detected_revision'] or pdk_res['required_revision'])
    raw_pdk_root = Path(str(pdk_res['path']))
    tvars_pre = _pdk_template_vars(pdk_rec, pdk_id, str(raw_pdk_root))
    env_pdk_root = _effective_pdk_root_for_env(raw_pdk_root, tvars_pre['pdk_subdir'])
    pdk_root = str(env_pdk_root)

    raw_dirs: list[str] = []
    py_paths: list[str] = []
    lib_dirs: list[str] = []
    for t in chk['tools']:
        bd = t.get('bin_dir')
        if isinstance(bd, str) and bd and bd not in raw_dirs:
            raw_dirs.append(bd)
        for pp in (t.get('extra_python_paths') or []):
            if pp not in py_paths:
                py_paths.append(pp)
        for ld in (t.get('extra_lib_dirs') or []):
            if ld not in lib_dirs:
                lib_dirs.append(ld)
    for o in chk['optional']:
        if o.get('ok'):
            bd = o.get('bin_dir')
            if isinstance(bd, str) and bd and bd not in raw_dirs:
                raw_dirs.append(bd)
    # Order PATH by specificity so custom/user tool directories (e.g. /opt/prism-tools,
    # ~/.local/bin, venv) always take precedence over generic system directories (/usr/local/bin,
    # /usr/bin, /bin) regardless of tool declaration order in governance/toolchain.json (F-15).
    local_sys = {'/usr/local/bin', '/usr/local/sbin'}
    base_sys = {'/usr/bin', '/bin', '/usr/sbin', '/sbin'}
    tier_custom = [d for d in raw_dirs if d not in local_sys and d not in base_sys]
    tier_local = [d for d in raw_dirs if d in local_sys]
    tier_base = [d for d in raw_dirs if d in base_sys]
    seen_dirs: list[str] = []
    for d in (*tier_custom, *tier_local, *tier_base, '/usr/bin', '/bin'):
        if d not in seen_dirs:
            seen_dirs.append(d)

    extra_env: dict[str, str] = {
        'PRISM_PDK_ROOT': pdk_root,
        'PRISM_PDK_ID': pdk_id,
        'PRISM_PDK_REVISION': pdk_rev,
    }
    tvars = _pdk_template_vars(pdk_rec, pdk_id, pdk_root)
    tvars['pdk_revision'] = pdk_rev
    for k, v_tpl in (pdk_rec.get('env_vars') or {}).items():
        if isinstance(k, str) and isinstance(v_tpl, str):
            extra_env[k] = v_tpl.format(**tvars)
    magic_prelude = pdk_rec.get('magic_batch_prelude')
    if isinstance(magic_prelude, str) and magic_prelude.strip():
        extra_env['PRISM_MAGIC_PRELUDE'] = magic_prelude.strip()
    if py_paths:
        extra_env['PYTHONPATH'] = os.pathsep.join(py_paths)
    if lib_dirs:
        extra_env['LD_LIBRARY_PATH'] = os.pathsep.join(lib_dirs)

    # Only the version-specific prefix under the administrator's tool store.
    # PATH may also contain /usr/bin, a home directory, or a symlink.
    store = _effective_tools_base(tools_base).resolve()
    prefixes = []
    for bd in raw_dirs:
        bin_path = Path(bd).resolve()
        if (bin_path.name == 'bin' and bin_path.parent.parent.parent == store
                and bin_path.parent.parent.name in chk['provenance']['tools'].keys() | chk['provenance']['optional_tools'].keys()):
            prefixes.append(str(bin_path.parent))
    from hashlib import file_digest
    from prism_core.canonical import digest

    def content_hash(path):
        with path.open('rb') as stream:
            return file_digest(stream, 'sha256').hexdigest()

    # Version banners cannot identify a patched tool or a replaced shared library.
    inputs = {Path(t['path']) for t in [*chk['tools'], *chk['optional']] if t.get('ok') and t.get('path')}
    for directory in set(prefixes + list(py_paths) + list(lib_dirs)):
        for path in Path(directory).rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
                inputs.add(path)
    chk['provenance']['runtime_files_sha256'] = digest(
        {str(path): content_hash(path) for path in inputs if path.is_file()})
    return {
        'readonly_prefixes': sorted(set(prefixes)),
        'env': extra_env,
        'path': os.pathsep.join(seen_dirs),
        'spiceinit': render_spiceinit(pdk_rec, pdk_id, pdk_root),
        'provenance': chk['provenance'],
    }


def verify_measurement_toolchain_provenance(
    measurement: dict[str, Any],
    expected_provenance: dict[str, Any] | None,
    *,
    require_provenance: bool = False,
) -> None:
    """Reject results measured with a different or incomplete PDK revision / tool version than declared (G-06/RC-05/F3-01)."""
    if expected_provenance is None:
        return
    reported = measurement.get('toolchain_provenance')
    if reported is None:
        if require_provenance:
            raise ValueError('measurement missing required toolchain_provenance for active toolchain')
        return
    if not isinstance(reported, dict):
        raise ValueError('oracle measurement toolchain_provenance must be an object')
    if require_provenance and not reported:
        raise ValueError('measurement toolchain_provenance must not be empty for active toolchain')

    exp_pdk_id = expected_provenance.get('pdk_id')
    rep_pdk_id = reported.get('pdk_id')
    if require_provenance and exp_pdk_id:
        if not isinstance(rep_pdk_id, str) or not rep_pdk_id.strip():
            raise ValueError('measurement toolchain_provenance missing required pdk_id')
    if rep_pdk_id and exp_pdk_id and rep_pdk_id != exp_pdk_id:
        raise ValueError(f'measurement PDK id mismatch: {rep_pdk_id} != {exp_pdk_id}')

    exp_pdk_rev = expected_provenance.get('pdk_revision')
    rep_pdk_rev = reported.get('pdk_revision')
    if require_provenance and exp_pdk_rev:
        if not isinstance(rep_pdk_rev, str) or not rep_pdk_rev.strip():
            raise ValueError('measurement toolchain_provenance missing required pdk_revision')
    if rep_pdk_rev and exp_pdk_rev and rep_pdk_rev != exp_pdk_rev:
        raise ValueError(f'measurement PDK revision mismatch: {rep_pdk_rev} != {exp_pdk_rev}')

    exp_tools = expected_provenance.get('tools') or {}
    rep_tools = reported.get('tools')
    if require_provenance and isinstance(exp_tools, dict) and exp_tools:
        if not isinstance(rep_tools, dict):
            raise ValueError('measurement toolchain_provenance missing required tools map')
        for tid, exp_info in exp_tools.items():
            exp_ver = exp_info.get('version') if isinstance(exp_info, dict) else str(exp_info or '')
            if not exp_ver:
                continue
            if tid not in rep_tools:
                raise ValueError(f'measurement toolchain_provenance missing required tool: {tid}')
            info = rep_tools[tid]
            rep_ver = info.get('version') if isinstance(info, dict) else (info if isinstance(info, str) else '')
            if not isinstance(rep_ver, str) or not rep_ver.strip():
                raise ValueError(f'measurement toolchain_provenance missing version for tool: {tid}')
            if rep_ver != exp_ver:
                raise ValueError(f'measurement tool version mismatch for {tid}: {rep_ver} != {exp_ver}')
    elif isinstance(rep_tools, dict):
        for tid, info in rep_tools.items():
            if tid not in exp_tools:
                continue
            rep_ver = info.get('version') if isinstance(info, dict) else str(info)
            exp_ver = exp_tools[tid].get('version') if isinstance(exp_tools[tid], dict) else str(exp_tools[tid])
            if rep_ver and exp_ver and rep_ver != exp_ver:
                raise ValueError(f'measurement tool version mismatch for {tid}: {rep_ver} != {exp_ver}')
