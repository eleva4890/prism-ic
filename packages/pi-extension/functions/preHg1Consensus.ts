import { createHash } from 'node:crypto';
import type { JsonSchema, JsonValue } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { checkCleanWorktree, collectPlanPriorityVerifyPaths, resolveHeadCommitSha, fetchPrismSchema, readCommittedVerifySources, runRalplanCheck } from './preHg1Cli.ts';
import {
  type IterationView, ROLE_TIMEOUT_MS,
  summarizeChallengerForDashboard, summarizeCriticForDashboard, summarizePlannerForDashboard,
} from './preHg1Dashboard.ts';
import { type StepOutcome, loadRepairSchema, recheckBeforeConsensus, runRepairStep } from './preHg1Repair.ts';
import { PLANNER_SECTIONS, buildSectionSchema, mergePartialBlueprint } from './preHg1Resume.ts';
import type { Fields, PreHg1Run, WorkflowResult } from './prismPreHg1.ts';
import { DecisionChanged, modelInterruption, runStructuredSubagent, validateWithPrismCli } from './structuredSubagent.ts';
import { validateReview, challengerIds, reviewSummary, deliberationGuidance, TotalTimeExceeded, ensureTime, remainingTime, bindingGuidance, citationGuide, citedMaterial, reviewContext, recordReview, priorReview, openP0Ids, oracleAuditKey } from './preHg1Review.ts';

type RoleId = 'planner' | 'challenger' | 'critic';

/** One Planner -> Challenger -> Critic round and the history it adds to. */
type Round = {
  iteration: number;
  view: IterationView;
  schemas: Record<RoleId, JsonSchema>;
  completed: JsonValue[];
  feedback: JsonValue | null;
  cachedOracleAudit: { oSha: string; review: Fields } | null;
  prior: Fields[];
  responses?: Fields[];
  issues?: Fields[];
  interruption?: Fields;
};

type RoleTiming = { startMs: number; durationS: number; retries: number };
type Reviewed = { payload: Fields; timing: RoleTiming };

const ROLE = {
  planner: { id: 'pl', role: 'Planner', label: '計画役', stage: 'plan', running: '実行中' },
  challenger: { id: 'ch', role: 'Challenger', label: '反論役', stage: 'challenge', running: '実行中' },
  critic: { id: 'cr', role: 'Critic', label: '監査役', stage: 'critic', running: '監査中' },
} as const;

const modelOf = (run: PreHg1Run, id: RoleId) => (id === 'critic' ? run.reviewer : id === 'challenger' ? run.challenger : run.architect);
const listLength = (value: JsonValue | undefined) => (Array.isArray(value) ? value.length : 0);

/** Dashboard summary of a round, including the size of the blueprint under review. */
function roundSummary(run: PreHg1Run, iteration: number, ralplan_status: string, blueprint: Fields = {}, patch: Fields = {}) {
  const pm = listLength(blueprint.pre_mortem);
  return run.preHg1Summary({ ralplan_status, ralplan_iteration: iteration, skeleton_status: 'PASS', options_compared: listLength(blueprint.options), pre_mortem_bound: pm, pre_mortem_total: pm, ...patch });
}

/** Live row of a consensus role while the walking skeleton is green. */
function emitRole(run: PreHg1Run, id: RoleId, row: Omit<Parameters<PreHg1Run['emitLive']>[0], 'role'>) {
  run.emitLive({ role: ROLE[id].role, model: modelOf(run, id).name, node: 'ralplan', skeleton: 'DryRunPass', hg1: 'plan_incomplete', budget: run.budgetVerdict, ...row });
}

function startRole(run: PreHg1Run, id: RoleId, iteration: number, summary: string, timeoutMs: number, blueprint?: Fields): number {
  const { role, label, stage, running } = ROLE[id];
  const who = modelOf(run, id);
  const startMs = Date.now();
  run.activeRole = { role: id, role_label: id === 'critic' ? '監査役（別ベンダー）' : label, model: who.name, vendor: who.vendor, iteration, started_at_ms: startMs, timeout_ms: timeoutMs, repair_retries: 0 };
  run.setStage(stage, { status: 'running', started_at_ms: startMs, timeout_ms: timeoutMs, detail: `${iteration} 周目 ${running}` });
  run.upsertWorker(`${ROLE[id].id}-${iteration}`, role.toLowerCase(), 'running', who);
  emitRole(run, id, { action: `${label} · ${iteration} 周目 開始`, outcome: 'RUNNING', summary, startMs, durationS: null, preHg1: roundSummary(run, iteration, 'RUNNING', blueprint) });
  return startMs;
}

function endRole(run: PreHg1Run, id: RoleId, iteration: number) {
  run.upsertWorker(`${ROLE[id].id}-${iteration}`, id, 'completed', modelOf(run, id));
  run.activeRole = null;
}

/** Close the stage of a role with its duration and schema-repair retries. */
function closeStage(run: PreHg1Run, id: RoleId, status: 'done' | 'revised', { durationS, retries }: RoleTiming, detail: string) {
  run.setStage(ROLE[id].stage, { status, elapsed_s: durationS, started_at_ms: undefined, repair_retries: retries, detail });
}

const timingOf = (run: PreHg1Run, startMs: number, attemptsUsed: number): RoleTiming => ({
  startMs, durationS: run.secondsSince(startMs), retries: Math.max(0, attemptsUsed - 1),
});

