"""Diagnostic projections of committed inputs. No gate, cache, approval or execution receipt."""
from pathlib import Path

from prism_core.design_contract import continuous_endpoint_warnings, unlinked_obligation_warnings, validate_contract
from prism_core.plan import PLAN_PATH
from prism_core.review_plots import plot_fields
from prism_core.work_contract import resolve_top_integration_node
from prism_core.pre_hg1_interview import evaluate_interview_ambiguity
from .documents import parse_json, parse_quantities
from .git_snapshot import Revision
from .input_origin import source_info
from .pre_hg1_bundle import _preparation
from .pre_hg1_controls import FIXTURES_PREFIX, probe_work_oracle_controls
from .pre_hg1_runner import _compile_schedule, _resolve_commit, _resolve_oracle_timeout
from .toolchain_runner import check_toolchain, resolve_oracle_toolchain_env


def _control(files, gate, node, scope, check=None):
    prefix = f'{FIXTURES_PREFIX}{node}/'
    if scope == 'per_check':
        prefix += f'checks/{check}/'
    negative = gate.get('pre_hg1_control_mode') == 'negative_only'
    required = ['bad'] if negative else ['good', 'bad']
    missing = [v for v in required if not node or not any(p.startswith(prefix + v + '/') for p in files)]
    issues = []
    if not node:
        issues.append('ambiguous_integration_node')
    if gate.get('oracle_cmd') not in files:
        issues.append('missing_oracle')
    if negative and not str(gate.get('pre_hg1_negative_only_reason') or '').strip():
        issues.append('missing_negative_only_reason')
    return {'work': node, 'check': check, 'scope': scope, 'required': required,
            'missing': missing, 'issues': issues, 'mode': 'negative_only' if negative else 'full',
            'status': 'unimplemented' if missing or issues else 'not_run'}


def inventory(plan, files):
    rows = []
    for wid in sorted(plan.get('subagent_tasks', {})):
        gate = plan.get('atomic_gates', {}).get(wid, {})
        prefix = f'{FIXTURES_PREFIX}{wid}/'
        whole = any(p.startswith((prefix+'good/', prefix+'bad/')) for p in files)
        for check in gate.get('required_checks', []):
            rows.append(_control(files, gate, wid, 'whole_work' if whole else 'per_check', check))
    gate = plan.get('integration_gate')
    if isinstance(gate, dict):
        node = resolve_top_integration_node(plan, require_unambiguous=False)
        # The top oracle uses one fixture pair for all checks, never one pair per check.
        rows.append({**_control(files, gate, node, 'whole_integration'), 'checks': gate.get('required_checks', [])})
    return rows


def _plot_inventory(plan):
    """Show proposed freeze inputs without treating absence as a new gate."""
    try:
        fields = plot_fields(plan)
    except (KeyError, TypeError, ValueError) as exc:
        return {'status': 'invalid', 'detail': str(exc)}
    if not fields:
        return {'status': 'not_configured', 'required': [], 'plots': []}
    plots = fields['signoff_plot_plan']['plots']
    return {'status': 'configured', 'sha256': fields['signoff_plot_plan_sha256'],
            'required': [p['id'] for p in plots if p['required']], 'plots': plots}


def _audit_context_budget(files: dict[str, bytes]) -> dict:
    """Warn BEFORE HG1 freeze when verify/ files risk exceeding the 256 KiB HG2 audit budget (Proposal 3.7)."""
    verify_exts = ('.py', '.sh', '.sp', '.spice', '.cir', '.sv', '.v', '.va', '.tcl', '.yaml', '.yml', '.json')
    sized = sorted(
        ((p, len(raw)) for p, raw in files.items() if p.startswith('verify/') and p.endswith(verify_exts)),
        key=lambda kv: (-kv[1], kv[0]),
    )
    total = sum(sz for _, sz in sized)
    oversized = [{'path': p, 'bytes': sz} for p, sz in sized if sz > 98_304]
    warnings: list[str] = []
    if oversized:
        names = ', '.join(f'{x["path"]} ({x["bytes"]} B)' for x in oversized[:5])
        warnings.append(
            f'Large verify/ file(s) may not fit whole in the 256 KiB HG2 audit request: {names}. '
            'Split large verification scripts before HG1 freeze or plan to use path#symbol / path:Lstart-Lend excerpts.'
        )
    elif total > 163_840:
        warnings.append(
            f'Total verify/ size ({total} B) exceeds 160 KiB, leaving < 96 KiB for mandatory Layer-0 facts inside the 256 KiB HG2 audit request.'
        )
    return {
        'max_request_bytes': 262144,
        'verify_total_bytes': total,
        'largest_verify_files': [{'path': p, 'bytes': sz} for p, sz in sized[:8]],
        'oversized_files': oversized,
        'warning': bool(warnings),
        'warnings': warnings,
    }


