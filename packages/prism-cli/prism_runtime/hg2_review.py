"""Isolated HG2 decisions and last check. No public endpoint, exporter or submission action."""
from copy import deepcopy
from functools import partial
import os
from secrets import token_hex
from time import time

from prism_core import dac_source, decision, epoch, hg2
from prism_core.canonical import canonical, digest, fields, hex_digest
from . import dac_lvs, git_snapshot, hg2_audit, hg2_ci, personal, tt_origin, undine_work, webauthn
from .dac_tile import verify_recipe
from .documents import parse_json, read_file, safe_path
from .tt_archive import verify_payload
from .tt_test import verify_kit

SCHEMA = 'prism.dac-hg2-decision/v2'


def _verified_subject(root, engine_root, folder, owner, inputs):
    # Reconstruct the local authorization even for an incomplete review or a Hold.
    candidate, build, live = inputs['candidate'], inputs['build'], inputs['live']
    verify_recipe(build)
    subject = hg2.subject(candidate, build)
    hg2.require_registration(owner, candidate, live)
    if not hg2.active(candidate, build, live):
        raise ValueError('inactive HG2 candidate or different submission repository')
    source = undine_work.review_source(root, engine_root, folder, owner, candidate, expected_scope=live['freeze_scope'])
    for key in dac_source.CHECKS:
        row = inputs['receipts'].get(key, {})
        if row.get('result') == 'Pass' and canonical(row.get('source')) != canonical(source):
            raise ValueError('DAC source evidence differs from the active checkout')
    return subject


def _review(root, engine_root, folder, owner, refresh, clock, archive, test_zip, lvs_zip, grant, rationale, check_originals):
    # Only a trusted verifier may supply this projection. There is no JSON/CLI importer.
    inputs = deepcopy(refresh())
    fields(inputs, {'candidate', 'build', 'tile', 'receipts', 'live'}, 'verified release inputs')
    candidate = inputs['candidate']
    checks = inputs['receipts']
    top = inputs['build']['contracts']['interface']['top']
    if archive is None and any(checks.get(k, {}).get('result') == 'Pass'
                               for k in ('archive_replay', 'precheck', 'custom_gds')):
        raise ValueError('verified archive bytes required for HG2')
    live = inputs['live']
    published = checks.get('custom_gds', {}).get('result') == 'Pass'
    subject = _verified_subject(root, engine_root, folder, owner, inputs)
    if 'review' in checks and canonical(hg2_audit.observe(root, folder, inputs)) != canonical(checks['review']):
        raise ValueError('review differs from selected Controller run')
    if published:
        observed = tt_origin.observe_submission(archive, candidate, top)
        if canonical(observed) != canonical(checks['custom_gds'].get('origin')):
            raise ValueError('custom_gds origin changed since independent verification')
    elif archive is not None:
        verify_payload(archive, candidate, top)
    if test_zip is not None:
        verify_kit(test_zip, inputs['build']['contracts'], candidate['files'])
    elif checks.get('test', {}).get('result') == 'Pass':
        raise ValueError('verified test ZIP required for HG2')
    row = checks.get('independent_lvs', {})
    if row.get('result') == 'Pass':
        audit = row.get('lvs')
        if not isinstance(audit, dict):
            raise ValueError('missing independent LVS audit')
        checked = dac_lvs.verify(lvs_zip, audit.get('archive_sha256'), inputs['build'],
                                 candidate['files']['gds'])
        if canonical(checked) != canonical(audit):
            raise ValueError('LVS ZIP differs from the verified audit')
    elif lvs_zip is not None:
        raise ValueError('unexpected LVS ZIP without a successful independent check')
    if live['ci'] is not None:
        # Authenticate the remote result first. assess compares the local projection with it.
        # A stale measurement blocks Ship, while a valid Hold still needs its own signature.
        current = hg2_ci.observe(root, candidate, subject, live['ci']['result_sha256'], grant=grant)
        latest = [current['run'], current['attempt']]
        if canonical(current) != canonical(live['ci']) or canonical(latest) != canonical(live['latest']):
            raise ValueError('independent HG2 run changed since review')
    if check_originals is not None:
        check_originals()
    when = clock()
    return hg2.assess(**inputs, now=when, grant=grant, rationale=rationale), when


