import { createHash } from 'node:crypto';
import type { JsonSchema, JsonValue } from 'pi-extensible-workflows/types';
import { canonical, record } from './analysis.ts';
import { fetchPrismSchema, readCommittedVerifySources, runRalplanCheck } from './preHg1Cli.ts';
import {
  type IterationView, ROLE_TIMEOUT_MS,
  summarizeChallengerForDashboard, summarizeCriticForDashboard, summarizePlannerForDashboard,
} from './preHg1Dashboard.ts';
import { DEFAULT_REPAIR_FILES, type StepOutcome, loadRepairSchema, recheckBeforeConsensus, runRepairStep } from './preHg1Repair.ts';
import { PLANNER_SECTIONS, buildSectionSchema, mergePartialBlueprint } from './preHg1Resume.ts';
import type { Fields, PreHg1Run, WorkflowResult } from './prismPreHg1.ts';
import { DecisionChanged, runStructuredSubagent, validateWithPrismCli } from './structuredSubagent.ts';
import { reviewContext, recordReview, recordRebuttal, priorReview, openP0Ids, oracleAuditKey } from './preHg1Review.ts';

type RoleId = 'planner' | 'challenger' | 'critic';

/** One Planner -> Challenger -> Critic round and the history it adds to. */
type Round = {
  iteration: number;
  view: IterationView;
  schemas: Record<RoleId, JsonSchema>;
  completed: JsonValue[];
  feedback: JsonValue | null;
  cachedOracleAudit: { oSha: string; review: Fields } | null;
};

type RoleTiming = { startMs: number; durationS: number; retries: number };
type Reviewed = { payload: Fields; timing: RoleTiming };

const ROLE = {
  planner: { id: 'pl', role: 'Planner', label: '計画役', stage: 'plan', running: '実行中' },
  challenger: { id: 'ch', role: 'Challenger', label: '反論役', stage: 'challenge', running: '実行中' },
  critic: { id: 'cr', role: 'Critic', label: '監査役', stage: 'critic', running: '監査中' },
} as const;

const SKIPPED_CRITIC = {
  model: 'skipped/challenger-revise',
  verdict: 'SKIPPED_CHALLENGER_REVISE',
};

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

