"""Reconstruct a Work review from a selected foreground run of the trusted Pi Controller."""
import os
from pathlib import Path

from prism_core import assurance, hg2
from prism_core.analysis import validate_audit
from prism_core.canonical import canonical, digest, fields, hex_digest
from . import gate_card, intake
from .documents import file_hashes, parse_json, parse_metadata, read_file, safe_path
from .git_snapshot import require_external
from .undine_phase0 import MODELS

WRAPPER = 'return await prismTapeoutGate(args);\n'
LABEL = 'work_review'


def request(candidate, build, tile, receipts):
    """Only recomputed Work facts enter the prompt. No votes, paths, tokens or previous audit."""
    other = {key: row for key, row in receipts.items() if key != 'review'}
    result = hg2.projection(candidate, build, tile, other)
    facts = hg2.work_packet(result['subject_sha256'], result['integration'], other)
    return assurance.review_request(facts, candidate['engine_sha'], candidate['ci_sha'])


def validate_work_review_structure(
    run: Path,
    raw_wf: bytes,
    state: dict,
    snapshot: dict,
    journal: dict,
    result: dict,
    *,
    expected_request_sha: str | None = None,
    chip_mode: bool | None = None,
) -> dict:
    """Shared structural validator called by both handoff.selected() and Gatekeeper _inspect()."""
    if raw_wf != WRAPPER.encode() or snapshot.get('script') != WRAPPER:
        raise ValueError('unexpected foreground Work review [workflow_wrapper]: wrapper script mismatch')
    if state.get('id') != run.name or state.get('sessionId') != run.parent.parent.name:
        raise ValueError('unexpected foreground Work review [session_id]: run id or session id mismatch')
    if 'parentRunId' in state or 'retry' in state:
        raise ValueError('unexpected foreground Work review [standalone_run]: parentRunId or retry present')
    if state.get('workflowName') != 'tapeout-gate' or snapshot.get('metadata', {}).get('name') != 'tapeout-gate':
        raise ValueError(
            f'unexpected foreground Work review [workflow_name]: expected tapeout-gate, actual {state.get("workflowName")!r}'
        )
    if snapshot.get('identityVersion') != 6:
        raise ValueError(
            f'unexpected foreground Work review [identity_version]: expected 6, actual {snapshot.get("identityVersion")!r}'
        )
    delivery = state.get('delivery')
    if (
        snapshot.get('launchMode') != 'foreground'
        or not isinstance(delivery, dict)
        or delivery.get('mode') != 'foreground'
        or delivery.get('state') != 'delivered'
    ):
        raise ValueError(f'unexpected foreground Work review [delivery_mode]: actual {delivery!r}')
    if state.get('state') != 'completed':
        raise ValueError(f'unexpected foreground Work review [run_state]: expected completed, actual {state.get("state")!r}')
    if snapshot.get('tools') != []:
        raise ValueError(
            f'unexpected foreground Work review [foreground_tools]: expected [] (start Pi with --tools workflow), actual {snapshot.get("tools")!r}'
        )
    if state.get('scriptCalls', []) != []:
        raise ValueError(
            f'unexpected foreground Work review [script_calls]: expected [], actual {state.get("scriptCalls")!r}'
        )
    if journal.get('awaiting') != {} or journal.get('decisions') != {}:
        raise ValueError('unexpected foreground Work review [journal_clean]: pending awaiting/decisions present')

    if not isinstance(result, dict):
        raise ValueError('unexpected foreground Work review [result_shape]: result must be JSON object')
    fields(result, {'report', 'archive'}, 'review result')
    if result['archive'] != {} or not isinstance(result['report'], dict):
        raise ValueError('unexpected foreground Work review [result_shape]: invalid report or archive')
    report = result['report']
    report_schema = report.get('schema')
    if report_schema not in ('prism.work-review-result/v1', 'prism.chip-review-result/v1'):
        raise ValueError(f'unexpected foreground Work review [report_schema]: actual {report_schema!r}')
    is_chip = report_schema == 'prism.chip-review-result/v1'
    if chip_mode is not None and is_chip != chip_mode:
        raise ValueError('unexpected foreground Work review [report_schema]: mode mismatch')
    req_sha = hex_digest(report.get('request_sha256'), 'request_sha256')
    if expected_request_sha is not None and req_sha != expected_request_sha:
        raise ValueError(
            f'unexpected foreground Work review [request_sha256]: expected {expected_request_sha}, actual {req_sha}'
        )
    if snapshot.get('args') != {'work_review_sha256': req_sha}:
        raise ValueError(
            f'unexpected foreground Work review [request_sha256]: expected {req_sha}, actual {snapshot.get("args")!r}'
        )
    hex_digest(report.get('facts_sha256'), 'facts_sha256')
    if not isinstance(report.get('audit'), dict):
        raise ValueError('unexpected foreground Work review [report_audit]: missing audit object')

    raw_budget_snap = snapshot.get('budget')
    raw_budget_state = state.get('budget')
    if canonical(raw_budget_snap) != canonical(raw_budget_state):
        raise ValueError('unexpected foreground Work review [agent_budget]: snapshot and state budgets differ')
    budget_hard = (
        raw_budget_state.get('agentLaunches', {}).get('hard')
        if isinstance(raw_budget_state, dict) and isinstance(raw_budget_state.get('agentLaunches'), dict)
        else None
    )
    allowed_budgets = (1, 2, 3) if is_chip else (1,)
    if (
        type(budget_hard) is not int
        or budget_hard not in allowed_budgets
        or canonical(raw_budget_state) != canonical({'agentLaunches': {'hard': budget_hard}})
    ):
        raise ValueError(
            f'unexpected foreground Work review [agent_budget]: expected hard in {allowed_budgets}, actual {raw_budget_state!r}'
        )
    assert isinstance(budget_hard, int)

    launches = state.get('usage', {}).get('agentLaunches') if isinstance(state.get('usage'), dict) else None
    if type(launches) is not int or not (1 <= launches <= budget_hard):
        raise ValueError(
            f'unexpected foreground Work review [agent_launches]: expected 1..{budget_hard}, actual {launches!r}'
        )
    assert isinstance(launches, int)
    agents = state.get('agents')
    if not isinstance(agents, list) or len(agents) != launches:
        raise ValueError(
            f'unexpected foreground Work review [agents_count]: expected {launches}, actual {len(agents) if isinstance(agents, list) else type(agents).__name__}'
        )
    sessions_all = state.get('agentSessions')
    if not isinstance(sessions_all, list) or len(sessions_all) != launches:
        raise ValueError(
            f'unexpected foreground Work review [agent_sessions]: expected {launches} sessions, actual {len(sessions_all) if isinstance(sessions_all, list) else type(sessions_all).__name__}'
        )

    agent_configs = snapshot.get('agentConfigurations')
    if not isinstance(agent_configs, dict):
        raise ValueError('unexpected Work reviewer [agent_configs]: missing agentConfigurations')
    agent_keys: list[str] = []
    seen_sessions: list[dict] = []
    for idx, agent in enumerate(agents):
        if not isinstance(agent, dict):
            raise ValueError(f'unexpected Work reviewer [agent_shape]: invalid agent on attempt {idx + 1}')
        expected_label = LABEL if idx == 0 else f'{LABEL}_repair_{idx}'
        key = agent.get('resultPath')
        if (
            not isinstance(key, str)
            or not key.startswith('agent/')
            or agent.get('label') != expected_label
            or agent.get('name') != expected_label
            or key not in agent_configs
        ):
            raise ValueError(
                f'unexpected Work reviewer [agent_label]: expected {expected_label!r}, actual {agent.get("label")!r}'
            )
        if (
            agent.get('state') != 'completed'
            or type(agent.get('attempts')) is not int
            or agent['attempts'] != 1
            or agent.get('tools') != []
            or agent.get('toolCalls') != []
        ):
            raise ValueError(f'unexpected Work reviewer [agent_shape]: invalid execution state on attempt {idx + 1}')
        att_list = agent.get('attemptDetails')
        if not isinstance(att_list, list) or len(att_list) != 1 or not isinstance(att_list[0], dict):
            raise ValueError(f'unexpected Work reviewer [session]: invalid attemptDetails on attempt {idx + 1}')
        att = att_list[0]
        sess = att.get('session')
        if (
            type(att.get('attempt')) is not int
            or att['attempt'] != 1
            or att.get('error') is not None
            or att.get('transport') != 'local'
            or not isinstance(sess, dict)
            or sess.get('transport') != 'local'
            or not isinstance(sess.get('sessionId'), str)
            or not sess['sessionId'].strip()
        ):
            raise ValueError(f'unexpected Work reviewer [session]: invalid session on attempt {idx + 1}')
        seen_sessions.append(sess)
        agent_keys.append(key)

    if set(agent_configs.keys()) != set(agent_keys):
        raise ValueError('unexpected Work reviewer [agent_configs]: mismatch against executed agents')
    if canonical(sessions_all) != canonical(seen_sessions):
        raise ValueError('unexpected Work reviewer [sessions_mismatch]')
    if len({s['sessionId'] for s in seen_sessions}) != launches:
        raise ValueError('unexpected Work reviewer [session_reuse]: distinct sessionId required per attempt')

    actual_prior = None
    if launches == 1:
        fields(report, {'schema', 'request_sha256', 'facts_sha256', 'audit'}, 'report')
    else:
        if not is_chip:
            raise ValueError('different Work review output [prior_attempts]')
        fields(report, {'schema', 'request_sha256', 'facts_sha256', 'audit', 'attempts_used', 'prior_attempts'}, 'report')
        actual_prior = report['prior_attempts']
        if (
            type(report['attempts_used']) is not int
            or report['attempts_used'] != launches
            or not isinstance(actual_prior, list)
            or len(actual_prior) != launches - 1
        ):
            raise ValueError('different Work review output [prior_attempts]')
        for p_idx, p_item in enumerate(actual_prior):
            fields(p_item, {'attempt', 'response', 'errors'}, 'prior_attempt')
            if type(p_item['attempt']) is not int or p_item['attempt'] != p_idx + 1:
                raise ValueError('different Work review output [prior_attempts]')
            p_errs = p_item['errors']
            if (
                not isinstance(p_errs, list)
                or not (1 <= len(p_errs) <= 64)
                or any(not isinstance(e, str) or not e or '\n' in e or '\r' in e for e in p_errs)
            ):
                raise ValueError('different Work review output [prior_attempts]')

    entries = journal.get('completed')
    if not isinstance(entries, dict):
        raise ValueError('different Work review output [journal_completed]')
    expected_journal_keys = {*agent_keys, 'function/prismTapeoutGate/1'}
    fields(entries, expected_journal_keys, 'review journal')
    for k_path in expected_journal_keys:
        entry = entries[k_path]
        if not isinstance(entry, dict) or entry.get('path') != k_path or 'value' not in entry:
            raise ValueError('different Work review output [journal_completed]')
    if canonical(entries['function/prismTapeoutGate/1']['value']) != canonical(result):
        raise ValueError('different Work review output [journal_result]')
    if canonical(entries[agent_keys[-1]]['value']) != canonical(report['audit']):
        raise ValueError('different Work review output [journal_audit]')
    if actual_prior is not None:
        for i in range(launches - 1):
            if canonical(entries[agent_keys[i]]['value']) != canonical(actual_prior[i]['response']):
                raise ValueError('different Work review output [prior_attempts]')
    return {
        'launches': launches,
        'budget_hard': budget_hard,
        'agent_keys': agent_keys,
        'actual_prior': actual_prior,
        'report': report,
        'request_sha256': req_sha,
    }


