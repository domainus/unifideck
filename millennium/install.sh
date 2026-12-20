#!/usr/bin/env bash
# Install or update the Decky-compatible Unifideck Millennium plugin and its
# local Python RPC daemon (unifideck-daemon) on Linux (Bazzite/SteamOS/desktop)
# or macOS.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

OS="$(uname -s)"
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
DIST_SRC="${SCRIPT_DIR}/dist"

if [ ! -f "${DIST_SRC}/.millennium/Dist/index.js" ]; then
    echo "ERROR: Built Millennium bundle missing at ${DIST_SRC}/.millennium/Dist/index.js" >&2
    echo "Run: npx rollup -c millennium/rollup.millennium.mjs" >&2
    exit 1
fi

echo "[1/5] Installing Unifideck runtime into ${APP_DIR}..."
mkdir -p "${APP_DIR}/millennium" "${RUNTIME_DIR}/logs"
rsync -a --delete --exclude='__pycache__' --exclude='*.pyc' \
    "${REPO_ROOT}/py_modules/" "${APP_DIR}/py_modules/"
rsync -a --delete "${REPO_ROOT}/defaults/" "${APP_DIR}/defaults/"
rsync -a "${REPO_ROOT}/bin/" "${APP_DIR}/bin/"
cp "${REPO_ROOT}/main.py" "${APP_DIR}/main.py"
cp "${REPO_ROOT}/plugin.json" "${APP_DIR}/plugin.json"
cp "${REPO_ROOT}/package.json" "${APP_DIR}/package.json"
cp "${SCRIPT_DIR}/daemon.py" "${APP_DIR}/millennium/daemon.py"
chmod +x "${APP_DIR}/millennium/daemon.py"
chmod +x "${APP_DIR}/bin/unifideck-launcher" "${APP_DIR}/bin/unifideck-launcher.py" "${APP_DIR}/bin/unifideck-runner" 2>/dev/null || true
if [ "${OS}" = "Darwin" ] && [ -x "${REPO_ROOT}/tools/unifideck-iroh/target/release/unifideck-iroh" ]; then
    cp "${REPO_ROOT}/tools/unifideck-iroh/target/release/unifideck-iroh" "${APP_DIR}/bin/unifideck-iroh"
fi
[ -f "${APP_DIR}/bin/unifideck-iroh" ] && chmod +x "${APP_DIR}/bin/unifideck-iroh"

if [ "${OS}" = "Linux" ] && [ "$(uname -m)" = "x86_64" ]; then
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

if ! "${VENV_DIR}/bin/python" -c "import aiohttp, aiofiles, cryptography, jsonschema" >/dev/null 2>&1; then
    DEPS=("aiohttp>=3.8.0" "aiofiles>=23.0.0" "cryptography>=42.0.0" "jsonschema>=4.20.0")
    if command -v uv >/dev/null 2>&1; then
        uv pip install --python "${VENV_DIR}/bin/python" "${DEPS[@]}"
    else
        "${VENV_DIR}/bin/python" -m pip install --upgrade "${DEPS[@]}"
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
    sleep 1
    launchctl bootstrap "gui/${UID_NUM}" "${PLIST_FILE}" || launchctl kickstart -k "gui/${UID_NUM}/com.unifideck.daemon"
    echo "LaunchAgent loaded: com.unifideck.daemon"
fi

echo "Done! Restart Steam (or reload Millennium plugins) to open Unifideck in the Millennium sidebar."
