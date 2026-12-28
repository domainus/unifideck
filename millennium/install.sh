#!/usr/bin/env bash
# Install or update the Decky-compatible Unifideck Millennium plugin and its
# local Python RPC daemon (unifideck-daemon) on Linux (Bazzite/SteamOS/desktop)
# or macOS.
#
# Usage:
#   # From a built local checkout:
#   bash millennium/install.sh
#
#   # One-line remote install from the latest GitHub Release:
#   curl -fsSL https://raw.githubusercontent.com/domainus/unifideck/main/millennium/install.sh | bash
#
#   # Pin a specific release tag:
#   bash millennium/install.sh --from-release Release-0.9.3
set -euo pipefail

GITHUB_REPO="${UNIFIDECK_GITHUB_REPO:-domainus/unifideck}"
FROM_RELEASE=""
FORCE_RELEASE=0

while [ $# -gt 0 ]; do
    case "$1" in
        --from-release)
            FORCE_RELEASE=1
            if [ $# -ge 2 ] && [[ "$2" != --* ]]; then
                FROM_RELEASE="$2"
                shift
            fi
            ;;
        --from-release=*)
            FORCE_RELEASE=1
            FROM_RELEASE="${1#*=}"
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 2
            ;;
    esac
    shift
done

SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
else
    REPO_ROOT=""
fi

OS="$(uname -s)"
ARCH="$(uname -m)"
RUNTIME_DIR="${DECKY_PLUGIN_RUNTIME_DIR:-${HOME}/.local/share/unifideck}"
APP_DIR="${RUNTIME_DIR}/app"
VENV_DIR="${RUNTIME_DIR}/venv"

if [ "${OS}" = "Darwin" ]; then
    MILLENNIUM_PLUGINS_DIR="${MILLENNIUM_PLUGINS_DIR:-${HOME}/Library/Application Support/Millennium/plugins}"
    MILLENNIUM_CONFIG_FILE="${MILLENNIUM_CONFIG_FILE:-${HOME}/Library/Application Support/Millennium/config.json}"
else
    MILLENNIUM_PLUGINS_DIR="${MILLENNIUM_PLUGINS_DIR:-${HOME}/.local/share/millennium/plugins}"
    MILLENNIUM_CONFIG_FILE="${MILLENNIUM_CONFIG_FILE:-${HOME}/.config/millennium/config.json}"
fi

PLUGIN_TARGET="${MILLENNIUM_PLUGINS_DIR}/unifideck"
TMP_STAGE=""
cleanup() {
    if [ -n "${TMP_STAGE}" ]; then
        rm -rf "${TMP_STAGE}"
    fi
}
trap cleanup EXIT

