// Disposable local calibration. Capture at ctx.agent before dispatch to any model.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const [folder, version] = process.argv.slice(2);
const url = path => pathToFileURL(folder + '/' + path).href;
await import(url('tests/worker-fixture.mjs'));
const { runCritic } = await import(url('functions/preHg1Consensus.ts'));
const { prismGuardHooks } = await import(url('hooks/prismGuardHooks.ts'));
const { critic_schema, iteration, evidence, interview, chipContext, compiledGraph, preview, full } = JSON.parse(readFileSync(0, 'utf8'));
const { snapshot_sha256, planner_blueprint, challenger_review, critic_review } = iteration;
const role = 'prism-reviewer';
const alias = critic_review.model;
const noop = () => {};
const prior = { ...critic_review, verdict: 'REJECT', requires_repo_edit: false,
  p0_loopholes: [{ id: 'C7', scope: 'W_analog', summary: 'Check the negative control for headroom.' }],
  rationale: 'Review the readout.' };
const oracle = { model: alias, snapshot_sha256, verify_tree_sha256: evidence.walking_skeleton_evidence.oracle_tree_sha256,
  verdict: 'PASS', findings: [], adversarial_checks_summary: 'Checked fixture discrimination.', rationale: 'See control records.' };
const objection = { ...prior.p0_loopholes[0], severity: 'P0', state: 'unresolved' };
const config = { skills: [], extensions: [], systemPromptAppend: '' };
let captured;
const stop = new Error('captured');
const run = {
  ctx: { phase: noop, run: { runId: 'probe', signal: new AbortController().signal },
    async agent(prompt, options) {
      assert.equal(options.role, role);
      prismGuardHooks.agentPreparationHooks.prismGuard.prepare(config, { options, projectTrusted: true,
        defaults: { modelAliases: { [role]: alias } } });
      captured = prompt;
      throw stop;
    } },
  stepTimeoutMs: 600000, stepWrapUpMs: 120000, reviewer: { alias, name: alias, vendor: 'openai' },
  setStage: noop, upsertWorker: noop, emitLive: noop, preHg1Summary: () => ({}),
  evidence, snapshotSha: snapshot_sha256, interview, compiledGraph, chipContext,
  review: { issues: [objection] }, lastConditionDiff: version === 'e0704ac' ? preview : full,
  opts: { approvedRelaxations: [] },
};
const round = { iteration: 2, view: {}, completed: [{ critic_review: prior }],
  schemas: { critic: critic_schema } };
try {
  await runCritic(run, round, planner_blueprint, challenger_review, oracle);
} catch (err) {
  if (!captured || err.message !== stop.message) throw err;
}
assert.ok(captured);
const sent = JSON.parse(captured.split('\n').at(-1));
for (const [key, value] of Object.entries({ blueprint: planner_blueprint, challenge: challenger_review,
  prior_critic_review: prior, oracle_audit_review: oracle })) assert.deepEqual(sent[key], value);
assert.deepEqual((sent.measured ?? sent.evidence).oracle_controls, evidence.oracle_controls);
assert.equal(sent.condition_diff.relaxation_count, 86);
if (version === 'e0704ac') assert.equal(sent.condition_diff.relaxations.length, 64);
const roleBody = readFileSync(folder + '/roles/' + role + '.md', 'utf8').split('---')[2].trim();
const prefix = roleBody + config.systemPromptAppend + '\n';
process.stdout.write(JSON.stringify({ bytes: Buffer.byteLength(prefix + captured),
  system: Buffer.byteLength(prefix), task_and_data: Buffer.byteLength(captured) }));
