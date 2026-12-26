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

log_dir=$(mktemp -d)
trap 'rm -rf "$log_dir"' EXIT

declare -a pids=()
declare -a names=()

launch() {
  local label="$1"
  shift
  "$@" >"$log_dir/$label.log" 2>&1 &
  pids+=("$!")
  names+=("$label")
}

run_mypy_main() {
  local cache_dir="$1"
  cd packages/prism-cli
  python3 -I -m mypy --cache-dir "$cache_dir" --check-untyped-defs --ignore-missing-imports --explicit-package-bases \
    prism_core prism_runtime adapters ../../ci/uid_handoff.py ../../tools/yubikey/*.py ../../tools/hg1_postmerge/build.py ../../tools/run_tests_parallel.py ../../formal/prover.py
}

run_mypy_pkg() {
  local cache_dir="$1"
  local pkg="$2"
  cd packages/prism-cli
  MYPYPATH=../../formal python3 -I -m mypy --cache-dir "$cache_dir" --check-untyped-defs --ignore-missing-imports --explicit-package-bases \
    "../../formal/$pkg/check.py"
}

run_lint_shell() {
  actionlint .github/workflows/*.yml
  shellcheck tools/check-static.sh tools/hg1_postmerge/run.sh.in tools/worker/*.sh packages/pi-extension/start.sh ci/undine/guest-hook ci/undine/guest-hg2 ci/undine/guest-bank ci/undine/guest-init ci/undine/guest-network
  node --check tools/worker/accept.mjs
  node --check packages/pi-extension/tests/live.mjs
}

launch ruff ruff check packages/prism-cli ci/undine ci/uid_handoff.py tools/yubikey tools/hg1_postmerge tools/run_tests_parallel.py formal
launch mypy-main run_mypy_main "$log_dir/mypy-main"
for package in hg1 hg2 budget dag; do
  launch "mypy-$package" run_mypy_pkg "$log_dir/mypy-$package" "$package"
done
launch lint-shell run_lint_shell

failed=0
for i in "${!pids[@]}"; do
  if ! wait "${pids[$i]}"; then
    printf '=== Static check failed: %s ===\n' "${names[$i]}" >&2
    cat "$log_dir/${names[$i]}.log" >&2
    failed=1
  fi
done
exit "$failed"
