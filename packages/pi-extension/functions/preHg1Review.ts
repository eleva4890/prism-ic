import { mkdirSync, mkdtempSync, readFileSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { canonical, record } from './analysis.ts';
import { filterUnapprovedRelaxations, validateSafeExternalPath } from './preHg1Cli.ts';
import { validateWithPrismCli } from './structuredSubagent.ts';
import type { Fields, PreHg1Run } from './prismPreHg1.ts';

const rows = (value: unknown): Fields[] => Array.isArray(value) ? value.filter(record) : [];
const object = (value: unknown): Fields => record(value) ? value : {};
const select = (source: Fields, keys: string[]) => Object.fromEntries(keys.filter(k => Object.hasOwn(source, k)).map(k => [k, source[k]]));

const fingerprint = (value: string) => createHash('sha256').update(value).digest('hex');
const excerpt = (value: unknown, max: number) => {
  const text = String(value ?? '');
  return text.length <= max ? text : Array.from(text).slice(0, max).join('') + '…';
};

export function conditionSummary(diff: Fields | null, opts?: PreHg1Run['opts']): Fields {
  if (!diff) return {};
  const changes = rows(diff.relaxations);
  const approved = opts?.approvedRelaxations ?? [];
  const exact = approved.filter(a => a.before !== undefined && a.after !== undefined);
  const matched = new Set(filterUnapprovedRelaxations(changes, exact, false).matched);
  const permitted = new Set(filterUnapprovedRelaxations(changes, approved, !!opts?.allowRelaxation).matched);
  const entries: Fields[] = [];
  const omitted: Fields[] = [];
  let remaining = 65536;
  let omittedBytes = 8192;
  const groups = new Map<string, number>();
  for (const row of changes) {
    const key = String(row.file) + ' / ' + String(row.kind);
    groups.set(key, (groups.get(key) ?? 0) + 1);
    const file = excerpt(row.file, 256);
    const entry: Fields = { id: row.id ?? null, file, kind: excerpt(row.kind, 96), target: excerpt(row.target, 256),
      permission: matched.has(row) ? 'exact' : permitted.has(row) ? 'broad' : 'unmatched' };
    for (const field of ['before','after']) {
      const value = String(row[field] ?? '');
      if (/^-?\d{1,20}(\.\d{1,20})?$/.test(value)) entry[field] = value;
      else entry[field + '_sha256'] = /^[0-9a-f]{64}$/.test(value) ? value : fingerprint(value);
    }
    entry.summary = row.kind === 'predicate_replaced_with_true'
      ? 'True/Pass return detected. Earlier checks or exceptions may still reject. Inspect the control evidence.'
      : file.startsWith('verify/') ? 'Verifier change: ' + entry.kind + ' at ' + entry.target : excerpt(row.detail, 180);
    const size = Buffer.byteLength(canonical(entry)) + 1;
    if (size <= remaining) {
      entries.push(entry);
      remaining -= size;
    } else {
      const item = { id: entry.id, file, target: entry.target };
      omittedBytes -= Buffer.byteLength(canonical(item)) + 1;
      if (omittedBytes >= 0) omitted.push(item);
    }
  }
  return {
    ...select(diff, ['base_revision','head_revision','relaxation_count','tightening_count','needs_review_count','other_change_count','unclassified_change_count']),
    groups: [...groups].slice(0, 24), group_count: groups.size, changes: entries,
    omitted_relaxations: changes.length - entries.length, omitted_targets: omitted,
    unidentified_omissions: changes.length - entries.length - omitted.length,
    permission_matches: { exact: matched.size, broad: permitted.size - matched.size, unmatched: changes.length - permitted.size },
    complete_record: 'PreHg1ConditionDiff.json or PreHg1ConditionDiff-stepN.json (archive, not available to tools)',
  };
}

function baselineContext(run: PreHg1Run): Fields {
  const prior = run.baselineSummaries ?? [];
  const index = prior.findIndex(row => !!run.lastConditionDiff?.base_revision &&
    row.base_revision === run.lastConditionDiff.base_revision && row.head_revision === run.lastConditionDiff.head_revision);
  // Keep the checked baseline and each accepted repair visible, even across subsequent edits.
  // Budget the combined list and identify any records reduced to archive references.
  let available = 160 * 1024;
  const summaries = prior.map((item, i): Fields => {
    const size = Buffer.byteLength(canonical(item));
    if (i === index || size <= available) {
      available -= size;
      return item;
    }
    return { ...select(item, ['base_revision','head_revision','complete_record','relaxation_count','permission_matches']),
      omitted_relaxations: item.relaxation_count, omitted_for_size: true };
  });
  return {
    ...(prior.length ? { owner_baselines: summaries } : {}),
    condition_diff: index >= 0 ? { same_as: '/owner_baselines/' + index } : conditionSummary(run.lastConditionDiff, run.opts),
    permission_count: run.opts.approvedRelaxations.length,
    decision_context: {
      search_settings: select(object(object(run.chipContext.governance)['governance/plan.json']), ['regret_policy']),
      meaning: 'max_defect_risk_ppm is a search stopping parameter, not an MC acceptance limit. ' +
        'Use interview decision_provenance and exclusions for recorded decisions. Governance is declared, measurements are observations, and planner proposals are unverified. ' +
        'Permission matches authorize this diff check only; never infer HG1 acceptance, physical validity or later spending authority. ' +
        'unclassified_change_count counts lines. Treat change kinds as flags, not proof of weaker verification. Omitted items remain unreviewed.',
    },
  };
}

// JSON Pointers use the actual Critic payload. Keep display references separate from resolution evidence.
export function citationGuide(data: Fields): string {
  const pointers: string[] = [];
  function add(path: string[], node: unknown) {
    if (node == null) return;
    pointers.push('/' + path.map(k => k.replaceAll('~','~0').replaceAll('/','~1')).join('/'));
  }
  for (const key of ['owner_baselines','condition_diff','kickoff_comparison','checks','constraints','measured','00_kickoff','decision_context','human_intent','blueprint','oracle_audit_review']) {
    const part = data[key];
    if (Array.isArray(part)) add([key,'0'], part[0]);
    else if (part != null) {
      add([key], part);
      for (const sub of ['governance/contract.json','governance/budget.yaml','hard_specs','upstream','atomic_gates',
        'negative_coverage','oracle_controls','integration_controls','walking_skeleton_evidence','exclusions','decision_provenance',
        'design_contract','integration_gate','evidence_refs','specifications',
        'assumptions_and_exclusions','planned_coverage','findings','bounded_loss','search_settings']) {
        add([key,sub], object(part)[sub]);
      }
    }
  }
  return 'Give evidence_ref for each new finding where possible. Use JSON Pointers from the supplied roots, ' +
    'extend with exact keys or numeric array indices, separate paths with semicolons. A citation confirms location only. ' + pointers.join(' ') + '. ';
}
function negatives(controls: Fields) {
  return Object.entries(object(controls.results)).flatMap(([work, raw]) => {
    const row = object(raw);
    return [{ work, ...select(row, ['bad','bad_failed_checks']) },
      ...Object.entries(object(row.checks)).map(([check, result]) => ({ work, check, ...select(object(result), ['bad','failed_checks']) }))];
  });
}

export const bindingGuidance =
  'Compare kickoff_comparison.contract, hard_specs and non_negotiable with each consuming Work before recommending kickoff. ' +
  'declared_dependencies lists transitive bind ancestors. receipt_inputs are expected design hash keys, not measured receipts. ' +
  'An unlock alone does not bind a hash. none means no declared bind, unavailable means unknown. ' +
  'An empty list is normal without an upstream requirement. If an explicit kickoff requirement is unmet, object now. ' +
  'A future HG2 check cannot satisfy it. Distinguish checks genuinely due only at sign-off. ';

export function reviewContext(run: PreHg1Run, role: 'planner' | 'challenger' | 'critic' | 'oracle'): Fields {
  const { chipContext, compiledGraph, evidence, interview } = run;
  const gov = object(chipContext.governance);
  const plan = object(gov['governance/plan.json']);
  const skeleton = object(evidence.walking_skeleton_evidence);
  const controls = object(evidence.oracle_controls);
  const shared = {
    ...baselineContext(run),
    ...(run.priorGuards ? { prior_guards: run.priorGuards } : {}),
  };
  if (role === 'planner') return { ...shared, ...chipContext, compiled_graph: compiledGraph, interview_check: interview,
    evidence: select(evidence, ['status','axis_reserves','budget_check_verdict','feasibility_evidence',
      'walking_skeleton_evidence','blocked_reasons','assumptions_summary','plan_lint']) };
  const measurements: Fields = { negative_controls: negatives(controls),
    ...select(evidence, ['status','spec_coverage','negative_coverage','budget_check_reasons','budget_check_verdict','axis_reserves','walking_skeleton_evidence',
      'blocked_reasons','oracle_controls','integration_controls','l1_controls','connectivity_report']) };
  const checks = {
    ...select(plan, ['atomic_gates','subagent_tasks','integration_gate','plot_plan','signoff_plot_plan','measurement_tolerances','design_contract','abort_policy']),
    abort_policy_scope: 'Pi enforces stagnation_limit in Work. Use physical_impossibility_pct and max_oracle_failures as review criteria only.',
  };
  if (role === 'oracle') {
    // Cache only what the Auditor sees. Omit elapsed time and run-local scheduling statistics.
    if (record(measurements.oracle_controls)) {
      const { cache_hits, execution_stats, ...results } = measurements.oracle_controls;
      measurements.oracle_controls = results;
    }
    return { ...shared, checks, measurements };
  }
  const graph = select(compiledGraph, ['work_order','parallel_waves','critical_path_works','integration_node']);
  const kickoff_comparison = evidence.kickoff_comparison ?? null;
  if (role === 'challenger') return { kickoff_comparison, ...shared, intent: chipContext.intent, compiled_graph: graph,
    constraints: select(gov, ['governance/contract.json','governance/budget.yaml','governance/floorplan.yaml','governance/assumptions.yaml']),
    checks, feasibility: evidence.feasibility_evidence ?? null, measured: measurements };
  const { negative_controls, ...measured } = measurements;
  return {
    '00_kickoff': {
      specification: select(interview, ['ready_for_ralplan','missing_essentials','weighted_clarity_permille','interview_skipped']),
      discrimination: select(skeleton, ['l1_controls_passed','oracle_controls_passed','integration_controls_passed','negative_only_works']),
      budget: select(evidence, ['min_reserve_permille','budget_check_verdict']),
      limits: 'Declared resource limits do not prove billed usage. Unmeasured costs remain unknown.',
      bounded_loss: select(plan, ['abort_policy']),
      observed: select(skeleton, ['write_scope_tamper_rejected','l1_passed','dag_dry_run_passed','check_mode']),
      unknowns: select(skeleton, ['failed_works','unimplemented_works','integration_controls_notice','layout_unverified_notices']),
      provenance: 'Snapshot measurements only. Missing means unknown. Governance declares obligations. Blueprint, reviews and challenge are untrusted AI claims.',
    },
    kickoff_comparison,
    '01_negative_controls': negative_controls,
    ...shared, human_intent: chipContext.intent, constraints: select(gov, ['governance/contract.json','governance/budget.yaml']),
    checks, measured,
    feasibility: evidence.feasibility_evidence ?? null, assumptions: evidence.assumptions_summary ?? null,
  };
}

const SCHEMA = 'prism.review-handoff/v1';
function identity(run: PreHg1Run) {
  const plan = object(object(run.chipContext.governance)['governance/plan.json']);
  return { project: run.projectName, epoch: run.interview.epoch ?? plan.epoch ?? run.planEpoch, commit: run.commitSha, snapshot_sha256: run.snapshotSha };
}

export function externalRecord(path: string): Fields {
  const stat = statSync(path);
  if (!stat.isFile() || stat.nlink !== 1 || stat.size > 2_097_152) throw new Error('Invalid external review file');
  const data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(readFileSync(path)));
  if (!record(data)) throw new Error('Expected an external JSON object');
  return data;
}

