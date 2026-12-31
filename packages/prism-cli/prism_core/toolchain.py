"""Pure chip-side EDA/PDK toolchain declaration, version constraints, and lock compilation.

Zero I/O, zero floats, and zero hardcoded PDK names or paths.
All PDK/tool installation metadata lives strictly in external recipe JSON files.
"""
import re
from typing import Any

from .canonical import digest

TOOLCHAIN_SCHEMA = 'prism.toolchain/v1'
TOOLCHAIN_LOCK_SCHEMA = 'prism.toolchain-lock/v1'
TOOLCHAIN_LOCK_STAMP_SCHEMA = 'prism.toolchain-lock-stamp/v1'
EDA_RUNNER_PROFILE_SCHEMA = 'prism.eda-runner-profile/v1'
CI_TOOLCHAIN_CHECK_SCHEMA = 'prism.toolchain-ci-check/v1'
RECIPE_SCHEMA = 'prism.toolchain-recipe/v1'
TOOLCHAIN_PATH = 'governance/toolchain.json'
PINNED_ACTIONS_RUNNER_VERSION = '2.339.1'
PINNED_ACTIONS_RUNNER_SHA256 = '54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f'
VALID_CI_PR_KINDS = ('pre_freeze_l1', 'work_pr', 'oracle_amendment_pr', 'epoch_transition_pr')

_REPO_FULL_NAME_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
_RUNNER_LABEL_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')

_ID_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,47}$')
_PDK_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
_COMMIT_RE = re.compile(r'^[0-9a-f]{40}$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_DIGEST_RE = re.compile(r'^sha256:[0-9a-f]{64}$')
_WORK_ID_RE = re.compile(r'^W_[A-Za-z0-9_]{1,40}$')
_VERSION_NUM_RE = re.compile(r'^\d+(?:\.\d+){0,3}$')
_VERSION_CLAUSE_RE = re.compile(r'^(==|>=|<=|>|<)?(\d+(?:\.\d+){0,3})$')
_FORBIDDEN_CHARS_RE = re.compile(r'[;|&$`><\n\r\t\x00\\/:]|://|\.\.')
_BINARY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$')
_PY_MOD_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_.]*$')
_HTTPS_URL_RE = re.compile(r'^https://[A-Za-z0-9._~:/?#\[\]@!$&\'()*+,;=%{}-]+$')
_IMAGE_REPO_RE = re.compile(r'^[a-z0-9][a-z0-9._/-]{1,127}$')
_APT_PKG_RE = re.compile(r'^[a-z0-9][a-z0-9.+-]{0,63}$')
_REL_PATH_RE = re.compile(r'^[A-Za-z0-9._/@*+-]+$')


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def _check_safe_token(value: Any, pattern: re.Pattern[str], field: str) -> str:
    _require(isinstance(value, str) and bool(value), f'{field} must be a non-empty string')
    if _FORBIDDEN_CHARS_RE.search(value):
        raise ValueError(f'{field} contains forbidden path, URL, or shell characters')
    _require(bool(pattern.fullmatch(value)), f'invalid {field}: {value!r}')
    return value


def _check_rel_path(value: Any, field: str) -> str:
    _require(isinstance(value, str) and bool(value) and len(value) <= 160, f'{field} must be a relative path')
    _require(not value.startswith('/') and '..' not in value.split('/'), f'{field} must stay relative without ..')
    _require(bool(_REL_PATH_RE.fullmatch(value)), f'invalid relative path in {field}: {value!r}')
    return value


def _check_archive_list(items: Any, field: str, *, require_url: bool = True) -> list[dict[str, str]]:
    if items is None:
        return []
    _require(isinstance(items, list) and len(items) <= 16, f'{field} must be a list of at most 16 archives')
    out: list[dict[str, str]] = []
    for idx, item in enumerate(items):
        _require(isinstance(item, dict), f'{field}[{idx}] must be an object')
        name = _check_safe_token(item.get('name'), _PDK_ID_RE, f'{field}[{idx}].name')
        sha = item.get('sha256')
        _require(isinstance(sha, str) and bool(_SHA256_RE.fullmatch(sha)), f'{field}[{idx}].sha256 must be 64-hex')
        entry: dict[str, str] = {'name': name, 'sha256': sha}
        if require_url or 'url' in item:
            url = item.get('url')
            _require(isinstance(url, str) and bool(_HTTPS_URL_RE.fullmatch(url)), f'{field}[{idx}].url must be https://')
            entry['url'] = url
        out.append(entry)
    return out


def _is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    return (
        not stripped
        or stripped.startswith('<')
        or stripped.endswith('>')
        or 'REPLACE_WITH' in stripped.upper()
        or stripped.upper() in ('TBD', 'TODO', 'UNFILLED', 'NONE')
    )


def parse_version(text: str) -> tuple[int, ...]:
    """Parse a dot-separated integer version string into an exact tuple."""
    _require(isinstance(text, str) and bool(_VERSION_NUM_RE.fullmatch(text.strip())),
             f'invalid version string: {text!r}')
    return tuple(int(part) for part in text.strip().split('.'))