/** Stage 2: Planner blueprint (E-02 explicit start & end events; V-18 total-step timebox). */
async function runPlanner(run: PreHg1Run, round: Round): Promise<{ blueprint: Fields } | { outcome: StepOutcome }> {
  const { iteration, view } = round;
  run.ctx.phase(`Pre-HG1 · iter ${iteration}/${run.maxIterations} · 2/4 Planner blueprint`);
  const { name, vendor } = run.architect;
  const startMs = startRole(
    run, 'planner', iteration, `計画役（${name}）が ${iteration} 周目の設計計画と前提仮定を作成中`, run.stepTimeoutMs,
  );
  if (run.opts.sectionalPlanner) {
    return runSectionalPlanner(run, round, startMs);
  }
  const reply = await runStructuredSubagent(run.ctx, {
    role: 'prism-architect',
    mode: 'pre_hg1_plan',
    label: `Pre-HG1 Planner · iter-${iteration}`,
    schemaName: 'planner_blueprint',
    outputSchema: round.schemas.planner,
    timeoutMs: remainingTime(run),
    wrapUpMs: run.stepWrapUpMs,
    allowTimeoutHandoff: true,
    task: deliberationGuidance() + ownerGuidance +
      'Produce a canonical PRISM planner_blueprint JSON grounded in the provided intent, governance files, ' +
      'compiled_graph, and deterministic feasibility/walking-skeleton evidence. Every pre_mortem mitigation_ref ' +
      'must target an existing check/corner/plot_plan/dut_equivalence/write_scope_lock. ' +
      'Use the ADR to explain trade-offs, alternative rejection and remaining risks to the owner. Map proposed figures to frozen checks. State what evidence would change the choice and the next experiment. ' +
      'Address prior objections with concrete changes or counter-evidence. Never weaken the requirements.',
    data: {
      stage: 'pre_hg1_plan',
      iteration,
      min_reserve_permille: run.effectiveMinReserve,
      snapshot_sha256: run.snapshotSha,
      ...reviewContext(run, 'planner'), prior_feedback: round.feedback, prior_objections: run.review,
      ...(run.lastHandoff ? { prior_handoff: run.lastHandoff } : {}),
    },
    validateSemantic: payload => validateWithPrismCli(run.ctx, 'planner_blueprint', payload, { root: '.' }),
  });
  if (reply.timedOut) return { outcome: handOffPlanner(run, round) };
  run.consecutiveTimeouts.__planner__ = 0;
  const timing = timingOf(run, startMs, reply.attemptsUsed);
  const blueprint = reply.payload;
  run.lastBlueprintSha = reply.payloadSha256;
  await run.save('PreHg1Blueprint.json', blueprint);

  view.planner = summarizePlannerForDashboard(blueprint, name, vendor, timing.durationS, timing.retries);
  closeStage(run, 'planner', 'done', timing, `${iteration} 周目 完了`);
  endRole(run, 'planner', iteration);
  emitRole(run, 'planner', {
    action: `計画役 · ${iteration} 周目 完了`,
    outcome: 'DONE',
    summary: `採用案 ${String(view.planner.adopted_option || '—')}（${listLength(blueprint.options)} 案比較、再試行 ${timing.retries} 回）`,
    startMs,
    durationS: timing.durationS,
    preHg1: roundSummary(run, iteration, 'RUNNING', blueprint),
  });
  return { blueprint };
}

async function runSectionalPlanner(run: PreHg1Run, round: Round, startMs: number): Promise<{ blueprint: Fields } | { outcome: StepOutcome }> {
  const { iteration, view } = round;
  const { name, vendor } = run.architect;
  let totalAttempts = 0;
  for (const sec of PLANNER_SECTIONS) {
    if (run.completedSections.includes(sec.id)) continue;
    const secSchema = buildSectionSchema(round.schemas.planner, sec.keys);
    const reply = await runStructuredSubagent(run.ctx, {
      role: 'prism-architect',
      mode: 'pre_hg1_plan',
      label: `Pre-HG1 Planner (${sec.label}) · iter-${iteration}`,
      schemaName: `planner_blueprint_${sec.id}`,
      outputSchema: secSchema,
      timeoutMs: remainingTime(run),
      wrapUpMs: run.stepWrapUpMs,
      allowTimeoutHandoff: true,
      task: deliberationGuidance() + ownerGuidance +
        `Produce ONLY the ${sec.label} section (${sec.keys.join(', ')}) of PRISM planner_blueprint JSON. ` +
        'Preserve completed sections. Address prior objections with changes or counter-evidence.',
      data: {
        stage: 'pre_hg1_plan',
        section: sec.id,
        iteration,
        min_reserve_permille: run.effectiveMinReserve,
        snapshot_sha256: run.snapshotSha,
        ...reviewContext(run, 'planner'), prior_feedback: round.feedback, prior_objections: run.review,
        partial_blueprint: run.partialBlueprint,
        completed_sections: run.completedSections,
      },
    });
    totalAttempts += reply.attemptsUsed;
    if (reply.timedOut) return { outcome: handOffPlanner(run, round) };
    run.partialBlueprint = mergePartialBlueprint(run.partialBlueprint, reply.payload);
    run.completedSections = [...run.completedSections, sec.id];
    await run.save('PreHg1BlueprintPartial.json', run.partialBlueprint);
  }
  const merged = { ...run.partialBlueprint };
  const sem = await validateWithPrismCli(run.ctx, 'planner_blueprint', merged, { root: '.' });
  if (!sem.valid) {
    throw new Error(`Merged sectional planner_blueprint failed validation: ${(sem.errors ?? ['invalid'])[0]}`);
  }
  run.consecutiveTimeouts.__planner__ = 0;
  const timing = timingOf(run, startMs, Math.max(1, totalAttempts));
  run.lastBlueprintSha = createHash('sha256').update(canonical(merged)).digest('hex');
  await run.save('PreHg1Blueprint.json', merged);
  view.planner = summarizePlannerForDashboard(merged, name, vendor, timing.durationS, timing.retries);
  closeStage(run, 'planner', 'done', timing, `${iteration} 周目 完了（節別）`);
  endRole(run, 'planner', iteration);
  emitRole(run, 'planner', {
    action: `計画役 · ${iteration} 周目 完了`,
    outcome: 'DONE',
    summary: `採用案 ${String(view.planner.adopted_option || '—')}（節別生成完了）`,
    startMs,
    durationS: timing.durationS,
    preHg1: roundSummary(run, iteration, 'RUNNING', merged),
  });
  return { blueprint: merged };
}

