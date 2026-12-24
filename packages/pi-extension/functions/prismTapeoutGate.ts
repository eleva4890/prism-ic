import { createHash } from 'node:crypto';
import { closeSync, constants, fstatSync, openSync, readFileSync, realpathSync } from 'node:fs';
import { isAbsolute } from 'node:path';
import type { WorkflowFunction } from 'pi-extensible-workflows/types';
import { auditGate, canonical, distill, record, schema } from './analysis.ts';
import { cliEnvironment } from './cli.ts';
import { work } from './worker.ts';
import { reviewWorkflow } from './review.ts';

const preview = reviewWorkflow('hg2_tapeout',
  'HG2: review Mock closure or an explicitly assigned Undine Work. No vote, signature or release.',
  async (ctx, facts, schemas, extraction) => {
    const edv = await distill(ctx, facts, schemas, extraction);
    return { edv, ...await auditGate(ctx, false, facts, schemas, edv) };
  });

// The trusted launcher selects the file and digest. A workflow argument alone cannot send data.
export const prismTapeoutGate: WorkflowFunction = {
  ...preview,
  input: { type: 'object', additionalProperties: false, properties: {
    epoch: { type: 'integer', minimum: 1, maximum: 32 },
    work_review_sha256: { type: 'string', pattern: '^[0-9a-f]{64}$' },
  } },
  async run(args, ctx) {
    if (!Object.hasOwn(args, 'work_review_sha256')) return preview.run(args, ctx);
    const env = cliEnvironment();
    const { PRISM_WORK_REVIEW_FILE: path, PRISM_WORK_REVIEW_SHA256: pin } = process.env;
    if (env.PRISM_MODE !== 'undine' || Object.keys(args).length !== 1 || !path || !isAbsolute(path) ||
        !pin || !/^[0-9a-f]{64}$/.test(pin) || args.work_review_sha256 !== pin || realpathSync(path) !== path) {
      throw new Error('Unassigned Work review');
    }
    const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    let raw: Buffer;
    try {
      const info = fstatSync(fd);
      if (!info.isFile() || info.nlink !== 1 || info.size > 262144 || (info.mode & 0o027)) {
        throw new Error('Unsafe Work review request');
      }
      raw = readFileSync(fd);
    } finally {
      closeSync(fd);
    }
    if (createHash('sha256').update(raw).digest('hex') !== pin) throw new Error('Changed Work review request');
    const data: unknown = JSON.parse(raw.toString('utf8'));
    if (!record(data) || !raw.equals(Buffer.from(canonical(data))) || data.schema !== 'prism.work-review-request/v1' ||
        data.engine_sha !== env.PRISM_ENGINE_SHA || data.ci_sha !== env.PRISM_CI_SHA || !record(data.facts) ||
        data.facts.schema !== 'prism.work-review-facts/v1' ||
        createHash('sha256').update(canonical(data.facts)).digest('hex') !== data.facts_sha256) {
      throw new Error('Different Work review facts or installation');
    }
    ctx.phase('HG2 · independent Work review');
    const role = 'prism-reviewer';
    if (typeof data.instruction !== 'string' || !data.instruction) throw new Error('Missing Work review instruction');
    const instruction = data.instruction;
    const outputSchema = schema({ audit: data.audit_schema }, 'audit');
    const audit = await work(ctx, { role, instruction, data: data.facts, limit: 1 }, prompt => ctx.agent(prompt, {
      role, label: 'work_review', prismMode: 'hg2_audit', outputSchema, tools: ['!*'], contextFiles: [],
      retries: 0, timeoutMs: 600000,
    }));
    return { report: { schema: 'prism.work-review-result/v1', request_sha256: pin,
      facts_sha256: data.facts_sha256, audit }, archive: {} };
  },
};
