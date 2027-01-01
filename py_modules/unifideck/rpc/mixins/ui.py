"""UI RPC mixin for Plugin class.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
from pathlib import Path
from typing import Any

from unifideck.rpc.errors import RpcError
from unifideck.rpc.mixins import _metadata_display as _mdisp
from unifideck.utils.device import detect_device_type

logger = logging.getLogger(__name__)

def _resolve_user_path(path: str) -> str:
    """Expand ``~`` and resolve symlinks. Blocking — wrap with to_thread.

    Returns the canonical absolute path. Empty/None input
    falls back to ``/`` so the caller always gets a real path
    to test for ``is_dir``.
    """
    return str(Path(path or "/").expanduser().resolve())

def _collect_subdirs(
    resolved: str, show_hidden: bool, sort_by: str,
) -> list[str]:
    """Return the immediate subdirectory names of ``resolved``.

    Pure synchronous I/O helper extracted from
    ``list_directory`` to:

    * keep the async method under the nesting=4 gate (the
      scandir-loop-isdir branch was nesting=5);
    * make the blocking work atomic so a single
      ``asyncio.to_thread`` call wraps all the filesystem
      touches at once, rather than scattering ``to_thread``
      calls over each ``is_dir`` check.

    Skips dotfiles unless ``show_hidden`` is True. Each
    entry's ``is_dir`` is guarded against transient OSError
    (broken symlink, race with concurrent rm) — that entry
    is dropped silently. Caller handles directory-level
    OSError / PermissionError.
    """
    entries: list[str] = []
    with os.scandir(resolved) as it:
        for entry in it:
            if not show_hidden and entry.name.startswith("."):
                continue
            if _is_dir_safe(entry):
                entries.append(entry.name)
    if sort_by == "name":
        entries.sort(key=str.lower)
    return entries

def _is_dir_safe(entry: os.DirEntry[str]) -> bool:
    """Return True iff ``entry`` is a directory; False on any OSError.

    Tiny wrapper that swallows transient errors (broken
    symlink, race with rm) so the caller's loop doesn't
    need its own try/except — which kept the nesting depth
    of ``list_directory`` past the gate.
    """
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False

class UIRPCMixin:
    """Game-metadata display, language preferences, and directory browsing.

    Two routes were removed as dead (audit §1.2): ``get_game_metadata``,
    superseded by the appid-keyed :meth:`get_game_metadata_display` (which
    does strictly more and avoids a linear scan of every known game), and
    ``inject_hide_css``, superseded by the frontend's own scoped-CSS
    marker. The latter was the sole reachable path into
    ``cdp/cdp_inject.py``, which went with it.
    """

    config: Any
    services: Any
    sync_service: Any  # Required for the metadata.enrich(game) lookup

    cache: Any

    async def get_game_metadata_display(
        self, app_id: int,
    ) -> dict[str, Any] | None:
        """Build the panel's ``GameMetadata`` payload for ``app_id``.

        Looks up the shortcut's ``Game`` via sync, enriches via
        ``MetadataService``, overlays the cached Steam appdetails
        + compat-cache entry, and returns the merged dict. ``None``
        when the shortcut isn't in the sync cache.
        """
        sync = getattr(self, "sync_service", None)
        if sync is None:
            raise RpcError("service_unavailable", service="sync_service")
        info = sync.get_game_info(app_id)
        if not info:
            return None
        game = _mdisp.build_game_from_info(info, app_id)
        metadata = getattr(self.services, "metadata", None)
        enriched = await _mdisp.safe_enrich(metadata, game, app_id)
        steam_app_id, steam_meta = await _mdisp.resolve_steam_payload(
            self.cache, metadata, game, app_id,
        )
        compat_entry = _mdisp.read_compat_entry(
            self.cache, app_id, steam_app_id=steam_app_id,
        )
        return _mdisp.build_payload(
            game, enriched, steam_app_id, steam_meta, compat_entry,
        )

    async def get_language_preference(self) -> Any:
        """Return the current UI locale preference.

        ``locale`` is the stored *preference*: the ``"auto"``
        sentinel (follow the system/UI language) or a concrete
        BCP-47 tag. Defaults to ``"auto"`` so a fresh install
        auto-detects rather than forcing English.
        """
        return {"success": True, "locale": self.config.get("ui.locale", "auto")}

    async def set_language_preference(self, locale: str) -> Any:
        """Persist the UI locale via config."""
        self.config.set("ui.locale", locale)
        return {"success": True, "locale": locale}

    async def get_title_language_preference(self) -> Any:
        """Return the Steam library game title translation preference."""
        language = self.config.get("sync.title_language", "en")
        return {"success": True, "language": language}

    async def set_title_language_preference(self, language: str) -> Any:
        """Persist ``sync.title_language`` and retroactively update cached titles + shortcuts."""
        normalized = language.strip() if isinstance(language, str) else "en"
        if not normalized:
            normalized = "en"
        self.config.set("sync.title_language", normalized)
        updated_count = 0
        renamed_count = 0
        sync = getattr(self, "sync_service", None)
        if sync is not None and getattr(sync, "_all_games", None):
            from unifideck.core.title_translator import translate_library_titles

            updated_count = await translate_library_titles(sync._all_games, self.config)
            if updated_count > 0:
                sync._save_library_cache()
            shortcuts = getattr(getattr(self, "services", None), "shortcut", None)
            if shortcuts is not None:
                all_games = [g for games in sync._all_games.values() for g in games]
                result = await shortcuts.reconcile(all_games, force=False, sweep=False)
                renamed_count = int(result.get("renamed", 0))
        return {
            "success": True,
            "language": normalized,
            "updated_count": updated_count,
            "renamed_count": renamed_count,
        }

    async def get_device_type(self) -> Any:
        """Return the hardware class the UI should label itself after.

        ``device_type`` is ``"deck"``, ``"machine"`` or ``"other"``.
        Read fresh rather than cached: it costs two ``/sys`` reads and
        caching it would only add a staleness mode to a value that
        cannot change without a reboot anyway.
        """
        return {"success": True, "device_type": detect_device_type().value}

    async def list_directory(
        self,
        path: str,
        show_hidden: bool = False,
        sort_by: str = "name",
    ) -> Any:
        """Enumerate immediate subdirectories of ``path``.

        Backs the frontend ``StoragePathPicker`` which
        navigates step-by-step (one ``list_directory`` per
        click) so we never have to ship a tree of the whole
        filesystem.

        Filesystem work (path resolution + scandir) is
        offloaded to ``asyncio.to_thread`` via two helpers
        — ``_resolve_user_path`` and ``_collect_subdirs`` —
        so the event loop is never blocked on slow mounts
        (network shares, SD card, etc.).

        Args:
            path: absolute path to enumerate. ``~`` is
                expanded.
            show_hidden: include dotfile entries.
            sort_by: ``"name"`` (only sort supported today).

        Returns:
            ``{path, directories: [str]}``.

        Raises:
            RpcError: on any OS-level or permission error.
        """
        try:
            resolved = await asyncio.to_thread(_resolve_user_path, path)
            is_dir = await asyncio.to_thread(Path(resolved).is_dir)
            if not is_dir:
                raise RpcError("not_a_directory", path=resolved)
            entries = await asyncio.to_thread(
                _collect_subdirs, resolved, show_hidden, sort_by,
            )
            return {"path": resolved, "directories": entries}
        except PermissionError as e:
            raise RpcError("permission_denied", path=path, detail=str(e)) from e
        except OSError as e:
            raise RpcError("os_error", path=path, detail=str(e)) from e

    async def create_directory(self, path: str) -> Any:
        """Create a new directory at ``path``.

        Used by the frontend ``StoragePathPicker`` new-folder
        feature. Creates parent directories as needed.

        Returns:
            ``{"path": resolved}``.

        Raises:
            RpcError: on ``FileExistsError``, ``PermissionError``,
                or any other ``OSError``.
        """
        resolved = await asyncio.to_thread(_resolve_user_path, path)
        try:
            await asyncio.to_thread(Path(resolved).mkdir, parents=True, exist_ok=False)
        except FileExistsError as e:
            raise RpcError("directory_exists", path=resolved) from e
        except PermissionError as e:
            raise RpcError("permission_denied", path=resolved) from e
        except OSError as e:
            raise RpcError("os_error", path=resolved, detail=str(e)) from e
        return {"path": resolved}

    def _steamgriddb_payload(self) -> dict[str, Any]:
        """Build the current SteamGridDB config payload (never exposing the raw key)."""
        raw_key = str(self.config.get("artwork.steamgriddb_api_key", "") or "").strip()
        has_key = bool(raw_key)
        masked = f"••••••{raw_key[-4:]}" if len(raw_key) >= 4 else ("••••" if has_key else "")
        enabled = has_key and bool(self.config.get("artwork.steamgriddb_enabled", False))
        language = str(self.config.get("artwork.steamgriddb_language", "en") or "en").strip().lower() or "en"
        raw_stores = self.config.get("artwork.steamgriddb_stores", {})
        stores = (
            {str(k): bool(v) for k, v in raw_stores.items()}
            if isinstance(raw_stores, dict)
            else {}
        )
        return {
            "success": True,
            "has_api_key": has_key,
            "masked_api_key": masked,
            "enabled": enabled,
            "language": language,
            "stores": stores,
        }

    def _clear_artwork_attempts(self) -> None:
        """Clear cached missing-artwork records so enabled stores backfill immediately."""
        cache = getattr(self, "cache", None)
        if cache is None:
            return
        try:
            cache.clear("artwork_attempts")
        except Exception:
            logger.debug("[UIRPCMixin] artwork_attempts clear skipped")

    def _apply_steamgriddb_stores(self, stores: dict[str, bool] | None) -> bool:
        """Merge per-store toggles into config; return True if any store was enabled."""
        if not isinstance(stores, dict):
            return False
        existing = self.config.get("artwork.steamgriddb_stores", {})
        merged = (
            {str(k): bool(v) for k, v in existing.items()}
            if isinstance(existing, dict)
            else {}
        )
        merged.update({str(k): bool(v) for k, v in stores.items()})
        self.config.set("artwork.steamgriddb_stores", merged)
        return any(bool(v) for v in stores.values())

    def _apply_steamgriddb_language(self, language: str | None) -> bool:
        """Persist preferred SteamGridDB artwork language; return True if changed."""
        if language is None:
            return False
        cleaned = str(language).strip().lower() or "en"
        prev = str(self.config.get("artwork.steamgriddb_language", "en") or "en").strip().lower()
        self.config.set("artwork.steamgriddb_language", cleaned)
        return cleaned != prev

    async def get_steamgriddb_config(self) -> dict[str, Any]:
        """Return SteamGridDB opt-in status, masked API key state, and per-store toggles."""
        return self._steamgriddb_payload()

    async def set_steamgriddb_config(
        self,
        api_key: str | None = None,
        enabled: bool | None = None,
        stores: dict[str, bool] | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        """Persist SteamGridDB API key, opt-in toggle, language, and per-store overrides."""
        clear_attempts = False
        if api_key is not None:
            cleaned = str(api_key).strip()
            self.config.set("artwork.steamgriddb_api_key", cleaned)
            if not cleaned:
                self.config.set("artwork.steamgriddb_enabled", False)
            else:
                clear_attempts = True
        current_key = str(self.config.get("artwork.steamgriddb_api_key", "") or "").strip()
        if enabled is not None:
            want = bool(enabled)
            if want and not current_key:
                payload = self._steamgriddb_payload()
                payload["success"] = False
                payload["error"] = "api_key_required"
                return payload
            self.config.set("artwork.steamgriddb_enabled", want)
            clear_attempts = clear_attempts or want
        if self._apply_steamgriddb_stores(stores):
            clear_attempts = True
        if self._apply_steamgriddb_language(language):
            clear_attempts = True
        if clear_attempts:
            self._clear_artwork_attempts()
        return self._steamgriddb_payload()

    async def validate_steamgriddb_key(self, api_key: str) -> dict[str, Any]:
        """Validate a SteamGridDB API key against the upstream API."""
        from unifideck.steam.steamgriddb.client import validate_api_key

        ok, reason = await validate_api_key(api_key, config=self.config)
        return {"success": ok, "valid": ok, "error": reason or None}

    async def get_shortcut_icons(self) -> dict[str, Any]:
        """Return local PNG/JPG grid icons plus on-disk managed shortcut AppIDs.

        The frontend pushes icons into Steam's live in-memory shortcut table via
        ``SteamClient.Apps.SetShortcutIcon``. Including ``vdf_appids`` lets the
        frontend detect when ``shortcuts.vdf`` on disk holds newly added
        shortcuts that Steam has not loaded yet — calling ``SetShortcutIcon`` in
        that window makes Steam flush its stale in-memory table back to disk and
        clobber the new shortcuts before restart.
        """
        grid_dir = self._resolve_grid_dir()
        if not grid_dir:
            return {"icons": {}, "vdf_appids": [], "vdf_unreadable": False}
        shortcuts_path, launcher_path = self._resolve_shortcuts_meta()
        from unifideck.services.shortcut.notproton import mac_millennium
        from unifideck.utils.paths import get_games_map_path

        games_map = get_games_map_path(getattr(self, "config", None)) if mac_millennium() else ""
        return await asyncio.to_thread(
            _collect_shortcut_icon_payload, grid_dir, shortcuts_path, launcher_path, games_map,
        )

    def _resolve_shortcuts_meta(self) -> tuple[str, str]:
        """Return ``(shortcuts_path, launcher_path)`` from ShortcutService."""
        services = getattr(self, "services", None)
        shortcuts = getattr(services, "shortcut", None) or getattr(
            services, "shortcuts", None,
        )
        if shortcuts is None:
            return "", ""
        sc_path = str(getattr(shortcuts, "_shortcuts_path", "") or "")
        launcher = str(getattr(shortcuts, "_launcher_path", "") or "")
        return sc_path, launcher

    def _resolve_grid_dir(self) -> str:
        """Resolve the active Steam user's ``config/grid`` directory."""
        services = getattr(self, "services", None)
        artwork = getattr(services, "artwork", None)
        grid_dir = getattr(artwork, "grid_dir", "") if artwork is not None else ""
        if grid_dir:
            return str(grid_dir)
        shortcuts = getattr(services, "shortcut", None) or getattr(
            services, "shortcuts", None,
        )
        sc_path = getattr(shortcuts, "_shortcuts_path", "") if shortcuts is not None else ""
        return str(Path(sc_path).parent / "grid") if sc_path else ""


