#!/usr/bin/env bash
# Run Pi in the caller's chip checkout. Do not install global extensions or change project trust.
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

# Require the external engine, not a project-local script or a PATH lookup.
: "${PRISM_CLI:?Set PRISM_CLI to the absolute path of the trusted prism executable}"
[[ "$PRISM_CLI" = /* && -x "$PRISM_CLI" ]] || exit 2
# Never execute a chip-owned binary to validate its own installation.
PRISM_CLI=$(realpath -e -- "$PRISM_CLI")
case "$PRISM_CLI" in "$(pwd -P)"/*) exit 2 ;; esac
unset PYTHONHOME PYTHONPATH
export PYTHONSAFEPATH=1
if [[ -z "${PRISM_STATE_DIR-}" ]]; then
  export PRISM_STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/prism"
fi
export PRISM_CLI PRISM_ENGINE_SHA PRISM_CI_SHA PRISM_STATE_DIR
exec "$PRISM_CLI" launch --mode "${PRISM_MODE:?Set PRISM_MODE to mock, undine, or chip}" --engine-root "$here/../.." \
  --engine-sha "${PRISM_ENGINE_SHA:?}" --ci-sha "${PRISM_CI_SHA:?}" -- "$@"
