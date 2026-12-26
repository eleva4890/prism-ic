import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { prismGuardHooks, roles } from '../hooks/prismGuardHooks.ts';
import { prismRefineBlock } from '../functions/prismRefineBlock.ts';

process.env.PRISM_MODE = 'mock';
process.env.PRISM_CI_SHA = 'b'.repeat(40);
const { prepare, priority } = prismGuardHooks.agentPreparationHooks.prismGuard;
const { setup } = prismGuardHooks.agentSetupHooks.prismGuard;
const configuration = () => ({ skills: [], extensions: [], systemPromptAppend: 'role' });
const context = (role, prismMode) => ({
  options: { role, prismMode }, projectTrusted: true,
  defaults: { modelAliases: { [role]: 'test/model:high' } },
});

test('three model-free roles and narrowing-only tools', () => {
  const folder = new URL('../roles/', import.meta.url);
  assert.deepEqual(readdirSync(folder).sort(), [...roles].map(r => `${r}.md`).sort());
  assert.equal(priority, 20);
  assert.equal(prismGuardHooks.agentSetupHooks.prismGuard.priority, 10);
  for (const role of roles) {
    assert.doesNotMatch(readFileSync(new URL(`${role}.md`, folder), 'utf8'), /^model:|gpt-|openai/m);
    const sessionInput = { tools: ['read', 'edit', 'write', 'bash', 'unknown'],
      customTools: [{name: 'write'}, {name: 'read'}], resultTool: {name: 'workflow_result'} };
    setup({ options: { role }, sessionInput });
    assert.deepEqual(sessionInput.tools, []);
    assert.deepEqual(sessionInput.customTools, []);
    assert.equal(sessionInput.resultTool.name, 'workflow_result');
  }
});

test('mode ownership, trust, aliases and isolation', () => {
  for (const [mode, role] of Object.entries({plan_charter: 'prism-architect', work_refine: 'prism-builder',
    work_audit: 'prism-reviewer', edv_distill: 'prism-architect',
    edv_verify: 'prism-reviewer', hg1_audit: 'prism-reviewer', hg2_audit: 'prism-reviewer'})) {
    const cfg = configuration();
    prepare(cfg, context(role, mode));
    assert.match(cfg.systemPromptAppend, /^role\n.+/);
    assert.equal(cfg.model, 'test/model:high');
    assert.deepEqual(cfg.contextFiles, []);
    assert.deepEqual(cfg.extensions, ['!*']);
    for (const other of roles) if (other !== role) assert.throws(() => prepare(configuration(), context(other, mode)));
  }
  const ctx = context('prism-builder');
  assert.throws(() => prepare(configuration(), { ...ctx, projectTrusted: false }));
  assert.throws(() => prepare(configuration(), { ...ctx, defaults: { modelAliases: {} } }));
  assert.throws(() => prepare(configuration(), context('prism-orchestrator')));
  const cfg = configuration();
  prepare(cfg, context('unrelated'));
  assert.deepEqual(cfg, configuration());
});

test('Stage 1 pass, invalid result and blocked checks never invoke a model; shell input is data only', async t => {
  const previous = process.env.PRISM_CLI;
  t.after(() => { if (previous === undefined) delete process.env.PRISM_CLI; else process.env.PRISM_CLI = previous; });
  process.env.PRISM_CLI = '/trusted/bin/prism';
  const request = { node: 'W_frontend', base: 'a'.repeat(40) };
  const report = { schema: 'prism.gate-result/v1', run: 'full', domain: 'mock', can_promote: false,
    node: request.node, base_sha: request.base, result: 'Pass', failures: [], evidence_sha256: 'e'.repeat(64) };
  let archived = 0;
  const ctx = {
    phase() {}, withWorktree: async (_, fn) => fn(),
    shell: async (cmd, { env }) => {
      assert.ok(!cmd.includes(request.node));
      assert.equal(env.PRISM_NODE, request.node);
      return { exitCode: 1, stdout: JSON.stringify(report) };
    },
    evidence: async data => { assert.deepEqual(data, report); archived++; return { ref: 'test' }; },
  };
  await assert.rejects(prismRefineBlock.run({ ...request, model: 'override' }, ctx), /Invalid Work/);
  const success = { ...ctx, shell: async () => ({ exitCode: 0, stdout: JSON.stringify(report) }) };
  assert.deepEqual((await prismRefineBlock.run(request, success)).report, report);
  await assert.rejects(prismRefineBlock.run(request, ctx), /Unexpected gate/);
  report.result = 'Fail';
  await assert.rejects(prismRefineBlock.run(request, ctx), /Unexpected gate/);
  report.result = 'Pass';
  report.can_promote = true;
  await assert.rejects(prismRefineBlock.run(request, success), /Unexpected gate/);
  await assert.rejects(prismRefineBlock.run(request, { ...ctx, shell: async () => ({ exitCode: 2 }) }), /blocked/);
  process.env.PRISM_CLI = './prism';
  await assert.rejects(prismRefineBlock.run(request, ctx), /External PRISM_CLI/);
  assert.equal(archived, 1);
});
