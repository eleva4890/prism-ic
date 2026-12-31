#!/usr/bin/env bash
# Root-run provisioning script for chip-declared EDA tools, PDKs, and digest-pinned containers.
# Consumes ONLY a verified `prism.toolchain-lock/v1` JSON produced by `prism toolchain plan`
# from trusted PRISM recipes. Never executes arbitrary commands from a chip repository and
# never uses `curl | sh`. Every downloaded archive is verified against its pinned SHA-256
# before extraction, built with final `--prefix` + `DESTDIR` staging, installed atomically
# into versioned root-owned read-only directories (`/opt/prism-tools/<id>/<ver>/`,
# `/opt/prism-pdk/<id>/<rev>/`), smoke-verified as `prism-worker`, and optionally registered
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
  [--stage-ci-wheels <dir>] \
  [--stage-ci-pyyaml] \
  [--install-deps] \
  [--install-boot-mount]
EOF
  exit 2
}

LOCK_FILE=""
WORKER_USER="prism-worker"
OFFLINE_CACHE=""
TOOLS_BASE="/opt/prism-tools"
PDK_BASE="/opt/prism-pdk"
STAGE_CI_WHEELS=""
STAGE_CI_PYYAML=0
INSTALL_DEPS=0
INSTALL_BOOT_MOUNT=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lock) LOCK_FILE="$2"; shift 2 ;;
    --worker-user) WORKER_USER="$2"; shift 2 ;;
    --offline-cache) OFFLINE_CACHE="$2"; shift 2 ;;
    --tools-base) TOOLS_BASE="$2"; shift 2 ;;
    --pdk-base) PDK_BASE="$2"; shift 2 ;;
    --stage-ci-wheels) STAGE_CI_WHEELS="$2"; shift 2 ;;
    --stage-ci-pyyaml) STAGE_CI_PYYAML=1; shift ;;
    --install-deps) INSTALL_DEPS=1; shift ;;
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
if [[ -n "$STAGE_CI_WHEELS" && ! -d "$STAGE_CI_WHEELS" ]]; then
  echo "CI wheels directory does not exist: $STAGE_CI_WHEELS" >&2
  exit 2
fi

WORK_TMP=$(mktemp -d /tmp/prism-tc-prov.XXXXXX)
trap 'rm -rf "$WORK_TMP"' EXIT

# Step 1: Strictly validate lock schema, lock_sha256, safe identifiers, and emit manifest files.
python3 - "$LOCK_FILE" "$WORK_TMP" "$TOOLS_BASE" "$PDK_BASE" <<'PYEOF'
import hashlib, json, re, sys
from pathlib import Path

lock_path = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
tools_base = sys.argv[3].rstrip('/')
pdk_base = sys.argv[4].rstrip('/')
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
safe_apt = re.compile(r'^[a-z0-9][a-z0-9.+-]{0,63}$')

pdk = doc['pdk']
pdk_src_type = pdk.get('source_type') or 'git'
if not (safe_id.fullmatch(pdk['id']) and safe_sha40.fullmatch(pdk['revision']) and safe_url.fullmatch(pdk['url'])):
    raise SystemExit('Invalid PDK entry in lockfile')
if pdk_src_type not in ('git', 'volare_tar_zst'):
    raise SystemExit(f'Unsupported PDK source_type: {pdk_src_type}')
post_prof = pdk.get('post_install_profile') or 'NONE'
if post_prof != 'NONE' and not safe_id.fullmatch(post_prof):
    raise SystemExit(f'Invalid post_install_profile: {post_prof}')
(out_dir / 'pdk.tsv').write_text(
    f"{pdk['id']}|{pdk['revision']}|{pdk_src_type}|{pdk['url']}|{post_prof}\n",
    encoding='utf-8',
)

pdk_assets = []
for a in pdk.get('assets', []):
    if not (safe_id.fullmatch(a['name']) and safe_url.fullmatch(a['url']) and safe_sha64.fullmatch(a['sha256'])):
        raise SystemExit(f"Invalid PDK asset: {a.get('name')}")
    pdk_assets.append(f"{a['name']}\t{a['url']}\t{a['sha256']}\n")
(out_dir / 'pdk_assets.tsv').write_text(''.join(pdk_assets), encoding='utf-8')

