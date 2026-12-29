import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { isAbsolute, join, relative, resolve } from 'node:path';
import type { JsonSchema, JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';
import { observePreHg1Progress } from './dashboard.ts';
import { runStructuredSubagent, validateWithPrismCli } from './structuredSubagent.ts';
import { builderFiles, readBlob, changes } from './builderInputs.ts';

type Data = Record<string, JsonValue>;
type Context = Readonly<WorkflowFunctionContext>;
type EvidenceRef = Awaited<ReturnType<NonNullable<Context['evidence']>>>;
type RefineResult = { report: Data; archive: Data };
type ChipRequest = Awaited<ReturnType<typeof readRequest>>;
type FrozenWork = Awaited<ReturnType<typeof loadFrozenWork>>;

const NODE_RE = /^[A-Za-z][A-Za-z0-9_]{0,95}$/;
const commitHex = (v: JsonValue): v is string => typeof v === 'string' && /^[a-f0-9]{40}$/.test(v);
const ALLOWED_KEYS = new Set([
  'node', 'base', 'candidate', 'repo_id', 'dry_run_unfrozen', 'freeze_attestation',
  'max_attempts', 'trial_ledger', 'artifacts_out', 'timeout_sec', 'step_timeout_ms',
]);

function assertExternalPath(rawPath: string, label: string): string {
  if (!isAbsolute(rawPath) || rawPath.includes('\x00')) {
    throw new Error(`${label} must be an absolute path outside the chip repository`);
  }
  const rootAbs = resolve('.');
  const targetAbs = resolve(rawPath);
  const rel = relative(rootAbs, targetAbs);
  if (!rel || (!rel.startsWith('..') && !isAbsolute(rel))) {
    throw new Error(`${label} must be outside the chip repository`);
  }
  return targetAbs;
}

function optionalExternalPath(args: Data, key: string): string | undefined {
  const value = args[key];
  if (value === undefined) return undefined;
  if (typeof value !== 'string') throw new Error(`Invalid ${key}`);
  return assertExternalPath(value, key);
}

function optionalInteger(args: Data, key: string, low: number, high: number): number | undefined {
  const value = args[key];
  if (value === undefined) return undefined;
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < low || value > high) {
    throw new Error(`Invalid ${key} (expected integer ${low}..${high})`);
  }
  return value;
}

async function readRequest(args: Data, ctx: Context) {
  for (const key of Object.keys(args)) {
    if (!ALLOWED_KEYS.has(key)) throw new Error('Invalid Work input');
  }
  const { node, base, repo_id: repoId, dry_run_unfrozen: dryRun, candidate } = args;
  if (typeof node !== 'string' || !NODE_RE.test(node) || !commitHex(base)) throw new Error('Invalid Work input');
  if (!ctx.evidence) throw new Error('External evidence storage required');
  if (repoId !== undefined && (typeof repoId !== 'number' || !Number.isSafeInteger(repoId) || repoId < 1)) {
    throw new Error('Invalid repo_id');
  }
  if (dryRun !== undefined && typeof dryRun !== 'boolean') throw new Error('Invalid dry_run_unfrozen');
  const dryRunUnfrozen = dryRun === true;
  if (repoId !== undefined && dryRunUnfrozen) throw new Error('Cannot combine repo_id with dry_run_unfrozen');
  if (repoId === undefined && !dryRunUnfrozen) {
    throw new Error(
      'chip mode refine-block requires repo_id (verified Personal HG1 Freeze) ' +
      'or explicit dry_run_unfrozen: true (non-authoritative local diagnostics)',
    );
  }

  let startCandidate: string;
  if (candidate !== undefined) {
    if (!commitHex(candidate)) throw new Error('Invalid candidate commit SHA');
    startCandidate = candidate;
  } else {
    const headRes = await ctx.shell('git rev-parse HEAD', { timeoutMs: 15_000 });
    const headStr = (headRes.stdout || '').trim();
    if (headRes.exitCode !== 0 || !commitHex(headStr)) throw new Error('Cannot resolve chip repository HEAD commit SHA');
    startCandidate = headStr;
  }
  const trialLedger = optionalExternalPath(args, 'trial_ledger');
  if (!trialLedger) throw new Error('Autonomous Work search requires an external trial_ledger');
  return {
    node, base, repoId, dryRunUnfrozen, startCandidate,
    maxAttempts: optionalInteger(args, 'max_attempts', 1, 12),
    timeoutSec: optionalInteger(args, 'timeout_sec', 10, 3600),
    stepTimeoutMs: optionalInteger(args, 'step_timeout_ms', 30_000, 1_800_000) ?? 600_000,
    trialLedger,
    artifactsOut: optionalExternalPath(args, 'artifacts_out'),
    freezeAttestation: optionalExternalPath(args, 'freeze_attestation'),
  };
}

