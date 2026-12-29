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
    if (raw['workflow.js'] != WRAPPER.encode() or snapshot['script'] != WRAPPER
            or state['workflowName'] != 'tapeout-gate' or snapshot['metadata']['name'] != state['workflowName']
            or 'parentRunId' in state or 'retry' in state
            or snapshot['args'] != {'work_review_sha256': request_sha}
            or snapshot['modelAliases'] != models or snapshot['settings']['modelAliases'] != models
            # Pi omits scriptCalls until its first script tool or shell call.
            or snapshot['tools'] != [] or state.get('scriptCalls', []) != []
            or any(canonical(doc['budget']) != canonical({'agentLaunches': {'hard': 1}}) for doc in (snapshot, state))
            or canonical(state['usage']['agentLaunches']) != b'1'):
        raise ValueError('unexpected foreground Work review')
    agent, = state['agents']
    key = intake.checked_agent(state, snapshot, agent, models, 'prism-reviewer')
    instruction, separator, payload = agent['prompt'].partition('\n')
    expected_instruction = assurance.INSTRUCTION if chip_models is None else data['instruction']
    if (not separator or instruction != expected_instruction or not payload.startswith('{') or '\n' in payload
            or canonical(parse_json(payload.encode())) != canonical(data['facts'])):
        raise ValueError('different reviewer prompt or measurement')
    attempt = agent['attemptDetails'][0]
    session = attempt['session']
    if (agent['label'] != LABEL or set(snapshot['agentConfigurations']) != {key}
            or attempt.get('error') is not None or session['transport'] != attempt['transport']
            or not isinstance(session['sessionId'], str) or not session['sessionId'].strip()
            or canonical(state['agentSessions']) != canonical([session])):
        raise ValueError('unexpected Work reviewer')
    audit = result['report']['audit']
    if chip_models is None:
        validate_audit(audit)
    else:
        from prism_core.hg2_dossier import validate_reviewer_audit
        validate_reviewer_audit(audit, models, data['facts']['layer0'])
    kind = 'prism.work-review-result/v1' if chip_models is None else 'prism.chip-review-result/v1'
    expected = {'report': {'schema': kind, 'request_sha256': request_sha,
                           'facts_sha256': data['facts_sha256'], 'audit': audit}, 'archive': {}}
    entries = journal['completed']
    values = {key: audit, 'function/prismTapeoutGate/1': expected}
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
