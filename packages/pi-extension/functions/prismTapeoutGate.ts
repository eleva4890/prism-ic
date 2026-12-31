import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { closeSync, constants, existsSync, fstatSync, lstatSync, openSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir, userInfo } from 'node:os';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import type { JsonValue, WorkflowFunction } from 'pi-extensible-workflows/types';
import { auditGate, canonical, distill, record, schema } from './analysis.ts';
import { cliEnvironment } from './cli.ts';
import { work } from './worker.ts';
import { reviewWorkflow } from './review.ts';

let readActiveHostTools: (() => string[]) | null = null;
export function setActiveToolsReader(fn: (() => string[]) | null): void {
  readActiveHostTools = fn;
}

const VALID_HG2_VERDICTS = new Set(['PASS_TO_HUMAN', 'ESCALATE_WITH_WAIVERS', 'BLOCK']);
const VALID_HG2_RECS = new Set(['APPROVE_TAPEOUT', 'APPROVE_WITH_WAIVER', 'ITERATE', 'SCRAP_AND_REBUILD', 'ECO_ROLLBACK_TO_HG1']);
const VALID_HG2_SEV = new Set(['P0', 'P1', 'P2', 'P3']);
const VALID_HG2_BASES = new Set(['counterexample', 'insufficient_evidence']);
const VALID_WAIVER_ASSESSMENTS = new Set(['ACCEPTABLE', 'ACCEPTABLE_WITH_CAUTION', 'REJECT_RECOMMENDED']);
const INTEGRITY_KEYS = ['hg1_oracle_intact', 'test_conditions_valid', 'physical_sanity_ok', 'no_margin_cliff'] as const;
const REPAIRABLE_HG2_ERROR_CODES = new Set([
  'enum_mismatch',
  'const_mismatch',
  'any_of_mismatch',
  'type_error',
  'min_length',
  'max_length',
  'pattern_mismatch',
  'missing_required',
  'unexpected_property',
  'duplicate_item',
  'max_items',
  'min_items',
  'invalid_hg2_audit',
]);
const HG2_KNOWN_SCHEMA_PATH_RE = /^\$(?:\.(?:schema|candidate_id|reviewer_model|verdict|recommendation|rationale)|\.integrity_checks(?:\.(?:hg1_oracle_intact|test_conditions_valid|physical_sanity_ok|no_margin_cliff))?|\.integrity_finding_ids(?:\.(?:hg1_oracle_intact|test_conditions_valid|physical_sanity_ok|no_margin_cliff)(?:\[\d+\])?)?|\.findings(?:\[\d+\](?:\.(?:id|severity|basis|node|category|evidence_ref|summary|waiver_id))?)?|\.waivers(?:\[\d+\](?:\.(?:id|source|rule|impact|reviewer_assessment))?)?)?$/;
const CANDIDATE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;
const INTERNAL_WORKFLOW_TOOLS = new Set([
  'workflow', 'workflow_respond', 'workflow_stop', 'workflow_status', 'workflow_resume', 'workflow_retry', 'workflow_catalog',
]);
const PLACEHOLDER_RE = /^(?:placeholder|tbd|todo|n\/?a|none|unused|fill[ _-]*in|dummy|\.+|-+)$/i;

function codePointLength(value: string): number {
  return Array.from(value).length;
}

function isValidNonPlaceholderStr(value: unknown, maxLen: number): value is string {
  if (typeof value !== 'string' || /[\uD800-\uDFFF]/u.test(value) || codePointLength(value) > maxLen) return false;
  const trimmed = value.trim();
  return trimmed.length > 0 && !PLACEHOLDER_RE.test(trimmed);
}

function projectTrustedHg2Path(rawPath: string): string {
  if (HG2_KNOWN_SCHEMA_PATH_RE.test(rawPath)) return rawPath;
  const cuts: number[] = [];
  for (let i = 0; i < rawPath.length; i++) {
    if (rawPath[i] === '.' || rawPath[i] === '[') cuts.push(i);
  }
  for (let idx = cuts.length - 1; idx >= 0; idx--) {
    const prefix = rawPath.slice(0, cuts[idx]);
    if (HG2_KNOWN_SCHEMA_PATH_RE.test(prefix)) return prefix;
  }
  return '$';
}

