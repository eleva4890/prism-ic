#!/usr/bin/env bash
# Root-run provisioning script for chip-declared EDA tools, PDKs, and digest-pinned containers.
# Consumes ONLY a verified `prism.toolchain-lock/v1` JSON produced by `prism toolchain plan`
# from trusted PRISM recipes. Never executes arbitrary commands from a chip repository and
# never uses `curl | sh`. Every downloaded archive is verified against its pinned SHA-256
# before extraction, installed atomically into versioned root-owned read-only directories
# (`/opt/prism-tools/<id>/<ver>/`, `/opt/prism-pdk/<id>/<rev>/`), and optionally registered
# in `/etc/prism-mounts.conf` for automatic remount across WSL restarts.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: sudo bash tools/worker/provision-toolchain.sh \
  --lock <toolchain.lock.json> \
  [--worker-user prism-worker] \
  [--offline-cache <dir>] \
  [--tools-base /opt/prism-tools] \
  [--pdk-base /opt/prism-pdk] \
  [--install-boot-mount]
EOF
  exit 2
}

LOCK_FILE=""
WORKER_USER="prism-worker"
OFFLINE_CACHE=""
TOOLS_BASE="/opt/prism-tools"
PDK_BASE="/opt/prism-pdk"
INSTALL_BOOT_MOUNT=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lock) LOCK_FILE="$2"; shift 2 ;;
    --worker-user) WORKER_USER="$2"; shift 2 ;;
    --offline-cache) OFFLINE_CACHE="$2"; shift 2 ;;
    --tools-base) TOOLS_BASE="$2"; shift 2 ;;
    --pdk-base) PDK_BASE="$2"; shift 2 ;;
    --install-boot-mount) INSTALL_BOOT_MOUNT=1; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

