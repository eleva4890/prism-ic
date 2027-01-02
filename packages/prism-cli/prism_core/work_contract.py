"""Chip-agnostic Oracle measurement contracts and pure Atomic Gate evaluation."""
import re

from .analysis import text
from .canonical import canonical, digest, fields, hex_digest
from .obligations import validate_observation_window

L1_SCHEMA = 'prism.l1-measurement/v1'
WORK_SCHEMA = 'prism.work-measurement/v1'
INTEGRATION_SCHEMA = 'prism.integration-measurement/v1'

_ORACLE_PATH = re.compile(r'^verify/[A-Za-z0-9][A-Za-z0-9_./-]*\.(py|sh)$')
_WORK_ID = re.compile(r'^W_[A-Za-z0-9_]+$')
_NODE_ID = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,95}$')


def validate_oracle_path(path):
    """Require a safe relative path under verify/ with no traversal or shell metacharacters."""
    if not isinstance(path, str) or not _ORACLE_PATH.fullmatch(path) or '..' in path.split('/'):
        raise ValueError(f'invalid oracle path under verify/: {path!r}')
    return path


def _unique_strings(value, label, *, allow_empty=False):
    if not isinstance(value, list) or (not allow_empty and not value):
        raise ValueError(f'expected non-empty string list: {label}')
    seen = set()
    for item in value:
        cleaned = text(item, label)
        if cleaned != item or cleaned in seen:
            raise ValueError(f'invalid or duplicate entry in {label}')
        seen.add(cleaned)
    return seen


def _validate_toolchain_provenance(prov, label):
    """Validate optional oracle `toolchain_provenance` object so oracles can emit it natively."""
    if not isinstance(prov, dict):
        raise ValueError(f'{label}.toolchain_provenance must be an object')
    allowed = {'declaration_sha256', 'pdk_id', 'pdk_recipe', 'pdk_revision', 'pdk_root', 'tools', 'containers'}
    extra = set(prov) - allowed
    if extra:
        raise ValueError(f'{label}.toolchain_provenance has unsupported keys: {", ".join(sorted(extra))}')
    if 'declaration_sha256' in prov and prov['declaration_sha256'] is not None:
        hex_digest(prov['declaration_sha256'], f'{label}.toolchain_provenance.declaration_sha256')
    for k in ('pdk_id', 'pdk_recipe', 'pdk_revision', 'pdk_root'):
        if k in prov and prov[k] is not None:
            text(prov[k], f'{label}.toolchain_provenance.{k}')
    if 'tools' in prov and prov['tools'] is not None:
        tools = prov['tools']
        if not isinstance(tools, dict) or not all(isinstance(tk, str) for tk in tools):
            raise ValueError(f'{label}.toolchain_provenance.tools must be a string-keyed map')
        for tk, tv in tools.items():
            text(tk, f'{label}.toolchain_provenance.tools')
            if isinstance(tv, str):
                text(tv, f'{label}.toolchain_provenance.tools.{tk}')
            elif isinstance(tv, dict):
                if 'version' in tv and tv['version'] is not None:
                    text(tv['version'], f'{label}.toolchain_provenance.tools.{tk}.version')
            else:
                raise ValueError(f'{label}.toolchain_provenance.tools.{tk} must be string or object')
    canonical(prov)


def validate_l1_measurement(data):
    """Validate chip-agnostic L1 Walking Skeleton output (prism.l1-measurement/v1)."""
    allowed = {'schema', 'recipe', 'corners', 'metrics', 'blockers', 'raw_sha256', 'visuals'}
    if isinstance(data, dict) and 'toolchain_provenance' in data:
        allowed.add('toolchain_provenance')
    if isinstance(data, dict) and 'observed_controls' in data:
        allowed.add('observed_controls')
    fields(data, allowed, 'l1 measurement')
    if data['schema'] != L1_SCHEMA:
        raise ValueError('unsupported l1 measurement schema')
    text(data['recipe'], 'l1.recipe')
    _unique_strings(data['corners'], 'l1.corners')
    hex_digest(data['raw_sha256'], 'l1.raw_sha256')
    _unique_strings(data['blockers'], 'l1.blockers', allow_empty=True)
    _unique_strings(data['visuals'], 'l1.visuals', allow_empty=True)

    metrics = data['metrics']
    if not isinstance(metrics, dict) or not metrics:
        raise ValueError('l1.metrics must be a non-empty int map')
    for key, val in metrics.items():
        text(key, 'l1.metric')
        if type(val) is not int:
            raise ValueError(f'l1.metrics.{key} must be an integer')
    if 'toolchain_provenance' in data:
        _validate_toolchain_provenance(data['toolchain_provenance'], 'l1')
    return digest(data)


