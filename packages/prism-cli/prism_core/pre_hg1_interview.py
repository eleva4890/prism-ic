"""Stage-1 Pre-HG1 specification interview (`prism-interview` / `prism.intent-spec/v1`).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic):
- Validates `prism.intent-spec/v1` including exact scaled-integer comparators
  (`min`, `max`, `eq`, `range`, `enum`), numeric/unit display consistency,
  structured measurement definitions, verification bindings, platform metadata,
  evidence provenance refs, token spend cap, and frozen interview policy.
- Detects cross-dimension and platform contradictions (e.g. excluded PDK/shuttle,
  conflicting supply rails, pin limits, missing measurement definitions).
- Scores ambiguity across 6 Mixed-Signal IC dimensions in integer permille,
  enforces blocking vs non-blocking open questions, and emits at most one
  dependency-DAG-ordered next question with explicit provenance and rationale.
"""
import re
from typing import Any

from .analysis import text, vendor
from .canonical import canonical, digest, fields, hex_digest

INTENT_SCHEMA = 'prism.intent-spec/v1'
INTERVIEW_GATE_SCHEMA = 'prism.interview-gate/v1'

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

# Topological interview dependency DAG:
# PDK/shuttle -> power/pins/area -> performance -> measurement/oracle -> tradeoffs -> resource.
DIMENSION_DEPENDENCY_TIER: dict[str, int] = {
    'process_shuttle_boundary': 0,
    'power_clock_interface': 1,
    'hard_must_vs_target_specs': 2,
    'pvt_mc_verification_scope': 3,
    'tradeoff_hierarchy': 4,
    'resource_abort_policy': 5,
}

DIMENSION_DEPENDS_ON: dict[str, tuple[str, ...]] = {
    'process_shuttle_boundary': (),
    'power_clock_interface': ('process_shuttle_boundary',),
    'hard_must_vs_target_specs': ('process_shuttle_boundary', 'power_clock_interface'),
    'pvt_mc_verification_scope': ('process_shuttle_boundary', 'hard_must_vs_target_specs'),
    'tradeoff_hierarchy': ('hard_must_vs_target_specs',),
    'resource_abort_policy': (),
}

DIMENSION_DOWNSTREAM: dict[str, tuple[str, ...]] = {
    'process_shuttle_boundary': ('power_clock_interface', 'hard_must_vs_target_specs', 'pvt_mc_verification_scope'),
    'power_clock_interface': ('hard_must_vs_target_specs', 'pvt_mc_verification_scope'),
    'hard_must_vs_target_specs': ('pvt_mc_verification_scope', 'tradeoff_hierarchy'),
    'pvt_mc_verification_scope': (),
    'tradeoff_hierarchy': (),
    'resource_abort_policy': (),
}

QUESTION_KINDS = ('blocking', 'deferred', 'advisory', 'awaiting_evidence')
SPEC_COMPARATORS = ('min', 'max', 'eq', 'range', 'enum')
DEFAULT_MAX_AMBIGUITY_PERMILLE = 150
DEFAULT_MIN_DIMENSION_CLARITY_PERMILLE = 700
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


def _power_of_ten_digits(scale: int) -> int | None:
    if scale <= 0:
        return None
    n = scale
    digits = 0
    while n > 1 and n % 10 == 0:
        n //= 10
        digits += 1
    return digits if n == 1 else None


def format_scaled_decimal(value_scaled: int, scale: int) -> str:
    """Deterministically format an exact integer scaled value without floating-point arithmetic."""
    if type(value_scaled) is not int or type(scale) is not int or scale <= 0:
        raise ValueError('expected integer value_scaled and positive integer scale')
    digits = _power_of_ten_digits(scale)
    if digits is None:
        return f'{value_scaled}/{scale}'
    sign = '-' if value_scaled < 0 else ''
    av = abs(value_scaled)
    if digits == 0:
        return f'{sign}{av}'
    whole, frac = divmod(av, scale)
    if frac == 0:
        return f'{sign}{whole}'
    frac_str = f'{frac:0{digits}d}'.rstrip('0')
    return f'{sign}{whole}.{frac_str}'


