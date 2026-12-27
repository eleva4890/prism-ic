import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';

// Stub Worker host before importing workflow modules (mirrors preHg1.test.mjs and host.mjs).
await import('./worker-fixture.mjs');
const { prismRefineBlock } = await import('../functions/prismRefineBlock.ts');

test('Builder requires complete, decodable files and describes an omitted Oracle tail', async () => {
  const { readBlob, builderFiles } = await import('../functions/builderInputs.ts');
  const rev = 'a'.repeat(40);
  const host = bytes => ({ shell: async (_, { env }) => ({ exitCode: 0,
    stdout: bytes.length + '\n' + bytes.subarray(0, +env.PRISM_LIMIT).toString('base64') }) });
  for (const size of [32768, 65536, 131072]) {
    const data = await builderFiles(host(Buffer.alloc(size, 65)), rev, ['file.v']);
    assert.equal(data.current_files['file.v'].length, size);
    assert.equal(data.current_file_ranges['file.v'].omitted, false);
  }
  const shown = await readBlob(host(Buffer.from('語'.repeat(20000))), rev, 'oracle', 32768);
  assert.equal(shown.info.bytes, 60000);
  assert.equal(shown.info.end, 32766);
  assert.equal(shown.info.omitted, true);
  for (const blob of [Buffer.alloc(131073, 65), Buffer.from([0]), Buffer.from([0xff])])
    await assert.rejects(builderFiles(host(blob), rev, ['file.v']), /incomplete input/);
  await assert.rejects(builderFiles(host(Buffer.from('a')), rev, ['layout.gds']), /External tool/);
});

function resolveRealPrismCli() {
  const candidates = [
    process.env.PRISM_CLI,
    '/tmp/prism-s01-venv/bin/prism',
    resolve(new URL('../../prism-cli/.venv/bin/prism', import.meta.url).pathname),
  ].filter(Boolean);
  for (const cand of candidates) {
    try {
      execFileSync(cand, ['--help'], { stdio: 'ignore', timeout: 5000 });
      return cand;
    } catch { /* try next */ }
  }
  const whichOut = execFileSync('which', ['prism'], { encoding: 'utf8', timeout: 5000 }).trim();
  return whichOut;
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

function createChipRepo(root, { initiallyPassing = false } = {}) {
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
      - workspace/cells/W_digital/rtl/sar_ctrl.v
      - workspace/cells/W_digital/design.json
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
        write_scope: [
          'workspace/cells/W_digital/rtl/sar_ctrl.v',
          'workspace/cells/W_digital/design.json',
        ],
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
      stagnation_limit: 2,
      physical_impossibility_pct: 30,
      max_oracle_failures: 2,
    },
  };
  const contractDoc = {
    schema: 'prism.contract/v1',
    chip_name: 'chip-refine-test',
    pdk: 'generic-demo',
    must: { max_area_um2: 50000, max_idd_ua: 500 },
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
rtl = Path("workspace/cells/W_digital/rtl/sar_ctrl.v").read_text(encoding="utf-8")
cfg = json.loads(Path("workspace/cells/W_digital/design.json").read_text(encoding="utf-8"))
ok = ("module sar_ctrl" in rtl) and (cfg.get("ok") is True)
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
    'governance/contract.json': JSON.stringify(contractDoc, null, 2) + '\n',
    'verify/run_work.py': runWorkPy,
    'workspace/cells/W_digital/rtl/sar_ctrl.v': initiallyPassing
      ? 'module sar_ctrl(); endmodule\n'
      : 'module broken(); endmodule\n',
    'workspace/cells/W_digital/design.json': JSON.stringify({
      ok: initiallyPassing, area_um2: 12000, idd_ua: 80,
    }) + '\n',
  });
  runGit(root, ['add', '.']);
  runGit(root, ['commit', '-m', 'init chip repo']);
  return runGit(root, ['rev-parse', 'HEAD']);
}

function makeShellCtx(cwd, agentHandler) {
  const archived = [];
  const phases = [];
  const ctx = {
    phase(name) { phases.push(name); },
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
    run: { signal: new AbortController().signal, sessionId: 'test-chip-refine' },
  };
  return { ctx, archived, phases };
}