/** Refuse uncommitted changes so measured Git commits match the workspace. */
async function requireCleanWorktree(ctx: Context) {
  const statusRes = await ctx.shell('git status --porcelain', { timeoutMs: 15_000 });
  if (statusRes.exitCode !== 0) throw new Error('Unable to inspect chip Git worktree status');
  const dirtyLines = (statusRes.stdout || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean);
  if (dirtyLines.length > 0) {
    throw new Error(
      `DIRTY_WORKTREE: commit or stash uncommitted changes before running chip refine-block (${dirtyLines.slice(0, 4).join(', ')})`,
    );
  }
}

async function gitShowOptional(ctx: Context, rev: string, relPath: string, maxBytes = 65536): Promise<string | null> {
  const { text, info } = await readBlob(ctx, rev, relPath, maxBytes);
  if (info.omitted) throw new Error('Incomplete frozen input ' + relPath + ': ' + JSON.stringify(info));
  return text;
}

function reviewerAlias(rawConfig: string | null): string {
  if (!rawConfig) return '';
  try {
    const config: unknown = JSON.parse(rawConfig);
    if (record(config) && record(config.models) && typeof config.models['prism-reviewer'] === 'string') {
      return config.models['prism-reviewer'].trim();
    }
  } catch { /* optional */ }
  return '';
}

/** Read HG1-frozen governance strictly from `base` (never from the unverified working tree). */
async function loadFrozenWork(ctx: Context, { node, base, startCandidate, maxAttempts }: ChipRequest) {
  const rawPlan = await gitShowOptional(ctx, base, 'governance/plan.json', 262144);
  if (!rawPlan) throw new Error(`Missing HG1-frozen governance/plan.json at ${base}`);
  const plan: unknown = JSON.parse(rawPlan);
  if (!record(plan) || !record(plan.subagent_tasks) || !record(plan.atomic_gates)) {
    throw new Error('Invalid HG1-frozen governance/plan.json');
  }
  const task = plan.subagent_tasks[node];
  const gateSpec = plan.atomic_gates[node];
  if (!record(task) || !Array.isArray(task.write_scope) || !task.write_scope.length || !record(gateSpec)) {
    throw new Error(`Work node ${node} not declared in HG1-frozen governance/plan.json`);
  }
  const writeScope = task.write_scope.filter((p): p is string => typeof p === 'string' && p.length > 0);
  if (writeScope.length !== task.write_scope.length) {
    throw new Error(`Invalid write_scope for ${node} in HG1-frozen governance/plan.json`);
  }
  const planMaxAttempts = typeof task.max_attempts === 'number' && Number.isSafeInteger(task.max_attempts) && task.max_attempts >= 1
    ? Math.min(task.max_attempts, 12)
    : 3;
  const abortPolicy = record(plan.abort_policy) ? plan.abort_policy : null;

  const rawContract = await gitShowOptional(ctx, base, 'governance/contract.json', 131072);
  const contract = rawContract ? (JSON.parse(rawContract) as JsonValue) : null;
  const budgetYaml = (await gitShowOptional(ctx, base, 'governance/budget.yaml', 65536)) ?? '';
  const oracleCmd = typeof gateSpec.oracle_cmd === 'string' ? gateSpec.oracle_cmd : '';
  const oracleInput = oracleCmd ? await readBlob(ctx, base, oracleCmd, 32768) : null;
  const rawConfig = (await gitShowOptional(ctx, startCandidate, 'prism.json', 65536))
    ?? (await gitShowOptional(ctx, base, 'prism.json', 65536));
  return {
    gateSpec, writeScope, contract, budgetYaml, oracleInput,
    oracleSec: record(plan.timeouts) && typeof plan.timeouts.oracle_sec === 'number' ? plan.timeouts.oracle_sec : 120,
    reviewerModelAlias: reviewerAlias(rawConfig),
    // Callers may tighten max_attempts below frozen plan.json, never loosen it.
    maxAttempts: maxAttempts !== undefined ? Math.min(maxAttempts, planMaxAttempts) : planMaxAttempts,
    stagnationLimit: abortPolicy && typeof abortPolicy.stagnation_limit === 'number' && abortPolicy.stagnation_limit >= 1
      ? Math.min(abortPolicy.stagnation_limit, 12)
      : 3,
    projectName: record(contract) && typeof contract.chip_name === 'string' && contract.chip_name.trim()
      ? contract.chip_name.trim()
      : 'prism-chip',
    epoch: typeof plan.epoch === 'number' && Number.isSafeInteger(plan.epoch) ? plan.epoch : 1,
  };
}