function handOffPlanner(run: PreHg1Run, { iteration, view }: Round): StepOutcome {
  run.timeoutHandoffs += 1;
  const timeouts = run.consecutiveTimeouts.__planner__ = (run.consecutiveTimeouts.__planner__ ?? 0) + 1;
  const doneSections = [...run.completedSections];
  const remainingSections = PLANNER_SECTIONS.map(s => s.id).filter(id => !doneSections.includes(id));
  run.lastHandoff = {
    timed_out: true,
    finding_id: 'planner_blueprint',
    step: iteration,
    done: doneSections,
    remaining: remainingSections.length > 0 ? remainingSections : ['Complete planner_blueprint within step timebox'],
    next: doneSections.length > 0
      ? `Resume remaining planner sections (${remainingSections.join(', ')}) preserving completed sections`
      : 'Resume planner_blueprint from committed HEAD state',
    completed: false,
    ...(doneSections.length > 0 ? { partial_blueprint: run.partialBlueprint } : {}),
  };
  run.activeRole = null;
  view.status = 'REVISED';
  if (timeouts < 2 && iteration < run.maxIterations) return 'next';
  return run.finishStep(timeouts >= 2 ? 'STEP_TIMEOUT_ESCALATION' : 'MAX_STEPS_REACHED', 'planner_timeout', iteration);
}

/** Stage 3: Challenger stress-tests blueprint against deterministic evidence (E-02 explicit start & end). */
async function runChallenger(run: PreHg1Run, round: Round, blueprint: Fields): Promise<Reviewed> {
  const { iteration, view } = round;
  const { name, alias, vendor } = run.challenger;
  run.ctx.phase(`Pre-HG1 · iter ${iteration}/${run.maxIterations} · 3/4 Challenger review`);
  const startMs = startRole(run, 'challenger', iteration, `反論役（${name}）が前提仮定と抜け穴を精査中`, ROLE_TIMEOUT_MS, blueprint);
  const expectedModel = alias || name;
  const reply = await runStructuredSubagent(run.ctx, {
    role: 'prism-challenger',
    mode: 'pre_hg1_challenge',
    label: `Pre-HG1 Challenger · iter-${iteration}`,
    schemaName: 'challenger_review',
    outputSchema: round.schemas.challenger,
    timeoutMs: remainingTime(run),
    wrapUpMs: run.stepWrapUpMs,
    task: deliberationGuidance() +
      'Challenge the planner_blueprint against the deterministic Feasibility Study, Walking Skeleton evidence, and governance files. ' +
      'HG1 is kickoff authorization (4 questions: unambiguous spec, oracle discriminates good/bad, realistic budget, bounded loss). ' +
      bindingGuidance +
      'PASS recommends kickoff. REVISE states substantive objections in kickoff_blockers. Both go to Critic and human review. ' +
      'Suggest nonblocking blueprint_revisions. Use hg2_closure_items only for required checks. Other proposals go in unconfirmed_items. ' +
      'Cite blueprint as planner_blueprint, feasibility as feasibility_evidence, measured.walking_skeleton_evidence as walking_skeleton_evidence. ' +
      'Only reassess IDs from challenger_issue_ids in prior_issue_reviews. Use [] when none. Prior Critic IDs are context only. ' +
      `Set "model" strictly to the exact literal string ${JSON.stringify(expectedModel)} and echo the exact snapshot_sha256. ` +
      'Set requires_repo_edit=true ONLY if a kickoff_blocker requires modifying committed governance/* or verify/* files.',
    data: {
      iteration,
      ...reviewContext(run, 'challenger'), prior_objections: run.review,
      challenger_issue_ids: challengerIds(round.issues),
      ...(round.cachedOracleAudit ? { oracle_audit_review: round.cachedOracleAudit.review } : {}),
      ...(round.issues ? { issues: round.issues, planner_responses: round.responses ?? [] } : {}),
      assigned_model: expectedModel,
      snapshot_sha256: run.snapshotSha,
      blueprint,
    },
    normalizeBeforeValidate: alias ? payload => ({ ...payload, model: alias }) : undefined,
    validateSemantic: validateReview(run, 'challenger_review', {
      planner_blueprint: blueprint, walking_skeleton_evidence: run.evidence.walking_skeleton_evidence ?? {},
      feasibility_evidence: run.evidence.feasibility_evidence ?? {},
      measured: { oracle_controls: run.evidence.oracle_controls ?? {} },
      ...(round.cachedOracleAudit ? { oracle_audit_review: round.cachedOracleAudit.review } : {}),
    }, challengerIds(round.issues)),
  });
  const timing = timingOf(run, startMs, reply.attemptsUsed);
  run.lastChallengeVerdict = String(reply.payload.verdict);
  await run.save('PreHg1Challenge.json', reply.payload);
  view.challenger = summarizeChallengerForDashboard(reply.payload, name, vendor, timing.durationS, timing.retries);
  endRole(run, 'challenger', iteration);
  return { payload: reply.payload, timing };
}

