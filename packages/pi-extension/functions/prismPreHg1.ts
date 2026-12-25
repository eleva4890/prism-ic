import type { JsonSchema, JsonValue, WorkflowFunction, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';
import { runStructuredSubagent } from './structuredSubagent.ts';

type Context = Readonly<WorkflowFunctionContext>;

const HASH_PATTERN = '^[a-f0-9]{64}$';
const INTENT_PATH_PATTERN = '^[A-Za-z0-9_./-]{1,180}\\.json$';

// Matches prism_core/schemas.py `planner_blueprint`, `challenger_review`, `critic_review`
// (compact canonical strict subset; zero floats, additionalProperties: false).
const PLANNER_BLUEPRINT_SCHEMA: JsonSchema = {
  type: 'object',
  additionalProperties: false,
  required: ['summary', 'principles', 'options', 'pre_mortem'],
  properties: {
    summary: { type: 'string', minLength: 1, maxLength: 1000 },
    principles: {
      type: 'array',
      minItems: 1,
      maxItems: 12,
      items: { type: 'string', minLength: 1, maxLength: 300 },
    },
    options: {
      type: 'array',
      minItems: 2,
      maxItems: 8,
      items: {
        type: 'object',
        additionalProperties: false,
        required: ['id', 'label', 'trade_off', 'selected'],
        properties: {
          id: { type: 'string', minLength: 1, maxLength: 64 },
          label: { type: 'string', minLength: 1, maxLength: 200 },
          trade_off: { type: 'string', minLength: 1, maxLength: 500 },
          selected: { type: 'boolean' },
        },
      },
    },
    pre_mortem: {
      type: 'array',
      minItems: 1,
      maxItems: 16,
      items: {
        type: 'object',
        additionalProperties: false,
        required: ['id', 'risk', 'binding_target', 'mitigation'],
        properties: {
          id: { type: 'string', minLength: 1, maxLength: 64 },
          risk: { type: 'string', minLength: 1, maxLength: 400 },
          binding_target: { type: 'string', minLength: 1, maxLength: 120 },
          mitigation: { type: 'string', minLength: 1, maxLength: 400 },
        },
      },
    },
  },
};

const CHALLENGER_REVIEW_SCHEMA: JsonSchema = {
  type: 'object',
  additionalProperties: false,
  required: ['snapshot_sha256', 'verdict', 'steelman_summary', 'concerns'],
  properties: {
    snapshot_sha256: { type: 'string', pattern: HASH_PATTERN },
    verdict: { type: 'string', enum: ['PASS', 'REVISE'] },
    steelman_summary: { type: 'string', minLength: 1, maxLength: 1000 },
    concerns: {
      type: 'array',
      maxItems: 16,
      items: { type: 'string', minLength: 1, maxLength: 400 },
    },
  },
};

const CRITIC_REVIEW_SCHEMA: JsonSchema = {
  type: 'object',
  additionalProperties: false,
  required: ['snapshot_sha256', 'verdict', 'p0_loopholes', 'macro_guards_verified', 'rationale'],
  properties: {
    snapshot_sha256: { type: 'string', pattern: HASH_PATTERN },
    verdict: { type: 'string', enum: ['APPROVE', 'REJECT'] },
    p0_loopholes: {
      type: 'array',
      maxItems: 16,
      items: { type: 'string', minLength: 1, maxLength: 400 },
    },
    macro_guards_verified: { type: 'boolean' },
    rationale: { type: 'string', minLength: 1, maxLength: 1000 },
  },
};

async function archiveJson(ctx: Context, payload: JsonValue) {
  return typeof ctx.evidence === 'function' ? ctx.evidence(canonical(payload)) : undefined;
}

async function runInterviewCheck(ctx: Context, intentPath: string): Promise<Record<string, JsonValue>> {
  const baseEnv = cliEnvironment();
  const env: Record<string, string> = { ...baseEnv, PRISM_INTENT_PATH: intentPath };
  const res = await ctx.shell('"$PRISM_CLI" interview-check --intent "$PRISM_INTENT_PATH" --json', {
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

async function runDeterministicEvidence(
  ctx: Context,
  minReservePermille: number,
  maxWorkers: number,
): Promise<Record<string, JsonValue>> {
  const baseEnv = cliEnvironment();
  const env: Record<string, string> = {
    ...baseEnv,
    PRISM_MIN_RESERVE_PERMILLE: String(minReservePermille),
    PRISM_MAX_WORKERS: String(maxWorkers),
  };
  const cmd =
    '"$PRISM_CLI" ralplan-evidence --root . --json ' +
    '--min-reserve-permille "$PRISM_MIN_RESERVE_PERMILLE" ' +
    '--workers "$PRISM_MAX_WORKERS"';
  const res = await ctx.shell(cmd, { timeoutMs: 240_000, env });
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

export const prismPreHg1Ralplan: WorkflowFunction = {
  description:
    'Pre-HG1 ralplan (1-5 iterations): interview-check -> Planner -> Feasibility & Walking Skeleton -> Challenger -> cross-vendor Critic. No HG1 freeze or approval.',
  input: {
    type: 'object',
    additionalProperties: false,
    properties: {
      intent_path: { type: 'string', pattern: INTENT_PATH_PATTERN },
      max_iterations: { type: 'integer', minimum: 1, maximum: 5 },
      min_reserve_permille: { type: 'integer', minimum: 0, maximum: 500 },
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
    const minReservePermille = typeof args.min_reserve_permille === 'number' ? args.min_reserve_permille : 150;
    const maxWorkers = typeof args.max_workers === 'number' ? args.max_workers : 4;
    const maxIterations = typeof args.max_iterations === 'number' ? args.max_iterations : 5;
    const intentPath = typeof args.intent_path === 'string' ? args.intent_path : undefined;
    if (
      !Number.isSafeInteger(minReservePermille) ||
      !Number.isSafeInteger(maxWorkers) ||
      !Number.isSafeInteger(maxIterations) ||
      maxIterations < 1 ||
      maxIterations > 5
    ) {
      throw new Error('Pre-HG1 arguments must be exact integers (max_iterations in 1..5)');
    }
    if (intentPath && intentPath.includes('..')) {
      throw new Error('intent_path must stay within the chip repository');
    }

    const archive: Record<string, JsonValue> = {};

    // Stage 0: Optional interview-check gate (zero inference if incomplete).
    if (intentPath) {
      ctx.phase('Pre-HG1 · 0/4 Interview clarity check');
      const interview = await runInterviewCheck(ctx, intentPath);
      const intRef = await archiveJson(ctx, interview);
      if (intRef) archive['InterviewCheck.json'] = { ...intRef };
      if (interview.ready_for_ralplan !== true) {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'INTERVIEW_INCOMPLETE',
            iterations_used: 0,
            snapshot_sha256: '',
            blueprint_sha256: '',
            challenge_verdict: null,
            critic_verdict: null,
            short_circuited_at: 'interview_check',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }
    }

    let priorFeedback: JsonValue | null = null;
    let lastSnapshotSha = '';
    let lastBlueprintSha = '';
    let lastChallengeVerdict: string | null = null;
    let lastCriticVerdict: string | null = null;

    for (let iteration = 1; iteration <= maxIterations; iteration++) {
      ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 1/4 Planner blueprint`);
      const planRes = await runStructuredSubagent(ctx, {
        role: 'prism-architect',
        mode: 'pre_hg1_plan',
        label: `Pre-HG1 Planner · iter-${iteration}`,
        schemaName: 'planner_blueprint',
        outputSchema: PLANNER_BLUEPRINT_SCHEMA,
        task:
          'Produce a Pre-HG1 mixed-signal blueprint summarizing principles, at least 2 compared architectural options ' +
          '(exactly one selected), and executable pre-mortem failure bindings.',
        data: {
          stage: 'pre_hg1_plan',
          iteration,
          min_reserve_permille: minReservePermille,
          prior_feedback: priorFeedback,
        },
        validateSemantic(payload) {
          const opts = Array.isArray(payload.options) ? payload.options : [];
          const selectedCount = opts.filter(o => record(o) && o.selected === true).length;
          if (selectedCount !== 1) {
            return {
              valid: false,
              errors: ['$.options [selection_cardinality]: exactly one option must have selected=true'],
            };
          }
          return { valid: true };
        },
      });
      const blueprint = planRes.payload;
      lastBlueprintSha = planRes.payloadSha256;
      const bpRef = await archiveJson(ctx, blueprint);
      if (bpRef) archive['PreHg1Blueprint.json'] = { ...bpRef };

      // Stage 2: Deterministic Feasibility Study + Walking Skeleton + Write-Scope Tamper Probe.
      ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 2/4 Deterministic feasibility & walking skeleton`);
      const evidence = await runDeterministicEvidence(ctx, minReservePermille, maxWorkers);
      lastSnapshotSha = typeof evidence.snapshot_sha256 === 'string' ? evidence.snapshot_sha256 : '';
      const evRef = await archiveJson(ctx, evidence);
      if (evRef) archive['RalplanEvidence.json'] = { ...evRef };

      if (evidence.status === 'ESCALATED_INFEASIBLE') {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'ESCALATED_INFEASIBLE',
            iterations_used: iteration,
            snapshot_sha256: lastSnapshotSha,
            blueprint_sha256: lastBlueprintSha,
            challenge_verdict: null,
            critic_verdict: null,
            short_circuited_at: 'feasibility_study',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }

      if (evidence.status === 'MECHANICAL_BLOCKED') {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'MECHANICAL_BLOCKED',
            iterations_used: iteration,
            snapshot_sha256: lastSnapshotSha,
            blueprint_sha256: lastBlueprintSha,
            challenge_verdict: null,
            critic_verdict: null,
            short_circuited_at: 'walking_skeleton',
            can_promote: false,
            can_approve_from_file: false,
          },
          archive,
        };
      }

      // Stage 3: Challenger stress-tests blueprint against deterministic evidence.
      ctx.phase(`Pre-HG1 · iter ${iteration}/${maxIterations} · 3/4 Challenger review`);
      const challengeRes = await runStructuredSubagent(ctx, {
        role: 'prism-architect',
        mode: 'pre_hg1_challenge',
        label: `Pre-HG1 Challenger · iter-${iteration}`,
        schemaName: 'challenger_review',
        outputSchema: CHALLENGER_REVIEW_SCHEMA,
        task:
          'Challenge the blueprint against the deterministic Feasibility Study and Walking Skeleton evidence. ' +
          'Echo the exact snapshot_sha256. Return REVISE if any assumption, reserve margin, or pre-mortem binding is unsupported.',
        data: {
          iteration,
          snapshot_sha256: lastSnapshotSha,
          blueprint,
          evidence,
        },
        validateSemantic(payload) {
          if (lastSnapshotSha && payload.snapshot_sha256 !== lastSnapshotSha) {
            return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
          }
          return { valid: true };
        },
      });
      const challenge = challengeRes.payload;
      lastChallengeVerdict = String(challenge.verdict);
      const chRef = await archiveJson(ctx, challenge);
      if (chRef) archive['PreHg1Challenge.json'] = { ...chRef };

      if (challenge.verdict === 'REVISE') {
        priorFeedback = { stage: 'challenger', iteration, report: challenge };
        if (iteration < maxIterations) continue;
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'REVISE_REQUIRED',
            iterations_used: iteration,
            snapshot_sha256: lastSnapshotSha,
            blueprint_sha256: lastBlueprintSha,
            challenge_verdict: 'REVISE',
            critic_verdict: null,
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
        outputSchema: CRITIC_REVIEW_SCHEMA,
        task:
          'Independently audit the Pre-HG1 blueprint, deterministic evidence, and challenger report. ' +
          'Echo the exact snapshot_sha256. Return REJECT if any P0 loophole, reward-hacking gap, or missing macro guard exists.',
        data: {
          iteration,
          snapshot_sha256: lastSnapshotSha,
          blueprint,
          evidence,
          challenge,
        },
        validateSemantic(payload) {
          if (lastSnapshotSha && payload.snapshot_sha256 !== lastSnapshotSha) {
            return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
          }
          if (Array.isArray(payload.p0_loopholes) && payload.p0_loopholes.length > 0 && payload.verdict !== 'REJECT') {
            return { valid: false, errors: ['$.verdict [p0_requires_reject]: non-empty p0_loopholes requires REJECT'] };
          }
          return { valid: true };
        },
      });
      const critic = criticRes.payload;
      lastCriticVerdict = String(critic.verdict);
      const crRef = await archiveJson(ctx, critic);
      if (crRef) archive['PreHg1Critic.json'] = { ...crRef };

      if (critic.verdict === 'APPROVE' && critic.macro_guards_verified === true) {
        return {
          report: {
            schema: 'prism.pre-hg1-ralplan/v1',
            status: 'READY_FOR_HG1_DOSSIER',
            iterations_used: iteration,
            snapshot_sha256: lastSnapshotSha,
            blueprint_sha256: lastBlueprintSha,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
            short_circuited_at: null,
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
            snapshot_sha256: lastSnapshotSha,
            blueprint_sha256: lastBlueprintSha,
            challenge_verdict: lastChallengeVerdict,
            critic_verdict: lastCriticVerdict,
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
        snapshot_sha256: lastSnapshotSha,
        blueprint_sha256: lastBlueprintSha,
        challenge_verdict: lastChallengeVerdict,
        critic_verdict: lastCriticVerdict,
        short_circuited_at: null,
        can_promote: false,
        can_approve_from_file: false,
      },
      archive,
    };
  },
};
