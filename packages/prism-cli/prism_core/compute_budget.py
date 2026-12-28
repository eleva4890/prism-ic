"""Pure integer compute-budget policy shared by exploration and HG2 signoff (C05 / P1-05).

Strict invariants:
- Pure functional core (zero I/O, zero floating-point arithmetic, chip/PDK-agnostic).
- Every quantity, cap, spent value, and percentage must be an exact ``int`` (``bool`` and ``float`` rejected).
- Fail-closed on missing policies, unverified usage accounting, negative values, or invalid caps.
- Exact integer percentage comparisons: ``spent * 100 > cap * stop_pct`` and
  ``spent_cpu_ms * 100 > max_cpu_minutes * 60_000 * stop_pct``.
"""
from typing import Any

from .canonical import digest, fields, hex_digest

ACCOUNTING_SCHEMA = 'prism.compute-budget-accounting/v1'
STATUS_SCHEMA = 'prism.compute-budget-status/v1'
BILLING_MODES = ('metered', 'subscription', 'included')
MS_PER_MINUTE = 60_000


def require_nonneg_int(value: Any, label: str) -> int:
    """Require an exact non-negative integer (reject bool, float, None, negative)."""
    if type(value) is not int or value < 0:
        raise ValueError(f'expected nonnegative int for {label}')
    return value


def require_pos_int(value: Any, label: str) -> int:
    """Require an exact positive integer (reject bool, float, None, zero, negative)."""
    if type(value) is not int or value <= 0:
        raise ValueError(f'expected positive int for {label}')
    return value


def cpu_ms_to_minutes_ceil(spent_cpu_ms: int) -> int:
    """Convert non-negative integer milliseconds to ceiling integer minutes."""
    ms = require_nonneg_int(spent_cpu_ms, 'spent_cpu_ms')
    return (ms + MS_PER_MINUTE - 1) // MS_PER_MINUTE


def _require_pct_bounds(warn_pct: Any, stop_pct: Any) -> tuple[int, int]:
    if type(warn_pct) is not int or not (10 <= warn_pct <= 99):
        raise ValueError('expected integer in [10, 99] for compute_budget.warn_pct')
    if type(stop_pct) is not int or not (50 <= stop_pct <= 100):
        raise ValueError('expected integer in [50, 100] for compute_budget.stop_pct')
    if warn_pct >= stop_pct:
        raise ValueError('compute_budget.warn_pct must be less than stop_pct')
    return warn_pct, stop_pct


