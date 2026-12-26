"""Role-based repository identity, origin validation, and safe rename checks (P1-A).

Pure deterministic policy layer (`prism_core`): zero network calls, zero filesystem I/O,
and zero mutation of existing ledger signatures or historical evidence.
"""
import re
from typing import Any

from .attestation import positive_id
from .canonical import commit_sha

PROTECTED_REPOS = frozenset({
    'eleva4890/prism',
    'eleva4890/prism-ic',
    'eleva4890/prism-chip-template',
    'eleva4890/prism-chip-template-public',
})

PROTECTED_REPO_NAMES = frozenset({
    'prism',
    'prism-ic',
    'prism-chip-template',
    'prism-chip-template-public',
})

VALID_ROLES = frozenset({
    'chip_dev',
    'tt_submission',
    'tt_read_import',
    'mock_dev',
    'undine_dev',
})

TT_CHANGE_REPO_GUIDE = 'https://tinytapeout.com/guides/change-project-repo/'

_OWNER_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$')
_REPO_NAME_RE = re.compile(r'^[A-Za-z0-9._-]{1,100}$')
_LOCAL_REPO_RE = re.compile(r'^local/[a-z0-9][a-z0-9_-]{0,63}$')
_MOCK_NAME_RE = re.compile(r'^prism-mock-[a-z0-9][a-z0-9-]{0,63}$')
_UNDINE_NAME_RE = re.compile(r'^prism-(?!mock-)[a-z0-9][a-z0-9-]{0,63}$')


def _redact_url_hint(url: str) -> str:
    """Never echo credentials or embedded tokens in diagnostics."""
    if not isinstance(url, str):
        return '<non-string>'
    cleaned = url.strip()
    if '://' in cleaned:
        scheme, rest = cleaned.split('://', 1)
        if '@' in rest.split('/', 1)[0]:
            after_at = rest.split('@', 1)[1]
            return f'{scheme}://<redacted>@{after_at}'
    return cleaned


def parse_origin_url(url: str, *, allowed_host: str = 'github.com') -> dict[str, Any]:
    """Parse a Git remote URL without leaking credentials. Rejects token-embedded URLs."""
    if not isinstance(url, str) or not url.strip():
        return {
            'ok': False,
            'code': 'missing_origin',
            'reason': 'remote.origin.url is empty or unset',
            'fix_hint': 'git remote add origin https://github.com/<owner>/<repo>.git (or use local/<name> for local-only chip mode)',
        }
    raw = url.strip()
    if any(c in raw for c in ('\n', '\r', '\x00', ' ', '\t')):
        return {
            'ok': False,
            'code': 'malformed_origin_url',
            'reason': 'remote.origin.url contains whitespace or control characters',
            'fix_hint': 'Set a plain https://github.com/<owner>/<repo>.git or git@github.com:<owner>/<repo>.git URL',
        }

    # Reject HTTPS/HTTP URLs with embedded userinfo/tokens and NEVER echo the token!
    https_match = re.fullmatch(r'https?://([^/]+)/(.+)', raw)
    if https_match:
        authority, path_part = https_match.groups()
        if '@' in authority:
            return {
                'ok': False,
                'code': 'token_in_origin_url',
                'reason': 'embedded credentials or token in remote.origin.url are forbidden',
                'actual': _redact_url_hint(raw),
                'fix_hint': 'Remove credentials from remote.origin.url and let gh / git credential helper authenticate',
            }
        if not raw.startswith('https://'):
            return {
                'ok': False,
                'code': 'insecure_origin_scheme',
                'reason': 'plain http:// origin URL is forbidden; use https:// or ssh',
                'actual': raw,
                'fix_hint': f'git remote set-url origin https://{allowed_host}/<owner>/<repo>.git',
            }
        host = authority.lower()
        scheme = 'https'
    else:
        scp_match = re.fullmatch(r'git@([^:/]+):(.+)', raw)
        ssh_match = re.fullmatch(r'ssh://git@([^/:]+)(?::\d+)?/(.+)', raw)
        if scp_match:
            host, path_part = scp_match.group(1).lower(), scp_match.group(2)
            scheme = 'ssh-scp'
        elif ssh_match:
            host, path_part = ssh_match.group(1).lower(), ssh_match.group(2)
            scheme = 'ssh'
        else:
            return {
                'ok': False,
                'code': 'unsupported_origin_format',
                'reason': 'unsupported remote.origin.url format',
                'actual': _redact_url_hint(raw),
                'fix_hint': f'Use https://{allowed_host}/<owner>/<repo>.git or git@{allowed_host}:<owner>/<repo>.git',
            }

    if host != allowed_host.lower():
        return {
            'ok': False,
            'code': 'unexpected_host',
            'reason': f'origin host {host!r} does not match expected {allowed_host!r}',
            'actual': f'{host}/...',
            'fix_hint': f'Point origin to {allowed_host} for GitHub verification, or work local-only',
        }

    stripped = path_part[:-4] if path_part.endswith('.git') else path_part
    parts = stripped.split('/')
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return {
            'ok': False,
            'code': 'invalid_repo_path',
            'reason': 'origin path must have exact <owner>/<repo> structure',
            'actual': stripped,
            'fix_hint': f'git remote set-url origin https://{allowed_host}/<owner>/<repo>.git',
        }
    owner, name = parts
    full_name = f'{owner}/{name}'
    return {
        'ok': True,
        'host': host,
        'scheme': scheme,
        'owner': owner,
        'name': name,
        'full_name': full_name,
        'normalized_url': f'https://{host}/{full_name}',
    }


