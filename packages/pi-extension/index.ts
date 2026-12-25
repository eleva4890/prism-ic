import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { collectRoleContributions, discoverRoles, extensionIdentity, registerRoleContribution } from '@piewf/pi-ext-roles';
import { loadingRegistry, registerWorkflowExtension } from 'pi-extensible-workflows/registry';
import { prismGuardHooks, roles } from './hooks/prismGuardHooks.ts';
import { prismRefineBlock } from './functions/prismRefineBlock.ts';
import { prismSkeletonGate } from './functions/prismSkeletonGate.ts';
import { prismDistillEpoch } from './functions/prismDistillEpoch.ts';
import { prismTapeoutGate } from './functions/prismTapeoutGate.ts';
import { prismPreHg1Ralplan } from './functions/prismPreHg1.ts';
import { registerDashboard } from './functions/dashboard.ts';
export { runFrontier } from './functions/parallel.ts';
export { runStructuredSubagent, validateJsonSchemaSubset, validateWithPrismCli } from './functions/structuredSubagent.ts';

const metadata = { headline: 'PRISM mixed-signal verification', version: '0.3.1-dev.22' };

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
  registerWorkflowExtension({ ...metadata, source: import.meta.url, functions, ...prismGuardHooks });
  registerDashboard(pi);
  // The doctor reads the actual registration via offline get_commands, not a chip-side list.
  const active = Object.keys(functions).filter(key => Object.hasOwn(registry.functions(), key));
  const description = `PRISM workflows: ${active.join(', ')}`;
  pi.registerCommand('prism-status', {
    description,
    handler: async (_args, ctx) => ctx.ui.notify(description, 'info'),
  });
}
