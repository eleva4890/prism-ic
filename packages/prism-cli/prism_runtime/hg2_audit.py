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


def _inspect(root, run, data, raw, *, chip_models=None):
    state = parse_metadata(raw['state.json'])
    snapshot = parse_json(raw['snapshot.json'])
    journal = parse_json(raw['journal.json'])
    result = parse_json(raw['result.json'])
    intake.foreground(state, snapshot, journal, root, run)
    models = MODELS if chip_models is None else chip_models
    model = assurance.independent_reviewer(models)
    request_sha = digest(data)

    # Proposal 2 (K-117): Granular diagnostics naming exact condition, expected, and actual values.
    if raw['workflow.js'] != WRAPPER.encode() or snapshot['script'] != WRAPPER:
        raise ValueError('unexpected foreground Work review [workflow_wrapper]: wrapper script mismatch')
    if state['workflowName'] != 'tapeout-gate' or snapshot['metadata']['name'] != state['workflowName']:
        raise ValueError(
            f'unexpected foreground Work review [workflow_name]: expected tapeout-gate, actual {state.get("workflowName")!r}'
        )
    if 'parentRunId' in state or 'retry' in state:
        raise ValueError('unexpected foreground Work review [standalone_run]: parentRunId or retry present')
    if snapshot['args'] != {'work_review_sha256': request_sha}:
        raise ValueError(
            f'unexpected foreground Work review [request_sha256]: expected {request_sha}, actual {snapshot.get("args")!r}'
        )
    if snapshot['modelAliases'] != models or snapshot['settings']['modelAliases'] != models:
        raise ValueError('unexpected foreground Work review [model_aliases]: aliases differ from pinned models')
    # Pi omits scriptCalls until its first script tool or shell call.
    if snapshot['tools'] != []:
        raise ValueError(
            f'unexpected foreground Work review [foreground_tools]: expected [] (start Pi with --tools workflow), actual {snapshot["tools"]!r}'
        )
    if state.get('scriptCalls', []) != []:
        raise ValueError(
            f'unexpected foreground Work review [script_calls]: expected [], actual {state.get("scriptCalls")!r}'
        )

    raw_budget_snap = snapshot.get('budget')
    raw_budget_state = state.get('budget')
    if canonical(raw_budget_snap) != canonical(raw_budget_state):
        raise ValueError('unexpected foreground Work review [agent_budget]: snapshot and state budgets differ')
    budget_hard = raw_budget_state.get('agentLaunches', {}).get('hard') if isinstance(raw_budget_state, dict) else None
    allowed_budgets = (1,) if chip_models is None else (1, 3)
    if (
        type(budget_hard) is not int
        or budget_hard not in allowed_budgets
        or canonical(raw_budget_state) != canonical({'agentLaunches': {'hard': budget_hard}})
    ):
        raise ValueError(
            f'unexpected foreground Work review [agent_budget]: expected hard in {allowed_budgets}, actual {raw_budget_state!r}'
        )

    launches = state['usage']['agentLaunches']
    if type(launches) is not int or not (1 <= launches <= budget_hard):
        raise ValueError(
            f'unexpected foreground Work review [agent_launches]: expected 1..{budget_hard}, actual {launches!r}'
        )
    agents = state['agents']
    if not isinstance(agents, list) or len(agents) != launches:
        raise ValueError(
            f'unexpected foreground Work review [agents_count]: expected {launches}, actual {len(agents) if isinstance(agents, list) else type(agents).__name__}'
        )
    sessions_all = state['agentSessions']
    if not isinstance(sessions_all, list) or len(sessions_all) != launches:
        raise ValueError(
            f'unexpected foreground Work review [agent_sessions]: expected {launches} sessions, actual {len(sessions_all) if isinstance(sessions_all, list) else type(sessions_all).__name__}'
        )

    entries = journal['completed']
    agent_keys: list[str] = []
    raw_attempts: list[dict] = []
    seen_sessions: list[dict] = []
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
        if idx == 0:
            instruction, separator, payload_txt = agent['prompt'].partition('\n')
        else:
            instruction, separator, payload_txt = agent['prompt'].rpartition('\n')
        if not separator or not payload_txt.startswith('{') or '\n' in payload_txt:
            raise ValueError(f'different reviewer prompt or measurement on attempt {idx + 1}')
        parsed_prompt_data = parse_json(payload_txt.encode())
        if idx == 0:
            if instruction != expected_instruction or canonical(parsed_prompt_data) != canonical(data['facts']):
                raise ValueError('different reviewer prompt or measurement')
        else:
            if not instruction.startswith(expected_instruction + '\n'):
                raise ValueError(f'different reviewer repair instruction on attempt {idx + 1}')
            if (
                not isinstance(parsed_prompt_data, dict)
                or parsed_prompt_data.get('facts_sha256') != data['facts_sha256']
                or canonical(parsed_prompt_data.get('facts')) != canonical(data['facts'])
                or parsed_prompt_data.get('repair_attempt') != idx
                or canonical(parsed_prompt_data.get('previous_response')) != canonical(raw_attempts[idx - 1])
            ):
                raise ValueError(f'unbound reviewer repair prompt on attempt {idx + 1}')
        agent_keys.append(key)
        raw_attempts.append(entries[key]['value'])

    if set(snapshot['agentConfigurations']) != set(agent_keys):
        raise ValueError('unexpected Work reviewer [agent_configs]: mismatch against executed agents')
    if canonical(sessions_all) != canonical(seen_sessions):
        raise ValueError('unexpected Work reviewer [sessions_mismatch]')

    audit = result['report']['audit']
    if chip_models is None:
        validate_audit(audit)
    else:
        from prism_core.hg2_dossier import validate_reviewer_audit, verify_hg2_audit_repair_invariance
        from prism_core.schemas import validate_structured_output
        validate_reviewer_audit(audit, models, data['facts']['layer0'])
        verify_hg2_audit_repair_invariance(
            raw_attempts,
            audit,
            expected_reviewer=model,
            layer0=data['facts']['layer0'],
            is_valid_attempt=lambda cand: (
                isinstance(cand, dict)
                and validate_structured_output(
                    'hg2_reviewer_audit', cand, models=models, layer0=data['facts']['layer0'],
                )['valid']
            ),
        )
    kind = 'prism.work-review-result/v1' if chip_models is None else 'prism.chip-review-result/v1'
    report: dict = {'schema': kind, 'request_sha256': request_sha,
                    'facts_sha256': data['facts_sha256'], 'audit': audit}
    if launches > 1:
        actual_prior = result['report'].get('prior_attempts')
        if (
            result['report'].get('attempts_used') != launches
            or not isinstance(actual_prior, list)
            or len(actual_prior) != launches - 1
            or any(
                not isinstance(item, dict) or canonical(item.get('response')) != canonical(raw_attempts[i])
                for i, item in enumerate(actual_prior)
            )
        ):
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