fetch_release_stage() {
    TMP_STAGE="$(mktemp -d)"
    local api_url
    if [ -n "${FROM_RELEASE}" ]; then
        api_url="https://api.github.com/repos/${GITHUB_REPO}/releases/tags/${FROM_RELEASE}"
    else
        api_url="https://api.github.com/repos/${GITHUB_REPO}/releases/latest"
    fi
    echo "[0/5] Fetching release metadata from ${api_url}..."
    local meta="${TMP_STAGE}/release.json"
    curl -fsSL -H "Accept: application/vnd.github+json" "${api_url}" -o "${meta}"

    local zip_url sums_url darwin_url zip_name
    zip_url="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(next((a["browser_download_url"] for a in d.get("assets",[]) if a["name"].endswith(".zip")), ""))' "${meta}")"
    zip_name="$(basename "${zip_url}")"
    sums_url="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(next((a["browser_download_url"] for a in d.get("assets",[]) if a["name"]=="SHA256SUMS.txt"), ""))' "${meta}")"
    darwin_url="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(next((a["browser_download_url"] for a in d.get("assets",[]) if a["name"]=="unifideck-iroh-darwin-arm64"), ""))' "${meta}")"

    if [ -z "${zip_url}" ]; then
        echo "ERROR: No release ZIP asset found at ${api_url}" >&2
        exit 1
    fi

    echo "  Downloading ${zip_name}..."
    curl -fsSL "${zip_url}" -o "${TMP_STAGE}/${zip_name}"
    if [ -n "${sums_url}" ]; then
        curl -fsSL "${sums_url}" -o "${TMP_STAGE}/SHA256SUMS.txt" || true
    fi

    verify_sha() {
        local fname="$1"
        [ -f "${TMP_STAGE}/SHA256SUMS.txt" ] || return 0
        python3 - "${TMP_STAGE}/SHA256SUMS.txt" "${TMP_STAGE}/${fname}" "${fname}" <<'PY'
import hashlib, pathlib, sys
sums = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
target = pathlib.Path(sys.argv[2])
name = sys.argv[3]
want = ""
for line in sums.splitlines():
    parts = line.split(None, 1)
    if len(parts) == 2 and pathlib.Path(parts[1].lstrip("*").strip()).name == name:
        want = parts[0].lower()
        break
if want:
    got = hashlib.sha256(target.read_bytes()).hexdigest().lower()
    if got != want:
        raise SystemExit(f"SHA-256 mismatch for {name}: expected {want}, got {got}")
    print(f"  Verified SHA-256 for {name}")
PY
    }

    verify_sha "${zip_name}"
    unzip -q "${TMP_STAGE}/${zip_name}" -d "${TMP_STAGE}/extracted"
    if [ -d "${TMP_STAGE}/extracted/Unifideck" ]; then
        REPO_ROOT="${TMP_STAGE}/extracted/Unifideck"
    else
        REPO_ROOT="${TMP_STAGE}/extracted"
    fi
    SCRIPT_DIR="${REPO_ROOT}/millennium"

    if [ "${OS}" = "Darwin" ] && { [ "${ARCH}" = "arm64" ] || [ "${ARCH}" = "aarch64" ]; } && [ -n "${darwin_url}" ]; then
        echo "  Downloading native macOS arm64 unifideck-iroh..."
        curl -fsSL "${darwin_url}" -o "${TMP_STAGE}/unifideck-iroh-darwin-arm64"
        verify_sha "unifideck-iroh-darwin-arm64"
        mkdir -p "${REPO_ROOT}/bin"
        cp "${TMP_STAGE}/unifideck-iroh-darwin-arm64" "${REPO_ROOT}/bin/unifideck-iroh"
        chmod +x "${REPO_ROOT}/bin/unifideck-iroh"
    fi
}

if [ "${FORCE_RELEASE}" -eq 1 ] || [ -z "${SCRIPT_DIR}" ] || [ ! -f "${SCRIPT_DIR}/dist/.millennium/Dist/index.js" ]; then
    if [ "${FORCE_RELEASE}" -eq 1 ] || [ -z "${REPO_ROOT}" ] || [ ! -f "${REPO_ROOT}/main.py" ]; then
        fetch_release_stage
    else
        echo "ERROR: Built Millennium bundle missing at ${SCRIPT_DIR}/dist/.millennium/Dist/index.js" >&2
        echo "Run: pnpm run build:millennium  (or pass --from-release)" >&2
        exit 1
    fi
fi

DIST_SRC="${SCRIPT_DIR}/dist"

echo "[1/5] Installing Unifideck runtime into ${APP_DIR}..."
mkdir -p "${APP_DIR}/millennium" "${RUNTIME_DIR}/logs" "${APP_DIR}/defaults"
PY_MODS_EXCLUDES=(--exclude='__pycache__' --exclude='*.pyc' --exclude='pip' --exclude='pip-*.dist-info')
if [ "${OS}" = "Darwin" ]; then
    # Never let Linux manylinux wheels from a Decky release ZIP shadow native
    # macOS arm64 packages installed in ${VENV_DIR}.
    PY_MODS_EXCLUDES+=(
        --exclude='*.so'
        --exclude='*.dist-info'
        --exclude='aiohappyeyeballs'
        --exclude='aiohttp'
        --exclude='aiosignal'
        --exclude='attr'
        --exclude='attrs'
        --exclude='cffi'
        --exclude='cryptography'
        --exclude='frozenlist'
        --exclude='idna'
        --exclude='jsonschema'
        --exclude='jsonschema_specifications'
        --exclude='multidict'
        --exclude='propcache'
        --exclude='pycparser'
        --exclude='referencing'
        --exclude='rpds'
        --exclude='typing_extensions.py'
        --exclude='websockets'
        --exclude='yarl'
    )
