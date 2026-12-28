import type { JsonValue, WorkflowFunction } from 'pi-extensible-workflows/types';
import { record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';
import { observePreHg1Progress, setPreHg1WorkflowActive } from './dashboard.ts';
import {
  type ApprovedRelaxation,
  type Context,
  type FindingItem,
  archiveJson,
  checkCleanWorktree,
  loadApprovedRelaxations,
  readCommittedChipContext,
  resolveHeadCommitSha,
  resolvePlanTimeouts,
  runCompileGraph,
  runInterviewCheck,
  validateOptionalIntentPath, validateSafeExternalPath,
} from './preHg1Cli.ts';
import { runConsensusLoop } from './preHg1Consensus.ts';
import {
  type ActiveRoleState,
  type BlockedReason,
  type IterationView,
  type PipelineStage,
  buildInterviewDetail,
  buildRoleModels,
  formatBlockedSummary,
  parseBudgetChartsFromYaml,
} from './preHg1Dashboard.ts';
import { collectInitialEvidence, guardModelPolicy, guardOwnerBaseline, handleQuotaError, probeRoleModels } from './preHg1Repair.ts';
import { externalRecord } from './preHg1Review.ts';
import { persistHeadlessReport, resolveHeadlessArgs } from './preHg1Resume.ts';
import { isNonRetryableModelError } from './structuredSubagent.ts';
export type Fields = Record<string, JsonValue>;
export type WorkflowResult = { report: Fields; archive: Fields };
type PreHg1Options = ReturnType<typeof parseOptions>;
type LiveRow = {
  role?: string;
  model?: string;
  action: string;
  outcome: string;
  summary: string;
  node?: string;
  startMs?: number;
  durationS?: number | null;
  ralplanState?: string;
  skeleton?: string;
  hg1?: string;
  budget?: string;
  workMap?: Record<string, string>;
  blocked?: BlockedReason[];
  preHg1?: Fields;
};
export const prismPreHg1Ralplan: WorkflowFunction = {
  description:
    'Pre-HG1 ralplan (1-50 timeboxed steps): clean-worktree guard -> mandatory intent_path or explicit skip_interview: true -> HEAD compile-graph & cached/full ralplan-evidence -> optional 1-finding-per-step scoped repair & relaxation diff guard -> CLI-schema Planner/Challenger/Critic -> prism.ralplan/v1 & ralplan-check. No HG1 freeze or approval.',
  input: {
    type: 'object',
    additionalProperties: false,
    properties: {
      intent_path: { type: 'string', minLength: 1, maxLength: 512 },
      skip_interview: { type: 'boolean' },
      max_iterations: { type: 'integer', minimum: 1, maximum: 50 },
      step_sec: { type: 'integer', minimum: 1, maximum: 3600 },
      total_sec: { type: 'integer', minimum: 1, maximum: 86400 },
      stall_steps: { type: 'integer', minimum: 1, maximum: 10 },
      wrap_up_sec: { type: 'integer', minimum: 1, maximum: 600 },
      min_reserve_permille: { type: 'integer', minimum: 150, maximum: 500 },
      max_workers: { type: 'integer', minimum: 1, maximum: 8 },
      prior_review_path: { type: 'string', minLength: 1, maxLength: 512 },
      prior_guards_path: { type: 'string', minLength: 1, maxLength: 512 },
      base_revision: { type: 'string', minLength: 1, maxLength: 120 },
      allow_relaxation: { type: 'boolean' },
      approved_relaxations_path: { type: 'string', minLength: 1, maxLength: 512 },
      approved_relaxations: {
        type: 'array',
        maxItems: 64,
        items: {
          type: 'object',
          additionalProperties: false,
          required: ['file', 'target'],
          properties: {
            file: { type: 'string', minLength: 1, maxLength: 220 },
            target: { type: 'string', minLength: 1, maxLength: 120 },
            before: { type: 'string', maxLength: 240 },
            after: { type: 'string', maxLength: 240 },
            reason: { type: 'string', maxLength: 240 },
          },
        },
      },
      auto_repair_steps: { type: 'boolean' },
      fast_check_steps: { type: 'boolean' },
      cache_dir: { type: 'string', minLength: 1, maxLength: 512 },
      resume_dir: { type: 'string', minLength: 1, maxLength: 512 },
      sectional_planner: { type: 'boolean' },
      audit_oracles: { type: 'boolean' },
      probe_models: { type: 'boolean' },
      findings: {
        type: 'array',
        maxItems: 50,
        items: {
          type: 'object',
          additionalProperties: false,
          required: ['id', 'summary'],
          properties: {
            id: { type: 'string', minLength: 1, maxLength: 64 },
            summary: { type: 'string', minLength: 1, maxLength: 300 },
            priority: { type: 'integer', minimum: 0, maximum: 10 },
            order: { type: 'integer', minimum: 0, maximum: 1000 },
            file: { type: 'string', minLength: 1, maxLength: 220 },
            line_hint: { type: 'string', minLength: 1, maxLength: 120 },
            files: { type: 'array', maxItems: 16, items: { type: 'string', minLength: 1, maxLength: 220 } },
          },
        },
      },
    },
  },
  output: { type: 'object', additionalProperties: false, required: ['report', 'archive'], properties: { report: { type: 'object' }, archive: { type: 'object' } } },
  async run(args, ctx) {
    const opts = parseOptions(resolveHeadlessArgs(args));
    setPreHg1WorkflowActive(ctx, true);
    try { return await runPreHg1Workflow(new PreHg1Run(ctx, opts)); } finally { setPreHg1WorkflowActive(ctx, false); }
  },
};
function parseFindings(raw: JsonValue | undefined): FindingItem[] {
  return (Array.isArray(raw) ? raw : [])
    .filter((f): f is Fields => record(f) && typeof f.id === 'string' && typeof f.summary === 'string')
    .map(f => {
      const fileList = Array.isArray(f.files) ? f.files.filter((x): x is string => typeof x === 'string').slice(0, 16) : [];
      if (typeof f.file === 'string' && f.file.trim() && !fileList.includes(f.file.trim())) {
        fileList.unshift(f.file.trim());
      }
      return {
        id: String(f.id).slice(0, 64),
        summary: String(f.summary).slice(0, 300),
        priority: typeof f.priority === 'number' && Number.isSafeInteger(f.priority) ? f.priority : 1,
        ...(typeof f.order === 'number' && Number.isSafeInteger(f.order) ? { order: f.order } : {}),
        ...(typeof f.line_hint === 'string' && f.line_hint.trim() ? { line_hint: f.line_hint.trim().slice(0, 120) } : {}),
        files: fileList.slice(0, 16),
      };
    })
    .sort(
      (a, b) =>
        (a.order ?? 1_000_000) - (b.order ?? 1_000_000) ||
        a.priority - b.priority ||
        a.id.localeCompare(b.id),
    );
}
function parseOptions(args: Readonly<Fields>) {
  const hasIntentArg = args.intent_path !== undefined && args.intent_path !== null && args.intent_path !== '';
  const explicitSkip = args.skip_interview === true;
  if (hasIntentArg && explicitSkip) {
    throw new Error('intent_path and skip_interview: true are mutually exclusive');
  }
  const num = (value: JsonValue | undefined) => (typeof value === 'number' ? value : null);
  const text = (value: JsonValue | undefined) => (typeof value === 'string' && value.trim() ? value.trim() : null);
  const initialFindings = parseFindings(args.findings);
  const opts = {
    rawIntentPath: hasIntentArg ? validateOptionalIntentPath(args.intent_path) : null,
    interviewSkipped: explicitSkip,
    interviewUnspecified: !hasIntentArg && !explicitSkip,
    cliMinReservePermille: num(args.min_reserve_permille),
    maxWorkers: num(args.max_workers) ?? 4,
    maxIterations: num(args.max_iterations),
    stepSec: num(args.step_sec),
    totalSec: num(args.total_sec),
    stallSteps: num(args.stall_steps),
    wrapUpSec: num(args.wrap_up_sec),
    priorReviewPath: validateSafeExternalPath(args.prior_review_path, 'prior_review_path'),
    priorGuardsPath: validateSafeExternalPath(args.prior_guards_path, 'prior_guards_path'),
    baseRevision: text(args.base_revision),
    allowRelaxation: args.allow_relaxation === true,
    approvedRelaxations: loadApprovedRelaxations(args.approved_relaxations, validateSafeExternalPath(args.approved_relaxations_path, 'approved_relaxations_path')),
    autoRepairSteps: args.auto_repair_steps === true || initialFindings.length > 0,
    fastCheckSteps: args.fast_check_steps === true,
    cacheDir: validateSafeExternalPath(args.cache_dir, 'cache_dir'),
    resumeDir: validateSafeExternalPath(args.resume_dir, 'resume_dir'),
    sectionalPlanner: args.sectional_planner === true,
    auditOracles: args.audit_oracles === true,
    probeModels: args.probe_models !== false,
    initialFindings,
  };
  if (opts.autoRepairSteps) {
    if (!opts.cacheDir && !opts.resumeDir) throw new Error('Autonomous repair requires external cache_dir or resume_dir');
    if (opts.allowRelaxation || opts.approvedRelaxations.some(a => a.before === undefined || a.after === undefined))
      throw new Error('Autonomous repair requires exact file, target, before, after permissions');
  }
  const outside = (value: number | null, low: number, high: number) =>
    value !== null && (!Number.isSafeInteger(value) || value < low || value > high);
  if (
    outside(opts.cliMinReservePermille, 150, 500) || outside(opts.maxWorkers, 1, 8) || outside(opts.maxIterations, 1, 50) ||
    outside(opts.stepSec, 1, 3600) || outside(opts.totalSec, 1, 86400) || outside(opts.stallSteps, 1, 10) || outside(opts.wrapUpSec, 1, 600)
  ) {
    throw new Error(
      'Pre-HG1 arguments invalid: max_iterations in 1..50, max_workers in 1..8, ' +
      'step_sec in 1..3600, total_sec in 1..86400, stall_steps in 1..10, ' +
      'and min_reserve_permille (if provided) in 150..500 (lower reserve must be frozen in governance/budget.yaml)',
    );
  }
  return opts;
}

/** Mutable state and live telemetry of one Pre-HG1 run, shared by the interview, repair and consensus stages. */
export class PreHg1Run {
  readonly ctx: Context;
  readonly opts: PreHg1Options;
  readonly archive: Fields = {};
  readonly domain = cliEnvironment().PRISM_MODE;
  readonly runStartMs = Date.now();
  // Limits: an explicit argument wins over governance/plan.json, which wins over the default.
  maxIterations: number;
  stepSec: number;
  totalSec: number;
  stallSteps: number;
  wrapUpSec: number;
  // Repair queue and handoff between timeboxed steps.
  readonly findingQueue: FindingItem[];
  readonly consecutiveTimeouts: Record<string, number> = {};
  readonly findingRepeatCounts: Record<string, number> = {};
  currentFindingLabel = '';
  timeoutHandoffs = 0;
  lastHandoff: Fields | null = null;
  review: Fields | null = null;
  priorIssueIds: string[] = [];
  reviewDir: string | null = null;
  priorGuards: Fields | null = null;
  planEpoch = 1;
  lastConditionDiff: Fields | null = null;
  baselineSummaries: Fields[] = [];
  repairedInRun = false;
  partialBlueprint: Fields = {};
  completedSections: string[] = [];
  resumedFromCheckpoint = false;
  currentStepIndex = 0;
  currentStepStartMs = Date.now();
  modelProbeCount = 0;
  // Committed chip context and mechanical evidence.
  commitSha = '0'.repeat(40);
  projectName = 'prism-chip';
  workNodes: string[] = ['W_core'];
  workWaves: string[][] = [['W_core']];
  integrationLabel = 'I_top · 統合';
  interview: Fields = {};
  chipContext: Fields = {};
  compiledGraph: Fields = {};
  timeouts = { oracleSec: 120, evidenceMs: 240_000 };
  evidence: Fields = {};
  snapshotSha = '';
  effectiveMinReserve = 150;
  minRawReservePermille: number | null = null;
  budgetVerdict = 'Pending';
  lastCacheHits: string[] = [];
  lastCheckMode: 'full' | 'fast' = 'full';
  // Consensus results.
  architect = { name: 'prism-architect', alias: '', vendor: 'unassigned' };
  challenger = { name: 'prism-challenger', alias: '', vendor: 'unassigned' };
  reviewer = { name: 'prism-reviewer', alias: '', vendor: 'unassigned' };
  lastBlueprintSha = ''; lastChallengeVerdict: string | null = null; lastCriticVerdict: string | null = null;
  // Dashboard view.
  budgetCharts: JsonValue[] = [];
  roleModelsDoc: Fields | null = null;
  interviewDetail: Fields | null = null;
  activeRole: ActiveRoleState | null = null;
  readonly trajLog: JsonValue[] = [];
  readonly iterationViews: IterationView[] = [];
  readonly workerSnapshots: JsonValue[] = [];
  readonly pipelineStages: PipelineStage[] = [
    { id: 'interview', label: '聞き取り（曖昧なら必須）', optional: true, status: 'not_run' },
    { id: 'plan', label: '計画（HG1 必須）', required: true, status: 'not_run' },
    { id: 'evidence', label: '機械検査', status: 'not_run' },
    { id: 'challenge', label: '反論', status: 'not_run' },
    { id: 'critic', label: '監査（別ベンダー）', status: 'not_run' },
    { id: 'consensus', label: '合意', status: 'not_run' },
    { id: 'hg1_dossier', label: 'HG1 の資料', status: 'not_run' },
  ];
  constructor(ctx: Context, opts: PreHg1Options) {
    this.ctx = ctx;
    this.opts = opts;
    this.maxIterations = opts.maxIterations ?? 5;
    this.stepSec = opts.stepSec ?? 600;
    this.totalSec = opts.totalSec ?? 14_400;
    this.stallSteps = opts.stallSteps ?? 3;
    this.wrapUpSec = opts.wrapUpSec ?? Math.min(120, Math.max(1, Math.floor(this.stepSec / 3)));
    this.findingQueue = opts.initialFindings.map(f => ({ ...f, files: [...f.files] }));
  }
  get stepTimeoutMs() {
    return this.stepSec * 1000;
  }
  get stepWrapUpMs() {
    return Math.min(this.wrapUpSec * 1000, Math.max(1000, Math.floor(this.stepTimeoutMs / 2)));
  }
  secondsSince(startMs: number) {
    return Math.max(1, Math.round((Date.now() - startMs) / 1000));
  }
  async save(name: string, payload: JsonValue) {
    const ref = await archiveJson(this.ctx, payload);
    if (ref) this.archive[name] = { ...ref };
  }
  setStage(id: string, patch: Partial<PipelineStage>) {
    const st = this.pipelineStages.find(s => s.id === id);
    if (st) Object.assign(st, patch);
  }
  upsertWorker(id: string, role: string, state: string, who: { name: string; vendor: string }) {
    const entry: Fields = { id, role, state, node: 'ralplan', model: who.name, vendor: who.vendor };
    const idx = this.workerSnapshots.findIndex(w => record(w) && w.id === id);
    if (idx >= 0) this.workerSnapshots[idx] = entry;
    else this.workerSnapshots.push(entry);
  }
  /** Build the terminal workflow result. The authority flags are fixed here: no stage can promote or approve. */
  finish(status: string, shortCircuitedAt: string | null, parts: {
    used?: number;
    interview?: boolean;
    repoEdit?: boolean;
    stalled?: string;
    ralplanSha?: string;
    reserve?: boolean;
    critic?: string | null;
    detail?: Fields;
    freeze?: boolean;
    tail?: Fields;
  } = {}): WorkflowResult {
    return {
      report: {
        schema: 'prism.pre-hg1-ralplan/v1',
        status,
        ...(parts.interview === false ? {} : { interview_skipped: this.opts.interviewSkipped }),
        ...(parts.repoEdit ? { requires_repo_edit: true } : {}),
        iterations_used: parts.used ?? 0,
        ...(parts.stalled === undefined ? {} : { stalled_finding: parts.stalled }),
        snapshot_sha256: this.snapshotSha,
        blueprint_sha256: this.lastBlueprintSha,
        ralplan_sha256: parts.ralplanSha ?? '',
        ...(parts.reserve ? { min_reserve_permille: this.effectiveMinReserve } : {}),
        challenge_verdict: this.lastChallengeVerdict,
        critic_verdict: parts.critic === undefined ? this.lastCriticVerdict : parts.critic,
        ...parts.detail,
        freeze_allowed: parts.freeze === true,
        short_circuited_at: shortCircuitedAt,
        ...parts.tail,
        can_promote: false,
        can_approve_from_file: false,
      },
      archive: this.archive,
    };
  }
  /** `finish` for an interrupted timeboxed step: always reports how the work was handed off. */
  finishStep(status: string, shortCircuitedAt: string, used: number, stalled?: string, detail: Fields = {}) {
    return this.finish(status, shortCircuitedAt, {
      used, stalled, reserve: true,
      detail: { timeout_handoffs: this.timeoutHandoffs, handoff: this.lastHandoff, ...detail },
    });
  }
  preHg1Summary(patch: Fields): Fields {
    const { interview, minRawReservePermille: raw } = this;
    const clarity = !this.opts.interviewSkipped && typeof interview.weighted_clarity_permille === 'number'
      ? interview.weighted_clarity_permille
      : null;
    const scoredBy = record(interview.scored_by) ? interview.scored_by : null;
    return {
      interview_clarity_pct: clarity !== null ? Math.floor(clarity / 10) : null,
      interview_clarity_permille: clarity,
      interview_skipped: this.opts.interviewSkipped,
      interview_scored_by: scoredBy ? `${String(scoredBy.role ?? 'unspecified')}/${String(scoredBy.agent ?? 'unspecified')}` : '',
      feasibility_verdict: 'FEASIBLE',
      ralplan_status: 'RUNNING',
      ralplan_iteration: 0,
      ralplan_max_iterations: this.maxIterations,
      skeleton_status: 'PENDING',
      options_compared: 0,
      pre_mortem_bound: 0,
      pre_mortem_total: 0,
      min_reserve_pct: raw !== null ? Math.floor(raw / 10) : null,
      min_reserve_permille: raw,
      required_reserve_permille: this.effectiveMinReserve,
      freeze_allowed: false,
      ...patch,
    };
  }
  private recordTrajectory(row: LiveRow) {
    const entry: Fields = {
      ts: new Date().toISOString().slice(11, 19) + ' UTC',
      role: (row.role ?? 'Pre-HG1').slice(0, 24),
      model: (row.model ?? 'prism.pre-hg1/v1').slice(0, 64),
      action: row.action.slice(0, 80),
      outcome: row.outcome.slice(0, 24),
      summary: row.summary.slice(0, 240),
      start_s: Math.max(0, Math.floor(((row.startMs ?? Date.now()) - this.runStartMs) / 1000)),
      duration_s: row.durationS === undefined ? null : row.durationS,
      node: (row.node ?? (row.hg1 && row.hg1 !== 'plan_incomplete' && row.hg1 !== 'pre_hg1' ? 'hg1' : 'ralplan')).slice(0, 40),
    };
    // A finished row replaces the latest RUNNING row of the same role instead of leaving it open.
    const open = entry.outcome === 'RUNNING' ? -1 : this.trajLog.findLastIndex(prev =>
      record(prev) && prev.outcome === 'RUNNING' && prev.role === entry.role &&
      (prev.node === entry.node || prev.start_s === entry.start_s));
    if (open >= 0) this.trajLog[open] = entry;
    else this.trajLog.push(entry);
  }
  emitLive(row: LiveRow) {
    this.recordTrajectory(row);
    const { pipelineStages: stages, workNodes, activeRole } = this;
    const consensusDone = stages.find(s => s.id === 'consensus')?.status === 'done';
    const derivedRalplan = consensusDone
      ? 'done'
      : activeRole
        ? 'running'
        : (stages.some(s => s.status === 'stopped') ? 'stopped' : (stages.some(s => s.status === 'revised') ? 'revised' : 'not_run'));
    const wavesTxt = this.workWaves.map(wv => `[${wv.join(', ')}]`).join(' → ');
    const now = Date.now();
    observePreHg1Progress(this.ctx, {
      domain: this.domain,
      project: this.projectName,
      profile: 'prism.chip-dag-status/v1',
      commit_sha: this.commitSha,
      work_nodes: workNodes,
      work_waves: this.workWaves,
      integration_label: this.integrationLabel,
      dag_label: `${this.projectName} DAG · Interview → Ralplan → G1 → ${wavesTxt} → A_budget_check / ${this.integrationLabel} → HG2`.slice(0, 160),
      states: {
        interview: stages.find(s => s.id === 'interview')?.status ?? 'not_run',
        ralplan: row.ralplanState ?? derivedRalplan,
        skeleton: row.skeleton ?? 'Pending',
        hg1: row.hg1 ?? (consensusDone ? 'READY_TO_FREEZE' : 'plan_incomplete'),
        freeze: 'unfrozen',
        work: `0 / ${workNodes.length} DryRun`,
        budget: row.budget === 'Pass' || row.budget === 'Valid' ? 'DryRunPass' : (row.budget ?? 'Pending'),
        physical: 'Unverified',
      },
      work: row.workMap ?? Object.fromEntries(workNodes.map(w => [w, 'Unverified'])),
      basis: this.budgetCharts.length > 0 ? 'allocation' : 'empty',
      charts: this.budgetCharts,
      workers: this.workerSnapshots.slice(-16),
      pre_hg1_pipeline: {
        stages: stages.map(s => ({ ...s })),
        ...(activeRole ? { active_role: { ...activeRole } } : {}),
      },
      ralplan_timebox: {
        current_finding: this.currentFindingLabel,
        step_index: this.currentStepIndex,
        max_steps: this.maxIterations,
        step_sec: this.stepSec,
        step_remaining_s: Math.max(0, Math.round(this.stepSec - (now - this.currentStepStartMs) / 1000)),
        total_sec: this.totalSec,
        total_remaining_s: Math.max(0, Math.round(this.totalSec - (now - this.runStartMs) / 1000)),
        remaining_findings_count: this.findingQueue.length,
        timeout_handoffs: this.timeoutHandoffs,
        cache_hits: this.lastCacheHits.slice(0, 16),
        check_mode: this.lastCheckMode,
      },
      ...(this.roleModelsDoc ? { role_models: this.roleModelsDoc } : {}),
      ...(this.interviewDetail ? { interview_detail: this.interviewDetail } : {}),
      ...(this.iterationViews.length > 0 ? { ralplan_iterations: this.iterationViews.map(it => ({ ...it })) } : {}),
      ...(row.blocked?.length ? { ...(row.blocked.length > 16 ? { blocked_reason_count: row.blocked.length } : {}), blocked_reasons: row.blocked.slice(0, 16) } : {}),
      ...(row.preHg1 ? { pre_hg1_summary: row.preHg1 } : {}),
      trajectory: this.trajLog.slice(-24),
    });
  }
  // PHY-008: Ensure any unhandled error (e.g. untrusted project, timeout, schema/CLI failure)
  // immediately clears activeRole and transitions every RUNNING stage/worker/trajectory row to ERROR/stopped.
  emitFatalError(err: unknown) {
    const errMsg = (err instanceof Error ? err.message : String(err)).replace(/\s+/g, ' ').trim().slice(0, 220) || 'Unexpected Pre-HG1 error';
    const failed = this.activeRole;
    this.activeRole = null;
    const nowMs = Date.now();
    for (const st of this.pipelineStages) {
      if (st.status !== 'running') continue;
      const elapsed_s = this.secondsSince(st.started_at_ms ?? this.runStartMs);
      Object.assign(st, { status: 'stopped', elapsed_s, started_at_ms: undefined, detail: 'エラー停止' });
    }
    for (const w of this.workerSnapshots) {
      if (record(w) && w.state === 'running') w.state = 'failed';
    }
    for (const it of this.iterationViews) {
      if (it.status === 'RUNNING') it.status = 'STOPPED';
    }
    const role = failed
      ? (failed.role === 'planner' ? 'Planner' : failed.role === 'challenger' ? 'Challenger' : 'Critic')
      : 'Pre-HG1';
    const startMs = failed?.started_at_ms ?? this.runStartMs;
    const untrusted = /trusted launch project|project.*untrusted/i.test(errMsg);
    const blocked: BlockedReason = {
      code: untrusted ? 'PROJECT_UNTRUSTED' : 'PRE_HG1_RUNTIME_ERROR',
      target: failed?.role_label || (untrusted ? 'Pi Project Trust' : 'Pre-HG1'),
      node: 'ralplan',
      actual: errMsg.slice(0, 120),
      threshold: untrusted ? 'Pi で信頼済みプロジェクト' : '正常終了',
      next_action: untrusted
        ? '対話モードの Pi で /trust を承認するか、prism launch ... -- --approve (-a) で再起動してください'
        : 'エラー内容と実行環境を確認して再実行してください',
      owner: 'human',
    };
    // Close any lingering RUNNING trajectory entries before emitting the terminal ERROR row.
    this.trajLog.forEach((prev, idx) => {
      if (record(prev) && prev.outcome === 'RUNNING' && prev.role !== role) {
        const startS = typeof prev.start_s === 'number' ? prev.start_s : 0;
        const elapsedTotal = Math.max(1, Math.floor((nowMs - this.runStartMs) / 1000) - startS);
        this.trajLog[idx] = { ...prev, outcome: 'ERROR', duration_s: elapsedTotal };
      }
    });
    try {
      this.emitLive({
        role,
        model: failed?.model || 'prism.pre-hg1/v1',
        action: failed ? `${failed.role_label} · ${failed.iteration} 周目 エラー停止` : 'Pre-HG1 エラー停止',
        outcome: 'ERROR',
        summary: errMsg,
        node: 'ralplan',
        startMs,
        durationS: this.secondsSince(startMs),
        ralplanState: 'stopped',
        hg1: 'plan_incomplete',
        blocked: [blocked],
      });
    } catch {
      // Never mask the original workflow exception if telemetry persistence fails.
    }
  }
}

/** Do NOT auto-skip the interview when neither intent_path nor skip_interview: true is provided! */
function requireInterviewChoice(run: PreHg1Run): WorkflowResult {
  run.setStage('interview', { status: 'stopped', detail: 'intent_path または明示 skip 未指定' });
  const blocked: BlockedReason[] = [{
    code: 'INTERVIEW_REQUIRED',
    target: 'Pre-HG1 Stage 1 (prism-interview)',
    node: 'interview',
    actual: 'intent_path / skip_interview 未指定',
    threshold: 'intent_path 指定、または明示的な skip_interview: true',
    next_action:
      '(1) prism-interview で intent_spec.json を作成し {"intent_path": "/abs/path/intent.json"} で実行するか、' +
      '(2) 仕様に曖昧さが無いことを人間が確認した上で明示的に {"skip_interview": true} を指定してください',
    owner: 'human',
  }];
  const summary = formatBlockedSummary(
    'Pre-HG1 は intent_path も skip_interview: true も指定されていないため停止しました（自動スキップ禁止・推論 0 回）',
    blocked,
  );
  run.emitLive({ action: 'Interview Gate (Explicit Choice Required)', outcome: 'BLOCKED', summary, node: 'interview', blocked });
  return run.finish('INTERVIEW_REQUIRED', 'interview_required', { tail: { blocked_reasons: blocked, summary_text: summary } });
}

/** Clean worktree guard: uncommitted edits would drift from HEAD measured by ralplan-evidence. */
async function guardCleanWorktree(run: PreHg1Run): Promise<WorkflowResult | null> {
  const dirtyFiles = await checkCleanWorktree(run.ctx);
  if (dirtyFiles.length === 0) return null;
  run.setStage('evidence', { status: 'stopped', detail: '未コミット変更あり' });
  const blocked: BlockedReason[] = [{
    code: 'DIRTY_WORKTREE',
    target: `${dirtyFiles.length} 件の未コミット変更`,
    node: 'skeleton',
    actual: dirtyFiles.slice(0, 3).join(', '),
    threshold: 'クリーンな作業ツリー（HEAD 一致）',
    next_action: 'governance/* や verify/* の変更を git commit してから再実行してください',
    owner: 'ai',
  }];
  const summary = formatBlockedSummary('Pre-HG1 は未コミット変更のため停止しました（推論 0 回）', blocked);
  run.emitLive({ action: 'Clean Worktree Guard', outcome: 'BLOCKED', summary, node: 'skeleton', blocked });
  return run.finish('DIRTY_WORKTREE', 'dirty_worktree', {
    interview: false,
    tail: { dirty_files: dirtyFiles, blocked_reasons: blocked, summary_text: summary },
  });
}
function interviewBlockers(interview: Fields, skipped: boolean): BlockedReason[] {
  const missing = Array.isArray(interview.missing_essentials) ? interview.missing_essentials : [];
  if (skipped && missing.length > 0) {
    return missing.filter(record).map(m => ({
      code: 'INTERVIEW_ESSENTIALS_MISSING',
      target: String(m.label ?? m.field ?? 'Specification').slice(0, 64),
      node: 'interview',
      actual: '未設定',
      threshold: '計画必須項目',
      next_action: String(m.next_action ?? 'governance/ に必須項目を記入してください').slice(0, 220),
      owner: 'human' as const,
    }));
  }
  const permille = (key: string) => (typeof interview[key] === 'number' ? interview[key] : null);
  const clarity = permille('weighted_clarity_permille');
  const ambiguity = permille('ambiguity_permille') ?? (clarity !== null ? Math.max(0, 1000 - clarity) : null);
  const question = record(interview.next_question) ? interview.next_question : {};
  return [{
    code: 'INTERVIEW_INCOMPLETE',
    target: typeof question.dimension === 'string' ? question.dimension : 'Specification',
    node: 'interview',
    actual: ambiguity !== null && clarity !== null
      ? `曖昧度 ${(ambiguity / 10).toFixed(1)}%（明確度 ${(clarity / 10).toFixed(1)}%）`
      : '曖昧度超過',
    threshold: `曖昧度 <= ${((permille('max_ambiguity_permille') ?? 150) / 10).toFixed(1)}%`,
    next_action: typeof question.question === 'string'
      ? question.question
      : 'prism-interview で未確定の仕様項目を明確化して intent_spec.json を更新し、再実行してください',
    owner: 'human',
  }];
}

/** Stage 0: interview-check, or the mandatory governance essentials check when the interview is skipped. */
async function runInterviewGate(run: PreHg1Run): Promise<WorkflowResult | null> {
  const skipped = run.opts.interviewSkipped;
  run.ctx.phase(skipped ? 'Pre-HG1 · 0/4 Governance essentials check (interview skipped)' : 'Pre-HG1 · 0/4 Interview clarity check');
  const startMs = Date.now();
  const interview = run.interview = await runInterviewCheck(run.ctx, run.opts.rawIntentPath);
  const durationS = run.secondsSince(startMs);
  await run.save('InterviewCheck.json', interview);
  if (typeof interview.project === 'string' && interview.project) run.projectName = interview.project;
  run.interviewDetail = buildInterviewDetail(interview, skipped);
  if (interview.ready_for_ralplan === true) {
    run.setStage('interview', {
      status: skipped ? 'skipped' : 'done',
      elapsed_s: durationS,
      detail: skipped ? '明示省略・必須条件確認済み' : '聞き取り完了。固有 governance・verify・対照例の機械検査へ',
    });
    return null;
  }
  run.setStage('interview', { status: 'stopped', elapsed_s: durationS, detail: skipped ? '必須項目不足' : '曖昧度超過' });
  const blocked = interviewBlockers(interview, skipped);
  const summary = formatBlockedSummary(
    skipped
      ? 'Pre-HG1 は計画に欠かせない必須項目が不足しているため停止しました（推論 0 回）'
      : 'Pre-HG1 は仕様の明確化が未完了のため停止しました（推論 0 回）',
    blocked,
  );
  run.emitLive({ action: 'Interview / Essentials Gate', outcome: 'BLOCKED', summary, node: 'interview', startMs, durationS, blocked });
  return run.finish(skipped ? 'INTERVIEW_ESSENTIALS_MISSING' : 'INTERVIEW_INCOMPLETE', 'interview_check', {
    tail: { blocked_reasons: blocked, summary_text: summary },
  });
}

/** Take step limits from governance/plan.json unless the caller passed an explicit argument. */
function applyPlanLimits(run: PreHg1Run, plan: Fields) {
  const { opts } = run;
  const limit = (given: number | null, key: string, high: number) => {
    const value = plan[key];
    return given === null && typeof value === 'number' && Number.isSafeInteger(value) ? Math.max(1, Math.min(high, value)) : null;
  };
  run.maxIterations = limit(opts.maxIterations, 'max_steps', 50) ?? run.maxIterations;
  run.stepSec = limit(opts.stepSec, 'step_sec', 3600) ?? run.stepSec;
  run.totalSec = limit(opts.totalSec, 'total_sec', 86400) ?? run.totalSec;
  run.stallSteps = limit(opts.stallSteps, 'stall_steps', 10) ?? run.stallSteps;
  if (opts.wrapUpSec === null) {
    run.wrapUpSec = limit(null, 'wrap_up_sec', 600) ?? Math.min(120, Math.max(1, Math.floor(run.stepSec / 3)));
  }
}

/** Stage 1: deterministic HEAD context and compile-graph BEFORE spending LLM tokens. */
async function loadChipContext(run: PreHg1Run) {
  run.ctx.phase('Pre-HG1 · 1/4 Deterministic compile-graph & ralplan-evidence');
  run.chipContext = await readCommittedChipContext(run.ctx, run.opts.rawIntentPath);
  const gov = record(run.chipContext.governance) ? run.chipContext.governance : {};
  const contract = gov['governance/contract.json'];
  const chipName = record(contract) ? contract.chip_name ?? contract.project : null;
  if (typeof chipName === 'string' && chipName.trim()) run.projectName = chipName.trim().slice(0, 120);
  const plan = gov['governance/plan.json'];
  if (record(plan) && typeof plan.epoch === 'number' && Number.isSafeInteger(plan.epoch)) run.planEpoch = plan.epoch;
  if (record(plan) && record(plan.ralplan)) applyPlanLimits(run, plan.ralplan);
  if (typeof gov['governance/budget.yaml'] === 'string') {
    run.budgetCharts = parseBudgetChartsFromYaml(gov['governance/budget.yaml']);
  }
  const models = buildRoleModels(run.chipContext);
  run.architect = { name: models.architectModel || 'prism-architect', alias: models.architectModelAlias, vendor: models.architectVendor };
  run.challenger = { name: models.challengerModel || 'prism-challenger', alias: models.challengerModelAlias, vendor: models.challengerVendor };
  run.reviewer = { name: models.reviewerModel || 'prism-reviewer', alias: models.reviewerModelAlias, vendor: models.reviewerVendor };
  run.roleModelsDoc = models.roleModelsDoc;
  run.timeouts = resolvePlanTimeouts(run.chipContext);
  const graph = run.compiledGraph = await runCompileGraph(run.ctx);
  await run.save('CompiledGraph.json', graph);
  const works = (list: JsonValue) =>
    Array.isArray(list) ? list.filter((w): w is string => typeof w === 'string' && w.startsWith('W_')) : [];
  if (Array.isArray(graph.work_order) && graph.work_order.length > 0) run.workNodes = works(graph.work_order);
  if (Array.isArray(graph.parallel_waves) && graph.parallel_waves.length > 0) {
    run.workWaves = graph.parallel_waves.map(works).filter(wave => wave.length > 0);
  }
  if (typeof graph.integration_node === 'string' && graph.integration_node) {
    run.integrationLabel = `${graph.integration_node} · 統合`;
  }
}

async function runPreHg1Workflow(run: PreHg1Run): Promise<WorkflowResult> {
  try {
    const head = await resolveHeadCommitSha(run.ctx);
    if (!head) throw new Error('Cannot read HEAD. Check the repository and initial commit before resuming.');
    run.commitSha = head;
    if (run.opts.interviewUnspecified) return requireInterviewChoice(run);
    const stopped = await guardCleanWorktree(run) ?? await runInterviewGate(run);
    if (stopped) return stopped;
    await loadChipContext(run);
    if (run.opts.priorGuardsPath) {
      try { run.priorGuards = externalRecord(run.opts.priorGuardsPath); }
      catch { run.priorGuards = null; } // Core reports PND-MACRO-SOURCE for an unavailable prior Epoch.
    }
    const res = await guardModelPolicy(run) ?? await guardOwnerBaseline(run) ??
      (run.opts.autoRepairSteps ? await collectInitialEvidence(run) ?? await probeRoleModels(run)
        : await probeRoleModels(run) ?? await collectInitialEvidence(run)) ?? await runConsensusLoop(run);
    persistHeadlessReport(res);
    return res;
  } catch (err) {
    if (isNonRetryableModelError(err)) { const qRes = handleQuotaError(run, err); persistHeadlessReport(qRes); return qRes; }
    run.emitFatalError(err);
    throw err;
  }
}
