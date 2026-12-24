"""Build sealed disks for isolated SKY130A runner qualification. Run from a trusted checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import tempfile
import tomllib

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
# This checkout is the operator's reviewed Runbook, never the caller's chip tree.
BOOK = (REPO/'BOOTSTRAP.md').read_text(encoding='utf-8')
ENGINE, = re.findall(r'^export PRISM_ENGINE_SHA=([0-9a-f]{40})$', BOOK, re.M)
CI, = re.findall(r'^export PRISM_CI_SHA=([0-9a-f]{40})$', BOOK, re.M)
RUNNER = '54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f'
CLI = 'packages/prism-cli'


def git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_GRAFT_FILE'] = os.devnull
    return env


def git(root, *args):
    return sp.check_output(['git', '--no-replace-objects', '-C', root, *args], env=git_env())


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def check(ok, why):
    if not ok:
        raise ValueError(why)


def squash(source, dest, *, stream=None, quiet=False):
    check(not dest.exists(), 'refusing to overwrite disk')
    args = ['mksquashfs', source, dest, '-processors', '4', '-noappend', '-no-progress', '-all-root',
            '-no-xattrs', '-exit-on-error', '-comp', 'zstd', '-Xcompression-level', '1']
    if stream is not None:
        args.append('-tar')
    sp.run(args, stdin=stream, check=True, stdout=sp.DEVNULL if quiet else None)
    if not quiet:
        print(dest.name, sha(dest), flush=True)


def system(dest, image, undine):
    check(re.fullmatch(r'sha256:[0-9a-f]{64}', image), 'expected immutable local image ID')
    # Absolute prefixes in the locked pixi tools resolve inside the VM only.
    check(re.fullmatch(r'/home/[a-z_][a-z0-9_-]*/undine-dev/undine-eda', str(undine)) and
          not str(undine).startswith('/home/runner/'), 'unsupported pixi prefix')
    check(not (dest/'kernel').exists() and not (dest/'root.sqfs').exists(), 'refusing to overwrite system disks')
    setup = '''set -euo pipefail
        mkdir -p /opt/prism /qualification /home/runner /usr/local/lib "$(dirname "$1")"
        ln -s /opt/prism/undine "$1"
        echo 'runner:x:1100:1100:CI:/home/runner:/bin/bash' >>/etc/passwd
        echo 'runner:x:1100:' >>/etc/group
        git config --system safe.directory /opt/prism/undine
        chmod 755 /sbin/prism-init /usr/local/lib/prism-check /usr/local/lib/prism-network /usr/local/lib/prism-start.sh
        ln /usr/local/lib/prism-start.sh /usr/local/lib/prism-complete.sh
        (cd /usr/share/xschem/xschem_library/devices && sha256sum --check --strict - <<'PINS'
47c0e324f10940ccc8a03d70bb924f22f29639268e728fe6d353f255e7578fb8  capa.sym
212a3c296804ccbc7907253693f1db7fd1c9427945a23b3c44166e0456ee29c8  res.sym
cee341b41b4fa5cfbbd4bba8645d4b54b23147ca1400a5c082a8a93742744a78  lab_pin.sym
c824815cd0f2a4dbc034c9487aa6e05514b35f8ff29b524c4fdf84d825b2df50  code_shown.sym
PINS
        )
        cp -L /boot/vmlinuz /kernel
        chmod 644 /kernel
        apt-get clean
        rm -rf /var/lib/apt/lists/* /boot/* /var/log/*
    '''
    cid = sp.check_output(['docker', 'create', '--network', 'none', '--security-opt', 'no-new-privileges',
                           image, 'bash', '-c', setup, 'prep', undine], text=True).strip()
    try:
        for name, path in [('guest-init', '/usr/sbin/prism-init'), ('guest-check', '/usr/local/lib/prism-check'),
                           ('guest-network', '/usr/local/lib/prism-network'),
                           ('guest-hook', '/usr/local/lib/prism-start.sh')]:
            sp.run(['docker', 'cp', HERE/name, f'{cid}:{path}'], check=True)
        sp.run(['docker', 'start', '-a', cid], check=True)
        check(sp.check_output(['docker', 'inspect', '-f', '{{.State.ExitCode}}', cid]).strip() == b'0', 'prep failed')
        sp.run(['docker', 'cp', cid+':/kernel', dest/'kernel'], check=True)
        with sp.Popen(['docker', 'export', cid], stdout=sp.PIPE) as export:
            squash('-', dest/'root.sqfs', stream=export.stdout)
        check(export.returncode == 0, 'guest export failed')
    finally:
        sp.run(['docker', 'rm', cid], check=True)


def tools(dest, downloads, undine, pdk):
    lock = json.loads(git(REPO, 'show', f'{ENGINE}:{CLI}/adapters/undine/fixtures/dac/undine.lock'))
    spec = tomllib.loads(git(REPO, 'show', f'{ENGINE}:{CLI}/uv.lock').decode())
    wheel, = [w for dep in spec['package'] if dep['name'] == 'pyyaml' for w in dep['wheels']
              if 'cp312-cp312-manylinux' in w['url'] and 'x86_64' in w['url']]
    name = wheel['url'].split('/')[-1]
    check('sha256:'+sha(downloads/name) == wheel['hash'] and sha(downloads/'runner.tar.gz') == RUNNER,
          'wrong wheel or Actions runner')
    check(git(undine, 'rev-parse', 'HEAD').decode().strip() == lock['undine_commit'] and
          not git(undine, 'status', '--porcelain'), 'expected the clean pinned Undine checkout')
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        root = Path(temp)
        (root/'wheels').mkdir()
        shutil.copyfile(downloads/name, root/'wheels'/name)
        shutil.copyfile(downloads/'runner.tar.gz', root/'runner.tar.gz')
        # Never copy .git/config, a home directory, user projects, or the whole package manager cache.
        src = root/'undine'
        sp.run(['git', 'clone', '--quiet', '--template=', '--no-checkout', '--no-local', '--depth=1', '--no-tags',
                undine, src], check=True, env=git_env())
        git(src, 'remote', 'remove', 'origin')
        git(src, 'checkout', '--detach', '--quiet', lock['undine_commit'])
        shutil.copyfile(undine/'server/undine/_core.abi3.so', src/'server/undine/_core.abi3.so')
        prefix = Path('.pixi/envs/default')
        pixi = undine/prefix
        check(sha(pixi/'bin/ngspice') == lock['tools_sha256']['ngspice'], 'unexpected ngspice')
        items = ['lib/python3.12', 'lib/netgen', 'lib/magic', 'lib/ngspice', 'lib/tcl8.6', 'lib/tk8.6',
                 'lib/tcl8', 'share/ngspice', 'share/xschem']
        items += ['bin/'+exe for exe in 'python python3.12 magic netgen ngspice xschem tclsh tclsh8.6 wish wish8.6'.split()]
        items += [str(p.relative_to(pixi)) for p in (pixi/'lib').glob('*.so*') if p.is_file()]
        for key in items:
            a, b = pixi/key, src/prefix/key
            b.parent.mkdir(parents=True, exist_ok=True)
            if a.is_dir():
                shutil.copytree(a, b, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            else:
                shutil.copy2(a, b, follow_symlinks=False)
        rel = Path('ciel/sky130/versions')/lock['pdk_pin']['commit']/'sky130A'
        shutil.copytree(pdk/rel, root/'pdk'/rel, symlinks=True)
        for path in root.rglob('*'):
            if path.is_symlink():
                check(not path.readlink().is_absolute() and path.resolve().is_relative_to(root), 'external link')
            else:
                check(path.is_dir() or path.is_file(), 'unexpected special file')
                path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
        root.chmod(0o755)
        squash(root, dest/'eda.sqfs')


def qualification(dest, chip, expected):
    check(re.fullmatch(r'[a-f0-9]{40}', expected) and git(chip, 'rev-parse', 'HEAD').decode().strip() == expected,
          'expected independently pinned test merge')
    check(not git(chip, 'status', '--porcelain'), 'dirty qualification checkout')
    parents = git(chip, 'rev-list', '--parents', '-1', expected).split()
    check(len(parents) == 3, 'expected a qualification test merge')
    scope = git(chip, 'diff', '--name-only', parents[1], expected)
    counts = {b'governance/hg1-001.json\n': 3, b'workspace/cells/W_dac/design.json\n': 5}
    check(counts.get(scope) == len(git(chip, 'rev-list', expected).split()),
          'expected a disposable HG1 or Work qualification fixture')
    request = json.loads(git(chip, 'show', expected+':governance/hg1-001.json'))
    check(request['engine_sha'] == ENGINE and request['ci_sha'] == CI and request['recipe'] == 'dac4-tran/v1',
          'wrong pins or recipe')
    workflow = yaml.safe_load(git(REPO, 'show', CI+':.github/workflows/prism-gate.yml'))
    steps = workflow['jobs']['prism-gate']['steps']
    check(steps[-1]['env']['PRISM_ENGINE_SHA'] == ENGINE, 'wrong verifier')
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        folder = Path(temp)
        folder.chmod(0o755)
        (folder/'engine').mkdir()
        with sp.Popen(['git', '--no-replace-objects', '-C', REPO, 'archive', ENGINE, CLI],
                      env=git_env(), stdout=sp.PIPE) as archive:
            sp.run(['tar', 'xf', '-', '-C', folder/'engine'], stdin=archive.stdout, check=True)
        check(archive.returncode == 0, 'archive failed')
        git(chip, 'bundle', 'create', folder/'chip.bundle', 'HEAD')
        (folder/'engine-sha').write_text(ENGINE+'\n')
        (folder/'install').write_text(steps[2]['run'].replace('${{ runner.environment }}', 'self-hosted'))
        (folder/'verify').write_text(steps[-1]['run'])
        receipt = workflow['jobs']['receipt']['steps'][0]['run']
        (folder/'receipt').write_text(receipt.replace("${{ inputs.mode == 'undine' }}", 'true'))
        for p in folder.rglob('*'):
            check(not p.is_symlink(), 'unexpected fixture link')
            p.chmod(0o755 if p.is_dir() else 0o644)
        squash(folder, dest/'qualification.sqfs')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--system-image')
    parser.add_argument('--undine', type=Path, required=True)
    parser.add_argument('--downloads', type=Path)
    parser.add_argument('--pdk', type=Path)
    parser.add_argument('--chip', type=Path)
    parser.add_argument('--merge')
    opts = parser.parse_args()
    dest = opts.directory.resolve(strict=True)
    check(not dest.is_relative_to(REPO) and not dest.is_relative_to('/mnt') and os.getuid() != 0,
          'use an external Linux directory as an unprivileged operator')
    if opts.system_image:
        system(dest, opts.system_image, opts.undine.resolve(strict=True))
    if opts.downloads:
        tools(dest, opts.downloads, opts.undine.resolve(strict=True), opts.pdk)
    if opts.chip:
        qualification(dest, opts.chip, opts.merge)