def _validate_bindings(bindings, label):
    if not isinstance(bindings, list):
        raise ValueError(f'{label}.check_bindings must be a list')
    for item in bindings:
        if not isinstance(item, dict):
            raise ValueError(f'{label}.check_binding must be a dict')
        req_keys = {'check', 'dut_sha256', 'planned', 'executed', 'failed'}
        if 'tb_sha256' in item:
            req_keys.add('tb_sha256')
            hex_digest(item['tb_sha256'], f'{label}.check_binding.tb_sha256')
        fields(item, req_keys, f'{label}.check_binding')
        text(item['check'], f'{label}.check_binding.check')
        hex_digest(item['dut_sha256'], f'{label}.check_binding.dut_sha256')
        for cnt_key in ('planned', 'executed', 'failed'):
            if type(item[cnt_key]) is not int or item[cnt_key] < 0:
                raise ValueError(f'{label}.check_binding.{cnt_key} must be a nonnegative int')


def binding_failures(bindings):
    """Check supplied evidence within a single measured Work or Integration scope."""
    _validate_bindings(bindings, 'measurement')
    reasons = []
    if len({item['dut_sha256'] for item in bindings}) > 1:
        reasons.append('dut_mismatch')
    for item in bindings:
        if item['failed']:
            reasons.append(f"binding_failed:{item['check']}")
        elif item['executed'] < item['planned']:
            reasons.append(f"binding_incomplete:{item['check']}")
    return reasons


def _validate_observed_windows(raw, prefix):
    if not isinstance(raw, dict):
        raise ValueError(f'{prefix}.observed_windows must be an object')
    for key, win in raw.items():
        text(key, f'{prefix}.observed_windows_key')
        try:
            validate_observation_window(win, allow_static=True)
        except ValueError as exc:
            raise ValueError(f'{prefix}.observed_windows[{key!r}]: {exc}') from exc


