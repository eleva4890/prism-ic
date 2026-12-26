"""Explicit opt-in only. GitHub CLI owns credentials; no Git push, arbitrary history or merge API."""
from datetime import datetime, timezone
import json
import re
import subprocess
from tempfile import TemporaryDirectory

from prism_core.canonical import canonical
from prism_core.repo_identity import (
    evaluate_github_repo_metadata,
    parse_origin_url,
    validate_repo_name,
)
from .git_snapshot import git
from .scaffold import OWNER


def _api(endpoint, payload=None):
    method = 'GET' if payload is None else 'POST'
    args = ['gh', 'api', '--hostname', 'github.com', '--method', method, endpoint]
    if payload is not None:
        args.extend(['--input', '-'])
    with TemporaryDirectory(prefix='prism-gh-') as cwd:
        proc = subprocess.run(args, input=canonical(payload) if payload is not None else b'', cwd=cwd,
                              timeout=45, capture_output=True)
    if proc.returncode or len(proc.stdout) > 4 * 1024**2:
        status = re.search(rb'\bHTTP (\d{3})\b', proc.stderr)
        reason = 'HTTP ' + status[1].decode() if status else f'exit {proc.returncode}'
        if not proc.returncode:
            reason = 'oversized response'
        raise ValueError(f'GitHub {method} failed ({reason}); inspect remote state before retrying')
    try:
        return json.loads(proc.stdout)
    except (UnicodeError, ValueError) as exc:
        raise ValueError('invalid GitHub response') from exc


def _require(ok, label):
    if not ok:
        raise ValueError(f'GitHub check failed: {label}')


