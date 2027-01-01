"""Offline diagnostics. Never import chip code or send a prompt to a model."""
from .i18n import language, tr
from importlib import metadata
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import yaml

from adapters import mock
from prism_core.dag import compile_dag
from prism_core.plan import PLAN_PATH, validate_plan
from prism_core.review import DISTILL, HG1
from . import github, release
from .documents import parse_dag, parse_json, parse_quantities, read_file, resolve_root, safe_path
from .gate import DAG, HISTORY, project
from .git_snapshot import git, working_paths
from .reviews import review_project
from .scaffold import (
    CHIP_WORKFLOW,
    MODELS,
    PROJECT,
    SUPPORTED_MODES,
    WRAPPERS,
    check_model_policy,
    generated,
    mock_inputs,
    read_declaration,
    sync,
)

ERRORS = (OSError, ValueError, yaml.YAMLError, RecursionError, subprocess.TimeoutExpired, metadata.PackageNotFoundError)
_TRUST_REQUIRING_PI_ENTRIES = (
    'settings.json', 'mcp.json', 'extensions', 'skills', 'prompts', 'themes', 'SYSTEM.md', 'APPEND_SYSTEM.md',
)


def _pi_agent_dir() -> Path:
    env_dir = os.environ.get('PI_CODING_AGENT_DIR', '').strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / '.pi' / 'agent').resolve()


def _has_trust_requiring_project_resources(root: Path) -> bool:
    """Mirror Pi's `hasTrustRequiringProjectResources(cwd)` (read-only)."""
    home_dir = Path(os.environ.get('HOME') or str(Path.home())).expanduser().resolve()
    user_agents_skills = (home_dir / '.agents' / 'skills').resolve()
    current = root.resolve()
    pi_dir = current / '.pi'
    if any((pi_dir / entry).exists() for entry in _TRUST_REQUIRING_PI_ENTRIES):
        return True
    while True:
        agents_skills = current / '.agents' / 'skills'
        if agents_skills.exists() and agents_skills.resolve() != user_agents_skills:
            return True
        if current.parent == current:
            return False
        current = current.parent


def _parse_pi_trust_override(args: list[str] | tuple[str, ...]) -> bool | None:
    """Mirror Pi CLI `--approve`/`-a` and `--no-approve`/`-na` parsing."""
    override: bool | None = None
    for arg in args:
        if arg in ('--approve', '-a'):
            override = True
        elif arg in ('--no-approve', '-na'):
            override = False
    return override


def _check_pi_project_trust(root: Path, *, trust_override: bool | None = None) -> tuple[bool, str, bool]:
    """Read-only check mirroring Pi's `resolveProjectTrusted` so `doctor --strict` catches untrusted repos (PHY-007)."""
    if trust_override is True:
        return True, 'trusted for this launch via --approve (-a)', True
    if trust_override is False:
        return False, 'project trust disabled via --no-approve (-na); PRISM subagents require a trusted project', False

    agent_dir = _pi_agent_dir()
    trust_path = agent_dir / 'trust.json'
    settings_path = agent_dir / 'settings.json'

    saved_decision: bool | None = None
    matched_path: str | None = None
    if trust_path.is_file():
        try:
            raw = json.loads(trust_path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:
            return False, f'invalid Pi trust store {trust_path} ({type(exc).__name__})', False
        if not isinstance(raw, dict):
            return False, f'invalid Pi trust store {trust_path} (expected JSON object)', False
        norm_entries: dict[Path, tuple[str, bool]] = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, bool):
                try:
                    norm_entries[Path(k).expanduser().resolve()] = (k, v)
                except OSError:
                    continue
        cur = root.resolve()
        while True:
            hit = norm_entries.get(cur)
            if hit is not None:
                matched_path, saved_decision = hit
                break
            if cur.parent == cur:
                break
            cur = cur.parent

    if saved_decision is False:
        return (
            False,
            f'Pi project trust explicitly denied ({matched_path}); run /trust in interactive Pi or pass -- --approve (-a) to prism launch',
            False,
        )
    if saved_decision is True:
        return True, f'Pi project trusted ({matched_path})', True

    if not _has_trust_requiring_project_resources(root):
        return True, 'no trust-requiring project resources; trusted by default', True

    default_trust = 'ask'
    if settings_path.is_file():
        try:
            gset = json.loads(settings_path.read_text(encoding='utf-8-sig'))
            if isinstance(gset, dict) and gset.get('defaultProjectTrust') in ('always', 'never', 'ask'):
                default_trust = str(gset['defaultProjectTrust'])
        except (OSError, ValueError):
            pass

    if default_trust == 'always':
        return True, 'Pi defaultProjectTrust=always', True
    if default_trust == 'never':
        return (
            False,
            'Pi defaultProjectTrust=never blocks PRISM subagents; approve this repo via /trust in Pi or pass -- --approve (-a)',
            False,
        )
    return (
        False,
        f'project has trust-requiring resources (.agents/skills or .pi/*) but is not trusted in {trust_path}; '
        'approve via /trust in interactive Pi or pass -- --approve (-a) to prism launch',
        True,
    )


def _toolchain():
    with TemporaryDirectory(prefix='prism-uv-') as folder:
        proc = subprocess.run(['uv', '--no-config', '--version'], cwd=folder, capture_output=True, timeout=10)
    version = re.match(rb'uv 0\.10\.(\d+)(?:\s|$)', proc.stdout)
    if proc.returncode or not version or int(version[1]) < 12:
        raise ValueError('expected uv >=0.10.12,<0.11')
    if sys.version_info < (3, 11) or not metadata.version('prism-eda'):
        raise ValueError('unexpected CLI installation')


