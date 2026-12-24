"""Run a disposable, networkless VM, not a registered GitHub Actions job."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import uuid

from assemble import check, sha

FILES = ('kernel', 'root.sqfs', 'eda.sqfs', 'qualification.sqfs')
HG2_FILES = (*FILES[:-1], 'hg2.sqfs', 'input.sqfs')
BANK_FILES = (*FILES[:-1], 'bank.sqfs', 'input.sqfs')


def media(*, chip=False, hg2=False, bank=False):
    check(sum((chip, hg2, bank)) <= 1, 'mutually exclusive guest roles')
    return BANK_FILES if bank else HG2_FILES if hg2 else FILES[:-1] if chip else FILES


def command(root, image, name, *, chip=False, hg2=False, bank=False):
    files = media(chip=chip, hg2=hg2, bank=bank)
    check(re.fullmatch(r'sha256:[0-9a-f]{64}', image), 'immutable local QEMU image ID required')
    kvm = Path('/dev/kvm').lstat()
    check(stat.S_ISCHR(kvm.st_mode) and kvm.st_gid > 0, 'expected a dedicated KVM group')
    cmd = ['docker', 'run', '--pull=never', '--rm', '--name', name, '--network=none', '--read-only',
           '--device=/dev/kvm:/dev/kvm:rw', f'--group-add={kvm.st_gid}', '--log-driver=none',
           '--user=1000:1000', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=64',
           '--memory=6g', '--memory-swap=6g', '--cpus=4', '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=32m']
    for filename in files:
        cmd += ['--mount', f'type=bind,src={root/filename},dst=/vm/{filename},readonly']
    cmd += [image, 'qemu-system-x86_64', '-nodefaults', '-no-user-config', '-machine', 'q35,accel=kvm',
            '-cpu', 'host,-vmx,-svm', '-smp', '3', '-m', '4096', '-display', 'none', '-serial', 'stdio', '-nic', 'none',
            '-no-reboot', '-sandbox', 'on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny',
            '-kernel', '/vm/kernel', '-append', 'console=ttyS0 quiet root=/dev/vda ro rootfstype=squashfs '
            'init=/sbin/prism-init panic=1 random.trust_cpu=on']
    if hg2 or bank:
        cmd[cmd.index('-append')+1] += ' prism_bank' if bank else ' prism_hg2'
    for filename in files[1:]:
        cmd += ['-drive', f'file=/vm/{filename},format=raw,if=virtio,readonly=on']
    return cmd


def verify(log, merge):
    lines = log.splitlines()
    check(lines.count('PRISM_GUEST_EXIT=0') == 1 and lines.count('2.339.1') == 1, 'guest failed or unexpected runner')
    gates = ('prism.undine-hg1-ci/v1', 'prism.undine-work-ci/v1')
    matches = [json.loads(line) for line in lines if line.startswith('{') and any(g in line for g in gates)]
    check(len(matches) == 1, 'expected one machine result')
    result = matches[0]
    if result['schema'] == gates[1]:
        check(result['node'] == 'W_dac' and result['work_result'] == 'Unverified'
              and result['level'] == 'schematic' and result['can_tapeout'] is False, 'unexpected Work authority')
    check(result['schema'] in gates and result['domain'] == 'undine'
          and result['merge_sha'] == merge and result['result'] == 'Pass' and result['failures'] == []
          and all(result[k] is False for k in ('can_checkpoint', 'can_promote', 'can_merge', 'can_freeze',
                                               'review_authenticated')), 'unexpected local result')
    receipts = [line.split('=', 1)[1] for line in lines if line.startswith('PRISM_OFFLINE_RECEIPT=')]
    check(len(receipts) == 1 and re.fullmatch('[0-9a-f]{64}\\.[0-9a-f]{64}', receipts[0]), 'missing local receipt')
    return {'external_ci': False, 'registered': False, 'mode': 'offline', 'gate': result,
            'receipt': receipts[0], 'log_sha256': hashlib.sha256(log.encode()).hexdigest()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--image', required=True)
    parser.add_argument('--merge', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    root = args.directory.resolve(strict=True)
    check(os.getuid() != 0 and ',' not in str(root) and not root.is_relative_to('/mnt'), 'use Linux as non-root')
    check(all((root/k).is_file() and not (root/k).is_symlink() for k in FILES), 'expected four regular images')
    name = 'prism-offline-'+uuid.uuid4().hex
    disks = {k: sha(root/k) for k in FILES}
    with args.output.open('x') as f:
        try:
            sp.run(command(root, args.image, name), stdout=f, stderr=sp.STDOUT, timeout=600, check=True)
        except (sp.TimeoutExpired, KeyboardInterrupt):
            sp.run(['docker', 'stop', '-t', '2', name], check=False)
            raise
    check(all(sha(root/k) == v for k, v in disks.items()), 'disk changed during execution')
    data = verify(args.output.read_bytes().decode(), args.merge)
    print(json.dumps({**data, 'images': disks}, indent=2))
