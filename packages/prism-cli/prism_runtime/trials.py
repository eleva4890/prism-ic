"""Materialize a one-file candidate in Git's object store. Never move HEAD, stage or check out data."""
from dataclasses import dataclass

from prism_core.canonical import commit_sha, hex_digest
from .git_snapshot import Source, read_tree, git


def replace_tree(root, revision, path, data):
    return _file_tree(root, revision, path, data, create=False)


def insert_tree(root, revision, path, data):
    return _file_tree(root, revision, path, data, create=True)


def _file_tree(root, revision, path, data, *, create):
    # Rebuild only the file's ancestor trees. No filters, hooks, alternate index or user Git identity.
    oid = git(root, 'hash-object', '-w', '--stdin', data=data).strip()
    parts = path.split('/')
    for index in reversed(range(len(parts))):
        tree = revision + ':' + '/'.join(parts[:index])
        entries = git(root, 'ls-tree', '-z', tree).split(b'\0')[:-1]
        for i, entry in enumerate(entries):
            meta, key = entry.split(b'\t', 1)
            if key == parts[index].encode():
                if create and index == len(parts) - 1:
                    raise ValueError('request path already exists')
                entries[i] = meta.rsplit(b' ', 1)[0] + b' ' + oid + b'\t' + key
                break
        else:
            if not create or index != len(parts) - 1:
                raise ValueError('candidate must replace an existing file')
            entries.append(b'100644 blob ' + oid + b'\t' + parts[index].encode())
        oid = git(root, 'mktree', '-z', data=b'\0'.join(entries) + b'\0').strip()
    return oid.decode()


def _envelope(tree, parent, binding):
    # Fixed synthetic identity: this is a reproducible trial object, not an authored branch commit.
    identity = 'PRISM Mock trial <trial@example.invalid> 946684800 +0000'
    return (f'tree {tree}\nparent {parent}\nauthor {identity}\ncommitter {identity}\n\n'
            f'Unreferenced Mock proposal; no approval\nSearch binding: {binding}\n').encode()


def isolated_commit(root, parent, path, data, binding):
    raw = _envelope(replace_tree(root, parent, path, data), parent, hex_digest(binding, 'trial binding'))
    return git(root, 'hash-object', '-w', '-t', 'commit', '--stdin', data=raw).decode().strip()


@dataclass(frozen=True)
class Trial:
    source: Source
    head: str
    path: str
    body: bytes

    @property
    def base(self):
        return self.source.base

    def original_file(self, path):
        return self.source.original_file(path)

    def capture(self, allowed, *, fast):
        if tuple(allowed) != (self.path,):
            raise ValueError('candidate write_scope mismatch')
        files = self.source.capture(allowed, fast=False)
        files[self.path] = self.body
        return files

    @classmethod
    def open(cls, source, path, body, binding, *, revision=None):
        root = source.root
        hex_digest(binding, 'trial binding')
        original = source.capture((path,), fast=False)
        if original[path] == body:
            raise ValueError('unchanged candidate')
        if revision is None and git(root, 'rev-parse', '--absolute-git-dir').strip() == git(
                root, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip():
            raise ValueError('trial requires a linked Git Worktree')
        # Recompute from the clean parent, never from a supplied tree. Recreate pruned objects
        # on demand without adding a ref or changing the worktree, index or user identity.
        actual = isolated_commit(root, source.head, path, body, binding)
        if revision is not None and commit_sha(revision) != actual:
            raise ValueError('candidate parent, charter or turn binding mismatch')
        return cls.checked(source, actual, path, body, source.head)

    @classmethod
    def checked(cls, source, revision, path, body, parent):
        root = source.root
        tree = read_tree(root, revision)
        expected = read_tree(root, parent)
        if path not in tree or path not in expected or git(root, 'cat-file', 'blob', tree[path]) != body:
            raise ValueError('candidate design differs from proposal')
        expected[path] = tree[path]
        if tree != expected:
            raise ValueError('candidate violates write_scope')
        return cls(source, revision, path, body)
