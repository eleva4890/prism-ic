// W1-L3 E2E (Pi side): P1-02 three-trial cumulative refine + base-drift
// rejection, and REG-02 progress hygiene on terminal/exception paths.
//
// Only model responses are simulated (scripted prism-builder /
// prism-reviewer handlers). Git, the real `prism` CLI oracle, cumulative
// trial commits and progress persistence all run through the real code
// against synthetic disposable chip repos under the OS temp dir.
import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';

// Stub Worker host before importing workflow modules (mirrors chipRefineBlock.test.mjs).
await import('./worker-fixture.mjs');
const { prismRefineBlock } = await import('../functions/prismRefineBlock.ts');

const ZERO_SHA = '0'.repeat(40);
const RTL = 'workspace/cells/W_digital/rtl/sar_ctrl.v';
const NOTES = 'workspace/cells/W_digital/rtl/notes.v';
const DESIGN = 'workspace/cells/W_digital/design.json';

function resolveRealPrismCli() {
  const localVenv = resolve(new URL('../../prism-cli/.venv/bin/prism', import.meta.url).pathname);
  const candidates = [
    existsSync(localVenv) ? localVenv : null,
    process.env.PRISM_CLI,
    '/tmp/prism-s01-venv/bin/prism',
  ].filter(Boolean);
  for (const cand of candidates) {
    try {
      execFileSync(cand, ['--help'], { stdio: 'ignore', timeout: 5000 });
      return cand;
    } catch { /* try next */ }
  }
  throw new Error('No working prism CLI found (looked at repo .venv, $PRISM_CLI, /tmp venv)');
}

function runGit(cwd, args) {
  return execFileSync('git', args, {
    cwd,
    encoding: 'utf8',
    env: {
      ...process.env,
      GIT_AUTHOR_NAME: 'PRISM Test',
      GIT_AUTHOR_EMAIL: 'test@example.invalid',
      GIT_COMMITTER_NAME: 'PRISM Test',
      GIT_COMMITTER_EMAIL: 'test@example.invalid',
    },
  }).trim();
}

function writeTree(root, files) {
  for (const [rel, body] of Object.entries(files)) {
    const p = join(root, rel);
    mkdirSync(dirname(p), { recursive: true });
    writeFileSync(p, body, 'utf8');
  }
}

