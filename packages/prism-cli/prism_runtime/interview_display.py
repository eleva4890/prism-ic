"""Read back validated fields. Never parse a narrative answer or load its external ledger."""

from prism_core.pre_hg1_interview import format_scaled_decimal
from .i18n import tr
from .review_prose import text


def confirmation_rows(intent, plan=None, *, include_interview_summary=False):
    rows = []
    skipped = intent.get('interview_skipped') is True
    if skipped:
        rows.append((tr('cli.source'), tr('cli.skipped'), '—'))
    for spec in intent.get('specifications', []):
        direction = spec['direction']
        scale = spec['scale']
        if direction == 'range':
            lower = format_scaled_decimal(spec.get('min_scaled', spec['limit_scaled']), scale)
            upper = format_scaled_decimal(spec['max_scaled'], scale)
            value = lower + ' … ' + upper
        elif direction == 'enum':
            value = ' / '.join(map(str, spec['allowed_values']))
        else:
            sign = {'min': '≥', 'max': '≤', 'eq': '='}[direction]
            value = sign + ' ' + format_scaled_decimal(spec['limit_scaled'], scale)
        tier = tr('review.required' if spec['tier'] == 'hard' else 'review.target')
        rows.append(
            (
                f'{spec["id"]} · {spec["block"]}.{spec["parameter"]}',
                f'{tier} · {value} {spec["unit"]}'.strip(),
                spec['conditions'],
            )
        )
    scope = intent.get('dimensions', {}).get('pvt_mc_verification_scope', {}).get('summary')
    # The dimension summary may contain an answer. Only the local interview may repeat it.
    if scope and include_interview_summary:
        rows.append((tr('cli.synth_scope' if skipped else 'cli.pvt'), scope, '—'))
    for ex in intent.get('exclusions', []):
        rows.append((tr('review.agreed_exclusions') + ex['id'], ex['scope'], ex['summary']))
    trade = intent.get('tradeoff_hierarchy', {})
    for name, key in [('frozen_at_hg1', 'frozen'), ('delegated_to_ai', 'delegated')]:
        for item in trade.get(name, []):
            rows.append((tr(('cli.default_' if skipped else 'cli.') + key), item, '—'))
    cap = intent.get('spend_cap') or {}
    for name, key in [
        ('max_cpu_minutes', 'cpu'),
        ('max_tokens', 'tokens'),
        ('hard_cap_usd_cents', 'cost'),
        ('billing_mode', 'billing'),
    ]:
        if name in cap:
            rows.append((tr('cli.plan_cap' if skipped else 'cli.cap'), tr('cli.' + key), str(cap[name])))
    policy = (plan or {}).get('compute_budget') or {}
    for name, key in [('pre_hg1_max_cpu_minutes', 'pre'), ('max_cpu_minutes', 'epoch')]:
        if name in policy:
            rows.append((tr('cli.plan'), tr('cli.' + key), str(policy[name])))
    return rows


def print_confirmation(intent, *, skipped=False):
    print(tr('cli.summary'))
    if skipped and not intent.get('interview_skipped'):
        print(tr('cli.skipped'))
    for row in confirmation_rows(intent, include_interview_summary=True):
        print(' · '.join(text(cell) for cell in row))
