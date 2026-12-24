import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';
import test from 'node:test';
import {runBatches} from '../functions/parallel.ts';
import {exercise} from './batch-host.mjs';

function host(change = (x) => x, signal = new AbortController().signal) {
  return {run: {signal}, async parallel(name, tasks) {
    const pairs = await Promise.all(Object.entries(tasks).reverse().map(async ([k, fn]) => [k, await fn()]));
    return change(Object.fromEntries(pairs), tasks);
  }};
}

test('three lanes and 33 conditions keep serial order on the pinned Pi host', async () => {
  for (const keys of [['bias', 'readout', 'adc'], Array.from({length: 33}, (_, i) => 'corner-' + i)]) {
    const serial = await exercise('measure', keys, 1, async () => {});
    let active = 0, peak = 0;
    const completed = [];
    const parallel = await exercise('measure', keys, 4, async key => {
      peak = Math.max(peak, ++active);
      await delay(key === keys[0] ? 22 : 1);
      completed.push(key);
      active--;
    });
    assert.equal(peak, Math.min(keys.length, 4));
    assert.notEqual(completed[0], keys[0]);
    assert.deepEqual(Object.keys(parallel), keys);
    assert.deepEqual(parallel, serial);
  }
});

test('invalid plans are rejected before any lane or prior batch can start', async () => {
  const task = ['A', assert.fail];
  for (const plan of [[], [task, task], [task, , task], [task, ['bad key', assert.fail]], [['constructor', assert.fail]],
      [['__proto__', assert.fail]], [task, ['B', null]], [[1, assert.fail]]]) {
    await assert.rejects(runBatches(host(), 'probe', plan, 1), /Invalid parallel/);
  }
  for (const n of [0, -1, 1.5, 9, NaN, '2']) {
    await assert.rejects(runBatches(host(), 'probe', [task], n), /Invalid parallel/);
  }
});

test('a missing, foreign, exchanged or repeated result prevents later scheduling', async () => {
  const plan = [['x', async () => 0], ['y', async () => false], ['z', assert.fail]];
  for (const change of [({x}) => ({x}), ({x,y}) => ({x,y,z:x}), ({x,y}) => ({x:y,y:x}),
      ({x}) => ({x,y:{key:'y'}}), (_, tasks) => tasks.x()]) {
    await assert.rejects(runBatches(host(change), 'probe', plan, 2), /parallel/);
  }
  const skipped = host();
  skipped.parallel = async () => ({x:{key:'x',value:0}, y:{key:'y',value:false}});
  await assert.rejects(runBatches(skipped, 'probe', plan, 2), /Incomplete/);
  assert.deepEqual(await runBatches(host(), 'probe', plan.slice(0,2), 2), {x:0,y:false});
});

test('cancellation even during the final batch cannot return a complete result', async () => {
  for (const n of [0, 1, 3]) {
    const controller = new AbortController();
    const visited = [];
    const plan = ['x','y','z'].map(k => [k, async () => {
      visited.push(k);
      if (visited.length === n) controller.abort();
      return k;
    }]);
    if (!n) controller.abort();
    await assert.rejects(runBatches(host(undefined, controller.signal), 'probe', plan, 1), {name:'AbortError'});
    assert.deepEqual(visited, ['x','y','z'].slice(0,n));
  }
});

test('interrupted Pi execution accepts a fresh plan for only the outstanding work', async () => {
  const keys = ['sense', 'amplify', 'sample', 'convert', 'trim'];
  const saved = new Map();
  const measure = async k => {
    assert.equal(saved.has(k), false);
    saved.set(k, keys.indexOf(k) ** 2);
  };
  await assert.rejects(exercise('measure', keys, 2, async k => {
    if (k === 'sample') throw new Error('interrupted lane');
    await measure(k);
  }), /interrupted lane/);
  assert.deepEqual([...saved.keys()].sort(), ['amplify', 'convert', 'sense']);
  const pending = keys.filter(k => !saved.has(k));
  assert.deepEqual(Object.keys(await exercise('measure', pending, 2, measure)), ['sample', 'trim']);
  assert.deepEqual(keys.map(k => saved.get(k)), [0, 1, 4, 9, 16]);
});
