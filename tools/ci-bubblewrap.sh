#!/usr/bin/env bash
# Only for disposable Ubuntu runners in the PRISM regression workflow.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_OS:-} == Linux ]]
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends bubblewrap apparmor "$@"

probe() {
  # The toolchain diagnostics deliberately discard custom PATH entries.
  PATH=/usr/bin:/bin bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL \
    --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
    --proc /proc --dev /dev -- /usr/bin/true
}
if probe; then
  exit 0
fi

# Only the packaged bwrap needs userns to configure the isolated loopback
# on Ubuntu. Do not disable user namespace restrictions across the runner.
sudo apparmor_parser -r <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>
profile prism-ci-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
PROFILE
probe