def _unchanged(review, brief, previous):
    current, when = review()
    if when < previous:
        raise ValueError('clock moved backwards during HG2')
    if canonical(current) != canonical(brief):
        raise ValueError('HG2 scope or eligibility changed during review')
    return when


def _now():
    return int(time())


def _directory(folder, *, create=False):
    path = folder/'hg2'
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    if (path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.geteuid()
            or path.stat().st_mode & 0o077):
        raise ValueError('expected private HG2 directory')
    return path


def select_review(root, repo_id, *, engine_root, run, records_sha256, inputs):
    """Protected launcher only. Select a verified Controller run under the same lock as HG2."""
    selected = {'run': str(run), 'records_sha256': hex_digest(records_sha256, 'review record pin')}
    with personal.locked(root, repo_id) as (folder, owner):
        personal.check_yubikey(owner)
        inputs = deepcopy(inputs)
        _verified_subject(root, engine_root, folder, owner, inputs)
        row = hg2_audit.verified_run(root, inputs, selected)
        # The protected selector never contains a verdict or a release decision.
        _replace(folder, 'reviewer.pending', 'reviewer.json', selected)
        return row


def _save(folder, record):
    """One current decision under the owner lock. A partial replacement blocks use of the old vote."""
    _replace(folder, 'pending.json', 'current.json', record)