pdk_helpers = []
for a in pdk.get('helper_archives', []):
    if not (safe_id.fullmatch(a['name']) and safe_url.fullmatch(a['url']) and safe_sha64.fullmatch(a['sha256'])):
        raise SystemExit(f"Invalid PDK helper archive: {a.get('name')}")
    pdk_helpers.append(f"{a['name']}\t{a['url']}\t{a['sha256']}\n")
(out_dir / 'pdk_helpers.tsv').write_text(''.join(pdk_helpers), encoding='utf-8')

apt_deps = []
for pkg in pdk.get('build_deps_apt') or []:
    if safe_apt.fullmatch(pkg) and pkg not in apt_deps:
        apt_deps.append(pkg)

tool_lines = []
extra_lines = []
for t in doc.get('tools', []) + doc.get('optional', []):
    if not (
        safe_id.fullmatch(t['id'])
        and safe_ver.fullmatch(t['version'])
        and safe_url.fullmatch(t['url'])
        and safe_sha64.fullmatch(t['sha256'])
    ):
        raise SystemExit(f"Invalid tool entry in lockfile: {t.get('id')}")
    binary = t.get('binary') or t['id']
    if not safe_id.fullmatch(binary):
        raise SystemExit(f"Invalid tool binary: {binary}")
    py_mod = t.get('python_module_name') or ''
    if not t.get('python_module') or not py_mod:
        py_mod = 'NONE'
    smoke_args = ' '.join(t.get('smoke_args') or []) or 'NONE'
    # J-01 #2: Use non-whitespace '|' delimiter + NONE sentinel so empty fields never collapse in bash `read`.
    tool_lines.append(
        f"{t['id']}|{t['version']}|{t['source_type']}|{t['build_profile']}|{t['url']}|{t['sha256']}|"
        f"{binary}|{py_mod}|{smoke_args}\n"
    )
    for ex in t.get('extra_archives') or []:
        if not (safe_id.fullmatch(ex['name']) and safe_url.fullmatch(ex['url']) and safe_sha64.fullmatch(ex['sha256'])):
            raise SystemExit(f"Invalid extra archive for {t['id']}")
        extra_lines.append(f"{t['id']}\t{t['version']}\t{ex['name']}\t{ex['url']}\t{ex['sha256']}\n")
    for pkg in t.get('build_deps_apt') or []:
        if safe_apt.fullmatch(pkg) and pkg not in apt_deps:
            apt_deps.append(pkg)

(out_dir / 'tools.tsv').write_text(''.join(tool_lines), encoding='utf-8')
(out_dir / 'tool_extras.tsv').write_text(''.join(extra_lines), encoding='utf-8')
(out_dir / 'apt_deps.txt').write_text('\n'.join(apt_deps) + ('\n' if apt_deps else ''), encoding='utf-8')

cont_lines = []
for c in doc.get('containers', []):
    if not (safe_id.fullmatch(c['id']) and re.fullmatch(r'^[a-z0-9][a-z0-9._/-]{1,127}@sha256:[0-9a-f]{64}$', c['image_ref'])):
        raise SystemExit(f"Invalid container entry in lockfile: {c.get('id')}")
    cont_lines.append(f"{c['id']}\t{c['image_ref']}\n")
(out_dir / 'containers.tsv').write_text(''.join(cont_lines), encoding='utf-8')

