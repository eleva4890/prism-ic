"""Build an operator-reviewed, single-decision verifier from immutable Git objects."""
from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from zipfile import ZipFile, ZipInfo

CLI = 'packages/prism-cli/prism_runtime/'
HERE = 'tools/hg1_postmerge/'
PATHS = ('root', 'engine', 'home', 'venv', 'undine', 'pdk')
SOURCES = {'__main__.py': HERE+'entry.py', 'prism_hg1_postmerge/approval.py': CLI+'approval.py',
           'prism_hg1_postmerge/observe.py': CLI+'observe.py'}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate policy key')
    return result


def validate(config, revision):
    if set(config) != {'target', 'user', *PATHS} or not re.fullmatch('[a-z][a-z0-9_-]*', config['user']):
        raise ValueError('expected fixed account and paths')
    for key in PATHS:
        value = config[key]
        if (not re.fullmatch('/[A-Za-z0-9_./-]+', value) or value.startswith('//')
                or str(PurePosixPath(value)) != value or '..' in PurePosixPath(value).parts):
            raise ValueError('expected normalized absolute path')
    root = PurePosixPath(config['root'])
    for key in ('engine', 'venv', 'undine', 'pdk'):
        other = PurePosixPath(config[key])
        if other.is_relative_to(root) or root.is_relative_to(other):
            raise ValueError('tool and chip paths overlap')
    target = config['target']
    ids = ('repo_id', 'pr', 'sequence', 'run_id', 'attempt')
    refs = ('engine_sha', 'ci_sha', 'merged_sha')
    hashes = ('subject_sha256', 'decision_sha256')
    if (set(target) != {'repo', *ids, *refs, *hashes}
            or target['repo'] != 'eleva4890/prism-stage0-dac4'
            or any(type(target[k]) is not int or not 0 < target[k] < 2**53 for k in ids)):
        raise ValueError('expected one Stage 0 decision')
    commits = [revision, *(target[k] for k in refs)]
    for value, length in [(v, 40) for v in commits] + [(target[k], 64) for k in hashes]:
        if not re.fullmatch('[a-f0-9]{%d}' % length, value) or not int(value, 16):
            raise ValueError('expected full nonzero pin')
    if len(set(commits)) != len(commits):
        raise ValueError('expected distinct pins')


def build(repo, revision, config, out):
    validate(config, revision)
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}

    def blob(path):
        args = ['git', '--no-replace-objects', 'cat-file', 'blob', revision+':'+path]
        return subprocess.check_output(args, cwd=repo, env=env, timeout=15)

    if subprocess.check_output(['git', '--no-replace-objects', 'cat-file', '-t', revision],
                               cwd=repo, env=env, timeout=15) != b'commit\n':
        raise ValueError('verifier must be a commit')
    if blob(HERE+'build.py') != Path(__file__).read_bytes():
        raise ValueError('builder differs from requested revision')
    # No working-tree source, user modules, dependency resolution, or zip timestamps.
    stream = BytesIO()
    pin = json.dumps(dict(config, verifier_sha=revision), sort_keys=True, separators=(',', ':')).encode()
    files = {name: blob(path) for name, path in SOURCES.items()}
    files['prism_hg1_postmerge/__init__.py'] = b''
    files['pin.json'] = pin
    with ZipFile(stream, 'w') as archive:
        for name, content in files.items():
            member = ZipInfo(name)
            member.create_system = 3  # Identical zip metadata on Windows and Linux.
            member.external_attr = 0o100400 << 16
            archive.writestr(member, content)
    data = stream.getvalue()
    checksum = sha256(data).hexdigest()
    script = blob(HERE+'run.sh.in').decode().replace('@SHA256@', checksum)
    for key in PATHS:
        script = script.replace('@'+key.upper()+'@', config[key])
    out.mkdir(mode=0o700, exist_ok=False)
    (out/'verifier.pyz').write_bytes(data)
    (out/'run').write_bytes(script.encode())
    (out/'run').chmod(0o500)
    (out/'verifier.pyz').chmod(0o400)
    return {'verifier_sha': revision, 'archive_sha256': checksum, 'launcher_sha256': sha256(script.encode()).hexdigest()}


if __name__ == '__main__':
    parser = ArgumentParser(allow_abbrev=False)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--scope', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    policy = json.loads(args.scope.read_bytes(), object_pairs_hook=unique)
    print(json.dumps(build(args.repo, args.revision, policy, args.out), sort_keys=True))
