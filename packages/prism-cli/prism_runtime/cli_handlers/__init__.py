"""Domain-grouped CLI subcommand handlers delegated by ``prism_runtime.cli``."""
from __future__ import annotations

from typing import Any

from prism_core.canonical import canonical


def json_command(args: Any) -> int:
    """Execute a structured JSON-emitting CLI operation and map known fail verdicts to exit 1."""
    result = args.operation(args)
    print(canonical(result).decode('utf-8'))
    if args.command == 'undine-work' and result.get('screen', {}).get('result') == 'Fail':
        return 1
    if args.command in ('tt-repo-check', 'tt-rename-check', 'tt-chip-import') and result.get('ok') is False:
        return 1
    return 0


__all__ = ['json_command']