def _mac_shortcut_icons(icons: dict[str, str], games_map: str, launcher: str) -> dict[str, str]:
    """NotProton can return the embedded PE icon even when Steam has a custom PNG."""
    from unifideck.services.shortcut.games_map import parse_games_map
    from unifideck.services.shortcut.notproton import managed_game

    try:
        games = parse_games_map(Path(games_map).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    result = {}
    for key, row in games.items():
        appid = str(row.app_id & 0xffffffff)
        if appid not in icons or not row.exe.lower().endswith(".exe") or not managed_game(key, row, launcher):
            continue
        try:
            with Path(icons[appid]).open("rb") as stream:
                data = stream.read(1024 * 1024 + 1)
        except OSError:
            continue
        if len(data) <= 1024 * 1024 and data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            result[appid] = base64.b64encode(data).decode("ascii")
    return result


def _collect_shortcut_icon_payload(
    grid_dir: str, shortcuts_path: str, launcher_path: str, games_map: str = "",
) -> dict[str, Any]:
    """Build the ``get_shortcut_icons`` response payload off the event loop."""
    icons = _scan_grid_icons(grid_dir)
    vdf_appids, vdf_unreadable = _scan_managed_vdf_appids(
        shortcuts_path, launcher_path,
    )
    return {
        "icons": icons,
        **({"mac_icons": _mac_shortcut_icons(icons, games_map, launcher_path)} if games_map else {}),
        "vdf_appids": vdf_appids,
        "vdf_unreadable": vdf_unreadable,
    }


def _scan_managed_vdf_appids(
    shortcuts_path: str, launcher_path: str,
) -> tuple[list[str], bool]:
    """Return ``(unsigned_appid_strings, unreadable)`` for our entries in ``shortcuts.vdf``."""
    if not shortcuts_path:
        return [], False
    from unifideck.services.shortcut.vdf_read import (
        VdfStatus,
        entries_of,
        read_vdf_sync,
    )
    from unifideck.services.shortcut.write_guard import is_ours

    result = read_vdf_sync(shortcuts_path)
    if result.status is VdfStatus.UNREADABLE:
        return [], True
    appids: list[str] = []
    for entry in entries_of(result.data).values():
        if not isinstance(entry, dict) or not is_ours(entry, launcher_path):
            continue
        aid = entry.get("appid")
        if isinstance(aid, int):
            unsigned = (aid & 0xFFFFFFFF) | 0x80000000
            appids.append(str(unsigned))
    return appids, False


def _scan_grid_icons(grid_dir: str) -> dict[str, str]:
    """Scan ``grid_dir`` for ``<unsigned>_icon.{png,jpg}``; prefer PNG over JPG."""
    from unifideck.services.shortcut.events import _canonical_steam_icon_path

    base = Path(grid_dir)
    if not base.is_dir():
        return {}
    icons: dict[str, str] = {}
    for ext in (".jpg", ".png"):
        suffix = f"_icon{ext}"
        for path in base.glob(f"*{suffix}"):
            if not path.is_file():
                continue
            stem_id = path.name[: -len(suffix)]
            if not stem_id.isdigit():
                continue
            icons[stem_id] = _canonical_steam_icon_path(path)
    return icons
