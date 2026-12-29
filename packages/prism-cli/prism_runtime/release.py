"""Check an external, independently pinned release. Never load chip dependencies."""
from importlib import metadata
import os
from pathlib import Path
import re
import subprocess
import tomllib

import yaml

from prism_core.canonical import commit_sha
from .documents import load_json, read_file
from .git_snapshot import git, read_blobs
from .scaffold import MODELS, REPOSITORY, TEMPLATES, WORKFLOW

CLI = 'packages/prism-cli'
EXT = 'packages/pi-extension'


def _blob(engine, revision, key):
    return git(engine, 'cat-file', 'blob', f'{revision}:{key}')


def _runtime_file(prefix, key):
    if prefix == EXT:
        return not (key == 'README.md' or (key.startswith('tests/') and key.endswith('.mjs')))
    return not (prefix == f'{CLI}/adapters' and key == 'undine/README.md')


def _verify_files(engine, revision, prefix, directory):
    expected = {}
    for entry in git(engine, 'ls-tree', '-rz', revision, '--', prefix).split(b'\0')[:-1]:
        meta, raw = entry.split(b'\t', 1)
        mode, kind, oid = meta.split()
        expected_mode = b'100755' if raw == f'{EXT}/start.sh'.encode() else b'100644'
        if mode != expected_mode or kind != b'blob':
            raise ValueError('unsupported engine source entry')
        key = raw.decode().removeprefix(prefix + '/')
        if _runtime_file(prefix, key):
            expected[key] = oid
    if not expected or directory.is_symlink():
        raise ValueError('missing pinned package')
    actual: set[str] = set()
    for folder, dirs, files in os.walk(directory):
        parent = Path(folder)
        if prefix == EXT and parent == directory and 'node_modules' in dirs:
            dirs.remove('node_modules')
        if '__pycache__' in dirs:
            dirs.remove('__pycache__')
        if any((parent / key).is_symlink() for key in dirs + files):
            raise ValueError('unexpected package link')
        for name in files:
            key = (parent / name).relative_to(directory).as_posix()
            if _runtime_file(prefix, key):
                actual.add(key)
    if actual != expected.keys():
        raise ValueError('installed file set differs from pin')
    blobs = read_blobs(engine, expected.values())
    for key, oid in expected.items():
        if read_file(directory / key) != blobs[oid]:
            raise ValueError('installed file differs from pin')
    return expected


def identity(root, engine, revision):
    """Verify installed Python files, including wheel resources, against Git blobs."""
    commit_sha(revision)
    installed = Path(__file__).resolve().parent.parent
    if engine.is_relative_to(root) or root.is_relative_to(engine) or installed.is_relative_to(root):
        raise ValueError('separate PRISM checkout and installation required')
    origin = git(engine, 'config', '--get', 'remote.origin.url').decode().strip().removesuffix('.git')
    if origin not in (f'https://github.com/{REPOSITORY}', f'git@github.com:{REPOSITORY}',
                      f'ssh://git@github.com/{REPOSITORY}'):
        raise ValueError('unexpected engine origin')
    if git(engine, 'rev-parse', '--show-prefix').strip() or git(engine, 'cat-file', '-t', revision) != b'commit\n':
        raise ValueError('invalid engine checkout or commit')
    for package in ('prism_core', 'prism_runtime', 'adapters'):
        _verify_files(engine, revision, f'{CLI}/{package}', installed / package)
    for key in ('pyproject.toml', 'uv.lock'):
        if _blob(engine, revision, f'{CLI}/{key}') != read_file(engine / CLI / key):
            raise ValueError('modified package or dependency declaration')


def locked(engine, revision):
    lock = tomllib.loads(_blob(engine, revision, f'{CLI}/uv.lock').decode())
    try:
        versions = {p['name']: p['version'] for p in lock['package']}
    except (KeyError, TypeError) as exc:
        raise ValueError('invalid uv.lock') from exc
    if versions != {'prism-eda': metadata.version('prism-eda'), 'pyyaml': yaml.__version__}:
        raise ValueError('installed versions differ from pin')


