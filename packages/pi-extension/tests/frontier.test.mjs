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

  // 1. Attempt 1 returns forbidden float, Attempt 2 returns a short rationale, Attempt 3 returns valid REJECT.
  const archived = [];
  const replies = [
    { verdict: 'REJECT', p0_count: 1.5, rationale: 'Float bug' },
    { verdict: 'REJECT', p0_count: 1, rationale: 'x' },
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

test('R-06 preserving a verdict cannot hide a changed P0 during format repair', async () => {
  const p0 = { id: 'C7', severity: 'P0', scope: 'W' };
  for (const next of [[], [{ ...p0, severity: 'P1' }], [{ ...p0, scope: 'Z' }], [p0, { ...p0, id: 'C8' }]]) {
    let calls = 0;
    await assert.rejects(runStructuredSubagent(mkCtx(), {
      role: 'prism-reviewer', label: 'Critic', schemaName: 'critic_review',
      outputSchema: { type: 'object', additionalProperties: false, properties: { verdict: {}, p0_loopholes: {}, rationale: {} }, required: ['verdict', 'p0_loopholes', 'rationale'] },
      task: 'Review', data: {}, invoke: async () => calls++ === 0
        ? { verdict: 'REJECT', p0_loopholes: [p0] }
        : { verdict: 'REJECT', p0_loopholes: next, rationale: 'reviewed' },
    }), /fresh review is required/);
  }
});

test('R-06 a contradictory approval must return to review before any format repair', async () => {
  let n = 0;
  await assert.rejects(runStructuredSubagent(mkCtx(), {
    role: 'prism-reviewer', label: 'Critic', schemaName: 'critic_review',
    outputSchema: { type: 'object', additionalProperties: false, properties: { verdict: {}, p0_loopholes: {} } },
    task: 'Review', data: {}, invoke: async () => ({
      verdict: 'APPROVE', p0_loopholes: n++ === 0 ? [{ id: 'C7', scope: 'W' }] : [],
    }),
  }), /fresh review is required/);
  assert.equal(n, 1);
});

test('R-06 a deferred HG2 check cannot disappear or change targets in a format repair', async () => {
  const item = { id: 'X', node: 'W_a', check: 'PEX' };
  for (const change of [{}, { hg2_closure_items: [] }, { hg2_closure_items: [{ ...item, check: 'DRC' }] }]) {
    let n = 0;
    await assert.rejects(runStructuredSubagent(mkCtx(), {
      role: 'prism-reviewer', label: 'Critic', schemaName: 'critic_review',
      outputSchema: { type: 'object', additionalProperties: false, required: ['rationale'],
        properties: { verdict: {}, hg2_closure_items: {}, rationale: {} } },
      task: 'Review', data: {}, invoke: async () => n++ === 0 ? { verdict: 'APPROVE', hg2_closure_items: [item] }
        : { verdict: 'APPROVE', rationale: 'Rechecked', ...change },
    }), /fresh review is required/);
  }
});

test('R-06 partial rows cannot mask changed HG2 targets, and an ID can span two checks', async () => {
  const x = { id: 'X', node: 'W_a', check: 'PEX' };
  const b = { ...x, node: 'W_b' };
  const review = (before, after) => {
    let calls = 0;
    return runStructuredSubagent(mkCtx(), {
      role: 'prism-reviewer', label: 'Critic', schemaName: 'critic_review',
      outputSchema: { type: 'object', additionalProperties: false, required: ['rationale'],
        properties: { verdict: {}, hg2_closure_items: {}, rationale: {} } },
      task: 'Review', data: {}, invoke: async () => calls++ === 0 ? { verdict: 'APPROVE', hg2_closure_items: before }
        : { verdict: 'APPROVE', rationale: 'Rechecked', hg2_closure_items: after },
    });
  };
  await assert.rejects(review([x, { ...b, id: '' }], [{ ...x, id: 'Y', check: 'DRC' }, { ...b, id: 'Z' }]), /fresh review/);
  assert.equal((await review([x, b], [b, x])).attemptsUsed, 2);
  assert.equal((await review([x, { ...b, id: '' }], [b, x])).attemptsUsed, 2);
});

test('common review: repairs consume each row once and archive changed decisions', async () => {
  async function review(group, before, after, archived = []) {
    let n = 0;
    return runStructuredSubagent(mkCtx(undefined, archived), {
      role: 'prism-reviewer', label: 'Critic', schemaName: 'critic_review',
      outputSchema: { type: 'object', additionalProperties: false, required: ['rationale'],
        properties: { verdict: {}, [group]: {}, rationale: {} } },
      task: 'Review', data: {}, invoke: async () => n++ === 0 ? { verdict: 'REJECT', [group]: before }
        : { verdict: 'REJECT', rationale: 'Rechecked', [group]: after },
    });
  }
  const x = { id: 'X', node: 'W_a', check: 'PEX' };
  const y = { ...x, check: 'LVS' };
  const partial = { id: 'X', node: 'W_a' };
  const archived = [];
  await assert.rejects(review('hg2_closure_items', [x, partial], [x, { ...y, id: 'Z' }], archived), /fresh review/);
  assert.equal(archived.at(-1).fresh_review_required, true);
  assert.equal((await review('hg2_closure_items', [partial, x], [x, y])).attemptsUsed, 2);
  assert.equal((await review('findings', [{ ...x, severity: ' p2 ' }], [{ ...x, severity: 'P2' }])).attemptsUsed, 2);
  await assert.rejects(review('findings', [x], []), /fresh review/);
  await assert.rejects(review('findings', [{ ...x, severity: 'p0' }], [{ ...x, severity: 'P2' }]), /fresh review/);
  await assert.rejects(review('p1_findings', [x], []), /fresh review/);
  await assert.rejects(review('p0_loopholes', ['missing details'], []), /fresh review/);
  await assert.rejects(review('findings', { ...x, severity: 'P0' }, []), /fresh review/);
  assert.equal((await review('findings', [{ ...x, severity: 'p0' }], [{ ...x, severity: 'P0' }])).attemptsUsed, 2);
  assert.equal((await review('findings', [x], [{ ...x, severity: 'P1' }])).attemptsUsed, 2);
  assert.equal((await review('prior_issue_reviews', [], [{ issue_id: 'X', disposition: 'unresolved' }])).attemptsUsed, 2);
});

test('Critic format repair retains 24 full multilingual findings and the original decision', async () => {
  const p0_loopholes = Array.from({ length: 24 }, (_, n) => ({
    id: 'C' + n, scope: 'W_a', summary: '検'.repeat(1023) + '証',
  }));
  const first = { verdict: 'REJECT', p0_loopholes, rationale: '根'.repeat(1024) };
  assert.ok(Buffer.byteLength(JSON.stringify(first)) > 65536);
  let calls = 0;
  const result = await runStructuredSubagent(mkCtx(), {
    role: 'prism-reviewer', label: 'Critic', schemaName: 'critic_review',
    outputSchema: { type: 'object', additionalProperties: false, required: ['requires_repo_edit'],
      properties: { verdict: {}, p0_loopholes: {}, rationale: {}, requires_repo_edit: { type: 'boolean' } } },
    task: 'Review', data: {}, invoke: async prompt => {
      if (!calls++) return first;
      assert.deepEqual(JSON.parse(prompt.split('\n').at(-1)).previous_response, first);
      return { ...first, requires_repo_edit: false };
    },
  });
  assert.equal(result.attemptsUsed, 2);
  assert.equal(result.payload.verdict, 'REJECT');
  assert.deepEqual(result.payload.p0_loopholes, p0_loopholes);
});
