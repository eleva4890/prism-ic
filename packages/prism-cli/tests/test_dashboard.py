"""Read-only projections and loopback API. No live chip, user logs or external services."""
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from adapters.mock import design
from prism_core.canonical import canonical, digest
from prism_core.dac_work import audit
from prism_fixtures import FRONT, commit, create_chip
from prism_runtime.audit import audit_project
from prism_runtime.dashboard import Monitor, Server, queue_sender
from prism_runtime.dashboard_view import empty, project, snapshot
from prism_runtime.gate import gate_check
from prism_runtime.reviews import review_project


class ProjectionTests(unittest.TestCase):
    def test_active_worker_survives_history_eviction(self):
        monitor = Monitor('undine')
        for i in range(40):
            monitor.observe(dict(type='worker', id=f'{i:08x}-0123-4567-89ab-000000000000', role='prism-builder',
                                 state='running' if i == 0 else 'completed'))
        workers = monitor.state()['workers']
        self.assertEqual(len(workers), 32)
        self.assertEqual(workers[0]['state'], 'running')

    def test_worker_projection_is_bounded_and_has_no_authority(self):
        monitor = Monitor('undine')
        for i in range(40):
            monitor.observe(dict(type='worker', id=f'{i:08x}-0123-4567-89ab-000000000000', role='prism-builder',
                                 state='completed', prompt='secret', can_tapeout=True))
        monitor.observe(dict(type='worker', id='x'*36, role='prism-builder', state='running'))
        view = monitor.state()
        self.assertEqual(len(view['workers']), 32)
        self.assertEqual(view['workers'][-1], dict(id='00000027', role='builder', state='completed'))
        self.assertNotIn('secret', json.dumps(view))
        self.assertFalse(view['can_tapeout'])

    def test_checkpoint_event_does_not_carry_a_vote_or_release_work(self):
        monitor = Monitor('undine')
        for status in ('ready_for_checkpoint', 'awaiting_human_signature'):
            monitor.observe(dict(type='checkpoint_status', status=status, commit='b'*40,
                                 approval_mode='trustful', text='do-not-display'))
            state = monitor.state()
            self.assertEqual(state['approval_mode'], 'trustful')
            self.assertEqual(state['states'], {'hg1': status})
            self.assertFalse(state['can_tapeout'])
            self.assertNotIn('do-not-display', json.dumps(state))
        monitor.observe(dict(type='checkpoint_status', status='frozen', commit='b'*40, approval_mode='strict'))
        monitor.observe(dict(type='checkpoint_status', status='ready_for_checkpoint', commit='b'*40, approval_mode='auto'))
        self.assertEqual(monitor.state()['states'], {'hg1': 'awaiting_human_signature'})

    def test_personal_snapshot_is_bound_to_the_report_not_the_current_chip(self):
        subject = {'ci': {'merge_sha': 'a'*40}}
        report = dict(domain='undine', schema='prism.personal-hg1-state/v1', status='ready_for_checkpoint',
                      can_promote=False, can_tapeout=False, g1_frozen=False, work_released=False,
                      subject=subject, subject_sha256=digest(subject))
        self.assertEqual(project('undine', report)['states'], {'hg1': 'ready_for_checkpoint'})
        for mode in ('strict', 'trustful'):
            self.assertEqual(project('undine', dict(report, approval_mode=mode))['approval_mode'], mode)
        with self.assertRaises(ValueError):
            project('undine', dict(report, approval_mode='untrusted label'))
        report['work_released'] = True
        with self.assertRaises(ValueError):
            project('undine', report)
        report['work_released'] = False
        subject['ci']['merge_sha'] = 'b'*40
        with self.assertRaises(ValueError):
            project('undine', report)

    def test_real_mock_outputs_replacement_and_unmatched_build(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            root = folder / 'chip'
            base = create_chip(root)
            for label, fingers, outcome in [('over', 25, 'Fail'), ('pass', 20, 'Pass')]:
                (root / FRONT).write_bytes(canonical(design(fingers)))
                commit(root, label)
                gate_check(root, base, 'W_frontend', output=folder / label)
                path = folder / label / 'GateResult.json'
                view = snapshot('mock', path)
                self.assertEqual(view['states']['work'], 'full · ' + outcome)
                self.assertNotIn('freeze', view['states'])
                self.assertFalse(view['can_tapeout'])
                rows = view['charts'][0]['rows']
                self.assertEqual([r['metric'] for r in rows if r['value'] > r['limit']],
                                 ['i_tx_ua', 'power_uw'] if label == 'over' else [])
                self.assertEqual(snapshot('undine', path)['source'], 'invalid')
            budget = project('mock', audit_project(root))
            self.assertEqual(budget['basis'], 'forecast')
            self.assertEqual(budget['states'], {'budget': 'Pending'})
            review = project('mock', review_project(root, 'hg2_tapeout', 1))
            self.assertEqual(review['states'], {'skeleton': 'Valid', 'freeze': 'frozen', 'work': '0 / 2 Valid',
                                                'budget': 'Unverified', 'hg2': 'blocked'})
            self.assertEqual(review['basis'], 'forecast')
            path.write_bytes((folder / 'over/GateResult.json').read_bytes())
            self.assertEqual(snapshot('mock', path)['source'], 'invalid')
            path.write_text('{"domain":"mock","domain":"undine"}')
            self.assertEqual(snapshot('mock', path)['charts'], [])
            path.unlink()
            self.assertEqual(snapshot('mock', path)['states'], {})

    def test_nominal_never_closes_work_or_physical(self):
        caps = {'static_na': 500000, 'static_nw': 900000}
        plan = {'allocations': {'W_dac': caps}, 'total': caps}
        screen = dict(schema='prism.dac-screen/v1', node='W_dac', domain='undine', work_result='Unverified',
                      result='Pass', can_tapeout=False, pvt={'measured': ['TT'], 'missing': ['SS', 'FF']},
                      physical={'status': 'Unverified'}, budget_audit=audit(plan, 123, 1800))
        report = dict(domain='undine', can_promote=False, node='W_dac', can_tapeout=False, work_released=True,
                      commit_sha='a'*40, freeze_sha256='b'*64, status='measured', screen=screen)
        view = project('undine', report)
        self.assertEqual(view['states'], dict(freeze='frozen', work='measured', budget='Incomplete', physical='Unverified'))
        self.assertEqual(view['pvt'], [1, 2])
        self.assertEqual([r['value'] for r in view['charts'][0]['rows']], [None, 123, 222])
        self.assertFalse(view['can_tapeout'])
        screen['can_tapeout'] = True
        with self.assertRaises(ValueError):
            project('undine', report)

    def test_reference_and_review_filter(self):
        self.assertEqual(empty('undine')['basis'], 'reference')
        facts = dict(domain='undine', recipe='dac4-tran/v1', gate_type='hg1_skeleton', commit_sha='a'*40,
                     budget={'total': {'area_um2': 10, 'static_na': 50, 'static_nw': 90},
                             'allocations': {'W_dac': {'area_um2': 5, 'static_na': 30, 'static_nw': 54}}},
                     private_context='should-not-appear')
        report = dict(domain='undine', gate_type='hg1_skeleton', schema='prism.workflow/v1', facts=facts,
                      facts_sha256=digest(facts), status='blocked', can_promote=False, can_tapeout=False)
        view = project('undine', report)
        self.assertEqual(view['states'], {'hg1': 'blocked', 'skeleton': 'observed'})
        self.assertNotIn('should-not-appear', json.dumps(view))
        facts['commit_sha'] = 'b'*40
        with self.assertRaises(ValueError):
            project('undine', report)
        report['can_tapeout'] = True
        with self.assertRaises(ValueError):
            project('undine', report, live=True)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.sent: list[dict] = []
        self.monitor = Monitor('mock', send=self.sent.append)
        self.server = Server(self.monitor)
        thread = Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path='/api/state', body=None, **headers):
        conn = HTTPConnection(self.server.host, timeout=2)
        try:
            conn.request('POST' if body is not None else 'GET', path, body=body, headers={
                'X-Prism-Session': self.server.token, 'Origin': self.server.origin,
                'Content-Type': 'application/json', **headers})
            response = conn.getresponse()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
            self.assertIn("frame-ancestors 'none'", response.getheader('Content-Security-Policy'))
            return response.status, response.read()
        finally:
            conn.close()

    def test_full_reader_authentication_identity_and_digest(self):
        from prism_runtime.dashboard_documents import publish_documents
        from prism_runtime.progress import _atomic_write_json
        text = '# Test\n' + '資料' * 41000 + '\n## Final'
        manifest = dict(selected_iteration=1, review_dissent_count=15, review_acceptance_sha256='f' * 64)
        ssot = dict(review_dissent=[dict(issue_id=str(i)) for i in range(15)],
                    owner_assumptions=[dict(id=str(i)) for i in range(8)],
                    review_status=dict(mechanical='passed', independent='complete', recommendation='dissent'))
        with TemporaryDirectory() as tmp:
            report = Path(tmp) / 'progress.json'
            self.monitor.report = report
            self.monitor.mode = 'chip'
            doc = dict(domain='chip', schema='prism.chip-progress/v1', can_promote=False, can_tapeout=False,
                       project='test', epoch=1, profile='custom', commit_sha='a' * 40, work_nodes=['W_a'],
                       states={'hg1': 'ready_for_review'}, charts=[], signing={'gate': 'HG1', 'approve_cmd': 'old'})
            route = '/api/dossier/hg1'
            for url in ('/dossier', '/dossier.js', '/dossier.css'):
                self.assertEqual(self.request(url)[0], 200)
            self.assertEqual(self.request(route, **{'X-Prism-Session': ''})[0], 403)
            self.assertEqual(self.request(route + '/../progress.json')[0], 404)
            doc['dossiers'] = {'hg1': text[:48000]}
            _atomic_write_json(report, doc)
            self.assertTrue(json.loads(self.request(route)[1])['partial'])
            publish_documents(report, doc, {'hg1': text}, manifest, ssot, _atomic_write_json)
            _atomic_write_json(report, doc)
            self.assertNotIn('signing', doc)
            self.assertNotIn('Final', self.request()[1].decode())
            result = json.loads(self.request(route)[1])
            self.assertEqual(result['markdown'], text)
            self.assertEqual((len(result['issues']), len(result['owners']), result['summary']['accept_count']), (15, 8, 23))
            for patch in [dict(epoch=2), dict(project='other'), dict(commit_sha='b'*40)]:
                _atomic_write_json(report, {**doc, **patch})
                self.assertEqual(self.request(route)[0], 404)
            original = doc['dossier_index']['hg1']
            for patch in [dict(accept_count=0), dict(acceptance='0'*64), dict(sha256='c'*64), dict(digest='../bad')]:
                _atomic_write_json(report, {**doc, 'dossier_index': {'hg1': {**original, **patch}}})
                self.assertEqual(self.request(route)[0], 404)
            _atomic_write_json(report, doc)
            publish_documents(report, doc.copy(), {'hg1': text + 'v2'}, manifest, ssot, _atomic_write_json)
            self.assertEqual(json.loads(self.request(route)[1])['markdown'], text)
            file = report.with_name(report.name + '.hg1.' + original['digest'] + '.json')
            file.write_text('{}')
            self.assertEqual(self.request(route)[0], 404)
            publish_documents(report, doc, {'hg2': text, 'reviewer_audit': text}, manifest, ssot, _atomic_write_json)
            _atomic_write_json(report, doc)
            for key in ('reviewer_audit', 'hg2'):
                self.assertEqual(json.loads(self.request('/api/dossier/' + key)[1])['markdown'], text)

    def test_commands_are_never_silently_shortened(self):
        from prism_runtime.dashboard_progress import _signing
        for mode in ('strict', 'trustful'):
            full = dict(mode=mode, gate='HG1', approve_cmd='a'*810, reject_cmd='b'*820)
            self.assertEqual(_signing(full), full)
            for flag in [dict(incomplete=True), dict(truncated=True), dict(approve_cmd='a'*18000), dict(approve_cmd='x\ny')]:
                self.assertNotIn('approve_cmd', _signing({**full, **flag}))

    def test_routes_host_token_and_origin(self):
        for path in ('/', '/app.js', '/app.css'):
            status, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertNotIn(self.server.token.encode(), body)
        self.assertIn(b'dag-legend', self.request('/')[1])
        js = self.request('/app.js')[1]
        self.assertIn(b'dagSpec', js)
        self.assertIn(b'drawEdges', js)
        self.assertEqual(self.request('/../cli.py')[0], 404)
        self.assertEqual(self.request(Host='other.example')[0], 403)
        self.assertEqual(self.request(**{'X-Prism-Session': 'other'})[0], 403)
        for headers in ({'Origin': 'null'}, {'Origin': 'http://localhost'}, {'X-Prism-Session': ''}):
            self.assertEqual(self.request('/api/instructions', b'{"text":"test"}', **headers)[0], 403)
        self.assertEqual(self.request('/api/approve', b'{}')[0], 404)
        self.assertFalse(self.sent)

    def test_bounded_instructions_only_receipts_returned(self):
        path = '/api/instructions'
        for bad in ({'text': ' '}, {'text': 'x'*1001}, {'text': '\x1b'}, {'text': 'test', 'target': 'reviewer'}):
            self.assertEqual(self.request(path, canonical(bad))[0], 400)
        self.assertEqual(self.request(path, b' '*8193)[0], 413)
        self.assertEqual(self.request(path, b'{}', **{'Content-Type': 'text/plain'})[0], 400)
        message = canonical({'text': '電力を確認'})
        for _ in range(8):
            self.assertEqual(self.request(path, message)[0], 202)
        self.assertEqual(self.request(path, message)[0], 429)
        key = self.sent[0]['id']
        self.monitor.observe({'type': 'receipt', 'id': key, 'state': 'forwarded'})
        self.assertEqual(self.request(path, message)[0], 202)
        state = json.loads(self.request()[1])
        self.assertEqual(state['receipts'][key], 'forwarded')
        self.assertNotIn('電力を確認', str(state))
        self.assertEqual(Monitor('mock').instruction({'text': 'test'})[0], 409)

    def test_queue_sender_and_undine_readonly_and_trajectory(self):
        with TemporaryDirectory() as directory:
            queue = Path(directory) / 'instructions.jsonl'
            monitor = Monitor('undine')
            monitor.send = queue_sender(queue, monitor)
            status, payload = monitor.instruction({'text': '[To: Reviewer] HG1 の面積マージンを確認'})
            self.assertEqual(status, 202)
            state = monitor.state()
            self.assertTrue(state['chat'])
            self.assertEqual(state['receipts'][payload['id']], 'forwarded')
            records = [json.loads(line) for line in queue.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]['id'], payload['id'])
            self.assertEqual(records[0]['role'], 'Reviewer')
            self.assertEqual(records[0]['text'], 'HG1 の面積マージンを確認')

        base = dict(
            domain='undine', schema='prism.chip-progress/v1', can_promote=False, can_tapeout=False,
            project='GF180MCU Hybrid LDO', profile='gf180mcuD-ldo/v1', commit_sha='a' * 40,
            work_nodes=['W_analog', 'W_digital'], states={'skeleton': 'Valid', 'hg1': 'ready_for_checkpoint', 'freeze': 'unfrozen'},
            basis='allocation', charts=[],
            undine_ui={'url': 'http://127.0.0.1:8788/?readonly=1', 'readonly': True, 'label': 'Undine Read-Only'},
            trajectory=[
                {'ts': '21:10', 'role': 'Architect', 'model': 'google-ai-ultra/gemini-4-carbon',
                 'action': 'HG1 Dossier 生成', 'outcome': 'DONE', 'summary': 'DAG と契約バジェットを確定',
                 'start_s': 0, 'duration_s': 24, 'node': 'hg1'},
                {'ts': '21:14', 'role': 'Oracle', 'model': 'ngspice + Yosys',
                 'action': 'L1 Walking Skeleton', 'outcome': 'PASS', 'summary': 'blockers: 0',
                 'start_s': 24, 'duration_s': 18, 'node': 'skeleton'},
            ],
            workers=[{'id': 'gemini-4', 'role': 'architect', 'state': 'completed', 'node': 'hg1'}],
            spec_margins=[
                {'name': '過渡アンダーシュート', 'unit': 'mV', 'measured': 45, 'target': 80, 'limit': 120,
                 'direction': 'max', 'corner': 'tt/ss/ff', 'status': 'PASS'},
            ],
            waveforms=[
                {'title': '負荷ステップ応答', 'x_label': 'ns', 'y_label': 'mV', 'nominal': 1200,
                 'limit_low': 1080, 'limit_high': 1320, 'points': [[0, 1200], [100, 1155], [400, 1200]]},
            ],
            signing={'gate': 'HG1', 'owner_status': '登録完了 (eleva4890)', 'owner_fingerprint': '4a72281c'},
        )
        view = project('undine', base)
        self.assertEqual(view['project'], 'GF180MCU Hybrid LDO')
        self.assertEqual(view['undine_ui']['url'], 'http://127.0.0.1:8788/?readonly=1')
        self.assertTrue(view['undine_ui']['readonly'])
        self.assertEqual(len(view['trajectory']), 2)
        self.assertEqual(view['trajectory'][0]['duration_s'], 24.0)
        self.assertEqual(view['trajectory'][0]['node'], 'hg1')
        self.assertEqual(view['workers'][0]['node'], 'hg1')
        self.assertEqual(len(view['spec_margins']), 1)
        self.assertEqual(len(view['waveforms']), 1)
        self.assertEqual(view['signing']['owner_status'], '登録完了 (eleva4890)')

        for bad_ui in (
            {'url': 'https://evil.example/', 'readonly': True},
            {'url': 'javascript:alert(1)', 'readonly': True},
            {'url': 'http://127.0.0.1:8788/', 'readonly': False},
        ):
            filtered = project('undine', dict(base, undine_ui=bad_ui))
            self.assertNotIn('undine_ui', filtered)

    def test_chip_progress_projects_validated_xschem_and_drops_malformed(self):
        from prism_core.canonical import canonical
        from prism_runtime.xschem_svg import normalize_xschem_render

        raw_render = {
            'bbox': [-100.5, -50.25, 220.0, 140.75],
            'colors': ['#000000', '#6fcfd9', '#4f6f78', '#cfe3e7', '#8fd6b5', '#e9929a'],
            'lines': [[4, -20.0, 0.0, 20.0, 0.0]],
            'boxes': [[5, -2.5, -2.5, 2.5, 2.5, 1]],
            'polys': [[4, 1, [0.0, 0.0, 10.0, 5.0, 0.0, 10.0]]],
            'arcs': [[4, 10.0, 10.0, 15.0, 0.0, 180.0, 0], [4, 40.0, 10.0, 8.0, 0.0, 360.0, 1]],
            'wires': [[0.0, 0.0, 100.0, 0.0, False, 'VOUT', 'w0'], [50.0, 0.0, 50.0, 60.0, False, '', 'w1']],
            'texts': [{'s': 'MP_A <tag>', 'x': 12.5, 'y': -10.0, 'rot': 1, 'flip': 0, 'size': 10.4,
                       'layer': 3, 'hc': True, 'vc': False, 'bold': True, 'italic': False}],
            'insts': [{'id': 'MP_A'}],
            'missing': [],
        }
        norm = normalize_xschem_render(raw_render, title='ldo_top.sch', scale=10)
        canonical(norm)  # Must contain zero floats.

        base = {
            'schema': 'prism.chip-progress/v1',
            'domain': 'undine',
            'can_promote': False,
            'can_tapeout': False,
            'project': 'GF180MCU Hybrid LDO',
            'profile': 'gf180-ldo/v1',
            'commit_sha': 'a' * 40,
            'work_nodes': ['W_analog', 'W_digital'],
            'states': {'skeleton': 'Valid', 'hg1': 'frozen', 'freeze': 'frozen'},
            'charts': [],
            'xschem': norm,
        }
        view = project('undine', base)
        self.assertEqual(view['xschem']['schema'], 'prism.xschem-svg/v1')
        self.assertEqual(view['xschem']['inst_count'], 1)
        self.assertEqual(len(view['xschem']['wires']), 2)

        for bad_xschem in (
            {'schema': 'prism.xschem-svg/v1', 'scale': 10, 'bbox': [0, 0, 10, 10], 'colors': ['javascript:x']},
            {'schema': 'prism.xschem-svg/v1', 'scale': 10, 'bbox': [10, 0, 0, 10], 'colors': ['#ffffff']},
            {'schema': 'wrong/v1', 'scale': 10, 'bbox': [0, 0, 10, 10], 'colors': ['#ffffff']},
        ):
            filtered = project('undine', dict(base, xschem=bad_xschem))
            self.assertNotIn('xschem', filtered)

        with_ev = project('undine', dict(base, evidence_summary={
            'claims_verified': 7,
            'claims_total': 7,
            'unverified_assumptions': 0,
            'dut_equivalence_ok': True,
            'hard_blockers': 0,
            'pending_checks': 2,
            'near_cliffs': [
                {'name': 'Phase Margin', 'measured': '60.0 deg', 'limit': '>= 50.0 deg',
                 'margin': '+10.0°', 'corner': 'ss/125°C', 'tone': 'warn'},
            ],
            'trials': [
                {'trial_id': 'cand_003_pex', 'work': 'W_analog', 'result': 'Fail',
                 'dut_short': '8c12f4a9b011', 'summary': 'PM 38.5 deg @ 0.1mA',
                 'resolution': 'cand_004_loop2 で解消', 'is_current': False},
                {'trial_id': 'cand_004_loop2', 'work': 'W_analog', 'result': 'Pass',
                 'dut_short': '4f91e073c8a2', 'summary': '45/45 AC PASS',
                 'resolution': '現行候補', 'is_current': True},
            ],
            'regret_summary': {
                'recommended_transition': 'VERIFY_PENDING_CHECKS',
                'dominant_uncertainty': 'coverage_mc',
                'joint_defect_risk_ppm': 130000,
                'stop_loss_points': 131540,
                'verify_net_points': 125000,
                'micro_net_points': -42,
                'meso_net_points': -102,
                'macro_net_points': 62000,
                'rationale': 'Pending Check 完了の情報価値が最大',
            },
        }))
        self.assertFalse(with_ev['can_tapeout'])
        self.assertEqual(with_ev['evidence_summary']['claims_verified'], 7)
        self.assertEqual(with_ev['evidence_summary']['pending_checks'], 2)
        self.assertEqual(
            with_ev['evidence_summary']['regret_summary']['recommended_transition'],
            'VERIFY_PENDING_CHECKS',
        )
        self.assertEqual(with_ev['evidence_summary']['regret_summary']['micro_net_points'], -42)
        self.assertTrue(with_ev['evidence_summary']['dut_equivalence_ok'])
        self.assertEqual(len(with_ev['evidence_summary']['near_cliffs']), 1)
        self.assertEqual(len(with_ev['evidence_summary']['trials']), 2)
        canonical(with_ev['evidence_summary'])
        with self.assertRaises(ValueError):
            project('undine', dict(base, evidence_summary={'claims_verified': -1}))

        # BUG-06 & BUG-07 regression: Direct projection of `prism oracle-dag --json` multi-wave report
        dag_rep = {
            'frozen_commit': 'a' * 40,
            'candidate_commit': 'b' * 40,
            'can_promote': False,
            'can_approve_from_file': False,
            'dag_status': {
                'schema': 'prism.chip-dag-status/v1',
                'epoch': 2,
                'oracle_tree_sha256': 'c' * 64,
                'skeleton_frozen': True,
                'parallel_waves': [['W_analog', 'W_digital', 'W_power'], ['W_top']],
                'can_promote': False,
                'can_tapeout': False,
                'nodes': {
                    'G1_walking_skeleton': {'kind': 'Integration', 'status': 'Valid'},
                    'W_analog': {'kind': 'Work', 'status': 'Valid'},
                    'W_digital': {'kind': 'Work', 'status': 'Valid'},
                    'W_power': {'kind': 'Work', 'status': 'Valid'},
                    'W_top': {'kind': 'Work', 'status': 'Stale'},
                    'A_budget_check': {
                        'kind': 'Check',
                        'status': 'Unverified',
                        'verdict': 'Pending',
                        'allocated': {'area_um2': {'used_ceil': 325000, 'remaining_floor': 315000, 'over': False}},
                        'forecast': {'area_um2': {'used_ceil': 280000, 'remaining_floor': 360000, 'over': False}},
                    },
                    'I_top': {'kind': 'Integration', 'status': 'Unverified'},
                },
            },
        }
        dag_view = project('undine', dag_rep)
        self.assertFalse(dag_view['can_tapeout'])
        self.assertEqual(dag_view['work_waves'], [['W_analog', 'W_digital', 'W_power'], ['W_top']])
        self.assertEqual(dag_view['states']['work'], '3 / 4 Valid')
        self.assertEqual(dag_view['states']['freeze'], 'frozen')
        self.assertEqual(dag_view['integration_label'], 'I_top · 統合')

    def test_progress_emitter_atomic_unfrozen_guard_and_epoch_rollover(self):
        import subprocess
        from prism_runtime.progress import ProgressEmitter, emit_hg2_dossier_progress, write_progress_atomic
        with TemporaryDirectory() as td:
            root = Path(td) / 'chip'
            root.mkdir()
            subprocess.run(['git', '-C', str(root), 'init', '-q', '-b', 'main'], check=True)
            out = Path(td) / 'live' / 'dashboard_progress.json'
            # Unfrozen emitter must NEVER emit Valid/Pass in work or budget states.
            em = ProgressEmitter(
                out,
                chip_root=root,
                project_name='demo-ldo',
                profile='prism.chip-dag-status/v1',
                commit_sha='a' * 40,
                work_nodes=['W_a', 'W_b'],
                work_waves=[['W_a'], ['W_b']],
                critical_path_works=['W_a', 'W_b'],
                epoch=2,
                freeze_verified=False,
            )
            em.start_dag(label_suffix='A_budget_check / I_top → HG2')
            em.mark_work_running('W_a', elapsed_ms=10)
            mid = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(mid['work']['W_a'], 'Running')
            self.assertEqual(mid['states']['freeze'], 'unfrozen')
            self.assertEqual(snapshot('undine', out)['work']['W_a'], 'Running')
            em.mark_work_resolution('W_a', resolution='executed_pass', admitted_ms=10, completed_ms=50, on_critical_path=True)
            em.mark_work_resolution('W_b', resolution='quarantined', admitted_ms=50, completed_ms=50, quarantined_by=['W_a'])
            after_w = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(after_w['work']['W_a'], 'DryRunPass')
            self.assertEqual(after_w['work']['W_b'], 'Quarantined')
            self.assertEqual(after_w['states']['work'], '1 / 2 DryRun')
            # Rejects progress path inside chip repo.
            with self.assertRaises(ValueError):
                write_progress_atomic(root / 'inside.json', after_w, chip_root=root)
            # Epoch 3 rollover clears stale Epoch 2 signing/dossiers while preserving xschem UI context.
            stale = {
                **after_w,
                'signing': {'gate': 'old-ep2-gate'},
                'dossiers': {'hg1': 'old-ep2-hg1'},
            }
            write_progress_atomic(out, stale, chip_root=root)
            em_ep3 = ProgressEmitter(
                out,
                chip_root=root,
                project_name='demo-ldo',
                profile='prism.chip-dag-status/v1',
                commit_sha='b' * 40,
                work_nodes=['W_a', 'W_b'],
                epoch=3,
                freeze_verified=True,
            )
            em_ep3.start_dag()
            ep3_doc = json.loads(out.read_text(encoding='utf-8'))
            self.assertNotIn('signing', ep3_doc)
            self.assertNotIn('dossiers', ep3_doc)
            self.assertEqual(ep3_doc['epoch'], 3)
            # emit_hg2_dossier_progress replaces stale spec_margins and matches dashboard_view schema.
            manifest = {
                'project': 'demo-ldo',
                'candidate_id': 'cand_ep3',
                'parent_hg1': {'epoch': 3},
                'worktree_ref': 'main@' + 'c' * 40,
                'escalation_state': 'READY_WITH_WAIVERS',
                'layer0_ci': {
                    'hg1_freeze_intact': True,
                    'nodes': [{'id': 'W_a', 'can_tapeout': True}, {'id': 'W_b', 'can_tapeout': True}],
                },
                'layer1_reviewer': {'model_id': 'openai-codex/gpt-6.3-astra:high'},
            }
            ssot = {
                'tapeout_allowed': True,
                'hard_blockers': [],
                'pending_checks': [],
                'dut_equivalence_ok': True,
                'derived_scorecard': [
                    {
                        'contract_id': 'C-01', 'metric': 'Phase Margin', 'must_limit': '>= 50.0 deg',
                        'worst_measured': '53.27 deg', 'worst_corner': 'MC N=200', 'margin_text': '+3.3 deg',
                        'passed': True,
                    },
                ],
                'evidence_graph': {'nodes': [{'kind': 'Claim', 'status': 'Verified'}]},
                'loop_posterior': {
                    'decision': {'recommended_transition': 'HOLD_FOR_HUMAN_HG2', 'rationale': 'ok'},
                    'uncertainty': {'dominant_source': 'none', 'joint_defect_risk_ppm': 0},
                    'regret': {'stop_loss_points': 0, 'actions': {}},
                },
            }
            emit_hg2_dossier_progress(out, manifest=manifest, ssot=ssot, audit_md='# audit', review_md='# review')
            hg2_doc = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(hg2_doc['states']['hg2'], 'READY_WITH_WAIVERS')
            self.assertEqual(hg2_doc['spec_margins'][0]['measured'], 53)
            self.assertEqual(snapshot('undine', out)['states']['hg2'], 'READY_WITH_WAIVERS')
            self.assertEqual(list((Path(td) / 'live').glob('.prism-progress-*.tmp')), [])

    def test_chip_mode_empty_state_demo_blocked_reasons_and_banner(self):
        import os
        import subprocess
        from types import SimpleNamespace
        from prism_runtime.dashboard import _format_banner, _resolve_mode_and_report
        from prism_runtime.progress import default_progress_path
        with TemporaryDirectory() as td:
            root = Path(td) / 'ble-chip'
            root.mkdir()
            subprocess.run(['git', '-C', str(root), 'init', '-q', '-b', 'main'], check=True)
            (root / 'prism.json').write_text(json.dumps({
                'schema': 'prism.project/v1',
                'mode': 'chip',
                'ci_sha': 'a' * 40,
                'models': {
                    'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
                    'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
                    'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
                },
            }), encoding='utf-8')
            (root / 'governance').mkdir()
            (root / 'governance/contract.json').write_text(json.dumps({'chip_name': 'ttihp27a-ble-beacon'}), encoding='utf-8')
            (root / 'governance/plan.json').write_text(json.dumps({
                'dag': {'work_nodes': ['W_rf_core', 'W_pll', 'W_pa', 'W_dig', 'W_pmu']},
            }), encoding='utf-8')
            old_state = os.environ.get('PRISM_STATE_DIR')
            os.environ['PRISM_STATE_DIR'] = str(Path(td) / 'state')
            try:
                mode, report, demo, meta = _resolve_mode_and_report(
                    SimpleNamespace(mode=None, root=root, report=None, demo=False)
                )
                self.assertEqual(mode, 'chip')
                self.assertFalse(demo)
                self.assertEqual(report, default_progress_path(root))
                self.assertEqual(meta['project'], 'ttihp27a-ble-beacon')
                self.assertEqual(len(meta['work_nodes']), 5)

                # Empty state never shows DAC fallback allocations!
                mon = Monitor(mode, report, demo=False, project_meta=meta)
                st = mon.state()
                self.assertEqual(st['mode'], 'chip')
                self.assertEqual(st['source'], 'empty')
                self.assertEqual(st['charts'], [])
                self.assertEqual(st['project'], 'ttihp27a-ble-beacon')
                self.assertEqual(st['work_nodes'], ['W_rf_core', 'W_pll', 'W_pa', 'W_dig', 'W_pmu'])

                # Explicit --demo shows reference allocations
                demo_mon = Monitor('undine', demo=True)
                self.assertEqual(demo_mon.state()['basis'], 'reference')
                self.assertTrue(len(demo_mon.state()['charts']) > 0)

                # Friendly banner includes chip name, URL, warning, WSL note, and Ctrl+C
                banner = _format_banner('http://127.0.0.1:44245/#token', st, demo=False)
                self.assertIn('ttihp27a-ble-beacon', banner)
                self.assertIn('http://127.0.0.1:44245/#token', banner)
                self.assertIn('共有しないでください', banner)
                self.assertIn('WSL', banner)
                self.assertIn('Ctrl+C', banner)

                # Blocked reasons project cleanly with AI/Human owner and DAG node jump target
                prog = {
                    'schema': 'prism.chip-progress/v1',
                    'domain': 'chip',
                    'can_promote': False,
                    'can_tapeout': False,
                    'project': 'ttihp27a-ble-beacon',
                    'profile': 'prism.chip-dag-status/v1',
                    'commit_sha': 'a' * 40,
                    'work_nodes': ['W_rf_core', 'W_dig'],
                    'states': {'skeleton': 'Fail', 'hg1': 'pre_hg1', 'freeze': 'unfrozen', 'budget': 'Fail'},
                    'basis': 'allocation',
                    'charts': [],
                    'blocked_reasons': [{
                        'code': 'RESERVE_BELOW_THRESHOLD',
                        'target': 'area_um2',
                        'node': 'budget',
                        'actual': '面積 1.5%',
                        'threshold': '基準 15.0%',
                        'next_action': 'reserve_policy に理由を書く',
                        'owner': 'human',
                    }],
                    'pre_hg1_summary': {
                        'interview_clarity_pct': None,
                        'interview_clarity_permille': None,
                        'interview_skipped': False,
                        'feasibility_verdict': 'FEASIBLE',
                        'ralplan_status': 'MECHANICAL_BLOCKED',
                        'ralplan_iteration': 0,
                        'ralplan_max_iterations': 5,
                        'skeleton_status': 'FAIL',
                        'options_compared': 2,
                        'pre_mortem_bound': 0,
                        'pre_mortem_total': 0,
                        'min_reserve_pct': 1,
                        'min_reserve_permille': 15,
                        'required_reserve_permille': 150,
                        'freeze_allowed': False,
                    },
                }
                view = project('chip', prog)
                self.assertEqual(view['mode'], 'chip')
                self.assertEqual(view['blocked_reasons'][0]['owner'], 'human')
                self.assertIsNone(view['pre_hg1_summary']['interview_clarity_permille'])
                self.assertEqual(view['pre_hg1_summary']['min_reserve_permille'], 15)
            finally:
                if old_state is None:
                    os.environ.pop('PRISM_STATE_DIR', None)
                else:
                    os.environ['PRISM_STATE_DIR'] = old_state

    def test_pre_hg1_pipeline_iterations_interview_detail_and_planning_activity(self):
        # E-01..E-08 projection checks in dashboard_view and Monitor.
        prog = {
            'schema': 'prism.chip-progress/v1',
            'domain': 'chip',
            'can_promote': False,
            'can_tapeout': False,
            'project': 'ttihp27a-ble-beacon',
            'profile': 'prism.chip-dag-status/v1',
            'commit_sha': 'd' * 40,
            'work_nodes': ['W_rf', 'W_dig'],
            'work_waves': [['W_rf', 'W_dig']],
            'dag_label': 'ttihp27a-ble-beacon DAG',
            'integration_label': 'I_ble · 統合',
            'states': {
                'interview': 'skipped',
                'ralplan': 'done',
                'skeleton': 'DryRunPass',
                'hg1': 'READY_TO_FREEZE',
                'freeze': 'unfrozen',
                'budget': 'Pending',
            },
            'basis': 'allocation',
            'charts': [{'label': 'Budget Envelope', 'rows': [{'metric': 'area_um2', 'value': 90000, 'limit': 131620}]}],
            'workers': [
                {'id': 'cr-2', 'role': 'critic', 'state': 'completed', 'node': 'ralplan', 'model': 'openai-codex/gpt-6.3-astra', 'vendor': 'openai'},
            ],
            'pre_hg1_pipeline': {
                'stages': [
                    {'id': 'interview', 'label': '聞き取り（任意）', 'optional': True, 'status': 'skipped'},
                    {'id': 'plan', 'label': '計画（HG1 必須）', 'required': True, 'status': 'done', 'elapsed_s': 14.2, 'repair_retries': 1},
                    {'id': 'evidence', 'label': '機械検査', 'status': 'done', 'elapsed_s': 3.5},
                    {'id': 'challenge', 'label': '反論', 'status': 'done', 'elapsed_s': 8.0},
                    {'id': 'critic', 'label': '監査（別ベンダー）', 'status': 'done', 'elapsed_s': 11.4},
                    {'id': 'consensus', 'label': '合意', 'status': 'done', 'elapsed_s': 0.5},
                    {'id': 'hg1_dossier', 'label': 'HG1 の資料', 'status': 'not_run'},
                ],
                'active_role': {
                    'role': 'challenger',
                    'role_label': '反論役',
                    'model': 'google-ai-ultra/gemini-4-carbon',
                    'vendor': 'google',
                    'iteration': 2,
                    'started_at_ms': 1700000000000,
                    'timeout_ms': 600000,
                    'repair_retries': 1,
                },
            },
            'role_models': {
                'roles': [
                    {'id': 'planner', 'label': '計画役', 'model': 'google-ai-ultra/gemini-4-carbon', 'vendor': 'google', 'configured': True},
                    {'id': 'challenger', 'label': '反論役', 'model': 'google-ai-ultra/gemini-4-carbon', 'vendor': 'google', 'configured': True},
                    {'id': 'critic', 'label': '監査役（別ベンダー）', 'model': 'openai-codex/gpt-6.3-astra', 'vendor': 'openai', 'configured': True},
                ],
                'same_planner_challenger_model': True,
                'warnings': [],
            },
            'interview_detail': {
                'skipped': True,
                'ready_for_ralplan': True,
                'clarity_permille': None,
                'essentials': [
                    {'field': 'pdk', 'label': 'PDK', 'ok': True, 'detail': '確認済'},
                    {'field': 'floorplan', 'label': 'タイル・面積境界', 'ok': True, 'detail': '確認済'},
                    {'field': 'hard_specs', 'label': '必須仕様', 'ok': True, 'detail': '確認済'},
                    {'field': 'budget', 'label': '支出上限', 'ok': True, 'detail': '確認済'},
                ],
            },
            'ralplan_iterations': [
                {
                    'iteration': 1,
                    'status': 'REVISED',
                    'planner': {
                        'model': 'google-ai-ultra/gemini-4-carbon',
                        'vendor': 'google',
                        'adopted_option': 'OPT_B',
                        'adopted_reason': 'keeps reserve',
                        'ruled_out': [{'id': 'OPT_A', 'reason': 'too tight'}],
                        'assumptions': ['[EX-1] Package: No custom ESD'],
                        'pre_mortem': [{'id': 'PM-1', 'scenario': 'ss drop', 'mitigation_ref': 'work_corner:W_rf:ss'}],
                    },
                    'challenger': {
                        'model': 'google-ai-ultra/gemini-4-carbon',
                        'vendor': 'google',
                        'verdict': 'REVISE',
                        'requires_repo_edit': False,
                        'concerns': ['gap in assumption source'],
                    },
                    'critic': {'verdict': 'SKIPPED_CHALLENGER_REVISE'},
                },
                {
                    'iteration': 2,
                    'status': 'CONSENSUS',
                    'planner': {'model': 'google-ai-ultra/gemini-4-carbon', 'adopted_option': 'OPT_B', 'assumptions': ['[EX-1] Verified']},
                    'challenger': {'model': 'google-ai-ultra/gemini-4-carbon', 'verdict': 'PASS', 'requires_repo_edit': False},
                    'critic': {'model': 'openai-codex/gpt-6.3-astra', 'verdict': 'APPROVE', 'requires_repo_edit': False, 'p0_loopholes': [], 'p1_findings': ['minor note']},
                },
            ],
            'trajectory': [
                {'ts': '10:00:00 UTC', 'role': 'Planner', 'action': '開始', 'outcome': 'RUNNING', 'start_s': 0.0, 'duration_s': None, 'node': 'ralplan'},
                {'ts': '10:00:14 UTC', 'role': 'Planner', 'action': '完了', 'outcome': 'DONE', 'start_s': 0.0, 'duration_s': 14.2, 'node': 'ralplan'},
            ],
        }
        v = project('chip', prog)
        self.assertEqual(len(v['pre_hg1_pipeline']['stages']), 7)
        self.assertEqual(v['pre_hg1_pipeline']['active_role']['repair_retries'], 1)
        self.assertEqual(len(v['ralplan_iterations']), 2)
        self.assertEqual(v['ralplan_iterations'][0]['challenger']['concerns'][0], 'gap in assumption source')
        self.assertEqual(v['ralplan_iterations'][0]['planner']['assumptions'][0], '[EX-1] Package: No custom ESD')
        self.assertEqual(v['workers'][0]['node'], 'ralplan')
        self.assertTrue(v['role_models']['same_planner_challenger_model'])
        self.assertTrue(v['interview_detail']['skipped'])
        self.assertEqual(len(v['interview_detail']['essentials']), 4)
        self.assertIsNone(v['trajectory'][0]['duration_s'])
        self.assertEqual(v['trajectory'][1]['duration_s'], 14.2)

        # Live planning_activity event in Monitor (E-06).
        mon = Monitor('chip')
        mon.observe({
            'type': 'planning_activity',
            'active': True,
            'label': '検査と見本を作成中',
            'started_at_ms': 1700000000000,
            'branch': 'feat/ble-plan',
            'commits': 3,
            'changed_files': 2,
        })
        st = mon.state()
        self.assertTrue(st['planning_activity']['active'])
        self.assertEqual(st['planning_activity']['branch'], 'feat/ble-plan')
        self.assertEqual(st['planning_activity']['changed_files'], 2)
