import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { closeSync, constants, fstatSync, openSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir, userInfo } from 'node:os';
import { isAbsolute, join } from 'node:path';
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
const INTERNAL_WORKFLOW_TOOLS = new Set([
  'workflow', 'workflow_respond', 'workflow_stop', 'workflow_status', 'workflow_resume', 'workflow_retry', 'workflow_catalog',
]);
const PLACEHOLDER_RE = /^(?:placeholder|tbd|todo|n\/?a|none|unused|fill[ _-]*in|dummy|\.+|-+)$/i;

class Hg2DecisionChanged extends Error {
  constructor(detail: string) {
    super(`DecisionChanged: HG2 audit ruling changed during structural repair (${detail})`);
    this.name = 'DecisionChanged';
  }
}

function assertHg2RepairInvariance(prior: Record<string, JsonValue>[], next: Record<string, JsonValue>): void {
  for (const prev of prior) {
    const pVerdict = typeof prev.verdict === 'string' ? prev.verdict.trim() : '';
    if (VALID_HG2_VERDICTS.has(pVerdict) && next.verdict !== pVerdict) {
      throw new Hg2DecisionChanged(`verdict ${pVerdict} -> ${String(next.verdict)}`);
    }
    const pRec = typeof prev.recommendation === 'string' ? prev.recommendation.trim() : '';
    if (VALID_HG2_RECS.has(pRec) && next.recommendation !== pRec) {
      throw new Hg2DecisionChanged(`recommendation ${pRec} -> ${String(next.recommendation)}`);
    }
    if (record(prev.integrity_checks) && record(next.integrity_checks)) {
      for (const [k, v] of Object.entries(prev.integrity_checks)) {
        if (typeof v === 'boolean' && Object.hasOwn(next.integrity_checks, k) && next.integrity_checks[k] !== v) {
          throw new Hg2DecisionChanged(`integrity_checks.${k} ${String(v)} -> ${String(next.integrity_checks[k])}`);
        }
      }
    }
    const prevWaiverIds = new Set<string>();
    if (Array.isArray(prev.waivers)) {
      if (!Array.isArray(next.waivers) || prev.waivers.length !== next.waivers.length) {
        throw new Hg2DecisionChanged('waivers count changed');
      }
      for (let i = 0; i < prev.waivers.length; i++) {
        const pw = prev.waivers[i];
        const nw = next.waivers[i];
        if (!record(pw) || !record(nw)) continue;
        if (typeof pw.id === 'string' && pw.id.trim()) prevWaiverIds.add(pw.id.trim());
        for (const wk of ['id', 'source', 'rule', 'impact']) {
          const pv = pw[wk];
          if (typeof pv === 'string' && pv.trim() && nw[wk] !== pv) {
            throw new Hg2DecisionChanged(`waivers[${i}].${wk} changed`);
          }
        }
        const pWa = typeof pw.reviewer_assessment === 'string' ? pw.reviewer_assessment.trim() : '';
        if (VALID_WAIVER_ASSESSMENTS.has(pWa) && nw.reviewer_assessment !== pWa) {
          throw new Hg2DecisionChanged(`waivers[${i}].reviewer_assessment ${pWa} -> ${String(nw.reviewer_assessment)}`);
        }
      }
    }
    const nextHasFindings = Array.isArray(next.findings) && next.findings.length > 0;
    if (Object.hasOwn(prev, 'findings') || nextHasFindings) {
      if (!Array.isArray(prev.findings) || !Array.isArray(next.findings) || prev.findings.length !== next.findings.length) {
        throw new Hg2DecisionChanged('findings count changed');
      }
      for (let i = 0; i < prev.findings.length; i++) {
        const pf = prev.findings[i];
        const nf = next.findings[i];
        if (!record(pf) || !record(nf)) continue;
        for (const key of ['id', 'node', 'category', 'summary']) {
          const pv = pf[key];
          if (typeof pv === 'string' && pv.trim() && nf[key] !== pv) {
            throw new Hg2DecisionChanged(`findings[${i}].${key} changed`);
          }
        }
        const pSev = typeof pf.severity === 'string' ? pf.severity.trim() : '';
        if (VALID_HG2_SEV.has(pSev) && nf.severity !== pSev) {
          throw new Hg2DecisionChanged(`findings[${i}].severity ${pSev} -> ${String(nf.severity)}`);
        }
        const pBasis = typeof pf.basis === 'string' ? pf.basis.trim() : '';
        if (VALID_HG2_BASES.has(pBasis) && nf.basis !== pBasis) {
          throw new Hg2DecisionChanged(`findings[${i}].basis ${pBasis} -> ${String(nf.basis)}`);
        }
        if (Object.hasOwn(pf, 'waiver_id')) {
          const pWid = pf.waiver_id;
          const pWidWasValid = (typeof pWid === 'string' && prevWaiverIds.has(pWid)) ||
            (pWid === null && !(pSev === 'P1' && VALID_HG2_VERDICTS.has(pVerdict) && pVerdict !== 'BLOCK'));
          if (pWidWasValid && nf.waiver_id !== pWid) {
            throw new Hg2DecisionChanged(`findings[${i}].waiver_id ${String(pWid)} -> ${String(nf.waiver_id)}`);
          }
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
  try {
    stdout = execFileSync(
      env.PRISM_CLI,
      ['schema', '--validate', 'hg2_reviewer_audit', '--input', '-', '--review-context', requestPath, '--json'],
      execOpts,
    );
  } catch (err: unknown) {
    const e = err as { status?: number; stdout?: string | Buffer; stderr?: string | Buffer; message?: string };
    if (e.status === 1 && e.stdout) {
      stdout = String(e.stdout);
    } else {
      const detail = String(e.stderr || e.message || 'CLI validation failed').trim().slice(0, 512);
      return {
        valid: false,
        errors: [{ path: '$', code: 'cli_error', message: detail }],
        repairInstruction: '',
      };
    }
  }
  const parsed = JSON.parse(stdout) as Record<string, unknown>;
  const errors = Array.isArray(parsed.errors)
    ? parsed.errors.map(x => (record(x)
      ? { path: String(x.path ?? '$'), code: String(x.code ?? 'err'), message: String(x.message ?? '') }
      : { path: '$', code: 'err', message: String(x) }))
    : [];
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
    if (!validArgKeys || (Object.hasOwn(args, 'dry_run') && typeof args.dry_run !== 'boolean')) {
      throw new Error(`Unassigned Work review: invalid arguments [${argKeys.join(', ')}]`);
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
    const strictPaths = userInfo().username === 'prism-worker' || process.env.PRISM_AUDIT_PREFLIGHT_STRICT === '1';
    if (strictPaths) {
      const homeDir = process.env.HOME ?? homedir();
      if (!/^\/var\/tmp\/prism-pi\.[a-zA-Z0-9_]{8}$/.test(homeDir)) {
        throw new Error(
          `HG2 audit preflight failed [isolated_home]: expected HOME=/var/tmp/prism-pi.<8-chars> (mktemp -d /var/tmp/prism-pi.XXXXXXXX), actual: ${homeDir}`,
        );
      }
      const workerBase = process.env.PRISM_WORKER_CHIPS_DIR || '/home/prism-worker/prism-chips';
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
        data.facts.layer0_sha256 !== createHash('sha256').update(canonical(data.facts.layer0)).digest('hex'))) {
      throw new Error('Unbound HG2 candidate');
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
    if (typeof data.instruction !== 'string' || !data.instruction) throw new Error('Missing Work review instruction');
    const instruction = data.instruction;
    const outputSchema = schema({ audit: data.audit_schema }, 'audit');

    if (!chip) {
      const audit = await work(ctx, { role, instruction, data: data.facts, limit: 1 }, prompt => ctx.agent(prompt, {
        role, label: 'work_review', prismMode: 'hg2_audit', outputSchema, tools: ['!*'], contextFiles: [],
        retries: 0, timeoutMs: 600000,
      }));
      return { report: { schema: 'prism.work-review-result/v1', request_sha256: pin,
        facts_sha256: data.facts_sha256, audit }, archive: {} };
    }

    // Proposal 1 (K-115): Bounded in-place structural/reference repair (up to 2 retries) with ruling invariance.
    const rawMaxRepairs = process.env.PRISM_HG2_MAX_REPAIRS;
    if (rawMaxRepairs !== undefined && !/^[012]$/.test(rawMaxRepairs.trim())) {
      throw new Error('PRISM_HG2_MAX_REPAIRS must be an integer in [0, 2]');
    }
    const maxRepairs = rawMaxRepairs === undefined ? 2 : Number(rawMaxRepairs.trim());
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
        throw new Error(`HG2 reviewer audit validation failed: Expected JSON object audit response (saved_response=${savedPath})`);
      }

      if (priorPayloads.length > 0) {
        try {
          assertHg2RepairInvariance(priorPayloads, audit);
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          const savedPath = saveFailedAuditDiagnostic(pin, [...priorAttempts, { attempt: attempt + 1, response: audit, errors: [msg] }]);
          throw new Error(`${msg} (saved_response=${savedPath})`);
        }
      }

      const check = validateChipAuditViaCli(env, path, pin, audit);
      if (check.valid) {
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

      const errMessages = check.errors.map(e => `${e.path} [${e.code}]: ${e.message}`.replace(/[\r\n]+/g, ' ').trim());
      const isAuditFailure = check.errors.some(e => e.code === 'audit_failure' || e.message.startsWith('reviewer audit failure:'));
      const findingsEmpty = !Array.isArray(audit.findings) || audit.findings.length === 0;
      const hasPlaceholderSummary = Array.isArray(audit.findings) && audit.findings.some(
        f => record(f) && typeof f.summary === 'string' && PLACEHOLDER_RE.test(f.summary.trim()),
      );
      const attemptRecord = { attempt: attempt + 1, response: audit, errors: errMessages };
      priorAttempts.push(attemptRecord);
      priorPayloads.push(audit);

      if (attempt >= maxRepairs || (isAuditFailure && ((audit.verdict === 'BLOCK' && findingsEmpty) || hasPlaceholderSummary))) {
        const prefix = isAuditFailure ? 'HG2 reviewer audit failure' : 'HG2 reviewer audit validation failed';
        const savedPath = saveFailedAuditDiagnostic(pin, priorAttempts);
        throw new Error(
          `${prefix} after ${attempt + 1} attempt(s): ${errMessages.join('; ') || 'invalid'} (saved_response=${savedPath})`,
        );
      }

      const banner = [
        `SCHEMA REPAIR REQUIRED (attempt ${attempt + 1}/${maxRepairs}):`,
        'Fix ONLY the schema/reference errors below. NEVER change verdict, recommendation, integrity_checks booleans, waivers, or finding id/severity/basis/node/category/summary.',
        'For unwaived findings set waiver_id to null (never "X" or "KEEP"). Every false integrity check needs >= 1 valid finding ID in integrity_finding_ids.',
        ...errMessages.slice(0, 8).map(m => `- ${m}`),
      ].join('\n');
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
