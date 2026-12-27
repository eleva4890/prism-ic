import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import test from 'node:test';
import { runFrontier } from '../functions/parallel.ts';
import { runStructuredSubagent } from '../functions/structuredSubagent.ts';

const mkCtx = (signal = new AbortController().signal, archived = []) => ({
  run: { signal },
  phase() {},
  evidence: async item => {
    archived.push(item);
    return { ref: 'ev-' + archived.length };
  },
});

test('runFrontier dispatches downstream of fast branch without waiting for slow sibling and preserves plan key order', async () => {
  const completionOrder = [];
  const res = await runFrontier(
    mkCtx(),
    'chip-frontier',
    [
      {
        key: 'W_afe_slow',
        priority: 100,
        run: async () => {
          await delay(65);
          completionOrder.push('W_afe_slow');
          return 'afe-ok';
        },
      },
      {
        key: 'W_dig_fast',
        priority: 50,
        run: async () => {
          await delay(5);
          completionOrder.push('W_dig_fast');
          return 'dig-ok';
        },
      },
      {
        key: 'W_dig_integ',
        dependsOn: ['W_dig_fast'],
        priority: 80,
        run: async () => {
          await delay(5);
          completionOrder.push('W_dig_integ');
          return 'dig-integ-ok';
        },
      },
      {
        key: 'W_top',
        dependsOn: ['W_afe_slow', 'W_dig_integ'],
        priority: 90,
        run: async () => {
          completionOrder.push('W_top');
          return 'top-ok';
        },
      },
    ],
    2,
  );

  // Wave-2 W_dig_integ finishes BEFORE Wave-1 W_afe_slow!
  assert.ok(completionOrder.indexOf('W_dig_integ') < completionOrder.indexOf('W_afe_slow'));
  assert.equal(completionOrder.at(-1), 'W_top');
  // Output object keys remain strictly in original plan order!
  assert.deepEqual(Object.keys(res.values), ['W_afe_slow', 'W_dig_fast', 'W_dig_integ', 'W_top']);
});

test('runFrontier cascades 0ms earlyCutoff chains and rejects cycles or invalid dependencies before execution', async () => {
  let executedCount = 0;
  const res = await runFrontier(
    mkCtx(),
    'cutoff-cascade',
    [
      {
        key: 'W_root',
        earlyCutoff: () => 'cached-root',
        run: async () => {
          executedCount++;
          return 'ran-root';
        },
      },
      {
        key: 'W_mid',
        dependsOn: ['W_root'],
        earlyCutoff: () => 'cached-mid',
        run: async () => {
          executedCount++;
          return 'ran-mid';
        },
      },
      {
        key: 'W_leaf',
        dependsOn: ['W_mid'],
        run: async () => {
          executedCount++;
          return 'ran-leaf';
        },
      },
    ],
    1,
  );
  assert.equal(executedCount, 1);
  assert.deepEqual(res.values, { W_root: 'cached-root', W_mid: 'cached-mid', W_leaf: 'ran-leaf' });
  assert.deepEqual(
    res.trace.map(t => [t.key, t.resolution]),
    [['W_root', 'early_cutoff'], ['W_mid', 'early_cutoff'], ['W_leaf', 'executed']],
  );

  // Cycles and unknown dependencies are rejected statically before any lane starts.
  let sideEffect = false;
  await assert.rejects(
    runFrontier(
      mkCtx(),
      'cycle',
      [
        { key: 'A', dependsOn: ['B'], run: async () => { sideEffect = true; return 1; } },
        { key: 'B', dependsOn: ['A'], run: async () => { sideEffect = true; return 2; } },
      ],
      2,
    ),
    /Cycle in frontier plan/,
  );
  assert.equal(sideEffect, false);
});

