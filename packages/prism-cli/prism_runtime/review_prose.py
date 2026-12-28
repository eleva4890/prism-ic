"""Presentation only. Keep source records and approval identifiers intact."""
import re

_DIGEST = re.compile(r'(?<![a-fA-F0-9])[a-fA-F0-9]{64}(?![a-fA-F0-9])')


def review_with_appendix(body: str, appendix: str) -> str:
    """Move full digests into the evidence appendix without losing distinctions."""
    values: dict[str, int] = {}

    def cite(match):
        value = match.group()
        return f'〔照合値{values.setdefault(value, len(values) + 1)}〕'

    text = _DIGEST.sub(cite, body)
    if values:
        appendix += '\n### 本文の照合値\n\n' + ''.join(
            f'* 照合値{i}　`{value}`\n' for value, i in values.items())
    return text.rstrip() + '\n\n' + appendix