/** Reviews must echo the evidence snapshot before the CLI validates their meaning. */
const validateReview = (run: PreHg1Run, schemaName: string, current?: Fields) => async (payload: Fields) => {
  if (run.snapshotSha && payload.snapshot_sha256 !== run.snapshotSha) {
    return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
  }
  const context = current && (openP0Ids(run).length || (Array.isArray(payload.prior_issue_reviews) && payload.prior_issue_reviews.length))
    ? { prior_issue_ids: openP0Ids(run), current } : undefined;
  return validateWithPrismCli(run.ctx, schemaName, payload, { root: '.', reviewContext: context });
};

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
    timeoutMs: run.stepTimeoutMs,
    wrapUpMs: run.stepWrapUpMs,
    allowTimeoutHandoff: true,
    task:
      'Produce a canonical PRISM planner_blueprint JSON grounded in the provided intent, governance files, ' +
      'compiled_graph, and deterministic feasibility/walking-skeleton evidence. Every pre_mortem mitigation_ref ' +
      'must target an existing check/corner/plot_plan/dut_equivalence/write_scope_lock. ' +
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
      timeoutMs: run.stepTimeoutMs,
      wrapUpMs: run.stepWrapUpMs,
      allowTimeoutHandoff: true,
      task:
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
    timeoutMs: run.stepTimeoutMs,
    wrapUpMs: run.stepWrapUpMs,
    task:
      'Challenge the planner_blueprint against the deterministic Feasibility Study, Walking Skeleton evidence, and governance files. ' +
      'HG1 is kickoff authorization (4 questions: unambiguous spec, oracle discriminates good/bad, realistic budget, bounded loss). ' +
      'Classify every finding into: (1) kickoff_blockers (stops HG1 kickoff), (2) blueprint_revisions (planner_blueprint wording/version fix only; never requires_repo_edit=true), ' +
      '(3) hg2_closure_items (post-layout/statistical/full-corner/follow-up items bound to node + check + rationale, deferred to HG2). ' +
      'Return REVISE ONLY when kickoff_blockers is non-empty; if kickoff_blockers is empty, return PASS with requires_repo_edit=false so the independent Critic can audit. ' +
      `Set "model" strictly to the exact literal string ${JSON.stringify(expectedModel)} and echo the exact snapshot_sha256. ` +
      'Set requires_repo_edit=true ONLY if a kickoff_blocker requires modifying committed governance/* or verify/* files.',
    data: {
      iteration,
      ...reviewContext(run, 'challenger'), prior_objections: run.review,
      assigned_model: expectedModel,
      snapshot_sha256: run.snapshotSha,
      blueprint,
    },
    normalizeBeforeValidate: alias ? payload => ({ ...payload, model: alias }) : undefined,
    validateSemantic: validateReview(run, 'challenger_review'),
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
  critic_review: Fields,
  oracle_audit_review?: Fields,
) {
  round.completed.push({
    iteration: round.completed.length + 1,
    snapshot_sha256: run.snapshotSha,
    planner_blueprint: blueprint,
    feasibility_evidence: run.evidence.feasibility_evidence ?? {},
    walking_skeleton_evidence: run.evidence.walking_skeleton_evidence ?? {},
    ...(Array.isArray(critic_review.prior_issue_reviews) && critic_review.prior_issue_reviews.some(
      row => record(row) && ['measured.oracle_controls.', '/measured/oracle_controls/'].some(prefix =>
        String(row.evidence_ref).startsWith(prefix))) && record(run.evidence.oracle_controls)
      ? { measured: { oracle_controls: run.evidence.oracle_controls } } : {}),
    challenger_review,
    critic_review,
    ...(oracle_audit_review ? { oracle_audit_review } : {}),
  });
}