def _cmp_versions(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    n = max(len(a), len(b))
    pa = a + (0,) * (n - len(a))
    pb = b + (0,) * (n - len(b))
    return -1 if pa < pb else (1 if pa > pb else 0)


def validate_version_spec(spec: Any, field: str = 'version') -> str:
    """Validate an exact version constraint (`*`, `==42`, `>=8.3.657`, `>=0.29.11,<0.32`)."""
    _require(isinstance(spec, str) and bool(spec.strip()), f'{field} must be a non-empty string')
    raw = spec.strip()
    if raw == '*':
        return '*'
    _require(not any(ch in raw for ch in (';', '|', '&', '$', '`', '/', '\\', ' ', '\n', '\r', '\t')),
             f'{field} contains forbidden characters')
    clauses = raw.split(',')
    _require(1 <= len(clauses) <= 4, f'{field} has too many version clauses')
    for clause in clauses:
        _require(bool(_VERSION_CLAUSE_RE.fullmatch(clause)), f'invalid {field} constraint: {raw!r}')
    return raw


def version_satisfies(actual: str, spec: str) -> bool:
    """Return True iff `actual` satisfies `spec` using exact integer tuple comparisons."""
    ver = parse_version(actual)
    clean_spec = validate_version_spec(spec)
    if clean_spec == '*':
        return True
    for clause in clean_spec.split(','):
        m = _VERSION_CLAUSE_RE.fullmatch(clause)
        if m is None:
            return False
        op = m.group(1) or '=='
        target = parse_version(m.group(2))
        cmp = _cmp_versions(ver, target)
        if op == '==' and cmp != 0:
            return False
        if op == '>=' and cmp < 0:
            return False
        if op == '<=' and cmp > 0:
            return False
        if op == '>' and cmp <= 0:
            return False
        if op == '<' and cmp >= 0:
            return False
    return True


def _validate_tool_entries(entries: Any, *, field: str, allow_needed_by: bool) -> list[dict[str, Any]]:
    _require(isinstance(entries, list), f'{field} must be a list')
    _require(len(entries) <= 32, f'{field} exceeds maximum of 32 entries')
    allowed_keys = {'id', 'version', 'python_module'} | ({'needed_by'} if allow_needed_by else set())
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(entries):
        _require(isinstance(item, dict), f'{field}[{idx}] must be an object')
        extra = set(item) - allowed_keys
        _require(not extra, f'{field}[{idx}] contains unsupported keys: {", ".join(sorted(extra))}')
        tid = _check_safe_token(item.get('id'), _ID_RE, f'{field}[{idx}].id')
        _require(tid not in seen, f'duplicate tool id in {field}: {tid}')
        seen.add(tid)
        ver = validate_version_spec(item.get('version'), f'{field}[{idx}].version')
        entry: dict[str, Any] = {'id': tid, 'version': ver}
        if 'python_module' in item:
            _require(type(item['python_module']) is bool, f'{field}[{idx}].python_module must be boolean')
            entry['python_module'] = item['python_module']
        if 'needed_by' in item:
            nb = item['needed_by']
            _require(isinstance(nb, list) and all(isinstance(w, str) and bool(_WORK_ID_RE.fullmatch(w)) for w in nb),
                     f'{field}[{idx}].needed_by must be a list of Work IDs (W_...)')
            entry['needed_by'] = list(nb)
        out.append(entry)
    return out


def _validate_container_entries(entries: Any) -> list[dict[str, Any]]:
    _require(isinstance(entries, list), 'containers must be a list')
    _require(len(entries) <= 16, 'containers exceeds maximum of 16 entries')
    allowed_keys = {'id', 'recipe', 'digest', 'needed_by'}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(entries):
        _require(isinstance(item, dict), f'containers[{idx}] must be an object')
        extra = set(item) - allowed_keys
        _require(not extra, f'containers[{idx}] contains unsupported keys: {", ".join(sorted(extra))}')
        cid = _check_safe_token(item.get('id'), _ID_RE, f'containers[{idx}].id')
        _require(cid not in seen, f'duplicate container id: {cid}')
        seen.add(cid)
        recipe = _check_safe_token(item.get('recipe'), _ID_RE, f'containers[{idx}].recipe')
        dig = item.get('digest')
        _require(isinstance(dig, str) and bool(_DIGEST_RE.fullmatch(dig)),
                 f'containers[{idx}].digest must be a pinned sha256:<64-hex> digest')
        entry: dict[str, Any] = {'id': cid, 'recipe': recipe, 'digest': dig}
        if 'needed_by' in item:
            nb = item['needed_by']
            _require(isinstance(nb, list) and all(isinstance(w, str) and bool(_WORK_ID_RE.fullmatch(w)) for w in nb),
                     f'containers[{idx}].needed_by must be a list of Work IDs (W_...)')
            entry['needed_by'] = list(nb)
        out.append(entry)
    return out


def _extract_pdk_label(doc: dict[str, Any] | None, keys: tuple[str, ...]) -> str | None:
    if not isinstance(doc, dict):
        return None
    for key in keys:
        val = doc.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _pdk_label_matches(label: str, pdk_id: str, pdk_rev: str) -> bool:
    """Match `<pdk_id>` or `<pdk_id>@<rev_or_prefix>` fail-closed against declared pdk.id and pdk.revision."""
    if '@' in label:
        base_id, pin = label.split('@', 1)
        pin_clean = pin.strip().lower()
        return base_id.strip().lower() == pdk_id.lower() and len(pin_clean) >= 7 and pdk_rev.startswith(pin_clean)
    return label.lower() == pdk_id.lower()


def _intent_pdk_matches(label: str, pdk_id: str, pdk_rev: str) -> bool:
    """Match exact `<pdk_id>` / `<pdk_id>@<rev>` or free-text `process_pdk` containing `<pdk_id>` as a whole token."""
    if _pdk_label_matches(label, pdk_id, pdk_rev):
        return True
    if '@' in label:
        return False
    return bool(re.search(rf'(?<![a-z0-9_-]){re.escape(pdk_id.lower())}(?![a-z0-9_-])', label.lower()))


def validate_toolchain_declaration(
    doc: Any,
    *,
    contract: dict[str, Any] | None = None,
    intent_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate `governance/toolchain.json` (`prism.toolchain/v1`) with strict anti-injection checks."""
    _require(isinstance(doc, dict), 'toolchain declaration must be a JSON object')
    _require(doc.get('schema') == TOOLCHAIN_SCHEMA, f'expected schema {TOOLCHAIN_SCHEMA}')
    allowed_top = {'schema', 'pdk', 'tools', 'optional', 'containers'}
    extra_top = set(doc) - allowed_top
    _require(not extra_top, f'unsupported keys in toolchain declaration: {", ".join(sorted(extra_top))}')

    pdk = doc.get('pdk')
    _require(isinstance(pdk, dict), 'pdk must be an object')
    extra_pdk = set(pdk) - {'id', 'recipe', 'revision'}
    _require(not extra_pdk, f'unsupported keys in pdk: {", ".join(sorted(extra_pdk))}')
    if _is_placeholder(pdk.get('id')) or _is_placeholder(pdk.get('recipe')) or _is_placeholder(pdk.get('revision')):
        raise ValueError(
            'unfilled_pdk_declaration: fill governance/toolchain.json pdk.{id,recipe,revision} before running doctor/plan'
        )
    pdk_id = _check_safe_token(pdk.get('id'), _PDK_ID_RE, 'pdk.id')
    pdk_recipe = _check_safe_token(pdk.get('recipe'), _ID_RE, 'pdk.recipe')
    pdk_rev = pdk.get('revision')
    _require(isinstance(pdk_rev, str) and bool(_COMMIT_RE.fullmatch(pdk_rev)),
             'pdk.revision must be a 40-hex lowercase Git commit SHA')

    tools = _validate_tool_entries(doc.get('tools', []), field='tools', allow_needed_by=False)
    optional = _validate_tool_entries(doc.get('optional', []), field='optional', allow_needed_by=True)
    overlap = {t['id'] for t in tools} & {t['id'] for t in optional}
    _require(not overlap, f'tool declared in both tools and optional: {", ".join(sorted(overlap))}')
    containers = _validate_container_entries(doc.get('containers', []))

    contract_pdk = _extract_pdk_label(contract, ('pdk', 'process_pdk'))
    if contract_pdk is not None:
        if _is_placeholder(contract_pdk):
            raise ValueError('contract.json pdk is unfilled while governance/toolchain.json is populated')
        if not _pdk_label_matches(contract_pdk, pdk_id, pdk_rev):
            raise ValueError(
                f'pdk mismatch between governance/toolchain.json ({pdk_id}@{pdk_rev[:12]}) and governance/contract.json ({contract_pdk})'
            )

    intent_pdk = _extract_pdk_label(intent_spec, ('process_pdk', 'pdk'))
    if intent_pdk is not None and not _is_placeholder(intent_pdk):
        if not _intent_pdk_matches(intent_pdk, pdk_id, pdk_rev):
            raise ValueError(
                f'pdk mismatch between governance/toolchain.json ({pdk_id}@{pdk_rev[:12]}) and '
                f'intent_spec.json ({intent_pdk}); intent_spec.process_pdk must match or include "{pdk_id}"'
            )

    normalized: dict[str, Any] = {
        'schema': TOOLCHAIN_SCHEMA,
        'pdk': {'id': pdk_id, 'recipe': pdk_recipe, 'revision': pdk_rev},
        'tools': tools,
        'optional': optional,
        'containers': containers,
    }
    return {
        **normalized,
        'declaration_sha256': digest(normalized),
    }


def _check_apt_list(items: Any, field: str) -> list[str]:
    if items is None:
        return []
    _require(isinstance(items, list) and len(items) <= 48, f'{field} must be a list of package names')
    return [_check_safe_token(pkg, _APT_PKG_RE, field) for pkg in items]


def validate_recipe(doc: Any) -> dict[str, Any]:
    """Validate an external trusted PDK, tool, or container recipe (`prism.toolchain-recipe/v1`)."""
    _require(isinstance(doc, dict), 'recipe must be a JSON object')
    _require(doc.get('schema') == RECIPE_SCHEMA, f'expected recipe schema {RECIPE_SCHEMA}')
    kind = doc.get('kind')
    _require(kind in ('pdk', 'tool', 'container'), 'recipe kind must be pdk, tool, or container')
    rid = _check_safe_token(doc.get('id'), _ID_RE, 'recipe.id')
    lic = doc.get('license')
    _require(isinstance(lic, str) and 1 <= len(lic) <= 120, 'recipe.license must be a non-empty string')

    if kind == 'pdk':
        sids = doc.get('supported_ids')
        _require(isinstance(sids, list) and len(sids) >= 1, 'pdk recipe must list supported_ids')
        clean_sids = [_check_safe_token(s, _PDK_ID_RE, 'recipe.supported_ids') for s in sids]
        src = doc.get('source')
        _require(isinstance(src, dict) and src.get('type') in ('git', 'volare_tar_zst'),
                 'pdk recipe source.type must be git or volare_tar_zst')
        url = src.get('url')
        _require(isinstance(url, str) and bool(_HTTPS_URL_RE.fullmatch(url)), 'pdk recipe source.url must be https://')
        size_mb = src.get('estimated_size_mb', 0)
        _require(type(size_mb) is int and 0 <= size_mb <= 100000, 'pdk recipe estimated_size_mb must be non-negative int')
        clean_src: dict[str, Any] = {
            'type': src['type'],
            'url': url,
            'estimated_size_mb': size_mb,
        }
        if src.get('post_install_profile'):
            clean_src['post_install_profile'] = _check_safe_token(
                src['post_install_profile'], _ID_RE, 'pdk.source.post_install_profile',
            )
        if 'helper_archives' in src:
            clean_src['helper_archives'] = _check_archive_list(src['helper_archives'], 'pdk.source.helper_archives')
        if src['type'] == 'volare_tar_zst':
            raw_pinned = src.get('pinned_revisions')
            _require(isinstance(raw_pinned, dict) and len(raw_pinned) >= 1,
                     'volare_tar_zst pdk recipe must define pinned_revisions')
            clean_pinned: dict[str, list[dict[str, str]]] = {}
            for rev, assets in raw_pinned.items():
                _require(isinstance(rev, str) and bool(_COMMIT_RE.fullmatch(rev)),
                         f'invalid pinned revision in pdk recipe: {rev!r}')
                clean_pinned[rev] = _check_archive_list(assets, f'pdk.source.pinned_revisions[{rev}]', require_url=False)
            clean_src['pinned_revisions'] = clean_pinned

        root_tpl = doc.get('install_root_template')
        _require(isinstance(root_tpl, str) and root_tpl.startswith('/opt/prism-pdk/') and '..' not in root_tpl,
                 'pdk recipe install_root_template must start with /opt/prism-pdk/')
        spiceinit = doc.get('spiceinit_lines', [])
        _require(isinstance(spiceinit, list) and all(isinstance(ln, str) and len(ln) <= 320 for ln in spiceinit),
                 'pdk recipe spiceinit_lines must be a list of strings')
        raw_id_vars = doc.get('id_vars') or {}
        _require(isinstance(raw_id_vars, dict), 'pdk recipe id_vars must be an object')
        clean_id_vars: dict[str, dict[str, str]] = {}
        for k, vmap in raw_id_vars.items():
            _require(isinstance(k, str) and isinstance(vmap, dict), 'pdk recipe id_vars entries must be objects')
            clean_id_vars[k] = {
                _check_safe_token(vk, _PY_MOD_RE, 'id_vars.key'): _check_safe_token(vv, _PDK_ID_RE, 'id_vars.val')
                for vk, vv in vmap.items()
            }
        req_files = doc.get('required_files') or []
        _require(isinstance(req_files, list) and all(isinstance(x, str) and len(x) <= 200 and '..' not in x for x in req_files),
                 'pdk recipe required_files must be a list of relative patterns')
        ciel_family = doc.get('ciel_family')
        if ciel_family is not None:
            ciel_family = _check_safe_token(ciel_family, _PDK_ID_RE, 'pdk.ciel_family')
        magic_prelude = doc.get('magic_batch_prelude')
        if magic_prelude is not None:
            _require(isinstance(magic_prelude, str) and len(magic_prelude) <= 512,
                     'pdk recipe magic_batch_prelude must be a string <= 512 chars')
        raw_pins = doc.get('shuttle_pins') or {}
        _require(isinstance(raw_pins, dict), 'pdk recipe shuttle_pins must be an object')
        clean_pins = {
            _check_safe_token(sk, _PY_MOD_RE, 'pdk.shuttle_pins.key'): (
                sv if isinstance(sv, str) and bool(_COMMIT_RE.fullmatch(sv))
                else (_ for _ in ()).throw(ValueError(f'invalid shuttle_pins commit SHA for {sk}'))
            )
            for sk, sv in raw_pins.items()
        }
        raw_req_py = doc.get('required_tool_python_modules') or {}
        _require(isinstance(raw_req_py, dict), 'pdk recipe required_tool_python_modules must be an object')
        clean_req_py = {
            _check_safe_token(tk, _ID_RE, 'pdk.required_tool_python_modules.key'): _check_safe_token(
                tv, _PY_MOD_RE, 'pdk.required_tool_python_modules.val',
            )
            for tk, tv in raw_req_py.items()
        }
        return {
            'schema': RECIPE_SCHEMA,
            'kind': 'pdk',
            'id': rid,
            'license': lic,
            'description': str(doc.get('description') or '')[:240],
            'ciel_family': ciel_family,
            'supported_ids': clean_sids,
            'id_vars': clean_id_vars,
            'shuttle_pins': clean_pins,
            'source': clean_src,
            'build_deps_apt': _check_apt_list(doc.get('build_deps_apt'), 'pdk.build_deps_apt'),
            'install_root_template': root_tpl,
            'env_vars': dict(doc.get('env_vars') or {}),
            'spiceinit_lines': list(spiceinit),
            'magic_batch_prelude': magic_prelude,
            'required_tool_python_modules': clean_req_py,
            'required_files': list(req_files),
            'smoke_checks': dict(doc.get('smoke_checks') or {}),
        }

    if kind == 'tool':
        binary = _check_safe_token(doc.get('binary'), _BINARY_RE, 'tool recipe binary')
        v_args = doc.get('version_args')
        _require(isinstance(v_args, list) and all(isinstance(a, str) and len(a) <= 64 for a in v_args),
                 'tool recipe version_args must be a list of strings')
        v_re = doc.get('version_regex')
        _require(isinstance(v_re, str) and len(v_re) <= 200, 'tool recipe version_regex must be a string')
        re.compile(v_re)
        root_tpl = doc.get('install_root_template')
        _require(isinstance(root_tpl, str) and root_tpl.startswith('/opt/prism-tools/') and '..' not in root_tpl,
                 'tool recipe install_root_template must start with /opt/prism-tools/')
        py_mod = doc.get('python_module_name')
        if py_mod is not None:
            _require(isinstance(py_mod, str) and bool(_PY_MOD_RE.fullmatch(py_mod)),
                     'tool recipe python_module_name must be a valid Python module name')
        py_subdirs = [_check_rel_path(s, 'tool.python_module_subdirs') for s in (doc.get('python_module_subdirs') or [])]
        lib_subdirs = [_check_rel_path(s, 'tool.lib_subdirs') for s in (doc.get('lib_subdirs') or [])]
        launchers = [_check_rel_path(s, 'tool.launcher_candidates') for s in (doc.get('launcher_candidates') or [])]
        releases = doc.get('releases')
        _require(isinstance(releases, list) and len(releases) >= 1, 'tool recipe must define at least one release')
        clean_rels: list[dict[str, Any]] = []
        for idx, rel in enumerate(releases):
            _require(isinstance(rel, dict), f'releases[{idx}] must be an object')
            r_ver = rel.get('version')
            _require(isinstance(r_ver, str), f'releases[{idx}].version must be string')
            parse_version(r_ver)
            stype = rel.get('source_type')
            _require(stype in ('archive', 'source_tarball', 'wheel', 'apt'),
                     f'releases[{idx}].source_type unsupported')
            r_url = rel.get('url')
            _require(isinstance(r_url, str) and bool(_HTTPS_URL_RE.fullmatch(r_url)),
                     f'releases[{idx}].url must be https://')
            r_sha = rel.get('sha256')
            _require(isinstance(r_sha, str) and bool(_SHA256_RE.fullmatch(r_sha)),
                     f'releases[{idx}].sha256 must be 64-hex SHA-256')
            r_mb = rel.get('estimated_size_mb', 0)
            _require(type(r_mb) is int and 0 <= r_mb <= 100000, f'releases[{idx}].estimated_size_mb invalid')
            entry: dict[str, Any] = {
                'version': r_ver,
                'source_type': stype,
                'url': r_url,
                'sha256': r_sha,
                'estimated_size_mb': r_mb,
                'build_profile': str(rel.get('build_profile') or stype)[:48],
            }
            if 'extra_archives' in rel:
                entry['extra_archives'] = _check_archive_list(rel['extra_archives'], f'releases[{idx}].extra_archives')
            if 'apt_package' in rel and isinstance(rel['apt_package'], str):
                entry['apt_package'] = _check_safe_token(rel['apt_package'], _ID_RE, f'releases[{idx}].apt_package')
            clean_rels.append(entry)
        return {
            'schema': RECIPE_SCHEMA,
            'kind': 'tool',
            'id': rid,
            'license': lic,
            'description': str(doc.get('description') or '')[:240],
            'binary': binary,
            'version_args': list(v_args),
            'version_regex': v_re,
            'python_module_name': py_mod,
            'python_module_subdirs': py_subdirs,
            'lib_subdirs': lib_subdirs,
            'launcher_candidates': launchers,
            'install_root_template': root_tpl,
            'bin_subdir': str(doc.get('bin_subdir') or 'bin')[:32],
            'build_deps_apt': _check_apt_list(doc.get('build_deps_apt'), 'tool.build_deps_apt'),
            'releases': clean_rels,
            'smoke_args': list(doc.get('smoke_args') or []),
        }

    # kind == 'container'
    repo = doc.get('image_repo')
    _require(isinstance(repo, str) and bool(_IMAGE_REPO_RE.fullmatch(repo)),
             'container recipe image_repo must be a safe registry/repo string')
    size_mb = doc.get('estimated_size_mb', 0)
    _require(type(size_mb) is int and 0 <= size_mb <= 200000, 'container estimated_size_mb invalid')
    return {
        'schema': RECIPE_SCHEMA,
        'kind': 'container',
        'id': rid,
        'license': lic,
        'description': str(doc.get('description') or '')[:240],
        'image_repo': repo,
        'estimated_size_mb': size_mb,
        'runtime': str(doc.get('runtime') or 'rootless-docker')[:32],
        'readonly_flags': list(doc.get('readonly_flags') or ['--network=none', '--read-only']),
        'offline_flags': [str(x)[:64] for x in (doc.get('offline_flags') or [])],
        'docker_user_flags': [str(x)[:64] for x in (doc.get('docker_user_flags') or [])],
        'compat_notes': [str(x)[:320] for x in (doc.get('compat_notes') or [])],
        'smoke_cmd': list(doc.get('smoke_cmd') or []),
    }


def _select_tool_release(recipe: dict[str, Any], version_spec: str) -> dict[str, Any]:
    candidates = [r for r in recipe['releases'] if version_satisfies(r['version'], version_spec)]
    if not candidates:
        available = ', '.join(r['version'] for r in recipe['releases'])
        raise ValueError(
            f'no pinned release in recipe {recipe["id"]} satisfies {version_spec} (available: {available})'
        )
    # Pick highest version deterministically by exact integer tuple.
    candidates.sort(key=lambda r: parse_version(r['version']), reverse=True)
    return candidates[0]


def compile_toolchain_lock(
    declaration: dict[str, Any],
    recipes: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Resolve a validated toolchain declaration against trusted external recipes into `prism.toolchain-lock/v1`."""
    decl = validate_toolchain_declaration({
        k: v for k, v in declaration.items() if k != 'declaration_sha256'
    })
    pdk_decl = decl['pdk']
    pdk_key = f'pdk:{pdk_decl["recipe"]}'
    pdk_rec = recipes.get(pdk_key)
    _require(pdk_rec is not None and pdk_rec.get('kind') == 'pdk',
             f'unknown PDK recipe: {pdk_decl["recipe"]} (add a trusted recipe outside the chip repo)')
    assert pdk_rec is not None
    supported_lower = {s.lower() for s in pdk_rec['supported_ids']}
    _require(pdk_decl['id'].lower() in supported_lower,
             f'PDK id {pdk_decl["id"]} is not listed in recipe {pdk_decl["recipe"]} supported_ids')

    pdk_target = pdk_rec['install_root_template'].format(
        pdk_id=pdk_decl['id'],
        revision=pdk_decl['revision'],
    )
    pdk_src = pdk_rec['source']
    pdk_src_type = pdk_src['type']
    pdk_url = pdk_src['url'].format(pdk_id=pdk_decl['id'], revision=pdk_decl['revision'])
    lock_pdk: dict[str, Any] = {
        'id': pdk_decl['id'],
        'recipe': pdk_decl['recipe'],
        'revision': pdk_decl['revision'],
        'source_type': pdk_src_type,
        'url': pdk_url,
        'estimated_size_mb': pdk_src['estimated_size_mb'],
        'license': pdk_rec['license'],
        'target_dir': pdk_target,
        'build_deps_apt': list(pdk_rec.get('build_deps_apt') or []),
    }
    if pdk_rec.get('spiceinit_lines'):
        lock_pdk['spiceinit_lines'] = list(pdk_rec['spiceinit_lines'])
    if pdk_rec.get('id_vars'):
        lock_pdk['id_vars'] = dict(pdk_rec['id_vars'])
    if pdk_rec.get('smoke_checks'):
        lock_pdk['smoke_checks'] = dict(pdk_rec['smoke_checks'])
    if pdk_rec.get('required_tool_python_modules'):
        lock_pdk['required_tool_python_modules'] = dict(pdk_rec['required_tool_python_modules'])
    if pdk_src.get('post_install_profile'):
        lock_pdk['post_install_profile'] = pdk_src['post_install_profile']
    if pdk_src.get('helper_archives'):
        lock_pdk['helper_archives'] = list(pdk_src['helper_archives'])
    if pdk_src_type == 'volare_tar_zst':
        pinned = pdk_src.get('pinned_revisions') or {}
        rev_assets = pinned.get(pdk_decl['revision'])
        if not rev_assets:
            avail = ', '.join(sorted(pinned.keys()))
            raise ValueError(
                f'PDK recipe {pdk_decl["recipe"]} has no pinned prebuilt archive hashes for revision '
                f'{pdk_decl["revision"]} (pinned: {avail})'
            )
        lock_pdk['assets'] = [
            {
                'name': a['name'],
                'url': f'{pdk_url.rstrip("/")}/{a["name"]}',
                'sha256': a['sha256'],
            }
            for a in rev_assets
        ]

    def _resolve_tools(entries: list[dict[str, Any]], *, optional: bool) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for entry in entries:
            rec = recipes.get(f'tool:{entry["id"]}')
            _require(rec is not None and rec.get('kind') == 'tool',
                     f'unknown tool recipe: {entry["id"]} (add a trusted recipe outside the chip repo)')
            assert rec is not None
            rel = _select_tool_release(rec, entry['version'])
            target_dir = rec['install_root_template'].format(id=entry['id'], version=rel['version'])
            row: dict[str, Any] = {
                'id': entry['id'],
                'required_spec': entry['version'],
                'version': rel['version'],
                'binary': rec['binary'],
                'bin_subdir': rec['bin_subdir'],
                'python_module': bool(entry.get('python_module', False)),
                'python_module_name': rec.get('python_module_name'),
                'optional': optional,
                'needed_by': list(entry.get('needed_by') or []),
                'source_type': rel['source_type'],
                'url': rel['url'],
                'sha256': rel['sha256'],
                'build_profile': rel['build_profile'],
                'estimated_size_mb': rel['estimated_size_mb'],
                'license': rec['license'],
                'target_dir': target_dir,
                'build_deps_apt': list(rec.get('build_deps_apt') or []),
                'smoke_args': list(rec.get('smoke_args') or []),
            }
            if rel.get('extra_archives'):
                row['extra_archives'] = list(rel['extra_archives'])
            out.append(row)
        return out

    lock_tools = _resolve_tools(decl['tools'], optional=False)
    lock_optional = _resolve_tools(decl['optional'], optional=True)

    lock_containers: list[dict[str, Any]] = []
    for c_entry in decl['containers']:
        c_rec = recipes.get(f'container:{c_entry["recipe"]}')
        _require(c_rec is not None and c_rec.get('kind') == 'container',
                 f'unknown container recipe: {c_entry["recipe"]}')
        assert c_rec is not None
        lock_containers.append({
            'id': c_entry['id'],
            'recipe': c_entry['recipe'],
            'image_ref': f'{c_rec["image_repo"]}@{c_entry["digest"]}',
            'digest': c_entry['digest'],
            'runtime': c_rec['runtime'],
            'readonly_flags': list(c_rec['readonly_flags']),
            'offline_flags': [f.format(pdk_id=pdk_decl['id']) for f in (c_rec.get('offline_flags') or [])],
            'docker_user_flags': list(c_rec.get('docker_user_flags') or []),
            'compat_notes': list(c_rec.get('compat_notes') or []),
            'estimated_size_mb': c_rec['estimated_size_mb'],
            'license': c_rec['license'],
            'needed_by': list(c_entry.get('needed_by') or []),
        })

    body: dict[str, Any] = {
        'schema': TOOLCHAIN_LOCK_SCHEMA,
        'declaration_sha256': decl['declaration_sha256'],
        'pdk': lock_pdk,
        'tools': lock_tools,
        'optional': lock_optional,
        'containers': lock_containers,
    }
    return {
        **body,
        'lock_sha256': digest(body),
    }


def _check_hex64(value: Any, field: str) -> str:
    _require(isinstance(value, str) and bool(_SHA256_RE.fullmatch(value)), f'{field} must be 64-hex SHA-256')
    return value


def _check_hex40(value: Any, field: str) -> str:
    _require(isinstance(value, str) and bool(_COMMIT_RE.fullmatch(value)), f'{field} must be 40-hex commit SHA')
    return value


def _check_image_id(value: Any, field: str) -> str:
    _require(isinstance(value, str) and bool(_DIGEST_RE.fullmatch(value)), f'{field} must be sha256:<64-hex> image ID')
    return value


def select_ci_toolchain_revision(pr_kind: str, *, base_sha: str, merge_sha: str) -> tuple[str, bool]:
    """Select the trusted revision for CI toolchain resolution and whether frozen provenance binding is required."""
    _require(pr_kind in VALID_CI_PR_KINDS, f'invalid pr_kind: {pr_kind!r}')
    base = _check_hex40(base_sha, 'base_sha')
    merge = _check_hex40(merge_sha, 'merge_sha')
    if pr_kind in ('work_pr', 'oracle_amendment_pr'):
        return base, True
    return merge, False


def validate_toolchain_lock_stamp(doc: Any, *, expected_lock_sha256: str | None = None) -> dict[str, Any]:
    """Validate a root-provisioned runner lock stamp (`prism.toolchain-lock-stamp/v1`)."""
    _require(isinstance(doc, dict), 'toolchain lock stamp must be a JSON object')
    _require(doc.get('schema') == TOOLCHAIN_LOCK_STAMP_SCHEMA,
             f'expected lock stamp schema {TOOLCHAIN_LOCK_STAMP_SCHEMA}')
    lock_sha = _check_hex64(doc.get('lock_sha256'), 'lock_sha256')
    decl_sha = _check_hex64(doc.get('declaration_sha256'), 'declaration_sha256')
    if expected_lock_sha256 is not None:
        exp = _check_hex64(expected_lock_sha256, 'expected_lock_sha256')
        _require(lock_sha == exp, f'runner lock stamp mismatch: {lock_sha} != {exp}')

    pdk = doc.get('pdk')
    _require(isinstance(pdk, dict), 'lock stamp pdk must be an object')
    pdk_id = _check_safe_token(pdk.get('id'), _PDK_ID_RE, 'lock_stamp.pdk.id')
    pdk_rev = _check_hex40(pdk.get('revision'), 'lock_stamp.pdk.revision')
    pdk_target = pdk.get('target_dir')
    _require(isinstance(pdk_target, str) and pdk_target.startswith('/') and '..' not in pdk_target,
             'lock_stamp.pdk.target_dir must be an absolute path without ..')

    raw_tools = doc.get('tools')
    _require(isinstance(raw_tools, list) and len(raw_tools) <= 64, 'lock_stamp.tools must be a list')
    tools: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_tools):
        _require(isinstance(item, dict), f'lock_stamp.tools[{idx}] must be an object')
        tid = _check_safe_token(item.get('id'), _ID_RE, f'lock_stamp.tools[{idx}].id')
        _require(tid not in seen, f'duplicate tool in lock stamp: {tid}')
        seen.add(tid)
        ver = item.get('version')
        _require(isinstance(ver, str), f'lock_stamp.tools[{idx}].version must be a string')
        parse_version(ver)
        tsha = _check_hex64(item.get('sha256'), f'lock_stamp.tools[{idx}].sha256')
        tdir = item.get('target_dir')
        _require(isinstance(tdir, str) and tdir.startswith('/') and '..' not in tdir,
                 f'lock_stamp.tools[{idx}].target_dir must be an absolute path without ..')
        tools.append({'id': tid, 'version': ver, 'sha256': tsha, 'target_dir': tdir})

    return {
        'schema': TOOLCHAIN_LOCK_STAMP_SCHEMA,
        'lock_sha256': lock_sha,
        'declaration_sha256': decl_sha,
        'pdk': {'id': pdk_id, 'revision': pdk_rev, 'target_dir': pdk_target},
        'tools': tools,
    }


def validate_lock_for_eda_runner(lock: Any) -> dict[str, Any]:
    """Reject container-dependent or invalid toolchain locks before building a sealed JIT runner (P1-23)."""
    _require(isinstance(lock, dict) and lock.get('schema') == TOOLCHAIN_LOCK_SCHEMA,
             f'expected lock schema {TOOLCHAIN_LOCK_SCHEMA}')
    lock_sha = _check_hex64(lock.get('lock_sha256'), 'lock.lock_sha256')
    recomputed = digest({k: v for k, v in lock.items() if k != 'lock_sha256'})
    _require(lock_sha == recomputed, f'toolchain lock digest mismatch: {lock_sha} != {recomputed}')
    containers = lock.get('containers')
    if containers is None:
        containers = []
    _require(isinstance(containers, list), 'lock.containers must be a list')
    _require(
        len(containers) == 0,
        'EDA JIT runner image does not support container dependencies in toolchain.lock.json; containers must be empty',
    )
    return lock


def validate_eda_runner_profile(doc: Any) -> dict[str, Any]:
    """Validate an external disposable self-hosted EDA runner profile (`prism.eda-runner-profile/v1`)."""
    _require(isinstance(doc, dict), 'EDA runner profile must be a JSON object')
    _require(doc.get('schema') == EDA_RUNNER_PROFILE_SCHEMA,
             f'expected EDA runner profile schema {EDA_RUNNER_PROFILE_SCHEMA}')
    lock_sha = _check_hex64(doc.get('lock_sha256'), 'lock_sha256')
    decl_sha = _check_hex64(doc.get('declaration_sha256'), 'declaration_sha256')
    tc_sha = _check_hex64(doc.get('toolchain_sha256'), 'toolchain_sha256')
    runner_image = _check_image_id(doc.get('runner_image'), 'runner_image')
    proxy_image = _check_image_id(doc.get('proxy_image'), 'proxy_image')
    _require(runner_image != proxy_image, 'runner_image and proxy_image must be distinct')
    engine_sha = _check_hex40(doc.get('engine_sha'), 'engine_sha')
    ci_sha = _check_hex40(doc.get('ci_sha'), 'ci_sha')
    _require(engine_sha != ci_sha, 'engine_sha and ci_sha must be distinct')
    _require(doc.get('runner_version') == PINNED_ACTIONS_RUNNER_VERSION,
             f'runner_version must be {PINNED_ACTIONS_RUNNER_VERSION}')
    _require(doc.get('runner_archive_sha256') == PINNED_ACTIONS_RUNNER_SHA256,
             f'runner_archive_sha256 must be {PINNED_ACTIONS_RUNNER_SHA256}')
    pyyaml_sha = _check_hex64(doc.get('pyyaml_wheel_sha256'), 'pyyaml_wheel_sha256')

    pdk = doc.get('pdk')
    _require(isinstance(pdk, dict), 'runner profile pdk must be an object')
    pdk_id = _check_safe_token(pdk.get('id'), _PDK_ID_RE, 'runner_profile.pdk.id')
    pdk_recipe = _check_safe_token(pdk.get('recipe'), _ID_RE, 'runner_profile.pdk.recipe')
    pdk_rev = _check_hex40(pdk.get('revision'), 'runner_profile.pdk.revision')

    raw_tools = doc.get('tools')
    _require(isinstance(raw_tools, list) and len(raw_tools) <= 64, 'runner_profile.tools must be a list')
    tools: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_tools):
        _require(isinstance(item, dict), f'runner_profile.tools[{idx}] must be an object')
        tid = _check_safe_token(item.get('id'), _ID_RE, f'runner_profile.tools[{idx}].id')
        _require(tid not in seen, f'duplicate tool in runner profile: {tid}')
        seen.add(tid)
        ver = item.get('version')
        _require(isinstance(ver, str), f'runner_profile.tools[{idx}].version must be a string')
        parse_version(ver)
        tsha = _check_hex64(item.get('sha256'), f'runner_profile.tools[{idx}].sha256')
        tools.append({'id': tid, 'version': ver, 'sha256': tsha})

    _require(doc.get('bwrap_verified') is True, 'runner profile requires bwrap_verified=true')
    _require(doc.get('readonly_mounts_verified') is True, 'runner profile requires readonly_mounts_verified=true')

    normalized: dict[str, Any] = {
        'schema': EDA_RUNNER_PROFILE_SCHEMA,
        'lock_sha256': lock_sha,
        'declaration_sha256': decl_sha,
        'toolchain_sha256': tc_sha,
        'runner_image': runner_image,
        'proxy_image': proxy_image,
        'engine_sha': engine_sha,
        'ci_sha': ci_sha,
        'runner_version': PINNED_ACTIONS_RUNNER_VERSION,
        'runner_archive_sha256': PINNED_ACTIONS_RUNNER_SHA256,
        'pyyaml_wheel_sha256': pyyaml_sha,
        'pdk': {'id': pdk_id, 'recipe': pdk_recipe, 'revision': pdk_rev},
        'tools': tools,
        'bwrap_verified': True,
        'readonly_mounts_verified': True,
    }
    return {
        **normalized,
        'profile_sha256': digest(normalized),
    }


