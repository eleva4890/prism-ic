import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';

// Stub Worker host before importing workflow modules (mirrors host.mjs).
await import('./worker-fixture.mjs');
const { prismPreHg1Ralplan } = await import('../functions/prismPreHg1.ts');
const { cliEnvironment } = await import('../functions/cli.ts');
const { prismGuardHooks } = await import('../hooks/prismGuardHooks.ts');

const SNAP = 'b'.repeat(64);
const VALID_BLUEPRINT = {
  summary: 'Generic low-voltage mixed-signal block with explicit margin bounds.',
  principles: ['Keep DRC/LVS fail-closed', 'Reserve >= 15% physical budget'],
  options: [
    { id: 'opt_a', label: 'Current-mode baseline', trade_off: 'Lower headroom, smaller area', selected: true },
    { id: 'opt_b', label: 'Voltage-mode alt', trade_off: 'Higher headroom, larger area', selected: false },
  ],
  pre_mortem: [
    { id: 'pm_1', risk: 'Low-VDD margin drop', binding_target: 'W_analog', mitigation: 'Check ss corner margin' },
  ],
};

function makeEnv(fn) {
  const saved = {
    PRISM_MODE: process.env.PRISM_MODE,
    PRISM_CLI: process.env.PRISM_CLI,
    PRISM_CI_SHA: process.env.PRISM_CI_SHA,
  };
  process.env.PRISM_MODE = 'chip';
  process.env.PRISM_CLI = '/usr/bin/prism';
  process.env.PRISM_CI_SHA = 'a'.repeat(40);
  return Promise.resolve()
    .then(fn)
    .finally(() => {
      for (const [k, v] of Object.entries(saved)) {
        if (v === undefined) delete process.env[k];
        else process.env[k] = v;
      }
    });
}

function makeCtx({
  interviewReady = true,
  evidenceStatus = 'EVIDENCE_READY',
  evidenceExit = 0,
  challengeSeq = ['PASS'],
  criticSeq = ['APPROVE'],
  macroSeq = [true],
} = {}) {
  const calls = [];
  const phases = [];
  const archived = [];
  let chIdx = 0;
  let crIdx = 0;
  const ac = new AbortController();
  const ctx = {
    run: { runId: 'test-pre-hg1', signal: ac.signal },
    phase(name) { phases.push(name); },
    async evidence(data) {
      const text = typeof data === 'string' ? data : JSON.stringify(data);
      const sha256 = createHash('sha256').update(text).digest('hex');
      archived.push(sha256);
      return { ref: sha256, sha256, path: sha256, bytes: Buffer.byteLength(text) };
    },
    async shell(cmd, opts) {
      calls.push({ kind: 'shell', cmd, env: opts?.env });
      if (cmd.includes('interview-check')) {
        return {
          exitCode: interviewReady ? 0 : 1,
          stdout: JSON.stringify({ ready_for_ralplan: interviewReady, ambiguity_permille: interviewReady ? 100 : 400 }),
          stderr: '',
        };
      }
      const payload = {
        schema: 'prism.ralplan-evidence/v1',
        status: evidenceStatus,
        snapshot_sha256: SNAP,
        feasibility_evidence: { snapshot_sha256: SNAP, report_sha256: 'c'.repeat(64), report: {} },
        walking_skeleton_evidence: { l1_passed: evidenceStatus === 'EVIDENCE_READY' },
        waves: evidenceStatus === 'EVIDENCE_READY' ? [['W_analog', 'W_digital']] : [],
      };
      return { exitCode: evidenceExit, stdout: JSON.stringify(payload), stderr: '' };
    },
    async agent(_prompt, options) {
      calls.push({ kind: 'agent', role: options.role, mode: options.prismMode, tools: options.tools });
      if (options.prismMode === 'pre_hg1_plan') return VALID_BLUEPRINT;
      if (options.prismMode === 'pre_hg1_challenge') {
        const verdict = challengeSeq[Math.min(chIdx++, challengeSeq.length - 1)];
        return { snapshot_sha256: SNAP, verdict, steelman_summary: 'Reviewed against evidence.', concerns: [] };
      }
      if (options.prismMode === 'pre_hg1_critic') {
        const idx = Math.min(crIdx, criticSeq.length - 1);
        const verdict = criticSeq[idx];
        const macroVerified = macroSeq[Math.min(crIdx, macroSeq.length - 1)];
        crIdx++;
        return {
          snapshot_sha256: SNAP,
          verdict,
          p0_loopholes: verdict === 'REJECT' ? ['Missing ss corner check'] : [],
          macro_guards_verified: macroVerified,
          rationale: verdict === 'REJECT' ? 'Found P0 gap' : 'Checks look solid',
        };
      }
      throw new Error(`Unexpected prismMode: ${options.prismMode}`);
    },
  };
  return { ctx, calls, phases, archived };
}

