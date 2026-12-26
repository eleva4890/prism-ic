"""Pre-HG1 specification disambiguation (prism-interview) and adversarial consensus (prism-ralplan).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic):
1. Stage 1 (`prism-interview` / `prism.intent-spec/v1`):
   Scores ambiguity across 6 Mixed-Signal IC specification dimensions in integer permille
   and gates transition into `prism-ralplan` on weighted ambiguity <= 150 permille (15%)
   and per-dimension clarity >= 700 permille (70%), emitting at most one highest-leverage
   disambiguation question at a time.
2. Stage 2 (`prism-ralplan` / `prism.ralplan/v1` + `prism.feasibility-study/v1`):
   Couples Architecture/DAG option comparison, deterministic Feasibility Study (physics bounds +
   PDK probes + >= 15% physical budget reserve), Walking Skeleton E2E proof (including 1-byte
   write_scope tamper rejection), executable Pre-Mortem testbench bindings, Challenger steelman
   review, Cross-Vendor Critic adversarial loophole audit, and Macro Loop guard continuity
   under a single cryptographic snapshot SHA-256.
"""
import re
from typing import Any

from .analysis import text, vendor
from .assurance import independent_reviewer
from .canonical import canonical, digest, fields, hex_digest

INTENT_SCHEMA = 'prism.intent-spec/v1'
INTERVIEW_GATE_SCHEMA = 'prism.interview-gate/v1'
FEASIBILITY_SCHEMA = 'prism.feasibility-study/v1'
RALPLAN_SCHEMA = 'prism.ralplan/v1'
PRE_HG1_GATE_SCHEMA = 'prism.pre-hg1-gate/v1'

DIMENSION_WEIGHTS: dict[str, int] = {
    'process_shuttle_boundary': 200,
    'power_clock_interface': 150,
    'hard_must_vs_target_specs': 250,
    'pvt_mc_verification_scope': 150,
    'tradeoff_hierarchy': 150,
    'resource_abort_policy': 100,
}

DIMENSION_LABELS: dict[str, str] = {
    'process_shuttle_boundary': 'Process / Shuttle / Area & Tile Boundary',
    'power_clock_interface': 'Power Domains / Clocks / Pin & Kelvin Interface',
    'hard_must_vs_target_specs': 'Hard Spec (Disqualification) vs Optimization Targets',
    'pvt_mc_verification_scope': 'PVT Corners / Monte Carlo / Post-PEX Signoff Scope',
    'tradeoff_hierarchy': 'Engineering Trade-off Hierarchy & Freeze Boundary',
    'resource_abort_policy': 'Exploration Spend Cap & Automatic Stop Rules',
}

FEASIBILITY_VERDICTS = ('FEASIBLE', 'FEASIBLE_WITH_CONSTRAINTS', 'INFEASIBLE')
RALPLAN_STATUSES = ('CONSENSUS_APPROVED', 'ITERATING', 'ESCALATED_INFEASIBLE', 'BLOCKED')
PRE_MORTEM_CATEGORIES = ('physics_cliff', 'reward_hacking', 'integration_drift')
DEFAULT_MIN_RESERVE_PERMILLE = 150
MITIGATION_REF_KINDS = (
    'work_check',
    'work_corner',
    'plot_plan',
    'dut_equivalence',
    'write_scope_lock',
)


def resolve_reserve_policy(
    budget: dict[str, Any] | None = None,
    cli_min_reserve_permille: int | None = None,
) -> dict[str, Any]:
    """Resolve effective physical reserve thresholds.

    Invocation arguments (`cli_min_reserve_permille`) may only tighten (>= 150 permille);
    any relaxation below 15% or fixed-tile committed-area accounting MUST be declared and
    frozen inside `governance/budget.yaml` (`reserve_policy`) with a human-reviewable rationale.
    """
    if cli_min_reserve_permille is not None:
        if type(cli_min_reserve_permille) is not int or not (0 <= cli_min_reserve_permille <= 500):
            raise ValueError('min_reserve_permille must be an integer in [150, 500]')
        if cli_min_reserve_permille < DEFAULT_MIN_RESERVE_PERMILLE:
            raise ValueError(
                'min_reserve_permille cannot be lowered below 150 via CLI/workflow arguments; '
                'declare a frozen reserve_policy with rationale in governance/budget.yaml'
            )

    base_min = DEFAULT_MIN_RESERVE_PERMILLE
    per_axis: dict[str, int] = {}
    fixed_committed: dict[str, dict[str, Any]] = {}
    rationale = ''

    raw_rp = budget.get('reserve_policy') if isinstance(budget, dict) else None
    if raw_rp is not None:
        if not isinstance(raw_rp, dict):
            raise ValueError('budget.reserve_policy must be a mapping')
        allowed_rp = {'min_reserve_permille', 'per_axis_min_reserve_permille', 'fixed_committed', 'rationale'}
        unknown_rp = sorted(set(raw_rp) - allowed_rp)
        if unknown_rp:
            raise ValueError('unexpected keys in budget.reserve_policy: ' + ', '.join(unknown_rp))
        if 'min_reserve_permille' in raw_rp:
            base_min = _safe_int(
                raw_rp['min_reserve_permille'],
                'budget.reserve_policy.min_reserve_permille',
                0,
                500,
            )
        if 'per_axis_min_reserve_permille' in raw_rp:
            raw_pa = raw_rp['per_axis_min_reserve_permille']
            if not isinstance(raw_pa, dict):
                raise ValueError('budget.reserve_policy.per_axis_min_reserve_permille must be a mapping')
            for ax, val in sorted(raw_pa.items()):
                ax_key = _clean_line(ax, 'budget.reserve_policy.per_axis_min_reserve_permille.axis', 64)
                per_axis[ax_key] = _safe_int(
                    val,
                    f'budget.reserve_policy.per_axis_min_reserve_permille.{ax_key}',
                    0,
                    500,
                )
        if 'fixed_committed' in raw_rp:
            raw_fc = raw_rp['fixed_committed']
            if not isinstance(raw_fc, dict):
                raise ValueError('budget.reserve_policy.fixed_committed must be a mapping')
            for ax, entry in sorted(raw_fc.items()):
                ax_key = _clean_line(ax, 'budget.reserve_policy.fixed_committed.axis', 64)
                if not isinstance(entry, dict):
                    raise ValueError(
                        f'budget.reserve_policy.fixed_committed.{ax_key} must be a mapping '
                        'with {amount, target} naming the fixed Work or physical structure'
                    )
                fields(entry, {'amount', 'target'}, f'budget.reserve_policy.fixed_committed.{ax_key}')
                amt = _safe_int(
                    entry['amount'],
                    f'budget.reserve_policy.fixed_committed.{ax_key}.amount',
                    1,
                    2**52,
                )
                tgt = _clean_line(
                    entry['target'],
                    f'budget.reserve_policy.fixed_committed.{ax_key}.target',
                    120,
                )
                fixed_committed[ax_key] = {'amount': amt, 'target': tgt}
        if 'rationale' in raw_rp and raw_rp['rationale'] is not None:
            rationale = _clean_line(raw_rp['rationale'], 'budget.reserve_policy.rationale', 300)

    customized = (
        base_min < DEFAULT_MIN_RESERVE_PERMILLE
        or any(v < DEFAULT_MIN_RESERVE_PERMILLE for v in per_axis.values())
        or bool(fixed_committed)
    )
    if customized and not rationale:
        raise ValueError(
            'budget.reserve_policy requires a non-empty rationale whenever lowering reserve below 150 '
            'or declaring fixed_committed capacity'
        )

    eff_global = max(base_min, cli_min_reserve_permille) if cli_min_reserve_permille is not None else base_min
    eff_per_axis = {
        ax: (max(v, cli_min_reserve_permille) if cli_min_reserve_permille is not None else v)
        for ax, v in per_axis.items()
    }
    policy = {
        'min_reserve_permille': eff_global,
        'per_axis_min_reserve_permille': eff_per_axis,
        'fixed_committed': fixed_committed,
        'customized': customized,
        'rationale': rationale,
    }
    canonical(policy)
    return policy


_BILLING_MODES = ('metered', 'subscription', 'included')


def _is_placeholder_text(value: object) -> bool:
    if value is None or not isinstance(value, str):
        return True
    s = value.strip()
    return (
        not s
        or s.startswith('<')
        or s.endswith('>')
        or 'REPLACE_WITH' in s.upper()
        or s.upper() in ('TBD', 'TODO', 'UNFILLED', 'NONE')
    )


def _spend_cap_satisfied(spend_cap: dict[str, Any]) -> bool:
    """Distinguish flat-rate/subscription ($0 extra API spend) from metered API budgets (PHY-004)."""
    usd = spend_cap.get('hard_cap_usd_cents')
    cpu = spend_cap.get('max_cpu_minutes')
    if type(usd) is not int or type(cpu) is not int or cpu <= 0 or usd < 0:
        return False
    mode = spend_cap.get('billing_mode', 'metered')
    if mode not in _BILLING_MODES:
        return False
    if mode in ('subscription', 'included'):
        return True
    return usd > 0


def _clean_line(val: object, label: str, max_len: int = 240) -> str:
    s = ' '.join(str(val or '').split())
    if not s:
        raise ValueError(f'expected non-empty string for {label}')
    return text(s[:max_len], label)


def _fmt_permille_pct(permille: int) -> str:
    sign = '-' if permille < 0 else ''
    av = abs(permille)
    return f'{sign}{av // 10}.{av % 10}%'


def _opt_line(val: object, max_len: int = 240) -> str:
    s = ' '.join(str(val or '').split())
    if not s:
        return ''
    return s.replace('\x00', '')[:max_len]


def _safe_int(val: object, label: str, low: int = -(2**52), high: int = 2**52) -> int:
    if type(val) is not int or not (low <= val <= high):
        raise ValueError(f'expected integer in [{low}, {high}] for {label}')
    return val


def _string_list(val: object, label: str, *, allow_empty: bool = False, max_items: int = 64) -> list[str]:
    if not isinstance(val, list) or (not allow_empty and not val) or len(val) > max_items:
        raise ValueError(f'invalid string list for {label}')
    return [_clean_line(item, label) for item in val]


def _resolve_vendor(model: str) -> str | None:
    if not isinstance(model, str) or not model.strip():
        return None
    m = model.strip()
    v = vendor(m)
    if v is not None:
        return v
    if ':' not in m:
        return vendor(f'{m}:medium')
    return None


def scaled_margin_ppm(measured_scaled: int, limit_scaled: int, direction: str, unit: str = '') -> int:
    """Exact integer parts-per-million margin score without floating-point arithmetic."""
    u = unit.strip().lower()
    if u in ('err', 'error', 'errors', 'violation', 'violations') and limit_scaled == 0:
        return 1_000_000 if measured_scaled <= 0 else -1_000_000 * max(1, measured_scaled)
    delta = (measured_scaled - limit_scaled) if direction == 'min' else (limit_scaled - measured_scaled)
    denom = abs(limit_scaled) if limit_scaled != 0 else 1
    raw = (delta * 1_000_000) // denom
    return max(-(2**50), min(2**50, raw))


