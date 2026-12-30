"""Pinned public verification branch, read strictly as signed data. No push or checkout."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from urllib.request import HTTPRedirectHandler, Request, build_opener

from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from prism_core.oracle_amendment import validate_amendment_plan_diff
from .documents import parse_json, parse_dag
from .git_snapshot import git
from prism_core.dag import compile_dag
from prism_core.design_contract import distribution_anchor as anchor
from prism_core.oracle_amendment import derive_affected_works_from_files, compute_amended_stale_works
from .git_snapshot import Revision, commit_parents, require_external
from .oracle_amendment_runner import (_pub_fingerprint, _sign_bytes, _verify_bytes, _assert_human_owner_operator,
                                      load_verified_amendments)
from .oracle_tree import GenerationChanged, oracle_tree_digest

BRANCH = 'prism/verification/epoch-1'
PLAN = 'governance/plan.json'
RECORD = 'verification.json'


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _public_branch(endpoint):
    # Never forward gh credentials or follow a redirect. TLS uses the system trust store.
    request = Request('https://api.github.com/' + endpoint,
                      headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'prism-release'})
    with build_opener(_NoRedirect()).open(request, timeout=30) as response:
        raw = response.read(1048577)
        if response.status != 200 or len(raw) > 1048576:
            raise ValueError('invalid public verification branch response')
        return raw


def remote_head(repo, *, ci=False):
    if type(repo) is not int or repo <= 0:
        raise ValueError('invalid verification repository ID')
    if ci:
        if str(repo) != os.environ.get('GITHUB_REPOSITORY_ID'):
            raise ValueError('wrong Work PR repository')
        return commit_sha(os.environ.get('PRISM_VERIFICATION_HEAD', ''))
    # Resolve a numeric repository, never a PR-supplied remote or shell command.
    endpoint = f'repositories/{repo}/branches/prism%2Fverification%2Fepoch-1'
    try:
        raw = subprocess.run(['gh', 'api', '--hostname', 'github.com', endpoint],
                             capture_output=True, timeout=30, check=True).stdout
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 4:
            raise ValueError('cannot confirm the protected branch via gh api') from exc
        try:
            raw = _public_branch(endpoint)
        except OSError as error:
            raise ValueError('public lookup unavailable; private projects require repository Contents read access') from error
    payload = parse_json(raw)
    if (not isinstance(payload, dict) or payload.get('protected') is not True or payload.get('name') != BRANCH
            or not isinstance(payload.get('commit'), dict) or not isinstance(payload['commit'].get('sha'), str)):
        raise ValueError('protected verification branch unavailable')
    return commit_sha(payload['commit']['sha'])


def _verify(root, head, repo, signer, frozen=None):
    files = Revision.at(root, head).read_head()
    if RECORD not in files or any(k not in (RECORD, PLAN) and not k.startswith('verify/') for k in files):
        raise ValueError('invalid verification distribution tree')
    envelope = parse_json(files[RECORD])
    public, row = envelope['public_key'], envelope['record']
    if _pub_fingerprint(public) != signer:
        raise ValueError('verification signer differs from HG1')
    _verify_bytes(public, canonical(row), envelope['signature'])
    if (row['schema'] != 'prism.verification-release/v1' or row['repository_id'] != repo
            or row['epoch'] != 1 or (frozen and row['frozen_commit'] != frozen)
            or row['oracle_tree_sha256'] != oracle_tree_digest(files)
            or row['plan_sha256'] != digest(parse_json(files[PLAN]))
            or row['generation'] != len(row['amendments']) or row['generation'] > 5):
        raise ValueError('verification distribution binding mismatch')
    hex_digest(row['toolchain_sha256'], 'qualified toolchain')
    hex_digest(row['qualification_sha256'], 'qualification digest')
    hex_digest(row['hg1_manifest_sha256'], 'HG1 manifest')
    parents = commit_parents(root, head)
    if parents != ([row['previous']] if row['generation'] else []) or (not parents and row['previous'] is not None):
        raise ValueError('discontinuous verification release')
    return row, files


def _transition(before, after, record, dag):
    old, new = parse_json(before[PLAN]), parse_json(after[PLAN])
    validate_amendment_plan_diff(old, new)
    changed = {k for k in set(before) | set(after)
               if k.startswith('verify/') and before.get(k) != after.get(k)}
    if any(k.startswith('verify/fixtures/') and k in before for k in changed):
        raise ValueError('changing or removing a frozen control input requires a new HG1')
    if digest(old) != digest(new):
        changed.add(PLAN)
    if not changed or set(record['changed_files']) != changed:
        raise ValueError('approved files differ from the actual verification change')
    affected = set()
    for plan in (old, new):
        affected.update(derive_affected_works_from_files(sorted(changed), dag_nodes=dag, plan=plan))
    if not set(compute_amended_stale_works(dag, sorted(affected))) <= set(record['stale_nodes']):
        raise ValueError('amendment did not invalidate all affected nodes')


def resolve(root, files, frozen, repository=None, *, ci=False, folder=None, fingerprint=None, revision=None, for_amendment=False):
    plan = parse_json(files[PLAN])
    repo, signer = anchor(plan, repository)
    head = remote_head(repo, ci=ci)
    row, published = _verify(root, head, repo, signer, None if ci else frozen)
    if row.get('qualified') is not True and not (for_amendment and not ci):
        raise ValueError('verification release failed qualification; a signed correction is required')
    source = commit_sha(row['frozen_commit'])
    if ci:
        git(root, 'merge-base', '--is-ancestor', source, frozen)
        original = Revision.at(root, source).read_head()
        if any(files.get(k) != original.get(k) for k in set(files) | set(original)
               if k.startswith(('governance/', 'verify/'))):
            raise ValueError('Work PR base differs from HG1 governance')
        files = original
    current, next_files = row, published
    while current['generation']:
        parent, prior_files = _verify(root, commit_sha(current['previous']), repo, signer, source)
        record = current['amendments'][-1]
        if (parent['toolchain_sha256'] != current['toolchain_sha256']
                or parent['hg1_manifest_sha256'] != current['hg1_manifest_sha256']
                or parent['amendments'] != current['amendments'][:-1] or record['epoch'] != 1
                or record['frozen_commit'] != source or record['base_oracle_tree_sha256'] != parent['oracle_tree_sha256']
                or record['new_oracle_tree_sha256'] != current['oracle_tree_sha256']
                or record.get('new_plan_sha256', parent['plan_sha256']) != current['plan_sha256']):
            raise ValueError('verification history does not extend approved generation')
        _transition(prior_files, next_files, record, compile_dag(parse_dag(files['governance/dag.yaml'])))
        current, next_files = parent, prior_files
    if (current['plan_sha256'] != digest(plan) or current['oracle_tree_sha256'] != oracle_tree_digest(files)
            or len(row['amendments']) > plan.get('max_oracle_amendments', 3)):
        raise ValueError('verification history not anchored in HG1')
    if not ci:
        local = os.environ.get('PRISM_AMENDMENTS_FOLDER')
        if not local:
            raise ValueError('PRISM_AMENDMENTS_FOLDER required for local synchronization')
        path = Path(local)
        require_external(Path(root), path)
        if not (path/'oracle_amendments.json').is_file() or (folder and path.resolve() != Path(folder).resolve()):
            raise ValueError('unavailable or alternate verification ledger')
        if fingerprint and fingerprint != signer:
            raise ValueError('signer override not allowed')
        approved = load_verified_amendments(path, frozen_commit=source, epoch=1, expected_signer_fingerprint=signer)
        if approved != row['amendments']:
            raise ValueError('verification synchronization pending')
    if revision and revision != head:
        raise ValueError('explicit verifier revision is not current')
    effective = parse_json(published[PLAN])
    validate_amendment_plan_diff(plan, effective)
    selected = {k: v for k, v in files.items() if not k.startswith('verify/')}
    selected.update({k: v for k, v in published.items() if k != RECORD})
    check_toolchain(row, selected)
    return dict(head=head, record=row, files=selected, ci=ci, initial_cert=current["qualification_sha256"])


def check_toolchain(row, files, env=None):
    from .toolchain_runner import resolve_oracle_toolchain_env
    if env is None:
        env = resolve_oracle_toolchain_env(files)
    if not env or not env.get('provenance') or row['toolchain_sha256'] != digest(env['provenance']):
        raise ValueError('current EDA/PDK does not match the HG1 qualification')


def check_current(release):
    try:
        _recheck(release)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        raise GenerationChanged(f'cannot establish current generation: {exc}') from exc


def _recheck(release):
    if release:
        check_toolchain(release['record'], release['files'])
    if release and not release['ci'] and remote_head(release['record']['repository_id']) != release['head']:
        raise GenerationChanged('verification generation changed during execution')
    if release and not release['ci']:
        row = release['record']
        signer = anchor(parse_json(release['files'][PLAN]))[1]
        if load_verified_amendments(Path(os.environ['PRISM_AMENDMENTS_FOLDER']), frozen_commit=row['frozen_commit'],
                                    epoch=1, expected_signer_fingerprint=signer) != row['amendments']:
            raise GenerationChanged('amendment approved during execution')


def cancel_pending(root, folder, frozen, target, reason):
    """Append a signed tombstone only for the one still-unpublished successor."""
    from time import time
    from .oracle_amendment_runner import _effective_history, _append_signed, CANCEL_SCHEMA
    _assert_human_owner_operator()
    require_external(root, folder)
    if not reason or not reason.strip() or Path(os.environ.get('PRISM_AMENDMENTS_FOLDER') or '/').resolve() != folder.resolve():
        raise ValueError('cancel requires a reason and the configured amendments folder')
    plan = parse_json(Revision.at(root, commit_sha(frozen)).read_head()[PLAN])
    repo, signer = anchor(plan)
    head = remote_head(repo)
    published, _ = _verify(root, head, repo, signer, frozen)
    history = load_verified_amendments(folder, expected_signer_fingerprint=signer, history=True)
    active = [r for r in _effective_history(history) if r['frozen_commit'] == frozen and r['epoch'] == 1]
    if (not active or published['amendments'] != active[:-1] or
            digest(active[-1]) != hex_digest(target, 'pending amendment') or
            active[-1]['base_oracle_tree_sha256'] != published['oracle_tree_sha256']):
        raise ValueError('target must be the single unpublished amendment after the current release')
    record = dict(schema=CANCEL_SCHEMA, frozen_commit=frozen, epoch=1, cancelled_sha256=target,
                  reason=reason, previous_release=head, cancelled_at=int(time()), ledger_seq=len(history) + 1,
                  prev_entry_sha256=digest(history[-1]))
    if head != remote_head(repo):
        raise ValueError('verification release changed during cancellation')
    return _append_signed(folder, record, signer)


def export(root, frozen, revision, folder, output, qualification, previous=None, *, hg1_manifest):
    """Operator-only staging into a new external directory. No private ledger, keys or measurement files."""
    from prism_core.design_contract import verified_calibration
    _assert_human_owner_operator()
    require_external(root, output)
    require_external(root, folder)
    original = Revision.at(root, commit_sha(frozen)).read_head()
    files = Revision.at(root, commit_sha(revision)).read_head()
    plan = parse_json(original[PLAN])
    repo, signer = anchor(plan)
    from .approval import verify_oracle_freeze
    approved_subject = verify_oracle_freeze(root, repo, frozen)
    if approved_subject.get('hg1_manifest_sha256') != digest(hg1_manifest):
        raise ValueError('publication requires the active HG1 manifest')
    approved = load_verified_amendments(folder, frozen_commit=frozen, epoch=1, expected_signer_fingerprint=signer)
    expected = digest(plan)
    tree = oracle_tree_digest(original)
    if approved:
        if remote_head(repo) != previous:
            raise ValueError('previous verification release is no longer current')
        last, prior = _verify(root, commit_sha(previous), repo, signer, frozen)
        if last['hg1_manifest_sha256'] != digest(hg1_manifest) or last['amendments'] != approved[:-1]:
            raise ValueError('wrong previous release')
        _transition(prior, files, approved[-1], compile_dag(parse_dag(original['governance/dag.yaml'])))
        expected = approved[-1].get('new_plan_sha256', last['plan_sha256'])
        tree = approved[-1]['new_oracle_tree_sha256']
    elif previous is not None:
        raise ValueError('initial verification release must be an orphan')
    effective = parse_json(files[PLAN])
    validate_amendment_plan_diff(plan, effective)
    if digest(effective) != expected or oracle_tree_digest(files) != tree:
        raise ValueError('unsigned plan or verifier change')
    pins = {r.get('toolchain_sha256') for r in hg1_manifest['g1_measurement']['observed_controls']}
    if len(pins) != 1:
        raise ValueError('inconsistent G1 toolchain')
    pin = hex_digest(pins.pop(), 'qualified toolchain')
    check_toolchain({'toolchain_sha256': pin}, original)
    qualified = True
    if approved:
        # Only approved verification inputs come from the amendment. Never run
        # arbitrary files from its authoring checkout in the operator session.
        bound = {k: v for k, v in original.items() if not k.startswith('verify/')}
        bound.update({k: v for k, v in files.items() if k.startswith('verify/') or k == PLAN})
        from .release_qualification import measure
        qualified, qualification = measure(root, bound, effective, frozen, repo, folder, approved[-1])
    cert = verified_calibration(effective, qualification) if qualified else digest(qualification)
    if not approved and cert != digest(hg1_manifest.get('g1_measurement')):
        raise ValueError('initial calibration differs from the signed HG1 manifest')
    for job in qualification['observed_controls'] if qualified else ():
        for k in ('command', 'input'):
            if sha256(files[job[k]]).hexdigest() != job[k+'_sha256']:
                raise ValueError('unbound qualification')
    if not approved:
        from .release_qualification import initialize
        initialize(root, frozen, repo, plan)
    row = dict(qualified=qualified, toolchain_sha256=pin, schema='prism.verification-release/v1', repository_id=repo, epoch=1, frozen_commit=frozen,
               generation=len(approved), previous=previous, plan_sha256=expected, hg1_manifest_sha256=digest(hg1_manifest),
               oracle_tree_sha256=tree, qualification_sha256=cert, amendments=approved)
    public = ' '.join((folder/'oracle-amendment-signer.pub').read_text().split()[:2])
    if _pub_fingerprint(public) != signer:
        raise ValueError('wrong distribution signer')
    signature = _sign_bytes(folder/'oracle-amendment-signer', canonical(row))
    _verify_bytes(public, canonical(row), signature)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, data in files.items():
        if name.startswith('verify/') or name == PLAN:
            dst = output/name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
    (output/RECORD).write_bytes(canonical(dict(record=row, public_key=public, signature=signature)))
    return row
