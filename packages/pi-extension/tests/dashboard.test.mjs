import test from 'node:test';
import assert from 'node:assert/strict';
import { setTimeout as pause } from 'node:timers/promises';
import { observeWorker, observeReport, observePreHg1Progress, registerDashboard } from '../functions/dashboard.ts';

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
