import type { JsonValue } from 'pi-extensible-workflows/types';
import { record } from './analysis.ts';
import type { PreHg1Run } from './prismPreHg1.ts';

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

export function formatBlockedSummary(header: string, reasons: BlockedReason[], coverage?: unknown): string {
  const preview = record(coverage)
    ? ` 仕様の検証先（参考） 必須 ${coverage.bound_hard_specs}/${coverage.hard_specs}、目標 ${coverage.bound_target_specs}/${coverage.target_specs}`
    : '';
  const lines = [header + preview];
  reasons.slice(0, 16).forEach((r, idx) => {
    const vals = r.actual ? `${r.actual}${r.threshold ? `（${r.threshold}）` : ''}` : r.code;
    lines.push(`  ${idx + 1}. [${r.owner === 'human' ? '人間判断' : 'AI 対応'}] ${r.target} · ${r.code} · ${vals}`);
    if (r.next_action) lines.push(`     → ${r.next_action}`);
  });
  if (reasons.length > 16) lines.push(`全 ${reasons.length} 件。残りは ralplan-evidence の blocked_reasons を確認してください`);
  lines.push('詳しく見る： /prism-dashboard');
  return lines.join('\n');
}

export function extractBlockedReasons(raw: unknown): BlockedReason[] {
  if (!Array.isArray(raw)) return [];
  const out: BlockedReason[] = [];
  for (const item of raw) {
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

const OPENROUTER_VENDORS: Record<string, string> = {
  openai: 'openai',
  anthropic: 'anthropic',
  google: 'google',
  deepseek: 'deepseek',
  minimax: 'minimax',
  qwen: 'qwen',
  'x-ai': 'xai',
  'meta-llama': 'meta',
  mistralai: 'mistral',
};

const THINKING_LEVELS = new Set(['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']);
const FLOATING_MODEL_RE = /(?:^|[-_./:])(latest|auto|default|free|beta)$/i;
const DIRECT_PROVIDER_FAMILIES: ReadonlyArray<readonly [ReadonlySet<string>, readonly string[], string]> = [
  [new Set(['openai', 'openai-codex', 'azure-openai-responses']), ['gpt-', 'o1', 'o3', 'o4'], 'openai'],
  [new Set(['anthropic']), ['claude-'], 'anthropic'],
  [new Set(['google', 'google-vertex', 'google-ai-ultra', 'google-gemini-cli']), ['gemini-'], 'google'],
  [new Set(['deepseek']), ['deepseek-'], 'deepseek'],
  [new Set(['minimax']), ['minimax-'], 'minimax'],
];
const MOCK_DEFAULT_MODELS: Record<string, string> = {
  'prism-architect': 'openai-codex/gpt-6.2-sol:medium',
  'prism-builder': 'openai-codex/gpt-6.2-sol:medium',
  'prism-reviewer': 'openai-codex/gpt-6.3-astra:high',
};
const REQUIRED_ROLES = ['prism-architect', 'prism-builder', 'prism-reviewer'] as const;
const ALLOWED_ROLES = new Set<string>([...REQUIRED_ROLES, 'prism-challenger']);

export function parseVendorFromModel(modelStr: string, requireThinking = false): string {
  const raw = modelStr.trim();
  if (!raw) return 'unassigned';
  let base = raw;
  const lastColon = raw.lastIndexOf(':');
  if (lastColon !== -1) {
    const suffix = raw.slice(lastColon + 1);
    if (THINKING_LEVELS.has(suffix)) {
      base = raw.slice(0, lastColon);
    } else {
      return 'unknown';
    }
  } else if (requireThinking) {
    return 'unknown';
  }
  if (base.includes(':')) return 'unknown';
  const parts = base.split('/');
  if (parts.length < 2 || parts.some(p => !p)) return 'unknown';
  const provider = parts[0];
  const modelLeaf = parts[parts.length - 1];
  if (FLOATING_MODEL_RE.test(modelLeaf) || modelLeaf.includes('~')) return 'unknown';
  if (provider === 'openrouter') {
    if (parts.length !== 3) return 'unknown';
    return OPENROUTER_VENDORS[parts[1].toLowerCase()] ?? 'unknown';
  }
  if (parts.length !== 2) return 'unknown';
  for (const [providers, prefixes, vendorName] of DIRECT_PROVIDER_FAMILIES) {
    if (providers.has(provider) && prefixes.some(p => modelLeaf.startsWith(p))) return vendorName;
  }
  return 'unknown';
}

export function buildRoleModels(chipContext: Record<string, JsonValue>): {
  architectModel: string;
  architectModelAlias: string;
  architectVendor: string;
  challengerModel: string;
  challengerModelAlias: string;
  challengerVendor: string;
  reviewerModel: string;
  reviewerModelAlias: string;
  reviewerVendor: string;
  builderModel: string;
  builderModelAlias: string;
  builderVendor: string;
  mode: string;
  roleModelsDoc: Record<string, JsonValue>;
} {
  const gov = record(chipContext.governance) ? chipContext.governance : null;
  const prismCfg = gov && record(gov['prism.json']) ? gov['prism.json'] : null;
  const mode = prismCfg && typeof prismCfg.mode === 'string' ? prismCfg.mode : '';
  const models = prismCfg && record(prismCfg.models) ? prismCfg.models : null;
  const archRaw = models && typeof models['prism-architect'] === 'string' ? models['prism-architect'] : '';
  const chalRaw = (models && typeof models['prism-challenger'] === 'string' && models['prism-challenger'].trim())
    ? models['prism-challenger']
    : archRaw;
  const revRaw = models && typeof models['prism-reviewer'] === 'string' ? models['prism-reviewer'] : '';
  const bldRaw = models && typeof models['prism-builder'] === 'string' ? models['prism-builder'] : '';
  const archModel = archRaw.split(':')[0] || '';
  const chalModel = chalRaw.split(':')[0] || '';
  const revModel = revRaw.split(':')[0] || '';
  const bldModel = bldRaw.split(':')[0] || '';
  const archVendor = parseVendorFromModel(archRaw);
  const chalVendor = parseVendorFromModel(chalRaw);
  const revVendor = parseVendorFromModel(revRaw);
  const bldVendor = parseVendorFromModel(bldRaw);
  const warnings: string[] = [];
  if (!archModel) warnings.push('計画役（prism-architect）のモデルが未割当です');
  if (!chalModel) warnings.push('反論役（prism-challenger / prism-architect）のモデルが未割当です');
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
      model: chalModel,
      vendor: chalVendor,
      configured: Boolean(chalModel),
      ...(!chalModel ? { warning: 'モデル未割当' } : {}),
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
    challengerModel: chalModel,
    challengerModelAlias: chalRaw,
    challengerVendor: chalVendor,
    reviewerModel: revModel,
    reviewerModelAlias: revRaw,
    reviewerVendor: revVendor,
    builderModel: bldModel,
    builderModelAlias: bldRaw,
    builderVendor: bldVendor,
    mode,
    roleModelsDoc: {
      roles,
      same_planner_challenger_model: Boolean(archModel) && archModel === chalModel,
      warnings,
    },
  };
}

export function validateRoleModelsPolicy(chipContext: Record<string, JsonValue>): BlockedReason[] {
  const gov = record(chipContext.governance) ? chipContext.governance : null;
  const prismCfg = gov && record(gov['prism.json']) ? gov['prism.json'] : null;
  if (!prismCfg) return [];
  const models = record(prismCfg.models) ? prismCfg.models : null;
  if (!models) {
    return [{
      code: 'MODEL_POLICY_INVALID',
      target: 'prism.json#models',
      node: 'models',
      actual: 'models が未設定または不正形式',
      threshold: 'prism-architect / prism-builder / prism-reviewer の設定必須',
      next_action: 'prism.json に有効な models オブジェクトを設定してください',
      owner: 'human',
    }];
  }
  const info = buildRoleModels(chipContext);
  const modelKeys = Object.keys(models);
  const isMockDefault =
    info.mode === 'mock' &&
    modelKeys.length === 3 &&
    REQUIRED_ROLES.every(r => models[r] === MOCK_DEFAULT_MODELS[r]);
  if (isMockDefault) return [];

  const reasons: BlockedReason[] = [];
  const extraKeys = modelKeys.filter(k => !ALLOWED_ROLES.has(k));
  if (extraKeys.length > 0) {
    reasons.push({
      code: 'MODEL_POLICY_INVALID',
      target: `prism.json#models (${extraKeys.join(', ')})`,
      node: 'models',
      actual: `未定義ロール: ${extraKeys.join(', ')}`,
      threshold: 'prism-architect / prism-builder / prism-challenger / prism-reviewer のみ許可',
      next_action: 'prism.json の models から未定義ロールを削除してください',
      owner: 'human',
    });
  }
  const checkRole = (role: string, alias: string, required: boolean) => {
    if (!alias) {
      if (required) {
        reasons.push({
          code: 'MODEL_POLICY_INVALID',
          target: role,
          node: 'models',
          actual: 'モデル未割当',
          threshold: 'provider/model:thinking 形式が必須',
          next_action: `prism.json の models.${role} を設定してください`,
          owner: 'human',
        });
      }
      return;
    }
    const vendor = parseVendorFromModel(alias, true);
    if (vendor === 'unknown' || vendor === 'unassigned') {
      reasons.push({
        code: 'MODEL_POLICY_INVALID',
        target: `${role} (${alias})`,
        node: 'models',
        actual: `未登録ベンダー・形式不正または変動モデル名 (${vendor})`,
        threshold: '登録済みベンダーかつ固定モデル名（provider/model:thinking）',
        next_action: 'prism.json の models に登録済みベンダーの固定モデルを指定してください',
        owner: 'human',
      });
    }
  };
  checkRole('prism-architect', info.architectModelAlias, true);
  checkRole('prism-builder', info.builderModelAlias, true);
  if (Object.hasOwn(models, 'prism-challenger')) {
    checkRole('prism-challenger', typeof models['prism-challenger'] === 'string' ? models['prism-challenger'] : '', true);
  }
  checkRole('prism-reviewer', info.reviewerModelAlias, true);
  const archV = parseVendorFromModel(info.architectModelAlias, true);
  const bldV = parseVendorFromModel(info.builderModelAlias, true);
  const revV = parseVendorFromModel(info.reviewerModelAlias, true);
  if (revV !== 'unknown' && revV !== 'unassigned' && (revV === archV || revV === bldV)) {
    reasons.push({
      code: 'MODEL_POLICY_INVALID',
      target: `prism-reviewer (${info.reviewerModelAlias})`,
      node: 'models',
      actual: `監査役（${revV}）と設計側が同一ベンダーです`,
      threshold: '監査役は計画役・設計役と別ベンダー',
      next_action: 'prism-reviewer に設計側とは異なるベンダーのモデルを割り当ててください',
      owner: 'human',
    });
  }
  return reasons;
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
    ['compute_budget', '計算時間の上限'],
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
  for (const key of ['kickoff_blockers', 'concerns', 'blueprint_revisions', 'findings', 'weaknesses', 'objections', 'issues']) {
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

/** Project the latest evidence on every stopped path, including a forced recheck. */
export function publishMechanicalStop(run: PreHg1Run, blocked: BlockedReason[], startMs: number, durationS: number, note = '') {
  const ev = run.evidence;
  const skel = record(ev.walking_skeleton_evidence) ? ev.walking_skeleton_evidence : {};
  const ids = (value: unknown) => new Set(Array.isArray(value) ? value.map(String) : []);
  const failed = ids(skel.failed_works), executed = ids(skel.executed_works), missing = ids(ev.unverified_works);
  const pending = ids(skel.unimplemented_works);
  const workMap = Object.fromEntries(run.workNodes.map(w => {
    if (failed.has(w)) return [w, skel.oracle_controls_passed === false ? 'ControlsFail' : 'Fail'];
    if (missing.has(w) || !executed.has(w)) return [w, 'Unverified'];
    if (skel.oracle_controls_passed === true) return [w, pending.has(w) ? 'Unimplemented' : 'ControlsPass'];
    return [w, skel.oracle_controls_passed === false ? 'Unverified' : 'DryRunPass'];
  }));
  const reason = blocked.find(b => b.code.startsWith('PRE_HG1_BUDGET_'));
  run.budgetVerdict = typeof ev.budget_check_verdict === 'string' ? ev.budget_check_verdict : 'Pending';
  run.activeRole = null;
  for (const stage of run.pipelineStages) {
    if (stage.status === 'running') run.setStage(stage.id, { status: 'stopped', started_at_ms: undefined, detail: '機械検査で停止' });
  }
  for (const row of run.iterationViews) if (row.status === 'RUNNING') row.status = 'STOPPED';
  const report = record(ev.feasibility_evidence) ? ev.feasibility_evidence.report : null;
  const feasibility = record(report) && typeof report.verdict === 'string' ? report.verdict : 'PENDING';
  const title = 'Pre-HG1 は機械検査で止まりました' + (note ? '（' + note + '）' : '');
  const summary = formatBlockedSummary(reason ? title + '・持ち主が計算予算を確認 ' + reason.actual : title, blocked, ev.spec_coverage);
  run.setStage('evidence', { status: 'stopped', elapsed_s: durationS, started_at_ms: undefined, detail: reason?.actual || '機械検査で停止' });
  run.emitLive({
    role: 'Oracle', model: 'prism.ralplan-evidence/v1', node: 'skeleton', startMs, durationS, blocked, workMap,
    action: 'Mechanical Evidence Blocked', outcome: 'BLOCKED', summary, skeleton: 'Fail',
    hg1: 'plan_incomplete', budget: run.budgetVerdict,
    preHg1: run.preHg1Summary({ feasibility_verdict: feasibility, ralplan_status: 'MECHANICAL_BLOCKED', skeleton_status: 'FAIL' }),
  });
  return {
    blocked_reasons: blocked, summary_text: summary,
    ...(Array.isArray(ev.unverified_works) ? { unverified_works: ev.unverified_works } : {}),
    ...(record(ev.pre_hg1_estimate) ? { pre_hg1_estimate: ev.pre_hg1_estimate } : {}),
    ...(record(ev.pre_hg1_budget) ? { pre_hg1_budget: ev.pre_hg1_budget } : {}),
  };
}
