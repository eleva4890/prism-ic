import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, resolve } from 'node:path';
import type { JsonSchema, JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';

export type Context = Readonly<WorkflowFunctionContext>;

export const MAX_READ_BYTES = 262_144;
export const REQUIRED_HEAD_JSON_FILES = ['prism.json', 'governance/contract.json', 'governance/plan.json'] as const;
export const REQUIRED_HEAD_TEXT_FILES = ['governance/dag.yaml', 'governance/budget.yaml'] as const;
export const OPTIONAL_HEAD_TEXT_FILES = ['governance/floorplan.yaml'] as const;

export function resolvePlanTimeouts(chipContext: Record<string, JsonValue>): { oracleSec: number; evidenceMs: number } {
  const gov = record(chipContext.governance) ? chipContext.governance : null;
  const plan = gov && record(gov['governance/plan.json']) ? gov['governance/plan.json'] : null;
  const tm = plan && record(plan.timeouts) ? plan.timeouts : null;
  const rawOracle = tm && typeof tm.oracle_sec === 'number' && Number.isSafeInteger(tm.oracle_sec) ? tm.oracle_sec : 120;
  const rawEvidence = tm && typeof tm.evidence_sec === 'number' && Number.isSafeInteger(tm.evidence_sec) ? tm.evidence_sec : 240;
  const oracleSec = Math.max(30, Math.min(3600, rawOracle));
  const evidenceSec = Math.max(oracleSec, Math.max(60, Math.min(7200, rawEvidence)));
  return { oracleSec, evidenceMs: evidenceSec * 1000 };
}

export function validateOptionalIntentPath(raw: unknown): string | null {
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

export function readBoundedUtf8(filePath: string): string | null {
  try {
    const buf = readFileSync(filePath);
    if (buf.byteLength > MAX_READ_BYTES) return null;
    return buf.toString('utf8');
  } catch {
    return null;
  }
}

export async function resolveHeadCommitSha(ctx: Context): Promise<string | null> {
  try {
    const res = await ctx.shell('git rev-parse HEAD', { timeoutMs: 15_000 });
    if (res.exitCode !== 0) return null;
    const sha = res.stdout.trim();
    return /^[a-f0-9]{40}$/.test(sha) ? sha : null;
  } catch {
    return null;
  }
}

export async function checkCleanWorktree(ctx: Context): Promise<string[]> {
  const res = await ctx.shell('git status --porcelain', { timeoutMs: 30_000 });
  if (res.exitCode !== 0) {
    throw new Error(`git status --porcelain failed (exit ${res.exitCode})`);
  }
  const trimmed = res.stdout.trim();
  if (!trimmed) return [];
  return trimmed.split('\n').map(line => line.trimEnd()).filter(Boolean);
}

export async function readHeadFile(ctx: Context, rel: string, required: boolean): Promise<string | null> {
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

export async function readCommittedChipContext(ctx: Context, intentPath: string | null): Promise<Record<string, JsonValue>> {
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

export async function archiveJson(ctx: Context, payload: JsonValue) {
  return typeof ctx.evidence === 'function' ? ctx.evidence(canonical(payload)) : undefined;
}

export async function runInterviewCheck(ctx: Context, intentPath: string | null): Promise<Record<string, JsonValue>> {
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

export async function runCompileGraph(ctx: Context): Promise<Record<string, JsonValue>> {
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

export async function fetchPrismSchema(ctx: Context, schemaName: string): Promise<JsonSchema> {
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

export async function runDeterministicEvidence(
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

export async function runPreHg1Diff(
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

export type FindingItem = {
  id: string;
  summary: string;
  priority: number;
  files: string[];
};

export function validateScopedPreHg1Path(rel: string): void {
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

export async function applyScopedPreHg1Patch(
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

export async function runRalplanCheck(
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
