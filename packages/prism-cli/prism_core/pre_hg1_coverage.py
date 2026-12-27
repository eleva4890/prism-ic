"""Deterministic Hard-Spec executable coverage binding (`prism.spec-coverage/v1`).

Pure functional core module (zero I/O, zero floats, 100% chip/PDK-agnostic):
Verifies that every `tier == 'hard'` specification in `IntentSpec` is bound to
executable governance evidence (`governance/contract.json`, `feasibility_report.analytical_bounds`,
and/or `governance/plan.json` atomic gates). Any unbound Hard Spec fails closed
with `PND-SPEC-COVERAGE` so HG1 Freeze is blocked (`freeze_allowed=False`).
"""
import re
from typing import Any

from .canonical import canonical, digest

SPEC_COVERAGE_SCHEMA = 'prism.spec-coverage/v1'
SPEC_TRACEABILITY_SCHEMA = 'prism.spec-traceability/v1'
SPEC_TRACEABILITY_PATH = 'governance/spec_traceability.json'

_STOP_WORDS = {
    'worst', 'corner', 'total', 'active', 'typical', 'max', 'min', 'nominal',
    'overall', 'all', 'target', 'hard', 'spec', 'limit', 'cold', 'hot',
    'post', 'layout', 'pex', 'pre', 'chip', 'block', 'top',
}


def _norm_tokens(text_val: str) -> set[str]:
    toks = {t for t in re.findall(r'[a-z0-9]+', text_val.lower()) if len(t) >= 2 and t not in _STOP_WORDS}
    return toks


def _norm_unit(unit: str) -> str:
    return unit.strip().replace('µ', 'u').replace('μ', 'u').lower()


def _resolve_dotted_path(doc: Any, dotted: str) -> tuple[bool, Any]:
    cur = doc
    for part in dotted.split('.'):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _limit_not_weaker(
    *,
    direction: str,
    spec_limit_scaled: int,
    spec_scale: int,
    bound_limit_scaled: int,
    bound_scale: int,
) -> bool:
    """Return True iff `bound_limit / bound_scale` is at least as strict as `spec_limit / spec_scale`."""
    lhs = bound_limit_scaled * spec_scale
    rhs = spec_limit_scaled * bound_scale
    if direction == 'min':
        return lhs >= rhs
    if direction == 'max':
        return lhs <= rhs
    if direction == 'eq':
        return lhs == rhs
    return True


def _integration_gate_for(plan: dict[str, Any] | None, node_id: str) -> dict[str, Any] | None:
    """Resolve `plan.integration_gate` if it governs `node_id` (e.g. `I_top`)."""
    if not isinstance(plan, dict):
        return None
    ig = plan.get('integration_gate')
    if not isinstance(ig, dict):
        return None
    ig_node = ig.get('node')
    if isinstance(ig_node, str) and ig_node == node_id:
        return ig
    dag_ig = list((plan.get('dag') or {}).get('integration_nodes') or [])
    if ig_node is None and node_id in dag_ig:
        return ig
    return None


