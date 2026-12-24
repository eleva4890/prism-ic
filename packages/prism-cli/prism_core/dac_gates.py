"""Pull the three Stage 0 L3 nodes from a single verified HG2 snapshot. No pass storage."""
from . import assurance, gates
from .budget import CHECK
from .canonical import canonical, digest, fields, hex_digest
from .dac import validate_envelope
from .dac_release import RISK_CHECKS as RISK_CHECKS
from .dac_source import CHECKS as SOURCE_CHECKS
from .dac_work import DESIGN, WORK, pvt_cases
from .dag import G1, compile_dag
from .l1 import DAC, validate_allocation

INTEGRATION = 'I_dac'
CHAIN = (WORK, CHECK, INTEGRATION)
LAYOUT = ('DRC', 'LVS', 'PEX', 'antenna', 'density')
WORK_CHECKS = (*SOURCE_CHECKS, 'netlist', 'device_stress', 'power_and_load',
               'independent_lvs', 'review', *LAYOUT)


def validate(build, epoch):
    """Only the complete, frozen single-Work DAC graph has a measurement mapping here."""
    expected = {'contracts', 'budget', 'floorplan', 'dag', 'tile_benches'}
    if 'risk_limits' in build:
        expected.add('risk_limits')
    fields(build, expected, 'frozen DAC')
    spec, plan, floor = build['contracts'], build['budget'], build['floorplan']
    validate_allocation(DAC, plan, floor, epoch)
    validate_envelope(spec, plan, floor)
    cases = pvt_cases(spec)[1]
    benches = build['tile_benches']
    if not isinstance(benches, list) or len(benches) != len(cases):
        raise ValueError('incomplete frozen DAC bench inventory')
    seen = set()
    for bench, case in zip(benches, cases, strict=True):
        fields(bench, {'case', 'tb_sha256'}, 'frozen DAC bench')
        key = hex_digest(bench['tb_sha256'], 'frozen DAC bench')
        if canonical(bench['case']) != canonical(case) or key in seen:
            raise ValueError('mixed or duplicate frozen DAC bench')
        seen.add(key)
    if 'risk_limits' in build:
        assurance.validate_limits(build['risk_limits'], RISK_CHECKS, seen)
    graph = {n.id: n for n in compile_dag(build['dag'])}
    # The graph supplies the execution order. Refuse a DAG that omits a required input or lock.
    fields(graph, {'C_if', 'C_budget', 'C_floorplan', G1, *CHAIN}, 'DAC nodes')
    contracts = {'C_if': ('spec',), 'C_floorplan': ('regions',), 'C_budget': (WORK, 'total')}
    for key, ports in contracts.items():
        n = graph[key]
        if n.kind != 'Contract' or n.ports != ports or n.binds or n.unlocks:
            raise ValueError('unexpected DAC contract port')
    g, w, a, i = (graph[k] for k in (G1, *CHAIN))
    common = {('C_if', 'spec'), ('C_floorplan', 'regions')}
    if (g.kind != 'Integration' or g.ports != ('status',) or g.unlocks
            or set(g.binds) != common | {('C_budget', 'total')}
            or w.level != 'L3' or w.write_scope != (DESIGN,) or w.ports != ('budget', 'voltage')
            or set(w.binds) != common | {('C_budget', WORK)} or w.unlocks != ((G1, 'Frozen'),)
            or a.kind != 'Check' or a.ports or a.unlocks or set(a.binds) != {('C_budget', 'total'), (WORK, 'budget')}
            or i.kind != 'Integration' or i.ports != ('status',) or i.binds != ((WORK, 'voltage'),)
            or i.unlocks != ((CHECK, 'Pass'),)):
        raise ValueError('unprotected or incomplete DAC gate dependencies')


def pull(build, result, live, blockers):
    """Map the verified DAC projection to the common final-gate evaluator."""
    measured = result['integration']
    required = {WORK: (WORK, *WORK_CHECKS), CHECK: (CHECK,), INTEGRATION: (INTEGRATION,)}
    checks: dict[str, dict] = {key: {} for key in CHAIN}
    for label in WORK_CHECKS:
        if label in result['receipts']:
            checks[WORK][label] = result['receipts'][label]['result'] == 'Pass'
    plan = build['budget']
    contracts = {'C_if': {'spec': build['contracts']}, 'C_floorplan': {'regions': build['floorplan']},
                 'C_budget': {WORK: plan['allocations'][WORK], 'total': plan['total']}}
    outputs: dict[str, dict] = {key: {} for key in CHAIN}
    if measured is not None:
        for key in CHAIN:
            checks[key][key] = key not in result['failed']
        outputs[WORK] = {'budget': {'areas': measured['budget']['area_um2'], 'worst': measured['budget']['worst']},
                         'voltage': [{k: row[k] for k in ('case', 'min_step_uv', 'max_error_uv',
                                                          'max_drift_uv', 'carry_7_to_8_uv')}
                                     for row in measured['pvt']['cases']]}
        outputs[INTEGRATION] = {'status': 'Measured'}
    # Shipment expiry alone does not invalidate unchanged physical measurements.
    reasons = [k for k in blockers if k != 'shuttle_unavailable']
    missing = 'ci_missing' in reasons or 'reference_only' in reasons
    return gates.pull(build['dag'], terminal=INTEGRATION, contracts=contracts, required=required,
                      checks=checks, outputs=outputs, domain='dac',
                      snapshot=digest({'projection': digest(result), 'ci': live['ci']}),
                      stale=() if missing else reasons, unverified=reasons if missing else ())
