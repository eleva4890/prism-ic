#!/usr/bin/env python3
"""GitHub Actions parity preflight harness for PRISM Core.

Mirrors the checks and failure modes of `.github/workflows/regression.yml`
without touching developer credentials, global configs, or remote services.
Zero third-party dependencies.
"""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parents[4]
CLI_DIR = REPO_ROOT / 'packages' / 'prism-cli'
PI_DIR = REPO_ROOT / 'packages' / 'pi-extension'
CI_PI_MODULES = REPO_ROOT / 'ci' / 'pi' / 'node_modules'

# Mirrors `.github/workflows/regression.yml` detect-legacy job regex exactly.
LEGACY_REGEX = re.compile(
    r'^(packages/prism-cli/tests_legacy/'
    r'|packages/prism-cli/adapters/(undine|mock)/'
    r'|packages/prism-cli/prism_core/(canonical|dag|budget|gates|hg1|dac|bank_|buffer_bank|sensor|tt_origin|hg2|hg2_ci|l1|search|atomic)'
    r'|packages/prism-cli/prism_runtime/(git_snapshot|release|dac_|bank_|tt_|undine_|hg2_ci|hg2_rehearsal|hg2_review|hg2_measure|hg2_originals|eco|search|work_pr|reviews|ci|audit)'
    r'|ci/undine/'
    r'|tools/yubikey/(test_hg2_ceremony|e2e)\.py'
    r'|tools/run_tests_parallel\.py'
    r'|\.github/workflows/regression\.yml)'
)

PIPEFAIL_SHA_RE = re.compile(r'\b(?:echo|printf)\b[^|\n]*\|\s*(?:/usr/bin/)?sha256sum\b')
# Known non-shared / intentionally ignored os.open call sites can be documented here if ever needed.
ALLOWED_OS_OPEN_NO_CHMOD: frozenset[tuple[str, str]] = frozenset()
# Existing GitHub Actions workflow lines that invoke the real /usr/bin/sha256sum (always drains stdin).
# Any *new* echo/printf | sha256sum pipeline in .sh scripts or workflows will fail closed.
ALLOWED_WORKFLOW_SHA_PIPES: frozenset[str] = frozenset({
    '.github/workflows/regression.yml:echo "320f18e7d58271d95fced740522b5a5ed41b85b2af5bf0e8ab9a8dbc380e450a  $archive" | sha256sum -c -',
    '.github/workflows/regression.yml:echo "023070a287cd8cccd71515fedc843f1985bf96c436b7effaecce67290e7e0757  $cache_dir/actionlint.tar.gz" | sha256sum -c -',
    '.github/workflows/regression.yml:echo "eadf78f4dfcb1a271f47a9be5e38d124dffe9d4fea74956fab34e8c3e322a854  $cache_dir/shellcheck_0.9.0-1_amd64.deb" | sha256sum -c -',
})


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, status: str, name: str, detail: str = '') -> None:
        self.rows.append((status, name, detail))
        suffix = f' — {detail}' if detail else ''
        print(f'[{status:7s}] {name}{suffix}', flush=True)

    @property
    def failed(self) -> bool:
        return any(s == 'FAIL' for s, _, _ in self.rows)

    def summary(self) -> None:
        counts = {'PASS': 0, 'SKIPPED': 0, 'FAIL': 0}
        for s, _, _ in self.rows:
            counts[s] = counts.get(s, 0) + 1
        print('\n=== PRISM CI Preflight Summary ===')
        print(f"PASS={counts['PASS']}  SKIPPED={counts['SKIPPED']}  FAIL={counts['FAIL']}")
        for status, name, detail in self.rows:
            if status != 'PASS':
                print(f'  [{status}] {name}: {detail}')


def _find_toolchain_bin() -> Path | None:
    env_dir = os.environ.get('TOOLCHAIN_DIR')
    candidates = [
        Path(env_dir) / 'venv' / 'bin' if env_dir else None,
        REPO_ROOT.parent / '.toolchain' / 'venv' / 'bin',
    ]
    for cand in candidates:
        if cand is not None and (cand / 'ruff').is_file() and (cand / 'mypy').is_file():
            return cand
    return None