def _ci_requirement(lock):
    """Project the one supported CI wheel from uv.lock, never resolve on the runner."""
    try:
        package, = (p for p in tomllib.loads(lock.decode())['package'] if p['name'] == 'pyyaml')
        wheel, = (w for w in package['wheels'] if 'cp312-cp312-manylinux' in w['url'] and 'x86_64' in w['url'])
        value = f'PyYAML=={package["version"]} --hash={wheel["hash"]}'
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError('missing or ambiguous CI wheel in uv.lock') from exc
    if not re.fullmatch(r'PyYAML==[0-9]+(?:\.[0-9]+)+ --hash=sha256:[0-9a-f]{64}', value):
        raise ValueError('invalid locked CI requirement')
    return value.encode()


def render_workflow(revision, *, lock=None):
    # Source checkout for maintainers; installed packages receive the verified Git blob below.
    if lock is None:
        lock = read_file(Path(__file__).parents[1] / 'uv.lock')
    template = read_file(TEMPLATES / 'prism-gate.yml.in')
    return (template.replace(b'__ENGINE_REPOSITORY__', REPOSITORY.encode())
            .replace(b'__ENGINE_SHA__', commit_sha(revision).encode())
            .replace(b'__CI_REQUIREMENT__', _ci_requirement(lock)))


def workflow_blob(engine, revision, ci, path):
    if commit_sha(ci) == commit_sha(revision) or git(engine, 'cat-file', '-t', ci) != b'commit\n':
        raise ValueError('expected a distinct Workflow commit')
    git(engine, 'merge-base', '--is-ancestor', revision, ci)
    return _blob(engine, ci, path)


def workflow(engine, revision, ci):
    expected = render_workflow(revision, lock=_blob(engine, commit_sha(revision), f'{CLI}/uv.lock'))
    if workflow_blob(engine, revision, ci, WORKFLOW) != expected:
        raise ValueError('legacy or mismatched engine workflow')
    if git(engine, 'diff', '--name-only', revision, ci, '--', 'packages', 'ci', 'tools').strip():
        raise ValueError('execution files changed after the engine pin')
    chip_gate = '.github/workflows/prism-chip-gate.yml'
    if workflow_blob(engine, revision, ci, chip_gate) != _blob(engine, revision, chip_gate):
        raise ValueError('chip workflow changed after the engine pin')


def verify_engine(root, engine, revision, ci):
    engine = engine.resolve(strict=True)
    identity(root.resolve(strict=True), engine, revision)
    locked(engine, revision)
    workflow(engine, revision, ci)
    return engine


def verify_local(root, engine, revision, ci):
    verified = verify_engine(root, engine, revision, ci)
    extension_sources(verified, revision)


def extension_sources(engine, revision):
    files = _verify_files(engine, revision, EXT, engine / EXT)
    if 'index.ts' not in files or not all(f'roles/{r}.md' in files for r in MODELS):
        raise ValueError('missing v0.3.1 roles')
    return files


def extensions(engine, revision, scratch):
    """Probe locked dependencies, not a possibly modified node_modules or chip .npmrc."""
    files = extension_sources(engine, revision)
    blobs = read_blobs(engine, files.values())
    for key, oid in files.items():
        path = scratch / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blobs[oid])
    proc = subprocess.run(['npm', 'ci', '--ignore-scripts', '--legacy-peer-deps', '--omit=dev', '--offline',
                           '--no-audit', '--no-fund'], cwd=scratch, capture_output=True, timeout=30)
    if proc.returncode:
        raise ValueError('pinned offline npm install failed')
    deps = scratch / 'node_modules'
    host, roles = deps / 'pi-extensible-workflows', deps / '@piewf/pi-ext-roles'
    dependencies = load_json(scratch / 'package.json')['dependencies']
    for path, package in ((host, 'pi-extensible-workflows'), (roles, '@piewf/pi-ext-roles')):
        info = load_json(path / 'package.json')
        if info.get('name') != package or info.get('version') != dependencies.get(package):
            raise ValueError('unexpected workflow package')
    exports = load_json(host / 'package.json').get('exports')
    paths = []
    for key in ('.', './trajectory'):
        entry = exports.get(key) if isinstance(exports, dict) else None
        if not isinstance(entry, str) or not entry.startswith('./'):
            raise ValueError('missing workflow package export')
        path = (host / entry).resolve(strict=True)
        if not path.is_relative_to(host) or not path.is_file():
            raise ValueError('unexpected workflow package export')
        paths.append(path)
    return [*paths, roles, scratch]
