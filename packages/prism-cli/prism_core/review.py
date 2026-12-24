"""Machine review of a single snapshot; no credentials, model calls or human authority."""
from .analysis import AUDIT, EDV, NARRATIVE, text, validate_audit
from .atomic import BUDGET, interface_limits, margins_for
from .budget import CHECK, initial_budget, summarize
from .canonical import digest, fields
from .dag import G1
from .knowledge import adjudicate, compile_history, extract, scope_key
from .merkle import evaluate_nodes

HG1 = 'hg1_skeleton'
HG2 = 'hg2_tapeout'
DISTILL = 'distill_epoch'


def _trace_failures(trace, threshold):
    drive, enable, output = trace['frontend_mv'], trace['enable'], trace['output_mv']
    if (trace['level'] != 'L1' or trace['corner'] != 'tt' or len(drive) < 2 or len(drive) != len(output)
            or any(type(v) is not int or v < 0 for v in drive + output + enable)
            or enable != [int(v >= threshold) for v in drive] or enable[0] or not enable[-1]
            or output[-1] < threshold or any(v for v, e in zip(output, enable) if not e)):
        return ['l1_signal_path']
    return [] if trace['netlist_match'] is True else ['l1_netlist_mismatch']


def machine_facts(gate, nodes, snapshot, history, plan, floorplan, packets, trace, *, ci_sha, expirations):
    if gate not in (HG1, HG2, DISTILL):
        raise ValueError('unknown review gate')
    states = evaluate_nodes(nodes, snapshot, history)['nodes']
    spec = interface_limits(snapshot['nodes']['C_if']['ports']['spec'])
    works = [n for n in nodes if n.kind == 'Work']
    environment = compile_history(snapshot, states, plan, packets, floorplan, expirations=expirations)
    estimates = environment['estimates'] if gate == HG1 else plan['estimates']
    # Compare HG2 against the calibrated HG1 forecast. Ratios for subsequent Epochs still use
    # the uncalibrated plan as denominator, so the multiplier is not applied cumulatively.
    initial = initial_budget(plan, environment['estimates'])
    blockers, margins, evidence = [], [], {}
    for node in works:
        key = node.id
        state = states[key]
        if state['status'] != 'Valid' or not state['unlocked'] or node.level != 'L3':
            continue
        receipt = history['records'][key]
        data = receipt['evidence']
        record = data['measurement']
        evidence[key] = {'commit_sha': data['commit_sha'], 'receipt_sha256': receipt['evidence_sha256'],
                         'measured': data['budget'], 'scope_sha256': scope_key(snapshot, state, floorplan),
                         'design_sha256': data['build']['design_sha256'], 'raw_sha256': record['raw_sha256'],
                         'corners': record['corners']}
        margins.extend(margins_for(key, {**record, 'budget': data['budget']}, spec, plan['allocations'][key]))
    measured = gate != HG1 and states['C_budget']['status'] == 'Valid'
    budget = summarize(nodes, snapshot, history, plan, states) if measured else initial
    closure = (measured and len(evidence) == len(works) and budget['check'] == 'Pass' and not budget['flags']
               and states[CHECK]['status'] == 'Valid' and states[G1]['frozen']
               and all(s['status'] == 'Valid' and s['unlocked'] for s in states.values()))
    if gate == HG1:
        blockers.extend(initial['flags'])
        blockers.extend(_trace_failures(trace, spec['min_final_mv']))
        if states[G1]['frozen'] or any(node.id in history['records'] for node in works):
            blockers.append('phase0_already_closed')
    elif gate == DISTILL:
        if not evidence:
            blockers.append('no_valid_full_measurements')
    else:
        blockers.extend(budget['flags'])
        blockers.extend(f'{key}:{s["status"]}' for key, s in states.items() if s['status'] != 'Valid')
        blockers.extend(f'locked:{key}' for key, s in states.items() if not s['unlocked'])
        blockers.extend(f'not_l3:{n.id}' for n in works if n.level != 'L3')
        if not states[G1]['frozen']:
            blockers.append('g1_not_frozen')
        if not closure:
            blockers.append('incomplete_measured_closure')
    baseline = environment['mock_baseline']
    comparison = relation = None
    if baseline and closure:
        comparison = {k: budget['forecast'][k]['used_ceil'] - baseline[k] for k in BUDGET}
        # These four Mock metrics are costs. Trade-offs are never treated as an automatic upgrade.
        better = any(value < 0 for value in comparison.values())
        worse = any(value > 0 for value in comparison.values())
        relation = {(True, True): 'tradeoff', (True, False): 'improved',
                    (False, True): 'regressed', (False, False): 'equal'}[better, worse]
    watchlist = [{'id': f'{n.id}:all_corners', 'status': 'closed' if gate != HG1 and n.id in evidence else 'open'}
                 for n in works]
    watchlist += [{'id': 'physical_pex_and_coupling', 'status': 'open'},
                  {'id': 'power_clock_and_noise_correlation', 'status': 'open'}]
    return {'schema': 'prism.machine-facts/v1', 'gate_type': gate, 'domain': 'mock', 'ci_sha': ci_sha,
            **{k: snapshot[k] for k in ('epoch', 'commit_sha', 'undine_lock_hash', 'recipe_sha256')},
            'states': {k: {f: s[f] for f in ('status', 'frozen', 'unlocked', 'reasons')} for k, s in states.items()},
            'interface': spec, 'floorplan': floorplan, 'estimates': estimates, 'allocations': plan['allocations'],
            'limits': plan['total'], 'budget': budget, 'initial_forecast': initial['forecast'],
            'environment': environment, 'l1_trace': trace, 'l1_trace_sha256': digest(trace) if trace else None,
            'evidence': evidence, 'measured_closure': closure,
            'margins': sorted(margins, key=lambda r: (r['margin_ppm'], r['constraint']))[:5],
            'watchlist': watchlist, 'waivers': [],
            'ratchet': {'champion': None, 'mock_delta': comparison, 'mock_relation': relation},
            'official_blockers': ['mock_domain', 'no_authenticated_external_ci', 'no_physical_signoff'],
            'blockers': sorted(set(blockers)), 'can_tapeout': False, 'can_checkpoint': False,
            'can_transition': False, 'can_promote': False}


