"""Linux XDG Start Menu (.desktop) entries for installed Unifideck games.

Steam automatically writes ``~/.local/share/applications/<Game>.desktop``
files for native Steam installs so games appear in KDE Plasma / GNOME
application launchers. Non-Steam shortcuts managed by Unifideck do not get
those entries from Steam, so this module maintains Unifideck-owned
``unifideck-<unsigned_appid>.desktop`` files for **installed** games only.

Key invariants:
- Linux-only by default (macOS/Windows are no-ops unless ``app_dir`` is passed).
- Deterministic filename ``unifideck-<unsigned_appid>.desktop`` plus an
  in-file ``X-Unifideck-Managed=true`` marker so we never collide with or
  delete Steam's own or user-created ``.desktop`` files.
- Launches through Steam using the canonical 64-bit shortcut GameID
  ``(unsigned_appid << 32) | 0x02000000`` so Proton, overlay, controller
  profiles, playtime, and cloud saves behave identically to launching inside
  Steam.
- Resolves ``XDG_DATA_HOME`` / ``HOME`` at call time (never at import time)
  so tests remain isolated.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from unifideck.steam.window_env import shortcut_game_id

from .games_map import GameMapEntry
from .launch_options import get_full_id
from .write_guard import is_ours

logger = logging.getLogger(__name__)

_MANAGED_MARKER = "X-Unifideck-Managed=true"
_FILENAME_RE = re.compile(r"^unifideck-(\d+)\.desktop$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")

_STORE_LABELS: dict[str, str] = {
    "amazon": "Amazon Games",
    "battlenet": "Battle.net",
    "dlsite": "DLsite",
    "dmm": "FANZA",
    "ea": "EA",
    "epic": "Epic Games",
    "gamevault": "GameVault",
    "gog": "GOG",
    "itch": "itch.io",
    "jastusa": "JAST USA",
    "microsoft": "Xbox",
    "romm": "RomM",
    "selfhosted": "Self-Hosted",
    "ubisoft": "Ubisoft",
}


def desktop_entries_supported() -> bool:
    """Return True on Linux where XDG ``.desktop`` application menus apply."""
    return sys.platform == "linux"


def applications_dir() -> Path:
    """Return the user's XDG applications directory (resolved at call time)."""
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "applications"


def steam_exec_prefix() -> str:
    """Command prefix to open a ``steam://`` URI on this Linux host."""
    if shutil.which("steam"):
        return "steam"
    flatpak_dirs = (
        Path("/var/lib/flatpak/app/com.valvesoftware.Steam"),
        Path.home() / ".local" / "share" / "flatpak" / "app" / "com.valvesoftware.Steam",
    )
    if shutil.which("flatpak") and any(d.is_dir() for d in flatpak_dirs):
        return "flatpak run com.valvesoftware.Steam"
    return "xdg-open"


def _sanitize_desktop_value(value: str) -> str:
    """Escape backslashes and strip control/newline characters for XDG values."""
    cleaned = _CONTROL_RE.sub(" ", value).strip()
    return cleaned.replace("\\", "\\\\")


def _normalize_ostree_path(path: Path) -> str:
    """Keep ``/home/...`` instead of ``/var/home/...`` on ostree/Bazzite."""
    resolved = str(path)
    if resolved.startswith("/var/home/"):
        alt = "/home/" + resolved[len("/var/home/"):]
        if Path(alt).exists():
            return alt
    return resolved


def _resolve_icon(
    entry: dict[str, Any], grid_dir: Path | None, unsigned_app_id: int,
) -> str:
    """Resolve the best local PNG/JPG icon path, falling back to ``steam``."""
    raw_icon = entry.get("icon")
    if isinstance(raw_icon, str) and raw_icon.strip():
        candidate = Path(raw_icon.strip())
        if candidate.is_file():
            return _normalize_ostree_path(candidate)

    if grid_dir is not None and grid_dir.is_dir():
        for suffix in (
            "_icon.png", "_icon.jpg", "p.png", "p.jpg", ".png", ".jpg",
        ):
            candidate = grid_dir / f"{unsigned_app_id}{suffix}"
            if candidate.is_file():
                return _normalize_ostree_path(candidate)
    return "steam"