def validate_ci_toolchain_provenance(
    *,
    lock: dict[str, Any],
    provenance: dict[str, Any],
    actual_toolchain_sha256: str,
    expected_toolchain_sha256: str | None = None,
    runner_lock_sha256: str | None = None,
) -> dict[str, Any]:
    """Bind compiled toolchain lock, runner lock stamp, runtime files, and optional HG1 frozen provenance."""
    _require(isinstance(lock, dict) and lock.get('schema') == TOOLCHAIN_LOCK_SCHEMA,
             f'expected lock schema {TOOLCHAIN_LOCK_SCHEMA}')
    lock_sha = _check_hex64(lock.get('lock_sha256'), 'lock.lock_sha256')
    recomputed = digest({k: v for k, v in lock.items() if k != 'lock_sha256'})
    _require(lock_sha == recomputed, f'toolchain lock digest mismatch: {lock_sha} != {recomputed}')

    _require(isinstance(provenance, dict), 'toolchain provenance must be an object')
    actual_tc = _check_hex64(actual_toolchain_sha256, 'actual_toolchain_sha256')
    _check_hex64(provenance.get('runtime_files_sha256'), 'provenance.runtime_files_sha256')

    _require(provenance.get('declaration_sha256') == lock['declaration_sha256'],
             'provenance declaration_sha256 mismatch against toolchain lock')
    _require(provenance.get('pdk_id') == lock['pdk']['id'],
             f'provenance pdk_id mismatch: {provenance.get("pdk_id")} != {lock["pdk"]["id"]}')
    _require(provenance.get('pdk_revision') == lock['pdk']['revision'],
             f'provenance pdk_revision mismatch: {provenance.get("pdk_revision")} != {lock["pdk"]["revision"]}')

    prov_tools = provenance.get('tools')
    _require(isinstance(prov_tools, dict), 'provenance.tools must be an object')
    assert isinstance(prov_tools, dict)
    if runner_lock_sha256 is not None:
        stamp_sha = _check_hex64(runner_lock_sha256, 'runner_lock_sha256')
        _require(stamp_sha == lock_sha, f'runner lock stamp mismatch: {stamp_sha} != {lock_sha}')

    for t in lock.get('tools') or []:
        tid = t['id']
        _require(tid in prov_tools and isinstance(prov_tools[tid], dict),
                 f'provenance missing required tool: {tid}')
        detected = prov_tools[tid].get('version')
        _require(isinstance(detected, str) and bool(detected.strip()),
                 f'provenance missing version for required tool: {tid}')
        _require(version_satisfies(detected, t['required_spec']),
                 f'provenance version for {tid} ({detected}) does not satisfy {t["required_spec"]}')
        if t.get('python_module'):
            _require(prov_tools[tid].get('python_module_ok') is True,
                     f'provenance python_module_ok must be true for tool: {tid}')
        if runner_lock_sha256 is not None:
            _require(detected == t['version'],
                     f'runner lock version mismatch for {tid}: detected {detected} != locked {t["version"]}')

    if expected_toolchain_sha256 is not None:
        exp_tc = _check_hex64(expected_toolchain_sha256, 'expected_toolchain_sha256')
        _require(actual_tc == exp_tc,
                 f'CI toolchain provenance mismatch against HG1 qualification: {actual_tc} != {exp_tc}')

    return {
        'ok': True,
        'lock_sha256': lock_sha,
        'declaration_sha256': lock['declaration_sha256'],
        'toolchain_sha256': actual_tc,
        'frozen_provenance_bound': expected_toolchain_sha256 is not None,
        'runner_lock_bound': runner_lock_sha256 is not None,
    }


