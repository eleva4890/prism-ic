"""Isolated policy inputs. No live target, controller, or authority."""
from copy import deepcopy
from unittest.mock import patch
from hashlib import sha256
import unittest

from adapters.undine import dac
from examples.dac_pvt import plan
from prism_core import assurance, dac_gates, dac_physical, dac_source, decision, gates, hg2, tt_origin
from prism_core.analysis import AXES
from prism_core.canonical import canonical, digest, port_digest
from prism_core.dac_submission import ACTION, ACTION_PDK, PREVIEW_ACTION, PREVIEW_TOOLS, TOOLS, submission_paths
from prism_core.hg1 import YUBIKEY, TRUSTFUL
from prism_runtime.dac_tile import benches, verify_recipe
from prism_runtime.documents import parse_dag, parse_quantities
from prism_runtime.tt_archive import pack
from prism_runtime.tt_origin import caller
from prism_runtime.tt_test import kit
from test_dac_lvs import inspect_archive, simulated_evidence
from test_dac_submission import stream_sample
from test_dac_test import proof
from test_dac_physical import example_mask
from prism_runtime.undine_phase0 import inputs
from test_dac_diagnostics import sample, tile_fixture

OWNER = {'schema': YUBIKEY, 'repo': 'test/dac', 'repo_id': 123,
         'approver': 'owner', 'fingerprint': digest('identity')}
NOW = 1000
TOP = 'tt_um_eleva4890_dac4'


def publication(owner):
    return {'repo': owner['repo'].split('/')[0]+'/isolated-publication', 'repo_id': 456,
            'caller_sha256': sha256(caller(TOP, rehearsal=False)).hexdigest()}


def artifact(owner):
    url = 'https://github.com/'+publication(owner)['repo']
    origin = {'repo': url, 'app': 'custom_gds action', 'commit': '8'*40, 'workflow_url': url+'/actions/runs/41'}
    protected = inputs(dac)
    paths = submission_paths(TOP)
    return {**{path: ('isolated '+key).encode() for key, path in paths.items()},
            paths['verilog']: protected['src/project.v'], paths['info']: protected['info.yaml'],
            paths['docs']: protected['docs/info.md'],
            'tt_submission/commit_id.json': canonical(origin), 'tt_submission/pdk.json': canonical({'PDK': 'sky130A'})}


def sample_source(candidate, build):
    # In-memory observation for the fictional shuttle. Git/Freeze replay has its own temporary repositories.
    return {'schema': 'prism.dac-source/v1', **{k: candidate[k] for k in dac_source.PINS},
            'base_sha': '1'*40, 'request_head': '2'*40, 'hg1_merged_sha': '3'*40, 'request_sha256': digest('request'),
            'contract_sha256': digest('protected'), 'history_sha256': digest('work'), 'recipe_sha256': digest(build),
            'changes': 2, 'merges': 1, 'protected_files': 18,
            'submission': {k: candidate['files'][k] for k in dac_source.SUBMISSION}}


def observed(candidate):
    return {'workflow_id': 301, 'run_number': 3, 'attempt': 1, 'repo_id': candidate['target']['submission']['repo_id'],
            'tree': '9'*40, 'jobs': {'gds': 51, 'precheck': 52}, 'artifact_id': 53,
            'size': len(pack(artifact(candidate)))}


def sample_limits():
    # Fictional values only, unrelated to any shuttle or real acceptance threshold.
    return {key: {'metric': 'peak', 'unit': 'uv', 'maximum': 10,
                  'benches': {case: digest([key, case]) for case in ('low', 'high')}}
            for key in dac_gates.RISK_CHECKS}


def bind_audit(rows, candidate, build, tile, *, verdict='PASS', comment='境界条件を点検'):
    projection = hg2.projection(candidate, build, tile, {k: v for k, v in rows.items() if k != 'review'})
    facts = projection['review_facts_sha256']
    report = {'verdict': verdict, 'axes': dict.fromkeys(AXES, comment),
              'falsification_scenarios': ['startup', 'supply drop', 'crosstalk'],
              'unverified_blind_spots': ['outside model'], 'assertion_candidate': 'check limits'}
    packet = hg2.work_packet(projection['subject_sha256'], projection['integration'], rows)
    request = assurance.review_request(packet, candidate['engine_sha'], candidate['ci_sha'])
    execution = {'run': '10000000-0000-0000-0000-000000000001', 'session': '20000000-0000-0000-0000-000000000002',
                 'model': 'openai-codex/gpt-6.3-astra:high', 'request_sha256': digest(request),
                 'records_sha256': digest(['records', facts, report])}
    bound = digest({'schema': 'prism.work-review/v2', 'facts_sha256': facts, 'report': report, 'execution': execution})
    rows['review'] = {'check': 'review', 'result': 'Fail' if verdict == 'VETO' else 'Pass',
                      'subject_sha256': projection['subject_sha256'], 'evidence_sha256': bound,
                      'facts_sha256': facts, 'audit': report, 'execution': execution}


def negative_receipt(row):
    if row['check'] == 'review':
        report = dict(row['audit'], verdict='VETO')
        bound = digest({'schema': 'prism.work-review/v2', 'facts_sha256': row['facts_sha256'],
                        'report': report, 'execution': row['execution']})
        return dict(row, result='Fail', audit=report, evidence_sha256=bound)
    if row['check'] in dac_gates.RISK_CHECKS:
        measurement = deepcopy(row['measurement'])
        measurement['samples']['high']['value'] += 1
        return dict(row, result='Fail', measurement=measurement, evidence_sha256=digest(measurement))
    return {k: row[k] for k in ('check', 'subject_sha256', 'evidence_sha256')} | {'result': 'Fail'}


def refresh_checks(rows, candidate, build):
    pin = hg2.subject(candidate, build)
    for name, row in rows.items():
        row['subject_sha256'] = pin
        if name != 'review':
            row['evidence_sha256'] = digest([pin, name])
    for key, rule in build.get('risk_limits', {}).items():
        data = {'source_sha256': candidate['tile_sha256'], 'metric': rule['metric'], 'unit': rule['unit'],
                'samples': {case: {'tb_sha256': tb, 'value': 10} for case, tb in rule['benches'].items()}}
        rows[key].update(measurement=data, evidence_sha256=digest(data))
    origin = {'schema': 'prism.dac-submission-origin/v1', **tt_origin.pins(candidate), **observed(candidate),
              'sources_sha256': digest(tt_origin.source_hashes(candidate, TOP))}
    rows['custom_gds'].update(origin=origin, evidence_sha256=digest(origin))
    for name in dac_source.CHECKS:
        source = sample_source(candidate, build)
        rows[name].update(source=source, evidence_sha256=dac_source.evidence(name, source))
    lvs = inspect_archive(simulated_evidence(build), build)
    rows['independent_lvs'].update(lvs=lvs, evidence_sha256=digest(lvs))
    for name in dac_physical.CHECKS:
        mask = example_mask(lvs['gds_sha256'], lvs['extract_sha256'])
        rows[name].update(mask=mask, evidence_sha256=dac_physical.evidence(name, mask))
    precheck = stream_sample(build['contracts'], candidate['files'])
    rows['precheck'].update(inspection=precheck, evidence_sha256=digest(precheck))
    interface = proof(candidate['files'])
    rows['test'].update(interface=interface, evidence_sha256=digest(interface))


