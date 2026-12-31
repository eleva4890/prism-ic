"""Materialize only frozen view artifacts and explicitly authorized review inputs."""
from hashlib import sha256
import os

from prism_core.canonical import canonical, commit_sha, digest
from prism_core.design_contract import inspection_targets
from prism_core.obligations import measured_file
from .chip_audit import audit_request, _facts
from .documents import load_json, parse_json, publish, safe_path
from .git_snapshot import Revision, require_external
from .oracle_tree import oracle_tree_digest
from .inspection_format import verify_view


def inspection_files(layer, plan, dag, archive, base):
    """Copy only specifically frozen review targets after verifying the current archive."""
    from .hg2_chip import verify_archived_artifacts
    view = plan['design_contract']['inspection']
    node = view['node']
    verified = verify_archived_artifacts(
        archive, chip_root=base, expected_frozen_commit=dag['frozen_commit'],
        expected_candidate_commit=layer['worktree_ref'], expected_plan_sha256=dag['plan_sha256'],
        expected_manifest_sha256=layer['artifact_manifest_sha256'],
        expected_oracle_tree_sha256=dag['oracle_tree_sha256'])
    verify_view(archive, plan, verified['manifest'])
    source = 'work_results' if node in plan['atomic_gates'] else 'integration_results'
    meas = dag[source][node]['measurement']
    paths = {}
    for kind, name in inspection_targets(view):
        key = meas['artifacts'][name]
        if not measured_file(node, name, key, meas, verified['manifest']):
            raise ValueError(f'unverified inspection file: {kind}')
        if kind == 'gds' and layer['tapeout_artifacts']['final_gds_sha256'] == 'MISSING':
            raise ValueError('cannot match inspection GDS: missing final_gds.gds')
        if kind == 'gds' and key != layer['tapeout_artifacts']['final_gds_sha256']:
            raise ValueError('inspection GDS differs from final GDS')
        raw = safe_path(archive, f'{node}/{name}').read_bytes()
        if sha256(raw).hexdigest() != key:
            raise ValueError('changed inspection file')
        # Relative cell references must still resolve in the read-only copy.
        paths[name] = raw
    paths['identity.json'] = canonical(dict(candidate=layer['worktree_ref'], layer0_sha256=digest(layer), view=view,
                                           files={k: sha256(b).hexdigest() for k, b in paths.items()}))
    return paths


def package_review(args, report):
    request_out = getattr(args, 'audit_request_out', None)
    inspect_out = getattr(args, 'inspection_out', None)
    if not request_out and not inspect_out:
        return
    root = args.root
    dag = load_json(args.dag_report)
    manifest = load_json(args.hg1_manifest)
    layer = report['layer0']
    if (digest(manifest) != layer['parent_hg1']['manifest_sha256']
            or manifest['commit_sha'] != dag['frozen_commit'] or dag['candidate_commit'] != layer['worktree_ref']):
        raise ValueError('HG2 review target changed')
    files = Revision.at(root, commit_sha(dag['frozen_commit'])).read_head()
    plan = parse_json(files['governance/plan.json'])
    if digest(plan) != layer['parent_hg1']['plan_sha256']:
        raise ValueError('review plan differs from HG1')
    if inspect_out:
        require_external(root, inspect_out)
        if not args.artifacts_dir or not plan.get('design_contract', {}).get('inspection'):
            raise ValueError('inspection requires a frozen view and verified archive')
        paths = inspection_files(layer, plan, dag, args.artifacts_dir, root)
        publish(inspect_out, paths)
        for name in paths:
            (inspect_out / name).chmod(0o400)
    if not request_out:
        return
    require_external(root, request_out)
    cfg = parse_json(files['prism.json'])
    if (cfg['mode'] != 'chip' or not layer['hg1_freeze_intact'] or args.allow_reused_receipts
            or dag.get('reused_works') or dag.get('freeze_verified') is not True):
        raise ValueError('chip HG2 review requires the verified freeze and a fresh DAG')
    oracle = files
    if dag.get('applied_amendments'):
        revision = dag.get('verification_release') or args.audit_oracle_revision
        if args.audit_oracle_revision and revision != args.audit_oracle_revision:
            raise ValueError('stale audit revision')
        oracle = Revision.at(root, commit_sha(revision)).read_head()
    if oracle_tree_digest(oracle) != dag.get('oracle_tree_sha256'):
        raise ValueError('requested audit source differs from measured oracle')
    from .chip_audit import bound_audit_sources
    bound_sources = bound_audit_sources(files, oracle, amended=bool(dag.get('applied_amendments')))
    facts = _facts(layer, files, oracle, manifest, root=root)
    data = audit_request(facts, bound_sources, args.audit_source or [], cfg['models'], args.audit_engine_sha, cfg['ci_sha'])
    raw = canonical(data)
    with os.fdopen(os.open(request_out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as stream:
        stream.write(raw)
    report.update(audit_request_sha256=digest(data), omitted_sources=data['facts']['omitted_sources'])