def validate_chip_jit_admission(
    *,
    profile: dict[str, Any],
    repo_id: int,
    repository: str,
    pr_number: int,
    run_id: int,
    attempt: int,
    base_sha: str,
    head_sha: str,
    merge_sha: str,
    workflow_sha: str,
    runner_label: str,
    pr_kind: str,
    target_lock_sha256: str,
    expected_toolchain_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate single-use disposable JIT runner supply admission for a queued generic chip PR job."""
    clean_profile = validate_eda_runner_profile({k: v for k, v in profile.items() if k != 'profile_sha256'})
    _require(type(repo_id) is int and repo_id > 0, 'repo_id must be a positive integer')
    _require(type(pr_number) is int and pr_number > 0, 'pr_number must be a positive integer')
    _require(type(run_id) is int and run_id > 0, 'run_id must be a positive integer')
    _require(type(attempt) is int and attempt == 1, 'attempt must be 1 for single-use JIT runner supply')
    _require(isinstance(repository, str) and bool(_REPO_FULL_NAME_RE.fullmatch(repository)),
             f'invalid repository name: {repository!r}')
    base = _check_hex40(base_sha, 'base_sha')
    head = _check_hex40(head_sha, 'head_sha')
    merge = _check_hex40(merge_sha, 'merge_sha')
    _require(len({base, head, merge}) == 3, 'base_sha, head_sha, and merge_sha must be distinct')
    wf_sha = _check_hex40(workflow_sha, 'workflow_sha')
    _require(wf_sha == clean_profile['ci_sha'],
             f'workflow_sha mismatch against runner profile: {wf_sha} != {clean_profile["ci_sha"]}')
    _require(
        isinstance(runner_label, str)
        and bool(_RUNNER_LABEL_RE.fullmatch(runner_label))
        and runner_label not in ('self-hosted', 'ubuntu-24.04', 'ubuntu-latest'),
        f'runner_label must be a dedicated non-generic ephemeral label: {runner_label!r}',
    )
    target_rev, requires_frozen = select_ci_toolchain_revision(pr_kind, base_sha=base, merge_sha=merge)
    target_lock = _check_hex64(target_lock_sha256, 'target_lock_sha256')
    _require(target_lock == clean_profile['lock_sha256'],
             f'target toolchain lock mismatch against runner profile: {target_lock} != {clean_profile["lock_sha256"]}')
    if expected_toolchain_sha256 is not None:
        exp_tc = _check_hex64(expected_toolchain_sha256, 'expected_toolchain_sha256')
        _require(exp_tc == clean_profile['toolchain_sha256'],
                 f'expected frozen toolchain_sha256 mismatch against runner profile: {exp_tc} != {clean_profile["toolchain_sha256"]}')
    return {
        'admissible': True,
        'repository': repository,
        'repo_id': repo_id,
        'pr_number': pr_number,
        'run_id': run_id,
        'pr_kind': pr_kind,
        'runner_label': runner_label,
        'target_revision': target_rev,
        'requires_frozen_provenance': requires_frozen,
        'lock_sha256': clean_profile['lock_sha256'],
        'toolchain_sha256': clean_profile['toolchain_sha256'],
        'profile_sha256': clean_profile['profile_sha256'],
        'can_promote': False,
        'can_approve_from_file': False,
        'can_tapeout': False,
    }
