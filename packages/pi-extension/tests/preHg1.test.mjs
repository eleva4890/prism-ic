import { opinions, response as replyToIssues } from './reviewFixture.mjs';
import test, { after } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync, mkdirSync, chmodSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

function fullDiff(opts, data) {
  const doc = { schema: 'prism.pre-hg1-diff/v1', relaxations: [], needs_review: [], other_changes: [],
    unclassified_changes: [], tightenings: [], ...data, base_revision: opts.env.PRISM_DIFF_BASE,
    head_revision: opts.env.PRISM_DIFF_HEAD, truncated_counts: {} };
  doc.relaxation_detected = doc.relaxations.length > 0;
  for (const k of ['relaxations','needs_review','other_changes','tightenings','unclassified_changes']) {
    doc.truncated_counts[k] = 0;
    doc[k.replace(/s$/, '') + '_count'] = doc[k].length;
  }
  const raw = JSON.stringify(doc);
  writeFileSync(opts.env.PRISM_DIFF_FULL, raw);
  return raw;
}


// Stub Worker host before importing workflow modules (mirrors host.mjs).
await import('./worker-fixture.mjs');
const { prismPreHg1Ralplan: workflow } = await import('../functions/prismPreHg1.ts');
// Without cache_dir the owner baseline lives in a /tmp file shared by every test file that runs in this directory.
const cacheRoot = mkdtempSync(join(tmpdir(), 'prism-prehg1-cache-'));
after(() => rmSync(cacheRoot, { recursive: true, force: true }));
const prismPreHg1Ralplan = {
  run: (args, ctx) => workflow.run({ cache_dir: mkdtempSync(join(cacheRoot, 'run-')), ...args }, ctx),
};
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
    pre_mortem: { type: 'array', minItems: 0 },
    assumptions_and_exclusions: { type: 'array' },
  },
};
const MOCK_CHALLENGER_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['model', 'snapshot_sha256', 'verdict', 'requires_repo_edit', 'steelman_summary', 'work_convergence_ok', 'concerns'],
  properties: {
    model: { type: 'string' },
    snapshot_sha256: { type: 'string', pattern: '^[a-f0-9]{64}$' },
    verdict: { type: 'string', enum: ['PASS', 'REVISE'] },
    requires_repo_edit: { type: 'boolean' },
    steelman_summary: { type: 'string' },
    work_convergence_ok: { type: 'boolean' },
    concerns: { type: 'array', items: { type: 'string' } },
  },
};
const MOCK_CRITIC_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['model', 'snapshot_sha256', 'verdict', 'requires_repo_edit', 'p0_loopholes', 'p1_findings', 'macro_guards_verified', 'rationale'],
  properties: {
    model: { type: 'string' },
    snapshot_sha256: { type: 'string', pattern: '^[a-f0-9]{64}$' },
    verdict: { type: 'string', enum: ['APPROVE', 'REJECT'] },
    requires_repo_edit: { type: 'boolean' },
    p0_loopholes: { type: 'array' },
    prior_issue_reviews: { type: 'array' },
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
  dirtyOutput = '',
  interviewReady = true,
  evidenceStatus = 'EVIDENCE_READY',
  evidenceExit = 0,
  evidenceMinReserve = 150,
  challengeSeq = ['PASS'],
  challengeRepoEditSeq = [false],
  criticSeq = ['APPROVE'],
  criticRepoEditSeq = [false],
  criticLoopholesSeq = null,
  macroSeq = [true],
  ralplanFreezeAllowed = true,
} = {}) {
  const calls = [];
  const phases = [];
  const archived = [];
  const archivedPayloads = new Map();
  let chIdx = 0;
  let crIdx = 0;
  let lastPlanInput = null;
  let lastRalplanSubmitted = null;
  const ac = new AbortController();
  const mockHeadFiles = {
    'prism.json': JSON.stringify({
      schema: 'prism.project/v1',
      mode: 'chip',
      ci_sha: 'a'.repeat(40),
      models: {
        'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
        'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
        'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
      },
    }),
    'governance/contract.json': JSON.stringify({ chip_name: 'Test Chip', epoch: 1 }),
    'governance/plan.json': JSON.stringify({ schema: 'prism.development-plan/v1', epoch: 1 }),
    'governance/dag.yaml': 'epoch: 1\nnodes: []\n',
    'governance/budget.yaml': 'schema: prism.budget/v1\nepoch: 1\n',
    'governance/floorplan.yaml': 'tile_um: [100, 100]\n',
  };
  const ctx = {
    run: { runId: 'test-pre-hg1', signal: ac.signal },
    phase(name) { phases.push(name); },
    async evidence(data) {
      const text = typeof data === 'string' ? data : JSON.stringify(data);
      const sha256 = createHash('sha256').update(text).digest('hex');
      archived.push(sha256);
      archivedPayloads.set(sha256, text);
      return { ref: sha256, sha256, path: sha256, bytes: Buffer.byteLength(text) };
    },
    async shell(cmd, opts) {
      calls.push({ kind: 'shell', cmd, env: opts?.env });
      if (cmd.includes('git rev-parse HEAD') || cmd.includes('git rev-parse --verify')) {
        return { exitCode: 0, stdout: 'e'.repeat(40) + '\n', stderr: '' };
      }
      if (cmd.includes('git status --porcelain')) {
        return { exitCode: 0, stdout: dirtyOutput, stderr: '' };
      }
      if (cmd.includes('git show')) {
        const rel = opts?.env?.PRISM_HEAD_FILE;
        if (rel && Object.prototype.hasOwnProperty.call(mockHeadFiles, rel)) {
          return { exitCode: 0, stdout: mockHeadFiles[rel], stderr: '' };
        }
        return { exitCode: 128, stdout: '', stderr: 'not in HEAD' };
      }
      if (cmd.includes('interview-check')) {
        return {
          exitCode: interviewReady ? 0 : 1,
          stdout: JSON.stringify({
            schema: 'prism.interview-gate/v1',
            intent_sha256: INTENT_SHA,
            project: 'Test Chip',
            epoch: 1,
            ready_for_ralplan: interviewReady,
            weighted_clarity_permille: interviewReady ? 900 : 623,
            ambiguity_permille: interviewReady ? 100 : 377,
            max_ambiguity_permille: 150,
            dimension_scores: {
              process_shuttle_boundary: { label: 'PDK / 枠', effective_clarity_permille: interviewReady ? 900 : 600, open_question_count: interviewReady ? 0 : 1 },
              power_clock_interface: { label: '電源・I/F', effective_clarity_permille: interviewReady ? 900 : 620, open_question_count: 0 },
              hard_must_vs_target_specs: { label: '必須仕様', effective_clarity_permille: interviewReady ? 900 : 630, open_question_count: 0 },
              pvt_mc_verification_scope: { label: 'PVT/MC', effective_clarity_permille: interviewReady ? 900 : 640, open_question_count: 0 },
              tradeoff_hierarchy: { label: 'トレードオフ', effective_clarity_permille: interviewReady ? 900 : 620, open_question_count: 0 },
              resource_abort_policy: { label: '予算・停止条件', effective_clarity_permille: interviewReady ? 900 : 630, open_question_count: 0 },
            },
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
        const raw = opts?.env?.PRISM_RALPLAN_FILE ? readFileSync(opts.env.PRISM_RALPLAN_FILE, 'utf8') : '{}';
        lastRalplanSubmitted = JSON.parse(raw);
        return {
          exitCode: ralplanFreezeAllowed ? 0 : 1,
          stdout: JSON.stringify({
            review_dissent: opinions(opts),
            overall_status: ralplanFreezeAllowed ? 'READY_FOR_HG1_FREEZE' : 'BLOCKED',
            freeze_allowed: ralplanFreezeAllowed,
            hard_blockers: ralplanFreezeAllowed ? [] : [{ id: 'BLK', summary: 'unbound' }],
          }),
          stderr: '',
        };
      }
      const payload = {
        schema: 'prism.ralplan-evidence/v1',
        commit_sha: 'e'.repeat(40),
        status: evidenceStatus,
        snapshot_sha256: SNAP,
        min_reserve_permille: evidenceMinReserve,
        feasibility_evidence: { snapshot_sha256: SNAP, report_sha256: 'c'.repeat(64), report: {} },
        walking_skeleton_evidence: { snapshot_sha256: SNAP, l1_passed: evidenceStatus === 'EVIDENCE_READY' },
        waves: evidenceStatus === 'EVIDENCE_READY' ? [['W_analog', 'W_digital']] : [],
      };
      return { exitCode: evidenceExit, stdout: JSON.stringify(payload), stderr: '' };
    },
    async agent(prompt, options) {
      if (options.prismMode === 'pre_hg1_model_probe') return { ok: true };
      calls.push({ kind: 'agent', role: options.role, mode: options.prismMode, tools: options.tools, timeoutMs: options.timeoutMs });
      const dataLine = prompt.split('\n').at(-1);
      const parsedInput = JSON.parse(dataLine);
      if (options.prismMode === 'pre_hg1_plan') {
        lastPlanInput = parsedInput;
        if (parsedInput.previous) return replyToIssues(parsedInput);
        return VALID_BLUEPRINT;
      }
      if (options.prismMode === 'pre_hg1_challenge') {
        const idx = chIdx++;
        const verdict = challengeSeq[Math.min(idx, challengeSeq.length - 1)];
        const repoEdit = challengeRepoEditSeq[Math.min(idx, challengeRepoEditSeq.length - 1)];
        return {
          model: 'google-ai-ultra/gemini-4-carbon:high',
          snapshot_sha256: SNAP,
          verdict,
          requires_repo_edit: repoEdit,
          steelman_summary: 'Reviewed against evidence.',
          work_convergence_ok: true,
          concerns: [],
        };
      }
      if (options.prismMode === 'pre_hg1_critic') {
        const idx = Math.min(crIdx, criticSeq.length - 1);
        const verdict = criticSeq[idx];
        const repoEdit = criticRepoEditSeq[Math.min(crIdx, criticRepoEditSeq.length - 1)];
        const macroVerified = macroSeq[Math.min(crIdx, macroSeq.length - 1)];
        const customLoopholes = criticLoopholesSeq ? criticLoopholesSeq[Math.min(crIdx, criticLoopholesSeq.length - 1)] : null;
        crIdx++;
        return {
          model: 'openai-codex/gpt-6.3-astra:high',
          snapshot_sha256: SNAP,
          verdict,
          requires_repo_edit: repoEdit,
          prior_issue_reviews: (criticSeq[idx - 1] === 'REJECT' ? (criticLoopholesSeq?.[idx - 1] ?? [{ id: 'P0-1' }]) : [])
            .map(row => ({ issue_id: row.id, disposition: verdict === 'APPROVE' ? 'resolved' : 'unresolved',
              evidence_ref: 'planner_blueprint.adr.decision', reason: 'Rechecked the revised blueprint.' })),
          p0_loopholes: customLoopholes ?? (verdict === 'REJECT' ? [{ id: 'P0-1', scope: 'W_analog', summary: 'Missing ss corner check' }] : []),
          p1_findings: [],
          macro_guards_verified: macroVerified,
          rationale: verdict === 'REJECT' ? 'Found P0 gap' : 'P0-1 and P0-PROSE resolved: corrected constraints in blueprint',
        };
      }
      throw new Error(`Unexpected prismMode: ${options.prismMode}`);
    },
  };
  return {
    ctx, calls, phases, archived, archivedPayloads,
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
    ['pre_hg1_challenge', 'prism-challenger'],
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
  // K-58: prism-challenger falls back to prism-architect alias when omitted
  const fbCfg = { skills: [], extensions: [], contextFiles: [], systemPromptAppend: '' };
  prep(fbCfg, {
    projectTrusted: true,
    defaults: { modelAliases: { 'prism-architect': 'openai-codex/gpt-6.3-astra:high' } },
    options: { role: 'prism-challenger', prismMode: 'pre_hg1_challenge' },
  });
  assert.equal(fbCfg.model, 'openai-codex/gpt-6.3-astra:high');
});

test('prismPreHg1Ralplan rejects malformed intent_path, traversal, or lowered min_reserve_permille before shell or inference', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx();
    await assert.rejects(prismPreHg1Ralplan.run({ intent_path: '/tmp/not-json.txt' }, ctx), /\.json/);
    await assert.rejects(prismPreHg1Ralplan.run({ intent_path: '../escape.json' }, ctx), /traversal/);
    await assert.rejects(prismPreHg1Ralplan.run({ intent_path: '/tmp/ext/intent.json', min_reserve_permille: 0 }, ctx), /150\.\.500/);
    await assert.rejects(prismPreHg1Ralplan.run({ intent_path: '/tmp/ext/intent.json', min_reserve_permille: 149 }, ctx), /150\.\.500/);
    assert.equal(calls.length, 0);
  }));

test('prismPreHg1Ralplan stops fail-closed on dirty worktree with zero inference', () =>
  makeEnv(async () => {
    const { ctx, calls } = makeCtx({ dirtyOutput: ' M governance/budget.yaml\n' });
    const { report } = await prismPreHg1Ralplan.run({ intent_path: '/tmp/external/intent.json' }, ctx);
    assert.equal(report.status, 'DIRTY_WORKTREE');
    assert.equal(report.short_circuited_at, 'dirty_worktree');
    assert.equal(report.iterations_used, 0);
    assert.deepEqual(report.dirty_files, ['M governance/budget.yaml']);
    assert.equal(calls.filter(c => c.kind === 'agent').length, 0);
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
    const tmp = mkdtempSync(join(tmpdir(), 'prism-prehg1-inf-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Test Chip', epoch: 1 }));
    try {
      const { ctx, calls } = makeCtx({ evidenceStatus: 'ESCALATED_INFEASIBLE', evidenceExit: 1 });
      const { report } = await prismPreHg1Ralplan.run({ intent_path: intentFile }, ctx);
      assert.equal(report.status, 'ESCALATED_INFEASIBLE');
      assert.equal(report.iterations_used, 0);
      assert.equal(report.short_circuited_at, 'feasibility_study');
      assert.equal(calls.filter(c => c.kind === 'agent').length, 0);
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('prismPreHg1Ralplan passes HEAD chip context, uses 600s chip timeout, validates via CLI schemas, and passes ralplan-check', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-prehg1-ctx-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Test Chip', epoch: 1 }));
    try {
      const { ctx, calls, getLastPlanInput, getLastRalplan } = makeCtx();
      const { report, archive } = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_workers: 2 }, ctx);
      assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(report.freeze_allowed, true);
      assert.equal(report.min_reserve_permille, 150);
      assert.equal(report.can_promote, false);
      assert.equal(report.can_approve_from_file, false);
      assert.ok(archive['InterviewCheck.json'] && archive['CompiledGraph.json'] && archive['RalplanEvidence.json']);
      assert.ok(archive['Ralplan.json'] && archive['RalplanCheck.json']);
      const planIn = getLastPlanInput();
      assert.equal(planIn.intent.project, 'Test Chip');
      assert.ok(planIn.compiled_graph && planIn.evidence && planIn.governance['governance/dag.yaml']);
      const rp = getLastRalplan();
      assert.equal(rp.schema, 'prism.ralplan/v2');
      assert.equal(rp.intent_sha256, INTENT_SHA);
      assert.equal(rp.min_reserve_permille, 150);
      assert.equal(rp.iterations.length, 1);
      assert.equal(calls.filter(c => c.kind === 'shell' && c.cmd.includes('schema --validate')).length, 3);
      assert.equal(calls.filter(c => c.kind === 'shell' && c.cmd.includes('ralplan-check')).length, 2);
      assert.ok(calls.filter(c => c.kind === 'agent').every(c => c.timeoutMs === 600_000));
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('prismPreHg1Ralplan preserves Challenger REVISE round in Ralplan.json and succeeds on iteration 2', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-prehg1-rev-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Test Chip', epoch: 1 }));
    try {
      const { ctx, calls, getLastRalplan } = makeCtx({ challengeSeq: ['REVISE', 'PASS'] });
      const { report } = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_iterations: 3 }, ctx);
      assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(report.iterations_used, 2);
      assert.deepEqual(
        calls.filter(c => c.kind === 'agent').map(c => c.mode),
        ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic', 'pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic'],
      );
      const rp = getLastRalplan();
      assert.equal(rp.iterations.length, 2);
      assert.equal(rp.iterations[0].challenger_review.verdict, 'REVISE');
      assert.equal(rp.iterations[0].critic_review.verdict, 'APPROVE');
      assert.equal(rp.iterations[1].challenger_review.verdict, 'PASS');
      assert.equal(rp.iterations[1].critic_review.verdict, 'APPROVE');
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('prismPreHg1Ralplan uses explicit requires_repo_edit boolean on Critic and Challenger (T-07)', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-prehg1-repo-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Test Chip', epoch: 1 }));
    try {
      // Repository edits need owner review. The Planner can only respond.
      const c1 = makeCtx({
        criticSeq: ['REJECT'],
        criticRepoEditSeq: [true],
        criticLoopholesSeq: [[{ id: 'P0-REPO', scope: 'Verification', summary: 'Oracle accepts self-reported booleans' }]],
        macroSeq: [false],
      });
      const r1 = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_iterations: 4 }, c1.ctx);
      assert.equal(r1.report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(r1.report.reconsideration, 'response_only');
      assert.equal(r1.report.selected_iteration, 1);

      // 2. Critic REJECT with requires_repo_edit=false (even mentioning governance/budget.yaml) -> continues iterating!
      const c2 = makeCtx({
        criticSeq: ['REJECT', 'APPROVE'],
        criticRepoEditSeq: [false, false],
        criticLoopholesSeq: [[{ id: 'P0-PROSE', scope: 'Blueprint', summary: 'Blueprint text mismatches governance/budget.yaml' }], []],
        macroSeq: [false, true],
      });
      const r2 = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_iterations: 3 }, c2.ctx);
      assert.equal(r2.report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(r2.report.iterations_used, 2);

      // Challenger dissent still goes to the independent Critic.
      const c3 = makeCtx({
        challengeSeq: ['REVISE'],
        challengeRepoEditSeq: [true],
      });
      const r3 = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_iterations: 3 }, c3.ctx);
      assert.equal(r3.report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(r3.report.reconsideration, 'response_only');
      assert.equal(c3.calls.filter(c => c.kind === 'agent' && c.mode === 'pre_hg1_critic').length, 1);
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('prismPreHg1Ralplan exhausts cleanly on Critic REJECT when max_iterations is reached', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-prehg1-rej-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Test Chip', epoch: 1 }));
    try {
      const { ctx, calls } = makeCtx({ criticSeq: ['REJECT'], macroSeq: [false] });
      const { report } = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_iterations: 1 }, ctx);
      assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(report.reconsideration, 'not_run');
      assert.equal(report.iterations_used, 1);
      assert.equal(report.critic_verdict, 'REJECT');
      assert.equal(report.can_promote, false);
      assert.deepEqual(calls.filter(c => c.kind === 'agent').map(c => c.mode), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

// Real PRISM CLI + real temp Git integration (mocks ONLY ctx.agent) covering S-01, S-02, S-03, S-04, S-08.
test('prismPreHg1Ralplan end-to-end against real PRISM CLI and temp Git repo (S-01..S-04, S-08)', { skip: !process.env.PRISM_CLI }, () =>
  makeEnv(async () => {
    const realCli = process.env.PRISM_CLI;
    const baseTmp = mkdtempSync(join(tmpdir(), 'prism-prehg1-e2e-'));
    const repoDir = join(baseTmp, 'chip');
    const intentFile = join(baseTmp, 'intent.json');
    mkdirSync(repoDir, { recursive: true });
    try {
      const write = (rel, content) => {
        const full = join(repoDir, rel);
        mkdirSync(join(full, '..'), { recursive: true });
        writeFileSync(full, content);
      };
      const skyRev = '0fe599b2afb6708d281543108caf8310912f54af';
      const stubToolsBase = join(baseTmp, 'tools');
      const stubPdkBase = join(baseTmp, 'pdk');
      const stubPdkDir = join(stubPdkBase, 'sky130A', skyRev);
      for (const sub of ['libs.tech/ngspice', 'libs.tech/magic', 'libs.tech/klayout', 'libs.ref/sky130_fd_sc_hd/lib']) {
        mkdirSync(join(stubPdkDir, sub), { recursive: true });
      }
      writeFileSync(join(stubPdkDir, '.prism-pdk-revision'), skyRev + '\n');
      for (const rel of [
        'libs.tech/ngspice/sky130.lib.spice',
        'libs.tech/magic/sky130A.tech',
        'libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib',
      ]) {
        writeFileSync(join(stubPdkDir, rel), `* stub ${rel}\n`);
      }
      const ngDir = join(stubToolsBase, 'ngspice/42/bin');
      mkdirSync(ngDir, { recursive: true });
      const ngExe = join(ngDir, 'ngspice');
      writeFileSync(ngExe, '#!/usr/bin/env bash\nif [[ "$*" == *"--version"* ]]; then echo "ngspice-42"; exit 0; fi\necho "id_abs = 1.250000e-04"\nexit 0\n');
      chmodSync(ngExe, 0o755);

      write('prism.json', JSON.stringify({
        schema: 'prism.project/v1',
        mode: 'chip',
        ci_sha: 'a'.repeat(40),
        models: {
          'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
          'prism-builder': 'google-ai-ultra/gemini-4-neon:medium',
          'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
        },
      }, null, 2) + '\n');
      write('governance/contract.json', JSON.stringify({ chip_name: 'PreDesign BLE Test', pdk: 'sky130A', epoch: 1 }, null, 2) + '\n');
      write('governance/toolchain.json', JSON.stringify({
        schema: 'prism.toolchain/v1',
        pdk: { id: 'sky130A', recipe: 'sky130a', revision: skyRev },
        tools: [{ id: 'ngspice', version: '==42' }],
      }, null, 2) + '\n');
      write('governance/floorplan.yaml', 'tile_um: [200, 200]\n');
      write('governance/dag.yaml', [
        'schema: prism.dag/v1',
        'nodes:',
        '  - {id: C_if, kind: Contract, ports: [spec]}',
        '  - {id: C_budget, kind: Contract, ports: [W_analog, W_digital, total]}',
        '  - {id: G1_walking_skeleton, kind: Integration, ports: [status]}',
        '  - id: W_analog',
        '    kind: Work',
        '    level: L3',
        '    ports: [budget, analog_out]',
        '    write_scope: [workspace/cells/W_analog/design.json]',
        '  - id: W_digital',
        '    kind: Work',
        '    level: L3',
        '    ports: [budget, digital_io]',
        '    write_scope: [workspace/cells/W_digital/design.json]',
        '  - {id: A_budget_check, kind: Check, ports: []}',
        '  - {id: I_top, kind: Integration, ports: [status]}',
        'edges:',
        '  - {kind: bind, from: C_if, port: spec, to: G1_walking_skeleton}',
        '  - {kind: bind, from: C_budget, port: total, to: G1_walking_skeleton}',
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_analog}',
        '  - {kind: unlock, from: G1_walking_skeleton, requires: Frozen, to: W_digital}',
        '  - {kind: bind, from: C_if, port: spec, to: W_analog}',
        '  - {kind: bind, from: C_if, port: spec, to: W_digital}',
        '  - {kind: bind, from: C_budget, port: W_analog, to: W_analog}',
        '  - {kind: bind, from: C_budget, port: W_digital, to: W_digital}',
        '  - {kind: bind, from: C_budget, port: total, to: A_budget_check}',
        '  - {kind: bind, from: W_analog, port: budget, to: A_budget_check}',
        '  - {kind: bind, from: W_digital, port: budget, to: A_budget_check}',
        '  - {kind: bind, from: W_analog, port: analog_out, to: I_top}',
        '  - {kind: bind, from: W_digital, port: digital_io, to: I_top}',
        '  - {kind: unlock, from: A_budget_check, requires: Pass, to: I_top}',
        '',
      ].join('\n'));
      write('governance/budget.yaml', [
        'schema: prism.budget/v1',
        'epoch: 1',
        'rules:',
        '  area_um2: Sum',
        '  power_uw: Sum',
        'total:',
        '  area_um2: 100000',
        '  power_uw: 1000',
        'reserve:',
        '  area_um2: 5000',
        '  power_uw: 200',
        'reserve_policy:',
        '  min_reserve_permille: 150',
        '  per_axis_min_reserve_permille:',
        '    area_um2: 50',
        '  fixed_committed:',
        '    area_um2:',
        '      amount: 40000',
        '      target: "L_rf_spiral_inductor"',
        '  rationale: "Fixed shuttle tile with 40% fixed RF inductor footprint."',
        'allocations:',
        '  W_analog:',
        '    area_um2: 65000',
        '    power_uw: 500',
        '  W_digital:',
        '    area_um2: 30000',
        '    power_uw: 300',
        'estimates:',
        '  W_analog:',
        '    area_um2: 65000',
        '    power_uw: 500',
        '  W_digital:',
        '    area_um2: 30000',
        '    power_uw: 300',
        'max_eco_per_pair: 2',
        'eco_history: []',
        '',
      ].join('\n'));
      write('governance/plan.json', JSON.stringify({
        schema: 'prism.development-plan/v1',
        epoch: 1,
        dag: { work_nodes: ['W_analog', 'W_digital'], integration_nodes: ['I_top'] },
        atomic_gates: {
          W_analog: { recipe: 'r_ana', testbench: 'tb_ana', corners: ['tt', 'ss'], required_checks: ['drc', 'func'], budget_axes: ['area_um2', 'power_uw'], oracle_cmd: 'verify/run_work.py' },
          W_digital: { recipe: 'r_dig', testbench: 'tb_dig', corners: ['tt', 'ss'], required_checks: ['drc', 'func'], budget_axes: ['area_um2', 'power_uw'], oracle_cmd: 'verify/run_work.py' },
        },
        subagent_tasks: {
          W_analog: { write_scope: ['workspace/cells/W_analog/design.json'], architect: 'a', builder: 'b', reviewer: 'r', max_attempts: 3, escalation: 'hg2' },
          W_digital: { write_scope: ['workspace/cells/W_digital/design.json'], architect: 'a', builder: 'b', reviewer: 'r', max_attempts: 3, escalation: 'hg2' },
        },
        compute_budget: { hard_cap_usd_cents: 5000, max_tokens: 1000000, max_cpu_minutes: 600, reserve_pct: 15, warn_pct: 80, stop_pct: 100 },
        abort_policy: { stagnation_limit: 3, physical_impossibility_pct: 30, max_oracle_failures: 2 },
        timeouts: { oracle_sec: 300, evidence_sec: 900 },
      }, null, 2) + '\n');
      // Unimplemented pre-design Works (fail real post-HG1 gate!)
      write('workspace/cells/W_analog/design.json', JSON.stringify({ implemented: false, area_um2: 65000, power_uw: 500 }) + '\n');
      write('workspace/cells/W_digital/design.json', JSON.stringify({ implemented: false, area_um2: 30000, power_uw: 300 }) + '\n');
      // Frozen positive & negative fixture controls under verify/fixtures/
      write('verify/fixtures/W_analog/good/design.json', JSON.stringify({ implemented: true, drc: true, func: true, area_um2: 62000, power_uw: 480 }) + '\n');
      write('verify/fixtures/W_analog/bad/design.json', JSON.stringify({ implemented: true, drc: true, func: false, area_um2: 62000, power_uw: 480 }) + '\n');
      write('verify/fixtures/W_digital/good/design.json', JSON.stringify({ implemented: true, drc: true, func: true, area_um2: 28000, power_uw: 280 }) + '\n');
      write('verify/fixtures/W_digital/bad/design.json', JSON.stringify({ implemented: true, drc: false, func: true, area_um2: 28000, power_uw: 280 }) + '\n');
      write('verify/run_feasibility.py', [
        'import json',
        'print(json.dumps({',
        '  "schema": "prism.feasibility-study/v1",',
        '  "recipe": "ble-pre-design",',
        '  "verdict": "FEASIBLE",',
        '  "selected_option_id": "OPT_B",',
        '  "options_evaluated": [',
        '    {"option_id": "OPT_A", "title": "Monolithic", "status": "RULED_OUT", "dag_wave_summary": "1 wave", "key_metrics": "tight", "verdict_reason": "Coupled"},',
        '    {"option_id": "OPT_B", "title": "Split DAG", "status": "SELECTED", "dag_wave_summary": "2 works", "key_metrics": "8.3% mutable area reserve", "verdict_reason": "Clean"}',
        '  ],',
        '  "analytical_bounds": [{',
        '    "id": "B-1", "block": "W_analog", "parameter": "Headroom", "direction": "min",',
        '    "hard_limit_scaled": 5000, "predicted_worst_scaled": 6500, "scale": 1,',
        '    "hard_limit_text": "5000", "predicted_worst_text": "6500", "unit": "uV",',
        '    "worst_condition": "ss/-40C", "margin_ppm": 300000, "margin_text": "+1500 uV", "passed": True',
        '  }],',
        '  "pdk_probes": [{"probe_id": "P-1", "tool": "ngspice", "corners": ["tt", "ss"], "passed": True, "summary": "ok", "raw_sha256": "1"*64}],',
        '  "budget_envelope": {',
        '    "area_um2": {"total_cap": 100000, "estimated_used": 95000, "reserve_amount": 5000, "reserve_permille": 50, "unit": "um2"},',
        '    "power_uw": {"total_cap": 1000, "estimated_used": 800, "reserve_amount": 200, "reserve_permille": 200, "unit": "uW"}',
        '  },',
        '  "bottlenecks": ["Fixed 40% inductor footprint"],',
        '  "raw_sha256": "2"*64',
        '}))',
      ].join('\n') + '\n');
      write('verify/run_l1.py', [
        'import json',
        'print(json.dumps({',
        '  "schema": "prism.l1-measurement/v1", "recipe": "l1-ble", "corners": ["tt", "ss"],',
        '  "metrics": {"ring_mhz": 48}, "blockers": [], "raw_sha256": "3"*64, "visuals": []',
        '}))',
      ].join('\n') + '\n');
      write('verify/run_work.py', [
        'import json, os',
        'from pathlib import Path',
        'wid = os.environ["PRISM_WORK_ID"]',
        'd = json.loads(Path(f"workspace/cells/{wid}/design.json").read_text())',
        'ok_drc = bool(d.get("implemented")) and bool(d.get("drc"))',
        'ok_func = bool(d.get("implemented")) and bool(d.get("func"))',
        'recipe = "r_ana" if wid == "W_analog" else "r_dig"',
        'print(json.dumps({',
        '  "schema": "prism.work-measurement/v1", "work": wid, "recipe": recipe,',
        '  "corners": ["tt", "ss"], "checks": {"drc": "Pass" if ok_drc else "Fail", "func": "Pass" if ok_func else "Fail"},',
        '  "metrics": {"score": 1}, "budget_usage": {"area_um2": int(d["area_um2"]), "power_uw": int(d["power_uw"])},',
        '  "artifacts": {"dut": "4"*64}',
        '}))',
      ].join('\n') + '\n');

      execFileSync('git', ['init', '-q'], { cwd: repoDir });
      execFileSync('git', ['config', 'user.email', 'test@example.invalid'], { cwd: repoDir });
      execFileSync('git', ['config', 'user.name', 'PRISM Test'], { cwd: repoDir });
      execFileSync('git', ['add', '--all'], { cwd: repoDir });
      execFileSync('git', ['commit', '-q', '-m', 'pre-design chip with frozen oracle controls'], { cwd: repoDir });

      writeFileSync(intentFile, JSON.stringify({
        schema: 'prism.intent-spec/v1',
        project: 'PreDesign BLE Test',
        epoch: 1,
        process_pdk: 'sky130A',
        summary: 'Pre-design chip with frozen positive/negative oracle controls.',
        dimensions: {
          process_shuttle_boundary: { clarity_permille: 950, summary: 'IHP SG13G2 2x2 shuttle tile', open_questions: [] },
          power_clock_interface: { clarity_permille: 950, summary: '1.2V core rail and external clock', open_questions: [] },
          hard_must_vs_target_specs: { clarity_permille: 950, summary: 'Headroom >= 5000 uV Hard Spec', open_questions: [] },
          pvt_mc_verification_scope: { clarity_permille: 950, summary: 'tt and ss PVT corners', open_questions: [] },
          tradeoff_hierarchy: { clarity_permille: 950, summary: 'Fixed shuttle tile area takes priority', open_questions: [] },
          resource_abort_policy: { clarity_permille: 950, summary: '$50 LLM spend cap, 600 CPU min', open_questions: [] },
        },
        specifications: [{
          id: 'S-1', block: 'W_analog', parameter: 'Headroom', tier: 'hard', direction: 'min',
          limit_scaled: 5000, scale: 1, limit_text: '5000', target_text: '6500', unit: 'uV', conditions: 'tt/ss',
        }],
        tradeoff_hierarchy: {
          non_negotiable: ['Area <= 100000 um2'],
          acceptable_compromises: ['Power up to 1 mW'],
          frozen_at_hg1: ['governance/', 'verify/'],
          delegated_to_ai: ['workspace/cells/'],
        },
        spend_cap: { hard_cap_usd_cents: 5000, max_cpu_minutes: 600 },
        exclusions: [],
      }));

      // Real shell bound to repoDir; ONLY ctx.agent is mocked.
      let chCount = 0;
      let agentCalls = 0;
      const archivedPayloads = new Map();
      const ac = new AbortController();
      const realCtx = {
        run: { runId: 'e2e-real-cli', signal: ac.signal },
        phase() {},
        async evidence(data) {
          const text = typeof data === 'string' ? data : JSON.stringify(data);
          const sha256 = createHash('sha256').update(text).digest('hex');
          archivedPayloads.set(sha256, text);
          return { ref: sha256, sha256, path: sha256, bytes: Buffer.byteLength(text) };
        },
        async shell(cmd, opts) {
          const res = spawnSync('/bin/bash', ['-c', cmd], {
            cwd: repoDir,
            env: {
              ...process.env,
              PRISM_TOOLS_BASE: stubToolsBase,
              PRISM_PDK_BASE: stubPdkBase,
              ...(opts?.env ?? {}),
            },
            encoding: 'utf8',
            timeout: opts?.timeoutMs ?? 60_000,
          });
          return { exitCode: res.status ?? 1, stdout: res.stdout ?? '', stderr: res.stderr ?? '' };
        },
        async agent(prompt, options) {
          agentCalls++;
          const parsedInput = JSON.parse(prompt.split('\n').at(-1));
          const snap = parsedInput.snapshot_sha256;
          if (options.prismMode === 'pre_hg1_plan' && parsedInput.previous) return replyToIssues(parsedInput);
          if (options.prismMode === 'pre_hg1_plan') return VALID_BLUEPRINT;
          if (options.prismMode === 'pre_hg1_challenge') {
            chCount++;
            return {
              model: 'google-ai-ultra/gemini-4-carbon:high',
              snapshot_sha256: snap,
              verdict: chCount === 1 ? 'REVISE' : 'PASS',
              requires_repo_edit: false,
              steelman_summary: chCount === 1 ? 'Refine plot plan coverage.' : 'All bindings verified.',
              work_convergence_ok: chCount > 1,
              concerns: chCount === 1 ? ['Clarify worst-case sweep'] : [],
            };
          }
          if (options.prismMode === 'pre_hg1_model_probe') return { ok: true };
          if (options.prismMode === 'pre_hg1_critic') {
            return {
              model: 'openai-codex/gpt-6.3-astra:high',
              snapshot_sha256: snap,
              verdict: 'APPROVE',
              requires_repo_edit: false,
              p0_loopholes: [],
              p1_findings: [],
              macro_guards_verified: true,
              rationale: 'Oracle positive/negative controls and bindings verified.',
            };
          }
          throw new Error(`Unexpected mode: ${options.prismMode}`);
        },
      };

      // S-01 + S-02/Q-01 + S-03 + PHY-012: pre-design unimplemented Works + Challenger REVISE + assigned_model pinning
      let sawChallengeAssignedModel = '';
      let sawCriticAssignedModel = '';
      let sawCriticEnum = null;
      const origAgent = realCtx.agent;
      realCtx.agent = async (prompt, options) => {
        const parsedInput = JSON.parse(prompt.split('\n').at(-1));
        if (options.prismMode === 'pre_hg1_challenge') {
          sawChallengeAssignedModel = String(parsedInput.assigned_model || '');
        }
        if (options.prismMode === 'pre_hg1_critic') {
          sawCriticAssignedModel = String(parsedInput.assigned_model || '');
          sawCriticEnum = options.outputSchema?.properties?.model?.enum ?? null;
        }
        return origAgent(prompt, options);
      };
      const { report, archive } = await prismPreHg1Ralplan.run({ intent_path: intentFile, max_iterations: 3 }, realCtx);
      assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(report.freeze_allowed, true);
      assert.equal(report.iterations_used, 2);
      assert.equal(sawChallengeAssignedModel, 'google-ai-ultra/gemini-4-carbon:high');
      assert.equal(sawCriticAssignedModel, 'openai-codex/gpt-6.3-astra:high');
      assert.deepEqual(sawCriticEnum, ['openai-codex/gpt-6.3-astra:high', 'openai-codex/gpt-6.3-astra']);
      const rpDoc = JSON.parse(archivedPayloads.get(archive['Ralplan.json'].sha256));
      assert.equal(rpDoc.iterations.length, 2);
      assert.equal(rpDoc.iterations[0].challenger_review.verdict, 'REVISE');
      assert.equal(rpDoc.iterations[0].critic_review.verdict, 'APPROVE');
      assert.equal(rpDoc.iterations[1].critic_review.verdict, 'APPROVE');
      assert.equal(rpDoc.iterations[1].walking_skeleton_evidence.oracle_controls_passed, true);
      assert.deepEqual(rpDoc.iterations[1].walking_skeleton_evidence.unimplemented_works, ['W_analog', 'W_digital']);

      // Post-HG1 Atomic Gate still strictly FAILS unimplemented Works!
      const headSha = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: repoDir, encoding: 'utf8' }).trim();
      const postRes = spawnSync(
        realCli,
        ['oracle-work', '--root', repoDir, '--frozen', headSha, '--work', 'W_analog', '--dry-run-unfrozen', '--json'],
        {
          encoding: 'utf8',
          env: { ...process.env, PRISM_TOOLS_BASE: stubToolsBase, PRISM_PDK_BASE: stubPdkBase },
        },
      );
      assert.equal(postRes.status, 1);
      assert.equal(JSON.parse(postRes.stdout).gate.result, 'Fail');

      // S-04: Uncommitted edit stops fail-closed with 0 LLM calls.
      const beforeAgentCalls = agentCalls;
      write('governance/floorplan.yaml', 'tile_um: [250, 250]\n');
      const dirtyRes = await prismPreHg1Ralplan.run({ intent_path: intentFile }, realCtx);
      assert.equal(dirtyRes.report.status, 'DIRTY_WORKTREE');
      assert.equal(agentCalls, beforeAgentCalls);
      assert.ok(Array.isArray(dirtyRes.report.blocked_reasons) && dirtyRes.report.blocked_reasons.length > 0);
      assert.match(String(dirtyRes.report.summary_text), /\/prism-dashboard/);
    } finally {
      rmSync(baseTmp, { recursive: true, force: true });
    }
  }, process.env.PRISM_CLI));

test('V-11 & D-03: prismPreHg1Ralplan never auto-skips on {}, requires explicit skip_interview: true, and guides prism-interview on incomplete', () =>
  makeEnv(async () => {
    // 1. Omitting BOTH intent_path and skip_interview -> BLOCKED with INTERVIEW_REQUIRED (zero shell/inference)!
    const { ctx: reqCtx, calls: reqCalls } = makeCtx({ evidenceStatus: 'EVIDENCE_READY', evidenceExit: 0 });
    const reqRes = await prismPreHg1Ralplan.run({}, reqCtx);
    assert.equal(reqRes.report.status, 'INTERVIEW_REQUIRED');
    assert.equal(reqRes.report.interview_skipped, false);
    assert.equal(reqRes.report.iterations_used, 0);
    assert.equal(reqRes.report.blocked_reasons[0].code, 'INTERVIEW_REQUIRED');
    assert.match(String(reqRes.report.blocked_reasons[0].next_action), /prism-interview/);
    assert.match(String(reqRes.report.blocked_reasons[0].next_action), /skip_interview/);
    assert.equal(reqCalls.filter(c => c.kind === 'agent').length, 0);
    assert.equal(reqCalls.filter(c => c.kind === 'shell' && c.cmd.includes('interview-check')).length, 0);

    // 2. Passing BOTH intent_path and skip_interview: true -> mutually exclusive error!
    await assert.rejects(
      () => prismPreHg1Ralplan.run({ intent_path: '/tmp/intent.json', skip_interview: true }, reqCtx),
      /mutually exclusive/,
    );

    // 3. Explicit skip_interview: true runs --skip-interview and surfaces structured blocked_reasons!
    const { ctx, calls } = makeCtx({ evidenceStatus: 'MECHANICAL_BLOCKED', evidenceExit: 1 });
    const { report } = await prismPreHg1Ralplan.run({ skip_interview: true }, ctx);
    assert.equal(report.status, 'MECHANICAL_BLOCKED');
    assert.equal(report.interview_skipped, true);
    assert.equal(report.iterations_used, 0);
    assert.ok(Array.isArray(report.blocked_reasons) && report.blocked_reasons.length > 0);
    assert.match(String(report.summary_text), /詳しく見る： \/prism-dashboard/);
    const ivCall = calls.find(c => c.kind === 'shell' && c.cmd.includes('interview-check'));
    assert.ok(ivCall && ivCall.cmd.includes('--skip-interview'));
  }));

test('H-10, H-12a, PHY-005, PHY-006: interview stop uses real HEAD SHA, compares ambiguity vs limit, renders 6 dims, and closes RUNNING rows', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-phy-ts-'));
    const savedState = process.env.PRISM_STATE_DIR;
    process.env.PRISM_STATE_DIR = join(tmp, 'state');
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Test Chip' }));
    try {
      // 1. Interview incomplete -> real HEAD SHA (not 0000...), ambiguity comparison, 6 dimensions
      const { ctx: stopCtx } = makeCtx({ interviewReady: false });
      const stopRes = await prismPreHg1Ralplan.run({ intent_path: intentFile }, stopCtx);
      assert.equal(stopRes.report.status, 'INTERVIEW_INCOMPLETE');
      const blk = stopRes.report.blocked_reasons[0];
      assert.match(String(blk.actual), /曖昧度 37\.7%.*明確度 62\.3%/);
      assert.match(String(blk.threshold), /曖昧度 <= 15\.0%/);
      assert.match(String(blk.next_action), /prism-interview/);
      assert.ok(!String(blk.next_action).includes('skip_interview'));

      // Verify progress.json written to PRISM_STATE_DIR
      const { readdirSync } = await import('node:fs');
      const chipsDir = join(tmp, 'state', 'chips');
      const slug = readdirSync(chipsDir)[0];
      const progStop = JSON.parse(readFileSync(join(chipsDir, slug, 'progress.json'), 'utf8'));
      assert.equal(progStop.commit_sha, 'e'.repeat(40));
      assert.equal(progStop.interview_detail.dimensions.length, 6);

      // 2. Successful full run -> zero leftover RUNNING rows in trajectory (H-12a)
      const { ctx: okCtx } = makeCtx({ interviewReady: true });
      const okRes = await prismPreHg1Ralplan.run({ intent_path: intentFile }, okCtx);
      assert.equal(okRes.report.status, 'READY_FOR_HG1_DOSSIER');
      const progOk = JSON.parse(readFileSync(join(chipsDir, slug, 'progress.json'), 'utf8'));
      const stages = Object.fromEntries(progOk.pre_hg1_pipeline.stages.map(s => [s.id, s]));
      assert.equal(stages.interview.status, 'done');
      assert.match(stages.interview.detail, /設計意図/);
      assert.equal(stages.evidence.status, 'done');
      assert.ok(Array.isArray(progOk.trajectory) && progOk.trajectory.length >= 4);
      const leftoverRunning = progOk.trajectory.filter(row => row.outcome === 'RUNNING');
      assert.deepEqual(leftoverRunning, []);

      // 3. PHY-008: When Planner throws an error (e.g. untrusted project), dashboard MUST NOT remain stuck in RUNNING!
      const { ctx: errCtx } = makeCtx({ interviewReady: true });
      errCtx.agent = async () => {
        throw new Error('PRISM requires a trusted launch project');
      };
      await assert.rejects(
        () => prismPreHg1Ralplan.run({ intent_path: intentFile, probe_models: false }, errCtx),
        /PRISM requires a trusted launch project/,
      );
      const progErr = JSON.parse(readFileSync(join(chipsDir, slug, 'progress.json'), 'utf8'));
      assert.equal(progErr.pre_hg1_pipeline.active_role, undefined);
      const planStage = progErr.pre_hg1_pipeline.stages.find(s => s.id === 'plan');
      assert.equal(planStage.status, 'stopped');
      assert.equal(progErr.states.ralplan, 'stopped');
      assert.deepEqual(progErr.workers.filter(w => w.state === 'running'), []);
      assert.deepEqual(progErr.ralplan_iterations.filter(it => it.status === 'RUNNING'), []);
      assert.deepEqual(progErr.trajectory.filter(row => row.outcome === 'RUNNING'), []);
      assert.equal(progErr.trajectory.at(-1).outcome, 'ERROR');
      assert.equal(progErr.blocked_reasons[0].code, 'PROJECT_UNTRUSTED');
      assert.match(progErr.blocked_reasons[0].next_action, /--approve/);
    } finally {
      if (savedState === undefined) delete process.env.PRISM_STATE_DIR;
      else process.env.PRISM_STATE_DIR = savedState;
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('V-17..V-22 acceptance criteria: total timebox across retries, timeout handoff, 10+ steps, full-check before consensus, and relaxation halt', () =>
  makeEnv(async () => {
    const { runStructuredSubagent } = await import('../functions/structuredSubagent.ts');
    const tmp = mkdtempSync(join(tmpdir(), 'prism-v17-v22-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'Timebox Chip' }));
    try {
      // Criterion 2: Even with 2 schema-repair retries, total elapsed time NEVER exceeds step timeoutMs!
      let fakeNow = 1_000_000;
      const seenTimeouts = [];
      const seenWrapUp = [];
      const resTb = await runStructuredSubagent(
        { run: { signal: new AbortController().signal } },
        {
          role: 'prism-architect',
          label: 'Timebox test',
          schemaName: 'challenger_review',
          outputSchema: {
            type: 'object',
            additionalProperties: false,
            required: ['verdict'],
            properties: { verdict: { type: 'string', enum: ['PASS'] } },
          },
          task: 'Return PASS',
          data: { x: 1 },
          timeoutMs: 600_000,
          wrapUpMs: 120_000,
          allowTimeoutHandoff: true,
          clock: () => fakeNow,
          async invoke(prompt, opts) {
            seenTimeouts.push(opts.timeoutMs);
            seenWrapUp.push(prompt.includes('TIMEBOX WRAP-UP'));
            if (seenTimeouts.length === 1) {
              fakeNow += 500_000; // 100s remaining -> triggers wrap-up on attempt 2!
              return { verdict: 'BAD_ENUM' };
            }
            fakeNow += 120_000; // exceeds 600s total deadline on attempt 2!
            return { verdict: 'PASS' };
          },
        },
      );
      assert.equal(resTb.timedOut, true);
      assert.deepEqual(seenTimeouts, [600_000, 100_000]);
      assert.deepEqual(seenWrapUp, [false, true]);

      // Criterion 1 + 3 + 5: Timeout handoff continues to next step, and 10+ iterations run in one invocation!
      let plannerCalls = 0;
      const { ctx: loopCtx } = makeCtx({
        interviewReady: true,
        challengeSeq: Array(11).fill('REVISE').concat(['PASS']),
        challengeRepoEditSeq: Array(12).fill(false),
        criticSeq: ['APPROVE'],
      });
      const origLoopAgent = loopCtx.agent;
      loopCtx.agent = async (prompt, opts) => {
        if (opts.prismMode === 'pre_hg1_plan') {
          plannerCalls += 1;
          if (plannerCalls === 1) {
            throw new Error('Request timeout exceeded');
          }
        }
        return origLoopAgent(prompt, opts);
      };
      const loopRes = await prismPreHg1Ralplan.run(
        { intent_path: intentFile, max_iterations: 15, step_sec: 60 },
        loopCtx,
      );
      assert.equal(loopRes.report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(loopRes.report.iterations_used, 3); // timeout, first completed review, one reconsideration
      assert.equal(plannerCalls, 3);

      // Criterion 4: Fast-check mode forces full uncached re-verification before Critic/consensus!
      const { ctx: fastCtx, calls: fastCalls } = makeCtx({ interviewReady: true });
      const fastRes = await prismPreHg1Ralplan.run(
        {
          intent_path: intentFile,
          max_iterations: 3,
          fast_check_steps: true,
          cache_dir: join(tmp, 'cache'),
          findings: [],
        },
        fastCtx,
      );
      assert.equal(fastRes.report.status, 'READY_FOR_HG1_DOSSIER');
      const evCmds = fastCalls.filter(c => c.kind === 'shell' && c.cmd.includes('ralplan-evidence')).map(c => c.cmd);
      assert.ok(evCmds.length >= 1);

      // Criterion 6: Relaxation diff from pre-hg1-diff halts fail-closed with RELAXATION_APPROVAL_REQUIRED!
      const { ctx: relCtx } = makeCtx({ interviewReady: true });
      const origRelShell = relCtx.shell;
      relCtx.shell = async (cmd, opts) => {
        if (cmd.includes('pre-hg1-diff')) {
          return {
            exitCode: 0,
            stdout: fullDiff(opts, { schema: 'prism.pre-hg1-diff/v1',
              base_revision: 'a'.repeat(40),
              head_revision: 'e'.repeat(40),
              changed_files: ['verify/run_div.py'],
              relaxation_detected: true,
              relaxation_count: 1,
              tightening_count: 0,
              other_change_count: 0,
              relaxations: [{ file: 'verify/run_div.py', kind: 'worst_corner_token_reduced', target: 'res_bcs', before: 'count=2', after: 'count=0', detail: 'res_bcs reduced' }],
              tightenings: [],
              other_changes: [],
              summary: '1 relaxation(s)',
            }),
            stderr: '',
          };
        }
        return origRelShell(cmd, opts);
      };
      const relRes = await prismPreHg1Ralplan.run(
        { intent_path: intentFile, base_revision: 'a'.repeat(40) },
        relCtx,
      );
      assert.equal(relRes.report.status, 'RELAXATION_APPROVAL_REQUIRED');
      assert.equal(relRes.report.freeze_allowed, false);
      assert.equal(relRes.report.short_circuited_at, 'condition_diff_guard');
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('r17: host-authoritative critic model prevents Gemini same_vendor_critic retry when echoing challenger model', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-r17-critic-'));
    const intentFile = join(tmp, 'intent.json');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'demo' }));
    try {
      const { ctx, calls } = makeCtx({ interviewReady: true });
      const origShell = ctx.shell;
      const origAgent = ctx.agent;
      let criticValidatedModels = [];
      let criticAgentCalls = 0;

      // Simulate OpenAI Architect/Builder + Google Gemini cross-vendor Reviewer in HEAD:prism.json
      ctx.shell = async (cmd, opts) => {
        if (cmd.includes('git show') && opts?.env?.PRISM_HEAD_FILE === 'prism.json') {
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema: 'prism.project/v1',
              mode: 'chip',
              models: {
                'prism-architect': 'openai-codex/gpt-6.3-astra:high',
                'prism-builder': 'openai-codex/gpt-6.3-astra:medium',
                'prism-reviewer': 'google-ai-ultra/gemini-4-carbon:high',
              },
            }),
            stderr: '',
          };
        }
        if (cmd.includes('schema --validate') && opts?.env?.PRISM_SCHEMA_NAME === 'critic_review') {
          const raw = opts?.env?.PRISM_SCHEMA_FILE ? readFileSync(opts.env.PRISM_SCHEMA_FILE, 'utf8') : '{}';
          const payload = JSON.parse(raw);
          criticValidatedModels.push(payload.model);
          const sameVendor = String(payload.model || '').startsWith('openai-codex/');
          return {
            exitCode: sameVendor ? 1 : 0,
            stdout: JSON.stringify({
              valid: !sameVendor,
              errors: sameVendor ? [{ path: '$.model', code: 'same_vendor_critic', message: 'same vendor' }] : [],
            }),
            stderr: '',
          };
        }
        return origShell(cmd, opts);
      };

      // Gemini Reviewer mistakenly echoes Architect's openai-codex model in raw JSON reply on attempt 1
      ctx.agent = async (prompt, options) => {
        if (options.prismMode === 'pre_hg1_critic') {
          criticAgentCalls += 1;
          assert.ok(prompt.includes('google-ai-ultra/gemini-4-carbon:high'));
          return {
            model: 'openai-codex/gpt-6.3-astra:high',
            snapshot_sha256: SNAP,
            verdict: 'APPROVE',
            requires_repo_edit: false,
            p0_loopholes: [],
            p1_findings: [],
            macro_guards_verified: true,
            rationale: 'Audited cleanly',
          };
        }
        return origAgent(prompt, options);
      };

      const res = await prismPreHg1Ralplan.run({ intent_path: intentFile }, ctx);
      assert.equal(res.report.status, 'READY_FOR_HG1_DOSSIER');
      assert.equal(criticAgentCalls, 1, 'should pass on attempt 1 with zero same_vendor_critic retry');
      assert.deepEqual(criticValidatedModels, ['google-ai-ultra/gemini-4-carbon:high']);
      assert.ok(calls.some(c => c.kind === 'shell'));
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));

test('r22 J-03/J-04/J-05/J-07/V-26/V-28: initial MECHANICAL_BLOCKED repair entry, fail-closed diff error, quarantine+reset+itemized approval, partial edits', () =>
  makeEnv(async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'prism-r22-ts-'));
    const intentFile = join(tmp, 'intent.json');
    const cacheDir = join(tmp, 'cache');
    writeFileSync(intentFile, JSON.stringify({ schema: 'prism.intent-spec/v1', project: 'r22-chip' }));
    try {
      // 1. J-04: pre-hg1-diff non-zero exit (e.g. invalid base_revision) halts fail-closed as DIFF_CHECK_FAILED!
      const { ctx: diffErrCtx } = makeCtx({ interviewReady: true });
      const origDiffShell = diffErrCtx.shell;
      diffErrCtx.shell = async (cmd, opts) => {
        if (cmd.includes('pre-hg1-diff')) {
          return { exitCode: 2, stdout: '', stderr: 'fatal: ambiguous argument nonexistent_sha' };
        }
        return origDiffShell(cmd, opts);
      };
      const diffErrRes = await prismPreHg1Ralplan.run(
        { intent_path: intentFile, base_revision: 'nonexistent_sha', cache_dir: cacheDir },
        diffErrCtx,
      );
      assert.equal(diffErrRes.report.status, 'DIFF_CHECK_FAILED');
      assert.equal(diffErrRes.report.freeze_allowed, false);
      assert.equal(diffErrRes.report.short_circuited_at, 'condition_diff_error');

      // 2. J-05: itemized approved_relaxations allows ONLY matched item and blocks unmatched items!
      const { ctx: itemCtx } = makeCtx({ interviewReady: true });
      const origItemShell = itemCtx.shell;
      itemCtx.shell = async (cmd, opts) => {
        if (cmd.includes('pre-hg1-diff')) {
          return {
            exitCode: 0,
            stdout: fullDiff(opts, { schema: 'prism.pre-hg1-diff/v1',
              base_revision: 'a'.repeat(40),
              head_revision: 'e'.repeat(40),
              changed_files: ['verify/run_work.py'],
              relaxation_detected: true,
              relaxation_count: 2,
              tightening_count: 0,
              other_change_count: 0,
              relaxations: [
                { file: 'verify/run_work.py', kind: 'constant_relaxed', target: 'R_VDD_OHM', before: '5', after: '1', detail: 'R_VDD_OHM 5 -> 1' },
                { file: 'verify/run_work.py', kind: 'constant_relaxed', target: 'LIMIT_MAX', before: '10', after: '50', detail: 'LIMIT_MAX 10 -> 50' },
              ],
              tightenings: [],
              other_changes: [],
              summary: '2 relaxation(s)',
            }),
            stderr: '',
          };
        }
        return origItemShell(cmd, opts);
      };
      // Approving only R_VDD_OHM still blocks LIMIT_MAX!
      const partialRes = await prismPreHg1Ralplan.run(
        {
          intent_path: intentFile,
          base_revision: 'a'.repeat(40),
          cache_dir: cacheDir,
          approved_relaxations: [{ file: 'verify/run_work.py', target: 'R_VDD_OHM', before: '5', after: '1' }],
        },
        itemCtx,
      );
      assert.equal(partialRes.report.status, 'RELAXATION_APPROVAL_REQUIRED');
      assert.equal(partialRes.report.unapproved_relaxations.length, 1);
      assert.equal(partialRes.report.unapproved_relaxations[0].target, 'LIMIT_MAX');

      // Approving BOTH items passes!
      const bothRes = await prismPreHg1Ralplan.run(
        {
          intent_path: intentFile,
          base_revision: 'a'.repeat(40),
          cache_dir: cacheDir,
          approved_relaxations: [
            { file: 'verify/run_work.py', target: 'R_VDD_OHM', before: '5', after: '1' },
            { file: 'verify/run_work.py', target: 'LIMIT_MAX', before: '10', after: '50' },
          ],
        },
        itemCtx,
      );
      assert.equal(bothRes.report.status, 'READY_FOR_HG1_DOSSIER');

      // 3. J-03 + J-05 quarantine/reset + J-07 partial edits + V-28 order/file/line_hint:
      // Initial MECHANICAL_BLOCKED (AI-fixable) enters repair step loop directly when findings provided!
      const repoDir = join(tmp, 'chip-j03');
      mkdirSync(join(repoDir, 'verify'), { recursive: true });
      writeFileSync(join(repoDir, 'verify/run_work.py'), 'LIMIT_MIN = 10\n');
      const prevCwd = process.cwd();
      process.chdir(repoDir);
      try {
        let evCallCount = 0;
        let headSha = '1'.repeat(40);
        const sawOrderSeq = [];
        let sawLineHint = '';
        let sawStepBudgetSec = 0;
        const gitOps = [];

        const { ctx: j03Ctx } = makeCtx({ interviewReady: true });
        const origJ03Shell = j03Ctx.shell;
        j03Ctx.shell = async (cmd, opts) => {
          if (cmd.includes('git rev-parse HEAD') || cmd.includes('git rev-parse --verify')) {
            return { exitCode: 0, stdout: `${headSha}\n`, stderr: '' };
          }
          if (cmd.includes('git add -- ')) {
            gitOps.push('add');
            return { exitCode: 0, stdout: '', stderr: '' };
          }
          if (cmd.includes('git commit -m')) {
            gitOps.push('commit');
            headSha = headSha === '1'.repeat(40) ? '2'.repeat(40) : '5'.repeat(40);
            return { exitCode: 0, stdout: '', stderr: '' };
          }
          if (cmd.includes('git update-ref') || cmd.includes('git reset --keep')) {
            gitOps.push(cmd.includes('reset') ? `reset:${opts?.env?.PRISM_PREV_HEAD}` : `quar:${opts?.env?.PRISM_QUAR_REF}`);
            if (cmd.includes('reset')) headSha = opts?.env?.PRISM_PREV_HEAD ?? headSha;
            return { exitCode: 0, stdout: '', stderr: '' };
          }
          if (cmd.includes('pre-hg1-diff')) {
            // Simulate clean non-relaxing edit
            return {
              exitCode: 0,
              stdout: fullDiff(opts, { schema: 'prism.pre-hg1-diff/v1',
                base_revision: '1'.repeat(40),
                head_revision: headSha,
                changed_files: ['verify/run_work.py'],
                relaxation_detected: false,
                relaxation_count: 0,
                tightening_count: 1,
                other_change_count: 0,
                relaxations: [],
                tightenings: [{ file: 'verify/run_work.py', kind: 'constant_tightened', target: 'LIMIT_MIN', before: '10', after: '20', detail: 'tightened' }],
                other_changes: [],
                summary: '0 relaxation(s)',
              }),
              stderr: '',
            };
          }
          if (cmd.includes('ralplan-evidence')) {
            evCallCount += 1;
            const okNow = evCallCount >= 2;
            return {
              exitCode: okNow ? 0 : 1,
              stdout: JSON.stringify({
                schema: 'prism.ralplan-evidence/v1',
                status: okNow ? 'EVIDENCE_READY' : 'MECHANICAL_BLOCKED',
                snapshot_sha256: SNAP,
                commit_sha: headSha,
                min_reserve_permille: 150,
                feasibility_evidence: { snapshot_sha256: SNAP, report_sha256: 'c'.repeat(64), report: {} },
                walking_skeleton_evidence: { snapshot_sha256: SNAP, l1_passed: okNow, dag_dry_run_passed: okNow },
                blocked_reasons: okNow
                  ? []
                  : [{ code: 'ORACLE_CONTROLS_FAILED', target: 'W_ana', node: 'skeleton', actual: 'bad fixture failed', threshold: 'PASS', next_action: 'fix verify/run_work.py', owner: 'ai' }],
              }),
              stderr: '',
            };
          }
          return origJ03Shell(cmd, opts);
        };
        const origJ03Agent = j03Ctx.agent;
        j03Ctx.agent = async (prompt, opts) => {
          if (opts.prismMode === 'pre_hg1_repair') {
            const parsed = JSON.parse(prompt.split('\n').at(-1));
            sawOrderSeq.push(parsed.finding.id);
            if (parsed.finding.id === 'FIRST') {
              sawLineHint = parsed.finding.line_hint;
              sawStepBudgetSec = parsed.step_budget_sec;
              return {
                finding_id: 'FIRST',
                edits: [{ path: 'verify/run_work.py', target: 'LIMIT_MIN = 10', replacement: 'LIMIT_MIN = 20' }],
                commit_message: 'fix(pre-hg1): tighten LIMIT_MIN via partial edit (1)',
                handoff: { done: ['tightened LIMIT_MIN to 20'], remaining: [], next: 'next finding', completed: true },
                rationale: 'J-07 compact search/replace step 1',
              };
            }
            return {
              finding_id: parsed.finding.id,
              edits: [{ path: 'verify/run_work.py', target: 'LIMIT_MIN = 20', replacement: 'LIMIT_MIN = 30' }],
              commit_message: 'fix(pre-hg1): tighten LIMIT_MIN via partial edit (2)',
              handoff: { done: ['tightened LIMIT_MIN to 30'], remaining: [], next: 'done', completed: true },
              rationale: 'J-07 compact search/replace step 2',
            };
          }
          return origJ03Agent(prompt, opts);
        };

        const j03Res = await prismPreHg1Ralplan.run(
          {
            intent_path: intentFile,
            max_iterations: 4,
            step_sec: 300,
            cache_dir: join(tmp, 'cache-j03'),
            findings: [
              { id: 'SECOND', order: 2, summary: 'Later finding', file: 'verify/run_work.py' },
              { id: 'FIRST', order: 1, summary: 'First finding', file: 'verify/run_work.py', line_hint: 'L1' },
            ],
          },
          j03Ctx,
        );
        // Both findings executed in exact V-28 order via partial edits, then reached READY_FOR_HG1_DOSSIER!
        assert.deepEqual(sawOrderSeq, ['FIRST', 'SECOND'], 'V-28 order field must sort FIRST ahead of SECOND');
        assert.equal(sawLineHint, 'L1');
        assert.equal(sawStepBudgetSec, 300);
        assert.equal(readFileSync(join(repoDir, 'verify/run_work.py'), 'utf8'), 'LIMIT_MIN = 30\n');
        assert.ok(gitOps.includes('commit'));
        assert.ok(evCallCount >= 3);
        assert.equal(j03Res.report.status, 'READY_FOR_HG1_DOSSIER');

        // 4. J-05 step relaxation -> quarantines bad commit & resets HEAD back to prevHead!
        const gitOpsRel = [];
        headSha = '3'.repeat(40);
        writeFileSync(join(repoDir, 'verify/run_work.py'), 'LIMIT_MIN = 20\n');
        const origRelStepShell = j03Ctx.shell;
        j03Ctx.shell = async (cmd, opts) => {
          if (cmd.includes('git rev-parse HEAD') || cmd.includes('git rev-parse --verify')) return { exitCode: 0, stdout: `${headSha}\n`, stderr: '' };
          if (cmd.includes('git commit -m')) {
            headSha = '4'.repeat(40);
            return { exitCode: 0, stdout: '', stderr: '' };
          }
          if (cmd.includes('git update-ref')) {
            gitOpsRel.push(`quar:${opts?.env?.PRISM_QUAR_REF}`);
            return { exitCode: 0, stdout: '', stderr: '' };
          }
          if (cmd.includes('git reset --keep')) {
            gitOpsRel.push(`reset:${opts?.env?.PRISM_PREV_HEAD}`);
            headSha = opts?.env?.PRISM_PREV_HEAD ?? headSha;
            return { exitCode: 0, stdout: '', stderr: '' };
          }
          if (cmd.includes('pre-hg1-diff')) {
            return {
              exitCode: 0,
              stdout: fullDiff(opts, { schema: 'prism.pre-hg1-diff/v1',
                base_revision: '3'.repeat(40),
                head_revision: '4'.repeat(40),
                changed_files: ['verify/run_work.py'],
                relaxation_detected: true,
                relaxation_count: 1,
                tightening_count: 0,
                other_change_count: 0,
                relaxations: [{ file: 'verify/run_work.py', kind: 'constant_relaxed', target: 'LIMIT_MIN', before: '20', after: '5', detail: 'relaxed' }],
                tightenings: [],
                other_changes: [],
                summary: '1 relaxation(s)',
              }),
              stderr: '',
            };
          }
          return origRelStepShell(cmd, opts);
        };
        j03Ctx.agent = async (prompt, opts) => {
          if (opts.prismMode === 'pre_hg1_repair') {
            return {
              finding_id: 'BAD-REL',
              edits: [{ path: 'verify/run_work.py', target: 'LIMIT_MIN = 20', replacement: 'LIMIT_MIN = 5' }],
              commit_message: 'bad relaxation attempt',
              handoff: { done: ['relaxed'], remaining: [], next: 'done', completed: true },
              rationale: 'attempting relaxation',
            };
          }
          return origJ03Agent(prompt, opts);
        };
        const quarRes = await prismPreHg1Ralplan.run(
          {
            intent_path: intentFile,
            max_iterations: 3,
            cache_dir: join(tmp, 'cache-quar'),
            findings: [{ id: 'BAD-REL', summary: 'test quarantine', file: 'verify/run_work.py' }],
          },
          j03Ctx,
        );
        assert.equal(quarRes.report.status, 'RELAXATION_APPROVAL_REQUIRED');
        assert.equal(quarRes.report.reverted_to, '3'.repeat(40));
        assert.match(String(quarRes.report.quarantined_ref), /^refs\/prism-rejected-relaxation\//);
        assert.equal(headSha, '3'.repeat(40), 'HEAD must be reset to prevHead');
        assert.ok(gitOpsRel.some(op => op.startsWith('quar:')));
        assert.ok(gitOpsRel.includes(`reset:${'3'.repeat(40)}`));
      } finally {
        process.chdir(prevCwd);
      }
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  }));
