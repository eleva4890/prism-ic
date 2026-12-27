"""Deterministic chip-level net connectivity contract validator (`governance/connectivity.yaml`, A-1 / K-13).

Pure functional core module (zero I/O, zero floats, 100% PDK/shuttle-agnostic):
Checks every declared inter-block/top net for:
- Undriven nets (`UNDRIVEN_NET`)
- Unintended multi-driver conflicts (`MULTI_DRIVER_NET`, unless `driver_kind` is `tristate` or `open_drain`)
- Bus width mismatches between net declaration and endpoints (`BUS_WIDTH_MISMATCH`)
- Unknown Work/Integration node references (`UNKNOWN_NODE`)
- Floating nets with zero receivers (`NO_RECEIVER`, unless `unconnected_ok: true` with rationale)
"""
from typing import Any

from .canonical import canonical, digest

CONNECTIVITY_SCHEMA = 'prism.connectivity/v1'
CONNECTIVITY_REPORT_SCHEMA = 'prism.connectivity-report/v1'
CONNECTIVITY_PATH = 'governance/connectivity.yaml'
VALID_DRIVER_KINDS = ('single', 'tristate', 'open_drain')
BUILTIN_ENDPOINT_NODES = frozenset({'Top', 'External'})


def _clean_id(val: Any, label: str) -> str:
    if not isinstance(val, str) or not val.strip() or len(val.strip()) > 120:
        raise ValueError(f'{label} must be a non-empty string (<= 120 chars)')
    return val.strip()


def _parse_endpoint(raw: Any, label: str, default_width: int) -> tuple[str, str, int]:
    if not isinstance(raw, dict):
        raise ValueError(f'{label} must be an object with node and pin')
    node = _clean_id(raw.get('node'), f'{label}.node')
    pin = _clean_id(raw.get('pin'), f'{label}.pin')
    width_raw = raw.get('width', default_width)
    if type(width_raw) is not int or width_raw < 1 or width_raw > 65536:
        raise ValueError(f'{label}.width must be an integer in [1, 65536]')
    return node, pin, width_raw