function recordRound(
  run: PreHg1Run,
  round: Round,
  blueprint: Fields,
  challenger_review: Fields,
  critic_review: Fields, review_material: Fields,
  oracle_audit_review?: Fields,
) {
  round.completed.push({
    iteration: round.completed.length + 1,
    snapshot_sha256: run.snapshotSha,
    planner_blueprint: blueprint,
    feasibility_evidence: run.evidence.feasibility_evidence ?? {},
    walking_skeleton_evidence: run.evidence.walking_skeleton_evidence ?? {},
    measured: { oracle_controls: run.evidence.oracle_controls ?? {} },
    challenger_review,
    critic_review, review_material,
    ...(oracle_audit_review ? { oracle_audit_review } : {}),
  });
}

/** Stage 4: Cross-vendor Reviewer independent Critic audit (E-02 explicit start & end; E-04 node='ralplan' NEVER 'hg2'). */
async function runCritic(
  run: PreHg1Run,
  round: Round,
  blueprint: Fields,
  challenge: Fields,
  oracleAudit?: Fields,
): Promise<Reviewed> {
  const { iteration, view } = round;
  const { name, alias, vendor } = run.reviewer;
  run.ctx.phase(`Pre-HG1 · iter ${iteration}/${run.maxIterations} · 4/4 Cross-vendor critic`);
  const startMs = startRole(
    run, 'critic', iteration, `別ベンダー監査役（${name}）が抜け穴と採点基準を独立監査中`, run.stepTimeoutMs, blueprint,
  );
  const expectedModel = alias || name;
  const priorCritic = [...round.completed].reverse().map(c => (record(c) && record(c.critic_review) ? c.critic_review : null)).find(Boolean) ?? null;
  const data = {
    iteration,
    ...reviewContext(run, 'critic'), prior_objections: run.review, open_p0_ids: openP0Ids(run),
    ...(round.issues ? { issues: round.issues, planner_responses: round.responses ?? [] } : {}),
    assigned_model: expectedModel,
    snapshot_sha256: run.snapshotSha,
    blueprint, challenge,
    ...(priorCritic ? { prior_critic_review: priorCritic } : {}),
    ...(oracleAudit ? { oracle_audit_review: oracleAudit } : {}),
  };
  const reply = await runStructuredSubagent(run.ctx, {
    role: 'prism-reviewer',
    mode: 'pre_hg1_critic',
    label: `Pre-HG1 Critic · iter-${iteration}`,
    schemaName: 'critic_review',
    outputSchema: round.schemas.critic,
    timeoutMs: remainingTime(run),
    wrapUpMs: run.stepWrapUpMs,
    task: deliberationGuidance() +
      'Distinguish planned coverage from completed measurements. State the impact and resolution of any material objection. Identify shared evidence and untested conditions. ' +
      'Independently audit the blueprint against current measurements and challenger claims. Empty findings are valid. ' +
      bindingGuidance +
      'Aim for 600 characters in rationale and 480 per P0 summary. Preserve the evidence within the schema limits. ' +
      'Every P0 needs a stable ID, scope and checkable evidence in summary. Explain promotions and new P0s by changes or prior oversight. ' +
      (openP0Ids(run).length ? 'Answer each open_p0_id once in prior_issue_reviews. Resolve only with a current evidence_ref, otherwise use unresolved or needs_human and REJECT. An objection remains visible for the human decision. ' : 'No open Critic IDs. Return [] for prior_issue_reviews. ') +
      citationGuide(data) +
      '(measured.walking_skeleton_evidence, feasibility, blueprint, oracle_audit_review correspond to walking_skeleton_evidence, feasibility_evidence, planner_blueprint, oracle_audit_review). ' +
      'HG1 is kickoff authorization (4 questions: unambiguous spec, oracle discriminates good/bad, realistic budget, bounded loss). ' +
      'APPROVE recommends kickoff with no serious objection. REJECT recommends against kickoff on supported substantial grounds. ' +
      'Both opinions go to the human owner after mandatory checks. Never grant approval yourself. Distinguish deferred, absent and unreported tests. ' +
      'Use hg2_closure_items only for actual required checks. Put unbound follow-ups in unconfirmed_items. ' +
      'macro_guards_verified applies ONLY to prior-epoch promoted assertions (Epoch 1 has none; do not confuse with L1/Work controls). ' +
      `Set "model" strictly to the exact literal string ${JSON.stringify(expectedModel)} ` +
      '(never copy challenger_review.model or prism-architect/prism-builder models) and echo the exact snapshot_sha256. ' +
      'Set requires_repo_edit=true ONLY if fixing a kickoff P0 defect requires modifying committed governance/* or verify/* files; ' +
      'set requires_repo_edit=false when revising planner_blueprint alone suffices.',
    data,
    // Host-authoritative model attribution: prismGuardHooks locks dispatch to HEAD:prism.json prism-reviewer,
    // preventing LLMs (e.g. Gemini) from triggering spurious same_vendor_critic retries by echoing challenge.model.
    // Cross-vendor enforcement stays 100% fail-closed because the alias comes from committed HEAD:prism.json.
    normalizeBeforeValidate: alias ? payload => ({ ...payload, model: alias }) : undefined,
    validateSemantic: validateReview(run, 'critic_review', {
      planner_blueprint: blueprint, challenger_review: challenge,
      walking_skeleton_evidence: run.evidence.walking_skeleton_evidence ?? {},
      feasibility_evidence: run.evidence.feasibility_evidence ?? {},
      measured: { oracle_controls: run.evidence.oracle_controls ?? {} },
      ...(oracleAudit ? { oracle_audit_review: oracleAudit } : {}),
    }),
  });
  const timing = timingOf(run, startMs, reply.attemptsUsed);
  run.lastCriticVerdict = String(reply.payload.verdict);
  await run.save('PreHg1Critic.json', reply.payload);
  view.critic = summarizeCriticForDashboard(reply.payload, name, vendor, timing.durationS, timing.retries);
  endRole(run, 'critic', iteration);
  emitRole(run, 'critic', { action: '監査票を記録', outcome: String(reply.payload.verdict),
    summary: String(reply.payload.rationale), startMs, durationS: timing.durationS });
  recordRound(run, round, blueprint, challenge, reply.payload, citedMaterial(data, reply.payload), oracleAudit);
  return { payload: reply.payload, timing };
}

