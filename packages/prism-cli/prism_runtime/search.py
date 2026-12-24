"""Reproject pinned failed turns only for feedback; independently remeasure every selection."""
from adapters import mock
from prism_core.analysis import AUDIT, TEXT, obj
from prism_core.budget import eco_event
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest
from prism_core.review import DISTILL
from prism_core.search import (ANCHORS, MAX_ATTEMPTS, charter_schema, fast_abort, lane_status,
                               proposal_schema, select, validate_charter, validate_proposal)
from .brief import work_brief
from .documents import parse_json
from .gate import verify_work
from .git_snapshot import Revision, Source, git
from .reviews import review_project
from .trials import Trial


def _prepare(root, node, base, ci_sha, *, revision=None):
    source = Source.open(root, base) if revision is None else Revision.at(root, revision, base=base)
    inputs = parse_json(source.original_file('governance/inputs.json'))
    fields(inputs, {'epoch', 'ports'}, 'mock inputs')
    epoch = inputs['epoch']
    facts = review_project(root, DISTILL, epoch, ci_sha=ci_sha, revision=revision)['facts']
    report, files, _ = verify_work(source, node, waveform=False, check_history=False)
    build = parse_json(files['BuildSpec.json'])
    views = build['views']
    inputs = source.capture((views['dut'],), fast=False)
    environment = facts['environment']
    context = {'schema': 'prism.search-context/v2', 'domain': 'mock', 'can_promote': False,
               'stage1': report, 'build': build, 'ci_sha': facts['ci_sha'],
               'measurement': parse_json(files['EvidenceRecord.json']),
               'dut': parse_json(inputs[views['dut']]), 'tb': parse_json(inputs[views['tb']]),
               'topologies': mock.TOPOLOGIES, 'sizing': mock.SIZING, 'anchors': list(ANCHORS), 'max_attempts': MAX_ATTEMPTS,
               'parameters': mock.PARAMETERS, 'fast_metric': mock.FAST_LIMIT[0], 'max_fast_value': mock.FAST_LIMIT[1],
               'active_deltas': [d for d in environment['active_deltas'] if d['scope'] == node]}
    if source.capture((views['dut'],), fast=False) != inputs or facts['commit_sha'] != source.head:
        raise ValueError('snapshot changed during preparation')
    return source, context


def _binding(context, charter, proposals):
    return digest({'context': digest(context), 'charter': digest(charter), 'turns': proposals})


def _job(trial, node, *, fast=False, final_attempt=False, saved=None, capture=None):
    mode = 'fast' if fast else 'full'
    raw = None
    if saved is not None:
        if not isinstance(saved, dict) or mode not in saved:
            raise ValueError('missing prior trace')
        raw = canonical(saved[mode])
    gate, bundle, audit = verify_work(trial, node, fast=fast, final_attempt=final_attempt, waveform=False,
                                      trace=raw, check_history=False)
    if capture is not None:
        capture[mode] = parse_json(bundle['trace.json'])
    result = {'gate': gate, 'measurement': parse_json(bundle['EvidenceRecord.json']),
              'build': parse_json(bundle['BuildSpec.json'])}
    if audit is not None:
        result['budget_audit'] = audit
    return result


def _lane(source, context, charter, strategy, proposals, *, replay=None, traces=None):
    attempts: list[dict] = []
    if not isinstance(proposals, list) or not 1 <= len(proposals) <= MAX_ATTEMPTS:
        raise ValueError('expected bounded proposal history')
    node = context['build']['node']
    dut = context['build']['views']['dut']
    metric = context['fast_metric']
    seen: set[str] = set()
    status = 'retry'
    for index, item in enumerate(proposals):
        if status != 'retry':
            raise ValueError('proposal after stop condition')
        validate_proposal(strategy, item)
        attempt = {'proposal': item}
        if 'infeasible_report' not in item:
            candidate = mock.materialize(context['dut'], item)
            design_hash = digest(candidate)
            if design_hash in seen:
                raise ValueError('repeated proposal')
            seen.add(design_hash)
            revision = None if replay is None else commit_sha(replay[index].get('commit_sha'))
            binding = _binding(context, charter, proposals[:index+1])
            trial = Trial.open(source, dut, canonical(candidate), binding, revision=revision)
            attempt['commit_sha'] = trial.head
            saved = None
            capture: dict | None = None
            if traces is not None:
                if index < len(traces):
                    saved = traces[index]
                else:
                    capture = {}
                    traces.append(capture)
            attempt['fast'] = _job(trial, node, fast=True, saved=saved, capture=capture)
            fast = attempt['fast']['gate']
            if fast['result'] == 'Pass' and not fast_abort(strategy, fast, metric):
                final = index + 1 == strategy['early_abort_criteria']['max_attempts']
                attempt['full'] = _job(trial, node, final_attempt=final, saved=saved, capture=capture)
        attempts.append(attempt)
        status = lane_status(strategy, attempts, metric)
    return {'topology_class': strategy['topology_class'], 'attempts': attempts, 'status': status}


