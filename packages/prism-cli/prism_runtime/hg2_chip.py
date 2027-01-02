"""Generic chip/v1 HG2 Layer-0 builder, preflight, signing ceremony, and pre-ship verifier (F-19, F-24)."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import time
from typing import Any
import yaml

from prism_core import hg1
from prism_core.assumptions import ASSUMPTIONS_PATH
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest
from prism_core.compute_budget import (
    evaluate_compute_budget,
    evaluate_compute_budget_compliance,
    extract_plan_budget_policy,
)
from prism_core.dag import compile_dag
from prism_core.hg2_dossier import (
    HUMAN_TO_LEAN_CHOICE,
    bind_signoff_state,
    build_chip_layer0_signoff,
    build_manifest,
    chip_hg2_challenge_sha256,
    compare_must_checks_with_tolerance,
    evaluate_human_decision,
)
from prism_core.pex_netlist import inspect_pex_netlist, is_spice_pex_filename, verify_bound_pex_diagnostics
from prism_core.plan import PLAN_PATH, validate_plan
from prism_core.review_comparison import is_equivalent_layer0_pex

from . import approval, personal, release, webauthn
from .documents import load_json, parse_dag, parse_json, parse_quantities, safe_path
from .git_snapshot import Revision, require_external
from .hg2_fresh_receipt import (
    FRESH_RECEIPT_DEFAULT_TTL_SEC,
    issue_fresh_verification_receipt,
    verify_fresh_verification_receipt,
)
from .oracle_amendment_runner import load_verified_amendments
from .oracle_runner import ARTIFACT_MANIFEST_SCHEMA, oracle_tree_digest
from .oracle_sandbox import _load_budget_accounting, _merge_budget_statuses, _resolve_budget_paths
from .review_sheet import evaluate_signoff_ssot
from .work_ledger import exclusive_work_ledgers

CHIP_HG2_SUBJECT_SCHEMA = 'prism.chip-hg2-subject/v1'
CHIP_HG2_BALLOT_SCHEMA = 'prism.chip-hg2-decision/v1'
CHIP_HG2_RECORD_SCHEMA = 'prism.chip-hg2-ledger-record/v1'
CHIP_HG2_CHALLENGE_SCHEMA = 'prism.chip-hg2-pending-challenge/v1'
TRUSTFUL_HG2_NAMESPACE = 'prism-trustful-hg2-v1'
STRICT_HG2_CHALLENGE_DEFAULT_TTL_SEC = 300
STRICT_HG2_CHALLENGE_MAX_TTL_SEC = 900


def verify_archived_artifacts(
    artifacts_dir: Path,
    *,
    chip_root: Path | None = None,
    expected_frozen_commit: str | None = None,
    expected_candidate_commit: str | None = None,
    expected_plan_sha256: str | None = None,
    expected_manifest_sha256: str | None = None,
    expected_oracle_tree_sha256: str | None = None,
    expected_node_artifacts: dict[str, dict[str, str]] | None = None,
    expected_required_shas: dict[str, str] | None = None,
    expected_pex_top: str | None = None,
) -> dict[str, Any]:
    """Independently re-hash every file in `artifact_manifest.json` and bind to DAG/measurement evidence (P0-02)."""
    if chip_root is not None:
        # Check symlink boundaries BEFORE resolve() so repo-internal links pointing outside are rejected.
        require_external(chip_root, artifacts_dir)
    art_dir = artifacts_dir.resolve(strict=True)
    manifest_path = safe_path(art_dir, 'artifact_manifest.json')
    if not manifest_path.is_file():
        raise ValueError(f'missing artifact_manifest.json in {art_dir}')
    manifest = load_json(manifest_path)
    fields(
        manifest,
        {'schema', 'frozen_commit', 'candidate_commit', 'oracle_tree_sha256', 'plan_sha256', 'nodes'},
        'artifact_manifest',
    )
    if manifest['schema'] != ARTIFACT_MANIFEST_SCHEMA:
        raise ValueError('unsupported artifact_manifest schema')
    actual_manifest_sha = digest(manifest)
    if expected_manifest_sha256:
        if actual_manifest_sha != hex_digest(expected_manifest_sha256, 'expected_manifest_sha256'):
            raise ValueError(
                'artifact_manifest_sha256 mismatch against dag_report '
                f'(expected {expected_manifest_sha256[:12]}, got {actual_manifest_sha[:12]}; archive swapped or regenerated)'
            )
    if expected_oracle_tree_sha256:
        if manifest['oracle_tree_sha256'] != hex_digest(expected_oracle_tree_sha256, 'expected_oracle_tree_sha256'):
            raise ValueError('artifact_manifest oracle_tree_sha256 mismatch')
    if expected_frozen_commit and manifest['frozen_commit'] != expected_frozen_commit:
        raise ValueError('artifact_manifest frozen_commit mismatch')
    if expected_candidate_commit and manifest['candidate_commit'] != expected_candidate_commit:
        raise ValueError('artifact_manifest candidate_commit mismatch')
    if expected_plan_sha256 and manifest['plan_sha256'] != expected_plan_sha256:
        raise ValueError('artifact_manifest plan_sha256 mismatch')

    review_documents = {}
    pex_inspections: dict[str, dict[str, dict[str, Any]]] = {}
    verified_count = 0
    verified_shas: set[str] = set()
    verified_by_node: dict[str, dict[str, str]] = {}
    nodes = manifest['nodes']
    if not isinstance(nodes, dict):
        raise ValueError('artifact_manifest.nodes must be a mapping')
    for nid, entry in sorted(nodes.items()):
        files_map = entry.get('files') if isinstance(entry, dict) else None
        if not isinstance(files_map, dict):
            raise ValueError(f'artifact_manifest.nodes.{nid}.files must be a mapping')
        node_map: dict[str, str] = {}
        for rel, meta in sorted(files_map.items()):
            relpath = str(meta.get('relpath') or f'{nid}/{rel}')
            expected_sha = hex_digest(meta.get('sha256'), f'artifact.{relpath}')
            fpath = safe_path(art_dir, relpath)
            if fpath.is_symlink() or not fpath.is_file():
                raise ValueError(f'archived artifact missing or symlink: {relpath}')
            raw = fpath.read_bytes()
            actual_sha = sha256(raw).hexdigest()
            if actual_sha != expected_sha:
                raise ValueError(
                    f'archived artifact tampered on disk: {relpath} '
                    f'(expected {expected_sha[:12]}, got {actual_sha[:12]})'
                )
            # Parse the bytes we re-hashed, never reopen a path from the review.
            if rel == 'prism_review.json' and relpath == f'{nid}/{rel}':
                reported = (expected_node_artifacts or {}).get(nid, {})
                if expected_node_artifacts is None or actual_sha in (reported.get('prism_review'), reported.get(rel)):
                    try:
                        doc = parse_json(raw)
                    except (ValueError, UnicodeError):
                        doc = None
                    if (isinstance(doc, dict) and doc.get('schema') == 'prism.review-measurements/v1'
                            and doc.get('node') == nid and doc.get('candidate_commit') == expected_candidate_commit
                            and doc.get('frozen_commit') == expected_frozen_commit):
                        review_documents[nid] = doc
            elif is_spice_pex_filename(rel) and relpath == f'{nid}/{rel}':
                try:
                    pex_text = raw.decode('utf-8')
                except UnicodeDecodeError:
                    pex_inspections.setdefault(nid, {})[rel] = inspect_pex_netlist('')
                    pex_inspections[nid][rel]['parse_errors'] = ['invalid utf-8']
                else:
                    pex_inspections.setdefault(nid, {})[rel] = inspect_pex_netlist(
                        pex_text, expected_top=expected_pex_top,
                    )
            verified_count += 1
            verified_shas.add(actual_sha)
            node_map[rel] = actual_sha
            if '.' in rel:
                node_map[rel.rsplit('.', 1)[0]] = actual_sha
        verified_by_node[nid] = node_map

    if expected_node_artifacts:
        for nid, meas_arts in sorted(expected_node_artifacts.items()):
            if not isinstance(meas_arts, dict) or not meas_arts:
                continue
            arch_node = verified_by_node.get(nid)
            if arch_node is None:
                continue
            for akey, expected_h in sorted(meas_arts.items()):
                if akey in arch_node and arch_node[akey] != expected_h:
                    raise ValueError(
                        f'archived artifact {nid}/{akey} SHA-256 disagrees with oracle measurement '
                        f'(measured {expected_h[:12]}, archived {arch_node[akey][:12]})'
                    )

    if expected_required_shas:
        for label, want_sha in sorted(expected_required_shas.items()):
            if want_sha and want_sha != 'MISSING' and verified_shas and want_sha not in verified_shas:
                raise ValueError(
                    f'layer0 tapeout artifact {label} ({want_sha[:12]}) not found among verified archived files'
                )

    return {
        'manifest': manifest,
        'manifest_sha256': actual_manifest_sha,
        'verified_files': verified_count,
        'review_documents': review_documents,
        'pex_inspections': pex_inspections,
    }


def _evaluate_ledger_budget_stop(plan: dict[str, Any], b_state: dict[str, Any]) -> dict[str, Any]:
    """Evaluate chip-wide and per-work attempt hard-stop against a read-only budget ledger (RA4-01)."""
    total_policy = extract_plan_budget_policy(plan)
    status = evaluate_compute_budget(
        total_policy,
        attempts_used=int(b_state['attempts_used']),
        usage_verified=True,
    )
    tasks = plan.get('subagent_tasks') or {}
    for wid, cnt in sorted((b_state.get('attempts_by_work') or {}).items()):
        if wid in tasks:
            w_pol = extract_plan_budget_policy(plan, work_id=wid)
            w_st = evaluate_compute_budget(
                w_pol,
                attempts_used=int(cnt),
                usage_verified=True,
            )
            status = _merge_budget_statuses(status, w_st)
    return status


def build_layer0_from_dag(
    root: Path,
    dag_report_path: Path,
    hg1_manifest_path: Path,
    *,
    revision: str | None = None,
    candidate_id: str | None = None,
    ci_run_id: str | None = None,
    artifacts_dir: Path | None = None,
    trial_ledger: Path | None = None,
    budget_ledger: Path | None = None,
    allow_reused_receipts: bool = False,
    amendments_folder: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Runtime entry for `prism hg2-layer0` converting `oracle-dag` JSON into validated Layer-0 JSON (F-19/P0-01/P0-02/P1-05)."""
    root_path = root.resolve(strict=True)
    require_external(root_path, dag_report_path)
    require_external(root_path, hg1_manifest_path)
    dag_report = load_json(dag_report_path)
    hg1_manifest = load_json(hg1_manifest_path)

    frozen_commit = commit_sha(revision or str(dag_report.get('frozen_commit') or ''))
    cand_commit = commit_sha(str(dag_report.get('candidate_commit') or ''))
    files = Revision.at(root_path, frozen_commit).read_head()
    nodes = compile_dag(parse_dag(files['governance/dag.yaml']))
    budget = parse_quantities(files['governance/budget.yaml'])
    plan = parse_json(files[PLAN_PATH])
    contract = parse_json(files['governance/contract.json']) if 'governance/contract.json' in files else None
    # RC1-07 / RB1-04 (A-3): Load frozen governance/assumptions.yaml if present so HG2 auto-Stale runs in production!
    assumptions_doc = None
    if ASSUMPTIONS_PATH in files:
        raw_asm = yaml.safe_load(files[ASSUMPTIONS_PATH].decode('utf-8'))
        if not isinstance(raw_asm, dict):
            raise ValueError(f'{ASSUMPTIONS_PATH} must be a YAML mapping')
        assumptions_doc = raw_asm
    # RC1-02 / RA3-02 (H-3): Load owner-signed post-HG1 oracle amendments with mandatory signer fingerprint pin
    from prism_core.design_contract import confirm_assumptions
    confirm_assumptions(plan, assumptions_doc)
    effective_plan = None
    verified_amendments = None
    release: dict[str, Any] | None = None
    if 'design_contract' in plan and dag_report.get('freeze_verified'):
        from .verification_release import resolve
        release = resolve(root_path, files, frozen_commit, dag_report.get('repository_id'),
                          folder=amendments_folder, fingerprint=expected_signer_fingerprint)
        if release['head'] != dag_report.get('verification_release'):
            raise ValueError('DAG verification generation is stale')
        verified_amendments = release['record']['amendments']
        effective_plan = parse_json(release['files']['governance/plan.json'])
        from .epoch_usage import ledger, inspect
        if (release['record']['hg1_manifest_sha256'] != digest(hg1_manifest)
                or release['initial_cert'] != digest(hg1_manifest.get('g1_measurement'))):
            raise ValueError('published initial qualification differs from HG1')
        if verified_amendments and release['record']['qualification_sha256'] != digest(dag_report.get('requalification')):
            raise ValueError('unbound amended qualification')
        budget_ledger = ledger(root_path, budget_ledger, plan)

    elif amendments_folder is not None:
        if not expected_signer_fingerprint or not expected_signer_fingerprint.strip():
            raise ValueError('--amendments-folder requires --expected-signer-fingerprint to pin the owner amendment key')
        require_external(root_path, amendments_folder)
        verified_amendments = load_verified_amendments(
            amendments_folder,
            frozen_commit=frozen_commit,
            epoch=int(plan['epoch']),
            expected_signer_fingerprint=expected_signer_fingerprint,
        )
        if verified_amendments:
            want_plan_sha = next(
                (a['new_plan_sha256'] for a in reversed(verified_amendments) if 'new_plan_sha256' in a),
                digest(plan),
            )
            if want_plan_sha != digest(plan) or amended_oracle_revision is not None:
                rev = amended_oracle_revision or dag_report.get('verification_release')
                if rev:
                    amd_files = Revision.at(root_path, commit_sha(str(rev))).read_head()
                    if oracle_tree_digest(amd_files) != verified_amendments[-1]['new_oracle_tree_sha256']:
                        raise ValueError('amended oracle revision tree differs from latest approved amendment')
                    if PLAN_PATH not in amd_files:
                        raise ValueError(f'amended oracle revision missing {PLAN_PATH}')
                    amd_plan = parse_json(amd_files[PLAN_PATH])
                    if not isinstance(amd_plan, dict) or digest(amd_plan) != want_plan_sha:
                        raise ValueError('amended oracle revision plan_sha256 differs from approved amendment')
                    effective_plan = amd_plan
                elif 'design_contract' in plan:
                    raise ValueError('amended plan requires --audit-oracle-revision or verification_release')
    plan_sha = validate_plan(plan, nodes, budget, epoch=plan['epoch'])
    if dag_report.get('plan_sha256') != plan_sha:
        raise ValueError('dag_report plan_sha256 does not match frozen commit governance/plan.json')

    if verified_amendments:
        expected_plan = next((a['new_plan_sha256'] for a in reversed(verified_amendments)
                              if 'new_plan_sha256' in a), plan_sha)
        if (dag_report.get('effective_plan_sha256') != expected_plan
                or dag_report.get('applied_amendments') != verified_amendments
                or dag_report.get('oracle_tree_sha256') != verified_amendments[-1]['new_oracle_tree_sha256']):
            raise ValueError('DAG was not measured with the approved oracle and plan')
    elif dag_report.get('applied_amendments'):
        raise ValueError('DAG amendment history requires a verified amendment ledger')
    expected_node_arts: dict[str, dict[str, str]] = {}
    for wid, wres in sorted((dag_report.get('work_results') or {}).items()):
        arts = (wres.get('measurement') or {}).get('artifacts') if isinstance(wres, dict) else None
        if isinstance(arts, dict):
            expected_node_arts[wid] = {str(k): str(v) for k, v in arts.items()}
    for iid, ires in sorted((dag_report.get('integration_results') or {}).items()):
        arts = (ires.get('measurement') or {}).get('artifacts') if isinstance(ires, dict) else None
        if isinstance(arts, dict):
            expected_node_arts[iid] = {str(k): str(v) for k, v in arts.items()}

    dag_art_manifest_sha = dag_report.get('artifact_manifest_sha256')
    art_manifest = None
    art_manifest_sha = None
    art_verified = None
    archive_err = None
    if artifacts_dir is not None:
        pex_pol = ((effective_plan or plan).get('design_contract') or {}).get('pex_policy') or {}
        exp_pex_top = pex_pol.get('top_subckt') if isinstance(pex_pol, dict) else None
        art_info = verify_archived_artifacts(
            artifacts_dir,
            chip_root=root_path,
            expected_frozen_commit=frozen_commit,
            expected_candidate_commit=cand_commit,
            expected_plan_sha256=plan_sha,
            expected_manifest_sha256=str(dag_art_manifest_sha) if dag_art_manifest_sha else None,
            expected_oracle_tree_sha256=str(dag_report.get('oracle_tree_sha256') or '') or None,
            expected_node_artifacts=expected_node_arts,
            expected_pex_top=exp_pex_top if isinstance(exp_pex_top, str) and exp_pex_top else None,
        )
        art_manifest = art_info['manifest']
        if 'design_contract' in plan and not allow_reused_receipts and dag_report.get('freeze_verified'):
            from .inspection_format import verify_view
            try:
                verify_view(artifacts_dir, plan, art_manifest)
            except (ValueError, OSError, UnicodeError) as exc:
                archive_err = f'unverified_inspection: {exc}'
        art_manifest_sha = art_info['manifest_sha256']
        art_verified = art_info['verified_files']
    elif dag_art_manifest_sha:
        # P0-02: Formal signoff cannot skip archive verification when dag_report recorded an artifact manifest!
        archive_err = (
            'unverified_archived_artifacts: dag_report binds artifact_manifest_sha256 '
            'but --artifacts-dir was not provided for independent re-hashing'
        )

    eff_attempts: int | None = None
    if budget_ledger is not None:
        require_external(root_path, budget_ledger)
        if budget_ledger.is_symlink() or not budget_ledger.is_file():
            raise ValueError(f'compute budget ledger not found: {budget_ledger}')
    if trial_ledger is not None:
        require_external(root_path, trial_ledger)
    if budget_ledger is not None or trial_ledger is not None:
        with exclusive_work_ledgers(root_path, budget_ledger, trial_ledger, read_only=True):
            if release is not None:
                from .epoch_usage import inspect
                inspect(budget_ledger, frozen_commit, release['record']['repository_id'], plan)
            read_paths, _, _ = _resolve_budget_paths(
                root_path, budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            )
            if not any(p.exists() for p in read_paths):
                raise ValueError('compute_budget_unverified:missing HG2 budget accounting')
            b_state, _ = _load_budget_accounting(
                root_path, read_paths, epoch=int(plan['epoch']), trial_ledger=trial_ledger,
            )
            eff_attempts = max(eff_attempts or 0, int(b_state['attempts_used']))
            # RA4-01: Enforce project and per-work attempt hard-stop from the authoritative ledger state
            # without mutating the caller's ledger on disk.
            ledger_cbs = _evaluate_ledger_budget_stop(plan, b_state)
            if ledger_cbs['hard_stop']:
                existing_cbs = dag_report.get('compute_budget_status')
                merged_cbs = (
                    _merge_budget_statuses(ledger_cbs, existing_cbs)
                    if isinstance(existing_cbs, dict)
                    else ledger_cbs
                )
                dag_report = {**dag_report, 'compute_budget_status': merged_cbs}

    eff_cand_id = candidate_id or f'cand-{cand_commit[:12]}'
    eff_run_id = ci_run_id or f'oracle-dag-{cand_commit[:12]}'
    layer0 = build_chip_layer0_signoff(
        dag_report=dag_report,
        hg1_manifest=hg1_manifest,
        plan=plan,
        budget=budget,
        candidate_id=eff_cand_id,
        official_ci_run_id=eff_run_id,
        artifact_manifest=art_manifest,
        review_documents=art_info['review_documents'] if art_manifest is not None else None,
        pex_inspections=art_info['pex_inspections'] if art_manifest is not None else None,
        artifact_manifest_sha256=art_manifest_sha or (str(dag_art_manifest_sha) if dag_art_manifest_sha else None),
        archive_verification_error=archive_err,
        contract=contract,
        dag_nodes_def=nodes,
        assumptions=assumptions_doc,
        oracle_amendments=verified_amendments,
        effective_plan=effective_plan,
        attempts_used=eff_attempts,
        allow_reused_receipts=allow_reused_receipts,
    )
    if output_path is not None:
        require_external(root_path, output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(canonical(layer0) + b'\n')
    out: dict[str, Any] = {
        'layer0': layer0,
        'layer0_sha256': digest(layer0),
        'all_can_tapeout': layer0['all_can_tapeout'],
        'hard_blockers': list(layer0['hard_blockers']),
        'can_promote': False,
        'can_tapeout': False,
    }
    if art_verified is not None:
        out['verified_archived_artifacts'] = art_verified
    active_plan = effective_plan or plan
    if isinstance(active_plan, dict) and isinstance(active_plan.get('design_contract'), dict):
        from prism_core.design_contract import summarize_verification_boundary
        vb = summarize_verification_boundary(active_plan, layer0=layer0)
        out['verification_boundary'] = vb
        out['verification_boundary_sha256'] = digest(vb)
    return out


def _operator() -> None:
    uid = os.geteuid()
    if not uid:
        raise ValueError('Personal HG2 ceremony cannot run as root')
    home = Path.home()
    try:
        resolved = home.resolve(strict=True)
        owner_uid = home.stat().st_uid
    except OSError as exc:
        raise ValueError('Personal HG2 requires a non-root user with its own HOME') from exc
    if resolved != home or owner_uid != uid:
        raise ValueError('Personal HG2 requires a non-root user with its own HOME')


def _sign_trustful_hg2(root: Path, owner: dict[str, Any], payload: bytes) -> str:
    personal.check_trustful(owner)
    folder = personal.directory(root, owner['repo_id'])
    key = safe_path(folder, 'signer')
    if (folder.resolve(strict=True) != folder or folder.stat().st_uid != os.geteuid()
            or folder.stat().st_mode & 0o077 or key.stat().st_uid != os.geteuid() or key.stat().st_mode & 0o077
            or load_json(safe_path(folder, 'owner.json')) != owner):
        raise ValueError('untrusted trustful key or registration')
    proc = subprocess.run(
        [personal.KEYGEN, '-q', '-Y', 'sign', '-f', 'signer', '-n', TRUSTFUL_HG2_NAMESPACE],
        cwd=folder, env=personal.KEY_ENV, input=payload, capture_output=True,
        start_new_session=True, timeout=10,
    )
    if proc.returncode:
        raise ValueError('trustful HG2 signing failed')
    return proc.stdout.decode('ascii')


def _verify_trustful_hg2(owner: dict[str, Any], payload: bytes, signature: str) -> None:
    personal.check_trustful(owner)
    principal = owner['approver']
    pub_key = owner['public_key']
    if not isinstance(signature, str) or not 0 < len(signature) <= 4096:
        raise ValueError('invalid trustful HG2 signature')
    with TemporaryDirectory(prefix='prism-hg2-sig-', dir='/tmp') as scratch:
        td = Path(scratch)
        (td / 'signers').write_text(
            f'{principal} namespaces="{TRUSTFUL_HG2_NAMESPACE}" {pub_key}\n', encoding='ascii',
        )
        (td / 'signature').write_bytes(signature.encode('ascii'))
        proc = subprocess.run(
            [personal.KEYGEN, '-Y', 'verify', '-f', 'signers', '-I', principal,
             '-n', TRUSTFUL_HG2_NAMESPACE, '-s', 'signature'],
            input=payload, cwd=td, capture_output=True, env=personal.KEY_ENV, timeout=10,
        )
    if proc.returncode:
        raise ValueError('invalid trustful HG2 signature')


def _assert_fresh_layer0_matches(
    layer0: dict[str, Any],
    fresh_l0: dict[str, Any],
    *,
    strict_budget_exact: bool = False,
    tolerances: dict[str, int] | None = None,
) -> None:
    """Verify every authoritative field of layer0.json against Gate's fresh oracle-dag re-execution (Option D1/RB3-01/RB3-03/RB3-04/RC3-01/C-3)."""
    if layer0.get('diagnostic_reused_receipts'):
        raise ValueError('diagnostic Layer-0 built with --allow-reused-receipts cannot enter official HG2 decision')
    contract = bool((layer0.get('review_evidence') or {}).get('design_contract'))
    if contract:
        from prism_core.review_comparison import compare_review
        try:
            compare_review(layer0, fresh_l0, tolerances or {})
        except (TypeError, KeyError, AttributeError) as exc:
            raise ValueError('missing signed measurement context') from exc
    for key in (
        'project', 'parent_hg1', 'candidate_id', 'worktree_ref', 'official_ci_run_id',
        'fallback_archive_refs', 'visuals', 'review_evidence',
        'all_can_tapeout', 'hg1_freeze_intact', 'nodes', 'hard_blockers',
        'stage_waiver_ids', 'oracle_amendments',
    ):
        if key == 'review_evidence' and contract:
            continue
        if canonical(layer0.get(key)) != canonical(fresh_l0.get(key)):
            raise ValueError(f'layer0.{key} does not match fresh Gate oracle-dag verification')
    mc_errors = compare_must_checks_with_tolerance(
        layer0.get('must_checks'), fresh_l0.get('must_checks'), tolerances=tolerances,
    )
    if mc_errors:
        raise ValueError(f'layer0.must_checks does not match fresh Gate oracle-dag verification: {"; ".join(mc_errors[:4])}')
    if canonical(layer0.get('missing_artifacts')) != canonical(fresh_l0.get('missing_artifacts')):
        raise ValueError('layer0.missing_artifacts does not match fresh Gate oracle-dag verification')
    if canonical(layer0.get('integration_policy')) != canonical(fresh_l0.get('integration_policy')):
        raise ValueError('layer0.integration_policy does not match fresh Gate oracle-dag verification')
    l0_arts = layer0.get('tapeout_artifacts') or {}
    f_arts = fresh_l0.get('tapeout_artifacts') or {}
    if l0_arts.get('final_gds_sha256') != f_arts.get('final_gds_sha256'):
        raise ValueError('layer0.tapeout_artifacts.final_gds_sha256 does not match fresh Gate oracle-dag verification')
    if l0_arts.get('extracted_netlist_sha256') != f_arts.get('extracted_netlist_sha256'):
        if not (contract and is_equivalent_layer0_pex(layer0, fresh_l0)):
            raise ValueError('layer0.tapeout_artifacts.extracted_netlist_sha256 does not match fresh Gate oracle-dag verification')
    # RB3-03: Enforce presence AND value equality for artifact_manifest_sha256 (stripping it cannot skip archive verification).
    if not contract and fresh_l0.get('artifact_manifest_sha256') != layer0.get('artifact_manifest_sha256'):
        raise ValueError('layer0.artifact_manifest_sha256 does not match fresh Gate oracle-dag verification')
    l0_bud = layer0.get('budget_accounting') or {}
    f_bud = fresh_l0.get('budget_accounting') or {}
    if strict_budget_exact:
        if canonical(l0_bud) != canonical(f_bud):
            raise ValueError('layer0.budget_accounting does not match fresh Gate ledger verification')
        return
    if set(l0_bud.keys()) != set(f_bud.keys()):
        raise ValueError('layer0.budget_accounting keys do not match fresh Gate verification')
    for bkey in ('max_attempts', 'usage_verified'):
        if l0_bud.get(bkey) != f_bud.get(bkey):
            raise ValueError(f'layer0.budget_accounting.{bkey} does not match fresh Gate verification')
    for mon_key in ('attempts_used',):
        if int(l0_bud.get(mon_key, 0)) < int(f_bud.get(mon_key, 0)):
            raise ValueError(
                f'layer0.budget_accounting.{mon_key} ({l0_bud.get(mon_key)}) is below fresh/ledger verified '
                f'minimum ({f_bud.get(mon_key)})'
            )
    if evaluate_compute_budget_compliance(l0_bud) != evaluate_compute_budget_compliance(f_bud):
        raise ValueError('layer0.budget_accounting compliance disagrees with fresh Gate verification')


def _execute_fresh_verification(
    root_path: Path,
    repo_id: int,
    *,
    layer0_path: Path,
    hg1_manifest_path: Path | None,
    hg1_commit: str | None = None,
    budget_ledger: Path | None = None,
    trial_ledger: Path | None = None,
    amendments_folder: Path | None = None,
    expected_amendment_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
) -> dict[str, Any]:
    """Gate-authoritative fresh oracle-dag execution (receipts_in=None) run inside Personal lock (Option D1/RB3-01/RC3-01/RC4-02)."""
    if hg1_manifest_path is None:
        raise ValueError('hg2-decision requires --hg1-manifest for mandatory Gate fresh verification')
    require_external(root_path, layer0_path)
    require_external(root_path, hg1_manifest_path)
    if budget_ledger is not None:
        require_external(root_path, budget_ledger)
        if budget_ledger.is_symlink() or not budget_ledger.is_file():
            raise ValueError(f'compute budget ledger not found: {budget_ledger}')
    if trial_ledger is not None:
        require_external(root_path, trial_ledger)
    layer0 = load_json(layer0_path)
    if not isinstance(layer0, dict):
        raise ValueError('layer0.json must be a JSON object')
    if layer0.get('diagnostic_reused_receipts'):
        raise ValueError('diagnostic Layer-0 built with --allow-reused-receipts cannot enter official HG2 decision')

    if hg1_commit is not None:
        eff_hg1_commit = commit_sha(hg1_commit)
    else:
        with personal.locked(root_path, repo_id, mode='chip') as (folder, owner):
            last_hg1, _, _ = personal.history(folder, owner)
            if not last_hg1 or not last_hg1['checkpoint'] or last_hg1['response']['signed']['decision'] != 'Approve':
                raise ValueError('no active Personal HG1 approval')
            eff_hg1_commit = commit_sha(last_hg1['response']['signed']['subject']['ci']['merge_sha'])

    cand_commit = commit_sha(str(layer0.get('worktree_ref') or ''))
    from .oracle_runner import run_chip_dag
    from .oracle_cpu import hg2_verification
    with TemporaryDirectory(prefix='prism-hg2-fresh-', dir='/tmp') as scratch, hg2_verification(
        root_path, repo_id, eff_hg1_commit
    ):
        scratch_p = Path(scratch)
        fresh_art_dir = scratch_p / 'artifacts'
        fresh_dag = run_chip_dag(
            root_path,
            eff_hg1_commit,
            cand_commit,
            repo_id=repo_id,
            receipts_in=None,
            artifacts_out=fresh_art_dir,
            amendments_folder=amendments_folder,
            expected_signer_fingerprint=expected_amendment_signer_fingerprint,
            amended_oracle_revision=amended_oracle_revision,
        )
        if fresh_dag.get('freeze_verified') is not True:
            raise ValueError('fresh Gate oracle-dag did not cryptographically verify HG1 Freeze')
        if fresh_dag.get('reused_works'):
            raise ValueError('fresh Gate oracle-dag unexpectedly reported reused_works')
        fresh_art_arg: Path | None = None
        art_m_path = fresh_art_dir / 'artifact_manifest.json'
        if art_m_path.is_file():
            art_m_doc = load_json(art_m_path)
            if isinstance(art_m_doc, dict) and bool(art_m_doc.get('nodes')):
                fresh_art_arg = fresh_art_dir
            else:
                fresh_dag.pop('artifact_manifest_sha256', None)
                fresh_dag.pop('artifact_manifest_path', None)
        fresh_dag_path = scratch_p / 'fresh_dag.json'
        fresh_dag_path.write_bytes(canonical(fresh_dag) + b'\n')
        fresh_l0 = build_layer0_from_dag(
            root_path,
            fresh_dag_path,
            hg1_manifest_path,
            revision=eff_hg1_commit,
            candidate_id=str(layer0.get('candidate_id') or '') or None,
            ci_run_id=str(layer0.get('official_ci_run_id') or '') or None,
            artifacts_dir=fresh_art_arg,
            trial_ledger=trial_ledger,
            budget_ledger=budget_ledger,
            allow_reused_receipts=False,
            amendments_folder=amendments_folder,
            expected_signer_fingerprint=expected_amendment_signer_fingerprint,
            amended_oracle_revision=amended_oracle_revision,
        )['layer0']
    return {
        'frozen_commit': eff_hg1_commit,
        'candidate_commit': cand_commit,
        'fresh_l0': fresh_l0,
        'cpu_observations': fresh_dag.get('cpu_observations'),
        'strict_budget_exact': budget_ledger is not None,
    }


def _rebuild_and_bind(
    *,
    root: Path,
    folder: Path,
    owner: dict[str, Any],
    repo_id: int,
    engine_root: Path,
    engine_sha: str,
    ci_sha: str,
    layer0_path: Path,
    audit_path: Path,
    models_path: Path,
    hg2_manifest_path: Path,
    hg1_commit: str | None = None,
    artifacts_dir: Path | None = None,
    dag_report_path: Path | None = None,
    hg1_manifest_path: Path | None = None,
    verify_fresh: bool = True,
    budget_ledger: Path | None = None,
    trial_ledger: Path | None = None,
    fresh_receipt_path: Path | None = None,
    write_fresh_receipt_path: Path | None = None,
    fresh_receipt_ttl_sec: int = FRESH_RECEIPT_DEFAULT_TTL_SEC,
    expected_signer_fingerprint: str | None = None,
    amendments_folder: Path | None = None,
    expected_amendment_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
) -> dict[str, Any]:
    release.verify_local(root, engine_root, engine_sha, ci_sha)
    for p in (layer0_path, audit_path, models_path, hg2_manifest_path):
        require_external(root, p)
    eff_amd_fp = expected_amendment_signer_fingerprint or (
        expected_signer_fingerprint if fresh_receipt_path is None else None
    )

    layer0 = load_json(layer0_path)
    # RB2-01: Diagnostic Layer-0 built with --allow-reused-receipts is NEVER accepted on official HG2 decision paths.
    if isinstance(layer0, dict) and layer0.get('diagnostic_reused_receipts'):
        raise ValueError('diagnostic Layer-0 built with --allow-reused-receipts cannot enter official HG2 decision')
    # RB3-01 / RC3-01 (Option D1): Gate-authoritative fresh verification is UNCONDITIONALLY mandatory on official
    # hg2-decision paths; an unsigned --dag-report alone can NEVER substitute for Gate fresh re-execution!
    if not verify_fresh:
        raise ValueError(
            'hg2-decision requires Gate-authoritative --verify-fresh with --hg1-manifest '
            '(unsigned --dag-report or layer0.json alone cannot authorize HG2 signoff)'
        )
    if hg1_manifest_path is None:
        raise ValueError('hg2-decision requires --hg1-manifest for mandatory Gate fresh verification')
    if layer0.get('review_evidence', {}).get('design_contract'):
        from .epoch_usage import ledger
        budget_ledger = ledger(root, budget_ledger, layer0['review_evidence'])
    if dag_report_path is not None:
        rebuilt_l0 = build_layer0_from_dag(
            root, dag_report_path, hg1_manifest_path,
            revision=hg1_commit,
            candidate_id=str(layer0.get('candidate_id') or '') or None,
            ci_run_id=str(layer0.get('official_ci_run_id') or '') or None,
            artifacts_dir=artifacts_dir,
            trial_ledger=trial_ledger,
            budget_ledger=budget_ledger,
            allow_reused_receipts=False,
            amendments_folder=amendments_folder,
            expected_signer_fingerprint=eff_amd_fp,
            amended_oracle_revision=amended_oracle_revision,
        )['layer0']
        if canonical(rebuilt_l0) != canonical(layer0):
            raise ValueError('layer0.json does not match deterministic rebuild from dag_report + hg1_manifest + artifacts')
    models_doc = load_json(models_path)
    models = models_doc['models'] if isinstance(models_doc, dict) and 'models' in models_doc else models_doc
    hg2_manifest = load_json(hg2_manifest_path)
    published = None
    reviewer_run = None
    if audit_path.is_dir():
        from .chip_audit import verified_chip_run
        require_external(root, audit_path)
        require_external(root, hg1_manifest_path)
        audit_parent = load_json(hg1_manifest_path)
        frozen_sha = commit_sha(audit_parent['commit_sha'])
        audit_files = Revision.at(root, frozen_sha).read_head()
        if 'design_contract' in parse_json(audit_files[PLAN_PATH]):
            from .verification_release import resolve
            published = resolve(root, audit_files, frozen_sha, repo_id, folder=amendments_folder,
                                fingerprint=expected_amendment_signer_fingerprint, revision=amended_oracle_revision)
            if (published['record']['amendments'] != layer0.get('oracle_amendments', [])
                    or published['head'] != layer0.get('review_evidence', {}).get('verification_release')
                    or published['initial_cert'] != digest(audit_parent.get('g1_measurement'))):
                raise ValueError('audit uses stale generation')
            amended_oracle_revision = published['head']
        reviewer_run = verified_chip_run(root, audit_path, layer0, audit_parent,
                                         Revision.at(root, frozen_sha).read_head(), amended_oracle_revision,
                                         engine_sha, ci_sha, models)
        audit = reviewer_run['audit']
    else:
        audit = load_json(audit_path)

    rebuilt = build_manifest(layer0, audit, models)
    ssot = evaluate_signoff_ssot(rebuilt, audit)
    rebuilt = bind_signoff_state(rebuilt, ssot)
    if canonical(rebuilt) != canonical(hg2_manifest):
        raise ValueError('hg2_manifest.json does not match deterministic rebuild from layer0 + audit + models')

    # Verify active Personal HG1 Freeze in the locked ledger without re-acquiring flock
    last_hg1, _, phase_hg1 = personal.history(folder, owner)
    if not last_hg1 or not last_hg1['checkpoint'] or last_hg1['response']['signed']['decision'] != 'Approve':
        raise ValueError('no active Personal HG1 approval')
    hg1_vote = last_hg1['response']['signed']
    eff_hg1_commit = commit_sha(hg1_commit or hg1_vote['subject']['ci']['merge_sha'])
    freeze_anchor = approval.verify_oracle_freeze_locked(folder, owner, eff_hg1_commit, work_id=None)
    if freeze_anchor.get('hg1_manifest_sha256') and freeze_anchor['hg1_manifest_sha256'] != layer0['parent_hg1']['manifest_sha256']:
        raise ValueError('layer0 parent_hg1.manifest_sha256 does not match active HG1 Freeze')
    # RC1-08 (C-3) & RC1-01 (C-2): Load frozen plan tolerances and verify or issue short-TTL Gate fresh receipt.
    frozen_files = Revision.at(root, eff_hg1_commit).read_head()
    frozen_plan = parse_json(frozen_files[PLAN_PATH])
    if reviewer_run is not None and frozen_sha != eff_hg1_commit:
        raise ValueError('Reviewer inspected a different HG1 freeze')
    if 'design_contract' in frozen_plan:
        if reviewer_run is None or layer0['review_evidence']['frozen_commit'] != eff_hg1_commit:
            raise ValueError('design contract requires the original foreground chip Reviewer run for this freeze')
    # F3-01: Unconditionally verify --amendments-folder and pinned signer fingerprint inside _rebuild_and_bind
    # regardless of whether --fresh-receipt or --dag-report is used.
    if 'design_contract' in frozen_plan:
        from .verification_release import check_current
        check_current(published)
    elif amendments_folder is not None:
        if not eff_amd_fp or not eff_amd_fp.strip():
            raise ValueError('--amendments-folder requires --expected-amendment-signer-fingerprint (or --expected-signer-fingerprint)')
        require_external(root, amendments_folder)
        active_changes = load_verified_amendments(
            amendments_folder,
            frozen_commit=eff_hg1_commit,
            epoch=int(frozen_plan['epoch']),
            expected_signer_fingerprint=eff_amd_fp,
        )
        if canonical(active_changes) != canonical(layer0.get('oracle_amendments', [])):
            raise ValueError('HG2 evidence predates the current approved verification changes')
    elif layer0.get('oracle_amendments'):
        raise ValueError('HG2 requires the matching signed amendment ledger')
    plan_tolerances = frozen_plan.get('measurement_tolerances') if isinstance(frozen_plan, dict) else None
    frozen_oracle_sha = (layer0['oracle_amendments'][-1]['new_oracle_tree_sha256']
                         if layer0.get('oracle_amendments') else oracle_tree_digest(frozen_files))
    if 'design_contract' in frozen_plan and published is None:
        raise ValueError('Missing verified toolchain release for HG2')
    tc_prov_sha = published['record']['toolchain_sha256'] if published is not None else (
        sha256(frozen_files['governance/toolchain.json']).hexdigest()
        if 'governance/toolchain.json' in frozen_files
        else digest({})
    )
    bud_ledger_sha = (
        sha256(budget_ledger.read_bytes()).hexdigest()
        if (budget_ledger is not None and budget_ledger.is_file())
        else digest({})
    )
    if 'design_contract' in frozen_plan:
        from .usage_snapshot import snapshot
        budget_ledger = ledger(root, budget_ledger, frozen_plan)
        bud_ledger_sha = snapshot(root, budget_ledger, repo_id, eff_hg1_commit, frozen_plan)
    eff_plan_sha = str(layer0['parent_hg1']['plan_sha256'])
    eff_l0_sha = digest(layer0)
    eff_cand_commit = commit_sha(str(layer0['worktree_ref']))
    eff_eng_sha = commit_sha(engine_sha)

    # P0-01 / P1-08: Independently re-hash archived artifacts and bind adopted/reference SPICE
    # diagnostics BEFORE any fresh verification, comparison, or fresh-receipt issuance!
    art_manifest_sha: str | None = None
    verified_artifacts = 0
    expected_art_sha = layer0.get('artifact_manifest_sha256')
    if artifacts_dir is not None:
        eff_plan_obj = parse_json(published['files'][PLAN_PATH]) if published is not None and PLAN_PATH in published['files'] else frozen_plan
        pex_pol = ((eff_plan_obj.get('design_contract') or {}).get('pex_policy') or {})
        exp_pex_top = pex_pol.get('top_subckt') if isinstance(pex_pol, dict) else None
        l0_arts = layer0.get('tapeout_artifacts') or {}
        art_info = verify_archived_artifacts(
            artifacts_dir,
            chip_root=root,
            expected_frozen_commit=eff_hg1_commit,
            expected_candidate_commit=str(layer0['worktree_ref']),
            expected_plan_sha256=str(layer0['parent_hg1']['plan_sha256']),
            expected_manifest_sha256=str(expected_art_sha) if expected_art_sha else None,
            expected_required_shas={
                key: str(l0_arts.get(key + '_sha256') or '')
                for key in ('final_gds', 'extracted_netlist')
                if layer0['all_can_tapeout'] or l0_arts.get(key + '_sha256') != 'MISSING'
            },
            expected_pex_top=exp_pex_top if isinstance(exp_pex_top, str) and exp_pex_top else None,
        )
        art_manifest_sha = art_info['manifest_sha256']
        verified_artifacts = art_info['verified_files']
        verify_bound_pex_diagnostics(layer0, art_info['pex_inspections'], effective_plan=eff_plan_obj)
        if 'design_contract' in frozen_plan:
            if digest(art_info['review_documents']) != digest(layer0['review_evidence']['documents']):
                raise ValueError('signed review does not reproduce archived measurements')
            from .inspection_format import verify_view
            if layer0['all_can_tapeout']:
                verify_view(artifacts_dir, frozen_plan, art_info['manifest'])
    elif expected_art_sha or ((layer0.get('review_evidence') or {}).get('pex_diagnostics') is not None):
        raise ValueError(
            'layer0 binds artifact_manifest_sha256; pass --artifacts-dir so archived files are independently re-hashed'
        )

    if fresh_receipt_path is not None:
        # RA2-02 / RB2-06: Require explicit external signer fingerprint pin when consuming --fresh-receipt
        if not expected_signer_fingerprint or not expected_signer_fingerprint.strip():
            raise ValueError('--fresh-receipt requires --expected-signer-fingerprint to pin the Gate signer key')
        require_external(root, fresh_receipt_path)
        receipt_doc = load_json(fresh_receipt_path)
        fresh_l0_verified = verify_fresh_verification_receipt(
            folder,
            receipt_doc,
            expected_frozen_commit=eff_hg1_commit,
            expected_candidate_commit=eff_cand_commit,
            expected_plan_sha256=eff_plan_sha,
            expected_oracle_tree_sha256=frozen_oracle_sha,
            expected_toolchain_provenance_sha256=tc_prov_sha,
            expected_budget_ledger_sha256=bud_ledger_sha,
            expected_layer0_sha256=eff_l0_sha,
            expected_owner_fingerprint=str(owner.get('fingerprint') or ''),
            expected_engine_sha=eff_eng_sha,
            expected_signer_fingerprint=expected_signer_fingerprint,
        )
        fresh_verification = {
            'frozen_commit': eff_hg1_commit,
            'candidate_commit': eff_cand_commit,
            'fresh_l0': fresh_l0_verified,
            'strict_budget_exact': budget_ledger is not None,
        }
    else:
        # RB3-01 / RC3-01 / RB4-01: Execute fresh Gate oracle-dag unconditionally INSIDE the Personal lock!
        fresh_verification = _execute_fresh_verification(
            root, repo_id, layer0_path=layer0_path, hg1_manifest_path=hg1_manifest_path,
            hg1_commit=eff_hg1_commit, budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            amendments_folder=amendments_folder,
            expected_amendment_signer_fingerprint=eff_amd_fp,
            amended_oracle_revision=amended_oracle_revision,
        )
    if fresh_verification['frozen_commit'] != eff_hg1_commit or fresh_verification['candidate_commit'] != str(layer0['worktree_ref']):
        raise ValueError('fresh Gate verification commits disagree with active HG1 Freeze or layer0.worktree_ref')
    _assert_fresh_layer0_matches(
        layer0,
        fresh_verification['fresh_l0'],
        strict_budget_exact=bool(fresh_verification.get('strict_budget_exact')),
        tolerances=plan_tolerances if isinstance(plan_tolerances, dict) else None,
    )
    if 'design_contract' in frozen_plan and fresh_receipt_path is None:
        check_current(published)
        if snapshot(root, budget_ledger, repo_id, eff_hg1_commit, frozen_plan) != bud_ledger_sha:
            raise ValueError('compute_budget_unverified: attempts changed during fresh measurement')
    if write_fresh_receipt_path is not None and fresh_receipt_path is None:
        require_external(root, write_fresh_receipt_path)
        from .usage_snapshot import decision_window
        with decision_window(root, {'publication': published, 'accounting': (budget_ledger, bud_ledger_sha), 'layer0': layer0}):
            issued_rec = issue_fresh_verification_receipt(
                folder,
                frozen_commit=eff_hg1_commit,
                candidate_commit=eff_cand_commit,
                plan_sha256=eff_plan_sha,
                oracle_tree_sha256=frozen_oracle_sha,
                toolchain_provenance_sha256=tc_prov_sha,
                budget_ledger_sha256=bud_ledger_sha,
                layer0_sha256=eff_l0_sha,
                owner_fingerprint=str(owner.get('fingerprint') or ''),
                fresh_l0=fresh_verification['fresh_l0'],
                engine_sha=eff_eng_sha,
                ttl_sec=fresh_receipt_ttl_sec,
            )
            write_fresh_receipt_path.parent.mkdir(parents=True, exist_ok=True)
            write_fresh_receipt_path.write_bytes(canonical(issued_rec) + b'\n')

    subject = {
        'schema': CHIP_HG2_SUBJECT_SCHEMA,
        'repository': owner['repo'],
        'repository_id': owner['repo_id'],
        'approver': owner['approver'],
        'fingerprint': owner['fingerprint'],
        'engine_sha': commit_sha(engine_sha),
        'ci_sha': commit_sha(ci_sha),
        'hg1_freeze_sha256': digest(freeze_anchor),
        'hg1_merged_sha': eff_hg1_commit,
        'hg2_manifest_sha256': digest(hg2_manifest),
        'layer0_sha256': digest(layer0),
        'audit_sha256': digest(audit),
        **({'reviewer_execution': reviewer_run['execution']} if reviewer_run is not None else {}),
        'candidate_id': hg2_manifest['candidate_id'],
        'tapeout_artifacts': dict(hg2_manifest['tapeout_artifacts']),
        'artifact_manifest_sha256': art_manifest_sha,
        'required_waiver_ids': list(hg2_manifest['required_waiver_ids']),
        'escalation_state': hg2_manifest['escalation_state'],
    }
    return {
        'layer0': layer0,
        'audit': audit,
        'hg2_manifest': hg2_manifest,
        'ssot': ssot,
        'freeze_anchor': freeze_anchor,
        'subject': subject,
        'subject_sha256': digest(subject),
        'verified_artifacts': verified_artifacts,
        'hg1_phase': phase_hg1,
        'publication': published,
        'accounting': (budget_ledger, bud_ledger_sha),
        'cpu_observations': fresh_verification.get('cpu_observations'),
    }


def _hg2_records(folder: Path, owner: dict[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for i, path in enumerate(sorted(folder.glob('hg2-decision-*.json')), start=1):
        if path != safe_path(folder, f'hg2-decision-{i:08d}.json'):
            raise ValueError('Personal HG2 decision sequence gap')
        rec = load_json(path)
        fields(rec, {'schema', 'ballot', 'auth_mode', 'recorded_at', 'proof'}, 'HG2 ledger record')
        if rec['schema'] != CHIP_HG2_RECORD_SCHEMA:
            raise ValueError('unsupported HG2 ledger record schema')
        ballot = rec['ballot']
        if not isinstance(ballot, dict) or ballot.get('schema') != CHIP_HG2_BALLOT_SCHEMA:
            raise ValueError('invalid HG2 ballot in ledger')
        if ballot.get('sequence') != i:
            raise ValueError('HG2 ballot sequence mismatch')
        challenge_hex = chip_hg2_challenge_sha256(owner, ballot)
        if rec['auth_mode'] == 'strict':
            if owner['schema'] != personal.YUBIKEY:
                raise ValueError('strict HG2 record requires YubiKey owner registration')
            webauthn.verify_chip_hg2(owner, bytes.fromhex(challenge_hex), rec['proof'])
        elif rec['auth_mode'] == 'trustful':
            if owner['schema'] != personal.TRUSTFUL:
                raise ValueError('trustful HG2 record requires trustful owner registration')
            _verify_trustful_hg2(owner, challenge_hex.encode('ascii'), rec['proof'])
        else:
            raise ValueError('unknown HG2 auth_mode in ledger')
        records.append(rec)
    return records


def _decision_matrix(hg2_manifest: dict[str, Any]) -> dict[str, Any]:
    req_waivers = list(hg2_manifest.get('required_waiver_ids') or [])
    matrix: dict[str, Any] = {}
    for choice in HUMAN_TO_LEAN_CHOICE:
        unsigned = evaluate_human_decision(
            hg2_manifest, choice, accepted_waiver_ids=req_waivers, verified_hardware_signature=False,
        )
        signed_no_waiver = evaluate_human_decision(
            hg2_manifest, choice, accepted_waiver_ids=(), verified_hardware_signature=True,
        )
        signed_with_waivers = evaluate_human_decision(
            hg2_manifest, choice, accepted_waiver_ids=req_waivers, verified_hardware_signature=True,
        )
        matrix[choice] = {
            'unsigned_allowed': unsigned['allowed'],
            'signed_without_waivers_allowed': signed_no_waiver['allowed'],
            'signed_with_required_waivers_allowed': signed_with_waivers['allowed'],
            'effect_if_signed': signed_with_waivers['effect'],
        }
    return matrix


def inspect_hg2(
    root: Path,
    repo_id: int,
    engine_root: Path,
    engine_sha: str,
    ci_sha: str,
    *,
    layer0_path: Path,
    audit_path: Path,
    models_path: Path,
    hg2_manifest_path: Path,
    hg1_commit: str | None = None,
    artifacts_dir: Path | None = None,
    dag_report_path: Path | None = None,
    hg1_manifest_path: Path | None = None,
    verify_fresh: bool = True,
    budget_ledger: Path | None = None,
    trial_ledger: Path | None = None,
    fresh_receipt_path: Path | None = None,
    write_fresh_receipt_path: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amendments_folder: Path | None = None,
    expected_amendment_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
) -> dict[str, Any]:
    """Read-only chip/v1 HG2 preflight verifying freeze, fresh Gate oracle-dag, manifest rebuild, artifacts, and decision matrix (F-24/RB3-01)."""
    _operator()
    root_path = root.resolve(strict=True)
    with personal.locked(root_path, repo_id, mode='chip') as (folder, owner):
        bound = _rebuild_and_bind(
            root=root_path, folder=folder, owner=owner, repo_id=repo_id,
            engine_root=engine_root, engine_sha=engine_sha, ci_sha=ci_sha,
            layer0_path=layer0_path, audit_path=audit_path,
            models_path=models_path, hg2_manifest_path=hg2_manifest_path,
            hg1_commit=hg1_commit, artifacts_dir=artifacts_dir,
            dag_report_path=dag_report_path, hg1_manifest_path=hg1_manifest_path,
            verify_fresh=verify_fresh,
            budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            fresh_receipt_path=fresh_receipt_path, write_fresh_receipt_path=write_fresh_receipt_path,
            expected_signer_fingerprint=expected_signer_fingerprint, amendments_folder=amendments_folder,
            expected_amendment_signer_fingerprint=expected_amendment_signer_fingerprint,
            amended_oracle_revision=amended_oracle_revision,
        )
        prior_records = _hg2_records(folder, owner)
        amode = hg1.MODES.get(owner['schema'], 'legacy')
        handoff = None
        if prior_records and bound['layer0']['parent_hg1']['epoch'] == 1:
            from prism_core.design_contract import epoch_handoff
            from prism_core.knowledge import extract_compiled_guards
            handoff = epoch_handoff(prior_records, bound['subject'], extract_compiled_guards(bound['ssot']['evidence_graph']))
        return {
            'status': 'hg2_preflight_ready',
            'cpu_observations': bound.get('cpu_observations'),
            **({'next_epoch_reference': handoff} if handoff else {}),
            'approval_mode': amode,
            'subject_sha256': bound['subject_sha256'],
            'subject': bound['subject'],
            'hg1_freeze_sha256': bound['subject']['hg1_freeze_sha256'],
            'hg2_manifest_sha256': bound['subject']['hg2_manifest_sha256'],
            'escalation_state': bound['hg2_manifest']['escalation_state'],
            'required_waiver_ids': bound['subject']['required_waiver_ids'],
            'tapeout_allowed_by_ssot': bool(bound['ssot']['tapeout_allowed']),
            'verified_archived_artifacts': bound['verified_artifacts'],
            'recorded_hg2_decisions': len(prior_records),
            'decision_matrix': _decision_matrix(bound['hg2_manifest']),
            'can_ship': False,
            'can_tapeout': False,
        }


def prepare_strict_challenge(
    root: Path,
    repo_id: int,
    engine_root: Path,
    engine_sha: str,
    ci_sha: str,
    *,
    layer0_path: Path,
    audit_path: Path,
    models_path: Path,
    hg2_manifest_path: Path,
    human_decision: str,
    confirm_subject: str,
    accepted_waivers: tuple[str, ...] = (),
    override_reviewer_block: bool = False,
    override_reason: str = '',
    pivot_counterexample: bool = False,
    hg1_commit: str | None = None,
    artifacts_dir: Path | None = None,
    dag_report_path: Path | None = None,
    hg1_manifest_path: Path | None = None,
    verify_fresh: bool = True,
    budget_ledger: Path | None = None,
    trial_ledger: Path | None = None,
    fresh_receipt_path: Path | None = None,
    write_fresh_receipt_path: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amendments_folder: Path | None = None,
    expected_amendment_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
    ttl_sec: int = STRICT_HG2_CHALLENGE_DEFAULT_TTL_SEC,
    now_override: int | None = None,
) -> dict[str, Any]:
    """Phase 1 of Strict YubiKey HG2 ceremony: freeze exact ballot & persist single-use challenge (P1-04/RB3-01)."""
    _operator()
    if type(ttl_sec) is not int or not (30 <= ttl_sec <= STRICT_HG2_CHALLENGE_MAX_TTL_SEC):
        raise ValueError(f'ttl_sec must be integer in [30, {STRICT_HG2_CHALLENGE_MAX_TTL_SEC}]')
    root_path = root.resolve(strict=True)
    expected_sub = hex_digest(confirm_subject, 'confirm_subject')

    with personal.locked(root_path, repo_id, mode='chip') as (folder, owner):
        if owner['schema'] != personal.YUBIKEY:
            raise ValueError('--prepare-challenge is only for Strict YubiKey registrations')
        bound = _rebuild_and_bind(
            root=root_path, folder=folder, owner=owner, repo_id=repo_id,
            engine_root=engine_root, engine_sha=engine_sha, ci_sha=ci_sha,
            layer0_path=layer0_path, audit_path=audit_path,
            models_path=models_path, hg2_manifest_path=hg2_manifest_path,
            hg1_commit=hg1_commit, artifacts_dir=artifacts_dir,
            dag_report_path=dag_report_path, hg1_manifest_path=hg1_manifest_path,
            verify_fresh=verify_fresh,
            budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            fresh_receipt_path=fresh_receipt_path, write_fresh_receipt_path=write_fresh_receipt_path,
            expected_signer_fingerprint=expected_signer_fingerprint, amendments_folder=amendments_folder,
            expected_amendment_signer_fingerprint=expected_amendment_signer_fingerprint,
            amended_oracle_revision=amended_oracle_revision,
        )
        if bound['subject_sha256'] != expected_sub:
            raise ValueError('HG2 subject_sha256 mismatch; run --inspect to verify current subject')

        eval_res = evaluate_human_decision(
            bound['hg2_manifest'],
            human_decision,
            accepted_waiver_ids=accepted_waivers,
            override_reviewer_block=override_reviewer_block,
            override_reason=override_reason,
            pivot_counterexample=pivot_counterexample,
            verified_hardware_signature=True,
        )
        if not eval_res['allowed']:
            raise ValueError(
                f'HG2 decision {human_decision!r} rejected by Layer-2 kernel '
                f'(escalation={bound["hg2_manifest"]["escalation_state"]}, '
                f'required_waivers={bound["subject"]["required_waiver_ids"]}, '
                f'accepted={sorted(set(accepted_waivers))})'
            )

        prior_records = _hg2_records(folder, owner)
        seq = len(prior_records) + 1
        previous = digest(prior_records[-1]['ballot']) if prior_records else None
        now = int(time()) if now_override is None else int(now_override)
        ballot = {
            'schema': CHIP_HG2_BALLOT_SCHEMA,
            'sequence': seq,
            'previous': previous,
            'issued_at': now,
            'decision': human_decision,
            'lean_choice': eval_res['lean_choice'],
            'effect': eval_res['effect'],
            'accepted_waiver_ids': eval_res['accepted_waiver_ids'],
            'override_recorded': eval_res['override_recorded'],
            'override_sha256': eval_res['override_sha256'],
            **({'pivot_evidence_sha256': eval_res['pivot_evidence_sha256'],
                'pivot_witnesses': eval_res['pivot_witnesses']}
               if eval_res['lean_choice'] == 'EarlyPivot' else {}),
            'subject_sha256': bound['subject_sha256'],
            'subject': bound['subject'],
        }
        challenge_hex = chip_hg2_challenge_sha256(owner, ballot)
        pending = {
            'schema': CHIP_HG2_CHALLENGE_SCHEMA,
            'challenge_sha256': challenge_hex,
            'issued_at': now,
            'expires_at': now + ttl_sec,
            'ballot': ballot,
        }
        c_file = safe_path(folder, f'hg2-challenge-{challenge_hex[:16]}.json')
        personal.store(c_file, pending)
        return {
            'status': 'hg2_challenge_prepared',
            'approval_mode': 'strict',
            'challenge_sha256': challenge_hex,
            'sequence': seq,
            'issued_at': now,
            'expires_at': now + ttl_sec,
            'decision': human_decision,
            'subject_sha256': bound['subject_sha256'],
            'ballot_sha256': digest(ballot),
            'can_ship': False,
            'can_tapeout': False,
        }


def record(
    root: Path,
    repo_id: int,
    engine_root: Path,
    engine_sha: str,
    ci_sha: str,
    *,
    layer0_path: Path,
    audit_path: Path,
    models_path: Path,
    hg2_manifest_path: Path,
    human_decision: str,
    confirm_subject: str,
    accepted_waivers: tuple[str, ...] = (),
    override_reviewer_block: bool = False,
    override_reason: str = '',
    pivot_counterexample: bool = False,
    hg1_commit: str | None = None,
    artifacts_dir: Path | None = None,
    dag_report_path: Path | None = None,
    hg1_manifest_path: Path | None = None,
    verify_fresh: bool = True,
    budget_ledger: Path | None = None,
    trial_ledger: Path | None = None,
    fresh_receipt_path: Path | None = None,
    write_fresh_receipt_path: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amendments_folder: Path | None = None,
    expected_amendment_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
    webauthn_assertion_path: Path | None = None,
    challenge_sha256: str | None = None,
    now_override: int | None = None,
) -> dict[str, Any]:
    """Sign and immutably record a chip/v1 HG2 decision in the external Personal ledger (F-24/P1-04/RB3-01)."""
    _operator()
    root_path = root.resolve(strict=True)
    expected_sub = hex_digest(confirm_subject, 'confirm_subject')
    if webauthn_assertion_path is not None:
        require_external(root_path, webauthn_assertion_path)

    with personal.locked(root_path, repo_id, mode='chip') as (folder, owner):
        if owner['schema'] not in hg1.MODES:
            raise ValueError('legacy Ed25519 history is read-only')
        amode = hg1.MODES[owner['schema']]
        bound = _rebuild_and_bind(
            root=root_path, folder=folder, owner=owner, repo_id=repo_id,
            engine_root=engine_root, engine_sha=engine_sha, ci_sha=ci_sha,
            layer0_path=layer0_path, audit_path=audit_path,
            models_path=models_path, hg2_manifest_path=hg2_manifest_path,
            hg1_commit=hg1_commit, artifacts_dir=artifacts_dir,
            dag_report_path=dag_report_path, hg1_manifest_path=hg1_manifest_path,
            verify_fresh=verify_fresh,
            budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            fresh_receipt_path=fresh_receipt_path, write_fresh_receipt_path=write_fresh_receipt_path,
            expected_signer_fingerprint=expected_signer_fingerprint, amendments_folder=amendments_folder,
            expected_amendment_signer_fingerprint=expected_amendment_signer_fingerprint,
            amended_oracle_revision=amended_oracle_revision,
        )
        if bound['subject_sha256'] != expected_sub:
            raise ValueError('HG2 subject_sha256 mismatch; run --inspect to verify current subject')

        eval_res = evaluate_human_decision(
            bound['hg2_manifest'],
            human_decision,
            accepted_waiver_ids=accepted_waivers,
            override_reviewer_block=override_reviewer_block,
            override_reason=override_reason,
            pivot_counterexample=pivot_counterexample,
            verified_hardware_signature=True,
        )
        if not eval_res['allowed']:
            raise ValueError(
                f'HG2 decision {human_decision!r} rejected by Layer-2 kernel '
                f'(escalation={bound["hg2_manifest"]["escalation_state"]}, '
                f'required_waivers={bound["subject"]["required_waiver_ids"]}, '
                f'accepted={sorted(set(accepted_waivers))})'
            )

        prior_records = _hg2_records(folder, owner)
        seq = len(prior_records) + 1
        previous = digest(prior_records[-1]['ballot']) if prior_records else None
        now = int(time()) if now_override is None else int(now_override)

        from .usage_snapshot import decision_window
        with decision_window(root_path, bound):
            if amode == 'strict':
                if challenge_sha256 is None:
                    raise ValueError(
                        'Strict YubiKey HG2 signing requires two-phase ceremony: '
                        'run --prepare-challenge first, then submit --challenge-sha256 <hex> with --webauthn-assertion <path>'
                    )
                want_ch = hex_digest(challenge_sha256, 'challenge_sha256')
                if webauthn_assertion_path is None:
                    raise ValueError(
                        f'Strict YubiKey HG2 signing requires --webauthn-assertion <path> '
                        f'for challenge_sha256={want_ch}'
                    )
                c_file = safe_path(folder, f'hg2-challenge-{want_ch[:16]}.json')
                consumed_file = safe_path(folder, f'hg2-challenge-{want_ch[:16]}.consumed.json')
                if not c_file.is_file():
                    raise ValueError(f'unknown Strict HG2 challenge_sha256={want_ch[:16]}; run --prepare-challenge first')
                if consumed_file.exists():
                    raise ValueError('Strict HG2 challenge has already been consumed (replay rejected)')
                pending = load_json(c_file)
                fields(pending, {'schema', 'challenge_sha256', 'issued_at', 'expires_at', 'ballot'}, 'HG2 pending challenge')
                if pending['schema'] != CHIP_HG2_CHALLENGE_SCHEMA or pending['challenge_sha256'] != want_ch:
                    raise ValueError('corrupted or mismatched Strict HG2 pending challenge')
                p_issued, p_expires = pending['issued_at'], pending['expires_at']
                if type(p_issued) is not int or type(p_expires) is not int or p_expires <= p_issued:
                    raise ValueError('invalid Strict HG2 pending challenge timestamps')
                if now + 60 < p_issued:
                    raise ValueError('Strict HG2 pending challenge issued_at is in the future')
                if now > p_expires:
                    raise ValueError('Strict HG2 challenge has expired; run --prepare-challenge again')
                ballot = pending['ballot']
                if (ballot.get('sequence') != seq or ballot.get('previous') != previous
                        or ballot.get('decision') != human_decision
                        or ballot.get('accepted_waiver_ids') != eval_res['accepted_waiver_ids']
                        or ballot.get('override_recorded') != eval_res['override_recorded']
                        or ballot.get('override_sha256') != eval_res['override_sha256']
                        or canonical(ballot.get('subject')) != canonical(bound['subject'])):
                    raise ValueError(
                        'HG2 subject, freeze, candidate, ledger sequence, or decision changed since --prepare-challenge; '
                        're-prepare a fresh challenge'
                    )
                challenge_hex = chip_hg2_challenge_sha256(owner, ballot)
                if challenge_hex != want_ch:
                    raise ValueError('recomputed Strict HG2 challenge_sha256 mismatch')
                assertion = load_json(webauthn_assertion_path)
                webauthn.verify_chip_hg2(owner, bytes.fromhex(challenge_hex), assertion)
                proof: Any = assertion
                # Atomically mark single-use challenge consumed before recording decision
                personal.store(consumed_file, {
                    'schema': 'prism.chip-hg2-challenge-consumed/v1',
                    'challenge_sha256': want_ch,
                    'consumed_at': now,
                    'sequence': seq,
                })
            else:
                ballot = {
                    'schema': CHIP_HG2_BALLOT_SCHEMA,
                    'sequence': seq,
                    'previous': previous,
                    'issued_at': now,
                    'decision': human_decision,
                    'lean_choice': eval_res['lean_choice'],
                    'effect': eval_res['effect'],
                    'accepted_waiver_ids': eval_res['accepted_waiver_ids'],
                    'override_recorded': eval_res['override_recorded'],
                    'override_sha256': eval_res['override_sha256'],
                    **({'pivot_evidence_sha256': eval_res['pivot_evidence_sha256'],
                        'pivot_witnesses': eval_res['pivot_witnesses']}
                       if eval_res['lean_choice'] == 'EarlyPivot' else {}),
                    'subject_sha256': bound['subject_sha256'],
                    'subject': bound['subject'],
                }
                challenge_hex = chip_hg2_challenge_sha256(owner, ballot)
                proof = _sign_trustful_hg2(root_path, owner, challenge_hex.encode('ascii'))

            rec = {
                'schema': CHIP_HG2_RECORD_SCHEMA,
                'auth_mode': amode,
                'recorded_at': now,
                'ballot': ballot,
                'proof': proof,
            }
            rec_file = safe_path(folder, f'hg2-decision-{seq:08d}.json')
            personal.store(rec_file, rec)
        return {
            'status': 'hg2_recorded',
            'approval_mode': amode,
            'sequence': seq,
            'decision': human_decision,
            'lean_choice': eval_res['lean_choice'],
            'effect': eval_res['effect'],
            'subject_sha256': bound['subject_sha256'],
            'ballot_sha256': digest(ballot),
            'accepted_waiver_ids': eval_res['accepted_waiver_ids'],
            'can_ship': False,
            'can_tapeout': False,
        }


def verify_preship(
    root: Path,
    repo_id: int,
    engine_root: Path,
    engine_sha: str,
    ci_sha: str,
    *,
    layer0_path: Path,
    audit_path: Path,
    models_path: Path,
    hg2_manifest_path: Path,
    hg1_commit: str | None = None,
    artifacts_dir: Path | None = None,
    dag_report_path: Path | None = None,
    hg1_manifest_path: Path | None = None,
    verify_fresh: bool = True,
    budget_ledger: Path | None = None,
    trial_ledger: Path | None = None,
    fresh_receipt_path: Path | None = None,
    write_fresh_receipt_path: Path | None = None,
    expected_signer_fingerprint: str | None = None,
    amendments_folder: Path | None = None,
    expected_amendment_signer_fingerprint: str | None = None,
    amended_oracle_revision: str | None = None,
) -> dict[str, Any]:
    """Post-signing pre-ship verification proving freeze, fresh Gate oracle-dag, manifest rebuild, artifacts, waivers, and signature (F-24/RB3-01)."""
    _operator()
    root_path = root.resolve(strict=True)
    with personal.locked(root_path, repo_id, mode='chip') as (folder, owner):
        amode = hg1.MODES.get(owner['schema'], 'legacy')
        bound = _rebuild_and_bind(
            root=root_path, folder=folder, owner=owner, repo_id=repo_id,
            engine_root=engine_root, engine_sha=engine_sha, ci_sha=ci_sha,
            layer0_path=layer0_path, audit_path=audit_path,
            models_path=models_path, hg2_manifest_path=hg2_manifest_path,
            hg1_commit=hg1_commit, artifacts_dir=artifacts_dir,
            dag_report_path=dag_report_path, hg1_manifest_path=hg1_manifest_path,
            verify_fresh=verify_fresh,
            budget_ledger=budget_ledger, trial_ledger=trial_ledger,
            fresh_receipt_path=fresh_receipt_path, write_fresh_receipt_path=write_fresh_receipt_path,
            expected_signer_fingerprint=expected_signer_fingerprint, amendments_folder=amendments_folder,
            expected_amendment_signer_fingerprint=expected_amendment_signer_fingerprint,
            amended_oracle_revision=amended_oracle_revision,
        )
        records = _hg2_records(folder, owner)
        if not records:
            raise ValueError('no recorded chip/v1 HG2 decision in Personal ledger')
        latest = records[-1]
        ballot = latest['ballot']
        if canonical(ballot['subject']) != canonical(bound['subject']):
            raise ValueError('recorded HG2 decision subject disagrees with current manifest/freeze/artifacts')

        is_strict_hw = latest['auth_mode'] == 'strict' and owner['schema'] == personal.YUBIKEY
        from prism_core.chip_epoch import extract_chip_pivot_witnesses
        pivot_ok = (
            ballot['decision'] == 'ECO_ROLLBACK_TO_HG1'
            and extract_chip_pivot_witnesses(bound['hg2_manifest'])['eligible']
        )
        eval_hw = evaluate_human_decision(
            bound['hg2_manifest'],
            ballot['decision'],
            accepted_waiver_ids=ballot['accepted_waiver_ids'],
            override_reviewer_block=bool(ballot.get('override_recorded')),
            override_reason='recorded-override' if ballot.get('override_recorded') else '',
            pivot_counterexample=pivot_ok,
            verified_hardware_signature=is_strict_hw,
        )
        eval_rehearsal = evaluate_human_decision(
            bound['hg2_manifest'],
            ballot['decision'],
            accepted_waiver_ids=ballot['accepted_waiver_ids'],
            override_reviewer_block=bool(ballot.get('override_recorded')),
            override_reason='recorded-override' if ballot.get('override_recorded') else '',
            pivot_counterexample=pivot_ok,
            verified_hardware_signature=True,
        )
        from .usage_snapshot import decision_window
        with decision_window(root_path, bound):
            can_ship_now = bool(is_strict_hw and eval_hw['allowed'] and eval_hw['effect'] == 'Ship')
        return {
            'status': 'preship_verified' if can_ship_now else ('trustful_rehearsal_verified' if eval_rehearsal['allowed'] else 'preship_blocked'),
            'approval_mode': amode,
            'hardware_signature_verified': is_strict_hw,
            'signature_verified': True,
            'sequence': ballot['sequence'],
            'decision': ballot['decision'],
            'effect': eval_hw['effect'] if is_strict_hw else eval_rehearsal['effect'],
            'accepted_waiver_ids': ballot['accepted_waiver_ids'],
            'subject_sha256': bound['subject_sha256'],
            'hg1_freeze_sha256': bound['subject']['hg1_freeze_sha256'],
            'hg2_manifest_sha256': bound['subject']['hg2_manifest_sha256'],
            'verified_archived_artifacts': bound['verified_artifacts'],
            'rehearsal_preship_ok': bool(eval_rehearsal['allowed']),
            'can_ship': can_ship_now,
            'can_tapeout': False,
        }
