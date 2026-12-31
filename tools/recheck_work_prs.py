"""Operator-side synchronization for pending Work PRs. Read-only unless --rerun is explicit."""
import argparse
import json
import re
import subprocess
from urllib.parse import quote


def api(route, *, post=False):
    args = ['gh', 'api', '--hostname', 'github.com']
    if post:
        args += ['--method', 'POST']
    data = subprocess.run([*args, route], timeout=45, check=True, capture_output=True).stdout
    return json.loads(data) if data else {}


def page_items(route, key=None):
    sep = '&' if '?' in route else '?'
    page = 1
    while True:
        response = api(f'{route}{sep}per_page=100&page={page}')
        rows = response[key] if key else response
        yield from rows
        if len(rows) < 100:
            return
        page += 1


def scan(repo, tip, rerun=False, *, ci_sha=None, epoch=1):
    if type(epoch) is not int or epoch < 1:
        raise ValueError('invalid epoch')
    base = f'repositories/{repo}'
    branch_name = f'prism/verification/epoch-{epoch}'
    branch = base + '/branches/' + quote(branch_name, safe='')

    def require_current():
        head = api(branch)
        if not head['protected'] or head['commit']['sha'] != tip:
            raise ValueError('verification branch changed or not protected')

    require_current()
    frozen_commit = None
    try:
        rec = api(f'{base}/contents/verification.json?ref={tip}')
        if isinstance(rec, dict) and isinstance(rec.get('content'), str):
            import base64
            env_doc = json.loads(base64.b64decode(rec['content']).decode('utf-8'))
            frozen_commit = (env_doc.get('record') or {}).get('frozen_commit')
    except (subprocess.CalledProcessError, ValueError, KeyError):
        frozen_commit = None
    if ci_sha is None:
        ci_sha = api(base + '/actions/variables/PRISM_CI_SHA')['value']
    if not re.fullmatch('[0-9a-f]{40}', ci_sha):
        raise ValueError('missing trusted CI pin')
    results = {}
    for pr in page_items(base + '/pulls?state=open'):
        number, sha = int(pr['number']), pr['head']['sha']
        if not re.fullmatch('[0-9a-f]{40}', sha):
            raise ValueError('invalid PR head')
        changed = list(page_items(f'{base}/pulls/{number}/files'))
        if len(changed) >= 3000:
            raise ValueError('cannot confirm complete PR file list')
        if not any(path.startswith('workspace/cells/') for row in changed
                   for path in (row['filename'], row.get('previous_filename', ''))):
            continue
        if any(not path.startswith('workspace/cells/') for row in changed
               for path in (row['filename'], row.get('previous_filename', row['filename']))):
            results[number] = 'not a Work-only PR'
            continue
        if frozen_commit and pr.get('base', {}).get('sha') and re.fullmatch('[0-9a-f]{40}', pr['base']['sha']):
            try:
                cmp_res = api(f'{base}/compare/{frozen_commit}...{pr["base"]["sha"]}')
                if cmp_res.get('status') in ('behind', 'diverged'):
                    results[number] = 'stale prior-epoch PR'
                    continue
            except subprocess.CalledProcessError:
                pass
        results[number] = 'refresh PR against current base'
        if not pr['head']['repo'] or pr['head']['repo']['id'] != repo:
            continue
        route = f'{base}/actions/workflows/prism-ci.yml/runs?event=pull_request&head_sha={sha}'
        run = next((r for r in page_items(route, 'workflow_runs') if r['head_sha'] == sha
                    and any(p['number'] == number and p['base']['sha'] == pr['base']['sha']
                            for p in r['pull_requests'])), None)
        if not run:
            continue
        if run['status'] != 'completed':
            results[number] = 'pending'
            continue
        job_url = f"{base}/actions/runs/{int(run['id'])}"
        details = api(job_url)
        refs = details.get('referenced_workflows') or []
        trusted = 'eleva4890/prism-ic/.github/workflows/prism-chip-gate.yml@' + ci_sha
        if (details.get('head_sha') != sha or not any(
                w.get('path') == trusted and w.get('sha') == ci_sha for w in refs)):
            results[number] = 'unverified workflow'
            continue
        steps = [s for j in page_items(job_url+'/jobs?filter=latest', 'jobs')
                 if j.get('head_sha') == sha and j.get('run_id') == run['id']
                 and type(details.get('run_attempt')) is int and j.get('run_attempt') == details['run_attempt']
                 and j.get('name') == 'prism-chip-gate / chip-gate' and j.get('conclusion') == 'success'
                 for s in j.get('steps', [])]
        matched = any(s['name'] == 'Verify generation '+tip and s['conclusion'] == 'success' for s in steps)
        if matched and run['conclusion'] == 'success':
            results[number] = 'current'
        elif rerun:
            require_current()
            api(job_url + '/rerun', post=True)
            results[number] = 'rerun requested'
        else:
            results[number] = 'not verified'
    require_current()
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repository_id', type=int)
    parser.add_argument('release', help='protected commit SHA after local verification')
    parser.add_argument('--epoch', type=int, default=1, help='active design Epoch (default: 1)')
    parser.add_argument('--rerun', action='store_true', help='request reruns of stale PR checks using operator credentials')
    options = parser.parse_args()
    if options.repository_id <= 0 or not re.fullmatch('[0-9a-f]{40}', options.release):
        parser.error('expected a repository ID and full protected commit')
    result = scan(options.repository_id, options.release, options.rerun, epoch=options.epoch)
    print(json.dumps(result, indent=2))
    raise SystemExit(int(any(state != 'current' for state in result.values())))
