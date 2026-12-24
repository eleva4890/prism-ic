import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {setTimeout as delay} from 'node:timers/promises';
import test from 'node:test';
import {schedule} from './dac-pvt.mjs';

test('driver dispatch rejects incomplete, duplicate, out-of-range or reordered batches before launch', () => {
  const bridge = fileURLToPath(new URL('./dac-pvt.mjs', import.meta.url));
  for (const args of [['2'], ['2', '2'], ['2', '3'], ['4', '2'], ['2', '4', '6']]) {
    const child = spawnSync(process.execPath, [bridge, '/nonexistent', '2', '--drivers', ...args], {encoding:'utf8'});
    assert.notEqual(child.status, 0);
    assert.match(child.stderr, /Invalid DAC driver batch/);
  }
});

test('PVT dispatch rejects missing, malformed and unsupported widths before launch', () => {
  const bridge = fileURLToPath(new URL('./dac-pvt.mjs', import.meta.url));
  for (const args of [[], ['--width'], ['--width', '3'], ['--width', '2.0'], ['--stress'], ['--stress', '3'],
      ['--mismatch'], ['--mismatch', '3'], ['--rail'], ['--rail-fixed', '3'], ['--rail-tracking', '2.0'],
      ['--rail-other', '4'], ['--other', '4']]) {
    const child = spawnSync(process.execPath, [bridge, '/nonexistent', '2', ...args, '0'], {encoding:'utf8'});
    assert.notEqual(child.status, 0);
    assert.match(child.stderr, /Invalid DAC PVT width/);
  }
});

test('Pi bounds PVT batches and retains identity across reversed completions', async () => {
  const finished = [];
  let active = 0, peak = 0;
  await schedule([0, 1, 2, 3, 26], 2, async i => {
    peak = Math.max(peak, ++active);
    await delay(i % 2 ? 1 : 35);
    finished.push(i);
    active--;
  });
  assert.equal(peak, 2);
  assert.deepEqual(finished, [1, 0, 3, 2, 26]);
});

test('bad indices and duplicate requests never run, failed lanes stop subsequent batches', async () => {
  for (const indices of [[-1], [27], [0, 0], [1.5], []]) {
    await assert.rejects(schedule(indices, 2, assert.fail), /Invalid PVT/);
  }
  for (const lanes of [1, 9, NaN]) await assert.rejects(schedule([0], lanes, assert.fail), /Invalid PVT/);
  const started = [];
  await assert.rejects(schedule([1, 2, 3], 2, async i => {
    started.push(i);
    if (i === 2) throw Error('fixture failure');
  }), /fixture failure/);
  assert.deepEqual(started.sort(), [1, 2]);
});