async function fetchWorkSchema(ctx: Context, schemaName: 'work_design_patch' | 'work_audit', workId: string): Promise<JsonSchema> {
  const res = await ctx.shell('"$PRISM_CLI" schema --name "$PRISM_SCHEMA_NAME" --root . --work "$PRISM_WORK_ID"', {
    timeoutMs: 30_000,
    env: { ...cliEnvironment(), PRISM_SCHEMA_NAME: schemaName, PRISM_WORK_ID: workId },
  });
  if (res.exitCode !== 0 || Buffer.byteLength(res.stdout, 'utf8') > 524288) {
    throw new Error(`PRISM chip schema fetch failed: ${schemaName}`);
  }
  const parsed: unknown = JSON.parse(res.stdout);
  if (!record(parsed) || parsed.type !== 'object') throw new Error(`Invalid PRISM JSON Schema for ${schemaName}`);
  return parsed as JsonSchema;
}

type OracleResult =
  | { kind: 'ok'; report: Data }
  | { kind: 'unchanged'; error: string }
  | { kind: 'budget_stopped' | 'budget_unverified'; error: string; status?: Data };

async function runOracleWork(
  ctx: Context, req: ChipRequest, trialLedger: string, candidate: string, oracleSec: number, patch?: Data,
): Promise<OracleResult> {
  const env = cliEnvironment();
  const shellEnv: Record<string, string> = {
    ...env, PRISM_BASE: req.base, PRISM_CANDIDATE: candidate, PRISM_NODE: req.node,
  };
  let cmd = '"$PRISM_CLI" oracle-work --root . --frozen "$PRISM_BASE" --candidate "$PRISM_CANDIDATE" --work "$PRISM_NODE" --json';
  if (req.repoId !== undefined) {
    shellEnv.PRISM_REPO_ID = String(req.repoId);
    cmd += ' --repo-id "$PRISM_REPO_ID"';
    const attestation = req.freezeAttestation || env.PRISM_FREEZE_ATTESTATION;
    if (attestation) {
      shellEnv.PRISM_FREEZE_ATTESTATION = attestation;
      cmd += ' --freeze-attestation "$PRISM_FREEZE_ATTESTATION"';
    }
  } else if (req.dryRunUnfrozen) {
    cmd += ' --dry-run-unfrozen';
  }
  shellEnv.PRISM_TRIAL_LEDGER = trialLedger;
  cmd += ' --trial-ledger "$PRISM_TRIAL_LEDGER"';
  if (req.artifactsOut) {
    shellEnv.PRISM_ARTIFACTS_OUT = req.artifactsOut;
    cmd += ' --artifacts-out "$PRISM_ARTIFACTS_OUT"';
  }
  if (req.timeoutSec !== undefined) {
    shellEnv.PRISM_ORACLE_TIMEOUT = String(req.timeoutSec);
    cmd += ' --timeout "$PRISM_ORACLE_TIMEOUT"';
  }
  let patchTmpDir: string | null = null;
  try {
    if (patch !== undefined) {
      const payload = canonical(patch);
      if (Buffer.byteLength(payload, 'utf8') > 524288) throw new Error('work_design_patch payload exceeds 512 KiB');
      patchTmpDir = mkdtempSync(join(tmpdir(), 'prism-patch-'));
      const patchFile = join(patchTmpDir, 'patch.json');
      writeFileSync(patchFile, payload, { encoding: 'utf8', mode: 0o600 });
      shellEnv.PRISM_PATCH_FILE = patchFile;
      cmd = `${cmd} --patch - < "$PRISM_PATCH_FILE"`;
    }
    const timeoutMs = Math.max(120_000, req.stepTimeoutMs ?? 0, ((req.timeoutSec ?? oracleSec) + 30) * 1000);
    const result = await ctx.shell(cmd, { timeoutMs, env: shellEnv });
    if (result.exitCode === null || ![0, 1, 2].includes(result.exitCode) || Buffer.byteLength(result.stdout, 'utf8') > 524288) {
      throw new Error(`PRISM chip verification blocked: oracle-work (exit ${result.exitCode})`);
    }
    const data: JsonValue = JSON.parse(result.stdout);
    // A post-run budget stop carries a complete Oracle report. Validate and
    // archive it as usual before the existing stop check, never as a new pass.
    if (result.exitCode === 2 && !(record(data) && isBudgetHardStop(data) && record(data.gate))) {
      return classifyBlockedOracle(result.stdout, patch !== undefined);
    }
    if (
      !record(data) ||
      data.work !== req.node ||
      data.frozen_commit !== req.base ||
      !commitHex(data.candidate_commit) ||
      data.can_promote !== false ||
      !record(data.gate) ||
      (result.exitCode === 2 ? !['Pass','Fail'].includes(String(data.gate.result)) : data.gate.result !== (result.exitCode === 0 ? 'Pass' : 'Fail'))
    ) {
      throw new Error('Unexpected chip oracle-work response');
    }
    if (req.repoId !== undefined && (data.freeze_verified !== true || data.work_released !== true)) {
      throw new Error('Unverified HG1 Freeze on chip oracle-work response');
    }
    return { kind: 'ok', report: data };
  } finally {
    if (patchTmpDir !== null) rmSync(patchTmpDir, { recursive: true, force: true });
  }
}

