"""Temporary Squid sidecar; QEMU has no uplink, and its guest has only a restricted CONNECT forward."""
from contextlib import contextmanager
from pathlib import Path
import ipaddress
import re
import subprocess as sp
from tempfile import TemporaryDirectory
import uuid

from assemble import check


@contextmanager
def egress(image, *, chip=False):
    base = Path(__file__).with_name('egress.conf').resolve(strict=True)
    with TemporaryDirectory(prefix='prism-egress-') as temp:
        config = Path(temp)/'egress.conf'
        text = base.read_text()
        if chip:
            # Pinned actions/checkout downloads only. The QA VM does not get this additional route.
            marker = 'acl actions dstdomain -n '
            check(text.count(marker) == 1, 'expected exact CONNECT policy')
            text = text.replace(marker, marker+'codeload.github.com ')
        config.write_text(text)
        config.chmod(0o644)
        with _sidecar(image, config) as link:
            yield link


@contextmanager
def _sidecar(image, config):
    check(re.fullmatch(r'sha256:[0-9a-f]{64}', image), 'immutable local proxy image ID required')
    key = 'prism-qa-'+uuid.uuid4().hex
    private, public = key+'-local', key+'-uplink'
    check(',' not in str(config), 'invalid mount path')
    made = []
    container = None

    def docker(*args):
        return sp.check_output(['docker', *args], text=True, timeout=30).strip()
    try:
        for name, extra in [(private, ['--internal']), (public, [])]:
            docker('network', 'create', *extra, name)
            made.append(name)
        container = docker('create', '--pull=never', '--network', private, '--name', key, '--read-only',
                           '--user=proxy', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=48',
                           '--memory=256m', '--tmpfs=/tmp:rw,noexec,nodev,nosuid,size=8m',
                           '--mount', f'type=bind,src={config},dst=/squid.conf,readonly',
                           image, '/usr/sbin/squid', '-N', '-f', '/squid.conf')
        docker('network', 'connect', public, container)
        docker('start', container)
        address = ipaddress.IPv4Address(docker('inspect', '--format',
            '{{(index .NetworkSettings.Networks "'+private+'").IPAddress}}', container))
        check(address.is_private and docker('network', 'inspect', '--format', '{{.Internal}}', private) == 'true',
              'expected isolated link')
        yield private, address
    finally:
        if container:
            sp.run(['docker', 'rm', '-f', container], check=False, stdout=sp.DEVNULL, timeout=30)
        for name in reversed(made):
            sp.run(['docker', 'network', 'rm', name], check=False, stdout=sp.DEVNULL, timeout=30)


def connect(cmd, network, address):
    cmd = cmd.copy()
    cmd[cmd.index('--network=none')] = '--network='+network
    card = cmd.index('-nic')
    check(address.is_private and not address.is_loopback and not address.is_link_local and
          address not in ipaddress.IPv4Network('10.0.2.0/24'), 'invalid proxy address')
    cmd[card:card+2] = ['-device', 'virtio-net-pci,netdev=egress', '-netdev', 'user,id=egress,ipv6=off']
    cmd[cmd.index('-append')+1] += ' prism_proxy='+str(address)
    return cmd
