import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

// Stub Worker host before importing workflow modules (mirrors host.mjs).
await import('./worker-fixture.mjs');
const { prismPreHg1Ralplan } = await import('../functions/prismPreHg1.ts');
const { cliEnvironment } = await import('../functions/cli.ts');
const { prismGuardHooks } = await import('../hooks/prismGuardHooks.ts');

const SNAP = 'b'.repeat(64);
const INTENT_SHA = 'd'.repeat(64);

const MOCK_PLANNER_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['principles', 'decision_drivers', 'options', 'adr', 'meso_slack_plan', 'plot_plan', 'planned_coverage', 'pre_mortem', 'assumptions_and_exclusions'],
  properties: {
    principles: { type: 'array', minItems: 3, maxItems: 5, items: { type: 'string' } },
    decision_drivers: { type: 'array', minItems: 3, maxItems: 3, items: { type: 'string' } },
    options: { type: 'array', minItems: 2, items: { type: 'object' } },
    adr: { type: 'object' },
    meso_slack_plan: { type: 'array' },
    plot_plan: { type: 'array', minItems: 1 },
    planned_coverage: { type: 'array', minItems: 1 },
    pre_mortem: { type: 'array', minItems: 3 },
    assumptions_and_exclusions: { type: 'array' },
  },
};
const MOCK_CHALLENGER_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['model', 'snapshot_sha256', 'verdict', 'steelman_summary', 'work_convergence_ok', 'concerns'],
  properties: {
    model: { type: 'string' },
    snapshot_sha256: { type: 'string', pattern: '^[a-f0-9]{64}$' },
    verdict: { type: 'string', enum: ['PASS', 'REVISE'] },
    steelman_summary: { type: 'string' },
    work_convergence_ok: { type: 'boolean' },
    concerns: { type: 'array', items: { type: 'string' } },
  },
};
const MOCK_CRITIC_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['model', 'snapshot_sha256', 'verdict', 'p0_loopholes', 'p1_findings', 'macro_guards_verified', 'rationale'],
  properties: {
    model: { type: 'string' },
    snapshot_sha256: { type: 'string', pattern: '^[a-f0-9]{64}$' },
    verdict: { type: 'string', enum: ['APPROVE', 'REJECT'] },
    p0_loopholes: { type: 'array' },
    p1_findings: { type: 'array' },
    macro_guards_verified: { type: 'boolean' },
    rationale: { type: 'string' },
  },
};

const VALID_BLUEPRINT = {
  principles: ['Fail-closed checks', 'Reserve >= 15%', 'Early cutoff isolation'],
  decision_drivers: ['Headroom margin', 'Tile area cap', 'Cross-vendor review'],
  options: [
    { option_id: 'OPT_A', title: 'Monolithic', pros: ['Simple'], cons: ['No cutoff'], status: 'RULED_OUT', rationale: 'Coupled' },
    { option_id: 'OPT_B', title: 'Split DAG', pros: ['Parallel'], cons: ['Interface spec'], status: 'SELECTED', rationale: 'Clean' },
  ],
  adr: {
    decision: 'Select OPT_B',
    drivers: ['Headroom margin'],
    alternatives_considered: ['OPT_A'],
    why_chosen: 'Maintains physical reserve',
    consequences: ['Explicit port contracts'],
    follow_ups: ['Verify post-PEX'],
  },
  meso_slack_plan: [{ pair: ['W_analog', 'W_digital'], axes: ['area_um2'], rationale: 'Allowed transfer' }],
  plot_plan: [{ plot_id: 'PLT_MARGIN', title: 'Headroom', kind: 'corner', x_axis: 'corner', y_axis: 'uV', sweeps_planned: 9, spec_limit_overlay: '>=5000uV' }],
  planned_coverage: [{ test_id: 'COV_A', test: 'PVT corner sweep', work: 'W_analog', planned: 9, require_dut_sha256: true, note: 'All PVT' }],
  pre_mortem: [
    { id: 'PM-1', category: 'physics_cliff', scenario: 'ss corner drop', impact: 'headroom fail', mitigation_summary: 'Check ss corner', mitigation_ref: { kind: 'work_corner', work: 'W_analog', target: 'ss' } },
    { id: 'PM-2', category: 'reward_hacking', scenario: 'TB tamper', impact: 'false pass', mitigation_summary: '1-byte lock', mitigation_ref: { kind: 'write_scope_lock', work: 'Top', target: 'verify' } },
    { id: 'PM-3', category: 'reward_hacking', scenario: 'Stale netlist', impact: 'wrong DUT', mitigation_summary: 'Bind DUT hash', mitigation_ref: { kind: 'dut_equivalence', work: 'W_analog', target: 'COV_A' } },
  ],
  assumptions_and_exclusions: [{ id: 'EX-1', scope: 'Package', summary: 'No custom ESD', accepted_at_hg1: true, must_verify_in_work: false }],
};