/** Exit code 2 is a repeated patch, an exhausted compute budget, or a real fault that must stop the workflow. */
export function classifyBlockedOracle(stdout: string, patched: boolean): OracleResult {
  let error = 'oracle-work blocked';
  try {
    const parsed: unknown = JSON.parse(stdout || '{}');
    if (record(parsed) && record(parsed.compute_budget_status) && isBudgetHardStop(parsed)) {
      const status = parsed.compute_budget_status;
      return { kind: (status.status === 'UNVERIFIED' || status.usage_verified === false) ? 'budget_unverified' : 'budget_stopped', status, error: budgetStopReason(parsed) };
    }
    if (record(parsed) && typeof parsed.error === 'string' && parsed.error.trim()) error = parsed.error.trim();
  } catch { /* fallback */ }
  if (error.startsWith('compute_budget_unverified:')) return { kind: 'budget_unverified', error };
  if (error.startsWith('compute_budget_exceeded:')) {
    return { kind: 'budget_stopped', error };
  }
  if (patched && error.includes('unchanged work_design_patch')) return { kind: 'unchanged', error };
  throw new Error(`PRISM chip verification blocked: ${error}`);
}

function isBudgetHardStop(report: Data): boolean {
  const status = report.compute_budget_status;
  return record(status) && (status.hard_stop === true || status.usage_verified === false || status.status === 'STOP' || status.status === 'UNVERIFIED');
}

function budgetStopReason(report: Data): string {
  const status = record(report.compute_budget_status) ? report.compute_budget_status : null;
  const violations = status && Array.isArray(status.violations) ? status.violations.map(String).filter(Boolean) : [];
  return violations.length > 0 ? violations.join('; ') : status?.status === 'UNVERIFIED' ? 'compute_budget_unverified' : 'compute_budget_exceeded';
}

function failureSignature(gate: Data): string {
  const reasons = Array.isArray(gate.reasons) ? gate.reasons.map(String).sort() : [];
  const margins = record(gate.margins) ? canonical(gate.margins) : '{}';
  return `${reasons.join('|')}::${margins}`;
}

const budgetStatus = (report: Data): Data =>
  (record(report.compute_budget_status) ? { compute_budget_status: report.compute_budget_status } : {});

/** State of one bounded search over one frozen Work: current candidate, attempts, evidence and live progress. */
class ChipSearch {
  readonly ctx: Context;
  readonly req: ChipRequest;
  readonly work: FrozenWork;
  readonly history: Data[] = [];
  readonly attemptArchives: Data[] = [];
  activeAttempt = 0;
  gate: Data | undefined;
  candidate: string;
  latest: Data | null = null;
  stage1Ref: EvidenceRef | null = null;
  private lastTrialIndex = 0;

  constructor(ctx: Context, req: ChipRequest, work: FrozenWork) {
    this.ctx = ctx;
    this.req = req;
    this.work = work;
    this.candidate = req.startCandidate;
  }