def _identity(line, role):
    match = re.fullmatch(role + r' ([^<>\n]+) <([^<>\n]+)> (\d{1,10}) \+0000', line)
    if not match:
        raise ValueError('expected UTC Git identity')
    name, email, stamp = match.groups()
    return {'name': name, 'email': email, 'date': datetime.fromtimestamp(int(stamp), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}


def get(repo, endpoint):
    """Read a fixed, object-valued endpoint after checking the dedicated project origin."""
    data = _api(f'repos/{repo}/{endpoint}')
    _require(isinstance(data, dict), 'expected an API object')
    return data


def require_target(repo, base):
    data = _api(f'repos/{repo}')
    _require(isinstance(data, dict) and data.get('full_name') == repo and data.get('private') is True
             and data.get('visibility') == 'private' and data.get('fork') is False and data.get('archived') is False
             and data.get('default_branch') == 'main' and isinstance(data.get('owner'), dict)
             and data['owner'].get('type') == 'User' and data['owner'].get('login') == OWNER, 'private personal repo')
    _require_ref(repo, 'main', base)
    return data


def _require_ref(repo, name, revision, response=None):
    data = response if response is not None else _api(f'repos/{repo}/git/ref/heads/{name}')
    _require(isinstance(data, dict) and data.get('ref') == f'refs/heads/{name}' and isinstance(data.get('object'), dict)
             and data['object'].get('type') == 'commit' and data['object'].get('sha') == revision, 'branch SHA')


def inspect_remote_repo(
    repo,
    *,
    role='chip_dev',
    mode='chip',
    expected_repo_id=None,
    expected_owner_id=None,
    allowed_owners=None,
    expected_branch=None,
    expected_sha=None,
    require_private=None,
    allow_fork=False,
    allow_archived=False,
    dev_repo_id=None,
    dev_full_name=None,
):
    """Read-only GitHub API inspection via `gh api` using role-based identity checks."""
    data = _api(f'repos/{repo}')
    _require(isinstance(data, dict), 'expected an API object')
    branch_sha = None
    branch = expected_branch or (data.get('default_branch') if isinstance(data.get('default_branch'), str) else None)
    if expected_sha is not None and branch:
        ref_data = _api(f'repos/{repo}/git/ref/heads/{branch}')
        if isinstance(ref_data, dict) and isinstance(ref_data.get('object'), dict):
            branch_sha = ref_data['object'].get('sha')
    return evaluate_github_repo_metadata(
        data,
        role=role,
        mode=mode,
        expected_full_name=repo,
        expected_repo_id=expected_repo_id,
        expected_owner_id=expected_owner_id,
        allowed_owners=allowed_owners,
        expected_branch=expected_branch,
        expected_sha=expected_sha,
        branch_sha=branch_sha,
        require_private=require_private,
        allow_fork=allow_fork,
        allow_archived=allow_archived,
        dev_repo_id=dev_repo_id,
        dev_full_name=dev_full_name,
    )


def diagnose_origin(root, *, mode, role=None, expected_repo=None, allowed_owners=None):
    """Shared offline origin diagnosis used by init, doctor --strict, launch, and HG1 registration."""
    eff_role = role or ('mock_dev' if mode == 'mock' else ('undine_dev' if mode == 'undine' else 'chip_dev'))
    if expected_repo is not None:
        pre_name = validate_repo_name(
            expected_repo,
            mode=mode,
            role=eff_role,
            default_owner=OWNER,
            allowed_owners=allowed_owners,
        )
        if not pre_name['ok']:
            return {**pre_name, 'github_verified': False, 'remote_configured': False}
        if pre_name['is_local']:
            try:
                has_remote = bool(git(root, 'config', '--get-all', 'remote.origin.url').decode().strip())
            except ValueError:
                has_remote = False
            return {**pre_name, 'github_verified': False, 'remote_configured': has_remote}

    try:
        raw_lines = [
            line.strip()
            for line in git(root, 'config', '--get-all', 'remote.origin.url').decode().splitlines()
            if line.strip()
        ]
    except ValueError:
        raw_lines = []

    if not raw_lines:
        if mode == 'chip' and eff_role == 'chip_dev' and expected_repo is None:
            return {
                'ok': True,
                'role': eff_role,
                'mode': mode,
                'full_name': '',
                'is_local': True,
                'github_verified': False,
                'remote_configured': False,
                'code': 'local_only_unverified',
                'rule': 'no remote.origin.url configured',
                'reason': 'local-only chip repository (GitHub origin unverified; use local/<name> for local HG1 or configure origin)',
                'affected_stages': [],
                'fix_hint': 'Optional: git remote add origin https://github.com/<owner>/<repo>.git',
            }
        return {
            'ok': False,
            'role': eff_role,
            'mode': mode,
            'full_name': expected_repo or '',
            'is_local': False,
            'github_verified': False,
            'remote_configured': False,
            'code': 'missing_origin',
            'rule': 'remote.origin.url must match the registered GitHub repository',
            'reason': 'remote.origin.url is not configured',
            'affected_stages': ['doctor', 'hg1_register'],
            'fix_hint': 'git remote add origin https://github.com/<owner>/<repo>.git',
        }

    if len(raw_lines) != 1:
        return {
            'ok': False,
            'role': eff_role,
            'mode': mode,
            'full_name': expected_repo or '',
            'is_local': False,
            'github_verified': False,
            'remote_configured': True,
            'code': 'multiple_origins',
            'rule': 'exactly one remote.origin.url entry is allowed',
            'reason': f'found {len(raw_lines)} remote.origin.url entries',
            'affected_stages': ['doctor', 'hg1_register'],
            'fix_hint': 'Keep a single remote.origin.url via git remote set-url origin <url>',
        }

    parsed = parse_origin_url(raw_lines[0])
    if not parsed['ok']:
        return {
            'ok': False,
            'role': eff_role,
            'mode': mode,
            'full_name': expected_repo or '',
            'is_local': False,
            'github_verified': False,
            'remote_configured': True,
            'code': parsed['code'],
            'rule': 'plain github.com HTTPS or SSH origin without embedded credentials',
            'reason': parsed['reason'],
            'affected_stages': ['doctor', 'launch', 'hg1_register'],
            'fix_hint': parsed['fix_hint'],
        }

    target_repo = expected_repo if expected_repo is not None else parsed['full_name']
    name_res = validate_repo_name(
        target_repo,
        mode=mode,
        role=eff_role,
        default_owner=OWNER,
        allowed_owners=allowed_owners,
    )
    if not name_res['ok']:
        return {**name_res, 'github_verified': False, 'remote_configured': True, 'origin_full_name': parsed['full_name']}

    if parsed['full_name'] != target_repo:
        return {
            'ok': False,
            'role': eff_role,
            'mode': mode,
            'full_name': target_repo,
            'origin_full_name': parsed['full_name'],
            'is_local': False,
            'github_verified': False,
            'remote_configured': True,
            'code': 'origin_mismatch',
            'rule': 'remote.origin.url must exactly match target <owner>/<repo>',
            'reason': f'origin {parsed["full_name"]!r} does not match expected {target_repo!r}',
            'affected_stages': ['doctor', 'hg1_register'],
            'fix_hint': f'git remote set-url origin https://github.com/{target_repo}.git (or run tt-rename-check after a repo rename)',
        }

    return {
        **name_res,
        'host': parsed['host'],
        'origin_full_name': parsed['full_name'],
        'normalized_url': parsed['normalized_url'],
        'github_verified': False,
        'remote_configured': True,
    }


def require_origin(root, repo, *, mode, allowed_owners=None, role=None):
    # Publication is Mock-only. Native and generic chip observation is read-only.
    diag = diagnose_origin(root, mode=mode, role=role, expected_repo=repo, allowed_owners=allowed_owners)
    if not diag['ok']:
        code = diag.get('code', '')
        if code in ('origin_mismatch', 'missing_origin', 'multiple_origins', 'unexpected_host', 'unsupported_origin_format'):
            raise ValueError(f'GitHub check failed: origin ({diag["reason"]})')
        if code == 'token_in_origin_url':
            raise ValueError('GitHub check failed: embedded credentials in origin URL are forbidden')
        if mode == 'mock':
            raise ValueError(f'GitHub check failed: dedicated Mock repository ({diag["reason"]})')
        raise ValueError(f'GitHub check failed: dedicated chip repository ({diag["reason"]})')


def create_pr(source, repo, name, revision, path, body, brief):
    root, base = source.root, source.base
    require_origin(root, repo, mode='mock')
    headers, message = git(root, 'cat-file', 'commit', revision).decode().split('\n\n', 1)
    lines = headers.splitlines()
    _require(len(lines) == 4 and lines[1] == f'parent {base}', 'single-parent plain commit')
    tree = lines[0].removeprefix('tree ')
    commit = {'tree': tree, 'parents': [base], 'message': message,
              'author': _identity(lines[2], 'author'), 'committer': _identity(lines[3], 'committer')}
    user = _api('user')
    _require(isinstance(user, dict) and user.get('login') == OWNER, 'authenticated owner')
    require_target(repo, base)
    endpoint = f'repos/{repo}/git'
    _require(_api(f'{endpoint}/matching-refs/heads/{name}') == [], 'new remote ref required')
    source.capture((path,), fast=False)
    # Send just the validated DUT, not a pack containing local experiment or session history.
    base_tree = git(root, 'rev-parse', '--verify', base + '^{tree}').decode().strip()
    uploaded = _api(f'{endpoint}/trees', {'base_tree': base_tree, 'tree': [
        {'path': path, 'mode': '100644', 'type': 'blob', 'content': body.decode()}]})
    _require(isinstance(uploaded, dict) and uploaded.get('sha') == tree, 'uploaded tree')
    created = _api(f'{endpoint}/commits', commit)
    _require(isinstance(created, dict) and created.get('sha') == revision, 'uploaded commit')
    require_target(repo, base)
    ref = _api(f'{endpoint}/refs', {'ref': f'refs/heads/{name}', 'sha': revision})
    _require(isinstance(ref, dict), 'create-only branch response')
    _require_ref(repo, name, revision, ref)
    _require_ref(repo, name, revision)
    require_target(repo, base)
    result = _api(f'repos/{repo}/pulls', {'title': f'PRISM Mock: {name}', 'head': name, 'base': 'main',
                                        'body': brief, 'draft': True})
    _require(isinstance(result, dict) and type(result.get('number')) is int and result['number'] > 0
             and result.get('draft') is True and result.get('state') == 'open', 'open draft PR')
    for key, branch, sha in [('base', 'main', base), ('head', name, revision)]:
        side = result.get(key)
        _require(isinstance(side, dict) and side.get('ref') == branch and side.get('sha') == sha
                 and isinstance(side.get('repo'), dict) and side['repo'].get('full_name') == repo, f'PR {key}')
    return f'https://github.com/{repo}/pull/{result["number"]}'
