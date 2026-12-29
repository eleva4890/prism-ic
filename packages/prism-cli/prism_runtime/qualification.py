"""Observe each calibration input in a fresh sandbox. Never consume oracle-authored receipts."""
from hashlib import sha256

from prism_core.canonical import digest
from prism_core.review_facts import gates
from prism_core.design_contract import qualification_jobs, verify_g1
from prism_core.work_contract import validate_oracle_path


def qualify(plan, files, measurement, env, timeout, execute):
    if not isinstance(measurement, dict) or not isinstance(measurement.get('metrics'), dict):
        raise ValueError('invalid L1 measurement for qualification')
    if 'observed_controls' in measurement:
        raise ValueError('verifier cannot supply Runtime observations')
    observed = []
    for node, label, cmd, case in qualification_jobs(plan):
        validate_oracle_path(cmd)
        name = case['input']
        if name not in files or cmd not in files or sha256(files[name]).hexdigest() != case.get('sha256'):
            raise ValueError(f'{label}: calibration input mismatch')
        result, _, _ = execute(
            prefix='prism-control-', owner_label=node, oracle_cmd=cmd, frozen_files=files,
            overlay_files={'.prism_control': files[name]}, extra_env={
                'PRISM_STAGE': 'QUALIFICATION', 'PRISM_CONTROL_INPUT': '.prism_control',
                'PRISM_NODE_ID': node, 'PRISM_WORK_ID': node},
            timeout=timeout, toolchain_env=env, art_out_path=None)
        values = result.get('observations') if isinstance(result, dict) else None
        valid = case.get('expected_valid', True)
        if (not isinstance(result, dict) or result.get('valid') is not valid or (valid and result.get('blockers'))
                or not isinstance(result.get('checks', {}), dict)
                or (valid and any(v != 'Pass' for v in result.get('checks', {}).values()))
                or digest(values) != digest(case['expected'])):
            raise ValueError(f'{node}/{label}: reference mismatch')
        observed.append(dict(valid=valid, toolchain_sha256=digest((env or {}).get('provenance')), node=node, case=label, command=cmd, input=name, input_sha256=case['sha256'],
                             command_sha256=sha256(files[cmd]).hexdigest(), result=values, result_sha256=digest(values)))
    measurement['observed_controls'] = observed
    verify_g1(plan, measurement)


def validate_observations(plan, node, rules, measurement, env, scratch, tmp, files, tc, timeout, execute, overlay=None, scope=None):
    from prism_core.design_contract import check_aggregates, verify_results
    from prism_core.obligations import document_matches
    from .documents import parse_json
    from .oracle_artifacts import _collect_and_archive_artifacts
    archive = dict(nodes={node: _collect_and_archive_artifacts(scratch, tmp, measurement, owner_label=node)})
    if 'prism_review.json' not in archive['nodes'][node]['files']:
        raise ValueError(f'{node}: missing required prism_review.json')
    doc = parse_json((tmp/'prism_review.json').read_bytes())
    identity = dict(candidate_commit=env['PRISM_CANDIDATE_COMMIT'], frozen_commit=env['PRISM_FROZEN_COMMIT'],
                    plan_sha256=digest(plan), oracle_tree_sha256=env['PRISM_ORACLE_TREE_SHA256'])
    if not document_matches(doc, node, identity):
        raise ValueError(f'{node}: unbound verification report')
    check_aggregates(rules, doc['requirements'], measurement.get('metrics', {}))
    for sid, rule in rules.items():
        rows = doc['requirements'][sid]
        margins = verify_results(rule, rows, node, measurement, archive, plan.get('measurement_tolerances', {}), grouped=True)
        if 'independent_method' not in rule:
            continue
        cid = min(margins, key=lambda c: (margins[c], c))
        row = rows[cid]
        cmd = rule['independent_cmd']
        if files[cmd] == files[gates(plan)[node]['oracle_cmd']]:
            raise ValueError('same verifier implementation')
        source = (tmp/rule.get('independent_input', row['file'])).read_bytes()
        if rule.get('evidence_format') == 'condition-values/v1':
            try:
                structured = parse_json(source)
            except (ValueError, UnicodeError):
                structured = None
            if isinstance(structured, dict) and structured.get('schema') == 'prism.condition-values/v1':
                raise ValueError('independent input must be a primary observation')
        result, _, _ = execute(
            prefix='prism-independent-', owner_label=node, oracle_cmd=cmd, frozen_files=files,
            overlay_files={**(overlay or {}), '.prism_input': source},
            overlay_scope=scope,
            extra_env=dict(env, PRISM_STAGE='INDEPENDENT', PRISM_INPUT='.prism_input',
                           PRISM_REQUIREMENT=sid, PRISM_CONDITION=cid),
            timeout=timeout, toolchain_env=tc, art_out_path=None)
        key = 'samples' if 'mc' in rule else 'value'
        if (result.get('valid') is not True or result.get('blockers')
                or any(v != 'Pass' for v in result.get('checks', {}).values())
                or any(digest(result.get(k)) != digest(row['independent'][k])
                       for k in (key, 'method', 'point', 'idealizations', 'input_sha256', 'contract_sha256'))):
            raise ValueError(f'{sid}: independent computation mismatch')
