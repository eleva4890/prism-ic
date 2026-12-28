import { createHash } from 'node:crypto';
import { opinions, response as replyToIssues } from './reviewFixture.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
await import('./worker-fixture.mjs');
const { observeWorker, observeReport, observePreHg1Progress, registerDashboard } = await import('../functions/dashboard.ts');
const { prismPreHg1Ralplan } = await import('../functions/prismPreHg1.ts');

test('Pi session, HTTP chat, event redaction and shutdown', { skip: !process.env.PRISM_CLI, timeout: 15000 }, async t => {
  process.env.PRISM_CI_SHA = 'a'.repeat(40);
  process.env.PRISM_MODE = 'mock';
  const hooks = {};
  const events = {};
  let command;
  registerDashboard({
    on(type, fn) { hooks[type] = fn; },
    events: { on(type, fn) { events[type] = fn; } },
    registerCommand(name, spec) { assert.equal(name, 'prism-dashboard'); command = spec.handler; },
  });
  t.after(() => hooks.session_shutdown());
  let url;
  const ctx = { sessionManager: { getSessionId: () => 'session1' }, ui: { notify(value) { url = value; } } };
  await command('', ctx);
  const wait = async fn => {
    for (let i = 0; i < 100; i++) {
      if (await fn()) return;
      await pause(30);
    }
    assert.fail('dashboard condition timed out');
  };
  await wait(() => url);
  assert.match(url, /^http:\/\/127\.0\.0\.1:/);
  const { origin, hash } = new URL(url);
  const headers = { 'X-Prism-Session': hash.slice(1), Origin: origin, 'Content-Type': 'application/json' };
  const state = async () => (await fetch(origin + '/api/state', { headers })).json();
  const send = async text => {
    const result = await fetch(origin + '/api/instructions', { method: 'POST', headers, body: JSON.stringify({ text }) });
    assert.equal(result.status, 202);
    const { id } = await result.json();
    await wait(async () => (await state()).receipts[id] === 'queued');
    return id;
  };
  const update = events['workflow:agent-state-changed'];
  const event = { sessionId: 'session1', runId: 'private-run', agentId: 'private-agent',
    displayLabel: 'Builder · private-label', state: 'running', attempt: 1 };
  update({ ...event, sessionId: 'another' });
  update(event);
  update({ ...event, state: 'completed' });
  const report = { schema: 'prism.gate-result/v1', commit_sha: 'a'.repeat(40), node: 'W_frontend',
    domain: 'mock', can_promote: false, run: 'full', result: 'Fail', budget: { power_uw: 108 }, private: 'private-data' };
  observeReport({ run: { sessionId: 'another' } }, { ...report, result: 'Pass' });
  assert.deepEqual((await state()).states, {});
  observeReport({ run: { sessionId: 'session1' } }, report);
  await wait(async () => (await state()).states.work === 'full · Fail');
  const job = '12345678-0000-4000-8000-123456789012';
  observeWorker({run:{sessionId:'another'}}, job, 'prism-builder', 'running');
  observeWorker({run:{sessionId:'session1'}}, job, 'prism-builder', 'completed');
  await wait(async () => (await state()).workers?.[0]?.state === 'completed');
  const snapshot = await state();
  assert.deepEqual(snapshot.workers, [{id: '12345678', role:'builder', state:'completed'}]);
  assert.ok(!JSON.stringify(snapshot).includes(job));
  assert.deepEqual(snapshot.agents, [{number: 1, run: 1, role: 'Builder', state: 'completed', attempt: 1}]);
  assert.ok(!JSON.stringify(snapshot).includes('private'));
  const budget = { ...event, usage: { costUsd: 0.125, tokens: 123 }, limits: { costUsd: { soft: 0.1 }, tokens: { hard: 200 } } };
  events['workflow:budget-event'](budget);
  events['workflow:budget-event']({ ...budget, sessionId: 'another', usage: { tokens: 42 } });
  await wait(async () => (await state()).usage);
  assert.deepEqual((await state()).usage, { run: 1, rows: [
    { metric: 'tokens', kind: 'hard', value: 123, limit: 200 },
    { metric: 'costUsd', kind: 'soft', value: 0.125, limit: 0.1 },
  ] });
  const first = await send('電力を確認');
  await send('次に面積を確認');
  assert.equal(hooks.before_agent_start({}, {sessionManager: { getSessionId: () => 'another' }}), undefined);
  const { message } = hooks.before_agent_start({}, ctx);
  assert.equal(message.customType, 'prism-guidance');
  assert.match(message.content, /電力を確認\n2\. 次に面積を確認/);
  assert.equal(hooks.before_agent_start({}, ctx), undefined);
  await wait(async () => (await state()).receipts[first] === 'forwarded');
  const expired = await send('古い指示');
  const now = Date.now;
  try {
    Date.now = () => now() + 301000;
    assert.equal(hooks.before_agent_start({}, ctx), undefined);
  } finally { Date.now = now; }
  await wait(async () => (await state()).receipts[expired] === 'expired');
  await send('破棄する指示');
  await command('stop', ctx);
  assert.equal(hooks.before_agent_start({}, ctx), undefined);
  await wait(async () => { try { await state(); return false; } catch { return true; } });
});

