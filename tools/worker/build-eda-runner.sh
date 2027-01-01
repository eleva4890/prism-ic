#!/usr/bin/env bash
# Build sealed disposable generic EDA runner + Squid egress proxy images from a
# verified `prism.toolchain-lock/v1` JSON and emit `prism.eda-runner-profile/v1`.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: bash tools/worker/build-eda-runner.sh \
  --lock <toolchain.lock.json> \
  --downloads <dir-with-runner.tar.gz-and-pyyaml-wheel> \
  --output-profile <runner-profile.json> \
  --engine-sha <40-hex> \
  --ci-sha <40-hex>
EOF
  exit 2
}

LOCK_FILE=""
DOWNLOADS_DIR=""
OUTPUT_PROFILE=""
ENGINE_SHA=""
CI_SHA=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lock) LOCK_FILE="$2"; shift 2 ;;
    --downloads) DOWNLOADS_DIR="$2"; shift 2 ;;
    --output-profile) OUTPUT_PROFILE="$2"; shift 2 ;;
    --engine-sha) ENGINE_SHA="$2"; shift 2 ;;
    --ci-sha) CI_SHA="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

[[ -n "$LOCK_FILE" && -f "$LOCK_FILE" ]] || { echo "Missing --lock file." >&2; exit 2; }
[[ -n "$DOWNLOADS_DIR" && -d "$DOWNLOADS_DIR" ]] || { echo "Missing --downloads directory." >&2; exit 2; }
[[ -n "$OUTPUT_PROFILE" ]] || { echo "Missing --output-profile path." >&2; exit 2; }

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
if [[ -z "$ENGINE_SHA" || -z "$CI_SHA" ]]; then
  echo "Both --engine-sha and --ci-sha are required (must be distinct 40-hex commits)." >&2
  exit 2
fi
[[ "$ENGINE_SHA" =~ ^[0-9a-f]{40}$ && "$CI_SHA" =~ ^[0-9a-f]{40}$ && "$ENGINE_SHA" != "$CI_SHA" ]] || {
  echo "Expected distinct 40-hex --engine-sha and --ci-sha." >&2
  exit 2
}

CTX="$(mktemp -d /tmp/prism-eda-runner-ctx.XXXXXX)"
trap 'rm -rf "$CTX"' EXIT
STAGED_LOCK="${CTX}/toolchain.lock.json"
cp -- "$LOCK_FILE" "$STAGED_LOCK"
chmod 0444 "$STAGED_LOCK"

# RR-16 / P1-23: Validate and bind the single immutable staged lock copy across build, probe, and profile output.
EXPECTED_LOCK_SHA256="$(python3 -I - "$REPO_ROOT/packages/prism-cli" "$STAGED_LOCK" <<'PYLOCK'
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from prism_core.toolchain import validate_lock_for_eda_runner
raw = Path(sys.argv[2]).read_bytes()
lock = json.loads(raw.decode('utf-8'))
validate_lock_for_eda_runner(lock)
print(json.dumps({
    'lock_sha256': lock['lock_sha256'],
    'staged_file_sha256': hashlib.sha256(raw).hexdigest(),
}, sort_keys=True))
PYLOCK
)"

RUNNER_SHA256="54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f"
PYYAML_NAME="PyYAML-6.0.5-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
PYYAML_SHA256="16aa9de7f6e3f71936a4bd131b00fe968a35c5964ae7a2af6395c69686860426"

RUNNER_TGZ="${DOWNLOADS_DIR}/runner.tar.gz"
PYYAML_WHL="${DOWNLOADS_DIR}/${PYYAML_NAME}"
[[ -f "$RUNNER_TGZ" && -f "$PYYAML_WHL" ]] || {
  echo "Expected runner.tar.gz and ${PYYAML_NAME} inside ${DOWNLOADS_DIR}." >&2
  exit 2
}
# Use a heredoc instead of `echo ... | sha256sum` to avoid pipefail SIGPIPE (rc=141).
sha256sum -c - <<EOF
${RUNNER_SHA256}  ${RUNNER_TGZ}
${PYYAML_SHA256}  ${PYYAML_WHL}
EOF