/** Challenger REVISE: skip the Critic, then revise the blueprint or queue a scoped repository repair. */
function reviseAfterChallenge(run: PreHg1Run, round: Round, blueprint: Fields, { payload: challenge, timing }: Reviewed): StepOutcome {
  const { iteration, view } = round;
  const repoEdit = challenge.requires_repo_edit === true;
  view.status = 'REVISED';
  view.critic = {
    model: SKIPPED_CRITIC.model,
    vendor: '',
    verdict: SKIPPED_CRITIC.verdict,
    requires_repo_edit: false,
    p0_loopholes: [],
    p1_findings: [],
    rationale: '反論役による差し戻しのため、この周の別ベンダー監査は省略されました。',
  };
  closeStage(run, 'challenger', 'revised', timing, `${iteration} 周目 差し戻し`);
  run.setStage('critic', { status: 'skipped', detail: `${iteration} 周目 省略（反論差戻）` });
  recordRound(run, round, blueprint, challenge, {
    model: SKIPPED_CRITIC.model,
    snapshot_sha256: run.snapshotSha,
    verdict: SKIPPED_CRITIC.verdict,
    requires_repo_edit: false,
    p0_loopholes: [],
    p1_findings: [],
    macro_guards_verified: false,
    rationale: 'Cross-vendor critic skipped because challenger requested revision.',
  });
  const concerns = Array.isArray(view.challenger?.concerns) ? view.challenger.concerns : [];
  emitRole(run, 'challenger', {
    action: `反論役 · ${iteration} 周目 差し戻し`,
    outcome: 'REVISE',
    summary: String(concerns[0] ?? view.challenger?.rationale ?? 'REVISE'),
    startMs: timing.startMs,
    durationS: timing.durationS,
    ralplanState: 'revised',
    preHg1: roundSummary(run, iteration, repoEdit ? 'COMMIT_REVISION_REQUIRED' : 'REVISE_REQUIRED', blueprint),
  });
  round.feedback = { stage: 'challenger', iteration, report: challenge };
  if (iteration < run.maxIterations && (!repoEdit || run.opts.autoRepairSteps)) {
    // RC1-11: Reset sectional planner progress so the next revision round regenerates sections with feedback
    run.completedSections = [];
    run.partialBlueprint = {};
    if (repoEdit) {
      const blockers = Array.isArray(challenge.kickoff_blockers) ? challenge.kickoff_blockers.map(String) : [];
      const reported = blockers.length > 0 ? blockers : (Array.isArray(challenge.concerns) ? challenge.concerns.map(String) : []);
      run.findingQueue.push({
        id: `CH-ITER${iteration}`,
        summary: String(reported[0] || challenge.steelman_summary || 'Challenger repo fix required').slice(0, 300),
        priority: 1,
        files: [...DEFAULT_REPAIR_FILES],
      });
    }
    return 'next';
  }
  const critic = SKIPPED_CRITIC.verdict;
  return repoEdit
    ? run.finish('COMMIT_REVISION_REQUIRED', 'challenger_repo_fix', { used: iteration, interview: false, repoEdit: true, reserve: true, critic })
    : run.finish('REVISE_REQUIRED', 'challenger', { used: iteration, interview: false, critic });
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
  const priorCritic = [...round.completed].reverse().map(c => (record(c) && record(c.critic_review) ? c.critic_review : null)).find(cr => cr && cr.verdict !== SKIPPED_CRITIC.verdict) ?? null;
  const reply = await runStructuredSubagent(run.ctx, {
    role: 'prism-reviewer',
    mode: 'pre_hg1_critic',
    label: `Pre-HG1 Critic · iter-${iteration}`,
    schemaName: 'critic_review',
    outputSchema: round.schemas.critic,
    timeoutMs: run.stepTimeoutMs,
    wrapUpMs: run.stepWrapUpMs,
    task:
      'Independently audit the blueprint against current measurements and challenger claims. Empty findings are valid. ' +
      'Every P0 needs a stable ID, scope and checkable evidence in summary. Explain promotions and new P0s by changes or prior oversight. ' +
      'Reassess prior_objections. Answer each open_p0_id once in prior_issue_reviews. ' +
      'Use resolved only for supported closure. Otherwise REJECT and use unresolved or needs_human. ' +
      'Use a current evidence_ref, e.g. measured.oracle_controls.results.W_a.bad_failed_checks.0. Use JSON Pointer for dotted keys. ' +
      '(measured.walking_skeleton_evidence, feasibility, blueprint, challenge, oracle_audit_review correspond to walking_skeleton_evidence, feasibility_evidence, planner_blueprint, challenger_review, oracle_audit_review). ' +
      'HG1 is kickoff authorization (4 questions: unambiguous spec, oracle discriminates good/bad, realistic budget, bounded loss). ' +
      'Use p0_loopholes and return REJECT ONLY for kickoff blockers (ambiguous spec, unguarded reward-hacking, impossible budget, or wasted exploration). ' +
      'Defer post-layout / statistical / full-corner / follow-up items to hg2_closure_items (each bound to node + check + rationale) WITHOUT rejecting HG1 kickoff. ' +
      'macro_guards_verified applies ONLY to prior-epoch promoted assertions (Epoch 1 has none; do not confuse with L1/Work controls). ' +
      `Set "model" strictly to the exact literal string ${JSON.stringify(expectedModel)} ` +
      '(never copy challenger_review.model or prism-architect/prism-builder models) and echo the exact snapshot_sha256. ' +
      'Set requires_repo_edit=true ONLY if fixing a kickoff P0 defect requires modifying committed governance/* or verify/* files; ' +
      'set requires_repo_edit=false when revising planner_blueprint alone suffices.',
    data: {
      iteration,
      ...reviewContext(run, 'critic'), prior_objections: run.review, open_p0_ids: openP0Ids(run),
      assigned_model: expectedModel,
      snapshot_sha256: run.snapshotSha,
      blueprint, challenge,
      ...(priorCritic ? { prior_critic_review: priorCritic } : {}),
      ...(oracleAudit ? { oracle_audit_review: oracleAudit } : {}),
    },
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
  recordRound(run, round, blueprint, challenge, reply.payload, oracleAudit);
  return { payload: reply.payload, timing };
}

/** Critic APPROVE: only the mechanical ralplan-check can turn the consensus into a dossier-ready result. */
async function settleConsensus(run: PreHg1Run, round: Round, blueprint: Fields, { timing }: Reviewed): Promise<StepOutcome> {
  const { iteration, view } = round;
  const { interview, evidence, opts } = run;
  closeStage(run, 'critic', 'done', timing, `${iteration} 周目 APPROVE`);
  emitRole(run, 'critic', {
    model: String(view.critic?.model || run.reviewer.name),
    action: `監査役 · ${iteration} 周目 APPROVE`,
    outcome: 'APPROVE',
    summary: String(view.critic?.rationale || '別ベンダー監査役が承認しました'),
    startMs: timing.startMs,
    durationS: timing.durationS,
  });

  const ralplanDoc: Fields = {
    schema: 'prism.ralplan/v1',
    project: run.projectName,
    epoch: typeof interview.epoch === 'number' && Number.isSafeInteger(interview.epoch) ? interview.epoch : run.planEpoch,
    intent_sha256: typeof interview.intent_sha256 === 'string' ? interview.intent_sha256 : '',
    interview_skipped: opts.interviewSkipped,
    ...(record(interview.scored_by) ? { interview_scored_by: interview.scored_by } : {}),
    ...(typeof interview.interview_policy_sha256 === 'string' && interview.interview_policy_sha256
      ? { interview_policy_sha256: interview.interview_policy_sha256 }
      : {}),
    min_reserve_permille: run.effectiveMinReserve,
    ...(record(evidence.reserve_policy) ? { reserve_policy: evidence.reserve_policy } : {}),
    max_iterations: run.maxIterations,
    status: 'CONSENSUS_APPROVED',
    iterations: round.completed,
    ...(run.priorIssueIds.length ? { prior_issue_ids: run.priorIssueIds } : {}),
  };
  const ralplanSha = createHash('sha256').update(canonical(ralplanDoc)).digest('hex');
  await run.save('Ralplan.json', ralplanDoc);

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
    summary: '機械ゲート ralplan-check で合意・モデル独立性・事前制約を照合中',
    durationS: null,
  });
  const gate = await runRalplanCheck(run.ctx, opts.rawIntentPath, ralplanDoc, opts.cliMinReservePermille, run.priorGuards);
  const durationS = run.secondsSince(startMs);
  await run.save('RalplanCheck.json', gate);

  if (gate.freeze_allowed === true) {
    view.status = 'CONSENSUS';
    run.setStage('consensus', { status: 'done', elapsed_s: durationS, started_at_ms: undefined, detail: `${iteration} 周目で合意` });
    run.emitLive({
      ...live,
      action: `合意完了 (Iter ${iteration})`,
      outcome: 'PASS',
      summary: '計画役・反論役・別ベンダー監査役の合意と ralplan-check を通過。HG1 資料生成が可能です',
      node: 'hg1',
      durationS,
      ralplanState: 'done',
      hg1: 'READY_TO_FREEZE',
      preHg1: roundSummary(run, iteration, 'CONSENSUS_APPROVED', blueprint, { freeze_allowed: true }),
    });
    return run.finish('READY_FOR_HG1_DOSSIER', null, { used: iteration, ralplanSha, reserve: true, freeze: true });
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
    preHg1: roundSummary(run, iteration, 'RALPLAN_CHECK_BLOCKED'),
  });
  round.feedback = { stage: 'ralplan_check', iteration, gate };
  const pending = Array.isArray(gate.pending_checks) ? gate.pending_checks.filter(record) : [];
  const macro = pending.some(p => String(p.code).startsWith('PND-MACRO-'));
  if (!macro && iteration < run.maxIterations) return 'next';
  return run.finish('RALPLAN_CHECK_BLOCKED', 'ralplan_check', { used: iteration, interview: false, ralplanSha, reserve: true,
    tail: { pending_checks: pending, hard_blockers: gate.hard_blockers ?? [] } });
}

