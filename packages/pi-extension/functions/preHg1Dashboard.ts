import type { JsonValue } from 'pi-extensible-workflows/types';
import { record } from './analysis.ts';

export type BlockedReason = {
  code: string;
  target: string;
  node: string;
  actual: string;
  threshold: string;
  next_action: string;
  owner: 'ai' | 'human';
};

export type StageStatus = 'not_run' | 'running' | 'revised' | 'stopped' | 'done' | 'skipped';

export type PipelineStage = {
  id: string;
  label: string;
  optional?: boolean;
  required?: boolean;
  status: StageStatus;
  detail?: string;
  elapsed_s?: number;
  started_at_ms?: number;
  timeout_ms?: number;
  repair_retries?: number;
};

export type ActiveRoleState = {
  role: string;
  role_label: string;
  model: string;
  vendor: string;
  iteration: number;
  started_at_ms: number;
  timeout_ms: number;
  repair_retries: number;
};

export type IterationView = {
  iteration: number;
  status: 'RUNNING' | 'CONSENSUS' | 'REVISED' | 'REJECTED' | 'STOPPED';
  planner?: Record<string, JsonValue>;
  challenger?: Record<string, JsonValue>;
  critic?: Record<string, JsonValue>;
};

export const ROLE_TIMEOUT_MS = 600_000;

export function formatBlockedSummary(header: string, reasons: BlockedReason[]): string {
  const lines = [header];
  reasons.forEach((r, idx) => {
    const vals = r.actual ? `${r.actual}${r.threshold ? `（${r.threshold}）` : ''}` : r.code;
    lines.push(`  ${idx + 1}. ${r.target}：${vals}`);
    if (r.next_action) lines.push(`     → ${r.next_action}`);
  });
  lines.push('詳しく見る： /prism-dashboard');
  return lines.join('\n');
}

export function extractBlockedReasons(raw: unknown): BlockedReason[] {
  if (!Array.isArray(raw)) return [];
  const out: BlockedReason[] = [];
  for (const item of raw.slice(0, 16)) {
    if (!record(item) || typeof item.code !== 'string') continue;
    out.push({
      code: item.code.slice(0, 48),
      target: typeof item.target === 'string' ? item.target.slice(0, 64) : 'Top',
      node: typeof item.node === 'string' ? item.node.slice(0, 48) : '',
      actual: typeof item.actual === 'string' ? item.actual.slice(0, 120) : '',
      threshold: typeof item.threshold === 'string' ? item.threshold.slice(0, 120) : '',
      next_action: typeof item.next_action === 'string' ? item.next_action.slice(0, 220) : '',
      owner: item.owner === 'human' ? 'human' : 'ai',
    });
  }
  return out;
}

export function parseVendorFromModel(modelStr: string): string {
  const raw = modelStr.trim();
  if (!raw) return 'unassigned';
  const provider = raw.includes('/') ? raw.split('/')[0] : raw;
  const low = provider.toLowerCase();
  if (low.includes('google') || low.includes('gemini')) return 'google';
  if (low.includes('openai') || low.includes('codex') || low.includes('gpt')) return 'openai';
  if (low.includes('anthropic') || low.includes('claude')) return 'anthropic';
  return provider.slice(0, 24);
}

export function buildRoleModels(chipContext: Record<string, JsonValue>): {
  architectModel: string;
  architectModelAlias: string;
  architectVendor: string;
  reviewerModel: string;
  reviewerModelAlias: string;
  reviewerVendor: string;
  roleModelsDoc: Record<string, JsonValue>;
} {
  const gov = record(chipContext.governance) ? chipContext.governance : null;
  const prismCfg = gov && record(gov['prism.json']) ? gov['prism.json'] : null;
  const models = prismCfg && record(prismCfg.models) ? prismCfg.models : null;
  const archRaw = models && typeof models['prism-architect'] === 'string' ? models['prism-architect'] : '';
  const revRaw = models && typeof models['prism-reviewer'] === 'string' ? models['prism-reviewer'] : '';
  const archModel = archRaw.split(':')[0] || '';
  const revModel = revRaw.split(':')[0] || '';
  const archVendor = parseVendorFromModel(archModel);
  const revVendor = parseVendorFromModel(revModel);
  const warnings: string[] = [];
  if (!archModel) warnings.push('計画役・反論役（prism-architect）のモデルが未割当です');
  if (!revModel) warnings.push('監査役（prism-reviewer）のモデルが未割当です');
  if (archModel && revModel && archVendor === revVendor) {
    warnings.push(`計画役（${archVendor}）と監査役（${revVendor}）が同一ベンダーです`);
  }
  const roles: JsonValue[] = [
    {
      id: 'planner',
      label: '計画役',
      model: archModel,
      vendor: archVendor,
      configured: Boolean(archModel),
      ...(!archModel ? { warning: 'モデル未割当' } : {}),
    },
    {
      id: 'challenger',
      label: '反論役',
      model: archModel,
      vendor: archVendor,
      configured: Boolean(archModel),
      ...(!archModel ? { warning: 'モデル未割当' } : {}),
    },
    {
      id: 'critic',
      label: '監査役（別ベンダー）',
      model: revModel,
      vendor: revVendor,
      configured: Boolean(revModel),
      ...(!revModel ? { warning: 'モデル未割当' } : {}),
    },
  ];
  return {
    architectModel: archModel,
    architectModelAlias: archRaw,
    architectVendor: archVendor,
    reviewerModel: revModel,
    reviewerModelAlias: revRaw,
    reviewerVendor: revVendor,
    roleModelsDoc: {
      roles,
      same_planner_challenger_model: Boolean(archModel),
      warnings,
    },
  };
}

