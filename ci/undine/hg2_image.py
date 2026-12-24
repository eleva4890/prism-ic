"""Build the two HG2-only disks from a qualified guest and the reviewed offline wheel set."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile

from assemble import CLI, ENGINE, HERE, REPO, check, git, sha, squash
from prism_core import dac_submission
from prism_runtime import release, tt_assets, tt_density

GUEST = '/opt/prism/hg2'


def system(source, dest, *, bank=False):
    app = "bank" if bank else "hg2"
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        root = Path(tmp)/'guest'
        # Restore the original file modes inside the private temporary directory.
        # A restrictive operator umask must not remove the runner's read/execute bits.
        sp.run(['unsquashfs', '-processors', '4', '-no-progress', '-no-xattrs', '-d', root, source], check=True, umask=0)
        lib = root/'usr/local/lib'
        for name, target in (('guest-init', root/'usr/sbin/prism-init'),
                             ('guest-network', lib/'prism-network'), ('guest-'+app, lib/('prism-'+app)),
                             (app+'_guest.py', lib/(app+'_guest.py'))):
            check(target.resolve().is_relative_to(root) and not target.is_symlink(), 'unexpected base guest layout')
            shutil.copyfile(HERE/name, target)
            target.chmod(0o755)
        for name in (app+'-start.sh', app+'-complete.sh'):
            (lib/name).hardlink_to(lib/('prism-'+app))
        if bank:
            squash(root, dest/'root.sqfs')
            return
        config = root/'etc/gitconfig'
        check(config.read_text().strip().split() == ['[safe]', 'directory', '=', '/opt/prism/undine'],
              'unexpected guest Git configuration')
        with config.open('a') as f:
            f.write('\tdirectory = '+GUEST+'/engine\n')
        squash(root, dest/'root.sqfs')


def checkout(target):
    # Include only the selected commit, its tree and blobs. Never copy a local .git directory.
    git(target.parent, 'init', '--quiet', '--template=', target)
    tree = git(REPO, 'rev-parse', ENGINE+'^{tree}')
    objects = git(REPO, 'ls-tree', '-rt', '--format=%(objectname)', ENGINE)
    pack = sp.check_output(['git', '--no-replace-objects', '-C', REPO, 'pack-objects', '--stdout'],
                           input=ENGINE.encode()+b'\n'+tree+objects)
    sp.run(['git', '-C', target, 'index-pack', '--stdin'], input=pack, check=True)
    (target/'.git/shallow').write_text(ENGINE+'\n')
    git(target, 'remote', 'add', 'origin', 'https://github.com/eleva4890/prism.git')
    git(target, 'checkout', '--detach', '--quiet', ENGINE)
    git(target, 'fsck', '--no-dangling', '--strict')


def install(root, assets, pyyaml, wheel):
    products = []
    for line in (HERE/'hg2-wheels.sha256').read_text().splitlines():
        pin, key = line.split('  ')
        check(sha(assets/key) == pin, 'different offline dependency')
        products.append(assets/key)
    lock = git(REPO, 'show', ENGINE+':'+CLI+'/uv.lock')
    check(release._ci_requirement(lock).endswith(b'--hash=sha256:'+sha(pyyaml).encode()), 'wrong PyYAML wheel')
    venv = root/'venv'
    sp.run(['/usr/bin/python3.12', '-IB', '-m', 'venv', '--without-pip', venv], check=True)
    python = venv/'bin/python'
    sp.run(['uv', '--offline', 'pip', 'install', '--no-index', '--no-deps', '--link-mode=copy', '--python', python,
            wheel, pyyaml, *products], check=True)
    sp.run([python, '-IB', '-c',
            'from prism_runtime import release; from pathlib import Path; import sys; '
            'engine=Path(sys.argv[1]); release.identity(engine.parent/"input",engine,sys.argv[2]); '
            'release.locked(engine,sys.argv[2])', root/'engine', ENGINE], check=True)
    # Only one installed console script is used by the measurement. Give it its fixed guest path.
    tool = venv/'bin/yowasp-yosys'
    header, body = tool.read_bytes().split(b'\n', 1)
    check(header == b'#!'+os.fsencode(python), 'unexpected Yosys launcher')
    tool.write_bytes(b'#!'+GUEST.encode()+b'/venv/bin/python\n'+body)


def application(dest, assets, pyyaml, wheel):
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        disk = Path(tmp)
        root = disk/'hg2'
        for path in (disk/'undine', disk/'pdk', root/'input'):
            path.mkdir(parents=True)
        checkout(root/'engine')
        install(root, assets, pyyaml, wheel)
        converter = assets/'klayout_0.30.12-1_ubuntu24.04_amd64.deb'
        check(sha(converter) == dac_submission.CONVERTER_SHA256, 'wrong KLayout distribution')
        shutil.copyfile(converter, root/'klayout.deb')
        tt_assets.stage(root/'tt', tt_assets.pinned_files(assets/'tt', dac_submission.TOOLS))
        pdk = assets/'pdk26e/extracted'
        files = tt_assets.pinned_files(pdk, dac_submission.ACTION_PDK)
        deck = 'sky130A/'+tt_density.DECK
        check(sha(pdk/deck) == '4e4a63809f597bdf9bbf69901fe0df1e8edaf67ad39d659637db7c953e0289b6',
              'wrong density deck')
        files[deck] = (pdk/deck).read_bytes()
        tt_assets.stage(root/'pdk', files)
        for path in (disk, *disk.rglob('*')):
            if path.is_symlink():
                check(path.resolve() == Path('/usr/bin/python3.12') or path.resolve().is_relative_to(disk),
                      'unexpected application link')
            else:
                check(path.is_file() or path.is_dir(), 'unexpected file type')
                path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
        squash(disk, dest/'hg2.sqfs')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('directory', 'assets', 'pyyaml', 'wheel', 'system'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--system-sha256', required=True)
    args = parser.parse_args()
    output = args.directory.resolve(strict=True)
    check(os.getuid() != 0 and not output.is_relative_to('/mnt') and sha(args.system) == args.system_sha256,
          'expected a verified base on a Linux build host')
    system(args.system, output)
    application(output, args.assets.resolve(strict=True), args.pyyaml, args.wheel)
