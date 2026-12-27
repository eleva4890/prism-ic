import type { WorkflowFunction } from 'pi-extensible-workflows/types';
import { runChipRefineBlock } from './chipRefineBlock.ts';
import { cliEnvironment } from './cli.ts';
import { runMockRefineBlock } from './mockRefineBlock.ts';

export const prismRefineBlock: WorkflowFunction = {
  description:
    'Reverify one committed Work (mock or chip mode); on Fail, run bounded scoped refinement trials and independent cross-vendor Reviewer audit. Never auto-merges or moves HEAD.',
  input: {
    type: 'object',
    additionalProperties: false,
    required: ['node', 'base'],
    properties: {
      node: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_]{0,95}$' },
      base: { type: 'string', pattern: '^[a-f0-9]{40}$' },
      candidate: { type: 'string', pattern: '^[a-f0-9]{40}$' },
      repo_id: { type: 'integer', minimum: 1 },
      freeze_attestation: { type: 'string', minLength: 1, maxLength: 512 },
      dry_run_unfrozen: { type: 'boolean' },
      max_attempts: { type: 'integer', minimum: 1, maximum: 12 },
      trial_ledger: { type: 'string', minLength: 1, maxLength: 512 },
      artifacts_out: { type: 'string', minLength: 1, maxLength: 512 },
      timeout_sec: { type: 'integer', minimum: 10, maximum: 3600 },
      step_timeout_ms: { type: 'integer', minimum: 30000, maximum: 1800000 },
    },
  },
  output: { type: 'object', additionalProperties: false, required: ['report', 'archive'], properties: {
    report: { type: 'object' }, archive: { type: 'object' },
  } },
  async run(args, ctx) {
    // Chip and mock searches share no code path. A chip failure must never fall back to the mock search,
    // and the mock client refuses every other mode.
    return cliEnvironment().PRISM_MODE === 'chip' ? runChipRefineBlock(args, ctx) : runMockRefineBlock(args, ctx);
  },
};
