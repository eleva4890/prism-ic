import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, resolve } from 'node:path';
import type { JsonSchema, JsonValue, WorkflowFunction, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';
import { observePreHg1Progress, setPreHg1WorkflowActive } from './dashboard.ts';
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

type StageStatus = 'not_run' | 'running' | 'revised' | 'stopped' | 'done' | 'skipped';

type PipelineStage = {
  id: string;
  label: string;
  optional?: boolean;
  required?: boolean;
  status: StageStatus;
  detail?: string;
  elapsed_s?: number;
  started_at_ms?: number;
  timeout_ms?: number;
  repair_retries?: number;
};

type ActiveRoleState = {
  role: string;
  role_label: string;
  model: string;
  vendor: string;
  iteration: number;
  started_at_ms: number;
  timeout_ms: number;
  repair_retries: number;
};

type IterationView = {
  iteration: number;
  status: 'RUNNING' | 'CONSENSUS' | 'REVISED' | 'REJECTED' | 'STOPPED';
  planner?: Record<string, JsonValue>;
  challenger?: Record<string, JsonValue>;
  critic?: Record<string, JsonValue>;
};

const ROLE_TIMEOUT_MS = 600_000;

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

function parseVendorFromModel(modelStr: string): string {
  const raw = modelStr.trim();
  if (!raw) return 'unassigned';
  const provider = raw.includes('/') ? raw.split('/')[0] : raw;
  const low = provider.toLowerCase();
  if (low.includes('google') || low.includes('gemini')) return 'google';
  if (low.includes('openai') || low.includes('codex') || low.includes('gpt')) return 'openai';
  if (low.includes('anthropic') || low.includes('claude')) return 'anthropic';
  return provider.slice(0, 24);
}

function buildRoleModels(chipContext: Record<string, JsonValue>): {
  architectModel: string;
  architectModelAlias: string;
  architectVendor: string;
  reviewerModel: string;
  reviewerModelAlias: string;
  reviewerVendor: string;
  roleModelsDoc: Record<string, JsonValue>;
} {
  const gov = record(chipContext.governance) ? chipContext.governance : null;
  const prismCfg = gov && record(gov['prism.json']) ? gov['prism.json'] : null;
  const models = prismCfg && record(prismCfg.models) ? prismCfg.models : null;
  const archRaw = models && typeof models['prism-architect'] === 'string' ? models['prism-architect'] : '';
  const revRaw = models && typeof models['prism-reviewer'] === 'string' ? models['prism-reviewer'] : '';
  const archModel = archRaw.split(':')[0] || '';
  const revModel = revRaw.split(':')[0] || '';
  const archVendor = parseVendorFromModel(archModel);
  const revVendor = parseVendorFromModel(revModel);
  const warnings: string[] = [];
  if (!archModel) warnings.push('計画役・反論役（prism-architect）のモデルが未割当です');
  if (!revModel) warnings.push('監査役（prism-reviewer）のモデルが未割当です');
  if (archModel && revModel && archVendor === revVendor) {
    warnings.push(`計画役（${archVendor}）と監査役（${revVendor}）が同一ベンダーです`);
  }
  const roles: JsonValue[] = [
    {
      id: 'planner',
      label: '計画役',
      model: archModel,
      vendor: archVendor,
      configured: Boolean(archModel),
      ...(!archModel ? { warning: 'モデル未割当' } : {}),
    },
    {
      id: 'challenger',
      label: '反論役',
      model: archModel,
      vendor: archVendor,
      configured: Boolean(archModel),
      ...(!archModel ? { warning: 'モデル未割当' } : {}),
    },
    {
      id: 'critic',
      label: '監査役（別ベンダー）',
      model: revModel,
      vendor: revVendor,
      configured: Boolean(revModel),
      ...(!revModel ? { warning: 'モデル未割当' } : {}),
    },
  ];
  return {
    architectModel: archModel,
    architectModelAlias: archRaw,
    architectVendor: archVendor,
    reviewerModel: revModel,
    reviewerModelAlias: revRaw,
    reviewerVendor: revVendor,
    roleModelsDoc: {
      roles,
      same_planner_challenger_model: Boolean(archModel),
      warnings,
    },
  };
}

function parseBudgetChartsFromYaml(yamlText: string): JsonValue[] {
  const totals: Record<string, number> = {};
  const allocSums: Record<string, number> = {};
  let section = '';
  let inWork = false;
  for (const rawLine of yamlText.split(/\r?\n/)) {
    const line = rawLine.replace(/#.*$/, '');
    if (!line.trim()) continue;
    const indent = line.length - line.trimStart().length;
    const trimmed = line.trim();
    if (indent === 0 && trimmed.endsWith(':')) {
      section = trimmed.slice(0, -1).trim();
      inWork = false;
      continue;
    }
    const kv = /^([A-Za-z0-9_]+)\s*:\s*([0-9]+)\s*$/.exec(trimmed);
    if (section === 'total' && kv && indent >= 2) {
      totals[kv[1]] = Number(kv[2]);
    } else if (section === 'allocations') {
      if (indent === 2 && trimmed.endsWith(':')) {
        inWork = true;
      } else if (inWork && indent >= 4 && kv) {
        allocSums[kv[1]] = (allocSums[kv[1]] ?? 0) + Number(kv[2]);
      }
    }
  }
  const rows: JsonValue[] = [];
  for (const metric of Object.keys(totals).sort()) {
    const cap = totals[metric];
    if (!Number.isSafeInteger(cap) || cap < 0) continue;
    const used = metric in allocSums ? allocSums[metric] : null;
    rows.push({ metric: metric.slice(0, 40), value: used, limit: cap });
  }
  return rows.length > 0 ? [{ label: 'Budget Envelope', rows }] : [];
}

function buildChartsFromEvidence(evidence: Record<string, JsonValue>, fallbackCharts: JsonValue[]): JsonValue[] {
  const axisReserves = Array.isArray(evidence.axis_reserves) ? evidence.axis_reserves.filter(record) : [];
  if (axisReserves.length === 0) return fallbackCharts;
  const rows: JsonValue[] = [];
  for (const ar of axisReserves) {
    const axis = typeof ar.axis === 'string' ? ar.axis : '';
    const total = typeof ar.total === 'number' && Number.isSafeInteger(ar.total) ? ar.total : null;
    const used = typeof ar.used === 'number' && Number.isSafeInteger(ar.used) ? ar.used : null;
    if (axis && total !== null && total >= 0) {
      rows.push({ metric: axis.slice(0, 40), value: used, limit: total });
    }
  }
  return rows.length > 0 ? [{ label: 'Chip Budget', rows }] : fallbackCharts;
}

function buildInterviewDetail(interview: Record<string, JsonValue>, skipped: boolean): Record<string, JsonValue> {
  const ready = interview.ready_for_ralplan === true;
  const clarPm = !skipped && typeof interview.weighted_clarity_permille === 'number'
    ? interview.weighted_clarity_permille
    : null;
  const rawSb = record(interview.scored_by) ? interview.scored_by : null;
  const scoredBy = rawSb
    ? {
        role: typeof rawSb.role === 'string' ? rawSb.role.slice(0, 40) : 'unspecified',
        agent: typeof rawSb.agent === 'string' ? rawSb.agent.slice(0, 64) : 'unspecified',
        independent: rawSb.independent === true,
      }
    : null;
  const dimensions: JsonValue[] = [];
  if (record(interview.dimension_scores)) {
    for (const [dimId, raw] of Object.entries(interview.dimension_scores).slice(0, 8)) {
      if (!record(raw)) continue;
      const effPm = typeof raw.effective_clarity_permille === 'number'
        ? raw.effective_clarity_permille
        : (typeof raw.clarity_permille === 'number' ? raw.clarity_permille : 0);
      const openQ = typeof raw.open_question_count === 'number'
        ? raw.open_question_count
        : (typeof raw.open_questions_count === 'number' ? raw.open_questions_count : 0);
      dimensions.push({
        id: dimId.slice(0, 40),
        label: typeof raw.label === 'string' ? raw.label.slice(0, 48) : dimId.slice(0, 48),
        clarity_permille: effPm,
        open_questions: openQ,
      });
    }
  } else {
    const dimsRaw = Array.isArray(interview.dimensions) ? interview.dimensions : [];
    for (const d of dimsRaw.slice(0, 8)) {
      if (!record(d) || typeof d.dimension !== 'string') continue;
      dimensions.push({
        id: d.dimension.slice(0, 40),
        label: typeof d.label === 'string' ? d.label.slice(0, 48) : d.dimension.slice(0, 48),
        clarity_permille: typeof d.clarity_permille === 'number' ? d.clarity_permille : 0,
        open_questions: typeof d.open_questions_count === 'number' ? d.open_questions_count : 0,
      });
    }
  }
  const nqRaw = record(interview.next_question) ? interview.next_question : null;
  const nextQuestion = nqRaw && typeof nqRaw.question === 'string'
    ? {
        dimension: typeof nqRaw.dimension === 'string' ? nqRaw.dimension.slice(0, 48) : '',
        question: nqRaw.question.slice(0, 240),
      }
    : null;
  const missingEss = Array.isArray(interview.missing_essentials) ? interview.missing_essentials.filter(record) : [];
  const missingFields = new Set(missingEss.map(m => String(m.field ?? '')));
  const essentialDefs: Array<[string, string]> = [
    ['pdk', '対象 PDK / プロセス'],
    ['tile_boundary', 'タイル・面積境界'],
    ['must_specs', '必須仕様（Hard Spec / must）'],
    ['spend_cap', '支出・計算資源の上限'],
    ['pvt_conditions', 'PVT コーナー・検証条件'],
    ['interface_tradeoff', 'インターフェース・トレードオフ方針'],
  ];
  const essentials: JsonValue[] = skipped
    ? essentialDefs.map(([field, label]) => {
        const miss = missingEss.find(m => String(m.field ?? '') === field);
        return {
          field,
          label,
          ok: !missingFields.has(field),
          detail: miss && typeof miss.next_action === 'string' ? miss.next_action.slice(0, 120) : '確認済',
        };
      })
    : [];
  return {
    skipped,
    ready_for_ralplan: ready,
    clarity_permille: clarPm,
    scored_by: scoredBy,
    dimensions,
    next_question: nextQuestion,
    essentials,
  };
}

function summarizePlannerForDashboard(
  blueprint: Record<string, JsonValue>,
  model: string,
  vendor: string,
  elapsedS: number,
  repairRetries: number,
): Record<string, JsonValue> {
  const opts = Array.isArray(blueprint.options) ? blueprint.options.filter(record) : [];
  const adr = record(blueprint.adr) ? blueprint.adr : null;
  const selectedId =
    (adr && typeof adr.selected_option === 'string' && adr.selected_option) ||
    (typeof blueprint.selected_option === 'string' && blueprint.selected_option) ||
    '';
  let adoptedId = selectedId;
  let adoptedReason =
    (adr && typeof adr.why_chosen === 'string' && adr.why_chosen) ||
    (adr && typeof adr.rationale === 'string' && adr.rationale) ||
    '';
  const ruledOut: JsonValue[] = [];
  for (const opt of opts.slice(0, 8)) {
    const oid = String(opt.option_id ?? opt.id ?? opt.name ?? '').slice(0, 48);
    const st = typeof opt.status === 'string' ? opt.status.toUpperCase() : '';
    const chosen = st === 'SELECTED' || opt.selected === true || (selectedId !== '' && oid === selectedId);
    if (chosen) {
      adoptedId = oid || adoptedId;
      if (!adoptedReason) {
        adoptedReason = String(opt.rationale ?? opt.summary ?? opt.tradeoffs ?? '').slice(0, 220);
      }
    } else if (oid) {
      ruledOut.push({
        id: oid,
        reason: String(opt.rejection_reason ?? opt.rationale ?? opt.tradeoffs ?? opt.summary ?? '不採用').slice(0, 200),
      });
    }
  }
  const assumptions: string[] = [];
  for (const key of ['assumptions_and_exclusions', 'assumptions', 'boundary_assumptions']) {
    const arr = blueprint[key];
    if (!Array.isArray(arr)) continue;
    for (const a of arr.slice(0, 12)) {
      if (assumptions.length >= 12) break;
      if (typeof a === 'string') assumptions.push(a.slice(0, 220));
      else if (record(a)) {
        const parts = [
          a.id ? `[${String(a.id)}]` : '',
          a.scope ? `${String(a.scope)}:` : '',
          String(a.summary ?? a.statement ?? a.description ?? a.assumption ?? a.text ?? ''),
          a.source ? `(出典: ${String(a.source)})` : '',
        ].filter(Boolean);
        if (parts.length > 0) assumptions.push(parts.join(' ').slice(0, 220));
      }
    }
  }
  const preMortem: JsonValue[] = [];
  if (Array.isArray(blueprint.pre_mortem)) {
    for (const pm of blueprint.pre_mortem.slice(0, 8)) {
      if (!record(pm)) continue;
      let refStr = '';
      const rawRef = pm.mitigation_ref ?? pm.verification_ref;
      if (typeof rawRef === 'string') {
        refStr = rawRef;
      } else if (record(rawRef)) {
        refStr = [rawRef.kind, rawRef.work, rawRef.target].filter(Boolean).map(String).join(':');
      }
      preMortem.push({
        id: String(pm.id ?? '').slice(0, 32),
        scenario: String(pm.scenario ?? pm.failure_mode ?? pm.risk ?? '').slice(0, 200),
        mitigation_ref: refStr.slice(0, 80),
      });
    }
  }
  return {
    model,
    vendor,
    elapsed_s: elapsedS,
    repair_retries: repairRetries,
    adopted_option: adoptedId.slice(0, 48),
    adopted_reason: adoptedReason.slice(0, 220),
    ruled_out: ruledOut,
    assumptions,
    pre_mortem: preMortem,
  };
}

function summarizeChallengerForDashboard(
  challenge: Record<string, JsonValue>,
  model: string,
  vendor: string,
  elapsedS: number,
  repairRetries: number,
): Record<string, JsonValue> {
  const concerns: string[] = [];
  for (const key of ['concerns', 'findings', 'weaknesses', 'objections', 'issues']) {
    const arr = challenge[key];
    if (!Array.isArray(arr)) continue;
    for (const item of arr.slice(0, 12)) {
      if (typeof item === 'string') concerns.push(item.slice(0, 220));
      else if (record(item)) {
        const txt = String(item.description ?? item.detail ?? item.summary ?? item.issue ?? item.id ?? '');
        if (txt) concerns.push(txt.slice(0, 220));
      }
    }
  }
  return {
    model,
    vendor,
    verdict: String(challenge.verdict ?? '').slice(0, 32),
    elapsed_s: elapsedS,
    repair_retries: repairRetries,
    requires_repo_edit: challenge.requires_repo_edit === true,
    concerns: concerns.slice(0, 12),
    rationale: String(challenge.rationale ?? challenge.summary ?? '').slice(0, 240),
  };
}

function summarizeCriticForDashboard(
  critic: Record<string, JsonValue>,
  model: string,
  vendor: string,
  elapsedS: number,
  repairRetries: number,
): Record<string, JsonValue> {
  const toStrings = (arr: unknown): string[] => {
    if (!Array.isArray(arr)) return [];
    const out: string[] = [];
    for (const item of arr.slice(0, 12)) {
      if (typeof item === 'string') out.push(item.slice(0, 220));
      else if (record(item)) {
        const txt = String(item.description ?? item.detail ?? item.summary ?? item.finding ?? item.id ?? '');
        if (txt) out.push(txt.slice(0, 220));
      }
    }
    return out;
  };
  return {
    model: (typeof critic.model === 'string' && critic.model ? critic.model : model).slice(0, 64),
    vendor,
    verdict: String(critic.verdict ?? '').slice(0, 32),
    elapsed_s: elapsedS,
    repair_retries: repairRetries,
    requires_repo_edit: critic.requires_repo_edit === true,
    p0_loopholes: toStrings(critic.p0_loopholes),
    p1_findings: toStrings(critic.p1_findings),
    rationale: String(critic.rationale ?? critic.summary ?? '').slice(0, 240),
  };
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

async function resolveHeadCommitSha(ctx: Context): Promise<string | null> {
  try {
    const res = await ctx.shell('git rev-parse HEAD', { timeoutMs: 15_000 });
    if (res.exitCode !== 0) return null;
    const sha = res.stdout.trim();
    return /^[a-f0-9]{40}$/.test(sha) ? sha : null;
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
  opts?: { checkMode?: 'full' | 'fast'; cacheDir?: string | null; noCache?: boolean },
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
  if (opts?.checkMode === 'fast') {
    cmd += ' --check-mode fast';
  }
  if (opts?.cacheDir) {
    env.PRISM_CACHE_DIR = opts.cacheDir;
    cmd += ' --cache-dir "$PRISM_CACHE_DIR"';
  }
  if (opts?.noCache) {
    cmd += ' --no-cache';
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

async function runPreHg1Diff(
  ctx: Context,
  baseRev: string,
  headRev: string,
): Promise<Record<string, JsonValue> | null> {
  if (!baseRev || !headRev || baseRev === headRev) return null;
  const env: Record<string, string> = {
    ...cliEnvironment(),
    PRISM_DIFF_BASE: baseRev,
    PRISM_DIFF_HEAD: headRev,
  };
  try {
    const res = await ctx.shell(
      '"$PRISM_CLI" pre-hg1-diff --root . --base "$PRISM_DIFF_BASE" --head "$PRISM_DIFF_HEAD" --json',
      { timeoutMs: 60_000, env },
    );
    if (res.exitCode !== 0) return null;
    const parsed: unknown = JSON.parse(res.stdout);
    if (record(parsed) && parsed.schema === 'prism.pre-hg1-diff/v1') return parsed;
    return null;
  } catch {
    return null;
  }
}

type FindingItem = {
  id: string;
  summary: string;
  priority: number;
  files: string[];
};

function validateScopedPreHg1Path(rel: string): void {
  if (
    typeof rel !== 'string' ||
    !rel ||
    rel.length > 220 ||
    !/^(governance|verify)\/[A-Za-z0-9_./-]+$/.test(rel) ||
    rel.includes('..') ||
    rel.includes('//') ||
    rel.split('/').includes('.') ||
    rel.includes('\x00')
  ) {
    throw new Error(`Pre-HG1 repair patch path out of governance/verify scope: ${rel}`);
  }
}

async function applyScopedPreHg1Patch(
  ctx: Context,
  files: unknown,
  commitMessage: string,
): Promise<{ applied: string[]; committed: boolean; newHead: string | null }> {
  const arr = Array.isArray(files) ? files : [];
  const applied: string[] = [];
  const rootAbs = resolve('.');
  for (const item of arr) {
    if (!record(item) || typeof item.path !== 'string' || typeof item.content !== 'string') {
      throw new Error('Malformed file entry in pre_hg1_repo_patch');
    }
    validateScopedPreHg1Path(item.path);
    const abs = resolve(rootAbs, item.path);
    if (!abs.startsWith(rootAbs)) {
      throw new Error(`Resolved path escaped chip root: ${item.path}`);
    }
    mkdirSync(dirname(abs), { recursive: true });
    writeFileSync(abs, item.content, 'utf8');
    applied.push(item.path);
  }
  if (applied.length === 0) {
    return { applied, committed: false, newHead: await resolveHeadCommitSha(ctx) };
  }
  const addRes = await ctx.shell('git add -- governance verify', { timeoutMs: 30_000 });
  if (addRes.exitCode !== 0) {
    throw new Error(`git add failed after pre_hg1_repair patch (exit ${addRes.exitCode})`);
  }
  const msgClean = (commitMessage || 'fix(pre-hg1): scoped repair step').replace(/[\r\n\x00]+/g, ' ').trim().slice(0, 160);
  const cmRes = await ctx.shell('git commit -m "$PRISM_STEP_MSG"', {
    timeoutMs: 30_000,
    env: { PRISM_STEP_MSG: msgClean },
  });
  if (cmRes.exitCode !== 0) {
    // Allow no-op diff without failing if identical content was written
    const dirty = await checkCleanWorktree(ctx);
    if (dirty.length > 0) {
      throw new Error(`git commit failed after pre_hg1_repair patch (exit ${cmRes.exitCode})`);
    }
    return { applied, committed: false, newHead: await resolveHeadCommitSha(ctx) };
  }
  return { applied, committed: true, newHead: await resolveHeadCommitSha(ctx) };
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
      base_revision: { type: 'string', minLength: 1, maxLength: 120 },
      allow_relaxation: { type: 'boolean' },
      auto_repair_steps: { type: 'boolean' },
      fast_check_steps: { type: 'boolean' },
      cache_dir: { type: 'string', minLength: 1, maxLength: 512 },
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
            files: { type: 'array', maxItems: 16, items: { type: 'string', minLength: 1, maxLength: 220 } },
          },
        },
      },
    },
  },
  output: {
    type: 'object',
    additionalProperties: false,
    required: ['report', 'archive'],
    properties: { report: { type: 'object' }, archive: { type: 'object' } },
  },
  async run(args, ctx) {
    const hasIntentArg = args.intent_path !== undefined && args.intent_path !== null && args.intent_path !== '';
    const explicitSkip = args.skip_interview === true;
    if (hasIntentArg && explicitSkip) {
      throw new Error('intent_path and skip_interview: true are mutually exclusive');
    }
    const rawIntentPath = hasIntentArg ? validateOptionalIntentPath(args.intent_path) : null;
    const interviewSkipped = explicitSkip;
    const interviewUnspecified = !hasIntentArg && !explicitSkip;
    const cliMinReservePermille = typeof args.min_reserve_permille === 'number' ? args.min_reserve_permille : null;
    const maxWorkers = typeof args.max_workers === 'number' ? args.max_workers : 4;
    const argMaxIterations = typeof args.max_iterations === 'number' ? args.max_iterations : null;
    const argStepSec = typeof args.step_sec === 'number' ? args.step_sec : null;
    const argTotalSec = typeof args.total_sec === 'number' ? args.total_sec : null;
    const argStallSteps = typeof args.stall_steps === 'number' ? args.stall_steps : null;
    const argWrapUpSec = typeof args.wrap_up_sec === 'number' ? args.wrap_up_sec : null;
    const baseRevision = typeof args.base_revision === 'string' && args.base_revision.trim() ? args.base_revision.trim() : null;
    const allowRelaxation = args.allow_relaxation === true;
    const fastCheckSteps = args.fast_check_steps === true;
    const cacheDir = typeof args.cache_dir === 'string' && args.cache_dir.trim() ? args.cache_dir.trim() : null;
    const rawFindings = Array.isArray(args.findings) ? args.findings : [];
    const initialFindings: FindingItem[] = rawFindings
      .filter((f): f is Record<string, JsonValue> => record(f) && typeof f.id === 'string' && typeof f.summary === 'string')
      .map(f => ({
        id: String(f.id).slice(0, 64),
        summary: String(f.summary).slice(0, 300),
        priority: typeof f.priority === 'number' && Number.isSafeInteger(f.priority) ? f.priority : 1,
        files: Array.isArray(f.files) ? f.files.filter((x): x is string => typeof x === 'string').slice(0, 16) : [],
      }))
      .sort((a, b) => a.priority - b.priority || a.id.localeCompare(b.id));
    const autoRepairSteps = args.auto_repair_steps === true || initialFindings.length > 0;

    if (
      (cliMinReservePermille !== null && (!Number.isSafeInteger(cliMinReservePermille) || cliMinReservePermille < 150 || cliMinReservePermille > 500)) ||
      !Number.isSafeInteger(maxWorkers) ||
      maxWorkers < 1 ||
      maxWorkers > 8 ||
      (argMaxIterations !== null && (!Number.isSafeInteger(argMaxIterations) || argMaxIterations < 1 || argMaxIterations > 50)) ||
      (argStepSec !== null && (!Number.isSafeInteger(argStepSec) || argStepSec < 1 || argStepSec > 3600)) ||
      (argTotalSec !== null && (!Number.isSafeInteger(argTotalSec) || argTotalSec < 1 || argTotalSec > 86400)) ||
      (argStallSteps !== null && (!Number.isSafeInteger(argStallSteps) || argStallSteps < 1 || argStallSteps > 10)) ||
      (argWrapUpSec !== null && (!Number.isSafeInteger(argWrapUpSec) || argWrapUpSec < 1 || argWrapUpSec > 600))
    ) {
      throw new Error(
        'Pre-HG1 arguments invalid: max_iterations in 1..50, max_workers in 1..8, ' +
        'step_sec in 1..3600, total_sec in 1..86400, stall_steps in 1..10, ' +
        'and min_reserve_permille (if provided) in 150..500 (lower reserve must be frozen in governance/budget.yaml)',
      );
    }

    setPreHg1WorkflowActive(ctx, true);
    try {
      return await runPreHg1Workflow(ctx, {
        rawIntentPath,
        interviewSkipped,
        interviewUnspecified,
        cliMinReservePermille,
        maxWorkers,
        argMaxIterations,
        argStepSec,
        argTotalSec,
        argStallSteps,
        argWrapUpSec,
        baseRevision,
        allowRelaxation,
        autoRepairSteps,
        fastCheckSteps,
        cacheDir,
        initialFindings,
      });
    } finally {
      setPreHg1WorkflowActive(ctx, false);
    }
  },
};

async function runPreHg1Workflow(
  ctx: Context,
  opts: {
    rawIntentPath: string | null;
    interviewSkipped: boolean;
    interviewUnspecified: boolean;
    cliMinReservePermille: number | null;
    maxWorkers: number;
    argMaxIterations: number | null;
    argStepSec: number | null;
    argTotalSec: number | null;
    argStallSteps: number | null;
    argWrapUpSec: number | null;
    baseRevision: string | null;
    allowRelaxation: boolean;
    autoRepairSteps: boolean;
    fastCheckSteps: boolean;
    cacheDir: string | null;
    initialFindings: FindingItem[];
  },
) {
  const {
    rawIntentPath,
    interviewSkipped,
    interviewUnspecified,
    cliMinReservePermille,
    maxWorkers,
    argMaxIterations,
    argStepSec,
    argTotalSec,
    argStallSteps,
    argWrapUpSec,
    baseRevision,
    allowRelaxation,
    autoRepairSteps,
    fastCheckSteps,
    cacheDir,
    initialFindings,
  } = opts;
  let maxIterations = argMaxIterations ?? 5;
  let stepSec = argStepSec ?? 600;
  let totalSec = argTotalSec ?? 14_400;
  let stallSteps = argStallSteps ?? 3;
  let wrapUpSec = argWrapUpSec ?? Math.min(120, Math.max(1, Math.floor(stepSec / 3)));
  const findingQueue: FindingItem[] = initialFindings.map(f => ({ ...f, files: [...f.files] }));
  let currentFindingLabel = '';
  let timeoutHandoffs = 0;
  let lastHandoff: Record<string, JsonValue> | null = null;
  let lastConditionDiff: Record<string, JsonValue> | null = null;
  let lastCacheHits: string[] = [];
  let lastCheckMode: 'full' | 'fast' = 'full';
  let currentStepIndex = 0;
  let currentStepStartMs = Date.now();
  const consecutiveTimeouts: Record<string, number> = {};
  const findingRepeatCounts: Record<string, number> = {};
  const archive: Record<string, JsonValue> = {};
  const domain = cliEnvironment().PRISM_MODE;
  const runStartMs = Date.now();
  let projectName = 'prism-chip';
  let commitSha = '0'.repeat(40);
  let workNodes: string[] = ['W_core'];
  let workWaves: string[][] = [['W_core']];
  let integrationLabel = 'I_top · 統合';
  let budgetCharts: JsonValue[] = [];
  let roleModelsDoc: Record<string, JsonValue> | null = null;
  let interviewDetail: Record<string, JsonValue> | null = null;
  let activeRole: ActiveRoleState | null = null;
  let archModel = '';
  let archAlias = '';
  let archVendor = 'unassigned';
  let revModel = '';
  let revAlias = '';
  let revVendor = 'unassigned';

  const pipelineStages: PipelineStage[] = [
    { id: 'interview', label: '聞き取り（曖昧なら必須）', optional: true, status: 'not_run' },
    { id: 'plan', label: '計画（HG1 必須）', required: true, status: 'not_run' },
    { id: 'evidence', label: '機械検査', status: 'not_run' },
    { id: 'challenge', label: '反論', status: 'not_run' },
    { id: 'critic', label: '監査（別ベンダー）', status: 'not_run' },
    { id: 'consensus', label: '合意', status: 'not_run' },
    { id: 'hg1_dossier', label: 'HG1 の資料', status: 'not_run' },
  ];

  const setStage = (id: string, patch: Partial<PipelineStage>) => {
    const st = pipelineStages.find(s => s.id === id);
    if (st) Object.assign(st, patch);
  };

  const trajLog: JsonValue[] = [];
  const iterationViews: IterationView[] = [];
  const workerSnapshots: JsonValue[] = [];

  const buildDagLabel = () => {
    const wavesTxt = workWaves.map(wv => `[${wv.join(', ')}]`).join(' → ');
    return `${projectName} DAG · Interview → Ralplan → G1 → ${wavesTxt} → A_budget_check / ${integrationLabel} → HG2`.slice(0, 160);
  };

  const emitLive = (params: {
    role?: string;
    model?: string;
    action: string;
    outcome: string;
    summary: string;
    node?: string;
    startMs?: number;
    durationS?: number | null;
    interviewState?: string;
    ralplanState?: string;
    skeleton?: string;
    hg1?: string;
    budget?: string;
    workMap?: Record<string, string>;
    blocked?: BlockedReason[];
    preHg1?: Record<string, JsonValue>;
    recordTraj?: boolean;
  }) => {
    if (params.recordTraj !== false) {
      const startSec = params.startMs !== undefined
        ? Math.max(0, Math.floor((params.startMs - runStartMs) / 1000))
        : Math.max(0, Math.floor((Date.now() - runStartMs) / 1000));
      const entry: Record<string, JsonValue> = {
        ts: new Date().toISOString().slice(11, 19) + ' UTC',
        role: (params.role ?? 'Pre-HG1').slice(0, 24),
        model: (params.model ?? 'prism.pre-hg1/v1').slice(0, 64),
        action: params.action.slice(0, 80),
        outcome: params.outcome.slice(0, 24),
        summary: params.summary.slice(0, 240),
        start_s: startSec,
        duration_s: params.durationS === undefined ? null : params.durationS,
        node: (params.node ?? (params.hg1 && params.hg1 !== 'plan_incomplete' && params.hg1 !== 'pre_hg1' ? 'hg1' : 'ralplan')).slice(0, 40),
      };
      let replacedRunning = false;
      if (entry.outcome !== 'RUNNING') {
        for (let idx = trajLog.length - 1; idx >= 0; idx--) {
          const prev = trajLog[idx];
          if (
            record(prev) &&
            prev.outcome === 'RUNNING' &&
            prev.role === entry.role &&
            (prev.node === entry.node || prev.start_s === entry.start_s)
          ) {
            trajLog[idx] = entry;
            replacedRunning = true;
            break;
          }
        }
      }
      if (!replacedRunning) {
        trajLog.push(entry);
      }
    }
    const ivStage = pipelineStages.find(s => s.id === 'interview');
    const consStage = pipelineStages.find(s => s.id === 'consensus');
    const derivedInterview = params.interviewState ?? (ivStage ? ivStage.status : 'not_run');
    const derivedRalplan = params.ralplanState ?? (
      consStage?.status === 'done'
        ? 'done'
        : activeRole
          ? 'running'
          : (pipelineStages.some(s => s.status === 'stopped') ? 'stopped' : (pipelineStages.some(s => s.status === 'revised') ? 'revised' : 'not_run'))
    );
    const derivedHg1 = params.hg1 ?? (consStage?.status === 'done' ? 'READY_TO_FREEZE' : 'plan_incomplete');

    const safeBudget = (params.budget === 'Pass' || params.budget === 'Valid') ? 'DryRunPass' : (params.budget ?? 'Pending');

    observePreHg1Progress(ctx, {
      domain,
      project: projectName,
      profile: 'prism.chip-dag-status/v1',
      commit_sha: commitSha,
      work_nodes: workNodes,
      work_waves: workWaves,
      integration_label: integrationLabel,
      dag_label: buildDagLabel(),
      states: {
        interview: derivedInterview,
        ralplan: derivedRalplan,
        skeleton: params.skeleton ?? 'Pending',
        hg1: derivedHg1,
        freeze: 'unfrozen',
        work: `0 / ${workNodes.length} DryRun`,
        budget: safeBudget,
        physical: 'Unverified',
      },
      work: params.workMap ?? Object.fromEntries(workNodes.map(w => [w, 'Unverified'])),
      basis: budgetCharts.length > 0 ? 'allocation' : 'empty',
      charts: budgetCharts,
      workers: workerSnapshots.slice(-16),
      pre_hg1_pipeline: {
        stages: pipelineStages.map(s => ({ ...s })),
        ...(activeRole ? { active_role: { ...activeRole } } : {}),
      },
      ralplan_timebox: {
        current_finding: currentFindingLabel,
        step_index: currentStepIndex,
        max_steps: maxIterations,
        step_sec: stepSec,
        step_remaining_s: Math.max(0, Math.round(stepSec - (Date.now() - currentStepStartMs) / 1000)),
        total_sec: totalSec,
        total_remaining_s: Math.max(0, Math.round(totalSec - (Date.now() - runStartMs) / 1000)),
        remaining_findings_count: findingQueue.length,
        timeout_handoffs: timeoutHandoffs,
        cache_hits: lastCacheHits.slice(0, 16),
        check_mode: lastCheckMode,
      },
      ...(roleModelsDoc ? { role_models: roleModelsDoc } : {}),
      ...(interviewDetail ? { interview_detail: interviewDetail } : {}),
      ...(iterationViews.length > 0 ? { ralplan_iterations: iterationViews.map(it => ({ ...it })) } : {}),
      ...(params.blocked?.length ? { blocked_reasons: params.blocked } : {}),
      ...(params.preHg1 ? { pre_hg1_summary: params.preHg1 } : {}),
      trajectory: trajLog.slice(-24),
    });
  };

  // PHY-008: Ensure any unhandled error (e.g. untrusted project, timeout, schema/CLI failure)
  // immediately clears activeRole and transitions every RUNNING stage/worker/trajectory row to ERROR/stopped.
  const emitFatalError = (err: unknown) => {
    const rawMsg = err instanceof Error ? err.message : String(err);
    const errMsg = rawMsg.replace(/\s+/g, ' ').trim().slice(0, 220) || 'Unexpected Pre-HG1 error';
    const failedRole = activeRole;
    activeRole = null;
    const nowMs = Date.now();
    for (const st of pipelineStages) {
      if (st.status === 'running') {
        st.status = 'stopped';
        st.elapsed_s = Math.max(1, Math.round((nowMs - (st.started_at_ms ?? runStartMs)) / 1000));
        st.started_at_ms = undefined;
        st.detail = 'エラー停止';
      }
    }
    for (const w of workerSnapshots) {
      if (record(w) && w.state === 'running') {
        w.state = 'failed';
      }
    }
    for (const it of iterationViews) {
      if (it.status === 'RUNNING') {
        it.status = 'STOPPED';
      }
    }
    const isUntrusted = /trusted launch project|project.*untrusted/i.test(errMsg);
    const roleLabel = failedRole
      ? (failedRole.role === 'planner' ? 'Planner' : failedRole.role === 'challenger' ? 'Challenger' : 'Critic')
      : 'Pre-HG1';
    const roleModel = failedRole?.model || 'prism.pre-hg1/v1';
    const roleStartMs = failedRole?.started_at_ms ?? runStartMs;
    const roleDurS = Math.max(1, Math.round((nowMs - roleStartMs) / 1000));
    const actionLabel = failedRole
      ? `${failedRole.role_label} · ${failedRole.iteration} 周目 エラー停止`
      : 'Pre-HG1 エラー停止';
    const errBlocked: BlockedReason = isUntrusted
      ? {
          code: 'PROJECT_UNTRUSTED',
          target: failedRole?.role_label || 'Pi Project Trust',
          node: 'ralplan',
          actual: errMsg.slice(0, 120),
          threshold: 'Pi で信頼済みプロジェクト',
          next_action: '対話モードの Pi で /trust を承認するか、prism launch ... -- --approve (-a) で再起動してください',
          owner: 'human',
        }
      : {
          code: 'PRE_HG1_RUNTIME_ERROR',
          target: failedRole?.role_label || 'Pre-HG1',
          node: 'ralplan',
          actual: errMsg.slice(0, 120),
          threshold: '正常終了',
          next_action: 'エラー内容と実行環境を確認して再実行してください',
          owner: 'human',
        };
    // Close any lingering RUNNING trajectory entries before emitting the terminal ERROR row.
    for (let idx = 0; idx < trajLog.length; idx++) {
      const prev = trajLog[idx];
      if (record(prev) && prev.outcome === 'RUNNING' && prev.role !== roleLabel) {
        const startS = typeof prev.start_s === 'number' ? prev.start_s : 0;
        const elapsedTotal = Math.max(1, Math.floor((nowMs - runStartMs) / 1000) - startS);
        trajLog[idx] = { ...prev, outcome: 'ERROR', duration_s: elapsedTotal };
      }
    }
    try {
      emitLive({
        role: roleLabel,
        model: roleModel,
        action: actionLabel,
        outcome: 'ERROR',
        summary: errMsg,
        node: 'ralplan',
        startMs: roleStartMs,
        durationS: roleDurS,
        ralplanState: 'stopped',
        hg1: 'plan_incomplete',
        blocked: [errBlocked],
      });
    } catch {
      // Never mask the original workflow exception if telemetry persistence fails.
    }
  };

  try {
  // PHY-006: Resolve real HEAD commit SHA before any early-stop checks (worktree or interview).
  const initialHeadSha = await resolveHeadCommitSha(ctx);
  if (initialHeadSha) commitSha = initialHeadSha;

  // Do NOT auto-skip interview when neither intent_path nor skip_interview: true is provided!
  if (interviewUnspecified) {
    setStage('interview', { status: 'stopped', detail: 'intent_path または明示 skip 未指定' });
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
    const summaryText = formatBlockedSummary(
      'Pre-HG1 は intent_path も skip_interview: true も指定されていないため停止しました（自動スキップ禁止・推論 0 回）',
      blocked,
    );
    emitLive({
      action: 'Interview Gate (Explicit Choice Required)',
      outcome: 'BLOCKED',
      summary: summaryText,
      node: 'interview',
      blocked,
    });
    return {
      report: {
        schema: 'prism.pre-hg1-ralplan/v1',
        status: 'INTERVIEW_REQUIRED',
        interview_skipped: false,
        iterations_used: 0,
        snapshot_sha256: '',
        blueprint_sha256: '',
        ralplan_sha256: '',
        challenge_verdict: null,
        critic_verdict: null,
        freeze_allowed: false,
        short_circuited_at: 'interview_required',
        blocked_reasons: blocked,
        summary_text: summaryText,
        can_promote: false,
        can_approve_from_file: false,
      },
      archive,
    };
  }

  // Clean worktree guard: uncommitted edits would drift from HEAD measured by ralplan-evidence.
  const dirtyFiles = await checkCleanWorktree(ctx);
  if (dirtyFiles.length > 0) {
    setStage('evidence', { status: 'stopped', detail: '未コミット変更あり' });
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
    emitLive({ action: 'Clean Worktree Guard', outcome: 'BLOCKED', summary: summaryText, node: 'skeleton', blocked });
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
  const ivStartMs = Date.now();
  const interview = await runInterviewCheck(ctx, rawIntentPath);
  const ivDurS = Math.max(1, Math.round((Date.now() - ivStartMs) / 1000));
  const intRef = await archiveJson(ctx, interview);
  if (intRef) archive['InterviewCheck.json'] = { ...intRef };
  if (typeof interview.project === 'string' && interview.project) projectName = interview.project;
  interviewDetail = buildInterviewDetail(interview, interviewSkipped);

  if (interview.ready_for_ralplan !== true) {
    setStage('interview', { status: 'stopped', elapsed_s: ivDurS, detail: interviewSkipped ? '必須項目不足' : '曖昧度超過' });
    const missingEss = Array.isArray(interview.missing_essentials) ? interview.missing_essentials : [];
    const blocked: BlockedReason[] = interviewSkipped && missingEss.length > 0
      ? missingEss.filter(record).map(m => ({
          code: 'INTERVIEW_ESSENTIALS_MISSING',
          target: String(m.label ?? m.field ?? 'Specification').slice(0, 64),
          node: 'interview',
          actual: '未設定',
          threshold: '計画必須項目',
          next_action: String(m.next_action ?? 'governance/ に必須項目を記入してください').slice(0, 220),
          owner: 'human' as const,
        }))
      : (() => {
          const clarPmVal = typeof interview.weighted_clarity_permille === 'number'
            ? interview.weighted_clarity_permille
            : null;
          const ambPmVal = typeof interview.ambiguity_permille === 'number'
            ? interview.ambiguity_permille
            : (clarPmVal !== null ? Math.max(0, 1000 - clarPmVal) : null);
          const maxAmbPmVal = typeof interview.max_ambiguity_permille === 'number'
            ? interview.max_ambiguity_permille
            : 150;
          return [{
            code: 'INTERVIEW_INCOMPLETE',
            target: record(interview.next_question) && typeof interview.next_question.dimension === 'string'
              ? interview.next_question.dimension
              : 'Specification',
            node: 'interview',
            actual: ambPmVal !== null && clarPmVal !== null
              ? `曖昧度 ${(ambPmVal / 10).toFixed(1)}%（明確度 ${(clarPmVal / 10).toFixed(1)}%）`
              : '曖昧度超過',
            threshold: `曖昧度 <= ${(maxAmbPmVal / 10).toFixed(1)}%`,
            next_action: record(interview.next_question) && typeof interview.next_question.question === 'string'
              ? interview.next_question.question
              : 'prism-interview で未確定の仕様項目を明確化して intent_spec.json を更新し、再実行してください',
            owner: 'human' as const,
          }];
        })();
    const statusCode = interviewSkipped ? 'INTERVIEW_ESSENTIALS_MISSING' : 'INTERVIEW_INCOMPLETE';
    const summaryText = formatBlockedSummary(
      interviewSkipped
        ? 'Pre-HG1 は計画に欠かせない必須項目が不足しているため停止しました（推論 0 回）'
        : 'Pre-HG1 は仕様の明確化が未完了のため停止しました（推論 0 回）',
      blocked,
    );
    emitLive({
      action: 'Interview / Essentials Gate',
      outcome: 'BLOCKED',
      summary: summaryText,
      node: 'interview',
      startMs: ivStartMs,
      durationS: ivDurS,
      blocked,
    });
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

  setStage('interview', {
    status: interviewSkipped ? 'skipped' : 'done',
    elapsed_s: ivDurS,
    detail: interviewSkipped ? '明示省略（6 必須項目・簡易曖昧度確認済）' : '明確度合格',
  });

  const intentSha = typeof interview.intent_sha256 === 'string' ? interview.intent_sha256 : '';
  const epochNum = typeof interview.epoch === 'number' && Number.isSafeInteger(interview.epoch) ? interview.epoch : 1;
  const ivClarityPm =
    !interviewSkipped && typeof interview.weighted_clarity_permille === 'number'
      ? interview.weighted_clarity_permille
      : null;
  const ivScoredBy = record(interview.scored_by) ? interview.scored_by : null;
  const ivScoredByStr = ivScoredBy
    ? `${String(ivScoredBy.role ?? 'unspecified')}/${String(ivScoredBy.agent ?? 'unspecified')}`
    : '';

  // Stage 1: Deterministic HEAD context + compile-graph + Feasibility Study + Walking Skeleton BEFORE spending LLM tokens.
  ctx.phase('Pre-HG1 · 1/4 Deterministic compile-graph & ralplan-evidence');
  let chipContext = await readCommittedChipContext(ctx, rawIntentPath);
  let gov = record(chipContext.governance) ? chipContext.governance : null;
  const contractDoc = gov && record(gov['governance/contract.json']) ? gov['governance/contract.json'] : null;
  if (contractDoc) {
    const cn = contractDoc.chip_name ?? contractDoc.project;
    if (typeof cn === 'string' && cn.trim()) projectName = cn.trim().slice(0, 120);
  }
  const planDoc = gov && record(gov['governance/plan.json']) ? gov['governance/plan.json'] : null;
  const planRalplan = planDoc && record(planDoc.ralplan) ? planDoc.ralplan : null;
  if (planRalplan) {
    if (argMaxIterations === null && typeof planRalplan.max_steps === 'number' && Number.isSafeInteger(planRalplan.max_steps)) {
      maxIterations = Math.max(1, Math.min(50, planRalplan.max_steps));
    }
    if (argStepSec === null && typeof planRalplan.step_sec === 'number' && Number.isSafeInteger(planRalplan.step_sec)) {
      stepSec = Math.max(1, Math.min(3600, planRalplan.step_sec));
    }
    if (argTotalSec === null && typeof planRalplan.total_sec === 'number' && Number.isSafeInteger(planRalplan.total_sec)) {
      totalSec = Math.max(1, Math.min(86400, planRalplan.total_sec));
    }
    if (argStallSteps === null && typeof planRalplan.stall_steps === 'number' && Number.isSafeInteger(planRalplan.stall_steps)) {
      stallSteps = Math.max(1, Math.min(10, planRalplan.stall_steps));
    }
    if (argWrapUpSec === null && typeof planRalplan.wrap_up_sec === 'number' && Number.isSafeInteger(planRalplan.wrap_up_sec)) {
      wrapUpSec = Math.max(1, Math.min(600, planRalplan.wrap_up_sec));
    } else if (argWrapUpSec === null) {
      wrapUpSec = Math.min(120, Math.max(1, Math.floor(stepSec / 3)));
    }
  }
  const stepTimeoutMs = stepSec * 1000;
  const stepWrapUpMs = Math.min(wrapUpSec * 1000, Math.max(1000, Math.floor(stepTimeoutMs / 2)));

  if (gov && typeof gov['governance/budget.yaml'] === 'string') {
    budgetCharts = parseBudgetChartsFromYaml(gov['governance/budget.yaml']);
  }
  const rmInfo = buildRoleModels(chipContext);
  archModel = rmInfo.architectModel;
  archAlias = rmInfo.architectModelAlias;
  archVendor = rmInfo.architectVendor;
  revModel = rmInfo.reviewerModel;
  revAlias = rmInfo.reviewerModelAlias;
  revVendor = rmInfo.reviewerVendor;
  roleModelsDoc = rmInfo.roleModelsDoc;

  const timeouts = resolvePlanTimeouts(chipContext);
  let compiledGraph = await runCompileGraph(ctx);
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
  if (typeof compiledGraph.integration_node === 'string' && compiledGraph.integration_node) {
    integrationLabel = `${compiledGraph.integration_node} · 統合`;
  }

  // V-15 / V-21: If base_revision was supplied, mechanically diff governance/verify conditions right away.
  if (baseRevision && commitSha && commitSha !== '0'.repeat(40)) {
    lastConditionDiff = await runPreHg1Diff(ctx, baseRevision, commitSha);
    if (lastConditionDiff) {
      const dRef = await archiveJson(ctx, lastConditionDiff);
      if (dRef) archive['PreHg1ConditionDiff.json'] = { ...dRef };
      if (lastConditionDiff.relaxation_detected === true && !allowRelaxation) {
        const rels = Array.isArray(lastConditionDiff.relaxations) ? lastConditionDiff.relaxations.filter(record) : [];
        const blocked: BlockedReason[] = rels.slice(0, 8).map(r => ({
          code: 'CONDITION_RELAXED',
          target: String(r.target ?? r.file ?? 'verify/').slice(0, 64),
          node: 'ralplan',
          actual: String(r.detail ?? 'condition relaxed').slice(0, 120),
          threshold: '条件・上限の緩和にはオーナー承認が必要',
          next_action: '緩和を元に戻すか、オーナー確認後に allow_relaxation: true で再実行してください',
          owner: 'human' as const,
        }));
        const summaryText = formatBlockedSummary('Pre-HG1 は検査条件・上限の緩和差分を検出したため停止しました（推論 0 回）', blocked);
        emitLive({
          role: 'Pre-HG1',
          model: 'prism.pre-hg1-diff/v1',
          action: 'Condition Diff Relaxation Guard',
          outcome: 'BLOCKED',
          summary: summaryText,
          node: 'ralplan',
          ralplanState: 'stopped',
          blocked,
        });
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'RELAXATION_APPROVAL_REQUIRED',
            interview_skipped: interviewSkipped,
            iterations_used: 0,
            snapshot_sha256: '',
            blueprint_sha256: '',
            ralplan_sha256: '',
            challenge_verdict: null,
            critic_verdict: null,
            freeze_allowed: false,
            short_circuited_at: 'condition_diff_guard',
            condition_diff: lastConditionDiff,
            blocked_reasons: blocked,
            summary_text: summaryText,
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }
    }
  }

  const initialCheckMode: 'full' | 'fast' = fastCheckSteps && findingQueue.length > 0 ? 'fast' : 'full';
  lastCheckMode = initialCheckMode;
  const evStartMs = Date.now();
  setStage('evidence', { status: 'running', started_at_ms: evStartMs, timeout_ms: timeouts.evidenceMs, detail: 'Feasibility & L1' });
  emitLive({
    role: 'Oracle',
    model: 'prism.ralplan-evidence/v1',
    action: 'Mechanical Evidence (Feasibility & L1)',
    outcome: 'RUNNING',
    summary: `${workNodes.length} Works を検出。Feasibility Study と Walking Skeleton を実行中`,
    node: 'skeleton',
    startMs: evStartMs,
    durationS: null,
  });

  let evidence = await runDeterministicEvidence(ctx, cliMinReservePermille, maxWorkers, timeouts, {
    checkMode: initialCheckMode,
    cacheDir,
    noCache: initialCheckMode === 'full' && !cacheDir,
  });
  const evDurS = Math.max(1, Math.round((Date.now() - evStartMs) / 1000));
  if (typeof evidence.commit_sha === 'string' && /^[a-f0-9]{40}$/.test(evidence.commit_sha)) {
    commitSha = evidence.commit_sha;
  }
  budgetCharts = buildChartsFromEvidence(evidence, budgetCharts);
  let snapshotSha = typeof evidence.snapshot_sha256 === 'string' ? evidence.snapshot_sha256 : '';
  const initWsEv = record(evidence.walking_skeleton_evidence) ? evidence.walking_skeleton_evidence : {};
  lastCacheHits = Array.isArray(initWsEv.cache_hits) ? initWsEv.cache_hits.map(String) : [];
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

  const makePreHg1Summary = (patch: Partial<Record<string, JsonValue>>): Record<string, JsonValue> => ({
    interview_clarity_pct: ivClarityPm !== null ? Math.floor(ivClarityPm / 10) : null,
    interview_clarity_permille: ivClarityPm,
    interview_skipped: interviewSkipped,
    interview_scored_by: ivScoredByStr,
    feasibility_verdict: 'FEASIBLE',
    ralplan_status: 'RUNNING',
    ralplan_iteration: 0,
    ralplan_max_iterations: maxIterations,
    skeleton_status: 'PENDING',
    options_compared: 0,
    pre_mortem_bound: 0,
    pre_mortem_total: 0,
    min_reserve_pct: minRawResPm !== null ? Math.floor(minRawResPm / 10) : null,
    min_reserve_permille: minRawResPm,
    required_reserve_permille: effectiveMinReserve,
    freeze_allowed: false,
    ...patch,
  });

  if (evidence.status === 'ESCALATED_INFEASIBLE') {
    setStage('evidence', { status: 'stopped', elapsed_s: evDurS, started_at_ms: undefined, detail: '物理不成立' });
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
      role: 'Oracle',
      model: 'prism.ralplan-evidence/v1',
      action: 'Feasibility Study',
      outcome: 'INFEASIBLE',
      summary: summaryText,
      node: 'skeleton',
      startMs: evStartMs,
      durationS: evDurS,
      skeleton: 'Fail',
      hg1: 'EXPLORATION_BLOCKED',
      blocked,
      preHg1: makePreHg1Summary({
        feasibility_verdict: 'INFEASIBLE',
        ralplan_status: 'ESCALATED_INFEASIBLE',
        skeleton_status: 'SKIPPED',
      }),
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
    setStage('evidence', { status: 'stopped', elapsed_s: evDurS, started_at_ms: undefined, detail: '機械検査で停止' });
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
      role: 'Oracle',
      model: 'prism.ralplan-evidence/v1',
      action: 'Mechanical Evidence Blocked',
      outcome: 'BLOCKED',
      summary: summaryText,
      node: 'skeleton',
      startMs: evStartMs,
      durationS: evDurS,
      skeleton: 'Fail',
      hg1: 'plan_incomplete',
      budget: evBudgetVerdict,
      workMap,
      blocked,
      preHg1: makePreHg1Summary({
        ralplan_status: 'MECHANICAL_BLOCKED',
        skeleton_status: 'FAIL',
      }),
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

  setStage('evidence', { status: 'done', elapsed_s: evDurS, started_at_ms: undefined, detail: '機械検査 PASS' });
  emitLive({
    role: 'Oracle',
    model: 'prism.ralplan-evidence/v1',
    action: 'Mechanical Evidence Ready',
    outcome: 'PASS',
    summary: 'Feasibility / Walking Skeleton / Write-Scope 保護確認 PASS。合意ループを開始します',
    node: 'skeleton',
    startMs: evStartMs,
    durationS: evDurS,
    skeleton: 'DryRunPass',
    hg1: 'plan_incomplete',
    budget: evBudgetVerdict,
    preHg1: makePreHg1Summary({
      ralplan_status: 'RUNNING',
      skeleton_status: 'PASS',
    }),
  });

  // Export canonical chip-bound JSON Schemas directly from `prism schema --name ... --root .`.
  const plannerSchema = await fetchPrismSchema(ctx, 'planner_blueprint');
  const challengerSchema = await fetchPrismSchema(ctx, 'challenger_review');
  const criticSchema = await fetchPrismSchema(ctx, 'critic_review');
  let repairSchema: JsonSchema | null = null;
  if (autoRepairSteps) {
    try {
      repairSchema = await fetchPrismSchema(ctx, 'pre_hg1_repo_patch');
    } catch {
      repairSchema = {
        type: 'object',
        additionalProperties: false,
        required: ['finding_id', 'files', 'commit_message', 'handoff', 'rationale'],
        properties: {
          finding_id: { type: 'string', minLength: 1, maxLength: 64 },
          files: {
            type: 'array',
            maxItems: 16,
            items: {
              type: 'object',
              additionalProperties: false,
              required: ['path', 'content'],
              properties: {
                path: { type: 'string', minLength: 1, maxLength: 220 },
                content: { type: 'string', maxLength: 131072 },
              },
            },
          },
          commit_message: { type: 'string', minLength: 1, maxLength: 160 },
          handoff: {
            type: 'object',
            additionalProperties: false,
            required: ['done', 'remaining', 'next', 'completed'],
            properties: {
              done: { type: 'array', maxItems: 12, items: { type: 'string' } },
              remaining: { type: 'array', maxItems: 12, items: { type: 'string' } },
              next: { type: 'string', minLength: 1, maxLength: 240 },
              completed: { type: 'boolean' },
            },
          },
          rationale: { type: 'string', minLength: 1, maxLength: 300 },
        },
      };
    }
  }

  const completedIterations: JsonValue[] = [];
  let priorFeedback: JsonValue | null = null;
  let lastBlueprintSha = '';
  let lastChallengeVerdict: string | null = null;
  let lastCriticVerdict: string | null = null;

  const upsertWorker = (id: string, role: string, state: string, model: string, vendor: string) => {
    const idx = workerSnapshots.findIndex(w => record(w) && w.id === id);
    const entry: Record<string, JsonValue> = { id, role, state, node: 'ralplan', model, vendor };
    if (idx >= 0) workerSnapshots[idx] = entry;
    else workerSnapshots.push(entry);
  };

  for (let iteration = 1; iteration <= maxIterations; iteration++) {
    currentStepIndex = iteration;
    currentStepStartMs = Date.now();

    // V-19: Enforce total wall-time cap cleanly between steps.
    if ((currentStepStartMs - runStartMs) / 1000 >= totalSec && iteration > 1) {
      return {
        report: {
          schema: 'prism.pre-hg1-ralplan/v1',
          status: 'TOTAL_TIME_EXCEEDED',
          interview_skipped: interviewSkipped,
          iterations_used: iteration - 1,
          snapshot_sha256: snapshotSha,
          blueprint_sha256: lastBlueprintSha,
          ralplan_sha256: '',
          min_reserve_permille: effectiveMinReserve,
          challenge_verdict: lastChallengeVerdict,
          critic_verdict: lastCriticVerdict,
          timeout_handoffs: timeoutHandoffs,
          handoff: lastHandoff,
          freeze_allowed: false,
          short_circuited_at: 'total_time_cap',
          can_promote: false,
          can_approve_from_file: false,
        },
        archive,
      };
    }

    // V-17 / V-18 / V-20 / V-21: Single-finding scoped governance/verify repair step (1 step = 1 commit).
    if (autoRepairSteps && findingQueue.length > 0 && repairSchema) {
      const currentFinding = findingQueue[0];
      currentFindingLabel = `${currentFinding.id}: ${currentFinding.summary.slice(0, 80)}`;
      findingRepeatCounts[currentFinding.id] = (findingRepeatCounts[currentFinding.id] ?? 0) + 1;
      if (findingRepeatCounts[currentFinding.id] > stallSteps) {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'STALLED_ON_FINDING',
            interview_skipped: interviewSkipped,
            iterations_used: iteration - 1,
            stalled_finding: currentFinding.id,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            min_reserve_permille: effectiveMinReserve,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            timeout_handoffs: timeoutHandoffs,
            handoff: lastHandoff,
            freeze_allowed: false,
            short_circuited_at: 'stall_steps',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }

      ctx.phase(`Pre-HG1 · step ${iteration}/${maxIterations} · Repair ${currentFinding.id}`);
      const repStartMs = Date.now();
      activeRole = {
        role: 'planner',
        role_label: `修正ステップ (${currentFinding.id})`,
        model: archModel || 'prism-architect',
        vendor: archVendor,
        iteration,
        started_at_ms: repStartMs,
        timeout_ms: stepTimeoutMs,
        repair_retries: 0,
      };
      setStage('plan', { status: 'running', started_at_ms: repStartMs, timeout_ms: stepTimeoutMs, detail: `${currentFinding.id} 修正中` });
      emitLive({
        role: 'Planner',
        model: archModel || 'prism-architect',
        action: `修正ステップ ${iteration}/${maxIterations} · ${currentFinding.id}`,
        outcome: 'RUNNING',
        summary: currentFinding.summary,
        node: 'ralplan',
        startMs: repStartMs,
        durationS: null,
        skeleton: 'DryRunPass',
        hg1: 'plan_incomplete',
        budget: evBudgetVerdict,
      });

      const relevantFiles: Record<string, JsonValue> = {};
      for (const rel of currentFinding.files) {
        try {
          validateScopedPreHg1Path(rel);
          const content = await readHeadFile(ctx, rel, false);
          if (content !== null) relevantFiles[rel] = content;
        } catch {
          // Ignore non-scoped path hints
        }
      }

      const repairRes = await runStructuredSubagent(ctx, {
        role: 'prism-architect',
        mode: 'pre_hg1_repair',
        label: `Pre-HG1 Repair · ${currentFinding.id} · step-${iteration}`,
        schemaName: 'pre_hg1_repo_patch',
        outputSchema: repairSchema,
        timeoutMs: stepTimeoutMs,
        wrapUpMs: stepWrapUpMs,
        allowTimeoutHandoff: true,
        task:
          `Fix ONLY finding ${currentFinding.id} strictly inside governance/ or verify/. ` +
          'Never silently relax verification limits, worst-case corners, or stress constants. ' +
          'Return a canonical pre_hg1_repo_patch with concise handoff (done, remaining, next, completed).',
        data: {
          step: iteration,
          max_steps: maxIterations,
          finding: {
            id: currentFinding.id,
            summary: currentFinding.summary,
            files: currentFinding.files,
          },
          prior_handoff: lastHandoff,
          relevant_files: relevantFiles,
          governance: chipContext.governance ?? {},
          evidence_summary: {
            status: evidence.status ?? '',
            snapshot_sha256: snapshotSha,
            blocked_reasons: evidence.blocked_reasons ?? [],
          },
        },
        validateSemantic: payload => validateWithPrismCli(ctx, 'pre_hg1_repo_patch', payload, { root: '.' }),
      });

      activeRole = null;
      const repDurS = Math.max(1, Math.round((Date.now() - repStartMs) / 1000));
      if (repairRes.timedOut) {
        timeoutHandoffs += 1;
        consecutiveTimeouts[currentFinding.id] = (consecutiveTimeouts[currentFinding.id] ?? 0) + 1;
        lastHandoff = {
          timed_out: true,
          finding_id: currentFinding.id,
          step: iteration,
          done: [],
          remaining: [currentFinding.summary],
          next: `Continue remaining work for ${currentFinding.id} within ${stepSec}s timebox`,
          completed: false,
        };
        emitLive({
          role: 'Planner',
          model: archModel || 'prism-architect',
          action: `修正ステップ ${iteration} 時間切れ引継 (${currentFinding.id})`,
          outcome: 'REVISE',
          summary: `時間上限（${stepSec}s）到達のため未完のまま引き継ぎ（連続 ${consecutiveTimeouts[currentFinding.id]} 回）`,
          node: 'ralplan',
          startMs: repStartMs,
          durationS: repDurS,
          ralplanState: 'revised',
          skeleton: 'Pending',
          hg1: 'plan_incomplete',
          budget: evBudgetVerdict,
        });
        if (consecutiveTimeouts[currentFinding.id] >= 2) {
          return {
            report: {
              schema: 'prism.pre-hg1-ralplan/v1',
              status: 'STEP_TIMEOUT_ESCALATION',
              interview_skipped: interviewSkipped,
              iterations_used: iteration,
              stalled_finding: currentFinding.id,
              snapshot_sha256: snapshotSha,
              blueprint_sha256: lastBlueprintSha,
              ralplan_sha256: '',
              min_reserve_permille: effectiveMinReserve,
              challenge_verdict: lastChallengeVerdict,
              critic_verdict: lastCriticVerdict,
              timeout_handoffs: timeoutHandoffs,
              handoff: lastHandoff,
              freeze_allowed: false,
              short_circuited_at: 'step_timeout_escalation',
              can_promote: false,
              can_approve_from_file: false,
            },
            archive,
          };
        }
        if (iteration < maxIterations) continue;
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'MAX_STEPS_REACHED',
            interview_skipped: interviewSkipped,
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            min_reserve_permille: effectiveMinReserve,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            timeout_handoffs: timeoutHandoffs,
            handoff: lastHandoff,
            freeze_allowed: false,
            short_circuited_at: 'max_steps',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }

      consecutiveTimeouts[currentFinding.id] = 0;
      const patchPayload = repairRes.payload;
      const prevHead = commitSha;
      const applied = await applyScopedPreHg1Patch(
        ctx,
        patchPayload.files,
        typeof patchPayload.commit_message === 'string' ? patchPayload.commit_message : `fix(pre-hg1): ${currentFinding.id}`,
      );
      if (applied.newHead) commitSha = applied.newHead;
      lastHandoff = record(patchPayload.handoff) ? patchPayload.handoff : null;

      // V-15 / V-21: Mechanically inspect diff of governance/verify after every step commit.
      if (applied.committed && prevHead && commitSha && prevHead !== commitSha) {
        const stepDiff = await runPreHg1Diff(ctx, prevHead, commitSha);
        if (stepDiff) {
          lastConditionDiff = stepDiff;
          const dRef = await archiveJson(ctx, stepDiff);
          if (dRef) archive[`PreHg1ConditionDiff-step${iteration}.json`] = { ...dRef };
          if (stepDiff.relaxation_detected === true && !allowRelaxation) {
            const rels = Array.isArray(stepDiff.relaxations) ? stepDiff.relaxations.filter(record) : [];
            const blocked: BlockedReason[] = rels.slice(0, 8).map(r => ({
              code: 'CONDITION_RELAXED',
              target: String(r.target ?? r.file ?? 'verify/').slice(0, 64),
              node: 'ralplan',
              actual: String(r.detail ?? 'condition relaxed').slice(0, 120),
              threshold: '条件・上限の緩和にはオーナー承認が必要',
              next_action: '緩和を元に戻すか、オーナー確認後に allow_relaxation: true で再実行してください',
              owner: 'human' as const,
            }));
            const summaryText = formatBlockedSummary(
              `Step ${iteration}（${currentFinding.id}）で検査条件・上限の緩和差分を検出したため停止しました`,
              blocked,
            );
            emitLive({
              role: 'Pre-HG1',
              model: 'prism.pre-hg1-diff/v1',
              action: `Step ${iteration} Relaxation Guard`,
              outcome: 'BLOCKED',
              summary: summaryText,
              node: 'ralplan',
              ralplanState: 'stopped',
              blocked,
            });
            return {
              report: {
                schema: 'prism.pre-hg1-ralplan/v1',
                status: 'RELAXATION_APPROVAL_REQUIRED',
                interview_skipped: interviewSkipped,
                iterations_used: iteration,
                snapshot_sha256: snapshotSha,
                blueprint_sha256: lastBlueprintSha,
                ralplan_sha256: '',
                min_reserve_permille: effectiveMinReserve,
                challenge_verdict: lastChallengeVerdict,
                critic_verdict: lastCriticVerdict,
                timeout_handoffs: timeoutHandoffs,
                condition_diff: stepDiff,
                handoff: lastHandoff,
                blocked_reasons: blocked,
                summary_text: summaryText,
                freeze_allowed: false,
                short_circuited_at: 'condition_diff_guard',
                can_promote: false,
                can_approve_from_file: false,
              },
              archive,
            };
          }
        }
      }

      // V-20: Re-run mechanical evidence OUTSIDE step_sec using per-Work cache (and optional fast mode during steps).
      chipContext = await readCommittedChipContext(ctx, rawIntentPath);
      gov = record(chipContext.governance) ? chipContext.governance : null;
      compiledGraph = await runCompileGraph(ctx);
      const stepCheckMode: 'full' | 'fast' = fastCheckSteps ? 'fast' : 'full';
      lastCheckMode = stepCheckMode;
      evidence = await runDeterministicEvidence(ctx, cliMinReservePermille, maxWorkers, timeouts, {
        checkMode: stepCheckMode,
        cacheDir,
        noCache: false,
      });
      snapshotSha = typeof evidence.snapshot_sha256 === 'string' ? evidence.snapshot_sha256 : snapshotSha;
      const stepWsEv = record(evidence.walking_skeleton_evidence) ? evidence.walking_skeleton_evidence : {};
      lastCacheHits = Array.isArray(stepWsEv.cache_hits) ? stepWsEv.cache_hits.map(String) : [];
      const hCompleted = record(patchPayload.handoff) && patchPayload.handoff.completed === true;
      if (hCompleted && evidence.status === 'EVIDENCE_READY') {
        findingQueue.shift();
        currentFindingLabel = findingQueue.length > 0 ? `${findingQueue[0].id}: ${findingQueue[0].summary.slice(0, 80)}` : '';
      }
      emitLive({
        role: 'Planner',
        model: archModel || 'prism-architect',
        action: `修正ステップ ${iteration} 完了 (${currentFinding.id})`,
        outcome: evidence.status === 'EVIDENCE_READY' ? 'DONE' : 'REVISE',
        summary: `適用 ${applied.applied.length} ファイル · 機械検査=${String(evidence.status)} · 残指摘 ${findingQueue.length} 件`,
        node: 'ralplan',
        startMs: repStartMs,
        durationS: repDurS,
        skeleton: evidence.status === 'EVIDENCE_READY' ? 'DryRunPass' : 'Fail',
        hg1: 'plan_incomplete',
        budget: evBudgetVerdict,
      });
      if (findingQueue.length > 0 || evidence.status !== 'EVIDENCE_READY') {
        if (iteration < maxIterations) continue;
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: evidence.status === 'EVIDENCE_READY' ? 'MAX_STEPS_REACHED' : 'MECHANICAL_BLOCKED',
            interview_skipped: interviewSkipped,
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            min_reserve_permille: effectiveMinReserve,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            timeout_handoffs: timeoutHandoffs,
            handoff: lastHandoff,
            cache_hits: lastCacheHits,
            check_mode: lastCheckMode,
            freeze_allowed: false,
            short_circuited_at: 'repair_steps',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }
      // All queued findings completed and evidence ready; proceed to Blueprint/Challenger/Critic!
      currentFindingLabel = '';
    }

    const iterView: IterationView = { iteration, status: 'RUNNING' };
    iterationViews.push(iterView);

    // Stage 2: Planner blueprint (E-02 explicit start & end events; V-18 total-step timebox).
    ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 2/4 Planner blueprint`);
    const plStartMs = Date.now();
    activeRole = {
      role: 'planner',
      role_label: '計画役',
      model: archModel || 'prism-architect',
      vendor: archVendor,
      iteration,
      started_at_ms: plStartMs,
      timeout_ms: stepTimeoutMs,
      repair_retries: 0,
    };
    setStage('plan', { status: 'running', started_at_ms: plStartMs, timeout_ms: stepTimeoutMs, detail: `${iteration} 周目 実行中` });
    upsertWorker(`pl-${iteration}`, 'planner', 'running', archModel || 'prism-architect', archVendor);
    emitLive({
      role: 'Planner',
      model: archModel || 'prism-architect',
      action: `計画役 · ${iteration} 周目 開始`,
      outcome: 'RUNNING',
      summary: `計画役（${archModel || 'prism-architect'}）が ${iteration} 周目の設計計画と前提仮定を作成中`,
      node: 'ralplan',
      startMs: plStartMs,
      durationS: null,
      skeleton: 'DryRunPass',
      hg1: 'plan_incomplete',
      budget: evBudgetVerdict,
      preHg1: makePreHg1Summary({ ralplan_status: 'RUNNING', ralplan_iteration: iteration, skeleton_status: 'PASS' }),
    });

    const planRes = await runStructuredSubagent(ctx, {
      role: 'prism-architect',
      mode: 'pre_hg1_plan',
      label: `Pre-HG1 Planner · iter-${iteration}`,
      schemaName: 'planner_blueprint',
      outputSchema: plannerSchema,
      timeoutMs: stepTimeoutMs,
      wrapUpMs: stepWrapUpMs,
      allowTimeoutHandoff: true,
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
        ...(lastHandoff ? { prior_handoff: lastHandoff } : {}),
        ...(lastConditionDiff ? { condition_diff: lastConditionDiff } : {}),
      },
      validateSemantic: payload => validateWithPrismCli(ctx, 'planner_blueprint', payload, { root: '.' }),
    });
    if (planRes.timedOut) {
      timeoutHandoffs += 1;
      consecutiveTimeouts.__planner__ = (consecutiveTimeouts.__planner__ ?? 0) + 1;
      lastHandoff = {
        timed_out: true,
        finding_id: 'planner_blueprint',
        step: iteration,
        done: [],
        remaining: ['Complete planner_blueprint within step timebox'],
        next: 'Resume planner_blueprint from committed HEAD state',
        completed: false,
      };
      activeRole = null;
      iterView.status = 'REVISED';
      if (consecutiveTimeouts.__planner__ >= 2 || iteration >= maxIterations) {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: consecutiveTimeouts.__planner__ >= 2 ? 'STEP_TIMEOUT_ESCALATION' : 'MAX_STEPS_REACHED',
            interview_skipped: interviewSkipped,
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            min_reserve_permille: effectiveMinReserve,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            timeout_handoffs: timeoutHandoffs,
            handoff: lastHandoff,
            freeze_allowed: false,
            short_circuited_at: 'planner_timeout',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }
      continue;
    }
    consecutiveTimeouts.__planner__ = 0;
    const plDurS = Math.max(1, Math.round((Date.now() - plStartMs) / 1000));
    const plRetries = Math.max(0, planRes.attemptsUsed - 1);
    const blueprint = planRes.payload;
    lastBlueprintSha = planRes.payloadSha256;
    const bpRef = await archiveJson(ctx, blueprint);
    if (bpRef) archive['PreHg1Blueprint.json'] = { ...bpRef };

    iterView.planner = summarizePlannerForDashboard(blueprint, archModel || 'prism-architect', archVendor, plDurS, plRetries);
    upsertWorker(`pl-${iteration}`, 'planner', 'completed', archModel || 'prism-architect', archVendor);
    setStage('plan', {
      status: 'done',
      elapsed_s: plDurS,
      started_at_ms: undefined,
      repair_retries: plRetries,
      detail: `${iteration} 周目 完了`,
    });
    activeRole = null;
    emitLive({
      role: 'Planner',
      model: archModel || 'prism-architect',
      action: `計画役 · ${iteration} 周目 完了`,
      outcome: 'DONE',
      summary: `採用案 ${String(iterView.planner.adopted_option || '—')}（${Array.isArray(blueprint.options) ? blueprint.options.length : 0} 案比較、再試行 ${plRetries} 回）`,
      node: 'ralplan',
      startMs: plStartMs,
      durationS: plDurS,
      skeleton: 'DryRunPass',
      hg1: 'plan_incomplete',
      budget: evBudgetVerdict,
      preHg1: makePreHg1Summary({
        ralplan_status: 'RUNNING',
        ralplan_iteration: iteration,
        skeleton_status: 'PASS',
        options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
        pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
        pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
      }),
    });

    // Stage 3: Challenger stress-tests blueprint against deterministic evidence (E-02 explicit start & end).
    ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 3/4 Challenger review`);
    const chStartMs = Date.now();
    activeRole = {
      role: 'challenger',
      role_label: '反論役',
      model: archModel || 'prism-architect',
      vendor: archVendor,
      iteration,
      started_at_ms: chStartMs,
      timeout_ms: ROLE_TIMEOUT_MS,
      repair_retries: 0,
    };
    setStage('challenge', { status: 'running', started_at_ms: chStartMs, timeout_ms: ROLE_TIMEOUT_MS, detail: `${iteration} 周目 実行中` });
    upsertWorker(`ch-${iteration}`, 'challenger', 'running', archModel || 'prism-architect', archVendor);
    emitLive({
      role: 'Challenger',
      model: archModel || 'prism-architect',
      action: `反論役 · ${iteration} 周目 開始`,
      outcome: 'RUNNING',
      summary: `反論役（${archModel || 'prism-architect'}）が前提仮定と抜け穴を精査中`,
      node: 'ralplan',
      startMs: chStartMs,
      durationS: null,
      skeleton: 'DryRunPass',
      hg1: 'plan_incomplete',
      budget: evBudgetVerdict,
      preHg1: makePreHg1Summary({
        ralplan_status: 'RUNNING',
        ralplan_iteration: iteration,
        skeleton_status: 'PASS',
        options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
        pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
        pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
      }),
    });

    const expectedChModel = archAlias || archModel || 'prism-architect';
    const challengeRes = await runStructuredSubagent(ctx, {
      role: 'prism-architect',
      mode: 'pre_hg1_challenge',
      label: `Pre-HG1 Challenger · iter-${iteration}`,
      schemaName: 'challenger_review',
      outputSchema: challengerSchema,
      timeoutMs: stepTimeoutMs,
      wrapUpMs: stepWrapUpMs,
      task:
        'Challenge the planner_blueprint against the deterministic Feasibility Study, Walking Skeleton evidence, ' +
        `and governance files. Set "model" strictly to the exact literal string ${JSON.stringify(expectedChModel)} ` +
        'and echo the exact snapshot_sha256. ' +
        'Return REVISE if any assumption or binding is unsupported. ' +
        'Set requires_repo_edit=true ONLY if fixing the issue requires modifying committed governance/* or verify/* files; ' +
        'set requires_repo_edit=false when revising planner_blueprint alone suffices.',
      data: {
        iteration,
        assigned_model: expectedChModel,
        snapshot_sha256: snapshotSha,
        interview_check: interview,
        ...chipContext,
        compiled_graph: compiledGraph,
        blueprint,
        evidence,
        ...(lastConditionDiff ? { condition_diff: lastConditionDiff } : {}),
      },
      normalizeBeforeValidate: archAlias ? payload => ({ ...payload, model: archAlias }) : undefined,
      async validateSemantic(payload) {
        if (snapshotSha && payload.snapshot_sha256 !== snapshotSha) {
          return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
        }
        return validateWithPrismCli(ctx, 'challenger_review', payload, { root: '.' });
      },
    });
    const chDurS = Math.max(1, Math.round((Date.now() - chStartMs) / 1000));
    const chRetries = Math.max(0, challengeRes.attemptsUsed - 1);
    const challenge = challengeRes.payload;
    lastChallengeVerdict = String(challenge.verdict);
    const chRef = await archiveJson(ctx, challenge);
    if (chRef) archive['PreHg1Challenge.json'] = { ...chRef };

    iterView.challenger = summarizeChallengerForDashboard(challenge, archModel || 'prism-architect', archVendor, chDurS, chRetries);
    upsertWorker(`ch-${iteration}`, 'challenger', 'completed', archModel || 'prism-architect', archVendor);
    activeRole = null;

    if (challenge.verdict === 'REVISE') {
      iterView.status = 'REVISED';
      iterView.critic = {
        model: 'skipped/challenger-revise',
        vendor: '',
        verdict: 'SKIPPED_CHALLENGER_REVISE',
        requires_repo_edit: false,
        p0_loopholes: [],
        p1_findings: [],
        rationale: '反論役による差し戻しのため、この周の別ベンダー監査は省略されました。',
      };
      setStage('challenge', {
        status: 'revised',
        elapsed_s: chDurS,
        started_at_ms: undefined,
        repair_retries: chRetries,
        detail: `${iteration} 周目 差し戻し`,
      });
      setStage('critic', { status: 'skipped', detail: `${iteration} 周目 省略（反論差戻）` });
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
      const chConcerns = Array.isArray(iterView.challenger.concerns) ? iterView.challenger.concerns : [];
      emitLive({
        role: 'Challenger',
        model: archModel || 'prism-architect',
        action: `反論役 · ${iteration} 周目 差し戻し`,
        outcome: 'REVISE',
        summary: String(chConcerns[0] ?? iterView.challenger.rationale ?? 'REVISE'),
        node: 'ralplan',
        startMs: chStartMs,
        durationS: chDurS,
        ralplanState: 'revised',
        skeleton: 'DryRunPass',
        hg1: 'plan_incomplete',
        budget: evBudgetVerdict,
        preHg1: makePreHg1Summary({
          ralplan_status: challenge.requires_repo_edit === true ? 'COMMIT_REVISION_REQUIRED' : 'REVISE_REQUIRED',
          ralplan_iteration: iteration,
          skeleton_status: 'PASS',
          options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
          pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
          pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
        }),
      });
      if (challenge.requires_repo_edit === true) {
        if (autoRepairSteps && iteration < maxIterations) {
          const chConcernList = Array.isArray(challenge.concerns) ? challenge.concerns.map(String) : [];
          findingQueue.push({
            id: `CH-ITER${iteration}`,
            summary: String(chConcernList[0] || challenge.steelman_summary || 'Challenger repo fix required').slice(0, 300),
            priority: 1,
            files: ['governance/plan.json', 'governance/contract.json', 'verify/run_work.py'],
          });
          priorFeedback = { stage: 'challenger', iteration, report: challenge };
          continue;
        }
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

    setStage('challenge', {
      status: 'done',
      elapsed_s: chDurS,
      started_at_ms: undefined,
      repair_retries: chRetries,
      detail: `${iteration} 周目 PASS`,
    });
    emitLive({
      role: 'Challenger',
      model: archModel || 'prism-architect',
      action: `反論役 · ${iteration} 周目 PASS`,
      outcome: 'PASS',
      summary: String(iterView.challenger.rationale || '反論チェックを通過しました'),
      node: 'ralplan',
      startMs: chStartMs,
      durationS: chDurS,
      skeleton: 'DryRunPass',
      hg1: 'plan_incomplete',
      budget: evBudgetVerdict,
      preHg1: makePreHg1Summary({
        ralplan_status: 'RUNNING',
        ralplan_iteration: iteration,
        skeleton_status: 'PASS',
        options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
        pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
        pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
      }),
    });

    // V-20: Mandatory full uncached re-verification across ALL Works right before Cross-Vendor Critic / Consensus!
    if (lastCheckMode === 'fast' || lastCacheHits.length > 0) {
      ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · Full uncached verification before consensus`);
      const fullStartMs = Date.now();
      setStage('evidence', { status: 'running', started_at_ms: fullStartMs, timeout_ms: timeouts.evidenceMs, detail: '合意前の全件再検証' });
      evidence = await runDeterministicEvidence(ctx, cliMinReservePermille, maxWorkers, timeouts, {
        checkMode: 'full',
        cacheDir,
        noCache: true,
      });
      const fullDurS = Math.max(1, Math.round((Date.now() - fullStartMs) / 1000));
      snapshotSha = typeof evidence.snapshot_sha256 === 'string' ? evidence.snapshot_sha256 : snapshotSha;
      lastCheckMode = 'full';
      lastCacheHits = [];
      setStage('evidence', {
        status: evidence.status === 'EVIDENCE_READY' ? 'done' : 'stopped',
        elapsed_s: fullDurS,
        started_at_ms: undefined,
        detail: evidence.status === 'EVIDENCE_READY' ? '全件再検証 PASS' : '全件再検証 FAIL',
      });
      if (evidence.status !== 'EVIDENCE_READY') {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: evidence.status === 'ESCALATED_INFEASIBLE' ? 'ESCALATED_INFEASIBLE' : 'MECHANICAL_BLOCKED',
            interview_skipped: interviewSkipped,
            iterations_used: iteration,
            snapshot_sha256: snapshotSha,
            blueprint_sha256: lastBlueprintSha,
            ralplan_sha256: '',
            min_reserve_permille: effectiveMinReserve,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: null,
            timeout_handoffs: timeoutHandoffs,
            freeze_allowed: false,
            short_circuited_at: 'pre_consensus_full_check',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }
    }

    // Stage 4: Cross-vendor Reviewer independent Critic audit (E-02 explicit start & end; E-04 node='ralplan' NEVER 'hg2').
    ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 4/4 Cross-vendor critic`);
    const crStartMs = Date.now();
    activeRole = {
      role: 'critic',
      role_label: '監査役（別ベンダー）',
      model: revModel || 'prism-reviewer',
      vendor: revVendor,
      iteration,
      started_at_ms: crStartMs,
      timeout_ms: stepTimeoutMs,
      repair_retries: 0,
    };
    setStage('critic', { status: 'running', started_at_ms: crStartMs, timeout_ms: stepTimeoutMs, detail: `${iteration} 周目 監査中` });
    upsertWorker(`cr-${iteration}`, 'critic', 'running', revModel || 'prism-reviewer', revVendor);
    emitLive({
      role: 'Critic',
      model: revModel || 'prism-reviewer',
      action: `監査役 · ${iteration} 周目 開始`,
      outcome: 'RUNNING',
      summary: `別ベンダー監査役（${revModel || 'prism-reviewer'}）が抜け穴と採点基準を独立監査中`,
      node: 'ralplan',
      startMs: crStartMs,
      durationS: null,
      skeleton: 'DryRunPass',
      hg1: 'plan_incomplete',
      budget: evBudgetVerdict,
      preHg1: makePreHg1Summary({
        ralplan_status: 'RUNNING',
        ralplan_iteration: iteration,
        skeleton_status: 'PASS',
        options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
        pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
        pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
      }),
    });

    const expectedCrModel = revAlias || revModel || 'prism-reviewer';
    const criticRes = await runStructuredSubagent(ctx, {
      role: 'prism-reviewer',
      mode: 'pre_hg1_critic',
      label: `Pre-HG1 Critic · iter-${iteration}`,
      schemaName: 'critic_review',
      outputSchema: criticSchema,
      timeoutMs: stepTimeoutMs,
      wrapUpMs: stepWrapUpMs,
      task:
        'Independently audit the planner_blueprint, deterministic evidence, governance files, and challenger_review. ' +
        `Set "model" strictly to the exact literal string ${JSON.stringify(expectedCrModel)} ` +
        '(never copy challenger_review.model or prism-architect/prism-builder models) and echo the exact snapshot_sha256. ' +
        'Return REJECT if any P0 loophole, reward-hacking gap, or missing macro guard exists. ' +
        'Set requires_repo_edit=true ONLY if fixing the defect requires modifying committed governance/* or verify/* files; ' +
        'set requires_repo_edit=false when revising planner_blueprint alone suffices.',
      data: {
        iteration,
        assigned_model: expectedCrModel,
        snapshot_sha256: snapshotSha,
        interview_check: interview,
        ...chipContext,
        compiled_graph: compiledGraph,
        blueprint,
        evidence,
        challenge,
        ...(lastConditionDiff ? { condition_diff: lastConditionDiff } : {}),
      },
      // Host-authoritative model attribution: prismGuardHooks locks dispatch to HEAD:prism.json prism-reviewer,
      // preventing LLMs (e.g. Gemini) from triggering spurious same_vendor_critic retries by echoing challenge.model.
      // Cross-vendor enforcement stays 100% fail-closed because revAlias comes from committed HEAD:prism.json.
      normalizeBeforeValidate: revAlias ? payload => ({ ...payload, model: revAlias }) : undefined,
      async validateSemantic(payload) {
        if (snapshotSha && payload.snapshot_sha256 !== snapshotSha) {
          return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
        }
        return validateWithPrismCli(ctx, 'critic_review', payload, { root: '.' });
      },
    });
    const crDurS = Math.max(1, Math.round((Date.now() - crStartMs) / 1000));
    const crRetries = Math.max(0, criticRes.attemptsUsed - 1);
    const critic = criticRes.payload;
    lastCriticVerdict = String(critic.verdict);
    const crRef = await archiveJson(ctx, critic);
    if (crRef) archive['PreHg1Critic.json'] = { ...crRef };

    iterView.critic = summarizeCriticForDashboard(critic, revModel || 'prism-reviewer', revVendor, crDurS, crRetries);
    upsertWorker(`cr-${iteration}`, 'critic', 'completed', revModel || 'prism-reviewer', revVendor);
    activeRole = null;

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
      setStage('critic', {
        status: 'done',
        elapsed_s: crDurS,
        started_at_ms: undefined,
        repair_retries: crRetries,
        detail: `${iteration} 周目 APPROVE`,
      });
      emitLive({
        role: 'Critic',
        model: String(iterView.critic.model || revModel || 'prism-reviewer'),
        action: `監査役 · ${iteration} 周目 APPROVE`,
        outcome: 'APPROVE',
        summary: String(iterView.critic.rationale || '別ベンダー監査役が承認しました'),
        node: 'ralplan',
        startMs: crStartMs,
        durationS: crDurS,
        skeleton: 'DryRunPass',
        hg1: 'plan_incomplete',
        budget: evBudgetVerdict,
      });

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

      const rcStartMs = Date.now();
      setStage('consensus', { status: 'running', started_at_ms: rcStartMs, timeout_ms: 120_000, detail: 'ralplan-check 実行中' });
      emitLive({
        role: 'Pre-HG1',
        model: 'prism.ralplan-check/v1',
        action: `ralplan-check · ${iteration} 周目 開始`,
        outcome: 'RUNNING',
        summary: '機械ゲート ralplan-check で合意・モデル独立性・事前制約を照合中',
        node: 'ralplan',
        startMs: rcStartMs,
        durationS: null,
        skeleton: 'DryRunPass',
        hg1: 'plan_incomplete',
        budget: evBudgetVerdict,
      });

      const gate = await runRalplanCheck(ctx, rawIntentPath, ralplanDoc, cliMinReservePermille);
      const rcDurS = Math.max(1, Math.round((Date.now() - rcStartMs) / 1000));
      const gateRef = await archiveJson(ctx, gate);
      if (gateRef) archive['RalplanCheck.json'] = { ...gateRef };

      if (gate.freeze_allowed === true) {
        iterView.status = 'CONSENSUS';
        setStage('consensus', { status: 'done', elapsed_s: rcDurS, started_at_ms: undefined, detail: `${iteration} 周目で合意` });
        emitLive({
          role: 'Pre-HG1',
          model: 'prism.ralplan-check/v1',
          action: `合意完了 (Iter ${iteration})`,
          outcome: 'PASS',
          summary: '計画役・反論役・別ベンダー監査役の合意と ralplan-check を通過。HG1 資料生成が可能です',
          node: 'hg1',
          startMs: rcStartMs,
          durationS: rcDurS,
          ralplanState: 'done',
          skeleton: 'DryRunPass',
          hg1: 'READY_TO_FREEZE',
          budget: evBudgetVerdict,
          preHg1: makePreHg1Summary({
            ralplan_status: 'CONSENSUS_APPROVED',
            ralplan_iteration: iteration,
            skeleton_status: 'PASS',
            options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
            pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
            pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
            freeze_allowed: true,
          }),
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

      iterView.status = 'STOPPED';
      setStage('consensus', { status: 'stopped', elapsed_s: rcDurS, started_at_ms: undefined, detail: 'ralplan-check ブロック' });
      emitLive({
        role: 'Pre-HG1',
        model: 'prism.ralplan-check/v1',
        action: `ralplan-check · ${iteration} 周目 ブロック`,
        outcome: 'BLOCKED',
        summary: 'ralplan-check が freeze_allowed=false を返しました',
        node: 'ralplan',
        startMs: rcStartMs,
        durationS: rcDurS,
        ralplanState: 'stopped',
        skeleton: 'DryRunPass',
        hg1: 'plan_incomplete',
        budget: evBudgetVerdict,
        preHg1: makePreHg1Summary({
          ralplan_status: 'RALPLAN_CHECK_BLOCKED',
          ralplan_iteration: iteration,
          skeleton_status: 'PASS',
        }),
      });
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

    // Critic REJECT (E-02 & E-03: emit live update and preserve full P0/P1 findings!).
    iterView.status = 'REJECTED';
    setStage('critic', {
      status: 'revised',
      elapsed_s: crDurS,
      started_at_ms: undefined,
      repair_retries: crRetries,
      detail: `${iteration} 周目 REJECT`,
    });
    const p0List = Array.isArray(iterView.critic.p0_loopholes) ? iterView.critic.p0_loopholes : [];
    emitLive({
      role: 'Critic',
      model: String(iterView.critic.model || revModel || 'prism-reviewer'),
      action: `監査役 · ${iteration} 周目 REJECT`,
      outcome: 'REJECT',
      summary: String(p0List[0] ?? iterView.critic.rationale ?? '監査役が P0 指摘で差し戻しました'),
      node: 'ralplan',
      startMs: crStartMs,
      durationS: crDurS,
      ralplanState: 'revised',
      skeleton: 'DryRunPass',
      hg1: 'plan_incomplete',
      budget: evBudgetVerdict,
      preHg1: makePreHg1Summary({
        ralplan_status: critic.requires_repo_edit === true ? 'COMMIT_REVISION_REQUIRED' : 'CRITIC_REJECTED',
        ralplan_iteration: iteration,
        skeleton_status: 'PASS',
        options_compared: Array.isArray(blueprint.options) ? blueprint.options.length : 0,
        pre_mortem_bound: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
        pre_mortem_total: Array.isArray(blueprint.pre_mortem) ? blueprint.pre_mortem.length : 0,
      }),
    });

    if (critic.verdict === 'REJECT' && critic.requires_repo_edit === true) {
      if (autoRepairSteps && iteration < maxIterations) {
        const rawP0 = Array.isArray(critic.p0_loopholes) ? critic.p0_loopholes.filter(record) : [];
        if (rawP0.length > 0) {
          for (const item of rawP0) {
            findingQueue.push({
              id: String(item.id ?? `CR-P0-${iteration}`).slice(0, 64),
              summary: String(item.summary ?? 'Critic P0 repo fix required').slice(0, 300),
              priority: 0,
              files: ['governance/plan.json', 'governance/contract.json', 'verify/run_work.py'],
            });
          }
        } else {
          findingQueue.push({
            id: `CR-ITER${iteration}`,
            summary: String(critic.rationale ?? 'Critic repo fix required').slice(0, 300),
            priority: 0,
            files: ['governance/plan.json', 'governance/contract.json', 'verify/run_work.py'],
          });
        }
        findingQueue.sort((a, b) => a.priority - b.priority || a.id.localeCompare(b.id));
        priorFeedback = { stage: 'critic', iteration, report: critic };
        continue;
      }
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
          min_reserve_permille: effectiveMinReserve,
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
  } catch (err) {
    emitFatalError(err);
    throw err;
  }
}
