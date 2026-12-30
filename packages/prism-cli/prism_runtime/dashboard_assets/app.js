'use strict';
const $ = id => document.getElementById(id);
const make = (tag, text, cls) => {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (cls) element.className = cls;
  return element;
};
const token = location.hash.slice(1) || sessionStorage.getItem('prism');
if (location.hash) {
  sessionStorage.setItem('prism', token);
  history.replaceState(null, '', '/');
}
const WORK_BY_PROFILE = {
  mock: ['W_frontend', 'W_qualifier'],
  'dac4-tran/v1': ['W_dac'],
  'sensor-dc/v1': ['W_analog', 'W_digital'],
};
const INTEGRATION_BY_PROFILE = {
  mock: ui('ui.integration_and_physical_checks'),
  'dac4-tran/v1': ui('ui.i_dac_integration'),
  'sensor-dc/v1': ui('ui.i_sensor_integration'),
};
const PROFILE_LABEL = {
  mock: ui('ui.mock_dag_g_w_frontend_w'),
  'dac4-tran/v1': 'SKY130A DAC DAG · G1 → W_dac → A_budget_check / I_dac → HG2',
  'sensor-dc/v1': 'SG13G2 Sensor DAG · G1 → [W_analog, W_digital] → A_budget_check / I_sensor → HG2',
};
const NODE_INFO = {
  interview: ['Optional', 'Interview', ui('ui.specify_requirements_essential_conditions_are_still')],
  ralplan: [ui('ui.required_for_hg'), 'Ralplan', ui('ui.planning_mechanical_checks_challenge_and_independent')],
  skeleton: ['G1', 'Walking Skeleton', ui('ui.l_checks_specifications_interfaces_testbenches_and')],
  hg1: ['Gate', 'HG1', ui('ui.independent_ci_a_human_decision_and')],
  freeze: ['Lock', 'G1 Freeze', ui('ui.match_the_approved_merge_to_the')],
  budget: ['Check', 'A_budget_check', ui('ui.reconcile_all_work_budgets_a_pass')],
  physical: ['Integ', ui('ui.integration_and_physical_checks'), ui('ui.after_work_outputs_and_budget_checks')],
  hg2: ['Gate', 'HG2', ui('ui.final_review_of_budget_and_integration')],
  tapeout: ['Ship', 'can_tapeout', ui('ui.this_release_grants_no_submission_authority')],
  edv: ['Branch', ui('ui.edv_branch'), ui('ui.a_nextepoch_decision_captures_findings_for')],
};
function resolveProfileKey(data) {
  if (!data) return 'chip';
  if (data.mode === 'chip' || data.profile === 'prism.chip-dag-status/v1') return 'chip';
  if (data.profile in WORK_BY_PROFILE) return data.profile;
  return data.mode === 'mock' ? 'mock' : (data.mode === 'undine' ? 'dac4-tran/v1' : 'chip');
}
function hasPreHg1DagNodes(data) {
  return Boolean(
    data && (
      data.mode === 'chip' ||
      data.pre_hg1_pipeline ||
      data.pre_hg1_summary ||
      data.ralplan_iterations ||
      data.interview_detail ||
      data.states?.interview ||
      data.states?.ralplan
    )
  );
}
function dagSpec(profile) {
  const works = (view && Array.isArray(view.work_nodes) && view.work_nodes.length)
    ? view.work_nodes
    : (WORK_BY_PROFILE[profile] || ['W_core']);
  const waves = (view && Array.isArray(view.work_waves) && view.work_waves.length)
    ? view.work_waves : [works];
  const critSet = new Set((view && Array.isArray(view.critical_path_works)) ? view.critical_path_works : []);
  const integTitle = (view && view.integration_label) || INTEGRATION_BY_PROFILE[profile] || ui('ui.i_top_integration');
  const showPre = hasPreHg1DagNodes(view);
  const colOff = showPre ? 2 : 0;
  const workNodes = [];
  waves.forEach((wave, wIdx) => {
    wave.forEach((name, idx) => {
      const isCrit = critSet.has(name);
      const baseKind = waves.length > 1 ? `Wave ${wIdx + 1}` : 'Work';
      workNodes.push({
        id: 'work:' + name, workName: name, col: 4 + colOff + wIdx, row: idx + 1, isCritical: isCrit,
        kind: isCrit ? `${baseKind} · CP` : baseKind, title: name,
        info: name + ui('ui.against_the_contract_at_all_corners') + (isCrit ? ui('ui.critical_path') : '') +
          ui('ui.requires_g_freeze_one_node_or'),
      });
    });
  });
  const baseCol = 4 + colOff + waves.length;
  const preNodes = showPre ? [
    {id: 'interview', col: 1, row: 1, kind: NODE_INFO.interview[0], title: NODE_INFO.interview[1], info: NODE_INFO.interview[2]},
    {id: 'ralplan', col: 2, row: 1, kind: NODE_INFO.ralplan[0], title: NODE_INFO.ralplan[1], info: NODE_INFO.ralplan[2]},
  ] : [];
  const nodes = [
    ...preNodes,
    {id: 'skeleton', col: 1 + colOff, row: 1, kind: NODE_INFO.skeleton[0], title: NODE_INFO.skeleton[1], info: NODE_INFO.skeleton[2]},
    {id: 'hg1', col: 2 + colOff, row: 1, kind: NODE_INFO.hg1[0], title: NODE_INFO.hg1[1], info: NODE_INFO.hg1[2]},
    {id: 'freeze', col: 3 + colOff, row: 1, kind: NODE_INFO.freeze[0], title: NODE_INFO.freeze[1], info: NODE_INFO.freeze[2]},
    ...workNodes,
    {id: 'budget', col: baseCol, row: 1, kind: NODE_INFO.budget[0], title: NODE_INFO.budget[1], info: NODE_INFO.budget[2]},
    {id: 'physical', col: baseCol, row: 2, kind: NODE_INFO.physical[0], title: integTitle, info: NODE_INFO.physical[2]},
    {id: 'hg2', col: baseCol + 1, row: 1, kind: NODE_INFO.hg2[0], title: NODE_INFO.hg2[1], info: NODE_INFO.hg2[2]},
    {id: 'tapeout', col: baseCol + 2, row: 1, kind: NODE_INFO.tapeout[0], title: NODE_INFO.tapeout[1], info: NODE_INFO.tapeout[2]},
    {id: 'edv', col: baseCol + 2, row: 2, kind: NODE_INFO.edv[0], title: NODE_INFO.edv[1], info: NODE_INFO.edv[2]},
  ];
  const waveEdges = [];
  waves[0].forEach(name => waveEdges.push({from: 'freeze', to: 'work:' + name, kind: 'unlock'}));
  for (let wIdx = 1; wIdx < waves.length; wIdx++) {
    for (const prev of waves[wIdx - 1]) {
      for (const cur of waves[wIdx]) {
        waveEdges.push({from: 'work:' + prev, to: 'work:' + cur, kind: 'bind'});
      }
    }
  }
  const leafWave = waves[waves.length - 1];
  const preEdges = showPre ? [
    {from: 'interview', to: 'ralplan', kind: 'bind'},
    {from: 'ralplan', to: 'skeleton', kind: 'bind'},
  ] : [];
  const edges = [
    ...preEdges,
    {from: 'skeleton', to: 'hg1', kind: 'bind'},
    {from: 'hg1', to: 'freeze', kind: 'unlock'},
    ...waveEdges,
    ...works.map(name => ({from: 'work:' + name, to: 'budget', kind: 'bind'})),
    ...leafWave.map(name => ({from: 'work:' + name, to: 'physical', kind: 'bind'})),
    {from: 'budget', to: 'physical', kind: 'unlock'},
    {from: 'budget', to: 'hg2', kind: 'bind'},
    {from: 'physical', to: 'hg2', kind: 'bind'},
    {from: 'hg2', to: 'tapeout', kind: 'unlock'},
    {from: 'hg2', to: 'edv', kind: 'branch'},
  ];
  return {nodes, edges, works, waves, showPre};
}
const labels = {
  pre_hg1: ui('ui.plan_incomplete'), plan_incomplete: ui('ui.plan_incomplete'),
  not_run: ui('ui.not_run'), running: ui('ui.running'), revised: ui('ui.returned'), stopped: ui('ui.stopped'), done: ui('ui.complete'), skipped: ui('ui.skipped_optional'),
  observed: ui('ui.observed'), ready_for_review: ui('ui.ready_for_review'), blocked: ui('ui.stopped'), pending_external_ci: ui('ui.awaiting_ci'),
  vetoed: ui('ui.returned'), ready_for_checkpoint: ui('ui.awaiting_identity_check'), awaiting_human_signature: ui('ui.awaiting_signature'),
  approved_pending_merge: ui('ui.awaiting_merge'), rejected: ui('ui.rejected'), frozen: ui('ui.frozen'), work_released: ui('ui.ready_to_start'),
  measured: ui('ui.nominal_test'), receipt_matched: ui('ui.record_check'), external_matched: ui('ui.external_check'), Unverified: ui('ui.unverified'),
  Unimplemented: ui('ui.unimplemented_controls_run'), ControlsPass: ui('ui.controls_passed'), ControlsFail: ui('ui.controls_failed'),
  Incomplete: ui('ui.incomplete'), Pending: ui('ui.on_hold'), mock_draft: ui('ui.draft'), false: ui('ui.submission_blocked'),
  unfrozen: ui('ui.not_frozen'), Stale: ui('ui.retest_required'), Valid: ui('ui.valid'), Running: ui('ui.running'),
  DryRunPass: ui('ui.dry_run_passed'), DryRunFail: ui('ui.dry_run_failed'), Quarantined: ui('ui.quarantined'),
  Pass: ui('ui.passed'), Fail: ui('ui.failed'), READY_WITH_WAIVERS: ui('ui.waiver_pending'),
  READY_FOR_HUMAN: ui('ui.awaiting_human_decision'), BLOCKED_REVIEWER: ui('ui.reviewer_requested_changes'), BLOCKED_LAYER0: ui('ui.ci_failed'),
  BLOCKED_PENDING_CHECKS: ui('ui.required_checks_pending'), READY_TO_FREEZE: ui('ui.ready_for_freeze_review'),
  READY_WITH_ASSUMPTIONS: ui('ui.confirm_boundary_assumptions'), EXPLORATION_BLOCKED: ui('ui.development_blocked'),
};
const WORKER_ROLE_JA = {
  planner: ui('ui.planner'), challenger: ui('ui.challenger'), critic: ui('ui.reviewer_pre_hg'),
  architect: 'Architect', builder: 'Builder', reviewer: 'Reviewer',
  Planner: ui('ui.planner'), Challenger: ui('ui.challenger'), Critic: ui('ui.reviewer_pre_hg'),
  oracle: 'Oracle', cutoff: 'EarlyCutoff', quarantine: 'Quarantine',
};
function fmtMinSec(sec) {
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m > 0 ? ui('ui.min_s', m, String(r).padStart(2, '0')) : ui('ui.s', r);
}
const metrics = {
  area_um2: [ui('ui.area'), 'µm²'], power_uw: [ui('ui.power'), 'µW'], noise_uv: [ui('ui.noise'), 'µV'],
  i_tx_ua: [ui('ui.tx_current'), 'µA'], static_na: [ui('ui.quiescent_current'), 'nA'], static_nw: [ui('ui.static_power'), 'nW'],
  idd_ua: [ui('ui.supply_current'), 'µA'], iq_ua: [ui('ui.quiescent_current_iq'), 'µA'], power_nw_at_1320mv: [ui('ui.power_v'), 'nW'],
  durationMs: [ui('ui.elapsed'), 'ms'], agentLaunches: [ui('ui.starts'), ui('ui.times_suffix')],
};
const bases = {
  empty: [ui('ui.awaiting_records'), ui('ui.no_data_yet_run_pre_hg')],
  reference: [ui('ui.example_allocation_total_cap'), ui('ui.demo_allocations_only_these_do_not')],
  allocation: [ui('ui.allocation_total_cap'), ui('ui.per_block_allocations_actual_utilization_is')],
  nominal: [ui('ui.nominal_allocation'), ui('ui.static_nominal_values_only_unmeasured_area')],
  trial: [ui('ui.block_result_allocation'), ui('ui.single_work_result_allocations_are_shown')],
  forecast: [ui('ui.estimate_total_cap'), ui('ui.includes_estimates_for_unmeasured_blocks_noise')],
  measured: [ui('ui.measured_total_cap'), ui('ui.aggregated_audit_results_noise_is_combined')],
};
let view, selected, currentProfile, dagButtons = new Map(), currentDag = null, busy = false, sending = false, activeDossier = 'hg1', selectedTraj = -1, targetRole = 'main', benchMode = 'auto', mountedUndineUrl = '', mountedBenchKey = '';
const receipts = new Map();
const statuses = { sending: ui('ui.sending'), queued: ui('ui.awaiting_next_turn'), forwarded: ui('ui.received_by_pi_completion_unconfirmed'),
  expired: ui('ui.expired'), rejected: ui('ui.rejected_on_receipt') };