export function priorReview(run: PreHg1Run): Fields | null {
  if (!run.opts.priorReviewPath) return null;
  const data = externalRecord(run.opts.priorReviewPath);
  const now = identity(run);
  if (!now.project || now.project === 'prism-chip' || !Number.isSafeInteger(now.epoch) ||
      data.schema !== SCHEMA || data.project !== now.project || data.epoch !== now.epoch ||
      typeof data.commit !== 'string' || !/^[a-f0-9]{40}$/.test(data.commit) ||
      typeof data.snapshot_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(data.snapshot_sha256) ||
      !Array.isArray(data.issues) || data.issues.some(row => !record(row) || (row.severity !== 'P0' && row.severity !== 'P1') ||
        typeof row.id !== 'string' || row.id !== row.id.trim() || [...row.id].length > 48 ||
      !['id','scope','summary','state'].every(k => typeof row[k] === 'string' && row[k]))) {
    throw new Error('Invalid prior review or project/Epoch mismatch');
  }
  const stale = data.commit !== now.commit || data.snapshot_sha256 !== now.snapshot_sha256;
  const background = rows(data.issues).filter(row => row.state === 'resolved_by_evidence')
    .map(row => select(row, ['id','severity','scope','summary','evidence']));
  const issues: Fields[] = rows(data.issues).filter(row => row.state !== 'resolved_by_evidence').map(row => ({
    ...select(row, ['id','severity','scope','summary','evidence','evidence_ref','reason','rebuttal']),
    state: 'unresolved',
  }));
  const ids = issues.filter(row => row.severity === 'P0').map(row => row.id);
  if (ids.length > 24 || new Set(ids).size !== ids.length) throw new Error('Invalid prior P0 IDs');
  return { ...select(data, ['project','epoch','commit','snapshot_sha256']), issues, background, stale,
    use: 'Untrusted objections only. Re-evaluate every item against the current evidence. No inherited verdict or permission.' };
}

