#!/usr/bin/env bash
# Only for disposable Ubuntu runners in the PRISM regression workflow.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_OS:-} == Linux ]]
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends bubblewrap apparmor "$@"

probe() {
  "$1" --unshare-all --die-with-parent --new-session --cap-drop ALL \
    --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
    --proc /proc --dev /dev -- /usr/bin/true
}
if probe /usr/bin/bwrap; then
  exit 0
fi

# Ubuntu's restricted user namespaces can prevent bwrap from setting up
# loopback. Grant userns only to a root-owned copy of the packaged binary.
# Keep the host policy, network isolation and capability drop in effect.
dir=/usr/local/lib/prism-ci
sudo install -d -m 0755 -o root -g root "$dir"
sudo install -m 0755 -o root -g root /usr/bin/bwrap "$dir/bwrap"
sudo apparmor_parser -r <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>
profile prism-ci-bwrap /usr/local/lib/prism-ci/bwrap flags=(unconfined) {
  userns,
}
PROFILE
probe "$dir/bwrap"
echo "$dir" >> "$GITHUB_PATH"