def extract_plan_budget_policy(
    plan: dict[str, Any],
    *,
    work_id: str | None = None,
    max_attempts: int | None = None,
) -> dict[str, Any]:
    """Extract and validate frozen compute_budget policy from a development plan."""
    if not isinstance(plan, dict) or not isinstance(plan.get('compute_budget'), dict):
        raise ValueError('frozen plan missing compute_budget policy')
    cb = plan['compute_budget']
    billing_mode = cb.get('billing_mode', 'metered')
    if not isinstance(billing_mode, str) or billing_mode not in BILLING_MODES:
        raise ValueError('compute_budget.billing_mode must be metered, subscription, or included')

    if billing_mode in ('subscription', 'included'):
        hard_cap_usd = require_nonneg_int(cb.get('hard_cap_usd_cents'), 'compute_budget.hard_cap_usd_cents')
    else:
        hard_cap_usd = require_pos_int(cb.get('hard_cap_usd_cents'), 'compute_budget.hard_cap_usd_cents')

    max_cpu = require_pos_int(cb.get('max_cpu_minutes'), 'compute_budget.max_cpu_minutes')
    max_tokens = require_pos_int(cb.get('max_tokens'), 'compute_budget.max_tokens')
    warn_pct, stop_pct = _require_pct_bounds(cb.get('warn_pct'), cb.get('stop_pct'))

    if max_attempts is not None:
        eff_max_attempts = require_pos_int(max_attempts, 'compute_budget.max_attempts')
    else:
        tasks = plan.get('subagent_tasks')
        if not isinstance(tasks, dict) or not tasks:
            raise ValueError('frozen plan missing subagent_tasks for max_attempts')
        if work_id is not None:
            if work_id not in tasks or not isinstance(tasks[work_id], dict):
                raise ValueError(f'unknown work_id for compute budget: {work_id}')
            eff_max_attempts = require_pos_int(tasks[work_id].get('max_attempts'), f'subagent_tasks.{work_id}.max_attempts')
        else:
            total = 0
            for wid, t in sorted(tasks.items()):
                if not isinstance(t, dict):
                    raise ValueError(f'invalid subagent_tasks.{wid}')
                total += require_pos_int(t.get('max_attempts'), f'subagent_tasks.{wid}.max_attempts')
            eff_max_attempts = require_pos_int(total, 'compute_budget.max_attempts')

    pre_hg1_raw = cb.get('pre_hg1_max_cpu_minutes')
    pre_hg1_max_cpu = (
        require_pos_int(pre_hg1_raw, 'compute_budget.pre_hg1_max_cpu_minutes')
        if pre_hg1_raw is not None
        else max(15, max_cpu // 10)
    )

    return {
        'billing_mode': billing_mode,
        'hard_cap_usd_cents': hard_cap_usd,
        'max_cpu_minutes': max_cpu,
        'pre_hg1_max_cpu_minutes': pre_hg1_max_cpu,
        'max_tokens': max_tokens,
        'max_attempts': eff_max_attempts,
        'warn_pct': warn_pct,
        'stop_pct': stop_pct,
    }


def evaluate_pre_hg1_budget(
    policy: dict[str, Any],
    *,
    spent_pre_hg1_cpu_ms: int,
) -> dict[str, Any]:
    """Evaluate dedicated Pre-HG1 compute cap independently of post-HG1 exploration budget (H-1)."""
    cap_min = require_pos_int(
        policy.get('pre_hg1_max_cpu_minutes', max(15, require_pos_int(policy.get('max_cpu_minutes'), 'max_cpu_minutes') // 10)),
        'pre_hg1_max_cpu_minutes',
    )
    spent_ms = require_nonneg_int(spent_pre_hg1_cpu_ms, 'spent_pre_hg1_cpu_ms')
    spent_min = cpu_ms_to_minutes_ceil(spent_ms)
    cap_ms = cap_min * MS_PER_MINUTE
    reached = spent_ms >= cap_ms
    warn = (not reached) and (spent_ms * 100 >= cap_ms * 70)
    status = 'BUDGET_REACHED' if reached else ('WARN' if warn else 'OK')
    return {
        'schema': 'prism.pre-hg1-budget-status/v1',
        'status': status,
        'budget_reached': reached,
        'pre_hg1_max_cpu_minutes': cap_min,
        'spent_cpu_ms': spent_ms,
        'spent_cpu_minutes': spent_min,
        'remaining_cpu_minutes': max(0, cap_min - spent_min),
        'exploration_untouched': True,
        'owner_options': ['proceed_with_known_gaps', 'raise_pre_hg1_cap', 'abort'],
    }


def estimate_pre_hg1_budget(
    usage: dict[str, Any], costs_ms: dict[str, int | None], spot: str,
) -> dict[str, Any]:
    """Forecast only the planned calls. Unknown durations are never reported as zero."""
    remaining = usage['pre_hg1_max_cpu_minutes'] * MS_PER_MINUTE - usage['spent_cpu_ms']
    known = sum(require_nonneg_int(ms, key) for key, ms in costs_ms.items() if ms is not None)
    missing = [key for key, ms in costs_ms.items() if ms is None]
    return {
        'spot_checked_work': spot or None, 'costs_ms': costs_ms, 'unknown': missing,
        'estimated_cpu_ms': None if missing else known,
        'estimated_cpu_minutes': None if missing else cpu_ms_to_minutes_ceil(known),
        'known_cpu_ms': known, 'remaining_cpu_ms': max(0, remaining),
        # The existing Pre-HG1 limit stops at equality, including at the end of a pass.
        'insufficient': known >= remaining,
    }


def evaluate_compute_budget(
    policy: dict[str, Any],
    *,
    spent_cpu_ms: int | None = None,
    spent_cpu_minutes: int | None = None,
    spent_usd_cents: int = 0,
    attempts_used: int = 0,
    spent_tokens: int | None = None,
    usage_verified: bool = True,
    enforce_stop_pct: bool = True,
    pre_hg1: bool = False,
    label_prefix: str = 'budget',
) -> dict[str, Any]:
    """Evaluate all four compute budget axes using exact integer arithmetic only.

    Boundary rules (C05 B-1):
    - ``spent == cap`` (or ``spent * 100 == cap * stop_pct``): allowed (``OK`` or ``WARN``, ``hard_stop=False``).
    - ``spent == cap + 1`` (or ``spent * 100 > cap * stop_pct``): exceeded (``STOP``, ``hard_stop=True``).
    - ``usage_verified is False``: fail-closed (``UNVERIFIED``, ``hard_stop=True``).
    - Negative, float, bool, missing policy, or non-positive mandatory cap: ``ValueError``.
    """
    if not isinstance(policy, dict):
        raise ValueError('compute budget policy must be a mapping')
    if type(usage_verified) is not bool:
        raise ValueError(f'expected bool for {label_prefix}.usage_verified')

    if 'billing_mode' in policy:
        billing_mode_raw = policy['billing_mode']
        if not isinstance(billing_mode_raw, str) or billing_mode_raw not in BILLING_MODES:
            raise ValueError('compute_budget.billing_mode must be metered, subscription, or included')
        billing_mode = billing_mode_raw
        allow_zero_usd = billing_mode in ('subscription', 'included')
    else:
        billing_mode = 'metered'
        allow_zero_usd = True  # HG2 layer0.budget_accounting omits billing_mode even for subscription plans

    if allow_zero_usd:
        hard_cap_usd = require_nonneg_int(policy.get('hard_cap_usd_cents'), f'{label_prefix}.hard_cap_usd_cents')
    else:
        hard_cap_usd = require_pos_int(policy.get('hard_cap_usd_cents'), f'{label_prefix}.hard_cap_usd_cents')

    max_cpu_minutes = require_pos_int(policy.get('max_cpu_minutes'), f'{label_prefix}.max_cpu_minutes')
    max_attempts = require_pos_int(policy.get('max_attempts'), f'{label_prefix}.max_attempts')

    max_tokens: int | None = None
    if 'max_tokens' in policy:
        max_tokens = require_pos_int(policy['max_tokens'], f'{label_prefix}.max_tokens')

    warn_raw = policy.get('warn_pct', 80)
    stop_raw = policy.get('stop_pct', 100)
    warn_pct, stop_pct = _require_pct_bounds(warn_raw, stop_raw)
    eff_stop_pct = stop_pct if enforce_stop_pct else 100

    usd_used = require_nonneg_int(spent_usd_cents, f'{label_prefix}.spent_usd_cents')
    att_used = require_nonneg_int(attempts_used, f'{label_prefix}.attempts_used')

    if spent_cpu_ms is not None and spent_cpu_minutes is not None:
        cpu_ms_used = require_nonneg_int(spent_cpu_ms, f'{label_prefix}.spent_cpu_ms')
        cpu_min_used = require_nonneg_int(spent_cpu_minutes, f'{label_prefix}.spent_cpu_minutes')
        use_ms_precision = True
    elif spent_cpu_ms is not None:
        cpu_ms_used = require_nonneg_int(spent_cpu_ms, f'{label_prefix}.spent_cpu_ms')
        cpu_min_used = cpu_ms_to_minutes_ceil(cpu_ms_used)
        use_ms_precision = True
    elif spent_cpu_minutes is not None:
        cpu_min_used = require_nonneg_int(spent_cpu_minutes, f'{label_prefix}.spent_cpu_minutes')
        cpu_ms_used = cpu_min_used * MS_PER_MINUTE
        use_ms_precision = False
    else:
        raise ValueError(f'expected nonnegative int for {label_prefix}.spent_cpu_minutes')

    tok_used: int | None = None
    if spent_tokens is not None:
        tok_used = require_nonneg_int(spent_tokens, f'{label_prefix}.spent_tokens')

    violations: list[str] = []
    warnings: list[str] = []

    if not usage_verified:
        violations.append('compute_budget_unverified: required usage accounting missing')

    # 1. CPU axis (exact integer comparison in ms or minutes)
    max_cpu_ms = max_cpu_minutes * MS_PER_MINUTE
    if pre_hg1:
        pre = evaluate_pre_hg1_budget(policy, spent_pre_hg1_cpu_ms=cpu_ms_used)
        max_cpu_minutes = pre['pre_hg1_max_cpu_minutes']
        max_cpu_ms = max_cpu_minutes * MS_PER_MINUTE
        if pre['budget_reached']:
            violations.append('compute_budget_exceeded:pre_hg1_cpu_minutes')
        elif pre['status'] == 'WARN':
            warnings.append('compute_budget_warning:pre_hg1_cpu_minutes')
    elif use_ms_precision:
        if cpu_ms_used * 100 > max_cpu_ms * eff_stop_pct:
            if eff_stop_pct == 100:
                violations.append(f'compute_budget_exceeded:cpu_minutes ({cpu_min_used} > {max_cpu_minutes})')
            else:
                violations.append(
                    f'compute_budget_exceeded:cpu_minutes ({cpu_ms_used}ms > {max_cpu_minutes}m * {eff_stop_pct}%)'
                )
        elif cpu_ms_used * 100 >= max_cpu_ms * warn_pct:
            warnings.append(f'compute_budget_warning:cpu_minutes ({cpu_ms_used}ms >= {max_cpu_minutes}m * {warn_pct}%)')
    else:
        if cpu_min_used * 100 > max_cpu_minutes * eff_stop_pct:
            if eff_stop_pct == 100:
                violations.append(f'compute_budget_exceeded:cpu_minutes ({cpu_min_used} > {max_cpu_minutes})')
            else:
                violations.append(
                    f'compute_budget_exceeded:cpu_minutes ({cpu_min_used} > {max_cpu_minutes} * {eff_stop_pct}%)'
                )
        elif cpu_min_used * 100 >= max_cpu_minutes * warn_pct:
            warnings.append(f'compute_budget_warning:cpu_minutes ({cpu_min_used} >= {max_cpu_minutes} * {warn_pct}%)')

    # 2. USD cents axis (billing_mode subscription/included may carry hard_cap_usd_cents == 0)
    if usd_used * 100 > hard_cap_usd * eff_stop_pct:
        if eff_stop_pct == 100 or hard_cap_usd == 0:
            violations.append(f'compute_budget_exceeded:usd_cents ({usd_used} > {hard_cap_usd})')
        else:
            violations.append(f'compute_budget_exceeded:usd_cents ({usd_used} > {hard_cap_usd} * {eff_stop_pct}%)')
    elif hard_cap_usd > 0 and usd_used * 100 >= hard_cap_usd * warn_pct:
        warnings.append(f'compute_budget_warning:usd_cents ({usd_used} >= {hard_cap_usd} * {warn_pct}%)')

    # 3. Attempts axis (exact integer comparison attempts_used > max_attempts)
    if att_used > max_attempts:
        violations.append(f'compute_budget_exceeded:attempts ({att_used} > {max_attempts})')
    elif att_used * 100 >= max_attempts * warn_pct:
        warnings.append(f'compute_budget_warning:attempts ({att_used} >= {max_attempts} * {warn_pct}%)')

    # 4. Tokens axis (evaluated whenever both max_tokens and spent_tokens are supplied)
    if max_tokens is not None and tok_used is not None:
        if tok_used * 100 > max_tokens * eff_stop_pct:
            if eff_stop_pct == 100:
                violations.append(f'compute_budget_exceeded:tokens ({tok_used} > {max_tokens})')
            else:
                violations.append(f'compute_budget_exceeded:tokens ({tok_used} > {max_tokens} * {eff_stop_pct}%)')
        elif tok_used * 100 >= max_tokens * warn_pct:
            warnings.append(f'compute_budget_warning:tokens ({tok_used} >= {max_tokens} * {warn_pct}%)')

    if not usage_verified:
        status = 'UNVERIFIED'
        hard_stop = True
    elif violations:
        status = 'STOP'
        hard_stop = True
    elif warnings:
        status = 'WARN'
        hard_stop = False
    else:
        status = 'OK'
        hard_stop = False

    limits: dict[str, int] = {
        'max_cpu_minutes': max_cpu_minutes,
        'max_cpu_ms': max_cpu_ms,
        'hard_cap_usd_cents': hard_cap_usd,
        'max_attempts': max_attempts,
    }
    usage: dict[str, int] = {
        'spent_cpu_ms': cpu_ms_used,
        'spent_cpu_minutes': cpu_min_used,
        'spent_usd_cents': usd_used,
        'attempts_used': att_used,
    }
    if max_tokens is not None:
        limits['max_tokens'] = max_tokens
    if tok_used is not None:
        usage['spent_tokens'] = tok_used

    return {
        'schema': STATUS_SCHEMA,
        'status': status,
        'hard_stop': hard_stop,
        'billing_mode': billing_mode,
        'warn_pct': warn_pct,
        'stop_pct': eff_stop_pct,
        'usage_verified': usage_verified,
        'limits': limits,
        'usage': usage,
        'warnings': warnings,
        'violations': violations,
    }


def evaluate_compute_budget_compliance(budget_accounting: dict[str, Any]) -> list[str]:
    """HG2 Layer-0 compatibility wrapper over ``evaluate_compute_budget`` (100% hard-cap rule)."""
    if not isinstance(budget_accounting, dict):
        raise ValueError('budget_accounting must be a mapping')
    for req_key in (
        'hard_cap_usd_cents',
        'spent_usd_cents',
        'max_cpu_minutes',
        'spent_cpu_minutes',
        'attempts_used',
        'max_attempts',
    ):
        if req_key not in budget_accounting:
            raise ValueError(f'missing required compute budget field: budget.{req_key}')

    # RA-02: Never default missing usage_verified to True, and never drop max_tokens when spent_tokens is missing.
    # Always validate all numeric/optional field types BEFORE returning violations so malformed types raise ValueError.
    leading_violations: list[str] = []
    if 'usage_verified' not in budget_accounting:
        usage_verified = True  # Avoid duplicating unverified text; prepend explicit missing message below.
        leading_violations.append('compute_budget_unverified: budget.usage_verified is missing')
    else:
        usage_verified = budget_accounting['usage_verified']
        if type(usage_verified) is not bool:
            raise ValueError('expected bool for budget.usage_verified')

    policy: dict[str, Any] = {
        'hard_cap_usd_cents': budget_accounting['hard_cap_usd_cents'],
        'max_cpu_minutes': budget_accounting['max_cpu_minutes'],
        'max_attempts': budget_accounting['max_attempts'],
    }
    if 'billing_mode' in budget_accounting:
        policy['billing_mode'] = budget_accounting['billing_mode']
    extra_violations: list[str] = []
    if 'max_tokens' in budget_accounting:
        policy['max_tokens'] = require_pos_int(budget_accounting['max_tokens'], 'budget.max_tokens')
        if 'spent_tokens' not in budget_accounting:
            extra_violations.append('compute_budget_unverified: budget.spent_tokens missing while max_tokens is set')
    spent_tokens_val: int | None = None
    if 'spent_tokens' in budget_accounting:
        spent_tokens_val = require_nonneg_int(budget_accounting['spent_tokens'], 'budget.spent_tokens')

    res = evaluate_compute_budget(
        policy,
        spent_cpu_minutes=budget_accounting['spent_cpu_minutes'],
        spent_usd_cents=budget_accounting['spent_usd_cents'],
        attempts_used=budget_accounting['attempts_used'],
        spent_tokens=spent_tokens_val,
        usage_verified=usage_verified,
        enforce_stop_pct=False,
        label_prefix='budget',
    )
    return [*leading_violations, *list(res['violations']), *extra_violations]


def build_accounting_document(
    *,
    epoch: int,
    spent_cpu_ms: int,
    attempts_used: int,
    attempts_by_work: dict[str, int],
    spent_usd_cents: int = 0,
    spent_tokens: int = 0,
    prior_epochs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a canonical, tamper-evident external compute budget accounting document."""
    ep = require_pos_int(epoch, 'accounting.epoch')
    cpu_ms = require_nonneg_int(spent_cpu_ms, 'accounting.spent_cpu_ms')
    att = require_nonneg_int(attempts_used, 'accounting.attempts_used')
    usd = require_nonneg_int(spent_usd_cents, 'accounting.spent_usd_cents')
    tok = require_nonneg_int(spent_tokens, 'accounting.spent_tokens')
    if not isinstance(attempts_by_work, dict):
        raise ValueError('accounting.attempts_by_work must be a mapping')
    clean_by_work = {
        str(k): require_nonneg_int(v, f'accounting.attempts_by_work.{k}')
        for k, v in sorted(attempts_by_work.items())
    }
    epochs_map: dict[str, dict[str, Any]] = {}
    if isinstance(prior_epochs, dict):
        for ek, ev in sorted(prior_epochs.items()):
            if isinstance(ek, str) and ek.isdigit() and int(ek) >= 1 and isinstance(ev, dict):
                epochs_map[ek] = {
                    'spent_cpu_ms': require_nonneg_int(ev.get('spent_cpu_ms', 0), f'epochs.{ek}.spent_cpu_ms'),
                    'attempts_used': require_nonneg_int(ev.get('attempts_used', 0), f'epochs.{ek}.attempts_used'),
                    'attempts_by_work': {
                        str(wk): require_nonneg_int(wv, f'epochs.{ek}.attempts_by_work.{wk}')
                        for wk, wv in sorted((ev.get('attempts_by_work') or {}).items())
                    },
                    'spent_usd_cents': require_nonneg_int(ev.get('spent_usd_cents', 0), f'epochs.{ek}.spent_usd_cents'),
                    'spent_tokens': require_nonneg_int(ev.get('spent_tokens', 0), f'epochs.{ek}.spent_tokens'),
                }
    epochs_map[str(ep)] = {
        'spent_cpu_ms': cpu_ms,
        'attempts_used': att,
        'attempts_by_work': clean_by_work,
        'spent_usd_cents': usd,
        'spent_tokens': tok,
    }
    body: dict[str, Any] = {
        'schema': ACCOUNTING_SCHEMA,
        'epoch': ep,
        'spent_cpu_ms': cpu_ms,
        'spent_cpu_minutes': cpu_ms_to_minutes_ceil(cpu_ms),
        'attempts_used': att,
        'attempts_by_work': clean_by_work,
        'spent_usd_cents': usd,
        'spent_tokens': tok,
        'epochs': epochs_map,
    }
    return {**body, 'accounting_sha256': digest(body)}


def validate_accounting_document(doc: dict[str, Any], *, epoch: int) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Validate an external compute budget accounting document fail-closed and return the target epoch entry."""
    ep = require_pos_int(epoch, 'accounting.epoch')
    if not isinstance(doc, dict):
        raise ValueError('compute budget accounting document must be a JSON object')
    if doc.get('schema') != ACCOUNTING_SCHEMA:
        raise ValueError('unsupported compute budget accounting schema')
    if 'accounting_sha256' not in doc:
        raise ValueError('missing required accounting_sha256 in compute budget accounting ledger')
    recorded_sha = hex_digest(doc['accounting_sha256'], 'accounting_sha256')
    body = {k: v for k, v in doc.items() if k != 'accounting_sha256'}
    if digest(body) != recorded_sha:
        raise ValueError('tampered compute budget accounting ledger')

    required_fields = {
        'schema',
        'epoch',
        'spent_cpu_ms',
        'spent_cpu_minutes',
        'attempts_used',
        'attempts_by_work',
        'spent_usd_cents',
        'spent_tokens',
        'epochs',
    }
    if set(body.keys()) != required_fields:
        fields(body, required_fields, 'compute budget accounting')

    top_ep = require_pos_int(body['epoch'], 'accounting.epoch')
    top_cpu = require_nonneg_int(body['spent_cpu_ms'], 'accounting.spent_cpu_ms')
    top_min = require_nonneg_int(body['spent_cpu_minutes'], 'accounting.spent_cpu_minutes')
    if top_min != cpu_ms_to_minutes_ceil(top_cpu):
        raise ValueError('inconsistent accounting.spent_cpu_minutes')
    top_att = require_nonneg_int(body['attempts_used'], 'accounting.attempts_used')
    top_usd = require_nonneg_int(body['spent_usd_cents'], 'accounting.spent_usd_cents')
    top_tok = require_nonneg_int(body['spent_tokens'], 'accounting.spent_tokens')
    raw_by_work = body['attempts_by_work']
    if not isinstance(raw_by_work, dict):
        raise ValueError('accounting.attempts_by_work must be a mapping')
    top_by_work = {
        str(k): require_nonneg_int(v, f'accounting.attempts_by_work.{k}')
        for k, v in sorted(raw_by_work.items())
    }
    top_entry = {
        'spent_cpu_ms': top_cpu,
        'attempts_used': top_att,
        'attempts_by_work': top_by_work,
        'spent_usd_cents': top_usd,
        'spent_tokens': top_tok,
    }

    epoch_entry_fields = {
        'spent_cpu_ms',
        'attempts_used',
        'attempts_by_work',
        'spent_usd_cents',
        'spent_tokens',
    }
    epochs_map: dict[str, dict[str, Any]] = {}
    raw_epochs = body['epochs']
    if not isinstance(raw_epochs, dict):
        raise ValueError('accounting.epochs must be a mapping')
    for ek, ev in sorted(raw_epochs.items()):
        if not isinstance(ek, str) or not ek.isdigit() or int(ek) < 1 or not isinstance(ev, dict):
            raise ValueError(f'invalid accounting epoch entry: {ek!r}')
        if set(ev.keys()) != epoch_entry_fields:
            fields(ev, epoch_entry_fields, f'accounting.epochs.{ek}')
        raw_bw = ev['attempts_by_work']
        if not isinstance(raw_bw, dict):
            raise ValueError(f'invalid epochs.{ek}.attempts_by_work')
        epochs_map[ek] = {
            'spent_cpu_ms': require_nonneg_int(ev['spent_cpu_ms'], f'epochs.{ek}.spent_cpu_ms'),
            'attempts_used': require_nonneg_int(ev['attempts_used'], f'epochs.{ek}.attempts_used'),
            'attempts_by_work': {
                str(wk): require_nonneg_int(wv, f'epochs.{ek}.attempts_by_work.{wk}')
                for wk, wv in sorted(raw_bw.items())
            },
            'spent_usd_cents': require_nonneg_int(ev['spent_usd_cents'], f'epochs.{ek}.spent_usd_cents'),
            'spent_tokens': require_nonneg_int(ev['spent_tokens'], f'epochs.{ek}.spent_tokens'),
        }
    if str(top_ep) not in epochs_map:
        raise ValueError(f'missing current epoch {top_ep} in compute budget accounting.epochs')
    if epochs_map[str(top_ep)] != top_entry:
        raise ValueError(f'inconsistent compute budget accounting between top-level and epochs[{str(top_ep)!r}]')

    entry = epochs_map.get(
        str(ep),
        {
            'spent_cpu_ms': 0,
            'attempts_used': 0,
            'attempts_by_work': {},
            'spent_usd_cents': 0,
            'spent_tokens': 0,
        },
    )
    return (
        {
            'spent_cpu_ms': entry['spent_cpu_ms'],
            'attempts_used': entry['attempts_used'],
            'attempts_by_work': dict(entry['attempts_by_work']),
            'spent_usd_cents': entry['spent_usd_cents'],
            'spent_tokens': entry['spent_tokens'],
        },
        epochs_map,
    )