def _control_summary(rows):
    counts = {state: sum(r['status'] == state for r in rows)
              for state in ('unimplemented', 'not_run', 'passed', 'failed')}
    missing = {(r['work'], r['check'] if r['scope'] == 'per_check' else None, v)
               for r in rows for v in r['missing']}
    return {'total': len(rows), 'missing_fixtures': len(missing),
            'prepared': len(rows) - counts['unimplemented'], **counts}


def diagnose(root: Path, *, revision=None, intent=None, evidence=None, work=None, check=None, timeout=None, repository=None):
    root = root.resolve()
    commit = _resolve_commit(root, revision)
    files = Revision.at(root, commit).read_head()
    plan = parse_json(files[PLAN_PATH]) if PLAN_PATH in files else {}
    checks = inventory(plan, files)
    report = {'can_promote': False, 'can_approve_from_file': False,
              'input': source_info(root, commit, files), 'controls': checks}
    if work is not None:
        row = next((x for x in checks if x['work'] == work and x['check'] == check), None)
        if not row:
            raise ValueError('expected a declared Work and required check')
        if row['scope'] != 'per_check':
            raise ValueError('whole-Work controls cannot isolate a single check')
        if row['status'] == 'unimplemented':
            return {**report, 'status': 'UNIMPLEMENTED'}
        toolchain = check_toolchain(root, files=files, run_smoke=True)
        if not toolchain['ok']:
            return {**report, 'status': 'TOOLCHAIN_BLOCKED', 'toolchain': {k: toolchain[k] for k in ('formatted_text', 'next_command') if k in toolchain}}
        runtime = resolve_oracle_toolchain_env(files)
        actual = dict(runtime['provenance']) if runtime else {}
        actual.pop('runtime_files_sha256', None)
        if not runtime or actual != toolchain['provenance']:
            raise ValueError('EDA/PDK selected for execution differs from the smoke-tested tools')
        _, budget, graph, _ = _compile_schedule(files, plan)
        run = probe_work_oracle_controls(files, plan, budget, graph, commit, [work],
            diagnostic_check=check, max_workers=1, timeout=_resolve_oracle_timeout(files, timeout))
        row['status'] = 'passed' if run['passed'] else 'failed'
        return {**report, 'status': 'DIAGNOSTIC_PASS' if run['passed'] else 'DIAGNOSTIC_FAIL',
                'diagnostic_result': run['results']}
    contract = plan.get('design_contract') or {}
    prep = _preparation(plan, intent)
    try:
        validate_contract(plan, intent)
        prep['structure'] = 'checked' if contract else 'missing'
    except (KeyError, TypeError, ValueError) as exc:
        prep.update(structure='incomplete', detail=str(exc))
    pending = [q for dim in (intent or {}).get('dimensions', {}).values() for q in dim.get('open_questions', [])]
    physical = 'governance/budget.yaml'
    recorded = _preview(evidence, files, commit, checks)
    interview = {'provided': intent is not None, 'open_questions': pending,
                 'requirements': (intent or {}).get('specifications', [])}
    if intent is not None:
        try:
            interview['ready_for_ralplan'] = evaluate_interview_ambiguity(intent)['ready_for_ralplan']
        except ValueError as exc:
            interview.update(ready_for_ralplan=False, detail=str(exc))
    from .distribution_check import diagnose_distribution
    return {**report, 'status': 'DIAGNOSTIC_ONLY', 'contract': prep,
            'control_summary': _control_summary(checks), 'signoff_plots': _plot_inventory(plan),
            'audit_context_budget': _audit_context_budget(files),
            'domain_warnings': continuous_endpoint_warnings(plan),
            'obligation_warnings': unlinked_obligation_warnings(plan),
            'remeasurement_guidance': {
                'byte_identical': ['final_gds', 'extracted_netlist', 'ordinary_measurement_sources'],
                'numeric_tolerance': 'frozen condition-values/v1 only, same verdict',
                'recommendation': 'Compare original hashes from two runs of a small reference before HG1.',
            },
            'distribution': diagnose_distribution(root, plan, repository),
            'interview': interview, 'reported_evidence': recorded,
            'feasibility': {'status': 'reported' if recorded.get('feasibility') else 'not_measured_here',
                            'assumptions': contract.get('assumptions', []),
                            'registered': 'governance/assumptions.yaml' in files},
            'planned_obligations': contract.get('obligations', []),
            'physical_budget': {'status': 'proposed' if physical in files else 'unknown',
                                'frozen': False, 'values': parse_quantities(files[physical]) if physical in files else None},
            'environment': {'declaration': parse_json(files['governance/toolchain.json'])
                            if 'governance/toolchain.json' in files else None,
                            'local': 'not_checked: prism toolchain check', 'worker': 'not_checked: prism doctor --worker'}}

