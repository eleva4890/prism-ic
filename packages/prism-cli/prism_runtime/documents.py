"""Strict data readers for local files and Git blobs."""
from hashlib import sha256
import json
import re
import shutil
import stat

import yaml

from prism_core.canonical import canonical


class _Loader(yaml.SafeLoader):
    # v1 DAG fields are strings, arrays or maps. 'on' and 'off' are identifiers.
    yaml_implicit_resolvers: dict = {}

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError('YAML aliases are not supported')
        if self.peek_event().tag is not None:
            raise ValueError('explicit YAML tags are not supported')
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        return _unique((self.construct_object(k, deep=deep), self.construct_object(v, deep=deep))
                       for k, v in node.value)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ValueError(f'non-string or duplicate key: {key!r}')
        result[key] = value
    return result


def safe_path(root, key):
    """Only engine-owned relative paths; reject links on intermediate directories too."""
    if any(part in ('', '.', '..') or '\\' in part for part in key.split('/')):
        raise ValueError('invalid managed path')
    path = root
    for part in key.split('/'):
        path /= part
        if path.is_symlink():
            raise ValueError(f'link in managed path: {key}')
        if path.exists() and path != root / key and not path.is_dir():
            raise ValueError(f'invalid parent: {key}')
    if path.exists():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f'expected single regular file: {key}')
    return path


def resolve_root(root):
    root = root.absolute()
    if any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError('project root must not traverse a symlink')
    return root.resolve()


def file_hashes(files):
    return {k: sha256(v).hexdigest() for k, v in files.items()}


def publish(folder, files):
    # New directories only. Publish the receipt last and never overwrite an existing run.
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        for path, data in files.items():
            pending = folder / '.pending'
            with pending.open('xb') as stream:
                stream.write(data)
            pending.rename(folder / path)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def read_file(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024**2:
        raise ValueError(f'expected a regular file of at most 4 MiB: {path}')
    return path.read_bytes()


def parse_dag(raw):
    return yaml.load(raw.decode('utf-8'), Loader=_Loader)


class _QuantityLoader(_Loader):
    """Only unquoted unsigned base-10 integers are numbers in quantity declarations."""


_QuantityLoader.add_implicit_resolver('tag:yaml.org,2002:int', re.compile(r'^(0|[1-9][0-9]*)$'), list('0123456789'))


def parse_quantities(raw):
    doc = yaml.load(raw.decode('utf-8'), Loader=_QuantityLoader)
    canonical(doc)
    return doc


def _json_object(raw):
    doc = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    if not isinstance(doc, dict):
        raise ValueError('expected a JSON object')
    return doc


def parse_metadata(raw):
    """Pi usage and accounting metadata may contain finite decimal costs."""
    doc = _json_object(raw)
    json.dumps(doc, allow_nan=False)
    return doc


def parse_json(raw):
    doc = _json_object(raw)
    canonical(doc)  # Reject float/NaN, out-of-range integers and ambiguous strings everywhere.
    return doc


def load_dag(path):
    return parse_dag(read_file(path))


def load_json(path):
    return parse_json(read_file(path))
