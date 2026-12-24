// Test-only substitution of the launcher. Executes the real job loop even on CI without Docker.
import {registerHooks} from 'node:module';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {runFlags, nodeArgs} from '../functions/docker.ts';

registerHooks({ resolve(id, context, next) {
  if (id === './docker.ts' && context.parentURL === new URL('../functions/worker.ts', import.meta.url).href) {
    return {shortCircuit: true, url: import.meta.url};
  }
  return next(id, context);
}});

let override;
export function nextChild(code) { override = code; }
export function launch() {
  const image = process.env.PRISM_TEST_DOCKER_IMAGE;
  const options = {env: {PATH: '/usr/bin:/bin'}, cwd: '/', stdio: ['pipe','pipe','ignore']};
  const code = override;
  override = undefined;
  if (image && !/^sha256:[0-9a-f]{64}$/.test(image)) throw Error('Invalid test image');
  const child = code ? spawn(process.execPath, ['-e', code], options) : image ?
    spawn('/usr/bin/docker', ['--host', 'unix:///var/run/docker.sock', 'run', '--rm', '-i', ...runFlags(), image, ...nodeArgs], options) :
    spawn(process.execPath, [fileURLToPath(new URL('../worker.mjs', import.meta.url))], options);
  return {child, stop() { child.stdin.destroy(); if (child.exitCode === null) child.kill(); }};
}