def render_desktop_entry(
    app_name: str,
    app_id: int,
    store: str,
    game_key: str,
    icon: str,
    exec_prefix: str,
) -> str:
    """Render an XDG ``.desktop`` entry launching the shortcut via Steam."""
    unsigned = app_id & 0xFFFFFFFF
    game_id64 = shortcut_game_id(unsigned)
    store_label = _STORE_LABELS.get(store.lower(), store.capitalize() or "Game")
    safe_name = _sanitize_desktop_value(app_name)
    safe_icon = _sanitize_desktop_value(icon or "steam")
    safe_key = _sanitize_desktop_value(game_key)
    safe_store = _sanitize_desktop_value(store_label).replace(";", "")
    lines = [
        "[Desktop Entry]",
        f"Name={safe_name}",
        "Comment=Play this game on Steam",
        f"Exec={exec_prefix} steam://rungameid/{game_id64}",
        f"Icon={safe_icon}",
        "Terminal=false",
        "Type=Application",
        "Categories=Game;",
        f"Keywords=Unifideck;Steam;{safe_store};",
        "StartupNotify=true",
        _MANAGED_MARKER,
        f"X-Unifideck-AppId={unsigned}",
        f"X-Unifideck-GameKey={safe_key}",
    ]
    return "\n".join(lines) + "\n"


def _desktop_filename(app_id: int) -> str:
    """Deterministic managed filename for ``app_id``."""
    return f"unifideck-{app_id & 0xFFFFFFFF}.desktop"