test('runFrontier quarantine mode isolates only transitive dependents while independent sibling completes', async () => {
  const res = await runFrontier(
    mkCtx(),
    'quarantine',
    [
      { key: 'W_afe', run: async () => { throw new Error('budget_exceeded:area_um2'); } },
      { key: 'W_top', dependsOn: ['W_afe'], run: async () => 'should-not-run' },
      { key: 'W_dig', run: async () => { await delay(10); return 'slack-15000'; } },
    ],
    2,
    { onFailure: 'quarantine' },
  );
  assert.deepEqual(res.values, { W_dig: 'slack-15000' });
  assert.deepEqual(res.quarantined, { W_top: ['W_afe'] });
  assert.match(res.failed.W_afe, /budget_exceeded:area_um2/);
});

test('runStructuredSubagent performs bounded schema+semantic repair on identical factsSha256 and never retries valid REJECT/VETO', async () => {
  const criticSchema = {
    type: 'object',
    additionalProperties: false,
    required: ['verdict', 'p0_count', 'rationale'],
    properties: {
      verdict: { type: 'string', enum: ['APPROVE', 'REJECT'] },
      p0_count: { type: 'integer', minimum: 0, maximum: 20 },
      rationale: { type: 'string', minLength: 3, maxLength: 120 },
    },
  };

  // 1. Attempt 1 returns forbidden float, Attempt 2 returns contradictory APPROVE with p0_count=1, Attempt 3 returns valid REJECT.
  const archived = [];
  const replies = [
    { verdict: 'REJECT', p0_count: 1.5, rationale: 'Float bug' },
    { verdict: 'APPROVE', p0_count: 1, rationale: 'Contradictory approve' },
    { verdict: 'REJECT', p0_count: 1, rationale: 'P0 loophole confirmed' },
  ];
  let calls = 0;
  const repaired = await runStructuredSubagent(mkCtx(undefined, archived), {
    role: 'prism-reviewer',
    label: 'Critic Review',
    mode: 'hg1_audit',
    schemaName: 'critic_review',
    outputSchema: criticSchema,
    task: 'Audit Pre-HG1 plan',
    data: { epoch: 1, reserve_permille: 180 },
    maxRepairs: 2,
    invoke: async prompt => {
      if (calls > 0) {
        assert.match(prompt, /never soften a BLOCK, REJECT, or VETO/);
        const data = JSON.parse(prompt.split('\n').at(-1));
        assert.equal(data.previous_response.verdict ?? JSON.parse(data.previous_response.invalid_json_text).verdict, replies[calls - 1].verdict);
        assert.ok(data.validation_errors.length);
        assert.equal(data.facts.epoch, 1);
      }
      return replies[calls++];
    },
    validateSemantic: payload => ({
      valid: !(payload.verdict === 'APPROVE' && Number(payload.p0_count) > 0),
      errors: ['$.verdict [contradictory_approve]: cannot APPROVE with p0_count > 0'],
    }),
  });
  assert.equal(repaired.attemptsUsed, 3);
  assert.equal(repaired.payload.verdict, 'REJECT');
  assert.equal(archived.length, 3);
  assert.equal(new Set(archived.map(a => a.facts_sha256)).size, 1);

  // 2. A valid REJECT on attempt 1 terminates immediately without any retry!
  let rejectCalls = 0;
  const immediateReject = await runStructuredSubagent(mkCtx(), {
    role: 'prism-reviewer',
    label: 'Immediate Reject',
    schemaName: 'critic_review',
    outputSchema: criticSchema,
    task: 'Audit Pre-HG1 plan',
    data: { epoch: 1 },
    maxRepairs: 2,
    invoke: async () => {
      rejectCalls++;
      return { verdict: 'REJECT', p0_count: 2, rationale: 'Two loopholes found' };
    },
  });
  assert.equal(rejectCalls, 1);
  assert.equal(immediateReject.attemptsUsed, 1);
  assert.equal(immediateReject.payload.verdict, 'REJECT');
  let count = 0;
  await assert.rejects(runStructuredSubagent(mkCtx(), {
    role: 'prism-reviewer', label: 'Critic', schemaName: 'critic_review', outputSchema: criticSchema,
    task: 'Review', data: {}, invoke: async () => count++ === 0
      ? { verdict: 'REJECT', rationale: 'missing count' }
      : { verdict: 'APPROVE', rationale: 'changed', p0_count: 0 },
  }), /fresh review is required/);
  assert.equal(count, 2);
});
