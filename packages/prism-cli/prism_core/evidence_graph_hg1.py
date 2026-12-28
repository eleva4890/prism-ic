"""Pre-HG1 Evidence Graph G_HG1 compiled from the Stage-1 IntentSpec and the Stage-2 Ralplan consensus."""
from typing import Any

from .bayesian_loop import evaluate_loop_regret
from .evidence_graph_hg2 import GraphBuilder, clean_str, opt_str, safe_int
from .evidence_types import GRAPH_SCHEMA, verify_graph
from .pre_hg1 import evaluate_pre_hg1_gate, scaled_margin_ppm


def _permille_text(val: int) -> str:
    s = '-' if val < 0 else ''
    av = abs(val)
    return f'{s}{av // 10}.{av % 10}%'


def _add_architecture_options(
    g: GraphBuilder, bp: dict[str, Any], fe_rep: dict[str, Any], cur_art_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluated architecture options (selected vs ruled out via the feasibility probe)."""
    bp_opts_by_id = {o['option_id']: o for o in bp['options']}
    trial_rows: list[dict[str, Any]] = []
    alt_rows: list[dict[str, Any]] = []
    for idx, f_opt in enumerate(fe_rep['options_evaluated'], 1):
        oid = f_opt['option_id']
        is_sel = (f_opt['status'] == 'SELECTED') and (fe_rep['verdict'] != 'INFEASIBLE')
        bp_o = bp_opts_by_id.get(oid) or {}
        t_res = 'Pass' if is_sel else 'Fail'
        art_id = cur_art_id if is_sel else g.add_node(
            f'ART:opt:{idx:02d}',
            'Artifact',
            'mechanical',
            'Architecture',
            'Superseded',
            f'{f_opt["title"]} ({f_opt["status"]})',
            {'option_id': oid, 'status': f_opt['status']},
        )
        ver_id = g.add_node(
            f'VER:opt:{idx:02d}',
            'Verification',
            'mechanical',
            'Architecture',
            t_res,
            f'{oid}: {f_opt["key_metrics"]} — {f_opt["verdict_reason"]}',
            {'option_id': oid, 'dag_wave_summary': f_opt['dag_wave_summary']},
        )
        g.add_edge(art_id, ver_id, 'produces')
        if not is_sel:
            g.add_edge(ver_id, art_id, 'falsifies')
            dec_id = g.add_node(
                f'DEC:opt:{idx:02d}',
                'Decision',
                'mechanical',
                'Architecture',
                'Applied',
                f'棄却: {f_opt["title"]} ({f_opt["verdict_reason"]})',
                {'ruled_out_option': oid},
            )
            g.add_edge(dec_id, art_id, 'supersedes')
            g.add_edge(dec_id, cur_art_id, 'decides')
        trial_rows.append({
            'trial_id': oid,
            'work': 'Architecture',
            'result': t_res,
            'dut_sha256': '',
            'candidate_commit': '',
            'summary': f'{f_opt["title"]} · {f_opt["key_metrics"]}',
            'resolution': '採用アーキテクチャ' if is_sel else f_opt['verdict_reason'],
            'is_current': is_sel,
        })
        alt_rows.append({
            'option_id': oid,
            'title': f_opt['title'],
            'status': 'SELECTED' if is_sel else 'RULED_OUT',
            'dag_wave_summary': f_opt['dag_wave_summary'],
            'key_metrics': f_opt['key_metrics'],
            'pros': list(bp_o.get('pros') or []),
            'cons': list(bp_o.get('cons') or []),
            'verdict_reason': f_opt['verdict_reason'],
        })
    return trial_rows, alt_rows


def _add_feasibility_bounds(g: GraphBuilder, fe_rep: dict[str, Any]) -> list[dict[str, Any]]:
    """Feasibility bounds as requirements, mechanical evidence and claims."""
    spec_rows: list[dict[str, Any]] = []
    for idx, b in enumerate(fe_rep['analytical_bounds'], 1):
        scope = opt_str(b['block'], 48) or 'Top'
        name = opt_str(b['parameter'], 80)
        direction = b['direction']
        unit = opt_str(b['unit'], 24)
        ppm = scaled_margin_ppm(b['predicted_worst_scaled'], b['hard_limit_scaled'], direction, unit)
        passed = bool(b['passed'])
        tone = 'fail' if not passed else ('warn' if ppm < 150_000 else 'pass')

        req_id = g.add_node(
            f'REQ:{idx:02d}',
            'Requirement',
            'mechanical',
            scope,
            'CandidateFreeze',
            f'{scope} · {name} ({">=" if direction == "min" else "<="} {b["hard_limit_text"]} {unit})'.strip(),
            {'tier': 'hard', 'direction': direction, 'unit': unit, 'limit_str': b['hard_limit_text']},
        )
        evi_id = g.add_node(
            f'EVI:feas:{idx:02d}',
            'Evidence',
            'mechanical',
            scope,
            'Probed',
            f'Feasibility Worst={b["predicted_worst_text"]} {unit} @ {b["worst_condition"]}'.strip(),
            {'margin_ppm': ppm, 'margin_text': b['margin_text'], 'raw_sha256': fe_rep['raw_sha256']},
        )
        ver_id = g.add_node(
            f'VER:feas:{idx:02d}',
            'Verification',
            'mechanical',
            scope,
            'Pass' if passed else 'Fail',
            f'{name}: {"PASS" if passed else "FAIL"} ({b["margin_text"]})',
            {'margin_ppm': ppm, 'tone': tone},
        )
        clm_status = 'Verified' if passed else 'Falsified'
        clm_id = g.add_node(
            f'CLM:feas:{idx:02d}',
            'Claim',
            'mechanical',
            scope,
            clm_status,
            f'{scope} · {name} physically feasible under worst corner',
            {'tier': 'hard', 'tone': tone, 'margin_ppm': ppm},
        )
        g.add_edge(clm_id, req_id, 'requires')
        g.add_edge(evi_id, ver_id, 'supports')
        if passed:
            g.add_edge(ver_id, clm_id, 'verifies')
        else:
            g.add_edge(ver_id, clm_id, 'falsifies')

        spec_rows.append({
            'id': b['id'],
            'block': scope,
            'name': name,
            'tier': 'hard',
            'direction': direction,
            'unit': unit,
            'limit_str': b['hard_limit_text'],
            'typ_str': '—',
            'measured_str': b['predicted_worst_text'],
            'corner': b['worst_condition'],
            'margin_ppm': ppm,
            'margin_text': b['margin_text'],
            'tone': tone,
            'claim_status': clm_status,
        })
    return spec_rows


def _target_spec_rows(intent_spec: dict[str, Any]) -> list[dict[str, Any]]:
    target_spec_rows: list[dict[str, Any]] = []
    for sp in intent_spec['specifications']:
        target_spec_rows.append({
            'id': sp['id'],
            'block': sp['block'],
            'parameter': sp['parameter'],
            'tier': sp['tier'],
            'direction': sp['direction'],
            'limit_text': sp['limit_text'],
            'target_text': opt_str(sp.get('target_text') or ('—' if sp['tier'] == 'hard' else sp['limit_text']), 48),
            'unit': sp['unit'],
            'conditions': sp['conditions'],
        })
    return target_spec_rows


def _plumbing_detail(ws_ev: dict[str, Any]) -> str:
    unimpl_works = list(ws_ev.get('unimplemented_works') or [])
    neg_only_works = dict(ws_ev.get('negative_only_works') or {})
    if ws_ev.get('oracle_controls_passed') is True:
        plumbing_detail = (
            f'正負フィクスチャ検証 PASS（{len(ws_ev["executed_works"])} Work）'
            + (f' ／ 未実装 Work: {", ".join(unimpl_works)}' if unimpl_works else '')
            + (
                f' ／ ⚠️ 良品未確認 (negative_only): {", ".join(sorted(neg_only_works))}'
                if neg_only_works
                else ''
            )
        )
    else:
        plumbing_detail = f'疎通確認済 Work: {", ".join(ws_ev["executed_works"]) or "未実行"}'
    b_reasons = list(ws_ev.get('budget_check_reasons') or [])
    if b_reasons:
        plumbing_detail += f' ／ A_budget_check: {", ".join(b_reasons)}'
    return plumbing_detail


def _skeleton_rows(ws_ev: dict[str, Any], ralplan_gate: dict[str, Any]) -> list[dict[str, Any]]:
    """Walking Skeleton and integrity-lock readiness checks."""
    rp_policy = ralplan_gate['reserve_policy']
    feasibility = ralplan_gate['feasibility']
    req_res_permille = int(rp_policy['min_reserve_permille'])
    min_ax_pm = int(feasibility['min_axis_reserve_permille'])
    min_raw_pm = int(feasibility.get('min_raw_reserve_permille', min_ax_pm))
    axis_brief = ' / '.join(
        f'{r["axis"]}: 実余白 {_permille_text(r["raw_reserve_permille"])}'
        + (f' (補正後 {_permille_text(r["effective_reserve_permille"])})' if r['fixed_committed_amount'] > 0 else '')
        + f' vs 基準 {_permille_text(r["required_permille"])}'
        for r in (feasibility.get('axis_reserves') or [])
    )
    res_detail = axis_brief or f'実余白最小: {_permille_text(min_raw_pm)}（補正後最小: {_permille_text(min_ax_pm)}）'
    if rp_policy.get('customized'):
        res_detail += f' ／ 凍結 policy 理由: {rp_policy["rationale"]}'
    res_check_label = (
        'Physical Budget Reserve (Per-Axis Frozen Policy)'
        if rp_policy.get('customized')
        else f'Physical Budget Reserve (>= {_permille_text(req_res_permille)})'
    )
    if ws_ev['l1_passed'] and not ws_ev['l1_blockers']:
        l1_detail = (
            '全ツールチェーン貫通＋L1 正負対照フィクスチャ検証 PASS (blockers: 0)'
            if ws_ev.get('l1_controls_passed') is True
            else '全ツールチェーン貫通 (blockers: 0) ※L1 負対照フィクスチャ未設定（run_l1.py の検出能力は未実証）'
        )
    else:
        l1_detail = ', '.join(ws_ev['l1_blockers']) or 'Failed'
    return [
        {
            'check': 'EDA Flow & Minimal Cell (L1)',
            'status': 'PASS' if (ws_ev['l1_passed'] and not ws_ev['l1_blockers']) else 'FAIL',
            'detail': l1_detail,
        },
        {
            'check': 'Multi-Wave Work Verification Plumbing',
            'status': 'PASS' if (ws_ev['dag_dry_run_passed'] and ws_ev['executed_works'] and not ws_ev['failed_works']) else 'FAIL',
            'detail': _plumbing_detail(ws_ev),
        },
        {
            'check': 'Testbench Write-Scope Tamper Lock',
            'status': 'PASS' if ws_ev['write_scope_tamper_rejected'] else 'FAIL',
            'detail': ws_ev['tamper_probe_detail'],
        },
        {
            'check': res_check_label,
            'status': 'PASS' if feasibility['reserve_ok'] else 'FAIL',
            'detail': res_detail,
        },
    ]


def _add_skeleton_checks(
    g: GraphBuilder, skeleton_rows: list[dict[str, Any]], ws_ev: dict[str, Any], cur_art_id: str,
) -> list[dict[str, Any]]:
    binding_rows: list[dict[str, Any]] = []
    for idx, s_row in enumerate(skeleton_rows, 1):
        ver_s = g.add_node(
            f'VER:skel:{idx:02d}',
            'Verification',
            'mechanical',
            'Readiness',
            'Pass' if s_row['status'] == 'PASS' else 'Fail',
            f'{s_row["check"]}: {s_row["status"]} ({s_row["detail"]})',
            {'status': s_row['status']},
        )
        g.add_edge(cur_art_id, ver_s, 'produces')
    if ws_ev['oracle_tree_sha256']:
        binding_rows.append({
            'scope': 'Top',
            'check': 'frozen_verification_tree',
            'dut_sha256': '',
            'tb_sha256': ws_ev['oracle_tree_sha256'],
        })
    return binding_rows


def _planned_coverage_rows(bp: dict[str, Any], ws_ev: dict[str, Any]) -> list[dict[str, Any]]:
    cov_rows: list[dict[str, Any]] = []
    for cv in bp['planned_coverage']:
        cov_rows.append({
            'test_id': cv['test_id'],
            'test': cv['test'],
            'work': cv['work'],
            'planned': cv['planned'],
            'executed': cv['planned'] if ws_ev['dag_dry_run_passed'] else 0,
            'failed': 0,
            'coverage_pct': 100,
            'required': True,
            'require_dut_sha256': cv['require_dut_sha256'],
            'status': 'FROZEN_PLAN',
            'note': cv['note'],
        })
    return cov_rows


def _add_assumptions(g: GraphBuilder, bp: dict[str, Any], intent_spec: dict[str, Any], cur_art_id: str) -> None:
    seen_asm: set[str] = set()
    for idx, asm in enumerate(bp['assumptions_and_exclusions'], 1):
        aid = asm['id']
        node_id = f'ASM_DUP:{idx}' if aid in seen_asm else f'ASM:{aid}'
        seen_asm.add(aid)
        st = 'Verified' if (not asm['accepted_at_hg1'] and asm['must_verify_in_work']) else 'Unverified'
        asm_node = g.add_node(
            node_id,
            'Assumption',
            'mechanical',
            asm['scope'],
            st,
            asm['summary'],
            {**({'source_id': aid} if node_id.startswith('ASM_DUP:') else {}),
             'accepted_at_hg1': asm['accepted_at_hg1'], 'must_verify_in_work': asm['must_verify_in_work']},
        )
        g.add_edge(cur_art_id, asm_node, 'assumes')
    for ex in intent_spec.get('exclusions') or []:
        if ex['id'] not in seen_asm:
            asm_node = g.add_node(
                f'ASM:{ex["id"]}',
                'Assumption',
                'mechanical',
                ex['scope'],
                'Unverified',
                ex['summary'],
                {'accepted_at_hg1': True, 'must_verify_in_work': False},
            )
            g.add_edge(cur_art_id, asm_node, 'assumes')


def _add_gate_risks(g: GraphBuilder, gate: dict[str, Any]) -> None:
    """Emit all 4 risk tiers once per code (lossless projection invariant)."""
    seen_risk_codes: set[str] = set()

    def _emit_risk(idx_num: int, r_cls: str, item: dict[str, Any], origin: str = 'mechanical') -> None:
        code = str(item.get('code') or f'{r_cls[:3]}-{idx_num:02d}')
        if code in seen_risk_codes:
            return
        seen_risk_codes.add(code)
        g.add_node(
            f'RSK:{r_cls.lower()}:{idx_num:02d}',
            'Risk',
            origin,
            opt_str(item.get('scope') or 'Top', 48),
            'Open',
            opt_str(item.get('summary') or code, 230),
            {
                'risk_class': r_cls,
                'code': code,
                'category': opt_str(item.get('category') or r_cls, 48),
                'impact': opt_str(item.get('impact') or item.get('resolution') or '', 200),
                'resolution': opt_str(item.get('resolution') or '', 200),
                'reviewer_assessment': 'ACCEPTABLE_WITH_CAUTION',
            },
        )

    for i_b, r_b in enumerate(gate['hard_blockers'], 1):
        _emit_risk(i_b, 'HARD_BLOCKER', r_b, 'mechanical')
    for i_p, r_p in enumerate(gate['pending_checks'], 1):
        _emit_risk(i_p, 'PENDING_CHECK', r_p, 'mechanical')
    for i_w, r_w in enumerate(gate['waivable_risks'], 1):
        _emit_risk(i_w, 'WAIVABLE_RISK', r_w, 'mechanical')
    for i_a, r_a in enumerate(gate['advisories'], 1):
        _emit_risk(i_a, 'ADVISORY', r_a, 'ai_unverified')


def _add_ai_commentary(
    g: GraphBuilder, last_iter: dict[str, Any], models: dict[str, str] | None, cur_art_id: str,
) -> None:
    """Isolated AI unverified nodes (Planner ADR, Challenger Steelman, Cross-Vendor Critic)."""
    bp = last_iter['planner_blueprint']
    ch_rev = last_iter['challenger_review']
    cr_rev = last_iter['critic_review']
    adr_node = g.add_node(
        'DEC:ai_planner_adr',
        'Decision',
        'ai_unverified',
        'Architecture',
        'Recorded',
        f'{bp["adr"]["decision"]} — {bp["adr"]["why_chosen"]}',
        {'role': 'System Architect (ADR)', 'model': opt_str((models or {}).get('prism-architect'), 80)},
    )
    g.add_edge(adr_node, cur_art_id, 'supports')

    chal_node = g.add_node(
        'DEC:ai_challenger',
        'Decision',
        'ai_unverified',
        'Architecture',
        'Recorded',
        ch_rev['steelman_summary'],
        {'role': 'Architecture Challenger (Steelman Check)', 'model': ch_rev['model']},
    )
    g.add_edge(chal_node, cur_art_id, 'supports')

    crit_node = g.add_node(
        'DEC:ai_critic',
        'Decision',
        'ai_unverified',
        'PeerReview',
        'Recorded',
        cr_rev['rationale'],
        {'role': 'Independent Cross-Vendor Reviewer', 'model': cr_rev['model']},
    )
    g.add_edge(crit_node, cur_art_id, 'supports')


def _budget_state(plan: dict[str, Any] | None, intent_spec: dict[str, Any]) -> dict[str, Any]:
    cb = (plan.get('compute_budget') if isinstance(plan, dict) else None) or {}
    ap = (plan.get('abort_policy') if isinstance(plan, dict) else None) or {}
    sc = intent_spec['spend_cap']
    hard_cap_cents = int(cb.get('hard_cap_usd_cents') or sc['hard_cap_usd_cents'])
    max_cpu_min = int(cb.get('max_cpu_minutes') or sc['max_cpu_minutes'])
    return {
        'hard_cap_usd_cents': hard_cap_cents,
        'spent_usd_cents': 0,
        'remaining_usd_cents': hard_cap_cents,
        'remaining_pct': 100 if hard_cap_cents > 0 else 0,
        'remaining_cpu_minutes': max_cpu_min,
        'attempts_used': 0,
        'attempts_max': max(
            (int(t.get('max_attempts', 0)) for t in ((plan or {}).get('subagent_tasks') or {}).values()),
            default=4,
        ),
        'attempts_exhausted': False,
        'deadline': '',
        'warn_pct': int(cb.get('warn_pct', 80)),
        'stop_pct': int(cb.get('stop_pct', 100)),
        'reserve_pct': int(cb.get('reserve_pct', 15)),
        'stagnation_limit': int(ap.get('stagnation_limit', 3)),
        'physical_impossibility_pct': int(ap.get('physical_impossibility_pct', 30)),
    }


def compile_hg1_evidence_graph(
    *,
    intent_spec: dict[str, Any],
    ralplan: dict[str, Any],
    plan: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict[str, Any] | None = None,
    spec_traceability: dict[str, Any] | None = None,
    bayesian_priors: dict[str, Any] | None = None,
    max_ambiguity_permille: int | None = None,
    min_dimension_clarity_permille: int | None = None,
    min_reserve_permille: int | None = None,
    interview_skipped: bool = False,
) -> dict[str, Any]:
    """Compile Pre-HG1 Evidence Graph G_HG1 from Stage-1 IntentSpec + Stage-2 Ralplan consensus."""
    gate = evaluate_pre_hg1_gate(
        intent_spec=intent_spec,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        contract=contract,
        models=models,
        expected_snapshot_sha256=expected_snapshot_sha256,
        prior_guards=prior_guards,
        spec_traceability=spec_traceability,
        max_ambiguity_permille=max_ambiguity_permille,
        min_dimension_clarity_permille=min_dimension_clarity_permille,
        min_reserve_permille=min_reserve_permille,
        interview_skipped=interview_skipped,
    )
    proj = clean_str(intent_spec['project'], 'project', 120)
    ep = safe_int(intent_spec['epoch'], 'epoch')
    last_iter = ralplan['iterations'][-1]
    bp = last_iter['planner_blueprint']
    fe_rep = last_iter['feasibility_evidence']['report']
    ws_ev = last_iter['walking_skeleton_evidence']
    cr_rev = last_iter['critic_review']
    snap_sha = last_iter['snapshot_sha256']
    cand = f'hg1_rev_{ep:02d}'

    g = GraphBuilder()
    cur_art_id = g.add_node(
        f'ART:{cand}',
        'Artifact',
        'mechanical',
        'Top',
        'Active',
        f'HG1 Freeze Baseline Rev. {ep} ({proj})',
        {'candidate_id': cand, 'epoch': ep, 'snapshot_sha256': snap_sha},
    )

    trial_rows, alt_rows = _add_architecture_options(g, bp, fe_rep, cur_art_id)
    spec_rows = _add_feasibility_bounds(g, fe_rep)
    ralplan_gate = gate['ralplan']
    feasibility = ralplan_gate['feasibility']
    axis_reserves = list(feasibility.get('axis_reserves') or [])
    min_ax_pm = int(feasibility['min_axis_reserve_permille'])
    skeleton_rows = _skeleton_rows(ws_ev, ralplan_gate)
    binding_rows = _add_skeleton_checks(g, skeleton_rows, ws_ev, cur_art_id)
    cov_rows = _planned_coverage_rows(bp, ws_ev)
    _add_assumptions(g, bp, intent_spec, cur_art_id)
    _add_gate_risks(g, gate)
    _add_ai_commentary(g, last_iter, models, cur_art_id)
    bud_dict = _budget_state(plan, intent_spec)
    loop_posterior = evaluate_loop_regret(
        specs=spec_rows,
        coverage=cov_rows,
        trials=trial_rows,
        hard_blocker_count=len(gate['hard_blockers']),
        pending_check_count=len(gate['pending_checks']),
        budget_state=bud_dict,
        fallback_shippable=False,
        regret_policy=(plan or {}).get('regret_policy') if isinstance(plan, dict) else None,
        priors=bayesian_priors,
    )

    graph = {
        'schema': GRAPH_SCHEMA,
        'project': proj,
        'epoch': ep,
        'candidate_id': cand,
        'nodes': g.nodes,
        'edges': g.edges,
        'tables': {
            'specs': spec_rows,
            'target_specs': _target_spec_rows(intent_spec),
            'spec_coverage': list((gate.get('spec_coverage') or {}).get('coverage_entries') or []),
            'coverage': cov_rows,
            'trials': trial_rows,
            'alternatives': alt_rows,
            'bindings': binding_rows,
            'plot_plan': list(bp['plot_plan']),
            'pre_mortem': ralplan_gate['pre_mortem_bindings'],
            'skeleton_checks': skeleton_rows,
            'budget_envelope': fe_rep['budget_envelope'],
            'axis_reserves': axis_reserves,
            'bottlenecks': list(fe_rep['bottlenecks']),
            'meso_slack_plan': list(bp['meso_slack_plan']),
        },
        'meta': {
            'gate_stage': 'HG1',
            'process_pdk': intent_spec['process_pdk'],
            'project_summary': intent_spec['summary'],
            'tradeoff_hierarchy': intent_spec['tradeoff_hierarchy'],
            'eco_context': intent_spec.get('eco_context'),
            'pre_hg1_clear': gate['freeze_allowed'],
            'review': {k: gate[k] for k in ('review_status', 'review_dissent', 'selected_iteration', 'reconsideration',
                                            'oracle_audit_requested', 'hg2_closure_items', 'unconfirmed_items',
                                            'negative_coverage', 'owner_assumptions') if k in gate},
            'infeasible': not feasibility['feasible'],
            'min_raw_reserve_permille': int(feasibility.get('min_raw_reserve_permille', min_ax_pm)),
            'min_axis_reserve_permille': feasibility['min_axis_reserve_permille'],
            'required_min_reserve_permille': int(ralplan_gate['reserve_policy']['min_reserve_permille']),
            'reserve_policy': ralplan_gate['reserve_policy'],
            'axis_reserves': axis_reserves,
            'interview_clarity_permille': gate['interview']['weighted_clarity_permille'],
            'interview_skipped': bool(gate.get('interview_skipped')),
            'interview_scored_by': gate.get('interview_scored_by') or {'role': 'unspecified', 'agent': 'unspecified', 'independent': False},
            'interview_policy': gate.get('interview_policy') or {},
            'interview_policy_sha256': gate.get('interview_policy_sha256') or '',
            'spec_coverage': gate.get('spec_coverage') or {},
            'spend_cap': intent_spec.get('spend_cap') or {},
            'decision_provenance': list(intent_spec.get('decision_provenance') or []),
            'ralplan_iterations': ralplan_gate['iterations_run'],
            'snapshot_sha256': snap_sha,
            'intent_sha256': gate['interview']['intent_sha256'],
            'ralplan_sha256': ralplan_gate['ralplan_sha256'],
            'all_can_tapeout': False,
            'hg1_freeze_intact': gate['freeze_allowed'],
            'reviewer_verdict': 'PASS_TO_HUMAN' if cr_rev['verdict'] == 'APPROVE' else 'DISSENT',
            'reviewer_model': cr_rev['model'],
            'reviewer_p0_count': len(cr_rev['p0_loopholes']),
            'stale_scopes': [],
            'budget': bud_dict,
            'loop_posterior': loop_posterior,
        },
    }
    verify_graph(graph)
    return graph
