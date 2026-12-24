"""DAC HG2 policy for verified inputs only. No deserialised report grants authority.

The caller owns the active Freeze, live target/CI queries, receipt verification and
trusted clock. This module never treats a reference inspection as that caller.
"""
import re

from . import assurance, dac_density, dac_gates, dac_lvs, dac_physical, dac_release, dac_source, dac_test, decision, hg2_ci, tt_origin
from .attestation import positive_id
from .canonical import canonical, commit_sha, digest, fields, hex_digest
from .dac import WATCH_RULES, WATCHLIST, nominal_margins
from .dac_submission import profile, source_paths, stream_audit, stream_facts, submission_paths
from .dac_work import tile_integration
from .hg1 import YUBIKEY

SHUTTLE = ('custom_gds', 'precheck')
PHYSICAL = (*dac_gates.LAYOUT, *SHUTTLE)
REQUIRED = (*dac_gates.WORK_CHECKS, 'archive_replay', 'documentation', 'test', 'license',
            *SHUTTLE, *dac_gates.RISK_CHECKS)
REMEASURED = ('archive_replay', 'independent_lvs', 'precheck', 'test', *dac_physical.CHECKS)
FILES = ('gds', 'oas', 'lef', 'verilog', 'info', 'docs', 'test', 'license', 'archive')
PURPOSE = 'prism.webauthn-hg2/v2'
BRIEF = 'prism.dac-hg2-brief/v13'


def checklist():
    """The same ordered obligations bind the Freeze, the CI subject and both projections."""
    return {'schema': 'prism.dac-checks/v1', 'required': list(REQUIRED), 'derived': list(dac_gates.CHAIN),
            'watchlist': {name: list(checks) for name, checks in WATCH_RULES.items()}}


def reference_inventory(spec, inspection):
    """Summarise freshly verified reference bytes without minting any gate receipt."""
    top = profile(spec)
    source = inspection['sources']
    fields(source, source_paths(top).values(), 'reference files')
    prefix = 'tt_submission/' + top
    streams = inspection['precheck']
    fields(streams, {'gds', 'oas'}, 'reference streams')
    if source[prefix+'.gds'] != streams['gds']['sha256']:
        raise ValueError('checked GDS differs from reference')
    files = {key: source[path] for key, path in submission_paths(top).items() if path in source}
    files['oas'] = streams['oas']['sha256']
    files['test'] = inspection['test']['test_sha256']
    digital = dac_test.interface(inspection['test'], spec, files)
    archive = inspection['submission_files']
    pins = inspection['submission_pins']
    if archive is not None:
        if (pins is None or any(archive[k] != v for k, v in source.items())
                or archive[prefix+'.oas'] != files['oas'] or archive['LICENSE'] != pins['license_sha256']):
            raise ValueError('inspected artifact is inconsistent')
        files.update(license=archive['LICENSE'], archive=pins['artifact_sha256'])
    elif pins is not None:
        raise ValueError('no submission for pins')
    for key, value in files.items():
        hex_digest(value, key)
    audit = stream_audit(stream_facts(inspection, top), spec, files)
    lvs = inspection['lvs_audit']
    if lvs is not None:
        dac_lvs.binding(lvs, files['gds'])
    mask = dac_physical.bind(inspection['mask'], files['gds'], inspection['pdk'], lvs=lvs)
    # A local byte comparison never proves provenance, consent, or test execution.
    return {'mask': mask, 'lvs_audit': lvs, 'clear_area_audit': audit['clear_area'],
            'precheck_sha256': audit['evidence_sha256'],
            'test_audit': dac_test.audit(digital, None), 'files': files,
            'missing_files': [k for k in FILES if k not in files],
            'unverified_nodes': ['W_dac', 'A_budget_check', 'I_dac'], 'open_watchlist': list(WATCHLIST),
            'blockers': ['reference_only', 'production_profile', 'atomic_gate', 'integration', 'density',
                         'post_layout_test', 'watchlist', 'independent_ci', 'publication_terms', 'hg2']}


