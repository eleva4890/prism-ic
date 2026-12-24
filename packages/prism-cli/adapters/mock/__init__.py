"""Deterministic, synthetic EDA. No model of an actual device or process."""
from hashlib import sha256
import json

from prism_core.canonical import canonical, digest, fields
from .waveform import render

LOCK = {'mode': 'mock', 'engine': 'prism-toy-step', 'version': 3}
TOPOLOGIES = {'direct': 'one driver: devices = fingers',
              'buffered': 'two stages: devices = fingers + ceil(fingers / 4)',
              'split': 'two half loads: devices = 2 * fingers, plus 50 um2 routing overhead'}
SIZING = {'i_tx_ua': 'tt: 3 * devices; ff: ceil(3.6 * devices)',
          'power_uw': 'ceil(1.2 * i_tx_ua)', 'noise_uv': 'ss: ceil(600 / devices)',
          'area_um2': '250 + devices * (10 + floor(spacing_nm / 10)) + 2 * load_ff + routing overhead',
          'pex_permille': 'ss: ceil(125 * branch_load_ff / spacing_nm); split uses ceil(load_ff / 2) per bank'}
TB = {'suite': 'step', 'corners': ['tt', 'ss', 'ff'], 'supply_mv': 1200, 'samples': 6}
PARAMETERS = {'fingers': [1, 1000], 'spacing_nm': [80, 1000]}
FAST_LIMIT = ('i_tx_ua', 6000)


def design(fingers, load=40, spacing=100, topology='direct'):
    params = {'topology_class': topology, 'fingers': fingers, 'load_ff': load}
    return {'candidate': params, 'schematic': dict(params), 'spacing_nm': spacing}


def materialize(original, proposal):
    return design(proposal['fingers'], original['schematic']['load_ff'], proposal['spacing_nm'], proposal['topology_class'])


def environment(lock, tb):
    if canonical(lock) != canonical(LOCK) or canonical(tb) != canonical(TB):
        raise ValueError('unsupported mock environment or testbench; no automatic fallback')
    return {'schema': 'prism.env/v1', 'domain': 'mock', 'undine_lock_hash': digest(lock),
            'recipe_sha256': digest({'testbench': tb, 'model': 'step/v3', 'policy': 'work/v2'})}


def validate_design(design):
    fields(design, {'candidate', 'schematic', 'spacing_nm'}, 'mock design')
    minimum, maximum = PARAMETERS['fingers']
    for view in ('candidate', 'schematic'):
        fields(design[view], {'topology_class', 'fingers', 'load_ff'}, view)
        if not isinstance(design[view]['topology_class'], str) or design[view]['topology_class'] not in TOPOLOGIES:
            raise ValueError('unsupported Mock topology')
        fingers, load = design[view]['fingers'], design[view]['load_ff']
        if type(fingers) is not int or not minimum <= fingers <= maximum or type(load) is not int or not 1 <= load <= 1000:
            raise ValueError('expected integer sizing in [1, 1000]')
    spacing = design['spacing_nm']
    if type(spacing) is not int or not 1 <= spacing <= PARAMETERS['spacing_nm'][1]:
        raise ValueError('expected integer spacing_nm in [1, 1000]')


def _simulate(design, corners):
    validate_design(design)
    spacing = design['spacing_nm']
    fingers = design['schematic']['fingers']
    load = design['schematic']['load_ff']
    topology = design['schematic']['topology_class']
    buffer = (fingers + 3) // 4 if topology == 'buffered' else 0
    banks = 2 if topology == 'split' else 1
    devices = banks * fingers + buffer
    area = 250 + devices * (10 + spacing // 10) + load * 2 + 50 * (banks - 1)
    raw = {'netlist_match': design['candidate'] == design['schematic'], 'drc_errors': int(spacing < PARAMETERS['spacing_nm'][0]),
           'area_um2': area, 'corners': {}}
    for corner in corners:
        speed, current, wire = {'tt': (100, 100, 100), 'ss': (85, 90, 125), 'ff': (110, 120, 85)}[corner]
        drive = speed * fingers
        i_tx = (devices * 3 * current + 99) // 100
        branch_load = (load + banks - 1) // banks
        pex = (branch_load * wire + spacing - 1) // spacing
        voltage = 1000 * drive // (drive + branch_load * 4)
        steps = (0, 45, 72, 90, 97, 100)
        if buffer:
            # Two cascaded stages; the first drives a small gate, not the external load.
            internal = 1000 * drive // (drive + buffer * 6)
            voltage = internal * (speed * buffer) // (speed * buffer + load)
            steps = (0, 22, 61, 85, 96, 100)
        final = voltage * max(0, 1000 - pex) // 1000
        noise = (480 * wire + 100 * devices - 1) // (100 * devices)
        raw['corners'][corner] = {'samples_mv': [final * step // 100 for step in steps],
                                  'i_tx_ua': i_tx, 'noise_uv': noise, 'pex_permille': pex}
    return raw


def skeleton(designs, threshold_mv):
    """L1 step → sampled enable → qualified output. No full Work measurement or receipt."""
    fields(designs, {'W_frontend', 'W_qualifier'}, 'mock L1 cells')
    cells = {key: _simulate(design, ['tt']) for key, design in designs.items()}
    drive = cells['W_frontend']['corners']['tt']['samples_mv']
    response = cells['W_qualifier']['corners']['tt']['samples_mv']
    enabled = [int(v >= threshold_mv) for v in drive]
    output = [value * enable for value, enable in zip(response, enabled, strict=True)]
    return {'level': 'L1', 'corner': 'tt', 'frontend_mv': drive, 'enable': enabled, 'output_mv': output,
            'netlist_match': all(cell['netlist_match'] for cell in cells.values())}


def run(build, design, *, waveform=True):
    """Both projections consume the one generated trace, never a separate UI rerun."""
    return project_trace(build, canonical(_simulate(design, build['corners'])), waveform=waveform)


def project_trace(build, raw, *, waveform=True):
    """Recreate both views without rerunning EDA; reject malformed saved traces."""
    data = json.loads(raw)
    if canonical(data) != raw:
        raise ValueError('non-canonical raw trace')
    fields(data, {'netlist_match', 'drc_errors', 'area_um2', 'corners'}, 'trace')
    fields(data['corners'], build['corners'], 'trace corners')
    traces = data.pop('corners')
    metrics = {}
    for corner, sample in traces.items():
        fields(sample, {'i_tx_ua', 'pex_permille', 'noise_uv', 'samples_mv'}, 'trace sample')
        values = sample['samples_mv']
        if (not isinstance(values, list) or len(values) != TB['samples']
                or any(type(v) is not int for v in [*values, sample['i_tx_ua'], sample['noise_uv'], sample['pex_permille']])):
            raise ValueError('invalid raw trace values')
        current = sample['i_tx_ua']
        metrics[corner] = {'i_tx_ua': current, 'power_uw': (current * TB['supply_mv'] + 999) // 1000,
                           'noise_uv': sample['noise_uv'], 'pex_permille': sample['pex_permille'],
                           'final_mv': sample['samples_mv'][-1]}
    record = {k: build[k] for k in ('domain', 'run', 'node', 'commit_sha', 'undine_lock_hash')}
    record.update(data, schema='prism.evidence/v1', build_sha256=digest(build),
                  raw_sha256=sha256(raw).hexdigest(), corners=metrics)
    return record, raw, render(build, record, traces) if waveform else None
