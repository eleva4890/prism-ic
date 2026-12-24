"""Fresh reference runner and GET-only consumer. No checkout or project code on the runner."""
import os
from pathlib import Path

from prism_core import bank_ci as policy, bank_gates, tt_origin
from prism_core.canonical import canonical, commit_sha
from . import github
from .buffer_bank import measure
from .documents import load_json
from .hg2_ci import check_caller
from .scaffold import REPOSITORY


def reusable(pin):
    return f'{REPOSITORY}/{policy.CALLER}@{commit_sha(pin)}'


def caller(pin):
    return f"""name: PRISM reference bank
on:
  workflow_dispatch:
    inputs:
      request_sha256:
        type: string
        required: true
permissions: {{}}
jobs:
  independent:
    uses: {reusable(pin)}
    with:
      request_sha256: ${{{{ inputs.request_sha256 }}}}
""".encode()


def observe(request, records, grant, *, history_records):
    repo, head, pin = policy.REPO, request['head'], request['ci_sha']
    policy.subject(request)

    def get(path):
        return github.get(repo, path)

    def once():
        tt_origin.require(github.require_target(repo, head), id=request['repo_id'])
        check_caller(get('contents/'+policy.CALLER+'?ref='+head), caller(pin), policy.CALLER)
        for work, src in request['sources'].items():
            path = f'workspace/cells/{work}/design.json'
            check_caller(get('contents/'+path+'?ref='+head), canonical(src), path)
        endpoint = 'actions/workflows/'+policy.CALLER.rsplit('/', 1)[1]
        base = f"actions/runs/{grant['run']}"
        attempt = base+'/attempts/1'
        return policy.verify(request, records, grant, get(endpoint), get(endpoint+f'/runs?head_sha={head}&per_page=100'),
                             get(base), get(attempt), get(attempt+'/jobs?per_page=100'), reusable(pin),
                             history_records=history_records)

    observed = once()
    if canonical(observed) != canonical(once()):
        raise ValueError('live check changed')
    tt_origin.require(github.require_target(repo, head), id=request['repo_id'])
    return observed


def recheck(request, records, grant, reviews, *, history_records):
    """Bind the successful independent comparison to this exact reference DAG evaluation."""
    live = observe(request, records, grant, history_records=history_records)
    report = bank_gates.project(request['plan'], records, head=request['head'], current=request['head'],
                                independent=None, reviews=reviews, verified_keys=live['verified_keys'])
    return {**report, 'independent_ci': live}


def execute(request, env):
    expected = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': policy.REPO, 'GITHUB_REF': 'refs/heads/main',
                'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_SHA': request['head'], 'GITHUB_RUN_ATTEMPT': '1',
                'GITHUB_REPOSITORY_ID': str(request['repo_id']), 'PRISM_REQUEST_SHA256': policy.subject(request)}
    if any(env.get(k) != v for k, v in expected.items()):
        raise ValueError('wrong runner context')
    records = {w: measure(src) for w, src in request['sources'].items()}
    history = [{w: measure(src) for w, src in step['sources'].items()} for step in request['transfers']]
    return policy.proof(request, records, int(env['GITHUB_RUN_ID']), 1, history_records=history)


def main():
    root = Path('/opt/prism/bank')
    path = root/'input/request.json'
    request = load_json(path)
    if os.access(path, os.W_OK) or (root/'engine.sha').read_text().strip() != request['engine_sha']:
        raise ValueError('expected fixed appliance inputs')
    result = execute(request, os.environ)
    if canonical(load_json(path)) != canonical(request):
        raise ValueError('request changed')
    with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='ascii') as out:
        out.write('proof='+result+'\n')


if __name__ == '__main__':
    main()
