// Headless batch adapter for the pinned Pi host. No tools, agents or project extension loading.
import {readFileSync} from 'node:fs';
import {registerHooks} from 'node:module';
import {isAbsolute, resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {runBatches} from './parallel.ts';

async function host() {
  const version = JSON.parse(readFileSync(new URL('../node_modules/pi-extensible-workflows/package.json', import.meta.url))).version;
  if (version !== '6.4.0') throw Error('Review the Pi execution API before upgrading');
  const peers = process.env.PI_NODE_MODULES;
  if (!peers || !isAbsolute(peers)) throw Error('Set PI_NODE_MODULES to the pinned Pi test dependencies');
  const parentURL = pathToFileURL(resolve(peers, '../package.json')).href;
  const hook = registerHooks({ resolve(id, ctx, next) {
    return next(id, id.startsWith('@earendil-works/') || id.startsWith('typebox') ? {...ctx, parentURL} : ctx);
  }});
  try {
    const {WorkflowRegistry} = await import('pi-extensible-workflows/registry');
    const {withWorkflowFunctions} = await import('../node_modules/pi-extensible-workflows/dist/src/host-runtime.js');
    const {runWorkflow} = await import('../node_modules/pi-extensible-workflows/dist/src/execution.js');
    return {WorkflowRegistry, withWorkflowFunctions, runWorkflow};
  } finally {
    hook.deregister();
  }
}

export async function exercise(stage, keys, width, measure, signal = new AbortController().signal) {
  const {WorkflowRegistry, withWorkflowFunctions, runWorkflow} = await host();
  const registry = new WorkflowRegistry();
  const pending = new Set(keys);
  registry.register({version: '1.0.0', headline: 'PRISM isolated batch', functions: {
    prismMeasureBatch: {
      description: 'Exercise the trusted measurement plan',
      input: {type: 'object', properties: {}, additionalProperties: false},
      output: {type: 'object', additionalProperties: {type: 'string'}},
      run: (_args, ctx) => runBatches(ctx, stage, keys.map(key => [key, async () => {
        const result = await ctx.shell('measure-' + key);
        if (result.exitCode !== 0) throw Error('Measurement failed');
        return key;
      }]), width),
    },
  }});
  registry.freeze();
  const store = {replay: async () => undefined, complete: async () => {}};
  const bridge = withWorkflowFunctions({
    async shell(command, _options, abort, identity) {
      const key = identity.structuralPath.at(-1);
      if (command !== 'measure-' + key || !pending.delete(key)) throw Error('Unexpected Pi measurement');
      await measure(key, abort);
      return {exitCode: 0, stdout: '', stderr: ''};
    },
  }, store, {cwd: process.cwd(), runId: 'offline-measure', signal}, registry);
  const result = await runWorkflow('return await prismMeasureBatch(args);', {}, bridge, signal).result;
  if (pending.size) throw Error('Incomplete Pi measurement');
  return result;
}