def freeze_scope(candidate, build):
    """Subject that the active HG1 must cover, including the selected shuttle profile."""
    return digest({'repo_id': candidate['repo_id'], 'repo': candidate['repo'], 'epoch': candidate['epoch'],
                   'engine': candidate['engine_sha'], 'ci': candidate['ci_sha'], 'lock': candidate['lock_sha256'],
                   'target': candidate['target'], 'frozen_dac': build, 'checks_sha256': digest(checklist())})


def verify_freeze(source, recipe, candidate, expected_scope):
    """Use the signed base and the observed Work history, never the submitter's choice of limits."""
    dac_source.bind(source, candidate, recipe)
    profile = dac_release.frozen(recipe['contracts'])
    if profile is None:
        # A reference contract has no manufacturing target. Never bind it as a qualified release.
        if candidate['target']['shuttle'] != recipe['contracts']['reference_shuttle']:
            raise ValueError('different reference shuttle')
        frozen = candidate
    else:
        frozen = {**source, **profile}
        if (canonical(profile['target']) != canonical(candidate['target'])
                or profile['repo'] != candidate['repo'] or profile['repo_id'] != candidate['repo_id']
                or profile['license_sha256'] != candidate['files']['license']):
            raise ValueError('candidate outside HG1 release')
    if freeze_scope(frozen, recipe) != expected_scope:
        raise ValueError('different scope from the active HG1 contract')


