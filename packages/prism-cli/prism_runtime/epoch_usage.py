"""One external search account per freeze. Sidecars remain monotonic lower bounds."""
from hashlib import sha256
import os
from pathlib import Path
from .pre_hg1_ledger import accounting_home

from .git_snapshot import require_external
from .pre_hg1_ledger import read_cpu_state, write_pre_hg1_cpu_ledger


def ledger(root, explicit, plan):
    configured = os.environ.get('PRISM_EPOCH_LEDGER')
    if not configured or not Path(configured).is_absolute():
        raise ValueError('compute_budget_unverified: configure PRISM_EPOCH_LEDGER outside chip checkout')
    path = Path(configured)
    require_external(Path(root), path)
    expected = plan['design_contract']['distribution'].get('ledger_path_sha256')
    if path.is_symlink() or sha256(os.fsencode(path.resolve())).hexdigest() != expected:
        raise ValueError('compute_budget_unverified: ledger differs from HG1')
    if explicit is not None and path.resolve() != Path(explicit).resolve():
        raise ValueError('alternate Epoch budget ledger')
    return path


def _auth(path):
    return path.with_name(path.name + '.cpu-auth')


def _subject(path, frozen, repo):
    return dict(frozen_commit=frozen, repository_id=repo, phase='search',
                ledger_sha256=sha256(path.read_bytes()).hexdigest())


def accounting_signers(plan):
    """Shared mode is opt-in and frozen. Neither UID ever reads the other UID's key."""
    from prism_core.canonical import hex_digest
    dist = plan['design_contract']['distribution']
    if 'accounting_signers' not in dist:
        return ()
    names = dist['accounting_signers']
    if not isinstance(names, list) or not names or dist['signer_sha256'] in names:
        raise ValueError('use dedicated Epoch accounting public keys')
    return tuple(hex_digest(s, 'accounting signer') for s in names)


def _writer(signers):
    import stat
    key = accounting_home()/'.prism'/'epoch-accounting'
    pub = ' '.join(key.with_suffix('.pub').read_text().split()[:2])
    st = key.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077
            or sha256(pub.encode()).hexdigest() not in signers):
        raise ValueError('unavailable or unregistered Epoch accounting signer')
    return key, pub


_NAMESPACE = 'prism-epoch-accounting-v1'


def _floor(frozen, repo):
    from prism_core.canonical import digest
    return accounting_home()/'.prism'/'epoch-floors'/(digest([repo, frozen]) + '.json')


def _remember(frozen, repo, state):
    # The local guard is separate from the portable accounting files. An older
    # signed bundle cannot replace usage this principal already wrote or saw.
    target = _floor(frozen, repo)
    prior = read_cpu_state(target)
    keys = ('spent_cpu_ms', 'attempts_used')
    current = {k: state.get(k, 0) for k in keys}
    current.update({'work.' + wid: n for wid, n in state.get('attempts_by_work', {}).items()})
    if any(current.get(k, 0) < n for k, n in prior.get('timings', {}).items()):
        raise ValueError('compute_budget_unverified: rolled back Epoch accounting')
    if current != prior.get('timings'):
        write_pre_hg1_cpu_ledger(target, current['spent_cpu_ms'], timings=current)


def _checkpoint(path):
    # Different restore domain from the portable ledger and its lock files.
    # Readers need not have observed the last writer's current generation first.
    name = sha256(os.fsencode(path.resolve())).hexdigest()
    return path.parent.with_name(path.parent.name + '.prism-checkpoints') / name


def _journal(repo, frozen, state, *, append=False, initializing=False):
    """Cross-UID deployments use an administrator-provisioned Linux append-only file.
    A portable bundle and its group-writable checkpoint can otherwise be restored together.
    """
    import fcntl
    import stat
    from array import array
    from prism_core.canonical import canonical, commit_sha
    from .documents import parse_json

    name = f'{int(repo)}-{commit_sha(frozen)}.jsonl'
    path = Path('/var/lib/prism/epoch-usage') / name
    for parent in path.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('unsafe shared accounting journal directory')
    flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDWR | os.O_APPEND if append else os.O_RDONLY)
    with os.fdopen(os.open(path, flags), 'r+b' if append else 'rb') as stream:
        info = os.fstat(stream.fileno())
        attrs = array('l', [0])
        get_flags = 0x80006601 | (attrs.itemsize << 16)  # Linux FS_IOC_GETFLAGS
        fcntl.ioctl(stream.fileno(), get_flags, attrs, True)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o007
                or not attrs[0] & 0x20):  # FS_APPEND_FL
            raise ValueError('shared Epoch journal must be root-owned and append-only')
        fcntl.flock(stream, fcntl.LOCK_EX)
        if initializing:
            if info.st_size:
                raise ValueError('compute_budget_unverified: shared journal already initialized')
            return
        current = dict(cpu=state['spent_cpu_ms'], attempts=state['attempts_used'],
                       works=state['attempts_by_work'])
        last = None
        for line in stream:
            row = parse_json(line)
            if (last and (row['cpu'] < last['cpu'] or row['attempts'] < last['attempts']
                          or any(row['works'].get(k, 0) < n for k,n in last['works'].items()))):
                raise ValueError('non-monotonic shared Epoch journal')
            last = row
        if current == last:
            return
        if not append or (last and (current['cpu'] < last['cpu'] or current['attempts'] < last['attempts']
                           or any(current['works'].get(k, 0) < n for k,n in last['works'].items()))):
            raise ValueError('compute_budget_unverified: rolled back or incomplete shared accounting')
        stream.write(canonical(current) + b'\n')
        stream.flush()
        os.fsync(stream.fileno())


