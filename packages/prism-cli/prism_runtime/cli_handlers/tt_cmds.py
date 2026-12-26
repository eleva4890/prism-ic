"""Tiny Tapeout staging, origin, inspection, rebuild, repo-check, and chip shuttle CLI subcommands."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from . import json_command


def _tt_stage(args: Any) -> Any:
    from ..tt_origin import stage
    return stage(args)


def _tt_origin(args: Any) -> Any:
    from ..tt_origin import verify
    return verify(args)


def _tt_rebuild(args: Any) -> Any:
    from ..dac_rebuild import run
    return run(args)


def _tt_inspect(args: Any) -> Any:
    from ..tt_inspect import run
    return run(args)


def _tt_repo_check(args: Any) -> Any:
    from ..tt_chip import repo_check
    return repo_check(args)


def _tt_rename_check(args: Any) -> Any:
    from ..tt_chip import rename_check
    return rename_check(args)


def _tt_chip_import(args: Any) -> Any:
    from ..tt_chip import chip_import
    return chip_import(args)


def _tt_chip_stage(args: Any) -> Any:
    from ..tt_chip import chip_stage
    return chip_stage(args)


def _tt_chip_verify(args: Any) -> Any:
    from ..tt_chip import chip_verify
    return chip_verify(args)


def register(parsers: dict[str, argparse.ArgumentParser]) -> None:
    """Attach arguments and handlers for all 9 ``tt-*`` subcommands."""
    stage = parsers['tt-stage']
    stage.set_defaults(handler=json_command, operation=_tt_stage, mode='undine')
    stage.add_argument('--license', type=Path)
    stage.add_argument('--license-sha256')

    origin = parsers['tt-origin']
    origin.set_defaults(handler=json_command, operation=_tt_origin, mode='undine')
    origin.add_argument('--submission', type=Path, required=True)
    for option in ('repo', 'head', 'license-sha256'):
        origin.add_argument('--' + option, required=True)
    for option in ('repo-id', 'run'):
        origin.add_argument('--' + option, type=int, required=True)

    inspect = parsers['tt-inspect']
    inspect.set_defaults(handler=json_command, operation=_tt_inspect, mode='undine')

    rebuild = parsers['tt-rebuild']
    rebuild.set_defaults(handler=json_command, operation=_tt_rebuild, mode='undine')
    rebuild.add_argument('--design', type=Path, required=True)
    rebuild.add_argument('--design-sha256', required=True)

    for command in (stage, origin, inspect, rebuild):
        command.add_argument('--output', type=Path, required=True)
        command.add_argument('--reference', type=Path, required=command is not rebuild)
        command.add_argument('--reference-sha256', required=command is not rebuild)
        command.add_argument('--json', action='store_true', required=True)
    for command in (inspect, rebuild):
        for option in ('tools', 'klayout-deb', 'python', 'magic', 'pdk-root'):
            command.add_argument('--' + option, type=Path, required=True)
        command.add_argument('--submission', type=Path, help='tt_submission ZIP from custom_gds')
        command.add_argument('--pins', type=Path, help='independent expected artifact identity')
    inspect.add_argument('--preview-27a', action='store_true', help='compare the 26e reference with pinned 27a checks only')
    inspect.add_argument('--lvs-zip', type=Path, help='independent LVS diagnostic archive for the same GDS')
    inspect.add_argument('--lvs-sha256', help='independently supplied SHA-256 of the LVS archive')

    tt_rc = parsers['tt-repo-check']
    tt_rc.set_defaults(handler=json_command, operation=_tt_repo_check)
    tt_rc.add_argument('--root', type=Path, default=Path.cwd())
    tt_rc.add_argument('--mode', choices=['chip', 'undine', 'mock'], default='chip')
    tt_rc.add_argument('--role', choices=['chip_dev', 'tt_submission', 'tt_read_import', 'mock_dev', 'undine_dev'], default='chip_dev')
    tt_rc.add_argument('--repo', help='expected <owner>/<repo> or local/<name>')
    tt_rc.add_argument('--allow-owner', action='append', help='explicitly permitted owner/org login (repeatable)')
    tt_rc.add_argument('--online', action='store_true', help='perform read-only GitHub API metadata verification via gh api')
    tt_rc.add_argument('--repo-id', type=int)
    tt_rc.add_argument('--owner-id', type=int)
    tt_rc.add_argument('--branch')
    tt_rc.add_argument('--sha')
    tt_rc.add_argument('--require-private', action='store_true')
    tt_rc.add_argument('--allow-fork', action='store_true')
    tt_rc.add_argument('--allow-archived', action='store_true')
    tt_rc.add_argument('--dev-repo-id', type=int, help='chip_dev repository ID to enforce distinct submission repo ID')
    tt_rc.add_argument('--dev-repo', help='chip_dev full_name to enforce distinct submission repo name')
    tt_rc.add_argument('--json', action='store_true', required=True)

    tt_rn = parsers['tt-rename-check']
    tt_rn.set_defaults(handler=json_command, operation=_tt_rename_check)
    tt_rn.add_argument('--root', type=Path, default=Path.cwd())
    tt_rn.add_argument('--mode', choices=['chip', 'undine'], default='chip')
    tt_rn.add_argument('--old-repo', required=True)
    tt_rn.add_argument('--new-repo', required=True)
    tt_rn.add_argument('--old-origin')
    tt_rn.add_argument('--new-origin')
    tt_rn.add_argument('--repo-id', type=int, required=True)
    tt_rn.add_argument('--owner-id', type=int, required=True)
    tt_rn.add_argument('--sha', required=True)
    tt_rn.add_argument('--branch-sha')
    tt_rn.add_argument('--meta', type=Path, required=True, help='GitHub repository metadata JSON for the renamed repo')
    tt_rn.add_argument('--submission-renamed', action='store_true')
    tt_rn.add_argument('--allow-owner', action='append')
    tt_rn.add_argument('--apply-alias', action='store_true')
    tt_rn.add_argument('--confirm-alias', action='store_true')
    tt_rn.add_argument('--confirmed-by')
    tt_rn.add_argument('--json', action='store_true', required=True)

    tt_imp = parsers['tt-chip-import']
    tt_imp.set_defaults(handler=json_command, operation=_tt_chip_import)
    tt_imp.add_argument('--source', type=Path, required=True, help='existing Tiny Tapeout repository checkout')
    tt_imp.add_argument('--shuttle', required=True, help='pinned shuttle profile (e.g. ttsky26e, ttsky27a)')
    tt_imp.add_argument('--flow', choices=['digital', 'custom_gds'], required=True)
    tt_imp.add_argument('--tools-sha')
    tt_imp.add_argument('--action-sha')
    tt_imp.add_argument('--def-binding', type=Path, help='optional JSON binding {tiles, def_sha256, supports_3v3, power_rails}')
    tt_imp.add_argument('--registry-tops', type=Path, help='optional JSON list of existing top_module names in the shuttle')
    tt_imp.add_argument('--gds-top', help='optional declared GDS top cell name cross-checked against observed GDSII top cell')
    tt_imp.add_argument(
        '--allow-missing-gds',
        action='store_true',
        help='pre-layout intake only: allow missing GDS while keeping gds_verified=false and ready_for_submission=false',
    )
    tt_imp.add_argument('--json', action='store_true', required=True)

    tt_stg = parsers['tt-chip-stage']
    tt_stg.set_defaults(handler=json_command, operation=_tt_chip_stage)
    tt_stg.add_argument('--source', type=Path, required=True)
    tt_stg.add_argument('--output', type=Path, required=True, help='new external directory outside chip repo')
    tt_stg.add_argument('--shuttle', required=True)
    tt_stg.add_argument('--flow', choices=['digital', 'custom_gds'], required=True)
    tt_stg.add_argument('--design-sha')
    tt_stg.add_argument('--tools-sha')
    tt_stg.add_argument('--action-sha')
    tt_stg.add_argument('--def-binding', type=Path)
    tt_stg.add_argument('--gds-top')
    tt_stg.add_argument('--json', action='store_true', required=True)

    tt_ver = parsers['tt-chip-verify']
    tt_ver.set_defaults(handler=json_command, operation=_tt_chip_verify)
    tt_ver.add_argument('--submission', type=Path, required=True, help='tt_submission ZIP archive')
    tt_ver.add_argument('--shuttle', required=True)
    tt_ver.add_argument('--flow', choices=['digital', 'custom_gds'], required=True)
    tt_ver.add_argument('--repo', required=True, help='submission <owner>/<repo>')
    tt_ver.add_argument('--design-sha', required=True, help='PRISM design commit SHA (never a PR merge SHA)')
    tt_ver.add_argument('--submission-sha', required=True, help='submission repository commit SHA')
    tt_ver.add_argument('--run-id', type=int, required=True)
    tt_ver.add_argument('--run-attempt', type=int, default=1)
    tt_ver.add_argument('--artifact-id', type=int)
    tt_ver.add_argument('--artifact-sha256')
    tt_ver.add_argument('--top')
    tt_ver.add_argument('--tools-sha')
    tt_ver.add_argument('--action-sha')
    tt_ver.add_argument('--def-sha256')
    tt_ver.add_argument('--pr-merge-sha', help='optional PR merge SHA to assert design_sha is not a merge SHA')
    tt_ver.add_argument('--precheck-xml', type=Path, help='official precheck reports/results.xml')
    tt_ver.add_argument('--precheck-md', type=Path, help='official precheck reports/results.md')
    tt_ver.add_argument('--precheck-exit-code', type=int, default=0)
    tt_ver.add_argument('--precheck-gds-sha256')
    tt_ver.add_argument('--shuttle-record', type=Path, help='optional shuttle projects/<top>/commit_id.json')
    tt_ver.add_argument('--project-id', type=int)
    tt_ver.add_argument('--shuttle-commit-sha')
    tt_ver.add_argument('--output', type=Path, help='optional external directory to write tt_evidence.json')
    tt_ver.add_argument('--json', action='store_true', required=True)
