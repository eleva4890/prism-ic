// Runs inside the image before the role loop receives any data.
import { readFileSync, readdirSync, existsSync, statfsSync } from 'node:fs';
const read = name => readFileSync(name, 'utf8').trim();
const check = value => { if (!value) throw Error('Worker isolation unavailable'); };
const status = read('/proc/self/status');
check(process.getuid() === 65532 && process.getgid() === 65532);
for (const cap of ['CapPrm', 'CapBnd', 'CapEff', 'CapAmb']) check(new RegExp('^' + cap + ':\\s+0+$', 'm').test(status));
check(/^NoNewPrivs:\s+1$/m.test(status) && /^Seccomp:\s+2$/m.test(status));
check(readdirSync('/sys/class/net').join() === 'lo');
for (const path of ['/var/run/docker.sock', '/mnt/c', '/mnt/wsl', '/run/WSL', '/dev/bus/usb', '/dev/hidraw0', '/dev/tpm0']) {
  check(!existsSync(path));
}
const mounts = read('/proc/self/mounts').split('\n').map(line => line.split(' '));
const options = path => mounts.find(row => row[1] === path)[3].split(',');
check(options('/').includes('ro'));
check(['rw', 'noexec', 'nosuid', 'nodev'].every(opt => options('/work').includes(opt)));
const work = statfsSync('/work');
check(work.type === 0x01021994 && work.bsize * work.blocks <= 16 * 1024 * 1024);
const max = key => read('/sys/fs/cgroup/' + key);
check(+max('pids.max') <= 32 && +max('memory.max') <= 268435456 && +max('memory.swap.max') === 0);
const [quota, period] = max('cpu.max').split(' ').map(Number);
check(quota > 0 && quota <= period);
const rawTimeout = Number(process.env.PRISM_WORKER_TIMEOUT_MS);
const workerTimeoutMs = Number.isFinite(rawTimeout) && rawTimeout > 0
  ? Math.max(60_000, Math.min(3_720_000, Math.trunc(rawTimeout)))
  : 720_000;
setTimeout(() => process.exit(124), workerTimeoutMs).unref();