fi
rsync -a --delete "${PY_MODS_EXCLUDES[@]}" \
    "${REPO_ROOT}/py_modules/" "${APP_DIR}/py_modules/"
if [ -d "${REPO_ROOT}/defaults" ]; then
    rsync -a --delete "${REPO_ROOT}/defaults/" "${APP_DIR}/defaults/"
elif [ -f "${REPO_ROOT}/config.json" ]; then
    cp "${REPO_ROOT}/config.json" "${APP_DIR}/defaults/config.json"
fi
if [ "${OS}" = "Darwin" ]; then
    rsync -a --exclude=butler/ "${REPO_ROOT}/bin/" "${APP_DIR}/bin/"
else
    rsync -a "${REPO_ROOT}/bin/" "${APP_DIR}/bin/"
fi
cp "${REPO_ROOT}/main.py" "${APP_DIR}/main.py"
cp "${REPO_ROOT}/plugin.json" "${APP_DIR}/plugin.json"
cp "${REPO_ROOT}/package.json" "${APP_DIR}/package.json"
if [ -f "${REPO_ROOT}/requirements.txt" ]; then
    cp "${REPO_ROOT}/requirements.txt" "${APP_DIR}/requirements.txt"
fi
cp "${SCRIPT_DIR}/daemon.py" "${APP_DIR}/millennium/daemon.py"
chmod +x "${APP_DIR}/millennium/daemon.py"
chmod +x "${APP_DIR}/bin/unifideck-launcher" "${APP_DIR}/bin/unifideck-launcher.py" "${APP_DIR}/bin/unifideck-runner" 2>/dev/null || true
if [ "${OS}" = "Darwin" ] && [ -x "${REPO_ROOT}/tools/unifideck-iroh/target/release/unifideck-iroh" ]; then
    cp "${REPO_ROOT}/tools/unifideck-iroh/target/release/unifideck-iroh" "${APP_DIR}/bin/unifideck-iroh"
fi
[ -f "${APP_DIR}/bin/unifideck-iroh" ] && chmod +x "${APP_DIR}/bin/unifideck-iroh"

if [ "${OS}" = "Darwin" ]; then
    python3 "${APP_DIR}/py_modules/unifideck/core/binaries/mac_tools.py" "${APP_DIR}/bin"
fi
if [ "${OS}" = "Linux" ] && [ "${ARCH}" = "x86_64" ]; then
    python3 - "${APP_DIR}/package.json" "${APP_DIR}/bin" <<'PY'
import hashlib, json, pathlib, stat, sys, urllib.request
pkg = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
bin_dir = pathlib.Path(sys.argv[2])
bin_dir.mkdir(parents=True, exist_ok=True)
for item in pkg.get("remote_binary", []):
    name = item.get("name")
    url = item.get("url")
    expected = item.get("sha256hash", "").lower()
    if not name or not url:
        continue
    dest = bin_dir / name
    if dest.exists() and dest.stat().st_size > 0:
        continue
    print(f"  Downloading {name}...")
    tmp = bin_dir / f".{name}.tmp"
    try:
        urllib.request.urlretrieve(url, tmp)
        digest = hashlib.sha256(tmp.read_bytes()).hexdigest().lower()
        if expected and digest != expected:
            print(f"  WARNING: checksum mismatch for {name}, skipping", file=sys.stderr)
            tmp.unlink(missing_ok=True)
            continue
        tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        tmp.replace(dest)
    except Exception as exc:
        print(f"  WARNING: failed to download {name}: {exc}", file=sys.stderr)
        tmp.unlink(missing_ok=True)

PY
fi

