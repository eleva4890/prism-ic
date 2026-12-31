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


def _sha256_file(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_egress_policy(domains: list[str] | set[str]) -> None:
    """Confirm Squid egress allowlist hash and coverage of GitHub Actions results endpoints."""
    _check(_sha256_file(EGRESS_CONF) == EGRESS_CONF_SHA256, 'unreviewed egress.conf policy')
    match = re.search(r'(?m)^acl logs dstdom_regex -n (.+)$', EGRESS_CONF.read_text(encoding='utf-8'))
    _check(match is not None, 'missing results domain allowlist in egress.conf')
    assert match is not None
    pattern = match.group(1)
    expected = {f'productionresultssa{i}.blob.core.windows.net' for i in (*range(20), *range(30, 50), *range(100, 200))}
    _check(expected <= set(domains) and all(re.fullmatch(pattern, host) for host in expected),
           'unconfirmed GitHub Actions results endpoints')


def _extract_job_log(archive: bytes) -> str:
    _check(0 < len(archive) < 2 * 1024**2, 'missing or oversized Actions log archive')
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        candidates = [info for info in zf.infolist() if re.fullmatch(r'0_[^/]+\.txt', info.filename)]
        _check(len(candidates) == 1 and 0 < candidates[0].file_size < 2 * 1024**2,
               'expected one bounded Actions job log entry')
        return zf.read(candidates[0]).decode('utf-8', errors='replace')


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
            finally:
                if reg.poll() is None:
                    reg.kill()
    finally:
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


def _verify_queued_pr_job(api, *, repository: str, repo_id: int, run_id: int, pr_number: int,
                          head_sha: str, runner_label: str) -> tuple[int, tuple[str, ...]]:
    run_data = api(f'/actions/runs/{run_id}')
    _check(run_data['id'] == run_id and run_data['event'] == 'pull_request'
           and run_data['run_attempt'] == 1 and run_data['status'] == 'queued'
           and run_data['repository']['id'] == repo_id
           and run_data['repository']['full_name'] == repository
           and run_data['head_repository']['id'] == repo_id
           and run_data['head_sha'] == head_sha,
           'unexpected or non-queued pull_request run (fork PRs rejected)')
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


@contextmanager
def chip_egress_sidecar(proxy_image: str, run_id: int):
    """Launch a hardened Squid CONNECT-only sidecar bridging an internal runner network to GitHub."""
    _check(bool(re.fullmatch(r'sha256:[0-9a-f]{64}', proxy_image)), 'immutable local proxy image ID required')
    _check(_sha256_file(EGRESS_CONF) == EGRESS_CONF_SHA256, 'unreviewed egress.conf policy')
    uid = uuid.uuid4().hex[:12]
    private = f'prism-chip-{run_id}-{uid}-local'
    public = f'prism-chip-{run_id}-{uid}-uplink'
    proxy_name = f'prism-chip-proxy-{run_id}-{uid}'
    made: list[str] = []
    container: str | None = None
    with TemporaryDirectory(prefix='prism-chip-egress-') as temp:
        cfg_path = Path(temp) / 'squid.conf'
        text = EGRESS_CONF.read_text(encoding='utf-8')
        marker = 'acl actions dstdomain -n '
        _check(text.count(marker) == 1, 'expected exact CONNECT policy marker in egress.conf')
        text = text.replace(marker, marker + 'codeload.github.com ')
        cfg_path.write_text(text, encoding='utf-8')
        cfg_path.chmod(0o644)
        _check(',' not in str(cfg_path), 'invalid proxy config mount path')
        try:
            for net_name, extra in ((private, ['--internal']), (public, [])):
                sp.run(['docker', 'network', 'create', *extra, net_name], check=True)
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
        finally:
            if container:
                sp.run(['docker', 'rm', '-f', container], check=False, stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=30)
            for net_name in reversed(made):
                sp.run(['docker', 'network', 'rm', net_name], check=False, stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=30)


def _verify_completed_run(api, gh: list[str], base: str, *, profile: dict, run_id: int,
                          job_id: int, runner_id: int,
                          expected_frozen_bound: bool | None = None) -> dict:
    run_data = api(f'/actions/runs/{run_id}')
    _check(run_data['status'] == 'completed' and run_data['conclusion'] == 'success'
           and run_data['run_attempt'] == 1, 'run did not complete successfully')
    jobs = api(f'/actions/runs/{run_id}/attempts/1/jobs')['jobs']
    _check(len(jobs) == 1 and jobs[0]['id'] == job_id and jobs[0]['runner_id'] == runner_id
           and jobs[0]['conclusion'] == 'success', 'unexpected completed job or runner ID')
    raw_log = sp.check_output([*gh, '--method', 'GET', base + f'/actions/runs/{run_id}/attempts/1/logs'], timeout=30)
    proof = confirm_chip_actions_log(
        _extract_job_log(raw_log),
        expected_lock_sha256=profile['lock_sha256'],
        expected_toolchain_sha256=profile['toolchain_sha256'],
        expected_frozen_bound=expected_frozen_bound,
    )
    _check(not api(f'/actions/runs/{run_id}/artifacts')['total_count'], 'unexpected uploaded artifacts')
    _check(not api('/actions/runners')['total_count'], 'runner still registered')
    return {
        'status': 'verified',
        'run_id': run_id,
        'job_id': job_id,
        'runner_id': runner_id,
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
    boot_fn=None,
) -> dict:
    """Admit and supply exactly one disposable hardened JIT runner for a queued generic chip PR job."""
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
    job_id, job_labels = _verify_queued_pr_job(
        api,
        repository=repository,
        repo_id=repo_id,
        run_id=run_id,
        pr_number=pr_number,
        head_sha=head_sha,
        runner_label=runner_label,
    )
    name = f'prism-chip-{run_id}'
    with one_chip_jit_runner(api, gh, base, name, job_labels) as (runner_id, config_stream):
        if boot_fn is not None:
            boot_fn(profile, name, config_stream)
        else:
            with chip_egress_sidecar(profile['proxy_image'], run_id) as (net_name, proxy_ip):
                cmd = build_disposable_runner_command(
                    runner_image=profile['runner_image'],
                    container_name=name,
                    network_name=net_name,
                    proxy_ip=proxy_ip,
                )
                sp.run(cmd, stdin=config_stream, timeout=3600, check=True)
    for _ in range(30):
        if api(f'/actions/runs/{run_id}')['status'] == 'completed':
            break
        time.sleep(2)
    verified = _verify_completed_run(
        api, gh, base, profile=profile, run_id=run_id, job_id=job_id, runner_id=runner_id,
        expected_frozen_bound=bool(admission['requires_frozen_provenance']),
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
    api, gh, base = operator_api(args.gh, args.repository)
    if args.preflight:
        _check(bool(args.runner_label), '--runner-label required for --preflight')
        print(json.dumps(_preflight_repo(api, profile=profile, repository=args.repository,
                                         repo_id=args.repo_id, runner_label=args.runner_label), indent=2, sort_keys=True))
        return 0
    if args.verify:
        run_id, job_id, runner_id = args.verify
        exp_frozen = None
        if args.pr_kind is not None:
            exp_frozen = args.pr_kind in ('work_pr', 'oracle_amendment_pr')
        print(json.dumps(_verify_completed_run(api, gh, base, profile=profile, run_id=run_id,
                                               job_id=job_id, runner_id=runner_id,
                                               expected_frozen_bound=exp_frozen), indent=2, sort_keys=True))
        return 0
    res = supply_chip_runner(
        api=api, gh=gh, base=base, profile=profile, repository=args.repository, repo_id=args.repo_id,
        pr_number=args.pr, run_id=args.run, base_sha=args.base_sha, head_sha=args.head_sha,
        merge_sha=args.merge_sha, workflow_sha=args.workflow_sha, runner_label=args.runner_label,
        pr_kind=args.pr_kind, target_lock_sha256=args.target_lock_sha256,
        expected_toolchain_sha256=args.expected_toolchain_sha256,
    )
    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