def _inspect(root, run, data, raw, *, chip_models=None):
    state = parse_metadata(raw['state.json'])
    snapshot = parse_json(raw['snapshot.json'])
    journal = parse_json(raw['journal.json'])
    result = parse_json(raw['result.json'])
    intake.foreground(state, snapshot, journal, root, run)
    models = MODELS if chip_models is None else chip_models
    model = assurance.independent_reviewer(models)
    request_sha = digest(data)

    # Proposal 2 (K-117) & R2-P2-03: Shared structural check identical to handoff.selected().
    meta = validate_work_review_structure(
        run,
        raw['workflow.js'],
        state,
        snapshot,
        journal,
        result,
        expected_request_sha=request_sha,
        chip_mode=(chip_models is not None),
    )
    if snapshot['modelAliases'] != models or snapshot['settings']['modelAliases'] != models:
        raise ValueError('unexpected foreground Work review [model_aliases]: aliases differ from pinned models')

    launches = meta['launches']
    actual_prior = meta['actual_prior']
    agents = state['agents']
    sessions_all = state['agentSessions']

    entries = journal['completed']
    agent_keys: list[str] = []
    raw_attempts: list[dict] = []
    seen_sessions: list[dict] = []
    repair_instructions_seen: list[str] = []
    repair_payloads_seen: list[dict] = []
    expected_instruction = assurance.INSTRUCTION if chip_models is None else data['instruction']
    for idx, agent in enumerate(agents):
        expected_label = LABEL if idx == 0 else f'{LABEL}_repair_{idx}'
        key = intake.checked_agent(state, snapshot, agent, models, 'prism-reviewer')
        if agent['label'] != expected_label or key not in snapshot['agentConfigurations']:
            raise ValueError(f'unexpected Work reviewer [agent_label]: expected {expected_label!r}, actual {agent.get("label")!r}')
        attempt = agent['attemptDetails'][0]
        session = attempt['session']
        if (attempt.get('error') is not None or session['transport'] != attempt['transport']
                or not isinstance(session['sessionId'], str) or not session['sessionId'].strip()):
            raise ValueError(f'unexpected Work reviewer [session]: invalid session on attempt {idx + 1}')
        seen_sessions.append(session)
        instruction, separator, payload_txt = agent['prompt'].rpartition('\n')
        if not separator or not payload_txt.startswith('{') or '\n' in payload_txt:
            raise ValueError(f'different reviewer prompt or measurement on attempt {idx + 1}')
        parsed_prompt_data = parse_json(payload_txt.encode())
        if idx == 0:
            if instruction != expected_instruction or canonical(parsed_prompt_data) != canonical(data['facts']):
                raise ValueError('different reviewer prompt or measurement')
        else:
            repair_instructions_seen.append(instruction)
            fields(
                parsed_prompt_data,
                {'facts', 'facts_sha256', 'repair_attempt', 'previous_response', 'validation_errors'},
                'repair_prompt',
            )
            repair_payloads_seen.append(parsed_prompt_data)
        agent_keys.append(key)
        raw_attempts.append(entries[key]['value'])

    if set(snapshot['agentConfigurations']) != set(agent_keys):
        raise ValueError('unexpected Work reviewer [agent_configs]: mismatch against executed agents')
    if canonical(sessions_all) != canonical(seen_sessions):
        raise ValueError('unexpected Work reviewer [sessions_mismatch]')
    if len({s['sessionId'] for s in seen_sessions}) != launches:
        raise ValueError('unexpected Work reviewer [session_reuse]: distinct sessionId required per attempt')

    audit = result['report']['audit']
    if chip_models is None:
        validate_audit(audit)
    else:
        from prism_core.hg2_dossier import (
            REPAIRABLE_HG2_ERROR_CODES,
            build_hg2_repair_banner,
            format_hg2_validation_errors,
            validate_reviewer_audit,
            verify_hg2_audit_repair_invariance,
        )
        from prism_core.schemas import validate_structured_output
        # W1-P0-01 & W1-P1-01..03: Independently recompute validation diagnostics for EVERY prior attempt.
        if launches > 1:
            assert actual_prior is not None
            inferred_max_r: int | None = None
            for idx in range(launches - 1):
                recomputed = validate_structured_output(
                    'hg2_reviewer_audit', raw_attempts[idx], models=models, chip_review=data,
                )
                if recomputed['valid']:
                    raise ValueError(f'unnecessary HG2 audit retry after valid attempt {idx + 1}')
                recomp_errs = recomputed.get('errors') or []
                if not recomp_errs or any(
                    e.get('code') == 'audit_failure' or e.get('code') not in REPAIRABLE_HG2_ERROR_CODES
                    for e in recomp_errs
                ):
                    raise ValueError(f'unrepairable HG2 audit failure on attempt {idx + 1}')
                expected_err_strs = format_hg2_validation_errors(recomp_errs)
                if actual_prior[idx]['errors'] != expected_err_strs:
                    raise ValueError(
                        f'different Work review output [prior_attempts]: diagnostics mismatch on attempt {idx + 1}'
                    )
                if canonical(actual_prior[idx]['response']) != canonical(raw_attempts[idx]):
                    raise ValueError('different Work review output [prior_attempts]')
                matched_max = None
                for cand_max in (1, 2):
                    if idx + 1 > cand_max:
                        continue
                    exp_instr = expected_instruction + '\n' + build_hg2_repair_banner(idx + 1, cand_max, recomp_errs)
                    if repair_instructions_seen[idx] == exp_instr:
                        matched_max = cand_max
                        break
                if matched_max is None or (inferred_max_r is not None and matched_max != inferred_max_r):
                    raise ValueError(f'different reviewer repair instruction on attempt {idx + 2}')
                inferred_max_r = matched_max
                p_data = repair_payloads_seen[idx]
                if (
                    p_data['facts_sha256'] != data['facts_sha256']
                    or canonical(p_data['facts']) != canonical(data['facts'])
                    or type(p_data['repair_attempt']) is not int
                    or p_data['repair_attempt'] != idx + 1
                    or canonical(p_data['previous_response']) != canonical(raw_attempts[idx])
                    or canonical(p_data['validation_errors']) != canonical(expected_err_strs)
                ):
                    raise ValueError(f'unbound reviewer repair prompt on attempt {idx + 2}')

        final_check = validate_structured_output(
            'hg2_reviewer_audit', audit, models=models, chip_review=data,
        )
        if not final_check['valid']:
            msgs = '; '.join(e.get('message', 'invalid') for e in final_check.get('errors', []))
            raise ValueError(f'invalid HG2 reviewer audit: {msgs}')
        validate_reviewer_audit(audit, models, data['facts']['layer0'])
        verify_hg2_audit_repair_invariance(
            raw_attempts,
            audit,
            expected_reviewer=model,
            layer0=data['facts']['layer0'],
            is_valid_attempt=lambda cand: (
                isinstance(cand, dict)
                and validate_structured_output(
                    'hg2_reviewer_audit', cand, models=models, chip_review=data,
                )['valid']
            ),
        )
    kind = 'prism.work-review-result/v1' if chip_models is None else 'prism.chip-review-result/v1'
    report: dict = {'schema': kind, 'request_sha256': request_sha,
                    'facts_sha256': data['facts_sha256'], 'audit': audit}
    if launches > 1:
        assert actual_prior is not None
        if any(canonical(actual_prior[i]['response']) != canonical(raw_attempts[i]) for i in range(launches - 1)):
            raise ValueError('different Work review output [prior_attempts]')
        report['attempts_used'] = launches
        report['prior_attempts'] = actual_prior
    expected = {'report': report, 'archive': {}}
    values = {
        **{k_path: (audit if i == len(agent_keys) - 1 else raw_attempts[i]) for i, k_path in enumerate(agent_keys)},
        'function/prismTapeoutGate/1': expected,
    }
    fields(entries, values, 'review journal')
    if (canonical(result) != canonical(expected) or any(
            entries[k]['path'] != k or canonical(entries[k]['value']) != canonical(v) for k, v in values.items())):
        raise ValueError('different Work review output')
    execution = {'model': model, 'run': run.name, 'session': run.parent.parent.name,
                 'request_sha256': request_sha, 'records_sha256': digest(file_hashes(raw))}
    if chip_models is not None:
        return {'audit': audit, 'execution': execution}
    return {'subject_sha256': data['facts']['subject_sha256'], 'facts_sha256': data['facts_sha256'],
            'check': 'review', 'result': 'Fail' if audit['verdict'] == 'VETO' else 'Pass',
            'audit': audit, 'execution': execution,
            'evidence_sha256': assurance.review_binding(audit, data['facts_sha256'], execution)}