function isHg2AuditCoreLockable(
  audit: unknown,
  layer0Ok: boolean,
  expectedCandidateId?: string,
  expectedReviewer?: string,
): [boolean, string] {
  if (!record(audit)) return [false, 'audit response is not a JSON object'];
  if (audit.schema !== 'prism.hg2-reviewer-audit/v1') return [false, 'missing or unsupported schema'];
  if (
    typeof audit.candidate_id !== 'string' ||
    !CANDIDATE_ID_RE.test(audit.candidate_id) ||
    (expectedCandidateId !== undefined && audit.candidate_id !== expectedCandidateId)
  ) {
    return [false, 'missing, invalid, or mismatched candidate_id'];
  }
  if (
    !isValidNonPlaceholderStr(audit.reviewer_model, 120) ||
    (expectedReviewer !== undefined && audit.reviewer_model !== expectedReviewer)
  ) {
    return [false, 'missing, invalid, or mismatched reviewer_model'];
  }
  if (typeof audit.verdict !== 'string' || !VALID_HG2_VERDICTS.has(audit.verdict)) {
    return [false, 'missing or invalid verdict'];
  }
  if (typeof audit.recommendation !== 'string' || !VALID_HG2_RECS.has(audit.recommendation)) {
    return [false, 'missing or invalid recommendation'];
  }
  if (!isValidNonPlaceholderStr(audit.rationale, 300)) {
    return [false, 'missing, overlong, or placeholder rationale'];
  }
  const ic = audit.integrity_checks;
  if (!record(ic)) return [false, 'missing or invalid integrity_checks booleans'];
  const icKeys = Object.keys(ic);
  if (icKeys.length !== INTEGRITY_KEYS.length || INTEGRITY_KEYS.some(k => typeof ic[k] !== 'boolean')) {
    return [false, 'missing or invalid integrity_checks booleans'];
  }
  if (!Array.isArray(audit.waivers) || audit.waivers.length > 16) {
    return [false, 'missing or invalid waivers array'];
  }
  const seenWids = new Set<string>();
  for (let i = 0; i < audit.waivers.length; i++) {
    const w = audit.waivers[i];
    if (!record(w)) return [false, `waivers[${i}] is not a JSON object`];
    if (typeof w.id !== 'string' || !CANDIDATE_ID_RE.test(w.id) || seenWids.has(w.id)) {
      return [false, `waivers[${i}].id is missing, invalid, or duplicate`];
    }
    seenWids.add(w.id);
    if (!isValidNonPlaceholderStr(w.source, 64)) return [false, `waivers[${i}].source is missing or placeholder`];
    if (!isValidNonPlaceholderStr(w.rule, 240)) return [false, `waivers[${i}].rule is missing or placeholder`];
    if (!isValidNonPlaceholderStr(w.impact, 240)) return [false, `waivers[${i}].impact is missing or placeholder`];
    if (typeof w.reviewer_assessment !== 'string' || !VALID_WAIVER_ASSESSMENTS.has(w.reviewer_assessment)) {
      return [false, `waivers[${i}].reviewer_assessment is missing or invalid`];
    }
  }
  if (!Array.isArray(audit.findings) || audit.findings.length > 32) {
    return [false, 'missing or invalid findings array'];
  }
  const seenFids = new Set<string>();
  for (let i = 0; i < audit.findings.length; i++) {
    const f = audit.findings[i];
    if (!record(f)) return [false, `findings[${i}] is not a JSON object`];
    if (typeof f.id !== 'string' || !CANDIDATE_ID_RE.test(f.id) || seenFids.has(f.id)) {
      return [false, `findings[${i}].id is missing, invalid, or duplicate`];
    }
    seenFids.add(f.id);
    if (typeof f.severity !== 'string' || !VALID_HG2_SEV.has(f.severity)) {
      return [false, `findings[${i}].severity is missing or invalid`];
    }
    if (typeof f.basis !== 'string' || !VALID_HG2_BASES.has(f.basis)) {
      return [false, `findings[${i}].basis is missing or invalid`];
    }
    if (!isValidNonPlaceholderStr(f.node, 64)) return [false, `findings[${i}].node is missing or placeholder`];
    if (!isValidNonPlaceholderStr(f.category, 64)) return [false, `findings[${i}].category is missing or placeholder`];
    if (!isValidNonPlaceholderStr(f.summary, 240)) return [false, `findings[${i}].summary is missing or placeholder`];
    if (!isValidNonPlaceholderStr(f.evidence_ref, 120)) {
      return [false, `findings[${i}].evidence_ref is missing, overlong, or placeholder`];
    }
  }
  if (layer0Ok && audit.verdict === 'BLOCK' && audit.findings.length === 0) {
    return [false, 'verdict=BLOCK with zero findings on passing Layer-0 is an empty audit failure'];
  }
  return [true, ''];
}

function normalizeHg2ValidationErrors(errors: { path: string; code: string; message: string }[]): { path: string; code: string; message: string }[] {
  return errors.map(err => {
    const rawPath = String(err.path ?? '$');
    const code = String(err.code ?? 'invalid_hg2_audit');
    if (code === 'unexpected_property') {
      return { path: projectTrustedHg2Path(rawPath), code, message: 'unexpected property not allowed by schema' };
    }
    const safePath = HG2_KNOWN_SCHEMA_PATH_RE.test(rawPath) ? rawPath : projectTrustedHg2Path(rawPath);
    const message = String(err.message ?? '').replace(/[\r\n]+/g, ' ').trim();
    return { path: safePath, code, message };
  });
}