export function parseBudgetChartsFromYaml(yamlText: string): JsonValue[] {
  const totals: Record<string, number> = {};
  const allocSums: Record<string, number> = {};
  let section = '';
  let inWork = false;
  for (const rawLine of yamlText.split(/\r?\n/)) {
    const line = rawLine.replace(/#.*$/, '');
    if (!line.trim()) continue;
    const indent = line.length - line.trimStart().length;
    const trimmed = line.trim();
    if (indent === 0 && trimmed.endsWith(':')) {
      section = trimmed.slice(0, -1).trim();
      inWork = false;
      continue;
    }
    const kv = /^([A-Za-z0-9_]+)\s*:\s*([0-9]+)\s*$/.exec(trimmed);
    if (section === 'total' && kv && indent >= 2) {
      totals[kv[1]] = Number(kv[2]);
    } else if (section === 'allocations') {
      if (indent === 2 && trimmed.endsWith(':')) {
        inWork = true;
      } else if (inWork && indent >= 4 && kv) {
        allocSums[kv[1]] = (allocSums[kv[1]] ?? 0) + Number(kv[2]);
      }
    }
  }
  const rows: JsonValue[] = [];
  for (const metric of Object.keys(totals).sort()) {
    const cap = totals[metric];
    if (!Number.isSafeInteger(cap) || cap < 0) continue;
    const used = metric in allocSums ? allocSums[metric] : null;
    rows.push({ metric: metric.slice(0, 40), value: used, limit: cap });
  }
  return rows.length > 0 ? [{ label: 'Budget Envelope', rows }] : [];
}

export function buildChartsFromEvidence(evidence: Record<string, JsonValue>, fallbackCharts: JsonValue[]): JsonValue[] {
  const axisReserves = Array.isArray(evidence.axis_reserves) ? evidence.axis_reserves.filter(record) : [];
  if (axisReserves.length === 0) return fallbackCharts;
  const rows: JsonValue[] = [];
  for (const ar of axisReserves) {
    const axis = typeof ar.axis === 'string' ? ar.axis : '';
    const total = typeof ar.total === 'number' && Number.isSafeInteger(ar.total) ? ar.total : null;
    const used = typeof ar.used === 'number' && Number.isSafeInteger(ar.used) ? ar.used : null;
    if (axis && total !== null && total >= 0) {
      rows.push({ metric: axis.slice(0, 40), value: used, limit: total });
    }
  }
  return rows.length > 0 ? [{ label: 'Chip Budget', rows }] : fallbackCharts;
}

export function buildInterviewDetail(interview: Record<string, JsonValue>, skipped: boolean): Record<string, JsonValue> {
  const ready = interview.ready_for_ralplan === true;
  const clarPm = !skipped && typeof interview.weighted_clarity_permille === 'number'
    ? interview.weighted_clarity_permille
    : null;
  const rawSb = record(interview.scored_by) ? interview.scored_by : null;
  const scoredBy = rawSb
    ? {
        role: typeof rawSb.role === 'string' ? rawSb.role.slice(0, 40) : 'unspecified',
        agent: typeof rawSb.agent === 'string' ? rawSb.agent.slice(0, 64) : 'unspecified',
        independent: rawSb.independent === true,
      }
    : null;
  const dimensions: JsonValue[] = [];
  if (record(interview.dimension_scores)) {
    for (const [dimId, raw] of Object.entries(interview.dimension_scores).slice(0, 8)) {
      if (!record(raw)) continue;
      const effPm = typeof raw.effective_clarity_permille === 'number'
        ? raw.effective_clarity_permille
        : (typeof raw.clarity_permille === 'number' ? raw.clarity_permille : 0);
      const openQ = typeof raw.open_question_count === 'number'
        ? raw.open_question_count
        : (typeof raw.open_questions_count === 'number' ? raw.open_questions_count : 0);
      dimensions.push({
        id: dimId.slice(0, 40),
        label: typeof raw.label === 'string' ? raw.label.slice(0, 48) : dimId.slice(0, 48),
        clarity_permille: effPm,
        open_questions: openQ,
      });
    }
  } else {
    const dimsRaw = Array.isArray(interview.dimensions) ? interview.dimensions : [];
    for (const d of dimsRaw.slice(0, 8)) {
      if (!record(d) || typeof d.dimension !== 'string') continue;
      dimensions.push({
        id: d.dimension.slice(0, 40),
        label: typeof d.label === 'string' ? d.label.slice(0, 48) : d.dimension.slice(0, 48),
        clarity_permille: typeof d.clarity_permille === 'number' ? d.clarity_permille : 0,
        open_questions: typeof d.open_questions_count === 'number' ? d.open_questions_count : 0,
      });
    }
  }
  const nqRaw = record(interview.next_question) ? interview.next_question : null;
  const nextQuestion = nqRaw && typeof nqRaw.question === 'string'
    ? {
        dimension: typeof nqRaw.dimension === 'string' ? nqRaw.dimension.slice(0, 48) : '',
        question: nqRaw.question.slice(0, 240),
      }
    : null;
  const missingEss = Array.isArray(interview.missing_essentials) ? interview.missing_essentials.filter(record) : [];
  const missingFields = new Set(missingEss.map(m => String(m.field ?? '')));
  const essentialDefs: Array<[string, string]> = [
    ['pdk', '対象 PDK / プロセス'],
    ['tile_boundary', 'タイル・面積境界'],
    ['must_specs', '必須仕様（Hard Spec / must）'],
    ['spend_cap', '支出・計算資源の上限'],
    ['pvt_conditions', 'PVT コーナー・検証条件'],
    ['interface_tradeoff', 'インターフェース・トレードオフ方針'],
  ];
  const essentials: JsonValue[] = skipped
    ? essentialDefs.map(([field, label]) => {
        const miss = missingEss.find(m => String(m.field ?? '') === field);
        return {
          field,
          label,
          ok: !missingFields.has(field),
          detail: miss && typeof miss.next_action === 'string' ? miss.next_action.slice(0, 120) : '確認済',
        };
      })
    : [];
  return {
    skipped,
    ready_for_ralplan: ready,
    clarity_permille: clarPm,
    scored_by: scoredBy,
    dimensions,
    next_question: nextQuestion,
    essentials,
  };
}

export function summarizePlannerForDashboard(
  blueprint: Record<string, JsonValue>,
  model: string,
  vendor: string,
  elapsedS: number,
  repairRetries: number,
): Record<string, JsonValue> {
  const opts = Array.isArray(blueprint.options) ? blueprint.options.filter(record) : [];
  const adr = record(blueprint.adr) ? blueprint.adr : null;
  const selectedId =
    (adr && typeof adr.selected_option === 'string' && adr.selected_option) ||
    (typeof blueprint.selected_option === 'string' && blueprint.selected_option) ||
    '';
  let adoptedId = selectedId;
  let adoptedReason =
    (adr && typeof adr.why_chosen === 'string' && adr.why_chosen) ||
    (adr && typeof adr.rationale === 'string' && adr.rationale) ||
    '';
  const ruledOut: JsonValue[] = [];
  for (const opt of opts.slice(0, 8)) {
    const oid = String(opt.option_id ?? opt.id ?? opt.name ?? '').slice(0, 48);
    const st = typeof opt.status === 'string' ? opt.status.toUpperCase() : '';
    const chosen = st === 'SELECTED' || opt.selected === true || (selectedId !== '' && oid === selectedId);
    if (chosen) {
      adoptedId = oid || adoptedId;
      if (!adoptedReason) {
        adoptedReason = String(opt.rationale ?? opt.summary ?? opt.tradeoffs ?? '').slice(0, 220);
      }
    } else if (oid) {
      ruledOut.push({
        id: oid,
        reason: String(opt.rejection_reason ?? opt.rationale ?? opt.tradeoffs ?? opt.summary ?? '不採用').slice(0, 200),
      });
    }
  }
  const assumptions: string[] = [];
  for (const key of ['assumptions_and_exclusions', 'assumptions', 'boundary_assumptions']) {
    const arr = blueprint[key];
    if (!Array.isArray(arr)) continue;
    for (const a of arr.slice(0, 12)) {
      if (assumptions.length >= 12) break;
      if (typeof a === 'string') assumptions.push(a.slice(0, 220));
      else if (record(a)) {
        const parts = [
          a.id ? `[${String(a.id)}]` : '',
          a.scope ? `${String(a.scope)}:` : '',
          String(a.summary ?? a.statement ?? a.description ?? a.assumption ?? a.text ?? ''),
          a.source ? `(出典: ${String(a.source)})` : '',
        ].filter(Boolean);
        if (parts.length > 0) assumptions.push(parts.join(' ').slice(0, 220));
      }
    }
  }
  const preMortem: JsonValue[] = [];
  if (Array.isArray(blueprint.pre_mortem)) {
    for (const pm of blueprint.pre_mortem.slice(0, 8)) {
      if (!record(pm)) continue;
      let refStr = '';
      const rawRef = pm.mitigation_ref ?? pm.verification_ref;
      if (typeof rawRef === 'string') {
        refStr = rawRef;
      } else if (record(rawRef)) {
        refStr = [rawRef.kind, rawRef.work, rawRef.target].filter(Boolean).map(String).join(':');
      }
      preMortem.push({
        id: String(pm.id ?? '').slice(0, 32),
        scenario: String(pm.scenario ?? pm.failure_mode ?? pm.risk ?? '').slice(0, 200),
        mitigation_ref: refStr.slice(0, 80),
      });
    }
  }
  return {
    model,
    vendor,
    elapsed_s: elapsedS,
    repair_retries: repairRetries,
    adopted_option: adoptedId.slice(0, 48),
    adopted_reason: adoptedReason.slice(0, 220),
    ruled_out: ruledOut,
    assumptions,
    pre_mortem: preMortem,
  };
}

export function summarizeChallengerForDashboard(
  challenge: Record<string, JsonValue>,
  model: string,
  vendor: string,
  elapsedS: number,
  repairRetries: number,
): Record<string, JsonValue> {
  const concerns: string[] = [];
  for (const key of ['concerns', 'findings', 'weaknesses', 'objections', 'issues']) {
    const arr = challenge[key];
    if (!Array.isArray(arr)) continue;
    for (const item of arr.slice(0, 12)) {
      if (typeof item === 'string') concerns.push(item.slice(0, 220));
      else if (record(item)) {
        const txt = String(item.description ?? item.detail ?? item.summary ?? item.issue ?? item.id ?? '');
        if (txt) concerns.push(txt.slice(0, 220));
      }
    }
  }
  return {
    model,
    vendor,
    verdict: String(challenge.verdict ?? '').slice(0, 32),
    elapsed_s: elapsedS,
    repair_retries: repairRetries,
    requires_repo_edit: challenge.requires_repo_edit === true,
    concerns: concerns.slice(0, 12),
    rationale: String(challenge.rationale ?? challenge.summary ?? '').slice(0, 240),
  };
}

export function summarizeCriticForDashboard(
  critic: Record<string, JsonValue>,
  model: string,
  vendor: string,
  elapsedS: number,
  repairRetries: number,
): Record<string, JsonValue> {
  const toStrings = (arr: unknown): string[] => {
    if (!Array.isArray(arr)) return [];
    const out: string[] = [];
    for (const item of arr.slice(0, 12)) {
      if (typeof item === 'string') out.push(item.slice(0, 220));
      else if (record(item)) {
        const txt = String(item.description ?? item.detail ?? item.summary ?? item.finding ?? item.id ?? '');
        if (txt) out.push(txt.slice(0, 220));
      }
    }
    return out;
  };
  return {
    model: (typeof critic.model === 'string' && critic.model ? critic.model : model).slice(0, 64),
    vendor,
    verdict: String(critic.verdict ?? '').slice(0, 32),
    elapsed_s: elapsedS,
    repair_retries: repairRetries,
    requires_repo_edit: critic.requires_repo_edit === true,
    p0_loopholes: toStrings(critic.p0_loopholes),
    p1_findings: toStrings(critic.p1_findings),
    rationale: String(critic.rationale ?? critic.summary ?? '').slice(0, 240),
  };
}

