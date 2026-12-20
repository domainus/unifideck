"""services/shortcut/reconcile_helpers.py — pure helpers for reconcile.

Stateless module helpers split out of ``reconcile_phases.py`` (which had
crossed the 550-LOC volumetry cap): the one-time migration-marker touch,
the duplicate-shortcut sweep, the "restart Steam" banner, and the
launch-options index. ``_ReconcilePhasesMixin`` imports these.
"""
from __future__ import annotations

import logging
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
