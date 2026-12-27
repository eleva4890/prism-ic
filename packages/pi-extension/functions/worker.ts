import { createHash, randomUUID } from 'node:crypto';
import type { JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { launch } from './docker.ts';
import { observeWorker } from './dashboard.ts';

type Data = Record<string, JsonValue>;
type Job = { role: string; instruction: string; data: JsonValue; limit: number };
type Trial = (proposals: JsonValue[], turn: number) => Promise<{ lane: Data; feedback: JsonValue }>;
const maxBytes = 1048576;
const hash = (v: JsonValue) => createHash('sha256').update(JSON.stringify(v)).digest('hex');
const object = (v: unknown): v is Data => !!v && typeof v === 'object' && !Array.isArray(v);
const invalid = () => new Error('Invalid or interrupted Worker transaction');

// Read at most one bounded line at a time, even when there is no delimiter.
async function* frames(stream: NodeJS.ReadableStream) {
  let pending = '';
  stream.setEncoding('utf8');
  for await (const chunk of stream) {
    pending += chunk;
    if (Buffer.byteLength(pending) > maxBytes) throw invalid();
    const end = pending.indexOf('\n');
    if (end < 0) continue;
    if (end !== pending.length - 1) throw invalid();
    yield pending.slice(0, end);
    pending = '';
  }
  if (pending) throw invalid();
}

// The Worker drives the role loop. Its output can only request the next already
// authorized inference/trial. The host never executes or forwards an arbitrary line.
export type WorkOptions = { readonly timeoutMs?: number };

export async function work(ctx: Readonly<WorkflowFunctionContext>, job: Job,
    infer: (prompt: string) => Promise<unknown>, trial?: Trial, opts?: WorkOptions): Promise<Data> {
  if (!['prism-builder', 'prism-architect', 'prism-reviewer'].includes(job.role) ||
      (job.role === 'prism-builder') !== !!trial || !Number.isSafeInteger(job.limit) ||
      job.limit < 1 || job.limit > (trial ? 3 : 1)) throw invalid();
  const {signal} = ctx.run;
  signal.throwIfAborted();
  const workerTimeoutMs = typeof opts?.timeoutMs === 'number' && Number.isFinite(opts.timeoutMs) && opts.timeoutMs > 0
    ? Math.max(1000, Math.min(3_720_000, Math.trunc(opts.timeoutMs)))
    : 720_000;
  const startedMs = Date.now();
  const workerTimeoutError = (source: string) => {
    const elapsedSec = Math.max(0, Math.round((Date.now() - startedMs) / 1000));
    const limitSec = Math.max(1, Math.round(workerTimeoutMs / 1000));
    const err = new Error(`Worker timed out after ${elapsedSec}s (${source} limit ${limitSec}s)`);
    err.name = 'TimeoutError';
    return err;
  };
  const id = randomUUID();
  const notify = (state: string) => observeWorker(ctx, id, job.role, state);
  const { child, stop } = (() => {
    try { return launch(workerTimeoutMs); } catch (error) { notify('blocked'); throw error; }
  })();
  let childExitCode: number | null = null;
  const closed = new Promise<boolean>(resolve => {
    child.on('error', () => resolve(false));
    child.on('close', code => { childExitCode = code; resolve(code === 0); });
  });
  child.stdin.on('error', () => child.kill());
  child.stdout.on('error', () => child.kill());
  const send = (v: JsonValue) => {
    const line = JSON.stringify(v);
    if (Buffer.byteLength(line) > maxBytes || !child.stdin.writable) throw invalid();
    child.stdin.write(line + '\n');
  };
  const messages = frames(child.stdout);
  const expect = async (fields: Data) => {
    if ((await messages.next()).value !== JSON.stringify({id, ...fields})) throw invalid();
  };
  let live = true;
  const run = async () => {
    if ((await messages.next()).value !== '{"type":"ready"}') throw invalid();
    if (!live) throw invalid();
    notify('running');
    send({ id, ...job });
    const proposals: JsonValue[] = [];
    let evidence = job.data;
    for (let turn = 1; turn <= job.limit; turn++) {
      const prompt = job.instruction + '\n' + JSON.stringify(evidence);
      await expect({ type: 'infer', turn, digest: hash(prompt) });
      if (!live) throw invalid();
      const reply = await infer(prompt);
      if (!live || !object(reply)) throw invalid();
      send(reply);
      let result = reply;
      let digest = hash(reply);
      if (trial) {
        if (!object(reply.proposal) || !object(job.data) || !object(job.data.strategy) ||
            reply.proposal.topology_class !== job.data.strategy.topology_class) throw invalid();
        proposals.push(reply.proposal);
        await expect({ type: 'trial', turn, digest: hash(proposals) });
        if (!live) throw invalid();
        const {lane, feedback} = await trial([...proposals], turn);
        if (!live) throw invalid();
        const measurement = {status: lane.status, feedback};
        send(measurement);
        if (lane.status === 'retry') {
          evidence = { strategy: job.data.strategy, feedback };
          continue;
        }
        digest = hash(measurement);
        result = lane;
      }
      await expect({ type: 'candidate', turn, digest });
      child.stdin.end();
      if (!(await messages.next()).done || !await closed) throw invalid();
      return result;
    }
    throw invalid();
  };
  let timer: NodeJS.Timeout | undefined;
  let onAbort: (() => void) | undefined;
  let completed = false;
  try {
    const deadline = new Promise<never>((_, reject) => {
      // A host call may outlive cancellation. Close the lane synchronously so a late
      // inference or trial can neither start more work nor publish a candidate.
      onAbort = () => {
        live = false;
        reject(signal.reason);
      };
      signal.addEventListener('abort', onAbort, {once: true});
      if (signal.aborted) onAbort();
      timer = setTimeout(() => { live = false; reject(workerTimeoutError('worker.ts host')); }, workerTimeoutMs);
    });
    const result = await Promise.race([run(), deadline]);
    signal.throwIfAborted();
    completed = true;
    notify('completed');
    return result;
  } catch (error) {
    notify('failed');
    if (childExitCode === null) {
      await Promise.race([closed, new Promise(r => setTimeout(r, 100))]);
    }
    if (childExitCode === 124 && (!(error instanceof Error) || error.name !== 'TimeoutError')) {
      throw workerTimeoutError('isolation.mjs watchdog');
    }
    throw error;
  } finally {
    live = false;
    if (onAbort) signal.removeEventListener('abort', onAbort);
    clearTimeout(timer);
    stop(completed);
  }
}
