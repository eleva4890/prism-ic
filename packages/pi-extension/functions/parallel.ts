import type { JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';

type Context = Pick<WorkflowFunctionContext, 'parallel' | 'run'>;
type Task<T extends JsonValue> = readonly [string, () => Promise<T>];

export type FrontierNode<T extends JsonValue> = {
  readonly key: string;
  readonly dependsOn?: readonly string[];
  readonly priority?: number;
  readonly earlyCutoff?: () => T | undefined;
  readonly run: () => Promise<T>;
};

export type FrontierTraceEntry = {
  readonly key: string;
  readonly resolution: 'early_cutoff' | 'executed' | 'quarantined';
  readonly admittedSeq: number;
  readonly completedSeq: number;
};

export type FrontierOptions = {
  readonly onFailure?: 'throw' | 'quarantine';
};

export type FrontierRunResult<T extends JsonValue> = {
  readonly values: Record<string, T>;
  readonly trace: FrontierTraceEntry[];
  readonly failed: Record<string, string>;
  readonly quarantined: Record<string, string[]>;
};

const VALID_KEY = /^[A-Za-z][A-Za-z0-9_-]{0,95}$/;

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

// Dynamic Dependency-Frontier scheduler with 0ms Early-Cutoff cascade, priority ordering, and deterministic plan-order output.
export async function runFrontier<T extends JsonValue>(
  ctx: Readonly<Pick<WorkflowFunctionContext, 'run'>>,
  stage: string,
  nodes: readonly FrontierNode<T>[],
  width: number,
  options?: Readonly<FrontierOptions>,
): Promise<FrontierRunResult<T>> {
  if (typeof stage !== 'string' || !stage.trim() || !Number.isInteger(width) || width < 1 || width > 8 ||
      !Array.isArray(nodes) || !nodes.length) {
    throw new Error('Invalid frontier plan');
  }
  const onFailure = options?.onFailure ?? 'throw';
  if (onFailure !== 'throw' && onFailure !== 'quarantine') {
    throw new Error('Invalid frontier options');
  }

  const byKey = new Map<string, FrontierNode<T>>();
  const planIndex = new Map<string, number>();
  for (let idx = 0; idx < nodes.length; idx++) {
    const item = nodes[idx];
    if (!item || typeof item !== 'object') throw new Error('Invalid frontier lane');
    const { key, run, priority, earlyCutoff, dependsOn } = item;
    if (typeof key !== 'string' || !VALID_KEY.test(key) || Object.hasOwn(Object.prototype, key) ||
        byKey.has(key) || typeof run !== 'function' ||
        (priority !== undefined && !Number.isSafeInteger(priority)) ||
        (earlyCutoff !== undefined && typeof earlyCutoff !== 'function') ||
        (dependsOn !== undefined && !Array.isArray(dependsOn))) {
      throw new Error('Invalid frontier lane');
    }
    byKey.set(key, item);
    planIndex.set(key, idx);
  }

  const depsOf = new Map<string, string[]>();
  const childrenOf = new Map<string, string[]>();
  const inDegree = new Map<string, number>();
  for (const key of byKey.keys()) {
    childrenOf.set(key, []);
  }
  for (const [key, item] of byKey.entries()) {
    const rawDeps = item.dependsOn ?? [];
    const seenDeps = new Set<string>();
    for (const dep of rawDeps) {
      if (typeof dep !== 'string' || dep === key || !byKey.has(dep) || seenDeps.has(dep)) {
        throw new Error('Invalid frontier dependency');
      }
      seenDeps.add(dep);
      childrenOf.get(dep)!.push(key);
    }
    const depList = [...seenDeps];
    depsOf.set(key, depList);
    inDegree.set(key, depList.length);
  }

  // Static topological verification (reject cycles before starting any lane or earlyCutoff probe)
  const kahnDeg = new Map(inDegree);
  const queue: string[] = [];
  for (const [key, deg] of kahnDeg.entries()) {
    if (deg === 0) queue.push(key);
  }
  let visitedCount = 0;
  while (queue.length > 0) {
    const cur = queue.shift()!;
    visitedCount++;
    for (const child of childrenOf.get(cur)!) {
      const nextDeg = kahnDeg.get(child)! - 1;
      kahnDeg.set(child, nextDeg);
      if (nextDeg === 0) queue.push(child);
    }
  }
  if (visitedCount !== nodes.length) {
    throw new Error('Cycle in frontier plan');
  }

  ctx.run.signal.throwIfAborted();

  const rawValues = new Map<string, T>();
  const trace: FrontierTraceEntry[] = [];
  const failed: Record<string, string> = {};
  const quarantined: Record<string, string[]> = {};
  const pending = new Set<string>(byKey.keys());
  const resolvedPass = new Set<string>();
  const blocked = new Set<string>();
  let seq = 0;
  let fatalError: unknown = undefined;

  const cascadeImmediate = () => {
    let progressed = true;
    while (progressed) {
      progressed = false;
      for (const key of byKey.keys()) {
        if (!pending.has(key)) continue;
        const deps = depsOf.get(key)!;
        const failedUps = deps.filter(d => blocked.has(d));
        if (failedUps.length > 0) {
          pending.delete(key);
          blocked.add(key);
          const roots = new Set<string>();
          for (const u of failedUps) {
            if (Object.hasOwn(failed, u)) roots.add(u);
            else for (const r of (quarantined[u] ?? [u])) roots.add(r);
          }
          quarantined[key] = [...roots].sort();
          const mark = ++seq;
          trace.push({ key, resolution: 'quarantined', admittedSeq: mark, completedSeq: mark });
          progressed = true;
          continue;
        }
        if (fatalError === undefined && deps.every(d => resolvedPass.has(d))) {
          const node = byKey.get(key)!;
          if (node.earlyCutoff) {
            ctx.run.signal.throwIfAborted();
            const cached = node.earlyCutoff();
            if (cached !== undefined) {
              pending.delete(key);
              resolvedPass.add(key);
              rawValues.set(key, cached);
              const mark = ++seq;
              trace.push({ key, resolution: 'early_cutoff', admittedSeq: mark, completedSeq: mark });
              progressed = true;
            }
          }
        }
      }
    }
  };

  type InFlightEntry = {
    readonly key: string;
    readonly admittedSeq: number;
    readonly promise: Promise<{ key: string; ok: true; value: T } | { key: string; ok: false; error: unknown }>;
  };
  const active = new Map<string, InFlightEntry>();

  let onAbort: (() => void) | undefined;
  const abortPromise = new Promise<never>((_, reject) => {
    onAbort = () => reject(ctx.run.signal.reason);
    ctx.run.signal.addEventListener('abort', onAbort, { once: true });
    if (ctx.run.signal.aborted) onAbort();
  });

  try {
    while (pending.size > 0 || active.size > 0) {
      ctx.run.signal.throwIfAborted();
      cascadeImmediate();

      if (fatalError === undefined && !ctx.run.signal.aborted) {
        const ready: FrontierNode<T>[] = [];
        for (const key of pending) {
          if (depsOf.get(key)!.every(d => resolvedPass.has(d))) {
            ready.push(byKey.get(key)!);
          }
        }
        ready.sort((a, b) =>
          ((b.priority ?? 0) - (a.priority ?? 0)) ||
          (planIndex.get(a.key)! - planIndex.get(b.key)!),
        );
        const slots = Math.max(0, width - active.size);
        for (const node of ready.slice(0, slots)) {
          ctx.run.signal.throwIfAborted();
          pending.delete(node.key);
          const admittedSeq = ++seq;
          const promise = (async () => {
            ctx.run.signal.throwIfAborted();
            const value = await node.run();
            if (value === undefined) throw new Error('Undefined frontier result');
            return { key: node.key, ok: true as const, value };
          })().catch((error: unknown) => ({ key: node.key, ok: false as const, error }));
          active.set(node.key, { key: node.key, admittedSeq, promise });
        }
      }

      if (active.size === 0) {
        break;
      }

      const settled = await Promise.race([
        Promise.race([...active.values()].map(item => item.promise)),
        abortPromise,
      ]);
      ctx.run.signal.throwIfAborted();
      const flight = active.get(settled.key);
      active.delete(settled.key);
      const completedSeq = ++seq;

      if (settled.ok) {
        resolvedPass.add(settled.key);
        rawValues.set(settled.key, settled.value);
        trace.push({
          key: settled.key,
          resolution: 'executed',
          admittedSeq: flight?.admittedSeq ?? completedSeq,
          completedSeq,
        });
      } else {
        const msg = settled.error instanceof Error ? settled.error.message : String(settled.error);
        failed[settled.key] = msg;
        blocked.add(settled.key);
        if (onFailure === 'throw' && fatalError === undefined) {
          fatalError = settled.error;
        }
      }
    }

    ctx.run.signal.throwIfAborted();
    if (fatalError !== undefined) {
      throw fatalError;
    }

    // Reassemble values strictly in original plan order regardless of completion order.
    const orderedValues: Record<string, T> = {};
    for (const node of nodes) {
      if (rawValues.has(node.key)) {
        orderedValues[node.key] = rawValues.get(node.key)!;
      }
    }
    return { values: orderedValues, trace, failed, quarantined };
  } finally {
    if (onAbort) ctx.run.signal.removeEventListener('abort', onAbort);
  }
}