def _worktree(root):
    if Path(git(root, 'rev-parse', '--show-toplevel').decode().strip()).resolve() != root:
        raise ValueError('not the worktree root')
    git(root, 'worktree', 'list', '--porcelain')
    # Never check out chip code or run its hooks, even after the bootstrap commit.
    with TemporaryDirectory(prefix='prism-doctor-') as folder:
        scratch = Path(folder)
        git(scratch, 'init', '-q', '--template=', '-b', 'probe')
        args = ('-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                '-c', 'user.name=PRISM doctor', '-c', 'user.email=probe@example.invalid')
        git(scratch, *args, 'commit', '-qm', 'worktree probe', '--allow-empty')
        git(scratch, *args, 'worktree', 'add', '-q', '--detach', 'detached', 'HEAD')
        if git(scratch / 'detached', 'rev-parse', 'HEAD') != git(scratch, 'rev-parse', 'HEAD'):
            raise ValueError('worktree probe mismatch')
        git(scratch, *args, 'worktree', 'remove', 'detached')


def _pi_args(paths):
    return ['pi', '--no-extensions', *(arg for path in paths for arg in ('-e', str(path)))]


def _pi_rpc(paths):
    # Pi resolves credentials. Never read them, load project extensions or echo raw output.
    args = [*_pi_args(paths), '--offline', '--no-session', '--no-skills', '--no-context-files',
            '--no-prompt-templates', '--no-themes', '--mode', 'rpc']
    requests = ('get_commands', 'get_available_models')
    with TemporaryDirectory(prefix='prism-pi-') as folder:
        proc = subprocess.run(args, cwd=folder, text=True, capture_output=True, timeout=35,
                              input=''.join(json.dumps({'id': k, 'type': k}) + '\n' for k in requests))
    if proc.returncode or proc.stderr.strip():
        raise ValueError('Pi startup reported errors')
    replies = {}
    for line in proc.stdout.splitlines():
        event = json.loads(line)
        if not isinstance(event, dict) or event.get('type') == 'extension_error':
            raise ValueError('Pi RPC load error')
        if event.get('type') == 'response':
            key, data = event.get('id'), event.get('data')
            if event.get('success') is not True or key not in requests or key in replies or not isinstance(data, dict):
                raise ValueError('invalid or duplicate Pi RPC response')
            replies[key] = data
    try:
        commands = {x['name']: x.get('description', '') for x in replies['get_commands']['commands']}
        models = {
            f'{m["provider"]}/{m["id"]}'
            for m in replies['get_available_models']['models']
            if m.get('type') not in ('classifier', 'image')
        }
    except (TypeError, KeyError) as exc:
        raise ValueError('incomplete Pi RPC response') from exc
    if paths and not {'workflow', 'agents'} <= commands.keys():
        raise ValueError('workflow host not registered')
    description = commands.get('prism-status', '')
    if not isinstance(description, str):
        raise ValueError('invalid PRISM registration')
    prefix = 'PRISM workflows: '
    registered = set(description[len(prefix):].split(', ')) if description.startswith(prefix) else set()
    return models, registered


def _mock(root, config):
    template = mock_inputs()
    inputs = {k: read_file(safe_path(root, k)) for k in (*template, *generated(config), PROJECT)}
    dag = parse_dag(inputs[DAG])
    nodes = compile_dag(dag)
    paths = working_paths(root)
    expected = set(inputs) | {'AGENTS.local.md'}
    if expected - paths or any(not k.startswith('governance/knowledge/') for k in paths - expected):
        raise ValueError('unexpected or missing mock project files')
    if not git(root, 'rev-list', '--all', '--max-count=1').strip():
        if paths != expected or any(inputs[k] != data for k, data in template.items()):
            raise ValueError('unexpected bootstrap inputs')
        project(nodes, inputs, None)  # No synthetic SHA or approval.
    else:
        declarations, passes = parse_json(inputs['governance/inputs.json']), parse_json(inputs[HISTORY])
        epoch = declarations.get('epoch')
        stage = DISTILL if passes.get('records') else HG1
        # Rebuild and verify evidence. A valid but failing design must still be diagnosable.
        review_project(root, stage, epoch, ci_sha=config['ci_sha'])
    for node in nodes:
        if node.kind == 'Work':
            mock.validate_design(parse_json(inputs[node.write_scope[0]]))


class _ContractValidationError(ValueError):
    """Structured governance/contract.json validation failure separated from PDK/EDA checks (P2-01)."""


def _find_first_float_path(raw_text: str) -> str | None:
    """Locate the JSON key path of the first floating-point literal without echoing values."""
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return None

    def _walk(obj, prefix: str) -> str | None:
        if isinstance(obj, float):
            return prefix or '<root>'
        if isinstance(obj, dict):
            for k, v in obj.items():
                sub = f'{prefix}.{k}' if prefix else str(k)
                hit = _walk(v, sub)
                if hit is not None:
                    return hit
        elif isinstance(obj, list):
            for idx, v in enumerate(obj):
                sub = f'{prefix}[{idx}]'
                hit = _walk(v, sub)
                if hit is not None:
                    return hit
        return None

    return _walk(parsed, '')


def _format_json_diagnostic(rel_path: str, raw_bytes: bytes, exc: ValueError) -> str:
    msg = str(exc)
    if 'float' in msg.lower():
        fpath = _find_first_float_path(raw_bytes.decode('utf-8', errors='replace'))
        loc = f' field `{fpath}`' if fpath else ''
        return (
            f'Invalid numeric type in {rel_path}{loc}: expected integer, got float '
            '(convert fractional values to scaled integer units e.g. ms/us/ns/uV/uA/permille)'
        )
    return f'Invalid {rel_path}: {msg}'


def _chip(root, config):
    required = ('governance/dag.yaml', 'governance/contract.json', 'governance/budget.yaml',
                'governance/floorplan.yaml', PLAN_PATH,
                'verify/run_feasibility.py', 'verify/run_l1.py', 'verify/run_work.py')
    for rel in required:
        if not safe_path(root, rel).is_file():
            raise ValueError(f'missing generic chip file: {rel}')
    nodes = compile_dag(parse_dag(read_file(safe_path(root, 'governance/dag.yaml'))))
    budget = parse_quantities(read_file(safe_path(root, 'governance/budget.yaml')))
    plan_raw = read_file(safe_path(root, PLAN_PATH))
    try:
        plan = parse_json(plan_raw)
    except ValueError as exc:
        raise ValueError(_format_json_diagnostic(PLAN_PATH, plan_raw, exc)) from exc
    contract_raw = read_file(safe_path(root, 'governance/contract.json'))
    try:
        contract = parse_json(contract_raw)
    except ValueError as exc:
        raise _ContractValidationError(_format_json_diagnostic('governance/contract.json', contract_raw, exc)) from exc
    if not isinstance(contract, dict):
        raise _ContractValidationError(
            'Invalid governance/contract.json: expected JSON object at root'
        )
    validate_plan(plan, nodes, budget, epoch=plan['epoch'])


def _worker_check(paths):
    if not paths:
        return 'Verified external engine and offline Worker extension required'
    try:
        probe = subprocess.run(['/usr/bin/node', str(paths[-1]/'worker-check.mjs')], cwd='/',
                               env={'PATH': '/usr/bin:/bin', 'PRISM_WORKER_IMAGE': os.getenv('PRISM_WORKER_IMAGE', '')},
                               capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return 'Worker isolation preflight unavailable or timed out'
    if not probe.returncode:
        return ''
    reason = (probe.stderr if isinstance(probe.stderr, bytes) else b'').decode('utf-8', errors='replace').strip()
    if re.fullmatch(r'PRISM Worker blocked: [A-Za-z0-9 ,.()_-]{1,180}', reason):
        return reason
    return 'Check the dedicated account, rootless Docker and pinned Worker image'


def doctor(root, *, mode=None, strict=False, expected_ci=None, engine=None, engine_sha=None, worker=False, repository=None):
    with TemporaryDirectory(prefix='prism-pi-deps-') as folder:
        report, paths = _diagnose(root, Path(folder), mode=mode, strict=strict, expected_ci=expected_ci,
                                  engine=engine, engine_sha=engine_sha)
        report['worker'] = 'not_checked'
        if worker:
            reason = _worker_check(paths)
            report['worker'] = 'blocked' if reason else 'ready'
            report['checks'].append({'name': 'worker_isolation', 'status': 'FAIL' if reason else 'PASS',
                                     'detail': reason or 'Pinned Worker isolation probe passed'})
            report['ok'] = report['ok'] and not reason
        report['input'] = {'toolchain': 'working_tree'}
        try:
            head = git(root, 'rev-parse', '--verify', 'HEAD').decode().strip()
            from .input_origin import source_info
            source = source_info(root, head)
            report['input']['ralplan'] = source
            if report['mode'] == 'chip':
                from .distribution_check import diagnose_distribution
                from .git_snapshot import Revision
                files = Revision.at(root, head).read_head()
                plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else {}
                outcome = diagnose_distribution(root, plan, repository)
                report['distribution'] = outcome
                failures = [row['name'] + ': ' + row['detail'] for row in outcome['checks'] if row['status'] == 'FAIL']
                status = ('FAIL' if strict else 'WARN') if failures else (
                    'INFO' if outcome['status'] == 'not_configured' else 'PASS')
                detail = ', '.join(failures) or outcome['next_action']
                if outcome['mode'] == 'single_uid':
                    detail += ' (single_uid: check the attempt ledger as its designated writer UID)'
                report['checks'].append({'name': 'verification_distribution', 'status': status, 'detail': detail})
                if status == 'FAIL':
                    report['ok'] = False
            if report['mode'] == 'undine':
                from .git_snapshot import Revision
                snapshot = Revision.at(root, head).read_head()
                report['input']['undine'] = {'commit_sha': head, 'missing': [
                    key for key in (PLAN_PATH, DAG, 'governance/budget.yaml', 'prism.json') if key not in snapshot]}
        except ERRORS:
            report['input']['ralplan'] = {'source': 'unavailable'}
        return report


# Only these exact, data-free diagnoses may cross from doctor into launch output.
_PIN_REASONS = {
    'unexpected engine origin': 'Engineの取得元が許可されたPRISMリポジトリと一致しません。取得元と配布手順を確認してください。',
    'separate PRISM checkout and installation required': 'Engineとインストール先をチップから分離してください。',
    'invalid engine checkout or commit': 'Engineのルートと指定したコミットを確認してください。',
    'invalid Git commit SHA: expected 40 lowercase hex digits, non-null': '配布版のEngine SHAを指定してください。',
    'Git snapshot check failed: cat-file (exit 128)': 'Engineに指定SHAのオブジェクトが存在するか確認してください。',
    'Git snapshot check failed: config (exit 1)': 'Engineの取得元設定を確認してください。',
    'installed file differs from pin': 'CLIのファイルがEngine SHAと一致しません。固定版を再インストールしてください。',
    'installed file set differs from pin': 'CLIのファイル構成がEngine SHAと一致しません。固定版を再インストールしてください。',
    'modified package or dependency declaration': 'パッケージまたは依存関係の宣言を固定版と照合してください。',
    'missing pinned package': '指定SHAの配布パッケージを確認してください。',
    'unexpected package link': 'インストール済みパッケージのリンクを確認してください。',
    'unsupported engine source entry': '配布版のEngineファイル構成を確認してください。',
    'installed versions differ from pin': 'CLIとPyYAMLの版をuv.lockに合わせてください。',
    'invalid uv.lock': '配布版の依存関係ファイルを確認してください。',
}
_EXTENSION_FAILURE = 'check extension pin and offline npm cache'
_PIN_DETAILS = {reason: f'{hint} ({reason})' for reason, hint in _PIN_REASONS.items()}


_PIN_HINTS = {'unexpected engine origin': 'doctor.engine_origin_does_not_match_the', 'separate PRISM checkout and installation required': 'doctor.keep_the_engine_checkout_and_installation', 'invalid engine checkout or commit': 'doctor.check_the_engine_root_and_commit', 'invalid Git commit SHA: expected 40 lowercase hex digits, non-null': 'doctor.use_the_published_engine_sha', 'Git snapshot check failed: cat-file (exit 128)': 'doctor.check_that_the_pinned_commit_is', 'Git snapshot check failed: config (exit 1)': 'doctor.check_the_engine_origin_setting', 'installed file differs from pin': 'doctor.reinstall_the_cli_from_the_pinned', 'installed file set differs from pin': 'doctor.installed_files_differ_from_the_pin', 'modified package or dependency declaration': 'doctor.verify_package_and_dependency_declarations', 'missing pinned package': 'doctor.check_the_pinned_distribution', 'unexpected package link': 'doctor.check_links_in_the_installed_package', 'unsupported engine source entry': 'doctor.check_the_engine_file_layout', 'installed versions differ from pin': 'doctor.match_cli_and_pyyaml_versions_to', 'invalid uv.lock': 'doctor.check_the_pinned_dependency_file'}

def display_diagnostic(detail):
    if language() == 'en':
        for code, known in _PIN_DETAILS.items():
            if detail == known:
                return tr(_PIN_HINTS[code]) + ' (' + code + ')'
    return detail

def _launch_failure(report):
    failed = {c['name']: c['detail'] for c in report['checks'] if c['status'] == 'FAIL'}
    deferred: set[str] = set()
    if 'engine' in failed:
        deferred.update(('workflow', 'workflow_host', 'prism_extension', 'entrypoints'))
    elif 'ci_pin' in failed:
        deferred.add('workflow')
    if 'workflow_host' in failed:
        deferred.update(('prism_extension', 'entrypoints'))
    elif 'prism_extension' in failed:
        deferred.add('entrypoints')
    if 'pi' in failed:
        deferred.add('models')
        if failed.get('workflow_host') != _EXTENSION_FAILURE:
            deferred.add('workflow_host')
    lines = [tr('doctor.prism_launch_stopped'), tr('doctor.cause')]
    for name, detail in failed.items():
        if name in deferred:
            continue
        if name in ('engine', 'dependencies') and detail in _PIN_DETAILS.values():
            lines.append(f'  {name} — {display_diagnostic(detail)}')
        elif name == 'workflow_host' and detail == _EXTENSION_FAILURE:
            lines.append(tr('doctor.workflow_host_check_the_extension_pin'))
        elif name == 'engine':
            lines.append(tr('doctor.engine_check_the_origin_permissions_and'))
        elif name == 'dependencies':
            lines.append(tr('doctor.dependencies_check_the_cli_and_pyyaml'))
        else:
            lines.append('  ' + name)
    effects = [name for name in failed if name in deferred]
    if effects:
        lines.append(tr('doctor.could_not_check') + ', '.join(effects))
    lines.append(tr('doctor.next_step_rerun_prism_doctor_strict'))
    return '\n'.join(lines)


def preflight_work_review_launch(
    root: Path,
    engine_sha: str,
    ci_sha: str,
    pi_args: list[str],
    *,
    mode: str,
    work_review_path: Path | None = None,
    home: Path | None = None,
    username: str | None = None,
    gate_chips: Path | None = None,
    worker_chips: Path | None = None,
) -> dict:
    """Validate all HG2 audit intake preconditions BEFORE launching Pi or calling AI (Proposal 2 / K-117)."""
    import hashlib
    import pwd
    import stat
    from prism_core.canonical import canonical, digest
    from . import intake
    from .git_snapshot import require_external

    if mode not in ('chip', 'undine'):
        raise ValueError(f'HG2 audit preflight failed [mode]: expected chip or undine, actual {mode!r}')

    eff_home = Path(home) if home is not None else Path(os.environ.get('HOME') or Path.home())
    eff_user = username if username is not None else pwd.getpwuid(os.geteuid()).pw_name
    eff_gate = gate_chips if gate_chips is not None else intake.GATE_CHIPS
    eff_worker = worker_chips if worker_chips is not None else intake.WORKER_CHIPS

    # 1. Foreground tools MUST be restricted to workflow only (`--tools workflow`).
    tool_vals: list[str] = []
    i = 0
    while i < len(pi_args):
        tok = pi_args[i]
        if tok == '--tools' and i + 1 < len(pi_args):
            tool_vals.append(pi_args[i + 1])
            i += 2
            continue
        if tok.startswith('--tools='):
            tool_vals.append(tok.split('=', 1)[1])
        i += 1
    if tool_vals != ['workflow']:
        raise ValueError(
            f'HG2 audit preflight failed [foreground_tools]: expected --tools workflow, '
            f'actual {tool_vals or "unspecified (default read/bash/edit/write tools enabled)"}'
        )

    # 2. Isolated HOME format + real filesystem checks required by handoff.py when running as prism-worker (or strict mode).
    strict_paths = eff_user == intake.CONTROLLER or os.environ.get('PRISM_AUDIT_PREFLIGHT_STRICT') == '1'
    if strict_paths:
        if eff_home.parent != Path('/var/tmp') or not re.fullmatch(r'prism-pi\.[a-zA-Z0-9_]{8}', eff_home.name):
            raise ValueError(
                f'HG2 audit preflight failed [isolated_home]: expected HOME=/var/tmp/prism-pi.<8-chars> '
                f'(mktemp -d /var/tmp/prism-pi.XXXXXXXX), actual {eff_home}'
            )
        try:
            st_home = eff_home.lstat()
        except OSError as exc:
            raise ValueError(f'HG2 audit preflight failed [isolated_home]: directory does not exist ({eff_home})') from exc
        eff_uid = os.geteuid() if username is None else st_home.st_uid if eff_user != pwd.getpwuid(os.geteuid()).pw_name else os.geteuid()
        if (
            not stat.S_ISDIR(st_home.st_mode)
            or eff_home.resolve(strict=True) != eff_home
            or st_home.st_uid != eff_uid
            or (st_home.st_mode & 0o027) != 0
        ):
            raise ValueError(
                f'HG2 audit preflight failed [isolated_home]: expected real controller-owned dir '
                f'with mode & 0o027 == 0 (actual mode={oct(st_home.st_mode & 0o777)}, path={eff_home})'
            )
        if any(os.path.lexists(eff_home / rel) for rel in ('.pi/workflows', '.pi/agent/sessions')):
            raise ValueError(
                f'HG2 audit preflight failed [isolated_home]: isolated HOME already contains prior Pi '
                f'session or workflow history ({eff_home}); create a fresh mktemp -d /var/tmp/prism-pi.XXXXXXXX'
            )
        # 3. Matching chip checkout path under ~/prism-chips/<same-name>.
        resolved_root = root.resolve()
        if resolved_root.parent != eff_worker:
            raise ValueError(
                f'HG2 audit preflight failed [controller_checkout]: expected {eff_worker}/<chip-name> '
                f'matching {eff_gate}/<chip-name>, actual {resolved_root}'
            )
        try:
            gate_readable = eff_gate.is_dir()
            gate_chip_ok = (eff_gate / resolved_root.name).is_dir() if gate_readable else True
        except PermissionError:
            gate_readable = False
            gate_chip_ok = True
        if gate_readable and not gate_chip_ok:
            raise ValueError(
                f'HG2 audit preflight failed [controller_checkout]: matching Gatekeeper checkout missing at '
                f'{eff_gate / resolved_root.name}'
            )

    raw_max_repairs = os.environ.get('PRISM_HG2_MAX_REPAIRS')
    if mode == 'chip' and raw_max_repairs is not None and not re.fullmatch(r'[012]', raw_max_repairs.strip()):
        raise ValueError(
            f'HG2 audit preflight failed [max_repairs]: PRISM_HG2_MAX_REPAIRS must be 0, 1, or 2, actual {raw_max_repairs!r}'
        )

    summary: dict = {
        'status': 'preflight_ok',
        'foreground_tools': 'workflow',
        'home': str(eff_home),
        'cwd': str(root.resolve()),
        'can_promote': False,
        'can_tapeout': False,
    }
    if work_review_path is not None:
        wr = Path(os.path.abspath(work_review_path))
        if wr.is_symlink() or not wr.exists() or not wr.is_file() or wr.resolve(strict=True) != wr:
            raise ValueError(f'HG2 audit preflight failed [work_review_request]: missing or symlink {wr}')
        require_external(root.resolve(), wr)
        st = wr.lstat()
        if st.st_nlink != 1 or st.st_size > 262144 or (st.st_mode & 0o027):
            raise ValueError(
                f'HG2 audit preflight failed [work_review_request]: expected regular nlink=1 file <= 262144 B '
                f'with mode & 0o027 == 0 (actual size={st.st_size}, nlink={st.st_nlink}, mode={oct(st.st_mode & 0o777)})'
            )
        raw = wr.read_bytes()
        req = parse_json(raw)
        if not isinstance(req, dict) or raw != canonical(req):
            raise ValueError('HG2 audit preflight failed [work_review_request]: request is not canonical JSON')
        exp_schema = 'prism.chip-review-request/v1' if mode == 'chip' else 'prism.work-review-request/v1'
        exp_facts = 'prism.chip-review-facts/v1' if mode == 'chip' else 'prism.work-review-facts/v1'
        if req.get('schema') != exp_schema:
            raise ValueError(
                f'HG2 audit preflight failed [work_review_request]: expected schema={exp_schema}, actual {req.get("schema")!r}'
            )
        if req.get('engine_sha') != engine_sha or req.get('ci_sha') != ci_sha:
            raise ValueError('HG2 audit preflight failed [work_review_request]: engine_sha or ci_sha mismatch')
        facts = req.get('facts')
        if not isinstance(facts, dict) or facts.get('schema') != exp_facts or digest(facts) != req.get('facts_sha256'):
            raise ValueError('HG2 audit preflight failed [work_review_request]: facts_sha256 mismatch')
        if not isinstance(req.get('instruction'), str) or not req['instruction'].strip():
            raise ValueError('HG2 audit preflight failed [work_review_request]: missing instruction')
        if mode == 'chip':
            l0 = facts.get('layer0')
            if (
                not isinstance(l0, dict)
                or not l0.get('hg1_freeze_intact')
                or type(l0.get('all_can_tapeout')) is not bool
                or digest(l0) != facts.get('layer0_sha256')
            ):
                raise ValueError('HG2 audit preflight failed [work_review_request]: unbound HG2 candidate')
            aud_s = req.get('audit_schema')
            if (
                not isinstance(aud_s, dict)
                or aud_s.get('type') != 'object'
                or not isinstance(aud_s.get('properties'), dict)
                or not aud_s['properties']
                or aud_s.get('additionalProperties') is not False
            ):
                raise ValueError('HG2 audit preflight failed [work_review_request]: invalid or empty audit_schema')
            rev_model = facts.get('reviewer_model')
            if not isinstance(rev_model, str) or not (1 <= len(rev_model.strip()) <= 120):
                raise ValueError('HG2 audit preflight failed [work_review_request]: invalid or overlong reviewer_model')
        pin = hashlib.sha256(raw).hexdigest()
        env_pin = os.environ.get('PRISM_WORK_REVIEW_SHA256')
        if env_pin is not None and env_pin != pin:
            raise ValueError(
                f'HG2 audit preflight failed [work_review_request]: PRISM_WORK_REVIEW_SHA256 mismatch '
                f'(env={env_pin}, file={pin})'
            )
        summary.update(work_review_file=str(wr), work_review_sha256=pin, facts_sha256=req['facts_sha256'])
    return summary


def launch(root, engine, engine_sha, ci_sha, args, *, mode, work_review=None, dry_run=False):
    """Keep the exact offline RPC probe tree alive for the interactive child."""
    if mode not in SUPPORTED_MODES:
        raise ValueError('explicit PRISM mode required')
    if any(arg.startswith(('-e', '--extension')) for arg in args):
        raise ValueError('additional Pi extensions are not permitted')
    # W1-P1-08: Always preflight inherited PRISM_WORK_REVIEW_* environment variables, never bypass via env.
    env_wr = os.environ.get('PRISM_WORK_REVIEW_FILE')
    env_pin = os.environ.get('PRISM_WORK_REVIEW_SHA256')
    if work_review is not None and env_wr is not None:
        if os.path.abspath(work_review) != os.path.abspath(env_wr):
            raise ValueError(
                'HG2 audit preflight failed [work_review_request]: --work-review and PRISM_WORK_REVIEW_FILE disagree'
            )
    if work_review is None and env_wr is None and env_pin is not None:
        raise ValueError(
            'HG2 audit preflight failed [work_review_request]: PRISM_WORK_REVIEW_SHA256 set without request file'
        )
    effective_wr = work_review if work_review is not None else (Path(env_wr) if env_wr is not None else None)
    wr_summary = None
    if effective_wr is not None or dry_run:
        wr_summary = preflight_work_review_launch(
            root, engine_sha, ci_sha, list(args), mode=mode, work_review_path=effective_wr,
        )
        if dry_run:
            from prism_core.canonical import canonical
            print(canonical({**wr_summary, 'status': 'dry_run_ok', 'mode': mode}).decode('utf-8'))
            return 0
    with TemporaryDirectory(prefix='prism-pi-deps-') as folder:
        report, paths = _diagnose(root, Path(folder), mode=mode, strict=True, expected_ci=ci_sha,
                                  engine=engine, engine_sha=engine_sha,
                                  trust_override=_parse_pi_trust_override(args))
        if not report['ok'] or not paths:
            raise ValueError(_launch_failure(report))
        executable = Path(sys.argv[0]).resolve(strict=True)
        if executable.is_relative_to(root.resolve()) or not os.access(executable, os.X_OK):
            raise ValueError('launch requires an installed external prism executable')
        env = dict(os.environ, PRISM_CLI=str(executable), PRISM_ENGINE_SHA=engine_sha, PRISM_CI_SHA=ci_sha,
                   PRISM_ENGINE_ROOT=str(engine.resolve()), PRISM_MODE=mode,
                   PRISM_DISPLAY_LANG=language())
        if wr_summary and 'work_review_sha256' in wr_summary:
            env['PRISM_WORK_REVIEW_FILE'] = wr_summary['work_review_file']
            env['PRISM_WORK_REVIEW_SHA256'] = wr_summary['work_review_sha256']
        else:
            for key in ('PRISM_WORK_REVIEW_FILE', 'PRISM_WORK_REVIEW_SHA256', 'PRISM_CHIP_REVIEW_PIN'):
                env.pop(key, None)
        # Only the pinned, offline-tested extension may launch a Worker. Do not give
        # the probe model credentials or inherit project-specific Node options.
        if reason := _worker_check(paths):
            raise ValueError(f'Worker isolation preflight failed. {reason}')
        return subprocess.run([*_pi_args(paths), *args], cwd=root, env=env).returncode


def review_preflight(root, config, engine, revision, ci, bench, *, resume):
    """The first measurement itself verifies the native lock/export. A resume never launches Pi."""
    if resume:
        from .undine_phase0 import probe_bench
        _toolchain()
        release.verify_local(root, engine, revision, ci)
        probe_bench(root, config, bench)
        return
    with TemporaryDirectory(prefix='prism-pi-deps-') as folder:
        report, _ = _diagnose(root, Path(folder), mode='undine', strict=True, expected_ci=ci,
                              engine=engine, engine_sha=revision, measuring=True)
        if not report['ok']:
            raise ValueError('strict Undine diagnosis failed; run doctor --strict')


def _diagnose(root, scratch, *, mode, strict=False, expected_ci=None, engine=None, engine_sha=None,
              measuring=False, trust_override=None):
    root = resolve_root(root)
    implicit_engine = engine is None
    engine = (engine or Path(__file__).resolve().parents[3]).resolve()
    expected_ci = expected_ci or os.environ.get('PRISM_CI_SHA')
    engine_sha = engine_sha or os.environ.get('PRISM_ENGINE_SHA')
    checks = []

    def check(key, success, ok, failure, *, prerequisite=False):
        status = 'PASS' if success else 'WARN' if prerequisite and not strict else 'FAIL'
        checks.append({'name': key, 'status': status, 'detail': ok if success else failure})
        return success

    def probe(key, fn, ok, failure, *, prerequisite=False):
        try:
            fn()
        except ERRORS as exc:
            if key == 'engine' and implicit_engine:
                detail = tr('doctor.missing_engine_root')
                if isinstance(exc, ValueError) and str(exc) in _PIN_DETAILS:
                    detail += ' (' + str(exc) + ')'
            elif key in ('engine', 'dependencies') and isinstance(exc, ValueError) and str(exc) in _PIN_DETAILS:
                detail = _PIN_DETAILS[str(exc)]
            elif 'dubious ownership' in str(exc):
                detail = (
                    f'{failure}: Git dubious ownership (checkout owned by another UID; '
                    'provision with tools/worker/provision-release.sh read-only bind-mount)'
                )
            else:
                detail = f'{failure} ({type(exc).__name__})'
            return check(key, False, ok, detail, prerequisite=prerequisite)
        return check(key, True, ok, failure)

    config = read_declaration(root)
    matching = mode is None or mode == config['mode']
    source = 'project' if mode is None else 'explicit'
    check('mode', matching, f"{config['mode']} ({source})", 'requested mode mismatch; no fallback')
    pin = config['ci_sha']
    check('ci_pin', pin == expected_ci, 'externally matched', 'provide the correct trusted --ci-sha',
          prerequisite=expected_ci is None)
    try:
        synced = sync(root, check=True)['ok']
    except ValueError:
        synced = False
    check('sync', synced, 'managed files match', 'managed files changed or missing')
    probe('toolchain', _toolchain, 'Python 3.11+, uv >=0.10.12,<0.11 and installed prism-eda',
          'install pinned uv (e.g. pip install uv==0.10.12) and installed prism-eda CLI', prerequisite=True)
    probe('worktree', lambda: _worktree(root), 'Git root and isolated add/remove OK', 'Git worktree unavailable')
    origin_diag = github.diagnose_origin(root, mode=config['mode'])
    if origin_diag.get('remote_configured'):
        ok_detail = f'{origin_diag["reason"]} [GitHub API unverified offline]'
        fail_detail = (
            f'{origin_diag["reason"]} | rule: {origin_diag["rule"]} | '
            f'affects: {", ".join(origin_diag.get("affected_stages") or [])} | '
            f'fix: {origin_diag.get("fix_hint") or "check remote.origin.url"}'
        )
        check('origin_hg1', bool(origin_diag['ok']), ok_detail, fail_detail)
    elif config['mode'] == 'chip':
        check('origin_hg1', True, origin_diag['reason'], '')
    if matching and config['mode'] == 'undine' and not measuring:
        from .undine_phase0 import diagnose
        probe('undine', lambda: diagnose(root, config, engine_sha), 'PDK lock, tools, TB export and Phase 0 contracts match',
              'verify external Undine/PDK paths, pinned environment, views and chip inputs')
    elif matching and config['mode'] == 'mock':
        probe('mock', lambda: _mock(root, config), 'lock, TB, DAG, floorplan, budgets and data parsed', 'invalid mock inputs')
    elif matching and config['mode'] == 'chip':
        contract_failed_msg: str | None = None
        try:
            _chip(root, config)
        except _ContractValidationError as exc:
            contract_failed_msg = str(exc)
            check('chip', False, '', contract_failed_msg)
        except ERRORS as exc:
            msg = str(exc)
            if 'dubious ownership' in msg:
                detail = (
                    'check governance/{dag,contract,budget,floorplan,plan.json} and verify/*.py: '
                    'Git dubious ownership (provision with tools/worker/provision-release.sh read-only bind-mount)'
                )
            elif msg.startswith(('Invalid ', 'missing generic chip file:')):
                detail = msg
            else:
                detail = f'check governance/{{dag,contract,budget,floorplan,plan.json}} and verify/*.py ({type(exc).__name__}: {msg[:160]})'
            check('chip', False, '', detail)
        else:
            check('chip', True, 'generic chip governance, plan and verify oracles validated', '')

        from .toolchain_runner import check_toolchain, has_toolchain_declaration
        if has_toolchain_declaration(root):
            if contract_failed_msg is not None:
                # P2-01: Run PDK/EDA checks independently without contract cross-check; never misreport contract errors as PDK/EDA FAIL!
                try:
                    tc_res = check_toolchain(
                        root,
                        engine_root=engine,
                        run_smoke=True,
                        skip_contract_crosscheck=True,
                    )
                    pdk_note = ' [contract cross-check skipped: governance/contract.json invalid]'
                    if tc_res['pdk_ok']:
                        check('pdk', True, tc_res['pdk']['detail'] + pdk_note, '')
                    else:
                        checks.append({
                            'name': 'pdk',
                            'status': 'SKIPPED',
                            'detail': f'Contract validation failed; independent PDK probe inconclusive ({tc_res["pdk"]["detail"]})',
                        })
                    eda_ok_detail = ', '.join(f'{t["id"]} {t["detected"]}' for t in tc_res['tools']) or 'no tools declared'
                    if tc_res['eda_ok']:
                        check('eda', True, eda_ok_detail + pdk_note, '')
                    else:
                        eda_fails = [t['detail'] for t in tc_res['tools'] if not t['ok']]
                        eda_fails.extend(c['detail'] for c in tc_res['containers'] if not c.get('needed_by') and not c['ok'])
                        checks.append({
                            'name': 'eda',
                            'status': 'SKIPPED',
                            'detail': f'Contract validation failed; independent EDA probe inconclusive ({"; ".join(eda_fails) or "unavailable"})',
                        })
                except ERRORS:
                    checks.append({'name': 'pdk', 'status': 'SKIPPED', 'detail': 'Contract validation failed'})
                    checks.append({'name': 'eda', 'status': 'SKIPPED', 'detail': 'Contract validation failed'})
            else:
                try:
                    tc_res = check_toolchain(root, engine_root=engine, run_smoke=True)
                    pdk_detail = tc_res['pdk']['detail']
                    if not tc_res['pdk_ok']:
                        pdk_detail = f'{pdk_detail} | 次の操作： {tc_res["next_command"]}'
                    check('pdk', tc_res['pdk_ok'], pdk_detail, pdk_detail)
                    eda_fails = [t['detail'] for t in tc_res['tools'] if not t['ok']]
                    eda_fails.extend(c['detail'] for c in tc_res['containers'] if not c.get('needed_by') and not c['ok'])
                    eda_ok_detail = ', '.join(f'{t["id"]} {t["detected"]}' for t in tc_res['tools']) or 'no tools declared'
                    eda_fail_detail = '; '.join(eda_fails) + f' | 次の操作： {tc_res["next_command"]}' if eda_fails else ''
                    check('eda', tc_res['eda_ok'], eda_ok_detail, eda_fail_detail or 'EDA check failed')
                except ERRORS as exc:
                    msg = f'{exc} | 次の操作： prism toolchain plan --root "{root}"'
                    check('pdk', False, '', msg)
                    check('eda', False, '', msg)
        elif contract_failed_msg is not None:
            checks.append({'name': 'pdk', 'status': 'SKIPPED', 'detail': 'Contract validation failed'})
            checks.append({'name': 'eda', 'status': 'SKIPPED', 'detail': 'Contract validation failed'})
        else:
            msg = 'missing governance/toolchain.json | 次の操作： governance/toolchain.json に PDK とツールを宣言してください'
            check('pdk', False, '', msg)
            check('eda', False, '', msg)
    verified = probe('engine', lambda: release.identity(root, engine, engine_sha), 'installed files match engine SHA',
                     'provide a trusted --engine-root and --engine-sha matching the installed CLI',
                     prerequisite=engine_sha is None)
    if verified:
        probe('dependencies', lambda: release.locked(engine, engine_sha), 'versions match uv.lock',
              'installed CLI or PyYAML differs from uv.lock')
    if verified and pin == expected_ci:
        if config['mode'] == 'chip':
            probe('workflow', lambda: release.workflow_blob(engine, engine_sha, pin, CHIP_WORKFLOW),
                  'reusable generic chip workflow found at ci_sha',
                  'missing prism-chip-gate.yml at --ci-sha', prerequisite=True)
        else:
            probe('workflow', lambda: release.workflow(engine, engine_sha, pin), 'reusable workflow pins Python engine',
                  'missing, legacy or mismatched v0.3.1 Python gate', prerequisite=True)
    else:
        check('workflow', False, '', 'cannot verify engine/workflow pair', prerequisite=True)

    paths = []
    host_error = 'engine not verified'
    if verified:
        try:
            paths = release.extensions(engine, engine_sha, scratch)
            host_error = 'check workflow and role registration'
        except ERRORS:
            host_error = _EXTENSION_FAILURE
    try:
        available, registered = _pi_rpc(paths)
        live = True
    except ERRORS:
        available, registered, live = set(), set(), False
    check('pi', live, 'offline Pi RPC', 'Pi RPC startup failed', prerequisite=True)
    trust_ok, trust_detail, trust_prereq = _check_pi_project_trust(root, trust_override=trust_override)
    check('project_trust', trust_ok, trust_detail, trust_detail, prerequisite=trust_prereq)
    check('workflow_host', live and bool(paths), 'workflow + roles loaded',
          host_error, prerequisite=True)
    loaded = bool(paths and registered)
    check('prism_extension', loaded, 'pinned PRISM extension loaded',
          'PRISM extension or role files not verified', prerequisite=True)
    missing_functions = sorted(set(WRAPPERS.values()) - registered)
    check('entrypoints', loaded and not missing_functions, 'all chip workflows registered',
          'missing workflow registrations: ' + ', '.join(missing_functions), prerequisite=True)
    models = config['models']
    missing = [role for role, value in models.items() if value.rsplit(':', 1)[0] not in available]
    ok_detail = 'three aliases resolved' if len(models) == 3 else f'{len(models)} aliases resolved'
    check('models', not missing, ok_detail, 'unavailable: ' + ', '.join(missing), prerequisite=True)
    if models == MODELS and config['mode'] == 'mock':
        checks.append({'name': 'vendors', 'status': 'WARN', 'detail': 'Sol -> Astra: mock development exception only'})
    else:
        probe('vendors', lambda: check_model_policy(config), 'distinct known vendor families',
              'unknown vendor family or same-vendor pairing')
    return {'operation': 'doctor', 'strict': strict, 'checks': checks, 'can_promote': False,
            'mode': config['mode'] if mode is None else mode, 'mode_source': source,
            'ok': not any(x['status'] == 'FAIL' for x in checks)}, paths
