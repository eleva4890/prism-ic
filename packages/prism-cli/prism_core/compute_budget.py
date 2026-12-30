"""Authenticated attempt limits. CPU observations are never admission criteria."""
from typing import Any

from .canonical import digest, fields, hex_digest

ACCOUNTING_SCHEMA = 'prism.attempt-accounting/v1'
STATUS_SCHEMA = 'prism.attempt-status/v1'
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


def reject_legacy_budget(policy):
    if isinstance(policy, dict) and policy.keys() & {
        'billing_mode', 'max_tokens', 'hard_cap_usd_cents', 'spent_usd_cents', 'remaining_usd_cents', 'spent_tokens',
    }:
        raise ValueError('Legacy budget settings: remove monetary and token fields and reconfirm attempt limits '
                         'before freeze. Use the pinned Engine for frozen projects.')


def extract_plan_budget_policy(
    plan: dict[str, Any],
    *,
    work_id: str | None = None,
    max_attempts: int | None = None,
) -> dict[str, Any]:
    """Use only the frozen per-Work attempt limits."""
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

    return {'max_attempts': eff_max_attempts}
def evaluate_compute_budget(
    policy: dict[str, Any],
    *,
    attempts_used: int = 0,
    usage_verified: bool = True,
    label_prefix: str = 'budget',
) -> dict[str, Any]:
    """Enforce attempt counts independently of measured CPU."""
    reject_legacy_budget(policy)
    if type(usage_verified) is not bool:
        raise ValueError(f'expected bool for {label_prefix}.usage_verified')

    max_attempts = require_pos_int(policy.get('max_attempts'), f'{label_prefix}.max_attempts')

    att_used = require_nonneg_int(attempts_used, f'{label_prefix}.attempts_used')

    violations: list[str] = []
    warnings: list[str] = []

    if not usage_verified:
        violations.append('compute_budget_unverified: required usage accounting missing')

    # 2. Attempts axis (exact integer comparison attempts_used > max_attempts)
    if att_used > max_attempts:
        violations.append(f'compute_budget_exceeded:attempts ({att_used} > {max_attempts})')

    if not usage_verified:
        status = 'UNVERIFIED'
        hard_stop = True
    elif violations:
        status = 'STOP'
        hard_stop = True
    else:
        status = 'OK'
        hard_stop = False

    limits: dict[str, int] = {
        'max_attempts': max_attempts,
    }
    usage: dict[str, int] = {
        'attempts_used': att_used,
    }
    return {
        'schema': STATUS_SCHEMA,
        'status': status,
        'hard_stop': hard_stop,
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
    reject_legacy_budget(budget_accounting)
    for req_key in (
        'attempts_used',
        'max_attempts',
    ):
        if req_key not in budget_accounting:
            raise ValueError(f'missing required compute budget field: budget.{req_key}')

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
        'max_attempts': budget_accounting['max_attempts'],
    }
    res = evaluate_compute_budget(
        policy,
        attempts_used=budget_accounting['attempts_used'],
        usage_verified=usage_verified,
        label_prefix='budget',
    )
    return [*leading_violations, *res['violations']]


def build_accounting_document(
    *,
    epoch: int,
    attempts_used: int,
    attempts_by_work: dict[str, int],
    prior_epochs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a canonical, tamper-evident external attempt accounting document."""
    ep = require_pos_int(epoch, 'accounting.epoch')
    att = require_nonneg_int(attempts_used, 'accounting.attempts_used')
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
                    'attempts_used': require_nonneg_int(ev.get('attempts_used', 0), f'epochs.{ek}.attempts_used'),
                    'attempts_by_work': {
                        str(wk): require_nonneg_int(wv, f'epochs.{ek}.attempts_by_work.{wk}')
                        for wk, wv in sorted((ev.get('attempts_by_work') or {}).items())
                    },
                }
    epochs_map[str(ep)] = {
        'attempts_used': att,
        'attempts_by_work': clean_by_work,
    }
    body: dict[str, Any] = {
        'schema': ACCOUNTING_SCHEMA,
        'epoch': ep,
        'attempts_used': att,
        'attempts_by_work': clean_by_work,
        'epochs': epochs_map,
    }
    return {**body, 'accounting_sha256': digest(body)}


def validate_accounting_document(doc: dict[str, Any], *, epoch: int) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Validate an external attempt accounting document fail-closed and return the target epoch entry."""
    ep = require_pos_int(epoch, 'accounting.epoch')
    if not isinstance(doc, dict):
        raise ValueError('attempt accounting document must be a JSON object')
    if doc.get('schema') != ACCOUNTING_SCHEMA:
        raise ValueError('unsupported attempt accounting schema: use the pinned engine for frozen projects; reconfirm attempt limits and regenerate for unfrozen projects')
    if 'accounting_sha256' not in doc:
        raise ValueError('missing required accounting_sha256 in attempt accounting ledger')
    recorded_sha = hex_digest(doc['accounting_sha256'], 'accounting_sha256')
    body = {k: v for k, v in doc.items() if k != 'accounting_sha256'}
    if digest(body) != recorded_sha:
        raise ValueError('tampered attempt accounting ledger')

    required_fields = {
        'schema',
        'epoch',
        'attempts_used',
        'attempts_by_work',
        'epochs',
    }
    if set(body.keys()) != required_fields:
        fields(body, required_fields, 'attempt accounting')

    top_ep = require_pos_int(body['epoch'], 'accounting.epoch')
    top_att = require_nonneg_int(body['attempts_used'], 'accounting.attempts_used')
    raw_by_work = body['attempts_by_work']
    if not isinstance(raw_by_work, dict):
        raise ValueError('accounting.attempts_by_work must be a mapping')
    top_by_work = {
        str(k): require_nonneg_int(v, f'accounting.attempts_by_work.{k}')
        for k, v in sorted(raw_by_work.items())
    }
    top_entry = {
        'attempts_used': top_att,
        'attempts_by_work': top_by_work,
    }

    epoch_entry_fields = {
        'attempts_used',
        'attempts_by_work',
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
            'attempts_used': require_nonneg_int(ev['attempts_used'], f'epochs.{ek}.attempts_used'),
            'attempts_by_work': {
                str(wk): require_nonneg_int(wv, f'epochs.{ek}.attempts_by_work.{wk}')
                for wk, wv in sorted(raw_bw.items())
            },
        }
    if str(top_ep) not in epochs_map:
        raise ValueError(f'missing current epoch {top_ep} in attempt accounting.epochs')
    if epochs_map[str(top_ep)] != top_entry:
        raise ValueError(f'inconsistent attempt accounting between top-level and epochs[{str(top_ep)!r}]')

    entry = epochs_map.get(
        str(ep),
        {
            'attempts_used': 0,
            'attempts_by_work': {},
        },
    )
    return (
        {
            'attempts_used': entry['attempts_used'],
            'attempts_by_work': dict(entry['attempts_by_work']),
        },
        epochs_map,
    )
