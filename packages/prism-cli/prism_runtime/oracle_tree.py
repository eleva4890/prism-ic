"""Leaf helper for deterministic SHA-256 digests over HG1-frozen verify/ trees."""
from prism_core.canonical import digest

from .documents import file_hashes

ORACLE_PREFIX = 'verify/'


def oracle_tree_digest(files):
    """Deterministic SHA-256 over all verify/* files in a Git commit."""
    selected = {k: v for k, v in files.items() if k.startswith(ORACLE_PREFIX)}
    if not selected:
        raise ValueError('repository has no verify/ oracle files')
    return digest(file_hashes(selected))


class GenerationChanged(ValueError):
    """Discard the result without losing settled CPU charges."""
