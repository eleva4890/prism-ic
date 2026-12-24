"""Only the pinned local tool and rule files enter a fresh inspection."""
from hashlib import sha256
from pathlib import Path

from .documents import read_file, resolve_root, safe_path

MANIFEST = Path(__file__).with_name('tt_precheck.sha256')


def pinned_files(root, revision, *, prefix=''):
    root = resolve_root(root)
    files = {}
    for line in read_file(MANIFEST).decode('ascii').splitlines():
        expected, path = line.split('  ')
        sha, key = path.split('/', 1)
        if sha != revision or not key.startswith(prefix):
            continue
        data = read_file(safe_path(root, key))
        if sha256(data).hexdigest() != expected:
            raise ValueError(f'wrong precheck input: {key}')
        files[key] = data
    if not files:
        raise ValueError('missing precheck profile')
    return files


def stage(root, contents):
    for key, data in contents.items():
        target = root/key
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(data)


def unchanged(root, contents):
    if any(read_file(safe_path(root, key)) != data for key, data in contents.items()):
        raise ValueError('input changed during precheck')