function makeEnv(fn, cliPath = '/usr/bin/prism') {
  const saved = {
    PRISM_MODE: process.env.PRISM_MODE,
    PRISM_CLI: process.env.PRISM_CLI,
    PRISM_CI_SHA: process.env.PRISM_CI_SHA,
  };
  process.env.PRISM_MODE = 'chip';
  process.env.PRISM_CLI = cliPath;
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
  ralplanFreezeAllowed = true,
} = {}) {
  const calls = [];
  const phases = [];
  const archived = [];
  let chIdx = 0;
  let crIdx = 0;
  let lastPlanInput = null;
  let lastRalplanSubmitted = null;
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
          stdout: JSON.stringify({
            schema: 'prism.interview-gate/v1',
            intent_sha256: INTENT_SHA,
            project: 'Test Chip',
            epoch: 1,
            ready_for_ralplan: interviewReady,
            ambiguity_permille: interviewReady ? 100 : 400,
          }),
          stderr: '',
        };
      }
      if (cmd.includes('compile-graph')) {
        return {
          exitCode: 0,
          stdout: JSON.stringify({
            schema: 'prism.compiled-graph/v1',
            epoch: 1,
            work_order: ['W_analog', 'W_digital'],
            parallel_waves: [['W_analog', 'W_digital']],
            budget_warnings: [],
          }),
          stderr: '',
        };
      }
      if (cmd.includes('schema --name')) {
        const name = opts?.env?.PRISM_SCHEMA_NAME;
        const map = {
          planner_blueprint: MOCK_PLANNER_SCHEMA,
          challenger_review: MOCK_CHALLENGER_SCHEMA,
          critic_review: MOCK_CRITIC_SCHEMA,
        };
        return { exitCode: 0, stdout: JSON.stringify(map[name]), stderr: '' };
      }
      if (cmd.includes('schema --validate')) {
        return { exitCode: 0, stdout: JSON.stringify({ valid: true, errors: [] }), stderr: '' };
      }
      if (cmd.includes('ralplan-check')) {
        lastRalplanSubmitted = JSON.parse(opts?.env?.PRISM_RALPLAN_PAYLOAD ?? '{}');
        return {
          exitCode: ralplanFreezeAllowed ? 0 : 1,
          stdout: JSON.stringify({
            overall_status: ralplanFreezeAllowed ? 'READY_FOR_HG1_FREEZE' : 'BLOCKED',
            freeze_allowed: ralplanFreezeAllowed,
            hard_blockers: ralplanFreezeAllowed ? [] : [{ id: 'BLK', summary: 'unbound' }],
          }),
          stderr: '',
        };
      }
      const payload = {
        schema: 'prism.ralplan-evidence/v1',
        status: evidenceStatus,
        snapshot_sha256: SNAP,
        feasibility_evidence: { snapshot_sha256: SNAP, report_sha256: 'c'.repeat(64), report: {} },
        walking_skeleton_evidence: { snapshot_sha256: SNAP, l1_passed: evidenceStatus === 'EVIDENCE_READY' },
        waves: evidenceStatus === 'EVIDENCE_READY' ? [['W_analog', 'W_digital']] : [],
      };
      return { exitCode: evidenceExit, stdout: JSON.stringify(payload), stderr: '' };
    },
    async agent(prompt, options) {
      calls.push({ kind: 'agent', role: options.role, mode: options.prismMode, tools: options.tools });
      const dataLine = prompt.split('\n').at(-1);
      const parsedInput = JSON.parse(dataLine);
      if (options.prismMode === 'pre_hg1_plan') {
        lastPlanInput = parsedInput;
        return VALID_BLUEPRINT;
      }
      if (options.prismMode === 'pre_hg1_challenge') {
        const verdict = challengeSeq[Math.min(chIdx++, challengeSeq.length - 1)];
        return {
          model: 'google-ai-ultra/gemini-4-carbon:high',
          snapshot_sha256: SNAP,
          verdict,
          steelman_summary: 'Reviewed against evidence.',
          work_convergence_ok: true,
          concerns: [],
        };
      }
      if (options.prismMode === 'pre_hg1_critic') {
        const idx = Math.min(crIdx, criticSeq.length - 1);
        const verdict = criticSeq[idx];
        const macroVerified = macroSeq[Math.min(crIdx, macroSeq.length - 1)];
        crIdx++;
        return {
          model: 'openai-codex/gpt-6.3-astra:high',
          snapshot_sha256: SNAP,
          verdict,
          p0_loopholes: verdict === 'REJECT' ? [{ id: 'P0-1', scope: 'W_analog', summary: 'Missing ss corner check' }] : [],
          p1_findings: [],
          macro_guards_verified: macroVerified,
          rationale: verdict === 'REJECT' ? 'Found P0 gap' : 'Checks look solid',
        };
      }
      throw new Error(`Unexpected prismMode: ${options.prismMode}`);
    },
  };
  return {
    ctx, calls, phases, archived,
    getLastPlanInput: () => lastPlanInput,
    getLastRalplan: () => lastRalplanSubmitted,
  };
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