/** Critic REJECT (E-02 & E-03: emit live update and preserve full P0/P1 findings!). */
function reviseAfterRejection(run: PreHg1Run, round: Round, blueprint: Fields, { payload: critic, timing }: Reviewed): StepOutcome {
  const { iteration, view } = round;
  const { findingQueue } = run;
  view.status = 'REJECTED';
  closeStage(run, 'critic', 'revised', timing, `${iteration} 周目 REJECT`);
  const p0List = Array.isArray(view.critic?.p0_loopholes) ? view.critic.p0_loopholes : [];
  emitRole(run, 'critic', {
    model: String(view.critic?.model || run.reviewer.name),
    action: `監査役 · ${iteration} 周目 REJECT`, outcome: 'REJECT',
    summary: String(p0List[0] ?? view.critic?.rationale ?? '監査役が P0 指摘で差し戻しました'),
    startMs: timing.startMs,
    durationS: timing.durationS,
    ralplanState: 'revised',
    preHg1: roundSummary(run, iteration, critic.requires_repo_edit === true ? 'COMMIT_REVISION_REQUIRED' : 'CRITIC_REJECTED', blueprint),
  });
  round.feedback = { stage: 'critic', iteration, report: critic };
  // RC1-11: Reset sectional planner progress on Critic rejection before starting next revision
  run.completedSections = [];
  run.partialBlueprint = {};
  const last = iteration >= run.maxIterations;
  if (critic.verdict === 'REJECT' && critic.requires_repo_edit === true) {
    if (!run.opts.autoRepairSteps || last) {
      return run.finish('COMMIT_REVISION_REQUIRED', 'critic_repo_fix', { used: iteration, interview: false, repoEdit: true, reserve: true });
    }
    const loopholes = Array.isArray(critic.p0_loopholes) ? critic.p0_loopholes.filter(record) : [];
    const found = loopholes.length > 0
      ? loopholes.map(item => ({ id: item.id ?? `CR-P0-${iteration}`, summary: item.summary ?? 'Critic P0 repo fix required' }))
      : [{ id: `CR-ITER${iteration}`, summary: critic.rationale ?? 'Critic repo fix required' }];
    for (const { id, summary } of found) {
      findingQueue.push({ id: String(id).slice(0, 64), summary: String(summary).slice(0, 300), priority: 0, files: [...DEFAULT_REPAIR_FILES] });
    }
    findingQueue.sort((a, b) => a.priority - b.priority || a.id.localeCompare(b.id));
    return 'next';
  }
  return last ? run.finish('CRITIC_REJECTED', null, { used: iteration, interview: false, reserve: true }) : 'next';
}

