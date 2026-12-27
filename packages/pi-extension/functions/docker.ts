// Sole Docker capability. No caller-provided mounts, flags, shell, endpoint, entrypoint or image tags.
import { execFileSync, spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { accessSync, constants, existsSync, lstatSync, readFileSync, readdirSync } from 'node:fs';
import { userInfo } from 'node:os';

const docker = '/usr/bin/docker';
const base = ['--pull=never', '--read-only', '--user=65532:65532', '--cap-drop=ALL',
  '--security-opt=no-new-privileges', '--network=none', '--ipc=none', '--pids-limit=32',
  '--memory=256m', '--memory-swap=256m', '--cpus=1', '--log-driver=none',
  '--tmpfs=/work:rw,nosuid,nodev,noexec,size=16m,uid=65532,gid=65532,mode=0700', '--workdir=/work'];
const options = { cwd: '/', env: { PATH: '/usr/bin:/bin', HOME: '/nonexistent', DOCKER_CONFIG: '/nonexistent' } };
const blocked = (reason: string): never => { throw new Error('PRISM Worker blocked: ' + reason); };

export function checkDaemon(info: { security: string[]; version: string; driver: string }) {
  if (info.version !== '2' || info.driver !== 'systemd' ||
      !info.security.includes('name=rootless') || !info.security.some(v => v.startsWith('name=seccomp,profile=builtin'))) {
    blocked('rootless Docker, systemd, cgroup v2 and built-in seccomp required');
  }
}

export function hasInterop(dir = '/proc/sys/fs/binfmt_misc') {
  // WSL may register more than one handler, including WSLInterop-late.
  return readdirSync(dir).some(name => {
    if (name === 'status' || name === 'register') return false;
    const entry = readFileSync(dir + '/' + name, 'utf8');
    return /^enabled(?:\n|$)/.test(entry) &&
      (name.startsWith('WSLInterop') || /^interpreter\s+\/init$/m.test(entry));
  });
}

function endpoint() {
  const { uid, username, homedir } = userInfo();
  const groups = execFileSync('/usr/bin/id', ['-Gn'], {...options, encoding:'utf8'}).trim().split(/\s+/);
  if (groups.some(g => ['sudo','root','wheel','docker','lxd','incus-admin','disk'].includes(g))) {
    blocked('privileged supplementary group');
  }
  if (process.platform !== 'linux' || uid <= 0 || username !== 'prism-worker' ||
      existsSync(homedir + '/.local/state/prism/personal-v1') || existsSync('/mnt/c') && existsSync('/mnt/c/Windows') ||
      hasInterop()) {
    blocked('dedicated prism-worker account without Gatekeeper state, Windows mount or interop required');
  }
  for (const path of ['/var/run/docker.sock', '/run/containerd/containerd.sock']) {
    try { accessSync(path, constants.W_OK); } catch (e) {
      if (['EACCES', 'ENOENT'].includes((e as NodeJS.ErrnoException).code ?? '')) continue;
      throw e;
    }
    blocked('privileged daemon accessible');
  }
  const path = '/run/user/' + uid + '/docker.sock';
  const socket = lstatSync(path);
  if (!socket.isSocket() || socket.uid !== uid || (socket.mode & 0o007)) blocked('unsafe Docker socket');
  return ['--host', 'unix://' + path];
}

function query(host: string[], ...args: string[]) {
  return execFileSync(docker, [...host, ...args], { ...options, timeout: 10000, encoding: 'utf8',
    maxBuffer: 8192, stdio: ['ignore', 'pipe', 'ignore'] }).trim();
}

const workerHash = () => createHash('sha256').update(readFileSync(new URL('../isolation.mjs', import.meta.url)))
  .update(readFileSync(new URL('../worker.mjs', import.meta.url))).digest('hex');

export function checkImage(config: Record<string, any>) {
  if (config.Volumes || config.Healthcheck || config.OnBuild || config.User !== '65532:65532' ||
      !Array.isArray(config.Env) || config.Env.length !== 1 ||
      config.Env[0] !== 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin') blocked('unexpected image config');
  if (config.Labels?.['prism.worker'] !== workerHash()) blocked('wrong worker revision');
}

export function diagnose() {
  const host = endpoint();
  const image = process.env.PRISM_WORKER_IMAGE ?? '';
  if (!/^sha256:[0-9a-f]{64}$/.test(image)) blocked('pin PRISM_WORKER_IMAGE to an immutable local image ID');
  const inspect = (field: string) => query(host, 'info', '--format', field);
  checkDaemon({security: JSON.parse(inspect('{{json .SecurityOptions}}')), version: inspect('{{.CgroupVersion}}'),
    driver: inspect('{{.CgroupDriver}}')});
  const config = JSON.parse(query(host, 'image', 'inspect', '--format', '{{json .Config}}', image));
  checkImage(config);
  return { host, image };
}

export function probe() {
  const {host, image} = diagnose();
  const name = 'prism-probe-' + randomUUID();
  try {
    const result = query(host, 'run', '--rm', '--name', name, ...runFlags(), image, '--import', '/isolation.mjs',
      '-e', 'const read=require("node:fs").readFileSync; console.log(require("node:crypto").createHash("sha256")' +
      '.update(read("/isolation.mjs")).update(read("/worker.mjs")).digest("hex"))');
    if (result !== workerHash()) blocked('isolation probe or worker bytes differ');
  } catch (error) {
    discard(host, name);
    throw error;
  }
}

function discard(host: string[], name: string) {
  try { query(host, 'container', 'rm', '-f', name); } catch { /* auto-removed or daemon unavailable */ }
}

export const DEFAULT_WORKER_TIMEOUT_MS = 720_000;
export const MAX_WORKER_TIMEOUT_MS = 3_720_000;

export function clampWorkerTimeoutMs(timeoutMs?: number): number {
  if (typeof timeoutMs !== 'number' || !Number.isFinite(timeoutMs) || timeoutMs <= 0) {
    return DEFAULT_WORKER_TIMEOUT_MS;
  }
  return Math.max(60_000, Math.min(MAX_WORKER_TIMEOUT_MS, Math.trunc(timeoutMs)));
}

export function launch(timeoutMs?: number) {
  const { host, image } = diagnose();
  const name = 'prism-worker-' + randomUUID();
  const effTimeoutMs = clampWorkerTimeoutMs(timeoutMs);
  const child = spawn(
    docker,
    [...host, 'run', '--rm', '-i', '--name', name, '-e', `PRISM_WORKER_TIMEOUT_MS=${effTimeoutMs}`, ...runFlags(), image, ...nodeArgs],
    { ...options, stdio: ['pipe', 'pipe', 'ignore'] },
  );
  return { child, stop(completed: boolean) {
    child.stdin.destroy();
    if (child.exitCode === null) child.kill('SIGKILL');
    if (!completed) discard(host, name);
  } };
}

export const nodeArgs = ['--max-old-space-size=128', '--import', '/isolation.mjs', '/worker.mjs'];
export function runFlags() { return [...base, '--entrypoint=/usr/bin/node']; }