test('D-01/D-02/D-06/D-10: real CLI dashboard supports mock, undine, chip + post-run replay + real error reason', { skip: !process.env.PRISM_CLI, timeout: 25000 }, async t => {
  const savedMode = process.env.PRISM_MODE;
  const savedCli = process.env.PRISM_CLI;
  process.env.PRISM_CI_SHA = 'a'.repeat(40);
  t.after(() => {
    process.env.PRISM_MODE = savedMode;
    process.env.PRISM_CLI = savedCli;
  });

  // 1. Verify all 3 modes (mock, undine, chip) launch real CLI and return a loopback URL.
  for (const mode of ['mock', 'undine', 'chip']) {
    process.env.PRISM_MODE = mode;
    if (mode === 'undine') {
      process.env.PRISM_ENGINE_ROOT = '/tmp';
      process.env.PRISM_ENGINE_SHA = 'b'.repeat(40);
    }
    const hooks = {};
    const events = {};
    let command;
    registerDashboard({
      on(type, fn) { hooks[type] = fn; },
      events: { on(type, fn) { events[type] = fn; } },
      registerCommand(_name, spec) { command = spec.handler; },
    });
    const sessionId = `session-${mode}`;
    // Publish a Pre-HG1 progress event BEFORE opening /prism-dashboard in chip mode (D-02 post-run replay!).
    if (mode === 'chip') {
      observePreHg1Progress({ run: { sessionId } }, {
        domain: 'chip',
        project: 'ttihp27a-ble-beacon',
        profile: 'prism.chip-dag-status/v1',
        commit_sha: 'c'.repeat(40),
        work_nodes: ['W_rf_core', 'W_pll', 'W_pa', 'W_dig', 'W_pmu'],
        states: { skeleton: 'Fail', hg1: 'pre_hg1', freeze: 'unfrozen', budget: 'Fail' },
        basis: 'allocation',
        charts: [],
        blocked_reasons: [{
          code: 'WORK_UNIMPLEMENTED_OR_FAILED',
          target: 'W_rf_core ほか 4 件',
          node: 'work:W_rf_core',
          actual: '不合格 5 件',
          threshold: '対照見本合格',
          next_action: 'verify/fixtures/<Work>/{good,bad} に見本を置く',
          owner: 'ai',
        }],
      });
    }
    let url = '';
    const ctx = { sessionManager: { getSessionId: () => sessionId }, ui: { notify(v) { url = v; } } };
    await command('', ctx);
    for (let i = 0; i < 100 && !url; i++) await pause(30);
    assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/#/, `expected loopback URL for mode=${mode}, got: ${url}`);
    if (mode === 'chip') {
      const { origin, hash } = new URL(url);
      const headers = { 'X-Prism-Session': hash.slice(1) };
      let snap = null;
      for (let i = 0; i < 60; i++) {
        snap = await (await fetch(origin + '/api/state', { headers })).json();
        if (snap.project === 'ttihp27a-ble-beacon') break;
        await pause(30);
      }
      assert.equal(snap.mode, 'chip');
      assert.equal(snap.project, 'ttihp27a-ble-beacon');
      assert.deepEqual(snap.work_nodes, ['W_rf_core', 'W_pll', 'W_pa', 'W_dig', 'W_pmu']);
      assert.equal(snap.blocked_reasons[0].code, 'WORK_UNIMPLEMENTED_OR_FAILED');
    }
    await command('stop', ctx);
    hooks.session_shutdown?.();
  }

  // 2. D-06: Failing CLI surfaces real cause from stderr without leaking paths or tokens.
  process.env.PRISM_MODE = 'chip';
  process.env.PRISM_CLI = '/bin/sh';
  const hooksErr = {};
  let cmdErr;
  registerDashboard({
    on(type, fn) { hooksErr[type] = fn; },
    events: { on() {} },
    registerCommand(_name, spec) { cmdErr = spec.handler; },
  });
  let errMsg = '';
  const ctxErr = { sessionManager: { getSessionId: () => 'session-err' }, ui: { notify(v) { errMsg = v; } } };
  await cmdErr('', ctxErr);
  for (let i = 0; i < 100 && !errMsg; i++) await pause(30);
  assert.ok(errMsg.includes('PRISM dashboard') || errMsg.includes('CLI'), `unexpected error notice: ${errMsg}`);
  assert.ok(!errMsg.includes('/bin/sh'));
  hooksErr.session_shutdown?.();
});