test('cliEnvironment accepts chip mode without requiring distinct Undine engine root', () =>
  makeEnv(() => {
    const env = cliEnvironment();
    assert.equal(env.PRISM_MODE, 'chip');
    assert.equal(env.PRISM_CLI, '/usr/bin/prism');
  }));

test('prismGuardHooks enforces ownership and strips tools for all Pre-HG1 modes', () => {
  const prep = prismGuardHooks.agentPreparationHooks.prismGuard.prepare;
  const setup = prismGuardHooks.agentSetupHooks.prismGuard.setup;
  for (const [mode, role] of [
    ['pre_hg1_plan', 'prism-architect'],
    ['pre_hg1_challenge', 'prism-architect'],
    ['pre_hg1_critic', 'prism-reviewer'],
  ]) {
    const cfg = { skills: [], extensions: [], contextFiles: ['x'], systemPromptAppend: '' };
    prep(cfg, {
      projectTrusted: true,
      defaults: { modelAliases: { [role]: 'openai-codex/gpt-6.3-astra:high' } },
      options: { role, prismMode: mode },
    });
    assert.equal(cfg.model, 'openai-codex/gpt-6.3-astra:high');
    assert.deepEqual(cfg.contextFiles, []);
    const sessionInput = { tools: ['bash', 'write'], customTools: ['foo'] };
    setup({ options: { role, prismMode: mode }, sessionInput });
    assert.deepEqual(sessionInput.tools, []);
    assert.deepEqual(sessionInput.customTools, []);

    const wrongRole = role === 'prism-architect' ? 'prism-reviewer' : 'prism-architect';
    assert.throws(() => prep(
      { skills: [], extensions: [], contextFiles: [], systemPromptAppend: '' },
      { projectTrusted: true, defaults: { modelAliases: { [wrongRole]: 'm:high' } }, options: { role: wrongRole, prismMode: mode } },
    ), /Wrong role/);
  }
});

test('prismPreHg1Ralplan stops before any inference when interview-check fails', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ interviewReady: false });
    const { report } = await prismPreHg1Ralplan.run({ intent_path: 'governance/intent.json' }, ctx);
    assert.equal(report.status, 'INTERVIEW_INCOMPLETE');
    assert.equal(report.iterations_used, 0);
    assert.equal(report.short_circuited_at, 'interview_check');
    assert.equal(calls.filter(c => c.kind === 'agent').length, 0);
  }));

test('prismPreHg1Ralplan happy path reaches READY_FOR_HG1_DOSSIER with no promote authority', () =>
  makeEnv(async () => {
    const { ctx, calls, archived } = makeCtx();
    const { report, archive } = await prismPreHg1Ralplan.run({ min_reserve_permille: 150, max_workers: 2 }, ctx);
    assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
    assert.equal(report.iterations_used, 1);
    assert.equal(report.can_promote, false);
    assert.equal(report.can_approve_from_file, false);
    assert.equal(report.challenge_verdict, 'PASS');
    assert.equal(report.critic_verdict, 'APPROVE');
    assert.equal(calls.filter(c => c.kind === 'agent').length, 3);
    assert.equal(calls.filter(c => c.kind === 'shell').length, 1);
    assert.equal(Object.keys(archive).length, 4);
    assert.equal(archived.length, 7); // 3 structured-subagent attempt records + 4 workflow archives
  }));

test('prismPreHg1Ralplan short-circuits on ESCALATED_INFEASIBLE before Challenger and Critic', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ evidenceStatus: 'ESCALATED_INFEASIBLE', evidenceExit: 1 });
    const { report } = await prismPreHg1Ralplan.run({}, ctx);
    assert.equal(report.status, 'ESCALATED_INFEASIBLE');
    assert.equal(report.short_circuited_at, 'feasibility_study');
    assert.equal(report.challenge_verdict, null);
    assert.equal(report.critic_verdict, null);
    assert.deepEqual(calls.filter(c => c.kind === 'agent').map(c => c.mode), ['pre_hg1_plan']);
  }));

test('prismPreHg1Ralplan iterates on Challenger REVISE and succeeds on iteration 2', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ challengeSeq: ['REVISE', 'PASS'] });
    const { report } = await prismPreHg1Ralplan.run({ max_iterations: 3 }, ctx);
    assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
    assert.equal(report.iterations_used, 2);
    assert.deepEqual(
      calls.filter(c => c.kind === 'agent').map(c => c.mode),
      ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic'],
    );
  }));

test('prismPreHg1Ralplan exhausts cleanly on Critic REJECT when max_iterations is reached', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ criticSeq: ['REJECT'], macroSeq: [false] });
    const { report } = await prismPreHg1Ralplan.run({ max_iterations: 1 }, ctx);
    assert.equal(report.status, 'CRITIC_REJECTED');
    assert.equal(report.iterations_used, 1);
    assert.equal(report.critic_verdict, 'REJECT');
    assert.equal(report.can_promote, false);
    assert.deepEqual(calls.filter(c => c.kind === 'agent').map(c => c.mode), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  }));
