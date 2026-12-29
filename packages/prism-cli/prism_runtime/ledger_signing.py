"""Detached SSH signatures. Distinct namespaces for oracle approvals and CPU accounting."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

AMENDMENT_NAMESPACE = 'prism-oracle-amendment-v1'
AMENDMENT_PRINCIPAL = 'prism-owner-oracle-amendment'


def _sign_bytes(key_path: Path, data: bytes, *, namespace=AMENDMENT_NAMESPACE) -> str:
    with TemporaryDirectory(prefix='prism-amend-sign-') as td:
        msg = Path(td) / 'amend.json'
        msg.write_bytes(data)
        subprocess.run(
            ['ssh-keygen', '-q', '-Y', 'sign', '-f', str(key_path), '-n', namespace, str(msg)],
            check=True,
            capture_output=True,
        )
        return Path(f'{msg}.sig').read_text(encoding='utf-8')


def _verify_bytes(pub_key: str, data: bytes, sig: str, *, namespace=AMENDMENT_NAMESPACE) -> None:
    with TemporaryDirectory(prefix='prism-amend-verify-') as td:
        allowed = Path(td) / 'allowed_signers'
        sig_f = Path(td) / 'amend.sig'
        allowed.write_text(f'{AMENDMENT_PRINCIPAL} {pub_key}\n', encoding='utf-8')
        sig_f.write_text(sig, encoding='utf-8')
        proc = subprocess.run(
            [
                'ssh-keygen', '-Y', 'verify',
                '-f', str(allowed),
                '-I', AMENDMENT_PRINCIPAL,
                '-n', namespace,
                '-s', str(sig_f),
            ],
            input=data,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise ValueError('oracle amendment owner signature verification failed')
