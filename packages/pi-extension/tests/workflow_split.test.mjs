// W4-F2b: chip and mock refinement live in separate modules, and one chip search always counts its trials in one ledger.
// Git and the `prism` CLI oracle are real and run on disposable chip repositories. Only model replies are scripted.
import test, { after, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

await import('./worker-fixture.mjs');
const { prismRefineBlock } = await import('../functions/prismRefineBlock.ts');

const FUNCTIONS = new URL('../functions/', import.meta.url);
const source = name => readFileSync(new URL(name, FUNCTIONS), 'utf8');
const importsOf = name => [...source(name).matchAll(/(?:from|import\()\s*['"]\.\/(\w+\.ts)['"]/g)].map(match => match[1]);

const home = process.cwd();
const root = realpathSync(mkdtempSync(join(tmpdir(), 'prism-workflow-split-')));
const KEYS = ['PRISM_MODE', 'PRISM_CLI', 'PRISM_CI_SHA', 'PRISM_STATE_DIR', 'PRISM_FREEZE_ATTESTATION', 'TMPDIR'];
const saved = Object.fromEntries(KEYS.map(key => [key, process.env[key]]));
const localCli = fileURLToPath(new URL('../../prism-cli/.venv/bin/prism', import.meta.url));
const CLI = [localCli, saved.PRISM_CLI, '/tmp/prism-s01-venv/bin/prism'].find(path => path && existsSync(path));
const chip = join(root, 'chip');
const tmp = join(root, 'tmp');
const RTL = 'workspace/cells/W_digital/rtl.v';
const NOTES = 'workspace/cells/W_digital/notes.v';
const DESIGN = 'workspace/cells/W_digital/design.json';
const ARCHITECT = 'google-ai-ultra/gemini-4-carbon:high';
const REVIEWER = 'openai-codex/gpt-6.3-astra:high';

const git = (...args) => execFileSync('git', args, {
  cwd: chip,
  encoding: 'utf8',
  env: {
    ...process.env,
    GIT_AUTHOR_NAME: 'PRISM Test', GIT_AUTHOR_EMAIL: 'test@example.invalid',
    GIT_COMMITTER_NAME: 'PRISM Test', GIT_COMMITTER_EMAIL: 'test@example.invalid',
  },
}).trim();

/** One Work whose oracle passes only when three different files are fixed. Frozen limits: 4 oracle trials. */
function createChip() {
  const scope = [RTL, NOTES, DESIGN];
  const files = {
    'prism.json': JSON.stringify({
      schema: 'prism.project/v1', mode: 'chip', ci_sha: 'b'.repeat(40),
      models: { 'prism-architect': ARCHITECT, 'prism-builder': ARCHITECT, 'prism-reviewer': REVIEWER },
    }),
    'governance/dag.yaml': `schema: prism.dag/v1
nodes:
  - {id: C_if, kind: Contract, ports: [spec]}
  - {id: C_budget, kind: Contract, ports: [W_digital, total]}
  - {id: G1_walking_skeleton, kind: Integration, ports: [skeleton]}
  - id: W_digital
    kind: Work
    level: L2
    ports: [rtl, budget]
    write_scope: [${scope.join(', ')}]
  - {id: A_budget_check, kind: Check, ports: [verdict]}
  - {id: I_top, kind: Integration, ports: [top]}
edges:
  - {from: C_if, to: G1_walking_skeleton, kind: bind, port: spec}
  - {from: G1_walking_skeleton, to: W_digital, kind: unlock, requires: Frozen}
  - {from: C_if, to: W_digital, kind: bind, port: spec}
  - {from: C_budget, to: W_digital, kind: bind, port: W_digital}
  - {from: W_digital, to: A_budget_check, kind: bind, port: budget}
  - {from: C_budget, to: A_budget_check, kind: bind, port: total}
  - {from: W_digital, to: I_top, kind: bind, port: rtl}
  - {from: A_budget_check, to: I_top, kind: unlock, requires: Pass}
`,
    'governance/budget.yaml': `schema: prism.budget/v1
epoch: 1
total: {area_um2: 50000, idd_ua: 500}
reserve: {area_um2: 10000, idd_ua: 100}
allocations:
  W_digital: {area_um2: 30000, idd_ua: 300}
estimates:
  W_digital: {area_um2: 15000, idd_ua: 100}
rules: {area_um2: Sum, idd_ua: Sum}
`,
    'governance/plan.json': JSON.stringify({
      schema: 'prism.development-plan/v1',
      epoch: 1,
      dag: { work_nodes: ['W_digital'], integration_nodes: ['I_top'] },
      atomic_gates: {
        W_digital: {
          oracle_cmd: 'verify/run_work.py', recipe: 'dig-rtl/v1', testbench: 'verify/run_work.py', corners: ['tt'],
          required_checks: ['func_tb'], budget_axes: ['area_um2', 'idd_ua'],
        },
      },
      subagent_tasks: {
        W_digital: {
          write_scope: scope, architect: 'prism-architect', builder: 'prism-builder', reviewer: 'prism-reviewer',
          max_attempts: 4, escalation: 'human_hg1',
        },
      },
      compute_budget: {
        billing_mode: 'subscription', hard_cap_usd_cents: 0, max_tokens: 500000, max_cpu_minutes: 120,
        reserve_pct: 15, warn_pct: 70, stop_pct: 85,
      },
      abort_policy: { stagnation_limit: 8, physical_impossibility_pct: 30, max_oracle_failures: 2 },
    }),
    'governance/contract.json': JSON.stringify({
      schema: 'prism.contract/v1', chip_name: 'split-chip', pdk: 'generic-demo', must: { max_area_um2: 50000, max_idd_ua: 500 },
    }),
    'verify/run_work.py': `import hashlib, json
from pathlib import Path
rtl, notes = (Path(p).read_text() for p in ("${RTL}", "${NOTES}"))
ok = "module fixed" in rtl and "REFINED" in notes and json.loads(Path("${DESIGN}").read_text())["ok"]
print(json.dumps({"schema": "prism.work-measurement/v1", "work": "W_digital", "recipe": "dig-rtl/v1", "corners": ["tt"],
  "checks": {"func_tb": "Pass" if ok else "Fail"}, "metrics": {"gate_count": 32},
  "budget_usage": {"area_um2": 12000, "idd_ua": 80}, "artifacts": {"dut": hashlib.sha256(rtl.encode()).hexdigest()},
  "published_ports": {"rtl": {"pins": 4}}}))
`,
    [RTL]: 'module broken(); endmodule\n',
    [NOTES]: '// todo\n',
    [DESIGN]: '{"ok": false}\n',
  };
  for (const [path, body] of Object.entries(files)) {
    mkdirSync(dirname(join(chip, path)), { recursive: true });
    writeFileSync(join(chip, path), body);
  }
  git('init', '-q', '-b', 'main');
  git('add', '.');
  git('commit', '-q', '-m', 'init');
  return git('rev-parse', 'HEAD');
}

let head;
beforeEach(() => {
  process.chdir(home);
  rmSync(root, { recursive: true, force: true });
  for (const dir of [chip, tmp, join(root, 'state')]) mkdirSync(dir, { recursive: true });
  delete process.env.PRISM_FREEZE_ATTESTATION;
  Object.assign(process.env, {
    PRISM_MODE: 'chip', PRISM_CLI: CLI ?? '/usr/bin/prism', PRISM_CI_SHA: 'b'.repeat(40), PRISM_STATE_DIR: join(root, 'state'), TMPDIR: tmp,
  });
  head = createChip();
  process.chdir(chip);
});

after(() => {
  process.chdir(home);
  rmSync(root, { recursive: true, force: true });
  for (const key of KEYS) {
    if (saved[key] === undefined) delete process.env[key];
    else process.env[key] = saved[key];
  }
});

const patch = (path, content) => ({ work: 'W_digital', files: [{ path, content }], rationale: `edit ${path}` });
const stillBroken = turn => patch(RTL, `module broken_${turn}(); endmodule\n`);
const FIXES = [patch(RTL, 'module fixed(); endmodule\n'), patch(NOTES, '// REFINED\n'), patch(DESIGN, '{"ok": true}\n')];

/**
 * Host mock. `journal` replays completed shell calls by position, as the workflow host does for a resumed or retried run.
 */
function host(builder, journal = []) {
  const log = { oracle: [], builder: 0, reviewer: 0, journal: [...journal] };
  let position = 0;
  const run = (cmd, opts) => {
    try {
      const stdout = execFileSync('/bin/bash', ['-c', cmd], {
        cwd: chip, encoding: 'utf8', env: { ...process.env, ...opts?.env }, stdio: ['ignore', 'pipe', 'pipe'],
      });
      return { exitCode: 0, stdout, stderr: '' };
    } catch (err) {
      return { exitCode: err.status ?? 1, stdout: String(err.stdout ?? ''), stderr: String(err.stderr ?? '') };
    }
  };
  const ctx = {
    run: { runId: 'split', signal: new AbortController().signal },
    phase() {},
    async evidence(data) {
      return { sha256: createHash('sha256').update(JSON.stringify(data)).digest('hex') };
    },
    async shell(cmd, opts) {
      const index = position++;
      const replayed = index < journal.length;
      const result = replayed ? journal[index] : run(cmd, opts);
      log.journal[index] = result;
      if (cmd.includes('oracle-work')) {
        const doc = JSON.parse(result.stdout);
        log.oracle.push({ replayed, exitCode: result.exitCode, index: doc.trial_index, error: doc.error, ledger: opts.env.PRISM_TRIAL_LEDGER });
      }
      return result;
    },
    async agent(prompt, options) {
      if (options.role === 'prism-builder') return builder(++log.builder);
      log.reviewer += 1;
      return {
        schema: 'prism.work-audit/v1', work: 'W_digital', candidate_commit: /candidate commit "([a-f0-9]{40})"/.exec(prompt)[1],
        reviewer_model: 'self/reported', verdict: 'PASS', failure_scenarios: ['Congestion'], blind_spot: 'Only tt', assertion: 'Passes',
        rationale: 'Clean',
      };
    },
  };
  return { log, ctx, run: args => prismRefineBlock.run({ node: 'W_digital', base: head, dry_run_unfrozen: true, ...args }, ctx) };
}

function progress() {
  const chips = join(root, 'state/chips');
  return JSON.parse(readFileSync(join(chips, readdirSync(chips)[0], 'progress.json'), 'utf8'));
}

const real = { skip: !CLI && 'no prism CLI' };

test('chip refinement never reaches the mock module, and the router only dispatches', () => {
  assert.deepEqual(importsOf('prismRefineBlock.ts').sort(), ['chipRefineBlock.ts', 'cli.ts', 'mockRefineBlock.ts']);
  const seen = new Set();
  const visit = name => {
    if (seen.has(name)) return;
    seen.add(name);
    importsOf(name).forEach(visit);
  };
  visit('chipRefineBlock.ts');
  assert.ok(!seen.has('mockRefineBlock.ts') && !seen.has('prismRefineBlock.ts'), [...seen].join(', '));
  assert.ok(!source('chipRefineBlock.ts').includes('mockRefineBlock'));
  assert.ok(!importsOf('mockRefineBlock.ts').some(name => ['chipRefineBlock.ts', 'prismRefineBlock.ts'].includes(name)));
  assert.ok(source('prismRefineBlock.ts').trimEnd().split('\n').length <= 250);
});

test('the registered workflow contract is unchanged by the split', () => {
  const { description, input, output } = prismRefineBlock;
  assert.equal(createHash('sha256').update(JSON.stringify({ description, input, output })).digest('hex'), '97a02f8b5603efb1d3668ddda9e715041ec0dec7ba9c163aecc0a9cedfb34307');
});

test('no part asks a human for approval or names a PDK', () => {
  const recipes = new URL('../../../toolchains/recipes/pdk/', import.meta.url);
  const tokens = new Set(['sky130', 'sg13g2', 'sg13cmos5l', 'gf180mcu', 'ihp-', 'ihp_']);
  for (const file of readdirSync(recipes).filter(name => name.endsWith('.json'))) {
    const recipe = JSON.parse(readFileSync(new URL(file, recipes), 'utf8'));
    for (const id of [recipe.id, ...(recipe.supported_ids ?? [])]) if (id) tokens.add(String(id).toLowerCase());
  }
  for (const name of ['prismRefineBlock.ts', 'chipRefineBlock.ts', 'mockRefineBlock.ts']) {
    assert.ok(!source(name).includes('checkpoint('), name);
    for (const token of tokens) assert.ok(!source(name).toLowerCase().includes(token), `${name}: ${token}`);
  }
});

test('each mode rejects the input of the other, and a chip failure never falls back to mock', async () => {
  const chipOnly = host(() => assert.fail('no inference expected'));
  await assert.rejects(prismRefineBlock.run({ node: 'W_digital', base: head }, chipOnly.ctx), /requires repo_id/);
  process.env.PRISM_MODE = 'mock';
  await assert.rejects(chipOnly.run({}), /Invalid Work input/);
  process.env.PRISM_MODE = 'undine';
  Object.assign(process.env, { PRISM_ENGINE_ROOT: '/ext/engine', PRISM_ENGINE_SHA: 'c'.repeat(40) });
  try {
    await assert.rejects(prismRefineBlock.run({ node: 'W_digital', base: head }, chipOnly.ctx), /unavailable in this project mode/);
  } finally {
    delete process.env.PRISM_ENGINE_ROOT;
    delete process.env.PRISM_ENGINE_SHA;
  }
  assert.equal(chipOnly.log.journal.length, 0, 'every rejection happens before the first command');
});

test('F3 #5: without trial_ledger one search still counts 1, 2, 3, 4 and stops before the fifth trial', real, async () => {
  const { log, run } = host(stillBroken);
  const { report } = await run({ max_attempts: 4 });
  assert.deepEqual(log.oracle.map(call => call.index), [1, 2, 3, 4, undefined]);
  assert.match(log.oracle[4].error, /compute_budget_exceeded:attempts \(5 > 4\)/);
  assert.deepEqual([report.status, report.attempts, log.reviewer], ['budget_stopped', 4, 0]);
  assert.match(report.budget_stop_reason, /attempts \(5 > 4\)/);
  assert.deepEqual([report.can_promote, report.can_checkpoint], [false, false]);
  assert.equal(progress().status, 'BUDGET_STOPPED');

  // One external ledger per search, removed afterwards; the chip repository stays untouched.
  const ledgers = new Set(log.oracle.map(call => call.ledger));
  assert.equal(ledgers.size, 1);
  assert.ok([...ledgers][0].startsWith(join(tmp, 'prism-refine-trials.')));
  assert.deepEqual(readdirSync(tmp), []);
  assert.deepEqual([git('status', '--porcelain'), git('rev-parse', 'HEAD')], ['', head]);

  // A second search is a new session and starts its own count.
  const second = host(stillBroken);
  await second.run({ max_attempts: 1 });
  assert.deepEqual(second.log.oracle.map(call => call.index), [1, 2]);
  assert.notEqual(second.log.oracle[0].ledger, log.oracle[0].ledger);
});

test('an explicit trial_ledger is used as given and kept', real, async () => {
  const ledger = join(root, 'trials.jsonl');
  const { log, run } = host(stillBroken);
  await run({ max_attempts: 1, trial_ledger: ledger });
  assert.deepEqual(log.oracle.map(call => [call.index, call.ledger]), [[1, ledger], [2, ledger]]);
  assert.equal(readFileSync(ledger, 'utf8').trim().split('\n').length, 2);
  assert.ok(!log.journal.some(result => result.stdout.includes('prism-refine-trials')));
});

test('three cumulative trials keep commit_range and winning_tree_sha', real, async () => {
  const { log, run } = host(turn => FIXES[turn - 1]);
  const { report } = await run({});
  assert.deepEqual([report.status, report.attempts, log.reviewer], ['chip_recommendation', 3, 1]);
  assert.equal(new Set(report.trial_commits).size, 3);
  assert.equal(report.commit_range, `${head}..${report.candidate_commit}`);
  assert.equal(report.apply_hint, `git cherry-pick ${head}..${report.candidate_commit}`);
  assert.equal(report.winning_tree_sha, git('rev-parse', `${report.candidate_commit}^{tree}`));
  assert.equal(report.audit.reviewer_model, REVIEWER);
  git('cherry-pick', `${head}..${report.candidate_commit}`);
  assert.equal(git('rev-parse', 'HEAD^{tree}'), report.winning_tree_sha);
  assert.deepEqual(readdirSync(tmp), []);
});

test('REG-02: a crash records FAILED, and the retried run continues the same count', real, async () => {
  const crashing = host(turn => {
    if (turn === 3) throw new Error('simulated builder crash');
    return stillBroken(turn);
  });
  await assert.rejects(crashing.run({ max_attempts: 4 }), /simulated builder crash/);
  const failed = progress();
  assert.deepEqual([failed.status, failed.commit_sha, failed.attempt], ['FAILED', head, 3]);
  assert.deepEqual(crashing.log.oracle.map(call => call.index), [1, 2, 3]);
  assert.equal(readdirSync(tmp).length, 1, 'the ledger must survive for a resume or retry');

  const retried = host(stillBroken, crashing.log.journal);
  const { report } = await retried.run({ max_attempts: 4 });
  assert.deepEqual(retried.log.oracle.map(call => [call.replayed, call.index]), [
    [true, 1], [true, 2], [true, 3], [false, 4], [false, undefined],
  ]);
  assert.equal(report.status, 'budget_stopped');
  assert.deepEqual(readdirSync(tmp), []);
});

test('a retried run whose temporary ledger is gone stops instead of counting from 1 again', real, async () => {
  const crashing = host(() => {
    throw new Error('simulated builder crash');
  });
  await assert.rejects(crashing.run({}), /simulated builder crash/);
  for (const dir of readdirSync(tmp)) rmSync(join(tmp, dir), { recursive: true });
  await assert.rejects(host(stillBroken, crashing.log.journal).run({}), /lost its history \(trial 1 after trial 1\)/);
  assert.equal(progress().status, 'FAILED');
});

test('a temporary directory inside the chip repository is refused before any oracle runs', real, async () => {
  process.env.TMPDIR = chip;
  const { log, run } = host(stillBroken);
  await assert.rejects(run({}), /temporary trial_ledger \(TMPDIR\) must be outside the chip repository/);
  assert.equal(log.oracle.length, 0);
  assert.ok(!readdirSync(chip).some(name => name.startsWith('prism-refine-trials')), 'no directory may stay in the chip');
  assert.equal(progress().status, 'FAILED');
});