def validate_intent_spec(intent_spec: dict[str, Any]) -> str:
    """Validate Stage-1 IntentSpec (`prism.intent-spec/v1`) and return its canonical SHA-256."""
    if not isinstance(intent_spec, dict) or intent_spec.get('schema') != INTENT_SCHEMA:
        raise ValueError('unsupported intent spec schema')
    allowed = {
        'schema',
        'project',
        'epoch',
        'process_pdk',
        'summary',
        'dimensions',
        'specifications',
        'tradeoff_hierarchy',
        'spend_cap',
    }
    for opt in ('exclusions', 'eco_context', 'scored_by', 'interview_skipped', 'decision_provenance'):
        if opt in intent_spec:
            allowed.add(opt)
    fields(intent_spec, allowed, 'intent_spec')
    canonical(intent_spec)
    if 'interview_skipped' in intent_spec and type(intent_spec['interview_skipped']) is not bool:
        raise ValueError('intent_spec.interview_skipped must be bool')
    if 'decision_provenance' in intent_spec:
        prov = intent_spec['decision_provenance']
        if not isinstance(prov, list) or len(prov) > 128:
            raise ValueError('intent_spec.decision_provenance must be a list of at most 128 items')
        for idx_p, item in enumerate(prov, 1):
            p_allowed = {'id', 'dimension', 'source', 'answer'}
            if isinstance(item, dict):
                for p_opt in ('question', 'ts'):
                    if p_opt in item:
                        p_allowed.add(p_opt)
            fields(item, p_allowed, f'decision_provenance[{idx_p}]')
            _clean_line(item['id'], f'decision_provenance[{idx_p}].id', 48)
            if item['dimension'] not in DIMENSION_WEIGHTS and item['dimension'] != 'general':
                raise ValueError(f'invalid decision_provenance[{idx_p}].dimension: {item["dimension"]!r}')
            if item['source'] not in ('human', 'ai_recommended', 'delegated'):
                raise ValueError(
                    f'decision_provenance[{idx_p}].source must be human, ai_recommended, or delegated'
                )
            _clean_line(item['answer'], f'decision_provenance[{idx_p}].answer', 300)
            if 'question' in item and str(item['question']).strip():
                _clean_line(item['question'], f'decision_provenance[{idx_p}].question', 240)
            if 'ts' in item and str(item['ts']).strip():
                _clean_line(item['ts'], f'decision_provenance[{idx_p}].ts', 64)
    if 'scored_by' in intent_spec:
        sb = intent_spec['scored_by']
        fields(sb, {'role', 'agent', 'independent'}, 'intent_spec.scored_by')
        _clean_line(sb['role'], 'intent_spec.scored_by.role', 48)
        _clean_line(sb['agent'], 'intent_spec.scored_by.agent', 120)
        if type(sb['independent']) is not bool:
            raise ValueError('intent_spec.scored_by.independent must be bool')

    _clean_line(intent_spec['project'], 'intent_spec.project', 120)
    _safe_int(intent_spec['epoch'], 'intent_spec.epoch', 1, 10_000)
    pdk_val = _clean_line(intent_spec['process_pdk'], 'intent_spec.process_pdk', 160)
    if _is_placeholder_text(pdk_val):
        raise ValueError('intent_spec.process_pdk cannot be an unfilled template placeholder')
    _clean_line(intent_spec['summary'], 'intent_spec.summary', 300)

    dims = intent_spec['dimensions']
    fields(dims, set(DIMENSION_WEIGHTS.keys()), 'intent_spec.dimensions')
    for dim_key in DIMENSION_WEIGHTS:
        entry = dims[dim_key]
        dim_allowed = {'clarity_permille', 'summary', 'open_questions'}
        if isinstance(entry, dict) and 'evidence_basis' in entry:
            dim_allowed.add('evidence_basis')
        fields(entry, dim_allowed, f'dimensions.{dim_key}')
        _safe_int(entry['clarity_permille'], f'dimensions.{dim_key}.clarity_permille', 0, 1000)
        if not isinstance(entry['summary'], str):
            raise ValueError(f'dimensions.{dim_key}.summary must be str')
        if entry['summary'].strip():
            _clean_line(entry['summary'], f'dimensions.{dim_key}.summary', 300)
        if 'evidence_basis' in entry:
            if not isinstance(entry['evidence_basis'], str):
                raise ValueError(f'dimensions.{dim_key}.evidence_basis must be str')
            if entry['evidence_basis'].strip():
                _clean_line(entry['evidence_basis'], f'dimensions.{dim_key}.evidence_basis', 240)
        _string_list(entry['open_questions'], f'dimensions.{dim_key}.open_questions', allow_empty=True, max_items=16)

    specs = intent_spec['specifications']
    if not isinstance(specs, list):
        raise ValueError('intent_spec.specifications must be a list')
    seen_spec_ids: set[str] = set()
    for idx, sp in enumerate(specs, 1):
        sp_allowed = {
            'id',
            'block',
            'parameter',
            'tier',
            'direction',
            'limit_scaled',
            'scale',
            'limit_text',
            'unit',
            'conditions',
        }
        if isinstance(sp, dict) and 'target_text' in sp:
            sp_allowed.add('target_text')
        fields(sp, sp_allowed, f'specifications[{idx}]')
        sid = _clean_line(sp['id'], f'specifications[{idx}].id', 48)
        if sid in seen_spec_ids:
            raise ValueError(f'duplicate specification id: {sid}')
        seen_spec_ids.add(sid)
        _clean_line(sp['block'], f'specifications[{idx}].block', 64)
        _clean_line(sp['parameter'], f'specifications[{idx}].parameter', 96)
        if sp['tier'] not in ('hard', 'target'):
            raise ValueError(f'invalid specification tier for {sid}: {sp["tier"]!r}')
        if sp['direction'] not in ('min', 'max'):
            raise ValueError(f'invalid specification direction for {sid}: {sp["direction"]!r}')
        _safe_int(sp['limit_scaled'], f'specifications[{idx}].limit_scaled')
        _safe_int(sp['scale'], f'specifications[{idx}].scale', 1, 10**12)
        _clean_line(sp['limit_text'], f'specifications[{idx}].limit_text', 48)
        if not isinstance(sp['unit'], str):
            raise ValueError(f'specifications[{idx}].unit must be str')
        _clean_line(sp['conditions'], f'specifications[{idx}].conditions', 200)

    th = intent_spec['tradeoff_hierarchy']
    fields(
        th,
        {'non_negotiable', 'acceptable_compromises', 'delegated_to_ai', 'frozen_at_hg1'},
        'intent_spec.tradeoff_hierarchy',
    )
    for k in ('non_negotiable', 'acceptable_compromises', 'delegated_to_ai', 'frozen_at_hg1'):
        _string_list(th[k], f'tradeoff_hierarchy.{k}', allow_empty=True, max_items=24)

    sc = intent_spec['spend_cap']
    sc_allowed = {'hard_cap_usd_cents', 'max_cpu_minutes'}
    if isinstance(sc, dict) and 'billing_mode' in sc:
        sc_allowed.add('billing_mode')
    fields(sc, sc_allowed, 'intent_spec.spend_cap')
    _safe_int(sc['hard_cap_usd_cents'], 'spend_cap.hard_cap_usd_cents', 0, 100_000_000)
    _safe_int(sc['max_cpu_minutes'], 'spend_cap.max_cpu_minutes', 0, 1_000_000)
    if 'billing_mode' in sc and sc['billing_mode'] not in _BILLING_MODES:
        raise ValueError(f'spend_cap.billing_mode must be one of {", ".join(_BILLING_MODES)}')

    if 'exclusions' in intent_spec:
        if not isinstance(intent_spec['exclusions'], list):
            raise ValueError('intent_spec.exclusions must be a list')
        for idx, ex in enumerate(intent_spec['exclusions'], 1):
            fields(ex, {'id', 'scope', 'summary'}, f'exclusions[{idx}]')
            _clean_line(ex['id'], f'exclusions[{idx}].id', 48)
            _clean_line(ex['scope'], f'exclusions[{idx}].scope', 64)
            _clean_line(ex['summary'], f'exclusions[{idx}].summary', 240)

    if 'eco_context' in intent_spec:
        eco = intent_spec['eco_context']
        fields(
            eco,
            {'previous_epoch', 'trigger_reason', 'spec_changes', 'stale_works', 'reused_works'},
            'intent_spec.eco_context',
        )
        prev_ep = _safe_int(eco['previous_epoch'], 'eco_context.previous_epoch', 1, 10_000)
        if prev_ep >= intent_spec['epoch']:
            raise ValueError('eco_context.previous_epoch must be < intent_spec.epoch')
        _clean_line(eco['trigger_reason'], 'eco_context.trigger_reason', 240)
        _string_list(eco['spec_changes'], 'eco_context.spec_changes', allow_empty=False, max_items=24)
        _string_list(eco['stale_works'], 'eco_context.stale_works', allow_empty=True, max_items=32)
        _string_list(eco['reused_works'], 'eco_context.reused_works', allow_empty=True, max_items=32)

    return digest(intent_spec)