# Keep the CLI and its extraction libraries from the same pinned archive.
case "${OS}-${ARCH}" in
    Darwin-arm64|Darwin-aarch64) target=darwin-arm64 ;;
    Darwin-x86_64) target=darwin-amd64 ;;
    Linux-x86_64) target=linux-amd64 ;;
    *) target="" ;;
esac
if [ -n "$target" ]; then
    python3 - "${APP_DIR}/bin" "$target" <<'PY'
import hashlib, pathlib, shutil, stat, sys, tempfile, urllib.request, zipfile

bin_dir = pathlib.Path(sys.argv[1])
target = sys.argv[2]
butler_dir = bin_dir / "butler"
butler_sha = {
    "linux-amd64": "4f2a3f22b12f870923504d4b6935535cad377b45859f5fe9419e3adc0611a48c",
    "darwin-arm64": "5a5fcd3dc83de480748223388d9b5d6eab8df786bedb5d6730ffe59df87b2c5b",
    "darwin-amd64": "70a4b8543fddee7031052ea76f1846ba071913148e20cf7a2f18421702fc1929",
}[target]
lib = "libc7zip.dylib" if target.startswith("darwin") else "libc7zip.so"
stamp = butler_dir / ".archive-sha256"
matching_archive = target == "linux-amd64" or (stamp.is_file() and stamp.read_text() == butler_sha)
if not (matching_archive and
        all((butler_dir / name).is_file() for name in ("butler", "7z.so", lib))):
    butler_url = f"https://broth.itch.zone/butler/{target}/15.31.0/archive/default"
    print("  Downloading butler 15.31.0...")
    tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix=".butler-", dir=bin_dir))
    try:
        zpath = tmp_dir / "butler.zip"
        request = urllib.request.Request(butler_url, headers={"User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            zpath.write_bytes(response.read())
        digest = hashlib.sha256(zpath.read_bytes()).hexdigest().lower()
        if digest != butler_sha:
            print("  WARNING: checksum mismatch for butler, skipping", file=sys.stderr)
        else:
            out_dir = tmp_dir / "out"
            with zipfile.ZipFile(zpath) as zf:
                zf.extractall(out_dir)
            extracted_bin = out_dir / "butler"
            extracted_bin.chmod(extracted_bin.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            (out_dir / stamp.name).write_text(butler_sha)
            if butler_dir.exists():
                shutil.rmtree(butler_dir)
            out_dir.replace(butler_dir)
    except Exception as exc:
        print(f"  WARNING: failed to download butler: {exc}", file=sys.stderr)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
PY
fi

echo "[2/5] Preparing isolated Python venv at ${VENV_DIR}..."
pick_python() {
    for candidate in python3.13 python3.12 python3.14 python3.11 python3; do
        if command -v "${candidate}" >/dev/null 2>&1; then
            command -v "${candidate}"
            return 0
        fi
    done
    return 1
}

PYTHON_BIN="$(pick_python)"
if [ ! -x "${VENV_DIR}/bin/python" ]; then
    if command -v uv >/dev/null 2>&1; then
        uv venv --python "${PYTHON_BIN}" "${VENV_DIR}"
    else
        "${PYTHON_BIN}" -m venv "${VENV_DIR}"
    fi
fi

if ! "${VENV_DIR}/bin/python" -c "import aiohttp, aiofiles, attrs, cryptography, jsonschema, websockets, websockets.asyncio.client, websockets.proxy" >/dev/null 2>&1; then
    if [ -f "${APP_DIR}/requirements.txt" ]; then
        INSTALL_ARGS=(-r "${APP_DIR}/requirements.txt" "aiofiles>=23.0.0")
    else
        INSTALL_ARGS=("aiohttp>=3.10.11,<4.0" "aiofiles>=23.0.0" "attrs>=23.2.0,<24.0" "cryptography>=50.0.0,<51.0" "jsonschema>=4.17,<4.24" "websockets>=13.1,<17")
    fi
    if command -v uv >/dev/null 2>&1; then
        uv pip install --python "${VENV_DIR}/bin/python" "${INSTALL_ARGS[@]}"
    else
        "${VENV_DIR}/bin/python" -m pip install --upgrade "${INSTALL_ARGS[@]}"
    fi
fi

echo "[3/5] Installing Millennium plugin into ${PLUGIN_TARGET}..."
mkdir -p "${PLUGIN_TARGET}"
rsync -a --delete "${DIST_SRC}/" "${PLUGIN_TARGET}/"

echo "[4/5] Ensuring 'unifideck' is enabled in ${MILLENNIUM_CONFIG_FILE}..."
if [ -f "${MILLENNIUM_CONFIG_FILE}" ]; then
    "${VENV_DIR}/bin/python" - "${MILLENNIUM_CONFIG_FILE}" <<'PY'
import json, pathlib, sys
cfg_path = pathlib.Path(sys.argv[1])
data = json.loads(cfg_path.read_text(encoding="utf-8"))
plugins = data.setdefault("plugins", {})
enabled = plugins.setdefault("enabledPlugins", [])
if "unifideck" not in enabled:
    enabled.append("unifideck")
    cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print("Enabled 'unifideck' in Millennium config.")
else:
    print("'unifideck' already enabled in Millennium config.")
PY
else
    echo "NOTE: Millennium config not found at ${MILLENNIUM_CONFIG_FILE} yet; enable 'Unifideck' in Millennium Settings once installed."
fi

echo "[5/5] Installing and starting background service..."
if [ "${OS}" = "Linux" ]; then
    UNIT_DIR="${HOME}/.config/systemd/user"
    UNIT_FILE="${UNIT_DIR}/unifideck-daemon.service"
    mkdir -p "${UNIT_DIR}"
    cat > "${UNIT_FILE}" <<EOF
[Unit]
Description=Unifideck Local RPC Daemon (Millennium Bridge)
After=network-online.target

[Service]
Type=simple
Environment=DECKY_PLUGIN_DIR=${APP_DIR}
Environment=DECKY_PLUGIN_RUNTIME_DIR=${RUNTIME_DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart=${VENV_DIR}/bin/python ${APP_DIR}/millennium/daemon.py --plugin-dir ${APP_DIR} --runtime-dir ${RUNTIME_DIR}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now unifideck-daemon.service
    systemctl --user restart unifideck-daemon.service
    echo "systemd user service active: unifideck-daemon.service"
elif [ "${OS}" = "Darwin" ]; then
    PLIST_DIR="${HOME}/Library/LaunchAgents"
    PLIST_FILE="${PLIST_DIR}/com.unifideck.daemon.plist"
    mkdir -p "${PLIST_DIR}"
    cat > "${PLIST_FILE}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.unifideck.daemon</string>
  <key>ProgramArguments</key>
  <array>
    <string>${VENV_DIR}/bin/python</string>
    <string>${APP_DIR}/millennium/daemon.py</string>
    <string>--plugin-dir</string>
    <string>${APP_DIR}</string>
    <string>--runtime-dir</string>
    <string>${RUNTIME_DIR}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>DECKY_PLUGIN_DIR</key>
    <string>${APP_DIR}</string>
    <key>DECKY_PLUGIN_RUNTIME_DIR</key>
    <string>${RUNTIME_DIR}</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${RUNTIME_DIR}/logs/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${RUNTIME_DIR}/logs/launchd.err.log</string>
</dict>
</plist>
EOF
    UID_NUM="$(id -u)"
    launchctl bootout "gui/${UID_NUM}/com.unifideck.daemon" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        launchctl print "gui/${UID_NUM}/com.unifideck.daemon" >/dev/null 2>&1 || break
        sleep 0.5
    done
    if ! launchctl bootstrap "gui/${UID_NUM}" "${PLIST_FILE}" 2>/dev/null; then
        sleep 1
        launchctl bootstrap "gui/${UID_NUM}" "${PLIST_FILE}" || launchctl kickstart -k "gui/${UID_NUM}/com.unifideck.daemon"
    fi
    echo "LaunchAgent loaded: com.unifideck.daemon"
fi

echo "Done! Restart Steam (or reload Millennium plugins) to open Unifideck in the Millennium sidebar."
