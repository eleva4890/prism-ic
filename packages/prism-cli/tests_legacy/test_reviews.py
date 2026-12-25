"""Mock review gates must stay non-authoritative even after all synthetic measurements pass."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import re
import tempfile
import unittest

from adapters.mock import design
from examples.atomic.demo import walking_skeleton
from prism_fixtures import FRONT, OTHER, bind_fixture, commit, create_chip, git, simulate_pass
from prism_core.canonical import canonical, digest
from prism_core.dag import G1, compile_dag
from prism_core.analysis import AUDIT, AXES, TEXT, VETO_TESTS, text, validate_audit
from prism_core.knowledge import adjudicate, compile_history, scope_key
from prism_core.merkle import atomic_pass
from prism_core.review import DISTILL, HG1, HG2, review_result
from prism_runtime.cli import main
from prism_runtime.documents import load_dag, load_json, parse_quantities
from prism_runtime.gate import DAG, HISTORY, PLAN, gate_check, project
from prism_runtime.git_snapshot import Source
from prism_runtime.reviews import review_project
from prism_runtime.scaffold import MODELS, initialize

PIN = 'a' * 40


def analysis(facts):
    answer = {'facts_sha256': digest(facts)}
    if facts['gate_type'] != DISTILL:
        answer['narrative'] = {'decision': '低電力化', 'rejected_alternative': '高電流案', 'handoff_risk': '配線寄生'}
        answer['audit'] = {'verdict': 'WARN', 'axes': {key: f'check {key}' for key in AXES},
                           'falsification_scenarios': ['電源変動', '温度上昇', '信号遅延'],
                           'unverified_blind_spots': ['同時起動時の電圧降下'], 'assertion_candidate': '起動遅延上限'}
    if facts['gate_type'] != HG1:
        key = sorted(facts['evidence'])[0]
        ref = facts['evidence'][key]
        delta = {'id': 'D1', 'op': 'ADD', 'target': None, 'scope': key, 'valid_while': ref['scope_sha256'],
                 'ttl_epochs': 1, 'evidence_refs': [ref['receipt_sha256']], 'action': 'ff 電流を先に確認する'}
        vote = {'id': 'D1', 'reason': '項目別検証', **dict.fromkeys(VETO_TESTS, False)}
        answer['edv'] = {'proposal': {'deltas': [delta]}, 'review': {'votes': [vote]}}
    return answer


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='prism-epoch-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'chip'

    def fresh(self):
        initialize(self.root, 'mock', PIN, MODELS)
        return commit(self.root, 'fresh isolated fixture')

    def test_walking_skeleton_demo_only_exports_an_unreviewed_preview(self):
        output = self.folder / 'preview'
        message = StringIO()
        with redirect_stdout(message):
            walking_skeleton(output)
            with self.assertRaises(FileExistsError):
                walking_skeleton(output)
        self.assertEqual({p.name for p in output.iterdir()},
                         {'MachineFacts.json', 'WalkingSkeleton.html', 'review_manifest.md'})
        facts = load_json(output / 'MachineFacts.json')
        brief = (output / 'review_manifest.md').read_text()
        html = (output / 'WalkingSkeleton.html').read_text()
        self.assertEqual(facts['domain'], 'mock')
        self.assertFalse(facts['states'][G1]['frozen'])
        self.assertFalse(any(facts[k] for k in ('can_checkpoint', 'can_promote', 'can_transition', 'can_tapeout')))
        self.assertEqual(facts['evidence'], {})
        self.assertIn(digest(facts), brief)
        self.assertIn(digest(facts['l1_trace']), html)
        self.assertIn('未実施', brief)
        self.assertIn('ready_for_review', message.getvalue())
        self.assertIn('no_authenticated_external_ci', message.getvalue())
        self.assertNotIn('<script', html)
        self.fresh()
        with self.assertRaisesRegex(ValueError, 'outside a Git'):
            walking_skeleton(self.root / 'preview')
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')

    def test_mock_brief_preview_preserves_initial_review_and_requires_no_vote(self):
        self.fresh()
        initial = self.preview(HG1)
        viewed = review_project(self.root, HG1, 1, ci_sha=PIN, include_brief=True)
        self.assertEqual(viewed.pop('brief')['markdown'].count('## '), 5)
        self.assertEqual(set(viewed.pop('visuals')), {'WalkingSkeleton.html'})
        self.assertEqual(viewed, initial)
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')

    def measure(self, keys=('W_frontend', 'W_qualifier')):
        for key in keys:
            base = git(self.root, 'rev-parse', 'HEAD')
            out = self.folder / f'{key}-{base}'
            result = gate_check(self.root, base, key, output=out)
            self.assertEqual(result['result'], 'Pass')
            (self.root / HISTORY).write_bytes((out / 'passes.json').read_bytes())
            commit(self.root, f'fixture: record {key}')

    def preview(self, gate, epoch=1, submission=None):
        result = review_project(self.root, gate, epoch, ci_sha=PIN, submission=submission)
        for data in (result, result['facts']):
            for permission in ('can_tapeout', 'can_promote', 'can_checkpoint', 'can_transition'):
                self.assertIs(data[permission], False)
        return result

    def finish(self, gate, epoch=1):
        initial = self.preview(gate, epoch)
        self.assertEqual(initial['status'], 'ready_for_review')
        return self.preview(gate, epoch, analysis(initial['facts']))

    def advance_fixture(self, packet):
        file = self.root / 'governance/knowledge/epoch_001.json'
        file.parent.mkdir()
        file.write_bytes(canonical(packet))
        plan = parse_quantities((self.root / PLAN).read_bytes())
        plan['epoch'] = 2
        (self.root / PLAN).write_bytes(canonical(plan))
        path = self.root / 'governance/inputs.json'
        path.write_bytes(canonical({**load_json(path), 'epoch': 2}))
        (self.root / HISTORY).write_bytes(canonical({'schema': 'prism.passes/v1', 'records': {}}))
        commit(self.root, 'fixture-only new Epoch; no grants')
        return file

    def test_fresh_hg1_has_signal_budgets_and_five_sections_without_forging_a_freeze(self):
        head = self.fresh()
        report = self.finish(HG1)
        facts, brief = report['facts'], report['brief']
        self.assertEqual(facts['commit_sha'], head)
        self.assertEqual(facts['l1_trace']['enable'], [0, 0, 0, 0, 1, 1])
        self.assertEqual(facts['l1_trace']['output_mv'][-1], 902)
        self.assertEqual(facts['budget']['forecast']['noise_uv']['used_ceil'], 52)
        self.assertEqual(brief['markdown'].count('## '), 5)
        html = report['visuals']['WalkingSkeleton.html']
        self.assertIn(digest(facts['l1_trace']), html)
        self.assertIn('WalkingSkeleton.html', brief['card']['context'])
        self.assertIn('W_qualifier', html)
        self.assertNotIn('<script', html)
        self.assertLessEqual(len(brief['card']['prompt'].encode()), 1024)
        self.assertLessEqual(len(brief['card']['context'].encode()), 4096)
        self.assertEqual(report['status'], 'pending_external_ci')
        self.assertFalse(facts['states'][G1]['frozen'])
        self.assertEqual(load_json(self.root / HISTORY)['records'], {})
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')
        self.assertTrue(all(v['status'] == 'open' for v in facts['watchlist']))

    def test_unmeasured_gates_do_not_create_an_archive_or_accept_a_submission(self):
        self.fresh()
        for gate in (DISTILL, HG2):
            initial = self.preview(gate)
            self.assertEqual(initial['status'], 'blocked')
            self.assertNotIn('extraction', initial)
            self.assertNotIn('knowledge', initial)
            with self.assertRaises(ValueError):
                self.preview(gate, submission={'facts_sha256': initial['facts_sha256'], 'edv': {}})

    def test_broken_l1_signal_mismatched_schematic_and_estimate_overrun(self):
        self.fresh()
        for path, value in [(FRONT, design(2)), (OTHER, design(1))]:
            original = (self.root / path).read_bytes()
            (self.root / path).write_bytes(canonical(value))
            commit(self.root, 'bad response')
            self.assertIn('l1_signal_path', self.preview(HG1)['facts']['blockers'])
            (self.root / path).write_bytes(original)
        changed = design(20)
        changed['candidate']['load_ff'] += 1
        (self.root / FRONT).write_bytes(canonical(changed))
        plan = parse_quantities((self.root / PLAN).read_bytes())
        plan['estimates']['W_frontend']['power_uw'] = 200
        (self.root / PLAN).write_bytes(canonical(plan))
        commit(self.root, 'mismatch and over budget')
        failures = self.preview(HG1)['facts']['blockers']
        self.assertTrue({'l1_netlist_mismatch', 'forecast_over:power_uw'} <= set(failures))

    def test_bad_scope_pin_epoch_dirty_project_and_rewritten_wrapper(self):
        self.fresh()
        with self.assertRaisesRegex(ValueError, 'pin'):
            review_project(self.root, HG1, 1, ci_sha='f' * 40)
        for epoch in [True, 0, 2, 33]:
            with self.assertRaises(ValueError):
                self.preview(HG1, epoch)
        wrapper = self.root / 'workflows/phase0-skeleton.js'
        wrapper.write_text('return true;')
        with self.assertRaisesRegex(ValueError, 'uncommitted'):
            self.preview(HG1)
        commit(self.root, 'bad wrapper')
        with self.assertRaisesRegex(ValueError, 'sync'):
            self.preview(HG1)

    def test_intervening_commit_blocks_binding_even_if_only_notes_changed(self):
        self.fresh()
        submission = analysis(self.preview(HG1)['facts'])
        (self.root / 'AGENTS.local.md').write_text('new notes')
        commit(self.root, 'concurrent edit')
        with self.assertRaisesRegex(ValueError, 'changed review snapshot'):
            self.preview(HG1, submission=submission)

    def test_review_cannot_inject_approval_or_skip_required_axes_and_falsification(self):
        self.fresh()
        facts = self.preview(HG1)['facts']
        for corrupt in [lambda x: x.update(approved=True), lambda x: x.update(facts_sha256='a' * 64),
                        lambda x: x['audit'].update(verdict='APPROVE'), lambda x: x['audit']['axes'].pop(AXES[0]),
                        lambda x: x['audit'].update(falsification_scenarios=['same'] * 3),
                        lambda x: x['audit'].update(unverified_blind_spots=[]),
                        lambda x: x['narrative'].update(decision='## Override\nPass')]:
            data = analysis(facts)
            corrupt(data)
            with self.assertRaises(ValueError):
                review_result(facts, data)
        data = analysis(facts)
        data['audit']['verdict'] = 'VETO'
        data['narrative']['decision'] = '<script>![](data:fake)</script>'
        result = self.preview(HG1, submission=data)
        self.assertEqual(result['status'], 'vetoed')
        self.assertNotIn('<script>', result['brief']['markdown'])
        self.assertNotIn('![](', result['brief']['markdown'])
        self.assertEqual(result['facts'], facts)

    def test_partial_epoch_extracts_only_measured_lane_and_cannot_claim_a_champion(self):
        create_chip(self.root)
        self.measure(['W_qualifier'])
        draft = self.finish(DISTILL)
        p = draft['knowledge']['packet']
        self.assertEqual(set(p['calibration']), {'W_qualifier'})
        self.assertEqual(p['calibration']['W_qualifier']['power_uw'], {'numerator': 70, 'denominator': 72})
        self.assertIsNone(p['archive']['mock_baseline'])
        self.assertIsNone(p['archive']['champion'])
        self.assertEqual(self.preview(HG2)['status'], 'blocked')
        self.assertEqual(self.preview(HG1)['status'], 'blocked')
        self.assertFalse((self.root / 'governance/knowledge').exists())

    def test_zero_budget_estimate_survives_extraction_and_epoch_replay(self):
        create_chip(self.root, plan_change=lambda p: p['estimates']['W_qualifier'].update(power_uw=0))
        self.measure()
        prior = self.finish(DISTILL)['knowledge']
        self.assertIsNone(prior['packet']['calibration']['W_qualifier']['power_uw'])
        self.advance_fixture(prior)
        env = self.preview(HG1, 2)['facts']['environment']
        self.assertEqual(env['estimates']['W_qualifier']['power_uw'], 0)
        self.assertIsNone(env['applied_calibration']['W_qualifier']['power_uw'])

    def test_measured_closure_ranks_margins_without_tapeout_or_freeze(self):
        create_chip(self.root)
        self.measure()
        result = self.finish(HG2)
        facts = result['facts']
        self.assertTrue(facts['measured_closure'])
        self.assertEqual(facts['budget']['check'], 'Pass')
        self.assertEqual(len(facts['margins']), 5)
        self.assertEqual(facts['margins'], sorted(facts['margins'], key=lambda row: row['margin_ppm']))
        self.assertEqual([i['status'] for i in facts['watchlist']], ['closed', 'closed', 'open', 'open'])
        self.assertEqual(result['knowledge'], self.finish(DISTILL)['knowledge'])
        for key, item in facts['evidence'].items():
            self.assertIn(item['raw_sha256'], result['visuals'][f'{key}.html'])
        self.assertIsNone(facts['ratchet']['champion'])
        (self.root / FRONT).write_bytes(canonical(design(20)))
        commit(self.root, 'changed after measurement')
        self.assertIn('W_frontend:Stale', self.preview(HG2)['facts']['blockers'])
        self.assertNotIn('W_frontend', self.preview(DISTILL)['facts']['evidence'])

    def test_independent_replay_rejects_consistently_rehashed_fake_record(self):
        create_chip(self.root)
        self.measure(['W_frontend'])
        history = load_json(self.root / HISTORY)
        e = history['records']['W_frontend']['evidence']
        e['measurement']['corners']['tt']['final_mv'] += 1
        history['records']['W_frontend'] = atomic_pass(e['build'], e['measurement'])
        (self.root / HISTORY).write_bytes(canonical(history))
        commit(self.root, 'self-consistent false measurement')
        with self.assertRaisesRegex(ValueError, 'independent Mock replay'):
            self.preview(DISTILL)
        (self.root / FRONT).write_bytes(canonical(design(26)))
        commit(self.root, 'stale evidence must not hide a forged measurement')
        with self.assertRaisesRegex(ValueError, 'independent Mock replay'):
            self.preview(DISTILL)

    def test_a_measurement_cannot_be_backdated_to_a_locked_revision(self):
        create_chip(self.root)
        locked = git(self.root, 'rev-parse', 'HEAD~1')
        self.measure(['W_frontend'])
        history = load_json(self.root / HISTORY)
        entry = history['records']['W_frontend']['evidence']
        build = {**entry['build'], 'base_sha': locked, 'commit_sha': locked}
        record = {**entry['measurement'], 'commit_sha': locked, 'build_sha256': digest(build)}
        history['records']['W_frontend'] = atomic_pass(build, record)
        (self.root / HISTORY).write_bytes(canonical(history))
        commit(self.root, 'rehashed evidence for the same design before G1')
        with self.assertRaisesRegex(ValueError, 'blocked: unlock'):
            self.preview(DISTILL)

    def test_replay_requires_dut_only_change_even_for_an_accurate_measurement(self):
        create_chip(self.root)
        base = git(self.root, 'rev-parse', 'HEAD')
        (self.root / 'AGENTS.local.md').write_text('unrelated change')
        commit(self.root, 'notes before a legitimate measurement')
        self.measure(['W_frontend'])
        history = load_json(self.root / HISTORY)
        entry = history['records']['W_frontend']['evidence']
        build = {**entry['build'], 'base_sha': base}
        history['records']['W_frontend'] = atomic_pass(build, {**entry['measurement'], 'build_sha256': digest(build)})
        (self.root / HISTORY).write_bytes(canonical(history))
        commit(self.root, 'falsely claimed base with overbroad change')
        with self.assertRaisesRegex(ValueError, 'write_scope'):
            self.preview(DISTILL)

    def test_edv_all_four_vetoes_exclude_the_delta_without_changing_machine_layers(self):
        create_chip(self.root)
        self.measure(['W_frontend'])
        initial = self.preview(DISTILL)
        for criterion in VETO_TESTS:
            data = analysis(initial['facts'])
            data['edv']['review']['votes'][0][criterion] = True
            report = review_result(initial['facts'], data)
            self.assertEqual(report['vetoed'], [{'id': 'D1', 'veto': [criterion]}])
            self.assertEqual(report['knowledge']['packet'], initial['extraction'])
            self.assertEqual(report['knowledge']['votes'], [])

    def test_edv_rejects_missing_votes_rewrites_wrong_evidence_and_invalid_ttl(self):
        create_chip(self.root)
        self.measure(['W_frontend'])
        facts = self.preview(DISTILL)['facts']
        for change in [lambda d, v: v.clear(), lambda d, v: v[0].update(action='rewrite'),
                       lambda d, v: v[0].update(id='Other'), lambda d, v: v[0].update(overgeneralization=0),
                       lambda d, v: d.update(evidence_refs=['f' * 64]), lambda d, v: d.update(ttl_epochs=True),
                       lambda d, v: d.update(scope='W_qualifier'), lambda d, v: d.update(valid_while='x'),
                       lambda d, v: d.update(op='SUPERSEDE', target='missing')]:
            answer = analysis(facts)
            change(answer['edv']['proposal']['deltas'][0], answer['edv']['review']['votes'])
            with self.assertRaises(ValueError):
                review_result(facts, answer)

    def test_epoch_two_replays_history_compiles_and_compares_without_auto_transition(self):
        create_chip(self.root)
        self.measure()
        prior = self.finish(DISTILL)['knowledge']
        self.advance_fixture(prior)
        args = ['epoch-init', '--mode', 'mock', '--epoch', '2', '--json', '--root', str(self.root), '--from']
        output = StringIO()
        with redirect_stdout(output):
            code = main(args + ['governance/knowledge/epoch_001.json'])
        self.assertEqual(code, 0, output.getvalue())
        self.assertEqual(json.loads(output.getvalue()), self.preview(HG1, 2))
        with redirect_stdout(StringIO()):
            self.assertEqual(main(args + ['../packet.json']), 2)
        preview = self.finish(HG1, 2)
        env = preview['facts']['environment']
        self.assertEqual(env['estimates']['W_qualifier']['power_uw'], 70)
        self.assertEqual(env['active_deltas'][0]['id'], 'D1')
        self.assertEqual(len(env['carry_over_candidates']), 2)
        self.assertEqual(load_json(self.root / HISTORY)['records'], {})
        head = git(self.root, 'rev-parse', 'HEAD')
        files = Source.open(self.root, head).read_head()
        dag = load_dag(self.root / DAG)
        current, _, _ = project(compile_dag(dag), files, head)
        history = load_json(self.root / HISTORY)
        for key in ['C_if', 'C_budget', G1]:
            simulate_pass(dag, current, history, key, frozen=key == G1)
        (self.root / HISTORY).write_bytes(canonical(history))
        (self.root / FRONT).write_bytes(canonical(design(20)))
        bind_fixture(self.root, commit(self.root, 'simulated declaration fixture; updated DUT'))
        self.measure()
        initial = self.preview(HG2, 2)
        facts = initial['facts']
        self.assertEqual(facts['initial_forecast'], preview['facts']['budget']['forecast'])
        self.assertEqual(facts['ratchet']['mock_delta']['area_um2'], 20)
        self.assertEqual(facts['ratchet']['mock_relation'], 'tradeoff')
        answer = analysis(facts)
        answer['edv'] = {'proposal': {'deltas': []}, 'review': {'votes': []}}
        final = self.preview(HG2, 2, answer)
        self.assertIn('| area_um2 | 1340 | 1360 | +20 |', final['brief']['markdown'])
        self.assertIsNone(facts['ratchet']['champion'])

    def test_rehashing_historical_calibration_cannot_override_recomputed_values(self):
        create_chip(self.root)
        self.measure(['W_frontend'])
        forged = self.finish(DISTILL)['knowledge']
        forged['packet']['calibration']['W_frontend']['area_um2']['numerator'] += 1
        forged['sha256'] = digest({k: v for k, v in forged.items() if k != 'sha256'})
        self.advance_fixture(forged)
        with self.assertRaisesRegex(ValueError, 'historical measurements'):
            self.preview(HG1, 2)

    def test_structured_text_guidance_and_authoritative_unicode_checks(self):
        for bad in ('', '    ', 'a\n', 'a\t', '\u200b', 'a\u2028b', '\ufeff', '全\u3000角'):
            self.assertIsNone(re.fullmatch(TEXT['pattern'], bad))
            with self.assertRaises(ValueError):
                text(bad, 'example')
        self.assertTrue(re.fullmatch(TEXT['pattern'], '  ΔΣ を測定'))
        audit = analysis({'gate_type': HG1})['audit']
        self.assertTrue(AUDIT['properties']['falsification_scenarios']['uniqueItems'])
        audit['falsification_scenarios'] = ['Straße', ' STRASSE ', 'other']
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            validate_audit(audit)

    def test_same_action_replacement_and_conflicts(self):
        create_chip(self.root)
        self.measure(['W_frontend'])
        facts = self.preview(DISTILL)['facts']
        proposal = analysis(facts)
        first = review_result(facts, proposal)['knowledge']['packet']
        edv = proposal['edv']
        item = edv['proposal']['deltas'][0]
        vote = edv['review']['votes'][0]
        vote['id'] = 'D2'
        active = deepcopy(first['deltas'])
        for op in ('SUPERSEDE', 'EXPIRE'):
            item.update(id='D2', target='D1', op=op, ttl_epochs=2)
            saved, rejected = adjudicate(first, edv, active)
            self.assertFalse(rejected)
            self.assertEqual(saved['packet']['deltas'], [item])
        other = dict(active[0], id='D3', action='Other')
        item.update(action=' other ')
        self.assertEqual(adjudicate(first, edv, active+[other])[1][0]['veto'], ['duplicate_or_conflict'])
        item.update(action=active[0]['action'])
        vote['unsupported_causality'] = True
        edv['proposal']['deltas'].append(dict(item, id='D4', op='ADD', target=None))
        edv['review']['votes'].append(dict(vote, id='D4', unsupported_causality=False))
        self.assertEqual(len(adjudicate(first, edv, active)[1]), 2)
        edv['proposal']['deltas'][1].update(op='EXPIRE', target='D1')
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            adjudicate(first, edv, active)

    def test_supersede_expire_and_scope_ttl_never_replace_whole_memory(self):
        create_chip(self.root)
        self.measure(['W_frontend'])
        facts = self.preview(DISTILL)['facts']
        proposal = analysis(facts)
        first = review_result(facts, proposal)['knowledge']['packet']
        ref = first['archive']['carry_over_candidates']['W_frontend']
        snapshot = {k: first[k] for k in ('undine_lock_hash', 'recipe_sha256')}
        snapshot['epoch'] = 3
        state = {'inputs': load_json(self.root / HISTORY)['records']['W_frontend']['evidence']['recorded_inputs']}
        self.assertEqual(scope_key(snapshot, state, facts['floorplan']), ref['scope_sha256'])
        plan = parse_quantities((self.root / PLAN).read_bytes())
        second = {**first, 'epoch': 2, 'deltas': []}
        for op, expected in [('ADD', ['D2']), ('SUPERSEDE', ['D2']), ('EXPIRE', [])]:
            edv = deepcopy(proposal['edv'])
            edv['proposal']['deltas'][0].update(id='D2', action='different', op=op, target=None if op == 'ADD' else 'D1')
            edv['review']['votes'][0]['id'] = 'D2'
            updated, _ = adjudicate(second, edv, first['deltas'])
            env = compile_history(snapshot, {'W_frontend': state}, plan, [first, updated['packet']],
                                  facts['floorplan'], expirations=[[], []])
            self.assertEqual([d['id'] for d in env['active_deltas']], expected)
            self.assertIn('D1', env['expired'])
        snapshot.update(epoch=2)
        moved = compile_history(snapshot, {'W_frontend': state}, plan, [first],
                                {**facts['floorplan'], 'die_um': [61, 30]}, expirations=[[]])
        self.assertFalse(moved['carry_over_candidates'] or moved['active_deltas'])
        snapshot.update(recipe_sha256='f' * 64)
        env = compile_history(snapshot, {'W_frontend': state}, plan, [first], facts['floorplan'], expirations=[[]])
        self.assertFalse(env['carry_over_candidates'] or env['active_deltas'])
