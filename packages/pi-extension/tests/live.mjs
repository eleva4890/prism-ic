// Opt-in only. Real Rootless Docker, Pi roles, local transport and provider.
// No project, model transcripts, shell bridge, checkpoint, or model-selected commands.
import assert from 'node:assert/strict';
import {execFileSync, spawnSync} from 'node:child_process';
import {randomInt, randomUUID} from 'node:crypto';
import {existsSync, mkdtempSync, readFileSync, rmdirSync} from 'node:fs';
import {registerHooks} from 'node:module';
import {join} from 'node:path';
import {setTimeout as pause} from 'node:timers/promises';
import {diagnose, probe} from '../functions/docker.ts';
import {work} from '../functions/worker.ts';
import {runBatches} from '../functions/parallel.ts';

const root = '/opt/prism-acceptance';
const agentDir = '/home/prism-worker/.pi/agent';
const model = {provider:'openai-codex', model:'gpt-6.2-sol', thinking:'medium'};
const alias = model.provider + '/' + model.model + ':' + model.thinking;
const role = 'prism-builder';
const options = {role, tools:['!*'], contextFiles:[], retries:0, timeoutMs:120000};
const lanes = ['direct','buffered'];
const schema = {type:'object', additionalProperties:false, required:['proposal'], properties:{
  proposal:{type:'object', additionalProperties:false, required:['topology_class','fingers'], properties:{
    topology_class:{type:'string', enum:lanes}, fingers:{type:'integer', minimum:1, maximum:64},
  }},
}};
let stage = 'isolation';
const timings = new Map();
const sessions = new Set();
const handles = new Set();

