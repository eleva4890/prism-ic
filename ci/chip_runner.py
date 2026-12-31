"""Operator-side disposable self-hosted JIT EDA runner supplier for generic chip PRs.

No chip repository secrets, signing keys, or persistent runner registrations.
All admission checks, profile validation, and egress allowlist checks fail closed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import time
import uuid
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_ROOT = REPO_ROOT / 'packages' / 'prism-cli'
if str(CLI_ROOT) not in sys.path:
    sys.path.insert(0, str(CLI_ROOT))

from prism_core.toolchain import validate_chip_jit_admission  # noqa: E402
from prism_runtime.chip_eda_runner import (  # noqa: E402
    build_disposable_runner_command,
    confirm_chip_actions_log,
    load_verified_runner_profile,
)

EGRESS_CONF = REPO_ROOT / 'ci' / 'undine' / 'egress.conf'
EGRESS_CONF_SHA256 = '8708add746aab96fe92316bc8a1ff0546a24a139e2dc217a5af84035ad5ce645'


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def _load_verified_egress_text(path: Path = EGRESS_CONF) -> str:
    """Read egress.conf once via O_NOFOLLOW, verify pinned SHA-256, and return decoded UTF-8 (P1-25)."""
    import stat

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        _check(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= 65_536, 'invalid egress.conf file or size')
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 65_537 - total)
            if not buf:
                break
            total += len(buf)
            _check(total <= 65_536, 'egress.conf exceeds size limit')
            chunks.append(buf)
        raw = b''.join(chunks)
    finally:
        os.close(fd)
    _check(hashlib.sha256(raw).hexdigest() == EGRESS_CONF_SHA256, 'unreviewed egress.conf policy')
    return raw.decode('utf-8')


def verify_egress_policy(domains: list[str] | set[str]) -> str:
    """Confirm Squid egress allowlist hash and coverage of GitHub Actions results endpoints."""
    text = _load_verified_egress_text(EGRESS_CONF)
    match = re.search(r'(?m)^acl logs dstdom_regex -n (.+)$', text)
    _check(match is not None, 'missing results domain allowlist in egress.conf')
    assert match is not None
    pattern = match.group(1)
    expected = {f'productionresultssa{i}.blob.core.windows.net' for i in (*range(20), *range(30, 50), *range(100, 200))}
    _check(expected <= set(domains) and all(re.fullmatch(pattern, host) for host in expected),
           'unconfirmed GitHub Actions results endpoints')
    return text


def _extract_job_logs(archive: bytes) -> tuple[str, dict[int, tuple[str, str]]]:
    """Extract bounded merged job log and per-step logs from the Actions attempt ZIP (P1-24)."""
    _check(0 < len(archive) < 2 * 1024**2, 'missing or oversized Actions log archive')
    total_uncompressed = 0
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        candidates = [info for info in zf.infolist() if re.fullmatch(r'0_[^/]+\.txt', info.filename)]
        _check(len(candidates) == 1 and 0 < candidates[0].file_size < 2 * 1024**2,
               'expected one bounded Actions job log entry')
        merged = zf.read(candidates[0]).decode('utf-8', errors='replace')
        total_uncompressed += candidates[0].file_size
        step_logs: dict[int, tuple[str, str]] = {}
        for info in zf.infolist():
            m = re.fullmatch(r'[^/]+/(\d+)_([^/]+)\.txt', info.filename)
            if not m:
                continue
            s_num = int(m.group(1))
            s_name = m.group(2)
            total_uncompressed += info.file_size
            _check(total_uncompressed < 8 * 1024**2 and info.file_size < 2 * 1024**2,
                   'oversized extracted Actions step logs')
            _check(s_num not in step_logs, f'duplicate step log number {s_num}')
            step_logs[s_num] = (s_name, zf.read(info).decode('utf-8', errors='replace'))
    return merged, step_logs


def _extract_job_log(archive: bytes) -> str:
    return _extract_job_logs(archive)[0]


def operator_api(gh_bin: str, repository: str):
    """Create a read-only GET API helper anchored on the configured repository."""
    _check(bool(re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository)),
           f'invalid repository: {repository!r}')
    gh = [gh_bin, 'api', '--hostname', 'github.com']
    base = 'repos/' + repository

    def api(path: str):
        raw = sp.check_output([*gh, '--method', 'GET', base + path], timeout=20)
        return json.loads(raw)

    domains = json.loads(sp.check_output([*gh, '--method', 'GET', 'meta', '--jq', '.domains.actions'], timeout=20))
    verify_egress_policy(domains)
    return api, gh, base


_ACTIVE_RUN_STATES = {'queued', 'in_progress', 'waiting', 'requested', 'pending'}
_TRUSTED_GATE_WORKFLOW = 'eleva4890/prism-ic/.github/workflows/prism-chip-gate.yml'
_TRUSTED_TOOLCHAIN_STEP = 'Verify locked EDA toolchain and runner provenance'


def _verify_referenced_workflows(run_data: dict, expected_workflow_sha: str) -> None:
    refs = run_data.get('referenced_workflows')
    _check(isinstance(refs, list) and bool(refs), 'run missing referenced_workflows pin')
    assert isinstance(refs, list)
    matched = False
    for ref in refs:
        _check(isinstance(ref, dict), 'malformed referenced_workflows entry')
        path = str(ref.get('path') or '')
        sha = str(ref.get('sha') or '')
        wf_path, sep, wf_ref = path.partition('@')
        if wf_path == _TRUSTED_GATE_WORKFLOW and sep == '@':
            _check(sha == expected_workflow_sha and wf_ref == expected_workflow_sha,
                   f'referenced reusable workflow SHA mismatch: path={path!r} sha={sha!r} != {expected_workflow_sha!r}')
            matched = True
        else:
            raise ValueError(f'unexpected referenced workflow in chip gate run: {path}')
    _check(matched, 'missing trusted prism-chip-gate.yml in referenced_workflows')


def _verify_admin_frozen_state(api, pr_kind: str) -> bool:
    """Fail-closed check of repository PRISM_FROZEN variable and protected verification branch (RR-02)."""
    if pr_kind not in ('work_pr', 'oracle_amendment_pr', 'pre_freeze_l1', 'epoch_transition_pr'):
        raise ValueError(f'unknown pr_kind: {pr_kind!r}')
    try:
        var_doc = api('/actions/variables/PRISM_FROZEN')
    except (sp.CalledProcessError, KeyError, TypeError, ValueError, OSError) as exc:
        raise ValueError(f'failed to read administrator PRISM_FROZEN variable (fail closed): {exc}') from exc
    _check(isinstance(var_doc, dict), 'malformed PRISM_FROZEN variable response')
    raw_val = str(var_doc.get('value', '')).strip().lower()
    _check(raw_val in ('true', 'false'), f'PRISM_FROZEN must be explicit true/false, got {raw_val!r}')
    if pr_kind in ('work_pr', 'oracle_amendment_pr'):
        _check(raw_val == 'true', f'PRISM_FROZEN={raw_val} conflicts with frozen {pr_kind}')
        try:
            branches = api('/branches?protected=true')
        except (sp.CalledProcessError, KeyError, TypeError, ValueError, OSError) as exc:
            raise ValueError(f'failed to read protected branches (fail closed): {exc}') from exc
        _check(isinstance(branches, list)
               and any(isinstance(b, dict) and str(b.get('name', '')).startswith('prism/verification/epoch-') for b in branches),
               f'no protected verification branch found for {pr_kind}')
        return True
    _check(raw_val == 'false', f'{pr_kind} requires administrator PRISM_FROZEN=false')
    return False


def _list_active_runs(api) -> list[dict]:
    """Enumerate all active/queued runs across pages; fail closed on API errors or overflow (RR-02)."""
    seen: dict[int, dict] = {}
    for st in sorted(_ACTIVE_RUN_STATES):
        for page in range(1, 11):
            resp = api(f'/actions/runs?status={st}&per_page=100&page={page}')
            _check(isinstance(resp, dict), f'malformed runs list response for status={st} page={page}')
            batch = resp.get('workflow_runs')
            _check(isinstance(batch, list), f'malformed workflow_runs for status={st} page={page}')
            for row in batch:
                if isinstance(row, dict) and type(row.get('id')) is int:
                    seen[row['id']] = row
            if len(batch) < 100:
                break
            _check(page < 10, f'active runs pagination overflow for status={st} (fail closed)')
    return list(seen.values())


@contextmanager
def one_chip_jit_runner(api, gh: list[str], base: str, name: str, labels: tuple[str, ...]):
    """Register one ephemeral JIT runner and pipe its single-use config directly without persisting."""
    _check(not api('/actions/runners')['total_count'], 'another runner is already registered')
    _check(len(set(labels)) == len(labels) and all(re.fullmatch(r'[A-Za-z0-9-]+', k) for k in labels),
           'invalid JIT runner labels')
    cmd = [
        *gh, '--method', 'POST', base + '/actions/runners/generate-jitconfig',
        '-f', 'name=' + name,
        '-F', 'runner_group_id=1',
        *(word for key in labels for word in ('-f', 'labels[]=' + key)),
        '-f', 'work_folder=_work',
        '--jq', '.encoded_jit_config',
    ]
    runner_id = None
    reg_errors: list[str] = []
    primary_exc: BaseException | None = None
    try:
        with sp.Popen(cmd, stdin=sp.DEVNULL, stdout=sp.PIPE) as reg:
            try:
                runners: list[dict] = []
                for _ in range(12):
                    runners = api('/actions/runners')['runners']
                    if runners or reg.poll() not in (None, 0):
                        break
                    time.sleep(1)
                _check(len(runners) == 1 and runners[0]['name'] == name and runners[0]['status'] == 'offline',
                       'JIT registration not confirmed')
                runner_id = runners[0]['id']
                _check(set(labels) == {item['name'] for item in runners[0]['labels']},
                       'registered runner labels differ from requested job labels')
                yield runner_id, reg.stdout
                _check(reg.wait(timeout=10) == 0, 'JIT config generator exited non-zero')
            except BaseException as exc:
                primary_exc = exc
                raise
            finally:
                if reg.poll() is None:
                    reg.kill()
    finally:
        # P1-26: Always attempt runner deregistration & verify zero remaining registrations.
        try:
            remaining: list[dict] = []
            for _ in range(10):
                remaining = api('/actions/runners')['runners']
                if not remaining:
                    break
                time.sleep(2)
            if remaining:
                item, = remaining
                _check(item['id'] == runner_id and item['name'] == name and item['status'] == 'offline'
                       and not item['busy'], 'manual runner registration cleanup required')
                sp.run([*gh, '--method', 'DELETE', base + f'/actions/runners/{runner_id}'], timeout=20, check=True)
            _check(not api('/actions/runners')['total_count'], 'runner still registered after cleanup')
        except BaseException as cleanup_exc:
            reg_errors.append(f'runner registration cleanup failed: {cleanup_exc}')
        if reg_errors:
            msg = '; '.join(reg_errors)
            if primary_exc is not None:
                raise RuntimeError(f'{primary_exc}; {msg}') from primary_exc
            raise RuntimeError(msg)


def _verify_queued_pr_job(
    api,
    *,
    repository: str,
    repo_id: int,
    run_id: int,
    pr_number: int,
    base_sha: str,
    head_sha: str,
    merge_sha: str,
    workflow_sha: str,
    runner_label: str,
) -> tuple[int, tuple[str, ...]]:
    """Bind queued PR run/job strictly to repo, PR commits, merge parents, pinned workflow, and solo queue (P0-03)."""
    pr_data = api(f'/pulls/{pr_number}')
    _check(pr_data['number'] == pr_number
           and pr_data['head']['sha'] == head_sha
           and pr_data['head']['repo']['id'] == repo_id
           and pr_data['base']['sha'] == base_sha
           and pr_data['base']['repo']['id'] == repo_id,
           'PR metadata does not match requested base/head commits or repository')
    if pr_data.get('merge_commit_sha'):
        _check(pr_data['merge_commit_sha'] == merge_sha, 'PR merge_commit_sha disagrees with requested merge_sha')
    merge_commit = api(f'/commits/{merge_sha}')
    parents = [p['sha'] for p in (merge_commit.get('parents') or [])]
    _check(parents == [base_sha, head_sha], f'merge commit parents mismatch: {parents} != [{base_sha}, {head_sha}]')

    runs_list = _list_active_runs(api)
    competing = [
        r['id'] for r in runs_list
        if r.get('id') != run_id and r.get('status') in _ACTIVE_RUN_STATES
    ]
    _check(not competing, f'competing active or queued runs exist: {competing}')

    run_data = api(f'/actions/runs/{run_id}')
    _check(run_data['id'] == run_id and run_data['event'] == 'pull_request'
           and run_data['run_attempt'] == 1 and run_data['status'] == 'queued'
           and run_data['repository']['id'] == repo_id
           and run_data['repository']['full_name'] == repository
           and run_data['head_repository']['id'] == repo_id
           and run_data['head_sha'] == head_sha,
           'unexpected or non-queued pull_request run (fork PRs rejected)')
    _verify_referenced_workflows(run_data, workflow_sha)
    linked = run_data.get('pull_requests') or []
    _check(any(p.get('number') == pr_number for p in linked),
           'run does not reference requested PR number')
    jobs = api(f'/actions/runs/{run_id}/attempts/1/jobs')['jobs']
    _check(len(jobs) == 1, 'expected exactly one queued chip gate job')
    job = jobs[0]
    _check(job['run_id'] == run_id and job['head_sha'] == head_sha
           and job['status'] == 'queued' and not job.get('runner_id')
           and runner_label in job.get('labels', []),
           'queued job does not match expected runner label or commit')
    return int(job['id']), tuple(job['labels'])


def _qualify_offline(profile: dict) -> dict:
    """Offline container self-check without GitHub API or runner registration."""
    cmd = [
        'docker', 'run', '--rm', '--pull=never', '--network=none', '--read-only',
        '--user', '1100:1100', '--cap-drop=ALL', '--security-opt=no-new-privileges',
        '--tmpfs=/tmp:rw,exec,nosuid,nodev,size=512m',
        '--tmpfs=/home/runner:rw,exec,nosuid,nodev,size=512m,uid=1100,gid=1100',
        '--entrypoint', '/opt/prism-runner/bin/Runner.Listener',
        profile['runner_image'], '--version',
    ]
    proc = sp.run(cmd, capture_output=True, text=True, timeout=30)
    _check(proc.returncode == 0 and proc.stdout.strip() == profile['runner_version'],
           f'offline runner version check failed: {proc.stdout!r} {proc.stderr!r}')
    return {
        'status': 'qualified_offline',
        'profile_sha256': profile['profile_sha256'],
        'lock_sha256': profile['lock_sha256'],
        'toolchain_sha256': profile['toolchain_sha256'],
        'runner_version': profile['runner_version'],
        'registered': False,
        'external_ci': False,
        'can_promote': False,
        'can_checkpoint': False,
        'can_freeze': False,
        'can_tapeout': False,
    }


def _preflight_repo(api, *, profile: dict, repository: str, repo_id: int, runner_label: str) -> dict:
    repo = api('')
    _check(repo['id'] == repo_id and repo['full_name'] == repository, 'repository identity mismatch')
    ci_pin = api('/actions/variables/PRISM_CI_SHA').get('value', '')
    _check(ci_pin == profile['ci_sha'], f'PRISM_CI_SHA mismatch: {ci_pin} != {profile["ci_sha"]}')
    eda_var = api('/actions/variables/PRISM_EDA_RUNNER').get('value', '')
    _check(eda_var == runner_label, f'PRISM_EDA_RUNNER mismatch: {eda_var} != {runner_label}')
    _check(not api('/actions/runners')['total_count'], 'unexpected pre-existing runner registration')
    return {
        'status': 'preflight_ok',
        'repository': repository,
        'repo_id': repo_id,
        'runner_label': runner_label,
        'ci_sha': ci_pin,
        'lock_sha256': profile['lock_sha256'],
        'toolchain_sha256': profile['toolchain_sha256'],
        'registered': False,
        'can_promote': False,
        'can_checkpoint': False,
        'can_freeze': False,
        'can_tapeout': False,
    }


def _run_cleanup_cmd(cmd: list[str], *, timeout: int = 30) -> tuple[int | None, str, str]:
    """Run one teardown/inspection command without letting timeout or OS error abort later steps (RR-15)."""
    try:
        proc = sp.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout or '', proc.stderr or ''
    except sp.TimeoutExpired:
        return None, '', f'timeout after {timeout}s'
    except (OSError, sp.SubprocessError) as exc:
        return None, '', f'{type(exc).__name__}: {exc}'


def _cleanup_docker_resources(*, runner_container: str | None, proxy_container: str | None,
                              networks: list[str]) -> list[str]:
    """Remove owned resources strictly in order: runner -> proxy -> networks, surviving timeouts (RR-15/P1-26)."""
    errors: list[str] = []
    if runner_container:
        rc, _out, err = _run_cleanup_cmd(['docker', 'rm', '-f', runner_container], timeout=30)
        if rc is None or (rc != 0 and 'no such container' not in err.lower()):
            errors.append(f'runner rm failed ({runner_container}): {err.strip()[:120]}')
        chk_rc, _chk_out, chk_err = _run_cleanup_cmd(['docker', 'container', 'inspect', runner_container], timeout=15)
        if chk_rc is None:
            errors.append(f'runner inspect failed ({runner_container}): {chk_err.strip()[:120]}')
        elif chk_rc == 0:
            errors.append(f'runner container still present after cleanup: {runner_container}')
    if proxy_container:
        rc, _out, err = _run_cleanup_cmd(['docker', 'rm', '-f', proxy_container], timeout=30)
        if rc is None or (rc != 0 and 'no such container' not in err.lower()):
            errors.append(f'proxy rm failed ({proxy_container}): {err.strip()[:120]}')
        chk_rc, _chk_out, chk_err = _run_cleanup_cmd(['docker', 'container', 'inspect', proxy_container], timeout=15)
        if chk_rc is None:
            errors.append(f'proxy inspect failed ({proxy_container}): {chk_err.strip()[:120]}')
        elif chk_rc == 0:
            errors.append(f'proxy container still present after cleanup: {proxy_container}')
    for net_name in reversed(networks):
        rc, _out, err = _run_cleanup_cmd(['docker', 'network', 'rm', net_name], timeout=30)
        if rc is None or (rc != 0 and 'not found' not in err.lower()):
            errors.append(f'network rm failed ({net_name}): {err.strip()[:120]}')
        chk_rc, _chk_out, chk_err = _run_cleanup_cmd(['docker', 'network', 'inspect', net_name], timeout=15)
        if chk_rc is None:
            errors.append(f'network inspect failed ({net_name}): {chk_err.strip()[:120]}')
        elif chk_rc == 0:
            errors.append(f'network still present after cleanup: {net_name}')
    return errors


@contextmanager
def chip_egress_sidecar(proxy_image: str, run_id: int, *, runner_container_name: str | None = None):
    """Launch a hardened Squid CONNECT-only sidecar bridging an internal runner network to GitHub."""
    _check(bool(re.fullmatch(r'sha256:[0-9a-f]{64}', proxy_image)), 'immutable local proxy image ID required')
    verified_text = _load_verified_egress_text(EGRESS_CONF)
    uid = uuid.uuid4().hex[:12]
    private = f'prism-chip-{run_id}-{uid}-local'
    public = f'prism-chip-{run_id}-{uid}-uplink'
    proxy_name = f'prism-chip-proxy-{run_id}-{uid}'
    made: list[str] = []
    container: str | None = None
    primary_exc: BaseException | None = None
    with TemporaryDirectory(prefix='prism-chip-egress-') as temp:
        cfg_path = Path(temp) / 'squid.conf'
        marker = 'acl actions dstdomain -n '
        _check(verified_text.count(marker) == 1, 'expected exact CONNECT policy marker in egress.conf')
        line_match = re.search(r'(?m)^acl actions dstdomain -n (.+)$', verified_text)
        _check(line_match is not None, 'expected CONNECT policy line in egress.conf')
        assert line_match is not None
        if 'codeload.github.com' not in line_match.group(1).split():
            verified_text = verified_text.replace(marker, marker + 'codeload.github.com ', 1)
        cfg_path.write_text(verified_text, encoding='utf-8')
        cfg_path.chmod(0o644)
        _check(',' not in str(cfg_path), 'invalid proxy config mount path')
        try:
            for net_name, extra in ((private, ['--internal']), (public, [])):
                sp.run(['docker', 'network', 'create', *extra, net_name], check=True, timeout=30)
                made.append(net_name)
            container = sp.check_output([
                'docker', 'create', '--pull=never', '--network', private, '--name', proxy_name,
                '--read-only', '--user=proxy', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                '--pids-limit=48', '--memory=256m',
                '--tmpfs=/tmp:rw,noexec,nodev,nosuid,size=8m',
                '--mount', f'type=bind,src={cfg_path},dst=/squid.conf,readonly',
                proxy_image, '/usr/sbin/squid', '-N', '-f', '/squid.conf',
            ], text=True, timeout=30).strip()
            sp.run(['docker', 'network', 'connect', public, container], check=True, timeout=30)
            sp.run(['docker', 'start', container], check=True, timeout=30)
            raw_ip = sp.check_output([
                'docker', 'inspect', '--format',
                f'{{{{(index .NetworkSettings.Networks "{private}").IPAddress}}}}',
                container,
            ], text=True, timeout=30).strip()
            address = ipaddress.IPv4Address(raw_ip)
            internal_flag = sp.check_output(
                ['docker', 'network', 'inspect', '--format', '{{.Internal}}', private],
                text=True, timeout=30,
            ).strip()
            _check(address.is_private and not address.is_loopback and internal_flag == 'true',
                   'expected isolated internal proxy network')
            yield private, str(address)
        except BaseException as exc:
            primary_exc = exc
            raise
        finally:
            cleanup_errors = _cleanup_docker_resources(
                runner_container=runner_container_name,
                proxy_container=container or proxy_name,
                networks=made,
            )
            if cleanup_errors:
                detail = 'cleanup failed for owned CI resources: ' + '; '.join(cleanup_errors)
                if primary_exc is not None:
                    raise RuntimeError(f'{primary_exc}; {detail}') from primary_exc
                raise RuntimeError(detail)


def _verify_completed_run(api, gh: list[str], base: str, *, profile: dict, run_id: int,
                          job_id: int, runner_id: int,
                          expected_frozen_bound: bool,
                          expected_head_sha: str | None = None,
                          expected_runner_name: str | None = None,
                          expected_pr_number: int | None = None,
                          expected_base_sha: str | None = None,
                          expected_merge_sha: str | None = None,
                          repo_id: int | None = None) -> dict:
    _check(type(expected_frozen_bound) is bool, 'expected_frozen_bound must be an explicit bool')
    if expected_pr_number is not None or expected_base_sha is not None or expected_merge_sha is not None:
        _check(expected_pr_number is not None and expected_base_sha is not None
               and expected_head_sha is not None and expected_merge_sha is not None
               and repo_id is not None,
               'PR provenance binding requires pr_number, base_sha, head_sha, merge_sha, and repo_id')
        pr_data = api(f'/pulls/{expected_pr_number}')
        _check(pr_data['number'] == expected_pr_number
               and pr_data['head']['sha'] == expected_head_sha
               and pr_data['head']['repo']['id'] == repo_id
               and pr_data['base']['sha'] == expected_base_sha
               and pr_data['base']['repo']['id'] == repo_id,
               'completed run PR metadata does not match requested base/head commits or repository')
        if pr_data.get('merge_commit_sha'):
            _check(pr_data['merge_commit_sha'] == expected_merge_sha,
                   'completed run PR merge_commit_sha disagrees with requested merge_sha')
        merge_commit = api(f'/commits/{expected_merge_sha}')
        parents = [p['sha'] for p in (merge_commit.get('parents') or [])]
        _check(parents == [expected_base_sha, expected_head_sha],
               f'completed run merge commit parents mismatch: {parents} != [{expected_base_sha}, {expected_head_sha}]')
    run_data = api(f'/actions/runs/{run_id}')
    _check(run_data['status'] == 'completed' and run_data['conclusion'] == 'success'
           and run_data['run_attempt'] == 1, 'run did not complete successfully')
    _verify_referenced_workflows(run_data, profile['ci_sha'])
    if expected_head_sha is not None:
        _check(run_data.get('head_sha') == expected_head_sha, 'completed run head_sha mismatch')
    if expected_pr_number is not None:
        linked = run_data.get('pull_requests') or []
        _check(any(p.get('number') == expected_pr_number for p in linked),
               'completed run does not reference requested PR number')
    jobs = api(f'/actions/runs/{run_id}/attempts/1/jobs')['jobs']
    _check(len(jobs) == 1 and jobs[0]['id'] == job_id and jobs[0]['runner_id'] == runner_id
           and jobs[0]['conclusion'] == 'success', 'unexpected completed job or runner ID')
    job = jobs[0]
    if expected_runner_name is not None and 'runner_name' in job:
        _check(job.get('runner_name') == expected_runner_name,
               f'completed job runner_name mismatch: {job.get("runner_name")!r} != {expected_runner_name!r}')
    if expected_head_sha is not None:
        _check(job.get('head_sha') == expected_head_sha, 'completed job head_sha mismatch')
    steps = job.get('steps') or []
    tc_steps = [s for s in steps if s.get('name') == _TRUSTED_TOOLCHAIN_STEP and s.get('conclusion') == 'success']
    _check(len(tc_steps) == 1 and type(tc_steps[0].get('number')) is int,
           'missing or failed trusted toolchain provenance step')
    trusted_step_num = int(tc_steps[0]['number'])
    gen_steps = [s for s in steps if str(s.get('name') or '').startswith('Verify generation ')]
    if expected_frozen_bound:
        _check(len(gen_steps) == 1 and gen_steps[0].get('conclusion') == 'success',
               'frozen PR missing successful protected generation re-check step')
    else:
        _check(all(s.get('conclusion') == 'skipped' for s in gen_steps),
               'unfrozen PR unexpectedly ran protected generation re-check step')
    raw_log = sp.check_output([*gh, '--method', 'GET', base + f'/actions/runs/{run_id}/attempts/1/logs'], timeout=30)
    merged_log, step_logs = _extract_job_logs(raw_log)
    proof = confirm_chip_actions_log(
        merged_log,
        expected_lock_sha256=profile['lock_sha256'],
        expected_toolchain_sha256=profile['toolchain_sha256'],
        expected_frozen_bound=expected_frozen_bound,
        step_logs=step_logs,
        trusted_step_number=trusted_step_num,
    )
    _check(not api(f'/actions/runs/{run_id}/artifacts')['total_count'], 'unexpected uploaded artifacts')
    _check(not api('/actions/runners')['total_count'], 'runner still registered')
    return {
        'status': 'verified',
        'run_id': run_id,
        'job_id': job_id,
        'runner_id': runner_id,
        'trusted_step_number': trusted_step_num,
        **proof,
        'registered_after': 0,
        'can_promote': False,
        'can_checkpoint': False,
        'can_freeze': False,
        'can_tapeout': False,
    }


def supply_chip_runner(
    *,
    api,
    gh: list[str],
    base: str,
    profile: dict,
    repository: str,
    repo_id: int,
    pr_number: int,
    run_id: int,
    base_sha: str,
    head_sha: str,
    merge_sha: str,
    workflow_sha: str,
    runner_label: str,
    pr_kind: str,
    target_lock_sha256: str,
    expected_toolchain_sha256: str | None = None,
    runner_timeout_sec: int = 3900,
    boot_fn=None,
) -> dict:
    """Admit and supply exactly one disposable hardened JIT runner for a queued generic chip PR job."""
    _preflight_repo(api, profile=profile, repository=repository, repo_id=repo_id, runner_label=runner_label)
    admin_frozen = _verify_admin_frozen_state(api, pr_kind)
    admission = validate_chip_jit_admission(
        profile=profile,
        repo_id=repo_id,
        repository=repository,
        pr_number=pr_number,
        run_id=run_id,
        attempt=1,
        base_sha=base_sha,
        head_sha=head_sha,
        merge_sha=merge_sha,
        workflow_sha=workflow_sha,
        runner_label=runner_label,
        pr_kind=pr_kind,
        target_lock_sha256=target_lock_sha256,
        expected_toolchain_sha256=expected_toolchain_sha256,
    )
    _check(bool(admission['requires_frozen_provenance']) == admin_frozen,
           'PR kind frozen provenance requirement conflicts with repository state')
    job_id, job_labels = _verify_queued_pr_job(
        api,
        repository=repository,
        repo_id=repo_id,
        run_id=run_id,
        pr_number=pr_number,
        base_sha=base_sha,
        head_sha=head_sha,
        merge_sha=merge_sha,
        workflow_sha=workflow_sha,
        runner_label=runner_label,
    )
    reg_name = f'prism-chip-{run_id}'
    runner_container_name = f'prism-chip-runner-{run_id}-{uuid.uuid4().hex[:12]}'
    with one_chip_jit_runner(api, gh, base, reg_name, job_labels) as (runner_id, config_stream):
        # P0-03 / RR-02: Re-confirm admin state AND queued job did not change while registering the JIT runner.
        admin_frozen_now = _verify_admin_frozen_state(api, pr_kind)
        _check(admin_frozen_now == admin_frozen, 'repository PRISM_FROZEN state changed during runner registration')
        job_id_now, job_labels_now = _verify_queued_pr_job(
            api,
            repository=repository,
            repo_id=repo_id,
            run_id=run_id,
            pr_number=pr_number,
            base_sha=base_sha,
            head_sha=head_sha,
            merge_sha=merge_sha,
            workflow_sha=workflow_sha,
            runner_label=runner_label,
        )
        _check((job_id_now, job_labels_now) == (job_id, job_labels), 'queued job changed during runner registration')
        if boot_fn is not None:
            boot_fn(profile, runner_container_name, config_stream)
        else:
            with chip_egress_sidecar(
                profile['proxy_image'], run_id, runner_container_name=runner_container_name,
            ) as (net_name, proxy_ip):
                cmd = build_disposable_runner_command(
                    runner_image=profile['runner_image'],
                    container_name=runner_container_name,
                    network_name=net_name,
                    proxy_ip=proxy_ip,
                )
                sp.run(cmd, stdin=config_stream, timeout=runner_timeout_sec, check=True)
    for _ in range(30):
        if api(f'/actions/runs/{run_id}')['status'] == 'completed':
            break
        time.sleep(2)
    verified = _verify_completed_run(
        api, gh, base, profile=profile, run_id=run_id, job_id=job_id, runner_id=runner_id,
        expected_frozen_bound=bool(admission['requires_frozen_provenance']),
        expected_head_sha=head_sha,
        expected_runner_name=reg_name,
        expected_pr_number=pr_number,
        expected_base_sha=base_sha,
        expected_merge_sha=merge_sha,
        repo_id=repo_id,
    )
    return {
        **verified,
        'admission': admission,
        'can_promote': False,
        'can_checkpoint': False,
        'can_freeze': False,
        'can_tapeout': False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path, required=True)
    parser.add_argument('--profile-sha256', required=True)
    parser.add_argument('--repository')
    parser.add_argument('--repo-id', type=int)
    parser.add_argument('--runner-label')
    parser.add_argument('--pr', type=int)
    parser.add_argument('--run', type=int)
    parser.add_argument('--base-sha')
    parser.add_argument('--head-sha')
    parser.add_argument('--merge-sha')
    parser.add_argument('--workflow-sha')
    parser.add_argument('--pr-kind', choices=('pre_freeze_l1', 'work_pr', 'oracle_amendment_pr', 'epoch_transition_pr'))
    parser.add_argument('--target-lock-sha256')
    parser.add_argument('--expected-toolchain-sha256')
    parser.add_argument('--timeout-sec', type=int, default=3900)
    parser.add_argument('--gh', default='gh')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--qualify', action='store_true')
    mode.add_argument('--preflight', action='store_true')
    mode.add_argument('--supply', action='store_true')
    mode.add_argument('--verify', nargs=3, type=int, metavar=('RUN_ID', 'JOB_ID', 'RUNNER_ID'))
    args = parser.parse_args(argv)

    _check(os.getuid() != 0 and not os.getenv('GH_DEBUG'), 'run as unprivileged operator without GH_DEBUG')
    profile = load_verified_runner_profile(args.profile, args.profile_sha256)
    if args.qualify:
        print(json.dumps(_qualify_offline(profile), indent=2, sort_keys=True))
        return 0
    _check(bool(args.repository and args.repo_id), '--repository and --repo-id required')
    if args.preflight:
        _check(bool(args.runner_label), '--runner-label required for --preflight')
    elif args.verify:
        _check(
            bool(args.pr_kind and args.pr and args.base_sha and args.head_sha and args.merge_sha),
            '--pr-kind, --pr, --base-sha, --head-sha, and --merge-sha are required for standalone --verify (RR-14)',
        )
    else:
        _check(
            bool(args.pr and args.run and args.base_sha and args.head_sha and args.merge_sha
                 and args.workflow_sha and args.runner_label and args.pr_kind and args.target_lock_sha256),
            '--pr, --run, --base-sha, --head-sha, --merge-sha, --workflow-sha, '
            '--runner-label, --pr-kind, and --target-lock-sha256 are required for --supply',
        )
    api, gh, base = operator_api(args.gh, args.repository)
    if args.preflight:
        print(json.dumps(_preflight_repo(api, profile=profile, repository=args.repository,
                                         repo_id=args.repo_id, runner_label=args.runner_label), indent=2, sort_keys=True))
        return 0
    if args.verify:
        run_id, job_id, runner_id = args.verify
        exp_frozen = args.pr_kind in ('work_pr', 'oracle_amendment_pr')
        if exp_frozen:
            branches = api('/branches?protected=true')
            _check(isinstance(branches, list)
                   and any(isinstance(b, dict) and str(b.get('name', '')).startswith('prism/verification/epoch-') for b in branches),
                   f'no protected verification branch found for {args.pr_kind}')
        print(json.dumps(_verify_completed_run(api, gh, base, profile=profile, run_id=run_id,
                                               job_id=job_id, runner_id=runner_id,
                                               expected_frozen_bound=exp_frozen,
                                               expected_head_sha=args.head_sha,
                                               expected_runner_name=f'prism-chip-{run_id}',
                                               expected_pr_number=args.pr,
                                               expected_base_sha=args.base_sha,
                                               expected_merge_sha=args.merge_sha,
                                               repo_id=args.repo_id), indent=2, sort_keys=True))
        return 0
    res = supply_chip_runner(
        api=api, gh=gh, base=base, profile=profile, repository=args.repository, repo_id=args.repo_id,
        pr_number=args.pr, run_id=args.run, base_sha=args.base_sha, head_sha=args.head_sha,
        merge_sha=args.merge_sha, workflow_sha=args.workflow_sha, runner_label=args.runner_label,
        pr_kind=args.pr_kind, target_lock_sha256=args.target_lock_sha256,
        expected_toolchain_sha256=args.expected_toolchain_sha256,
        runner_timeout_sec=args.timeout_sec,
    )
    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
