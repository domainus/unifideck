"""Reusable per-game JSON install marker store for archive-based storefronts.

Resolves ``XDG_DATA_HOME`` / ``Path.home()`` on every call so pytest's
``HOME`` isolation works automatically without module-level path capture.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from unifideck.config.config_persistence import atomic_write_json
from unifideck.core.safe_delete import canonical_prefix
from unifideck.core.types import Events, Result

from .archive_validation import usable_target
from .launch_target import find_executable, is_setup_menu

logger = logging.getLogger(__name__)

_SAFE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]")


def resolve_marker_install(marker: dict[str, Any] | None) -> tuple[bool, str | None, str | None]:
    """Return ``(installed, install_path, exe_path)`` if *marker* still exists on disk."""
    if not marker:
        return False, None, None
    candidate = str(marker.get("install_path") or "")
    if not candidate or not Path(candidate).is_dir():
        return False, None, None
    exe = str(marker.get("exe_path") or "")
    return True, candidate, exe or None


class InstallMarkerStore:
    """Persists one JSON install record per ``game_id`` under a store subdir."""

    def __init__(self, subdir: str, *, log_tag: str = "InstallMarkers") -> None:
        self._subdir = subdir
        self._log_tag = log_tag

    def marker_dir(self) -> Path:
        """Resolve the marker directory dynamically from the current env."""
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        return Path(base) / "unifideck" / self._subdir

    def marker_path(self, game_id: str) -> Path:
        safe_id = _SAFE_KEY_RE.sub("_", str(game_id))
        return self.marker_dir() / f"{safe_id}.json"

    def save(self, game_id: str, payload: dict[str, Any]) -> None:
        """Write *payload* for *game_id*."""
        atomic_write_json(self.marker_path(game_id), {**payload, "game_id": game_id})

    def verify(self, game_id: str, current: str) -> tuple[str, str, bool] | None:
        """Repair stale marker paths only. Never remove an install or touch saves."""
        record = self.load(game_id)
        if not record or record.get("game_id") != game_id:
            return None
        root = Path(record.get("install_path") or "")
        if not root.is_absolute() or not root.is_dir():
            return None
        saved = record.get("exe_path") or ""
        # Honour a working override, including a game promoted out of Setup.exe
        # into this game's own Proton prefix.
        prefix = canonical_prefix(game_id) / "drive_c"
        target: str | None
        for candidate in (current, saved):
            if usable_target(root, candidate) or usable_target(prefix, candidate):
                target = _repair_setup_menu(root, candidate, record)
                break
        else:
            target = find_executable(
                str(root), prefer_native=bool(record.get("prefer_native")), title=record.get("title"),
            )
            if not usable_target(root, target):
                return None
        assert target is not None
        if self.load(game_id) != record:
            raise RuntimeError("Installation changed while verifying.")
        if target != saved:
            self.save(game_id, {**record, "exe_path": target})
        return str(root), target, target != saved

    def load(self, game_id: str) -> dict[str, Any] | None:
        """Load the persisted marker for *game_id*, or None if absent/invalid."""
        path = self.marker_path(game_id)
        try:
            if path.exists():
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
        except Exception as exc:
            logger.debug(
                "[%s] Could not read marker %s: %s", self._log_tag, game_id, exc,
            )
        return None

    def installed_path(self, game_id: str) -> str | None:
        """Return the non-empty ``install_path`` recorded for *game_id*, else None."""
        record = self.load(game_id)
        if not record:
            return None
        value = record.get("install_path")
        return value if isinstance(value, str) and value else None

    def remove(self, game_id: str) -> None:
        """Delete the marker for *game_id* if it exists."""
        path = self.marker_path(game_id)
        try:
            if path.exists():
                path.unlink()
        except Exception as exc:
            logger.warning(
                "[%s] Could not remove marker %s: %s", self._log_tag, game_id, exc,
            )

    def load_all(self) -> dict[str, dict[str, Any]]:
        """Load every readable marker as ``{game_id: record}``."""
        result: dict[str, dict[str, Any]] = {}
        directory = self.marker_dir()
        if not directory.exists():
            return result
        for path in directory.glob("*.json"):
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning(
                    "[%s] skipping unreadable marker %s: %s",
                    self._log_tag, path.name, exc,
                )
                continue
            if isinstance(loaded, dict):
                key = str(loaded.get("game_id") or path.stem)
                result[key] = loaded
        return result


class JsonMetaCache:
    """Lightweight JSON dict cache under ``$XDG_CACHE_HOME/unifideck/``."""

    def __init__(self, filename: str, *, log_tag: str = "MetaCache") -> None:
        self._filename = filename
        self._log_tag = log_tag
        self._data: dict[str, dict[str, Any]] = self._load()

    def cache_path(self) -> Path:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        return Path(base) / "unifideck" / self._filename

    def _load(self) -> dict[str, dict[str, Any]]:
        path = self.cache_path()
        try:
            if path.exists():
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
        except Exception as exc:
            logger.debug("[%s] Could not read cache: %s", self._log_tag, exc)
        return {}

    def get(self, key: str) -> dict[str, Any] | None:
        return self._data.get(str(key))

    def update_and_save(self, entries: dict[str, dict[str, Any]]) -> None:
        if not entries:
            return
        self._data.update(entries)
        path = self.cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("[%s] Could not write cache: %s", self._log_tag, exc)


async def uninstall_marked_game(
    markers: InstallMarkerStore,
    store_name: str,
    game_id: str,
) -> Result:
    """Delete the installed directory recorded in *markers* and remove its record."""
    from unifideck.core.safe_delete import safe_rmtree

    info = markers.load(game_id)
    if not info:
        return Result(success=False, error="Game not installed", store=store_name)
    install_path = str(info.get("install_path") or "")
    if install_path:
        await asyncio.to_thread(safe_rmtree, install_path)
    markers.remove(game_id)
    return Result(success=True, store=store_name)


class ArchiveStoreMixin:
    """Shared ``StoreBase`` lifecycle hooks for marker-backed archive stores."""

    _installer: Any
    store_info: Any

    async def verify_installation(self, game_id: str, current: str) -> tuple[str, str, bool] | None:
        markers: InstallMarkerStore = self._installer._markers
        return await asyncio.to_thread(markers.verify, game_id, current)

    async def uninstall_game(self, game_id: str, **kwargs: Any) -> Result:
        del kwargs
        result: Result = await self._installer.uninstall_game(game_id)
        if result.success:
            await self._emit(  # type: ignore[attr-defined]
                Events.GAME_UNINSTALLED,
                store=self.store_info.name,
                game_id=game_id,
            )
        return result

    async def update_game(self, game_id: str, **kwargs: Any) -> Any:
        return await self.install_game(game_id, **kwargs)  # type: ignore[attr-defined]

    async def check_for_updates(self) -> list[str]:
        return []

    async def get_installed_path(self, game_id: str) -> str | None:
        path: str | None = self._installer._markers.installed_path(game_id)
        return path

    async def get_game_size(self, game_id: str) -> int | None:
        size: int | None = await self._installer.get_game_size(game_id)
        return size


def _repair_setup_menu(root: Path, saved: str, record: dict[str, Any]) -> str:
    """Replace an old setup-menu default only when a usable game exists."""
    if saved != record.get("exe_path") or not is_setup_menu(saved):
        return saved
    game = find_executable(str(root), prefer_native=bool(record.get("prefer_native")), title=record.get("title"))
    return game if game and usable_target(root, game) else saved
