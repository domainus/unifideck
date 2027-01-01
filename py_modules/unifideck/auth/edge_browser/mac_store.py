"""Mac store windows use a dedicated profile, never the user's personal tabs."""
from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .chrome_installer import _MACOS_BROWSER_APPS, browser_root
from .launch import _spawn_edge_process

if TYPE_CHECKING:
    from .edge import EdgeBrowser

logger = logging.getLogger(__name__)

_DEFAULT_APP = (
    'ObjC.import("AppKit"); '
    '$.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL('
    '$.NSURL.URLWithString("https://example.com")).path.js'
)


def default_app() -> Path | None:
    try:
        path = subprocess.check_output(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _DEFAULT_APP],
            text=True, timeout=3, stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(path) if path else None


def _command(app: Path, profile: Path, port: int, url: str) -> list[str]:
    debug = f"--remote-debugging-port={port}"
    if app.name == "Ardia.app":
        return [str(app / "Contents/MacOS/Ardia"), "--data-dir", str(profile),
                "--no-ipc", "--no-onboarding", debug, "--open-url", url]
    executable = dict(_MACOS_BROWSER_APPS).get(app.name)
    if not executable:
        return []
    return [str(app / executable), f"--user-data-dir={profile}", debug,
            "--no-first-run", "--no-default-browser-check", url]


def _wait_for_browser(browser: EdgeBrowser, port: int) -> bool:
    proc = browser.process
    deadline = time.monotonic() + 6
    while proc is not None and proc.poll() is None and time.monotonic() < deadline:
        if browser.cdp_alive(port):
            return True
        try:
            proc.wait(timeout=0.15)
        except subprocess.TimeoutExpired:
            continue
    return False


def launch_default(browser: EdgeBrowser, store: str, action: str, url: str) -> bool:
    """Return False to try the existing Chrome launcher on unsupported or failed starts."""
    app = default_app()
    if not app or not url.startswith("https://"):
        return False
    port = browser.storefront_cdp_port() if action == "storefront" else browser.cdp_port
    profile = browser_root() / "stores" / app.stem / store
    args = _command(app, profile, port, url)
    if not args or browser.find_cmd() == [args[0]]:
        return False
    try:
        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        browser.kill()
        if browser.cdp_alive(port):
            return False
        if not _spawn_edge_process(browser, args, "a", "Store"):
            return False
        if _wait_for_browser(browser, port):
            logger.info("Store window ready: %s (%s)", store, app.name)
            return True
    except OSError:
        logger.warning("Default browser unavailable for %s", store)
    browser.kill()
    return False
