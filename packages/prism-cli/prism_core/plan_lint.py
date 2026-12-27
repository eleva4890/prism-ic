"""Governance prose `{budget:...}` interpolation and unreferenced numeric literal linter (F-1 / K-39).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic):
- Expands `{budget:<dotted_path>}` references (e.g. `{budget:total.area_um2}`,
  `{budget:allocations.W_rf.area_um2}`) inside governance text fields using live values
  from `governance/budget.yaml`.
- Surfaces hardcoded `<number><unit>` literals in prose/comments (e.g. `20 pF`, `82 fF`,
  `150 uA`) as a non-blocking `needs_review` list before inference so stale descriptions
  are caught before spending LLM tokens.
"""
import re
from typing import Any

from .canonical import canonical

PLAN_LINT_SCHEMA = 'prism.plan-lint/v1'
_BUDGET_REF_RE = re.compile(r'\{budget:([A-Za-z0-9_.-]+)\}')
_NUMERIC_UNIT_RE = re.compile(
    r'(?<![A-Za-z0-9_./:-])(\d+(?:\.\d+)?)\s*'
    r'(fF|pF|nF|uF|µF|mF|nH|uH|µH|mH|ohm|kohm|Mohm|Ω|kΩ|MΩ|'
    r'nA|uA|µA|mA|A|nV|uV|µV|mV|V|nW|uW|µW|mW|W|'
    r'Hz|kHz|MHz|GHz|ps|ns|us|µs|ms|um|µm|mm|um2|µm2|dB|dBm|dBc)\b'
)
_PROSE_FIELD_KEYS = frozenset({
    'description', 'note', 'notes', 'comment', 'comments', 'rationale', 'summary', 'title', 'goal',
})


def _resolve_budget_path(budget_doc: dict[str, Any], dotted: str) -> Any:
    cur: Any = budget_doc
    for part in dotted.split('.'):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise ValueError(f'unknown {{budget:{dotted}}} reference (missing {part!r})')
    if isinstance(cur, (dict, list)):
        raise ValueError(f'{{budget:{dotted}}} resolved to non-scalar value')
    return cur


def interpolate_budget_refs(text_val: str, budget_doc: dict[str, Any]) -> str:
    """Replace `{budget:<dotted_path>}` placeholders with exact values from `budget_doc`."""
    if not isinstance(text_val, str):
        return text_val

    def _sub(match: re.Match[str]) -> str:
        dotted = match.group(1)
        return str(_resolve_budget_path(budget_doc, dotted))

    return _BUDGET_REF_RE.sub(_sub, text_val)


def interpolate_governance_tree(obj: Any, budget_doc: dict[str, Any]) -> Any:
    """Recursively expand `{budget:...}` references across all strings in a governance structure."""
    if isinstance(obj, str):
        return interpolate_budget_refs(obj, budget_doc)
    if isinstance(obj, dict):
        return {k: interpolate_governance_tree(v, budget_doc) for k, v in obj.items()}
    if isinstance(obj, list):
        return [interpolate_governance_tree(v, budget_doc) for v in obj]
    return obj


def lint_unreferenced_numeric_prose(
    *,
    plan: dict[str, Any] | None = None,
    budget_text: str = '',
    contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scan governance prose and YAML comments for hardcoded `<number><unit>` literals (non-blocking)."""
    items: list[dict[str, str]] = []

    def _scan_text(path: str, raw: str) -> None:
        cleaned = _BUDGET_REF_RE.sub('', raw)
        for m in _NUMERIC_UNIT_RE.finditer(cleaned):
            items.append({
                'path': path,
                'literal': f'{m.group(1)} {m.group(2)}',
                'snippet': raw.strip()[:160],
            })

    def _walk(obj: Any, prefix: str) -> None:
        if isinstance(obj, dict):
            for k, v in sorted(obj.items()):
                sub = f'{prefix}.{k}' if prefix else str(k)
                if isinstance(v, str) and (k.lower() in _PROSE_FIELD_KEYS or k.lower().endswith('_reason')):
                    _scan_text(sub, v)
                elif isinstance(v, (dict, list)):
                    _walk(v, sub)
        elif isinstance(obj, list):
            for idx, v in enumerate(obj):
                _walk(v, f'{prefix}[{idx}]')

    if isinstance(plan, dict):
        _walk(plan, 'governance/plan.json')
    if isinstance(contract, dict):
        _walk(contract, 'governance/contract.json')
    if budget_text:
        for lineno, line in enumerate(budget_text.splitlines(), 1):
            if '#' in line:
                comment = line.split('#', 1)[1]
                _scan_text(f'governance/budget.yaml:L{lineno}', comment)

    out: dict[str, Any] = {
        'schema': PLAN_LINT_SCHEMA,
        'blocking': False,
        'needs_review_count': len(items),
        'needs_review': items[:64],
    }
    canonical(out)
    return out
