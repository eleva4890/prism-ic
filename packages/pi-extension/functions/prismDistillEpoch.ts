import { distill } from './analysis.ts';
import { reviewWorkflow } from './review.ts';

export const prismDistillEpoch = reviewWorkflow('distill_epoch',
  'Extract measured Epoch knowledge, then submit a fresh Architect draft to independent item-level EDV veto.',
  async (ctx, facts, schemas, extraction) => ({ edv: await distill(ctx, facts, schemas, extraction) }));