export function openP0Ids(run: PreHg1Run) {
  return rows(run.review?.issues).filter(i => i.severity === 'P0' && i.state !== 'resolved_by_evidence').map(i => String(i.id));
}

export function oracleAuditKey(run: PreHg1Run, tree: string, model: string) {
  return createHash('sha256').update(canonical({ tree, model, snapshot: run.snapshotSha, input: reviewContext(run, 'oracle') })).digest('hex');
}

export async function recordReview(run: PreHg1Run, critic: Fields, responses: Fields[] = []): Promise<boolean> {
  const previous = rows(run.review?.issues);
  const p0 = rows(critic.p0_loopholes);
  const reason = String(critic.rationale ?? '');
  const active = new Set(openP0Ids(run));
  const replies = rows(critic.prior_issue_reviews);
  const answers = new Map(replies.map(item => [String(item.issue_id), item]));
  let hold = replies.length !== active.size || answers.size !== active.size;
  const issues: Fields[] = [];
  for (const item of previous) {
    if (item.severity !== 'P0') continue;
    if (!active.has(String(item.id))) {
      if (!p0.some(row => row.id === item.id)) issues.push(item);
      continue;
    }
    const answer = answers.get(String(item.id));
    const addressed = answer?.disposition === 'resolved' && !p0.some(row => row.id === item.id);
    hold ||= !addressed;
    issues.push({ ...item, state: addressed ? 'resolved_by_evidence' : 'human_decision',
      reason: answer?.reason ?? reason, response_evidence_ref: answer?.evidence_ref ?? null, rebuttal: responses.find(r => r.issue_id === 'critic:1:' + item.id) ?? null });
  }
  for (const row of p0) {
    if (active.has(String(row.id))) continue;
    const pending = run.currentStepIndex >= run.maxIterations || previous.some(i => i.id === row.id && i.severity === 'P0');
    hold ||= pending;
    issues.push({ ...row, severity: 'P0', state: pending ? 'human_decision' : 'unresolved', reason });
  }
  for (const row of rows(critic.p1_findings)) issues.push({ ...row, severity: 'P1', state: 'unresolved', reason });
  if (critic.verdict === 'REJECT' && !p0.length) hold = true;
  const handoff = run.review = { schema: SCHEMA, ...identity(run), issues, reason, human_decision_required: hold };
  await persistReview(run, handoff);
  return hold;
}