cp "${REPO_ROOT}/tools/worker/provision-toolchain.sh" "${CTX}/provision-toolchain.sh"
cp "${REPO_ROOT}/tools/worker/eda-runner.Dockerfile" "${CTX}/Dockerfile"
mkdir -p "${CTX}/wheels"
cp "$PYYAML_WHL" "${CTX}/wheels/${PYYAML_NAME}"
cp "$RUNNER_TGZ" "${CTX}/runner.tar.gz"

docker build --target proxy --iidfile "${CTX}/proxy.id" -f "${CTX}/Dockerfile" "$CTX"
docker build --target eda-runner --iidfile "${CTX}/runner.id" -f "${CTX}/Dockerfile" "$CTX"

PROXY_ID="$(<"${CTX}/proxy.id")"
RUNNER_ID="$(<"${CTX}/runner.id")"

# Offline self-probe of the sealed image: verify read-only mounts, bwrap, CLI deps, and lock stamp (P1-22/P1-23).
probe_rc=0
PROBE_JSON="$(docker run -i --rm --pull=never --network=none --read-only \
  --user 1100:1100 --cap-drop=ALL --security-opt=no-new-privileges \
  --tmpfs=/tmp:rw,exec,nosuid,nodev,size=512m \
  --tmpfs=/home/runner:rw,exec,nosuid,nodev,size=512m,uid=1100,gid=1100 \
  --entrypoint /opt/prism-python/bin/python \
  -v "${REPO_ROOT}/packages/prism-cli:/tmp/prism-cli:ro" \
  -v "${REPO_ROOT}/toolchains/recipes:/tmp/recipes:ro" \
  -v "${STAGED_LOCK}:/tmp/toolchain.lock.json:ro" \
  "$RUNNER_ID" - <<'PYPROBE'
import hashlib, json, os, shutil, subprocess, sys
from pathlib import Path
import yaml  # noqa: F401 - verifies sealed /opt/prism-python PyYAML install

sys.path.insert(0, '/tmp/prism-cli')
from prism_core.canonical import digest
from prism_runtime.toolchain_runner import read_runner_lock_stamp, resolve_oracle_toolchain_env

lock_raw = Path('/tmp/toolchain.lock.json').read_bytes()
lock = json.loads(lock_raw.decode('utf-8'))
staged_file_sha = hashlib.sha256(lock_raw).hexdigest()
stamp = read_runner_lock_stamp(lock['lock_sha256'])
if stamp is None:
    raise SystemExit('missing runner lock stamp in image')

wheel_path = Path('/opt/prism-tools/wheels/PyYAML-6.0.5-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl')
wheel_ok = (
    wheel_path.is_file()
    and hashlib.sha256(wheel_path.read_bytes()).hexdigest()
    == '16aa9de7f6e3f71936a4bd131b00fe968a35c5964ae7a2af6395c69686860426'
)
cli_ok = bool(wheel_ok and shutil.which('gh') and shutil.which('git') and shutil.which('bwrap') and Path('/usr/bin/python3.12').is_file())

# Verify read-only protection on /opt/prism-tools and /opt/prism-pdk.
ro_ok = True
for d in ('/opt/prism-tools', '/opt/prism-pdk'):
    probe = Path(d) / '.prism-ro-probe'
    try:
        probe.write_text('x', encoding='utf-8')
        probe.unlink(missing_ok=True)
        ro_ok = False
    except OSError:
        pass

bwrap = shutil.which('bwrap')
bwrap_ok = False
if bwrap and os.path.isabs(bwrap):
    p = subprocess.run([bwrap, '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
                        '--ro-bind', '/usr', '/usr', '--ro-bind', '/bin', '/bin',
                        '--ro-bind', '/lib', '/lib', '--ro-bind', '/lib64', '/lib64',
                        '--proc', '/proc', '--dev', '/dev', '--', '/usr/bin/true'],
                       capture_output=True, text=True, timeout=10)
    bwrap_ok = p.returncode == 0