function formatHg2ValidationErrors(errors: { path: string; code: string; message: string }[]): string[] {
  return normalizeHg2ValidationErrors(errors).map(e => `${e.path} [${e.code}]: ${e.message}`);
}

function buildHg2RepairBanner(attemptNum: number, maxRepairs: number, errors: { path: string; code: string; message: string }[]): string {
  const norm = normalizeHg2ValidationErrors(errors);
  return [
    `SCHEMA REPAIR REQUIRED (attempt ${attemptNum}/${maxRepairs}):`,
    'Fix ONLY the schema/reference errors below. NEVER change verdict, recommendation, rationale, integrity_checks booleans, waivers, valid evidence_ref, valid integrity_finding_ids, or finding id/severity/basis/node/category/summary.',
    'For unwaived findings set waiver_id to null (never "X" or "KEEP"). Every false integrity check needs >= 1 valid finding ID in integrity_finding_ids.',
    ...norm.slice(0, 8).map(e => `- ${e.path} [${e.code}]`),
  ].join('\n');
}

function isSameOrInside(target: string, base: string): boolean {
  const normBase = base.endsWith('/') ? base.slice(0, -1) : base;
  return target === normBase || target.startsWith(`${normBase}/`);
}

function assertExternalReviewRequestPath(reqPath: string): void {
  const rawParts = reqPath.split('/');
  if (rawParts.includes('..')) {
    throw new Error(`Unsafe Work review request: path traversal forbidden (${reqPath})`);
  }
  const realCwd = realpathSync(process.cwd());
  const roots = new Set<string>([realCwd]);
  // Check whether cwd sits inside a Git repository or linked worktree and forbid any checkout / common .git dir.
  let probe = realCwd;
  let hasGitMarker = false;
  while (true) {
    if (existsSync(join(probe, '.git'))) {
      hasGitMarker = true;
      break;
    }
    const parent = dirname(probe);
    if (parent === probe) break;
    probe = parent;
  }
  if (hasGitMarker) {
    // R2-P2-04: Scrub all inherited GIT_* variables and enforce --separate-git-dir boundary parity with git_snapshot.py.
    const cleanGitEnv: Record<string, string | undefined> = {};
    for (const [k, v] of Object.entries(process.env)) {
      if (!k.startsWith('GIT_')) cleanGitEnv[k] = v;
    }
    cleanGitEnv.GIT_GRAFT_FILE = '/dev/null';
    const gitPrefix = ['--no-replace-objects', '-c', 'core.fsmonitor=false', '-C', realCwd];
    const commonRaw = execFileSync('git', [...gitPrefix, 'rev-parse', '--path-format=absolute', '--git-common-dir'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
      env: cleanGitEnv,
      timeout: 5000,
    }).trim();
    const absGitRaw = execFileSync('git', [...gitPrefix, 'rev-parse', '--absolute-git-dir'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
      env: cleanGitEnv,
      timeout: 5000,
    }).trim();
    const commonDir = realpathSync(commonRaw);
    const absGitDir = realpathSync(absGitRaw);
    roots.add(commonDir);
    roots.add(absGitDir);
    const wtBuf = execFileSync('git', [...gitPrefix, 'worktree', 'list', '--porcelain', '-z'], {
      stdio: ['ignore', 'pipe', 'pipe'],
      env: cleanGitEnv,
      timeout: 5000,
    });
    for (const entry of wtBuf.toString('utf8').split('\0\0')) {
      if (!entry) continue;
      const fields = entry.split('\0');
      const firstLine = fields[0];
      if (!firstLine.startsWith('worktree /')) {
        throw new Error('Unsafe Work review request: cannot establish worktree boundary');
      }
      const checkout = realpathSync(firstLine.slice('worktree '.length));
      if (checkout === commonDir && !fields.includes('bare') && absGitDir !== commonDir) {
        throw new Error('Unsafe Work review request: cannot establish external main worktree boundary');
      }
      roots.add(checkout);
    }
  }
  // Check no symlink component exists along reqPath parents.
  let cur = resolve(reqPath);
  while (true) {
    const st = lstatSync(cur);
    if (st.isSymbolicLink()) {
      throw new Error(`Unsafe Work review request: symlink forbidden in path (${cur})`);
    }
    const parent = dirname(cur);
    if (parent === cur) break;
    cur = parent;
  }
  for (const base of roots) {
    if (isSameOrInside(reqPath, base)) {
      throw new Error(`Unsafe Work review request: file must be outside all chip worktrees and shared Git directories (${reqPath})`);
    }
  }
}

