"""Presentation only. Never apply the catalog to evidence, free text or tool input."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import json
from pathlib import Path

LANGUAGES = ('ja', 'en')
_current = ContextVar('prism_display_language', default='ja')


def language() -> str:
    return _current.get()


@contextmanager
def display_language(lang):
    if lang not in LANGUAGES:
        raise ValueError('Unsupported display language')
    token = _current.set(lang)
    try:
        yield
    finally:
        _current.reset(token)


@lru_cache(maxsize=2)
def catalog(lang: str) -> dict[str, str]:
    if lang not in LANGUAGES:
        raise ValueError('Unsupported display language')
    try:
        data = json.loads((Path(__file__).parent / 'locales' / (lang + '.json')).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}


def tr(key: str, **fields) -> str:
    """Use the other bundled language on a missing entry, keeping the underlying action unchanged."""
    lang = language()
    for code in (lang, 'ja' if lang == 'en' else 'en'):
        template = catalog(code).get(key)
        if template is None:
            continue
        try:
            message = template.format_map(fields)
        except (KeyError, ValueError, IndexError):
            continue
        return message if code == lang else f'[{code}] {message}'
    return f'[{key}] ' + ' '.join(map(str, fields.values()))
