"""Materialize a one-file candidate in Git's object store. Never move HEAD, stage or check out data."""
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from prism_core.schemas import validate_structured_output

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


def _build_mktree(root, node: dict) -> bytes:
    """Recursively build nested Git tree objects from a {name: blob_oid_bytes | subtree_dict} map."""
    entries: list[bytes] = []
    for name in sorted(node.keys()):
        val = node[name]
        if isinstance(val, dict):
            sub_oid = _build_mktree(root, val)
            entries.append(b'040000 tree ' + sub_oid + b'\t' + name.encode('utf-8'))
        else:
            oid_bytes = val if isinstance(val, bytes) else str(val).encode('ascii')
            entries.append(b'100644 blob ' + oid_bytes + b'\t' + name.encode('utf-8'))
    return git(root, 'mktree', '-z', data=b'\0'.join(entries) + b'\0').strip()


def materialize_patch_commit(root, parent, file_updates: dict[str, bytes], work_id: str, patch_sha256: str) -> str:
    """Materialize a multi-file chip Work patch as an unreferenced Git commit without touching HEAD or worktree."""
    parent_sha = commit_sha(parent)
    pin = hex_digest(patch_sha256, 'patch_sha256')
    if not file_updates:
        raise ValueError('work_design_patch contains no files')
    parent_tree = read_tree(root, parent_sha)
    merged = dict(parent_tree)
    for rel, raw_bytes in sorted(file_updates.items()):
        parts = rel.split('/')
        if (
            not isinstance(rel, str)
            or not rel
            or rel.startswith('/')
            or '..' in parts
            or '.' in parts
            or '' in parts
            or '\x00' in rel
        ):
            raise ValueError(f'unsafe patch path: {rel!r}')
        oid = git(root, 'hash-object', '-w', '--stdin', data=raw_bytes).strip()
        merged[rel] = oid
    if merged == parent_tree:
        raise ValueError('unchanged work_design_patch: candidate files are identical to parent commit')

    nested: dict = {}
    for rel, oid in sorted(merged.items()):
        cur = nested
        parts = rel.split('/')
        for seg in parts[:-1]:
            nxt = cur.get(seg)
            if nxt is None:
                nxt = {}
                cur[seg] = nxt
            elif not isinstance(nxt, dict):
                raise ValueError(f'file/directory collision in patch tree at {seg!r}')
            cur = nxt
        leaf = parts[-1]
        if isinstance(cur.get(leaf), dict):
            raise ValueError(f'directory/file collision in patch tree at {rel!r}')
        cur[leaf] = oid

    tree_oid = _build_mktree(root, nested).decode('ascii')
    identity = 'PRISM Chip trial <trial@example.invalid> 946684800 +0000'
    raw_commit = (
        f'tree {tree_oid}\n'
        f'parent {parent_sha}\n'
        f'author {identity}\n'
        f'committer {identity}\n\n'
        f'Unreferenced PRISM chip Work proposal; no approval\n'
        f'Work: {work_id}\n'
        f'Patch: {pin}\n'
    ).encode('utf-8')
    new_sha = git(root, 'hash-object', '-w', '-t', 'commit', '--stdin', data=raw_commit).decode('ascii').strip()
    if read_tree(root, new_sha) != merged:
        raise ValueError('materialized patch tree verification mismatch')
    return new_sha


def verify_trial_chain(root, base_commit: str, candidate_commit: str) -> dict:
    """Verify cumulative multi-trial commit ancestry and compute exact apply range + target tree SHA (P1-02)."""
    base_sha = commit_sha(base_commit)
    cand_sha = commit_sha(candidate_commit)
    if base_sha == cand_sha:
        raise ValueError('candidate_commit equals base_commit (no trial commits to apply)')
    mb = git(root, 'merge-base', base_sha, cand_sha).decode('ascii').strip()
    if mb != base_sha:
        raise ValueError(
            f'candidate_commit {cand_sha[:12]} is not a clean descendant of base_commit {base_sha[:12]} '
            '(base drifted or diverged; re-verify candidate against current base)'
        )
    raw_list = git(root, 'rev-list', '--reverse', f'{base_sha}..{cand_sha}').decode('ascii').strip()
    commits = [c.strip() for c in raw_list.splitlines() if c.strip()]
    if not commits:
        raise ValueError('empty trial commit chain')
    tree_sha = git(root, 'rev-parse', f'{cand_sha}^{{tree}}').decode('ascii').strip()
    apply_cmd = (
        f'git cherry-pick {cand_sha}'
        if len(commits) == 1
        else f'git cherry-pick {base_sha}..{cand_sha}'
    )
    return {
        'base_commit': base_sha,
        'candidate_commit': cand_sha,
        'commit_count': len(commits),
        'trial_commits': commits,
        'commit_range': f'{base_sha}..{cand_sha}',
        'winning_tree_sha': tree_sha,
        'apply_hint': apply_cmd,
        'verify_tree_cmd': f'test "$(git rev-parse HEAD^{{tree}})" = "{tree_sha}"',
    }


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


def materialize_optional_patch(
    root: Path | str, parent_commit: str, patch: dict[str, Any] | None, *, plan: dict[str, Any], work_id: str,
) -> tuple[str, str | None]:
    """Validate an optional structured ``work_design_patch`` and materialize an unreferenced Git commit."""
    if patch is None:
        return parent_commit, None
    val = validate_structured_output('work_design_patch', patch, plan=plan, work_id=work_id)
    if not val['valid']:
        first_err = val['errors'][0]['message'] if val['errors'] else 'invalid work_design_patch'
        raise ValueError(f'invalid work_design_patch: {first_err}')
    patch_sha = str(val['payload_sha256'])
    file_updates = {str(entry['path']): str(entry['content']).encode('utf-8') for entry in patch['files']}
    return materialize_patch_commit(root, parent_commit, file_updates, work_id, patch_sha), patch_sha
