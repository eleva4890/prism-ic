// For isolated, synthetic, single-turn evaluations only. No prompts, free text or reasoning traces.
import { appendFileSync, writeFileSync } from 'node:fs';

export function observeKickoff(pi, path) {
  const save = (key, data) => writeFileSync(path + '.' + key, JSON.stringify(data), { flag: 'wx', mode: 0o600 });
  const log = data => appendFileSync(path + '.events', JSON.stringify(data) + '\n', { mode: 0o600 });
  let first = true;
  pi.on('message_end', ({ message: m }) => {
    if (m.role !== 'assistant') return;
    const calls = m.content.filter(c => c.type === 'toolCall');
    const meta = {
      event: 'assistant', stop: m.stopReason, usage: m.usage,
      provider: m.provider, model: m.model, thinkingLevel: m.thinkingLevel,
      toolCalls: calls.map(c => ({ submit: c.name === 'submit_result', parseError: !!c.argumentsError })),
      hasText: m.content.some(c => c.type === 'text'), error: !!m.errorMessage,
    };
    log(meta);
    if (!first) return;
    first = false;
    save('first', meta);
    const [call] = calls;
    if (calls.length === 1 && call.name === 'submit_result' && call.arguments && typeof call.arguments === 'object') {
      save('proposal', call.arguments);
    }
  });
  pi.on('tool_execution_end', e => {
    const text = e.result?.content?.find(c => c.type === 'text')?.text ?? '';
    // Classify Pi transport diagnostics only. An off-line schema check supplies the field errors.
    const kind = !e.isError ? 'ok' : text.includes('Validation failed') ? 'schema'
      : text.includes('Invalid arguments') ? 'arguments' : 'other';
    log({ event: 'tool', submit: e.toolName === 'submit_result', error: e.isError, kind });
  });
  pi.on('turn_end', e => log({ event: 'turn_end', stop: e.message?.stopReason, tools: e.toolResults?.length }));
  // Call only from submit_result.execute, after Pi validates its arguments.
  return args => save('submitted', args);
}