def _selection(folder):
    """Only the locked Gatekeeper directory can select a run. No path from a candidate or agent."""
    if safe_path(folder, 'hg2/reviewer.pending').exists():
        raise ValueError('incomplete Work review selection')
    private = safe_path(folder, 'hg2/reviewer.json')
    for path in (private.parent, private):
        info = path.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError('expected private Work review selection')
    raw = read_file(private)
    selected = parse_json(raw)
    fields(selected, ('run', 'records_sha256'), 'protected Work review selection')
    hex_digest(selected['records_sha256'], 'selected review')
    if canonical(selected) != raw or not isinstance(selected['run'], str):
        raise ValueError('invalid Work review selection')
    return selected


def _records(run, controller):
    if controller <= 0 or controller == os.geteuid() or os.geteuid() == 0:
        raise ValueError('expected a distinct Pi Controller and original run')
    return intake.controller_records(run, controller)


def verified_run(root, inputs, selected):
    data = request(**{k: inputs[k] for k in ('candidate', 'build', 'tile', 'receipts')})
    run = Path(selected['run'])
    require_external(root, run)
    uid = gate_card.controller_uid()
    raw = _records(run, uid)
    if digest(file_hashes(raw)) != selected['records_sha256']:
        raise ValueError('different selected Work review records')
    try:
        row = _inspect(root, run, data, raw)
    except (IndexError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError('malformed Work review records') from exc
    if _records(run, uid) != raw:
        raise ValueError('Work review changed during intake')
    return row


def observe(root, folder, inputs):
    """Load the original five records afresh at every signature and release boundary."""
    selected = _selection(folder)
    row = verified_run(root, inputs, selected)
    if _selection(folder) != selected:
        raise ValueError('Work review selection changed during intake')
    return row
