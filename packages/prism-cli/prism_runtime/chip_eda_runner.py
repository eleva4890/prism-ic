"""Generic disposable self-hosted EDA runner provenance check and JIT helpers.

Binds a chip repository's pinned `governance/toolchain.json` lock (`prism.toolchain-lock/v1`)
to pre-measurement CI verification, root-provisioned runner lock stamps, and disposable
hardened container execution. Zero hardcoded PDK names or chip-specific paths.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from prism_core.canonical import commit_sha, digest, hex_digest
from prism_core.design_contract import distribution_anchor
from prism_core.plan import PLAN_PATH, require_chip_release_epoch
from prism_core.toolchain import (
    CI_TOOLCHAIN_CHECK_SCHEMA,
    TOOLCHAIN_PATH,
    select_ci_toolchain_revision,
    validate_ci_toolchain_provenance,
    validate_eda_runner_profile,
)
from .documents import parse_json
from .git_snapshot import Revision, git
from .toolchain_runner import (
    check_toolchain,
    compile_snapshot_toolchain_lock,
    read_runner_lock_stamp,
    resolve_oracle_toolchain_env,
)
from . import verification_release

_LOG_MARKER_RE = re.compile(
    r'(?m)^(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z )?'
    r'PRISM_CHIP_TOOLCHAIN_OK '
    r'lock_sha256=([0-9a-f]{64}) '
    r'toolchain_sha256=([0-9a-f]{64}) '
    r'frozen_bound=(True|False)\r?$'
)


def probe_bwrap_isolation() -> tuple[bool, str]:
    """Verify bubblewrap read-only user-namespace isolation works on this runner."""
    tool = shutil.which('bwrap')
    if not tool or not os.path.isabs(tool):
        return False, 'bubblewrap (bwrap) binary not found on PATH'
    args = [tool, '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL']
    for directory in ('/usr', '/bin', '/lib', '/lib64'):
        if Path(directory).exists():
            args += ['--ro-bind', directory, directory]
    args += ['--proc', '/proc', '--dev', '/dev', '--', '/usr/bin/true']
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f'bubblewrap probe error ({type(exc).__name__}): {exc}'
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or '').strip().splitlines()
        detail = err[-1][:180] if err else f'exit {proc.returncode}'
        return False, f'bubblewrap probe failed: {detail}'
    return True, tool


def _remediation_message(
    *,
    pr_kind: str,
    target_rev: str,
    lock_sha256: str,
    runner_environment: str,
    runner_label: str,
    reason: str,
) -> str:
    env_label = runner_environment or 'unknown'
    lbl = runner_label or 'unspecified'
    hosted_hint = ''
    if env_label == 'github-hosted' or lbl in ('ubuntu-24.04', 'ubuntu-latest'):
        hosted_hint = (
            ' (running on a bare GitHub-hosted runner without the chip EDA/PDK toolchain; '
            'set repository variable PRISM_EDA_RUNNER to your disposable runner label)'
        )
    return (
        f'CI toolchain preflight failed for {pr_kind} @ {target_rev[:12]} '
        f'[lock_sha256={lock_sha256}, runner={env_label}/{lbl}]{hosted_hint}:\n'
        f'{reason}\n'
        'Next steps:\n'
        f'  1. prism toolchain plan --root <chip> --revision {target_rev} --lock-out <toolchain.lock.json>\n'
        '  2. bash tools/worker/build-eda-runner.sh --lock <toolchain.lock.json> '
        '--downloads <dir> --output-profile <runner-profile.json>\n'
        '  3. Configure repository variable PRISM_EDA_RUNNER and supply a single-use runner via '
        'python3 -B ci/chip_runner.py --profile <runner-profile.json> --profile-sha256 <sha256> --supply ...'
    )


def verify_ci_toolchain(
    root: Path | str,
    *,
    pr_kind: str,
    base_sha: str,
    merge_sha: str,
    repo_id: int | None = None,
    verifier_tip: str = '',
    engine_root: Path | str | None = None,
    recipes_dir: Path | str | None = None,
    runner_environment: str = '',
    runner_label: str = '',
    require_runner_lock: bool = False,
    tools_base: Path | str | None = None,
    pdk_base: Path | str | None = None,
    search_path: str | None = None,
    run_smoke: bool = True,
    check_bwrap: bool = True,
) -> dict[str, Any]:
    """Preflight and bind a chip PR's toolchain lock, runner stamp, bwrap, and frozen HG1 provenance."""
    root_path = Path(root)
    target_rev, requires_frozen = select_ci_toolchain_revision(
        pr_kind,
        base_sha=base_sha,
        merge_sha=merge_sha,
    )
    target_files = Revision.at(root_path, target_rev).read_head()
    if TOOLCHAIN_PATH not in target_files:
        raise ValueError(
            f'missing {TOOLCHAIN_PATH} at {target_rev[:12]} ({pr_kind}); '
            'declare PDK and required EDA tool versions in governance/toolchain.json'
        )

    expected_toolchain_sha256: str | None = None
    if requires_frozen:
        if not verifier_tip:
            raise ValueError(f'{pr_kind} requires --verifier-tip pointing to the signed verification release')
        if type(repo_id) is not int or repo_id <= 0:
            raise ValueError(f'{pr_kind} requires positive integer --repo-id')
        base_plan = parse_json(target_files[PLAN_PATH])
        epoch = int(base_plan['epoch'])
        require_chip_release_epoch(epoch, base_plan)
        repo, signer = distribution_anchor(base_plan, repo_id)
        row, _published = verification_release._verify(
            root_path,
            commit_sha(verifier_tip),
            repo,
            signer,
            expected_epoch=epoch,
        )
        frozen_commit = commit_sha(row['frozen_commit'])
        git(root_path, 'merge-base', '--is-ancestor', frozen_commit, target_rev)
        frozen_files = Revision.at(root_path, frozen_commit).read_head()
        if frozen_files.get(TOOLCHAIN_PATH) != target_files.get(TOOLCHAIN_PATH):
            raise ValueError('base governance/toolchain.json differs from HG1 frozen commit')
        if frozen_files.get('governance/contract.json') != target_files.get('governance/contract.json'):
            raise ValueError('base governance/contract.json differs from HG1 frozen commit')
        expected_toolchain_sha256 = hex_digest(row['toolchain_sha256'], 'HG1 qualified toolchain_sha256')

    lock = compile_snapshot_toolchain_lock(
        None,
        files=target_files,
        recipes_dir=recipes_dir,
        engine_root=engine_root,
    )
    lock_sha = lock['lock_sha256']

    stamp = read_runner_lock_stamp(lock_sha, tools_base=tools_base)
    must_have_stamp = bool(require_runner_lock or os.environ.get('PRISM_REQUIRE_RUNNER_LOCK') == '1')
    if must_have_stamp and stamp is None:
        raise ValueError(
            _remediation_message(
                pr_kind=pr_kind,
                target_rev=target_rev,
                lock_sha256=lock_sha,
                runner_environment=runner_environment,
                runner_label=runner_label,
                reason=f'missing root-provisioned runner lock stamp for {lock_sha}',
            )
        )

    bwrap_ok = True
    if check_bwrap:
        bwrap_ok, bwrap_detail = probe_bwrap_isolation()
        if not bwrap_ok:
            raise ValueError(
                _remediation_message(
                    pr_kind=pr_kind,
                    target_rev=target_rev,
                    lock_sha256=lock_sha,
                    runner_environment=runner_environment,
                    runner_label=runner_label,
                    reason=bwrap_detail,
                )
            )

    chk = check_toolchain(
        None,
        files=target_files,
        recipes_dir=recipes_dir,
        engine_root=engine_root,
        run_smoke=run_smoke,
        tools_base=tools_base,
        pdk_base=pdk_base,
        search_path=search_path,
    )
    if not chk['ok']:
        raise ValueError(
            _remediation_message(
                pr_kind=pr_kind,
                target_rev=target_rev,
                lock_sha256=lock_sha,
                runner_environment=runner_environment,
                runner_label=runner_label,
                reason=chk['formatted_text'],
            )
        )

    tc_env = resolve_oracle_toolchain_env(
        target_files,
        recipes_dir=recipes_dir,
        engine_root=engine_root,
        tools_base=tools_base,
        pdk_base=pdk_base,
        search_path=search_path,
    )
    if tc_env is None or not tc_env.get('provenance'):
        raise ValueError('failed to resolve oracle toolchain environment after passing check')

    actual_tc_sha = digest(tc_env['provenance'])
    binding = validate_ci_toolchain_provenance(
        lock=lock,
        provenance=tc_env['provenance'],
        actual_toolchain_sha256=actual_tc_sha,
        expected_toolchain_sha256=expected_toolchain_sha256,
        runner_lock_sha256=stamp['lock_sha256'] if stamp is not None else None,
    )
    return {
        'schema': CI_TOOLCHAIN_CHECK_SCHEMA,
        'ok': True,
        'pr_kind': pr_kind,
        'target_revision': target_rev,
        'runner_environment': runner_environment or 'unknown',
        'runner_label': runner_label or 'unspecified',
        'bwrap_ok': bwrap_ok,
        **binding,
        'provenance': tc_env['provenance'],
        'can_promote': False,
        'can_approve_from_file': False,
        'can_tapeout': False,
    }