def _private_group(folder, group):
    import stat
    st = folder.lstat()
    if (not stat.S_ISDIR(st.st_mode) or not st.st_mode & stat.S_ISGID
            or st.st_mode & 0o007 or st.st_gid != group):
        raise ValueError('shared accounting requires a private setgid directory')


def inspect(path, frozen, repo, plan):
    from .documents import parse_json
    from .ledger_signing import _verify_bytes
    from prism_core.canonical import canonical
    from prism_core.compute_budget import validate_accounting_document
    signers = accounting_signers(plan)
    auth = _auth(path)
    if not path.is_file() or path.is_symlink() or auth.is_symlink() or not auth.is_file():
        raise ValueError('compute_budget_unverified: missing search ledger or authentication')
    if signers:
        signed = auth.read_bytes()
        head = _checkpoint(path)
        _private_group(head.parent, path.parent.stat().st_gid)
        if head.is_symlink() or not head.is_file() or head.read_bytes() != signed:
            raise ValueError('compute_budget_unverified: rolled back or missing shared checkpoint')
        envelope = parse_json(signed)
        pub, record = envelope['public_key'], envelope['record']
        if sha256(pub.encode()).hexdigest() not in signers:
            raise ValueError('unrecognized accounting signer')
        _verify_bytes(pub, canonical(record), envelope['signature'], namespace=_NAMESPACE)
    else:
        record = read_cpu_state(auth)
    state, _ = validate_accounting_document(parse_json(path.read_bytes()), epoch=1)
    if (record.get('timings') != _subject(path, frozen, repo)
            or record.get('spent_cpu_ms') != state['spent_cpu_ms']):
        raise ValueError('compute_budget_unverified: unauthenticated search ledger')
    if signers and 'repository_id' in plan['design_contract']['distribution']:
        _journal(repo, frozen, state)
    _remember(frozen, repo, state)
    return record


def bind(accountant, path, frozen, repo, plan, *, initial=False):
    if not initial or path.exists() or _auth(path).exists() or _floor(frozen, repo).exists():
        state = inspect(path, frozen, repo, plan)
        if state['spent_cpu_ms'] > accountant.state['spent_cpu_ms']:
            raise ValueError('compute_budget_unverified: stale Epoch usage')
    signers = accounting_signers(plan)
    if signers and not (accountant.status_only or accountant.final_meter):
        group = path.parent.stat().st_gid
        _private_group(path.parent, group)
        _writer(signers)
        if initial and not path.exists() and 'repository_id' in plan['design_contract']['distribution']:
            _journal(repo, frozen, accountant.state, append=True, initializing=True)
        if initial:
            head = _checkpoint(path)
            if not head.parent.exists():
                head.parent.mkdir(mode=0o700)
                os.chown(head.parent, -1, group)
                head.parent.chmod(0o2770)
            _private_group(head.parent, group)
            if not path.exists() and (head.exists() or head.is_symlink()):
                raise ValueError('compute_budget_unverified: missing search ledger for checkpoint')
    accountant.shared_journal = bool(signers and 'repository_id' in plan['design_contract']['distribution'])
    accountant.epoch_binding = (path, frozen, repo, signers)


def seal(accountant):
    if not hasattr(accountant, 'epoch_binding'):
        return
    path, frozen, repo, signers = accountant.epoch_binding
    total = accountant.state['spent_cpu_ms']
    scope = _subject(path, frozen, repo)
    _remember(frozen, repo, accountant.state)
    if not signers:
        write_pre_hg1_cpu_ledger(_auth(path), total, timings=scope)
        return
    from tempfile import NamedTemporaryFile
    from prism_core.canonical import canonical
    from .ledger_signing import _sign_bytes, _verify_bytes
    key, pub = _writer(signers)
    record = dict(spent_cpu_ms=total, timings=scope)
    signature = _sign_bytes(key, canonical(record), namespace=_NAMESPACE)
    _verify_bytes(pub, canonical(record), signature, namespace=_NAMESPACE)
    envelope = canonical(dict(public_key=pub, record=record, signature=signature))
    # A partial update cannot be consumed as a settled charge.
    for dest in (_checkpoint(path), _auth(path)):
        with NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(envelope)
            os.fchmod(stream.fileno(), 0o640)
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(dest)
    path.chmod(0o640, follow_symlinks=False)
    if accountant.shared_journal:
        _journal(repo, frozen, accountant.state, append=True)