// Chip repo whose oracle only passes when THREE distinct write_scope files
// are all fixed, so a builder that fixes one file per trial needs exactly
// three cumulative trials (P1-02).
function createChipRepo(root) {
  const dagYaml = `schema: prism.dag/v1
nodes:
  - id: C_if
    kind: Contract
    ports: [spec]
  - id: C_budget
    kind: Contract
    ports: [W_digital, total]
  - id: G1_walking_skeleton
    kind: Integration
    ports: [skeleton]
  - id: W_digital
    kind: Work
    level: L2
    ports: [rtl, budget]
    write_scope:
      - ${RTL}
      - ${NOTES}
      - ${DESIGN}
  - id: A_budget_check
    kind: Check
    ports: [verdict]
  - id: I_top
    kind: Integration
    ports: [top]
edges:
  - {from: C_if, to: G1_walking_skeleton, kind: bind, port: spec}
  - {from: G1_walking_skeleton, to: W_digital, kind: unlock, requires: Frozen}
  - {from: C_if, to: W_digital, kind: bind, port: spec}
  - {from: C_budget, to: W_digital, kind: bind, port: W_digital}
  - {from: W_digital, to: A_budget_check, kind: bind, port: budget}
  - {from: C_budget, to: A_budget_check, kind: bind, port: total}
  - {from: W_digital, to: I_top, kind: bind, port: rtl}
  - {from: A_budget_check, to: I_top, kind: unlock, requires: Pass}
`;
  const budgetYaml = `schema: prism.budget/v1
epoch: 1
total:
  area_um2: 50000
  idd_ua: 500
reserve:
  area_um2: 10000
  idd_ua: 100
allocations:
  W_digital:
    area_um2: 30000
    idd_ua: 300
estimates:
  W_digital:
    area_um2: 15000
    idd_ua: 100
rules:
  area_um2: Sum
  idd_ua: Sum
`;
  const planDoc = {
    schema: 'prism.development-plan/v1',
    epoch: 1,
    dag: { work_nodes: ['W_digital'], integration_nodes: ['I_top'] },
    atomic_gates: {
      W_digital: {
        oracle_cmd: 'verify/run_work.py',
        recipe: 'dig-rtl/v1',
        testbench: 'verify/run_work.py',
        corners: ['tt'],
        required_checks: ['func_tb', 'drc_clean'],
        budget_axes: ['area_um2', 'idd_ua'],
      },
    },
    subagent_tasks: {
      W_digital: {
        write_scope: [RTL, NOTES, DESIGN],
        architect: 'prism-architect',
        builder: 'prism-builder',
        reviewer: 'prism-reviewer',
        max_attempts: 4,
        escalation: 'human_hg1',
      },
    },
    compute_budget: {
      billing_mode: 'subscription',
      hard_cap_usd_cents: 0,
      max_tokens: 500000,
      max_cpu_minutes: 120,
      reserve_pct: 15,
      warn_pct: 70,
      stop_pct: 85,
    },
    abort_policy: {
      stagnation_limit: 4,
      physical_impossibility_pct: 30,
      max_oracle_failures: 2,
    },
  };
  const prismDoc = {
    schema: 'prism.project/v1',
    mode: 'chip',
    ci_sha: 'b'.repeat(40),
    models: {
      'prism-architect': 'google-ai-ultra/gemini-4-carbon:high',
      'prism-builder': 'google-ai-ultra/gemini-helium:medium',
      'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
    },
  };
  const runWorkPy = `import hashlib, json
from pathlib import Path
rtl = Path("${RTL}").read_text(encoding="utf-8")
notes = Path("${NOTES}").read_text(encoding="utf-8")
cfg = json.loads(Path("${DESIGN}").read_text(encoding="utf-8"))
ok = ("module sar_ctrl" in rtl) and (cfg.get("ok") is True) and ("REFINED-MARKER" in notes)
sha = hashlib.sha256(rtl.encode("utf-8")).hexdigest()
out = {
  "schema": "prism.work-measurement/v1",
  "work": "W_digital",
  "recipe": "dig-rtl/v1",
  "corners": ["tt"],
  "checks": {"func_tb": "Pass" if ok else "Fail", "drc_clean": "Pass" if ok else "Fail"},
  "metrics": {"gate_count": 32},
  "budget_usage": {"area_um2": int(cfg.get("area_um2", 12000)), "idd_ua": int(cfg.get("idd_ua", 80))},
  "artifacts": {"dut": sha},
  "published_ports": {"rtl": {"pins": 4}}
}
print(json.dumps(out))
`;
  runGit(root, ['init', '-b', 'main']);
  writeTree(root, {
    'prism.json': JSON.stringify(prismDoc, null, 2) + '\n',
    'governance/dag.yaml': dagYaml,
    'governance/budget.yaml': budgetYaml,
    'governance/plan.json': JSON.stringify(planDoc, null, 2) + '\n',
    'governance/contract.json': JSON.stringify({
      schema: 'prism.contract/v1', chip_name: 'l3-e2e-chip', pdk: 'generic-demo',
      must: { max_area_um2: 50000, max_idd_ua: 500 },
    }, null, 2) + '\n',
    'verify/run_work.py': runWorkPy,
    [RTL]: 'module broken(); endmodule\n',
    [NOTES]: '// unrefined notes\n',
    [DESIGN]: JSON.stringify({ ok: false, area_um2: 12000, idd_ua: 80 }) + '\n',
  });
  runGit(root, ['add', '.']);
  runGit(root, ['commit', '-m', 'init l3 e2e chip repo']);
  return runGit(root, ['rev-parse', 'HEAD']);
}

