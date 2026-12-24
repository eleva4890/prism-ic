"""Personal DAC Work. The runner can replay a circuit but has no access to the user's Freeze."""
from dataclasses import dataclass

from adapters.undine import dac
from prism_core import dac_source, dac_work as work, hg2
from prism_core.hg1 import MODES
from prism_core.canonical import canonical, commit_sha, digest, hex_digest
from . import approval, dac_tile, native_evidence as native, personal, release, undine_ci as hg1, undine_phase0 as phase
from .documents import file_hashes, load_json, parse_json, publish, read_file, safe_path
from .git_snapshot import Revision, Source, changed_files, commit_parents, git, read_tree, require_external, same_child_tree
from .scaffold import PROJECT, validate_project


def design_bytes(raw):
    value = parse_json(raw)
    work.validate_design(value)
    if canonical(value) != raw:
        raise ValueError('expected canonical DAC design bytes')
    return value


@dataclass(frozen=True)
class Inputs:
    merged: str
    request_head: str
    request: dict
    nodes: tuple
    build: dict | None
    env: dict
    source: dict | None
    recipe: dict


def inputs(root, revision, files, engine, ci):
    """Walk back to the unique HG1 merge. Check *every* intermediate tree including PR heads."""
    if hg1.REQUEST not in files:
        raise ValueError('missing HG1 request')
    request = parse_json(files[hg1.REQUEST])
    hg1.validate_request(request, ci)
    base = request['base_sha']
    config = validate_project(parse_json(files[PROJECT]), ci, mode='undine')
    original = Revision.at(root, base).read_head()
    bench, nodes = phase.validate_inputs(original, config)
    expected = {**original, hg1.REQUEST: canonical(request)}
    if (bench is not dac or request['engine_sha'] != commit_sha(engine) or request['recipe'] != dac.RECIPE
            or request['contract_sha256'] != hg1.contract_digest(original)
            or files.keys() != expected.keys() or any(files[k] != v for k, v in expected.items() if k != work.DESIGN)):
        raise ValueError('changed Work scope, contract, HG1 request or release')
    build, env = phase.build_inputs(bench, nodes, files, revision, engine, ci)
    if request['environment_sha256'] != digest(env):
        raise ValueError('different HG1 environment')
    history = []
    cursor = revision
    current = read_tree(root, cursor)
    while True:
        parents = commit_parents(root, cursor)
        if len(parents) not in (1, 2):
            raise ValueError('expected a descendant of the HG1 merge')
        parent = parents[0]
        if len(parents) == 2:
            if (commit_parents(root, parents[1]) != [parent] or read_tree(root, parents[1]) != current):
                raise ValueError('unexpected side history or merge resolution')
        previous = read_tree(root, parent)
        changed = changed_files(previous, current)
        if parent == base:
            if (len(parents) != 2 or changed != {hg1.REQUEST} or hg1.REQUEST in previous
                    or git(root, 'cat-file', 'blob', current[hg1.REQUEST]) != canonical(request)):
                raise ValueError('expected the original HG1 merge and parents')
            break
        if changed != {work.DESIGN} or previous.keys() != current.keys():
            raise ValueError('unexpected change in Work history outside write_scope')
        design = design_bytes(git(root, 'cat-file', 'blob', current[work.DESIGN]))
        history.append({'commit': cursor, 'parents': parents, 'design_sha256': digest(design)})
        cursor, current = parent, previous
    measured = None if revision == cursor else work.work_build(build, design_bytes(files[work.DESIGN]), cursor, request)
    source = None
    recipe = dac_tile.recipe(original)
    if measured is not None:
        source = dac_source.snapshot(measured, recipe, hg1.REQUEST, parents[1], base, history[::-1])
    return Inputs(cursor, parents[1], request, tuple(nodes), measured, env, source, recipe)


def active(folder, owner, engine, ci, ctx):
    if load_json(safe_path(folder, 'owner.json')) != owner:
        raise ValueError('changed Personal owner')
    return approval.active_freeze(folder, owner, engine, ci, ctx.merged, ctx.request, ctx.request_head)


