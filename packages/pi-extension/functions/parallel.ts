import type { JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';

type Context = Pick<WorkflowFunctionContext, 'parallel' | 'run'>;
type Task<T extends JsonValue> = readonly [string, () => Promise<T>];

// The caller fixes the complete plan before dispatch. Only the host executes lanes.
// Return values in plan order, independently of completion order or host key order.
export async function runBatches<T extends JsonValue>(
  ctx: Readonly<Context>, stage: string, plan: readonly Task<T>[], width: number,
): Promise<Record<string, T>> {
  if (typeof stage !== 'string' || !stage.trim() || !Number.isInteger(width) || width < 1 || width > 8 ||
      !Array.isArray(plan) || !plan.length) {
    throw new Error('Invalid parallel plan');
  }
  const seen = new Set<string>();
  const tasks = Array.from(plan, entry => {
    if (!Array.isArray(entry) || entry.length !== 2) throw new Error('Invalid parallel lane');
    const [key, run] = entry;
    if (typeof key !== 'string' || !/^[A-Za-z][A-Za-z0-9_-]{0,95}$/.test(key) || Object.hasOwn(Object.prototype, key) ||
        seen.has(key) || typeof run !== 'function') throw new Error('Invalid parallel lane');
    seen.add(key);
    return [key, run] as const;
  });
  const result: Record<string, T> = {};
  for (let offset = 0; offset < tasks.length; offset += width) {
    ctx.run.signal.throwIfAborted();
    const batch = tasks.slice(offset, offset + width);
    const pending = new Set(batch.map(([key]) => key));
    const callbacks = Object.fromEntries(batch.map(([key, run]) => [key, async () => {
      ctx.run.signal.throwIfAborted();
      if (!pending.delete(key)) throw new Error('Repeated parallel lane');
      return { key, value: await run() };
    }]));
    const name = tasks.length <= width ? stage : stage + '-' + offset;
    const values = await ctx.parallel(name, callbacks);
    ctx.run.signal.throwIfAborted();
    if (pending.size || Object.keys(values).length !== batch.length) throw new Error('Incomplete parallel batch');
    for (const [key] of batch) {
      const entry = values[key];
      if (!Object.hasOwn(values, key) || entry?.key !== key || entry.value === undefined) {
        throw new Error('Mismatched parallel result');
      }
      result[key] = entry.value;
    }
  }
  return result;
}