function makeShellCtx(cwd, agentHandler) {
  const archived = [];
  const ctx = {
    phase() { /* recorded by host in real runs; no-op here */ },
    async shell(cmd, opts = {}) {
      try {
        const stdout = execFileSync('/bin/bash', ['-lc', cmd], {
          cwd,
          encoding: 'utf8',
          env: { ...process.env, ...(opts.env || {}) },
          timeout: opts.timeoutMs || 60000,
          stdio: ['ignore', 'pipe', 'pipe'],
        });
        return { exitCode: 0, stdout, stderr: '' };
      } catch (err) {
        return {
          exitCode: typeof err.status === 'number' ? err.status : 1,
          stdout: typeof err.stdout === 'string' ? err.stdout : String(err.stdout || ''),
          stderr: typeof err.stderr === 'string' ? err.stderr : String(err.stderr || ''),
        };
      }
    },
    async evidence(data) {
      const bytes = typeof data === 'string' ? data : JSON.stringify(data);
      const sha256 = createHash('sha256').update(bytes, 'utf8').digest('hex');
      archived.push({ sha256, data });
      return { ref: `ev-${archived.length}`, sha256 };
    },
    async agent(prompt, options) {
      return agentHandler(prompt, options);
    },
    run: { signal: new AbortController().signal, sessionId: `test-l3-${Math.random().toString(36).slice(2)}` },
  };
  return { ctx, archived };
}

function reviewerPass(prompt) {
  const m = /candidate commit "([a-f0-9]{40})"/.exec(prompt);
  assert.ok(m, 'Reviewer prompt must include candidate commit SHA');
  return {
    schema: 'prism.work-audit/v1',
    work: 'W_digital',
    candidate_commit: m[1],
    reviewer_model: 'openai-codex/gpt-6.3-astra:high',
    verdict: 'PASS',
    failure_scenarios: ['Routing congestion at higher density'],
    blind_spot: 'Only tt corner swept in synthetic oracle',
    assertion: 'All func_tb and drc_clean checks pass within budget',
    rationale: 'Cumulative three-file patch satisfies frozen oracle',
  };
}

// Builder script: fix exactly one distinct file per trial.
function threeFileBuilder(state) {
  return (prompt, options) => {
    if (options.role === 'prism-reviewer') return reviewerPass(prompt);
    assert.equal(options.role, 'prism-builder');
    state.turn++;
    if (state.turn === 1) {
      return { work: 'W_digital', files: [{ path: RTL, content: 'module sar_ctrl(); endmodule\n' }], rationale: 'Trial 1: fix RTL only' };
    }
    if (state.turn === 2) {
      return { work: 'W_digital', files: [{ path: NOTES, content: '// REFINED-MARKER\n' }], rationale: 'Trial 2: fix notes only' };
    }
    return {
      work: 'W_digital',
      files: [{ path: DESIGN, content: JSON.stringify({ ok: true, area_um2: 12000, idd_ua: 80 }) + '\n' }],
      rationale: 'Trial 3: enable ok flag',
    };
  };
}

