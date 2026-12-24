import {nextChild} from './worker-fixture.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync, writeFileSync, rmSync, readFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {checkDaemon, checkImage, hasInterop, runFlags} from '../functions/docker.ts';
const {work} = await import('../functions/worker.ts');

const ctx = {run: {sessionId: 'offline', signal: new AbortController().signal}};
const job = {role: 'prism-architect', limit: 1, instruction: 'audit', data: {hint:'arbitrary & input'}};

test('all enabled WSL and /init handlers are rejected, including late registrations', t => {
  const dir = mkdtempSync(join(tmpdir(), 'prism-handlers-'));
  t.after(() => rmSync(dir, {recursive:true}));
  assert.equal(hasInterop(dir), false);
  writeFileSync(join(dir,'python'), 'enabled\ninterpreter /usr/bin/python3\n');
  for (const name of ['WSLInterop', 'WSLInterop-late', 'custom']) {
    const path = join(dir, name);
    const interpreter = name === 'custom' ? '/init' : '/other';
    writeFileSync(path, 'enabled\ninterpreter '+interpreter+'\n');
    assert.equal(hasInterop(dir), true);
    writeFileSync(path, 'disabled\ninterpreter '+interpreter+'\n');
    assert.equal(hasInterop(dir), false);
  }
});

test('a matching label does not permit additional image environment', () => {
  const hash = createHash('sha256');
  for (const file of ['isolation.mjs', 'worker.mjs']) hash.update(readFileSync(new URL('../'+file, import.meta.url)));
  const config = {User:'65532:65532', Labels:{'prism.worker':hash.digest('hex')},
    Env:['PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin']};
  checkImage(config);
  for (const change of [{Env:[...config.Env,'NODE_OPTIONS=--inspect']},{Labels:{}},{Healthcheck:{}},{User:'0'}]) {
    assert.throws(() => checkImage({...config,...change}), /blocked/);
  }
});

test('quoted prompts are bound once without exceeding the frame size by double encoding', async () => {
  const data = '"'.repeat(300000);
  await work(ctx,{...job, data},async prompt => {
    assert.equal(prompt, 'audit\n'+JSON.stringify(data));
    return {ok:true};
  });
});

test('only rootless, filtered, cgroup-bound daemons and fixed flags', () => {
  const info = {version:'2', driver:'systemd', security:['name=rootless', 'name=seccomp,profile=builtin']};
  checkDaemon(info);
  for (const bad of [{version:'1'}, {driver:'none'}, {security:info.security.slice(1)}, {security:['name=rootless']}]) {
    assert.throws(() => checkDaemon({...info,...bad}), /blocked/);
  }
  const flags = runFlags();
  for (const f of ['--network=none','--read-only','--cap-drop=ALL','--user=65532:65532','--security-opt=no-new-privileges']) {
    assert.ok(flags.includes(f));
  }
  assert.doesNotMatch(flags.join(' '), /--privileged|--volume|--mount|--device|--env|docker.sock/);
});

test('untrusted frames cannot add a tool or inference, truncate, or exceed the bound', async () => {
  for (const code of [
    'console.log(JSON.stringify({ type:"approve" }))',
    'console.log(JSON.stringify({type:"ready"}));console.log(JSON.stringify({type:"infer",prompt:"other"}))',
    'process.stdout.write("a".repeat(1048577))',
    'process.stdout.write("{")',
    'process.exit(3)',
  ]) {
    nextChild(code);
    await assert.rejects(work(ctx,job,assert.fail), /Worker/);
  }
  for (const bad of [{role:'approve'}, {limit:2}, {role:'prism-builder'}]) {
    await assert.rejects(work(ctx,{...job,...bad},assert.fail), /Worker/);
  }
});

test('independent roles can only return the bound model response', async () => {
  const results = await Promise.all(['prism-architect','prism-reviewer'].map(role =>
    work(ctx, {...job,role}, async prompt => {
      assert.equal(prompt, 'audit\n'+JSON.stringify(job.data));
      return {answer:role};
    })));
  assert.deepEqual(results,[{answer:'prism-architect'},{answer:'prism-reviewer'}]);
});

test('builder budget and scoped feedback, no second call after final or invalid trial', async () => {
  const strategy = {topology_class:'lane'};
  const build = {...job, role:'prism-builder',limit:2,data:{context:{x:1},strategy}};
  let count = 0;
  const lane = await work(ctx,build,async prompt => {
    count++;
    if (count === 2) assert.equal(prompt,'audit\n'+JSON.stringify({strategy,feedback:{metric:1}}));
    return {proposal:{...strategy,sizing:count}};
  },async (proposals,n) => {
    assert.equal(proposals.length,n);
    return {lane:{status:n === 1 ? 'retry':'pass'},feedback:{metric:n}};
  });
  assert.equal(count,2);
  assert.equal(lane.status,'pass');
  await assert.rejects(work(ctx,build,async () => ({proposal:{topology_class:'other'}}),assert.fail));
  await assert.rejects(work(ctx,{...build,limit:1},async () => ({proposal:strategy}),
    async () => ({lane:{status:'retry'},feedback:{}})));
});

test('no successful completion after a valid candidate followed by extra output or failure', async () => {
  for (const end of ['console.log("extra")', 'process.exitCode = 9']) {
    nextChild(`
      const lines = require('node:readline').createInterface({input: process.stdin});
      console.log('{"type":"ready"}');
      let id;
      lines.on('line', line => {
        const v = JSON.parse(line);
        if (!id) {
          id = v.id;
          const prompt = v.instruction + '\\n' + JSON.stringify(v.data);
          const digest = require('node:crypto').createHash('sha256').update(JSON.stringify(prompt)).digest('hex');
          console.log(JSON.stringify({id, type:'infer', turn:1, digest}));
          return;
        }
        const digest = require('node:crypto').createHash('sha256').update(line).digest('hex');
        console.log(JSON.stringify({id, type:'candidate', turn:1, digest}));
        ${end};
        lines.close();
      });
    `);
    let calls = 0;
    await assert.rejects(work(ctx, job, async () => { calls++; return {answer:1}; }), /Worker/);
    assert.equal(calls, 1);
  }
});

test('abort before launch, while inferring or during a trial never advances the Worker', async () => {
  const strategy = {topology_class:'sense'};
  const build = {...job, role:'prism-builder', limit:2, data:{context:{x:1},strategy}};
  for (const stop of ['before', 'infer', 'trial']) {
    const controller = new AbortController();
    const context = {run:{...ctx.run, signal:controller.signal}};
    const calls = [];
    if (stop === 'before') controller.abort();
    await assert.rejects(work(context, build, async () => {
      calls.push('infer');
      if (stop === 'infer') controller.abort();
      return {proposal:strategy};
    }, async () => {
      calls.push('trial');
      if (stop === 'trial') controller.abort();
      return {lane:{status:'retry'},feedback:{}};
    }), {name:'AbortError'});
    assert.deepEqual(calls, stop === 'before' ? [] : stop === 'infer' ? ['infer'] : ['infer', 'trial']);
  }
});

test('abort releases an unresponsive Worker and discards late inference', {timeout: 5000}, async () => {
  const controller = new AbortController();
  const context = {run:{...ctx.run, signal:controller.signal}};
  let finish;
  const pending = work(context, job, () => new Promise(resolve => {
    finish = resolve;
    controller.abort();
  }));
  await assert.rejects(pending, {name:'AbortError'});
  finish({answer:'late'});
});
