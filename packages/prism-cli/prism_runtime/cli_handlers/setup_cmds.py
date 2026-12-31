"""Setup, diagnostics, dashboard, launch, and toolchain CLI subcommands."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from prism_core.canonical import canonical
from ..i18n import LANGUAGES, display_language
from ..scaffold import MODELS, initialize, sync


def _toolchain_cmd(args: Any) -> int:
    if args.action == 'ci-check':
        from ..chip_eda_runner import verify_ci_toolchain
        if not args.pr_kind or not args.base_sha or not args.merge_sha:
            raise ValueError('toolchain ci-check requires --pr-kind, --base-sha, and --merge-sha')
        report = verify_ci_toolchain(
            args.root,
            pr_kind=args.pr_kind,
            base_sha=args.base_sha,
            merge_sha=args.merge_sha,
            repo_id=args.repo_id,
            verifier_tip=args.verifier_tip,
            engine_root=args.engine_root,
            recipes_dir=args.recipes_dir,
            runner_environment=args.runner_environment,
            runner_label=args.runner_label,
            require_runner_lock=args.require_runner_lock,
            run_smoke=not args.no_smoke,
            check_bwrap=not args.no_bwrap_check,
        )
        if args.json:
            print(canonical(report).decode('utf-8'))
        else:
            print(
                f'TOOLCHAIN CI-CHECK · OK · pr_kind={report["pr_kind"]} '
                f'lock_sha256={report["lock_sha256"][:12]} '
                f'toolchain_sha256={report["toolchain_sha256"][:12]} '
                f'frozen_bound={report["frozen_provenance_bound"]}'
            )
        return 0
    from ..toolchain_runner import check_toolchain, plan_toolchain
    if args.action == 'plan':
        report = plan_toolchain(
            args.root,
            revision=args.revision,
            recipes_dir=args.recipes_dir,
            engine_root=args.engine_root,
            lock_out=args.lock_out,
        )
        payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
        if args.json:
            print(canonical(payload).decode('utf-8'))
        else:
            print(report['formatted_text'])
        return 0
    report = check_toolchain(
        args.root,
        revision=args.revision,
        recipes_dir=args.recipes_dir,
        engine_root=args.engine_root,
        run_smoke=not args.no_smoke,
    )
    clean_report = {k: v for k, v in report.items() if k != 'pdk_recipe'}
    payload = {**clean_report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(report['formatted_text'])
    return 0 if report['ok'] else 1


def _dashboard(args: Any) -> int:
    from ..dashboard import serve
    return serve(args)


def _launch(args: Any) -> int:
    from ..doctor import launch
    rest = args.pi_args
    return launch(
        Path.cwd(),
        args.engine_root,
        args.engine_sha,
        args.ci_sha,
        rest[1:] if rest[:1] == ['--'] else rest,
        mode=args.mode,
        work_review=args.work_review,
        dry_run=bool(args.dry_run),
    )


def _setup(args: Any) -> int:
    if args.command == 'init':
        models = MODELS.copy()
        for key in models:
            value = getattr(args, key.removeprefix('prism-'))
            if value is not None:
                models[key] = value
        report = initialize(args.root, args.mode, args.ci_sha, models, spec=args.spec)
    elif args.command == 'sync':
        report = sync(args.root, check=args.check, expected_ci=args.ci_sha)
    else:
        from ..doctor import doctor
        report = doctor(
            args.root,
            mode=args.mode,
            strict=args.strict, worker=args.worker,
            expected_ci=args.ci_sha,
            engine=args.engine_root,
            engine_sha=args.engine_sha,
        )
    if args.json:
        print(canonical(report).decode('utf-8'))
    elif args.command == 'doctor':
        ref = report.get('input', {})
        source = ref.get('ralplan', {})
        if report['mode'] == 'undine':
            print('固定参照設計フロー (undine)' if args.lang == 'ja' else 'Fixed reference design flow (undine)')
            print('Undine', ref.get('undine', {}))
        else:
            print('PDK / EDA', ref.get('toolchain'), '· RALPLAN', source.get('commit_sha', '—'))
        if source.get('different_worktree_inputs'):
            print(', '.join(source['different_worktree_inputs']), '→',
                  '変更を確認し、必要な入力をコミットして再診断してください。' if args.lang == 'ja' else source['next_action'])
        if report.get('worker') == 'not_checked':
            print('Worker未診断 · prism doctor --worker' if args.lang == 'ja' else 'Worker not checked · prism doctor --worker')
        from ..doctor import display_diagnostic
        for item in report['checks']:
            print(f'{item["status"]:5} {item["name"]}: {display_diagnostic(item["detail"])}')
    elif args.command == 'init':
        print(f'{args.mode.upper()}: {report["files"]} files initialized; no commits or approvals. Run prism doctor --strict.')
    else:
        print(f'{report["operation"]}: {"OK" if report["ok"] else "FAIL"}')
        for key in ('changed', 'unexpected'):
            for path in report[key]:
                print(f'{key}: {path}')
    return 0 if report.get('ok', True) else 1


def output_language(args):
    # Keep the scope local even when the CLI is called in-process.
    return display_language(getattr(args, 'lang', 'ja'))


def register_language(parsers: dict[str, argparse.ArgumentParser]) -> None:
    for name in ('interview', 'interview-check', 'hg1-dossier', 'hg2-dossier', 'ralplan-evidence',
                 'ralplan-check', 'doctor', 'launch', 'dashboard', 'hg1-precheck', 'work-controls'):
        parsers[name].add_argument('--lang', choices=LANGUAGES, default='ja',
                                   help='language of human-readable output (default: ja); does not translate records')


def register(parsers: dict[str, argparse.ArgumentParser]) -> None:
    """Attach arguments and handlers for dashboard, init, sync, doctor, launch, and toolchain."""
    dashboard = parsers['dashboard']
    dashboard.set_defaults(handler=_dashboard, json=False)
    dashboard.add_argument(
        '--mode',
        choices=['mock', 'undine', 'chip'],
        help='display mode (auto-detected from prism.json when --root or cwd is a chip repo)',
    )
    dashboard.add_argument('--root', type=Path, help='chip repository root to auto-detect mode and latest progress state')
    dashboard.add_argument('--demo', action='store_true', help='show bundled reference allocations instead of empty state')
    dashboard.add_argument('--open', action='store_true', help='attempt to open the local dashboard URL in the default browser')
    sources = dashboard.add_mutually_exclusive_group()
    sources.add_argument('--report', type=Path, help='watch one explicitly selected PRISM JSON report')
    sources.add_argument('--pi', action='store_true', help=argparse.SUPPRESS)
    dashboard.add_argument(
        '--instruction-queue',
        type=Path,
        help='optional JSONL queue file to persist user instructions when running without --pi',
    )

    init = parsers['init']
    init.add_argument('--spec', type=Path, help='Undine only: absolute path to the pinned Stage 0 or Stage 1 specification')
    sync_p = parsers['sync']
    doctor_p = parsers['doctor']
    for command in (init, sync_p, doctor_p):
        command.set_defaults(handler=_setup)
        command.add_argument('--root', type=Path, default=Path.cwd())
        command.add_argument('--ci-sha', required=command is init, help='trusted workflow commit, 40 lowercase hex digits')
        command.add_argument('--json', action='store_true')
    init.add_argument('--mode', required=True, choices=['mock', 'undine', 'chip'])
    for role in ('architect', 'builder', 'reviewer'):
        init.add_argument('--' + role, help='provider/model:thinking')
    sync_p.add_argument('--check', action='store_true', help='never write changes')
    doctor_p.add_argument('--mode', choices=['mock', 'undine', 'chip'])
    doctor_p.add_argument('--strict', action='store_true')
    doctor_p.add_argument('--worker', action='store_true', help='probe the pinned rootless Worker offline')
    doctor_p.add_argument('--engine-root', type=Path, help='trusted external PRISM Git checkout')
    doctor_p.add_argument('--engine-sha', help='trusted CLI and Pi extension commit')

    launch_p = parsers['launch']
    launch_p.add_argument('--mode', choices=['mock', 'undine', 'chip'], required=True)
    launch_p.add_argument('--engine-root', type=Path, required=True)
    launch_p.add_argument('--engine-sha', required=True)
    launch_p.add_argument('--ci-sha', required=True)
    launch_p.add_argument('--work-review', type=Path, help='optional pinned review request JSON to preflight and bind')
    launch_p.add_argument('--dry-run', action='store_true', help='validate launch and HG2 audit preconditions without starting Pi or calling AI')
    launch_p.add_argument('pi_args', nargs=argparse.REMAINDER)
    launch_p.set_defaults(handler=_launch, json=False)

    tc_cmd = parsers['toolchain']
    tc_cmd.add_argument(
        'action',
        choices=['plan', 'check', 'ci-check'],
        help='plan (emit toolchain.lock.json), check installed versions, or ci-check runner provenance',
    )
    tc_cmd.add_argument('--root', type=Path, default=Path.cwd(), help='chip repository root containing governance/toolchain.json')
    tc_cmd.add_argument('--revision', help='optional pinned Git commit SHA to read governance/toolchain.json from (plan/check)')
    tc_cmd.add_argument('--recipes-dir', type=Path, help='optional external directory of trusted recipe JSON files')
    tc_cmd.add_argument('--engine-root', type=Path, help='pinned PRISM engine root to resolve toolchains/recipes')
    tc_cmd.add_argument('--lock-out', type=Path, help='external output path for toolchain.lock.json (plan only)')
    tc_cmd.add_argument('--no-smoke', action='store_true', help='skip minimal tool/PDK smoke probes (check/ci-check)')
    tc_cmd.add_argument(
        '--pr-kind',
        choices=['pre_freeze_l1', 'work_pr', 'oracle_amendment_pr', 'epoch_transition_pr'],
        help='classified PR kind from ci-verifier (ci-check only)',
    )
    tc_cmd.add_argument('--base-sha', help='protected base commit SHA (ci-check only)')
    tc_cmd.add_argument('--merge-sha', help='PR test merge commit SHA (ci-check only)')
    tc_cmd.add_argument('--repo-id', type=int, help='numeric GitHub repository ID (ci-check only)')
    tc_cmd.add_argument('--verifier-tip', default='', help='signed verification branch tip SHA (ci-check only)')
    tc_cmd.add_argument('--runner-environment', default='', help='runner.environment value (ci-check diagnostics)')
    tc_cmd.add_argument('--runner-label', default='', help='selected runner label (ci-check diagnostics)')
    tc_cmd.add_argument('--require-runner-lock', action='store_true', help='require root-provisioned runner lock stamp (ci-check)')
    tc_cmd.add_argument('--no-bwrap-check', action='store_true', help='skip bubblewrap probe (ci-check only)')
    tc_cmd.add_argument('--json', action='store_true')
    tc_cmd.set_defaults(handler=_toolchain_cmd)
