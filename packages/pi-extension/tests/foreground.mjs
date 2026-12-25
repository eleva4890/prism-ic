// The pinned Workflow tool persists its own records. The model session is offline.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createEventBus } from '@earendil-works/pi-coding-agent';
import { registerWorkflowRoles } from '@piewf/pi-ext-roles/workflow';
import * as registry from 'pi-extensible-workflows/registry';
import host from '../node_modules/pi-extensible-workflows/dist/src/host.js';
import { runsDirectory } from '../node_modules/pi-extensible-workflows/dist/src/paths.js';
import extension from '../index.ts';

export async function foreground(temp, cwd) {
  // Same owner-only path convention as handoff.selected. No real Pi home or credentials.
  const path = join(temp, 'work-review.json');
  const raw = readFileSync(path);
  const pin = createHash('sha256').update(raw).digest('hex');
  Object.assign(process.env, {PRISM_MODE: 'undine', PRISM_ENGINE_ROOT: temp, PRISM_ENGINE_SHA: '6'.repeat(40),
    PRISM_CI_SHA: '7'.repeat(40), PRISM_WORK_REVIEW_SHA256: pin, PRISM_WORK_REVIEW_FILE: path});
  const home = mkdtempSync('/var/tmp/prism-pi.' + randomUUID().slice(0, 2));
  const mask = process.umask(0o077);
  try {
    await exercise(home, cwd, pin);
  } finally {
    process.umask(mask);
    rmSync(home, {recursive: true, force: true});
  }
}

async function exercise(home, cwd, pin) {
  const session = randomUUID();
  const events = new Map(), tools = new Map();
  const pi = {
    events: createEventBus(),
    registerCommand() {}, registerEntryRenderer() {}, registerShortcut() {}, appendEntry() {},
    sendMessage() { assert.fail('unexpected background delivery'); },
    getActiveTools: () => ['workflow'], getThinkingLevel: () => 'high',
    registerTool(tool) { tools.set(tool.name, tool); },
    on(name, fn) { if (!events.has(name)) events.set(name, []); events.get(name).push(fn); },
  };
  let verdict, calls = 0;
  const transport = {
    id: 'local',
    async createSession(prepared) {
      assert.deepEqual(prepared.tools, []);
      assert.equal(prepared.resultTool.name, 'workflow_result');
      assert.equal(prepared.model.model, 'gpt-6.3-astra');
      const assistant = {role: 'assistant', stopReason: 'stop'};
      const listeners = new Set();
      const emit = event => { for (const fn of listeners) fn(event); };
      const tool = {toolCallId: 'fixture', toolName: 'workflow_result'};
      assert.equal(prepared.options.role, 'prism-reviewer');
      assert.equal(prepared.options.prismMode, 'hg2_audit');
      assert.equal(prepared.options.retries, 0);
      assert.equal(prepared.options.timeoutMs, 600000);
      return {
        reference: {transport: 'local', sessionId: randomUUID()},
        getState: () => ({model: prepared.model, tools: ['workflow_result']}),
        getSessionStats: () => ({tokens: {input: 1, output: 1, cacheRead: 0, cacheWrite: 0, total: 2}, cost: 0.001}),
        getLastAssistant: () => assistant,
        subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
        async abort() {}, async dispose() {}, async steer() { assert.fail('unexpected steering'); },
        async prompt() {
          calls++;
          emit({type: 'agent_start'});
          emit({type: 'tool_execution_start', ...tool});
          await prepared.resultTool.execute('fixture', {
            verdict, axes: {cross_block_coupling: '負荷', transient_modes: '起動', corner_statistics: '分散',
              fidelity_gaps: '寄生', tb_integrity: '固定'},
            falsification_scenarios: ['低電源', '高温', '同時起動'], unverified_blind_spots: ['結合'],
            assertion_candidate: '遅延上限',
          });
          emit({type: 'tool_execution_end', ...tool, isError: false});
          emit({type: 'agent_end'});
          return {assistant};
        },
      };
    },
  };
  const {modelAliases} = JSON.parse(readFileSync(join(cwd, '.pi/pi-extensible-workflows/settings.json')));
  const models = Object.values(modelAliases).map(alias => {
    const [provider, ...rest] = alias.split(':')[0].split('/');
    return {provider, id: rest.join('/')};
  });
  const ctx = {cwd, hasUI: false, model: models.find(m => m.provider === 'openai-codex'),
    modelRegistry: {getAll: () => models, getAvailable: () => models},
    isProjectTrusted: () => true, sessionManager: {getSessionId: () => session}};
  host(pi, home, undefined, transport, process.env.PI_CODING_AGENT_DIR);
  registerWorkflowRoles(pi, registry);
  extension(pi);
  async function emit(type) { for (const fn of events.get(type) ?? []) await fn({type}, ctx); }
  await emit('session_start');
  try {
    for (verdict of ['PASS', 'WARN', 'VETO']) {
      calls = 0;
      const result = await tools.get('workflow').execute(randomUUID(), {
        name: 'tapeout-gate', scriptPath: 'workflows/tapeout-gate.js', foreground: true,
        budget: {agentLaunches: {hard: 1}}, args: {work_review_sha256: pin},
      }, AbortSignal.timeout(30000), undefined, ctx);
      assert.ok(result.structuredContent?.runId, 'missing foreground run');
      assert.equal(calls, 1);
      const run = join(runsDirectory(cwd, session, home), result.structuredContent.runId);
      execFileSync('python3', ['-c', `
from pathlib import Path
import sys
sys.path[:0] = ['tests', 'tests_legacy']
from test_hg2_audit import check_persisted
check_persisted(*map(Path, sys.argv[1:4]), sys.argv[4])
`, cwd, home, run, verdict], {stdio: 'inherit', cwd: fileURLToPath(new URL('../../prism-cli/', import.meta.url))});
    }
  } finally {
    await emit('session_shutdown');
  }
}