def _preview(evidence, files, commit, rows):
    """Explicit, untrusted evidence for display only. Never follow paths from it."""
    from .pre_hg1_runner import RALPLAN_EVIDENCE_SCHEMA, compute_pre_hg1_snapshot_sha256
    if evidence is None:
        return {'status': 'not_supplied'}
    if (not isinstance(evidence, dict) or evidence.get('schema') != RALPLAN_EVIDENCE_SCHEMA
            or evidence.get('commit_sha') != commit
            or evidence.get('snapshot_sha256') != compute_pre_hg1_snapshot_sha256(files)):
        return {'status': 'unmatched'}

    def mapping(value):
        return value if isinstance(value, dict) else {}

    controls = mapping(evidence.get('oracle_controls'))
    results = mapping(controls.get('results'))
    failed = controls.get('failures')
    expected = {'good': 'Pass', 'bad': 'Fail'}
    for row in rows:
        if row['status'] == 'unimplemented':
            continue
        if row['scope'] == 'whole_integration':
            outcome = mapping(evidence.get('integration_controls'))
            mode = 'negative_only' if row['mode'] == 'negative_only' else 'whole_integration'
            if (outcome.get('node') != row['work'] or outcome.get('mode') != mode
                    or outcome.get('present') is not True or outcome.get('configured') is not True):
                continue
            accepted = outcome.get('passed')
        else:
            work = mapping(results.get(row['work']))
            outcome = (mapping(mapping(work.get('checks')).get(row['check']))
                       if row['scope'] == 'per_check' else work)
            # A rejected Work may have the expected Pass/Fail pair but fail the
            # coupled-check test. Do not claim its individual controls passed.
            accepted = row['work'] not in failed if isinstance(failed, list) else controls.get('passed')
        if not outcome:
            continue
        observed = {k: outcome.get(k) for k in row['required']}
        row['observed'] = observed
        if any(v in ('Error', 'Invalid', 'Mismatch') or (v in ('Pass', 'Fail') and v != expected[k])
               for k, v in observed.items()):
            row['status'] = 'failed'
        elif all(v == expected[k] for k, v in observed.items()) and type(accepted) is bool:
            row['status'] = 'passed' if accepted else 'failed'
    return {'status': 'matching_inputs_only', 'reported_status': evidence.get('status'),
            'feasibility': mapping(evidence.get('feasibility_evidence')).get('report'),
            'blockers': evidence.get('blocked_reasons', []),
            'environment': evidence.get('toolchain_provenance'),
            'cpu_observations': evidence.get('cpu_observations')}
