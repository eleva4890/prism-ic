#!/usr/bin/env bash
# Development tools are separate from the two-package deployment lock.
set -euo pipefail
cd "$(dirname "$0")/.."

require_version() {
  if [[ "$2" != "$3" ]]; then
    printf '%s requires %s, got %s\n' "$1" "$3" "$2" >&2
    exit 2
  fi
  printf '%s %s\n' "$1" "$2"
}

require_version ruff "$(ruff --version | awk '{print $2}')" 0.14.10
require_version python "$(python3 -I -c 'import sys; print("%d.%d" % sys.version_info[:2])')" 3.12
require_version mypy "$(python3 -I -m mypy --version | awk '{print $2}')" 1.19.1
require_version types-PyYAML "$(python3 -I -c 'from importlib.metadata import version; print(version("types-PyYAML"))')" 6.0.12.20261220
require_version actionlint "$(actionlint -version | sed -n '1p')" 1.7.7
require_version shellcheck "$(shellcheck --version | awk '/^version:/ {print $2}')" 0.9.0

ruff check packages/prism-cli ci/undine ci/uid_handoff.py tools/yubikey tools/hg1_postmerge formal
(
  cd packages/prism-cli
  python3 -I -m mypy --check-untyped-defs --ignore-missing-imports --explicit-package-bases \
    prism_core prism_runtime adapters ../../ci/uid_handoff.py ../../tools/yubikey/*.py ../../tools/hg1_postmerge/build.py ../../formal/prover.py
  # Each proof package has its own check.py module.
  for package in hg1 hg2 budget dag; do
    MYPYPATH=../../formal python3 -I -m mypy --check-untyped-defs --ignore-missing-imports --explicit-package-bases "../../formal/$package/check.py"
  done
)
actionlint .github/workflows/*.yml
shellcheck tools/check-static.sh tools/hg1_postmerge/run.sh.in tools/worker/*.sh packages/pi-extension/start.sh ci/undine/guest-hook ci/undine/guest-hg2 ci/undine/guest-bank ci/undine/guest-init ci/undine/guest-network
node --check tools/worker/accept.mjs
node --check packages/pi-extension/tests/live.mjs