def validate_connectivity(
    doc: dict[str, Any],
    *,
    valid_nodes: set[str] | frozenset[str] | None = None,
    epoch: int | None = None,
) -> dict[str, Any]:
    """Validate `governance/connectivity.yaml` and return a deterministic connectivity report."""
    if not isinstance(doc, dict) or doc.get('schema') != CONNECTIVITY_SCHEMA:
        raise ValueError(f'unsupported connectivity schema (expected {CONNECTIVITY_SCHEMA!r})')
    doc_epoch = doc.get('epoch')
    if type(doc_epoch) is not int or doc_epoch < 1:
        raise ValueError('connectivity.epoch must be a positive integer')
    if epoch is not None and doc_epoch != epoch:
        raise ValueError(f'connectivity.epoch ({doc_epoch}) does not match plan epoch ({epoch})')

    nets = doc.get('nets')
    if not isinstance(nets, list) or not nets:
        raise ValueError('connectivity.nets must be a non-empty list')

    allowed_nodes = (set(valid_nodes) | set(BUILTIN_ENDPOINT_NODES)) if valid_nodes is not None else None
    seen_nets: set[str] = set()
    blockers: list[dict[str, str]] = []
    summaries: list[dict[str, Any]] = []

    def _block(code: str, net_name: str, detail: str) -> None:
        blockers.append({'code': code, 'net': net_name, 'detail': detail[:240]})

    for idx, net in enumerate(nets, 1):
        if not isinstance(net, dict):
            raise ValueError(f'connectivity.nets[{idx}] must be an object')
        net_name = _clean_id(net.get('name'), f'connectivity.nets[{idx}].name')
        if net_name in seen_nets:
            raise ValueError(f'duplicate net name in connectivity.yaml: {net_name!r}')
        seen_nets.add(net_name)

        width = net.get('width', 1)
        if type(width) is not int or width < 1 or width > 65536:
            raise ValueError(f'connectivity.nets[{net_name}].width must be an integer in [1, 65536]')

        driver_kind = str(net.get('driver_kind') or 'single')
        if driver_kind not in VALID_DRIVER_KINDS:
            raise ValueError(f'connectivity.nets[{net_name}].driver_kind must be one of {VALID_DRIVER_KINDS}')

        raw_drivers: list[Any] = []
        if 'driver' in net and net['driver'] is not None:
            raw_drivers.append(net['driver'])
        if 'drivers' in net and net['drivers'] is not None:
            if not isinstance(net['drivers'], list):
                raise ValueError(f'connectivity.nets[{net_name}].drivers must be a list')
            raw_drivers.extend(net['drivers'])

        raw_receivers = net.get('receivers')
        if raw_receivers is None:
            raw_receivers = []
        elif not isinstance(raw_receivers, list):
            raise ValueError(f'connectivity.nets[{net_name}].receivers must be a list')

        drivers: list[tuple[str, str, int]] = []
        for d_idx, rd in enumerate(raw_drivers, 1):
            node, pin, ep_w = _parse_endpoint(rd, f'nets[{net_name}].driver[{d_idx}]', width)
            drivers.append((node, pin, ep_w))
            if allowed_nodes is not None and node not in allowed_nodes:
                _block('UNKNOWN_NODE', net_name, f'driver {node}.{pin} references unknown DAG node {node!r}')
            if ep_w != width:
                _block('BUS_WIDTH_MISMATCH', net_name, f'driver {node}.{pin} width={ep_w} != net width={width}')

        receivers: list[tuple[str, str, int]] = []
        for r_idx, rr in enumerate(raw_receivers, 1):
            node, pin, ep_w = _parse_endpoint(rr, f'nets[{net_name}].receiver[{r_idx}]', width)
            receivers.append((node, pin, ep_w))
            if allowed_nodes is not None and node not in allowed_nodes:
                _block('UNKNOWN_NODE', net_name, f'receiver {node}.{pin} references unknown DAG node {node!r}')
            if ep_w != width:
                _block('BUS_WIDTH_MISMATCH', net_name, f'receiver {node}.{pin} width={ep_w} != net width={width}')

        driver_eps = {(n, p) for n, p, _ in drivers}
        for r_node, r_pin, _ in receivers:
            if (r_node, r_pin) in driver_eps:
                _block('SELF_LOOP_NET', net_name, f'net {net_name!r} drives and receives on the same endpoint {r_node}.{r_pin}')

        if not drivers:
            _block('UNDRIVEN_NET', net_name, f'net {net_name!r} has 0 drivers')
        elif len(drivers) > 1 and driver_kind == 'single':
            drv_list = ', '.join(f'{n}.{p}' for n, p, _ in drivers)
            _block('MULTI_DRIVER_NET', net_name, f'net {net_name!r} has {len(drivers)} drivers ({drv_list}) with driver_kind=single')

        raw_unconnected = net.get('unconnected_ok', False)
        if type(raw_unconnected) is not bool:
            raise ValueError(f'connectivity.nets[{net_name}].unconnected_ok must be a boolean')
        unconnected_ok = raw_unconnected
        rationale = str(net.get('rationale') or '').strip()
        if not receivers and not (unconnected_ok and rationale):
            _block('NO_RECEIVER', net_name, f'net {net_name!r} has 0 receivers (declare receivers or unconnected_ok: true with rationale)')

        summaries.append({
            'name': net_name,
            'width': width,
            'driver_kind': driver_kind,
            'driver_count': len(drivers),
            'receiver_count': len(receivers),
        })

    out: dict[str, Any] = {
        'schema': CONNECTIVITY_REPORT_SCHEMA,
        'ok': len(blockers) == 0,
        'net_count': len(summaries),
        'blocker_count': len(blockers),
        'blockers': blockers,
        'nets': summaries,
        'connectivity_sha256': digest(doc),
    }
    canonical(out)
    return out
