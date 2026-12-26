"""services/shortcut/reconcile_helpers.py — pure helpers for reconcile.

Stateless module helpers split out of ``reconcile_phases.py`` (which had
crossed the 550-LOC volumetry cap): the one-time migration-marker touch,
the duplicate-shortcut sweep, the "restart Steam" banner, and the
launch-options index. ``_ReconcilePhasesMixin`` imports these.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from .launch_options import get_full_id

logger = logging.getLogger(__name__)


def touch_marker(marker: Path) -> None:
    """Create a one-time migration marker file (best-effort)."""
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("done", encoding="utf-8")
    except OSError as e:
        logger.warning(
            "[ShortcutService] could not write migration marker %s: %s",
            marker, e,
        )


def dedup_shortcuts(
    shortcuts_dict: dict[str, Any], launcher_path: str = "",
) -> int:
    """Drop duplicate VDF entries sharing launch-options; return the count.

    Scores each group by metadata richness and keeps the winner. Only
    Unifideck-managed entries are candidates — ``launcher_path`` is the
    ownership gate, see :func:`dedup.find_duplicate_losers`.
    """
    from .dedup import find_duplicate_losers
    losers = find_duplicate_losers(shortcuts_dict, launcher_path)
    for loser_key in losers:
        shortcuts_dict.pop(loser_key, None)
    return len(losers)


def log_restart_banner(added: int, removed: int, reclaimed: int) -> None:
    """Log the "restart Steam to see changes" banner for tailed logs."""
    for line in (
        "=" * 60,
        "IMPORTANT: Steam restart required to see shortcut changes!",
        f"  (added={added} removed={removed} reclaimed={reclaimed})",
        ("Please EXIT Steam completely and restart for the "
         "shortcuts.vdf changes to take effect."),
        "=" * 60,
    ):
        logger.warning("[ShortcutService] %s", line)


def build_launch_index(
    shortcuts_dict: dict[str, Any], launcher_path: str = "",
) -> dict[str, str]:
    """Map ``"store:game_id"`` → VDF ordinal key for *our* shortcuts.

    One O(N) pass over ``shortcuts_dict`` so per-game lookups in
    ``_sync_one_game`` are O(1). Entries with missing or
    non-string ``LaunchOptions`` and entries whose
    ``LaunchOptions`` doesn't parse as Unifideck form are
    skipped silently.

    Foreign entries are skipped too, and that gate is load-bearing in
    an unobvious way. A shortcut we do not own can carry one of our
    tokens — NonSteamLaunchers writes ``battlenet:<id>`` into its own
    Battle.net row — and indexing it made that row *claim* the game:
    reconcile updated the user's shortcut instead of creating ours, the
    stale-sweep then dropped the row it had just rewritten, and the
    write-back merge restored the user's original from disk. Their
    shortcut survived, but **ours was never written at all** — a game
    silently missing from the library with nothing in the tally to say
    so (it counts as ``kept``).

    Skipping them means both shortcuts coexist, which is the honest
    outcome: their launcher entry and our game entry are different
    things that happen to share an id.
    """
    from .write_guard import is_ours

    launch_to_key: dict[str, str] = {}
    for vdf_key, entry in shortcuts_dict.items():
        if not isinstance(entry, dict) or not is_ours(entry, launcher_path):
            continue
        launch = entry.get("LaunchOptions", "")
        if not isinstance(launch, str) or not launch:
            continue
        full_id = get_full_id(launch)
        if full_id:
            launch_to_key[full_id] = vdf_key
    return launch_to_key


def build_appid_index(
    shortcuts_dict: dict[str, Any], launcher_path: str = "",
) -> dict[int, str]:
    """Map Steam ``appid`` → VDF ordinal key for *our* shortcuts in O(N)."""
    from .write_guard import is_ours

    appid_to_key: dict[int, str] = {}
    for vdf_key, entry in shortcuts_dict.items():
        if not isinstance(entry, dict):
            continue
        aid = entry.get("appid")
        if (
            isinstance(aid, int)
            and aid not in appid_to_key
            and is_ours(entry, launcher_path)
        ):
            appid_to_key[aid] = vdf_key
    return appid_to_key


def local_icon_path(candidate: Any) -> str:
    """Return ``candidate`` only when it is a local PNG/JPG icon path.

    Steam's ``shortcuts.vdf`` ``icon`` field only accepts local filesystem
    paths (and Linux/macOS Steam CEF cannot render ``.ico`` files). Store
    adapters often populate ``Game.icon_url`` with ``https://...`` URLs;
    writing those into ``shortcuts.vdf`` breaks shortcut icons and clobbers
    local grid icons on every sync.
    """
    if not isinstance(candidate, str):
        return ""
    cleaned = candidate.strip()
    if not cleaned:
        return ""
    lower = cleaned.lower()
    if lower.startswith(("http://", "https://", "data:", "file://")):
        return ""
    if lower.endswith(".ico"):
        return ""
    return cleaned


def build_shortcut_entry(
    game: Any, app_id: int, launcher: str,
) -> dict[str, Any]:
    """Construct a shortcuts.vdf entry dict for ``game``."""
    from .games_map import UNIFIDECK_TAG
    from .launch_options import with_store_defaults

    exe_quoted = f'"{launcher}"' if launcher else '""'
    start_dir = f'"{game.install_path}"' if game.install_path else '""'
    full_id = f"{game.store}:{game.store_game_id}"
    return {
        "appid": app_id,
        "AppName": game.title,
        "Exe": exe_quoted,
        "StartDir": start_dir,
        "icon": local_icon_path(game.icon_url),
        "ShortcutPath": "",
        "LaunchOptions": with_store_defaults(full_id, full_id),
        "IsHidden": 0,
        "AllowDesktopConfig": 1,
        "AllowOverlay": 1,
        "OpenVR": 0,
        "Devkit": 0,
        "DevkitGameID": "",
        "DevkitOverrideAppID": 0,
        "LastPlayTime": 0,
        "FlatpakAppID": "",
        "tags": {
            "0": UNIFIDECK_TAG,
            "1": game.store,
            "2": "" if game.installed else "Not Installed",
        },
    }


def _parse_iso_unix(value: Any) -> int:
    """Parse an ISO-8601 timestamp string into whole unix seconds, or 0."""
    if not isinstance(value, str) or not value:
        return 0
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _load_playtime_last_played(
    data_dir: str,
) -> tuple[dict[str, int], dict[int, int]]:
    """Read ``(by_full_id, by_unsigned_appid)`` last-played unix timestamps from playtime.db."""
    db_path = Path(data_dir) / "playtime.db"
    if not db_path.is_file():
        return {}, {}
    by_key: dict[str, int] = {}
    by_app: dict[int, int] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        try:
            rows = conn.execute(
                "SELECT g.store, g.store_game_id, g.steam_app_id, gs.last_played_at "
                "FROM games g JOIN game_stats gs ON g.id = gs.game_id "
                "WHERE gs.last_played_at IS NOT NULL"
            ).fetchall()
            try:
                peer_rows = conn.execute(
                    "SELECT store, store_game_id, NULL, MAX(last_played_at) "
                    "FROM peer_playtime "
                    "WHERE last_played_at IS NOT NULL "
                    "GROUP BY store, store_game_id"
                ).fetchall()
                rows.extend(peer_rows)
            except sqlite3.OperationalError:
                pass  # Pre-v3 playtime.db has no peer_playtime table yet.
        finally:
            conn.close()
    except sqlite3.Error:
        return {}, {}
    for store, game_id, steam_app_id, last_played_at in rows:
        ts = _parse_iso_unix(last_played_at)
        if ts <= 0:
            continue
        if store and game_id:
            key = f"{store}:{game_id}"
            by_key[key] = max(by_key.get(key, 0), ts)
        if isinstance(steam_app_id, int) and steam_app_id != 0:
            unsigned = steam_app_id & 0xFFFFFFFF
            by_app[unsigned] = max(by_app.get(unsigned, 0), ts)
    return by_key, by_app


def _find_grid_icon(grid_dir: Path, unsigned_appid: int) -> str:
    """Return an existing local PNG/JPG icon in ``grid_dir`` for ``unsigned_appid``."""
    for ext in ("png", "jpg", "jpeg"):
        candidate = grid_dir / f"{unsigned_appid}_icon.{ext}"
        if candidate.is_file():
            return str(candidate)
    return ""


def _index_disk_last_play(disk_shortcuts: dict[str, Any] | None) -> dict[int, int]:
    """Map unsigned appid → LastPlayTime for positive entries on disk."""
    disk_last: dict[int, int] = {}
    root = disk_shortcuts.get("shortcuts") if isinstance(disk_shortcuts, dict) else None
    if not isinstance(root, dict):
        return disk_last
    for entry in root.values():
        if not isinstance(entry, dict):
            continue
        aid = entry.get("appid")
        lpt = entry.get("LastPlayTime")
        if isinstance(aid, int) and isinstance(lpt, int) and lpt > 0:
            key = aid & 0xFFFFFFFF
            disk_last[key] = max(disk_last.get(key, 0), lpt)
    return disk_last


def _sanitize_one_shortcut(
    entry: dict[str, Any],
    disk_last: dict[int, int],
    by_key: dict[str, int],
    by_app: dict[int, int],
    grid_dir: Path,
) -> None:
    """Preserve LastPlayTime and strip invalid icon URLs/.ico paths on one entry."""
    aid = entry.get("appid")
    unsigned = aid & 0xFFFFFFFF if isinstance(aid, int) else 0
    launch = entry.get("LaunchOptions", "")
    full_id = (get_full_id(launch) or "") if isinstance(launch, str) else ""
    raw_last = entry.get("LastPlayTime")
    cur_last: int = raw_last if isinstance(raw_last, int) else 0
    best_last = max(
        cur_last,
        disk_last.get(unsigned, 0),
        by_app.get(unsigned, 0),
        by_key.get(full_id, 0),
    )
    if best_last > cur_last:
        entry["LastPlayTime"] = best_last
    raw_icon = entry.get("icon", "")
    if isinstance(raw_icon, str) and raw_icon and not local_icon_path(raw_icon):
        entry["icon"] = _find_grid_icon(grid_dir, unsigned) if unsigned else ""


def preserve_playtime_and_sanitize_icons(
    shortcuts: dict[str, Any],
    disk_shortcuts: dict[str, Any] | None,
    launcher_path: str,
    data_dir: str,
    grid_dir: Path,
) -> None:
    """Protect ``LastPlayTime`` and strip broken icon URLs/``.ico`` paths before VDF writes.

    Steam only flushes non-Steam ``LastPlayTime`` to ``shortcuts.vdf`` on exit,
    so any mid-session write (install, uninstall, sync) can otherwise reset it
    to 0. Taking ``max(memory, disk, playtime.db)`` preserves the user's real
    last-played timestamp, while ``local_icon_path`` ensures no ``https://``
    or ``.ico`` icon string ever survives a write.
    """
    from .write_guard import is_ours

    root = shortcuts.get("shortcuts")
    if not isinstance(root, dict):
        return
    disk_last = _index_disk_last_play(disk_shortcuts)
    by_key, by_app = _load_playtime_last_played(data_dir)
    for entry in root.values():
        if isinstance(entry, dict) and is_ours(entry, launcher_path):
            _sanitize_one_shortcut(entry, disk_last, by_key, by_app, grid_dir)


def _advance_shortcut_last_play(
    entry: dict[str, Any],
    by_key: dict[str, int],
    by_app: dict[int, int],
) -> bool:
    aid = entry.get("appid")
    unsigned = aid & 0xFFFFFFFF if isinstance(aid, int) else 0
    launch = entry.get("LaunchOptions", "")
    full_id = (get_full_id(launch) or "") if isinstance(launch, str) else ""
    raw_last = entry.get("LastPlayTime")
    cur_last = raw_last if isinstance(raw_last, int) else 0
    best_last = max(cur_last, by_app.get(unsigned, 0), by_key.get(full_id, 0))
    if best_last > cur_last:
        entry["LastPlayTime"] = best_last
        return True
    return False


async def sync_last_play_times_to_vdf(
    shortcuts_path: str,
    data_dir: str,
    launcher_path: str,
) -> int:
    """Monotonically advance ``LastPlayTime`` in ``shortcuts.vdf`` from playtime.db.

    Only writes when at least one Unifideck shortcut's on-disk ``LastPlayTime``
    lags behind the merged local + iroh peer timestamp, so Steam's Home
    "Recent Games" shelf reflects cross-device play across restarts.
    """
    from .persistence import vdf_write_lock, write_vdf
    from .vdf_read import VdfStatus, read_vdf_checked
    from .write_guard import is_ours

    if not shortcuts_path or not data_dir:
        return 0
    by_key, by_app = _load_playtime_last_played(data_dir)
    if not by_key and not by_app:
        return 0

    async with vdf_write_lock():
        disk = await read_vdf_checked(shortcuts_path)
        if disk.status is VdfStatus.UNREADABLE:
            return 0
        root = disk.data.get("shortcuts")
        if not isinstance(root, dict):
            return 0
        updated = sum(
            1
            for entry in root.values()
            if isinstance(entry, dict)
            and is_ours(entry, launcher_path)
            and _advance_shortcut_last_play(entry, by_key, by_app)
        )
        if updated > 0:
            await write_vdf(shortcuts_path, disk.data, data_dir)
        return updated