def review_source(root, engine_root, folder, owner, candidate, *, expected_scope):
    """Re-read under the caller's Personal lock. No runner or report can stand in for the local Freeze."""
    engine, ci = candidate['engine_sha'], candidate['ci_sha']
    release.verify_local(root, engine_root, engine, ci)
    live = Source.current(root)
    if (candidate['repo'] != owner['repo'] or candidate['repo_id'] != owner['repo_id']
            or live.head != candidate['head']):
        raise ValueError('different HG2 repository or Work head')
    files = live.read_head()
    ctx = inputs(root, live.head, files, engine, ci)
    anchor = active(folder, owner, engine, ci, ctx)
    if (ctx.source is None or digest(anchor) != candidate['freeze_sha256'] or live.read_head() != files):
        raise ValueError('missing or changed HG2 Work or Freeze')
    hg2.verify_freeze(ctx.source, ctx.recipe, candidate, expected_scope)
    return ctx.source


def _fixed_inputs(ctx):
    build = ctx.build
    views, spice = dac.work_inputs(build['design']['driver_n_um'])
    return native.fixed_inputs(dac, build, ctx.env, views[f'libs/analog/{dac.TB}/{dac.TB}.sch'], spice)


def _project(ctx, artifacts):
    record = native.read_record(artifacts)
    vectors = native.vector_digest(artifacts['simulation.raw'], record['raw_sha256'])
    screen = work.assess(ctx.nodes, ctx.build, record, vectors)
    manifest = {'schema': 'prism.review/v1', 'domain': 'undine', 'node': work.WORK, 'gate_type': work.WORK,
                'run_id': record['run_id'], 'commit_sha': record['commit_sha'], 'screen_sha256': digest(screen),
                'source_sha256': digest(ctx.source), 'sha256': file_hashes(artifacts)}
    return screen, manifest


def _measure(root, ctx, output):
    fixed = _fixed_inputs(ctx)
    artifacts = native.measure(dac, root, output, ctx.build, fixed)
    screen, manifest = _project(ctx, artifacts)
    return screen, manifest, {**artifacts, 'ReviewManifest.json': canonical(manifest)}


def verify_merge(source, head, config, engine, output):
    root, merge = source.root, source.head
    if (source.changed_paths() != {work.DESIGN} or commit_parents(root, merge) != [source.base, head]
            or not same_child_tree(root, source.base, head, merge)):
        raise ValueError('expected only one DAC Work commit and its unchanged test merge')
    with native.replay(source) as (_, files):
        ctx = inputs(root, merge, files, engine, config['ci_sha'])
        with native.measurement_output(root, output) as folder:
            screen, _, artifacts = _measure(root, ctx, folder)
            publish(folder/'evidence', artifacts)
    # The runner emits only bindings and verdicts. Waveforms and scalar values stay on disk.
    public = {k: screen[k] for k in ('domain', 'node', 'recipe', 'epoch', 'level', 'result', 'failures',
                                    'hg1_merged_sha', 'request_sha256', 'contract_sha256', 'design_sha256',
                                    'work_result', 'can_promote', 'can_merge', 'can_checkpoint', 'can_tapeout')}
    return {**public, 'schema': work.GATE, 'target': 'pull_request_merge', 'base_sha': source.base,
            'head_sha': head, 'merge_sha': merge, 'base_ci_sha': config['ci_sha'], 'engine_sha': engine,
            'source_sha256': digest(ctx.source), 'screen_sha256': digest(screen),
            'review_authenticated': False, 'can_freeze': False}


def _receipt(anchor, screen, manifest):
    return {'schema': 'prism.dac-measurement-receipt/v1', 'freeze_sha256': digest(anchor),
            'head_sha': manifest['commit_sha'], 'manifest_sha256': digest(manifest), 'screen': screen}


def _read_receipt(root, folder, pin, ctx, anchor):
    if not folder.is_absolute():
        raise ValueError('expected absolute external receipt directory')
    require_external(root, folder)
    raw = read_file(safe_path(folder, 'MeasurementReceipt.json'))
    receipt = parse_json(raw)
    if digest(receipt) != hex_digest(pin, 'measurement receipt') or raw != canonical(receipt):
        raise ValueError('untrusted Work receipt')
    if ctx.build is None or receipt['head_sha'] != ctx.build['commit_sha']:
        raise ValueError('stale Work receipt for another commit')
    fixed = _fixed_inputs(ctx)
    artifacts = {k: read_file(safe_path(folder, 'evidence/'+k)) for k in (*native.ARTIFACTS, *fixed)}
    if any(artifacts[k] != v for k, v in fixed.items()):
        raise ValueError('stale Work inputs')
    screen, manifest = _project(ctx, artifacts)
    if (read_file(safe_path(folder, 'evidence/ReviewManifest.json')) != canonical(manifest)
            or raw != canonical(_receipt(anchor, screen, manifest)) or screen['result'] != 'Pass'):
        raise ValueError('failed or changed Work measurement or Freeze')
    return screen, manifest


