"""Read a small, data-only Git worktree without invoking project scripts or filters."""
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import subprocess

from prism_core.canonical import commit_sha


def git(root, *args, data=None, utc=False):
    # Do not let a calling hook's alternate index, repo, or replacement refs
    # silently select different inputs. No checkout, staging or index refresh.
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    # --no-replace-objects does not disable .git/info/grafts for history walks.
    env['GIT_GRAFT_FILE'] = os.devnull
    if utc:
        env['TZ'] = 'UTC'
    proc = subprocess.run(['git', '--no-replace-objects', '-c', 'core.fsmonitor=false', *args],
                          cwd=root, env=env, capture_output=True, timeout=15, input=data,
                          stdin=subprocess.DEVNULL if data is None else None)
    if proc.returncode:
        action = args[0] if args[0] != '-c' else args[2]
        if b'dubious ownership' in proc.stderr:
            raise ValueError(
                'Git snapshot check failed: dubious ownership '
                '(checkout is owned by another UID; mount a worker-owned checkout read-only)'
            )
        raise ValueError(f'Git snapshot check failed: {action} (exit {proc.returncode})')
    return proc.stdout


def head_sha(root):
    return commit_sha(git(root, 'rev-parse', '--verify', 'HEAD').decode().strip())


def commit_parents(root, revision):
    # Inspect the original object. Grafts, shallow boundaries and replacement refs cannot invent parents.
    header = git(root, 'cat-file', 'commit', commit_sha(revision)).partition(b'\n\n')[0]
    return [commit_sha(line[7:].decode()) for line in header.splitlines() if line.startswith(b'parent ')]


def same_child_tree(root, base, head, merge):
    """The proposal has exactly one parent and the test merge kept its whole tree."""
    return commit_parents(root, head) == [base] and read_tree(root, head) == read_tree(root, merge)


