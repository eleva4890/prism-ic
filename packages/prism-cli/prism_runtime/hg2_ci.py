"""GET-only consumer for the separate, pinned HG2 remeasurement. No dispatch or receipt issuer."""
from base64 import b64decode
from functools import cache

from adapters.undine import dac
from prism_core import dac_rehearsal, hg2_ci as policy, tt_origin as origin
from prism_core.attestation import positive_id
from prism_core.canonical import canonical, commit_sha, hex_digest
from . import github, undine_ci
from .scaffold import REPOSITORY


def reusable(pin):
    return f'{REPOSITORY}/{policy.CALLER}@{commit_sha(pin)}'


def caller(pin, *, rehearsal=False):
    """Expected bytes for a future HG1. Never install this into an active chip."""
    header = f"""name: PRISM independent DAC review
on:
  workflow_dispatch:
    inputs:
      request_sha256:
        description: Protected measurement request
        required: true
        type: string
permissions:
  contents: read
jobs:
  independent:
    uses: {reusable(pin)}
    with:
      request_sha256: ${{{{ inputs.request_sha256 }}}}
""".encode()
    if rehearsal:
        return header
    return header + """    secrets:
      PRISM_ENGINE_TOKEN: ${{ secrets.PRISM_ENGINE_TOKEN }}
""".encode()


def check_caller(data, expected, path=policy.CALLER):
    origin.require(data, type='file', path=path, size=len(expected), encoding='base64',
                   sha=origin.git_object('blob', expected))
    value = data.get('content')
    if (not isinstance(value, str) or b64decode(value.replace('\n', ''), validate=True) != expected
            or 'target' in data or 'submodule_git_url' in data):
        raise ValueError('different independent HG2 caller')


def _observe(candidate, subject, result, checked_caller, grant, *, rehearsal):
    repo, head, ci = candidate['repo'], candidate['head'], candidate['ci_sha']

    def get(path):
        return github.get(repo, path)

    origin.require(github.require_target(repo, head), id=candidate['repo_id'])
    checked_caller()
    endpoint = 'actions/workflows/' + policy.CALLER.rsplit('/', 1)[1]
    workflow = get(endpoint)
    runs = get(f'{endpoint}/runs?head_sha={head}&per_page=100')
    newest = origin.latest(workflow, runs, policy.CALLER, head)
    run, number = policy.identify(candidate, newest)
    if (run, number) != (grant['run'], grant['attempt']):
        raise ValueError('latest independent HG2 receipt differs from authorized run or attempt')
    base = f'actions/runs/{run}'
    attempt = f'{base}/attempts/{number}'
    policy.verify_dispatch(candidate, newest, get(base), get(attempt), reusable(ci))
    return policy.verify_jobs(candidate, subject, result, newest, get(attempt + '/jobs?per_page=100'),
                              grant, rehearsal=rehearsal)


def observe(root, candidate, subject, result, *, grant):
    repo = candidate['repo']
    commit_sha(candidate['head'])
    if repo != undine_ci.repository(dac.RECIPE):
        raise ValueError('expected the dedicated DAC repository')
    positive_id(candidate['repo_id'])
    hex_digest(subject, 'HG2 subject')
    hex_digest(result, 'independent HG2 result')
    github.require_origin(root, repo, mode='undine')
    return _stable(candidate, subject, result, grant, rehearsal=False)


def observe_reference(request, subject, result, *, grant):
    if dac_rehearsal.validate(request) != subject:
        raise ValueError('reference request mismatch')
    hex_digest(result, 'reference result')
    return _stable(request, subject, result, grant, rehearsal=True)


def _stable(candidate, subject, result, grant, *, rehearsal):
    authorized = policy.check_assignment(grant, subject, candidate['artifact_run'], rehearsal=rehearsal)
    repo, head = candidate['repo'], candidate['head']

    @cache
    def checked_caller():
        check_caller(github.get(repo, f'contents/{policy.CALLER}?ref={head}'),
                     caller(candidate['ci_sha'], rehearsal=rehearsal))

    first = _observe(candidate, subject, result, checked_caller, authorized, rehearsal=rehearsal)
    if canonical(_observe(candidate, subject, result, checked_caller, authorized, rehearsal=rehearsal)) != canonical(first):
        raise ValueError('independent HG2 run changed during verification')
    origin.require(github.require_target(repo, head), id=candidate['repo_id'])
    return first