def assignment(case):
    ci = case['live']['ci']
    if ci is None:
        return None
    return {'request_sha256': hg2.subject(case['candidate'], case['build']), 'run': ci['run'],
            'attempt': ci['attempt'], 'runner_id': ci['audit']['runner_id']}


def execution(grant, checksum):
    # Construct the wire format independently of the consumer.
    return digest({'schema': 'prism.hg2-execution/v1', 'request': grant['request_sha256'],
                   'run': grant['run'], 'attempt': grant['attempt'], 'runner_id': grant['runner_id'], 'result': checksum})


def sync_execution(case):
    ci = case['live']['ci']
    ci['audit']['execution_sha256'] = execution(assignment(case), ci['result_sha256'])


def fixture(owner=OWNER, *, reference=False, shuttle='ttsky99z'):
    build, probes, meta = plan()
    files = inputs(dac)
    build['floorplan'] = parse_quantities(files['governance/floorplan.yaml'])
    build['dag'] = parse_dag(files['governance/dag.yaml'])
    build['tile_benches'] = benches(build['contracts'])
    spec = build['contracts']
    # Deliberately fictional open shuttle in memory. No changes to a template or a checkout.
    if not reference:
        build['risk_limits'] = sample_limits()
        spec.update(reference_only=False, reference_shuttle=shuttle)
    scope, points = tile_fixture(build, probes, meta, list(map(sample, probes)))
    target = {'submission': publication(owner), 'shuttle': spec['reference_shuttle'], 'template_sha': '1'*40, 'pdk_sha': ACTION_PDK,
              'tools_sha': TOOLS, 'action_sha': ACTION, 'terms_sha256': digest('terms'),
              'slot_sha256': digest('reservation'), 'opens_at': NOW, 'deadline': NOW+100}
    candidate = {'repo': owner['repo'], 'repo_id': owner['repo_id'], 'epoch': 1, 'head': '5'*40,
                 'engine_sha': '6'*40, 'ci_sha': '7'*40, 'design_sha256': digest(scope['design']),
                 'lock_sha256': scope['undine_lock_hash'], 'freeze_sha256': digest('freeze'),
                 'tile_sha256': digest(scope), 'target': target, 'files': {k: digest(k) for k in hg2.FILES}}
    data = artifact(owner)
    candidate.update(artifact_head='8'*40, artifact_run=41)
    candidate['files'].update({k: sha256(data[v]).hexdigest() for k, v in submission_paths(TOP).items()})
    candidate['files']['archive'] = sha256(pack(data)).hexdigest()
    candidate['files']['test'] = sha256(kit(spec, candidate['files'])).hexdigest()
    scope['gds_sha256'] = candidate['files']['gds']
    candidate['tile_sha256'] = digest(scope)
    for point in points:
        point['source_sha256'] = candidate['tile_sha256']
    rows = {k: {'check': k, 'result': 'Pass'} for k in hg2.REQUIRED
            if not reference or k not in dac_gates.RISK_CHECKS}
    refresh_checks(rows, candidate, build)
    tile = {'scope': scope, 'observations': points}
    bind_audit(rows, candidate, build, tile)
    result = hg2.projection(candidate, build, tile, rows)
    ci = {'run': 42, 'attempt': 1, 'repo_id': candidate['repo_id'], 'head': candidate['head'],
          'ci_sha': candidate['ci_sha'], 'conclusion': 'success', 'result_sha256': digest(result),
          'audit': {'workflow_id': 61, 'run_number': 62, 'job_id': 63, 'runner_id': 64,
                    'receipt_job_id': 65}}
    live = {'head': candidate['head'], 'freeze_sha256': candidate['freeze_sha256'],
            'freeze_scope': hg2.freeze_scope(candidate, build), 'latest': [42, 1], 'ci': ci,
            'target': deepcopy(target), 'owner_sha256': digest(owner), 'infeasible': None}
    case = dict(candidate=candidate, build=build, tile=tile, receipts=rows, live=live)
    sync_execution(case)
    return case


def pivot(case):
    case['receipts']['mismatch'] = negative_receipt(case['receipts']['mismatch'])
    del case['receipts']['LVS']
    bind_audit(case['receipts'], case['candidate'], case['build'], case['tile'])
    brief = hg2.assess(**case, now=NOW, grant=assignment(case))
    case['live']['infeasible'] = hg2.counterexample(brief, 'mismatch')


