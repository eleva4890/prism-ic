"""Pre-HG1 interview, ralplan, HG1 dossier, graph compilation, SPICE guard, and schema CLI subcommands."""
from __future__ import annotations

from ..i18n import tr
from ..interview_display import print_confirmation
import argparse
from pathlib import Path
import sys
from typing import Any

from prism_core.canonical import canonical
from ..documents import load_json, parse_json, read_file
from ..interview_session import interview_output


def _interview_check(args: Any) -> int:
    from prism_core.plan import PLAN_PATH
    from prism_core.pre_hg1 import check_planning_essentials, evaluate_interview_ambiguity, synthesize_skipped_intent
    from ..documents import parse_quantities
    from ..git_snapshot import git
    from ..progress import emit_interview_progress, resolve_default_progress_path

    if getattr(args, 'skip_interview', False):
        root_path = args.root
        contract = load_json(root_path / 'governance/contract.json') if (root_path / 'governance/contract.json').is_file() else None
        budget = parse_quantities(read_file(root_path / 'governance/budget.yaml')) if (root_path / 'governance/budget.yaml').is_file() else None
        fp_path = root_path / 'governance/floorplan.yaml'
        fp_text = fp_path.read_text(encoding='utf-8') if fp_path.is_file() else ''
        plan = load_json(root_path / PLAN_PATH) if (root_path / PLAN_PATH).is_file() else None
        ess = check_planning_essentials(contract=contract, budget=budget, floorplan_text=fp_text, plan=plan)
        if not ess['ok']:
            missing_report = {
                'schema': 'prism.interview-gate/v1',
                'project': (
                    str(contract.get('chip_name') or contract.get('project') or '')[:120]
                    if isinstance(contract, dict) else ''
                ) or root_path.name or 'prism-chip',
                'epoch': plan.get('epoch') if isinstance(plan, dict) and isinstance(plan.get('epoch'), int) else 1,
                'interview_skipped': True,
                'ready_for_ralplan': False,
                'missing_essentials': ess['missing'],
            }
            eff_progress = args.progress_out if getattr(args, 'progress_out', None) is not None else (
                resolve_default_progress_path(root_path)
            )
            if eff_progress is not None:
                try:
                    rev = git(root_path, 'rev-parse', 'HEAD').decode().strip()
                    w_nodes = list(((plan or {}).get('dag') or {}).get('work_nodes') or ['W_core'])
                    emit_interview_progress(
                        eff_progress,
                        chip_root=root_path,
                        report=missing_report,
                        commit_sha=rev,
                        work_nodes=w_nodes,
                        budget_doc=budget,
                    )
                except (OSError, ValueError) as exc:
                    print(f'WARNING: failed to write dashboard progress to {eff_progress}: {exc}', file=sys.stderr)
            payload = {
                'schema': 'prism.interview-gate/v1',
                'interview_skipped': True,
                'ready_for_ralplan': False,
                'missing_essentials': ess['missing'],
                'can_promote': False,
                'can_approve_from_file': False,
            }
            if args.json:
                print(canonical(payload).decode('utf-8'))
            else:
                print('INTERVIEW SKIPPED · MISSING ESSENTIALS:')
                for m in ess['missing']:
                    print(f'  - {m["field"]} ({m["label"]}): {m["next_action"]}')
            return 1
        synth = synthesize_skipped_intent(
            project_name=root_path.name or 'prism-chip',
            contract=contract,
            budget=budget,
            floorplan_text=fp_text,
            plan=plan,
        )
        # Evaluate synthesized intent honestly using governance-verified dimension clarity (700/1000) rather than forcing True.
        report = evaluate_interview_ambiguity(
            synth,
            max_ambiguity_permille=args.max_ambiguity_permille,
            min_dimension_clarity_permille=args.min_dimension_clarity_permille,
            allow_skipped=True,
        )
    else:
        if args.intent is None:
            raise ValueError('pass --intent <intent.json> or explicit --skip-interview')
        intent = load_json(args.intent)
        report = evaluate_interview_ambiguity(
            intent,
            max_ambiguity_permille=args.max_ambiguity_permille,
            min_dimension_clarity_permille=args.min_dimension_clarity_permille,
            allow_skipped=False,
        )

    report = interview_output(report)
    eff_progress = args.progress_out if getattr(args, 'progress_out', None) is not None else (
        resolve_default_progress_path(args.root) if getattr(args, 'root', None) is not None else None
    )
    if eff_progress is not None and getattr(args, 'root', None) is not None:
        try:
            rev = git(args.root, 'rev-parse', 'HEAD').decode().strip()
            p_file = args.root / PLAN_PATH
            plan_doc = load_json(p_file) if p_file.is_file() else {}
            w_nodes = list(((plan_doc.get('dag') or {}).get('work_nodes') or ['W_core']))
            b_file = args.root / 'governance/budget.yaml'
            bud_doc = parse_quantities(read_file(b_file)) if b_file.is_file() else None
            emit_interview_progress(
                eff_progress,
                chip_root=args.root,
                report=report,
                commit_sha=rev,
                work_nodes=w_nodes,
                budget_doc=bud_doc,
            )
        except (OSError, ValueError) as exc:
            print(f'WARNING: failed to write dashboard progress to {eff_progress}: {exc}', file=sys.stderr)

    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        from ..pre_hg1_runner import format_interview_report_text
        print(format_interview_report_text(report))
        if report.get('ready_for_ralplan'):
            print_confirmation(synth if args.skip_interview else intent, skipped=args.skip_interview)
    return 0 if report['ready_for_ralplan'] else 1


