"""Round 2 Interview & Refactoring acceptance tests (`FEEDBACK_FOR_DEV.md` #1-#10)."""
from contextlib import redirect_stdout
import copy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prism_core.pre_hg1 import (
    build_spec_entry,
    evaluate_interview_ambiguity,
    evaluate_pre_hg1_gate,
    evaluate_spec_coverage,
    format_scaled_decimal,
    parse_decimal_to_scaled,
    resolve_interview_policy,
    validate_intent_spec,
)
from prism_core.tt_shuttle import shuttle_adapter_metadata
from prism_runtime.cli import main
from prism_runtime.interview_session import (
    compute_effective_decisions,
    export_clean_intent,
    load_jsonl,
    resolve_answer_ledger_path,
    run_interview_turn,
)
from prism_runtime.pre_hg1_runner import compile_hg1_pdr_bundle, run_ralplan_evidence_pass
from prism_runtime.review_sheet import (
    compile_review_html,
    evaluate_hg1_ssot,
    evaluate_signoff_ssot,
    hg1_pdr_review_md,
)
from tests.test_pre_hg1 import _build_ralplan_from_evidence, _init_chip_repo, _sample_intent


class PreHg1Round2Tests(unittest.TestCase):
    def test_01_unbound_hard_spec_blocks_hg1_freeze_with_pnd_spec_coverage(self):
        """Acceptance Test #1: Unbound Hard Spec (e.g. ENOB >= 100 bit) MUST force freeze_allowed=False."""
        with TemporaryDirectory(prefix='prism-r2-01-', dir='/tmp') as td:
            base = Path(td)
            chip = base / 'chip'
            _init_chip_repo(chip)
            ev = run_ralplan_evidence_pass(chip)
            intent = _sample_intent()
            intent['specifications'].append(
                build_spec_entry(
                    spec_id='SPEC-ENOB-UNBOUND',
                    block='W_top',
                    parameter='ENOB',
                    tier='hard',
                    comparator='min',
                    value_text='100',
                    unit='bit',
                    conditions='fs=100 kS/s, N=1024 FFT',
                    measurement={
                        'stimulus': '1074.21875 Hz coherent sine, 2.43 Vpp',
                        'measurement_method': '1024-point rectangular-window FFT SINAD -> ENOB',
                        'acceptance': 'ENOB >= 100 bit across all corners',
                        'aggregation': 'worst_corner_min',
                    },
                )
            )
            rp = _build_ralplan_from_evidence(intent, ev)
            bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=rp, output_dir=base / 'out')
            self.assertFalse(bundle['ssot']['freeze_allowed'])
            self.assertEqual(bundle['ssot']['overall_status'], 'EXPLORATION_BLOCKED')
            self.assertTrue(
                any(p['id'] == 'PND-SPEC-COVERAGE-SPEC-ENOB-UNBOUND' for p in bundle['ssot']['pending_checks'])
            )
            self.assertFalse(bundle['manifest']['spec_coverage']['all_hard_bound'])
            self.assertIn('SPEC-ENOB-UNBOUND', bundle['manifest']['spec_coverage']['unbound_hard_spec_ids'])
            self.assertIn('PND-SPEC-COVERAGE', bundle['review_md'])

            # Explicit verification_bindings pointing to a real bound & check resolves cleanly!
            intent_ok = _sample_intent()
            intent_ok['specifications'][0]['verification_bindings'] = [
                {'contract_path': 'must.W_analog.min_margin_uv', 'feasibility_bound_id': 'FB-01', 'work': 'W_analog', 'check': 'headroom', 'corner': 'ss'},
            ]
            cov_ok = evaluate_spec_coverage(
                intent_ok,
                contract=json.loads((chip / 'governance/contract.json').read_text(encoding='utf-8')),
                feasibility_report=ev['feasibility_evidence']['report'],
                plan=json.loads((chip / 'governance/plan.json').read_text(encoding='utf-8')),
            )
            self.assertTrue(cov_ok['all_hard_bound'], cov_ok)

    def test_02_blocking_open_question_forces_ready_false_even_at_clarity_1000(self):
        """Acceptance Test #2: Even with clarity_permille=1000 across all 6 dimensions, 1 blocking question => ready=False."""
        intent = _sample_intent()
        for k in intent['dimensions']:
            intent['dimensions'][k]['clarity_permille'] = 1000
        intent['dimensions']['pvt_mc_verification_scope']['open_questions'] = [
            {
                'id': 'Q-FFT-01',
                'question': 'FFT のサンプル数 N とコヒーレント周期数を確定してください。',
                'kind': 'blocking',
                'field': 'specifications.SPEC-ENOB.measurement',
            }
        ]
        res = evaluate_interview_ambiguity(intent)
        self.assertFalse(res['ready_for_ralplan'])
        self.assertEqual(res['next_question']['question_id'], 'Q-FFT-01')
        self.assertEqual(res['next_question']['kind'], 'blocking')

        # Non-blocking open question (deferred / advisory / awaiting_evidence) does NOT block ready_for_ralplan!
        intent_nb = copy.deepcopy(intent)
        intent_nb['dimensions']['pvt_mc_verification_scope']['open_questions'] = [
            {
                'id': 'Q-DEFER-01',
                'question': 'Post-silicon bench verification board connector choice',
                'kind': 'deferred',
                'field': 'bench_notes',
            }
        ]
        res_nb = evaluate_interview_ambiguity(intent_nb)
        self.assertTrue(res_nb['ready_for_ralplan'], res_nb)
        self.assertEqual(len(res_nb['non_blocking_open_questions']), 1)

    def test_03_and_04_eq_range_enum_and_scaled_unit_display_consistency(self):
        """Acceptance Tests #3 & #4: eq(6 bit) in 1 spec, exact scaled decimals, reject scaled/unit/text mismatch."""
        eq_spec = build_spec_entry(
            spec_id='SPEC-OUT-WIDTH',
            block='W_top',
            parameter='Digital Output Width',
            tier='hard',
            comparator='eq',
            value_text='6',
            unit='bit',
            conditions='All PVT corners',
        )
        self.assertEqual(eq_spec['direction'], 'eq')
        self.assertEqual(eq_spec['limit_scaled'], 6)
        self.assertEqual(eq_spec['scale'], 1)
        self.assertEqual(eq_spec['limit_text'], '6 bit')

        rng_spec = build_spec_entry(
            spec_id='SPEC-VIN-RNG',
            block='W_analog',
            parameter='Input Voltage Range',
            tier='target',
            comparator='range',
            value_text='0.3',
            max_value_text='3.0',
            unit='V',
            conditions='Typical input swing',
        )
        self.assertEqual(rng_spec['min_scaled'], 3)
        self.assertEqual(rng_spec['max_scaled'], 30)
        self.assertEqual(rng_spec['scale'], 10)

        enum_spec = build_spec_entry(
            spec_id='SPEC-CLK-MODE',
            block='W_digital',
            parameter='Clock Source Mode',
            tier='target',
            comparator='enum',
            value_text='ext',
            allowed_values=['ext_clk', 'int_osc'],
            unit='',
            conditions='External or internal clock',
        )
        self.assertEqual(enum_spec['allowed_values'], ['ext_clk', 'int_osc'])

        # Exact DEF area 32,816.4736 um2 -> scaled integer without floats
        def_spec = build_spec_entry(
            spec_id='SPEC-DEF-AREA',
            block='Top',
            parameter='DEF Die Area',
            tier='target',
            comparator='max',
            value_text='32816.4736',
            unit='um2',
            conditions='Exact tile DEF area',
        )
        self.assertEqual(def_spec['limit_scaled'], 328164736)
        self.assertEqual(def_spec['scale'], 10000)
        self.assertEqual(format_scaled_decimal(328164736, 10000), '32816.4736')
        self.assertEqual(parse_decimal_to_scaled('32816.4736 um2', 10000), (328164736, 'um2'))

        intent = _sample_intent()
        intent['specifications'].extend([eq_spec, rng_spec, enum_spec, def_spec])
        validate_intent_spec(intent)

        # Mismatched limit_scaled vs limit_text must be rejected (e.g. limit_scaled=8000, scale=1000, limit_text="9")
        bad_scaled = copy.deepcopy(intent)
        bad_scaled['specifications'][0]['limit_scaled'] = 8000
        bad_scaled['specifications'][0]['scale'] = 1000
        bad_scaled['specifications'][0]['limit_text'] = '9'
        with self.assertRaisesRegex(ValueError, 'limit_text_scaled_mismatch'):
            validate_intent_spec(bad_scaled)

        # Mismatched unit between limit_text and unit must be rejected
        bad_unit = copy.deepcopy(intent)
        bad_unit['specifications'][0]['limit_text'] = '50000 mV'
        bad_unit['specifications'][0]['unit'] = 'uV'
        with self.assertRaisesRegex(ValueError, 'limit_text_unit_mismatch'):
            validate_intent_spec(bad_unit)

    def test_05_contradictory_bounds_voltage_and_excluded_pdk_detection(self):
        """Acceptance Test #5: Detect min>max, 3.3V vs 5V contradiction, and excluded PDK vs shuttle."""
        # A. Contradictory min 8 > max 4 on same (block, parameter)
        iv_bounds = _sample_intent()
        iv_bounds['specifications'].append(
            build_spec_entry(
                spec_id='SPEC-B-MIN', block='W_top', parameter='Resolution', tier='hard',
                comparator='min', value_text='8', unit='bit', conditions='All PVT',
            )
        )
        iv_bounds['specifications'].append(
            build_spec_entry(
                spec_id='SPEC-B-MAX', block='W_top', parameter='Resolution', tier='hard',
                comparator='max', value_text='4', unit='bit', conditions='All PVT',
            )
        )
        with self.assertRaisesRegex(ValueError, 'contradictory_spec_bounds'):
            validate_intent_spec(iv_bounds)

        # B. 3.3 V vs 5 V supply contradiction
        iv_volt = _sample_intent()
        iv_volt['platform'] = {'pdk_id': 'generic-pdk-a', 'supply_mv': 3300}
        iv_volt['dimensions']['power_clock_interface']['summary'] = 'Single 5.0 V supply rail required for analog core'
        res_volt = evaluate_interview_ambiguity(iv_volt)
        self.assertFalse(res_volt['ready_for_ralplan'])
        self.assertTrue(any(c['code'] == 'supply_voltage_contradiction' for c in res_volt['contradictions']))

        # C. Excluded PDK contradiction (e.g. "must use different PDK from prior run" vs BOAT 26 same PDK)
        iv_pdk = _sample_intent()
        iv_pdk['platform'] = {
            'pdk_id': 'gf180mcuD',
            'shuttle_id': 'boat26',
            'excluded_pdk_ids': ['gf180mcuD'],
        }
        res_pdk = evaluate_interview_ambiguity(iv_pdk)
        self.assertFalse(res_pdk['ready_for_ralplan'])
        self.assertTrue(any(c['code'] == 'platform_pdk_excluded' for c in res_pdk['contradictions']))
        self.assertEqual(res_pdk['next_question']['dimension'], 'process_shuttle_boundary')

    def test_06_dependency_dag_asks_pdk_shuttle_before_performance_specs(self):
        """Acceptance Test #6: When PDK/shuttle is undecided, next_question MUST target process_shuttle_boundary first."""
        iv = _sample_intent()
        iv['dimensions']['process_shuttle_boundary'] = {
            'clarity_permille': 200,
            'summary': 'Shuttle TBD',
            'open_questions': ['どの PDK とシャトルを使用しますか？'],
        }
        iv['dimensions']['hard_must_vs_target_specs'] = {
            'clarity_permille': 100,
            'summary': 'Specs TBD',
            'open_questions': ['目標性能は何ですか？'],
        }
        res = evaluate_interview_ambiguity(iv)
        self.assertFalse(res['ready_for_ralplan'])
        # Despite higher weight on hard_must_vs_target_specs (250 vs 200), Tier 0 PDK/shuttle comes FIRST!
        self.assertEqual(res['next_question']['dimension'], 'process_shuttle_boundary')
        self.assertEqual(res['next_question']['dependency_tier'], 0)
        self.assertTrue(res['next_question']['reason'])

    def test_07_enob_without_fft_measurement_definition_blocks_ready(self):
        """Acceptance Test #7: ENOB Hard Spec without FFT measurement definition MUST force ready=False."""
        iv = _sample_intent()
        iv['specifications'].append(
            build_spec_entry(
                spec_id='SPEC-ENOB-NO-FFT',
                block='W_top',
                parameter='ENOB',
                tier='hard',
                comparator='min',
                value_text='5',
                unit='bit',
                conditions='All PVT corners',
            )
        )
        res_no_fft = evaluate_interview_ambiguity(iv)
        self.assertFalse(res_no_fft['ready_for_ralplan'])
        self.assertIn('missing_measurement_definition:SPEC-ENOB-NO-FFT', res_no_fft['missing_requirements'])

        # Adding structured FFT measurement definition unblocks ready!
        iv['specifications'][-1]['measurement'] = {
            'stimulus': 'fs=100 kS/s, N=1024, 11 coherent cycles sine, fin=1074.21875 Hz, 2.43 Vpp',
            'measurement_method': '1024-point rectangular-window FFT SINAD-derived ENOB',
            'acceptance': 'ENOB >= 5.0 bit across all corners',
            'aggregation': 'worst_corner_min',
        }
        res_with_fft = evaluate_interview_ambiguity(iv)
        self.assertTrue(res_with_fft['ready_for_ralplan'], res_with_fft)

    def test_08_supersedes_preserves_history_invalidates_downstream_and_exports_final_only(self):
        """Acceptance Test #8: BOAT 26 -> SKY 26d supersedes preserves ledger history, flags stale downstream, exports final only."""
        with TemporaryDirectory(prefix='prism-r2-08-', dir='/tmp') as td:
            base = Path(td)
            chip = base / 'chip'
            _init_chip_repo(chip)
            intent_path = base / 'intent.json'
            log_path = base / 'interview_log.jsonl'
            export_path = base / 'intent_clean.json'

            iv = _sample_intent()
            iv['dimensions']['process_shuttle_boundary']['open_questions'] = ['対象シャトルを選択してください']
            intent_path.write_text(json.dumps(iv, indent=2), encoding='utf-8')

            # Answer 1: BOAT 26
            r1 = run_interview_turn(
                intent_path,
                chip_root=chip,
                action='answer',
                dimension='process_shuttle_boundary',
                answer='BOAT 26 shuttle selected initially (1x2 tile)',
                rationale='Initial shuttle choice',
                log_path=log_path,
            )
            dec1 = r1['decision_id']
            self.assertEqual(dec1, 'DEC-01')

            # Answer 2: Supersede DEC-01 -> SKY 26d
            r2 = run_interview_turn(
                intent_path,
                chip_root=chip,
                action='answer',
                dimension='process_shuttle_boundary',
                answer='SKY 26d 1x2 3.3V analog tile selected (32,816.4736 um2 DEF)',
                rationale='BOAT 26 used excluded PDK; switched to SKY 26d',
                supersedes=dec1,
                log_path=log_path,
            )
            self.assertEqual(r2['supersedes'], dec1)
            self.assertIn('power_clock_interface', r2['stale_dimensions'])
            self.assertIn('pvt_mc_verification_scope', r2['stale_dimensions'])

            # Ledger preserves full history (2 entries), while active has only DEC-02
            ans_rows = load_jsonl(resolve_answer_ledger_path(log_path))
            self.assertEqual(len(ans_rows), 2)
            eff = compute_effective_decisions(ans_rows)
            self.assertEqual(eff['history_count'], 2)
            self.assertEqual(eff['active_count'], 1)
            self.assertEqual(eff['superseded_ids'], ['DEC-01'])

            # Diff action reports replacement cleanly
            diff_rep = run_interview_turn(intent_path, chip_root=chip, action='diff', log_path=log_path)
            self.assertEqual(diff_rep['diff']['superseded_count'], 1)
            self.assertEqual(diff_rep['diff']['replacements'][0]['superseded_id'], 'DEC-01')

            # Export action writes clean IntentSpec with ONLY SKY 26d active decision (BOAT 26 removed from exported provenance)
            exp_rep = run_interview_turn(
                intent_path,
                chip_root=chip,
                action='export',
                log_path=log_path,
                export_out=export_path,
            )
            exported_doc = json.loads(export_path.read_text(encoding='utf-8'))
            self.assertEqual(len(exported_doc['decision_provenance']), 1)
            self.assertIn('SKY 26d', exported_doc['decision_provenance'][0]['answer'])
            self.assertNotIn('BOAT 26', exported_doc['dimensions']['process_shuttle_boundary']['summary'])
            self.assertEqual(exp_rep['ledger_history_count'], 2)

            # CLI `prism interview --action status` also works end-to-end
            buf = StringIO()
            with redirect_stdout(buf):
                rc = main(['interview', '--root', str(chip), '--intent', str(intent_path), '--action', 'diff', '--log', str(log_path), '--json'])
            self.assertIn(rc, (0, 1))
            self.assertEqual(json.loads(buf.getvalue())['diff']['superseded_count'], 1)

    def test_09_token_cap_and_interview_policy_hash_bound_through_ralplan_to_hg1_manifest(self):
        """Acceptance Test #9: USD/CPU/max_tokens and interview_policy_sha256 match across interview -> ralplan -> hg1_manifest."""
        with TemporaryDirectory(prefix='prism-r2-09-', dir='/tmp') as td:
            base = Path(td)
            chip = base / 'chip'
            _init_chip_repo(chip)
            ev = run_ralplan_evidence_pass(chip)

            intent = _sample_intent()
            intent['spend_cap']['max_tokens'] = 3_000_000
            intent['interview_policy'] = {
                'max_ambiguity_permille': 120,
                'min_dimension_clarity_permille': 750,
                'rationale': 'Tightened interview threshold for mixed-signal ADC signoff.',
            }
            iv_res = evaluate_interview_ambiguity(intent)
            self.assertTrue(iv_res['ready_for_ralplan'])
            pol_sha = iv_res['interview_policy_sha256']
            self.assertEqual(len(pol_sha), 64)

            # CLI cannot relax frozen interview_policy (e.g. 200 > 120 fails closed!)
            with self.assertRaisesRegex(ValueError, 'cannot be relaxed via CLI'):
                resolve_interview_policy(intent, cli_max_ambiguity_permille=200)

            # Ralplan with matching policy SHA passes; tampered policy SHA fails closed!
            rp = _build_ralplan_from_evidence(intent, ev)
            rp['interview_policy_sha256'] = pol_sha
            bundle = compile_hg1_pdr_bundle(root=chip, intent_spec=intent, ralplan=rp, output_dir=base / 'hg1_out')
            self.assertTrue(bundle['ssot']['freeze_allowed'])
            self.assertEqual(bundle['manifest']['interview_policy_sha256'], pol_sha)
            self.assertEqual(bundle['manifest']['spend_cap']['max_tokens'], 3_000_000)
            self.assertIn('3,000,000 tokens', bundle['review_md'])

            rp_bad = copy.deepcopy(rp)
            rp_bad['interview_policy_sha256'] = 'a' * 64 if pol_sha != 'a' * 64 else 'b' * 64
            gate_bad = evaluate_pre_hg1_gate(
                intent_spec=intent,
                ralplan=rp_bad,
                expected_snapshot_sha256=ev['snapshot_sha256'],
            )
            self.assertFalse(gate_bad['freeze_allowed'])
            self.assertTrue(any(b['code'] == 'BLK-INTERVIEW-POLICY-DRIFT' for b in gate_bad['hard_blockers']))

    def test_10_hg2_mixed_signal_requires_verified_top_integration_no_waiver_bypass(self):
        """Acceptance Test #10: Analog+Digital chip without verified W_top/I_top CANNOT pass tapeout_allowed=True."""
        audit = {
            'schema': 'prism.hg2-reviewer-audit/v1',
            'candidate_id': 'cand_vco_01',
            'reviewer_model': 'openai-codex/gpt-6.3-astra:high',
            'verdict': 'ESCALATE_WITH_WAIVERS',
            'findings': [],
            'waivers': [
                {'id': 'W-TOP-SKIP', 'source': 'I_top', 'rule': 'I_top unverified waived', 'impact': 'Top unverified'}
            ],
            'rationale': 'Block-level checks passed; top integration pending.',
        }
        # Case A: W_analog + W_digital PASS, I_top missing completely!
        manifest_missing_top = {
            'project': 'VCO-ADC 1x2',
            'candidate_id': 'cand_vco_01',
            'parent_hg1': {'epoch': 1, 'manifest_sha256': '1' * 64},
            'layer0_ci': {
                'all_can_tapeout': True,
                'hg1_freeze_intact': True,
                'nodes': [
                    {'id': 'W_analog', 'node_type': 'AnalogLayout', 'can_tapeout': True, 'sim': 'PASS'},
                    {'id': 'W_digital', 'node_type': 'DigitalRTL', 'can_tapeout': True, 'sim': 'PASS'},
                ],
                'must_checks': [],
                'budget_accounting': {'hard_cap_usd_cents': 2500, 'spent_usd_cents': 500, 'max_cpu_minutes': 240, 'spent_cpu_minutes': 60},
            },
            'layer1_reviewer': {'model_id': 'openai-codex/gpt-6.3-astra:high', 'verdict': 'ESCALATE_WITH_WAIVERS', 'p0_count': 0},
        }
        ssot_missing = evaluate_signoff_ssot(manifest_missing_top, audit)
        self.assertFalse(ssot_missing['tapeout_allowed'])
        self.assertEqual(ssot_missing['overall_status'], 'TAPEOUT_BLOCKED')
        self.assertTrue(any(p['id'] == 'PND-TOP-MIXED-SIGNAL' for p in ssot_missing['pending_checks']))

        # Case B: I_top present but Unverified in dag_states -> still blocked as Pending Check!
        manifest_unver_top = copy.deepcopy(manifest_missing_top)
        manifest_unver_top['layer0_ci']['nodes'].append(
            {'id': 'I_top', 'node_type': 'Integration', 'can_tapeout': True, 'sim': 'UNVERIFIED'}
        )
        ssot_unver = evaluate_signoff_ssot(manifest_unver_top, audit)
        self.assertFalse(ssot_unver['tapeout_allowed'])
        self.assertTrue(any(p['id'] == 'PND-TOP-MIXED-SIGNAL' for p in ssot_unver['pending_checks']))

        # Case C: W_top mixed-signal integration verified PASS -> tapeout allowed (subject to waivers)!
        manifest_ok = copy.deepcopy(manifest_missing_top)
        manifest_ok['layer0_ci']['nodes'].append(
            {'id': 'W_top', 'node_type': 'Integration', 'can_tapeout': True, 'sim': 'PASS', 'drc': 'PASS', 'lvs': 'PASS',
             'covered_works': ['W_analog', 'W_digital']}
        )
        audit_clean = {**audit, 'verdict': 'PASS_TO_HUMAN', 'waivers': []}
        manifest_ok['layer1_reviewer']['verdict'] = 'PASS_TO_HUMAN'
        ssot_ok = evaluate_signoff_ssot(manifest_ok, audit_clean)
        self.assertTrue(ssot_ok['tapeout_allowed'])
        self.assertEqual(ssot_ok['overall_status'], 'READY_FOR_SIGNOFF')

    def test_shuttle_adapter_metadata_and_refactored_facades(self):
        """Verify Item #8 shuttle_adapter_metadata and backward-compatible facade re-exports."""
        meta = shuttle_adapter_metadata('ttsky26e')
        self.assertEqual(meta['schema'], 'prism.shuttle-adapter/v1')
        self.assertEqual(meta['shuttle_id'], 'ttsky26e')
        self.assertEqual(len(meta['adapter_sha256']), 64)
        self.assertGreater(meta['analog_pins_max'], 0)
        self.assertTrue(callable(compile_review_html))
        self.assertTrue(callable(evaluate_hg1_ssot))
        self.assertTrue(callable(hg1_pdr_review_md))
        self.assertTrue(callable(export_clean_intent))


if __name__ == '__main__':
    unittest.main()