def _exhaustion(source, context, charter, lanes, result):
    """A failed lane is not a failed search. Never promote a trial DUT through an ECO."""
    if result['status'] != 'exhausted':
        return None
    # Only a measured terminal budget shortfall can trigger the outer manager.
    candidates = {}
    plans = set()
    pair_limit_event = None
    for lane in lanes:
        audit = lane['attempts'][-1].get('full', {}).get('budget_audit')
        if lane['status'] == 'exhausted' and audit and audit['exhausted']:
            plans.add(audit['budget_sha256'])
            trial = audit['exhausted']
            signal = next((s for s in audit['eco'] if s['receiver'] == trial['node']), None)
            event = eco_event(audit, exhausted=True)
            if event and event['route'] == 'pair_limit_review' and signal is None:
                pair_limit_event = event
            elif signal is None:
                raise ValueError('exhausted trial lacks an ECO signal')
            candidates[lane['topology_class']] = {'commit_sha': audit['commit_sha'], 'audit_sha256': digest(audit),
                                                   'trial': trial, 'signal': signal}
    if not candidates:
        return None
    if len(plans) != 1:
        raise ValueError('different budget versions across trials')
    node = context['build']['node']
    stage = context['stage1']
    # Keep the minimum needed to reconstruct every trial. No raw data, AI conversation or cached verdicts.
    proof = {'launch_sha': source.head, 'base_sha': source.base, 'node': node, 'ci_sha': context['ci_sha'],
             'selection_sha256': result['selection_sha256'], 'charter': charter,
             'turns': {lane['topology_class']: [{k: a[k] for k in ('proposal', 'commit_sha') if k in a}
                                                for a in lane['attempts']] for lane in lanes}}
    if stage['failures'] and all(f.startswith('budget:') for f in stage['failures']):
        check, _, audit = verify_work(source, node, exhausted=True, waveform=False, check_history=False)
        if check != stage:
            raise ValueError('changed Stage 1 measurement')
        event = eco_event(audit, exhausted=True)
    elif pair_limit_event is not None:
        event = pair_limit_event
    else:
        # A failed electrical HEAD is never the receiver of a trial's transfer.
        advice = {'selection_sha256': result['selection_sha256'], 'epoch': context['build']['epoch'],
                  'commit_sha': source.head, 'budget_sha256': plans.pop(),
                  'candidates': candidates}
        event = {'trigger': 'search_exhausted', 'route': 'trial_advice', 'level': None,
                 'can_checkpoint': False, 'can_apply_eco': False, 'human_review_required': True,
                 'audit': advice, 'audit_sha256': digest(advice),
                 'schemas': {'proposal': obj(donor={'type': 'null'}, reason=TEXT)}}
    return {**event, 'proof': proof, 'budget_candidates': candidates}


def replay_exhaustion(root, launch, ci_sha, proof):
    """Rebuild the complete failed search at its immutable parent, even from a later CI merge."""
    fields(proof, {'launch_sha', 'base_sha', 'node', 'ci_sha', 'selection_sha256', 'charter', 'turns'}, 'ECO proof')
    if proof['launch_sha'] != launch or proof['ci_sha'] != ci_sha:
        raise ValueError('ECO snapshot or CI pin changed')
    source, ctx = _prepare(root, proof['node'], commit_sha(proof['base_sha']), commit_sha(ci_sha), revision=launch)
    charter = proof['charter']
    strategies = validate_charter(charter, ctx['topologies'], ctx['parameters'], ctx['max_fast_value'])
    fields(proof['turns'], strategies, 'ECO lanes')
    lanes = []
    for key, strategy in sorted(strategies.items()):
        turns = proof['turns'][key]
        if not isinstance(turns, list) or not all(isinstance(a, dict) for a in turns):
            raise ValueError('invalid ECO turns')
        lane = _lane(source, ctx, charter, strategy, [a.get('proposal') for a in turns], replay=turns)
        if lane['status'] == 'retry':
            raise ValueError('unfinished ECO lane')
        lanes.append(lane)
    event = _exhaustion(source, ctx, charter, lanes, select(digest(ctx), charter, lanes))
    if not event or digest(event['proof']) != digest(proof):
        raise ValueError('no matching exhausted search for this DUT')
    return event


