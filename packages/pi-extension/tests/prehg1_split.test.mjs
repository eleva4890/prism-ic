import { opinions, response as replyToIssues } from './reviewFixture.mjs';
import test, { after, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

// Stub the Worker host before importing workflow modules (mirrors host.mjs).
await import('./worker-fixture.mjs');
const facade = await import('../functions/prismPreHg1.ts');
const { prismPreHg1Ralplan } = facade;

const FUNCTIONS = new URL('../functions/', import.meta.url);
const PARTS = ['prismPreHg1.ts', 'preHg1Repair.ts', 'preHg1Consensus.ts'];
const source = name => readFileSync(new URL(name, FUNCTIONS), 'utf8');

// Every run owns its working tree, dashboard state and owner-base state, so parallel test files cannot interfere.
const home = process.cwd();
const root = mkdtempSync(join(tmpdir(), 'prism-prehg1-split-'));
const saved = { ...process.env };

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

const HEAD = 'e'.repeat(40);
const SNAP = process.env.PRISM_SYNTHETIC_KICKOFF_SNAPSHOT || 'b'.repeat(64);
const ARCHITECT = 'google-ai-ultra/gemini-4-carbon:high';
const REVIEWER = 'openai-codex/gpt-6.3-astra:high';
const RELAXED = { file: 'verify/run_work.py', target: 'LIMIT_MIN', before: '10', after: '1', detail: 'LIMIT_MIN 10 -> 1' };

beforeEach(() => {
  process.chdir(home);
  rmSync(root, { recursive: true, force: true });
  for (const dir of ['chip/verify', 'state', 'cache']) mkdirSync(join(root, dir), { recursive: true });
  process.chdir(join(root, 'chip'));
  writeFileSync('verify/run_work.py', 'LIMIT_MIN = 10\n');
  Object.assign(process.env, {
    PRISM_MODE: 'chip',
    PRISM_CLI: '/usr/bin/prism',
    PRISM_CI_SHA: 'a'.repeat(40),
    PRISM_STATE_DIR: join(root, 'state'),
  });
});

after(() => {
  process.chdir(home);
  rmSync(root, { recursive: true, force: true });
  for (const key of ['PRISM_MODE', 'PRISM_CLI', 'PRISM_CI_SHA', 'PRISM_STATE_DIR']) {
    if (saved[key] === undefined) delete process.env[key];
    else process.env[key] = saved[key];
  }
});

const openSchema = (...names) => ({
  type: 'object', additionalProperties: false, properties: Object.fromEntries(names.map(name => [name, {}])),
});
const SCHEMAS = {
  planner_blueprint: openSchema('options', 'pre_mortem', 'adr'),
  challenger_review: openSchema(
    'model', 'snapshot_sha256', 'verdict', 'requires_repo_edit', 'steelman_summary', 'concerns',
    'kickoff_blockers', 'blueprint_revisions', 'hg2_closure_items',
  ),
  critic_review: openSchema(
    'model', 'snapshot_sha256', 'verdict', 'requires_repo_edit', 'p0_loopholes', 'p1_findings', 'macro_guards_verified', 'rationale', 'hg2_closure_items', 'prior_issue_reviews',
  ),
  oracle_audit_review: openSchema(
    'model', 'snapshot_sha256', 'verify_tree_sha256', 'verdict', 'findings', 'adversarial_checks_summary', 'rationale',
  ),
  pre_hg1_repo_patch: openSchema('finding_id', 'commit_message', 'rationale', 'handoff', 'edits', 'files'),
};
const PASS = { verdict: 'PASS', requires_repo_edit: false, steelman_summary: 's', concerns: [] };
const APPROVE = {
  verdict: 'APPROVE', requires_repo_edit: false, p0_loopholes: [], p1_findings: [], macro_guards_verified: true, rationale: 'solid',
};
const fix = (from, to, completed = true) => ({
  finding_id: 'F1', commit_message: 'fix(verify): F1', rationale: 'r',
  handoff: { done: ['edited'], remaining: [], next: 'n', completed },
  edits: [{ path: 'verify/run_work.py', target: `LIMIT_MIN = ${from}`, replacement: `LIMIT_MIN = ${to}` }],
});

/** Host mock: `replies[mode]` and `evidence` are sequences whose last entry repeats. */
function host({ replies = {}, evidence = [{}], diff = {}, schemas = SCHEMAS, models, epoch = 1 } = {}) {
  const log = { shell: [], agent: [], head: HEAD, commits: 0 };
  const next = (list, used) => list[Math.min(used, list.length - 1)];
  const used = {};
  const ok = (doc, exitCode = 0) => ({ exitCode, stdout: typeof doc === 'string' ? doc : JSON.stringify(doc), stderr: '' });
  const files = {
    'prism.json': JSON.stringify({
      mode: 'chip',
      models: models ?? { 'prism-architect': ARCHITECT, 'prism-builder': ARCHITECT, 'prism-reviewer': REVIEWER },
    }),
    'verify/run_l1.py': 'L1_STUB = True',
    'governance/plan.json': JSON.stringify({ epoch: 1, atomic_gates: { W_analog: { required_checks: ['headroom','pex','drc_clean'] } } }),
    'governance/contract.json': JSON.stringify({ chip_name: 'Split Chip', epoch: 1 }),
    'governance/dag.yaml': 'epoch: 1\n',
    'governance/budget.yaml': 'schema: prism.budget/v1\nepoch: 1\n',
  };
  const ctx = {
    run: { runId: 'split', signal: new AbortController().signal },
    phase() {},
    async evidence(data) {
      const text = typeof data === 'string' ? data : JSON.stringify(data);
      const sha256 = createHash('sha256').update(text).digest('hex');
      return { ref: sha256, sha256, path: sha256, bytes: text.length };
    },
    async shell(cmd, opts) {
      const env = opts?.env ?? {};
      const payloadFile = env.PRISM_RALPLAN_FILE ?? env.PRISM_SCHEMA_FILE;
      const payloadText = payloadFile ? readFileSync(payloadFile, 'utf8') : undefined;
      log.shell.push({ cmd, env, ...(payloadText !== undefined ? { payloadText } : {}) });
      if (cmd.includes('git rev-parse HEAD')) return ok(`${log.head}\n`);
      if (cmd.includes('git rev-parse --verify')) return ok(log.head);
      if (cmd.includes('git status')) return ok('');
      if (cmd.includes('git show')) return files[opts.env.PRISM_HEAD_FILE] ? ok(files[opts.env.PRISM_HEAD_FILE]) : ok('', 128);
      if (cmd.includes('git commit')) {
        log.commits += 1;
        log.head = String(log.commits).repeat(40);
        return ok('');
      }
      if (cmd.includes('git reset')) {
        log.head = opts.env.PRISM_PREV_HEAD;
        return ok('');
      }
      if (cmd.startsWith('git ')) return ok('');
      if (cmd.includes('interview-check')) return ok({ project: 'Split Chip', epoch, ready_for_ralplan: true, intent_sha256: 'd'.repeat(64) });
      if (cmd.includes('compile-graph')) return ok({ schema: 'prism.compiled-graph/v1', work_order: ['W_a'], parallel_waves: [['W_a']] });
      if (cmd.includes('schema --name')) {
        const schema = schemas[opts.env.PRISM_SCHEMA_NAME];
        return schema ? ok(schema) : ok('', 2);
      }
      if (cmd.includes('schema --validate')) return ok({ valid: true, errors: [] });
      if (cmd.includes('pre-hg1-diff')) {
        return diff === 'error' ? ok('', 2) : ok(fullDiff(opts, diff));
      }
      if (cmd.includes('ralplan-check')) return ok({ freeze_allowed: true, hard_blockers: [], review_dissent: opinions(opts) });
      const doc = next(evidence, used.evidence ?? 0);
      used.evidence = (used.evidence ?? 0) + 1;
      return ok({ schema: 'prism.ralplan-evidence/v1', commit_sha: log.head, status: 'EVIDENCE_READY', snapshot_sha256: SNAP, min_reserve_permille: 180, ...doc },
        (doc.status ?? 'EVIDENCE_READY') === 'EVIDENCE_READY' ? 0 : 1);
    },
    async agent(prompt, options) {
      const mode = options.prismMode;
      const sent = JSON.parse(prompt.split('\n').at(-1));
      log.agent.push({ mode, role: options.role, prompt, data: sent.facts ?? sent });
      if (mode === 'pre_hg1_plan' && (sent.facts ?? sent).previous) return replyToIssues(sent);
      const list = {
        pre_hg1_model_probe: [{ ok: true }],
        pre_hg1_plan: [{ options: [{ option_id: 'A', status: 'SELECTED' }], pre_mortem: [], adr: { decision: 'A', why_chosen: 'w' } }],
        pre_hg1_challenge: [PASS], pre_hg1_critic: [APPROVE], ...replies,
      }[mode];
      const reply = next(list, used[mode] ?? 0);
      used[mode] = (used[mode] ?? 0) + 1;
      if (reply instanceof Error) throw reply;
      return ['pre_hg1_challenge', 'pre_hg1_critic'].includes(mode) ? { model: 'echoed/by-llm', snapshot_sha256: SNAP, ...reply } : reply;
    },
  };
  const run = args => prismPreHg1Ralplan.run({ skip_interview: true, cache_dir: join(root, 'cache'), probe_models: false, ...args }, ctx);
  return { log, run, ctx, modes: () => log.agent.map(call => call.mode) };
}

// Offline calibration. Each sample has an independent evidence anchor, expected class and explanation.
// Only structured measurements and graph data are supplied to the role.
const samples = JSON.parse(readFileSync(new URL('./kickoff-cases.json', import.meta.url), 'utf8'));
test('ten synthetic kickoff cases traverse role, guard, task, evidence and mock response', async () => {
  const { prismGuardHooks } = await import('../hooks/prismGuardHooks.ts');
  for (const { id, evidence, anchor, expected, rationale, mock } of samples) {
    forgetBaseline();
    const blocked = ['P0', 'HOLD'].includes(expected);
    const item = { id, scope: 'W_a', summary: rationale };
    const response = { ...APPROVE, rationale, verdict: mock.verdict,
      p0_loopholes: mock.verdict === 'REJECT' ? [item] : [], hg2_closure_items: mock.hg2
        ? [{ id, node: 'W_a', check: id, summary: rationale, rationale }] : [] };
    const h = host({ evidence: [evidence], replies: { pre_hg1_critic: [response] } });
    const { report } = await h.run({ max_iterations: 1 });
    for (const { mode, role, prompt } of h.log.agent) {
      const md = readFileSync(new URL('../roles/' + role + '.md', import.meta.url), 'utf8');
      assert.match(md, /^overrideSystemPrompt: true$/m);
      const cfg = { skills: [], extensions: [], systemPromptAppend: '' };
      prismGuardHooks.agentPreparationHooks.prismGuard.prepare(cfg, { options: { role, prismMode: mode },
        projectTrusted: true, defaults: { modelAliases: { [role]: 'test/model' } } });
      const instructions = md.split('---')[2] + cfg.systemPromptAppend + '\n' + prompt.split('\n').slice(0, -1).join('\n');
      assert.doesNotMatch(instructions, /SearchCharter|three concrete|VETO with all five|falsification_scenarios/);
      if (mode === 'pre_hg1_critic') {
        assert.match(instructions, /Empty findings/);
        const data = JSON.parse(prompt.split('\n').at(-1));
        assert.equal(anchor.path.split('.').reduce((v, k) => v?.[k], data), anchor.value, id);
        assert.ok(!prompt.includes(rationale), id);
        if (id === 'budget') assert.equal(data.measured.axis_reserves[0].total_cap, 100);
        if (id === 'pex_negative') assert.ok(data.checks.atomic_gates.W_analog.required_checks.includes('pex'));
      }
    }
    if (process.env.PRISM_SYNTHETIC_KICKOFF_SNAPSHOT) {
      const call = h.log.shell.find(x => x.cmd.includes('schema --validate') && x.env.PRISM_SCHEMA_NAME === 'critic_review');
      const data = h.log.agent.find(x => x.mode === 'pre_hg1_critic').data;
      const record = { id, kickoff_comparison: data.kickoff_comparison, measured: data.measured, answer: JSON.parse(call.payloadText) };
      console.log('PRISM-SYNTHETIC', Buffer.from(JSON.stringify(record)).toString('base64'));
    }
    assert.equal(report.critic_verdict, blocked ? 'REJECT' : 'APPROVE', id);
    assert.equal(response.hg2_closure_items.length, Number(expected === 'HG2'), id);
    assert.equal(report.freeze_allowed, true, id);
  }
});


test('auto repair checks all blockers including #17, before probes and after a patch', async () => {
  const fixes = Array.from({ length: 16 }, (_, i) => ({ code: 'REPAIR_' + i, owner: 'ai' }));
  for (const code of ['BUDGET_ALLOCATION_OVER', 'RESERVE_BELOW_THRESHOLD', 'FEASIBILITY_INFEASIBLE']) {
    const blocked = { status: 'MECHANICAL_BLOCKED', blocked_reasons: [...fixes, { code, owner: 'human' }] };
    const direct = host({ evidence: [blocked] });
    const r = await direct.run({ findings: FINDINGS, probe_models: true });
    assert.equal(r.report.status, 'MECHANICAL_BLOCKED');
    assert.equal(r.report.blocked_reasons[16].code, code);
    assert.deepEqual(direct.modes(), []);
    const repair = host({ evidence: [{}, blocked], replies: { pre_hg1_repair: [fix(10, 12)] } });
    const next = await repair.run({ findings: [...FINDINGS, { ...FINDINGS[0], id: 'F2' }] });
    assert.equal(next.report.short_circuited_at, 'repair_budget');
    assert.equal(next.report.blocked_reasons[16].code, code);
    assert.ok(next.archive['RalplanEvidence.json']);
    assert.deepEqual(repair.modes(), ['pre_hg1_repair']);
    writeFileSync('verify/run_work.py', 'LIMIT_MIN = 10\n');
    forgetBaseline();
  }
  await assert.rejects(host().run({ cache_dir: null, findings: FINDINGS }), /cache_dir or resume_dir/);
  await assert.rejects(host().run({ auto_repair_steps: true, allow_relaxation: true }), /exact file/);
  await assert.rejects(host().run({ findings: FINDINGS, approved_relaxations: [{ file: 'a', target: 'b' }] }), /exact file/);
});

test('86 full permissions bind long values, including the last item. Missing records fail closed', async () => {
  const changes = Array.from({ length: 86 }, (_, i) => ({ ...RELAXED, target: 'limit-' + i,
    before: 'x'.repeat(350) + 'a', after: 'x'.repeat(350) + 'b' }));
  const path = join(root, 'permissions.json');
  const args = { base_revision: 'a'.repeat(40), auto_repair_steps: true, approved_relaxations_path: path };
  writeFileSync(path, JSON.stringify([...changes.slice(0, -1), { ...changes.at(-1), after: 'x'.repeat(350) + 'c' }]));
  const bad = await host({ diff: { relaxations: changes } }).run(args);
  assert.equal(bad.report.status, 'RELAXATION_APPROVAL_REQUIRED');
  assert.equal(bad.report.unapproved_relaxations[0].target, 'limit-85');
  writeFileSync(path, JSON.stringify(changes));
  const good = host({ diff: { relaxations: changes } });
  assert.equal((await good.run(args)).report.freeze_allowed, true);
  assert.ok(good.log.agent.every(call => !call.prompt.includes('x'.repeat(350))));
  const missing = host({ diff: { relaxations: changes } });
  const shell = missing.ctx.shell;
  missing.ctx.shell = async (cmd, opts) => {
    const reply = await shell(cmd, opts);
    if (cmd.includes('pre-hg1-diff')) {
      const doc = JSON.parse(reply.stdout);
      doc.relaxations.pop();
      writeFileSync(opts.env.PRISM_DIFF_FULL, JSON.stringify(doc));
    }
    return reply;
  };
  assert.equal((await missing.run(args)).report.status, 'DIFF_CHECK_FAILED');
});

test('same issue has one reconsideration, survives explicit handoff, and never grants approval', async () => {
  const reject = { ...APPROVE, verdict: 'REJECT', rationale: 'required negative missing at W_a'.padEnd(1024, '長'),
    p0_loopholes: [{ id: 'C7', scope: 'W_a', evidence_ref: 'measured.negative_coverage[0]', summary: 'oracle_controls.results.W_a lacks a negative check'.padEnd(1024, '長') }] };
  const plan = { options: [], pre_mortem: [], adr: { decision: 'A', why_chosen: 'C7 rebuttal: inspect bad_failed_checks' } };
  const first = host({ replies: { pre_hg1_critic: [reject], pre_hg1_plan: [plan] } });
  const held = await first.run({ max_iterations: 5 });
  assert.equal(held.report.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(first.modes().filter(x => x === 'pre_hg1_critic').length, 2);
  assert.equal(held.report.review_handoff.issues[0].state, 'human_decision');
  assert.equal(held.report.review_handoff.issues[0].rebuttal.explanation, 'Response 0');
  const saved = JSON.parse(readFileSync(join(root, 'cache', 'review_handoff.json'), 'utf8'));
  assert.equal(saved.issues[0].summary, reject.p0_loopholes[0].summary);
  assert.equal(saved.reason, reject.rationale);
  const path = join(root, 'prior.json');
  writeFileSync(path, JSON.stringify({ ...saved, snapshot_sha256: 'a'.repeat(64) }));
  const controls = { checks: { 'drc.width': { bad: 'Fail' } } };
  const second = host({ evidence: [{ oracle_controls: controls }], replies: { pre_hg1_critic: [{ ...APPROVE, rationale: 'Previously 証拠不足, now resolved', prior_issue_reviews: [{ issue_id: 'C7', disposition: 'resolved',
    evidence_ref: '/measured/oracle_controls/checks/drc.width/bad', reason: 'The current measurement addresses the concern.' }] }] } });
  const resumed = await second.run({ prior_review_path: path });
  assert.equal(second.log.agent[0].data.prior_objections.stale, true);
  assert.deepEqual(second.modes(), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  const sent = JSON.parse(second.log.shell.find(c => c.cmd.includes('ralplan-check')).payloadText);
  assert.equal(sent.prior_issues[0].summary, reject.p0_loopholes[0].summary);
  assert.equal(sent.prior_issues[0].evidence_ref, reject.p0_loopholes[0].evidence_ref);
  assert.deepEqual(sent.iterations[0].measured.oracle_controls, controls);
  assert.equal(resumed.report.freeze_allowed, true);
  assert.ok(second.log.shell.some(c => c.cmd.includes('--review-context') && c.env.PRISM_SCHEMA_NAME === 'critic_review'));
  assert.equal(JSON.parse(readFileSync(join(root, 'cache', 'review_handoff.json'), 'utf8')).issues[0].state, 'resolved_by_evidence');
  const history = Array.from({ length: 24 }, (_, index) => ({ ...saved.issues[0], id: 'old-' + index, state: 'resolved_by_evidence' }));
  writeFileSync(path, JSON.stringify({ ...saved, issues: [...history, ...saved.issues] }));
  const ambiguous = host({ replies: { pre_hg1_critic: [{ ...APPROVE, rationale: 'C7 unresolved. More evidence needed.' }] } });
  assert.equal((await ambiguous.run({ prior_review_path: path })).report.review_handoff.human_decision_required, true);
  const critic = ambiguous.log.agent.find(call => call.mode === 'pre_hg1_critic');
  assert.deepEqual(critic.data.open_p0_ids, ['C7']);
  assert.equal(critic.data.prior_objections.background.length, 24);
  const unrelated = host();
  const unconfigured = await unrelated.run({ cache_dir: null });
  const file = unconfigured.archive.review_handoff_path;
  assert.equal(JSON.parse(readFileSync(file, 'utf8')).schema, 'prism.review-handoff/v1');
  assert.equal(unrelated.log.agent[0].data.prior_objections, null);
  await assert.rejects(host({ epoch: 2 }).run({ prior_review_path: path }), /project\/Epoch mismatch/);
  for (const bad of [{ commit: [saved.commit] }, { snapshot_sha256: [saved.snapshot_sha256] },
    { issues: [{ ...saved.issues[0], severity: ['P0'] }] }]) {
    writeFileSync(path, JSON.stringify({ ...saved, ...bad }));
    await assert.rejects(host().run({ prior_review_path: path }), /project\/Epoch mismatch/);
  }
  writeFileSync(path, JSON.stringify({ ...saved, project: 'unrelated' }));
  await assert.rejects(host().run({ prior_review_path: path }), /project\/Epoch mismatch/);
});

test('BLE-sized evidence retains controls and distinguishes measured and declared guarantees', async () => {
  const { reviewContext } = await import('../functions/preHg1Review.ts');
  const work = { bad: 'Fail', bad_failed_checks: ['DRC'], checks: { PEX: { bad: 'Fail', failed_checks: ['PEX-C1'] } } };
  const run = { interview: { ready_for_ralplan: true }, chipContext: { intent: { purpose: 'synth' }, governance: {
    'governance/plan.json': { subagent_tasks: { W_a: { write_scope: ['text.v'] } }, atomic_gates: { W_a: { required_checks: ['DRC', 'PEX'] } } },
    'governance/contract.json': { epoch: 1 } } },
    compiledGraph: { works: { W_a: { bind_upstream_works: ['W_b'] } } },
    evidence: { kickoff_comparison: { upstream: [{ work: 'W_a', declared_dependencies: ['W_b'], receipt_inputs: ['W_b.@design'] }] },
      walking_skeleton_evidence: { write_scope_tamper_rejected: true }, oracle_controls: { results: { W_a: work } } },
    lastConditionDiff: { relaxation_count: 86, relaxations: Array.from({ length: 86 }, (_, id) => ({ ...RELAXED, id, detail: 'Limit change ' + id })) },
    opts: { approvedRelaxations: [] } };
  const data = reviewContext(run, 'critic');
  assert.equal(data['01_negative_controls'][1].failed_checks[0], 'PEX-C1');
  assert.equal(data['01_negative_controls'][0].bad_failed_checks[0], 'DRC');
  assert.equal(data['00_kickoff'].observed.write_scope_tamper_rejected, true);
  assert.deepEqual(data.kickoff_comparison.upstream[0].declared_dependencies, ['W_b']);
  assert.deepEqual(data.checks.atomic_gates.W_a.required_checks, ['DRC', 'PEX']);
  assert.equal(data.condition_diff.relaxation_count, 86);
  assert.equal(data.condition_diff.changes.length, 86);
  assert.equal(data.condition_diff.omitted_relaxations, 0);
});

/** Forget the owner baseline between two runs of one test. */
function forgetBaseline() {
  rmSync(join(root, 'cache'), { recursive: true, force: true });
  mkdirSync(join(root, 'cache'));
}

const evidenceCalls = log => log.shell.filter(call => call.cmd.includes('ralplan-evidence'));
const progress = () => {
  const chips = join(root, 'state/chips');
  return JSON.parse(readFileSync(join(chips, readdirSync(chips)[0], 'progress.json'), 'utf8'));
};
const FINDINGS = [{ id: 'F1', summary: 'Tighten the limit', file: 'verify/run_work.py' }];
const TERMINAL_KEYS = ['freeze_allowed', 'short_circuited_at', 'can_promote', 'can_approve_from_file'];

test('the facade keeps the registered workflow contract', () => {
  assert.equal(typeof prismPreHg1Ralplan.run, 'function');
  const { description, input: current, output } = prismPreHg1Ralplan;
  const input = structuredClone(current);
  for (const key of ['prior_review_path', 'prior_guards_path']) {
    assert.deepEqual(input.properties[key], { type: 'string', minLength: 1, maxLength: 512 });
    delete input.properties[key];
  }
  assert.equal(
    createHash('sha256').update(JSON.stringify({ description, input, output })).digest('hex'),
    '92b54f7f4d19c492f9e171022bce7a03b350af920aa593e54f22a272f39c6895',
    'description, input and output must match the workflow contract',
  );
});

test('the parts depend on the facade by type only and stay small', () => {
  const imports = name => [...source(name).matchAll(/^import (type )?[^;]*? from '\.\/(\w+\.ts)';/gm)]
    .filter(match => !match[1]).map(match => match[2]);
  assert.ok(imports('prismPreHg1.ts').includes('preHg1Consensus.ts') && imports('prismPreHg1.ts').includes('preHg1Repair.ts'));
  assert.ok(imports('preHg1Consensus.ts').includes('preHg1Repair.ts'));
  assert.ok(!imports('preHg1Consensus.ts').includes('prismPreHg1.ts'));
  assert.ok(!imports('preHg1Repair.ts').some(name => ['prismPreHg1.ts', 'preHg1Consensus.ts'].includes(name)));
  for (const name of PARTS) assert.ok(source(name).trimEnd().split('\n').length <= 700, `${name} must stay within 700 lines`);
});

test('no part asks a human for approval or names a PDK', () => {
  const recipes = new URL('../../../toolchains/recipes/pdk/', import.meta.url);
  const tokens = new Set(['sky130', 'sg13g2', 'sg13cmos5l', 'gf180mcu', 'ihp-', 'ihp_']);
  for (const file of readdirSync(recipes).filter(name => name.endsWith('.json'))) {
    const recipe = JSON.parse(readFileSync(new URL(file, recipes), 'utf8'));
    for (const id of [recipe.id, ...(recipe.supported_ids ?? [])]) if (id) tokens.add(String(id).toLowerCase());
  }
  for (const name of PARTS) {
    assert.ok(!source(name).includes('checkpoint('), name);
    for (const token of tokens) assert.ok(!source(name).toLowerCase().includes(token), `${name}: ${token}`);
  }
});

test('consensus records the committed reviewer model and never lets the report approve anything', async () => {
  const { log, run, modes } = host();
  const { report } = await run({});
  assert.deepEqual(modes(), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  assert.ok(TERMINAL_KEYS.every(key => Object.hasOwn(report, key)));
  assert.equal(report.selected_iteration, 1);
  assert.deepEqual(report.review_dissent, []);
  assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
  assert.deepEqual([report.freeze_allowed, report.can_promote, report.can_approve_from_file], [true, false, false]);
  const submitted = JSON.parse(log.shell.find(call => call.cmd.includes('ralplan-check')).payloadText);
  // Attribution comes from committed prism.json, not from the model name the LLM echoed.
  assert.equal(submitted.iterations[0].challenger_review.model, ARCHITECT);
  assert.equal(submitted.iterations[0].critic_review.model, REVIEWER);
});

test('a review of another snapshot is retried and never accepted', async () => {
  const stale = { ...APPROVE, snapshot_sha256: 'c'.repeat(64) };
  const recovered = host({ replies: { pre_hg1_critic: [stale, APPROVE] } });
  assert.equal((await recovered.run({})).report.status, 'READY_FOR_HG1_DOSSIER');
  const critics = recovered.log.agent.filter(call => call.mode === 'pre_hg1_critic');
  assert.equal(critics.length, 2);
  assert.match(critics[1].prompt, /snapshot_mismatch/);
  assert.ok(critics.every(call => call.role === 'prism-reviewer'));

  const stuck = host({ replies: { pre_hg1_critic: [stale] } });
  await assert.rejects(stuck.run({}), /snapshot_mismatch/);
  const { pre_hg1_pipeline: pipeline, blocked_reasons: blocked } = progress();
  assert.ok(!pipeline.active_role && pipeline.stages.every(stage => stage.status !== 'running'));
  assert.equal(blocked[0].code, 'PRE_HG1_RUNTIME_ERROR');
});

test('a challenger revision reaches both the critic and one partial planner update', async () => {
  const revise = { ...PASS, verdict: 'REVISE', concerns: ['unbound corner'] };
  const { log, run, modes } = host({ replies: { pre_hg1_challenge: [revise, PASS] } });
  const { report } = await run({ max_iterations: 2 });
  assert.equal(report.iterations_used, 2);
  assert.deepEqual(modes(), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic', 'pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  const plans = log.agent.filter(call => call.mode === 'pre_hg1_plan');
  assert.equal(plans[0].data.prior_feedback, null);
  assert.equal(plans[1].data.issues[0].summary, 'unbound corner');

  const last = host({ replies: { pre_hg1_challenge: [{ ...revise, requires_repo_edit: true }] } });
  const stopped = (await last.run({ max_iterations: 1 })).report;
  assert.equal(stopped.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(stopped.reconsideration, 'not_run');
});

test('Core alone classifies macro guards, including the Epoch hold for empty sets', async () => {
  // K-61: Epoch 1 has no prior-epoch macro guards, so APPROVE + p0_loopholes=[] proceeds to ralplan-check.
  const ep1 = host({ epoch: 1, replies: { pre_hg1_critic: [{ ...APPROVE, macro_guards_verified: false }] } });
  const r1 = (await ep1.run({ max_iterations: 1 })).report;
  assert.deepEqual([r1.status, r1.freeze_allowed], ['READY_FOR_HG1_DOSSIER', true]);
  assert.ok(ep1.log.shell.some(call => call.cmd.includes('ralplan-check')));

  forgetBaseline();
  const ep2 = host({ epoch: 2, replies: { pre_hg1_critic: [{ ...APPROVE, macro_guards_verified: false }] } });
  const shell = ep2.ctx.shell;
  ep2.ctx.shell = (cmd, opts) => cmd.includes('ralplan-check') && !opts.env.PRISM_PRIOR_GUARDS
    ? { exitCode: 1, stdout: JSON.stringify({ freeze_allowed: false, pending_checks: [{ code: 'PND-MACRO-SOURCE' }] }) }
    : shell(cmd, opts);
  const r2 = (await ep2.run({ max_iterations: 2 })).report;
  assert.deepEqual([r2.status, r2.freeze_allowed], ['RALPLAN_CHECK_BLOCKED', false]);
  assert.equal(r2.pending_checks[0].code, 'PND-MACRO-SOURCE');
  const path = join(root, 'guards.json');
  writeFileSync(path, JSON.stringify({ promoted_assertions: [], proven_infeasibilities: [] }));
  const check = ep2.ctx.shell;
  let bound;
  ep2.ctx.shell = (cmd, opts) => {
    if (cmd.includes('--prior-guards')) {
      assert.notEqual(opts.env.PRISM_PRIOR_GUARDS, path);
      writeFileSync(path, '{}');
      bound = JSON.parse(readFileSync(opts.env.PRISM_PRIOR_GUARDS, 'utf8'));
      return { exitCode: 1, stdout: JSON.stringify({ freeze_allowed: false, pending_checks: [{ code: 'PND-MACRO-EPOCH' }] }) };
    }
    return check(cmd, opts);
  };
  const ok = await ep2.run({ prior_guards_path: path });
  assert.equal(ok.report.freeze_allowed, false);
  assert.equal(ok.report.pending_checks[0].code, 'PND-MACRO-EPOCH');
  assert.deepEqual(bound, { promoted_assertions: [], proven_infeasibilities: [] });
  const unavailable = await ep2.run({ prior_guards_path: path + '.missing' });
  assert.equal(unavailable.report.pending_checks[0].code, 'PND-MACRO-SOURCE');
});

test('a mechanical L1 repair receives the committed verifier and the external interview with its preview', async () => {
  const path = join(root, 'intent.json');
  const intent = { project: 'Split Chip', epoch: 1, specifications: [{ id: 'SPEC-1' }] };
  writeFileSync(path, JSON.stringify(intent));
  const preview = { hard_specs: 1, bound_hard_specs: 0, unbound_hard_spec_ids: ['SPEC-1'], target_specs: 0, bound_target_specs: 0 };
  const blocked = { status: 'MECHANICAL_BLOCKED', spec_coverage: preview,
    blocked_reasons: [{ code: 'L1_FAILED', target: 'verify/run_l1.py', owner: 'ai', actual: 'stub', next_action: 'connect' }] };
  const { log, run } = host({ evidence: [blocked, {}], replies: { pre_hg1_repair: [fix(10, 12)] } });
  await run({ skip_interview: false, intent_path: path, auto_repair_steps: true });
  const call = evidenceCalls(log)[0];
  assert.match(call.cmd, /--intent "\$PRISM_INTENT_PATH"/);
  assert.equal(call.env.PRISM_INTENT_PATH, path);
  const repair = log.agent.find(item => item.mode === 'pre_hg1_repair').data;
  assert.deepEqual(repair.intent, intent);
  assert.deepEqual(repair.evidence_summary.spec_coverage, preview);
  assert.equal(repair.relevant_files['verify/run_l1.py'], 'L1_STUB = True');
});


test('a scoped repair commits once, then everything is re-measured without cache before the critic', async () => {
  const { log, run, modes } = host({ replies: { pre_hg1_repair: [fix(10, 12)] } });
  const { report } = await run({ findings: FINDINGS, fast_check_steps: true });
  assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(log.commits, 1);
  assert.equal(readFileSync('verify/run_work.py', 'utf8'), 'LIMIT_MIN = 12\n');
  assert.deepEqual(modes(), ['pre_hg1_repair', 'pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  const calls = evidenceCalls(log);
  assert.equal(calls.length, 3);
  assert.ok(calls.at(-1).cmd.includes('--no-cache') && !calls[1].cmd.includes('--no-cache'));

  forgetBaseline();
  const final = { status: 'MECHANICAL_BLOCKED', unverified_works: ['W_core'],
    cpu_observations: { cpu_ms: null, status: 'unknown' },
    blocked_reasons: [{ code: 'BUDGET_ALLOCATION_OVER', actual: '187 / 91', owner: 'human' }] };
  const failing = host({ replies: { pre_hg1_repair: [fix(12, 13)] }, evidence: [{}, {}, final] });
  const stopped = (await failing.run({ findings: FINDINGS, fast_check_steps: true })).report;
  assert.deepEqual([stopped.status, stopped.short_circuited_at], ['MECHANICAL_BLOCKED', 'pre_consensus_full_check']);
  assert.ok(!failing.modes().includes('pre_hg1_critic'));
  assert.deepEqual(stopped.unverified_works, ['W_core']);
  assert.deepEqual(stopped.cpu_observations, final.cpu_observations);
  assert.equal(stopped.blocked_reasons[0].code, 'BUDGET_ALLOCATION_OVER');
});

test('an unapproved relaxation or an unreadable diff quarantines the step commit and restores HEAD', async () => {
  const detail = [
    'timeout_handoffs', 'reverted_to', 'quarantined_ref', 'condition_diff', 'unapproved_relaxations',
    'handoff', 'blocked_reasons', 'summary_text', ...TERMINAL_KEYS,
  ];
  const diff = { relaxation_detected: true, relaxations: [RELAXED] };
  const relaxed = host({ replies: { pre_hg1_repair: [fix(10, 1)] }, diff });
  const { report } = await relaxed.run({ findings: FINDINGS });
  assert.deepEqual([report.status, report.short_circuited_at], ['RELAXATION_APPROVAL_REQUIRED', 'condition_diff_guard']);
  assert.equal(relaxed.log.head, HEAD);
  assert.equal(report.reverted_to, HEAD);
  assert.ok(report.quarantined_ref);
  assert.deepEqual(Object.keys(report).slice(-detail.length), detail);
  assert.deepEqual(report.unapproved_relaxations.map(item => item.target), ['LIMIT_MIN']);

  forgetBaseline();
  writeFileSync('verify/run_work.py', 'LIMIT_MIN = 10\n');
  const broken = host({ replies: { pre_hg1_repair: [fix(10, 1)] }, diff: 'error' });
  const failed = (await broken.run({ findings: FINDINGS })).report;
  assert.deepEqual([failed.status, failed.short_circuited_at, broken.log.head], ['DIFF_CHECK_FAILED', 'condition_diff_error', HEAD]);

  forgetBaseline();
  writeFileSync('verify/run_work.py', 'LIMIT_MIN = 10\n');
  const approved = host({ replies: { pre_hg1_repair: [fix(10, 1)] }, diff });
  const { file, target, before, after: to } = RELAXED;
  const accepted = (await approved.run({ findings: FINDINGS, approved_relaxations: [{ file, target, before, after: to }] })).report;
  assert.equal(accepted.status, 'READY_FOR_HG1_DOSSIER');
});

test('two timeouts on one finding escalate with a handoff, and repeated work on it stalls', async () => {
  const slow = host({ replies: { pre_hg1_repair: [new Error('Request timeout exceeded')] } });
  const { report } = await slow.run({ findings: FINDINGS });
  assert.deepEqual([report.status, report.stalled_finding, report.timeout_handoffs], ['STEP_TIMEOUT_ESCALATION', 'F1', 2]);
  assert.deepEqual([report.handoff.timed_out, report.handoff.completed, report.iterations_used], [true, false, 2]);
  assert.equal(slow.log.commits, 0);

  forgetBaseline();
  const stalled = host({ replies: { pre_hg1_repair: [fix(10, 11, false), fix(11, 12, false)] } });
  const stop = (await stalled.run({ findings: FINDINGS, stall_steps: 1 })).report;
  assert.deepEqual([stop.status, stop.short_circuited_at, stop.stalled_finding], ['STALLED_ON_FINDING', 'stall_steps', 'F1']);
  assert.equal(stalled.log.commits, 1);
});

test('the repair schema falls back to a strict built-in one when the pinned CLI has none', async () => {
  const { pre_hg1_repo_patch: _, ...schemas } = SCHEMAS;
  const unknown = { ...fix(10, 12), extra: true };
  const { log, run } = host({ replies: { pre_hg1_repair: [unknown, fix(10, 12)] }, schemas });
  assert.equal((await run({ findings: FINDINGS })).report.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(log.agent.filter(call => call.mode === 'pre_hg1_repair').length, 2);
  assert.equal(log.commits, 1);
});

test('the owner baseline guard runs on its own and compares before any inference', async () => {
  const { guardOwnerBaseline } = await import('../functions/preHg1Repair.ts');
  const { log, ctx } = host({ diff: { relaxation_detected: true, relaxations: [RELAXED] } });
  const opts = { cacheDir: join(root, 'cache'), baseRevision: null, approvedRelaxations: [], allowRelaxation: false, initialFindings: [] };
  const start = commitSha => Object.assign(new facade.PreHg1Run(ctx, opts), { commitSha });
  assert.equal(await guardOwnerBaseline(start(HEAD)), null, 'the first clean commit becomes the baseline');
  const { report } = await guardOwnerBaseline(start('f'.repeat(40)));
  assert.deepEqual([report.status, report.base_revision_used], ['RELAXATION_APPROVAL_REQUIRED', HEAD]);
  assert.equal(log.agent.length, 0);
});

test('C-4 (K-18): ralplan-check passes >200 KiB payloads via temp file instead of env vars', async () => {
  const { runRalplanCheck } = await import('../functions/preHg1Cli.ts');
  const huge = { schema: 'prism.ralplan/v2', blob: 'x'.repeat(220_000) };
  let capturedEnv = null;
  let capturedBytes = 0;
  const ctx = {
    async shell(cmd, opts) {
      capturedEnv = opts?.env ?? {};
      assert.ok(!('PRISM_RALPLAN_PAYLOAD' in capturedEnv), 'must not put large payload in env var');
      assert.ok(typeof capturedEnv.PRISM_RALPLAN_FILE === 'string' && capturedEnv.PRISM_RALPLAN_FILE.length > 0);
      assert.match(cmd, /< "\$PRISM_RALPLAN_FILE"/);
      capturedBytes = Buffer.byteLength(readFileSync(capturedEnv.PRISM_RALPLAN_FILE, 'utf8'), 'utf8');
      return { exitCode: 0, stdout: JSON.stringify({ freeze_allowed: true, hard_blockers: [] }), stderr: '' };
    },
  };
  const out = await runRalplanCheck(ctx, null, huge, null);
  assert.equal(out.freeze_allowed, true);
  assert.ok(capturedBytes > 200_000);
});

test('E-1 (K-38): worker timeout propagates step_sec + 60s and throws TimeoutError (not INTERNAL_ERROR)', async () => {
  const { getLastLaunchTimeoutMs, nextChild } = await import('./worker-fixture.mjs');
  const { work } = await import('../functions/worker.ts');
  const { clampWorkerTimeoutMs } = await import('../functions/docker.ts');
  assert.equal(clampWorkerTimeoutMs(1_260_000), 1_260_000);
  assert.equal(clampWorkerTimeoutMs(9_999_999), 3_720_000);

  // 1. Propagate 1200s + 60s = 1260s cleanly to launch()
  const { run } = host();
  const { report } = await run({ step_sec: 1200 });
  assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
  assert.equal(getLastLaunchTimeoutMs(), 1_260_000);

  // 2. Exit 124 (isolation.mjs watchdog) converts to TimeoutError with limit details
  nextChild('process.exit(124)');
  const ctx = { run: { runId: 'e1-124', signal: new AbortController().signal } };
  await assert.rejects(
    work(ctx, { role: 'prism-architect', instruction: 'plan', data: {}, limit: 1 }, async () => ({}), undefined, { timeoutMs: 1_260_000 }),
    err => err instanceof Error && err.name === 'TimeoutError' && /isolation\.mjs watchdog limit 1260s/.test(err.message),
  );
});

test('E-3 (K-28, K-37) + RA1-07/08/RC1-13/14: checkpoint resume requires non-empty engine_sha, integrity, valid sections, and safe paths', async () => {
  const { loadValidCheckpoint, saveCheckpoint } = await import('../functions/preHg1Resume.ts');
  const resumeDir = join(root, 'resume-e3');
  const prevEngineSha = process.env.PRISM_ENGINE_SHA;
  process.env.PRISM_ENGINE_SHA = 'e'.repeat(40);
  try {
    const binding = {
      commit_sha: HEAD,
      engine_sha: 'e'.repeat(40),
      verify_tree_sha: '1'.repeat(40),
      intent_sha256: 'd'.repeat(64),
      min_reserve_permille: null,
      toolchain_sha256: createHash('sha256').update('null').digest('hex'),
    };
    // RA1-08: empty engine_sha MUST be refused
    assert.equal(loadValidCheckpoint(resumeDir, { ...binding, engine_sha: '' }), null, 'empty engine_sha must refuse resume');

    saveCheckpoint(resumeDir, binding, {
      evidence: { schema: 'prism.ralplan-evidence/v1', commit_sha: HEAD, status: 'EVIDENCE_READY', snapshot_sha256: SNAP, min_reserve_permille: 180 },
    });
    assert.ok(loadValidCheckpoint(resumeDir, binding)?.evidence);
    assert.equal(loadValidCheckpoint(resumeDir, { ...binding, verify_tree_sha: '2'.repeat(40) }), null, 'verify/ drift must invalidate resume');

    // A resumable workflow has saved the owner baseline before its first checkpoint.
    const { resolveOwnerBaseStateFile, writePersistedOwnerBase } = await import('../functions/preHg1Cli.ts');
    writePersistedOwnerBase(resolveOwnerBaseStateFile(join(root, 'cache')), HEAD, true);
    // Host with matching HEAD:verify -> skips initial ralplan-evidence (0 evidence calls!)
    const h1 = host();
    const origShell = h1.ctx.shell;
    h1.ctx.shell = async (cmd, opts) => cmd.includes('HEAD:verify') ? { exitCode: 0, stdout: `${'1'.repeat(40)}\n`, stderr: '' } : origShell(cmd, opts);
    const res1 = await h1.run({ resume_dir: resumeDir });
    assert.equal(res1.report.status, 'READY_FOR_HG1_DOSSIER');
    assert.equal(evidenceCalls(h1.log).length, 0, 'resumed run must skip initial ralplan-evidence');

    // Host with drifted HEAD:verify -> refuses checkpoint and runs ralplan-evidence
    const h2 = host();
    const origShell2 = h2.ctx.shell;
    h2.ctx.shell = async (cmd, opts) => cmd.includes('HEAD:verify') ? { exitCode: 0, stdout: `${'9'.repeat(40)}\n`, stderr: '' } : origShell2(cmd, opts);
    const res2 = await h2.run({ resume_dir: resumeDir });
    assert.equal(res2.report.status, 'READY_FOR_HG1_DOSSIER');
    assert.equal(evidenceCalls(h2.log).length, 1, 'drifted verify/ must re-run ralplan-evidence');

    // RA1-07: Tampered checkpoint JSON without recomputing integrity_sha256 MUST be rejected
    const cpPath = join(resumeDir, 'checkpoint.json');
    const tampered = JSON.parse(readFileSync(cpPath, 'utf8'));
    tampered.evidence.status = 'FORGED';
    writeFileSync(cpPath, JSON.stringify(tampered), 'utf8');
    assert.equal(loadValidCheckpoint(resumeDir, binding), null, 'tampered checkpoint must fail integrity check');

    // RC1-13 / RA2-03: Unknown or duplicate section ID in completed_sections MUST be rejected
    saveCheckpoint(resumeDir, binding, { completed_sections: ['section_99_bogus'] });
    assert.equal(loadValidCheckpoint(resumeDir, binding), null, 'unknown section ID must be rejected');
    saveCheckpoint(resumeDir, binding, { completed_sections: ['section_1_architecture', 'section_1_architecture'] });
    assert.equal(loadValidCheckpoint(resumeDir, binding), null, 'duplicate section ID must be rejected');

    // RC1-14: Path traversal in resume_dir / cache_dir / approved_relaxations_path MUST throw
    await assert.rejects(() => host().run({ resume_dir: '../escape' }), /parent-directory traversal/);
    await assert.rejects(() => host().run({ cache_dir: '../escape' }), /parent-directory traversal/);
    await assert.rejects(() => host().run({ approved_relaxations_path: '../escape.json' }), /parent-directory traversal/);
  } finally {
    if (prevEngineSha === undefined) delete process.env.PRISM_ENGINE_SHA;
    else process.env.PRISM_ENGINE_SHA = prevEngineSha;
  }
});

test('E-2 (K-17, K-37): sectional planner saves completed section on timeout and finishes remaining sections on next iteration', async () => {
  const timeoutErr = Object.assign(new Error('timeout'), { name: 'TimeoutError' });
  const sec1 = { options: [{ option_id: 'A', status: 'SELECTED' }], adr: { decision: 'A', why_chosen: 'w' } };
  const sec2 = {};
  const sec3 = { pre_mortem: [] };
  const { log, run } = host({
    replies: { pre_hg1_plan: [sec1, timeoutErr, sec2, sec3] },
  });
  const { report } = await run({ sectional_planner: true, max_iterations: 3 });
  assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
  const planCalls = log.agent.filter(c => c.mode === 'pre_hg1_plan');
  // 4 calls: sec1 (ok), sec2 (timeout), sec2 (ok, with sec1 in completed_sections!), sec3 (ok)
  assert.equal(planCalls.length, 4);
  assert.deepEqual(planCalls[2].data.completed_sections, ['section_1_architecture']);
  assert.deepEqual(planCalls[2].data.partial_blueprint.adr, { decision: 'A', why_chosen: 'w' });
});

test('K-48 / RC3-03 / RC3-01: base_revision with full spot-checked cache skips redundant rerun, omits retired CPU ledger, repair still forces full rerun', async () => {
  const spotEvidence = {
    walking_skeleton_evidence: { cache_hits: ['W_a'] },
    oracle_controls: { present: true, passed: true, spot_checked_work: 'W_b' },
  };
  // 1. Unchanged commit with base_revision (sets lastConditionDiff) + spot-checked full cache -> 1 evidence call only!
  const cached = host({ evidence: [spotEvidence] });
  const r1 = await cached.run({ base_revision: 'a'.repeat(40) });
  assert.equal(r1.report.status, 'READY_FOR_HG1_DOSSIER');
  const evCalls1 = evidenceCalls(cached.log);
  assert.equal(evCalls1.length, 1, 'spot-checked unchanged commit must not trigger redundant full uncached rerun');
  assert.doesNotMatch(evCalls1[0].cmd, /--pre-hg1-budget-ledger/);
  assert.equal(evCalls1[0].env.PRISM_PRE_HG1_BUDGET_LEDGER, undefined);

  // 2. When a repair step actually commits, repairedInRun=true forces full uncached recheck before Critic!
  forgetBaseline();
  const repaired = host({ replies: { pre_hg1_repair: [fix(10, 12)] }, evidence: [spotEvidence, spotEvidence, {}] });
  const r2 = await repaired.run({ findings: FINDINGS, fast_check_steps: false });
  assert.equal(r2.report.status, 'READY_FOR_HG1_DOSSIER');
  const evCalls2 = evidenceCalls(repaired.log);
  assert.equal(evCalls2.length, 3, 'repaired run must still run full uncached verification before Critic');
  assert.ok(evCalls2.at(-1).cmd.includes('--no-cache'));

  forgetBaseline();
  const blocked = { status: 'MECHANICAL_BLOCKED', unverified_works: ['W_a'],
    blocked_reasons: [{ code: 'RESERVE_BELOW_THRESHOLD', owner: 'human', actual: '10% < 15%' }] };
  const stopped = host({ replies: { pre_hg1_repair: [fix(12, 14)] }, evidence: [spotEvidence, spotEvidence, blocked] });
  const result = await stopped.run({ findings: FINDINGS, fast_check_steps: false });
  assert.equal(result.report.short_circuited_at, 'pre_consensus_full_check');
  assert.equal(result.report.blocked_reasons[0].code, 'RESERVE_BELOW_THRESHOLD');
  assert.deepEqual(result.report.unverified_works, ['W_a']);
  assert.deepEqual(stopped.modes(), ['pre_hg1_repair']);
  assert.ok(result.archive['RalplanEvidence.json']);
});

test('RB3-02 / K-47 / RC3-02: audit_oracles pre-validates verify/ before Planner, attaches audit on iter 1, and handles large text + binary GDS', async () => {
  const { readCommittedVerifySources } = await import('../functions/preHg1Cli.ts');
  const bigText = '# oracle\n' + 'x'.repeat(165 * 1024);
  const nulBlob = 'abc\0def';
  const verifyCtx = {
    async shell(cmd, opts) {
      if (cmd.includes('git ls-tree')) {
        return { exitCode: 0, stdout: 'verify/big_oracle.py\nverify/ref.gds\nverify/raw.dat\n', stderr: '' };
      }
      if (cmd.includes('git rev-parse')) {
        return { exitCode: 0, stdout: '9'.repeat(40) + '\n', stderr: '' };
      }
      if (cmd.includes('git show')) {
        const f = opts.env.PRISM_HEAD_FILE;
        if (f === 'verify/big_oracle.py') return { exitCode: 0, stdout: bigText, stderr: '' };
        if (f === 'verify/raw.dat') return { exitCode: 0, stdout: nulBlob, stderr: '' };
      }
      return { exitCode: 1, stdout: '', stderr: 'unexpected' };
    },
  };
  const readRes = await readCommittedVerifySources(verifyCtx);
  assert.deepEqual(readRes.truncated_files, []);
  assert.equal(typeof readRes.sources['verify/big_oracle.py'], 'string');
  assert.equal(readRes.sources['verify/ref.gds'].kind, 'binary');
  assert.equal(readRes.sources['verify/ref.gds'].git_blob_oid, '9'.repeat(40));
  assert.equal(readRes.sources['verify/raw.dat'].kind, 'binary');
  assert.ok(typeof readRes.sources['verify/raw.dat'].sha256 === 'string');

  // PR 1: Priority verifier paths are packed before large alphabetically-earlier auxiliary files.
  const prioBig = '# pad\n' + 'z'.repeat(450 * 1024);
  const prioCtx = {
    async shell(cmd, opts) {
      if (cmd.includes('git ls-tree')) {
        return { exitCode: 0, stdout: 'verify/aaa_dump.txt\nverify/bbb_dump.txt\nverify/zzz_extract.py\n', stderr: '' };
      }
      if (cmd.includes('git show')) {
        const f = opts.env.PRISM_HEAD_FILE;
        if (f === 'verify/zzz_extract.py') return { exitCode: 0, stdout: 'def extract(): return 42\n', stderr: '' };
        return { exitCode: 0, stdout: prioBig, stderr: '' };
      }
      return { exitCode: 1, stdout: '', stderr: 'unexpected' };
    },
  };
  const prioRes = await readCommittedVerifySources(prioCtx, ['verify/zzz_extract.py']);
  assert.equal(typeof prioRes.sources['verify/zzz_extract.py'], 'string');
  assert.deepEqual(prioRes.truncated_priority_files, []);
  assert.ok(prioRes.truncated_files.includes('verify/bbb_dump.txt'));

  // RB3-02: audit_oracles=true attaches oracle_audit_review directly on iteration 1
  const auditReply = {
    model: 'echoed/by-llm',
    snapshot_sha256: SNAP,
    verify_tree_sha256: 'f'.repeat(64),
    verdict: 'PASS',
    findings: [],
    adversarial_checks_summary: 'checked fixtures',
    rationale: 'all oracle checks verified',
  };
  const withAudit = host({
    evidence: [{ walking_skeleton_evidence: { oracle_tree_sha256: 'f'.repeat(64) } }],
    replies: { pre_hg1_oracle_audit: [auditReply] },
  });
  const origShellA = withAudit.ctx.shell;
  withAudit.ctx.shell = async (cmd, opts) => {
    if (cmd.includes('git ls-tree')) return { exitCode: 0, stdout: 'verify/run_work.py\n', stderr: '' };
    if (cmd.includes('git show') && opts?.env?.PRISM_HEAD_FILE === 'verify/run_work.py') {
      return { exitCode: 0, stdout: 'print("ok")\n', stderr: '' };
    }
    return origShellA(cmd, opts);
  };
  const resA = await withAudit.run({ audit_oracles: true });
  assert.equal(resA.report.status, 'READY_FOR_HG1_DOSSIER');
  const submitted = JSON.parse(withAudit.log.shell.find(c => c.cmd.includes('ralplan-check')).payloadText);
  assert.equal(submitted.iterations[0].oracle_audit_review.verdict, 'PASS');
  assert.equal(submitted.iterations[0].oracle_audit_review.model, REVIEWER);

  // K-47: Empty verify/ sources with audit_oracles=true MUST fail BEFORE Planner/Challenger inference!
  forgetBaseline();
  const emptyAudit = host({ evidence: [{ walking_skeleton_evidence: { oracle_tree_sha256: 'f'.repeat(64) } }] });
  const origShellE = emptyAudit.ctx.shell;
  emptyAudit.ctx.shell = async (cmd, opts) => {
    if (cmd.includes('git ls-tree')) return { exitCode: 0, stdout: '', stderr: '' };
    return origShellE(cmd, opts);
  };
  await assert.rejects(() => emptyAudit.run({ audit_oracles: true }), /empty\/truncated\/unreadable verify\/ sources/);
  assert.equal(emptyAudit.modes().length, 0, 'empty verify/ must halt BEFORE spending Planner/Challenger tokens');

  // F3-04: Partial unreadable file (1 of 2 fails git show) MUST halt BEFORE Planner!
  forgetBaseline();
  const partialAudit = host({ evidence: [{ walking_skeleton_evidence: { oracle_tree_sha256: 'f'.repeat(64) } }] });
  const origShellP = partialAudit.ctx.shell;
  partialAudit.ctx.shell = async (cmd, opts) => {
    if (cmd.includes('git ls-tree')) return { exitCode: 0, stdout: 'verify/ok.py\nverify/missing.py\n', stderr: '' };
    if (cmd.includes('git show') && opts?.env?.PRISM_HEAD_FILE === 'verify/ok.py') return { exitCode: 0, stdout: 'x = 1\n', stderr: '' };
    if (cmd.includes('git show') && opts?.env?.PRISM_HEAD_FILE === 'verify/missing.py') return { exitCode: 128, stdout: '', stderr: 'fatal' };
    return origShellP(cmd, opts);
  };
  await assert.rejects(() => partialAudit.run({ audit_oracles: true }), /unreadable=1/);
  assert.equal(partialAudit.modes().length, 0, 'unreadable verify/ file must halt BEFORE Planner');

  // F3-04: Newline-heavy 524,288-byte file (1 MiB JSON-escaped) MUST halt BEFORE Planner!
  forgetBaseline();
  const nlAudit = host({ evidence: [{ walking_skeleton_evidence: { oracle_tree_sha256: 'f'.repeat(64) } }] });
  const origShellN = nlAudit.ctx.shell;
  nlAudit.ctx.shell = async (cmd, opts) => {
    if (cmd.includes('git ls-tree')) return { exitCode: 0, stdout: 'verify/newlines.py\n', stderr: '' };
    if (cmd.includes('git show') && opts?.env?.PRISM_HEAD_FILE === 'verify/newlines.py') {
      return { exitCode: 0, stdout: '\n'.repeat(524_288), stderr: '' };
    }
    return origShellN(cmd, opts);
  };
  await assert.rejects(() => nlAudit.run({ audit_oracles: true }), /truncated=1/);
  assert.equal(nlAudit.modes().length, 0, 'JSON-oversized verify/ must halt BEFORE Planner');
});

test('RA4-01 / F3-03: checkpoint HMAC key rejects mode 0700, sticky 01600, short key, and unwritable .prism without ephemeral fallback', async () => {
  const { chmodSync } = await import('node:fs');
  const { loadValidCheckpoint, saveCheckpoint } = await import('../functions/preHg1Resume.ts');
  const tmpHome = mkdtempSync(join(tmpdir(), 'prism-ra401-ts-'));
  const prevHome = process.env.HOME;
  const prevKey = process.env.PRISM_CHECKPOINT_KEY;
  process.env.HOME = tmpHome;
  delete process.env.PRISM_CHECKPOINT_KEY;
  try {
    const keyPath = join(tmpHome, '.prism', 'runtime-hmac.key');
    mkdirSync(join(tmpHome, '.prism'), { recursive: true });
    writeFileSync(keyPath, 'a'.repeat(64) + '\n', { mode: 0o600 });
    chmodSync(keyPath, 0o700);
    const binding = {
      commit_sha: HEAD, engine_sha: 'e'.repeat(40), verify_tree_sha: '1'.repeat(40),
      intent_sha256: 'd'.repeat(64), min_reserve_permille: null, toolchain_sha256: '2'.repeat(64),
    };
    assert.throws(() => saveCheckpoint(join(tmpHome, 'cp'), binding, {}), /exact mode 0600/);

    chmodSync(keyPath, 0o1600);
    assert.throws(() => saveCheckpoint(join(tmpHome, 'cp'), binding, {}), /exact mode 0600/);

    chmodSync(keyPath, 0o600);
    writeFileSync(keyPath, 'too-short\n', { mode: 0o600 });
    assert.throws(() => saveCheckpoint(join(tmpHome, 'cp'), binding, {}), /shorter than 32/);
    assert.equal(readFileSync(keyPath, 'utf8').trim(), 'too-short', 'must not overwrite short key file');

    // F3-03: Unwritable .prism directory (0500) must throw on saveCheckpoint and return null on loadValidCheckpoint
    const roHome = mkdtempSync(join(tmpdir(), 'prism-f303-ro-'));
    mkdirSync(join(roHome, '.prism'), { recursive: true });
    chmodSync(join(roHome, '.prism'), 0o500);
    process.env.HOME = roHome;
    try {
      const cpDir = join(tmpHome, 'cp-ro');
      assert.throws(() => saveCheckpoint(cpDir, binding, {}), /HMAC key file unavailable/);
      assert.equal(loadValidCheckpoint(cpDir, binding), null);
    } finally {
      chmodSync(join(roHome, '.prism'), 0o700);
      rmSync(roHome, { recursive: true, force: true });
    }
  } finally {
    if (prevHome === undefined) delete process.env.HOME;
    else process.env.HOME = prevHome;
    if (prevKey === undefined) delete process.env.PRISM_CHECKPOINT_KEY;
    else process.env.PRISM_CHECKPOINT_KEY = prevKey;
    rmSync(tmpHome, { recursive: true, force: true });
  }
});

test('K-58: distinct Challenger model via OpenRouter completes consensus and invalid models halt before evidence', async () => {
  const bleModels = {
    'prism-architect': 'openai-codex/gpt-6.3-astra:high',
    'prism-builder': 'openai-codex/gpt-6.3-astra:high',
    'prism-challenger': 'openrouter/deepseek/deepseek-v4.1-flash:high',
    'prism-reviewer': 'openrouter/minimax/minimax-m4:high',
  };
  const okRun = host({ models: bleModels });
  const { report } = await okRun.run({ probe_models: true });
  assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
  // Probe ran for all 3 distinct roles before consensus
  assert.deepEqual(okRun.modes(), [
    'pre_hg1_model_probe', 'pre_hg1_model_probe', 'pre_hg1_model_probe',
    'pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic',
  ]);
  const chalCall = okRun.log.agent.find(a => a.mode === 'pre_hg1_challenge');
  assert.equal(chalCall?.role, 'prism-challenger');
  assert.equal(progress().role_models.same_planner_challenger_model, false);

  // Same-vendor OpenRouter reviewer MUST halt before ralplan-evidence with 0 agent calls
  forgetBaseline();
  const sameVendor = host({
    models: { ...bleModels, 'prism-reviewer': 'openrouter/openai/gpt-6.3-astra:high' },
  });
  const badRes = await sameVendor.run({ probe_models: true });
  assert.equal(badRes.report.status, 'MODEL_POLICY_INVALID');
  assert.equal(evidenceCalls(sameVendor.log).length, 0);
  assert.equal(sameVendor.modes().length, 0);

  // Floating -latest alias MUST halt before ralplan-evidence
  forgetBaseline();
  const floating = host({
    models: { ...bleModels, 'prism-challenger': 'openrouter/deepseek/deepseek-v4.1-latest:high' },
  });
  const floatRes = await floating.run({ probe_models: true });
  assert.equal(floatRes.report.status, 'MODEL_POLICY_INVALID');
  assert.equal(evidenceCalls(floating.log).length, 0);
  assert.equal(floating.modes().length, 0);
});

test('K-57: 429 monthly allowance error halts on pre-evidence model probe with 0 evidence calls and 0 retries', async () => {
  const bleModels = {
    'prism-architect': 'openai-codex/gpt-6.3-astra:high',
    'prism-builder': 'openai-codex/gpt-6.3-astra:high',
    'prism-challenger': 'openrouter/deepseek/deepseek-v4.1-flash:high',
    'prism-reviewer': 'openrouter/minimax/minimax-m4:high',
  };
  const h = host({
    models: bleModels,
    replies: {
      pre_hg1_model_probe: [
        { ok: true },
        new Error('HTTP 429: You have exceeded your monthly allowance'),
      ],
    },
  });
  const { report } = await h.run({ probe_models: true });
  assert.equal(report.status, 'MODEL_QUOTA_EXCEEDED');
  assert.equal(report.failed_role, 'prism-challenger');
  assert.equal(report.failed_model, bleModels['prism-challenger']);
  assert.equal(evidenceCalls(h.log).length, 0, 'must halt before heavy mechanical evidence');
  assert.equal(h.modes().length, 2, 'must not retry 429 monthly allowance error');
});

test('K-59: Challenger gets HG1 kickoff criteria and advances to Critic when kickoff_blockers is empty', async () => {
  const hg2Item = {
    id: 'HG2-PEX-1',
    node: 'W_a',
    check: 'post_layout',
    summary: 'Verify post-layout parasitics before HG2',
    rationale: 'Not a kickoff blocker',
  };
  // 1. Challenger PASS with empty kickoff_blockers + blueprint_revisions + hg2_closure_items advances to Critic
  const h = host({
    replies: {
      pre_hg1_challenge: [{
        ...PASS,
        kickoff_blockers: [],
        blueprint_revisions: ['Fix Yosys version wording to 0.33'],
        hg2_closure_items: [hg2Item],
      }],
    },
  });
  const { report } = await h.run({});
  assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
  assert.deepEqual(h.modes(), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  const chalPrompt = h.log.agent.find(a => a.mode === 'pre_hg1_challenge')?.prompt ?? '';
  assert.match(chalPrompt, /HG1 is kickoff authorization/);
  assert.match(chalPrompt, /kickoff_blockers/);
  assert.match(chalPrompt, /blueprint_revisions/);
  assert.match(chalPrompt, /hg2_closure_items/);
  const criticData = h.log.agent.find(a => a.mode === 'pre_hg1_critic')?.data;
  assert.deepEqual(criticData?.challenge?.hg2_closure_items, [hg2Item]);

  // 2. Non-empty kickoff_blockers with REVISE stops before Critic and surfaces kickoff_blockers in dashboard
  forgetBaseline();
  const h3 = host({
    replies: {
      pre_hg1_challenge: [{
        verdict: 'REVISE',
        requires_repo_edit: true,
        steelman_summary: 'Spec limit missing',
        concerns: [],
        kickoff_blockers: ['Spec limit missing'],
        blueprint_revisions: [],
        hg2_closure_items: [],
      }],
    },
  });
  const res3 = await h3.run({ max_iterations: 1 });
  assert.equal(res3.report.status, 'READY_FOR_HG1_DOSSIER');
  assert.deepEqual(h3.modes(), ['pre_hg1_plan', 'pre_hg1_challenge', 'pre_hg1_critic']);
  assert.ok(progress().ralplan_iterations[0].challenger.concerns.includes('Spec limit missing'));
});

test('R1 fixes (RA-01/RA-02/RB-02/RB-05/RB-06): vendor parity, :free rejection, mid-run 429 archive preservation', async () => {
  const { parseVendorFromModel } = await import('../functions/preHg1Dashboard.ts');
  const { isNonRetryableModelError } = await import('../functions/structuredSubagent.ts');
  // RA-01 / RB-05: Strict provider+family parity and :free/:beta rejection
  assert.equal(parseVendorFromModel('google-vertex/gpt-test:high', true), 'unknown');
  assert.equal(parseVendorFromModel('openrouter/deepseek/deepseek-r1:free', true), 'unknown');
  assert.equal(parseVendorFromModel('openrouter/deepseek/deepseek-r1:free:high', true), 'unknown');
  assert.equal(parseVendorFromModel('openai/gpt-5-beta:high', true), 'unknown');
  assert.equal(parseVendorFromModel('openrouter/deepseek/deepseek-v4.1-flash:high', true), 'deepseek');
  // R2-01 / R2-02: off/max thinking levels and o1/o3/o4 OpenAI families match prism_core/analysis.py
  assert.equal(parseVendorFromModel('anthropic/claude-opus-4-6:max', true), 'anthropic');
  assert.equal(parseVendorFromModel('openai/o3:high', true), 'openai');
  assert.equal(parseVendorFromModel('openai/o4-mini:off', true), 'openai');
  // RB-06 / R2-04: Bare numbers / words / billing_mode do not falsely trigger quota error
  assert.equal(isNonRetryableModelError(new Error('JSON parse failed at position 401')), false);
  assert.equal(isNonRetryableModelError(new Error('Process exited with code 403ms')), false);
  assert.equal(isNonRetryableModelError(new Error('Invalid compute_budget.billing_mode value')), false);
  assert.equal(isNonRetryableModelError(new Error('HTTP 429: monthly allowance exceeded')), true);
  // RB-02: Mid-run 429 during Critic preserves run.archive (RalplanEvidence.json, PreHg1Blueprint.json)
  forgetBaseline();
  const mid = host({
    replies: {
      pre_hg1_critic: [new Error('HTTP 429: You have exceeded your monthly allowance')],
    },
  });
  const midRes = await mid.run({});
  assert.equal(midRes.report.status, 'MODEL_QUOTA_EXCEEDED');
  assert.equal(midRes.report.failed_role, 'prism-reviewer');
  assert.ok(midRes.archive['RalplanEvidence.json'], 'mid-run quota error must preserve evidence archive');
  assert.ok(midRes.archive['PreHg1Blueprint.json'], 'mid-run quota error must preserve blueprint archive');
});

test('K-62: iter 2 Critic receives prior_critic_review and unchanged verify/ reuses oracle_audit_review', async () => {
  const oSha = 'f'.repeat(64);
  const auditReply = {
    model: 'echoed/by-llm',
    snapshot_sha256: SNAP,
    verify_tree_sha256: oSha,
    verdict: 'PASS',
    findings: [],
    adversarial_checks_summary: 'checked fixtures',
    rationale: 'all oracle checks verified',
  };
  const h = host({
    evidence: [{ walking_skeleton_evidence: { oracle_tree_sha256: oSha } }],
    replies: {
      pre_hg1_oracle_audit: [auditReply],
      pre_hg1_critic: [
        {
          verdict: 'REJECT',
          requires_repo_edit: false,
          p0_loopholes: [{ id: 'P0-1', scope: 'W_a', summary: 'Check X' }],
          p1_findings: [],
          macro_guards_verified: true,
          rationale: 'Check X missing on iter 1',
        },
        { ...APPROVE, rationale: 'Closed in iter 2 blueprint', prior_issue_reviews: [{ issue_id: 'P0-1', disposition: 'resolved',
          evidence_ref: 'planner_blueprint.adr.decision', reason: 'The current plan addresses this.' }] },
      ],
    },
  });
  const origShell = h.ctx.shell;
  h.ctx.shell = async (cmd, opts) => {
    if (cmd.includes('git ls-tree')) return { exitCode: 0, stdout: 'verify/run_work.py\n', stderr: '' };
    if (cmd.includes('git show') && opts?.env?.PRISM_HEAD_FILE === 'verify/run_work.py') {
      return { exitCode: 0, stdout: 'LIMIT_MIN = 10\n', stderr: '' };
    }
    return origShell(cmd, opts);
  };
  const { report } = await h.run({ audit_oracles: true, max_iterations: 2 });
  assert.equal(report.status, 'READY_FOR_HG1_DOSSIER');
  const criticCalls = h.log.agent.filter(a => a.mode === 'pre_hg1_critic');
  assert.equal(criticCalls.length, 2);
  assert.match(criticCalls[0].prompt, /macro_guards_verified/);
  assert.match(criticCalls[1].prompt, /prior_critic_review/);
  assert.equal(criticCalls[1].data.prior_critic_review.verdict, 'REJECT');
  assert.equal(criticCalls[1].data.prior_critic_review.p0_loopholes[0].id, 'P0-1');
  assert.equal(h.modes().filter(m => m === 'pre_hg1_oracle_audit').length, 1, 'unchanged verify/ must reuse oracle_audit_review');
});

test('R-03 unknown baseline, failed ancestry and unavailable HEAD never start new measurements', async () => {
  const { resolveOwnerBaseStateFile } = await import('../functions/preHg1Cli.ts');
  const state = resolveOwnerBaseStateFile(join(root, 'cache'));
  for (const fault of ['damaged', 'ancestry', 'head', 'post-commit']) {
    forgetBaseline();
    const h = host({ replies: { pre_hg1_repair: [fix(10, 1)] } });
    const before = fault === 'damaged' ? '{' : JSON.stringify({
      schema: 'prism.pre-hg1-owner-base/v1', repo_root: process.cwd(), base_sha: fault === 'ancestry' ? 'b'.repeat(40) : HEAD,
    });
    writeFileSync(state, before);
    const shell = h.ctx.shell;
    h.ctx.shell = async (cmd, opts) => (cmd.includes('git rev-parse HEAD') && (fault === 'head' || h.log.commits)
      || cmd.includes('merge-base') && fault === 'ancestry') ? { exitCode: 1, stdout: '', stderr: '' } : shell(cmd, opts);
    await assert.rejects(h.run({ findings: FINDINGS }), /HEAD|baseline/, fault);
    assert.equal(h.log.commits, fault === 'post-commit' ? 1 : 0);
    assert.equal(evidenceCalls(h.log).length, fault === 'post-commit' ? 1 : 0);
    assert.equal(readFileSync(state, 'utf8'), before);
  }
});

test('R-10/R-11 audit evidence and cache keys follow governance, model and snapshot', async () => {
  const { reviewContext, oracleAuditKey } = await import('../functions/preHg1Review.ts');
  const plan = { abort_policy: { max_oracle_failures: 3, physical_impossibility_pct: 37, stagnation_limit: 7 } };
  const run = { interview: {}, chipContext: { governance: { 'governance/plan.json': plan } }, compiledGraph: {},
    opts: { approvedRelaxations: [] }, lastConditionDiff: null, evidence: {}, snapshotSha: SNAP };
  for (const role of ['critic','challenger','oracle']) {
    const checks = reviewContext(run, role).checks;
    assert.deepEqual(checks.abort_policy, plan.abort_policy);
    assert.match(checks.abort_policy_scope, /enforces stagnation_limit/);
    assert.match(checks.abort_policy_scope, /physical_impossibility_pct and max_oracle_failures as review criteria/);
  }
  const key = () => oracleAuditKey(run, 'tree', 'model');
  run.evidence.cpu_observations = { status: 'complete', cpu_ms: 100 };
  const first = key();
  run.evidence.cpu_observations.cpu_ms = 200;
  run.iteration = 2;
  assert.equal(key(), first);
  plan.abort_policy.max_oracle_failures++;
  assert.notEqual(key(), first);
  const second = key();
  run.snapshotSha = '7'.repeat(64);
  assert.notEqual(key(), second);
  assert.notEqual(key(), oracleAuditKey(run, 'tree', 'different'));
});

test('R-06 conflicting Challenger decision goes through a fresh round within the existing limit', async () => {
  const conflict = { ...PASS, kickoff_blockers: ['Required control absent'], requires_repo_edit: true, work_convergence_ok: false };
  for (const max_iterations of [1, 2]) {
    forgetBaseline();
    const h = host({ replies: { pre_hg1_challenge: [conflict, { ...PASS, kickoff_blockers: [] }] } });
    const result = await h.run({ max_iterations });
    assert.equal(h.modes().filter(mode => mode === 'pre_hg1_plan').length, max_iterations);
    assert.equal(h.modes().filter(mode => mode === 'pre_hg1_challenge').length, max_iterations);
    assert.equal(h.modes().filter(mode => mode === 'pre_hg1_critic').length, max_iterations - 1);
    assert.equal(result.report.status, max_iterations === 1 ? 'CRITIC_REJECTED' : 'READY_FOR_HG1_DOSSIER');
  }
});

test('R-03 explicit and saved bases are both checked; missing saved state on resume stops', async () => {
  const { guardOwnerBaseline } = await import('../functions/preHg1Repair.ts');
  const { resolveOwnerBaseStateFile } = await import('../functions/preHg1Cli.ts');
  const { ctx, log } = host();
  const opts = { cacheDir: join(root, 'cache'), baseRevision: null, approvedRelaxations: [], allowRelaxation: false, initialFindings: [] };
  const start = commitSha => Object.assign(new facade.PreHg1Run(ctx, opts), { commitSha });
  await guardOwnerBaseline(start(HEAD));
  opts.baseRevision = 'b'.repeat(40);
  const run = start('c'.repeat(40));
  assert.equal(await guardOwnerBaseline(run), null);
  const { reviewContext } = await import('../functions/preHg1Review.ts');
  for (const role of ['planner', 'critic', 'oracle']) {
    assert.deepEqual(reviewContext(run, role).owner_baselines.map(x => x.base_revision), [HEAD, opts.baseRevision]);
  }
  assert.deepEqual(log.shell.filter(x => x.cmd.includes('pre-hg1-diff')).map(x => x.env.PRISM_DIFF_BASE).sort(), [HEAD, opts.baseRevision].sort());
  rmSync(resolveOwnerBaseStateFile(opts.cacheDir));
  writeFileSync(join(opts.cacheDir, 'checkpoint.json'), '{}');
  await assert.rejects(guardOwnerBaseline(start('d'.repeat(40))), /baseline/);
});

test('K-99 cache without a checkpoint remembers the owner baseline and requires a verified restore', async () => {
  const { guardOwnerBaseline } = await import('../functions/preHg1Repair.ts');
  const { resolveOwnerBaseStateFile } = await import('../functions/preHg1Cli.ts');
  const { ctx, log } = host();
  const opts = { cacheDir: join(root, 'cache-only'), approvedRelaxations: [], allowRelaxation: false, initialFindings: [] };
  const start = commitSha => Object.assign(new facade.PreHg1Run(ctx, opts), { commitSha });
  const file = resolveOwnerBaseStateFile(opts.cacheDir);
  assert.equal(await guardOwnerBaseline(start(HEAD)), null);
  const original = readFileSync(file);
  rmSync(file);
  const next = 'd'.repeat(40);
  await assert.rejects(guardOwnerBaseline(start(next)), /Missing owner baseline/);
  writeFileSync(file, original);
  assert.equal(await guardOwnerBaseline(start(next)), null);
  assert.ok(log.shell.some(x => x.cmd.includes('merge-base --is-ancestor') && x.env.PRISM_BASE_SHA === HEAD));
  assert.ok(log.shell.some(x => x.cmd.includes('pre-hg1-diff') && x.env.PRISM_DIFF_BASE === HEAD));
});

test('K-99 a resume-only run remembers its own comparison even before saving a checkpoint', async () => {
  const { guardOwnerBaseline } = await import('../functions/preHg1Repair.ts');
  const { resolveOwnerBaseStateFile } = await import('../functions/preHg1Cli.ts');
  const { ctx } = host();
  const opts = { cacheDir: null, resumeDir: join(root, 'resume-only'), initialFindings: [] };
  const start = commitSha => Object.assign(new facade.PreHg1Run(ctx, opts), { commitSha });
  assert.equal(await guardOwnerBaseline(start(HEAD)), null);
  rmSync(resolveOwnerBaseStateFile(opts.resumeDir));
  await assert.rejects(guardOwnerBaseline(start('b'.repeat(40))), /Missing owner baseline/);
});

test('reviewers challenge high-impact assumptions without requiring a new fixture for every objection', async () => {
  const { deliberationGuidance } = await import('../functions/preHg1Review.ts');
  const text = deliberationGuidance();
  for (const cue of ['cheapest check', 'unavailable references', 'counterexample when available', 'Preserve unresolved dissent']) {
    assert.ok(text.includes(cue));
  }
});

test('the commit measured by the Oracle must match the owner comparison', async () => {
  const h = host({ evidence: [{ commit_sha: '9'.repeat(40) }] });
  await assert.rejects(h.run({}), /Evidence HEAD/);
  assert.equal(h.modes().includes('pre_hg1_plan'), false);
});

test('failed or misdirected quarantine never resets HEAD', async () => {
  const { quarantineAndResetCommit } = await import('../functions/preHg1Cli.ts');
  for (const fault of ['update-ref', '--verify', 'rev-parse HEAD', 'status --porcelain']) {
    const commands = [];
    const ctx = { shell: async cmd => {
      commands.push(cmd);
      return { exitCode: cmd.includes(fault) && fault === 'update-ref' ? 1 : 0,
        stdout: cmd.includes(fault) ? '0'.repeat(40) : HEAD };
    } };
    await assert.rejects(quarantineAndResetCommit(ctx, '1'.repeat(40), HEAD), /not reset/);
    assert.equal(commands.some(x => x.includes('git reset')), false);
  }
});

test('late local edits stop a repair before any file write', async () => {
  const { applyScopedPreHg1Patch } = await import('../functions/preHg1Cli.ts');
  const ctx = { shell: async cmd => {
    assert.match(cmd, /^git status --porcelain/);
    return { exitCode: 0, stdout: ' M verify/human.txt' };
  } };
  await assert.rejects(applyScopedPreHg1Patch(ctx, [{ path: 'verify/late.txt', content: 'new' }], 'fix'), /Local edits/);
});

const dispute = { ...PASS, verdict: 'REVISE', concerns: ['corner A'], kickoff_blockers: ['corner A'] };
const repeated = { ...dispute, concerns: ['corner B'], kickoff_blockers: ['corner B'] };

test('v2: interrupted review preserves the first plan and late dissent without extra EDA', async () => {
  for (const [error, reason] of [[new Error('Request timeout exceeded'), 'model_timeout'],
    [new Error('HTTP 429: monthly allowance'), 'model_quota'],
    [Object.assign(new Error('socket closed'), { code: 'ECONNRESET' }), 'model_transport']]) {
    forgetBaseline();
    const h = host({ replies: { pre_hg1_challenge: [dispute, repeated], pre_hg1_critic: [APPROVE, error] } });
    const result = await h.run({ max_iterations: 5 });
    assert.equal(result.report.status, 'READY_FOR_HG1_DOSSIER');
    assert.equal(result.report.selected_iteration, 1);
    assert.equal(result.report.interruption.reason, reason);
    const rp = JSON.parse(h.log.shell.filter(s => s.cmd.includes('ralplan-check')).at(-1).payloadText);
    assert.equal(rp.iterations.length, 1);
    assert.ok(rp.interruption.planner_blueprint);
    assert.equal(rp.interruption.challenger_review.kickoff_blockers[0], 'corner B');
    assert.equal(rp.planner_responses.length, 1);
    assert.equal(h.log.shell.filter(s => s.cmd.includes('ralplan-evidence')).length, 1);
    assert.ok(result.archive['RalplanRound1.json']);
  }
});

test('v2: archive failure, changed commit, permission errors and time cap cannot select the original review', async () => {
  const bad = host();
  bad.ctx.evidence = async () => undefined;
  await assert.rejects(bad.run({}), /archive/);
  for (const kind of ['head','permission','total']) {
    forgetBaseline();
    const h = host({ replies: { pre_hg1_challenge: [dispute, PASS] } });
    const original = h.ctx.agent;
    const now = Date.now;
    h.ctx.agent = async (prompt, opts) => {
      if (opts.prismMode === 'pre_hg1_critic' && h.modes().includes('pre_hg1_critic')) {
        if (kind === 'head') h.log.head = '9'.repeat(40);
        if (kind === 'permission') throw new Error('Guard rejected workflow: invalid timeout setting');
        if (kind === 'total') Date.now = () => now() + 99999999;
        throw new Error('Request timeout exceeded');
      }
      return original(prompt, opts);
    };
    try {
      if (kind === 'total') assert.equal((await h.run({})).report.status, 'TOTAL_TIME_EXCEEDED');
      else await assert.rejects(h.run({}), /Review target changed|Guard rejected/);
    } finally { Date.now = now; }
  }
});

test('v2: Oracle-only objections get distinct responses with no second audit', async () => {
  const hash = 'f'.repeat(64);
  const audit = { model: REVIEWER, snapshot_sha256: SNAP, verify_tree_sha256: hash, verdict: 'FINDINGS',
    findings: [1,2,3].map(i => ({ id: 'A' + i, severity: i === 1 ? 'P1' : 'P0', target_file: 'verify/run_work.py',
      loophole: 'case ' + i, required_bad_fixture: 'sample ' + i })),
    rationale: 'see cases', adversarial_checks_summary: 'reviewed three checks' };
  const h = host({ evidence: [{ walking_skeleton_evidence: { oracle_tree_sha256: hash } }],
    replies: { pre_hg1_oracle_audit: [audit] } });
  const shell = h.ctx.shell;
  h.ctx.shell = async (cmd, opts) => cmd.includes('git ls-tree')
    ? { exitCode: 0, stdout: 'verify/run_work.py\n', stderr: '' }
    : cmd.includes('git show') && opts?.env?.PRISM_HEAD_FILE === 'verify/run_work.py'
      ? { exitCode: 0, stdout: 'print("ok")\n', stderr: '' } : shell(cmd, opts);
  const result = await h.run({ audit_oracles: true });
  assert.equal(result.report.reconsideration, 'response_only');
  assert.deepEqual(h.modes(), ['pre_hg1_plan','pre_hg1_challenge','pre_hg1_oracle_audit','pre_hg1_critic','pre_hg1_plan']);
  const rp = JSON.parse(h.log.shell.filter(s => s.cmd.includes('ralplan-check')).at(-1).payloadText);
  assert.equal(new Set(rp.planner_responses.map(row => row.explanation)).size, 3);
  assert.equal(rp.selected_iteration, 1);
});

test('an expired repair is never applied to the working tree', async () => {
  const h = host({ replies: { pre_hg1_repair: [fix(10, 12)] } });
  const original = h.ctx.agent;
  const now = Date.now;
  h.ctx.agent = async (prompt, opts) => {
    const reply = await original(prompt, opts);
    if (opts.prismMode === 'pre_hg1_repair') Date.now = () => now() + 99999999;
    return reply;
  };
  try {
    assert.equal((await h.run({ findings: FINDINGS })).report.status, 'TOTAL_TIME_EXCEEDED');
    assert.equal(h.log.commits, 0);
    assert.equal(readFileSync('verify/run_work.py', 'utf8'), 'LIMIT_MIN = 10\n');
  } finally { Date.now = now; }
});

test('both reviewers see the same kickoff obligations and empty dependencies before the blueprint', async () => {
  const kickoff_comparison = { contract: { kickoff_requirement: 'W_a consumes W_b before kickoff' },
    hard_specs: [{ id: 'H1' }], non_negotiable: ['H1'], upstream: [
      { work: 'W_a', state: 'none', declared_dependencies: [], receipt_inputs: [] },
      { work: 'W_b', state: 'unavailable', declared_dependencies: null, receipt_inputs: null }] };
  const h = host({ evidence: [{ kickoff_comparison }] });
  const { report } = await h.run({ max_iterations: 1 });
  assert.equal(report.freeze_allowed, true);
  for (const mode of ['pre_hg1_challenge', 'pre_hg1_critic']) {
    const { data, prompt } = h.log.agent.find(x => x.mode === mode);
    assert.deepEqual(data.kickoff_comparison, kickoff_comparison);
    assert.ok(Object.keys(data).indexOf('kickoff_comparison') < Object.keys(data).indexOf('blueprint'));
    assert.match(prompt, /A future HG2 check cannot satisfy it/);
    assert.match(prompt, /An empty list is normal without an upstream requirement/);
    if (mode === 'pre_hg1_critic') assert.match(prompt, /Aim for 600 characters in rationale and 480 per P0 summary/);
  }
});

test('Pi and Core count characters in the Critic text limits', async () => {
  const { validateJsonSchemaSubset } = await import('../functions/structuredSubagent.ts');
  const text = '𠮷'.repeat(1024);
  const schema = { type: 'string', maxLength: 1024 };
  assert.deepEqual(validateJsonSchemaSubset(schema, text), []);
  assert.ok(validateJsonSchemaSubset(schema, text + '字').length);
});

test('Critic reference material keeps the exact cited context without duplicating canonical measurements', async () => {
  const { citedMaterial } = await import('../functions/preHg1Review.ts');
  const data = { kickoff_comparison: { upstream: [{ receipt_inputs: [] }] }, blueprint: { options: [] },
    measured: { negative_coverage: [{ failed: ['DRC'] }], oracle_controls: { results: {} } }, human_intent: {} };
  const ballot = { p0_loopholes: [{ evidence_ref: '/kickoff_comparison/upstream/0; measured.negative_coverage[0]' }] };
  assert.deepEqual(citedMaterial(data, ballot), { kickoff_comparison: data.kickoff_comparison,
    measured: { negative_coverage: data.measured.negative_coverage } });
});

test('review input preserves every change and distinguishes authority, facts and exploration', async () => {
  const { conditionSummary, reviewContext, citationGuide } = await import('../functions/preHg1Review.ts');
  const changes = Array.from({ length: 42 }, (_, n) => ({ id: 'change-' + n, file: n < 13 ? 'governance/plan.json' : 'verify/run.py',
    target: 'test' + n, kind: n < 13 ? 'budget_cap_increased' : 'verify_string_unverified_change',
    before: '15', after: n < 13 ? '34' : 'secret-code', detail: n < 13 ? 'increase' : 'old -> secret-code' }));
  const diff = { base_revision: 'a', head_revision: 'b', relaxation_count: 42, relaxations: changes };
  const opts = { approvedRelaxations: changes };
  const base = conditionSummary(diff, opts);
  assert.equal(base.changes.length,42);
  assert.equal(base.changes[0].before,'15');
  assert.equal(base.changes.at(-1).after_sha256.length,64);
  assert.equal(base.permission_matches.exact,42);
  assert.equal(conditionSummary(diff,{approvedRelaxations:[{...changes[0],after:'35'}]}).permission_matches.unmatched,42);
  const run = { baselineSummaries:[base], lastConditionDiff:diff, opts, compiledGraph:{}, evidence:{},
    interview:{}, chipContext:{intent:{exclusions:['PoE','EEE']}, governance:{'governance/plan.json':{regret_policy:{max_defect_risk_ppm:5000}}}} };
  for(const role of ['planner','challenger','critic','oracle']) {
    const input = reviewContext(run,role);
    assert.equal(input.condition_diff.same_as,'/owner_baselines/0');
    assert.deepEqual(input.owner_baselines[0].changes.map(x=>x.id),changes.map(x=>x.id));
    assert.doesNotMatch(JSON.stringify(input),/secret-code/);
    assert.match(input.decision_context.meaning,/not an MC acceptance limit/);
    if (role!=='oracle') assert.match(JSON.stringify(input),/PoE.*EEE/);
  }
  const large=conditionSummary({relaxations:Array(1000).fill(changes[0])});
  assert.ok(large.omitted_relaxations>0 && large.omitted_targets.length>0);
  assert.equal(large.omitted_targets.length+large.unidentified_omissions+large.changes.length,1000);
  const guide=citationGuide({owner_baselines:[base],constraints:{'governance/contract.json':{},'untrusted-key':{}},measured:{negative_coverage:[]}});
  assert.match(guide,/\/owner_baselines\/0/);
  assert.match(guide,/governance~1contract.json/);
  assert.doesNotMatch(guide,/untrusted-key/);
});

test('separate resume checkpoint cannot reset a missing cache baseline', async () => {
  const { guardOwnerBaseline } = await import('../functions/preHg1Repair.ts');
  const { ctx } = host();
  const opts = { cacheDir: join(root, 'c'), resumeDir: join(root, 'r'), initialFindings: [] };
  mkdirSync(opts.resumeDir);
  writeFileSync(join(opts.resumeDir, 'checkpoint.json'), '{}');
  const run = Object.assign(new facade.PreHg1Run(ctx, opts), { commitSha: HEAD });
  await assert.rejects(guardOwnerBaseline(run), /Missing owner baseline/);
});

test('only one first writer publishes the owner baseline and a lost marker is recoverable', async () => {
  const { guardOwnerBaseline } = await import('../functions/preHg1Repair.ts');
  const { resolveOwnerBaseStateFile } = await import('../functions/preHg1Cli.ts');
  const { ctx, log } = host();
  const opts = { cacheDir: join(root, 'race'), initialFindings: [], approvedRelaxations: [] };
  const run = commitSha => guardOwnerBaseline(Object.assign(new facade.PreHg1Run(ctx, opts), { commitSha }));
  const file = resolveOwnerBaseStateFile(opts.cacheDir);
  const shas = [HEAD, 'd'.repeat(40)];
  const results = await Promise.allSettled(shas.map(run));
  const winners = shas.filter((_, i) => results[i].status === 'fulfilled');
  assert.equal(winners.length, 1);
  assert.equal(JSON.parse(readFileSync(file)).base_sha, winners[0]);
  rmSync(file + '.initialized');
  assert.equal(await run('f'.repeat(40)), null);
  assert.ok(log.shell.some(x => x.cmd.includes('pre-hg1-diff') && x.env.PRISM_DIFF_BASE === winners[0]));
  assert.equal(readFileSync(file + '.initialized', 'utf8').trim(), 'initialized');
});