class HG2Tests(unittest.TestCase):
    def setUp(self):
        self.case = fixture()

    def review(self, now=NOW):
        return hg2.assess(**self.case, now=now, grant=assignment(self.case))

    def audit(self, **changes):
        bind_audit(self.case['receipts'], self.case['candidate'], self.case['build'], self.case['tile'], **changes)

    def sync_ci(self):
        inputs = {k: v for k, v in self.case.items() if k != 'live'}
        self.case['live']['ci']['result_sha256'] = digest(hg2.projection(**inputs))
        sync_execution(self.case)

    def assert_stopped(self, state):
        brief = self.review()
        self.assertFalse(brief['can_tapeout'])
        nodes = brief['nodes']
        self.assertEqual([nodes[k]['status'] for k in dac_gates.CHAIN], [state, 'Blocked', 'Blocked'])
        self.assertEqual(nodes['A_budget_check']['reasons'], ['W_dac'])
        self.assertEqual(nodes['I_dac']['reasons'], ['A_budget_check', 'W_dac'])
        for entry in nodes.values():
            self.assertEqual((entry['inputs'], entry['ports'], entry['verification_key']), ({}, {}, None))
        return brief

    def test_obligations_bind_freeze_subject_and_projection_even_if_every_check_passed(self):
        c, build = self.case['candidate'], self.case['build']
        before = hg2.subject(c, build)
        changes = [('REQUIRED', tuple(reversed(hg2.REQUIRED))), ('WATCH_RULES', dict(hg2.WATCH_RULES, new=('PEX',)))]
        for name, checks in changes:
            with self.subTest(field=name), patch.object(hg2, name, checks):
                self.assertNotEqual(hg2.freeze_scope(c, build), self.case['live']['freeze_scope'])
                self.assertNotEqual(hg2.subject(c, build), before)
                self.assertFalse(hg2.active(c, build, self.case['live']))
                with self.assertRaisesRegex(ValueError, 'foreign'):
                    self.review()

    def test_ci_binding_uses_strict_identifiers_and_booleans(self):
        for value in (True, 0, -1, 2**53, '1', 1.0):
            with self.assertRaises(ValueError):
                decision.ci_fresh(value, 2, True, True, True, True, True)
            with self.assertRaises(ValueError):
                decision.ci_fresh(1, value, True, True, True, True, True)
        for slot in range(5):
            facts = [True]*5
            facts[slot] = 1
            self.assertFalse(decision.ci_fresh(1, 2, *facts))

    def test_generation_cannot_double_as_independent_ci_even_after_rerun(self):
        live = self.case['live']
        for attempt in (1, 2):
            live['ci'].update(run=self.case['candidate']['artifact_run'], attempt=attempt)
            live['latest'] = [live['ci']['run'], attempt]
            self.assertEqual(self.assert_stopped('Stale')['blockers'], ['ci_mismatch'])

    def test_publication_identity_is_frozen_and_distinct_from_chip_history(self):
        candidate, build = self.case['candidate'], self.case['build']
        root = hg2.freeze_scope(candidate, build)
        original = hg2.subject(candidate, build)
        project = candidate['target']['submission']
        for field, value in (('repo', 'test/another'), ('repo_id', 457), ('caller_sha256', digest('other'))):
            saved = project[field]
            project[field] = value
            self.assertNotEqual(root, hg2.freeze_scope(candidate, build))
            project[field] = saved
        changed = dict(candidate, artifact_head='c'*40)
        self.assertNotEqual(original, hg2.subject(changed, build))
        self.assertEqual(root, hg2.freeze_scope(changed, build))
        with self.assertRaises(ValueError):
            hg2.subject(dict(candidate, artifact_head=candidate['head']), build)
        for field, value in (('repo', candidate['repo'].upper()), ('repo', candidate['repo']), ('repo', 'other/x'),
                             ('repo', 'test/x?query'), ('repo', 'test/foo.git'), ('repo_id', True),
                             ('repo_id', candidate['repo_id']), ('caller_sha256', '0'*64)):
            saved = project[field]
            project[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                hg2.subject(candidate, build)
            project[field] = saved

    def test_custom_gds_needs_the_origin_of_these_exact_sources_and_bytes(self):
        row = self.case['receipts']['custom_gds']
        original = row['origin']
        self.assertEqual(self.review()['origin_audit'], original)
        for k, bad in (('run', 42), ('head', '5'*40), ('repo', 'test/dac'), ('repo_id', 123),
                       ('workflow_id', False), ('attempt', 2), ('attempt', True), ('artifact_id', 0),
                       ('run_number', 0), ('jobs', {'gds': 1, 'precheck': 1}), ('jobs', {'gds': 4}),
                       ('tree', '0'*40), ('size', -1), ('sources_sha256', digest('foreign sources')),
                       ('license_sha256', digest('foreign')), ('artifact_sha256', digest('other ZIP'))):
            proof = {**original, k: bad}
            row.update(origin=proof, evidence_sha256=digest(proof))
            with self.subTest(field=k), self.assertRaises(ValueError):
                self.sync_ci()
        row.update(origin=original, evidence_sha256=digest('other'))
        with self.assertRaisesRegex(ValueError, 'origin evidence'):
            self.sync_ci()
        del row['origin']
        with self.assertRaisesRegex(ValueError, 'verified check'):
            self.sync_ci()

    def test_ports_are_derived_only_from_matching_current_evidence(self):
        baseline = self.review()
        nodes = baseline['nodes']
        self.assertTrue(all(n['status'] == 'Valid' for n in nodes.values()))
        w, a, i = (nodes[k] for k in dac_gates.CHAIN)
        self.assertEqual(set(w['inputs']), {'C_budget.W_dac', 'C_if.spec', 'C_floorplan.regions'})
        self.assertEqual(w['inputs']['C_if.spec'], port_digest('C_if', 'spec', self.case['build']['contracts']))
        self.assertEqual(w['ports']['budget'], a['inputs']['W_dac.budget'])
        self.assertEqual(w['ports']['voltage'], i['inputs']['W_dac.voltage'])
        self.assertEqual(set(i['ports']), {'status'})
        self.assertEqual(a['ports'], {})
        self.assertEqual(len({n['verification_key'] for n in nodes.values()}), 3)
        snapshot = digest({'projection': baseline['result_sha256'], 'ci': self.case['live']['ci']})
        for key, row in nodes.items():
            self.assertEqual(row['verification_key'], digest({
                'schema': 'prism.dac-verification/v1', 'node': key, 'snapshot': snapshot,
                'inputs': row['inputs'], 'ports': row['ports']}))
        self.case['tile']['observations'].reverse()
        self.assertEqual(baseline, self.review())
        self.case['live']['latest'] = [42, 2]
        self.assert_stopped('Stale')
        self.case['live']['ci']['attempt'] = 2
        self.assert_stopped('Stale')
        sync_execution(self.case)
        renewed = self.review()['nodes']
        for key, original in nodes.items():
            self.assertNotEqual(renewed[key]['verification_key'], original['verification_key'])
            self.assertEqual(renewed[key]['ports'], original['ports'])

    def test_changed_measurements_invalidate_ci_and_update_only_the_affected_port(self):
        def ports():
            return self.review()['nodes']['W_dac']['ports']
        old = ports()
        obs = self.case['tile']['observations']
        obs[0]['measurement']['samples'][0]['idd_na'] -= 1
        self.assert_stopped('Stale')
        self.sync_ci()
        self.assertEqual(self.assert_stopped('Stale')['blockers'], ['review_stale'])
        self.audit()
        self.sync_ci()
        lower = ports()
        self.assertNotEqual(old['budget'], lower['budget'])
        self.assertEqual(old['voltage'], lower['voltage'])
        obs[1]['measurement']['samples'][0]['out_uv'] += 1
        self.assert_stopped('Stale')
        self.audit()
        self.sync_ci()
        self.assertEqual(ports()['budget'], lower['budget'])
        self.assertNotEqual(ports()['voltage'], lower['voltage'])

    def test_every_atomic_check_stops_the_chain_even_with_a_matching_ci_digest(self):
        for key in dac_gates.WORK_CHECKS:
            with self.subTest(check=key):
                checks = self.case['receipts']
                original = checks.pop(key)
                self.sync_ci()
                self.assertEqual(self.assert_stopped('Unverified')['missing'], [key])
                checks[key] = negative_receipt(original)
                self.sync_ci()
                negative = self.assert_stopped('Fail')
                self.assertEqual(negative['budget']['status'], 'Pass')  # numeric comparison remains inspectable
                self.assertEqual(negative['nodes']['W_dac']['reasons'], [key])
                checks[key] = original
        self.case['tile'] = None
        self.sync_ci()
        self.assert_stopped('Unverified')

    def test_missing_ci_changed_subject_and_reference_do_not_export_ports(self):
        pristine = deepcopy(self.case)
        for key in ('ci', 'latest', 'head', 'freeze_scope', 'freeze_sha256', 'target'):
            with self.subTest(key=key):
                self.case = deepcopy(pristine)
                self.case['live'][key] = None
                self.assert_stopped('Unverified' if key == 'ci' else 'Stale')
        self.case = pristine
        self.case['live']['ci']['conclusion'] = 'cancelled'
        self.assert_stopped('Stale')
        self.case = fixture(reference=True)
        self.assert_stopped('Unverified')

    def test_work_and_protected_checks_bind_the_same_git_observation(self):
        checks = self.case['receipts']
        audit = self.review()['source_audit']
        self.assertEqual(audit['head'], self.case['candidate']['head'])
        self.assertNotEqual(checks['write_scope']['evidence_sha256'], checks['protected_inputs']['evidence_sha256'])
        for name in dac_source.CHECKS:
            original = checks[name]
            for field, value in (('history_sha256', digest('different tree')), ('contract_sha256', digest('other')),
                                 ('base_sha', audit['head']), ('recipe_sha256', digest('other')),
                                 ('request_head', '0'*40), ('changes', 0), ('merges', 3), ('merges', True),
                                 ('protected_files', -1), ('submission', {}), ('epoch', True), ('head', '9'*40),
                                 ('engine_sha', '8'*40), ('ci_sha', '4'*40), ('design_sha256', digest('2um')),
                                 ('lock_sha256', digest('other lock')), ('extra', True)):
                source = {**audit, field: value}
                checks[name] = dict(original, source=source, evidence_sha256=dac_source.evidence(name, source))
                with self.subTest(name=name, field=field), self.assertRaises(ValueError):
                    self.sync_ci()
            checks[name] = dict(original, evidence_sha256=digest(audit))
            with self.assertRaisesRegex(ValueError, 'source evidence'):
                self.sync_ci()
            del checks[name]['source']
            with self.assertRaisesRegex(ValueError, 'verified check'):
                self.sync_ci()
            checks[name] = original

    def test_both_git_checks_cannot_rebind_different_submission_bytes(self):
        for field in dac_source.SUBMISSION:
            saved = deepcopy(self.case)
            for name in dac_source.CHECKS:
                row = self.case['receipts'][name]
                row['source']['submission'][field] = digest('foreign')
                row['evidence_sha256'] = dac_source.evidence(name, row['source'])
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'submission inputs'):
                self.sync_ci()
            self.case = saved

    def test_physical_checks_need_actual_matching_proofs_and_the_selected_pdk(self):
        original = self.case['receipts']
        self.assertEqual(self.review()['mask'], original['DRC']['mask'])
        for name, other in (('DRC', 'antenna'), ('antenna', 'DRC')):
            for key, value in (('driver_n_um', 2), ('gds_sha256', digest('alternate')), ('pdk', '9'*40),
                               ('drc_errors', False), ('antenna_errors', 1), ('extract_sha256', digest('new view'))):
                with self.subTest(check=name, field=key):
                    self.case['receipts'] = deepcopy(original)
                    row = self.case['receipts'][name]
                    row['mask'][key] = value
                    row['evidence_sha256'] = dac_physical.evidence(name, row['mask'])
                    with self.assertRaises(ValueError):
                        self.sync_ci()
            self.case['receipts'] = deepcopy(original)
            row = self.case['receipts'][name]
            row['evidence_sha256'] = original[other]['evidence_sha256']
            with self.assertRaisesRegex(ValueError, 'mixed physical'):
                self.review()
            del row['mask']
            with self.assertRaisesRegex(ValueError, 'verified check'):
                self.sync_ci()
        self.case['receipts'] = original
        for name in dac_physical.CHECKS:
            row = original[name]
            row['mask']['extract_sha256'] = digest('other extraction')
            row['evidence_sha256'] = dac_physical.evidence(name, row['mask'])
        with self.assertRaisesRegex(ValueError, 'independent LVS'):
            self.sync_ci()

    def test_digest_alone_or_rehashed_unrelated_streams_cannot_satisfy_precheck(self):
        rows = self.case['receipts']
        row = rows['precheck']
        original = row['inspection']
        audit = self.review()['precheck_audit']
        self.assertEqual(audit['evidence_sha256'], digest(original))
        self.assertEqual(audit['checks_per_stream'], 18)
        self.assertEqual(audit['clear_area']['density'], 'Incomplete')
        for key in ('action_sha', 'tools_sha', 'pdk_sha', 'converter_sha256', 'def_sha256'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                row['inspection'] = dict(original, **{key: 'b'*len(original[key])})
                row['evidence_sha256'] = digest(row['inspection'])
                self.sync_ci()
        for field in ('verilog', 'info', 'lef'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                evidence = deepcopy(original)
                evidence['inputs'][field] = digest('changed')
                row.update(inspection=evidence, evidence_sha256=digest(evidence))
                self.sync_ci()
        for kind in ('gds', 'oas'):
            for change in (lambda r: r['checks'].pop(), lambda r: r['checks'].reverse(),
                           lambda r: r.update(checks=['Magic DRC']*18), lambda r: r.update(sha256=digest('other')),
                           lambda r: r['clear_area'].update(stream_sha256=digest('unrelated')),
                           lambda r: r.update(xml_sha256=digest('stale XML'))):
                evidence = deepcopy(original)
                change(evidence['streams'][kind])
                row.update(inspection=evidence, evidence_sha256=digest(evidence))
                with self.subTest(kind=kind), self.assertRaises(ValueError):
                    self.sync_ci()
        for change in (lambda e: e['geometry'].update(same_coverage=False), lambda e: e['streams'].pop('oas'),
                       lambda e: e['geometry'].update(labels=52)):
            evidence = deepcopy(original)
            change(evidence)
            row.update(inspection=evidence, evidence_sha256=digest(evidence))
            with self.assertRaises(ValueError):
                self.sync_ci()
        row.update(inspection=original, evidence_sha256=digest('other'))
        with self.assertRaisesRegex(ValueError, 'evidence'):
            self.sync_ci()
        del row['inspection']
        with self.assertRaisesRegex(ValueError, 'verified check'):
            self.sync_ci()

    def test_work_area_is_compared_even_if_both_streams_agree(self):
        for layer in ('met1', 'met2', 'met3', 'met4'):
            self.case = fixture()
            scope = self.case['tile']['scope']
            scope['areas']['metal_nm2'][layer] += 1
            self.case['candidate']['tile_sha256'] = digest(scope)
            for point in self.case['tile']['observations']:
                point['source_sha256'] = digest(scope)
            refresh_checks(self.case['receipts'], self.case['candidate'], self.case['build'])
            with self.subTest(layer=layer), self.assertRaisesRegex(ValueError, 'Work area'):
                self.sync_ci()

    def test_shuttle_recipe_swap_and_preview_stop_even_with_a_rebound_subject(self):
        target = self.case['candidate']['target']
        initial = dict(target)
        for field in ('action_sha', 'tools_sha', 'pdk_sha'):
            target.update(initial | {field: 'a'*40})
            refresh_checks(self.case['receipts'], self.case['candidate'], self.case['build'])
            with self.assertRaises(ValueError):
                self.sync_ci()
        target.update(initial | {'action_sha': PREVIEW_ACTION, 'tools_sha': PREVIEW_TOOLS})
        refresh_checks(self.case['receipts'], self.case['candidate'], self.case['build'])
        row = self.case['receipts']['precheck']
        row['inspection'].update(action_sha=PREVIEW_ACTION, tools_sha=PREVIEW_TOOLS)
        for stream in row['inspection']['streams'].values():
            stream['checks'].insert(-2, 'Special CL check')
        row['evidence_sha256'] = digest(row['inspection'])
        with self.assertRaisesRegex(ValueError, 'preview'):
            self.sync_ci()

    def test_lvs_requires_bound_design_environment_and_both_masks(self):
        row = self.case['receipts']['independent_lvs']
        audit = row['lvs']
        self.assertEqual(self.review()['lvs_audit'], audit)
        row['evidence_sha256'] = digest('different')
        with self.assertRaisesRegex(ValueError, 'LVS evidence'):
            self.sync_ci()
        for field, value in (('core_sha256', audit['gds_sha256']), ('driver_n_um', 2), ('driver_n_um', True),
                             ('lock_sha256', digest('foreign')), ('pdk', '1'*40), ('gds_sha256', digest('other')),
                             ('netgen_setup_sha256', digest('changed')), ('archive_sha256', '')):
            with self.subTest(field=field):
                row['lvs'] = {**audit, field: value}
                row['evidence_sha256'] = digest(row['lvs'])
                with self.assertRaises(ValueError):
                    self.sync_ci()
        del row['lvs']
        with self.assertRaisesRegex(ValueError, 'verified check'):
            self.sync_ci()

    def test_test_evidence_is_bound_to_the_verified_interface_and_tile(self):
        review = self.review()
        record = review['test_audit']
        self.assertEqual(record['digital']['grounded_bits'], 24)
        self.assertEqual(record['full_tile']['cases'], 27)
        self.assertEqual(record['full_tile']['source_sha256'], self.case['candidate']['tile_sha256'])
        row = self.case['receipts']['test']
        row['evidence_sha256'] = digest('unrelated')
        with self.assertRaisesRegex(ValueError, 'evidence'):
            self.sync_ci()
        for key in ('test_sha256', 'verilog_sha256'):
            original = row['interface'][key]
            row['interface'][key] = digest('foreign')
            row['evidence_sha256'] = digest(row['interface'])
            with self.assertRaisesRegex(ValueError, 'unbound'):
                self.sync_ci()
            row['interface'][key] = original
        del row['interface']
        with self.assertRaisesRegex(ValueError, 'verified check'):
            self.sync_ci()
        row['result'] = 'Fail'
        self.sync_ci()
        self.assertEqual(self.review()['blockers'], ['test'])
        self.assertIsNone(self.review()['test_audit']['digital'])

    def test_shipment_only_conditions_cannot_authorize_or_erase_physical_checks(self):
        locked = self.review(NOW+100)
        self.assertFalse(locked['can_tapeout'])
        self.assertEqual(locked['nodes'], self.review()['nodes'])
        for k in set(hg2.REQUIRED) - set(dac_gates.WORK_CHECKS):
            row = self.case['receipts'].pop(k)
            self.sync_ci()
            report = self.review()
            self.assertEqual(report['blockers'], [k])
            self.assertTrue(all(r['status'] == 'Valid' for r in report['nodes'].values()))
            self.assertFalse(report['can_tapeout'])
            self.case['receipts'][k] = row

    def test_epoch_placement_limits_and_every_required_graph_edge_are_revalidated(self):
        original = self.case['build']
        candidate = self.case['candidate']
        with self.assertRaises(ValueError):
            hg2.subject(dict(candidate, epoch=2), original)
        for change in (lambda b: b['budget'].update(epoch=True),
                       lambda b: b['budget']['total'].update(static_na=500001),
                       lambda b: b['budget']['total'].update(area_um2=36226),
                       lambda b: b['budget']['allocations']['W_dac'].update(static_nw=899999),
                       lambda b: b['floorplan']['regions_um'].update(W_dac=[20, 12, 1, 1]),
                       lambda b: b['floorplan']['regions_um'].update(W_dac=[42, 12, 120, 200]),
                       lambda b: b['tile_benches'].reverse(),
                       lambda b: b['tile_benches'].pop(),
                       lambda b: b['tile_benches'][0].update(tb_sha256=b['tile_benches'][1]['tb_sha256']),
                       lambda b: b['dag']['nodes'][4]['write_scope'].append('workspace/cells/W_dac/x'),
                       lambda b: b['dag']['nodes'][4].update(level='L2')):
            broken = deepcopy(original)
            change(broken)
            with self.assertRaises(ValueError):
                hg2.subject(candidate, broken)
        for n in range(len(original['dag']['edges'])):
            broken = deepcopy(original)
            broken['dag']['edges'].pop(n)
            with self.subTest(edge=n), self.assertRaises(ValueError):
                hg2.subject(candidate, broken)

    def test_frozen_case_order_and_actual_rebuilt_bench_cannot_be_swapped_together(self):
        frozen = self.case['build']
        before = hg2.freeze_scope(self.case['candidate'], frozen)
        first, second = self.case['tile']['observations'][:2]
        first['tb_sha256'], second['tb_sha256'] = second['tb_sha256'], first['tb_sha256']
        with self.assertRaisesRegex(ValueError, 'testbench'):
            self.sync_ci()
        a, b = frozen['tile_benches'][:2]
        a['tb_sha256'], b['tb_sha256'] = b['tb_sha256'], a['tb_sha256']
        self.assertNotEqual(before, hg2.freeze_scope(self.case['candidate'], frozen))
        with self.assertRaisesRegex(ValueError, 'installed DAC'):
            verify_recipe(frozen)
        self.case = fixture()
        self.case['build']['contracts']['l1']['path_ohm'] -= 1
        with self.assertRaisesRegex(ValueError, 'measurement recipe'):
            verify_recipe(self.case['build'])

    def test_one_square_nanometre_over_work_allocation_invalidates_the_whole_chain(self):
        scope = self.case['tile']['scope']
        for extra in (0, 1):
            work = 24_000_000_000 + extra
            scope['areas'].update(core_nm2=24_000_000_000, work_nm2=work, union_nm2=work+1_000_000)
            self.case['candidate']['tile_sha256'] = digest(scope)
            for item in self.case['tile']['observations']:
                item['source_sha256'] = digest(scope)
            refresh_checks(self.case['receipts'], self.case['candidate'], self.case['build'])
            self.audit()
            self.sync_ci()
            if extra:
                report = self.assert_stopped('Fail')
                self.assertEqual(report['budget']['excess'], ['area_um2.allocation'])
                self.case['live']['infeasible'] = hg2.counterexample(report, 'area_um2.allocation')
                point = hg2.pivot_limit(self.review())
                self.assertEqual((point['unit'], point['worst'] - point['maximum']), ('um2', 1))
                self.case['live']['infeasible'] = None
                self.assertEqual(report['failed'], list(dac_gates.CHAIN))
            else:
                self.assertTrue(self.review()['can_tapeout'])

    def test_gate_kernel_rejects_truthy_nonbooleans(self):
        for bad in (1, 'True', [1], {}, None):
            self.assertFalse(gates.admit(bad, True, ()))
            self.assertFalse(gates.admit(True, bad, ()))
            self.assertFalse(gates.admit(True, True, (True, bad, True)))
            self.assertFalse(decision.tapeout(True, bad))
            self.assertFalse(decision.tapeout(bad, True))

    def test_eligibility_boundaries_reference_and_clock(self):
        self.assertEqual(self.review()['blockers'], [])
        self.assertTrue(self.review()['can_tapeout'])
        self.assertEqual(self.review()['budget']['total']['static_nw']['used_ceil'], 900000)
        self.assertTrue(self.review(NOW+99)['can_tapeout'])
        for now in (NOW-1, NOW+100):
            self.assertEqual(self.review(now)['blockers'], ['shuttle_unavailable'])
        for bad in (False, 0, -1, float(NOW)):
            with self.assertRaises(ValueError):
                self.review(bad)
        self.case = fixture(reference=True)
        self.assertNotIn('risk_limits', self.case['build'])
        self.assertEqual(self.review()['blockers'], ['reference_only', *dac_gates.RISK_CHECKS])
        self.assertEqual(self.review()['risk_measurements'], {})
        self.assertFalse(self.review()['can_tapeout'])

    def test_neither_reference_nor_preview_can_be_relabelled_for_production(self):
        for shuttle in ('ttsky26e', 'ttsky27a'):
            self.case = fixture(shuttle=shuttle)
            self.assertEqual(self.assert_stopped('Unverified')['blockers'], ['reference_only'])
        for key, value in (('die_nm', [161000, 225759]), ('def_sha256', 'b'*64)):
            build = deepcopy(self.case['build'])
            build['contracts'][key] = value
            with self.assertRaisesRegex(ValueError, 'measurement recipe'):
                verify_recipe(build)

    def test_review_is_derived_from_the_five_axes_and_binds_work_only(self):
        for verdict in ('PASS', 'WARN', 'VETO'):
            self.audit(verdict=verdict)
            self.sync_ci()
            brief = self.review()
            self.assertEqual(brief['can_tapeout'], verdict != 'VETO')
            self.assertEqual(brief['review']['audit']['verdict'], verdict)
            if verdict == 'VETO':
                self.assertEqual(self.assert_stopped('Fail')['failed'], ['review'])
                self.assertEqual(hg2.options(brief), ['Reject', 'Hold'])
                self.case['live']['infeasible'] = dict(result_sha256=brief['result_sha256'],
                                                       evidence_sha256=digest('veto'), unassessed=[])
                with self.assertRaisesRegex(ValueError, 'no failed requirement'):
                    self.review()
                self.case['live']['infeasible'] = None
        review = self.case['receipts']['review']
        review['result'] = 'Pass'
        with self.assertRaisesRegex(ValueError, 'bound audit'):
            self.sync_ci()
        review['result'] = 'Fail'
        del review['audit']['axes'][AXES[0]]
        with self.assertRaisesRegex(ValueError, 'audit axes'):
            self.sync_ci()
        self.audit()
        self.case['receipts']['netlist']['evidence_sha256'] = digest('new netlist')
        self.sync_ci()
        self.assertEqual(self.assert_stopped('Stale')['blockers'], ['review_stale'])
        self.audit()
        self.sync_ci()
        self.assertTrue(self.review()['can_tapeout'])

    def test_no_digest_only_review_or_self_closed_watchlist(self):
        checks = self.case['receipts']
        original = checks['review']
        for key in ('review', *('watch.'+k for k in hg2.WATCHLIST), 'tile_area', 'tile_pvt', 'qualified_shuttle'):
            with self.subTest(key=key):
                checks[key] = {k: original[k] for k in ('subject_sha256', 'evidence_sha256', 'result')} | {'check': key}
                with self.assertRaises(ValueError):
                    self.sync_ci()
                del checks[key]
                checks['review'] = original
        brief = self.review()
        self.assertEqual(list(brief['watchlist']), list(hg2.WATCHLIST))
        for key, risk in brief['watchlist'].items():
            self.assertEqual(risk['status'], 'Pass')
            for label in risk['requires']:
                if label not in checks:
                    continue
                with self.subTest(key=key, label=label):
                    original = checks.pop(label)
                    self.sync_ci()
                    missing = self.review()['watchlist'][key]
                    self.assertEqual(missing['status'], 'Unverified')
                    self.assertIn(label, missing['missing'])
                    checks[label] = negative_receipt(original)
                    self.sync_ci()
                    rejected = self.review()['watchlist'][key]
                    self.assertEqual(rejected['status'], 'Fail')
                    self.assertIn(label, rejected['failed'])
                    checks[label] = original
        self.sync_ci()
        self.assertEqual(self.review(NOW+100)['watchlist']['shuttle_requalification']['missing'], ['qualified_shuttle'])
        self.case['tile'] = None
        self.sync_ci()
        risks = self.review()['watchlist']
        self.assertEqual(risks['PVT']['missing'], ['tile_pvt'])
        self.assertEqual(risks['placement_DRC_LVS_PEX']['missing'], ['tile_area'])

    def test_limit_is_frozen_and_all_samples_must_match_unit_source_and_bench(self):
        build, checks = self.case['build'], self.case['receipts']
        limits = build['risk_limits']
        prior = self.review()
        for key in dac_gates.RISK_CHECKS:
            row = checks[key]
            self.assertEqual(prior['risk_measurements'][key]['cases'], ['high', 'low'])
            for change in (lambda data: data.update(unit='mv'), lambda data: data.update(metric='other'),
                           lambda data: data.update(source_sha256=digest('new tile')),
                           lambda data: data['samples'].pop('low'),
                           lambda data: data['samples']['low'].update(tb_sha256=limits[key]['benches']['high']),
                           *(lambda data, v=v: data['samples']['low'].update(value=v) for v in (True, -1, 11))):
                data = deepcopy(row['measurement'])
                change(data)
                checks[key] = dict(row, measurement=data, evidence_sha256=digest(data))
                with self.assertRaises(ValueError):
                    self.sync_ci()
            checks[key] = negative_receipt(row)
            self.sync_ci()
            failed = self.review()
            self.assertEqual(failed['failed'], [key])
            self.assertFalse(failed['can_tapeout'])
            self.assertEqual(failed['nodes']['I_dac']['status'], 'Valid')
            self.assertEqual(failed['risk_measurements'][key]['worst'], 11)
            checks[key] = row
        self.sync_ci()
        for change in (lambda r: r.update(maximum=True), lambda r: r.update(benches={}),
                       lambda r: r['benches'].update(low=build['tile_benches'][0]['tb_sha256'])):
            build['risk_limits'] = deepcopy(limits)
            change(build['risk_limits']['mismatch'])
            with self.assertRaises(ValueError):
                hg2.subject(self.case['candidate'], build)
        del build['risk_limits']
        self.assertNotEqual(prior['subject_sha256'], hg2.subject(self.case['candidate'], build))
        for risk in dac_gates.RISK_CHECKS:
            with self.assertRaisesRegex(ValueError, 'unfrozen'):
                hg2.projection(self.case['candidate'], build, None, {
                    risk: dict(checks[risk], subject_sha256=hg2.subject(self.case['candidate'], build))})

    def test_card_tampering_cannot_hide_a_veto_or_missing_risk(self):
        for change in (lambda b: b['review']['audit'].update(verdict='VETO'),
                       lambda b: b['watchlist']['PVT'].update(requires=[]),
                       lambda b: b['checks'].pop('tile_pvt'),
                       lambda b: b.update(review_facts_sha256=digest('newer'))):
            card = deepcopy(hg2.presentation(OWNER, self.review(), digest('salt'), NOW))
            change(card['brief'])
            with self.assertRaises(ValueError):
                hg2.validate_card(card)

    def test_missing_failed_and_mixed_checks(self):
        rows = self.case['receipts']
        for key in hg2.REQUIRED:
            with self.subTest(check=key):
                row = rows.pop(key)
                self.assertIn(key, self.review()['missing'])
                rows[key] = negative_receipt(row)
                self.assertIn(key, self.review()['failed'])
                rows[key] = row
        original = rows['DRC']
        for change in ({'check': 'LVS'}, {'subject_sha256': digest('elsewhere')},
                       {'result': True}, {'result': 'WARN'}, {'evidence_sha256': '0'*64}):
            rows['DRC'] = original | change
            with self.assertRaises(ValueError):
                self.review()

    def test_separate_gate_checks_do_not_trust_status_flags(self):
        local = self.case
        local['receipts']['review']['evidence_sha256'] = digest('other report')
        with self.assertRaisesRegex(ValueError, 'bound audit'):
            self.review()
        self.audit(comment='new report')
        self.assertEqual(self.review()['blockers'], ['ci_mismatch'])
        local['live']['ci']['conclusion'] = 'cancelled'
        self.assertFalse(self.review()['can_tapeout'])
        local['live']['can_tapeout'] = True
        with self.assertRaises(ValueError):
            self.review()
        self.case = fixture()
        self.case['live']['ci']['conclusion'] = 'cancelled'
        self.assertEqual(self.review()['blockers'], ['ci_mismatch'])
        self.case = fixture()
        self.case['build']['contracts']['post_hg1']['physical'].remove('density')
        with self.assertRaises(ValueError):
            self.review()

    def test_tile_and_budget_are_recomputed(self):
        tile = self.case['tile']
        tile['observations'].reverse()
        self.assertTrue(self.review()['can_tapeout'])
        tile['observations'][0]['measurement']['samples'][0]['idd_na'] += 1
        brief = self.review()
        self.assertEqual(brief['budget']['total']['static_nw']['used_ceil'], 900001)
        for key in brief['budget']['excess']:
            with self.subTest(key=key):
                self.case['live']['infeasible'] = hg2.counterexample(brief, key)
                point = hg2.pivot_limit(self.review())
                self.assertEqual(point['cases'], brief['budget']['worst'][key.split('.')[1]]['cases'])
                self.assertGreater(point['worst'], point['maximum'])
        self.case['live']['infeasible'] = None
        self.assertEqual(brief['failed'], ['W_dac', 'A_budget_check', 'I_dac'])
        self.assertIn('ci_mismatch', brief['blockers'])
        tile['observations'].pop()
        with self.assertRaises(ValueError):
            self.review()
        self.case['tile'] = None
        self.assertEqual(self.review()['missing'], ['W_dac', 'A_budget_check', 'I_dac'])

    def test_bind_all_files_scope_and_live_pins(self):
        for path in hg2.FILES:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.case = fixture()
                self.case['candidate']['files'][path] = digest('replacement')
                self.review()
        for key in ('design_sha256', 'lock_sha256', 'tile_sha256'):
            with self.assertRaises(ValueError):
                self.case = fixture()
                self.case['candidate'][key] = digest('replacement')
                self.case['receipts'] = {}
                self.review()
        self.case = fixture()
        original = self.case['live']
        for key in original['target']:
            target = dict(original['target'], **{key: None})
            self.case['live'] = dict(original, target=target)
            self.assertFalse(self.review()['can_tapeout'])
        for key in ('head', 'freeze_sha256', 'freeze_scope', 'latest', 'ci', 'target'):
            self.case['live'] = dict(original, **{key: None})
            self.assertFalse(self.review()['can_tapeout'])
        for key in ('head', 'ci_sha', 'result_sha256', 'repo_id', 'run', 'attempt', 'conclusion'):
            self.case['live'] = dict(original, ci=dict(original['ci'], **{key: 2}))
            self.assertIn('ci_mismatch', self.review()['blockers'])
        self.case['live'] = dict(original, latest=[42, True])
        self.assertIn('ci_mismatch', self.review()['blockers'])

    def test_pivot_needs_bound_counterexample_and_complete_gap_list(self):
        pivot(self.case)
        self.assertFalse(self.review()['can_tapeout'])
        self.assertEqual(self.review()['failed'], ['mismatch'])
        self.assertEqual(self.review()['missing'], ['LVS'])
        self.case['live']['infeasible']['unassessed'] = []
        with self.assertRaises(ValueError):
            self.review()

    def test_counterexample_requires_bound_numerical_failure_on_both_endpoints(self):
        pivot(self.case)
        brief = self.review()
        card = hg2.presentation(OWNER, brief, digest('nonce'), NOW)
        for field, value in [('result_sha256', digest('other')), ('evidence_sha256', digest('unrelated')),
                             ('check', 'density'), ('check', 'switch_pad_glitches'), ('unassessed', []),
                             ('unassessed', ['LVS', 'LVS'])]:
            altered = deepcopy(card)
            altered['brief']['live']['infeasible'][field] = value
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError):
                    hg2.validate_card(altered)
                with self.assertRaises(ValueError):
                    hg2.assess(**dict(self.case, live=altered['brief']['live']), now=NOW, grant=assignment(self.case))
        altered = deepcopy(card)
        altered['brief']['subject_sha256'] = digest('changed subject')
        with self.assertRaises(ValueError):
            hg2.pivot_limit(altered['brief'])
        for field, value in [('maximum', 11), ('worst', 10), ('unit', 'nA'), ('cases', ['low'])]:
            altered = deepcopy(card)
            altered['brief']['risk_measurements']['mismatch'][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                hg2.validate_card(altered)
        self.case = fixture()
        self.case['receipts']['density'] = negative_receipt(self.case['receipts']['density'])
        fail = self.review()
        self.assertIn('density', fail['failed'])
        for key in ('density', 'mismatch', 'review', 'allocation.static_na'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                hg2.counterexample(fail, key)

    def test_counterexample_boundaries(self):
        for value in [0, 1, 2**53 - 2]:
            self.assertFalse(decision.violation(True, value, value))
            self.assertTrue(decision.violation(True, value + 1, value))
            self.assertFalse(decision.violation(False, value + 1, value))
        for bad in [True, False, -1, None, '2', 2.0, 2**53]:
            self.assertFalse(decision.violation(True, bad, 0))
            self.assertFalse(decision.violation(True, 3, bad))
        self.assertFalse(decision.violation(1, 2, 1))

    def test_signature_purpose_scope_and_answer(self):
        brief = self.review()
        card = hg2.presentation(OWNER, brief, digest('nonce'), NOW)
        answer = {'decision': 'Ship', 'reason': '', 'card_sha256': digest(card)}
        request = {'nonce': card['nonce'], 'displayed_at': NOW, 'issued_at': NOW}
        signed = hg2.challenge(OWNER, brief, request, answer)
        for alt in (dict(answer, decision='Hold'), dict(answer, reason='new')):
            self.assertNotEqual(signed, hg2.challenge(OWNER, brief, request, alt))
        self.assertEqual(signed, hg2.card_challenge(card, NOW, answer))
        self.assertNotEqual(signed, hg2.challenge(OWNER, brief, dict(request, issued_at=NOW+1), answer))
        for changed in (dict(card, nonce=digest('other')), dict(card, displayed_at=NOW-1),
                        dict(card, approver='other'), dict(card, fingerprint=digest('different')),
                        dict(card, choices=['Ship']), dict(card, brief=dict(brief, checks={})),
                        dict(card, brief=dict(brief, missing=['density']))):
            with self.assertRaises(ValueError):
                hg2.card_challenge(changed, NOW, answer)
        with self.assertRaises(ValueError):
            hg2.challenge(OWNER, brief, dict(request, nonce=digest('other')), answer)
        for invalid in (dict(request, issued_at=True), dict(request, nonce=''), dict(request, extra=0)):
            with self.assertRaises(ValueError):
                hg2.challenge(OWNER, brief, invalid, answer)
        with self.assertRaises(ValueError):
            hg2.challenge(dict(OWNER, schema=TRUSTFUL), brief, request, answer)
        for choice in ('Approve', 'Reject', 'EarlyPivot', 'Revoke'):
            with self.assertRaises(ValueError):
                hg2.challenge(OWNER, brief, request, dict(answer, decision=choice))
        for flag in (False, None, 1, 'true'):
            self.assertIsNone(decision.effect('Ship', True, False, flag))
            self.assertIsNone(decision.effect('Ship', flag, False, True))
            self.assertIsNone(decision.effect('EarlyPivot', False, flag, True))

    def test_review_scope_evidence_and_reason(self):
        brief = self.review()
        self.assertEqual(set(brief['checks']), {*hg2.REQUIRED, 'tile_pvt', 'tile_area', 'qualified_shuttle'})
        self.assertEqual(brief['electrical']['nominal'], ['tt', 1800, 27])
        self.assertEqual(brief['electrical']['failures'], [])
        self.assertEqual(brief['electrical']['margins']['max_static_na'], 100000)
        self.assertEqual(brief['budget']['allocation']['static_na']['remaining_floor'], 0)
        card = hg2.presentation(OWNER, brief, digest('nonce'), NOW)
        answer = {'decision': 'Reject', 'reason': '負荷を確認\n再測定', 'card_sha256': digest(card)}
        self.assertEqual(len(hg2.card_challenge(card, NOW, answer)), 32)
        for reason in ('', '   ', 'x'*2049, 'a\x00b', 'a\u202eb', 'a\x1b[1m', True):
            with self.assertRaises(ValueError):
                hg2.card_challenge(card, NOW, dict(answer, reason=reason))
        with self.assertRaises(ValueError):
            hg2.card_challenge(card, NOW-1, answer)
        with self.assertRaises(ValueError):
            hg2.card_challenge(card, NOW, dict(answer, card_sha256=digest('another screen')))

    def test_only_exact_current_ship_releases(self):
        expected = decision.file_digests({'archive': b'submission', 'test': b'test', 'lvs': b'evidence'})
        inputs = {'current': True, 'expected': expected, 'actual': dict(expected)}
        self.assertTrue(decision.release('Ship', True, False, True, **inputs))
        for value in (False, None, 1, 'true'):
            for key in inputs:
                self.assertFalse(decision.release('Ship', True, False, True, **(inputs | {key: value})))
        for key in expected:
            changed = dict(expected, **{key: digest('other')})
            self.assertFalse(decision.release('Ship', True, False, True, **(inputs | {'actual': changed})))
        for d in (*decision.DECISIONS[1:], 'Unknown'):
            self.assertFalse(decision.release(d, True, False, True, **inputs))