async function runRound(run: PreHg1Run, round: Round): Promise<StepOutcome> {
  // K-47: Pre-validate verify/ sources BEFORE spending Planner/Challenger inference tokens!
  let prefetchedVerify: { oSha: string; sources: Record<string, JsonValue> } | null = null;
  if (run.opts.auditOracles) {
    const ws = record(run.evidence.walking_skeleton_evidence) ? run.evidence.walking_skeleton_evidence : null;
    const oSha = ws && typeof ws.oracle_tree_sha256 === 'string' ? ws.oracle_tree_sha256 : '';
    const { sources, truncated_files, unreadable_files } = await readCommittedVerifySources(run.ctx);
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
  await recordRebuttal(run, blueprint);

  const challenged = await runChallenger(run, round, blueprint);
  if (challenged.payload.verdict === 'REVISE') return reviseAfterChallenge(run, round, blueprint, challenged);
  closeStage(run, 'challenger', 'done', challenged.timing, `${round.iteration} 周目 PASS`);
  emitRole(run, 'challenger', {
    action: `反論役 · ${round.iteration} 周目 PASS`,
    outcome: 'PASS',
    summary: String(round.view.challenger?.rationale || '反論チェックを通過しました'),
    startMs: challenged.timing.startMs,
    durationS: challenged.timing.durationS,
    preHg1: roundSummary(run, round.iteration, 'RUNNING', blueprint),
  });

  const stopped = await recheckBeforeConsensus(run, round.iteration);
  if (stopped) return stopped;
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
  if (await recordReview(run, audited.payload, blueprint)) {
    round.view.status = 'STOPPED';
    run.setStage('critic', { status: 'stopped', detail: '重大指摘の根拠または反証を人間が確認してください' });
    run.emitLive({ action: '監査差し戻し', outcome: 'HUMAN_REVIEW_REQUIRED', node: 'ralplan', role: 'Critic',
      summary: '重大指摘の根拠と反証を確認してください。機械検査の免除はできません。', ralplanState: 'stopped', hg1: 'plan_incomplete' });
    return run.finish('CRITIC_REJECTED', 'human_review_required', { used: round.iteration, reserve: true,
      tail: { review_handoff: run.review, human_decision_required: true } });
  }
  return audited.payload.verdict === 'APPROVE' && Array.isArray(audited.payload.p0_loopholes) && !audited.payload.p0_loopholes.length
    ? settleConsensus(run, round, blueprint, audited)
    : reviseAfterRejection(run, round, blueprint, audited);
}

/** Timeboxed steps: at most one scoped repair per step, then Planner -> Challenger -> cross-vendor Critic. */
export async function runConsensusLoop(run: PreHg1Run): Promise<WorkflowResult> {
  // Export canonical chip-bound JSON Schemas directly from `prism schema --name ... --root .`.
  const schemas = { planner: await fetchPrismSchema(run.ctx, 'planner_blueprint'), challenger: await fetchPrismSchema(run.ctx, 'challenger_review'), critic: await fetchPrismSchema(run.ctx, 'critic_review') };
  const repairSchema = run.opts.autoRepairSteps ? await loadRepairSchema(run) : null;
  const completed: JsonValue[] = [];
  run.review = priorReview(run);
  run.priorIssueIds = openP0Ids(run);
  let feedback: JsonValue | null = run.review;
  let cachedOracleAudit: { oSha: string; review: Fields } | null = null;

  for (let iteration = 1; iteration <= run.maxIterations; iteration++) {
    run.currentStepIndex = iteration;
    run.currentStepStartMs = Date.now();
    // V-19: Enforce total wall-time cap cleanly between steps.
    if ((run.currentStepStartMs - run.runStartMs) / 1000 >= run.totalSec && iteration > 1) {
      return run.finishStep('TOTAL_TIME_EXCEEDED', 'total_time_cap', iteration - 1);
    }
    let outcome: StepOutcome = 'proceed';
    if (repairSchema && run.findingQueue.length > 0) outcome = await runRepairStep(run, iteration, repairSchema);
    if (outcome === 'proceed') {
      const view: IterationView = { iteration, status: 'RUNNING' };
      run.iterationViews.push(view);
      const round: Round = { iteration, view, schemas, completed, feedback, cachedOracleAudit };
      try {
        outcome = await runRound(run, round);
      } catch (error) {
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
    timeoutMs: run.stepTimeoutMs,
    wrapUpMs: run.stepWrapUpMs,
    task:
      'Perform a read-only adversarial audit of the committed verify/ scripts and fixtures for loopholes. ' +
      `Set "model" strictly to ${JSON.stringify(expectedModel)}, echo snapshot_sha256 and verify_tree_sha256 verbatim. ` +
      'Every P0/P1 finding MUST name a concrete required_bad_fixture that exposes the loophole.',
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