def validate_work_measurement(data):
    """Validate chip-agnostic Work Atomic Gate output (prism.work-measurement/v1)."""
    allowed = {'schema', 'work', 'recipe', 'corners', 'checks', 'metrics', 'budget_usage', 'artifacts'}
    for opt in ('check_bindings', 'assumptions', 'published_ports', 'toolchain_provenance', 'observed_windows'):
        if isinstance(data, dict) and opt in data:
            allowed.add(opt)
    fields(data, allowed, 'work measurement')
    if data['schema'] != WORK_SCHEMA:
        raise ValueError('unsupported work measurement schema')
    if not isinstance(data['work'], str) or not _WORK_ID.fullmatch(data['work']):
        raise ValueError('invalid work identifier in measurement')
    text(data['recipe'], 'work.recipe')
    _unique_strings(data['corners'], 'work.corners')

    checks = data['checks']
    if not isinstance(checks, dict) or not checks:
        raise ValueError('work.checks must be a non-empty Pass/Fail map')
    for key, val in checks.items():
        text(key, 'work.check')
        if val not in ('Pass', 'Fail'):
            raise ValueError(f'invalid status for work.checks.{key}')

    metrics = data['metrics']
    if not isinstance(metrics, dict):
        raise ValueError('work.metrics must be an int map')
    for key, val in metrics.items():
        text(key, 'work.metric')
        if type(val) is not int:
            raise ValueError(f'work.metrics.{key} must be an integer')

    usage = data['budget_usage']
    if not isinstance(usage, dict) or not usage:
        raise ValueError('work.budget_usage must be a non-empty nonnegative int map')
    for key, val in usage.items():
        text(key, 'work.budget_axis')
        if type(val) is not int or val < 0:
            raise ValueError(f'work.budget_usage.{key} must be a nonnegative integer')

    artifacts = data['artifacts']
    if not isinstance(artifacts, dict):
        raise ValueError('work.artifacts must be a sha256 map')
    for key, val in artifacts.items():
        text(key, 'work.artifact')
        hex_digest(val, f'work.artifacts.{key}')

    _validate_bindings(data.get('check_bindings', []), 'work')

    if 'assumptions' in data:
        assumptions = data['assumptions']
        if not isinstance(assumptions, list):
            raise ValueError('work.assumptions must be a list')
        for item in assumptions:
            fields(item, {'id', 'summary', 'verified'}, 'work.assumption')
            text(item['id'], 'work.assumption.id')
            text(item['summary'], 'work.assumption.summary')
            if type(item['verified']) is not bool:
                raise ValueError('work.assumption.verified must be bool')

    if 'published_ports' in data:
        pub = data['published_ports']
        if not isinstance(pub, dict) or not all(isinstance(k, str) for k in pub):
            raise ValueError('work.published_ports must be a string-keyed map')
        canonical(pub)

    if 'toolchain_provenance' in data:
        _validate_toolchain_provenance(data['toolchain_provenance'], 'work')

    if 'observed_windows' in data:
        _validate_observed_windows(data['observed_windows'], 'work')

    return digest(data)


def evaluate_work_gate(plan, budget, measurement):
    """Evaluate a generic Work Atomic Gate strictly from frozen plan + budget + validated measurement."""
    meas_sha = validate_work_measurement(measurement)
    work_id = measurement['work']
    if work_id not in plan['atomic_gates']:
        raise ValueError(f'undeclared work in plan: {work_id}')
    if work_id not in budget['allocations']:
        raise ValueError(f'undeclared work in budget: {work_id}')

    gate = plan['atomic_gates'][work_id]
    alloc = budget['allocations'][work_id]
    reasons = binding_failures(measurement.get('check_bindings', []))

    if measurement['recipe'] != gate['recipe']:
        reasons.append(f'recipe_mismatch:{measurement["recipe"]}')

    missing_corners = sorted(set(gate['corners']) - set(measurement['corners']))
    for corner in missing_corners:
        reasons.append(f'missing_corner:{corner}')

    for check in gate['required_checks']:
        status = measurement['checks'].get(check)
        if status != 'Pass':
            reasons.append(f'check_failed:{check}')

    margins = {}
    for axis in gate['budget_axes']:
        if axis not in measurement['budget_usage']:
            reasons.append(f'missing_budget_axis:{axis}')
            continue
        limit = alloc[axis]
        used = measurement['budget_usage'][axis]
        margins[axis] = limit - used
        if used > limit:
            reasons.append(f'budget_exceeded:{axis}')

    if gate.get('require_area_estimate') is True:
        area_val = measurement['budget_usage'].get('area_um2')
        if type(area_val) is not int or area_val <= 0:
            reasons.append('missing_area_estimate')

    return {
        'work': work_id,
        'result': 'Pass' if not reasons else 'Fail',
        'reasons': reasons,
        'margins': margins,
        'measurement_sha256': meas_sha,
    }