function requireArchived(run: PreHg1Run, name: string, json: string) {
  const saved = run.archive[name];
  if (!record(saved) || saved.sha256 !== createHash('sha256').update(json).digest('hex')) {
    throw new Error('Missing or mismatched external review archive: ' + name);
  }
}

function documentFor(run: PreHg1Run, round: Round, mode: string): Fields {
  const { interview, evidence, opts } = run;
  return {
    schema: 'prism.ralplan/v2', commit_sha: run.commitSha, status: 'REVIEW_COMPLETE',
    project: run.projectName,
    epoch: Number.isSafeInteger(interview.epoch) ? interview.epoch : run.planEpoch,
    intent_sha256: interview.intent_sha256 ?? '',
    interview_skipped: opts.interviewSkipped,
    ...(record(interview.scored_by) ? { interview_scored_by: interview.scored_by } : {}),
    ...(interview.interview_policy_sha256 ? { interview_policy_sha256: interview.interview_policy_sha256 } : {}),
    min_reserve_permille: run.effectiveMinReserve,
    ...(record(evidence.reserve_policy) ? { reserve_policy: evidence.reserve_policy } : {}),
    max_iterations: run.maxIterations, oracle_audit_requested: opts.auditOracles,
    iterations: [...round.completed], selected_iteration: round.completed.length, reconsideration: mode,
    ...(run.priorIssueIds.length ? { prior_issue_ids: run.priorIssueIds, prior_issues: round.prior } : {}),
    ...(round.responses ? { planner_responses: round.responses } : {}),
    ...(round.interruption ? { interruption: round.interruption } : {}),
  };
}

async function checkTarget(run: PreHg1Run) {
  if (await resolveHeadCommitSha(run.ctx) !== run.commitSha || (await checkCleanWorktree(run.ctx)).length) {
    throw new Error('Review target changed. Remeasure and repeat RALPLAN.');
  }
}

async function revise(run: PreHg1Run, round: Round, previous: Fields, issues: Fields[], responseOnly: boolean) {
  const text = (maxLength: number, minLength = 1) => ({ type: 'string', minLength, maxLength });
  const responses = { type: 'array', minItems: issues.length, maxItems: issues.length,
    items: { type: 'object', additionalProperties: false, required: ['issue_id','response','evidence_ref','explanation'],
      properties: { issue_id: { type: 'string', enum: issues.map(row => row.issue_id) },
        response: { type: 'string', enum: ['revised','rebutted','deferred','unresolved'] },
        evidence_ref: text(256, 0), explanation: text(600) } } };
  const updates = { type: 'object', additionalProperties: false,
    properties: responseOnly ? {} : round.schemas.planner.properties };
  const merge = (p: Fields) => ({ ...previous, ...(record(p.updates) ? p.updates : {}) });
  const reply = await runStructuredSubagent(run.ctx, {
    role: 'prism-architect', mode: 'pre_hg1_plan', label: 'Pre-HG1 Planner · responses',
    schemaName: 'planner_blueprint', timeoutMs: remainingTime(run), wrapUpMs: run.stepWrapUpMs,
    outputSchema: { type: 'object', additionalProperties: false, required: ['updates', 'responses'],
      properties: { updates, responses } } as JsonSchema,
    task: deliberationGuidance() + ownerGuidance + 'Answer each supplied issue_id individually using current evidence. Never edit files. ' +
      (responseOnly ? 'Return empty updates. Explain repository changes for the owner.' :
        'Return only changed top-level fields in updates. Preserve unrelated content. Defer repository changes.'),
    data: { ...reviewContext(run, 'planner'), previous, issues, response_only: responseOnly, iteration: round.iteration },
    validateSemantic: async payload => {
      const ids = new Set(rows(payload.responses).map(row => row.issue_id));
      if (!record(payload.updates) || (responseOnly && Object.keys(payload.updates).length) ||
          rows(payload.responses).length !== issues.length || issues.some(issue => !ids.has(issue.issue_id))) {
        return { valid: false, errors: ['Return one response per issue_id and only allowed updates'] };
      }
      return validateWithPrismCli(run.ctx, 'planner_blueprint', merge(payload), { root: '.' });
    },
  });
  round.responses = rows(reply.payload.responses);
  await run.save('PlannerResponses.json', reply.payload);
  const updated = merge(reply.payload);
  run.lastBlueprintSha = createHash('sha256').update(canonical(updated)).digest('hex');
  return updated;
}