test('E-09: simulated-model pre-hg1 connected to real chip dashboard across all 4 scenarios', { skip: !process.env.PRISM_CLI, timeout: 30000 }, async t => {
  const savedMode = process.env.PRISM_MODE;
  const savedState = process.env.PRISM_STATE_DIR;
  const savedCi = process.env.PRISM_CI_SHA;
  const tmpDir = mkdtempSync(join(tmpdir(), 'prism-e09-'));
  const stateDir = join(tmpDir, 'state');
  process.env.PRISM_MODE = 'chip';
  process.env.PRISM_CI_SHA = 'a'.repeat(40);
  process.env.PRISM_STATE_DIR = stateDir;
  t.after(() => {
    process.env.PRISM_MODE = savedMode;
    process.env.PRISM_CI_SHA = savedCi;
    if (savedState === undefined) delete process.env.PRISM_STATE_DIR;
    else process.env.PRISM_STATE_DIR = savedState;
    rmSync(tmpDir, { recursive: true, force: true });
  });

  const SNAP = 'e'.repeat(64);
  const COMMIT = 'f'.repeat(40);
  const BLUEPRINT = {
    principles: ['Fail-closed checks', 'Reserve >= 15%', 'Early cutoff isolation'],
    decision_drivers: ['Headroom margin', 'Tile area cap', 'Cross-vendor review'],
    options: [
      { option_id: 'OPT_A', title: 'Monolithic', pros: ['Simple'], cons: ['No cutoff'], status: 'RULED_OUT', rationale: 'Too tight' },
      { option_id: 'OPT_B', title: 'Split DAG', pros: ['Parallel'], cons: ['Interface'], status: 'SELECTED', rationale: 'Keeps 15% reserve' },
    ],
    adr: {
      decision: 'Select OPT_B',
      drivers: ['Headroom margin'],
      alternatives_considered: ['OPT_A'],
      why_chosen: 'Maintains physical reserve',
      consequences: ['Explicit port contracts'],
      follow_ups: ['Verify post-PEX'],
    },
    meso_slack_plan: [{ pair: ['W_rf', 'W_dig'], axes: ['area_um2'], rationale: 'Allowed transfer' }],
    plot_plan: [{ plot_id: 'PLT_1', title: 'Margin', kind: 'corner', x_axis: 'corner', y_axis: 'uV', sweeps_planned: 9, spec_limit_overlay: '>=5000uV' }],
    planned_coverage: [{ test_id: 'COV_A', test: 'PVT sweep', work: 'W_rf', planned: 9, require_dut_sha256: true, note: 'All PVT' }],
    pre_mortem: [
      { id: 'PM-1', category: 'physics_cliff', scenario: 'ss corner drop', impact: 'headroom fail', mitigation_summary: 'Check ss corner', mitigation_ref: { kind: 'work_corner', work: 'W_rf', target: 'ss' } },
      { id: 'PM-2', category: 'reward_hacking', scenario: 'TB tamper', impact: 'false pass', mitigation_summary: '1-byte lock', mitigation_ref: { kind: 'write_scope_lock', work: 'Top', target: 'verify' } },
      { id: 'PM-3', category: 'reward_hacking', scenario: 'Stale netlist', impact: 'wrong DUT', mitigation_summary: 'Bind DUT hash', mitigation_ref: { kind: 'dut_equivalence', work: 'W_rf', target: 'COV_A' } },
    ],
    assumptions_and_exclusions: [
      { id: 'EX-1', scope: 'Coil', summary: 'Fixed 2x2 inductor area assumed from PDK macro', accepted_at_hg1: true, must_verify_in_work: false },
    ],
  };

  const mockHeadFiles = {
    'prism.json': JSON.stringify({
      schema: 'prism.project/v1',
      mode: 'chip',
      ci_sha: 'a'.repeat(40),
      models: {
        'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
        'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
        'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
      },
    }),
    'governance/contract.json': JSON.stringify({ chip_name: 'ttihp27a-ble-beacon', epoch: 1 }),
    'governance/plan.json': JSON.stringify({ schema: 'prism.development-plan/v1', epoch: 1 }),
    'governance/dag.yaml': 'epoch: 1\nnodes: []\n',
    'governance/budget.yaml': 'schema: prism.budget/v1\nepoch: 1\ntotal:\n  area_um2: 131620\nallocations:\n  W_rf:\n    area_um2: 64000\n  W_dig:\n    area_um2: 32000\n',
    'governance/floorplan.yaml': 'tile_um: [200, 200]\n',
  };

  function makeScenarioCtx(sessionId, { evidenceStatus = 'EVIDENCE_READY', challengeSeq = ['PASS'], criticSeq = ['APPROVE'], criticP0 = [] }) {
    let chIdx = 0;
    let crIdx = 0;
    const ac = new AbortController();
    return {
      run: { runId: `run-${sessionId}`, sessionId, signal: ac.signal },
      phase() {},
      async evidence(body) { return { sha256: createHash('sha256').update(typeof body === 'string' ? body : JSON.stringify(body)).digest('hex'), bytes: body.length }; },
      async shell(cmd, opts = {}) {
        if (cmd.startsWith('git rev-parse HEAD')) return { exitCode: 0, stdout: COMMIT + '\n', stderr: '' };
        if (cmd.startsWith('git status --porcelain')) return { exitCode: 0, stdout: '', stderr: '' };
        if (cmd.includes('git show "HEAD:$PRISM_HEAD_FILE"')) {
          const rel = opts.env?.PRISM_HEAD_FILE;
          if (rel && rel in mockHeadFiles) return { exitCode: 0, stdout: mockHeadFiles[rel], stderr: '' };
          return { exitCode: 128, stdout: '', stderr: 'not found' };
        }
        if (cmd.includes('interview-check')) {
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema: 'prism.interview-gate/v1',
              project: 'ttihp27a-ble-beacon',
              epoch: 1,
              intent_sha256: '2'.repeat(64),
              interview_skipped: cmd.includes('--skip-interview'),
              weighted_clarity_permille: 950,
              scored_by: { role: 'architect', agent: 'gemini-4-carbon', independent: false },
              dimensions: [{ dimension: 'specs', label: '仕様', clarity_permille: 950, open_questions_count: 0 }],
              ready_for_ralplan: true,
            }),
            stderr: '',
          };
        }
        if (cmd.includes('compile-graph')) {
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema: 'prism.compiled-graph/v1',
              work_order: ['W_rf', 'W_dig'],
              parallel_waves: [['W_rf', 'W_dig']],
              integration_node: 'I_ble',
            }),
            stderr: '',
          };
        }
        if (cmd.includes('ralplan-evidence')) {
          return {
            exitCode: evidenceStatus === 'EVIDENCE_READY' ? 0 : 1,
            stdout: JSON.stringify({
              schema: 'prism.ralplan-evidence/v1',
              commit_sha: COMMIT,
              snapshot_sha256: SNAP,
              min_reserve_permille: 150,
              budget_check_verdict: evidenceStatus === 'EVIDENCE_READY' ? 'Pass' : 'Fail',
              axis_reserves: [{ axis: 'area_um2', used: 96000, total: 131620, raw_reserve_permille: 270 }],
              status: evidenceStatus,
              blocked_reasons: evidenceStatus === 'EVIDENCE_READY' ? [] : [{
                code: 'WORK_CONTROLS_FAILED',
                target: 'W_rf',
                node: 'work:W_rf',
                actual: '対照見本失敗 1 件',
                threshold: 'good=Pass / bad=Fail',
                next_action: 'verify/fixtures/W_rf/{good,bad} を修正してください',
                owner: 'ai',
              }],
              feasibility_evidence: { snapshot_sha256: SNAP, report_sha256: '3'.repeat(64), report: { verdict: 'FEASIBLE' } },
              walking_skeleton_evidence: { snapshot_sha256: SNAP, l1_passed: evidenceStatus === 'EVIDENCE_READY', failed_works: evidenceStatus === 'EVIDENCE_READY' ? [] : ['W_rf'] },
            }),
            stderr: '',
          };
        }
        if (cmd.includes('schema --name')) {
          const sname = opts.env?.PRISM_SCHEMA_NAME;
          const schemaMap = {
            planner_blueprint: {
              type: 'object',
              additionalProperties: false,
              required: ['principles', 'decision_drivers', 'options', 'adr', 'meso_slack_plan', 'plot_plan', 'planned_coverage', 'pre_mortem', 'assumptions_and_exclusions'],
              properties: {
                principles: { type: 'array' },
                decision_drivers: { type: 'array' },
                options: { type: 'array' },
                adr: { type: 'object' },
                meso_slack_plan: { type: 'array' },
                plot_plan: { type: 'array' },
                planned_coverage: { type: 'array' },
                pre_mortem: { type: 'array' },
                assumptions_and_exclusions: { type: 'array' },
              },
            },
            challenger_review: {
              type: 'object',
              additionalProperties: false,
              required: ['model', 'snapshot_sha256', 'verdict', 'requires_repo_edit', 'steelman_summary', 'work_convergence_ok', 'concerns'],
              properties: {
                model: { type: 'string' },
                snapshot_sha256: { type: 'string' },
                verdict: { type: 'string' },
                requires_repo_edit: { type: 'boolean' },
                steelman_summary: { type: 'string' },
                work_convergence_ok: { type: 'boolean' },
                concerns: { type: 'array' },
              },
            },
            critic_review: {
              type: 'object',
              additionalProperties: false,
              required: ['model', 'snapshot_sha256', 'verdict', 'requires_repo_edit', 'p0_loopholes', 'p1_findings', 'macro_guards_verified', 'rationale'],
              properties: {
                model: { type: 'string' },
                snapshot_sha256: { type: 'string' },
                verdict: { type: 'string' },
                requires_repo_edit: { type: 'boolean' },
                p0_loopholes: { type: 'array' },
                p1_findings: { type: 'array' },
                macro_guards_verified: { type: 'boolean' },
                rationale: { type: 'string' },
              },
            },
          };
          return { exitCode: 0, stdout: JSON.stringify(schemaMap[sname] ?? { type: 'object', additionalProperties: false, properties: {} }), stderr: '' };
        }
        if (cmd.includes('schema --validate')) {
          return { exitCode: 0, stdout: JSON.stringify({ valid: true, errors: [], payload_sha256: '4'.repeat(64) }), stderr: '' };
        }
        if (cmd.includes('ralplan-check')) {
          return { exitCode: 0, stdout: JSON.stringify({ review_dissent: opinions(opts), freeze_allowed: true, hard_blockers: [], pending_checks: [] }), stderr: '' };
        }
        throw new Error(`Unexpected shell cmd: ${cmd}`);
      },
      async agent(_prompt, options) {
        const mode = options?.prismMode;
        const input = JSON.parse(_prompt.split('\n').at(-1));
        if (mode === 'pre_hg1_plan' && input.previous) return replyToIssues(input);
        if (mode === 'pre_hg1_plan') return BLUEPRINT;
        if (mode === 'pre_hg1_challenge') {
          const verdict = challengeSeq[Math.min(chIdx++, challengeSeq.length - 1)];
          return {
            model: 'google-ai-ultra/gemini-4-carbon',
            snapshot_sha256: SNAP,
            verdict,
            requires_repo_edit: false,
            steelman_summary: 'Reviewed plan',
            work_convergence_ok: verdict === 'PASS',
            concerns: verdict === 'REVISE' ? ['gap: missing coil Q factor source'] : [],
          };
        }
        if (mode === 'pre_hg1_model_probe') return { ok: true };
        if (mode === 'pre_hg1_critic') {
          const verdict = criticSeq[Math.min(crIdx++, criticSeq.length - 1)];
          return {
            model: 'openai-codex/gpt-6.3-astra',
            snapshot_sha256: SNAP,
            verdict,
            requires_repo_edit: false,
            p0_loopholes: verdict === 'REJECT' ? criticP0 : [],
            p1_findings: ['Document corner assumptions'],
            macro_guards_verified: verdict === 'APPROVE',
            rationale: verdict === 'APPROVE' ? 'Clean independent audit' : 'P0 loophole detected',
          };
        }
        throw new Error(`Unexpected agent mode: ${mode}`);
      },
    };
  }

  async function runWithRealDashboard(sessionId, args, scenarioOpts) {
    const hooks = {};
    let command;
    registerDashboard({
      on(type, fn) { hooks[type] = fn; },
      events: { on() {} },
      registerCommand(_name, spec) { command = spec.handler; },
    });
    let url = '';
    const uiCtx = { sessionManager: { getSessionId: () => sessionId }, ui: { notify(v) { url = v; } } };
    await command('', uiCtx);
    for (let i = 0; i < 100 && !url; i++) await pause(30);
    assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/#/);
    const { origin, hash } = new URL(url);
    const headers = { 'X-Prism-Session': hash.slice(1) };

    // Keep the owner baseline out of the /tmp file shared with other test files.
    try {
      const res = await prismPreHg1Ralplan.run({ cache_dir: join(tmpDir, 'cache', sessionId), ...args }, makeScenarioCtx(sessionId, scenarioOpts));
      await pause(120);
      const snap = await (await fetch(origin + '/api/state', { headers })).json();
      return { res, snap };
    } finally {
      await command('stop', uiCtx).catch(() => {});
      hooks.session_shutdown?.();
    }
  }

  // Scenario 1: Interview skipped -> Consensus in iter 1
  const s1 = await runWithRealDashboard('e09-s1', { skip_interview: true, max_iterations: 2 }, {
    evidenceStatus: 'EVIDENCE_READY', challengeSeq: ['PASS'], criticSeq: ['APPROVE'],
  });
  assert.equal(s1.res.report.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(s1.snap.project, 'ttihp27a-ble-beacon');
  assert.equal(s1.snap.interview_detail.skipped, true);
  assert.equal(s1.snap.interview_detail.essentials.length, 6);
  assert.equal(s1.snap.pre_hg1_pipeline.stages.map(s => s.id).join(','), 'interview,plan,evidence,challenge,critic,consensus,hg1_dossier');
  assert.equal(s1.snap.pre_hg1_pipeline.stages[0].status, 'skipped');
  assert.equal(s1.snap.pre_hg1_pipeline.stages[5].status, 'done');
  assert.ok(s1.snap.charts.length > 0 && s1.snap.charts[0].rows[0].metric === 'area_um2');
  assert.ok(!JSON.stringify(s1.snap).includes('SKY130A'));
  assert.ok(!JSON.stringify(s1.snap).includes('I_dac'));

  // Scenario 2: Challenger REVISE iter 1 -> Consensus iter 2 (iter 1 history MUST remain!)
  const s2 = await runWithRealDashboard('e09-s2', { skip_interview: true, max_iterations: 3 }, {
    evidenceStatus: 'EVIDENCE_READY', challengeSeq: ['REVISE', 'PASS'], criticSeq: ['APPROVE'],
  });
  assert.equal(s2.res.report.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(s2.snap.ralplan_iterations.length, 2);
  assert.equal(s2.snap.ralplan_iterations[0].status, 'REVISED');
  assert.match(s2.snap.ralplan_iterations[0].challenger.concerns[0], /gap/);
  assert.equal(s2.snap.ralplan_iterations[0].planner.assumptions.length, 1);
  assert.equal(s2.snap.ralplan_iterations[1].status, 'CONSENSUS');
  // E-04: Critic worker must be attached to 'ralplan', NEVER 'hg2'!
  const criticWorkers = s2.snap.workers.filter(w => w.role === 'critic');
  assert.ok(criticWorkers.length >= 1);
  assert.ok(criticWorkers.every(w => w.node === 'ralplan'));
  assert.equal(s2.snap.role_models.same_planner_challenger_model, true);

  // Scenario 3: Critic REJECT with P0 loophole
  const s3 = await runWithRealDashboard('e09-s3', { skip_interview: true, max_iterations: 1 }, {
    evidenceStatus: 'EVIDENCE_READY', challengeSeq: ['PASS'], criticSeq: ['REJECT'], criticP0: ['P0: missing worst-corner noise check'],
  });
  assert.equal(s3.res.report.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(s3.snap.ralplan_iterations[0].critic.verdict, 'REJECT');
  assert.match(s3.snap.ralplan_iterations[0].critic.p0_loopholes[0], /missing worst-corner/);
  assert.equal(s3.snap.states.hg1, 'READY_TO_FREEZE');

  // Scenario 4: MECHANICAL_BLOCKED (0 LLM calls, pipeline evidence stopped, blocked_reasons visible)
  const s4 = await runWithRealDashboard('e09-s4', { skip_interview: true, max_iterations: 2 }, {
    evidenceStatus: 'MECHANICAL_BLOCKED',
  });
  assert.equal(s4.res.report.status, 'MECHANICAL_BLOCKED');
  assert.equal(s4.snap.pre_hg1_pipeline.stages.find(s => s.id === 'evidence').status, 'stopped');
  assert.equal(s4.snap.ralplan_iterations, undefined);
  assert.equal(s4.snap.blocked_reasons[0].code, 'WORK_CONTROLS_FAILED');
  assert.equal(s4.snap.states.hg1, 'plan_incomplete');
  assert.ok(!JSON.stringify(s4.snap).includes('SKY130A'));
  assert.ok(!JSON.stringify(s4.snap).includes('I_dac'));
});