test('prismPreHg1Ralplan rejects missing or traversal intent_path before shell or inference', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx();
    await assert.rejects(prismPreHg1Ralplan.run({}, ctx), /intent_path is required/);
    await assert.rejects(prismPreHg1Ralplan.run({ intent_path: '../escape.json' }, ctx), /traversal/);
    assert.equal(calls.length, 0);
  }));

test('prismPreHg1Ralplan stops with zero inference when interview-check fails', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ interviewReady: false });
    const { report } = await prismPreHg1Ralplan.run({ intent_path: '/tmp/external/intent.json' }, ctx);
    assert.equal(report.status, 'INTERVIEW_INCOMPLETE');
    assert.equal(report.iterations_used, 0);
    assert.equal(report.short_circuited_at, 'interview_check');
    assert.equal(calls.filter(c => c.kind === 'agent').length, 0);
  }));

test('prismPreHg1Ralplan short-circuits on ESCALATED_INFEASIBLE with zero inference (before Planner)', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ evidenceStatus: 'ESCALATED_INFEASIBLE', evidenceExit: 1 });
    const { report } = await prismPreHg1Ralplan.run({ intent_path: '/tmp/external/intent.json' }, ctx);
    assert.equal(report.status, 'ESCALATED_INFEASIBLE');
    assert.equal(report.iterations_used, 0);
    assert.equal(report.short_circuited_at, 'feasibility_study');
    assert.equal(calls.filter(c => c.kind === 'agent').length, 0);
  }));