stamp = {
    'schema': 'prism.toolchain-lock-stamp/v1',
    'lock_sha256': actual_sha,
    'declaration_sha256': doc['declaration_sha256'],
    'pdk': {
        'id': pdk['id'],
        'revision': pdk['revision'],
        'target_dir': f"{pdk_base}/{pdk['id']}/{pdk['revision']}",
    },
    'tools': [
        {
            'id': t['id'],
            'version': t['version'],
            'sha256': t['sha256'],
            'target_dir': f"{tools_base}/{t['id']}/{t['version']}",
        }
        for t in doc.get('tools', [])
    ],
}
(out_dir / 'lock_stamp.json').write_text(
    json.dumps(stamp, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n',
    encoding='utf-8',
)
(out_dir / 'lock_sha256.txt').write_text(actual_sha + '\n', encoding='utf-8')
PYEOF

# Preflight system package check (H-03: fail early with exact apt-get command instead of failing mid-build).
if command -v dpkg-query >/dev/null 2>&1 && [[ -s "${WORK_TMP}/apt_deps.txt" ]]; then
  MISSING_PKGS=()
  while IFS= read -r pkg; do
    [[ -z "$pkg" ]] && continue
    PKG_STATUS="$(dpkg-query -W -f='${Status}\n' "$pkg" 2>/dev/null || true)"
    if [[ "$PKG_STATUS" != "install ok installed" ]]; then
      MISSING_PKGS+=("$pkg")
    fi
  done < "${WORK_TMP}/apt_deps.txt"
  if [[ ${#MISSING_PKGS[@]} -gt 0 ]]; then
    if [[ "$INSTALL_DEPS" -eq 1 ]]; then
      echo "[DEPS] Installing required packages: ${MISSING_PKGS[*]}"
      DEBIAN_FRONTEND=noninteractive apt-get update -qq
      DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${MISSING_PKGS[@]}"
    else
      echo "Missing required build/runtime system packages: ${MISSING_PKGS[*]}" >&2
      echo "Install them first or re-run with --install-deps:" >&2
      echo "  sudo apt-get update && sudo apt-get install -y --no-install-recommends ${MISSING_PKGS[*]}" >&2
      exit 2
    fi
  fi
fi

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

run_as_worker() {
  if id -u "$WORKER_USER" >/dev/null 2>&1; then
    su -s /bin/bash "$WORKER_USER" -c "$1"
  else
    bash -c "$1"
  fi
}

assert_worker_readonly() {
  local target_dir="$1"
  if id -u "$WORKER_USER" >/dev/null 2>&1; then
    if su -s /bin/bash "$WORKER_USER" -c "touch '${target_dir}/.prism-ro-probe' 2>/dev/null"; then
      rm -f "${target_dir}/.prism-ro-probe"
      echo "SECURITY ERROR: ${WORKER_USER} could write to ${target_dir}" >&2
      exit 1
    fi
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
IFS='|' read -r PDK_ID PDK_REV PDK_SRC_TYPE PDK_URL PDK_POST_PROFILE < "${WORK_TMP}/pdk.tsv"
[[ "$PDK_POST_PROFILE" == "NONE" ]] && PDK_POST_PROFILE=""
PDK_TARGET="${PDK_BASE}/${PDK_ID}/${PDK_REV}"
PDK_STAGE="${PDK_BASE}/${PDK_ID}/.${PDK_REV}.staging.$$"
mkdir -p "${PDK_BASE}/${PDK_ID}"
chmod 0755 "$PDK_BASE" "${PDK_BASE}/${PDK_ID}"

if [[ -f "${PDK_TARGET}/.prism-pdk-revision" ]] && grep -qxF "$PDK_REV" "${PDK_TARGET}/.prism-pdk-revision"; then
  echo "[PDK] Already provisioned: ${PDK_TARGET}"
else
  rm -rf "$PDK_STAGE"
  mkdir -p "$PDK_STAGE"
  if [[ "$PDK_SRC_TYPE" == "volare_tar_zst" ]]; then
    # H-06: Prebuilt SHA-256-verified Volare tar.zst archives extract directly to <pdk_id>/libs.{tech,ref}.
    while IFS=$'\t' read -r ANAME AURL ASHA; do
      [[ -z "${ANAME:-}" ]] && continue
      AFILE="${WORK_TMP}/${ANAME}"
      fetch_verified_archive "$PDK_ID" "$ANAME" "$AURL" "$ASHA" "$AFILE"
      tar --zstd -xf "$AFILE" -C "$PDK_STAGE"
    done < "${WORK_TMP}/pdk_assets.tsv"
  else
    if [[ -n "$OFFLINE_CACHE" && -d "${OFFLINE_CACHE}/pdk-${PDK_ID}-${PDK_REV}" ]]; then
      rm -rf "$PDK_STAGE"
      cp -a "${OFFLINE_CACHE}/pdk-${PDK_ID}-${PDK_REV}" "$PDK_STAGE"
    elif [[ -n "$OFFLINE_CACHE" && -f "${OFFLINE_CACHE}/${PDK_ID}-${PDK_REV}.bundle" ]]; then
      rm -rf "$PDK_STAGE"
      git clone --no-checkout "${OFFLINE_CACHE}/${PDK_ID}-${PDK_REV}.bundle" "$PDK_STAGE"
      git -C "$PDK_STAGE" checkout --force --detach "$PDK_REV"
    else
      rm -rf "$PDK_STAGE"
      git clone --no-checkout "$PDK_URL" "$PDK_STAGE"
      git -C "$PDK_STAGE" fetch --depth 1 origin "$PDK_REV" || git -C "$PDK_STAGE" fetch origin
      [[ "$(git -C "$PDK_STAGE" cat-file -t "$PDK_REV")" == "commit" ]]
      git -C "$PDK_STAGE" checkout --force --detach "$PDK_REV"
    fi
  fi

  # H-05 / J-01: Compile Verilog-A models to OSDI v0.3 using SHA-256-pinned helper archives.
  if [[ "$PDK_POST_PROFILE" == "ihp-osdi-compile" ]]; then
    HELPER_BIN_DIR="${WORK_TMP}/pdk-helper-bin"
    mkdir -p "$HELPER_BIN_DIR"
    while IFS=$'\t' read -r HNAME HURL HSHA; do
      [[ -z "${HNAME:-}" ]] && continue
      HFILE="${WORK_TMP}/${HNAME}"
      fetch_verified_archive "${PDK_ID}-helper" "$HNAME" "$HURL" "$HSHA" "$HFILE"
      # Support both root-level bin/lib archives (OpenVAF 23.5.0 + libLLVM 16) and 1-level wrapper archives (openvaf-r).
      # Capture tar listing before grep to avoid SIGPIPE (exit 141) under set -euo pipefail (D-1 / K-01 / RC1-19).
      TAR_LIST="$(tar -tzf "$HFILE")"
      if grep -qE '^(\./)?(bin|lib)/' <<<"$TAR_LIST"; then
        tar -xzf "$HFILE" -C "$HELPER_BIN_DIR"
      else
        tar -xzf "$HFILE" -C "$HELPER_BIN_DIR" --strip-components=1
      fi
    done < "${WORK_TMP}/pdk_helpers.tsv"
    VA_DIR="${PDK_STAGE}/${PDK_ID}/libs.tech/verilog-a"
    if [[ ! -f "${VA_DIR}/openvaf-compile-va.sh" ]]; then
      echo "Missing openvaf-compile-va.sh in ${VA_DIR}" >&2
      exit 1
    fi
    (
      cd "$VA_DIR"
      LD_LIBRARY_PATH="${HELPER_BIN_DIR}/lib:${LD_LIBRARY_PATH:-}" \
        PATH="${HELPER_BIN_DIR}/bin:${PATH}" \
        bash ./openvaf-compile-va.sh
    )
    if [[ ! -s "${PDK_STAGE}/${PDK_ID}/libs.tech/ngspice/osdi/psp103.osdi" ]]; then
      echo "OSDI compilation did not produce psp103.osdi" >&2
      exit 1
    fi
  fi

  printf '%s\n' "$PDK_REV" > "${PDK_STAGE}/.prism-pdk-revision"
  chown -R root:root "$PDK_STAGE"
  chmod -R a+rX,go-w "$PDK_STAGE"
  if [[ -e "$PDK_TARGET" ]] && mountpoint -q "$PDK_TARGET"; then
    umount "$PDK_TARGET"
  fi
  rm -rf "$PDK_TARGET"
  mv "$PDK_STAGE" "$PDK_TARGET"
  assert_worker_readonly "$PDK_TARGET"
  echo "[PDK] Provisioned: ${PDK_TARGET}"
fi

# Step 3: Provision each EDA tool into /opt/prism-tools/<id>/<ver>/ with final --prefix + DESTDIR staging.
while IFS='|' read -r TID TVER _ TPROF TURL TSHA TBIN TPYMOD TSMOKE; do
  [[ -z "${TID:-}" ]] && continue
  [[ "$TPYMOD" == "NONE" ]] && TPYMOD=""
  [[ "$TSMOKE" == "NONE" ]] && TSMOKE=""
  TOOL_TARGET="${TOOLS_BASE}/${TID}/${TVER}"
  TOOL_STAGE="${TOOLS_BASE}/${TID}/.${TVER}.staging.$$"
  STAGE_DESTDIR="${WORK_TMP}/destdir-${TID}-${TVER}"
  mkdir -p "${TOOLS_BASE}/${TID}"
  chmod 0755 "$TOOLS_BASE" "${TOOLS_BASE}/${TID}"

  if [[ -f "${TOOL_TARGET}/.prism-tool-sha256" ]] && grep -qxF "$TSHA" "${TOOL_TARGET}/.prism-tool-sha256"; then
    echo "[TOOL] Already provisioned: ${TOOL_TARGET}"
    continue
  fi

  ARCH_FILE="${WORK_TMP}/${TID}-${TVER}.pkg"
  fetch_verified_archive "$TID" "$TVER" "$TURL" "$TSHA" "$ARCH_FILE"

  rm -rf "$TOOL_STAGE" "$STAGE_DESTDIR"
  mkdir -p "$TOOL_STAGE" "$STAGE_DESTDIR"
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
      # H-03: Wrap klayout binary with LD_LIBRARY_PATH pointing to final $TOOL_TARGET/lib/klayout.
      if [[ -f "${TOOL_STAGE}/bin/klayout" ]]; then
        mv "${TOOL_STAGE}/bin/klayout" "${TOOL_STAGE}/bin/.klayout.real"
        cat > "${TOOL_STAGE}/bin/klayout" <<KLAYOUT_WRAP
#!/usr/bin/env bash
export LD_LIBRARY_PATH="${TOOL_TARGET}/lib/klayout:${TOOL_TARGET}/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "${TOOL_TARGET}/bin/.klayout.real" "\$@"
KLAYOUT_WRAP
        chmod 0755 "${TOOL_STAGE}/bin/klayout"
      fi
      ;;
    autotools-ngspice)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      (
        cd "$BUILD_DIR"
        ./configure --prefix="$TOOL_TARGET" --disable-debug --enable-xspice --enable-osdi --enable-openmp
        make -j"$(nproc)"
        make DESTDIR="$STAGE_DESTDIR" install
      )
      cp -a "${STAGE_DESTDIR}${TOOL_TARGET}/." "$TOOL_STAGE/"
      ;;
    autotools-magic)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      (
        cd "$BUILD_DIR"
        ./configure --prefix="$TOOL_TARGET" --without-x
        make -j"$(nproc)"
        make DESTDIR="$STAGE_DESTDIR" install
      )
      cp -a "${STAGE_DESTDIR}${TOOL_TARGET}/." "$TOOL_STAGE/"
      ;;
    autotools-netgen)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      (
        cd "$BUILD_DIR"
        ./configure --prefix="$TOOL_TARGET"
        make -j"$(nproc)"
        make DESTDIR="$STAGE_DESTDIR" install
      )
      cp -a "${STAGE_DESTDIR}${TOOL_TARGET}/." "$TOOL_STAGE/"
      ;;
    autotools-iverilog)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      (
        cd "$BUILD_DIR"
        if [[ ! -x ./configure && -f ./autoconf.sh ]]; then
          sh ./autoconf.sh
        fi
        ./configure --prefix="$TOOL_TARGET"
        make -j"$(nproc)"
        make DESTDIR="$STAGE_DESTDIR" install
      )
      cp -a "${STAGE_DESTDIR}${TOOL_TARGET}/." "$TOOL_STAGE/"
      ;;
    make-yosys-release)
      # Official Yosys release tarballs unpack Makefile, abc/, and libs/cxxopts/ at root.
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR"
      (
        cd "$BUILD_DIR"
        make -j"$(nproc)" PREFIX="$TOOL_TARGET" DESTDIR="$STAGE_DESTDIR" install
      )
      cp -a "${STAGE_DESTDIR}${TOOL_TARGET}/." "$TOOL_STAGE/"
      ;;
    make-yosys)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      while IFS=$'\t' read -r ETID EVER ENAME EURL ESHA; do
        [[ "${ETID:-}" == "$TID" && "${EVER:-}" == "$TVER" ]] || continue
        EFILE="${WORK_TMP}/${TID}-${TVER}-${ENAME}"
        fetch_verified_archive "${TID}-extra" "$ENAME" "$EURL" "$ESHA" "$EFILE"
        if [[ "$ENAME" == "abc.tar.gz" ]]; then
          mkdir -p "${BUILD_DIR}/abc"
          tar -xzf "$EFILE" -C "${BUILD_DIR}/abc" --strip-components=1
        fi
      done < "${WORK_TMP}/tool_extras.tsv"
      (
        cd "$BUILD_DIR"
        make -j"$(nproc)" PREFIX="$TOOL_TARGET" DESTDIR="$STAGE_DESTDIR" install
      )
      cp -a "${STAGE_DESTDIR}${TOOL_TARGET}/." "$TOOL_STAGE/"
      ;;
    cmake-opensta)
      tar -xzf "$ARCH_FILE" -C "$BUILD_DIR" --strip-components=1
      cmake -S "$BUILD_DIR" -B "${BUILD_DIR}/build" -DCMAKE_INSTALL_PREFIX="$TOOL_TARGET"
      cmake --build "${BUILD_DIR}/build" -j"$(nproc)"
      DESTDIR="$STAGE_DESTDIR" cmake --install "${BUILD_DIR}/build"
      cp -a "${STAGE_DESTDIR}${TOOL_TARGET}/." "$TOOL_STAGE/"
      ;;
    prebuilt-openvaf-osdi03)
      tar -xzf "$ARCH_FILE" -C "$TOOL_STAGE"
      while IFS=$'\t' read -r ETID EVER ENAME EURL ESHA; do
        [[ "${ETID:-}" == "$TID" && "${EVER:-}" == "$TVER" ]] || continue
        EFILE="${WORK_TMP}/${TID}-${TVER}-${ENAME}"
        fetch_verified_archive "${TID}-extra" "$ENAME" "$EURL" "$ESHA" "$EFILE"
        tar -xzf "$EFILE" -C "$TOOL_STAGE"
      done < "${WORK_TMP}/tool_extras.tsv"
      if [[ -f "${TOOL_STAGE}/bin/openvaf" ]]; then
        mv "${TOOL_STAGE}/bin/openvaf" "${TOOL_STAGE}/bin/.openvaf.real"
        cat > "${TOOL_STAGE}/bin/openvaf" <<OPENVAF_WRAP