[[ $(id -u) -eq 0 ]] || { echo "Run as root (sudo)." >&2; exit 2; }
[[ -n "$LOCK_FILE" && -f "$LOCK_FILE" ]] || { echo "Missing --lock file." >&2; exit 2; }
[[ "$TOOLS_BASE" = /* && "$PDK_BASE" = /* ]] || { echo "Install bases must be absolute paths." >&2; exit 2; }
if [[ -n "$OFFLINE_CACHE" && ! -d "$OFFLINE_CACHE" ]]; then
  echo "Offline cache directory does not exist: $OFFLINE_CACHE" >&2
  exit 2
fi

WORK_TMP=$(mktemp -d /tmp/prism-tc-prov.XXXXXX)
trap 'rm -rf "$WORK_TMP"' EXIT

# Step 1: Strictly validate lock schema, lock_sha256, safe identifiers, and emit TSV manifests.
python3 - "$LOCK_FILE" "$WORK_TMP" <<'PYEOF'
import hashlib, json, re, sys
from pathlib import Path

lock_path = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
doc = json.loads(lock_path.read_text(encoding='utf-8'))
if not isinstance(doc, dict) or doc.get('schema') != 'prism.toolchain-lock/v1':
    raise SystemExit('Unsupported lock schema; expected prism.toolchain-lock/v1')

expected_sha = doc.get('lock_sha256')
body = {k: v for k, v in doc.items() if k != 'lock_sha256'}
actual_sha = hashlib.sha256(
    json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
).hexdigest()
if expected_sha != actual_sha:
    raise SystemExit(f'lock_sha256 mismatch: expected {expected_sha}, computed {actual_sha}')

safe_id = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
safe_ver = re.compile(r'^[0-9]+(?:\.[0-9]+){0,3}$')
safe_sha40 = re.compile(r'^[0-9a-f]{40}$')
safe_sha64 = re.compile(r'^[0-9a-f]{64}$')
safe_url = re.compile(r'^https://[A-Za-z0-9._~:/?#\[\]@!$&\'()*+,;=%-]+$')

pdk = doc['pdk']
if not (safe_id.fullmatch(pdk['id']) and safe_sha40.fullmatch(pdk['revision']) and safe_url.fullmatch(pdk['url'])):
    raise SystemExit('Invalid PDK entry in lockfile')
(out_dir / 'pdk.tsv').write_text(
    f"{pdk['id']}\t{pdk['revision']}\t{pdk['url']}\t{pdk['target_dir']}\n",
    encoding='utf-8',
)

tool_lines = []
for t in doc.get('tools', []) + doc.get('optional', []):
    if not (
        safe_id.fullmatch(t['id'])
        and safe_ver.fullmatch(t['version'])
        and safe_url.fullmatch(t['url'])
        and safe_sha64.fullmatch(t['sha256'])
    ):
        raise SystemExit(f"Invalid tool entry in lockfile: {t.get('id')}")
    tool_lines.append(
        f"{t['id']}\t{t['version']}\t{t['source_type']}\t{t['build_profile']}\t{t['url']}\t{t['sha256']}\t{t['target_dir']}\t{int(bool(t.get('optional')))}\n"
    )
(out_dir / 'tools.tsv').write_text(''.join(tool_lines), encoding='utf-8')

cont_lines = []
for c in doc.get('containers', []):
    if not (safe_id.fullmatch(c['id']) and re.fullmatch(r'^[a-z0-9][a-z0-9._/-]{1,127}@sha256:[0-9a-f]{64}$', c['image_ref'])):
        raise SystemExit(f"Invalid container entry in lockfile: {c.get('id')}")
    cont_lines.append(f"{c['id']}\t{c['image_ref']}\n")
(out_dir / 'containers.tsv').write_text(''.join(cont_lines), encoding='utf-8')
PYEOF

fetch_verified_archive() {
  local id="$1"
  local ver="$2"
  local url="$3"
  local expected_sha="$4"
  local dest="$5"

  if [[ -n "$OFFLINE_CACHE" ]]; then
    local cached=""
    for cand in \
      "${OFFLINE_CACHE}/${expected_sha}" \
      "${OFFLINE_CACHE}/${id}-${ver}.tar.gz" \
      "${OFFLINE_CACHE}/${id}-${ver}.deb" \
      "${OFFLINE_CACHE}/$(basename "${url%/download}")"; do
      if [[ -f "$cand" ]]; then
        cached="$cand"
        break
      fi
    done
    if [[ -z "$cached" ]]; then
      echo "Offline cache missing archive for ${id} ${ver} (sha256=${expected_sha})" >&2
      return 1
    fi
    cp "$cached" "$dest"
  else
    curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$dest" "$url"
  fi

  local actual_sha
  actual_sha=$(sha256sum "$dest" | awk '{print $1}')
  if [[ "$actual_sha" != "$expected_sha" ]]; then
    echo "SHA-256 mismatch for ${id} ${ver}: expected ${expected_sha}, got ${actual_sha}" >&2
    rm -f "$dest"
    return 1
  fi
}

register_ro_mount() {
  local src_dir="$1"
  local dst_dir="$2"
  mkdir -p "$dst_dir"
  if mountpoint -q "$dst_dir"; then
    umount "$dst_dir"
  fi
  mount --bind "$src_dir" "$dst_dir"
  mount -o remount,ro,bind "$dst_dir"
  if [[ "$INSTALL_BOOT_MOUNT" -eq 1 ]]; then
    local conf="/etc/prism-mounts.conf"
    touch "$conf"
    chmod 0644 "$conf"
    grep -qxF "${src_dir} ${dst_dir}" "$conf" || echo "${src_dir} ${dst_dir}" >> "$conf"
  fi
}

# Step 2: Provision PDK into versioned directory (atomic swap; never modifies existing revision on error).
IFS=$'\t' read -r PDK_ID PDK_REV PDK_URL _ < "${WORK_TMP}/pdk.tsv"
PDK_TARGET="${PDK_BASE}/${PDK_ID}/${PDK_REV}"
PDK_STAGE="${PDK_BASE}/${PDK_ID}/.${PDK_REV}.staging.$$"
mkdir -p "${PDK_BASE}/${PDK_ID}"
chmod 0755 "$PDK_BASE" "${PDK_BASE}/${PDK_ID}"

if [[ -f "${PDK_TARGET}/.prism-pdk-revision" ]] && grep -qxF "$PDK_REV" "${PDK_TARGET}/.prism-pdk-revision"; then
  echo "[PDK] Already provisioned: ${PDK_TARGET}"
else
  rm -rf "$PDK_STAGE"
  if [[ -n "$OFFLINE_CACHE" && -d "${OFFLINE_CACHE}/pdk-${PDK_ID}-${PDK_REV}" ]]; then
    cp -a "${OFFLINE_CACHE}/pdk-${PDK_ID}-${PDK_REV}" "$PDK_STAGE"
  elif [[ -n "$OFFLINE_CACHE" && -f "${OFFLINE_CACHE}/${PDK_ID}-${PDK_REV}.bundle" ]]; then
    git clone --no-checkout "${OFFLINE_CACHE}/${PDK_ID}-${PDK_REV}.bundle" "$PDK_STAGE"
    git -C "$PDK_STAGE" checkout --force --detach "$PDK_REV"
  else
    git clone --no-checkout "$PDK_URL" "$PDK_STAGE"
    git -C "$PDK_STAGE" fetch --depth 1 origin "$PDK_REV" || git -C "$PDK_STAGE" fetch origin
    [[ "$(git -C "$PDK_STAGE" cat-file -t "$PDK_REV")" == "commit" ]]
    git -C "$PDK_STAGE" checkout --force --detach "$PDK_REV"
  fi
  printf '%s\n' "$PDK_REV" > "${PDK_STAGE}/.prism-pdk-revision"
  chown -R root:root "$PDK_STAGE"
  chmod -R a+rX,go-w "$PDK_STAGE"
  rm -rf "$PDK_TARGET"
  mv "$PDK_STAGE" "$PDK_TARGET"
  echo "[PDK] Provisioned: ${PDK_TARGET}"
fi

# Step 3: Provision each EDA tool into /opt/prism-tools/<id>/<ver>/ with SHA-256 verification & atomic swap.
while IFS=$'\t' read -r TID TVER _ TPROF TURL TSHA _ _; do
  [[ -z "${TID:-}" ]] && continue
  TOOL_TARGET="${TOOLS_BASE}/${TID}/${TVER}"
  TOOL_STAGE="${TOOLS_BASE}/${TID}/.${TVER}.staging.$$"
  mkdir -p "${TOOLS_BASE}/${TID}"
  chmod 0755 "$TOOLS_BASE" "${TOOLS_BASE}/${TID}"

  if [[ -f "${TOOL_TARGET}/.prism-tool-sha256" ]] && grep -qxF "$TSHA" "${TOOL_TARGET}/.prism-tool-sha256"; then
    echo "[TOOL] Already provisioned: ${TOOL_TARGET}"
    continue
  fi

  ARCH_FILE="${WORK_TMP}/${TID}-${TVER}.pkg"
  fetch_verified_archive "$TID" "$TVER" "$TURL" "$TSHA" "$ARCH_FILE"

  rm -rf "$TOOL_STAGE"
  mkdir -p "${TOOL_STAGE}/bin"
  BUILD_DIR="${WORK_TMP}/build-${TID}-${TVER}"
  rm -rf "$BUILD_DIR"
  mkdir -p "$BUILD_DIR"

  case "$TPROF" in
    deb-extract-klayout)
      dpkg-deb -x "$ARCH_FILE" "$BUILD_DIR"
      if [[ -d "${BUILD_DIR}/usr" ]]; then
        cp -a "${BUILD_DIR}/usr/." "$TOOL_STAGE/"
      else
        cp -a "${BUILD_DIR}/." "$TOOL_STAGE/"
      fi
      ;;
    autotools-ngspice)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      (cd "$BUILD_DIR" && ./configure --prefix="$TOOL_STAGE" --disable-debug --enable-xspice --enable-osdi --enable-openmp && make -j"$(nproc)" && make install)
      ;;
    autotools-magic)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      (cd "$BUILD_DIR" && ./configure --prefix="$TOOL_STAGE" --without-x && make -j"$(nproc)" && make install)
      ;;
    make-yosys)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      (cd "$BUILD_DIR" && make -j"$(nproc)" PREFIX="$TOOL_STAGE" install)
      ;;
    cmake-opensta)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      cmake -S "$BUILD_DIR" -B "${BUILD_DIR}/build" -DCMAKE_INSTALL_PREFIX="$TOOL_STAGE"
      cmake --build "${BUILD_DIR}/build" -j"$(nproc)"
      cmake --install "${BUILD_DIR}/build"
      ;;
    prebuilt-archive|archive)
      tar -xzf "$ARCH_FILE" -C "$TOOL_STAGE"
      ;;
    *)
      echo "Unsupported build profile in recipe lock: ${TPROF}" >&2
      exit 1
      ;;
  esac

  printf '%s\n' "$TSHA" > "${TOOL_STAGE}/.prism-tool-sha256"
  chown -R root:root "$TOOL_STAGE"
  chmod -R a+rX,go-w "$TOOL_STAGE"
  rm -rf "$TOOL_TARGET"
  mv "$TOOL_STAGE" "$TOOL_TARGET"
  echo "[TOOL] Provisioned: ${TOOL_TARGET}"
done < "${WORK_TMP}/tools.tsv"

# Step 4: Digest-pinned containers (Rootless Docker verification, G-08).
while IFS=$'\t' read -r CID CREF; do
  [[ -z "${CID:-}" ]] && continue
  if id -u "$WORKER_USER" >/dev/null 2>&1; then
    echo "[CONTAINER] Pulling digest-pinned image for ${WORKER_USER}: ${CREF}"
    su - "$WORKER_USER" -c "docker pull '${CREF}' && docker run --rm --network=none --read-only '${CREF}' true || docker image inspect '${CREF}' >/dev/null"
  else
    echo "[CONTAINER] Pulling digest-pinned image: ${CREF}"
    docker pull "$CREF"
    docker image inspect "$CREF" >/dev/null
  fi
done < "${WORK_TMP}/containers.tsv"

# Step 5: Optional boot-time remount helper registration for WSL restarts.
if [[ "$INSTALL_BOOT_MOUNT" -eq 1 ]]; then
  register_ro_mount "$PDK_TARGET" "$PDK_TARGET"
  cat >/usr/local/sbin/prism-mount-releases <<'MOUNT_EOF'
#!/usr/bin/env bash
set -euo pipefail
[[ -f /etc/prism-mounts.conf ]] || exit 0
while read -r src dst; do
  [[ -z "${src}" || "${src}" == \#* ]] && continue
  mkdir -p "$dst"
  if ! mountpoint -q "$dst"; then
    mount --bind "$src" "$dst"
    mount -o remount,ro,bind "$dst"
  fi
done < /etc/prism-mounts.conf
MOUNT_EOF
  chmod 0755 /usr/local/sbin/prism-mount-releases
fi

echo "PROVISIONED PRISM TOOLCHAIN OK"
echo "  PDK_ROOT=${PDK_TARGET}"
echo "  TOOLS_BASE=${TOOLS_BASE}"