async function main(mode) {
  assert.ok(['--check','--run'].includes(mode) && process.argv.length === 3);
  assert.equal(process.cwd(), root);
  assert.equal(process.env.PI_CODING_AGENT_DIR, agentDir);
  assert.equal(process.env.PRISM_WORKER_IMAGE, readFileSync('/etc/prism-acceptance/worker-image','utf8').trim());
  probe();
  const {host, image} = diagnose();
  const containers = (all = false) => execFileSync('/usr/bin/docker', [...host,'ps',all ? '-aq' : '-q',
    '--filter','ancestor=' + image,'--filter','name=prism-worker-'],
    {timeout:10000, encoding:'utf8', env:{PATH:'/usr/bin:/bin',DOCKER_CONFIG:'/nonexistent'}})
    .trim().split('\n').filter(Boolean);
  assert.equal(containers(true).length, 0);
  stage = 'Pi configuration';
  const allowedSettingsKeys = new Set(['lastChangelogVersion']);
  for (const rel of ['models.json','settings.json','SYSTEM.md','APPEND_SYSTEM.md','pi-extensible-workflows/SYSTEM.md']) {
    const target = join(agentDir, rel);
    if (!existsSync(target)) continue;
    if (rel === 'settings.json') {
      let parsed;
      try { parsed = JSON.parse(readFileSync(target, 'utf8')); } catch {
        throw Object.assign(new Error('invalid settings.json'), { code: 'SETTINGS_INVALID' });
      }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw Object.assign(new Error('settings.json must be a JSON object'), { code: 'SETTINGS_INVALID' });
      }
      const forbiddenKeys = Object.keys(parsed).filter(k => !allowedSettingsKeys.has(k));
      if (forbiddenKeys.length > 0) {
        throw Object.assign(
          new Error(`disallowed keys in ${rel}: ${forbiddenKeys.join(',')}`),
          { code: `SETTINGS_KEY_${forbiddenKeys[0]}` },
        );
      }
      continue;
    }
    throw Object.assign(new Error(`unexpected Pi config file: ${rel}`), { code: `UNEXPECTED_${rel}` });
  }
  const auth = spawnSync(root + '/ci/pi/node_modules/.bin/pi',
    ['auth','check','--provider',model.provider,'--no-refresh'], {stdio:'ignore',timeout:20000});
  if (auth.status !== 0) { stage = 'Pi login required'; throw Error(); }
  const peers = new URL('../../../ci/pi/package.json', import.meta.url).href;
  registerHooks({resolve(id, ctx, next) {
    return next(id, id.startsWith('@earendil-works/') || id.startsWith('typebox') ? {...ctx,parentURL:peers} : ctx);
  }});
  assert.equal(JSON.parse(readFileSync(new URL('../node_modules/pi-extensible-workflows/package.json',import.meta.url))).version,'6.4.0');
  const {createEventBus, ModelRuntime} = await import('@earendil-works/pi-coding-agent');
  const {default: extension} = await import('../index.ts');
  const registry = await import('pi-extensible-workflows/registry');
  const {registerWorkflowRoles} = await import('@piewf/pi-ext-roles/workflow');
  const {withWorkflowFunctions} = await import('../node_modules/pi-extensible-workflows/dist/src/host-runtime.js');
  const {runWorkflow} = await import('../node_modules/pi-extensible-workflows/dist/src/execution.js');
  const {WorkflowAgentExecutor} = await import('../node_modules/pi-extensible-workflows/dist/src/agent-execution.js');
  const runtime = await ModelRuntime.create();
  await runtime.refresh({allowNetwork:false});
  const available = new Set((await runtime.getAvailable(model.provider)).map(m => m.provider + '/' + m.id));
  assert.ok(available.has(model.provider + '/' + model.model));
  assert.equal(runtime.getModel(model.provider, model.model)?.api,'openai-codex-responses');

  const cwd = mkdtempSync('/tmp/prism-pi-');
  process.chdir(cwd);
  try {
    stage = 'role setup';
    const start = [];
    const pi = {events:createEventBus(), registerCommand() {}, on(name, fn) { if (name === 'session_start') start.push(fn); }};
    registry.beginWorkflowExtensionLoading();
    registerWorkflowRoles(pi, registry);
    extension(pi);
    const trial = async (ctx, lane) => {
      const a = randomInt(2, 12), b = randomInt(2, 12);
      const increment = lane === 'direct' ? 0 : 24;
      const builder = ctx.agent.create({...options, name:'builder-' + lane, label:lane});
      return work(ctx, {role, limit:1, data:{strategy:{topology_class:lane}, a, b, increment},
        instruction:'Synthetic arithmetic test only. Submit workflow_result exactly once. In proposal copy strategy.topology_class and set fingers to a + b + increment.'},
        prompt => builder.send(prompt, {outputSchema:schema}), async ([p], turn) => {
          assert.equal(turn, 1);
          assert.equal(p.topology_class, lane);
          assert.equal(p.fingers, a + b + increment);
          return {lane:{status:'pass', lane}, feedback:{}};
        });
    };
    registry.registerWorkflowExtension({headline:'Isolated Pi acceptance',version:'1.0.0',source:import.meta.url,
      functions:{prismLiveCheck:{description:'Two isolated one-turn Builder tasks.',
        input:{type:'object',additionalProperties:false,properties:{}},
        output:{type:'object',required:lanes,properties:{direct:{type:'object'},buffered:{type:'object'}},additionalProperties:false},
        run:(_,ctx) => runBatches(ctx, 'PRISM acceptance', lanes.map(lane => [lane, () => trial(ctx,lane)]), 2),
      }}});
    for (const activate of start) await activate();
    const reg = registry.loadingRegistry();
    reg.freeze();
    const executor = new WorkflowAgentExecutor({cwd, projectTrusted:true, agentDir, tools:new Set(),
      knownModels:available, availableModels:available, model, modelAliases:{[role]:alias},
      agentPreparationHooks:reg.agentPreparationHooks(), agentSetupHooks:reg.agentSetupHooks()});
    const cfg = await executor.prepare({label:'check', workflowName:'acceptance', agentOptions:options}, cwd, undefined, 'inspection');
    assert.deepEqual(cfg.model, model);
    assert.deepEqual(cfg.tools, []);
    assert.deepEqual(cfg.contextFiles, []);
    assert.ok(cfg.systemPromptAppend.length > 100);
    console.log('READY Pi ' + alias + ', Rootless Docker and Builder policy');
    if (mode === '--check') return;

    stage = 'workflow';
    const run = {cwd, runId:randomUUID(), sessionId:randomUUID(), signal:AbortSignal.timeout(150000)};
    const bridge = withWorkflowFunctions({
      async agent(prompt, opts, signal, identity) {
        const lane = opts.label;
        assert.ok(lanes.includes(lane) && !timings.has(lane) && identity.handle && !handles.has(identity.handle));
        assert.equal(identity.turn,1);
        assert.equal(opts.role,role);
        assert.deepEqual(opts.outputSchema,schema);
        handles.add(identity.handle);
        const t = {turns:0, responses:0, delivered:0, aborted:0, unexpected:0};
        timings.set(lane,t);
        const {value, attempts} = await executor.execute(prompt, {
          agentOptions:opts, agentIdentity:identity, label:lane, workflowName:'acceptance',
          schema, retries:0, timeoutMs:120000,
          async onAttempt({liveSession, attempt, transport, setup}) {
            assert.equal(attempt,1);
            assert.equal(transport,'local');
            assert.deepEqual(setup.model,model);
            assert.deepEqual(setup.tools,['workflow_result']);
            if (!liveSession) return;
            stage = 'Pi session policy';
            assert.deepEqual(liveSession.getState().model,model);
            assert.deepEqual(liveSession.getState().tools,['workflow_result']);
            const resources = liveSession.getResourceInspection();
            assert.deepEqual(resources.extensions,[]);
            assert.deepEqual(resources.skills,[]);
            const id = liveSession.reference.sessionId;
            assert.ok(id && !sessions.has(id));
            sessions.add(id);
            liveSession.subscribe(({type,message,toolName,isError}) => {
              if (type === 'turn_start') t.start ??= performance.now();
              if (type === 'message_end' && message?.role === 'assistant') {
                if (message.stopReason === 'aborted' && t.delivered === 1 && message.usage?.output === 0) {
                  t.aborted++;
                } else {
                  t.responses++;
                  t.end ??= performance.now();
                  if (message.stopReason !== 'toolUse') t.unexpected++;
                }
              }
              if (type === 'tool_execution_end') {
                if (toolName === 'workflow_result' && !isError) t.delivered++;
                else t.unexpected++;
              }
            });
            for (let n = 0; sessions.size < 2 && n < 300; n++) await pause(50, undefined, {signal});
            assert.equal(sessions.size,2);
            assert.equal(containers().length,2);
            stage = 'provider turn';
          },
          budget:{
            beforeAttempt() {},
            beforeTurn() {
              // Pi may announce a final, already aborted turn after workflow_result.
              // Never grant a repair or continuation before the result has been accepted.
              if (++t.turns > 1) assert.ok(t.turns === 2 && t.delivered === 1 && t.responses === 1);
            },
            afterTurn() {},
            instruction() {},
          },
        }, signal);
        assert.equal(attempts.length,1);
        assert.equal(t.responses,1);
        assert.equal(t.delivered,1);
        assert.equal(t.unexpected,0);
        assert.equal(t.turns,1 + t.aborted);
        const {input,output,cacheRead,cacheWrite} = attempts[0].accounting;
        assert.ok(Number.isSafeInteger(output) && output > 0);
        t.tokens = input + output + cacheRead + cacheWrite;
        assert.ok(Number.isSafeInteger(t.tokens) && t.tokens > 0);
        return value;
      },
    }, {replay:async () => undefined, complete:async () => {}}, run, reg);
    const result = await runWorkflow('return await prismLiveCheck({});',{},bridge,run.signal).result;
    stage = 'parallel results';
    for (const lane of lanes) assert.deepEqual(result[lane], {status:'pass', lane});
    const times = lanes.map(lane => timings.get(lane));
    const overlap = Math.floor(Math.min(...times.map(t=>t.end)) - Math.max(...times.map(t=>t.start)));
    assert.ok(overlap > 0);
    assert.equal(containers(true).length,0);
    console.log(JSON.stringify({status:'passed',model:alias,lanes:2,overlap_ms:overlap,
      tokens:times.map(t=>t.tokens),aborted_after_result:times.map(t=>t.aborted),remaining_workers:0}));
  } finally {
    process.chdir(root);
    rmdirSync(cwd);
    assert.equal(containers(true).length,0);
  }
}

main(process.argv[2]).catch(error => {
  // Never print provider bodies, user credentials, prompts or answers.
  const code = /^[A-Z_]{2,48}$/.test(error?.code) ? error.code : 'FAILED';
  console.error('STOP ' + stage + ' (' + code + ')');
  for (const [lane,{turns,responses,delivered,aborted,unexpected}] of timings) {
    console.error(JSON.stringify({lane,turns,responses,delivered,aborted,unexpected}));
  }
  process.exitCode = 2;
});
