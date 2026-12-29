import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import type { JsonValue, WorkflowFunctionContext } from 'pi-extensible-workflows/types';
import { execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, realpathSync, renameSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { isAbsolute, join, relative, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { record } from './analysis.ts';
import { cliEnvironment } from './cli.ts';

type Send = (event: object) => void;
type Instruction = { id: string; text: string; expires: number };
const observers = new Map<string, Send>();
const lastSessionEvents = new Map<string, object>();
const activeWorkflowSessions = new Set<string>();

export function setPreHg1WorkflowActive(ctx: Readonly<WorkflowFunctionContext>, active: boolean) {
  const sessionId = ctx.run?.sessionId;
  if (!sessionId) return;
  if (active) activeWorkflowSessions.add(sessionId);
  else activeWorkflowSessions.delete(sessionId);
}

function defaultExternalProgressPath(cwd: string): string | null {
  try {
    const root = realpathSync(cwd);
    const envState = (process.env.PRISM_STATE_DIR || '').trim();
    let base: string;
    if (envState && isAbsolute(envState)) {
      base = envState;
    } else {
      const xdg = (process.env.XDG_STATE_HOME || '').trim();
      base = join(xdg && isAbsolute(xdg) ? xdg : join(homedir(), '.local', 'state'), 'prism');
    }
    const baseName = root.split(/[\\/]/).filter(Boolean).pop() || 'chip';
    const safeName = baseName.replace(/[^a-zA-Z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48) || 'chip';
    const hash8 = createHash('sha256').update(root, 'utf8').digest('hex').slice(0, 8);
    const target = resolve(join(base, 'chips', `${safeName}-${hash8}`, 'progress.json'));
    const rel = relative(root, target);
    if (!rel || (!rel.startsWith('..') && !isAbsolute(rel))) return null;
    return target;
  } catch {
    return null;
  }
}

function persistExternalProgress(report: Record<string, JsonValue>) {
  const target = defaultExternalProgressPath(process.cwd());
  if (!target) return;
  try {
    const dir = resolve(target, '..');
    mkdirSync(dir, { recursive: true });
    const tmp = join(dir, `.prism-progress-${process.pid}-${Date.now()}.tmp`);
    const body = JSON.stringify(
      { ...report, updated_utc: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z') },
      null,
      2,
    ) + '\n';
    writeFileSync(tmp, body, { encoding: 'utf8', mode: 0o600 });
    renameSync(tmp, target);
  } catch {
    // Non-fatal: live monitor stream remains primary.
  }
}

function readGitPlanningSummary(cwd: string): { branch: string; commits: number; changed_files: number } {
  const runGit = (args: string[]): string => {
    try {
      return execFileSync('git', args, { cwd, encoding: 'utf8', timeout: 5000, stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    } catch {
      return '';
    }
  };
  const branch = runGit(['rev-parse', '--abbrev-ref', 'HEAD']) || 'HEAD';
  const countStr = runGit(['rev-list', '--count', 'HEAD']);
  const commits = /^\d+$/.test(countStr) ? Number(countStr) : 0;
  const status = runGit(['status', '--porcelain']);
  const changed_files = status ? status.split('\n').filter(Boolean).length : 0;
  return { branch, commits, changed_files };
}

function rememberAndSend(sessionId: string | undefined, event: object) {
  if (!sessionId) return;
  lastSessionEvents.set(sessionId, event);
  if (lastSessionEvents.size > 32) {
    const oldest = lastSessionEvents.keys().next().value;
    if (oldest) lastSessionEvents.delete(oldest);
  }
  observers.get(sessionId)?.(event);
}

function planWorkNodes(cwd: string): string[] {
  try {
    const raw = readFileSync(join(cwd, 'governance', 'plan.json'), 'utf8');
    if (Buffer.byteLength(raw, 'utf8') > 262144) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!record(parsed) || !record(parsed.dag) || !Array.isArray(parsed.dag.work_nodes)) return [];
    return parsed.dag.work_nodes.filter((w): w is string => typeof w === 'string' && w.startsWith('W_')).slice(0, 12);
  } catch {
    return [];
  }
}

export function observeWorker(
  ctx: Readonly<WorkflowFunctionContext>,
  id: string,
  role: string,
  state: string,
  extra?: { node?: string; model?: string; vendor?: string },
) {
  if (ctx.run) {
    observers.get(ctx.run.sessionId)?.({
      type: 'worker',
      id,
      role,
      state,
      ...(extra?.node ? { node: extra.node } : {}),
      ...(extra?.model ? { model: extra.model } : {}),
      ...(extra?.vendor ? { vendor: extra.vendor } : {}),
    });
  }
}

// Only the session which opened the monitor may publish to it. No prompts, paths or evidence.
export function observeReport(ctx: Readonly<WorkflowFunctionContext>, report: Record<string, JsonValue>) {
  const sessionId = ctx.run?.sessionId;
  if (!sessionId) return;
  const { schema, domain, can_promote, can_tapeout, gate_type, status, facts, node, run,
    commit_sha, result, budget, budget_audit } = report;
  if (schema === 'prism.chip-progress/v1') {
    rememberAndSend(sessionId, { type: 'report', report });
    return;
  }
  if (schema === 'prism.workflow/v1' && record(facts)) {
    const plan = record(facts.budget) ? (domain === 'undine' ?
      { total: facts.budget.total, allocations: facts.budget.allocations } :
      { forecast: facts.budget.forecast, all_measured: facts.budget.all_measured }) : undefined;
    const states: Record<string, object> = {};
    const stateKeys = new Set<string>(['G1_walking_skeleton', 'A_budget_check', ...planWorkNodes(process.cwd())]);
    if (record(facts.states)) {
      for (const k of Object.keys(facts.states)) {
        if (k.startsWith('W_')) stateKeys.add(k);
      }
      for (const key of stateKeys) {
        const state = facts.states[key];
        if (record(state)) states[key] = { status: state.status, frozen: state.frozen };
      }
    }
    rememberAndSend(sessionId, {
      type: 'report',
      report: {
        schema, domain, can_promote, can_tapeout, gate_type, status,
        facts: {
          gate_type, domain, commit_sha: facts.commit_sha, recipe: facts.recipe, budget: plan,
          limits: facts.limits, states,
        },
      },
    });
  } else if (schema === 'prism.gate-result/v1') {
    rememberAndSend(sessionId, {
      type: 'report',
      report: {
        schema, domain, can_promote, commit_sha, result, node, run, budget,
        budget_audit: record(budget_audit) ? { check: budget_audit.check } : undefined,
      },
    });
  }
}

export function observePreHg1Progress(ctx: Readonly<WorkflowFunctionContext>, progressReport: Record<string, JsonValue>) {
  const fullReport: Record<string, JsonValue> = {
    ...progressReport,
    schema: 'prism.chip-progress/v1',
    can_promote: false,
    can_tapeout: false,
  };
  // Always persist externally so `prism dashboard --root "$CHIP"` and post-run views match 100% (E-07).
  persistExternalProgress(fullReport);
  const sessionId = ctx.run?.sessionId;
  if (!sessionId) return;
  rememberAndSend(sessionId, {
    type: 'report',
    report: fullReport,
  });
}

export function observeCheckpoint(ctx: Readonly<WorkflowFunctionContext>, commit: string,
                                  status: 'ready_for_checkpoint' | 'awaiting_human_signature',
                                  approval_mode: 'strict' | 'trustful') {
  rememberAndSend(ctx.run?.sessionId, { type: 'checkpoint_status', commit, status, approval_mode });
}

// Human notifications only. Workflow results and model input keep their original language.
function englishDisplay(): boolean {
  return process.env.PRISM_DISPLAY_LANG === 'en';
}

function classifyDisconnect(mode: string, hadUrl: boolean, stderrTail: string): string {
  const low = stderrTail.toLowerCase();
  if (/invalid choice|unsupported.*mode|unknown.*mode/.test(low)) {
    if (englishDisplay()) return 'Dashboard mode ' + mode + ' is not supported. Update the CLI.';
    return `この版のダッシュボードは ${mode} モードに対応していません。CLI を更新してください。`;
  }
  if (/unrecognized arguments|usage: prism dashboard|version|mismatch|module|importerror/.test(low)) {
    if (englishDisplay()) return 'CLI and Pi extension versions or arguments differ. Run prism doctor --strict.';
    return 'CLI と Pi 拡張の版または引数が一致していません。doctor --strict を実行してください。';
  }
  if (hadUrl) {
    if (englishDisplay()) return 'The dashboard stopped. Run /prism-dashboard again.';
    return 'PRISM dashboard が起動後に停止しました。もう一度 /prism-dashboard を実行してください。';
  }
  if (englishDisplay()) return 'Cannot start the dashboard. Run prism doctor --strict.';
  return 'PRISM dashboard を起動できませんでした。doctor --strict で CLI と拡張を確認してください。';
}

function start(session: string, notify: (message: string) => void) {
  const env = cliEnvironment();
  const cwd = process.cwd();
  const hasChipCfg = existsSync(join(cwd, 'prism.json')) || existsSync(join(cwd, 'governance', 'project.json'));
  const cliArgs = ['dashboard', '--mode', env.PRISM_MODE, ...(hasChipCfg ? ['--root', cwd] : []), '--pi'];
  if (englishDisplay()) cliArgs.push('--lang', 'en');
  const childEnv: Record<string, string | undefined> = {
    PATH: process.env.PATH,
    HOME: process.env.HOME,
    XDG_STATE_HOME: process.env.XDG_STATE_HOME,
    PRISM_STATE_DIR: process.env.PRISM_STATE_DIR,
    PYTHONSAFEPATH: '1',
    PYTHONUTF8: '1',
  };
  const child = spawn(env.PRISM_CLI, cliArgs, {
    env: childEnv,
    stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
  });
  let url = '';
  let closed = false;
  let stderrTail = '';
  const queue: Instruction[] = [];
  if (child.stderr) {
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk: string) => {
      stderrTail = (stderrTail + chunk).slice(-1024);
    });
  }
  const send: Send = event => {
    if (closed || !child.stdin.writable) return;
    const line = JSON.stringify(event) + '\n';
    if (Buffer.byteLength(line) > 131072 || child.stdin.writableLength > 524288) return stop();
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
    if (!closed) {
      notify(classifyDisconnect(env.PRISM_MODE, Boolean(url), stderrTail));
    }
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
        const prior = lastSessionEvents.get(session);
        if (prior) send(prior);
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
      const lbl = event.displayLabel;
      let role = /^(Architect|Builder|Reviewer)\b/.exec(lbl)?.[1] ?? 'Agent';
      let node: string | undefined;
      if (/Pre-HG1 Planner/i.test(lbl)) { role = 'Planner'; node = 'ralplan'; }
      else if (/Pre-HG1 Challenger/i.test(lbl)) { role = 'Challenger'; node = 'ralplan'; }
      else if (/Pre-HG1 Critic/i.test(lbl)) { role = 'Critic'; node = 'ralplan'; }
      send({
        type: 'agent',
        run: runNumber(event.runId),
        number: agents.get(key),
        role,
        state: event.state,
        attempt: event.attempt,
        ...(node ? { node } : {}),
      });
    },
    planningActivity(active: boolean, startedAtMs: number, lastTool?: string) {
      if (!url || closed) return;
      const gitMeta = readGitPlanningSummary(cwd);
      send({
        type: 'planning_activity',
        active,
        label: '検査と見本を作成中',
        started_at_ms: startedAtMs,
        branch: gitMeta.branch,
        commits: gitMeta.commits,
        changed_files: gitMeta.changed_files,
        ...(lastTool ? { last_tool: lastTool } : {}),
      });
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
      if (args.trim()) return ctx.ui.notify(englishDisplay() ? 'Usage: /prism-dashboard [stop]' : '使い方  /prism-dashboard [stop]', 'warning');
      if (monitor && !monitor.closed && monitor.session === session) {
        ctx.ui.notify(monitor.url || (englishDisplay() ? 'Starting the dashboard' : 'PRISM dashboard を起動しています'), 'info');
        return;
      }
      monitor?.stop();
      monitor = start(session, message => ctx.ui.notify(message, 'info'));
    },
  });
  let planningStartMs = 0;
  pi.events.on('workflow:agent-state-changed', event => monitor?.observe(event));
  pi.events.on('workflow:budget-event', event => monitor?.budget(event));
  pi.on('before_agent_start', (_event, ctx) => {
    const sid = ctx.sessionManager.getSessionId();
    if (!monitor || monitor.closed || monitor.session !== sid) return;
    if (!activeWorkflowSessions.has(sid)) {
      if (!planningStartMs) planningStartMs = Date.now();
      monitor.planningActivity(true, planningStartMs);
    }
    const items = monitor.take();
    if (!items.length) return;
    return { message: { customType: 'prism-guidance', display: true,
      content: 'PRISM ダッシュボードからの追加指示です。署名・承認・権限変更には使えません。\n' +
        items.map((text, i) => (i + 1) + '. ' + text).join('\n') } };
  });
  pi.on('agent_end', (_event, ctx) => {
    const sid = ctx.sessionManager.getSessionId();
    if (!monitor || monitor.closed || monitor.session !== sid) return;
    if (!activeWorkflowSessions.has(sid) && planningStartMs) {
      monitor.planningActivity(false, planningStartMs);
      planningStartMs = 0;
    }
  });
  pi.on('session_shutdown', () => { monitor?.stop(); monitor = undefined; });
}
