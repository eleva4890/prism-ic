"""Explicit opt-in only. GitHub CLI owns credentials; no Git push, arbitrary history or merge API."""
from datetime import datetime, timezone
import json
import re
import subprocess
from tempfile import TemporaryDirectory

from prism_core.canonical import canonical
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


def require_origin(root, repo, *, mode):
    # Publication is Mock-only. Native and generic chip observation is read-only.
    if mode == 'chip':
        if isinstance(repo, str) and repo.startswith('local/'):
            _require(bool(re.fullmatch(r'local/[a-z0-9][a-z0-9_-]{0,63}', repo)), 'local chip repository')
            return
        _require(
            isinstance(repo, str)
            and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9._-]{0,63}', repo))
            and repo not in (f'{OWNER}/prism', f'{OWNER}/prism-ic',
                             f'{OWNER}/prism-chip-template', f'{OWNER}/prism-chip-template-public'),
            'dedicated chip repository',
        )
        origin = git(root, 'config', '--get-all', 'remote.origin.url').decode().strip().removesuffix('.git')
        _require(origin in (f'https://github.com/{repo}', f'git@github.com:{repo}', f'ssh://git@github.com/{repo}'), 'origin')
        return
    if mode == 'undine':
        _require(bool(re.fullmatch(re.escape(OWNER) + r'/prism-(?!mock-)[a-z0-9][a-z0-9-]{0,63}', repo))
                 and repo not in (f'{OWNER}/prism', f'{OWNER}/prism-ic',
                                  f'{OWNER}/prism-chip-template', f'{OWNER}/prism-chip-template-public'),
                 'dedicated chip repository')
    else:
        _require(mode == 'mock' and re.fullmatch(re.escape(OWNER) + r'/prism-mock-[a-z0-9][a-z0-9-]{0,63}', repo),
                 'dedicated Mock repository')
    origin = git(root, 'config', '--get-all', 'remote.origin.url').decode().strip().removesuffix('.git')
    _require(origin in (f'https://github.com/{repo}', f'git@github.com:{repo}', f'ssh://git@github.com/{repo}'), 'origin')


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