test('chip mode prismRefineBlock: guardrails, Stage 1 Pass, Fail->Builder->Reviewer recommendation, VETO, and stagnation', async t => {
  const realCli = resolveRealPrismCli();
  const prevEnv = {
    PRISM_MODE: process.env.PRISM_MODE,
    PRISM_CLI: process.env.PRISM_CLI,
    PRISM_CI_SHA: process.env.PRISM_CI_SHA,
  };
  const prevCwd = process.cwd();
  const baseDir = mkdtempSync(join(tmpdir(), 'prism-chip-refine-'));
  t.after(() => {
    process.chdir(prevCwd);
    for (const [k, v] of Object.entries(prevEnv)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
    rmSync(baseDir, { recursive: true, force: true });
  });

  process.env.PRISM_MODE = 'chip';
  process.env.PRISM_CLI = realCli;
  process.env.PRISM_CI_SHA = 'b'.repeat(40);

  // 1. Passing repo -> Stage 1 Pass with zero LLM calls + guardrail checks
  const passRepo = join(baseDir, 'chip-pass');
  mkdirSync(passRepo, { recursive: true });
  const passHead = createChipRepo(passRepo, { initiallyPassing: true });
  process.chdir(passRepo);

  let llmCalls = 0;
  const { ctx: passCtx } = makeShellCtx(passRepo, () => {
    llmCalls++;
    throw new Error('Should not invoke LLM when Stage 1 already passes');
  });

  // Fail closed when neither repo_id nor dry_run_unfrozen is supplied
  await assert.rejects(
    prismRefineBlock.run({ node: 'W_digital', base: passHead }, passCtx),
    /requires repo_id.*dry_run_unfrozen/,
  );
  // Fail closed when combining repo_id and dry_run_unfrozen
  await assert.rejects(
    prismRefineBlock.run({ node: 'W_digital', base: passHead, repo_id: 1, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-1.jsonl') }, passCtx),
    /Cannot combine repo_id/,
  );
  // Fail closed when trial_ledger points inside chip repo
  await assert.rejects(
    prismRefineBlock.run({
      node: 'W_digital', base: passHead, dry_run_unfrozen: true,
      trial_ledger: join(passRepo, 'ledger.jsonl'),
    }, passCtx),
    /outside the chip repository/,
  );

  const stage1Out = await prismRefineBlock.run(
    { node: 'W_digital', base: passHead, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-2.jsonl') },
    passCtx,
  );
  assert.equal(stage1Out.report.schema, 'prism.chip-refine/v1');
  assert.equal(stage1Out.report.status, 'Pass');
  assert.equal(stage1Out.report.attempts, 0);
  assert.equal(stage1Out.report.can_promote, false);
  assert.equal(llmCalls, 0);

  // Dirty worktree fails closed
  writeFileSync(join(passRepo, 'workspace/cells/W_digital/rtl/sar_ctrl.v'), '// dirty\n', 'utf8');
  await assert.rejects(
    prismRefineBlock.run({ node: 'W_digital', base: passHead, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-3.jsonl') }, passCtx),
    /DIRTY_WORKTREE/,
  );

  // 2. Failing repo -> Builder attempt 1 fails, attempt 2 passes -> cross-vendor Reviewer PASS -> chip_recommendation
  const fixRepo = join(baseDir, 'chip-fix');
  mkdirSync(fixRepo, { recursive: true });
  const fixHead = createChipRepo(fixRepo, { initiallyPassing: false });
  const extLedger = join(baseDir, 'trials.jsonl');
  process.chdir(fixRepo);

  let builderTurn = 0;
  let reviewerCalls = 0;
  const { ctx: fixCtx } = makeShellCtx(fixRepo, (prompt, options) => {
    if (options.role === 'prism-builder') {
      assert.equal(options.prismMode, 'work_refine');
      builderTurn++;
      if (builderTurn === 1) {
        return {
          work: 'W_digital',
          files: [{ path: 'workspace/cells/W_digital/rtl/sar_ctrl.v', content: 'module sar_ctrl(); endmodule\n' }],
          rationale: 'Fix RTL module name first (design.json still false)',
        };
      }
      return {
        work: 'W_digital',
        files: [{
          path: 'workspace/cells/W_digital/design.json',
          content: JSON.stringify({ ok: true, area_um2: 12000, idd_ua: 80 }) + '\n',
        }],
        rationale: 'Enable ok flag inside write_scope',
      };
    }
    if (options.role === 'prism-reviewer') {
      assert.equal(options.prismMode, 'work_audit');
      reviewerCalls++;
      const m = /candidate commit "([a-f0-9]{40})"/.exec(prompt);
      assert.ok(m, 'Reviewer prompt must include candidate commit SHA');
      return {
        schema: 'prism.work-audit/v1',
        work: 'W_digital',
        candidate_commit: m[1],
        // Even if Reviewer self-reports a wrong model alias, host attribution binds it to prism-reviewer!
        reviewer_model: 'gemini-wrong-self-report',
        verdict: 'PASS',
        failure_scenarios: ['Routing congestion at higher density'],
        blind_spot: 'Only tt corner swept in synthetic oracle',
        assertion: 'Both func_tb and drc_clean pass with >=40% budget margin',
        rationale: 'Scoped patch cleanly satisfies frozen oracle',
      };
    }
    throw new Error(`Unexpected role: ${options.role}`);
  });

  const fixOut = await prismRefineBlock.run(
    { node: 'W_digital', base: fixHead, dry_run_unfrozen: true, trial_ledger: extLedger },
    fixCtx,
  );
  assert.equal(fixOut.report.status, 'chip_recommendation');
  assert.equal(fixOut.report.attempts, 2);
  assert.equal(builderTurn, 2);
  assert.equal(reviewerCalls, 1);
  assert.equal(fixOut.report.can_promote, false);
  assert.equal(fixOut.report.audit.reviewer_model, 'openai-codex/gpt-6.3-astra:high');
  assert.match(String(fixOut.report.candidate_commit), /^[a-f0-9]{40}$/);
  assert.notEqual(fixOut.report.candidate_commit, fixHead);
  // P1-02: Multi-trial cumulative edits MUST produce commit_range + winning_tree_sha + range cherry-pick hint!
  assert.equal(fixOut.report.start_commit, fixHead);
  assert.equal(fixOut.report.commit_range, `${fixHead}..${fixOut.report.candidate_commit}`);
  assert.equal(fixOut.report.trial_commits.length, 2);
  assert.equal(fixOut.report.trial_commits[1], fixOut.report.candidate_commit);
  assert.match(String(fixOut.report.winning_tree_sha), /^[a-f0-9]{40}$/);
  assert.equal(fixOut.report.apply_hint, `git cherry-pick ${fixHead}..${fixOut.report.candidate_commit}`);
  // Main repository HEAD and working tree remain completely clean and untouched!
  assert.equal(runGit(fixRepo, ['rev-parse', 'HEAD']), fixHead);
  assert.equal(runGit(fixRepo, ['status', '--porcelain']), '');

  // P1-02 end-to-end verification: applying apply_hint on a fresh branch reproduces winning_tree_sha AND passes oracle!
  runGit(fixRepo, ['checkout', '-b', 'apply-range-check', fixHead]);
  runGit(fixRepo, ['cherry-pick', `${fixHead}..${fixOut.report.candidate_commit}`]);
  assert.equal(runGit(fixRepo, ['rev-parse', 'HEAD^{tree}']), fixOut.report.winning_tree_sha);
  const appliedHead = runGit(fixRepo, ['rev-parse', 'HEAD']);
  const verifyApplied = JSON.parse(execFileSync(realCli, [
    'oracle-work', '--root', fixRepo, '--frozen', fixHead, '--candidate', appliedHead,
    '--work', 'W_digital', '--dry-run-unfrozen', '--json',
  ], { encoding: 'utf8' }));
  assert.equal(verifyApplied.gate.result, 'Pass');
  runGit(fixRepo, ['checkout', 'main']);
  runGit(fixRepo, ['branch', '-D', 'apply-range-check']);

  // P1-02 single-trial check: 1 commit uses single-commit cherry-pick + exact winning_tree_sha
  const singleOut = await prismRefineBlock.run(
    { node: 'W_digital', base: fixHead, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-4.jsonl'), max_attempts: 2 },
    makeShellCtx(fixRepo, (prompt, options) => {
      if (options.role === 'prism-builder') {
        return {
          work: 'W_digital',
          files: [
            { path: 'workspace/cells/W_digital/rtl/sar_ctrl.v', content: 'module sar_ctrl(); endmodule\n' },
            { path: 'workspace/cells/W_digital/design.json', content: JSON.stringify({ ok: true, area_um2: 12000, idd_ua: 80 }) + '\n' },
          ],
          rationale: 'Single-shot complete fix',
        };
      }
      const m = /candidate commit "([a-f0-9]{40})"/.exec(prompt);
      return {
        schema: 'prism.work-audit/v1',
        work: 'W_digital',
        candidate_commit: m[1],
        reviewer_model: 'openai-codex/gpt-6.3-astra:high',
        verdict: 'PASS',
        failure_scenarios: ['Edge case'],
        blind_spot: 'Single corner',
        assertion: 'Passes',
        rationale: 'Clean single-trial patch',
      };
    }).ctx,
  );
  assert.equal(singleOut.report.status, 'chip_recommendation');
  assert.equal(singleOut.report.trial_commits.length, 1);
  assert.equal(singleOut.report.apply_hint, `git cherry-pick ${singleOut.report.candidate_commit}`);

  // P1-01 guardrail: freeze_attestation must live outside the chip repository
  await assert.rejects(
    prismRefineBlock.run({
      node: 'W_digital', base: fixHead, repo_id: 1, trial_ledger: join(baseDir, 'att-trials.jsonl'),
      freeze_attestation: join(fixRepo, 'att.json'),
    }, passCtx),
    /outside the chip repository/,
  );

  // 3. Reviewer VETO halts with status=vetoed and no apply_hint
  const { ctx: vetoCtx } = makeShellCtx(fixRepo, (prompt, options) => {
    if (options.role === 'prism-builder') {
      return {
        work: 'W_digital',
        files: [
          { path: 'workspace/cells/W_digital/rtl/sar_ctrl.v', content: 'module sar_ctrl(); endmodule\n' },
          { path: 'workspace/cells/W_digital/design.json', content: JSON.stringify({ ok: true, area_um2: 12000, idd_ua: 80 }) + '\n' },
        ],
        rationale: 'Apply complete fix in one attempt',
      };
    }
    const m = /candidate commit "([a-f0-9]{40})"/.exec(prompt);
    return {
      schema: 'prism.work-audit/v1',
      work: 'W_digital',
      candidate_commit: m[1],
      reviewer_model: 'openai-codex/gpt-6.3-astra:high',
      verdict: 'VETO',
      failure_scenarios: ['Missing reset synchronization'],
      blind_spot: 'Metastability not modeled',
      assertion: 'Cannot recommend without reset coverage',
      rationale: 'Blocking VETO due to missing reset logic',
    };
  });
  const vetoOut = await prismRefineBlock.run(
    { node: 'W_digital', base: fixHead, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-5.jsonl'), max_attempts: 2 },
    vetoCtx,
  );
  assert.equal(vetoOut.report.status, 'vetoed');
  assert.equal(vetoOut.report.apply_hint, undefined);
  assert.equal(vetoOut.report.audit.verdict, 'VETO');

  // 4. Repeated identical failing patches stop early with status=stagnated
  let stagCalls = 0;
  const { ctx: stagCtx } = makeShellCtx(fixRepo, (_prompt, options) => {
    assert.equal(options.role, 'prism-builder');
    stagCalls++;
    return {
      work: 'W_digital',
      files: [{ path: 'workspace/cells/W_digital/rtl/sar_ctrl.v', content: `module broken_${stagCalls}(); endmodule\n` }],
      rationale: 'Still broken',
    };
  });
  const stagOut = await prismRefineBlock.run(
    { node: 'W_digital', base: fixHead, dry_run_unfrozen: true, trial_ledger: join(baseDir, 'case-6.jsonl'), max_attempts: 4 },
    stagCtx,
  );
  assert.equal(stagOut.report.status, 'stagnated');
  assert.equal(stagOut.report.attempts, 2);
});

test('R-12 distinguish preflight and completion stops from execution errors', async () => {
  const { classifyBlockedOracle } = await import('../functions/chipRefineBlock.ts');
  const result = data => classifyBlockedOracle(JSON.stringify(data), false);
  for (const status of ['STOP', 'UNVERIFIED']) {
    const expected = status === 'STOP' ? 'budget_stopped' : 'budget_unverified';
    assert.equal(result({ compute_budget_status: { status, hard_stop: true, violations: [] } }).kind, expected);
    assert.equal(result({ error: status === 'STOP' ? 'compute_budget_exceeded:cpu' : 'compute_budget_unverified:cpu' }).kind, expected);
  }
  assert.throws(() => result({ error: 'actual fault' }), /actual fault/);
});