  /** Archive a value; `readRequest` already refused a host without evidence storage. */
  save(value: JsonValue): Promise<EvidenceRef> {
    return this.ctx.evidence!(value);
  }

  progress(status: string, summary: string, attempt: number, gate?: Data) {
    const { node } = this.req;
    const result = gate && typeof gate.result === 'string' ? gate.result : 'Running';
    observePreHg1Progress(this.ctx, {
      project: this.work.projectName,
      mode: 'chip', domain: 'chip', profile: 'post_hg1_refine', work_nodes: [node],
      states: {
        freeze: this.latest?.freeze_verified === true ? 'frozen' : 'unfrozen',
        work: status, budget: status.startsWith('BUDGET_') ? status : 'Pending',
      },
      work: { [node]: status === 'PASS' ? (this.latest?.freeze_verified === true ? 'Pass' : 'DryRunPass') : status },
      epoch: this.work.epoch,
      stage: 'post_hg1_refine',
      commit_sha: this.req.startCandidate,
      candidate_commit: this.candidate,
      status,
      work_node: node,
      attempt,
      max_attempts: this.work.maxAttempts,
      summary,
      nodes: {
        [node]: { status: result === 'Pass' ? 'Pass' : (result === 'Fail' ? 'Fail' : 'Running'), frozen: false },
      },
    });
  }

  async oracle(patch?: Data): Promise<OracleResult> {
    const result = await runOracleWork(this.ctx, this.req, this.req.trialLedger, this.candidate, this.work.oracleSec, patch);
    const index = result.kind === 'ok' ? result.report.trial_index : undefined;
    if (typeof index === 'number') {
      if (index <= this.lastTrialIndex) {
        throw new Error(
          `External trial_ledger lost its history (trial ${index} after trial ${this.lastTrialIndex}); recover the ledger`,
        );
      }
      this.lastTrialIndex = index;
    }
    return result;
  }

  /** Fields shared by every report. The authority flags are fixed here: no outcome can promote or approve. */
  header(commits: Data, status: string, attempts: number, oracle: Data | null): Data {
    return {
      schema: 'prism.chip-refine/v1', domain: 'chip', mode: 'chip', node: this.req.node,
      frozen_commit: this.req.base,
      ...commits,
      status,
      attempts,
      freeze_verified: oracle?.freeze_verified === true,
      work_released: oracle?.work_released === true,
      can_promote: false,
      can_checkpoint: false,
    };
  }

  archive(extra: Data = {}): Data {
    return {
      ...(this.stage1Ref ? { stage1: { ...this.stage1Ref } } : {}),
      attempts: this.attemptArchives,
      ...extra,
    };
  }

  budgetStopped(reason: string, status?: Data): RefineResult {
    const unknown = status?.usage_verified === false || status?.status === 'UNVERIFIED' || (!status && reason.startsWith('compute_budget_unverified'));
    const state = unknown ? 'budget_unverified' : 'budget_stopped';
    const { latest, history, candidate } = this;
    const gate = latest && record(latest.gate) ? latest.gate : undefined;
    this.progress(
      state.toUpperCase(), `${this.req.node} は${unknown ? '使用量未確認' : '計算資源予算上限'}により停止しました（${reason.slice(0, 120)}）`, history.length, gate,
    );
    return {
      report: {
        ...this.header({ candidate_commit: candidate }, state, history.length, latest),
        ...(gate ? { gate } : {}),
        ...(latest && record(latest.measurement) ? { measurement: latest.measurement } : {}),
        ...(status ? { compute_budget_status: status } : {}),
        ...(typeof latest?.trial_index === 'number' ? { trial_index: latest.trial_index } : {}),
        budget_stop_reason: reason,
        ...(latest ? { oracle_report: latest } : {}),
        history,
      },
      archive: this.archive(),
    };
  }
}

