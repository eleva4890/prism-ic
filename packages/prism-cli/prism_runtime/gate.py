"""Local composition of a pinned mock worktree, the adapter, and pure gate policy."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from adapters import mock
from prism_core.atomic import assess, validate_build
from prism_core.budget import CHECK, contract_ports, eco_event, local_blockers
from prism_core.canonical import canonical, digest, fields
from prism_core.dag import G1, compile_dag, name
from prism_core.floorplan import validate_floorplan
from prism_core.merkle import atomic_pass, audit_budget, budget_after_gate, evaluate_nodes, validated_passes
from .documents import file_hashes, parse_dag, parse_json, parse_quantities, publish
from .git_snapshot import Revision, Source, git, require_external
from .authority import require_declarations
from .scaffold import check_snapshot

DAG = 'governance/dag.yaml'
PLAN = 'governance/budget.yaml'
FLOORPLAN = 'governance/floorplan.yaml'
HISTORY = 'governance/passes.json'
TB = 'workspace/testbenches/step.json'


def _json(files, key):
    if key not in files:
        raise ValueError(f'missing mock input: {key}')
    return parse_json(files[key])


def project(nodes, files, head):
    env = mock.environment(_json(files, 'workspace/undine.lock'), _json(files, TB))
    inputs = _json(files, 'governance/inputs.json')
    fields(inputs, {'epoch', 'ports'}, 'mock inputs')
    declarations = {n.id for n in nodes if n.kind != 'Work'} - {'C_budget', CHECK}
    fields(inputs['ports'], declarations, 'declared non-budget outputs')
    if not any(n.id == 'C_if' and n.kind == 'Contract' and n.ports == ('spec',) for n in nodes):
        raise ValueError('missing Mock interface contract')
    if PLAN not in files or FLOORPLAN not in files:
        raise ValueError('missing budget or floorplan declaration')
    plan = parse_quantities(files[PLAN])
    inputs['ports']['C_budget'] = contract_ports(plan, nodes, inputs['epoch'])
    floorplan = parse_quantities(files[FLOORPLAN])
    validate_floorplan(floorplan, plan['allocations'])
    current = {'schema': 'prism.snapshot/v1', 'domain': 'mock', 'epoch': inputs['epoch'],
               'commit_sha': head, 'undine_lock_hash': env['undine_lock_hash'],
               'recipe_sha256': env['recipe_sha256'], 'nodes': {}}
    works = {n.id for n in nodes if n.kind == 'Work'}
    for node in nodes:
        if node.kind == 'Work':
            required = {('C_if', 'spec'), ('C_budget', node.id)}
            if (not required <= set(node.binds) or any(src not in works or port != 'budget'
                                                       for src, port in set(node.binds) - required)):
                raise ValueError(f'unsupported Mock Work binding: {node.id}')
            if (node.write_scope != (f'workspace/cells/{node.id}/design.json',)
                    or node.ports != ('budget',) or node.write_scope[0] not in files):
                raise ValueError(f'expected scoped, budget-exporting mock Work: {node.id}')
            design = sha256(files[node.write_scope[0]]).hexdigest()
            ports = {'budget': None}  # Never manufacture a measurement for an unexecuted lane.
        elif node.id == CHECK:
            design, ports = digest(plan), {}
        else:
            ports = inputs['ports'][node.id]
            subject = {'node': node.id, 'declaration': ports}
            if node.id == 'C_budget':
                # Bind the pair ledger to the contract, not to unrelated Work or G1 ports.
                subject['eco_history'] = plan['eco_history']
            if node.id == G1:
                subject['floorplan'] = floorplan
                subject['knowledge'] = {k: sha256(raw).hexdigest() for k, raw in files.items()
                                        if k.startswith('governance/knowledge/')}
            design = digest(subject)
        current['nodes'][node.id] = {'design_sha256': design, 'ports': ports}
    return current, env, plan


def load_project(nodes, files, head):
    check_snapshot(files, mode='mock')
    current, env, plan = project(nodes, files, head)
    history = _json(files, HISTORY)
    # Only previously checked Work measurements may supply sibling projections.
    for node_id, prior in validated_passes(history, current, nodes).items():
        if prior['schema'] == 'prism.work-pass/v1':
            if prior['build']['views']['tb'] != TB:
                raise ValueError('unknown testbench in Work receipt')
            current['nodes'][node_id]['ports'] = {'budget': prior['budget']}
    return current, env, history, plan


def gate_check(root: Path, base: str, key: str, *, fast=False, output=None):
    source = Source.open(root, base)
    if output is not None:
        require_external(source.root, output)
    report, artifacts, _ = verify_work(source, key, fast=fast, waveform=output is not None)
    if output is not None:
        publish(output, artifacts)
    return report


def prepare_build(nodes, target, files, current, history, base, *, fast=False):
    """Derive the BuildSpec and eligibility from the inputs at the measurement revision."""
    key = target.id
    state = evaluate_nodes(nodes, current, history)['nodes'][key]
    if state['next'] == 'wait' or state['frozen']:
        raise ValueError(f'{key} blocked: unlock={state["locked_by"]} bind={state["waiting_on"]}')
    build = {k: current[k] for k in ('epoch', 'domain', 'commit_sha', 'recipe_sha256', 'undine_lock_hash')}
    build.update(schema='prism.build/v1', run='fast' if fast else 'full', node=key, level=target.level,
                 base_sha=base, design_sha256=current['nodes'][key]['design_sha256'],
                 views={'dut': target.write_scope[0], 'tb': TB}, corners=['tt'] if fast else _json(files, TB)['corners'],
                 recorded_inputs=state['inputs'], contracts={f'{src}.{port}': current['nodes'][src]['ports'][port]
                                                           for src, port in target.binds})
    validate_build(build)
    return build, state


def replay_history(root, head, history, *, render=()):
    """Check recorded Work jobs against their own Git inputs, including stale jobs. No receipt is a signature."""
    visuals = {}
    for key, receipt in history['records'].items():
        entry = receipt['evidence']
        if entry['schema'] != 'prism.work-pass/v1':
            continue
        claimed = entry['build']
        base, revision = claimed['base_sha'], claimed['commit_sha']
        git(root, 'merge-base', '--is-ancestor', revision, head)
        measurement = Revision.at(root, revision, base=base)
        dut = claimed['views']['dut']
        files = measurement.capture((dut,), fast=False)
        if DAG not in files:
            raise ValueError('missing measurement DAG')
        nodes = compile_dag(parse_dag(files[DAG]))
        target = next((n for n in nodes if n.id == key and n.kind == 'Work'), None)
        if not target or target.write_scope != (dut,):
            raise ValueError('incompatible measurement DAG')
        current, _, prior, _ = load_project(nodes, files, revision)
        build, _ = prepare_build(nodes, target, files, current, prior, base)
        # Only the allocation receipt can change under Level 1. A real measurement
        # on a self-frozen side branch is not evidence for the reviewed G1.
        for declaration in (G1, 'C_if'):
            if prior['records'].get(declaration) != history['records'].get(declaration):
                raise ValueError('measurement outside reviewed HG1 declarations')
        if digest(build) != digest(claimed):
            raise ValueError('BuildSpec differs from measurement revision')
        measured, _, html = mock.run(build, parse_json(files[dut]), waveform=key in render)
        if digest(measured) != digest(entry['measurement']):
            raise ValueError('measurement differs from independent Mock replay')
        if html is not None:
            visuals[f'{key}.html'] = html.decode('utf-8')
    return visuals


def verify_work(source, key, *, fast=False, trace=None, exhausted=False, final_attempt=False,
                waveform=True, check_history=True):
    """Only projections within an already verified search or ECO may skip redundant history checks."""
    name(key)
    dag = parse_dag(source.original_file(DAG))
    nodes = compile_dag(dag)
    target = next((n for n in nodes if n.id == key), None)
    if not target or target.kind != 'Work' or target.level != 'L3' or not target.write_scope:
        raise ValueError('expected a scoped L3 Work node in the base DAG')
    files = source.capture(target.write_scope, fast=fast)
    current, env, history, plan = load_project(nodes, files, source.head)
    if check_history:
        require_declarations(source.root, source.base, files, history)
        # A budget projection is pinned to the original full job (including the exact Git history).
        # It does not issue a new job or replace the independent replay required on a fresh gate.
        if trace is None:
            replay_history(source.root, source.base, history)
    build, state = prepare_build(nodes, target, files, current, history, source.base, fast=fast)
    if trace is None:
        record, raw, html = mock.run(deepcopy(build), _json(files, build['views']['dut']), waveform=waveform)
    else:
        record, raw, html = mock.project_trace(deepcopy(build), trace, waveform=waveform)
    decision = assess(build, record)
    if sha256(raw).hexdigest() != record['raw_sha256']:
        raise ValueError('raw measurement digest mismatch')
    if source.capture(target.write_scope, fast=fast) != files:
        raise ValueError('source changed during verification')

    success = not decision['failures']
    report = {'schema': 'prism.gate-result/v1', 'domain': 'mock', 'run': build['run'], 'node': key,
              'commit_sha': source.head, 'base_sha': source.base, 'undine_lock_hash': build['undine_lock_hash'],
              'status_before': state['status'], 'reasons_before': state['reasons'],
              'result': 'Pass' if success else 'Fail', 'can_promote': False, 'corners': build['corners'],
              'evidence_sha256': digest(record), 'receipt_sha256': None, **decision}
    artifacts = {'BuildSpec.json': canonical(build), 'EnvDigest.json': canonical(env),
                 'EvidenceRecord.json': canonical(record), 'trace.json': raw}
    if html is not None:
        artifacts['waveform.html'] = html
    audit = None
    budget_only = not success and all(code.startswith('budget:') for code in decision['failures'])
    if exhausted or (final_attempt and not fast and budget_only):
        audit = audit_budget(dag, current, history, plan, exhausted=(build, record))
    elif success and not fast:
        receipt = atomic_pass(build, record)
        history['records'][key] = receipt
        current['nodes'][key]['ports'] = {'budget': decision['budget']}
        audit, history = budget_after_gate(dag, current, history, plan)
        if audit['blocks'][key]['receipt_sha256'] != receipt['evidence_sha256']:
            raise ValueError('receipt failed Merkle replay')
        report['receipt_sha256'] = receipt['evidence_sha256']
        report['budget_audit'] = {'check': audit['check'], 'flags': audit['flags'], 'sha256': digest(audit)}
        report['local_blockers'] = local_blockers(nodes, key, audit)
        if audit['flags']:
            report['eco_event'] = eco_event(audit)
        artifacts['BudgetAudit.json'] = canonical(audit)
        artifacts['snapshot.json'] = canonical(current)
    artifacts['GateResult.json'] = canonical(report)
    receipt_files = {'passes.json': canonical(history)} if report['receipt_sha256'] else {}
    if waveform:
        manifest = {'schema': 'prism.review/v1', 'domain': 'mock', 'run': build['run'], 'node': key,
                    'views': build['views'], 'probes': ['samples_mv'], 'waveform': 'waveform.html',
                    'sha256': file_hashes(artifacts | receipt_files)}
        artifacts['ReviewManifest.json'] = canonical(manifest)
    artifacts.update(receipt_files)
    return report, artifacts, audit
