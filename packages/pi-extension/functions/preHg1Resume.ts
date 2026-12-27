import { createHash, createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { existsSync, lstatSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import type { JsonSchema, JsonValue } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import type { Context } from './preHg1Cli.ts';

export const PRE_HG1_CHECKPOINT_SCHEMA = 'prism.pre-hg1-checkpoint/v1';

export type ResumeBinding = {
  readonly commit_sha: string;
  readonly engine_sha: string;
  readonly verify_tree_sha: string;
  readonly intent_sha256: string;
  readonly min_reserve_permille: number | null;
  readonly toolchain_sha256: string;
};

export type PreHg1Checkpoint = {
  readonly schema: typeof PRE_HG1_CHECKPOINT_SCHEMA;
  readonly binding: ResumeBinding;
  readonly evidence?: Record<string, JsonValue>;
  readonly partial_blueprint?: Record<string, JsonValue>;
  readonly completed_sections?: string[];
};

export const PLANNER_SECTIONS = [
  {
    id: 'section_1_architecture',
    label: 'Architecture & ADR',
    keys: ['principles', 'decision_drivers', 'options', 'adr', 'single_option_physical_rationale'] as const,
  },
  {
    id: 'section_2_verification',
    label: 'Verification & Coverage Plan',
    keys: ['meso_slack_plan', 'plot_plan', 'planned_coverage'] as const,
  },
  {
    id: 'section_3_risks',
    label: 'Pre-Mortem & Assumptions',
    keys: ['pre_mortem', 'assumptions_and_exclusions'] as const,
  },
] as const;

export type PlannerSectionId = (typeof PLANNER_SECTIONS)[number]['id'];

export async function resolveVerifyTreeSha(ctx: Context): Promise<string> {
  try {
    const res = await ctx.shell('git rev-parse HEAD:verify', { timeoutMs: 15_000 });
    const out = res.stdout.trim();
    if (res.exitCode === 0 && /^[a-f0-9]{40}$/.test(out)) return out;
  } catch {
    // fallback below
  }
  return '';
}

export function hashJsonValue(value: JsonValue): string {
  return createHash('sha256').update(canonical(value)).digest('hex');
}

export function bindingsEqual(a: ResumeBinding, b: ResumeBinding): boolean {
  return (
    a.commit_sha === b.commit_sha &&
    a.engine_sha === b.engine_sha &&
    a.verify_tree_sha === b.verify_tree_sha &&
    a.intent_sha256 === b.intent_sha256 &&
    a.min_reserve_permille === b.min_reserve_permille &&
    a.toolchain_sha256 === b.toolchain_sha256
  );
}

const VALID_SECTION_IDS = new Set<string>(PLANNER_SECTIONS.map(s => s.id));

function resolveCheckpointHmacKey(): Buffer {
  // RA2-03 / RA3-05 / RA4-01: Keyed HMAC secret outside chip repo (~/.prism/runtime-hmac.key, exact 0600, owner UID, non-symlink, no silent overwrite)
  const envKey = (process.env.PRISM_CHECKPOINT_KEY ?? '').trim();
  if (envKey) {
    if (envKey.length < 32) throw new Error('PRISM_CHECKPOINT_KEY must be at least 32 characters');
    return Buffer.from(envKey, 'utf8');
  }
  const keyDir = join(homedir(), '.prism');
  const keyPath = join(keyDir, 'runtime-hmac.key');
  try {
    let st: ReturnType<typeof lstatSync> | null = null;
    try {
      st = lstatSync(keyPath);
    } catch (e: unknown) {
      if ((e as NodeJS.ErrnoException)?.code !== 'ENOENT') throw e;
    }
    if (st !== null) {
      if (st.isSymbolicLink() || !st.isFile()) {
        throw new Error('HMAC key file must be a regular non-symlink 0600 file');
      }
      if (typeof process.geteuid === 'function') {
        if (st.uid !== process.geteuid()) {
          throw new Error('HMAC key file must be owned by current user');
        }
        if ((st.mode & 0o7777) !== 0o600) {
          throw new Error('HMAC key file must have exact mode 0600');
        }
      }
      const raw = readFileSync(keyPath, 'utf8').trim();
      if (raw.length < 32) {
        throw new Error('HMAC key file is shorter than 32 characters (refusing to overwrite)');
      }
      return Buffer.from(raw, 'utf8');
    }
    mkdirSync(keyDir, { recursive: true });
    const fresh = randomBytes(32).toString('hex');
    const tmp = `${keyPath}.tmp.${process.pid}`;
    writeFileSync(tmp, fresh + '\n', { encoding: 'utf8', mode: 0o600 });
    renameSync(tmp, keyPath);
    return Buffer.from(fresh, 'utf8');
  } catch (err) {
    if (err instanceof Error && /HMAC key|PRISM_CHECKPOINT_KEY/.test(err.message)) throw err;
    throw new Error(`HMAC key file unavailable (${err instanceof Error ? err.message : String(err)})`);
  }
}

function computeCheckpointIntegrity(body: Record<string, JsonValue>): string {
  return createHmac('sha256', resolveCheckpointHmacKey())
    .update('prism-pre-hg1-checkpoint-v1:')
    .update(canonical(body))
    .digest('hex');
}

function timingSafeHexEqual(a: string, b: string): boolean {
  if (a.length !== b.length || a.length === 0) return false;
  return timingSafeEqual(Buffer.from(a, 'utf8'), Buffer.from(b, 'utf8'));
}

export function loadValidCheckpoint(resumeDir: string | null, expected: ResumeBinding): PreHg1Checkpoint | null {
  // RA1-08: Require non-empty commit_sha, engine_sha, and verify_tree_sha for safe resume
  if (!resumeDir || !expected.commit_sha || !expected.engine_sha || !expected.verify_tree_sha) return null;
  const file = join(resumeDir, 'checkpoint.json');
  if (!existsSync(file)) return null;
  try {
    const parsed: unknown = JSON.parse(readFileSync(file, 'utf8'));
    if (!record(parsed) || parsed.schema !== PRE_HG1_CHECKPOINT_SCHEMA || !record(parsed.binding)) return null;
    // RA1-07 / RA2-03: Verify keyed HMAC-SHA256 over stored checkpoint payload
    const storedIntegrity = typeof parsed.integrity_hmac_sha256 === 'string' ? parsed.integrity_hmac_sha256 : '';
    const bodyWithoutIntegrity: Record<string, JsonValue> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (k !== 'integrity_hmac_sha256') bodyWithoutIntegrity[k] = v;
    }
    if (!storedIntegrity || !timingSafeHexEqual(storedIntegrity, computeCheckpointIntegrity(bodyWithoutIntegrity))) return null;

    const b = parsed.binding;
    const stored: ResumeBinding = {
      commit_sha: String(b.commit_sha ?? ''),
      engine_sha: String(b.engine_sha ?? ''),
      verify_tree_sha: String(b.verify_tree_sha ?? ''),
      intent_sha256: String(b.intent_sha256 ?? ''),
      min_reserve_permille: typeof b.min_reserve_permille === 'number' ? b.min_reserve_permille : null,
      toolchain_sha256: String(b.toolchain_sha256 ?? ''),
    };
    if (!bindingsEqual(stored, expected)) return null;
    // RC1-13 / RA2-03: Validate completed_sections strictly against known PLANNER_SECTIONS with zero duplicates
    let completedSections: string[] | undefined;
    if (Array.isArray(parsed.completed_sections)) {
      const valid = parsed.completed_sections.filter((s): s is string => typeof s === 'string' && VALID_SECTION_IDS.has(s));
      if (valid.length !== parsed.completed_sections.length || new Set(valid).size !== valid.length) return null;
      completedSections = valid;
    }
    return {
      schema: PRE_HG1_CHECKPOINT_SCHEMA,
      binding: stored,
      ...(record(parsed.evidence) ? { evidence: parsed.evidence } : {}),
      ...(record(parsed.partial_blueprint) ? { partial_blueprint: parsed.partial_blueprint } : {}),
      ...(completedSections ? { completed_sections: completedSections } : {}),
    };
  } catch {
    return null;
  }
}

export function saveCheckpoint(
  resumeDir: string | null,
  binding: ResumeBinding,
  patch: {
    evidence?: Record<string, JsonValue>;
    partial_blueprint?: Record<string, JsonValue>;
    completed_sections?: string[];
  },
): void {
  if (!resumeDir || !binding.commit_sha || !binding.engine_sha) return;
  try {
    mkdirSync(resumeDir, { recursive: true });
    const existing = loadValidCheckpoint(resumeDir, binding);
    const body: Record<string, JsonValue> = {
      schema: PRE_HG1_CHECKPOINT_SCHEMA,
      binding: {
        commit_sha: binding.commit_sha,
        engine_sha: binding.engine_sha,
        verify_tree_sha: binding.verify_tree_sha,
        intent_sha256: binding.intent_sha256,
        min_reserve_permille: binding.min_reserve_permille,
        toolchain_sha256: binding.toolchain_sha256,
      },
      ...(patch.evidence ?? existing?.evidence ? { evidence: (patch.evidence ?? existing?.evidence)! } : {}),
      ...(patch.partial_blueprint ?? existing?.partial_blueprint
        ? { partial_blueprint: (patch.partial_blueprint ?? existing?.partial_blueprint)! }
        : {}),
      ...(patch.completed_sections ?? existing?.completed_sections
        ? { completed_sections: (patch.completed_sections ?? existing?.completed_sections)! }
        : {}),
    };
    const merged: Record<string, JsonValue> = {
      ...body,
      integrity_hmac_sha256: computeCheckpointIntegrity(body),
    };
    const dst = join(resumeDir, 'checkpoint.json');
    const tmp = `${dst}.tmp.${process.pid}`;
    writeFileSync(tmp, canonical(merged) + '\n', { encoding: 'utf8', mode: 0o600 });
    renameSync(tmp, dst);
  } catch (err) {
    if (err instanceof Error && /HMAC key|PRISM_CHECKPOINT_KEY/.test(err.message)) throw err;
    // Non-fatal in read-only test harnesses
  }
}

/** Extract a strict closed JSON Schema for one planner section from the full CLI-exported planner_blueprint schema. */
export function buildSectionSchema(fullSchema: JsonSchema, keys: readonly string[]): JsonSchema {
  const fullProps = record(fullSchema.properties) ? fullSchema.properties : {};
  const fullReq = new Set(Array.isArray(fullSchema.required) ? fullSchema.required.map(String) : []);
  const props: Record<string, JsonValue> = {};
  const req: string[] = [];
  for (const key of keys) {
    if (key in fullProps) {
      props[key] = fullProps[key] as JsonValue;
      if (fullReq.has(key)) req.push(key);
    }
  }
  return {
    type: 'object',
    additionalProperties: false,
    required: req,
    properties: props,
  } as JsonSchema;
}

export function mergePartialBlueprint(
  existing: Record<string, JsonValue>,
  sectionData: Record<string, JsonValue>,
): Record<string, JsonValue> {
  return { ...existing, ...sectionData };
}

/** K-49: Read PRISM_RALPLAN_ARGS_FILE when workflow args are omitted in headless Pi 1.10.0 runs. */
export function resolveHeadlessArgs(args: Record<string, JsonValue>): Record<string, JsonValue> {
  if (Object.keys(args).length > 0) return args;
  const argsFile = (process.env.PRISM_RALPLAN_ARGS_FILE ?? '').trim();
  if (!argsFile || !existsSync(argsFile)) return args;
  try {
    const parsed: unknown = JSON.parse(readFileSync(argsFile, 'utf8'));
    if (record(parsed)) return parsed;
  } catch {
    // fall back to original args
  }
  return args;
}

/** K-49: Persist terminal report.json into PRISM_RALPLAN_OUT_DIR when invoked via `prism ralplan run`. */
export function persistHeadlessReport(result: { report: Record<string, JsonValue> }): void {
  const outDir = (process.env.PRISM_RALPLAN_OUT_DIR ?? '').trim();
  if (!outDir) return;
  try {
    mkdirSync(outDir, { recursive: true });
    const dst = join(outDir, 'report.json');
    const tmp = `${dst}.tmp.${process.pid}`;
    writeFileSync(tmp, canonical(result.report) + '\n', { encoding: 'utf8', mode: 0o600 });
    renameSync(tmp, dst);
  } catch {
    // non-fatal
  }
}