def validate_repo_name(
    full_name: str,
    *,
    mode: str,
    role: str = 'chip_dev',
    default_owner: str = 'eleva4890',
    allowed_owners: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Validate repository identifier by mode and role without imposing `prism-` prefix on chip/TT repos."""
    if role not in VALID_ROLES:
        raise ValueError(f'unknown repository role: {role!r}')
    if not isinstance(full_name, str) or not full_name:
        return {
            'ok': False,
            'role': role,
            'mode': mode,
            'full_name': '',
            'is_local': False,
            'code': 'empty_repo_name',
            'rule': 'non-empty repository identifier required',
            'reason': 'repository name is empty',
            'affected_stages': ['doctor', 'hg1_register'],
            'fix_hint': 'Specify <owner>/<repo> or local/<name> (chip mode)',
        }

    if mode == 'chip' and role == 'chip_dev' and full_name.startswith('local/'):
        ok = bool(_LOCAL_REPO_RE.fullmatch(full_name))
        return {
            'ok': ok,
            'role': role,
            'mode': mode,
            'full_name': full_name,
            'is_local': True,
            'code': 'ok' if ok else 'invalid_local_repo_name',
            'rule': 'local/[a-z0-9][a-z0-9_-]{0,63}',
            'reason': 'local-only chip repository (GitHub remote unverified)' if ok else 'invalid local chip identifier',
            'affected_stages': [] if ok else ['hg1_register'],
            'fix_hint': '' if ok else 'Use local/<lowercase-alnum-dash-underscore> (1..64 chars)',
        }

    if full_name.count('/') != 1:
        return {
            'ok': False,
            'role': role,
            'mode': mode,
            'full_name': full_name,
            'is_local': False,
            'code': 'invalid_full_name',
            'rule': '<owner>/<repo>',
            'reason': 'repository name must be in <owner>/<repo> format',
            'affected_stages': ['doctor', 'hg1_register'],
            'fix_hint': 'Use <owner>/<repo> without trailing .git',
        }

    owner, name = full_name.split('/', 1)
    low_full = full_name.lower()
    low_name = name.lower()

    if not _OWNER_RE.fullmatch(owner) or not _REPO_NAME_RE.fullmatch(name) or name in ('.', '..') or low_name.endswith('.git'):
        return {
            'ok': False,
            'role': role,
            'mode': mode,
            'full_name': full_name,
            'is_local': False,
            'code': 'invalid_github_repo_syntax',
            'rule': 'valid GitHub <owner>/<name> (1..100 chars, not . / .. / *.git)',
            'reason': f'invalid GitHub repository name: {full_name}',
            'affected_stages': ['doctor', 'hg1_register', 'tt_submission'],
            'fix_hint': 'Use a valid GitHub <owner>/<repo> identifier',
        }

    # Never allow writing/registering PRISM engine or official templates as chip/submission repos.
    if role != 'tt_read_import' and (low_full in PROTECTED_REPOS or (owner.lower() == default_owner.lower() and low_name in PROTECTED_REPO_NAMES)):
        return {
            'ok': False,
            'role': role,
            'mode': mode,
            'full_name': full_name,
            'is_local': False,
            'code': 'protected_prism_repository',
            'rule': 'PRISM engine and official template repositories cannot be registered as chip or submission repos',
            'reason': f'{full_name} is a protected PRISM engine/template repository',
            'affected_stages': ['doctor', 'launch', 'hg1_register', 'tt_submission'],
            'fix_hint': 'Create or clone a dedicated chip repository separate from PRISM engine and templates',
        }

    if mode == 'mock' or role == 'mock_dev':
        ok = owner == default_owner and bool(_MOCK_NAME_RE.fullmatch(name))
        return {
            'ok': ok,
            'role': role,
            'mode': mode,
            'full_name': full_name,
            'is_local': False,
            'code': 'ok' if ok else 'dedicated_mock_repository_required',
            'rule': f'{default_owner}/prism-mock-[a-z0-9][a-z0-9-]{{0,63}}',
            'reason': 'dedicated Mock repository' if ok else f'{full_name} does not match dedicated Mock repository rule',
            'affected_stages': [] if ok else ['doctor', 'hg1_register'],
            'fix_hint': '' if ok else f'Use {default_owner}/prism-mock-<name> for mock mode',
        }

    if mode == 'undine' or role == 'undine_dev':
        ok = owner == default_owner and bool(_UNDINE_NAME_RE.fullmatch(name)) and low_full not in PROTECTED_REPOS
        return {
            'ok': ok,
            'role': role,
            'mode': mode,
            'full_name': full_name,
            'is_local': False,
            'code': 'ok' if ok else 'dedicated_undine_repository_required',
            'rule': f'{default_owner}/prism-(?!mock-)[a-z0-9][a-z0-9-]{{0,63}}',
            'reason': 'dedicated Undine repository' if ok else f'{full_name} does not match dedicated Undine repository rule',
            'affected_stages': [] if ok else ['doctor', 'hg1_register'],
            'fix_hint': '' if ok else f'Use {default_owner}/prism-<name> (not prism-mock-*) for undine mode, or switch to --mode chip',
        }

    # Generic chip / Tiny Tapeout roles:
    # Reserve `prism-mock-*` strictly for Mock mode so mock benchmarks never mix with real chip/TT repos.
    if role != 'tt_read_import' and low_name.startswith('prism-mock-'):
        return {
            'ok': False,
            'role': role,
            'mode': mode,
            'full_name': full_name,
            'is_local': False,
            'code': 'mock_prefix_reserved',
            'rule': 'prism-mock-* repository names are reserved for mock mode',
            'reason': f'{full_name} uses reserved prism-mock-* prefix',
            'affected_stages': ['doctor', 'launch', 'hg1_register', 'tt_submission'],
            'fix_hint': 'Use a non-mock repository name for chip mode or switch to --mode mock',
        }

    if allowed_owners is not None:
        allowed_set = {o.strip().lower() for o in allowed_owners if isinstance(o, str) and o.strip()}
        if not allowed_set or owner.lower() not in allowed_set:
            return {
                'ok': False,
                'role': role,
                'mode': mode,
                'full_name': full_name,
                'is_local': False,
                'code': 'owner_not_allowed',
                'rule': f'owner must be in explicitly permitted list: {sorted(allowed_set)}',
                'reason': f'owner {owner!r} is not in allowed owners {sorted(allowed_set)}',
                'affected_stages': ['doctor', 'hg1_register', 'tt_submission'],
                'fix_hint': 'Select an allowed personal/organization owner explicitly or transfer/clone to an allowed owner',
            }

    return {
        'ok': True,
        'role': role,
        'mode': mode,
        'full_name': full_name,
        'is_local': False,
        'code': 'ok',
        'rule': 'valid dedicated chip/Tiny Tapeout GitHub repository (any prefix/case/symbol allowed by GitHub)',
        'reason': f'valid {role} repository name ({full_name})',
        'affected_stages': [],
        'fix_hint': '',
    }


def evaluate_github_repo_metadata(
    meta: dict[str, Any],
    *,
    role: str,
    mode: str = 'chip',
    expected_full_name: str | None = None,
    expected_repo_id: int | None = None,
    expected_owner_id: int | None = None,
    allowed_owners: tuple[str, ...] | None = None,
    expected_branch: str | None = None,
    expected_sha: str | None = None,
    branch_sha: str | None = None,
    require_private: bool | None = None,
    allow_fork: bool = False,
    allow_archived: bool = False,
    dev_repo_id: int | None = None,
    dev_full_name: str | None = None,
    host: str = 'github.com',
) -> dict[str, Any]:
    """Deterministically verify GitHub repository identity, ownership, visibility, and branch SHA by role."""
    if role not in VALID_ROLES:
        raise ValueError(f'unknown repository role: {role!r}')
    if not isinstance(meta, dict):
        raise ValueError('expected GitHub repository metadata object')

    violations: list[dict[str, str]] = []
    full_name = meta.get('full_name')
    repo_id = meta.get('id')
    owner_obj = meta.get('owner')
    owner_login = owner_obj.get('login') if isinstance(owner_obj, dict) else None
    owner_id = owner_obj.get('id') if isinstance(owner_obj, dict) else None
    owner_type = owner_obj.get('type') if isinstance(owner_obj, dict) else None
    is_private = meta.get('private')
    visibility = meta.get('visibility') or ('private' if is_private is True else ('public' if is_private is False else 'unknown'))
    is_fork = meta.get('fork')
    is_archived = meta.get('archived')
    default_branch = meta.get('default_branch')
    perms = meta.get('permissions') if isinstance(meta.get('permissions'), dict) else None

    if host.lower() != 'github.com':
        violations.append({'code': 'unexpected_host', 'detail': f'host {host!r} is not github.com'})

    if not isinstance(full_name, str) or not full_name:
        violations.append({'code': 'missing_full_name', 'detail': 'missing repository full_name'})
    else:
        name_chk = validate_repo_name(full_name, mode=mode, role=role, allowed_owners=allowed_owners)
        if not name_chk['ok']:
            violations.append({'code': name_chk['code'], 'detail': name_chk['reason']})
        if expected_full_name is not None and full_name != expected_full_name:
            violations.append({
                'code': 'full_name_mismatch',
                'detail': f'remote full_name {full_name!r} differs from expected {expected_full_name!r}',
            })

    if type(repo_id) is not int or repo_id <= 0:
        violations.append({'code': 'invalid_repo_id', 'detail': 'missing positive integer repository id'})
    elif expected_repo_id is not None and repo_id != positive_id(expected_repo_id):
        violations.append({
            'code': 'repo_id_mismatch',
            'detail': f'repository ID {repo_id} differs from expected {expected_repo_id} (possible name reuse by a different repo)',
        })

    if type(owner_id) is not int or owner_id <= 0 or not isinstance(owner_login, str) or not owner_login:
        violations.append({'code': 'invalid_owner', 'detail': 'missing owner.id or owner.login'})
    else:
        if expected_owner_id is not None and owner_id != positive_id(expected_owner_id):
            violations.append({
                'code': 'owner_transfer_detected',
                'detail': f'owner ID {owner_id} ({owner_login}) differs from expected owner ID {expected_owner_id}',
            })
        if owner_type not in ('User', 'Organization'):
            violations.append({'code': 'unsupported_owner_type', 'detail': f'unexpected owner type: {owner_type!r}'})

    if type(is_private) is not bool:
        violations.append({'code': 'missing_visibility', 'detail': 'missing boolean private flag'})
    elif require_private is True and is_private is not True:
        violations.append({'code': 'private_repo_required', 'detail': f'role {role} policy requires private visibility (actual: {visibility})'})
    elif require_private is False and is_private is not False:
        violations.append({'code': 'public_repo_required', 'detail': f'role {role} policy requires public visibility (actual: {visibility})'})

    if is_fork is True and not allow_fork:
        violations.append({'code': 'fork_not_allowed', 'detail': f'forked repository is rejected for role {role}'})
    if is_archived is True and not allow_archived:
        violations.append({'code': 'archived_not_allowed', 'detail': f'archived repository is rejected for role {role}'})

    # Permissions check when returned by GitHub API
    if perms is not None:
        if role in ('chip_dev', 'tt_submission', 'mock_dev', 'undine_dev'):
            if perms.get('push') is not True and perms.get('admin') is not True:
                violations.append({'code': 'insufficient_permissions', 'detail': f'role {role} requires push/admin permission'})
        elif role == 'tt_read_import':
            if perms.get('pull') is False:
                violations.append({'code': 'insufficient_permissions', 'detail': 'read permission required for tt_read_import'})

    # Separate submission repository boundary (P1-A.3: keep distinct repo_id between chip_dev and tt_submission)
    if role == 'tt_submission':
        if dev_repo_id is not None and type(repo_id) is int and repo_id == positive_id(dev_repo_id):
            violations.append({
                'code': 'same_repo_id_as_dev',
                'detail': 'submission repository must have a distinct repository ID from the PRISM development repository',
            })
        if dev_full_name is not None and isinstance(full_name, str) and full_name.lower() == dev_full_name.lower():
            violations.append({
                'code': 'same_repo_name_as_dev',
                'detail': 'submission repository must be distinct from the PRISM development repository',
            })

    if not isinstance(default_branch, str) or not default_branch:
        violations.append({'code': 'missing_default_branch', 'detail': 'missing default_branch'})
    elif expected_branch is not None and default_branch != expected_branch:
        violations.append({
            'code': 'default_branch_mismatch',
            'detail': f'default_branch {default_branch!r} differs from expected {expected_branch!r}',
        })

    if expected_sha is not None:
        want_sha = commit_sha(expected_sha)
        if branch_sha is None:
            violations.append({'code': 'branch_sha_unverified', 'detail': 'target branch SHA was not provided for verification'})
        elif commit_sha(branch_sha) != want_sha:
            violations.append({
                'code': 'branch_sha_mismatch',
                'detail': f'remote branch SHA {branch_sha[:12]} differs from expected {want_sha[:12]}',
            })

    if role == 'tt_read_import':
        vis_note = f'visibility={visibility} (read-only import accepts both public and private repos)'
    elif role == 'tt_submission':
        vis_note = f'visibility={visibility} (Tiny Tapeout visibility depends on the chosen shuttle/account path; PRISM never auto-publishes)'
    else:
        vis_note = f'visibility={visibility} (PRISM never changes repository visibility)'

    return {
        'schema': 'prism.repo-identity-check/v1',
        'ok': len(violations) == 0,
        'role': role,
        'mode': mode,
        'host': host,
        'full_name': full_name if isinstance(full_name, str) else '',
        'repo_id': repo_id if type(repo_id) is int else None,
        'owner_login': owner_login if isinstance(owner_login, str) else '',
        'owner_id': owner_id if type(owner_id) is int else None,
        'owner_type': owner_type if isinstance(owner_type, str) else '',
        'visibility': visibility,
        'visibility_requirement_note': vis_note,
        'fork': bool(is_fork),
        'archived': bool(is_archived),
        'default_branch': default_branch if isinstance(default_branch, str) else '',
        'branch_sha': branch_sha,
        'violations': violations,
        'can_promote': False,
        'can_publish': False,
    }


def evaluate_repo_rename(
    *,
    old_repo: str,
    old_repo_id: int,
    old_owner_id: int,
    old_origin_url: str,
    new_origin_url: str,
    new_meta: dict[str, Any],
    target_sha: str,
    current_branch_sha: str,
    mode: str = 'chip',
    is_submission_repo: bool = False,
    allowed_owners: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Verify a GitHub repository rename without mutating historical signatures or evidence (P1-A.4)."""
    expected_sha = commit_sha(target_sha)
    actual_sha = commit_sha(current_branch_sha)
    old_id = positive_id(old_repo_id)
    old_owner = positive_id(old_owner_id)

    old_parsed = parse_origin_url(old_origin_url)
    new_parsed = parse_origin_url(new_origin_url)
    violations: list[dict[str, str]] = []

    if not old_parsed['ok']:
        violations.append({'code': 'invalid_old_origin', 'detail': old_parsed['reason']})
    elif old_parsed['full_name'] != old_repo:
        violations.append({
            'code': 'old_origin_mismatch',
            'detail': f'old origin {old_parsed["full_name"]!r} differs from registered {old_repo!r}',
        })

    if not new_parsed['ok']:
        violations.append({'code': 'invalid_new_origin', 'detail': new_parsed['reason']})
    new_full = new_parsed.get('full_name', '') if new_parsed['ok'] else ''

    if new_full and new_full == old_repo:
        violations.append({'code': 'repo_not_renamed', 'detail': 'new repository name is identical to old repository name'})

    role = 'tt_submission' if is_submission_repo else 'chip_dev'
    meta_chk = evaluate_github_repo_metadata(
        new_meta,
        role=role,
        mode=mode,
        expected_full_name=new_full or None,
        expected_repo_id=old_id,
        expected_owner_id=old_owner,
        allowed_owners=allowed_owners,
        expected_sha=expected_sha,
        branch_sha=actual_sha,
    )
    violations.extend(meta_chk['violations'])

    ok = len(violations) == 0
    return {
        'schema': 'prism.repo-rename-check/v1',
        'ok': ok,
        'old_repo': old_repo,
        'new_repo': new_full,
        'repo_id': old_id,
        'owner_id': old_owner,
        'verified_sha': expected_sha,
        'preserve_old_evidence': True,
        'mutates_existing_signatures': False,
        'migration_options': (
            ['confirmed_alias_migration', 'reapprove_under_new_name'] if ok else ['reapprove_under_new_name_after_fixing_violations']
        ),
        'impacts': {
            'update_git_remote_required': ok,
            'update_links_required': ok,
            'rerun_ci_required': False if ok else True,
            'tt_resubmit_required': bool(ok and is_submission_repo),
            'tt_change_repo_guide': TT_CHANGE_REPO_GUIDE if is_submission_repo else '',
        },
        'violations': violations,
        'can_promote': False,
    }