/** Stage 1: re-measure the current commit. Anything but a clean Fail ends the search without inference. */
async function reverify(search: ChipSearch): Promise<{ done: RefineResult } | { stage1: Data }> {
  const { ctx, req } = search;
  ctx.phase(`Stage 1 · chip oracle-work (${req.node})`);
  search.progress('RUNNING', `${req.node} の現行コミットを HG1 凍結オラクルで検証中`, 0);
  const result = await search.oracle();
  if (result.kind === 'budget_stopped' || result.kind === 'budget_unverified') return { done: search.budgetStopped(result.error, result.status) };
  if (result.kind !== 'ok') throw new Error('Unexpected unchanged result during Stage 1 verification');
  const stage1 = result.report;
  const gate = stage1.gate as Data;
  search.stage1Ref = await search.save(stage1);
  search.gate = gate;
  search.latest = stage1;
  search.candidate = String(stage1.candidate_commit);
  if (isBudgetHardStop(stage1)) return { done: search.budgetStopped(budgetStopReason(stage1), stage1.compute_budget_status as Data) };
  if (gate.result !== 'Pass') return { stage1 };
  search.progress('PASS', `${req.node} は Stage 1 で既に合格（追加試行不要）`, 0, gate);
  const done: RefineResult = {
    report: {
      ...search.header({ candidate_commit: stage1.candidate_commit }, 'Pass', 0, stage1),
      gate,
      measurement: stage1.measurement,
      ...budgetStatus(stage1),
      oracle_report: stage1,
    },
    archive: { stage1: { ...search.stage1Ref } },
  };
  return { done };
}

async function proposePatch(search: ChipSearch, attempt: number, latest: Data, outputSchema: JsonSchema): Promise<Data> {
  const { ctx, req, work, candidate } = search;
  const { node, base } = req;
  const inputs = await builderFiles(ctx, candidate, work.writeScope);
  const reply = await runStructuredSubagent(ctx, {
    role: 'prism-builder',
    mode: 'work_refine',
    label: `Builder · ${node} #${attempt}`,
    schemaName: 'work_design_patch',
    outputSchema,
    timeoutMs: req.stepTimeoutMs,
    maxRepairs: 2,
    task:
      `Refine Work block "${node}" strictly inside its HG1-frozen write_scope to resolve all failing Atomic Gate checks ` +
      `and stay within budget allocations. Explain the delta and remaining constraints in rationale. Include failed attempts and regressions where relevant. Return ONLY a canonical work_design_patch JSON object with work="${node}" and ` +
      `complete file contents for each modified path in write_scope. Never modify governance/ or verify/, never repeat a prior failed attempt.`,
    data: {
      '00_required_checks': work.gateSpec.required_checks ?? [], work: node, attempt, max_attempts: work.maxAttempts,
      frozen_commit: base,
      candidate_commit: candidate,
      write_scope: work.writeScope,
      atomic_gate: work.gateSpec, contract: work.contract, budget_yaml: work.budgetYaml,
      oracle_script_readonly: work.oracleInput?.text ?? '', oracle_script_range: work.oracleInput?.info ?? null,
      ...inputs,
      latest_gate: latest.gate,
      latest_measurement: latest.measurement,
      prior_attempts: search.history,
    },
    validateSemantic: payload => validateWithPrismCli(ctx, 'work_design_patch', payload, { root: '.', workId: node }),
  });
  return reply.payload;
}

/** Independent cross-vendor audit of one passing candidate commit. */
async function auditCandidate(search: ChipSearch, stage1: Data, trial: Data, patch: Data, outputSchema: JsonSchema): Promise<Data> {
  const { ctx, req, work, candidate } = search;
  const { node, base } = req;
  const alias = work.reviewerModelAlias;
  const reviewerModelHint = alias
    ? `Set reviewer_model to "${alias}" and candidate_commit to "${candidate}". `
    : `Set candidate_commit to "${candidate}". `;
  const reply = await runStructuredSubagent(ctx, {
    role: 'prism-reviewer',
    mode: 'work_audit',
    label: `Reviewer · ${node} Atomic Gate`,
    schemaName: 'work_audit',
    outputSchema,
    timeoutMs: req.stepTimeoutMs,
    maxRepairs: 2,
    task:
      `Independently audit the passing candidate commit "${candidate}" for Work block "${node}" against the HG1-frozen ` +
      `contract, corners, budget, and verification integrity. ${reviewerModelHint}` +
      `Include concrete failure_scenarios, a blind_spot, and an assertion. Return verdict PASS, WARN, or VETO; never approve tapeout or redesign.`,
    data: {
      work: node,
      frozen_commit: base,
      candidate_commit: candidate,
      atomic_gate: work.gateSpec, contract: work.contract, budget_yaml: work.budgetYaml,
      stage1_gate: stage1.gate,
      passing_gate: trial.gate,
      passing_measurement: trial.measurement,
      applied_patch: patch,
      attempt_history: search.history,
    },
    normalizeBeforeValidate: raw => (alias ? { ...raw, reviewer_model: alias } : raw),
    validateSemantic: async payload => {
      const errors: string[] = [];
      if (payload.candidate_commit !== candidate) errors.push(`$.candidate_commit [mismatch]: expected "${candidate}"`);
      const checked = await validateWithPrismCli(ctx, 'work_audit', payload, { root: '.', workId: node });
      if (!checked.valid) errors.push(...(checked.errors ?? ['work_audit validation failed']));
      return errors.length === 0
        ? { valid: true, errors: [] }
        : { valid: false, errors, repairInstruction: checked.repairInstruction };
    },
  });
  return reply.payload;
}

