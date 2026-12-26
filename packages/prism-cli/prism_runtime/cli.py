"""Development CLI. The local mock gate has no official promotion authority."""
import argparse
import sys
from pathlib import Path
from subprocess import TimeoutExpired

import yaml

from prism_core.canonical import canonical
from prism_core.merkle import evaluate
from prism_core.review import DISTILL, HG1, HG2

from .audit import audit_project
from .ci import gate_ci, write_runner_digest
from .documents import load_dag, load_json, parse_json, read_file
from .gate import gate_check
from .git_snapshot import require_external
from .receipts import work_receipt
from .reviews import review_project
from .scaffold import MODELS, initialize, sync
from .search import search


def _toolchain_cmd(args):
    from .toolchain_runner import check_toolchain, plan_toolchain
    if args.action == 'plan':
        report = plan_toolchain(
            args.root,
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


def _dashboard(args):
    from .dashboard import serve
    return serve(args)


def _oracle_l1(args):
    from .git_snapshot import git
    from .oracle_runner import run_l1_oracle
    rev = args.revision or git(args.root, 'rev-parse', 'HEAD').decode().strip()
    report = run_l1_oracle(args.root, rev, oracle_cmd=args.oracle_cmd, timeout=args.timeout)
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(f'ORACLE L1 · {report["commit_sha"][:12]} · blockers={report["measurement"]["blockers"]}')
    return 0 if not report['measurement']['blockers'] else 1


def _oracle_work(args):
    from .git_snapshot import git
    from .oracle_runner import run_work_oracle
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
        args.root, args.frozen, cand, args.work,
        repo_id=args.repo_id, allow_unfrozen_dry_run=args.dry_run_unfrozen,
        freeze_attestation=args.freeze_attestation,
        expected_oracle_sha256=args.oracle_sha256, trial_ledger=args.trial_ledger,
        artifacts_out=args.artifacts_out,
        timeout=args.timeout,
        patch=patch_doc,
    )
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(f'ORACLE WORK · {args.work}: {report["gate"]["result"]} · margins={report["gate"]["margins"]}')
    return 0 if report['gate']['result'] == 'Pass' else 1


def _oracle_dag(args):
    from .git_snapshot import git
    from .oracle_runner import run_chip_dag, run_chip_pr_ci
    if args.pr_merge:
        if not args.candidate:
            raise ValueError('--pr-merge requires explicit --candidate <HEAD_SHA>')
        ci_rep = run_chip_pr_ci(
            args.root, args.frozen, args.candidate, args.pr_merge,
            max_workers=args.workers, timeout=args.timeout, scheduler=args.scheduler,
        )
        if args.json:
            print(canonical(ci_rep).decode('utf-8'))
        else:
            print(f'ORACLE PR CI · {ci_rep["phase"]} · {ci_rep["result"]}')
        return 0 if ci_rep['result'] == 'Pass' else 1

    from .progress import resolve_default_progress_path
    cand = args.candidate or git(args.root, 'rev-parse', 'HEAD').decode().strip()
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
        artifacts_out=args.artifacts_out,
        meso_propose=not args.no_meso,
        max_workers=args.workers,
        timeout=args.timeout,
        scheduler=args.scheduler,
        progress_out=eff_progress,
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
    b_verdict = (report['dag_status']['nodes'].get('A_budget_check') or {}).get('verdict')
    integ_failed = any(
        (res.get('gate') or {}).get('result') != 'Pass'
        for res in (report.get('integration_results') or {}).values()
    )
    cbs = report.get('compute_budget_status') or {}
    budget_stopped = (
        bool(report.get('budget_stopped_works'))
        or bool(cbs.get('hard_stop'))
        or cbs.get('status') in ('STOP', 'UNVERIFIED')
    )
    incomplete_works = any(
        isinstance(info, dict) and info.get('kind') == 'Work' and info.get('status') != 'Valid'
        for info in ((report.get('dag_status') or {}).get('nodes') or {}).values()
    )
    if budget_stopped:
        return 2
    return 0 if (not report['failed_works'] and b_verdict != 'Fail' and not integ_failed and not incomplete_works) else 1


def _interview_check(args):
    from prism_core.pre_hg1 import check_planning_essentials, evaluate_interview_ambiguity, synthesize_skipped_intent
    from prism_core.plan import PLAN_PATH
    from .documents import parse_quantities
    from .git_snapshot import git
    from .progress import emit_interview_progress, resolve_default_progress_path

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
            max_ambiguity_permille=350,
            min_dimension_clarity_permille=700,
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

    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        from .pre_hg1_runner import format_interview_report_text
        print(format_interview_report_text(report))
    return 0 if report['ready_for_ralplan'] else 1


def _interview_cmd(args):
    import json
    from prism_core.plan import PLAN_PATH
    from .documents import parse_quantities
    from .git_snapshot import git
    from .pre_hg1_runner import build_starter_intent_spec, format_interview_report_text, run_interview_turn
    from .progress import emit_interview_progress, resolve_default_progress_path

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

    report = run_interview_turn(
        intent_path,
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
        who=args.who or args.decision_source,
        clarity_permille=args.clarity,
        evidence_basis=args.evidence_basis,
        keep_question=bool(args.keep_question),
        log_path=args.log,
        export_out=args.export_out,
        max_ambiguity_permille=args.max_ambiguity_permille,
        min_dimension_clarity_permille=args.min_dimension_clarity_permille,
    )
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

    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(format_interview_report_text(report))
        if report.get('turn_logged'):
            print(f'TURN LOGGED -> {report["log_path"]}')
    return 0 if report['ready_for_ralplan'] else 1


