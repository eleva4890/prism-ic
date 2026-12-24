// Disposable role loop. No SDK, shell, credentials, filesystem inputs or network.
// Only the controller can grant an inference turn or measure a proposed design.
import { createInterface } from 'node:readline';
import { createHash } from 'node:crypto';

const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const object = x => x !== null && typeof x === 'object' && !Array.isArray(x);
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const input = lines[Symbol.asyncIterator]();
async function receive() {
  const { value, done } = await input.next();
  if (done || Buffer.byteLength(value) > 1048576) throw Error();
  return JSON.parse(value);
}

async function run() {
  process.stdout.write('{"type":"ready"}\n');
  const { id, role, limit, instruction, data } = await receive();
  const send = event => process.stdout.write(JSON.stringify({ id, ...event }) + '\n');
  const builder = role === 'prism-builder';
  if (!['prism-architect', 'prism-reviewer', 'prism-builder'].includes(role) ||
      !Number.isInteger(limit) || limit < 1 || limit > (builder ? 3 : 1)) throw Error();
  const proposals = [];
  let evidence = data;
  for (let turn = 1; turn <= limit; turn++) {
    const prompt = instruction + '\n' + JSON.stringify(evidence);
    send({ type: 'infer', turn, digest: hash(prompt) });
    const reply = await receive();
    if (!object(reply)) throw Error();
    if (!builder) {
      send({ type: 'candidate', turn, digest: hash(reply) });
      return;
    }
    if (!object(reply.proposal) || reply.proposal.topology_class !== data.strategy.topology_class) throw Error();
    proposals.push(reply.proposal);
    send({ type: 'trial', turn, digest: hash(proposals) });
    const measurement = await receive();
    if (measurement.status !== 'retry') {
      send({ type: 'candidate', turn, digest: hash(measurement) });
      return;
    }
    // Never include private retry data in a prompt.
    evidence = { strategy: data.strategy, feedback: measurement.feedback };
  }
  throw Error();
}

try { await run(); } catch { process.exitCode = 2; }
finally { lines.close(); process.stdin.pause(); }