def evaluate_interview_ambiguity(
    intent_spec: dict[str, Any],
    *,
    max_ambiguity_permille: int = 150,
    min_dimension_clarity_permille: int = 700,
    allow_skipped: bool = False,
) -> dict[str, Any]:
    """Deterministically score Stage-1 specification ambiguity across 6 Mixed-Signal IC dimensions."""
    intent_sha = validate_intent_spec(intent_spec)
    if intent_spec.get('interview_skipped') is True and not allow_skipped:
        raise ValueError(
            'external intent_spec cannot set interview_skipped=true; '
            'run prism-interview or pass explicit --skip-interview / skip_interview: true'
        )
    max_amb = _safe_int(max_ambiguity_permille, 'max_ambiguity_permille', 0, 500)
    min_clar = _safe_int(min_dimension_clarity_permille, 'min_dimension_clarity_permille', 100, 1000)

    dims = intent_spec['dimensions']
    missing_requirements: list[str] = []
    has_hard_spec = any(s['tier'] == 'hard' for s in intent_spec['specifications'])
    if not has_hard_spec:
        missing_requirements.append('at_least_one_hard_specification_required')
    if not intent_spec['tradeoff_hierarchy']['non_negotiable']:
        missing_requirements.append('tradeoff_non_negotiable_required')
    sc = intent_spec['spend_cap']
    if not _spend_cap_satisfied(sc):
        missing_requirements.append('positive_spend_cap_required')

    structural_penalties: dict[str, str] = {}
    if not has_hard_spec:
        structural_penalties['hard_must_vs_target_specs'] = (
            'Hard Spec（失格ライン）が1件も定義されていません。必須仕様と最適化目標の境界を指定してください。'
        )
    if not intent_spec['tradeoff_hierarchy']['non_negotiable']:
        structural_penalties['tradeoff_hierarchy'] = (
            '最優先で死守する制約（面積・電力・安定性など）の優先順位を指定してください。'
        )
    if not _spend_cap_satisfied(sc):
        structural_penalties['resource_abort_policy'] = (
            '自律探索に投入を許可する最大リソース上限（従量管理は正の hard_cap_usd_cents、定額契約で追加上限なし 0 の場合は billing_mode: "subscription" と正の max_cpu_minutes）を指定してください。'
        )

    weighted_sum = 0
    dimension_scores: dict[str, dict[str, Any]] = {}
    candidates: list[tuple[int, int, str, str, str, str]] = []
    blocking_dimensions: list[str] = []
    total_open_questions = 0

    spec_conds_joined = ' '.join(str(s.get('conditions') or '') for s in intent_spec['specifications']).lower()
    spec_params_joined = ' '.join(
        f'{s.get("parameter") or ""} {s.get("unit") or ""} {s.get("block") or ""}'
        for s in intent_spec['specifications']
    ).lower()
    th_doc = intent_spec['tradeoff_hierarchy']
    has_tradeoff_detail = bool(
        th_doc.get('acceptable_compromises') or th_doc.get('delegated_to_ai') or th_doc.get('frozen_at_hg1')
    )
    _dim_evidence_tokens: dict[str, tuple[str, ...]] = {
        'process_shuttle_boundary': ('pdk', 'process', 'shuttle', 'tile', 'die', 'area', 'um', 'mm', 'nm', 'package', 'slot', 'boundary', 'wafer', '面積', 'タイル', 'パッケージ'),
        'power_clock_interface': ('vdd', 'vss', 'vin', 'vout', 'volt', 'mv', 'ua', 'ma', 'power', 'clock', 'clk', 'hz', 'pin', 'pad', 'io', 'i/o', 'spi', 'i2c', 'kelvin', 'interface', 'domain', '電源', 'クロック', 'ピン', '端子', '電流', '電圧'),
        'pvt_mc_verification_scope': ('pvt', 'corner', 'tt', 'ss', 'ff', 'sf', 'fs', 'typical', 'mc', 'monte', 'carlo', 'pex', 'drc', 'lvs', 'temp', 'sigma', 'verify', 'verification', 'sim', 'コーナー', 'モンテカルロ', '温度', '検証'),
    }

    for dim_key, weight in DIMENSION_WEIGHTS.items():
        entry = dims[dim_key]
        raw_clarity = int(entry['clarity_permille'])
        summary = entry['summary'].strip()
        evidence_basis = str(entry.get('evidence_basis') or '').strip()
        raw_open_qs = list(entry['open_questions'])
        total_open_questions += len(raw_open_qs)
        clamp_reasons: list[str] = []

        # Prevent artificially high self-scored clarity when summary, answers, or structural evidence is absent.
        effective_clarity = raw_clarity
        if not summary:
            effective_clarity = min(effective_clarity, min_clar - 100)
            clamp_reasons.append('empty_summary')
        if raw_open_qs:
            # Unanswered open_questions mathematically prove the dimension is not yet clear!
            effective_clarity = min(effective_clarity, min_clar - 1)
            clamp_reasons.append('unanswered_open_questions')
        if dim_key in structural_penalties:
            effective_clarity = min(effective_clarity, 200)
            clamp_reasons.append('missing_structural_requirement')
        elif not (allow_skipped and intent_spec.get('interview_skipped') is True):
            # Evidence-based check for dimensions without dedicated hard-blocker structures
            combined_txt = f'{summary} {evidence_basis}'.lower()
            has_num = bool(re.search(r'\d', combined_txt))
            if dim_key in _dim_evidence_tokens:
                toks = _dim_evidence_tokens[dim_key]
                extra_txt = spec_conds_joined if dim_key == 'pvt_mc_verification_scope' else spec_params_joined
                if not has_num and not any(t in combined_txt for t in toks) and not any(t in extra_txt for t in toks):
                    effective_clarity = min(effective_clarity, min_clar - 50)
                    clamp_reasons.append('missing_concrete_evidence')
            elif dim_key == 'tradeoff_hierarchy' and not has_tradeoff_detail and len(summary) < 12:
                effective_clarity = min(effective_clarity, min_clar - 50)
                clamp_reasons.append('missing_tradeoff_boundaries')

        effective_clarity = max(0, min(1000, effective_clarity))
        weighted_sum += effective_clarity * weight

        struct_reason = structural_penalties.get(dim_key, '')
        agent_q = raw_open_qs[0] if raw_open_qs else ''
        if struct_reason and agent_q and struct_reason != agent_q:
            q_text = f'{agent_q} 【構造不足: {struct_reason}】'
        elif agent_q:
            q_text = agent_q
        elif struct_reason:
            q_text = struct_reason
        else:
            q_text = f'{DIMENSION_LABELS[dim_key]} の未確定条件を明確化してください。'

        dim_blocked = (effective_clarity < min_clar) or bool(raw_open_qs) or (dim_key in structural_penalties)
        if dim_blocked:
            blocking_dimensions.append(dim_key)
            deficit_score = weight * (1000 - effective_clarity)
            candidates.append((deficit_score, weight, dim_key, q_text, agent_q, struct_reason))

        dimension_scores[dim_key] = {
            'label': DIMENSION_LABELS[dim_key],
            'weight_permille': weight,
            'raw_clarity_permille': raw_clarity,
            'effective_clarity_permille': effective_clarity,
            'passing': not dim_blocked,
            'open_question_count': len(raw_open_qs),
            'open_questions': raw_open_qs,
            'clamp_reasons': clamp_reasons,
            **({'evidence_basis': evidence_basis} if evidence_basis else {}),
        }

    if total_open_questions > 0:
        missing_requirements.append(f'unanswered_open_questions:{total_open_questions}')

    weighted_clarity = weighted_sum // 1000
    ambiguity = 1000 - weighted_clarity
    ready = (
        (ambiguity <= max_amb)
        and (not blocking_dimensions)
        and (not missing_requirements)
        and (total_open_questions == 0)
    )

    next_question = None
    if not ready:
        if not candidates:
            # Weighted ambiguity > max_amb even though each dimension >= min_clar; pick highest deficit*weight.
            for dim_key, weight in DIMENSION_WEIGHTS.items():
                eff = dimension_scores[dim_key]['effective_clarity_permille']
                if eff < 1000:
                    qs = dims[dim_key]['open_questions']
                    a_q = qs[0] if qs else ''
                    q_txt = a_q or f'{DIMENSION_LABELS[dim_key]} の詳細条件を補足してください。'
                    candidates.append((weight * (1000 - eff), weight, dim_key, q_txt, a_q, ''))
        candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
        if candidates:
            _, w_pm, d_key, q_txt, a_q, s_r = candidates[0]
            next_question = {
                'dimension': d_key,
                'label': DIMENSION_LABELS[d_key],
                'weight_permille': w_pm,
                'clarity_permille': dimension_scores[d_key]['effective_clarity_permille'],
                'question': q_txt,
                **({'agent_question': a_q} if a_q else {}),
                **({'structural_reason': s_r} if s_r else {}),
            }

    sb_raw = intent_spec.get('scored_by')
    if isinstance(sb_raw, dict):
        scored_by = {
            'role': _clean_line(sb_raw['role'], 'scored_by.role', 48),
            'agent': _clean_line(sb_raw['agent'], 'scored_by.agent', 120),
            'independent': bool(sb_raw['independent']),
        }
    else:
        scored_by = {'role': 'unspecified', 'agent': 'unspecified', 'independent': False}
    interview_skipped = bool(allow_skipped and intent_spec.get('interview_skipped'))
    self_scored_warn = (not interview_skipped) and (not scored_by['independent'])
    self_scored_notice = (
        '⚠️ 自己採点警告: clarity_permille は独立監査者ではなく自己申告（scored_by.independent=false）です。'
        '各次元の数値・根拠・未回答質問を人間が確認してください。'
        if self_scored_warn
        else ''
    )

    out = {
        'schema': INTERVIEW_GATE_SCHEMA,
        'intent_sha256': intent_sha,
        'project': intent_spec['project'],
        'epoch': intent_spec['epoch'],
        'weighted_clarity_permille': weighted_clarity,
        'ambiguity_permille': ambiguity,
        'max_ambiguity_permille': max_amb,
        'min_dimension_clarity_permille': min_clar,
        'total_open_questions': total_open_questions,
        'dimension_scores': dimension_scores,
        'blocking_dimensions': blocking_dimensions,
        'missing_requirements': missing_requirements,
        'next_question': next_question,
        'ready_for_ralplan': ready,
        'interview_skipped': interview_skipped,
        'scored_by': scored_by,
        'self_scored_warning': self_scored_warn,
        'self_scored_notice': self_scored_notice,
    }
    canonical(out)
    return out


_FLOORPLAN_DIM_KEY_RE = re.compile(
    r'^\s*(die_um|tile_um|regions_um|width_um|height_um|area_um2|die|tile|regions)\s*:\s*(.*)$',
    re.IGNORECASE,
)
_POSITIVE_NUM_RE = re.compile(r'(?<![0-9.-])[1-9][0-9]*(?:\.[0-9]+)?')


def _has_structured_floorplan_boundary(floorplan_text: str | None) -> bool:
    """Require structured dimension keys with positive numeric bounds (never bare 'um' substring)."""
    if not isinstance(floorplan_text, str) or not floorplan_text.strip():
        return False
    lines = floorplan_text.splitlines()
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        m = _FLOORPLAN_DIM_KEY_RE.match(line)
        if not m:
            continue
        val_tail = m.group(2).strip()
        if val_tail and not val_tail.startswith('#') and _POSITIVE_NUM_RE.search(val_tail):
            return True
        if not val_tail:
            # Indented nested YAML block (e.g. die_um:\n  width: 200 or regions_um:\n  W_a: [0, 0, 100, 100])
            base_indent = len(line) - len(line.lstrip())
            for sub in lines[idx + 1:]:
                if not sub.strip() or sub.strip().startswith('#'):
                    continue
                if (len(sub) - len(sub.lstrip())) <= base_indent:
                    break
                if _POSITIVE_NUM_RE.search(sub):
                    return True
    return False


def _has_structured_must_specs(must_map: object) -> bool:
    """Require at least one numeric Hard Spec bound (not arbitrary non-empty prose dict)."""
    if not isinstance(must_map, dict) or not must_map:
        return False
    for key, val in must_map.items():
        if not isinstance(key, str) or not key.strip() or _is_placeholder_text(key):
            continue
        if type(val) is int:
            return True
        if isinstance(val, dict) and any(
            isinstance(pk, str) and pk.strip() and not _is_placeholder_text(pk) and type(pv) is int
            for pk, pv in val.items()
        ):
            return True
    return False


def check_planning_essentials(
    *,
    contract: dict[str, Any] | None,
    budget: dict[str, Any] | None,
    floorplan_text: str | None,
    plan: dict[str, Any] | None,
) -> dict[str, Any]:
    """Check structured governance essentials across all 6 dimensions when `prism-interview` is explicitly skipped."""
    missing: list[dict[str, str]] = []

    pdk = ''
    if isinstance(contract, dict):
        for k in ('process_pdk', 'pdk', 'process', 'technology'):
            v = contract.get(k)
            if isinstance(v, str) and not _is_placeholder_text(v):
                pdk = v.strip()[:160]
                break
    if not pdk and isinstance(floorplan_text, str):
        for line in floorplan_text.splitlines():
            low = line.strip().lower()
            if low.startswith(('pdk:', 'process:', 'process_pdk:', 'technology:', 'shuttle:')):
                val = line.split(':', 1)[1].strip().strip('"\'')
                if not _is_placeholder_text(val):
                    pdk = val[:160]
                    break
    if not pdk:
        missing.append({
            'field': 'pdk',
            'label': '対象 PDK / プロセス',
            'next_action': 'governance/contract.json の "pdk"（未記入ひな形不可）と governance/toolchain.json を記入してください',
        })

    has_tile = _has_structured_floorplan_boundary(floorplan_text)
    if not has_tile and isinstance(budget, dict) and isinstance(budget.get('total'), dict):
        area_val = budget['total'].get('area_um2')
        if type(area_val) is int and area_val > 0:
            has_tile = True
    if not has_tile:
        missing.append({
            'field': 'tile_boundary',
            'label': 'タイル・面積境界',
            'next_action': 'governance/floorplan.yaml に数値寸法（die_um / tile_um / regions_um 等）または governance/budget.yaml に正の total.area_um2 を記入してください',
        })

    must_map = contract.get('must') if isinstance(contract, dict) else None
    has_must = _has_structured_must_specs(must_map)
    if not has_must:
        missing.append({
            'field': 'must_specs',
            'label': '必須仕様（Hard Spec / must）',
            'next_action': 'governance/contract.json の "must" に数値制約（min_* / *_max 等の整数境界）を最低 1 件記入してください',
        })

    cb = plan.get('compute_budget') if isinstance(plan, dict) else None
    has_spend = isinstance(cb, dict) and _spend_cap_satisfied(cb)
    if not has_spend:
        missing.append({
            'field': 'spend_cap',
            'label': '支出・計算資源の上限',
            'next_action': 'governance/plan.json の compute_budget に正の hard_cap_usd_cents（定額契約で追加上限 0 の場合は billing_mode: "subscription"）と正の max_cpu_minutes を記入してください',
        })

    # Simplified ambiguity check on skip: require explicit PVT/verification scope in plan.atomic_gates.
    gates = plan.get('atomic_gates') if isinstance(plan, dict) else None
    has_pvt = (
        isinstance(gates, dict)
        and len(gates) > 0
        and all(
            isinstance(g, dict)
            and isinstance(g.get('corners'), list)
            and len(g['corners']) > 0
            and all(isinstance(c, str) and bool(c.strip()) for c in g['corners'])
            and isinstance(g.get('required_checks'), list)
            and len(g['required_checks']) > 0
            and all(isinstance(c, str) and bool(c.strip()) for c in g['required_checks'])
            for g in gates.values()
        )
    )
    if not has_pvt:
        missing.append({
            'field': 'pvt_conditions',
            'label': 'PVT コーナー・検証条件',
            'next_action': 'governance/plan.json の atomic_gates に各 Work の corners と required_checks を明記してください',
        })

    # Simplified ambiguity check on skip: require explicit interface / trade-off / objective directives.
    has_contract_obj = isinstance(contract, dict) and any(
        (isinstance(contract.get(k), str) and not _is_placeholder_text(contract.get(k)))
        or (isinstance(contract.get(k), (list, dict)) and bool(contract.get(k)))
        for k in ('objective', 'tradeoffs', 'tradeoff_hierarchy', 'interfaces', 'ports')
    )
    tasks = plan.get('subagent_tasks') if isinstance(plan, dict) else None
    has_task_dirs = (
        isinstance(tasks, dict)
        and len(tasks) > 0
        and all(
            isinstance(t, dict) and isinstance(t.get('architect'), str) and not _is_placeholder_text(t.get('architect'))
            for t in tasks.values()
        )
        and isinstance(plan.get('abort_policy') if isinstance(plan, dict) else None, dict)
    )
    has_interface_tradeoff = has_contract_obj or has_task_dirs
    if not has_interface_tradeoff:
        missing.append({
            'field': 'interface_tradeoff',
            'label': 'インターフェース・トレードオフ方針',
            'next_action': 'governance/contract.json に objective / interfaces / tradeoffs を記述するか、prism-interview で intent_spec.json を作成してください',
        })

    dimension_ready = {
        'process_shuttle_boundary': bool(pdk) and has_tile,
        'power_clock_interface': has_interface_tradeoff,
        'hard_must_vs_target_specs': has_must,
        'pvt_mc_verification_scope': has_pvt,
        'tradeoff_hierarchy': has_interface_tradeoff,
        'resource_abort_policy': has_spend and isinstance(plan.get('abort_policy') if isinstance(plan, dict) else None, dict),
    }

    out = {'ok': len(missing) == 0, 'pdk': pdk, 'missing': missing, 'dimension_ready': dimension_ready}
    canonical(out)
    return out


