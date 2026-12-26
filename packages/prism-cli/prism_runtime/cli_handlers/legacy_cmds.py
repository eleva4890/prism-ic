"""Legacy Mock, Undine, DAC, Bank, and Sensor CLI subcommands."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any, Callable

from prism_core.canonical import canonical
from prism_core.merkle import evaluate
from prism_core.review import DISTILL, HG1, HG2

from ..audit import audit_project
from ..ci import gate_ci, write_runner_digest
from ..documents import load_dag, load_json, parse_json, read_file
from ..gate import gate_check
from ..git_snapshot import require_external
from ..receipts import work_receipt
from ..reviews import review_project
from ..search import search
from . import json_command


def _status(args: Any) -> int:
    report = evaluate(
        load_dag(args.dag),
        load_json(args.snapshot),
        load_json(args.passes) if args.passes else None,
    )
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(f'MOCK · epoch {report["epoch"]} · inspection only (no promotion)')
        for key, state in report['nodes'].items():
            notes = state['reasons'] + [f'locked:{u}' for u in state['locked_by']]
            if state['status'] == 'Unverified':
                notes.extend(f'waiting:{u}' for u in state['waiting_on'])
            print(f'{key:26} {state["status"]:11} {state["next"]:10} {", ".join(notes)}'.rstrip())
    return 0  # Inspection succeeded; this does not indicate all nodes passed.


def _make_gate_handler(gate_check_fn: Callable[..., Any]) -> Callable[[Any], int]:
    def _gate(args: Any) -> int:
        report = gate_check_fn(args.root, args.base, args.node, fast=args.fast, output=args.output)
        if args.json:
            print(canonical(report).decode('utf-8'))
        else:
            print(f'MOCK · {report["run"]} · {args.node}: {report["result"]} (no promotion)')
            print('budget:', report['budget'])
            if report['failures']:
                print('failures:', ', '.join(report['failures']))
        return 0 if report['result'] == 'Pass' else 1
    return _gate


def _make_receipt_operation(work_receipt_fn: Callable[..., Any]) -> Callable[[Any], Any]:
    def _receipt(args: Any) -> Any:
        return work_receipt_fn(args.root, args.base, args.node, args.ci_sha, branch=args.branch)
    return _receipt


def _ci(args: Any) -> int:
    report = gate_ci(
        args.root,
        args.base,
        args.head,
        args.merge,
        mode=args.mode,
        engine_sha=args.engine_sha,
        output=args.output,
    )
    if args.actions_receipt and report['result'] == 'Pass':
        write_runner_digest(args.root, report, args.output)
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(f'{args.mode.upper()} PR merge {args.merge} · {report["node"]}: {report["result"]} (no promotion)')
    return 0 if report['result'] == 'Pass' else 1


def _enroll(args: Any) -> Any:
    from ..approval import enroll
    return enroll(args)


def _undine_work(args: Any) -> Any:
    from ..undine_work import run
    return run(args)


def _hg1_request(args: Any) -> Any:
    if args.mode == 'undine':
        from ..undine_ci import request_branch
        return request_branch(
            args.root, args.base, args.epoch, args.ci_sha, args.engine_root, args.engine_sha,
            args.submission, args.sha256, args.evidence, args.manifest_sha256, branch=args.branch,
        )
    if any((args.evidence, args.manifest_sha256, args.engine_root, args.engine_sha)):
        raise ValueError('native options require explicit Undine mode')
    from ..phase0 import hg1_request
    return hg1_request(
        args.root, args.base, args.epoch, args.ci_sha, args.submission, args.sha256,
        branch=args.branch,
    )


def _observe(args: Any) -> Any:
    from ..observe import verify_external
    return verify_external(
        args.root, args.base, args.head, args.merge, repo=args.repo, repo_id=args.repo_id,
        number=args.pr, engine=args.engine_root, engine_sha=args.engine_sha,
        ci_sha=args.ci_sha, submission=args.submission, sha256_pin=args.sha256,
        feedback=args.feedback, mode=args.mode, evidence=args.evidence,
        manifest_pin=args.manifest_sha256,
    )


def _budget(args: Any) -> int:
    report = audit_project(args.root, gate=args.gate, exhausted=args.exhausted, evidence_sha=args.evidence_sha256)
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(f'MOCK · A_budget_check: {report["check"]} (no promotion or ECO approval)')
        for key, row in report['blocks'].items():
            source = 'measured' if row['measured'] is not None else 'estimate'
            print(f'{key}: {source} {row["effective"]} · slack {row["slack"]}')
        for metric, total in report['forecast'].items():
            print(
                f'{metric} ({report["rules"][metric]}): {total["used_ceil"]}/{report["limits"][metric]}'
                f' · remaining {total["remaining_floor"]}'
            )
        for signal in report['eco']:
            print(f'ECO: {signal["receiver"]} · {signal["route"]} · {signal["deficit"]}')
        if report['flags']:
            print('flags:', ', '.join(report['flags']))
    return 1 if report['flags'] else 0


def _eco(args: Any) -> Any:
    from ..eco import MAX_REQUEST, eco
    path = None if args.request == '-' else Path(args.request)
    if args.branch and (path is None or not args.sha256):
        raise ValueError('branch requires an external request archive and trusted SHA-256')
    if path:
        require_external(args.root, path)
    raw = read_file(path) if path else sys.stdin.buffer.read(MAX_REQUEST + 1)
    if len(raw) > MAX_REQUEST:
        raise ValueError('ECO request exceeds 64 KiB')
    request = parse_json(raw)
    if path and raw != canonical(request):
        raise ValueError('expected exact canonical ECO archive')
    return eco(args.root, args.base, args.ci_sha, request, branch=args.branch, sha256_pin=args.sha256)


def _work_pr(args: Any) -> Any:
    from ..work_pr import work_pr
    if args.publish is not None:
        from .. import release
        if not args.engine_root or not args.engine_sha:
            raise ValueError('publishing requires external --engine-root and --engine-sha')
        release.verify_engine(args.root, args.engine_root, args.engine_sha, args.ci_sha)
    return work_pr(
        args.root, args.node, args.base, args.ci_sha, args.candidates, args.sha256,
        branch=args.branch, publish=args.publish, head=args.head,
    )


def _search(args: Any) -> int:
    request = None
    if args.command != 'prepare' or args.charter:
        path = getattr(args, 'candidates', '-')
        if path != '-':
            require_external(args.root, Path(path))
        raw = sys.stdin.buffer.read(102401) if path == '-' else read_file(Path(path))
        if len(raw) > 102400:
            raise ValueError('search request exceeds 100 KiB')
        request = parse_json(raw)
    report = search(
        args.root, args.node, args.base, args.ci_sha, args.command, request,
        retry_sha=getattr(args, 'retry_sha256', None),
    )
    print(canonical(report).decode('utf-8'))
    return 1 if report.get('status') in ('exhausted', 'vetoed') else 0


def _review(args: Any) -> int:
    diagnostic = args.command == 'review' and args.dac_numerics
    if diagnostic and (args.mode != 'undine' or not args.json or args.submission or args.evidence or args.sha256):
        raise ValueError('--dac-numerics requires --mode undine --json and no submission or evidence')
    if args.command == 'epoch-init':
        # Only the exact, versioned packet in this checkout may be a compilation input.
        source = args.previous if args.previous.is_absolute() else args.root / args.previous
        expected = args.root / f'governance/knowledge/epoch_{args.epoch - 1:03}.json'
        if args.epoch <= 1 or source.absolute() != expected.absolute():
            raise ValueError('expected the preceding committed Epoch packet under governance/knowledge')
    submission = None
    if args.submission:
        data = sys.stdin.buffer.read(65537)
        if len(data) > 65536:
            raise ValueError('review submission exceeds 64 KiB')
        submission = parse_json(data)
    if args.mode == 'undine':
        if args.gate != HG1 or args.epoch != 1:
            raise ValueError('Undine supports only Epoch 1 Phase 0; no Work release or tapeout')
        from ..undine_phase0 import review
        report = review(
            args.root, args.ci_sha, args.engine_root, args.engine_sha, output=args.output,
            evidence=args.evidence, pin=args.sha256, submission=submission, dac_numerics=diagnostic,
        )
    else:
        if args.command == 'review' and any((args.output, args.evidence, args.sha256, args.engine_root, args.engine_sha)):
            raise ValueError('native options require explicit Undine mode')
        report = review_project(args.root, args.gate, args.epoch, ci_sha=args.ci_sha, submission=submission)
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(f'{args.mode.upper()} · {args.gate} · {report["status"]} · no checkpoint or transition')
        if 'measurement' in report:
            print('Phase 0 evidence:', report['measurement'])
        for issue in report['facts']['blockers']:
            print(issue)
    return 1 if report['status'] in ('blocked', 'vetoed') else 0


def register(
    parsers: dict[str, argparse.ArgumentParser],
    *,
    gate_check_fn: Callable[..., Any] = gate_check,
    work_receipt_fn: Callable[..., Any] = work_receipt,
) -> None:
    """Attach arguments and handlers for Mock and Undine/DAC legacy subcommands."""
    status = parsers['dag-status']
    status.set_defaults(handler=_status, mode='mock')
    status.add_argument('--dag', type=Path, default=Path('governance/dag.yaml'))
    status.add_argument('--snapshot', type=Path, required=True)
    status.add_argument('--passes', type=Path, help='latest mock pass records; defaults to none')
    status.add_argument('--json', action='store_true')

    gate = parsers['gate-check']
    gate.set_defaults(handler=_make_gate_handler(gate_check_fn))
    gate.add_argument('--mode', required=True, choices=['mock'])
    gate.add_argument('--root', type=Path, default=Path.cwd())
    gate.add_argument('--base', required=True, help='trusted base commit (40 lowercase hex digits)')
    gate.add_argument('--node', required=True)
    gate.add_argument('--fast', action='store_true', help='try unstaged DUT edits at tt; never create a receipt')
    gate.add_argument('--output', type=Path, help='new evidence directory outside the worktree')
    gate.add_argument('--json', action='store_true')

    receipt = parsers['work-receipt']
    receipt.set_defaults(handler=json_command, operation=_make_receipt_operation(work_receipt_fn))
    receipt.add_argument('--mode', required=True, choices=['mock'])
    receipt.add_argument('--root', type=Path, required=True)
    for arg in ('base', 'node', 'ci-sha'):
        receipt.add_argument('--' + arg, required=True)
    receipt.add_argument('--branch', action='store_true')
    receipt.add_argument('--json', action='store_true', required=True)

    ci = parsers['gate-ci']
    ci.set_defaults(handler=_ci)
    ci.add_argument('--mode', required=True, choices=['mock', 'undine'])
    ci.add_argument('--engine-sha', help='Undine: trusted engine commit from the reusable workflow')
    ci.add_argument('--output', type=Path, help='Undine: new external runner evidence directory')
    ci.add_argument('--root', type=Path, required=True)
    for ref in ('base', 'head', 'merge'):
        ci.add_argument('--' + ref, required=True, help=f'pull_request {ref} SHA (40 lowercase hex digits)')
    ci.add_argument('--json', action='store_true')
    ci.add_argument('--actions-receipt', action='store_true', help='runner only: emit the passing subject digest')

    hg1 = parsers['hg1-request']
    hg1.add_argument('--epoch', type=int, required=True)
    hg1.add_argument('--branch', action='store_true', help='create a local request ref only')

    observe = parsers['ci-verify']
    observe.add_argument('--repo', required=True)
    observe.add_argument('--pr', type=int, required=True)
    observe.add_argument('--head', required=True)
    observe.add_argument('--merge', required=True)
    observe.add_argument('--feedback', type=Path, help='optional subject-bound HG1 Reject draft, not a decision')

    intake = parsers['hg1-intake']
    intake.add_argument('--pi-run', type=Path, required=True)
    intake.add_argument('--pi-manifest-sha256', required=True)
    intake.add_argument('--evidence', type=Path, required=True)
    intake.add_argument('--pr', type=int, required=True)
    for ref in ('base', 'head', 'merge'):
        intake.add_argument('--' + ref, required=True)

    work = parsers['undine-work']
    operation = work.add_mutually_exclusive_group(required=True)
    operation.add_argument('--status', action='store_true')
    operation.add_argument('--output', type=Path)
    operation.add_argument('--receipt', type=Path, help='original external measurement directory')
    work.add_argument('--receipt-sha256')
    work.add_argument('--previous', help='compare dependency keys to a previous design commit with --status')
    work.add_argument('--pr', type=int)
    for ref in ('base', 'head', 'merge'):
        work.add_argument('--' + ref)

    for command, handler in ((hg1, _hg1_request), (observe, _observe), (intake, _enroll), (work, _undine_work)):
        command.set_defaults(handler=json_command, operation=handler)
        command.add_argument('--root', type=Path, required=True)
        command.add_argument('--ci-sha', required=True)
        command.add_argument('--mode', choices=['mock', 'undine'] if command in (hg1, observe) else ['undine'], required=True)
        command.add_argument('--engine-root', type=Path, required=command is not hg1)
        command.add_argument('--engine-sha', required=command is not hg1)
        command.add_argument('--json', action='store_true', required=True)
        if command is not hg1:
            command.add_argument('--repo-id', type=int, required=True)
        if command in (hg1, observe):
            command.add_argument('--base', required=True)
            command.add_argument('--submission', type=Path, required=command is hg1, help='external HG1Submission.json')
            command.add_argument('--sha256', required=command is hg1, help='trusted HG1 submission archive SHA-256')
            command.add_argument('--evidence', type=Path, help='Undine: original measurement directory')
            command.add_argument('--manifest-sha256', help='Undine: trusted measurement manifest pin')

    budget = parsers['budget-audit']
    budget.set_defaults(handler=_budget, mode='mock')
    budget.add_argument('--root', type=Path, default=Path.cwd())
    budget.add_argument('--json', action='store_true')
    budget.add_argument('--evidence-sha256', help='trusted gate-check evidence digest, required for saved bundles')
    event = budget.add_mutually_exclusive_group()
    event.add_argument('--gate', type=Path, help='replay a passing full Mock bundle at HEAD')
    event.add_argument('--exhausted', type=Path, help='diagnose a full, budget-only failed attempt at HEAD')

    eco_p = parsers['eco']
    eco_p.set_defaults(handler=json_command, operation=_eco)
    eco_p.add_argument('--request', required=True, help='canonical external ECO archive or - for dry-run stdin')
    eco_p.add_argument('--mode', required=True, choices=['mock'])
    eco_p.add_argument('--base', required=True, help='unchanged launch HEAD, not the search comparison base')
    eco_p.add_argument('--ci-sha', required=True)
    eco_p.add_argument('--root', type=Path, default=Path.cwd())
    eco_p.add_argument('--branch', action='store_true', help='create one local ECO proposal ref; no checkout or merge')
    eco_p.add_argument('--sha256', help='external archive SHA-256, required for --branch')
    eco_p.add_argument('--json', action='store_true', required=True)

    prepare = parsers['prepare']
    prepare.add_argument('--charter', action='store_true', help='check a bound SearchCharter on stdin')
    trial = parsers['try-design']
    trial.add_argument('--retry-sha256', help='prior retry digest from the host; required after turn one')
    select = parsers['select-winner']
    select.add_argument('--candidates', required=True, help='JSON file or - for stdin')

    work_pr_p = parsers['work-pr']
    work_pr_p.add_argument('--candidates', type=Path, required=True, help='external Pi candidates archive')
    work_pr_p.add_argument('--sha256', required=True, help='trusted archive SHA-256 from the Pi run')
    action = work_pr_p.add_mutually_exclusive_group()
    action.add_argument('--branch', action='store_true', help='create a new local Work branch only')
    action.add_argument('--publish', metavar='OWNER/REPO', help='create a private GitHub draft PR via gh api')
    work_pr_p.add_argument('--head', help='verified local Work commit, required with --publish')
    work_pr_p.add_argument('--engine-root', type=Path)
    work_pr_p.add_argument('--engine-sha')
    work_pr_p.set_defaults(handler=json_command, operation=_work_pr)

    for command in (prepare, trial, select):
        command.set_defaults(handler=_search)
    for command in (prepare, trial, select, work_pr_p):
        command.add_argument('--mode', choices=['mock'], required=True)
        command.add_argument('--ci-sha', required=True)
        command.add_argument('--node', required=True)
        command.add_argument('--base', required=True)
        command.add_argument('--root', type=Path, default=Path.cwd())
        command.add_argument('--json', action='store_true', required=True)

    review = parsers['review']
    review.add_argument('--gate', required=True, choices=(HG1, HG2))
    review.add_argument('--engine-root', type=Path, help='Undine: trusted external engine checkout')
    review.add_argument('--engine-sha', help='Undine: trusted engine revision')
    review.add_argument('--output', type=Path, help='Undine: new external measurement directory')
    review.add_argument('--dac-numerics', action='store_true', help='DAC solver controls only; no HG1 submission')
    review.add_argument('--evidence', type=Path, help='Undine submission: original measurement directory')
    review.add_argument('--sha256', help='Undine submission: trusted ReviewManifest digest')

    distill = parsers['distill']
    distill.add_argument('--extract', action='store_true', required=True)
    distill.set_defaults(gate=DISTILL)

    epoch_init = parsers['epoch-init']
    epoch_init.add_argument('--from', dest='previous', type=Path, required=True, help='preceding committed packet path')
    epoch_init.set_defaults(gate=HG1)

    for command in (review, distill, epoch_init):
        command.set_defaults(handler=_review)
        command.add_argument('--epoch', required=True, type=int)
        command.add_argument('--mode', choices=['mock', 'undine'] if command is review else ['mock'], required=True)
        command.add_argument('--root', type=Path, default=Path.cwd())
        command.add_argument('--ci-sha', help='externally trusted workflow revision')
        command.add_argument('--submission', action='store_true', help='read bound AI output as JSON from stdin')
        command.add_argument('--json', action='store_true')
