"""Oracle execution, HG1 freeze decisions, and HG2 signoff/dossier CLI subcommands."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

from prism_core.canonical import canonical
from ..documents import load_json, parse_json, read_file
from ..git_snapshot import require_external
from . import json_command


def _oracle_l1(args: Any) -> int:
    from ..git_snapshot import git
    from ..oracle_runner import run_l1_oracle
    rev = args.revision or git(args.root, 'rev-parse', 'HEAD').decode().strip()
    report = run_l1_oracle(args.root, rev, oracle_cmd=args.oracle_cmd, timeout=args.timeout)
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(f'ORACLE L1 · {report["commit_sha"][:12]} · blockers={report["measurement"]["blockers"]}')
    return 0 if not report['measurement']['blockers'] else 1


def _oracle_work(args: Any) -> int:
    from ..git_snapshot import git
    from ..oracle_runner import run_work_oracle
    cand = args.candidate or git(args.root, 'rev-parse', 'HEAD').decode().strip()
    patch_doc = None
    if args.patch is not None:
        if args.patch == '-':
            raw_patch = sys.stdin.buffer.read(524289)
        else:
            patch_path = Path(args.patch)
            require_external(args.root, patch_path)
            raw_patch = read_file(patch_path)
        if len(raw_patch) > 524288:
            raise ValueError('work_design_patch payload exceeds 512 KiB')
        patch_doc = parse_json(raw_patch)
    report = run_work_oracle(
        args.root,
        args.frozen,
        cand,
        args.work,
        repo_id=args.repo_id,
        allow_unfrozen_dry_run=args.dry_run_unfrozen,
        freeze_attestation=args.freeze_attestation,
        expected_oracle_sha256=args.oracle_sha256,
        trial_ledger=args.trial_ledger,
        budget_ledger=args.budget_ledger,
        artifacts_out=args.artifacts_out,
        timeout=args.timeout,
        patch=patch_doc,
    )
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(f'ORACLE WORK · {args.work}: {report["gate"]["result"]} · margins={report["gate"]["margins"]}')
    cbs = report.get('compute_budget_status') or {}
    if bool(cbs.get('hard_stop')) or cbs.get('status') in ('STOP', 'UNVERIFIED'):
        return 2
    return 0 if report['gate']['result'] == 'Pass' else 1


def _oracle_dag(args: Any) -> int:
    from ..git_snapshot import git
    from ..oracle_runner import run_chip_dag, run_chip_pr_ci
    if args.pr_merge:
        if args.amendments_folder or args.expected_signer_fingerprint or args.amended_oracle_revision:
            raise ValueError(
                '--pr-merge does not support --amendments-folder, --expected-signer-fingerprint, or --amended-oracle-revision'
            )
        if not args.candidate:
            raise ValueError('--pr-merge requires explicit --candidate <HEAD_SHA>')
        ci_rep = run_chip_pr_ci(
            args.root,
            args.frozen,
            args.candidate,
            args.pr_merge,
            max_workers=args.workers,
            timeout=args.timeout,
            scheduler=args.scheduler,
        )
        if args.json:
            print(canonical(ci_rep).decode('utf-8'))
        else:
            print(f'ORACLE PR CI · {ci_rep["phase"]} · {ci_rep["result"]}')
        return 0 if ci_rep['result'] == 'Pass' else 1

    from ..progress import resolve_default_progress_path
    cand = args.candidate or git(args.root, 'rev-parse', 'HEAD').decode().strip()
    if cand == args.frozen:
        from ..i18n import tr
        print(tr('measure.no_change'), file=sys.stderr)
    eff_progress = args.progress_out if args.progress_out is not None else resolve_default_progress_path(args.root)
    report = run_chip_dag(
        args.root,
        args.frozen,
        cand,
        repo_id=args.repo_id,
        allow_unfrozen_dry_run=args.dry_run_unfrozen,
        freeze_attestation=args.freeze_attestation,
        status_only=args.status_only,
        receipts_in=args.receipts_in,
        receipts_out=args.receipts_out,
        trial_ledger=args.trial_ledger,
        budget_ledger=args.budget_ledger,
        artifacts_out=args.artifacts_out,
        meso_propose=not args.no_meso,
        max_workers=args.workers,
        timeout=args.timeout,
        scheduler=args.scheduler,
        progress_out=eff_progress,
        amendments_folder=args.amendments_folder,
        expected_signer_fingerprint=args.expected_signer_fingerprint,
        amended_oracle_revision=args.amended_oracle_revision,
    )
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(
            f'ORACLE DAG · executed={report["executed_works"]} · reused={report["reused_works"]} '
            f'· failed={list(report["failed_works"])}'
        )
    if args.status_only:
        return 0
    from prism_core.chip_dag import evaluate_dag_completion
    from prism_core.dag import compile_dag
    from ..documents import parse_dag
    from ..git_snapshot import Revision
    frozen_files = Revision.at(args.root, args.frozen).read_head()
    dag_nodes_def = compile_dag(parse_dag(frozen_files['governance/dag.yaml']))
    comp = evaluate_dag_completion(report, dag_nodes_def=dag_nodes_def, status_only=False)
    if comp['compute_budget_stopped']:
        return 2
    return 0 if comp['passed'] else 1


def _decision(args: Any) -> Any:
    from .. import gate_card
    if args.serve_card:
        return gate_card.serve(args)
    if args.request_card is not None:
        return gate_card.request(args)
    from ..approval import FREEZE_ATTESTATION_DEFAULT_TTL_SEC, decide
    result = decide(
        args.root,
        args.repo_id,
        args.engine_root,
        args.engine_sha,
        args.ci_sha,
        activate=args.activate,
        status=args.status,
        export_response=args.export_response,
        latest=args.latest,
        mode=args.mode,
        commit=getattr(args, 'commit', None),
        prepare_freeze_attestation_path=getattr(args, 'prepare_freeze_attestation', None),
        export_freeze_attestation_path=getattr(args, 'export_freeze_attestation', None),
        freeze_attestation_out=getattr(args, 'freeze_attestation_out', None),
        strict_attestation_assertion_path=getattr(args, 'strict_attestation_assertion', None),
        attestation_issued_at=getattr(args, 'attestation_issued_at', None),
        attestation_ttl_sec=getattr(args, 'attestation_ttl_sec', FREEZE_ATTESTATION_DEFAULT_TTL_SEC),
    )
    return _activated(result, args)


def _activated(result, args):
    if (getattr(args, 'activate', False) and getattr(args, 'mode', None) == 'chip'
            and isinstance(result, dict) and result.get('g1_frozen') is True):
        from ..i18n import tr
        print(tr('measure.after_freeze'), file=sys.stderr)
    return result


def _trustful(args: Any) -> Any:
    from ..trustful import run
    return _activated(run(args), args)


def _hg2_layer0(args: Any) -> int:
    from ..hg2_chip import build_layer0_from_dag
    report = build_layer0_from_dag(
        args.root,
        args.dag_report,
        args.hg1_manifest,
        revision=args.revision,
        candidate_id=args.candidate_id,
        ci_run_id=args.ci_run_id,
        artifacts_dir=args.artifacts_dir,
        trial_ledger=args.trial_ledger,
        budget_ledger=args.budget_ledger,
        allow_reused_receipts=bool(args.allow_reused_receipts),
        amendments_folder=args.amendments_folder,
        expected_signer_fingerprint=args.expected_signer_fingerprint,
        amended_oracle_revision=args.audit_oracle_revision,
        output_path=args.output,
    )
    if args.reacquire_out is not None or args.prior_holds is not None:
        from ..evidence_reacquire import attach_layer0_reacquisition
        attach_layer0_reacquisition(
            report,
            root=args.root,
            dag_report_path=args.dag_report,
            hg1_manifest_path=args.hg1_manifest,
            artifacts_dir=args.artifacts_dir,
            allow_reused_receipts=bool(args.allow_reused_receipts),
            amendments_folder=args.amendments_folder,
            expected_signer_fingerprint=args.expected_signer_fingerprint,
            amended_oracle_revision=args.audit_oracle_revision,
            reacquire_out=args.reacquire_out,
            prior_holds_path=args.prior_holds,
        )
    from ..chip_inspection import package_review
    package_review(args, report)
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(
            f'HG2 LAYER0 · {report["layer0"]["candidate_id"]} · '
            f'all_can_tapeout={report["all_can_tapeout"]} · sha256={report["layer0_sha256"][:12]}'
        )
    return 0 if report['all_can_tapeout'] else 1


def _hg2_decision(args: Any) -> Any:
    from .. import hg2_chip
    # RB3-01 / RC3-01: Official hg2-decision ALWAYS enforces Gate-authoritative fresh verification.
    dag_kw = {
        'dag_report_path': args.dag_report,
        'hg1_manifest_path': args.hg1_manifest,
        'verify_fresh': True,
        'budget_ledger': args.budget_ledger,
        'trial_ledger': args.trial_ledger,
        'fresh_receipt_path': args.fresh_receipt,
        'write_fresh_receipt_path': args.write_fresh_receipt,
        'expected_signer_fingerprint': args.expected_signer_fingerprint,
        'amendments_folder': args.amendments_folder,
        'expected_amendment_signer_fingerprint': args.expected_amendment_signer_fingerprint,
        'amended_oracle_revision': args.amended_oracle_revision,
    }
    if args.inspect:
        return hg2_chip.inspect_hg2(
            args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
            layer0_path=args.layer0, audit_path=args.audit,
            models_path=args.models, hg2_manifest_path=args.hg2_manifest,
            hg1_commit=args.hg1_commit, artifacts_dir=args.artifacts_dir, **dag_kw,
        )
    if args.verify_preship:
        return hg2_chip.verify_preship(
            args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
            layer0_path=args.layer0, audit_path=args.audit,
            models_path=args.models, hg2_manifest_path=args.hg2_manifest,
            hg1_commit=args.hg1_commit, artifacts_dir=args.artifacts_dir, **dag_kw,
        )
    if args.prepare_challenge:
        if not args.confirm_subject:
            raise ValueError('--prepare-challenge requires --confirm-subject <subject_sha256>')
        return hg2_chip.prepare_strict_challenge(
            args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
            layer0_path=args.layer0, audit_path=args.audit,
            models_path=args.models, hg2_manifest_path=args.hg2_manifest,
            human_decision=args.prepare_challenge, confirm_subject=args.confirm_subject,
            accepted_waivers=tuple(args.accept_waiver or ()),
            override_reviewer_block=bool(args.override_reviewer_block),
            override_reason=args.override_reason or '',
            pivot_counterexample=bool(args.pivot_counterexample),
            hg1_commit=args.hg1_commit, artifacts_dir=args.artifacts_dir,
            ttl_sec=args.ttl_sec, **dag_kw,
        )
    if not args.confirm_subject:
        raise ValueError('--decision requires --confirm-subject <subject_sha256>')
    return hg2_chip.record(
        args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
        layer0_path=args.layer0, audit_path=args.audit,
        models_path=args.models, hg2_manifest_path=args.hg2_manifest,
        human_decision=args.decision, confirm_subject=args.confirm_subject,
        accepted_waivers=tuple(args.accept_waiver or ()),
        override_reviewer_block=bool(args.override_reviewer_block),
        override_reason=args.override_reason or '',
        pivot_counterexample=bool(args.pivot_counterexample),
        hg1_commit=args.hg1_commit, artifacts_dir=args.artifacts_dir,
        webauthn_assertion_path=args.webauthn_assertion,
        challenge_sha256=args.challenge_sha256, **dag_kw,
    )


def _hg2_dossier(args: Any) -> int:
    from prism_core.canonical import digest
    from prism_core.hg2_dossier import bind_signoff_state, build_manifest
    from prism_core.knowledge import extract_bayesian_priors, extract_compiled_guards
    from ..brief import hg2_dossier, hg2_reviewer_audit
    from ..documents import parse_json, publish
    from ..review_sheet import (
        compile_review_html,
        evaluate_signoff_ssot,
        hg2_review_md,
        render_margin_heatmap_svg,
        render_uncertainty_regret_svg,
    )
    from ..trial_ledger import load_trial_ledger, project_trials_for_graph

    layer0 = load_json(args.layer0)
    if args.audit.is_dir():
        from .. import intake
        run = intake.controller_records(args.audit, intake.controller())
        audit = parse_json(run['result.json'])['report']['audit']
    else:
        audit = load_json(args.audit)
    models_doc = load_json(args.models)
    models = models_doc['models'] if isinstance(models_doc, dict) and 'models' in models_doc else models_doc
    priors = load_json(args.bayesian_priors) if getattr(args, 'bayesian_priors', None) is not None else None
    manifest = build_manifest(layer0, audit, models)
    verified_notes = None
    if getattr(args, 'review_notes', None) is not None:
        from ..review_links import verify_review_notes_cli
        try:
            verified_notes = verify_review_notes_cli(Path(args.review_notes), manifest)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'[--review-notes] {exc}') from exc
    trials = None
    if args.trial_ledger is not None:
        records = load_trial_ledger(args.trial_ledger)
        wt_ref = str(layer0.get('worktree_ref') or '').strip()
        wt_tail = wt_ref.rsplit('@', 1)[-1].strip() if '@' in wt_ref else wt_ref
        cur_commit = wt_tail if len(wt_tail) == 40 and all(c in '0123456789abcdef' for c in wt_tail) else ''
        l0_epoch = int((layer0.get('parent_hg1') or {}).get('epoch', 1))
        trials = project_trials_for_graph(
            records,
            current_candidate_id=manifest['candidate_id'],
            current_candidate_commit=cur_commit,
            epoch=l0_epoch,
        )
    ssot = evaluate_signoff_ssot(manifest, audit, trials=trials, bayesian_priors=priors)
    manifest = bind_signoff_state(manifest, ssot)
    svg_map: dict[str, str] = {}
    from ..review_figures import figures
    from ..review_sheet import render_schematic_svg
    presentation = figures(manifest, ssot, svg_map, render_schematic_svg)
    if 'hg2_margin_dashboard.svg' not in svg_map and ssot.get('derived_scorecard'):
        svg_map['hg2_margin_dashboard.svg'] = render_margin_heatmap_svg(ssot['derived_scorecard'])
    lp_traj = ssot['loop_posterior'].get('uncertainty_trajectory') or []
    if 'hg2_uncertainty_regret.svg' not in svg_map and len(lp_traj) >= 2:
        svg_map['hg2_uncertainty_regret.svg'] = render_uncertainty_regret_svg(ssot['loop_posterior'])

    compiled_guards = extract_compiled_guards(ssot['evidence_graph'])
    next_priors = extract_bayesian_priors(ssot['evidence_graph'])
    audit_md = hg2_reviewer_audit(manifest, audit, ssot=ssot)
    dossier_md = hg2_dossier(manifest, audit, ssot=ssot)
    review_md = hg2_review_md(manifest, audit, trials=trials, ssot=ssot, **presentation)
    from ..review_layout import compose
    review_md = compose(ssot, manifest, review_md, svg_map, audit=audit,
                        review_notes=None if verified_notes is not None else getattr(args, 'review_notes', None),
                        verified_review_notes=verified_notes,
                        previous_dossier=getattr(args, 'previous_dossier', None),
                        hg1_dossier=getattr(args, 'hg1_dossier', None))
    ssot['visuals'] = svg_map
    ssot['dossier_detail'] = dossier_md
    review_html = compile_review_html(
        f'[HG2] Pre-Tapeout Signoff Review · {manifest["project"]}',
        review_md,
        svg_map,
        manifest,
        ssot=ssot,
    )
    if args.output is not None:
        out_files = {
            'hg2_manifest.json': canonical(manifest),
            'evidence_graph.json': canonical(ssot['evidence_graph']),
            'loop_posterior.json': canonical(ssot['loop_posterior']),
            'macro_compiled_guards.json': canonical(compiled_guards),
            'bayesian_priors.json': canonical(next_priors),
            'REVIEWER_AUDIT.md': audit_md.encode('utf-8'),
            'HG2_DOSSIER.md': dossier_md.encode('utf-8'),
            'HG2_REVIEW.md': review_md.encode('utf-8'),
            'hg2_review.html': review_html.encode('utf-8'),
        }
        publish(args.output, out_files)
        vis_files = {svg_name: svg_body.encode('utf-8') for svg_name, svg_body in sorted(svg_map.items()) if svg_body}
        if vis_files:
            publish(args.output / 'visuals', vis_files)
    if args.progress_out is not None:
        from ..progress import emit_hg2_dossier_progress
        emit_hg2_dossier_progress(
            args.progress_out,
            manifest=manifest,
            ssot=ssot,
            audit_md=audit_md,
            review_md=review_md,
            trials=trials,
        )
    payload = {
        'manifest': manifest,
        'manifest_sha256': digest(manifest),
        'escalation_state': manifest['escalation_state'],
        'tapeout_allowed': ssot['tapeout_allowed'],
        'recommended_loop_transition': ssot['loop_posterior']['decision']['recommended_transition'],
        'required_waiver_ids': manifest['required_waiver_ids'],
        'can_promote': False,
        'can_approve_from_file': False,
    }
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(
            ssot['reader']['status'] + ' · ' +
            f'HG2 DOSSIER · {manifest["candidate_id"]} · {manifest["escalation_state"]} · '
            f'waivers={manifest["required_waiver_ids"]}'
        )
    return 0 if (manifest['escalation_state'] in ('READY_FOR_HUMAN', 'READY_WITH_WAIVERS') and ssot['tapeout_allowed']) else 1


def _oracle_amend(args: Any) -> int:
    from prism_core.dag import compile_dag
    from prism_core.plan import PLAN_PATH
    from ..documents import parse_dag, parse_json
    from ..git_snapshot import Revision, require_external
    from ..oracle_amendment_runner import approve_oracle_amendment, load_verified_amendments

    root_path = args.root.resolve(strict=True)
    require_external(root_path, args.folder)
    if args.action in ('prepare', 'stage'):
        from ..oracle_amendment_runner import _assert_human_owner_operator, amendment_signer_fingerprint
        from ..verification_release import export
        _assert_human_owner_operator()
        if args.action == 'prepare':
            print(canonical(dict(signer_sha256=amendment_signer_fingerprint(args.folder))).decode())
            return 0
        if not (args.frozen_commit and args.hg1_manifest and args.release_out):
            raise ValueError('stage requires --frozen-commit, --hg1-manifest and --release-out')
        require_external(root_path, args.hg1_manifest)
        manifest = load_json(args.hg1_manifest)
        row = export(root_path, args.frozen_commit, args.amended_oracle_revision or args.frozen_commit,
                     args.folder, args.release_out, manifest['g1_measurement'], args.previous_release,
                     hg1_manifest=manifest)
        print(canonical(row).decode())
        return 0 if row['qualified'] else 1

    if args.action == 'list':
        from prism_core.canonical import digest
        recs = load_verified_amendments(
            args.folder,
            frozen_commit=args.frozen_commit,
            epoch=args.epoch,
            expected_signer_fingerprint=args.expected_signer_fingerprint,
        )
        out: dict[str, Any] = {
            'schema': 'prism.oracle-amendment-list/v1',
            'count': len(recs),
            'amendments': recs,
            'record_sha256': [digest(r) for r in recs],
            'history': load_verified_amendments(
                args.folder, frozen_commit=args.frozen_commit, epoch=args.epoch, history=True,
                expected_signer_fingerprint=args.expected_signer_fingerprint),
            'can_promote': False,
            'can_approve_from_file': False,
        }
        if args.json:
            print(canonical(out).decode('utf-8'))
        else:
            print(f'ORACLE AMENDMENTS · count={len(recs)}')
        return 0

    if args.amendment is None:
        raise ValueError('oracle-amend approve requires --amendment <path>')
    require_external(root_path, args.amendment)
    proposal = load_json(args.amendment)
    if proposal.get('schema') == 'prism.cancel-pending-amendment/v1':
        from ..verification_release import cancel_pending
        if set(proposal) != {'schema', 'frozen_commit', 'cancelled_sha256', 'reason'} or not isinstance(proposal['reason'], str):
            raise ValueError('invalid cancellation proposal')
        cancelled = cancel_pending(root_path, args.folder, proposal['frozen_commit'],
                                   proposal['cancelled_sha256'], proposal['reason'])
        print(canonical(cancelled).decode())
        return 0
    frozen_commit = str(proposal.get('frozen_commit') or '')
    dag_nodes = None
    frozen_plan = None
    current = None
    if len(frozen_commit) == 40:
        files = Revision.at(root_path, frozen_commit).read_head()
        if 'governance/dag.yaml' in files:
            dag_nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
        if PLAN_PATH in files:
            frozen_plan = parse_json(files[PLAN_PATH])
            if 'design_contract' in frozen_plan:
                from ..verification_release import resolve
                current = resolve(root_path, files, frozen_commit, folder=args.folder,
                                  fingerprint=args.expected_signer_fingerprint, for_amendment=True)
                frozen_plan = parse_json(current['files'][PLAN_PATH])
                if proposal.get('base_oracle_tree_sha256') != current['record']['oracle_tree_sha256']:
                    raise ValueError('stale amendment base')
    new_plan_doc = None
    if args.new_plan is not None:
        require_external(root_path, args.new_plan)
        new_plan_doc = load_json(args.new_plan)
    if current is not None:
        from ..release_qualification import preflight
        from ..verification_release import _transition, anchor
        preflight(root_path, current, proposal, new_plan_doc, args.amended_oracle_revision, dag_nodes, _transition)
        args.expected_signer_fingerprint = anchor(frozen_plan)[1]
    rec = approve_oracle_amendment(
        args.folder,
        proposal,
        dag_nodes=dag_nodes,
        plan=frozen_plan,
        base_plan=frozen_plan,
        new_plan=new_plan_doc,
        expected_signer_fingerprint=args.expected_signer_fingerprint,
    )
    out_app: dict[str, Any] = {
        'schema': 'prism.oracle-amendment-approved/v1',
        'record': rec,
        'can_promote': False,
        'can_approve_from_file': False,
    }
    if args.json:
        print(canonical(out_app).decode('utf-8'))
    else:
        print(f'ORACLE AMENDMENT APPROVED · {rec["amendment_id"]} · stale={rec["stale_nodes"]}')
    return 0


def register(parsers: dict[str, argparse.ArgumentParser]) -> None:
    """Attach arguments and handlers for oracle-*, hg1-decision/trustful, and hg2-* subcommands."""
    decision = parsers['hg1-decision']
    action = decision.add_mutually_exclusive_group()
    action.add_argument('--serve-card', action='store_true', help='serve a single verified foreground card to Pi')
    action.add_argument('--request-card', type=int, metavar='UID', help='request a foreground card from the operator UID')
    action.add_argument('--activate', action='store_true', help='create the external G1 binding after manual merge')
    action.add_argument('--status', action='store_true', help='revalidate an existing G1 binding')
    action.add_argument('--latest', action='store_true', help='verify history and show the last ruling without activating it')
    action.add_argument('--export-response', type=Path, help='write latest verified response to a new external file')
    action.add_argument(
        '--prepare-freeze-attestation',
        type=Path,
        help='chip mode (Gate, Strict YubiKey Phase 1): compute deterministic WebAuthn challenge for freeze attestation export',
    )
    action.add_argument(
        '--export-freeze-attestation',
        type=Path,
        help='chip mode (Gate): export a signed read-only HG1 Freeze attestation for Worker verification',
    )
    decision.add_argument(
        '--commit',
        help='chip mode --activate/--status/--prepare-freeze-attestation/--export-freeze-attestation: target frozen Git commit SHA (default: HEAD)',
    )
    decision.add_argument(
        '--freeze-attestation-out',
        type=Path,
        help='chip mode --activate: also export a signed read-only HG1 Freeze attestation to this external path',
    )
    decision.add_argument(
        '--strict-attestation-assertion',
        type=Path,
        help='chip mode (Strict YubiKey Phase 2): external WebAuthn assertion JSON bound to challenge from --prepare-freeze-attestation',
    )
    decision.add_argument(
        '--attestation-issued-at',
        type=int,
        default=None,
        help='chip mode (Strict YubiKey): exact unix timestamp from --prepare-freeze-attestation for Phase 2 binding',
    )
    decision.add_argument(
        '--attestation-ttl-sec',
        type=int,
        default=7 * 86_400,
        help='chip mode: freeze attestation TTL in seconds (60..2592000, default 604800)',
    )

    trustful = parsers['hg1-trustful']
    signing = trustful.add_mutually_exclusive_group(required=True)
    signing.add_argument('--register', action='store_true', help='new repository only, cannot replace Strict')
    signing.add_argument(
        '--inspect',
        action='store_true',
        help='chip mode: read-only inspection of HG1 subject_sha256 and approval card',
    )
    signing.add_argument('--checkpoint-run', type=Path, help='completed foreground Pi run to confirm')
    signing.add_argument(
        '--decision',
        choices=('Approve', 'Reject'),
        help='chat-delegated trustful decision (requires --confirm-subject)',
    )
    signing.add_argument('--activate', action='store_true', help='chip mode: activate an approved v1 HG1 Freeze into the Personal ledger')
    signing.add_argument('--latest', action='store_true', help='verify Personal ledger history and show the latest HG1 ruling')
    signing.add_argument('--revoke', action='store_true', help='confirm revocation of the latest approval')
    for option in ('repo', 'approver'):
        trustful.add_argument('--' + option, help='required only with --register')
    trustful.add_argument('--commit', help='chip mode --activate: target frozen Git commit SHA (default: HEAD)')
    trustful.add_argument(
        '--freeze-attestation-out',
        type=Path,
        help='chip mode --activate: export a signed read-only HG1 Freeze attestation for Worker verification',
    )
    trustful.add_argument('--confirm-register', action='store_true', help='non-interactive confirmation for --register in trustful mode')
    trustful.add_argument('--confirm-subject', help='expected HG1 subject_sha256 for non-interactive Approve/Reject in trustful mode')
    trustful.add_argument('--accept-review-dissent', help='accept the combined HG1 digest for owner assumptions and dissent, or the dissent digest alone when no assumptions remain with --confirm-subject')
    trustful.add_argument('--confirm-repo-id', type=int, help='expected repository ID for non-interactive --revoke in trustful mode')
    trustful.add_argument('--reason', help='Reject理由 (required with non-interactive Reject)')
    trustful.add_argument('--constraints', help='追加制約 (required with non-interactive Reject)')
    trustful.add_argument('--hints', help='方針ヒント (required with non-interactive Reject)')
    trustful.add_argument('--l1-report', type=Path, help='chip mode: external oracle-l1 JSON report')
    trustful.add_argument('--ralplan', type=Path, help='chip mode: external REVIEW_COMPLETE ralplan.json')
    trustful.add_argument('--hg1-manifest', type=Path, help='chip mode: external hg1_manifest.json')
    trustful.add_argument('--intent', type=Path, help='chip mode: optional external IntentSpec JSON')
    trustful.add_argument('--epoch-handoff', type=Path, help='chip mode: optional Epoch 1 -> 2 handoff JSON from prism epoch-transition')
    trustful.add_argument('--skip-interview', action='store_true', help='chip mode: verify without prism-interview')

    for command, handler in ((decision, _decision), (trustful, _trustful)):
        command.set_defaults(handler=json_command, operation=handler)
        command.add_argument('--root', type=Path, required=True)
        command.add_argument('--ci-sha', required=True)
        command.add_argument('--mode', choices=['undine', 'chip'], required=True)
        command.add_argument('--engine-root', type=Path, required=True)
        command.add_argument('--engine-sha', required=True)
        command.add_argument('--json', action='store_true', required=True)
        command.add_argument('--repo-id', type=int, required=True)

    o_l1 = parsers['oracle-l1']
    o_l1.add_argument('--root', type=Path, default=Path.cwd())
    o_l1.add_argument('--revision', help='Git commit SHA (default: HEAD)')
    o_l1.add_argument('--oracle-cmd', default='verify/run_l1.py')
    o_l1.add_argument('--timeout', type=int, default=120)
    o_l1.add_argument('--json', action='store_true')
    o_l1.set_defaults(handler=_oracle_l1)

    o_work = parsers['oracle-work']
    o_work.add_argument('--root', type=Path, default=Path.cwd())
    o_work.add_argument('--frozen', required=True, help='HG1-frozen Git commit SHA')
    o_work.add_argument('--candidate', help='Work candidate Git commit SHA (default: HEAD)')
    o_work.add_argument('--work', required=True, help='Work node ID (e.g. W_analog)')
    o_work.add_argument('--repo-id', type=int, help='Personal ledger repository ID for verified HG1 Freeze')
    o_work.add_argument(
        '--freeze-attestation',
        type=Path,
        help='Gate-signed read-only HG1 Freeze attestation JSON for isolated Worker verification',
    )
    o_work.add_argument(
        '--dry-run-unfrozen',
        action='store_true',
        help='diagnostic-only local run without HG1 Freeze (sets work_released=false)',
    )
    o_work.add_argument('--oracle-sha256', help='expected HG1-frozen verify/ tree SHA-256')
    o_work.add_argument('--trial-ledger', type=Path, help='external JSONL Trial Ledger path outside chip repo')
    o_work.add_argument('--budget-ledger', type=Path, help='external authenticated attempt ledger path outside chip repo')
    o_work.add_argument(
        '--artifacts-out',
        type=Path,
        help='external directory outside chip repo to archive $PRISM_ARTIFACTS_DIR files with SHA-256 verification',
    )
    o_work.add_argument(
        '--patch',
        help='optional work_design_patch JSON file (outside chip repo) or - for stdin; materializes an unreferenced isolated commit on top of --candidate',
    )
    o_work.add_argument('--timeout', type=int, default=None, help='override oracle timeout in seconds (defaults to plan.json timeouts.oracle_sec or 120)')
    o_work.add_argument('--json', action='store_true')
    o_work.set_defaults(handler=_oracle_work)

    o_dag = parsers['oracle-dag']
    o_dag.add_argument('--root', type=Path, default=Path.cwd())
    o_dag.add_argument('--frozen', required=True, help='HG1-frozen Git commit SHA (or PR base SHA)')
    o_dag.add_argument('--candidate', help='Work candidate Git commit SHA (default: HEAD)')
    o_dag.add_argument('--pr-merge', help='PR test-merge commit SHA for Reusable CI verification')
    o_dag.add_argument('--repo-id', type=int, help='Personal ledger repository ID for verified HG1 Freeze')
    o_dag.add_argument(
        '--freeze-attestation',
        type=Path,
        help='Gate-signed read-only HG1 Freeze attestation JSON for isolated Worker verification',
    )
    o_dag.add_argument(
        '--dry-run-unfrozen',
        action='store_true',
        help='diagnostic-only local run without HG1 Freeze (sets work_released=false)',
    )
    o_dag.add_argument('--status-only', action='store_true', help='inspect Merkle DAG validity without running oracles')
    o_dag.add_argument('--receipts-in', type=Path, help='external Work receipts JSON for Merkle Early Cutoff')
    o_dag.add_argument('--receipts-out', type=Path, help='external output path for updated Work receipts JSON')
    o_dag.add_argument('--trial-ledger', type=Path, help='external JSONL Trial Ledger path outside chip repo')
    o_dag.add_argument('--budget-ledger', type=Path, help='external authenticated attempt ledger path outside chip repo')
    o_dag.add_argument(
        '--artifacts-out',
        type=Path,
        help='external directory outside chip repo to archive $PRISM_ARTIFACTS_DIR files and artifact_manifest.json',
    )
    o_dag.add_argument('--no-meso', action='store_true', help='disable automatic Meso Level-1 transfer proposals')
    o_dag.add_argument(
        '--scheduler',
        choices=('frontier', 'wave'),
        default='frontier',
        help='Work scheduling engine: dynamic dependency-frontier (default) or synchronous wave',
    )
    o_dag.add_argument('--workers', type=int, default=4, help='parallel Work execution width (1-8)')
    o_dag.add_argument('--timeout', type=int, default=None, help='override oracle timeout in seconds (defaults to plan.json timeouts.oracle_sec or 120)')
    o_dag.add_argument(
        '--progress-out',
        type=Path,
        help='external JSON path updated atomically on each DAG/Work transition for live dashboard',
    )
    o_dag.add_argument('--amendments-folder', type=Path, help='optional external folder with owner-signed oracle_amendments.json ledger (K-51)')
    o_dag.add_argument('--expected-signer-fingerprint', help='pinned SHA-256 fingerprint of owner amendment signer key (required with --amendments-folder)')
    o_dag.add_argument('--amended-oracle-revision', help='optional Git commit SHA whose verify/ tree matches the latest approved amendment')
    o_dag.add_argument('--json', action='store_true')
    o_dag.set_defaults(handler=_oracle_dag)

    h2_l0 = parsers['hg2-layer0']
    h2_l0.add_argument('--root', type=Path, default=Path.cwd())
    h2_l0.add_argument('--dag-report', type=Path, required=True, help='external JSON output from prism oracle-dag --json')
    h2_l0.add_argument('--hg1-manifest', type=Path, required=True, help='external hg1_manifest.json from HG1 freeze')
    h2_l0.add_argument('--revision', help='HG1-frozen Git commit SHA (defaults to dag-report frozen_commit)')
    h2_l0.add_argument('--candidate-id', help='candidate identifier (defaults to cand-<commit[:12]>)')
    h2_l0.add_argument('--ci-run-id', help='CI run identifier (defaults to oracle-dag-<commit[:12]>)')
    h2_l0.add_argument('--artifacts-dir', type=Path, help='optional external --artifacts-out dir to re-hash and bind')
    h2_l0.add_argument('--trial-ledger', type=Path, help='optional external JSONL Trial Ledger for attempt count')
    h2_l0.add_argument('--budget-ledger', type=Path, help='optional external authenticated attempt ledger path')
    h2_l0.add_argument('--allow-reused-receipts', action='store_true', help='diagnostic-only: allow reused unsigned receipts in Layer-0 signoff')
    h2_l0.add_argument('--amendments-folder', type=Path, help='optional external folder with owner-signed oracle_amendments.json ledger')
    h2_l0.add_argument('--expected-signer-fingerprint', help='pinned SHA-256 fingerprint of owner amendment signer key (required with --amendments-folder)')
    h2_l0.add_argument('--audit-request-out', type=Path, help='create a private review request outside the repo, without sending it')
    h2_l0.add_argument('--audit-source', action='append', help='disclosable verify/ or governance/ source (optional #symbol or :Lstart-Lend excerpt), repeatable')
    h2_l0.add_argument('--audit-engine-sha', help='pinned running Engine for the review request')
    h2_l0.add_argument('--audit-oracle-revision', help='approved revision if the verifier was amended')
    h2_l0.add_argument('--inspection-out', type=Path, help='new external directory for read-only schematic and GDS copies')
    h2_l0.add_argument('--reacquire-out', type=Path, help='optional external JSON path for deterministic obligation reacquisition and hold closure results')
    h2_l0.add_argument('--prior-holds', type=Path, help='optional external JSON path with prior obligation/hold statuses (and optional new_finding_ids) for deterministic transition')
    h2_l0.add_argument('--output', type=Path, help='optional external output path for Layer-0 JSON')
    h2_l0.add_argument('--json', action='store_true')
    h2_l0.set_defaults(handler=_hg2_layer0)

    h2_dec = parsers['hg2-decision']
    h2_dec.set_defaults(handler=json_command, operation=_hg2_decision)
    h2_act = h2_dec.add_mutually_exclusive_group(required=True)
    h2_act.add_argument('--inspect', action='store_true', help='read-only preflight, manifest rebuild, and subject_sha256')
    h2_act.add_argument(
        '--prepare-challenge',
        choices=('APPROVE_TAPEOUT', 'REJECT_TO_ITERATE', 'SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1', 'ABORT_PROJECT'),
        help='Strict YubiKey Phase 1: persist a single-use challenge for the given decision and emit challenge_sha256',
    )
    h2_act.add_argument(
        '--decision',
        choices=('APPROVE_TAPEOUT', 'REJECT_TO_ITERATE', 'SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1', 'ABORT_PROJECT'),
        help='sign and record a sovereign Layer-2 HG2 decision into the Personal ledger',
    )
    h2_act.add_argument('--verify-preship', action='store_true', help='post-signing pre-ship verification')
    h2_dec.add_argument('--mode', choices=['chip'], required=True)
    h2_dec.add_argument('--root', type=Path, required=True)
    h2_dec.add_argument('--repo-id', type=int, required=True)
    h2_dec.add_argument('--engine-root', type=Path, required=True)
    h2_dec.add_argument('--engine-sha', required=True)
    h2_dec.add_argument('--ci-sha', required=True)
    h2_dec.add_argument('--layer0', type=Path, required=True, help='external Layer-0 signoff JSON')
    h2_dec.add_argument('--audit', type=Path, required=True, help='external Reviewer audit JSON or original foreground Pi run directory (required for a design contract)')
    h2_dec.add_argument('--models', type=Path, required=True, help='external prism.json or models JSON')
    h2_dec.add_argument('--hg2-manifest', type=Path, required=True, help='external hg2_manifest.json from hg2-dossier')
    h2_dec.add_argument('--hg1-commit', help='optional HG1-frozen Git commit SHA (defaults to active freeze)')
    h2_dec.add_argument('--artifacts-dir', type=Path, help='optional external --artifacts-out dir to re-hash on disk')
    h2_dec.add_argument(
        '--verify-fresh',
        action='store_true',
        default=True,
        help='Gate-authoritative verification (always enforced): re-execute oracle-dag freshly from frozen+candidate commits (receipts_in=None)',
    )
    h2_dec.add_argument(
        '--dag-report',
        type=Path,
        help='optional auxiliary oracle-dag JSON for additional exact Layer-0 cross-check (never replaces mandatory fresh Gate execution)',
    )
    h2_dec.add_argument('--hg1-manifest', type=Path, help='HG1 manifest JSON required for Gate fresh verification')
    h2_dec.add_argument('--budget-ledger', type=Path, help='external authenticated attempt ledger path for Layer-0 rebuild/fresh verification')
    h2_dec.add_argument('--trial-ledger', type=Path, help='external JSONL Trial Ledger path for Layer-0 rebuild/fresh verification')
    h2_dec.add_argument('--fresh-receipt', type=Path, help='external Gate-signed short-TTL fresh verification receipt JSON (C-2)')
    h2_dec.add_argument('--write-fresh-receipt', type=Path, help='write Gate-signed short-TTL fresh verification receipt to external path after fresh run (C-2)')
    h2_dec.add_argument('--expected-signer-fingerprint', help='pinned SHA-256 fingerprint of Gate fresh-receipt signer key (required with --fresh-receipt)')
    h2_dec.add_argument('--amendments-folder', type=Path, help='optional external folder with owner-signed oracle_amendments.json ledger')
    h2_dec.add_argument('--expected-amendment-signer-fingerprint', help='pinned SHA-256 fingerprint of owner amendment signer key (required with --amendments-folder when also using --fresh-receipt)')
    h2_dec.add_argument('--amended-oracle-revision', help='optional Git commit SHA whose verify/ tree matches the latest approved amendment')
    h2_dec.add_argument('--confirm-subject', help='expected HG2 subject_sha256 (required with --decision)')
    h2_dec.add_argument('--accept-waiver', action='append', help='waiver ID explicitly accepted by human (repeatable)')
    h2_dec.add_argument('--override-reviewer-block', action='store_true', help='override Layer-1 Reviewer P0 block when Layer-0 passed')
    h2_dec.add_argument('--override-reason', help='explicit human rationale required with --override-reviewer-block')
    h2_dec.add_argument('--pivot-counterexample', action='store_true', help='declare counterexample for ECO_ROLLBACK_TO_HG1')
    h2_dec.add_argument('--webauthn-assertion', type=Path, help='external Strict YubiKey WebAuthn assertion JSON')
    h2_dec.add_argument('--challenge-sha256', help='Strict YubiKey Phase 2: challenge_sha256 returned by --prepare-challenge')
    h2_dec.add_argument('--ttl-sec', type=int, default=300, help='Strict YubiKey challenge TTL in seconds (30..900, default 300)')
    h2_dec.add_argument('--json', action='store_true', required=True)

    h2_doc = parsers['hg2-dossier']
    h2_doc.add_argument('--review-notes', type=Path, help='optional external editorial notes for display only')
    h2_doc.add_argument('--previous-dossier', type=Path, help='optional previous review directory for comparison only')
    h2_doc.add_argument('--hg1-dossier', type=Path, help='optional frozen HG1 dossier directory for display only')
    h2_doc.add_argument('--layer0', type=Path, required=True, help='Layer-0 CI signoff JSON')
    h2_doc.add_argument('--audit', type=Path, required=True, help='Reviewer audit JSON or original foreground Pi run directory')
    h2_doc.add_argument('--models', type=Path, required=True, help='prism.json or models JSON')
    h2_doc.add_argument('--trial-ledger', type=Path, help='optional external JSONL Trial Ledger for lineage')
    h2_doc.add_argument('--bayesian-priors', type=Path, help='optional prior Epoch bayesian_priors.json')
    h2_doc.add_argument('--output', type=Path, help='optional output directory for dossier files')
    h2_doc.add_argument(
        '--progress-out',
        type=Path,
        help='external JSON path updated atomically with HG2 dossier and Evidence Graph metrics',
    )
    h2_doc.add_argument('--json', action='store_true')
    h2_doc.set_defaults(handler=_hg2_dossier)

    o_amend = parsers['oracle-amend']
    o_amend.add_argument('action', choices=('approve', 'list', 'prepare', 'stage'), help='prepare signer, approve, list or stage a verification release')
    o_amend.add_argument('--folder', type=Path, required=True, help='external owner ledger folder outside chip repository')
    o_amend.add_argument('--root', type=Path, default=Path.cwd(), help='chip repository root')
    o_amend.add_argument('--amendment', type=Path, help='JSON file with oracle amendment proposal (required for approve)')
    o_amend.add_argument('--new-plan', type=Path, help='external JSON file with proposed governance/plan.json (required if amendment touches governance/plan.json)')
    o_amend.add_argument('--frozen-commit', help='filter list by frozen commit SHA')
    o_amend.add_argument('--amended-oracle-revision', help='exact Git commit containing the proposed plan and verifier')
    o_amend.add_argument('--previous-release', help='current protected branch commit for an amended release')
    o_amend.add_argument('--hg1-manifest', type=Path, help='approved external HG1 manifest for staging')
    o_amend.add_argument('--release-out', type=Path, help='new external directory for signed publication files')
    o_amend.add_argument('--epoch', type=int, help='filter list by Epoch')
    o_amend.add_argument('--expected-signer-fingerprint', help='optional pinned SHA-256 fingerprint of amendment signer key')
    o_amend.add_argument('--json', action='store_true')
    o_amend.set_defaults(handler=_oracle_amend)