decl = {
    'schema': 'prism.toolchain/v1',
    'pdk': {'id': lock['pdk']['id'], 'recipe': lock['pdk']['recipe'], 'revision': lock['pdk']['revision']},
    'tools': [{'id': t['id'], 'version': t['required_spec'], 'python_module': bool(t.get('python_module'))} for t in lock['tools']],
    'optional': [{'id': t['id'], 'version': t['required_spec'], 'needed_by': t.get('needed_by', [])} for t in lock.get('optional', [])],
    'containers': [],
}
env_info = resolve_oracle_toolchain_env(
    {'governance/toolchain.json': json.dumps(decl, sort_keys=True).encode('utf-8')},
    recipes_dir='/tmp/recipes',
)
assert env_info is not None
tc_sha = digest(env_info['provenance'])
print(json.dumps({
    'toolchain_sha256': tc_sha,
    'lock_sha256': lock['lock_sha256'],
    'staged_file_sha256': staged_file_sha,
    'bwrap_verified': bwrap_ok,
    'readonly_mounts_verified': ro_ok,
    'cli_deps_verified': cli_ok,
}, sort_keys=True))
PYPROBE
)" || probe_rc=$?
if (( probe_rc != 0 )) || [[ -z "${PROBE_JSON//[[:space:]]/}" ]]; then
  echo "EDA runner offline self-probe failed (rc=${probe_rc})." >&2
  exit 1
fi

python3 - "$STAGED_LOCK" "$EXPECTED_LOCK_SHA256" "$OUTPUT_PROFILE" "$RUNNER_ID" "$PROXY_ID" "$ENGINE_SHA" "$CI_SHA" "$RUNNER_SHA256" "$PYYAML_SHA256" "$PROBE_JSON" <<'PYOUT'
import hashlib, json, os, re, sys
from pathlib import Path

lock_file, expected_raw, out_path, runner_img, proxy_img, eng_sha, ci_sha, run_sha, pyyaml_sha, probe_raw = sys.argv[1:]
lock_raw = Path(lock_file).read_bytes()
lock = json.loads(lock_raw.decode('utf-8'))
expected = json.loads(expected_raw)
staged_sha = hashlib.sha256(lock_raw).hexdigest()
if staged_sha != expected['staged_file_sha256'] or lock['lock_sha256'] != expected['lock_sha256']:
    raise SystemExit('staged lock file changed during build (TOCTOU rejected)')
try:
    probe = json.loads(probe_raw)
except json.JSONDecodeError as exc:
    raise SystemExit(f'invalid probe JSON: {exc}') from exc
if not isinstance(probe, dict):
    raise SystemExit('probe output must be a JSON object')
if probe.get('staged_file_sha256') != staged_sha or probe.get('lock_sha256') != lock['lock_sha256']:
    raise SystemExit('probe lock mismatch against immutable staged lock copy')
tc_sha = probe.get('toolchain_sha256')
if not isinstance(tc_sha, str) or not re.fullmatch(r'[0-9a-f]{64}', tc_sha):
    raise SystemExit('probe missing valid toolchain_sha256')
for flag in ('bwrap_verified', 'readonly_mounts_verified', 'cli_deps_verified'):
    if probe.get(flag) is not True:
        raise SystemExit(f'probe failed requirement: {flag}={probe.get(flag)!r}')
profile = {
    'schema': 'prism.eda-runner-profile/v1',
    'lock_sha256': lock['lock_sha256'],
    'declaration_sha256': lock['declaration_sha256'],
    'toolchain_sha256': tc_sha,
    'runner_image': runner_img,
    'proxy_image': proxy_img,
    'engine_sha': eng_sha,
    'ci_sha': ci_sha,
    'runner_version': '2.339.1',
    'runner_archive_sha256': run_sha,
    'pyyaml_wheel_sha256': pyyaml_sha,
    'pdk': {
        'id': lock['pdk']['id'],
        'recipe': lock['pdk']['recipe'],
        'revision': lock['pdk']['revision'],
    },
    'tools': [
        {'id': t['id'], 'version': t['version'], 'sha256': t['sha256']}
        for t in lock['tools']
    ],
    'bwrap_verified': True,
    'readonly_mounts_verified': True,
}
raw = json.dumps(profile, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8') + b'\n'
dest = Path(out_path)
dest.parent.mkdir(parents=True, exist_ok=True)
tmp = dest.with_name(f'.{dest.name}.tmp.{os.getpid()}')
tmp.write_bytes(raw)
os.replace(tmp, dest)
print(f"profile_sha256={hashlib.sha256(raw).hexdigest()} path={dest}")
PYOUT