#!/usr/bin/env bash
export LD_LIBRARY_PATH="${TOOL_TARGET}/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "${TOOL_TARGET}/bin/.openvaf.real" "\$@"
OPENVAF_WRAP
        chmod 0755 "${TOOL_STAGE}/bin/openvaf"
      fi
      ;;
    prebuilt-strip1)
      tar -xzf "$ARCH_FILE" -C "$TOOL_STAGE" --strip-components=1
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

  # H-03: Verify the installed tool actually runs as $WORKER_USER before reporting success.
  assert_worker_readonly "$TOOL_TARGET"
  if [[ -n "$TSMOKE" ]]; then
    if ! run_as_worker "PATH='${TOOL_TARGET}/bin:/usr/bin:/bin' '${TOOL_TARGET}/bin/${TBIN}' ${TSMOKE} >/dev/null"; then
      echo "POST-INSTALL SMOKE FAILED for ${TID} ${TVER} at ${TOOL_TARGET}/bin/${TBIN}" >&2
      rm -rf "$TOOL_TARGET"
      exit 1
    fi
  fi
  if [[ -n "$TPYMOD" ]]; then
    PY_CHECK_CMD="PYTHONPATH='${TOOL_TARGET}/lib/klayout/pymod:${TOOL_TARGET}/lib/python3/dist-packages:${TOOL_TARGET}/lib/python' LD_LIBRARY_PATH='${TOOL_TARGET}/lib/klayout:${TOOL_TARGET}/lib' python3 -c 'import importlib; importlib.import_module(\"${TPYMOD}\")'"
    if ! run_as_worker "$PY_CHECK_CMD"; then
      echo "POST-INSTALL PYTHON MODULE SMOKE FAILED for ${TID} (${TPYMOD})" >&2
      rm -rf "$TOOL_TARGET"
      exit 1
    fi
  fi
  echo "[TOOL] Provisioned & verified: ${TOOL_TARGET}"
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

