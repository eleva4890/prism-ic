"""Read-only preparation checks. Never initialize a ledger, use a signing key or call GitHub."""
import os
import stat
from pathlib import Path

from . import epoch_usage as usage
from .git_snapshot import require_external
from prism_core.design_contract import distribution_anchor as anchor
from hashlib import sha256

JOURNAL_ROOT = Path('/var/lib/prism/epoch-usage')


def _writable(folder):
    if not folder.is_dir() or not os.access(folder, os.W_OK | os.X_OK):
        raise ValueError('directory must be writable and searchable by this UID')


def _journal_root():
    for parent in (JOURNAL_ROOT, *JOURNAL_ROOT.parents):
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise ValueError('journal directory and parents must be root-owned and protected')
    if not os.access(JOURNAL_ROOT, os.X_OK):
        raise ValueError('journal directory not searchable')


def _public_key(root, expected):
    folder = Path(os.environ.get('PRISM_AMENDMENTS_FOLDER', ''))
    if not folder.is_absolute():
        raise ValueError('configure PRISM_AMENDMENTS_FOLDER outside the chip')
    require_external(root, folder)
    pub = folder / 'oracle-amendment-signer.pub'
    if not stat.S_ISREG(pub.lstat().st_mode) or pub.stat().st_size > 4096:
        raise ValueError('expected a regular distribution public key file')
    fields = pub.read_text(encoding='utf-8').split()
    if len(fields) < 2 or fields[0] != 'ssh-ed25519' or sha256(' '.join(fields[:2]).encode()).hexdigest() != expected:
        raise ValueError('distribution public key differs from signer_sha256')
    ledger = folder / 'oracle_amendments.json'
    if not stat.S_ISREG(ledger.lstat().st_mode) or not os.access(ledger, os.R_OK):
        raise ValueError('signed amendment ledger is not readable')


def diagnose_distribution(root, plan, repository=None):
    """Inspect one UID at a time. Only the immutable contract and registered paths are inputs."""
    checks: list[dict[str, str]] = []
    report = {'checks': checks, 'mode': 'unconfigured', 'remote_protection': 'not_checked',
              'can_promote': False, 'can_approve_from_file': False}
    contract = plan.get('design_contract')
    if not isinstance(contract, dict) or 'distribution' not in contract:
        report.update(status='not_configured', next_action='configure design_contract.distribution before HG1 signing')
        return report

    def probe(name, check):
        try:
            result = check()
        except (ValueError, OSError, RuntimeError, TypeError, AttributeError, KeyError, IndexError) as exc:
            detail = str(exc) if type(exc) is ValueError and name != 'GITHUB_REPOSITORY_ID' else type(exc).__name__
            checks.append({'name': name, 'status': 'FAIL', 'detail': detail})
            return None
        checks.append({'name': name, 'status': 'PASS', 'detail': 'local UID'})
        return result

    if repository is None and os.environ.get('GITHUB_REPOSITORY_ID'):
        repository = probe('GITHUB_REPOSITORY_ID', lambda: int(os.environ['GITHUB_REPOSITORY_ID']))
    binding = probe('distribution', lambda: anchor(plan, repository))
    if binding:
        repo, signer = binding
        shared = usage.accounting_signers(plan)
        report.update(repository_id=repo, repository_checked=repository is not None,
                      mode='shared' if shared else 'single_uid',
                      remote_access='private: separate worker credential with repository Contents: read only')
        probe('distribution_public_key', lambda: _public_key(root, signer))
        path = probe('PRISM_EPOCH_LEDGER', lambda: usage.ledger(root, None, plan))
        if path:
            def access():
                if shared:
                    usage._private_group(path.parent, path.parent.stat().st_gid)
                _writable(path.parent)
                for file in (path, usage._auth(path)):
                    if file.is_symlink() or (file.exists() and
                            (not file.is_file() or not os.access(file, os.R_OK))):
                        raise ValueError('inaccessible or unsafe attempt ledger or sidecar')
            probe('attempt_directory', access)
            if shared:
                def checkpoint():
                    folder = usage._checkpoint(path).parent
                    if folder.exists() or folder.is_symlink():
                        usage._private_group(folder, path.parent.stat().st_gid)
                        _writable(folder)
                    else:
                        _writable(folder.parent)
                probe('shared_checkpoint', checkpoint)
        if shared:
            probe('epoch_accounting_key', lambda: usage._writer(shared))
            probe('journal_directory', _journal_root)
            report.update(other_uids='not_checked', append_only_journal='verify_at_initial_distribution',
                          next_action='repeat as each writer; verify the append-only file at initial distribution')
        else:
            report['next_action'] = 'use the same UID for all trial ledger writes'
    if any(c['status'] == 'FAIL' for c in checks):
        report['remediation'] = ('Ask the distribution administrator to check the repository and public key. '
                                 'The designated ledger writer must check the authenticated history and sidecars.')
    report['status'] = 'blocked' if any(c['status'] == 'FAIL' for c in checks) else 'local_checks_passed'
    return report
