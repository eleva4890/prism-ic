"""Presentation only. Keep source records and approval identifiers intact."""
from .i18n import tr
import json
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


def text(v):
    """One literal cell, including when exported to a third-party Markdown reader."""
    if v is None or v == '':
        return tr('gate.unconfirmed')
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, sort_keys=True)
    return ' '.join(str(v).split()).translate(str.maketrans(
        "|<>[]\x60*\\&~", "｜＜＞［］｀＊＼＆～"))


def table(cols, rows):
    lines = ['| ' + ' | '.join(cols) + ' |', '|' + '---|' * len(cols)]
    lines.extend('| ' + ' | '.join(map(text, r)) + ' |' for r in rows)
    return '\n'.join(lines) if len(lines) > 2 else tr('review.no_records')