def parse_decimal_to_scaled(raw_text: str, scale: int) -> tuple[int | None, str]:
    """Parse leading exact decimal number and trailing unit token from display text (zero floats)."""
    cleaned = raw_text.strip()
    m = re.match(r'^(?:>=|<=|==|=|>|<|≥|≤)?\s*([+-]?\d[\d,]*(?:\.\d+)?)\s*(.*)$', cleaned)
    if not m:
        return None, ''
    num_str = m.group(1).replace(',', '')
    tail_unit = m.group(2).strip()
    sign = -1 if num_str.startswith('-') else 1
    body = num_str.lstrip('+-')
    if '.' in body:
        whole_s, frac_s = body.split('.', 1)
    else:
        whole_s, frac_s = body, ''
    denom = 10 ** len(frac_s)
    numer = int(whole_s) * denom + (int(frac_s) if frac_s else 0)
    prod = numer * scale
    if prod % denom != 0:
        return None, tail_unit
    return sign * (prod // denom), tail_unit


def build_spec_entry(
    *,
    spec_id: str,
    block: str,
    parameter: str,
    tier: str,
    comparator: str,
    value_text: str,
    unit: str,
    conditions: str,
    max_value_text: str | None = None,
    allowed_values: list[str] | None = None,
    target_text: str | None = None,
    measurement: dict[str, Any] | None = None,
    verification_bindings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate canonical scaled-integer IntentSpec entry from human value + unit + comparator."""
    if comparator not in SPEC_COMPARATORS:
        raise ValueError(f'unsupported comparator {comparator!r}; expected one of {SPEC_COMPARATORS}')

    def _decimal_to_pair(txt: str) -> tuple[int, int]:
        body = txt.strip().replace(',', '')
        if not re.fullmatch(r'[+-]?\d+(?:\.\d+)?', body):
            raise ValueError(f'expected exact decimal number string, got {txt!r}')
        sign = -1 if body.startswith('-') else 1
        unsigned = body.lstrip('+-')
        if '.' in unsigned:
            w_s, f_s = unsigned.split('.', 1)
            f_s = f_s.rstrip('0')
        else:
            w_s, f_s = unsigned, ''
        sc = 10 ** len(f_s)
        val = sign * (int(w_s) * sc + (int(f_s) if f_s else 0))
        return val, sc

    entry: dict[str, Any] = {
        'id': _clean_line(spec_id, 'spec_id', 48),
        'block': _clean_line(block, 'block', 64),
        'parameter': _clean_line(parameter, 'parameter', 96),
        'tier': tier,
        'direction': comparator,
        'unit': unit.strip(),
        'conditions': _clean_line(conditions, 'conditions', 200),
    }
    if comparator == 'enum':
        if not allowed_values:
            raise ValueError('enum comparator requires non-empty allowed_values')
        entry['limit_scaled'] = 0
        entry['scale'] = 1
        entry['allowed_values'] = list(allowed_values)
        entry['limit_text'] = ' | '.join(str(v) for v in allowed_values)[:48]
    elif comparator == 'range':
        if max_value_text is None:
            raise ValueError('range comparator requires both value_text (min) and max_value_text (max)')
        v1, s1 = _decimal_to_pair(value_text)
        v2, s2 = _decimal_to_pair(max_value_text)
        sc = max(s1, s2)
        min_s = v1 * (sc // s1)
        max_s = v2 * (sc // s2)
        if min_s > max_s:
            raise ValueError(f'range min ({value_text}) exceeds max ({max_value_text})')
        entry['limit_scaled'] = min_s
        entry['min_scaled'] = min_s
        entry['max_scaled'] = max_s
        entry['scale'] = sc
        disp = f'{format_scaled_decimal(min_s, sc)}..{format_scaled_decimal(max_s, sc)}'
        entry['limit_text'] = f'{disp} {unit.strip()}'.strip()[:48]
    else:
        val_s, sc = _decimal_to_pair(value_text)
        entry['limit_scaled'] = val_s
        entry['scale'] = sc
        disp = format_scaled_decimal(val_s, sc)
        entry['limit_text'] = f'{disp} {unit.strip()}'.strip()[:48]
    if target_text:
        entry['target_text'] = target_text.strip()[:48]
    if measurement is not None:
        entry['measurement'] = measurement
    if verification_bindings is not None:
        entry['verification_bindings'] = verification_bindings
    return entry


def resolve_interview_policy(
    intent_spec: dict[str, Any] | None = None,
    *,
    cli_max_ambiguity_permille: int | None = None,
    cli_min_dimension_clarity_permille: int | None = None,
    allow_skipped: bool = False,
) -> dict[str, Any]:
    """Resolve and hash interview thresholds consistently across interview-check, ralplan-check, and hg1-dossier.

    CLI arguments may only tighten defaults (<= 150 ambiguity, >= 700 clarity) unless `allow_skipped` is active;
    relaxations must be declared inside frozen `intent_spec.interview_policy` with an explicit rationale.
    """
    base_amb = DEFAULT_MAX_AMBIGUITY_PERMILLE
    base_clar = DEFAULT_MIN_DIMENSION_CLARITY_PERMILLE
    rationale = ''
    raw_pol = intent_spec.get('interview_policy') if isinstance(intent_spec, dict) else None
    if raw_pol is not None:
        if not isinstance(raw_pol, dict):
            raise ValueError('intent_spec.interview_policy must be an object')
        allowed_pol = {'max_ambiguity_permille', 'min_dimension_clarity_permille', 'rationale'}
        fields(raw_pol, allowed_pol, 'intent_spec.interview_policy')
        base_amb = _safe_int(raw_pol['max_ambiguity_permille'], 'interview_policy.max_ambiguity_permille', 0, 500)
        base_clar = _safe_int(
            raw_pol['min_dimension_clarity_permille'],
            'interview_policy.min_dimension_clarity_permille',
            100,
            1000,
        )
        rationale = _opt_line(raw_pol.get('rationale'), 240)
        if (base_amb > DEFAULT_MAX_AMBIGUITY_PERMILLE or base_clar < DEFAULT_MIN_DIMENSION_CLARITY_PERMILLE) and not rationale:
            raise ValueError('intent_spec.interview_policy requires non-empty rationale when relaxing defaults')

    eff_amb = base_amb
    eff_clar = base_clar
    if cli_max_ambiguity_permille is not None:
        c_amb = _safe_int(cli_max_ambiguity_permille, 'max_ambiguity_permille', 0, 500)
        if not allow_skipped and c_amb > base_amb:
            raise ValueError(
                f'max_ambiguity_permille cannot be relaxed via CLI ({c_amb} > {base_amb}); '
                'declare a frozen interview_policy with rationale in governance/intent_spec'
            )
        eff_amb = c_amb if allow_skipped else min(base_amb, c_amb)
    if cli_min_dimension_clarity_permille is not None:
        c_clar = _safe_int(cli_min_dimension_clarity_permille, 'min_dimension_clarity_permille', 100, 1000)
        if not allow_skipped and c_clar < base_clar:
            raise ValueError(
                f'min_dimension_clarity_permille cannot be relaxed via CLI ({c_clar} < {base_clar}); '
                'declare a frozen interview_policy with rationale in governance/intent_spec'
            )
        eff_clar = c_clar if allow_skipped else max(base_clar, c_clar)

    policy: dict[str, Any] = {
        'max_ambiguity_permille': eff_amb,
        'min_dimension_clarity_permille': eff_clar,
        'customized': bool(eff_amb != DEFAULT_MAX_AMBIGUITY_PERMILLE or eff_clar != DEFAULT_MIN_DIMENSION_CLARITY_PERMILLE),
        'rationale': rationale,
    }
    policy['policy_sha256'] = digest(policy)
    canonical(policy)
    return policy


def _normalize_open_question(item: Any, dim_key: str, idx: int) -> dict[str, Any]:
    if isinstance(item, str):
        q = _clean_line(item, f'dimensions.{dim_key}.open_questions[{idx}]', 240)
        return {
            'id': f'Q-{dim_key[:6].upper()}-{idx:02d}',
            'question': q,
            'kind': 'blocking',
            'field': dim_key,
            'depends_on': list(DIMENSION_DEPENDS_ON.get(dim_key, ())),
        }
    if not isinstance(item, dict):
        raise ValueError(f'dimensions.{dim_key}.open_questions[{idx}] must be string or object')
    allowed_q = {'question', 'kind'}
    for opt in ('id', 'field', 'depends_on'):
        if opt in item:
            allowed_q.add(opt)
    fields(item, allowed_q, f'dimensions.{dim_key}.open_questions[{idx}]')
    q_txt = _clean_line(item['question'], f'dimensions.{dim_key}.open_questions[{idx}].question', 240)
    kind = item.get('kind', 'blocking')
    if kind not in QUESTION_KINDS:
        raise ValueError(f'invalid question kind {kind!r}; expected one of {QUESTION_KINDS}')
    qid = _clean_line(item.get('id') or f'Q-{dim_key[:6].upper()}-{idx:02d}', 'question.id', 48)
    fld = _clean_line(item.get('field') or dim_key, 'question.field', 64)
    deps = _string_list(
        item.get('depends_on') or list(DIMENSION_DEPENDS_ON.get(dim_key, ())),
        'question.depends_on',
        allow_empty=True,
        max_items=8,
    )
    return {'id': qid, 'question': q_txt, 'kind': kind, 'field': fld, 'depends_on': deps}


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
    for opt in (
        'exclusions',
        'eco_context',
        'scored_by',
        'interview_skipped',
        'decision_provenance',
        'platform',
        'evidence_refs',
        'interview_policy',
    ):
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
        if not isinstance(entry['open_questions'], list) or len(entry['open_questions']) > 16:
            raise ValueError(f'invalid open_questions list for dimensions.{dim_key}')
        for q_idx, q_item in enumerate(entry['open_questions'], 1):
            _normalize_open_question(q_item, dim_key, q_idx)

    if 'platform' in intent_spec:
        plat = intent_spec['platform']
        if not isinstance(plat, dict):
            raise ValueError('intent_spec.platform must be an object')
        plat_allowed = {'pdk_id'}
        for p_opt in (
            'shuttle_id', 'shuttle_variant', 'excluded_pdk_ids', 'excluded_shuttle_ids',
            'supply_mv', 'analog_pins_max', 'uses_vapwr', 'def_sha256',
            'def_area_um2_scaled', 'def_area_scale', 'adapter_sha256',
        ):
            if p_opt in plat:
                plat_allowed.add(p_opt)
        fields(plat, plat_allowed, 'intent_spec.platform')
        _clean_line(plat['pdk_id'], 'platform.pdk_id', 64)
        if 'shuttle_id' in plat and plat['shuttle_id'] is not None:
            _clean_line(plat['shuttle_id'], 'platform.shuttle_id', 64)
        if 'shuttle_variant' in plat and plat['shuttle_variant'] is not None:
            _clean_line(plat['shuttle_variant'], 'platform.shuttle_variant', 64)
        if 'excluded_pdk_ids' in plat:
            _string_list(plat['excluded_pdk_ids'], 'platform.excluded_pdk_ids', allow_empty=True, max_items=16)
        if 'excluded_shuttle_ids' in plat:
            _string_list(plat['excluded_shuttle_ids'], 'platform.excluded_shuttle_ids', allow_empty=True, max_items=16)
        if 'supply_mv' in plat:
            _safe_int(plat['supply_mv'], 'platform.supply_mv', 100, 50_000)
        if 'analog_pins_max' in plat:
            _safe_int(plat['analog_pins_max'], 'platform.analog_pins_max', 0, 1024)
        if 'uses_vapwr' in plat and type(plat['uses_vapwr']) is not bool:
            raise ValueError('platform.uses_vapwr must be bool')
        if 'def_sha256' in plat:
            hex_digest(plat['def_sha256'], 'platform.def_sha256')
        if 'adapter_sha256' in plat:
            hex_digest(plat['adapter_sha256'], 'platform.adapter_sha256')
        if 'def_area_um2_scaled' in plat:
            _safe_int(plat['def_area_um2_scaled'], 'platform.def_area_um2_scaled', 1, 2**52)
        if 'def_area_scale' in plat:
            _safe_int(plat['def_area_scale'], 'platform.def_area_scale', 1, 10**12)

    if 'evidence_refs' in intent_spec:
        ev_refs = intent_spec['evidence_refs']
        if not isinstance(ev_refs, list) or len(ev_refs) > 64:
            raise ValueError('intent_spec.evidence_refs must be a list of at most 64 items')
        for idx_e, er in enumerate(ev_refs, 1):
            er_allowed = {'id', 'kind', 'sha256'}
            if isinstance(er, dict):
                for e_opt in ('url', 'commit', 'summary', 'metrics'):
                    if e_opt in er:
                        er_allowed.add(e_opt)
            fields(er, er_allowed, f'evidence_refs[{idx_e}]')
            _clean_line(er['id'], f'evidence_refs[{idx_e}].id', 48)
            _clean_line(er['kind'], f'evidence_refs[{idx_e}].kind', 48)
            hex_digest(er['sha256'], f'evidence_refs[{idx_e}].sha256')
            if 'url' in er and er['url']:
                _clean_line(er['url'], f'evidence_refs[{idx_e}].url', 300)
            if 'commit' in er and er['commit']:
                _clean_line(er['commit'], f'evidence_refs[{idx_e}].commit', 64)
            if 'summary' in er and er['summary']:
                _clean_line(er['summary'], f'evidence_refs[{idx_e}].summary', 240)

    if 'interview_policy' in intent_spec:
        resolve_interview_policy(intent_spec, allow_skipped=bool(intent_spec.get('interview_skipped')))

    specs = intent_spec['specifications']
    if not isinstance(specs, list):
        raise ValueError('intent_spec.specifications must be a list')
    seen_spec_ids: set[str] = set()
    bounds_by_metric: dict[tuple[str, str], list[dict[str, Any]]] = {}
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
        if isinstance(sp, dict):
            for sp_opt in (
                'target_text', 'comparator', 'min_scaled', 'max_scaled',
                'allowed_values', 'measurement', 'verification_bindings',
            ):
                if sp_opt in sp:
                    sp_allowed.add(sp_opt)
        fields(sp, sp_allowed, f'specifications[{idx}]')
        sid = _clean_line(sp['id'], f'specifications[{idx}].id', 48)
        if sid in seen_spec_ids:
            raise ValueError(f'duplicate specification id: {sid}')
        seen_spec_ids.add(sid)
        blk = _clean_line(sp['block'], f'specifications[{idx}].block', 64)
        prm = _clean_line(sp['parameter'], f'specifications[{idx}].parameter', 96)
        if sp['tier'] not in ('hard', 'target'):
            raise ValueError(f'invalid specification tier for {sid}: {sp["tier"]!r}')
        direction = sp['direction']
        if direction not in SPEC_COMPARATORS:
            raise ValueError(f'invalid specification direction for {sid}: {direction!r}')
        if 'comparator' in sp and sp['comparator'] != direction:
            raise ValueError(f'specification {sid} comparator {sp["comparator"]!r} != direction {direction!r}')
        lim_s = _safe_int(sp['limit_scaled'], f'specifications[{idx}].limit_scaled')
        sc_val = _safe_int(sp['scale'], f'specifications[{idx}].scale', 1, 10**12)
        lim_txt = _clean_line(sp['limit_text'], f'specifications[{idx}].limit_text', 48)
        if not isinstance(sp['unit'], str):
            raise ValueError(f'specifications[{idx}].unit must be str')
        unit_s = sp['unit'].strip()
        _clean_line(sp['conditions'], f'specifications[{idx}].conditions', 200)

        if direction in ('min', 'max', 'eq'):
            parsed_s, tail_unit = parse_decimal_to_scaled(lim_txt, sc_val)
            if parsed_s is None:
                raise ValueError(
                    f'specification {sid}: limit_text {lim_txt!r} does not match exact scaled value '
                    f'{format_scaled_decimal(lim_s, sc_val)} (limit_scaled={lim_s}, scale={sc_val})'
                )
            if parsed_s != lim_s:
                raise ValueError(
                    f'specification {sid}: limit_text_scaled_mismatch: limit_text {lim_txt!r} parses as '
                    f'{parsed_s}/{sc_val} != limit_scaled {lim_s}/{sc_val}'
                )
            if tail_unit and unit_s:
                norm_tail = tail_unit.split()[0].replace('µ', 'u').replace('μ', 'u').lower()
                norm_unit = unit_s.replace('µ', 'u').replace('μ', 'u').lower()
                if norm_tail != norm_unit:
                    raise ValueError(
                        f'specification {sid}: limit_text_unit_mismatch: limit_text unit {tail_unit!r} != unit {unit_s!r}'
                    )
        elif direction == 'range':
            min_s = _safe_int(sp.get('min_scaled', lim_s), f'specifications[{idx}].min_scaled')
            if 'max_scaled' not in sp:
                raise ValueError(f'specification {sid}: range comparator requires max_scaled')
            max_s = _safe_int(sp['max_scaled'], f'specifications[{idx}].max_scaled')
            if min_s > max_s:
                raise ValueError(f'specification {sid}: range min_scaled ({min_s}) > max_scaled ({max_s})')
        elif direction == 'enum':
            vals = sp.get('allowed_values')
            if not isinstance(vals, list) or not vals or len(vals) > 32:
                raise ValueError(f'specification {sid}: enum comparator requires non-empty allowed_values list')

        if 'measurement' in sp:
            ms = sp['measurement']
            if not isinstance(ms, dict):
                raise ValueError(f'specification {sid}.measurement must be an object')
            ms_allowed = {'stimulus', 'measurement_method', 'acceptance', 'aggregation'}
            if 'secondary_methods' in ms:
                ms_allowed.add('secondary_methods')
            fields(ms, ms_allowed, f'specifications[{idx}].measurement')
            for mk in ('stimulus', 'measurement_method', 'acceptance', 'aggregation'):
                _clean_line(ms[mk], f'specifications[{idx}].measurement.{mk}', 240)
            if 'secondary_methods' in ms:
                _string_list(
                    ms['secondary_methods'],
                    f'specifications[{idx}].measurement.secondary_methods',
                    allow_empty=True,
                    max_items=8,
                )

        if 'verification_bindings' in sp:
            vbs = sp['verification_bindings']
            if not isinstance(vbs, list) or len(vbs) > 16:
                raise ValueError(f'specification {sid}.verification_bindings must be a list of at most 16 items')
            for b_idx, vb in enumerate(vbs, 1):
                if not isinstance(vb, dict):
                    raise ValueError(f'specification {sid}.verification_bindings[{b_idx}] must be an object')
                vb_allowed = {k for k in ('contract_path', 'feasibility_bound_id', 'work', 'check', 'corner') if k in vb}
                if not vb_allowed:
                    raise ValueError(f'specification {sid}.verification_bindings[{b_idx}] cannot be empty')
                fields(vb, vb_allowed, f'specifications[{idx}].verification_bindings[{b_idx}]')
                for vk in vb_allowed:
                    _clean_line(vb[vk], f'specifications[{idx}].verification_bindings[{b_idx}].{vk}', 120)

        if sp['tier'] == 'hard' and direction in ('min', 'max', 'eq', 'range'):
            mkey = (blk.lower(), prm.lower())
            bounds_by_metric.setdefault(mkey, []).append(sp)

    # Reject contradictory Hard Spec bounds on the same (block, parameter), e.g., min 8 > max 4.
    for (m_blk, m_prm), group in sorted(bounds_by_metric.items()):
        if len(group) < 2:
            continue
        low_bound: tuple[int, int] | None = None
        high_bound: tuple[int, int] | None = None
        for sp in group:
            d = sp['direction']
            sc_v = int(sp['scale'])
            if d == 'min':
                cand_lo = (int(sp['limit_scaled']), sc_v)
                if low_bound is None or cand_lo[0] * low_bound[1] > low_bound[0] * cand_lo[1]:
                    low_bound = cand_lo
            elif d == 'max':
                cand_hi = (int(sp['limit_scaled']), sc_v)
                if high_bound is None or cand_hi[0] * high_bound[1] < high_bound[0] * cand_hi[1]:
                    high_bound = cand_hi
            elif d == 'eq':
                cand = (int(sp['limit_scaled']), sc_v)
                if low_bound is None or cand[0] * low_bound[1] > low_bound[0] * cand[1]:
                    low_bound = cand
                if high_bound is None or cand[0] * high_bound[1] < high_bound[0] * cand[1]:
                    high_bound = cand
            elif d == 'range':
                cand_lo = (int(sp.get('min_scaled', sp['limit_scaled'])), sc_v)
                cand_hi = (int(sp['max_scaled']), sc_v)
                if low_bound is None or cand_lo[0] * low_bound[1] > low_bound[0] * cand_lo[1]:
                    low_bound = cand_lo
                if high_bound is None or cand_hi[0] * high_bound[1] < high_bound[0] * cand_hi[1]:
                    high_bound = cand_hi
        if low_bound is not None and high_bound is not None:
            if low_bound[0] * high_bound[1] > high_bound[0] * low_bound[1]:
                raise ValueError(
                    f'contradictory_spec_bounds for ({m_blk}, {m_prm}): lower bound '
                    f'{format_scaled_decimal(*low_bound)} exceeds upper bound {format_scaled_decimal(*high_bound)}'
                )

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
    if isinstance(sc, dict):
        for sc_opt in ('billing_mode', 'max_tokens'):
            if sc_opt in sc:
                sc_allowed.add(sc_opt)
    fields(sc, sc_allowed, 'intent_spec.spend_cap')
    _safe_int(sc['hard_cap_usd_cents'], 'spend_cap.hard_cap_usd_cents', 0, 100_000_000)
    _safe_int(sc['max_cpu_minutes'], 'spend_cap.max_cpu_minutes', 0, 1_000_000)
    if 'max_tokens' in sc:
        _safe_int(sc['max_tokens'], 'spend_cap.max_tokens', 1, 10**12)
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


_SUPPLY_VOLT_RE = re.compile(
    r'(?:vdd|vapwr|vdpwr|supply|rail|電源|供給)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(mv|v)\b',
    re.IGNORECASE,
)
_DUAL_RAIL_HINT_RE = re.compile(r'\b(dual[- ]?rail|dual[- ]?supply|level[- ]?shift|multi[- ]?rail|split[- ]?rail|and\s+1\.8\s*v|1\.8\s*v\s*/\s*3\.3\s*v|3\.3\s*v\s*/\s*1\.8\s*v)\b', re.IGNORECASE)
_ANALOG_PIN_REQ_RE = re.compile(r'\b(\d+)\s*(?:analog|ua)\s*(?:pins?|pads?)\b', re.IGNORECASE)
_DYNAMIC_SPECTRAL_RE = re.compile(r'\b(enob|sinad|sndr|sfdr|thd)\b', re.IGNORECASE)
_STATIC_LIN_RE = re.compile(r'\b(dnl|inl)\b', re.IGNORECASE)
_FFT_CUE_RE = re.compile(r'\b(fft|coherent|sine|tone|spectral|dft|sinad|window|fs\s*=)\b', re.IGNORECASE)
_LIN_CUE_RE = re.compile(r'\b(histogram|ramp|static|transition|endpoint|best[- ]?fit|code\s+sweep|sweep)\b', re.IGNORECASE)


def _extract_supply_mvs(text_val: str) -> set[int]:
    """Extract exact integer millivolt supply values from prose without floating-point math."""
    found: set[int] = set()
    for m in _SUPPLY_VOLT_RE.finditer(text_val):
        num_s = m.group(1)
        unit = m.group(2).lower()
        # Ignore tiny signal amplitudes like 10 mV or 0.3 V (not nominal supply rails)
        if unit == 'mv':
            mv_s, _ = parse_decimal_to_scaled(num_s, 1)
            if mv_s is not None and 800 <= mv_s <= 12_000:
                found.add(mv_s)
        else:
            mv_s, _ = parse_decimal_to_scaled(num_s, 1000)
            if mv_s is not None and 800 <= mv_s <= 12_000:
                found.add(mv_s)
    return found


def detect_intent_contradictions(intent_spec: dict[str, Any]) -> list[dict[str, str]]:
    """Detect PDK/shuttle exclusions, supply voltage conflicts, and pin limit contradictions across dimensions."""
    contradictions: list[dict[str, str]] = []
    plat = intent_spec.get('platform')
    dims = intent_spec.get('dimensions') or {}
    th = intent_spec.get('tradeoff_hierarchy') or {}

    pwr_summary = str((dims.get('power_clock_interface') or {}).get('summary') or '')
    non_neg_txt = ' ; '.join(str(x) for x in (th.get('non_negotiable') or []))

    if isinstance(plat, dict):
        pdk_id = str(plat.get('pdk_id') or '').strip().lower()
        excl_pdks = {str(x).strip().lower() for x in (plat.get('excluded_pdk_ids') or []) if str(x).strip()}
        if pdk_id and pdk_id in excl_pdks:
            contradictions.append({
                'code': 'platform_pdk_excluded',
                'dimension': 'process_shuttle_boundary',
                'field': 'platform.pdk_id',
                'summary': f'選択された PDK ({plat["pdk_id"]}) は除外対象 PDK ({", ".join(plat.get("excluded_pdk_ids") or [])}) と矛盾しています。',
                'question': f'選択された PDK ({plat["pdk_id"]}) が除外対象リストと一致しています。別の PDK / シャトルへ変更するか、除外条件を修正してください。',
            })
        shuttle_id = str(plat.get('shuttle_id') or '').strip().lower()
        excl_shuttles = {str(x).strip().lower() for x in (plat.get('excluded_shuttle_ids') or []) if str(x).strip()}
        if shuttle_id and shuttle_id in excl_shuttles:
            contradictions.append({
                'code': 'platform_shuttle_excluded',
                'dimension': 'process_shuttle_boundary',
                'field': 'platform.shuttle_id',
                'summary': f'選択されたシャトル ({plat["shuttle_id"]}) は除外対象シャトルと矛盾しています。',
                'question': f'選択されたシャトル ({plat["shuttle_id"]}) が除外対象です。別のシャトルを選択してください。',
            })

        supply_mv = plat.get('supply_mv')
        if type(supply_mv) is int:
            dual_hint = bool(_DUAL_RAIL_HINT_RE.search(pwr_summary) or _DUAL_RAIL_HINT_RE.search(non_neg_txt))
            mentioned_mvs = _extract_supply_mvs(pwr_summary) | _extract_supply_mvs(non_neg_txt)
            # Flag clear nominal supply mismatch (e.g. 3300 mV platform vs 5000 mV requirement) unless dual-rail.
            conflicting = sorted(mv for mv in mentioned_mvs if abs(mv - supply_mv) >= 500)
            if conflicting and not dual_hint:
                c_txt = ', '.join(f'{format_scaled_decimal(mv, 1000)} V' for mv in conflicting)
                p_txt = f'{format_scaled_decimal(supply_mv, 1000)} V'
                contradictions.append({
                    'code': 'supply_voltage_contradiction',
                    'dimension': 'power_clock_interface',
                    'field': 'platform.supply_mv',
                    'summary': f'プラットフォーム電源電圧 ({p_txt}) と電源/必須制約の記述 ({c_txt}) が矛盾しています。',
                    'question': f'プラットフォーム電源 ({p_txt}) と制約記述 ({c_txt}) のどちらが正式な供給電圧ですか？',
                })

        pin_max = plat.get('analog_pins_max')
        if type(pin_max) is int:
            for pm in _ANALOG_PIN_REQ_RE.finditer(f'{pwr_summary} {non_neg_txt}'):
                req_pins = int(pm.group(1))
                if req_pins > pin_max:
                    contradictions.append({
                        'code': 'analog_pin_limit_exceeded',
                        'dimension': 'power_clock_interface',
                        'field': 'platform.analog_pins_max',
                        'summary': f'要求アナログピン数 ({req_pins}) がシャトル上限 ({pin_max}) を超過しています。',
                        'question': f'要求アナログピン数 ({req_pins}) が上限 ({pin_max}) を超えています。ピン数を削減するかシャトル枠を変更してください。',
                    })
                    break

    # Even without platform.supply_mv, detect explicit 3.3V vs 5V contradiction between power summary and non_negotiable.
    if not any(c['code'] == 'supply_voltage_contradiction' for c in contradictions):
        pwr_mvs = _extract_supply_mvs(pwr_summary)
        nn_mvs = _extract_supply_mvs(non_neg_txt)
        dual_hint = bool(_DUAL_RAIL_HINT_RE.search(pwr_summary) or _DUAL_RAIL_HINT_RE.search(non_neg_txt))
        if pwr_mvs and nn_mvs and not dual_hint:
            # Disjoint high-voltage rails with >= 500 mV gap (e.g., {3300} vs {5000})
            if pwr_mvs.isdisjoint(nn_mvs) and min(abs(a - b) for a in pwr_mvs for b in nn_mvs) >= 500:
                a_txt = ', '.join(f'{format_scaled_decimal(mv, 1000)} V' for mv in sorted(pwr_mvs))
                b_txt = ', '.join(f'{format_scaled_decimal(mv, 1000)} V' for mv in sorted(nn_mvs))
                contradictions.append({
                    'code': 'supply_voltage_contradiction',
                    'dimension': 'power_clock_interface',
                    'field': 'dimensions.power_clock_interface.summary',
                    'summary': f'電源ドメイン記述 ({a_txt}) と non_negotiable 制約 ({b_txt}) の供給電圧が矛盾しています。',
                    'question': f'電源ドメイン記述 ({a_txt}) と non_negotiable 制約 ({b_txt}) の電圧矛盾を解消してください。',
                })

    return contradictions


def check_spec_measurement_completeness(intent_spec: dict[str, Any]) -> list[dict[str, str]]:
    """Require structured stimulus/method/acceptance/aggregation on dynamic/static converter Hard Specs."""
    issues: list[dict[str, str]] = []
    for sp in intent_spec.get('specifications') or []:
        if sp.get('tier') != 'hard':
            continue
        sid = str(sp['id'])
        param = str(sp['parameter'])
        unit = str(sp.get('unit') or '')
        hay = f'{param} {unit}'
        ms = sp.get('measurement')
        if _DYNAMIC_SPECTRAL_RE.search(hay):
            ms_text = (
                f'{ms.get("stimulus", "")} {ms.get("measurement_method", "")}'
                if isinstance(ms, dict)
                else ''
            )
            if not isinstance(ms, dict) or not _FFT_CUE_RE.search(ms_text):
                issues.append({
                    'spec_id': sid,
                    'dimension': 'pvt_mc_verification_scope',
                    'field': f'specifications.{sid}.measurement',
                    'code': f'missing_measurement_definition:{sid}',
                    'question': (
                        f'Hard Spec {sid} ({param}) には刺激と FFT/スペクトル測定定義（fs, N点, コヒーレント周期, 窓関数, 合格集計）が必須です。'
                        'measurement フィールドを定義してください。'
                    ),
                })
        elif _STATIC_LIN_RE.search(hay):
            ms_text = (
                f'{ms.get("stimulus", "")} {ms.get("measurement_method", "")}'
                if isinstance(ms, dict)
                else ''
            )
            if not isinstance(ms, dict) or not _LIN_CUE_RE.search(ms_text):
                issues.append({
                    'spec_id': sid,
                    'dimension': 'pvt_mc_verification_scope',
                    'field': f'specifications.{sid}.measurement',
                    'code': f'missing_measurement_definition:{sid}',
                    'question': (
                        f'Hard Spec {sid} ({param}) には静的コード遷移またはヒストグラム測定定義（刺激, 測定法, 合格集計）が必須です。'
                        'measurement フィールドを定義してください。'
                    ),
                })
    return issues


def evaluate_interview_ambiguity(
    intent_spec: dict[str, Any],
    *,
    max_ambiguity_permille: int | None = None,
    min_dimension_clarity_permille: int | None = None,
    allow_skipped: bool = False,
) -> dict[str, Any]:
    """Deterministically score Stage-1 specification ambiguity across 6 Mixed-Signal IC dimensions."""
    intent_sha = validate_intent_spec(intent_spec)
    if intent_spec.get('interview_skipped') is True and not allow_skipped:
        raise ValueError(
            'external intent_spec cannot set interview_skipped=true; '
            'run prism-interview or pass explicit --skip-interview / skip_interview: true'
        )
    policy = resolve_interview_policy(
        intent_spec,
        cli_max_ambiguity_permille=max_ambiguity_permille,
        cli_min_dimension_clarity_permille=min_dimension_clarity_permille,
        allow_skipped=allow_skipped,
    )
    max_amb = policy['max_ambiguity_permille']
    min_clar = policy['min_dimension_clarity_permille']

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

    contradictions = detect_intent_contradictions(intent_spec)
    measurement_issues = (
        []
        if (allow_skipped and intent_spec.get('interview_skipped') is True)
        else check_spec_measurement_completeness(intent_spec)
    )
    contradiction_by_dim: dict[str, list[dict[str, str]]] = {}
    for c in contradictions:
        missing_requirements.append(f'contradiction:{c["code"]}')
        contradiction_by_dim.setdefault(c['dimension'], []).append(c)
    meas_by_dim: dict[str, list[dict[str, str]]] = {}
    for mi in measurement_issues:
        missing_requirements.append(mi['code'])
        meas_by_dim.setdefault(mi['dimension'], []).append(mi)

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
    candidates: list[tuple[int, int, int, str, dict[str, Any]]] = []
    blocking_dimensions: list[str] = []
    total_blocking_questions = 0
    non_blocking_open_questions: list[dict[str, Any]] = []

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
        norm_qs = [_normalize_open_question(q, dim_key, i) for i, q in enumerate(entry['open_questions'], 1)]
        blocking_qs = [q for q in norm_qs if q['kind'] == 'blocking']
        non_blocking_qs = [q for q in norm_qs if q['kind'] != 'blocking']
        for nb in non_blocking_qs:
            non_blocking_open_questions.append({'dimension': dim_key, **nb})
        total_blocking_questions += len(blocking_qs)
        clamp_reasons: list[str] = []

        dim_contradictions = contradiction_by_dim.get(dim_key, [])
        dim_meas_issues = meas_by_dim.get(dim_key, [])

        effective_clarity = raw_clarity
        if not summary:
            effective_clarity = min(effective_clarity, min_clar - 100)
            clamp_reasons.append('empty_summary')
        if blocking_qs:
            effective_clarity = min(effective_clarity, min_clar - 1)
            clamp_reasons.append('unanswered_open_questions')
            clamp_reasons.append('blocking_open_questions')
        if dim_contradictions:
            effective_clarity = min(effective_clarity, min_clar - 100)
            clamp_reasons.append('contradiction_detected')
        if dim_meas_issues:
            effective_clarity = min(effective_clarity, min_clar - 50)
            clamp_reasons.append('missing_measurement_definition')
        if dim_key in structural_penalties:
            effective_clarity = min(effective_clarity, 200)
            clamp_reasons.append('missing_structural_requirement')
        elif not (allow_skipped and intent_spec.get('interview_skipped') is True):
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
        first_bq = blocking_qs[0] if blocking_qs else None
        agent_q = first_bq['question'] if first_bq else ''

        # Determine the single highest-priority question & explicit rationale for this dimension.
        if dim_contradictions:
            c0 = dim_contradictions[0]
            q_text = c0['question']
            q_id = f'Q-CONTR-{c0["code"][:16].upper()}'
            q_field = c0['field']
            q_kind = 'blocking'
            q_deps = list(DIMENSION_DEPENDS_ON.get(dim_key, ()))
            reason = f'矛盾検出 ({c0["code"]}): 下流仕様を確定する前に解消が必須です。'
        elif dim_meas_issues:
            m0 = dim_meas_issues[0]
            q_text = m0['question']
            q_id = f'Q-MEAS-{m0["spec_id"][:16].upper()}'
            q_field = m0['field']
            q_kind = 'blocking'
            q_deps = list(DIMENSION_DEPENDS_ON.get(dim_key, ()))
            reason = f'測定定義不足 ({m0["code"]}): 刺激・測定法・合格集計が無いと検証不能です。'
        elif struct_reason and agent_q and struct_reason != agent_q:
            q_text = f'{agent_q} 【構造不足: {struct_reason}】'
            q_id = first_bq['id'] if first_bq else f'Q-{dim_key[:6].upper()}-00'
            q_field = first_bq['field'] if first_bq else dim_key
            q_kind = 'blocking'
            q_deps = first_bq['depends_on'] if first_bq else list(DIMENSION_DEPENDS_ON.get(dim_key, ()))
            reason = f'必須構造の欠落および未回答の blocking 質問（依存階層 Tier {DIMENSION_DEPENDENCY_TIER[dim_key]}）。'
        elif agent_q and first_bq is not None:
            q_text = agent_q
            q_id = first_bq['id']
            q_field = first_bq['field']
            q_kind = first_bq['kind']
            q_deps = first_bq['depends_on']
            reason = f'未回答の blocking 質問（依存階層 Tier {DIMENSION_DEPENDENCY_TIER[dim_key]}: {DIMENSION_LABELS[dim_key]}）。'
        elif struct_reason:
            q_text = struct_reason
            q_id = f'Q-STRUCT-{dim_key[:6].upper()}'
            q_field = dim_key
            q_kind = 'blocking'
            q_deps = list(DIMENSION_DEPENDS_ON.get(dim_key, ()))
            reason = f'必須構造が未定義（依存階層 Tier {DIMENSION_DEPENDENCY_TIER[dim_key]}）。'
        else:
            q_text = f'{DIMENSION_LABELS[dim_key]} の未確定条件を明確化してください。'
            q_id = f'Q-CLAR-{dim_key[:6].upper()}'
            q_field = dim_key
            q_kind = 'blocking'
            q_deps = list(DIMENSION_DEPENDS_ON.get(dim_key, ()))
            reason = f'明確度 {_fmt_permille_pct(effective_clarity)} が下限 {_fmt_permille_pct(min_clar)} 未満（依存階層 Tier {DIMENSION_DEPENDENCY_TIER[dim_key]}）。'

        dim_blocked = (
            (effective_clarity < min_clar)
            or bool(blocking_qs)
            or (dim_key in structural_penalties)
            or bool(dim_contradictions)
            or bool(dim_meas_issues)
        )
        if dim_blocked:
            blocking_dimensions.append(dim_key)
            deficit_score = weight * (1000 - effective_clarity)
            tier = DIMENSION_DEPENDENCY_TIER[dim_key]
            q_payload: dict[str, Any] = {
                'dimension': dim_key,
                'label': DIMENSION_LABELS[dim_key],
                'weight_permille': weight,
                'clarity_permille': effective_clarity,
                'question': q_text,
                'question_id': q_id,
                'field': q_field,
                'kind': q_kind,
                'depends_on': q_deps,
                'dependency_tier': tier,
                'reason': reason,
                **({'agent_question': agent_q} if agent_q else {}),
                **({'structural_reason': struct_reason} if struct_reason else {}),
            }
            candidates.append((tier, -deficit_score, -weight, dim_key, q_payload))

        dimension_scores[dim_key] = {
            'label': DIMENSION_LABELS[dim_key],
            'dependency_tier': DIMENSION_DEPENDENCY_TIER[dim_key],
            'depends_on': list(DIMENSION_DEPENDS_ON.get(dim_key, ())),
            'weight_permille': weight,
            'raw_clarity_permille': raw_clarity,
            'effective_clarity_permille': effective_clarity,
            'passing': not dim_blocked,
            'open_question_count': len(blocking_qs),
            'non_blocking_question_count': len(non_blocking_qs),
            'open_questions': [q['question'] for q in blocking_qs],
            'open_questions_structured': norm_qs,
            'clamp_reasons': clamp_reasons,
            **({'evidence_basis': evidence_basis} if evidence_basis else {}),
        }

    if total_blocking_questions > 0:
        missing_requirements.append(f'unanswered_open_questions:{total_blocking_questions}')

    weighted_clarity = weighted_sum // 1000
    ambiguity = 1000 - weighted_clarity
    ready = (
        (ambiguity <= max_amb)
        and (not blocking_dimensions)
        and (not missing_requirements)
        and (total_blocking_questions == 0)
    )

    next_question = None
    if not ready:
        if not candidates:
            for dim_key, weight in DIMENSION_WEIGHTS.items():
                eff = dimension_scores[dim_key]['effective_clarity_permille']
                if eff < 1000:
                    tier = DIMENSION_DEPENDENCY_TIER[dim_key]
                    q_payload = {
                        'dimension': dim_key,
                        'label': DIMENSION_LABELS[dim_key],
                        'weight_permille': weight,
                        'clarity_permille': eff,
                        'question': f'{DIMENSION_LABELS[dim_key]} の詳細条件を補足してください。',
                        'question_id': f'Q-AMB-{dim_key[:6].upper()}',
                        'field': dim_key,
                        'kind': 'blocking',
                        'depends_on': list(DIMENSION_DEPENDS_ON.get(dim_key, ())),
                        'dependency_tier': tier,
                        'reason': f'全体曖昧度 {_fmt_permille_pct(ambiguity)} が上限 {_fmt_permille_pct(max_amb)} を超過しています。',
                    }
                    candidates.append((tier, -(weight * (1000 - eff)), -weight, dim_key, q_payload))
        # Topological dependency DAG order first, then highest deficit * weight!
        candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        if candidates:
            next_question = candidates[0][4]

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
        'interview_policy': policy,
        'interview_policy_sha256': policy['policy_sha256'],
        'total_open_questions': total_blocking_questions,
        'non_blocking_open_questions': non_blocking_open_questions,
        'contradictions': contradictions,
        'measurement_issues': measurement_issues,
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
    spend_cap_doc: dict[str, Any] = {
        'hard_cap_usd_cents': int(cb['hard_cap_usd_cents']),
        'max_cpu_minutes': int(cb['max_cpu_minutes']),
    }
    if 'billing_mode' in cb:
        spend_cap_doc['billing_mode'] = str(cb['billing_mode'])
    if 'max_tokens' in cb and type(cb['max_tokens']) is int and cb['max_tokens'] > 0:
        spend_cap_doc['max_tokens'] = int(cb['max_tokens'])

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
        'spend_cap': spend_cap_doc,
    }
    validate_intent_spec(doc)
    return doc