/** P1-02: bind the full cumulative commit range and its target tree so multi-trial patches never drop earlier attempts. */
async function applyInstructions(search: ChipSearch, trialCommits: string[]) {
  const { ctx, candidate, req: { startCandidate } } = search;
  const ancestry = await ctx.shell('git merge-base --is-ancestor "$PRISM_START_COMMIT" "$PRISM_WIN_COMMIT"', {
    timeoutMs: 15_000,
    env: { PRISM_START_COMMIT: startCandidate, PRISM_WIN_COMMIT: candidate },
  });
  if (ancestry.exitCode !== 0) {
    throw new Error(
      `Winning candidate ${candidate.slice(0, 12)} is not a clean descendant of start commit ${startCandidate.slice(0, 12)}; re-verify required`,
    );
  }
  const treeRes = await ctx.shell('git rev-parse "${PRISM_WIN_COMMIT}^{tree}"', {
    timeoutMs: 15_000,
    env: { PRISM_WIN_COMMIT: candidate },
  });
  const tree = treeRes.exitCode === 0 ? (treeRes.stdout || '').trim() : '';
  return {
    tree,
    hints: {
      apply_hint: trialCommits.length > 1 ? `git cherry-pick ${startCandidate}..${candidate}` : `git cherry-pick ${candidate}`,
      ...(tree ? { verify_tree_cmd: `test "$(git rev-parse HEAD^{tree})" = "${tree}"` } : {}),
    },
  };
}

async function auditAndRecommend(
  search: ChipSearch, attempt: number, stage1: Data, trial: Data, patch: Data,
  refs: { patch: EvidenceRef; trial: EvidenceRef }, auditSchema: JsonSchema,
): Promise<RefineResult> {
  const { ctx, req, candidate, history } = search;
  const { node, startCandidate } = req;
  const gate = trial.gate as Data;
  ctx.phase(`Stage 3 · independent Reviewer audit (${node})`);
  search.progress('AUDITING', `${node} の合格候補を別ベンダー Reviewer で監査中`, attempt, gate);
  const audit = await auditCandidate(search, stage1, trial, patch, auditSchema);
  const auditRef = await search.save(audit);
  const vetoed = String(audit.verdict) === 'VETO';
  const trialCommits = history.map(h => String(h.candidate_commit));
  const apply = vetoed ? null : await applyInstructions(search, trialCommits);
  search.progress(
    vetoed ? 'VETOED' : 'PASS',
    vetoed
      ? `${node} は Reviewer により VETO されました（${candidate.slice(0, 12)}）`
      : `${node} が試行 ${attempt} で合格・監査通過（候補 ${candidate.slice(0, 12)}）`,
    attempt,
    gate,
  );
  return {
    report: {
      ...search.header({
        start_commit: startCandidate,
        parent_commit: trial.parent_commit ?? startCandidate,
        candidate_commit: candidate,
        trial_commits: trialCommits,
        commit_range: `${startCandidate}..${candidate}`,
        ...(apply?.tree ? { winning_tree_sha: apply.tree } : {}),
        patch_sha256: trial.patch_sha256 ?? '',
      }, vetoed ? 'vetoed' : 'chip_recommendation', attempt, trial),
      gate,
      measurement: trial.measurement,
      audit,
      oracle_report: trial,
      history,
      ...apply?.hints,
    },
    archive: search.archive({
      winning_patch: { ...refs.patch },
      winning_oracle: { ...refs.trial },
      audit: { ...auditRef },
    }),
  };
}