class Hg2DecisionChanged extends Error {
  constructor(detail: string) {
    super(`DecisionChanged: HG2 audit ruling changed during structural repair (${detail})`);
    this.name = 'DecisionChanged';
  }
}

function assertHg2RepairInvariance(
  prior: Record<string, JsonValue>[],
  next: Record<string, JsonValue>,
  layer0Ok: boolean,
  expectedCandidateId: string,
  expectedReviewer: string,
): void {
  for (const prev of prior) {
    const [lockable, reason] = isHg2AuditCoreLockable(prev, layer0Ok, expectedCandidateId, expectedReviewer);
    if (!lockable) {
      throw new Error(`HG2 reviewer audit failure: unrepairable initial response (${reason})`);
    }
    if (next.schema !== prev.schema) {
      throw new Hg2DecisionChanged('schema changed');
    }
    if (next.candidate_id !== prev.candidate_id) {
      throw new Hg2DecisionChanged('candidate_id changed');
    }
    if (next.reviewer_model !== prev.reviewer_model) {
      throw new Hg2DecisionChanged('reviewer_model changed');
    }
    const pVerdict = prev.verdict as string;
    if (next.verdict !== pVerdict) {
      throw new Hg2DecisionChanged(`verdict ${pVerdict} -> ${String(next.verdict)}`);
    }
    if (next.recommendation !== prev.recommendation) {
      throw new Hg2DecisionChanged(`recommendation ${String(prev.recommendation)} -> ${String(next.recommendation)}`);
    }
    if (next.rationale !== prev.rationale) {
      throw new Hg2DecisionChanged('rationale changed');
    }
    const prevIc = prev.integrity_checks as Record<string, JsonValue>;
    if (!record(next.integrity_checks)) {
      throw new Hg2DecisionChanged('integrity_checks missing');
    }
    for (const k of INTEGRITY_KEYS) {
      if (next.integrity_checks[k] !== prevIc[k]) {
        throw new Hg2DecisionChanged(`integrity_checks.${k} ${String(prevIc[k])} -> ${String(next.integrity_checks[k])}`);
      }
    }
    const prevWaivers = prev.waivers as Record<string, JsonValue>[];
    if (!Array.isArray(next.waivers) || prevWaivers.length !== next.waivers.length) {
      throw new Hg2DecisionChanged('waivers count changed');
    }
    const prevWaiverIds = new Set<string>();
    for (let i = 0; i < prevWaivers.length; i++) {
      const pw = prevWaivers[i];
      const nw = next.waivers[i];
      if (!record(nw)) throw new Hg2DecisionChanged(`waivers[${i}] invalid`);
      prevWaiverIds.add(pw.id as string);
      for (const wk of ['id', 'source', 'rule', 'impact', 'reviewer_assessment']) {
        if (nw[wk] !== pw[wk]) {
          throw new Hg2DecisionChanged(`waivers[${i}].${wk} changed`);
        }
      }
    }
    const prevFindings = prev.findings as Record<string, JsonValue>[];
    if (!Array.isArray(next.findings) || prevFindings.length !== next.findings.length) {
      throw new Hg2DecisionChanged('findings count changed');
    }
    const prevKnownFids = new Set<string>();
    for (let i = 0; i < prevFindings.length; i++) {
      const pf = prevFindings[i];
      const nf = next.findings[i];
      if (!record(nf)) throw new Hg2DecisionChanged(`findings[${i}] invalid`);
      for (const key of ['id', 'severity', 'node', 'category', 'summary']) {
        if (nf[key] !== pf[key]) {
          throw new Hg2DecisionChanged(`findings[${i}].${key} changed`);
        }
      }
      if (typeof pf.basis === 'string' && VALID_HG2_BASES.has(pf.basis) && nf.basis !== pf.basis) {
        throw new Hg2DecisionChanged(`findings[${i}].basis ${pf.basis} -> ${String(nf.basis)}`);
      }
      if (isValidNonPlaceholderStr(pf.evidence_ref, 120)) {
        prevKnownFids.add(pf.id as string);
        if (nf.evidence_ref !== pf.evidence_ref) {
          throw new Hg2DecisionChanged(`findings[${i}].evidence_ref changed`);
        }
      }
      if (Object.hasOwn(pf, 'waiver_id')) {
        const pWid = pf.waiver_id;
        const pSev = pf.severity as string;
        const pWidWasValid = (typeof pWid === 'string' && prevWaiverIds.has(pWid)) ||
          (pWid === null && !(pSev === 'P1' && pVerdict !== 'BLOCK'));
        if (pWidWasValid && nf.waiver_id !== pWid) {
          throw new Hg2DecisionChanged(`findings[${i}].waiver_id ${String(pWid)} -> ${String(nf.waiver_id)}`);
        }
      }
    }
    if (record(prev.integrity_finding_ids)) {
      const nextLinks = record(next.integrity_finding_ids) ? next.integrity_finding_ids : null;
      for (const ikey of INTEGRITY_KEYS) {
        if (!Object.hasOwn(prev.integrity_finding_ids, ikey)) continue;
        const pIds = prev.integrity_finding_ids[ikey];
        if (!Array.isArray(pIds) || pIds.length > 32) continue;
        if (pIds.some(x => typeof x !== 'string' || !prevKnownFids.has(x))) continue;
        if (new Set(pIds).size !== pIds.length) continue;
        if (prevIc[ikey] === false && pIds.length === 0) continue;
        if (nextLinks && Object.hasOwn(nextLinks, ikey)) {
          if (canonical(nextLinks[ikey]) !== canonical(pIds)) {
            throw new Hg2DecisionChanged(`integrity_finding_ids.${ikey} changed`);
          }
        } else if (pIds.length > 0) {
          throw new Hg2DecisionChanged(`integrity_finding_ids.${ikey} removed`);
        }
      }
    }
  }
}

