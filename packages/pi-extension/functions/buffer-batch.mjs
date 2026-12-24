// The trusted parent supplies measurements from a new, private run via stdin.
// No file names, command lines or workflow scripts come from a design proposal.
import {execFile} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {isAbsolute} from 'node:path';
import {exercise} from './batch-host.mjs';

const [python, width] = process.argv.slice(2);
const jobs = JSON.parse(readFileSync(0, 'utf8'));
if (!isAbsolute(python) || !Array.isArray(jobs) || !jobs.length || jobs.length > 54) throw Error('Invalid bench');
await exercise('buffer', jobs.map((_, i) => 'lane-' + i), Number(width), async (key, signal) => {
  const index = Number(key.slice(5));
  const sample = await new Promise((resolve, reject) => {
    const child = execFile(python, ['-IB', '-c',
      'import sys;sys.path.insert(0,sys.argv.pop(1));from prism_runtime.buffer_bank import main;main()',
      fileURLToPath(new URL('../../prism-cli',import.meta.url)), '--point'],
      {signal, timeout: 90_000, maxBuffer: 65536}, (err, out) => err ? reject(err) : resolve(out));
    child.stdin.on('error', reject);
    child.stdin.end(JSON.stringify(jobs[index]));
  });
  process.stdout.write(JSON.stringify({index, item: JSON.parse(sample)}) + '\n');
});