# Step 4.5 (J-01 #4): Run PDK-level functional smoke checks (including ngspice OSDI transistor current)
# as $WORKER_USER before ever reporting PROVISIONED PRISM TOOLCHAIN OK.
PDK_SMOKE_SCRIPT="${WORK_TMP}/run_pdk_smoke.py"
cat > "$PDK_SMOKE_SCRIPT" <<'PYSMOKE'
import json, os, re, subprocess, sys, tempfile
from pathlib import Path

lock = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
pdk_target = Path(sys.argv[2])
tools_base = Path(sys.argv[3])
pdk = lock.get('pdk') or {}
pdk_id = str(pdk.get('id') or '')
smokes = pdk.get('smoke_checks') or {}
if not smokes:
    sys.exit(0)

id_vars = (pdk.get('id_vars') or {}).get(pdk_id) or {}
tvars = {'pdk_root': str(pdk_target), 'pdk_id': pdk_id, 'pdk_subdir': pdk_id, **id_vars}

tools_by_id = {t['id']: t for t in (lock.get('tools') or [])}
for tid, sc in smokes.items():
    tinfo = tools_by_id.get(tid)
    if not tinfo:
        continue
    troot = tools_base / tid / tinfo['version']
    tbin = troot / 'bin' / (tinfo.get('binary') or tid)
    if not tbin.is_file():
        continue
    first_match = None
    for pat in (sc.get('required_files') or []):
        rendered = pat.format(**tvars)
        hits = sorted(pdk_target.glob(rendered))
        if not hits:
            print(f'PDK SMOKE FAILED ({tid}): missing required file pattern {rendered} under {pdk_target}', file=sys.stderr)
            sys.exit(1)
        if first_match is None:
            first_match = hits[0]
    deck_tpl = sc.get('spice_deck_template')
    if isinstance(deck_tpl, str) and deck_tpl.strip():
        with tempfile.TemporaryDirectory(prefix=f'prism-pdk-smoke-{tid}-') as td:
            sp = Path(td)
            spiceinit_lines = [ln.format(**tvars) for ln in (pdk.get('spiceinit_lines') or [])]
            if spiceinit_lines:
                (sp / '.spiceinit').write_text('\n'.join(spiceinit_lines) + '\n', encoding='utf-8')
            deck = sp / 'smoke.spice'
            deck.write_text(deck_tpl.format(**tvars), encoding='utf-8')
            env = {
                'PATH': f'{tbin.parent}:/usr/bin:/bin',
                'HOME': str(sp),
                'PDK_ROOT': str(pdk_target),
                'PDK': pdk_id,
            }
            res = subprocess.run([str(tbin), '-b', str(deck)], cwd=sp, env=env, capture_output=True, text=True, timeout=60)
            combined = (res.stdout or '') + '\n' + (res.stderr or '')
            if res.returncode != 0:
                print(f'PDK SMOKE FAILED ({tid}): exit {res.returncode}\n{combined[-800:]}', file=sys.stderr)
                sys.exit(1)
            expect_re = sc.get('expect_regex')
            if expect_re:
                m = re.search(expect_re, combined)
                if not m:
                    print(f'PDK SMOKE FAILED ({tid}): output did not match {expect_re}\n{combined[-800:]}', file=sys.stderr)
                    sys.exit(1)
                nz = sc.get('expect_nonzero_group')
                if isinstance(nz, int) and nz > 0 and float(m.group(nz)) == 0.0:
                    print(f'PDK SMOKE FAILED ({tid}): measured zero current\n{combined[-800:]}', file=sys.stderr)
                    sys.exit(1)
        print(f'[PDK-SMOKE] {tid} PASS (non-zero transistor current verified with OSDI)')
    cmd_tpl = sc.get('command_args_template')
    if isinstance(cmd_tpl, list) and cmd_tpl:
        with tempfile.TemporaryDirectory(prefix=f'prism-pdk-cmd-{tid}-') as td:
            sp = Path(td)
            args = [str(a).format(**{**tvars, 'first_match': str(first_match or '')}) for a in cmd_tpl]
            env = {
                'PATH': f'{tbin.parent}:/usr/bin:/bin',
                'HOME': str(sp),
                'PDK_ROOT': str(pdk_target),
                'PDK': pdk_id,
            }
            res = subprocess.run(
                [str(tbin), *args],
                cwd=sp,
                input=sc.get('stdin_text') if isinstance(sc.get('stdin_text'), str) else None,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            if res.returncode != 0:
                combined = (res.stdout or '') + '\n' + (res.stderr or '')
                print(f'PDK SMOKE FAILED ({tid}): exit {res.returncode}\n{combined[-800:]}', file=sys.stderr)
                sys.exit(1)
        print(f'[PDK-SMOKE] {tid} PASS')
PYSMOKE
chmod 0644 "$PDK_SMOKE_SCRIPT"
LOCK_FOR_WORKER="${WORK_TMP}/lock-smoke.json"
cp "$LOCK_FILE" "$LOCK_FOR_WORKER"
chmod 0644 "$LOCK_FOR_WORKER"
chmod 0755 "$WORK_TMP"
if ! run_as_worker "python3 '${PDK_SMOKE_SCRIPT}' '${LOCK_FOR_WORKER}' '${PDK_TARGET}' '${TOOLS_BASE}'"; then
  echo "POST-INSTALL PDK SMOKE FAILED (OSDI / PDK compatibility error); aborting." >&2
  exit 1
fi

# Step 4.6: Optionally stage verified CI wheels for offline egress-restricted JIT runners.
PYYAML_WHEEL_NAME="PyYAML-6.0.5-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
PYYAML_WHEEL_SHA256="16aa9de7f6e3f71936a4bd131b00fe968a35c5964ae7a2af6395c69686860426"
if [[ -n "$STAGE_CI_WHEELS" || "$STAGE_CI_PYYAML" -eq 1 ]]; then
  WHEELS_DIR="${TOOLS_BASE}/wheels"
  mkdir -p "$WHEELS_DIR"
  if [[ -n "$STAGE_CI_WHEELS" ]]; then
    for wf in "${STAGE_CI_WHEELS}"/*.whl; do
      [[ -f "$wf" ]] || continue
      cp "$wf" "${WHEELS_DIR}/$(basename "$wf")"
    done
  fi
  if [[ "$STAGE_CI_PYYAML" -eq 1 && ! -f "${WHEELS_DIR}/${PYYAML_WHEEL_NAME}" ]]; then
    PYYAML_URL="https://files.pythonhosted.org/packages/d1/c0/870f9e5aa6b3054f2f2b7137010f5f7ea09d150c57f3761f9a2d54325dc5/${PYYAML_WHEEL_NAME}"
    if [[ -n "$OFFLINE_CACHE" && -f "${OFFLINE_CACHE}/${PYYAML_WHEEL_NAME}" ]]; then
      cp "${OFFLINE_CACHE}/${PYYAML_WHEEL_NAME}" "${WHEELS_DIR}/${PYYAML_WHEEL_NAME}"
    elif [[ -n "$OFFLINE_CACHE" && -f "${OFFLINE_CACHE}/${PYYAML_WHEEL_SHA256}" ]]; then
      cp "${OFFLINE_CACHE}/${PYYAML_WHEEL_SHA256}" "${WHEELS_DIR}/${PYYAML_WHEEL_NAME}"
    else
      curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "${WHEELS_DIR}/${PYYAML_WHEEL_NAME}" "$PYYAML_URL"
    fi
  fi
  if [[ -f "${WHEELS_DIR}/${PYYAML_WHEEL_NAME}" ]]; then
    ACTUAL_PYYAML_SHA=$(sha256sum "${WHEELS_DIR}/${PYYAML_WHEEL_NAME}" | awk '{print $1}')
    if [[ "$ACTUAL_PYYAML_SHA" != "$PYYAML_WHEEL_SHA256" ]]; then
      rm -f "${WHEELS_DIR}/${PYYAML_WHEEL_NAME}"
      echo "SHA-256 mismatch for ${PYYAML_WHEEL_NAME}: expected ${PYYAML_WHEEL_SHA256}, got ${ACTUAL_PYYAML_SHA}" >&2
      exit 1
    fi
  fi
  chown -R root:root "$WHEELS_DIR"
  chmod 0755 "$WHEELS_DIR"
  chmod 0644 "${WHEELS_DIR}"/*.whl 2>/dev/null || true
  assert_worker_readonly "$WHEELS_DIR"
  echo "[WHEELS] Staged read-only CI wheels at ${WHEELS_DIR}"
fi

# Step 4.7: Atomically record root-owned runner lock stamp after all smoke checks pass.
LOCK_SHA256="$(<"${WORK_TMP}/lock_sha256.txt")"
STAMPS_DIR="${TOOLS_BASE}/.prism-toolchain-locks"
STAMP_TARGET="${STAMPS_DIR}/${LOCK_SHA256}.json"
STAMP_STAGE="${STAMPS_DIR}/.${LOCK_SHA256}.staging.$$"
mkdir -p "$STAMPS_DIR"
cp "${WORK_TMP}/lock_stamp.json" "$STAMP_STAGE"
chown root:root "$STAMPS_DIR" "$STAMP_STAGE"
chmod 0755 "$STAMPS_DIR"
chmod 0644 "$STAMP_STAGE"
mv "$STAMP_STAGE" "$STAMP_TARGET"
assert_worker_readonly "$STAMPS_DIR"
echo "[STAMP] Recorded runner lock stamp: ${STAMP_TARGET}"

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
