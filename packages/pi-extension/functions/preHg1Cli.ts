import { createHash, randomUUID } from 'node:crypto';
import { existsSync, linkSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import type { JsonSchema, JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';

export type Context = Readonly<WorkflowFunctionContext>;

export const MAX_READ_BYTES = 262_144;
export const REQUIRED_HEAD_JSON_FILES = ['prism.json', 'governance/contract.json', 'governance/plan.json'] as const;
export const OPTIONAL_HEAD_JSON_FILES = ['governance/toolchain.json'] as const;
export const REQUIRED_HEAD_TEXT_FILES = ['governance/dag.yaml', 'governance/budget.yaml'] as const;
export const OPTIONAL_HEAD_TEXT_FILES = ['governance/floorplan.yaml'] as const;

export function validateSafeExternalPath(raw: unknown, label: string): string | null {
  if (raw === undefined || raw === null || raw === '') return null;
  if (typeof raw !== 'string' || !raw.trim() || raw.length > 512 || /[\x00-\x1f\x7f]/.test(raw)) {
    throw new Error(`${label} must be a clean path without control characters`);
  }
  if (raw.split(/[\\/]+/).includes('..')) {
    throw new Error(`${label} must not contain parent-directory traversal (..)`);
  }
  const path = resolve(raw.trim());
  const rel = relative(process.cwd(), path);
  if (!isAbsolute(rel) && rel !== '..' && !rel.startsWith('..' + sep)) throw new Error(label + ' must be outside the chip repository');
  for (let p = path; p !== dirname(p); p = dirname(p)) {
    if (lstatSync(p, { throwIfNoEntry: false })?.isSymbolicLink()) throw new Error(label + ' cannot traverse symlinks');
  }
  return path;
}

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

const BINARY_VERIFY_EXTS = /\.(gds2?|oas|oasis|png|jpe?g|webp|pdf|zip|tar|gz|bin|db|so|dylib|o|a|raw|vcd|fst)$/i;

const VERIFY_SCRIPT_EXT_RE = /\.(py|sh|sp|spice|cir|sv|v|va|tcl)$/i;
const DEFAULT_PRIORITY_VERIFY = new Set([
  'verify/run_work.py',
  'verify/run_l1.py',
  'verify/run_feasibility.py',
]);

function verifySourcePriority(rel: string, prioritySet: Set<string>): number {
  if (prioritySet.has(rel) || DEFAULT_PRIORITY_VERIFY.has(rel)) return 1;
  if (VERIFY_SCRIPT_EXT_RE.test(rel)) return 2;
  return 3;
}

export function collectPlanPriorityVerifyPaths(chipContext: JsonValue): string[] {
  const priorityPaths: string[] = [];
  const gov = record(chipContext) && record(chipContext.governance) ? chipContext.governance : null;
  const planObj = gov && record(gov['governance/plan.json']) ? gov['governance/plan.json'] : null;
  if (!planObj) return priorityPaths;
  if (record(planObj.atomic_gates)) {
    for (const g of Object.values(planObj.atomic_gates)) {
      if (record(g) && typeof g.oracle_cmd === 'string') priorityPaths.push(g.oracle_cmd);
    }
  }
  if (record(planObj.integration_gate) && typeof planObj.integration_gate.oracle_cmd === 'string') {
    priorityPaths.push(planObj.integration_gate.oracle_cmd);
  }
  if (record(planObj.design_contract)) {
    const dc = planObj.design_contract;
    if (typeof dc.qualification_cmd === 'string') priorityPaths.push(dc.qualification_cmd);
    if (record(dc.requirements)) {
      for (const req of Object.values(dc.requirements)) {
        if (record(req) && typeof req.independent_cmd === 'string') priorityPaths.push(req.independent_cmd);
      }
    }
  }
  return priorityPaths;
}

export async function readCommittedVerifySources(
  ctx: Context,
  priorityPaths: readonly string[] = [],
): Promise<{
  sources: Record<string, JsonValue>;
  truncated_files: string[];
  unreadable_files: string[];
  truncated_priority_files: string[];
}> {
  // K-47 / RC3-02 / F3-04 / PR 1: Read committed verify/ scripts in priority order
  // (explicit obligation/oracle commands first, then executable scripts, then auxiliary files)
  // within the 768 KiB total JSON budget so large alphabetically-earlier files never evict mandatory verifiers.
  const ls = await ctx.shell('git ls-tree -r --name-only HEAD verify', { timeoutMs: 15_000 });
  if (ls.exitCode !== 0) {
    return { sources: {}, truncated_files: [], unreadable_files: ['verify/'], truncated_priority_files: [] };
  }
  const prioritySet = new Set(priorityPaths.filter(p => typeof p === 'string' && p.startsWith('verify/')));
  const paths = ls.stdout
    .split('\n')
    .map(s => s.trim())
    .filter(p => p && !p.startsWith('verify/fixtures/'));
  paths.sort((a, b) => {
    const pa = verifySourcePriority(a, prioritySet);
    const pb = verifySourcePriority(b, prioritySet);
    if (pa !== pb) return pa - pb;
    return a < b ? -1 : a > b ? 1 : 0;
  });
  const sources: Record<string, JsonValue> = {};
  const truncated_files: string[] = [];
  const truncated_priority_files: string[] = [];
  const unreadable_files: string[] = [];
  let totalJsonBytes = 2;
  const MAX_FILE_JSON = 524_288;
  const MAX_TOTAL_JSON = 786_432;
  for (const rel of paths) {
    const isPriority = verifySourcePriority(rel, prioritySet) === 1;
    if (BINARY_VERIFY_EXTS.test(rel)) {
      const h = await ctx.shell('git rev-parse "HEAD:$PRISM_HEAD_FILE"', { timeoutMs: 10_000, env: { PRISM_HEAD_FILE: rel } });
      if (h.exitCode !== 0) {
        unreadable_files.push(rel);
        continue;
      }
      const meta: JsonValue = { kind: 'binary', git_blob_oid: h.stdout.trim() };
      const jSz = Buffer.byteLength(JSON.stringify(rel) + ':' + JSON.stringify(meta) + ',', 'utf8');
      if (totalJsonBytes + jSz > MAX_TOTAL_JSON) {
        truncated_files.push(rel);
        if (isPriority) truncated_priority_files.push(rel);
        continue;
      }
      sources[rel] = meta;
      totalJsonBytes += jSz;
      continue;
    }
    const res = await ctx.shell('git show "HEAD:$PRISM_HEAD_FILE"', { timeoutMs: 30_000, env: { PRISM_HEAD_FILE: rel } });
    if (res.exitCode !== 0) {
      unreadable_files.push(rel);
      continue;
    }
    const sz = Buffer.byteLength(res.stdout, 'utf8');
    if (res.stdout.includes('\0')) {
      const meta: JsonValue = { kind: 'binary', bytes: sz, sha256: createHash('sha256').update(res.stdout, 'utf8').digest('hex') };
      const jSz = Buffer.byteLength(JSON.stringify(rel) + ':' + JSON.stringify(meta) + ',', 'utf8');
      if (totalJsonBytes + jSz > MAX_TOTAL_JSON) {
        truncated_files.push(rel);
        if (isPriority) truncated_priority_files.push(rel);
        continue;
      }
      sources[rel] = meta;
      totalJsonBytes += jSz;
      continue;
    }
    const jSz = Buffer.byteLength(JSON.stringify(rel) + ':' + JSON.stringify(res.stdout) + ',', 'utf8');
    if (sz > MAX_FILE_JSON || jSz > MAX_FILE_JSON || totalJsonBytes + jSz > MAX_TOTAL_JSON) {
      truncated_files.push(rel);
      if (isPriority) truncated_priority_files.push(rel);
      continue;
    }
    sources[rel] = res.stdout;
    totalJsonBytes += jSz;
  }
  return { sources, truncated_files, unreadable_files, truncated_priority_files };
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
  for (const rel of OPTIONAL_HEAD_JSON_FILES) {
    const raw = await readHeadFile(ctx, rel, false);
    if (raw !== null) {
      const parsed: unknown = JSON.parse(raw);
      if (record(parsed)) gov[rel] = parsed;
    }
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
  opts?: { checkMode?: 'full' | 'fast'; cacheDir?: string | null; noCache?: boolean; intentPath?: string | null },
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
  if (opts?.intentPath) {
    env.PRISM_INTENT_PATH = opts.intentPath;
    cmd += ' --intent "$PRISM_INTENT_PATH"';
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
  if (!baseRev || !headRev) {
    throw new Error('pre-hg1-diff requires both base and head revisions');
  }
  if (baseRev === headRev) return null;
  const dir = mkdtempSync(join(tmpdir(), 'prism-condition-'));
  try {
    const file = join(dir, 'conditions.json');
    const env = { ...cliEnvironment(), PRISM_DIFF_BASE: baseRev, PRISM_DIFF_HEAD: headRev, PRISM_DIFF_FULL: file };
    const res = await ctx.shell(
      '"$PRISM_CLI" pre-hg1-diff --root . --base "$PRISM_DIFF_BASE" --head "$PRISM_DIFF_HEAD" --full-out "$PRISM_DIFF_FULL" --json',
      { timeoutMs: 60_000, env },
    );
    if (res.exitCode !== 0) throw new Error('pre-hg1-diff failed: ' + (res.stderr || '').slice(0, 200));
    const preview = JSON.parse(res.stdout);
    const full = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(readFileSync(file)));
    if (!record(preview) || !record(full) || full.schema !== 'prism.pre-hg1-diff/v1' ||
        preview.schema !== full.schema || preview.base_revision !== full.base_revision || preview.head_revision !== full.head_revision ||
        full.head_revision !== headRev || (/^[a-f0-9]{40}$/.test(baseRev) && full.base_revision !== baseRev) ||
        !Array.isArray(full.relaxations) || full.relaxation_detected !== (full.relaxations.length > 0) ||
        preview.relaxation_detected !== full.relaxation_detected ||
        !full.relaxations.every(item => record(item) && ['file','target','before','after'].every(k => typeof item[k] === 'string'))) {
      throw new Error('Invalid or mismatched full condition change report');
    }
    for (const [list, count] of Object.entries({ relaxations: 'relaxation_count', tightenings: 'tightening_count',
      needs_review: 'needs_review_count', other_changes: 'other_change_count', unclassified_changes: 'unclassified_change_count' })) {
      const items = full[list];
      if (!Array.isArray(items) || items.length !== full[count] || items.length !== preview[count] ||
          !record(full.truncated_counts) || full.truncated_counts[list] !== 0) throw new Error('Incomplete condition list: ' + list);
    }
    return full;
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

export type ApprovedRelaxation = {
  file: string;
  target: string;
  before?: string;
  after?: string;
  reason?: string;
};

export function filterUnapprovedRelaxations(
  relaxations: readonly Record<string, JsonValue>[],
  approved: readonly ApprovedRelaxation[],
  allowAll: boolean,
): { unapproved: Record<string, JsonValue>[]; matched: Record<string, JsonValue>[] } {
  if (allowAll) {
    return { unapproved: [], matched: [...relaxations] };
  }
  const unapproved: Record<string, JsonValue>[] = [];
  const matched: Record<string, JsonValue>[] = [];
  for (const r of relaxations) {
    const rFile = String(r.file ?? '');
    const rTarget = String(r.target ?? '');
    const rBefore = String(r.before ?? '');
    const rAfter = String(r.after ?? '');
    const ok = approved.some(a =>
      a.file === rFile &&
      a.target === rTarget &&
      (a.before === undefined || a.before === rBefore) &&
      (a.after === undefined || a.after === rAfter),
    );
    if (ok) matched.push(r);
    else unapproved.push(r);
  }
  return { unapproved, matched };
}

export async function quarantineAndResetCommit(
  ctx: Context,
  prevHead: string,
  badHead: string,
): Promise<{ revertedTo: string; quarantinedRef: string }> {
  const shortBad = badHead.slice(0, 12);
  const quarantinedRef = `refs/prism-rejected-relaxation/${shortBad}`;
  const saved = await ctx.shell('git update-ref "$PRISM_QUAR_REF" "$PRISM_BAD_HEAD"', {
    timeoutMs: 30_000,
    env: { PRISM_QUAR_REF: quarantinedRef, PRISM_BAD_HEAD: badHead },
  });
  if (saved.exitCode !== 0) throw new Error('Failed to quarantine rejected commit. HEAD was not reset.');
  const checked = await ctx.shell('git rev-parse --verify "$PRISM_QUAR_REF"', {
    timeoutMs: 15_000, env: { PRISM_QUAR_REF: quarantinedRef },
  });
  if (checked.exitCode !== 0 || checked.stdout.trim() !== badHead || await resolveHeadCommitSha(ctx) !== badHead) {
    throw new Error('Quarantine or current HEAD mismatch. HEAD was not reset.');
  }
  if ((await checkCleanWorktree(ctx)).length) {
    throw new Error(`Local edits detected. HEAD was not reset. Rejected commit saved at ${quarantinedRef}`);
  }
  const resetRes = await ctx.shell('git reset --keep "$PRISM_PREV_HEAD"', {
    timeoutMs: 30_000,
    env: { PRISM_PREV_HEAD: prevHead },
  });
  if (resetRes.exitCode !== 0) {
    throw new Error(`Failed to reset HEAD to ${prevHead.slice(0, 12)} after relaxation guard (exit ${resetRes.exitCode})`);
  }
  return { revertedTo: prevHead, quarantinedRef };
}

export function resolveOwnerBaseStateFile(cacheDir: string | null): string {
  const repoAbs = resolve('.');
  const repoHash = createHash('sha256').update(repoAbs).digest('hex').slice(0, 16);
  if (cacheDir) {
    return resolve(cacheDir, `pre-hg1-owner-base-${repoHash}.json`);
  }
  const prog = process.env.PRISM_PROGRESS_FILE;
  if (prog && isAbsolute(prog)) {
    return resolve(dirname(prog), `pre-hg1-owner-base-${repoHash}.json`);
  }
  return resolve('/tmp', `prism-pre-hg1-owner-base-${repoHash}.json`);
}

export async function requireAncestor(ctx: Context, sha: string, head: string) {
  if (!/^[a-f0-9]{40}$/.test(sha)) throw new Error('Invalid owner baseline commit');
  const anc = await ctx.shell('git merge-base --is-ancestor "$PRISM_BASE_SHA" "$PRISM_HEAD_SHA"', {
    timeoutMs: 15_000, env: { PRISM_BASE_SHA: sha, PRISM_HEAD_SHA: head },
  });
  if (anc.exitCode !== 0) throw new Error('Unverified baseline ancestry');
}

export async function readPersistedOwnerBase(
  ctx: Context,
  stateFile: string,
  currentHead: string,
): Promise<string | null> {
  let info;
  try {
    info = lstatSync(stateFile);
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === 'ENOENT') return null;
    throw new Error('Owner baseline unreadable. Check access and restore the original record.', { cause: err });
  }
  try {
    if (!info.isFile()) throw new Error('Not a regular file');
    const parsed: unknown = JSON.parse(readFileSync(stateFile, 'utf8'));
    if (!record(parsed) || parsed.schema !== 'prism.pre-hg1-owner-base/v1' || parsed.repo_root !== resolve('.') ||
        typeof parsed.base_sha !== 'string' || !/^[a-f0-9]{40}$/.test(parsed.base_sha)) throw new Error('Invalid record');
    const sha = parsed.base_sha;
    if (sha !== currentHead) await requireAncestor(ctx, sha, currentHead);
    return sha;
  } catch (err) {
    throw new Error('Owner baseline invalid. Restore the verified record and its Git ancestry before resuming.', { cause: err });
  }
}

export function writePersistedOwnerBase(stateFile: string, baseSha: string, initial = false): void {
  if (!/^[a-f0-9]{40}$/.test(baseSha)) throw new Error('Invalid baseline HEAD');
  mkdirSync(dirname(stateFile), { recursive: true });
  const temp = stateFile + '.' + randomUUID();
  try {
    writeFileSync(temp, canonical({ schema: 'prism.pre-hg1-owner-base/v1', repo_root: resolve('.'), base_sha: baseSha }),
      { flag: 'wx', mode: 0o600, flush: true });
    // Publish the complete first record without replacing another initial writer.
    if (initial) linkSync(temp, stateFile);
    else renameSync(temp, stateFile);
  } finally {
    rmSync(temp, { force: true });
  }
}

export type FindingItem = {
  id: string;
  summary: string;
  priority: number;
  order?: number;
  line_hint?: string;
  files: string[];
};

export async function readRepairFiles(ctx: Context, files: string[]) {
  const relevantFiles: Record<string, string> = {};
  for (const rel of files) {
    try {
      validateScopedPreHg1Path(rel);
      const content = await readHeadFile(ctx, rel, false);
      if (content !== null) relevantFiles[rel] = content;
    } catch {
      // Ignore non-scoped path hints
    }
  }
  return relevantFiles;
}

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
  edits?: unknown,
): Promise<{ applied: string[]; editsApplied: number; committed: boolean; newHead: string | null }> {
  const arr = Array.isArray(files) ? files : [];
  const editArr = Array.isArray(edits) ? edits : [];
  const appliedSet = new Set<string>();
  let editsApplied = 0;
  const rootAbs = resolve('.');
  if ((arr.length || editArr.length) && (await checkCleanWorktree(ctx)).length) {
    throw new Error('Local edits detected before pre-HG1 repair. Preserve them and restart from a clean tree.');
  }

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
    appliedSet.add(item.path);
  }

  for (const item of editArr) {
    if (
      !record(item) ||
      typeof item.path !== 'string' ||
      typeof item.target !== 'string' ||
      typeof item.replacement !== 'string' ||
      !item.target
    ) {
      throw new Error('Malformed edit hunk in pre_hg1_repo_patch');
    }
    validateScopedPreHg1Path(item.path);
    const abs = resolve(rootAbs, item.path);
    if (!abs.startsWith(rootAbs)) {
      throw new Error(`Resolved edit path escaped chip root: ${item.path}`);
    }
    if (!existsSync(abs)) {
      throw new Error(`Partial edit target file does not exist: ${item.path}`);
    }
    const existing = readFileSync(abs, 'utf8');
    const firstIdx = existing.indexOf(item.target);
    if (firstIdx < 0) {
      throw new Error(`Partial edit target text not found in ${item.path}`);
    }
    if (existing.indexOf(item.target, firstIdx + 1) >= 0) {
      throw new Error(`Partial edit target text is ambiguous (multiple matches) in ${item.path}`);
    }
    const updated = existing.slice(0, firstIdx) + item.replacement + existing.slice(firstIdx + item.target.length);
    writeFileSync(abs, updated, 'utf8');
    appliedSet.add(item.path);
    editsApplied += 1;
  }

  const applied = [...appliedSet].sort();
  if (applied.length === 0) {
    return { applied, editsApplied, committed: false, newHead: await resolveHeadCommitSha(ctx) };
  }
  // All paths passed validateScopedPreHg1Path (ASCII path components, no shell metacharacters).
  const paths = applied.join(' ');
  const addRes = await ctx.shell(`git add -- ${paths}`, { timeoutMs: 30_000 });
  if (addRes.exitCode !== 0) {
    throw new Error(`git add failed after pre_hg1_repair patch (exit ${addRes.exitCode})`);
  }
  const msgClean = (commitMessage || 'fix(pre-hg1): scoped repair step').replace(/[\r\n\x00]+/g, ' ').trim().slice(0, 160);
  const cmRes = await ctx.shell(`git commit -m "$PRISM_STEP_MSG" --only -- ${paths}`, {
    timeoutMs: 30_000,
    env: { PRISM_STEP_MSG: msgClean },
  });
  if (cmRes.exitCode !== 0) {
    // Allow no-op diff without failing if identical content was written
    const dirty = await checkCleanWorktree(ctx);
    if (dirty.length > 0) {
      throw new Error(`git commit failed after pre_hg1_repair patch (exit ${cmRes.exitCode})`);
    }
    return { applied, editsApplied, committed: false, newHead: await resolveHeadCommitSha(ctx) };
  }
  return { applied, editsApplied, committed: true, newHead: await resolveHeadCommitSha(ctx) };
}

export function loadApprovedRelaxations(rawList: JsonValue | undefined, filePath: string | null): ApprovedRelaxation[] {
  const fromArg = Array.isArray(rawList) ? rawList : [];
  let fromFile: JsonValue[] = [];
  if (filePath !== null) {
    const bytes = readFileSync(filePath);
    if (bytes.length > 16 * 1024 * 1024) throw new Error('Oversized approved_relaxations_path');
    const raw = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) throw new Error(`approved_relaxations_path must contain a JSON array: ${filePath}`);
    fromFile = parsed as JsonValue[];
  }
  return [...fromArg, ...fromFile].map(r => {
    if (!record(r) || typeof r.file !== 'string' || !r.file || typeof r.target !== 'string' || !r.target ||
        (r.before !== undefined && typeof r.before !== 'string') || (r.after !== undefined && typeof r.after !== 'string')) {
      throw new Error('Invalid individual relaxation permission');
    }
    return { file: r.file, target: r.target, ...(typeof r.before === 'string' ? { before: r.before } : {}),
      ...(typeof r.after === 'string' ? { after: r.after } : {}), ...(typeof r.reason === 'string' ? { reason: r.reason.slice(0, 240) } : {}) };
  });
}

export async function runRalplanCheck(
  ctx: Context,
  intentPath: string | null,
  ralplanDoc: Record<string, JsonValue>,
  minReservePermille: number | null,
  priorGuards: Record<string, JsonValue> | null = null,
  epochHandoffPath: string | null = null,
): Promise<Record<string, JsonValue>> {
  const tmpDir = mkdtempSync(join(tmpdir(), 'prism-ralplan-'));
  const payloadFile = join(tmpDir, 'ralplan.json');
  try {
    writeFileSync(payloadFile, canonical(ralplanDoc), { encoding: 'utf8', mode: 0o600 });
    const env: Record<string, string> = {
      ...cliEnvironment(),
      ...(intentPath !== null ? { PRISM_INTENT_PATH: intentPath } : {}),
      PRISM_RALPLAN_FILE: payloadFile,
    };
    let cmd =
      intentPath !== null
        ? '"$PRISM_CLI" ralplan-check --root . --intent "$PRISM_INTENT_PATH" --ralplan - --json < "$PRISM_RALPLAN_FILE"'
        : '"$PRISM_CLI" ralplan-check --root . --skip-interview --ralplan - --json < "$PRISM_RALPLAN_FILE"';
    if (priorGuards) {
      // Bind the gate to exactly what the Critic saw, even if the input file changes.
      env.PRISM_PRIOR_GUARDS = join(tmpDir, 'prior-guards.json');
      writeFileSync(env.PRISM_PRIOR_GUARDS, canonical(priorGuards), { flag: 'wx', mode: 0o600 });
      cmd += ' --prior-guards "$PRISM_PRIOR_GUARDS"';
    }
    if (epochHandoffPath) {
      env.PRISM_EPOCH_HANDOFF = epochHandoffPath;
      cmd += ' --epoch-handoff "$PRISM_EPOCH_HANDOFF"';
    }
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
  } finally {
    rmSync(tmpDir, { recursive: true, force: true });
  }
}
