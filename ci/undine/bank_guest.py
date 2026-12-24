"""Read-only input and owner-only dispatch checks inside the isolated buffer-bank VM."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys

from prism_core import bank_ci
from prism_core.attestation import positive_id
from prism_core.canonical import canonical, fields
from prism_runtime.documents import load_json, read_file

BASE = Path('/opt/prism/bank')


def require(ok):
    if not ok:
        raise ValueError('unexpected bank VM input or execution context')


def execute(mode):
    folder = BASE/'input'
    request = load_json(folder/'request.json')
    grant = load_json(folder/'authorization.json')
    fields(grant, ('request_sha256', 'run', 'runner_id', 'attempt'), 'bank assignment')
    pin = bank_ci.subject(request)
    require(grant['request_sha256'] == pin and positive_id(grant['attempt']) == 1)
    run = str(positive_id(grant['run']))
    positive_id(grant['runner_id'])
    require(request['repo_id'] == 1507844533 and (BASE/'engine.sha').read_text().strip() == request['engine_sha'])
    home = Path.home()
    context = dict(GITHUB_ACTIONS='true', GITHUB_REPOSITORY=bank_ci.REPO, GITHUB_REPOSITORY_ID=str(request['repo_id']),
                   GITHUB_SHA=request['head'], GITHUB_RUN_ID=run, GITHUB_RUN_ATTEMPT='1', GITHUB_ACTOR='eleva4890',
                   GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF='refs/heads/main', RUNNER_NAME='prism-bank-'+run)
    if mode == 'offline':
        require('GITHUB_ACTIONS' not in os.environ and not Path('/dev/vde').exists()
                and run == '1' and grant['runner_id'] == 1)
        output = home/'bank-offline'
        output.touch(exist_ok=False)
        env = dict(os.environ, **context, PRISM_ENGINE_SHA=request['engine_sha'], PRISM_REQUEST_SHA256=pin,
                   GITHUB_OUTPUT=str(output), PRISM_UNDINE_ROOT='/opt/prism/undine', PRISM_PDK_ROOT='/opt/prism/pdk')
        subprocess.run([sys.executable, '-IB', '-m', 'prism_runtime.bank_ci'], env=env, check=True)
        print('PRISM_BANK_OFFLINE='+sha256(read_file(output)).hexdigest())
        return
    require(mode in ('bank-start.sh', 'bank-complete.sh') and Path('/dev/vde').is_block_device())
    require(all(os.environ.get(k) == v for k, v in context.items()))
    event = load_json(Path(os.environ['GITHUB_EVENT_PATH']))
    require(event['inputs'] == {'request_sha256': pin} and event['repository']['private'] is True)
    free = shutil.disk_usage(os.environ['RUNNER_TEMP']).free // (1024*1024)
    require(free >= 512)
    receipt = home/'bank-started'
    if mode == 'bank-start.sh':
        with receipt.open('xb') as f:
            f.write(canonical(grant))
    else:
        require(read_file(receipt) == canonical(grant))
        with (home/'bank-result').open('x') as f:
            f.write(f'{run} {pin} {free}\n')


if __name__ == '__main__':
    execute(sys.argv[1])
