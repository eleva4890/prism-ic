import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { readFileSync } from 'node:fs';
import { basename, join } from 'node:path';
import { collectRoleContributions, discoverRoles, extensionIdentity, registerRoleContribution } from '@piewf/pi-ext-roles';
import { loadingRegistry, registerWorkflowExtension } from 'pi-extensible-workflows/registry';
import { prismGuardHooks, roles } from './hooks/prismGuardHooks.ts';
import { prismRefineBlock } from './functions/prismRefineBlock.ts';
import { prismSkeletonGate } from './functions/prismSkeletonGate.ts';
import { prismDistillEpoch } from './functions/prismDistillEpoch.ts';
import { prismTapeoutGate, setActiveToolsReader } from './functions/prismTapeoutGate.ts';
import { prismPreHg1Ralplan } from './functions/prismPreHg1.ts';
import { registerDashboard } from './functions/dashboard.ts';
export { runFrontier } from './functions/parallel.ts';
export { runStructuredSubagent, validateJsonSchemaSubset, validateWithPrismCli } from './functions/structuredSubagent.ts';

const metadata = { headline: 'PRISM mixed-signal verification', version: '0.3.1' };

function readWelcomeMeta(): { name: string; mode: string } | null {
  try {
    const cwd = process.cwd();
    const rawCfg = readFileSync(join(cwd, 'prism.json'), 'utf8');
    if (Buffer.byteLength(rawCfg, 'utf8') > 65536) return null;
    const cfg = JSON.parse(rawCfg) as Record<string, unknown>;
    const mode = typeof cfg.mode === 'string' ? cfg.mode : (process.env.PRISM_MODE || 'chip');
    let name = basename(cwd) || 'prism-chip';
    try {
      const rawContract = readFileSync(join(cwd, 'governance', 'contract.json'), 'utf8');
      if (Buffer.byteLength(rawContract, 'utf8') <= 131072) {
        const contract = JSON.parse(rawContract) as Record<string, unknown>;
        const cand = contract.chip_name ?? contract.project;
        if (typeof cand === 'string' && cand.trim()) name = cand.trim().slice(0, 80);
      }
    } catch { /* optional contract */ }
    return { name, mode };
  } catch {
    return null;
  }
}

export default function extension(pi: ExtensionAPI) {
  const registry = loadingRegistry();
  if (!registry.agentPreparationHooks().some(hook => hook.name === 'roles')) {
    throw new Error('Load the workflow host and @piewf/pi-ext-roles before PRISM');
  }
  const owner = extensionIdentity(import.meta.url);
  registerRoleContribution(pi, { owner, roleDirectories: ['./roles'], extension: metadata });
  const definitions = discoverRoles({
    cwd: process.cwd(), projectTrusted: false,
    extensionRoleDirectories: collectRoleContributions(pi.events, [owner]),
  });
  for (const role of roles) {
    const definition = definitions[role];
    if (definition?.provenance?.owner !== owner || !definition.prompt?.trim() || definition.model !== undefined) {
      throw new Error(`Missing, shadowed or model-bound PRISM role: ${role}`);
    }
  }
  const functions = { prismPreHg1Ralplan, prismSkeletonGate, prismRefineBlock, prismDistillEpoch, prismTapeoutGate };
  setActiveToolsReader(() => {
    const active = pi.getActiveTools();
    const all = (pi as unknown as { getAllTools?: () => { name: string; exposure?: string }[] }).getAllTools?.() ?? [];
    const extra = all.filter(t => t && (t.exposure === 'codemode' || t.exposure === 'deferred')).map(t => t.name);
    return Array.from(new Set([...active, ...extra]));
  });
  registerWorkflowExtension({ ...metadata, source: import.meta.url, functions, ...prismGuardHooks });
  registerDashboard(pi);
  let welcomed = false;
  pi.on('session_start', (_event, ctx) => {
    if (welcomed || !ctx?.ui?.notify) return;
    const meta = readWelcomeMeta();
    if (!meta) return;
    welcomed = true;
    ctx.ui.notify(
      process.env.PRISM_DISPLAY_LANG === 'en'
        ? 'PRISM  ' + meta.name + ' (' + meta.mode + ')\n' +
          'Open the dashboard with /prism-dashboard.\n' +
          'Complete or explicitly skip the interview, then prepare chip-specific governance, verification and controls.\n' +
          'Run workflows/pre-hg1.js for mechanical checks and independent review. A human must approve the HG1 review before development begins.'
        : `PRISM  ${meta.name}（${meta.mode}）\n` +
      'ダッシュボードを開く： /prism-dashboard\n' +
      '仕様の聞き取りまたは明示省略 → 固有 governance・verify・対照例の準備 → 機械検査 → RALPLAN 合意 → HG1 資料 → 人間の着工承認\n' +
      '準備後に workflows/pre-hg1.js を実行してください。',
      'info',
    );
  });
  // The doctor reads the actual registration via offline get_commands, not a chip-side list.
  const active = Object.keys(functions).filter(key => Object.hasOwn(registry.functions(), key));
  const description = `PRISM workflows: ${active.join(', ')}`;
  pi.registerCommand('prism-status', {
    description,
    handler: async (_args, ctx) => ctx.ui.notify(description, 'info'),
  });
}