async function reconsider(run: PreHg1Run, round: Round, blueprint: Fields, oracleAudit?: Fields): Promise<string> {
  const first = documentFor(run, round, 'not_run');
  const stored = canonical({ ...first, status: 'ITERATING' });
  await run.save('RalplanRound1.json', JSON.parse(stored));
  requireArchived(run, 'RalplanRound1.json', stored);
  await checkTarget(run);
  const preliminary = await runRalplanCheck(run.ctx, run.opts.rawIntentPath, first, run.opts.cliMinReservePermille, run.priorGuards, run.opts.epochHandoffPath);
  const issues = rows(preliminary.review_dissent).filter(row => row.state !== 'resolved');
  if (!issues.length) return 'not_needed';
  if (!preliminary.freeze_allowed || round.iteration >= run.maxIterations ||
      issues.some(row => row.iteration === 0)) return 'not_run';
  const responseOnly = issues.every(issue => issue.requires_repo_edit === true);
  let challenge: Fields | undefined, updated: Fields | undefined;
  const target = canonical(run.evidence);
  round.issues = issues;
  round.iteration++;
  run.currentStepIndex = round.iteration;
  run.currentStepStartMs = Date.now();
  try {
    ensureTime(run);
    updated = await revise(run, round, blueprint, issues, responseOnly);
    ensureTime(run);
    if (responseOnly) return 'response_only';
    round.view.status = 'REVISED';
    round.view = { iteration: round.iteration, status: 'RUNNING',
      planner: summarizePlannerForDashboard(updated, run.architect.name, run.architect.vendor, 0, 0) };
    run.iterationViews.push(round.view);
    const reviewed = await runChallenger(run, round, updated);
    challenge = reviewed.payload;
    closeStage(run, 'challenger', 'done', reviewed.timing, String(challenge.verdict));
    ensureTime(run);
    const second = await runCritic(run, round, updated, challenge, oracleAudit);
    closeStage(run, 'critic', 'done', second.timing, String(second.payload.verdict));
    await recordReview(run, second.payload, round.responses);
    return 'completed';
  } catch (error) {
    run.ctx.run.signal.throwIfAborted();
    const reason = modelInterruption(error);
    if (!reason || round.completed.length !== 1 || target !== canonical(run.evidence) ||
        !run.archive['RalplanRound1.json'] || stored !== canonical({ ...first, status: 'ITERATING' })) throw error;
    ensureTime(run);
    await checkTarget(run);
    requireArchived(run, 'RalplanRound1.json', stored);
    round.interruption = { reason, iteration: 2, snapshot_sha256: run.snapshotSha,
      ...(updated ? { planner_blueprint: updated } : {}),
      ...(challenge ? { challenger_review: challenge } : {}) };
    run.lastBlueprintSha = createHash('sha256').update(canonical(blueprint)).digest('hex');
    return 'interrupted';
  }
}

const rows = (value: unknown): Fields[] => Array.isArray(value) ? value.filter(record) : [];