def subject(candidate, build):
    fields(candidate, {'repo_id', 'repo', 'epoch', 'head', 'engine_sha', 'ci_sha', 'lock_sha256',
                       'freeze_sha256', 'design_sha256', 'tile_sha256', 'target', 'artifact_head', 'artifact_run', 'files'},
           'HG2 candidate')
    positive_id(candidate['repo_id'])
    positive_id(candidate['epoch'])
    positive_id(candidate['artifact_run'])
    if (not isinstance(candidate['repo'], str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*', candidate['repo'])
            or commit_sha(candidate['engine_sha']) == commit_sha(candidate['ci_sha'])):
        raise ValueError('invalid HG2 repository or pins')
    commit_sha(candidate['head'])
    for key in ('freeze_sha256', 'lock_sha256', 'design_sha256', 'tile_sha256'):
        hex_digest(candidate[key], key)
    dac_release.validate_target(candidate['target'])
    tt_origin.publication(candidate)
    fields(candidate['files'], FILES, 'submission manifest')
    for name, value in candidate['files'].items():
        hex_digest(value, name)
    dac_gates.validate(build, candidate['epoch'])
    if (build['contracts']['schema'] != 'prism.dac4/v1'
            or tuple(build['contracts']['post_hg1']['physical']) != PHYSICAL):
        raise ValueError('unexpected DAC contract or physical checks')
    return digest({'schema': 'prism.dac-hg2-subject/v4', 'candidate': candidate,
                   'freeze_scope': freeze_scope(candidate, build)})


def _measure(candidate, build, tile):
    if tile is None:
        return None
    fields(tile, {'scope', 'observations'}, 'full tile measurements')
    scope = tile['scope']
    if (digest(scope) != candidate['tile_sha256'] or scope['gds_sha256'] != candidate['files']['gds']
            or digest(scope['design']) != candidate['design_sha256']
            or scope['undine_lock_hash'] != candidate['lock_sha256']):
        raise ValueError('measurements from another design, layout or environment')
    return tile_integration(build, scope, tile['observations'])


def work_packet(pin, measured, receipts):
    work = {k: receipts[k] for k in dac_gates.WORK_CHECKS if k != 'review' and k in receipts}
    return assurance.review_packet(pin, measured, work)


def projection(candidate, build, tile, receipts):
    """Recompute measurements and bind verified check results before comparing with CI."""
    return _projection(subject(candidate, build), candidate, build, tile, receipts)


def _projection(pin, candidate, build, tile, receipts):
    if not isinstance(receipts, dict) or receipts.keys() - set(REQUIRED):
        raise ValueError('unexpected DAC check')
    failed, missing, risks = [], [], {}
    digital = lvs = mask = precheck = source = origin = None
    for name in REQUIRED:
        if name not in receipts:
            missing.append(name)
            continue
        row = receipts[name]
        keys = {'subject_sha256', 'check', 'result', 'evidence_sha256'}
        if name == 'review':
            keys.update(('audit', 'facts_sha256', 'execution'))
        if name in dac_gates.RISK_CHECKS:
            keys.add('measurement')
        if isinstance(row, dict) and row.get('result') == 'Pass':
            if name == 'test':
                keys.add('interface')
            if name == 'independent_lvs':
                keys.add('lvs')
            if name == 'custom_gds':
                keys.add('origin')
            if name == 'precheck':
                keys.add('inspection')
            if name in dac_source.CHECKS:
                keys.add('source')
            if name in dac_physical.CHECKS:
                keys.add('mask')
        fields(row, keys, 'verified check')
        if (row['subject_sha256'] != pin or row['check'] != name or row['result'] not in ('Pass', 'Fail')):
            raise ValueError('foreign or invalid check')
        hex_digest(row['evidence_sha256'], name)
        if name == 'review':
            assurance.verify_review(row)
        if name in dac_gates.RISK_CHECKS:
            risks[name] = assurance.evaluate_limit(row, build.get('risk_limits', {}), candidate['tile_sha256'])
        if row['result'] != 'Pass':
            failed.append(name)
        elif name == 'test':
            digital = dac_test.interface(row['interface'], build['contracts'], candidate['files'])
            if row['evidence_sha256'] != digital['interface_sha256']:
                raise ValueError('different DAC interface evidence')
        elif name == 'independent_lvs':
            lvs = dac_lvs.binding(row['lvs'], candidate['files']['gds'], candidate=candidate)
            if row['evidence_sha256'] != digest(lvs):
                raise ValueError('different independent LVS evidence')
        elif name == 'custom_gds':
            origin = tt_origin.bind(row['origin'], candidate, build['contracts']['interface']['top'])
            if row['evidence_sha256'] != digest(origin):
                raise ValueError('different custom_gds origin evidence')
        elif name == 'precheck':
            precheck = stream_audit(row['inspection'], build['contracts'], candidate['files'], target=candidate['target'])
            if precheck['evidence_sha256'] != row['evidence_sha256']:
                raise ValueError('different submission precheck evidence')
        elif name in dac_source.CHECKS:
            checked = dac_source.bind(row['source'], candidate, build)
            if (row['evidence_sha256'] != dac_source.evidence(name, checked)
                    or (source is not None and canonical(source) != canonical(checked))):
                raise ValueError('different or mixed DAC source evidence')
            source = checked
        elif name in dac_physical.CHECKS:
            checked = dac_physical.bind(row['mask'], candidate['files']['gds'], candidate['target']['pdk_sha'],
                                        candidate=candidate)
            if (row['evidence_sha256'] != dac_physical.evidence(name, checked)
                    or (mask is not None and canonical(mask) != canonical(checked))):
                raise ValueError('different or mixed physical evidence')
            mask = checked
    if mask is not None and lvs is not None:
        dac_physical.bind(mask, candidate['files']['gds'], candidate['target']['pdk_sha'], lvs=lvs)
    measured = _measure(candidate, build, tile)
    if measured is not None and precheck is not None:
        dac_density.match_routing(precheck['clear_area'], measured['scope']['areas']['metal_nm2'])
    if measured is None:
        missing.extend(dac_gates.CHAIN)
    else:
        if measured['pvt']['failed_cases'] or measured['budget']['excess']:
            failed.append('W_dac')
        if measured['budget']['status'] != 'Pass':
            failed.append('A_budget_check')
        if measured['status'] != 'Measured':
            failed.append('I_dac')
    packet = work_packet(pin, measured, receipts)
    facts = digest(packet)
    review = receipts.get('review')
    if review is not None and review['facts_sha256'] == facts:
        request = assurance.review_request(packet, candidate['engine_sha'], candidate['ci_sha'])
        if review['execution']['request_sha256'] != digest(request):
            raise ValueError('review execution differs from Work request')
    return {'subject_sha256': pin, 'checks_sha256': digest(checklist()), 'receipts': receipts, 'integration': measured,
            'review_facts_sha256': facts, 'risk_measurements': risks,
            'origin_audit': origin, 'source_audit': source, 'precheck_audit': precheck, 'mask': mask, 'lvs_audit': lvs,
            'test_audit': dac_test.audit(digital, measured),
            'failed': failed, 'missing': missing}


def remeasurement(pin, candidate, build, facts, lvs, observed):
    """Only freshly covered checks. A reference request has its own subject and no release identity."""
    hex_digest(pin, 'measurement subject')
    if (facts['design_sha256'] != candidate['design_sha256'] or facts['build_sha256'] != digest(build)
            or facts['def_sha256'] != build['contracts']['def_sha256'] or facts['core_sha256'] != lvs['core_sha256']
            or facts['lvs_sha256'] != lvs['archive_sha256'] or facts['nominal']['result'] != 'Pass'):
        raise ValueError('inconsistent rebuild, design or LVS')
    top = profile(build['contracts'])
    paths = submission_paths(top)
    sources = {paths[k]: candidate['files'][k] for k in paths if paths[k] in source_paths(top).values()}
    if canonical(sources) != canonical(facts['sources']):
        raise ValueError('rebuild sources differ from submission')

    def row(name, evidence, **facts):
        return {'check': name, 'result': 'Pass', 'subject_sha256': pin, 'evidence_sha256': evidence, **facts}

    rows = {'archive_replay': row('archive_replay', digest(facts)),
            'independent_lvs': row('independent_lvs', digest(lvs), lvs=lvs),
            'precheck': row('precheck', digest(observed['inspection']), inspection=observed['inspection']),
            'test': row('test', digest(observed['interface']), interface=observed['interface'])}
    for name in dac_physical.CHECKS:
        rows[name] = row(name, dac_physical.evidence(name, observed['mask']), mask=observed['mask'])
    fields(rows, REMEASURED, 'independent measurements')
    result = _projection(pin, candidate, build, None, rows)
    dac_density.match_routing(result['precheck_audit']['clear_area'], facts['metal_nm2'])
    return result


def active(candidate, build, live):
    return (live['freeze_sha256'] == candidate['freeze_sha256']
            and live['freeze_scope'] == freeze_scope(candidate, build) and live['head'] == candidate['head'])


def check_rationale(notes, subject_sha256):
    """Explanatory text is covered by the signature but never decides a machine check."""
    fields(notes, ('subject_sha256', 'selected', 'alternatives'), 'HG2 rationale')
    if (notes['subject_sha256'] != subject_sha256 or not isinstance(notes['alternatives'], list)
            or not 1 <= len(notes['alternatives']) <= 4):
        raise ValueError('different HG2 subject or missing alternative')
    for text in (notes['selected'], *notes['alternatives']):
        if (not isinstance(text, str) or not text.strip() or not text.isprintable()
                or len(text.encode('utf-8')) > 1024):
            raise ValueError('invalid HG2 rationale text')


def _coverage(result, qualified):
    checks = {k: {key: row[key] for key in ('result', 'evidence_sha256')} for k, row in result['receipts'].items()}
    measured = result['integration']
    if measured is not None:
        checks['tile_pvt'] = {'result': measured['pvt']['electrical_screen'],
                              'evidence_sha256': digest([measured['source_sha256'], measured['bindings']])}
        area = measured['budget']['area_um2']
        checks['tile_area'] = {'result': 'Fail' if any(row['over'] for row in area.values()) else 'Pass',
                               'evidence_sha256': digest([measured['source_sha256'], area])}
    if qualified:
        checks['qualified_shuttle'] = {'result': 'Pass', 'evidence_sha256': result['subject_sha256']}
    return checks, assurance.resolve(WATCH_RULES, checks)


def _cleared(brief):
    review = brief['review']
    return review is not None and decision.clearance(
        review['facts_sha256'] == brief['review_facts_sha256'], review['audit']['verdict'],
        [risk['status'] for risk in brief['watchlist'].values()])


def assess(candidate, build, tile, receipts, live, *, now, grant, rationale=None):
    """Compare a complete local projection with the latest independent, verified CI projection."""
    positive_id(now)
    result = projection(candidate, build, tile, receipts)
    result_sha256 = digest(result)
    fields(live, {'head', 'freeze_sha256', 'freeze_scope', 'target', 'ci', 'latest', 'owner_sha256', 'infeasible'}, 'live HG2')
    hex_digest(live['owner_sha256'], 'active owner')
    blockers = []
    if not active(candidate, build, live):
        blockers.append('inactive_candidate')
    target, spec = candidate['target'], build['contracts']
    if not dac_release.production_profile(spec['reference_only'], spec['reference_shuttle'], target['shuttle']):
        blockers.append('reference_only')
    if canonical(live['target']) != canonical(target):
        blockers.append('target_changed')
    if not target['opens_at'] <= now < target['deadline']:
        blockers.append('shuttle_unavailable')
    checks, watchlist = _coverage(result, not blockers)
    ci = live['ci']
    if ci is not None:
        fields(ci, {'run', 'attempt', 'head', 'repo_id', 'ci_sha', 'result_sha256', 'conclusion', 'audit'}, 'verified CI')
        hg2_ci.audit(ci['audit'])
        latest = [positive_id(ci['run']), positive_id(ci['attempt'])]
        execution = hg2_ci.execution(result['subject_sha256'], result_sha256, ci['run'], ci['attempt'],
                                     ci['audit']['runner_id'], rehearsal=False)
        expected = {key: candidate[key] for key in ('repo_id', 'head', 'ci_sha')}
        assignment = hg2_ci.assignment(result['subject_sha256'], ci['run'], ci['attempt'], ci['audit']['runner_id'])
        matched = ci['result_sha256'] == result_sha256 and ci['audit']['execution_sha256'] == execution
        if not decision.ci_fresh(candidate['artifact_run'], ci['run'], canonical(latest) == canonical(live['latest']),
                                 ci['conclusion'] == 'success', canonical(expected) == canonical({k: ci[k] for k in expected}),
                                 matched, canonical(grant) == canonical(assignment)):
            blockers.append('ci_mismatch')
    else:
        blockers.append('ci_missing')
    measured = result['integration']
    review = receipts.get('review')
    if review is not None and review['facts_sha256'] != result['review_facts_sha256']:
        blockers.append('review_stale')
    nodes = dac_gates.pull(build, result, live, blockers)
    blockers.extend(result['failed'] + result['missing'])
    evidence = {'review': review, 'review_facts_sha256': result['review_facts_sha256'],
                'watchlist': watchlist, 'risk_measurements': result['risk_measurements']}
    ready = decision.tapeout(nodes[dac_gates.INTEGRATION]['status'] == 'Valid', not blockers and _cleared(evidence))
    electrical = None
    if measured:
        pvt = measured['pvt']
        nominal, = [row for row in pvt['cases'] if row['case'] == pvt['nominal']]
        electrical = {'driver_n_um': measured['scope']['design']['driver_n_um'], 'nominal': pvt['nominal'],
                      'margins': nominal_margins(build, nominal),
                      'failures': [{'case': r['case'], 'reasons': r['failures']} for r in pvt['cases'] if r['failures']]}
    if rationale is not None:
        check_rationale(rationale, result['subject_sha256'])
    brief = {**evidence, 'schema': BRIEF, 'rationale': rationale, 'candidate': candidate, 'subject_sha256': result['subject_sha256'],
             'nodes': nodes, 'electrical': electrical, 'checks': checks, 'precheck_audit': result['precheck_audit'],
             'origin_audit': result['origin_audit'], 'source_audit': result['source_audit'],
             'test_audit': result['test_audit'],
             'lvs_audit': result['lvs_audit'], 'mask': result['mask'],
             'result_sha256': result_sha256, 'live': live, 'failed': result['failed'], 'missing': result['missing'],
             'budget': measured['budget'] if measured else None, 'worst': measured['pvt']['worst'] if measured else None,
             'blockers': blockers, 'can_tapeout': ready}
    pivot_limit(brief)
    return brief


def _pivot_limit(brief, key):
    """Project one recomputed upper limit. Plain Fail receipts carry no numerical witness."""
    if not isinstance(key, str):
        raise ValueError('invalid counterexample check')
    if key in dac_gates.RISK_CHECKS and key in brief['risk_measurements']:
        row = brief['checks'][key]
        point = brief['risk_measurements'][key]
        return key in brief['failed'] and row['result'] == 'Fail', row['evidence_sha256'], point
    budget = brief['budget']
    if budget is None or key not in budget['excess']:
        raise ValueError('no failed requirement with a measured limit')
    group, _, metric = key.partition('.')
    if group == 'area_um2' and metric in ('allocation', 'reserve', 'total'):
        item, unit, cases = budget[group][metric], 'um2', ['tile']
    elif group in ('allocation', 'total') and metric in ('static_na', 'static_nw'):
        item = budget[group][metric]
        unit, cases = ('nA' if metric == 'static_na' else 'nW'), budget['worst'][metric]['cases']
    else:
        raise ValueError('unknown budget counterexample')
    used = item['used_ceil']
    point = {'metric': key, 'unit': unit, 'maximum': used + item['remaining_floor'], 'worst': used, 'cases': cases}
    return dac_gates.CHECK in brief['failed'] and item['over'], digest(budget), point


def _witness(brief, key):
    failed, source, point = _pivot_limit(brief, key)
    if (not decision.violation(failed, point['worst'], point['maximum'])
            or not isinstance(point['cases'], list) or not point['cases']):
        raise ValueError('no failed requirement with a measured limit')
    data = {'schema': 'prism.counterexample/v1', 'check': key, 'result_sha256': brief['result_sha256'],
            'subject_sha256': brief['subject_sha256'],
            'source_sha256': hex_digest(source, 'counterexample measurement'), 'limit': point,
            'unassessed': brief['missing']}
    return {'check': key, 'result_sha256': data['result_sha256'], 'evidence_sha256': digest(data),
            'unassessed': list(brief['missing'])}, point


def counterexample(brief, key):
    """Request a pivot for this candidate only. No inference about other designs or regions."""
    return _witness(brief, key)[0]


def pivot_limit(brief):
    """Gatekeeper and the display independently verify all bindings before offering EarlyPivot."""
    witness = brief['live']['infeasible']
    if witness is None:
        return None
    if not set(brief['failed']) - {'review'}:
        raise ValueError('no failed requirement for EarlyPivot')
    fields(witness, ('check', 'result_sha256', 'evidence_sha256', 'unassessed'), 'Early Pivot evidence')
    expected, point = _witness(brief, witness['check'])
    if brief['can_tapeout'] or canonical(witness) != canonical(expected):
        raise ValueError('unbound Early Pivot or changed unassessed checks')
    return point


def require_registration(owner, candidate, live):
    if (owner['schema'] != YUBIKEY or digest(owner) != live['owner_sha256']
            or owner['repo'] != candidate['repo'] or positive_id(owner['repo_id']) != candidate['repo_id']):
        raise ValueError('different Strict registration')


def check_owner(owner, brief):
    require_registration(owner, brief['candidate'], brief['live'])
    if brief['schema'] != BRIEF or 'inactive_candidate' in brief['blockers']:
        raise ValueError('inactive HG2 candidate')


def options(brief):
    pivot = pivot_limit(brief) is not None
    return [d for d in decision.DECISIONS if decision.eligible(d, brief['can_tapeout'], pivot)]


def presentation(owner, brief, nonce, displayed_at):
    """Public review data only. The credential and user handle stay with the verifier."""
    check_owner(owner, brief)
    card = {'schema': 'prism.hg2-card/v1', 'brief': brief, 'choices': options(brief),
            'approver': owner['approver'], 'fingerprint': owner['fingerprint'],
            'nonce': nonce, 'displayed_at': displayed_at}
    validate_card(card)
    return card


def validate_card(card):
    fields(card, {'schema', 'brief', 'choices', 'approver', 'fingerprint', 'nonce', 'displayed_at'}, 'HG2 card')
    brief = card['brief']
    # Machine facts stay ASCII. Only separately displayed, single-line commentary permits Unicode.
    if brief['rationale'] is not None:
        check_rationale(brief['rationale'], brief['subject_sha256'])
    review = brief['review']
    machine = dict(brief, rationale=None)
    if review is not None:
        assurance.verify_review(review)
        if (review['check'] != 'review' or review['subject_sha256'] != brief['subject_sha256']
                or brief['checks'].get('review') != {k: review[k] for k in ('result', 'evidence_sha256')}):
            raise ValueError('different review on HG2 card')
        machine['review'] = dict(review, audit=None)
    elif 'review' in brief['checks']:
        raise ValueError('missing HG2 review')
    if (brief['watchlist'] != assurance.resolve(WATCH_RULES, brief['checks'])
            or (brief['can_tapeout'] and not _cleared(brief))):
        raise ValueError('inconsistent HG2 coverage')
    payload = canonical(dict(card, brief=machine)).decode('utf-8')
    if (not payload.isascii() or not payload.isprintable() or '\\' in payload
            or card['schema'] != 'prism.hg2-card/v1' or brief['schema'] != BRIEF
            or type(brief['can_tapeout']) is not bool or card['choices'] != options(brief)
            or 'inactive_candidate' in brief['blockers']
            or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', card['approver'])):
        raise ValueError('invalid HG2 display or choices')
    hex_digest(card['fingerprint'], 'owner fingerprint')
    hex_digest(card['nonce'], 'HG2 review nonce')
    positive_id(card['displayed_at'])


def card_challenge(card, issued_at, answer):
    """Both endpoints derive this value independently before invoking the authenticator."""
    validate_card(card)
    fields(answer, {'decision', 'reason', 'card_sha256'}, 'HG2 answer')
    decision, reason = answer['decision'], answer['reason']
    if (answer['card_sha256'] != digest(card) or positive_id(issued_at) < card['displayed_at']
            or decision not in card['choices'] or not isinstance(reason, str) or len(reason) > 2048
            or not all(c.isprintable() or c == '\n' for c in reason)
            or (decision in ('EarlyPivot', 'Reject') and not reason.strip())):
        raise ValueError('invalid HG2 answer or different review')
    return bytes.fromhex(digest({'schema': PURPOSE, 'issued_at': issued_at, 'answer': answer}))


def challenge(owner, brief, request, answer):
    fields(request, {'nonce', 'displayed_at', 'issued_at'}, 'HG2 request')
    card = presentation(owner, brief, request['nonce'], request['displayed_at'])
    return card_challenge(card, request['issued_at'], answer)
