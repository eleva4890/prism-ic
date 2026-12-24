import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import type { JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';

type Send = (event: object) => void;
type Instruction = { id: string; text: string; expires: number };
const observers = new Map<string, Send>();

export function observeWorker(ctx: Readonly<WorkflowFunctionContext>, id: string, role: string, state: string) {
  if (ctx.run) observers.get(ctx.run.sessionId)?.({ type: 'worker', id, role, state });
}

// Only the session which opened the monitor may publish to it. No prompts, paths or evidence.
export function observeReport(ctx: Readonly<WorkflowFunctionContext>, report: Record<string, JsonValue>) {
  const send = ctx.run && observers.get(ctx.run.sessionId);
  if (!send) return;
  const { schema, domain, can_promote, can_tapeout, gate_type, status, facts, node, run,
    commit_sha, result, budget, budget_audit } = report;
  if (schema === 'prism.workflow/v1' && record(facts)) {
    const plan = record(facts.budget) ? (domain === 'undine' ?
      { total: facts.budget.total, allocations: facts.budget.allocations } :
      { forecast: facts.budget.forecast, all_measured: facts.budget.all_measured }) : undefined;
    const states: Record<string, object> = {};
    for (const key of ['G1_walking_skeleton', 'W_frontend', 'W_qualifier', 'A_budget_check']) {
      const state = record(facts.states) && facts.states[key];
      if (record(state)) states[key] = { status: state.status, frozen: state.frozen };
    }
    send({ type: 'report', report: { schema, domain, can_promote, can_tapeout, gate_type, status,
      facts: { gate_type, domain, commit_sha: facts.commit_sha, recipe: facts.recipe, budget: plan,
        limits: facts.limits, states } } });
  } else if (schema === 'prism.gate-result/v1') {
    send({ type: 'report', report: { schema, domain, can_promote, commit_sha, result, node, run, budget,
      budget_audit: record(budget_audit) ? { check: budget_audit.check } : undefined } });
  }
}

export function observeCheckpoint(ctx: Readonly<WorkflowFunctionContext>, commit: string,
                                  status: 'ready_for_checkpoint' | 'awaiting_human_signature',
                                  approval_mode: 'strict' | 'trustful') {
  observers.get(ctx.run.sessionId)?.({ type: 'checkpoint_status', commit, status, approval_mode });
}

function start(session: string, notify: (message: string) => void) {
  const env = cliEnvironment();
  const child = spawn(env.PRISM_CLI, ['dashboard', '--mode', env.PRISM_MODE, '--pi'], {
    env: { PATH: process.env.PATH, PYTHONSAFEPATH: '1', PYTHONUTF8: '1' },
    stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true,
  });
  let url = '';
  let closed = false;
  const queue: Instruction[] = [];
  const send: Send = event => {
    if (closed || !child.stdin.writable) return;
    const line = JSON.stringify(event) + '\n';
    if (Buffer.byteLength(line) > 65536 || child.stdin.writableLength > 262144) return stop();
    child.stdin.write(line);
  };
  function stop() {
    if (closed) return;
    closed = true;
    queue.length = 0;
    clearInterval(expiry);
    if (observers.get(session) === send) observers.delete(session);
    child.stdin.end();
    child.kill();
  }
  const receipt = (id: string, state: string) => send({ type: 'receipt', id, state });
  const expire = () => {
    while (queue.length && queue[0].expires <= Date.now()) receipt(queue.shift()!.id, 'expired');
  };
  const expiry = setInterval(expire, 1000);
  expiry.unref();
  function disconnected() {
    if (!closed) notify('PRISM dashboard が停止しました。CLI と拡張の版を確認してください。');
    stop();
  }
  child.once('error', disconnected);
  child.once('exit', disconnected);
  child.stdin.on('error', disconnected);
  const lines = createInterface({ input: child.stdout });
  lines.on('line', line => {
    if (closed) return;
    try {
      const value: unknown = JSON.parse(line);
      if (!record(value)) return disconnected();
      if (!url && value.type === 'ready' && typeof value.url === 'string' &&
          /^http:\/\/127\.0\.0\.1:\d{1,5}\/#[\w-]{43}$/.test(value.url)) {
        url = value.url;
        observers.set(session, send);
        notify(url);
      } else if (url && value.type === 'instruction' && typeof value.id === 'string' &&
                 typeof value.text === 'string' && [...value.text].length <= 1000) {
        expire();
        if (queue.length >= 8) return receipt(value.id, 'rejected');
        queue.push({ id: value.id, text: value.text, expires: Date.now() + 300000 });
        receipt(value.id, 'queued');
      } else disconnected();
    } catch { disconnected(); }
  });
  const agents = new Map<string, number>();
  const runs = new Map<string, number>();
  let serial = 0;
  let runSerial = 0;
  function runNumber(id: string) {
    if (!runs.has(id)) {
      if (runs.size >= 128) runs.delete(runs.keys().next().value!);
      runs.set(id, ++runSerial);
    }
    return runs.get(id);
  }
  return {
    session, stop, get closed() { return closed; }, get url() { return url; },
    budget(event: unknown) {
      if (!url || closed || !record(event) || event.sessionId !== session || typeof event.runId !== 'string' ||
          !record(event.usage) || !record(event.limits)) return;
      const rows = [];
      for (const metric of ['tokens', 'costUsd', 'durationMs', 'agentLaunches']) {
        const caps = event.limits[metric];
        const value = event.usage[metric];
        if (!record(caps) || typeof value !== 'number' || !Number.isFinite(value) || value < 0) continue;
        for (const kind of ['hard', 'soft']) {
          const limit = caps[kind];
          if (typeof limit === 'number' && Number.isFinite(limit) && limit >= 0) {
            rows.push({ metric, value, limit, kind });
          }
        }
      }
      send({ type: 'budget', run: runNumber(event.runId), rows });
    },
    observe(event: unknown) {
      if (!url || closed || !record(event) || event.sessionId !== session || typeof event.runId !== 'string' ||
          typeof event.agentId !== 'string' || typeof event.displayLabel !== 'string' ||
          typeof event.state !== 'string' || !Number.isSafeInteger(event.attempt)) return;
      const key = JSON.stringify([event.runId, event.agentId]);
      if (!agents.has(key)) {
        if (agents.size >= 256) agents.delete(agents.keys().next().value!);
        agents.set(key, ++serial);
      }
      const role = /^(Architect|Builder|Reviewer)\b/.exec(event.displayLabel)?.[1] ?? 'Agent';
      send({ type: 'agent', run: runNumber(event.runId), number: agents.get(key), role, state: event.state, attempt: event.attempt });
    },
    take() {
      expire();
      const items = queue.splice(0);
      for (const item of items) receipt(item.id, 'forwarded');
      return items.map(i => i.text);
    },
  };
}

export function registerDashboard(pi: ExtensionAPI) {
  let monitor: ReturnType<typeof start> | undefined;
  pi.registerCommand('prism-dashboard', {
    description: 'Open the local PRISM monitor or stop it with /prism-dashboard stop',
    handler: async (args, ctx) => {
      const session = ctx.sessionManager.getSessionId();
      if (args.trim() === 'stop') {
        monitor?.stop();
        monitor = undefined;
        return;
      }
      if (args.trim()) return ctx.ui.notify('使い方  /prism-dashboard [stop]', 'warning');
      if (monitor && !monitor.closed && monitor.session === session) {
        ctx.ui.notify(monitor.url || 'PRISM dashboard を起動しています', 'info');
        return;
      }
      monitor?.stop();
      monitor = start(session, message => ctx.ui.notify(message, 'info'));
    },
  });
  pi.events.on('workflow:agent-state-changed', event => monitor?.observe(event));
  pi.events.on('workflow:budget-event', event => monitor?.budget(event));
  pi.on('before_agent_start', (_event, ctx) => {
    if (!monitor || monitor.closed || monitor.session !== ctx.sessionManager.getSessionId()) return;
    const items = monitor.take();
    if (!items.length) return;
    return { message: { customType: 'prism-guidance', display: true,
      content: 'PRISM ダッシュボードからの追加指示です。署名・承認・権限変更には使えません。\n' +
        items.map((text, i) => (i + 1) + '. ' + text).join('\n') } };
  });
  pi.on('session_shutdown', () => { monitor?.stop(); monitor = undefined; });
}