async function finishReview(run: PreHg1Run, round: Round, mode: string): Promise<StepOutcome> {
  const { iteration, view } = round;
  const last = round.completed.at(-1) as Fields;
  const blueprint = last.planner_blueprint as Fields;
  const opts = run.opts;
  ensureTime(run);
  await checkTarget(run);
  const ralplanDoc = documentFor(run, round, mode);
  const ralplanSha = createHash('sha256').update(canonical(ralplanDoc)).digest('hex');

  const startMs = Date.now();
  const live = {
    role: 'Pre-HG1', model: 'prism.ralplan-check/v1', node: 'ralplan', startMs,
    skeleton: 'DryRunPass', hg1: 'plan_incomplete', budget: run.budgetVerdict,
  };
  run.setStage('consensus', { status: 'running', started_at_ms: startMs, timeout_ms: 120_000, detail: 'ralplan-check 実行中' });
  run.emitLive({
    ...live,
    action: `ralplan-check · ${iteration} 周目 開始`,
    outcome: 'RUNNING',
    summary: '機械ゲート ralplan-check で監査実施・モデル独立性・事前制約を照合中',
    durationS: null,
  });
  const gate = await runRalplanCheck(run.ctx, opts.rawIntentPath, ralplanDoc, opts.cliMinReservePermille, run.priorGuards, opts.epochHandoffPath);
  await checkTarget(run);
  ensureTime(run);
  await run.save('Ralplan.json', ralplanDoc);
  const review = { review_status: gate.review_status ?? {}, review_dissent: gate.review_dissent ?? [], reconsideration: mode,
    owner_assumptions: gate.owner_assumptions ?? [],
    selected_iteration: ralplanDoc.selected_iteration, oracle_audit_requested: opts.auditOracles,
    ...(round.interruption ? { interruption: round.interruption } : {}) };
  const durationS = run.secondsSince(startMs);
  await run.save('RalplanCheck.json', gate);
  requireArchived(run, 'Ralplan.json', canonical(ralplanDoc));
  requireArchived(run, 'RalplanCheck.json', canonical(gate));

  if (gate.freeze_allowed === true) {
    view.status = 'CONSENSUS';
    run.setStage('consensus', { status: 'done', elapsed_s: durationS, started_at_ms: undefined, detail: `${iteration} 周目で審議完了` });
    run.emitLive({
      ...live,
      action: `審議完了 (Iter ${iteration})`,
      outcome: 'PASS',
      summary: reviewSummary(gate),
      node: 'hg1',
      durationS,
      ralplanState: 'done',
      hg1: String(gate.overall_status ?? 'READY_TO_FREEZE'),
      preHg1: roundSummary(run, iteration, 'REVIEW_COMPLETE', blueprint, { review_status: review.review_status, freeze_allowed: true }),
    });
    return run.finish('READY_FOR_HG1_DOSSIER', null, { used: iteration, ralplanSha, reserve: true, freeze: true, tail: { ...review, review_handoff: run.review } });
  }

  view.status = 'STOPPED';
  run.setStage('consensus', { status: 'stopped', elapsed_s: durationS, started_at_ms: undefined, detail: 'ralplan-check ブロック' });
  run.emitLive({
    ...live,
    action: `ralplan-check · ${iteration} 周目 ブロック`,
    outcome: 'BLOCKED',
    summary: 'ralplan-check が freeze_allowed=false を返しました',
    durationS,
    ralplanState: 'stopped',
    preHg1: roundSummary(run, iteration, 'RALPLAN_CHECK_BLOCKED', blueprint, { review_status: review.review_status }),
  });
  round.feedback = { stage: 'ralplan_check', iteration, gate };
  const pending = Array.isArray(gate.pending_checks) ? gate.pending_checks.filter(record) : [];
  return run.finish('RALPLAN_CHECK_BLOCKED', 'ralplan_check', { used: iteration, interview: false, ralplanSha, reserve: true,
    tail: { ...review, review_handoff: run.review, pending_checks: pending, hard_blockers: gate.hard_blockers ?? [] } });
}

async function runRound(run: PreHg1Run, round: Round): Promise<StepOutcome> {
  const stopped = await recheckBeforeConsensus(run, round.iteration);
  if (stopped) return stopped;
  await checkTarget(run);
  // K-47: Pre-validate verify/ sources BEFORE spending Planner/Challenger inference tokens!
  let prefetchedVerify: { oSha: string; sources: Record<string, JsonValue> } | null = null;
  if (run.opts.auditOracles) {
    const ws = record(run.evidence.walking_skeleton_evidence) ? run.evidence.walking_skeleton_evidence : null;
    const oSha = ws && typeof ws.oracle_tree_sha256 === 'string' ? ws.oracle_tree_sha256 : '';
    const { sources, truncated_files, unreadable_files } = await readCommittedVerifySources(run.ctx, collectPlanPriorityVerifyPaths(run.chipContext));
    if (!oSha || Object.keys(sources).length === 0 || truncated_files.length > 0 || unreadable_files.length > 0) {
      throw new Error(
        `Oracle Audit blocked before inference (fail-closed): missing oracle_tree_sha256 or empty/truncated/unreadable verify/ sources ` +
        `(files=${Object.keys(sources).length}, truncated=${truncated_files.length}, unreadable=${unreadable_files.length})`,
      );
    }
    prefetchedVerify = { oSha, sources };
  }
  const planned = await runPlanner(run, round);
  if ('outcome' in planned) return planned.outcome;
  const { blueprint } = planned;
  const challenged = await runChallenger(run, round, blueprint);
  closeStage(run, 'challenger', 'done', challenged.timing, String(challenged.payload.verdict));
  emitRole(run, 'challenger', {
    action: '反論役 · ' + challenged.payload.verdict,
    outcome: String(challenged.payload.verdict),
    summary: String(round.view.challenger?.rationale || '反論票を記録しました'),
    startMs: challenged.timing.startMs,
    durationS: challenged.timing.durationS,
    preHg1: roundSummary(run, round.iteration, 'RUNNING', blueprint),
  });

  // Reuse only the audit of these exact sources, evidence and assigned model.
  let oracleAudit: Fields | undefined;
  if (prefetchedVerify) {
    const key = oracleAuditKey(run, prefetchedVerify.oSha, run.reviewer.alias || run.reviewer.name);
    if (round.cachedOracleAudit && round.cachedOracleAudit.oSha === key) {
      oracleAudit = round.cachedOracleAudit.review;
    } else {
      oracleAudit = await runOracleAudit(run, round.iteration, prefetchedVerify.oSha, prefetchedVerify.sources);
      round.cachedOracleAudit = { oSha: key, review: oracleAudit };
    }
  }
  const audited = await runCritic(run, round, blueprint, challenged.payload, oracleAudit);
  closeStage(run, 'critic', 'done', audited.timing, String(audited.payload.verdict));
  await recordReview(run, audited.payload);
  ensureTime(run);
  const mode = await reconsider(run, round, blueprint, oracleAudit);
  return finishReview(run, round, mode);
}