def validate_integration_measurement(data):
    """Validate chip-agnostic Top Integration Gate output (prism.integration-measurement/v1) (F-21)."""
    allowed = {'schema', 'node', 'recipe', 'corners', 'checks', 'metrics', 'artifacts'}
    for opt in ('check_bindings', 'assumptions', 'toolchain_provenance', 'observed_windows'):
        if isinstance(data, dict) and opt in data:
            allowed.add(opt)
    fields(data, allowed, 'integration measurement')
    if data['schema'] != INTEGRATION_SCHEMA:
        raise ValueError('unsupported integration measurement schema')
    if not isinstance(data['node'], str) or not _NODE_ID.fullmatch(data['node']):
        raise ValueError('invalid integration node identifier in measurement')
    text(data['recipe'], 'integration.recipe')
    _unique_strings(data['corners'], 'integration.corners')

    checks = data['checks']
    if not isinstance(checks, dict) or not checks:
        raise ValueError('integration.checks must be a non-empty Pass/Fail map')
    for key, val in checks.items():
        text(key, 'integration.check')
        if val not in ('Pass', 'Fail'):
            raise ValueError(f'invalid status for integration.checks.{key}')

    metrics = data['metrics']
    if not isinstance(metrics, dict):
        raise ValueError('integration.metrics must be an int map')
    for key, val in metrics.items():
        text(key, 'integration.metric')
        if type(val) is not int:
            raise ValueError(f'integration.metrics.{key} must be an integer')

    artifacts = data['artifacts']
    if not isinstance(artifacts, dict):
        raise ValueError('integration.artifacts must be a sha256 map')
    for key, val in artifacts.items():
        text(key, 'integration.artifact')
        hex_digest(val, f'integration.artifacts.{key}')

    _validate_bindings(data.get('check_bindings', []), 'integration')

    if 'assumptions' in data:
        assumptions = data['assumptions']
        if not isinstance(assumptions, list):
            raise ValueError('integration.assumptions must be a list')
        for item in assumptions:
            fields(item, {'id', 'summary', 'verified'}, 'integration.assumption')
            text(item['id'], 'integration.assumption.id')
            text(item['summary'], 'integration.assumption.summary')
            if type(item['verified']) is not bool:
                raise ValueError('integration.assumption.verified must be bool')

    if 'toolchain_provenance' in data:
        _validate_toolchain_provenance(data['toolchain_provenance'], 'integration')

    if 'observed_windows' in data:
        _validate_observed_windows(data['observed_windows'], 'integration')

    return digest(data)


def resolve_top_integration_node(plan, *, require_unambiguous=True):
    """Single source of truth for selecting the designated top Integration node from a frozen plan (RB-02)."""
    ig = plan.get('integration_gate') if isinstance(plan.get('integration_gate'), dict) else None
    integ_nodes = list((plan.get('dag') or {}).get('integration_nodes') or [])
    if ig is not None:
        explicit = str(ig.get('node') or '').strip()
        if explicit:
            return explicit
        if len(integ_nodes) == 1:
            return str(integ_nodes[0])
        if len(integ_nodes) > 1:
            if require_unambiguous:
                raise ValueError(
                    'ambiguous top integration node: multiple dag.integration_nodes declared '
                    'without explicit plan.integration_gate.node'
                )
            return None
        return 'I_top'
    if len(integ_nodes) == 1:
        return str(integ_nodes[0])
    return None


def evaluate_integration_gate(plan, measurement):
    """Evaluate an optional top-level Integration Gate strictly from frozen plan + validated measurement (F-21)."""
    meas_sha = validate_integration_measurement(measurement)
    ig = plan.get('integration_gate')
    if not isinstance(ig, dict):
        raise ValueError('plan does not declare integration_gate')
    expected_node = resolve_top_integration_node(plan, require_unambiguous=True)
    if measurement['node'] != expected_node:
        raise ValueError(f'integration oracle returned node {measurement["node"]!r}, expected {expected_node!r}')

    reasons = binding_failures(measurement.get('check_bindings', []))
    if measurement['recipe'] != ig['recipe']:
        reasons.append(f'recipe_mismatch:{measurement["recipe"]}')
    missing_corners = sorted(set(ig['corners']) - set(measurement['corners']))
    for corner in missing_corners:
        reasons.append(f'missing_corner:{corner}')
    for check in ig['required_checks']:
        status = measurement['checks'].get(check)
        if status != 'Pass':
            reasons.append(f'check_failed:{check}')

    return {
        'node': expected_node,
        'result': 'Pass' if not reasons else 'Fail',
        'reasons': reasons,
        'measurement_sha256': meas_sha,
    }
