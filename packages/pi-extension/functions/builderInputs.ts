import type { WorkflowFunctionContext, JsonValue } from 'pi-extensible-workflows/types';
import { record } from './analysis.ts';

type Context = Readonly<WorkflowFunctionContext>;

// Byte ranges are half-open. A Git read failure must never turn an existing blob into an empty file.
export async function readBlob(ctx: Context, revision: string, path: string, limit: number) {
  if (!/^[0-9a-f]{40}$/.test(revision) || !Number.isSafeInteger(limit) || limit < 0) throw new Error('Invalid blob request');
  const res = await ctx.shell(
    'set -e; entry=$(git --literal-pathspecs ls-tree "$PRISM_REV" -- "$PRISM_PATH"); ' +
    'if [ -z "$entry" ]; then echo absent; exit 0; fi; ' +
    'git cat-file -s "$PRISM_GIT_SPEC"; git cat-file blob "$PRISM_GIT_SPEC" | head -c "$PRISM_LIMIT" | base64 -w0',
    { timeoutMs: 15_000, env: { PRISM_REV: revision, PRISM_PATH: path, PRISM_GIT_SPEC: revision + ':' + path, PRISM_LIMIT: String(limit) } },
  );
  if (res.exitCode !== 0) throw new Error('Cannot read committed input: ' + path);
  const [header, content = ''] = res.stdout.split('\n');
  if (header === 'absent') return { text: null, info: { bytes: 0, start: 0, end: 0, omitted: false, kind: 'absent' } };
  const bytes = Number(header);
  const raw = Buffer.from(content, 'base64');
  if (!/^\d+$/.test(header) || !Number.isSafeInteger(bytes) || raw.length !== Math.min(bytes, limit))
    throw new Error('Incomplete Git blob transfer: ' + path);
  const omitted = bytes > raw.length;
  let text: string | null = null;
  if (!raw.includes(0)) {
    try { text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(raw, { stream: omitted }); }
    catch { /* non-UTF-8 content is never editable */ }
  }
  const end = text === null ? 0 : Buffer.byteLength(text);
  return { text, info: { bytes, start: 0, end, omitted: end !== bytes || text === null, kind: text === null ? 'binary_or_non_utf8' : 'utf8' } };
}

export async function builderFiles(ctx: Context, revision: string, scope: string[]) {
  const files: Record<string, string> = {};
  const inputs: Record<string, JsonValue> = {};
  let remaining = 262144;
  for (const path of scope) {
    if (/\.(gds(ii)?|oas(is)?|gds\.gz|bin|zip)$/i.test(path))
      throw new Error('External tool or human required for binary artifact: ' + path);
    const { text, info } = await readBlob(ctx, revision, path, remaining);
    if (info.omitted || (text !== null && Array.from(text).length > 131072))
      throw new Error('External tool or human required. Cannot replace incomplete input ' + path + ': ' + JSON.stringify(info));
    inputs[path] = info;
    if (text !== null) files[path] = text;
    remaining -= info.end;
  }
  return { current_files: files, current_file_ranges: inputs };
}

export function changes(before: JsonValue, after: JsonValue, path = ''): JsonValue[] {
  if (record(before) && record(after)) {
    return Object.keys(after).filter(k => k in before).flatMap(k => changes(before[k], after[k], path + '/' + k));
  }
  return before !== after && typeof before === 'number' && typeof after === 'number'
    ? [{ path, before, after }] : [];
}