/** Timeboxed steps: at most one scoped repair per step, then Planner -> Challenger -> cross-vendor Critic. */
export async function runConsensusLoop(run: PreHg1Run): Promise<WorkflowResult> {
  // Export canonical chip-bound JSON Schemas directly from `prism schema --name ... --root .`.
  const schemas = { planner: await fetchPrismSchema(run.ctx, 'planner_blueprint'), challenger: await fetchPrismSchema(run.ctx, 'challenger_review'), critic: await fetchPrismSchema(run.ctx, 'critic_review') };
  const repairSchema = run.opts.autoRepairSteps ? await loadRepairSchema(run) : null;
  const completed: JsonValue[] = [];
  run.review = priorReview(run);
  run.priorIssueIds = openP0Ids(run);
  const prior = rows(run.review?.issues).filter(i => run.priorIssueIds.includes(String(i.id)) && i.severity === 'P0')
    .map(({ id, scope, summary, evidence_ref }) => ({ id, scope, summary, ...(evidence_ref ? { evidence_ref } : {}) }));
  let feedback: JsonValue | null = run.review;
  let cachedOracleAudit: { oSha: string; review: Fields } | null = null;

  for (let iteration = 1; iteration <= run.maxIterations; iteration++) {
    run.currentStepIndex = iteration;
    run.currentStepStartMs = Date.now();
    // V-19: Enforce total wall-time cap cleanly between steps.
    if ((run.currentStepStartMs - run.runStartMs) / 1000 >= run.totalSec) {
      return run.finishStep('TOTAL_TIME_EXCEEDED', 'total_time_cap', iteration - 1);
    }
    let outcome: StepOutcome = 'proceed';
    if (repairSchema && run.findingQueue.length > 0) outcome = await runRepairStep(run, iteration, repairSchema);
    if (outcome === 'proceed') {
      const view: IterationView = { iteration, status: 'RUNNING' };
      run.iterationViews.push(view);
      const round: Round = { iteration, view, schemas, completed, feedback, cachedOracleAudit, prior };
      try {
        outcome = await runRound(run, round);
      } catch (error) {
        if (error instanceof TotalTimeExceeded || Date.now() - run.runStartMs >= run.totalSec * 1000) return run.finishStep('TOTAL_TIME_EXCEEDED', 'total_time_cap', round.iteration);
        if (completed.length) throw error;
        if (!(error instanceof DecisionChanged)) throw error;
        view.status = 'STOPPED';
        cachedOracleAudit = null;
        run.completedSections = [];
        run.partialBlueprint = {};
        feedback = { stage: 'fresh_review_required', reason: error.message };
        if (iteration === run.maxIterations) return run.finish('CRITIC_REJECTED', 'fresh_review_required', { used: iteration });
        continue;
      }
      feedback = round.feedback;
      cachedOracleAudit = round.cachedOracleAudit;
    }
    if (typeof outcome === 'object') return outcome;
  }
  return run.finish('CRITIC_REJECTED', null, { used: run.maxIterations, interview: false });
}

/** A-2 (K-23): Read-only cross-vendor Oracle Auditor bound to committed `verify/` tree SHA-256. */
export async function runOracleAudit(
  run: PreHg1Run,
  iteration: number,
  verifyTreeSha256: string,
  verifySources: Record<string, JsonValue>,
): Promise<Fields> {
  const schema = await fetchPrismSchema(run.ctx, 'oracle_audit_review');
  const expectedModel = run.reviewer.alias || run.reviewer.name;
  const reply = await runStructuredSubagent(run.ctx, {
    role: 'prism-reviewer',
    mode: 'pre_hg1_oracle_audit',
    label: `Pre-HG1 Oracle Auditor · iter-${iteration}`,
    schemaName: 'oracle_audit_review',
    outputSchema: schema,
    timeoutMs: remainingTime(run),
    wrapUpMs: run.stepWrapUpMs,
    task: deliberationGuidance() +
      'Perform a read-only adversarial audit of the committed verify/ scripts and fixtures for loopholes. ' +
      `Set "model" strictly to ${JSON.stringify(expectedModel)}, echo snapshot_sha256 and verify_tree_sha256 verbatim. ` +
      'For each P0/P1 finding describe a concrete proposed negative case in required_bad_fixture. ' +
      'A description suffices. Do not suppress concerns when no runnable example is available.',
    data: {
      iteration,
      assigned_model: expectedModel,
      snapshot_sha256: run.snapshotSha,
      verify_tree_sha256: verifyTreeSha256,
      verify_sources: verifySources,
      ...reviewContext(run, 'oracle'),
    },
    normalizeBeforeValidate: run.reviewer.alias ? payload => ({ ...payload, model: run.reviewer.alias }) : undefined,
    validateSemantic: async payload => {
      if (payload.verify_tree_sha256 !== verifyTreeSha256) {
        return { valid: false, errors: ['$.verify_tree_sha256 [verify_tree_mismatch]: must match oracle_tree_sha256'] };
      }
      return validateReview(run, 'oracle_audit_review')(payload);
    },
  });
  await run.save('PreHg1OracleAudit.json', reply.payload);
  return reply.payload;
}

const ownerGuidance = 'Use recorded human decisions and exclusions as settled scope. Do not reopen exclusions as pending assumptions. Preserve applicable safety obligations. Both assumption flags false requests owner judgment at HG1. Never infer human acceptance or flip flags on that basis. ';
