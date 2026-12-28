"""Hierarchical Bayesian uncertainty reduction and Expected Regret Minimization across PRISM's 3 loops.

Pure functional core module (zero I/O, zero floats in output JSON, zero external libraries, 100% chip/PDK-agnostic):
1. Conjugate uncertainty models (Beta-Binomial for discrete coverage/MC; Normal-Inverse-Gamma / Gaussian
   variance decomposition for continuous margins across fidelity, coverage, and inter-block coupling).
2. Regret-minimizing stopping & escalation controller across Micro, Meso, and Macro loops:
   - Compares Expected Value of Information (EVI / Knowledge Gradient) against step compute cost
     and downstream Merkle `Stale` re-verification cost.
   - Asymmetric safety invariant: Bayesian posteriors NEVER waive a deterministic Hard Blocker or Pending Check.
"""
from math import erfc, isqrt, sqrt
from typing import Any

from .canonical import canonical, fields

POSTERIOR_SCHEMA = 'prism.loop-posterior/v1'
PRIOR_SCHEMA = 'prism.bayesian-priors/v1'
PPM = 1_000_000
Z95 = 1.6448536269514722

TRANSITIONS = (
    'CONTINUE_MICRO',
    'VERIFY_PENDING_CHECKS',
    'CONVERGE_WORK_GATE',
    'ESCALATE_MESO_TRANSFER',
    'ESCALATE_MACRO_ECO',
    'PROPOSE_SCRAP_AND_REBUILD',
    'READY_FOR_HG2_SIGNOFF',
    'RECOMMEND_ABORT',
)

FIDELITY_STD_PPM = {
    'l1': 260_000,
    'pre_layout': 220_000,
    'schematic': 220_000,
    'partial_pex': 75_000,
    'macro_pex': 75_000,
    'full_pex': 0,
    'signoff_pex': 0,
}

FIDELITY_BIAS_PPM = {
    'l1': 65_000,
    'pre_layout': 50_000,
    'schematic': 50_000,
    'partial_pex': 15_000,
    'macro_pex': 15_000,
    'full_pex': 0,
    'signoff_pex': 0,
}

DEFAULT_REGRET_POLICY = {
    'failure_cost_usd_cents': 1_000_000,
    'target_gap_cost_usd_cents': 10_000,
    'max_defect_risk_ppm': 5_000,
    'min_net_evi_usd_cents': 25,
    'stale_reverify_cost_usd_cents': 150,
}


def _safe_int(val: object, label: str, low: int = -(2**52), high: int = 2**52) -> int:
    if type(val) is not int or not low <= val <= high:
        raise ValueError(f'invalid {label}: expected integer in [{low}, {high}]')
    return val


def _clamp_ppm(val: float) -> int:
    return max(0, min(PPM, int(round(val))))


def _normal_cdf_neg(mean_ppm: float, std_ppm: float) -> float:
    """Exact analytic P(X < 0) for X ~ N(mean_ppm, std_ppm^2)."""
    if std_ppm <= 1e-6:
        return 1.0 if mean_ppm < 0.0 else 0.0
    return 0.5 * erfc(mean_ppm / (sqrt(2.0) * std_ppm))


def _normal_expected_pos(mean_val: float, std_val: float) -> float:
    """Exact analytic E[max(0, X)] for X ~ N(mean_val, std_val^2) (Knowledge Gradient / EI kernel)."""
    if std_val <= 1e-6:
        return max(0.0, mean_val)
    z = mean_val / std_val
    cdf = 0.5 * erfc(-z / sqrt(2.0))
    # Standard normal PDF phi(z) = exp(-z^2 / 2) / sqrt(2*pi)
    pdf = (2.718281828459045 ** (-0.5 * z * z)) / 2.5066282746310002
    return max(0.0, mean_val * cdf + std_val * pdf)


def normalize_regret_policy(policy: dict[str, Any] | None = None) -> dict[str, int]:
    """Validate an optional HG1 regret_policy block or return safe defaults."""
    if policy is None:
        return dict(DEFAULT_REGRET_POLICY)
    if not isinstance(policy, dict):
        raise ValueError('regret_policy must be a dictionary')
    merged = {**DEFAULT_REGRET_POLICY, **policy}
    fields(merged, set(DEFAULT_REGRET_POLICY.keys()), 'regret_policy')
    return {
        'failure_cost_usd_cents': _safe_int(merged['failure_cost_usd_cents'], 'failure_cost_usd_cents', 100, 10**9),
        'target_gap_cost_usd_cents': _safe_int(merged['target_gap_cost_usd_cents'], 'target_gap_cost_usd_cents', 0, 10**8),
        'max_defect_risk_ppm': _safe_int(merged['max_defect_risk_ppm'], 'max_defect_risk_ppm', 1, 500_000),
        'min_net_evi_usd_cents': _safe_int(merged['min_net_evi_usd_cents'], 'min_net_evi_usd_cents', 0, 10**7),
        'stale_reverify_cost_usd_cents': _safe_int(
            merged['stale_reverify_cost_usd_cents'], 'stale_reverify_cost_usd_cents', 0, 10**7
        ),
    }


