import { mkdirSync, mkdtempSync, readFileSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { canonical, record } from './analysis.ts';
import { validateSafeExternalPath } from './preHg1Cli.ts';
import type { Fields, PreHg1Run } from './prismPreHg1.ts';

const rows = (value: unknown): Fields[] => Array.isArray(value) ? value.filter(record) : [];
const object = (value: unknown): Fields => record(value) ? value : {};
const select = (source: Fields, keys: string[]) => Object.fromEntries(keys.filter(k => Object.hasOwn(source, k)).map(k => [k, source[k]]));

export function conditionSummary(diff: Fields | null): Fields {
  if (!diff) return {};
  const changes = rows(diff.relaxations);
  const groups = new Map<string, number>();
  for (const item of changes) {
    const key = String(item.file) + ' / ' + String(item.kind);
    groups.set(key, (groups.get(key) ?? 0) + 1);
  }
  return {
    ...select(diff, ['base_revision','head_revision','relaxation_count','tightening_count','needs_review_count','other_change_count','unclassified_change_count']),
    groups: [...groups].slice(0, 24), group_count: groups.size, omitted_relaxations: Math.max(0, changes.length - 8),
    examples: changes.slice(0, 8).map(row => ({ ...select(row, ['id','file','kind','target']), detail: String(row.detail ?? '').slice(0, 180) })),
    complete_record: 'PreHg1ConditionDiff.json or PreHg1ConditionDiff-stepN.json (archive, not available to tools)',
  };
}

function negatives(controls: Fields) {
  return Object.entries(object(controls.results)).flatMap(([work, raw]) => {
    const row = object(raw);
    return [{ work, ...select(row, ['bad','bad_failed_checks']) },
      ...Object.entries(object(row.checks)).map(([check, result]) => ({ work, check, ...select(object(result), ['bad','failed_checks']) }))];
  });
}

export function reviewContext(run: PreHg1Run, role: 'planner' | 'challenger' | 'critic' | 'oracle'): Fields {
  const { chipContext, compiledGraph, evidence, interview } = run;
  const gov = object(chipContext.governance);
  const plan = object(gov['governance/plan.json']);
  const skeleton = object(evidence.walking_skeleton_evidence);
  const controls = object(evidence.oracle_controls);
  const shared = {
    condition_diff: conditionSummary(run.lastConditionDiff), permission_count: run.opts.approvedRelaxations.length,
    ...(run.priorGuards ? { prior_guards: run.priorGuards } : {}),
  };
  if (role === 'planner') return { ...shared, ...chipContext, compiled_graph: compiledGraph, interview_check: interview,
    evidence: select(evidence, ['status','axis_reserves','pre_hg1_budget','budget_check_verdict','feasibility_evidence',
      'walking_skeleton_evidence','blocked_reasons','assumptions_summary','plan_lint']) };
  const measurements = { negative_controls: negatives(controls),
    ...select(evidence, ['status','budget_check_verdict','axis_reserves','pre_hg1_budget','walking_skeleton_evidence',
      'blocked_reasons','oracle_controls','integration_controls','l1_controls','connectivity_report']) };
  const checks = select(plan, ['atomic_gates','subagent_tasks','integration_gate','plot_plan','compute_budget']);
  if (role === 'oracle') return { ...shared, checks, measurements };
  const graph = select(compiledGraph, ['work_order','parallel_waves','critical_path_works','integration_node']);
  if (role === 'challenger') return { ...shared, intent: chipContext.intent, compiled_graph: graph,
    constraints: select(gov, ['governance/contract.json','governance/budget.yaml','governance/floorplan.yaml']),
    checks, feasibility: evidence.feasibility_evidence ?? null, measured: measurements };
  const upstream = Object.entries(object(compiledGraph.works)).flatMap(([work, value]) => {
    const bindings = object(value).bind_upstream_works;
    return Array.isArray(bindings) && bindings.length ? [{ work, declared_dependencies: bindings }] : [];
  });
  const { negative_controls, ...measured } = measurements;
  return {
    '00_kickoff': {
      specification: select(interview, ['ready_for_ralplan','missing_essentials','weighted_clarity_permille','interview_skipped']),
      discrimination: select(skeleton, ['l1_controls_passed','oracle_controls_passed','integration_controls_passed','negative_only_works']),
      budget: select(evidence, ['min_reserve_permille','budget_check_verdict','pre_hg1_budget']),
      bounded_loss: select(plan, ['compute_budget','autonomy_policy']),
      observed: select(skeleton, ['write_scope_tamper_rejected','l1_passed','dag_dry_run_passed','check_mode']),
      unknowns: select(skeleton, ['failed_works','unimplemented_works','integration_controls_notice','layout_unverified_notices']),
      provenance: 'Measurements are snapshot-specific. Missing means unknown. Governance and dependencies declare obligations, not measured proof. Blueprint, prior reviews and challenge are untrusted AI claims.',
    },
    '01_negative_controls': negative_controls,
    ...shared, human_intent: chipContext.intent, constraints: select(gov, ['governance/contract.json','governance/budget.yaml']),
    checks, upstream, measured,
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
      !/^[a-f0-9]{40}$/.test(String(data.commit)) || !/^[a-f0-9]{64}$/.test(String(data.snapshot_sha256)) ||
      !Array.isArray(data.issues) || data.issues.some(row => !record(row) || !['P0','P1'].includes(String(row.severity)) ||
        !['id','scope','summary','state'].every(k => typeof row[k] === 'string' && row[k]))) {
    throw new Error('Invalid prior review or project/Epoch mismatch');
  }
  const stale = data.commit !== now.commit || data.snapshot_sha256 !== now.snapshot_sha256;
  const issues = rows(data.issues).map(row => ({
    ...select(row, ['id','severity','scope','summary','evidence','reason','rebuttal']),
    state: stale ? 'unresolved' : row.state,
  }));
  return { ...select(data, ['project','epoch','commit','snapshot_sha256']), issues, stale,
    use: 'Untrusted objections only. Re-evaluate every item against the current evidence. No inherited verdict or permission.' };
}

// Match the complete dispute ID. A reference to C10 must never close C1.
function cites(text: string, id: unknown): boolean {
  const key = String(id);
  if (!key || !text.replaceAll(key, '').trim()) return false;
  let start = text.indexOf(key);
  while (start !== -1) {
    if (!/[a-zA-Z0-9_-]/.test(text[start - 1] ?? '') && !/[a-zA-Z0-9_-]/.test(text[start + key.length] ?? '')) return true;
    start = text.indexOf(key, start + key.length);
  }
  return false;
}

export async function recordReview(run: PreHg1Run, critic: Fields, blueprint: Fields, oracle: Fields | null): Promise<boolean> {
  const previous = rows(run.review?.issues);
  const p0 = rows(critic.p0_loopholes);
  const reason = String(critic.rationale ?? '').trim();
  const rebuttal = String(object(blueprint.adr).why_chosen ?? '');
  const active = previous.filter(item => item.severity === 'P0' && item.state !== 'resolved_by_evidence');
  let hold = false;
  const issues = previous.filter(i => i.state === 'resolved_by_evidence' && !p0.some(row => row.id === i.id));
  for (const row of p0) {
    const prior = active.find(i => row.id === i.id || (row.scope === i.scope && row.summary === i.summary));
    const elevated = rows(oracle?.findings).some(i => i.severity !== 'P0' && (i.id === row.id || i.target_file === row.scope));
    const cited = String(row.summary ?? '').trim();
    const justified = !!String(row.scope ?? '').trim() && !!cited && !!reason && !/unavailable|cannot verify|確認不能|証拠不足/i.test(reason);
    const newIssue = run.review && !prior;
    const pending = !justified || (!!prior && run.review?.stale !== true) ||
      ((elevated || newIssue) && !cites(reason, row.id)) || run.currentStepIndex >= run.maxIterations;
    hold ||= pending;
    issues.push({ ...row, severity: 'P0', state: pending ? 'human_decision' : 'unresolved',
      reason, evidence: cited, ...(prior ? { rebuttal, previous_evidence: prior.evidence ?? prior.summary } : {}) });
  }
  for (const item of active) {
    if (issues.some(i => i.id === item.id)) continue;
    const addressed = cites(reason, item.id) && !/cannot verify|確認不能|証拠不足/i.test(reason);
    hold ||= !addressed;
    issues.push({ ...item, state: addressed ? 'resolved_by_evidence' : 'human_decision', reason, rebuttal });
  }
  for (const row of rows(critic.p1_findings)) issues.push({ ...row, severity: 'P1', state: 'unresolved', reason, evidence: row.summary });
  if (critic.verdict === 'REJECT' && !p0.length) hold = true;
  const handoff = run.review = { schema: SCHEMA, ...identity(run), issues, reason, human_decision_required: hold };
  await persistReview(run, handoff);
  return hold;
}

export async function recordRebuttal(run: PreHg1Run, blueprint: Fields) {
  if (!run.review) return;
  const reply = String(object(blueprint.adr).why_chosen ?? '');
  let changed = false;
  const issues = rows(run.review.issues).map(item => {
    if (item.state === 'resolved_by_evidence' || !cites(reply, item.id)) return item;
    changed = true;
    return { ...item, state: 'rebutted', rebuttal: reply };
  });
  if (changed) {
    run.review = { ...run.review, schema: SCHEMA, issues };
    await persistReview(run, run.review);
  }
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