const agentLabels = { running: ui('ui.running'), waiting_for_child: ui('ui.waiting_for_child'), queued: ui('ui.waiting'), failed: ui('ui.failed_label'),
  completed: ui('ui.complete'), retrying: ui('ui.retry'), paused: ui('ui.paused'), cancelled: ui('ui.cancelled') };
function nodeState(node) {
  if (node.id === 'tapeout') return 'false';
  if (node.id === 'interview') {
    if (view.states?.interview) return view.states.interview;
    if (view.interview_detail) return view.interview_detail.skipped ? 'skipped' : (view.interview_detail.ready_for_ralplan ? 'done' : 'stopped');
    if (view.pre_hg1_summary) return view.pre_hg1_summary.interview_skipped ? 'skipped' : 'done';
    return 'not_run';
  }
  if (node.id === 'ralplan') {
    if (view.states?.ralplan) return view.states.ralplan;
    const st = view.pre_hg1_summary?.ralplan_status;
    if (st === 'REVIEW_COMPLETE') return 'done';
    if (st === 'RUNNING') return 'running';
    if (st === 'REVISE_REQUIRED' || st === 'CRITIC_REJECTED' || st === 'COMMIT_REVISION_REQUIRED') return 'revised';
    if (st === 'MECHANICAL_BLOCKED' || st === 'ESCALATED_INFEASIBLE') return 'stopped';
    return 'not_run';
  }
  if (node.id === 'hg1') {
    const raw = view.states?.hg1;
    const approvedSet = new Set(['frozen', 'READY_TO_FREEZE', 'READY_WITH_ASSUMPTIONS', 'ready_for_review', 'ready_for_checkpoint', 'awaiting_human_signature', 'approved_pending_merge']);
    if (hasPreHg1DagNodes(view) && (!raw || !approvedSet.has(raw))) {
      const consensusOk = view.pre_hg1_summary?.ralplan_status === 'REVIEW_COMPLETE' && view.pre_hg1_summary?.freeze_allowed === true;
      if (!consensusOk) return raw === 'EXPLORATION_BLOCKED' ? 'EXPLORATION_BLOCKED' : 'plan_incomplete';
    }
    return raw;
  }
  if (node.workName) {
    if (view.work && node.workName in view.work) return view.work[node.workName];
    if (view.basis === 'trial' && view.charts?.length === 1 && view.charts[0].label === node.workName) {
      return view.states.work;
    }
    if (currentDag.works.length === 1) return view.states.work;
    return undefined;
  }
  return view.states[node.id];
}
function drawEdges() {
  const container = $('route');
  const svg = container.querySelector('svg.dag-edges');
  if (!svg || !currentDag) return;
  const box = container.getBoundingClientRect();
  if (!box.width || !box.height) return;
  const w = Math.ceil(box.width), h = Math.ceil(box.height);
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.setAttribute('width', String(w));
  svg.setAttribute('height', String(h));
  const ns = 'http://www.w3.org/2000/svg';
  const defs = document.createElementNS(ns, 'defs');
  const addMarker = (id, color) => {
    const m = document.createElementNS(ns, 'marker');
    for (const [k, v] of Object.entries({id, viewBox: '0 0 10 10', refX: '8.5', refY: '5', markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse'})) {
      m.setAttribute(k, v);
    }
    const p = document.createElementNS(ns, 'path');
    p.setAttribute('d', 'M 0 1.5 L 9 5 L 0 8.5 z');
    p.setAttribute('fill', color);
    m.append(p);
    defs.append(m);
  };
  addMarker('arrow-bind', '#5eb9cc');
  addMarker('arrow-unlock', '#f59e0b');
  addMarker('arrow-branch', '#7dd3fc');
  addMarker('arrow-active', '#2dd4bf');
  svg.replaceChildren(defs);
  const vertical = window.matchMedia('(max-width: 780px)').matches;
  for (const edge of currentDag.edges) {
    const a = dagButtons.get(edge.from), b = dagButtons.get(edge.to);
    if (!a || !b) continue;
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    let x1, y1, x2, y2, d;
    const sameRow = Math.abs((ra.top + ra.height / 2) - (rb.top + rb.height / 2)) < 24;
    const sameCol = Math.abs((ra.left + ra.width / 2) - (rb.left + rb.width / 2)) < 24;
    if (!vertical && sameCol) {
      x1 = ra.left + ra.width / 2 - box.left;
      y1 = ra.bottom - box.top;
      x2 = rb.left + rb.width / 2 - box.left;
      y2 = rb.top - box.top;
      d = `M ${x1} ${y1} L ${x2} ${y2}`;
    } else if (vertical && sameRow) {
      x1 = ra.right - box.left;
      y1 = ra.top + ra.height / 2 - box.top;
      x2 = rb.left - box.left;
      y2 = rb.top + rb.height / 2 - box.top;
      d = `M ${x1} ${y1} L ${x2} ${y2}`;
    } else if (!vertical) {
      x1 = ra.right - box.left;
      y1 = ra.top + ra.height / 2 - box.top;
      x2 = rb.left - box.left;
      y2 = rb.top + rb.height / 2 - box.top;
      const mx = (x1 + x2) / 2;
      d = `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
    } else {
      x1 = ra.left + ra.width / 2 - box.left;
      y1 = ra.bottom - box.top;
      x2 = rb.left + rb.width / 2 - box.left;
      y2 = rb.top - box.top;
      const my = (y1 + y2) / 2;
      d = `M ${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2}`;
    }
    const active = selected === edge.from || selected === edge.to;
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', d);
    path.setAttribute('class', `dag-edge ${edge.kind}${active ? ' active' : ''}`);
    path.setAttribute('marker-end', `url(#arrow-${active ? 'active' : edge.kind})`);
    svg.append(path);
  }
}
function stages() {
  const profile = resolveProfileKey(view);
  const showPre = hasPreHg1DagNodes(view);
  const dagKey = profile + ':' + String(showPre) + ':' + (view.work_nodes || []).join(',') + ':' + JSON.stringify(view.work_waves || []) + ':' + (view.critical_path_works || []).join(',') + ':' + (view.integration_label || '');
  const container = $('route');
  if (currentProfile !== dagKey) {
    currentProfile = dagKey;
    currentDag = dagSpec(profile);
    dagButtons = new Map();
    container.replaceChildren();
    container.dataset.works = String(currentDag.works.length);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'dag-edges');
    svg.setAttribute('aria-hidden', 'true');
    container.append(svg);
    const layers = [
      ...(showPre ? [['prehg1', ['interview', 'ralplan']]] : []),
      ['phase0', ['skeleton', 'hg1', 'freeze']],
      ...currentDag.waves.map(wv => ['works', wv.map(w => 'work:' + w)]),
      ['checks', ['budget', 'physical']],
      ['final', ['hg2']],
      ['outcomes', ['tapeout', 'edv']],
    ];
    const byId = Object.fromEntries(currentDag.nodes.map(n => [n.id, n]));
    for (const [layerName, ids] of layers) {
      const group = make('div', null, 'dag-layer layer-' + layerName);
      for (const id of ids) {
        const node = byId[id];
        const button = make('button', null, 'dag-node');
        button.dataset.node = id;
        button.append(make('span', node.kind, 'kind'), make('strong', node.title), make('small'), make('div', null, 'node-workers'));
        button.onclick = () => {
          selected = id;
          stages();
          const jumpId = id === 'interview' ? 'interviewPanel' : (id === 'ralplan' ? 'ralplanPanel' : null);
          const targetEl = jumpId ? $(jumpId) : null;
          if (targetEl && !targetEl.hidden && targetEl.scrollIntoView) {
            targetEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }
        };
        dagButtons.set(id, button);
        group.append(button);
      }
      container.append(group);
    }
  }
  const fallbackDagLabel = (profile in PROFILE_LABEL)
    ? PROFILE_LABEL[profile]
    : ((view && view.project ? view.project + ' DAG' : 'Chip Atomic Gate DAG') +
       ' · Interview → Ralplan → G1 → [' + currentDag.works.join(', ') + '] → A_budget_check / ' +
       ((view && view.integration_label) || ui('ui.i_top_integration')) + ' → HG2');
  $('dagProfile').textContent = (view && view.dag_label) || fallbackDagLabel;
  if (!dagButtons.has(selected)) {
    selected = currentDag.nodes[0].id;
  }
  const byId = Object.fromEntries(currentDag.nodes.map(n => [n.id, n]));
  const nodeWorkers = new Map();
  // E-04: Never route reviewer unconditionally to hg2; honor explicit w.node!
  for (const w of (view.workers || [])) {
    const target = (w.node && byId[w.node])
      ? w.node
      : (['planner', 'challenger', 'critic'].includes(w.role) && byId.ralplan ? 'ralplan' : null);
    if (target) {
      if (!nodeWorkers.has(target)) nodeWorkers.set(target, []);
      const roleTxt = WORKER_ROLE_JA[w.role] || w.role;
      nodeWorkers.get(target).push(roleTxt + (w.model ? ' · ' + w.model.split('/').pop() : ' · ' + w.id));
    }
  }
  for (const node of currentDag.nodes) {
    const button = dagButtons.get(node.id);
    const state = nodeState(node);
    let tone = '';
    if (!state || ['Unverified', 'unfrozen', 'not_run', 'skipped'].includes(state) || state.startsWith('0 /')) tone = '';
    else if (/Fail|blocked|rejected|vetoed|false|stopped|revised|EXPLORATION_BLOCKED/.test(state)) tone = 'bad';
    else if (['Valid', 'frozen', 'Pass', 'full · Pass', 'done', 'READY_TO_FREEZE'].includes(state)) tone = 'seen';
    else tone = 'pending';
    button.className = 'dag-node' + (tone ? ' ' + tone : '') + (tone === 'pending' ? ' live' : '') + (node.isCritical ? ' critical' : '');
    button.setAttribute('aria-pressed', String(selected === node.id));
    button.children[2].textContent = labels[state] || state || ui('ui.not_observed');
    const nwBox = button.children[3];
    if (nwBox) {
      nwBox.replaceChildren();
      for (const tag of (nodeWorkers.get(node.id) || []).slice(0, 2)) {
        nwBox.append(make('span', tag, 'nw-pill'));
      }
    }
    if (selected === node.id) {
      $('stage').textContent = node.title;
      const up = currentDag.edges.filter(e => e.to === node.id).map(e => `${byId[e.from].title}(${e.kind})`);
      const down = currentDag.edges.filter(e => e.from === node.id).map(e => `${byId[e.to].title}(${e.kind})`);
      let detail = node.info;
      if (node.workName && view.screen) detail += ui('ui.nominal') + view.screen + ui('ui.full_work_remains_unverified');
      if (node.id === 'physical' && view.pvt) detail += ui('ui.pvt_measured') + view.pvt[0] + ui('ui.unmeasured') + view.pvt[1] + ui('ui.sentence_end');
      const rel = [];
      if (up.length) rel.push(ui('ui.prerequisites') + up.join(ui('ui.separator')));
      if (down.length) rel.push(ui('ui.next') + down.join(ui('ui.separator')));
      $('explain').textContent = detail + (rel.length ? ' [' + rel.join(' / ') + ']' : '');
    }
  }
  requestAnimationFrame(drawEdges);
}
if (typeof ResizeObserver !== 'undefined') {
  new ResizeObserver(() => requestAnimationFrame(drawEdges)).observe($('route'));
}
window.addEventListener('resize', () => requestAnimationFrame(drawEdges));
function bar(ratio) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 500 16');
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('aria-hidden', 'true');
  const scale = 498 / Math.max(1.12, ratio * 1.025);
  const rect = (x, y, width, height, color) => {
    const r = document.createElementNS(svg.namespaceURI, 'rect');
    for (const [key, value] of Object.entries({x,y,width,height,fill:color,rx:Math.min(3,width/2)})) r.setAttribute(key, value);
    svg.append(r);
  };
  rect(0, 4, 500, 8, 'rgba(148,179,196,0.16)');
  rect(0, 4, scale * ratio, 8, ratio > 1 ? '#f87171' : '#2dd4bf');
  rect(scale, 1, 2, 14, '#bae6fd');
  return svg;
}
function drawChart(container, chart) {
  container.append(make('h3', chart.label));
  for (const {metric, value, limit, kind} of chart.rows) {
    const [label, unit] = metrics[metric] || [metric, ''];
    const row = make('div', null, 'metric');
    const ratio = value !== null && limit > 0 ? value / limit : null;
    const format = n => n.toLocaleString('ja-JP', { maximumFractionDigits: 8 }) + ' ' + unit;
    const actual = value === null ? ui('ui.unmeasured_label') : format(value);
    const cap = limit === null ? ui('ui.cap_unknown') : format(limit);
    const fraction = ratio === null ? '—' : (ratio * 100).toFixed(1) + '%';
    const over = limit !== null && value !== null && value > limit;
    row.append(make('span', label + (kind ? ' · ' + kind : '')), make('span', actual + ' / ' + cap, 'number'),
      make('b', over ? ui('ui.exceeded_by') + fraction : fraction, over ? 'over' : ''));
    if (ratio !== null) row.append(bar(ratio));
    container.append(row);
  }
}
function charts() {
  const [name, hint] = bases[view.basis] || [ui('ui.awaiting_data'), ui('ui.select_a_report_with_budget_data')];
  $('basis').textContent = name;
  $('legend').textContent = hint;
  $('charts').replaceChildren();
  for (const chart of view.charts) drawChart($('charts'), chart);
  $('usage').replaceChildren();
  if (view.usage) drawChart($('usage'), {label: 'Run ' + view.usage.run + ui('ui.latest_budget_report'), rows: view.usage.rows});
}
// Stable stage and role IDs belong to progress records. Translate just their UI captions.
function stageLabel(id, fallback) {
  const stages = ['interview','plan','evidence','challenge','critic','consensus','hg1_dossier'];
  return stages.includes(id) ? ui('ui.stage.' + id) : fallback || id;
}
function roleLabel(id, fallback) {
  return ['planner','challenger','critic'].includes(id) ? ui('ui.role.' + id) : fallback || id;
}
function controls() {
  $('text').disabled = !view?.chat || sending;
  // Reloading the UI would discard the draft. Never persist an instruction in browser storage.
  const pending = [...receipts.keys()].some(id => !['expired','rejected','forwarded'].includes(view?.receipts?.[id]));
  $('displayLang').disabled = Boolean($('text').value) || sending || pending || targetRole !== 'main';
  $('displayLang').title = $('displayLang').disabled ? ui('ui.pending_instruction') : '';
  $('count').textContent = $('text').value.length + ' / 1000';
  $('send').disabled = $('text').disabled || !$('text').value.trim();
}
function paint(data) {
  if (!view || view.commit !== data.commit || view.source !== data.source) {
    const profile = resolveProfileKey(data);
    const works = (Array.isArray(data.work_nodes) && data.work_nodes.length) ? data.work_nodes : (WORK_BY_PROFILE[profile] || ['W_core']);
    const lastKey = Object.keys(data.states).at(-1) || (hasPreHg1DagNodes(data) ? 'ralplan' : 'skeleton');
    if (data.screen || data.basis === 'trial' || lastKey === 'work') {
      const targetWork = (data.basis === 'trial' && data.charts?.length === 1) ? data.charts[0].label : works[0];
      selected = 'work:' + targetWork;
    } else {
      selected = lastKey;
    }
  }
  view = data;
  const chipTitle = data.project || 'Atomic Gate';
  if ($('chipTitle')) $('chipTitle').textContent = chipTitle;
  document.title = data.project ? data.project + ' · PRISM' : ui('ui.prism_development_monitor');
  $('mode').textContent = data.mode === 'mock' ? 'MOCK' : (data.mode === 'chip' ? 'CHIP' : ui('ui.fixed_reference_flow'));
  $('alert').hidden = data.source !== 'invalid';
  $('alert').textContent = ui('ui.cannot_read_the_report_check_the');
  if ($('emptyNotice')) {
    $('emptyNotice').hidden = data.source !== 'empty' || Boolean(data.planning_activity && data.planning_activity.active);
  }
  const source = { empty: ui('ui.awaiting_records'), waiting: ui('ui.demo'), file: ui('ui.latest_record'), pi: ui('ui.from_pi'), invalid: ui('ui.invalid_data') };
  const method = data.approval_mode === 'strict' ? '　·　Strict / YubiKey' :
    data.approval_mode === 'trustful' ? ui('ui.trustful_device_key') : '';
  const ownerBadge = data.signing?.owner_status ? '（' + data.signing.owner_status + '）' : '';
  $('origin').textContent = (source[data.source] || ui('ui.monitoring')) + method + ownerBadge + (data.commit ? '　·　' + data.commit.slice(0, 7) : '') + ui('ui.monitor_only');
  $('origin').title = data.commit || '';
  $('bench').textContent = data.project ? data.project + '　·　' + (data.mode === 'chip' ? 'chip' : data.profile) :
    data.profile === 'dac4-tran/v1' ?
    (data.source === 'waiting' ? ui('ui.example') : '') + 'DAC4　·　analog/tb_dac4' :
    data.profile === 'sensor-dc/v1' ? ui('ui.temperature_sensor_dc_sweep') : ui('ui.bench_not_connected');
  renderPlanningActivity(data);
  renderPreHg1Pipeline(data);
  renderBlocked(data);
  stages();
  renderDagWorkers(data);
  charts();
  renderPerf(data);
  renderPreHg1(data);
  renderInterviewDetail(data);
  renderRalplanIterations(data);
  renderEvidence(data);
  $('chatState').textContent = data.chat ? ui('ui.pi_connected') : ui('ui.pi_offline');
  $('chatState').className = data.chat ? 'tag active' : 'tag';
  renderUndine(data);
  renderGantt(data);
  renderDossier(data);
  if (!receipts.size) $('messages').textContent = data.chat ?
    ui('ui.sent_to_the_next_pi_turn') :
    ui('ui.run_prism_dashboard_in_pi_and');
  for (const [id, el] of receipts) el.textContent = statuses[data.receipts[id]] || ui('ui.state_unknown');
  controls();
}
async function request(path, options = {}) {
  const response = await fetch('/api/' + path, { ...options, headers: { 'X-Prism-Session': token || '', 'Content-Type': 'application/json' },
    signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}
async function refresh() {
  if (busy) return;
  busy = true;
  try {
    paint(await request('state'));
    $('clock').textContent = new Date().toLocaleTimeString('ja-JP') + ' LIVE';
    if ($('liveDot')) $('liveDot').className = 'live-dot';
  } catch {
    paint({mode: view?.mode, source: 'invalid', states: {}, charts: [], agents: [], receipts: {}, chat: false});
    $('mode').textContent = 'OFFLINE';
    $('clock').textContent = ui('ui.disconnected');
    if ($('liveDot')) $('liveDot').className = 'live-dot offline';
    $('alert').textContent = ui('ui.cannot_connect_reopen_the_startup_url');
  } finally { busy = false; }
}
$('text').oninput = controls;
const ROLE_LABELS = {
  main: ui('ui.pi_main_agent'),
  Architect: ui('ui.architect_requirements_and_dag'),
  'Builder (Analog)': ui('ui.analog_builder_circuit_and_sizing'),
  'Builder (Digital)': ui('ui.digital_builder_rtl_and_control'),
  Reviewer: ui('ui.reviewer_independent_vendor'),
};
for (const btn of document.querySelectorAll('.role-opt')) {
  btn.onclick = () => {
    targetRole = btn.dataset.role || 'main';
    controls();
    for (const b of document.querySelectorAll('.role-opt')) {
      b.setAttribute('aria-checked', String(b === btn));
    }
    if ($('targetLabel')) $('targetLabel').textContent = ui('ui.to') + (ROLE_LABELS[targetRole] || targetRole);
  };
}
document.querySelector('form').onsubmit = async event => {
  event.preventDefault();
  if ($('send').disabled) return;
  sending = true;
  controls();
  $('feedback').textContent = '';
  const rawText = $('text').value.trim();
  const payloadText = targetRole === 'main' ? rawText : `[To: ${targetRole}] ${rawText}`;
  try {
    const {id} = await request('instructions', { method: 'POST', body: JSON.stringify({text: payloadText}) });
    const item = make('div', null, 'message');
    if (targetRole !== 'main') item.append(make('span', targetRole, 'msg-role'));
    item.append(document.createTextNode(rawText));
    const status = make('small', ui('ui.sending'));
    item.append(status);
    if (!receipts.size) $('messages').replaceChildren();
    $('messages').append(item);
    receipts.set(id, status);
    if (receipts.size > 40) {
      receipts.delete(receipts.keys().next().value);
      $('messages').firstChild.remove();
    }
    $('messages').scrollTop = $('messages').scrollHeight;
    $('text').value = '';
    await refresh();
  } catch (e) {
    $('feedback').textContent = e.message === '429' ? ui('ui.eight_instructions_are_queued_wait_for') : ui('ui.delivery_unconfirmed_check_pi');
  } finally { sending = false; controls(); }
};
function renderDagWorkers(data) {
  const bar = $('dagWorkers');
  if (!bar) return;
  bar.replaceChildren();
  const workers = data.workers || [];
  const agents = data.agents || [];
  if (!workers.length && !agents.length) return;
  const workerLabels = {blocked: ui('ui.launch_declined'), running: ui('ui.running'), failed: ui('ui.interrupted'), completed: ui('ui.candidate_received')};
  const active = workers.filter(w => w.state === 'running').length + agents.filter(a => a.state === 'running').length;
  bar.append(make('span', ui('ui.dag_work_units_active') + active + '）:', 'dag-workers-label'));
  for (const w of workers.slice(-6)) {
    const chip = make('span', null, 'worker-chip ' + (w.state || ''));
    const rLabel = WORKER_ROLE_JA[w.role] || w.role;
    const subTxt = w.model ? w.model.split('/').pop() : (w.node ? '@' + w.node : w.id);
    chip.append(make('i', null, 'dot'), make('span', rLabel), make('em', subTxt),
      make('b', workerLabels[w.state] || w.state));
    if (w.node && dagButtons.has(w.node)) {
      chip.style.cursor = 'pointer';
      chip.onclick = () => { selected = w.node; stages(); };
    }
    bar.append(chip);
  }
  for (const a of agents.slice(-6)) {
    const chip = make('span', null, 'worker-chip ' + (a.state || ''));
    const rLabel = WORKER_ROLE_JA[a.role] || a.role;
    chip.append(make('i', null, 'dot'), make('span', rLabel + ' #' + a.number),
      make('em', a.node ? '@' + a.node : 'Run ' + a.run), make('b', agentLabels[a.state] || a.state));
    if (a.node && dagButtons.has(a.node)) {
      chip.style.cursor = 'pointer';
      chip.onclick = () => { selected = a.node; stages(); };
    }
    bar.append(chip);
  }
}
function renderPerf(data) {
  const mBox = $('specMargins');
  const wBox = $('waveforms');
  if (!mBox || !wBox) return;
  mBox.replaceChildren();
  wBox.replaceChildren();
  const margins = Array.isArray(data.spec_margins) ? data.spec_margins : [];
  const waves = Array.isArray(data.waveforms) ? data.waveforms : [];
  if ($('perfTag')) {
    $('perfTag').textContent = margins.length ? ui('ui.specifications') + margins.length + ui('ui.measured') : ui('ui.awaiting_measurements');
    $('perfTag').className = margins.length ? 'tag active' : 'tag';
  }
  if (!margins.length && !waves.length) {
    mBox.append(make('div', ui('ui.performance_plots_appear_after_l_or'), 'blank'));
    return;
  }
  const ns = 'http://www.w3.org/2000/svg';
  for (const m of margins) {
    const row = make('div', null, 'spec-row');
    const head = make('div', null, 'spec-head');
    head.append(make('strong', m.name));
    if (m.corner) head.append(make('span', m.corner, 'spec-corner'));
    const tone = /FAIL/i.test(m.status) ? 'bad' : /WARN/i.test(m.status) ? 'warn' : '';
    const unit = m.unit ? ' ' + m.unit : '';
    head.append(make('span', m.display_value || m.measured.toLocaleString('ja-JP') + unit, 'spec-val' + (tone ? ' ' + tone : '')));
    let marginText = m.status || 'PASS';
    if (m.physical_margin && m.display_limit) {
      marginText = m.display_limit + ' · ' + (m.at_limit ? '' : ui('ui.margin')) + m.physical_margin;
    } else if (m.limit > 0) {
      const pct = m.direction === 'min'
        ? ((m.measured - m.limit) / m.limit) * 100
        : ((m.limit - m.measured) / m.limit) * 100;
      marginText = (pct >= 0 ? ui('ui.margin') : ui('ui.exceeded_by')) + pct.toFixed(0) + '%';
    } else if (m.limit === 0 && m.measured === 0) {
      marginText = ui('ui.passed_label');
    }
    head.append(make('span', marginText, 'spec-margin-pill' + (tone ? ' ' + tone : '')));
    row.append(head);
    const maxScale = Math.max(m.limit, m.measured, m.target || 0, 1) * 1.25;
    const xPos = v => Math.max(0, Math.min(500, (v / maxScale) * 500));
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 500 22');
    svg.setAttribute('preserveAspectRatio', 'none');
    const mk = (tag, attrs) => {
      const el = document.createElementNS(ns, tag);
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
      return el;
    };
    svg.append(mk('rect', {x: 0, y: 6, width: 500, height: 10, rx: 4, fill: 'rgba(148,179,196,0.14)'}));
    const fillCol = tone === 'bad' ? '#f87171' : tone === 'warn' ? '#f59e0b' : '#2dd4bf';
    const barW = m.measured === 0 ? 8 : Math.max(8, xPos(m.measured));
    svg.append(mk('rect', {x: 0, y: 6, width: barW, height: 10, rx: 4, fill: fillCol}));
    if (m.target != null) {
      const tx = xPos(m.target);
      svg.append(mk('line', {x1: tx, y1: 2, x2: tx, y2: 20, stroke: '#38bdf8', 'stroke-width': 2}));
    }
    const lx = xPos(m.limit);
    svg.append(mk('line', {x1: lx, y1: 1, x2: lx, y2: 21, stroke: '#f87171', 'stroke-width': 2, 'stroke-dasharray': '3 2'}));
    row.append(svg);
    const foot = make('div', null, 'spec-foot');
    const dirLabel = m.direction === 'min' ? ui('ui.minimum') : ui('ui.maximum');
    foot.append(make('span', dirLabel + m.limit.toLocaleString('ja-JP') + unit),
      make('span', m.target != null ? ui('ui.target') + m.target.toLocaleString('ja-JP') + unit : ''));
    row.append(foot);
    mBox.append(row);
  }
  for (const w of waves) {
    const card = make('div', null, 'wave-card');
    const head = make('div', null, 'wave-head');
    head.append(make('strong', w.title), make('span', w.subtitle || (w.x_label + ' vs ' + w.y_label)));
    card.append(head);
    const W = 520, H = 152, padL = 48, padR = 14, padT = 14, padB = 26;
    const xs = w.points.map(p => p[0]);
    const ys = w.points.map(p => p[1]);
    for (const opt of [w.limit_low, w.limit_high, w.nominal]) { if (opt != null) ys.push(opt); }
    const xMin = Math.min(...xs), xMax = Math.max(...xs);
    const yMinRaw = Math.min(...ys), yMaxRaw = Math.max(...ys);
    const yPad = Math.max((yMaxRaw - yMinRaw) * 0.14, 1);
    const yMin = yMinRaw - yPad, yMax = yMaxRaw + yPad;
    const sx = x => padL + ((x - xMin) / Math.max(xMax - xMin, 1e-9)) * (W - padL - padR);
    const sy = y => padT + (1 - (y - yMin) / Math.max(yMax - yMin, 1e-9)) * (H - padT - padB);
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const mk = (tag, attrs, txt) => {
      const el = document.createElementNS(ns, tag);
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
      if (txt != null) el.textContent = txt;
      return el;
    };
    // Subtle grid + Y axis ticks
    for (let i = 0; i <= 3; i++) {
      const yv = yMin + (i / 3) * (yMax - yMin);
      const yy = sy(yv);
      svg.append(mk('line', {x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: 'rgba(118,176,204,0.12)', 'stroke-width': 1}));
      svg.append(mk('text', {x: padL - 6, y: yy + 3.5, 'text-anchor': 'end', fill: '#8aa3b2', 'font-size': 9.5, 'font-family': 'Consolas,monospace'},
        Math.round(yv).toLocaleString('ja-JP')));
    }
    // Must bounds & nominal line
    if (w.limit_high != null) {
      const yy = sy(w.limit_high);
      svg.append(mk('line', {x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: 'rgba(248,113,113,0.75)', 'stroke-width': 1.2, 'stroke-dasharray': '4 3'}));
      svg.append(mk('text', {x: W - padR - 2, y: yy - 3, 'text-anchor': 'end', fill: '#fca5a5', 'font-size': 9, 'font-family': 'Consolas,monospace'},
        ui('ui.required_maximum') + w.limit_high));
    }
    if (w.limit_low != null) {
      const yy = sy(w.limit_low);
      svg.append(mk('line', {x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: 'rgba(248,113,113,0.75)', 'stroke-width': 1.2, 'stroke-dasharray': '4 3'}));
      svg.append(mk('text', {x: W - padR - 2, y: yy + 10, 'text-anchor': 'end', fill: '#fca5a5', 'font-size': 9, 'font-family': 'Consolas,monospace'},
        ui('ui.required_minimum') + w.limit_low));
    }
    if (w.nominal != null) {
      const yy = sy(w.nominal);
      svg.append(mk('line', {x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: 'rgba(56,189,248,0.55)', 'stroke-width': 1, 'stroke-dasharray': '2 3'}));
    }
    const lineD = w.points.map((p, i) => (i ? 'L ' : 'M ') + sx(p[0]).toFixed(1) + ' ' + sy(p[1]).toFixed(1)).join(' ');
    const areaD = lineD + ` L ${sx(xMax).toFixed(1)} ${(H - padB).toFixed(1)} L ${sx(xMin).toFixed(1)} ${(H - padB).toFixed(1)} Z`;
    svg.append(mk('path', {d: areaD, fill: 'rgba(45,212,191,0.12)'}));
    svg.append(mk('path', {d: lineD, fill: 'none', stroke: '#2dd4bf', 'stroke-width': 2.2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'}));
    for (const p of w.points) {
      svg.append(mk('circle', {cx: sx(p[0]).toFixed(1), cy: sy(p[1]).toFixed(1), r: 2.3, fill: '#99f6e4'}));
    }
    svg.append(mk('text', {x: padL, y: H - 6, fill: '#8aa3b2', 'font-size': 9.5, 'font-family': 'Consolas,monospace'}, String(xMin)));
    svg.append(mk('text', {x: (padL + W - padR) / 2, y: H - 6, 'text-anchor': 'middle', fill: '#9cc0d0', 'font-size': 9.5}, w.x_label));
    svg.append(mk('text', {x: W - padR, y: H - 6, 'text-anchor': 'end', fill: '#8aa3b2', 'font-size': 9.5, 'font-family': 'Consolas,monospace'}, String(xMax)));
    card.append(svg);
    wBox.append(card);
  }
}
function renderPlanningActivity(data) {
  const banner = $('planningActivityBanner');
  if (!banner) return;
  const pa = data && typeof data.planning_activity === 'object' ? data.planning_activity : null;
  const pipeActive = Boolean(data?.pre_hg1_pipeline?.active_role);
  if (!pa || !pa.active || pipeActive) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  if ($('activityLabel')) $('activityLabel').textContent = pa.label || ui('ui.preparing_checks_and_controls');
  const elapsedS = typeof pa.started_at_ms === 'number' ? Math.max(0, (Date.now() - pa.started_at_ms) / 1000) : 0;
  if ($('activityElapsed')) $('activityElapsed').textContent = fmtMinSec(elapsedS);
  const parts = [];
  if (pa.branch) parts.push(ui('ui.branch') + pa.branch);
  parts.push(ui('ui.commit') + (pa.commits || 0) + ui('ui.record_suffix'));
  parts.push(ui('ui.changed_files') + (pa.changed_files || 0) + ui('ui.record_suffix'));
  if (pa.last_tool) parts.push(ui('ui.latest') + pa.last_tool);
  if ($('activityGitMeta')) $('activityGitMeta').textContent = parts.join('　·　');
}
function renderPreHg1Pipeline(data) {
  const panel = $('preHg1Pipeline');
  const box = $('pipelineStages');
  if (!panel || !box) return;
  const pipe = data && typeof data.pre_hg1_pipeline === 'object' ? data.pre_hg1_pipeline : null;
  if (!pipe || !Array.isArray(pipe.stages) || !pipe.stages.length) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const ar = pipe.active_role || null;
  const arBadge = $('activeRoleBadge');
  const retryBadge = $('pipelineRetryBadge');
  if (arBadge) {
    if (ar) {
      arBadge.hidden = false;
      const elS = typeof ar.started_at_ms === 'number' ? Math.max(0, (Date.now() - ar.started_at_ms) / 1000) : 0;
      const limTxt = typeof ar.timeout_ms === 'number' ? ui('ui.cap') + Math.round(ar.timeout_ms / 60000) + ui('ui.min') : '';
      const modTxt = ar.model ? ' (' + ar.model.split('/').pop() + ')' : '';
      arBadge.textContent = `${roleLabel(ar.role, ar.role_label)}${modTxt} · ${fmtMinSec(elS)}${limTxt}`;
      arBadge.className = 'tag active';
    } else {
      arBadge.hidden = true;
    }
  }
  if (retryBadge) {
    const retries = ar && typeof ar.repair_retries === 'number' ? ar.repair_retries : 0;
    const tb = data && typeof data.ralplan_timebox === 'object' ? data.ralplan_timebox : null;
    const parts = [];
    if (tb && tb.step_index > 0) {
      parts.push(`Step ${tb.step_index}/${tb.max_steps}`);
      if (tb.current_finding) parts.push(tb.current_finding.slice(0, 48));
      parts.push(ui('ui.remaining_total_remaining', fmtMinSec(tb.step_remaining_s), fmtMinSec(tb.total_remaining_s)));
      if (tb.remaining_findings_count > 0) parts.push(ui('ui.open_findings', tb.remaining_findings_count));
      if (tb.timeout_handoffs > 0) parts.push(ui('ui.timeout_handoffs', tb.timeout_handoffs));
      if (tb.check_mode === 'fast') parts.push(ui('ui.fast_check'));
    }
    if (retries > 0) parts.push(ui('ui.format_retries', retries));
    retryBadge.hidden = parts.length === 0;
    if (parts.length > 0) retryBadge.textContent = parts.join(' · ');
  }
  box.replaceChildren();
  const stLabel = { not_run: ui('ui.not_run'), running: ui('ui.running'), revised: ui('ui.returned'), stopped: ui('ui.stopped'), done: ui('ui.complete'), skipped: ui('ui.skipped') };
  pipe.stages.forEach((st, idx) => {
    if (idx > 0) box.append(make('span', '→', 'pipe-arrow'));
    const card = make('div', null, 'pipe-stage st-' + (st.status || 'not_run'));
    const titleRow = make('div', null, 'pipe-head');
    titleRow.append(make('strong', stageLabel(st.id, st.label)));
    if (st.optional) titleRow.append(make('span', ui('ui.optional'), 'pipe-flag opt'));
    else if (st.required) titleRow.append(make('span', ui('ui.required_for_hg'), 'pipe-flag req'));
    card.append(titleRow);
    const stateTxt = stLabel[st.status] || st.status || ui('ui.not_run');
    card.append(make('div', stateTxt, 'pipe-state'));
    if (st.status === 'running' && typeof st.started_at_ms === 'number') {
      const elS = Math.max(0, (Date.now() - st.started_at_ms) / 1000);
      const limTxt = typeof st.timeout_ms === 'number' ? ui('ui.cap_label') + Math.round(st.timeout_ms / 60000) + ui('ui.min') : '';
      card.append(make('div', fmtMinSec(elS) + limTxt, 'pipe-timer'));
    } else if (typeof st.elapsed_s === 'number' && st.elapsed_s > 0) {
      card.append(make('div', fmtMinSec(st.elapsed_s), 'pipe-timer'));
    }
    if (st.repair_retries > 0) {
      card.append(make('div', ui('ui.retries', st.repair_retries), 'pipe-retry'));
    }
    if (st.detail) card.append(make('div', st.detail, 'pipe-detail'));
    box.append(card);
  });
  const rmBox = $('roleModelsBar');
  if (rmBox) {
    const rm = data && typeof data.role_models === 'object' ? data.role_models : null;
    if (rm && Array.isArray(rm.roles) && rm.roles.length) {
      rmBox.hidden = false;
      rmBox.replaceChildren();
      for (const r of rm.roles) {
        const pill = make('span', null, 'role-model-pill' + (r.configured === false ? ' bad' : ''));
        const vTxt = r.vendor ? ` [${r.vendor}]` : '';
        pill.append(make('b', roleLabel(r.id, r.label)), make('code', (r.model || ui('ui.unassigned')) + vTxt));
        if (r.warning) pill.append(make('em', ' ⚠ ' + r.warning));
        rmBox.append(pill);
      }
      if (rm.same_planner_challenger_model) {
        rmBox.append(make('span', ui('ui.planner_and_challenger_use_the_same'), 'role-model-note'));
      }
      for (const w of (rm.warnings || [])) {
        rmBox.append(make('span', '⚠ ' + w, 'role-model-warn'));
      }
    } else {
      rmBox.hidden = true;
    }
  }
}
function renderInterviewDetail(data) {
  const panel = $('interviewPanel');
  const body = $('interviewBody');
  if (!panel || !body) return;
  const iv = data && typeof data.interview_detail === 'object' ? data.interview_detail : null;
  if (!iv) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  body.replaceChildren();
  const stBadge = $('interviewStatusBadge');
  if (stBadge) {
    if (iv.skipped) {
      stBadge.textContent = iv.ready_for_ralplan ? ui('ui.skipped_essentials_checked') : ui('ui.skipped_essentials_missing');
      stBadge.className = 'tag ' + (iv.ready_for_ralplan ? 'warn' : 'bad');
    } else if (iv.ready_for_ralplan) {
      const pct = typeof iv.clarity_permille === 'number' ? ' · ' + (iv.clarity_permille / 10).toFixed(1) + '%' : '';
      stBadge.textContent = ui('ui.interview_complete') + pct;
      stBadge.className = 'tag active';
    } else {
      stBadge.textContent = ui('ui.needs_clarification');
      stBadge.className = 'tag bad';
    }
  }
  const scBadge = $('interviewScorerBadge');
  if (scBadge) {
    if (!iv.skipped && iv.scored_by) {
      scBadge.hidden = false;
      const indepTxt = iv.scored_by.independent ? ui('ui.independent_assessment') : ui('ui.self_assessment_check');
      scBadge.textContent = ui('ui.assessed_by', iv.scored_by.role, iv.scored_by.agent, indepTxt);
      scBadge.className = 'tag ' + (iv.scored_by.independent ? 'active' : 'warn');
    } else {
      scBadge.hidden = true;
    }
  }
  if (iv.ready_for_ralplan) body.append(make('p', ui('ui.next_prepare_chip_governance_verifiers_and'), 'ev-sub'));
  if (iv.skipped) {
    const count = Array.isArray(iv.essentials) ? iv.essentials.length : 0;
    body.append(make('p', count ? ui('ui.interview_skipped_essential_checks') + count + ui('ui.results') : ui('ui.interview_skipped_no_results_yet'), 'ev-sub'));
    const grid = make('div', null, 'iv-dims-grid');
    for (const e of (iv.essentials || [])) {
      const card = make('div', null, 'ev-card' + (e.ok ? ' cur' : ' fail'));
      const head = make('div', null, 'ev-head');
      head.append(make('strong', e.label || e.field), make('span', e.ok ? ui('ui.confirmed') : ui('ui.missing'), 'ev-pill' + (e.ok ? '' : ' bad')));
      card.append(head);
      if (e.detail) card.append(make('div', e.detail, 'ev-sub'));
      grid.append(card);
    }
    body.append(grid);
    return;
  }
  if (Array.isArray(iv.dimensions) && iv.dimensions.length) {
    const grid = make('div', null, 'iv-dims-grid');
    for (const d of iv.dimensions) {
      const pct = (d.clarity_permille / 10).toFixed(1) + '%';
      const low = d.clarity_permille < 800;
      const card = make('div', null, 'ev-card' + (low ? ' fail' : ''));
      const head = make('div', null, 'ev-head');
      head.append(make('strong', d.label || d.id), make('span', pct, 'ev-pill' + (low ? ' warn' : '')));
      card.append(head);
      card.append(make('div', ui('ui.open_questions', d.open_questions), 'ev-sub'));
      grid.append(card);
    }
    body.append(grid);
  }
  if (iv.next_question && iv.next_question.question) {
    const qBox = make('div', null, 'iv-next-q');
    qBox.append(make('strong', ui('ui.next_question') + (iv.next_question.dimension || ui('ui.specifications_label')) + ']'), make('p', iv.next_question.question));
    body.append(qBox);
  }
}
function renderRalplanIterations(data) {
  const panel = $('ralplanPanel');
  const box = $('ralplanIterations');
  if (!panel || !box) return;
  const iters = Array.isArray(data && data.ralplan_iterations) ? data.ralplan_iterations : [];
  if (!iters.length) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  if ($('ralplanIterCountBadge')) $('ralplanIterCountBadge').textContent = iters.length + ui('ui.rounds_recorded');
  box.replaceChildren();
  const statusJa = { CONSENSUS: ui('ui.agreement'), REVISED: ui('ui.returned'), REJECTED: ui('ui.returned_for_revision'), RUNNING: ui('ui.running'), STOPPED: ui('ui.stopped') };
  const sortedIters = [...iters].sort((a, b) => (b.iteration || 0) - (a.iteration || 0));
  sortedIters.forEach((it, idx) => {
    const isConsensus = it.status === 'CONSENSUS';
    const isBad = it.status === 'REVISED' || it.status === 'REJECTED' || it.status === 'STOPPED';
    const card = make('div', null, 'iter-card' + (isConsensus ? ' cur' : (isBad ? ' fail' : '')));
    const head = make('div', null, 'iter-head');
    head.append(
      make('strong', ui('ui.round', it.iteration)),
      make('span', statusJa[it.status] || it.status, 'ev-pill' + (isBad ? ' bad' : (isConsensus ? '' : ' warn')))
    );
    card.append(head);

    const rows = make('div', null, 'iter-summary-rows');
    const pl = it.planner || null;
    if (pl) {
      const r = make('div', null, 'iter-role-line');
      const roIds = (pl.ruled_out || []).map(x => x.id).join(', ');
      const adoptTxt = pl.adopted_option ? ui('ui.selected', pl.adopted_option, pl.adopted_reason ? '（' + pl.adopted_reason + '）' : '') : ui('ui.drafted');
      const rejTxt = roIds ? ui('ui.rejected_label', roIds) : '';
      const tmTxt = typeof pl.elapsed_s === 'number' ? ` · ${fmtMinSec(pl.elapsed_s)}` : '';
      const rtTxt = pl.repair_retries > 0 ? ui('ui.retry_label', pl.repair_retries) : '';
      r.append(make('span', ui('ui.plan'), 'iter-rtag pl'), make('code', (pl.model || 'planner') + tmTxt + rtTxt), make('span', adoptTxt + rejTxt));
      rows.append(r);
    }
    const ch = it.challenger || null;
    if (ch) {
      const r = make('div', null, 'iter-role-line');
      const reasonTxt = ch.concerns && ch.concerns.length ? ui('ui.reason', ch.concerns[0]) : (ch.rationale ? `　${ch.rationale}` : '');
      const editTxt = ch.requires_repo_edit ? ui('ui.repository_edit_needed') : '';
      const tmTxt = typeof ch.elapsed_s === 'number' ? ` · ${fmtMinSec(ch.elapsed_s)}` : '';
      r.append(make('span', ui('ui.challenge'), 'iter-rtag ch'), make('code', (ch.model || 'challenger') + tmTxt), make('b', (ch.verdict || '—') + editTxt), make('span', reasonTxt));
      rows.append(r);
    }
    const cr = it.critic || null;
    if (cr) {
      const r = make('div', null, 'iter-role-line');
      const skipped = /SKIPPED/i.test(cr.verdict || '');
      const verdictTxt = skipped ? ui('ui.skipped_after_challenge') : (cr.verdict || '—');
      const editTxt = cr.requires_repo_edit ? ui('ui.repository_edit_needed') : '';
      const p0Txt = cr.p0_loopholes && cr.p0_loopholes.length ? `　P0: ${cr.p0_loopholes[0]}` : '';
      const tmTxt = typeof cr.elapsed_s === 'number' ? ` · ${fmtMinSec(cr.elapsed_s)}` : '';
      r.append(make('span', ui('ui.audit'), 'iter-rtag cr'), make('code', skipped ? '—' : ((cr.model || 'critic') + tmTxt)), make('b', verdictTxt + editTxt), make('span', p0Txt));
      rows.append(r);
    }
    card.append(rows);

    const det = make('details', null, 'iter-details');
    if (idx === 0) det.open = true;
    det.append(make('summary', ui('ui.view_alternatives_assumptions_pre_mortem_and')));
    const body = make('div', null, 'iter-detail-body');
    body.append(make('div', ui('ui.ai_opinions_and_plans_are_not'), 'ai-opinion-note'));
    if (pl) {
      if (pl.ruled_out && pl.ruled_out.length) {
        body.append(make('h4', ui('ui.alternatives_and_reasons_for_rejection')));
        const ul = make('ul');
        ul.append(make('li', ui('ui.selected_label', pl.adopted_option, pl.adopted_reason || '—')));
        for (const ro of pl.ruled_out) ul.append(make('li', ui('ui.rejected_label_short', ro.id, ro.reason || '—')));
        body.append(ul);
      }
      body.append(make('h4', ui('ui.planner_assumptions')));
      if (pl.assumptions && pl.assumptions.length) {
        const ul = make('ul');
        for (const a of pl.assumptions) ul.append(make('li', a));
        body.append(ul);
      } else {
        body.append(make('div', ui('ui.no_explicit_assumptions'), 'ev-sub'));
      }
      if (pl.pre_mortem && pl.pre_mortem.length) {
        body.append(make('h4', ui('ui.pre_mortem_and_corresponding_checks')));
        const ul = make('ul');
        for (const pm of pl.pre_mortem) ul.append(make('li', ui('ui.check', pm.id || 'PM', pm.scenario, pm.mitigation_ref || ui('ui.unassigned'))));
        body.append(ul);
      }
    }
    if (ch && ((ch.concerns && ch.concerns.length) || ch.rationale)) {
      body.append(make('h4', ui('ui.challenge_requires_repo_edit', ch.verdict, String(ch.requires_repo_edit))));
      const ul = make('ul');
      for (const c of (ch.concerns || [])) ul.append(make('li', c));
      if (ch.rationale) ul.append(make('li', ui('ui.reason_label') + ch.rationale));
      body.append(ul);
    }
    if (cr && !/SKIPPED/i.test(cr.verdict || '')) {
      body.append(make('h4', ui('ui.independent_review_requires_repo_edit', cr.verdict, String(cr.requires_repo_edit))));
      const ul = make('ul');
      for (const p0 of (cr.p0_loopholes || [])) ul.append(make('li', ui('ui.p_major') + p0));
      for (const p1 of (cr.p1_findings || [])) ul.append(make('li', ui('ui.p_minor') + p1));
      if (cr.rationale) ul.append(make('li', ui('ui.overall') + cr.rationale));
      body.append(ul);
    }
    det.append(body);
    card.append(det);
    box.append(card);
  });
}
function renderBlocked(data) {
  const panel = $('blockedPanel');
  const list = $('blockedList');
  if (!panel || !list) return;
  const reasons = Array.isArray(data && data.blocked_reasons) ? data.blocked_reasons : [];
  if (!reasons.length) {
    panel.hidden = true;
    list.replaceChildren();
    return;
  }
  panel.hidden = false;
  const total = Math.max(reasons.length, Number(data.blocked_reason_count) || 0);
  if ($('blockedCount')) $('blockedCount').textContent = total + ui('ui.record_suffix') + (total > reasons.length ? ui('ui.first') + reasons.length + ui('ui.shown') : '');
  list.replaceChildren();
  reasons.forEach((r, idx) => {
    const card = make('button', null, 'blocked-item ' + (r.owner === 'human' ? 'owner-human' : 'owner-ai'));
    card.type = 'button';
    const top = make('div', null, 'blocked-head');
    top.append(
      make('span', (idx + 1) + '.', 'blocked-idx'),
      make('strong', [r.target, r.code].filter(Boolean).join(' · ')),
      make('span', r.owner === 'human' ? ui('ui.human_decision') : ui('ui.ai_action'), 'owner-pill ' + (r.owner === 'human' ? 'human' : 'ai'))
    );
    card.append(top);
    if (r.actual || r.threshold) {
      const vals = (r.actual || '—') + (r.threshold ? '（' + r.threshold + '）' : '');
      card.append(make('div', vals, 'blocked-vals'));
    }
    if (r.next_action) {
      card.append(make('div', '→ ' + r.next_action, 'blocked-next'));
    }
    card.onclick = () => {
      const targetNode = r.node && dagButtons.has(r.node) ? r.node : null;
      if (targetNode) {
        selected = targetNode;
        stages();
        const btn = dagButtons.get(targetNode);
        if (btn && btn.scrollIntoView) btn.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
      }
    };
    list.append(card);
  });
}
function renderPreHg1(data) {
  const panel = $('preHg1Panel');
  if (!panel) return;
  const pre = data && typeof data.pre_hg1_summary === 'object' ? data.pre_hg1_summary : null;
  if (!pre) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const feasBadge = $('preHg1FeasBadge');
  if (feasBadge) {
    const fOk = pre.feasibility_verdict === 'FEASIBLE' || pre.feasibility_verdict === 'FEASIBLE_WITH_CONSTRAINTS';
    feasBadge.textContent = 'Feasibility: ' + pre.feasibility_verdict;
    feasBadge.className = 'tag ' + (fOk ? 'active' : 'bad');
  }
  const frzBadge = $('preHg1FreezeBadge');
  if (frzBadge) {
    frzBadge.textContent = pre.freeze_allowed ? ui('ui.hg_ready_for_freeze_review') : ui('ui.hg_blocked');
    frzBadge.className = 'tag ' + (pre.freeze_allowed ? 'active' : 'warn');
  }
  const kpis = $('preHg1Kpis');
  if (kpis) {
    kpis.replaceChildren();
    const addKpi = (label, val, tone) => {
      const box = make('div', null, 'ev-kpi');
      box.append(make('span', label), make('b', String(val), tone || ''));
      kpis.append(box);
    };
    let clarLabel = ui('ui.unavailable');
    let clarTone = 'warn';
    if (pre.interview_skipped) {
      clarLabel = ui('ui.skipped_optional_label');
      clarTone = 'warn';
    } else if (typeof pre.interview_clarity_permille === 'number') {
      clarLabel = (pre.interview_clarity_permille / 10).toFixed(1) + '%';
      clarTone = pre.interview_clarity_permille < 850 ? 'warn' : '';
    } else if (typeof pre.interview_clarity_pct === 'number') {
      clarLabel = pre.interview_clarity_pct + '%';
      clarTone = pre.interview_clarity_pct < 85 ? 'warn' : '';
    }
    addKpi(ui('ui.interview_clarity'), clarLabel, clarTone);
    addKpi(ui('ui.review_rounds_alternatives'), ui('ui.round_options', pre.ralplan_iteration, pre.ralplan_max_iterations, pre.options_compared), '');
    addKpi(ui('ui.eda_checks_and_integrity'), pre.skeleton_status, pre.skeleton_status === 'PASS' ? '' : 'bad');
    const reqPm = typeof pre.required_reserve_permille === 'number' ? pre.required_reserve_permille : 150;
    let resLabel = ui('ui.unavailable');
    let resBad = false;
    if (typeof pre.min_reserve_permille === 'number') {
      resLabel = (pre.min_reserve_permille / 10).toFixed(1) + '%';
      resBad = pre.min_reserve_permille < reqPm;
    } else if (typeof pre.min_reserve_pct === 'number') {
      resLabel = pre.min_reserve_pct + '%';
      resBad = pre.min_reserve_pct * 10 < reqPm;
    }
    const timing = pre.cpu_observations;
    if (timing && typeof timing === 'object') {
      const seconds = ms => Number.isFinite(ms) && ms >= 0 ? (ms / 1000).toFixed(3) + ' s' : ui('ui.no_timing');
      const cpu = row => seconds(row?.cpu_ms) + (row?.status === 'partial' ? ' · ' + ui('ui.partial_timing') : '');
      addKpi(ui('ui.cpu_reference'), cpu(timing));
      addKpi(ui('ui.wall_time'), seconds(timing.wall_ms));
      for (const [node, row] of Object.entries(timing.by_node || {})) addKpi(node + ' · CPU', cpu(row));
    }
    const review = pre.review_status;
    if (review?.independent) {
      addKpi(ui('ui.mechanical_independent_oracle'), [review.mechanical, review.independent, review.oracle].join(' · '));
      addKpi(ui('ui.recommendation_reconsideration_hg'), [review.recommendation, review.reconsideration, view.states?.hg1 === 'frozen' ? 'approved' : review.hg1].join(' · '));
      addKpi(ui('ui.objections_resolved_open_missing_interrupted'), [review.resolved, review.unresolved, review.disappeared, review.interrupted].join(' / '));
    }
    addKpi(ui('ui.loophole_checks_minimum_margin'), ui('ui.margin_label', pre.pre_mortem_bound, pre.pre_mortem_total, resLabel),
      (pre.pre_mortem_bound < pre.pre_mortem_total || resBad) ? 'bad' : '');
  }
}
function renderEvidence(data) {
  const panel = $('evidencePanel');
  if (!panel) return;
  const ev = data && typeof data.evidence_summary === 'object' ? data.evidence_summary : null;
  if (!ev) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const dutBadge = $('evDutBadge');
  if (dutBadge) {
    dutBadge.textContent = ev.dut_equivalence_ok == null ? ui('ui.dut_identity_unconfirmed') : ev.dut_equivalence_ok ? ui('ui.dut_identity_verified') : ui('ui.dut_mismatch');
    dutBadge.className = 'tag ' + (ev.dut_equivalence_ok == null ? '' : ev.dut_equivalence_ok ? 'active' : 'bad');
  }
  const clmBadge = $('evClaimBadge');
  if (clmBadge) {
    clmBadge.textContent = ui('ui.claims_count') + ' ' + ev.claims_verified + ' / ' + ev.claims_total;
    if (ev.requirements_unverified) {
      clmBadge.textContent += ' · ' + ui('ui.contract_count') + ' · ' + ui('ui.unverified');
    } else if (ev.requirements_total > 0) {
      clmBadge.textContent += ' · ' + ui('ui.contract_count') + ' ' + ev.requirements_passed + ' / ' + ev.requirements_total;
    }
    clmBadge.className = 'tag ' + (ev.claims_total > 0 && ev.claims_verified === ev.claims_total &&
      !ev.requirements_unverified && (!ev.requirements_total || ev.requirements_passed === ev.requirements_total) ? 'active' : 'warn');
  }
  const kpis = $('evKpis');
  if (kpis) {
    kpis.replaceChildren();
    const addKpi = (label, val, tone) => {
      const box = make('div', null, 'ev-kpi');
      box.append(make('span', label), make('b', String(val), tone || ''));
      kpis.append(box);
    };
    addKpi(ui('ui.hard_blocker_cannot_waive'), ev.hard_blockers + ui('ui.record_suffix'), ev.hard_blockers > 0 ? 'bad' : '');
    addKpi(ui('ui.required_check_pending'), ev.pending_checks + ui('ui.record_suffix'), ev.pending_checks > 0 ? 'warn' : '');
    addKpi(ui('ui.unverified_assumption'), ev.unverified_assumptions + ui('ui.record_suffix'), ev.unverified_assumptions > 0 ? 'warn' : '');
    addKpi(ui('ui.recorded_attempts'), (ev.trials || []).length + ui('ui.attempts'), '');
  }
  let regBox = $('evRegretBox');
  if (!regBox) {
    regBox = make('div', null, 'ev-regret');
    regBox.id = 'evRegretBox';
    const cols = panel.querySelector('.ev-cols');
    if (cols) panel.insertBefore(regBox, cols);
  }
  if (ev.regret_summary && ev.regret_summary.recommended_transition) {
    const rs = ev.regret_summary;
    regBox.hidden = false;
    regBox.replaceChildren();
    const fmtPts = c => (c >= 0 ? '+' : '-') + Math.abs(c).toFixed(2) + ' pts';
    const head = make('div', null, 'ev-regret-head');
    head.append(
      make('strong', ui('ui.bayesian_regret') + rs.recommended_transition),
      make('code', ui('ui.residual_risk') + (rs.joint_defect_risk_ppm / 10000).toFixed(1) + '%'),
      make('code', ui('ui.current_stop_loss_index') + Number(rs.stop_loss_points).toFixed(0) + ' pts'),
      make('code', ui('ui.primary_cause') + (rs.dominant_uncertainty || '—'))
    );
    regBox.append(head);
    const bars = make('div', null, 'ev-regret-bars');
    for (const [lbl, val] of [
      [ui('ui.pending_checks_r'), rs.verify_net_points],
      ['Micro ΔR', rs.micro_net_points],
      ['Meso ΔR', rs.meso_net_points],
      ['Macro/ECO ΔR', rs.macro_net_points],
    ]) {
      bars.append(make('span', lbl + ' ' + fmtPts(val), 'ev-loop-chip' + (val > 0 ? ' pos' : '')));
    }
    regBox.append(bars);
    if (rs.rationale) regBox.append(make('div', rs.rationale, 'ev-sub'));
  } else {
    regBox.hidden = true;
  }
  const cliffBox = $('evCliffs');
  if (cliffBox) {
    cliffBox.replaceChildren();
    const cliffs = Array.isArray(ev.near_cliffs) ? ev.near_cliffs : [];
    if (!cliffs.length) {
      cliffBox.append(make('div', ui('ui.the_three_smallest_margins_appear_after'), 'blank'));
    } else {
      cliffs.forEach((cl, idx) => {
        const tone = cl.tone === 'fail' ? 'bad' : (cl.tone === 'warn' ? 'warn' : '');
        const card = make('div', null, 'ev-card' + (cl.tone === 'fail' ? ' fail' : ''));
        const head = make('div', null, 'ev-head');
        head.append(make('code', '#' + (idx + 1)), make('strong', cl.name));
        if (cl.margin) head.append(make('span', cl.margin, 'ev-pill' + (tone ? ' ' + tone : '')));
        card.append(head);
        const sub = ui('ui.cliff_summary').replace('{value}', () => cl.measured).replace('{limit}', () => cl.limit) + (cl.corner ? ` @ ${cl.corner}` : '');
        card.append(make('div', sub, 'ev-sub'));
        cliffBox.append(card);
      });
      if (ev.remaining_cliffs > 0) cliffBox.append(make('div', ui('ui.remaining_cliffs').replace('{n}', ev.remaining_cliffs), 'ev-sub'));
    }
  }
  const trialBox = $('evTrials');
  if (trialBox) {
    trialBox.replaceChildren();
    const trials = Array.isArray(ev.trials) ? ev.trials : [];
    if (!trials.length) {
      trialBox.append(make('div', ui('ui.attempt_and_rejection_history_appears_when'), 'blank'));
    } else {
      for (const tr of trials) {
        const isPass = tr.result === 'Pass';
        const card = make('div', null, 'ev-card' + (tr.is_current ? ' cur' : (!isPass ? ' fail' : '')));
        const head = make('div', null, 'ev-head');
        head.append(make('strong', tr.trial_id), make('code', tr.work));
        if (tr.dut_short) head.append(make('code', 'DUT ' + tr.dut_short));
        const pillTxt = tr.is_current ? ('CURRENT · ' + tr.result) : ('SUPERSEDED · ' + tr.result);
        const pillTone = !isPass ? 'bad' : (tr.is_current ? '' : 'warn');
        head.append(make('span', pillTxt, 'ev-pill' + (pillTone ? ' ' + pillTone : '')));
        card.append(head);
        if (tr.summary) card.append(make('div', tr.summary, 'ev-sub'));
        if (tr.resolution) card.append(make('div', '→ ' + tr.resolution, 'ev-res'));
        trialBox.append(card);
      }
    }
  }
}
function xschemTextBox(t, w, h, scale) {
  const tx = t.x / scale, ty = t.y / scale;
  let x1 = tx, y1 = ty;
  const r = t.rot, f = t.flip;
  if (t.hc) {
    const d = w / 2;
    if (r === 0) x1 += f ? d : -d;
    else if (r === 1) y1 += f ? d : -d;
    else if (r === 2) x1 += f ? -d : d;
    else y1 += f ? -d : d;
  }
  if (t.vc) {
    const d = h / 2;
    if (r === 0) y1 -= d;
    else if (r === 1) x1 += d;
    else if (r === 2) y1 += d;
    else x1 -= d;
  }
  const px = x1 + w, py = y1 + h;
  const xx = f ? 2 * tx - px : px;
  let rx, ry;
  if (r === 0) { rx = xx; ry = py; }
  else if (r === 1) { rx = tx - py + ty; ry = ty + xx - tx; }
  else if (r === 2) { rx = 2 * tx - xx; ry = 2 * ty - py; }
  else { rx = tx + py - ty; ry = ty - xx + tx; }
  return [Math.min(x1, rx), Math.min(y1, ry), Math.max(x1, rx), Math.max(y1, ry)];
}
function xschemJunctions(wires) {
  const deg = new Map();
  const pts = [];
  const segs = [];
  const key = (x, y) => x + ',' + y;
  for (const w of wires) {
    const [x1, y1, x2, y2] = w;
    const k1 = key(x1, y1), k2 = key(x2, y2);
    deg.set(k1, (deg.get(k1) || 0) + 1);
    deg.set(k2, (deg.get(k2) || 0) + 1);
    pts.push([x1, y1, k1], [x2, y2, k2]);
    segs.push([x1, y1, x2, y2]);
  }
  const seen = new Set();
  const out = [];
  for (const [px, py, k] of pts) {
    if (seen.has(k)) continue;
    if (deg.get(k) >= 3) { seen.add(k); out.push([px, py]); continue; }
    for (const [x1, y1, x2, y2] of segs) {
      if ((px === x1 && py === y1) || (px === x2 && py === y2)) continue;
      if (x1 === x2 && x1 === px && py > Math.min(y1, y2) && py < Math.max(y1, y2)) {
        seen.add(k); out.push([px, py]); break;
      }
      if (y1 === y2 && y1 === py && px > Math.min(x1, x2) && px < Math.max(x1, x2)) {
        seen.add(k); out.push([px, py]); break;
      }
    }
  }
  return out;
}
function renderXschemSvg(xsch) {
  const box = $('schematicBox');
  if (!box) return;
  const key = 'xschem:' + [xsch.title, ...(xsch.bbox || []), (xsch.lines || []).length,
    (xsch.boxes || []).length, (xsch.wires || []).length, (xsch.texts || []).length].join('|');
  if (mountedBenchKey === key) return;
  mountedBenchKey = key;
  mountedUndineUrl = '';
  box.replaceChildren();
  const scale = xsch.scale || 10;
  const colors = xsch.colors || ['#000000', '#6fcfd9', '#4f6f78', '#cfe3e7', '#8fd6b5', '#e9929a'];
  const col = l => colors[l] || '#cccccc';
  const [bx0, by0, bx1, by1] = xsch.bbox.map(v => v / scale);
  const bw = Math.max(bx1 - bx0, 40), bh = Math.max(by1 - by0, 40);
  const pad = Math.max(bw, bh) * 0.055 + 10;
  const baseVb = { x: bx0 - pad, y: by0 - pad, w: bw + 2 * pad, h: bh + 2 * pad };
  let curVb = { ...baseVb };
  const strokeUnit = Math.max(baseVb.w, baseVb.h) / 860;
  const swSym = Math.max(1.0, strokeUnit * 1.15);
  const swWire = Math.max(1.3, strokeUnit * 1.55);
  const swBus = Math.max(2.8, strokeUnit * 3.2);
  const jRad = Math.max(2.2, strokeUnit * 2.4);

  const bar = make('div', null, 'schematic-title');
  const metaTxt = ui('ui.devices_wires', xsch.title || 'Undine Schematic', xsch.inst_count || 0, (xsch.wires || []).length);
  bar.append(make('span', metaTxt));
  const tools = make('div', null, 'schematic-tools');
  const btnOut = make('button', '−', 'xsch-btn'); btnOut.type = 'button'; btnOut.title = ui('ui.shrink');
  const btnFit = make('button', 'Fit', 'xsch-btn'); btnFit.type = 'button'; btnFit.title = ui('ui.fit');
  const btnIn = make('button', '+', 'xsch-btn'); btnIn.type = 'button'; btnIn.title = ui('ui.expand');
  tools.append(btnOut, btnFit, btnIn);
  bar.append(tools);
  box.append(bar);

  const vp = make('div', null, 'xsch-viewport');
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  const mk = (tag, attrs, txt) => {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    if (txt != null) el.textContent = txt;
    return el;
  };
  const applyVb = () => svg.setAttribute('viewBox', `${curVb.x.toFixed(1)} ${curVb.y.toFixed(1)} ${curVb.w.toFixed(1)} ${curVb.h.toFixed(1)}`);
  applyVb();

  const defs = mk('defs', {});
  const step = Math.max(10, Math.round(baseVb.w / 42));
  const pat = mk('pattern', {id: 'xsch-dot-grid', width: step, height: step, patternUnits: 'userSpaceOnUse'});
  pat.append(mk('circle', {cx: 1, cy: 1, r: Math.max(0.6, strokeUnit * 0.5).toFixed(2), fill: 'rgba(125,211,252,0.14)'}));
  defs.append(pat);
  svg.append(defs);
  svg.append(mk('rect', {x: baseVb.x - baseVb.w, y: baseVb.y - baseVb.h, width: baseVb.w * 3, height: baseVb.h * 3, fill: 'url(#xsch-dot-grid)'}));

  const g = mk('g', {'stroke-linecap': 'round', 'stroke-linejoin': 'round'});
  for (const [l, x1, y1, x2, y2] of (xsch.lines || [])) {
    g.append(mk('line', {x1: (x1 / scale).toFixed(1), y1: (y1 / scale).toFixed(1),
      x2: (x2 / scale).toFixed(1), y2: (y2 / scale).toFixed(1), stroke: col(l), 'stroke-width': swSym.toFixed(2)}));
  }
  for (const [l, x1, y1, x2, y2, fill] of (xsch.boxes || [])) {
    const rx = Math.min(x1, x2) / scale, ry = Math.min(y1, y2) / scale;
    const rw = Math.abs(x2 - x1) / scale, rh = Math.abs(y2 - y1) / scale;
    const c = col(l);
    const attrs = {x: rx.toFixed(1), y: ry.toFixed(1), width: rw.toFixed(1), height: rh.toFixed(1),
      stroke: c, 'stroke-width': swSym.toFixed(2), fill: fill ? c : 'none'};
    if (fill && l !== 5 && fill !== 2) attrs['fill-opacity'] = '0.33';
    g.append(mk('rect', attrs));
  }
  for (const [l, fill, pts] of (xsch.polys || [])) {
    const c = col(l);
    const pList = [];
    for (let i = 0; i < pts.length; i += 2) pList.push((pts[i] / scale).toFixed(1) + ',' + (pts[i + 1] / scale).toFixed(1));
    g.append(mk(fill ? 'polygon' : 'polyline', {points: pList.join(' '), fill: fill ? c : 'none',
      stroke: c, 'stroke-width': swSym.toFixed(2)}));
  }
  for (const [l, cxi, cyi, ri, ai, bi, fill] of (xsch.arcs || [])) {
    const cx = cxi / scale, cy = cyi / scale, r = ri / scale, a = ai / scale, b = bi / scale;
    if (r <= 0) continue;
    const c = col(l);
    if (Math.abs(b) >= 360) {
      g.append(mk('circle', {cx: cx.toFixed(1), cy: cy.toFixed(1), r: r.toFixed(1),
        fill: fill ? c : 'none', stroke: c, 'stroke-width': swSym.toFixed(2)}));
    } else {
      const ar = (a * Math.PI) / 180, er = ((a + b) * Math.PI) / 180;
      const sx = cx + r * Math.cos(ar), sy = cy - r * Math.sin(ar);
      const ex = cx + r * Math.cos(er), ey = cy - r * Math.sin(er);
      const large = Math.abs(b) > 180 ? 1 : 0, sweep = b >= 0 ? 0 : 1;
      g.append(mk('path', {d: `M ${sx.toFixed(1)} ${sy.toFixed(1)} A ${r.toFixed(1)} ${r.toFixed(1)} 0 ${large} ${sweep} ${ex.toFixed(1)} ${ey.toFixed(1)}`,
        fill: fill ? c : 'none', stroke: c, 'stroke-width': swSym.toFixed(2)}));
    }
  }
  const wireCol = col(1);
  const labeledNets = new Set();
  for (const [x1, y1, x2, y2, bus, lab] of (xsch.wires || [])) {
    const x1f = x1 / scale, y1f = y1 / scale, x2f = x2 / scale, y2f = y2 / scale;
    g.append(mk('line', {x1: x1f.toFixed(1), y1: y1f.toFixed(1),
      x2: x2f.toFixed(1), y2: y2f.toFixed(1), stroke: wireCol,
      'stroke-width': (bus ? swBus : swWire).toFixed(2)}));
    if (lab && !labeledNets.has(lab) && Math.hypot(x2f - x1f, y2f - y1f) >= 40) {
      labeledNets.add(lab);
      g.append(mk('text', {x: ((x1f + x2f) / 2).toFixed(1), y: ((y1f + y2f) / 2 - Math.max(2.5, strokeUnit * 2.5)).toFixed(1),
        'text-anchor': 'middle', fill: '#8bb7c9', 'font-size': Math.max(7.5, Math.min(11, strokeUnit * 8)).toFixed(1),
        'font-family': 'Consolas,monospace'}, lab));
    }
  }
  for (const [jx, jy] of xschemJunctions(xsch.wires || [])) {
    g.append(mk('circle', {cx: (jx / scale).toFixed(1), cy: (jy / scale).toFixed(1), r: jRad.toFixed(2), fill: wireCol}));
  }
  for (const t of (xsch.texts || [])) {
    const fs = t.size / scale;
    const rawLines = String(t.s).split('\n');
    const estW = Math.max(...rawLines.map(s => s.length), 1) * fs * 0.60;
    const estH = rawLines.length * fs * 1.16;
    const [tx1, ty1, , ty2] = xschemTextBox(t, estW, estH, scale);
    const tg = mk('g', {
      transform: (t.rot & 1) ? `translate(${tx1.toFixed(1)} ${ty2.toFixed(1)}) rotate(-90)` : `translate(${tx1.toFixed(1)} ${ty1.toFixed(1)})`,
      fill: col(t.layer), 'font-family': 'Consolas,Segoe UI,sans-serif', 'font-size': fs.toFixed(1),
      ...(t.bold ? {'font-weight': '600'} : {}), ...(t.italic ? {'font-style': 'italic'} : {}),
    });
    rawLines.forEach((ln, idx) => tg.append(mk('text', {x: 0, y: (idx * fs * 1.16 + fs * 0.92).toFixed(1)}, ln)));
    g.append(tg);
  }
  svg.append(g);
  vp.append(svg);
  box.append(vp);

  const zoom = factor => {
    const nw = Math.max(baseVb.w * 0.12, Math.min(baseVb.w * 2.5, curVb.w * factor));
    const nh = Math.max(baseVb.h * 0.12, Math.min(baseVb.h * 2.5, curVb.h * factor));
    curVb.x += (curVb.w - nw) / 2;
    curVb.y += (curVb.h - nh) / 2;
    curVb.w = nw; curVb.h = nh;
    applyVb();
  };
  btnIn.onclick = () => zoom(0.75);
  btnOut.onclick = () => zoom(1.33);
  btnFit.onclick = () => { curVb = { ...baseVb }; applyVb(); };
  vp.addEventListener('wheel', e => {
    e.preventDefault();
    zoom(e.deltaY > 0 ? 1.15 : 0.87);
  }, { passive: false });
  let drag = null;
  vp.addEventListener('pointerdown', e => {
    drag = { sx: e.clientX, sy: e.clientY, vx: curVb.x, vy: curVb.y };
    vp.classList.add('dragging');
    vp.setPointerCapture(e.pointerId);
  });
  vp.addEventListener('pointermove', e => {
    if (!drag) return;
    const rect = svg.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    curVb.x = drag.vx - (e.clientX - drag.sx) * (curVb.w / rect.width);
    curVb.y = drag.vy - (e.clientY - drag.sy) * (curVb.h / rect.height);
    applyVb();
  });
  const endDrag = () => { drag = null; vp.classList.remove('dragging'); };
  vp.addEventListener('pointerup', endDrag);
  vp.addEventListener('pointercancel', endDrag);
}
function renderSchematicSvg(sch) {
  const box = $('schematicBox');
  if (!box) return;
  const key = 'block:' + (sch ? (sch.title + '|' + (sch.blocks || []).length + '|' + (sch.wires || []).length) : 'none');
  if (mountedBenchKey === key) return;
  mountedBenchKey = key;
  mountedUndineUrl = '';
  box.replaceChildren();
  if (!sch || !Array.isArray(sch.blocks) || !sch.blocks.length) {
    box.append(make('div', ui('ui.no_circuit_data_switch_to_live'), 'blank'));
    return;
  }
  const bar = make('div', null, 'schematic-title');
  bar.append(make('span', sch.title || ui('ui.circuit_topology')), make('span', sch.blocks.length + ui('ui.blocks')));
  box.append(bar);
  const ns = 'http://www.w3.org/2000/svg';
  const maxX = Math.max(...sch.blocks.map(b => b.x + b.w), 560) + 24;
  const maxY = Math.max(...sch.blocks.map(b => b.y + b.h), 220) + 20;
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', `0 0 ${maxX} ${maxY}`);
  const mk = (tag, attrs, txt) => {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    if (txt != null) el.textContent = txt;
    return el;
  };
  const defs = mk('defs', {});
  const marker = mk('marker', {id: 'sch-arr', viewBox: '0 0 10 10', refX: '8.5', refY: '5', markerWidth: '5.5', markerHeight: '5.5', orient: 'auto-start-reverse'});
  marker.append(mk('path', {d: 'M 0 1.5 L 9 5 L 0 8.5 z', fill: '#5eb9cc'}));
  defs.append(marker);
  svg.append(defs);
  const byId = Object.fromEntries(sch.blocks.map(b => [b.id, b]));
  for (const w of (sch.wires || [])) {
    const a = byId[w.from], b = byId[w.to];
    if (!a || !b) continue;
    const ax = a.x + a.w, ay = a.y + a.h / 2;
    const bx = b.x, by = b.y + b.h / 2;
    const leftToRight = bx >= ax - 8;
    const x1 = leftToRight ? ax : a.x + a.w / 2;
    const y1 = leftToRight ? ay : (b.y > a.y ? a.y + a.h : a.y);
    const x2 = leftToRight ? bx : b.x + b.w / 2;
    const y2 = leftToRight ? by : (b.y > a.y ? b.y : b.y + b.h);
    const mx = (x1 + x2) / 2;
    const d = leftToRight ? `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}` : `M ${x1} ${y1} L ${x2} ${y2}`;
    const col = w.style === 'power' ? '#f59e0b' : w.style === 'feedback' ? '#2dd4bf' : '#5eb9cc';
    svg.append(mk('path', {d, fill: 'none', stroke: col, 'stroke-width': w.style === 'power' ? 2.2 : 1.5,
      'stroke-dasharray': w.style === 'feedback' ? '4 3' : '', 'marker-end': 'url(#sch-arr)'}));
    if (w.label) {
      svg.append(mk('text', {x: (x1 + x2) / 2, y: (y1 + y2) / 2 - 4, 'text-anchor': 'middle',
        fill: '#9cc0d0', 'font-size': 9.5, 'font-family': 'Consolas,monospace'}, w.label));
    }
  }
  const palette = {
    power: ['#f59e0b', 'rgba(245,158,11,0.14)'],
    analog: ['#2dd4bf', 'rgba(45,212,191,0.13)'],
    digital: ['#818cf8', 'rgba(129,140,248,0.15)'],
    io: ['#38bdf8', 'rgba(56,189,248,0.14)'],
  };
  for (const b of sch.blocks) {
    const [stroke, fill] = palette[b.kind] || palette.analog;
    svg.append(mk('rect', {x: b.x, y: b.y, width: b.w, height: b.h, rx: 7, fill, stroke, 'stroke-width': 1.4}));
    svg.append(mk('text', {x: b.x + b.w / 2, y: b.y + (b.sub ? b.h / 2 - 2 : b.h / 2 + 4),
      'text-anchor': 'middle', fill: '#effaff', 'font-size': 11, 'font-weight': '600'}, b.label));
    if (b.sub) {
      svg.append(mk('text', {x: b.x + b.w / 2, y: b.y + b.h / 2 + 12,
        'text-anchor': 'middle', fill: '#9cc0d0', 'font-size': 9.5, 'font-family': 'Consolas,monospace'}, b.sub));
    }
  }
  box.append(svg);
}
function renderUndine(data) {
  const link = $('undineLink');
  if (!link) return;
  const undine = data.undine_ui && data.undine_ui.readonly === true && data.undine_ui.url ? data.undine_ui : null;
  const hasXschem = Boolean(data.xschem && Array.isArray(data.xschem.bbox));
  if ($('benchModeXschem')) $('benchModeXschem').hidden = !hasXschem;
  if ($('benchModeIframe')) $('benchModeIframe').disabled = !undine;
  if (benchMode === 'auto') benchMode = hasXschem ? 'xschem' : 'svg';
  if (benchMode === 'xschem' && !hasXschem) benchMode = 'svg';
  if (undine) {
    link.href = undine.url;
    link.className = 'undine-btn';
    link.removeAttribute('aria-disabled');
    link.textContent = (undine.label || ui('ui.read_only_undine')) + ui('ui.in_a_new_tab');
    if ($('undineTag')) { $('undineTag').textContent = ui('ui.read_only_access_available'); $('undineTag').className = 'tag active'; }
    if ($('undineNote')) $('undineNote').textContent = ui('ui.local_read_only_access_is_available');
  } else {
    if (benchMode === 'iframe') benchMode = hasXschem ? 'xschem' : 'svg';
    link.removeAttribute('href');
    link.className = 'undine-btn disabled';
    link.setAttribute('aria-disabled', 'true');
    link.textContent = ui('ui.read_only_view_offline');
    if ($('undineTag')) {
      $('undineTag').textContent = hasXschem ? 'xschem.render()' : 'Undine';
      $('undineTag').className = hasXschem ? 'tag active' : 'tag';
    }
    if ($('undineNote')) {
      $('undineNote').textContent = hasXschem
        ? ui('ui.svg_from_undine_xschem_render_primitives')
        : ui('ui.start_undine_with_readonly_to_view');
    }
  }
  if ($('benchModeXschem')) $('benchModeXschem').setAttribute('aria-selected', String(benchMode === 'xschem'));
  if ($('benchModeSvg')) $('benchModeSvg').setAttribute('aria-selected', String(benchMode === 'svg'));
  if ($('benchModeIframe')) $('benchModeIframe').setAttribute('aria-selected', String(benchMode === 'iframe'));
  const box = $('schematicBox');
  if (!box) return;
  if (benchMode === 'iframe' && undine) {
    if (mountedUndineUrl !== undine.url) {
      mountedUndineUrl = undine.url;
      mountedBenchKey = 'iframe:' + undine.url;
      box.replaceChildren();
      const bar = make('div', null, 'schematic-title');
      bar.append(make('span', ui('ui.embedded_read_only_undine')), make('span', undine.url));
      const frame = document.createElement('iframe');
      frame.className = 'undine-frame';
      frame.src = undine.url;
      frame.title = ui('ui.read_only_undine_schematic');
      frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
      frame.setAttribute('referrerpolicy', 'no-referrer');
      box.append(bar, frame);
    }
  } else if (benchMode === 'xschem' && hasXschem) {
    renderXschemSvg(data.xschem);
  } else {
    renderSchematicSvg(data.schematic);
  }
}
if ($('benchModeXschem')) $('benchModeXschem').onclick = () => { benchMode = 'xschem'; if (view) renderUndine(view); };
if ($('benchModeSvg')) $('benchModeSvg').onclick = () => { benchMode = 'svg'; if (view) renderUndine(view); };
if ($('benchModeIframe')) $('benchModeIframe').onclick = () => { benchMode = 'iframe'; if (view) renderUndine(view); };
function renderGantt(data) {
  const box = $('gantt');
  const detail = $('ganttDetail');
  if (!box || !detail) return;
  const items = Array.isArray(data.trajectory) ? data.trajectory : [];
  if ($('trajTag')) {
    $('trajTag').textContent = items.length ? 'Trajectory · ' + items.length + ui('ui.steps') : 'Trajectory';
    $('trajTag').className = items.length ? 'tag active' : 'tag';
  }
  box.replaceChildren();
  if (!items.length) {
    if ($('trajElapsed')) $('trajElapsed').textContent = ui('ui.waiting');
    box.append(make('div', ui('ui.a_gantt_chart_will_appear_when'), 'blank'));
    detail.textContent = ui('ui.select_a_timeline_bar_to_see');
    return;
  }
  let cursor = 0;
  const spans = items.map(item => {
    const measured = typeof item.duration_s === 'number' && item.duration_s > 0;
    const start = typeof item.start_s === 'number' ? item.start_s : cursor;
    const dur = measured ? item.duration_s : 0;
    if (measured) cursor = Math.max(cursor, start + dur);
    return { item, start, dur, end: start + dur, measured };
  });
  const total = Math.max(...spans.map(s => s.end), 1);
  const anyMeasured = spans.some(s => s.measured);
  if ($('trajElapsed')) $('trajElapsed').textContent = anyMeasured ? ui('ui.total') + fmtMinSec(total) : ui('ui.timestamps_only');
  const ruler = make('div', null, 'gantt-ruler');
  ruler.append(make('span', ui('ui.step_role')));
  const ticks = make('div', null, 'gantt-ticks');
  for (let i = 0; i <= 4; i++) {
    ticks.append(make('span', anyMeasured ? Math.round((total * i) / 4) + 's' : '—'));
  }
  ruler.append(ticks);
  box.append(ruler);
  if (selectedTraj < 0 || selectedTraj >= spans.length) selectedTraj = spans.length - 1;
  spans.forEach((span, idx) => {
    const { item, start, dur, measured } = span;
    const out = item.outcome || '';
    const tone = /BLOCK|FAIL|REJECT|REVISE/i.test(out) ? 'bad' : /ESCALATE|WARN|WAIT|PENDING|RUN/i.test(out) ? 'warn' : '';
    const roleCls = 'role-' + (item.role || 'system').toLowerCase().replace(/[^a-z]/g, '');
    const row = make('div', null, 'gantt-row' + (idx === selectedTraj ? ' selected' : ''));
    const label = make('div', null, 'gantt-label');
    label.append(make('span', WORKER_ROLE_JA[item.role] || item.role || 'System', 'gantt-role ' + roleCls), make('span', item.action || item.summary, 'gantt-action'));
    const track = make('div', null, 'gantt-track');
    if (measured) {
      const bar = make('div', null, 'gantt-bar' + (tone ? ' ' + tone : ''));
      const leftPct = (start / total) * 100;
      const widthPct = Math.max((dur / total) * 100, 8);
      bar.style.left = Math.min(leftPct, 92).toFixed(2) + '%';
      bar.style.width = Math.min(widthPct, 100 - Math.min(leftPct, 92)).toFixed(2) + '%';
      bar.append(make('span', out || 'DONE'), make('span', Math.round(dur) + 's'));
      track.append(bar);
    } else {
      const mark = make('span', ui('ui.duration_unknown', item.ts || ui('ui.timestamps'), out || '—'), 'gantt-unmeasured');
      track.append(mark);
    }
    row.append(label, track);
    row.onclick = () => {
      selectedTraj = idx;
      if (item.node && dagButtons.has(item.node)) { selected = item.node; stages(); }
      renderGantt(view);
    };
    box.append(row);
  });
  const cur = spans[selectedTraj];
  detail.replaceChildren();
  detail.append(
    make('strong', (WORKER_ROLE_JA[cur.item.role] || cur.item.role) + ' · ' + cur.item.action),
    make('code', cur.item.model || 'deterministic'),
    make('span', (cur.item.ts ? cur.item.ts + ' · ' : '') + (cur.measured ? fmtMinSec(cur.dur) + ' · ' : '') + (cur.item.outcome || 'DONE')),
    make('span', cur.item.summary || '')
  );
}
let renderedDossier;
function renderDossier(data) {
  const entries = data.dossier_index || {};
  const available = key => !!(entries[key] || data.dossiers?.[key]);
  const buttons = [...document.querySelectorAll('[data-dossier]')];
  if (!available(activeDossier)) activeDossier = buttons.find(b => available(b.dataset.dossier))?.dataset.dossier || 'hg1';
  for (const btn of buttons) {
    btn.disabled = !available(btn.dataset.dossier);
    btn.setAttribute('aria-selected', String(activeDossier === btn.dataset.dossier));
  }
  const key = JSON.stringify([activeDossier, entries[activeDossier], available(activeDossier), data.states?.hg1]);
  if (key === renderedDossier) return;
  renderedDossier = key;
  const body = $('dossierSummary');
  body.replaceChildren();
  if (!available(activeDossier)) {
    body.append(make('p', ui('ui.no_dossier_generated_yet')));
    return;
  }
  const item = entries[activeDossier];
  if (!item) body.append(make('p', ui('ui.partial_legacy_record_refer_to_the')));
  else if (activeDossier === 'hg1') {
    const grid = make('div', null, 'review-grid');
    const facts = [[ui('ui.mechanical_checks'), item.mechanical === 'passed' ? ui('ui.passed') : item.mechanical || ui('ui.unconfirmed')],
      [ui('ui.independent_review'), item.independent === 'complete' ? ui('ui.complete') : ui('ui.incomplete')],
      [ui('ui.major_objections'), item.issues], [ui('ui.open_assumptions'), item.owners], [ui('ui.items_to_accept'), item.accept_count]];
    for (const [k,v] of facts) {
      const cell = make('div');
      cell.append(make('span', k), make('strong', typeof v === 'number' ? v + ui('ui.count_suffix') : v ?? ui('ui.unconfirmed')));
      grid.append(cell);
    }
    body.append(grid, make('p', [ui('ui.selected_plan_round') + (item.selected ?? '—') + ui('ui.round_suffix'),
      item.recommendation === 'dissent' ? ui('ui.objections_raised') : item.recommendation === 'support' ? ui('ui.no_open_objections') : ui('ui.see_the_original_audit_for_its'),
      data.states?.hg1 === 'READY_WITH_ASSUMPTIONS' ? ui('ui.awaiting_human_decision_label') : data.states?.hg1].filter(Boolean).join('　·　')));
  } else body.append(make('p', (item.length ?? '—').toLocaleString() + ui('ui.characters') + item.commit.slice(0, 10)));
  if(item?.tasks){
    const t=item.tasks;
    body.append(make('strong',ui('ui.at_issue')+item.verdict),make('p',ui('ui.assignments_research')+t.research+ui('ui.verify')+t.verify+ui('ui.decide')+t.decide+ui('ui.unassigned_label')+t.unknown));
    if(item.attention)body.append(make('p',ui('ui.check_label')+item.attention));
  }
  for (const [key,label] of [['overview',ui('ui.open_dossier')],['sign',ui('ui.signing_instructions')]]) {
    const link = make('a', label, 'review-link');
    link.href = '/dossier#' + activeDossier + '/' + key;
    body.append(link);
  }
}
for (const btn of document.querySelectorAll('[data-dossier]')) {
  btn.onclick = () => { activeDossier = btn.dataset.dossier; if (view) renderDossier(view); };
}
$('refresh').onclick = refresh;
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
setInterval(() => { if (!document.hidden) refresh(); }, 1000);
refresh();