def _selection(source, context, request, strategies):
    candidates = request['lanes']
    fields(candidates, strategies, 'candidate lanes')
    lanes = []
    for key, strategy in sorted(strategies.items()):
        lane = candidates[key]
        fields(lane, {'topology_class', 'attempts', 'status'}, 'lane')
        attempts = lane['attempts']
        if not isinstance(attempts, list) or not all(isinstance(a, dict) for a in attempts):
            raise ValueError('invalid trial records')
        actual = _lane(source, context, request['charter'], strategy, [a.get('proposal') for a in attempts], replay=attempts)
        if actual['status'] == 'retry' or digest(actual) != digest(lane):
            raise ValueError('unfinished lane or trial differs from replay')
        lanes.append(actual)
    result = select(digest(context), request['charter'], lanes, request.get('audit'))
    event = _exhaustion(source, context, request['charter'], lanes, result)
    if event:
        result['eco_event'] = event
    if result['winner']:
        best = result['winner']
        gate = candidates[best['topology_class']]['attempts'][-1]['full']['gate']
        if 'eco_event' in gate:
            result['eco_event'] = gate['eco_event']
        view = context['build']['views']['dut']
        result['design'] = parse_json(git(source.root, 'cat-file', 'blob', f"{best['commit_sha']}:{view}"))
        result['brief'] = work_brief(context, result, candidates)
    return result


def _try(source, context, request, strategy, retry_sha):
    # The pin is held by the orchestrator, not supplied by the Builder. A continuation
    # can only cover a failed prefix. No selection or branch operation accepts it.
    proposals = request['proposals']
    if not isinstance(proposals, list) or not 1 <= len(proposals) <= MAX_ATTEMPTS:
        raise ValueError('expected bounded proposal history')
    traces = []
    if len(proposals) > 1:
        saved = request.get('retry')
        fields(saved, {'binding', 'traces'}, 'retry')
        if (digest(saved) != hex_digest(retry_sha, 'previous retry')
                or saved['binding'] != _binding(context, request['charter'], proposals[:-1])
                or not isinstance(saved['traces'], list) or len(saved['traces']) != len(proposals) - 1
                or not all(isinstance(t, dict) for t in saved['traces'])):
            raise ValueError('retry evidence mismatch')
        traces = list(saved['traces'])
    elif retry_sha is not None:
        raise ValueError('unexpected previous retry')
    lane = _lane(source, context, request['charter'], strategy, proposals, traces=traces)
    result = {'lane': lane}
    if lane['status'] == 'retry':
        retry = {'binding': _binding(context, request['charter'], proposals), 'traces': traces}
        result.update(retry=retry, retry_sha256=digest(retry))
    return result


def search(root, node, base, ci_sha, operation, request=None, *, retry_sha=None):
    source, context = _prepare(root, node, base, commit_sha(ci_sha))
    key = digest(context)
    if operation == 'prepare' and request is None:
        schema = charter_schema(context['topologies'], context['parameters'], context['max_fast_value'])
        return {'context': context, 'context_sha256': key, 'schemas': {'charter': schema, 'audit': AUDIT}}
    required = {'context_sha256', 'charter'}
    if operation == 'try-design':
        required.update(('topology_class', 'proposals'))
        if retry_sha is not None:
            required.add('retry')
    elif operation == 'select-winner':
        required.add('lanes')
        if isinstance(request, dict) and 'audit' in request:
            required.add('audit')
            if request['audit'] is None:
                raise ValueError('expected bound audit')
    elif operation != 'prepare':
        raise ValueError('unknown search operation')
    fields(request, required, 'search request')
    if context['stage1']['result'] != 'Fail' or request['context_sha256'] != key:
        raise ValueError('Stage 2 requires the same full failed Stage 1 snapshot')
    strategies = validate_charter(request['charter'], context['topologies'], context['parameters'], context['max_fast_value'])
    if operation == 'prepare':
        result = {'charter': request['charter'], 'strategies': strategies,
                  'schemas': {k: proposal_schema(v) for k, v in strategies.items()}}
    elif operation == 'try-design':
        lane = request['topology_class']
        if not isinstance(lane, str) or lane not in strategies:
            raise ValueError('unassigned lane')
        result = _try(source, context, request, strategies[lane], retry_sha)
    else:
        result = _selection(source, context, request, strategies)
    source.capture((context['build']['views']['dut'],), fast=False)
    return {**result, 'context_sha256': key, 'domain': 'mock', 'can_promote': False, 'charter_sha256': digest(request['charter'])}