type CliValidationResult = {
  valid: boolean;
  errors: { path: string; code: string; message: string }[];
  repairInstruction: string;
};

function validateChipAuditViaCli(
  env: Record<string, string>,
  requestPath: string,
  pin: string,
  candidateAudit: unknown,
): CliValidationResult {
  const execOpts = {
    input: JSON.stringify(candidateAudit),
    timeout: 30000,
    stdio: ['pipe', 'pipe', 'pipe'] as ['pipe', 'pipe', 'pipe'],
    env: { PATH: process.env.PATH, ...env, PRISM_CHIP_REVIEW_PIN: pin },
    encoding: 'utf8' as const,
  };
  let stdout = '';
  let exitCode = 0;
  try {
    stdout = execFileSync(
      env.PRISM_CLI,
      ['schema', '--validate', 'hg2_reviewer_audit', '--input', '-', '--review-context', requestPath, '--json'],
      execOpts,
    );
  } catch (err: unknown) {
    const e = err as { status?: number | null; signal?: string | null; stdout?: string | Buffer; code?: string };
    if (e.status === 1 && e.stdout && String(e.stdout).trim()) {
      stdout = String(e.stdout);
      exitCode = 1;
    } else {
      // W1-P1-04: Validator CLI infrastructure failures (exit >= 2, timeout/signal, spawn error) abort immediately with 0 extra LLM calls.
      const reason = e.code ? `spawn=${e.code}` : e.signal ? `signal=${e.signal}` : `exit=${String(e.status)}`;
      throw new Error(`HG2 audit validator CLI failed (${reason}); aborting without retry`);
    }
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(stdout);
  } catch {
    throw new Error('HG2 audit validator CLI returned malformed JSON envelope; aborting without retry');
  }
  if (
    !record(parsed) ||
    parsed.schema !== 'prism.structured-validation/v1' ||
    parsed.target_schema !== 'hg2_reviewer_audit' ||
    typeof parsed.valid !== 'boolean' ||
    typeof parsed.error_count !== 'number' ||
    !Number.isInteger(parsed.error_count) ||
    parsed.error_count < 0 ||
    typeof parsed.payload_sha256 !== 'string' ||
    !Array.isArray(parsed.errors)
  ) {
    throw new Error('HG2 audit validator CLI returned invalid validation envelope; aborting without retry');
  }
  const errors = parsed.errors.map(x => {
    if (!record(x) || typeof x.path !== 'string' || typeof x.code !== 'string' || typeof x.message !== 'string') {
      throw new Error('HG2 audit validator CLI returned malformed error entry; aborting without retry');
    }
    return { path: x.path, code: x.code, message: x.message };
  });
  // R2-P1-05: Enforce full cross-field consistency between exit code, valid, error_count, errors, and payload_sha256.
  let expectedSha = '';
  if (record(candidateAudit)) {
    try {
      expectedSha = createHash('sha256').update(canonical(candidateAudit)).digest('hex');
    } catch {
      expectedSha = '';
    }
  }
  if (parsed.valid === true) {
    if (exitCode !== 0 || parsed.error_count !== 0 || errors.length !== 0 || !expectedSha || parsed.payload_sha256 !== expectedSha) {
      throw new Error('HG2 audit validator CLI returned inconsistent validation envelope; aborting without retry');
    }
  } else {
    if (exitCode !== 1 || parsed.error_count < 1 || errors.length !== Math.min(parsed.error_count, 24) || parsed.payload_sha256 !== '') {
      throw new Error('HG2 audit validator CLI returned inconsistent validation envelope; aborting without retry');
    }
  }
  return {
    valid: parsed.valid === true,
    errors,
    repairInstruction: typeof parsed.repair_instruction === 'string' ? parsed.repair_instruction : '',
  };
}

