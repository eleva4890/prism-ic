#!/usr/bin/env bash
# Build only from a trusted release and its system Node. No project build context.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
[[ $(/usr/bin/node -p 'process.versions.node') == 22.23.3 ]]
case "${1-}" in
  --local-test) socket=/var/run/docker.sock ;;
  '') [[ $(id -un) == prism-worker ]]; socket=/run/user/$(id -u)/docker.sock ;;
  *) exit 2 ;;
esac
engine=(/usr/bin/docker --host "unix://$socket")
if [[ -z ${1-} ]]; then
  "${engine[@]}" info --format '{{json .SecurityOptions}}' | grep -q '"name=rootless"'
fi
sha=$(cat packages/pi-extension/{isolation,worker}.mjs | sha256sum)
tar -cf - -C tools/worker Dockerfile -C ../../packages/pi-extension isolation.mjs worker.mjs -C /usr/bin node |
  "${engine[@]}" build --network=none --pull=false --build-arg "WORKER_SHA=${sha%% *}" --quiet -