def _match_explicit_bindings(
    sp: dict[str, Any],
    *,
    contract: dict[str, Any] | None,
    bounds_by_id: dict[str, dict[str, Any]],
    atomic_gates: dict[str, Any],
    plan: dict[str, Any] | None = None,
) -> tuple[bool, list[str], list[str]]:
    """Validate explicit `verification_bindings` declared on a specification."""
    resolved: list[str] = []
    errors: list[str] = []
    direction = str(sp['direction'])
    lim_s = int(sp['limit_scaled'])
    sc_s = int(sp['scale'])

    for idx, vb in enumerate(sp.get('verification_bindings') or [], 1):
        binding_hits: list[str] = []
        if 'contract_path' in vb:
            cpath = str(vb['contract_path'])
            if not isinstance(contract, dict):
                errors.append(f'binding[{idx}]: contract not provided for {cpath}')
            else:
                ok, cval = _resolve_dotted_path(contract, cpath)
                if not ok:
                    errors.append(f'binding[{idx}]: contract_path {cpath!r} not found')
                else:
                    if type(cval) is int and direction in ('min', 'max', 'eq') and sc_s == 1:
                        if not _limit_not_weaker(
                            direction=direction,
                            spec_limit_scaled=lim_s,
                            spec_scale=sc_s,
                            bound_limit_scaled=cval,
                            bound_scale=1,
                        ):
                            errors.append(
                                f'binding[{idx}]: contract_path {cpath!r}={cval} is weaker than spec limit {lim_s}'
                            )
                        else:
                            binding_hits.append(f'contract:{cpath}')
                    else:
                        binding_hits.append(f'contract:{cpath}')

        if 'feasibility_bound_id' in vb:
            fb_id = str(vb['feasibility_bound_id'])
            fb = bounds_by_id.get(fb_id)
            if fb is None:
                errors.append(f'binding[{idx}]: feasibility_bound_id {fb_id!r} not found')
            else:
                if direction in ('min', 'max') and fb.get('direction') != direction:
                    errors.append(f'binding[{idx}]: feasibility bound {fb_id!r} direction mismatch')
                elif direction in ('min', 'max', 'eq') and not _limit_not_weaker(
                    direction=direction,
                    spec_limit_scaled=lim_s,
                    spec_scale=sc_s,
                    bound_limit_scaled=int(fb['hard_limit_scaled']),
                    bound_scale=int(fb['scale']),
                ):
                    errors.append(f'binding[{idx}]: feasibility bound {fb_id!r} limit is weaker than spec')
                else:
                    binding_hits.append(f'feasibility:{fb_id}')

        if 'work' in vb or 'integration' in vb:
            wid = str(vb.get('integration') if 'integration' in vb else vb['work'])
            gate = atomic_gates.get(wid) if wid in atomic_gates else _integration_gate_for(plan, wid)
            if gate is None:
                if not atomic_gates and _integration_gate_for(plan, wid) is None:
                    errors.append(f'binding[{idx}]: plan.atomic_gates/integration_gate not provided for {wid!r}')
                else:
                    errors.append(f'binding[{idx}]: node {wid!r} not found in plan.atomic_gates or integration_gate')
            else:
                ok_work = True
                if 'check' in vb:
                    chk = str(vb['check'])
                    if chk not in set(gate.get('required_checks') or []):
                        errors.append(f'binding[{idx}]: check {chk!r} missing in {wid}.required_checks')
                        ok_work = False
                if 'corner' in vb:
                    crn = str(vb['corner'])
                    if crn not in set(gate.get('corners') or []):
                        errors.append(f'binding[{idx}]: corner {crn!r} missing in {wid}.corners')
                        ok_work = False
                if ok_work:
                    suffix = f'.{vb["check"]}' if 'check' in vb else ''
                    if 'corner' in vb:
                        suffix += f'@{vb["corner"]}'
                    binding_hits.append(f'plan:{wid}{suffix}')

        resolved.extend(binding_hits)

    return (len(errors) == 0 and len(resolved) > 0), resolved, errors


