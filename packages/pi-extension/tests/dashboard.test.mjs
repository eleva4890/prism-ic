import test from 'node:test';
import assert from 'node:assert/strict';
import { setTimeout as pause } from 'node:timers/promises';
import { observeWorker, observeReport, registerDashboard } from '../functions/dashboard.ts';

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
