"""Deterministic physical assumptions registry & auto-Stale invalidator (`governance/assumptions.yaml`, A-3 / K-14, K-15).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic):
- Registers provisional/assumed physical parameters before HG1 (e.g. estimated parasitic capacitance)
  with their rationale and the downstream node/metric that will later measure reality.
- Evaluates recorded measurements against every registered assumption: if reality exceeds the
  assumed bound (`max`: measured > assumed, `min`: measured < assumed), marks the dependent Work
  as `Stale` so HG2 cannot pass until that Work is re-designed and re-verified.
"""
from typing import Any

from .canonical import canonical, digest
from .obligations import (
    measurement_window_consistent,
    observation_window_matches,
    sibling_check_counts,
)

ASSUMPTIONS_SCHEMA = 'prism.assumptions/v1'
ASSUMPTIONS_REPORT_SCHEMA = 'prism.assumptions-report/v1'
ASSUMPTIONS_PATH = 'governance/assumptions.yaml'
VALID_BOUNDS = ('max', 'min')


def _clean_str(val: Any, label: str, max_len: int = 240) -> str:
    if not isinstance(val, str) or not val.strip() or len(val.strip()) > max_len:
        raise ValueError(f'{label} must be a non-empty string (<= {max_len} chars)')
    return val.strip()


def validate_assumptions(
    doc: dict[str, Any],
    *,
    valid_works: set[str] | frozenset[str] | None = None,
    valid_nodes: set[str] | frozenset[str] | None = None,
    epoch: int | None = None,
) -> dict[str, Any]:
    """Validate `governance/assumptions.yaml` and return a canonical Pre-HG1 assumptions summary."""
    if not isinstance(doc, dict) or doc.get('schema') != ASSUMPTIONS_SCHEMA:
        raise ValueError(f'unsupported assumptions schema (expected {ASSUMPTIONS_SCHEMA!r})')
    doc_epoch = doc.get('epoch')
    if type(doc_epoch) is not int or doc_epoch < 1:
        raise ValueError('assumptions.epoch must be a positive integer')
    if epoch is not None and doc_epoch != epoch:
        raise ValueError(f'assumptions.epoch ({doc_epoch}) does not match plan epoch ({epoch})')

    raw_items = doc.get('assumptions')
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError('assumptions.assumptions must be a non-empty list')

    seen_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items, 1):
        if not isinstance(item, dict):
            raise ValueError(f'assumptions[{idx}] must be an object')
        aid = _clean_str(item.get('id'), f'assumptions[{idx}].id', 64)
        if aid in seen_ids:
            raise ValueError(f'duplicate assumption id: {aid!r}')
        seen_ids.add(aid)
        work = _clean_str(item.get('work'), f'assumptions[{aid}].work', 64)
        if valid_works is not None and work not in valid_works:
            raise ValueError(f'assumptions[{aid}].work {work!r} not in DAG Work nodes')
        parameter = _clean_str(item.get('parameter'), f'assumptions[{aid}].parameter', 120)
        assumed_value = item.get('assumed_value')
        if type(assumed_value) is not int:
            raise ValueError(f'assumptions[{aid}].assumed_value must be an exact integer')
        bound = str(item.get('bound') or '')
        if bound not in VALID_BOUNDS:
            raise ValueError(f'assumptions[{aid}].bound must be one of {VALID_BOUNDS}, got {bound!r}')
        rationale = _clean_str(item.get('rationale'), f'assumptions[{aid}].rationale', 240)
        v_node = _clean_str(item.get('verified_by_node'), f'assumptions[{aid}].verified_by_node', 64)
        if valid_nodes is not None and v_node not in valid_nodes:
            raise ValueError(f'assumptions[{aid}].verified_by_node {v_node!r} not in DAG nodes')
        v_metric = _clean_str(item.get('verified_metric'), f'assumptions[{aid}].verified_metric', 120)
        unit = str(item.get('unit') or '').strip()[:32]
        normalized.append({
            'id': aid,
            'work': work,
            'parameter': parameter,
            'assumed_value': assumed_value,
            'bound': bound,
            'unit': unit,
            'rationale': rationale,
            'verified_by_node': v_node,
            'verified_metric': v_metric,
            **{k: item[k] for k in ('conditions', 'margin', 'retreat') if k in item},
            'status': 'UNVERIFIED',
        })

    out: dict[str, Any] = {
        'schema': ASSUMPTIONS_REPORT_SCHEMA,
        'count': len(normalized),
        'unverified_count': len(normalized),
        'assumptions': normalized,
        'assumptions_sha256': digest(doc),
    }
    canonical(out)
    return out


