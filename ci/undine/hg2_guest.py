"""Execute as the disposable runner UID. No network calls or approval facilities."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys

from prism_core import dac_rehearsal as policy
from prism_runtime import hg2_rehearsal as job
from prism_runtime.documents import load_json, read_file


def require(ok):
    if not ok:
        raise ValueError('unexpected reference VM environment')


def execute(mode):
    home = Path.home()
    folder = job.BASE/'input'
    request = load_json(folder/'request.json')
    grant = load_json(folder/'authorization.json')
    pin = sha256(read_file(folder/'request.json')).hexdigest()
    run = str(grant['run'])
    require(policy.validate(request) == pin == grant['request_sha256'])
    if mode == 'offline':
        # Local qualification uses no credentials or workflow commands. Its only output is
        # checked by the host against a separate measurement, never accepted as external CI.
        require('GITHUB_ACTIONS' not in os.environ and not Path('/dev/vde').exists())
        output = home/'offline-result'
        output.touch(exist_ok=False)
        env = dict(os.environ, GITHUB_ACTIONS='true', GITHUB_EVENT_NAME='workflow_dispatch',
                   GITHUB_REF='refs/heads/main', GITHUB_REPOSITORY=request['repo'],
                   GITHUB_REPOSITORY_ID=str(request['repo_id']), GITHUB_SHA=request['head'],
                   GITHUB_RUN_ID=run, GITHUB_RUN_ATTEMPT='1', GITHUB_ACTOR=request['repo'].split('/')[0],
                   RUNNER_NAME='prism-hg2-'+run, PRISM_REQUEST_SHA256=pin, GITHUB_OUTPUT=str(output),
                   PRISM_ENGINE_SHA=request['engine_sha'], PRISM_UNDINE_ROOT='/opt/prism/undine',
                   PRISM_PDK_ROOT='/opt/prism/pdk', PRISM_OSDI_STORE='/opt/prism/store')
        subprocess.run([sys.executable, '-IB', '-m', 'prism_runtime.hg2_rehearsal'], env=env, check=True)
        print('PRISM_HG2_OFFLINE='+sha256(read_file(output)).hexdigest())
        return
    require(mode in ('hg2-start.sh', 'hg2-complete.sh') and Path('/dev/vde').is_block_device())
    require(request['repo_id'] == 1507844533 and request['artifact_repo_id'] == 1507844673)
    event = load_json(Path(os.environ['GITHUB_EVENT_PATH']))
    require(event['inputs'] == {'request_sha256': pin} and event['repository']['private'] is True)
    job._context(folder, dict(os.environ, PRISM_ENGINE_SHA=request['engine_sha'], PRISM_REQUEST_SHA256=pin))
    free = shutil.disk_usage(os.environ['RUNNER_TEMP']).free // (1024*1024)
    require(free >= 512)
    started = home/'hg2-started'
    if mode == 'hg2-start.sh':
        with started.open('x') as f:
            f.write(run)
    else:
        require(read_file(started) == run.encode())
        with (home/'hg2-result').open('x') as f:
            f.write(f'{run} {pin} {free}\n')


if __name__ == '__main__':
    execute(sys.argv[1])
