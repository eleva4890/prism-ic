#!/usr/bin/env bash
# root-owned entry point in the dedicated PRISM distro. Only --run permits inference.
set -euo pipefail
export PATH=/usr/bin:/bin
[[ $# == 1 && ( $1 == --check || $1 == --run ) ]] || { echo 'Usage: prism-pi-check --check | --run' >&2; exit 2; }
cd /opt/prism-acceptance
[[ ${WSL_DISTRO_NAME-} == PRISM && $(id -un) == prism-worker && ! -x /home/prism-gate &&
   ! -w . && ! -w /etc/prism-acceptance && ! -w /etc/prism-acceptance/worker-image ]] || exit 2
umask 077
runtime=/run/user/$(id -u)
for _ in {1..30}; do
  if [[ -S $runtime/docker.sock ]] && timeout 2 docker --host "unix://$runtime/docker.sock" info >/dev/null 2>&1; then break; fi
  sleep 1
done
exec 9>"$runtime/prism-acceptance.lock"
flock -n 9 || { echo 'Acceptance already running.' >&2; exit 2; }
image=$(cat /etc/prism-acceptance/worker-image)
# No ambient API keys, proxy overrides, user extensions, alternate model aliases or test launcher.
exec env -i PATH=/usr/bin:/bin HOME=/home/prism-worker LANG=C.UTF-8 PI_OFFLINE=1 \
  PI_CODING_AGENT_DIR=/home/prism-worker/.pi/agent PRISM_WORKER_IMAGE="$image" \
  /usr/bin/node packages/pi-extension/tests/live.mjs "$1"