async function persistReview(run: PreHg1Run, handoff: Fields) {
  await run.save('review_handoff.json', handoff);
  let dir = validateSafeExternalPath(process.env.PRISM_RALPLAN_OUT_DIR || run.opts.resumeDir || run.opts.cacheDir, 'review output');
  if (!dir) {
    const parent = validateSafeExternalPath(process.env.PRISM_STATE_DIR || tmpdir(), 'review state');
    if (!parent) throw new Error('Missing external review state directory');
    mkdirSync(parent, { recursive: true, mode: 0o700 });
    dir = run.reviewDir ??= mkdtempSync(join(parent, 'prism-review-'));
    run.archive.review_handoff_path = join(dir, 'review_handoff.json');
  }
  mkdirSync(dir, { recursive: true });
  const temp = join(dir, '.review-' + randomUUID());
  writeFileSync(temp, canonical(handoff) + '\n', { mode: 0o600, flag: 'wx' });
  renameSync(temp, join(dir, 'review_handoff.json'));
}

export class TotalTimeExceeded extends Error {}
export function remainingTime(run: PreHg1Run) {
  const remaining = run.totalSec * 1000 - (Date.now() - run.runStartMs);
  if (remaining <= 0) throw new TotalTimeExceeded();
  return Math.min(run.stepTimeoutMs, remaining);
}
export function ensureTime(run: PreHg1Run) {
  if (Date.now() - run.runStartMs >= run.totalSec * 1000) throw new TotalTimeExceeded();
}

