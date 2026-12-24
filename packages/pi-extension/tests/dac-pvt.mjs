// Diagnostic adapter. Argument validation belongs to this recipe, scheduling to PRISM.
import {execFile} from 'node:child_process';
import {isAbsolute} from 'node:path';
import {promisify} from 'node:util';
import {exercise} from './batch-host.mjs';

export async function schedule(indices, lanes, measure) {
  if (!Array.isArray(indices) || !Number.isInteger(lanes) || lanes < 2 || lanes > 8 || !indices.length ||
      new Set(indices).size !== indices.length || indices.some(i => !Number.isInteger(i) || i < 0 || i >= 27)) {
    throw Error('Invalid PVT batch');
  }
  const keys = indices.map(i => 'case-' + i);
  await exercise('PVT', keys, lanes, (key, signal) => measure(Number(key.slice('case-'.length)), signal));
}

if (import.meta.main) {
  const [python, count, ...keys] = process.argv.slice(2);
  if (!isAbsolute(python)) throw Error('Expected absolute Python executable');
  const drivers = keys[0] === '--drivers';
  const rail = ['--rail-fixed', '--rail-tracking'].includes(keys[0]);
  const mismatch = keys[0] === '--mismatch';
  const stress = mismatch || keys[0] === '--stress';
  const options = [];
  if (drivers) {
    keys.shift();
    if (count !== '2' || JSON.stringify(keys) !== '["2","4"]') throw Error('Invalid DAC driver batch');
  } else {
    const mode = keys.shift();
    if ((!rail && !['--width', '--stress', '--mismatch'].includes(mode)) || !['2', '4'].includes(keys[0])) {
      throw Error('Invalid DAC PVT width');
    }
    if (mismatch) options.push('--mismatch');
    if (rail) options.push('--logic', mode.slice('--rail-'.length));
    options.push('--width', keys.shift());
  }
  const bench = drivers ? 'examples.dac_candidates' : rail ? 'examples.dac_rail' : stress ? 'examples.dac_stress' : 'examples.dac_pvt';
  await schedule(keys.map(Number), Number(count), async (index, signal) => {
    const {stdout} = await promisify(execFile)(python, ['-B', '-m', bench, ...options, '--sample', String(index)],
      {signal, timeout: 125_000, maxBuffer: 256 * 1024});
    process.stdout.write(JSON.stringify({index, sample: JSON.parse(stdout)}) + '\n');
  });
}