def evaluate_assumptions_against_measurements(
    doc: dict[str, Any],
    *,
    work_results: dict[str, Any],
    integration_results: dict[str, Any],
    requirements=None, review_documents=None,
    contract_schema: str | None = None,
    valid_works: set[str] | frozenset[str] | None = None,
    valid_nodes: set[str] | frozenset[str] | None = None,
    epoch: int | None = None,
) -> dict[str, Any]:
    """Compare registered physical assumptions against measured metrics and flag violated Works as Stale.

    RB1-03: Unverified (unmeasured or non-integer) assumptions are fail-closed (`ok=False`).
    """
    validated = validate_assumptions(doc, valid_works=valid_works, valid_nodes=valid_nodes, epoch=epoch)
    counts_by_nc = sibling_check_counts(requirements) if isinstance(requirements, dict) else {}
    stale_works: set[str] = set()
    violations: list[dict[str, Any]] = []
    verified: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []

    for item in validated['assumptions']:
        v_node = item['verified_by_node']
        v_metric = item['verified_metric']
        res = integration_results.get(v_node) if isinstance(integration_results, dict) else None
        if not isinstance(res, dict):
            res = work_results.get(v_node) if isinstance(work_results, dict) else None
        meas = (res.get('measurement') or {}) if isinstance(res, dict) else {}
        metrics = meas.get('metrics') if isinstance(meas, dict) else None
        applicable = [(sid, rule) for sid, rule in (requirements or {}).items()
                      if rule['node'] == v_node and rule['metric'] == v_metric]
        multiplier = 1
        if requirements is not None and not applicable:
            unverified.append({**item, 'status': 'UNVERIFIED'})
            continue
        if applicable:
            values: list[int] = []
            for sid, rule in applicable:
                rows = ((review_documents or {}).get(v_node) or {}).get('requirements', {}).get(sid, {})
                sib_cnt = counts_by_nc.get((v_node, str(rule.get('check') or '')), 1)
                if (
                    (contract_schema == 'prism.design-contract/v2' and 'observation_window' not in rule)
                    or not measurement_window_consistent(rule, sid, meas, sibling_count=sib_cnt)
                    or 'mc' in rule or rule['unit'] != item['unit'] or not isinstance(rows, dict)
                    or set(rows) != set(rule['conditions']) or any(
                        not isinstance(row, dict) or row.get('valid') is not True
                        or type(row.get('value')) is not int
                        or digest(row.get('point')) != digest(rule['conditions'][cid])
                        or row.get('contract_sha256') != digest(rule)
                        or not observation_window_matches(rule.get('observation_window'), row.get('observed_window'))
                        or not measurement_window_consistent(
                            rule, sid, meas,
                            sibling_count=sib_cnt,
                            row_observed_window=row.get('observed_window'),
                            check_row=True,
                        )
                        for cid, row in rows.items()
                    )
                ):
                    values.clear()
                    break
                values.extend(row['value'] for row in rows.values())
            if not values or len({r.get('scale') for _, r in applicable}) != 1:
                unverified.append({**item, 'status': 'UNVERIFIED'})
                continue
            multiplier = applicable[0][1]['scale']
            metrics = {v_metric: (max if item['bound'] == 'max' else min)(values)}
        if not isinstance(metrics, dict) or v_metric not in metrics or type(metrics[v_metric]) is not int:
            unverified.append({**item, 'status': 'UNVERIFIED'})
            continue
        actual = int(metrics[v_metric])
        assumed = int(item['assumed_value']) * multiplier
        bound = item['bound']
        ok = (actual <= assumed) if bound == 'max' else (actual >= assumed)
        if ok:
            verified.append({**item, 'measured_value': actual, 'scale': multiplier, 'status': 'VERIFIED'})
        else:
            stale_works.add(item['work'])
            cmp_sym = '>' if bound == 'max' else '<'
            violations.append({
                **item,
                'measured_value': actual, 'scale': multiplier,
                'status': 'VIOLATED_STALE',
                'detail': (
                    f'assumption {item["id"]} ({item["work"]}.{item["parameter"]}): '
                    f'measured {actual}/{multiplier} {cmp_sym} assumed {bound} {assumed}/{multiplier} '
                    f'(from {v_node}.{v_metric}); {item["work"]} marked Stale'
                ),
            })

    out: dict[str, Any] = {
        'schema': ASSUMPTIONS_REPORT_SCHEMA,
        'ok': len(violations) == 0 and len(unverified) == 0,
        'stale_works': sorted(stale_works),
        'verified_count': len(verified),
        'unverified_count': len(unverified),
        'violation_count': len(violations),
        'verified': verified,
        'unverified': unverified,
        'violations': violations,
        'assumptions_sha256': validated['assumptions_sha256'],
    }
    canonical(out)
    return out