def _match_implicit_bindings(
    sp: dict[str, Any],
    *,
    contract: dict[str, Any] | None,
    bounds: list[dict[str, Any]],
) -> list[str]:
    """Deterministically infer executable bindings for legacy specs without explicit verification_bindings."""
    hits: list[str] = []
    sid = str(sp['id'])
    blk = str(sp['block']).strip().lower()
    prm = str(sp['parameter']).strip().lower()
    prm_toks = _norm_tokens(prm)
    direction = str(sp['direction'])
    lim_s = int(sp['limit_scaled'])
    sc_s = int(sp['scale'])
    unit_n = _norm_unit(str(sp.get('unit') or ''))

    # 1. Match against feasibility analytical_bounds
    for fb in bounds:
        fb_id = str(fb.get('id') or '')
        fb_dir = str(fb.get('direction') or '')
        fb_lim = int(fb.get('hard_limit_scaled', 0))
        fb_sc = int(fb.get('scale', 1))
        if direction in ('min', 'max') and fb_dir != direction:
            continue
        if direction in ('min', 'max', 'eq') and not _limit_not_weaker(
            direction=direction,
            spec_limit_scaled=lim_s,
            spec_scale=sc_s,
            bound_limit_scaled=fb_lim,
            bound_scale=fb_sc,
        ):
            continue
        if fb_id == sid:
            hits.append(f'feasibility:{fb_id}')
            continue
        fb_blk = str(fb.get('block') or '').strip().lower()
        fb_unit = _norm_unit(str(fb.get('unit') or ''))
        if fb_blk != blk:
            continue
        if unit_n and fb_unit and unit_n != fb_unit:
            continue
        fb_toks = _norm_tokens(str(fb.get('parameter') or ''))
        if (prm == str(fb.get('parameter') or '').strip().lower()) or (prm_toks and fb_toks and (prm_toks & fb_toks)):
            hits.append(f'feasibility:{fb_id}')

    # 2. Match against governance/contract.json must
    must_map = contract.get('must') if isinstance(contract, dict) else None
    if isinstance(must_map, dict):
        for m_blk, rules in sorted(must_map.items()):
            if isinstance(rules, dict):
                if m_blk.strip().lower() != blk and blk != 'top':
                    continue
                for m_param, m_val in sorted(rules.items()):
                    if type(m_val) is not int:
                        continue
                    mp_low = m_param.strip().lower()
                    mp_toks = _norm_tokens(mp_low)
                    name_match = (mp_low == prm) or (prm_toks and mp_toks and (prm_toks & mp_toks))
                    if not name_match:
                        continue
                    if direction in ('min', 'max', 'eq') and sc_s == 1 and not _limit_not_weaker(
                        direction=direction,
                        spec_limit_scaled=lim_s,
                        spec_scale=sc_s,
                        bound_limit_scaled=m_val,
                        bound_scale=1,
                    ):
                        continue
                    hits.append(f'contract:must.{m_blk}.{m_param}')
            elif type(rules) is int and blk == 'top':
                mp_low = str(m_blk).strip().lower()
                if mp_low == prm or (prm_toks and _norm_tokens(mp_low) and (prm_toks & _norm_tokens(mp_low))):
                    if direction in ('min', 'max', 'eq') and sc_s == 1 and not _limit_not_weaker(
                        direction=direction,
                        spec_limit_scaled=lim_s,
                        spec_scale=sc_s,
                        bound_limit_scaled=rules,
                        bound_scale=1,
                    ):
                        continue
                    hits.append(f'contract:must.{m_blk}')

    return sorted(set(hits))


