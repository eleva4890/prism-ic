#!/usr/bin/env bash
# Root-run provisioning script for a dedicated PRISM host/WSL distro.
# Installs a pinned eleva4890/prism-ic release with worker-owned Git metadata
# inside a root-only 0700 private directory (`<prefix>/private/src`), then
# exposes it read-only via bind mount at `<prefix>/release` so Git dubious-
# ownership checks pass while `prism-worker` cannot traverse or mutate `src`.
# Prepares pinned Python venv + offline npm cache, verifies read-only isolation
# and Worker image, and optionally installs boot-time remount automation.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: sudo bash tools/worker/provision-release.sh \
  --tag <release-tag> \
  --engine-sha <40-hex> \
  --ci-sha <40-hex> \
  [--worker-user prism-worker] \
  [--repo-url https://github.com/eleva4890/prism-ic.git] \
  [--uv-bin /opt/prism-test-tools/bin/uv] \
  [--worker-image <sha256:...>] \
  [--eda-ro /opt/eda-src:/opt/eda] \
  [--pdk-ro /opt/pdk-src:/opt/pdk] \
  [--install-boot-mount]
EOF
  exit 2
}

TAG=""
ENGINE_SHA=""
CI_SHA=""
WORKER_USER="prism-worker"
REPO_URL="https://github.com/eleva4890/prism-ic.git"
UV_BIN=""
WORKER_IMAGE="${PRISM_WORKER_IMAGE-}"
INSTALL_BOOT_MOUNT=0
EXTRA_RO_MOUNTS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tag) TAG="$2"; shift 2 ;;
    --engine-sha) ENGINE_SHA="$2"; shift 2 ;;
    --ci-sha) CI_SHA="$2"; shift 2 ;;
    --worker-user) WORKER_USER="$2"; shift 2 ;;
    --repo-url) REPO_URL="$2"; shift 2 ;;
    --uv-bin) UV_BIN="$2"; shift 2 ;;
    --worker-image) WORKER_IMAGE="$2"; shift 2 ;;
    --eda-ro|--pdk-ro) EXTRA_RO_MOUNTS+=("$2"); shift 2 ;;
    --install-boot-mount) INSTALL_BOOT_MOUNT=1; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

[[ $(id -u) -eq 0 ]] || { echo "Run as root (sudo)." >&2; exit 2; }
[[ "$TAG" =~ ^[a-zA-Z0-9._-]{1,48}$ ]] || { echo "Invalid --tag." >&2; exit 2; }
[[ "$ENGINE_SHA" =~ ^[a-f0-9]{40}$ && "$CI_SHA" =~ ^[a-f0-9]{40}$ && "$ENGINE_SHA" != "$CI_SHA" ]] || {
  echo "Expected distinct 40-hex --engine-sha and --ci-sha." >&2; exit 2;
}
id -u "$WORKER_USER" >/dev/null 2>&1 || { echo "Missing user: $WORKER_USER" >&2; exit 2; }

if [[ -z "$UV_BIN" ]]; then
  for cand in /opt/prism-test-tools/bin/uv /usr/local/bin/uv /usr/bin/uv; do
    if [[ -x "$cand" ]]; then UV_BIN="$cand"; break; fi
  done
fi
[[ -n "$UV_BIN" && -x "$UV_BIN" ]] || { echo "Pinned uv (>=0.10.12,<0.11) not found; pass --uv-bin." >&2; exit 2; }
UV_VER=$("$UV_BIN" --no-config --version)
[[ "$UV_VER" =~ ^uv\ 0\.10\.(1[2-9]|[2-9][0-9]) ]] || { echo "Unsupported uv version: $UV_VER" >&2; exit 2; }

BASE="/opt/prism-${TAG}"
PRIVATE_DIR="${BASE}/private"
SRC="${PRIVATE_DIR}/src"
LEGACY_SRC="${BASE}/src"
REL="${BASE}/release"
VENV="${BASE}/venv"
NPM_CACHE="${BASE}/npm-cache"

# H-11: Unmount any existing read-only bind mount BEFORE touching permissions on $REL.
if [[ -e "$REL" ]] && mountpoint -q "$REL"; then
  umount "$REL"
fi

mkdir -p "$BASE" "$PRIVATE_DIR" "$REL" "$NPM_CACHE"
chown root:root "$BASE" "$PRIVATE_DIR" "$REL"
chmod 0755 "$BASE" "$REL" "$NPM_CACHE"
# H-04: Keep worker-owned Git source inside a root-only 0700 parent so prism-worker
# can never traverse or write to $SRC directly, only read via the RO bind mount $REL.
chmod 0700 "$PRIVATE_DIR"

# Migrate any legacy exposed ${BASE}/src safely into ${PRIVATE_DIR}/src.
if [[ -d "${LEGACY_SRC}/.git" && ! -d "${SRC}/.git" ]]; then
  mv "$LEGACY_SRC" "$SRC"
elif [[ -e "$LEGACY_SRC" ]]; then
  rm -rf "$LEGACY_SRC"
fi

if [[ ! -d "${SRC}/.git" ]]; then
  rm -rf "$SRC"
  git clone --no-checkout "$REPO_URL" "$SRC"
else
  # J-09: Reclaim root ownership before running git on re-provision so Git safe.directory never fails (exit 128).
  chown -R root:root "$SRC"
  git -C "$SRC" remote set-url origin "$REPO_URL"
  git -C "$SRC" fetch --prune origin
fi

git -C "$SRC" cat-file -t "$ENGINE_SHA" | grep -qx commit
git -C "$SRC" cat-file -t "$CI_SHA" | grep -qx commit
git -C "$SRC" merge-base --is-ancestor "$ENGINE_SHA" "$CI_SHA"
git -C "$SRC" checkout --force --detach "$ENGINE_SHA"
chmod 0755 "${SRC}/packages/pi-extension/start.sh"