def load_verified_runner_profile(profile_path: Path | str, expected_sha256: str) -> dict[str, Any]:
    """Load an external runner profile JSON once (no symlink, single fd) and verify SHA-256 (P1-25)."""
    from hashlib import sha256
    import stat

    exp = hex_digest(expected_sha256, 'profile_sha256')
    path = Path(profile_path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= 262_144):
            raise ValueError(f'EDA runner profile must be a bounded regular file: {path}')
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 262_145 - total)
            if not buf:
                break
            total += len(buf)
            if total > 262_144:
                raise ValueError(f'EDA runner profile exceeds size limit: {path}')
            chunks.append(buf)
        raw = b''.join(chunks)
    finally:
        os.close(fd)
    actual = sha256(raw).hexdigest()
    if actual != exp:
        raise ValueError(f'EDA runner profile SHA-256 mismatch: {actual} != {exp}')
    doc = parse_json(raw)
    return validate_eda_runner_profile(doc)


def build_disposable_runner_command(
    *,
    runner_image: str,
    container_name: str,
    network_name: str,
    proxy_ip: str,
    cpus: int = 4,
    memory: str = '8g',
) -> list[str]:
    """Build a hardened, single-use Docker command for a generic self-hosted EDA JIT runner."""
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', runner_image):
        raise ValueError(f'expected immutable runner image ID: {runner_image!r}')
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,62}', container_name):
        raise ValueError(f'invalid container name: {container_name!r}')
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,62}', network_name):
        raise ValueError(f'invalid network name: {network_name!r}')
    if not re.fullmatch(r'(?:\d{1,3}\.){3}\d{1,3}', proxy_ip):
        raise ValueError(f'invalid proxy IPv4 address: {proxy_ip!r}')
    if type(cpus) is not int or not (1 <= cpus <= 64):
        raise ValueError(f'invalid cpus limit: {cpus!r}')
    if not re.fullmatch(r'[1-9]\d{0,3}[mg]', memory):
        raise ValueError(f'invalid memory limit: {memory!r}')
    return [
        'docker', 'run',
        '--pull=never',
        '--rm',
        '-i',
        '--name', container_name,
        '--network', network_name,
        '--read-only',
        '--user', '1100:1100',
        '--cap-drop=ALL',
        '--security-opt=no-new-privileges',
        '--pids-limit=256',
        '--ulimit', 'core=0',
        f'--memory={memory}',
        f'--memory-swap={memory}',
        f'--cpus={cpus}',
        '--tmpfs=/tmp:rw,exec,nosuid,nodev,size=2g',
        '--tmpfs=/home/runner:rw,exec,nosuid,nodev,size=4g,uid=1100,gid=1100',
        '-e', f'https_proxy=http://{proxy_ip}:3128',
        '-e', f'http_proxy=http://{proxy_ip}:3128',
        '-e', 'PRISM_REQUIRE_RUNNER_LOCK=1',
        runner_image,
    ]