def _is_managed_desktop_file(path: Path) -> bool:
    """True only if ``path`` matches our naming pattern AND in-file marker."""
    if not path.is_file() or not _FILENAME_RE.match(path.name):
        return False
    try:
        return _MANAGED_MARKER in path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _write_if_changed(path: Path, content: str) -> bool:
    """Atomically write ``content`` with mode 0o755 only when changed."""
    try:
        if path.is_file():
            existing = path.read_text(encoding="utf-8")
            mode = path.stat().st_mode & 0o777
            if existing == content and (mode & 0o100):
                return False
    except OSError:
        pass

    fd, tmp_name = tempfile.mkstemp(
        prefix=".unifideck-desktop-", suffix=".tmp", dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        tmp_path.chmod(0o755)
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return True


def _refresh_desktop_cache(app_dir: Path) -> None:
    """Best-effort refresh of the XDG desktop database after menu changes."""
    updater = shutil.which("update-desktop-database")
    if not updater:
        return
    try:
        subprocess.run(
            [updater, str(app_dir)],
            check=False,
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        logger.debug("[DesktopEntries] update-desktop-database skipped: %s", e)


def _has_not_installed_tag(entry: dict[str, Any]) -> bool:
    """True when ``tags`` still carries the Unifideck ``Not Installed`` marker."""
    tags = entry.get("tags")
    if not isinstance(tags, dict):
        return False
    return any(v == "Not Installed" for v in tags.values())


def _index_owned_shortcuts(
    shortcuts: dict[str, Any], launcher_path: str,
) -> tuple[dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    """Index Unifideck-owned ``shortcuts.vdf`` entries by ``store:id`` and ``appid``."""
    root = shortcuts.get("shortcuts") if isinstance(shortcuts, dict) else None
    if not isinstance(root, dict):
        return {}, {}
    by_key: dict[str, dict[str, Any]] = {}
    by_appid: dict[int, dict[str, Any]] = {}
    for entry in root.values():
        if not isinstance(entry, dict) or not is_ours(entry, launcher_path):
            continue
        appid = entry.get("appid")
        if not isinstance(appid, int):
            continue
        by_appid[appid] = entry
        launch = entry.get("LaunchOptions")
        if isinstance(launch, str):
            full_id = get_full_id(launch)
            if full_id:
                by_key[full_id] = entry
    return by_key, by_appid


def _collect_installed_entries(
    shortcuts: dict[str, Any],
    games_map: dict[str, GameMapEntry],
    launcher_path: str,
) -> dict[int, tuple[str, str, str, dict[str, Any]]]:
    """Build ``{unsigned_app_id: (app_name, store, game_key, vdf_entry)}``."""
    by_key, by_appid = _index_owned_shortcuts(shortcuts, launcher_path)
    installed: dict[int, tuple[str, str, str, dict[str, Any]]] = {}
    for game_key, map_entry in games_map.items():
        if not map_entry.exe or map_entry.exe == "xcloud" or ":" not in game_key:
            continue
        vdf_entry = by_key.get(game_key)
        if vdf_entry is None and map_entry.app_id:
            vdf_entry = by_appid.get(map_entry.app_id)
        if vdf_entry is None or _has_not_installed_tag(vdf_entry):
            continue
        appid = vdf_entry.get("appid")
        app_name = vdf_entry.get("AppName")
        if not isinstance(appid, int) or not isinstance(app_name, str) or not app_name.strip():
            continue
        store = game_key.split(":", 1)[0]
        installed[appid & 0xFFFFFFFF] = (app_name.strip(), store, game_key, vdf_entry)
    return installed


def _prune_stale_entries(app_dir: Path, keep_unsigned: set[int]) -> int:
    """Remove Unifideck-managed ``.desktop`` files not in ``keep_unsigned``."""
    if not app_dir.is_dir():
        return 0
    removed = 0
    for path in app_dir.glob("unifideck-*.desktop"):
        match = _FILENAME_RE.match(path.name)
        if not match or int(match.group(1)) in keep_unsigned:
            continue
        if not _is_managed_desktop_file(path):
            continue
        try:
            path.unlink()
            removed += 1
        except OSError as e:
            logger.debug("[DesktopEntries] failed to remove %s: %s", path, e)
    return removed


def _write_installed_entries(
    app_dir: Path,
    installed: dict[int, tuple[str, str, str, dict[str, Any]]],
    grid_dir: Path | None,
) -> int:
    """Write or update ``.desktop`` entries for every installed game."""
    if not installed:
        return 0
    app_dir.mkdir(parents=True, exist_ok=True)
    exec_prefix = steam_exec_prefix()
    written = 0
    for unsigned_id, (app_name, store, game_key, vdf_entry) in installed.items():
        icon = _resolve_icon(vdf_entry, grid_dir, unsigned_id)
        content = render_desktop_entry(
            app_name, unsigned_id, store, game_key, icon, exec_prefix,
        )
        target = app_dir / _desktop_filename(unsigned_id)
        if _write_if_changed(target, content):
            written += 1
    return written


def sync_desktop_entries(
    shortcuts: dict[str, Any],
    games_map: dict[str, GameMapEntry],
    *,
    grid_dir: Path | None = None,
    launcher_path: str = "",
    app_dir: Path | None = None,
    refresh_cache: bool = True,
) -> dict[str, int]:
    """Sync XDG Start Menu entries to match currently installed games."""
    if app_dir is None:
        if not desktop_entries_supported():
            return {"written": 0, "removed": 0}
        app_dir = applications_dir()

    installed = _collect_installed_entries(shortcuts, games_map, launcher_path)
    written = _write_installed_entries(app_dir, installed, grid_dir)
    removed = _prune_stale_entries(app_dir, set(installed))
    if written > 0 or removed > 0:
        if refresh_cache:
            _refresh_desktop_cache(app_dir)
        logger.info(
            "[DesktopEntries] synced start menu entries (written=%d, removed=%d)",
            written, removed,
        )
    return {"written": written, "removed": removed}