def common_dir(root):
    return Path(os.fsdecode(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')[:-1])).resolve(strict=True)


def require_external(root, path):
    """Artifacts are outside every checkout and Git administration area, not just cwd."""
    common = common_dir(root)
    roots = {root.resolve(strict=True), common}
    for entry in git(root, 'worktree', 'list', '--porcelain', '-z').split(b'\0\0'):
        if not entry:
            continue
        line = entry.split(b'\0', 1)[0]
        if not line.startswith(b'worktree /'):
            raise ValueError('cannot establish worktree boundary')
        checkout = Path(os.fsdecode(line[9:])).resolve()
        if (checkout == common and b'bare' not in entry.split(b'\0')
                and Path(os.fsdecode(git(root, 'rev-parse', '--absolute-git-dir')[:-1])).resolve() != common):
            # --separate-git-dir may hide the main checkout from a linked one.
            raise ValueError('cannot establish external main worktree boundary')
        roots.add(checkout)
    # Do not let mkdir(parents=True) create intermediate directories via '..'.
    # Also reject links pointing *out* of the tree: their pathname is not external.
    target = path.absolute()
    resolved = target.resolve()
    if ('..' in target.parts or any(p.is_symlink() for p in (target, *target.parents))
            or any(resolved.is_relative_to(base) for base in roots)
            or (target.is_file() and target.stat().st_nlink != 1)):
        raise ValueError('expected external artifact outside all chip worktrees and shared Git directories')


def read_tree(root, sha):
    entries: dict[str, bytes] = {}
    size = 0
    for line in git(root, 'ls-tree', '-rlz', '--full-tree', sha).split(b'\0')[:-1]:
        meta, path = line.split(b'\t', 1)
        mode, kind, oid, length = meta.split()
        key = path.decode('utf-8')
        if mode != b'100644' or kind != b'blob':
            if mode == b'100755' and kind == b'blob':
                raise ValueError(
                    f'snapshot requires regular non-executable files: {key!r} '
                    f'(git mode 100755; fix with: git update-index --chmod=-x {key} && chmod -x {key}; '
                    f'PRISM invokes verify/*.py via python3 directly without +x)'
                )
            raise ValueError(f'snapshot requires regular non-executable files: {key!r}')
        size += int(length)
        if int(length) > 4 * 1024**2 or size > 16 * 1024**2 or len(entries) >= 256:
            raise ValueError('snapshot exceeds 256 files, 4 MiB per file or 16 MiB total')
        entries[key] = oid
    return entries


def read_blobs(root, oids):
    """Fetch multiple Git blobs in one `git cat-file --batch` call with strict framing checks."""
    unique = list(dict.fromkeys(oids))
    if not unique:
        return {}
    for oid in unique:
        if not isinstance(oid, bytes) or len(oid) != 40 or any(b not in b'0123456789abcdef' for b in oid):
            raise ValueError('invalid git blob object id')
    raw = git(root, 'cat-file', '--batch', data=b'\n'.join(unique) + b'\n')
    blobs: dict[bytes, bytes] = {}
    pos = 0
    total = len(raw)
    for oid in unique:
        nl = raw.find(b'\n', pos)
        if nl < 0:
            raise ValueError('unexpected git cat-file --batch blob header')
        header = raw[pos:nl].split()
        if len(header) != 3 or header[0] != oid or header[1] != b'blob':
            raise ValueError('unexpected git cat-file --batch blob header')
        try:
            size = int(header[2])
        except ValueError as exc:
            raise ValueError('unexpected git cat-file --batch blob header') from exc
        if size < 0 or size > 4 * 1024**2:
            raise ValueError('oversized git blob')
        start = nl + 1
        end = start + size
        if end >= total or raw[end:end + 1] != b'\n':
            raise ValueError('truncated git cat-file --batch blob payload')
        blobs[oid] = raw[start:end]
        pos = end + 1
    if pos != total:
        raise ValueError('trailing bytes in git cat-file --batch output')
    return blobs


def changed_files(before, after):
    return {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}


def index_entries(root):
    entries = {}
    for line in git(root, 'ls-files', '--stage', '-z').split(b'\0')[:-1]:
        meta, path = line.split(b'\t', 1)
        mode, oid, stage = meta.split()
        if mode != b'100644' or stage != b'0':
            raise ValueError('unsupported index mode or unresolved merge')
        entries[path.decode('utf-8')] = oid
    return entries


def _files(root, directory):
    for path in directory.iterdir():
        if directory == root and path.name == '.git':
            continue
        info = path.lstat()
        mode = info.st_mode
        if stat.S_ISDIR(mode):
            yield from _files(root, path)
        elif not stat.S_ISREG(mode) or mode & 0o111 or info.st_nlink != 1:
            raise ValueError(f'unsupported link, executable or special file: {path.name!r}')
        else:
            yield path.relative_to(root).as_posix()


def working_paths(root):
    """All data paths including ignored files, without following links or Git filters."""
    return set(_files(root, root))


@dataclass(frozen=True)
class Source:
    root: Path
    base: str
    head: str
    original: dict

    @classmethod
    def open(cls, root, base):
        root = root.resolve(strict=True)
        commit_sha(base)
        if git(root, 'rev-parse', '--show-prefix').strip() or git(root, 'cat-file', '-t', base) != b'commit\n':
            raise ValueError('expected worktree root and base commit')
        head = head_sha(root)
        git(root, 'merge-base', '--is-ancestor', base, head)
        return cls(root, base, head, read_tree(root, base))

    @classmethod
    def current(cls, root):
        return cls.open(root, head_sha(root))

    def proposal_commit(self, tree, parent, message):
        """Prepare an unreferenced candidate for validation without running chip hooks."""
        for key in ('user.name', 'user.email'):
            if not git(self.root, 'config', '--get', key).strip():
                raise ValueError('Git author not configured')
        return git(self.root, '-c', 'core.hooksPath=/dev/null', 'commit-tree', tree, '-p', commit_sha(parent),
                   data=message, utc=True).decode().strip()

    def create_branch(self, name, head):
        """Create only, atomically checking that the launch HEAD has not moved."""
        git(self.root, 'check-ref-format', 'refs/heads/' + name)
        commit_sha(head)
        commands = f'verify HEAD {self.head}\noption no-deref\ncreate refs/heads/{name} {head}\n'
        git(self.root, '-c', 'core.hooksPath=/dev/null', 'update-ref', '--stdin', data=commands.encode())
        return head

    def create_proposal(self, name, tree, parent, message):
        self.read_head()
        head = self.proposal_commit(tree, parent, message)
        self.read_head()
        return self.create_branch(name, head)

    def changed_paths(self):
        return changed_files(self.original, read_tree(self.root, self.head))

    def original_file(self, path):
        if path not in self.original:
            raise ValueError(f'missing base file: {path}')
        return git(self.root, 'cat-file', 'blob', self.original[path])

    def _check_head(self):
        if head_sha(self.root) != self.head:
            raise ValueError('HEAD changed during verification')

    def read_head(self):
        """Audit only the clean, committed HEAD with an empty write scope."""
        if self.base != self.head:
            raise ValueError('expected base equal to HEAD for a read-only audit')
        return self._capture((), fast=False)

    def capture(self, allowed, *, fast):
        if not allowed or not set(allowed) <= self.original.keys():
            raise ValueError('write_scope must name existing base files')
        return self._capture(allowed, fast=fast)

    def _capture(self, allowed, *, fast):
        """Compare complete path sets, including deletions, both rename ends and ignored files."""
        self._check_head()
        head = read_tree(self.root, self.head)
        index = index_entries(self.root)
        for paths in (head.keys(), index.keys(), working_paths(self.root)):
            mismatch = self.original.keys() ^ paths
            if mismatch:
                raise ValueError(f'write_scope: added, removed or renamed path: {min(mismatch)!r}')
        needed = [oid for key, oid in head.items() if not (fast and key in allowed)]
        blobs = read_blobs(self.root, needed)
        data = {}
        for key, oid in head.items():
            if key not in allowed and oid != self.original[key]:
                raise ValueError(f'write_scope: forbidden committed change: {key!r}')
            editable = fast and key in allowed
            if not editable and index[key] != oid:
                raise ValueError(f'write_scope: staged change: {key!r}')
            with (self.root / key).open('rb') as stream:
                current = stream.read(4 * 1024**2 + 1)
            if len(current) > 4 * 1024**2:
                raise ValueError('oversized working file')
            if editable:
                data[key] = current
            else:
                blob = blobs[oid]
                if current != blob:
                    raise ValueError(f'write_scope: uncommitted change: {key!r}')
                data[key] = blob
        self._check_head()
        return data


class Revision(Source):
    """Immutable internal Git object for replay. Never use in place of checking the live checkout."""

    @classmethod
    def at(cls, root, revision, *, base=None):
        parent = commit_sha(revision if base is None else base)
        for sha in {parent, commit_sha(revision)}:
            if git(root, 'cat-file', '-t', sha) != b'commit\n':
                raise ValueError('expected an immutable commit')
        if parent != revision:
            git(root, 'merge-base', '--is-ancestor', parent, revision)
        return cls(root, parent, revision, read_tree(root, parent))

    def _capture(self, allowed, *, fast):
        tree = self.original if self.head == self.base else read_tree(self.root, self.head)
        if changed_files(self.original, tree) - set(allowed):
            raise ValueError('replayed revision violates write_scope')
        if tree.keys() != self.original.keys():
            raise ValueError('replayed revision changed file set')
        blobs = read_blobs(self.root, tree.values())
        return {k: blobs[oid] for k, oid in tree.items()}
