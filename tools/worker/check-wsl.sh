#!/usr/bin/env bash
# Dedicated WSL acceptance snapshot. No model calls, credentials or production Gatekeeper.
set -euo pipefail
export PATH=/usr/bin:/bin
cd /opt/prism-acceptance
if [[ ${WSL_DISTRO_NAME-} != PRISM || $(id -un) != prism-worker || -x /home/prism-gate ||
      -w . || -w /etc/prism-acceptance || -w /etc/prism-acceptance/worker-image ]]; then
  echo 'Expected the dedicated PRISM Worker account and an administrator-owned snapshot.' >&2
  exit 2
fi
[[ $# -le 1 && ( ${1-} == '' || ${1-} == --host ) ]] || exit 2
export PRISM_WORKER_IMAGE
PRISM_WORKER_IMAGE=$(cat /etc/prism-acceptance/worker-image)
socket="/run/user/$(id -u)/docker.sock"
# WSL can start the command before the lingering user service has finished starting.
for _ in {1..30}; do
  if [[ -S $socket ]] && timeout 2 docker --host "unix://$socket" info >/dev/null 2>&1; then break; fi
  sleep 1
done
exec 9>"/run/user/$(id -u)/prism-acceptance.lock"
flock -n 9 || { echo 'Acceptance already running.' >&2; exit 2; }
export PRISM_CLI="$PWD/packages/prism-cli/.venv/bin/prism"
export PI_NODE_MODULES="$PWD/ci/pi/node_modules"
export PATH="$PWD/packages/prism-cli/.venv/bin:$PATH"
export PI_OFFLINE=1 npm_config_offline=true PYTHONDONTWRITEBYTECODE=1
node packages/pi-extension/worker-check.mjs
node tools/worker/accept.mjs
if [[ ${1-} == --host ]]; then
  (cd packages/pi-extension && PRISM_TEST_ROOTLESS=1 node tests/host.mjs)
fi
left=$(docker --host "unix://$socket" ps -aq --filter name=prism-worker-)
[[ -z $left ]]
echo 'PASS PRISM WSL offline acceptance, no remaining Worker containers'