def evaluate_spec_coverage(
    intent_spec: dict[str, Any],
    *,
    contract: dict[str, Any] | None = None,
    feasibility_report: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check executable evidence coverage for every IntentSpec specification.

    - Any unbound `tier == 'hard'` spec emits `PND-SPEC-COVERAGE-<SPEC_ID>` (fail-closed, non-waivable).
    - Any unbound `tier == 'target'` spec emits an advisory (`ADV-SPEC-TARGET-<SPEC_ID>`).
    """
    bounds = list((feasibility_report or {}).get('analytical_bounds') or []) if isinstance(feasibility_report, dict) else []
    bounds_by_id = {str(b.get('id') or ''): b for b in bounds if isinstance(b, dict) and b.get('id')}
    atomic_gates = dict((plan or {}).get('atomic_gates') or {}) if isinstance(plan, dict) else {}

    entries: list[dict[str, Any]] = []
    pending_checks: list[dict[str, str]] = []
    advisories: list[dict[str, str]] = []
    unbound_hard_ids: list[str] = []
    hard_total = 0
    hard_bound = 0
    target_total = 0
    target_bound = 0

    for sp in intent_spec.get('specifications') or []:
        sid = str(sp['id'])
        tier = str(sp['tier'])
        explicit = sp.get('verification_bindings')
        if explicit:
            ok, resolved, errs = _match_explicit_bindings(
                sp,
                contract=contract,
                bounds_by_id=bounds_by_id,
                atomic_gates=atomic_gates,
                plan=plan,
            )
            mode = 'explicit'
        else:
            resolved = _match_implicit_bindings(sp, contract=contract, bounds=bounds)
            ok = len(resolved) > 0
            errs = [] if ok else ['no matching contract.must or feasibility analytical_bound with non-weaker limit']
            mode = 'implicit'

        if tier == 'hard':
            hard_total += 1
            if ok:
                hard_bound += 1
            else:
                unbound_hard_ids.append(sid)
                detail = '; '.join(errs)
                pending_checks.append({
                    'code': f'PND-SPEC-COVERAGE-{sid}',
                    'scope': str(sp['block']),
                    'category': 'Unbound Hard Specification (PND-SPEC-COVERAGE)',
                    'summary': (
                        f'PND-SPEC-COVERAGE: Hard Spec {sid} ({sp["block"]}.{sp["parameter"]} '
                        f'{sp["direction"]} {sp["limit_text"]}) が実行可能な契約・成立性境界・検証計画へ束縛されていません ({detail})。'
                    ),
                    'resolution': (
                        f'governance/contract.json の must、verify/run_feasibility.py の analytical_bounds、'
                        f'または {sid}.verification_bindings を追加して機械検証可能にしてください（免除不可）。'
                    ),
                })
        else:
            target_total += 1
            if ok:
                target_bound += 1
            else:
                advisories.append({
                    'code': f'ADV-SPEC-TARGET-{sid}',
                    'scope': str(sp['block']),
                    'category': 'Unbound Optimization Target',
                    'summary': f'Target Spec {sid} ({sp["block"]}.{sp["parameter"]}) は明示的な計測バインディング未設定です（最適化目標として任意）。',
                })

        entries.append({
            'spec_id': sid,
            'block': str(sp['block']),
            'parameter': str(sp['parameter']),
            'tier': tier,
            'direction': str(sp['direction']),
            'limit_text': str(sp['limit_text']),
            'unit': str(sp.get('unit') or ''),
            'binding_mode': mode,
            'bound': ok,
            'bindings': resolved,
            'errors': errs,
        })

    out: dict[str, Any] = {
        'schema': SPEC_COVERAGE_SCHEMA,
        'intent_sha256': digest(intent_spec),
        'total_specs': len(entries),
        'hard_specs': hard_total,
        'bound_hard_specs': hard_bound,
        'unbound_hard_spec_ids': unbound_hard_ids,
        'target_specs': target_total,
        'bound_target_specs': target_bound,
        'all_hard_bound': len(unbound_hard_ids) == 0,
        'coverage_entries': entries,
        'pending_checks': pending_checks,
        'advisories': advisories,
    }
    out['coverage_sha256'] = digest(out)
    canonical(out)
    return out


def evaluate_spec_traceability(
    traceability: dict[str, Any],
    *,
    contract: dict[str, Any] | None = None,
    feasibility_report: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify source-spec / P0-item traceability manifest (`governance/spec_traceability.json`, V-30).

    Every declared requirement item MUST map either to an executable check/contract/bound
    (`bound_check`) OR to an explicit non-empty `exclusion_rationale`. Omitted or broken
    bindings emit fail-closed `PND-SPEC-TRACEABILITY-<ID>` pending checks (`freeze_allowed=False`).
    """
    if not isinstance(traceability, dict) or traceability.get('schema') != SPEC_TRACEABILITY_SCHEMA:
        raise ValueError(f'unsupported spec_traceability schema (expected {SPEC_TRACEABILITY_SCHEMA!r})')
    items = traceability.get('items')
    if not isinstance(items, list) or not items:
        raise ValueError('spec_traceability.items must be a non-empty list')

    bounds = list((feasibility_report or {}).get('analytical_bounds') or []) if isinstance(feasibility_report, dict) else []
    bounds_by_id = {str(b.get('id') or ''): b for b in bounds if isinstance(b, dict) and b.get('id')}
    atomic_gates = dict((plan or {}).get('atomic_gates') or {}) if isinstance(plan, dict) else {}

    seen_ids: set[str] = set()
    entries: list[dict[str, Any]] = []
    pending_checks: list[dict[str, str]] = []
    advisories: list[dict[str, str]] = []
    unbound_ids: list[str] = []
    bound_count = 0
    excluded_count = 0

    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f'spec_traceability.items[{idx}] must be an object')
        iid = str(item.get('id') or '').strip()
        src_ref = str(item.get('source_ref') or '').strip()
        param = str(item.get('parameter') or '').strip()
        bound_check = str(item.get('bound_check') or '').strip()
        exclusion = str(item.get('exclusion_rationale') or '').strip()
        if not iid or iid in seen_ids:
            raise ValueError(f'spec_traceability.items[{idx}] requires unique non-empty id')
        if not src_ref or not param:
            raise ValueError(f'spec_traceability item {iid!r} requires non-empty source_ref and parameter')
        seen_ids.add(iid)

        status = 'unbound'
        detail = ''
        if bound_check:
            resolved = False
            if bound_check.startswith('contract:'):
                cpath = bound_check[len('contract:'):]
                ok, _ = _resolve_dotted_path(contract or {}, cpath)
                resolved = ok
                detail = f'resolved {bound_check}' if ok else f'contract path not found: {cpath}'
            elif bound_check.startswith('feasibility:'):
                fb_id = bound_check[len('feasibility:'):]
                resolved = fb_id in bounds_by_id
                detail = f'resolved {bound_check}' if resolved else f'feasibility bound not found: {fb_id}'
            elif '.' in bound_check and (
                bound_check.split('.', 1)[0] in atomic_gates
                or _integration_gate_for(plan, bound_check.split('.', 1)[0]) is not None
                or bound_check.split('.', 1)[0].startswith(('W_', 'I_'))
            ):
                nid, chk = bound_check.split('.', 1)
                gate = atomic_gates.get(nid) if nid in atomic_gates else _integration_gate_for(plan, nid)
                if isinstance(gate, dict) and chk in set(gate.get('required_checks') or []):
                    resolved = True
                    detail = f'resolved plan:{nid}.{chk}'
                else:
                    detail = f'check {chk!r} not in plan[{nid!r}].required_checks'
            elif bound_check in bounds_by_id:
                resolved = True
                detail = f'resolved feasibility:{bound_check}'
            elif bound_check in atomic_gates or _integration_gate_for(plan, bound_check) is not None:
                resolved = True
                detail = f'resolved plan:{bound_check}'
            else:
                detail = f'unresolvable bound_check reference: {bound_check!r}'

            if resolved:
                status = 'bound'
                bound_count += 1
            else:
                unbound_ids.append(iid)
                pending_checks.append({
                    'code': f'PND-SPEC-TRACEABILITY-{iid}',
                    'scope': src_ref[:48],
                    'category': 'Broken Source-Spec Traceability (V-30)',
                    'summary': f'PND-SPEC-TRACEABILITY: {iid} ({param} / {src_ref}) の bound_check={bound_check!r} が解決できません ({detail})。',
                    'resolution': 'governance/plan.json / contract.json / verify/run_feasibility.py に実測チェックを接続するか、妥当な exclusion_rationale を明記してください。',
                })
        elif len(exclusion) >= 8:
            status = 'excluded'
            excluded_count += 1
            detail = exclusion[:160]
            advisories.append({
                'code': f'ADV-SPEC-TRACEABILITY-EXCL-{iid}',
                'scope': src_ref[:48],
                'category': 'Explicitly Excluded Source Spec Item (V-30)',
                'summary': f'{iid} ({param}): 検証除外理由「{exclusion[:160]}」',
            })
        else:
            unbound_ids.append(iid)
            detail = 'neither bound_check nor exclusion_rationale (>= 8 chars) provided'
            pending_checks.append({
                'code': f'PND-SPEC-TRACEABILITY-{iid}',
                'scope': src_ref[:48],
                'category': 'Unbound Source-Spec Item (V-30)',
                'summary': f'PND-SPEC-TRACEABILITY: 原仕様項目 {iid} ({param} / {src_ref}) に bound_check も除外理由も未記載です。',
                'resolution': f'{SPEC_TRACEABILITY_PATH} の {iid} に実行可能な bound_check（例: W_work.check）または明示的な exclusion_rationale を記録してください。',
            })

        entries.append({
            'id': iid,
            'source_ref': src_ref,
            'parameter': param,
            'bound_check': bound_check,
            'exclusion_rationale': exclusion,
            'status': status,
            'detail': detail,
        })

    out: dict[str, Any] = {
        'schema': SPEC_TRACEABILITY_SCHEMA,
        'total_items': len(entries),
        'bound_items': bound_count,
        'excluded_items': excluded_count,
        'unbound_item_ids': unbound_ids,
        'all_accounted_for': len(unbound_ids) == 0,
        'entries': entries,
        'pending_checks': pending_checks,
        'advisories': advisories,
    }
    out['traceability_sha256'] = digest(out)
    canonical(out)
    return out