def _find_lean_bin() -> Path | None:
    env_dir = os.environ.get('TOOLCHAIN_DIR')
    candidates = [
        Path(env_dir) / 'lean-4.14.0-linux' / 'bin' if env_dir else None,
        REPO_ROOT.parent / '.toolchain' / 'lean-4.14.0-linux' / 'bin',
    ]
    for cand in candidates:
        if cand is not None and (cand / 'lean').is_file():
            return cand
    if shutil.which('lean'):
        return Path(str(shutil.which('lean'))).parent
    return None


def _find_cli_python() -> Path:
    venv_py = CLI_DIR / '.venv' / 'bin' / 'python'
    if venv_py.is_file():
        return venv_py
    return Path(sys.executable)


def _git_lines(*args: str) -> list[str]:
    proc = subprocess.run(
        ['git', *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _changed_files(base: str) -> list[str]:
    names: set[str] = set()
    if subprocess.run(['git', 'rev-parse', '--verify', f'{base}^{{commit}}'], cwd=REPO_ROOT, capture_output=True).returncode == 0:
        names.update(_git_lines('diff', '--name-only', base, 'HEAD'))
    names.update(_git_lines('diff', '--name-only'))
    names.update(_git_lines('diff', '--cached', '--name-only'))
    names.update(_git_lines('ls-files', '--others', '--exclude-standard'))
    return sorted(names)


def _taskset_prefix() -> list[str]:
    if shutil.which('taskset'):
        # Check whether CPU 0,1 affinity is permitted in the current container/sandbox.
        probe = subprocess.run(['taskset', '-c', '0,1', 'true'], capture_output=True)
        if probe.returncode == 0:
            return ['taskset', '-c', '0,1']
    return []


def _hermetic_env(
    tmp_home: Path,
    tmp_gh: Path,
    toolchain_bin: Path | None,
    lean_bin: Path | None = None,
) -> dict[str, str]:
    path_parts = []
    if toolchain_bin is not None:
        path_parts.append(str(toolchain_bin))
    if lean_bin is not None:
        path_parts.append(str(lean_bin))
    # Intentionally omit packages/prism-cli/.venv/bin to match GitHub Actions PATH.
    path_parts.extend(['/usr/local/bin', '/usr/bin', '/bin'])
    # Force Git to reject implicit passwd/hostname author synthesis (matches ubuntu-24.04 CI runners
    # where ~/.gitconfig is absent and runner's GECOS full name is empty).
    gitconfig = tmp_home / '.gitconfig'
    if not gitconfig.exists():
        gitconfig.write_text('[user]\n\tuseConfigOnly = true\n', encoding='utf-8')
    real_home = Path.home()
    env: dict[str, str] = {
        'PATH': ':'.join(path_parts),
        'HOME': str(tmp_home),
        'GH_CONFIG_DIR': str(tmp_gh),
        'LANG': 'C.UTF-8',
        'LC_ALL': 'C.UTF-8',
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_CONFIG_NOSYSTEM': '1',
        'TERM': 'dumb',
    }
    # Preserve read-only caches so offline npm/uv checks still resolve cached artifacts.
    npm_cache = os.environ.get('npm_config_cache') or str(real_home / '.npm')
    if Path(npm_cache).is_dir():
        env['npm_config_cache'] = npm_cache
    uv_cache = os.environ.get('UV_CACHE_DIR') or str(real_home / '.cache' / 'uv')
    if Path(uv_cache).is_dir():
        env['UV_CACHE_DIR'] = uv_cache
    if (real_home / '.cache' / 'pip').is_dir():
        env['PIP_CACHE_DIR'] = str(real_home / '.cache' / 'pip')
    return env


def _run(
    cmd: list[str],
    *,
    cwd: Path = REPO_ROOT,
    env: dict[str, str] | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def _tail(text: str, lines: int = 25) -> str:
    rows = text.strip().splitlines()
    return '\n'.join(rows[-lines:])


def check_static_and_parity(report: Report, toolchain_bin: Path | None) -> None:
    env = dict(os.environ)
    if toolchain_bin is not None:
        env['PATH'] = f"{toolchain_bin}:{env.get('PATH', '/usr/bin:/bin')}"

    proc = _run(['bash', 'tools/check-static.sh'], env=env, timeout=180)
    if proc.returncode == 0:
        report.add('PASS', 'static:tools/check-static.sh')
    else:
        report.add('FAIL', 'static:tools/check-static.sh', _tail(proc.stdout + '\n' + proc.stderr))

    uv_bin = shutil.which('uv', path=env['PATH'])
    if uv_bin:
        uv_proc = _run([uv_bin, 'lock', '--check'], cwd=CLI_DIR, env=env, timeout=60)
        if uv_proc.returncode == 0:
            report.add('PASS', 'static:uv-lock')
        else:
            report.add('FAIL', 'static:uv-lock', _tail(uv_proc.stdout + '\n' + uv_proc.stderr))
    else:
        report.add('SKIPPED', 'static:uv-lock', 'uv not found on PATH')

    # Verify bundled toolchain recipe parity (mirrors verify-recipes.yml).
    repo_recipes = REPO_ROOT / 'toolchains' / 'recipes'
    pkg_recipes = CLI_DIR / 'prism_runtime' / 'toolchain_recipes'
    r_map = {p.relative_to(repo_recipes).as_posix(): p.read_bytes() for p in sorted(repo_recipes.rglob('*.json'))}
    p_map = {p.relative_to(pkg_recipes).as_posix(): p.read_bytes() for p in sorted(pkg_recipes.rglob('*.json'))}
    if r_map == p_map:
        report.add('PASS', 'static:recipe-parity', f'{len(r_map)} JSON recipes match')
    else:
        report.add('FAIL', 'static:recipe-parity', 'toolchains/recipes differs from prism_runtime/toolchain_recipes')

    # Whitespace check (tolerate pre-existing CRLF only under ci/pi/).
    diff1 = _run(['git', 'diff', '--check', '--', ':!ci/pi/*'])
    diff2 = _run(['git', '-c', 'core.whitespace=cr-at-eol', 'diff', '--check', '--', 'ci/pi/'])
    if diff1.returncode == 0 and diff2.returncode == 0:
        report.add('PASS', 'static:git-diff-check')
    else:
        report.add('FAIL', 'static:git-diff-check', _tail(diff1.stdout + diff1.stderr + diff2.stdout + diff2.stderr))


def _scan_pipefail_sha_pipes() -> list[str]:
    findings: list[str] = []
    targets: list[Path] = []
    for rel in _git_lines('ls-files', '*.sh', '.github/workflows/*.yml', 'tools/worker/*'):
        p = REPO_ROOT / rel
        if p.is_file() and (p.suffix in {'.sh', '.yml'} or p.name.startswith('guest-')):
            targets.append(p)
    for path in targets:
        try:
            text = path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        if 'pipefail' not in text and path.suffix != '.yml':
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.lstrip()
            if stripped.startswith('#'):
                continue
            if PIPEFAIL_SHA_RE.search(line):
                rel_key = f'{path.relative_to(REPO_ROOT).as_posix()}:{stripped}'
                if rel_key in ALLOWED_WORKFLOW_SHA_PIPES:
                    continue
                findings.append(f'{path.relative_to(REPO_ROOT)}:{lineno}: {stripped}')
    return findings


def _int_literal(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    return None


def _func_has_chmod(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in {'fchmod', 'chmod'}:
                return True
            if isinstance(node.func, ast.Name) and node.func.id in {'fchmod', 'chmod'}:
                return True
    return False


def _scan_os_open_umask_hazards() -> list[str]:
    findings: list[str] = []
    runtime_dir = CLI_DIR / 'prism_runtime'
    for path in sorted(runtime_dir.glob('*.py')):
        rel = path.relative_to(REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if (rel, node.name) in ALLOWED_OS_OPEN_NO_CHMOD:
                continue
            has_chmod = _func_has_chmod(node)
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Call):
                    continue
                is_os_open = (
                    isinstance(sub.func, ast.Attribute)
                    and isinstance(sub.func.value, ast.Name)
                    and sub.func.value.id == 'os'
                    and sub.func.attr == 'open'
                )
                if not is_os_open or len(sub.args) < 3:
                    continue
                mode = _int_literal(sub.args[2])
                if mode is not None and (mode & 0o077) != 0 and not has_chmod:
                    findings.append(
                        f'{rel}:{sub.lineno} ({node.name}): os.open mode={oct(mode)} without fchmod/chmod (umask 0o077 strips group/other bits)'
                    )
    return findings


def _run_umask_probe(cli_python: Path, tmp_home: Path, tmp_gh: Path, toolchain_bin: Path | None) -> subprocess.CompletedProcess[str]:
    probe = r'''
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'packages' / 'prism-cli'))
from prism_runtime import approval, epoch_transition

os.umask(0o077)
with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    rev_path = base / 'revocations.json'
    approval._merge_revocation_list(rev_path, mode=0o644, payloads=set(), decisions=set(), subjects=set())
    lock_path = approval._revocation_lock_path(rev_path)
    rev_mode = rev_path.stat().st_mode & 0o777
    lock_mode = lock_path.stat().st_mode & 0o777
    assert rev_mode == 0o644, f'rev_path mode={oct(rev_mode)} expected 0o644'
    assert lock_mode == 0o644, f'lock_path mode={oct(lock_mode)} expected 0o644'

    chip = base / 'chip'
    chip.mkdir()
    import subprocess
    subprocess.run(['git', 'init', '-q', str(chip)], check=True)
    out_json = base / 'ext.json'
    epoch_transition._write_external_json(chip, out_json, {'ok': True})
    ext_mode = out_json.stat().st_mode & 0o777
    assert ext_mode == 0o644, f'ext_json mode={oct(ext_mode)} expected 0o644'
print('UMASK_077_PROBE_OK')
'''
    return _run(
        [str(cli_python), '-I', '-B', '-c', probe],
        env=_hermetic_env(tmp_home, tmp_gh, toolchain_bin),
        timeout=30,
    )


def check_structural_hazards(report: Report, cli_python: Path, tmp_home: Path, tmp_gh: Path, toolchain_bin: Path | None) -> None:
    pipe_hits = _scan_pipefail_sha_pipes()
    if pipe_hits:
        report.add('FAIL', 'hazard:pipefail-sigpipe', '; '.join(pipe_hits))
    else:
        report.add('PASS', 'hazard:pipefail-sigpipe', 'no echo/printf | sha256sum pipes')

    umask_hits = _scan_os_open_umask_hazards()
    if umask_hits:
        report.add('FAIL', 'hazard:os-open-umask', '; '.join(umask_hits))
    else:
        report.add('PASS', 'hazard:os-open-umask', 'no un-chmodded public os.open()')

    uid_script = REPO_ROOT / 'ci' / 'uid_handoff.py'
    try:
        py_compile.compile(str(uid_script), doraise=True)
        report.add('PASS', 'hazard:uid-handoff-compile')
    except py_compile.PyCompileError as exc:
        report.add('FAIL', 'hazard:uid-handoff-compile', str(exc))

    probe_proc = _run_umask_probe(cli_python, tmp_home, tmp_gh, toolchain_bin)
    if probe_proc.returncode == 0 and 'UMASK_077_PROBE_OK' in probe_proc.stdout:
        report.add('PASS', 'hazard:umask-077-probe')
    else:
        report.add('FAIL', 'hazard:umask-077-probe', _tail(probe_proc.stdout + '\n' + probe_proc.stderr))

    herm_env = _hermetic_env(tmp_home, tmp_gh, toolchain_bin)
    with tempfile.TemporaryDirectory(prefix='prism-git-id-probe-') as git_td:
        init_proc = _run(['git', 'init', '-q', git_td], env=herm_env, timeout=15)
        id_proc = (
            _run(['git', '-C', git_td, 'commit', '--allow-empty', '-m', 'probe'], env=herm_env, timeout=15)
            if init_proc.returncode == 0
            else init_proc
        )
    if init_proc.returncode == 0 and id_proc.returncode == 128:
        report.add('PASS', 'hazard:git-identity-hermetic', 'unconfigured git commit fails with rc=128')
    else:
        report.add(
            'FAIL',
            'hazard:git-identity-hermetic',
            f'expected rc=128 for unconfigured git commit, got init={init_proc.returncode} commit={id_proc.returncode}: {_tail(id_proc.stderr, 10)}',
        )

    if shutil.which('bwrap'):
        bwrap_proc = _run(
            [
                'bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
                '--ro-bind', '/usr', '/usr', '--ro-bind', '/lib', '/lib', '--ro-bind', '/lib64', '/lib64',
                '--proc', '/proc', '--dev', '/dev', '--', '/usr/bin/true',
            ],
            env={'PATH': '/usr/bin:/bin'},
            timeout=15,
        )
        if bwrap_proc.returncode == 0:
            report.add('PASS', 'hazard:bwrap-probe')
        else:
            report.add('FAIL', 'hazard:bwrap-probe', _tail(bwrap_proc.stderr))
    else:
        report.add('SKIPPED', 'hazard:bwrap-probe', 'bwrap not installed')


def check_core_python_and_stress(
    report: Report,
    cli_python: Path,
    herm_env: dict[str, str],
    changed: list[str],
    stress_runs: int,
) -> None:
    prefix = _taskset_prefix()
    affinity = 'taskset 0,1' if prefix else 'unpinned CPU'
    t0 = time.monotonic()
    cmd = [*prefix, str(cli_python), '../../tools/run_tests_parallel.py', '--dir', 'tests', '--workers', '4']
    proc = _run(cmd, cwd=CLI_DIR, env=herm_env, timeout=300)
    dt = time.monotonic() - t0
    if proc.returncode == 0:
        summary_line = _tail(proc.stdout, 1)
        report.add('PASS', f'tests:core-python ({affinity})', f'{dt:.1f}s | {summary_line}')
    else:
        report.add('FAIL', f'tests:core-python ({affinity})', _tail(proc.stdout + '\n' + proc.stderr, 40))

    changed_tests = [
        p for p in changed
        if re.fullmatch(r'packages/prism-cli/tests/test_[^/]+\.py', p) and (REPO_ROOT / p).is_file()
    ]
    if not changed_tests or stress_runs <= 0:
        report.add('SKIPPED', 'tests:stress-replay', 'no modified core test_*.py files vs base')
        return

    for rel in changed_tests:
        mod = Path(rel).stem
        tests_dir = CLI_DIR / 'tests'
        stress_env = dict(herm_env)
        stress_env['PYTHONPATH'] = f'{CLI_DIR}:{tests_dir}'

        def _run_one(_idx: int, _mod: str = mod, _env: dict[str, str] = stress_env) -> tuple[int, str]:
            p = _run([*prefix, str(cli_python), '-m', 'unittest', _mod], cwd=tests_dir, env=_env, timeout=120)
            return p.returncode, p.stdout + p.stderr

        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(_run_one, range(stress_runs)))
        bad = [r for r in results if r[0] != 0]
        if bad:
            report.add('FAIL', f'tests:stress-replay:{mod}', f'{len(bad)}/{stress_runs} failed:\n{_tail(bad[0][1])}')
        else:
            report.add('PASS', f'tests:stress-replay:{mod}', f'{stress_runs}/{stress_runs} PASS ({affinity})')


def check_lean(report: Report, herm_env: dict[str, str]) -> None:
    lean_bin = _find_lean_bin()
    if lean_bin is None:
        report.add('SKIPPED', 'lean4:formal-proofs', 'lean 4.14.0 not found')
        return
    env = dict(herm_env)
    env['PATH'] = f"{lean_bin}:{env['PATH']}"

    def _run_pkg(pkg: str) -> tuple[str, int, str]:
        p = _run(['/usr/bin/python3.12', '-I', '-B', f'formal/{pkg}/check.py'], env=env, timeout=300)
        return pkg, p.returncode, p.stdout + p.stderr

    pkgs = ('hg1', 'hg2', 'budget', 'dag')
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(_run_pkg, pkgs))
    bad = [r for r in results if r[1] != 0]
    if bad:
        detail = '; '.join(f'{pkg}: {_tail(out, 10)}' for pkg, _, out in bad)
        report.add('FAIL', 'lean4:formal-proofs', detail)
    else:
        report.add('PASS', 'lean4:formal-proofs', 'hg1, hg2, budget, dag')


def check_pi_extension(report: Report, herm_env: dict[str, str], cli_python: Path) -> None:
    if not CI_PI_MODULES.is_dir():
        report.add('SKIPPED', 'pi-extension', 'ci/pi/node_modules missing')
        return
    env = dict(herm_env)
    env['PI_OFFLINE'] = '1'
    env['npm_config_offline'] = 'true'
    env['PI_NODE_MODULES'] = str(CI_PI_MODULES)
    env['PATH'] = f"{cli_python.parent}:{env['PATH']}"
    env['PRISM_CLI'] = str(cli_python.parent / 'prism')

    steps = (
        ('bash-n', ['bash', '-n', 'start.sh']),
        ('npm-test', ['npm', 'test']),
        ('typecheck', ['npm', 'run', 'typecheck', '--', '--baseUrl', str(CI_PI_MODULES)]),
        ('host-mjs', ['node', 'tests/host.mjs']),
    )
    for label, cmd in steps:
        proc = _run(cmd, cwd=PI_DIR, env=env, timeout=180)
        if proc.returncode == 0:
            report.add('PASS', f'pi-extension:{label}')
        else:
            report.add('FAIL', f'pi-extension:{label}', _tail(proc.stdout + '\n' + proc.stderr, 30))


def check_legacy(report: Report, cli_python: Path, herm_env: dict[str, str]) -> None:
    prefix = _taskset_prefix()
    for label, target in (
        ('legacy:tests_legacy', 'tests_legacy'),
        ('legacy:ci-undine', '../../ci/undine'),
    ):
        proc = _run(
            [*prefix, str(cli_python), '../../tools/run_tests_parallel.py', '--dir', target, '--pythonpath', 'tests_legacy:tests', '--workers', '4'],
            cwd=CLI_DIR,
            env=herm_env,
            timeout=300,
        )
        if proc.returncode == 0:
            report.add('PASS', label, _tail(proc.stdout, 1))
        else:
            report.add('FAIL', label, _tail(proc.stdout + '\n' + proc.stderr, 35))


def check_yubikey(report: Report, herm_env: dict[str, str]) -> None:
    yk_dir = REPO_ROOT / '.artifacts' / 'yubikey'
    wheels_dir = yk_dir / 'wheels'
    ca_dir = yk_dir / 'ca'
    if not (wheels_dir.is_dir() and any(wheels_dir.glob('*.whl')) and ca_dir.is_dir()):
        report.add(
            'SKIPPED',
            'yubikey:core+e2e+ceremony',
            '.artifacts/yubikey not staged (stage once with: /usr/bin/python3.12 -I -B tools/yubikey/prepare.py --hg1)',
        )
        return
    with tempfile.TemporaryDirectory(prefix='prism-yk-venv-') as td:
        venv_dir = Path(td) / 'verifier'
        m9_dir = Path(td) / 'm9'
        v_py = venv_dir / 'bin' / 'python'
        mk = _run(['/usr/bin/python3.12', '-I', '-m', 'venv', '--system-site-packages', str(venv_dir)], env=herm_env, timeout=60)
        if mk.returncode != 0:
            report.add('FAIL', 'yubikey:venv', _tail(mk.stderr))
            return
        whls = [str(p) for p in sorted(wheels_dir.glob('*.whl'))]
        inst = _run([str(v_py), '-I', '-m', 'pip', '--isolated', 'install', '--no-index', '--no-deps', *whls], env=herm_env, timeout=60)
        if inst.returncode != 0:
            report.add('FAIL', 'yubikey:pip-install', _tail(inst.stdout + '\n' + inst.stderr))
            return
        core = _run(
            [
                str(v_py), '-I', '-B', 'tools/run_tests_parallel.py', '--files',
                'tools/yubikey/test_probe.py', 'tools/yubikey/test_hg1.py',
                'tools/yubikey/test_hg2_display.py', 'tools/yubikey/test_acceptance.py',
                '--workers', '4',
            ],
            env=herm_env,
            timeout=180,
        )
        report.add('PASS' if core.returncode == 0 else 'FAIL', 'yubikey:core', _tail(core.stdout + core.stderr, 1 if core.returncode == 0 else 25))
        e2e = _run([str(v_py), '-IB', 'tools/yubikey/e2e.py', str(m9_dir)], env=herm_env, timeout=180)
        report.add('PASS' if e2e.returncode == 0 else 'FAIL', 'yubikey:e2e-a', _tail(e2e.stdout + e2e.stderr, 1 if e2e.returncode == 0 else 25))
        cer = _run(
            [str(v_py), '-I', '-B', 'tools/run_tests_parallel.py', '--files', 'tools/yubikey/test_hg2_ceremony.py', '--workers', '4'],
            env=herm_env,
            timeout=180,
        )
        report.add('PASS' if cer.returncode == 0 else 'FAIL', 'yubikey:hg2-ceremony', _tail(cer.stdout + cer.stderr, 1 if cer.returncode == 0 else 25))


def _extract_bootstrap_pins(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding='utf-8')
    pins = dict(re.findall(r'^export PRISM_(ENGINE|CI)_SHA=([0-9a-f]{40})$', text, re.M))
    if set(pins) != {'ENGINE', 'CI'}:
        raise ValueError(f'{path.name} missing PRISM_ENGINE_SHA or PRISM_CI_SHA')
    return pins['ENGINE'], pins['CI']


def check_release_pins(report: Report, cli_python: Path, herm_env: dict[str, str]) -> None:
    try:
        en_eng, en_ci = _extract_bootstrap_pins(REPO_ROOT / 'BOOTSTRAP.md')
        ja_eng, ja_ci = _extract_bootstrap_pins(REPO_ROOT / 'BOOTSTRAP.ja.md')
    except ValueError as exc:
        report.add('FAIL', 'release:bootstrap-pins', str(exc))
        return
    if (en_eng, en_ci) != (ja_eng, ja_ci):
        report.add('FAIL', 'release:bootstrap-pins', f'EN ({en_eng}, {en_ci}) != JA ({ja_eng}, {ja_ci})')
        return
    for a, b, label in ((en_eng, en_ci, 'ENGINE->CI'), (en_ci, 'HEAD', 'CI->HEAD')):
        chk = _run(['git', '--no-replace-objects', 'merge-base', '--is-ancestor', a, b])
        if chk.returncode != 0:
            report.add('FAIL', 'release:ancestry', f'{label} failed ({a} not ancestor of {b})')
            return
    report.add('PASS', 'release:bootstrap-pins', f'ENGINE={en_eng[:7]} CI={en_ci[:7]}')

    verify_code = f'''
import json, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'packages' / 'prism-cli'))
from prism_runtime import release

root = Path.cwd().resolve()
eng, ci = {en_eng!r}, {en_ci!r}
release.workflow(root, eng, ci)
with tempfile.TemporaryDirectory(prefix='prism-preflight-rel-') as td:
    td_p = Path(td)
    chip = td_p / 'mock-chip'
    chip.mkdir()
    scratch = td_p / 'ext-scratch'
    scratch.mkdir()
    release.verify_local(chip, root, eng, ci)
    release.extensions(root, eng, scratch)
    prism_bin = str(Path(sys.executable).parent / 'prism')
    subprocess.run([prism_bin, 'init', '--root', str(chip), '--mode', 'mock', '--ci-sha', ci, '--json'], check=True, stdout=subprocess.DEVNULL)
    subprocess.run([prism_bin, 'sync', '--check', '--root', str(chip), '--ci-sha', ci, '--json'], check=True, stdout=subprocess.DEVNULL)
    doc = subprocess.run([
        prism_bin, 'doctor', '--root', str(chip), '--strict', '--mode', 'mock',
        '--engine-root', str(root), '--engine-sha', eng, '--ci-sha', ci, '--json',
    ], capture_output=True, text=True, check=True)
    rep = json.loads(doc.stdout)
    checks = {{c['name']: c['status'] for c in rep['checks']}}
    assert rep['ok'] and rep['strict'] and not rep['can_promote'], rep
    for key in ('pi', 'workflow_host', 'prism_extension', 'entrypoints', 'engine', 'dependencies', 'ci_pin', 'workflow', 'sync'):
        assert checks[key] == 'PASS', f'{{key}}={{checks[key]}}'
print('RELEASE_PIN_DOCTOR_OK')
'''
    # `prism doctor` launches `pi` offline from ci/pi/node_modules/.bin and lets Pi resolve
    # its own configured credentials from the user's HOME (we never read or copy them).
    env = dict(herm_env)
    env['HOME'] = str(Path.home())
    pi_bin = CI_PI_MODULES / '.bin'
    if pi_bin.is_dir():
        env['PATH'] = f"{pi_bin}:{env['PATH']}"
    env['PI_OFFLINE'] = '1'
    env['npm_config_offline'] = 'true'
    proc = _run([str(cli_python), '-c', verify_code], env=env, timeout=180)
    if proc.returncode == 0 and 'RELEASE_PIN_DOCTOR_OK' in proc.stdout:
        report.add('PASS', 'release:verify-local-and-doctor')
    else:
        report.add('FAIL', 'release:verify-local-and-doctor', _tail(proc.stdout + '\n' + proc.stderr, 30))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='PRISM GitHub Actions parity preflight harness')
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument('--fast', action='store_true', help='Static + hazard scan + core suite + stress replay (default)')
    mode_group.add_argument('--full', action='store_true', help='Pre-PR gate: adds Lean 4, Pi extension, and conditional legacy')
    mode_group.add_argument('--release', action='store_true', help='Pre-release/tag gate: runs everything + release pin chain')
    parser.add_argument('--base', default='main', help='Base Git ref for diff/stress/detect-legacy (default: main)')
    parser.add_argument('--stress-runs', type=int, default=12, help='Stress replay count for modified core test_*.py files')
    args = parser.parse_args(argv)

    mode = 'release' if args.release else ('full' if args.full else 'fast')
    print(f'=== PRISM CI Preflight ({mode}, base={args.base}) ===', flush=True)

    toolchain_bin = _find_toolchain_bin()
    cli_python = _find_cli_python()
    changed = _changed_files(args.base)
    legacy_triggered = bool(args.release or any(LEGACY_REGEX.search(p) for p in changed))

    report = Report()
    with tempfile.TemporaryDirectory(prefix='prism-ci-home-') as tmp_h, tempfile.TemporaryDirectory(prefix='prism-ci-gh-') as tmp_g:
        tmp_home, tmp_gh = Path(tmp_h), Path(tmp_g)
        herm_env = _hermetic_env(tmp_home, tmp_gh, toolchain_bin)

        check_static_and_parity(report, toolchain_bin)
        check_structural_hazards(report, cli_python, tmp_home, tmp_gh, toolchain_bin)
        check_core_python_and_stress(report, cli_python, herm_env, changed, args.stress_runs)

        if mode in {'full', 'release'}:
            check_lean(report, herm_env)
            check_pi_extension(report, herm_env, cli_python)
        else:
            report.add('SKIPPED', 'lean4:formal-proofs', 'fast mode (run --full or --release)')
            report.add('SKIPPED', 'pi-extension', 'fast mode (run --full or --release)')

        if legacy_triggered:
            check_legacy(report, cli_python, herm_env)
        else:
            report.add('SKIPPED', 'legacy-reference', 'detect-legacy=false (run --release to force)')

        if mode == 'release':
            check_yubikey(report, herm_env)
            check_release_pins(report, cli_python, herm_env)
        else:
            report.add('SKIPPED', 'yubikey:core+e2e+ceremony', 'only run in --release mode')
            report.add('SKIPPED', 'release:verify-local-and-doctor', 'only run in --release mode')

    report.add(
        'SKIPPED',
        'multi-uid:ci/uid_handoff.py',
        'requires root + prism-worker/prism-gate UIDs (covered by GitHub Actions; syntax & umask probe ran above)',
    )
    report.summary()
    return 1 if report.failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
