"""Assemble fresh bank-only guest media. No credentials, source repository or HG2 disk."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess as sp
from tempfile import TemporaryDirectory

from assemble import CLI, REPO, check, git, sha, squash
from hg2_image import system
from prism_core.canonical import canonical
from prism_runtime import release

ENGINE = '3b75940ad4ca3f99fcf91124f3d0c9adc4f10d45'
CI = '2249f1055631df0e8b4d86ecfc9ba564fa63802f'
BASE = {'kernel': '83c9ad01c3198d234cdf451e416bb10f969c369b04855be1b5bcf9133b0c13cd',
        'root.sqfs': '11e49433a7c9d198dd77964344629b8844530aff74e2996a4dbd787dd43ee00b',
        'eda.sqfs': '30c01469a633ff9b99be665e322617bfe0a84ba56b249b2f4b1097e20a509178'}
QEMU = 'sha256:c8be86822281e56489b6c98a4b6941ebfac1cd2176360acbd45b35cf51f1b5db'
PROXY = 'sha256:40af1b887d0190d6cae65396b0cfccfcba7dcb96529bf676872460f803b8803c'


def application(dest, wheel, pyyaml):
    lock = git(REPO, 'show', ENGINE+':'+CLI+'/uv.lock')
    check(release._ci_requirement(lock).endswith(b'--hash=sha256:'+sha(pyyaml).encode()), 'wrong PyYAML wheel')
    with TemporaryDirectory(dir=dest) as tmp:
        disk = Path(tmp)
        app = disk/'bank'
        for path in (disk/'undine', disk/'pdk', app/'input'):
            path.mkdir(parents=True)
        (app/'engine.sha').write_text(ENGINE+'\n')
        venv = app/'venv'
        python = venv/'bin/python'
        sp.run(['/usr/bin/python3.12', '-IB', '-m', 'venv', '--without-pip', venv], check=True)
        sp.run(['uv', '--offline', 'pip', 'install', '--no-index', '--no-deps', '--link-mode=copy',
                '--python', python, wheel, pyyaml], check=True)
        sp.run([python, '-IB', '-c',
                'from prism_runtime import release; from pathlib import Path; import sys; '
                'engine=Path(sys.argv[1]); release.identity(Path(sys.argv[2]),engine,sys.argv[3]); '
                'release.locked(engine,sys.argv[3])', REPO, app/'input', ENGINE], check=True)
        for p in (disk, *disk.rglob('*')):
            if p.is_symlink():
                check(p.resolve() == Path('/usr/bin/python3.12') or p.resolve().is_relative_to(disk),
                      'unexpected application link')
            else:
                check(p.is_file() or p.is_dir(), 'unexpected application file')
                p.chmod(0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
        squash(disk, dest/'bank.sqfs')


def build(base, dest, wheel, pyyaml):
    check(os.getuid() != 0 and not dest.resolve().is_relative_to('/mnt'), 'use private Linux storage as non-root')
    dest.mkdir(mode=0o700)
    for name, pin in BASE.items():
        source = base/name
        check(not source.is_symlink() and sha(source) == pin, 'wrong base media')
        if name == 'root.sqfs':
            system(source, dest, bank=True)
        else:
            shutil.copyfile(source, dest/name)
            check(sha(dest/name) == pin, 'base disk changed during copy')
        check(sha(source) == pin, 'base disk changed')
    application(dest, wheel, pyyaml)
    files = {k: sha(dest/k) for k in (*BASE, 'bank.sqfs')}
    doc = {'engine_sha': ENGINE, 'ci_sha': CI, 'images': files, 'qemu': QEMU, 'proxy': PROXY}
    path = dest/'profile.json'
    with path.open('xb') as f:
        f.write(canonical(doc))
    print('bank profile SHA-256', sha(path))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('base', 'dest', 'wheel', 'pyyaml'):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    build(args.base, args.dest, args.wheel, args.pyyaml)