def run(args):
    """Local status, single committed design, or external comparison on the current PR test merge."""
    from .ci import gate_ci
    from .observe import observe
    refs = (args.base, args.head, args.merge, args.pr)
    compare = any(x is not None for x in refs)
    if (sum((args.status, args.output is not None, args.receipt is not None)) != 1
            or (args.previous is not None and not args.status)
            or (args.receipt is None) != (args.receipt_sha256 is None)
            or (compare and (None in refs or args.receipt is None))):
        raise ValueError('choose status, new output, or pinned receipt with optional complete Work PR refs')
    root = args.root.resolve(strict=True)
    engine, ci = args.engine_sha, args.ci_sha
    release.verify_local(root, args.engine_root, engine, ci)
    with personal.locked(root, args.repo_id) as (folder, owner):
        live = Source.current(root)
        files = live.read_head()
        ctx = inputs(root, live.head, files, engine, ci)
        anchor = active(folder, owner, engine, ci, ctx)

    # Computation is provisional. A human must be able to revoke during a long run.
    result = {'domain': 'undine', 'approval_mode': MODES[owner['schema']],
              'status': 'work_released', 'node': work.WORK, 'commit_sha': live.head,
              'freeze_sha256': digest(anchor), 'work_released': True, 'watchlist': anchor['watchlist'],
              'can_promote': False, 'can_checkpoint': False, 'can_merge': False, 'can_tapeout': False}
    if ctx.build is not None:
        result.update(dependencies=work.dependencies(ctx.nodes, ctx.build), source_audit=ctx.source,
                      source_sha256=digest(ctx.source))
    if args.previous is not None:
        if ctx.build is None:
            raise ValueError('a previous design requires a current design')
        prior = Revision.at(root, commit_sha(args.previous))
        git(root, 'merge-base', '--is-ancestor', prior.head, live.head)
        old = inputs(root, prior.head, prior.read_head(), engine, ci)
        if old.merged != ctx.merged or old.build is None:
            raise ValueError('expected a previous design under the same Freeze')
        result['invalidated'] = work.invalidated(work.dependencies(old.nodes, old.build), result['dependencies'])
    receipt = None
    pending = None
    if args.output is not None:
        if ctx.build is None:
            raise ValueError('no committed DAC design to measure')
        native.create_output(root, args.output)
        screen, manifest, pending = _measure(root, ctx, args.output)
        result.update(status='measured', screen=screen)
        if screen['result'] == 'Pass':
            receipt = _receipt(anchor, screen, manifest)
            result.update(receipt_sha256=digest(receipt))
    elif args.receipt is not None:
        candidate = ctx
        if compare:
            if live.head != commit_sha(args.merge) or commit_parents(root, live.head) != [args.base, args.head]:
                raise ValueError('expected the Work PR test merge')
            candidate = inputs(root, args.head, Revision.at(root, args.head).read_head(), engine, ci)
        screen, manifest = _read_receipt(root, args.receipt, args.receipt_sha256, candidate, anchor)
        result.update(status='receipt_matched', screen=screen, receipt_sha256=args.receipt_sha256)
        if compare:
            gate = gate_ci(root, args.base, args.head, args.merge, mode='undine', engine_sha=engine)
            if (gate['schema'] != work.GATE or gate['screen_sha256'] != digest(screen)
                    or gate['source_sha256'] != digest(ctx.source)):
                raise ValueError('different independent Work measurement')
            subject = observe(root, gate, repo=owner['repo'], repo_id=args.repo_id, number=args.pr,
                              engine_sha=engine, ci_sha=ci)
            if subject['execution_manifest_sha256'] == digest(manifest):
                raise ValueError('CI must use its own Work measurement')
            result.update(status='external_matched', subject=subject, subject_sha256=digest(subject))

    with personal.locked(root, args.repo_id) as (end_folder, end_owner):
        if end_folder != folder or end_owner != owner:
            raise ValueError('changed Personal registration during Work')
        release.verify_local(root, args.engine_root, engine, ci)
        if live.read_head() != files or active(folder, owner, engine, ci, ctx) != anchor:
            raise ValueError('changed Work or Personal Freeze')
        if pending is not None:
            publish(args.output/'evidence', pending)
        if receipt:
            personal.store(args.output/'MeasurementReceipt.json', receipt)
        return result
