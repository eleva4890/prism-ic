"""Presentation only. Keep source records and approval identifiers intact."""
from .i18n import tr
import re

_DIGEST = re.compile(r'(?<![a-fA-F0-9])[a-fA-F0-9]{64}(?![a-fA-F0-9])')


def review_with_appendix(body: str, appendix: str) -> str:
    """Move full digests into the evidence appendix without losing distinctions."""
    values: dict[str, int] = {}

    def cite(match):
        value = match.group()
        return tr('review.digest_reference', number=values.setdefault(value, len(values) + 1))

    text = _DIGEST.sub(cite, body)
    if values:
        appendix += tr('review.digest_heading') + ''.join(
            tr('review.digest_item', number=i, value=value) for value, i in values.items())
    return text.rstrip() + '\n\n' + '<!-- review:appendix -->\n' + appendix


def _render_value(v):
    if isinstance(v, dict):
        return ' · '.join(str(k) + ' ' + _render_value(value) for k, value in v.items()) or '—'
    if isinstance(v, (tuple, list)):
        return ', '.join(_render_value(item) for item in v) or '—'
    return str(v) if v is not None else tr('gate.unconfirmed')


def text(v):
    """Encode Markdown syntax as literal characters, including in third-party readers."""
    if v is None or v == '':
        return tr('gate.unconfirmed')
    value = ' '.join(_render_value(v).split())
    return re.sub(r'[|<>\[\]`*\\&~](?!#(?:124|60|62|91|93|96|42|92|38|126);)', lambda m: f'&#{ord(m[0])};', value)


def condition_summary(points):
    """Group only enumerated points. Never extrapolate a full PVT sweep."""
    if not isinstance(points, dict) or not points:
        return text(points)
    rows = list(points.values())
    result = tr('contract.point_count', count=len(rows))
    if all(isinstance(row, dict) and row and row.keys() == rows[0].keys() for row in rows):
        from math import prod
        axes = {key: list(dict.fromkeys(text(row[key]) for row in rows)) for key in rows[0]}
        distinct = {tuple(text(row[key]) for key in axes) for row in rows}
        complete = len(distinct) == len(rows) == prod(len(v) for v in axes.values())
        if complete and len(rows) > 1:
            return result + ' · ' + ' × '.join(text(k) + ' ' + '/'.join(v) for k, v in axes.items())
    return result + ' · ' + ' / '.join(text(k) + ' ' + text(row) for k, row in points.items())


def table(cols, rows):
    lines = ['| ' + ' | '.join(cols) + ' |', '|' + '---|' * len(cols)]
    lines.extend('| ' + ' | '.join(map(text, r)) + ' |' for r in rows)
    return '\n'.join(lines) if len(lines) > 2 else tr('review.no_records')