test('prismPreHg1Ralplan passes full chip context, validates via CLI schemas, and passes ralplan-check', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-prehg1-ctx-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Test Chip', epoch: 1 }));
    try {
      const { ctx, calls, getLastPlanInput, getLastRalplan } = makeCtx();
      const { report, archive } = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_workers: 2 }, ctx);
      assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(report.freeze_allowed, true);
      assert.equal(report.can_promote, false);
      assert.equal(report.can_approve_from_file, false);
      assert.ok(archive['InterviewCheck.json'] && archive['CompiledGraph.json'] && archive['RalplanEvidence.json']);
      assert.ok(archive['Ralplan.json'] && archive['RalplanCheck.json']);
      const planIn = getLastPlanInput();
      assert.equal(planIn.intent.project, 'Test Chip');
      assert.ok(planIn.compiled_graph && planIn.evidence && planIn.governance);
      const rp = getLastRalplan();
      assert.equal(rp.schema, 'prism.ralplan/v1');
      assert.equal(rp.intent_sha256, INTENT_SHA);
      assert.equal(rp.iterations.length, 1);
      assert.equal(calls.filter(c => c.kind === 'shell' && c.cmd.includes('schema --validate')).length, 3);
      assert.equal(calls.filter(c => c.kind === 'shell' && c.cmd.includes('ralplan-check')).length, 1);
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('prismPreHg1Ralplan iterates on Challenger REVISE and succeeds on iteration 2', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ challengeSeq: ['REVISE', 'PASS'] });
    const { report } = await prismPreHg1Ralplan.run({ intent_path: '/tmp/ext/intent.json', max_iterations: 3 }, ctx);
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
    const { report } = await prismPreHg1Ralplan.run({ intent_path: '/tmp/ext/intent.json', max_iterations: 1 }, ctx);
    assert.equal(report.status, 'CRITIC_REJECTED');
    assert.equal(report.iterations_used, 1);
    assert.equal(report.critic_verdict, 'REJECT');
    assert.equal(report.can_promote, false);
    assert.deepEqual(calls.filter(c => c.kind === 'agent').map(c => c.mode), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  }));

// Real PRISM CLI schema + ralplan-check integration when PRISM_CLI is provided (CI & dev env).
test('prismPreHg1Ralplan passes real PRISM CLI schema export/validate when PRISM_CLI is available', { skip: !process.env.PRISM_CLI }, () => {
  const realCli = process.env.PRISM_CLI;
  const out = execFileSync(realCli, ['schema', '--name', 'planner_blueprint'], { encoding: 'utf8' });
  const schema = JSON.parse(out);
  assert.equal(schema.type, 'object');
  assert.equal(schema.additionalProperties, false);
  const valOut = execFileSync(realCli, ['schema', '--validate', 'planner_blueprint', '--input', '-', '--json'], {
    input: JSON.stringify(VALID_BLUEPRINT),
    encoding: 'utf8',
  });
  const report = JSON.parse(valOut);
  assert.equal(report.valid, true, JSON.stringify(report.errors));
  const chOut = execFileSync(realCli, ['schema', '--validate', 'challenger_review', '--input', '-', '--json'], {
    input: JSON.stringify({
      model: 'google-ai-ultra/gemini-4-carbon:high',
      snapshot_sha256: SNAP,
      verdict: 'PASS',
      steelman_summary: 'Reviewed against evidence.',
      work_convergence_ok: true,
      concerns: [],
    }),
    encoding: 'utf8',
  });
  assert.equal(JSON.parse(chOut).valid, true);
  const crOut = execFileSync(realCli, ['schema', '--validate', 'critic_review', '--input', '-', '--json'], {
    input: JSON.stringify({
      model: 'openai-codex/gpt-6.3-astra:high',
      snapshot_sha256: SNAP,
      verdict: 'APPROVE',
      p0_loopholes: [],
      p1_findings: [],
      macro_guards_verified: true,
      rationale: 'Checks look solid',
    }),
    encoding: 'utf8',
  });
  assert.equal(JSON.parse(crOut).valid, true);
  assert.equal(typeof mkdirSync, 'function');
});