def _ralplan_evidence(args):
    from .pre_hg1_runner import run_ralplan_evidence_pass
    report = run_ralplan_evidence_pass(
        args.root,
        args.revision,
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
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(
            f'RALPLAN EVIDENCE · {report["commit_sha"][:12]} · {report["status"]} '
            f'· snapshot={report["snapshot_sha256"][:12]}'
        )
    return 0 if report['status'] == 'EVIDENCE_READY' else 1


def _ralplan_check(args):
    from prism_core.dag import compile_dag
    from prism_core.plan import PLAN_PATH, validate_plan
    from prism_core.pre_hg1 import evaluate_pre_hg1_gate, synthesize_skipped_intent
    from .documents import parse_dag, parse_quantities
    from .git_snapshot import Revision, git
    from .pre_hg1_runner import compute_pre_hg1_snapshot_sha256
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

    prior_guards = load_json(args.prior_guards) if args.prior_guards is not None else None
    if str(args.ralplan) == '-':
        raw_ralplan = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
        if len(raw_ralplan) > 4 * 1024 * 1024:
            raise ValueError('ralplan stdin payload exceeds 4 MiB')
        ralplan = parse_json(raw_ralplan)
    else:
        ralplan = load_json(args.ralplan)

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
    return 0 if gate['freeze_allowed'] else 1


def _hg1_dossier(args):
    from .pre_hg1_runner import compile_hg1_pdr_bundle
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
    prior_guards = load_json(args.prior_guards) if args.prior_guards is not None else None
    priors = load_json(args.bayesian_priors) if args.bayesian_priors is not None else None
    extra_vis: dict[str, str] = {}
    if args.visuals_dir is not None and args.visuals_dir.is_dir():
        for svg_file in sorted(args.visuals_dir.glob('*.svg')):
            extra_vis[svg_file.name] = svg_file.read_text(encoding='utf-8')
    bundle = compile_hg1_pdr_bundle(
        root=args.root,
        intent_spec=intent,
        ralplan=ralplan,
        output_dir=args.output,
        revision=args.revision,
        models=models,
        prior_guards=prior_guards,
        bayesian_priors=priors,
        extra_visuals=extra_vis,
        max_ambiguity_permille=args.max_ambiguity_permille,
        min_dimension_clarity_permille=args.min_dimension_clarity_permille,
        min_reserve_permille=args.min_reserve_permille,
        skip_interview=bool(args.skip_interview),
        progress_out=args.progress_out,
    )
    ssot = bundle['ssot']
    payload = {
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
            f'HG1 DOSSIER · {bundle["manifest"]["project"]} (Rev. {bundle["manifest"]["epoch"]}) · '
            f'{ssot["overall_status"]} · freeze_allowed={ssot["freeze_allowed"]}'
        )
    return 0 if ssot['freeze_allowed'] else 1


def _pre_hg1_diff(args):
    from prism_core.pre_hg1_diff import compute_pre_hg1_condition_diff
    from .git_snapshot import Revision, git
    base_rev = git(args.root, 'rev-parse', args.base).decode().strip()
    head_rev = git(args.root, 'rev-parse', args.head or 'HEAD').decode().strip()
    base_files = Revision.at(args.root, base_rev).read_head()
    head_files = Revision.at(args.root, head_rev).read_head()
    report = compute_pre_hg1_condition_diff(
        base_files,
        head_files,
        base_revision=base_rev,
        head_revision=head_rev,
    )
    payload = {**report, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    else:
        print(f'PRE-HG1 DIFF · {base_rev[:8]}..{head_rev[:8]} · {report["summary"]}')
        for rel in report['relaxations']:
            print(f'  [RELAXATION] {rel["file"]} · {rel["target"]}: {rel["detail"]}')
    if args.fail_on_relaxation and report['relaxation_detected']:
        return 2
    return 0


def _spice_check(args):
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


def _compile_graph(args):
    from prism_core.dag import compile_dag
    from prism_core.graph_compiler import compile_execution_graph
    from prism_core.plan import PLAN_PATH
    from .documents import parse_dag, parse_quantities
    from .git_snapshot import Revision, git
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


def _schema_cmd(args):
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
    res = validate_structured_output(
        args.validate,
        instance,
        plan=plan,
        models=models,
        work_id=args.work,
        eligible_donors=donors,
    )
    payload = {**res, 'can_promote': False, 'can_approve_from_file': False}
    if args.json:
        print(canonical(payload).decode('utf-8'))
    elif res['valid']:
        print(f'SCHEMA VALID · {args.validate} · sha256={res["payload_sha256"][:12]}')
    else:
        print(res['repair_instruction'])
    return 0 if res['valid'] else 1


def _hg2_layer0(args):
    from .hg2_chip import build_layer0_from_dag
    report = build_layer0_from_dag(
        args.root,
        args.dag_report,
        args.hg1_manifest,
        revision=args.revision,
        candidate_id=args.candidate_id,
        ci_run_id=args.ci_run_id,
        artifacts_dir=args.artifacts_dir,
        trial_ledger=args.trial_ledger,
        spent_usd_cents=args.spent_usd_cents,
        spent_cpu_minutes=args.spent_cpu_minutes,
        spent_tokens=args.spent_tokens,
        output_path=args.output,
    )
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(
            f'HG2 LAYER0 · {report["layer0"]["candidate_id"]} · '
            f'all_can_tapeout={report["all_can_tapeout"]} · sha256={report["layer0_sha256"][:12]}'
        )
    return 0 if report['all_can_tapeout'] else 1


def _hg2_decision(args):
    from . import hg2_chip
    if args.inspect:
        return hg2_chip.inspect_hg2(
            args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
            layer0_path=args.layer0, audit_path=args.audit,
            models_path=args.models, hg2_manifest_path=args.hg2_manifest,
            hg1_commit=args.hg1_commit, artifacts_dir=args.artifacts_dir,
        )
    if args.verify_preship:
        return hg2_chip.verify_preship(
            args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
            layer0_path=args.layer0, audit_path=args.audit,
            models_path=args.models, hg2_manifest_path=args.hg2_manifest,
            hg1_commit=args.hg1_commit, artifacts_dir=args.artifacts_dir,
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
            ttl_sec=args.ttl_sec,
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
        challenge_sha256=args.challenge_sha256,
    )


def _hg2_dossier(args):
    from prism_core.canonical import digest
    from prism_core.hg2_dossier import build_manifest
    from prism_core.knowledge import extract_bayesian_priors, extract_compiled_guards
    from .brief import hg2_dossier, hg2_reviewer_audit
    from .documents import publish
    from .review_sheet import (
        compile_review_html,
        evaluate_signoff_ssot,
        hg2_review_md,
        render_margin_heatmap_svg,
        render_uncertainty_regret_svg,
    )
    from .trial_ledger import load_trial_ledger, project_trials_for_graph
    layer0 = load_json(args.layer0)
    audit = load_json(args.audit)
    models_doc = load_json(args.models)
    models = models_doc['models'] if isinstance(models_doc, dict) and 'models' in models_doc else models_doc
    priors = load_json(args.bayesian_priors) if getattr(args, 'bayesian_priors', None) is not None else None
    manifest = build_manifest(layer0, audit, models)
    trials = None
    if args.trial_ledger is not None:
        records = load_trial_ledger(args.trial_ledger)
        trials = project_trials_for_graph(records, current_candidate_id=manifest['candidate_id'])
    ssot = evaluate_signoff_ssot(manifest, audit, trials=trials, bayesian_priors=priors)
    if not ssot['tapeout_allowed'] and manifest['escalation_state'] in ('READY_FOR_HUMAN', 'READY_WITH_WAIVERS'):
        manifest = {
            **manifest,
            'escalation_state': 'BLOCKED_LAYER0' if ssot['hard_blockers'] else 'BLOCKED_PENDING_CHECKS',
        }
    svg_map: dict[str, str] = {}
    vis_dir = args.layer0.parent / 'visuals'
    if vis_dir.is_dir():
        for svg_file in sorted(vis_dir.glob('*.svg')):
            svg_map[svg_file.name] = svg_file.read_text(encoding='utf-8')
    if 'hg2_margin_dashboard.svg' not in svg_map and ssot.get('derived_scorecard'):
        svg_map['hg2_margin_dashboard.svg'] = render_margin_heatmap_svg(ssot['derived_scorecard'])
    lp_traj = (ssot['loop_posterior'].get('uncertainty_trajectory') or [])
    if 'hg2_uncertainty_regret.svg' not in svg_map and len(lp_traj) >= 2:
        svg_map['hg2_uncertainty_regret.svg'] = render_uncertainty_regret_svg(ssot['loop_posterior'])

    compiled_guards = extract_compiled_guards(ssot['evidence_graph'])
    next_priors = extract_bayesian_priors(ssot['evidence_graph'])
    audit_md = hg2_reviewer_audit(manifest, audit)
    dossier_md = hg2_dossier(manifest, audit)
    review_md = hg2_review_md(manifest, audit, trials=trials, ssot=ssot)
    review_html = compile_review_html(f'[HG2] Pre-Tapeout Signoff Review · {manifest["project"]}',
                                      review_md, svg_map, manifest, ssot=ssot)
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
        from .progress import emit_hg2_dossier_progress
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
        print(f'HG2 DOSSIER · {manifest["candidate_id"]} · {manifest["escalation_state"]} · '
              f'waivers={manifest["required_waiver_ids"]}')
    return 0 if (manifest['escalation_state'] in ('READY_FOR_HUMAN', 'READY_WITH_WAIVERS') and ssot['tapeout_allowed']) else 1


def _status(args):
    report = evaluate(load_dag(args.dag), load_json(args.snapshot),
                      load_json(args.passes) if args.passes else None)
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


def _gate(args):
    report = gate_check(args.root, args.base, args.node, fast=args.fast, output=args.output)
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(f'MOCK · {report["run"]} · {args.node}: {report["result"]} (no promotion)')
        print('budget:', report['budget'])
        if report['failures']:
            print('failures:', ', '.join(report['failures']))
    return 0 if report['result'] == 'Pass' else 1


def _receipt(args):
    return work_receipt(args.root, args.base, args.node, args.ci_sha, branch=args.branch)


def _ci(args):
    report = gate_ci(args.root, args.base, args.head, args.merge, mode=args.mode,
                     engine_sha=args.engine_sha, output=args.output)
    if args.actions_receipt and report['result'] == 'Pass':
        write_runner_digest(args.root, report, args.output)
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(f'{args.mode.upper()} PR merge {args.merge} · {report["node"]}: {report["result"]} (no promotion)')
    return 0 if report['result'] == 'Pass' else 1


def _enroll(args):
    from .approval import enroll
    return enroll(args)


def _trustful(args):
    from .trustful import run
    return run(args)


def _tt_stage(args):
    from .tt_origin import stage
    return stage(args)


def _tt_origin(args):
    from .tt_origin import verify
    return verify(args)


def _tt_rebuild(args):
    from .dac_rebuild import run
    return run(args)


def _tt_inspect(args):
    from .tt_inspect import run
    return run(args)


def _tt_repo_check(args):
    from .tt_chip import repo_check
    return repo_check(args)


def _tt_rename_check(args):
    from .tt_chip import rename_check
    return rename_check(args)


def _tt_chip_import(args):
    from .tt_chip import chip_import
    return chip_import(args)


def _tt_chip_stage(args):
    from .tt_chip import chip_stage
    return chip_stage(args)


def _tt_chip_verify(args):
    from .tt_chip import chip_verify
    return chip_verify(args)


def _undine_work(args):
    from .undine_work import run
    return run(args)


def _decision(args):
    from . import gate_card
    if args.serve_card:
        return gate_card.serve(args)
    if args.request_card is not None:
        return gate_card.request(args)
    from .approval import decide
    return decide(args.root, args.repo_id, args.engine_root, args.engine_sha, args.ci_sha,
                  activate=args.activate, status=args.status,
                  export_response=args.export_response, latest=args.latest, mode=args.mode,
                  commit=getattr(args, 'commit', None),
                  export_freeze_attestation_path=getattr(args, 'export_freeze_attestation', None),
                  freeze_attestation_out=getattr(args, 'freeze_attestation_out', None))


def _hg1_request(args):
    if args.mode == 'undine':
        from .undine_ci import request_branch
        return request_branch(args.root, args.base, args.epoch, args.ci_sha, args.engine_root, args.engine_sha,
                              args.submission, args.sha256, args.evidence, args.manifest_sha256, branch=args.branch)
    if any((args.evidence, args.manifest_sha256, args.engine_root, args.engine_sha)):
        raise ValueError('native options require explicit Undine mode')
    from .phase0 import hg1_request
    return hg1_request(args.root, args.base, args.epoch, args.ci_sha, args.submission, args.sha256,
                       branch=args.branch)


def _observe(args):
    from .observe import verify_external
    return verify_external(args.root, args.base, args.head, args.merge, repo=args.repo, repo_id=args.repo_id,
                           number=args.pr, engine=args.engine_root, engine_sha=args.engine_sha,
                           ci_sha=args.ci_sha, submission=args.submission, sha256_pin=args.sha256,
                           feedback=args.feedback, mode=args.mode, evidence=args.evidence,
                           manifest_pin=args.manifest_sha256)


def _json_command(args):
    result = args.operation(args)
    print(canonical(result).decode('utf-8'))
    if args.command == 'undine-work' and result.get('screen', {}).get('result') == 'Fail':
        return 1
    if args.command in ('tt-repo-check', 'tt-rename-check', 'tt-chip-import') and result.get('ok') is False:
        return 1
    return 0


def _budget(args):
    report = audit_project(args.root, gate=args.gate, exhausted=args.exhausted, evidence_sha=args.evidence_sha256)
    if args.json:
        print(canonical(report).decode('utf-8'))
    else:
        print(f'MOCK · A_budget_check: {report["check"]} (no promotion or ECO approval)')
        for key, row in report['blocks'].items():
            source = 'measured' if row['measured'] is not None else 'estimate'
            print(f'{key}: {source} {row["effective"]} · slack {row["slack"]}')
        for metric, total in report['forecast'].items():
            print(f'{metric} ({report["rules"][metric]}): {total["used_ceil"]}/{report["limits"][metric]}'
                  f' · remaining {total["remaining_floor"]}')
        for signal in report['eco']:
            print(f'ECO: {signal["receiver"]} · {signal["route"]} · {signal["deficit"]}')
        if report['flags']:
            print('flags:', ', '.join(report['flags']))
    return 1 if report['flags'] else 0


def _eco(args):
    from .eco import MAX_REQUEST, eco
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


def _work_pr(args):
    from .work_pr import work_pr
    if args.publish is not None:
        from . import release
        if not args.engine_root or not args.engine_sha:
            raise ValueError('publishing requires external --engine-root and --engine-sha')
        release.verify_engine(args.root, args.engine_root, args.engine_sha, args.ci_sha)
    return work_pr(args.root, args.node, args.base, args.ci_sha, args.candidates, args.sha256,
                   branch=args.branch, publish=args.publish, head=args.head)


def _search(args):
    request = None
    if args.command != 'prepare' or args.charter:
        path = getattr(args, 'candidates', '-')
        if path != '-':
            require_external(args.root, Path(path))
        raw = sys.stdin.buffer.read(102401) if path == '-' else read_file(Path(path))
        if len(raw) > 102400:
            raise ValueError('search request exceeds 100 KiB')
        request = parse_json(raw)
    report = search(args.root, args.node, args.base, args.ci_sha, args.command, request,
                    retry_sha=getattr(args, 'retry_sha256', None))
    print(canonical(report).decode('utf-8'))
    return 1 if report.get('status') in ('exhausted', 'vetoed') else 0


def _review(args):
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
        from .undine_phase0 import review
        report = review(args.root, args.ci_sha, args.engine_root, args.engine_sha, output=args.output,
                        evidence=args.evidence, pin=args.sha256, submission=submission, dac_numerics=diagnostic)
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


def _launch(args):
    from .doctor import launch
    rest = args.pi_args
    return launch(Path.cwd(), args.engine_root, args.engine_sha, args.ci_sha,
                  rest[1:] if rest[:1] == ['--'] else rest, mode=args.mode)


def _setup(args):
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
        from .doctor import doctor
        report = doctor(args.root, mode=args.mode, strict=args.strict, expected_ci=args.ci_sha,
                        engine=args.engine_root, engine_sha=args.engine_sha)
    if args.json:
        print(canonical(report).decode('utf-8'))
    elif args.command == 'doctor':
        for item in report['checks']:
            print(f'{item["status"]:5} {item["name"]}: {item["detail"]}')
    elif args.command == 'init':
        print(f'{args.mode.upper()}: {report["files"]} files initialized; no commits or approvals. Run prism doctor --strict.')
    else:
        print(f'{report["operation"]}: {"OK" if report["ok"] else "FAIL"}')
        for key in ('changed', 'unexpected'):
            for path in report[key]:
                print(f'{key}: {path}')
    return 0 if report.get('ok', True) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog='prism', description='PRISM v0.3.1 development CLI')
    commands = parser.add_subparsers(required=True, dest='command')
    dashboard = commands.add_parser('dashboard', help='open a local development monitor without gate authority')
    dashboard.set_defaults(handler=_dashboard, json=False)
    dashboard.add_argument('--mode', choices=['mock', 'undine', 'chip'],
                           help='display mode (auto-detected from prism.json when --root or cwd is a chip repo)')
    dashboard.add_argument('--root', type=Path, help='chip repository root to auto-detect mode and latest progress state')
    dashboard.add_argument('--demo', action='store_true', help='show bundled reference allocations instead of empty state')
    dashboard.add_argument('--open', action='store_true', help='attempt to open the local dashboard URL in the default browser')
    sources = dashboard.add_mutually_exclusive_group()
    sources.add_argument('--report', type=Path, help='watch one explicitly selected PRISM JSON report')
    sources.add_argument('--pi', action='store_true', help=argparse.SUPPRESS)
    dashboard.add_argument('--instruction-queue', type=Path,
                           help='optional JSONL queue file to persist user instructions when running without --pi')
    init = commands.add_parser('init', help='initialize a local chip, Mock, or pinned Undine Phase 0 repository')
    init.add_argument('--spec', type=Path, help='Undine only: absolute path to the pinned Stage 0 or Stage 1 specification')
    sync = commands.add_parser('sync', help='regenerate managed files or compare their exact bytes')
    doctor = commands.add_parser('doctor', help='inspect the project, Pi runtime and external release pins')
    for command in (init, sync, doctor):
        command.set_defaults(handler=_setup)
        command.add_argument('--root', type=Path, default=Path.cwd())
        command.add_argument('--ci-sha', required=command is init, help='trusted workflow commit, 40 lowercase hex digits')
        command.add_argument('--json', action='store_true')
    init.add_argument('--mode', required=True, choices=['mock', 'undine', 'chip'])
    for role in ('architect', 'builder', 'reviewer'):
        init.add_argument('--' + role, help='provider/model:thinking')
    sync.add_argument('--check', action='store_true', help='never write changes')
    doctor.add_argument('--mode', choices=['mock', 'undine', 'chip'])
    doctor.add_argument('--strict', action='store_true')
    doctor.add_argument('--engine-root', type=Path, help='trusted external PRISM Git checkout')
    doctor.add_argument('--engine-sha', help='trusted CLI and Pi extension commit')
    launch = commands.add_parser('launch', help='start Pi using the exact extensions tested by strict diagnosis')
    launch.add_argument('--mode', choices=['mock', 'undine', 'chip'], required=True)
    launch.add_argument('--engine-root', type=Path, required=True)
    launch.add_argument('--engine-sha', required=True)
    launch.add_argument('--ci-sha', required=True)
    launch.add_argument('pi_args', nargs=argparse.REMAINDER)
    launch.set_defaults(handler=_launch, json=False)
    status = commands.add_parser('dag-status', help='inspect mock Merkle validity; never an official gate')
    status.set_defaults(handler=_status, mode='mock')
    status.add_argument('--dag', type=Path, default=Path('governance/dag.yaml'))
    status.add_argument('--snapshot', type=Path, required=True)
    status.add_argument('--passes', type=Path, help='latest mock pass records; defaults to none')
    status.add_argument('--json', action='store_true')
    gate = commands.add_parser('gate-check', help='run a scoped local mock check; never an official gate')
    gate.set_defaults(handler=_gate)
    gate.add_argument('--mode', required=True, choices=['mock'])
    gate.add_argument('--root', type=Path, default=Path.cwd())
    gate.add_argument('--base', required=True, help='trusted base commit (40 lowercase hex digits)')
    gate.add_argument('--node', required=True)
    gate.add_argument('--fast', action='store_true', help='try unstaged DUT edits at tt; never create a receipt')
    gate.add_argument('--output', type=Path, help='new evidence directory outside the worktree')
    gate.add_argument('--json', action='store_true')
    receipt = commands.add_parser('work-receipt', help='reverify unchanged Mock Work; dry-run or receipt-only ref')
    receipt.set_defaults(handler=_json_command, operation=_receipt)
    receipt.add_argument('--mode', required=True, choices=['mock'])
    receipt.add_argument('--root', type=Path, required=True)
    for arg in ('base', 'node', 'ci-sha'):
        receipt.add_argument('--'+arg, required=True)
    receipt.add_argument('--branch', action='store_true')
    receipt.add_argument('--json', action='store_true', required=True)
    ci = commands.add_parser('gate-ci', help='independently replay an Undine HG1, DAC Work or Mock PR gate')
    ci.set_defaults(handler=_ci)
    ci.add_argument('--mode', required=True, choices=['mock', 'undine'])
    ci.add_argument('--engine-sha', help='Undine: trusted engine commit from the reusable workflow')
    ci.add_argument('--output', type=Path, help='Undine: new external runner evidence directory')
    ci.add_argument('--root', type=Path, required=True)
    for ref in ('base', 'head', 'merge'):
        ci.add_argument('--' + ref, required=True, help=f'pull_request {ref} SHA (40 lowercase hex digits)')
    ci.add_argument('--json', action='store_true')
    ci.add_argument('--actions-receipt', action='store_true', help='runner only: emit the passing subject digest')
    hg1 = commands.add_parser('hg1-request', help='prepare a local Phase 0 verification request, never a Freeze')
    hg1.add_argument('--epoch', type=int, required=True)
    hg1.add_argument('--branch', action='store_true', help='create a local request ref only')
    observe = commands.add_parser('ci-verify', help='read GitHub API and match the current test merge to pinned CI')
    observe.add_argument('--repo', required=True)
    observe.add_argument('--pr', type=int, required=True)
    observe.add_argument('--head', required=True)
    observe.add_argument('--merge', required=True)
    observe.add_argument('--feedback', type=Path, help='optional subject-bound HG1 Reject draft, not a decision')
    intake = commands.add_parser('hg1-intake', help='import a completed Personal Pi review on the original base')
    intake.add_argument('--pi-run', type=Path, required=True)
    intake.add_argument('--pi-manifest-sha256', required=True)
    intake.add_argument('--evidence', type=Path, required=True)
    intake.add_argument('--pr', type=int, required=True)
    for ref in ('base', 'head', 'merge'):
        intake.add_argument('--'+ref, required=True)
    decision = commands.add_parser('hg1-decision', help='Personal HG1: checkpoint, signed ruling or manual merge')
    action = decision.add_mutually_exclusive_group()
    action.add_argument('--serve-card', action='store_true', help='serve a single verified foreground card to Pi')
    action.add_argument('--request-card', type=int, metavar='UID', help='request a foreground card from the operator UID')
    action.add_argument('--activate', action='store_true', help='create the external G1 binding after manual merge')
    action.add_argument('--status', action='store_true', help='revalidate an existing G1 binding')
    action.add_argument('--latest', action='store_true', help='verify history and show the last ruling without activating it')
    action.add_argument('--export-response', type=Path, help='write latest verified response to a new external file')
    action.add_argument('--export-freeze-attestation', type=Path,
                        help='chip mode (Gate): export a signed read-only HG1 Freeze attestation for Worker verification')
    decision.add_argument('--commit', help='chip mode --activate/--status: target frozen Git commit SHA (default: HEAD)')
    decision.add_argument('--freeze-attestation-out', type=Path,
                          help='chip mode --activate: also export a signed read-only HG1 Freeze attestation to this external path')
    trustful = commands.add_parser('hg1-trustful', allow_abbrev=False,
                                   help='trustful mode: register or sign with a local key (interactive TTY or chat flags)')
    signing = trustful.add_mutually_exclusive_group(required=True)
    signing.add_argument('--register', action='store_true', help='new repository only, cannot replace Strict')
    signing.add_argument('--inspect', action='store_true',
                         help='chip mode: read-only inspection of HG1 subject_sha256 and approval card')
    signing.add_argument('--checkpoint-run', type=Path, help='completed foreground Pi run to confirm')
    signing.add_argument('--decision', choices=('Approve', 'Reject'),
                         help='chat-delegated trustful decision (requires --confirm-subject)')
    signing.add_argument('--activate', action='store_true',
                         help='chip mode: activate an approved v1 HG1 Freeze into the Personal ledger')
    signing.add_argument('--latest', action='store_true',
                         help='verify Personal ledger history and show the latest HG1 ruling')
    signing.add_argument('--revoke', action='store_true', help='confirm revocation of the latest approval')
    for option in ('repo', 'approver'):
        trustful.add_argument('--'+option, help='required only with --register')
    trustful.add_argument('--commit', help='chip mode --activate: target frozen Git commit SHA (default: HEAD)')
    trustful.add_argument('--freeze-attestation-out', type=Path,
                          help='chip mode --activate: export a signed read-only HG1 Freeze attestation for Worker verification')
    trustful.add_argument('--confirm-register', action='store_true',
                          help='non-interactive confirmation for --register in trustful mode')
    trustful.add_argument('--confirm-subject',
                          help='expected HG1 subject_sha256 for non-interactive Approve/Reject in trustful mode')
    trustful.add_argument('--confirm-repo-id', type=int,
                          help='expected repository ID for non-interactive --revoke in trustful mode')
    trustful.add_argument('--reason', help='Reject理由 (required with non-interactive Reject)')
    trustful.add_argument('--constraints', help='追加制約 (required with non-interactive Reject)')
    trustful.add_argument('--hints', help='方針ヒント (required with non-interactive Reject)')
    trustful.add_argument('--l1-report', type=Path, help='chip mode: external oracle-l1 JSON report')
    trustful.add_argument('--ralplan', type=Path, help='chip mode: external CONSENSUS_APPROVED ralplan.json')
    trustful.add_argument('--hg1-manifest', type=Path, help='chip mode: external hg1_manifest.json')
    trustful.add_argument('--intent', type=Path, help='chip mode: optional external IntentSpec JSON')
    trustful.add_argument('--skip-interview', action='store_true', help='chip mode: verify without prism-interview')
    stage = commands.add_parser('tt-stage', allow_abbrev=False, help='prepare a reference custom_gds caller offline')
    stage.set_defaults(handler=_json_command, operation=_tt_stage, mode='undine')
    stage.add_argument('--license', type=Path)
    stage.add_argument('--license-sha256')
    origin = commands.add_parser('tt-origin', allow_abbrev=False, help='verify reference custom_gds origin via GitHub GET')
    origin.set_defaults(handler=_json_command, operation=_tt_origin, mode='undine')
    origin.add_argument('--submission', type=Path, required=True)
    for option in ('repo', 'head', 'license-sha256'):
        origin.add_argument('--'+option, required=True)
    for option in ('repo-id', 'run'):
        origin.add_argument('--'+option, type=int, required=True)
    inspect = commands.add_parser('tt-inspect', help='recheck DAC reference streams without gate authority')
    inspect.set_defaults(handler=_json_command, operation=_tt_inspect, mode='undine')
    rebuild = commands.add_parser('tt-rebuild', help='regenerate and measure the DAC reference from frozen inputs')
    rebuild.set_defaults(handler=_json_command, operation=_tt_rebuild, mode='undine')
    rebuild.add_argument('--design', type=Path, required=True)
    rebuild.add_argument('--design-sha256', required=True)
    for command in (stage, origin, inspect, rebuild):
        command.add_argument('--output', type=Path, required=True)
        command.add_argument('--reference', type=Path, required=command is not rebuild)
        command.add_argument('--reference-sha256', required=command is not rebuild)
        command.add_argument('--json', action='store_true', required=True)
    for command in (inspect, rebuild):
        for option in ('tools', 'klayout-deb', 'python', 'magic', 'pdk-root'):
            command.add_argument('--'+option, type=Path, required=True)
        command.add_argument('--submission', type=Path, help='tt_submission ZIP from custom_gds')
        command.add_argument('--pins', type=Path, help='independent expected artifact identity')
    inspect.add_argument('--preview-27a', action='store_true', help='compare the 26e reference with pinned 27a checks only')
    inspect.add_argument('--lvs-zip', type=Path, help='independent LVS diagnostic archive for the same GDS')
    inspect.add_argument('--lvs-sha256', help='independently supplied SHA-256 of the LVS archive')
    work = commands.add_parser('undine-work', help='Personal DAC Work status, measurement or independent receipt check')
    operation = work.add_mutually_exclusive_group(required=True)
    operation.add_argument('--status', action='store_true')
    operation.add_argument('--output', type=Path)
    operation.add_argument('--receipt', type=Path, help='original external measurement directory')
    work.add_argument('--receipt-sha256')
    work.add_argument('--previous', help='compare dependency keys to a previous design commit with --status')
    work.add_argument('--pr', type=int)
    for ref in ('base', 'head', 'merge'):
        work.add_argument('--'+ref)
    for command, handler in ((hg1, _hg1_request), (observe, _observe), (decision, _decision),
                             (intake, _enroll), (trustful, _trustful), (work, _undine_work)):
        command.set_defaults(handler=_json_command, operation=handler)
        command.add_argument('--root', type=Path, required=True)
        command.add_argument('--ci-sha', required=True)
        command.add_argument('--mode', choices=['mock', 'undine'] if command in (hg1, observe)
                             else (['undine', 'chip'] if command in (trustful, decision) else ['undine']), required=True)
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
    budget = commands.add_parser('budget-audit', help='inspect mock chip allocations, forecasts and ECO signals')
    budget.set_defaults(handler=_budget, mode='mock')
    budget.add_argument('--root', type=Path, default=Path.cwd())
    budget.add_argument('--json', action='store_true')
    budget.add_argument('--evidence-sha256', help='trusted gate-check evidence digest, required for saved bundles')
    event = budget.add_mutually_exclusive_group()
    event.add_argument('--gate', type=Path, help='replay a passing full Mock bundle at HEAD')
    event.add_argument('--exhausted', type=Path, help='diagnose a full, budget-only failed attempt at HEAD')
    eco = commands.add_parser('eco', help='replay an exhausted search and verify a Level 1 Mock budget transfer')
    eco.set_defaults(handler=_json_command, operation=_eco)
    eco.add_argument('--request', required=True, help='canonical external ECO archive or - for dry-run stdin')
    eco.add_argument('--mode', required=True, choices=['mock'])
    eco.add_argument('--base', required=True, help='unchanged launch HEAD, not the search comparison base')
    eco.add_argument('--ci-sha', required=True)
    eco.add_argument('--root', type=Path, default=Path.cwd())
    eco.add_argument('--branch', action='store_true', help='create one local ECO proposal ref; no checkout or merge')
    eco.add_argument('--sha256', help='external archive SHA-256, required for --branch')
    eco.add_argument('--json', action='store_true', required=True)
    prepare = commands.add_parser('prepare', help='read one Mock Work and its locked TB; optionally validate a charter')
    prepare.add_argument('--charter', action='store_true', help='check a bound SearchCharter on stdin')
    trial = commands.add_parser('try-design', help='test bounded proposals from stdin in a linked Mock Worktree')
    trial.add_argument('--retry-sha256', help='prior retry digest from the host; required after turn one')
    select = commands.add_parser('select-winner', help='replay all trial commits before Pareto ranking and audit')
    select.add_argument('--candidates', required=True, help='JSON file or - for stdin')
    work_pr = commands.add_parser('work-pr', help='replay external evidence; dry-run unless --branch or --publish')
    work_pr.add_argument('--candidates', type=Path, required=True, help='external Pi candidates archive')
    work_pr.add_argument('--sha256', required=True, help='trusted archive SHA-256 from the Pi run')
    action = work_pr.add_mutually_exclusive_group()
    action.add_argument('--branch', action='store_true', help='create a new local Work branch only')
    action.add_argument('--publish', metavar='OWNER/REPO', help='create a private GitHub draft PR via gh api')
    work_pr.add_argument('--head', help='verified local Work commit, required with --publish')
    work_pr.add_argument('--engine-root', type=Path)
    work_pr.add_argument('--engine-sha')
    work_pr.set_defaults(handler=_json_command, operation=_work_pr)
    for command in (prepare, trial, select):
        command.set_defaults(handler=_search)
    for command in (prepare, trial, select, work_pr):
        command.add_argument('--mode', choices=['mock'], required=True)
        command.add_argument('--ci-sha', required=True)
        command.add_argument('--node', required=True)
        command.add_argument('--base', required=True)
        command.add_argument('--root', type=Path, default=Path.cwd())
        command.add_argument('--json', action='store_true', required=True)
    review = commands.add_parser('review', help='inspect HG1 or HG2 without authorizing a checkpoint')
    review.add_argument('--gate', required=True, choices=(HG1, HG2))
    review.add_argument('--engine-root', type=Path, help='Undine: trusted external engine checkout')
    review.add_argument('--engine-sha', help='Undine: trusted engine revision')
    review.add_argument('--output', type=Path, help='Undine: new external measurement directory')
    review.add_argument('--dac-numerics', action='store_true', help='DAC solver controls only; no HG1 submission')
    review.add_argument('--evidence', type=Path, help='Undine submission: original measurement directory')
    review.add_argument('--sha256', help='Undine submission: trusted ReviewManifest digest')
    distill = commands.add_parser('distill', help='extract measured Epoch knowledge; never advance the Epoch')
    distill.add_argument('--extract', action='store_true', required=True)
    distill.set_defaults(gate=DISTILL)
    epoch_init = commands.add_parser('epoch-init', help='compile the previous packet into an HG1 preview, no transition')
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
    o_l1 = commands.add_parser('oracle-l1', help='run chip verify/ L1 oracle in an isolated read-only sandbox')
    o_l1.add_argument('--root', type=Path, default=Path.cwd())
    o_l1.add_argument('--revision', help='Git commit SHA (default: HEAD)')
    o_l1.add_argument('--oracle-cmd', default='verify/run_l1.py')
    o_l1.add_argument('--timeout', type=int, default=120)
    o_l1.add_argument('--json', action='store_true')
    o_l1.set_defaults(handler=_oracle_l1)
    o_work = commands.add_parser('oracle-work', help='run HG1-frozen verify/ Work oracle with write_scope guard')
    o_work.add_argument('--root', type=Path, default=Path.cwd())
    o_work.add_argument('--frozen', required=True, help='HG1-frozen Git commit SHA')
    o_work.add_argument('--candidate', help='Work candidate Git commit SHA (default: HEAD)')
    o_work.add_argument('--work', required=True, help='Work node ID (e.g. W_analog)')
    o_work.add_argument('--repo-id', type=int, help='Personal ledger repository ID for verified HG1 Freeze')
    o_work.add_argument('--freeze-attestation', type=Path,
                        help='Gate-signed read-only HG1 Freeze attestation JSON for isolated Worker verification')
    o_work.add_argument('--dry-run-unfrozen', action='store_true',
                        help='diagnostic-only local run without HG1 Freeze (sets work_released=false)')
    o_work.add_argument('--oracle-sha256', help='expected HG1-frozen verify/ tree SHA-256')
    o_work.add_argument('--trial-ledger', type=Path, help='external JSONL Trial Ledger path outside chip repo')
    o_work.add_argument('--artifacts-out', type=Path,
                        help='external directory outside chip repo to archive $PRISM_ARTIFACTS_DIR files with SHA-256 verification')
    o_work.add_argument('--patch', help='optional work_design_patch JSON file (outside chip repo) or - for stdin; materializes an unreferenced isolated commit on top of --candidate')
    o_work.add_argument('--timeout', type=int, default=None, help='override oracle timeout in seconds (defaults to plan.json timeouts.oracle_sec or 120)')
    o_work.add_argument('--json', action='store_true')
    o_work.set_defaults(handler=_oracle_work)
    o_dag = commands.add_parser(
        'oracle-dag',
        help='evaluate generic chip Merkle DAG, run parallel Work waves with Early Cutoff, and propose Meso transfers',
    )
    o_dag.add_argument('--root', type=Path, default=Path.cwd())
    o_dag.add_argument('--frozen', required=True, help='HG1-frozen Git commit SHA (or PR base SHA)')
    o_dag.add_argument('--candidate', help='Work candidate Git commit SHA (default: HEAD)')
    o_dag.add_argument('--pr-merge', help='PR test-merge commit SHA for Reusable CI verification')
    o_dag.add_argument('--repo-id', type=int, help='Personal ledger repository ID for verified HG1 Freeze')
    o_dag.add_argument('--freeze-attestation', type=Path,
                       help='Gate-signed read-only HG1 Freeze attestation JSON for isolated Worker verification')
    o_dag.add_argument('--dry-run-unfrozen', action='store_true',
                       help='diagnostic-only local run without HG1 Freeze (sets work_released=false)')
    o_dag.add_argument('--status-only', action='store_true', help='inspect Merkle DAG validity without running oracles')
    o_dag.add_argument('--receipts-in', type=Path, help='external Work receipts JSON for Merkle Early Cutoff')
    o_dag.add_argument('--receipts-out', type=Path, help='external output path for updated Work receipts JSON')
    o_dag.add_argument('--trial-ledger', type=Path, help='external JSONL Trial Ledger path outside chip repo')
    o_dag.add_argument('--artifacts-out', type=Path,
                       help='external directory outside chip repo to archive $PRISM_ARTIFACTS_DIR files and artifact_manifest.json')
    o_dag.add_argument('--no-meso', action='store_true', help='disable automatic Meso Level-1 transfer proposals')
    o_dag.add_argument('--scheduler', choices=('frontier', 'wave'), default='frontier',
                       help='Work scheduling engine: dynamic dependency-frontier (default) or synchronous wave')
    o_dag.add_argument('--workers', type=int, default=4, help='parallel Work execution width (1-8)')
    o_dag.add_argument('--timeout', type=int, default=None, help='override oracle timeout in seconds (defaults to plan.json timeouts.oracle_sec or 120)')
    o_dag.add_argument('--progress-out', type=Path,
                       help='external JSON path updated atomically on each DAG/Work transition for live dashboard')
    o_dag.add_argument('--json', action='store_true')
    o_dag.set_defaults(handler=_oracle_dag)
    h2_l0 = commands.add_parser(
        'hg2-layer0',
        help='deterministically convert verified oracle-dag output (+ archived artifacts) into HG2 Layer-0 signoff JSON',
    )
    h2_l0.add_argument('--root', type=Path, default=Path.cwd())
    h2_l0.add_argument('--dag-report', type=Path, required=True, help='external JSON output from prism oracle-dag --json')
    h2_l0.add_argument('--hg1-manifest', type=Path, required=True, help='external hg1_manifest.json from HG1 freeze')
    h2_l0.add_argument('--revision', help='HG1-frozen Git commit SHA (defaults to dag-report frozen_commit)')
    h2_l0.add_argument('--candidate-id', help='candidate identifier (defaults to cand-<commit[:12]>)')
    h2_l0.add_argument('--ci-run-id', help='CI run identifier (defaults to oracle-dag-<commit[:12]>)')
    h2_l0.add_argument('--artifacts-dir', type=Path, help='optional external --artifacts-out dir to re-hash and bind')
    h2_l0.add_argument('--trial-ledger', type=Path, help='optional external JSONL Trial Ledger for attempt count')
    h2_l0.add_argument('--spent-usd-cents', type=int, default=0)
    h2_l0.add_argument('--spent-cpu-minutes', type=int, default=0)
    h2_l0.add_argument('--spent-tokens', type=int, default=None, help='optional LLM token usage checked against plan.compute_budget.max_tokens')
    h2_l0.add_argument('--output', type=Path, help='optional external output path for Layer-0 JSON')
    h2_l0.add_argument('--json', action='store_true')
    h2_l0.set_defaults(handler=_hg2_layer0)
    h2_dec = commands.add_parser(
        'hg2-decision',
        allow_abbrev=False,
        help='chip/v1 Personal HG2 preflight (--inspect), signing ceremony (--decision), and pre-ship check (--verify-preship)',
    )
    h2_dec.set_defaults(handler=_json_command, operation=_hg2_decision)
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
    h2_dec.add_argument('--audit', type=Path, required=True, help='external Layer-1 Reviewer audit JSON')
    h2_dec.add_argument('--models', type=Path, required=True, help='external prism.json or models JSON')
    h2_dec.add_argument('--hg2-manifest', type=Path, required=True, help='external hg2_manifest.json from hg2-dossier')
    h2_dec.add_argument('--hg1-commit', help='optional HG1-frozen Git commit SHA (defaults to active freeze)')
    h2_dec.add_argument('--artifacts-dir', type=Path, help='optional external --artifacts-out dir to re-hash on disk')
    h2_dec.add_argument('--confirm-subject', help='expected HG2 subject_sha256 (required with --decision)')
    h2_dec.add_argument('--accept-waiver', action='append', help='waiver ID explicitly accepted by human (repeatable)')
    h2_dec.add_argument('--override-reviewer-block', action='store_true', help='override Layer-1 Reviewer P0 block when Layer-0 passed')
    h2_dec.add_argument('--override-reason', help='explicit human rationale required with --override-reviewer-block')
    h2_dec.add_argument('--pivot-counterexample', action='store_true', help='declare counterexample for ECO_ROLLBACK_TO_HG1')
    h2_dec.add_argument('--webauthn-assertion', type=Path, help='external Strict YubiKey WebAuthn assertion JSON')
    h2_dec.add_argument('--challenge-sha256', help='Strict YubiKey Phase 2: challenge_sha256 returned by --prepare-challenge')
    h2_dec.add_argument('--ttl-sec', type=int, default=300, help='Strict YubiKey challenge TTL in seconds (30..900, default 300)')
    h2_dec.add_argument('--json', action='store_true', required=True)
    h2_doc = commands.add_parser('hg2-dossier', help='build 3-layer HG2 manifest, Reviewer Audit, and Dossier')
    h2_doc.add_argument('--layer0', type=Path, required=True, help='Layer-0 CI signoff JSON')
    h2_doc.add_argument('--audit', type=Path, required=True, help='Layer-1 Reviewer audit JSON')
    h2_doc.add_argument('--models', type=Path, required=True, help='prism.json or models JSON')
    h2_doc.add_argument('--trial-ledger', type=Path, help='optional external JSONL Trial Ledger for lineage')
    h2_doc.add_argument('--bayesian-priors', type=Path, help='optional prior Epoch bayesian_priors.json')
    h2_doc.add_argument('--output', type=Path, help='optional output directory for dossier files')
    h2_doc.add_argument('--progress-out', type=Path,
                        help='external JSON path updated atomically with HG2 dossier and Evidence Graph metrics')
    h2_doc.add_argument('--json', action='store_true')
    h2_doc.set_defaults(handler=_hg2_dossier)
    iv_chk = commands.add_parser(
        'interview-check',
        help='score Stage-1 Mixed-Signal IC specification ambiguity (optional before ralplan)',
    )
    iv_chk.add_argument('--intent', type=Path, help='IntentSpec JSON (prism.intent-spec/v1)')
    iv_chk.add_argument('--skip-interview', action='store_true',
                        help='skip interactive interview and verify only mandatory governance planning fields')
    iv_chk.add_argument('--root', type=Path, default=Path.cwd(), help='chip repository root')
    iv_chk.add_argument('--progress-out', type=Path, help='optional external progress JSON path')
    iv_chk.add_argument('--max-ambiguity-permille', type=int, default=None)
    iv_chk.add_argument('--min-dimension-clarity-permille', type=int, default=None)
    iv_chk.add_argument('--json', action='store_true')
    iv_chk.set_defaults(handler=_interview_check)
    iv_cmd = commands.add_parser(
        'interview',
        help='run a Stage-1 specification interview lifecycle action (start/status/answer/diff/resume/export) with external ledgers',
    )
    iv_cmd.add_argument('--intent', type=Path, required=True, help='external IntentSpec JSON path')
    iv_cmd.add_argument('--root', type=Path, default=Path.cwd(), help='chip repository root')
    iv_cmd.add_argument('--action', choices=('start', 'status', 'answer', 'diff', 'resume', 'export'), default=None,
                        help='interview session action (defaults to answer if --answer is given, else status)')
    iv_cmd.add_argument('--init', action='store_true', help='create a starter IntentSpec JSON if --intent does not exist')
    iv_cmd.add_argument('--project', help='project name used with --init / --action start')
    iv_cmd.add_argument('--pdk', help='process_pdk string (must include toolchain pdk.id) used with --init / --action start')
    iv_cmd.add_argument('--answer', help='answer text for the active or --dimension question')
    iv_cmd.add_argument('--dimension', help='target dimension key (defaults to next_question.dimension)')
    iv_cmd.add_argument('--question-id', help='optional stable question ID recorded in answer_ledger.jsonl')
    iv_cmd.add_argument('--rationale', help='optional engineering rationale recorded in answer_ledger.jsonl')
    iv_cmd.add_argument('--supersedes', help='prior decision ID (e.g. DEC-01) replaced by this answer; flags downstream stale dimensions')
    iv_cmd.add_argument('--affected-spec', action='append', help='spec ID affected by this decision (repeatable)')
    iv_cmd.add_argument('--evidence-ref', action='append', help='external evidence ref ID backing this decision (repeatable)')
    iv_cmd.add_argument('--export-out', type=Path, help='external path for clean active-decisions-only IntentSpec (--action export)')
    iv_cmd.add_argument('--decision-source', choices=('human', 'ai_recommended', 'delegated'), default='human',
                        help='record whether this decision came from human, ai_recommended, or delegated ("omakase")')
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
    rp_ev = commands.add_parser(
        'ralplan-evidence',
        help='run Feasibility Study, Walking Skeleton, and write_scope tamper probe in read-only sandbox',
    )
    rp_ev.add_argument('--root', type=Path, default=Path.cwd())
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
    rp_ev.add_argument('--check-mode', choices=('full', 'fast'), default='full',
                       help='fast for intermediate steps (cannot reach consensus) or full (mandatory before consensus)')
    rp_ev.add_argument('--cache-dir', type=Path, help='optional external cache directory for unchanged per-Work controls (V-20)')
    rp_ev.add_argument('--no-cache', action='store_true', help='force full re-execution ignoring --cache-dir')
    rp_ev.add_argument('--output', type=Path, help='external output path for ralplan_evidence.json')
    rp_ev.add_argument('--progress-out', type=Path,
                       help='external JSON path updated atomically during Feasibility, L1, and DAG dry-run stages')
    rp_ev.add_argument('--json', action='store_true')
    rp_ev.set_defaults(handler=_ralplan_evidence)
    rp_chk = commands.add_parser(
        'ralplan-check',
        help='verify Stage-2 ralplan consensus, Pre-Mortem bindings, cross-vendor Critic, and Macro guards',
    )
    rp_chk.add_argument('--root', type=Path, default=Path.cwd())
    rp_chk.add_argument('--intent', type=Path, help='IntentSpec JSON (prism.intent-spec/v1); omit with --skip-interview')
    rp_chk.add_argument('--skip-interview', action='store_true',
                        help='allow skipped prism-interview when mandatory governance fields are present')
    rp_chk.add_argument('--ralplan', type=Path, required=True, help='Ralplan record JSON (prism.ralplan/v1)')
    rp_chk.add_argument('--models', type=Path, help='optional prism.json or models JSON')
    rp_chk.add_argument('--prior-guards', type=Path, help='optional prior Epoch macro_compiled_guards.json')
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
    h1_doc = commands.add_parser(
        'hg1-dossier',
        help='compile SSOT-verified HG1 PDR Review HTML, Evidence Graph, and Manifest for freeze sign-off',
    )
    h1_doc.add_argument('--root', type=Path, default=Path.cwd())
    h1_doc.add_argument('--intent', type=Path, help='IntentSpec JSON (prism.intent-spec/v1); omit with --skip-interview')
    h1_doc.add_argument('--skip-interview', action='store_true',
                        help='compile HG1 PDR dossier without prism-interview (recorded transparently)')
    h1_doc.add_argument('--ralplan', type=Path, required=True, help='Ralplan record JSON (prism.ralplan/v1)')
    h1_doc.add_argument('--models', type=Path, help='optional prism.json or models JSON')
    h1_doc.add_argument('--prior-guards', type=Path, help='optional prior Epoch macro_compiled_guards.json')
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
    h1_doc.add_argument('--progress-out', type=Path,
                        help='external JSON path updated atomically with HG1 PDR review state')
    h1_doc.add_argument('--json', action='store_true')
    h1_doc.set_defaults(handler=_hg1_dossier)
    cg_cmd = commands.add_parser(
        'compile-graph',
        help='statically compile chip DAG + plan into transitive write_scope overlays, blast radius, and critical path',
    )
    cg_cmd.add_argument('--root', type=Path, default=Path.cwd())
    cg_cmd.add_argument('--revision', help='optional Git commit SHA (defaults to working tree or HEAD)')
    cg_cmd.add_argument('--json', action='store_true')
    cg_cmd.set_defaults(handler=_compile_graph)
    diff_cmd = commands.add_parser(
        'pre-hg1-diff',
        help='mechanically diff Pre-HG1 governance/verify limits, corners, and constants between commits (V-15/V-21)',
    )
    diff_cmd.add_argument('--root', type=Path, default=Path.cwd())
    diff_cmd.add_argument('--base', required=True, help='base Git revision (e.g. HEAD~1 or start commit)')
    diff_cmd.add_argument('--head', default='HEAD', help='head Git revision (default: HEAD)')
    diff_cmd.add_argument('--fail-on-relaxation', action='store_true', help='exit 2 if any limit/corner/check relaxation is detected')
    diff_cmd.add_argument('--json', action='store_true')
    diff_cmd.set_defaults(handler=_pre_hg1_diff)
    sp_cmd = commands.add_parser(
        'spice-check',
        help='validate a SPICE subcircuit file against injection, negative values, and PDK allowlists (V-16)',
    )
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
    sc_cmd = commands.add_parser(
        'schema',
        help='export canonical JSON Schemas or run two-stage structured output validation for subagents',
    )
    sc_mode = sc_cmd.add_mutually_exclusive_group(required=True)
    sc_mode.add_argument('--list', action='store_true', help='list all canonical PRISM structured output schemas')
    sc_mode.add_argument('--name', choices=SCHEMA_NAMES, help='export JSON Schema for --output-schema / submit_result')
    sc_mode.add_argument('--validate', choices=SCHEMA_NAMES, help='validate subagent JSON output (exits 1 with repair prompt on error)')
    sc_cmd.add_argument('--root', type=Path, help='optional chip root to bind plan.json enums and cross-vendor models')
    sc_cmd.add_argument('--work', help='optional Work ID to bind write_scope file enum on work_design_patch')
    sc_cmd.add_argument('--donors', help='optional comma-separated eligible Meso donor Work IDs')
    sc_cmd.add_argument('--input', default='-', help='JSON payload path or - for stdin (used with --validate)')
    sc_cmd.add_argument('--json', action='store_true')
    sc_cmd.set_defaults(handler=_schema_cmd)
    tc_cmd = commands.add_parser(
        'toolchain',
        help='plan or verify chip-declared PDK and EDA tool versions via external trusted recipes',
    )
    tc_cmd.add_argument('action', choices=['plan', 'check'], help='plan (emit toolchain.lock.json) or check installed versions')
    tc_cmd.add_argument('--root', type=Path, default=Path.cwd(), help='chip repository root containing governance/toolchain.json')
    tc_cmd.add_argument('--recipes-dir', type=Path, help='optional external directory of trusted recipe JSON files')
    tc_cmd.add_argument('--engine-root', type=Path, help='pinned PRISM engine root to resolve toolchains/recipes')
    tc_cmd.add_argument('--lock-out', type=Path, help='external output path for toolchain.lock.json (plan only)')
    tc_cmd.add_argument('--no-smoke', action='store_true', help='skip minimal tool/PDK smoke probes (check only)')
    tc_cmd.add_argument('--json', action='store_true')
    tc_cmd.set_defaults(handler=_toolchain_cmd)

    tt_rc = commands.add_parser('tt-repo-check', help='role-based repository identity & origin check (offline or read-only --online)')
    tt_rc.set_defaults(handler=_json_command, operation=_tt_repo_check)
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

    tt_rn = commands.add_parser('tt-rename-check', help='verify repository rename and optionally record append-only alias without touching old signatures')
    tt_rn.set_defaults(handler=_json_command, operation=_tt_rename_check)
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

    tt_imp = commands.add_parser('tt-chip-import', help='read-only intake validation of an existing Tiny Tapeout repository without renaming')
    tt_imp.set_defaults(handler=_json_command, operation=_tt_chip_import)
    tt_imp.add_argument('--source', type=Path, required=True, help='existing Tiny Tapeout repository checkout')
    tt_imp.add_argument('--shuttle', required=True, help='pinned shuttle profile (e.g. ttsky26e, ttsky27a)')
    tt_imp.add_argument('--flow', choices=['digital', 'custom_gds'], required=True)
    tt_imp.add_argument('--tools-sha')
    tt_imp.add_argument('--action-sha')
    tt_imp.add_argument('--def-binding', type=Path, help='optional JSON binding {tiles, def_sha256, supports_3v3, power_rails}')
    tt_imp.add_argument('--registry-tops', type=Path, help='optional JSON list of existing top_module names in the shuttle')
    tt_imp.add_argument('--gds-top', help='optional declared GDS top cell name cross-checked against observed GDSII top cell')
    tt_imp.add_argument('--allow-missing-gds', action='store_true',
                        help='pre-layout intake only: allow missing GDS while keeping gds_verified=false and ready_for_submission=false')
    tt_imp.add_argument('--json', action='store_true', required=True)

    tt_stg = commands.add_parser('tt-chip-stage', help='stage shuttle-pinned Tiny Tapeout preview ZIP and canonical workflow outside chip repo (no push)')
    tt_stg.set_defaults(handler=_json_command, operation=_tt_chip_stage)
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

    tt_ver = commands.add_parser('tt-chip-verify', help='verify Tiny Tapeout tt_submission ZIP, official precheck XML, and optional shuttle record')
    tt_ver.set_defaults(handler=_json_command, operation=_tt_chip_verify)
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
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        # A programming error and malformed evidence can look alike. Never echo keys or values.
        error = f'command could not process data ({type(exc).__name__})'
    except (OSError, ValueError, yaml.YAMLError, RecursionError, TimeoutExpired) as exc:
        error = str(exc)
    if args.json:
        failure = {'command': args.command, 'result': 'Blocked', 'can_promote': False, 'error': error}
        if args.handler != _setup and getattr(args, 'mode', None):
            failure['domain'] = args.mode
        print(canonical(failure).decode('utf-8'))
    else:
        print(f'prism: {error}', file=sys.stderr)
    return 2