# Own source checkout by worker so Git dubious-ownership checks pass through $REL,
# while $PRIVATE_DIR (0700 root:root) blocks direct access to $SRC.
chown -R "${WORKER_USER}:${WORKER_USER}" "$SRC"
chmod -R a+rX "$SRC"
mount --bind "$SRC" "$REL"
mount -o remount,ro,bind "$REL"

# H-04: Fail closed if $WORKER_USER can write to either $REL or $SRC.
if su -s /bin/bash "$WORKER_USER" -c "touch '${REL}/.prism-ro-probe' 2>/dev/null"; then
  rm -f "${REL}/.prism-ro-probe"
  echo "SECURITY ERROR: ${WORKER_USER} could write to read-only release mount ${REL}" >&2
  exit 1
fi
if su -s /bin/bash "$WORKER_USER" -c "touch '${SRC}/.prism-ro-probe' 2>/dev/null"; then
  rm -f "${SRC}/.prism-ro-probe"
  echo "SECURITY ERROR: ${WORKER_USER} could bypass isolation and write to ${SRC}" >&2
  exit 1
fi
# Confirm $WORKER_USER can still inspect Git metadata cleanly via $REL.
su -s /bin/bash "$WORKER_USER" -c "git -C '${REL}' rev-parse --verify HEAD >/dev/null"

# Build pinned Python CLI venv (root-owned, world-readable, worker-executable).
rm -rf "$VENV"
"$UV_BIN" --no-config venv --python python3 "$VENV"
"$UV_BIN" --no-config pip install --python "${VENV}/bin/python" --no-deps --editable "${REL}/packages/prism-cli"
"$UV_BIN" --no-config export --frozen --no-dev --no-hashes --directory "${REL}/packages/prism-cli" --format requirements-txt \
  | grep -vE '^-e |^prism-eda' \
  | "$UV_BIN" --no-config pip install --python "${VENV}/bin/python" -r /dev/stdin
chown -R root:root "$VENV"
chmod -R a+rX "$VENV"

# Populate offline npm cache for pi-extension so doctor --strict / launch work offline.
TMP_NPM=$(mktemp -d /tmp/prism-npm-seed.XXXXXX)
trap 'rm -rf "$TMP_NPM"' EXIT
cp "${REL}/packages/pi-extension/package.json" "${REL}/packages/pi-extension/package-lock.json" "$TMP_NPM/"
npm ci --prefix "$TMP_NPM" --cache "$NPM_CACHE" --ignore-scripts --legacy-peer-deps --omit=dev --no-audit --no-fund
chown -R "${WORKER_USER}:${WORKER_USER}" "$NPM_CACHE"
chmod -R a+rX "$NPM_CACHE"

# Optional read-only EDA / PDK bind mounts (V-03).
for spec in "${EXTRA_RO_MOUNTS[@]}"; do
  src_dir="${spec%%:*}"
  dst_dir="${spec#*:}"
  [[ -d "$src_dir" && "$dst_dir" = /* && "$src_dir" != "$dst_dir" ]] || {
    echo "Invalid --eda-ro/--pdk-ro mount spec (expected /src:/dst): $spec" >&2; exit 2;
  }
  if [[ -e "$dst_dir" ]] && mountpoint -q "$dst_dir"; then umount "$dst_dir"; fi
  mkdir -p "$dst_dir"
  mount --bind "$src_dir" "$dst_dir"
  mount -o remount,ro,bind "$dst_dir"
done

# Optional boot-time remount helper so WSL idle shutdown never loses read-only bind mounts (V-07).
if [[ "$INSTALL_BOOT_MOUNT" -eq 1 ]]; then
  CONF="/etc/prism-mounts.conf"
  touch "$CONF"
  chmod 0644 "$CONF"
  # Remove any legacy ${LEGACY_SRC} entry for this $REL before recording ${SRC}.
  grep -vxF "${LEGACY_SRC} ${REL}" "$CONF" > "${CONF}.tmp" || true
  mv "${CONF}.tmp" "$CONF"
  chmod 0644 "$CONF"
  grep -qxF "${SRC} ${REL}" "$CONF" || echo "${SRC} ${REL}" >> "$CONF"
  for spec in "${EXTRA_RO_MOUNTS[@]}"; do
    src_dir="${spec%%:*}"
    dst_dir="${spec#*:}"
    grep -qxF "${src_dir} ${dst_dir}" "$CONF" || echo "${src_dir} ${dst_dir}" >> "$CONF"
  done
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
  if [[ -d /etc/systemd/system ]]; then
    cat >/etc/systemd/system/prism-mount-releases.service <<'UNIT_EOF'
[Unit]
Description=PRISM read-only release and EDA bind mounts
After=local-fs.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/prism-mount-releases
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNIT_EOF
    systemctl enable prism-mount-releases.service >/dev/null 2>&1 || true
  fi
fi

# Verify Worker image if supplied.
if [[ -n "$WORKER_IMAGE" ]]; then
  su - "$WORKER_USER" -c "PRISM_WORKER_IMAGE='${WORKER_IMAGE}' /usr/bin/node '${REL}/packages/pi-extension/worker-check.mjs'"
fi

cat <<EOF
PROVISIONED PRISM RELEASE
  PRISM_ENGINE_ROOT=${REL}
  PRISM_CLI=${VENV}/bin/prism
  PRISM_ENGINE_SHA=${ENGINE_SHA}
  PRISM_CI_SHA=${CI_SHA}
  npm_config_cache=${NPM_CACHE}
EOF