function saveFailedAuditDiagnostic(pin: string, attempts: unknown[]): string {
  const outPath = join(tmpdir(), `prism-hg2-audit-failed-${pin.slice(0, 12)}-${Date.now()}.json`);
  try {
    writeFileSync(outPath, JSON.stringify({ request_sha256: pin, attempts }, null, 2) + '\n', {
      flag: 'wx',
      mode: 0o600,
    });
    return outPath;
  } catch {
    return '(unable to write diagnostic file)';
  }
}

const preview = reviewWorkflow('hg2_tapeout',
  'HG2: review Mock closure, an assigned Undine Work or a pinned chip candidate. No vote, signature or release.',
  async (ctx, facts, schemas, extraction) => {
    const edv = await distill(ctx, facts, schemas, extraction);
    return { edv, ...await auditGate(ctx, false, facts, schemas, edv) };
  });

// The trusted launcher selects the file and digest. A workflow argument alone cannot send data.
export const prismTapeoutGate: WorkflowFunction = {
  ...preview,
  input: { type: 'object', additionalProperties: false, properties: {
    epoch: { type: 'integer', minimum: 1, maximum: 32 },
    work_review_sha256: { type: 'string', pattern: '^[0-9a-f]{64}$' },
    dry_run: { type: 'boolean' },
  } },
  async run(args, ctx) {
    if (!Object.hasOwn(args, 'work_review_sha256')) return preview.run(args, ctx);
    const argKeys = Object.keys(args);
    const dryRun = args.dry_run === true;
    const validArgKeys = argKeys.every(k => k === 'work_review_sha256' || k === 'dry_run');
    if (!validArgKeys || (Object.hasOwn(args, 'dry_run') && args.dry_run !== true)) {
      throw new Error(`Unassigned Work review: invalid arguments [${argKeys.join(', ')}] (omit dry_run for formal runs or set dry_run: true)`);
    }

    // Proposal 2 (K-117): Verify all 3 intake preconditions BEFORE any AI call (0 cost on failure).
    if (readActiveHostTools) {
      const extraTools = readActiveHostTools().filter(t => !INTERNAL_WORKFLOW_TOOLS.has(t));
      if (extraTools.length > 0) {
        throw new Error(
          `HG2 audit preflight failed [foreground_tools]: expected no foreground tools (start Pi with --tools workflow), actual: [${extraTools.join(', ')}]`,
        );
      }
    }
    const wfName = (ctx as unknown as { run?: { workflow?: { name?: string } } })?.run?.workflow?.name;
    if (typeof wfName === 'string' && wfName && wfName !== 'tapeout-gate') {
      throw new Error(`HG2 audit preflight failed [workflow_name]: expected tapeout-gate, actual: ${wfName}`);
    }
    const isPrismWorker = userInfo().username === 'prism-worker';
    const strictPaths = isPrismWorker || process.env.PRISM_AUDIT_PREFLIGHT_STRICT === '1';
    if (strictPaths) {
      const homeDir = process.env.HOME ?? homedir();
      if (!/^\/var\/tmp\/prism-pi\.[a-zA-Z0-9_]{8}$/.test(homeDir)) {
        throw new Error(
          `HG2 audit preflight failed [isolated_home]: expected HOME=/var/tmp/prism-pi.<8-chars> (mktemp -d /var/tmp/prism-pi.XXXXXXXX), actual: ${homeDir}`,
        );
      }
      let homeStat;
      try {
        homeStat = lstatSync(homeDir);
      } catch {
        throw new Error(`HG2 audit preflight failed [isolated_home]: directory does not exist (${homeDir})`);
      }
      const myUid = typeof process.geteuid === 'function' ? process.geteuid() : -1;
      if (
        !homeStat.isDirectory() ||
        homeStat.isSymbolicLink() ||
        realpathSync(homeDir) !== homeDir ||
        (myUid >= 0 && homeStat.uid !== myUid) ||
        (homeStat.mode & 0o027) !== 0
      ) {
        throw new Error(
          `HG2 audit preflight failed [isolated_home]: expected real controller-owned dir with mode & 0o027 == 0 (${homeDir})`,
        );
      }
      const workerBase = isPrismWorker
        ? '/home/prism-worker/prism-chips'
        : (process.env.PRISM_WORKER_CHIPS_DIR || '/home/prism-worker/prism-chips');
      const realCwd = realpathSync(process.cwd());
      const prefix = workerBase.endsWith('/') ? workerBase : `${workerBase}/`;
      const rel = realCwd.startsWith(prefix) ? realCwd.slice(prefix.length) : '';
      if (!rel || rel.includes('/')) {
        throw new Error(
          `HG2 audit preflight failed [controller_checkout]: expected ${prefix}<chip-name> matching /home/prism-gate/prism-chips/<chip-name>, actual: ${realCwd}`,
        );
      }
    }

    const env = cliEnvironment();
    const { PRISM_WORK_REVIEW_FILE: path, PRISM_WORK_REVIEW_SHA256: pin } = process.env;
    const chip = env.PRISM_MODE === 'chip';
    const engine = process.env.PRISM_ENGINE_SHA;
    if ((!chip && env.PRISM_MODE !== 'undine') || !engine || !/^[0-9a-f]{40}$/.test(engine) ||
        !path || !isAbsolute(path) ||
        !pin || !/^[0-9a-f]{64}$/.test(pin) || args.work_review_sha256 !== pin || realpathSync(path) !== path) {
      throw new Error(
        `Unassigned Work review: check PRISM_MODE (${env.PRISM_MODE}), PRISM_ENGINE_SHA, PRISM_WORK_REVIEW_FILE, and PRISM_WORK_REVIEW_SHA256`,
      );
    }
    assertExternalReviewRequestPath(path);
    const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    let raw: Buffer;
    try {
      const info = fstatSync(fd);
      if (!info.isFile() || info.nlink !== 1 || info.size > 262144 || (info.mode & 0o027)) {
        throw new Error(
          `Unsafe Work review request: expected regular nlink=1 file <= 262144 B with mode & 0o027 == 0 (actual size=${info.size}, nlink=${info.nlink})`,
        );
      }
      raw = readFileSync(fd);
    } finally {
      closeSync(fd);
    }
    const actualSha = createHash('sha256').update(raw).digest('hex');
    if (actualSha !== pin) {
      throw new Error(`Changed Work review request: expected sha256=${pin}, actual sha256=${actualSha}`);
    }
    const data: unknown = JSON.parse(raw.toString('utf8'));
    if (!record(data) || !raw.equals(Buffer.from(canonical(data))) ||
        data.schema !== (chip ? 'prism.chip-review-request/v1' : 'prism.work-review-request/v1') ||
        data.engine_sha !== engine || data.ci_sha !== env.PRISM_CI_SHA || !record(data.facts) ||
        data.facts.schema !== (chip ? 'prism.chip-review-facts/v1' : 'prism.work-review-facts/v1') ||
        createHash('sha256').update(canonical(data.facts)).digest('hex') !== data.facts_sha256) {
      throw new Error('Different Work review facts or installation');
    }
    if (chip && (!record(data.facts.layer0) || !data.facts.layer0.hg1_freeze_intact ||
        typeof data.facts.layer0.all_can_tapeout !== 'boolean' ||
        data.facts.layer0_sha256 !== createHash('sha256').update(canonical(data.facts.layer0)).digest('hex'))) {
      throw new Error('Unbound HG2 candidate');
    }
    // W1-P2-03 & R2-P2-02: Validate all side-effect-free runtime settings BEFORE dry_run returns.
    if (typeof data.instruction !== 'string' || !data.instruction.trim()) {
      throw new Error('Missing Work review instruction');
    }
    const instruction = data.instruction;
    if (chip && !record(data.audit_schema)) {
      throw new Error('Missing chip audit_schema');
    }
    const outputSchema = schema({ audit: data.audit_schema }, 'audit');
    if (chip && Object.keys((outputSchema.properties ?? {}) as Record<string, unknown>).length === 0) {
      throw new Error('Empty chip audit_schema');
    }
    const rawMaxRepairs = process.env.PRISM_HG2_MAX_REPAIRS;
    if (chip && rawMaxRepairs !== undefined && !/^[012]$/.test(rawMaxRepairs.trim())) {
      throw new Error('PRISM_HG2_MAX_REPAIRS must be an integer in [0, 2]');
    }
    const maxRepairs = rawMaxRepairs === undefined ? 2 : Number(rawMaxRepairs.trim());
    if (chip && (typeof data.facts.reviewer_model !== 'string' || !isValidNonPlaceholderStr(data.facts.reviewer_model, 120))) {
      throw new Error('Invalid or overlong reviewer_model in chip review request');
    }
    if (dryRun) {
      return {
        report: {
          schema: 'prism.work-review-dry-run/v1',
          status: 'dry_run_ok',
          can_promote: false,
          can_tapeout: false,
          mode: env.PRISM_MODE,
          request_sha256: pin,
          facts_sha256: data.facts_sha256,
        },
        archive: {},
      };
    }

    ctx.phase(chip ? 'HG2 · independent chip review' : 'HG2 · independent Work review');
    const role = 'prism-reviewer';

    if (!chip) {
      const audit = await work(ctx, { role, instruction, data: data.facts, limit: 1 }, prompt => ctx.agent(prompt, {
        role, label: 'work_review', prismMode: 'hg2_audit', outputSchema, tools: ['!*'], contextFiles: [],
        retries: 0, timeoutMs: 600000,
      }));
      return { report: { schema: 'prism.work-review-result/v1', request_sha256: pin,
        facts_sha256: data.facts_sha256, audit }, archive: {} };
    }

    // Proposal 1 (K-115): Bounded in-place structural/reference repair (up to 2 retries) with ruling invariance.
    const layer0Obj = data.facts.layer0 as Record<string, JsonValue>;
    const layer0Ok = layer0Obj.all_can_tapeout === true;
    const expectedCandidateId = String(layer0Obj.candidate_id ?? '');
    const expectedReviewer = String(data.facts.reviewer_model ?? '');
    const priorAttempts: { attempt: number; response: JsonValue; errors: string[] }[] = [];
    const priorPayloads: Record<string, JsonValue>[] = [];
    let attemptData: JsonValue = data.facts;
    let attemptInstruction = instruction;

    for (let attempt = 0; attempt <= maxRepairs; attempt++) {
      const label = attempt === 0 ? 'work_review' : `work_review_repair_${attempt}`;
      const audit = await work(ctx, { role, instruction: attemptInstruction, data: attemptData, limit: 1 }, prompt => ctx.agent(prompt, {
        role, label, prismMode: 'hg2_audit', outputSchema, tools: ['!*'], contextFiles: [],
        retries: 0, timeoutMs: 600000,
      }));

      if (!record(audit) || !record(data.facts.layer0)) {
        const savedPath = saveFailedAuditDiagnostic(pin, [...priorAttempts, { attempt: attempt + 1, response: audit, errors: ['Expected JSON object audit response'] }]);
        throw new Error(`HG2 reviewer audit failure: Expected JSON object audit response (saved_response=${savedPath})`);
      }

      if (priorPayloads.length > 0) {
        try {
          assertHg2RepairInvariance(priorPayloads, audit, layer0Ok, expectedCandidateId, expectedReviewer);
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          const savedPath = saveFailedAuditDiagnostic(pin, [...priorAttempts, { attempt: attempt + 1, response: audit, errors: [msg] }]);
          throw new Error(`${msg} (saved_response=${savedPath})`);
        }
      }

      const check = validateChipAuditViaCli(env, path, pin, audit);
      if (check.valid) {
        const [coreOkFinal, coreReasonFinal] = isHg2AuditCoreLockable(audit, layer0Ok, expectedCandidateId, expectedReviewer);
        if (!coreOkFinal) {
          const savedPath = saveFailedAuditDiagnostic(pin, [...priorAttempts, { attempt: attempt + 1, response: audit, errors: [coreReasonFinal] }]);
          throw new Error(`HG2 reviewer audit failure: ${coreReasonFinal} (saved_response=${savedPath})`);
        }
        const baseReport: Record<string, JsonValue> = {
          schema: 'prism.chip-review-result/v1',
          request_sha256: pin,
          facts_sha256: data.facts_sha256,
          audit,
        };
        if (priorAttempts.length > 0) {
          baseReport.attempts_used = attempt + 1;
          baseReport.prior_attempts = priorAttempts;
        }
        return { report: baseReport, archive: {} };
      }

      const errMessages = formatHg2ValidationErrors(check.errors);
      const [coreLockable] = isHg2AuditCoreLockable(audit, layer0Ok, expectedCandidateId, expectedReviewer);
      const isAuditFailure = !coreLockable
        || check.errors.length === 0
        || check.errors.some(e => e.code === 'audit_failure' || !REPAIRABLE_HG2_ERROR_CODES.has(e.code));
      const attemptRecord = { attempt: attempt + 1, response: audit, errors: errMessages };
      priorAttempts.push(attemptRecord);
      priorPayloads.push(audit);

      if (attempt >= maxRepairs || isAuditFailure) {
        const prefix = isAuditFailure ? 'HG2 reviewer audit failure' : 'HG2 reviewer audit validation failed';
        const savedPath = saveFailedAuditDiagnostic(pin, priorAttempts);
        throw new Error(
          `${prefix} after ${attempt + 1} attempt(s): ${errMessages.join('; ') || 'invalid'} (saved_response=${savedPath})`,
        );
      }

      const banner = buildHg2RepairBanner(attempt + 1, maxRepairs, check.errors);
      attemptInstruction = `${instruction}\n${banner}`;
      attemptData = {
        facts: data.facts,
        facts_sha256: data.facts_sha256,
        repair_attempt: attempt + 1,
        previous_response: audit,
        validation_errors: errMessages,
      };
    }
    throw new Error('HG2 reviewer audit exhausted repair attempts');
  },
};
