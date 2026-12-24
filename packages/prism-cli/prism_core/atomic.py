"""Pure policy for one Work node. No adapter, repository, or I/O dependencies."""
from .canonical import commit_sha, digest, fields, hex_digest, port_digest
from .dag import name

SUM_METRICS = ('area_um2', 'i_tx_ua', 'power_uw')
BUDGET = (*SUM_METRICS, 'noise_uv')
CORNERS = ['tt', 'ss', 'ff']
# Policy for the supported step profile, not operator declarations supplied by a DUT.
LIMITS = {'final_mv': ('min_final_mv', 1), 'pex_permille': ('max_pex_permille', -1)}


def _integer(value, key, minimum=0):
    if type(value) is not int or not minimum <= value < 2**53:
        raise ValueError(f'invalid integer: {key}')


def interface_limits(spec):
    fields(spec, {key for key, _ in LIMITS.values()}, 'interface limits')
    for metric, value in spec.items():
        _integer(value, metric, 1)
    return spec


def validate_build(build):
    fields(build, {'schema', 'domain', 'run', 'node', 'level', 'epoch', 'commit_sha', 'base_sha',
                   'undine_lock_hash', 'recipe_sha256', 'design_sha256', 'views', 'corners',
                   'recorded_inputs', 'contracts'}, 'BuildSpec')
    if (build['schema'] != 'prism.build/v1' or build['domain'] != 'mock'
            or build['run'] not in ('fast', 'full') or build['level'] != 'L3'):
        raise ValueError('only L3 mock builds are supported')
    key = name(build['node'])
    _integer(build['epoch'], 'epoch', 1)
    for field in ('commit_sha', 'base_sha'):
        commit_sha(build[field])
    for field in ('undine_lock_hash', 'recipe_sha256', 'design_sha256'):
        hex_digest(build[field], field)
    fields(build['views'], {'dut', 'tb'}, 'views')
    for kind, prefix in (('dut', f'workspace/cells/{key}/'), ('tb', 'workspace/testbenches/')):
        path = build['views'][kind]
        if (not isinstance(path, str) or not path.startswith(prefix) or '\\' in path
                or any(part in ('', '.', '..') for part in path.split('/'))):
            raise ValueError('invalid view mapping')
    if build['corners'] != (CORNERS if build['run'] == 'full' else ['tt']):
        raise ValueError('incorrect corner coverage')
    contracts = build['contracts']
    own = f'C_budget.{key}'
    if not isinstance(contracts, dict) or not {'C_if.spec', own} <= contracts.keys():
        raise ValueError('missing contract ports')
    interface_limits(contracts['C_if.spec'])
    expected = {}
    for ref, values in contracts.items():
        producer, port = ref.split('.')
        if ref != 'C_if.spec':
            if ref != own and (port != 'budget' or name(producer) in (key, 'C_if', 'C_budget')):
                raise ValueError('unsupported upstream port')
            fields(values, BUDGET, 'budget limits')
            for metric, value in values.items():
                _integer(value, metric, 1)
        expected[ref] = port_digest(producer, port, values)
    if build['recorded_inputs'] != expected:
        raise ValueError('BuildSpec does not match bound contract digests')


def _constraints(measurement, spec, allocation):
    """Single source of names, limits and directions for acceptance, audit and ranking."""
    for corner, values in measurement['corners'].items():
        for metric, (constraint, direction) in LIMITS.items():
            limit = spec[constraint]
            yield corner, metric, direction * (values[metric] - limit), limit
    for metric in BUDGET:
        limit = allocation[metric]
        yield 'budget', metric, limit - measurement['budget'][metric], limit


def _ppm(margin, limit):
    _integer(limit, 'margin limit', 1)
    value = margin * 1_000_000 // limit
    _integer(abs(value), 'absolute margin_ppm')
    return value


def margins_for(key, measurement, spec, allocation):
    return [{'constraint': f'{key}.{metric}' if group == 'budget' else f'{key}.{group}.{metric}',
             'margin': margin, 'limit': limit, 'margin_ppm': _ppm(margin, limit)}
            for group, metric, margin, limit in _constraints(measurement, spec, allocation)]


def assess(build, record):
    """Require complete, same-snapshot measurements. Never accept adapter-reported Pass."""
    validate_build(build)
    fields(record, {'schema', 'domain', 'run', 'node', 'commit_sha', 'undine_lock_hash', 'build_sha256',
                    'raw_sha256', 'netlist_match', 'drc_errors', 'area_um2', 'corners'}, 'EvidenceRecord')
    if (record['schema'] != 'prism.evidence/v1' or record['build_sha256'] != digest(build)
            or any(record[k] != build[k] for k in ('domain', 'run', 'node', 'commit_sha', 'undine_lock_hash'))):
        raise ValueError('EvidenceRecord does not match BuildSpec snapshot')
    hex_digest(record['raw_sha256'], 'raw SHA-256')
    _integer(record['area_um2'], 'area_um2', 1)
    _integer(record['drc_errors'], 'drc_errors')
    if type(record['netlist_match']) is not bool:
        raise ValueError('expected boolean netlist_match')
    samples = record['corners']
    fields(samples, build['corners'], 'measured corners')
    limits = build['contracts']['C_if.spec']
    failures = []
    if not record['netlist_match']:
        failures.append('netlist_mismatch')
    if record['drc_errors']:
        failures.append('drc')
    for corner in build['corners']:
        values = samples[corner]
        fields(values, {*LIMITS, *BUDGET[1:]}, 'corner metrics')
        for metric, value in values.items():
            _integer(value, metric, 1 if metric in BUDGET else 0)
    budget = {'area_um2': record['area_um2']}
    for metric in BUDGET[1:]:
        budget[metric] = max(values[metric] for values in samples.values())
    allocation = build['contracts'][f'C_budget.{build["node"]}']
    constraints = _constraints({**record, 'budget': budget}, limits, allocation)
    failures.extend(f'{group}:{metric}' for group, metric, margin, _ in constraints if margin < 0)
    return {'budget': budget, 'failures': failures}