def _interview_cmd(args: Any) -> int:
    import json
    from prism_core.plan import PLAN_PATH
    from ..documents import parse_quantities
    from ..git_snapshot import git
    from ..pre_hg1_runner import build_starter_intent_spec, format_interview_report_text, run_interview_turn
    from ..progress import emit_interview_progress, resolve_default_progress_path

    intent_path = args.intent
    if (args.init or args.action == 'start') and not intent_path.exists():
        intent_path.parent.mkdir(parents=True, exist_ok=True)
        starter = build_starter_intent_spec(
            project=args.project or args.root.name or 'prism-chip',
            process_pdk=args.pdk or 'generic-pdk',
        )
        intent_path.write_text(json.dumps(starter, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    if not intent_path.is_file():
        raise ValueError(f'intent file does not exist (pass --init or --action start to create a starter): {intent_path}')

    readback: dict[str, Any] = {}
    report = run_interview_turn(
        intent_path,
        readback=None if args.json else readback,
        chip_root=args.root,
        action=args.action,
        answer=args.answer,
        dimension=args.dimension,
        question_id=args.question_id,
        rationale=args.rationale,
        supersedes=args.supersedes,
        affected_spec_ids=list(args.affected_spec or ()),
        evidence_refs=list(args.evidence_ref or ()),
        decision_source=args.decision_source,
        answer_lang=getattr(args, 'answer_lang', None),
        who=args.who or args.decision_source,
        clarity_permille=args.clarity,
        evidence_basis=args.evidence_basis,
        keep_question=bool(args.keep_question),
        log_path=args.log,
        export_out=args.export_out,
        max_ambiguity_permille=args.max_ambiguity_permille,
        min_dimension_clarity_permille=args.min_dimension_clarity_permille,
    )
    report = interview_output(report)
    eff_progress = args.progress_out if args.progress_out is not None else resolve_default_progress_path(args.root)
    if eff_progress is not None:
        try:
            rev = git(args.root, 'rev-parse', 'HEAD').decode().strip()
            p_file = args.root / PLAN_PATH
            plan_doc = load_json(p_file) if p_file.is_file() else {}
            w_nodes = list(((plan_doc.get('dag') or {}).get('work_nodes') or ['W_core']))
            b_file = args.root / 'governance/budget.yaml'
            bud_doc = parse_quantities(read_file(b_file)) if b_file.is_file() else None
            emit_interview_progress(
                eff_progress,
                chip_root=args.root,
                report=report,
                commit_sha=rev,
                work_nodes=w_nodes,
                budget_doc=bud_doc,
            )
        except (OSError, ValueError) as exc:
            print(f'WARNING: failed to write dashboard progress to {eff_progress}: {exc}', file=sys.stderr)

    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(format_interview_report_text(report))
        if readback.get('originals'):
            print(tr('cli.ledger') + ' · ' + str(readback['originals']))
        if readback.get('legacy'):
            print(tr('cli.legacy') + ' · ' + str(readback['legacy']))
        if report.get('ready_for_ralplan'):
            print_confirmation(report.get('exported_intent') or readback['intent'])
        if report.get('turn_logged'):
            print(f'TURN LOGGED -> {report["log_path"]}')
    return 0 if report['ready_for_ralplan'] else 1


def _diagnostic(args: Any) -> int:
    from ..hg1_precheck import diagnose
    import json
    report = diagnose(args.root, revision=args.revision,
                      evidence=load_json(args.evidence) if getattr(args, 'evidence', None) else None,
                      intent=load_json(args.intent) if getattr(args, 'intent', None) else None,
                      work=getattr(args, 'work', None), check=getattr(args, 'check', None),
                      timeout=getattr(args, 'timeout', None))
    if not args.json:
        print('準備診断のみ。正式な検証結果には使えません。' if args.lang == 'ja' else
              'Diagnostic only. This is not verification evidence.')
    print(json.dumps(report, ensure_ascii=False, indent=None if args.json else 2))
    return 0 if report['status'] in ('DIAGNOSTIC_ONLY', 'DIAGNOSTIC_PASS') else 1


def _ralplan_evidence(args: Any) -> int:
    from ..pre_hg1_runner import run_ralplan_evidence_pass
    report = run_ralplan_evidence_pass(
        args.root,
        args.revision,
        intent_spec=load_json(args.intent) if args.intent is not None else None,
        feasibility_cmd=args.feasibility_cmd,
        l1_cmd=args.l1_cmd,
        min_reserve_permille=args.min_reserve_permille,
        max_workers=args.workers,
        timeout=args.timeout,
        output_path=args.output,
        progress_out=args.progress_out,
        check_mode=args.check_mode,
        cache_dir=args.cache_dir,
        use_cache=bool(args.cache_dir is not None and not args.no_cache),
    )
    from ..input_origin import source_info
    source = source_info(args.root.resolve(), report['commit_sha'])
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False, 'input': source}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        if source['different_worktree_inputs']:
            print(', '.join(source['different_worktree_inputs']), '→',
                  '作業ツリーと固定入力が異なります。変更を確認し、必要なものをコミットして再実行してください。'
                  if args.lang == 'ja' else source['next_action'])
        print(
            f'RALPLAN EVIDENCE · {report["commit_sha"][:12]} · {report["status"]} '
            f'· snapshot={report["snapshot_sha256"][:12]}'
        )
        if report['status'] in ('EVIDENCE_READY','MECHANICAL_BLOCKED'):
            print(tr('cli.' + report['status'].lower()))
        if coverage := report.get('spec_coverage'):
            print(tr('cli.coverage', hard=coverage['bound_hard_specs'], total=coverage['hard_specs'],
                     target=coverage['bound_target_specs'], targets=coverage['target_specs']))
            if coverage['unbound_hard_spec_ids']:
                print(tr('cli.unbound') + ', '.join(coverage['unbound_hard_spec_ids']))
        for item in report.get('blocked_reasons', []):
            owner = tr('cli.human') if item.get('owner') == 'human' else tr('cli.ai')
            print(f'  [{owner}] {item.get("target")} · {item.get("code")} · {item.get("actual")} → {item.get("next_action")}')
    return 0 if report['status'] == 'EVIDENCE_READY' else 1


def _prior_guards(args: Any):
    from ..git_snapshot import require_external
    if args.prior_guards is None:
        return None
    require_external(args.root, args.prior_guards)
    try:
        return load_json(args.prior_guards)
    except (OSError, ValueError):
        # Only Core decides whether the missing evidence is required for this Epoch.
        return None


def _epoch_handoff(args: Any):
    from ..git_snapshot import require_external
    path = getattr(args, 'epoch_handoff', None)
    if path is None:
        return None
    require_external(args.root, path)
    return load_json(path)


def _epoch_transition(args: Any) -> int:
    from ..epoch_transition import run_epoch_transition
    res = run_epoch_transition(
        args.root,
        args.repo_id,
        hg1_manifest_path=args.hg1_manifest,
        layer0_path=args.layer0,
        audit_path=args.audit,
        evidence_graph_path=args.evidence_graph,
        amendments_folder=args.amendments_folder,
        handoff_out=args.handoff_out,
        transition_cert_out=args.transition_cert_out,
    )
    if args.json:
        print(canonical(res).decode('utf-8'))
    else:
        print(
            f'EPOCH TRANSITION · {res["from_epoch"]} -> {res["to_epoch"]} · {res["status"]} '
            f'· phase={res["ledger_phase"]} · revoked={res["revoked_attestations"]}'
        )
    return 0


def _ci_verifier(args: Any) -> int:
    import json
    import subprocess
    from ..verification_release import branch_for_epoch, classify_ci_pr

    def lookup_branch(epoch: int):
        encoded = branch_for_epoch(epoch).replace('/', '%2F')
        route = f'repositories/{args.repo_id}/branches/{encoded}'
        proc = subprocess.run(
            ['gh', 'api', '--hostname', 'github.com', '-i', route],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0:
            if '404' in (proc.stdout.splitlines()[:1] + [''])[0] or 'HTTP 404' in proc.stderr:
                return None
            raise ValueError(f'cannot resolve protected branch {branch_for_epoch(epoch)}')
        body = proc.stdout.split('\r\n\r\n', 1)[-1].split('\n\n', 1)[-1]
        return json.loads(body)

    res = classify_ci_pr(
        args.root,
        base_sha=args.base_sha,
        head_sha=args.head_sha,
        merge_sha=args.merge_sha,
        repo_id=args.repo_id,
        prism_frozen=(str(args.prism_frozen).lower() == 'true'),
        branch_lookup=lookup_branch,
    )
    print(canonical(res).decode('utf-8'))
    return 0


def _ralplan_check(args: Any) -> int:
    from prism_core.dag import compile_dag
    from prism_core.plan import PLAN_PATH, validate_plan
    from prism_core.pre_hg1 import evaluate_pre_hg1_gate, synthesize_skipped_intent
    from ..documents import parse_dag, parse_quantities
    from ..git_snapshot import Revision, git
    from ..pre_hg1_runner import compute_pre_hg1_snapshot_sha256
    rev = args.revision or git(args.root, 'rev-parse', 'HEAD').decode().strip()
    files = Revision.at(args.root, rev).read_head()
    snap_sha = compute_pre_hg1_snapshot_sha256(files)
    plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else None
    budget = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
    contract = parse_json(files['governance/contract.json']) if 'governance/contract.json' in files else None
    fp_text = files['governance/floorplan.yaml'].decode('utf-8', errors='replace') if 'governance/floorplan.yaml' in files else ''
    if plan is not None and 'governance/dag.yaml' in files:
        nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
        validate_plan(plan, nodes, budget, epoch=plan['epoch'])

    models = None
    if args.models is not None:
        m_doc = load_json(args.models)
        models = m_doc['models'] if isinstance(m_doc, dict) and 'models' in m_doc else m_doc
    elif 'prism.json' in files:
        prism_cfg = parse_json(files['prism.json'])
        if isinstance(prism_cfg, dict) and isinstance(prism_cfg.get('models'), dict):
            models = prism_cfg['models']

    prior_guards = _prior_guards(args)
    epoch_handoff = _epoch_handoff(args)
    prior_files = None
    if isinstance(plan, dict) and plan.get('epoch') == 2 and isinstance(plan.get('epoch_lineage'), dict):
        p_commit = plan['epoch_lineage'].get('prior_frozen_commit')
        if isinstance(p_commit, str) and len(p_commit) == 40:
            prior_files = Revision.at(args.root, p_commit).read_head()
    if str(args.ralplan) == '-':
        raw_ralplan = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
        if len(raw_ralplan) > 4 * 1024 * 1024:
            raise ValueError('ralplan stdin payload exceeds 4 MiB')
        ralplan = parse_json(raw_ralplan)
    else:
        ralplan = load_json(args.ralplan)
    if not isinstance(ralplan, dict) or ralplan.get('commit_sha') != rev:
        raise ValueError('ralplan commit differs from checked revision')

    if args.intent is not None and args.skip_interview:
        raise ValueError('--intent and --skip-interview are mutually exclusive')
    if args.intent is not None:
        intent = load_json(args.intent)
        eff_skip = False
    elif args.skip_interview:
        intent = synthesize_skipped_intent(
            project_name=args.root.name or 'prism-chip',
            contract=contract,
            budget=budget,
            floorplan_text=fp_text,
            plan=plan,
        )
        eff_skip = True
    else:
        raise ValueError('ralplan-check requires --intent <intent.json> or explicit --skip-interview')

    spec_traceability = (
        parse_json(files['governance/spec_traceability.json'])
        if 'governance/spec_traceability.json' in files
        else None
    )

    gate = evaluate_pre_hg1_gate(
        intent_spec=intent,
        ralplan=ralplan,
        plan=plan,
        budget=budget,
        contract=contract,
        models=models,
        expected_snapshot_sha256=snap_sha,
        prior_guards=prior_guards,
        epoch_handoff=epoch_handoff,
        prior_files=prior_files,
        current_files=files if prior_files is not None else None,
        spec_traceability=spec_traceability,
        max_ambiguity_permille=args.max_ambiguity_permille,
        min_dimension_clarity_permille=args.min_dimension_clarity_permille,
        min_reserve_permille=args.min_reserve_permille,
        interview_skipped=eff_skip,
    )
    payload = {**gate, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(
            f'RALPLAN CHECK · {gate["project"]} · {gate["overall_status"]} · '
            f'freeze_allowed={gate["freeze_allowed"]} · blockers={len(gate["hard_blockers"])} '
            f'· pending={len(gate["pending_checks"])}'
        )
        print(tr('review.freeze.waiting' if gate['freeze_allowed'] else 'review.freeze.blocked'))
        print('  ' + '  '.join(f'{k}={v}' for k, v in gate['review_status'].items()))
        for item in gate['hard_blockers'] + gate['pending_checks']:
            print(f'  [{item["code"]}] {item["scope"]} · {item["summary"]} → {item["resolution"]}')
    return 0 if gate['freeze_allowed'] else 1


def _hg1_dossier(args: Any) -> int:
    from ..pre_hg1_runner import compile_hg1_pdr_bundle
    intent = load_json(args.intent) if args.intent is not None else None
    ralplan = load_json(args.ralplan)
    if intent is not None and args.skip_interview:
        raise ValueError('--intent and --skip-interview are mutually exclusive')
    if intent is None and not args.skip_interview:
        raise ValueError('hg1-dossier requires --intent <intent.json> or explicit --skip-interview')
    models = None
    if args.models is not None:
        m_doc = load_json(args.models)
        models = m_doc['models'] if isinstance(m_doc, dict) and 'models' in m_doc else m_doc
    prior_guards = _prior_guards(args)
    epoch_handoff = _epoch_handoff(args)
    priors = load_json(args.bayesian_priors) if args.bayesian_priors is not None else None
    extra_vis: dict[str, str] = {}
    if args.visuals_dir is not None and args.visuals_dir.is_dir():
        for svg_file in sorted(args.visuals_dir.glob('*.svg')):
            extra_vis[svg_file.name] = svg_file.read_text(encoding='utf-8')
    rn_arg = getattr(args, 'review_notes', None)
    if rn_arg is not None:
        from ..review_links import verify_review_notes_cli
        rn_path = Path(rn_arg)
        if rn_path.is_symlink() or not rn_path.is_file():
            print(f'ERROR [--review-notes]: review-notes file not found or unreadable: {rn_path}', file=sys.stderr)
            return 2
        preview_bundle = compile_hg1_pdr_bundle(
            root=args.root,
            intent_spec=intent,
            ralplan=ralplan,
            output_dir=None,
            revision=args.revision,
            models=models,
            prior_guards=prior_guards,
            epoch_handoff=epoch_handoff,
            bayesian_priors=priors,
            extra_visuals=extra_vis,
            review_notes=None,
            condition_diff=getattr(args, 'condition_diff', None),
            previous_dossier=getattr(args, 'previous_dossier', None),
            max_ambiguity_permille=args.max_ambiguity_permille,
            min_dimension_clarity_permille=args.min_dimension_clarity_permille,
            min_reserve_permille=args.min_reserve_permille,
            skip_interview=bool(args.skip_interview),
            progress_out=None,
        )
        try:
            verify_review_notes_cli(rn_path, preview_bundle['manifest'])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f'ERROR [--review-notes]: {exc}', file=sys.stderr)
            return 2
    bundle = compile_hg1_pdr_bundle(
        root=args.root,
        intent_spec=intent,
        ralplan=ralplan,
        output_dir=args.output,
        revision=args.revision,
        models=models,
        prior_guards=prior_guards,
        epoch_handoff=epoch_handoff,
        bayesian_priors=priors,
        extra_visuals=extra_vis,
        review_notes=rn_arg,
        condition_diff=getattr(args, 'condition_diff', None),
        previous_dossier=getattr(args, 'previous_dossier', None),
        max_ambiguity_permille=args.max_ambiguity_permille,
        min_dimension_clarity_permille=args.min_dimension_clarity_permille,
        min_reserve_permille=args.min_reserve_permille,
        skip_interview=bool(args.skip_interview),
        progress_out=args.progress_out,
    )
    missing = [flag for flag, value in (('--review-notes', args.review_notes), ('--visuals-dir', args.visuals_dir)) if value is None]
    if missing:
        from ..i18n import tr as translate
        print(translate('cli.edit_tip', options=', '.join(missing)), file=sys.stderr)
    ssot = bundle['ssot']
    from ..review_decision import preparation_view
    draft = preparation_view(ssot, bundle['manifest'])
    payload = {
        'preparation_only': bool(draft.get('preparation_only')),
        'freeze_action_available': bool(draft['freeze_allowed']),
        'manifest': bundle['manifest'],
        'manifest_sha256': bundle['manifest_sha256'],
        'overall_status': ssot['overall_status'],
        'freeze_allowed': ssot['freeze_allowed'],
        'hard_blocker_count': len(ssot['hard_blockers']),
        'pending_check_count': len(ssot['pending_checks']),
        'waivable_risk_count': len(ssot['waivable_risks']),
        'can_promote': False,
        'can_approve_from_file': False,
    }
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(
            ssot['reader']['status'] + ' · ' +
            f'HG1 DOSSIER · {bundle["manifest"]["project"]} (Rev. {bundle["manifest"]["epoch"]}) · '
            f'{ssot["overall_status"]} · freeze_action_available={draft["freeze_allowed"]}'
        )
    return 0 if ssot['freeze_allowed'] else 1


def _pre_hg1_diff(args: Any) -> int:
    from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
    from ..documents import parse_quantities
    from ..git_snapshot import Revision, git
    base_rev = git(args.root, 'rev-parse', args.base).decode().strip()
    head_rev = git(args.root, 'rev-parse', args.head or 'HEAD').decode().strip()
    base_files = Revision.at(args.root, base_rev).read_head()
    head_files = Revision.at(args.root, head_rev).read_head()
    report = compute_pre_hg1_condition_diff(
        base_files,
        head_files,
        parse_budget=parse_quantities,
        base_revision=base_rev,
        head_revision=head_rev,
    )
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    path = 'governance/plan.json'
    if path in base_files and path in head_files:
        before, after = parse_json(base_files[path]), parse_json(head_files[path])
        if isinstance(before, dict) and isinstance(after, dict) and 'compute_budget' in before and 'compute_budget' not in after:
            print(tr('measure.migration'), file=sys.stderr)
    if args.full_out is not None:
        from ..git_snapshot import require_external
        require_external(args.root, args.full_out)
        full = compute_pre_hg1_condition_diff(
            base_files, head_files, base_revision=base_rev, head_revision=head_rev, full=True, parse_budget=parse_quantities,
        )
        with args.full_out.open('xb') as stream:
            stream.write(canonical({**full, 'can_promote': False, 'can_approve_from_file': False}))
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(f'PRE-HG1 DIFF · {base_rev[:8]}..{head_rev[:8]} · {report["summary"]}')
        for rel in report['relaxations']:
            print(f'  [RELAXATION] {rel["file"]} · {rel["target"]}: {rel["detail"]}')
    if args.fail_on_relaxation and report['relaxation_detected']:
        return 2
    return 0


def _spice_check(args: Any) -> int:
    from prism_core.spice_guard import validate_spice_subckt
    raw = read_file(args.file)
    report = validate_spice_subckt(
        raw.decode('utf-8', errors='replace'),
        expected_subckt=args.subckt,
        allowed_subckt_prefixes=tuple(args.allow_prefix or ()),
        allowed_models=tuple(args.allow_model or ()),
        allowed_ideal_elements=tuple(args.allow_ideal or ()),
        allow_multiple_subckts=bool(args.allow_multiple_subckts),
        max_ideal_cap_ff=args.max_ideal_cap_ff,
        max_total_ideal_cap_ff=args.max_total_ideal_cap_ff,
        max_ideal_count=args.max_ideal_count,
        forbid_signal_ideal_cap=bool(args.forbid_signal_ideal_cap),
        forbid_expr_params=bool(args.forbid_expr_params),
        allowed_element_params=tuple(args.allow_param or ()),
    )
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    elif report['ok']:
        print(f'SPICE GUARD PASS · subckt={report["subckt_name"]} · instances={report["instance_count"]}')
    else:
        print(f'SPICE GUARD FAIL · {report["violation_count"]} violation(s)')
        for v in report['violations'][:16]:
            print(f'  L{v["line"]} [{v["code"]}]: {v["message"]}')
    return 0 if report['ok'] else 1


def _compile_graph(args: Any) -> int:
    from prism_core.dag import compile_dag
    from prism_core.graph_compiler import compile_execution_graph
    from prism_core.plan import PLAN_PATH
    from ..documents import parse_dag, parse_quantities
    from ..git_snapshot import Revision, git
    if args.revision:
        rev = git(args.root, 'rev-parse', 'HEAD').decode().strip() if args.revision == 'HEAD' else args.revision
        files = Revision.at(args.root, rev).read_head()
        dag_raw = files['governance/dag.yaml']
        plan = parse_json(files[PLAN_PATH])
        budget = parse_quantities(files['governance/budget.yaml']) if 'governance/budget.yaml' in files else None
        prism_doc = parse_json(files['prism.json']) if 'prism.json' in files else None
    else:
        dag_raw = read_file(args.root / 'governance/dag.yaml')
        plan = load_json(args.root / PLAN_PATH)
        bud_path = args.root / 'governance/budget.yaml'
        budget = parse_quantities(read_file(bud_path)) if bud_path.is_file() else None
        p_path = args.root / 'prism.json'
        prism_doc = load_json(p_path) if p_path.is_file() else None
    models = prism_doc['models'] if isinstance(prism_doc, dict) and isinstance(prism_doc.get('models'), dict) else None
    nodes = compile_dag(parse_dag(dag_raw))
    compiled = compile_execution_graph(nodes, plan, budget, models=models)
    payload = {**compiled, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        cp = ' -> '.join(compiled['critical_path_works']) or 'none'
        print(
            f'COMPILED GRAPH · epoch={compiled["epoch"]} · max_parallelism={compiled["max_parallelism"]} '
            f'· critical_path=[{cp}] · sha256={compiled["compiled_graph_sha256"][:12]}'
        )
        for warning in compiled.get('budget_warnings') or []:
            print(f'WARNING [budget]: {warning}', file=sys.stderr)
    return 0


def _schema_cmd(args: Any) -> int:
    from prism_core.plan import PLAN_PATH
    from prism_core.schemas import SCHEMA_NAMES, SCHEMA_REGISTRY_VERSION, export_json_schema, validate_structured_output
    plan = None
    models = None
    if args.root is not None:
        plan_path = args.root / PLAN_PATH
        if plan_path.is_file():
            plan = load_json(plan_path)
        p_path = args.root / 'prism.json'
        if p_path.is_file():
            p_doc = load_json(p_path)
            if isinstance(p_doc, dict) and isinstance(p_doc.get('models'), dict):
                models = p_doc['models']
    donors = [d.strip() for d in args.donors.split(',') if d.strip()] if args.donors else None

    if args.list:
        payload = {
            'schema': SCHEMA_REGISTRY_VERSION,
            'schemas': list(SCHEMA_NAMES),
            'can_promote': False,
            'can_approve_from_file': False,
        }
        if args.json:
            print(canonical(payload).decode('utf-8'))
        else:
            for name in SCHEMA_NAMES:
                print(name)
        return 0

    if args.name:
        exported = export_json_schema(args.name, plan=plan, models=models, work_id=args.work, eligible_donors=donors)
        print(canonical(exported).decode('utf-8'))
        return 0

    raw = sys.stdin.buffer.read(524289) if args.input == '-' else read_file(Path(args.input))
    if len(raw) > 524288:
        raise ValueError('structured output payload exceeds 512 KiB')
    instance = parse_json(raw)
    chip_review = None
    if args.review_context is not None and args.validate == 'hg2_reviewer_audit':
        from hashlib import sha256
        from os import environ
        request = read_file(args.review_context)
        if sha256(request).hexdigest() != environ.get('PRISM_CHIP_REVIEW_PIN'):
            raise ValueError('different HG2 review request')
        chip_review = parse_json(request)
    res = validate_structured_output(
        args.validate,
        instance,
        plan=plan,
        models=models,
        work_id=args.work,
        eligible_donors=donors,
        review_context=load_json(args.review_context) if args.review_context is not None and args.validate in ('critic_review', 'challenger_review') else None,
        layer0=load_json(args.layer0) if args.layer0 is not None and args.validate == 'hg2_reviewer_audit' else None,
        chip_review=chip_review,
    )
    payload = {**res, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    elif res['valid']:
        print(f'SCHEMA VALID · {args.validate} · sha256={res["payload_sha256"][:12]}')
    else:
        print(res['repair_instruction'])
    return 0 if res['valid'] else 1


def _ralplan_cmd(args: Any) -> int:
    from ..ralplan_headless import (
        collect_ralplan_artifacts,
        inspect_ralplan_status,
        run_ralplan_headless,
    )

    action = args.ralplan_action
    if action == 'run':
        runner_cmd = list(args.runner_cmd) if getattr(args, 'runner_cmd', None) else None
        code, summary = run_ralplan_headless(args.root, args.args, args.out_dir, runner_cmd=runner_cmd)
        if args.json:
            print(canonical(summary).decode('utf-8'))
        else:
            print(f'RALPLAN RUN · status={summary["status"]} · exit={code} · out={summary["out_dir"]}')
        return code
    if action == 'status':
        st = inspect_ralplan_status(args.run_dir)
        if args.json:
            print(canonical(st).decode('utf-8'))
        else:
            print(f'RALPLAN STATUS · {st["status"]} · exit={st["exit_code"]} · artifacts={",".join(st["artifacts_present"])}')
        return int(st['exit_code'])
    if action == 'collect':
        col = collect_ralplan_artifacts(args.run_dir, args.out_dir or args.run_dir)
        if args.json:
            print(canonical(col).decode('utf-8'))
        else:
            print(f'RALPLAN COLLECT · collected={sorted(col["collected"])} · missing={col["missing"]}')
        return 0
    raise ValueError(f'unsupported ralplan action: {action}')


def register(parsers: dict[str, argparse.ArgumentParser]) -> None:
    """Attach arguments and handlers for Pre-HG1, interview, ralplan, graph, SPICE, and schema subcommands."""
    iv_chk = parsers['interview-check']
    iv_chk.add_argument('--intent', type=Path, help='IntentSpec JSON (prism.intent-spec/v3)')
    iv_chk.add_argument(
        '--skip-interview',
        action='store_true',
        help='skip interactive interview and verify only mandatory governance planning fields',
    )
    iv_chk.add_argument('--root', type=Path, default=Path.cwd(), help='chip repository root')
    iv_chk.add_argument('--progress-out', type=Path, help='optional external progress JSON path')
    iv_chk.add_argument('--max-ambiguity-permille', type=int, default=None)
    iv_chk.add_argument('--min-dimension-clarity-permille', type=int, default=None)
    iv_chk.add_argument('--json', action='store_true')
    iv_chk.set_defaults(handler=_interview_check)

    iv_cmd = parsers['interview']
    iv_cmd.add_argument('--intent', type=Path, required=True, help='external IntentSpec JSON path')
    iv_cmd.add_argument('--root', type=Path, default=Path.cwd(), help='chip repository root')
    iv_cmd.add_argument(
        '--action',
        choices=('start', 'status', 'answer', 'diff', 'resume', 'export'),
        default=None,
        help='interview session action (defaults to answer if --answer is given, else status)',
    )
    iv_cmd.add_argument('--init', action='store_true', help='create a starter IntentSpec JSON if --intent does not exist')
    iv_cmd.add_argument('--project', help='project name used with --init / --action start')
    iv_cmd.add_argument('--pdk', help='process_pdk string (must include toolchain pdk.id) used with --init / --action start')
    iv_cmd.add_argument('--answer-lang', choices=('ja', 'en'), help='declared language of this human answer only; independent of --lang')
    iv_cmd.add_argument('--answer', help='answer text for the active or --dimension question')
    iv_cmd.add_argument('--dimension', help='target dimension key (defaults to next_question.dimension)')
    iv_cmd.add_argument('--question-id', help='optional stable question ID recorded in answer_ledger.jsonl')
    iv_cmd.add_argument('--rationale', help='optional engineering rationale recorded in answer_ledger.jsonl')
    iv_cmd.add_argument('--supersedes', help='prior decision ID (e.g. DEC-01) replaced by this answer; flags downstream stale dimensions')
    iv_cmd.add_argument('--affected-spec', action='append', help='spec ID affected by this decision (repeatable)')
    iv_cmd.add_argument('--evidence-ref', action='append', help='external evidence ref ID backing this decision (repeatable)')
    iv_cmd.add_argument('--export-out', type=Path, help='external path for clean active-decisions-only IntentSpec (--action export)')
    iv_cmd.add_argument(
        '--decision-source',
        choices=('human', 'ai_recommended', 'delegated'),
        default='human',
        help='record whether this decision came from human, ai_recommended, or delegated ("omakase")',
    )
    iv_cmd.add_argument('--who', help='responder label recorded in external interview_log.jsonl')
    iv_cmd.add_argument('--clarity', type=int, help='optional explicit clarity_permille (0..1000) for the answered dimension')
    iv_cmd.add_argument('--evidence-basis', help='concrete evidence citation backing the dimension clarity score')
    iv_cmd.add_argument('--keep-question', action='store_true', help='keep open_questions[0] instead of popping it')
    iv_cmd.add_argument('--log', type=Path, help='external interview_log.jsonl path outside chip repo')
    iv_cmd.add_argument('--progress-out', type=Path, help='optional external progress JSON path')
    iv_cmd.add_argument('--max-ambiguity-permille', type=int, default=None)
    iv_cmd.add_argument('--min-dimension-clarity-permille', type=int, default=None)
    iv_cmd.add_argument('--json', action='store_true')
    iv_cmd.set_defaults(handler=_interview_cmd)

    for name in ('hg1-precheck', 'work-controls'):
        diagnostic = parsers[name]
        diagnostic.add_argument('--root', type=Path, default=Path.cwd())
        diagnostic.add_argument('--revision')
        diagnostic.add_argument('--json', action='store_true')
        diagnostic.set_defaults(handler=_diagnostic)
    parsers['hg1-precheck'].add_argument('--intent', type=Path)
    parsers['hg1-precheck'].add_argument('--evidence', type=Path, help='Display a matching ralplan-evidence report (diagnostic only)')
    control = parsers['work-controls']
    control.add_argument('--work', required=True)
    control.add_argument('--check', required=True)
    control.add_argument('--diagnostic', action='store_true', required=True)
    control.add_argument('--timeout', type=int)

    rp_ev = parsers['ralplan-evidence']
    rp_ev.add_argument('--root', type=Path, default=Path.cwd())
    rp_ev.add_argument('--intent', type=Path, help='Preview coverage of an external IntentSpec without changing evidence status')
    rp_ev.add_argument('--revision', help='Git commit SHA (default: HEAD)')
    rp_ev.add_argument('--feasibility-cmd', default='verify/run_feasibility.py')
    rp_ev.add_argument('--l1-cmd', default='verify/run_l1.py')
    rp_ev.add_argument(
        '--min-reserve-permille',
        type=int,
        default=None,
        help='tighten minimum physical reserve in permille (>= 150; lower values must be frozen in governance/budget.yaml)',
    )
    rp_ev.add_argument('--workers', type=int, default=4)
    rp_ev.add_argument('--timeout', type=int, default=None, help='override oracle timeout in seconds (defaults to plan.json timeouts.oracle_sec or 120)')
    rp_ev.add_argument(
        '--check-mode',
        choices=('full', 'fast'),
        default='full',
        help='fast for intermediate checks only or full for HG1 dossier readiness',
    )
    rp_ev.add_argument('--cache-dir', type=Path, help='optional external cache directory for unchanged per-Work controls (V-20)')
    rp_ev.add_argument('--no-cache', action='store_true', help='force full re-execution ignoring --cache-dir')
    rp_ev.add_argument('--output', type=Path, help='external output path for ralplan_evidence.json')
    rp_ev.add_argument(
        '--progress-out',
        type=Path,
        help='external JSON path updated atomically during Feasibility, L1, and DAG dry-run stages',
    )
    rp_ev.add_argument('--json', action='store_true')
    rp_ev.set_defaults(handler=_ralplan_evidence)

    rp_chk = parsers['ralplan-check']
    rp_chk.add_argument('--root', type=Path, default=Path.cwd())
    rp_chk.add_argument('--intent', type=Path, help='IntentSpec JSON (prism.intent-spec/v3); omit with --skip-interview')
    rp_chk.add_argument(
        '--skip-interview',
        action='store_true',
        help='allow skipped prism-interview when mandatory governance fields are present',
    )
    rp_chk.add_argument('--ralplan', type=Path, required=True, help='Ralplan record JSON (prism.ralplan/v2)')
    rp_chk.add_argument('--models', type=Path, help='optional prism.json or models JSON')
    rp_chk.add_argument('--prior-guards', type=Path, help='optional prior Epoch macro_compiled_guards.json')
    rp_chk.add_argument('--epoch-handoff', type=Path, help='optional authenticated Epoch 1 -> 2 handoff JSON from prism epoch-transition')
    rp_chk.add_argument('--revision', help='Git commit SHA (default: HEAD)')
    rp_chk.add_argument('--max-ambiguity-permille', type=int, default=None)
    rp_chk.add_argument('--min-dimension-clarity-permille', type=int, default=None)
    rp_chk.add_argument(
        '--min-reserve-permille',
        type=int,
        default=None,
        help='tighten minimum physical reserve in permille (>= 150; lower values must be frozen in governance/budget.yaml)',
    )
    rp_chk.add_argument('--json', action='store_true')
    rp_chk.set_defaults(handler=_ralplan_check)

    h1_doc = parsers['hg1-dossier']
    h1_doc.add_argument('--review-notes', type=Path, help='optional external editorial notes for display only')
    h1_doc.add_argument('--previous-dossier', type=Path, help='optional previous review directory for comparison only')
    h1_doc.add_argument('--condition-diff', type=Path, help='optional full pre-hg1-diff JSON for display only')
    h1_doc.add_argument('--root', type=Path, default=Path.cwd())
    h1_doc.add_argument('--intent', type=Path, help='IntentSpec JSON (prism.intent-spec/v3); omit with --skip-interview')
    h1_doc.add_argument(
        '--skip-interview',
        action='store_true',
        help='compile HG1 PDR dossier without prism-interview (recorded transparently)',
    )
    h1_doc.add_argument('--ralplan', type=Path, required=True, help='Ralplan record JSON (prism.ralplan/v2)')
    h1_doc.add_argument('--models', type=Path, help='optional prism.json or models JSON')
    h1_doc.add_argument('--prior-guards', type=Path, help='optional prior Epoch macro_compiled_guards.json')
    h1_doc.add_argument('--epoch-handoff', type=Path, help='optional authenticated Epoch 1 -> 2 handoff JSON from prism epoch-transition')
    h1_doc.add_argument('--bayesian-priors', type=Path, help='optional prior Epoch bayesian_priors.json')
    h1_doc.add_argument('--visuals-dir', type=Path, help='optional directory of custom SVG diagrams')
    h1_doc.add_argument('--revision', help='Git commit SHA (default: HEAD)')
    h1_doc.add_argument('--max-ambiguity-permille', type=int, default=None)
    h1_doc.add_argument('--min-dimension-clarity-permille', type=int, default=None)
    h1_doc.add_argument(
        '--min-reserve-permille',
        type=int,
        default=None,
        help='tighten minimum physical reserve in permille (>= 150; lower values must be frozen in governance/budget.yaml)',
    )
    h1_doc.add_argument('--output', type=Path, help='external output directory for HG1 PDR dossier bundle')
    h1_doc.add_argument(
        '--progress-out',
        type=Path,
        help='external JSON path updated atomically with HG1 PDR review state',
    )
    h1_doc.add_argument('--json', action='store_true')
    h1_doc.set_defaults(handler=_hg1_dossier)

    cg_cmd = parsers['compile-graph']
    cg_cmd.add_argument('--root', type=Path, default=Path.cwd())
    cg_cmd.add_argument('--revision', help='optional Git commit SHA (defaults to working tree or HEAD)')
    cg_cmd.add_argument('--json', action='store_true')
    cg_cmd.set_defaults(handler=_compile_graph)

    diff_cmd = parsers['pre-hg1-diff']
    diff_cmd.add_argument('--root', type=Path, default=Path.cwd())
    diff_cmd.add_argument('--base', required=True, help='base Git revision (e.g. HEAD~1 or start commit)')
    diff_cmd.add_argument('--full-out', type=Path, help='new external file for all unabridged change records')
    diff_cmd.add_argument('--head', default='HEAD', help='head Git revision (default: HEAD)')
    diff_cmd.add_argument('--fail-on-relaxation', action='store_true', help='exit 2 if any limit/corner/check relaxation is detected')
    diff_cmd.add_argument('--json', action='store_true')
    diff_cmd.set_defaults(handler=_pre_hg1_diff)

    sp_cmd = parsers['spice-check']
    sp_cmd.add_argument('file', type=Path, help='path to SPICE .spice/.cdl subcircuit file')
    sp_cmd.add_argument('--subckt', help='expected .subckt name')
    sp_cmd.add_argument('--allow-prefix', action='append', help='allowed PDK subcircuit/model prefix (repeatable)')
    sp_cmd.add_argument('--allow-model', action='append', help='exact allowed model/subckt name (repeatable)')
    sp_cmd.add_argument('--allow-ideal', action='append', help='allowed primitive element letter e.g. M, C (repeatable; X always allowed)')
    sp_cmd.add_argument('--allow-multiple-subckts', action='store_true', help='permit helper .subckt definitions in the same file')
    sp_cmd.add_argument('--max-ideal-cap-ff', type=int, default=None, help='max single ideal capacitor value in fF (accounts for m= multiplier)')
    sp_cmd.add_argument('--max-total-ideal-cap-ff', type=int, default=None, help='max total ideal capacitance across netlist in fF')
    sp_cmd.add_argument('--max-ideal-count', type=int, default=None, help='max total count of ideal passive/source elements')
    sp_cmd.add_argument('--forbid-signal-ideal-cap', action='store_true', help='reject ideal capacitors whose terminals are both signal nets')
    sp_cmd.add_argument('--forbid-expr-params', action='store_true', help='reject braced {...} or quoted expression device parameters')
    sp_cmd.add_argument('--allow-param', action='append', help='optional allowlist of device parameter names (repeatable)')
    sp_cmd.add_argument('--json', action='store_true')
    sp_cmd.set_defaults(handler=_spice_check)

    from prism_core.schemas import SCHEMA_NAMES
    sc_cmd = parsers['schema']
    sc_mode = sc_cmd.add_mutually_exclusive_group(required=True)
    sc_mode.add_argument('--list', action='store_true', help='list all canonical PRISM structured output schemas')
    sc_mode.add_argument('--name', choices=SCHEMA_NAMES, help='export JSON Schema for --output-schema / submit_result')
    sc_mode.add_argument('--validate', choices=SCHEMA_NAMES, help='validate subagent JSON output (exits 1 with repair prompt on error)')
    sc_cmd.add_argument('--root', type=Path, help='optional chip root to bind plan.json enums and cross-vendor models')
    sc_cmd.add_argument('--work', help='optional Work ID to bind write_scope file enum on work_design_patch')
    sc_cmd.add_argument('--donors', help='optional comma-separated eligible Meso donor Work IDs')
    sc_cmd.add_argument('--input', default='-', help='JSON payload path or - for stdin (used with --validate)')
    sc_cmd.add_argument('--review-context', type=Path, help='current evidence and role-specific IDs for Critic or Challenger')
    sc_cmd.add_argument('--layer0', type=Path, help='optional same-candidate Layer-0 for --validate hg2_reviewer_audit')
    sc_cmd.add_argument('--json', action='store_true')
    sc_cmd.set_defaults(handler=_schema_cmd)

    rp_cmd = parsers['ralplan']
    rp_cmd.set_defaults(handler=_ralplan_cmd)
    rp_sub = rp_cmd.add_subparsers(dest='ralplan_action', required=True)
    rp_run = rp_sub.add_parser('run', help='execute Pre-HG1 ralplan headlessly from a JSON args file')
    rp_run.add_argument('--root', type=Path, default=Path.cwd())
    rp_run.add_argument('--args', type=Path, required=True, help='JSON file with workflow arguments (read directly, never via LLM)')
    rp_run.add_argument('--out-dir', type=Path, required=True, help='external output directory for canonical artifacts')
    rp_run.add_argument('--json', action='store_true')
    rp_run.set_defaults(handler=_ralplan_cmd)

    rp_status = rp_sub.add_parser('status', help='inspect status and exit code of a ralplan run directory')
    rp_status.add_argument('run_dir', type=Path)
    rp_status.add_argument('--json', action='store_true')
    rp_status.set_defaults(handler=_ralplan_cmd)

    rp_collect = rp_sub.add_parser('collect', help='collect hashed/named outputs into canonical blueprint/challenger/critic/evidence JSON')
    rp_collect.add_argument('run_dir', type=Path)
    rp_collect.add_argument('--out-dir', type=Path, default=None)
    rp_collect.add_argument('--json', action='store_true')
    rp_collect.set_defaults(handler=_ralplan_cmd)

    et_cmd = parsers['epoch-transition']
    et_cmd.add_argument('--root', type=Path, default=Path.cwd())
    et_cmd.add_argument('--repo-id', type=int, required=True)
    et_cmd.add_argument('--hg1-manifest', type=Path, required=True)
    et_cmd.add_argument('--layer0', type=Path, required=True)
    et_cmd.add_argument('--audit', type=Path, required=True)
    et_cmd.add_argument('--evidence-graph', type=Path, default=None)
    et_cmd.add_argument('--amendments-folder', type=Path, default=None)
    et_cmd.add_argument('--handoff-out', type=Path, default=None)
    et_cmd.add_argument('--transition-cert-out', type=Path, default=None)
    et_cmd.add_argument('--json', action='store_true')
    et_cmd.set_defaults(handler=_epoch_transition)

    cv_cmd = parsers['ci-verifier']
    cv_cmd.add_argument('--root', type=Path, required=True)
    cv_cmd.add_argument('--repo-id', type=int, required=True)
    cv_cmd.add_argument('--base-sha', required=True)
    cv_cmd.add_argument('--head-sha', required=True)
    cv_cmd.add_argument('--merge-sha', required=True)
    cv_cmd.add_argument('--prism-frozen', default='false')
    cv_cmd.add_argument('--json', action='store_true', default=True)
    cv_cmd.set_defaults(handler=_ci_verifier)
