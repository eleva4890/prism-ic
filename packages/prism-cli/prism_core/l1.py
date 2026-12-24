"""Closed Phase 0 contracts. L1 allocations and bench measurements are never Work receipts."""
from .budget import combine
from .canonical import commit_sha, digest, fields, hex_digest
from .dag import G1
from .floorplan import validate_floorplan
from .plan import validate_plan

DAC = 'dac4-tran/v1'
SENSOR = 'sensor-dc/v1'
# Recipe -> contract, Work set, additive quantities (unit in key), required measurements.
PROFILES = {
    DAC: ('dac4', {'W_dac'}, {'area_um2', 'static_na', 'static_nw'},
          {'samples', 'meas_uv', 'path_abs_peak_na', 'supply_abs_peak_na'}),
    SENSOR: ('sensor', {'W_analog', 'W_digital'}, {'area_um2', 'idd_ua', 'power_nw_at_1320mv'},
             {'dc', 'meas_uv', 'behavioral', 'rtl', 'anomalies', 'bench_budget'}),
}
_SHARED = {'domain', 'level', 'recipe', 'epoch', 'commit_sha', 'engine_sha', 'ci_sha', 'undine_lock_hash',
           'views', 'corners', 'contracts', 'budget', 'floorplan'}
_RECORD = {'schema', 'domain', 'level', 'recipe', 'run_id', 'commit_sha', 'build_sha256', 'env_sha256',
           'netlist_match', 'raw_sha256', 'chip_budget', 'can_promote'}


def validate_tags(document, kind):
    recipe = document.get('recipe')
    if (document.get('schema') != f'prism.l1-{kind}/v1' or document.get('domain') != 'undine'
            or document.get('level') != 'L1' or not isinstance(recipe, str) or recipe not in PROFILES):
        raise ValueError('unknown L1 domain, level, recipe or schema')
    if kind != 'evidence':
        name = PROFILES[recipe][0]
        if (not _SHARED <= document.keys() or not isinstance(document['contracts'], dict)
                or not isinstance(document['budget'], dict)
                or document['contracts'].get('schema') != f'prism.{name}/v1'
                or document['budget'].get('schema') != f'prism.{name}-budget/v1'
                or type(document['epoch']) is not int or document['epoch'] != 1):
            raise ValueError('wrong L1 contract, budget or epoch')


def build_l1(head, engine, ci, hashes, lock_hash, spec, plan, floor, nodes, *, recipe, views, corners, dev_plan=None):
    if recipe not in PROFILES:
        raise ValueError('unsupported L1 recipe')
    _, works, _, _ = PROFILES[recipe]
    build = {'schema': 'prism.l1-build/v1', 'domain': 'undine', 'node': G1, 'level': 'L1', 'epoch': 1,
             'commit_sha': commit_sha(head), 'engine_sha': commit_sha(engine), 'ci_sha': commit_sha(ci),
             'undine_lock_hash': hex_digest(lock_hash, 'lock'), 'sources': hashes, 'recipe': recipe,
             'views': views, 'corners': corners, 'contracts': spec, 'budget': plan, 'floorplan': floor}
    if dev_plan is not None:
        build['plan_sha256'] = validate_plan(dev_plan, nodes, plan, epoch=1)
    validate_tags(build, 'build')
    hex_digest(spec['source_sha256'], 'specification')
    if not {'governance/contract.json', 'governance/dag.yaml', 'governance/budget.yaml',
            'governance/floorplan.yaml', 'workspace/undine.lock'} <= hashes.keys():
        raise ValueError('missing L1 source bindings')
    for value in hashes.values():
        hex_digest(value, 'source')
    actual = {n.id: n for n in nodes if n.kind == 'Work'}
    if actual.keys() != works or any(n.level != 'L3' or n.unlocks != ((G1, 'Frozen'),)
                                    or n.write_scope != (f'workspace/cells/{key}/design.json',)
                                    for key, n in actual.items()):
        raise ValueError('unexpected or unprotected Work')
    validate_allocation(recipe, plan, floor, build['epoch'])
    return build


def validate_allocation(recipe, plan, floor, epoch):
    """Recheck the frozen allocation when consuming it, including the placement envelope."""
    _, works, axes, _ = PROFILES[recipe]
    if plan['schema'] != f'prism.{PROFILES[recipe][0]}-budget/v1':
        raise ValueError('wrong budget profile')
    total, allocations = plan['total'], plan['allocations']
    fields(allocations, works, 'allocations')
    for vector in (total, *allocations.values()):
        fields(vector, axes, 'L1 allocation vector')
    if (type(plan['epoch']) is not int or plan['epoch'] != epoch or plan['eco_history'] != []
            or plan['max_eco_per_pair'] != 2):
        raise ValueError('invalid frozen allocation')
    for axis in axes:
        quantities = [v[axis] for v in allocations.values()]
        if axis == 'area_um2':
            quantities.append(plan['reserve_um2'])
        if combine('Sum', quantities, total[axis])['over']:
            raise ValueError('initial allocation exceeds L1 envelope')
    validate_floorplan(floor, allocations)
    width, height = floor['die_um']
    if total['area_um2'] != width * height:
        raise ValueError('area differs from L1 envelope')


def validate_record(build, record, schema):
    """Bind native evidence to the exact job. Screening and L1 have separate verdicts."""
    diagnostic = schema == 'prism.dac-numerics-evidence/v1'
    metrics = PROFILES[DAC if diagnostic else build['recipe']][3]
    extra = {'windows', 'max_step_ps', 'case'} if diagnostic else set()
    fields(record, _RECORD | metrics | extra, 'native evidence')
    if (record['schema'] != schema or record['build_sha256'] != digest(build)
            or record['env_sha256'] != build['undine_lock_hash'] or record['netlist_match'] is not True
            or any(record[k] != build[k] for k in ('domain', 'level', 'recipe', 'commit_sha'))
            or not isinstance(record['run_id'], str) or not record['run_id'].strip()
            or record['can_promote'] is not False or record['chip_budget'] is not None):
        raise ValueError('unbound native measurement')
    hex_digest(record['raw_sha256'], 'native raw')


def measurement(build, record, recipe):
    validate_tags(build, 'build')
    validate_tags(record, 'evidence')
    extra = ({'independent_rss_3sigma_mc_ceil'} if recipe == SENSOR else set()) | (
        {'plan_sha256'} if 'plan_sha256' in build else set())
    fields(build, _SHARED | extra | {'schema', 'node', 'sources'}, 'L1 build')
    if build['node'] != G1 or build['recipe'] != recipe:
        raise ValueError('wrong L1 node or recipe')
    validate_record(build, record, 'prism.l1-evidence/v1')
    return {**{k: build[k] for k in _SHARED | extra}, 'schema': 'prism.l1-facts/v1', 'gate_type': 'hg1_skeleton',
            'evidence_sha256': digest(record), 'run_id': record['run_id'], 'raw_sha256': record['raw_sha256'],
            'g1_frozen': False, 'work_released': False, 'can_checkpoint': False, 'can_promote': False,
            'can_tapeout': False, 'can_transition': False,
            'official_blockers': ['external_ci_unavailable', 'human_decision_missing', 'physical_signoff_missing']}
