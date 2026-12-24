"""Boot the same image with a CONNECT-only NIC; do not register a runner."""
import argparse
import os
from pathlib import Path
import re
import subprocess as sp
import uuid

from assemble import check, sha
from network import connect, egress
from offline import command, FILES, media


def boot(root, image, proxy, log, hashes, *, config=None, chip=None, hg2=False, bank=False):
    files = media(chip=chip is not None, hg2=hg2, bank=bank)
    check(not root.is_relative_to('/mnt') and ',' not in str(root) and os.getuid() != 0, 'use Linux as non-root')
    if chip is not None:
        check(chip == 'preflight' if config is None else re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*:[a-f0-9]{40}:(hg1|work):[a-f0-9]{40}', chip),
              'invalid Stage 0 selector')
    check(all((root/k).is_file() and not (root/k).is_symlink() and sha(root/k) == hashes[k] for k in files),
          'image integrity failure')
    name = 'prism-guest-'+uuid.uuid4().hex
    with log.open('x') as f, egress(proxy, chip=chip is not None) as (network, ip):
        cmd = connect(command(root, image, name, chip=chip is not None, hg2=hg2, bank=bank), network, ip)
        cmd[cmd.index('-append')+1] += ' prism_egress' + (' prism_stage0='+chip if chip else '')
        if config is not None:
            # JIT input is a short-lived opaque pipe from gh, never a command argument, log or host file.
            cmd[2:2] = ['-i', '--ulimit', 'core=0', '--tmpfs=/jit:rw,noexec,nosuid,nodev,size=1m']
            index = cmd.index('qemu-system-x86_64')
            cmd[index:index] = ['bash', '-euc', 'umask 077; head -c 100001 >/jit/data; '
                               'test -s /jit/data; test "$(wc -c </jit/data)" -lt 100000; '
                               'truncate -s 131072 /jit/data; exec "$@"', 'boot']
            cmd += ['-drive', 'file=/jit/data,format=raw,if=virtio,readonly=on']
        try:
            sp.run(cmd, stdin=config if config is not None else sp.DEVNULL, stdout=f, stderr=sp.STDOUT,
                   timeout=900 if config is not None else 120, check=True)
        except (sp.TimeoutExpired, KeyboardInterrupt):
            sp.run(['docker', 'stop', '-t', '2', name], check=False)
            raise
    lines = log.read_text().splitlines()
    check(lines.count('PRISM_GUEST_EXIT=0') == 1 and lines.count('PRISM_EGRESS_OK') == 1,
          'guest or CONNECT/TLS preflight failed')
    check(lines.count('PRISM_LISTENER_EXIT') == int(config is not None), 'unexpected listener status')
    check(all(sha(root/k) == hashes[k] for k in files), 'disk changed during execution')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--image', required=True)
    parser.add_argument('--proxy', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--stage0', action='store_true', help='exclude QA media and probe the checkout endpoint')
    args = parser.parse_args()
    root = args.directory.resolve(strict=True)
    boot(root, args.image, args.proxy, args.output, {k: sha(root/k) for k in (FILES[:-1] if args.stage0 else FILES)},
         chip='preflight' if args.stage0 else None)
    print('Network preflight only: CONNECT allow/deny and GitHub TLS passed. No registration.')
