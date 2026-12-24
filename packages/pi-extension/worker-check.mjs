import {probe} from './functions/docker.ts';

try {
  probe();
  console.log('PRISM Worker OK (rootless, no network, cgroup v2, seccomp, isolated workspace)');
} catch (error) {
  console.error(error.message.startsWith('PRISM Worker blocked:') ? error.message :
    'PRISM Worker blocked: check the dedicated account, Docker socket, resource delegation and pinned image');
  process.exitCode = 2;
}