def review_result(facts, submission=None):
    gate = facts['gate_type']
    if facts['domain'] == 'undine' and gate == HG1:
        from .l1 import validate_tags
        validate_tags(facts, 'facts')
    elif (facts['domain'] != 'mock' or facts.get('schema') != 'prism.machine-facts/v1'
          or gate not in (HG1, HG2, DISTILL)):
        raise ValueError('unsupported review domain or gate')
    report = {'schema': 'prism.workflow/v1', 'domain': facts['domain'], 'gate_type': gate, 'facts': facts,
              'facts_sha256': digest(facts), 'status': 'blocked' if facts['blockers'] else 'ready_for_review',
              'can_checkpoint': False, 'can_promote': False, 'can_tapeout': False, 'can_transition': False}
    packet = extract(facts) if gate != HG1 and not facts['blockers'] else None
    if submission is None:
        if not facts['blockers']:
            report['schemas'] = {**(EDV if gate != HG1 else {}),
                                 **({'audit': AUDIT, 'narrative': NARRATIVE} if gate != DISTILL else {})}
        if packet:
            report['extraction'] = packet
        return report
    required = {'facts_sha256'}
    if gate != DISTILL:
        required.update(('narrative', 'audit'))
    if gate != HG1:
        required.add('edv')
    fields(submission, required, 'workflow submission')
    if facts['blockers'] or submission['facts_sha256'] != report['facts_sha256']:
        raise ValueError('blocked or changed review snapshot')
    if packet:
        knowledge, rejected = adjudicate(packet, submission['edv'], facts['environment']['active_deltas'])
        if any(d['id'] in facts['environment']['expired'] for d in knowledge['packet']['deltas']):
            raise ValueError('expired Delta ID cannot be reused')
        report.update(knowledge=knowledge, vetoed=rejected, status='mock_draft')
    if gate != DISTILL:
        fields(submission['narrative'], NARRATIVE['required'], 'design rationale')
        for key, value in submission['narrative'].items():
            text(value, key)
        validate_audit(submission['audit'])
        report.update(audit=submission['audit'], narrative=submission['narrative'],
                      status='vetoed' if submission['audit']['verdict'] == 'VETO' else 'pending_external_ci')
    report['submission_sha256'] = digest(submission)
    return report