def synthesize_skipped_intent(
    *,
    project_name: str,
    contract: dict[str, Any] | None,
    budget: dict[str, Any] | None,
    floorplan_text: str | None,
    plan: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build a canonical `prism.intent-spec/v1` from committed governance/ when interview is skipped."""
    ess = check_planning_essentials(contract=contract, budget=budget, floorplan_text=floorplan_text, plan=plan)
    if not ess['ok']:
        labels = ', '.join(f'{m["field"]} ({m["label"]})' for m in ess['missing'])
        raise ValueError(f'interview skipped but missing required planning fields: {labels}')

    assert isinstance(contract, dict) and isinstance(plan, dict)
    proj = _clean_line(contract.get('chip_name') or contract.get('project') or project_name, 'project', 120)
    ep = _safe_int(plan.get('epoch', contract.get('epoch', 1)), 'epoch', 1, 10_000)
    pdk = _clean_line(ess['pdk'], 'process_pdk', 160)
    cb = plan['compute_budget']
    specs: list[dict[str, Any]] = []
    idx = 0
    for block, rules in sorted((contract.get('must') or {}).items()):
        if isinstance(rules, dict):
            for param, val in sorted(rules.items()):
                if type(val) is not int:
                    continue
                idx += 1
                direction = 'min' if param.startswith('min_') or param.endswith('_min') else 'max'
                specs.append({
                    'id': f'MUST-{idx:02d}',
                    'block': _clean_line(block, 'block', 64),
                    'parameter': _clean_line(param, 'parameter', 96),
                    'tier': 'hard',
                    'direction': direction,
                    'limit_scaled': val,
                    'scale': 1,
                    'limit_text': str(val),
                    'unit': '',
                    'conditions': 'Derived from committed governance/contract.json (interview skipped)',
                })
        elif type(rules) is int:
            idx += 1
            direction = 'min' if str(block).startswith('min_') or str(block).endswith('_min') else 'max'
            specs.append({
                'id': f'MUST-{idx:02d}',
                'block': 'Top',
                'parameter': _clean_line(block, 'parameter', 96),
                'tier': 'hard',
                'direction': direction,
                'limit_scaled': rules,
                'scale': 1,
                'limit_text': str(rules),
                'unit': '',
                'conditions': 'Derived from committed governance/contract.json (interview skipped)',
            })
    if not specs:
        specs.append({
            'id': 'MUST-01',
            'block': 'Top',
            'parameter': 'contract_must_spec',
            'tier': 'hard',
            'direction': 'max',
            'limit_scaled': 0,
            'scale': 1,
            'limit_text': '0',
            'unit': 'violations',
            'conditions': 'Derived from committed governance/contract.json (interview skipped)',
        })

    dim_ready = ess.get('dimension_ready') or {}
    doc: dict[str, Any] = {
        'schema': INTENT_SCHEMA,
        'project': proj,
        'epoch': ep,
        'process_pdk': pdk,
        'summary': f'Pre-HG1 specification derived directly from committed governance/ (prism-interview explicitly skipped for {proj}).',
        'interview_skipped': True,
        'scored_by': {'role': 'skipped', 'agent': 'governance_essentials_check', 'independent': False},
        'dimensions': {
            k: {
                'clarity_permille': 700 if dim_ready.get(k, False) else 0,
                'summary': (
                    f'Verified via committed governance essentials ({k}); full interactive interview skipped by explicit human flag.'
                    if dim_ready.get(k, False)
                    else f'Missing governance detail for {k}.'
                ),
                'open_questions': [],
            }
            for k in DIMENSION_WEIGHTS
        },
        'specifications': specs,
        'tradeoff_hierarchy': {
            'non_negotiable': ['Committed governance/contract.json Hard Specs & physical budget limits'],
            'acceptable_compromises': ['Interview skipped; explicit trade-off ranking not collected'],
            'delegated_to_ai': ['Block circuit topology, transistor sizing, and cell layout within write_scope'],
            'frozen_at_hg1': ['governance/* contracts, budgets, plan.json, and verify/* testbenches'],
        },
        'spend_cap': {
            'hard_cap_usd_cents': int(cb['hard_cap_usd_cents']),
            'max_cpu_minutes': int(cb['max_cpu_minutes']),
            **({'billing_mode': str(cb['billing_mode'])} if 'billing_mode' in cb else {}),
        },
    }
    validate_intent_spec(doc)
    return doc


def validate_feasibility_study(
    report: dict[str, Any],
    *,
    min_reserve_permille: int = DEFAULT_MIN_RESERVE_PERMILLE,
    reserve_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate deterministic Feasibility Study output (`prism.feasibility-study/v1`)."""
    if not isinstance(report, dict) or report.get('schema') != FEASIBILITY_SCHEMA:
        raise ValueError('unsupported feasibility study schema')
    allowed = {
        'schema',
        'recipe',
        'verdict',
        'selected_option_id',
        'options_evaluated',
        'analytical_bounds',
        'pdk_probes',
        'budget_envelope',
        'bottlenecks',
        'raw_sha256',
    }
    for opt in ('counterexample', 'single_option_justification'):
        if opt in report:
            allowed.add(opt)
    fields(report, allowed, 'feasibility_study')
    canonical(report)

    eff_global = (
        _safe_int(reserve_policy['min_reserve_permille'], 'reserve_policy.min_reserve_permille', 0, 500)
        if isinstance(reserve_policy, dict)
        else _safe_int(min_reserve_permille, 'min_reserve_permille', 0, 900)
    )
    per_axis_req = (
        dict(reserve_policy.get('per_axis_min_reserve_permille') or {})
        if isinstance(reserve_policy, dict)
        else {}
    )
    fixed_map = (
        dict(reserve_policy.get('fixed_committed') or {})
        if isinstance(reserve_policy, dict)
        else {}
    )
    _clean_line(report['recipe'], 'feasibility.recipe', 120)
    verdict = report['verdict']
    if verdict not in FEASIBILITY_VERDICTS:
        raise ValueError(f'invalid feasibility verdict: {verdict!r}')
    hex_digest(report['raw_sha256'], 'feasibility.raw_sha256')
    _string_list(report['bottlenecks'], 'feasibility.bottlenecks', allow_empty=False, max_items=24)

    opts = report['options_evaluated']
    if not isinstance(opts, list) or not opts:
        raise ValueError('feasibility.options_evaluated must be a non-empty list')
    single_just = _opt_line(report.get('single_option_justification'), 240)
    if verdict != 'INFEASIBLE' and len(opts) < 2 and not single_just:
        raise ValueError('feasibility study requires >= 2 options_evaluated (or single_option_justification)')

    opt_ids: set[str] = set()
    selected_count = 0
    for idx, op in enumerate(opts, 1):
        fields(
            op,
            {'option_id', 'title', 'status', 'dag_wave_summary', 'key_metrics', 'verdict_reason'},
            f'options_evaluated[{idx}]',
        )
        oid = _clean_line(op['option_id'], f'options_evaluated[{idx}].option_id', 64)
        if oid in opt_ids:
            raise ValueError(f'duplicate option_id in feasibility study: {oid}')
        opt_ids.add(oid)
        _clean_line(op['title'], f'options_evaluated[{idx}].title', 140)
        if op['status'] not in ('SELECTED', 'RULED_OUT'):
            raise ValueError(f'invalid option status for {oid}: {op["status"]!r}')
        if op['status'] == 'SELECTED':
            selected_count += 1
        _clean_line(op['dag_wave_summary'], f'options_evaluated[{idx}].dag_wave_summary', 160)
        _clean_line(op['key_metrics'], f'options_evaluated[{idx}].key_metrics', 200)
        _clean_line(op['verdict_reason'], f'options_evaluated[{idx}].verdict_reason', 240)

    sel_id = _opt_line(report['selected_option_id'], 64)
    if verdict == 'INFEASIBLE':
        if 'counterexample' not in report or not isinstance(report['counterexample'], dict):
            raise ValueError('INFEASIBLE feasibility verdict requires a counterexample dict')
        cx = report['counterexample']
        fields(
            cx,
            {'violated_spec_id', 'summary', 'measured_vs_limit', 'recommended_relaxations'},
            'feasibility.counterexample',
        )
        _clean_line(cx['violated_spec_id'], 'counterexample.violated_spec_id', 64)
        _clean_line(cx['summary'], 'counterexample.summary', 240)
        _clean_line(cx['measured_vs_limit'], 'counterexample.measured_vs_limit', 180)
        _string_list(cx['recommended_relaxations'], 'counterexample.recommended_relaxations', max_items=12)
    else:
        if selected_count != 1 or sel_id not in opt_ids:
            raise ValueError('feasible study must select exactly one evaluated option_id')

    bounds = report['analytical_bounds']
    if not isinstance(bounds, list) or not bounds:
        raise ValueError('feasibility.analytical_bounds must be a non-empty list')
    failed_bounds: list[str] = []
    for idx, b in enumerate(bounds, 1):
        fields(
            b,
            {
                'id',
                'block',
                'parameter',
                'direction',
                'hard_limit_scaled',
                'predicted_worst_scaled',
                'scale',
                'hard_limit_text',
                'predicted_worst_text',
                'unit',
                'worst_condition',
                'margin_ppm',
                'margin_text',
                'passed',
            },
            f'analytical_bounds[{idx}]',
        )
        bid = _clean_line(b['id'], f'analytical_bounds[{idx}].id', 48)
        _clean_line(b['block'], f'analytical_bounds[{idx}].block', 64)
        _clean_line(b['parameter'], f'analytical_bounds[{idx}].parameter', 96)
        if b['direction'] not in ('min', 'max'):
            raise ValueError(f'invalid direction in analytical_bounds[{bid}]')
        lim_s = _safe_int(b['hard_limit_scaled'], f'analytical_bounds[{bid}].hard_limit_scaled')
        pred_s = _safe_int(b['predicted_worst_scaled'], f'analytical_bounds[{bid}].predicted_worst_scaled')
        _safe_int(b['scale'], f'analytical_bounds[{bid}].scale', 1, 10**12)
        _clean_line(b['hard_limit_text'], f'analytical_bounds[{bid}].hard_limit_text', 48)
        _clean_line(b['predicted_worst_text'], f'analytical_bounds[{bid}].predicted_worst_text', 48)
        if not isinstance(b['unit'], str):
            raise ValueError(f'analytical_bounds[{bid}].unit must be str')
        _clean_line(b['worst_condition'], f'analytical_bounds[{bid}].worst_condition', 120)
        _safe_int(b['margin_ppm'], f'analytical_bounds[{bid}].margin_ppm')
        _clean_line(b['margin_text'], f'analytical_bounds[{bid}].margin_text', 64)
        if type(b['passed']) is not bool:
            raise ValueError(f'analytical_bounds[{bid}].passed must be bool')
        expected_pass = (pred_s >= lim_s) if b['direction'] == 'min' else (pred_s <= lim_s)
        if b['passed'] != expected_pass:
            raise ValueError(f'analytical_bounds[{bid}].passed contradicts scaled limit comparison')
        if not expected_pass:
            failed_bounds.append(bid)

    probes = report['pdk_probes']
    if not isinstance(probes, list) or not probes:
        raise ValueError('feasibility.pdk_probes must be a non-empty list')
    failed_probes: list[str] = []
    for idx, pr in enumerate(probes, 1):
        fields(pr, {'probe_id', 'tool', 'corners', 'passed', 'summary', 'raw_sha256'}, f'pdk_probes[{idx}]')
        pid = _clean_line(pr['probe_id'], f'pdk_probes[{idx}].probe_id', 64)
        _clean_line(pr['tool'], f'pdk_probes[{idx}].tool', 96)
        _string_list(pr['corners'], f'pdk_probes[{idx}].corners', max_items=64)
        if type(pr['passed']) is not bool:
            raise ValueError(f'pdk_probes[{pid}].passed must be bool')
        _clean_line(pr['summary'], f'pdk_probes[{idx}].summary', 240)
        hex_digest(pr['raw_sha256'], f'pdk_probes[{pid}].raw_sha256')
        if not pr['passed']:
            failed_probes.append(pid)

    env = report['budget_envelope']
    if not isinstance(env, dict) or not env:
        raise ValueError('feasibility.budget_envelope must be a non-empty map')
    reserve_violations: list[dict[str, Any]] = []
    axis_reserves: list[dict[str, Any]] = []
    min_axis_permille = 1000
    min_raw_permille = 1000
    over_cap = False
    for axis, ax_row in sorted(env.items()):
        _clean_line(axis, 'budget_envelope.axis', 64)
        fields(
            ax_row,
            {'total_cap', 'estimated_used', 'reserve_amount', 'reserve_permille', 'unit'},
            f'budget_envelope.{axis}',
        )
        cap = _safe_int(ax_row['total_cap'], f'budget_envelope.{axis}.total_cap', 1, 2**52)
        used = _safe_int(ax_row['estimated_used'], f'budget_envelope.{axis}.estimated_used', 0, 2**52)
        res_amt = _safe_int(ax_row['reserve_amount'], f'budget_envelope.{axis}.reserve_amount', -(2**52), 2**52)
        _safe_int(ax_row['reserve_permille'], f'budget_envelope.{axis}.reserve_permille', -10_000, 1000)
        if not isinstance(ax_row['unit'], str):
            raise ValueError(f'budget_envelope.{axis}.unit must be str')
        if used > cap:
            over_cap = True
        actual_rem = cap - used
        if res_amt > actual_rem:
            raise ValueError(f'budget_envelope.{axis}.reserve_amount exceeds unallocated headroom')
        raw_permille = (actual_rem * 1000) // cap
        fc_entry = fixed_map.get(axis)
        fixed_amt = int(fc_entry['amount']) if isinstance(fc_entry, dict) else 0
        fixed_target = str(fc_entry['target']) if isinstance(fc_entry, dict) else ''
        if fixed_amt > 0:
            if fixed_amt >= cap:
                raise ValueError(f'budget.reserve_policy.fixed_committed.{axis} must be less than total_cap')
            if used < fixed_amt:
                raise ValueError(f'budget_envelope.{axis}.estimated_used cannot be less than fixed_committed')
            eff_permille = (actual_rem * 1000) // (cap - fixed_amt)
        else:
            eff_permille = raw_permille
        axis_req = int(per_axis_req.get(axis, eff_global))
        min_raw_permille = min(min_raw_permille, raw_permille)
        min_axis_permille = min(min_axis_permille, eff_permille)
        axis_ok = (eff_permille >= axis_req) and (used <= cap)
        axis_reserves.append({
            'axis': axis,
            'unit': ax_row['unit'],
            'total_cap': cap,
            'estimated_used': used,
            'reserve_amount': actual_rem,
            'raw_reserve_permille': raw_permille,
            'fixed_committed_amount': fixed_amt,
            'fixed_committed_target': fixed_target,
            'effective_reserve_permille': eff_permille,
            'required_permille': axis_req,
            'passed': axis_ok,
        })
        if eff_permille < axis_req:
            reserve_violations.append({
                'axis': axis,
                'total_cap': cap,
                'estimated_used': used,
                'raw_reserve_permille': raw_permille,
                'reserve_permille': eff_permille,
                'required_permille': axis_req,
            })

    if verdict != 'INFEASIBLE' and (failed_bounds or failed_probes or over_cap):
        raise ValueError(
            'feasibility verdict cannot claim FEASIBLE when analytical bounds, PDK probes, or budget caps fail'
        )

    out = {
        'report_sha256': digest(report),
        'verdict': verdict,
        'feasible': verdict != 'INFEASIBLE',
        'reserve_ok': len(reserve_violations) == 0,
        'min_raw_reserve_permille': min_raw_permille,
        'min_axis_reserve_permille': min_axis_permille,
        'required_min_reserve_permille': eff_global,
        'axis_reserves': axis_reserves,
        'reserve_violations': reserve_violations,
        'failed_bounds': failed_bounds,
        'failed_probes': failed_probes,
    }
    canonical(out)
    return out


def verify_pre_mortem_binding(
    pm_item: dict[str, Any],
    *,
    plan: dict[str, Any] | None,
    plot_plan: list[dict[str, Any]],
    planned_coverage: list[dict[str, Any]],
    skeleton_evidence: dict[str, Any],
) -> tuple[bool, str]:
    """Check that a Pre-Mortem mitigation_ref resolves to a real executable check in frozen governance."""
    ref = pm_item.get('mitigation_ref')
    if not isinstance(ref, dict):
        return False, 'missing mitigation_ref'
    kind = str(ref.get('kind') or '')
    work = _opt_line(ref.get('work') or 'Top', 64)
    target = _opt_line(ref.get('target'), 96)
    if kind not in MITIGATION_REF_KINDS or not target:
        return False, f'invalid mitigation_ref ({kind}:{target})'

    gates = (plan or {}).get('atomic_gates') if isinstance(plan, dict) else None
    if kind == 'work_check':
        if not isinstance(gates, dict) or work not in gates:
            return False, f'work {work} not found in plan.atomic_gates'
        req_checks = set(gates[work].get('required_checks') or [])
        if target not in req_checks:
            return False, f'check {target!r} missing from plan.atomic_gates.{work}.required_checks'
        return True, f'{work}.required_checks[{target}]'

    if kind == 'work_corner':
        if not isinstance(gates, dict) or work not in gates:
            return False, f'work {work} not found in plan.atomic_gates'
        corners = set(gates[work].get('corners') or [])
        if target not in corners:
            return False, f'corner {target!r} missing from plan.atomic_gates.{work}.corners'
        return True, f'{work}.corners[{target}]'

    if kind == 'plot_plan':
        plot_ids = {str(p.get('plot_id') or '') for p in plot_plan}
        if target not in plot_ids:
            return False, f'plot_id {target!r} missing from frozen plot_plan'
        return True, f'plot_plan[{target}]'

    if kind == 'dut_equivalence':
        matched = [
            c for c in planned_coverage
            if bool(c.get('require_dut_sha256'))
            and (target in ('require_dut_sha256', str(c.get('test_id') or '')))
            and (work in ('Top', str(c.get('work') or 'Top')))
        ]
        if not matched:
            return False, f'no planned_coverage entry enforces require_dut_sha256 for {work}/{target}'
        return True, f'dut_equivalence[{work}:{target}]'

    if kind == 'write_scope_lock':
        if not bool(skeleton_evidence.get('write_scope_tamper_rejected')):
            return False, 'walking skeleton write_scope_tamper_rejected is not True'
        return True, 'verify_write_scope[1-byte tamper rejected]'

    return False, f'unhandled mitigation_ref kind: {kind}'


def _validate_planner_blueprint(bp: dict[str, Any], iter_idx: int) -> None:
    allowed = {
        'principles',
        'decision_drivers',
        'options',
        'adr',
        'meso_slack_plan',
        'plot_plan',
        'planned_coverage',
        'pre_mortem',
        'assumptions_and_exclusions',
    }
    if 'single_option_physical_rationale' in bp:
        allowed.add('single_option_physical_rationale')
    fields(bp, allowed, f'iterations[{iter_idx}].planner_blueprint')

    principles = _string_list(bp['principles'], f'iterations[{iter_idx}].principles', max_items=5)
    if not (3 <= len(principles) <= 5):
        raise ValueError(f'iterations[{iter_idx}].principles must contain 3..5 items')
    drivers = _string_list(bp['decision_drivers'], f'iterations[{iter_idx}].decision_drivers', max_items=3)
    if len(drivers) != 3:
        raise ValueError(f'iterations[{iter_idx}].decision_drivers must contain exactly 3 top drivers')

    opts = bp['options']
    if not isinstance(opts, list) or not opts:
        raise ValueError(f'iterations[{iter_idx}].options must be non-empty')
    single_rat = _opt_line(bp.get('single_option_physical_rationale'), 240)
    if len(opts) < 2 and not single_rat:
        raise ValueError(f'iterations[{iter_idx}].options must compare >= 2 options (or give physical rationale)')
    for o_idx, opt in enumerate(opts, 1):
        fields(
            opt,
            {'option_id', 'title', 'pros', 'cons', 'status', 'rationale'},
            f'iterations[{iter_idx}].options[{o_idx}]',
        )
        _clean_line(opt['option_id'], 'option.option_id', 64)
        _clean_line(opt['title'], 'option.title', 140)
        _string_list(opt['pros'], 'option.pros', max_items=12)
        _string_list(opt['cons'], 'option.cons', max_items=12)
        if opt['status'] not in ('SELECTED', 'RULED_OUT'):
            raise ValueError(f'invalid option status in iteration {iter_idx}')
        _clean_line(opt['rationale'], 'option.rationale', 240)

    adr = bp['adr']
    fields(
        adr,
        {'decision', 'drivers', 'alternatives_considered', 'why_chosen', 'consequences', 'follow_ups'},
        f'iterations[{iter_idx}].adr',
    )
    _clean_line(adr['decision'], 'adr.decision', 240)
    _string_list(adr['drivers'], 'adr.drivers', max_items=8)
    _string_list(adr['alternatives_considered'], 'adr.alternatives_considered', max_items=12)
    _clean_line(adr['why_chosen'], 'adr.why_chosen', 300)
    _string_list(adr['consequences'], 'adr.consequences', max_items=12)
    _string_list(adr['follow_ups'], 'adr.follow_ups', allow_empty=True, max_items=12)

    if not isinstance(bp['meso_slack_plan'], list):
        raise ValueError('planner_blueprint.meso_slack_plan must be a list')
    for m_idx, mp in enumerate(bp['meso_slack_plan'], 1):
        fields(mp, {'pair', 'axes', 'rationale'}, f'meso_slack_plan[{m_idx}]')
        pair = _string_list(mp['pair'], 'meso_slack_plan.pair', max_items=2)
        if len(pair) != 2 or pair[0] == pair[1]:
            raise ValueError('meso_slack_plan.pair must list 2 distinct Work IDs')
        _string_list(mp['axes'], 'meso_slack_plan.axes', max_items=8)
        _clean_line(mp['rationale'], 'meso_slack_plan.rationale', 240)

    if not isinstance(bp['plot_plan'], list):
        raise ValueError('planner_blueprint.plot_plan must be a list')
    seen_plots: set[str] = set()
    for p_idx, pl in enumerate(bp['plot_plan'], 1):
        fields(
            pl,
            {'plot_id', 'title', 'kind', 'x_axis', 'y_axis', 'sweeps_planned', 'spec_limit_overlay'},
            f'plot_plan[{p_idx}]',
        )
        pid = _clean_line(pl['plot_id'], 'plot_plan.plot_id', 64)
        if pid in seen_plots:
            raise ValueError(f'duplicate plot_id in plot_plan: {pid}')
        seen_plots.add(pid)
        _clean_line(pl['title'], 'plot_plan.title', 140)
        _clean_line(pl['kind'], 'plot_plan.kind', 48)
        _clean_line(pl['x_axis'], 'plot_plan.x_axis', 80)
        _clean_line(pl['y_axis'], 'plot_plan.y_axis', 80)
        _safe_int(pl['sweeps_planned'], 'plot_plan.sweeps_planned', 1, 1_000_000)
        _clean_line(pl['spec_limit_overlay'], 'plot_plan.spec_limit_overlay', 160)

    if not isinstance(bp['planned_coverage'], list) or not bp['planned_coverage']:
        raise ValueError('planner_blueprint.planned_coverage must be a non-empty list')
    for c_idx, cv in enumerate(bp['planned_coverage'], 1):
        fields(
            cv,
            {'test_id', 'test', 'work', 'planned', 'require_dut_sha256', 'note'},
            f'planned_coverage[{c_idx}]',
        )
        _clean_line(cv['test_id'], 'planned_coverage.test_id', 64)
        _clean_line(cv['test'], 'planned_coverage.test', 120)
        _clean_line(cv['work'], 'planned_coverage.work', 64)
        _safe_int(cv['planned'], 'planned_coverage.planned', 1, 10_000_000)
        if type(cv['require_dut_sha256']) is not bool:
            raise ValueError('planned_coverage.require_dut_sha256 must be bool')
        if not isinstance(cv['note'], str):
            raise ValueError('planned_coverage.note must be str')

    if not isinstance(bp['pre_mortem'], list):
        raise ValueError('planner_blueprint.pre_mortem must be a list')
    for pm_idx, pm in enumerate(bp['pre_mortem'], 1):
        pm_allowed = {'id', 'category', 'scenario', 'impact', 'mitigation_summary', 'mitigation_ref'}
        if isinstance(pm, dict) and 'promoted_from_guard_id' in pm:
            pm_allowed.add('promoted_from_guard_id')
        fields(pm, pm_allowed, f'pre_mortem[{pm_idx}]')
        _clean_line(pm['id'], 'pre_mortem.id', 48)
        if pm['category'] not in PRE_MORTEM_CATEGORIES:
            raise ValueError(f'invalid pre_mortem category: {pm["category"]!r}')
        _clean_line(pm['scenario'], 'pre_mortem.scenario', 240)
        _clean_line(pm['impact'], 'pre_mortem.impact', 200)
        _clean_line(pm['mitigation_summary'], 'pre_mortem.mitigation_summary', 240)
        if not isinstance(pm['mitigation_ref'], dict):
            raise ValueError('pre_mortem.mitigation_ref must be a dict')

    if not isinstance(bp['assumptions_and_exclusions'], list):
        raise ValueError('planner_blueprint.assumptions_and_exclusions must be a list')
    for a_idx, asm in enumerate(bp['assumptions_and_exclusions'], 1):
        fields(
            asm,
            {'id', 'scope', 'summary', 'accepted_at_hg1', 'must_verify_in_work'},
            f'assumptions_and_exclusions[{a_idx}]',
        )
        _clean_line(asm['id'], 'assumption.id', 48)
        _clean_line(asm['scope'], 'assumption.scope', 64)
        _clean_line(asm['summary'], 'assumption.summary', 240)
        if type(asm['accepted_at_hg1']) is not bool or type(asm['must_verify_in_work']) is not bool:
            raise ValueError('assumption flags must be bool')


def validate_ralplan_record(
    ralplan: dict[str, Any],
    *,
    plan: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    expected_intent_sha256: str | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict[str, Any] | None = None,
    min_reserve_permille: int | None = None,
) -> dict[str, Any]:
    """Validate Stage-2 Ralplan consensus record (`prism.ralplan/v1`) and classify 4-tier risks."""
    if not isinstance(ralplan, dict) or ralplan.get('schema') != RALPLAN_SCHEMA:
        raise ValueError('unsupported ralplan schema')
    allowed_rp_keys = {'schema', 'project', 'epoch', 'intent_sha256', 'max_iterations', 'status', 'iterations'}
    for opt_rp in ('min_reserve_permille', 'reserve_policy', 'interview_skipped', 'interview_scored_by'):
        if opt_rp in ralplan:
            allowed_rp_keys.add(opt_rp)
    fields(ralplan, allowed_rp_keys, 'ralplan')
    canonical(ralplan)
    if 'interview_skipped' in ralplan and type(ralplan['interview_skipped']) is not bool:
        raise ValueError('ralplan.interview_skipped must be bool')
    if 'interview_scored_by' in ralplan:
        sb = ralplan['interview_scored_by']
        fields(sb, {'role', 'agent', 'independent'}, 'ralplan.interview_scored_by')
        _clean_line(sb['role'], 'ralplan.interview_scored_by.role', 48)
        _clean_line(sb['agent'], 'ralplan.interview_scored_by.agent', 120)
        if type(sb['independent']) is not bool:
            raise ValueError('ralplan.interview_scored_by.independent must be bool')

    policy = resolve_reserve_policy(budget, min_reserve_permille)
    if 'min_reserve_permille' in ralplan:
        rec_res = _safe_int(ralplan['min_reserve_permille'], 'ralplan.min_reserve_permille', 0, 500)
        if rec_res < policy['min_reserve_permille']:
            raise ValueError(
                f'ralplan.min_reserve_permille ({rec_res}) is lower than enforced reserve policy '
                f'({policy["min_reserve_permille"]})'
            )
    if 'reserve_policy' in ralplan:
        if ralplan['reserve_policy'] != policy:
            raise ValueError('ralplan.reserve_policy does not match enforced frozen governance/budget.yaml policy')

    _clean_line(ralplan['project'], 'ralplan.project', 120)
    ep = _safe_int(ralplan['epoch'], 'ralplan.epoch', 1, 10_000)
    intent_sha = hex_digest(ralplan['intent_sha256'], 'ralplan.intent_sha256')
    max_iters = _safe_int(ralplan['max_iterations'], 'ralplan.max_iterations', 1, 5)
    status = ralplan['status']
    if status not in RALPLAN_STATUSES:
        raise ValueError(f'invalid ralplan.status: {status!r}')

    iters = ralplan['iterations']
    if not isinstance(iters, list) or not (1 <= len(iters) <= max_iters):
        raise ValueError(f'ralplan.iterations must have 1..{max_iters} entries')

    for idx, it in enumerate(iters, 1):
        fields(
            it,
            {
                'iteration',
                'snapshot_sha256',
                'planner_blueprint',
                'feasibility_evidence',
                'walking_skeleton_evidence',
                'challenger_review',
                'critic_review',
            },
            f'iterations[{idx}]',
        )
        if it['iteration'] != idx:
            raise ValueError(f'iterations[{idx}].iteration must equal {idx}')
        snap = hex_digest(it['snapshot_sha256'], f'iterations[{idx}].snapshot_sha256')
        _validate_planner_blueprint(it['planner_blueprint'], idx)

        fe = it['feasibility_evidence']
        fields(fe, {'snapshot_sha256', 'report_sha256', 'report'}, f'iterations[{idx}].feasibility_evidence')
        if hex_digest(fe['snapshot_sha256'], 'feasibility.snapshot_sha256') != snap:
            raise ValueError(f'iterations[{idx}].feasibility_evidence snapshot_sha256 mismatch')
        fe_eval = validate_feasibility_study(
            fe['report'],
            min_reserve_permille=policy['min_reserve_permille'],
            reserve_policy=policy,
        )
        if hex_digest(fe['report_sha256'], 'feasibility.report_sha256') != fe_eval['report_sha256']:
            raise ValueError(f'iterations[{idx}].feasibility_evidence report_sha256 mismatch')

        ws = it['walking_skeleton_evidence']
        ws_allowed = {
            'snapshot_sha256',
            'l1_passed',
            'l1_measurement_sha256',
            'l1_blockers',
            'dag_dry_run_passed',
            'executed_works',
            'failed_works',
            'write_scope_tamper_rejected',
            'tamper_probe_detail',
            'oracle_tree_sha256',
            'plan_sha256',
        }
        for opt_ws in (
            'oracle_controls_passed',
            'l1_controls_passed',
            'unimplemented_works',
            'unimplemented_work_details',
            'negative_only_works',
            'budget_check_verdict',
            'budget_check_reasons',
            'check_mode',
            'consensus_eligible',
            'cache_hits',
        ):
            if isinstance(ws, dict) and opt_ws in ws:
                ws_allowed.add(opt_ws)
        fields(ws, ws_allowed, f'iterations[{idx}].walking_skeleton_evidence')
        if hex_digest(ws['snapshot_sha256'], 'skeleton.snapshot_sha256') != snap:
            raise ValueError(f'iterations[{idx}].walking_skeleton_evidence snapshot_sha256 mismatch')
        for bkey in ('l1_passed', 'dag_dry_run_passed', 'write_scope_tamper_rejected'):
            if type(ws[bkey]) is not bool:
                raise ValueError(f'walking_skeleton_evidence.{bkey} must be bool')
        for opt_bkey in ('oracle_controls_passed', 'l1_controls_passed'):
            if opt_bkey in ws and type(ws[opt_bkey]) is not bool:
                raise ValueError(f'walking_skeleton_evidence.{opt_bkey} must be bool')
        if 'unimplemented_works' in ws:
            _string_list(ws['unimplemented_works'], 'skeleton.unimplemented_works', allow_empty=True)
        if 'unimplemented_work_details' in ws:
            uwd = ws['unimplemented_work_details']
            if not isinstance(uwd, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in uwd.items()):
                raise ValueError('walking_skeleton_evidence.unimplemented_work_details must be a str->str map')
        if 'negative_only_works' in ws:
            now = ws['negative_only_works']
            if not isinstance(now, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in now.items()
            ):
                raise ValueError('walking_skeleton_evidence.negative_only_works must be a non-empty str->str map')
        if 'check_mode' in ws and ws['check_mode'] not in ('full', 'fast'):
            raise ValueError('walking_skeleton_evidence.check_mode must be full or fast')
        if 'consensus_eligible' in ws and type(ws['consensus_eligible']) is not bool:
            raise ValueError('walking_skeleton_evidence.consensus_eligible must be bool')
        if 'cache_hits' in ws:
            _string_list(ws['cache_hits'], 'skeleton.cache_hits', allow_empty=True)
        if 'budget_check_verdict' in ws:
            _clean_line(ws['budget_check_verdict'], 'skeleton.budget_check_verdict', 32)
        if 'budget_check_reasons' in ws:
            _string_list(ws['budget_check_reasons'], 'skeleton.budget_check_reasons', allow_empty=True)
        for hkey in ('l1_measurement_sha256', 'oracle_tree_sha256', 'plan_sha256'):
            if ws[hkey]:
                hex_digest(ws[hkey], f'walking_skeleton_evidence.{hkey}')
        _string_list(ws['l1_blockers'], 'skeleton.l1_blockers', allow_empty=True)
        _string_list(ws['executed_works'], 'skeleton.executed_works', allow_empty=True)
        _string_list(ws['failed_works'], 'skeleton.failed_works', allow_empty=True)
        _clean_line(ws['tamper_probe_detail'], 'skeleton.tamper_probe_detail', 240)

        ch = it['challenger_review']
        ch_allowed = {'model', 'snapshot_sha256', 'verdict', 'steelman_summary', 'work_convergence_ok', 'concerns'}
        if isinstance(ch, dict) and 'requires_repo_edit' in ch:
            ch_allowed.add('requires_repo_edit')
        fields(ch, ch_allowed, f'iterations[{idx}].challenger_review')
        if 'requires_repo_edit' in ch and type(ch['requires_repo_edit']) is not bool:
            raise ValueError('challenger.requires_repo_edit must be bool')
        _clean_line(ch['model'], 'challenger.model', 120)
        if hex_digest(ch['snapshot_sha256'], 'challenger.snapshot_sha256') != snap:
            raise ValueError(f'iterations[{idx}].challenger_review snapshot_sha256 mismatch')
        if ch['verdict'] not in ('PASS', 'REVISE', 'SKIPPED_INFEASIBLE'):
            raise ValueError(f'invalid challenger verdict: {ch["verdict"]!r}')
        _clean_line(ch['steelman_summary'], 'challenger.steelman_summary', 300)
        if type(ch['work_convergence_ok']) is not bool:
            raise ValueError('challenger.work_convergence_ok must be bool')
        _string_list(ch['concerns'], 'challenger.concerns', allow_empty=True, max_items=16)

        cr = it['critic_review']
        cr_allowed = {
            'model',
            'snapshot_sha256',
            'verdict',
            'p0_loopholes',
            'p1_findings',
            'macro_guards_verified',
            'rationale',
        }
        if isinstance(cr, dict) and 'requires_repo_edit' in cr:
            cr_allowed.add('requires_repo_edit')
        fields(cr, cr_allowed, f'iterations[{idx}].critic_review')
        if 'requires_repo_edit' in cr and type(cr['requires_repo_edit']) is not bool:
            raise ValueError('critic.requires_repo_edit must be bool')
        _clean_line(cr['model'], 'critic.model', 120)
        if hex_digest(cr['snapshot_sha256'], 'critic.snapshot_sha256') != snap:
            raise ValueError(f'iterations[{idx}].critic_review snapshot_sha256 mismatch')
        if cr['verdict'] not in ('APPROVE', 'REJECT', 'SKIPPED_INFEASIBLE', 'SKIPPED_CHALLENGER_REVISE'):
            raise ValueError(f'invalid critic verdict: {cr["verdict"]!r}')
        if cr['verdict'] == 'SKIPPED_CHALLENGER_REVISE':
            if ch['verdict'] != 'REVISE':
                raise ValueError('critic SKIPPED_CHALLENGER_REVISE requires challenger verdict REVISE')
            if cr['p0_loopholes']:
                raise ValueError('critic SKIPPED_CHALLENGER_REVISE cannot carry p0_loopholes')
        if not isinstance(cr['p0_loopholes'], list) or not isinstance(cr['p1_findings'], list):
            raise ValueError('critic p0_loopholes and p1_findings must be lists')
        for f_list, f_lbl in ((cr['p0_loopholes'], 'p0_loophole'), (cr['p1_findings'], 'p1_finding')):
            for f_item in f_list:
                fields(f_item, {'id', 'scope', 'summary'}, f_lbl)
                _clean_line(f_item['id'], f'{f_lbl}.id', 48)
                _clean_line(f_item['scope'], f'{f_lbl}.scope', 64)
                _clean_line(f_item['summary'], f'{f_lbl}.summary', 240)
        if cr['verdict'] == 'APPROVE' and cr['p0_loopholes']:
            raise ValueError('critic_review cannot APPROVE while p0_loopholes is non-empty')
        if type(cr['macro_guards_verified']) is not bool:
            raise ValueError('critic.macro_guards_verified must be bool')
        _clean_line(cr['rationale'], 'critic.rationale', 300)

    # Evaluate final iteration readiness & 4-tier risks
    last = iters[-1]
    last_snap = last['snapshot_sha256']
    bp = last['planner_blueprint']
    fe_report = last['feasibility_evidence']['report']
    fe_eval = validate_feasibility_study(
        fe_report,
        min_reserve_permille=policy['min_reserve_permille'],
        reserve_policy=policy,
    )
    ws = last['walking_skeleton_evidence']
    ch = last['challenger_review']
    cr = last['critic_review']

    hard_blockers: list[dict[str, str]] = []
    pending_checks: list[dict[str, str]] = []
    waivable_risks: list[dict[str, str]] = []
    advisories: list[dict[str, str]] = []

    if expected_intent_sha256 is not None:
        if hex_digest(expected_intent_sha256, 'expected_intent_sha256') != intent_sha:
            hard_blockers.append({
                'code': 'BLK-INTENT-DRIFT',
                'scope': 'Top',
                'category': 'Intent Spec Drift',
                'summary': 'Ralplan が参照する IntentSpec ハッシュと現在の要求仕様書が不一致です。',
                'resolution': '最新の要求仕様書に対して Ralplan 合意・検証を再実行してください（免除不可）。',
            })

    if expected_snapshot_sha256 is not None:
        if hex_digest(expected_snapshot_sha256, 'expected_snapshot_sha256') != last_snap:
            hard_blockers.append({
                'code': 'BLK-SNAP-DRIFT',
                'scope': 'Top',
                'category': 'Governance / Testbench Drift',
                'summary': 'Ralplan 完了後に governance/* または verify/* が変更されており証跡と一致しません。',
                'resolution': '現在のコミットスナップショットに対して Feasibility・Walking Skeleton・独立監査を再実行してください。',
            })

    # 1. Feasibility checks
    if not fe_eval['feasible']:
        cx = fe_report.get('counterexample') or {}
        hard_blockers.append({
            'code': 'BLK-FEAS-INFEASIBLE',
            'scope': 'Feasibility',
            'category': 'Physical Infeasibility',
            'summary': f'物理成立性検証で不成立と判定: {_opt_line(cx.get("summary") or "Must 制約同時成立不可", 180)}',
            'resolution': f'要求仕様・面積枠・電力枠を再交渉してください（{_opt_line(cx.get("measured_vs_limit"), 120)}）。',
        })
    for rv in fe_eval['reserve_violations']:
        pct_actual = _fmt_permille_pct(rv['reserve_permille'])
        pct_req = _fmt_permille_pct(rv['required_permille'])
        hard_blockers.append({
            'code': f'BLK-RES-{rv["axis"][:16].upper()}',
            'scope': 'Budget',
            'category': 'Insufficient Budget Reserve',
            'summary': f'物理バジェット軸 {rv["axis"]} の予備余白が {pct_actual}（基準 {pct_req} 未満）です。',
            'resolution': f'ブロック配分の見直しまたは上位面積・電力上限の緩和により {pct_req} 以上の余白を確保してください。',
        })
    if policy['customized']:
        waivable_risks.append({
            'code': 'RSV-POLICY-CUSTOM',
            'scope': 'Budget',
            'category': 'Frozen Custom Reserve Policy',
            'summary': (
                f'governance/budget.yaml の凍結 reserve_policy を適用'
                f'（基準 {_fmt_permille_pct(policy["min_reserve_permille"])}）: {policy["rationale"]}'
            ),
            'impact': '標準 15% 基準からの差分（固定シャトル枠・固定構造物等）を HG1 承認者が明示確認・受容する必要があります。',
        })

    # Cross-check governance/budget.yaml allocations vs total if provided
    if isinstance(budget, dict) and isinstance(budget.get('total'), dict) and isinstance(budget.get('allocations'), dict):
        rules = budget.get('rules') or {}
        for axis, total_cap in sorted(budget['total'].items()):
            if str(rules.get(axis, 'Sum')) == 'Sum' and type(total_cap) is int and total_cap > 0:
                alloc_sum = sum(int(v.get(axis, 0)) for v in budget['allocations'].values() if isinstance(v, dict))
                if alloc_sum > total_cap:
                    hard_blockers.append({
                        'code': f'BLK-BUD-OVER-{axis[:12].upper()}',
                        'scope': 'Budget',
                        'category': 'Budget Allocation Overflow',
                        'summary': f'governance/budget.yaml の {axis} ブロック割当合計 ({alloc_sum}) が上限 ({total_cap}) を超過しています。',
                        'resolution': '割当合計が上限以下かつ予備余白を残すよう budget.yaml を修正してください。',
                    })

    # 2. Walking Skeleton & Write-Scope Tamper Lock checks
    if fe_eval['feasible']:
        if not ws['l1_passed'] or ws['l1_blockers']:
            blk_txt = ', '.join(ws['l1_blockers']) or 'l1_passed=false'
            hard_blockers.append({
                'code': 'BLK-SKEL-L1',
                'scope': 'EDA Flow',
                'category': 'EDA Flow Readiness Failure',
                'summary': f'最小リファレンスセルによる EDA フロー貫通確認が失敗しました ({blk_txt})。',
                'resolution': 'verify/run_l1.py のブロッカーを解消し全ツールチェーン貫通を確認してください（免除不可）。',
            })
        if not ws['dag_dry_run_passed'] or ws['failed_works']:
            b_reasons = list(ws.get('budget_check_reasons') or [])
            parts = list(ws['failed_works']) + [f'A_budget_check:{r}' for r in b_reasons]
            fw_txt = ', '.join(parts) or 'dag_dry_run_passed=false'
            hard_blockers.append({
                'code': 'BLK-SKEL-DAG',
                'scope': 'Design Flow',
                'category': 'Work Gate Plumbing Failure',
                'summary': f'ブロック別検証スクリプトの疎通確認（Dry-Run）で失敗が発生しました ({fw_txt})。',
                'resolution': '全 Work ノードの採点スクリプトおよび governance/plan.json・governance/budget.yaml の整合を修正してください。',
            })
        if not ws['executed_works']:
            pending_checks.append({
                'code': 'PND-SKEL-UNRUN',
                'scope': 'Design Flow',
                'category': 'Unrun Walking Skeleton',
                'summary': 'Walking Skeleton の Work DAG 疎通確認が未実行です。',
                'resolution': '着工承認前に全 Work ノードの疎通確認を完走させてください（免除不可）。',
            })
        if not ws['write_scope_tamper_rejected']:
            hard_blockers.append({
                'code': 'BLK-SKEL-TAMPER',
                'scope': 'Integrity Lock',
                'category': 'Write-Scope Protection Failure',
                'summary': 'テストベンチ保護領域（verify/）への 1 バイト改ざん拒否テストが通過していません。',
                'resolution': 'write_scope 境界保護が Fail-Closed で機能することを確認してください（免除不可）。',
            })
        if ws.get('check_mode') == 'fast' or ws.get('consensus_eligible') is False:
            pending_checks.append({
                'code': 'PND-FULL-CHECK-REQUIRED',
                'scope': 'WalkingSkeleton',
                'category': 'Fast Check Only (Full Re-Run Required)',
                'summary': '直近の機械検査は短縮検査（fast mode）のため、HG1 合意・凍結には全検査（full mode）の再実行が必須です。',
                'resolution': '合意直前に全 Work をキャッシュ無しの full mode で再実行してください。',
            })
        for neg_wid, neg_reason in sorted((ws.get('negative_only_works') or {}).items()):
            waivable_risks.append({
                'code': f'RISK-NEG-ONLY-{neg_wid[:24]}',
                'scope': neg_wid,
                'category': 'Positive Fixture Unverified Before HG1',
                'summary': f'{neg_wid}: 良品は未確認（HG1 後に初回良品で検証必須） — 理由: {_opt_line(neg_reason, 180)}',
                'impact': 'HG1 時点では不良品の不合格（bad=Fail）のみ実証済み。最初の良品が全検査に合格するまでこの部品は合格扱いになりません。',
            })

    # 3. Plot Plan & Executable Pre-Mortem Bindings
    if not bp['plot_plan']:
        pending_checks.append({
            'code': 'PND-PLOT-PLAN',
            'scope': 'Verification',
            'category': 'Missing Signoff Plot Plan',
            'summary': 'HG2 で提出を義務付ける決定論的グラフ定義（Signoff Plot Plan）が空です。',
            'resolution': '主要特性（周波数応答・過渡応答・ばらつき等）のプロット定義を凍結計画に含めてください。',
        })

    pms = bp['pre_mortem']
    phys_cnt = sum(1 for p in pms if p['category'] == 'physics_cliff')
    hack_cnt = sum(1 for p in pms if p['category'] == 'reward_hacking')
    if len(pms) < 3 or phys_cnt < 1 or hack_cnt < 2:
        pending_checks.append({
            'code': 'PND-PM-COVERAGE',
            'scope': 'Verification',
            'category': 'Insufficient Pre-Mortem Analysis',
            'summary': f'Pre-Mortem 分析が不足しています（合計 {len(pms)}/3 件、物理崖 {phys_cnt}/1 件、抜け穴想定 {hack_cnt}/2 件）。',
            'resolution': '最低 1 件の物理・寄生崖と 2 件以上のテスト抜け穴シナリオを洗い出しテストベンチへ束縛してください。',
        })

    pre_mortem_bindings: list[dict[str, Any]] = []
    for pm in pms:
        ok, detail = verify_pre_mortem_binding(
            pm,
            plan=plan,
            plot_plan=bp['plot_plan'],
            planned_coverage=bp['planned_coverage'],
            skeleton_evidence=ws,
        )
        pre_mortem_bindings.append({
            'id': pm['id'],
            'category': pm['category'],
            'scenario': pm['scenario'],
            'impact': pm['impact'],
            'mitigation_summary': pm['mitigation_summary'],
            'bound': ok,
            'binding_target': detail,
            'promoted_from_guard_id': _opt_line(pm.get('promoted_from_guard_id'), 64),
        })
        if not ok:
            pending_checks.append({
                'code': f'PND-PM-{pm["id"]}',
                'scope': 'Verification',
                'category': 'Unbound Pre-Mortem Mitigation',
                'summary': f'Pre-Mortem {pm["id"]} ({pm["scenario"][:80]}) の対策が凍結テストベンチへ機械束縛されていません ({detail})。',
                'resolution': '作文のみの対策を禁止します。plan.json の required_checks / corners / plot_plan / dut_equivalence へ紐付けてください。',
            })

    # 4. Macro Loop Prior Guards Continuity (Epoch N -> Epoch N+1)
    if isinstance(prior_guards, dict):
        promoted = prior_guards.get('promoted_assertions') or []
        bound_guard_ids = {
            row['promoted_from_guard_id']
            for row in pre_mortem_bindings
            if row['bound'] and row['promoted_from_guard_id']
        }
        for idx_g, pa in enumerate(promoted, 1):
            gid = _opt_line(pa.get('id') or f'GUARD-{idx_g}', 64)
            if gid and gid not in bound_guard_ids:
                hard_blockers.append({
                    'code': f'BLK-MACRO-{gid[:16]}',
                    'scope': _opt_line(pa.get('scope') or 'Top', 48),
                    'category': 'Dropped Prior-Epoch Guard',
                    'summary': f'前 Epoch で抽出された失敗防止ガード ({gid}: {_opt_line(pa.get("assertion"), 100)}) が新テスト計画に束縛されていません。',
                    'resolution': '前 Epoch の失敗条件を新テストベンチに組み込み pre_mortem.promoted_from_guard_id で束縛してください。',
                })

    # 5. Challenger & Cross-Vendor Critic checks
    if fe_eval['feasible']:
        if ch['verdict'] != 'PASS' or not ch['work_convergence_ok']:
            pending_checks.append({
                'code': 'PND-CHALLENGER',
                'scope': 'Architecture',
                'category': 'Architecture Challenger Revision Needed',
                'summary': f'アーキテクチャ対案検証（Challenger）が未収束です ({ch["verdict"]})。',
                'resolution': '対案トレードオフまたは Work 分割の収束性を修正し Challenger PASS を得てください。',
            })

        critic_vendor = _resolve_vendor(cr['model'])
        if models is not None:
            if all(':' in str(v) for v in models.values()):
                try:
                    independent_reviewer(models)
                except ValueError as exc:
                    hard_blockers.append({
                        'code': 'BLK-MODEL-ROLES',
                        'scope': 'Governance',
                        'category': 'Cross-Vendor Role Violation',
                        'summary': f'ロール別モデル設定が異種ベンダー独立監査規約を満たしていません ({exc})。',
                        'resolution': 'Architect / Builder とは異なるモデルベンダーを Reviewer / Critic に割り当ててください。',
                    })
            arch_v = _resolve_vendor(str(models.get('prism-architect') or ''))
            bld_v = _resolve_vendor(str(models.get('prism-builder') or ''))
            if not critic_vendor or critic_vendor in (arch_v, bld_v):
                hard_blockers.append({
                    'code': 'BLK-CRITIC-VENDOR',
                    'scope': 'PeerReview',
                    'category': 'Same-Vendor Critic Blocked',
                    'summary': f'独立監査（Critic: {cr["model"]}）が設計担当と同一または不明ベンダーです。',
                    'resolution': 'Architect / Builder と異なるベンダーのモデルで敵対的仕様・テスト監査を実行してください（免除不可）。',
                })
        elif critic_vendor is None:
            hard_blockers.append({
                'code': 'BLK-CRITIC-VENDOR',
                'scope': 'PeerReview',
                'category': 'Unrecognized Critic Vendor',
                'summary': f'独立監査モデル ({cr["model"]}) のベンダーを特定できません。',
                'resolution': '検証可能な既知プロバイダ／モデルファミリを指定してください。',
            })

        if cr['verdict'] != 'APPROVE' or cr['p0_loopholes']:
            p0_summary = '; '.join(x['summary'] for x in cr['p0_loopholes'][:2]) or cr['rationale'][:140]
            hard_blockers.append({
                'code': 'BLK-CRITIC-REJECT',
                'scope': 'PeerReview',
                'category': 'Independent Peer Review Block',
                'summary': f'異種ベンダー独立監査が仕様・テスト抜け穴を検出し差し戻しました ({p0_summary})。',
                'resolution': '指摘されたテストベンチ抜け穴・物理崖を塞いで次の Ralplan イテレーションを実行してください。',
            })
        if ep > 1 and isinstance(prior_guards, dict) and (prior_guards.get('promoted_assertions')) and not cr['macro_guards_verified']:
            pending_checks.append({
                'code': 'PND-MACRO-CRITIC',
                'scope': 'PeerReview',
                'category': 'Prior-Epoch Guard Audit Pending',
                'summary': '独立監査による前 Epoch 失敗ガードの組込み確認が未完了です。',
                'resolution': 'Critic に macro_compiled_guards の反映有無を監査させてください。',
            })
        for p1 in cr['p1_findings']:
            advisories.append({
                'code': p1['id'],
                'scope': p1['scope'],
                'category': 'Peer Review Advisory',
                'summary': p1['summary'],
            })

    # 6. Explicit Assumptions & Boundary Exclusions
    for asm in bp['assumptions_and_exclusions']:
        if asm['accepted_at_hg1']:
            waivable_risks.append({
                'code': asm['id'],
                'scope': asm['scope'],
                'category': 'Accepted Boundary / Exclusion',
                'summary': asm['summary'],
                'impact': (
                    '個別ブロック検証で再確認予定'
                    if asm['must_verify_in_work']
                    else '本テープアウトのモデル化対象外（人間が境界前提として受容）'
                ),
            })
        elif not asm['must_verify_in_work']:
            pending_checks.append({
                'code': f'PND-ASM-{asm["id"]}',
                'scope': asm['scope'],
                'category': 'Unresolved Assumption',
                'summary': f'前提条件 {asm["id"]} ({asm["summary"]}) が受容も検証計画化もされていません。',
                'resolution': 'テストベンチの検証項目へ追加するか、着工時の明示的な境界前提として定義してください。',
            })

    if status != 'CONSENSUS_APPROVED' and not hard_blockers and not pending_checks:
        pending_checks.append({
            'code': 'PND-RALPLAN-STATUS',
            'scope': 'Governance',
            'category': 'Consensus Incomplete',
            'summary': f'Ralplan ステータスが CONSENSUS_APPROVED に到達していません ({status})。',
            'resolution': '合意ループを完了させステータスを CONSENSUS_APPROVED に確定してください。',
        })

    consensus_ready = (len(hard_blockers) == 0) and (len(pending_checks) == 0)
    out = {
        'ralplan_sha256': digest(ralplan),
        'epoch': ep,
        'status': status,
        'iterations_run': len(iters),
        'max_iterations': max_iters,
        'snapshot_sha256': last_snap,
        'min_reserve_permille': policy['min_reserve_permille'],
        'reserve_policy': policy,
        'interview_skipped': bool(ralplan.get('interview_skipped')),
        'feasibility': fe_eval,
        'pre_mortem_bindings': pre_mortem_bindings,
        'hard_blockers': hard_blockers,
        'pending_checks': pending_checks,
        'waivable_risks': waivable_risks,
        'advisories': advisories,
        'consensus_ready': consensus_ready,
    }
    canonical(out)
    return out


def evaluate_pre_hg1_gate(
    *,
    intent_spec: dict[str, Any],
    ralplan: dict[str, Any],
    plan: dict[str, Any] | None = None,
    budget: dict[str, Any] | None = None,
    models: dict[str, str] | None = None,
    expected_snapshot_sha256: str | None = None,
    prior_guards: dict[str, Any] | None = None,
    max_ambiguity_permille: int = 150,
    min_reserve_permille: int | None = None,
    interview_skipped: bool = False,
) -> dict[str, Any]:
    """Authoritative Pre-HG1 readiness gate combining Stage-1 Interview (or explicit skip) and mandatory Stage-2 Ralplan."""
    # Unify skip authority: ONLY the explicit caller flag (`--skip-interview` / `skip_interview: true`)
    # may authorize skipping the interview — never an unverified field inside an external intent.json or ralplan.json.
    skipped = bool(interview_skipped)
    iv = evaluate_interview_ambiguity(
        intent_spec,
        max_ambiguity_permille=max_ambiguity_permille,
        allow_skipped=skipped,
    )
    rp = validate_ralplan_record(
        ralplan,
        plan=plan,
        budget=budget,
        models=models,
        expected_intent_sha256=iv['intent_sha256'],
        expected_snapshot_sha256=expected_snapshot_sha256,
        prior_guards=prior_guards,
        min_reserve_permille=min_reserve_permille,
    )

    hard_blockers = list(rp['hard_blockers'])
    pending_checks = list(rp['pending_checks'])
    waivable_risks = list(rp['waivable_risks'])
    advisories = list(rp['advisories'])
    if skipped:
        waivable_risks.append({
            'code': 'INT-SKIPPED',
            'scope': 'Specification',
            'category': 'Explicit Human Acknowledgment Required: Interview Skipped',
            'summary': 'Pre-HG1 インタビュー（prism-interview）を明示省略し、governance/ の必須計画項目のみで着工計画を策定しました。',
            'impact': 'HG1 承認署名（subject）に interview 省略が記録されます。人間承認者が仕様の抜け漏れが無いことを明示確認してください。',
        })
    elif ralplan.get('interview_skipped') is True:
        pending_checks.insert(
            0,
            {
                'code': 'PND-INTERVIEW-SKIP-ACK',
                'scope': 'Specification',
                'category': 'Unacknowledged Interview Skip',
                'summary': 'Ralplan は prism-interview 省略で作成されていますが、明示的な --skip-interview 確認が渡されていません。',
                'resolution': 'prism-interview を実施して intent_spec.json を用意するか、仕様に曖昧さが無いことを人間が確認した上で --skip-interview を明示指定して承認してください。',
            },
        )
    else:
        if not iv['ready_for_ralplan']:
            nq = iv['next_question']['question'] if iv['next_question'] else '曖昧度閾値超過'
            pending_checks.insert(
                0,
                {
                    'code': 'PND-INTERVIEW',
                    'scope': 'Specification',
                    'category': 'Specification Ambiguity',
                    'summary': (
                        f'要求仕様の曖昧度が {iv["ambiguity_permille"] // 10}% '
                        f'（許容上限 {iv["max_ambiguity_permille"] // 10}%）または必須項目未確定です。'
                    ),
                    'resolution': f'着工前に未確定仕様を明確化してください: {nq}',
                },
            )
        if iv.get('self_scored_warning'):
            sb = iv.get('scored_by') or {}
            advisories.append({
                'code': 'ADV-INTERVIEW-SCORER',
                'scope': 'Specification',
                'category': 'Interview Clarity Scorer Provenance',
                'summary': (
                    f'仕様明確度の採点者が独立確認済みではありません '
                    f'(role={sb.get("role", "unspecified")}, agent={sb.get("agent", "unspecified")})。'
                ),
            })

    freeze_allowed = (len(hard_blockers) == 0) and (len(pending_checks) == 0)
    if not freeze_allowed:
        overall_status = 'EXPLORATION_BLOCKED'
    elif waivable_risks:
        overall_status = 'READY_WITH_ASSUMPTIONS'
    else:
        overall_status = 'READY_TO_FREEZE'

    out = {
        'schema': PRE_HG1_GATE_SCHEMA,
        'project': intent_spec['project'],
        'epoch': intent_spec['epoch'],
        'overall_status': overall_status,
        'freeze_allowed': freeze_allowed,
        'interview_skipped': skipped,
        'interview_scored_by': iv['scored_by'],
        'interview': iv,
        'ralplan': rp,
        'hard_blockers': hard_blockers,
        'pending_checks': pending_checks,
        'waivable_risks': waivable_risks,
        'advisories': advisories,
    }
    canonical(out)
    return out
