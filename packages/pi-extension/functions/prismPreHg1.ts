import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { isAbsolute, resolve } from 'node:path';
import type { JsonSchema, JsonValue, WorkflowFunction, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';
import { observePreHg1Progress } from './dashboard.ts';
import { runStructuredSubagent, validateWithPrismCli } from './structuredSubagent.ts';

type Context = Readonly<WorkflowFunctionContext>;

type BlockedReason = {
  code: string;
  target: string;
  node: string;
  actual: string;
  threshold: string;
  next_action: string;
  owner: 'ai' | 'human';
};

function formatBlockedSummary(header: string, reasons: BlockedReason[]): string {
  const lines = [header];
  reasons.forEach((r, idx) => {
    const vals = r.actual ? `${r.actual}${r.threshold ? `（${r.threshold}）` : ''}` : r.code;
    lines.push(`  ${idx + 1}. ${r.target}：${vals}`);
    if (r.next_action) lines.push(`     → ${r.next_action}`);
  });
  lines.push('詳しく見る： /prism-dashboard');
  return lines.join('\n');
}

function extractBlockedReasons(raw: unknown): BlockedReason[] {
  if (!Array.isArray(raw)) return [];
  const out: BlockedReason[] = [];
  for (const item of raw.slice(0, 16)) {
    if (!record(item) || typeof item.code !== 'string') continue;
    out.push({
      code: item.code.slice(0, 48),
      target: typeof item.target === 'string' ? item.target.slice(0, 64) : 'Top',
      node: typeof item.node === 'string' ? item.node.slice(0, 48) : '',
      actual: typeof item.actual === 'string' ? item.actual.slice(0, 120) : '',
      threshold: typeof item.threshold === 'string' ? item.threshold.slice(0, 120) : '',
      next_action: typeof item.next_action === 'string' ? item.next_action.slice(0, 220) : '',
      owner: item.owner === 'human' ? 'human' : 'ai',
    });
  }
  return out;
}

const MAX_READ_BYTES = 262_144;
const REQUIRED_HEAD_JSON_FILES = ['prism.json', 'governance/contract.json', 'governance/plan.json'] as const;
const REQUIRED_HEAD_TEXT_FILES = ['governance/dag.yaml', 'governance/budget.yaml'] as const;
const OPTIONAL_HEAD_TEXT_FILES = ['governance/floorplan.yaml'] as const;

function resolvePlanTimeouts(chipContext: Record<string, JsonValue>): { oracleSec: number; evidenceMs: number } {
  const gov = record(chipContext.governance) ? chipContext.governance : null;
  const plan = gov && record(gov['governance/plan.json']) ? gov['governance/plan.json'] : null;
  const tm = plan && record(plan.timeouts) ? plan.timeouts : null;
  const rawOracle = tm && typeof tm.oracle_sec === 'number' && Number.isSafeInteger(tm.oracle_sec) ? tm.oracle_sec : 120;
  const rawEvidence = tm && typeof tm.evidence_sec === 'number' && Number.isSafeInteger(tm.evidence_sec) ? tm.evidence_sec : 240;
  const oracleSec = Math.max(30, Math.min(3600, rawOracle));
  const evidenceSec = Math.max(oracleSec, Math.max(60, Math.min(7200, rawEvidence)));
  return { oracleSec, evidenceMs: evidenceSec * 1000 };
}

function validateOptionalIntentPath(raw: unknown): string | null {
  if (raw === undefined || raw === null || raw === '') return null;
  if (typeof raw !== 'string' || !raw.trim() || raw.length > 512) {
    throw new Error('intent_path must be a non-empty .json path (or omit to skip interview)');
  }
  if (/[\x00-\x1f\x7f]/.test(raw) || !raw.endsWith('.json')) {
    throw new Error('intent_path must be a clean .json path without control characters');
  }
  const parts = raw.split(/[\\/]+/);
  if (parts.includes('..')) {
    throw new Error('intent_path must not contain parent-directory traversal (..)');
  }
  return raw;
}

function readBoundedUtf8(filePath: string): string | null {
  try {
    const buf = readFileSync(filePath);
    if (buf.byteLength > MAX_READ_BYTES) return null;
    return buf.toString('utf8');
  } catch {
    return null;
  }
}

async function checkCleanWorktree(ctx: Context): Promise<string[]> {
  const res = await ctx.shell('git status --porcelain', { timeoutMs: 30_000 });
  if (res.exitCode !== 0) {
    throw new Error(`git status --porcelain failed (exit ${res.exitCode})`);
  }
  const trimmed = res.stdout.trim();
  if (!trimmed) return [];
  return trimmed.split('\n').map(line => line.trimEnd()).filter(Boolean);
}

async function readHeadFile(ctx: Context, rel: string, required: boolean): Promise<string | null> {
  const res = await ctx.shell('git show "HEAD:$PRISM_HEAD_FILE"', {
    timeoutMs: 30_000,
    env: { PRISM_HEAD_FILE: rel },
  });
  if (res.exitCode !== 0) {
    if (!required) return null;
    throw new Error(`Missing required committed file in HEAD: ${rel}`);
  }
  if (Buffer.byteLength(res.stdout, 'utf8') > MAX_READ_BYTES) {
    throw new Error(`Committed file in HEAD exceeds ${MAX_READ_BYTES} bytes: ${rel}`);
  }
  return res.stdout;
}

async function readCommittedChipContext(ctx: Context, intentPath: string | null): Promise<Record<string, JsonValue>> {
  const out: Record<string, JsonValue> = {};
  if (intentPath !== null) {
    const intentAbs = isAbsolute(intentPath) ? intentPath : resolve(intentPath);
    const rawIntent = readBoundedUtf8(intentAbs);
    if (rawIntent === null) {
      throw new Error(`Unable to read intent_path (missing or > ${MAX_READ_BYTES} bytes): ${intentPath}`);
    }
    const parsedIntent: unknown = JSON.parse(rawIntent);
    if (!record(parsedIntent)) {
      throw new Error(`intent_path must contain a JSON object: ${intentPath}`);
    }
    out.intent = parsedIntent;
  } else {
    out.intent = { interview_skipped: true };
  }

  const gov: Record<string, JsonValue> = {};
  for (const rel of REQUIRED_HEAD_JSON_FILES) {
    const raw = await readHeadFile(ctx, rel, true);
    const parsed: unknown = JSON.parse(raw ?? '');
    if (!record(parsed)) {
      throw new Error(`Committed JSON file in HEAD must be an object: ${rel}`);
    }
    gov[rel] = parsed;
  }
  for (const rel of REQUIRED_HEAD_TEXT_FILES) {
    const raw = await readHeadFile(ctx, rel, true);
    gov[rel] = raw ?? '';
  }
  for (const rel of OPTIONAL_HEAD_TEXT_FILES) {
    const raw = await readHeadFile(ctx, rel, false);
    if (raw !== null) gov[rel] = raw;
  }
  out.governance = gov;
  return out;
}

async function archiveJson(ctx: Context, payload: JsonValue) {
  return typeof ctx.evidence === 'function' ? ctx.evidence(canonical(payload)) : undefined;
}

async function runInterviewCheck(ctx: Context, intentPath: string | null): Promise<Record<string, JsonValue>> {
  const baseEnv = cliEnvironment();
  const env: Record<string, string> =
    intentPath !== null ? { ...baseEnv, PRISM_INTENT_PATH: intentPath } : { ...baseEnv };
  const cmd =
    intentPath !== null
      ? '"$PRISM_CLI" interview-check --intent "$PRISM_INTENT_PATH" --root . --json'
      : '"$PRISM_CLI" interview-check --skip-interview --root . --json';
  const res = await ctx.shell(cmd, {
    timeoutMs: 60_000,
    env,
  });
  if (res.exitCode !== 0 && res.exitCode !== 1) {
    throw new Error(`interview-check blocked (exit ${res.exitCode})`);
  }
  const parsed: unknown = JSON.parse(res.stdout);
  if (!record(parsed) || typeof parsed.ready_for_ralplan !== 'boolean') {
    throw new Error('Malformed interview-check report');
  }
  return parsed;
}

async function runCompileGraph(ctx: Context): Promise<Record<string, JsonValue>> {
  const env: Record<string, string> = { ...cliEnvironment() };
  const res = await ctx.shell('"$PRISM_CLI" compile-graph --root . --revision HEAD --json', { timeoutMs: 60_000, env });
  if (res.exitCode !== 0) {
    throw new Error(`compile-graph blocked (exit ${res.exitCode})`);
  }
  const parsed: unknown = JSON.parse(res.stdout);
  if (!record(parsed) || parsed.schema !== 'prism.compiled-graph/v1') {
    throw new Error('Malformed prism.compiled-graph/v1 report');
  }
  return parsed;
}

async function fetchPrismSchema(ctx: Context, schemaName: string): Promise<JsonSchema> {
  const env: Record<string, string> = { ...cliEnvironment(), PRISM_SCHEMA_NAME: schemaName };
  const res = await ctx.shell('"$PRISM_CLI" schema --name "$PRISM_SCHEMA_NAME" --root . --json', {
    timeoutMs: 60_000,
    env,
  });
  if (res.exitCode !== 0) {
    throw new Error(`schema export failed for ${schemaName} (exit ${res.exitCode})`);
  }
  const parsed: unknown = JSON.parse(res.stdout);
  if (!record(parsed) || parsed.type !== 'object' || parsed.additionalProperties !== false) {
    throw new Error(`Malformed strict schema exported for ${schemaName}`);
  }
  return parsed as JsonSchema;
}

async function runDeterministicEvidence(
  ctx: Context,
  minReservePermille: number | null,
  maxWorkers: number,
  timeouts: { oracleSec: number; evidenceMs: number },
): Promise<Record<string, JsonValue>> {
  const baseEnv = cliEnvironment();
  const env: Record<string, string> = {
    ...baseEnv,
    PRISM_MAX_WORKERS: String(maxWorkers),
    PRISM_ORACLE_TIMEOUT: String(timeouts.oracleSec),
  };
  let cmd =
    '"$PRISM_CLI" ralplan-evidence --root . --json ' +
    '--workers "$PRISM_MAX_WORKERS" --timeout "$PRISM_ORACLE_TIMEOUT"';
  if (minReservePermille !== null) {
    env.PRISM_MIN_RESERVE_PERMILLE = String(minReservePermille);
    cmd += ' --min-reserve-permille "$PRISM_MIN_RESERVE_PERMILLE"';
  }
  const res = await ctx.shell(cmd, { timeoutMs: timeouts.evidenceMs, env });
  if (res.exitCode !== 0 && res.exitCode !== 1) {
    throw new Error(`ralplan-evidence blocked (exit ${res.exitCode})`);
  }
  const parsed: unknown = JSON.parse(res.stdout);
  if (!record(parsed) || parsed.schema !== 'prism.ralplan-evidence/v1' || typeof parsed.status !== 'string') {
    throw new Error('Malformed prism.ralplan-evidence/v1 report');
  }
  if (!['EVIDENCE_READY', 'ESCALATED_INFEASIBLE', 'MECHANICAL_BLOCKED'].includes(parsed.status)) {
    throw new Error(`Unexpected ralplan-evidence status: ${parsed.status}`);
  }
  return parsed;
}

async function runRalplanCheck(
  ctx: Context,
  intentPath: string | null,
  ralplanDoc: Record<string, JsonValue>,
  minReservePermille: number | null,
): Promise<Record<string, JsonValue>> {
  const env: Record<string, string> = {
    ...cliEnvironment(),
    ...(intentPath !== null ? { PRISM_INTENT_PATH: intentPath } : {}),
    PRISM_RALPLAN_PAYLOAD: canonical(ralplanDoc),
  };
  let cmd =
    intentPath !== null
      ? 'printf "%s" "$PRISM_RALPLAN_PAYLOAD" | "$PRISM_CLI" ralplan-check --root . --intent "$PRISM_INTENT_PATH" --ralplan - --json'
      : 'printf "%s" "$PRISM_RALPLAN_PAYLOAD" | "$PRISM_CLI" ralplan-check --root . --skip-interview --ralplan - --json';
  if (minReservePermille !== null) {
    env.PRISM_MIN_RESERVE_PERMILLE = String(minReservePermille);
    cmd += ' --min-reserve-permille "$PRISM_MIN_RESERVE_PERMILLE"';
  }
  const res = await ctx.shell(cmd, { timeoutMs: 120_000, env });
  if (res.exitCode !== 0 && res.exitCode !== 1) {
    throw new Error(`ralplan-check blocked (exit ${res.exitCode})`);
  }
  const parsed: unknown = JSON.parse(res.stdout);
  if (!record(parsed) || typeof parsed.freeze_allowed !== 'boolean') {
    throw new Error('Malformed ralplan-check report');
  }
  return parsed;
}

export const prismPreHg1Ralplan: WorkflowFunction = {
  description:
    'Pre-HG1 ralplan (1-5 iterations): clean-worktree guard -> optional interview-check (or essentials check) -> HEAD compile-graph & ralplan-evidence -> CLI-schema Planner/Challenger/Critic -> prism.ralplan/v1 & ralplan-check. No HG1 freeze or approval.',
  input: {
    type: 'object',
    additionalProperties: false,
    properties: {
      intent_path: { type: 'string', minLength: 1, maxLength: 512 },
      skip_interview: { type: 'boolean' },
      max_iterations: { type: 'integer', minimum: 1, maximum: 5 },
      min_reserve_permille: { type: 'integer', minimum: 150, maximum: 500 },
      max_workers: { type: 'integer', minimum: 1, maximum: 8 },
    },
  },
  output: {
    type: 'object',
    additionalProperties: false,
    required: ['report', 'archive'],
    properties: { report: { type: 'object' }, archive: { type: 'object' } },
  },
  async run(args, ctx) {
    const rawIntentPath = args.skip_interview === true ? null : validateOptionalIntentPath(args.intent_path);
    const interviewSkipped = rawIntentPath === null;
    const cliMinReservePermille = typeof args.min_reserve_permille === 'number' ? args.min_reserve_permille : null;
    const maxWorkers = typeof args.max_workers === 'number' ? args.max_workers : 4;
    const maxIterations = typeof args.max_iterations === 'number' ? args.max_iterations : 5;
    if (
      (cliMinReservePermille !== null && (!Number.isSafeInteger(cliMinReservePermille) || cliMinReservePermille < 150 || cliMinReservePermille > 500)) ||
      !Number.isSafeInteger(maxWorkers) ||
      maxWorkers < 1 ||
      maxWorkers > 8 ||
      !Number.isSafeInteger(maxIterations) ||
      maxIterations < 1 ||
      maxIterations > 5
    ) {
      throw new Error(
        'Pre-HG1 arguments invalid: max_iterations in 1..5, max_workers in 1..8, ' +
        'and min_reserve_permille (if provided) in 150..500 (lower reserve must be frozen in governance/budget.yaml)',
      );
    }

    const archive: Record<string, JsonValue> = {};
    const domain = cliEnvironment().PRISM_MODE;
    let projectName = 'prism-chip';
    let commitSha = '0'.repeat(40);
    let workNodes: string[] = ['W_core'];
    let workWaves: string[][] = [['W_core']];
    const trajLog: JsonValue[] = [];
    const emitLive = (opts: {
      action: string;
      outcome: string;
      summary: string;
      skeleton?: string;
      hg1?: string;
      budget?: string;
      workMap?: Record<string, string>;
      blocked?: BlockedReason[];
      preHg1?: Record<string, JsonValue>;
    }) => {
      trajLog.push({
        ts: new Date().toISOString().slice(11, 19) + ' UTC',
        role: 'Pre-HG1',
        model: 'prism.pre-hg1/v1',
        action: opts.action.slice(0, 80),
        outcome: opts.outcome.slice(0, 24),
        summary: opts.summary.slice(0, 240),
        start_s: Math.max(0, trajLog.length - 1),
        duration_s: 1,
        node: opts.hg1 && opts.hg1 !== 'pre_hg1' ? 'hg1' : 'skeleton',
      });
      observePreHg1Progress(ctx, {
        domain,
        project: projectName,
        profile: 'prism.chip-dag-status/v1',
        commit_sha: commitSha,
        work_nodes: workNodes,
        work_waves: workWaves,
        states: {
          skeleton: opts.skeleton ?? 'Pending',
          hg1: opts.hg1 ?? 'pre_hg1',
          freeze: 'unfrozen',
          work: `0 / ${workNodes.length} DryRun`,
          budget: opts.budget ?? 'Pending',
          physical: 'Unverified',
        },
        work: opts.workMap ?? Object.fromEntries(workNodes.map(w => [w, 'Unverified'])),
        basis: 'allocation',
        charts: [],
        ...(opts.blocked?.length ? { blocked_reasons: opts.blocked } : {}),
        ...(opts.preHg1 ? { pre_hg1_summary: opts.preHg1 } : {}),
        trajectory: trajLog.slice(-24),
      });
    };

    // Clean worktree guard: uncommitted edits would drift from HEAD measured by ralplan-evidence.
    const dirtyFiles = await checkCleanWorktree(ctx);
    if (dirtyFiles.length > 0) {
      const blocked: BlockedReason[] = [{
        code: 'DIRTY_WORKTREE',
        target: `${dirtyFiles.length} 件の未コミット変更`,
        node: 'skeleton',
        actual: dirtyFiles.slice(0, 3).join(', '),
        threshold: 'クリーンな作業ツリー（HEAD 一致）',
        next_action: 'governance/* や verify/* の変更を git commit してから再実行してください',
        owner: 'ai',
      }];
      const summaryText = formatBlockedSummary('Pre-HG1 は未コミット変更のため停止しました（推論 0 回）', blocked);
      emitLive({ action: 'Clean Worktree Guard', outcome: 'BLOCKED', summary: summaryText, blocked });
      return {
        report: {
          schema: 'prism.pre-hg1-ralplan/v1',
          status: 'DIRTY_WORKTREE',
          iterations_used: 0,
          snapshot_sha256: '',
          blueprint_sha256: '',
          ralplan_sha256: '',
          challenge_verdict: null,
          critic_verdict: null,
          freeze_allowed: false,
          short_circuited_at: 'dirty_worktree',
          dirty_files: dirtyFiles,
          blocked_reasons: blocked,
          summary_text: summaryText,
          can_promote: false,
          can_approve_from_file: false,
        },
        archive,
      };
    }

    // Stage 0: Optional interview-check (or mandatory 4-field governance essentials check when skipped).
    ctx.phase(interviewSkipped ? 'Pre-HG1 · 0/4 Governance essentials check (interview skipped)' : 'Pre-HG1 · 0/4 Interview clarity check');
    const interview = await runInterviewCheck(ctx, rawIntentPath);
    const intRef = await archiveJson(ctx, interview);
    if (intRef) archive['InterviewCheck.json'] = { ...intRef };
    if (typeof interview.project === 'string' && interview.project) projectName = interview.project;
    if (interview.ready_for_ralplan !== true) {
      const missingEss = Array.isArray(interview.missing_essentials) ? interview.missing_essentials : [];
      const blocked: BlockedReason[] = interviewSkipped && missingEss.length > 0
        ? missingEss.filter(record).map(m => ({
            code: 'INTERVIEW_ESSENTIALS_MISSING',
            target: String(m.label ?? m.field ?? 'Specification').slice(0, 64),
            node: 'skeleton',
            actual: '未設定',
            threshold: '計画必須項目',
            next_action: String(m.next_action ?? 'governance/ に必須項目を記入してください').slice(0, 220),
            owner: 'human' as const,
          }))
        : [{
            code: 'INTERVIEW_INCOMPLETE',
            target: record(interview.next_question) && typeof interview.next_question.dimension === 'string'
              ? interview.next_question.dimension
              : 'Specification',
            node: 'skeleton',
            actual: typeof interview.weighted_clarity_permille === 'number'
              ? `明確度 ${(interview.weighted_clarity_permille / 10).toFixed(1)}%`
              : '曖昧度超過',
            threshold: '曖昧度 <= 15%',
            next_action: record(interview.next_question) && typeof interview.next_question.question === 'string'
              ? interview.next_question.question
              : '未確定の仕様項目を補完するか、skip_interview: true で再実行してください',
            owner: 'human' as const,
          }];
      const statusCode = interviewSkipped ? 'INTERVIEW_ESSENTIALS_MISSING' : 'INTERVIEW_INCOMPLETE';
      const summaryText = formatBlockedSummary(
        interviewSkipped
          ? 'Pre-HG1 は計画に欠かせない必須項目が不足しているため停止しました（推論 0 回）'
          : 'Pre-HG1 は仕様の明確化が未完了のため停止しました（推論 0 回）',
        blocked,
      );
      emitLive({ action: 'Interview / Essentials Gate', outcome: 'BLOCKED', summary: summaryText, blocked });
      return {
        report: {
          schema: 'prism.pre-hg1-ralplan/v1',
          status: statusCode,
          interview_skipped: interviewSkipped,
          iterations_used: 0,
          snapshot_sha256: '',
          blueprint_sha256: '',
          ralplan_sha256: '',
          challenge_verdict: null,
          critic_verdict: null,
          freeze_allowed: false,
          short_circuited_at: 'interview_check',
          blocked_reasons: blocked,
          summary_text: summaryText,
          can_promote: false,
          can_approve_from_file: false,
        },
        archive,
      };
    }

    const intentSha = typeof interview.intent_sha256 === 'string' ? interview.intent_sha256 : '';
    const epochNum = typeof interview.epoch === 'number' && Number.isSafeInteger(interview.epoch) ? interview.epoch : 1;
    const ivClarityPm =
      !interviewSkipped && typeof interview.weighted_clarity_permille === 'number'
        ? interview.weighted_clarity_permille
        : null;
    const ivScoredBy = record(interview.scored_by) ? interview.scored_by : null;

    // Stage 1: Deterministic HEAD context + compile-graph + Feasibility Study + Walking Skeleton BEFORE spending LLM tokens.
    ctx.phase('Pre-HG1 · 1/4 Deterministic compile-graph & ralplan-evidence');
    const chipContext = await readCommittedChipContext(ctx, rawIntentPath);
    const timeouts = resolvePlanTimeouts(chipContext);
    const compiledGraph = await runCompileGraph(ctx);
    const cgRef = await archiveJson(ctx, compiledGraph);
    if (cgRef) archive['CompiledGraph.json'] = { ...cgRef };
    if (Array.isArray(compiledGraph.work_order) && compiledGraph.work_order.length > 0) {
      workNodes = compiledGraph.work_order.filter((w): w is string => typeof w === 'string' && w.startsWith('W_'));
    }
    if (Array.isArray(compiledGraph.parallel_waves) && compiledGraph.parallel_waves.length > 0) {
      workWaves = compiledGraph.parallel_waves.map(wv =>
        Array.isArray(wv) ? wv.filter((w): w is string => typeof w === 'string' && w.startsWith('W_')) : [],
      ).filter(wv => wv.length > 0);
    }
    emitLive({
      action: 'Compile Graph & Evidence',
      outcome: 'RUNNING',
      summary: `${workNodes.length} Works を検出。Feasibility Study と Walking Skeleton を実行中`,
    });

    const evidence = await runDeterministicEvidence(ctx, cliMinReservePermille, maxWorkers, timeouts);
    if (typeof evidence.commit_sha === 'string' && /^[a-f0-9]{40}$/.test(evidence.commit_sha)) {
      commitSha = evidence.commit_sha;
    }
    const snapshotSha = typeof evidence.snapshot_sha256 === 'string' ? evidence.snapshot_sha256 : '';
    const effectiveMinReserve =
      typeof evidence.min_reserve_permille === 'number' && Number.isSafeInteger(evidence.min_reserve_permille)
        ? evidence.min_reserve_permille
        : (cliMinReservePermille ?? 150);
    const evRef = await archiveJson(ctx, evidence);
    if (evRef) archive['RalplanEvidence.json'] = { ...evRef };

    const evBlocked = extractBlockedReasons(evidence.blocked_reasons);
    const evBudgetVerdict = typeof evidence.budget_check_verdict === 'string' ? evidence.budget_check_verdict : 'Pending';
    const evAxisReserves = Array.isArray(evidence.axis_reserves) ? evidence.axis_reserves.filter(record) : [];
    const minRawResPm = evAxisReserves.length > 0
      ? Math.min(...evAxisReserves.map(r => (typeof r.raw_reserve_permille === 'number' ? r.raw_reserve_permille : 0)))
      : null;

    if (evidence.status === 'ESCALATED_INFEASIBLE') {
      const blocked = evBlocked.length > 0 ? evBlocked : [{
        code: 'FEASIBILITY_INFEASIBLE',
        target: 'Feasibility',
        node: 'skeleton',
        actual: 'INFEASIBLE',
        threshold: 'FEASIBLE',
        next_action: '要求仕様・面積枠・電力枠を再交渉してください',
        owner: 'human' as const,
      }];
      const summaryText = formatBlockedSummary('Pre-HG1 は物理成立性検証で止まりました（推論 0 回）', blocked);
      emitLive({
        action: 'Feasibility Study',
        outcome: 'INFEASIBLE',
        summary: summaryText,
        skeleton: 'Fail',
        hg1: 'EXPLORATION_BLOCKED',
        blocked,
        preHg1: {
          interview_clarity_pct: ivClarityPm !== null ? Math.floor(ivClarityPm / 10) : null,
          interview_clarity_permille: ivClarityPm,
          interview_skipped: interviewSkipped,
          feasibility_verdict: 'INFEASIBLE',
          ralplan_status: 'ESCALATED_INFEASIBLE',
          ralplan_iteration: 0,
          ralplan_max_iterations: maxIterations,
          skeleton_status: 'SKIPPED',
          options_compared: 0,
          pre_mortem_bound: 0,
          pre_mortem_total: 0,
          min_reserve_pct: minRawResPm !== null ? Math.floor(minRawResPm / 10) : null,
          min_reserve_permille: minRawResPm,
          required_reserve_permille: effectiveMinReserve,
          freeze_allowed: false,
        },
      });
      return {
        report: {
          schema: 'prism.pre-hg1-ralplan/v1',
          status: 'ESCALATED_INFEASIBLE',
          interview_skipped: interviewSkipped,
          iterations_used: 0,
          snapshot_sha256: snapshotSha,
          blueprint_sha256: '',
          ralplan_sha256: '',
          challenge_verdict: null,
          critic_verdict: null,
          freeze_allowed: false,
          short_circuited_at: 'feasibility_study',
          blocked_reasons: blocked,
          summary_text: summaryText,
          can_promote: false,
          can_approve_from_file: false,
        },
        archive,
      };
    }

    if (evidence.status === 'MECHANICAL_BLOCKED') {
      const blocked = evBlocked.length > 0 ? evBlocked : [{
        code: 'MECHANICAL_BLOCKED',
        target: 'Walking Skeleton',
        node: 'skeleton',
        actual: 'MECHANICAL_BLOCKED',
        threshold: 'EVIDENCE_READY',
        next_action: 'governance/* または verify/*（fixtures 含む）を修正してコミットし、再実行してください',
        owner: 'ai' as const,
      }];
      const summaryText = formatBlockedSummary('Pre-HG1 は機械検査で止まりました（推論 0 回）', blocked);
      const wsEv = record(evidence.walking_skeleton_evidence) ? evidence.walking_skeleton_evidence : {};
      const failedSet = new Set(Array.isArray(wsEv.failed_works) ? wsEv.failed_works.map(String) : []);
      const workMap: Record<string, string> = {};
      for (const w of workNodes) {
        workMap[w] = failedSet.has(w) ? 'Fail' : 'DryRunPass';
      }
      emitLive({
        action: 'Mechanical Evidence Blocked',
        outcome: 'BLOCKED',
        summary: summaryText,
        skeleton: 'Fail',
        hg1: 'pre_hg1',
        budget: evBudgetVerdict,
        workMap,
        blocked,
        preHg1: {
          interview_clarity_pct: ivClarityPm !== null ? Math.floor(ivClarityPm / 10) : null,
          interview_clarity_permille: ivClarityPm,
          interview_skipped: interviewSkipped,
          feasibility_verdict: 'FEASIBLE',
          ralplan_status: 'MECHANICAL_BLOCKED',
          ralplan_iteration: 0,
          ralplan_max_iterations: maxIterations,
          skeleton_status: 'FAIL',
          options_compared: 0,
          pre_mortem_bound: 0,
          pre_mortem_total: 0,
          min_reserve_pct: minRawResPm !== null ? Math.floor(minRawResPm / 10) : null,
          min_reserve_permille: minRawResPm,
          required_reserve_permille: effectiveMinReserve,
          freeze_allowed: false,
        },
      });
      return {
        report: {
          schema: 'prism.pre-hg1-ralplan/v1',
          status: 'MECHANICAL_BLOCKED',
          interview_skipped: interviewSkipped,
          iterations_used: 0,
          snapshot_sha256: snapshotSha,
          blueprint_sha256: '',
          ralplan_sha256: '',
          challenge_verdict: null,
          critic_verdict: null,
          freeze_allowed: false,
          short_circuited_at: 'walking_skeleton',
          blocked_reasons: blocked,
          summary_text: summaryText,
          can_promote: false,
          can_approve_from_file: false,
        },
        archive,
      };
    }

    emitLive({
      action: 'Mechanical Evidence Ready',
      outcome: 'PASS',
      summary: 'Feasibility / Walking Skeleton / Write-Scope 保護確認 PASS。合意ループを開始します',
      skeleton: 'DryRunPass',
      budget: evBudgetVerdict,
    });

    // Export canonical chip-bound JSON Schemas directly from `prism schema --name ... --root .`.
    const plannerSchema = await fetchPrismSchema(ctx, 'planner_blueprint');
    const challengerSchema = await fetchPrismSchema(ctx, 'challenger_review');
    const criticSchema = await fetchPrismSchema(ctx, 'critic_review');

    const completedIterations: JsonValue[] = [];
    let priorFeedback: JsonValue | null = null;
    let lastBlueprintSha = '';
    let lastChallengeVerdict: string | null = null;
    let lastCriticVerdict: string | null = null;

    for (let iteration = 1; iteration <= maxIterations; iteration++) {
      ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 2/4 Planner blueprint`);
      const planRes = await runStructuredSubagent(ctx, {
        role: 'prism-architect',
        mode: 'pre_hg1_plan',
        label: `Pre-HG1 Planner · iter-${iteration}`,
        schemaName: 'planner_blueprint',
        outputSchema: plannerSchema,
        task:
          'Produce a canonical PRISM planner_blueprint JSON grounded in the provided intent, governance files, ' +
          'compiled_graph, and deterministic feasibility/walking-skeleton evidence. Every pre_mortem mitigation_ref ' +
          'must target an existing check/corner/plot_plan/dut_equivalence/write_scope_lock.',
        data: {
          stage: 'pre_hg1_plan',
          iteration,
          min_reserve_permille: effectiveMinReserve,
          snapshot_sha256: snapshotSha,
          interview_check: interview,
          ...chipContext,
          compiled_graph: compiledGraph,
          evidence,
          prior_feedback: priorFeedback,
        },
        validateSemantic: payload => validateWithPrismCli(ctx, 'planner_blueprint', payload, { root: '.' }),
      });
      const blueprint = planRes.payload;
      lastBlueprintSha = planRes.payloadSha256;
      const bpRef = await archiveJson(ctx, blueprint);
      if (bpRef) archive['PreHg1Blueprint.json'] = { ...bpRef };

      // Stage 3: Challenger stress-tests blueprint against deterministic evidence.
      ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 3/4 Challenger review`);
      const challengeRes = await runStructuredSubagent(ctx, {
        role: 'prism-architect',
        mode: 'pre_hg1_challenge',
        label: `Pre-HG1 Challenger · iter-${iteration}`,
        schemaName: 'challenger_review',
        outputSchema: challengerSchema,
        task:
          'Challenge the planner_blueprint against the deterministic Feasibility Study, Walking Skeleton evidence, ' +
          'and governance files. Echo the exact snapshot_sha256. Return REVISE if any assumption or binding is unsupported. ' +
          'Set requires_repo_edit=true ONLY if fixing the issue requires modifying committed governance/* or verify/* files; ' +
          'set requires_repo_edit=false when revising planner_blueprint alone suffices.',
        data: {
          iteration,
          snapshot_sha256: snapshotSha,
          interview_check: interview,
          ...chipContext,
          compiled_graph: compiledGraph,
          blueprint,
          evidence,
        },
        async validateSemantic(payload) {
          if (snapshotSha && payload.snapshot_sha256 !== snapshotSha) {
            return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
          }
          return validateWithPrismCli(ctx, 'challenger_review', payload, { root: '.' });
        },
      });
      const challenge = challengeRes.payload;
      lastChallengeVerdict = String(challenge.verdict);
      const chRef = await archiveJson(ctx, challenge);
      if (chRef) archive['PreHg1Challenge.json'] = { ...chRef };

      if (challenge.verdict === 'REVISE') {
        completedIterations.push({
          iteration: completedIterations.length + 1,
          snapshot_sha256: snapshotSha,
          planner_blueprint: blueprint,
          feasibility_evidence: evidence.feasibility_evidence ?? {},
          walking_skeleton_evidence: evidence.walking_skeleton_evidence ?? {},
          challenger_review: challenge,
          critic_review: {
            model: 'skipped/challenger-revise',
            snapshot_sha256: snapshotSha,
            verdict: 'SKIPPED_CHALLENGER_REVISE',
            requires_repo_edit: false,
            p0_loopholes: [],
            p1_findings: [],
            macro_guards_verified: false,
            rationale: 'Cross-vendor critic skipped because challenger requested revision.',
          },
        });
        if (challenge.requires_repo_edit === true) {
          return {
            report: {
              schema: 'prism.pre-hg1-ralplan/v1',
              status: 'COMMIT_REVISION_REQUIRED',
              requires_repo_edit: true,
              iterations_used: iteration,
              snapshot_sha256: snapshotSha,
              blueprint_sha256: lastBlueprintSha,
              ralplan_sha256: '',
              min_reserve_permille: effectiveMinReserve,
              challenge_verdict: 'REVISE',
              critic_verdict: 'SKIPPED_CHALLENGER_REVISE',
              freeze_allowed: false,
              short_circuited_at: 'challenger_repo_fix',
              can_promote: false,
              can_approve_from_file: false,
            },
            archive,
          };
        }
        priorFeedback = { stage: 'challenger', iteration, report: challenge };
        if (iteration < maxIterations) continue;
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'REVISE_REQUIRED',
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            challenge_verdict: 'REVISE',
            critic_verdict: 'SKIPPED_CHALLENGER_REVISE',
            freeze_allowed: false,
            short_circuited_at: 'challenger',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }

      // Stage 4: Cross-vendor Reviewer independent Critic audit.
      ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 4/4 Cross-vendor critic`);
      const criticRes = await runStructuredSubagent(ctx, {
        role: 'prism-reviewer',
        mode: 'pre_hg1_critic',
        label: `Pre-HG1 Critic · iter-${iteration}`,
        schemaName: 'critic_review',
        outputSchema: criticSchema,
        task:
          'Independently audit the planner_blueprint, deterministic evidence, governance files, and challenger_review. ' +
          'Echo the exact snapshot_sha256. Return REJECT if any P0 loophole, reward-hacking gap, or missing macro guard exists. ' +
          'Set requires_repo_edit=true ONLY if fixing the defect requires modifying committed governance/* or verify/* files; ' +
          'set requires_repo_edit=false when revising planner_blueprint alone suffices.',
        data: {
          iteration,
          snapshot_sha256: snapshotSha,
          interview_check: interview,
          ...chipContext,
          compiled_graph: compiledGraph,
          blueprint,
          evidence,
          challenge,
        },
        async validateSemantic(payload) {
          if (snapshotSha && payload.snapshot_sha256 !== snapshotSha) {
            return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
          }
          return validateWithPrismCli(ctx, 'critic_review', payload, { root: '.' });
        },
      });
      const critic = criticRes.payload;
      lastCriticVerdict = String(critic.verdict);
      const crRef = await archiveJson(ctx, critic);
      if (crRef) archive['PreHg1Critic.json'] = { ...crRef };

      completedIterations.push({
        iteration: completedIterations.length + 1,
        snapshot_sha256: snapshotSha,
        planner_blueprint: blueprint,
        feasibility_evidence: evidence.feasibility_evidence ?? {},
        walking_skeleton_evidence: evidence.walking_skeleton_evidence ?? {},
        challenger_review: challenge,
        critic_review: critic,
      });

      if (critic.verdict === 'APPROVE' && critic.macro_guards_verified === true) {
        const ralplanDoc: Record<string, JsonValue> = {
          schema: 'prism.ralplan/v1',
          project: projectName,
          epoch: epochNum,
          intent_sha256: intentSha,
          interview_skipped: interviewSkipped,
          ...(ivScoredBy ? { interview_scored_by: ivScoredBy } : {}),
          min_reserve_permille: effectiveMinReserve,
          ...(record(evidence.reserve_policy) ? { reserve_policy: evidence.reserve_policy } : {}),
          max_iterations: maxIterations,
          status: 'CONSENSUS_APPROVED',
          iterations: completedIterations,
        };
        const ralplanSha = createHash('sha256').update(canonical(ralplanDoc)).digest('hex');
        const rpRef = await archiveJson(ctx, ralplanDoc);
        if (rpRef) archive['Ralplan.json'] = { ...rpRef };

        const gate = await runRalplanCheck(ctx, rawIntentPath, ralplanDoc, cliMinReservePermille);
        const gateRef = await archiveJson(ctx, gate);
        if (gateRef) archive['RalplanCheck.json'] = { ...gateRef };

        if (gate.freeze_allowed === true) {
          emitLive({
            action: `Consensus Approved (Iter ${iteration})`,
            outcome: 'PASS',
            summary: 'Planner / Challenger / Cross-Vendor Critic 合意と ralplan-check を通過。HG1 資料生成が可能です',
            skeleton: 'DryRunPass',
            hg1: 'READY_TO_FREEZE',
            budget: evBudgetVerdict,
            preHg1: {
              interview_clarity_pct: ivClarityPm !== null ? Math.floor(ivClarityPm / 10) : null,
              interview_clarity_permille: ivClarityPm,
              interview_skipped: interviewSkipped,
              feasibility_verdict: 'FEASIBLE',
              ralplan_status: 'CONSENSUS_APPROVED',
              ralplan_iteration: iteration,
              ralplan_max_iterations: maxIterations,
              skeleton_status: 'PASS',
              options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
              pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
              pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
              min_reserve_pct: minRawResPm !== null ? Math.floor(minRawResPm / 10) : null,
              min_reserve_permille: minRawResPm,
              required_reserve_permille: effectiveMinReserve,
              freeze_allowed: true,
            },
          });
          return {
            report: {
              schema: 'prism.pre-hg1-ralplan/v1',
              status: 'READY_FOR_HG1_DOSSIER',
              interview_skipped: interviewSkipped,
              iterations_used: iteration,
              snapshot_sha256: snapshotSha,
              blueprint_sha256: lastBlueprintSha,
              ralplan_sha256: ralplanSha,
              min_reserve_permille: effectiveMinReserve,
              challenge_verdict: lastChallengeVerdict,
              critic_verdict: lastCriticVerdict,
              freeze_allowed: true,
              short_circuited_at: null,
              can_promote: false,
              can_approve_from_file: false,
            },
            archive,
          };
        }

        priorFeedback = { stage: 'ralplan_check', iteration, gate };
        if (iteration < maxIterations) continue;
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'RALPLAN_CHECK_BLOCKED',
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: ralplanSha,
            min_reserve_permille: effectiveMinReserve,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            freeze_allowed: false,
            short_circuited_at: 'ralplan_check',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }

      if (critic.verdict === 'REJECT' && critic.requires_repo_edit === true) {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'COMMIT_REVISION_REQUIRED',
            requires_repo_edit: true,
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            min_reserve_permille: effectiveMinReserve,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            freeze_allowed: false,
            short_circuited_at: 'critic_repo_fix',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }

      priorFeedback = { stage: 'critic', iteration, report: critic };
      if (iteration >= maxIterations) {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'CRITIC_REJECTED',
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            freeze_allowed: false,
            short_circuited_at: null,
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }
    }

    return {
      report: {
        schema: 'prism.pre-hg1-ralplan/v1',
        status: 'CRITIC_REJECTED',
        iterations_used: maxIterations,
        snapshot_sha256: snapshotSha,
        blueprint_sha256: lastBlueprintSha,
        ralplan_sha256: '',
        challenge_verdict: lastChallengeVerdict,
        critic_verdict: lastCriticVerdict,
        freeze_allowed: false,
        short_circuited_at: null,
        can_promote: false,
        can_approve_from_file: false,
      },
      archive,
    };
  },
};