def confirm_chip_actions_log(
    log_text: str,
    *,
    expected_lock_sha256: str,
    expected_toolchain_sha256: str,
    expected_frozen_bound: bool,
    step_logs: dict[int, tuple[str, str]] | None = None,
    trusted_step_number: int | None = None,
) -> dict[str, Any]:
    """Verify exactly one matching PRISM_CHIP_TOOLCHAIN_OK marker bound to the trusted step and frozen state (P1-24)."""
    if type(expected_frozen_bound) is not bool:
        raise ValueError('expected_frozen_bound must be an explicit bool')
    exp_lock = hex_digest(expected_lock_sha256, 'expected_lock_sha256')
    exp_tc = hex_digest(expected_toolchain_sha256, 'expected_toolchain_sha256')
    matches = _LOG_MARKER_RE.findall(log_text)
    if len(matches) != 1:
        raise ValueError(f'expected exactly 1 PRISM_CHIP_TOOLCHAIN_OK marker in log, found {len(matches)}')
    lock_sha, tc_sha, frozen_bound_str = matches[0]
    if lock_sha != exp_lock:
        raise ValueError(f'Actions log toolchain lock mismatch: {lock_sha} != {exp_lock}')
    if tc_sha != exp_tc:
        raise ValueError(f'Actions log toolchain_sha256 mismatch: {tc_sha} != {exp_tc}')
    frozen_bound = frozen_bound_str == 'True'
    if frozen_bound != expected_frozen_bound:
        raise ValueError(f'Actions log frozen_bound mismatch: {frozen_bound} != {expected_frozen_bound}')
    if step_logs is not None or trusted_step_number is not None:
        if not isinstance(step_logs, dict) or type(trusted_step_number) is not int or trusted_step_number not in step_logs:
            raise ValueError('trusted toolchain step log is required for provenance confirmation')
        trusted_matches: list[tuple[str, str, str]] = []
        for s_num, (s_name, s_text) in sorted(step_logs.items()):
            s_hits = _LOG_MARKER_RE.findall(s_text)
            if s_num == trusted_step_number:
                trusted_matches = s_hits
            elif s_hits:
                raise ValueError(f'unexpected PRISM_CHIP_TOOLCHAIN_OK marker in untrusted step {s_num} ({s_name})')
        if len(trusted_matches) != 1 or trusted_matches[0] != matches[0]:
            raise ValueError(f'expected exactly 1 matching marker in trusted step {trusted_step_number}')
    return {
        'lock_sha256': lock_sha,
        'toolchain_sha256': tc_sha,
        'frozen_bound': frozen_bound,
    }