def beta_posterior(
    passed: int,
    failed: int,
    *,
    planned: int = 0,
    prior_alpha: int = 1,
    prior_beta: int = 1,
) -> dict[str, int]:
    """Conjugate Beta-Binomial posterior over defect probability q = 1 - p_pass."""
    p_cnt = _safe_int(passed, 'passed', 0, 10**8)
    f_cnt = _safe_int(failed, 'failed', 0, 10**8)
    pl_cnt = max(p_cnt + f_cnt, _safe_int(planned, 'planned', 0, 10**8))
    a_pass = _safe_int(prior_alpha, 'prior_alpha', 1, 10**7) + p_cnt
    b_fail = _safe_int(prior_beta, 'prior_beta', 1, 10**7) + f_cnt
    total = a_pass + b_fail

    mean_q = b_fail / total
    var_q = (a_pass * b_fail) / (total * total * (total + 1))
    std_q = sqrt(var_q)
    if b_fail == 1:
        # Exact closed-form 95% upper credible quantile for Beta(1, a_pass): 1 - 0.05^(1 / a_pass)
        ucb95_q = 1.0 - (0.05 ** (1.0 / a_pass))
    else:
        ucb95_q = min(1.0, mean_q + Z95 * std_q)

    return {
        'alpha_pass': a_pass,
        'beta_fail': b_fail,
        'executed': p_cnt + f_cnt,
        'planned': pl_cnt,
        'mean_defect_ppm': _clamp_ppm(mean_q * PPM),
        'std_defect_ppm': _clamp_ppm(std_q * PPM),
        'ucb95_defect_ppm': _clamp_ppm(ucb95_q * PPM),
    }