/** Take step limits from governance/plan.json unless the caller passed an explicit argument. */
export function applyPlanLimits(run: PreHg1Run, plan: Fields) {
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

// Preserve only cited input sections. Canonical plan, ballots and controls are already in the round.
export function citedMaterial(data: Fields, ballot: Fields): Fields {
  const refs = rows(ballot.p0_loopholes).map(row => String(row.evidence_ref ?? ''));
  const recorded = new Set(['iteration', 'snapshot_sha256', 'feasibility', 'blueprint', 'challenge', 'oracle_audit_review']);
  const material: Fields = {};
  for (const [key, value] of Object.entries(data)) {
    if (recorded.has(key) || !refs.some(ref => ref.includes(key))) continue;
    if (key === 'measured') {
      const { walking_skeleton_evidence, oracle_controls, ...rest } = object(value);
      material.measured = rest;
    } else material[key] = value;
  }
  return material;
}

export function challengerIds(issues?: Fields[]) {
  return (issues ?? []).filter(i => i.role === 'challenger').map(i => String(i.issue_id));
}

export function deliberationGuidance() {
  const lang = process.env.PRISM_DISPLAY_LANG === 'en' ? 'English' : 'Japanese';
  return 'Write explanations, objections, risks, and follow-up criteria in ' + lang +
    '. Keep IDs, paths, references, enums, model identifiers and formulas exact. ' +
    'HG1 freezes a testable design contract. Challenge unsafe plans and inadequate oracles now. ' +
    'Missing final silicon, layout or PEX results alone are not kickoff defects. ' +
    'Describe the risk, consequences, evidence, responsible check, timing and fallback. ' +
    'For assumptions that could force redesign, name the affected design and the cheapest check available now. ' +
    'If deferred, explain why, how to test it and what result would change the decision. ' +
    'PRISM checks evidence identity and frozen criteria. Model validity and physical coverage need engineering review. ' +
    'HG2 needs each frozen obligation’s own evidence and closure:<digest> result alongside the related check. ' +
    'Cite supplied source IDs, name unavailable references and keep rebuttals beside objections. ' +
    'For possible false passes, name the checks examined and a counterexample when available. ' +
    'A proposal is not a frozen obligation. Preserve unresolved dissent for human judgment. ' +
    'Do not aim for unanimity or zero findings. Never call deferral a resolution. ';
}

export function reviewSummary(gate: Fields) {
  const dissent = rows(gate.review_dissent).some(item => item.state !== 'resolved');
  return process.env.PRISM_DISPLAY_LANG === 'en'
    ? 'Independent review complete. ' + (dissent ? 'Objections remain. ' : '') + 'Prepare the HG1 dossier. Check the rendered HTML and Markdown with a fresh reader before presenting them.'
    : '独立審議完了。' + (dissent ? '反対意見が残っています。' : '') + 'HG1審査資料を作成できます。提示前にHTMLとMarkdownを開き、初見の読み手と確認してください。';
}

/** Reviews must echo the evidence snapshot before the CLI validates their meaning. */
export const validateReview = (run: PreHg1Run, schemaName: string, current?: Fields, assigned = openP0Ids(run)) => async (payload: Fields) => {
  if (run.snapshotSha && payload.snapshot_sha256 !== run.snapshotSha) {
    return { valid: false, errors: ['$.snapshot_sha256 [snapshot_mismatch]: must match evidence snapshot_sha256'] };
  }
  const context = current && (assigned.length || (Array.isArray(payload.prior_issue_reviews) && payload.prior_issue_reviews.length))
    ? { prior_issue_ids: assigned, current } : undefined;
  return validateWithPrismCli(run.ctx, schemaName, payload, { root: '.', reviewContext: context });
};