def _replace(folder, temporary, destination, record):
    path = _directory(folder, create=True)
    current = safe_path(path, destination)
    pending = safe_path(path, temporary)
    # Only a new successfully verified record can replace a stranded pending file.
    with os.fdopen(os.open(pending, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(canonical(record))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, current)
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _load(folder, expected):
    path = _directory(folder)
    current = safe_path(path, 'current.json')
    if (safe_path(path, 'pending.json').exists() or not current.is_file()
            or current.stat().st_uid != os.geteuid() or current.stat().st_mode & 0o077):
        raise ValueError('no complete private HG2 decision')
    data = read_file(current)
    record = parse_json(data)
    fields(record, {'schema', 'brief_sha256', 'request', 'answer', 'assertion'}, 'HG2 decision')
    if (record['schema'] != SCHEMA or canonical(record) != data
            or digest(record) != hex_digest(expected, 'expected HG2 decision')):
        raise ValueError('different or malformed HG2 decision')
    return record


def ceremony(root, repo_id, *, engine_root, archive, test_zip, lvs_zip, refresh, ask, authenticate, grant, clock=_now,
             rationale=None, check_originals=None):
    """Save the verified choice, never a permission bit. Preflight must inspect the final archive."""
    with personal.locked(root, repo_id) as (folder, owner):
        personal.check_yubikey(owner)
        review = partial(_review, root, engine_root, folder, owner, refresh, clock, archive, test_zip, lvs_zip,
                         deepcopy(grant), rationale, check_originals)
        brief, started = review()
        nonce = token_hex(32)
        card = hg2.presentation(owner, brief, nonce, started)
        answer = deepcopy(ask(deepcopy(card)))
        issued = _unchanged(review, brief, started)
        request = {'nonce': nonce, 'displayed_at': started, 'issued_at': issued}
        challenge = hg2.challenge(owner, brief, request, answer)
        assertion = deepcopy(authenticate(deepcopy(owner), challenge, issued))
        verified = webauthn.verify_hg2(owner, brief, request, answer, assertion)
        _unchanged(review, brief, issued)
        effect = decision.effect(answer['decision'], brief['can_tapeout'], brief['live']['infeasible'] is not None,
                                 verified)
        if effect is None:
            raise ValueError('ineligible HG2 decision')
        record = {'schema': SCHEMA, 'brief_sha256': digest(brief), 'request': request,
                  'answer': answer, 'assertion': assertion}
        _save(folder, record)
        return {'schema': 'prism.hg2-evaluation/v2', 'brief_sha256': digest(brief), 'card_sha256': digest(card),
                'decision_sha256': digest(record), 'decision': answer['decision'], 'effect': effect, 'can_ship': False}


def preflight(root, repo_id, *, engine_root, decision_sha256, archive, test_zip, lvs_zip, refresh, grant, clock=_now,
             rationale=None, check_originals=None):
    """Check the exact immutable bytes now. No token is issued and no external action is taken."""
    if type(lvs_zip) is not bytes or not lvs_zip:
        raise ValueError('expected a nonempty immutable HG2 LVS ZIP')
    if type(test_zip) is not bytes or not test_zip:
        raise ValueError('expected a nonempty immutable HG2 test ZIP')
    if type(archive) is not bytes or not archive:
        raise ValueError('expected a nonempty immutable HG2 submission archive')
    with personal.locked(root, repo_id) as (folder, owner):
        personal.check_yubikey(owner)
        record = _load(folder, decision_sha256)
        review = partial(_review, root, engine_root, folder, owner, refresh, clock, archive, test_zip, lvs_zip,
                         deepcopy(grant), rationale, check_originals)
        brief, started = review()
        if record['brief_sha256'] != digest(brief):
            raise ValueError('HG2 decision no longer covers the current review')
        request, answer = record['request'], record['answer']
        verified = webauthn.verify_hg2(owner, brief, request, answer, record['assertion'])
        actual = decision.file_digests({'archive': archive, 'test': test_zip, 'lvs': lvs_zip})
        files = brief['candidate']['files']
        expected = {'archive': files['archive'], 'test': files['test'], 'lvs': brief['lvs_audit']['archive_sha256']}
        # Re-read after verification and hashing. Do not let a different eligible snapshot take its place.
        latest, finished = review()
        _load(folder, decision_sha256)
        current = request['issued_at'] <= started <= finished and canonical(brief) == canonical(latest)
        if not decision.release(answer['decision'], brief['can_tapeout'], brief['live']['infeasible'] is not None,
                                verified, current, expected=expected, actual=actual):
            raise ValueError('HG2 preflight requires a current Ship decision and all three approved ZIPs')
        return {'schema': 'prism.hg2-preflight/v2', 'decision_sha256': decision_sha256, 'checked_at': finished,
                'archive_sha256': actual['archive'], 'test_sha256': actual['test'], 'lvs_sha256': actual['lvs'],
                'subject_sha256': brief['subject_sha256'], 'can_ship': True}


def next_epoch(root, repo_id, *, history, environment, engine_root, decision_sha256, archive, test_zip, lvs_zip,
               refresh, grant, clock=_now, rationale=None, check_originals=None):
    """Read-only bridge for the isolated reference fixture. No ledger migration or operational endpoint."""
    if repo_id != 123:
        raise ValueError('reference repository only')
    with personal.locked(root, repo_id) as (folder, owner):
        personal.check_yubikey(owner)
        record = _load(folder, decision_sha256)
        review = partial(_review, root, engine_root, folder, owner, refresh, clock, archive, test_zip, lvs_zip,
                         deepcopy(grant), rationale, check_originals)
        brief, started = review()
        request, answer = record['request'], record['answer']
        candidate = brief['candidate']
        if (record['brief_sha256'] != digest(brief) or request['issued_at'] > started
                or candidate['epoch'] != 1 or answer['decision'] != 'NextEpoch'):
            raise ValueError('current first-generation NextEpoch decision required')
        verified = webauthn.verify_hg2(owner, brief, request, answer, record['assertion'])
        if decision.effect(answer['decision'], brief['can_tapeout'], brief['live']['infeasible'] is not None,
                           verified) != 'NextEpoch':
            raise ValueError('ineligible NextEpoch')
        # Bind the external measurement archive via the signed Git object, never a caller-supplied pin.
        commit = git_snapshot.git(root, 'cat-file', 'commit', candidate['head'])
        history = deepcopy(history)
        pin = digest(history)
        if commit.partition(b'\n\n')[2] != f'prism.bank-next-epoch/v1 {pin}\n'.encode():
            raise ValueError('history differs from signed Git object')
        current = environment()
        plan = epoch.draft(history, current, pin, decision_sha256)
        _unchanged(review, brief, started)
        _load(folder, decision_sha256)
        if environment() != current:
            raise ValueError('environment changed during transition')
        return plan