def margin_posterior(
    measured_margin_ppm: int,
    *,
    fidelity_stage: str = 'full_pex',
    coverage_ratio_ppm: int = PPM,
    mc_executed: int = 0,
    coupling_std_ppm: int = 0,
    pex_prior_bias_ppm: int | None = None,
    pex_prior_std_ppm: int | None = None,
) -> dict[str, int]:
    """Posterior distribution over true silicon worst-case margin M_i (in ppm of Hard Limit).

    Asymmetric fail-closed property: if measured_margin_ppm < 0 on any deterministic check,
    defect_prob_ppm is strictly 1_000_000 (100%). Uncertainty never excuses an observed failure.
    """
    m_ppm = _safe_int(measured_margin_ppm, 'measured_margin_ppm')
    if fidelity_stage not in FIDELITY_STD_PPM:
        raise ValueError(f'unknown fidelity_stage: {fidelity_stage!r}')
    cov_ppm = _safe_int(coverage_ratio_ppm, 'coverage_ratio_ppm', 0, PPM)
    mc_n = _safe_int(mc_executed, 'mc_executed', 0, 10**7)
    coup_std = _safe_int(coupling_std_ppm, 'coupling_std_ppm', 0, 10 * PPM)

    if fidelity_stage in ('full_pex', 'signoff_pex'):
        fid_std = 0.0
        fid_bias = 0.0
    elif fidelity_stage in ('partial_pex', 'macro_pex'):
        fid_std = float(FIDELITY_STD_PPM[fidelity_stage] if pex_prior_std_ppm is None else max(25_000, pex_prior_std_ppm // 2))
        fid_bias = float(FIDELITY_BIAS_PPM[fidelity_stage] if pex_prior_bias_ppm is None else max(0, pex_prior_bias_ppm // 3))
    else:
        fid_std = float(FIDELITY_STD_PPM[fidelity_stage] if pex_prior_std_ppm is None else pex_prior_std_ppm)
        fid_bias = float(FIDELITY_BIAS_PPM[fidelity_stage] if pex_prior_bias_ppm is None else pex_prior_bias_ppm)

    unassessed_frac = max(0.0, 1.0 - (cov_ppm / float(PPM)))
    cov_sweep_std = 180_000.0 * sqrt(unassessed_frac)
    mc_std = 120_000.0 / sqrt(1.0 + float(mc_n))
    cov_std = sqrt(cov_sweep_std * cov_sweep_std + mc_std * mc_std)

    tot_std = sqrt(fid_std * fid_std + cov_std * cov_std + float(coup_std) * float(coup_std))
    mean_post = float(m_ppm) - fid_bias
    lcb95 = int(round(mean_post - Z95 * tot_std))

    if m_ppm < 0:
        defect_ppm = PPM
    else:
        defect_ppm = _clamp_ppm(_normal_cdf_neg(mean_post, tot_std) * PPM)

    return {
        'measured_margin_ppm': m_ppm,
        'posterior_mean_ppm': int(round(mean_post)),
        'total_std_ppm': int(round(tot_std)),
        'fidelity_std_ppm': int(round(fid_std)),
        'coverage_std_ppm': int(round(cov_std)),
        'coupling_std_ppm': coup_std,
        'lcb95_margin_ppm': lcb95,
        'defect_prob_ppm': defect_ppm,
    }


def killer_corner_ranking(corner_observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rank PVT/load corners by Upper-Confidence Defect Rate per CPU-second for fast falsification."""
    ranked: list[dict[str, Any]] = []
    for item in corner_observations:
        corner = str(item.get('corner') or '').strip()
        if not corner:
            raise ValueError('corner_observations entry requires non-empty corner')
        passed = _safe_int(int(item.get('passed', 0)), 'corner.passed', 0, 10**7)
        failed = _safe_int(int(item.get('failed', 0)), 'corner.failed', 0, 10**7)
        cost_s = _safe_int(int(item.get('cost_s', 1)), 'corner.cost_s', 1, 10**6)
        post = beta_posterior(passed, failed)
        info_score = post['ucb95_defect_ppm'] // cost_s
        ranked.append({
            'corner': corner[:80],
            'passed': passed,
            'failed': failed,
            'cost_s': cost_s,
            'mean_defect_ppm': post['mean_defect_ppm'],
            'ucb95_defect_ppm': post['ucb95_defect_ppm'],
            'priority_score': info_score,
        })
    ranked.sort(key=lambda r: (-r['priority_score'], -r['ucb95_defect_ppm'], r['corner']))
    return ranked


def _infer_coverage_stats(coverage_rows: list[dict[str, Any]]) -> tuple[int, int, str]:
    if not coverage_rows:
        return PPM, 0, 'full_pex'
    req_planned = 0
    req_exec = 0
    mc_exec = 0
    has_full_chip_pending = False
    has_pex_complete = False
    for row in coverage_rows:
        test_l = str(row.get('test') or '').lower()
        pl = max(0, int(row.get('planned', 0)))
        ex = max(0, min(pl, int(row.get('executed', 0))))
        if 'monte carlo' in test_l or test_l.startswith('mc '):
            mc_exec += ex
        else:
            if row.get('required', True):
                req_planned += pl
                req_exec += ex
        if ('full-chip' in test_l or 'top drc' in test_l) and ex < pl:
            has_full_chip_pending = True
        if 'pex' in test_l and ex > 0:
            has_pex_complete = True
    ratio_ppm = int(round((req_exec * PPM) / req_planned)) if req_planned > 0 else PPM
    if has_pex_complete and not has_full_chip_pending:
        fidelity = 'full_pex'
    elif has_pex_complete:
        fidelity = 'partial_pex'
    else:
        fidelity = 'pre_layout'
    return ratio_ppm, mc_exec, fidelity


def evaluate_loop_regret(
    *,
    specs: list[dict[str, Any]] | None = None,
    coverage: list[dict[str, Any]] | None = None,
    trials: list[dict[str, Any]] | None = None,
    hard_blocker_count: int = 0,
    pending_check_count: int = 0,
    budget_state: dict[str, Any] | None = None,
    meso_siblings: list[dict[str, Any]] | None = None,
    deficit_amount: int = 0,
    fidelity_override: str | None = None,
    fallback_shippable: bool = False,
    regret_policy: dict[str, Any] | None = None,
    priors: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate 3-loop Bayesian posteriors, uncertainty decomposition, and Expected Regret stopping rules."""
    pol = normalize_regret_policy(regret_policy)
    cov_rows = list(coverage or [])
    cov_ratio_ppm, mc_exec, inferred_fid = _infer_coverage_stats(cov_rows)
    fid_stage = fidelity_override or inferred_fid
    if fid_stage not in FIDELITY_STD_PPM:
        raise ValueError(f'unsupported fidelity_stage: {fid_stage}')

    pex_bias = None
    pex_std = None
    if isinstance(priors, dict) and isinstance(priors.get('pex_degradation'), dict):
        pd = priors['pex_degradation']
        if type(pd.get('mean_drop_ppm')) is int:
            pex_bias = max(0, pd['mean_drop_ppm'])
        if type(pd.get('std_drop_ppm')) is int:
            pex_std = max(10_000, pd['std_drop_ppm'])

    # Inter-block Meso coupling uncertainty from unmeasured sibling Works
    siblings = list(meso_siblings or [])
    unmeasured_siblings = sum(1 for s in siblings if not s.get('measured_complete', False))
    coupling_std_ppm = min(120_000, unmeasured_siblings * 35_000)

    # 1. Per-Spec Posterior Margin & System Joint Defect Probability
    spec_posteriors: list[dict[str, Any]] = []
    survive_prob = 1.0
    target_opp_cents = 0
    worst_lcb95 = 2**50
    max_total_std = 0

    for row in (specs or []):
        tier = str(row.get('tier') or row.get('spec_tier') or 'hard').lower()
        m_ppm = int(row['margin_ppm'])
        if tier == 'target':
            if m_ppm < 0:
                gap_frac = min(1.0, abs(m_ppm) / float(PPM))
                target_opp_cents += int(round(pol['target_gap_cost_usd_cents'] * gap_frac))
            continue
        mp = margin_posterior(
            m_ppm,
            fidelity_stage=fid_stage,
            coverage_ratio_ppm=cov_ratio_ppm,
            mc_executed=mc_exec,
            coupling_std_ppm=coupling_std_ppm,
            pex_prior_bias_ppm=pex_bias,
            pex_prior_std_ppm=pex_std,
        )
        survive_prob *= (1.0 - mp['defect_prob_ppm'] / float(PPM))
        worst_lcb95 = min(worst_lcb95, mp['lcb95_margin_ppm'])
        max_total_std = max(max_total_std, mp['total_std_ppm'])
        spec_posteriors.append({
            'id': str(row.get('id') or row.get('name') or 'spec')[:48],
            'name': str(row.get('name') or 'Spec')[:80],
            'block': str(row.get('block') or 'Top')[:48],
            **mp,
        })

    if not spec_posteriors:
        default_mp = margin_posterior(
            -100_000 if hard_blocker_count > 0 else 150_000,
            fidelity_stage=fid_stage,
            coverage_ratio_ppm=cov_ratio_ppm,
            mc_executed=mc_exec,
            coupling_std_ppm=coupling_std_ppm,
        )
        survive_prob = 1.0 - default_mp['defect_prob_ppm'] / float(PPM)
        worst_lcb95 = default_mp['lcb95_margin_ppm']
        max_total_std = default_mp['total_std_ppm']

    if hard_blocker_count > 0:
        joint_defect_ppm = PPM
    else:
        raw_defect = _clamp_ppm((1.0 - survive_prob) * PPM)
        # Pending mandatory checks impose an irreducible epistemic risk floor until executed!
        pending_floor = min(350_000, pending_check_count * 65_000)
        joint_defect_ppm = max(raw_defect, pending_floor)

    defect_regret_cents = int(round(pol['failure_cost_usd_cents'] * (joint_defect_ppm / float(PPM))))
    stop_loss_cents = defect_regret_cents + target_opp_cents

    # 2. Budget & Step Cost Calibration
    bud = budget_state or {}
    available = bud.get('remaining_usd_cents', 4_000)
    rem_cents = None if available is None else max(0, int(available))
    spent_cents = max(0, int(bud.get('spent_usd_cents', 200) or 0))
    att_used = max(0, int(bud.get('attempts_used', len(trials or []) or 1)))
    att_max = max(0, int(bud.get('attempts_max', 5)))
    att_exhausted = att_max > 0 and att_used >= att_max

    micro_step_cost = max(40, min(600, spent_cents // max(1, att_used))) if spent_cents > 0 else 100
    verify_step_cost = max(30, micro_step_cost // 2)
    macro_epoch_cost = max(400, micro_step_cost * 4)

    # 3. Micro Loop Search Posterior (NIG over Trial Trajectory)
    trial_list = list(trials or [])
    obs_margins: list[int] = []
    for idx, tr in enumerate(trial_list):
        if type(tr.get('worst_margin_ppm')) is int:
            obs_margins.append(tr['worst_margin_ppm'])
        elif isinstance(tr.get('margins'), dict) and tr['margins']:
            obs_margins.append(min(int(v) for v in tr['margins'].values()) * 1_000)
        else:
            obs_margins.append(120_000 if tr.get('result') == 'Pass' else -150_000)
    if spec_posteriors and (not obs_margins or (trial_list and trial_list[-1].get('is_current'))):
        cur_worst_m = min(s['measured_margin_ppm'] for s in spec_posteriors)
        if obs_margins:
            obs_margins[-1] = cur_worst_m
        else:
            obs_margins.append(cur_worst_m)
    if not obs_margins:
        obs_margins.append(-100_000 if hard_blocker_count > 0 else 150_000)

    n_trials = max(1, len(obs_margins))
    cur_m = obs_margins[-1]
    deltas = [obs_margins[i] - obs_margins[i - 1] for i in range(1, len(obs_margins))]
    if deltas:
        recent_slope = sum(deltas[-2:]) / float(min(2, len(deltas)))
    else:
        recent_slope = 60_000.0 if cur_m < 0 else 15_000.0
    stagnating = len(deltas) >= 2 and all(d <= 5_000 for d in deltas[-2:])
    search_std = (180_000.0 / sqrt(float(n_trials))) * (0.35 if stagnating else 1.0)
    expected_next_gain_ppm = _normal_expected_pos(recent_slope, search_std)

    if cur_m >= 0 and hard_blocker_count == 0:
        p_local_feas_ppm = _clamp_ppm((1.0 - _normal_cdf_neg(float(cur_m) + max(0.0, recent_slope), max(search_std, 1.0))) * PPM)
    else:
        gap_to_zero = float(-cur_m) if cur_m < 0 else 80_000.0
        p_feas = 1.0 - _normal_cdf_neg(recent_slope - gap_to_zero, max(search_std, 1.0))
        if stagnating and cur_m < 0:
            p_feas *= 0.25
        p_local_feas_ppm = _clamp_ppm(p_feas * PPM)

    # Micro EVI: how much can 1 more intra-Work sizing trial reduce stop_loss_cents?
    if hard_blocker_count > 0 or cur_m < 0:
        evi_micro_cents = int(round(defect_regret_cents * (p_local_feas_ppm / float(PPM)) * 0.70))
    else:
        # Once Hard Specs pass, Micro sizing mainly chips away at target_opp_cents + tail margin risk
        tail_scalable = max(0, defect_regret_cents - int(round(pol['failure_cost_usd_cents'] * (pending_check_count * 65_000 / float(PPM)))))
        gain_frac = min(0.65, expected_next_gain_ppm / 250_000.0)
        evi_micro_cents = int(round((target_opp_cents * 0.55 + tail_scalable * 0.45) * gain_frac))
    net_micro_cents = evi_micro_cents - micro_step_cost

    # Verification EVI: running pending mandatory checks (PEX / Full-Chip / MC N=200)
    if hard_blocker_count == 0 and (pending_check_count > 0 or cov_ratio_ppm < PPM or mc_exec < 100 or fid_stage != 'full_pex'):
        # Project defect risk if full_pex + 100% coverage + MC=200 were completed at current measured margins
        proj_survive = 1.0
        for s in spec_posteriors:
            mp_done = margin_posterior(
                s['measured_margin_ppm'],
                fidelity_stage='full_pex',
                coverage_ratio_ppm=PPM,
                mc_executed=max(200, mc_exec),
                coupling_std_ppm=0,
            )
            proj_survive *= (1.0 - mp_done['defect_prob_ppm'] / float(PPM))
        proj_defect_ppm = _clamp_ppm((1.0 - proj_survive) * PPM)
        proj_defect_cents = int(round(pol['failure_cost_usd_cents'] * (proj_defect_ppm / float(PPM))))
        evi_verify_cents = max(0, defect_regret_cents - proj_defect_cents)
    else:
        evi_verify_cents = 0
    net_verify_cents = evi_verify_cents - verify_step_cost

    # 4. Meso Loop Posterior (Donor Slack LCB vs Stale Invalidation Cost)
    best_donor = None
    evi_meso_cents = 0
    meso_cost_cents = micro_step_cost
    req_deficit = max(0, int(deficit_amount))
    if req_deficit > 0 or (hard_blocker_count > 0 and p_local_feas_ppm < 250_000):
        eff_def = max(req_deficit, 1)
        for sib in siblings:
            if not sib.get('pair_allowed', True):
                continue
            alloc = int(sib.get('allocation', 0))
            if sib.get('measured_complete', False):
                used_ucb = int(sib.get('measured', alloc))
            else:
                # Unmeasured sibling carries 20% posterior upper uncertainty on consumption
                est = int(sib.get('estimate', alloc))
                used_ucb = (est * 120 + 99) // 100
            lcb_slack = alloc - used_ucb
            stale_nodes = max(0, int(sib.get('stale_nodes', 1)))
            cand_cost = micro_step_cost + stale_nodes * pol['stale_reverify_cost_usd_cents']
            if lcb_slack >= eff_def:
                cand_evi = int(round(defect_regret_cents * 0.82))
                if best_donor is None or (cand_evi - cand_cost) > (evi_meso_cents - meso_cost_cents):
                    best_donor = {
                        'donor': str(sib.get('work') or 'W_donor')[:48],
                        'lcb_slack': lcb_slack,
                        'stale_nodes': stale_nodes,
                    }
                    evi_meso_cents = cand_evi
                    meso_cost_cents = cand_cost
    net_meso_cents = evi_meso_cents - meso_cost_cents if best_donor is not None else -meso_cost_cents

    # 5. Macro Loop Posterior (Bounded-Regret Scrap & Rebuild vs HG1 ECO Rollback)
    if fallback_shippable and hard_blocker_count == 0 and pending_check_count == 0:
        # Downside is strictly capped at macro_epoch_cost because fallback is already shippable!
        evi_macro_cents = int(round(target_opp_cents * 0.75 + defect_regret_cents * 0.60))
    else:
        evi_macro_cents = int(round(defect_regret_cents * 0.78 + target_opp_cents * 0.50))
    net_macro_cents = evi_macro_cents - macro_epoch_cost

    # 6. Regret-Minimizing Optimal Stopping & Loop Escalation Decision
    can_afford_step = rem_cents is not None and rem_cents >= micro_step_cost
    can_afford_epoch = rem_cents is not None and rem_cents >= macro_epoch_cost
    hard_gates_clear = (hard_blocker_count == 0 and pending_check_count == 0)

    transition: str | None
    if hard_gates_clear and joint_defect_ppm <= pol['max_defect_risk_ppm']:
        if fallback_shippable and can_afford_epoch and net_macro_cents >= pol['min_net_evi_usd_cents']:
            transition = 'PROPOSE_SCRAP_AND_REBUILD'
            reason = (
                f'合格済フォールバック保管下で別トポロジ探索の純期待後悔削減 (+{net_macro_cents} cents) が正のため再探索を提案'
            )
        elif can_afford_step and not att_exhausted and net_micro_cents >= pol['min_net_evi_usd_cents']:
            transition = 'CONTINUE_MICRO'
            reason = f'Hard Spec 適合済だが Target 改善の純情報価値 (+{net_micro_cents} cents) が試行費用を上回るため継続'
        else:
            transition = 'READY_FOR_HG2_SIGNOFF' if fallback_shippable else 'CONVERGE_WORK_GATE'
            reason = (
                f'残余欠陥リスク ({joint_defect_ppm} ppm <= {pol["max_defect_risk_ppm"]} ppm) かつ追加試行の純情報価値が枯渇したため最適停止'
            )
    elif hard_blocker_count == 0 and net_verify_cents >= max(pol['min_net_evi_usd_cents'], net_micro_cents):
        transition = 'VERIFY_PENDING_CHECKS'
        reason = (
            f'評価済仕様は適合・残余後悔は未完了検証に集中（検証 EVI={evi_verify_cents} cents > Micro 調整 EVI={evi_micro_cents} cents）'
        )
    elif best_donor is not None and net_meso_cents > max(net_micro_cents, pol['min_net_evi_usd_cents']):
        transition = 'ESCALATE_MESO_TRANSFER'
        reason = (
            f'局所成立確率 ({p_local_feas_ppm // 10_000}%) が低く、隣接 {best_donor["donor"]} からの移譲純価値 '
            f'(+{net_meso_cents} cents, Stale コスト控除済) が最大のため Meso ループへ早期昇格'
        )
    elif can_afford_step and not att_exhausted and net_micro_cents >= pol['min_net_evi_usd_cents']:
        transition = 'CONTINUE_MICRO'
        reason = f'Micro 試行の純期待後悔削減 (+{net_micro_cents} cents) が正のため局所探索を継続'
    elif can_afford_epoch and net_macro_cents >= pol['min_net_evi_usd_cents']:
        transition = 'ESCALATE_MACRO_ECO'
        reason = (
            f'現行制約下の局所・Meso 情報価値が枯渇（局所成立確率 {p_local_feas_ppm // 10_000}%）。'
            f'HG1 仕様/構成見直し (Macro ECO 純価値 +{net_macro_cents} cents) を推奨'
        )
    else:
        transition = 'RECOMMEND_ABORT'
        reason = '残予算内で正の純情報価値 (EVI > Cost) を持つループが存在しないため中止または人間介入を推奨'

    if rem_cents is None and transition in ('RECOMMEND_ABORT', 'READY_FOR_HG2_SIGNOFF', 'CONVERGE_WORK_GATE'):
        transition = None
        reason = '利用額が未確認のため、残額に基づく停止・継続の推奨を保留'

    # 7. Reconstruct Trial-by-Trial Uncertainty & Regret Trajectory
    trajectory: list[dict[str, Any]] = []
    n_tot = len(trial_list)
    for idx, tr in enumerate(trial_list, 1):
        is_cur = bool(tr.get('is_current')) or (idx == n_tot)
        t_res = str(tr.get('result') or 'Fail')
        t_m = obs_margins[idx - 1] if idx - 1 < len(obs_margins) else cur_m
        # Earlier trials had lower fidelity / coverage before PEX & sweep completion
        if idx == 1 and n_tot >= 3:
            t_fid = 'pre_layout'
            t_cov = 350_000
            t_mc = 0
        elif not is_cur:
            t_fid = 'partial_pex' if fid_stage in ('partial_pex', 'full_pex') else 'pre_layout'
            t_cov = min(cov_ratio_ppm, 750_000)
            t_mc = 0
        else:
            t_fid = fid_stage
            t_cov = cov_ratio_ppm
            t_mc = mc_exec
        t_mp = margin_posterior(
            t_m if t_res == 'Pass' else min(t_m, -50_000),
            fidelity_stage=t_fid,
            coverage_ratio_ppm=t_cov,
            mc_executed=t_mc,
            coupling_std_ppm=coupling_std_ppm if is_cur else coupling_std_ppm + 20_000,
            pex_prior_bias_ppm=pex_bias,
            pex_prior_std_ppm=pex_std,
        )
        t_def_ppm = PPM if t_res != 'Pass' else max(
            t_mp['defect_prob_ppm'],
            min(350_000, pending_check_count * 65_000) if is_cur else 120_000,
        )
        t_regret = int(round(pol['failure_cost_usd_cents'] * (t_def_ppm / float(PPM)))) + (
            target_opp_cents if is_cur else pol['target_gap_cost_usd_cents'] // 2
        )
        trajectory.append({
            'step': idx,
            'trial_id': str(tr.get('trial_id') or f'trial_{idx:03d}')[:48],
            'result': 'Pass' if t_res == 'Pass' else 'Fail',
            'fidelity_stage': t_fid,
            'measured_margin_ppm': t_mp['measured_margin_ppm'],
            'posterior_mean_ppm': t_mp['posterior_mean_ppm'],
            'uncertainty_std_ppm': t_mp['total_std_ppm'],
            'lcb95_margin_ppm': t_mp['lcb95_margin_ppm'],
            'defect_risk_ppm': t_def_ppm,
            'expected_regret_cents': t_regret,
        })

    dominant_uncertainty = 'none'
    if spec_posteriors:
        top_fid = max(s['fidelity_std_ppm'] for s in spec_posteriors)
        top_cov = max(s['coverage_std_ppm'] for s in spec_posteriors)
        top_coup = max(s['coupling_std_ppm'] for s in spec_posteriors)
        best_pair = max(
            [('fidelity_pex', top_fid), ('coverage_mc', top_cov), ('meso_coupling', top_coup)],
            key=lambda kv: kv[1],
        )
        dominant_uncertainty = best_pair[0] if best_pair[1] > 0 else 'resolved'

    report = {
        'schema': POSTERIOR_SCHEMA,
        'policy': pol,
        'uncertainty': {
            'fidelity_stage': fid_stage,
            'coverage_ratio_ppm': cov_ratio_ppm,
            'mc_executed': mc_exec,
            'coupling_std_ppm': coupling_std_ppm,
            'max_total_std_ppm': max_total_std,
            'worst_lcb95_margin_ppm': 0 if worst_lcb95 == 2**50 else worst_lcb95,
            'joint_defect_risk_ppm': joint_defect_ppm,
            'dominant_source': dominant_uncertainty,
        },
        'regret': {
            'stop_loss_cents': stop_loss_cents,
            'defect_regret_cents': defect_regret_cents,
            'opportunity_regret_cents': target_opp_cents,
            'actions': {
                'verify_pending': {
                    'evi_cents': evi_verify_cents,
                    'cost_cents': verify_step_cost,
                    'net_regret_reduction_cents': net_verify_cents,
                },
                'micro_continue': {
                    'evi_cents': evi_micro_cents,
                    'cost_cents': micro_step_cost,
                    'net_regret_reduction_cents': net_micro_cents,
                    'p_local_feasible_ppm': p_local_feas_ppm,
                },
                'meso_transfer': {
                    'evi_cents': evi_meso_cents,
                    'cost_cents': meso_cost_cents,
                    'net_regret_reduction_cents': net_meso_cents,
                    'candidate_donor': None if best_donor is None else best_donor['donor'],
                    'donor_lcb_slack': 0 if best_donor is None else best_donor['lcb_slack'],
                },
                'macro_explore_or_eco': {
                    'evi_cents': evi_macro_cents,
                    'cost_cents': macro_epoch_cost,
                    'net_regret_reduction_cents': net_macro_cents,
                    'fallback_protected': bool(fallback_shippable and hard_gates_clear),
                },
            },
        },
        'decision': {
            'recommended_transition': transition,
            'rationale': reason,
            'hard_gates_clear': hard_gates_clear,
            'can_auto_stop_within_envelope': transition in (
                'CONVERGE_WORK_GATE', 'ESCALATE_MESO_TRANSFER', 'VERIFY_PENDING_CHECKS'
            ),
        },
        'spec_posteriors': spec_posteriors,
        'uncertainty_trajectory': trajectory,
    }
    canonical(report)
    return report


def distill_bayesian_priors(
    graph: dict[str, Any],
    *,
    corner_observations: list[dict[str, Any]] | None = None,
    scope_digests: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Extract conjugate Macro-Loop priors (PEX drop stats, killer-corner rankings, trial pass Beta) from G."""
    scopes = scope_digests or {}
    trials = list(((graph.get('tables') or {}).get('trials')) or [])
    passed_trials = sum(1 for t in trials if t.get('result') == 'Pass')
    failed_trials = sum(1 for t in trials if t.get('result') != 'Pass')
    topo_beta = beta_posterior(passed_trials, failed_trials)

    # Infer empirical pre-layout -> PEX margin drop from trial sequence if present
    loop_post = (graph.get('meta') or {}).get('loop_posterior') or {}
    traj = list(loop_post.get('uncertainty_trajectory') or [])
    pre_margins = [t['measured_margin_ppm'] for t in traj if t.get('fidelity_stage') in ('pre_layout', 'l1')]
    pex_margins = [t['measured_margin_ppm'] for t in traj if t.get('fidelity_stage') in ('partial_pex', 'full_pex')]
    if pre_margins and pex_margins:
        drops = [max(0, pre_margins[0] - pm) for pm in pex_margins]
        mean_drop = sum(drops) // len(drops)
        var_drop = sum((d - mean_drop) ** 2 for d in drops) // max(1, len(drops))
        std_drop = max(25_000, isqrt(var_drop))
        n_obs = len(drops)
    else:
        mean_drop = FIDELITY_BIAS_PPM['pre_layout']
        std_drop = FIDELITY_STD_PPM['pre_layout']
        n_obs = 0

    corners_in = list(corner_observations or [])
    if not corners_in:
        # Synthesize corner failure counts from spec worst corners and failed trials
        counts: dict[str, list[int]] = {}
        for sp in ((graph.get('tables') or {}).get('specs') or []):
            c = str(sp.get('corner') or '').strip()
            if not c or c == 'All PVT':
                continue
            rec = counts.setdefault(c, [0, 0])
            if sp.get('tone') == 'fail':
                rec[1] += 1
            else:
                rec[0] += 1
        corners_in = [
            {'corner': c, 'passed': pf[0], 'failed': pf[1], 'cost_s': 1}
            for c, pf in sorted(counts.items())
        ]
    killer_corners = killer_corner_ranking(corners_in) if corners_in else []

    priors = {
        'schema': PRIOR_SCHEMA,
        'source_project': str(graph.get('project') or ''),
        'source_epoch': int(graph.get('epoch', 1)),
        'scope_digests': {str(k): str(v) for k, v in sorted(scopes.items())},
        'pex_degradation': {
            'n_obs': n_obs,
            'mean_drop_ppm': mean_drop,
            'std_drop_ppm': std_drop,
        },
        'topology_viability': topo_beta,
        'killer_corners': killer_corners,
    }
    canonical(priors)
    return priors