function setupEnv(t, baseDir) {
  const prevEnv = {
    PRISM_MODE: process.env.PRISM_MODE,
    PRISM_CLI: process.env.PRISM_CLI,
    PRISM_CI_SHA: process.env.PRISM_CI_SHA,
    PRISM_STATE_DIR: process.env.PRISM_STATE_DIR,
  };
  const prevCwd = process.cwd();
  const stateDir = join(baseDir, 'state');
  mkdirSync(stateDir, { recursive: true });
  process.env.PRISM_MODE = 'chip';
  process.env.PRISM_CLI = resolveRealPrismCli();
  process.env.PRISM_CI_SHA = 'b'.repeat(40);
  process.env.PRISM_STATE_DIR = stateDir;
  t.after(() => {
    process.chdir(prevCwd);
    for (const [k, v] of Object.entries(prevEnv)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
    rmSync(baseDir, { recursive: true, force: true });
  });
  return stateDir;
}

function readProgress(stateDir) {
  const chipsDir = join(stateDir, 'chips');
  assert.ok(existsSync(chipsDir), 'progress state dir must exist');
  const slug = readdirSync(chipsDir)[0];
  assert.ok(slug, 'a persisted progress.json must exist');
  const report = JSON.parse(readFileSync(join(chipsDir, slug, 'progress.json'), 'utf8'));
  const projection = execFileSync('python3', ['-c', [
    'import json, sys',
    'sys.path.insert(0, sys.argv[1])',
    'from prism_runtime.dashboard_view import project',
    'print(json.dumps(project("chip", json.load(sys.stdin))))',
  ].join('\n'), new URL('../../prism-cli/', import.meta.url).pathname], { input: JSON.stringify(report) });
  const view = JSON.parse(projection);
  assert.equal(view.states.work, report.status);
  assert.equal(view.work[report.work_node], report.work[report.work_node]);
  if (report.status.startsWith('BUDGET_')) assert.equal(view.states.budget, report.status);
  return report;
}

test('P1-02: three cumulative single-file trials produce range/cherry-pick/tree and reproduce winning tree', async t => {
  const baseDir = mkdtempSync(join(tmpdir(), 'prism-l3-p102-'));
  const stateDir = setupEnv(t, baseDir);
  void stateDir;
  const repo = join(baseDir, 'chip');
  mkdirSync(repo, { recursive: true });
  const head = createChipRepo(repo);
  process.chdir(repo);

  const state = { turn: 0 };
  const { ctx } = makeShellCtx(repo, threeFileBuilder(state));
  const ledger = join(baseDir, 'trials.jsonl');
  const out = await prismRefineBlock.run(
    { node: 'W_digital', base: head, dry_run_unfrozen: true, trial_ledger: ledger },
    ctx,
  );

  assert.equal(out.report.status, 'chip_recommendation');
  assert.equal(out.report.attempts, 3);
  assert.equal(state.turn, 3);
  assert.equal(out.report.start_commit, head);
  assert.equal(out.report.trial_commits.length, 3);
  assert.equal(new Set(out.report.trial_commits).size, 3, 'trial commits must be distinct');
  assert.equal(out.report.trial_commits[2], out.report.candidate_commit);
  assert.equal(out.report.commit_range, `${head}..${out.report.candidate_commit}`);
  assert.equal(out.report.apply_hint, `git cherry-pick ${head}..${out.report.candidate_commit}`);
  assert.match(out.report.winning_tree_sha, /^[a-f0-9]{40}$/);
  assert.equal(out.report.can_promote, false);
  assert.equal(out.report.can_checkpoint, false);

  // Each trial commit touches exactly the one distinct intended file.
  const expectedFiles = [RTL, NOTES, DESIGN];
  out.report.trial_commits.forEach((sha, i) => {
    const files = runGit(repo, ['diff-tree', '--no-commit-id', '--name-only', '-r', sha])
      .split('\n').filter(Boolean);
    assert.deepEqual(files, [expectedFiles[i]], `trial ${i + 1} must touch only ${expectedFiles[i]}`);
  });

  // Applying the advertised range onto a fresh branch at the frozen base
  // reproduces the reviewed winning tree exactly, and the real CLI oracle
  // passes on the applied commit. HEAD/worktree of the main checkout stay put.
  assert.equal(runGit(repo, ['rev-parse', 'HEAD']), head);
  runGit(repo, ['checkout', '-b', 'l3-apply-check', head]);
  runGit(repo, ['cherry-pick', `${head}..${out.report.candidate_commit}`]);
  assert.equal(runGit(repo, ['rev-parse', 'HEAD^{tree}']), out.report.winning_tree_sha);
  const appliedHead = runGit(repo, ['rev-parse', 'HEAD']);
  const verifyApplied = JSON.parse(execFileSync(process.env.PRISM_CLI, [
    'oracle-work', '--root', repo, '--frozen', head, '--candidate', appliedHead,
    '--work', 'W_digital', '--dry-run-unfrozen', '--json',
  ], { encoding: 'utf8' }));
  assert.equal(verifyApplied.gate.result, 'Pass');
  runGit(repo, ['checkout', 'main']);
  runGit(repo, ['branch', '-D', 'l3-apply-check']);
  assert.equal(runGit(repo, ['status', '--porcelain']), '');
});

test('P1-02: winning candidate grafted onto an unrelated base is rejected (base drift)', async t => {
  const baseDir = mkdtempSync(join(tmpdir(), 'prism-l3-drift-'));
  setupEnv(t, baseDir);
  const repo = join(baseDir, 'chip');
  mkdirSync(repo, { recursive: true });
  const head = createChipRepo(repo);
  process.chdir(repo);

  const state = { turn: 0 };
  const builder = threeFileBuilder(state);
  const { ctx } = makeShellCtx(repo, (prompt, options) => {
    if (options.role !== 'prism-reviewer') return builder(prompt, options);
    // Simulate an external history rewrite during the reviewer window:
    // graft the winning candidate onto an unrelated orphan commit, so the
    // start commit is no longer its ancestor.
    const m = /candidate commit "([a-f0-9]{40})"/.exec(prompt);
    assert.ok(m, 'Reviewer prompt must include candidate commit SHA');
    runGit(repo, ['checkout', '--orphan', 'l3-drift-base']);
    runGit(repo, ['commit', '--allow-empty', '-m', 'unrelated drift base']);
    const orphan = runGit(repo, ['rev-parse', 'HEAD']);
    runGit(repo, ['checkout', 'main']);
    runGit(repo, ['replace', '--graft', m[1], orphan]);
    return reviewerPass(prompt);
  });

  await assert.rejects(
    prismRefineBlock.run({ node: 'W_digital', base: head, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-1.jsonl') }, ctx),
    /not a clean descendant of start commit/,
  );
  assert.equal(state.turn, 3, 'all three cumulative trials ran before the drift check');
  assert.equal(runGit(repo, ['rev-parse', 'HEAD']), head, 'HEAD must not move on rejection');
});

test('REG-02: exhausted refine ends in a terminal progress state with the real commit SHA', async t => {
  const baseDir = mkdtempSync(join(tmpdir(), 'prism-l3-reg02-'));
  const stateDir = setupEnv(t, baseDir);
  const repo = join(baseDir, 'chip');
  mkdirSync(repo, { recursive: true });
  const head = createChipRepo(repo);
  process.chdir(repo);

  let turn = 0;
  const { ctx } = makeShellCtx(repo, (_prompt, options) => {
    assert.equal(options.role, 'prism-builder');
    turn++;
    return {
      work: 'W_digital',
      files: [{ path: RTL, content: `module broken_${turn}(); endmodule\n` }],
      rationale: 'Still broken (simulated non-converging builder)',
    };
  });

  const out = await prismRefineBlock.run(
    { node: 'W_digital', base: head, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-2.jsonl'), max_attempts: 2 },
    ctx,
  );
  assert.equal(out.report.status, 'exhausted');
  assert.equal(out.report.attempts, 2);

  const progress = readProgress(stateDir);
  assert.equal(progress.commit_sha, head);
  assert.notEqual(progress.commit_sha, ZERO_SHA);
  assert.match(progress.commit_sha, /^[a-f0-9]{40}$/);
  assert.notEqual(String(progress.status).toUpperCase(), 'RUNNING');
  assert.match(String(progress.status).toUpperCase(), /EXHAUSTED|STOPPED|FAIL|ERROR/);
});

// REG-02 (PHY-008): runChipRefineBlock protects Stage 1-3 execution with
// try/catch so a builder exception writes a terminal progress state with the
// real commit SHA before propagating the error.
test('REG-02: builder exception must not leave progress stuck at RUNNING with a zero SHA', async t => {
  const baseDir = mkdtempSync(join(tmpdir(), 'prism-l3-reg02err-'));
  const stateDir = setupEnv(t, baseDir);
  const repo = join(baseDir, 'chip');
  mkdirSync(repo, { recursive: true });
  const head = createChipRepo(repo);
  process.chdir(repo);

  const { ctx } = makeShellCtx(repo, () => {
    throw new Error('simulated builder crash (REG-02 probe)');
  });

  await assert.rejects(
    prismRefineBlock.run({ node: 'W_digital', base: head, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-3.jsonl'), max_attempts: 2 }, ctx),
    /simulated builder crash/,
  );

  const progress = readProgress(stateDir);
  assert.equal(progress.commit_sha, head);
  assert.notEqual(progress.commit_sha, ZERO_SHA);
  assert.notEqual(String(progress.status).toUpperCase(), 'RUNNING',
    `progress stuck at ${progress.status} after exception`);
});

test('W2-F1B: refine stops immediately with status=budget_stopped on compute_budget_status.hard_stop and pre-dispatch cap', async t => {
  const baseDir = mkdtempSync(join(tmpdir(), 'prism-w2b-budget-stop-'));
  const stateDir = setupEnv(t, baseDir);
  const repo = join(baseDir, 'chip');
  mkdirSync(repo, { recursive: true });
  const head = createChipRepo(repo);
  process.chdir(repo);

  // Case 1: oracle-work returns compute_budget_status.hard_stop=true on Attempt 1 -> zero further Builder calls.
  let builderCalls = 0;
  let oracleCalls = 0;
  const { ctx: hardStopCtx } = makeShellCtx(repo, (_prompt, options) => {
    assert.equal(options.role, 'prism-builder');
    builderCalls++;
    return {
      work: 'W_digital',
      files: [{ path: RTL, content: `module broken_b_${builderCalls}(); endmodule\n` }],
      rationale: 'Attempt that crosses compute budget threshold',
    };
  });
  const origShell = hardStopCtx.shell.bind(hardStopCtx);
  hardStopCtx.shell = async (cmd, opts) => {
    const res = await origShell(cmd, opts);
    if (cmd.includes('oracle-work') && (res.exitCode === 0 || res.exitCode === 1)) {
      oracleCalls++;
      if (oracleCalls === 2) {
        const parsed = JSON.parse(res.stdout);
        parsed.compute_budget_status = {
          ...(parsed.compute_budget_status || {}),
          schema: 'prism.compute-budget-status/v1',
          status: 'STOP',
          hard_stop: true,
          violations: ['compute_budget_exceeded:cpu_minutes (6120001ms > 120m * 85%)'],
        };
        return { ...res, exitCode: 2, stdout: JSON.stringify(parsed) };
      }
    }
    return res;
  };

  const outHardStop = await prismRefineBlock.run(
    { node: 'W_digital', base: head, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-4.jsonl'), max_attempts: 4 },
    hardStopCtx,
  );
  assert.equal(outHardStop.report.status, 'budget_stopped');
  assert.equal(builderCalls, 1, 'must stop immediately without launching attempt 2');
  assert.equal(outHardStop.report.can_promote, false);
  assert.equal(outHardStop.report.can_checkpoint, false);
  assert.equal(outHardStop.report.compute_budget_status.hard_stop, true);
  assert.match(String(outHardStop.report.budget_stop_reason), /compute_budget_exceeded:cpu_minutes/);
  const prog1 = readProgress(stateDir);
  assert.equal(prog1.commit_sha, head);
  assert.equal(prog1.candidate_commit, outHardStop.report.candidate_commit);
  assert.notEqual(prog1.candidate_commit, head);
  assert.equal(outHardStop.report.attempts, 1);
  assert.equal(outHardStop.report.history.at(-1).candidate_commit, prog1.candidate_commit);
  assert.equal(String(prog1.status).toUpperCase(), 'BUDGET_STOPPED');

  // Case 2: real CLI pre-dispatch cap via shared trial_ledger already at max_attempts=4 -> Stage 1 stops with 0 Builder calls.
  const ledger = join(baseDir, 'exhausted_trials.jsonl');
  for (let i = 0; i < 4; i++) {
    const r = spawnSync(process.env.PRISM_CLI, [
      'oracle-work', '--root', repo, '--frozen', head, '--candidate', head,
      '--work', 'W_digital', '--dry-run-unfrozen', '--trial-ledger', ledger, '--json',
    ], { encoding: 'utf8' });
    assert.equal(r.status, 1, `expected failing gate exit=1 on seed trial ${i + 1}, got ${r.status}: ${r.stdout} ${r.stderr}`);
  }
  let builderCalls2 = 0;
  const { ctx: preCapCtx } = makeShellCtx(repo, () => {
    builderCalls2++;
    throw new Error('Builder must not be called when compute budget is already exhausted');
  });
  const outPreCap = await prismRefineBlock.run(
    { node: 'W_digital', base: head, dry_run_unfrozen: true, trial_ledger: ledger, max_attempts: 4 },
    preCapCtx,
  );
  assert.equal(outPreCap.report.status, 'budget_stopped');
  assert.equal(outPreCap.report.attempts, 0);
  assert.equal(builderCalls2, 0);
  assert.equal(outPreCap.report.can_promote, false);
  assert.match(String(outPreCap.report.budget_stop_reason), /compute_budget_exceeded:attempts/);
});
