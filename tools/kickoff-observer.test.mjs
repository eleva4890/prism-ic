import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { observeKickoff } from './kickoff-observer.mjs';

for (const accepted of [false, true]) {
  test('preserve the first proposal across abort, submitted = ' + accepted, t => {
    const dir = mkdtempSync(join(tmpdir(), 'kickoff-observer-'));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    const file = join(dir, 'example');
    const handlers = {};
    const submit = observeKickoff({ on(event, fn) { handlers[event] = fn; } }, file);
    const args = { verdict: 'REJECT', rationale: '長'.repeat(accepted ? 1024 : 1025) };
    const message = { role: 'assistant', stopReason: 'toolUse', usage: { totalTokens: 33 }, thinkingLevel: 'high',
      model: 'synthetic', content: [{ type: 'text', text: 'unrecorded' },
        { type: 'toolCall', name: 'submit_result', arguments: args }] };
    handlers.message_end({ message });
    if (accepted) submit(args);
    handlers.tool_execution_end({ toolName: 'submit_result', isError: !accepted,
      result: { content: [{ type: 'text', text: accepted ? 'Recorded' : 'Validation failed' }] } });
    handlers.message_end({ message: { ...message, content: [], usage: {}, stopReason: 'aborted' } });
    const read = suffix => JSON.parse(readFileSync(file + suffix, 'utf8'));
    assert.deepEqual(read('.proposal'), args);
    assert.equal(read('.first').usage.totalTokens, 33);
    assert.equal(read('.first').thinkingLevel, 'high');
    assert.equal(existsSync(file + '.submitted'), accepted);
    if (accepted) assert.deepEqual(read('.submitted'), args);
    const events = readFileSync(file + '.events', 'utf8');
    assert.ok(!events.includes('unrecorded'));
    const rows = events.trim().split('\n').map(line => JSON.parse(line));
    assert.equal(rows[1].kind, accepted ? 'ok' : 'schema');
    assert.equal(rows[2].stop, 'aborted');
  });
}
