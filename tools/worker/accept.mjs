// Offline acceptance only. No launcher substitutions, model provider, chip or approval state.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {once} from 'node:events';
import {setTimeout as delay} from 'node:timers/promises';
import {diagnose, launch, probe} from '../../packages/pi-extension/functions/docker.ts';
import {work} from '../../packages/pi-extension/functions/worker.ts';
import {registerDashboard} from '../../packages/pi-extension/functions/dashboard.ts';

assert.ok(process.env.PRISM_CLI?.startsWith('/'), 'set PRISM_CLI to the acceptance CLI');
assert.ok(!process.env.PRISM_TEST_DOCKER_IMAGE);
process.env.PRISM_MODE = 'mock';
process.env.PRISM_CI_SHA = 'a'.repeat(40);
probe();
const {host, image} = diagnose();
const containers = () => execFileSync('/usr/bin/docker', [...host, 'ps', '-aq',
  '--filter', 'ancestor=' + image, '--filter', 'name=prism-worker-'],
  {encoding:'utf8', timeout:10000, env:{PATH:'/usr/bin:/bin', DOCKER_CONFIG:'/nonexistent'}})
  .trim().split('\n').filter(Boolean);
const wait = async predicate => {
  for (let i = 0; i < 100; i++) {
    if (await predicate()) return;
    await delay(50);
  }
  assert.fail('acceptance condition timed out');
};
assert.equal(containers().length, 0, 'use an idle acceptance daemon');
let command, shutdown, url;
registerDashboard({
  registerCommand(_, spec) { command = spec.handler; },
  on(name, fn) { if (name === 'session_shutdown') shutdown = fn; },
  events: { on() {} },
});
const ctx = {run: {sessionId:'acceptance', signal:new AbortController().signal}};
try {
  await command('', {sessionManager:{getSessionId:()=>ctx.run.sessionId}, ui:{notify(value){ url = value; }}});
  await wait(() => url);
  const {origin, hash} = new URL(url);
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  const workers = async () => {
    const res = await fetch(origin + '/api/state', {
      headers: {'X-Prism-Session':hash.slice(1), Origin:origin}, signal:AbortSignal.timeout(3000),
    });
    assert.equal(res.status, 200);
    return (await res.json()).workers;
  };
  const job = lane => ({role:'prism-builder', instruction:'offline', limit:1,
    data:{strategy:{topology_class:lane}}});
  const reason = new Error('cancelled before launch');
  const aborted = {run: {...ctx.run, signal: AbortSignal.abort(reason)}};
  await assert.rejects(work(aborted, job('pre-cancel'), assert.fail, assert.fail), error => error === reason);
  assert.equal(containers().length, 0);
  console.log('PASS aborted run rejected before Worker launch');

  let observed = 0;
  const results = await Promise.all(['first','second'].map(lane =>
    work(ctx, job(lane), async () => {
      await wait(async () => (await workers()).filter(w => w.state === 'running').length === 2);
      assert.equal(containers().length, 2);
      observed++;
      await wait(() => observed === 2);
      return {proposal:{topology_class:lane}};
    }, async proposals => ({lane:{status:'pass', name:proposals[0].topology_class}, feedback:{}}))));
  assert.deepEqual(results.map(v => v.name), ['first','second']);
  await wait(async () => (await workers()).filter(w => w.state === 'completed').length === 2);
  await wait(() => containers().length === 0);
  console.log('PASS two simultaneous Builder containers and live dashboard, simulated responses');

  const cancelled = new Error('controller cancelled inference');
  await assert.rejects(work(ctx, job('cancel'), async () => { throw cancelled; }, assert.fail),
    error => error === cancelled);
  await wait(async () => (await workers()).filter(w => w.state === 'failed').length === 1);
  await wait(() => containers().length === 0);
  console.log('PASS controller cancellation, failed status and cleanup');

  const {child, stop} = launch();
  try {
    const signal = AbortSignal.timeout(15000);
    const closed = once(child, 'close', {signal});
    const ready = once(child.stdout, 'data', {signal});
    assert.equal(String((await ready)[0]), '{"type":"ready"}\n');
    child.stdin.end('invalid JSON\n');
    assert.deepEqual(await closed, [2, null]);
  } finally { stop(false); }
  await wait(() => containers().length === 0);
  console.log('PASS invalid transaction, exit 2 and cleanup');
} finally { shutdown(); }