/** Stage 2: bounded Builder trials on isolated commits until Pass, stagnation, budget stop or exhaustion. */
async function refine(search: ChipSearch, stage1: Data): Promise<RefineResult> {
  const { ctx, req, work, history, attemptArchives } = search;
  const { node } = req;
  const patchSchema = await fetchWorkSchema(ctx, 'work_design_patch', node);
  const auditSchema = await fetchWorkSchema(ctx, 'work_audit', node);
  let latest = stage1;
  let lastSignature = failureSignature(stage1.gate as Data);
  let stagnant = 0;

  for (let attempt = 1; attempt <= work.maxAttempts && stagnant < work.stagnationLimit; attempt++) {
    search.activeAttempt = attempt;
    search.gate = latest.gate as Data;
    ctx.phase(`Stage 2 · Builder refinement (${node} · attempt ${attempt}/${work.maxAttempts})`);
    search.progress('RUNNING', `${node} を改良中（試行 ${attempt}/${work.maxAttempts}）`, attempt, search.gate);
    const patch = await proposePatch(search, attempt, latest, patchSchema);
    const patchRef = await search.save(patch);
    const rationale = typeof patch.rationale === 'string' ? patch.rationale : '';

    ctx.phase(`Stage 2 · verify patch (${node} · attempt ${attempt}/${work.maxAttempts})`);
    const result = await search.oracle(patch);
    if (result.kind !== 'ok') {
      history.push({ attempt, status: result.kind, candidate_commit: search.candidate, rationale, error: result.error });
      attemptArchives.push({ attempt, status: result.kind, patch: { ...patchRef } });
      if (result.kind !== 'unchanged') return search.budgetStopped(result.error, result.status);
      stagnant++;
      continue;
    }

    const trial = result.report;
    const trialRef = await search.save(trial);
    const gate = trial.gate as Data;
    const parent = search.candidate;
    search.gate = gate;
    search.candidate = String(trial.candidate_commit);
    const deltas = changes(latest.measurement, trial.measurement);
    search.latest = latest = trial;
    history.push({
      attempt,
      status: String(gate.result),
      parent_commit: parent,
      candidate_commit: search.candidate,
      patch_sha256: typeof trial.patch_sha256 === 'string' ? trial.patch_sha256 : '',
      rationale, changed_paths: Array.isArray(patch.files) ? patch.files.filter(record).map(f => f.path) : [],
      measurement_changes: deltas.slice(0, 32), omitted_changes: Math.max(0, deltas.length - 32),
      reasons: Array.isArray(gate.reasons) ? gate.reasons : [],
      margins: record(gate.margins) ? gate.margins : {},
    });
    attemptArchives.push({
      attempt,
      status: String(gate.result),
      candidate_commit: search.candidate,
      patch: { ...patchRef },
      oracle_report: { ...trialRef },
    });
    if (isBudgetHardStop(trial)) return search.budgetStopped(budgetStopReason(trial), trial.compute_budget_status as Data);
    if (gate.result === 'Pass') {
      return auditAndRecommend(search, attempt, stage1, trial, patch, { patch: patchRef, trial: trialRef }, auditSchema);
    }
    const signature = failureSignature(gate);
    stagnant = signature === lastSignature ? stagnant + 1 : 0;
    lastSignature = signature;
  }

  const status = stagnant >= work.stagnationLimit ? 'stagnated' : 'exhausted';
  const attempts = history.length;
  search.progress(status.toUpperCase(), `${node} は ${attempts} 回の試行で未達（${status}）`, attempts, latest.gate as Data);
  return {
    report: {
      ...search.header({ candidate_commit: search.candidate }, status, attempts, latest),
      gate: latest.gate,
      measurement: latest.measurement,
      oracle_report: latest,
      history,
    },
    archive: search.archive(),
  };
}

/** Reverify one committed chip Work against its HG1-frozen oracle and, on Fail, run a bounded scoped refinement. */
export async function runChipRefineBlock(args: Data, ctx: Context): Promise<RefineResult> {
  const req = await readRequest(args, ctx);
  await requireCleanWorktree(ctx);
  const search = new ChipSearch(ctx, req, await loadFrozenWork(ctx, req));
  let result: RefineResult;
  try {
    const verified = await reverify(search);
    result = 'done' in verified ? verified.done : await refine(search, verified.stage1);
  } catch (err) {
    // REG-02: never leave progress at RUNNING. The session ledger stays on disk because this run can be resumed or retried.
    const detail = err instanceof Error ? err.message : String(err);
    const gate: Data = search.gate && typeof search.gate.result === 'string' ? search.gate : { result: 'Fail' };
    try {
      search.progress('FAILED', `${req.node} 実行中に例外で中断: ${detail.slice(0, 140)}`, search.activeAttempt, gate);
    } catch { /* preserve original exception */ }
    throw err;
  }
  return result;
}
