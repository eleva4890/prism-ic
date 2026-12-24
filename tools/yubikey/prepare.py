"""Stage a non-production YubiKey test on this PC. No global install or device access."""
import atexit
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import tomllib
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / '.artifacts/yubikey'
WHEEL = 'fido2-2.3.0-py3-none-any.whl'
WHEEL_HASH = '5fccd1751dcee50a27c2d437c5469b92eaaabc85611a7b63eb51e605247014ad'
# https://developers.yubico.com/U2F/Attestation_and_Metadata/
CA_FILES = {
    'yubico-fido-ca-1.pem': 'bb479d380ef940c5469e008b12a2f35137b884696963dc845c0ddce37f2f9bbf',
    'yubico-fido-ca-2.pem': 'c3429d7a5d990ec702a1f74e1ab713651c65e5678f05db4162bebcf34e33d0cd',
    'yubico-ca-1.pem': '9271d914d48d05487666703586aea27d9a69ad0c8ddf8c2fc4c8734a04285887',
    'yubico-intermediate.pem': 'ec0172fe38838e3de174aae4e058bb44920be47cebd8d658a0fba1634b82aee1',
}


def fetch(url):
    with urlopen(url, timeout=30) as response:
        return response.read(1024 * 1024)


def stage(path, expected, url):
    data = path.read_bytes() if path.exists() else fetch(url)
    if sha256(data).hexdigest() != expected:
        raise ValueError(f'Unexpected SHA-256 for {path.name}')
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def sdk_path():
    # Re-extract the pinned SDK in a private directory. Do not import a mutable
    # shared installation or its bytecode. fido2.rpid needs a real data file.
    return unpack(HOME / 'wheels' / WHEEL, WHEEL_HASH)


def yaml_wheel():
    lock = tomllib.loads((ROOT/'packages/prism-cli/uv.lock').read_text(encoding='utf-8'))
    package, = (p for p in lock['package'] if p['name'] == 'pyyaml')
    wheel, = (w for w in package['wheels'] if 'cp312-cp312-manylinux' in w['url'] and 'x86_64' in w['url'])
    url = wheel['url']
    if not url.startswith('https://files.pythonhosted.org/packages/') or not url.endswith('.whl'):
        raise ValueError('unexpected PyYAML wheel source')
    return HOME/'wheels'/url.rsplit('/', 1)[1], wheel['hash'].removeprefix('sha256:'), url


def unpack(wheel, expected):
    with wheel.open('rb') as stream:
        if sha256(stream.read()).hexdigest() != expected:
            raise ValueError('unexpected wheel digest')
        temp = TemporaryDirectory(prefix='prism-fido-')
        atexit.register(temp.cleanup)
        with ZipFile(stream) as archive:
            archive.extractall(temp.name)
    return temp.name


def main():
    import argparse
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--hg1', action='store_true', help='stage the isolated M2.5-4 acceptance launcher')
    args = parser.parse_args()
    wheel = HOME / 'wheels' / WHEEL
    url = None
    if not wheel.exists():
        meta = json.loads(fetch('https://pypi.org/pypi/fido2/2.3.0/json'))
        url, = (f['url'] for f in meta['urls'] if f['filename'] == WHEEL
                and f['url'].startswith('https://files.pythonhosted.org/'))
    stage(wheel, WHEEL_HASH, url)
    for name, digest in CA_FILES.items():
        stage(HOME / 'ca' / name, digest, 'https://developers.yubico.com/PKI/' + name)
    if args.hg1:
        stage(*yaml_wheel())
    if sys.platform == 'win32':
        # Tcl cannot resolve the script libraries inside some WindowsApps packages.
        if 'WindowsApps' in Path(sys.base_prefix).parts:
            for folder in ('tcl8.6', 'tk8.6'):
                shutil.copytree(Path(sys.base_prefix) / 'tcl' / folder,
                                HOME / 'tcl' / folder, dirs_exist_ok=True)
        launcher = HOME / ('PRISM-HG1-Acceptance.cmd' if args.hg1 else 'PRISM-YubiKey.cmd')
        entry = 'acceptance_windows.py' if args.hg1 else 'windows.py'
        launcher.write_text(
            '@echo off\nsetlocal\ncd /d "%~dp0..\\.." || exit /b 1\n'
            f'"{sys.executable}" -I -B tools\\yubikey\\{entry} %*\n'
            'set "PRISM_RC=%errorlevel%"\n'
            'if not "%PRISM_RC%"=="0" if "%~1"=="" pause\n'
            'exit /b %PRISM_RC%\n', encoding='mbcs')
        print(launcher)


if __name__ == '__main__':
    main()
