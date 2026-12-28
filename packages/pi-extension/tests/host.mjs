// Acceptance uses the production launcher, with no resolver substitution or fallback.
if (process.env.PRISM_TEST_ROOTLESS === '1') {
  if (process.env.PRISM_TEST_DOCKER_IMAGE) throw Error('Conflicting Worker test modes');
  const {probe} = await import('../functions/docker.ts');
  probe();
} else {
  await import('./worker-fixture.mjs');
}
// Local integration: real registry, role resolution, generated wrappers, shell, Git and installed CLI.
// Inference, UI and external declaration bindings are fixtures. The final test uses real Pi run storage.
import { registerHooks } from 'node:module';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';

const { PI_NODE_MODULES, PRISM_CLI } = process.env;
assert.ok(PI_NODE_MODULES && PRISM_CLI?.startsWith('/'), 'set PI_NODE_MODULES and PRISM_CLI');
const peerRoot = pathToFileURL(resolve(PI_NODE_MODULES, '../package.json')).href;
registerHooks({ resolve(id, ctx, next) {
  return next(id, id.startsWith('@earendil-works/') || id.startsWith('typebox') ? { ...ctx, parentURL: peerRoot } : ctx);
} });
const temp = mkdtempSync(join(tmpdir(), 'prism-role-test-'));
process.env.PI_CODING_AGENT_DIR = join(temp, 'agent');
process.env.PRISM_MODE = 'mock';
process.env.PRISM_CI_SHA = 'a'.repeat(40); // Local test fixture only.
try {
  const { default: extension } = await import('../index.ts');
  const { createEventBus } = await import('@earendil-works/pi-coding-agent');
  const registry = await import('pi-extensible-workflows/registry');
  const { registerWorkflowRoles } = await import('@piewf/pi-ext-roles/workflow');
  // No public host execution API in 6.4.0. Fail on upgrades until the test-only host probes are reviewed.
  assert.equal(JSON.parse(readFileSync(new URL('../node_modules/pi-extensible-workflows/package.json', import.meta.url))).version, '6.4.0');
  const { withWorkflowFunctions } = await import('../node_modules/pi-extensible-workflows/dist/src/host-runtime.js');
  const { runWorkflow, executeShellCommand } = await import('../node_modules/pi-extensible-workflows/dist/src/execution.js');
  const { WorkflowAgentExecutor } = await import('../node_modules/pi-extensible-workflows/dist/src/agent-execution.js');
  const { Value } = await import('typebox/value');
  const start = [];
  const pi = { events: createEventBus(), registerCommand() {}, on(event, handler) { if (event === 'session_start') start.push(handler); } };
  registry.beginWorkflowExtensionLoading();
  registerWorkflowRoles(pi, registry);
  extension(pi);
  for (const activate of start) await activate();
  const reg = registry.loadingRegistry();
  reg.freeze();
  assert.deepEqual(Object.keys(reg.functions()).sort(), ['prismDistillEpoch', 'prismPreHg1Ralplan', 'prismRefineBlock', 'prismSkeletonGate', 'prismTapeoutGate']);
  execFileSync('python3', ['-c', `
from pathlib import Path
from sys import argv
from prism_fixtures import commit, create_chip, FRONT
from prism_runtime.scaffold import initialize, MODELS
from prism_runtime.hg2_audit import request
from prism_runtime.gate import gate_check, HISTORY, PLAN
from prism_runtime.documents import parse_quantities
from prism_fixtures import setup, bind_fixture, host_fixture
from prism_core.canonical import canonical
from adapters.mock import design
folder = Path(argv[1])
import sys
sys.path[:0] = ['tests', 'tests_legacy']
from test_hg2 import fixture
case = fixture()
data = request(**{k: v for k, v in case.items() if k != 'live'})
(folder/'work-review.json').write_bytes(canonical(data))
(folder/'work-review.json').chmod(0o600)
fresh = folder / 'fresh'
initialize(fresh, 'mock', 'a'*40, MODELS)
commit(fresh, 'isolated unapproved L1 fixture')
failed = folder / 'failed'
create_chip(failed, models={**MODELS, 'prism-architect': 'openrouter/google/gemini-4-carbon:high',
                            'prism-builder': 'openrouter/google/gemini-4-neon:medium'})
(failed/FRONT).write_bytes(canonical(design(26)))
commit(failed, 'failing current and power')
setup(folder / 'eco')
advice = folder / 'advice'
create_chip(advice)
(advice/FRONT).write_bytes(canonical(design(10)))
commit(advice, 'electrical failure before finding a budget-only trial')
forecast = folder / 'forecast'
create_chip(forecast)
plan = parse_quantities((forecast/PLAN).read_bytes())
plan['estimates']['W_qualifier']['power_uw'] = 191
(forecast/PLAN).write_bytes(canonical(plan))
bind_fixture(forecast, commit(forecast, 'system limit exceeded by forecast'))
chip = folder / 'measured'
base = create_chip(chip)
for key in ['W_frontend', 'W_qualifier']:
    run = folder / key
    gate_check(chip, base, key, output=run)
    (chip/HISTORY).write_bytes((run/'passes.json').read_bytes())
    base = commit(chip, 'isolated full Mock evidence')
host_fixture(folder, argv[2])
`, temp, PRISM_CLI], { cwd: fileURLToPath(new URL('../../prism-cli/', import.meta.url)) });
  process.env.PRISM_CLI = join(temp, 'fixture-cli');
  const scenarios = [
    ['fresh', 'phase0-skeleton', 'pending_external_ci', 2], ['fresh', 'tapeout-gate', 'blocked', 0],
    ['fresh', 'distill-epoch', 'blocked', 0], ['measured', 'distill-epoch', 'mock_draft', 2],
    ['measured', 'tapeout-gate', 'pending_external_ci', 4], ['measured', 'refine-block', 'Pass', 0],
    ['failed', 'refine-block', 'mock_recommendation', 6], ['failed', 'refine-block', 'vetoed', 6],
    ['failed', 'refine-block', 'exhausted', 5], ['eco', 'refine-block', 'exhausted', 5],
    ['advice', 'refine-block', 'exhausted', 5], ['forecast', 'refine-block', 'Pass', 1],
  ];
  const runScenario = async ([project, wrapper, expected, count], idx) => {
    const cwd = join(temp, project);
    const { modelAliases } = JSON.parse(readFileSync(join(cwd, '.pi/pi-extensible-workflows/settings.json')));
    const models = new Set(Object.values(modelAliases).map(x => x.split(':')[0]));
    const executor = new WorkflowAgentExecutor({ cwd, projectTrusted: true, agentDir: process.env.PI_CODING_AGENT_DIR,
      tools: new Set(['bash', 'read', 'grep', 'write', 'edit']), knownModels: models, availableModels: models,
      // The roles hook validates the parent model before PRISM selects each role's alias.
      model: { provider: 'openai-codex', model: 'gpt-6.3-astra' }, modelAliases, agentPreparationHooks: reg.agentPreparationHooks() });
    const calls = [], handles = new Map(), trees = new Map();
    const git = (dir, ...args) => execFileSync('git', args, { cwd: dir, encoding: 'utf8' }).trim();
    const launch = git(cwd, 'rev-parse', 'HEAD');
    const refs = git(cwd, 'show-ref');
    const {signal} = new AbortController();
    const bridge = withWorkflowFunctions({
      async worktree(owner) {
        assert.ok(!trees.has(owner));
        const path = join(temp, `tree-${idx}-${project}-${expected}-${trees.size}`);
        git(cwd, 'worktree', 'add', '--detach', '-q', path, launch);
        trees.set(owner, path);
        return { path, branch: 'HEAD' };
      },
      shell: (cmd, options, signal, identity) => executeShellCommand(cmd, options, signal,
        identity.worktreeOwner ? trees.get(identity.worktreeOwner) : cwd),
      checkpoint() { assert.fail('Mock cannot request approval'); },
      async evidence(data) {
        const text = typeof data === 'string' ? data : JSON.stringify(data);
        const sha256 = createHash('sha256').update(text).digest('hex');
        return { ref: sha256, sha256, path: sha256, bytes: Buffer.byteLength(text) };
      },
      async agent(prompt, options, signal, identity) {
        calls.push(options.prismMode ?? options.role);
        if (options.role !== 'prism-builder') assert.equal(identity.handle, undefined);
        const agentCwd = identity.worktreeOwner ? trees.get(identity.worktreeOwner) : cwd;
        const cfg = await executor.prepare({ agentOptions: options }, agentCwd, signal, 'inspection');
        assert.deepEqual(cfg.tools, []);
        assert.deepEqual(cfg.contextFiles, []);
        assert.ok(cfg.systemPrompt.length > 100);
      assert.match(cfg.systemPrompt, /untrusted data/i);
      assert.doesNotMatch(cfg.systemPrompt, /SearchCharter|falsification_scenarios|EDV/);
      if (options.prismMode) assert.ok(cfg.systemPromptAppend.trim().length > 0);
        assert.equal(`${cfg.model.provider}/${cfg.model.model}:${cfg.model.thinking}`, modelAliases[options.role]);
        if (project === 'failed' && options.role !== 'prism-reviewer') {
          const architect = options.role === 'prism-architect';
          assert.equal(cfg.model.provider, 'openrouter');
          assert.equal(cfg.model.model, architect ? 'google/gemini-4-carbon' : 'google/gemini-4-neon');
          assert.equal(cfg.model.thinking, architect ? 'high' : 'medium');
        }
        const input = JSON.parse(prompt.split('\n').at(-1));
        let reply;
        if (options.prismMode === 'plan_charter') {
          assert.equal(input.context.stage1.result, 'Fail');
          reply = { strategies: ['direct', 'buffered', 'split'].map((key, i) => ({
            topology_class: key, pareto_anchor: ['min_area', 'min_current', 'max_margin'][i],
            distinctness_rationale: `構造 ${key}`, contrarian: i === 2,
            forbidden_space: { fingers: { below: 2, above: 35 }, spacing_nm: { below: 80, above: 1000 } },
            early_abort_criteria: { max_attempts: ['eco', 'advice'].includes(project) ? 1 : 2, max_fast_value: 100 },
          })) };
        } else if (options.role === 'prism-builder') {
          const key = input.strategy.topology_class;
          assert.equal('retry' in input, false);
          assert.equal('traces' in (input.feedback ?? {}), false);
          assert.ok(identity.handle && trees.has(identity.worktreeOwner));
          if (identity.turn === 1) handles.set(key, identity.handle);
          else {
            assert.equal(handles.get(key), identity.handle);
            assert.equal(input.feedback.fast.gate.result, 'Pass');
            assert.equal(input.feedback.full.gate.result, 'Fail');
          }
          const fingers = project === 'advice' ? { direct: 25, buffered: 25, split: 15 }[key] :
            project === 'eco' ? { direct: 24, buffered: 20, split: 12 }[key] :
            { direct: identity.turn === 1 ? 25 : 20, buffered: 16, split: 10 }[key];
          const sizing = options.outputSchema.properties.proposal.anyOf[0].properties;
          assert.deepEqual(sizing.topology_class.enum, [key]);
          assert.equal(sizing.fingers.maximum, input.strategy.forbidden_space.fingers.above);
          assert.equal(sizing.spacing_nm.minimum, input.strategy.forbidden_space.spacing_nm.below);
          reply = { proposal: expected === 'exhausted' && project === 'failed' ? { topology_class: key, infeasible_report: '打切り' }
            : { topology_class: key, fingers, spacing_nm: 100, assumptions: '固定負荷', compromise: '面積', handoff_risk: '配線' } };
        } else if (options.prismMode === 'edv_distill') {
          const item = input.facts.evidence.W_frontend;
          reply = { deltas: [{ id: 'guard', op: 'ADD', scope: 'W_frontend', target: null, action: 'ff で電流を再確認',
            valid_while: item.scope_sha256, ttl_epochs: 1, evidence_refs: [item.receipt_sha256] }] };
        } else if (options.prismMode === 'edv_verify') {
          reply = { votes: [{ id: 'guard', reason: '検証用', unsupported_causality: false,
            overgeneralization: false, not_actionable: false, duplicate_or_conflict: false }] };
        } else if (options.role === 'prism-architect' && input.audit) {
          assert.ok(!input.proof);
          if (project === 'advice') {
            assert.equal(input.route, 'trial_advice');
            assert.equal(input.level, null);
            assert.equal(input.audit.candidates.direct.signal.deficit.i_tx_ua, 5);
            assert.notEqual(input.audit.candidates.direct.commit_sha, launch);
          } else {
            assert.ok(input.audit.flags.length);
            assert.equal(input.level, project === 'eco' ? 1 : 3);
          }
          assert.equal(input.trigger, project === 'forecast' ? 'atomic_pass' : 'search_exhausted');
          reply = { donor: project === 'eco' ? 'W_qualifier' : null, reason: '測定済み余剰を確認' };
        } else if (options.role === 'prism-architect') {
          reply = { decision: '保持', rejected_alternative: '高電流案', handoff_risk: '配線容量' };
        } else {
          reply = { verdict: expected === 'vetoed' ? 'VETO' : 'WARN', axes: { cross_block_coupling: '負荷', transient_modes: '起動',
            corner_statistics: '分散', fidelity_gaps: '寄生', tb_integrity: '固定' },
            falsification_scenarios: ['低電源', '高温', '同時起動'], unverified_blind_spots: ['結合'], assertion_candidate: '遅延上限' };
        }
        assert.ok(Value.Check(options.outputSchema, reply));
        return reply;
      },
    }, { replay: async () => undefined, complete: async () => {} }, { cwd, runId: `local-test-${idx}`, signal }, reg);
    const script = readFileSync(join(cwd, 'workflows', `${wrapper}.js`), 'utf8');
    const refine = wrapper === 'refine-block';
    const args = refine ? { node: 'W_frontend', base: ['failed', 'eco', 'advice'].includes(project) ? git(cwd, 'rev-parse', 'HEAD^') : launch } : { epoch: 1 };
    const { report, archive } = await runWorkflow(script, args, bridge, signal).result;
    assert.equal(report.status ?? report.result, expected);
    assert.equal(calls.length, count);
    assert.equal(report.can_promote, false);
    if (refine) {
      assert.ok(archive.stage1);
      assert.equal(trees.size, expected === 'Pass' ? 1 : 4);
      if (['forecast', 'eco', 'advice'].includes(project)) {
        assert.ok(archive.budget && archive.budgetProposal);
        assert.equal(archive.budget.sha256, report.eco_event.audit_sha256);
        assert.equal(report.eco_event.human_review_required, project !== 'eco');
        assert.equal(!!archive.eco, project === 'eco');
        assert.equal(!!archive.ecoPreview, project === 'eco');
        assert.equal(!!archive.escalation, project !== 'eco');
        assert.equal(archive.replan, undefined);
      }
      if (expected !== 'Pass') {
        assert.ok(archive.selection && archive.lanes && archive.charter);
        assert.equal(archive.context.sha256, report.context_sha256);
        assert.equal(archive.charter.sha256, report.charter_sha256);
        assert.equal(archive.facts.sha256, report.selection_sha256);
        for (const [key, ref] of Object.entries(archive.lanes)) assert.equal(ref.sha256, report.facts.lanes[key]);
        assert.equal(new Set(handles.values()).size, 3);
        if (expected === 'exhausted') assert.ok(archive.replan || archive.eco || archive.escalation);
        else assert.ok(archive.audit);
        if (expected === 'mock_recommendation') {
          assert.equal(report.winner.topology_class, 'split');
          assert.ok(archive.candidates && archive['review_manifest.md']);
        } else {
          assert.equal(report.winner, null);
          assert.equal(archive.candidates, undefined);
        }
      }
    } else {
      assert.equal(report.can_checkpoint || report.can_transition || report.can_tapeout, false);
      assert.ok(archive['MachineFacts.json'] && archive['ReviewManifest.json']);
      if (wrapper !== 'distill-epoch') assert.ok(archive['review_manifest.md']);
      if (wrapper === 'phase0-skeleton') {
        assert.ok(archive['WalkingSkeleton.html']);
        assert.equal(archive['HG1Submission.json'].sha256, report.submission_sha256);
      }
      if (project === 'measured' && wrapper === 'tapeout-gate') assert.ok(archive['W_frontend.html'] && archive['W_qualifier.html']);
      assert.equal(report.visuals, undefined);
      if (project === 'measured') assert.equal(report.knowledge.packet.deltas[0].id, 'guard');
    }
    assert.equal(git(cwd, 'show-ref'), refs);
    for (const dir of [cwd, ...trees.values()]) {
      assert.equal(git(dir, 'rev-parse', 'HEAD'), launch);
      assert.equal(git(dir, 'status', '--porcelain'), '');
    }
    return [project, wrapper, expected, calls];
  };
  const results = new Array(scenarios.length);
  const byProject = new Map();
  scenarios.forEach((item, idx) => {
    const group = byProject.get(item[0]) ?? [];
    group.push([item, idx]);
    byProject.set(item[0], group);
  });
  // Schedule largest project buckets first (LPT) so different Git repos run in parallel with zero lock contention.
  const buckets = [...byProject.values()].sort((a, b) => b.length - a.length);
  let nextBucket = 0;
  const workerCount = Math.min(4, buckets.length);
  await Promise.all(Array.from({ length: workerCount }, async () => {
    while (nextBucket < buckets.length) {
      const bucket = buckets[nextBucket++];
      for (const [item, idx] of bucket) {
        results[idx] = await runScenario(item, idx);
      }
    }
  }));
  for (const row of results) console.log(...row);
  // The host begins a fresh registry and owns the whole foreground run through session_shutdown.
  const {foreground} = await import('./foreground.mjs');
  const root = join(temp, 'failed');
  const git = (...args) => execFileSync('git', args, {cwd: root, encoding: 'utf8'});
  const before = git('show-ref');
  await foreground(temp, root);
  assert.equal(git('show-ref'), before);
  assert.equal(git('status', '--porcelain'), '');
} finally {
  rmSync(temp, { recursive: true, force: true });
}
